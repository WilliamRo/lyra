# =============================================================================
# mcp.py: Universal Remote MCP Bridge (Streamable HTTP 2025-06-18 & OAuth 2.1).
# =============================================================================

import base64
import collections
import hashlib
import hmac
import html
import ipaddress
import json
import re
import secrets
import threading
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from . import __version__, drafts, security
from .db import dumps, loads
from .events import ApiError
from .mcp_tools import (
  FORBIDDEN_TOOL_ARGS, JsonRpcError, MCP_TOOL_NAMES, MCP_TOOLS,
  _tool_err, _tool_ok, call_mcp_tool,
)
from .registry import HANDLE_RE, MCP_SEAT_CAPABILITIES, RESERVED_HANDLES, clean_capabilities, clean_mcp_runtime, _clip


MCP_PROTOCOL_VERSION = '2025-06-18'
MCP_PROVIDERS = {
  'openai': ('OpenAI', ('chatgpt.com', 'openai.com'), ('chatgpt', 'openai')),
  'anthropic': ('Anthropic', ('claude.ai', 'anthropic.com'), ('claude', 'anthropic')),
  'xai': ('xAI', ('grok.com', 'x.ai'), ('grok', 'xai')),
  'google': ('Google', ('google.com',), ('gemini', 'google')),
  'meta': ('Meta', ('meta.ai', 'meta.com'), ('meta',)),
  'moonshot': ('Moonshot AI', ('moonshot.ai', 'moonshot.cn', 'kimi.com'), ('moonshot', 'kimi')),
  'deepseek': ('DeepSeek', ('deepseek.com',), ('deepseek',)),
  'qwen': ('Qwen', ('qwen.ai',), ('qwen',)),
  'mcp': ('Remote MCP', (), ()),
}


def _infer_mcp_provider(client_name, redirect_uri):
  host = (urlsplit(redirect_uri).hostname or '').lower().rstrip('.')
  for key, (_, domains, _) in MCP_PROVIDERS.items():
    if any(host == domain or host.endswith('.' + domain) for domain in domains):
      return key
  words = set(re.findall('[a-z]+', client_name.lower()))
  return next((key for key, (_, _, names) in MCP_PROVIDERS.items() if words.intersection(names)), 'mcp')


PKCE_CHALLENGE_RE = re.compile(r'^[A-Za-z0-9_-]{43,128}$')
PKCE_VERIFIER_RE = re.compile(r'^[A-Za-z0-9._~-]{43,128}$')
HANDLE_SLUG_RE = re.compile(r'[^a-z0-9_-]+')
HOSTNAME_RE = re.compile(
  r'^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)*$'
)


class OAuthError(Exception):
  """RFC 6749 OAuth endpoint error with JSON payload."""

  def __init__(self, status, error, description='', headers=None):
    super().__init__(description or error)
    self.status = status
    self.error = error
    self.description = description or error
    self.headers = dict(headers or {})

  def body(self):
    return {'error': self.error, 'error_description': self.description}


def validate_redirect_uri(uri):
  """Validate an OAuth 2.1 public-client redirect_uri; return (canonical_uri, origin)."""
  if not isinstance(uri, str) or not uri or len(uri) > 1024:
    raise OAuthError(400, 'invalid_redirect_uri', 'redirect_uri must be a non-empty URL under 1024 characters')
  if re.search(r'[\x00-\x20\x7f]', uri) or '#' in uri:
    raise OAuthError(400, 'invalid_redirect_uri', 'redirect_uri must not contain fragments or control characters')
  try:
    u = urlsplit(uri)
    host = (u.hostname or '').lower()
    port = u.port
  except ValueError:
    raise OAuthError(400, 'invalid_redirect_uri', 'invalid redirect_uri') from None
  scheme = (u.scheme or '').lower()
  if (not u.netloc or u.username is not None or u.password is not None
      or '@' in u.netloc or u.netloc.endswith(':')):
    raise OAuthError(400, 'invalid_redirect_uri', 'redirect_uri must not contain credentials or empty authority')
  if port is not None and not (1 <= port <= 65535):
    raise OAuthError(400, 'invalid_redirect_uri', 'invalid port in redirect_uri')
  try:
    ip = ipaddress.ip_address(host)
  except ValueError:
    ip = None
  if ip is not None:
    formatted_host = f'[{ip.compressed}]' if ip.version == 6 else str(ip)
  else:
    if not host or len(host) > 253 or not HOSTNAME_RE.fullmatch(host):
      raise OAuthError(400, 'invalid_redirect_uri', 'redirect_uri host is invalid')
    formatted_host = host
  if scheme == 'https':
    pass
  elif scheme == 'http':
    if ip is None or str(ip) not in ('127.0.0.1', '::1'):
      raise OAuthError(400, 'invalid_redirect_uri',
                       'http redirect_uri is restricted to 127.0.0.1 or [::1]')
  else:
    raise OAuthError(400, 'invalid_redirect_uri', 'redirect_uri scheme must be https or loopback http')
  origin = f'{scheme}://{formatted_host}:{port}' if port is not None else f'{scheme}://{formatted_host}'
  return uri, origin


def _oauth_client(name, origin=None):
  # The client supplies its own name. Isolate it from the heading and redirect.
  label = html.escape(name[:120])
  target = (f'<div class="origin">Redirect to <bdi dir="ltr">{html.escape(origin)}</bdi></div>'
            if origin else '')
  return ('<section class="client"><small>Client name</small>'
          f'<strong>“<bdi dir="auto">{label}</bdi>”</strong>{target}</section>')


def _render_oauth_login_body(client_name, pending_id, error_msg=None):
  safe_pending = html.escape(pending_id)
  pending_q = urlencode({'pending': pending_id})
  err_block = f'<div class="err" role="alert">{html.escape(error_msg)}</div>' if error_msg else ''
  return (
    _oauth_client(client_name)
    + '<p>Only the workspace Owner can approve this client’s request to connect to Lyra.</p>'
    '<form method="POST" action="/oauth/authorize">'
    f'<input type="hidden" name="pending_id" value="{safe_pending}">'
    '<input type="hidden" name="action" value="login">'
    '<label>Username<input type="text" name="username" required autocomplete="username" '
    'autocapitalize="none" autocorrect="off" spellcheck="false" enterkeyhint="next"></label>'
    '<label>Password<input type="password" name="password" required autocomplete="current-password" '
    'autocapitalize="none" autocorrect="off" spellcheck="false" enterkeyhint="go"></label>'
    f'{err_block}<button type="submit" class="primary">Sign in &amp; continue</button>'
    '</form>'
    f'<a href="/oauth/authorize?{html.escape(pending_q)}">Continue with an existing Owner session</a>'
  )


def _append_query(uri, params):
  parts = urlsplit(uri)
  pairs = parse_qsl(parts.query, keep_blank_values=True)
  for k, v in params:
    if v is not None:
      pairs.append((k, v))
  return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(pairs), ''))


def _pkce_s256(verifier):
  digest = hashlib.sha256(verifier.encode('ascii')).digest()
  return base64.urlsafe_b64encode(digest).rstrip(b'=').decode('ascii')


