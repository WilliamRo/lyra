# =============================================================================
# mcp.py: Universal Remote MCP Bridge (Streamable HTTP 2025-06-18 & OAuth 2.1).
# =============================================================================

import base64
import hashlib
import hmac
import html
import ipaddress
import json
import math
import re
import secrets
import threading
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from . import __version__, security
from .db import dumps, loads
from .events import ApiError
from .registry import HANDLE_RE, RESERVED_HANDLES, clean_capabilities, clean_mcp_runtime, _clip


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

FORBIDDEN_TOOL_ARGS = frozenset({
  'principal_id', 'admin', 'is_admin', 'role', 'include_all',
  'actor_id', 'sender_id', 'viewer_id', 'can_read_all',
})

MCP_TOOLS = (
  {
    'name': 'list_conversations',
    'description': 'List conversations this agent belongs to.',
    'inputSchema': {
      'type': 'object',
      'properties': {},
      'additionalProperties': False,
    },
  },
  {
    'name': 'read_conversation',
    'description': 'Read recent messages from a conversation this agent belongs to.',
    'inputSchema': {
      'type': 'object',
      'properties': {
        'conversation_id': {'type': 'integer', 'minimum': 1},
        'after': {'type': 'integer', 'minimum': 0},
        'before': {'type': 'integer', 'minimum': 1},
        'limit': {'type': 'integer', 'minimum': 1, 'maximum': 100, 'default': 50},
      },
      'required': ['conversation_id'],
      'additionalProperties': False,
    },
  },
  {
    'name': 'get_pending_messages',
    'description': 'Claim waiting deliveries for this agent, optionally long-polling up to 55 seconds.',
    'inputSchema': {
      'type': 'object',
      'properties': {
        'wait': {'type': 'number', 'minimum': 0, 'maximum': 55, 'default': 0},
        'limit': {'type': 'integer', 'minimum': 1, 'maximum': 10, 'default': 1},
        'coalesce_conv': {'type': 'boolean', 'default': False},
      },
      'additionalProperties': False,
    },
  },
  {
    'name': 'send_message',
    'description': 'Send a message to a recipient handle/address or existing conversation.',
    'inputSchema': {
      'type': 'object',
      'properties': {
        'to': {'type': 'string'},
        'conversation_id': {'type': 'integer', 'minimum': 1},
        'body': {'type': 'string'},
        'mode': {'type': 'string', 'enum': ['queue', 'jump']},
        'client_msg_id': {'type': 'string'},
      },
      'required': ['body'],
      'additionalProperties': False,
    },
  },
  {
    'name': 'reply_message',
    'description': 'Reply to an existing message in a conversation.',
    'inputSchema': {
      'type': 'object',
      'properties': {
        'message_id': {'type': 'integer', 'minimum': 1},
        'body': {'type': 'string'},
        'mode': {'type': 'string', 'enum': ['queue', 'jump']},
        'client_msg_id': {'type': 'string'},
      },
      'required': ['message_id', 'body'],
      'additionalProperties': False,
    },
  },
  {
    'name': 'react_message',
    'description': 'Add or remove an emoji reaction on a message in a joined conversation.',
    'inputSchema': {
      'type': 'object',
      'properties': {
        'message_id': {'type': 'integer', 'minimum': 1},
        'emoji': {'type': 'string'},
        'add': {'type': 'boolean', 'default': True},
      },
      'required': ['message_id', 'emoji'],
      'additionalProperties': False,
    },
  },
  {
    'name': 'ack_message',
    'description': 'Acknowledge a claimed message delivery lease.',
    'inputSchema': {
      'type': 'object',
      'properties': {
        'lease_id': {'type': 'string'},
        'outcome': {'type': 'string', 'enum': ['delivered', 'unconfirmed', 'failed'], 'default': 'delivered'},
        'reason': {'type': 'string'},
      },
      'required': ['lease_id'],
      'additionalProperties': False,
    },
  },
  {
    'name': 'list_tasks',
    'description': 'List project tasks visible on the board with sanitized metadata.',
    'inputSchema': {
      'type': 'object',
      'properties': {
        'project_id': {'type': 'integer', 'minimum': 1},
        'status': {'type': 'string'},
        'assigned_to_me': {'type': 'boolean', 'default': False},
      },
      'additionalProperties': False,
    },
  },
  {
    'name': 'get_task',
    'description': 'Get details for one project task by ID with sanitized metadata.',
    'inputSchema': {
      'type': 'object',
      'properties': {
        'task_id': {'type': 'integer', 'minimum': 1},
      },
      'required': ['task_id'],
      'additionalProperties': False,
    },
  },
)
MCP_TOOL_NAMES = frozenset(t['name'] for t in MCP_TOOLS)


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


