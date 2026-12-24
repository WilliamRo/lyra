"""Task #463: repeated break-ins, holding a stop back until the agent has the message, and Working Details that
continue across a break-in."""

from pathlib import Path
import struct
import sys
import threading
import time
import unittest
import zlib

TESTS_DIR = Path(__file__).resolve().parent
for _p in (str(TESTS_DIR.parent), str(TESTS_DIR)):
  if _p not in sys.path:
    sys.path.insert(0, _p)

from lyra_server import break_in  # noqa: E402
from lyra_server.db import loads  # noqa: E402
from test_server import ServerCase  # noqa: E402


def png():
  def chunk(kind, data):
    return struct.pack('>I', len(data)) + kind + data + struct.pack('>I', zlib.crc32(kind + data))
  return (b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', 8, 8, 8, 2, 0, 0, 0))
          + chunk(b'IDAT', zlib.compress((b'\0' + b'\x30\x60\x90' * 8) * 8)) + chunk(b'IEND', b''))


class BreakInCase(ServerCase):

  seq = 0

  def setUp(self):
    super().setUp()
    BreakInCase.seq += 1
    self.n = f'{type(self).__name__.lower()[:6]}{BreakInCase.seq}'
    self.own = self.owner()
    self.bot = self.agent(self.own, 'bot' + self.n)
    self.busy()

  # --- the agent's side ----------------------------------------------------

  def busy(self, active=None, steer=True, **caps):
    status = {'busy': True, 'activity': {'state': 'busy', 'turn_started_at': self.clock()}}
    extra = {'active_message_id': active} if active else {}
    self.checkin(self.bot, modes=['queue', 'jump', 'steer'],
                 capabilities={'steer': steer, 'images': True, 'files': True, **caps}, status=status, **extra)

  def claim_items(self, limit=10):
    if limit == 1:
      got = self.claim(self.bot)
      return [got] if got.get('message') else []
    return self.api(self.bot, 'POST', f'deliveries/claim?wait=0&limit={limit}&coalesce_conv=1').get('items') or []

  def read(self, limit=10):
    """Claim and confirm, as a connector does. Returns the message ids."""
    items = self.claim_items(limit)
    if len(items) == 1:
      self.api(self.bot, 'POST', f"deliveries/{items[0]['lease_id']}/delivered")
    elif items:
      self.api(self.bot, 'POST', 'deliveries/ack-batch', {
        'leases': [{'lease_id': i['lease_id'], 'outcome': 'delivered'} for i in items], 'anchor_lease_id': items[-1]['lease_id']})
    ids = [i['message']['id'] for i in items]
    if ids:
      self.busy(active=ids[-1])
    return ids

  def signal(self):
    return self.api(self.bot, 'GET', 'me')['steer_control']['request']

  def begin_stop(self):
    req = self.signal()
    self.assertIsNotNone(req, 'no stop request')
    self.api(self.bot, 'POST', 'me/steer/ack', {'request_id': req['request_id'], 'status': 'interrupting'})
    return req['message_id']

  def report(self, mid, phase, summary=None, bullets=None):
    body = {'phase': phase, 'summary': summary, 'bullets': bullets, 'unless_done': phase == 'working'}
    if phase == 'working':
      body['owner_progress'] = {'summary': summary, 'bullets': bullets}
    self.api(self.bot, 'PUT', f'messages/{mid}/progress', body)

  def stop(self, mid):
    """What a connector reports while it stops the turn on message `mid`."""
    got = self.begin_stop()
    self.report(mid, 'working', 'Break in', [{'state': 'active', 'text': 'Break in'}])
    self.report(mid, 'done')
    return got

  # --- the sender's side -----------------------------------------------------

  def say(self, body, who=None, mode='steer', chat=None, **extra):
    path = f'conversations/{chat}/messages' if chat else 'messages'
    if not chat:
      extra['to'] = self.bot.pid
    return self.api(who or self.own, 'POST', path, {'body': body, 'mode': mode, **extra})['message']

  def senator(self):
    s = self.agent(self.own, 'sen' + self.n)
    self.api(self.own, 'POST', 'senate/senators', {'principal_id': s.pid})
    return s

  def project(self, *members):
    p = self.api(self.own, 'POST', 'projects', {'name': 'Team ' + self.n, 'member_ids': [self.bot.pid, *members]})['project']
    return p['conversation_id']

  def image(self):
    me = self.app.db.one("SELECT * FROM principals WHERE kind='owner'")
    a = self.app.upload_attachment(me, png(), 'shot.png')
    return (a.get('attachment') or a)['id']

  def view(self, m):
    return self.app.message_view(m['id'])

  def label(self, m):
    v = self.view(m)
    return v['steer_status'], v['steer_interrupted']

  def rows(self, m):
    return (self.view(m)['progress'] or {}).get('bullets') or []

  def start_work(self, body='Fix the login page', chat=None, steps=None):
    m = self.say(body, mode='queue', chat=chat)
    self.assertEqual(self.read(), [m['id']])
    self.clock.advance(10)
    self.report(m['id'], 'working', 'Editing', steps or [
      {'state': 'done', 'text': 'web/login.js', 'tag': 'read'}, {'state': 'active', 'text': 'web/login.js', 'tag': 'edit'}])
    return m