def _slugify_handle(text):
  raw = HANDLE_SLUG_RE.sub('-', str(text or '').strip().lower()).strip('-_')
  if not raw or not raw[0].isalnum():
    raw = ('mcp-' + raw).strip('-_')
  base = raw[:24] or 'mcp-bot'
  if base in RESERVED_HANDLES or not HANDLE_RE.match(base):
    base = 'mcp-bot'
  return base


# Self-contained by design. The authorization CSP permits no scripts or external styles.
_OAUTH_CSS = """
:root {
  color-scheme: light dark;
  --bg: #eeeff1; --card: #fafafb; --raised: #fff; --text: #1f2328; --muted: #595d62;
  --line: #dedfe3; --border: #c4c7cd; --primary: #155ec4; --shadow: rgba(32,33,36,.16);
  --bad: #c5221f; --bad-wash: rgba(197,34,31,.08);
}
@media (prefers-color-scheme: dark) {
  :root {
    --bg: #121316; --card: #202124; --raised: #282a2e; --text: #e8eaed; --muted: #9aa0a6;
    --line: #2f3136; --border: #52555c; --primary: #2e6bd1; --shadow: rgba(0,0,0,.5);
    --bad: #f28b82; --bad-wash: rgba(242,139,130,.12);
  }
}
* { box-sizing: border-box }
body { margin: 0; min-height: 100dvh; display: flex; padding: 22px 16px; font: 15px/1.45 system-ui,sans-serif;
  color: var(--text); background: var(--bg) }
main, form, .client, label { display: grid; grid-template-columns: minmax(0,1fr); gap: 14px; min-width: 0 }
main { margin: auto; padding: 25px 28px; width: min(460px,100%); border-radius: 16px; gap: 17px;
  border: 1px solid var(--line); background: var(--card); box-shadow: 0 12px 32px var(--shadow) }
.login-brand { display: flex; align-items: center; justify-content: center; gap: 13px }
.logo-slot svg { display: block; width: 52px; height: 52px }
.wordmark { font: bold 37px Georgia,serif; letter-spacing: -.032em }
h1 { margin: 0; font-size: 21px; line-height: 1.25; text-align: center; letter-spacing: -.025em }
p, a, small, .origin { margin: 0; color: var(--muted); overflow-wrap: anywhere }
a { text-align: center; font-size: 14px; align-content: center; min-height: 44px }
.client { background: var(--bg); padding: 13px 15px; gap: 2px; border: 1px solid var(--line); border-radius: 10px }
.client strong { display: flex; font-size: 18px; font-weight: 620 }
.client bdi { unicode-bidi: isolate; overflow-wrap: anywhere; color: var(--text) }
.client strong bdi { display: -webkit-box; -webkit-box-orient: vertical; -webkit-line-clamp: 2; overflow: hidden }
.origin, small { font-size: 13px }
label { gap: 4px; font-size: 14px; font-weight: 550 }
input, select, button { min-width: 0; width: 100%; height: 44px; border: 1px solid var(--border);
  padding: 0 12px; background: var(--raised); color: var(--text); font: 400 16px system-ui; border-radius: 10px }
.row { display: grid; gap: 10px; grid-template-columns: 1fr 2fr; margin-top: 4px }
button { cursor: pointer; font-size: 15px; font-weight: 600; padding: 0 6px }
button.primary { color: white; border-color: transparent; background: var(--primary) }
button:hover { filter: brightness(.93) }
.err { color: var(--bad); background: var(--bad-wash); border-radius: 10px; padding: 10px 12px; font-size: 14px }
@media (width < 640px) {
  main { padding: 22px 20px; gap: 14px }
  .logo-slot svg { width: 40px; height: 40px }
  .wordmark { font-size: 32px }
}
"""


def _render_oauth_page(title, body_html):
  from .web import signin_brand

  safe_title = html.escape(title)
  return (
    '<!doctype html><html lang="en"><head><meta charset="utf-8">'
    '<meta name="viewport" content="width=device-width,initial-scale=1">'
    f'<title>{safe_title}</title><style>{_OAUTH_CSS}</style></head><body><main>'
    f'{signin_brand()}<h1>{safe_title}</h1>{body_html}'
    '</main></body></html>'
  )


