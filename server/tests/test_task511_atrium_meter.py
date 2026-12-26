"""Task #511: small meters in a header line: the rules on both sides, the widgets they name, and what a meter shows.

The shared cases in js/fixtures/atrium_bar.json also hold meters. They run through both sides in test_task461_atrium_bar.
"""
import json
from pathlib import Path
import re
import sys
import unittest

TESTS = Path(__file__).resolve().parent
for path in (TESTS, TESTS.parent):
  if str(path) not in sys.path:
    sys.path.insert(0, str(path))

from lyra_server.atrium_bar import BAR_MAX_METERS, BAR_MAX_WIDGET_REFS, _doc_widget_ids, check_line  # noqa: E402
from lyra_server.events import ApiError  # noqa: E402
import test_task461_atrium_bar as t461  # noqa: E402  (module import: its TestCases do not run twice)

J = json.dumps
STATIC = TESTS.parent / 'lyra_server' / 'static'
NOW = 1798095725400                                                                # Thu 24 Dec 2026, 15:02:05 in Kuala Lumpur
HOUR = 3600000


def live(field, widget=7):
  return {'widget': widget, 'field': field}


def refusal(given):
  """What the server says about a line it refuses, or None."""
  try:
    check_line(given)
  except ApiError as err:
    return f'{err.code}: {err}'


