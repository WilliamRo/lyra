"""Task #487: a progress update without steps keeps the steps the board already shows, and a card that a connector
confirms from time to time stays fresh during a long tool call."""

from pathlib import Path
import sys
import unittest

TESTS_DIR = Path(__file__).resolve().parent
for _p in (str(TESTS_DIR.parent), str(TESTS_DIR)):
  if _p not in sys.path:
    sys.path.insert(0, _p)

from lyra_server.db import loads  # noqa: E402
from test_server import Client, PASSWORD, ServerCase  # noqa: E402
from test_task463 import BreakInCase  # noqa: E402

STALL = 'No ACP update for 10 minutes'
STEPS = [{'state': 'done', 'text': 'web/login.js', 'tag': 'read'},
         {'state': 'active', 'text': 'python train.py', 'tag': 'bash', 'summary': 'Train the model', 'full_text': 'python train.py --all'}]
OWNER = [{'state': 'active', 'text': 'python train.py --secret-run', 'tag': 'bash'}]


class ProgressCase(ServerCase):

  seq = 0

  def setUp(self):
    super().setUp()
    ProgressCase.seq += 1
    self.own = self.owner()
    self.bot = self.agent(self.own, f'quiet{ProgressCase.seq}')
    self.busy()

  def busy(self):
    self.checkin(self.bot, status={'busy': True})        # as Legatus does it: no times of its own

  def status(self):
    return self.board_agent(self.own, self.bot.pid)['presence']['effective_status']

  def deliver(self, mid):
    lease = self.claim(self.bot)
    self.assertEqual(lease['message']['id'], mid)
    self.api(self.bot, 'POST', f"deliveries/{lease['lease_id']}/delivered")
    self.clock.advance(5)
    return mid

  def dm(self):
    return self.deliver(self.api(self.own, 'POST', 'messages', {'to': self.bot.pid, 'body': 'Train it'})['message']['id'])

  def task_message(self, sender=None):
    if not hasattr(self, 'chat'):
      p = self.api(self.own, 'POST', 'projects', {'name': f'Quiet work {ProgressCase.seq}', 'member_ids': [self.bot.pid]})['project']
      self.task = self.api(self.own, 'POST', f"projects/{p['id']}/tasks", {'title': 'Train', 'assignee_ids': [self.bot.pid]})['task']
      self.chat = f"conversations/{self.task['conversation_id']}/messages"
    return self.api(sender or self.own, 'POST', self.chat, {'body': f'@{self.bot.handle} train it'})['message']['id']

  def put(self, mid, phase='working', **fields):
    self.clock.advance(3)
    return self.api(self.bot, 'PUT', f'messages/{mid}/progress', {'phase': phase, **fields})['progress']

  def card(self, mid):
    return self.app.message_view(mid, viewer=self.app.db.one("SELECT * FROM principals WHERE kind='owner'"))['progress']

  def owner_detail(self):
    row = self.app.db.one('SELECT * FROM owner_work_detail WHERE principal_id=?', (self.bot.pid,))
    if row is None or row['owner_progress_message_id'] is None:
      return None
    return row['owner_progress_message_id'], row['owner_progress_summary'], loads(row['owner_progress_bullets'])

  def progress_events(self, since):
    return [e['payload'] for e in self.app.events.since(since) if e['type'] == 'message_progress']


