"""Task #463: repeated break-ins with a real Legatus host process and a scripted model, against this server."""

from pathlib import Path
import sys
import time
import unittest
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[2] / 'connectors' / 'legatus' / 'scripts'
if str(SCRIPTS) not in sys.path:
  sys.path.insert(0, str(SCRIPTS))

from lyra_server import break_in  # noqa: E402
import test_legatus_task215 as legatus  # noqa: E402
from test_task463 import png  # noqa: E402

WORDS = ('BASE', 'ONE', 'TWO', 'THREE', 'FOUR')


class Host(legatus.LoopbackPhase2Tests):

  def setUp(self):
    super().setUp()
    self.app.now = time.time            # a stop is held back for real seconds; the shared test clock stands still
    self.settle = mock.patch.object(break_in, 'STOP_SETTLE_SEC', .3)      # the file test puts the real time back
    self.settle.start()
    self.addCleanup(mock.patch.stopall)

  def turns(self, *plan):
    """'hang' works until it is stopped, 'reply' answers at once."""
    out = []
    for i, kind in enumerate(plan):
      say = {'update': {'sessionUpdate': 'agent_message_chunk', 'content': {'type': 'text', 'text': f'turn {i + 1}'}}}
      out.append([say, {'wait_cancel': True}] if kind == 'hang' else [say])
    self.fake([], turns=out)

  def up(self, limit=10):
    self.definition['coalesce_limit'] = limit
    self.save_config()
    self.start_host()
    self.wait_for(lambda: 'steer' in self.app.recipient_modes(self.pid))

  def post(self, body, mode='steer', chat=None, **extra):
    path = f'/api/v1/conversations/{chat}/messages' if chat else '/api/v1/messages'
    if not chat:
      extra['to'] = self.pid
    st, r = self.owner_client.call('POST', path, {'body': body, 'mode': mode, **extra})
    self.assertEqual(st, 200, r)
    return r['message']

  def view(self, m):
    return self.app.message_view(m['id'])

  def rows(self, m):
    return (self.view(m)['progress'] or {}).get('bullets') or []

  def working(self, m):
    self.wait_for(lambda: (self.view(m)['progress'] or {}).get('phase') == 'working')

  def started(self, m):
    self.wait_for(lambda: self.view(m)['state'] == 'delivered')
    self.working(m)
    time.sleep(.2)

  def begin(self, limit, *plan):
    self.turns(*plan)
    self.up(limit)
    base = self.send('BASE')
    self.started(base)
    return base

  def bodies(self):
    return [[w for w in WORDS if w in p] for p in self.prompts_in_trace()]

  def assert_settled(self, *msgs):
    """No Working Details and no stop request is left open."""
    self.wait_for(lambda: not any(self.view(m)['progress'] for m in msgs))
    left = "SELECT COUNT(*) FROM agent_steer WHERE principal_id=? AND status IN ('queued','interrupting','fallback_queued','running')"
    self.wait_for(lambda: self.app.db.one(left, (self.pid,))[0] == 0)

  def slow_files(self, sec):
    real = self.app.read_attachment
    def read(*a, **k):
      if not k.get('metadata_only'):
        time.sleep(sec)
      return real(*a, **k)
    self.app.read_attachment = read

  def image_id(self):
    me = self.app.db.one("SELECT * FROM principals WHERE kind='owner'")
    a = self.app.upload_attachment(me, png(), 'shot.png')
    return (a.get('attachment') or a)['id']


# Only the host helpers are wanted from the base class, not its tests.
for _name in dir(Host):
  if _name.startswith('test_'):
    setattr(Host, _name, None)
del _name, legatus


