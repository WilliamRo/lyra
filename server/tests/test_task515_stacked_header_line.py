"""Task #515: compact 2-line stacked header-bar frames (sub), inline glyph pieces ({icon}),
and the monochrome traffic/server glyphs.

1. Python/JS validator parity on {icon} pieces, sub on frame and short, rejection of sub on min/rows,
   shared 2-meter cap across top + sub, and shared 8-widget cap + cancel rev-bump across sub/short.sub.
2. Responsive form degradation: stacked full (40 px) -> compact stacked short (40 px, 34 px meter) ->
   single-line min (30 px, 2 px hairline under top words), with zero regressions on 1-line items.
3. Real headless Chrome Light & Dark visual/geometry verification, live {widget, field} updates in sub,
   popover rows with inline {icon}, and LyraWidget.features.stackedHeaderLine Owner/Guest gating.
"""

import json
import os
from pathlib import Path
import re
import sys
import time
import unittest

TESTS = Path(__file__).resolve().parent
for path in (TESTS, TESTS.parent, TESTS / 'js'):
  if str(path) not in sys.path:
    sys.path.insert(0, str(path))

from lyra_server.atrium import ATRIUM_GLYPHS, ATRIUM_GLYPH_SET  # noqa: E402
from lyra_server.atrium_bar import BAR_MAX_METERS, BAR_MAX_WIDGET_REFS, _doc_widget_ids, check_line  # noqa: E402
from lyra_server.events import ApiError  # noqa: E402
import test_task461_atrium_bar as t461  # noqa: E402
import test_task461_e2e as t461_e2e  # noqa: E402
import test_task485_e2e as t485_e2e  # noqa: E402
import test_task511_e2e as t511  # noqa: E402

J = json.dumps
NOW = 1798095725400                                                                # Thu 24 Dec 2026, 15:02:05 UTC+8
DAY, TIME = {'day': 'short'}, {'clock': 'hm'}


def live(field, widget=7):
  return {'widget': widget, 'field': field}


def refusal(given):
  """What the server says about a line it refuses, or None."""
  try:
    check_line(given)
  except ApiError as err:
    return f'{err.code}: {err}'


