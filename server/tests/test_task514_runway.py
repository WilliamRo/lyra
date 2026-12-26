"""Task #514: a figure in a header line: its rules on both sides, how it is kept, and how it moves under a pretend clock.

The shared cases in js/fixtures/atrium_bar.json also hold figures. They run through both sides in test_task461_atrium_bar.
"""
from contextlib import closing
import copy
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest

TESTS = Path(__file__).resolve().parent
for path in (TESTS, TESTS.parent):
  if str(path) not in sys.path:
    sys.path.insert(0, str(path))

from lyra_server import backup  # noqa: E402
from lyra_server.atrium_bar import BAR_MAX_BYTES, RUNWAY_KEY, RUNWAY_MAX_BYTES, check_line  # noqa: E402
from lyra_server.db import Database, dumps  # noqa: E402
from lyra_server.events import ApiError  # noqa: E402
import test_task461_atrium_bar as t461  # noqa: E402  (module import: its TestCases do not run twice)

J = json.dumps
BODY = [[2, 6, 22, 6, 22, 20, 2, 20], [16, 8, 20, 8, 18, 12]]


def pose(dx=0, dy=0):
  return [[n + (dy if i % 2 else dx) for i, n in enumerate(points)] for points in BODY]


FIGURE = {
  'size': [12, 10], 'grid': 2, 'shapes': [{'fill': 'ink', 'edge': True}, {'fill': 'mark'}],
  'poses': {'rest': pose(), 'lean': pose(2), 'up': pose(0, -4), 'low': pose(-1)},
  'clips': {'walk': {'poses': ['lean', 'up'], 'ms': 1000, 'step': 30}, 'sleep': {'poses': ['low', 'rest'], 'ms': 4000},
            'nod': {'poses': ['up', 'rest'], 'ms': [200, 400], 'hold': [300, 0]}},
  'idle': ['nod'], 'night': [23, 7], 'mode': 'rest',
  'actions': [{'text': 'Nod', 'play': 'nod'}, {'text': 'Walk', 'go': 'far'}, {'text': 'Sleep', 'mode': 'sleep', 'off': 'Wake up'}]}
SMALL = {'size': [12, 10], 'shapes': [{'fill': 'ink'}], 'poses': {'rest': [[0, 0, 12, 0, 6, 10]]}}
GONE = object()


def changed(path, value, base=FIGURE):
  """A figure with one thing changed. GONE takes it out."""
  out = copy.deepcopy(base)
  at = out
  for k in path[:-1]:
    at = at[k]
  if value is GONE:
    del at[path[-1]]
  else:
    at[path[-1]] = value
  return out


def line(figure, **extra):
  return {'v': 1, **extra, 'runway': figure}


def refusal(given):
  """What the server says about a line it refuses, or None."""
  try:
    check_line(given)
  except ApiError as err:
    return f'{err.code}: {err}'