class RepeatedBreakInTests(BreakInCase):

  def test_two_unread_break_ins_are_read_together(self):
    base = self.start_work()
    one, two = self.say('Stop, use the new design'), self.say('And keep the old colours')
    self.assertEqual(self.label(one), ('queued', True))
    self.assertEqual(self.label(two), ('joined', False))
    self.assertEqual(self.stop(base['id']), one['id'])
    self.assertEqual(self.read(), [one['id'], two['id']])
    self.assertEqual((self.label(one), self.label(two)), (('running', True), ('joined', False)))
    self.assertIsNone(self.signal())

  def test_without_batching_the_second_is_queued_next_then_stops_the_first(self):
    base = self.start_work()
    self.read(limit=1)
    one, two = self.say('one'), self.say('two')
    self.assertEqual(self.label(two), ('fallback_queued', False))
    self.stop(base['id'])
    last = self.app.events.latest_id()
    self.assertEqual(self.read(limit=1), [one['id']])
    self.assertEqual(self.label(two), ('queued', True))
    told = self.app.db.all("SELECT type FROM events WHERE id>? AND type='message_state' AND payload LIKE ?", (last, f'%"id":{two["id"]},%'))
    self.assertTrue(told, 'boards are not told that the label changed')
    self.clock.advance(break_in.STOP_SETTLE_SEC + .1)
    self.assertEqual(self.signal()['message_id'], two['id'])

  def test_the_agent_starts_before_its_presence_says_so(self):
    self.checkin(self.bot, modes=['queue', 'jump', 'steer'], capabilities={'steer': True}, status={'busy': False})
    one, two = self.say('one'), self.say('two')
    item = self.claim(self.bot)
    self.assertEqual(item['message']['id'], one['id'])
    self.api(self.bot, 'POST', f"deliveries/{item['lease_id']}/delivered")
    self.assertEqual(self.label(two), ('queued', True))

  def test_owner_stops_their_own_running_break_in_every_time(self):
    base = self.start_work()
    before = base['id']
    seen = []
    for body in ('one', 'two', 'three', 'four'):
      m = self.say(body)
      self.assertEqual(self.label(m), ('queued', True))
      self.clock.advance(2)
      self.assertEqual(self.signal()['priority'], 4)         # above the 3 of the break-in it stops
      self.assertEqual(self.stop(before), m['id'])
      self.assertEqual(self.read(), [m['id']])
      self.report(m['id'], 'working', 'Step ' + body, [{'state': 'active', 'text': 'step ' + body}])
      before = m['id']
      seen.append(m)
    self.assertEqual([self.label(m)[0] for m in seen], ['applied', 'applied', 'applied', 'running'])
    self.assertEqual(self.read(), [], 'a stopped job must not start again by itself')

  def test_agent_that_cannot_be_stopped(self):
    self.busy(steer=False)
    self.start_work()
    self.busy(steer=False)
    one, two = self.say('one'), self.say('two')
    self.assertEqual((self.label(one), self.label(two)), (('fallback_queued', False), ('joined', False)))
    self.assertIsNone(self.signal())
    self.assertEqual(self.read(), [one['id'], two['id']])

  def test_senator_never_stops_their_own_break_in_and_has_a_limit(self):
    sen = self.senator()
    self.start_work()
    one = self.say('one', who=sen)
    self.assertEqual((self.label(one), self.signal()['priority']), (('queued', True), 2))
    self.read()
    self.clock.advance(5)
    more = [self.say(f'more {i}', who=sen) for i in range(break_in.FOLLOWUP_MAX)]
    self.assertFalse(any(self.view(m)['steer_interrupted'] for m in more))
    self.assertIsNone(self.signal())
    err = self.api(sen, 'POST', 'messages', {'to': self.bot.pid, 'body': 'too many', 'mode': 'steer'}, expected=409)
    self.assertEqual(err['error'], 'steer_already_open')
    owner = self.say('from the Owner')
    self.assertEqual(self.label(owner), ('queued', True))
    self.assertEqual(self.read(limit=1), [owner['id']])

  def test_owner_and_senator_break_ins_are_never_read_as_one(self):
    sen = self.senator()
    chat = self.project(sen.pid)
    at = f'@bot{self.n} '
    a, b, c = self.say(at + 'one', chat=chat), self.say(at + 'two', who=sen, chat=chat), self.say(at + 'three', chat=chat)
    self.assertEqual(self.read(), [a['id'], c['id']])
    self.assertEqual(self.read(), [b['id']])

  def test_the_message_that_stopped_the_agent_is_read_first(self):
    chat = self.project()
    one = self.say('dm one')
    other = self.say(f'@bot{self.n} other chat', chat=chat)
    self.assertEqual(self.label(other), ('fallback_queued', False))
    self.assertEqual(self.read(), [one['id']])
    self.clock.advance(2)
    self.assertIsNone(self.signal(), 'a waiting break-in in another chat must not stop this turn by itself')
    three = self.say('dm again')
    work = self.api(self.own, 'GET', f'admin/principals/{self.bot.pid}/work')
    self.assertEqual([w['message_id'] for w in work['waiting']], [three['id'], other['id']])
    self.assertEqual(self.stop(one['id']), three['id'])
    self.assertEqual(self.read(), [three['id']])
    self.assertEqual(self.read(), [other['id']])

  def test_an_older_waiting_one_never_stops_a_newer_one(self):
    chat = self.project()
    at = f'@bot{self.n} '
    dm = self.say('dm')
    older = self.say(at + 'older', chat=chat)
    self.assertEqual(self.read(), [dm['id']])
    self.clock.advance(2)
    newer = self.say(at + 'newer', chat=chat)
    self.assertEqual(self.stop(dm['id']), newer['id'])
    self.assertEqual(self.read(), [newer['id']])
    self.clock.advance(5)
    self.assertIsNone(self.signal(), 'the older one must not stop the newer one')
    self.assertEqual(self.label(older), ('fallback_queued', False))
    self.report(newer['id'], 'done')
    self.assertIsNone(self.view(newer)['progress'])
    self.assertEqual(self.read(), [older['id']])

  def test_owner_overtakes_a_senator_who_stopped_the_agent(self):
    sen = self.senator()
    chat = self.project(sen.pid)
    at = f'@bot{self.n} '
    base = self.start_work(at + 'work', chat=chat)
    first = self.say(at + 'senator', who=sen, chat=chat)
    self.stop(base['id'])
    mine = self.say(at + 'owner', chat=chat)
    self.assertEqual(self.read(), [mine['id']])
    self.report(mine['id'], 'done')
    self.assertIsNone(self.view(mine)['progress'], 'this turn ended by itself')
    self.assertEqual(self.read(), [first['id']])

  def test_an_older_waiting_one_does_not_keep_a_stopped_card_open(self):
    chat = self.project()
    at = f'@bot{self.n} '
    dm = self.say('dm')
    older = self.say(at + 'older', chat=chat)
    self.assertEqual(self.read(), [dm['id']])
    self.clock.advance(2)
    newer = self.say(at + 'newer', chat=chat)
    self.stop(dm['id'])
    self.assertEqual(self.read(), [newer['id']])
    self.clock.advance(2)
    last = self.say(at + 'last', chat=chat)
    self.assertEqual(self.stop(newer['id']), last['id'])
    self.assertIsNotNone(self.view(newer)['progress'], 'its steps wait for the last one')
    self.api(self.own, 'POST', f"messages/{last['id']}/cancel")
    self.assertIsNone(self.view(newer)['progress'], 'the older one never takes these steps over')
    self.assertEqual(self.read(), [older['id']])

  def test_steer_endpoint_without_a_request_of_its_own(self):
    self.start_work()
    path = f'admin/principals/{self.bot.pid}/steer'
    one = self.api(self.own, 'POST', path, {'body': 'one', 'client_msg_id': 'k1-' + self.n})
    self.assertTrue(one['steer']['request_id'].startswith('st_'))
    for _ in range(2):         # the repeated submit gives the same answer
      two = self.api(self.own, 'POST', path, {'body': 'two', 'client_msg_id': 'k2-' + self.n})
      self.assertEqual((two['steer']['request_id'], two['steer']['status'], two['steer']['did_interrupt']), (None, 'joined', False))
    self.assertEqual(self.app.db.one('SELECT count(*) FROM agent_steer WHERE principal_id=?', (self.bot.pid,))[0], 1)

  def test_many_tabs_at_once_make_one_request(self):
    self.start_work()
    me = self.app.db.one("SELECT * FROM principals WHERE kind='owner'")
    out = []
    def send(i):
      out.append(self.app.send(me, to=self.bot.pid, body=f't{i}', mode='steer')['message']['steer_status'])
    ts = [threading.Thread(target=send, args=(i,)) for i in range(8)]
    for t in ts:
      t.start()
    for t in ts:
      t.join()
    self.assertEqual(sorted(out), ['joined'] * 7 + ['queued'])
    self.assertEqual(len(self.read()), 8)