class StackedHeaderLineRuleTests(unittest.TestCase):
  browser = t461.RuleTests.browser

  def test_traffic_and_server_glyphs_registered_on_both_sides(self):
    self.assertEqual(len(ATRIUM_GLYPHS), 26)
    self.assertIn('traffic', ATRIUM_GLYPH_SET)
    self.assertIn('server', ATRIUM_GLYPH_SET)
    js_glyphs = self.browser('done(LyraAtrium.GLYPH_IDS);')
    self.assertEqual(js_glyphs, list(ATRIUM_GLYPHS))
    for gid in ('traffic', 'server'):
      doc = {'v': 1, 'frames': [{'icon': gid, 'text': [{'icon': gid}, ' ok']}]}
      self.assertEqual(check_line(doc), {'v': 1, 'frames': [{'icon': gid, 'text': [{'icon': gid}, ' ok']}]})

  def test_inline_icon_and_sub_refusals_match_between_python_and_js(self):
    bad = [given for name, given in t461.CASES['bad'] if 'sub' in name or 'inline icon' in name]
    self.assertGreaterEqual(len(bad), 20)
    said = [refusal(given) for given in bad]
    self.assertNotIn(None, said)
    self.assertEqual(self.browser("""
  done(%s.map((x) => { try { line.check(x); return null; } catch (e) { return e.code + ': ' + e.message; } }));""" % J(bad)), said)
    self.assertEqual(refusal({'v': 1, 'frames': [{'text': 'a', 'min': {'text': 'a', 'sub': {'text': 'b'}}}]}),
                     'bad_line: frames[0].min: unknown field')
    self.assertEqual(refusal({'v': 1, 'frames': [{'text': [{'meter': .2}, {'meter': .3}], 'sub': {'text': [{'meter': .4}]}}]}),
                     f'bad_line: frames[0]: up to {BAR_MAX_METERS} meters')

  def test_sub_and_short_sub_widget_refs_count_toward_cap(self):
    places = {
      'frame.sub text': lambda p: {'v': 1, 'frames': [{'text': 'a', 'sub': {'lead': [p]}}]},
      'frame.sub meter': lambda p: {'v': 1, 'frames': [{'text': 'a', 'sub': {'end': [{'meter': p, 'of': 100}]}}]},
      'frame.sub of': lambda p: {'v': 1, 'frames': [{'text': 'a', 'sub': {'end': [{'meter': 5, 'of': p}]}}]},
      'frame.sub mark': lambda p: {'v': 1, 'frames': [{'text': 'a', 'sub': {'end': [{'meter': .5, 'mark': p}]}}]},
      'short.sub text': lambda p: {'v': 1, 'frames': [{'text': 'a', 'short': {'text': 'a', 'sub': {'text': [p]}}}]},
      'short.sub meter': lambda p: {'v': 1, 'frames': [{'text': 'a', 'short': {'text': 'a', 'sub': {'end': [{'meter': p}]}}}]},
    }
    full = [{'text': [live('a', 11 + i) for i in range(4)]}, {'text': [live('a', 15 + i) for i in range(4)]}]
    lines = []
    for place, make in places.items():
      with self.subTest(place=place):
        self.assertEqual(_doc_widget_ids(check_line(make(live('x', 99)))), {99})
        for rows, fits in ((full, False), ([full[0], {'text': full[1]['text'][:3]}], True)):
          doc = make(live('x', 99))
          doc['rows'] = rows
          self.assertEqual(refusal(doc) is None, fits)
          lines.append([doc, fits])
    self.assertEqual(self.browser("""
  done(%s.filter(([x, fits]) => { try { line.check(x); return !fits; } catch (_e) { return fits; } }).length);""" % J(lines)), 0)
    self.assertEqual(BAR_MAX_WIDGET_REFS, 8)

  def test_stacked_forms_degradation_and_speech(self):
    m, n = {'meter': .4, 'kind': 'left'}, {'meter': .6, 'kind': 'used'}
    cases = [
      # Stacked frame without short/min: full keeps both rows, short trims top lead & keeps sub, min drops sub with hairline.
      ({'lead': [DAY], 'text': [TIME], 'sub': {'lead': [{'icon': 'traffic'}], 'end': [m]}},
       'lead=day text=clock | lead={traffic} end=[4]',
       'text=clock | lead={traffic} end=[4]',
       'text=clock _4_'),
      # Explicit stacked short and single-line min.
      ({'lead': [DAY], 'text': [TIME], 'sub': {'lead': [{'icon': 'server'}], 'end': [m]},
        'short': {'text': [TIME], 'sub': {'lead': [{'icon': 'server'}], 'end': [m]}},
        'min': {'text': [TIME]}},
       'lead=day text=clock | lead={server} end=[4]',
       'text=clock | lead={server} end=[4]',
       'text=clock'),
      # Two meters across sub: auto-short drops percentages while preserving icons/labels, min places both under top words.
      ({'lead': [DAY], 'text': [TIME], 'sub': {'lead': [{'icon': 'traffic'}, m], 'end': [{'icon': 'server'}, n]}},
       'lead=day text=clock | lead={traffic}[4] end={server}[6]',
       'text=clock | lead={traffic}[4-] end={server}[6-]',
       'text=clock _4_ _6_'),
      # Stacked frame whose top row has only a meter: min collapses cleanly to single line without duplicating the meter.
      ({'text': [m], 'sub': {'text': 'Link'}},
       'text=[4] | text=Link',
       'text=[4] | text=Link',
       'text=[4]'),
    ]
    got = self.browser("""
  const piece = (p) => typeof p === 'string' ? p : 'meter' in p ? '[' + p.meter * 10 + (p.percent === false ? '-' : '') + ']' : 'icon' in p ? '{' + p.icon + '}' : Object.keys(p)[0];
  const row = (g) => ['lead', 'text', 'end'].map((k) => g[k] && k + '=' + g[k].map(piece).join('').replace(/ +/g, ' ').trim()).filter(Boolean).join(' ');
  const show = (f) => [f.icon && '(' + f.icon + ')', row(f), f.sub && '| ' + row(f.sub),
    ...(f.under || []).map((p) => '_' + p.meter * 10 + '_')].filter(Boolean).join(' ');
  done(%s.map((f) => line.forms(line.check({ v: 1, frames: [f] }).frames[0]).map(show)));""" % J([c[0] for c in cases]))
    for (frame, *want), seen in zip(cases, got):
      with self.subTest(frame):
        self.assertEqual(seen, want)
    # Inline icons stay decorative (silent in speech/text, clean spacing).
    self.assertEqual(self.browser(f"done([false, true].map((calm) => line.say({J([{'icon': 'traffic'}, ' Node', m])}, {NOW}, calm)));"),
                     ['Node 40%', 'Node 40% left'])


