"""Task #271. Synthetic turns and real HTTP writes against an isolated board."""

from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import sqlite3
import sys
import threading
from unittest.mock import patch

TESTS = Path(__file__).resolve().parent
for directory in (TESTS, TESTS.parent):
  if str(directory) not in sys.path:
    sys.path.insert(0, str(directory))

from lyra_server import backup  # noqa: E402
from lyra_server.db import Database  # noqa: E402
from lyra_server.timeline import clear_gantt_cache  # noqa: E402
from schema_fixtures import as_v47
from test_billing import load_script  # noqa: E402
from test_server import ServerCase  # noqa: E402
import test_timeline  # noqa: E402


def spans(gantt, stage):
  lanes = [gantt.get('coordination', {})] if stage == 'coordination' else [
    ln for ln in gantt['lanes'] if ln['stage'] == stage]
  return [s for ln in lanes for s in ln.get('spans', [])]


class GanttCorrectionTests(ServerCase):
  admin_guests = test_timeline.TimelineTests.admin_guests
  auth_guest = test_timeline.TimelineTests.auth_guest
  _enroll_guest = test_timeline.TimelineTests._enroll_guest
  _setup_project = test_timeline.TimelineTests._setup_project
  serial = 0

  def setUp(self):
    test_timeline.TimelineTests.setUp(self)
    clear_gantt_cache()
    type(self).serial += 1
    self.o = self.owner()
    self.db = self.app.db
    self.proj, self.pm, self.dev, self.con = self._setup_project(self.o, f'fix{self.serial}')
    task = self.api(self.o, 'POST', f"projects/{self.proj['id']}/tasks", {
      'title': 'Synthetic approval', 'status': 'planning', 'assignee_ids': [self.dev.pid, self.pm.pid, self.con.pid],
      'leader_principal_id': self.dev.pid,
    })['task']
    self.tid, self.cid = task['id'], task['conversation_id']
    self.path = f'tasks/{self.tid}/gantt-corrections'
    self.owner_id = self.db.one("SELECT id FROM principals WHERE kind='owner'")[0]
    self.start = self.app.now()
    self.clock.advance(600)
    with self.db.tx() as c:
      c.execute("UPDATE principals SET role='consul' WHERE id=?", (self.con.pid,))
      c.execute("UPDATE tasks SET status='in_progress' WHERE id=?", (self.tid,))
      c.execute("UPDATE task_history SET stage='spec', status='planning' WHERE task_id=?", (self.tid,))
      c.execute("INSERT INTO task_history(task_id,kind,summary,status,created_at,stage) "
                "VALUES(?, 'status_change','Started','in_progress',?,'build')", (self.tid, self.start + 586))
      self.ask = self.message(c, self.owner_id, 0)
      self.long = self.delivery(c, self.ask, self.pm.pid, 6)
      self.short = self.delivery(c, self.ask, self.con.pid, 20)
      self.short_reply = self.message(c, self.con.pid, 227, self.ask)
      self.long_reply = self.message(c, self.pm.pid, 520, self.ask)
      self.approval = self.delivery(c, self.long_reply, self.con.pid, 520)
      self.evidence = self.message(c, self.con.pid, 586, self.long_reply)
      self.live = self.delivery(c, self.evidence, self.dev.pid, 587)
    self.body = {'span_ref': f'reply:{self.short_reply}', 'action': 'reclassify', 'to_lane': 'spec',
                 'expected_correction_id': None, 'expected_from_lane': 'coordination', 'idempotency_key': 'plan',
                 'reason': 'Accepted design contribution', 'evidence_message_id': self.evidence}

  def tearDown(self):
    with self.db.tx() as c:
      c.execute("UPDATE principals SET role=NULL WHERE id=?", (self.con.pid,))

  def message(self, c, actor, offset, parent=None, cid=None, body='Here is my contribution.'):
    return c.execute('INSERT INTO messages(conversation_id,sender_id,recipient_id,body,reply_to_id,mode,priority,state,created_at) '
                     "VALUES(?,?,?,?,?,'queue',0,'delivered',?)",
                     (cid or self.cid, actor, self.owner_id, body, parent, self.start + offset)).lastrowid

  def delivery(self, c, mid, actor, offset):
    return c.execute('INSERT INTO message_deliveries(message_id,recipient_id,created_at,delivered_at,state) '
                     "VALUES(?,?,?,?,'delivered')", (mid, actor, self.start + offset - 1, self.start + offset)).lastrowid

  def read(self, who=None):
    return self.api(who or self.o, 'GET', f'tasks/{self.tid}/timeline')

  def post(self, who=None, status=201, **changes):
    data = {**self.body, **changes}
    if data['action'] == 'reverse':
      del data['to_lane']
    return self.api(who or self.o, 'POST', self.path, data, expected=status)

  def reverse(self, row, who=None, status=201):
    return self.post(who, status, action='reverse', span_ref=row['span_ref'], expected_from_lane=row['to_lane'],
                     expected_correction_id=row['id'], idempotency_key=f"undo-{row['id']}", reason='Return to computed lane')

  def test_untouched_turns_keep_computed_classifications_metrics_and_layout(self):
    def rendered(result):
      # Compare only the pre-existing rendering inputs. New delivery references are additive.
      g = result['gantt']
      self.assertEqual(g.pop('corrections'), [])
      self.assertEqual(g.pop('audit_count'), 0)
      self.assertEqual(g['coordination'].pop('corrected_count'), 0)
      for group in g['lanes'] + [g['coordination']]:
        for s in group['spans']:
          for k in ('span_ref', 'lane', 'latest_correction_id', 'turn_refs', 'turns'):
            s.pop(k, None)
      return result

    with patch('lyra_server.timeline.apply_corrections', return_value=([], 0)):
      computed = rendered(self.read())
    clear_gantt_cache()
    current = self.read()
    self.assertEqual(len(spans(current['gantt'], 'coordination')), 3)
    self.assertEqual([ln['stage'] for ln in current['gantt']['lanes']], ['build'])
    self.assertEqual(rendered(current), computed)

  def test_overlapping_turns_keep_the_clocks_people_provenance_and_live_work(self):
    with self.db.tx() as c:
      ask = self.message(c, self.owner_id, 350)
      self.delivery(c, ask, self.con.pid, 351)
      self.message(c, self.con.pid, 380, ask)
    before = self.read()
    self.assertEqual(before['summary']['current_stage'], 'build')
    self.assertEqual(next(r['duration_sec'] for r in before['phase_durations'] if r['stage'] == 'spec'), 586)
    self.assertTrue(spans(before['gantt'], 'build')[0]['live'])
    initial = spans(before['gantt'], 'coordination')
    self.assertEqual(len(initial), 4)
    first = self.post(self.con)['correction']
    second = self.post(self.pm, span_ref=f'd:{self.long}', idempotency_key='pm-design')['correction']
    self.assertEqual(first['span_ref'], f'd:{self.short}')
    self.assertTrue(first['self_correction'])
    after = self.read()
    g = after.pop('gantt')
    old = before.pop('gantt')
    self.assertEqual(before, after)
    self.assertEqual(spans(g, 'build'), spans(old, 'build'))
    self.assertEqual([ln['elapsed_sec'] for ln in g['lanes'] if ln['stage'] == 'spec'], [514, 207])
    self.assertEqual(g['stage_elapsed_sec']['spec'], 514)
    self.assertEqual(g['coordination']['corrected_count'], 2)
    self.assertEqual([s['end'] - s['start'] for s in spans(g, 'coordination')], [29, 66])
    for s in spans(g, 'spec'):
      prior = next(t for t in initial if s['span_ref'] == t['span_ref'])
      for key in ('actor_id', 'start', 'end', 'wait_start', 'source', 'ref', 'verdict', 'from_mid', 'to_mid'):
        self.assertEqual(s[key], prior[key])
      self.assertEqual(s['correction']['original_lane'], 'coordination')
    self.reverse(first, self.pm)
    self.assertEqual(len(spans(self.read()['gantt'], 'spec')), 1)
    self.reverse(second)
    clear_gantt_cache()
    g = self.read()['gantt']
    self.assertEqual(spans(g, 'spec'), [])
    self.assertEqual(g['coordination']['count'], 4)
    self.assertEqual(g['audit_count'], 4)
    self.assertEqual({r['state'] for r in g['corrections']}, {'reversed'})
    self.assertEqual(g['corrections'][2]['corrected_by']['id'], self.pm.pid)
    self.assertEqual(g['corrections'][2]['actor']['id'], self.con.pid)

  def test_chain_guards_and_reclassification_after_reversal(self):
    self.assertEqual(self.post(status=422, action='reverse')['error'], 'bad_expected_correction_id')
    self.assertEqual(self.post(status=409, action='reverse', expected_correction_id=1)['error'], 'not_corrected')
    a = self.post()['correction']
    args = dict(expected_from_lane='spec', expected_correction_id=a['id'], idempotency_key='next')
    self.assertEqual(self.post(status=422, **args)['error'], 'noop_classification')
    self.assertEqual(self.post(status=422, to_lane='coordination', **args)['error'], 'use_reverse')
    b = self.post(to_lane='review', **args)['correction']
    self.assertEqual(b['supersedes_id'], a['id'])
    self.assertEqual(b['original_lane'], 'coordination')
    undo = self.reverse(b)['correction']
    self.assertEqual(self.reverse(undo, status=409)['error'], 'already_reversed')
    self.assertEqual(self.post(status=409, idempotency_key='again')['current_correction_id'], undo['id'])
    again = self.post(expected_correction_id=undo['id'], idempotency_key='again')['correction']
    self.assertEqual(again['original_lane'], 'coordination')
    self.assertEqual(again['supersedes_id'], undo['id'])
    self.assertEqual(self.post(status=200)['correction'], a)
    clear_gantt_cache()
    g = self.read()['gantt']
    self.assertEqual(g['audit_count'], 4)
    self.assertEqual([r['state'] for r in g['corrections']], ['reversed', 'reversed', 'reversed', 'active'])
    self.assertEqual([r['supersedes_id'] for r in g['corrections']], [None, a['id'], b['id'], undo['id']])
    self.assertEqual(spans(g, 'spec')[0]['latest_correction_id'], again['id'])

  def test_idempotent_race_and_compare_both_guards(self):
    gate = threading.Barrier(2)
    def send(i):
      gate.wait(5)
      return (self.pm, self.con)[i].call('POST', '/api/v1/' + self.path, dict(self.body, idempotency_key=f'k{i}'))
    with ThreadPoolExecutor(2) as pool:
      results = list(pool.map(send, [0, 1]))
    self.assertEqual(sorted(r[0] for r in results), [201, 409])
    winner = next(i for i, res in enumerate(results) if res[0] == 201)
    author = (self.pm, self.con)[winner]
    key = f'k{winner}'
    row = results[winner][1]['correction']
    stale = results[1-winner][1]
    self.assertEqual((stale['error'], stale['current_correction_id'], stale['current_lane']),
                     ('stale_correction_state', row['id'], 'spec'))
    self.assertTrue(self.post(author, 200, idempotency_key=key)['idempotent'])
    self.assertEqual(self.post(author, 409, idempotency_key=key, reason='changed')['error'], 'idempotency_conflict')
    self.assertEqual(self.post(status=409, idempotency_key=key)['error'], 'idempotency_conflict')
    for args in ({'expected_correction_id': row['id']}, {'expected_from_lane': 'spec'}):
      self.assertEqual(self.post(status=409, **args)['error'], 'stale_correction_state')
    self.assertEqual(self.read()['gantt']['audit_count'], 1)

  def test_invalid_bodies_live_and_non_delivery_items(self):
    for k in self.body:
      self.api(self.o, 'POST', self.path, {name: v for name, v in self.body.items() if name != k}, expected=422)
    self.api(self.o, 'POST', self.path, [self.body], expected=422)
    for arg in [{'span_ref': s} for s in (f'd:{self.live}', 'ci:1', 'history:1', 'owner:1', 'd:9223372036854775808',
                                          'd:100000', 'd:1-2', 'release:1', ['d:1'])] + [
        {'to_lane': lane} for lane in ('qa', 'release', 'kickoff', 'request', 'note', 'coordination')] + [
        {'reason': ' '}, {'reason': 'x'*501}, {'reason': '\ud800'}, {'expected_correction_id': True},
        {'evidence_message_id': True}, {'verdict': 'approved'}, {'action': 'batch'}, {'filter': 'all'}]:
      self.post(status=422, **arg)
    self.post(status=409, span_ref=f'reply:{self.ask}')
    self.post(status=404, evidence_message_id=1000000)
    self.assertEqual(self.read()['gantt']['audit_count'], 0)

  def test_authority_checks_apply_to_replays_and_reversals(self):
    self.assertEqual(self.db.one('SELECT leader_principal_id FROM tasks WHERE id=?', (self.tid,))[0], self.dev.pid)
    self.assertEqual(self.post(self.dev, 403)['error'], 'correction_forbidden')
    with self.db.tx() as c:
      c.execute("UPDATE principals SET role='senator' WHERE id=?", (self.dev.pid,))
    self.post(self.dev, 403)
    self.o.origin = 'https://other.example'
    self.post(status=403)
    self.o.origin = None
    self.post(status=403)
    self.o.origin = self.base
    a = self.post(self.con)['correction']
    self.reverse(a, self.dev, 403)
    with self.db.tx() as c:
      c.execute('UPDATE principals SET role=NULL WHERE id=?', (self.con.pid,))
    self.post(self.con, 403)
    self.reverse(a, self.con, 403)
    self.reverse(a, self.pm)
    with self.db.tx() as c:
      c.execute('UPDATE projects SET pm_principal_id=? WHERE id=?', (self.dev.pid, self.proj['id']))
    self.post(self.pm, 403)
    with self.db.tx() as c:
      c.execute("UPDATE principals SET status='revoked' WHERE id=?", (self.dev.pid,))
    self.post(self.dev, 401)

  def unrelated_messages(self):
    other = self.api(self.o, 'POST', f"projects/{self.proj['id']}/tasks",
                     {'title': 'Another task', 'assignee_ids': [self.pm.pid]})['task']
    dm = self.api(self.o, 'POST', 'messages', {'to': self.pm.handle, 'body': 'Direct approval'})['message']
    messages = [dm]
    for cid in (self.proj['conversation_id'], other['conversation_id']):
      messages.append(self.api(self.o, 'POST', f'conversations/{cid}/messages', {'body': 'Approved'})['message'])
    for msg in messages:
      # Readability alone cannot qualify a DM, the parent project or a sibling task.
      self.assertNotEqual(msg['conversation_id'], self.cid)
      page = self.api(self.pm, 'GET', f"conversations/{msg['conversation_id']}/messages")
      self.assertIn(msg['id'], [m['id'] for m in page['messages']])
    return [msg['id'] for msg in messages]

  def test_reclassification_rejects_readable_evidence_outside_the_task(self):
    for mid in self.unrelated_messages():
      for who in (self.o, self.pm):
        result = self.post(who, 422, evidence_message_id=mid)
        self.assertEqual(result['error'], 'bad_evidence_message_id')
    self.assertEqual(self.read()['gantt']['audit_count'], 0)
    # A refused request consumes no retry key.
    row = self.post(self.pm)['correction']
    self.assertEqual(row['evidence_message_id'], self.evidence)
    self.assertEqual(self.post(self.pm, 200)['correction'], row)

  def test_reversal_rejects_readable_evidence_outside_the_task(self):
    messages = self.unrelated_messages()
    row = self.post()['correction']
    undo = dict(action='reverse', expected_from_lane='spec', expected_correction_id=row['id'], idempotency_key='undo')
    for mid in messages:
      result = self.post(self.pm, 422, evidence_message_id=mid, **undo)
      self.assertEqual(result['error'], 'bad_evidence_message_id')
    audit = self.read()['gantt']['corrections']
    self.assertEqual([(r['id'], r['state']) for r in audit], [(row['id'], 'active')])
    reversal = self.post(self.pm, evidence_message_id=self.long_reply, **undo)['correction']
    self.assertEqual((reversal['supersedes_id'], reversal['evidence_message_id']), (row['id'], self.long_reply))

  def test_guest_marker_only_agent_evidence_and_scoped_refresh(self):
    guest = self._enroll_guest(self.o, 'fixguest', project_ids=[self.proj['id']])
    self.post(guest, 403)
    dm = self.api(self.o, 'POST', 'messages', {'to': self.dev.handle, 'body': 'Private approval'})['message']
    self.post(self.pm, 403, evidence_message_id=dm['id'])
    last = self.db.one('SELECT MAX(id) FROM events')[0]
    reason = 'ReasonMarker /tmp/synthetic/private/file.txt Bearer ' + 'abc123xyz' * 4
    row = self.post(reason=reason)['correction']
    self.post(status=200, reason=reason)
    stored = self.db.one('SELECT reason FROM task_gantt_corrections WHERE id=?', (row['id'],))[0]
    self.assertIn('ReasonMarker', stored)
    self.assertNotIn('private/file', stored)
    self.assertNotIn('abc123xyz', stored)
    for who in (self.o, self.dev, self.pm, self.con, self.pm):
      audit = self.read(who)['gantt']['corrections'][0]
      self.assertEqual(audit['evidence_message_id'], self.evidence)
      self.assertNotIn('request_hash', audit)
      self.assertNotIn('idempotency_key', audit)
    public = self.read(guest)['gantt']
    self.assertEqual(spans(public, 'spec')[0]['correction'], {'corrected': True})
    self.assertEqual(spans(public, 'spec')[0]['end'], self.start + 227)
    for label in ('ReasonMarker', 'corrected_by', 'span_ref', 'audit_count', 'evidence_message_id', 'corrections',
                  'turn_refs', 'latest_correction_id', 'original_lane', 'self_correction'):
      self.assertNotIn(label, json.dumps(public))
    events = self.db.all('SELECT * FROM events WHERE id>?', (last,))
    self.assertEqual([e['type'] for e in events], ['project'])
    data = json.loads(events[0]['payload'])
    self.assertEqual(data, {'action': 'gantt_correction', 'id': self.proj['id'], 'task_id': self.tid, 'project_id': self.proj['id']})
    updates = self.app.guest_event_updates({'id': guest.pid}, {'type': 'project', 'payload': data})
    self.assertEqual(len(updates), 1)
    self.assertNotIn('ReasonMarker', json.dumps(updates))
    with self.db.tx() as c:
      c.execute('DELETE FROM conversation_members WHERE principal_id=? AND conversation_id=?', (self.dev.pid, self.cid))
    self.assertEqual(self.read(self.dev)['gantt']['corrections'], [])

  def test_cached_audit_rechecks_evidence_visibility(self):
    dm = self.api(self.o, 'POST', 'messages', {'to': self.dev.handle, 'body': 'Private chat'})['message']
    with self.db.tx() as c:
      mid = self.message(c, self.owner_id, 599, body='Separate task approval')
    self.post(evidence_message_id=mid)
    self.assertEqual(self.read(self.pm)['gantt']['corrections'][0]['evidence_message_id'], mid)
    # Simulate a stale evidence link after a cache fill, independently of the write guard.
    with self.db.tx() as c:
      c.execute('UPDATE messages SET conversation_id=? WHERE id=?', (dm['conversation_id'], mid))
    self.assertNotIn('evidence_message_id', self.read(self.pm)['gantt']['corrections'][0])

  def test_other_project_pm_gets_neither_write_access_nor_audit_outside_chat(self):
    outsider = self.agent(self.o, 'outside-pm')
    self.api(self.o, 'POST', 'projects', {'name': 'Other project', 'pm_principal_id': outsider.pid,
                                          'member_ids': [outsider.pid]})
    self.post(outsider, 403)
    self.post()
    g = self.read(outsider)['gantt']
    self.assertEqual(g['corrections'], [])
    self.assertNotIn('Accepted design contribution', json.dumps(g))
    self.assertNotIn('span_ref', json.dumps(g))

  def test_merged_turn_splits_and_rejoins_on_reversal(self):
    with self.db.tx() as c:
      mid = self.message(c, self.owner_id, 230)
      merged = self.delivery(c, mid, self.con.pid, 232)
      self.message(c, self.con.pid, 252, mid)
    g = self.read()['gantt']
    before = spans(g, 'coordination')[1]
    refs = [f'd:{self.short}', f'd:{merged}']
    self.assertEqual(before['turn_refs'], refs)
    for i, (start, end) in enumerate(((20, 227), (232, 252))):
      row = self.post(span_ref=refs[i], to_lane='rework', idempotency_key=f'move-{i}')['correction']
      g = self.read()['gantt']
      bar = spans(g, 'build')[0]
      self.assertEqual((bar['span_ref'], bar['lane'], bar['start'], bar['end']),
                       (refs[i], 'rework', self.start + start, self.start + end))
      sibling = spans(g, 'coordination')[1]
      self.assertEqual((sibling['span_ref'], sibling['lane']), (refs[1-i], 'coordination'))
      self.assertNotIn('correction', sibling)
      undo = self.reverse(row)
      after = spans(self.read()['gantt'], 'coordination')[1]
      self.assertEqual(after['turn_refs'], refs)
      self.assertEqual(after['turns'][i]['latest_correction_id'], undo['correction']['id'])
      self.assertEqual((after['start'], after['end']), (before['start'], before['end']))

  def test_reversal_needs_the_current_record_and_reason_but_message_is_optional(self):
    row = self.post()['correction']
    undo = {'span_ref': f'reply:{self.short_reply}', 'action': 'reverse', 'expected_from_lane': 'spec',
            'expected_correction_id': row['id'], 'idempotency_key': 'undo', 'reason': 'Review withdrew the change'}
    for key in ('reason', 'expected_correction_id', 'expected_from_lane'):
      self.api(self.pm, 'POST', self.path, {k: v for k, v in undo.items() if k != key}, expected=422)
    for changes in ({'expected_correction_id': None}, {'reason': '   '}, {'evidence_message_id': False}):
      self.api(self.pm, 'POST', self.path, {**undo, **changes}, expected=422)
    self.api(self.pm, 'POST', self.path, dict(undo, expected_correction_id=row['id'] + 1), expected=409)
    private = self.api(self.o, 'POST', 'messages', {'to': self.dev.handle, 'body': 'Restricted evidence'})['message']
    self.api(self.pm, 'POST', self.path, dict(undo, evidence_message_id=private['id']), expected=403)
    reversal = self.api(self.pm, 'POST', self.path, undo, expected=201)['correction']
    self.assertEqual(reversal['supersedes_id'], row['id'])
    self.assertNotIn('evidence_message_id', reversal)
    self.assertTrue(self.api(self.pm, 'POST', self.path, undo)['idempotent'])
    for who in (self.pm, self.o):
      a, b = self.read(who)['gantt']['corrections']
      self.assertEqual(a['evidence_message_id'], self.evidence)
      self.assertNotIn('evidence_message_id', b)
      self.assertEqual((b['supersedes_id'], b['reason'], b['state']), (a['id'], undo['reason'], 'reversed'))
      self.assertEqual(b['actor']['id'], self.con.pid)
      self.assertEqual(b['corrected_by']['id'], self.pm.pid)

  def test_comment_evidence_is_scoped_to_the_task_and_rejected_as_a_reply_target(self):
    thread = self.api(self.o, 'POST', f'messages/{self.long_reply}/comments',
                      {'quote_text': 'contribution', 'body': 'Design accepted'})
    comment = thread['message']['id']
    path = f"comments/{thread['thread']['id']}"
    reply = self.api(self.pm, 'POST', f'{path}/messages', {'body': 'Approval withdrawn'})['message']['id']
    page = self.api(self.pm, 'GET', path)
    self.assertTrue({comment, reply}.issubset({m['id'] for m in page['messages']}))
    for mid in (comment, reply):
      result = self.post(self.pm, 422, span_ref=f'reply:{mid}')
      self.assertEqual(result['error'], 'not_correctable')

    sibling = self.api(self.o, 'POST', f"projects/{self.proj['id']}/tasks",
                       {'title': 'Sibling task', 'assignee_ids': [self.pm.pid]})['task']
    parent = self.api(self.pm, 'POST', f"conversations/{sibling['conversation_id']}/messages",
                      {'body': 'Earlier design'})['message']
    other = self.api(self.o, 'POST', f"messages/{parent['id']}/comments",
                     {'quote_text': 'design', 'body': 'Sibling approval'})
    outside = other['message']['id']
    page = self.api(self.pm, 'GET', f"comments/{other['thread']['id']}")
    self.assertIn(outside, [m['id'] for m in page['messages']])
    refused = self.post(self.pm, 422, evidence_message_id=outside)
    self.assertEqual(refused['error'], 'bad_evidence_message_id')
    self.assertEqual(self.read(self.pm)['gantt']['audit_count'], 0)

    row = self.post(self.pm, evidence_message_id=comment)['correction']
    self.assertEqual(row['evidence_message_id'], comment)
    undo = dict(action='reverse', expected_from_lane='spec', expected_correction_id=row['id'],
                idempotency_key='undo', reason='Approval withdrawn')
    before = self.read(self.pm)['gantt']['corrections']
    refused = self.post(self.pm, 422, evidence_message_id=outside, **undo)
    self.assertEqual(refused['error'], 'bad_evidence_message_id')
    self.assertEqual(self.read(self.pm)['gantt']['corrections'], before)

    reversal = self.post(self.pm, evidence_message_id=reply, **undo)['correction']
    self.assertEqual((reversal['supersedes_id'], reversal['evidence_message_id']), (row['id'], reply))
    retry = self.post(self.pm, 200, evidence_message_id=reply, **undo)
    self.assertTrue(retry['idempotent'])
    self.assertEqual(retry['correction'], reversal)
    audit = self.read(self.pm)['gantt']['corrections']
    self.assertEqual([(e['evidence_message_id'], e['state']) for e in audit],
                     [(comment, 'reversed'), (reply, 'reversed')])

  def test_cross_task_and_comment_deliveries_are_not_targets(self):
    other = self.api(self.o, 'POST', f"projects/{self.proj['id']}/tasks",
                     {'title': 'Unrelated', 'assignee_ids': [self.con.pid]})['task']
    with self.db.tx() as c:
      cid = other['conversation_id']
      mid = self.message(c, self.owner_id, 2, cid=cid)
      outside = self.delivery(c, mid, self.con.pid, 4)
      outside_reply = self.message(c, self.con.pid, 12, mid, cid=cid)
      thread = c.execute('INSERT INTO comment_threads(conversation_id,parent_message_id,quote_text,created_by,created_at,updated_at) '
                         "VALUES(?,?,'contribution',?,?,?)", (self.cid, self.ask, self.owner_id, self.start, self.start)).lastrowid
      comment = self.message(c, self.owner_id, 245)
      inside = self.delivery(c, comment, self.con.pid, 246)
      comment_reply = self.message(c, self.con.pid, 250, comment)
      c.execute('UPDATE messages SET comment_thread_id=? WHERE id IN (?,?)', (thread, comment, comment_reply))
    other_path = f"tasks/{other['id']}/timeline"
    before = self.api(self.o, 'GET', other_path)
    self.assertIn(f'd:{outside}', [s['span_ref'] for s in spans(before['gantt'], 'coordination')])
    for ref in (f'd:{outside}', f'reply:{outside_reply}', f'd:{inside}', f'reply:{comment_reply}'):
      self.post(status=422, span_ref=ref)
    self.assertEqual(self.read()['gantt']['audit_count'], 0)
    self.post()
    clear_gantt_cache()
    self.assertEqual(self.api(self.o, 'GET', other_path), before)
    self.api(self.o, 'POST', f"tasks/{other['id']}/gantt-corrections", self.body, expected=422)

  def test_progress_and_reaction_end_without_a_reply_can_be_reversed_by_delivery(self):
    # Leave more than 90 seconds after the PM's previous reply to isolate this reaction from the merge test.
    self.clock.advance(60)
    with self.db.tx() as c:
      c.execute("INSERT INTO delivery_progress(message_id,recipient_id,phase,updated_at) VALUES(?,?,'done',?)",
                (self.evidence, self.dev.pid, self.start+592))
      prompt = self.message(c, self.owner_id, 629)
      reacted = self.delivery(c, prompt, self.pm.pid, 630)
      c.execute("INSERT INTO reactions(message_id,reactor_id,emoji,created_at) VALUES(?,?,'ok',?)",
                (prompt, self.pm.pid, self.start+638))
    for did, lane, end in ((self.live, 'build', 592), (reacted, 'coordination', 638)):
      ref = f'd:{did}'
      before = next(s for s in spans(self.read()['gantt'], lane) if s.get('span_ref') == ref)
      self.assertEqual(before['to_mid'], before['from_mid'])
      self.assertEqual((before['live'], before['end']), (False, self.start + end))
      if did == reacted:
        self.assertEqual(self.post(status=409, span_ref=f'reply:{prompt}')['error'], 'reply_not_unique')
      row = self.post(span_ref=ref, expected_from_lane=lane, idempotency_key=f'move-{did}')['correction']
      self.assertEqual(spans(self.read()['gantt'], 'spec')[0]['span_ref'], ref)
      undo = {'action': 'reverse', 'span_ref': ref, 'expected_from_lane': 'spec', 'expected_correction_id': row['id'],
              'reason': 'Restore the recorded activity', 'idempotency_key': f'restore-{did}'}
      result = self.api(self.pm, 'POST', self.path, undo, expected=201)['correction']
      self.assertEqual((result['supersedes_id'], result['to_lane']), (row['id'], lane))
      clear_gantt_cache()
      after = next(s for s in spans(self.read()['gantt'], lane) if s.get('span_ref') == ref)
      self.assertEqual(after, dict(before, latest_correction_id=result['id']))

  def test_changed_snapshot_and_foreign_delivery_never_retarget(self):
    with self.db.tx() as c:
      mid = self.message(c, self.owner_id, 1, cid=self.proj['conversation_id'])
      foreign = self.delivery(c, mid, self.con.pid, 2)
    self.post(status=422, span_ref=f'd:{foreign}')
    row = self.post()['correction']
    with self.db.tx() as c:
      c.execute('UPDATE messages SET created_at=created_at+5 WHERE id=?', (self.short_reply,))
    clear_gantt_cache()
    g = self.read()['gantt']
    self.assertEqual(g['corrections'][0]['state'], 'not_found')
    self.assertEqual(spans(g, 'spec'), [])
    self.assertEqual(self.reverse(row, status=409)['error'], 'turn_not_found')

  def test_closed_cache_refresh_and_real_release_exclusion(self):
    for status, shipped in [('done', False), ('done', True), ('cancelled', False)]:
      with self.subTest(status=status, shipped=shipped):
        with self.db.tx() as c:
          c.execute('UPDATE tasks SET status=?, completed_at=? WHERE id=?', (status, self.start+599, self.tid))
          if shipped:
            c.execute("INSERT INTO task_history(task_id,kind,summary,actor_principal_id,stage,verdict,created_at,artifact_refs,"
                      "source_message_id) VALUES(?, 'milestone','Deployed',?,'release','shipped',?,?,?)",
                      (self.tid, self.pm.pid, self.start+517, json.dumps({'tag': 'test-release'}), self.long_reply))
        clear_gantt_cache()
        before = self.read()
        g = before['gantt']
        if shipped:
          self.assertTrue(spans(g, 'release'))
          self.post(status=422, span_ref=f'd:{self.long}')
        prior = next(s for s in spans(g, 'coordination') if s.get('span_ref') == f'd:{self.short}')
        row = self.post(to_lane='qa' if shipped else 'spec', expected_correction_id=prior['latest_correction_id'],
                        idempotency_key=f'{status}-{shipped}')['correction']
        after = self.read()
        self.assertTrue(spans(after['gantt'], row['to_lane']))
        self.assertEqual(before['task'], after['task'])
        self.assertEqual(before['summary'], after['summary'])
        for k in ('key', 'value_sec'):
          self.assertEqual(g['kpis'][0][k], after['gantt']['kpis'][0][k])
        self.reverse(row)
        self.assertEqual(spans(self.read()['gantt'], row['to_lane']), [])

  def test_watchdog_and_notifications_are_untouched(self):
    with self.db.tx() as c:
      c.execute('UPDATE tasks SET watchdog_enabled=1, watchdog_nudges=1, watchdog_last_nudge_at=? WHERE id=?',
                (self.app.now(), self.tid))
    self.clock.advance(30)
    def sample():
      with self.db.lock:
        t = self.db.one('SELECT *, ? AS conv_id FROM tasks WHERE id=?', (self.cid, self.tid))
        return (dict(t), self.app._watchdog_activity(self.db.conn, t),
                [self.db.one(f'SELECT COUNT(*) FROM {table}')[0] for table in
                 ('task_history', 'messages', 'message_deliveries', 'policy_hook_audit', 'mcp_event_outbox')])
    before = sample()
    self.post()
    self.assertEqual(sample(), before)

  def test_append_only_audit_and_non_reply_end(self):
    with self.db.tx() as c:
      c.execute("UPDATE message_deliveries SET state='cancelled', cancelled_at=? WHERE id=?", (self.start+592, self.live))
    g = self.read()['gantt']
    turn = spans(g, 'build')[0]
    self.assertEqual(turn['from_mid'], turn['to_mid'])
    self.assertEqual(turn['span_ref'], f'd:{self.live}')
    row = self.post(span_ref=turn['span_ref'], expected_from_lane='build', to_lane='blocked')['correction']
    for sql in ("UPDATE task_gantt_corrections SET reason='edited'", 'DELETE FROM task_gantt_corrections'):
      with self.assertRaises(sqlite3.IntegrityError), self.db.tx() as c:
        c.execute(sql + ' WHERE id=?', (row['id'],))
    self.assertEqual(spans(self.read()['gantt'], 'blocked')[0]['end'], self.start+592)
    self.reverse(row)

  def test_destination_merge_barrier_and_original_verdict(self):
    with self.db.tx() as c:
      ask = self.message(c, self.owner_id, 230)
      other = self.delivery(c, ask, self.con.pid, 232)
      self.message(c, self.con.pid, 250, ask)
    first = self.post()['correction']
    second = self.post(span_ref=f'd:{other}', idempotency_key='second')['correction']
    bars = spans(self.read()['gantt'], 'spec')
    self.assertEqual([b['correction']['id'] for b in bars], [first['id'], second['id']])
    with self.db.tx() as c:
      reply = self.message(c, self.dev.pid, 595, self.evidence, body='Approved')
      c.execute("INSERT INTO task_history(task_id,kind,summary,actor_principal_id,stage,verdict,created_at,source_message_id) "
                "VALUES(?, 'milestone','Review',?,'review','approved',?,?)",
                (self.tid, self.dev.pid, self.start+595, reply))
    before = spans(self.read()['gantt'], 'review')[0]
    self.assertEqual(before['verdict'], 'approved')
    self.post(span_ref=f'reply:{reply}', expected_from_lane='review', to_lane='build', idempotency_key='third')
    moved = spans(self.read()['gantt'], 'build')[0]
    for k in ('inferred', 'verdict', 'source', 'ref', 'actor_id', 'wait_start'):
      self.assertEqual(moved[k], before[k])

  def test_backup_downgrade_and_restart_preserve_later_writes(self):
    self.reverse(self.post()['correction'])
    script = load_script('downgrade_v39')
    dbfile = Path(self.dir) / 'offline.sqlite'
    export = Path(self.dir) / 'audit.json'
    dest = sqlite3.connect(dbfile)
    try:
      with self.db.lock:
        self.db.conn.backup(dest)
      dest.execute("INSERT INTO meta(key,value) VALUES('later_write','keep')")
      dest.commit()
    finally:
      dest.close()
    count = backup.row_counts(dbfile)['task_gantt_corrections']
    self.assertGreaterEqual(count, 2)
    as_v47(dbfile)
    self.assertEqual(load_script('downgrade_v47').main([str(dbfile), '--yes']), 0)
    self.assertEqual(load_script('downgrade_v46').main([str(dbfile), '--yes']), 0)
    self.assertEqual(load_script('downgrade_v45').main(
      [str(dbfile), '--export', str(dbfile.parent / 'dbfile-v45.json'), '--yes']), 0)
    self.assertEqual(load_script('downgrade_v44').main(
      [str(dbfile), '--export', str(dbfile.parent / 'dbfile-v44.json'), '--yes']), 0)
    self.assertEqual(load_script('downgrade_v43').main(
      [str(dbfile), '--export', str(dbfile.parent / 'dbfile-v43.json'), '--yes']), 0)
    self.assertEqual(load_script('downgrade_v42').main(
      [str(dbfile), '--export', str(dbfile.parent / 'dbfile-v42.json'), '--yes']), 0)
    self.assertEqual(load_script('downgrade_v41').main(
      [str(dbfile), '--export', str(dbfile.parent / 'dbfile-v41.json'), '--yes']), 0)
    self.assertEqual(load_script('downgrade_v40').main(
      [str(dbfile), '--export', str(Path(self.dir) / 'billing.json'), '--yes']), 0)
    args = [str(dbfile), '--export', str(export)]
    self.assertEqual(script.main(args), 0)
    self.assertFalse(export.exists())
    export.write_text('existing')
    self.assertEqual(script.main(args + ['--yes']), 2)
    self.assertEqual(export.read_text(), 'existing')
    export.unlink()
    with patch.object(script.os, 'fsync', side_effect=OSError('disk failure')), self.assertRaises(OSError):
      script.main(args + ['--yes'])
    self.assertEqual(backup.row_counts(dbfile)['task_gantt_corrections'], count)
    export.unlink()
    self.assertEqual(script.main(args + ['--yes']), 0)
    rows = json.loads(export.read_text(encoding='utf-8'))['tables']['task_gantt_corrections']
    self.assertEqual(len(rows), count)
    self.assertEqual(rows[-1]['supersedes_id'], rows[-2]['id'])
    self.assertNotIn('task_gantt_corrections', backup.row_counts(dbfile))
    self.assertEqual(script.main(args), 2)
    for _ in range(2):
      db = Database(dbfile)
      try:
        self.assertEqual(db._version(), 68)
        self.assertEqual(db.one("SELECT value FROM meta WHERE key='later_write'")[0], 'keep')
        self.assertEqual(db.one('SELECT COUNT(*) FROM task_gantt_corrections')[0], 0)
        self.assertEqual(db.all('PRAGMA foreign_key_check'), [])
      finally:
        db.close()
