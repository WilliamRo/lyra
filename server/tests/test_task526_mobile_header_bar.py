"""Task #526: "Show on mobile" for each widget in the Owner's header bar: who may turn it, what it leaves alone, how it is kept, and
how a figure answers a finger.
"""
from contextlib import closing
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

TESTS = Path(__file__).resolve().parent
for path in (TESTS, TESTS.parent):
  if str(path) not in sys.path:
    sys.path.insert(0, str(path))

from lyra_server import backup  # noqa: E402
from lyra_server.atrium_bar import MOBILE_KEY  # noqa: E402
from lyra_server.db import Database, SCHEMA_VERSION  # noqa: E402
from lyra_server.events import ApiError  # noqa: E402
from lyra_server.web import GUEST_API, GUEST_SHELL_API, WIDGET_BOT_API, h_atrium_bar_mobile  # noqa: E402
import test_task461_atrium_bar as t461  # noqa: E402  (module imports: their TestCases do not run twice)
import test_task514_runway as t514  # noqa: E402
from test_server import Client  # noqa: E402

line, stored = t461.line, t461.stored


class MobileTests(t461._BarBase):
  def setUp(self):
    super().setUp()
    with self.app.db.tx() as c:
      c.execute('DELETE FROM meta WHERE key LIKE ?', (MOBILE_KEY + '%',))

  def call(self, method, mid, body, code=200, who=None):
    status, out = (who or self.o).call(method, f'/api/v1/atrium/bar/{mid}', body)
    self.assertEqual(status, code, out)
    return out

  def turn(self, mid, on, **more):
    return self.call('PATCH', mid, {'mobile': on}, **more)

  def mobile(self):
    return {i['message_id']: i['mobile'] for i in self.bar()['items']}

  def kept(self):
    """The widgets with a row of their own, as the database has them."""
    return sorted(int(r[0][len(MOBILE_KEY):]) for r in self.app.db.all('SELECT key FROM meta WHERE key LIKE ?', (MOBILE_KEY + '%',)))

  # === 1. The switch ===

  def test_each_widget_has_its_own(self):
    first, second, third = self.static('One'), self.static('Two'), self.static('Three')
    since = self.app.events.latest_id()
    self.assertIs(self.on(first, line('One'))['bar']['items'][0]['mobile'], False)           # off if nothing is said
    self.call('POST', second, {'doc': line('Two'), 'mobile': True})
    self.call('POST', third, {'mobile': False})
    self.assertEqual((self.mobile(), self.kept()), ({first: False, second: True, third: False}, [second]))
    self.assertEqual(self.bar()['items'][1], {'message_id': second, 'conversation_id': self.cid, 'title': 'Two', 'doc': stored('Two'), 'mobile': True, 'updated_at': self.clock.t})
    self.turn(first, True), self.turn(second, False)
    self.assertEqual((self.mobile(), self.kept()), ({first: True, second: False, third: False}, [first]))
    # One event for each change, so that every open window follows. It says as little as it did before.
    sent = self.events(since)
    self.assertEqual([e['bar_rev'] - sent[0]['bar_rev'] for e in sent], [0, 1, 2, 3, 4])
    self.assertEqual({tuple(sorted(e)) for e in sent}, {('bar_rev', 'count', 'icons_rev', 'rev')})

  def test_it_leaves_the_line_alone(self):
    """Neither the words nor the figure nor their age changes with it, and turning it the way it is already turned is no news."""
    mid, doc = self.static('Figure'), t514.line(t514.FIGURE, frames=[{'text': 'a'}])
    was = self.on(mid, doc)['bar']['items'][0]
    self.clock.advance(5000)
    for method, on in (('PATCH', True), ('POST', False), ('POST', True), ('PATCH', False)):
      rev, since = self.bar()['rev'], self.app.events.latest_id()
      out = self.call(method, mid, {'mobile': on})['bar']
      self.assertEqual((out['rev'], out['items']), (rev + 1, [{**was, 'mobile': on}]), (method, on))
      self.assertEqual(self.call(method, mid, {'mobile': on})['bar'], out)
      self.assertEqual(len(self.events(since)), 1)
    # What is not sent stays: a line alone, both at once, and nothing at all.
    self.turn(mid, True)
    rev = self.bar()['rev']
    self.assertEqual([(i['doc'], i['mobile']) for i in self.on(mid, line('b'))['bar']['items']], [(stored('b'), True)])
    out = self.call('POST', mid, {'doc': line('c'), 'mobile': False})['bar']
    self.assertEqual((out['rev'], out['items'][0]['doc'], out['items'][0]['mobile'], 'runway' in out['items'][0]), (rev + 2, stored('c'), False, False))
    self.assertEqual(self.on(mid)['bar'], out)

  def test_only_true_or_false(self):
    off, on = self.static('Off'), self.static('On')
    self.on(on, line())
    was, since = self.bar(), self.app.events.latest_id()
    for value in (None, 1, 0, 1.0, 'true', '', [], {}, [True]):
      for method, mid in (('POST', off), ('POST', on), ('PATCH', on), ('PATCH', off)):
        self.assertEqual(self.call(method, mid, {'mobile': value}, 422)['error'], 'bad_atrium_bar', (method, value))
      self.assertEqual(self.call('POST', off, {'doc': line(), 'mobile': value}, 422)['error'], 'bad_atrium_bar')
    for body, want in (({}, (422, 'bad_atrium_bar')), ({'doc': line()}, (422, 'bad_atrium_bar')), ({'mobile': True, 'doc': line()}, (422, 'bad_atrium_bar')),
                       ({'mobile': True, 'x': 1}, (422, 'bad_atrium_bar')), ([], (400, 'bad_json')), (b'{"mobile":true,"mobile":false}', (400, 'bad_json'))):
      self.assertEqual(self.call('PATCH', on, body, want[0])['error'], want[1], body)
    self.assertEqual((self.bar(), self.app.events.latest_id(), self.kept()), (was, since, []))

  def test_a_widget_cannot_ask_for_it(self):
    """What a widget sends goes through PUT, and through no field of its line does it reach the switch."""
    mid = self.static('Figure')
    self.on(mid, t514.line(t514.FIGURE))
    sha = self.bar()['items'][0]['runway']['sha']
    for on in (False, True):
      self.turn(mid, on)
      was = self.bar()
      for body, code, error in (
          ({'doc': line(), 'mobile': not on}, 422, 'bad_atrium_bar'), ({'mobile': not on}, 422, 'bad_atrium_bar'),
          ({'doc': {**line(), 'mobile': not on}}, 422, 'bad_line'), ({'doc': line(mobile=not on)}, 422, 'bad_line'),
          ({'doc': t514.line({**t514.FIGURE, 'mobile': not on})}, 422, 'bad_line'), ({'doc': t514.line({'sha': sha, 'mobile': not on})}, 422, 'bad_line')):
        self.assertEqual(self.call('PUT', mid, body, code)['error'], error, body)
      self.assertEqual(self.bar(), was)
      for doc in (line('a'), t514.line({'sha': sha, 'mode': 'sleep'}), None, t514.line(t514.FIGURE)):
        if doc and doc.get('runway', {}).get('sha'):
          self.send(mid, t514.line(t514.FIGURE))
        self.assertIs(self.send(mid, doc)['bar']['items'][0]['mobile'], on, doc)

  def test_it_turns_nothing_on(self):
    """Like a line, it is only for a widget that is on. A window that has not heard it is off cannot bring it back."""
    mid, game, ours = self.static('Off'), self.live('Game'), self.static('Ours')
    guest = self.guest('gil')
    self.assertEqual(self.turn(mid, True, code=409)['error'], 'bar_off')
    self.call('POST', mid, {'mobile': True})
    self.off(mid)
    for m, code, error in ((mid, 409, 'bar_off'), (99999999, 409, 'bar_off'), (0, 422, 'bad_message_id'), (self.static('Theirs', guest), 409, 'bar_off')):
      self.assertEqual(self.turn(m, True, code=code)['error'], error)
    self.on(game), self.on(ours)
    self.api(self.ann, 'PATCH', f'messages/{game}/widget', {'expected_rev': 1, 'ended': True})
    with self.app.db.tx() as c:
      c.execute('UPDATE widget_states SET author_principal_id=? WHERE message_id=?', (guest.pid, ours))
    self.assertEqual([self.turn(m, True, code=409)['error'] for m in (game, ours)], ['bar_off'] * 2)
    self.assertEqual((self.bar()['items'], self.kept()), ([], []))

  # === 2. Only the Owner ===

  def test_only_the_owner(self):
    mid = self.static('Private')
    self.on(mid, line('Call the bank'))
    guest = self.guest('gus')
    self.api(self.o, 'PATCH', f'admin/guests/{guest.pid}', {'api_ceiling': 'read_post'})
    token = Client(self.base)
    token.token = self.api(guest, 'PATCH', 'me/guest-token', {'enabled': True})['token']
    consul = self.agent(self.o, f'con_{self.tag}')
    self.api(self.o, 'POST', 'senate/consuls', {'principal_id': consul.pid})
    stranger, elsewhere = Client(self.base), Client(self.base, origin='https://example.invalid')
    elsewhere.jar, elsewhere.opener = self.o.jar, self.o.opener
    was, since = self.bar(), self.app.events.latest_id()
    for who, codes in ((self.ann, (403,)), (consul, (403,)), (guest, (403,)), (token, (401, 403)), (stranger, (401,)), (elsewhere, (403,))):
      for method in ('PATCH', 'POST'):
        status, out = who.call(method, f'/api/v1/atrium/bar/{mid}', {'mobile': True})
        self.assertIn(status, codes, (method, out))
        self.assertNotIn('bank', json.dumps(out))
    for table in (GUEST_API, GUEST_SHELL_API, WIDGET_BOT_API):
      self.assertNotIn(h_atrium_bar_mobile, table)
    with self.assertRaises(ApiError) as err:                                                 # not only at the door
      self.app.atrium_bar_mobile(self.app.db.one('SELECT * FROM principals WHERE id=?', (consul.pid,)), mid, {'mobile': True})
    self.assertEqual((err.exception.status, err.exception.code), (403, 'owner_only'))
    self.assertEqual((self.bar(), self.app.events.latest_id()), (was, since))
    self.turn(mid, True)
    self.assertEqual(self.o.last_headers['Cache-Control'], 'private, no-store')
    self.assertNotIn('mobile', json.dumps(self.api(consul, 'GET', 'atrium')))

  def test_a_loop_is_slowed_down(self):
    mid = self.static()
    self.on(mid)
    with mock.patch.object(self.app._atrium_bar_rl, 'max_failures', 5):
      self.clock.advance(61)
      codes = [self.o.call('PATCH', f'/api/v1/atrium/bar/{mid}', {'mobile': i % 2 == 0})[0] for i in range(6)]
      self.assertEqual((codes, self.mobile()), ([200] * 5 + [429], {mid: True}))
      self.clock.advance(61)
      self.turn(mid, False)

  # === 3. How it is kept ===

  def test_it_goes_with_its_widget(self):
    """However the row of the widget goes away, nothing stays behind, and a widget that comes back starts anew."""
    mids = [self.static(f'W{i}') for i in range(5)]
    on = lambda mid: self.call('POST', mid, {'doc': line(), 'mobile': True})
    for mid in mids[:4]:
      on(mid)
    self.assertEqual(self.kept(), mids[:4])
    self.off(mids[0])
    self.assertEqual((self.kept(), self.on(mids[0])['bar']['items'][-1]['mobile']), (mids[1:4], False))
    with self.app.db.tx() as c:                                                              # cancelled
      c.execute("UPDATE messages SET state='waiting' WHERE id=?", (mids[1],)), c.execute('DELETE FROM message_deliveries WHERE message_id=?', (mids[1],))
    self.api(self.ann, 'POST', f'messages/{mids[1]}/cancel', {})
    self.assertEqual(self.kept(), mids[2:4])
    on(mids[4])
    with self.app.db.tx() as c:                                                              # one that ended gives its place to another
      c.execute('UPDATE widget_states SET ended=1 WHERE message_id=?', (mids[2],))
    self.assertEqual(self.mobile(), {mids[3]: True, mids[0]: False, mids[4]: True})
    self.assertEqual(self.on(self.static('Next'))['bar']['items'][-1]['mobile'], False)
    self.assertEqual(self.kept(), mids[3:])
    # A row that was left over some other way says nothing about a widget that is turned on again.
    self.off(mids[3])
    with self.app.db.tx() as c:
      c.execute("INSERT INTO meta(key, value) VALUES (?, '1')", (f'{MOBILE_KEY}{mids[3]}',))
    self.on(mids[3])
    self.assertEqual((self.mobile()[mids[3]], self.kept()), (False, [mids[4]]))

  def test_backup_and_downgrade(self):
    self.assertEqual(SCHEMA_VERSION, 74)                                                     # no table and no column for it
    yes, no = self.static('Yes'), self.static('No')
    self.call('POST', yes, {'doc': t514.line(t514.SMALL), 'mobile': True}), self.on(no, line())
    with tempfile.TemporaryDirectory() as tmp:
      snap, back = Path(tmp) / 'snap.sqlite', Path(tmp) / 'back.sqlite'
      backup.backup(self.settings.db_path, snap)
      backup.restore(snap, back)
      with closing(Database(back)) as db:
        self.assertEqual([tuple(r) for r in db.all('SELECT key, value FROM meta WHERE key LIKE ?', (MOBILE_KEY + '%',))], [(f'{MOBILE_KEY}{yes}', '1')])
      t461.SchemaTests.to_v68(self, back)
      self.assertEqual(self.script(back, '--yes', '--force', '--export', Path(tmp) / 'lines.json')[0], 0)
      saved = json.loads((Path(tmp) / 'lines.json').read_text('utf-8'))['atrium_bar']         # the script deletes it, so it saves it
      self.assertEqual([(r['message_id'], r['mobile'], bool(r['runway_json'])) for r in saved], [(yes, 1, True), (no, 0, False)])
      with closing(backup.sqlite3.connect(back)) as raw:
        self.assertEqual(raw.execute("SELECT COUNT(*) FROM meta WHERE key LIKE '%bar%'").fetchone()[0], 0)

  script = t461.SchemaTests.script