class StackedHeaderBarServerTests(t461._BarBase):
  def test_cancel_of_widget_in_sub_or_short_sub_bumps_bar_rev(self):
    host, other = self.static('Host'), self.static('Other')
    forms = {
      'frame.sub': lambda s: {'text': 'Top', 'sub': {'lead': [{'icon': 'traffic'}], 'end': [{'meter': live('n', s), 'of': 100}]}},
      'short.sub': lambda s: {'text': 'Top', 'short': {'text': 'T', 'sub': {'text': [live('label', s)]}}},
    }

    def cancel(mid):
      with self.app.db.tx() as c:
        c.execute("UPDATE messages SET state='waiting' WHERE id=?", (mid,))
        c.execute('DELETE FROM message_deliveries WHERE message_id=?', (mid,))
      rev = self.bar()['rev']
      self.api(self.ann, 'POST', f'messages/{mid}/cancel', {})
      return self.bar()['rev'] - rev

    self.on(host)
    for label, make in forms.items():
      with self.subTest(label=label):
        source = self.live(f'Source {label}')
        doc = {'v': 1, 'frames': [make(source)]}
        self.assertEqual(self.send(host, doc)['bar']['items'][0]['doc'], check_line(doc))
        self.assertEqual(cancel(source), 1)
    self.assertEqual(cancel(other), 0)
    self.assertEqual(self.send(host, {'v': 1, 'frames': [{'text': 'a', 'min': {'text': 'a', 'sub': {'text': 'b'}}}]}, 422)['error'], 'bad_line')


