"""Task #517: a figure with props, scenes, open lines and a name: its rules on both sides, how it travels by its fingerprint, and
how scenes are played under a pretend clock.

The shared cases in js/fixtures/atrium_bar.json hold figures of this kind too. They run through both sides in test_task461_atrium_bar.
"""
import copy
import hashlib
import json
from pathlib import Path
import random
import sys
import tempfile
import unittest
from unittest import mock

TESTS = Path(__file__).resolve().parent
for path in (TESTS, TESTS.parent):
  if str(path) not in sys.path:
    sys.path.insert(0, str(path))

from lyra_server.atrium_bar import RUNWAY_KEY, RUNWAY_MAX_BYTES, check_line  # noqa: E402
from lyra_server.db import dumps  # noqa: E402
import test_task461_atrium_bar as t461  # noqa: E402  (module imports: their TestCases do not run twice)
import test_task514_runway as t514  # noqa: E402
from test_task514_runway import FIGURE, GONE, SMALL, changed, line, refusal, whole  # noqa: E402

J = json.dumps
BALL = {'size': [4, 4], 'shapes': [{'fill': 'ink2'}, {'fill': 'mark', 'open': True, 'width': 1}],
        'poses': {'rest': [[0, 0, 8, 0, 4, 8], [0, 4, 8, 4]], 'flat': [[0, 4, 8, 4, 4, 8], [0, 6, 8, 6]]}, 'loop': {'poses': ['rest', 'flat'], 'ms': 400}, 'back': True}
SUM = {'size': [30, 12], 'fill': 'ink2', 'width': 2, 'strokes': [[0, 20, 10, 4], [20, 12, 30, 12, 40, 14]], 'ms': 900}
PLAY = {'text': 'With the ball', 'often': 5, 'hours': [8, 20], 'room': [0, 60], 'steps': [
  {'play': 'nod', 'props': {'ball': [[40, 0], [60, 0, 600, 180]]}}, {'play': 'nod', 'times': 2, 'go': -6, 'props': {'ball': 'flat', 'sum': [[2, 24]]}},
  {'go': 16, 'props': {'ball': None}}, {'turn': True}, {'wait': 400}]}
FULL = {**{k: v for k, v in FIGURE.items() if k not in ('mode', 'actions')}, 'shapes': FIGURE['shapes'] + [{'fill': 'ink', 'open': True, 'width': 1}],
        'poses': {name: pose + [[16, 8, 22, 6]] for name, pose in FIGURE['poses'].items()}, 'props': {'ball': BALL, 'sum': SUM}, 'scenes': {'play': PLAY, 'still': {'steps': [{'play': 'nod'}]}},
        'actions': [{'text': 'Play', 'scene': ['play', 'still'], 'pose': 'up', 'prop': 'ball', 'at': [14, 0]}, {'text': 'Still', 'scene': 'still'}, {'text': 'Nod', 'play': 'nod', 'pose': 'low'},
                    {'text': 'Sleep', 'mode': 'sleep', 'off': 'Wake up'}], 'mode': 'rest', 'label': 'Cube'}