NAMES = ('7', 'Rest', '', 'a' * 25, 'a b', 'ab\n', '__proto__')                     # none of them is a name
ONCE = {'poses': ['rest'], 'ms': 60}
# Every row is one mistake in FIGURE.
WRONG = [
  *[((k,), 'M0 0') for k in ('url', 'path', 'html', 'svg')], *[((k,), GONE) for k in ('size', 'shapes', 'poses')],
  *[(('size',), v) for v in ([12], [12, 10, 1], [7, 10], [65, 10], [12, 7], [12, 37], [12.5, 10], ['12', 10], [True, 10], {'w': 12, 'h': 10})],
  *[(('grid',), v) for v in (0, 9, 1.5, '2', True)],
  *[(('shapes',), v) for v in ([], {}, [{'fill': 'ink'}] * 25, [{'fill': 'ink'}])], *[(('shapes', 0), v) for v in ({}, 'ink', {'fill': 'ink', 'd': 'M0 0'}, None)],
  *[(('shapes', 0, 'fill'), v) for v in ('#ff0000', 'var(--bad)', 'bad', 'url(#a)', ['ink'], 'Ink', 0)], *[(('shapes', 0, 'edge'), v) for v in (2, '1', [1])],
  *[(('poses',), v) for v in ({}, [pose()], 'rest', {'lean': pose(), 'up': pose(), 'low': pose()})], *[(('poses', n), pose()) for n in NAMES],
  *[(('poses', 'up'), v) for v in (pose()[:1], pose() + pose()[:1], {'0': pose()[0], '1': pose()[1]}, None, 'M16 8L20 8Z')],
  *[(('poses', 'up', 1), v) for v in ([16, 8, 20, 8], [16, 8, 20, 8, 18, 12, 3], [16, 8, 20, 8, 18, 12, 17, 9], [[16, 8], [20, 8], [18, 12], [1, 1], [1, 1], [1, 1]], 'M16 8L20 8Z', {})],
  (('poses', 'rest', 1), [1, 1] * 41), (('poses', 'rest', 1), [1, 1]),
  *[(('poses', 'up', 1, 0), v) for v in (-1, 25, 16.5, '16', None, True, 1e300, [16])], (('poses', 'up', 1, 1), -1), (('poses', 'up', 1, 3), 21),
  *[(('clips',), v) for v in ({}, [], {f'c{i}': ONCE for i in range(97)})], *[(('clips', n), ONCE) for n in NAMES],
  *[(('clips', 'nod'), v) for v in (['up', 'rest'], None, {'poses': ['rest'] * 13, 'ms': 60}, {'poses': ['up', 'rest', 'up'], 'ms': 1000, 'hold': 6000}, {**ONCE, 'step': 5}, {**ONCE, 'sound': 'x'})],
  *[(('clips', 'nod', 'poses'), v) for v in ([], ['up', 'nope'], ['up', 'constructor'], ['up', 1], 'up')],
  *[(('clips', 'nod', 'ms'), v) for v in (GONE, 59, 5001, 200.5, '200', [200, 5001], [200], [200, 400, 60])], *[(('clips', 'nod', 'hold'), v) for v in (-1, 10001, [1, 2, 3], '5')],
  *[(('clips', 'walk', 'step'), v) for v in (GONE, 0, 7, 81, 30.5)], *[(('clips', 'walk', 'ms'), v) for v in (299, 20001, [500, 500])], (('clips', 'walk', 'hold'), 5),
  (('clips', 'sleep', 'step'), 30), (('clips', 'sleep', 'ms'), 20001), (('clips', 'sleep'), GONE), (('clips', 'walk'), GONE), (('clips', 'nod'), GONE),
  *[(('idle',), v) for v in ('nod', [], ['nod'] * 13, ['walk'], ['nod', 'sleep'], ['toString'], [0])],
  *[(('night',), v) for v in ([23], [7, 7], [23, 24], [-1, 5], '23-7', [22.5, 7])], *[(('mode',), v) for v in ('run', ['rest'], 1)],
  *[(('actions',), v) for v in ([], {}, [{'text': 'Nod', 'play': 'nod'}] * 5)],
  *[(('actions', 0), v) for v in ({'text': 'Nod'}, {'text': 'Nod', 'play': 'nod', 'go': 'far'}, {'play': 'nod'}, {'text': ' \u200b ', 'play': 'nod'}, {'text': 'a' * 41, 'play': 'nod'},
                                  {'text': [{'clock': 'hm'}], 'play': 'nod'}, {'text': 'Nod', 'play': 'nod', 'open': {'message': 7}}, {'text': 'Nod', 'play': 'sleep'},
                                  {'text': 'Nod', 'play': 'constructor'}, {'text': 'Nod', 'play': 'nod', 'off': 'Stop'}, 'Nod')],
  (('actions', 1, 'go'), 'left'), *[(('actions', 2), v) for v in ({'text': 'Usual', 'mode': 'auto', 'off': 'Not'}, {'text': 'Sleep', 'mode': 'sleep'}, {'text': 'Sleep', 'mode': 'sleep', 'off': ''})]]


def wide_figure(points, poses, shapes=1):
  return {'size': [64, 36], 'grid': 8, 'shapes': [{'fill': 'ink'}] * shapes,
          'poses': {('rest' if not i else f'p{i}'): [[499, 288] * points for _ in range(shapes)] for i in range(poses)}}


def whole(items, figures):
  """{message: line} from items of the bar, each with the figure its fingerprint stands for."""
  out = {}
  for item in items:
    doc, named = item['doc'], item.get('runway')
    if named:
      figure = figures[item['message_id']]
      pack = {k: v for k, v in figure.items() if k not in ('mode', 'label')}
      assert named == {'sha': hashlib.sha256(dumps(pack).encode()).hexdigest(), **{k: figure[k] for k in ('mode', 'label') if k in figure}}, named
      doc = {**doc, 'runway': figure}
    out[item['message_id']] = doc
  return out


# === 1. The rules ===

