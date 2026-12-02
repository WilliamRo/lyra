# =============================================================================
# web.py: Stdlib HTTP(S) front end: routing, auth, static files, SSE.
# =============================================================================

from contextlib import nullcontext
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import hashlib
from importlib import resources
import json
import logging
from pathlib import PurePosixPath
import re
import socket
import ssl
from urllib.parse import parse_qs, quote, unquote, urlsplit

from .accounts import COOKIE_NAME
from .config import is_loopback
from .events import ApiError
from .favorites import favorite_audience
from .security import token_hash
from .guests import guest_person
from .registry import AVATAR_HASHED_RE, ROLE_TIERS, can_read_all


log = logging.getLogger('lyra.web')

CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; style-src-elem 'self'; "
       "style-src-attr 'unsafe-inline'; img-src 'self'; "
       "connect-src 'self'; font-src 'self'; manifest-src 'self'; frame-ancestors 'none'; "
       "base-uri 'none'; form-action 'self'")
STATIC_TYPES = {'.html': 'text/html; charset=utf-8', '.js': 'text/javascript; charset=utf-8',
                '.css': 'text/css; charset=utf-8', '.svg': 'image/svg+xml',
                '.json': 'application/json', '.woff2': 'font/woff2', '.woff': 'font/woff',
                '.ttf': 'font/ttf', '.png': 'image/png'}
ADMIN, AGENT, EITHER, PUBLIC = 'admin', 'agent', 'either', 'public'
SHARED = 'shared'      # guest, agent or existing board principal, with resource-level checks
FAVORITES = 'favorites'  # shared audience with explicit revoked-account reporting
BROWSER = 'browser'    # session identity only; Owner and guest cookie sessions
# Owner management API distinguishes a valid but insufficient agent token (403) from no login (401).
ADMIN_API = 'admin_api'


def guest_message(message):
  # Delivery diagnostics and progress can contain operational details.
  fields = ('id', 'conversation_id', 'body', 'created_at', 'reply_to', 'attachments', 'mentions', 'reactions')
  return {**{k: message[k] for k in fields}, 'sender': guest_person(message['sender'])}


def static_root():
  """The packaged board assets. /static/avatars/ there is the operator fallback for avatar files
  (the repository ships none); uploads live in <data_dir>/avatars/ instead."""
  return resources.files('lyra_server').joinpath('static')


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
  return any((t[2:] if t.startswith('W/') else t) == etag for t in tags)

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


@route('POST', r'/api/v1/auth/login', PUBLIC)
def h_login(ctx):
  ctx.check_origin()
  b = ctx.body()
  token, max_age, user = ctx.app.login(b.get('username'), b.get('password'),
                                       bool(b.get('remember')), ctx.client_ip())
  ctx.set_cookie(token, max_age)
  return {'user': user, 'remember': bool(b.get('remember'))}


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


@route('GET', r'/api/v1/admin/guests', ADMIN_API)
def h_guest_list(ctx):
  return ctx.app.guest_accounts()


@route('POST', r'/api/v1/admin/guests/invites', ADMIN_API)
def h_guest_invite(ctx):
  return ctx.app.new_guest_invite(ctx.body())


@route('DELETE', r'/api/v1/admin/guests/invites/(\d+)', ADMIN_API)
def h_guest_cancel_invite(ctx, invite_id):
  return ctx.app.cancel_guest_invite(int(invite_id))


@route('PATCH', r'/api/v1/admin/guests/(\d+)', ADMIN_API)
def h_guest_assignments(ctx, guest_id):
  return ctx.app.change_guest_assignments(int(guest_id), ctx.body())


@route('POST', r'/api/v1/admin/guests/(\d+)/reset', ADMIN_API)
def h_guest_issue_reset(ctx, guest_id):
  return ctx.app.new_guest_reset(int(guest_id), ctx.body())


@route('DELETE', r'/api/v1/admin/guests/(\d+)', ADMIN_API)
def h_guest_disable(ctx, guest_id):
  return ctx.app.disable_guest(int(guest_id))


@route('POST', r'/api/v1/admin/guests/(\d+)/enable', ADMIN_API)
def h_guest_enable(ctx, guest_id):
  return ctx.app.enable_guest(int(guest_id))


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
  return ctx.app.upload_avatar(ctx.principal['id'], ctx.read_bytes(ctx.settings.max_avatar_bytes, 'avatar_too_large'))


