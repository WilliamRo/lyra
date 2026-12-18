"""Owner-issued guest invitations, assignments and account recovery."""

import sqlite3

from . import security
from .guest_tokens import GuestTokensMixin
from .guest_redact import for_viewer, guest_output
from .accounts import PASSWORD_MIN
from .db import loads
from .projects import HISTORY_SELECT, TASK_STATES, _entries
from .events import ApiError
from .progress import ASSIGNED_GUEST_CHATS, GUEST_CHATS
from .registry import HANDLE_RE, RESERVED_HANDLES
from .timeline import compute_timeline_metrics, load_gantt_timeline


# The same current grants govern avatar downloads, profile refreshes and principal events.
GUEST_VISIBLE_PEOPLE = """WITH granted AS (""" + GUEST_CHATS + """), visible(id) AS (
  SELECT id FROM principals WHERE kind='owner' OR id=?
  UNION SELECT p.id FROM principals p JOIN conversation_members cm ON cm.principal_id=p.id
    JOIN granted ON granted.id=cm.conversation_id WHERE p.kind='agent' AND p.status='admitted'
  UNION SELECT DISTINCT m.sender_id FROM messages m JOIN principals p ON p.id=m.sender_id
    WHERE p.kind IN ('guest', 'system') AND m.conversation_id IN (SELECT id FROM granted)
  UNION SELECT DISTINCT i2.guest_id FROM guest_invites i2
    JOIN users u2 ON u2.principal_id=i2.guest_id AND u2.role='guest' AND u2.status='active'
    JOIN principals p2 ON p2.id=i2.guest_id AND p2.status='admitted'
    JOIN granted g ON (
      EXISTS (SELECT 1 FROM guest_projects gp WHERE gp.invite_id=i2.id AND gp.project_id=g.project_id)
      OR (g.kind='task' AND EXISTS (SELECT 1 FROM guest_tasks gt WHERE gt.invite_id=i2.id AND gt.task_id=g.task_id)))
  UNION SELECT cm2.principal_id FROM conversation_members cm1
    JOIN conversations cv ON cv.id=cm1.conversation_id AND cv.kind IN ('human_dm','agent_guest')
    JOIN conversation_members cm2 ON cm2.conversation_id=cv.id
    WHERE cm1.principal_id=?) """

GUEST_CONVS = (
  'SELECT id FROM (' + GUEST_CHATS + ') '
  'UNION SELECT cv.id FROM conversations cv '
  'JOIN conversation_members cm ON cm.conversation_id=cv.id '
  "WHERE cv.kind IN ('human_dm','agent_guest') AND cm.principal_id=?"
)


def project_widget_chat(db, viewer, message):
  mask = for_viewer(db, viewer)
  if mask is None:
    return message
  sender = mask.project(message['sender'])
  return dict(message, sender=sender, body=mask.project(message['body'], authored=True))


def guest_chat_allowed(c, guest_id, cid):
  return c.execute('SELECT 1 FROM (' + GUEST_CHATS + ') WHERE id=?', (guest_id, cid)).fetchone() is not None


def guest_conv_allowed(c, guest_id, cid):
  if cid is None:
    return False
  return c.execute('SELECT 1 FROM (' + GUEST_CONVS + ') WHERE id=?',
                   (guest_id, guest_id, cid)).fetchone() is not None


def require_agent_guest_scope(c, agent, guest, *, existing=False):
  # A disabled account keeps its assignments. Reveal that status only to a shared sender.
  if not c.execute('SELECT 1 FROM (' + ASSIGNED_GUEST_CHATS + ') g JOIN conversation_members cm '
                   'ON cm.conversation_id=g.id WHERE cm.principal_id=? LIMIT 1',
                   (guest['id'], agent['id'])).fetchone():
    if existing:
      raise ApiError(403, 'no_shared_scope', 'no current shared project or task')
    raise ApiError(404, 'no_recipient', 'unknown recipient')
  if not is_active_human(c, guest):
    raise ApiError(409, 'recipient_not_admitted', 'recipient is revoked')


def guest_one_way():
  return ApiError(403, 'guest_dm_one_way', 'direct messaging is unavailable here')


def guest_can_message_agents(c, guest_id):
  row = c.execute('SELECT can_message_agents FROM guest_invites WHERE guest_id=?', (guest_id,)).fetchone()
  return bool(row and row['can_message_agents'] == 1)


def is_active_human(c, principal):
  if not principal or principal['status'] != 'admitted':
    return False
  if principal['kind'] == 'owner':
    return True
  if principal['kind'] == 'guest':
    return c.execute(
      "SELECT 1 FROM users WHERE principal_id=? AND role='guest' AND status='active'",
      (principal['id'],),
    ).fetchone() is not None
  return False


def can_see_person(c, viewer, person):
  if not viewer or not person or viewer['id'] == person['id']:
    return False
  if not is_active_human(c, viewer) or not is_active_human(c, person):
    return False
  if viewer['kind'] == 'owner':
    return person['kind'] == 'guest'
  if viewer['kind'] == 'guest':
    if person['kind'] == 'owner':
      return True
    if person['kind'] == 'guest':
      return c.execute(
        'SELECT 1 FROM (' + GUEST_CHATS + ') a JOIN (' + GUEST_CHATS + ') b ON a.id=b.id LIMIT 1',
        (viewer['id'], person['id']),
      ).fetchone() is not None
  return False


def human_dm_peer_status(c, viewer, peer):
  if not is_active_human(c, peer):
    return False, 'recipient_inactive'
  if viewer['kind'] == 'guest' and peer['kind'] == 'guest':
    if c.execute(
      'SELECT 1 FROM (' + GUEST_CHATS + ') a JOIN (' + GUEST_CHATS + ') b ON a.id=b.id LIMIT 1',
      (viewer['id'], peer['id']),
    ).fetchone() is None:
      return False, 'no_shared_scope'
  return True, None


def guest_person(person):
  if person is None:
    return None
  return {k: person[k] for k in ('id', 'display_name', 'handle', 'kind', 'avatar') if k in person}