class RunwayRuleTests(unittest.TestCase):
  browser = t461.RuleTests.browser
  SAID = "const say = (x) => { try { line.check(x); return null; } catch (e) { return e.code + ': ' + e.message; } };\n"

  def test_both_sides_refuse_in_the_same_words(self):
    """Every mistake there is. The author of a widget reads these words."""
    self.assertIsNone(refusal(line(FIGURE)))
    given = [J(line(changed(path, value))) for path, value in WRONG]
    given += [J(x) for x in (line([]), line('M0 0'), line({}), line(5), line(SMALL, frames='a'), line(SMALL, rows=5), line(SMALL, extra=1), {'v': 1, 'frames': [], 'runway': None},
                             line(changed(('night',), [23, 7], SMALL)), line(changed(('mode',), 'sleep', SMALL)), line(changed(('actions',), [{'text': 'Walk', 'go': 'far'}], SMALL)))]
    given.append(J(line(changed(('poses',), {**{f'p{i}': SMALL['poses']['rest'] for i in range(160)}, **SMALL['poses']}, SMALL))))
    said = [refusal(json.loads(x)) for x in given]
    self.assertEqual([given[i] for i, s in enumerate(said) if s is None], [])
    self.assertEqual({s.split(':')[0] for s in said}, {'bad_line'})
    self.assertEqual(self.browser(self.SAID + 'done(%s.map((x) => say(JSON.parse(x))));' % J(given)), said)
    for path, value, want in ((('poses', 'up', 1, 2), 25, 'runway.poses.up[1]: whole numbers, x 0 to 24 and y 0 to 20'), (('shapes', 0, 'fill'), 'bad', None)):
      self.assertRegex(refusal(line(changed(path, value))), r'^bad_line: runway\.' if want is None else '^bad_line: ')
      if want:
        self.assertIn('runway.poses.up', refusal(line(changed(path, value))))

  def test_numbers_json_lets_through(self):
    places = [('size', 0), ('grid',), ('poses', 'up', 1, 0), ('clips', 'nod', 'hold'), ('clips', 'nod', 'ms', 0), ('clips', 'walk', 'ms'), ('clips', 'walk', 'step'), ('night', 0)]
    for path in places:
      for n in (float('nan'), float('inf'), float('-inf'), 10**400, -10**400):
        self.assertRegex(refusal(line(changed(path, n))) or '', '^bad_line: ', (path, n))
    self.assertEqual(self.browser(self.SAID + """
  const good = JSON.stringify(%s), wrong = [];
  for (const path of %s) for (const n of [NaN, Infinity, -Infinity, JSON.parse('1e400'), 5n, () => 1, undefined]) {
    const doc = JSON.parse(good); let at = doc.runway; for (const k of path.slice(0, -1)) at = at[k]; at[path.at(-1)] = n;
    if (n === undefined && path.length === 1) continue;                                   // left out
    if (!/^bad_line: /.test(say(doc) || (path.join() === 'clips,nod,hold' && n === undefined ? 'bad_line: ' : ''))) wrong.push([path, String(n)]);
  }
  const holes = JSON.parse(good); holes.runway.poses.up[1] = [16, 8, , 8, 18, 12]; if (!/^bad_line: /.test(say(holes) || '')) wrong.push('a hole in the points');
  done(wrong);""" % (J(line(FIGURE)), J(places))), [])

  def test_two_budgets(self):
    """128 KB for the figure and 4 KB for the words, to the byte and on both sides. The figure's mode and name are not in it."""
    size = lambda figure: len(dumps(figure).encode())
    full = {**wide_figure(40, 134, 3), 'actions': [{'text': 'x', 'mode': 'rest', 'off': 'x'} for _ in range(4)]}
    for button in full['actions']:                                                          # words of a button fill it up to the last byte
      for k in ('text', 'off'):
        button[k] += 'x' * min(39, RUNWAY_MAX_BYTES - size(full))
    self.assertEqual(size(check_line(line(full))['runway']), RUNWAY_MAX_BYTES)
    self.assertEqual(size(check_line(line({**full, 'mode': 'rest', 'label': 'é' * 40}))['runway']), RUNWAY_MAX_BYTES + 14 + 91)
    more = copy.deepcopy(full)
    more['poses']['rest'][0][0] = 0
    more['poses']['q'] = more['poses']['rest']
    wide = copy.deepcopy(full)                                                              # as many characters, one byte more
    wide['actions'][0]['text'] = 'é' + full['actions'][0]['text'][1:]
    words = {'frames': [{'from': t461.T + i, 'text': 'x' * 80, 'lead': 'y' * 80, 'end': 'z' * 80} for i in range(12)], 'rows': [{'text': 'x' * 80, 'lead': 'y' * 80, 'end': 'z' * 80}] * 8}
    given = [line(full), line(more), line(SMALL, **words), line(wide_figure(40, 135, 3), **words), line(wide)]
    said = [refusal(x) for x in given]
    self.assertEqual([(s or 'fine').split(':')[0] for s in said], ['fine', 'too_large', 'too_large', 'too_large', 'too_large'])
    self.assertEqual((said[1], said[2]), ('too_large: a runway holds up to 128 KB', 'too_large: a header line holds up to 4 KB'))
    self.assertEqual([s and s.lower() for s in self.browser(self.SAID + 'done(%s.map(say));' % J(given))], [s and s.lower() + '.' for s in said])

  def test_a_figure_needs_no_words_and_a_line_no_figure(self):
    self.assertEqual(check_line(line(SMALL)), {'v': 1, 'frames': [], 'runway': SMALL})
    self.assertEqual(refusal({'v': 1, 'rows': [{'text': 'a'}]}), 'bad_line: frames: 1 to 12')
    self.assertEqual(refusal({'v': 1, 'frames': []}), 'bad_line: frames: 1 to 12')
    self.assertEqual(dumps(check_line(t461.line('a'))), '{"v":1,"frames":[{"text":["a"]}]}')


# === 2. How it is kept ===

