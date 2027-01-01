"""Screen composer CAS and metadata audit shared by legacy Full Access and unified leases."""
from dataclasses import dataclass, field
import hashlib
import json
import secrets

from . import drafts, screen_ops
from .events import ApiError
from .guest_redact import mask_credentials


LIFETIME = 7200
IDLE = 300
RETENTION = 30 * 86400
COMPOSER = tuple(k for k, v in screen_ops.OPS.items() if v.composer)
MAX_TEXT = 64000


@dataclass
class Grant:
  credential: int
  idle_until: float
  ref: str = field(default_factory=lambda: secrets.token_hex(12))
  paused: bool = False
  cid: int = None
  epoch: int = 0
  # A browser revision alone may be reused across chats, reloads or tabs.
  rev: int = field(default_factory=lambda: secrets.randbits(48))
  snapshot: bytes = None

  def clear_snapshot(self):
    self.epoch += 1
    self.cid = self.snapshot = None

  def arm(self, cid):
    self.clear_snapshot()
    self.cid = cid

  def public(self):
    return dict(session_ref=self.ref, idle_until=self.idle_until, paused=self.paused,
                armed_conversation_id=self.cid, scope='full')


@dataclass(frozen=True)
class Contribution:
  auth: str
  ref: str
  agent: int
  cid: int
  rev: int
  expires: float


def audit(c, now, pid, event, ref=None, cid=None, rev=None, outcome='ok', reason=''):
  c.execute('INSERT INTO screen_access_audit(session_ref,principal_id,event_kind,conversation_id,'
            'revision,outcome,reason,created_at) VALUES(?,?,?,?,?,?,?,?)',
            (ref, pid, event, cid, rev, outcome, reason, now))


def prune(c, now):
  # The delete exception exists only during the maintenance transaction.
  cutoff = now - RETENTION
  if c.execute('SELECT 1 FROM screen_access_audit WHERE created_at<=? LIMIT 1', (cutoff,)).fetchone():
    c.execute("INSERT INTO meta(key,value) VALUES('screen_access_prune_before',?)", (str(cutoff),))
    c.execute('DELETE FROM screen_access_audit WHERE created_at<=?', (cutoff,))
    c.execute("DELETE FROM meta WHERE key='screen_access_prune_before'")


def credential(c, pid, now):
  row = c.execute("""SELECT k.id FROM credentials k JOIN principals p ON p.id=k.principal_id
                     JOIN screen_access_eligibility e ON e.principal_id=p.id
                     WHERE p.id=? AND p.kind='agent' AND p.status='admitted' AND p.role='senator'
                     AND e.full_access_allowed=1 AND k.status='active'
                     AND (k.expires_at IS NULL OR k.expires_at>?)""", (pid, now)).fetchone()
  return row[0] if row else None


def _integer(n):
  return type(n) is int and 0 <= n < 2**53


def _rest(data):
  return (_integer(data.get('idle_ms')) and data['idle_ms'] >= 2500 and
          data.get('composing') is False and data.get('pointer_down') is False)


