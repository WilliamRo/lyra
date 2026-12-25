"""Task #485: what the server says about the target of a widget's link.

LyraWidget.open adds no route. The board asks GET /messages/{id}/widget and then /messages/{id}/location, as it does for a
link in a chat, so these two answers are all a Guest's board can learn. Whatever a Guest may not open has to look like
something that does not exist: the same status, the same body and the same headers, in every kind of Guest session.

The widget state also says when its message was cancelled, so that a link shows the row and does not start the widget.
"""

import itertools
import json
from pathlib import Path
import unittest

TESTS = Path(__file__).resolve().parent
for path in (TESTS.parent, TESTS):
  if str(path) not in __import__('sys').path:
    __import__('sys').path.insert(0, str(path))

import test_guest_federation_b1 as b1  # noqa: E402  (module import: its TestCases do not run twice)

MISSING = 99999999
_round = itertools.count(1)                                        # tests in one class share a server: new names each time


class _LinkTargets(b1._GuestFederationBase):
  """One project the Guest was invited to and one they were not, each with a message and a widget."""

  def setUp(self):
    super().setUp()
    self.settings.watchdog_tick_sec = 0
    self.o, n = self.owner(), next(_round)
    self.clock.advance(610)
    self.ann, self.bob = self.agent(self.o, f'ann{n}'), self.agent(self.o, f'bob{n}')
    self.mine = self.api(self.o, 'POST', 'projects', {'name': f'Shared {n}', 'member_ids': [self.ann.pid, self.bob.pid]})['project']
    other = self.api(self.o, 'POST', 'projects', {'name': f'Private {n}', 'member_ids': [self.ann.pid]})['project']
    task = self.api(self.o, 'POST', f"projects/{self.mine['id']}/tasks", {
      'title': 'Shared task', 'assignee_ids': [self.ann.pid], 'status': 'in_progress'})['task']
    self.near, self.far = task['conversation_id'], other['conversation_id']
    self.guest = self._signup(self.o, f'gina{n}', project_ids=[self.mine['id']], can_message_agents=True)

  def sessions(self):
    """The Guest in this browser, with an API token, and through another org's board."""
    token = b1.Client(self.base, origin=None)
    token.token = self.api(self.guest, 'PATCH', 'me/guest-token', {'enabled': True})['token']
    joined, _ = self._shell_login(self.guest.username)
    return {'browser': self.guest, 'API token': token, 'joined org': joined}

  def say(self, who, conv, body):
    return self.api(who, 'POST', f'conversations/{conv}/messages', {'body': body})['message']['id']

  def make(self, who, conv, title, mode='live', **extra):
    body = dict({'html': '<b>x</b>', 'mode': mode, 'title': title, 'summary': title, 'body': title}, **extra)
    if mode == 'live':
      body.update(public={'n': 1}, **({} if who is self.ann else {'controller_principal_id': self.ann.pid}))
    return self.api(who, 'POST', f'conversations/{conv}/widgets', body, 201)['message']['id']

  def answer(self, client, mid, what):
    """Everything the caller can see of one answer, apart from the clock."""
    status, body = client.call('GET', f'/api/v1/messages/{mid}/{what}')
    head = {k.lower(): v for k, v in client.last_headers.items() if k.lower() != 'date'}
    return status, json.dumps(body, sort_keys=True), json.dumps(head, sort_keys=True)