class RunwayStoreTests(t461._BarBase):
  def figures(self):
    """{message: figure} as the database has them."""
    return {int(k[len(RUNWAY_KEY):]): json.loads(v) for k, v in self.app.db.all('SELECT key, value FROM meta WHERE key LIKE ?', (RUNWAY_KEY + '%',))}

  def setUp(self):
    super().setUp()
    with self.app.db.tx() as c:
      c.execute('DELETE FROM meta WHERE key LIKE ?', (RUNWAY_KEY + '%',))

  def test_kept_changed_and_gone_again(self):
    first, second = self.static('Figure'), self.static('Words')
    self.on(second, t461.line('b'))
    want = check_line(line(FIGURE))
    rev = self.on(first, line(FIGURE))['bar']['rev']
    get = lambda: whole(self.bar()['items'], self.figures())
    self.assertEqual(get(), {second: t461.stored('b'), first: want})
    self.assertEqual(self.figures(), {first: want['runway']})
    self.clock.advance(10)
    self.assertEqual(self.send(first, line(FIGURE))['bar']['rev'], rev)                      # the same again is no news
    asleep = changed(('mode',), 'sleep')
    self.assertEqual(self.send(first, line(asleep))['bar']['rev'], rev + 1)                  # only its mode
    self.assertEqual(get()[first]['runway'], check_line(line(asleep))['runway'])
    self.assertEqual(self.send(first, line(asleep, frames=[{'text': 'a'}]))['bar']['rev'], rev + 2)      # only its words
    self.assertEqual(get()[first], {**t461.stored('a'), 'runway': check_line(line(asleep))['runway']})
    self.assertEqual(self.bar()['items'][1]['updated_at'], self.clock.t)
    self.send(first, t461.line('a'))                                                         # words without a figure
    self.assertEqual((get()[first], self.figures()), (t461.stored('a'), {}))
    self.send(first, line(SMALL))
    self.send(first, None)
    self.assertEqual((get()[first], self.figures()), (None, {}))
    self.send(first, line(SMALL))
    self.off(first)
    self.assertEqual((list(get()), self.figures()), ([second], {}))

  def test_it_goes_with_its_widget(self):
    """However the row of the widget goes away, no figure stays behind."""
    first, second = self.static('Figure'), self.static('Other')
    for mid in (first, second):
      self.on(mid, line(SMALL))
    with self.app.db.tx() as c:
      c.execute("UPDATE messages SET state='waiting' WHERE id=?", (first,)), c.execute('DELETE FROM message_deliveries WHERE message_id=?', (first,))
    self.api(self.ann, 'POST', f'messages/{first}/cancel', {})
    self.assertEqual(sorted(self.figures()), [second])
    with self.app.db.tx() as c:
      c.execute('DELETE FROM atrium_bar')
    self.on(self.static('Next'), t461.line('a'))
    self.assertEqual(self.figures(), {})

  def test_the_largest_line_there_is(self):
    """The table holds 4 KB in a row; a figure of 128 KB lies beside it."""
    mid, words = self.static('Full'), {'frames': [{'from': t461.T + i, 'text': 'é' * 80, 'end': 'z' * 60} for i in range(12)]}
    figure = wide_figure(40, 134, 3)
    out = whole(self.on(mid, line(figure, **words))['bar']['items'], self.figures())[mid]
    self.assertGreater(len(dumps(out).encode()), BAR_MAX_BYTES + 125_000)
    self.assertEqual(out, check_line(line(figure, **words)))
    self.assertEqual(whole(self.bar()['items'], self.figures())[mid], out)
    self.assertEqual(self.send(mid, line(wide_figure(40, 135, 3)), 413)['error'], 'too_large')
    self.assertEqual(whole(self.bar()['items'], self.figures())[mid], out)

  def test_a_damaged_figure_leaves_the_others(self):
    first, second = self.static('One'), self.static('Two')
    for mid in (first, second):
      self.on(mid, line(SMALL))
    good = check_line(line(SMALL))['runway']
    lines = lambda: list(whole(self.bar()['items'], {first: good, second: good}).values())
    for value in ('{', '[]', '{}', '5', 'null', J({**SMALL, 'poses': {}})):
      with self.app.db.tx() as c:
        c.execute('UPDATE meta SET value=? WHERE key=?', (value, f'{RUNWAY_KEY}{first}'))
      self.assertEqual(lines(), [None, check_line(line(SMALL))], value)
    with self.app.db.tx() as c:                                                              # damaged words next to a good one
      c.execute('UPDATE meta SET value=? WHERE key=?', (J(SMALL), f'{RUNWAY_KEY}{first}')), c.execute("UPDATE atrium_bar SET doc_json='[]' WHERE message_id=?", (first,))
    self.assertEqual(lines(), [None, check_line(line(SMALL))])
    with self.app.db.tx() as c:
      c.execute('DELETE FROM meta WHERE key=?', (f'{RUNWAY_KEY}{first}',))
    self.assertIsNone(self.bar()['items'][0]['doc'])
    self.send(first, line(SMALL))
    self.assertEqual(lines(), [check_line(line(SMALL))] * 2)

  def test_backup_and_downgrade(self):
    mid = self.static('Kept')
    self.on(mid, line(FIGURE, frames=[{'text': 'a'}]))
    with tempfile.TemporaryDirectory() as tmp:
      snap, back = Path(tmp) / 'snap.sqlite', Path(tmp) / 'back.sqlite'
      backup.backup(self.settings.db_path, snap)
      backup.restore(snap, back)
      with closing(Database(back)) as db:
        self.assertEqual(json.loads(db.one('SELECT value FROM meta WHERE key=?', (f'{RUNWAY_KEY}{mid}',))[0]), check_line(line(FIGURE))['runway'])
      # What a server from before finds is a line it can show, or for a figure alone one that it leaves out.
      self.assertEqual(json.loads(self.app.db.one('SELECT doc_json FROM atrium_bar WHERE message_id=?', (mid,))[0]), t461.stored('a'))
      t461.SchemaTests.to_v68(self, back)
      self.assertEqual(self.script(back, '--yes', '--force', '--export', Path(tmp) / 'lines.json')[0], 0)
      saved = json.loads((Path(tmp) / 'lines.json').read_text('utf-8'))['atrium_bar']        # the script deletes both parts, so it saves both
      self.assertEqual([(r['message_id'], json.loads(r['doc_json']), json.loads(r['runway_json'])) for r in saved],
                       [(mid, t461.stored('a'), check_line(line(FIGURE))['runway'])])
      with closing(backup.sqlite3.connect(back)) as raw:
        self.assertEqual(raw.execute("SELECT COUNT(*) FROM meta WHERE key LIKE '%bar%'").fetchone()[0], 0)

  script = t461.SchemaTests.script


