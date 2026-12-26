"""Task #511 in real headless Chrome: small meters in the Owner's header line and in the card under it.

1. Three sizes, dark and light: a 48 px bar, a 32 px bar, and a thin line under the words that takes no room. The colours are
   those of the quota bars on the Agents page.
2. The card: bars and numbers of all rows line up, and a row with a meter still opens its link.
3. Live numbers change the meter in place while every widget is closed. Without a number it is empty and says so. A line shows
   nothing of a widget that its author may not read.
4. A widget learns from features.islandMeter whether it may send one. A Guest's may not.
"""

import json
import os
from pathlib import Path
import re
import sys
import time
import unittest

TESTS = Path(__file__).resolve().parent
for path in (TESTS.parent, TESTS, TESTS / 'js'):
  if str(path) not in sys.path:
    sys.path.insert(0, str(path))

import test_task461_e2e as t461  # noqa: E402  (module imports: their TestCases do not run twice)
import test_task485_e2e as t485  # noqa: E402

J = json.dumps
THEMES = ('light', 'dark')
TONES = ('ok', 'warn', 'bad')
DAY, TIME = {'day': 'short'}, {'clock': 'hm'}
# A line or a card as drawn: its fields, and every meter with its boxes as [left, top, width, height].
LOOK = """((root) => { if (!root) return null;
  const R = (n) => { const r = n.getBoundingClientRect(); return [r.left, r.top, r.width, r.height]; }, css = (n) => getComputedStyle(n);
  const inside = (n) => { const a = document.createRange(); a.selectNodeContents(n); return R(a); };
  return { box: R(root), fields: [...root.querySelectorAll('.is-lead, .is-text, .is-end')].filter((n) => !n.hidden).map((n) => [n.className, n.textContent, R(n)]),
    meters: [...root.querySelectorAll('.atrium-meter')].map((m) => { const [bar, said] = m.children, num = said?.textContent ? said : null, [track, mark] = bar.children, fill = track.firstChild;
      return { look: m.className, tone: m.dataset.tone, say: m.getAttribute('aria-label'), role: m.getAttribute('role'), bar: R(bar), fill: R(fill)[2], colour: css(fill).backgroundColor,
        mark: css(mark).display === 'none' ? null : R(mark), gap: css(track).maskImage !== 'none', num: num ? num.textContent : null,
        numAt: num ? inside(num) : null, ink: num ? css(num).color : null, bold: num ? css(num).fontWeight : null }; }),
    over: [root, ...root.querySelectorAll('*')].filter((n) => n.scrollWidth > n.clientWidth + 1 && css(n).display !== 'inline').map((n) => n.className) }; })"""
# Take room from the header, as more apps would.
ROOM = """((px) => { let e = document.getElementById('__room'); if (!e) { e = document.createElement('div'); e.id = '__room'; document.querySelector('.topbar .tabs').after(e); }
  e.style.cssText = `flex: none; width: ${px}px`; window.dispatchEvent(new Event('resize'));
  return new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(() => r(true)))); })"""
# The bars of the Agents page in the same document, and the colours that lie under a line.
BARS = """(() => { const box = document.createElement('div'); document.body.append(box); const out = {};
  for (const tone of ['ok', 'warn', 'bad']) { const n = document.createElement('span'); n.className = 'fill ' + tone; box.append(n); out[tone] = getComputedStyle(n).backgroundColor; }
  box.style.background = 'var(--card)'; out.under = [getComputedStyle(box).backgroundColor, getComputedStyle(document.querySelector('.topbar')).backgroundColor]; box.remove(); return out; })()"""


def live(mid, field):
  return {'widget': mid, 'field': field}


def rgb(css):
  """'rgb(1, 2, 3)' or 'color(srgb .1 .2 .3)' as three shares."""
  n = [float(x) for x in re.findall(r'-?[\d.]+(?:e-?\d+)?', css.replace('srgb', ''))][:3]
  return n if css.startswith('color(') else [x / 255 for x in n]