STEP = ('scenes', 'still', 'steps', 0)
BALLS = ('scenes', 'play', 'steps', 0, 'props', 'ball')
NAMES = ('7', 'Rest', '', 'a' * 25, 'a b', 'ab\n', '__proto__')
# Every row is one mistake in FULL.
WRONG = [
  (('shapes', 2, 'fill'), 'Under'), (('props', 'ball', 'shapes', 0, 'fill'), 'under '),
  *[(('label',), v) for v in ('a' * 41, 5, ['Cube'], {'text': 'Cube'}, True)],
  *[(('shapes', 2, k), v) for k, v in (('edge', True), ('open', 2), ('open', 'yes'), ('open', False), ('width', 0), ('width', 17), ('width', .5), ('width', '1'), ('dash', 3))],
  (('shapes', 0, 'width'), 2), (('shapes', 0, 'open'), True), (('poses', 'up', 2), [16, 8]), (('poses', 'up', 2), [16, 8, 22]), (('poses', 'up', 2), [16, 8, 22, 6, 18, 9]), (('poses', 'up', 2, 0), 25),
  *[(('props',), v) for v in ({}, [], [BALL], 'ball', {f'p{i}': BALL for i in range(97)})], *[(('props', n), BALL) for n in NAMES],
  *[(('props', 'ball'), v) for v in (None, [], 'M0 0', {'size': [4, 4]}, {**BALL, 'strokes': [[0, 0, 1, 1]]})],
  *[(('props', 'ball', k), 'M0 0') for k in ('path', 'html', 'svg', 'url', 'text', 'texts', 'fill', 'width', 'ms')],
  *[(('props', 'ball', 'size'), v) for v in ([4], [0, 4], [201, 4], [4, 49], [4, .5], '4x4')], *[(('props', 'ball', 'shapes'), v) for v in ([], [{'fill': 'ink'}] * 9, [{'fill': 'ink'}] * 3, [{'fill': 'red'}] * 2)],
  *[(('props', 'ball', 'poses'), v) for v in ({}, {'flat': BALL['poses']['flat']}, {f'p{i}' if i else 'rest': BALL['poses']['rest'] for i in range(13)})], (('props', 'ball', 'poses', 'flat'), BALL['poses']['rest'][:1]),
  *[(('props', 'ball', 'loop'), v) for v in ([], {'poses': ['rest']}, {'poses': ['up'], 'ms': 400}, {'poses': [], 'ms': 400}, {'poses': ['rest'], 'ms': 99}, {'poses': ['rest'], 'ms': 400, 'hold': 1}, {'poses': ['rest'] * 13, 'ms': 400})],
  (('props', 'ball', 'back'), 'yes'), *[(('props', 'sum', k), v) for k, v in (('fill', GONE), ('fill', 'red'), ('width', 0), ('ms', 199), ('ms', 20001), ('ms', '900'), ('poses', BALL['poses']), ('loop', BALL['loop']), ('text', 'E = mc'))],
  *[(('props', 'sum', 'strokes'), v) for v in ([], [[0, 0]], [[0, 0, 1, 1]] * 81, [[0, 0, 61, 1]], [[0, 0, 1, 25]], [[0, 0, 1.5, 1]], 'M0 0', [[1, 1] * 41])],
  *[(('scenes',), v) for v in ({}, [], [PLAY], {f's{i}': {'steps': [{'play': 'nod'}]} for i in range(97)})], *[(('scenes', n), PLAY) for n in NAMES],
  *[(('scenes', 'still', k), v) for k, v in (('text', ' '), ('text', 'a' * 41), ('text', 5), ('often', 0), ('often', 6), ('often', 1.5), ('hours', [7, 7]), ('hours', [7]), ('hours', [7, 24]), ('room', [0]), ('room', [-1, 0]), ('room', [0, 401]), ('room', 60),
                                           ('steps', GONE), ('steps', []), ('steps', [{'play': 'nod'}] * 13), ('steps', {'play': 'nod'}), ('steps', [{'wait': 10000}] * 6 + [{'wait': 50}]), ('sound', 'x'))],
  *[(STEP, v) for v in ({}, 'nod', None, {'play': 'nod', 'wait': 100}, {'go': 5, 'wait': 100}, {'go': 5, 'times': 2}, {'times': 2}, {'wait': 100, 'times': 2}, {'turn': True, 'go': 5}, {'turn': False}, {'turn': 'left'}, {'play': 'walk'}, {'play': 'sleep'},
                        {'play': 'toString'}, {'play': ['nod']}, {'play': 'nod', 'times': 0}, {'play': 'nod', 'times': 21}, {'play': 'nod', 'go': -201}, {'play': 'nod', 'go': 401}, {'play': 'nod', 'go': 1.5}, {'go': 0}, {'go': -5}, {'go': 401}, {'go': 'far'}, {'wait': 49},
                        {'wait': 10001}, {'props': {'ball': [[0, 0]]}}, {'play': 'nod', 'url': 'x'})],
  *[((*STEP, 'props'), v) for v in ({}, [], 'ball', {'box': [[0, 0]]}, {'constructor': [[0, 0]]}, {'ball': None}, {'ball': 'flat'}, {'ball': []}, {'ball': [0, 0]}, {'ball': [[0]]}, {'ball': [[0, 0, 100]]}, {'ball': [[-401, 0]]}, {'ball': [[801, 0]]}, {'ball': [[0, -49]]},
                                    {'ball': [[0, 61]]}, {'ball': [[0, .5]]}, {'ball': [[0, 0], [1, 1]]}, {'ball': [[0, 0], [1, 1, 49]]}, {'ball': [[0, 0], [1, 1, 10001]]}, {'ball': [[0, 0], [1, 1, 100, 3601]]}, {'ball': [[0, 0], [1, 1, 100, 90, 5]]},
                                    {'ball': [[0, 0]] + [[1, 1, 100]] * 16}, {'ball': {'path': [[0, 0]]}}, {n: [[0, 0]] for n in ('ball', 'sum', 'a', 'b', 'c')})],
  (('scenes', 'play', 'steps', 1, 'props'), {'ball': 'up'}), (('scenes', 'play', 'steps', 1, 'props'), {'ball': [[0, 0]]}), (('scenes', 'play', 'steps', 2, 'props'), {'sum': 'rest'}), (('scenes', 'play', 'steps', 3), {'turn': True, 'props': {'ball': None}}),
  (('clips', 'walk'), GONE), (('scenes', 'still'), GONE), (('props', 'sum'), GONE), (('scenes',), GONE), (('props',), GONE),
  *[(('actions', 1), v) for v in ({'text': 'x', 'scene': 'none'}, {'text': 'x', 'scene': []}, {'text': 'x', 'scene': ['still', 'none']}, {'text': 'x', 'scene': ['still'] * 49}, {'text': 'x', 'scene': {'still': 1}}, {'text': 'x', 'scene': 'toString'}, {'text': 'x', 'scene': 'still', 'play': 'nod'},
                                  {'text': 'x', 'scene': 'still', 'pose': 'none'}, {'text': 'x', 'scene': 'still', 'pose': ['up']}, {'text': 'x', 'scene': 'still', 'prop': 'ball'}, {'text': 'x', 'scene': 'still', 'at': [0, 0]}, {'text': 'x', 'scene': 'still', 'prop': 'none', 'at': [0, 0]},
                                  {'text': 'x', 'scene': 'still', 'prop': 'ball', 'at': [65, 0]}, {'text': 'x', 'scene': 'still', 'prop': 'ball', 'at': [0, -49]}, {'text': 'x', 'scene': 'still', 'prop': 'ball', 'at': [0]}, {'text': 'x', 'scene': 'still', 'off': 'y'})]]


# === 1. The rules ===

