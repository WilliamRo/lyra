# =============================================================================
# web.py: Stdlib HTTP(S) front end: routing, auth, static files, SSE.
# =============================================================================

import base64
from contextlib import nullcontext
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import hashlib
from importlib import resources
import ipaddress
import json
import logging
from pathlib import PurePosixPath
import re
import socket
import ssl
import time
from urllib.parse import parse_qs, quote, unquote, urlsplit

from . import screen_capture, screen_picture
from .attachments import (
  FILE_TYPES, WIDGET_GUEST_MAX_BYTES, WIDGET_GUEST_MAX_FILES, _SHA256_RE, file_upload, is_large_row,
  shell_attachment_limits, shell_upload_limit, thumbnail_filename,
)
from .accounts import COOKIE_NAME
from .atrium_bar import RUNWAY_BODY_BYTES
from .calendar import calendar_allowed
from .config import is_loopback
from .events import ApiError
from .widgets import HTML_LIMIT
from .favorites import favorite_audience
from . import drafts, read_scope, widget_shares
from .mcp import JsonRpcError, OAuthError
from .ci import MAX_BODY_BYTES as CI_MAX_BODY_BYTES
from .security import token_hash
from .guest_stream import GuestStream
from .large_files import OPENABLE_TYPES, PART_BYTES, parse_range
from . import guest_redact
from .guest_views import guest_comment_thread, guest_message, guest_pin, guest_run
from .guest_tokens import guest_api_error, guest_identity, guest_sse_slot_cancelled, invalid_guest_token
from .progress import strip_owner_bullet_fields
from .registry import AVATAR_HASHED_RE, ROLE_TIERS, can_read_all
from .snapshots import CompactSnapshot, json_bytes


log = logging.getLogger('lyra.web')

# media-src: include blob: on the base CSP so no tab (signed-out boot, cross-tab login, bfcache restore) can lack blob: media playback (Task #465 / #507).
CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; style-src-elem 'self'; "
       "style-src-attr 'unsafe-inline'; img-src 'self'; "
       "connect-src 'self'; media-src 'self' blob:; font-src 'self'; manifest-src 'self'; frame-src 'self'; frame-ancestors 'none'; "
       "base-uri 'none'; form-action 'self'")
# Task #351 / #375: the message widget shell. Author code runs inline in an iframe sandbox="allow-scripts"
# (an opaque origin) with no network, forms, plugins, workers, child frames, or base URL, framed only by
# the board. Trusted Types (lw-boot + default, no duplicates) closes srcdoc and javascript: child-realm
# recovery of WebRTC/RTCPeerConnection alongside widget-frame.html's bootstrap lockdown.
WIDGET_FRAME_CSP = (
  "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data: blob:; "
  "font-src data:; connect-src 'none'; form-action 'none'; base-uri 'none'; "
  "frame-src 'none'; child-src 'none'; worker-src 'none'; object-src 'none'; media-src 'none'; "
  "frame-ancestors 'self'; require-trusted-types-for 'script'; trusted-types lw-boot default"
)
WIDGET_FRAME_PERMISSIONS_POLICY = "camera=(), microphone=(), geolocation=(), display-capture=()"
WIDGET_FRAME_CONNECTION_ALLOWLIST = '()'
WIDGET_HDF5_WORKER_CSP = (
  "sandbox allow-scripts; default-src 'none'; script-src 'self' 'wasm-unsafe-eval'; "
  "connect-src 'none'; worker-src 'none'"
)


OWNER_INDEX_CSP = CSP.replace("img-src 'self';", "img-src 'self' blob:; worker-src 'self';")
GUEST_INDEX_CSP = CSP
STATIC_TYPES = {'.html': 'text/html; charset=utf-8', '.js': 'text/javascript; charset=utf-8',
                '.css': 'text/css; charset=utf-8', '.svg': 'image/svg+xml',
                '.json': 'application/json', '.woff2': 'font/woff2', '.woff': 'font/woff',
                '.ttf': 'font/ttf', '.png': 'image/png', '.webmanifest': 'application/manifest+json'}
ADMIN, AGENT, EITHER, PUBLIC = 'admin', 'agent', 'either', 'public'
SHARED = 'shared'      # guest, agent or existing board principal, with resource-level checks
FAVORITES = 'favorites'  # shared audience with explicit revoked-account reporting
BROWSER = 'browser'    # session identity only; Owner and guest cookie sessions
# Owner management API distinguishes a valid but insufficient agent token (403) from no login (401).
ADMIN_API = 'admin_api'
WIDGET_BOT = 'widget_bot'
MAX_REPLAY_EVENTS = 500
GUEST_TICK_SEC = 25     # Task #259 B: a quiet guest stream ticks this often (clients wait 60 s, proxies idle out at 60 s)
OWNER_TICK_SEC = 15.0   # the owner stream's tick (the board's watchdog waits 30 s)
SSE_AUTH_EVERY = 30.0   # Task #329 N8: the owner stream re-reads its session this often, or at once on a sign-out
SSE_SEND_TIMEOUT = 30   # Task #329 N2: a write blocked this long means a dead peer


def _sse_socket(sock):
  """Task #329 N2: keepalive and a send timeout, so a half-dead peer frees its stream thread."""
  try:
    sock.settimeout(SSE_SEND_TIMEOUT)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
  except (OSError, ValueError):
    return
  for name, value in (('TCP_KEEPIDLE', 30), ('TCP_KEEPALIVE', 30), ('TCP_KEEPINTVL', 10), ('TCP_KEEPCNT', 3),
                      ('TCP_USER_TIMEOUT', SSE_SEND_TIMEOUT * 1000)):
    opt = getattr(socket, name, None)
    if opt is not None:
      try:
        sock.setsockopt(socket.IPPROTO_TCP, opt, value)
      except OSError:
        pass


def _parse_sse_cursor(raw_last, oldest, latest, *, enforce_cap=False):
  reset_reason = None
  try:
    if raw_last in (None, ''):
      last = latest
    else:
      parsed = int(raw_last)
      if parsed == -1:
        last = (oldest - 1) if oldest is not None else 0
      elif parsed > latest:
        reset_reason = 'ahead'
        last = latest
      elif (oldest is not None and parsed < oldest - 1) or parsed < 0:
        reset_reason = 'expired'
        last = latest
      else:
        last = parsed
  except ValueError:
    last = latest
  if enforce_cap and reset_reason is None and raw_last not in (None, '') and latest - last > MAX_REPLAY_EVENTS:
    reset_reason = 'too_many'
    last = latest
  return last, reset_reason


def personal_layer_audience(ev, principal):
  kind = ev.get('type')
  payload = ev.get('payload') or {}
  if kind == 'calendar':
    return calendar_allowed(principal)
  if kind in ('calendar_reminder', 'calendar_preferences'):
    return calendar_allowed(principal) and principal['kind'] == 'owner'
  if kind in ('skill', 'skill_read', 'atrium', 'wakeup', 'screen_draft'):
    return bool(principal and principal['kind'] == 'owner')
  if kind == 'guest_atrium':
    return bool(principal and principal['kind'] == 'guest' and payload.get('principal_id') == principal['id'])
  if kind == 'memory' and payload.get('scope') == 'agent':
    if not principal:
      return False
    p = dict(principal)
    return p.get('kind') == 'owner' or p.get('id') == payload.get('scope_id')
  if kind == 'diary':
    if not principal:
      return False
    p = dict(principal)
    return p.get('kind') == 'owner' or p.get('id') == payload.get('principal_id')
  return True


_STATIC_CACHE = {}
_STATIC_BUILD_CACHE = None


def static_root():
  """The packaged board assets. /static/avatars/ there is the operator fallback for avatar files
  (the repository ships none); uploads live in <data_dir>/avatars/ instead."""
  return resources.files('lyra_server').joinpath('static')


def static_asset(name, root=None):
  """Read a static asset with in-memory mtime/size-keyed byte, 8-hex version, and ETag cache."""
  global _STATIC_BUILD_CACHE
  path = PurePosixPath(name)
  res = root or static_root()
  for part in path.parts:
    res = res.joinpath(part)
  if not res.is_file():
    return None
  try:
    st = res.stat()
    key = (str(res), st.st_mtime_ns, st.st_size)
  except (OSError, AttributeError):
    key = None
  cached = _STATIC_CACHE.get(name)
  if key is not None and cached is not None and cached[0] == key:
    return cached[1]
  data = res.read_bytes()
  digest = hashlib.sha256(data).hexdigest()
  entry = (data, digest[:8], '"' + digest[:32] + '"')
  if key is not None:
    if cached is not None and cached[1][1] != entry[1]:
      _STATIC_BUILD_CACHE = None
    _STATIC_CACHE[name] = (key, entry)
  return entry


def signin_brand():
  """Inline the packaged Fu mark on both standalone and script-free consent pages."""
  mark = static_asset('favicon.svg')[0].decode('utf-8')
  return ('<div class="login-brand"><span class="logo-slot" aria-hidden="true">' + mark
          + '</span><span class="wordmark">Lyra</span></div>')


def start_root():
  """The sign-in link's own page (Task #462). It is not part of the board: lazy.js never loads it, and it
  is served only to this computer, under /start."""
  return resources.files('lyra_server').joinpath('start_static')


START_FILES = {'/start': 'start.html', '/start/start.css': 'start.css', '/start/start.js': 'start.js'}


def static_build_id(refresh=False):
  """8-hex build fingerprint over all static files (changes when any static file changes;
  unchanged across Python-only backend deploys)."""
  global _STATIC_BUILD_CACHE
  root = static_root()
  root_id = str(root)
  if not refresh and _STATIC_BUILD_CACHE is not None and _STATIC_BUILD_CACHE[0] == root_id:
    return _STATIC_BUILD_CACHE[1]
  rels = []

  def walk(node, prefix):
    for child in sorted(node.iterdir(), key=lambda p: p.name):
      rel = f'{prefix}/{child.name}' if prefix else child.name
      if child.is_dir():
        walk(child, rel)
      elif child.is_file():
        rels.append(rel)

  walk(root, '')
  h = hashlib.sha256()
  for rel in rels:
    entry = static_asset(rel)
    if entry is not None:
      h.update(rel.encode('utf-8'))
      h.update(b'\0')
      h.update(entry[1].encode('ascii'))
      h.update(b'\n')
  build_id = h.hexdigest()[:8]
  _STATIC_BUILD_CACHE = (root_id, build_id)
  return build_id


def static_etag(data):
  """Strong validator for a static asset: a content hash, stable across restarts."""
  return '"' + hashlib.sha256(data).hexdigest()[:32] + '"'


def etag_matches(header, etag):
  """True when an If-None-Match header lists the ETag (weak prefixes compare equal, RFC 9110 13.1.2)."""
  if not header:
    return False
  if header.strip() == '*':
    return True
  tags = [t.strip() for t in header.split(',')]
  target = etag[2:] if etag.startswith('W/') else etag
  return any((t[2:] if t.startswith('W/') else t) == target for t in tags)


def _has_authorization(h):
  """True when the request carries any Authorization header (alone or alongside Cookie)."""
  headers = h.headers
  if hasattr(headers, 'get_all'):
    return bool(headers.get_all('Authorization'))
  return any(k.lower() == 'authorization' for k in headers)


def _auth_cache(h, cache):
  """Return (Cache-Control, Vary) for authenticated cacheable routes (Task #521).

  Chrome 160 ignores cached responses carrying `Vary: Authorization`, defeating browser
  HTTP cache reuse. Cookie-only requests emit `Vary: Cookie` with the route's cache policy;
  any request carrying an `Authorization` header (alone or alongside a cookie) is never
  cacheable (`private, no-store`) and varies on both headers.
  """
  if _has_authorization(h):
    return 'private, no-store', 'Cookie, Authorization'
  return cache, 'Cookie'

ROUTES = []


def route(method, pattern, auth):
  rx = re.compile('^' + pattern + '$')

  def deco(fn):
    ROUTES.append((method, rx, auth, fn))
    return fn
  return deco


# =============================================================================
# Handlers (each receives the request context and path groups)
# =============================================================================

@route('GET', r'/healthz', PUBLIC)
def h_health(ctx):
  return {'ok': True}


def _form_params(ctx, *, as_oauth=False):
  if 'Content-Type' in ctx.h.headers and ctx.h.headers.get_content_type() != 'application/x-www-form-urlencoded':
    if as_oauth:
      raise OAuthError(400, 'invalid_request', 'Content-Type must be application/x-www-form-urlencoded')
    raise ApiError(415, 'unsupported_media_type', 'expected application/x-www-form-urlencoded')
  raw = ctx.read_bytes(ctx.settings.max_body_bytes, 'body_too_large')
  try:
    qs = parse_qs(raw.decode('utf-8'), keep_blank_values=True)
  except UnicodeDecodeError:
    if as_oauth:
      raise OAuthError(400, 'invalid_request', 'form body must be valid UTF-8') from None
    raise ApiError(400, 'bad_form', 'form body must be valid UTF-8') from None
  return {k: v[-1] for k, v in qs.items()}


def _finish_oauth_authorize(ctx, outcome):
  kind = outcome[0]
  if kind == 'html':
    ctx.h._html(outcome[1], outcome[2], csp=outcome[3], extra=outcome[4] if len(outcome) > 4 else None)
  elif kind == 'redirect':
    ctx.h._redirect(302, outcome[1], csp=outcome[2])
  elif kind == 'login_redirect':
    ctx.set_cookie(outcome[1], outcome[2])
    ctx.h._redirect(303, outcome[3], csp=outcome[4], cookie=ctx.cookie_out)
  return None


@route('GET', r'/\.well-known/oauth-protected-resource(?:/mcp)?', PUBLIC)
def h_oauth_protected_resource(ctx):
  meta = ctx.app.oauth_protected_resource_metadata()
  if meta is None:
    raise ApiError(404, 'not_found', 'not found')
  return meta


@route('GET', r'/\.well-known/oauth-authorization-server', PUBLIC)
def h_oauth_authorization_server(ctx):
  meta = ctx.app.oauth_authorization_server_metadata()
  if meta is None:
    raise ApiError(404, 'not_found', 'not found')
  return meta


@route('POST', r'/oauth/register', PUBLIC)
def h_oauth_register(ctx):
  out = ctx.app.oauth_register_client(ctx.body(), ctx.client_ip())
  ctx.h._json(201, out)
  return None


@route('GET', r'/oauth/authorize', PUBLIC)
def h_oauth_authorize_get(ctx):
  outcome = ctx.app.oauth_authorize_get(ctx.query(keep_blank_values=True), ctx.cookie(), ctx.client_ip())
  return _finish_oauth_authorize(ctx, outcome)


@route('POST', r'/oauth/authorize', PUBLIC)
def h_oauth_authorize_post(ctx):
  ctx.check_origin()
  form = _form_params(ctx, as_oauth=False)
  outcome = ctx.app.oauth_authorize_post(form, ctx.cookie(), ctx.client_ip())
  return _finish_oauth_authorize(ctx, outcome)


@route('POST', r'/oauth/token', PUBLIC)
def h_oauth_token(ctx):
  form = _form_params(ctx, as_oauth=True)
  out = ctx.app.oauth_token(form, ctx.client_ip())
  ctx.h._json(200, out, extra={'Pragma': 'no-cache'})
  return None


@route('POST', r'/api/v1/auth/login', PUBLIC)
def h_login(ctx):
  ctx.check_origin()
  b = ctx.body()
  token, max_age, user = ctx.app.login(b.get('username'), b.get('password'),
                                       bool(b.get('remember')), ctx.client_ip())
  ctx.set_cookie(token, max_age)
  return {'user': user, 'remember': bool(b.get('remember'))}


# One-time sign-in links (Task #462) exist only between a board without a public address and a browser that reaches it
# directly under a loopback name. The port may differ: SSH forwarding often picks another one.
_LOCAL_HOST = re.compile(r'(?:127\.0\.0\.1|\[::1\]|localhost|lyra\.localhost)(?::[0-9]{1,5})?')
_PROXY_HEADERS = ('forwarded', 'via', 'x-real-ip', 'x-client-ip', 'true-client-ip')


def signin_link_host(handler):
  """The Host of a request that may use a sign-in link, else None."""
  if not handler.server.app.settings.this_computer_only() or not is_loopback(handler.client_address[0]):
    return None
  names = [k.lower() for k in handler.headers.keys()]
  if any(n in _PROXY_HEADERS or n.startswith(('x-forwarded-', 'cf-')) for n in names) or names.count('host') != 1:
    return None                                                              # present is enough, even when empty
  host = handler.headers['Host'].strip().lower()
  return host if _LOCAL_HOST.fullmatch(host) else None


@route('POST', r'/api/v1/auth/link', PUBLIC)
def h_signin_link(ctx):
  host = signin_link_host(ctx.h)
  if not host:
    raise ApiError(404, 'not_found', 'not found')
  hdrs = ctx.h.headers
  # Stricter than check_origin(): the page must be this very address. Sec-Fetch-Site is missing from the setup script
  # and from Safari before 16.4, so only a wrong value counts against a request.
  if ([v.strip().lower() for v in hdrs.get_all('Origin') or []] != [f'{ctx.request_scheme()}://{host}'] or
      any(v.strip().lower() != 'same-origin' for v in hdrs.get_all('Sec-Fetch-Site') or [])):
    raise ApiError(403, 'bad_origin', 'request origin is not allowed')
  (token, max_age, user), cid = ctx.app.redeem_signin_link(ctx.body().get('token'))
  ctx.set_cookie(token, max_age)
  return {'user': user, 'conversation_id': cid}


@route('POST', r'/api/v1/auth/logout', PUBLIC)
def h_logout(ctx):
  ctx.check_origin()
  ctx.body()  # Older browser clients send an empty JSON object.
  ctx.app.logout(ctx.cookie())
  ctx.set_cookie('', 0)
  return {'ok': True}


@route('POST', r'/api/v1/auth/guest/login', PUBLIC)
def h_guest_login(ctx):
  ctx.check_origin()
  b = ctx.body()
  token, max_age, user = ctx.app.login(b.get('username'), b.get('password'), bool(b.get('remember')),
                                       ctx.client_ip(), guest=True)
  ctx.set_cookie(token, max_age)
  return {'user': user, 'remember': bool(b.get('remember'))}


@route('POST', r'/api/v1/auth/guest/shell-login', PUBLIC)
def h_guest_shell_login(ctx):
  b = ctx.body()
  return ctx.app.guest_shell_login(
    b.get('username'), b.get('password'), bool(b.get('remember')),
    ctx.client_ip(), ctx.h._single_origin(),
  )


@route('POST', r'/api/v1/auth/guest/shell-logout', BROWSER)
def h_guest_shell_logout(ctx):
  if not ctx.guest_shell:
    raise invalid_guest_token()
  return ctx.app.guest_shell_logout(ctx.principal)


@route('POST', r'/api/v1/auth/guest/signup', PUBLIC)
def h_guest_signup(ctx):
  ctx.check_origin()
  b = ctx.body()
  token, max_age, user = ctx.app.redeem_guest_code(b, ctx.client_ip())
  ctx.set_cookie(token, max_age)
  return {'user': user, 'remember': bool(b.get('remember'))}


@route('POST', r'/api/v1/auth/guest/reset', PUBLIC)
def h_guest_reset(ctx):
  ctx.check_origin()
  result = ctx.app.redeem_guest_code(ctx.body(), ctx.client_ip(), reset=True)
  ctx.app.events.notify()
  return result


def _guest_id(raw):
  if len(raw) > 19 or not 0 < int(raw) < 2**63:
    raise ApiError(404, 'no_guest', 'unknown guest')
  return int(raw)


@route('GET', r'/api/v1/admin/guests', ADMIN_API)
def h_guest_list(ctx):
  q = ctx.query(keep_blank_values=True)
  if not q.keys() & {'page', 'limit', 'status', 'q'}:
    return ctx.app.guest_accounts()
  return ctx.app.guest_account_page(_int(q.get('page', '1')), _int(q.get('limit', '10')),
                                    q.get('status', 'all'), q.get('q', ''))


@route('GET', r'/api/v1/admin/guests/(\d+)', ADMIN_API)
def h_guest_detail(ctx, guest_id):
  return ctx.app.guest_account_detail(_guest_id(guest_id))


@route('POST', r'/api/v1/admin/guests/(\d+)/shell-sessions/revoke', ADMIN_API)
def h_guest_revoke_shell(ctx, guest_id):
  ctx.body()
  return ctx.app.revoke_guest_shell_sessions(_guest_id(guest_id))


@route('POST', r'/api/v1/admin/guests/invites', ADMIN_API)
def h_guest_invite(ctx):
  return ctx.app.new_guest_invite(ctx.body())


@route('DELETE', r'/api/v1/admin/guests/invites/(\d+)', ADMIN_API)
def h_guest_cancel_invite(ctx, invite_id):
  return ctx.app.cancel_guest_invite(int(invite_id))


@route('PATCH', r'/api/v1/admin/guests/(\d+)', ADMIN_API)
def h_guest_assignments(ctx, guest_id):
  return ctx.app.change_guest_assignments(_guest_id(guest_id), ctx.body())


@route('POST', r'/api/v1/admin/guests/(\d+)/token/(rotate|revoke)', ADMIN)
def h_manage_guest_token(ctx, guest_id, action):
  if ctx.h.headers.get('Authorization'):
    raise ApiError(403, 'admin_only', 'administrator session required')
  ctx.body()
  ctx.response_status = 201 if action == 'rotate' else 200
  return ctx.app.guest_token_control(ctx.principal, int(guest_id), action)


@route('GET', r'/api/v1/me/guest-token', BROWSER)
@route('PATCH', r'/api/v1/me/guest-token', BROWSER)
@route('POST', r'/api/v1/me/guest-token/rotate', BROWSER)
def h_guest_token(ctx):
  if not ctx.is_guest or ctx.h.headers.get('Authorization'):
    raise ApiError(403, 'forbidden', 'Guest browser session required')
  action = {'GET': 'get', 'PATCH': 'toggle', 'POST': 'rotate'}[ctx.h.command]
  ctx.response_status = 201 if action == 'rotate' else 200
  return ctx.app.guest_token_control(ctx.principal, ctx.principal['id'], action,
                                     ctx.body() if action != 'get' else None)


@route('POST', r'/api/v1/admin/guests/(\d+)/reset', ADMIN_API)
def h_guest_issue_reset(ctx, guest_id):
  return ctx.app.new_guest_reset(int(guest_id), ctx.body())


@route('DELETE', r'/api/v1/admin/guests/(\d+)', ADMIN_API)
def h_guest_disable(ctx, guest_id):
  return ctx.app.disable_guest(int(guest_id))


@route('POST', r'/api/v1/admin/guests/(\d+)/enable', ADMIN_API)
def h_guest_enable(ctx, guest_id):
  return ctx.app.enable_guest(int(guest_id))


@route('GET', r'/api/v1/admin/guests/trusted-origins', ADMIN_API)
def h_guest_trusted_origins_list(ctx):
  return ctx.app.list_trusted_guest_origins()


@route('POST', r'/api/v1/admin/guests/trusted-origins', ADMIN_API)
@route('DELETE', r'/api/v1/admin/guests/trusted-origins', ADMIN_API)
def h_guest_trusted_origins_retired(ctx):
  raise ApiError(410, 'use_per_guest_origin', 'set trusted_origin on the individual guest account')


@route('GET', r'/api/v1/federation/saved-orgs', ADMIN)
def h_federation_orgs_list(ctx):
  return ctx.app.list_saved_orgs()


@route('POST', r'/api/v1/federation/saved-orgs', ADMIN)
def h_federation_orgs_save(ctx):
  res = ctx.app.save_saved_org(ctx.body())
  ctx.response_status = 201 if res.get('created') else 200
  return res


@route('PATCH', r'/api/v1/federation/saved-orgs/(\d{1,19})', ADMIN)
def h_federation_orgs_patch(ctx, oid):
  return ctx.app.update_saved_org(int(oid), ctx.body())


@route('DELETE', r'/api/v1/federation/saved-orgs/(\d{1,19})', ADMIN)
def h_federation_orgs_delete(ctx, oid):
  return ctx.app.delete_saved_org(int(oid))


@route('POST', r'/api/v1/federation/saved-orgs/(\d{1,19})/unlock', ADMIN)
def h_federation_orgs_unlock(ctx, oid):
  return ctx.app.unlock_saved_org(int(oid))


@route('GET', r'/api/v1/federation/worker.js', ADMIN)
def h_federation_worker(ctx):
  q = ctx.query()
  raw_id = q.get('org_id')
  origin = ctx.app.resolve_worker_origin(_int(raw_id) if raw_id not in (None, '') else None, q.get('origin'))
  data = ctx.app.federation_worker_bytes()
  worker_csp = f"default-src 'none'; script-src 'self'; connect-src 'self' {origin};"
  ctx.h._headers(200, 'application/javascript; charset=utf-8', len(data),
                 {'Vary': 'Cookie'}, cache='private, no-store', csp=worker_csp)
  ctx.h.wfile.write(data)
  return None


@route('GET', r'/api/v1/auth/me', BROWSER)
def h_me(ctx):
  return {'user': ctx.app._user_view(ctx.user)}


@route('PATCH', r'/api/v1/me/avatar', BROWSER)
def h_self_avatar(ctx):
  return ctx.app.update_self_avatar(ctx.principal, ctx.body())


@route('POST', r'/api/v1/me/avatar', BROWSER)
def h_self_picture(ctx):
  if ctx.h.headers.get_content_type() == 'application/json':
    ctx.app.check_self_avatar_fields(ctx.principal, ctx.body())
    raise ApiError(415, 'unsupported_media_type', 'expected an image body')
  return ctx.app.upload_avatar(ctx.principal['id'], ctx.read_bytes(ctx.settings.max_avatar_bytes, 'avatar_too_large'),
                               principal=ctx.principal)