class WithdrawnBreakInTests(BreakInCase):

  def cancel(self, m):
    self.api(self.own, 'POST', f"messages/{m['id']}/cancel")

  def test_the_next_one_takes_over_the_stop(self):
    base = self.start_work()
    one, two = self.say('one'), self.say('two')
    self.cancel(one)
    self.assertEqual((self.label(two), self.signal()['message_id']), (('queued', True), two['id']))
    three = self.say('three')
    self.stop(base['id'])
    self.cancel(two)                              # the agent is already stopping
    self.assertEqual(self.label(three), ('interrupting', True))
    self.assertIsNotNone(self.view(base)['progress'], 'the card waits for the break-in that is left')
    self.assertEqual(self.read(), [three['id']])
    self.assertEqual([b['text'] for b in self.rows(three)], ['web/login.js', 'web/login.js', 'three'])

  def test_card_closes_when_none_is_left(self):
    base = self.start_work()
    one = self.say('one')
    self.stop(base['id'])
    self.assertEqual(self.view(base)['progress']['phase'], 'working')
    self.cancel(one)
    self.assertIsNone(self.view(base)['progress'])
    self.assertIsNone(self.signal())
    self.assertEqual(self.read(), [])

  def test_withdrawn_before_the_agent_stopped_leaves_its_card_open(self):
    self.start_work()
    one = self.say('one')
    self.read()
    # The connector titles a break-in turn "Break in" when a step has no better name.
    self.report(one['id'], 'working', 'Break in', [{'state': 'active', 'text': 'make test', 'tag': 'execute'}])
    self.clock.advance(5)
    two = self.say('two')
    self.cancel(two)
    self.assertEqual(self.rows(one)[-1]['text'], 'make test')
    self.report(one['id'], 'working', 'Testing', [{'state': 'active', 'text': 'make lint', 'tag': 'execute'}])
    self.assertEqual(self.rows(one)[-1]['text'], 'make lint')

  def test_unconfirmed_delivery_does_not_block_the_next_break_in(self):
    base = self.start_work()
    one = self.say('one')
    self.stop(base['id'])
    item = self.claim_items()[0]
    self.api(self.bot, 'POST', f"deliveries/{item['lease_id']}/unconfirmed", {'reason': 'lost'})
    self.assertEqual(self.view(one)['state'], 'unconfirmed')
    self.assertIsNone(self.view(base)['progress'])
    self.busy()
    self.assertEqual(self.label(self.say('two')), ('queued', True))