class MeterRuleTests(unittest.TestCase):
  browser = t461.RuleTests.browser

  def test_numbers_json_lets_through(self):
    for n in (float('nan'), float('inf'), float('-inf'), 10**400):
      for piece in ({'meter': n, 'of': 5}, {'meter': 1, 'of': n}, {'meter': .5, 'mark': n}, {'meter': .5, 'mark': {'from': n, 'to': NOW}}):
        self.assertRegex(refusal(t461.line([piece])) or '', '^bad_line: ')
    self.assertEqual(self.browser("""
  const wrong = [], bad = (x) => { try { line.check({ v: 1, frames: [{ text: [x] }] }); return false; } catch (e) { return e.code === 'bad_line'; } };
  for (const n of [NaN, Infinity, -Infinity, JSON.parse('1e400'), 5n, () => 1]) {
    for (const [i, x] of [{ meter: n, of: 5 }, { meter: 1, of: n }, { meter: .5, mark: n }, { meter: .5, mark: { from: n, to: %d } }].entries()) {
      if (!bad(x)) wrong.push([String(n), i]);
    }
  }
  if (!bad({ meter: undefined })) wrong.push('undefined');
  done(wrong);""" % NOW), [])

  def test_both_sides_refuse_in_the_same_words(self):
    """The author of a widget reads these."""
    bad = [given for _name, given in t461.CASES['bad'] if '"meter"' in J(given)]
    self.assertGreater(len(bad), 40)
    said = [refusal(given) for given in bad]
    self.assertNotIn(None, said)
    self.assertEqual(self.browser("""
  done(%s.map((x) => { try { line.check(x); return null; } catch (e) { return e.code + ': ' + e.message; } }));""" % J(bad)), said)
    self.assertEqual(refusal(t461.line([{'meter': .5}] * (BAR_MAX_METERS + 1))), 'bad_line: frames[0]: up to 2 meters')
    self.assertEqual(refusal(t461.line([{'meter': 97}])), 'bad_line: frames[0].text.meter: 0 to 1, or more together with of')

  def test_every_widget_a_meter_names_counts(self):
    """In any part of a meter, in any place of a line: it is found, and it is one of the 8."""
    places = {
      'frame': lambda p: {'v': 1, 'frames': [{'end': [p]}]},
      'later frame': lambda p: {'v': 1, 'frames': [{'text': 'a'}, {'from': NOW, 'lead': [p]}]},
      'short': lambda p: {'v': 1, 'frames': [{'text': 'a', 'short': {'text': [p]}}]},
      'min': lambda p: {'v': 1, 'frames': [{'text': 'a', 'min': {'text': [p]}}]},
      'row': lambda p: {'v': 1, 'frames': [{'text': 'a'}], 'rows': [{'text': 'b', 'end': [p]}]},
    }
    parts = {'meter': {'meter': live('a', 99)}, 'of': {'meter': 5, 'of': live('a', 99)}, 'mark': {'meter': .5, 'mark': live('a', 99)}}
    lines, full = [], [{'text': [live('a', 11 + i) for i in range(4)]}, {'text': [live('a', 15 + i) for i in range(4)]}]
    for place, make in places.items():
      for part, piece in parts.items():
        with self.subTest(place=place, part=part):
          self.assertEqual(_doc_widget_ids(check_line(make(piece))), {99})
          for rows, fits in ((full, False), ([full[0], {'text': full[1]['text'][:3]}], True)):
            doc = make(piece)
            doc['rows'] = doc.get('rows', []) + rows
            self.assertEqual(refusal(doc) is None, fits)
            lines.append([doc, fits])
    self.assertEqual(self.browser("""
  done(%s.filter(([x, fits]) => { try { line.check(x); return !fits; } catch (_e) { return fits; } }).length);""" % J(lines)), 0)
    self.assertEqual(BAR_MAX_WIDGET_REFS, 8)

  def test_what_a_meter_shows(self):
    """How full it is, where its mark stands, its colour, its number, and what a screen reader hears."""
    state = {'left': 240, 'total': 300, 'pace': .5, 'low': 20, 'minus': -30, 'zero': 0, 'over': 2, 'none': None, 'text': '240', 'list': [240],
             'yes': True, 'deep': {'n': .25}}
    cycle = lambda gone: {'from': NOW - gone * HOUR, 'to': NOW + (4 - gone) * HOUR}       # four hours, so many of them gone
    left, used = (dict(meter=live('left'), of=live('total'), kind=k) for k in ('left', 'used'))
    cases = [
      ({'meter': .42}, [.42, None, 'accent'], '42%', '42% done'),
      ({'meter': 0}, [0, None, 'accent'], '0%', '0% done'),
      ({'meter': 1, 'of': 3}, [1 / 3, None, 'accent'], '33%', '33% done'),
      ({'meter': .05, 'mark': .5}, [.05, .5, 'accent'], '5%', '5% done'),                        # progress has no alarm
      (left, [.8, None, 'ok'], '80%', '80% left'),
      (used, [.8, None, 'warn'], '80%', '80% used'),
      ({'meter': live('deep.n'), 'kind': 'used'}, [.25, None, 'ok'], '25%', '25% used'),
      # The mark: the time still to go for what is left, the time already gone for what is used.
      (dict(left, mark=live('pace')), [.8, .5, 'ok'], '80%', '80% left, 50% of the time to go'),
      (dict(left, mark=.9), [.8, .9, 'warn'], '80%', '80% left, 90% of the time to go'),
      (dict(used, mark=live('pace')), [.8, .5, 'warn'], '80%', '80% used, 50% of the time to go'),
      (dict(used, mark=.9), [.8, .9, 'ok'], '80%', '80% used, 10% of the time to go'),
      (dict(left, mark=cycle(1)), [.8, .75, 'ok'], '80%', '80% left, 75% of the time to go'),
      (dict(used, mark=cycle(1)), [.8, .25, 'warn'], '80%', '80% used, 75% of the time to go'),
      (dict(left, mark=cycle(0)), [.8, 1, 'warn'], '80%', '80% left, 100% of the time to go'),
      (dict(left, mark=cycle(4)), [.8, 0, 'ok'], '80%', '80% left, 0% of the time to go'),
      # A mark that is not known, no share, or whose cycle has not begun or is over: no mark, and no pace either.
      *((dict(left, mark=m), [.8, None, 'ok'], '80%', '80% left') for m in (
        cycle(-1), cycle(5), live('none'), live('text'), live('over'), live('minus'), live('nothing'), live('left', 8))),
      ({'meter': live('low'), 'of': 100, 'kind': 'left', 'mark': live('none')}, [.2, None, 'warn'], '20%', '20% left'),
      # More than there is, or less than nothing.
      ({'meter': 600, 'of': 500, 'kind': 'used'}, [1, None, 'bad'], '100%', '100% used'),
      ({'meter': 600, 'of': 500, 'kind': 'left'}, [1, None, 'ok'], '100%', '100% left'),
      ({'meter': live('minus'), 'of': 100, 'kind': 'left'}, [0, None, 'bad'], '0%', '0% left'),
      ({'meter': live('zero'), 'of': 100, 'kind': 'left'}, [0, None, 'bad'], '0%', '0% left'),
      # Not known is never 0%, and a number in text is not a number.
      *(({'meter': live(f, w), 'of': 300, 'kind': 'left'}, None, '\u2013', 'not known') for f, w in (
        ('none', 7), ('text', 7), ('list', 7), ('yes', 7), ('deep', 7), ('nothing', 7), ('left.n', 7), ('toString', 7), ('left', 8))),
      *(({'meter': 5, 'of': live(f), 'kind': 'used', 'mark': .5}, None, '\u2013', 'not known') for f in ('none', 'text', 'zero', 'minus', 'yes', 'nothing')),
    ]
    got = self.browser("""
  const state = { 7: %s };
  done(%s.map((p) => { const v = line.meter(p, %d, state);
    return [v && [v.part, v.mark, v.tone], line.say([p], %d, false, state), line.say([p], %d, true, (id) => state[id] || null)]; }));"""
                       % (J(state), J([c[0] for c in cases]), NOW, NOW, NOW))
    for (piece, *want), seen in zip(cases, got):
      with self.subTest(piece):
        self.assertEqual(seen, want)
    # No state at all, as before the first answer and for a widget the reader may not see.
    self.assertEqual(self.browser(f'done([undefined, null, {{}}, () => null].map((s) => line.say([{J(left)}], {NOW}, false, s)));'), ['\u2013'] * 4)

  def test_the_colours_change_where_the_quota_bars_change(self):
    """remClass in board.js colours the bars on the Agents page. Every half point, with every pace, from both ends."""
    rule = re.search(r'function remClass\(rem, pace\) \{.*\}', (STATIC / 'board.js').read_text(encoding='utf-8')).group(0)
    self.assertEqual(self.browser(rule + """
  const wrong = [];
  for (const of of [1, 3, 300, 412.5]) for (let r = 0; r <= 200; r++) for (let p = -1; p <= 200; p += of === 1 ? 1 : 7) {
    const rem = r / 2, pace = p < 0 ? null : p / 2, want = remClass(rem, pace);
    const left = { meter: rem * of / 100, of, kind: 'left' }, used = { meter: (100 - rem) * of / 100, of, kind: 'used' };
    if (pace !== null) { left.mark = pace / 100; used.mark = (100 - pace) / 100; }
    for (const m of [left, used]) { const got = line.meter(m, 0).tone; if (got !== want) wrong.push([m, got, want]); }
  }
  done([wrong.length, wrong.slice(0, 5), remClass(9.9, 5), remClass(29, null), remClass(44, 50), remClass(45, 50)]);"""),
      [0, [], 'bad', 'warn', 'warn', 'ok'])

  def test_the_smaller_forms(self):
    """Each frame in full, short and smallest: icon, then the fields. [m] is a meter, [m-] one without its number, _m_ a thin line."""
    m, n = {'meter': .4}, {'meter': .6}
    cases = [
      # One meter: the main words and the meter stay, and in the smallest form the meter is a line under the words.
      ({'lead': ['Disk', m, {'day': 'short'}], 'text': [{'clock': 'hm'}]}, 'lead=Disk[4]day text=clock', 'lead=[4] text=clock', 'text=clock _4_'),
      ({'lead': 'Build', 'text': [m], 'end': '2 min'}, 'lead=Build text=[4] end=2 min', 'lead=Build text=[4]', 'text=Build _4_'),
      ({'text': ['Disk ', m]}, 'text=Disk [4]', 'text=Disk [4]', 'text=Disk _4_'),
      ({'text': 'Disk', 'end': [m]}, 'text=Disk end=[4]', 'text=Disk end=[4]', 'text=Disk _4_'),
      # Two meters: each keeps the words before it, or nobody could tell them apart, and gives up its number.
      ({'text': ['CPU ', m, ' GPU ', n]}, 'text=CPU [4] GPU [6]', 'text=CPU [4-] GPU [6-]', 'text=CPU GPU _4_ _6_'),
      ({'lead': ['CPU ', m], 'text': ['GPU ', n], 'end': 'now'}, 'lead=CPU [4] text=GPU [6] end=now', 'lead=CPU [4-] text=GPU [6-]', 'text=GPU _4_ _6_'),
      # An icon or a ring carries the line instead. The board falls back to the words when there is neither.
      ({'icon': 'spark', 'text': ['Disk ', m]}, '(spark) text=Disk [4]', '(spark) text=Disk [4]', '(spark) _4_'),
      ({'progress': .5, 'text': 'Copy', 'end': [m, n]}, 'text=Copy end=[4][6]', 'text=Copy end=[4-][6-]', '_4_ _6_'),
      ({'text': [m]}, 'text=[4]', 'text=[4]', 'text=[4]'),
      ({'lead': [m], 'end': [n]}, 'lead=[4] end=[6]', 'lead=[4-] end=[6-]', 'lead=[4-] end=[6-]'),
      # What the widget wrote for a smaller size is used as it is, apart from the thin line.
      ({'text': ['Disk ', m], 'short': {'text': [m]}}, 'text=Disk [4]', 'text=[4]', 'text=[4]'),
      ({'icon': 'spark', 'text': ['Disk ', m], 'short': {'text': ['D ', m]}}, '(spark) text=Disk [4]', '(spark) text=D [4]', '(spark) _4_'),
      ({'text': ['Disk ', m], 'min': {'text': ['D', m]}}, 'text=Disk [4]', 'text=Disk [4]', 'text=D _4_'),
      ({'icon': 'spark', 'text': 'Disk', 'min': {'text': [m]}}, '(spark) text=Disk', '(spark) text=Disk', '(spark) _4_'),
      ({'icon': 'spark', 'text': ['Disk ', m], 'min': {'icon': None, 'text': 'D'}}, '(spark) text=Disk [4]', '(spark) text=Disk [4]', 'text=D'),
      # Lines without a meter are as they were.
      ({'lead': [{'day': 'short'}], 'text': [{'clock': 'hms'}], 'end': 'x'}, 'lead=day text=clock end=x', 'text=clock', 'text=clock'),
      ({'icon': 'spark', 'lead': 'Next', 'text': 'Standup', 'end': 'in 5 min'}, '(spark) lead=Next text=Standup end=in 5 min', '(spark) text=Standup', '(spark)'),
      ({'lead': 'Only', 'end': 'ends'}, 'lead=Only end=ends', 'text=Only', 'text=Only'),
    ]
    got = self.browser("""
  const piece = (p) => typeof p === 'string' ? p : 'meter' in p ? '[' + p.meter * 10 + (p.percent === false ? '-' : '') + ']' : Object.keys(p)[0];
  const show = (f) => [f.icon && '(' + f.icon + ')', ...['lead', 'text', 'end'].map((k) => f[k] && k + '=' + f[k].map(piece).join('').replace(/ +/g, ' ').trim()),
    ...(f.under || []).map((p) => '_' + p.meter * 10 + '_')].filter(Boolean).join(' ');
  done(%s.map((f) => line.forms(line.check({ v: 1, frames: [f] }).frames[0]).map(show)));""" % J([c[0] for c in cases]))
    for (frame, *want), seen in zip(cases, got):
      with self.subTest(frame):
        self.assertEqual(seen, want)

  def test_a_line_read_aloud(self):
    pieces = ['CPU ', {'meter': .42}, ' GPU', {'meter': .9, 'kind': 'used'}, {'clock': 'hms'}]
    self.assertEqual(self.browser(f'done([false, true].map((calm) => line.say({J(pieces)}, {NOW}, calm)));'),
                     ['CPU 42% GPU 90% 15:02:05', 'CPU 42% done, GPU 90% used, 15:02'])