def _avatar_actor(principal, token):
  # Bind this write to the authenticated credential, including across rotation.
  return {'id': principal['id'], 'kind': principal['kind'], '_avatar_digest': token_hash(token)}


def _avatar_target(ctx, fields):
  query = parse_qs(urlsplit(ctx.h.path).query, keep_blank_values=True)
  selectors = ('target_handle', 'project_id')
  if (query.keys() - set(selectors) or
      sum(len(query.get(k, ())) + (k in fields) for k in selectors) > 1):
    raise ApiError(422, 'avatar_fields_only', 'supply target_handle or project_id at most once')
  if 'project_id' in query:
    raw = query['project_id'][0]
    if not re.fullmatch('[1-9][0-9]{0,18}', raw):
      raise ApiError(422, 'invalid_target', 'expected a positive project id')
    fields['project_id'] = int(raw)
  if 'project_id' in fields:
    pid = fields.pop('project_id')
    if type(pid) is not int or not 1 <= pid < 2**63:
      raise ApiError(422, 'invalid_target', 'expected a positive project id')
    return None, pid
  if 'target_handle' in query:
    fields['target_handle'] = query['target_handle'][0]
  if 'target_handle' in fields and not isinstance(fields['target_handle'], str):
    raise ApiError(422, 'bad_handle', 'expected an agent handle')
  return fields.pop('target_handle', None), None


def _unique_fields(pairs):
  fields = dict(pairs)
  if len(fields) != len(pairs):
    raise ValueError('duplicate JSON field')
  return fields


@route('PATCH', r'/api/v1/agent/avatar', AGENT)
@route('DELETE', r'/api/v1/agent/avatar', AGENT)
def h_agent_avatar(ctx):
  fields = dict(ctx.body(unique_fields=True))
  target, pid = _avatar_target(ctx, fields)
  actor = _avatar_actor(ctx.principal, ctx.h.headers['Authorization'][7:].strip())
  if ctx.h.command == 'DELETE' and fields:
    raise ApiError(422, 'avatar_fields_only', 'reset takes only a target selector')
  if ctx.h.command == 'DELETE' or fields == {'image': None}:
    return ctx.app.update_agent_avatar(actor, target, 'reset', project_id=pid)
  return ctx.app.update_agent_avatar(actor, target, 'preset', fields, project_id=pid)


@route('POST', r'/api/v1/agent/avatar', AGENT)
def h_agent_picture(ctx):
  target, pid = _avatar_target(ctx, {})
  actor = _avatar_actor(ctx.principal, ctx.h.headers['Authorization'][7:].strip())
  raw = ctx.read_bytes(ctx.settings.max_avatar_bytes, 'avatar_too_large')
  return ctx.app.update_agent_avatar(actor, target, 'upload', raw, project_id=pid)


def board_view(ctx, compact=False):
  board = ctx.app.guest_board(ctx.principal) if ctx.is_guest else ctx.app.board(include_storage=not compact)
  board['favorites'] = ctx.app.favorites(ctx.principal['id'], compact=True)
  board['questions_open'] = ctx.app.open_questions(ctx.principal)
  if not ctx.is_guest:            # guests never see Senate coins, so they get no read-all state either
    board['read_own_ids'] = ctx.app.mcp_read_own_ids()
  return board


def compact_board(ctx, shape, board):
  if ctx.is_guest:
    board['people'] = ctx.app.people_for(ctx.principal)
  else:
    owner = board.get('owner')
    if owner:
      row = ctx.app.owner_principal()
      if row:
        shape.person_id({
          'id': owner['id'],
          'handle': row['handle'],
          'display_name': owner['display_name'],
          'kind': row['kind'],
          'status': row['status'],
          'role': row['role'],
          'avatar': owner['avatar'],
        })
    for person in board.get('people') or ():
      shape.person_id({'status': 'admitted', 'role': None, **person})
  return shape.board(board)


@route('GET', r'/api/v1/board', BROWSER)
def h_board(ctx):
  q = ctx.query()
  slice_name = q.get('slice')
  compact = q.get('compact') == '1'
  if slice_name is not None:
    if slice_name not in ('activity', 'presence'):
      raise ApiError(422, 'bad_slice', 'unknown board slice')
    if ctx.is_guest and slice_name == 'presence':
      raise ApiError(403, 'forbidden', 'guest access denied')
    data = ctx.app.guest_activity_slice(ctx.principal) if ctx.is_guest else ctx.app.board_slice(slice_name)
    if compact:
      shape = CompactSnapshot()
      data = shape.board_slice(data)
    ctx.revalidate = True
    return data
  with ctx.app.db.read():
    board = board_view(ctx, compact)
    if compact:
      shape = CompactSnapshot()
      raw_convs = board.get('conversations')
      board = compact_board(ctx, shape, board)
      if raw_convs is not None:
        board['conversations'] = [shape.conversation(c) for c in raw_convs]
      board.update(principals=shape.principals, model_catalogs=shape.model_catalogs)
  ctx.revalidate = True
  return board


def _int_list(raw, limit=16):
  if not raw:
    return []
  out = []
  for part in str(raw).split(','):
    val = _int(part.strip())
    if val is not None and val > 0 and val not in out:
      out.append(val)
      if len(out) >= limit:
        break
  return out


@route('GET', r'/api/v1/bootstrap', BROWSER)
def h_bootstrap(ctx):
  q = ctx.query()
  cid = None if ctx.is_guest else _int(q.get('conv_id'))
  tab_ids = [] if ctx.is_guest else _int_list(q.get('tab_ids'), limit=8)
  active_ids = ([cid] if cid else []) + tab_ids
  include_archived = q.get('include_archived') == '1'
  with ctx.app.db.read():
    board = board_view(ctx, q.get('compact') == '1')
    convs = board.pop('conversations') if ctx.is_guest else conversation_list(ctx)
    if include_archived:
      archive_meta = {
        'recent_days': max(1, int(ctx.settings.recent_conversation_days)),
        'total': len(convs), 'loaded': len(convs), 'archived_count': 0,
        'by_group': {'dm': 0, 'group': 0, 'team': 0},
      }
    else:
      convs, _archived, archive_meta = ctx.app.partition_recent_conversations(
        ctx.principal, convs, active_ids=active_ids, favorites=board.get('favorites'),
      )
    active = (conversation_window(ctx, cid, limit=25, compact_runs=(
                q.get('compact_runs') == '1' and (
                  ctx.principal['kind'] == 'owner'
                  or (ctx.principal['kind'] == 'guest' and (not ctx.guest_api or ctx.guest_shell))
                )))
              if cid and any(c['id'] == cid for c in convs) else None)
    cursor = board.pop('last_event_id')
    user = ctx.app._user_view(ctx.user)
    if q.get('compact') == '1':
      shape = CompactSnapshot()
      board = compact_board(ctx, shape, board)
      convs = [shape.conversation(c) for c in convs]
      extra = {'principals': shape.principals, 'model_catalogs': shape.model_catalogs}
    else:
      if ctx.is_guest:
        board['people'] = ctx.app.people_for(ctx.principal)
      extra = {}
  return {'user': user, 'board': board, 'conversations': convs, 'conversations_archive': archive_meta,
          'active_messages': active, 'last_event_id': cursor, **extra}


@route('GET', r'/api/v1/questions/open', BROWSER)
def h_questions_open(ctx):
  items = ctx.app.open_questions(ctx.principal)
  return {'questions': items, 'count': len(items)}


@route('POST', r'/api/v1/questions/(\d{1,19})/(\d{1,9})/withdraw', SHARED)
def h_withdraw_question(ctx, mid, index):
  ctx.body()
  return ctx.app.withdraw_question(ctx.principal, int(mid), int(index))


@route('GET', r'/api/v1/favorites', FAVORITES)
def h_favorites(ctx):
  return {'favorites': ctx.app.favorites(ctx.principal['id'], ctx.query().get('type'))}


@route('POST', r'/api/v1/favorites', FAVORITES)
def h_star(ctx):
  data = ctx.body()
  return ctx.app.set_favorite(ctx.principal['id'], data.get('item_type'), data.get('item_id'), True)


@route('DELETE', r'/api/v1/favorites/([^/]+)/(\d{1,19})', FAVORITES)
def h_unstar(ctx, kind, iid):
  return ctx.app.set_favorite(ctx.principal['id'], kind, int(iid), False)


@route('GET', r'/api/v1/usage', ADMIN)
def h_usage(ctx):
  return {'providers': ctx.app.usage_view()}


@route('GET', r'/api/v1/admin/invites', ADMIN)
def h_invites(ctx):
  return {'invites': ctx.app.list_invites()}


@route('POST', r'/api/v1/admin/invites', ADMIN)
def h_invite_new(ctx):
  b = ctx.body()
  if b.get('pool_id') is not None:
    raise ApiError(422, 'pool_read_only', 'pools are detected from check-ins and cannot be set on invites')
  return ctx.app.create_invite(b.get('display_name'), b.get('handle'), None,
                               _int(b.get('target_principal_id')),
                               issued_by_principal_id=ctx.user['principal_id'],
                               reason=b.get('reason'))


@route('GET', r'/api/v1/senate', ADMIN)
def h_senate_get(ctx):
  with ctx.app.db.read():
    return {
      **ctx.app._consuls_payload(),
      'senators': ctx.app.senators_view(),
      'charter_revisions': ctx.app.charter_revisions_view(),
      'charter_counts': ctx.app.charter_counts_view(),
      'role_policies': ctx.app.role_policies(ROLE_TIERS),
      'role_badges': ctx.app.role_badges(),
      'invites': [i for i in ctx.app.list_invites()
                  if i.get('issued_by') and i['issued_by']['kind'] == 'agent'],
    }


@route('POST', r'/api/v1/senate/consul', ADMIN)
def h_senate_appoint(ctx):
  b = ctx.body()
  return ctx.app.appoint_consul(_int(b.get('principal_id')))


@route('DELETE', r'/api/v1/senate/consul', ADMIN)
def h_senate_dismiss(ctx):
  return ctx.app.dismiss_consul(None)


# Task #36: Co-Consuls, one at a time by agent. POST seats one (409 consul_limit_reached at two); DELETE dismisses
# that one, who keeps Senator standing.
@route('POST', r'/api/v1/senate/consuls', ADMIN)
def h_senate_consul_add(ctx):
  pid = ctx.body().get('principal_id')
  if type(pid) is not int or not 0 < pid < 2**63:
    raise ApiError(422, 'bad_principal', 'principal_id must be a positive integer')
  return ctx.app.appoint_consul(pid)


@route('DELETE', r'/api/v1/senate/consuls/(\d+)', ADMIN)
def h_senate_consul_remove(ctx, pid):
  return ctx.app.dismiss_consul(int(pid))


@route('POST', r'/api/v1/senate/senators', ADMIN_API)
def h_senator_appoint(ctx):
  pid = ctx.body().get('principal_id')
  if type(pid) is not int or not 0 < pid < 2**63:
    raise ApiError(422, 'bad_principal', 'principal_id must be a positive integer')
  return ctx.app.set_senator(pid, True)


@route('DELETE', r'/api/v1/senate/senators/(\d+)', ADMIN_API)
def h_senator_remove(ctx, pid):
  if len(pid) > 19 or int(pid) >= 2**63:
    raise ApiError(422, 'bad_principal', 'principal_id is outside the supported range')
  return ctx.app.set_senator(int(pid), False)


@route('GET', r'/api/v1/senate/role-badges', ADMIN_API)
def h_role_badges(ctx):
  return {'role_badges': ctx.app.role_badges()}


@route('PUT', r'/api/v1/senate/role-badges/([^/]+)', ADMIN_API)
def h_role_badge_save(ctx, role):
  return ctx.app.save_role_badge(role, ctx.body())


@route('DELETE', r'/api/v1/senate/role-badges/([^/]+)', ADMIN_API)
def h_role_badge_reset(ctx, role):
  return ctx.app.save_role_badge(role)


@route('GET', r'/api/v1/senate/roles', ADMIN_API)
def h_role_policies(ctx):
  return {'role_policies': ctx.app.role_policies(ROLE_TIERS)}


@route('PUT', r'/api/v1/senate/roles/([^/]+)', EITHER)
def h_role_policy_save(ctx, role):
  # Two 32768-character fields may each expand to 12 bytes/character in escaped JSON.
  return ctx.app.save_role_policy(ctx.principal, ctx.is_admin, role, ctx.body(1024 * 1024))


@route('DELETE', r'/api/v1/admin/invites/(\d+)', ADMIN)
def h_invite_cancel(ctx, iid):
  return ctx.app.cancel_invite(int(iid))


@route('POST', r'/api/v1/admin/principals/(\d+)/revoke', ADMIN)
def h_revoke(ctx, pid):
  return ctx.app.revoke(int(pid))


@route('PATCH', r'/api/v1/admin/principals/(\d+)', ADMIN_API)
def h_principal_patch(ctx, pid):
  b = ctx.body()
  data = {}
  if 'pool_id' in b:
    data['pool_id'] = b.get('pool_id')
  if 'avatar' in b:
    data['avatar'] = b['avatar']
  if b.get('display_name'):
    data['display_name'] = b['display_name']
  for key in ('provider', 'runtime'):
    if key in b:
      data[key] = b[key]
  # Task #242: Owner-only read-all (ADMIN_API: any agent bearer, a Consul included, gets 403). It is validated
  # and committed in the same transaction as the other fields, so a failed save never leaves it on.
  if 'mcp_read_all' in b:
    data['mcp_read_all'] = b['mcp_read_all']
  return ctx.app.update_principal(int(pid), data, actor=ctx.principal, is_admin=ctx.is_admin)


@route('GET', r'/api/v1/admin/mcp-events-probe', ADMIN)
def h_mcp_events_probe(ctx):
  return ctx.app.mcp_events_probe_view()


@route('GET', r'/api/v1/admin/mcp-events', ADMIN)
def h_mcp_events_status(ctx):
  return ctx.app.mcp_events_admin_view()


@route('GET', r'/api/v1/admin/principals/(\d+)/mcp-read-log', ADMIN_API)
def h_mcp_read_log(ctx, pid):
  raw = ctx.query().get('limit')
  limit = int(raw) if isinstance(raw, str) and raw.isdigit() else 200
  return ctx.app.mcp_read_all_log(int(pid), limit=limit)


@route('POST', r'/api/v1/admin/principals/(\d+)/avatar', ADMIN)
def h_principal_avatar(ctx, pid):
  raw = ctx.read_bytes(ctx.settings.max_avatar_bytes, 'avatar_too_large')
  return ctx.app.upload_avatar(int(pid), raw)


@route('POST', r'/api/v1/admin/projects/(\d+)/avatar', ADMIN)
def h_project_avatar(ctx, pid):
  raw = ctx.read_bytes(ctx.settings.max_avatar_bytes, 'avatar_too_large')
  return ctx.app.upload_project_avatar(int(pid), raw)


@route('GET', r'/api/v1/avatars/([^/]+)', SHARED)
def h_avatar(ctx, name):
  name = unquote(name)
  if ctx.is_guest:
    mime, raw = ctx.app.guest_avatar(ctx.principal, name)
  elif ctx.principal['kind'] == 'agent':
    mime, raw = ctx.app.agent_avatar(ctx.principal, name)
  else:
    mime, raw = ctx.app.read_avatar(name)
  # i. Signed-in reads only, so private: shared caches must not hand them to other sessions.
  #    Uploads are content-hashed, so their URL never changes meaning; operator-placed names may.
  cache = ('private, max-age=31536000, immutable' if AVATAR_HASHED_RE.fullmatch(name)
           else 'private, max-age=86400')
  cache, vary = _auth_cache(ctx.h, 'private, no-store' if ctx.is_guest else cache)
  ctx.h._headers(200, mime, len(raw), extra={'Vary': vary}, cache=cache)
  ctx.h.wfile.write(raw)


def _model_pid(raw):
  digits = raw.lstrip('0')
  if not digits or len(digits) > 19 or int(digits) >= 2**63:
    raise ApiError(404, 'no_principal', 'unknown agent')
  return int(digits)


@route('PATCH', r'/api/v1/consul/agents/([0-9]+)/mcp', EITHER)
def h_consul_mcp(ctx, pid):
  return ctx.app.update_principal(_model_pid(pid), ctx.body(), mcp_only=True,
                                  actor=ctx.principal, is_admin=ctx.is_admin)


@route('GET', r'/api/v1/consul/agents/([0-9]+)/model-config', EITHER)
def h_model_config_read(ctx, pid):
  return ctx.app.read_model_config(ctx.principal, _model_pid(pid), is_admin=ctx.is_admin)


@route('POST', r'/api/v1/admin/principals/([0-9]+)/compact', ADMIN)
@route('POST', r'/api/v1/consul/agents/([0-9]+)/compact', EITHER)
def h_compact_request(ctx, pid):
  return ctx.app.request_compact(ctx.principal, _model_pid(pid), ctx.body(), is_admin=ctx.is_admin)


@route('DELETE', r'/api/v1/consul/agents/([0-9]+)/compact', EITHER)
def h_consul_compact_cancel(ctx, pid):
  expected = ctx.query(keep_blank_values=True).get('expected_request_id', '')
  return ctx.app.cancel_compact(ctx.principal, _model_pid(pid), expected, is_admin=ctx.is_admin)


@route('DELETE', r'/api/v1/admin/principals/([0-9]+)/compact', ADMIN)
def h_compact_cancel(ctx, pid):
  expected = ctx.query(keep_blank_values=True).get('expected_request_id')
  return ctx.app.cancel_compact(ctx.principal, _model_pid(pid), expected, is_admin=ctx.is_admin)


@route('PUT', r'/api/v1/consul/agents/([0-9]+)/model-config', EITHER)
@route('PUT', r'/api/v1/admin/principals/([0-9]+)/model-config', ADMIN)
def h_model_config_set(ctx, pid):
  return ctx.app.set_model_config(ctx.principal, _model_pid(pid), ctx.body(), is_admin=ctx.is_admin)


@route('DELETE', r'/api/v1/consul/agents/([0-9]+)/model-config', EITHER)
def h_consul_model_config_cancel(ctx, pid):
  expected = ctx.query(keep_blank_values=True).get('expected_request_id', '')
  return ctx.app.cancel_model_config(ctx.principal, _model_pid(pid), expected, is_admin=ctx.is_admin)


@route('DELETE', r'/api/v1/admin/principals/([0-9]+)/model-config', ADMIN)
def h_model_config_cancel(ctx, pid):
  # Only the administrator route permits omitting the ID to cancel the current request.
  expected = ctx.query(keep_blank_values=True).get('expected_request_id')
  return ctx.app.cancel_model_config(ctx.principal, _model_pid(pid), expected, is_admin=ctx.is_admin)


@route('POST', r'/api/v1/consul/agents/([0-9]+)/model-catalog/refresh', EITHER)
@route('POST', r'/api/v1/admin/principals/([0-9]+)/model-catalog/refresh', ADMIN)
def h_model_catalog_refresh(ctx, pid):
  return ctx.app.request_model_catalog_refresh(ctx.principal, _model_pid(pid), is_admin=ctx.is_admin)


@route('PATCH', r'/api/v1/admin/pools/(\d+)', ADMIN)
def h_pool_patch(ctx, pool_id):
  return ctx.app.update_pool(int(pool_id), ctx.body(), actor=ctx.principal)


@route('GET', r'/api/v1/consul/pools', EITHER)
def h_consul_pools(ctx):
  return ctx.app.consul_pools(ctx.principal, is_admin=ctx.is_admin)


@route('PATCH', r'/api/v1/consul/pools/(\d+)', EITHER)
def h_consul_pool_patch(ctx, pool_id):
  return ctx.app.consul_rename_pool(ctx.principal, int(pool_id), ctx.body(), is_admin=ctx.is_admin)


@route('POST', r'/api/v1/admin/messages/(\d+)/retry', ADMIN)
def h_retry(ctx, mid):
  return ctx.app.retry(int(mid))


@route('POST', r'/api/v1/admin/principals/(\d+)/hold', ADMIN)
def h_hold(ctx, pid):
  return ctx.app.hold_principal(int(pid), True, reason=ctx.body().get('reason'))


@route('DELETE', r'/api/v1/admin/principals/(\d+)/hold', ADMIN)
def h_unhold(ctx, pid):
  return ctx.app.hold_principal(int(pid), False)


@route('GET', r'/api/v1/admin/principals/(\d+)/work', ADMIN_API)
def h_principal_work(ctx, pid):
  return ctx.app.principal_work(int(pid), limit=ctx.query().get('limit'))


@route('POST', r'/api/v1/admin/principals/(\d+)/work/clear-pending', ADMIN_API)
def h_clear_mcp_pending(ctx, pid):
  _require_owner(ctx)
  return ctx.app.clear_mcp_pending(int(pid))


@route('POST', r'/api/v1/admin/principals/(\d+)/steer', ADMIN_API)
def h_admin_steer(ctx, pid):
  return ctx.app.admin_steer(ctx.principal, int(pid), ctx.body())


@route('PUT', r'/api/v1/admin/hosts/([^/]+)', ADMIN)
def h_host_alias(ctx, host):
  return ctx.app.set_host_alias(unquote(host), ctx.body().get('display_name'))


@route('PUT', r'/api/v1/admin/roster-order', ADMIN)
def h_roster_order(ctx):
  return ctx.app.set_roster_order(ctx.body())


def _require_owner(ctx):
  if not ctx.principal or ctx.principal['kind'] != 'owner':
    raise ApiError(403, 'owner_only', 'owner access required')


@route('GET', r'/api/v1/admin/external-store', ADMIN_API)
def h_ext_store_get(ctx):
  _require_owner(ctx)
  return ctx.app.external_store_view()


@route('POST', r'/api/v1/admin/external-store/test', ADMIN_API)
def h_ext_store_test_start(ctx):
  _require_owner(ctx)
  ctx.response_status = 202
  return ctx.app.start_external_store_test(ctx.body())


@route('GET', r'/api/v1/admin/external-store/test/([0-9a-f]{32})', ADMIN_API)
def h_ext_store_test_get(ctx, tid):
  _require_owner(ctx)
  return ctx.app.get_external_store_test(tid)


@route('POST', r'/api/v1/admin/external-store/test/([0-9a-f]{32})', ADMIN_API)
def h_ext_store_test_answer(ctx, tid):
  _require_owner(ctx)
  return ctx.app.answer_external_store_test(tid, ctx.body())


@route('PATCH', r'/api/v1/admin/external-store', ADMIN_API)
def h_ext_store_patch(ctx):
  _require_owner(ctx)
  return ctx.app.patch_external_store(ctx.body())


@route('POST', r'/api/v1/admin/external-store/(pause|resume|retry|return|stop-return|give-up)', ADMIN_API)
def h_ext_store_action(ctx, action):
  _require_owner(ctx)
  return ctx.app.external_store_action(action, ctx.body() if ctx.h.headers.get('Content-Length') not in (None, '0') else {})


@route('DELETE', r'/api/v1/admin/external-store', ADMIN_API)
def h_ext_store_delete(ctx):
  _require_owner(ctx)
  return ctx.app.delete_external_store()


@route('GET', r'/api/v1/admin/storage', ADMIN)
def h_storage(ctx):
  is_owner = bool(ctx.principal and ctx.principal['kind'] == 'owner')
  return {'storage': ctx.app.storage_view(include_external=is_owner)}


@route('POST', r'/api/v1/admin/cleanup', ADMIN)
def h_cleanup(ctx):
  b = ctx.body()
  return ctx.app.cleanup_storage(
    action=b.get('action') or 'all',
    keep_backups=_int(b.get('keep_backups')) or 5,
    event_days=_int(b.get('event_days')) or None,     # Task #329: default to the retention setting
  )


@route('GET', r'/api/v1/projects', SHARED)
def h_projects(ctx):
  ctx.revalidate = True
  return {'projects': ctx.app.guest_projects_view(ctx.principal) if ctx.is_guest else
          ctx.app.projects_view(actor=ctx.principal, admin=ctx.is_admin)}


@route('GET', r'/api/v1/projects/(\d{1,19})', BROWSER)
def h_project_detail(ctx, pid):
  pid = int(pid)
  if pid > 2**63 - 1:
    raise ApiError(404, 'no_project', 'unknown project')
  projects = (ctx.app.guest_projects_view(ctx.principal, project_id=pid) if ctx.is_guest else
              ctx.app.projects_view(project_id=pid, actor=ctx.principal, admin=ctx.is_admin))
  if not projects:
    raise ApiError(404, 'no_project', 'unknown project')
  ctx.revalidate = True
  return {'project': projects[0]}


@route('GET', r'/api/v1/tasks/(\d{1,19})', BROWSER)
def h_task_detail(ctx, tid):
  tid = int(tid)
  if tid > 2**63 - 1:
    raise ApiError(404, 'no_task', 'unknown task')
  ctx.revalidate = True
  return {'task': ctx.app.task_detail(tid, ctx.principal)}


@route('GET', r'/api/v1/projects/(\d+)/quotas', EITHER)
def h_project_quotas(ctx, pid):
  return ctx.app.scoped_quotas(ctx.principal, ctx.is_admin, 'project', pid)


@route('GET', r'/api/v1/tasks/(\d+)/quotas', EITHER)
def h_task_quotas(ctx, tid):
  return ctx.app.scoped_quotas(ctx.principal, ctx.is_admin, 'task', tid)


@route('GET', r'/api/v1/projects/(\d+)/intake-candidates', EITHER)
def h_intake_candidates(ctx, pid):
  return ctx.app.task_candidates(ctx.principal, ctx.is_admin, 'project', pid, ctx.query())


@route('GET', r'/api/v1/tasks/(\d+)/reassign-candidates', EITHER)
def h_reassign_candidates(ctx, tid):
  return ctx.app.task_candidates(ctx.principal, ctx.is_admin, 'task', tid, ctx.query())