class Task485OneAnswerTests(_LinkTargets):
  def pill(self):
    """The note a wakeup leaves in the Guest's own task chat (Task #472). Guests are not shown those."""
    self.checkin(self.ann, ('queue',), status={'busy': False}, capabilities={'widget_bot_wakes_v1': True})
    wake = self.api(self.ann, 'POST', 'wakeups', {'conversation_id': self.near, 'kind': 'time', 'delay_sec': 60}, 201)['wakeup']['id']
    self.clock.advance(65)
    self.assertTrue(self.app.sweep_wakeups())
    return self.app.db.one('SELECT message_id FROM agent_wakeups WHERE id=?', (wake,))[0]

  def test_forbidden_hidden_and_missing_targets_read_the_same(self):
    readable, widget = self.say(self.o, self.near, 'Hello'), self.make(self.ann, self.near, 'Near', quiet_actions=True)
    pill = self.pill()
    text = self.app.db.one('SELECT body FROM messages WHERE id=?', (pill,))[0]
    note = self.api(self.o, 'POST', f'messages/{pill}/comments', {
      'quote_text': text[:20], 'body': 'About it', 'highlight_color': 'amber'})['message']['id']
    quiet = self.api(self.o, 'POST', f'messages/{widget}/widget/actions', {
      'action': 'go', 'payload': {}, 'client_action_id': 'quiet-1', 'expected_rev': 1}, 202)['action']['action_message_id']
    targets = {
      'a message in a chat they are not in': self.say(self.o, self.far, 'Private'),
      'a widget in a chat they are not in': self.make(self.ann, self.far, 'Far'),
      'a wakeup note in their own chat': pill,
      'a comment on that note': note,
      "somebody's quiet action on a widget they can see": quiet,
      'nothing at all': MISSING,
    }
    # The rows are really there. A test that compares six missing numbers would prove nothing.
    for label, mid in targets.items():
      self.assertEqual(self.app.db.one('SELECT COUNT(*) FROM messages WHERE id=?', (mid,))[0], 0 if mid == MISSING else 1, label)
      self.assertEqual(self.o.call('GET', f'/api/v1/messages/{mid}/location')[0], 404 if mid == MISSING else 200, label)
    for who, client in self.sessions().items():
      for what, ok in (('widget', widget), ('location', readable)):
        with self.subTest(session=who, what=what):
          self.assertEqual(self.answer(client, ok, what)[0], 200)
          got = {label: self.answer(client, mid, what) for label, mid in targets.items()}
          self.assertEqual({status for status, _, _ in got.values()}, {404})
          self.assertEqual({label for label, a in got.items() if a != got['nothing at all']}, set())
          self.assertEqual(json.loads(got['nothing at all'][1])['error'], 'not_found')

  def test_a_plain_message_is_not_told_apart_when_asked_for_as_a_widget(self):
    """The board asks for the widget first. For a Guest, "that is no widget" is the same answer as "nothing there"."""
    readable = self.say(self.o, self.near, 'Hello')
    for who, client in self.sessions().items():
      with self.subTest(session=who):
        self.assertEqual(self.answer(client, readable, 'widget'), self.answer(client, MISSING, 'widget'))
    status, body = self.o.call('GET', f'/api/v1/messages/{readable}/widget')
    self.assertEqual((status, body['error']), (404, 'no_widget'))   # the Owner may read everything and is told

  def test_access_that_was_taken_away_ends_with_the_next_request(self):
    readable, widget = self.say(self.o, self.near, 'Hello'), self.make(self.ann, self.near, 'Near')
    sessions = self.sessions()
    for client in sessions.values():
      self.assertEqual((self.answer(client, widget, 'widget')[0], self.answer(client, readable, 'location')[0]), (200, 200))
    self.api(self.o, 'PATCH', f'admin/guests/{self.guest.pid}', {'project_ids': [], 'task_ids': []})
    for who, client in sessions.items():
      with self.subTest(session=who):
        for mid, what in ((widget, 'widget'), (readable, 'location'), (widget, 'location')):
          self.assertEqual(self.answer(client, mid, what), self.answer(client, MISSING, what))


class Task485CancelledWidgetTests(_LinkTargets):
  def cancelled(self, client, mid):
    return self.api(client, 'GET', f'messages/{mid}/widget').get('cancelled')

  def test_the_state_says_when_the_message_was_cancelled(self):
    for mode in ('static', 'live'):
      with self.subTest(mode=mode):
        # A mention waits for its agent, and until then the sender can take the message back.
        gone, kept = (self.make(self.o, self.near, f'{t} {mode}', mode, body=f'@{self.ann.handle} {t}') for t in ('Gone', 'Kept'))
        for client in (self.o, self.ann, self.guest):
          self.assertNotIn('cancelled', self.api(client, 'GET', f'messages/{gone}/widget'))
        self.api(self.o, 'POST', f'messages/{gone}/cancel', {'reason': 'Not needed'})
        self.assertEqual(self.app.db.one('SELECT state FROM messages WHERE id=?', (gone,))[0], 'cancelled')
        for client in (self.o, self.ann, self.guest):
          self.assertIs(self.cancelled(client, gone), True)
          self.assertNotIn('cancelled', self.api(client, 'GET', f'messages/{kept}/widget'))

  def test_a_widget_that_ended_is_not_a_cancelled_one(self):
    mid = self.make(self.ann, self.near, 'Over')
    self.api(self.ann, 'PATCH', f'messages/{mid}/widget', {'expected_rev': 1, 'ended': True})
    state = self.api(self.o, 'GET', f'messages/{mid}/widget')
    self.assertTrue(state['ended'])
    self.assertNotIn('cancelled', state)

  def test_a_cancelled_widget_out_of_reach_is_still_nothing_to_a_guest(self):
    mid = self.make(self.o, self.far, 'Far', body=f'@{self.ann.handle} Far')
    self.api(self.o, 'POST', f'messages/{mid}/cancel', {'reason': 'Not needed'})
    for who, client in self.sessions().items():
      with self.subTest(session=who):
        self.assertEqual(self.answer(client, mid, 'widget'), self.answer(client, MISSING, 'widget'))


if __name__ == '__main__':
  unittest.main()
