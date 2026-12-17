"""Compact browser snapshots built only from the caller's existing scoped views."""

import hashlib
import json


TASK_FIELDS = (
  'id', 'kind', 'project_id', 'title', 'status', 'priority', 'conversation_id',
  'version', 'created_at', 'updated_at', 'started_at', 'completed_at',
  'status_changed_at', 'blocked_reason', 'history_count',
  'watchdog',             # Task #260: present only for the Owner, a Consul or the project PM (projects.py)
  'ci',                   # Task #262: the newest fast-CI run; absent when the task has none, and never for guests
)
PERSON_FIELDS = ('id', 'handle', 'display_name', 'kind', 'status', 'role', 'avatar')


def json_bytes(value, *, sort_keys=False):
  return json.dumps(value, ensure_ascii=False, separators=(',', ':'), sort_keys=sort_keys).encode('utf-8')


class CompactSnapshot:
  def __init__(self):
    self.principals = {}
    self.model_catalogs = {}

  def person_id(self, person):
    if person is None:
      return None
    pid = person['id']
    existing = self.principals.get(pid)
    if existing is None:
      self.principals[pid] = {key: person[key] for key in PERSON_FIELDS if key in person}
    else:
      before = len(existing)
      existing.update((key, person[key]) for key in PERSON_FIELDS if key in person)
      if len(existing) != before:
        self.principals[pid] = {key: existing[key] for key in PERSON_FIELDS if key in existing}
    return pid

  def conversation(self, conv):
    row = dict(conv)
    for key, target in (('members', 'member_ids'), ('guests', 'guest_ids')):
      if key in row:
        row[target] = [self.person_id(p) for p in row.pop(key)]
    if 'default_lead' in row:
      row['default_lead_id'] = self.person_id(row.pop('default_lead'))
    return row

  def compact_presence(self, presence):
    catalog = presence and presence.get('model_catalog')
    if catalog is None or not presence:
      return presence
    definition = {key: value for key, value in catalog.items() if key != 'updated_at'}
    key = hashlib.sha256(json_bytes(definition, sort_keys=True)).hexdigest()
    self.model_catalogs.setdefault(key, definition)
    return {
      **{name: value for name, value in presence.items() if name != 'model_catalog'},
      'model_catalog_id': key, 'model_catalog_updated_at': catalog.get('updated_at'),
    }

  def compact_now(self, now_list):
    return [{**{k: v for k, v in w.items() if k != 'agent'}, 'agent_id': self.person_id(w['agent'])}
            for w in (now_list or ())]

  def agent(self, agent):
    self.person_id(agent)
    presence = self.compact_presence(agent.get('presence'))
    if presence is agent.get('presence'):
      return agent
    return {**agent, 'presence': presence}

  def task(self, task):
    row = {key: task[key] for key in TASK_FIELDS if key in task}
    for key in ('leader', 'active_worker'):
      row[key + '_id'] = self.person_id(task.get(key))
    row['assignee_ids'] = [self.person_id(p) for p in task['assignees']]
    row['now'] = self.compact_now(task.get('now', ()))
    blocked = task.get('blocked_update')
    row['blocked_update'] = {'at': blocked['at'], 'actor_id': self.person_id(blocked['actor'])} if blocked else None
    # The chat strip and sort order use this preview. History detail and attachments are loaded on demand.
    work = task.get('current_work')
    if work:
      row['work_preview'] = {
        **{key: work[key] for key in ('id', 'created_at', 'kind')},
        'summary': work['summary'], 'actor_id': self.person_id(work['actor']),
      }
    return row

  def project(self, project):
    return {
      **{key: value for key, value in project.items() if key not in ('pm', 'members', 'tasks')},
      'pm_id': self.person_id(project.get('pm')),
      'member_ids': [self.person_id(p) for p in project['members']],
      'tasks': [self.task(task) for task in project['tasks']],
    }

  def board(self, board):
    result = {key: value for key, value in board.items() if key not in (
      'now', 'agents', 'people', 'senators', 'consuls', 'consul', 'projects', 'conversations',
    )}
    result['agents'] = [self.agent(a) for a in board['agents']]
    if board.get('owner'):
      self.person_id(board['owner'])
    result['contacts'] = [{'id': self.person_id(p), 'shared': p.get('shared', [])} for p in board['people']]
    # Full board agent rows are canonical for both role lists; keep the consul seating order.
    for key in ('senators', 'consuls'):
      if key in board:
        result[key[:-1] + '_ids'] = [p['id'] for p in board[key]]
    result['projects'] = [self.project(project) for project in board['projects']]
    return result

  def board_slice(self, payload):
    result = dict(payload)
    task_work = payload.get('task_work') or {}
    result['task_work'] = {
      tid: {'now': self.compact_now(entry.get('now'))}
      for tid, entry in task_work.items()
    }
    if payload.get('slice') == 'presence' and 'agents' in payload:
      result['agents'] = {
        aid: {**entry, 'presence': self.compact_presence(entry.get('presence'))}
        for aid, entry in payload['agents'].items()
      }
      result['model_catalogs'] = self.model_catalogs
    result['principals'] = self.principals
    return result