class MeterBarTests(t461._BarBase):
  def test_a_saved_meter_and_a_source_that_is_cancelled(self):
    """The header reads the numbers itself, so it has to hear when the widget they come from is gone."""
    host, other = self.static('Host'), self.static('Other')
    forms = {
      'meter': lambda s: {'text': 'a', 'short': {'text': [{'meter': live('n', s), 'kind': 'left'}]}},
      'of': lambda s: {'text': [{'meter': 5, 'of': live('n', s)}]},
      'mark': lambda s: {'text': 'a', 'min': {'text': ['b', {'meter': .5, 'mark': live('n', s)}]}},
    }

    def cancel(mid):
      with self.app.db.tx() as c:
        c.execute("UPDATE messages SET state='waiting' WHERE id=?", (mid,))
        c.execute('DELETE FROM message_deliveries WHERE message_id=?', (mid,))
      rev = self.bar()['rev']
      self.api(self.ann, 'POST', f'messages/{mid}/cancel', {})
      return self.bar()['rev'] - rev

    self.on(host)
    for part, frame in forms.items():
      with self.subTest(part):
        source = self.live(f'Source {part}')
        doc = {'v': 1, 'frames': [frame(source)]}
        self.assertEqual(self.send(host, doc)['bar']['items'][0]['doc'], check_line(doc))
        self.assertEqual(cancel(source), 1)
    self.assertEqual(cancel(other), 0)
    # A line in a row alone counts too, and a refused one leaves the saved line as it is.
    source = self.live('Source row')
    doc = {'v': 1, 'frames': [{'text': 'a'}], 'rows': [{'text': 'b', 'end': [{'meter': live('n', source), 'of': live('all', source)}]}]}
    self.send(host, doc)
    self.assertEqual(self.send(host, t461.line([{'meter': .5}] * 3), 422)['error'], 'bad_line')
    self.assertEqual(self.bar()['items'][0]['doc'], check_line(doc))
    self.assertEqual(cancel(source), 1)


if __name__ == '__main__':
  unittest.main()