class HoldTests(BreakInCase):
  """A connector confirms a message first and downloads its files after that. A stop in between loses the message."""

  def with_file(self, body='see the picture', mode='steer'):
    m = self.say(body, mode=mode, attachment_ids=[self.image()])
    self.assertEqual(self.read(), [m['id']])
    return m, m['attachments'][0]['id']

  def held(self):
    with self.app.db.lock:
      return self.app._steer_request(self.app.db.conn, self.bot.pid)[1]

  def test_waits_for_the_download(self):
    self.start_work()
    _one, aid = self.with_file()
    two = self.say('two')
    self.assertEqual(self.label(two), ('queued', True))
    self.assertIsNone(self.signal())
    self.clock.advance(5)
    with self.app.agent_file_read(self.bot.pid, aid):      # a slow line
      self.clock.advance(25)
      self.assertIsNone(self.signal(), 'the file is on its way')
    self.assertIsNone(self.signal(), 'the file still has to reach the model')
    self.clock.advance(break_in.STOP_SETTLE_SEC + .1)
    self.assertEqual(self.signal()['message_id'], two['id'])

  def test_the_real_download_ends_the_wait(self):
    self.start_work()
    _one, aid = self.with_file()
    self.say('two')
    st, raw = self.bot.call('GET', f'/api/v1/attachments/{aid}')
    self.assertEqual((st, raw), (200, png()))
    self.assertLess(self.held(), break_in.STOP_SETTLE_SEC + .1)
    self.clock.advance(break_in.STOP_SETTLE_SEC + .1)
    self.assertIsNotNone(self.signal())

  def test_a_thumbnail_or_the_details_do_not_count(self):
    self.start_work()
    _one, aid = self.with_file()
    self.say('two')
    self.own.call('GET', f'/api/v1/attachments/{aid}')      # the Owner's board shows the picture
    self.assertGreater(self.held(), 15)
    for part in ('metadata', 'thumb', 'view'):
      self.assertEqual(self.bot.call('GET', f'/api/v1/attachments/{aid}?{part}=1')[0], 200)
      self.assertGreater(self.held(), 15, part)
    self.bot.call('GET', f'/api/v1/attachments/{aid}')
    self.assertLess(self.held(), break_in.STOP_SETTLE_SEC + .1)

  def test_gives_up_when_the_file_is_never_fetched(self):
    self.start_work()
    self.with_file()
    self.say('two')
    self.clock.advance(break_in.STOP_FILE_WAIT_SEC - 1)
    self.assertIsNone(self.signal())
    self.clock.advance(1.1)
    self.assertIsNotNone(self.signal())

  def test_gives_up_on_a_stuck_download(self):
    self.start_work()
    _one, aid = self.with_file()
    self.say('two')
    with self.app.agent_file_read(self.bot.pid, aid):
      self.clock.advance(break_in.STOP_HOLD_MAX_SEC - 1)
      self.assertIsNone(self.signal())
      self.clock.advance(1.1)
      self.assertIsNotNone(self.signal())

  def test_the_limit_counts_for_all_files_together(self):
    self.start_work()
    one = self.say('see the pictures', attachment_ids=[self.image() for _ in range(3)])
    self.assertEqual(self.read(), [one['id']])
    self.say('two')
    first, second, third = (a['id'] for a in one['attachments'])
    for aid in (first, second):
      with self.app.agent_file_read(self.bot.pid, aid):
        self.clock.advance(25)
        self.assertIsNone(self.signal())
      self.assertIsNone(self.signal(), 'the next file is still missing')
    with self.app.agent_file_read(self.bot.pid, third):
      self.clock.advance(break_in.STOP_HOLD_MAX_SEC - 50 - 1)
      self.assertIsNone(self.signal())
      self.clock.advance(1.1)
      self.assertIsNotNone(self.signal(), 'the limit starts at the confirmation, not again with each file')

  def test_does_not_wait_for_a_file_the_model_cannot_take(self):
    self.start_work()
    one = self.say('see the picture', attachment_ids=[self.image()])
    self.assertEqual(self.read(), [one['id']])
    self.busy(active=one['id'], images=False)
    self.say('two')
    self.clock.advance(break_in.STOP_SETTLE_SEC + .1)
    self.assertIsNotNone(self.signal())

  def test_ordinary_message_with_a_file_is_safe_too(self):
    self.with_file(mode='queue')
    self.say('stop')
    self.assertIsNone(self.signal())
    self.clock.advance(break_in.STOP_FILE_WAIT_SEC + .1)
    self.assertIsNotNone(self.signal())

  def test_ordinary_message_without_a_file_is_stopped_at_once(self):
    self.start_work()
    self.say('stop')
    self.assertIsNotNone(self.signal())

  def test_an_answered_message_holds_nothing_back(self):
    chat = self.project()
    for where in (None, chat):
      m = self.say(f'@bot{self.n} one', chat=where)
      self.read()
      self.api(self.bot, 'POST', f"messages/{m['id']}/reply", {'body': 'ok'})
      job = self.say(f'@bot{self.n} long job', mode='queue', chat=where)
      self.read()
      new = self.say(f'@bot{self.n} two', chat=where)
      self.assertEqual((self.signal() or {}).get('message_id'), new['id'])      # no time has passed since `one`
      self.stop(job['id'])
      self.read()
      self.api(self.bot, 'POST', f"messages/{new['id']}/reply", {'body': 'ok'})

  def test_a_waiting_connector_hears_of_the_stop_when_the_hold_ends(self):
    self.start_work()
    _one, aid = self.with_file()
    two = self.say('two')
    got = []
    t = threading.Thread(target=lambda: got.append(self.api(self.bot, 'GET', 'me/control/wait?wait=8&cursor=none')))
    t.start()
    time.sleep(.3)
    with self.app.agent_file_read(self.bot.pid, aid):
      pass
    self.clock.advance(break_in.STOP_SETTLE_SEC + .1)
    t.join(4)
    self.assertFalse(t.is_alive(), 'the end of the download must wake it, not the end of the longer wait')
    self.assertEqual(got[0]['steer']['message_id'], two['id'])

  def test_a_waiting_connector_hears_that_the_next_one_may_stop_it(self):
    for batch in (False, True):                  # a connector confirms in either way
      with self.subTest(batch=batch):
        base = self.start_work()
        one, two = self.say('one'), self.say('two')
        self.stop(base['id'])
        item = self.claim_items(1)[0]
        self.assertEqual(item['message']['id'], one['id'])
        heard = []

        def listen(cursor):
          while not heard:
            got = self.api(self.bot, 'GET', f'me/control/wait?wait=8&cursor={cursor}')
            cursor = got['cursor']
            if (got['steer'] or {}).get('message_id') == two['id']:
              heard.append(time.monotonic())

        t = threading.Thread(target=listen, args=(self.api(self.bot, 'GET', 'me/control/wait?wait=0')['cursor'],))
        t.start()
        time.sleep(.3)
        lease = item['lease_id']
        if batch:
          self.api(self.bot, 'POST', 'deliveries/ack-batch', {
            'leases': [{'lease_id': lease, 'outcome': 'delivered'}], 'anchor_lease_id': lease})
        else:
          self.api(self.bot, 'POST', f'deliveries/{lease}/delivered')
        self.clock.advance(break_in.STOP_SETTLE_SEC + .1)
        t.join(3)
        self.assertTrue(heard, 'the confirmation must wake it: by itself it looks again only every 5 s')
        self.stop(one['id'])
        self.assertEqual(self.read(), [two['id']])
        self.report(two['id'], 'done')
        self.clock.advance(60)