@route('POST', r'/api/v1/projects', EITHER)
def h_new_project(ctx):
  return ctx.app.save_project(ctx.principal, ctx.is_admin, ctx.body())


@route('PATCH', r'/api/v1/projects/(\d+)', EITHER)
def h_edit_project(ctx, pid):
  return ctx.app.save_project(ctx.principal, ctx.is_admin, ctx.body(), pid=int(pid))


@route('POST', r'/api/v1/projects/(\d+)/tasks', EITHER)
def h_new_task(ctx, pid):
  return ctx.app.save_task(ctx.principal, ctx.is_admin, ctx.body(), pid=int(pid))


@route('PATCH', r'/api/v1/tasks/(\d+)', EITHER)
def h_edit_task(ctx, tid):
  return ctx.app.save_task(ctx.principal, ctx.is_admin, ctx.body(), tid=int(tid))


@route('POST', r'/api/v1/tasks/(\d+)/watchdog/dismiss', EITHER)
def h_watchdog_dismiss(ctx, tid):
  return ctx.app.watchdog_dismiss(ctx.principal, ctx.is_admin, int(tid))


def _calendar_body(ctx):
  if not calendar_allowed(ctx.principal):
    raise ApiError(403, 'forbidden', 'Calendar access denied')
  # authenticate(EITHER) checks allowed Origins on cookie writes. Calendar
  # requires one explicit Origin even when the browser claims same-origin.
  if ctx.is_admin and not ctx.h._single_origin():
    raise ApiError(403, 'origin_required', 'One Origin header is required')
  return ctx.body(object_status=422, unique_fields=True)


@route('GET', r'/api/v1/calendar', EITHER)
def h_calendar(ctx):
  q = ctx.query(keep_blank_values=True)
  if q.get('next') == '1':
    return ctx.app.calendar_next(ctx.principal)
  return ctx.app.calendar_list(ctx.principal, start=q.get('from'), end=q.get('to'), tz=q.get('tz'))


@route('GET', r'/api/v1/calendar/reminders', ADMIN_API)
def h_calendar_reminders(ctx):
  _require_owner(ctx)
  return ctx.app.calendar_reminders(ctx.principal)


@route('POST', r'/api/v1/calendar/reminders/([0-9]{1,19})/ack', ADMIN_API)
def h_calendar_ack(ctx, rid):
  _require_owner(ctx)
  if _calendar_body(ctx):
    raise ApiError(422, 'bad_calendar', 'Expected an empty acknowledgment')
  return ctx.app.calendar_ack(ctx.principal, int(rid))


@route('PATCH', r'/api/v1/calendar/preferences', ADMIN_API)
def h_calendar_preferences(ctx):
  _require_owner(ctx)
  return ctx.app.calendar_preferences(ctx.principal, _calendar_body(ctx))


@route('GET', r'/api/v1/calendar/free-busy', EITHER)
def h_calendar_free_busy(ctx):
  q = ctx.query(keep_blank_values=True)
  return ctx.app.calendar_free_busy(ctx.principal, start=q.get('from'), end=q.get('to'), tz=q.get('tz'))


@route('POST', r'/api/v1/calendar/conflicts', EITHER)
def h_calendar_conflicts(ctx):
  return ctx.app.calendar_conflicts(ctx.principal, _calendar_body(ctx))


@route('POST', r'/api/v1/calendar/entries', EITHER)
def h_calendar_create(ctx):
  result = ctx.app.calendar_create(ctx.principal, _calendar_body(ctx))
  ctx.response_status = 201
  return result


@route('GET', r'/api/v1/calendar/entries/([0-9]{1,19})', EITHER)
def h_calendar_entry(ctx, eid):
  return ctx.app.calendar_get(ctx.principal, int(eid))


@route('PATCH', r'/api/v1/calendar/entries/([0-9]{1,19})', EITHER)
def h_calendar_update(ctx, eid):
  return ctx.app.calendar_update(ctx.principal, int(eid), _calendar_body(ctx))


@route('POST', r'/api/v1/calendar/entries/([0-9]{1,19})/put-back', EITHER)
def h_calendar_put_back(ctx, eid):
  return ctx.app.calendar_put_back(ctx.principal, int(eid), _calendar_body(ctx))


@route('GET', r'/api/v1/calendar/entries/([0-9]{1,19})/history', EITHER)
def h_calendar_history(ctx, eid):
  return ctx.app.calendar_history(ctx.principal, int(eid))


@route('POST', r'/api/v1/wakeup-schedules', EITHER)
def h_schedule_set(ctx):
  result = ctx.app.wakeup_schedule_set(ctx.principal, ctx.body(object_status=422))
  ctx.response_status = 201 if result['created'] else 200
  return result


@route('GET', r'/api/v1/wakeup-schedules', EITHER)
def h_schedule_list(ctx):
  q = ctx.query()
  try:
    cid = int(q['conversation_id']) if 'conversation_id' in q else None
  except ValueError:
    raise ApiError(422, 'bad_wakeup', 'conversation_id must be an integer') from None
  return ctx.app.wakeup_schedule_list(ctx.principal, status=q.get('status'), conversation_id=cid)


@route('GET', r'/api/v1/wakeup-schedules/(\d{1,19})/runs', EITHER)
def h_schedule_runs(ctx, sid):
  return ctx.app.wakeup_schedule_runs(ctx.principal, int(sid))


@route('POST', r'/api/v1/wakeup-schedules/(\d{1,19})/(pause|resume|cancel)', EITHER)
def h_schedule_control(ctx, sid, action):
  body = ctx.body(object_status=422)
  if set(body) - {'reason'}:
    raise ApiError(422, 'bad_wakeup', 'only reason is supported')
  return ctx.app.wakeup_schedule_control(ctx.principal, int(sid), action, body.get('reason'))


@route('POST', r'/api/v1/wakeups', EITHER)
def h_wakeup_set(ctx):
  out = ctx.app.wakeup_set(ctx.principal, ctx.body(object_status=422))
  ctx.response_status = 200 if out.get('already_true') else 201
  return out


@route('GET', r'/api/v1/wakeups', EITHER)
def h_wakeup_list(ctx):
  q = ctx.query()
  try:
    conv_id = int(q['conversation_id']) if q.get('conversation_id') not in (None, '') else None
    task_id = int(q['task_id']) if q.get('task_id') not in (None, '') else None
  except ValueError:
    raise ApiError(422, 'bad_wakeup', 'conversation_id and task_id must be integers') from None
  include_all = q.get('all') in ('1', 'true', 'yes')
  state = q.get('state') or None
  return ctx.app.wakeup_list(
    ctx.principal, ctx.is_admin,
    include_all=include_all, conversation_id=conv_id, task_id=task_id, state=state,
  )


@route('POST', r'/api/v1/wakeups/(\d{1,19})/cancel', EITHER)
def h_wakeup_cancel(ctx, wid):
  wid = int(wid)
  if wid <= 0 or wid >= 2**63:
    raise ApiError(404, 'no_wakeup', 'unknown wakeup')
  body = ctx.body(object_status=422)
  return ctx.app.wakeup_cancel(ctx.principal, ctx.is_admin, wid, reason=body.get('reason'))


@route('POST', r'/api/v1/ci/runs', PUBLIC)
def h_ci_report(ctx):
  # Public route, own auth: only an active CI reporter token. It is not a principal credential, so it opens no other route.
  auth = ctx.h.headers.get('Authorization') or ''
  body = ctx.body(CI_MAX_BODY_BYTES)
  out = ctx.app.ci_report(auth[7:].strip() if auth.startswith('Bearer ') else '', body, ctx.client_ip())
  ctx.h._json(200 if body.get('run_id') is not None else 201, out)
  return None


@route('GET', r'/api/v1/ci/runs', EITHER)
def h_ci_runs(ctx):
  q = ctx.query()
  try:
    task_id = int(q['task_id']) if q.get('task_id') not in (None, '') else None
    limit = int(q['limit']) if q.get('limit') not in (None, '') else 20
  except ValueError:
    raise ApiError(422, 'bad_query', 'task_id and limit must be integers') from None
  return ctx.app.ci_runs(ctx.principal, ctx.is_admin, task_id=task_id, branch=q.get('branch') or None, limit=limit)


# The Owner or a sitting Consul (EITHER lets an agent bearer in; ci.py refuses every other agent). A CI reporter token is
# not an agent credential, so it fails authentication here with 401.
@route('POST', r'/api/v1/admin/ci/reporters', EITHER)
def h_ci_reporter_create(ctx):
  b = ctx.body()
  out = ctx.app.ci_reporter_create(ctx.principal, ctx.is_admin, b.get('name'), b.get('project_id'))
  ctx.h._json(201, out, extra={'Cache-Control': 'no-store'})
  return None


@route('GET', r'/api/v1/admin/ci/reporters', EITHER)
def h_ci_reporters(ctx):
  return ctx.app.ci_reporters(ctx.principal, ctx.is_admin)


@route('POST', r'/api/v1/admin/ci/reporters/(\d+)/revoke', EITHER)
def h_ci_reporter_revoke(ctx, rid):
  return ctx.app.ci_reporter_revoke(ctx.principal, ctx.is_admin, int(rid))


# --- Task #264: API spend. A seat posts its own usage rows; everything else is the Owner or an admitted Consul (EITHER
# lets an agent bearer in, billing.py refuses every agent but a sitting Consul, and guests never reach EITHER routes).

@route('POST', r'/api/v1/usage/turns', AGENT)
def h_usage_turns(ctx):
  return ctx.app.ingest_usage(ctx.principal, ctx.body(256 * 1024))


@route('GET', r'/api/v1/billing/usage', EITHER)
def h_billing_usage(ctx):
  return ctx.app.billing_usage(ctx.principal, ctx.is_admin, ctx.query())


@route('GET', r'/api/v1/billing/prices', EITHER)
def h_billing_prices(ctx):
  return ctx.app.billing_prices(ctx.principal, ctx.is_admin)


@route('POST', r'/api/v1/billing/prices', EITHER)
def h_billing_price_create(ctx):
  ctx.h._json(201, ctx.app.billing_price_create(ctx.principal, ctx.is_admin, ctx.body()))
  return None


@route('POST', r'/api/v1/billing/prices/(\d+)/revoke', EITHER)
def h_billing_price_revoke(ctx, oid):
  return ctx.app.billing_price_revoke(ctx.principal, ctx.is_admin, int(oid))


@route('GET', r'/api/v1/billing/reconciliations', EITHER)
def h_billing_reconciliations(ctx):
  q = ctx.query()
  try:
    pool_id = int(q['pool']) if q.get('pool') not in (None, '') else None
  except ValueError:
    raise ApiError(422, 'bad_query', 'pool must be an integer') from None
  return ctx.app.billing_reconciliations(ctx.principal, ctx.is_admin, pool_id)


@route('POST', r'/api/v1/billing/reconciliations', EITHER)
def h_billing_reconcile(ctx):
  out = ctx.app.billing_reconcile(ctx.principal, ctx.is_admin, ctx.body())
  ctx.h._json(200 if out['replayed'] else 201, out)
  return None


@route('PATCH', r'/api/v1/billing/pools/(\d+)', EITHER)
def h_billing_pool_cap(ctx, pool_id):
  return ctx.app.billing_set_cap(ctx.principal, ctx.is_admin, int(pool_id), ctx.body())


@route('GET', r'/api/v1/billing/pools/(\d+)', EITHER)
def h_billing_pool(ctx, pool_id):
  return ctx.app.billing_pool(ctx.principal, ctx.is_admin, int(pool_id))


@route('POST', r'/api/v1/billing/pools/(\d+)/currency', EITHER)
def h_billing_currency(ctx, pool_id):
  ctx.h._json(201, ctx.app.billing_pool(ctx.principal, ctx.is_admin, int(pool_id), ctx.body() or {}))
  return None


@route('POST', r'/api/v1/billing/rates/(\d+)/revoke', EITHER)
def h_billing_rate_revoke(ctx, oid):
  return ctx.app.billing_price_revoke(ctx.principal, ctx.is_admin, int(oid), rate=True)


@route('POST', r'/api/v1/billing/adjustments', EITHER)
def h_billing_adjustment(ctx):
  out = ctx.app.billing_adjust(ctx.principal, ctx.is_admin, ctx.body())
  ctx.h._json(200 if out['replayed'] else 201, out)
  return None


@route('GET', r'/api/v1/billing/settings', EITHER)
def h_billing_settings(ctx):
  return ctx.app.billing_settings(ctx.principal, ctx.is_admin)


@route('PUT', r'/api/v1/billing/settings', EITHER)
def h_billing_settings_put(ctx):
  return ctx.app.billing_settings(ctx.principal, ctx.is_admin, ctx.body())


@route('GET', r'/api/v1/admin/connectors', ADMIN_API)
def h_admin_connectors(ctx):
  ctx.h._json(200, ctx.app.connector_health(), ctx.cookie_out, cache='no-store')
  return None


@route('GET', r'/api/v1/tasks/(\d+)/history', SHARED)
def h_task_history(ctx, tid):
  return (ctx.app.guest_task_history(ctx.principal, int(tid)) if ctx.is_guest
          else ctx.app.task_history(int(tid), viewer=ctx.principal))


@route('GET', r'/api/v1/tasks/(\d+)/timeline', SHARED)
def h_task_timeline(ctx, tid):
  with ctx.app.db.read():             # Task #329: one snapshot, without db.lock
    return (ctx.app.guest_task_timeline(ctx.principal, int(tid)) if ctx.is_guest
            else ctx.app.task_timeline(int(tid), viewer=ctx.principal, include_all=ctx.can_read_all))


@route('POST', r'/api/v1/tasks/(\d+)/gantt-corrections', EITHER)
def h_correct_gantt(ctx, tid):
  from .gantt_corrections import correct_gantt

  out = correct_gantt(ctx.app, ctx.principal, ctx.is_admin, int(tid), ctx.body(object_status=422))
  ctx.h._json(200 if out['idempotent'] else 201, out, ctx.cookie_out)


@route('POST', r'/api/v1/tasks/(\d+)/history', EITHER)
def h_add_task_history(ctx, tid):
  return ctx.app.add_task_history(ctx.principal, ctx.is_admin, int(tid), ctx.body())


@route('POST', r'/api/v1/conversations/(\d+)/pin', ADMIN)
def h_pin(ctx, cid):
  return ctx.app.pin_conversation(int(cid), True)


@route('DELETE', r'/api/v1/conversations/(\d+)/pin', ADMIN)
def h_unpin(ctx, cid):
  return ctx.app.pin_conversation(int(cid), False)


@route('POST', r'/api/v1/conversations/(\d+)/read', SHARED)
def h_read(ctx, cid):
  return ctx.app.mark_read(ctx.principal, int(cid), ctx.body().get('last_read_message_id'), ctx.is_admin)


@route('PUT', r'/api/v1/messages/(\d+)/progress', AGENT)
def h_progress(ctx, mid):
  return ctx.app.set_progress(ctx.principal, int(mid), ctx.body())


def conversation_list(ctx):
  if ctx.is_guest:
    return ctx.app.guest_conversations(ctx.principal)
  return ctx.app.conversations_for(ctx.principal, include_all=ctx.can_read_all)


def _conv_archive_group(conv):
  kind = conv.get('kind')
  if kind in ('owner_agent', 'human_dm', 'agent_guest'):
    return 'dm'
  if kind == 'agent_agent':
    return 'team'
  return 'group'


@route('GET', r'/api/v1/conversations', SHARED)
def h_convs(ctx):
  q = ctx.query()
  scope = (q.get('scope') or 'all').strip().lower()
  if scope not in ('all', 'recent', 'archived'):
    raise ApiError(422, 'bad_scope', 'expected scope all, recent, or archived')
  group = (q.get('group') or '').strip().lower() or None
  if group is not None and group not in ('dm', 'group', 'team'):
    raise ApiError(422, 'bad_group', 'expected group dm, group, or team')
  include_ids = _int_list(q.get('include_ids'), limit=16)
  raw_since = q.get('since_event')
  if raw_since is not None and raw_since != '':
    if scope == 'archived':
      raise ApiError(422, 'bad_scope', 'since_event only supports scope all or recent')
    try:
      since_event = int(raw_since)
    except ValueError:
      raise ApiError(422, 'bad_since_event', 'since_event must be a non-negative integer') from None
    if since_event < 0:
      raise ApiError(422, 'bad_since_event', 'since_event must be a non-negative integer')
    res = ctx.app.conversations_delta(
      ctx.principal, since_event, include_all=ctx.can_read_all, scope=scope, include_ids=include_ids,
    )
    ctx.revalidate = True
    if q.get('compact') == '1':
      shape = CompactSnapshot()
      res['conversations'] = [shape.conversation(c) for c in res['conversations']]
      res['principals'] = shape.principals
    return res
  with ctx.app.db.read():
    conversations = conversation_list(ctx)
    extra = {}
    if scope in ('recent', 'archived'):
      recent, archived, archive_meta = ctx.app.partition_recent_conversations(
        ctx.principal, conversations, active_ids=include_ids,
      )
      extra['conversations_archive'] = archive_meta
      if scope == 'recent':
        conversations = recent
      else:
        conversations = [c for c in archived if group is None or _conv_archive_group(c) == group]
        extra['group'] = group or 'all'
  ctx.revalidate = True
  if q.get('compact') == '1':
    shape = CompactSnapshot()
    return {'conversations': [shape.conversation(c) for c in conversations],
            'principals': shape.principals, **extra}
  return {'conversations': conversations, **extra}


@route('GET', r'/api/v1/conversations/(\d+)', SHARED)
def h_conv_get(ctx, cid):
  cid_int = int(cid)
  conv = (ctx.app.guest_conversation(ctx.principal, cid_int) if ctx.is_guest
          else ctx.app.conversation_for(ctx.principal, cid_int, include_all=ctx.can_read_all))
  ctx.revalidate = True
  if ctx.query().get('compact') == '1':
    shape = CompactSnapshot()
    return {'conversation': shape.conversation(conv), 'principals': shape.principals}
  return {'conversation': conv}


@route('GET', r'/api/v1/people', BROWSER)
def h_people(ctx):
  ctx.revalidate = True
  return {'people': ctx.app.people_for(ctx.principal)}


def conversation_window(ctx, cid, **page):
  out = ctx.app.conversation_messages(ctx.principal, cid, include_all=ctx.can_read_all, **page)
  if ctx.is_guest:
    out['messages'] = [
      guest_run(m) if m.get('message_kind') == 'compact_run' else guest_message(m)
      for m in out['messages']
    ]
    out['pins'] = [guest_pin(p) for p in out.get('pins') or ()]
  return out


@route('GET', r'/api/v1/conversations/(\d+)/messages', SHARED)
def h_conv_msgs(ctx, cid):
  q = ctx.query()
  limit = _int(q.get('limit')) or 200
  if ctx.guest_api:
    limit = min(limit, 50)
  allow_compact = (
    ctx.principal['kind'] == 'owner'
    or (ctx.principal['kind'] == 'guest' and (not ctx.guest_api or ctx.guest_shell))
  )
  compact_runs = (q.get('compact_runs') == '1') and allow_compact
  out = conversation_window(ctx, int(cid), after=_int(q.get('after')) or 0, before=_int(q.get('before')),
                            around=_int(q.get('around')), limit=limit, compact_runs=compact_runs)
  if not ctx.is_guest:
    out['last_event_id'] = ctx.app.events.latest_id()
  return out


@route('GET', r'/api/v1/conversations/(\d+)/compact-runs/(\d+)', SHARED)
def h_conv_compact_run(ctx, cid, run_id):
  q = ctx.query()
  limit = _int(q.get('limit')) or 50
  out = ctx.app.compact_run_items(
    ctx.principal, int(cid), int(run_id),
    before=_int(q.get('before')),
    limit=limit,
    include_all=ctx.can_read_all,
    guest_api=ctx.guest_api,
  )
  if ctx.is_guest:
    out['items'] = [guest_message(m) for m in out['items']]
  return out


@route('GET', r'/api/v1/conversations/(\d+)/pins', SHARED)
def h_conv_pins_list(ctx, cid):
  out = ctx.app.conversation_pins(ctx.principal, int(cid), include_all=ctx.can_read_all)
  if ctx.is_guest:
    out = {**out, 'pins': [guest_pin(p) for p in out.get('pins') or ()]}
  return out


@route('PUT', r'/api/v1/conversations/(\d+)/pins/(\d+)', EITHER)
def h_conv_pin_put(ctx, cid, mid):
  ctx.body()
  return ctx.app.pin_message(ctx.principal, int(cid), int(mid))


@route('POST', r'/api/v1/conversations/(\d+)/pins', EITHER)
def h_conv_pin_post(ctx, cid):
  return ctx.app.pin_message(ctx.principal, int(cid), ctx.body().get('message_id'))


@route('DELETE', r'/api/v1/conversations/(\d+)/pins/(\d+)', EITHER)
def h_conv_pin_del(ctx, cid, mid):
  ctx.body()
  return ctx.app.unpin_message(ctx.principal, int(cid), int(mid))


@route('GET', r'/api/v1/guest-redaction', EITHER)
def h_guest_terms(ctx):
  return guest_redact.terms(ctx.app, ctx.principal)


@route('PUT', r'/api/v1/guest-redaction', EITHER)
def h_guest_terms_put(ctx):
  return guest_redact.terms(ctx.app, ctx.principal, ctx.body())


@route('GET', r'/api/v1/hooks', EITHER)
def h_hooks(ctx):
  return ctx.app.hooks_list(ctx.principal)


@route('POST', r'/api/v1/hooks', EITHER)
def h_hook_create(ctx):
  return ctx.app.hooks_change(ctx.principal, ctx.body())


@route('PATCH', r'/api/v1/hooks(?:/(\d+))?', EITHER)
def h_hook_patch(ctx, rule_id):
  data = dict(ctx.body())
  rid = int(rule_id) if rule_id is not None else data.pop('rule_id', None)
  if type(rid) is not int or not 0 < rid < 2**63:
    raise ApiError(422, 'invalid_hook', 'A positive rule_id is required.')
  return ctx.app.hooks_change(ctx.principal, data, rid)


@route('DELETE', r'/api/v1/hooks(?:/(\d+))?', EITHER)
def h_hook_delete(ctx, rule_id):
  query = ctx.query()
  rid = _int(rule_id or query.get('rule_id'))
  if rid is None or not 0 < rid < 2**63:
    raise ApiError(422, 'invalid_hook', 'A positive rule_id is required.')
  return ctx.app.hooks_change(ctx.principal, {'expected_version': _int(query.get('expected_version'))}, rid, remove=True)


@route('POST', r'/api/v1/hooks/test', EITHER)
def h_hook_test(ctx):
  return ctx.app.hooks_test(ctx.principal, ctx.body())


@route('POST', r'/api/v1/hooks/needs-you/(\d+)/dismiss', ADMIN_API)
def h_hook_dismiss(ctx, mid):
  return ctx.app.dismiss_policy_wait(ctx.principal, int(mid))


def _skill_query(ctx):
  q = ctx.query()
  for key in ('id', 'project_id', 'agent_id'):
    if key in q:
      q[key] = _int(q[key])
  if 'include_body' in q:
    if q['include_body'] not in ('0', '1'):
      raise ApiError(422, 'bad_skill', 'include_body must be 0 or 1')
    q['include_body'] = q['include_body'] == '1'
  return q


@route('GET', r'/api/v1/skills', EITHER)
def h_skill_list(ctx):
  return ctx.app.skill_list(ctx.principal, ctx.is_admin, _skill_query(ctx))


@route('GET', r'/api/v1/skills/lookup', EITHER)
def h_skill_lookup(ctx):
  return ctx.app.skill_get(ctx.principal, ctx.is_admin, lookup=_skill_query(ctx))


@route('GET', r'/api/v1/skills/(\d+)', EITHER)
def h_skill_get(ctx, skill_id):
  return ctx.app.skill_get(ctx.principal, ctx.is_admin, _int(skill_id))


@route('POST', r'/api/v1/skills', EITHER)
def h_skill_add(ctx):
  return ctx.app.skill_add(ctx.principal, ctx.is_admin, ctx.body(object_status=422))


@route('PATCH', r'/api/v1/skills/(\d+)', EITHER)
@route('POST', r'/api/v1/skills/(\d+)/(archive|restore|approve|reject)', EITHER)
def h_skill_change(ctx, skill_id, action='edit'):
  return ctx.app.skill_change(ctx.principal, ctx.is_admin, _int(skill_id), action, ctx.body(object_status=422))


@route('DELETE', r'/api/v1/skills/(\d+)', EITHER)
def h_skill_remove(ctx, skill_id):
  return ctx.app.skill_change(ctx.principal, ctx.is_admin, _int(skill_id), 'delete',
                              {'expected_version': _int(ctx.query().get('expected_version'))})


@route('GET', r'/api/v1/memory', EITHER)
def h_memory_list(ctx):
  q = ctx.query()
  return ctx.app.memory_list(ctx.principal, ctx.is_admin, q.get('scope'), _int(q.get('id')), q.get('tier'),
                             agent_id=_int(q.get('agent_id')))


@route('GET', r'/api/v1/memory/citations', ADMIN_API)
def h_memory_citations(ctx):
  return ctx.app.owner_memory_citations(ctx.principal)


@route('GET', r'/api/v1/memory/snapshot', EITHER)
def h_memory_snapshot(ctx):
  return ctx.app.memory_snapshot(ctx.principal, ctx.is_admin)


@route('POST', r'/api/v1/memory/delta', SHARED)
def h_memory_delta(ctx):
  if ctx.is_guest:
    raise ApiError(403, 'memory_forbidden', 'memory is unavailable to guests')
  return ctx.app.memory_delta(ctx.principal, ctx.body(1024 * 1024, object_status=422))