@route('GET', r'/api/v1/board', BROWSER)
def h_board(ctx):
  board = ctx.app.guest_board(ctx.principal) if ctx.is_guest else ctx.app.board()
  board['favorites'] = ctx.app.favorites(ctx.principal['id'], compact=True)
  board['questions_open'] = ctx.app.open_questions(ctx.principal)
  return board


@route('GET', r'/api/v1/questions/open', BROWSER)
def h_questions_open(ctx):
  items = ctx.app.open_questions(ctx.principal)
  return {'questions': items, 'count': len(items)}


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
  return ctx.app.create_invite(b.get('display_name'), b.get('handle'), _int(b.get('pool_id')),
                               _int(b.get('target_principal_id')),
                               issued_by_principal_id=ctx.user['principal_id'],
                               reason=b.get('reason'))


@route('GET', r'/api/v1/senate', ADMIN)
def h_senate_get(ctx):
  with ctx.app.db.lock:
    return {
      **ctx.app._consuls_payload(),
      'senators': ctx.app.senators_view(),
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


@route('PATCH', r'/api/v1/admin/principals/(\d+)', ADMIN)
def h_principal_patch(ctx, pid):
  b = ctx.body()
  data = {}
  if 'pool_id' in b:
    data['pool_id'] = _int(b.get('pool_id'))
  if 'avatar' in b:
    data['avatar'] = b['avatar']
  if b.get('display_name'):
    data['display_name'] = b['display_name']
  return ctx.app.update_principal(int(pid), data)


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
  mime, raw = ctx.app.guest_avatar(ctx.principal, name) if ctx.is_guest else ctx.app.read_avatar(name)
  # i. Signed-in reads only, so private: shared caches must not hand them to other sessions.
  #    Uploads are content-hashed, so their URL never changes meaning; operator-placed names may.
  cache = ('private, max-age=31536000, immutable' if AVATAR_HASHED_RE.fullmatch(name)
           else 'private, max-age=86400')
  ctx.h._headers(200, mime, len(raw), cache='private, no-store' if ctx.is_guest else cache)
  ctx.h.wfile.write(raw)


@route('PUT', r'/api/v1/admin/principals/(\d+)/model-config', ADMIN)
def h_model_config_set(ctx, pid):
  return ctx.app.set_model_config(ctx.principal, int(pid), ctx.body())


@route('DELETE', r'/api/v1/admin/principals/(\d+)/model-config', ADMIN)
def h_model_config_cancel(ctx, pid):
  return ctx.app.cancel_model_config(int(pid))


@route('POST', r'/api/v1/admin/principals/(\d+)/model-catalog/refresh', ADMIN)
def h_model_catalog_refresh(ctx, pid):
  return ctx.app.request_model_catalog_refresh(int(pid))


@route('POST', r'/api/v1/admin/pools', ADMIN)
def h_pool_new(ctx):
  b = ctx.body()
  return ctx.app.create_pool(b.get('provider'), b.get('label'), b)


@route('PATCH', r'/api/v1/admin/pools/(\d+)', ADMIN)
def h_pool_patch(ctx, pool_id):
  b = ctx.body()
  data = {}
  data.update({k: b[k] for k in ('account_label', 'subscription', 'notes') if k in b})
  if 'reporter_principal_id' in b:
    data['reporter_principal_id'] = _int(b.get('reporter_principal_id'))
  if b.get('label'):
    data['label'] = b['label']
  return ctx.app.update_pool(int(pool_id), data)


@route('POST', r'/api/v1/admin/messages/(\d+)/retry', ADMIN)
def h_retry(ctx, mid):
  return ctx.app.retry(int(mid))


@route('POST', r'/api/v1/admin/principals/(\d+)/hold', ADMIN)
def h_hold(ctx, pid):
  return ctx.app.hold_principal(int(pid), True, reason=ctx.body().get('reason'))


@route('DELETE', r'/api/v1/admin/principals/(\d+)/hold', ADMIN)
def h_unhold(ctx, pid):
  return ctx.app.hold_principal(int(pid), False)


@route('PUT', r'/api/v1/admin/hosts/([^/]+)', ADMIN)
def h_host_alias(ctx, host):
  return ctx.app.set_host_alias(unquote(host), ctx.body().get('display_name'))


@route('GET', r'/api/v1/admin/storage', ADMIN)
def h_storage(ctx):
  return {'storage': ctx.app.storage_view()}


@route('POST', r'/api/v1/admin/cleanup', ADMIN)
def h_cleanup(ctx):
  b = ctx.body()
  return ctx.app.cleanup_storage(
    action=b.get('action') or 'all',
    keep_backups=_int(b.get('keep_backups')) or 5,
    event_days=_int(b.get('event_days')) or 7,
  )


@route('GET', r'/api/v1/projects', SHARED)
def h_projects(ctx):
  return {'projects': ctx.app.guest_projects_view(ctx.principal) if ctx.is_guest else
          ctx.app.projects_view(actor=ctx.principal, admin=ctx.is_admin)}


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


@route('GET', r'/api/v1/tasks/(\d+)/history', SHARED)
def h_task_history(ctx, tid):
  return ctx.app.guest_task_history(ctx.principal, int(tid)) if ctx.is_guest else ctx.app.task_history(int(tid))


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


@route('GET', r'/api/v1/conversations', SHARED)
def h_convs(ctx):
  if ctx.is_guest:
    return {'conversations': ctx.app.guest_conversations(ctx.principal)}
  return {'conversations': ctx.app.conversations_for(ctx.principal, include_all=ctx.can_read_all)}


@route('GET', r'/api/v1/conversations/(\d+)/messages', SHARED)
def h_conv_msgs(ctx, cid):
  q = ctx.query()
  out = ctx.app.conversation_messages(ctx.principal, int(cid), after=_int(q.get('after')) or 0,
                                        before=_int(q.get('before')),
                                        around=_int(q.get('around')),
                                        limit=_int(q.get('limit')) or 200,
                                        include_all=ctx.can_read_all)
  if ctx.is_guest:
    out['messages'] = [guest_message(m) for m in out['messages']]
  else:
    out['last_event_id'] = ctx.app.events.latest_id()
  return out


@route('GET', r'/api/v1/memory', EITHER)
def h_memory_list(ctx):
  q = ctx.query()
  return ctx.app.memory_list(ctx.principal, ctx.is_admin, q.get('scope'), _int(q.get('id')))


@route('GET', r'/api/v1/memory/snapshot', EITHER)
def h_memory_snapshot(ctx):
  return ctx.app.memory_snapshot(ctx.principal, ctx.is_admin)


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


@route('POST', r'/api/v1/attachments', SHARED)
def h_upload(ctx):
  raw = ctx.read_bytes(ctx.settings.max_attachment_bytes, 'attachment_too_large')
  name = unquote(ctx.h.headers.get('X-Filename', ''))
  cid = _int(ctx.query().get('conversation_id'))
  return {'attachment': ctx.app.upload_attachment(ctx.principal, raw, name, cid)}


@route('GET', r'/api/v1/attachments/(\d+)', SHARED)
def h_image(ctx, aid):
  row, raw = ctx.app.read_attachment(ctx.principal, int(aid), include_all=ctx.can_read_all)
  name = row['filename']
  fallback = name.encode('ascii', 'replace').decode('ascii')
  disposition = f'inline; filename="{fallback}"; filename*=UTF-8\'\'{quote(name)}'
  ctx.h._headers(200, row['mime_type'], len(raw), {'Content-Disposition': disposition, 'Vary': 'Cookie, Authorization'},
                 cache='private, no-store' if ctx.is_guest else 'private, max-age=86400')
  ctx.h.wfile.write(raw)


@route('POST', r'/api/v1/messages', SHARED)
def h_send(ctx):
  b = ctx.body()
  return ctx.app.send(ctx.principal, b.get('to'), b.get('body'), mode=b.get('mode'),
                      client_msg_id=b.get('client_msg_id'), attachment_ids=b.get('attachment_ids'),
                      client_sent_at=b.get('client_sent_at'),
                      conversation_id=_int(b.get('conversation_id')))


@route('POST', r'/api/v1/conversations/(\d+)/messages', SHARED)
def h_conv_send(ctx, cid):
  b = ctx.body()
  return ctx.app.send(ctx.principal, None, b.get('body'), mode=b.get('mode'),
                      client_msg_id=b.get('client_msg_id'), attachment_ids=b.get('attachment_ids'),
                      client_sent_at=b.get('client_sent_at'), conversation_id=int(cid))


@route('POST', r'/api/v1/messages/(\d+)/reply', SHARED)
def h_reply(ctx, mid):
  b = ctx.body()
  return ctx.app.reply(ctx.principal, int(mid), b.get('body'), mode=b.get('mode'),
                       client_msg_id=b.get('client_msg_id'), attachment_ids=b.get('attachment_ids'),
                       client_sent_at=b.get('client_sent_at'))


@route('POST', r'/api/v1/messages/(\d+)/cancel', EITHER)
def h_cancel(ctx, mid):
  return ctx.app.cancel_message(ctx.principal, int(mid), reason=ctx.body().get('reason'), admin=ctx.is_admin)


@route('GET', r'/api/v1/messages/(\d+)/lifecycle', EITHER)
def h_lifecycle(ctx, mid):
  return ctx.app.message_lifecycle(ctx.principal, int(mid), include_all=ctx.can_read_all)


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
  return {'principal': {'id': p['id'], 'handle': p['handle'], 'display_name': p['display_name'],
                        'address': p['address'], 'role': p['role']},
          'presence': ctx.app.presence_view(p['id']),
          'control': ctx.app._agent_control_view(p['id']),
          'model_control': ctx.app.model_control(p['id']),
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


@route('PUT', r'/api/v1/me/control', AGENT)
def h_agent_control(ctx):
  return ctx.app.set_agent_control(ctx.principal, ctx.body())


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
  payload = {
    'display_name': b.get('display_name'),
    'handle': b.get('handle'),
    'pool_id': _int(b.get('pool_id')),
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
  return ctx.app.ack_batch(ctx.principal, ctx.body().get('leases'))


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

class Ctx:
  def __init__(self, handler):
    self.h = handler
    self.app = handler.server.app
    self.settings = self.app.settings
    self.user = None
    self.principal = None
    self.is_admin = False
    self._body = None
    self.cookie_out = None

  def query(self):
    q = parse_qs(urlsplit(self.h.path).query)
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
      raise ApiError(400, 'short_body', 'incomplete request body')
    return raw

  def body(self, limit=None):
    if self._body is not None:
      return self._body
    raw = self.read_bytes(limit or self.settings.max_body_bytes, 'body_too_large')
    if not raw:
      self._body = {}
      return self._body
    try:
      data = json.loads(raw.decode('utf-8'))
    except (UnicodeDecodeError, ValueError):
      raise ApiError(400, 'bad_json', 'request body must be JSON') from None
    if not isinstance(data, dict):
      raise ApiError(400, 'bad_json', 'request body must be a JSON object')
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
    if self.settings.trust_proxy_headers and is_loopback(self.h.client_address[0]):
      proto = self.h.headers.get('X-Forwarded-Proto')
      if proto in ('http', 'https'):
        return proto
    return self.settings.scheme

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

  def authenticate(self, mode, method, *, touch=True):
    auth = self.h.headers.get('Authorization') or ''
    if auth.startswith('Bearer ') and mode in (AGENT, EITHER, SHARED, FAVORITES, ADMIN_API):
      p = self.app.principal_for_token(auth[7:].strip())
      if not p:
        if mode == FAVORITES and self.app.db.one(
          "SELECT 1 FROM credentials c JOIN principals p ON p.id=c.principal_id WHERE c.token_hash=? "
          "AND (c.status='revoked' OR p.status='revoked')", (token_hash(auth[7:].strip()),)):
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
    user = self.app.user_for_cookie(self.cookie(), touch=touch)
    if not user:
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
    return self.user is not None and self.user['role'] == 'guest'

  @property
  def can_read_all(self):
    return can_read_all(self.principal, self.is_admin)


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

  def _headers(self, status, ctype, length, extra=None, cache='no-store'):
    self.send_response(status)
    self.send_header('Content-Type', ctype)
    if length is not None:
      self.send_header('Content-Length', str(length))
    self.send_header('Cache-Control', cache)
    self.send_header('Content-Security-Policy', CSP)
    self.send_header('X-Content-Type-Options', 'nosniff')
    self.send_header('Referrer-Policy', 'no-referrer')
    self.send_header('X-Frame-Options', 'DENY')
    for k, v in (extra or {}).items():
      self.send_header(k, v)
    self.end_headers()

  def _json(self, status, obj, cookie=None):
    data = json.dumps(obj, ensure_ascii=False).encode('utf-8')
    extra = {'Set-Cookie': cookie} if cookie else {}
    if status == 429 and isinstance(obj, dict) and obj.get('retry_after'):
      extra['Retry-After'] = str(obj['retry_after'])
    self._headers(status, 'application/json; charset=utf-8', len(data), extra)
    self.wfile.write(data)

  def _static(self, name):
    name = unquote(name)
    parts = name.split('/')
    if any(not re.fullmatch(r'[A-Za-z0-9_-][A-Za-z0-9_.-]*', part) for part in parts):
      return self._json(404, {'error': 'not_found'})
    path = PurePosixPath(name)
    res = static_root()
    for part in path.parts:
      res = res.joinpath(part)
    if not res.is_file():
      return self._json(404, {'error': 'not_found'})
    data = res.read_bytes()
    ext = path.suffix.lower()
    ctype = STATIC_TYPES.get(ext, 'application/octet-stream')
    if parts[0] == 'vendor':
      cache = 'public, max-age=604800'
    elif parts[0] == 'avatars':
      cache = 'public, max-age=86400'
    else:
      # i. Board assets revalidate on every load (no-cache) but cost a 304 instead of
      #    a full download when unchanged: a strong ETag over the exact bytes served.
      etag = static_etag(data)
      if etag_matches(self.headers.get('If-None-Match'), etag):
        self._headers(304, ctype, None, {'ETag': etag}, cache='no-cache')
        return
      self._headers(200, ctype, len(data), {'ETag': etag}, cache='no-cache')
      self.wfile.write(data)
      return
    self._headers(200, ctype, len(data), cache=cache)
    self.wfile.write(data)

  def _dispatch(self, method):
    path = urlsplit(self.path).path
    if method == 'GET' and path in ('/', '/index.html', '/guest'):
      return self._static('index.html')
    if method == 'GET' and path.startswith('/static/'):
      return self._static(path[len('/static/'):])
    if method == 'GET' and path == '/api/v1/events':
      return self._sse()
    ctx = Ctx(self)
    try:
      for m, rx, auth, fn in ROUTES:
        if m != method:
          continue
        hit = rx.match(path)
        if not hit:
          continue
        if auth != PUBLIC:
          passive = method == 'GET' and ctx.query().get('passive') == '1'
          ctx.authenticate(auth, method, touch=not passive)
        # Keep the grant check and the JSON read in one snapshot. Image reads lock inside read_attachment.
        guard = ctx.app.db.lock if ctx.is_guest and method == 'GET' and fn not in (h_image, h_avatar) else nullcontext()
        with guard:
          out = fn(ctx, *hit.groups())
          if ctx.is_guest and isinstance(out, dict) and 'message' in out:
            out['message'] = guest_message(out['message'])
        if out is not None:
          self._json(200, out, ctx.cookie_out)
        return
      known = any(rx.match(path) for _m, rx, _a, _f in ROUTES)
      return self._json(405 if known else 404, {'error': 'method_not_allowed' if known else 'not_found'})
    except ApiError as exc:
      return self._json(exc.status, exc.body(), ctx.cookie_out)
    except (BrokenPipeError, ConnectionResetError):
      return None
    except Exception:  # noqa: BLE001
      log.exception('unhandled error on %s %s', method, path)
      return self._json(500, {'error': 'internal', 'message': 'internal server error'})

  def _guest_sse(self, ctx):
    """Send invalidations only. Browsers refetch content through the scoped REST routes."""
    app = ctx.app
    token = ctx.cookie()
    with app.db.lock:
      latest = app.events.latest_id()
      live_tasks = app.guest_task_now(ctx.principal)
    raw = self.headers.get('Last-Event-ID') or ctx.query().get('last')
    try:
      cursor = int(raw)
    except (TypeError, ValueError):
      cursor = latest
    last = cursor if 0 <= cursor <= latest else latest
    self.close_connection = True
    self._headers(200, 'text/event-stream; charset=utf-8', None,
                  {'X-Accel-Buffering': 'no', 'Connection': 'close'}, cache='no-store')
    try:
      self.wfile.write(b'retry: 3000\nevent: workspace\ndata: {}\n\n')
      self.wfile.flush()
      while not self.server.stopping:
        with app.db.lock:
          active = app.user_for_cookie(token, touch=False)
          if active:
            batch = app.events.since(last)
            updates = [(event['id'], kind, payload) for event in batch
                       for kind, payload in app.guest_event_updates(ctx.principal, event)]
            # Work can leave a shared task for a private chat. Send only an empty refresh,
            # and only when the guest's own task projection has actually changed.
            if any(e['type'] in ('presence', 'message', 'message_state', 'message_progress', 'guest_scope',
                                 'project', 'principal') for e in batch):
              current = app.guest_task_now(ctx.principal)
              if current != live_tasks and not updates:
                updates.append((batch[-1]['id'], 'workspace', {}))
              live_tasks = current
        if not active:
          self.wfile.write(b'event: signed-out\ndata: {}\n\n')
          self.wfile.flush()
          return
        if batch:
          last = batch[-1]['id']
          if updates:
            for eid, kind, payload in updates:
              if kind != 'workspace':
                self.wfile.write(f'id: {eid}\nevent: {kind}\ndata: {json.dumps(payload)}\n\n'.encode())
            self.wfile.write(b'event: workspace\ndata: {}\n\n')
            self.wfile.flush()
        elif not app.events.wait(last, 10):
          self.wfile.write(b': keepalive\n\n')
          self.wfile.flush()
    except (BrokenPipeError, ConnectionResetError, OSError):
      pass

  def _write_event(self, ev):
    payload = json.dumps({'type': ev['type'], **ev['payload']}, ensure_ascii=False)
    self.wfile.write(f"id: {ev['id']}\nevent: {ev['type']}\ndata: {payload}\n\n".encode('utf-8'))

  def _sse(self):
    ctx = Ctx(self)
    try:
      ctx.authenticate(BROWSER, 'GET', touch=False)
    except ApiError as exc:
      return self._json(exc.status, exc.body())
    app = self.server.app
    if ctx.is_guest:
      return self._guest_sse(ctx)
    q = ctx.query()
    raw_last = self.headers.get('Last-Event-ID') or q.get('last')
    latest = app.events.latest_id()
    oldest = app.events.oldest_id()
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
        elif oldest is not None and parsed < oldest - 1:
          reset_reason = 'expired'
          last = latest
        else:
          last = parsed
    except ValueError:
      last = latest
    self.close_connection = True
    self._headers(200, 'text/event-stream; charset=utf-8', None,
                  {'X-Accel-Buffering': 'no', 'Connection': 'close'}, cache='no-cache')
    try:
      self.wfile.write(b'retry: 3000\n\n')
      if reset_reason:
        rpayload = json.dumps({'reason': reset_reason, 'latest_id': latest})
        self.wfile.write(f'id: {latest}\nevent: reset\ndata: {rpayload}\n\n'.encode('utf-8'))
      self.wfile.flush()
      while not self.server.stopping:
        batch = app.events.since(last)
        for ev in batch:
          last = ev['id']
          if favorite_audience(ev, ctx.principal['id']):
            if ev['type'] == 'favorite' and not app.user_for_cookie(ctx.cookie(), touch=False):
              return None
            self._write_event(ev)
        if batch:
          self.wfile.flush()
          continue
        if not app.events.wait(last, 15.0):
          tick_data = json.dumps({'ts': round(app.now(), 3)})
          self.wfile.write(f'event: tick\ndata: {tick_data}\n\n'.encode('utf-8'))
          self.wfile.flush()
          if not app.user_for_cookie(ctx.cookie()):
            return None
    except (BrokenPipeError, ConnectionResetError, ssl.SSLError, OSError):
      return None
    except Exception:  # noqa: BLE001 - e.g. database closed during shutdown
      log.debug('sse stream ended', exc_info=True)
      return None
    return None

  def do_GET(self):  # noqa: N802
    self._dispatch('GET')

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

  def __init__(self, app):
    s = app.settings
    host = s.bind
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
    super().shutdown()
