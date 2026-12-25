"""Task #490: a milestone credits the person who did the work. A cited message is evidence, not a transfer."""

import copy
from pathlib import Path
import sys
import unittest

TESTS_DIR = Path(__file__).resolve().parent
ROOT = TESTS_DIR.parent
for _p in (str(ROOT), str(TESTS_DIR)):
  if _p not in sys.path:
    sys.path.insert(0, _p)

from lyra_server.timeline import _lead_ids, clear_gantt_cache, compute_gantt_timeline  # noqa: E402
from test_server import ServerCase  # noqa: E402
import test_timeline as timeline_fixture  # noqa: E402

B = 1700000000.0
OWNER, PM, CONSUL, LEADER, DEV, REV = 1, 2, 3, 4, 7, 8
NAMES = {OWNER: 'owner', PM: 'pm', CONSUL: 'consul', LEADER: 'leader', DEV: 'dev', REV: 'rev'}
PEOPLE = {i: {'id': i, 'kind': 'owner' if i == OWNER else 'agent', 'handle': h, 'display_name': h.title(), 'avatar': None,
              'status': 'admitted'} for i, h in NAMES.items()}


class Story:
  """A task chat told in minutes: who asks whom, who answers when, and the rows people post."""

  def __init__(self):
    self.messages, self.deliveries, self.rows, self.now = [], [], [], 0
    self.mid = 100

  def say(self, who, at, body='go', reply_to=None):
    self.mid += 1
    self.messages.append({'id': self.mid, 'sender_id': who, 'recipient_id': None, 'body': body, 'reply_to_id': reply_to,
                          'created_at': B + at * 60})
    self.now = max(self.now, at)
    return self.mid

  def turn(self, who, asked, start, end=None, body='done'):
    """`who` takes message `asked` at `start` and answers at `end` (None: no answer in this chat)."""
    self.deliveries.append({'id': len(self.deliveries) + 1, 'message_id': asked, 'recipient_id': who, 'state': 'delivered',
                            'created_at': B + start * 60 - 5, 'delivered_at': B + start * 60})
    return self.say(who, end, body, asked) if end is not None else None

  def row(self, poster, at, stage, verdict=None, msg=None, workers=None, **extra):
    self.rows.append({'id': 500 + len(self.rows), 'kind': 'milestone', 'posted': True, 'status': 'in_progress', 'stage': stage,
                      'stage_inferred': False, 'verdict': verdict, 'created_at': B + at * 60, 'source_message_id': msg,
                      'actor': PEOPLE[poster], 'workers': [PEOPLE[w] for w in (workers or [poster])],
                      'artifact_refs': {'branch': 'tasks/9'}, **extra})       # a branch makes it a software task, with a Test lane
    return f"#{self.rows[-1]['id']}"

  def gantt(self, leads=(OWNER, CONSUL, LEADER), done=False, **over):
    end = B + (self.now + 30) * 60
    task = {'id': 9, 'project_id': 1, 'title': 'T', 'status': 'done' if done else 'in_progress', 'created_at': B,
            'completed_at': end if done else None, 'updated_at': end}
    rows = over.pop('rows', self.rows)
    before = copy.deepcopy(rows)
    g = compute_gantt_timeline(task, None, rows, {}, end, messages=self.messages, deliveries=self.deliveries, principals=PEOPLE,
                               coordinator_ids={OWNER, CONSUL, PM}, lead_ids=leads, **over)
    assert rows == before, 'computing the timeline must not write to the rows it was given'
    return g

  def bars(self, **over):
    """{row or release tag: [(who, lane, verdict)]} for the bars that come from a record."""
    out = {}
    for ln in self.gantt(**over)['lanes']:
      for sp in ln['spans']:
        if sp['source'] == 'record':
          out.setdefault(sp['ref'], []).append((NAMES.get(sp['actor_id']), ln['stage'], sp['verdict']))
    return out