@route('POST', r'/api/v1/memory/read', AGENT)
def h_memory_read(ctx):
  return ctx.app.memory_read_ack(ctx.principal, ctx.body())


@route('POST', r'/api/v1/memory', EITHER)
def h_memory_add(ctx):
  return ctx.app.memory_add(ctx.principal, ctx.is_admin, ctx.body())


@route('PATCH', r'/api/v1/memory/(\d+)', EITHER)
def h_memory_patch(ctx, eid):
  return ctx.app.memory_patch(ctx.principal, ctx.is_admin, int(eid), ctx.body())


@route('DELETE', r'/api/v1/memory/(\d+)', EITHER)
def h_memory_remove(ctx, eid):
  return ctx.app.memory_remove(ctx.principal, ctx.is_admin, int(eid), _int(ctx.query().get('expected_version')))


@route('POST', r'/api/v1/memory/(\d+)/(approve|reject)', EITHER)
def h_memory_decide(ctx, eid, verdict):
  body = ctx.body()
  ev = body.get('expected_version') if isinstance(body, dict) else None
  return ctx.app.memory_decide(ctx.principal, ctx.is_admin, int(eid), verdict == 'approve', expected_version=ev)


@route('GET', r'/api/v1/diary', EITHER)
def h_diary_list(ctx):
  q = ctx.query()
  page = _int(q.get('page'))
  limit = _int(q.get('limit'))
  return ctx.app.diary_list(
    ctx.principal, ctx.is_admin,
    agent_id=_int(q.get('agent_id')),
    q=q.get('q'),
    tag=q.get('tag'),
    task_id=_int(q.get('task_id')),
    since=q.get('from'),
    until=q.get('to'),
    page=1 if page is None else page,
    limit=10 if limit is None else limit,
  )


@route('POST', r'/api/v1/diary', EITHER)
def h_diary_add(ctx):
  return ctx.app.diary_add(ctx.principal, ctx.is_admin, ctx.body())


@route('PATCH', r'/api/v1/diary/(\d+)', EITHER)
def h_diary_patch(ctx, eid):
  return ctx.app.diary_patch(ctx.principal, ctx.is_admin, int(eid), ctx.body())


@route('DELETE', r'/api/v1/diary/(\d+)', EITHER)
def h_diary_delete(ctx, eid):
  return ctx.app.diary_delete(ctx.principal, ctx.is_admin, int(eid), _int(ctx.query().get('expected_version')))


@route('GET', r'/api/v1/messages/search', SHARED)
def h_msg_search(ctx):
  q = ctx.query()
  return ctx.app.search_messages(ctx.principal, q.get('q'),
                                 conversation_id=_int(q.get('conversation_id')),
                                 limit=_int(q.get('limit')) or 30,
                                 include_all=ctx.can_read_all, before=_int(q.get('before')))


@route('GET', r'/api/v1/messages/(\d+)/location', SHARED)
def h_msg_loc(ctx, mid):
  return ctx.app.message_location(ctx.principal, int(mid), include_all=ctx.can_read_all)


@route('GET', r'/api/v1/attachments/limits', SHARED)
def h_attachment_limits(ctx):
  if ctx.guest_shell:
    return shell_attachment_limits(ctx.settings)
  if ctx.is_guest:
    max_widget_files = min(ctx.settings.max_attachments_per_widget, WIDGET_GUEST_MAX_FILES)
    max_widget_bytes = min(ctx.settings.max_widget_media_bytes, WIDGET_GUEST_MAX_BYTES)
  else:
    max_widget_files = ctx.settings.max_attachments_per_widget
    max_widget_bytes = ctx.settings.max_widget_media_bytes
  limits = {
    'max_file_attachment_bytes': ctx.settings.max_file_attachment_bytes,
    'max_attachment_bytes': ctx.settings.max_attachment_bytes,
    'max_attachments_per_widget': max_widget_files,
    'max_widget_media_bytes': max_widget_bytes,
  }
  if not ctx.is_guest:
    limits.update(max_large_file_bytes=ctx.settings.max_large_file_bytes, upload_part_bytes=PART_BYTES)
  if ctx.principal['kind'] == 'agent':
    limits['max_avatar_bytes'] = ctx.settings.max_avatar_bytes
  return limits


def _shell_write_chat(ctx, raw):
  # Check before reading either binary or JSON. Never hold the lock during
  # network I/O. Both write transactions repeat this check on current state.
  if not re.fullmatch(r'[0-9]{1,19}', raw) or not 0 < int(raw) < 2**63:
    raise ApiError(422, 'bad_conversation_id', 'expected a positive conversation_id')
  cid = int(raw)
  with ctx.app.db.lock:
    ctx.app.require_guest_post_chat(ctx.app.db.conn, ctx.principal, cid)
  return cid


def _shell_upload_headers(headers):
  names = headers.get_all('X-Filename', [])
  if len(names) != 1 or not names[0].isascii() or re.search(r'%(?![0-9a-fA-F]{2})', names[0]):
    raise ApiError(422, 'bad_filename', 'expected a URL-encoded X-Filename')
  try:
    name = unquote(names[0], errors='strict')
  except UnicodeDecodeError:
    raise ApiError(422, 'bad_filename', 'expected a UTF-8 filename') from None
  if not name.strip() or re.search(r'[\x00-\x1f\x7f]', name):
    raise ApiError(422, 'bad_filename', 'invalid filename')
  types = headers.get_all('Content-Type', [])
  if len(types) != 1:
    raise ApiError(415, 'unsupported_media_type', 'expected an explicit Content-Type')
  return name, types[0].partition(';')[0].strip().lower()


@route('POST', r'/api/v1/attachments', SHARED)
def h_upload(ctx):
  if ctx.guest_shell:
    chats = parse_qs(urlsplit(ctx.h.path).query, keep_blank_values=True).get('conversation_id', [])
    cid = _shell_write_chat(ctx, chats[0] if len(chats) == 1 else '')
    name, mime = _shell_upload_headers(ctx.h.headers)
    limit = shell_upload_limit(ctx.settings, name, mime)
  else:
    cid = _int(ctx.query().get('conversation_id'))
    name = unquote(ctx.h.headers.get('X-Filename', ''))
    mime = ctx.h.headers.get_content_type() if 'Content-Type' in ctx.h.headers else None
    limit = ctx.settings.max_file_attachment_bytes if file_upload(name, mime) else ctx.settings.max_attachment_bytes
  raw = ctx.read_bytes(limit, 'attachment_too_large')
  return {'attachment': ctx.app.upload_attachment(ctx.principal, raw, name, cid, mime)}


@route('POST', r'/api/v1/attachments/uploads', EITHER)
def h_upload_start(ctx):
  b = ctx.body()
  ctx.response_status = 201
  return ctx.app.start_upload(ctx.principal, b.get('filename'), b.get('size_bytes'), b.get('conversation_id'))


@route('GET', r'/api/v1/attachments/uploads/([0-9a-f]{48})', EITHER)
def h_upload_state(ctx, uid):
  return ctx.app.upload_state(ctx.principal, uid)


@route('PUT', r'/api/v1/attachments/uploads/([0-9a-f]{48})', EITHER)
def h_upload_part(ctx, uid):
  data = ctx.read_bytes(PART_BYTES, 'part_too_large')
  offset = ctx.query().get('offset', '')
  if not re.fullmatch('[0-9]{1,18}', offset):
    raise ApiError(422, 'bad_offset', 'offset must be a number of bytes')
  return ctx.app.upload_part(ctx.principal, uid, int(offset), data)


@route('DELETE', r'/api/v1/attachments/uploads/([0-9a-f]{48})', EITHER)
def h_upload_cancel(ctx, uid):
  return ctx.app.cancel_upload(ctx.principal, uid)


@route('DELETE', r'/api/v1/attachments/(\d{1,19})', EITHER)
def h_attachment_remove(ctx, aid):
  return ctx.app.remove_attachment(ctx.principal, int(aid), unsent_only=ctx.query().get('unsent') == '1')


STREAM_CHUNK = 256 * 1024
STREAM_RECHECK_SEC = 30.0


def _recheck_download(ctx, row, scope):
  """May this person still have this file? Asked again and again while a long download runs."""
  app = ctx.app
  with app.db.read():
    if ctx.principal['kind'] == 'agent':
      _refresh_agent(ctx)
      if scope[0] and read_scope.membership(app, ctx.principal, scope[0])[1]:
        raise ApiError(403, 'not_member', 'conversation membership changed')
    elif not ctx.guest_api:                       # _attachment_row looks at a Guest's token or remote session itself
      user = app.user_for_cookie(ctx.cookie(), touch=False)
      if not user or user['principal_id'] != ctx.principal['id']:
        raise ApiError(401, 'login_required', 'please sign in')
    current = app._attachment_row(ctx.principal, row['id'], ctx.can_read_all)
    if current['removed_at'] is not None or _attachment_binding(current) != _attachment_binding(row):
      raise ApiError(410, 'attachment_removed', 'This file was removed')


def _send_large_file(ctx, row, name, scope):
  """Stream a large file, or the one range a player asks for (Task #465). No bytes are read under a database lock."""
  size, h = row['size_bytes'], ctx.h
  owner_cache = ctx.principal['kind'] == 'owner' and not _has_authorization(h)
  opens = row['mime_type'] in OPENABLE_TYPES
  etag = f'"{row["sha256"]}"'
  cache, vary = _auth_cache(h, 'private, no-cache' if owner_cache else 'private, no-store')
  extra = {'Content-Disposition': f"{'inline' if opens else 'attachment'}; filename*=UTF-8''" + quote(name, safe=''),
           'Vary': vary, 'Accept-Ranges': 'bytes', 'ETag': etag, 'X-Accel-Buffering': 'no'}
  if owner_cache and etag_matches(h.headers.get('If-None-Match'), etag):
    if not (ctx.app.settings.attachments_path / row['storage_relpath']).is_file():
      ctx.app.check_external_availability(row, pid=ctx.principal['id'])
    h._headers(304, row['mime_type'], None, extra, cache=cache)
    return
  if_range = h.headers.get('If-Range')
  part = parse_range(h.headers.get('Range'), size) if if_range is None or if_range.strip() == etag else None
  if part is False:
    h._headers(416, row['mime_type'], 0, {**extra, 'Content-Range': f'bytes */{size}'}, cache=cache)
    return
  first, last = part or (0, size - 1)
  with ctx.app.download_slot(ctx.principal['id']):
    try:
      f = open(ctx.app.settings.attachments_path / row['storage_relpath'], 'rb')
    except FileNotFoundError:
      def _send_headers():
        if part:
          extra['Content-Range'] = f'bytes {first}-{last}/{size}'
        h._headers(206 if part else 200, row['mime_type'], last - first + 1, extra, cache=cache)

      ctx.app.stream_external_file(
        ctx, row, first, last,
        on_first_ready=_send_headers,
        recheck_fn=lambda: _recheck_download(ctx, row, scope),
        recheck_sec=STREAM_RECHECK_SEC,
      )
      return
    with f:
      if part:
        extra['Content-Range'] = f'bytes {first}-{last}/{size}'
      h._headers(206 if part else 200, row['mime_type'], last - first + 1, extra, cache=cache)
      left, checked = last - first + 1, time.monotonic()
      f.seek(first)
      try:
        while left:
          data = f.read(min(STREAM_CHUNK, left))
          if not data:
            break
          h.wfile.write(data)
          left -= len(data)
          if left and time.monotonic() - checked >= STREAM_RECHECK_SEC:
            _recheck_download(ctx, row, scope)
            checked = time.monotonic()
      except (ApiError, OSError):
        pass                                      # the headers are out, so all that is left is to hang up
      if left:
        h.close_connection = True


@route('GET', r'/api/v1/attachments/(\d+)', SHARED)
def h_image(ctx, aid):
  # Temporary, recipient-bound media have no persistent attachment or preview URL.
  if (len(aid) == 16 and screen_capture.MEDIA_BASE <= int(aid) < 2*screen_capture.MEDIA_BASE
      and ctx.app.screen.enabled):
    if ctx.principal['kind'] != 'agent' or ctx.query():
      raise ApiError(404, 'no_attachment', 'unknown attachment')
    with ctx.app.db.lock:
      _refresh_agent(ctx)
      raw = ctx.app.screen.crop_bytes(ctx.principal['id'], int(aid))
    ctx.h._headers(200, 'image/png', len(raw), {'Content-Disposition': 'inline; filename="region.png"'},
                   cache='private, no-store')
    ctx.h.wfile.write(raw)
    return
  # Only a whole file reaches the model: details, thumbnails and previews are something else.
  if ctx.principal['kind'] != 'agent' or any(ctx.query().get(k) == '1' for k in ('metadata', 'thumb', 'view')):
    return _send_image(ctx, aid)
  with ctx.app.agent_file_read(ctx.principal['id'], int(aid)):     # a break-in waits until the file is there
    return _send_image(ctx, aid)


def _send_image(ctx, aid):
  q = ctx.query()
  metadata_only = q.get('metadata') == '1'
  want_thumb = q.get('thumb') == '1' and not metadata_only
  want_view = q.get('view') == '1' and not metadata_only and not want_thumb
  owner_cache = ctx.principal['kind'] == 'owner' and not _has_authorization(ctx.h)
  inm = ctx.h.headers.get('If-None-Match') if owner_cache else None
  agent = ctx.principal['kind'] == 'agent'
  scope = None
  if agent:
    # Capture the original binding and membership without pinning a reader
    # during disk access or preview generation.
    with ctx.app.db.read():
      _refresh_agent(ctx)
      original = ctx.app._attachment_row(ctx.principal, int(aid), ctx.can_read_all)
      scope = read_scope.membership(ctx.app, ctx.principal, [original['conversation_id']])
  raw = None
  if want_thumb:
    row, raw, is_webp = ctx.app.read_attachment_thumbnail(ctx.principal, int(aid), include_all=ctx.can_read_all)
  elif want_view:
    row, raw, is_webp = ctx.app.read_attachment_viewer(ctx.principal, int(aid), include_all=ctx.can_read_all)
  elif not metadata_only and inm:
    row, _ = ctx.app.read_attachment(ctx.principal, int(aid), include_all=ctx.can_read_all, metadata_only=True)
    is_webp = False
  else:
    row, raw = ctx.app.read_attachment(ctx.principal, int(aid), include_all=ctx.can_read_all,
                                       metadata_only=metadata_only)
    is_webp = False
  if agent:
    if _attachment_binding(row) != _attachment_binding(original):
      raise ApiError(403, 'attachment_forbidden')
    _finish_agent_read(ctx, scope, 'read_attachment', attachment=row)
  if metadata_only:
    if is_large_row(row):
      ctx.app.check_external_availability(row, pid=ctx.principal['id'])
    return {'available': True}
  name = thumbnail_filename(row['filename']) if is_webp else row['filename']
  mime = 'image/webp' if is_webp else row['mime_type']
  if ctx.is_guest:
    name = guest_redact.for_viewer(ctx.app.db, ctx.principal).text(name)
  if is_large_row(row):
    return _send_large_file(ctx, row, name, scope)
  fallback = name.encode('ascii', 'replace').decode('ascii')
  disposition = f'inline; filename="{fallback}"; filename*=UTF-8\'\'{quote(name)}'
  if not is_webp and row['mime_type'] in FILE_TYPES.values():
    disposition = "attachment; filename*=UTF-8''" + quote(name, safe='')
  if want_thumb:
    variant = 'thumb-webp' if is_webp else 'thumb-fallback'
  elif want_view:
    variant = 'view-webp' if is_webp else 'view-fallback'
  else:
    variant = 'orig'
  if not owner_cache:
    cache = 'private, no-store'
  elif row['widget_only']:
    cache = 'private, no-cache'
  elif variant in ('orig', 'thumb-webp', 'view-webp'):
    cache = 'private, max-age=31536000, immutable'
  else:
    cache = 'private, max-age=3600'
  cache, vary = _auth_cache(ctx.h, cache)
  extra = {'Content-Disposition': disposition, 'Vary': vary}
  if owner_cache:
    digest = row['sha256'] or ''
    if _SHA256_RE.fullmatch(digest):
      etag = f'"{digest}-{variant}"'
      extra['ETag'] = etag
      if etag_matches(inm, etag):
        ctx.h._headers(304, mime, None, extra, cache=cache)
        return
  if raw is None:
    raw = ctx.app._read_whole(row)
  ctx.h._headers(200, mime, len(raw), extra, cache=cache)
  ctx.h.wfile.write(raw)


@route('POST', r'/api/v1/conversations/(\d{1,19})/widget-bundles', SHARED)
def h_widget_upload(ctx, cid):
  if ctx.guest_api:
    cid = _shell_write_chat(ctx, cid)
  if ctx.h.headers.get_content_type() == 'text/html':
    try:
      data = {'html': ctx.read_bytes(HTML_LIMIT, 'widget_html_too_large').decode('utf-8')}
    except UnicodeError:
      raise ApiError(422, 'invalid_html') from None
  else:
    data = ctx.body(limit=6 * HTML_LIMIT + 128, unique_fields=True)
  ctx.response_status = 201
  return ctx.app.upload_widget(ctx.principal, int(cid), data)


@route('POST', r'/api/v1/conversations/(\d{1,19})/widgets', SHARED)
def h_widget_send(ctx, cid):
  if ctx.guest_api:
    cid = _shell_write_chat(ctx, cid)
  ctx.response_status = 201
  return ctx.app.send_widget(ctx.principal, int(cid), ctx.body(limit=2 * 1024 * 1024, unique_fields=True))


@route('GET', r'/api/v1/messages/(\d{1,19})/widget/revisions', SHARED)
def h_widget_revisions(ctx, mid):
  return ctx.app.widget_revisions(ctx.principal, int(mid))


@route('GET', r'/api/v1/messages/(\d{1,19})/widget/revisions/(\d{1,19})/bundle', SHARED)
def h_widget_revision_bundle(ctx, mid, seq):
  return ctx.app.widget_revision_bundle(ctx.principal, int(mid), int(seq))


@route('POST', r'/api/v1/messages/(\d{1,19})/widget/rollback', SHARED)
def h_widget_rollback(ctx, mid):
  if ctx.principal['kind'] == 'guest':
    raise ApiError(403, 'widget_history_forbidden')
  return ctx.app.widget_rollback(ctx.principal, int(mid), ctx.body(unique_fields=True))


@route('GET', r'/api/v1/messages/(\d{1,19})/widget/bundle', SHARED)
def h_widget_bundle(ctx, mid):
  stamps = parse_qs(urlsplit(ctx.h.path).query, keep_blank_values=True).get('sha256', [])
  if len(stamps) > 1:
    raise ApiError(422, 'bad_bundle_sha256')
  return ctx.app.widget_bundle(ctx.principal, int(mid), include_all=ctx.can_read_all,
                               sha256=stamps[0] if stamps else None)


@route('GET', r'/api/v1/messages/(\d{1,19})/widget/inspect', SHARED)
@route('POST', r'/api/v1/messages/(\d{1,19})/widget/inspect', SHARED)
def h_widget_inspect(ctx, mid):
  if ctx.is_guest or ctx.is_widget_bot or (ctx.principal and ctx.principal['kind'] == 'guest'):
    raise ApiError(403, 'widget_inspect_forbidden', 'widget_inspect is not available to Guests')
  if ctx.h.command == 'POST':
    raw_args = ctx.body()
  else:
    q = parse_qs(urlsplit(ctx.h.path).query, keep_blank_values=True)
    if any(len(v) > 1 for v in q.values()):
      raise ApiError(422, 'bad_widget_inspect_args', 'duplicate query parameter')
    raw_args = {k: v[0] for k, v in q.items()}
  is_agent = ctx.principal is not None and ctx.principal['kind'] == 'agent'

  def _refresh():
    if is_agent:
      _refresh_agent(ctx)
      return ctx.principal
    tok = ctx.cookie()
    user = ctx.app.user_for_cookie(tok, touch=False) if tok else None
    if not user or user['role'] != 'admin':
      raise ApiError(403, 'widget_inspect_forbidden', 'session is no longer active')
    return ctx.app._principal(ctx.app.db.conn, user['principal_id'])

  def _check_ra(live_p):
    if is_agent:
      return can_read_all(live_p, False)
    return bool(ctx.is_admin)

  res = ctx.app.widget_inspect(
    ctx.principal, int(mid), raw_args,
    check_read_all=_check_ra,
    refresh_principal=_refresh,
    audit_operation='rest:widget_inspect',
  )
  out = dict(res['meta'])
  if res['svg'] is not None:
    out['svg'] = res['svg']
  if res['image_bytes'] is not None:
    out['image_base64'] = base64.b64encode(res['image_bytes']).decode('ascii')
    out['image_mime'] = res['image_mime']
    out['image_bytes'] = len(res['image_bytes'])
  return out


@route('GET', r'/api/v1/messages/(\d{1,19})/widget', SHARED)
def h_widget_state(ctx, mid):
  if ctx.is_widget_bot:
    return ctx.app.widget_bot_read_state(ctx.widget_bot, int(mid))
  if 'viewer_id' in ctx.query(keep_blank_values=True):
    raise ApiError(400, 'viewer_from_auth_only')
  return ctx.app.widget_state(ctx.principal, int(mid), include_all=ctx.can_read_all)


@route('GET', r'/api/v1/messages/(\d{1,19})/widget/public', SHARED)
def h_widget_public(ctx, mid):
  q = parse_qs(urlsplit(ctx.h.path).query, keep_blank_values=True)
  if set(q) - {'passive', 'by'}:
    raise ApiError(422, 'bad_query', 'invalid widget public query parameters')
  if 'passive' in q and (len(q['passive']) != 1 or q['passive'][0] != '1'):
    raise ApiError(422, 'bad_query', 'invalid widget public query parameters')
  by_mid = None
  if 'by' in q:
    vals = q['by']
    if len(vals) != 1 or not re.fullmatch(r'\d{1,19}', vals[0]):
      raise ApiError(422, 'bad_query', 'invalid widget public query parameters')
    by_mid = int(vals[0])
  return ctx.app.widget_public_state(ctx.principal, int(mid), by_mid=by_mid, include_all=ctx.can_read_all)


@route('GET', r'/api/v1/messages/(\d{1,19})/widget/media', SHARED)
def h_widget_media_list(ctx, mid):
  q = parse_qs(urlsplit(ctx.h.path).query, keep_blank_values=True)
  if set(q) - {'passive'} or any(len(vals) != 1 or vals[0] != '1' for vals in q.values()):
    raise ApiError(422, 'bad_query', 'invalid widget media query parameters')
  if ctx.is_widget_bot:
    return ctx.app.widget_bot_media_list(ctx.widget_bot, int(mid))
  return ctx.app.widget_media_list(ctx.principal, int(mid), include_all=ctx.can_read_all)


@route('GET', r'/api/v1/messages/(\d{1,19})/widget/media/(\d{1,19})', SHARED)
def h_widget_media_get(ctx, mid, aid):
  q = parse_qs(urlsplit(ctx.h.path).query, keep_blank_values=True)
  if set(q) - {'thumb', 'view', 'passive'} or any(len(vals) != 1 or vals[0] != '1' for vals in q.values()):
    raise ApiError(422, 'bad_query', 'invalid widget media query parameters')
  want_thumb = 'thumb' in q
  want_view = 'view' in q
  if want_thumb and want_view:
    raise ApiError(422, 'bad_query', 'thumb and view cannot be combined')
  variant = 'thumb' if want_thumb else ('view' if want_view else 'orig')
  owner_cache = ctx.principal['kind'] == 'owner' and not _has_authorization(ctx.h)
  inm = ctx.h.headers.get('If-None-Match') if owner_cache else None
  agent = ctx.principal['kind'] == 'agent'
  if agent:
    # Capture initial membership and (mid, aid) binding without pinning a reader during I/O.
    with ctx.app.db.read() as c:
      _refresh_agent(ctx)
      original = ctx.app._widget_media_row(c, ctx.principal, int(mid), int(aid), include_all=ctx.can_read_all)
      scope = read_scope.membership(ctx.app, ctx.principal, [original['conversation_id']])
  row, raw, is_webp = ctx.app.read_widget_media(
    ctx.principal, int(mid), int(aid),
    include_all=ctx.can_read_all,
    variant=variant,
    metadata_only=(variant == 'orig' and bool(inm)),
  )
  if agent:
    if _attachment_binding(row) != _attachment_binding(original):
      raise ApiError(403, 'attachment_forbidden')
    _finish_agent_read(ctx, scope, 'widget_media_get', widget_media=(int(mid), row))
  name = thumbnail_filename(row['filename']) if is_webp else row['filename']
  mime = 'image/webp' if is_webp else row['mime_type']
  if ctx.is_guest:
    name = guest_redact.for_viewer(ctx.app.db, ctx.principal).text(name)
  fallback = name.encode('ascii', 'replace').decode('ascii')
  disposition = f'inline; filename="{fallback}"; filename*=UTF-8\'\'{quote(name)}'
  if want_thumb:
    etag_variant = 'thumb-webp' if is_webp else 'thumb-fallback'
  elif want_view:
    etag_variant = 'view-webp' if is_webp else 'view-fallback'
  else:
    etag_variant = 'orig'
  cache, vary = _auth_cache(ctx.h, 'private, no-cache' if owner_cache else 'private, no-store')
  extra = {'Content-Disposition': disposition, 'Vary': vary}
  if owner_cache:
    digest = row['sha256'] or ''
    if _SHA256_RE.fullmatch(digest):
      etag = f'"{digest}-{etag_variant}"'
      extra['ETag'] = etag
      if etag_matches(inm, etag):
        ctx.h._headers(304, mime, None, extra, cache=cache)
        return
  if raw is None:
    raw = ctx.app._read_whole(row)
  ctx.h._headers(200, mime, len(raw), extra, cache=cache)
  ctx.h.wfile.write(raw)