class V2RuleTests(unittest.TestCase):
  browser, SAID = t461.RuleTests.browser, t514.RunwayRuleTests.SAID

  def test_under_on_figures_and_props(self):
    """Both validators keep the ground colour on plain and edged fills, open lines and a writing pen."""
    fig = copy.deepcopy(FULL)
    for shape in fig['shapes'] + fig['props']['ball']['shapes']:
      shape['fill'] = 'under'
    fig['props']['sum']['fill'] = 'under'
    doc = line(fig)
    checked = check_line(doc)
    self.assertEqual(checked['runway']['shapes'], fig['shapes'])
    self.assertEqual(checked['runway']['props'], fig['props'])
    self.assertEqual(self.browser('done(line.check(%s));' % J(doc)), checked)

  def test_both_sides_refuse_in_the_same_words(self):
    self.assertIsNone(refusal(line(FULL)))
    given = [J(line(changed(path, value, FULL))) for path, value in WRONG]
    said = [refusal(json.loads(x)) for x in given]
    self.assertEqual([WRONG[i] for i, s in enumerate(said) if s is None], [])
    self.assertEqual({s.split(':')[0] for s in said}, {'bad_line'})
    self.assertEqual(self.browser(self.SAID + 'done(%s.map((x) => say(JSON.parse(x))));' % J(given)), said)

  def test_both_sides_agree_about_anything(self):
    """Thousands of figures with something broken, moved or replaced at random: accepted by both in the same form, or refused by both in the same words."""
    dice, given = random.Random(517), []
    odd = [None, True, False, 0, 1, 2, 3, 5, 16, 17, 60, 400, -1, .5, 1e9, '', 'rest', 'up', 'flat', 'nod', 'walk', 'ball', 'sum', 'play', 'ink', 'far', 'sleep', '\u202e', 'é' * 40, [], {}, [0, 0], [[0, 0]], [[3, 4, 100]], ['nod'], {'play': 'nod'}, {'ball': [[0, 0]]}]

    def places(at, way=()):
      yield way
      for k, v in at.items() if isinstance(at, dict) else enumerate(at) if isinstance(at, list) else ():
        yield from places(v, (*way, k))

    for _ in range(2500):
      figure = copy.deepcopy(FULL)
      for _ in range(dice.choice((1, 1, 1, 2, 3))):
        way = dice.choice([w for w in places(figure) if w])
        at = figure
        for k in way[:-1]:
          at = at[k]
        how, was = dice.random(), at[way[-1]]
        if how < .35 and type(was) is int:
          at[way[-1]] = was + dice.choice((-1, 1, 2, -2, 10))
        elif how < .35 and isinstance(was, str) and way[-1] != 'fill':
          at[way[-1]] = dice.choice(('rest', 'up', 'low', 'lean', 'nod', 'walk', 'play', 'still', 'flat'))
        elif how < .55:
          del at[way[-1]]
        elif how < .65 and isinstance(at, dict):
          at[dice.choice(('back', 'open', 'width', 'times', 'go', 'props', 'label', 'at', 'off', 'x'))] = copy.deepcopy(dice.choice(odd))
        elif how < .75 and isinstance(at, list):
          at.insert(way[-1], copy.deepcopy(at[way[-1]]))
        else:
          at[way[-1]] = copy.deepcopy(dice.choice(odd))
      given.append(J(line(figure)))
    here = []
    for x in given:
      try:
        here.append(dumps(check_line(json.loads(x))))
      except t514.ApiError as err:
        here.append(f'{err.code}: {err}')
    fine = sum(x.startswith('{') for x in here)
    self.assertTrue(300 < fine < 2000, fine)
    there = self.browser("done(%s.map((x) => { try { return JSON.stringify(line.check(JSON.parse(x))); } catch (e) { return e.code + ': ' + e.message; } }));" % J(given))
    self.assertEqual([(given[i][:300], a, b) for i, (a, b) in enumerate(zip(here, there)) if a != b][:3], [])
    for x in here:                                                                            # what is stored is stored the same way again
      if x.startswith('{'):
        self.assertEqual(dumps(check_line(json.loads(x))), x)

  def test_as_many_as_there_may_be(self):
    """160 poses, 96 clips, 96 props and 96 scenes in one figure, 4 props at a time, and 60 s. One more of any is too many."""
    self.assertIsNone(refusal(line({**SMALL, 'poses': {**{f'p{i}': SMALL['poses']['rest'] for i in range(159)}, **SMALL['poses']}})))
    once, dot = {'poses': ['rest'], 'ms': 60}, {'size': [1, 1], 'fill': 'ink', 'strokes': [[0, 0, 1, 1]]}
    many = {**SMALL, 'clips': {f'c{i}': once for i in range(96)}, 'props': {f'p{i}': dot for i in range(96)}, 'scenes': {f's{i}': {'steps': [{'play': 'c0'}]} for i in range(96)}}
    four = {f'p{i}': [[0, 0]] for i in range(4)}
    self.assertIsNone(refusal(line(changed(('scenes', 's0', 'steps'), [{'wait': 10000, 'props': four}] + [{'wait': 10000}] * 5, many))))
    for steps, want in (([{'wait': 100, 'props': four}, {'wait': 100, 'props': {'p4': [[0, 0]]}}], 'runway.scenes.s0.steps[1].props: up to 4 at a time'),
                        ([{'wait': 100, 'props': four}, {'wait': 100, 'props': {'p4': [[0, 0]], 'p0': None}}], None),
                        ([{'play': 'c0', 'times': 20}] * 12, None), ([{'wait': 10000}] * 5 + [{'play': 'c0', 'times': 20}] * 6 + [{'wait': 2800}], None), ([{'wait': 10000}] * 6 + [{'play': 'c0'}], 'runway.scenes.s0: up to 60 seconds')):
      self.assertEqual(refusal(line(changed(('scenes', 's0', 'steps'), steps, many))), want and 'bad_line: ' + want)

  def test_the_examples_in_the_document(self):
    """What docs/API.md shows is a line both sides take."""
    text = (TESTS.parents[1] / 'docs/API.md').read_text('utf-8').split('#### A figure that moves')[1]
    first, second = (block.split('```')[0] for block in text.split('```js')[1:3])
    out = self.browser("let given; const LyraWidget = { island: { set: (v) => { given = v; } } };\n" + first.replace('await ', '')
                       + "\nconst more = ({ " + second + " }).runway, both = Object.assign({}, given, { runway: Object.assign({}, given.runway, more) });\ndone([given, both, line.check(given), line.check(both)]);")
    self.assertEqual([check_line(v) for v in out[:2]], out[2:])
    self.assertEqual((sorted(out[3]['runway']['props']), sorted(out[3]['runway']['scenes'])), (['ball', 'seven'], ['count', 'fetch']))

  def test_the_fingerprint(self):
    """The browser's own SHA-256 against the one of the server, around the ends of its blocks and with letters of every kind."""
    dice = random.Random(5)
    texts = ['', 'abc', 'é忘🙂'] + ['a' * n for n in (54, 55, 56, 57, 63, 64, 65, 119, 120, 128)] + [''.join(dice.choice('ab{}[]",:0159é忘') for _ in range(dice.randrange(5000))) for _ in range(60)] + [dumps(FULL), 'x' * RUNWAY_MAX_BYTES]
    got = self.browser("const bytes = (s) => { const out = []; for (const c of unescape(encodeURIComponent(s))) out.push(c.charCodeAt(0)); return out; };\ndone(%s.map((s) => LyraRunway.sha256(bytes(s))));" % J(texts))
    self.assertEqual(got, [hashlib.sha256(s.encode('utf-8')).hexdigest() for s in texts])


# === 2. How it travels ===