class OmittedStepsTests(ProgressCase):

  def check_keeps(self, mid, table):
    self.put(mid, summary='Training', bullets=STEPS)
    before = self.app.events.latest_id()
    for fields in ({'summary': STALL}, {'summary': STALL + '.', 'bullets': None}):
      answer = self.put(mid, unless_done=True, **fields)
      self.assertEqual((answer['summary'], answer['bullets']), (fields['summary'], STEPS))
      row = self.app.db.one(f'SELECT summary, bullets FROM {table} WHERE message_id=?', (mid,))
      self.assertEqual((row['summary'], loads(row['bullets'])), (fields['summary'], STEPS))
    self.assertEqual([(e['summary'], e['bullets']) for e in self.progress_events(before)], [(STALL, STEPS), (STALL + '.', STEPS)])
    self.assertEqual(self.card(mid)['bullets'], STEPS)
    # Other phases that are not the end keep them too.
    for phase in ('thinking', 'input_required'):
      self.assertEqual(self.put(mid, phase)['bullets'], STEPS)
    # A new list replaces the old one, an empty list clears it.
    self.assertEqual(self.put(mid, bullets=STEPS[:1])['bullets'], STEPS[:1])
    self.assertEqual(self.put(mid, summary='Plain')['bullets'], STEPS[:1])
    self.assertEqual(self.put(mid, summary='Plain', bullets=[])['bullets'], [])
    self.assertEqual(self.put(mid, summary=STALL)['bullets'], [])
    self.assertEqual(self.card(mid)['bullets'], [])

  def test_direct_message(self):
    self.check_keeps(self.dm(), 'message_progress')

  def test_group_delivery(self):
    self.check_keeps(self.deliver(self.task_message()), 'delivery_progress')

  def test_each_recipient_keeps_their_own_steps(self):
    other = self.agent(self.own, self.bot.handle + 'b')
    p = self.api(self.own, 'POST', 'projects', {'name': 'Two', 'member_ids': [self.bot.pid, other.pid]})['project']
    mid = self.api(self.own, 'POST', f"conversations/{p['conversation_id']}/messages",
                   {'body': f'@{self.bot.handle} @{other.handle} go'})['message']['id']
    self.deliver(mid)
    lease = self.claim(other)
    self.api(other, 'POST', f"deliveries/{lease['lease_id']}/delivered")
    self.put(mid, summary='Training', bullets=STEPS)
    self.clock.advance(3)
    self.assertIsNone(self.api(other, 'PUT', f'messages/{mid}/progress', {'phase': 'working', 'summary': 'x'})['progress']['bullets'])
    self.assertEqual(self.put(mid, summary=STALL)['bullets'], STEPS)

  def test_first_update_and_closed_cards_are_as_before(self):
    mid = self.dm()
    self.assertIsNone(self.put(mid, summary='Working')['bullets'])
    self.put(mid, bullets=STEPS)
    self.put(mid, 'done')
    self.assertIsNone(self.card(mid))
    self.assertIsNone(loads(self.app.db.one('SELECT bullets FROM message_progress WHERE message_id=?', (mid,))[0]))
    self.assertIsNone(self.api(self.bot, 'PUT', f'messages/{mid}/progress', {'phase': 'working', 'summary': STALL, 'unless_done': True})['progress'])
    # A card that was closed with steps starts anew.
    self.put(mid, 'done', bullets=STEPS)
    self.assertIsNone(self.put(mid, summary='Again')['bullets'])

  def test_invalid_steps_still_change_nothing(self):
    mid = self.dm()
    self.put(mid, bullets=STEPS)
    self.api(self.bot, 'PUT', f'messages/{mid}/progress', {'phase': 'working', 'bullets': [{'text': 'x'}]}, 422)
    self.assertEqual(self.card(mid)['bullets'], STEPS)


class OwnerDetailTests(ProgressCase):

  def guest_turn(self):
    self.task_message()
    self.deliver(self.app.db.one('SELECT MAX(id) FROM messages')[0])
    code = self.api(self.own, 'POST', 'admin/guests/invites', {
      'label': 'Guest', 'task_ids': [self.task['id']], 'can_message_agents': True})['code']
    guest = Client(self.base)
    self.api(guest, 'POST', 'auth/guest/signup', {'code': code, 'username': 'quiet-guest', 'password': PASSWORD})
    return guest, self.deliver(self.task_message(guest))

  def test_guest_turn_keeps_the_owners_richer_steps(self):
    guest, mid = self.guest_turn()
    coarse = [{'state': 'active', 'text': 'Ran a command'}]
    answer = self.api(self.bot, 'PUT', f'messages/{mid}/progress', {
      'phase': 'working', 'summary': 'Working', 'bullets': coarse, 'owner_progress': {'summary': 'Training', 'bullets': OWNER}})
    self.assertEqual(answer['progress_audience'], 'coarse')
    self.assertEqual(self.owner_detail(), (mid, 'Training', OWNER))
    # What installed hosts send when they report a stall: no steps, and no Owner steps either.
    self.assertEqual(self.put(mid, summary=STALL)['bullets'], coarse)
    self.assertEqual(self.owner_detail(), (mid, STALL, OWNER))
    # Owner steps left out of a given Owner part.
    self.put(mid, summary=STALL, owner_progress={'summary': 'Still training'})
    self.assertEqual(self.owner_detail(), (mid, 'Still training', OWNER))
    # New public steps without an Owner part are the newer truth, and empty lists clear.
    self.put(mid, summary='Working', bullets=coarse * 2)
    self.assertEqual(self.owner_detail(), (mid, 'Working', coarse * 2))
    self.put(mid, summary='Working', bullets=coarse, owner_progress={'summary': 'Training', 'bullets': []})
    self.assertEqual(self.owner_detail(), (mid, 'Training', []))
    # The guest never gets any of it.
    self.assertNotIn('progress', self.api(guest, 'GET', self.chat)['messages'][-1])
    self.put(mid, 'done')
    self.assertIsNone(self.owner_detail())

  def test_owner_turn(self):
    for mid in (self.dm(), self.deliver(self.task_message())):
      self.put(mid, summary='Training', bullets=STEPS, owner_progress={'summary': 'Training', 'bullets': OWNER})
      self.assertEqual(self.owner_detail(), (mid, 'Training', OWNER))
      self.put(mid, summary=STALL, owner_progress={'summary': STALL})
      self.assertEqual(self.owner_detail(), (mid, STALL, OWNER))
      # Without an Owner part the Owner reads the chat's own full steps, as before.
      self.put(mid, summary=STALL)
      self.assertIsNone(self.owner_detail())
      self.assertEqual(self.card(mid)['bullets'], STEPS)
      self.api(self.bot, 'POST', f'messages/{mid}/reply', {'body': 'ok'})

  def test_steps_of_another_message_are_never_taken_over(self):
    first = self.dm()
    self.put(first, summary='Training', bullets=STEPS, owner_progress={'summary': 'Training', 'bullets': OWNER})
    second = self.dm()               # the first one is still open
    self.assertEqual(self.owner_detail(), (first, 'Training', OWNER))
    self.put(second, summary='New', owner_progress={'summary': 'New'})
    self.assertIsNone(self.card(second)['bullets'])
    self.assertEqual(self.owner_detail(), (second, 'New', None))
    self.assertEqual(self.card(first)['bullets'], STEPS)