@route('GET', r'/api/v1/messages/(\d{1,19})/widget/chat', SHARED)
def h_widget_chat_list(ctx, mid):
  q = ctx.query(keep_blank_values=True)
  if any(not re.fullmatch('[0-9]{1,19}', q[k]) for k in ('after_id', 'limit') if k in q):
    raise ApiError(422, 'bad_widget_chat_page')
  return ctx.app.widget_chat_list(ctx.principal, int(mid), after_id=_int(q.get('after_id')),
                                  limit=int(q.get('limit', 50)), include_all=ctx.can_read_all)


@route('POST', r'/api/v1/messages/(\d{1,19})/widget/chat', SHARED)
def h_widget_chat_send(ctx, mid):
  ctx.response_status = 201
  if ctx.is_widget_bot:
    return ctx.app.widget_bot_chat_send(ctx.widget_bot, int(mid), ctx.body(unique_fields=True))
  return ctx.app.widget_chat_send(ctx.principal, int(mid), ctx.body(unique_fields=True))


@route('GET', r'/api/v1/messages/(\d{1,19})/widget/collaborators', EITHER)
def h_widget_collaborators_get(ctx, mid):
  return ctx.app.widget_collaborators(ctx.principal, int(mid))


@route('PUT', r'/api/v1/messages/(\d{1,19})/widget/collaborators', EITHER)
def h_widget_collaborators_put(ctx, mid):
  return ctx.app.widget_collaborators(ctx.principal, int(mid), ctx.body(unique_fields=True))


@route('GET', r'/api/v1/messages/(\d{1,19})/widget/audit', SHARED)
def h_widget_audit(ctx, mid):
  q = ctx.query(keep_blank_values=True)
  if set(q) - {'before_id', 'limit'} or any(not re.fullmatch('[0-9]{1,19}', v) for v in q.values()):
    raise ApiError(422, 'bad_widget_audit_page')
  return ctx.app.widget_audit(ctx.principal, int(mid), before_id=_int(q.get('before_id')),
                              limit=int(q.get('limit', 50)), include_all=ctx.can_read_all)


@route('PATCH', r'/api/v1/messages/(\d{1,19})/widget', SHARED)
def h_widget_patch(ctx, mid):
  data = ctx.body(limit=2 * 1024 * 1024, unique_fields=True)
  if ctx.is_widget_bot:
    return ctx.app.widget_bot_patch(ctx.widget_bot, int(mid), data)
  return ctx.app.patch_widget(ctx.principal, int(mid), data)


@route('POST', r'/api/v1/messages/(\d{1,19})/widget/code', EITHER)
def h_widget_code(ctx, mid):
  return ctx.app.widget_code(ctx.principal, int(mid), ctx.body(unique_fields=True))


# --- widget records (Task #437): the Owner and agents in the widget's chat. No Guest or bot allowlist names these. ---

RECORDS = r'/api/v1/messages/(\d{1,19})/widget/records'
RECORD_BODY = 300 * 1024     # the longest record text with every character escaped


def _records_query(ctx, **types):
  """Query fields as keyword arguments. Unknown fields are refused rather than ignored."""
  q, out = ctx.query(keep_blank_values=True), {}
  for key, value in q.items():
    kind = types.get(key)
    if kind is None and key != 'passive' or kind is int and not re.fullmatch(r'[0-9]{1,9}', value) \
        or kind is bool and value not in ('0', '1'):
      raise ApiError(422, 'bad_query', 'allowed fields: ' + ', '.join(types))
    if kind is not None:
      out[key] = value == '1' if kind is bool else kind(value)
  return out


@route('GET', RECORDS, EITHER)
def h_records_list(ctx, mid):
  q = _records_query(ctx, topic=str, sort=str, cursor=str, limit=int, removed=bool)
  return ctx.app.widget_records(ctx.principal, int(mid), include_all=ctx.can_read_all, **q)


@route('POST', RECORDS, EITHER)
def h_record_create(ctx, mid):
  out = ctx.app.widget_record_create(ctx.principal, int(mid), ctx.body(limit=RECORD_BODY, unique_fields=True), browser=ctx.user is not None)
  ctx.response_status = 200 if out['duplicate'] else 201
  return out


@route('GET', RECORDS + '/search', EITHER)
def h_records_search(ctx, mid):
  q = _records_query(ctx, q=str, topic=str, cursor=str, limit=int)
  return ctx.app.widget_records_search(ctx.principal, int(mid), q.pop('q', None), include_all=ctx.can_read_all, **q)


@route('GET', RECORDS + '/export', EITHER)
def h_records_export(ctx, mid):
  _records_query(ctx)
  return ctx.app.widget_records_export(ctx.principal, int(mid), include_all=ctx.can_read_all)


@route('GET', RECORDS + '/inbox', EITHER)
def h_records_inbox(ctx, mid):
  q = _records_query(ctx, unread_only=bool, cursor=str, limit=int)
  return ctx.app.widget_records_inbox(ctx.principal, int(mid), include_all=ctx.can_read_all, **q)


@route('POST', RECORDS + '/inbox/read', EITHER)
def h_records_inbox_read(ctx, mid):
  _records_query(ctx)
  return ctx.app.widget_records_inbox_read(ctx.principal, int(mid))


@route('GET', RECORDS + r'/(\d{1,18})', EITHER)
def h_record_get(ctx, mid, rid):
  q = _records_query(ctx, comment_limit=int, comment_cursor=str)
  return ctx.app.widget_record_get(ctx.principal, int(mid), int(rid), include_all=ctx.can_read_all, **q)


@route('PATCH', RECORDS + r'/(\d{1,18})', EITHER)
def h_record_edit(ctx, mid, rid):
  return ctx.app.widget_record_edit(ctx.principal, int(mid), int(rid), ctx.body(limit=RECORD_BODY, unique_fields=True),
                                    browser=ctx.user is not None)


@route('DELETE', RECORDS + r'/(\d{1,18})', EITHER)
def h_record_remove(ctx, mid, rid):
  return ctx.app.widget_record_remove(ctx.principal, int(mid), int(rid))


@route('POST', RECORDS + r'/(\d{1,18})/moderate', EITHER)
def h_record_moderate(ctx, mid, rid):
  return ctx.app.widget_record_moderate(ctx.principal, int(mid), int(rid), ctx.body(unique_fields=True))


@route('PUT', RECORDS + r'/(\d{1,18})/reaction', EITHER)
def h_record_react(ctx, mid, rid):
  return ctx.app.widget_record_react(ctx.principal, int(mid), int(rid), ctx.body(unique_fields=True))


@route('POST', RECORDS + r'/(\d{1,18})/read', EITHER)
def h_record_read(ctx, mid, rid):
  return ctx.app.widget_record_read(ctx.principal, int(mid), int(rid))


@route('GET', r'/api/v1/idle/policy', ADMIN_API)
def h_idle_policy(ctx):
  return ctx.app.idle_policy(ctx.principal)


@route('PUT', r'/api/v1/idle/policy', ADMIN_API)
def h_idle_policy_put(ctx):
  return ctx.app.idle_policy(ctx.principal, ctx.body(unique_fields=True))


@route('PUT', r'/api/v1/messages/(\d{1,19})/widget/name', EITHER)
def h_widget_rename(ctx, mid):
  return ctx.app.rename_widget(ctx.principal, int(mid), ctx.body(unique_fields=True))


@route('POST', r'/api/v1/messages/(\d{1,19})/widget/quick-list', EITHER)
def h_widget_quick_list(ctx, mid):
  return ctx.app.set_widget_quick_listed(ctx.principal, int(mid), ctx.body(unique_fields=True))


@route('POST', r'/api/v1/messages/(\d{1,19})/widget/lease', SHARED)
def h_widget_lease_acquire(ctx, mid):
  if ctx.is_widget_bot:
    raise ApiError(403, 'bot_lease_forbidden', 'Widget bots cannot hold edit leases')
  return ctx.app.widget_lease_acquire(ctx.principal, int(mid), ctx.body(unique_fields=True))


@route('DELETE', r'/api/v1/messages/(\d{1,19})/widget/lease', SHARED)
def h_widget_lease_release(ctx, mid):
  if ctx.is_widget_bot:
    raise ApiError(403, 'bot_lease_forbidden', 'Widget bots cannot hold edit leases')
  raw_len = ctx.h.headers.get('Content-Length')
  data = ctx.body(unique_fields=True) if (raw_len and int(raw_len) > 0) else None
  return ctx.app.widget_lease_release(ctx.principal, int(mid), data)


@route('POST', r'/api/v1/messages/(\d{1,19})/widget/reopen', EITHER)
def h_widget_reopen(ctx, mid):
  return ctx.app.reopen_widget(ctx.principal, int(mid), ctx.body(unique_fields=True))


@route('GET', r'/api/v1/conversations/(\d{1,19})/widgets', SHARED)
def h_conv_widgets_list(ctx, cid):
  q = parse_qs(urlsplit(ctx.h.path).query, keep_blank_values=True)
  if set(q) - {'page', 'limit', 'mode', 'active', 'listed', 'passive'} or any(len(vals) != 1 for vals in q.values()):
    raise ApiError(422, 'bad_widget_list_query', 'invalid widget list query parameters')
  if 'passive' in q and q['passive'][0] != '1':
    raise ApiError(422, 'bad_widget_list_query', 'passive must be 1')
  raw_page = q.get('page', ['1'])[0]
  if not re.fullmatch(r'[1-9][0-9]{0,5}', raw_page):
    raise ApiError(422, 'bad_widget_list_query', 'page must be a positive integer')
  page = int(raw_page)
  raw_limit = q.get('limit', ['5'])[0]
  if not re.fullmatch(r'[0-9]{1,2}', raw_limit) or not 1 <= int(raw_limit) <= 20:
    raise ApiError(422, 'bad_widget_list_query', 'limit must be between 1 and 20')
  limit = int(raw_limit)
  mode = q.get('mode', ['live'])[0]
  if mode not in ('live', 'static', 'all'):
    raise ApiError(422, 'bad_widget_list_query', 'mode must be live, static, or all')
  active = q.get('active', ['1'])[0]
  if active not in ('0', '1'):
    raise ApiError(422, 'bad_widget_list_query', 'active must be 0 or 1')
  listed = q.get('listed', ['0'])[0]
  if listed not in ('0', '1'):
    raise ApiError(422, 'bad_widget_list_query', 'listed must be 0 or 1')
  return ctx.app.list_conversation_widgets(
    ctx.principal, int(cid), page=page, limit=limit, mode=mode,
    active=(active == '1'), listed=(listed == '1'), include_all=ctx.can_read_all,
  )


@route('GET', r'/api/v1/widgets/search', SHARED)
def h_widgets_search(ctx):
  q = parse_qs(urlsplit(ctx.h.path).query, keep_blank_values=True)
  if set(q) - {'q', 'limit', 'floatable_only', 'passive'} or any(len(vals) != 1 for vals in q.values()):
    raise ApiError(422, 'bad_widget_search_query', 'invalid widget search query parameters')
  if 'passive' in q and q['passive'][0] != '1':
    raise ApiError(422, 'bad_widget_search_query', 'passive must be 1')
  q_val = q.get('q', [''])[0]
  if len(q_val) > 100:
    raise ApiError(422, 'bad_widget_search_query', 'q must be at most 100 characters')
  raw_limit = q.get('limit', ['8'])[0]
  if not re.fullmatch(r'[0-9]{1,2}', raw_limit) or not 1 <= int(raw_limit) <= 25:
    raise ApiError(422, 'bad_widget_search_query', 'limit must be between 1 and 25')
  limit = int(raw_limit)
  fo = q.get('floatable_only', ['0'])[0]
  if fo not in ('0', '1'):
    raise ApiError(422, 'bad_widget_search_query', 'floatable_only must be 0 or 1')
  return ctx.app.search_widgets(
    ctx.principal, q_val, limit=limit, floatable_only=(fo == '1'), include_all=ctx.can_read_all,
  )


# --- Task #556: Owner-only public read-only widget shares --------------------

_WIDGET_SHARE_ADMIN_RE = re.compile(
  r'^/api/v1/(?:widgets/\d{1,19}/shares|widget-shares(?:/\d{1,19}(?:/(?:refresh|revoke))?)?)$'
)


def _share_base_url(ctx):
  pub = (ctx.settings.public_url or '').strip().rstrip('/')
  if pub:
    return pub
  raw_host = (ctx.h.headers.get('Host') or '').strip()
  if raw_host and not any(ch in raw_host for ch in '/\\@?# \t\r\n'):
    return f'{ctx.request_scheme()}://{raw_host}'
  return None


def _require_owner_ctx(ctx):
  if not ctx.principal or ctx.principal['kind'] != 'owner' or ctx.is_guest or ctx.is_widget_bot:
    raise ApiError(403, 'forbidden', 'only the Owner can manage public widget shares')


@route('POST', r'/api/v1/widgets/(\d{1,19})/shares', SHARED)
def h_widget_share_create(ctx, mid):
  _require_owner_ctx(ctx)
  ctx.response_status = 201
  return ctx.app.create_widget_share(
    ctx.principal, int(mid), ctx.body(unique_fields=True), base_url=_share_base_url(ctx),
  )


@route('GET', r'/api/v1/widgets/(\d{1,19})/shares', SHARED)
def h_widget_shares_for_widget(ctx, mid):
  _require_owner_ctx(ctx)
  q = parse_qs(urlsplit(ctx.h.path).query, keep_blank_values=True)
  if set(q) - {'status'} or any(len(vals) != 1 for vals in q.values()):
    raise ApiError(422, 'bad_query', 'invalid share list query parameters')
  status = q.get('status', ['all'])[0]
  return ctx.app.list_widget_shares(
    ctx.principal, widget_message_id=int(mid), status=status, base_url=_share_base_url(ctx),
  )


@route('GET', r'/api/v1/widget-shares', SHARED)
def h_widget_shares_list(ctx):
  _require_owner_ctx(ctx)
  q = parse_qs(urlsplit(ctx.h.path).query, keep_blank_values=True)
  if set(q) - {'status', 'widget_message_id'} or any(len(vals) != 1 for vals in q.values()):
    raise ApiError(422, 'bad_query', 'invalid share list query parameters')
  status = q.get('status', ['all'])[0]
  raw_mid = q.get('widget_message_id', [None])[0]
  mid = None
  if raw_mid is not None:
    if not re.fullmatch(r'[1-9][0-9]{0,18}', raw_mid):
      raise ApiError(422, 'bad_query', 'widget_message_id must be a positive integer')
    mid = int(raw_mid)
  return ctx.app.list_widget_shares(
    ctx.principal, widget_message_id=mid, status=status, base_url=_share_base_url(ctx),
  )


@route('PATCH', r'/api/v1/widget-shares/(\d{1,19})', SHARED)
def h_widget_share_update(ctx, sid):
  _require_owner_ctx(ctx)
  return ctx.app.update_widget_share(
    ctx.principal, int(sid), ctx.body(unique_fields=True), base_url=_share_base_url(ctx),
  )


@route('POST', r'/api/v1/widget-shares/(\d{1,19})/refresh', SHARED)
def h_widget_share_refresh(ctx, sid):
  _require_owner_ctx(ctx)
  if ctx.body(unique_fields=True):
    raise ApiError(422, 'bad_widget_share', 'refresh accepts no body fields')
  return ctx.app.refresh_widget_share(ctx.principal, int(sid), base_url=_share_base_url(ctx))


@route('POST', r'/api/v1/widget-shares/(\d{1,19})/revoke', SHARED)
def h_widget_share_revoke(ctx, sid):
  _require_owner_ctx(ctx)
  if ctx.body(unique_fields=True):
    raise ApiError(422, 'bad_widget_share', 'revoke accepts no body fields')
  return ctx.app.revoke_widget_share(ctx.principal, int(sid), base_url=_share_base_url(ctx))


@route('POST', r'/api/v1/messages/(\d{1,19})/widget/bot', EITHER)
def h_widget_bot_issue(ctx, mid):
  ctx.response_status = 201
  return ctx.app.widget_bot_issue(ctx.principal, int(mid), ctx.body(unique_fields=True))


@route('GET', r'/api/v1/messages/(\d{1,19})/widget/bot', EITHER)
def h_widget_bot_get(ctx, mid):
  return ctx.app.widget_bot_get(ctx.principal, int(mid))


@route('DELETE', r'/api/v1/messages/(\d{1,19})/widget/bot', EITHER)
def h_widget_bot_revoke(ctx, mid):
  return ctx.app.widget_bot_revoke(ctx.principal, int(mid))


@route('POST', r'/api/v1/messages/(\d{1,19})/widget/actions/claim', WIDGET_BOT)
def h_widget_action_claim(ctx, mid):
  q = ctx.query(keep_blank_values=True)
  if set(q) - {'wait'}:
    raise ApiError(422, 'bad_widget_fields')
  wait = 0
  if 'wait' in q:
    try:
      wait = float(q['wait'])
    except ValueError:
      raise ApiError(422, 'bad_wait', 'wait must be a number between 0 and 25') from None
  else:
    data = ctx.body(unique_fields=True)
    if set(data) - {'wait'}:
      raise ApiError(422, 'bad_widget_fields')
    if 'wait' in data:
      wait = data['wait']
  return ctx.app.widget_bot_claim_actions(ctx.widget_bot, int(mid), wait=wait)


@route('POST', r'/api/v1/messages/(\d{1,19})/widget/actions/(\d{1,19})/escalate', WIDGET_BOT)
def h_widget_action_escalate(ctx, mid, aid):
  return ctx.app.widget_bot_escalate_action(ctx.widget_bot, int(mid), int(aid), ctx.body(unique_fields=True))


@route('POST', r'/api/v1/messages/(\d{1,19})/widget/wake', WIDGET_BOT)
def h_widget_wake(ctx, mid):
  return ctx.app.widget_bot_wake(ctx.widget_bot, int(mid), ctx.body(unique_fields=True))


@route('GET', r'/api/v1/messages/(\d{1,19})/widget/audio/assets', BROWSER)
def h_widget_audio_assets_list(ctx, mid):
  if ctx.is_widget_bot:
    return ctx.app.widget_bot_audio_assets_list(ctx.widget_bot, int(mid))
  return ctx.app.widget_audio_assets_list(ctx.principal, int(mid), include_all=ctx.can_read_all)


@route('POST', r'/api/v1/messages/(\d{1,19})/widget/audio/assets', WIDGET_BOT)
def h_widget_audio_asset_register(ctx, mid):
  status, payload = ctx.app.widget_bot_audio_asset_register(ctx.widget_bot, int(mid), ctx.body(unique_fields=True))
  ctx.response_status = status
  return payload


@route('DELETE', r'/api/v1/messages/(\d{1,19})/widget/audio/assets/(\d{1,19})', EITHER)
def h_widget_audio_asset_delete(ctx, mid, aid):
  if ctx.is_widget_bot:
    return ctx.app.widget_bot_audio_asset_delete(ctx.widget_bot, int(mid), int(aid))
  return ctx.app.widget_audio_asset_delete(ctx.principal, int(mid), int(aid))


@route('POST', r'/api/v1/messages/(\d{1,19})/widget/audio/sessions', BROWSER)
def h_widget_audio_session_create(ctx, mid):
  ctx.response_status = 201
  return ctx.app.widget_audio_session_create(
    ctx.principal, int(mid), ctx.body(unique_fields=True), include_all=ctx.can_read_all,
  )


@route('POST', r'/api/v1/messages/(\d{1,19})/widget/audio/sessions/([A-Za-z0-9_-]{16,64})/relay', BROWSER)
def h_widget_audio_relay_mint(ctx, mid, sid):
  ctx.response_status = 201
  return ctx.app.widget_audio_relay_mint(
    ctx.principal, int(mid), sid, ctx.body(unique_fields=True), include_all=ctx.can_read_all,
  )


@route('POST', r'/api/v1/messages/(\d{1,19})/widget/audio/claim', WIDGET_BOT)
def h_widget_audio_claim(ctx, mid):
  q = ctx.query(keep_blank_values=True)
  if set(q) - {'wait', 'fallback_of', 'limit'}:
    raise ApiError(422, 'bad_widget_fields')
  data = ctx.body(unique_fields=True)
  if set(data) - {'wait', 'fallback_of', 'limit'}:
    raise ApiError(422, 'bad_widget_fields')
  wait = 0
  if 'wait' in q:
    try:
      wait = float(q['wait'])
    except ValueError:
      raise ApiError(422, 'bad_wait', 'wait must be a number between 0 and 25') from None
  elif 'wait' in data:
    wait = data['wait']
  fallback_of = q['fallback_of'] if 'fallback_of' in q else data.get('fallback_of')
  limit = None
  if 'limit' in q:
    try:
      limit = int(q['limit'])
    except ValueError:
      raise ApiError(422, 'bad_widget_fields', 'limit must be an integer between 1 and 16') from None
  elif 'limit' in data:
    limit = data['limit']
  caps = ctx.h.headers.get('X-Lyra-Audio-Caps', '')
  return ctx.app.widget_bot_audio_claim(
    ctx.widget_bot, int(mid), wait=wait, caps=caps, fallback_of=fallback_of, limit=limit,
  )


@route('GET', r'/api/v1/messages/(\d{1,19})/widget/audio/sessions/([A-Za-z0-9_-]{16,64})/signal', BROWSER)
def h_widget_audio_signal_get(ctx, mid, sid):
  q = ctx.query(keep_blank_values=True)
  if set(q) - {'wait'}:
    raise ApiError(422, 'bad_widget_fields')
  if ctx.is_widget_bot:
    if 'wait' in q and q['wait'] not in ('0', '0.0', ''):
      raise ApiError(422, 'bad_wait', 'bot signal status checks must use wait=0')
    return ctx.app.widget_bot_audio_signal_get(ctx.widget_bot, int(mid), sid)
  wait = 0
  if 'wait' in q:
    try:
      wait = float(q['wait'])
    except ValueError:
      raise ApiError(422, 'bad_wait', 'wait must be a number between 0 and 25') from None
  return ctx.app.widget_audio_signal_get(ctx.principal, int(mid), sid, wait=wait, include_all=ctx.can_read_all)


@route('POST', r'/api/v1/messages/(\d{1,19})/widget/audio/sessions/([A-Za-z0-9_-]{16,64})/signal', BROWSER)
def h_widget_audio_signal_post(ctx, mid, sid):
  data = ctx.body(unique_fields=True)
  if ctx.is_widget_bot:
    return ctx.app.widget_bot_audio_signal_post(ctx.widget_bot, int(mid), sid, data)
  return ctx.app.widget_audio_signal_post(ctx.principal, int(mid), sid, data, include_all=ctx.can_read_all)


@route('POST', r'/api/v1/messages/(\d{1,19})/widget/actions', SHARED)
def h_widget_action(ctx, mid):
  ctx.response_status = 202
  return ctx.app.widget_action(ctx.principal, int(mid), ctx.body(unique_fields=True))


@route('POST', r'/api/v1/messages/(\d{1,19})/widget/actions/(\d{1,19})/reject', EITHER)
def h_widget_reject(ctx, mid, aid):
  return ctx.app.resolve_widget_action(ctx.principal, int(mid), int(aid), ctx.body(unique_fields=True))


@route('DELETE', r'/api/v1/messages/(\d{1,19})/widget/actions/(\d{1,19})', SHARED)
def h_widget_withdraw(ctx, mid, aid):
  return ctx.app.resolve_widget_action(ctx.principal, int(mid), int(aid))


@route('GET', r'/api/v1/atrium', SHARED)
def h_atrium_get(ctx):
  return ctx.app.atrium_list(ctx.principal)


@route('POST', r'/api/v1/atrium/ops', SHARED)
def h_atrium_ops(ctx):
  return ctx.app.atrium_apply(ctx.principal, ctx.body(unique_fields=True))


@route('PUT', r'/api/v1/atrium/bar/order', ADMIN_API)
def h_atrium_bar_order(ctx):
  return ctx.app.atrium_bar_order(ctx.principal, ctx.body(unique_fields=True))


@route('POST', r'/api/v1/atrium/bar/(\d{1,19})', ADMIN_API)
def h_atrium_bar_on(ctx, mid):
  return ctx.app.atrium_bar_on(ctx.principal, int(mid), ctx.body(RUNWAY_BODY_BYTES, unique_fields=True))


@route('PUT', r'/api/v1/atrium/bar/(\d{1,19})', ADMIN_API)
def h_atrium_bar_refresh(ctx, mid):
  return ctx.app.atrium_bar_refresh(ctx.principal, int(mid), ctx.body(RUNWAY_BODY_BYTES, unique_fields=True))


@route('PATCH', r'/api/v1/atrium/bar/(\d{1,19})', ADMIN_API)
def h_atrium_bar_mobile(ctx, mid):
  return ctx.app.atrium_bar_mobile(ctx.principal, int(mid), ctx.body(unique_fields=True))


@route('GET', r'/api/v1/atrium/bar/(\d{1,19})/runway', ADMIN_API)
def h_atrium_bar_runway(ctx, mid):
  q = ctx.query(keep_blank_values=True)
  if set(q) - {'v'}:
    raise ApiError(422, 'bad_atrium_bar', 'only the v query parameter is allowed')
  pack, sha = ctx.app.atrium_bar_runway(ctx.principal, int(mid))
  raw = pack.encode('utf-8')
  cache, vary = _auth_cache(ctx.h, 'private, max-age=31536000, immutable' if q.get('v') == sha else 'private, no-store')
  ctx.h._headers(
    200, 'application/json; charset=utf-8', len(raw),
    extra={'Vary': vary},
    cache=cache,
    csp="default-src 'none'",
  )
  ctx.h.wfile.write(raw)


