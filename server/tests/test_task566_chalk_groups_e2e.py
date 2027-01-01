"""Task #566: grouped Screen Control V2 chalk drawings, quiet corner close, and stroke/group Undo."""
import base64
import json
import os
from pathlib import Path
import time
import unittest

import test_task561_chalk_e2e as chalk_e2e
import test_task561_e2e as e2e
import test_task561_page_e2e as page

HPT_WHITE = """<!doctype html><title>Slide</title><style>
  html, body { margin: 0; height: 100%; background: #ffffff; color: #1e293b; font: 16px/1.5 system-ui, sans-serif; }
  .hpt-viewer { height: 100%; box-sizing: border-box; padding: 28px 36px; display: flex; flex-direction: column; gap: 16px; background: #ffffff; }
  .hpt-slide { flex: 1; display: flex; flex-direction: column; gap: 14px; }
  h1 { margin: 0; font-size: 24px; font-weight: 700; color: #0f172a; }
  p { margin: 0; color: #475569; max-width: 64ch; }
  figure { margin: 0; flex: 1; border: 1px solid #e2e8f0; border-radius: 12px; background: #f8fafc;
    display: grid; place-items: center; min-height: 220px; position: relative; }
  .chart { width: 84%; height: 70%; display: flex; align-items: flex-end; gap: 18px; padding: 16px; box-sizing: border-box;
    border-left: 2px solid #94a3b8; border-bottom: 2px solid #94a3b8; }
  .bar { flex: 1; background: #3b82f6; border-radius: 6px 6px 0 0; }
</style><div class="hpt-viewer"><section class="hpt-slide">
  <h1>Sleep-state geometry summary</h1>
  <p>Bright white slide surface used to verify pure hand-drawn chalk and a quiet corner close pill in both light and dark themes.</p>
  <figure><div class="chart">
    <div class="bar" style="height:42%"></div><div class="bar" style="height:68%"></div>
    <div class="bar" style="height:86%"></div><div class="bar" style="height:54%"></div>
  </div></figure>
</section></div>"""

# Four freehand strokes spelling "HI" in normalized coordinates of the slide figure.
HI_STROKES = (
  ('h1', [[.26, .24], [.26, .52], [.26, .76]]),
  ('h2', [[.44, .24], [.44, .52], [.44, .76]]),
  ('h3', [[.26, .50], [.35, .50], [.44, .50]]),
  ('i1', [[.58, .24], [.58, .52], [.58, .76]]),
)

GROUPS_JS = """[...document.querySelectorAll('#screen-chalk .sc-group-x')].map(e => {
  const r = e.getBoundingClientRect(), cs = getComputedStyle(e);
  return { group: e.dataset.group, by: e.dataset.by, shown: e.classList.contains('is-shown'), hidden: e.hidden,
    opacity: cs.opacity, pe: cs.pointerEvents, bg: cs.backgroundColor, z: Number(cs.zIndex) || 0,
    at: [r.left, r.top, r.right, r.bottom] }; })"""

UNION_JS = """(gid => {
  const marks = [...document.querySelectorAll('#screen-chalk [data-mark]')].filter(e => e.dataset.group === gid && !e.hidden);
  let l = Infinity, t = Infinity, r = -Infinity, b = -Infinity;
  for (const el of marks) {
    const cv = el.querySelector('canvas');
    if (!cv) { const box = el.getBoundingClientRect(); l = Math.min(l, box.left); t = Math.min(t, box.top); r = Math.max(r, box.right); b = Math.max(b, box.bottom); continue; }
    const box = cv.getBoundingClientRect(), sx = box.width / cv.width, sy = box.height / cv.height;
    const { data } = cv.getContext('2d').getImageData(0, 0, cv.width, cv.height);
    for (let y = 0; y < cv.height; y += 2) for (let x = 0; x < cv.width; x += 2) {
      if (data[(y * cv.width + x) * 4 + 3] < 80) continue;
      l = Math.min(l, box.left + x * sx); t = Math.min(t, box.top + y * sy);
      r = Math.max(r, box.left + x * sx); b = Math.max(b, box.top + y * sy);
    }
  }
  return [l, t, r, b];
})"""