def _snapshot(c, app, s, data):
  """Whitelist the main composer payload. No DOM, paths, recipient or dispatch controls."""
  x = data.get('composer')
  if not isinstance(x, dict) or not drafts._id(x.get('conversation_id')) or x['conversation_id'] != s.full.cid:
    return
  text, sel = x.get('text'), x.get('selection')
  if not (_integer(x.get('rev')) and isinstance(text, str) and len(text) <= MAX_TEXT
          and isinstance(sel, list) and len(sel) == 2 and all(map(_integer, sel))
          and sel[0] <= sel[1] <= len(text.encode('utf-16-le', 'surrogatepass')) // 2):
    return
  reply = x.get('reply_target_id')
  if reply is not None and (not drafts._id(reply) or app._hidden_quiet_ids(c, app._principal(c, s.agent), [reply])
                            or not c.execute('SELECT 1 FROM messages WHERE conversation_id=? AND id=? '
                                             'AND comment_thread_id IS NULL', (s.full.cid, reply)).fetchone()):
    return
  out = dict(conversation_id=s.full.cid, rev=x['rev'], text=text, selection=sel, reply_target_id=reply)
  for key in ('attachment_names', 'wake_handles'):
    values = x.get(key)
    if not isinstance(values, list) or len(values) > 128 or not all(
        isinstance(v, str) and len(v) <= 255 and '/' not in v and '\\' not in v for v in values):
      return
    out[key] = values
  return out


def _digest(snapshot):
  # Selection is not part of the CAS. Caret-only movement never overwrites text.
  keys = ('conversation_id', 'text', 'rev', 'reply_target_id', 'attachment_names')
  return hashlib.sha256(json.dumps([snapshot[k] for k in keys]).encode()).digest()


class FullAccess:
  """Used by Screen under the same database lock as Limited Mode."""

  def tick(self):
    s = self.active
    if self.contributions or s and (s.full or s.limited_cap is not None):
      with self._locked() as (_, now):
        while self.contributions:
          key = next(iter(self.contributions))
          if self.contributions[key].expires > now:
            break
          del self.contributions[key]

  def _full_status(self, c):
    senators = [dict(r) for r in c.execute(
      """SELECT p.id,p.display_name,p.handle,COALESCE(e.full_access_allowed,0) AS full_access_allowed
         FROM principals p LEFT JOIN screen_access_eligibility e ON e.principal_id=p.id
         WHERE p.kind='agent' AND p.role='senator' AND p.status='admitted' ORDER BY p.id""")]
    s = self.active
    active = None
    if s and s.full:
      if s.lease:
        active = dict(scope='unified', grant_epoch=s.lease.epoch, must_reobserve=s.lease.must_reobserve,
                      session_ref=s.full.ref, agent_id=s.agent, until=s.until, idle_until=s.full.idle_until)
      else:
        active = dict(s.full.public(), agent_id=s.agent, until=s.until)
    if self.enabled:
      senators = [dict(r) for r in c.execute(
        "SELECT id,display_name,handle FROM principals WHERE kind='agent' AND status='admitted' "
        "AND role IN ('senator','consul') ORDER BY id")]
    return dict(senators=senators, active=active)

  def manage(self, auth, op, data):
    # Cross-device controls intentionally never reveal a writer's tab/session handles.
    with self._locked() as (c, now):
      if not self._valid(c, auth, now):
        raise ApiError(401, 'login_required', 'Please sign in.')
      s = self.active
      if op == 'history':
        try:
          before = int(data.get('before', 2**63 - 1))
          limit = int(data.get('limit', 100))
          if not 0 < before < 2**63 or not 1 <= limit <= 200:
            raise ValueError()
        except (ValueError, TypeError):
          raise ApiError(422, 'invalid_params', 'Invalid page.')
        rows = [dict(r) for r in c.execute('SELECT * FROM screen_access_audit WHERE created_at>? AND id<? '
                                          'ORDER BY id DESC LIMIT ?', (now - RETENTION, before, limit + 1))]
        return dict(events=rows[:limit], next_before=rows[limit-1]['id'] if len(rows) > limit else None)
      if op == 'eligibility':
        if self.enabled:
          raise ApiError(409, 'unified_control', 'A single Owner grant controls this window.')
        pid, grant = data.get('agent_id'), data.get('full_access_allowed')
        if type(grant) is not bool or not drafts._id(pid) or not c.execute(
            "SELECT 1 FROM principals WHERE id=? AND kind='agent' AND status='admitted' AND role='senator'",
            (pid,)).fetchone():
          raise ApiError(422, 'invalid_params', 'Choose an admitted Senator and a boolean.')
        with self.app.db.tx():
          if grant:
            c.execute('INSERT INTO screen_access_eligibility VALUES(?,1) '
                      'ON CONFLICT(principal_id) DO UPDATE SET full_access_allowed=1', (pid,))
          else:
            c.execute('DELETE FROM screen_access_eligibility WHERE principal_id=?', (pid,))
          audit(c, now, pid, 'allow' if grant else 'revoke')
          if not grant and s and s.full and s.agent == pid:
            self._end('revoked')
        self._poke()
      elif op == 'revoke':
        if not s or not s.full or s.full.ref != data.get('session_ref'):
          raise ApiError(409, 'stale_session', 'Session ended.')
        self._end('revoked')
      elif op == 'undo':
        token = data.get('live_edit_id')
        edit = self._receipt(c, now, auth, token, data.get('conversation_id'))
        audit(c, now, edit.agent, 'undo', edit.ref, edit.cid, edit.rev)
        del self.contributions[token]
        if s and s.full and s.full.ref == edit.ref and s.full.cid == edit.cid:
          s.full.snapshot = None
          if s.command and s.command.action in COMPOSER:
            self._finish(self._denied(s, 'target_changed', 'changed'))
        return {'undone': True}
      return self._full_status(c)

  def _receipt(self, c, now, auth, token, cid):
    edit = self.contributions.get(token) if isinstance(token, str) else None
    if (not edit or edit.auth != auth or not drafts._id(cid) or edit.cid != cid or edit.expires <= now
        or not self._valid(c, auth, now) or c.execute(
          "SELECT 1 FROM screen_access_audit WHERE session_ref=? AND conversation_id=? "
          "AND event_kind='send' AND revision>=?", (edit.ref, cid, edit.rev)).fetchone()):
      raise ApiError(409, 'stale_edit', 'This live edit is unavailable.')
    return edit

  def credit_live(self, c, sender, message, auth, token):
    # Called in the message transaction. An idempotent duplicate skips credit entirely.
    if sender['kind'] != 'owner' or message.get('comment_thread_id') is not None or not message['body'].strip():
      raise ApiError(403, 'owner_only', 'Only the Owner can send an edited draft in the main chat.')
    now = self.app.now()
    edit = self._receipt(c, now, auth, token, message['conversation_id'])
    c.execute("INSERT INTO screen_drafts(conversation_id,author_id,text,status,created_at,updated_at,"
              "expires_at,used_message_id,credit) VALUES(?,?,'','used',?,?,?,?,'drafted_with')",
              (edit.cid, edit.agent, now, now, now, message['id']))
    audit(c, now, edit.agent, 'send', edit.ref, edit.cid, edit.rev)

  def _disarm(self, s, reason):
    if s.full.cid is not None:
      if not s.lease:
        audit(self.app.db.conn, self.app.now(), s.agent, 'unshare', s.full.ref, s.full.cid, reason=reason)
      s.full.clear_snapshot()
      if s.command and s.command.action in COMPOSER:
        self._finish(self._denied(s, 'target_changed', 'changed'))
      if not s.lease:
        self._poke()

  def _control(self, c, now, s, op, data):
    f = s.full
    if not f:
      raise ApiError(403, 'limited', 'Full Access is off.')
    if op == 'activity':
      if not f.paused:
        f.idle_until = min(s.until, now + IDLE)
    elif op in ('pause', 'resume'):
      paused = op == 'pause'
      if f.paused != paused:
        f.paused = paused
        if paused:
          self._disarm(s, 'paused')
          self._finish({'status': 'paused'})
        else:
          f.idle_until = min(s.until, now + IDLE)
        reason = data.get('reason')
        audit(c, now, s.agent, op, f.ref, reason=reason if paused and reason in ('hidden','private') else 'owner')
        self._poke()
    else:
      self._disarm(s, 'owner')
      if op == 'share':
        cid = data.get('conversation_id')
        if f.paused or not drafts.live_writable(self.app, c, s.agent, cid):
          raise ApiError(403, 'forbidden', 'Cannot share this composer.')
        f.arm(cid)
        audit(c, now, s.agent, op, f.ref, cid)
        self._poke()
    return self._status(c, now, s.auth, s.tab)

  def _prepare(self, c, s, action, raw):
    f = s.full
    if s.lease:
      # An optional read target is a constraint, never evidence of which chat is open.
      if 'conversation_id' in raw and not drafts._id(raw['conversation_id']):
        return 'changed'
      if action == 'composer_read':
        f.clear_snapshot()
    else:
      if not f or not f.cid:
        return 'unarmed'
      cid = raw.get('conversation_id', f.cid)
      if not drafts._id(cid) or cid != f.cid or not drafts.live_writable(self.app, c, s.agent, cid):
        return 'changed'
      raw['conversation_id'] = cid
    if action == 'composer_read':
      f.snapshot = None
    else:
      old, new = raw['old_text'], raw['new_text']
      if (not _integer(raw['rev']) or f.rev != raw['rev'] or not f.snapshot
          or not isinstance(old, str) or not isinstance(new, str) or not old or new == old
          or max(len(old), len(new)) > MAX_TEXT or '\0' in new or '\r' in new or mask_credentials(new) != new):
        return 'changed'

  def _composer(self, c, now, s, cmd, op, data):
    """Browser claims and acknowledges on the same visible, idle, ordinary chat surface."""
    f, raw = s.full, cmd.target
    edit = cmd.action == 'composer_edit'

    def reject(status='changed'):
      f.snapshot = None
      reason = {'typing': 'owner_active', 'changed': 'target_changed'}.get(status, status)
      result = self._denied(s, reason, status)
      self._finish(result)
      return dict(acknowledged=False, status=result['status'], **({'reason': reason} if s.lease else {}))

    cid = data.get('conversation_id')
    if s.lease:
      if data.get('at') != 'chat' or not drafts._id(cid) or cid != raw.get('conversation_id', cid):
        return reject('chat_not_open')
      if not drafts.live_writable(self.app, c, s.agent, cid):
        return reject('unavailable')
      if op == 'claim' and not edit:
        # This binding is scoped to the read and its CAS. It grants no future access.
        raw['conversation_id'] = f.cid = cid
      if cid != f.cid:
        return reject()
    else:
      if data.get('at') != 'chat' or data.get('status') in ('asleep','private'):
        self._control(c, now, s, 'pause', {'reason': 'private'})
        return {'acknowledged': False, 'status': 'paused'}
      if (not drafts._id(cid) or cid != f.cid or raw['conversation_id'] != f.cid
          or not drafts.live_writable(self.app, c, s.agent, f.cid)):
        self._disarm(s, 'changed')
        return reject()
    if not _rest(data) or data.get('status') == 'typing':
      return reject('typing')
    if op == 'ack' and data.get('status') != 'ok':
      return reject()
    snapshot = _snapshot(c, self.app, s, data) if edit or op == 'ack' else None
    if snapshot is None and (edit or op == 'ack'):
      return reject()
    if op == 'claim':
      target = {'conversation_id': f.cid}
      if edit:
        if f.rev != raw['rev'] or _digest(snapshot) != f.snapshot:
          return reject()
        text, old, new = snapshot['text'], raw['old_text'], raw['new_text']
        start = text.find(old)
        if start < 0 or text.rfind(old) != start:
          return reject()
        patched = text[:start] + new + text[start+len(old):]
        if len(patched) > MAX_TEXT or mask_credentials(patched) != patched:
          return reject()
        target.update(rev=snapshot['rev'], old_text=old, new_text=new)
        # Bind the ACK to the precise result, including the original reply and files.
        raw['expected'] = _digest(dict(snapshot, text=patched, rev=snapshot['rev'] + 1))
        f.snapshot = None
      cmd.claimed = True
      return dict(action=cmd.action, target=target, remaining_ms=int(1000*(cmd.deadline-now)))
    response = {'acknowledged': True}
    if edit and _digest(snapshot) != raw['expected']:
      return reject()
    f.rev += 1
    cmd.revision = f.rev
    if edit:
      key = secrets.token_urlsafe(24)
      self.contributions[key] = Contribution(s.auth, f.ref, s.agent, f.cid, f.rev, now + drafts.TTL)
      response['live_edit_id'] = key
      self._finish(dict(status='ok', conversation_id=f.cid, rev=f.rev))
    else:
      safe = mask_credentials(snapshot)
      if safe['text'] == snapshot['text']:
        f.snapshot = _digest(snapshot)
      else:
        safe['selection'] = [0, 0]
      self._finish(dict(safe, status='ok', rev=f.rev))
    return response