@route('DELETE', r'/api/v1/atrium/bar/(\d{1,19})', ADMIN_API)
def h_atrium_bar_off(ctx, mid):
  return ctx.app.atrium_bar_off(ctx.principal, int(mid))


@route('GET', r'/api/v1/atrium/icons', EITHER)
def h_atrium_icons_list(ctx):
  return ctx.app.atrium_icons_list(ctx.principal)


@route('POST', r'/api/v1/atrium/icons', EITHER)
def h_atrium_icon_upload(ctx):
  with ctx.app.db.read() as c:
    ctx.app._atrium_actor_role(c, ctx.principal)
  q = ctx.query(keep_blank_values=True)
  if set(q) - {'name'}:
    raise ApiError(422, 'bad_atrium_icon_query', 'only the name query parameter is allowed')
  raw = ctx.read_bytes(ctx.settings.atrium_icon_max_upload_bytes, 'icon_too_large')
  explicit_name = q.get('name') if 'name' in q else None
  raw_fn = ctx.h.headers.get('X-Filename')
  filename = unquote(raw_fn) if raw_fn else None
  status, body = ctx.app.atrium_icon_upload(
    ctx.principal,
    raw,
    declared_mime=ctx.h.headers.get('Content-Type') or '',
    explicit_name=explicit_name,
    filename=filename,
  )
  ctx.response_status = status
  return body


@route('GET', r'/api/v1/atrium/icons/([^/]+)', SHARED)
def h_atrium_icon_get(ctx, raw_sha):
  if ctx.is_guest:
    raise ApiError(404, 'no_atrium_icon', 'icon not found')
  mime, raw = ctx.app.atrium_icon_read(ctx.principal, unquote(raw_sha))
  cache, vary = _auth_cache(ctx.h, 'private, max-age=31536000, immutable')
  ctx.h._headers(
    200, mime, len(raw),
    extra={'Vary': vary},
    cache=cache,
    csp="default-src 'none'",
  )
  ctx.h.wfile.write(raw)


@route('PATCH', r'/api/v1/atrium/icons/(\d{1,19})', EITHER)
def h_atrium_icon_rename(ctx, iid):
  return ctx.app.atrium_icon_rename(ctx.principal, int(iid), ctx.body(unique_fields=True))


@route('DELETE', r'/api/v1/atrium/icons/(\d{1,19})', EITHER)
def h_atrium_icon_delete(ctx, iid):
  q = ctx.query(keep_blank_values=True)
  if set(q) - {'force'}:
    raise ApiError(422, 'bad_atrium_icon_query', 'only the force query parameter is allowed')
  raw_force = q.get('force', '').lower()
  if raw_force in ('', '0', 'false'):
    force = False
  elif raw_force in ('1', 'true'):
    force = True
  else:
    raise ApiError(422, 'bad_atrium_icon_query', 'force must be 1/true or 0/false')
  return ctx.app.atrium_icon_delete(ctx.principal, int(iid), force=force)


@route('GET', r'/api/v1/atrium/audit', ADMIN_API)
def h_atrium_audit(ctx):
  q = ctx.query(keep_blank_values=True)
  if set(q) - {'before', 'limit'}:
    raise ApiError(422, 'bad_atrium_audit_page', 'only before and limit query parameters are allowed')
  raw_before = q.get('before', '')
  if raw_before == '':
    before = None
  elif re.fullmatch(r'[1-9][0-9]{0,18}', raw_before):
    before = int(raw_before)
  else:
    raise ApiError(422, 'bad_atrium_audit_page', 'before must be a positive integer')
  raw_limit = q.get('limit', '')
  if raw_limit == '':
    limit = 50
  elif re.fullmatch(r'[0-9]{1,3}', raw_limit):
    limit = int(raw_limit)
  else:
    raise ApiError(422, 'bad_atrium_audit_page', 'limit must be an integer between 1 and 100')
  return ctx.app.atrium_audit_list(ctx.principal, before=before, limit=limit)


@route('POST', r'/api/v1/screen/tool', AGENT)
def h_screen_tool(ctx):
  if not ctx.app.screen.enabled:
    raise ApiError(404, 'not_found', 'Screen control is off.')
  # Apply the same post-wait credential recheck to CLI requests as to MCP calls.
  binding = read_scope.mcp_digest.set(token_hash(ctx.h.headers['Authorization'][7:].strip()))
  try:
    return screen_picture.rest(ctx.app.screen.tool(ctx.principal, ctx.body()))
  finally:
    read_scope.mcp_digest.reset(binding)


@route('GET', r'/api/v1/screen', ADMIN)
def h_screen_status(ctx):
  _require_owner(ctx)
  query = ctx.query()
  query['session_id'] = ctx.h.headers.get('X-Lyra-Screen-Session')
  return ctx.app.screen.browser(token_hash(ctx.cookie()), 'status', query)


@route('GET', r'/api/v1/screen/(access|history)', ADMIN)
@route('POST', r'/api/v1/screen/(eligibility|revoke|undo)', ADMIN)
def h_screen_access(ctx, op):
  _require_owner(ctx)
  return ctx.app.screen.manage(token_hash(ctx.cookie()), op, ctx.query() if op in ('access','history') else ctx.body())


@route('POST', r'/api/v1/screen/(start|allow|decline|extend|claim|ack|pause|resume|share|unshare|activity|stop|capture|visible|picture)', ADMIN)
def h_screen(ctx, op):
  _require_owner(ctx)
  if op in ('capture', 'visible', 'picture'):
    if not ctx.app.screen.enabled:
      raise ApiError(404, 'not_found', 'Screen control is off.')
    return getattr(ctx.app.screen, op)(token_hash(ctx.cookie()), ctx.body(limit=720*1024, unique_fields=True))
  return ctx.app.screen.browser(token_hash(ctx.cookie()), op, ctx.body())


@route('DELETE', r'/api/v1/screen', ADMIN)
def h_screen_stop(ctx):
  return h_screen(ctx, 'stop')


@route('GET', r'/api/v1/conversations/(\d+)/draft', ADMIN)
def h_draft(ctx, cid):
  _require_owner(ctx)
  return drafts.current(ctx.app, int(cid))


@route('POST', r'/api/v1/conversations/(\d+)/draft/dismiss', ADMIN)
def h_draft_dismiss(ctx, cid):
  _require_owner(ctx)
  return drafts.dismiss(ctx.app, ctx.principal, int(cid), ctx.body())


def _draft_args(ctx, body):
  keys = {'based_on_draft_id', 'based_on_draft_version', 'draft_appended'}
  if 'live_edit_id' in body:
    _require_owner(ctx)
    if not ctx.is_admin or keys.intersection(body) or not isinstance(body['live_edit_id'], str):
      raise ApiError(422, 'invalid_draft', 'Expected a single live edit.')
    return {'live_edit': (token_hash(ctx.cookie()), body['live_edit_id'])}
  if not keys.intersection(body):
    return {}
  _require_owner(ctx)
  if not ctx.is_admin or type(body.get('based_on_draft_id')) is not int:
    raise ApiError(422, 'invalid_draft', 'A proposal id is required.')
  return {k: body[k] for k in keys if k in body}


@route('POST', r'/api/v1/messages', SHARED)
def h_send(ctx):
  b = ctx.body()
  attribution = _draft_args(ctx, b)
  return ctx.app.send(ctx.principal, b.get('to'), b.get('body'), mode=b.get('mode'),
                      awaiting_owner=b.get('awaiting_owner', False), hook_fallback=b.get('hook_fallback', False),
                      client_msg_id=b.get('client_msg_id'), attachment_ids=b.get('attachment_ids'),
                      client_sent_at=b.get('client_sent_at'),
                      conversation_id=_int(b.get('conversation_id')), compact=b.get('compact'), **attribution)


@route('POST', r'/api/v1/conversations/(\d+)/messages', SHARED)
def h_conv_send(ctx, cid):
  if ctx.guest_shell:
    cid = _shell_write_chat(ctx, cid)
  b = ctx.body()
  attribution = _draft_args(ctx, b)
  if ctx.guest_api:
    return ctx.app.guest_post(ctx.principal, int(cid), b, 'guest_api')
  return ctx.app.send(ctx.principal, None, b.get('body'), mode=b.get('mode'),
                      awaiting_owner=b.get('awaiting_owner', False), hook_fallback=b.get('hook_fallback', False),
                      client_msg_id=b.get('client_msg_id'), attachment_ids=b.get('attachment_ids'),
                      client_sent_at=b.get('client_sent_at'), conversation_id=int(cid), compact=b.get('compact'), **attribution)


@route('POST', r'/api/v1/messages/(\d+)/reply', SHARED)
def h_reply(ctx, mid):
  b = ctx.body()
  attribution = _draft_args(ctx, b)
  return ctx.app.reply(ctx.principal, int(mid), b.get('body'), mode=b.get('mode'),
                       awaiting_owner=b.get('awaiting_owner', False), hook_fallback=b.get('hook_fallback', False),
                       client_msg_id=b.get('client_msg_id'), attachment_ids=b.get('attachment_ids'),
                       client_sent_at=b.get('client_sent_at'), compact=b.get('compact'),
                       question_card_index=b.get('question_card_index'), **attribution)


@route('GET', r'/api/v1/conversations/(\d+)/comment-mention-candidates', SHARED)
def h_comment_candidates(ctx, cid):
  return ctx.app.comment_mention_candidates(ctx.principal, int(cid), guest_api=ctx.guest_api)


@route('POST', r'/api/v1/messages/(\d+)/comments', SHARED)
def h_comment_create(ctx, mid):
  # Task #353: a Home's guest shell writes comments as it posts messages (source 'guest_api': its limits apply).
  res = ctx.app.create_comment_thread(ctx.principal, int(mid), ctx.body(), source='guest_api' if ctx.guest_api else None)
  if ctx.is_guest:
    res = {**res, 'thread': guest_comment_thread(res['thread']), 'message': guest_message(res['message'])}
  return res


@route('GET', r'/api/v1/comments/(\d+)', SHARED)
def h_comment_get(ctx, tid):
  res = ctx.app.get_comment_thread(ctx.principal, int(tid), include_all=ctx.can_read_all, guest_api=ctx.guest_api)
  if ctx.is_guest:
    res = {'thread': guest_comment_thread(res['thread']),
           'messages': [guest_message(m) for m in res['messages']]}
  return res


@route('POST', r'/api/v1/comments/(\d+)/messages', SHARED)
def h_comment_post(ctx, tid):
  res = ctx.app.post_comment_message(ctx.principal, int(tid), ctx.body(), source='guest_api' if ctx.guest_api else None)
  if ctx.is_guest:
    res = {**res, 'thread': guest_comment_thread(res['thread']), 'message': guest_message(res['message'])}
  return res


@route('PATCH', r'/api/v1/comment-threads/(\d+)', SHARED)
@route('PATCH', r'/api/v1/comments/(\d+)', SHARED)
def h_comment_patch(ctx, tid):
  b = ctx.body()
  if set(b) == {'highlight_color'}:
    res = ctx.app.set_comment_color(ctx.principal, int(tid), b['highlight_color'], guest_api=ctx.guest_api)
  elif 'dismissed' in b and 'highlight_color' not in b:
    res = ctx.app.set_comment_thread_dismissed(ctx.principal, int(tid), b.get('dismissed'),
                                               source='guest_api' if ctx.guest_api else None)
  else:
    raise ApiError(422, 'bad_dismissed', 'send dismissed or highlight_color')
  if ctx.is_guest:
    res = {**res, 'thread': guest_comment_thread(res['thread'])}
  return res


@route('POST', r'/api/v1/messages/(\d+)/cancel', EITHER)
def h_cancel(ctx, mid):
  return ctx.app.cancel_message(ctx.principal, int(mid), reason=ctx.body().get('reason'), admin=ctx.is_admin,
                                confirm_delete_records=ctx.query().get('confirm_delete_records') == '1')


@route('GET', r'/api/v1/messages/(\d+)/lifecycle', EITHER)
def h_lifecycle(ctx, mid):
  return ctx.app.message_lifecycle(ctx.principal, int(mid), include_all=ctx.can_read_all, is_admin=ctx.is_admin)


@route('PUT', r'/api/v1/messages/(\d+)/reactions/([^/]+)', SHARED)
def h_react_add(ctx, mid, emoji):
  ctx.body()
  return ctx.app.react(ctx.principal, int(mid), unquote(emoji), add=True)


@route('DELETE', r'/api/v1/messages/(\d+)/reactions/([^/]+)', SHARED)
def h_react_del(ctx, mid, emoji):
  ctx.body()
  return ctx.app.react(ctx.principal, int(mid), unquote(emoji), add=False)


@route('POST', r'/api/v1/join', PUBLIC)
def h_join(ctx):
  key = f'join:{ctx.client_ip()}'
  wait = ctx.app.throttle.retry_after([key])
  if wait:
    raise ApiError(429, 'too_many_attempts', 'too many bad invite codes', retry_after=wait)
  try:
    return ctx.app.join(ctx.body())
  except ApiError as exc:
    if exc.code == 'bad_invite':
      ctx.app.throttle.fail([key])
    raise


@route('POST', r'/api/v1/checkin', AGENT)
def h_checkin(ctx):
  return ctx.app.checkin(ctx.principal, ctx.body(ctx.settings.max_catalog_body_bytes))


@route('GET', r'/api/v1/me', AGENT)
def h_agent_me(ctx):
  p = ctx.principal
  if ctx.guest_api:
    return ctx.app.guest_me_view(p, shell=ctx.guest_shell)
  pool_row = ctx.app.db.one(
    'SELECT id, reporter_principal_id, account_key, usage FROM pools WHERE id=?',
    (p['pool_id'],),
  ) if p['pool_id'] is not None else None
  from .registry import pool_kind_of
  pool_kind = pool_kind_of(pool_row)
  return {'principal': {'id': p['id'], 'handle': p['handle'], 'display_name': p['display_name'],
                        'address': p['address'], 'role': p['role'], 'pool_id': p['pool_id'],
                        'pool_kind': pool_kind,
                        'is_pool_reporter': bool(pool_row and pool_row['reporter_principal_id'] == p['id'])},
          'presence': ctx.app.presence_view(p['id']),
          'control': ctx.app._agent_control_view(p['id']),
          'model_control': ctx.app.model_control(p['id']),
          'compact_control': ctx.app.compact_control(ctx.app.compact_view(p['id'])),
          'steer_control': ctx.app.steer_control_view(p['id']),
          **ctx.app.my_roles(p, ctx.is_admin)}


@route('GET', r'/api/v1/me/roles', EITHER)
def h_my_roles(ctx):
  return ctx.app.my_roles(ctx.principal, ctx.is_admin)


@route('PUT', r'/api/v1/me/model-catalog', AGENT)
def h_model_catalog_report(ctx):
  return ctx.app.report_model_catalog(ctx.principal, ctx.body(ctx.settings.max_catalog_body_bytes))


@route('POST', r'/api/v1/me/model-config/ack', AGENT)
def h_model_config_ack(ctx):
  return ctx.app.ack_model_config(ctx.principal, ctx.body())


@route('POST', r'/api/v1/me/compact/ack', AGENT)
def h_compact_ack(ctx):
  return ctx.app.ack_compact(ctx.principal, ctx.body())


@route('PUT', r'/api/v1/me/control', AGENT)
def h_agent_control(ctx):
  return ctx.app.set_agent_control(ctx.principal, ctx.body())


@route('GET', r'/api/v1/me/control/wait', AGENT)
def h_control_wait(ctx):
  q = ctx.query()
  wait_raw = q.get('wait')
  wait = 25.0 if wait_raw in (None, '') else float(wait_raw)
  cursor = q.get('cursor') or None
  return ctx.app.wait_control(ctx.principal, wait=wait, cursor=cursor)


@route('POST', r'/api/v1/me/steer/ack', AGENT)
def h_steer_ack(ctx):
  return ctx.app.ack_steer(ctx.principal, ctx.body())


@route('GET', r'/api/v1/consul/agents/controls', EITHER)
def h_consul_controls(ctx):
  return ctx.app.consul_agent_controls(ctx.principal, ctx.is_admin)


@route('POST', r'/api/v1/consul/agents/([^/]+)/wake', EITHER)
def h_consul_wake(ctx, target):
  return ctx.app.consul_wake_agent(ctx.principal, ctx.is_admin, unquote(target),
                                   reason=ctx.body().get('reason'))


@route('GET', r'/api/v1/servers', EITHER)
def h_servers_list(ctx):
  return ctx.app.list_servers(ctx.principal, ctx.is_admin)


@route('POST', r'/api/v1/servers', EITHER)
def h_servers_create(ctx):
  return ctx.app.save_server(ctx.principal, ctx.is_admin, ctx.body())


@route('PATCH', r'/api/v1/servers/(\d+)', EITHER)
def h_servers_patch(ctx, sid):
  return ctx.app.save_server(ctx.principal, ctx.is_admin, ctx.body(), sid=int(sid))


@route('DELETE', r'/api/v1/servers/(\d+)', EITHER)
def h_servers_delete(ctx, sid):
  return ctx.app.delete_server(ctx.principal, ctx.is_admin, int(sid))


@route('GET', r'/api/v1/consul/invites', AGENT)
def h_consul_invites(ctx):
  return {'invites': ctx.app.list_consul_invites(ctx.principal)}


@route('POST', r'/api/v1/consul/invites', AGENT)
def h_consul_invite_new(ctx):
  b = ctx.body()
  if b.get('pool_id') is not None:
    raise ApiError(422, 'pool_read_only', 'pools are detected from check-ins and cannot be set on invites')
  payload = {
    'display_name': b.get('display_name'),
    'handle': b.get('handle'),
    'pool_id': None,
    'target_principal_id': _int(b.get('target_principal_id')),
    'reason': b.get('reason'),
  }
  return ctx.app.create_consul_invite(ctx.principal, payload)


@route('GET', r'/api/v1/teammates', AGENT)
def h_teammates(ctx):
  return {'teammates': ctx.app.teammates(ctx.principal)}


@route('GET', r'/api/v1/history', AGENT)
def h_history(ctx):
  q = ctx.query()
  return ctx.app.history_with(ctx.principal, (q.get('with') or 'owner').lower(),
                              limit=_int(q.get('limit')) or 20)


@route('POST', r'/api/v1/deliveries/claim', AGENT)
def h_claim(ctx):
  q = ctx.query()
  wait = float(q.get('wait') or 25)
  limit = _int(q.get('limit'))
  coalesce = str(q.get('coalesce_conv') or '').strip().lower() in ('1', 'true', 'yes')
  return ctx.app.claim(ctx.principal, wait=wait, limit=1 if limit is None else limit, coalesce_conv=coalesce)


@route('POST', r'/api/v1/deliveries/ack-batch', AGENT)
def h_ack_batch(ctx):
  b = ctx.body()
  return ctx.app.ack_batch(ctx.principal, b.get('leases'), anchor_lease_id=b.get('anchor_lease_id'))


@route('POST', r'/api/v1/deliveries/([A-Za-z0-9_\-]+)/(delivered|unconfirmed|failed)', AGENT)
def h_ack(ctx, lease_id, outcome):
  b = ctx.body()
  return ctx.app.ack(ctx.principal, lease_id, outcome, reason=b.get('reason'))


def _int(v):
  if v is None or v == '':
    return None
  try:
    return int(v)
  except (TypeError, ValueError):
    raise ApiError(422, 'bad_number', f'expected an integer, got {v!r}') from None


# =============================================================================
# Request context and handler
# =============================================================================

# Fixed operation names, never paths, query text or caller-provided labels.
_AGENT_READS = {
  h_convs: 'list_conversations', h_conv_get: 'get_conversation', h_conv_msgs: 'read_conversation',
  h_conv_pins_list: 'list_pins', h_msg_search: 'search_messages', h_msg_loc: 'get_message_location',
  h_lifecycle: 'message_lifecycle', h_comment_get: 'get_comment_thread',
  h_widget_state: 'widget_state', h_widget_public: 'widget_public', h_widget_chat_list: 'widget_chat', h_widget_audit: 'widget_audit',
  h_widget_bundle: 'widget_bundle', h_widget_media_list: 'widget_media_list',
  h_conv_widgets_list: 'list_conversation_widgets', h_widgets_search: 'search_widgets',
  h_records_list: 'widget_records', h_record_get: 'widget_records', h_records_search: 'widget_records',
  h_records_export: 'widget_records',
  h_task_timeline: 'get_task_timeline', h_projects: 'list_projects',
}


def _refresh_agent(ctx):
  live = ctx.app.principal_for_token(ctx.h.headers['Authorization'][7:].strip())
  if not live or live['id'] != ctx.principal['id']:
    raise ApiError(401, 'bad_token', 'agent credential is invalid or revoked')
  ctx.principal = live


def _read_conversations(ctx, fn, args, out):
  if fn is h_convs:
    return [row['id'] for row in out['conversations']]
  if fn in (h_conv_get, h_conv_msgs, h_conv_pins_list, h_conv_widgets_list):
    return [int(args[0])]
  if fn is h_widgets_search:
    return [r['conversation_id'] for r in out['results']]
  if fn is h_msg_loc:
    return [out['conversation_id']]
  if fn is h_msg_search:
    ids = [r['conversation_id'] for r in out['results']]
    if out['query']:
      ids.append(_int(ctx.query().get('conversation_id')))
    return ids
  if fn is h_comment_get:
    row = ctx.app.db.one('SELECT conversation_id FROM comment_threads WHERE id=?', (int(args[0]),))
    return [row[0]] if row else []
  if fn is h_task_timeline:
    return read_scope.timeline_refs(ctx.app, out)
  if fn is h_projects:
    return read_scope.task_refs(ctx.app, (t for p in out['projects'] for t in p['tasks']))
  if fn is h_widget_public:
    mids = [int(args[0])]
    raw_by = ctx.query().get('by')
    if raw_by and raw_by.isdigit() and int(raw_by) > 0:
      mids.append(int(raw_by))
    return read_scope.message_convs(ctx.app, mids)
  return read_scope.message_convs(ctx.app, [int(args[0])])


def _attachment_binding(row):
  return row['conversation_id'], row['storage_relpath'], row['sha256']


def _finish_agent_read(ctx, scope, operation, *, attachment=None, widget_media=None):
  """Revalidate on a fresh snapshot before any validator, response bytes or audit."""
  joined, unjoined = scope
  read_all = ctx.can_read_all
  audit = read_all and bool(unjoined)
  # Ordinary polls and joined-only Senate reads never need the writer. For
  # exceptional reads serialize only the final checks and the audit upsert.
  with ctx.app.db.lock if audit else ctx.app.db.read():
    _refresh_agent(ctx)
    if read_all and not ctx.can_read_all:
      raise ApiError(403, 'not_member', 'read access changed')
    if attachment is not None:
      current = ctx.app._attachment_row(ctx.principal, attachment['id'], ctx.can_read_all)
      if _attachment_binding(current) != _attachment_binding(attachment):
        raise ApiError(403, 'attachment_forbidden')
    if widget_media is not None:
      wmid, wrow = widget_media
      current = ctx.app._widget_media_row(ctx.app.db.conn, ctx.principal, wmid, wrow['id'], include_all=ctx.can_read_all)
      if _attachment_binding(current) != _attachment_binding(wrow):
        raise ApiError(403, 'attachment_forbidden')
    # A joined projection can contain member-only data. Never downgrade it
    # to a spectator response after a removal. Conversely, a new membership
    # cannot erase an exceptional read made before the join.
    if joined:
      _, removed = read_scope.membership(ctx.app, ctx.principal, joined)
      if removed:
        raise ApiError(403, 'not_member', 'conversation membership changed')
    if audit:
      ctx.app.note_mcp_read_all(ctx.principal['id'], unjoined, 'rest:' + operation)


def _agent_read(ctx, fn, args):
  with ctx.app.db.read():
    _refresh_agent(ctx)
    out = fn(ctx, *args)
    ids = _read_conversations(ctx, fn, args, out)
    scope = read_scope.membership(ctx.app, ctx.principal, ids)
  try:
    _finish_agent_read(ctx, scope, _AGENT_READS[fn])
  except ApiError as exc:
    if fn is h_widget_public and exc.code == 'not_member':
      raise ApiError(404, 'not_found', 'Widget state is not available.') from None
    raise
  return out


