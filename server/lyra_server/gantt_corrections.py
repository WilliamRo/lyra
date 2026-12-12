"""Append-only changes to a delivery turn's Gantt classification. No change to the underlying activity."""

import hashlib
import json
import re

from .ci import scrub_text
from .events import ApiError

LANES = ('spec', 'build', 'rework', 'review', 'qa', 'blocked', 'coordination')
SNAPSHOT = ('actor_id', 'from_mid', 'to_mid', 'start', 'end')
PUBLIC = ('id', 'action', 'original_lane', 'from_lane', 'to_lane', 'supersedes_id', 'created_at', 'reason',
          'from_mid', 'to_mid', 'start', 'end')


def _view(row):
  view = {**{key: row[key] for key in PUBLIC}, 'span_ref': f"d:{row['target_id']}",
          'self_correction': row['actor_id'] == row['corrected_by']}
  if row['evidence_message_id'] is not None:
    view['evidence_message_id'] = row['evidence_message_id']
  return view


def classification(turn):
  return 'rework' if turn.get('raw_stage') == 'rework' else turn['lane']


def matches(turn, row):
  return (not turn['live'] and turn['lane'] != 'release'
          and all(turn[k] == row[k] for k in SNAPSHOT))


def apply_corrections(turns, rows, person, details):
  """Overlay the newest link before merging. An unmatched snapshot must never retarget another turn."""
  latest = {r['target_id']: r for r in rows}
  last_reverse = {r['target_id']: r['id'] for r in rows if r['action'] == 'reverse'}
  found = set()
  moved = 0
  audit = []
  marks = {}
  for turn in turns:
    did = turn.get('delivery_id')
    if not did or turn['live'] or turn['lane'] == 'release':
      continue
    row = latest.get(did)
    if row and matches(turn, row):
      found.add(did)
      if row['action'] == 'reclassify':
        turn['lane'] = 'build' if row['to_lane'] == 'rework' else row['to_lane']
        turn['raw_stage'] = row['to_lane']
        turn['correction'] = marks[did] = {'corrected': True}
        moved += int(row['original_lane'] == 'coordination' and turn['lane'] != 'coordination')
    if details:
      turn['turns'] = [{'span_ref': f'd:{did}', 'from_mid': turn['from_mid'], 'to_mid': turn['to_mid'],
                        'lane': classification(turn), 'latest_correction_id': row['id'] if row else None}]
  if details:
    for row in rows:
      did = row['target_id']
      last = latest[did]
      if did not in found:
        state = 'not_found'
      elif row['id'] <= last_reverse.get(did, 0):
        state = 'reversed'
      elif last['id'] == row['id']:
        state = 'active'
      else:
        state = 'superseded'
      item = {**_view(row), 'actor': person(row['actor_id']), 'corrected_by': person(row['corrected_by']), 'state': state}
      audit.append(item)
      if state == 'active':
        marks[did].update({k: item[k] for k in ('id', 'original_lane', 'from_lane', 'to_lane', 'corrected_by',
                                               'created_at', 'reason', 'self_correction')})
  return audit, moved


def _validate(data):
  from .timeline import validate_idempotency_key

  fields = {'action', 'span_ref', 'expected_correction_id', 'expected_from_lane', 'reason',
            'evidence_message_id', 'idempotency_key'}
  if not isinstance(data, dict) or data.get('action') not in ('reclassify', 'reverse'):
    raise ApiError(422, 'bad_action', 'choose reclassify or reverse')
  if data['action'] == 'reclassify':
    fields.add('to_lane')
    if data.get('to_lane') not in LANES:
      raise ApiError(422, 'bad_lane', 'invalid destination lane')
  if data.keys() - fields:
    raise ApiError(422, 'bad_correction', 'only one turn and its classification may be corrected')
  ref = data.get('span_ref')
  if not isinstance(ref, str) or not re.fullmatch(r'(d|reply):[1-9][0-9]{0,18}', ref) or int(ref.split(':')[1]) >= 2**63:
    raise ApiError(422, 'bad_span_ref', 'use d:<delivery id> or reply:<message id>')
  expected = data.get('expected_correction_id')
  if 'expected_correction_id' not in data or (expected is not None and (type(expected) is not int or not 0 < expected < 2**63)):
    raise ApiError(422, 'bad_expected_correction_id', 'specify the latest correction id or null')
  if data['action'] == 'reverse' and expected is None:
    raise ApiError(422, 'bad_expected_correction_id', 'a reversal must reference the correction it reverses')
  if data.get('expected_from_lane') not in LANES:
    raise ApiError(422, 'bad_expected_from_lane', 'specify the current classification')
  raw = data.get('reason')
  reason = scrub_text(raw, 500)
  if not reason or len(raw) > 500 or re.search(r'[\ud800-\udfff]', reason):
    raise ApiError(422, 'bad_reason', 'a reason of 1 to 500 characters is required')
  if data['action'] == 'reclassify' and data.get('evidence_message_id') is None:
    raise ApiError(422, 'bad_evidence_message_id', 'supporting evidence is required')
  key = validate_idempotency_key(data.get('idempotency_key'))
  if not key:
    raise ApiError(422, 'bad_idempotency_key', 'idempotency_key is required')
  return key, reason