class BreakInStepsTests(BreakInCase):

  def test_carried_steps_stay_once(self):
    base = self.start_work()
    new = self.say('Stop, use the new design')
    self.stop(base['id'])
    self.clock.advance(3)
    self.read()
    carried = self.rows(new)
    self.assertEqual([b.get('kind') for b in carried], [None, None, 'break_in'])
    self.report(new['id'], 'working', None, None)            # the first update of a turn has no steps
    self.assertEqual(self.rows(new), carried)
    self.report(new['id'], 'working', 'Editing', [{'state': 'active', 'text': 'design.css', 'tag': 'edit'}])
    full = self.rows(new)
    self.assertEqual([b['text'] for b in full], [b['text'] for b in carried] + ['design.css'])
    for _ in range(3):
      self.clock.advance(3)
      self.report(new['id'], 'working', STALL, None)
      self.assertEqual(self.rows(new), full)
      owner = self.app.db.one('SELECT owner_progress_bullets FROM owner_work_detail WHERE principal_id=?', (self.bot.pid,))
      self.assertEqual([b['text'] for b in loads(owner[0])], [b['text'] for b in full])
    # An empty list clears the new turn's own steps only.
    self.clock.advance(3)
    self.report(new['id'], 'working', 'Editing', [])
    self.assertEqual(self.rows(new), carried)

  def test_stopping_after_a_report_without_steps(self):
    base = self.start_work()
    self.clock.advance(3)
    self.report(base['id'], 'working', STALL, None)
    self.say('Stop')
    self.stop(base['id'])
    self.assertEqual([(b['text'], b['state'], b.get('stopped')) for b in self.rows(base)],
                     [('web/login.js', 'done', None), ('web/login.js', 'done', True)])


class LongToolCardTests(ProgressCase):
  """A connector repeats the same card every two minutes while a tool runs."""

  def test_card_stays_open_and_fresh(self):
    limit = self.app.settings.progress_stale_sec
    mid = self.dm()
    card = {'summary': 'Training', 'bullets': STEPS, 'unless_done': True}
    self.put(mid, **card)
    shown, seen = self.clock(), self.app.events.latest_id()    # what an open board knows
    events = 0
    for second in range(0, 40 * 60, 15):
      self.clock.advance(15)
      self.busy()
      if second % 120 == 105:
        self.api(self.bot, 'PUT', f'messages/{mid}/progress', {'phase': 'working', **card})
      with self.app.db.tx() as c:
        self.app.sweep_progress(c, self.clock())
      for e in self.progress_events(seen):
        self.assertEqual((e['phase'], e['summary'], e['bullets']), ('working', 'Training', STEPS))
        shown, events = e['updated_at'], events + 1
      seen = self.app.events.latest_id()
      self.assertLess(self.clock() - shown, limit, 'an open board would say "Last update 5 min ago"')
      self.assertEqual(self.status(), 'working')
    self.assertFalse(self.card(mid)['stale'])
    self.assertEqual(self.card(mid)['bullets'], STEPS)
    self.assertLessEqual(events, 40 * 60 / (limit / 2), 'the same card is sent again only now and then')

  def test_a_silent_card_still_goes_stale_and_closes(self):
    mid = self.dm()
    self.put(mid, summary='Training', bullets=STEPS)
    states = {}
    for second in range(0, 40 * 60, 15):
      self.clock.advance(15)
      self.busy()
      with self.app.db.tx() as c:
        self.app.sweep_progress(c, self.clock())
      states.setdefault(self.status(), second)
    self.assertIn('stale', states)
    self.assertIsNone(self.card(mid))


if __name__ == '__main__':
  unittest.main()