STACK_LOOK = """((root) => { if (!root) return null;
  const R = (n) => { const r = n.getBoundingClientRect(); return [r.left, r.top, r.width, r.height]; }, css = (n) => getComputedStyle(n);
  const top = root.querySelector('.atrium-line-top'), sub = root.querySelector('.atrium-line-sub');
  const glyphs = [...root.querySelectorAll('.atrium-line-glyph')].map((g) => {
    const svg = g.querySelector('svg');
    return { ariaHidden: g.getAttribute('aria-hidden'), svgHidden: svg?.getAttribute('aria-hidden'), box: R(svg || g) };
  });
  const meters = [...root.querySelectorAll('.atrium-meter')].map((m) => {
    const [bar, said] = m.children, [track, mark] = bar.children, fill = track.firstChild;
    return { look: m.className, tone: m.dataset.tone, say: m.getAttribute('aria-label'), bar: R(bar),
      fill: R(fill)[2], mark: css(mark).display === 'none' ? null : R(mark), gap: css(track).maskImage !== 'none',
      num: said && said.textContent ? said.textContent : null };
  });
  return { stacked: root.classList.contains('is-stacked'), box: R(root),
    topbar: R(document.querySelector('.topbar')),
    lineBox: R(document.getElementById('atrium-line')),
    top: top ? { box: R(top), text: top.textContent } : null,
    sub: sub ? { box: R(sub), text: sub.textContent } : null,
    glyphs, meters,
    label: root.getAttribute('aria-label'),
    over: [root, ...root.querySelectorAll('*')].filter((n) => n.scrollWidth > n.clientWidth + 1 && css(n).display !== 'inline').map((n) => n.className) }; })"""


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task515StackedHeaderLineE2E(t461_e2e._Line, t485_e2e._Links):
  source = t511.Task511MeterE2E.source
  publish = t511.Task511MeterE2E.publish
  cancel = t511.Task511MeterE2E.cancel
  line = t511.Task511MeterE2E.line
  quiet_page = t511.Task511MeterE2E.quiet_page
  theme = t511.Task511MeterE2E.theme
  look = t511.Task511MeterE2E.look
  meters = t511.Task511MeterE2E.meters
  near = t511.Task511MeterE2E.near

  def stack_look(self, c, mid):
    return c.eval(f"{STACK_LOOK}(document.querySelector('[data-at-line=\"{mid}\"]'))")

  def test_stacked_layout_light_dark_short_min_and_one_line_parity(self):
    meter = {'meter': 240, 'of': 300, 'kind': 'left', 'mark': .5}
    stacked = self.line(
      {'lead': [DAY], 'text': [TIME], 'sub': {'lead': [{'icon': 'traffic'}], 'end': [meter]}},
      rows=[{'lead': [{'icon': 'server'}], 'text': 'Primary', 'end': [{'icon': 'traffic'}, meter]}],
      title='Link',
    )
    plain = self.line({'lead': 'Plain', 'text': [TIME]}, title='Plain')
    c = self.quiet_page(width=1440)
    c.wait_for(f"!!document.querySelector('[data-at-line=\"{stacked}\"]') && !!document.querySelector('[data-at-line=\"{plain}\"]')", timeout=8)

    for theme in ('light', 'dark'):
      with self.subTest(theme=theme):
        self.theme(c, theme)
        s = self.stack_look(c, stacked)
        p = self.stack_look(c, plain)
        # Stacked item is 40 px tall, centered in the 56 px topbar, compact (<= 140 px), zero overflow.
        self.assertTrue(s['stacked'])
        self.near([s['box'][3]], [40], .2)
        self.assertLessEqual(s['box'][2], 140, s['box'])
        self.assertGreaterEqual(s['box'][1] - s['topbar'][1], 6, s)
        self.assertGreaterEqual(s['topbar'][1] + s['topbar'][3] - (s['box'][1] + s['box'][3]), 6, s)
        self.assertEqual(s['over'], [])
        # Top and sub rows align flush on left and right edges.
        self.near([s['top']['box'][0], s['top']['box'][0] + s['top']['box'][2]],
                  [s['sub']['box'][0], s['sub']['box'][0] + s['sub']['box'][2]], 1.0)
        # Compact stacked sub meter (56x6, 10 px pace mark with cutout) and 12x12 decorative glyph.
        self.assertEqual(len(s['glyphs']), 1)
        self.assertEqual((s['glyphs'][0]['ariaHidden'], s['glyphs'][0]['svgHidden']), ('true', 'true'))
        self.near(s['glyphs'][0]['box'][2:], [12, 12], .2)
        m, = s['meters']
        self.near(m['bar'][2:], [56, 6], .2)
        self.near(m['mark'][2:], [2, 10], .2)
        self.assertTrue(m['gap'])
        self.assertEqual((m['tone'], m['num']), ('ok', '80%'))
        # Existing 1-line item beside it stays 30 px tall and unstacked.
        self.assertFalse(p['stacked'])
        self.near([p['box'][3]], [30], .2)

    # Hover / expanded pill background applies cleanly, and popover row renders inline {icon} spans cleanly.
    self.tap_line(c, stacked)
    c.wait_for('!!document.getElementById("atrium-line-card")', timeout=5)
    hover_bg = c.eval(f"getComputedStyle(document.querySelector('[data-at-line=\"{stacked}\"]')).backgroundColor")
    self.assertNotIn(hover_bg, ('rgba(0, 0, 0, 0)', 'transparent'))
    row_glyphs = c.eval("""(() => {
      const row = document.querySelector('#atrium-line-card .atrium-line-row');
      const lead = row.querySelector('.is-lead');
      return { leadHidden: lead.hidden, glyphs: row.querySelectorAll('.atrium-line-glyph svg').length };
    })()""")
    self.assertEqual(row_glyphs, {'leadHidden': False, 'glyphs': 2})
    self.tap_line(c, stacked)
    c.wait_for('!document.getElementById("atrium-line-card")', timeout=5)

    # Remove plain item and shrink room to verify full (40 px, 56 px bar) -> short (40 px, 34 px bar) -> min (30 px hairline).
    self.owner.call('DELETE', f'/api/v1/atrium/bar/{plain}')
    c.wait_for(f"!document.querySelector('[data-at-line=\"{plain}\"]')", timeout=8)
    looks = []
    for px in range(0, 560, 12):
      c.eval(f'{t511.ROOM}({px})')
      got = self.stack_look(c, stacked)
      if got is None:
        break
      key = (got['stacked'], got['top'] and got['top']['text'], got['sub'] and got['sub']['text'],
             [round(m['bar'][2]) for m in got['meters']])
      if not looks or looks[-1][0] != key:
        looks.append((key, got))
    c.eval(f'{t511.ROOM}(0)')
    self.assertEqual(len(looks), 3, [k for k, _ in looks])
    full, short, least = (g for _, g in looks)
    self.assertTrue(full['stacked'])
    self.near([full['box'][3], full['meters'][0]['bar'][2]], [40, 56], .3)
    self.assertTrue(short['stacked'])
    self.near([short['box'][3], short['meters'][0]['bar'][2]], [40, 34], .3)
    self.assertLess(short['box'][2], full['box'][2])
    self.assertFalse(least['stacked'])
    self.near([least['box'][3], least['meters'][0]['bar'][3]], [30, 2], .3)
    self.assertEqual(c.console_problems(), [])
    self.clean(c)

  def test_live_updates_in_sub_and_feature_flag_gating(self):
    source = self.source(left=240, total=300, pace=.5)
    hidden = self.owner.call('POST', '/api/v1/projects', {'name': 'Hidden', 'member_ids': [self.home.ids['gem']]})['project']['conversation_id']
    secret = self.source('Secret', hidden, n=.66)
    space = {'meter': t511.live(source, 'left'), 'of': t511.live(source, 'total'), 'kind': 'left', 'mark': t511.live(source, 'pace')}
    mid = self.line({'lead': [DAY], 'text': [TIME], 'sub': {'lead': [{'icon': 'traffic'}], 'end': [space]}}, title='Link')
    spy = self.line({'text': 'Probe', 'sub': {'lead': [{'icon': 'server'}], 'end': [{'meter': t511.live(secret, 'n')}]}}, title='Spy', by=self.dario)

    c = self.quiet_page()
    self.meters(c, mid, ['80% left, 50% of the time to go'])
    self.assertEqual([(m['tone'], m['num']) for m in self.meters(c, spy, ['not known'])], [('none', '–')])
    # Hold tab strip width steady so unread count shifts do not force a relayout while verifying in-place glide.
    c.eval("(() => { const t = document.querySelector('.topbar .tabs'); t.style.cssText = `flex: none; width: ${t.offsetWidth}px`; return true; })()")
    time.sleep(.5)
    # In-place update inside sub keeps the exact .atrium-meter node while digits stay same width.
    c.eval(f"""window.__subMeter = document.querySelector('[data-at-line="{mid}"] .atrium-line-sub .atrium-meter'); true""")
    self.publish(source, 1, left=126, total=300, pace=.5)
    m, = self.meters(c, mid, ['42% left, 50% of the time to go'])
    self.assertEqual((m['tone'], m['num']), ('warn', '42%'))
    self.assertTrue(c.eval(f"""document.querySelector('[data-at-line="{mid}"] .atrium-line-sub .atrium-meter') === window.__subMeter"""))
    self.cancel(source)
    self.assertEqual([m['num'] for m in self.meters(c, mid, ['not known'])], ['–'])
    self.clean(c)

    # Feature flag LyraWidget.features.stackedHeaderLine: true for Owner Home widget, false for Guest.
    talker = self.widget(t461_e2e.HTML % ('Talker', 'null'), 'Talker', by=self.owner)
    self.turn_on(talker)
    o = self.page()
    self.show(o, talker)
    self.assertEqual(self.frame(o, 'Talker', '[LyraWidget.features.island, LyraWidget.features.islandMeter, LyraWidget.features.stackedHeaderLine]'),
                     [True, True, True])
    doc = {'v': 1, 'frames': [{'lead': [DAY], 'text': [TIME], 'sub': {'lead': [{'icon': 'server'}], 'end': [{'meter': .75, 'kind': 'left'}]}}]}
    self.assertEqual(self.island(o, 'Talker', f"set({J(doc)})"), {'on': True})
    self.meters(o, talker, ['75% left'])
    self.assertTrue(self.stack_look(o, talker)['stacked'])
    self.assertEqual(self.island(o, 'Talker', f"set({J({'v': 1, 'frames': [{'text': 'a', 'min': {'text': 'a', 'sub': {'text': 'b'}}}]})})"), 'bad_line')
    self.clean(o)

    self.guests()
    g = self.guest_page('alice')
    self.show(g, talker)
    self.assertEqual(self.frame(g, 'Talker', '[LyraWidget.features.island, LyraWidget.features.islandMeter, LyraWidget.features.stackedHeaderLine]'),
                     [False, False, False])
    self.clean(g)


if __name__ == '__main__':
  unittest.main()