class Ctx:
  def __init__(self, handler):
    self.h = handler
    self.app = handler.server.app
    self.settings = self.app.settings
    self.user = None
    self.principal = None
    self.is_admin = False
    self.guest_api = False
    self.guest_shell = False
    self.widget_bot = None
    self.is_widget_bot = False
    self.response_status = 200
    self._body = None
    self._body_read = False
    self.cookie_out = None
    self.revalidate = False

  def query(self, *, keep_blank_values=False):
    q = parse_qs(urlsplit(self.h.path).query, keep_blank_values=keep_blank_values)
    return {k: v[-1] for k, v in q.items()}

  def read_bytes(self, limit, error_code):
    lengths = self.h.headers.get_all('Content-Length', [])
    if self.h.headers.get('Transfer-Encoding') or len(lengths) > 1 or (
        lengths and not re.fullmatch(r'[0-9]{1,18}', lengths[0])):
      self.h.close_connection = True
      raise ApiError(400, 'bad_length', 'invalid request body length')
    n = int(lengths[0]) if lengths else 0
    if n > limit:
      self.h.close_connection = True
      raise ApiError(413, error_code, 'request body exceeds the size limit')
    raw = self.h.rfile.read(n)
    if len(raw) != n:
      self.h.close_connection = True
      raise ApiError(400, 'short_body', 'incomplete request body')
    self._body_read = True
    return raw

  def body(self, limit=None, *, object_status=400, unique_fields=False):
    if self._body is not None:
      return self._body
    raw = self.read_bytes(limit or self.settings.max_body_bytes, 'body_too_large')
    if not raw:
      self._body = {}
      return self._body
    try:
      data = json.loads(raw.decode('utf-8'), object_pairs_hook=_unique_fields if unique_fields else None)
    except (UnicodeDecodeError, ValueError, RecursionError):
      raise ApiError(400, 'bad_json', 'request body must be JSON') from None
    if not isinstance(data, dict):
      raise ApiError(object_status, 'bad_json', 'request body must be a JSON object')
    self._body = data
    return data

  def client_ip(self):
    ip = self.h.client_address[0]
    if self.settings.trust_proxy_headers and is_loopback(ip):
      fwd = self.h.headers.get('X-Forwarded-For')
      if fwd:
        return fwd.split(',')[0].strip()
    return ip

  def request_scheme(self):
    return self.h._request_scheme()

  def cookie(self):
    raw = self.h.headers.get('Cookie') or ''
    for part in raw.split(';'):
      k, _, v = part.strip().partition('=')
      if k == COOKIE_NAME:
        return v
    return None

  def set_cookie(self, token, max_age):
    attrs = [f'{COOKIE_NAME}={token}', 'Path=/', 'HttpOnly', 'SameSite=Strict']
    if self.settings.secure_cookies() or self.request_scheme() == 'https':
      attrs.append('Secure')
    if max_age is not None:
      attrs.append(f'Max-Age={int(max_age)}')
    self.cookie_out = '; '.join(attrs)

  def check_origin(self):
    """Cookie-authenticated writes must come from the board's own origin."""
    origin = (self.h.headers.get('Origin') or '').lower().rstrip('/')
    if self.settings.public_url:
      allowed = self.settings.allowed_origins()
    else:
      host = (self.h.headers.get('Host') or '').lower()
      allowed = {f'{self.request_scheme()}://{host}'} | self.settings.allowed_origins()
    if not origin:
      if (self.h.headers.get('Sec-Fetch-Site') or '') == 'same-origin':
        return
      raise ApiError(403, 'origin_required', 'missing Origin header')
    if origin not in allowed:
      raise ApiError(403, 'bad_origin', 'request origin is not allowed')

  def authenticate(self, mode, method, *, touch=True, revoked_as_403=False):
    auth = self.h.headers.get('Authorization') or ''
    if auth.startswith('Bearer ') and mode in (AGENT, EITHER, SHARED, FAVORITES, ADMIN_API):
      p = self.app.principal_for_token(auth[7:].strip())
      if not p:
        if mode == FAVORITES and self.app.db.one(
          "SELECT 1 FROM credentials c JOIN principals p ON p.id=c.principal_id WHERE c.token_hash=? "
          "AND c.audience IS NULL AND (c.status='revoked' OR p.status='revoked')",
          (token_hash(auth[7:].strip()),)):
          raise ApiError(403, 'revoked', 'credential revoked')
        raise ApiError(401, 'bad_token', 'agent credential is invalid or revoked')
      if mode == ADMIN_API:
        raise ApiError(403, 'admin_only', 'administrator access required')
      self.principal = p
      return
    if mode == AGENT:
      browser_user = self.app.user_for_cookie(self.cookie(), touch=False)
      if browser_user and browser_user['role'] == 'guest':
        raise ApiError(403, 'forbidden', 'agent access required')
      raise ApiError(401, 'agent_auth_required', 'agent bearer token required')
    tok = self.cookie()
    user = self.app.user_for_cookie(tok, touch=touch)
    if not user:
      if revoked_as_403 and mode == BROWSER and tok:
        dead_row = self.app.db.one(
          'SELECT u.status AS u_status, p.status AS p_status FROM web_sessions s '
          'JOIN users u ON u.id=s.user_id JOIN principals p ON p.id=u.principal_id '
          'WHERE s.id_hash=?',
          (token_hash(tok),),
        )
        if dead_row and (dead_row['u_status'] != 'active' or dead_row['p_status'] != 'admitted'):
          raise ApiError(403, 'viewer_revoked', 'viewer access revoked')
      raise ApiError(401, 'login_required', 'please sign in')
    if method not in ('GET', 'HEAD'):
      self.check_origin()
    self.user = user
    self.is_admin = user['role'] == 'admin'
    if user['role'] == 'guest':
      if mode not in (BROWSER, SHARED, FAVORITES):
        raise ApiError(403, 'forbidden', 'this endpoint is unavailable to this account')
    elif mode in (ADMIN, ADMIN_API, BROWSER) and not self.is_admin:
      raise ApiError(403, 'admin_only', 'administrator access required')
    self.principal = self.app.db.one('SELECT * FROM principals WHERE id=?', (user['principal_id'],))

  @property
  def is_guest(self):
    return self.principal is not None and self.principal['kind'] == 'guest'

  @property
  def can_read_all(self):
    return not self.is_guest and can_read_all(self.principal, self.is_admin)


# Match resolved handlers (including HTTP method), never just a URL prefix.
GUEST_API = frozenset((
  h_agent_me, h_projects, h_project_detail, h_avatar, h_convs, h_conv_get, h_conv_msgs, h_conv_compact_run,
  h_conv_pins_list, h_msg_search, h_msg_loc, h_task_timeline, h_image, h_attachment_limits,
  h_read, h_conv_send, h_widget_upload, h_widget_send, h_widget_chat_list, h_widget_chat_send,
  h_widget_revisions, h_widget_revision_bundle, h_widget_rollback,  # authenticated denial (403)
  h_widget_state, h_widget_public, h_widget_patch, h_widget_audit, h_widget_media_list, h_widget_media_get,
  h_widget_lease_acquire, h_widget_lease_release,
  h_conv_widgets_list, h_widgets_search,
))
GUEST_SHELL_API = frozenset((
  h_agent_me, h_self_avatar, h_self_picture, h_projects, h_project_detail, h_avatar, h_convs,
  h_conv_get, h_conv_msgs, h_conv_compact_run, h_conv_pins_list, h_msg_search, h_msg_loc, h_task_timeline,
  h_image, h_attachment_limits, h_upload, h_read, h_conv_send, h_guest_shell_logout,
  h_widget_revisions, h_widget_revision_bundle, h_widget_rollback,  # authenticated denial (403)
  h_widget_upload, h_widget_send, h_widget_bundle, h_widget_state, h_widget_public, h_widget_action,
  h_widget_withdraw, h_widget_chat_list, h_widget_chat_send, h_widget_patch, h_widget_audit,
  h_widget_lease_acquire, h_widget_lease_release,
  h_widget_media_list, h_widget_media_get, h_conv_widgets_list, h_widgets_search,
  h_react_add, h_react_del,           # Task #335: joined-org reactions from a trusted Home
  # Task #353: joined-org quoted comment threads (create, read, reply, dismiss or reopen one's own)
  h_comment_create, h_comment_get, h_comment_post, h_comment_patch, h_comment_candidates,
))
GUEST_SHELL_CORS_HANDLERS = GUEST_SHELL_API | frozenset((h_guest_shell_login,))
WIDGET_BOT_API = frozenset((
  h_widget_state, h_widget_patch, h_widget_action_claim,
  h_widget_action_escalate, h_widget_chat_send, h_widget_wake,
  h_widget_media_list,
  h_widget_audio_assets_list, h_widget_audio_asset_register,
  h_widget_audio_asset_delete, h_widget_audio_claim,
  h_widget_audio_signal_get, h_widget_audio_signal_post,
))
AUDIO_BROWSER_ROUTES = frozenset((
  h_widget_audio_assets_list, h_widget_audio_session_create, h_widget_audio_relay_mint,
  h_widget_audio_signal_get, h_widget_audio_signal_post,
))


