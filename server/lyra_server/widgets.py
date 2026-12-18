"""Message widgets. Only the authenticated state read can select a private value."""

import gzip
import hashlib
import io
import json
import os
from pathlib import Path
import re
import tempfile
import zlib

from .events import ApiError
from .guest_redact import reject_secrets
from .registry import can_read_all
from .guests import (guest_one_way, human_dm_peer_status, is_active_human, project_widget_chat,
                     require_agent_guest_scope)

HTML_LIMIT = 256 * 1024
GZIP_LIMIT = 128 * 1024
DAY = 86400
META = ('mode', 'title', 'summary', 'height_hint', 'rev', 'ended_at', 'updated_at')
RECEIPT = ('id', 'widget_message_id', 'action_message_id', 'action', 'status', 'reason',
           'expected_rev', 'client_action_id', 'applied_rev', 'created_at', 'resolved_at')


def _fields(data, allowed):
  if not isinstance(data, dict) or data.keys() - set(allowed.split()):
    raise ApiError(422, 'bad_widget_fields')


def _id(value):
  if type(value) is not int or not 0 < value < 2**63:
    raise ApiError(422, 'bad_widget_id')
  return value


def _text(value, limit, name):
  if (not isinstance(value, str) or not value.strip() or len(value) > limit
      or re.search(r'[\x00\ud800-\udfff]', value)):
    raise ApiError(422, 'bad_' + name)
  reject_secrets(value)
  return value


def _json(value, limit):
  try:
    raw = json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(',', ':'), sort_keys=True)
    if len(raw.encode()) > limit:
      raise ApiError(413, 'widget_state_too_large')
  except (ValueError, TypeError, RecursionError):
    raise ApiError(422, 'bad_widget_json') from None
  reject_secrets(raw)
  return raw


def bundle_path(digest):
  if not re.fullmatch('[a-f0-9]{64}', digest):
    raise ValueError('invalid widget digest')
  return f'widgets/{digest[:2]}/{digest}.html.gz'


def checked_html(data, digest):
  if len(data) > GZIP_LIMIT:
    raise ValueError('invalid bundle size')
  with gzip.GzipFile(fileobj=io.BytesIO(data)) as src:
    raw = src.read(HTML_LIMIT + 1)
  if not raw or len(raw) > HTML_LIMIT or hashlib.sha256(raw).hexdigest() != digest:
    raise ValueError('widget checksum mismatch')
  return raw.decode('utf-8')


def _pack(html):
  if not isinstance(html, str) or not html.strip():
    raise ApiError(422, 'invalid_html')
  try:
    raw = html.encode()
  except UnicodeError:
    raise ApiError(422, 'invalid_html') from None
  if len(raw) > HTML_LIMIT:
    raise ApiError(413, 'widget_html_too_large')
  reject_secrets(html)
  gz = gzip.compress(raw, compresslevel=6, mtime=0)
  if len(gz) > GZIP_LIMIT:
    raise ApiError(413, 'widget_gzip_too_large')
  return hashlib.sha256(raw).hexdigest(), len(raw), gz


def _write_bundle(path, data):
  path.parent.mkdir(mode=0o700, exist_ok=True, parents=True)
  tmp = tempfile.NamedTemporaryFile(dir=path.parent, delete=False)
  try:
    with tmp:
      tmp.write(data)
    os.replace(tmp.name, path)
  finally:
    Path(tmp.name).unlink(missing_ok=True)


def _metadata(w):
  controller = None
  if w['controller_principal_id'] is not None:
    controller = dict(id=w['controller_principal_id'], handle=w['handle'], display_name=w['display_name'])
  return dict({k: w[k] for k in META}, ended=bool(w['ended']), controller=controller)


def _receipt(row):
  return {k: row[k] for k in RECEIPT} if row else None


def _expect(w, data):
  if w['mode'] != 'live':
    raise ApiError(400, 'static_widget')
  if w['ended']:
    raise ApiError(409, 'widget_ended')
  if type(data.get('expected_rev')) is not int:
    raise ApiError(422, 'bad_expected_rev')
  if data['expected_rev'] != w['rev']:
    raise ApiError(409, 'stale_rev', current_rev=w['rev'])


def _chat_body(value):
  return _text(value.strip() if isinstance(value, str) else value, 300, 'widget_chat_body')


def _chat_digest(body):
  return hashlib.sha256(body.encode()).hexdigest() if body is not None else None