def contrast(a, b):
  def light(css):
    r, g, b = (x / 12.92 if x <= .04045 else ((x + .055) / 1.055) ** 2.4 for x in rgb(css))
    return .2126 * r + .7152 * g + .0722 * b
  hi, lo = sorted((light(a), light(b)), reverse=True)
  return (hi + .05) / (lo + .05)


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task511MeterE2E(t461._Line, t485._Links):
  def source(self, title='Source', conv=None, **public):
    return self.make(conv or self.task(f'{title} task')['conversation_id'], title, mode='live', public=public)

  def publish(self, mid, rev, **public):
    self.home.agents['gem'].call('PATCH', f'/api/v1/messages/{mid}/widget', {'expected_rev': rev, 'public': public})

  def cancel(self, mid):
    with self.home.app.db.tx() as c:
      c.execute("UPDATE messages SET state='waiting' WHERE id=?", (mid,))
      c.execute('DELETE FROM message_deliveries WHERE message_id=?', (mid,))
    self.owner.call('POST', f'/api/v1/messages/{mid}/cancel', {'reason': 'done'})

  def line(self, *frames, rows=(), title='Host', by=None):
    """A line of a widget that nobody has opened."""
    doc = dict({'v': 1, 'frames': [dict(f) for f in frames]}, **({'rows': list(rows)} if rows else {}))
    mid = self.widget(t461.HTML % (title, 'null'), title, by=by or self.owner)
    self.turn_on(mid, doc)
    return mid

  def quiet_page(self, theme='light', width=1440):
    """A chat without widgets, so nothing but the header draws anything."""
    conv = self.other_conv()
    self.text('Only words here', conv)
    c = self.page(width, 900, theme)
    c.eval(f'openConv({conv}, {{ user: true }}), true')
    self.settles(c, {'conv': conv})
    return c

  def theme(self, c, theme):
    c.send('Emulation.setEmulatedMedia', {'features': [{'name': 'prefers-color-scheme', 'value': theme}, {'name': 'prefers-reduced-motion', 'value': 'reduce'}]})
    c.eval("new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(() => r(true))))")

  def look(self, c, mid):
    return c.eval(f"{LOOK}(document.querySelector('[data-at-line=\"{mid}\"]'))")

  def meters(self, c, mid, want, timeout=8):
    """Wait until the line's meters say this, and return them."""
    end, got = time.time() + timeout, None
    while time.time() < end:
      got = self.look(c, mid)
      if got and [m['say'] for m in got['meters']] == want:
        return got['meters']
      time.sleep(.1)
    self.assertEqual(got and [m['say'] for m in got['meters']], want)

  def sizes(self, c, mid):
    """Every look the line takes while its room shrinks to nothing."""
    c.wait_for(f"!!document.querySelector('[data-at-line=\"{mid}\"]')", timeout=8)
    looks = []
    for px in range(0, 520, 12):
      c.eval(f'{ROOM}({px})')
      got = self.look(c, mid)
      if got is None:
        break
      # Normalize live HH:MM clock digits so a minute tick mid-loop never creates a duplicate layout state.
      key = lambda x: (
        [(f[0], re.sub(r'\d\d:\d\d', 'HH:MM', f[1]) if 'is-time' in f[0] else f[1]) for f in x['fields']],
        [m['look'] for m in x['meters']],
      )
      if not looks or key(looks[-1]) != key(got):
        looks.append(got)
    self.assertIsNone(got, 'the line never ran out of room')
    c.eval(f'{ROOM}(0)')
    return looks

  def near(self, got, want, by=.6, msg=None):
    self.assertEqual(len(got), len(want), msg)
    for a, b in zip(got, want):
      self.assertAlmostEqual(a, b, delta=by, msg=msg or (got, want))

  # --- 1. In the header ------------------------------------------------------------------------------------------

  def test_three_sizes(self):
    mid = self.line({'lead': ['Disk', {'meter': 240, 'of': 300, 'kind': 'left', 'mark': .5}, DAY], 'text': [TIME]})
    c = self.quiet_page()
    full, short, least = self.sizes(c, mid)
    for look in (full, short, least):
      self.near([look['box'][0] + look['box'][2], look['box'][1], look['box'][3]], [full['box'][0] + full['box'][2], full['box'][1], 30])   # it shrinks to the right
      self.assertEqual([(m['tone'], m['say'], m['role']) for m in look['meters']], [('ok', '80% left, 50% of the time to go', 'img')])
      self.assertEqual(look['over'], [])
    clock = r'\d\d:\d\d'
    self.assertRegex('|'.join(f[1] for f in full['fields']), rf'^Disk80%\w+ \d+ \w+\|{clock}$')
    self.assertRegex('|'.join(f[1] for f in short['fields']), rf'^80%\|{clock}$')
    self.assertRegex('|'.join(f[1] for f in least['fields']), rf'^{clock}$')
    for look, wide in ((full, 48), (short, 32)):
      m, = look['meters']
      x, y, w, h = m['bar']
      self.near([w, h, y % 1, m['fill'] / w], [wide, 7, 0, .8], .01)                         # on whole pixels from top to bottom
      self.near(m['mark'], [x + wide / 2 - 1, y - 2, 2, 11], .01)
      self.assertEqual((m['gap'], m['num']), (True, '80%'))
      self.near([y + 3.5], [m['numAt'][1] + m['numAt'][3] / 2], 1.6)                          # level with the digits
      self.near([m['numAt'][0]], [x + w + 7])
    m, words = least['meters'][0], least['fields'][0][2]
    self.assertEqual((m['num'], m['mark'], m['gap']), (None, None, False))
    self.near(m['bar'], [words[0], least['box'][1] + 25, words[2], 2], .01)                    # under the words, and just as wide
    self.near([m['fill'] / m['bar'][2]], [.8], .01)
    self.assertGreaterEqual(m['bar'][1], words[1] + words[3] - 4)
    # It takes no room: the same line without a meter is as wide.
    plain = self.line({'lead': 'Disk', 'text': [TIME]}, title='Plain')
    self.near([self.sizes(c, plain)[-1]['box'][2]], [least['box'][2]], .01)
    self.clean(c)

  def test_two_meters_keep_their_names(self):
    cpu, gpu = {'meter': .42, 'kind': 'used'}, {'meter': .93, 'kind': 'used'}
    mid = self.line({'lead': ['CPU', cpu, 'GPU', gpu], 'text': [TIME]})
    icon = self.line({'icon': 'spark', 'text': 'Sync', 'end': [{'meter': .3}, {'meter': .6}]}, title='Icon')
    c = self.quiet_page()
    c.wait_for(f"!!document.querySelector('[data-at-line=\"{icon}\"]')", timeout=8)
    self.owner.call('DELETE', f'/api/v1/atrium/bar/{icon}')
    c.wait_for(f"!document.querySelector('[data-at-line=\"{icon}\"]')", timeout=8)
    full, short, least = self.sizes(c, mid)
    self.assertRegex('|'.join(f[1] for f in full['fields']), r'^CPU42%GPU93%\|\d\d:\d\d$')
    self.assertRegex('|'.join(f[1] for f in short['fields']), r'^CPUGPU\|\d\d:\d\d$')                    # the names stay, the numbers go
    self.assertRegex('|'.join(f[1] for f in least['fields']), r'^\d\d:\d\d$')
    self.assertEqual([[(m['tone'], m['num'], m['bold']) for m in look['meters']] for look in (full, short)],
                     [[('ok', '42%', '400'), ('bad', '93%', '600')], [('ok', None, None), ('bad', None, None)]])
    self.assertEqual([[round(m['bar'][2]) for m in look['meters']] for look in (full, short)], [[48, 48], [32, 32]])
    (a, b), words = (m['bar'] for m in least['meters']), least['fields'][0][2]
    self.near([a[0], b[0] + b[2], b[0] - a[0] - a[2], a[2], a[1]], [words[0], words[0] + words[2], 2, b[2], b[1]], .05)   # side by side under the words
    # Under an icon.
    self.owner.call('DELETE', f'/api/v1/atrium/bar/{mid}')
    self.turn_on(icon, {'v': 1, 'frames': [{'icon': 'spark', 'text': 'Sync', 'end': [{'meter': .6}]}]})
    least = self.sizes(c, icon)[-1]
    self.assertEqual((least['fields'], len(least['meters'])), ([], 1))
    self.near([least['box'][2], least['meters'][0]['bar'][2]], [15 + 18, 15], .05)            # as wide as the icon
    self.clean(c)

  def test_the_colours_of_the_agents_page(self):
    """Also after the theme changes. The bars and their numbers stand out from the header in both."""
    shares = {'ok': .8, 'warn': .2, 'bad': .05}
    mids = {tone: self.line({'text': [tone, {'meter': n, 'kind': 'left'}]}, title=tone) for tone, n in shares.items()}
    done = self.line({'text': ['done', {'meter': .5, 'mark': .7}]}, title='done')
    c = self.quiet_page(width=1920)
    for theme in (*THEMES, THEMES[0]):
      self.theme(c, theme)
      bars, seen = c.eval(BARS), {}
      for tone, mid in {**mids, 'accent': done}.items():
        m, = self.meters(c, mid, [f"{round(100 * shares.get(tone, .5))}% {'done' if tone == 'accent' else 'left'}"])
        self.assertEqual((m['tone'], m['bold']), (tone, '600' if tone == 'bad' else '400'))
        seen[tone] = m['colour']
        for under in bars['under']:
          self.assertGreaterEqual(contrast(m['colour'], under), 3, (theme, tone, m['colour'], under))
          self.assertGreaterEqual(contrast(m['ink'], under), 4.5, (theme, tone, m['ink'], under))
      self.assertEqual({k: v for k, v in seen.items() if k in TONES}, {k: bars[k] for k in TONES}, theme)
      self.assertEqual(len(set(seen.values())), 4, theme)
    self.clean(c)

  # --- 2. In the card --------------------------------------------------------------------------------------------

  def test_rows_line_up_and_still_open(self):
    far = self.source('Far', n=1)
    left, used = (lambda n, kind=kind, **more: dict({'meter': n, 'kind': kind}, **more) for kind in ('left', 'used'))
    rows = [
      {'text': 'Space', 'end': [left(.97, mark=.84)], 'open': {'message': far}},
      {'text': 'Memory', 'end': [left(.04)]},
      {'text': 'A name that is much too long for the room beside its bar', 'end': [left(1)]},
      {'text': 'Unknown', 'end': [{'meter': live(far, 'nothing')}]},
    ]
    pairs = [
      {'lead': 'Host', 'text': ['CPU', used(1), 'GPU', used(.93)]},                             # one row for each machine
      {'text': 'Both', 'end': [{'meter': .4}, {'meter': .6}]},
      {'lead': 'Host', 'text': ['CPU', used(.42)], 'end': ['GPU', used(1)]},
    ]
    mid = self.line({'text': [TIME]}, rows=rows)
    c = self.quiet_page()
    c.wait_for(f"!!document.querySelector('[data-at-line=\"{mid}\"]')", timeout=8)
    self.tap_line(c, mid)
    c.wait_for('!!document.getElementById("atrium-line-card")', timeout=5)
    for theme, more, wide in (('light', [], 332), ('dark', pairs, 400)):                       # two meters in a row take a wider card
      self.theme(c, theme)
      self.turn_on(mid, {'v': 1, 'frames': [{'text': [TIME]}], 'rows': rows + more})
      c.wait_for(f"document.querySelectorAll('#atrium-line-card .atrium-line-row').length === {len(rows + more)}", timeout=8)
      card = c.eval(f"{LOOK}(document.getElementById('atrium-line-card'))")['box']
      self.near([card[2]], [wide], .1)
      self.assertLessEqual(card[0] + card[2], 1440 - 8)
      seen = c.eval(f"[...document.querySelectorAll('#atrium-line-card .atrium-line-row')].map({LOOK})")
      one, edge = [r['meters'][0] for r in seen[:4]], card[0] + card[2] - 1 - 12 - 8
      self.assertEqual([m['num'] for m in one], ['97%', '4%', '100%', '–'])
      for m in one:                                                                            # the same bar and the same right edge in every row
        self.near([m['bar'][0], m['bar'][2], m['bar'][3], m['numAt'][0] + m['numAt'][2]], [one[0]['bar'][0], 72, 7, edge], .1)
      self.near(one[0]['mark'], [one[0]['bar'][0] + .84 * 72 - 1, one[0]['bar'][1] - 2, 2, 11], .1)
      self.assertEqual((one[3]['tone'], one[3]['fill'], one[3]['say']), ('none', 0, 'not known'))
      self.assertEqual([r['over'] for r in seen], [['is-text'] if i == 2 else [] for i in range(len(seen))])          # only the long name is cut
      if more:
        self.assertEqual([[(round(m['bar'][2]), m['num']) for m in r['meters']] for r in seen[4:]],
                         [[(48, '100%'), (48, '93%')], [(48, '40%'), (48, '60%')], [(48, '42%'), (48, '100%')]])
        self.near([seen[5]['meters'][1]['numAt'][0] + seen[5]['meters'][1]['numAt'][2]], [edge], .1)
    self.assertEqual(c.eval(t461.CARD)['rows'][3:], ['DIV||Unknown|–', 'DIV|Host|CPU100%GPU93%', 'DIV||Both|40%60%', 'DIV|Host|CPU42%|GPU100%'])
    at = c.eval("(() => { const r = document.querySelector('#atrium-line-card .atrium-meter-bar').getBoundingClientRect(); return [r.left + 30, r.top + 3]; })()")
    for kind in ('mouseMoved', 'mousePressed', 'mouseReleased'):                               # a press on the bar itself
      self.mouse(c, kind, at)
    c.wait_for('!document.getElementById("atrium-line-card")', timeout=5)
    c.wait_for(f"!!document.querySelector({J(self.card(far))})", timeout=8)
    self.clean(c)

  # --- 3. Live numbers -------------------------------------------------------------------------------------------

  def test_a_closed_widget_keeps_its_meter_live(self):
    source = self.source(left=240, total=300, pace=.5)
    space = {'meter': live(source, 'left'), 'of': live(source, 'total'), 'kind': 'left', 'mark': live(source, 'pace')}
    mid = self.line({'lead': ['Disk', space, DAY], 'text': [TIME]}, rows=[{'text': 'Space', 'end': [space]}, {'text': 'Bar', 'end': [dict(space, percent=False)]}])
    hidden = self.owner.call('POST', '/api/v1/projects', {'name': 'Hidden', 'member_ids': [self.home.ids['gem']]})['project']['conversation_id']
    secret = self.source('Secret', hidden, n=.77)
    spy, own = (self.line({'text': [title, {'meter': live(secret, 'n')}]}, title=title, by=by) for title, by in (('Spy', self.dario), ('Own', self.owner)))
    c = self.quiet_page()
    m, = self.meters(c, mid, ['80% left, 50% of the time to go'])
    self.assertEqual((m['tone'], m['num']), ('ok', '80%'))
    self.tap_line(c, mid)
    c.wait_for('!!document.getElementById("atrium-line-card")', timeout=5)
    # All lines are laid out anew when one of them needs more room or a count on a tab takes some. Here only numbers may change.
    self.meters(c, own, ['77% done'])
    c.eval("(() => { const t = document.querySelector('.topbar .tabs'); t.style.cssText = `flex: none; width: ${t.offsetWidth}px`; return true; })()")
    time.sleep(.5)                                                                             # the line has seen the new width
    c.eval(f"""(() => {{ const at = ['[data-at-line="{mid}"] .atrium-meter', '#atrium-line-card .atrium-meter'], now = () => at.map((s) => document.querySelector(s));
      let was = now(); window.__same = () => {{ const n = now(), same = n.map((x, i) => x === was[i]); was = n; return same; }}; return true; }})()""")
    steps = (
      ({'left': 126, 'total': 300, 'pace': .5}, '42% left, 50% of the time to go', 'warn', '42%', True),
      ({'left': 195, 'total': 300, 'pace': .51}, '65% left, 51% of the time to go', 'ok', '65%', True),
      ({'left': 18, 'total': 300, 'pace': .5}, '6% left, 50% of the time to go', 'bad', '6%', False),
      ({'left': 281.4, 'total': 300}, '94% left', 'ok', '94%', False),                          # no pace any more: no mark
      ({'left': '281.4', 'total': 300}, 'not known', 'none', '–', False),                       # words are not a number
      ({'left': 0, 'total': 300, 'pace': 0}, '0% left, 0% of the time to go', 'bad', '0%', False),
      ({'left': 0, 'total': 0}, 'not known', 'none', '–', False),                               # and never 0% by mistake
    )
    for rev, (public, say, tone, num, stays) in enumerate(steps, 1):
      self.publish(source, rev, **public)
      m, = self.meters(c, mid, [say])
      self.assertEqual((m['tone'], m['num'], m['mark'] is None, m['gap']), (tone, num, 'time' not in say, 'time' in say), say)
      self.assertEqual(c.eval("(() => { const m = document.querySelector('#atrium-line-card .atrium-meter'); return [m.getAttribute('aria-label'), m.dataset.tone, m.textContent]; })()"), [say, tone, num])
      # Without its number a meter still says when there is none, or it would look like 0%.
      self.assertEqual(c.eval("document.querySelectorAll('#atrium-line-card .atrium-meter')[1].textContent"), '–' if tone == 'none' else '', say)
      # The same bar glides to its new length. Only a number that takes more or less room has the line measured again.
      self.assertEqual(c.eval('__same()'), [stays, True], say)
      self.assertRegex(c.eval(f"document.querySelector('[data-at-line=\"{mid}\"]').getAttribute('aria-label')"),
                       rf'^Host: Disk {re.escape(say)}, \w+ \d+ \w+, \d\d:\d\d$')
      if num in ('0%', '–'):
        self.assertEqual(m['fill'], 0)
    # The author of the first line is not in that chat, so it keeps the number from the Owner too, who is.
    self.assertEqual([m['num'] for m in self.look(c, own)['meters']], ['77%'])
    self.assertEqual([(m['tone'], m['num']) for m in self.meters(c, spy, ['not known'])], [('none', '–')])
    self.publish(source, len(steps) + 1, left=240, total=300)
    self.meters(c, mid, ['80% left'])
    self.cancel(source)
    self.assertEqual([m['num'] for m in self.meters(c, mid, ['not known'])], ['–'])
    self.assertEqual(c.eval("document.querySelectorAll('.lw-card iframe').length"), 0)
    self.clean(c)

  def test_the_mark_moves_with_the_time(self):
    now, hour = t461.ms(), 3600000
    mid = self.line({'text': ['Month', {'meter': .5, 'kind': 'used', 'mark': {'from': now - 10 * hour, 'to': now + 10 * hour}}]})
    c = self.quiet_page()
    later = lambda h: c.eval(f"(() => {{ window.__real = window.__real || Date.now; Date.now = () => __real() + {h * hour}; document.dispatchEvent(new Event('visibilitychange')); return true; }})()")
    for h, say, at in ((0, '50% used, 50% of the time to go', .5), (4, '50% used, 30% of the time to go', .7), (11, '50% used', None)):
      later(h)
      m, = self.meters(c, mid, [say])
      self.assertEqual(m['mark'] is None, at is None)
      if at:
        self.near([(m['mark'][0] + 1 - m['bar'][0]) / m['bar'][2]], [at], .01)
    self.clean(c)

  # --- 4. From a widget ------------------------------------------------------------------------------------------

  def test_what_a_widget_may_send(self):
    space = {'meter': .8, 'kind': 'left'}
    mid = self.widget(t461.HTML % ('Talker', 'null'), 'Talker', by=self.owner)
    self.turn_on(mid)
    c = self.page()
    self.show(c, mid)
    self.assertEqual(self.frame(c, 'Talker', '[LyraWidget.features.island, LyraWidget.features.islandMeter]'), [True, True])
    self.assertEqual(self.island(c, 'Talker', f"set({J({'v': 1, 'frames': [{'text': ['Disk', space]}]})})"), {'on': True})
    self.meters(c, mid, ['80% left'])
    item = self.saved(mid, 'Disk?')
    self.assertEqual(item['doc'], {'v': 1, 'frames': [{'text': ['Disk', space]}]})
    for bad in ([space] * 3, [{'meter': 80}], [dict(space, tone='ok')]):
      self.assertEqual(self.island(c, 'Talker', f"set({J({'v': 1, 'frames': [{'text': bad}]})})"), 'bad_line')
    self.assertEqual([m['say'] for m in self.look(c, mid)['meters']], ['80% left'])
    self.clean(c)
    self.guests()
    g = self.guest_page('alice')
    self.show(g, mid)
    self.assertEqual(self.frame(g, 'Talker', '[LyraWidget.features.island, LyraWidget.features.islandMeter]'), [False, False])
    self.assertIsNone(self.seen(g))
    self.clean(g)


if __name__ == '__main__':
  unittest.main()