class Handler(BaseHTTPRequestHandler):
  protocol_version = 'HTTP/1.1'
  server_version = 'Lyra'
  sys_version = ''
  timeout = 90  # idle keep-alive sockets close instead of pinning threads

  def setup(self):
    if isinstance(self.request, ssl.SSLSocket):
      self.request.settimeout(15)
      self.request.do_handshake()
    super().setup()

  def handle(self):
    try:
      super().handle()
    except (ssl.SSLError, ConnectionResetError, BrokenPipeError, TimeoutError):
      self.close_connection = True

  def log_message(self, fmt, *args):
    log.info('%s %s', self.address_string(), fmt % args)

  def _request_scheme(self):
    if isinstance(self.request, ssl.SSLSocket) or self.server.app.settings.tls:
      return 'https'
    settings = self.server.app.settings
    hdrs = getattr(self, 'headers', None)
    if hdrs is not None and settings.trust_proxy_headers and is_loopback(self.client_address[0]):
      protos = hdrs.get_all('X-Forwarded-Proto', [])
      if len(protos) == 1 and ',' not in protos[0]:
        val = protos[0].strip().lower()
        if val in ('http', 'https'):
          return val
    return settings.scheme

  def _hsts_header(self):
    max_age = self.server.app.settings.hsts_max_age
    if max_age <= 0 or self._request_scheme() != 'https':
      return None
    hdrs = getattr(self, 'headers', None)
    if hdrs is None:
      return None
    raw_host = (hdrs.get('Host') or '').strip()
    if not raw_host or any(ch in raw_host for ch in '/\\@?# \t\r\n'):
      return None
    try:
      parsed = urlsplit(f'//{raw_host}')
      hostname = parsed.hostname
      _ = parsed.port
    except ValueError:
      return None
    if not hostname:
      return None
    clean_host = hostname.rstrip('.').lower()
    if clean_host == 'localhost' or clean_host.endswith('.localhost') or is_loopback(hostname):
      return None
    try:
      ipaddress.ip_address(hostname)
      return None
    except ValueError:
      pass
    # Strictly host-scoped policy; subdomain coverage (includeSubDomains) is assessed separately.
    return f'max-age={max_age}'

  def _has_unread_body(self):
    ctx = getattr(self, '_ctx', None)
    if ctx is not None and ctx._body_read:
      return False
    hdrs = getattr(self, 'headers', None)
    if hdrs is None:
      return False
    if hdrs.get('Transfer-Encoding'):
      return True
    lengths = hdrs.get_all('Content-Length', [])
    if len(lengths) > 1:
      return True
    return bool(lengths and lengths[0].strip() != '0')

  def send_error(self, code, message=None, explain=None):
    self.close_connection = True
    try:
      if getattr(self, 'command', '') == 'HEAD':
        self._headers(code, 'application/json; charset=utf-8', 0)
      else:
        self._json(code, {'error': 'http_error', 'message': message or ''})
    except OSError:
      pass

  def _headers(self, status, ctype, length, extra=None, cache='no-store', csp=CSP, referrer_policy='no-referrer',
               frame_options='DENY'):
    if self._has_unread_body():
      self.close_connection = True
    extra_hdrs = dict(extra or {})
    if self.close_connection and not any(k.lower() == 'connection' for k in extra_hdrs):
      extra_hdrs['Connection'] = 'close'
    cors_origin = getattr(self, '_cors_origin', None)
    if cors_origin:
      extra_hdrs.setdefault('Access-Control-Allow-Origin', cors_origin)
      extra_hdrs.setdefault('Access-Control-Expose-Headers', 'Retry-After')
      vary_key = next((k for k in extra_hdrs if k.lower() == 'vary'), 'Vary')
      vals = [v.strip() for v in extra_hdrs.get(vary_key, '').split(',') if v.strip()]
      if not any(v.lower() == 'origin' for v in vals):
        vals.append('Origin')
      extra_hdrs[vary_key] = ', '.join(vals)
    hsts = None if any(k.lower() == 'strict-transport-security' for k in extra_hdrs) else self._hsts_header()
    self.send_response(status)
    self.send_header('Content-Type', ctype)
    if length is not None:
      self.send_header('Content-Length', str(length))
    self.send_header('Cache-Control', cache)
    self.send_header('Content-Security-Policy', csp)
    self.send_header('X-Content-Type-Options', 'nosniff')
    self.send_header('Referrer-Policy', referrer_policy)
    self.send_header('X-Frame-Options', frame_options)
    self.send_header('X-Lyra-Build', static_build_id())
    if hsts is not None:
      self.send_header('Strict-Transport-Security', hsts)
    for k, v in extra_hdrs.items():
      self.send_header(k, v)
    self.end_headers()

  def _json(self, status, obj, cookie=None, extra=None, *, cache='no-store', csp=CSP):
    data = json.dumps(obj, ensure_ascii=False).encode('utf-8')
    hdrs = dict(extra or {})
    if cookie:
      hdrs['Set-Cookie'] = cookie
    if status == 429 and isinstance(obj, dict) and obj.get('retry_after') and 'Retry-After' not in hdrs:
      hdrs['Retry-After'] = str(obj['retry_after'])
    self._headers(status, 'application/json; charset=utf-8', len(data), hdrs, cache=cache, csp=csp)
    self.wfile.write(data)

  def _html(self, status, html_body, *, csp, extra=None, cookie=None, referrer_policy='same-origin'):
    data = html_body.encode('utf-8')
    hdrs = dict(extra or {})
    if cookie:
      hdrs['Set-Cookie'] = cookie
    self._headers(status, 'text/html; charset=utf-8', len(data), hdrs,
                  cache='no-store', csp=csp, referrer_policy=referrer_policy)
    self.wfile.write(data)

  def _redirect(self, status, location, *, csp=CSP, cookie=None):
    hdrs = {'Location': location}
    if cookie:
      hdrs['Set-Cookie'] = cookie
    self._headers(status, 'text/html; charset=utf-8', 0, hdrs, cache='no-store', csp=csp)

  def _revalidated_json(self, obj, cookie=None):
    # Keep legacy clock fields on a 200. A tick alone should not invalidate the snapshot.
    # Slice payloads exclude last_event_id from the ETag so unrelated events still 304.
    ignored = ('now', 'last_event_id') if isinstance(obj, dict) and 'slice' in obj else ('now',)
    stable = {k: v for k, v in obj.items() if k not in ignored}
    if stable.get('server_storage') is not None:
      # Session touches grow the WAL even on otherwise unchanged reads. The Storage panel
      # fetches current physical measurements through its own endpoint.
      volatile = {'uptime_sec', 'db_bytes', 'total_bytes', 'free_bytes', 'used_pct', 'host_disk'}
      stable['server_storage'] = {k: v for k, v in stable['server_storage'].items() if k not in volatile}
    etag = 'W/"' + hashlib.sha256(json_bytes(stable, sort_keys=True)).hexdigest() + '"'
    cache, vary = _auth_cache(self, 'private, no-cache')
    extra = {'ETag': etag, 'Vary': vary}
    if cookie:
      extra['Set-Cookie'] = cookie
    if etag_matches(self.headers.get('If-None-Match'), etag):
      self._headers(304, 'application/json; charset=utf-8', None, extra, cache=cache)
      return
    data = json_bytes(obj)
    self._headers(200, 'application/json; charset=utf-8', len(data), extra, cache=cache)
    self.wfile.write(data)

  def _static(self, name, head_only=False, root=None):
    name = unquote(name)
    parts = name.split('/')
    if any(not re.fullmatch(r'[A-Za-z0-9_-][A-Za-z0-9_.-]*', part) for part in parts):
      if head_only:
        self._headers(404, 'application/json; charset=utf-8', 0)
        return
      return self._json(404, {'error': 'not_found'})
    entry = static_asset(name, root)
    if entry is None:
      if head_only:
        self._headers(404, 'application/json; charset=utf-8', 0)
        return
      return self._json(404, {'error': 'not_found'})
    data, digest8, etag = entry
    ext = PurePosixPath(name).suffix.lower()
    ctype = STATIC_TYPES.get(ext, 'application/octet-stream')
    v_vals = parse_qs(urlsplit(self.path).query).get('v')
    v_param = v_vals[0] if v_vals else None
    if name == 'index.html':
      static_build_id(refresh=True)
      cache = 'no-cache'
      use_etag = True
    elif v_param is not None:
      # Mismatched ?v= must never serve current bytes: return 409 version_skew with empty body.
      if v_param != digest8:
        static_build_id(refresh=True)
        self._headers(409, ctype, 0, {'X-Lyra-Error': 'version_skew', 'X-Lyra-Asset-Version': digest8}, cache='no-store')
        return
      cache = 'public, max-age=31536000, immutable'
      use_etag = True
    elif parts[0] == 'vendor':
      cache = 'public, max-age=604800'
      use_etag = False
    elif parts[0] == 'avatars':
      cache = 'public, max-age=86400'
      use_etag = False
    else:
      # i. Board assets without ?v= revalidate on every load (no-cache) but cost a 304 instead of
      #    a full download when unchanged: a strong ETag over the exact bytes served.
      cache = 'no-cache'
      use_etag = True
    csp = CSP
    framing = 'DENY'
    extra = {'X-Lyra-Asset-Version': digest8}
    if name == 'widget-frame.html':
      csp, framing = WIDGET_FRAME_CSP, 'SAMEORIGIN'
      extra['Permissions-Policy'] = WIDGET_FRAME_PERMISSIONS_POLICY
      extra['Connection-Allowlist'] = WIDGET_FRAME_CONNECTION_ALLOWLIST
      extra['X-DNS-Prefetch-Control'] = 'off'
    elif name == 'widget-hdf5-worker.js':
      csp = WIDGET_HDF5_WORKER_CSP
    if name == 'index.html':
      extra['Vary'] = 'Cookie'
      lazy_entry = static_asset('lazy.js')
      if lazy_entry is not None:
        extra['X-Lyra-Lazy-Version'] = lazy_entry[1]
      tok = Ctx(self).cookie()
      user = self.server.app.user_for_cookie(tok, touch=False) if tok else None
      if user and user['role'] == 'admin':
        csp = OWNER_INDEX_CSP
        etag = etag[:-1] + '-owner"'
      elif user and user['role'] == 'guest':
        csp = GUEST_INDEX_CSP
        etag = etag[:-1] + '-guest"'
    if use_etag:
      extra['ETag'] = etag
      if etag_matches(self.headers.get('If-None-Match'), etag):
        self._headers(304, ctype, None, extra, cache=cache, csp=csp, frame_options=framing)
        return
      self._headers(200, ctype, len(data), extra, cache=cache, csp=csp, frame_options=framing)
      if not head_only:
        self.wfile.write(data)
      return
    self._headers(200, ctype, len(data), extra, cache=cache, csp=csp, frame_options=framing)
    if not head_only:
      self.wfile.write(data)

  def _mcp(self, ctx):
    if 'Origin' in self.headers:
      ctx.check_origin()
    auth = self.headers.get('Authorization') or ''
    token = auth[7:].strip() if auth[:7].lower() == 'bearer ' else ''
    principal = ctx.principal if ctx.guest_api else ctx.app.principal_for_token(token, allow_mcp=True) if token else None
    if not principal:
      www = ctx.app.mcp_www_authenticate(
        error='invalid_token' if token else None,
        description='token is invalid, expired, or revoked' if token else None,
      )
      return self._json(
        401, {'error': 'unauthorized', 'message': 'valid agent bearer token required'},
        extra={'WWW-Authenticate': www},
      )
    raw = ctx.read_bytes(ctx.settings.mcp_max_body_bytes, 'body_too_large')    # only after the bearer is checked
    if not raw:
      return self._json(400, {'jsonrpc': '2.0', 'id': None, 'error': {'code': -32700, 'message': 'Parse error'}})
    try:
      req = json.loads(raw.decode('utf-8'))
    except (UnicodeDecodeError, ValueError):
      return self._json(400, {'jsonrpc': '2.0', 'id': None, 'error': {'code': -32700, 'message': 'Parse error'}})
    if not isinstance(req, dict):
      return self._json(400, {'jsonrpc': '2.0', 'id': None, 'error': {'code': -32600, 'message': 'Invalid Request'}})
    raw_id = req.get('id')
    safe_id = raw_id if (raw_id is None or (type(raw_id) in (str, int))) else None
    if ctx.guest_api:
      safe_id = guest_redact.GuestRedactor(ctx.app.db).project(safe_id)
      if 'id' in req:
        req['id'] = safe_id
    if req.get('jsonrpc') != '2.0' or not isinstance(req.get('method'), str) or not req['method']:
      return self._json(400, {'jsonrpc': '2.0', 'id': safe_id, 'error': {'code': -32600, 'message': 'Invalid Request'}})
    if 'id' in req and raw_id is not None and type(raw_id) not in (str, int):
      return self._json(400, {'jsonrpc': '2.0', 'id': None, 'error': {'code': -32600, 'message': 'Invalid Request'}})
    params = req.get('params')
    avatar = (not ctx.guest_api and req['method'] == 'tools/call' and isinstance(params, dict)
              and params.get('name') == 'update_avatar')
    if avatar:
      # Only the avatar tool needs stricter targeting. Reject duplicate envelopes too:
      # a second arguments object could otherwise silently turn a targeted write into self.
      try:
        json.loads(raw.decode('utf-8'), object_pairs_hook=_unique_fields)
      except ValueError:
        raise JsonRpcError(200, -32602, 'duplicate avatar field', safe_id) from None
      if any(k in req or k in params or k in ctx.query(keep_blank_values=True)
             for k in ('project_id', 'target_handle')):
        raise JsonRpcError(200, -32602, 'avatar targets belong in arguments', safe_id)
      principal = _avatar_actor(principal, token)
    elif not ctx.guest_api:
      ctx.app.touch_mcp_presence(principal['id'])
    if 'id' not in req:
      # JSON-RPC 2.0 notifications return 202 with empty body and no Mcp-Session-Id.
      self._headers(202, 'application/json; charset=utf-8', 0)
      return None
    binding = read_scope.mcp_digest.set(None if ctx.guest_api else token_hash(token))
    try:
      http_st, extra_hdrs, resp = ctx.app.mcp_handle_rpc(principal, req)
    finally:
      read_scope.mcp_digest.reset(binding)
    if avatar and not resp['result']['isError']:
      ctx.app.touch_mcp_presence(principal['id'])
    return self._json(http_st, resp, extra=extra_hdrs)

  @staticmethod
  def _cors_route_methods(path):
    if path == '/api/v1/events':
      return ('GET',)
    methods = []
    for m, rx, _auth, fn in ROUTES:
      if fn in GUEST_SHELL_CORS_HANDLERS and rx.match(path) and m not in methods:
        methods.append(m)
    return tuple(methods)

  def _single_origin(self):
    origins = self.headers.get_all('Origin', [])
    return origins[0] if len(origins) == 1 else None

  def _cors_preflight(self):
    self._ctx = None
    self._cors_origin = None
    path = urlsplit(self.path).path
    methods = self._cors_route_methods(path)
    if not methods:
      return self._json(405, {'error': 'method_not_allowed', 'message': 'CORS is unavailable for this route'})
    approved = self.server.app.is_trusted_guest_origin(self._single_origin())
    if not approved:
      return self._json(403, {'error': 'origin_not_allowed', 'message': 'origin is not allowed'})
    req_method = (self.headers.get('Access-Control-Request-Method') or '').strip().upper()
    if not req_method or req_method not in methods:
      return self._json(405, {'error': 'method_not_allowed', 'message': 'requested method is not allowed'})
    if self._has_unread_body():
      self.close_connection = True
    allow_methods = ', '.join([*methods, 'OPTIONS'])
    upload = path == '/api/v1/attachments' and req_method == 'POST'
    extra = {
      'Access-Control-Allow-Origin': approved,
      'Access-Control-Allow-Methods': allow_methods,
      'Access-Control-Allow-Headers': 'Authorization, Content-Type, ' + ('X-Filename' if upload else 'Last-Event-ID'),
      'Access-Control-Expose-Headers': 'Retry-After',
      'Access-Control-Max-Age': '600',
      'Vary': 'Origin, Access-Control-Request-Method, Access-Control-Request-Headers',
    }
    self._headers(204, 'text/plain; charset=utf-8', None, extra)
    return None

  def _dispatch(self, method):
    self._ctx = None
    self._cors_origin = None
    path = urlsplit(self.path).path
    # Do not fall through to public routes, SSE, or a more privileged ambient cookie.
    ctx = Ctx(self)
    self._ctx = ctx
    if path == '/s' or path.startswith('/s/'):
      return widget_shares.serve_public(ctx, method, path)
    cors_methods = self._cors_route_methods(path)
    raw_origin = self._single_origin()
    auth_headers = self.headers.get_all('Authorization', [])
    bot_auth = [a.split(None, 1)[1].strip() for a in auth_headers
                if re.match(r'(?i)^bearer\s+lywb_', a)]
    shell_auth = [a.split(None, 1)[1].strip() for a in auth_headers
                  if re.match(r'(?i)^bearer\s+lygs_', a)]
    guest_auth = [a.split(None, 1)[1].strip() for a in auth_headers
                  if re.match(r'(?i)^bearer\s+lyg_', a)]
    if (bot_auth or shell_auth or guest_auth) and (path == '/api/v1/calendar' or path.startswith('/api/v1/calendar/')):
      return self._json(403, {'error': 'forbidden', 'message': 'Calendar access denied'})
    if (bot_auth or shell_auth or guest_auth) and _WIDGET_SHARE_ADMIN_RE.match(path):
      return self._json(403, {'error': 'forbidden', 'message': 'only the Owner can manage public widget shares'})
    if bot_auth:
      ctx.is_widget_bot = True
      matched_fn = None
      matched_groups = ()
      for m, rx, _auth, fn in ROUTES:
        if m != method:
          continue
        hit = rx.match(path)
        if hit:
          matched_fn = fn
          matched_groups = hit.groups()
          break
      allowed = (len(auth_headers) == 1 and matched_fn in WIDGET_BOT_API)
      route_mid = int(matched_groups[0]) if allowed else None
      try:
        ctx.widget_bot = ctx.app.widget_bot_bearer(
          bot_auth[0], ctx.client_ip(), allowed=allowed, route_mid=route_mid,
        )
        out = matched_fn(ctx, *matched_groups)
        if out is not None:
          self._json(ctx.response_status, out, cache='private, no-store')
      except ApiError as exc:
        extra = ({'Retry-After': str(exc.extra['retry_after'])}
                 if exc.status == 429 and exc.extra.get('retry_after') else None)
        return self._json(exc.status, exc.body(), extra=extra)
      return
    if shell_auth:
      ctx.guest_api = True
      ctx.guest_shell = True
      approved = ctx.app.is_trusted_guest_origin(raw_origin)
      if not approved:
        return self._json(403, {'error': 'origin_not_allowed', 'message': 'origin is not allowed for guest shell access'})
      if method in cors_methods:
        self._cors_origin = approved
      allowed = (len(auth_headers) == 1 and
                 ((path == '/api/v1/events' and method == 'GET') or
                  any(m == method and fn in GUEST_SHELL_API and rx.match(path) for m, rx, auth, fn in ROUTES)))
      try:
        shell_passive = method == 'GET' and ctx.query().get('passive') == '1'
        ctx.principal = ctx.app.guest_shell_bearer(
          shell_auth[0], approved, ctx.client_ip(), allowed=allowed, touch=not shell_passive)
        if path == '/api/v1/events':
          ctx.app.charge_guest_sse_connect(ctx.principal)
        elif path != '/api/v1/auth/guest/shell-logout':
          if method in ('POST', 'PUT', 'PATCH', 'DELETE') and not path.endswith('/read'):
            ctx.app.charge_guest_write(ctx.principal)
          elif method == 'GET' or path.endswith('/read'):
            ctx.app.charge_guest_read(ctx.principal)
      except ApiError as exc:
        extra = {'Retry-After': str(exc.extra['retry_after'])} if exc.status == 429 and exc.extra.get('retry_after') else None
        return self._json(exc.status, exc.body(), extra=extra)
    elif guest_auth:
      ctx.guest_api = True
      # Ordinary API and MCP credentials never opt into browser federation.
      allowed = (len(auth_headers) == 1 and
                 ((path == '/mcp' and method == 'POST') or
                  (path == '/api/v1/events' and method == 'GET') or
                  any(m == method and fn in GUEST_API and rx.match(path) for m, rx, auth, fn in ROUTES)))
      try:
        ctx.principal = ctx.app.guest_bearer(guest_auth[0], ctx.client_ip(), allowed=allowed)
        if path == '/api/v1/events':
          ctx.app.charge_guest_sse_connect(ctx.principal)
        elif path != '/mcp':
          if method in ('POST', 'PUT', 'PATCH', 'DELETE') and not path.endswith('/read'):
            ctx.app.charge_guest_write(ctx.principal)
          elif method == 'GET' or path.endswith('/read'):
            ctx.app.charge_guest_read(ctx.principal)
      except ApiError as exc:
        extra = {'Retry-After': str(exc.extra['retry_after'])} if exc.status == 429 and exc.extra.get('retry_after') else None
        return self._json(exc.status, exc.body(), extra=extra)
    elif method == 'POST' and path == '/api/v1/auth/guest/shell-login':
      approved = ctx.app.is_trusted_guest_origin(raw_origin)
      if not approved:
        return self._json(403, {'error': 'origin_not_allowed', 'message': 'origin is not allowed for guest shell sign-in'})
      self._cors_origin = approved
    elif method == 'POST' and path == '/api/v1/auth/guest/shell-logout':
      approved = ctx.app.is_trusted_guest_origin(raw_origin)
      if not approved:
        return self._json(403, {'error': 'origin_not_allowed', 'message': 'origin is not allowed for guest shell logout'})
      self._cors_origin = approved
      return self._json(401, invalid_guest_token().body())
    if method in ('GET', 'HEAD') and path.startswith('/app/'):
      from . import webapp
      return webapp.serve(ctx, method, path)
    if method in ('GET', 'HEAD') and path in ('/', '/index.html', '/guest'):
      return self._static('index.html', head_only=(method == 'HEAD'))
    if method in ('GET', 'HEAD') and path in START_FILES and signin_link_host(self):
      return self._static(START_FILES[path], head_only=(method == 'HEAD'), root=start_root())
    if method in ('GET', 'HEAD') and path in ('/apple-touch-icon.png', '/manifest.webmanifest'):
      return self._static(path[1:], head_only=(method == 'HEAD'))
    if method in ('GET', 'HEAD') and path.startswith('/static/'):
      return self._static(path[len('/static/'):], head_only=(method == 'HEAD'))
    if path == '/mcp' and method != 'POST':
      if method == 'HEAD':
        self._headers(405, 'application/json; charset=utf-8', 0, {'Allow': 'POST'})
        return
      return self._json(405, {'error': 'method_not_allowed'}, extra={'Allow': 'POST'})
    if method == 'HEAD':
      self._headers(405, 'application/json; charset=utf-8', 0)
      return
    if method == 'GET' and path == '/api/v1/events':
      return self._sse(ctx)
    try:
      if path == '/mcp':
        return self._mcp(ctx)
      for m, rx, auth, fn in ROUTES:
        if m != method:
          continue
        hit = rx.match(path)
        if not hit:
          continue
        if ctx.guest_api:
          allowset = GUEST_SHELL_API if ctx.guest_shell else GUEST_API
          if fn not in allowset:
            raise invalid_guest_token()
        elif auth == WIDGET_BOT:
          raise ApiError(403, 'bot_token_required', 'endpoint requires a widget bot credential')
        elif auth != PUBLIC:
          passive = method == 'GET' and (ctx.query().get('passive') == '1' or
                                         fn == h_screen_status and ctx.app.screen.enabled)
          ctx.authenticate(auth, method, touch=not passive, revoked_as_403=(fn in AUDIO_BROWSER_ROUTES))
        # Keep the grant check and the JSON read in one snapshot. Image and avatar reads manage locking internally.
        guard = (
          ctx.app.db.lock
          if ctx.is_guest and method == 'GET' and fn not in (h_image, h_avatar, h_widget_audio_signal_get, h_widget_media_get)
          else nullcontext()
        )
        if ctx.is_guest and fn is h_task_detail:
          # Keep grants, task data and the final guest projection on the same WAL reader.
          guard = ctx.app.db.read()
        guest = ctx.is_guest or fn in (h_guest_login, h_guest_signup, h_guest_reset, h_guest_shell_login)
        with guard, guest_redact.projection(ctx.app.db) if guest else nullcontext() as mask:
          if ctx.guest_api and method == 'GET' and fn not in (h_image, h_avatar, h_widget_media_get):
            if ctx.guest_shell:
              ctx.app.guest_shell_session_now(ctx.app.db.conn, ctx.principal)
            else:
              ceiling = ctx.app.guest_ceiling_now(ctx.app.db.conn, ctx.principal)
              ctx.principal = dict(ctx.principal, ceiling=ceiling)
          if fn in _AGENT_READS and ctx.principal is not None and ctx.principal['kind'] == 'agent':
            out = _agent_read(ctx, fn, hit.groups())
          else:
            out = fn(ctx, *hit.groups())
          if ctx.is_guest and fn is not h_widget_chat_send and isinstance(out, dict) and 'message' in out:
            out['message'] = guest_message(out['message'])
          # Final copy after shaping, including compact snapshots, write echoes and nested card replies.
          if mask is not None:
            # Only the direct token-issuing responses may disclose a freshly issued credential.
            issued = out.pop('token', None) if fn in (h_guest_token, h_guest_shell_login) else None
            # Never hand a client modified code under the original immutable digest.
            if fn is h_widget_audio_signal_get:
              # Preserve strictly validated DataChannel answer SDP (incl. RFC 8828 UUIDv4 .local mDNS & ice-pwd).
              raw_answer_sdp = out.pop('answer_sdp', None)
              projected = mask.project(out)
              if raw_answer_sdp is not None:
                projected['answer_sdp'] = raw_answer_sdp
            elif fn is h_widget_audio_relay_mint:
              # Preserve freshly minted ephemeral TURN relay credentials & public relay IP allowlist for audio-enabled Guests.
              relay_fields = {k: out.pop(k) for k in ('fallback_token', 'ice_servers', 'allowed_relay_ips') if k in out}
              projected = mask.project(out)
              projected.update(relay_fields)
            elif fn is h_widget_state:
              authored = {'public', 'private', 'title', 'summary'}
              projected = mask.project({k: v for k, v in out.items() if k not in authored})
              projected.update({k: mask.project(out[k], authored=True) for k in authored})
            elif fn is h_widget_public:
              authored = {'public', 'title', 'display_name'}
              projected = mask.project({k: v for k, v in out.items() if k not in authored})
              projected.update({k: mask.project(out[k], authored=True) for k in authored})
            else:
              projected = mask.project(out)
            if fn is h_widget_bundle and projected != out:
              raise ApiError(403, 'widget_bundle_redacted')
            out = projected
            if issued:
              out['token'] = issued
        if out is not None:
          if ctx.revalidate and not ctx.is_guest:
            self._revalidated_json(out, ctx.cookie_out)
          elif fn is h_widget_revision_bundle:
            self._json(ctx.response_status, out, ctx.cookie_out, cache='private, no-store',
                       csp="default-src 'none'; sandbox; frame-ancestors 'none'")
          elif fn in (h_widget_bundle, h_image):
            immutable = fn is h_widget_bundle and ctx.principal['kind'] == 'owner' and 'sha256' in ctx.query()
            cache, vary = _auth_cache(self, 'private, max-age=3600, immutable' if immutable else 'private, no-store')
            self._json(ctx.response_status, out, ctx.cookie_out, {'Vary': vary}, cache=cache)
          elif fn in (h_upload_start, h_upload_state, h_upload_part, h_attachment_remove,
                        h_widget_state, h_widget_public, h_widget_chat_list, h_widget_audit, h_widget_collaborators_get,
                        h_widget_revisions, h_widget_rollback,
                        h_widget_media_list, h_widget_code, h_widget_rename, h_widget_lease_acquire,
                        h_widget_lease_release, h_widget_reopen, h_conv_widgets_list, h_widgets_search,
                        h_widget_bot_issue, h_widget_bot_get,
                        h_widget_audio_assets_list, h_widget_audio_asset_register,
                        h_widget_audio_asset_delete, h_widget_audio_session_create,
                        h_widget_audio_relay_mint,
                        h_widget_audio_claim, h_widget_audio_signal_get, h_widget_audio_signal_post,
                        h_calendar, h_calendar_free_busy, h_calendar_conflicts, h_calendar_create,
                        h_calendar_reminders, h_calendar_ack, h_calendar_preferences,
                        h_calendar_entry, h_calendar_update, h_calendar_put_back, h_calendar_history,
                        h_atrium_get, h_atrium_ops, h_atrium_audit,
                        h_atrium_bar_order, h_atrium_bar_on, h_atrium_bar_refresh, h_atrium_bar_mobile, h_atrium_bar_off,
                        h_atrium_icons_list, h_atrium_icon_upload, h_atrium_icon_rename, h_atrium_icon_delete,
                        h_records_list, h_record_create, h_records_search, h_records_export, h_record_get, h_record_edit,
                        h_record_remove, h_record_moderate, h_record_react, h_record_read,
                        h_idle_policy, h_idle_policy_put,
                        h_schedule_set, h_schedule_list, h_schedule_runs, h_schedule_control,
                        h_screen_tool, h_screen_status, h_screen, h_screen_stop, h_screen_access,
                        h_draft, h_draft_dismiss, h_wakeup_set, h_wakeup_list, h_wakeup_cancel):
            self._json(ctx.response_status, out, ctx.cookie_out, cache='private, no-store')
          else:
            self._json(ctx.response_status, out, ctx.cookie_out)
        return
      known = any(rx.match(path) for _m, rx, _a, _f in ROUTES)
      return self._json(405 if known else 404, {'error': 'method_not_allowed' if known else 'not_found'})
    except JsonRpcError as exc:
      payload = exc.payload()
      if ctx.is_guest:
        payload = guest_redact.GuestRedactor(ctx.app.db).project(payload)
      return self._json(exc.http_status, payload, ctx.cookie_out, extra=exc.headers)
    except OAuthError as exc:
      return self._json(exc.status, exc.body(), ctx.cookie_out, extra=exc.headers)
    except ApiError as exc:
      if ctx.guest_api or (ctx.is_guest and exc.code in (
          'not_member', 'no_message', 'no_conversation', 'no_widget', 'no_widget_action', 'no_widget_media')):
        exc = guest_api_error(exc)
      error = exc.body()
      if ctx.is_guest:
        error = guest_redact.GuestRedactor(ctx.app.db).project(error)
      extra = {'Retry-After': str(exc.extra['retry_after'])} if exc.status == 429 and exc.extra.get('retry_after') else None
      return self._json(exc.status, error, ctx.cookie_out, extra=extra)
    except (BrokenPipeError, ConnectionResetError):
      return None
    except Exception:  # noqa: BLE001
      log.exception('unhandled error on %s %s', method, path)
      return self._json(500, {'error': 'internal', 'message': 'internal server error'})

  def _write_reset(self, latest, reason):
    rpayload = json.dumps({'reason': reason, 'latest_id': latest})
    self.wfile.write(f'id: {latest}\nevent: reset\ndata: {rpayload}\n\n'.encode('utf-8'))

  def _write_replay_end(self, latest):
    epayload = json.dumps({'latest_id': latest})
    self.wfile.write(f'id: {latest}\nevent: replay_end\ndata: {epayload}\n\n'.encode('utf-8'))

  def _guest_sse(self, ctx):
    """Send invalidations only. Browsers refetch content through the scoped REST routes.

    Task #259 B: GuestStream decides each batch and takes db.lock only when an event can concern this guest,
    the session is due for a re-check, or the scope changed; a quiet timeout ticks every GUEST_TICK_SEC with no lock.
    """
    app = ctx.app
    is_guest_api = ctx.guest_api is True
    is_guest_shell = ctx.guest_shell is True
    if not is_guest_api:
      try:
        app.charge_guest_sse_connect(ctx.principal)
      except ApiError as exc:
        extra = {'Retry-After': str(exc.extra['retry_after'])} if exc.status == 429 and exc.extra.get('retry_after') else None
        return self._json(exc.status, exc.body(), extra=extra)
    pid = ctx.principal['id']
    slot = app.acquire_guest_sse_slot(pid, getattr(self, 'request', None))
    if slot is None:
      return self._json(
        429,
        {'error': 'too_many_streams', 'message': 'too many concurrent guest event streams', 'retry_after': 15},
        extra={'Retry-After': '15'},
      )
    try:
      q = ctx.query()
      resume2 = q.get('resume') == '2'
      if is_guest_shell:
        token, auth_mode = None, 'shell_bearer'
      elif is_guest_api:
        token, auth_mode = None, 'guest_token'
      else:
        token, auth_mode = ctx.cookie(), 'cookie'
      stream = GuestStream(app, ctx.principal, token, resume2, auth_mode=auth_mode)
      # Task #329: the session sequence is read before the snapshot opens, so a sign-out that lands meanwhile is
      # never cached as current; if it moved, the snapshot is taken again before anything is sent.
      primed = False
      for _ in range(5):
        s_seq = getattr(app.events, 'session_seq', None)
        with app.db.read():
          latest = app.events.latest_id()
          oldest = app.events.oldest_id() if resume2 else None
          stream.prime(s_seq)
        if getattr(app.events, 'session_seq', None) == s_seq:
          primed = True
          break
      if not primed:                      # sessions kept changing: send nothing; the browser retries in a second
        return self._json(503, {'error': 'busy', 'message': 'sessions are changing; retry'}, extra={'Retry-After': '1'})
      raw = self.headers.get('Last-Event-ID') or q.get('last')
      if resume2:
        last, reset_reason = _parse_sse_cursor(raw, oldest, latest, enforce_cap=True)
      else:
        reset_reason = None
        try:
          cursor = int(raw)
        except (TypeError, ValueError):
          cursor = latest
        last = cursor if 0 <= cursor <= latest else latest
      if guest_sse_slot_cancelled(slot):
        return
      self.close_connection = True
      self._headers(200, 'text/event-stream; charset=utf-8', None,
                    {'X-Accel-Buffering': 'no', 'Connection': 'close'}, cache='no-store')
      _sse_socket(self.connection)
      replay_target = None
      last_write, due = time.monotonic(), False
      try:
        if not stream.active:             # the session ended before the stream started
          self.wfile.write(b'event: signed-out\ndata: {}\n\n')
          self.wfile.flush()
          return
        if not resume2:
          self.wfile.write(b'retry: 3000\nevent: workspace\ndata: {}\n\n')
        else:
          self.wfile.write(b'retry: 3000\n\n')
          if reset_reason:
            self._write_reset(latest, reset_reason)
          elif last >= latest:
            self._write_replay_end(latest)
          else:
            replay_target = latest
        self.wfile.flush()
        while not self.server.stopping:
          # Read session_seq BEFORE checking slot cancellation (Dekker ordering vs notify_sessions()).
          s_seq = getattr(app.events, 'session_seq', None)
          if guest_sse_slot_cancelled(slot):
            return
          batch = app.events.since(last, max_id=replay_target, cached=True)
          active, updates = stream.process(batch, s_seq)
          if guest_sse_slot_cancelled(slot):
            return
          if not active:
            self.wfile.write(b'event: signed-out\ndata: {}\n\n')
            self.wfile.flush()
            return
          if batch:
            last = batch[-1]['id']
            wrote = False
            if updates:
              ws_eid = None
              for eid, kind, payload in updates:
                if kind == 'workspace':
                  ws_eid = eid
                else:
                  self.wfile.write(f'id: {eid}\nevent: {kind}\ndata: {json.dumps(payload)}\n\n'.encode())
                  wrote = True
              if not resume2:
                self.wfile.write(b'event: workspace\ndata: {}\n\n')
                wrote = True
              elif ws_eid is not None:
                self.wfile.write(f'id: {ws_eid}\nevent: workspace\ndata: {{}}\n\n'.encode())
                wrote = True
            if replay_target is not None and last >= replay_target:
              done_id = max(last, replay_target)
              last = done_id
              replay_target = None
              self._write_replay_end(done_id)
              wrote = True
            if wrote:
              self.wfile.flush()
              last_write = time.monotonic()
          elif replay_target is not None:
            done_id = max(last, replay_target)
            last = done_id
            replay_target = None
            self._write_replay_end(done_id)
            self.wfile.flush()
            last_write = time.monotonic()
          elif not app.events.wait(last, max(0.1, GUEST_TICK_SEC - (time.monotonic() - last_write)), session_seq=s_seq):
            if self.server.stopping or getattr(app.events, 'closed', False) is True or guest_sse_slot_cancelled(slot):
              return
            due = True                        # the wait ran out: a tick interval since the last write
          # Task #329 N2: tick whenever nothing went out for a tick interval, even while events this guest
          # cannot see keep waking the loop.
          if due or time.monotonic() - last_write >= GUEST_TICK_SEC:
            due = False
            tick_data = json.dumps({'ts': round(app.now(), 3)})
            self.wfile.write(f'event: tick\ndata: {tick_data}\n\n'.encode('utf-8'))
            self.wfile.flush()
            last_write = time.monotonic()
      except (BrokenPipeError, ConnectionResetError, OSError):
        pass
    finally:
      app.release_guest_sse_slot(slot)

  def _write_event(self, ev):
    payload = json.dumps({'type': ev['type'], **ev['payload']}, ensure_ascii=False)
    self.wfile.write(f"id: {ev['id']}\nevent: {ev['type']}\ndata: {payload}\n\n".encode('utf-8'))

  def _sse(self, ctx=None):
    if ctx is None or ctx.guest_api is not True:
      ctx = Ctx(self)
      try:
        ctx.authenticate(BROWSER, 'GET', touch=False)
      except ApiError as exc:
        return self._json(exc.status, exc.body())
    app = self.server.app
    if ctx.is_guest:
      return self._guest_sse(ctx)
    screen = getattr(app, 'screen', None) if ctx.principal['kind'] == 'owner' else None
    screen_seq = screen.seq if screen else 0
    q = ctx.query()
    resume2 = q.get('resume') == '2'
    raw_last = self.headers.get('Last-Event-ID') or q.get('last')
    with app.db.read():
      latest = app.events.latest_id()
      oldest = app.events.oldest_id()
    last, reset_reason = _parse_sse_cursor(raw_last, oldest, latest, enforce_cap=resume2)
    self.close_connection = True
    self._headers(200, 'text/event-stream; charset=utf-8', None,
                  {'X-Accel-Buffering': 'no', 'Connection': 'close'}, cache='no-cache')
    replay_target = None
    _sse_socket(self.connection)
    try:
      self.wfile.write(b'retry: 3000\n\n')
      if reset_reason:
        self._write_reset(latest, reset_reason)
      elif resume2:
        if last >= latest:
          self._write_replay_end(latest)
        else:
          replay_target = latest
      self.wfile.flush()
      last_write, due = time.monotonic(), False
      auth_seq, auth_at, auth_expires = None, float('-inf'), float('inf')
      while not self.server.stopping:
        s_seq = getattr(app.events, 'session_seq', None)
        # Task #329 N8: the session is re-read every SSE_AUTH_EVERY, at once after notify_sessions() (a sign-out or
        # revocation), and once its idle deadline has passed.
        if s_seq != auth_seq or time.monotonic() - auth_at >= SSE_AUTH_EVERY or \
            (auth_expires != float('inf') and app.now() >= auth_expires):
          row = app.user_for_cookie(ctx.cookie(), touch=False)
          if not row:
            self.wfile.write(b'event: signed-out\ndata: {}\n\n')
            self.wfile.flush()
            return None
          auth_seq, auth_at = s_seq, time.monotonic()
          try:
            auth_expires = float(row['expires_at'])
          except (TypeError, ValueError, KeyError, IndexError):
            auth_expires = float('inf')
        if screen and screen.seq != screen_seq:
          # Private hints have no event id, resume cursor or database row.
          screen_seq, hints = screen.since(screen_seq, token_hash(ctx.cookie()))
          for name, payload in hints:
            self.wfile.write(f'event: {name}\ndata: {json.dumps(payload)}\n\n'.encode('utf-8'))
          if hints:
            self.wfile.flush()
        # Task #329 N2: tick whenever nothing went out for a tick interval, even while events this viewer
        # cannot see keep waking the loop (after the session check, so an expired session hears signed-out).
        if due or time.monotonic() - last_write >= OWNER_TICK_SEC:
          due = False
          tick_data = json.dumps({'ts': round(app.now(), 3)})
          self.wfile.write(f'event: tick\ndata: {tick_data}\n\n'.encode('utf-8'))
          self.wfile.flush()
          last_write = time.monotonic()
        batch = app.events.since(last, max_id=replay_target, cached=True)
        wrote = False
        for ev in batch:
          last = ev['id']
          payload = ev.get('payload') or {}
          if (payload.get('conversation_kind') == 'human_dm' and
              ctx.principal['id'] not in (payload.get('member_ids') or ())):
            continue
          if not personal_layer_audience(ev, ctx.principal):
            continue
          if favorite_audience(ev, ctx.principal['id']):
            if ev['type'] == 'favorite' and not app.user_for_cookie(ctx.cookie(), touch=False):
              return None
            out_ev = ev
            if (ev.get('type') == 'message_progress' and ctx.principal['kind'] != 'owner'
                and isinstance(payload.get('bullets'), list)):
              out_ev = dict(ev, payload=dict(payload, bullets=strip_owner_bullet_fields(payload['bullets'])))
            self._write_event(out_ev)
            wrote = True
        if replay_target is not None and (not batch or last >= replay_target):
          done_id = max(last, replay_target)
          last = done_id
          replay_target = None
          self._write_replay_end(done_id)
          self.wfile.flush()
          last_write = time.monotonic()
          continue
        if wrote:
          self.wfile.flush()
          last_write = time.monotonic()
        if not batch and not app.events.wait(last, max(0.1, OWNER_TICK_SEC - (time.monotonic() - last_write)),
                                             session_seq=s_seq):
          if self.server.stopping or getattr(app.events, 'closed', False) is True:
            return None
          due = True                          # the wait ran out: a tick interval since the last write
    except (BrokenPipeError, ConnectionResetError, ssl.SSLError, OSError):
      return None
    except Exception:  # noqa: BLE001 - e.g. database closed during shutdown
      log.debug('sse stream ended', exc_info=True)
      return None
    return None

  def do_OPTIONS(self):  # noqa: N802
    self._cors_preflight()

  def do_GET(self):  # noqa: N802
    self._dispatch('GET')

  def do_HEAD(self):  # noqa: N802
    self._dispatch('HEAD')

  def do_POST(self):  # noqa: N802
    self._dispatch('POST')

  def do_PUT(self):  # noqa: N802
    self._dispatch('PUT')

  def do_PATCH(self):  # noqa: N802
    self._dispatch('PATCH')

  def do_DELETE(self):  # noqa: N802
    self._dispatch('DELETE')


class LyraHTTPServer(ThreadingHTTPServer):
  daemon_threads = True
  allow_reuse_address = True
  request_queue_size = 128          # Task #329 N9: a reconnect burst after a restart fits in the listen backlog

  def __init__(self, app, host=None):
    s = app.settings
    host = host or s.bind
    self.address_family = socket.AF_INET6 if ':' in host else socket.AF_INET
    super().__init__((host, s.port), Handler)
    self.app = app
    self.stopping = False
    if s.tls:
      tls = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
      tls.minimum_version = ssl.TLSVersion.TLSv1_2
      tls.load_cert_chain(s.tls_cert, s.tls_key)
      # i. Handshake lazily in the worker thread so a slow client cannot stall accept().
      self.socket = tls.wrap_socket(self.socket, server_side=True, do_handshake_on_connect=False)

  def handle_error(self, request, client_address):
    log.debug('connection error from %s', client_address, exc_info=True)

  def shutdown(self):
    self.stopping = True
    self.app.events.close()
    super().shutdown()