class AttributionTests(unittest.TestCase):
  def request(self, asker, worker, body='please build it'):
    """The usual start: `asker` ends a turn of their own with a request, and `worker` answers it in minutes 20 to 50."""
    s = Story()
    s.ask = s.turn(asker, s.say(OWNER, 1), 2, 10, body)
    s.answer = s.turn(worker, s.ask, 20, 50)
    return s

  def test_a_worker_who_cites_the_request_keeps_the_bar(self):
    for asker in (CONSUL, LEADER, PM, REV):
      for stage, verdict in (('build', None), ('rework', None), ('review', 'approved'), ('qa', 'passed'), ('spec', None)):
        with self.subTest(asker=NAMES[asker], stage=stage):
          s = self.request(asker, DEV)
          ref = s.row(DEV, 49, stage, verdict, msg=s.ask)
          self.assertEqual(s.bars(), {ref: [('dev', 'build' if stage == 'rework' else stage, verdict)]})

  def test_a_worker_who_cites_a_peers_review_keeps_the_bar(self):
    s = self.request(CONSUL, DEV)
    review = s.turn(REV, s.answer, 51, 60, 'HOLD: the clamp')
    s.turn(DEV, review, 61, 90)
    ref = s.row(DEV, 89, 'rework', msg=review)
    self.assertEqual(s.bars(), {ref: [('dev', 'build', None)]})

  def test_own_reply_and_no_message_at_all(self):
    s = self.request(CONSUL, DEV)
    s.turn(DEV, s.say(CONSUL, 70), 80, 90)
    first = s.row(DEV, 89, 'build', msg=s.answer)          # posted in the second turn, about the first
    second = s.row(DEV, 89.5, 'qa', 'passed')
    bars = {sp['ref']: (ln['stage'], sp['to_mid']) for ln in s.gantt()['lanes'] for sp in ln['spans']}
    self.assertEqual(bars, {first: ('build', s.answer), second: ('qa', s.answer + 2)})

  def test_the_cited_request_finds_a_turn_that_ended_early_or_was_claimed_again(self):
    s = Story()                                            # the worker answered somewhere else: the turn looks empty here
    ask = s.turn(CONSUL, s.say(OWNER, 1), 2, 10)
    s.turn(DEV, ask, 20)
    ref = s.row(DEV, 45, 'build', msg=ask)
    self.assertEqual(s.bars(done=True), {ref: [('dev', 'build', None)]})
    s = self.request(CONSUL, DEV)                          # a second claim, recorded after the worker had posted the row
    ref = s.row(DEV, 18, 'build', msg=s.ask)
    self.assertEqual(s.bars(), {ref: [('dev', 'build', None)]})
    s = self.request(CONSUL, DEV)                          # somebody else's row before the start only hands the work out
    s.row(PM, 15, 'build', msg=s.ask, workers=[DEV])
    self.assertEqual(s.bars(), {})

  def test_an_old_request_cited_during_a_later_turn_leaves_the_row_in_that_turn(self):
    s = self.request(CONSUL, DEV)
    late = s.turn(DEV, s.say(REV, 200), 210, 240)
    ref = s.row(DEV, 239, 'build', msg=s.ask)
    spans = {sp['ref']: sp['to_mid'] for ln in s.gantt()['lanes'] for sp in ln['spans']}
    self.assertEqual(spans[ref], late)

  def test_a_lead_logs_a_teammates_reply(self):
    for lead in (OWNER, CONSUL, LEADER):
      for stage, verdict in (('build', None), ('qa', 'passed'), ('review', 'approved')):
        with self.subTest(lead=NAMES[lead], stage=stage):
          s = self.request(REV, DEV)
          ref = s.row(lead, 55, stage, verdict, msg=s.answer)
          self.assertEqual(s.bars(), {ref: [('dev', stage, verdict)]})

  def test_nobody_else_can_log_a_teammates_reply(self):
    for who in (PM, REV):
      with self.subTest(poster=NAMES[who]):
        s = self.request(LEADER, DEV)
        s.row(who, 55, 'build', msg=s.answer)
        self.assertEqual(s.bars(), {})
    s = self.request(REV, DEV)
    s.row(LEADER, 55, 'build', msg=s.answer)
    self.assertEqual(s.bars(leads=(OWNER, CONSUL)), {}, 'a former leader is not a lead')

  def test_a_leads_own_step_keeps_the_reply_as_evidence(self):
    for lead, body in ((CONSUL, 'Built.'), (LEADER, 'Built.'), (CONSUL, 'PASS on the tip'), (LEADER, 'PASS on the tip')):
      with self.subTest(lead=NAMES[lead], body=body):
        s = Story()
        s.answer = s.turn(DEV, s.turn(lead, s.say(OWNER, 1), 2, 10), 20, 50, body)
        s.turn(lead, s.answer, 51, 58, 'Staged, over to review.')
        ref = s.row(lead, 57, 'review', msg=s.answer)
        self.assertEqual(s.bars(), {ref: [(NAMES[lead], 'review', None)]})

  def test_a_lead_logs_a_verdict_the_reply_declares_even_during_an_own_turn(self):
    for lead in (CONSUL, LEADER):
      for body, stage, verdict, who in (
          ('@lead QA PASS on the exact tip', 'qa', 'passed', 'rev'), ('**HOLD**: the clamp', 'review', 'changes_requested', 'rev'),
          ('Built and pushed.', 'qa', 'passed', NAMES[lead])):
        with self.subTest(lead=NAMES[lead], body=body):
          s = Story()
          ask = s.turn(lead, s.say(OWNER, 1), 2, 10)
          reply = s.turn(REV, ask, 20, 50, body)
          s.turn(lead, reply, 51, 58, 'Thanks.')
          ref = s.row(lead, 57, stage, verdict, msg=reply)
          self.assertEqual(s.bars(), {ref: [(who, stage, verdict)]})

  def test_a_named_worker_settles_it(self):
    s = self.request(CONSUL, DEV)
    s.turn(CONSUL, s.answer, 51, 58)
    ref = s.row(CONSUL, 57, 'build', msg=s.answer, workers=[DEV])
    self.assertEqual(s.bars(), {ref: [('dev', 'build', None)]})
    s = self.request(CONSUL, DEV)                          # names one person, cites another
    s.turn(REV, s.answer, 51, 60)
    ref = s.row(CONSUL, 59, 'review', msg=s.answer, workers=[REV])
    self.assertEqual(s.bars(), {ref: [('rev', 'review', None)]})
    s = self.request(CONSUL, DEV)                          # the same, but the named person has no turn in this chat
    s.row(CONSUL, 100, 'review', msg=s.answer, workers=[REV])
    self.assertEqual(s.bars(), {})

  def test_a_teammates_own_row_comes_before_the_leads_log(self):
    for lead_first in (False, True):
      with self.subTest(lead_first=lead_first):
        s = self.request(REV, DEV)
        rows = [lambda: s.row(DEV, 49, 'build'), lambda: s.row(CONSUL, 50.1, 'qa', 'passed', msg=s.answer)]
        refs = [post() for post in (reversed(rows) if lead_first else rows)]
        self.assertEqual(s.bars(), {refs[1 if lead_first else 0]: [('dev', 'build', None)]})

  def test_the_usual_lane_of_a_lead_ignores_rows_they_logged_for_others(self):
    s = self.request(REV, DEV)
    s.row(LEADER, 55, 'qa', 'passed', msg=s.answer)
    quiet = s.turn(LEADER, s.say(OWNER, 100), 110, 130)    # a turn without a row
    lanes = {sp['to_mid']: ln['stage'] for ln in s.gantt()['lanes'] for sp in ln['spans']}
    self.assertEqual((lanes[quiet], lanes[s.answer]), ('build', 'qa'))

  def test_a_release_record_stays_with_the_releaser(self):
    s = self.request(CONSUL, DEV, 'Cleared for release.')
    s.row(DEV, 49, 'release', 'shipped', msg=s.ask, artifact_refs={'tag': 'v1', 'commit': 'abc1234'})
    self.assertEqual(s.bars(), {'v1': [('dev', 'release', 'shipped')]})
    s = self.request(REV, DEV)                             # the Owner logs what the releaser answered
    s.row(OWNER, 55, 'release', 'shipped', msg=s.answer, artifact_refs={'tag': 'v1', 'commit': 'abc1234'})
    self.assertEqual(s.bars(), {'v1': [('dev', 'release', 'shipped')]})

  def test_people_hidden_from_the_viewer_do_not_change_whose_bar_it_is(self):
    s = self.request(CONSUL, DEV)
    ref = s.row(DEV, 49, 'build', msg=s.ask)
    hidden = [{**e, 'actor': None, 'workers': []} for e in s.rows]
    people = {500: (DEV, [DEV])}
    visible = {OWNER, CONSUL}
    g = s.gantt(rows=hidden, history_people=people, visible_people_ids=visible)
    self.assertEqual([(ln['stage'], sp['source'], sp['ref'], sp['to_mid']) for ln in g['lanes'] for sp in ln['spans']],
                     [('build', 'record', ref, s.answer)])
    self.assertNotIn('dev', repr(g))