# === 3. How it moves ===

class RunwayMotionTests(unittest.TestCase):
  """atrium-runway.js with a pretend clock and screen (js/runway_world.js)."""

  def play(self, script):
    return t461.RuleTests.browser(self, (TESTS / 'js/runway_world.js').read_text(encoding='utf-8') + '\n;' + script)

  def test_most_of_the_time_it_rests(self):
    out = self.play("""
  line.check({ v: 1, runway: block() });
  const w = placed({ seed: 3 }, { idle: undefined }); let up = 0, walks = 0, was = '', last = w.now(), first = 0, awake = 0, long = 0, began = 0;
  w.run(3 * 3600000, (t) => { const is = w.is(); if (is === 'up') { up += t - last; if (was !== 'up') { walks += 1; began = t; first = first || t; } long = Math.max(long, t - began); } was = is; last = t; });
  const wide = placed({ seed: 9 }, {}, 100, 1800); let far = 0, from = 0, side = 9999; was = ''; wide.run(3 * 3600000, () => { const is = wide.is(), x = wide.x(); if (is === 'up' && was !== 'up') from = x; if (is !== 'up') side = Math.min(side, x); far = Math.max(far, is === 'up' ? Math.abs(x - from) : 0); was = is; });
  w.fig.show(block({ idle: undefined, mode: 'rest' }), 'Block'); w.run(5000); const frames = w.frames; w.run(3600000);
  done({ far, side, walks, up: up / 108000, first, long, still: w.frames - frames, pending: w.pending(), tip: w.fig.btn.attrs['data-tip'], label: w.fig.btn.attrs['aria-label'] });""")
    self.assertTrue(30 <= out['walks'] <= 90 and 2 < out['up'] < 20 and 21000 <= out['first'] <= 62000 and out['long'] < 46000, out)
    self.assertTrue(500 < out['far'] <= 641 and out['side'] >= 140, out)                      # 40 s at one go, and never beside the tabs
    self.assertEqual((out['pending'], out['tip'], out['label']), ([0, 1], 'Block', 'Block'))
    self.assertLess(out['still'], 65)                                                        # sitting still for an hour: one look a minute

  def test_a_foot_on_the_ground_stays_where_it_is(self):
    for seed in (7, 11):
      out = self.play("""
  const w = placed({ seed: %d, pace: { first: [50, 50], stroll: 60000 } }, {}, 0, 900); let held = [null, null], began = 0, up = false, slide = [0, 0], top = 0, last = null, looks = 0;
  w.run(60000, (t) => {
    if (w.is() !== 'up') { up = false; held = [null, null]; last = null; return; } if (!up) { up = true; began = t; }
    if (last && t > last[1]) top = Math.max(top, Math.abs(w.x() - last[0]) / (t - last[1]) * 1000); last = [w.x(), t];
    for (const k of [0, 1]) {
      const p = w.points(k), mid = p.reduce((s, q) => s + q[0], 0) / 4, at = w.x() + (w.side() > 0 ? mid : 160 - mid) / 4;
      if (Math.max(...p.map((q) => q[1])) < 111.9) { held[k] = null; continue; }
      held[k] = held[k] ? [Math.min(held[k][0], at), Math.max(held[k][1], at)] : [at, at]; looks += 1;
      const i = t - began > 1400 ? 1 : 0; slide[i] = Math.max(slide[i], held[k][1] - held[k][0]);
    }
  });
  done({ slide, top, looks });""" % seed)
      self.assertTrue(out['slide'][1] < .1 and out['slide'][0] < 1.6 and 15 < out['top'] < 16.5 and out['looks'] > 500, out)

  def test_no_more_drawings_than_needed(self):
    """At most 60 a second on any screen, and four while it sleeps."""
    for hz, walk, sleep in self.play("""
  done([60, 75, 100, 120, 144, 165, 240].map((hz) => {
    const w = placed({ hz, pace: { first: [100, 100], stroll: 60000 } }, {}, 0, 1200); w.run(3000); let n = w.draws; w.run(2000); const walk = (w.draws - n) / 8;
    w.fig.show(block({ mode: 'sleep' }), 'Block'); w.run(8000); n = w.draws; w.run(10000); return [hz, walk, (w.draws - n) / 40]; }));"""):
      self.assertTrue(35 < walk <= 60.5 and 3 <= sleep <= 4.5, (hz, walk, sleep))

  def test_modes_and_the_night(self):
    self.assertEqual(self.play("""
  const seen = (o, more, ms = 7200000) => { const w = placed(o, more), all = new Set(); w.run(ms, () => all.add(w.is())); return [...all].sort().join(' ') + ' > ' + w.is(); };
  const night = { night: [23, 7], idle: undefined }; let w = placed({ seed: 5 }, night), out = [];
  w.o.hour = 23; w.run(400000); out.push(w.is()); w.o.hour = 7; w.run(5000); out.push(w.is() !== 'asleep');
  done([seen({}, { mode: 'rest' }), seen({}, { mode: 'sleep' }, 9000), seen({ hour: 3 }, night, 9000), seen({ hour: 3 }, { night: [23, 7], mode: 'rest' }, 9000), seen({ hour: 3 }, { night: [1, 3] }, 9000), seen({ hour: 2 }, { night: [1, 3] }, 9000), out]);"""),
      ['rest > rest', 'asleep > asleep', 'asleep > asleep', 'rest > rest', 'rest > rest', 'asleep > asleep', ['asleep', True]])

  def test_reduced_motion_has_no_frames(self):
    out = self.play("""
  const w = placed({ calm: true, pace: { first: [50, 50] } }), x = w.x(), first = w.drawn(); w.run(600000); w.fig.point(x - 300 + 20); w.fig.notice(); w.fig.act({ play: 'nod' }); w.run(5000);
  const same = w.drawn() === first && w.x() === x; w.fig.act({ go: 'far' }); const away = w.x(); w.fig.place(300, 200, true); const room = w.x();
  w.fig.show(block({ mode: 'sleep' }), 'Block'); w.run(100); const low = w.is(); w.o.calm = false; w.fig.refresh(); w.run(3000);
  done({ frames: w.frames, same, moved: away !== x, room: room >= 300 && room <= 460, low, after: w.is() });""")
    self.assertEqual({k: v for k, v in out.items() if k != 'frames'}, {'same': True, 'moved': True, 'room': True, 'low': 'asleep', 'after': 'asleep'})
    self.assertLess(out['frames'], 3000 / 16 + 5)                                            # all of them after it was turned off again

  def test_a_new_figure_does_not_inherit_a_doze(self):
    """The figure on show naps by day when another one takes its place: that one starts awake, also when it cannot sleep at all."""
    self.assertEqual(self.play("""
  const awake = block(), out = []; delete awake.clips.sleep;
  for (const calm of [false, true]) for (const next of [awake, block({ size: [41, 28] })]) {
    const w = placed({ pace: { first: [50, 50], walk: [500, 600], stroll: 2000, dozes: [1, 1], doze: [900000, 900000] } }); w.run(20000); const was = w.is();
    w.o.calm = calm; w.fig.show(next, 'Next'); const row = [was, w.is()], seen = new Set(); w.run(60000, () => seen.add(w.is())); out.push(row.concat(next === awake ? [[...seen].sort().join(' ')] : []));
  }
  done(out);"""), [['asleep', 'rest', 'rest up'], ['asleep', 'rest'], ['asleep', 'rest', 'rest'], ['asleep', 'rest']])

  def test_other_hours_count_at_once(self):
    """The same figure with other hours. With reduced motion nothing else would ever look again."""
    self.assertEqual(self.play("""
  done([true, false].map((calm) => { const w = placed({ calm, hour: 23, pace: { first: [600000, 600000] } }, { idle: undefined }); w.run(1000); const row = [w.is()];
    for (const night of [[22, 6], [1, 3], [22, 6], undefined]) { w.fig.show(block({ night, idle: undefined }), 'Block'); w.run(2000); row.push(w.is()); }
    const n = w.draws; w.fig.show(block({ idle: undefined }), 'Block'); w.run(100); return row.concat(w.draws - n, w.pending()); }));"""),
      [['rest', 'asleep', 'rest', 'asleep', 'rest', 0, 0, 0], ['rest', 'asleep', 'rest', 'asleep', 'rest', 0, 0, 1]])

  def test_nothing_runs_on_a_hidden_page(self):
    self.assertEqual(self.play("""
  const w = placed({ pace: { first: [100, 100] } }); w.run(2000); const out = [w.is()]; w.fig.pause(true); const n = w.frames, x = w.x(); w.run(900000); out.push(w.pending(), w.frames - n, w.x() === x);
  w.fig.place(300, 60, false); out.push(w.x() <= 320); w.fig.place(300, 600, true); w.fig.pause(false); let up = false; w.run(1500); w.run(6000, () => { up = up || w.is() === 'up'; }); out.push(up, w.pending());
  const n2 = placed({}); n2.fig.destroy(); n2.run(100000); out.push(n2.pending(), n2.frames, n2.fig.box.gone); done(out);"""),
      ['up', [0, 0], 0, True, True, False, [0, 1], [0, 0], 0, True])

  def test_no_walk_while_someone_types(self):
    self.assertEqual(self.play("""
  const w = placed({ typing: true, pace: { first: [100, 100] } }); let up = false; w.run(120000, () => { up = up || w.is() === 'up'; }); const typing = up;
  w.o.typing = false; w.run(20000, () => { up = up || w.is() === 'up'; }); done([typing, up]);"""), [False, True])

  def test_it_waits_for_the_pointer(self):
    """A walk stops before it reaches the pointer. It turns to a pointer behind it, and walks again some time after that has left."""
    out = self.play("""
  const w = placed({ seed: 7, pace: { first: [100, 100], stroll: 60000, walk: [1000, 1000] } }, {}, 0, 1200); w.run(4000); const way = w.side(), spot = w.x() + 20 + way * 110;
  w.fig.point(spot); w.run(8000); const gap = Math.abs(spot - w.x() - 20) - 20, x = w.x(); w.fig.point(w.x() + 20 - way * 40); w.run(4000); const lost = block(); lost.poses.rest = lost.poses.up; const up1 = placed({ calm: true }); up1.fig.show(lost, 'x');
  const out = { gap, still: w.is(), turned: w.side() === -way, stays: w.x() === x, looks: w.drawn() === up1.drawn() }; w.run(20000); out.looks = out.looks && w.drawn() === up1.drawn();
  w.fig.point(w.x() + 20); w.run(30000); out.under = w.x() === x; w.fig.point(null); let up = 0; const t0 = w.now(); w.run(30000, (t) => { if (!up && w.is() === 'up') up = t - t0; }); out.up = up;
  const p = placed({ pace: { first: [100, 100], walk: [1000, 1000] } }); p.fig.point(p.x() - 300 + 20); let first = 0; p.run(120000, (t) => { if (!first && p.is() === 'up') first = t; }); out.parked = first; done(out);""")
    self.assertEqual((out['still'], out['turned'], out['stays'], out['looks'], out['under']), ('rest', True, True, True, True))
    self.assertTrue(20 < out['gap'] < 50 and 7900 < out['up'] < 12000 and 45000 < out['parked'] < 60000, out)

  def test_it_turns_where_both_sides_look_the_same(self):
    self.assertEqual(self.play("""
  const awake = block().clips; delete awake.sleep;
  const w = placed({ pace: { first: [100, 100], walk: [500, 600] } }, { clips: awake }), at = new Set(); let was = w.side(), turns = 0;
  w.run(300000, () => { if (w.side() !== was) { turns += 1; was = w.side(); at.add(w.drawn()); } });
  const f = placed({ pace: { first: [100, 100], walk: [500, 600] } }); const no = block(); delete no.poses.turn; f.fig.show(no, 'Block'); const sides = new Set(); f.run(120000, () => sides.add(Math.sign(f.side()) + (Math.abs(f.side()) < 1 ? 'between' : '')));
  const t = placed({ calm: true }); t.fig.show(Object.assign(block(), { poses: Object.assign(block().poses, { rest: block().poses.turn }) }), 'x'); done([turns > 3, at.size, at.has(t.drawn()), sides.size]);"""), [True, 1, True, 4])

  def test_it_notices_once_a_minute_and_asleep_only_stirs(self):
    self.assertEqual(self.play("""
  const w = placed({}, { idle: undefined }); w.run(1000); const out = [], count = () => { const n = w.draws; w.run(5000); return w.draws - n > 20; };
  w.fig.notice(); out.push(count()); w.fig.notice(); out.push(count()); w.run(5000); w.fig.pause(true); w.fig.pause(false); w.run(8000); out.push(w.is());
  const s = placed({}, { mode: 'sleep' }), all = new Set(); s.run(5000); const calm = s.frames; s.run(4000); const quiet = s.frames - calm; s.fig.notice(); const n = s.frames; s.run(4000, () => all.add(s.is())); out.push([...all], s.frames - n > quiet, s.pending());
  done(out);"""), [True, False, 'rest', ['asleep'], True, [0, 1]])

  def test_the_buttons_of_the_card(self):
    """Walk to the other end: from sleep it wakes, goes there and lies down again. A small room does not let it."""
    out = self.play("""
  const w = placed({}, { mode: 'sleep' }); w.run(3000); const x = w.x(), all = []; w.fig.act({ go: 'far' }); w.run(60000, () => { if (all.at(-1) !== w.is()) all.push(w.is()); }); const y = w.x();
  w.fig.act({ go: 'far' }); w.run(60000); const back = w.x(); w.fig.place(300, 100, false); w.run(2000); const s = w.x(); w.fig.act({ go: 'far' }); w.run(9000); const stays = w.x() === s; w.fig.act({ play: 'nod' }); w.run(600); const nod = w.is();
  w.run(9000); done({ x, y, back, all, stays, nod, after: w.is() });""")
    self.assertEqual((sorted((out['y'], out['back'])), out['all'], out['stays'], out['nod'], out['after']), ([340, 860], ['rest', 'up', 'rest', 'asleep'], True, 'rest', 'asleep'))

  def test_less_room_pushes_it_aside_softly(self):
    out = self.play("""
  const w = placed({ seed: 5 }, {}, 0, 300); w.run(2000); const x = w.x(); w.fig.place(320, 240, true); let last = x, most = 0, first = 0, n = 0; w.run(1000, () => { const d = w.x() - last; if (d) { first = first || d; most = Math.max(most, d); n += 1; } last = w.x(); });
  done({ from: x, to: w.x(), first, most, n, small: (w.fig.place(320, 60, false), w.run(1500), w.x()) });""")
    self.assertTrue(out['from'] < 260 and out['to'] == 320 and out['small'] == 320 and out['n'] > 15 and out['first'] < out['most'] * .4 and out['most'] < 60, out)

  def test_random_days(self):
    """Any figure, any events in any order, any screen: always in its room, one thing scheduled at a time, never a broken outline."""
    out = self.play("""
  const wrong = [], bad = (...what) => { if (wrong.length < 5) wrong.push(what); }; let hours = 0, drawings = 0;
  for (let seed = 1; seed <= 60 && !wrong.length; seed++) {
    const dice = world({ seed: seed * 97 + 1 }).random, any = (a) => a[Math.floor(dice() * a.length)], w = world({ seed, hz: any([60, 75, 120, 144]), pace: seed % 2 ? undefined : { first: [100, 900], walk: [1000, 9000], dozes: [1, 1], doze: [600000, 3600000] } });
    const some = () => { const b = block(any([{}, { idle: undefined }, { night: [23, 7] }, { night: [1, 5], mode: 'rest' }, { mode: 'sleep' }])), r = dice();
      if (r < .3) delete b.poses.turn; if (r > .6) delete b.poses.stand; if (r > .5 && r < .7) { delete b.clips.look; delete b.clips.notice; } if (r > .8 && r < .87) delete b.clips.walk; if (r > .3 && r < .5) { delete b.clips.sleep; delete b.night; delete b.mode; }
      if (r > .87) Object.assign(b.clips, { start: { poses: ['up', 'low'], ms: 200 }, stop: { poses: ['up', 'rest'], ms: [100, 300], hold: 50 }, doze: { poses: ['low'], ms: 900 }, wake: { poses: ['up', 'rest'], ms: 500 } });
      return line.check({ v: 1, runway: b }).runway; };
    let fig = some(), lo = 0, wide = 300, on = false, paused = false; w.fig.show(fig, 'a'); w.fig.place(lo, wide, true);
    for (let i = 0; i < 100 && !wrong.length; i++) {
      const nap = w.is() === 'asleep' && !fig.mode && !fig.night, r = nap && dice() < .4 ? .75 : dice(), o = w.o;      // a nap by day is a good moment for another figure
      if (r < .2) { lo = Math.floor(dice() * 400); wide = any([60, 80, 119, 120, 239, 240, 500, 1200]); w.fig.place(lo, wide, wide >= 120); }
      else if (r < .45) w.fig.point(dice() < .3 ? null : dice() < .6 ? w.x() - lo + 20 + (dice() - .5) * 160 : dice() * wide);
      else if (r < .5) w.fig.hold(on = !on); else if (r < .58) w.fig.notice(); else if (r < .68) w.fig.act(any([{ go: 'far' }, { play: 'nod' }]));
      else if (r < .73) { fig = Object.assign({}, fig, { mode: any(fig.clips.sleep ? [undefined, 'rest', 'sleep'] : [undefined, 'rest']) }); w.fig.show(fig, 'b'); }
      else if (r < .76) { fig = some(); w.fig.show(fig, 'c'); w.fig.place(lo, wide, wide >= 120); }
      else if (r < .81) w.fig.pause(paused = !paused); else if (r < .83) { o.calm = !o.calm; w.fig.refresh(); } else if (r < .86) o.typing = !o.typing;
      const ms = any([1, 20, 90, 400, 1500, 6000, 60000, 900000]); hours += ms / 3600000; w.run(ms); drawings += w.draws; w.draws = 0;
      const x = w.x(), [f, t] = w.pending(), here = [seed, i, w.is()];
      if (/NaN|undefined|Infinity/.test(w.drawn() + w.fig.btn.style.transform)) bad('a broken outline', here);
      if (f + t !== (paused || (o.calm && !fig.night) ? 0 : 1)) bad('scheduled', f, t, here); if (o.calm && f) bad('frames with reduced motion', here);
      if (ms >= 1500 && !paused && (x < lo - .01 || x > lo + wide - 40 + .01)) bad('outside its room', x, lo, wide, here);
      if (ms >= 900000 && on && !paused && w.is() === 'up') bad('on its feet while held', here);
    }
  }
  done({ wrong, hours: Math.round(hours), drawings });""")
    self.assertEqual(out['wrong'], [])
    self.assertTrue(out['hours'] > 100 and out['drawings'] > 50000, out)


if __name__ == '__main__':
  unittest.main()