# One class per test: Fast CI keeps a small class in one shard, and each of these starts a host of its own.
class SeveralInARowTests(Host):

  def test_every_break_in_stops_the_one_before(self):
    base = self.begin(10, 'hang', 'hang', 'hang', 'hang', 'reply')
    msgs = [base]
    for word in WORDS[1:]:
      m = self.post(word)
      self.assertEqual((m['steer_status'], m['steer_interrupted']), ('queued', True))
      msgs.append(m)
      if word != 'FOUR':
        self.started(m)
        self.assertEqual([b['text'] for b in self.rows(m) if b.get('kind')], list(WORDS[1:WORDS.index(word) + 1]))
    self.wait_for(lambda: self.answers(m))
    self.assertEqual(self.bodies(), [[w] for w in WORDS])
    self.assertEqual([self.answers(x) for x in msgs], [[], [], [], [], ['turn 5']])
    self.assert_settled(*msgs)


class FileTests(Host):

  def test_no_message_is_lost_while_its_file_downloads(self):
    self.settle.stop()
    self.slow_files(1.2)
    self.turns('hang', 'hang', 'reply')
    self.up()
    base = self.post('BASE', mode='queue', attachment_ids=[self.image_id()])
    self.wait_for(lambda: self.view(base)['state'] == 'delivered')
    one = self.post('ONE', attachment_ids=[self.image_id()])       # the file of BASE has not arrived yet
    self.wait_for(lambda: self.view(one)['state'] == 'delivered')
    two = self.post('TWO')                                         # nor has the file of ONE
    self.wait_for(lambda: self.answers(two))
    self.assertEqual(self.bodies(), [['BASE'], ['ONE'], ['TWO']])
    self.assert_settled(base, one, two)


class TogetherTests(Host):

  def test_two_together_with_batching_and_one_by_one_without(self):
    for limit, prompts in ((10, [['BASE'], ['ONE', 'TWO']]), (1, [['BASE'], ['ONE'], ['TWO']])):
      with self.subTest(limit=limit):
        if limit == 1:
          self.doCleanups()
          self.tearDown()
          self.setUp()
        base = self.begin(limit, 'hang', *(['hang'] if limit == 1 else []), 'reply')
        one, two = self.post('ONE'), self.post('TWO')
        self.assertEqual(two['steer_status'], 'joined' if limit > 1 else 'fallback_queued')
        self.wait_for(lambda: self.answers(two))
        self.assertEqual(self.bodies(), prompts)
        self.assert_settled(base, one, two)


class OtherChatTests(Host):

  def test_the_chat_that_stopped_the_agent_goes_first(self):
    base = self.begin(10, 'hang', 'hang', 'reply', 'reply')
    st, pr = self.owner_client.call('POST', '/api/v1/projects', {'name': 'P463', 'member_ids': [self.pid]})
    self.assertEqual(st, 200, pr)
    one = self.post('ONE')
    two = self.post(f'@{self.h} TWO', chat=pr['project']['conversation_id'])
    self.started(one)
    three = self.post('THREE')
    self.wait_for(lambda: self.answers(two))
    self.assertEqual(self.bodies(), [['BASE'], ['ONE'], ['THREE'], ['TWO']])
    self.assert_settled(base, one, two, three)


class WithdrawnTests(Host):

  def test_withdrawn_before_it_was_read(self):
    base = self.begin(10, 'hang', 'reply')
    # Keep the agent from reading while the break-in is withdrawn.
    real = self.app.claim
    gate = {'shut': False}
    def claim(*a, **k):
      while gate['shut']:
        time.sleep(.02)
      return real(*a, **k)
    self.app.claim = claim
    gate['shut'] = True
    one = self.post('ONE')
    self.wait_for(lambda: self.app.db.one('SELECT status FROM agent_steer WHERE message_id=?', (one['id'],))[0] == 'interrupting')
    self.wait_for(lambda: (self.view(base)['progress'] or {}).get('summary') == 'Break in')
    st, r = self.owner_client.call('POST', f"/api/v1/messages/{one['id']}/cancel")
    self.assertEqual(st, 200, r)
    gate['shut'] = False
    self.assert_settled(base, one)
    two = self.send('TWO')
    self.wait_for(lambda: self.answers(two))
    self.assertEqual(self.bodies(), [['BASE'], ['TWO']])


if __name__ == '__main__':
  unittest.main()