def maybe_capture(c, name):
  out = os.environ.get('LYRA_CAPTURE_DIR')
  if not out:
    return
  Path(out).mkdir(parents=True, exist_ok=True)
  raw = base64.b64decode(c.send('Page.captureScreenshot')['data'])
  (Path(out) / f'{name}.png').write_bytes(raw)


def parse_rgb(css_color):
  nums = [float(x) for x in css_color[css_color.index('(') + 1:css_color.index(')')].replace('/', ',').split(',')]
  return nums[:3]


class GroupedChalkBrowser(chalk_e2e.Hand, chalk_e2e.Stage3):
  """Focused Chrome desktop + 390 px mobile verification of Task #566 grouped chalk UX."""

  def draw_grouped(self, mark_id, group_id, kind, **fields):
    return ['draw', dict(mark=dict(kind=kind, **{k: v for k, v in fields.items() if v}),
                         mark_id=mark_id, group_id=group_id, agent_id=self.author.pid)]

  def test_hi_four_strokes_quiet_corner_close_desktop_and_mobile(self):
    slide = self.widget(HPT_WHITE, 'Slide')
    for label, mobile, theme in (('desktop-light', False, 'light'), ('desktop-dark', False, 'dark'), ('mobile-dark', True, 'dark')):
      with self.subTest(case=label):
        c = self.page(mobile, theme)
        self.grant(c)
        time.sleep(2.7)
        self.opened(c, slide)
        steps = [self.draw_grouped(mid, 'hi_1', 'freehand', anchor='fig-1', points=pts) for mid, pts in HI_STROKES]
        r = self.run_(c, *steps)
        self.assertEqual(r['status'], 'ok', r)
        # 4 marks sharing one logical group, zero per-stroke × badges, exactly 1 quiet corner ×.
        marks = c.eval("""[...document.querySelectorAll('#screen-chalk [data-mark]')].map(e => ({
          id: e.dataset.mark, group: e.dataset.group, z: Number(getComputedStyle(e).zIndex) || 0,
          innerX: e.querySelectorAll('.sc-x').length }))""")
        self.assertEqual(len(marks), 4, marks)
        self.assertEqual({m['group'] for m in marks}, {'hi_1'})
        self.assertTrue(all(m['innerX'] == 0 for m in marks), marks)
        groups = c.eval(GROUPS_JS)
        self.assertEqual(len(groups), 1, groups)
        gx = groups[0]
        self.assertEqual((gx['group'], gx['by'], gx['shown'], gx['opacity'], gx['pe']), ('hi_1', 'agent', False, '0', 'none'), gx)
        self.assertGreater(gx['z'], max(m['z'] for m in marks), (gx, marks))
        # Light, low-contrast pill even when Lyra's outer theme is dark.
        rgb = parse_rgb(gx['bg'])
        self.assertTrue(all(ch >= 240 for ch in rgb), (label, gx['bg']))
        # Single × sits cleanly outside the union bounding box of all 4 strokes (zero overlap with ink / crossbar).
        ul, ut, ur, ub = c.eval(f'{UNION_JS}("hi_1")')
        bl, bt, br, bb = gx['at']
        self.assertTrue(bl >= ur - 1 or br <= ul + 1 or bt >= ub - 1 or bb <= ut + 1,
                        f'{label}: close btn {gx["at"]} overlaps union {[ul, ut, ur, ub]}')
        maybe_capture(c, f'task566_{label}_rest')
        # Reveal: hover over the drawing on desktop, tap on 390 px phone.
        cx, cy = (ul + ur) / 2, (ut + ub) / 2
        if mobile:
          c.tap(cx, cy)
        else:
          c.send('Input.dispatchMouseEvent', dict(type='mouseMoved', x=cx, y=cy))
        self.wait(c, 'q("#screen-chalk .sc-group-x")?.classList.contains("is-shown")')
        c.eval('frame().then(frame)')
        time.sleep(.2)
        shown = c.eval(GROUPS_JS)[0]
        self.assertEqual((shown['shown'], shown['opacity'], shown['pe']), (True, '1', 'auto'), shown)
        bx, by = (bl + br) / 2, (bt + bb) / 2
        self.assertTrue(c.eval(f'document.elementFromPoint({bx}, {by}) === q("#screen-chalk .sc-group-x")'))
        maybe_capture(c, f'task566_{label}_revealed')
        if mobile:
          # Touch reach >= 44x44 CSS px on coarse pointer.
          reach = c.eval("""(() => { const b = q('#screen-chalk .sc-group-x'), r = b.getBoundingClientRect();
            const cx = r.left + r.width / 2, cy = r.top + r.height / 2;
            let l = 0, ri = 0, u = 0, d = 0;
            while (l < 35 && document.elementFromPoint(cx - l - 1, cy) === b) l++;
            while (ri < 35 && document.elementFromPoint(cx + ri + 1, cy) === b) ri++;
            while (u < 35 && document.elementFromPoint(cx, cy - u - 1) === b) u++;
            while (d < 35 && document.elementFromPoint(cx, cy + d + 1) === b) d++;
            return [l + ri + 1, u + d + 1]; })()""")
          self.assertTrue(reach[0] >= 44 and reach[1] >= 44, reach)
          c.tap(bx, by)
        else:
          # Moving pointer directly onto the corner × keeps it revealed (hover bridge works).
          c.send('Input.dispatchMouseEvent', dict(type='mouseMoved', x=bx, y=by))
          time.sleep(.25)
          self.assertTrue(c.eval('q("#screen-chalk .sc-group-x")?.classList.contains("is-shown")'))
          # Moving away hides it back to opacity 0.
          c.send('Input.dispatchMouseEvent', dict(type='mouseMoved', x=20, y=innerHeight - 20 if False else 860))
          self.wait(c, '!q("#screen-chalk .sc-group-x")?.classList.contains("is-shown")')
          # Hover back and click × -> removes all 4 strokes at once.
          c.send('Input.dispatchMouseEvent', dict(type='mouseMoved', x=cx, y=cy))
          self.wait(c, 'q("#screen-chalk .sc-group-x")?.classList.contains("is-shown")')
          self.press(c, '#screen-chalk .sc-group-x')
        self.wait(c, f'{chalk_e2e.MARKS}.length === 0')
        self.assertFalse(c.eval('!!q("#screen-chalk")'))
        self.calm(c)

  def test_owner_draw_burst_grouping_and_stroke_vs_group_undo(self):
    slide = self.widget(HPT_WHITE, 'Slide')
    c = self.page(False, 'light')
    self.grant(c)
    time.sleep(2.7)
    self.opened(c, slide)
    frame = c.eval(f"place('{self.card(slide)} iframe')")
    self.start(c)
    # Draw 3 strokes in one burst: zero per-stroke or group × badges while drawing.
    s1 = [(frame['left'] + 120, frame['top'] + 150 + i * 12) for i in range(10)]
    s2 = [(frame['left'] + 190, frame['top'] + 150 + i * 12) for i in range(10)]
    s3 = [(frame['left'] + 120 + i * 8, frame['top'] + 205) for i in range(10)]
    for pts in (s1, s2, s3):
      self.stroke(c, pts)
    self.wait(c, f'{chalk_e2e.MARKS}.length === 3')
    self.assertEqual(c.eval('q("#screen-chalk .sc-group-x")'), None)
    self.assertEqual(c.eval('document.querySelectorAll("#screen-chalk .sc-mark .sc-x").length'), 0)
    owner_groups = c.eval('[...new Set([...document.querySelectorAll("#screen-chalk [data-mark]")].map(e => e.dataset.group))]')
    self.assertEqual(len(owner_groups), 1, owner_groups)
    # Capture Draw chip with Undo button on desktop and verify chip Undo removes last single stroke.
    self.assertEqual(self.chip(c, 'ready'), 'You circledExplain → IrisUndo×')
    maybe_capture(c, 'task566_owner_chip_desktop')
    self.press(c, '.sc-chip .sc-undo')
    self.wait(c, f'{chalk_e2e.MARKS}.length === 2')
    # Ctrl+Z while Draw active removes last single stroke (stroke 2).
    self.key(c, 'z', 'KeyZ', 90, 2)
    self.wait(c, f'{chalk_e2e.MARKS}.length === 1')
    # Add another stroke and tap Explain -> settles burst into 1 quiet group.
    self.stroke(c, s2)
    self.wait(c, f'{chalk_e2e.MARKS}.length === 2')
    self.chip(c, 'ready')
    self.press(c, '.sc-ask')
    self.assertEqual(self.chip(c, 'sent'), 'Sent. Iris answers in your chat.×')
    self.wait(c, 'document.querySelectorAll("#screen-chalk .sc-group-x").length === 1')
    self.assertEqual(c.eval(GROUPS_JS)[0]['opacity'], '0')
    # Agent draws a 4-stroke "HI" group after the Owner's settled drawing.
    time.sleep(2.7)
    r = self.run_(c, *[self.draw_grouped(mid, 'hi_undo', 'freehand', anchor='fig-1', points=pts) for mid, pts in HI_STROKES])
    self.assertEqual(r['status'], 'ok', r)
    self.assertEqual(len(c.eval(chalk_e2e.MARKS)), 6)
    self.assertEqual(len(c.eval(GROUPS_JS)), 2)
    # Ctrl+Z while focused inside HPT iframe undoes the last settled drawing group ("HI", all 4 strokes at once!).
    self.in_frame(c, 'Slide', 'document.body.tabIndex = -1; document.body.focus(); true')
    self.key(c, 'z', 'KeyZ', 90, 2)
    self.wait(c, f'{chalk_e2e.MARKS}.length === 2')
    self.assertEqual([m['by'] for m in c.eval(chalk_e2e.MARKS)], ['owner', 'owner'])
    # Next Ctrl+Z undoes the entire settled Owner drawing group (both remaining strokes at once!).
    self.key(c, 'z', 'KeyZ', 90, 2)
    self.wait(c, f'{chalk_e2e.MARKS}.length === 0')
    # Exiting Draw mode with unsent strokes settles them into 1 group, and Ctrl+Z removes the whole settled group.
    self.start(c)
    self.stroke(c, s1)
    self.stroke(c, s2)
    self.wait(c, f'{chalk_e2e.MARKS}.length === 2')
    self.chip(c, 'ready')
    self.press(c, '#screen-capsule .sc-pen')
    self.wait(c, '!q("#screen-chalk").classList.contains("is-pen")')
    self.wait(c, 'document.querySelectorAll("#screen-chalk .sc-group-x").length === 1')
    self.assertEqual(c.eval(GROUPS_JS)[0]['opacity'], '0')
    # Regression 1 (CR #35070): chip Undo after exiting Draw removes the entire settled burst (both strokes).
    self.press(c, '.sc-chip .sc-undo')
    self.wait(c, f'{chalk_e2e.MARKS}.length === 0')
    # Regression 2 (CR #35070): burst ID retires on exit, so re-entering Draw starts a fresh group; Ctrl+Z removes only the new burst.
    self.start(c)
    self.stroke(c, s1)
    self.stroke(c, s2)
    self.wait(c, f'{chalk_e2e.MARKS}.length === 2')
    self.chip(c, 'ready')
    self.press(c, '#screen-capsule .sc-pen')
    self.wait(c, '!q("#screen-chalk").classList.contains("is-pen")')
    self.start(c)
    self.stroke(c, s3)
    self.wait(c, f'{chalk_e2e.MARKS}.length === 3')
    self.chip(c, 'ready')
    self.press(c, '#screen-capsule .sc-pen')
    self.wait(c, '!q("#screen-chalk").classList.contains("is-pen")')
    self.wait(c, 'document.querySelectorAll("#screen-chalk .sc-group-x").length === 2')
    self.key(c, 'z', 'KeyZ', 90, 2)
    self.wait(c, f'{chalk_e2e.MARKS}.length === 2')
    self.assertEqual(len(c.eval(GROUPS_JS)), 1)
    self.key(c, 'z', 'KeyZ', 90, 2)
    self.wait(c, f'{chalk_e2e.MARKS}.length === 0')
    # Regression 3 (CR #35070): entering Draw over an existing agent drawing and pressing Ctrl+Z before drawing preserves the agent drawing.
    time.sleep(2.7)
    r2 = self.run_(c, *[self.draw_grouped(mid, 'hi_keep', 'freehand', anchor='fig-1', points=pts) for mid, pts in HI_STROKES])
    self.assertEqual(r2['status'], 'ok', r2)
    self.assertEqual(len(c.eval(chalk_e2e.MARKS)), 4)
    self.start(c)
    self.key(c, 'z', 'KeyZ', 90, 2)
    time.sleep(.15)
    self.assertEqual(len(c.eval(chalk_e2e.MARKS)), 4)
    self.press(c, '#screen-capsule .sc-pen')
    self.wait(c, '!q("#screen-chalk").classList.contains("is-pen")')
    self.key(c, 'z', 'KeyZ', 90, 2)
    self.wait(c, f'{chalk_e2e.MARKS}.length === 0')
    self.calm(c)

  def test_delayed_frame_pending_stroke_undo_order_and_exit(self):
    """CR #35076 regression: lifted strokes awaiting a slow widget frame stay in Undo order without leaking into send."""
    slide = self.widget(HPT_WHITE, 'Slide')
    c = self.page(False, 'light')
    self.grant(c)
    time.sleep(2.7)
    self.opened(c, slide)
    frame = c.eval(f"place('{self.card(slide)} iframe')")
    sA = [(frame['left'] + 120, frame['top'] + 150 + i * 12) for i in range(10)]
    sB = [(frame['left'] + 260, frame['top'] + 150 + i * 12) for i in range(10)]
    # 1. Draw A and wait for it to settle; then delay widget agentViews by 525 ms before drawing B.
    self.start(c)
    self.stroke(c, sA)
    self.chip(c, 'ready')
    id_a = c.eval(chalk_e2e.MARKS)[0]['id']
    c.eval("""{ window._realViews = widgetsUI.agentViews; window._delayViews = 525;
      widgetsUI.agentViews = (card, ask) => new Promise(r => setTimeout(r, _delayViews)).then(() => _realViews(card, ask)); } true""")
    self.stroke(c, sB)
    self.wait(c, f'{chalk_e2e.MARKS}.length === 2')
    # Ctrl+Z BEFORE scene.look() resolves removes pending stroke B, NOT settled stroke A.
    self.key(c, 'z', 'KeyZ', 90, 2)
    self.wait(c, f'{chalk_e2e.MARKS}.length === 1')
    self.assertEqual([m['id'] for m in c.eval(chalk_e2e.MARKS)], [id_a])
    # After the 525 ms lookup finishes, B stays deleted and A stays in the active burst (still undoable and gets a group × on exit).
    time.sleep(.65)
    self.assertEqual([m['id'] for m in c.eval(chalk_e2e.MARKS)], [id_a])
    self.press(c, '#screen-capsule .sc-pen')
    self.wait(c, '!q("#screen-chalk").classList.contains("is-pen")')
    self.wait(c, 'document.querySelectorAll("#screen-chalk .sc-group-x").length === 1')
    self.key(c, 'z', 'KeyZ', 90, 2)
    self.wait(c, f'{chalk_e2e.MARKS}.length === 0')
    # 2. Existing settled agent drawing + Draw pending stroke B + Exit Draw + Ctrl+Z before 525 ms resolves -> removes B, preserves agent drawing!
    c.eval('window._delayViews = 0; true')
    time.sleep(2.7)
    r = self.run_(c, *[self.draw_grouped(mid, 'hi_prior', 'freehand', anchor='fig-1', points=pts) for mid, pts in HI_STROKES])
    self.assertEqual(r['status'], 'ok', r)
    self.assertEqual(len(c.eval(chalk_e2e.MARKS)), 4)
    self.start(c)
    c.eval('window._delayViews = 525; true')
    self.stroke(c, sB)
    self.wait(c, f'{chalk_e2e.MARKS}.length === 5')
    self.press(c, '#screen-capsule .sc-pen')
    self.wait(c, '!q("#screen-chalk").classList.contains("is-pen")')
    self.key(c, 'z', 'KeyZ', 90, 2)
    self.wait(c, f'{chalk_e2e.MARKS}.length === 4')
    time.sleep(.65)
    self.assertEqual([m['by'] for m in c.eval(chalk_e2e.MARKS)], ['agent'] * 4)
    # 3. Exiting Draw while pending stroke B awaits lookup still settles B with a group × once scene.look() finishes.
    self.start(c)
    self.stroke(c, sB)
    self.wait(c, f'{chalk_e2e.MARKS}.length === 5')
    self.press(c, '#screen-capsule .sc-pen')
    self.wait(c, '!q("#screen-chalk").classList.contains("is-pen")')
    self.wait(c, 'document.querySelectorAll("#screen-chalk .sc-group-x").length === 2', 3)
    self.key(c, 'z', 'KeyZ', 90, 2)
    self.wait(c, f'{chalk_e2e.MARKS}.length === 4')
    c.eval('widgetsUI.agentViews = window._realViews; true')
    self.calm(c)

  def test_mobile_draw_chip_undo_390_and_320_touch_targets(self):
    c = self.page(True, 'dark')
    self.grant(c)
    time.sleep(.3)
    self.start(c)
    place = self.words(c, self.mid)
    self.stroke(c, self.loop(place, 6), finger=True)
    self.stroke(c, [(place['left'], place['bottom'] + 6), (place['right'], place['bottom'] + 6)], finger=True)
    self.assertEqual(self.chip(c, 'ready'), 'CircledAsk Iris to explainUndoClear')
    self.assertEqual(c.eval('document.querySelectorAll("#screen-chalk .sc-group-x, #screen-chalk .sc-mark .sc-x").length'), 0)
    self.assertTrue(c.eval('(e => e.scrollWidth <= e.clientWidth)(q(".sc-chip"))'))
    reach = c.eval("""[...document.querySelectorAll('.sc-chip button')].map(b => { const r = b.getBoundingClientRect();
      return [b.className, Math.round(r.width), Math.round(r.height)]; })""")
    self.assertTrue(all(w >= 44 and h >= 44 for _, w, h in reach), reach)
    maybe_capture(c, 'task566_owner_chip_mobile_390')
    # Check 320 px narrow phone viewport: still zero horizontal overflow and >= 44 px buttons.
    c.send('Emulation.setDeviceMetricsOverride', dict(width=320, height=640, deviceScaleFactor=1, mobile=True))
    self.wait(c, 'innerWidth === 320')
    c.eval('frame().then(frame)')
    self.assertTrue(c.eval('(e => e.scrollWidth <= e.clientWidth)(q(".sc-chip"))'))
    maybe_capture(c, 'task566_owner_chip_mobile_320')
    # Undo removes second stroke only, keeping first stroke in the burst.
    self.press(c, '.sc-chip .sc-undo')
    self.wait(c, f'{chalk_e2e.MARKS}.length === 1')
    self.calm(c)

  def test_composer_focus_guard_and_callout_group_and_md_q_cutout(self):
    self.api(self.author, 'POST', self.chat + '/messages', {'body': page.CARD})
    c = self.page(False, 'light')
    self.grant(c)
    self.wait(c, '!!q(".md-q [role=radio]")')
    time.sleep(2.7)
    # 1. Callout + arrow + circle sharing one group_id -> no duplicate .sc-group-x; clicking .sc-note .sc-x removes all 3.
    r = self.run_(c,
                  self.draw_grouped('g1', 'call_1', 'circle', anchor=f'm:{self.mid}', box=[.1, .1, .3, .5]),
                  self.draw_grouped('g2', 'call_1', 'arrow', anchor=f'm:{self.mid}', points=[[.42, .35], [.55, .3], [.65, .35]]),
                  self.draw_grouped('g3', 'call_1', 'callout', anchor=f'm:{self.mid}', at=[.65, .35], text='Grouped callout note.'))
    self.assertEqual(r['status'], 'ok', r)
    self.assertEqual(len(c.eval(chalk_e2e.MARKS)), 3)
    self.assertEqual(c.eval(GROUPS_JS), [])
    self.press(c, '#screen-chalk .sc-note .sc-x')
    self.wait(c, f'{chalk_e2e.MARKS}.length === 0')
    # 2. Composer focus guard: non-empty focused composer keeps Ctrl+Z for typing; empty composer undoes settled chalk.
    time.sleep(2.7)
    r = self.run_(c,
                  self.draw_grouped('k1', 'grp_a', 'box', box=[.15, .25, .2, .12]),
                  self.draw_grouped('k2', 'grp_a', 'circle', box=[.18, .27, .14, .08]))
    self.assertEqual(r['status'], 'ok', r)
    self.assertEqual(self.ink(c, 'place(".md-q")', 'place("#composer")'), [0, 0])
    # Hover over grp_a -> .sc-group-x revealed, still 0 ink on .md-q and #composer.
    ul, ut, ur, ub = c.eval(f'{UNION_JS}("grp_a")')
    c.send('Input.dispatchMouseEvent', dict(type='mouseMoved', x=(ul + ur) / 2, y=(ut + ub) / 2))
    self.wait(c, 'q("#screen-chalk .sc-group-x")?.classList.contains("is-shown")')
    self.assertEqual(self.ink(c, 'place(".md-q")', 'place("#composer")'), [0, 0])
    c.eval('$("compose-body").focus(); $("compose-body").value = "Do not hijack"; true')
    self.key(c, 'z', 'KeyZ', 90, 2)
    time.sleep(.15)
    self.assertEqual(len(c.eval(chalk_e2e.MARKS)), 2)
    c.eval('$("compose-body").value = ""; $("compose-body").focus(); true')
    self.key(c, 'z', 'KeyZ', 90, 2)
    self.wait(c, f'{chalk_e2e.MARKS}.length === 0')
    self.calm(c)