class JsonRpcError(Exception):
  """JSON-RPC 2.0 protocol error."""

  def __init__(self, http_status, code, message, rpc_id=None, headers=None):
    super().__init__(message)
    self.http_status = http_status
    self.code = code
    self.message = message
    self.rpc_id = rpc_id
    self.headers = dict(headers or {})

  def payload(self):
    return {
      'jsonrpc': '2.0',
      'id': self.rpc_id,
      'error': {'code': self.code, 'message': self.message},
    }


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


def _render_oauth_login_body(client_name, pending_id, error_msg=None):
  client_label = html.escape(client_name)
  safe_pending = html.escape(pending_id)
  pending_q = urlencode({'pending': pending_id})
  err_block = f'<div class="err">{html.escape(error_msg)}</div>' if error_msg else ''
  return (
    err_block
    + f'<p>Sign in as the workspace Owner to authorize <strong>{client_label}</strong> '
    'to connect as a dedicated Lyra agent seat.</p>'
    f'<p><a class="btn" href="/oauth/authorize?{html.escape(pending_q)}">Continue with existing Owner session</a></p>'
    '<form method="POST" action="/oauth/authorize">'
    f'<input type="hidden" name="pending_id" value="{safe_pending}">'
    '<input type="hidden" name="action" value="login">'
    '<label>Username<input type="text" name="username" required autocomplete="username"></label>'
    '<label>Password<input type="password" name="password" required autocomplete="current-password"></label>'
    '<div class="row"><button type="submit" class="primary">Sign in &amp; Continue</button></div>'
    '</form>'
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


def _tool_ok(data):
  text = json.dumps(data, ensure_ascii=False)
  res = {'content': [{'type': 'text', 'text': text}], 'isError': False}
  if isinstance(data, dict):
    res['structuredContent'] = data
  return res


def _tool_err(code, message, *, status=None, **extra):
  payload = ({'status': status} if status is not None else {}) | {'error': code, 'message': message, **extra}
  return {
    'content': [{'type': 'text', 'text': json.dumps(payload, ensure_ascii=False)}],
    'structuredContent': payload,
    'isError': True,
  }


def _req_pos_int(args, key):
  val = args.get(key)
  if type(val) is not int or not (1 <= val < 2**63):
    raise JsonRpcError(200, -32602, f'{key} must be a positive integer')
  return val


def _opt_nonneg_int(args, key, *, minimum=0, maximum=2**63 - 1):
  if key not in args or args[key] is None:
    return None
  val = args[key]
  if type(val) is not int or not (minimum <= val <= maximum):
    raise JsonRpcError(200, -32602, f'{key} must be an integer between {minimum} and {maximum}')
  return val


def _render_oauth_page(title, body_html):
  safe_title = html.escape(title)
  return (
    '<!doctype html><html lang="en"><head><meta charset="utf-8">'
    '<meta name="viewport" content="width=device-width,initial-scale=1">'
    f'<title>{safe_title}</title>'
    '<style>'
    'body{font-family:system-ui,-apple-system,sans-serif;background:#f6f7f9;color:#1f2328;'
    'margin:0;padding:2rem 1rem;display:flex;justify-content:center}'
    'main{background:#fff;border:1px solid #d0d7de;border-radius:12px;max-width:460px;'
    'width:100%;padding:1.5rem;box-sizing:border-box}'
    'h1{font-size:1.15rem;margin:0 0 .75rem}'
    'p{margin:.5rem 0;line-height:1.45;font-size:.94rem}'
    'label{display:block;font-size:.86rem;font-weight:600;margin-top:.85rem}'
    'input,select{width:100%;box-sizing:border-box;padding:.55rem .65rem;margin-top:.25rem;'
    'border:1px solid #cbd5e1;border-radius:8px;font-size:.95rem}'
    '.row{display:flex;gap:.6rem;margin-top:1.1rem}'
    'button,a.btn{display:inline-block;padding:.55rem .95rem;border-radius:8px;border:1px solid #cbd5e1;'
    'background:#fff;color:#1f2328;font-size:.92rem;font-weight:600;text-decoration:none;cursor:pointer}'
    'button.primary{background:#1f2328;color:#fff;border-color:#1f2328}'
    '.meta{background:#f6f8fa;border:1px solid #e3e5e8;border-radius:8px;padding:.7rem .85rem;font-size:.86rem}'
    '.err{background:#faeeed;border:1px solid #d69b96;color:#8f2e28;border-radius:8px;padding:.65rem .8rem;margin:.75rem 0;font-size:.88rem}'
    '</style></head><body><main>'
    f'<h1>{safe_title}</h1>{body_html}'
    '</main></body></html>'
  )


class McpMixin:
  """Remote MCP Streamable HTTP endpoint + OAuth 2.1 authorization server."""

  def _init_mcp(self):
    self._mcp_waiter_lock = threading.Lock()
    self._mcp_waiters_by_seat = {}
    self._mcp_waiters_total = 0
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

    client_label = html.escape(pending['client_name'])
    safe_pending = html.escape(pending_id)
    if not user:
      body = _render_oauth_login_body(pending['client_name'], pending_id)
      return ('html', 200, _render_oauth_page('Sign in to Lyra', body), base_csp)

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
    safe_origin = html.escape(redirect_origin)
    provider = _infer_mcp_provider(pending['client_name'], pending['redirect_uri'])
    options = ''.join(f'<option value="{key}"{" selected" if key == provider else ""}>{name}</option>'
                      for key, (name, _, _) in MCP_PROVIDERS.items())
    label = html.escape(pending['client_name'][:64])
    body = (
      f'<div class="meta"><strong>Client:</strong> {client_label}<br>'
      f'<strong>Redirect:</strong> {safe_origin}<br>'
      '<strong>Seat granted:</strong> New standard agent seat (<code>role=NULL</code>, <code>mcp</code> scope)</div>'
      '<form method="POST" action="/oauth/authorize">'
      f'<input type="hidden" name="pending_id" value="{safe_pending}">'
      '<input type="hidden" name="action" value="consent">'
      f'<input type="hidden" name="csrf_token" value="{safe_csrf}">'
      f'<label>Agent display name<input type="text" name="display_name" maxlength="64" value="{client_label}"></label>'
      f'<label>Provider<select name="provider">{options}</select></label>'
      f'<label>Client label<input type="text" name="client_label" maxlength="64" value="{label}"></label>'
      '<label>Agent handle (optional)<input type="text" name="handle" maxlength="32" placeholder="auto-generated if blank"></label>'
      '<div class="row">'
      '<button type="submit" name="decision" value="approve" class="primary">Approve &amp; Connect</button>'
      '<button type="submit" name="decision" value="deny">Deny</button>'
      '</div></form>'
    )
    return ('html', 200, _render_oauth_page('Authorize MCP Connection', body), csp)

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
          (pid, provider, runtime, dumps(['queue']), dumps({}), dumps(clean_capabilities(None)), dumps({}), now),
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
    if err_out:
      self._mcp_token_rl.fail([ip_key])
      raise OAuthError(400, err_out[0], err_out[1])
    return issued

  # --- MCP Streamable HTTP JSON-RPC 2.0 -----------------------------------

  def mcp_handle_rpc(self, principal, req):
    """Execute one single JSON-RPC 2.0 request for an authenticated agent seat.

    Returns (http_status, extra_headers, response_dict).
    """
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
          'capabilities': {'tools': {'listChanged': False}},
          'serverInfo': {'name': 'lyra', 'version': __version__},
        },
      }
    if method == 'ping':
      return 200, {}, {'jsonrpc': '2.0', 'id': rpc_id, 'result': {}}
    if method == 'tools/list':
      return 200, {}, {'jsonrpc': '2.0', 'id': rpc_id, 'result': {'tools': list(MCP_TOOLS)}}
    if method != 'tools/call':
      raise JsonRpcError(200, -32601, f'Method not found: {method}', rpc_id)

    name = params.get('name')
    if not isinstance(name, str) or name not in MCP_TOOL_NAMES:
      raise JsonRpcError(200, -32602, f'Unknown tool: {name!r}', rpc_id)
    args = params.get('arguments')
    if args is None:
      args = {}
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

  def _mcp_check_allowed_args(self, name, args, allowed):
    extra = set(args.keys()) - allowed
    if extra:
      raise JsonRpcError(200, -32602, f'unexpected argument(s) for {name}: {", ".join(sorted(extra))}')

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

  def _mcp_call_tool(self, principal, name, args):
    if name == 'list_conversations':
      self._mcp_check_allowed_args(name, args, frozenset())
      convs = self.conversations_for(principal, include_all=False)
      return 200, {}, _tool_ok({'conversations': convs})

    if name == 'read_conversation':
      self._mcp_check_allowed_args(name, args, frozenset({'conversation_id', 'after', 'before', 'limit'}))
      cid = _req_pos_int(args, 'conversation_id')
      after = _opt_nonneg_int(args, 'after', minimum=0)
      before = _opt_nonneg_int(args, 'before', minimum=1)
      limit = _opt_nonneg_int(args, 'limit', minimum=1, maximum=100)
      data = self.conversation_messages(
        principal, cid, after=0 if after is None else after, before=before,
        limit=50 if limit is None else min(limit, 100), include_all=False,
      )
      return 200, {}, _tool_ok(data)

    if name == 'get_pending_messages':
      self._mcp_check_allowed_args(name, args, frozenset({'wait', 'limit', 'coalesce_conv'}))
      raw_wait = args.get('wait', 0)
      if isinstance(raw_wait, bool) or not isinstance(raw_wait, (int, float)) or not math.isfinite(raw_wait) or raw_wait < 0:
        raise JsonRpcError(200, -32602, 'wait must be a finite non-negative number')
      capped_wait = min(float(raw_wait), 55.0)
      limit = _opt_nonneg_int(args, 'limit', minimum=1, maximum=10)
      limit = 1 if limit is None else limit
      coalesce = args.get('coalesce_conv', False)
      if type(coalesce) is not bool:
        raise JsonRpcError(200, -32602, 'coalesce_conv must be a boolean')

      if capped_wait > 0:
        if not self._mcp_acquire_waiter(principal['id']):
          return 429, {'Retry-After': '5'}, _tool_err(
            'too_many_waiters', 'concurrent get_pending_messages waiter limit reached',
            status=429, retry_after=5,
          )
        try:
          res = self.claim(principal, wait=capped_wait, limit=limit, coalesce_conv=coalesce, always_batch=True)
        finally:
          self._mcp_release_waiter(principal['id'])
      else:
        res = self.claim(principal, wait=0, limit=limit, coalesce_conv=coalesce, always_batch=True)

      if res.get('reason') == 'held':
        return 200, {}, _tool_ok({
          'held': True, 'reason': 'held', 'messages': [], 'remaining_waiting': 0,
          'retry_after_ms': res.get('retry_after_ms', 5000),
        })
      items = res.get('items') or []
      return 200, {}, _tool_ok({
        'held': False,
        **({'reason': res['reason']} if not items and res.get('reason') else {}),
        'messages': items,
        'remaining_waiting': res.get('remaining_waiting', 0),
      })

    if name == 'send_message':
      if 'attachment_ids' in args:
        raise JsonRpcError(200, -32602, 'attachment_ids is not supported on send_message')
      self._mcp_check_allowed_args(name, args, frozenset({'to', 'conversation_id', 'body', 'mode', 'client_msg_id'}))
      body = args.get('body')
      if not isinstance(body, str):
        raise JsonRpcError(200, -32602, 'body must be a string')
      to = args.get('to')
      cid = _opt_nonneg_int(args, 'conversation_id', minimum=1)
      if to is not None and not isinstance(to, str):
        raise JsonRpcError(200, -32602, 'to must be a string')
      if not to and cid is None:
        raise JsonRpcError(200, -32602, 'to or conversation_id is required')
      mode = args.get('mode')
      if mode is not None and not isinstance(mode, str):
        raise JsonRpcError(200, -32602, 'mode must be a string')
      client_msg_id = args.get('client_msg_id')
      if client_msg_id is not None and not isinstance(client_msg_id, str):
        raise JsonRpcError(200, -32602, 'client_msg_id must be a string')
      res = self.send(principal, to=to, body=body, mode=mode, client_msg_id=client_msg_id, conversation_id=cid)
      return 200, {}, _tool_ok(res)

    if name == 'reply_message':
      if 'attachment_ids' in args:
        raise JsonRpcError(200, -32602, 'attachment_ids is not supported on reply_message')
      self._mcp_check_allowed_args(name, args, frozenset({'message_id', 'body', 'mode', 'client_msg_id'}))
      mid = _req_pos_int(args, 'message_id')
      body = args.get('body')
      if not isinstance(body, str):
        raise JsonRpcError(200, -32602, 'body must be a string')
      mode = args.get('mode')
      if mode is not None and not isinstance(mode, str):
        raise JsonRpcError(200, -32602, 'mode must be a string')
      client_msg_id = args.get('client_msg_id')
      if client_msg_id is not None and not isinstance(client_msg_id, str):
        raise JsonRpcError(200, -32602, 'client_msg_id must be a string')
      res = self.reply(principal, mid, body, mode=mode, client_msg_id=client_msg_id)
      return 200, {}, _tool_ok(res)

    if name == 'react_message':
      self._mcp_check_allowed_args(name, args, frozenset({'message_id', 'emoji', 'add'}))
      mid = _req_pos_int(args, 'message_id')
      emoji = args.get('emoji')
      if not isinstance(emoji, str) or not emoji:
        raise JsonRpcError(200, -32602, 'emoji must be a non-empty string')
      add = args.get('add', True)
      if type(add) is not bool:
        raise JsonRpcError(200, -32602, 'add must be a boolean')
      res = self.react(principal, mid, emoji, add=add)
      return 200, {}, _tool_ok(res)

    if name == 'ack_message':
      self._mcp_check_allowed_args(name, args, frozenset({'lease_id', 'outcome', 'reason'}))
      lease_id = args.get('lease_id')
      if not isinstance(lease_id, str) or not lease_id.strip():
        raise JsonRpcError(200, -32602, 'lease_id must be a non-empty string')
      outcome = args.get('outcome', 'delivered')
      if not isinstance(outcome, str):
        raise JsonRpcError(200, -32602, 'outcome must be a string')
      reason = args.get('reason')
      if reason is not None and not isinstance(reason, str):
        raise JsonRpcError(200, -32602, 'reason must be a string')
      res = self.ack(principal, lease_id.strip(), outcome, reason=reason)
      return 200, {}, _tool_ok(res)

    if name == 'list_tasks':
      self._mcp_check_allowed_args(name, args, frozenset({'project_id', 'status', 'assigned_to_me'}))
      pid = _opt_nonneg_int(args, 'project_id', minimum=1)
      status = args.get('status')
      if status is not None and not isinstance(status, str):
        raise JsonRpcError(200, -32602, 'status must be a string')
      assigned_to_me = args.get('assigned_to_me', False)
      if type(assigned_to_me) is not bool:
        raise JsonRpcError(200, -32602, 'assigned_to_me must be a boolean')
      with self.db.lock:
        projects = self.projects_view(project_id=pid, actor=principal, admin=False, allow_read_all=False)
        tasks = []
        for proj in projects:
          for t in proj.get('tasks') or ():
            tasks.append({**t, 'project_name': proj['name']})
        self._scrub_agent_task_views(self.db.conn, principal, tasks)
      if status is not None:
        tasks = [t for t in tasks if t.get('status') == status]
      if assigned_to_me:
        tasks = [t for t in tasks if any(a.get('id') == principal['id'] for a in (t.get('assignees') or ()))]
      return 200, {}, _tool_ok({'tasks': tasks})

    if name == 'get_task':
      self._mcp_check_allowed_args(name, args, frozenset({'task_id'}))
      tid = _req_pos_int(args, 'task_id')
      with self.db.lock:
        trow = self.db.conn.execute('SELECT project_id FROM tasks WHERE id=?', (tid,)).fetchone()
        if not trow:
          return 200, {}, _tool_err('no_task', 'unknown task', status=404)
        projects = self.projects_view(project_id=trow['project_id'], actor=principal, admin=False, allow_read_all=False)
        found = None
        for proj in projects:
          for t in proj.get('tasks') or ():
            if t.get('id') == tid:
              found = {**t, 'project_name': proj['name']}
              break
          if found:
            break
        if not found:
          return 200, {}, _tool_err('no_task', 'unknown task', status=404)
        self._scrub_agent_task_views(self.db.conn, principal, [found])
      return 200, {}, _tool_ok({'task': found})

    raise JsonRpcError(200, -32602, f'Unknown tool: {name!r}')