class GuestsMixin(GuestTokensMixin):
  def _shared_scopes_map(self, c, viewer, peer_ids):
    peer_ids = list(dict.fromkeys(int(pid) for pid in peer_ids if pid is not None))
    out = {pid: [] for pid in peer_ids}
    if not peer_ids or viewer['kind'] not in ('owner', 'guest'):
      return out
    marks = ','.join('?' * len(peer_ids))
    rows = c.execute(
      'SELECT i.guest_id, cv.id AS cid, cv.kind, cv.project_id, cv.task_id, '
      'p.name AS project_name, t.title AS task_title '
      'FROM conversations cv '
      f'JOIN guest_invites i ON i.guest_id IN ({marks}) '
      "JOIN users u ON u.principal_id=i.guest_id AND u.role='guest' AND u.status='active' "
      "JOIN principals pr ON pr.id=i.guest_id AND pr.status='admitted' "
      'JOIN projects p ON p.id=cv.project_id '
      'LEFT JOIN tasks t ON t.id=cv.task_id '
      "WHERE cv.kind IN ('project', 'task') AND ("
      'EXISTS (SELECT 1 FROM guest_projects gp WHERE gp.invite_id=i.id AND gp.project_id=cv.project_id) '
      "OR (cv.kind='task' AND EXISTS (SELECT 1 FROM guest_tasks gt WHERE gt.invite_id=i.id AND gt.task_id=cv.task_id))) "
      'ORDER BY p.id, cv.kind, cv.task_id',
      tuple(peer_ids),
    ).fetchall()
    allowed_cids = None
    if viewer['kind'] == 'guest':
      allowed_cids = {r['id'] for r in c.execute(GUEST_CHATS, (viewer['id'],)).fetchall()}
    by_guest = {pid: [] for pid in peer_ids}
    for r in rows:
      if allowed_cids is not None and r['cid'] not in allowed_cids:
        continue
      by_guest[r['guest_id']].append(r)
    for pid, items in by_guest.items():
      proj_seen = {r['project_id'] for r in items if r['kind'] == 'project'}
      refs = []
      seen_cids = set()
      for r in items:
        if r['cid'] in seen_cids:
          continue
        if r['kind'] == 'project':
          seen_cids.add(r['cid'])
          refs.append({'kind': 'project', 'id': r['project_id'], 'title': r['project_name'],
                       'project_id': r['project_id'], 'conversation_id': r['cid']})
        elif r['project_id'] not in proj_seen:
          seen_cids.add(r['cid'])
          refs.append({'kind': 'task', 'id': r['task_id'], 'title': r['task_title'],
                       'project_id': r['project_id'], 'conversation_id': r['cid']})
      out[pid] = refs
    return out

  def people_for(self, viewer):
    if viewer['kind'] not in ('owner', 'guest'):
      raise ApiError(403, 'forbidden', 'agents cannot list human contacts')
    with self.db.read():        # Task #329: a read snapshot, not db.lock
      c = self.db.conn
      if viewer['kind'] == 'owner':
        rows = c.execute(
          "SELECT p.id, p.handle, p.display_name, p.kind, p.avatar FROM principals p "
          "JOIN users u ON u.principal_id=p.id AND u.role='guest' AND u.status='active' "
          "WHERE p.kind='guest' AND p.status='admitted' ORDER BY LOWER(p.display_name), p.id"
        ).fetchall()
        shared = self._shared_scopes_map(c, viewer, [r['id'] for r in rows])
        return [{'id': r['id'], 'handle': r['handle'], 'display_name': r['display_name'],
                 'avatar': loads(r['avatar']), 'kind': r['kind'], 'shared': shared.get(r['id'], [])}
                for r in rows]
      owner = self.owner_principal()
      rows = c.execute(
        "SELECT DISTINCT p.id, p.handle, p.display_name, p.kind, p.avatar FROM principals p "
        "JOIN users u ON u.principal_id=p.id AND u.role='guest' AND u.status='active' "
        'JOIN guest_invites i ON i.guest_id=p.id '
        'JOIN (' + GUEST_CHATS + ') g ON ('
        'EXISTS (SELECT 1 FROM guest_projects gp WHERE gp.invite_id=i.id AND gp.project_id=g.project_id) '
        "OR (g.kind='task' AND EXISTS (SELECT 1 FROM guest_tasks gt WHERE gt.invite_id=i.id AND gt.task_id=g.task_id))) "
        "WHERE p.kind='guest' AND p.status='admitted' AND p.id!=? ORDER BY LOWER(p.display_name), p.id",
        (viewer['id'], viewer['id']),
      ).fetchall()
      shared = self._shared_scopes_map(c, viewer, [r['id'] for r in rows])
      out = []
      if owner and owner['status'] == 'admitted':
        out.append({'id': owner['id'], 'handle': owner['handle'] or 'owner',
                    'display_name': owner['display_name'], 'avatar': loads(owner['avatar']),
                    'kind': 'owner', 'shared': []})
      for r in rows:
        out.append({'id': r['id'], 'handle': r['handle'], 'display_name': r['display_name'],
                    'avatar': loads(r['avatar']), 'kind': r['kind'], 'shared': shared.get(r['id'], [])})
      return out

  def _affected_guest_peers(self, c, guest_id):
    peers = set()
    for r in c.execute(
      "SELECT DISTINCT i.guest_id FROM guest_invites i "
      "JOIN users u ON u.principal_id=i.guest_id AND u.role='guest' AND u.status='active' "
      "JOIN principals p ON p.id=i.guest_id AND p.status='admitted' "
      'JOIN (' + GUEST_CHATS + ') g ON ('
      'EXISTS (SELECT 1 FROM guest_projects gp WHERE gp.invite_id=i.id AND gp.project_id=g.project_id) '
      "OR (g.kind='task' AND EXISTS (SELECT 1 FROM guest_tasks gt WHERE gt.invite_id=i.id AND gt.task_id=g.task_id))) "
      'WHERE i.guest_id != ?',
      (guest_id, guest_id),
    ).fetchall():
      peers.add(r['guest_id'])
    for r in c.execute(
      "SELECT cm2.principal_id FROM conversation_members cm1 "
      "JOIN conversations cv ON cv.id=cm1.conversation_id AND cv.kind='human_dm' "
      'JOIN conversation_members cm2 ON cm2.conversation_id=cv.id '
      "JOIN principals p ON p.id=cm2.principal_id AND p.kind='guest' "
      'WHERE cm1.principal_id=? AND cm2.principal_id!=?',
      (guest_id, guest_id),
    ).fetchall():
      peers.add(r['principal_id'])
    return peers

  @staticmethod
  def guest_can_message_agents(c, guest_id):
    return guest_can_message_agents(c, guest_id)

  @guest_output
  def guest_conversations(self, guest, *, conv_id=None, conv_ids=None):
    convs = self.conversations_for(guest, conv_id=conv_id, conv_ids=conv_ids)
    if not convs:
      return []
    with self.db.lock:
      can_call = self.guest_can_message_agents(self.db.conn, guest['id'])
    leads = ({r['id']: r['lead'] for r in self.db.all(
      'SELECT s.id, COALESCE(t.leader_principal_id, p.pm_principal_id) AS lead FROM (' + GUEST_CHATS + ') s '
      'JOIN projects p ON p.id=s.project_id LEFT JOIN tasks t ON t.id=s.task_id', (guest['id'],))}
      if can_call else {})
    for conv in convs:
      # Pinning is an owner-only workspace preference; guests never render a Pinned group.
      conv['pinned'] = False
      conv['pinned_at'] = None
      if conv['kind'] in ('human_dm', 'agent_guest'):
        conv['members'] = [guest_person(p) for p in conv['members']]
        conv['default_lead'] = None
        continue
      conv['members'] = [guest_person(p) for p in conv['members'] if p['status'] == 'admitted']
      conv['guests'] = [guest_person(p) for p in (conv.get('guests') or ())]
      conv['default_lead'] = (
        next((p for p in conv['members'] if p['kind'] == 'agent' and p['id'] == leads.get(conv['id'])), None)
        if can_call else None
      )
    return convs

  def guest_conversation(self, guest, conv_id):
    with self.db.lock:
      exists = self.db.one('SELECT id FROM conversations WHERE id=?', (conv_id,))
      if not exists:
        raise ApiError(404, 'no_conversation', 'unknown conversation')
      rows = self.guest_conversations(guest, conv_id=conv_id)
      if not rows:
        raise ApiError(403, 'not_member', 'you are not in this conversation')
      return rows[0]

  @guest_output
  def guest_board(self, guest):
    with self.db.lock:
      convs = self.guest_conversations(guest)
      groups = [c for c in convs if c['kind'] in ('project', 'task')]
      agents = {p['id']: p for group in groups for p in group['members'] if p['kind'] == 'agent'}
      owner = self.owner_principal()
      return {
        'viewer': {'role': 'guest', 'principal_id': guest['id'], 'handle': guest['handle'],
                   'display_name': guest['display_name'], 'avatar': loads(guest['avatar']),
                   'can_message_agents': self.guest_can_message_agents(self.db.conn, guest['id'])},
        'guest_faces': self.guest_faces(guest['id']),
        'owner': {'id': owner['id'], 'handle': owner['handle'] or 'owner', 'kind': 'owner',
                  'display_name': owner['display_name'], 'avatar': loads(owner['avatar'])},
        'agents': sorted(agents.values(), key=lambda p: (p['display_name'], p['id'])),
        'projects': self.guest_projects_view(guest, groups), 'conversations': convs,
        'settings': {'question_legacy_cutoff_id': self.settings.question_legacy_cutoff_id,
                     'max_attachment_bytes': self.settings.max_attachment_bytes,
                     'max_file_attachment_bytes': self.settings.max_file_attachment_bytes,
                     'max_attachments_per_message': self.settings.max_attachments_per_message},
        'hosts': [], 'pools': [], 'needs': [], 'server_storage': None, 'last_event_id': self.events.latest_id(),
      }

  @guest_output
  def guest_projects_view(self, guest, groups=None, *, project_id=None):
    with self.db.lock:
      if groups is None:
        groups = self.guest_conversations(guest)
      members = {g['id']: {p['id']: p for p in g['members']} for g in groups}
      rows = self.db.all('SELECT s.*, p.name,p.avatar,p.description AS project_description,p.status AS project_status,'
                         'p.pm_principal_id,t.kind AS task_kind,t.title,t.description,t.status,t.priority,t.blocked_reason,'
                         't.leader_principal_id,t.active_worker_principal_id,t.created_at,t.updated_at FROM (' + GUEST_CHATS + ') s '
                         'JOIN projects p ON p.id=s.project_id LEFT JOIN tasks t ON t.id=s.task_id '
                         + ('WHERE s.project_id=? ' if project_id is not None else '') + 'ORDER BY p.id,s.task_id',
                         (guest['id'], project_id) if project_id is not None else (guest['id'],))
      tids = [r['task_id'] for r in rows if r['task_id'] is not None]
      live = self.task_now({r['task_id']: r['id'] for r in rows if r['kind'] == 'task'}, guest=True)
      blocked = self._block_updates([r['task_id'] for r in rows if r['status'] == 'blocked'], shared_only=True)
      stats = self._batched("SELECT task_id,MAX(id) AS latest,COUNT(*) AS n FROM task_history "
                            "WHERE task_id IN ({marks}) AND COALESCE(visibility, 'shared')='shared' GROUP BY task_id", tids)
      counts = {r['task_id']: r['n'] for r in stats}
      latest = self._batched(HISTORY_SELECT + ' WHERE h.id IN ({marks})', [s['latest'] for s in stats])
      work_entries = _entries(self.db.conn, latest, attachments_root=self.settings.attachments_path)
      work = {entry['task_id']: entry for entry in work_entries}
      allowed_att = self._guest_allowed_attachments(self.db.conn, guest['id'], work_entries)
      conv_cache = {}
      assigned = {}
      for r in self._batched('SELECT task_id,principal_id FROM task_assignees WHERE task_id IN ({marks})', tids):
        assigned.setdefault(r['task_id'], set()).add(r['principal_id'])
      project_members = {}
      for m in self._batched('SELECT project_id,principal_id FROM project_members WHERE project_id IN ({marks})',
                             [r['project_id'] for r in rows if r['kind'] == 'project']):
        project_members.setdefault(m['project_id'], set()).add(m['principal_id'])
      projects = {}
      for r in rows:
        project = projects.setdefault(r['project_id'], {
          'id': r['project_id'], 'name': r['name'], 'avatar': loads(r['avatar']), 'access': 'task',
          'conversation_id': None, 'members': [], 'pm': None, 'tasks': [],
          'task_counts': dict.fromkeys(('total', *TASK_STATES), 0)})
        people = members[r['id']]
        if r['kind'] == 'project':
          project.update(access='project', conversation_id=r['id'], description=r['project_description'],
                         status=r['project_status'], pm=people.get(r['pm_principal_id']),
                         members=[p for p in people.values() if p['id'] in project_members.get(r['project_id'], ())])
          continue
        tid = r['task_id']
        update = blocked.get(tid)
        if r['task_kind'] == 'task':
          project['task_counts']['total'] += 1
          project['task_counts'][r['status']] += 1
        project['tasks'].append({
          'kind': r['task_kind'], 'priority': None if r['task_kind'] == 'thread' else r['priority'],
          'id': tid, 'project_id': r['project_id'], 'conversation_id': r['id'],
          **{k: r[k] for k in ('title', 'description', 'status', 'blocked_reason', 'created_at', 'updated_at')},
          'assignees': [p for p in people.values() if p['id'] in assigned.get(tid, ())],
          'leader': people.get(r['leader_principal_id']), 'active_worker': people.get(r['active_worker_principal_id']),
          'now': live.get(tid, []),
          'blocked_update': {'at': update['at'], 'actor': people.get((update['actor'] or {}).get('id'))} if update else None,
          'current_work': self._guest_entry(self.db.conn, guest['id'], work[tid], people, allowed_att, conv_cache)
          if tid in work else None, 'history_count': counts.get(tid, 0)})
      return list(projects.values())

  @staticmethod
  def _guest_allowed_attachments(c, guest_id, entries):
    aids = tuple(dict.fromkeys(
      aid for e in entries for aid in ((e.get('artifact_refs') or {}).get('attachment_ids') or ())
    ))
    if not aids:
      return set()
    rows = c.execute(
      f'SELECT ma.attachment_id, m.conversation_id FROM message_attachments ma '
      f'JOIN messages m ON m.id=ma.message_id WHERE ma.attachment_id IN ({",".join("?" * len(aids))})',
      aids,
    ).fetchall()
    conv_ok = {}
    allowed = set()
    for r in rows:
      cid = r['conversation_id']
      if cid not in conv_ok:
        conv_ok[cid] = guest_conv_allowed(c, guest_id, cid)
      if conv_ok[cid]:
        allowed.add(r['attachment_id'])
    return allowed

  def _guest_entry(self, c, guest_id, entry, people, allowed_attachments=None, conv_cache=None):
    def visible(person):
      return people.get(person['id']) if person else None
    if not entry.get('artifact_refs') and 'source_message_id' not in entry:
      return {
        **entry,
        'actor': visible(entry['actor']),
        'workers': [people[p['id']] for p in entry['workers'] if p['id'] in people],
        'handoff': {k: visible(p) for k, p in entry['handoff'].items()} if entry['handoff'] else None,
      }
    src_mid = entry.get('source_message_id')
    src_cid = entry.get('source_conversation_id')
    if src_mid is not None and src_cid is not None:
      if conv_cache is not None:
        if src_cid not in conv_cache:
          conv_cache[src_cid] = guest_conv_allowed(c, guest_id, src_cid)
        ok_src = conv_cache[src_cid]
      else:
        ok_src = guest_conv_allowed(c, guest_id, src_cid)
      if not ok_src:
        src_mid = None
        src_cid = None
    else:
      src_mid = None
      src_cid = None
    art = entry.get('artifact_refs')
    art_out = None
    if art:
      raw_aids = art.get('attachment_ids') or []
      if allowed_attachments is None:
        allowed_attachments = self._guest_allowed_attachments(c, guest_id, [entry])
      aids = [aid for aid in raw_aids if aid in allowed_attachments]
      if aids:
        art_out = {'commit': None, 'branch': None, 'tag': None, 'attachment_ids': aids}
        if 'attachments' in art:
          art_out['attachments'] = [a for a in art['attachments'] if a.get('id') in allowed_attachments]
    return {
      **entry,
      'actor': visible(entry['actor']),
      'workers': [people[p['id']] for p in entry['workers'] if p['id'] in people],
      'handoff': {k: visible(p) for k, p in entry['handoff'].items()} if entry['handoff'] else None,
      'source_message_id': src_mid,
      'source_conversation_id': src_cid,
      'artifact_refs': art_out,
    }

  @guest_output
  def guest_task_now(self, guest):
    chats = self.db.all('SELECT task_id,id FROM (' + GUEST_CHATS + ") WHERE kind='task'", (guest['id'],))
    return self.task_now({r['task_id']: r['id'] for r in chats}, guest=True)

  @guest_output
  def guest_activity_slice(self, guest):
    with self.db.lock:
      live = self.guest_task_now(guest)
      task_work = {str(tid): {'now': workers} for tid, workers in live.items() if workers}
      last_event_id = self.events.latest_id()
    return {'slice': 'activity', 'task_work': task_work, 'last_event_id': last_event_id}

  def _guest_task_people(self, c, conv_id):
    rows = c.execute(
      'SELECT p.id,p.handle,p.display_name,p.kind,p.avatar FROM conversation_members cm '
      "JOIN principals p ON p.id=cm.principal_id WHERE cm.conversation_id=? AND p.status='admitted'",
      (conv_id,),
    ).fetchall()
    return {p['id']: {**dict(p), 'avatar': loads(p['avatar'])} for p in rows}

  @guest_output
  def guest_task_history(self, guest, tid):
    with self.db.lock:
      c = self.db.conn
      group = c.execute('SELECT id FROM (' + GUEST_CHATS + ') WHERE task_id=?', (guest['id'], tid)).fetchone()
      if not group:
        raise ApiError(404, 'no_task', 'unknown task')
      people = self._guest_task_people(c, group['id'])
      rows = c.execute(
        HISTORY_SELECT + " WHERE h.task_id=? AND COALESCE(h.visibility, 'shared')='shared' ORDER BY h.id",
        (tid,),
      ).fetchall()
      entries = _entries(c, rows, attachments_root=self.settings.attachments_path)
      allowed_att = self._guest_allowed_attachments(c, guest['id'], entries)
      conv_cache = {}
      return {
        'task_id': tid,
        'history': [self._guest_entry(c, guest['id'], e, people, allowed_att, conv_cache) for e in entries],
      }

  @guest_output
  def guest_task_timeline(self, guest, tid):
    with self.db.lock:
      c = self.db.conn
      group = c.execute('SELECT id, project_id FROM (' + GUEST_CHATS + ') WHERE task_id=?', (guest['id'], tid)).fetchone()
      if not group:
        raise ApiError(404, 'no_task', 'unknown task')
      row = c.execute(
        'SELECT t.*, p.name AS project_name FROM tasks t JOIN projects p ON p.id=t.project_id WHERE t.id=?',
        (tid,),
      ).fetchone()
      if not row:
        raise ApiError(404, 'no_task', 'unknown task')
      people = self._guest_task_people(c, group['id'])
      rows = c.execute(
        HISTORY_SELECT + " WHERE h.task_id=? AND COALESCE(h.visibility, 'shared')='shared' ORDER BY h.id",
        (tid,),
      ).fetchall()
      raw_entries = _entries(c, rows, attachments_root=self.settings.attachments_path, structured=True)
      allowed_att = self._guest_allowed_attachments(c, guest['id'], raw_entries)
      conv_cache = {}
      entries = [self._guest_entry(c, guest['id'], e, people, allowed_att, conv_cache) for e in raw_entries]
      origin = None
      origin_id = row['origin_message_id']
      if origin_id is not None:
        raw_origin = self._origin_view(c, origin_id)
        if raw_origin and guest_conv_allowed(c, guest['id'], raw_origin['conversation_id']):
          actor = raw_origin['actor']
          if actor and not c.execute(
              GUEST_VISIBLE_PEOPLE + 'SELECT 1 FROM visible WHERE id=?',
              (guest['id'], guest['id'], guest['id'], actor['id'])).fetchone():
            actor = None
          origin = {
            'message_id': raw_origin['message_id'],
            'conversation_id': raw_origin['conversation_id'],
            'created_at': raw_origin['created_at'],
            'actor': guest_person(actor) if actor else None,
          }
        elif raw_origin:
          origin_id = None
          origin = {
            'message_id': None,
            'conversation_id': None,
            'created_at': raw_origin['created_at'],
            'actor': None,
          }
        else:
          origin_id = None
      task_meta = {
        'id': row['id'], 'project_id': row['project_id'], 'project_name': row['project_name'],
        'kind': row['kind'], 'title': row['title'], 'status': row['status'],
        'priority': None if row['kind'] == 'thread' else row['priority'],
        'conversation_id': group['id'], 'origin_message_id': origin_id,
        'blocked_reason': row['blocked_reason'],
        'created_at': row['created_at'], 'started_at': row['started_at'],
        'completed_at': row['completed_at'], 'updated_at': row['updated_at'],
      }
      now = self.now()
      metrics = compute_timeline_metrics(task_meta, origin, entries, now)
      vis_rows = c.execute(
        GUEST_VISIBLE_PEOPLE + 'SELECT id FROM visible',
        (guest['id'], guest['id'], guest['id']),
      ).fetchall()
      visible_ids = {r[0] for r in vis_rows}
      gantt = load_gantt_timeline(
        c, task_meta, origin, entries, metrics, now,
        conversation_id=group['id'],
        viewer_scope=f"guest:{guest['id']}",
        cache_ns=getattr(self.db, 'cache_token', None),
        person_transform=guest_person,
        visible_people_ids=visible_ids,
        allow_release_ref=False,
        allow_worker_meta=False,
      )
      return {
        'task': task_meta,
        'origin': origin,
        **metrics,
        'gantt': gantt,
        'entries': entries,
        'people': list(people.values()),
      }

  def guest_faces(self, viewer_id=None):
    query = "SELECT id,kind,display_name,handle,avatar FROM principals WHERE kind='guest'"
    params = ()
    if viewer_id is not None:
      query = GUEST_VISIBLE_PEOPLE + query + ' AND id IN (SELECT id FROM visible)'
      params = (viewer_id, viewer_id, viewer_id)
    return [{**dict(p), 'avatar': loads(p['avatar'])} for p in self.db.all(query, params)]

  def guest_event_visible(self, guest, event):
    payload = event['payload']
    kind = event['type']
    if kind == 'principal':
      if payload.get('action') not in (None, 'updated', 'admitted', 'revoked'):
        return False
      return self.db.one(GUEST_VISIBLE_PEOPLE + 'SELECT 1 FROM visible WHERE id=?',
                         (guest['id'], guest['id'], guest['id'], payload.get('id'))) is not None
    if kind == 'guest_scope':
      return payload.get('guest_id') == guest['id']
    if kind == 'question':
      from .questions import audience_allows      # local: questions imports this module
      if payload.get('op') == 'refresh':
        pid = payload.get('project_id')
        return pid is None or self.db.one('SELECT 1 FROM (' + GUEST_CHATS + ') WHERE project_id=?',
                                          (guest['id'], pid)) is not None
      return (guest_chat_allowed(self.db.conn, guest['id'], payload.get('conversation_id'))
              and audience_allows(payload.get('audience'), guest))
    if kind in ('message', 'reaction', 'conversation', 'comment', 'pin', 'widget', 'widget_action', 'widget_chat'):
      return guest_conv_allowed(self.db.conn, guest['id'], payload.get('conversation_id'))
    if kind in ('project', 'task_history') and payload.get('visibility') == 'internal':
      return False
    if kind == 'task_history' and payload.get('task_id') is None:
      return False
    if kind in ('project', 'task_history'):
      return self.db.one('SELECT 1 FROM (' + GUEST_CHATS + ') WHERE project_id=? '
                         'AND (task_id=? OR ? IS NULL)',
                         (guest['id'], payload.get('project_id'), payload.get('task_id'), payload.get('task_id'))) is not None
    return False

  @guest_output
  def guest_event_updates(self, guest, event):
    kind, data = event['type'], event['payload']
    if kind == 'favorite':
      if data.get('principal_id') == guest['id']:
        keys = ('principal_id', 'item_type', 'item_id', 'action', 'created_at')
        return [('favorite', {'type': 'favorite', **{k: data[k] for k in keys if k in data}})]
      return []
    if kind == 'principal' and data.get('action') == 'revoked':
      # Membership survives revocation. Invalidate only granted chats, including on replay.
      chats = self.db.all('SELECT granted.id FROM (' + GUEST_CHATS + ') granted '
                          'JOIN conversation_members cm ON cm.conversation_id=granted.id '
                          "JOIN principals p ON p.id=cm.principal_id WHERE p.id=? AND p.kind='agent' ORDER BY granted.id",
                          (guest['id'], data.get('id')))
      return [('conversation', {'type': 'conversation', 'conversation_id': chat['id']}) for chat in chats]
    if not self.guest_event_visible(guest, event):
      return []
    if kind == 'guest_scope':
      return [('workspace', {})]
    if kind == 'principal':
      return [('principal', {'id': data['id']})]
    fields = {'conversation': ('id', 'conversation_id', 'project_id', 'task_id'),
              'message': ('id', 'conversation_id', 'sender_id'), 'reaction': ('message_id', 'conversation_id'),
              'comment': ('op', 'thread_id', 'parent_message_id', 'conversation_id', 'dismissed', 'sender_id', 'message_id'),
              'widget': ('conversation_id', 'message_id', 'rev', 'ended', 'summary', 'bundle_sha256',
                         'acked_actions', 'rejected_actions'),
              'widget_chat': ('conversation_id', 'message_id', 'chat_id', 'sender', 'body', 'created_at'),
              'widget_action': ('conversation_id', 'message_id', 'action_message_id', 'action_id', 'status', 'rev'),
              'pin': ('action', 'conversation_id', 'message_id'),
              'project': ('id', 'project_id', 'task_id', 'action'), 'task_history': ('project_id', 'task_id'),
              'question': ('op', 'conversation_id', 'message_id', 'card_index', 'project_id')}
    safe = {k: data[k] for k in fields[kind] if k in data}
    if kind == 'widget_chat':
      safe = project_widget_chat(self.db, guest, safe)
    if kind == 'message':
      mid = data.get('id')
      safe['mentions_me'] = (
        mid is not None and
        self.db.one('SELECT 1 FROM message_mentions WHERE message_id=? AND principal_id=?',
                    (mid, guest['id'])) is not None
      )
    elif kind == 'comment':
      mid = data.get('message_id')
      safe['mentions_me'] = (
        mid is not None and
        self.db.one('SELECT 1 FROM message_mentions WHERE message_id=? AND principal_id=?',
                    (mid, guest['id'])) is not None
      )
    updates = [(kind, {'type': kind, **safe})]
    if kind == 'project' and data.get('action') == 'task_history' and data.get('task_id'):
      updates.append(('task_history', {'type': 'task_history', 'project_id': data['project_id'], 'task_id': data['task_id']}))
    return updates

  def guest_avatar(self, guest, name):
    with self.db.lock:
      if 'shell_session_hash' in guest.keys():
        self.guest_shell_session_now(self.db.conn, guest)
      elif 'guest_digest' in guest.keys():
        self.guest_ceiling_now(self.db.conn, guest)
      avatars = [{'avatar': r['avatar']} for r in self.db.all(
        GUEST_VISIBLE_PEOPLE +
        'SELECT avatar FROM principals WHERE id IN (SELECT id FROM visible) '
        'UNION ALL SELECT avatar FROM projects WHERE id IN (SELECT project_id FROM granted)',
        (guest['id'], guest['id'], guest['id']))]
    return self._read_scoped_avatar(avatars, name)

  def _guest_expiry(self, data):
    now = self.now()
    expires = data.get('expires_at', now + self.settings.invite_ttl_sec)
    if type(expires) not in (int, float) or not now < expires <= 253402300799:
      raise ApiError(422, 'bad_expiry', 'expiry must be a future timestamp')
    return expires

  def _guest_assignments(self, c, invite_id, data):
    for key, source, grants, column in (
        ('project_ids', 'projects', 'guest_projects', 'project_id'),
        ('task_ids', 'tasks', 'guest_tasks', 'task_id')):
      if key not in data:
        continue
      ids = data[key]
      if not isinstance(ids, list) or any(type(i) is not int or not 0 < i < 2**63 for i in ids):
        raise ApiError(422, 'bad_assignment', f'{key} requires a list of IDs')
      c.execute(f'DELETE FROM {grants} WHERE invite_id=?', (invite_id,))
      for ident in set(ids):
        if not c.execute(f'SELECT 1 FROM {source} WHERE id=?', (ident,)).fetchone():
          raise ApiError(422, 'bad_assignment', f'unknown {column}')
        c.execute(f'INSERT INTO {grants}(invite_id, {column}) VALUES (?,?)', (invite_id, ident))

  def _guest_permission(self, data):
    if 'can_message_agents' not in data:
      return None
    val = data['can_message_agents']
    if type(val) is not bool:
      raise ApiError(422, 'bad_permission', 'can_message_agents must be a boolean')
    return val

  def new_guest_invite(self, data):
    label = data.get('label', '')
    if not isinstance(label, str) or len(label.strip()) > 160:
      raise ApiError(422, 'bad_label', 'label must fit in 160 characters')
    can_message_agents = bool(self._guest_permission(data) or False)
    expires = self._guest_expiry(data)
    code = security.new_token('lyra-guest')
    with self.db.tx() as c:
      iid = c.execute(
        'INSERT INTO guest_invites(code_hash,label,created_at,expires_at,can_message_agents) VALUES (?,?,?,?,?)',
        (security.token_hash(code), label.strip(), self.now(), expires, int(can_message_agents)),
      ).lastrowid
      self._guest_assignments(c, iid, data)
    return {'invite_id': iid, 'code': code, 'expires_at': expires,
            'can_message_agents': can_message_agents}

  def cancel_guest_invite(self, invite_id):
    with self.db.tx() as c:
      updated = c.execute('UPDATE guest_invites SET expires_at=min(expires_at,?) '
                          'WHERE id=? AND guest_id IS NULL AND redeemed_at IS NULL',
                          (self.now(), invite_id))
      if not updated.rowcount:
        raise ApiError(404, 'no_unused_invite', 'unused invitation not found')
    return {'cancelled': True}

  def guest_accounts(self):
    with self.db.lock:
      rows = self.db.all(
        'SELECT i.id AS invite_id,i.label,i.created_at,i.expires_at,i.redeemed_at,i.guest_id,'
        'i.can_message_agents,u.username,u.status, '
        "CASE WHEN u.status='disabled' THEN p.revoked_at END AS disabled_at "
        'FROM guest_invites i LEFT JOIN users u ON u.principal_id=i.guest_id '
        'LEFT JOIN principals p ON p.id=i.guest_id ORDER BY i.id DESC')
      items = {
        r['invite_id']: {
          **dict(r),
          'can_message_agents': bool(r['can_message_agents']),
          'project_ids': [], 'task_ids': [],
        }
        for r in rows
      }
      for r in self.db.all('SELECT i.id, i.guest_id, t.ceiling, t.enabled, t.token_hash, '
                           't.token_hash IS NOT NULL AS present, t.token_prefix, t.rotated_at, t.last_used_at '
                           'FROM guest_invites i JOIN guest_tokens t ON t.principal_id=i.guest_id'):
        items[r['id']].update(api_ceiling=r['ceiling'], token_enabled=bool(r['enabled']), has_token=bool(r['present']),
                              token_prefix=r['token_prefix'], token_rotated_at=r['rotated_at'],
                              token_last_used_at=self.guest_last_used_at(r['guest_id'], r['last_used_at'], r['token_hash']))
      for table, column in (('guest_projects', 'project_id'), ('guest_tasks', 'task_id')):
        for r in self.db.all(f'SELECT invite_id,{column} FROM {table} ORDER BY invite_id,{column}'):
          items[r['invite_id']][column + 's'].append(r[column])
    return {'invites': [i for i in items.values() if i['guest_id'] is None],
            'guests': [i for i in items.values() if i['guest_id'] is not None]}

  # Owner-only. Do not reuse these projections in project members or guest views.
  _ACCOUNT_FROM = (
    " FROM guest_invites i JOIN users u ON u.principal_id=i.guest_id AND u.role='guest' "
    "JOIN principals p ON p.id=i.guest_id AND p.kind='guest' "
    "LEFT JOIN guest_shell_origins o ON o.principal_id=i.guest_id "
    "LEFT JOIN guest_tokens t ON t.principal_id=i.guest_id ")
  _ACCOUNT_FIELDS = (
    "SELECT i.id AS invite_id,i.guest_id,i.label,u.username,u.status,i.can_message_agents, "
    "CASE WHEN u.status='disabled' THEN p.revoked_at END AS disabled_at, "
    "o.origin AS trusted_origin,t.ceiling AS api_ceiling,t.token_hash IS NOT NULL AS has_token")
  _GRANT_COUNTS = (
    "(SELECT count(*) FROM guest_projects WHERE invite_id=i.id) AS project_count, "
    "(SELECT count(*) FROM guest_tasks WHERE invite_id=i.id) AS task_count")

  @staticmethod
  def _account_fields(row):
    return dict(row, can_message_agents=bool(row['can_message_agents']), has_token=bool(row['has_token']),
                has_trusted_origin=row['trusted_origin'] is not None)

  def guest_account_page(self, page, limit, status, q):
    if page is None or not 1 <= page < 2**31 or limit is None or not 1 <= limit <= 50:
      raise ApiError(422, 'bad_page', 'expected a positive page and a limit from 1 to 50')
    if status not in ('all', 'active', 'disabled') or len(q) > 160:
      raise ApiError(422, 'bad_filter', 'use all, active or disabled and up to 160 search characters')
    # Search counts feed both filters. The selected status controls only total and page rows.
    where = self._ACCOUNT_FROM + "WHERE (instr(lower(u.username), lower(?)) OR instr(lower(i.label), lower(?))) "
    args = (q.strip(), q.strip())
    with self.db.lock:
      c = self.db.conn
      counts = dict(c.execute('SELECT u.status,count(*)' + where + 'GROUP BY u.status', args))
      if status != 'all':
        where += 'AND u.status=? '
        args += (status,)
      rows = c.execute(self._ACCOUNT_FIELDS + ', ' + self._GRANT_COUNTS + where +
                       'ORDER BY i.id DESC LIMIT ? OFFSET ?', (*args, limit, (page - 1) * limit)).fetchall()
      sessions = self._shell_activity(c, {r['guest_id']: r['trusted_origin'] for r in rows})
      guests = [dict(self._account_fields(r), shell_session_count=sessions[r['guest_id']]['active_count'])
                for r in rows]
      invites = [dict(r, can_message_agents=bool(r['can_message_agents'])) for r in c.execute(
        'SELECT i.id AS invite_id,i.label,i.created_at,i.expires_at,i.can_message_agents,' +
        self._GRANT_COUNTS + ' FROM guest_invites i WHERE i.guest_id IS NULL AND i.redeemed_at IS NULL '
        'AND i.expires_at>? ORDER BY i.id DESC', (self.now(),))]
    return {'guests': guests, 'invites': invites, 'page': page, 'limit': limit,
            'total': sum(counts.values()) if status == 'all' else counts.get(status, 0),
            'active_count': counts.get('active', 0), 'disabled_count': counts.get('disabled', 0),
            'env_trusted_origins': sorted(self._env_origins)}

  def guest_account_detail(self, gid):
    with self.db.lock:
      c = self.db.conn
      row = c.execute(
        self._ACCOUNT_FIELDS + ', i.created_at,i.expires_at,i.redeemed_at,t.enabled AS token_enabled,'
        't.token_prefix,t.rotated_at AS token_rotated_at,t.last_used_at AS token_last_used_at' +
        self._ACCOUNT_FROM + 'WHERE i.guest_id=?', (gid,)).fetchone()
      if not row:
        raise ApiError(404, 'no_guest', 'unknown guest')
      item = self._account_fields(row)
      item['token_enabled'] = bool(row['token_enabled'])
      digest = c.execute('SELECT token_hash FROM guest_tokens WHERE principal_id=?', (gid,)).fetchone()
      item['token_last_used_at'] = self.guest_last_used_at(gid, row['token_last_used_at'], digest[0] if digest else None)
      item['shell_sessions'] = self._shell_activity(c, {gid: row['trusted_origin']})[gid]
      for table, col in (('guest_projects', 'project_id'), ('guest_tasks', 'task_id')):
        item[col + 's'] = [r[0] for r in c.execute(
          f'SELECT {col} FROM {table} WHERE invite_id=? ORDER BY {col}', (row['invite_id'],))]
      return item

  def _cancel_unclaimed_guest_deliveries(self, c, guest_id, now):
    mids = [r[0] for r in c.execute(
      "SELECT DISTINCT md.message_id FROM message_deliveries md "
      "JOIN messages m ON m.id=md.message_id "
      "WHERE m.sender_id=? AND md.state='waiting' AND md.lease_id IS NULL "
      "ORDER BY md.message_id",
      (guest_id,),
    ).fetchall()]
    if not mids:
      return
    c.execute(
      "DELETE FROM message_deliveries WHERE state='waiting' AND lease_id IS NULL "
      "AND message_id IN (SELECT id FROM messages WHERE sender_id=?)",
      (guest_id,),
    )
    for mid in mids:
      rem = c.execute('SELECT 1 FROM message_deliveries WHERE message_id=? LIMIT 1', (mid,)).fetchone()
      if rem:
        self._sync_group_message_state(c, mid, now)
        continue
      cur = c.execute('SELECT conversation_id, comment_thread_id FROM messages WHERE id=?', (mid,)).fetchone()
      if not cur:
        continue
      c.execute(
        "UPDATE messages SET state='delivered', state_reason=NULL, delivered_at=COALESCE(delivered_at, ?) "
        "WHERE id=?",
        (now, mid),
      )
      self.events.append(
        c, 'message_state', id=mid, state='delivered', reason=None,
        conversation_id=cur['conversation_id'], recipient_ids=[],
        **self._comment_ev_meta(c, cur['comment_thread_id']),
      )

  def change_guest_assignments(self, guest_id, data):
    perm = self._guest_permission(data)
    revoked = None
    transaction = self.guest_origin_transaction if 'trusted_origin' in data else self.db.tx
    with transaction() as c:
      row = c.execute('SELECT id, can_message_agents FROM guest_invites WHERE guest_id=?', (guest_id,)).fetchone()
      if not row:
        raise ApiError(404, 'no_guest', 'unknown guest')
      if 'trusted_origin' in data:
        revoked = self._set_guest_origin(c, guest_id, data['trusted_origin'])
      scope_changed = ('project_ids' in data) or ('task_ids' in data)
      before = self._affected_guest_peers(c, guest_id) if scope_changed else set()
      if 'api_ceiling' in data:
        self._guest_ceiling(c, guest_id, data['api_ceiling'], self.owner_principal()['id'])
      if perm is not None:
        prev = bool(row['can_message_agents'])
        if perm != prev:
          c.execute('UPDATE guest_invites SET can_message_agents=? WHERE id=?', (int(perm), row['id']))
          if prev and not perm:
            self._cancel_unclaimed_guest_deliveries(c, guest_id, self.now())
      self._guest_assignments(c, row['id'], data)
      if scope_changed:
        c.execute('DELETE FROM widget_private_states WHERE principal_id=? AND message_id IN '
                  '(SELECT id FROM messages WHERE conversation_id NOT IN (' + GUEST_CONVS + '))',
                  (guest_id, guest_id, guest_id))
      after = self._affected_guest_peers(c, guest_id) if scope_changed else set()
      targets = sorted({guest_id} | before | after) if scope_changed else [guest_id]
      for gid in targets:
        self.events.append(c, 'guest_scope', guest_id=gid)
    self._clear_shell_touches(revoked)
    self.events.notify()
    if revoked is not None or 'api_ceiling' in data:
      self.events.notify_sessions()
    return {'updated': True}

  def new_guest_reset(self, guest_id, data):
    expires = self._guest_expiry(data)
    code = security.new_token('lyra-reset')
    with self.db.tx() as c:
      u = c.execute("SELECT id FROM users WHERE principal_id=? AND role='guest' AND status='active'",
                    (guest_id,)).fetchone()
      if not u:
        raise ApiError(404, 'no_guest', 'unknown active guest')
      c.execute('INSERT INTO guest_reset_codes(user_id,code_hash,expires_at) VALUES (?,?,?) '
                'ON CONFLICT(user_id) DO UPDATE SET code_hash=excluded.code_hash, expires_at=excluded.expires_at',
                (u['id'], security.token_hash(code), expires))
    return {'code': code, 'expires_at': expires}

  def disable_guest(self, guest_id):
    with self.guest_origin_transaction() as c:
      u = c.execute("SELECT id FROM users WHERE principal_id=? AND role='guest'", (guest_id,)).fetchone()
      if not u:
        raise ApiError(404, 'no_guest', 'unknown guest')
      before = self._affected_guest_peers(c, guest_id)
      self._clear_guest_token(c, guest_id, self.owner_principal()['id'])
      c.execute("UPDATE users SET status='disabled' WHERE id=?", (u['id'],))
      c.execute("UPDATE principals SET status='revoked',revoked_at=COALESCE(revoked_at,?) WHERE id=?",
                (self.now(), guest_id))
      hashes = [r[0] for r in c.execute('SELECT id_hash FROM web_sessions WHERE user_id=?', (u['id'],)).fetchall()]
      c.execute('DELETE FROM web_sessions WHERE user_id=?', (u['id'],))
      c.execute('DELETE FROM guest_reset_codes WHERE user_id=?', (u['id'],))
      for gid in sorted({guest_id} | before):
        self.events.append(c, 'guest_scope', guest_id=gid)
    self._clear_shell_touches(hashes)
    self.events.notify()
    self.events.notify_sessions()       # Task #259 B: open streams re-check the session now
    return {'disabled': True}

  def enable_guest(self, guest_id):
    with self.guest_origin_transaction() as c:
      guest = c.execute("SELECT u.id,u.status,p.handle FROM users u JOIN principals p ON p.id=u.principal_id "
                        "WHERE u.principal_id=? AND u.role='guest'", (guest_id,)).fetchone()
      if not guest:
        raise ApiError(404, 'no_guest', 'unknown guest')
      if guest['status'] == 'active':
        return {'enabled': True}
      conflict = ApiError(409, 'handle_taken', 'the guest handle is already in use')
      if c.execute("SELECT 1 FROM principals WHERE handle=? COLLATE NOCASE AND status='admitted' AND id!=?",
                   (guest['handle'], guest_id)).fetchone():
        raise conflict
      try:
        c.execute("UPDATE principals SET status='admitted',revoked_at=NULL WHERE id=?", (guest_id,))
      except sqlite3.IntegrityError as exc:
        raise conflict from exc
      c.execute("UPDATE users SET status='active' WHERE id=?", (guest['id'],))
      after = self._affected_guest_peers(c, guest_id)
      for gid in sorted({guest_id} | after):
        self.events.append(c, 'guest_scope', guest_id=gid)
    self.events.notify()
    return {'enabled': True}

  def redeem_guest_code(self, data, client_ip, reset=False):
    keys = [f'guest-code-ip:{client_ip}']
    wait = self.throttle.retry_after(keys)
    if wait:
      raise ApiError(429, 'too_many_attempts', 'try again later', retry_after=wait)
    code = data.get('code')
    digest = security.token_hash(code) if isinstance(code, str) else ''
    if reset:
      query = ("SELECT u.id,u.principal_id,u.username FROM guest_reset_codes r JOIN users u ON u.id=r.user_id "
               "WHERE r.code_hash=? AND r.expires_at>? AND u.role='guest' AND u.status='active'")
    else:
      query = 'SELECT id FROM guest_invites WHERE code_hash=? AND expires_at>? AND redeemed_at IS NULL'

    def invalid_code():
      self.throttle.fail(keys)
      return ApiError(400, 'invalid_code', 'invalid or expired code')

    if not self.db.one(query, (digest, self.now())):
      raise invalid_code()
    password = data.get('password')
    if not isinstance(password, str) or not PASSWORD_MIN <= len(password) <= 1024:
      raise ApiError(422, 'weak_password', f'password must be {PASSWORD_MIN} to 1024 characters')
    username = data.get('username')
    if not reset:
      username = username.strip().lower() if isinstance(username, str) else ''
      if not HANDLE_RE.fullmatch(username) or username in RESERVED_HANDLES:
        raise ApiError(422, 'bad_username', 'choose an available agent-style handle')
    password_hash = security.hash_password(password)
    cleared_hashes = []
    with self.db.tx() as c:
      now = self.now()
      row = c.execute(query, (digest, now)).fetchone()
      if not row:
        raise invalid_code()
      if reset:
        c.execute('UPDATE users SET password_hash=? WHERE id=?', (password_hash, row['id']))
        c.execute('DELETE FROM guest_reset_codes WHERE user_id=?', (row['id'],))
        cleared_hashes = [r[0] for r in c.execute(
          'SELECT id_hash FROM web_sessions WHERE user_id=?', (row['id'],)).fetchall()]
        c.execute('DELETE FROM web_sessions WHERE user_id=?', (row['id'],))
        self.events.append(c, 'guest_scope', guest_id=row['principal_id'])
        self.throttle.clear('guest-u:' + row['username'].lower())
      else:
        if (c.execute('SELECT 1 FROM users WHERE username=? COLLATE NOCASE', (username,)).fetchone()
            or c.execute('SELECT 1 FROM principals WHERE handle=? COLLATE NOCASE', (username,)).fetchone()):
          raise ApiError(409, 'username_taken', 'choose another username')
        pid = c.execute("INSERT INTO principals(kind,handle,display_name,status,created_at,admitted_at) "
                        "VALUES ('guest',?,?,'admitted',?,?)", (username, username, now, now)).lastrowid
        uid = c.execute("INSERT INTO users(username,password_hash,role,status,principal_id,created_at) "
                        "VALUES (?,?,'guest','active',?,?)", (username, password_hash, pid, now)).lastrowid
        c.execute('INSERT INTO guest_tokens(principal_id,updated_at) VALUES (?,?)', (pid, now))
        c.execute('UPDATE guest_invites SET guest_id=?,redeemed_at=? WHERE id=?', (pid, now, row['id']))
        self.events.append(c, 'principal', id=pid, action='admitted')
        for gid in sorted(self._affected_guest_peers(c, pid)):
          self.events.append(c, 'guest_scope', guest_id=gid)
        user = c.execute('SELECT * FROM users WHERE id=?', (uid,)).fetchone()
        session = self._issue_session(c, user, bool(data.get('remember')))
    self.events.notify()
    if reset:
      self._clear_shell_touches(cleared_hashes)
      # Task #259 B: the reset signed this guest out everywhere; open streams re-check the session now.
      self.events.notify_sessions()
      return {'reset': True}
    return session