class RouteTests(ServerCase):
  """The same through the real routes, with the leader and the roles the database knows."""
  admin_guests = timeline_fixture.TimelineTests.admin_guests
  auth_guest = timeline_fixture.TimelineTests.auth_guest
  _enroll_guest = timeline_fixture.TimelineTests._enroll_guest
  _setup_project = timeline_fixture.TimelineTests._setup_project

  def setUp(self):
    timeline_fixture.TimelineTests.setUp(self)
    clear_gantt_cache()

  def answer(self, agent, tcid, asked, body, during=None):
    """`agent` takes `asked`, works a while, may post a row, and answers."""
    while True:
      lease = self.api(agent, 'POST', 'deliveries/claim?wait=0')
      self.assertTrue(lease.get('message'), f'message {asked} was never delivered')
      self.api(agent, 'POST', f"deliveries/{lease['lease_id']}/delivered")
      if lease['message']['id'] == asked:
        break
    self.clock.advance(300)
    out = during() if during else None
    self.clock.advance(5)
    return self.api(agent, 'POST', f'conversations/{tcid}/messages', {'body': body, 'reply_to_id': asked})['message']['id'], out

  def bars(self, who, tid):
    g = self.api(who, 'GET', f'tasks/{tid}/timeline')['gantt']
    return {(sp['actor_id'], ln['stage'], sp['verdict']) for ln in g['lanes'] for sp in ln['spans'] if sp['source'] == 'record'}

  def test_worker_leader_and_guest_views(self):
    o = self.owner()
    proj, pm, dev, qa = self._setup_project(o, 't490')
    guest = self._enroll_guest(o, 't490guest', project_ids=[proj['id']])
    task = self.api(o, 'POST', f"projects/{proj['id']}/tasks", {
      'title': 'Credit the worker', 'assignee_ids': [pm.pid, dev.pid, qa.pid], 'leader_principal_id': qa.pid})['task']
    tid, tcid = task['id'], task['conversation_id']
    post = lambda who, body: self.api(who, 'POST', f'tasks/{tid}/history', body)['timeline_entry']
    kick = self.api(o, 'POST', f'conversations/{tcid}/messages', {'body': f'@{qa.handle} please get this built'})['message']['id']
    brief, _ = self.answer(qa, tcid, kick, f'@{dev.handle} please build it')
    built, entry = self.answer(dev, tcid, brief, 'Built.', lambda: post(
      dev, {'stage': 'build', 'summary': 'Built it', 'source_message_id': brief}))
    self.assertEqual(([w['id'] for w in entry['workers']], entry['actor']['id'], entry['source_message_id']), ([dev.pid], dev.pid, brief))
    for viewer in (o, dev, pm, guest):
      self.assertEqual(self.bars(viewer, tid), {(dev.pid, 'build', None)})

    # The leader (not a Consul) logs the PM's review later, without a turn of their own.
    ask = self.api(o, 'POST', f'conversations/{tcid}/messages', {'body': f'@{pm.handle} please review it'})['message']['id']
    reviewed, _ = self.answer(pm, tcid, ask, 'Works on both phones.')
    self.clock.advance(600)
    post(qa, {'stage': 'review', 'summary': 'Phones checked', 'source_message_id': reviewed})
    want = {(dev.pid, 'build', None), (pm.pid, 'review', None)}
    for viewer in (o, dev, guest):
      self.assertEqual(self.bars(viewer, tid), want)

    # Leadership decides who may log for others, and a change shows at once.
    now = next(t for p in self.api(o, 'GET', 'projects')['projects'] for t in p['tasks'] if t['id'] == tid)
    self.api(o, 'PATCH', f'tasks/{tid}', {'leader_principal_id': dev.pid, 'expected_version': now['version']})
    self.assertEqual(self.bars(o, tid), {(dev.pid, 'build', None)})

  def test_a_guest_who_cannot_see_the_worker_gets_the_same_bar(self):
    o = self.owner()
    proj, pm, dev, qa = self._setup_project(o, 't490hid')
    guest = self._enroll_guest(o, 't490hidguest', project_ids=[proj['id']])
    task = self.api(o, 'POST', f"projects/{proj['id']}/tasks", {'title': 'Hidden worker', 'assignee_ids': [dev.pid, qa.pid]})['task']
    tid, tcid = task['id'], task['conversation_id']
    kick = self.api(o, 'POST', f'conversations/{tcid}/messages', {'body': f'@{qa.handle} start'})['message']['id']
    brief, _ = self.answer(qa, tcid, kick, f'@{dev.handle} please review it')
    self.answer(dev, tcid, brief, 'Done.', lambda: self.api(dev, 'POST', f'tasks/{tid}/history', {
      'stage': 'review', 'verdict': 'approved', 'summary': 'Reviewed', 'source_message_id': brief}))
    with self.app.db.tx() as c:
      c.execute("UPDATE principals SET status='revoked' WHERE id=?", (dev.pid,))
    clear_gantt_cache()
    g = self.api(guest, 'GET', f'tasks/{tid}/timeline')
    row = next(e for e in g['entries'] if e['summary'] == 'Reviewed')
    self.assertEqual((row['actor'], row['workers']), (None, []))
    spans = [(ln['stage'], sp['verdict'], sp['source']) for ln in g['gantt']['lanes'] for sp in ln['spans'] if sp['source'] == 'record']
    self.assertEqual(spans, [('review', 'approved', 'record')])
    self.assertNotIn(dev.handle, repr(g['gantt']))

  def test_leads_are_the_leader_every_consul_and_the_owner(self):
    o = self.owner()
    proj, pm, dev, qa = self._setup_project(o, 't490who')
    task = self.api(o, 'POST', f"projects/{proj['id']}/tasks", {
      'title': 'Who leads', 'assignee_ids': [pm.pid, dev.pid, qa.pid], 'leader_principal_id': dev.pid})['task']
    with self.app.db.tx() as c:
      c.execute("UPDATE principals SET role='consul' WHERE id=?", (qa.pid,))
    try:
      with self.app.db.lock:
        ids = _lead_ids(self.app.db.conn, {'id': task['id']})
      owner_id = self.app.db.one("SELECT id FROM principals WHERE kind='owner'")['id']
      self.assertEqual(ids & {pm.pid, dev.pid, qa.pid, owner_id}, {dev.pid, qa.pid, owner_id})
    finally:
      with self.app.db.tx() as c:
        c.execute('UPDATE principals SET role=NULL WHERE id=?', (qa.pid,))


if __name__ == '__main__':
  unittest.main()