class V2TransportTests(t461._BarBase):
  figures, script = t514.RunwayStoreTests.figures, t461.SchemaTests.script

  def setUp(self):
    super().setUp()
    with self.app.db.tx() as c:
      c.execute('DELETE FROM meta WHERE key LIKE ?', (RUNWAY_KEY + '%',))

  def item(self, mid):
    return next(i for i in self.bar()['items'] if i['message_id'] == mid)

  def fetch(self, mid, query='', code=200, who=None):
    who = who or self.o
    status, body = who.call('GET', f'/api/v1/atrium/bar/{mid}/runway{query}')
    self.assertEqual(status, code, body)
    return body, who.last_headers

  def test_a_line_only_names_its_figure(self):
    """No point of it is in the bar. What the Owner changes is beside the fingerprint and not in it."""
    mid = self.static('Figure')
    out = self.on(mid, line(FULL, frames=[{'text': 'a'}]))['bar']['items'][0]
    pack = {k: v for k, v in check_line(line(FULL))['runway'].items() if k not in ('mode', 'label')}
    sha = hashlib.sha256(dumps(pack).encode()).hexdigest()
    self.assertEqual((out['doc'], out['runway']), (t461.stored('a'), {'sha': sha, 'mode': 'rest', 'label': 'Cube'}))
    self.assertEqual(self.item(mid), out)
    self.assertLess(len(dumps(self.bar())), 700)
    body, head = self.fetch(mid, '?v=' + sha)
    self.assertEqual((body, head['Cache-Control'], head['Vary']), (pack, 'private, max-age=31536000, immutable', 'Cookie'))
    for query in ('', '?v=', '?v=' + 'a' * 64, '?v=' + sha.upper()):                          # asked for another one: this is what there is now, and it is not kept
      body, head = self.fetch(mid, query)
      self.assertEqual((body, head['Cache-Control']), (pack, 'private, no-store'), query)
    for beside in ('', 'Basic abc', 'bearer abc'):                                             # the cookie still counts, but with such a header beside it nothing is kept
      status, body = self.o.call('GET', f'/api/v1/atrium/bar/{mid}/runway?v={sha}', None, {'Authorization': beside})
      head = self.o.last_headers
      self.assertEqual((status, body, head['Cache-Control'], head['Vary']), (200, pack, 'private, no-store', 'Cookie, Authorization'), beside)
    self.fetch(mid, '?w=1', code=422)

  def test_only_the_owner_reads_it(self):
    mid, bare = self.static('Figure'), self.static('Bare')
    self.on(mid, line(SMALL))
    self.on(bare, t461.line('a'))
    self.fetch(mid, code=401, who=t461.Client(self.base))
    for who in (self.ann, self.guest('gil')):
      for m in (mid, bare, 99999999):                                                          # nothing to learn from it, not even whether there is one
        self.assertEqual(self.fetch(m, code=403, who=who)[0].keys(), {'error', 'message'})
    self.assertEqual(self.fetch(mid)[0], SMALL)
    self.assertEqual({self.fetch(m, code=404)[0]['error'] for m in (bare, self.static('Off'), 99999999)}, {'no_runway'})
    self.off(mid)
    self.assertEqual(self.fetch(mid, code=404)[0]['error'], 'no_runway')
    self.on(mid, line(SMALL))
    with self.app.db.tx() as c:                                                               # a widget that may not be shown any more
      c.execute('UPDATE widget_states SET ended=1 WHERE message_id=?', (mid,))
    self.assertEqual(self.fetch(mid, code=404)[0]['error'], 'no_runway')

  def test_a_save_that_only_names_it(self):
    """The mode, the name and the words change without the figure on its way again. For another figure than the one that is there the server asks for all of it."""
    mid = self.static('Figure')
    rev = self.on(mid, line(FULL))['bar']['rev']
    kept, sha = self.figures()[mid], self.item(mid)['runway']['sha']
    named = lambda **head: {'v': 1, 'frames': [], 'runway': {'sha': sha, **head}}
    self.assertEqual(self.send(mid, named(mode='rest', label='Cube'))['bar']['rev'], rev)     # nothing new
    out = self.send(mid, named(mode='sleep', label=' Big\n cube '))['bar']
    self.assertEqual((out['rev'], out['items'][0]['runway']), (rev + 1, {'sha': sha, 'mode': 'sleep', 'label': 'Big cube'}))
    self.assertEqual(self.figures()[mid], {**kept, 'mode': 'sleep', 'label': 'Big cube'})
    out = self.send(mid, {**named(mode='auto', label=''), 'frames': [{'text': 'a'}]})['bar']
    self.assertEqual((out['rev'], out['items'][0]['doc'], out['items'][0]['runway']), (rev + 2, t461.stored('a'), {'sha': sha}))
    self.assertEqual(self.figures()[mid], {k: v for k, v in kept.items() if k not in ('mode', 'label')})
    for head, error in (({'mode': 'run'}, 'bad_line'), ({'label': 'a' * 41}, 'bad_line'), ({'label': 5}, 'bad_line'), ({'poses': {}}, 'bad_line'), ({'sha': 'x'}, 'bad_line'), ({'sha': 5}, 'bad_line'), ({'sha': sha.upper()}, 'bad_line')):
      self.assertEqual(self.send(mid, named(**head), 422)['error'], error, head)
    self.assertEqual(self.send(mid, named(sha='a' * 64), 409)['error'], 'runway_unknown')
    self.send(mid, line(SMALL))
    self.assertEqual(self.send(mid, named(), 409)['error'], 'runway_unknown')
    small = hashlib.sha256(dumps(SMALL).encode()).hexdigest()
    self.assertEqual(self.send(mid, named(sha=small, mode='sleep'), 422)['error'], 'bad_line')      # it cannot sleep
    self.assertEqual((self.item(mid)['runway'], self.figures()[mid]), ({'sha': small}, SMALL))
    self.send(mid, t461.line('a'))
    self.assertEqual(self.send(mid, named(sha=small), 409)['error'], 'runway_unknown')
    self.off(mid)
    self.assertEqual(self.on(mid, named(sha=small), code=409)['error'], 'runway_unknown')
    self.assertEqual(self.send(mid, named(sha=small), 409)['error'], 'bar_off')

  def test_other_words_leave_the_figure_alone(self):
    """A widget may change its words every few seconds. The figure next to them is large, and is not written again."""
    mid = self.static('Figure')
    self.on(mid, line(FULL, frames=[{'text': 'a'}]))
    sha, kept = self.item(mid)['runway']['sha'], self.figures()[mid]
    with mock.patch.object(type(self.app), '_atrium_bar_set_runway') as write:
      for text, figure in (('b', FULL), ('c', {'sha': sha, 'mode': 'rest', 'label': 'Cube'})):
        self.assertEqual(self.send(mid, {'v': 1, 'frames': [{'text': text}], 'runway': figure})['bar']['items'][0]['doc'], t461.stored(text))
      write.assert_not_called()
      self.send(mid, {'v': 1, 'frames': [{'text': 'c'}], 'runway': {'sha': sha, 'mode': 'sleep'}})
      write.assert_called_once()
    self.assertEqual(self.figures()[mid], kept)

  def test_a_figure_from_before(self):
    """As the last release stored it, with its mode between the hours and the buttons. It shows at once, and the same line again is no news."""
    mid = self.static('Figure')
    rev = self.on(mid, line(FIGURE))['bar']['rev']
    now = self.figures()[mid]
    old = {**{k: v for k, v in now.items() if k not in ('mode', 'actions')}, 'mode': now['mode'], 'actions': now['actions']}
    self.assertNotEqual(dumps(old), dumps(now))
    want = self.item(mid)
    with self.app.db.tx() as c:
      c.execute('UPDATE meta SET value=? WHERE key=?', (dumps(old), f'{RUNWAY_KEY}{mid}'))
    self.assertEqual(self.item(mid), want)
    self.assertEqual(self.fetch(mid)[1]['Cache-Control'], 'private, no-store')
    self.assertEqual(self.send(mid, line(FIGURE))['bar']['rev'], rev)
    self.assertEqual(self.send(mid, {'v': 1, 'frames': [], 'runway': {'sha': want['runway']['sha'], 'mode': 'sleep'}})['bar']['rev'], rev + 1)
    self.assertEqual(self.figures()[mid], {**now, 'mode': 'sleep'})

  def test_the_size_of_a_request(self):
    """These two calls take a whole figure, also with spaces in the JSON. No more, and the others no more than before."""
    mid, big = self.static('Figure'), line(t514.wide_figure(40, 134, 3))
    self.assertGreater(len(J(big)), 160_000)
    self.on(mid, big)
    self.send(mid, big)
    self.assertEqual(self.send(mid, {**big, 'x': 'x' * 40_000}, 413)['error'], 'body_too_large')
    status, body = self.o.call('PUT', '/api/v1/atrium/bar/order', {'message_ids': [mid], 'x': 'x' * 70_000})
    self.assertEqual((status, body['error']), (413, 'body_too_large'))

  def test_the_downgrade_saves_all_of_it(self):
    mid = self.static('Kept')
    self.on(mid, line(FULL))
    with tempfile.TemporaryDirectory() as tmp:
      snap = Path(tmp) / 'snap.sqlite'
      t514.backup.backup(self.settings.db_path, snap)
      t461.SchemaTests.to_v68(self, snap)
      self.assertEqual(self.script(snap, '--yes', '--force', '--export', Path(tmp) / 'lines.json')[0], 0)
      saved = json.loads((Path(tmp) / 'lines.json').read_text('utf-8'))['atrium_bar']
      self.assertEqual([json.loads(r['runway_json']) for r in saved], [check_line(line(FULL))['runway']])
      with t514.closing(t514.backup.sqlite3.connect(snap)) as raw:
        self.assertEqual(raw.execute("SELECT COUNT(*) FROM meta WHERE key LIKE '%bar%'").fetchone()[0], 0)


