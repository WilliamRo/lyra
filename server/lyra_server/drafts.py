"""Private proposals. Only the credit on a committed message is public."""
from . import read_scope
from .events import ApiError
from .db import loads
from .guest_redact import reject_secrets
from .registry import is_senator


TTL = 24 * 3600


def _id(value):
  return value if type(value) is int and 0 < value < 2**63 else None


def _audit(c, actor, cid, draft_id, now, outcome, error=None):
  c.execute('INSERT INTO screen_draft_audit(actor_id,conversation_id,proposal_id,outcome,error_code,created_at) '
            'VALUES(?,?,?,?,?,?)', (actor['id'], cid, draft_id, outcome, error, now))


def audit_rejected(app, actor, args, code='invalid_params'):
  with app.db.tx() as c:
    if actor['kind'] == 'guest':
      app.guest_ceiling_now(c, actor)
    cid = _id(args.get('conversation_id')) if isinstance(args, dict) else None
    _audit(c, actor, cid, None, app.now(), 'rejected', code)


def _writable(c, cid):
  return _id(cid) and c.execute(
    """SELECT 1 FROM conversations cv
       JOIN conversation_members cm ON cm.conversation_id=cv.id
       JOIN principals p ON p.id=cm.principal_id AND p.kind='owner' AND p.status='admitted'
       WHERE cv.id=? AND (
         (cv.kind IN ('project','task') AND EXISTS
           (SELECT 1 FROM projects WHERE id=cv.project_id AND status!='archived'))
         OR (cv.kind='owner_agent' AND EXISTS
           (SELECT 1 FROM conversation_members m JOIN principals a ON a.id=m.principal_id
            WHERE m.conversation_id=cv.id AND a.kind='agent' AND a.status='admitted')))""", (cid,)).fetchone()


def live_writable(app, c, pid, cid):
  # No read-all fallback. _writable also requires a real Owner membership.
  if not _writable(c, cid) or not app._is_member(c, cid, pid):
    return False
  row = c.execute('SELECT kind,project_id FROM conversations WHERE id=?', (cid,)).fetchone()
  if row['kind'] == 'project':
    return bool(c.execute('SELECT 1 FROM project_members WHERE project_id=? AND principal_id=?',
                          (row['project_id'], pid)).fetchone())
  if row['kind'] == 'owner_agent':
    return c.execute('SELECT count(*) FROM conversation_members WHERE conversation_id=?', (cid,)).fetchone()[0] == 2
  return row['kind'] == 'task'


def expire(app, c, now):
  rows = c.execute("SELECT conversation_id FROM screen_drafts WHERE status='open' AND expires_at<=?",
                   (now,)).fetchall()
  if rows:
    c.execute("UPDATE screen_drafts SET status='expired', text='', updated_at=? WHERE status='open' AND expires_at<=?",
              (now, now))
    for row in rows:
      app.events.append(c, 'screen_draft', conversation_id=row[0])
  return len(rows)


def _dismiss(app, c, actor, cid, draft_id, now):
  c.execute("UPDATE screen_drafts SET status='dismissed',text='',updated_at=? WHERE id=?", (now, draft_id))
  _audit(c, actor, cid, draft_id, now, 'dismissed')
  app.events.append(c, 'screen_draft', conversation_id=cid)


def retire_for_revocation(app, c, pid, now):
  """Retire the author's proposals and proposals by others in the closing DM."""
  rows = c.execute(
    """SELECT d.id,d.conversation_id FROM screen_drafts d WHERE d.status='open'
       AND (d.author_id=? OR d.conversation_id IN (
         SELECT cv.id FROM conversations cv JOIN conversation_members cm ON cm.conversation_id=cv.id
         WHERE cv.kind='owner_agent' AND cm.principal_id=?))""", (pid, pid)).fetchall()
  if rows:
    owner = app.owner_principal()
    for row in rows:
      _dismiss(app, c, owner, row['conversation_id'], row['id'], now)


def _check(app, c, actor, cid, args):
  read_scope.check_mcp_credential(app, actor)
  agent = app._principal(c, actor['id'])
  if not agent or agent['kind'] != 'agent' or agent['status'] != 'admitted':
    raise ApiError(403, 'agent_only', 'An admitted agent is required.')
  if (not cid or set(args) - {'conversation_id', 'text', 'if_version', 'replace'}
      or type(args.get('replace', False)) is not bool
      or ('if_version' in args and not _id(args['if_version']))):
    raise ApiError(422, 'invalid_params', 'Expected conversation_id, text and optional if_version or replace.')
  if not (is_senator(agent) or app._is_member(c, cid, agent['id'])) or not _writable(c, cid):
    raise ApiError(403, 'draft_forbidden', 'This conversation does not accept proposals.')
  text = args.get('text')
  plain = text.replace('\ufeff', '').strip() if isinstance(text, str) else ''
  if not plain or plain.startswith('/') or '\x00' in text:
    raise ApiError(422, 'invalid_draft', 'Propose plain message text without a leading slash.')
  try:
    text.encode('utf-8')
  except UnicodeEncodeError:
    raise ApiError(422, 'invalid_draft', 'Invalid text encoding.') from None
  if len(text) > app.settings.max_message_chars:
    raise ApiError(413, 'body_too_long', 'Message is too long.')
  reject_secrets(text)
  return text