def _resolve(c, cid, turns, ref):
  kind, value = ref.split(':')
  target = int(value)
  if kind == 'reply':
    found = [t for t in turns if t.get('delivery_id') and t['to_mid'] == target and t['to_mid'] != t['from_mid']]
    if not found and not c.execute(
        'SELECT 1 FROM messages WHERE id=? AND conversation_id=? AND comment_thread_id IS NULL', (target, cid)
    ).fetchone():
      raise ApiError(422, 'not_correctable', 'reply must be a top-level message of this task')
    if len(found) != 1:
      raise ApiError(409, 'reply_not_unique', 'reply must identify exactly one delivery in this task')
  else:
    found = [t for t in turns if t.get('delivery_id') == target]
  if len(found) != 1 or found[0]['live'] or found[0]['lane'] == 'release':
    raise ApiError(422, 'not_correctable', 'expected a finished task delivery outside Release')
  return found[0]


def correct_gantt(app, actor, admin, tid, data):
  """Serialize authorization, replay check, canonical turn resolution, compare-and-append and the refresh event."""
  from .timeline import validate_message_ref

  with app.db.tx() as c:
    caller = c.execute('SELECT * FROM principals WHERE id=?', (actor['id'],)).fetchone()
    if not caller or caller['status'] != 'admitted':
      raise ApiError(401, 'not_admitted')
    project = c.execute('SELECT p.id, p.pm_principal_id FROM projects p JOIN tasks t ON t.project_id=p.id '
                        'WHERE t.id=?', (tid,)).fetchone()
    if not project:
      raise ApiError(404, 'no_task')
    if not ((admin and caller['kind'] == 'owner') or
            (caller['kind'] == 'agent' and (caller['role'] == 'consul' or project['pm_principal_id'] == caller['id']))):
      raise ApiError(403, 'correction_forbidden', 'only the Owner, a Consul or this project manager may correct a turn')
    key, reason = _validate(data)
    canonical = json.dumps([caller['id'], tid, {**data, 'idempotency_key': key}], sort_keys=True, separators=(',', ':'))
    digest = hashlib.sha256(canonical.encode()).hexdigest()
    prior = c.execute('SELECT * FROM task_gantt_corrections WHERE task_id=? AND idempotency_key=?', (tid, key)).fetchone()
    if prior and prior['request_hash'] != digest:
      raise ApiError(409, 'idempotency_conflict', 'that key already identifies another correction')
    evidence = validate_message_ref(c, app, dict(caller), admin, data.get('evidence_message_id'),
                                    'evidence_message_id', task_id=tid)
    if prior:
      return {'idempotent': True, 'correction': _view(prior)}

    # Always resolve against the unfiltered facts, even when a viewer lacks access to CI or internal history.
    turns = []
    timeline = app.task_timeline(tid, _turns=turns)
    gantt = timeline['gantt']
    turn = _resolve(c, timeline['task']['conversation_id'], turns, data['span_ref'])
    did = turn['delivery_id']
    last = c.execute('SELECT * FROM task_gantt_corrections WHERE task_id=? AND target_id=? ORDER BY id DESC LIMIT 1',
                     (tid, did)).fetchone()
    computed = classification(turn)
    current = last['to_lane'] if last and last['action'] == 'reclassify' else computed
    last_id = last['id'] if last else None
    if last and not matches(turn, last):
      raise ApiError(409, 'turn_not_found', 'the recorded turn no longer matches the activity')
    if data['action'] == 'reverse' and not last:
      raise ApiError(409, 'not_corrected')
    if last_id != data['expected_correction_id'] or current != data['expected_from_lane']:
      raise ApiError(409, 'stale_correction_state', 'reload the timeline before correcting',
                     current_lane=current, current_correction_id=last_id)
    original = last['original_lane'] if last else current
    if data['action'] == 'reverse':
      if last['action'] == 'reverse':
        raise ApiError(409, 'already_reversed')
      target = computed
    else:
      target = data['to_lane']
      if target == current:
        raise ApiError(422, 'noop_classification')
      if last and target == original:
        raise ApiError(422, 'use_reverse')
      if target == 'qa' and gantt['view']['template'] != 'software':
        raise ApiError(422, 'bad_lane', 'qa needs a software task')

    cid = c.execute(
      'INSERT INTO task_gantt_corrections(task_id, target_kind, target_id, actor_id, from_mid, to_mid, start, end, '
      'original_lane, original_source, original_ref, from_lane, to_lane, action, supersedes_id, corrected_by, '
      'created_at, reason, evidence_message_id, idempotency_key, request_hash) '
      "VALUES(?, 'delivery', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
      (tid, did, *(turn[k] for k in SNAPSHOT), original, last['original_source'] if last else turn['source'],
       last['original_ref'] if last else turn['ref'], current, target, data['action'], last_id, caller['id'],
       app.now(), reason, evidence, key, digest),
    ).lastrowid
    app.events.append(c, 'project', id=project['id'], project_id=project['id'], task_id=tid, action='gantt_correction')
    row = c.execute('SELECT * FROM task_gantt_corrections WHERE id=?', (cid,)).fetchone()
  app.events.notify()
  return {'idempotent': False, 'correction': _view(row)}