# === 3. How scenes are played ===

class V2MotionTests(unittest.TestCase):
  """atrium-runway.js with a pretend clock and screen (js/runway_world.js). A press on a button starts a scene where the figure is."""
  play = t514.RunwayMotionTests.play

  def test_a_scene_from_its_beginning_to_its_end(self):
    """The props of a step come up with it, at their place beside the figure as it stood when the scene began, softly and only for as long as the scene."""
    out = self.play("""
  line.check({ v: 1, runway: busy() }); const said = [], w = placed({ told: (text) => said.push(text), pace: { first: [600000, 600000] } }, {}); w.fig.show(busy(), 'Block'); w.run(500); const x = w.x(), d = w.side();
  const s = played(w, 'ball', () => [w.x(), w.is(), w.out()]), at = (ms) => s.rows.find((r) => r[0] >= ms), px = (r) => r[3].map((p) => [Math.round(place(p, x, d)), +p.y.toFixed(2), +p.shade.toFixed(1), p.left, p.back]);
  done({ look: d, said: said.filter((t, i) => i === said.findIndex((u) => u === t)), first: px(at(0)), half: px(at(150)), on: px(at(400)), there: px(at(900)), walked: Math.round((w.x() - x) * d), gone: s.rows.find((r) => r[0] > 900 && !r[3].length)[0], left: s.left, pending: w.pending(),
    up: s.rows.filter((r) => r[2] === 'up').length > 50, still: s.rows.filter((r) => r[0] < 1100).every((r) => r[1] === x), text: s.text, now: w.fig.state() });""")
    look = out['look'] < 0
    self.assertEqual((out['first'], out['there']), ([[44, 0, 0, look, False]], [[84, 0, 1, look, False]]))
    self.assertTrue(50 < out['half'][0][0] < 60 and out['half'][0][2] == .5 and 70 <= out['on'][0][0] <= 73 and out['on'][0][2] == 1, out)
    self.assertEqual((out['walked'], out['left'], out['pending'], out['up'], out['still'], out['text'], out['now']['text']), (20, 0, [0, 1], True, True, 'With the ball', ''), out)
    self.assertIn('With the ball', out['said'])

  def test_looking_left_everything_is_mirrored(self):
    """The same scene from the same place to both sides: every moment is the other's picture in a mirror."""
    out = self.play("""
  const go = (want) => { for (let seed = 1; seed < 40; seed++) { const w = placed({ seed }); w.fig.show(busy(), 'Block'); w.fig.act({ go: 'far' }); w.run(60000); if (w.side() === want) { const x = w.x(); return played(w, 'ball', () => [(w.x() - x) * want, w.drawn(), w.out().map((p) => [place(p, x, want), p.y, p.shade, p.d]), w.fig.state().text], 9000); } } };
  const [a, b] = [go(1), go(-1)].map((s) => s.rows.filter((r) => r[4])); let far = 0, same = 0;
  a.forEach((r, i) => { const o = b[i]; far = Math.max(far, Math.abs(r[1] - o[1]), Math.abs(r[0] - o[0]), ...r[3].map((p, k) => (o[3][k] ? Math.max(Math.abs(p[0] - o[3][k][0]), Math.abs(p[2] - o[3][k][2])) : 1))); same += r[2] === o[2]; });
  done([a.length, b.length, far, same / a.length]);""")
    self.assertTrue(out[0] == out[1] > 200 and out[2] < .03 and out[3] > .99, out)

  def test_a_ball_bounces_and_rolls(self):
    """Its way is smooth, ends softly, never dips below the ground, and leaps off it at once. It turns by the degrees it is given."""
    out = self.play("""
  const w = placed({}), scenes = { drop: { steps: [{ wait: 3000, props: { ball: [[10, 40], [20, 0, 400], [30, 16, 260], [40, 0, 260], [80, 0, 900, 360]] } }] } }; w.fig.show(busy({}, scenes), 'Block'); w.run(500); const x = w.x(), d = w.side();
  const r = played(w, 'drop', () => { const p = w.out()[0]; return p ? [place(p, x, d), p.y, p.turned] : [null]; }, 2600).rows, near = (ms, k) => r.find((q) => q[0] >= ms)[k];
  let low = 9, jump = 0; r.forEach((q, i) => { low = Math.min(low, q[2]); if (i) jump = Math.max(jump, Math.abs(q[2] - r[i - 1][2]), Math.abs(q[1] - r[i - 1][1])); });
  const v = (ms) => (near(ms + 34, 2) - near(ms, 2)) / 34; done({ low, jump, ground: near(400, 2), hop: near(660, 2), before: v(350), after: v(420), end: r.at(-1).slice(1), soft: near(1810, 1) - near(1760, 1), quick: near(1300, 1) - near(1250, 1) });""")
    self.assertTrue(-.05 < out['low'] <= .05 and out['jump'] < 5 and out['ground'] < 1.5 and 15 < out['hop'] <= 16.01 and out['before'] < -.1 and out['after'] > .06, out)
    self.assertTrue(out['end'] == [80, 0, 360] and 0 <= out['soft'] < .5 and out['quick'] > 2, out)

  def test_a_prop_has_poses_too(self):
    """One with a loop moves on every way, and until it is told to be in a pose. From then on it needs no frame."""
    out = self.play("""
  const w = placed({}), scenes = { sit: { steps: [{ wait: 1000, props: { ball: [[44, 0]], crate: [[60, 0]] } }, { wait: 2000, props: { ball: 'flat', crate: 'empty' } }, { wait: 2000, props: { ball: [[50, 0, 500]] } }, { wait: 1500, props: { ball: null, crate: null } }] } };
  w.fig.show(busy({}, scenes), 'Block'); w.run(500); const r = played(w, 'sit', () => [w.out(), w.frames], 6400).rows, of = (from, to, back) => new Set(r.filter((q) => q[0] >= from && q[0] < to).map((q) => q[1].find((p) => p.back === back).d)).size, frames = (from, to) => r.filter((q) => q[0] >= from && q[0] < to).length;
  done({ loop: of(400, 1000, false), crate: of(0, 1000, true), to: [of(1010, 1450, false) > 9, of(1010, 1450, true) > 9], still: frames(1460, 2990), again: of(3100, 4990, false) > 5, gone: r.filter((q) => q[0] > 5330 && q[1].length).length });""")
    self.assertTrue(5 < out['loop'] < 15 and out['crate'] == 1, out)
    self.assertEqual((out['to'], out['still'], out['again'], out['gone']), ([True, True], 0, True, 0))

  def test_it_writes_stroke_by_stroke(self):
    """Longer and longer, in the order of the strokes, at an even pace, never mirrored. It stays until the end, and then fades slowly."""
    out = self.play("""
  const all = []; for (const seed of [1, 2, 3, 4]) { const w = placed({ seed }); w.fig.show(busy(), 'Block'); w.fig.act({ go: 'far' }); w.run(60000); const was = w.side(), s = played(w, 'sum', () => [w.out()[0], w.x(), w.side()], 20000);
    const r = s.rows.filter((q) => q[1]), long = (d) => d.split('M').slice(1).map((p) => p.split(/[QL]/).length), ms = (n) => { const q = r.find((q) => q[1].d.split('M').length > n); return q && Math.round(q[0]); }; let grows = true; r.forEach((q, i) => { if (i && q[1].d.length < r[i - 1][1].d.length && q[0] < 2900) grows = grows && q[1].d.length > r[i - 1][1].d.length - 9; });
    let pause = 0, since = 0; r.forEach((q, i) => { if (i && q[1].d !== r[i - 1][1].d) since = q[0]; if (q[0] < 2400) pause = Math.max(pause, q[0] - since); });
    const full = r.find((q) => q[0] >= 3000)[1], end = r.at(-1), fade = r.filter((q) => q[0] > 3000 && q[1].shade < 1);
    all.push([was, ms(1), ms(2), ms(3), grows, full.d, full.left, full.shade, full.back, r[5][1].shade, Math.round(fade.at(-1)[0] - fade[0][0]), Math.round(r.find((q) => q[0] >= 3010)[2] - r[0][2]), s.rows.find((q) => q[1] && q[0] > 2600 && q[3] === -1) !== undefined, s.left, pause]); }
  done(all);""")
    self.assertEqual({row[0] for row in out}, {1, -1})
    for was, first, second, third, grows, full, left, shade, back, soon, fade, went, turned, rest, pause in out:
      self.assertTrue(first < 60 and 1000 < second < 1500 and 1900 < third < 2500 and grows and 1150 < fade <= 1200, out)
      self.assertTrue(400 < pause < 600, out)                                                # lifting the pen takes time as well
      self.assertEqual((full, left, shade, back, soon, went, turned, rest), ('M0 40L40 0M60 20L100 20M160 0L160 40', False, 1, True, 1, 40, True, 0))

  def test_it_gets_on_while_it_plays(self):
    """play with go: at an even pace, as far as it says, forward or back, and the feet of its clip decide how that looks."""
    out = self.play("""
  const all = [30, -30].map((go) => { const w = placed({}); w.fig.show(busy({}, { creep: { text: 'x', room: [40, 40], steps: [{ play: 'nod', times: 3, go }, { play: 'nod', go: 7 }, { wait: 300 }] } }), 'Block'); w.run(500); const x = w.x(), d = w.side(), r = played(w, 'creep', () => [(w.x() - x) * d], 9000).rows, at = (ms) => r.find((q) => q[0] >= ms)[1];
    let most = 0; r.forEach((q, i) => { if (i) most = Math.max(most, Math.abs(q[1] - r[i - 1][1])); }); return [at(900), at(1800), at(2400), r.at(-1)[1], most]; }); done(all);""")
    for (half, there, end, last, most), go in zip(out, (30, -30)):
      self.assertTrue(abs(half - go / 2) < .5 and abs(there - go) < .3 and end == last and abs(end - go - 7) < .011 and most < .4, out)

  def test_it_stops_at_the_edge(self):
    """play with go where the strip ends before the way does: as far as the edge and no farther, also when the next step begins and when the scene ends."""
    out = self.play("""
  const all = [400, -400].map((go) => [[{ play: 'nod', times: 3, go }, { play: 'nod', go: go / 8 }, { wait: 900 }], [{ play: 'nod', go }]].map((steps) => {
    const w = placed({}, {}, 300, 140); w.fig.show(busy({}, { creep: { text: 'x', steps } }), 'Block'); w.run(500); const d = w.side(), r = played(w, 'creep', () => [w.x()], 4000).rows.map((q) => q[1]);
    return [Math.min(...r), Math.max(...r), r.at(-1), (go > 0) === (d > 0) ? 400 : 300]; })); done(all.flat());""")
    for low, high, last, edge in out:
      self.assertTrue(300 <= low < high <= 400 and last == edge, out)

  def test_every_scene_has_its_turn(self):
    """As from a deck of cards: each comes up before any comes up again, in an order that changes, and one with often: 5 five times as often as one with 1."""
    out = self.play("""
  const some = (often) => Object.fromEntries('abcdefgh'.split('').map((n, i) => [n, Object.assign({ text: n, steps: [{ wait: 400 }] }, often[i] ? { often: often[i] } : {})]));
  const days = (often, more, o) => { const said = [], w = placed(Object.assign({ told: (s) => { if (s) said.push(s); }, pace: { first: [100, 100], walk: [3000, 5000], dozes: [9999, 9999] } }, o), {}); w.fig.show(busy(Object.assign({ idle: undefined }, more), some(often)), 'Block'); w.run(3600000); return said; };
  const even = days([]), rounds = []; for (let i = 0; i + 8 <= even.length; i += 8) rounds.push(even.slice(i, i + 8).sort().join('')); const orders = new Set(); for (let i = 0; i + 8 <= even.length; i += 8) orders.add(even.slice(i, i + 8).join(''));
  const odd = days([5, 1, 3, 3, 3, 3, 3, 3]), n = (c) => odd.filter((x) => x === c).length; done({ all: even.length, rounds: new Set(rounds).size, first: rounds[0], orders: orders.size, twice: even.concat(odd).filter((x, i, a) => i && i !== even.length && x === a[i - 1]).length, more: n('a') / n('c'), less: n('b') / n('c') });""")
    self.assertTrue(out['all'] > 150 and out['first'] == 'abcdefgh' and out['orders'] > 15 and out['twice'] == 0, out)
    self.assertLess(out['rounds'], 4)                                                        # two rounds may meet in one of these lines, never more
    self.assertTrue(1.5 < out['more'] < 1.85 and .25 < out['less'] < .42, out)

  def test_a_scene_waits_for_its_hour_and_its_room(self):
    """The crate from 11 to 14, the sum where there is room behind it as well, and in a strip it can only sit in no scene that walks."""
    out = self.play("""
  const seen = (hour, width, o, more) => { const said = new Set(), w = world(Object.assign({ hour, told: (s) => { if (s) said.add(s); }, pace: { first: [100, 100], walk: [3000, 5000], dozes: [9999, 9999] } }, o)); const b = busy({ idle: undefined }); b.scenes.sum.text = 'Sum'; b.scenes.here = { text: 'Here', steps: [{ wait: 300 }] }; b.scenes.step = { text: 'Step', steps: [{ go: 5 }] }; Object.assign(b, more);
    w.fig.show(b, 'Block'); w.fig.place(300, width, width >= 120); let up = false; w.run(1800000, () => { up = up || w.is() === 'up'; }); return [[...said].sort().join(' '), up, ['ball', 'crate', 'sum', ['crate', 'here'], 'step'].map((scene) => w.fig.can({ scene }))]; };
  done([seen(12, 600), seen(15, 600), seen(10, 600), seen(12, 125), seen(12, 105), seen(12, 62), seen(12, 600, { typing: true }), seen(12, 600, { calm: true }), seen(12, 600, {}, { mode: 'rest' })]);""")
    every = [True] * 5
    self.assertEqual(out, [['A crate Here Step Sum With the ball', True, every], ['Here Step Sum With the ball', True, [True, False, True, True, True]], ['Here Step Sum With the ball', True, [True, False, True, True, True]],
                           ['A crate Here Step With the ball', True, [True, True, False, True, True]], ['A crate Here', False, [False, True, False, True, False]], ['Here', False, [False, False, False, True, False]],
                           ['', False, every], ['', False, every], ['', False, every]])

  def test_a_button_with_scenes(self):
    """Another one with each press. A sleeping figure wakes for it and lies down again, and without room nothing happens."""
    out = self.play("""
  const w = placed({}); w.fig.show(busy({ mode: 'sleep' }), 'Block'); w.run(5000); const seen = [], is = []; for (let i = 0; i < 12; i++) { const s = played(w, ['ball', 'crate', 'sum'], () => [], 60000); seen.push(s.text); is.push(w.is()); }
  const twice = seen.some((s, i) => i && s === seen[i - 1]); w.fig.place(300, 44, false); w.run(3000); const n = w.draws; w.fig.act({ scene: ['ball', 'sum'] }); w.run(100); done([[...new Set(seen)].sort(), twice, [...new Set(is)], w.is(), w.out().length]);""")
    self.assertEqual(out, [['', 'A crate', 'With the ball'], False, ['asleep'], 'asleep', 0])

  def test_a_press_on_it_and_a_pointer_do_not_end_it(self):
    """Neither while it plays nor while it walks a little: it does all of it, and goes as far as it would have."""
    self.assertEqual(self.play("""
  const all = [(w) => w.fig.point(w.x() - 300 + 20), (w) => w.fig.hold(true), (w) => w.fig.notice(), (w) => { w.fig.point(w.x() - 300 - 5); w.fig.point(null); }].flatMap((what) => [700, 1900].map((ms) => { const w = placed({}); w.fig.show(busy(), 'Block'); w.run(500); const x = w.x(); w.fig.act({ scene: 'ball' }); w.run(ms); const is = w.is(); what(w);
    const was = w.fig.state().text; let up = 0; w.run(6000, () => { up += w.is() === 'up'; }); return [is, was, up > 20, Math.round(Math.abs(w.x() - x)), w.out().length, w.fig.state().text]; }));
  done(all);"""), [['rest', 'With the ball', True, 20, 0, ''], ['up', 'With the ball', True, 20, 0, '']] * 4)

  def test_what_ends_it_at_once(self):
    """Its buttons, its modes, another figure and too little room: it gets up or lies down from where it is, and the props fade. A hidden page and reduced motion: they are gone."""
    out = self.play("""
  const ends = { sleep: (w) => w.fig.show(Object.assign(busy({ mode: 'sleep' }), { sha: 'a' }), 'Block'), nod: (w) => w.fig.act({ play: 'nod' }), far: (w) => w.fig.act({ go: 'far' }), other: (w) => w.fig.show(busy({ size: [41, 28] }), 'Other'), less: (w) => w.fig.place(300, 60, false), aside: (w) => { w.fig.place(w.x() + 30, 200, true); }, props: (w) => { const b = busy(); b.props.ball.size = [5, 5]; w.fig.show(Object.assign(b, { sha: 'b' }), 'Block'); },
    hidden: (w) => w.fig.pause(true), calm: (w) => { w.o.calm = true; w.fig.refresh(); } }, out = {};
  for (const [k, end] of Object.entries(ends)) { const w = placed({ seed: 4, pace: { first: [600000, 600000] } }); w.fig.show(Object.assign(busy(), { sha: 'a' }), 'Block'); w.run(500); w.fig.act({ scene: 'ball' }); w.run(700); const was = w.out().length; end(w); const row = [was, w.fig.state().text, w.out().length]; w.run(250); row.push(w.out().map((p) => p.shade > 0 && p.shade < .2).join()); w.run(150); row.push(w.out().length); w.run(30000); row.push(w.is(), /NaN/.test(w.drawn())); out[k] = row; }
  done(out);""")
    soft, gone = [1, '', 1, 'true', 0], [1, '', 0, '', 0]
    self.assertEqual({k: v[:5] for k, v in out.items()}, {**dict.fromkeys(('sleep', 'nod', 'far', 'less', 'aside', 'props'), soft), **dict.fromkeys(('other', 'hidden', 'calm'), gone)})
    self.assertEqual({k: v[5:] for k, v in out.items()}, {**dict.fromkeys(out, ['rest', False]), 'sleep': ['asleep', False]})

  def test_a_figure_with_the_same_fingerprint(self):
    """A bar that comes again with nothing new, or with another name, goes on without a break. Another fingerprint is another figure, or the same one with other scenes."""
    self.assertEqual(self.play("""
  const w = placed({}); w.fig.show(Object.assign(busy(), { sha: 'a' }), 'Block'); w.run(500); w.fig.act({ scene: 'ball' }); w.run(400); const n = w.out().length; w.fig.show(Object.assign(busy(), { sha: 'a' }), 'Cube'); const row = [n, w.fig.state().text, w.out().length, w.fig.btn.attrs['aria-label']];
  w.fig.show(Object.assign(busy({}, { here: { text: 'New', steps: [{ wait: 300 }] } }), { sha: 'b' }), 'Cube'); row.push(w.fig.state().text, w.fig.can({ scene: 'here' })); w.run(3000); w.fig.act({ scene: 'here' }); w.run(100); done(row.concat(w.fig.state().text));"""),
      [1, 'With the ball', 1, 'Cube', '', True, 'New'])

  def test_random_days_with_scenes(self):
    """Any figure and any events in any order: what is out belongs to a scene or is about to be gone, nothing leaves the strip's rules, and at rest there are no frames."""
    out = self.play("""
  const wrong = [], bad = (...what) => { if (wrong.length < 5) wrong.push(what); }; let scenes = 0, most = 0, idle = 0;
  for (let seed = 1; seed <= 60 && !wrong.length; seed++) {
    const dice = world({ seed: seed * 89 + 3 }).random, any = (a) => a[Math.floor(dice() * a.length)], int = (a, b) => a + Math.floor(dice() * (b - a + 1)); let free = 0;
    const w = world({ seed, hz: any([60, 75, 120, 144]), told: (s) => { scenes += !!s; }, pace: seed % 3 ? { first: [100, 900], walk: [1000, 9000], dozes: [1, 4], doze: [600000, 3600000] } : undefined });
    const way = (there) => { const path = Array.from({ length: int(1, 5) }, () => [int(-60, 160), int(-10, 40), int(50, 2000)].concat(dice() < .3 ? [int(-720, 720)] : [])); return there ? path : [path[0].slice(0, 2)].concat(path.slice(1)); };
    const scene = () => { const there = new Set(), steps = []; for (let n = int(1, 6); n > 0; n--) { const props = {}; for (const p of ['ball', 'crate', 'sum']) if (dice() < .4) { const r = dice(); if (there.has(p) && r < .3) { props[p] = null; there.delete(p); } else if (there.has(p) && p !== 'sum' && r < .6) props[p] = any(['rest', p === 'ball' ? 'flat' : 'empty']); else { props[p] = way(there.has(p)); there.add(p); } }
        const r = dice(), step = r < .4 ? { play: any(['nod', 'notice', 'look']), times: int(1, 4) } : r < .55 ? { play: 'nod', go: int(-30, 60) } : r < .7 ? { go: int(1, 90) } : r < .8 ? { turn: true } : { wait: int(50, 4000) }; steps.push(Object.keys(props).length ? Object.assign(step, { props }) : step); }
      return Object.assign({ text: 'x', steps }, dice() < .5 ? { room: [int(0, 60), int(0, 120)] } : {}, dice() < .3 ? { often: int(1, 5) } : {}, dice() < .2 ? { hours: [int(0, 11), int(12, 23)] } : {}); };
    const some = () => { const b = busy(any([{}, { idle: undefined }, { night: [23, 7] }, { mode: 'rest' }, { mode: 'sleep' }]), Object.fromEntries(Array.from({ length: int(1, 6) }, (_, i) => ['s' + i, scene()]))), r = dice(); if (r < .3) delete b.poses.turn; if (r > .7) delete b.poses.stand; return Object.assign(line.check({ v: 1, runway: b }).runway, { sha: String(id++) }); }; let id = 0;
    let fig = some(), lo = 0, wide = 300, paused = false; w.fig.show(fig, 'a'); w.fig.place(lo, wide, true);
    for (let i = 0; i < 90 && !wrong.length; i++) {
      const r = dice(), o = w.o, names = Object.keys(fig.scenes);
      if (r < .12) { lo = int(0, 400); wide = any([60, 80, 119, 120, 240, 500, 1200]); w.fig.place(lo, wide, wide >= 120); } else if (r < .3) w.fig.point(dice() < .4 ? null : dice() * wide); else if (r < .55) w.fig.act({ scene: dice() < .5 ? any(names) : names }); else if (r < .6) w.fig.act(any([{ go: 'far' }, { play: 'nod' }]));
      else if (r < .66) { const { mode, ...rest } = fig; fig = Object.assign(rest, dice() < .5 ? { mode: any(['rest', 'sleep']) } : {}); w.fig.show(fig, 'b'); } else if (r < .69) { fig = some(); w.fig.show(fig, 'c'); w.fig.place(lo, wide, wide >= 120); } else if (r < .74) w.fig.pause(paused = !paused); else if (r < .76) { o.calm = !o.calm; w.fig.refresh(); } else if (r < .8) w.fig.hold(dice() < .5); else if (r < .83) w.fig.notice();
      const ms = any([1, 20, 90, 400, 1500, 6000, 60000, 900000]), here = [seed, i, w.is()]; free = 0;
      w.run(ms, (t) => { const on = w.out(); most = Math.max(most, on.length); if (on.length && !w.fig.state().text) { free = free || t; if (t - free > 1260) bad('left over', on.length, here); } else free = 0; });
      const x = w.x(), [f, t] = w.pending(), text = w.drawn() + w.fig.btn.style.transform + JSON.stringify(w.out());
      if (/NaN|undefined|Infinity|null/.test(text)) bad('a broken outline', here); if (f + t !== (paused || (o.calm && !fig.night) ? 0 : 1)) bad('scheduled', f, t, here); if ((o.calm || paused) && (f || w.out().length || w.fig.state().text)) bad('something moves', here);
      if (ms >= 1500 && !paused && !w.fig.state().text && (x < lo - .01 || x > lo + wide - 40 + .01)) bad('outside its room', x, lo, wide, here);
      if (!f && t) { idle += 1; if (w.fig.state().text === '' && w.out().length) bad('out without a frame', here); }
    }
  }
  done({ wrong, scenes, most, idle });""")
    self.assertEqual(out['wrong'], [])
    self.assertTrue(out['scenes'] > 500 and 3 <= out['most'] <= 8 and out['idle'] > 500, out)


if __name__ == '__main__':
  unittest.main()