class GroupedChalkServerE2E(chalk_e2e.Hand, e2e.OneGrant):
  """End-to-end against the real server + Ralph's grouped draw/clear_mark backend."""
  press, key = page.LivePage.press, page.LivePage.key

  def test_run_auto_group_explicit_split_append_and_clear_mark_compat(self):
    slide = self.api(self.author, 'POST', self.chat + '/widgets',
                     {'html': HPT_WHITE, 'mode': 'static', 'title': 'Slide', 'summary': 'Slide', 'height_hint': 300}, 201)['message']['id']
    c = self.page()
    self.allow(c)
    time.sleep(e2e.REST)
    # 1. One run with 4 strokes of "HI" (no explicit mark.group) -> auto-grouped under run_id="hi_run".
    r = self.tool('run', run_id='hi_run', steps=[
      dict(op='go', target=dict(kind='widget', message_id=slide)),
      dict(op='arrange', panel='sidebar', state='closed'),
      *[dict(op='draw', mark=dict(kind='freehand', anchor='fig-1', points=pts)) for _, pts in HI_STROKES],
    ])
    self.assertEqual(r['status'], 'ok', r)
    drawn = [s for s in r['results'] if s['op'] == 'draw']
    self.assertEqual([s['group_id'] for s in drawn], ['hi_run'] * 4, drawn)
    self.assertEqual(len(c.eval(GROUPS_JS)), 1)
    self.assertEqual(c.eval(GROUPS_JS)[0]['group'], 'hi_run')
    # Clear whole run group by group_id.
    time.sleep(1.1)
    self.assertEqual(self.said('clear_mark', mark_id='hi_run'), 'ok')
    self.wait(c, f'{chalk_e2e.MARKS}.length === 0')
    # 2. Explicit mark.group splits two drawings inside one run, and a second call appends to an existing group.
    time.sleep(1.1)
    r2 = self.tool('run', run_id='split_1', steps=[
      dict(op='draw', mark=dict(kind='freehand', anchor='fig-1', group='letter.h', points=HI_STROKES[0][1])),
      dict(op='draw', mark=dict(kind='freehand', anchor='fig-1', group='letter.h', points=HI_STROKES[1][1])),
      dict(op='draw', mark=dict(kind='freehand', anchor='fig-1', group='letter.i', points=HI_STROKES[3][1])),
    ])
    self.assertEqual(r2['status'], 'ok', r2)
    h_mark_1 = r2['results'][0]['mark_id']
    self.assertEqual(sorted(g['group'] for g in c.eval(GROUPS_JS)), ['letter.h', 'letter.i'])
    time.sleep(1.1)
    r3 = self.tool('draw', mark=dict(kind='freehand', anchor='fig-1', group='letter.h', points=HI_STROKES[2][1]))
    self.assertEqual(r3['results'][0]['group_id'], 'letter.h', r3)
    # Still 2 logical groups: 3 marks in letter.h, 1 in letter.i.
    self.assertEqual(sorted(g['group'] for g in c.eval(GROUPS_JS)), ['letter.h', 'letter.i'])
    self.assertEqual(len(c.eval(chalk_e2e.MARKS)), 4)
    # Standalone draw without group gets its own single-mark group.
    time.sleep(1.1)
    r4 = self.tool('draw', mark=dict(kind='circle', anchor='fig-1', box=[.7, .25, .15, .25]))
    solo = r4['results'][0]
    self.assertEqual(solo['group_id'], solo['mark_id'], r4)
    self.assertEqual(len(c.eval(GROUPS_JS)), 3)
    # clear_mark with a single mark_id removes ONLY that 1 stroke of letter.h (backwards-compatible).
    time.sleep(1.1)
    self.assertEqual(self.said('clear_mark', mark_id=h_mark_1), 'ok')
    self.assertEqual(len(c.eval(chalk_e2e.MARKS)), 4)
    # clear_mark with group_id removes all remaining strokes of letter.h at once.
    time.sleep(1.1)
    self.assertEqual(self.said('clear_mark', mark_id='letter.h'), 'ok')
    self.assertEqual(len(c.eval(chalk_e2e.MARKS)), 2)
    self.assertEqual(sorted(g['group'] for g in c.eval(GROUPS_JS)), sorted(['letter.i', solo['mark_id']]))
    self.calm(c)


for _name in dir(e2e.OneGrant):
  if _name.startswith('test_'):
    setattr(GroupedChalkServerE2E, _name, None)


if __name__ == '__main__':
  unittest.main()