def propose(app, actor, args):
  """Commit expected refusals to the audit. Never include chat data in the receipt."""
  cid = _id(args.get('conversation_id'))
  error = draft_id = None
  retired = False
  with app.db.tx() as c:
    now = app.now()
    try:
      text = _check(app, c, actor, cid, args)
      old = c.execute("SELECT d.id,d.author_id,d.version,p.status FROM screen_drafts d "
                      "JOIN principals p ON p.id=d.author_id WHERE d.conversation_id=? "
                      "AND d.status='open' AND d.expires_at>?", (cid, now)).fetchone()
      if old and old['status'] != 'admitted':
        _dismiss(app, c, actor, cid, old['id'], now)
        retired = True
        old = None
      expected = args.get('if_version')
      if old:
        draft_id = old['id']
        if old['author_id'] != actor['id'] and not args.get('replace'):
          raise ApiError(409, 'conflict', 'Another proposal is open. Replacing it requires replace=true.')
        if old['author_id'] == actor['id'] and expected is None:
          raise ApiError(409, 'stale', 'Supply if_version to revise your open proposal.', version=old['version'])
      if expected is not None and (not old or old['version'] != expected):
        raise ApiError(409, 'stale', 'The proposal changed or is no longer open.')
    except ApiError as exc:
      error = exc
      _audit(c, actor, cid, draft_id, now, 'rejected', exc.code)
    else:
      expire(app, c, now)
      if old and old['author_id'] == actor['id']:
        version = old['version'] + 1
        c.execute('UPDATE screen_drafts SET version=?,text=?,updated_at=?,expires_at=? WHERE id=?',
                  (version, text, now, now + TTL, draft_id))
        outcome = 'revised'
      else:
        if old:
          c.execute("UPDATE screen_drafts SET status='dismissed',text='',updated_at=? WHERE id=?", (now, draft_id))
        version = 1
        draft_id = c.execute("INSERT INTO screen_drafts(conversation_id,author_id,text,status,created_at,updated_at,"
                             "expires_at) VALUES(?,?,?,'open',?,?,?)",
                             (cid, actor['id'], text, now, now, now + TTL)).lastrowid
        outcome = 'replaced' if old else 'created'
      _audit(c, actor, cid, draft_id, now, outcome)
      app.events.append(c, 'screen_draft', conversation_id=cid)
      # A later look or hand-over cannot retroactively authorize placement.
      placement = app.screen.placement_key(actor['id'])
  if not error or retired:
    app.events.notify()
  if error:
    raise error
  if placement is not None:
    app.screen.proposal(actor['id'], cid, draft_id, version, placement)
  return {'id': draft_id, 'conversation_id': cid, 'version': version, 'expires_at': now + TTL}


def current(app, cid):
  with app.db.read() as c:
    if not _writable(c, cid):
      return {'draft': None}
    row = c.execute("SELECT d.id,d.version,d.text,d.expires_at,p.id AS author_id,p.display_name,p.avatar "
                    "FROM screen_drafts d JOIN principals p ON p.id=d.author_id "
                    "WHERE d.conversation_id=? AND d.status='open' AND d.expires_at>? AND p.status='admitted'",
                    (cid, app.now())).fetchone()
    return {'draft': {**dict(row), 'avatar': loads(row['avatar'])} if row else None, 'server_time': app.now()}


def _open(c, cid, draft_id, version, now):
  row = c.execute("SELECT d.id,d.version,d.text FROM screen_drafts d JOIN principals p ON p.id=d.author_id "
                  "WHERE d.conversation_id=? AND d.id=? AND d.status='open' AND d.expires_at>? "
                  "AND p.status='admitted'", (_id(cid), _id(draft_id), now)).fetchone()
  if not row or (version is not None and _id(version) != row['version']) or not _writable(c, cid):
    raise ApiError(409, 'stale_draft', 'This proposal has changed or expired. Review your text before sending.')
  return row


def dismiss(app, owner, cid, data):
  with app.db.tx() as c:
    now = app.now()
    row = _open(c, cid, data.get('id'), _id(data.get('if_version')) or 0, now)
    _dismiss(app, c, owner, cid, row['id'], now)
  app.events.notify()
  return {'dismissed': True}


def credit(app, c, sender, message, draft_id, version, appended):
  if sender['kind'] != 'owner' or message.get('comment_thread_id') is not None:
    raise ApiError(403, 'owner_only', 'Only the Owner can send a proposal in the main chat.')
  cid, now = message['conversation_id'], app.now()
  row = _open(c, cid, draft_id, version, now)
  body = message['body'].strip()
  if not body or type(appended) is not bool:
    raise ApiError(422, 'invalid_draft', 'Draft attribution requires message text.')
  kind = 'drafted_with' if appended or body != row['text'].strip() else 'drafted_by'
  c.execute("UPDATE screen_drafts SET status='used',text='',updated_at=?,used_message_id=?,credit=? WHERE id=?",
            (now, message['id'], kind, row['id']))
  _audit(c, sender, cid, row['id'], now, 'used')
  app.events.append(c, 'screen_draft', conversation_id=cid)