class WidgetsMixin:
  def _widget_views(self, rows, viewer, c):
    """Two bounded queries, neither reads payload_json or state_json."""
    out = {}
    pid = viewer['id'] if viewer is not None else None
    for w in self._batched(
        'SELECT w.message_id,w.bundle_sha256,w.controller_principal_id,w.ended,'
        + ','.join('w.' + k for k in META) + ',p.handle,p.display_name,s.principal_id AS mine,'
        + ','.join('a.' + k for k in RECEIPT) + ' FROM widget_states w '
        'LEFT JOIN principals p ON p.id=w.controller_principal_id '
        'LEFT JOIN widget_private_states s ON s.message_id=w.message_id AND s.principal_id=? '
        'LEFT JOIN widget_actions a ON a.id=(SELECT id FROM widget_actions '
        'WHERE widget_message_id=w.message_id AND actor_principal_id=? ORDER BY id DESC LIMIT 1) '
        'WHERE w.message_id IN ({marks})',
        [i for i, m in rows.items() if m['message_kind'] == 'widget'], head=(pid, pid), c=c):
      out[w['message_id']] = {'widget': dict(_metadata(w), bundle_sha256=w['bundle_sha256'],
                                             has_private=w['mine'] is not None,
                                             pending_action=_receipt(w) if w['id'] else None)}
    for a in self._batched(
        'SELECT a.id,a.action_message_id,a.widget_message_id,a.action,a.status,a.reason,a.created_at,'
        'p.id AS actor,p.handle,p.display_name FROM widget_actions a JOIN principals p ON p.id=a.actor_principal_id '
        'WHERE a.action_message_id IN ({marks})',
        [i for i, m in rows.items() if m['message_kind'] == 'widget_action'], c=c):
      audit = {k: a[k] for k in ('id', 'widget_message_id', 'action', 'status', 'reason', 'created_at')}
      audit['actor'] = dict(id=a['actor'], handle=a['handle'], display_name=a['display_name'])
      out[a['action_message_id']] = dict(widget_action=audit, widget_message_id=a['widget_message_id'])
    return out

  def _widget_access(self, c, actor, cid, *, post=False, include_all=False):
    _id(cid)
    user = self._principal(c, actor['id'])
    if not user or user['status'] != 'admitted' or (user['kind'] == 'guest' and not is_active_human(c, user)):
      raise ApiError(403, 'not_member')
    if post and ('shell_session_hash' in actor.keys() or 'guest_digest' in actor.keys()):
      self.require_guest_post_chat(c, actor, cid)
    elif 'shell_session_hash' in actor.keys():
      self.guest_shell_session_now(c, actor)
    elif 'guest_digest' in actor.keys():
      self.guest_ceiling_now(c, actor)
    conv = c.execute('SELECT * FROM conversations WHERE id=?', (cid,)).fetchone()
    # Match list_messages. Recheck the spectator's current role in this snapshot.
    spectator = include_all and not post and can_read_all(user, user['kind'] == 'owner')
    if not conv:
      raise ApiError(403, 'not_member')
    if conv['kind'] == 'human_dm':
      allowed = user['kind'] in ('owner', 'guest') and self._is_member(c, cid, user['id'])
    elif conv['kind'] == 'agent_guest':
      allowed = (spectator and user['kind'] == 'owner') or self._can_chat(c, cid, user)
    else:
      allowed = spectator or self._can_chat(c, cid, user)
    if not allowed:
      raise ApiError(403, 'not_member')
    if post:
      if user['kind'] == 'guest' and conv['kind'] == 'agent_guest':
        raise guest_one_way()
      if conv['kind'] == 'human_dm':
        peer = c.execute('SELECT p.* FROM conversation_members cm JOIN principals p ON p.id=cm.principal_id '
                         'WHERE cm.conversation_id=? AND p.id!=?', (cid, user['id'])).fetchone()
        if not human_dm_peer_status(c, user, peer)[0]:
          raise ApiError(403, 'peer_inactive')
      if user['kind'] == 'agent' and conv['kind'] == 'agent_guest':
        other = c.execute("SELECT p.* FROM conversation_members cm JOIN principals p ON p.id=cm.principal_id "
                          "WHERE cm.conversation_id=? AND p.kind='guest'", (cid,)).fetchone()
        require_agent_guest_scope(c, user, other, existing=True)
    return conv

  def _widget(self, c, actor, mid, *, post=False, controller=False, include_all=False):
    w = c.execute('SELECT w.*, m.conversation_id,m.body,p.handle,p.display_name FROM widget_states w '
                  'JOIN messages m ON m.id=w.message_id LEFT JOIN principals p ON p.id=w.controller_principal_id '
                  'WHERE w.message_id=?', (_id(mid),)).fetchone()
    if not w:
      raise ApiError(404, 'no_widget')
    self._widget_access(c, actor, w['conversation_id'], post=post, include_all=include_all and not controller)
    if controller:
      if w['mode'] != 'live':
        raise ApiError(400, 'static_widget')
      if actor['id'] != w['controller_principal_id']:
        raise ApiError(403, 'not_controller')
    return w

  @staticmethod
  def _check_widget_upload_limits(c, actor, now, *, pending):
    # All uploads count toward the rate, even ones bound immediately by inline sends.
    recent, active = c.execute(
      'SELECT sum(created_at>?), sum(bound_message_id IS NULL AND expires_at>?) FROM widget_uploads '
      'WHERE uploader_principal_id=? AND (created_at>? OR (bound_message_id IS NULL AND expires_at>?))',
      (now - 60, now, actor['id'], now - 60, now)).fetchone()
    if (recent or 0) >= 5:
      raise ApiError(429, 'widget_upload_rate', retry_after=60)
    if pending and (active or 0) >= 10:
      raise ApiError(429, 'pending_widget_limit')

  def _upload_widget(self, c, actor, cid, packed, now):
    sha, size, data = packed
    rel = bundle_path(sha)
    path = self.settings.attachments_path / rel
    bundle = c.execute('SELECT * FROM widget_bundles WHERE sha256=?', (sha,)).fetchone()
    if not bundle or not path.is_file() or path.stat().st_size != bundle['gz_bytes']:
      _write_bundle(path, data)
      c.execute('INSERT INTO widget_bundles(sha256,storage_path,raw_bytes,gz_bytes,created_at) VALUES(?,?,?,?,?) '
                'ON CONFLICT(sha256) DO UPDATE SET gz_bytes=excluded.gz_bytes', (sha, rel, size, len(data), now))
    uid = c.execute('INSERT INTO widget_uploads(sha256,conversation_id,uploader_principal_id,expires_at,created_at) '
                    'VALUES(?,?,?,?,?)', (sha, cid, actor['id'], now + DAY, now)).lastrowid
    return dict(upload_id=uid, sha256=sha, raw_bytes=size, gz_bytes=path.stat().st_size)

  def upload_widget(self, actor, cid, data):
    _fields(data, 'html')
    packed = _pack(data.get('html'))
    with self.db.tx() as c:
      self._widget_access(c, actor, cid, post=True)
      now = self.now()
      self._check_widget_upload_limits(c, actor, now, pending=True)
      return self._upload_widget(c, actor, cid, packed, now)

  def _pending_widget_sha(self, c, actor, cid, uid, now):
    row = c.execute('SELECT sha256 FROM widget_uploads WHERE id=? AND uploader_principal_id=? '
                    'AND conversation_id=? AND bound_message_id IS NULL AND expires_at>?',
                    (uid, actor['id'], cid, now)).fetchone()
    if not row:
      raise ApiError(422, 'invalid_widget_upload')
    try:
      with (self.settings.attachments_path / bundle_path(row[0])).open('rb') as stream:
        checked_html(stream.read(GZIP_LIMIT + 1), row[0])
    except (ValueError, OSError, EOFError, zlib.error):
      raise ApiError(422, 'invalid_widget_upload') from None
    return row[0]

  def _bind_widget_upload(self, c, actor, cid, mid, uid, packed, now):
    if packed:
      uid = self._upload_widget(c, actor, cid, packed, now)['upload_id']
    # A message has exactly one active binding. Retire its former upload without
    # making it reusable or losing recent rate accounting. Other cards keep their own rows.
    c.execute('UPDATE widget_uploads SET bound_message_id=NULL, expires_at=0 WHERE bound_message_id=?', (mid,))
    c.execute('UPDATE widget_uploads SET bound_message_id=? WHERE id=?', (mid, uid))

  def sweep_widget_uploads(self, c, now):
    c.execute('DELETE FROM widget_chat_receipts WHERE action_id IS NULL AND created_at<=?', (now - 3600,))
    c.execute('DELETE FROM widget_uploads WHERE bound_message_id IS NULL AND expires_at<=? AND created_at<=?',
              (now, now - 60))
    for row in c.execute('SELECT sha256 FROM widget_bundles b WHERE created_at<=? '
                         'AND NOT EXISTS (SELECT 1 FROM widget_uploads WHERE sha256=b.sha256) '
                         'AND NOT EXISTS (SELECT 1 FROM widget_states WHERE bundle_sha256=b.sha256) LIMIT 100',
                         (now - DAY,)).fetchall():
      (self.settings.attachments_path / bundle_path(row[0])).unlink(missing_ok=True)
      c.execute('DELETE FROM widget_bundles WHERE sha256=?', (row[0],))

  def widget_bundle(self, actor, mid, *, include_all=False, sha256=None):
    with self.db.read() as c:
      sha = self._widget(c, actor, mid, include_all=include_all)['bundle_sha256']
      if sha256 is not None:
        if not re.fullmatch('[a-fA-F0-9]{64}', sha256):
          raise ApiError(422, 'bad_bundle_sha256')
        if sha256.lower() != sha:
          raise ApiError(409, 'bundle_changed', current_sha256=sha)
      fmt = c.execute('SELECT format_version FROM widget_bundles WHERE sha256=?', (sha,)).fetchone()[0]
      try:
        html = checked_html((self.settings.attachments_path / bundle_path(sha)).read_bytes(), sha)
      except (ValueError, OSError, EOFError, zlib.error):
        raise ApiError(410, 'widget_bundle_unavailable') from None
      return dict(sha256=sha, format_version=fmt, html=html)

  def widget_state(self, actor, mid, *, include_all=False):
    with self.db.read() as c:
      w = self._widget(c, actor, mid, include_all=include_all)
      pid = actor['id']
      mine = c.execute('SELECT state_json FROM widget_private_states WHERE message_id=? AND principal_id=?',
                       (mid, pid)).fetchone()
      last = c.execute('SELECT * FROM widget_actions WHERE widget_message_id=? AND actor_principal_id=? '
                       'ORDER BY id DESC LIMIT 1', (mid, pid)).fetchone()
      viewer = {k: actor[k] for k in ('id', 'handle', 'display_name', 'kind')}
      viewer['is_controller'] = w['controller_principal_id'] == pid
      return dict(_metadata(w), message_id=mid, bundle_sha256=w['bundle_sha256'], viewer=viewer,
                  recent_chat=self._chat_page(c, actor, w, None, 20), public=json.loads(w['public_json']),
                  private=json.loads(mine[0]) if mine else None, my_action=_receipt(last))

  def _chat_page(self, c, actor, w, after_id, limit):
    if w['mode'] != 'live':
      return []
    # With no cursor, start at the tail. Explicit cursors page forward without skipping rows.
    order = 'DESC' if after_id is None else 'ASC'
    rows = c.execute('SELECT m.*,p.handle,p.display_name,p.kind FROM widget_chat_messages m '
                     'JOIN principals p ON p.id=m.sender_principal_id WHERE m.widget_message_id=? AND m.id>? '
                     f'ORDER BY m.id {order} LIMIT ?', (w['message_id'], after_id or 0, limit)).fetchall()
    if after_id is None:
      rows.reverse()
    messages = []
    for row in rows:
      sender = dict(id=row['sender_principal_id'], handle=row['handle'], display_name=row['display_name'],
                    kind=row['kind'])
      item = dict(id=row['id'], widget_message_id=w['message_id'], sender=sender, body=row['body'],
                  created_at=row['created_at'])
      messages.append(project_widget_chat(self.db, actor, item))
    return messages

  def widget_chat_list(self, actor, mid, *, after_id=None, limit=50, include_all=False):
    if (type(limit) is not int or not 1 <= limit <= 100 or
        (after_id is not None and (type(after_id) is not int or not 0 <= after_id < 2**63))):
      raise ApiError(422, 'bad_widget_chat_page')
    with self.db.read() as c:
      w = self._widget(c, actor, mid, include_all=include_all)
      return {'messages': self._chat_page(c, actor, w, after_id, limit)}

  def _append_widget_chat(self, c, actor, w, body, now, *, action_id=None):
    if w['mode'] != 'live':
      raise ApiError(409, 'widget_not_live')
    if w['ended']:
      raise ApiError(409, 'widget_ended')
    mid, cid, pid = w['message_id'], w['conversation_id'], actor['id']
    if c.execute('SELECT 1 FROM widget_chat_receipts WHERE sender_principal_id=? AND created_at>? '
                 'AND widget_message_id=? LIMIT 1 OFFSET 4', (pid, now - 10, mid)).fetchone():
      raise ApiError(429, 'widget_chat_rate', retry_after=10)
    if actor['kind'] == 'guest':
      self._check_guest_post_limits(c, actor, cid, now)
    chat_id = c.execute('INSERT INTO widget_chat_messages(widget_message_id,sender_principal_id,body,created_at) '
                        'VALUES(?,?,?,?)', (mid, pid, body, now)).lastrowid
    c.execute('INSERT INTO widget_chat_receipts(chat_id,widget_message_id,sender_principal_id,created_at,'
              'action_id,body_sha256) VALUES(?,?,?,?,?,?)',
              (chat_id, mid, pid, now, action_id, _chat_digest(body) if action_id else None))
    c.execute('DELETE FROM widget_chat_messages WHERE widget_message_id=? AND id<=('
              'SELECT id FROM widget_chat_messages WHERE widget_message_id=? ORDER BY id DESC LIMIT 1 OFFSET 100)',
              (mid, mid))
    sender = dict(c.execute('SELECT id,handle,display_name,kind FROM principals WHERE id=?', (pid,)).fetchone())
    self.events.append(c, 'widget_chat', conversation_id=cid, message_id=mid, chat_id=chat_id,
                       sender=sender, body=body, created_at=now)
    return dict(id=chat_id, widget_message_id=mid, sender=sender, body=body, created_at=now)

  def widget_chat_send(self, actor, mid, data):
    _fields(data, 'body')
    with self.db.tx() as c:
      w = self._widget(c, actor, mid, post=True)
      item = self._append_widget_chat(c, actor, w, _chat_body(data.get('body')), self.now())
    self.events.notify()
    return {'message': project_widget_chat(self.db, actor, item)}

  def _private_changes(self, c, cid, changes):
    if not isinstance(changes, dict):
      raise ApiError(422, 'bad_private_states')
    _json(changes, 32768)
    encoded = {}
    for key, value in changes.items():
      if not isinstance(key, str) or not re.fullmatch(r'[1-9][0-9]{0,18}', key):
        raise ApiError(422, 'bad_private_viewer')
      pid = _id(int(key))
      person = self._principal(c, pid)
      if (not person or not self._can_chat(c, cid, person)
          or not (is_active_human(c, person) or (person['kind'] == 'agent' and person['status'] == 'admitted'))):
        raise ApiError(422, 'bad_private_viewer')
      encoded[pid] = None if value is None else _json(value, 8192)
    return encoded

  @staticmethod
  def _change_private(c, mid, encoded, rev, now):
    for pid, value in encoded.items():
      if value is None:
        c.execute('DELETE FROM widget_private_states WHERE message_id=? AND principal_id=?', (mid, pid))
      else:
        c.execute('INSERT INTO widget_private_states(message_id,principal_id,state_json,rev,updated_at) '
                  'VALUES(?,?,?,?,?) ON CONFLICT(message_id,principal_id) DO UPDATE SET '
                  'state_json=excluded.state_json,rev=excluded.rev,updated_at=excluded.updated_at',
                  (mid, pid, value, rev, now))
    # Charge the resulting map, including keys and punctuation, across partial updates.
    size = c.execute('SELECT 1+coalesce(sum(length(CAST(state_json AS BLOB))+length(principal_id)+4),0) '
                     'FROM widget_private_states WHERE message_id=?', (mid,)).fetchone()[0]
    if size > 32768:
      raise ApiError(413, 'widget_state_too_large')

  def send_widget(self, actor, cid, data):
    _fields(data, 'upload_id html mode title summary height_hint body controller_principal_id public private_states client_msg_id')
    mode = data.get('mode')
    ctrl = data.get('controller_principal_id')
    guest = actor['kind'] == 'guest'
    if guest and (mode == 'live' or ctrl is not None or 'private_states' in data):
      raise ApiError(403, 'guest_static_only')
    if mode == 'static' and data.get('private_states'):
      raise ApiError(422, 'static_private_states')
    if mode == 'live':
      if ctrl is None and actor['kind'] == 'agent':
        ctrl = actor['id']
      _id(ctrl)
    elif mode != 'static' or ctrl is not None:
      raise ApiError(422, 'bad_widget_mode')
    if ('html' in data) == ('upload_id' in data):
      raise ApiError(422, 'choose_widget_bundle')
    packed = _pack(data['html']) if 'html' in data else None
    uid = None if packed else _id(data['upload_id'])
    height = data.get('height_hint')
    if height is not None and (type(height) is not int or not 96 <= height <= 640):
      raise ApiError(422, 'bad_height_hint')
    title = _text(data.get('title'), 100, 'title')
    summary = _text(data.get('summary'), 500, 'summary')
    body = data.get('body', '')
    if not isinstance(body, str) or re.search(r'[\x00\ud800-\udfff]', body):
      raise ApiError(422, 'bad_body')
    fallback = (body + '\n\n' if body.strip() else '') + summary
    public = _json(data.get('public', {}), 16384)
    key = _text(data['client_msg_id'], 64, 'client_msg_id') if 'client_msg_id' in data else None
    with self.db.tx() as c:
      self._widget_access(c, actor, cid, post=True)
      now = self.now()
      if key:
        dup = c.execute('SELECT m.id,m.conversation_id,m.body,w.mode,w.controller_principal_id,w.rev,'
                        'w.title,w.height_hint,w.public_json,u.id AS uid,u.sha256 '
                        'FROM messages m LEFT JOIN widget_states w ON w.message_id=m.id '
                        'LEFT JOIN widget_uploads u ON u.bound_message_id=m.id '
                        'WHERE sender_id=? AND client_msg_id=?', (actor['id'], key)).fetchone()
        if dup:
          if (dup['conversation_id'] != cid or dup['mode'] != mode or dup['controller_principal_id'] != ctrl
              or dup['height_hint'] != height):
            raise ApiError(409, 'client_msg_id_conflict')
          # The bundle, like the summary and state, can change after publication.
          if dup['rev'] == 1:
            if ((dup['sha256'] != packed[0] if packed else dup['uid'] != uid)
                or (dup['title'], dup['body'], dup['public_json']) != (title, fallback, public)):
              raise ApiError(409, 'client_msg_id_conflict')
            private = self._private_changes(c, cid, data.get('private_states', {}))
            saved = dict(c.execute('SELECT principal_id,state_json FROM widget_private_states WHERE message_id=?',
                                   (dup['id'],)))
            if saved != {pid: v for pid, v in private.items() if v is not None}:
              raise ApiError(409, 'client_msg_id_conflict')
          return {'message': self.message_view(dup['id'], c=c, viewer=actor), 'duplicate': True}
      if ctrl and not self._admitted_agent_member(c, cid, ctrl):
        raise ApiError(422, 'bad_controller')
      sha = packed[0] if packed else self._pending_widget_sha(c, actor, cid, uid, now)
      private = self._private_changes(c, cid, data.get('private_states', {}))
      if guest:
        self._check_guest_post_limits(c, actor, cid, now)
      if packed:
        self._check_widget_upload_limits(c, actor, now, pending=False)
      res = self._send_in_tx(c, actor, body=fallback, conversation_id=cid, client_msg_id=key, now=now,
                             source='guest_api' if guest else 'human')
      mid = res['message']['id']
      c.execute("UPDATE messages SET message_kind='widget' WHERE id=?", (mid,))
      self._bind_widget_upload(c, actor, cid, mid, uid, packed, now)
      c.execute('INSERT INTO widget_states(message_id,bundle_sha256,mode,title,summary,height_hint,'
                'controller_principal_id,public_json,updated_at) VALUES(?,?,?,?,?,?,?,?,?)',
                (mid, sha, mode, title, summary, height, ctrl, public, now))
      self._change_private(c, mid, private, 1, now)
      res['message'] = self.message_view(mid, c=c, viewer=actor)
    return self._finish_send(res)

  def _resolve_widget_action(self, c, w, aid, status, now, *, reason=None, rev=None, actor_id=None):
    row = c.execute('SELECT * FROM widget_actions WHERE id=? AND widget_message_id=?',
                    (_id(aid), w['message_id'])).fetchone()
    if not row:
      raise ApiError(404, 'no_widget_action')
    if actor_id is not None and row['actor_principal_id'] != actor_id:
      if self._principal(c, actor_id)['kind'] == 'guest':
        raise ApiError(404, 'no_widget_action')
      raise ApiError(403, 'not_actor')
    if row['status'] != 'pending':
      raise ApiError(409, 'already_resolved')
    c.execute('UPDATE widget_actions SET status=?,resolved_at=?,reason=?,applied_rev=? WHERE id=?',
              (status, now, reason, rev, aid))
    msg = row['action_message_id']
    if c.execute("UPDATE message_deliveries SET state='cancelled',cancelled_at=?,lease_id=NULL,lease_until=NULL "
                 "WHERE message_id=? AND state='waiting'", (now, msg)).rowcount:
      self._sync_group_message_state(c, msg, now)
    return dict(_receipt(row), status=status, reason=reason, resolved_at=now, applied_rev=rev)

  def patch_widget(self, actor, mid, data):
    _fields(data, 'expected_rev public summary title ended private_states ack_actions reject_actions upload_id html chat')
    with self.db.tx() as c:
      w = self._widget(c, actor, mid, post=True, controller=True)
      _expect(w, data)
      rev, cid, now = w['rev'] + 1, w['conversation_id'], self.now()
      sha = w['bundle_sha256']
      uid = packed = None
      if 'html' in data and 'upload_id' in data:
        raise ApiError(422, 'choose_widget_bundle')
      if 'html' in data:
        self._check_widget_upload_limits(c, actor, now, pending=False)
        packed = _pack(data['html'])
        sha = packed[0]
      elif 'upload_id' in data:
        uid = _id(data['upload_id'])
        sha = self._pending_widget_sha(c, actor, cid, uid, now)
      title = _text(data.get('title', w['title']), 100, 'title')
      summary = _text(data.get('summary', w['summary']), 500, 'summary')
      public = _json(data['public'], 16384) if 'public' in data else w['public_json']
      ended = data.get('ended', False)
      ack, reject = data.get('ack_actions', []), data.get('reject_actions', [])
      if type(ended) is not bool or not isinstance(ack, list) or not isinstance(reject, list):
        raise ApiError(422, 'bad_widget_patch')
      if 'private_states' in data:
        self._change_private(c, mid, self._private_changes(c, cid, data['private_states']), rev, now)
      for aid in ack:
        self._resolve_widget_action(c, w, aid, 'applied', now, rev=rev)
      rejected = []
      for item in reject:
        _fields(item, 'id reason')
        self._resolve_widget_action(c, w, item.get('id'), 'rejected', now, reason=_text(item.get('reason'), 240, 'reason'))
        rejected.append(item['id'])
      if ended:
        c.execute('DELETE FROM widget_private_states WHERE message_id=?', (mid,))
        for row in c.execute("SELECT id FROM widget_actions WHERE widget_message_id=? AND status='pending'", (mid,)).fetchall():
          self._resolve_widget_action(c, w, row[0], 'rejected', now, reason='Widget ended')
          rejected.append(row[0])
      if summary != w['summary']:
        body = w['body'].removesuffix(w['summary']) + summary
        if len(body) > self.settings.max_message_chars:
          raise ApiError(413, 'body_too_long')
        conv = c.execute('SELECT * FROM conversations WHERE id=?', (cid,)).fetchone()
        self.message_hook_warnings(actor, conv, body, False, False, False, False, False, c=c, has_agent_target=False)
        c.execute('UPDATE messages SET body=? WHERE id=?', (body, mid))
      if 'chat' in data:
        self._append_widget_chat(c, actor, w, _chat_body(data['chat']), now)
      if packed or uid is not None:
        self._bind_widget_upload(c, actor, cid, mid, uid, packed, now)
      c.execute('UPDATE widget_states SET public_json=?,summary=?,title=?,ended=?,ended_at=?,rev=?,updated_at=?,'
                'bundle_sha256=? WHERE message_id=?',
                (public, summary, title, int(ended), now if ended else None, rev, now, sha, mid))
      event = dict(conversation_id=cid, message_id=mid, rev=rev, ended=ended, summary=summary, bundle_sha256=sha,
                   acked_actions=ack, rejected_actions=rejected)
      self.events.append(c, 'widget', **event)
    self.events.notify()
    return event

  def _action_event(self, c, w, receipt):
    self.events.append(c, 'widget_action', conversation_id=w['conversation_id'], message_id=w['message_id'],
                       action_message_id=receipt['action_message_id'], action_id=receipt['id'],
                       status=receipt['status'], rev=w['rev'])

  def resolve_widget_action(self, actor, mid, aid, rejection=None):
    with self.db.tx() as c:
      w = self._widget(c, actor, mid, controller=rejection is not None)
      if rejection is None:
        receipt = self._resolve_widget_action(c, w, aid, 'withdrawn', self.now(), actor_id=actor['id'])
      else:
        _fields(rejection, 'reason')
        reason = _text(rejection.get('reason'), 240, 'reason')
        receipt = self._resolve_widget_action(c, w, aid, 'rejected', self.now(), reason=reason)
      self._action_event(c, w, receipt)
    self.events.notify()
    # The idempotency key is only for the submitting viewer.
    if rejection is not None:
      receipt.pop('client_action_id')
    return {'action': receipt}

  def widget_action(self, actor, mid, data):
    _fields(data, 'expected_rev action payload client_action_id chat')
    chat = _chat_body(data['chat']) if 'chat' in data else None
    key = _text(data.get('client_action_id'), 128, 'client_action_id')
    action = data.get('action')
    if not isinstance(action, str) or not re.fullmatch('[A-Za-z0-9_.-]{1,64}', action):
      raise ApiError(422, 'bad_action')
    reject_secrets(action)
    payload = _json(data.get('payload', {}), 2048)
    pid = actor['id']
    with self.db.tx() as c:
      w = self._widget(c, actor, mid, post=True)
      cid, ctrl, now = w['conversation_id'], w['controller_principal_id'], self.now()
      prev = c.execute('SELECT * FROM widget_actions WHERE widget_message_id=? AND actor_principal_id=? '
                       'AND client_action_id=?', (mid, pid, key)).fetchone()
      if prev:
        saved = c.execute('SELECT body_sha256 FROM widget_chat_receipts WHERE action_id=?', (prev['id'],)).fetchone()
        if ((prev['expected_rev'], prev['action'], prev['payload_json'], saved[0] if saved else None)
            != (_id(data.get('expected_rev')), action, payload, _chat_digest(chat))):
          raise ApiError(409, 'client_action_id_conflict')
        return {'action': _receipt(prev)}
      _expect(w, data)
      if not self._admitted_agent_member(c, cid, ctrl):
        raise ApiError(409, 'controller_unavailable')
      # A payload becomes an agent turn, so the existing guest-to-agent grant still applies.
      if actor['kind'] == 'guest' and (not self.guest_can_message_agents(c, pid)
                                       or not self._accepts_guest_turns(c, ctrl)):
        raise ApiError(403, 'guest_agent_disabled')
      if c.execute("SELECT 1 FROM widget_actions WHERE widget_message_id=? AND actor_principal_id=? AND status='pending'",
                   (mid, pid)).fetchone():
        raise ApiError(409, 'action_busy')
      if c.execute('SELECT 1 FROM widget_actions WHERE widget_message_id=? AND actor_principal_id=? AND created_at>? '
                   'LIMIT 1 OFFSET 4', (mid, pid, now - 10)).fetchone():
        raise ApiError(429, 'widget_action_rate', retry_after=10)
      if actor['kind'] == 'guest':
        self._check_guest_post_limits(c, actor, cid, now)
      aid = c.execute('INSERT INTO widget_actions(widget_message_id,actor_principal_id,expected_rev,action,payload_json,'
                      'client_action_id,created_at) VALUES(?,?,?,?,?,?,?)',
                      (mid, pid, w['rev'], action, payload, key, now)).lastrowid
      body = f"Widget #{mid} action {aid} from principal {pid} at rev {w['rev']}: {action}"
      msg = c.execute('INSERT INTO messages(conversation_id,sender_id,recipient_id,body,mode,priority,state,created_at,'
                      "message_kind,widget_message_id,source) VALUES(?,?,?,?,'queue',0,'waiting',?,'widget_action',?,?)",
                      (cid, pid, ctrl, body, now, mid, 'guest_api' if actor['kind'] == 'guest' else 'human')).lastrowid
      c.execute('UPDATE widget_actions SET action_message_id=? WHERE id=?', (msg, aid))
      c.execute('INSERT INTO message_deliveries(message_id,recipient_id,created_at) VALUES(?,?,?)', (msg, ctrl, now))
      # A paired Guest write accounts for both public entries. A failed chat rolls back the entire action.
      if chat is not None:
        self._append_widget_chat(c, actor, w, chat, now, action_id=aid)
      receipt = _receipt(c.execute('SELECT * FROM widget_actions WHERE id=?', (aid,)).fetchone())
      self._action_event(c, w, receipt)
    self.events.notify()
    self.delivery_cv_notify()
    return {'action': receipt}