# === 4. A finger on the figure ===

class TouchTests(unittest.TestCase):
  """atrium-runway.js with a pretend clock and screen (js/runway_world.js)."""
  play = t514.RunwayMotionTests.play

  def test_it_looks_round_once(self):
    """At a finger in front of it at once, at one behind it after it has turned. Then all is as before: the finger is not there any more."""
    out = self.play("""
  const go = (off, more) => { const w = placed({ pace: { first: [600000, 600000], small: [600000, 600000] } }, more); w.run(400); const x = w.x(), d = w.side(), rest = w.drawn(), said = [], at = x - 300 + 20 + off * d;
    w.fig.touch(at); w.run(5000, (t) => { const s = (w.drawn() === rest ? 'rest' : 'moves') + (w.side() * d < 0 ? ' turned' : ''); if (s !== said[said.length - 1]) said.push(s); });
    const frames = w.frames; w.run(8000); return { said, side: w.side() * d, moved: w.x() - x, is: w.is(), still: w.frames - frames, pending: w.pending() }; };
  const long = placed({ pace: { first: [600000, 600000], small: [600000, 600000] } }); long.run(400); const rest = long.drawn(); let up = 0, last = long.now(); long.fig.touch(long.x() - 300 + 25);
  long.run(5000, (t) => { if (long.drawn() !== rest) up += t - last; last = t; });
  done({ front: go(15), behind: go(-60), plain: go(15, { clips: { walk: block().clips.walk, sleep: block().clips.sleep } }), up });""")
    still = {'moved': 0, 'is': 'rest', 'still': 0, 'pending': [0, 1]}
    self.assertEqual(out['front'], {'said': ['rest', 'moves', 'rest'], 'side': 1, **still})
    self.assertEqual(out['behind'], {'said': ['rest', 'moves', 'moves turned', 'rest turned', 'moves turned', 'rest turned'], 'side': -1, **still})
    self.assertEqual(out['plain'], {'said': ['rest'], 'side': 1, **still})                   # one that cannot look
    self.assertTrue(1500 < out['up'] < 2600, out['up'])

  def test_it_goes_on_with_its_day(self):
    """A pointer that is near keeps it from walking for as long as it stays. A finger does not: nothing says when it has left."""
    out = self.play("""
  const day = (how) => { const w = placed({ pace: { first: [2000, 2001], walk: [4000, 4001], small: [600000, 600000] } }, {}); w.run(400); const px = w.x() - 300 + 20;
    how(w, px); let walks = 0, was = ''; w.run(40000, () => { const is = w.is(); if (is === 'up' && was !== 'up') walks += 1; was = is; }); return walks; };
  done({ finger: day((w, px) => w.fig.touch(px)), mouse: day((w, px) => w.fig.point(px)), none: day(() => {}) });""")
    self.assertTrue(out['finger'] >= 2 and out['none'] >= 2, out)
    self.assertEqual(out['mouse'], 0)

  def test_when_it_does_not_answer(self):
    """Asleep it stirs and sleeps on. A scene goes on, and with reduced motion, on a hidden page or without a place nothing moves."""
    out = self.play("""
  const calm = { first: [600000, 600000], small: [600000, 600000] }, out = {};
  let w = placed({ pace: calm }, { mode: 'sleep' }); w.run(3000); const states = new Set(), drawn = new Set(); w.fig.touch(w.x() - 280); w.run(300, () => { states.add(w.is()); drawn.add(w.drawn()); }); w.run(5000, () => states.add(w.is())); out.asleep = [[...states], drawn.size > 3];
  const scene = (touch) => { const s = placed({ pace: calm }, {}); s.fig.show(busy(), 'Block'); s.run(500); played(s, 'ball', () => [], 100); if (touch) s.fig.touch(s.x() - 280); let n = 0; s.run(20000, () => { if (s.fig.state().text) n += 1; }); return [n > 100, s.out().length]; };
  out.scene = [scene(false), scene(true)];
  w = placed({ pace: calm, calm: true }, {}); w.run(500); let f = w.draws; w.fig.touch(w.x() - 280); w.run(4000); out.calm = w.draws - f;
  w = placed({ pace: calm }, {}); w.run(500); w.fig.pause(true); f = w.draws; w.fig.touch(w.x() - 280); w.run(4000); out.hidden = [w.draws - f, w.pending()];
  w = world({ hour: 12 }); w.fig.touch(20); w.fig.show(block(), 'Block'); w.fig.touch(20); w.run(1000); out.nowhere = w.pending();
  done(out);""")
    self.assertEqual(out['asleep'], [['asleep'], True])
    self.assertEqual(out['scene'], [[True, 0], [True, 0]])
    self.assertEqual((out['calm'], out['hidden'], out['nowhere']), (0, [0, [0, 0]], [0, 0]))


if __name__ == '__main__':
  unittest.main()