class ContinuedDetailsTests(BreakInCase):

  def test_steps_stay_and_one_row_marks_each_break_in(self):
    base = self.start_work()
    picked_up = self.view(base)['delivered_at']
    one, two = self.say('Stop, use the **new** design'), self.say('And keep the old colours')
    self.stop(base['id'])
    held = self.view(base)['progress']
    self.assertEqual((held['phase'], held['summary']), ('working', 'Break in'))
    self.assertEqual([(b['state'], b.get('stopped')) for b in held['bullets']], [('done', None), ('done', True)])
    self.clock.advance(3)
    self.read()
    self.assertIsNone(self.view(base)['progress'], 'only one card may be open')
    rows = self.rows(two)               # the newest message carries the card
    self.assertEqual([(b.get('kind'), b['text']) for b in rows], [
      (None, 'web/login.js'), (None, 'web/login.js'), ('break_in', 'Stop, use the new design'), ('break_in', 'And keep the old colours')])
    self.assertEqual([b.get('message_id') for b in rows[2:]], [one['id'], two['id']])
    self.assertEqual({b['since'] for b in rows[2:]}, {picked_up})
    self.report(two['id'], 'working', 'Break in', [{'state': 'done', 'text': 'Break in'}, {'state': 'active', 'text': 'design.css', 'tag': 'edit'}])
    rows = self.rows(two)
    self.assertEqual([b['text'] for b in rows[2:]], ['Stop, use the new design', 'And keep the old colours', 'design.css'])
    # A second break-in: the card grows, and the clock still starts at the first message.
    self.clock.advance(20)
    three = self.say('Check the phone layout too')
    self.stop(two['id'])
    self.read()
    rows = self.rows(three)
    self.assertEqual([b.get('kind') or b.get('stopped') for b in rows], [None, True, 'break_in', 'break_in', True, 'break_in'])
    self.assertEqual(rows[-1]['since'], picked_up)
    self.api(self.bot, 'POST', f"messages/{three['id']}/reply", {'body': 'done'})
    self.assertEqual([self.view(m)['progress'] for m in (base, one, two, three)], [None] * 4)

  def test_keeps_the_newest_steps(self):
    m = self.start_work(steps=[{'state': 'done', 'text': f'step {i}'} for i in range(12)])
    for turn in range(4):
      new = self.say(f'break {turn}')
      self.clock.advance(2)
      self.stop(m['id'])
      self.read()
      self.report(new['id'], 'working', 'x', [{'state': 'done', 'text': f'{turn}.{i}'} for i in range(12)])
      m = new
    rows = self.rows(m)
    self.assertEqual(len(rows), break_in.CARRIED_STEPS + 1 + 12)
    self.assertEqual(rows[-1]['text'], '3.11')
    self.assertEqual(rows[-13]['text'], 'break 3')

  def test_full_commands_stay_within_the_packet_limit(self):
    from lyra_server.progress import MAX_PACKET_FULL_TEXT
    big = lambda t: [{'state': 'done', 'text': f'{t}{i}', 'tag': 'execute', 'full_text': f'{t}{i} ' + 'x' * 1900} for i in range(12)]
    base = self.start_work(steps=big('a'))
    one = self.say('one')
    self.stop(base['id'])
    self.read()
    self.report(one['id'], 'working', 'x', big('b'))
    rows = loads(self.app.db.one('SELECT bullets FROM message_progress WHERE message_id=?', (one['id'],))['bullets'])
    self.assertLessEqual(sum(len(b.get('full_text', '')) for b in rows), MAX_PACKET_FULL_TEXT)
    self.assertIn('full_text', rows[-1])

  def test_work_stopped_in_another_chat(self):
    chat = self.project()
    base = self.start_work()
    self.say(f'@bot{self.n} the notes are wrong', chat=chat)
    self.begin_stop()
    self.report(base['id'], 'working', 'Break in', [{'state': 'active', 'text': 'Break in'}])
    self.report(base['id'], 'done')
    self.assertIsNone(self.view(base)['progress'], 'nothing continues this card')
    mid = self.read()[0]
    self.assertEqual(self.app.db.one('SELECT bullets FROM delivery_progress WHERE message_id=?', (mid,))['bullets'], None)
    self.report(mid, 'working', 'Break in', [{'state': 'done', 'text': 'Break in'}, {'state': 'active', 'text': 'notes.md', 'tag': 'edit'}])
    now = self.api(self.own, 'GET', f'admin/principals/{self.bot.pid}/work')['now']
    for prog in (now['progress'], now['owner_progress']):
      self.assertEqual([(b.get('kind'), b['text'], b.get('from')) for b in prog['bullets']], [
        ('break_in', f'@bot{self.n} the notes are wrong', 'your direct message'), (None, 'notes.md', None)])

  def test_a_comment_thread_is_a_chat_of_its_own(self):
    base = self.start_work()
    path = f"messages/{base['id']}/comments"
    tid = self.api(self.own, 'POST', path, {'quote_text': 'login page', 'body': 'which one?', 'mode': 'steer'})['thread']['id']
    self.begin_stop()
    self.report(base['id'], 'working', 'Break in', [{'state': 'active', 'text': 'Break in'}])
    self.report(base['id'], 'done')
    self.assertIsNone(self.view(base)['progress'], 'nothing continues this card')
    first = self.read()[0]
    self.assertEqual(self.app.db.one('SELECT comment_thread_id FROM messages WHERE id=?', (first,))[0], tid)
    self.assertEqual(self.rows({'id': first}), [])
    self.report(first, 'working', 'Looking', [{'state': 'active', 'text': 'login.html', 'tag': 'read'}])
    self.clock.advance(5)
    again = self.api(self.own, 'POST', f'comments/{tid}/messages', {'body': 'the old one', 'mode': 'steer'})['message']
    self.stop(first)
    self.assertEqual(self.read(), [again['id']])
    self.assertEqual([(b.get('kind'), b['text']) for b in self.rows(again)], [(None, 'login.html'), ('break_in', 'the old one')])

  def test_guests_see_the_newest_steps_and_never_the_rows(self):
    from lyra_server.progress import coarse_progress
    base = self.start_work(steps=[{'state': 'active', 'text': 'Read a file'}] + [{'state': 'done', 'text': 'Used a tool'}] * 11)
    one = self.say('a private remark')
    self.stop(base['id'])
    self.read()
    self.report(one['id'], 'working', 'secret plan', [{'state': 'active', 'text': 'secret.py', 'tag': 'edit'}])
    summary, steps = coarse_progress('working', self.rows(one))
    self.assertNotRegex(repr((summary, steps)), 'private remark|secret')
    self.assertEqual((len(steps), steps[-1]), (12, {'state': 'active', 'text': 'Used a tool'}))

  def test_break_in_into_an_idle_agent_has_no_carried_steps(self):
    self.checkin(self.bot, modes=['queue', 'jump', 'steer'], capabilities={'steer': True}, status={'busy': False})
    one = self.say('one')
    self.read()
    self.assertEqual(self.rows(one), [])


if __name__ == '__main__':
  unittest.main()