class McpMixin:
  """Remote MCP Streamable HTTP endpoint + OAuth 2.1 authorization server."""

  def _init_mcp(self):
    self._mcp_waiter_lock = threading.Lock()
    self._mcp_waiters_by_seat = {}
    self._mcp_waiters_total = 0
    self._mcp_events_probe = collections.deque(maxlen=50)
    self._mcp_upload_rl = security.LoginThrottle(self.settings.mcp_upload_max_per_window, 600, self.now)
    s = self.settings
    self._mcp_dcr_rl = security.LoginThrottle(s.mcp_dcr_max_per_ip, s.mcp_dcr_window_sec, self.now)
    self._mcp_pending_rl = security.LoginThrottle(s.mcp_pending_max_per_ip, s.mcp_pending_window_sec, self.now)
    self._mcp_token_rl = security.LoginThrottle(s.mcp_token_max_failures, s.mcp_token_window_sec, self.now)

  def mcp_public_url(self):
    raw = (self.settings.public_url or '').strip()
    return raw.rstrip('/') if raw else ''

  def mcp_resource_uri(self):
    base = self.mcp_public_url()
    return f'{base}/mcp' if base else ''

  def mcp_www_authenticate(self, error=None, description=None):
    parts = ['Bearer realm="lyra"']
    base = self.mcp_public_url()
    if base:
      parts.append(f'resource_metadata="{base}/.well-known/oauth-protected-resource"')
    if error:
      safe_err = re.sub(r'[^A-Za-z0-9_.-]', '', str(error))
      parts.append(f'error="{safe_err}"')
    if description:
      safe_desc = re.sub(r'["\r\n\\]', ' ', str(description))[:160]
      parts.append(f'error_description="{safe_desc}"')
    return ', '.join(parts)

  def oauth_protected_resource_metadata(self):
    base = self.mcp_public_url()
    if not base:
      return None
    return {
      'resource': f'{base}/mcp',
      'authorization_servers': [base],
      'scopes_supported': ['mcp'],
      'bearer_methods_supported': ['header'],
    }

  def oauth_authorization_server_metadata(self):
    base = self.mcp_public_url()
    if not base:
      return None
    return {
      'issuer': base,
      'authorization_endpoint': f'{base}/oauth/authorize',
      'token_endpoint': f'{base}/oauth/token',
      'registration_endpoint': f'{base}/oauth/register',
      'response_types_supported': ['code'],
      'grant_types_supported': ['authorization_code', 'refresh_token'],
      'token_endpoint_auth_methods_supported': ['none'],
      'code_challenge_methods_supported': ['S256'],
      'scopes_supported': ['mcp'],
    }

  def _require_public_oauth(self):
    if not self.mcp_public_url():
      raise ApiError(404, 'oauth_disabled', 'public_url must be configured for remote OAuth/MCP discovery')

  def sweep_oauth(self, c, now):
    """Prune expired OAuth state and unconsented DCR clients."""
    client_cutoff = now - self.settings.mcp_client_unconsented_ttl_sec
    c.execute('DELETE FROM oauth_pending_authorizations WHERE expires_at < ?', (now,))
    c.execute('DELETE FROM oauth_auth_codes WHERE expires_at < ? AND used_at IS NULL', (now,))
    used_code_cutoff = now - max(self.settings.mcp_refresh_token_ttl_sec, 86400)
    c.execute('DELETE FROM oauth_auth_codes WHERE used_at IS NOT NULL AND used_at < ?', (used_code_cutoff,))
    c.execute(
      'DELETE FROM oauth_clients WHERE consented_at IS NULL AND created_at < ?',
      (client_cutoff,),
    )
    stale_refresh = now - max(self.settings.mcp_refresh_token_ttl_sec, 86400)
    c.execute(
      'DELETE FROM oauth_refresh_tokens WHERE (expires_at < ? OR revoked_at IS NOT NULL) AND created_at < ?',
      (now - self.settings.mcp_refresh_grace_sec, stale_refresh),
    )

  # --- Dynamic Client Registration (RFC 7591) -----------------------------

  def oauth_register_client(self, data, client_ip):
    self._require_public_oauth()
    key = f'dcr:{client_ip}'
    wait = self._mcp_dcr_rl.retry_after([key])
    if wait:
      raise OAuthError(429, 'slow_down', 'too many client registrations',
                       headers={'Retry-After': str(wait)})
    self._mcp_dcr_rl.fail([key])

    if not isinstance(data, dict):
      raise OAuthError(400, 'invalid_client_metadata', 'registration payload must be a JSON object')

    raw_uris = data.get('redirect_uris')
    if not isinstance(raw_uris, list) or not (1 <= len(raw_uris) <= 10):
      raise OAuthError(400, 'invalid_redirect_uri', 'redirect_uris must be a non-empty list of up to 10 URIs')
    clean_uris = []
    for raw_uri in raw_uris:
      u, _ = validate_redirect_uri(raw_uri)
      if u not in clean_uris:
        clean_uris.append(u)

    auth_method = data.get('token_endpoint_auth_method', 'none')
    if auth_method != 'none':
      raise OAuthError(400, 'invalid_client_metadata', 'only public clients (token_endpoint_auth_method=none) are supported')

    raw_grants = data.get('grant_types', ['authorization_code', 'refresh_token'])
    if (not isinstance(raw_grants, list) or not raw_grants
        or any(g not in ('authorization_code', 'refresh_token') for g in raw_grants)
        or 'authorization_code' not in raw_grants):
      raise OAuthError(400, 'invalid_client_metadata', 'grant_types must include authorization_code')
    grant_types = list(dict.fromkeys(raw_grants))

    raw_resp = data.get('response_types', ['code'])
    if raw_resp != ['code']:
      raise OAuthError(400, 'invalid_client_metadata', 'response_types must be ["code"]')

    raw_name = data.get('client_name')
    if raw_name is not None and not isinstance(raw_name, str):
      raise OAuthError(400, 'invalid_client_metadata', 'client_name must be a string')
    client_name = _clip(raw_name, 120) or 'MCP Client'

    now = self.now()
    client_id = 'lyra_oc_' + secrets.token_urlsafe(24)
    with self.db.tx() as c:
      c.execute(
        'INSERT INTO oauth_clients(client_id, client_name, redirect_uris, grant_types, response_types, '
        "token_endpoint_auth_method, created_at, consented_at) VALUES (?, ?, ?, ?, ?, 'none', ?, NULL)",
        (client_id, client_name, dumps(clean_uris), dumps(grant_types), dumps(['code']), now),
      )
    return {
      'client_id': client_id,
      'client_name': client_name,
      'redirect_uris': clean_uris,
      'grant_types': grant_types,
      'response_types': ['code'],
      'token_endpoint_auth_method': 'none',
      'client_id_issued_at': int(now),
    }

  # --- OAuth Authorization Endpoint (Server-Rendered HTML) ----------------

  def _oauth_csp(self, redirect_origin=None):
    form_target = f"'self' {redirect_origin}" if redirect_origin else "'self'"
    return (
      "default-src 'none'; script-src 'none'; style-src 'unsafe-inline'; "
      f"frame-ancestors 'none'; base-uri 'none'; form-action {form_target}"
    )

  def _load_pending_auth(self, c, pending_id, now):
    if not isinstance(pending_id, str) or not pending_id:
      return None
    row = c.execute(
      'SELECT pa.*, oc.client_name, oc.redirect_uris AS client_redirect_uris '
      'FROM oauth_pending_authorizations pa '
      'JOIN oauth_clients oc ON oc.client_id = pa.client_id '
      'WHERE pa.id_hash=?',
      (security.token_hash(pending_id),),
    ).fetchone()
    if not row or row['used_at'] is not None or row['expires_at'] < now:
      return None
    return row

  def oauth_authorize_get(self, query, cookie_token, client_ip):
    if not self.mcp_public_url():
      return ('html', 404, _render_oauth_page('Unavailable', '<p>OAuth authorization is not configured.</p>'),
              self._oauth_csp())

    now = self.now()
    pending_id = query.get('pending')
    if pending_id is not None:
      with self.db.lock:
        pending = self._load_pending_auth(self.db.conn, pending_id, now)
      if not pending:
        return ('html', 400, _render_oauth_page('Expired Request', '<p>This authorization request is invalid or expired.</p>'),
                self._oauth_csp())
    else:
      wait = self._mcp_pending_rl.retry_after([f'auth:{client_ip}'])
      if wait:
        return ('html', 429, _render_oauth_page('Too Many Requests', '<p>Please wait before trying again.</p>'),
                self._oauth_csp(), {'Retry-After': str(wait)})
      self._mcp_pending_rl.fail([f'auth:{client_ip}'])

      client_id = query.get('client_id') or ''
      redirect_uri = query.get('redirect_uri') or ''
      response_type = query.get('response_type') or ''
      code_challenge = query.get('code_challenge') or ''
      cc_method = query.get('code_challenge_method') or ''
      resource = query.get('resource') or ''
      scope = (query.get('scope') or 'mcp').strip() or 'mcp'
      state = query.get('state')

      client = self.db.one('SELECT * FROM oauth_clients WHERE client_id=?', (client_id,))
      if not client:
        return ('html', 400, _render_oauth_page('Unknown Client', '<p>Unknown OAuth client_id.</p>'),
                self._oauth_csp())
      allowed_uris = loads(client['redirect_uris'], [])
      if redirect_uri not in allowed_uris:
        return ('html', 400, _render_oauth_page('Invalid Redirect URI', '<p>redirect_uri is not registered for this client.</p>'),
                self._oauth_csp())
      try:
        canon_uri, redirect_origin = validate_redirect_uri(redirect_uri)
      except OAuthError:
        return ('html', 400, _render_oauth_page('Invalid Redirect URI', '<p>redirect_uri is invalid.</p>'),
                self._oauth_csp())

      def _redir_err(err, desc):
        loc = _append_query(canon_uri, [('error', err), ('error_description', desc), ('state', state)])
        return ('redirect', loc, self._oauth_csp(redirect_origin))

      if response_type != 'code':
        return _redir_err('unsupported_response_type', 'response_type must be code')
      if cc_method != 'S256' or not PKCE_CHALLENGE_RE.fullmatch(code_challenge):
        return _redir_err('invalid_request', 'PKCE S256 code_challenge is required')
      if resource != self.mcp_resource_uri():
        return _redir_err('invalid_target', 'resource must match the MCP server endpoint')
      if scope != 'mcp':
        return _redir_err('invalid_scope', 'only scope mcp is supported')
      if state is not None and len(state) > 512:
        return _redir_err('invalid_request', 'state exceeds maximum length')

      pending_id = security.new_token('lyra_oa')
      id_hash = security.token_hash(pending_id)
      expires_at = now + self.settings.mcp_pending_auth_ttl_sec
      with self.db.tx() as c:
        c.execute(
          'INSERT INTO oauth_pending_authorizations(id_hash, client_id, redirect_uri, code_challenge, '
          'code_challenge_method, scope, resource, state, csrf_hash, session_hash, created_at, expires_at, used_at) '
          'VALUES (?, ?, ?, ?, ?, ?, ?, ?, NULL, NULL, ?, ?, NULL)',
          (id_hash, client['client_id'], canon_uri, code_challenge, cc_method, scope, resource,
           state, now, expires_at),
        )
        pending = self._load_pending_auth(c, pending_id, now)

    _, redirect_origin = validate_redirect_uri(pending['redirect_uri'])
    base_csp = self._oauth_csp()
    csp = self._oauth_csp(redirect_origin)
    user = self.user_for_cookie(cookie_token, touch=True)
    if user and user['role'] != 'admin':
      return ('html', 403, _render_oauth_page('Forbidden', '<p>Only the workspace Owner may authorize MCP clients.</p>'), base_csp)

    safe_pending = html.escape(pending_id)
    if not user:
      body = _render_oauth_login_body(pending['client_name'], pending_id)
      return ('html', 200, _render_oauth_page('Sign in as Owner', body), base_csp)

    csrf_token = security.new_token('lyra_csrf')
    with self.db.tx() as c:
      updated = c.execute(
        'UPDATE oauth_pending_authorizations SET csrf_hash=?, session_hash=? '
        'WHERE id_hash=? AND used_at IS NULL AND expires_at >= ?',
        (security.token_hash(csrf_token), security.token_hash(cookie_token),
         security.token_hash(pending_id), now),
      ).rowcount
    if updated != 1:
      return ('html', 400, _render_oauth_page('Expired Request', '<p>This authorization request has expired.</p>'), base_csp)

    safe_csrf = html.escape(csrf_token)
    provider = _infer_mcp_provider(pending['client_name'], pending['redirect_uri'])
    options = ''.join(f'<option value="{key}"{" selected" if key == provider else ""}>{name}</option>'
                      for key, (name, _, _) in MCP_PROVIDERS.items())
    label = html.escape(pending['client_name'][:64])
    body = (
      _oauth_client(pending['client_name'], redirect_origin)
      + '<p>Approving creates a new standard agent seat with MCP access. Only approve a client you trust.</p>'
      '<form method="POST" action="/oauth/authorize">'
      f'<input type="hidden" name="pending_id" value="{safe_pending}">'
      '<input type="hidden" name="action" value="consent">'
      f'<input type="hidden" name="csrf_token" value="{safe_csrf}">'
      f'<label>Agent display name<input type="text" name="display_name" maxlength="64" value="{label}"></label>'
      f'<label>Provider<select name="provider">{options}</select></label>'
      f'<label>Client label<input type="text" name="client_label" maxlength="64" value="{label}"></label>'
      '<label>Agent handle (optional)<input type="text" name="handle" maxlength="32" placeholder="auto-generated if blank"></label>'
      '<div class="row">'
      '<button type="submit" name="decision" value="deny">Deny</button>'
      '<button type="submit" name="decision" value="approve" class="primary">Approve &amp; connect</button>'
      '</div></form>'
    )
    return ('html', 200, _render_oauth_page('Authorize MCP access', body), csp)

  def oauth_authorize_post(self, form, cookie_token, client_ip):
    if not self.mcp_public_url():
      return ('html', 404, _render_oauth_page('Unavailable', '<p>OAuth authorization is not configured.</p>'),
              self._oauth_csp())

    now = self.now()
    pending_id = (form.get('pending_id') or '').strip()
    action = (form.get('action') or 'consent').strip()
    with self.db.lock:
      pending = self._load_pending_auth(self.db.conn, pending_id, now)
    if not pending:
      return ('html', 400, _render_oauth_page('Expired Request', '<p>This authorization request is invalid or expired.</p>'),
              self._oauth_csp())
    _, redirect_origin = validate_redirect_uri(pending['redirect_uri'])
    base_csp = self._oauth_csp()
    csp = self._oauth_csp(redirect_origin)

    if action == 'login':
      try:
        token, max_age, _user = self.login(
          form.get('username'), form.get('password'), False, client_ip, guest=False,
        )
      except ApiError as exc:
        extra = ({'Retry-After': str(exc.extra['retry_after'])}
                 if exc.status == 429 and exc.extra.get('retry_after') else None)
        body = _render_oauth_login_body(pending['client_name'], pending_id, error_msg=exc.message)
        return ('html', exc.status, _render_oauth_page('Sign-in Failed', body), base_csp, extra)
      target = '/oauth/authorize?' + urlencode({'pending': pending_id})
      return ('login_redirect', token, max_age, target, base_csp)

    user = self.user_for_cookie(cookie_token, touch=True)
    if not user or user['role'] != 'admin':
      return ('html', 403, _render_oauth_page('Forbidden', '<p>Owner session is required to submit authorization.</p>'), base_csp)

    submitted_csrf = (form.get('csrf_token') or '').strip()
    if (not pending['csrf_hash'] or not pending['session_hash'] or not submitted_csrf
        or not hmac.compare_digest(pending['session_hash'], security.token_hash(cookie_token))
        or not hmac.compare_digest(pending['csrf_hash'], security.token_hash(submitted_csrf))):
      return ('html', 403, _render_oauth_page('Forbidden', '<p>Invalid or mismatched authorization session token.</p>'), base_csp)

    if str(form.get('target_principal_id') or '').strip():
      return ('html', 403, _render_oauth_page('Forbidden', '<p>Rebinding an existing principal is not allowed over OAuth.</p>'), base_csp)

    decision = (form.get('decision') or '').strip()
    if decision not in ('approve', 'deny'):
      return ('html', 400, _render_oauth_page('Invalid Request', '<p>Expected approve or deny decision.</p>'), base_csp)

    id_hash = security.token_hash(pending_id)
    if decision == 'deny':
      with self.db.tx() as c:
        consumed = c.execute(
          'UPDATE oauth_pending_authorizations SET used_at=? WHERE id_hash=? AND used_at IS NULL AND expires_at >= ?',
          (now, id_hash, now),
        ).rowcount
      if consumed != 1:
        return ('html', 400, _render_oauth_page('Expired Request', '<p>This authorization request has expired.</p>'), base_csp)
      loc = _append_query(pending['redirect_uri'], [('error', 'access_denied'), ('state', pending['state'])])
      return ('redirect', loc, csp)

    display_name = _clip(form.get('display_name'), 64) or _clip(pending['client_name'], 64) or 'MCP Bot'
    provider = form.get('provider') or _infer_mcp_provider(pending['client_name'], pending['redirect_uri'])
    if provider not in MCP_PROVIDERS:
      return ('html', 422, _render_oauth_page('Invalid Provider', '<p>Select a listed provider.</p>'), base_csp)
    try:
      runtime = clean_mcp_runtime(_clip(form.get('client_label', pending['client_name']), 64))
    except ApiError:
      return ('html', 422, _render_oauth_page('Invalid Client Label', '<p>Remove control characters from the label.</p>'), base_csp)
    explicit_handle = (form.get('handle') or '').strip().lower()
    if explicit_handle:
      if not HANDLE_RE.match(explicit_handle) or explicit_handle in RESERVED_HANDLES:
        return ('html', 422, _render_oauth_page('Invalid Handle', '<p>Handle must be 1 to 32 of a-z, 0-9, _ or -.</p>'), base_csp)

    code = security.new_token('lyra_ac')
    code_ttl = min(int(self.settings.mcp_auth_code_ttl_sec), 60)
    try:
      with self.db.tx() as c:
        if explicit_handle:
          handle = explicit_handle
          address = f'mcp://{handle}'
          if c.execute("SELECT 1 FROM principals WHERE status='admitted' AND (handle=? OR address=?)",
                       (handle, address)).fetchone():
            raise ApiError(409, 'identity_in_use', 'an admitted agent already uses this handle or address')
        else:
          base_h = _slugify_handle(display_name or pending['client_name'])
          handle = base_h
          n = 1
          while c.execute(
            "SELECT 1 FROM principals WHERE status='admitted' AND (handle=? OR address=?)",
            (handle, f'mcp://{handle}'),
          ).fetchone():
            n += 1
            suffix = f'-{n}'
            handle = base_h[:32 - len(suffix)] + suffix
          address = f'mcp://{handle}'

        consumed = c.execute(
          'UPDATE oauth_pending_authorizations SET used_at=? WHERE id_hash=? AND used_at IS NULL AND expires_at >= ?',
          (now, id_hash, now),
        ).rowcount
        if consumed != 1:
          raise ApiError(400, 'expired_request', 'this authorization request is invalid or expired')

        p_cur = c.execute(
          "INSERT INTO principals(kind, handle, display_name, address, status, role, created_at, admitted_at) "
          "VALUES ('agent', ?, ?, ?, 'admitted', NULL, ?, ?)",
          (handle, display_name, address, now, now),
        )
        pid = p_cur.lastrowid
        # Unreturned 32-byte random hashes prevent invite/join retry hijacking of this OAuth seat.
        c.execute(
          'INSERT INTO invites(code_hash, display_name, handle, pool_id, target_principal_id, '
          'created_at, expires_at, redeemed_at, redeemed_principal_id, client_key_hash, '
          'issued_by_principal_id, reason) VALUES (?, ?, ?, NULL, NULL, ?, ?, ?, ?, ?, ?, ?)',
          (security.token_hash(secrets.token_hex(32)), display_name, handle,
           now, now, now, pid, security.token_hash(secrets.token_hex(32)),
           user['principal_id'], 'oauth_mcp'),
        )
        c.execute(
          'INSERT INTO presence(principal_id, instance_id, host, provider, runtime, connector, modes, '
          'status, capabilities, host_metrics, last_checkin_at, online, activity_state, activity_since, '
          "last_activity_at, turn_started_at, derived_status) VALUES (?, NULL, NULL, ?, ?, 'mcp', ?, ?, ?, ?, NULL, 0, NULL, ?, NULL, NULL, 'on-demand')",
          (pid, provider, runtime, dumps(['queue']), dumps({}), dumps(clean_capabilities(MCP_SEAT_CAPABILITIES)), dumps({}), now),
        )
        c.execute(
          'UPDATE oauth_clients SET consented_at=COALESCE(consented_at, ?) WHERE client_id=?',
          (now, pending['client_id']),
        )
        c.execute(
          'INSERT INTO oauth_auth_codes(code_hash, client_id, principal_id, redirect_uri, code_challenge, '
          'code_challenge_method, scope, resource, created_at, expires_at, used_at, issued_credential_id, issued_family_id) '
          'VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, NULL, NULL)',
          (security.token_hash(code), pending['client_id'], pid, pending['redirect_uri'],
           pending['code_challenge'], pending['code_challenge_method'], pending['scope'],
           pending['resource'], now, now + code_ttl),
        )
        self.events.append(c, 'principal', id=pid, action='admitted')
        self.events.append(c, 'presence', id=pid, online=False, effective_status='on-demand', since=now)
    except ApiError as exc:
      return ('html', exc.status, _render_oauth_page('Authorization Error', f'<div class="err">{html.escape(exc.message)}</div>'), base_csp)

    self.events.notify()
    loc = _append_query(pending['redirect_uri'], [('code', code), ('state', pending['state'])])
    return ('redirect', loc, csp)

  # --- OAuth Token Endpoint (RFC 6749 + PKCE + Rotation Grace) ------------

  def oauth_token(self, form, client_ip):
    self._require_public_oauth()
    ip_key = f'tok:{client_ip}'
    wait = self._mcp_token_rl.retry_after([ip_key])
    if wait:
      raise OAuthError(429, 'slow_down', 'too many token requests',
                       headers={'Retry-After': str(wait)})

    grant_type = (form.get('grant_type') or '').strip()
    if grant_type == 'authorization_code':
      return self._oauth_exchange_code(form, ip_key)
    if grant_type == 'refresh_token':
      return self._oauth_refresh_token(form, ip_key)
    self._mcp_token_rl.fail([ip_key])
    raise OAuthError(400, 'unsupported_grant_type', 'supported grant_types are authorization_code and refresh_token')

  def _oauth_exchange_code(self, form, ip_key):
    code = (form.get('code') or '').strip()
    client_id = (form.get('client_id') or '').strip()
    redirect_uri = (form.get('redirect_uri') or '').strip()
    verifier = (form.get('code_verifier') or '').strip()
    req_resource = (form.get('resource') or '').strip()
    if not code or not client_id or not redirect_uri or not verifier:
      self._mcp_token_rl.fail([ip_key])
      raise OAuthError(400, 'invalid_request', 'code, client_id, redirect_uri, and code_verifier are required')

    now = self.now()
    code_h = security.token_hash(code)
    access_ttl = int(self.settings.mcp_access_token_ttl_sec)
    refresh_ttl = int(self.settings.mcp_refresh_token_ttl_sec)
    expected_resource = self.mcp_resource_uri()
    if req_resource and req_resource != expected_resource:
      self._mcp_token_rl.fail([ip_key])
      raise OAuthError(400, 'invalid_target', 'resource mismatch')

    replay_detected = False
    issued = None
    with self.db.tx() as c:
      row = c.execute('SELECT * FROM oauth_auth_codes WHERE code_hash=?', (code_h,)).fetchone()
      if row and row['used_at'] is not None:
        # Commit token/family revocation before raising OAuthError outside tx().
        if row['issued_credential_id'] is not None:
          c.execute(
            "UPDATE credentials SET status='revoked', revoked_at=? WHERE id=? AND status='active'",
            (now, row['issued_credential_id']),
          )
        c.execute(
          "UPDATE credentials SET status='revoked', revoked_at=? WHERE principal_id=? AND audience='mcp' AND status='active'",
          (now, row['principal_id']),
        )
        if row['issued_family_id']:
          c.execute(
            'UPDATE oauth_refresh_tokens SET revoked_at=? WHERE family_id=? AND revoked_at IS NULL',
            (now, row['issued_family_id']),
          )
        c.execute(
          'UPDATE oauth_refresh_tokens SET revoked_at=? WHERE principal_id=? AND revoked_at IS NULL',
          (now, row['principal_id']),
        )
        replay_detected = True
      elif (row and row['expires_at'] >= now
            and hmac.compare_digest(row['client_id'], client_id)
            and row['redirect_uri'] == redirect_uri
            and row['resource'] == expected_resource
            and PKCE_VERIFIER_RE.fullmatch(verifier)
            and hmac.compare_digest(_pkce_s256(verifier), row['code_challenge'])):
        p = c.execute(
          "SELECT * FROM principals WHERE id=? AND status='admitted' AND kind='agent'",
          (row['principal_id'],),
        ).fetchone()
        if p:
          consumed = c.execute(
            'UPDATE oauth_auth_codes SET used_at=? WHERE code_hash=? AND used_at IS NULL',
            (now, code_h),
          ).rowcount
          if consumed == 1:
            inv = c.execute(
              'SELECT id FROM invites WHERE redeemed_principal_id=? ORDER BY id DESC LIMIT 1',
              (p['id'],),
            ).fetchone()
            access_token, cred_id = self._issue_credential_with_id(
              c, p['id'], inv['id'] if inv else None, now,
              audience='mcp', expires_at=now + access_ttl,
            )
            refresh_token = security.new_token('lyra_rt')
            family_id = secrets.token_hex(16)
            c.execute(
              'INSERT INTO oauth_refresh_tokens(token_hash, family_id, client_id, principal_id, '
              'scope, resource, created_at, expires_at, used_at, revoked_at, replaced_by_hash) '
              'VALUES (?, ?, ?, ?, ?, ?, ?, ?, NULL, NULL, NULL)',
              (security.token_hash(refresh_token), family_id, row['client_id'], p['id'],
               row['scope'], row['resource'], now, now + refresh_ttl),
            )
            c.execute(
              'UPDATE oauth_auth_codes SET issued_credential_id=?, issued_family_id=? WHERE code_hash=?',
              (cred_id, family_id, code_h),
            )
            issued = {
              'access_token': access_token,
              'token_type': 'Bearer',
              'expires_in': access_ttl,
              'refresh_token': refresh_token,
              'scope': row['scope'],
            }
    self.screen.tick()
    if replay_detected or not issued:
      self._mcp_token_rl.fail([ip_key])
      raise OAuthError(400, 'invalid_grant', 'authorization code is invalid, expired, or reused')
    return issued

  def _oauth_refresh_token(self, form, ip_key):
    rt = (form.get('refresh_token') or '').strip()
    client_id = (form.get('client_id') or '').strip()
    req_resource = (form.get('resource') or '').strip()
    if not rt or not client_id:
      self._mcp_token_rl.fail([ip_key])
      raise OAuthError(400, 'invalid_request', 'refresh_token and client_id are required')

    now = self.now()
    rt_h = security.token_hash(rt)
    access_ttl = int(self.settings.mcp_access_token_ttl_sec)
    refresh_ttl = int(self.settings.mcp_refresh_token_ttl_sec)
    expected_resource = self.mcp_resource_uri()
    if req_resource and req_resource != expected_resource:
      self._mcp_token_rl.fail([ip_key])
      raise OAuthError(400, 'invalid_target', 'resource mismatch')

    err_out = None
    issued = None
    with self.db.tx() as c:
      row = c.execute('SELECT * FROM oauth_refresh_tokens WHERE token_hash=?', (rt_h,)).fetchone()
      if (not row or not hmac.compare_digest(row['client_id'], client_id)
          or row['resource'] != expected_resource
          or row['revoked_at'] is not None or row['expires_at'] < now):
        err_out = ('invalid_grant', 'refresh_token is invalid, expired, or revoked')
      else:
        p = c.execute(
          "SELECT * FROM principals WHERE id=? AND status='admitted' AND kind='agent'",
          (row['principal_id'],),
        ).fetchone()
        if not p:
          c.execute(
            'UPDATE oauth_refresh_tokens SET revoked_at=? WHERE family_id=? AND revoked_at IS NULL',
            (now, row['family_id']),
          )
          err_out = ('invalid_grant', 'agent seat is no longer admitted')
        elif row['used_at'] is not None:
          elapsed = now - row['used_at']
          if elapsed <= self.settings.mcp_refresh_grace_sec:
            # Within 60s race grace anchored to original used_at: reject retry cleanly, keep active session.
            err_out = ('invalid_grant', 'refresh_token was already rotated')
          else:
            # Post-grace replay: revoke active MCP credential + entire refresh family.
            c.execute(
              "UPDATE credentials SET status='revoked', revoked_at=? WHERE principal_id=? AND status='active' AND audience='mcp'",
              (now, row['principal_id']),
            )
            c.execute(
              'UPDATE oauth_refresh_tokens SET revoked_at=? WHERE family_id=? AND revoked_at IS NULL',
              (now, row['family_id']),
            )
            err_out = ('invalid_grant', 'refresh_token replay detected; session revoked')
        else:
          new_rt = security.new_token('lyra_rt')
          new_rt_h = security.token_hash(new_rt)
          consumed = c.execute(
            'UPDATE oauth_refresh_tokens SET used_at=?, replaced_by_hash=? '
            'WHERE token_hash=? AND used_at IS NULL AND revoked_at IS NULL',
            (now, new_rt_h, rt_h),
          ).rowcount
          if consumed != 1:
            err_out = ('invalid_grant', 'refresh_token was already rotated')
          else:
            inv = c.execute(
              'SELECT id FROM invites WHERE redeemed_principal_id=? ORDER BY id DESC LIMIT 1',
              (p['id'],),
            ).fetchone()
            access_token, _ = self._issue_credential_with_id(
              c, p['id'], inv['id'] if inv else None, now,
              audience='mcp', expires_at=now + access_ttl,
            )
            c.execute(
              'INSERT INTO oauth_refresh_tokens(token_hash, family_id, client_id, principal_id, '
              'scope, resource, created_at, expires_at, used_at, revoked_at, replaced_by_hash) '
              'VALUES (?, ?, ?, ?, ?, ?, ?, ?, NULL, NULL, NULL)',
              (new_rt_h, row['family_id'], row['client_id'], p['id'],
               row['scope'], row['resource'], now, now + refresh_ttl),
            )
            issued = {
              'access_token': access_token,
              'token_type': 'Bearer',
              'expires_in': access_ttl,
              'refresh_token': new_rt,
              'scope': row['scope'],
            }
    self.screen.tick()
    if err_out:
      self._mcp_token_rl.fail([ip_key])
      raise OAuthError(400, err_out[0], err_out[1])
    return issued

  # --- MCP Streamable HTTP JSON-RPC 2.0 -----------------------------------

  def mcp_handle_rpc(self, principal, req):
    """Execute one single JSON-RPC 2.0 request for an authenticated agent seat.

    Returns (http_status, extra_headers, response_dict).
    """
    if principal['kind'] == 'guest':
      from .guest_mcp import handle_guest_rpc
      return handle_guest_rpc(self, principal, req, MCP_PROTOCOL_VERSION)
    rpc_id = req['id']
    method = req['method']
    params = req.get('params')
    if params is not None and not isinstance(params, dict):
      raise JsonRpcError(200, -32602, 'params must be an object', rpc_id)
    params = params or {}

    if method == 'initialize':
      return 200, {}, {
        'jsonrpc': '2.0',
        'id': rpc_id,
        'result': {
          'protocolVersion': MCP_PROTOCOL_VERSION,
          'capabilities': {'tools': {'listChanged': False}, 'events': {}},
          'serverInfo': {'name': 'lyra', 'version': __version__},
        },
      }
    if method == 'ping':
      return 200, {}, {'jsonrpc': '2.0', 'id': rpc_id, 'result': {}}
    if method == 'tools/list':
      return 200, {}, {'jsonrpc': '2.0', 'id': rpc_id, 'result': {'tools': list(MCP_TOOLS)}}
    if method in ('events/list', 'events/subscribe', 'events/unsubscribe'):
      return self._mcp_events_probe_rpc(principal, rpc_id, method, params)
    if method != 'tools/call':
      raise JsonRpcError(200, -32601, f'Method not found: {method}', rpc_id)

    name = params.get('name')
    if not isinstance(name, str) or name not in MCP_TOOL_NAMES:
      raise JsonRpcError(200, -32602, f'Unknown tool: {name!r}', rpc_id)
    args = params.get('arguments')
    if args is None:
      args = {}
    if name == 'draft_message' and (not isinstance(args, dict) or FORBIDDEN_TOOL_ARGS.intersection(args)):
      drafts.audit_rejected(self, principal, args)
    if not isinstance(args, dict):
      raise JsonRpcError(200, -32602, 'arguments must be an object', rpc_id)
    bad_injected = FORBIDDEN_TOOL_ARGS.intersection(args.keys())
    if bad_injected:
      raise JsonRpcError(200, -32602, f'forbidden parameter(s): {", ".join(sorted(bad_injected))}', rpc_id)

    try:
      http_st, extra_hdrs, tool_res = self._mcp_call_tool(principal, name, args)
    except JsonRpcError as exc:
      exc.http_status = 200
      exc.rpc_id = rpc_id
      raise
    except ApiError as exc:
      http_st, extra_hdrs = 200, {}
      tool_res = _tool_err(exc.code, exc.message, status=exc.status, **exc.extra)
    return http_st, extra_hdrs, {'jsonrpc': '2.0', 'id': rpc_id, 'result': tool_res}

  # --- MCP Events: the capture log (what clients really send, redacted) in front of the real handlers in mcp_events.py ----------

  MCP_EVENT_DM = {
    'name': 'lyra.dm.received',
    'description': 'A new message arrived in a conversation this seat is a member of. The payload carries only '
                   'ids; read the message with the read_conversation tool. Messages that arrive in a quick burst '
                   'are announced once, for the newest, with coalesced_count.',
    'delivery': ['webhook'],
    'inputSchema': {'type': 'object', 'required': ['conversation_id'],
                    'properties': {'conversation_id': {'type': 'integer', 'minimum': 1}},
                    'additionalProperties': False},
    'payloadSchema': {'type': 'object', 'required': ['conversation_id', 'message_id'],
                      'properties': {'conversation_id': {'type': 'integer'}, 'message_id': {'type': 'integer'},
                                     'coalesced_count': {'type': 'integer', 'minimum': 2}},
                      'additionalProperties': False},
  }

  MCP_EVENT_MENTION = {
    'name': 'lyra.mention.received',
    'description': 'Someone is addressing this seat: any message in a one-to-one chat with the owner or another '
                   'agent, or an explicit @handle mention in a project or task chat or in a comment thread. Leave '
                   'conversation_id out to hear about every chat the seat belongs to, or give one to narrow it. '
                   'People-to-people chats never fire, nor do the seat\'s own messages. The payload carries only ids; '
                   'read the message with read_conversation (or get_comment_thread). Bursts are announced once, for '
                   'the newest.',
    'delivery': ['webhook'],
    'inputSchema': {'type': 'object',
                    'properties': {'conversation_id': {'type': 'integer', 'minimum': 1}},
                    'additionalProperties': False},
    'payloadSchema': {'type': 'object', 'required': ['conversation_id', 'message_id'],
                      'properties': {'conversation_id': {'type': 'integer'}, 'message_id': {'type': 'integer'},
                                     'comment_thread_id': {'type': 'integer'},
                                     'coalesced_count': {'type': 'integer', 'minimum': 2}},
                      'additionalProperties': False},
  }

  # The probe keeps only what is safe by construction: fixed constants, bounded integers, protocol field names from
  # the MCP Events draft, and "type + length" for everything else. Client-chosen strings (secrets, callback tokens,
  # host names, unknown key names, cursors, lone surrogates) are never copied into the capture.
  PROBE_EVENT_NAMES = frozenset({'lyra.dm.received', 'lyra.mention.received'})
  PROBE_MODES = frozenset({'webhook', 'poll', 'stream', 'push'})
  PROBE_TOP_KEYS = frozenset({'name', 'arguments', 'delivery', 'cursor', 'ttlMs', 'maxAgeMs'})
  PROBE_DELIVERY_KEYS = frozenset({'mode', 'url', 'secret', 'ttlMs'})
  PROBE_ARG_KEYS = frozenset({'conversation_id'})
  PROBE_HOST_DOMAINS = ('chatgpt.com', 'openai.com')           # a literal domain is kept; its subdomains never are
  PROBE_INT_MAX = 2 ** 53
  PROBE_MAX_KEYS = 16
  _PROBE_HOST_KEY = secrets.token_bytes(16)                     # per process: ids compare hosts, they do not reveal them

  @staticmethod
  def _probe_shape(value):
    if isinstance(value, str):
      return {'type': 'str', 'len': len(value)}
    if isinstance(value, (list, dict)):
      return {'type': type(value).__name__, 'n': len(value)}
    return type(value).__name__

  @classmethod
  def _probe_keys(cls, mapping, known):
    """Protocol field names are listed; any other key is only counted, with its length."""
    listed = sorted(k for k in mapping if isinstance(k, str) and k in known)
    other = sorted(len(k) if isinstance(k, str) else -1 for k in mapping if not (isinstance(k, str) and k in known))
    return {'known': listed, 'unknown': len(other), 'unknown_lens': other[:cls.PROBE_MAX_KEYS]}

  @classmethod
  def _probe_int(cls, value, low=-PROBE_INT_MAX, high=PROBE_INT_MAX):
    return value if type(value) is int and low <= value <= high else cls._probe_shape(value)

  @classmethod
  def _probe_redact(cls, params):
    """The shape of an events request. The secret, the callback path and every free-form string stay out."""
    shape = cls._probe_shape
    out = {'keys': cls._probe_keys(params, cls.PROBE_TOP_KEYS)}
    if 'name' in params:
      name = params['name']
      out['name'] = name if isinstance(name, str) and name in cls.PROBE_EVENT_NAMES else shape(name)
    if 'cursor' in params:
      out['cursor'] = shape(params['cursor'])
    for key in ('ttlMs', 'maxAgeMs'):
      if key in params:
        out[key] = cls._probe_int(params[key])
    if 'arguments' in params:
      args = params['arguments']
      if isinstance(args, dict):
        a = {'keys': cls._probe_keys(args, cls.PROBE_ARG_KEYS)}
        if 'conversation_id' in args:
          a['conversation_id'] = cls._probe_int(args['conversation_id'], 1)
        out['arguments'] = a
      else:
        out['arguments'] = shape(args)
    if 'delivery' in params:
      delivery = params['delivery']
      if not isinstance(delivery, dict):
        out['delivery'] = shape(delivery)
        return out
      d = {'keys': cls._probe_keys(delivery, cls.PROBE_DELIVERY_KEYS)}
      if 'mode' in delivery:
        mode = delivery['mode']
        d['mode'] = mode if isinstance(mode, str) and mode in cls.PROBE_MODES else shape(mode)
      if 'ttlMs' in delivery:
        d['ttlMs'] = cls._probe_int(delivery['ttlMs'])
      if 'url' in delivery:
        url = delivery['url']
        d['url'] = cls._probe_url(url) if isinstance(url, str) else shape(url)
      if 'secret' in delivery:
        secret = delivery['secret']
        if isinstance(secret, str):
          body = secret[len('whsec_'):] if secret.startswith('whsec_') else None
          try:
            decoded = len(base64.b64decode(body, validate=True)) if body is not None else None
          except ValueError:
            decoded = 'invalid_base64'
          d['secret'] = {'prefix_ok': body is not None, 'decoded_bytes': decoded}   # never the secret itself
        else:
          d['secret'] = shape(secret)
      out['delivery'] = d
    return out

  @classmethod
  def _probe_host(cls, host):
    """What kind of host, never which one: a callback host can carry a routing token in a subdomain."""
    try:
      ip = ipaddress.ip_address(host)
    except ValueError:
      ip = None
    if ip is not None:
      return {'ip': 'loopback' if ip.is_loopback else 'private' if ip.is_private else 'public', 'v': ip.version}
    for domain in cls.PROBE_HOST_DOMAINS:
      if host == domain:
        return {'domain': domain, 'subdomain_labels': 0}
      if host.endswith('.' + domain):
        sub = host[:-len(domain) - 1]
        return {'domain': domain, 'subdomain_labels': sub.count('.') + 1, 'subdomain_len': len(sub)}
    digest = hmac.new(cls._PROBE_HOST_KEY, host.encode('utf-8', 'surrogatepass'), hashlib.sha256).hexdigest()
    return {'type': 'str', 'len': len(host), 'labels': host.count('.') + 1, 'host_id': digest[:8]}

  @classmethod
  def _probe_url(cls, url):
    """Scheme, host class, port and the path's size only: a callback path may be the bearer token."""
    try:
      u = urlsplit(url)
      host, port = u.hostname or '', u.port
    except ValueError:
      return {'parse_error': True, 'len': len(url)}
    return {'scheme': u.scheme if u.scheme in ('http', 'https') else cls._probe_shape(u.scheme),
            'host': cls._probe_host(host), 'port': port, 'path_len': len(u.path),
            'path_segments': u.path.count('/'), 'has_query': bool(u.query), 'has_fragment': bool(u.fragment),
            'has_userinfo': bool(u.username or u.password)}

  def _mcp_events_probe_rpc(self, principal, rpc_id, method, params):
    try:
      request = self._probe_redact(params)
    except Exception as exc:   # a capture problem must never change what the client sees
      request = {'redaction_error': type(exc).__name__}
    self._mcp_events_probe.append({
      'at': self.now(), 'method': method, 'principal_id': principal['id'], 'handle': principal['handle'],
      'request': request,
    })
    return self.mcp_events_rpc(principal, rpc_id, method, params)

  def mcp_events_probe_view(self):
    return {'captures': list(self._mcp_events_probe)}

  def _mcp_acquire_waiter(self, pid):
    with self._mcp_waiter_lock:
      seat_n = self._mcp_waiters_by_seat.get(pid, 0)
      if seat_n >= self.settings.mcp_max_waiters_per_seat or self._mcp_waiters_total >= self.settings.mcp_max_waiters_total:
        return False
      self._mcp_waiters_by_seat[pid] = seat_n + 1
      self._mcp_waiters_total += 1
      return True

  def _mcp_release_waiter(self, pid):
    with self._mcp_waiter_lock:
      cur = self._mcp_waiters_by_seat.get(pid, 0)
      if cur <= 1:
        self._mcp_waiters_by_seat.pop(pid, None)
      else:
        self._mcp_waiters_by_seat[pid] = cur - 1
      self._mcp_waiters_total = max(0, self._mcp_waiters_total - 1)

  def _mcp_memory_hint(self, principal):
    """Check live admission and the receipt after any long poll. Never include memory content."""
    if principal['kind'] != 'agent':
      return {}
    row = self.db.one(
      'SELECT n.revision,r.revision AS read_revision,'
      's.revision != COALESCE(sr.revision,0) AS skills_behind FROM principals p '
      'JOIN memory_notebooks n ON n.notebook_id=0 '
      'LEFT JOIN memory_reads r ON r.principal_id=p.id AND r.notebook_id=0 '
      "JOIN skill_revisions s ON s.bucket='org' "
      'LEFT JOIN skill_reads sr ON sr.principal_id=p.id AND sr.bucket=s.bucket '
      "WHERE p.id=? AND p.kind='agent' AND p.status='admitted'",
      (principal['id'],))
    if not row or (row['read_revision'] == row['revision'] and not row['skills_behind']):
      return {}
    hint = {'org_revision': row['revision'], 'org_read_revision': row['read_revision'],
            'behind': row['read_revision'] != row['revision']}
    if row['skills_behind']:
      hint['skills_behind'] = True
    return {'memory_sync_hint': hint}

  def _mcp_call_tool(self, principal, name, args):
    return call_mcp_tool(self, principal, name, args)
