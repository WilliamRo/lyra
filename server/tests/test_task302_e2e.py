"""Headless Chromium E2E tests for Task #302 (Viewport Zoom/Pan v2):
- Top-layer <dialog> drawers/modals and .work-pop scaled in lockstep with #main via viewport-space affine transform.
- Auto-pan on off-screen dialog open and focusin (16 px margin).
- #zoom-hud reparented into open non-excluded modal <dialog> above backdrops with clickable Reset button.
- Scaled LyraDrawerResize drag math & popover .select-menu coordination inside zoomed dialogs.
- Space + primary pointer drag ROI pan state machine, editable/checkbox/control guards, click suppression, 4s hint.
- Strict exclusions (#imgpop-dialog, #th-gantt / .tg-root / #task-history-dialog.is-gantt) and <960px/mobile dormancy.
"""

import json
import os
from pathlib import Path
import sys
import time
import unittest

TESTS_DIR = Path(__file__).resolve().parent
SERVER_PKG_DIR = TESTS_DIR.parent
JS = TESTS_DIR / 'js'
for _p in (str(SERVER_PKG_DIR), str(TESTS_DIR), str(JS)):
  if _p not in sys.path:
    sys.path.insert(0, _p)

from cdp import CHROME_REQUIRED, Chrome, find_chrome  # noqa: E402
import qa_shots  # noqa: E402
from qa_board import Http, QAProxy, SeededBoard  # noqa: E402
import test_board_e2e as tbe  # noqa: E402

SHOTS = os.environ.get('LYRA_QA_SHOTS')
ZOOM_MOD = 4 if sys.platform == 'darwin' else 1


def _theme(chrome, theme):
  chrome.send('Emulation.setEmulatedMedia', {'features': [
    {'name': 'prefers-color-scheme', 'value': theme},
    {'name': 'prefers-reduced-motion', 'value': 'reduce'},
  ]})
  chrome.wait_for(f"effectiveTheme() === '{theme}'", timeout=5)


def _shot(chrome, name):
  if SHOTS:
    os.makedirs(SHOTS, exist_ok=True)
    time.sleep(0.25)
    chrome.screenshot(os.path.join(SHOTS, name + '.png'))


def _key_ev(chrome, kind, key, code, vk, modifiers=0, text=''):
  k = {'type': kind, 'key': key, 'code': code, 'windowsVirtualKeyCode': vk, 'nativeVirtualKeyCode': vk, 'modifiers': modifiers}
  if text and kind in ('keyDown', 'char'):
    k['text'] = text
    k['unmodifiedText'] = text
  chrome.send('Input.dispatchKeyEvent', k)


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task302E2ETests(unittest.TestCase):
  board_click = tbe.WiredBoardTests.board_click
  board_point = staticmethod(tbe.WiredBoardTests.board_point)
  board_key = staticmethod(tbe.WiredBoardTests.board_key)

  @classmethod
  def setUpClass(cls):
    if not find_chrome():
      raise RuntimeError(CHROME_REQUIRED)

  def setUp(self):
    self.board = SeededBoard()
    self.addCleanup(self.board.close)
    self.board.seed()
    self.proxy = QAProxy(self.board)
    self.addCleanup(self.proxy.close)

  def _page(self, width, height, theme='light'):
    c = Chrome().open_page(width, height, mobile=width < 960)
    self.addCleanup(c.close)
    qa_shots._start(c, self.proxy.base)
    _theme(c, theme)
    c.wait_for("document.querySelector('.topbar .brand')?.dataset.live === 'on'", timeout=10)
    return c

  def _seed_progress_bot(self, wide=False):
    bot = self.board.join('t302-pop', 'ZoomPopBot', 'build-box', 'anthropic')
    bot.call('POST', '/api/v1/checkin', {
      'instance_id': 'qa-t302-pop', 'modes': ['queue', 'jump', 'steer'],
      'capabilities': {'steer': True}, 'status': {'busy': False},
    })
    if wide:
      multiline_cmd = 'export ZOOM_V2=1\n' + '\n'.join(
        f'echo wide_command_segment_{i:02d}_' + 'x' * 96 for i in range(6)
      )
    else:
      multiline_cmd = 'export ZOOM_V2=1\n' + '\n'.join(f'echo trace_line_{i:02d}_verified_output_ok' for i in range(6))
    inline_cmd = multiline_cmd.replace('\n', ' ')[:140] + '\u2026'
    mid = self.board.owner.call('POST', '/api/v1/messages', {'to': bot.pid, 'body': 'Run zoom trace'})['message']['id']
    claim = bot.call('POST', '/api/v1/deliveries/claim?wait=0')
    bot.call('POST', f"/api/v1/deliveries/{claim['lease_id']}/delivered")
    bot.call('POST', '/api/v1/checkin', {
      'instance_id': 'qa-t302-pop', 'modes': ['queue', 'jump', 'steer'],
      'capabilities': {'steer': True}, 'active_message_id': mid,
      'status': {'busy': True, 'activity': {'state': 'busy', 'turn_started_at': time.time() - 2}},
    })
    bot.call('PUT', f'/api/v1/messages/{mid}/progress', {
      'phase': 'working',
      'summary': 'Executing zoom verification',
      'bullets': [
        {'tag': 'git', 'state': 'done', 'text': 'git status --short', 'summary': 'Check clean status'},
        {'tag': 'bash', 'state': 'active', 'text': inline_cmd, 'summary': 'Run trace command', 'full_text': multiline_cmd},
      ],
    })
    return bot, mid, multiline_cmd

  def _wheel_zoom(self, c, x, y, dy=-140, count=2, mod=1):
    for _ in range(count):
      c.send('Input.dispatchMouseEvent', {
        'type': 'mouseWheel', 'x': x, 'y': y, 'deltaX': 0, 'deltaY': dy, 'modifiers': mod,
      })

  def test_dialogs_auto_pan_hud_popover_and_scaled_resize_select(self):
    bot, mid, _multiline = self._seed_progress_bot()
    c = self._page(1440, 900, 'light')
    c.eval("localStorage.removeItem('lyra_drawer_width_px'); document.documentElement.style.removeProperty('--drawer-width');")

    # 1. Modal dialog zoom (#help-dialog): wheel zooms dialog in top layer & settles cleanly; #zoom-hud is clickable above backdrop.
    c.eval("$('help-dialog').showModal(); true")
    c.wait_for("$('help-dialog').open", timeout=4)
    before = c.eval("""(() => {
      const h = $('help-dialog');
      const r = h.getBoundingClientRect();
      return { ol: h.offsetLeft, ot: h.offsetTop, w: r.width, h: r.height, x: r.left + r.width / 2, y: r.top + r.height / 2 };
    })()""")
    self._wheel_zoom(c, before['x'], before['y'], dy=-140, count=2, mod=ZOOM_MOD)
    c.wait_for("viewportScale() > 1.5 && $('help-dialog').style.transform.startsWith('translate(') && $('main').style.transform.startsWith('translate(')", timeout=6)
    snap = c.eval("""(() => {
      const h = $('help-dialog');
      const hud = $('zoom-hud');
      const rst = $('zoom-hud-reset');
      const hr = h.getBoundingClientRect();
      const ur = hud.getBoundingClientRect();
      const rr = rst.getBoundingClientRect();
      const hit = document.elementFromPoint(rr.left + rr.width / 2, rr.top + rr.height / 2);
      return {
        scale: viewportScale(),
        wRatio: hr.width / h.offsetWidth,
        hudParentId: hud.parentElement?.id,
        hudPopoverOpen: hud.matches(':popover-open'),
        hudRect: { top: ur.top, right: ur.right, w: ur.width },
        resetH: Math.round(rr.height),
        topHitId: hit?.id,
        backdropTransform: getComputedStyle(h, '::backdrop').transform,
      };
    })()""")
    self.assertGreater(snap['scale'], 1.5)
    self.assertAlmostEqual(snap['wRatio'], snap['scale'], delta=0.02)
    self.assertEqual(snap['hudParentId'], 'help-dialog')
    self.assertTrue(snap['hudPopoverOpen'])
    self.assertTrue(50 <= snap['hudRect']['top'] <= 80 and snap['hudRect']['right'] <= 1440, snap)
    self.assertLessEqual(snap['resetH'], 30)
    self.assertEqual(snap['topHitId'], 'zoom-hud-reset')
    self.assertEqual(snap['backdropTransform'], 'none')
    _shot(c, '03-modal-zoom-1440-light')
    _theme(c, 'dark')
    _shot(c, '04-modal-zoom-1440-dark')
    _theme(c, 'light')

    # Click #zoom-hud-reset right inside open modal backdrop -> resets to 100%, returns HUD to #app home, keeps modal open & Esc-closable.
    self.board_click(c, '#zoom-hud-reset')
    c.wait_for("viewportScale() === 1 && $('zoom-hud').hidden && !$('help-dialog').style.transform", timeout=4)
    self.assertEqual(c.eval("$('zoom-hud').parentElement === $('app')"), True)
    self.assertTrue(c.eval("$('help-dialog').open"))
    self.board_key(c, 'Escape', 27)
    c.wait_for("!$('help-dialog').open", timeout=4)

    # 2. Auto-pan on right-edge drawer open: zoom top-left (tx=0, ty=0), then open #work-drawer -> enters visible viewport immediately.
    self._wheel_zoom(c, 40, 40, dy=-180, count=2, mod=1)
    c.wait_for("viewportScale() > 1.7 && $('main').style.transform.startsWith('translate(')", timeout=6)
    c.eval(f"openWorkInspector({bot.pid})")
    c.wait_for("document.getElementById('work-drawer')?.open && document.getElementById('work-drawer').style.transform.startsWith('translate')", timeout=8)
    c.wait_for("document.getElementById('work-drawer').getBoundingClientRect().left < 1400", timeout=5)
    drawer_vis = c.eval("""(() => {
      const d = document.getElementById('work-drawer');
      const r = d.getBoundingClientRect();
      const visW = Math.max(0, Math.min(1440, r.right) - Math.max(0, r.left));
      return { left: r.left, right: r.right, width: r.width, offsetW: d.offsetWidth, visW, scale: viewportScale(), hudHost: $('zoom-hud').parentElement?.id };
    })()""")
    self.assertGreaterEqual(drawer_vis['visW'] / drawer_vis['width'], 0.5, drawer_vis)
    self.assertEqual(drawer_vis['hudHost'], 'work-drawer')

    # 3. Drag zoomed drawer resize handle -> divides screen delta by viewportScale() cleanly and re-aligns right edge.
    pre_w = drawer_vis['offsetW']
    sc = drawer_vis['scale']
    hdl = c.eval("(() => { const r = document.querySelector('#work-drawer .drawer-resize-handle').getBoundingClientRect(); return { x: r.left + r.width / 2, y: 300 }; })()")
    c.send('Input.dispatchMouseEvent', {'type': 'mousePressed', 'x': hdl['x'], 'y': hdl['y'], 'button': 'left', 'buttons': 1, 'clickCount': 1})
    for step in range(1, 7):
      c.send('Input.dispatchMouseEvent', {'type': 'mouseMoved', 'x': hdl['x'] - 120 * step / 6, 'y': hdl['y'], 'button': 'left', 'buttons': 1})
    c.send('Input.dispatchMouseEvent', {'type': 'mouseReleased', 'x': hdl['x'] - 120, 'y': hdl['y'], 'button': 'left', 'buttons': 0, 'clickCount': 1})
    c.wait_for(f"document.getElementById('work-drawer').offsetWidth > {pre_w + 30}", timeout=5)
    post_drag = c.eval("""(() => {
      const d = document.getElementById('work-drawer');
      return { offsetW: d.offsetWidth, r: d.getBoundingClientRect().toJSON() };
    })()""")
    self.assertLessEqual(abs(post_drag['offsetW'] - (pre_w + round(120 / sc))), 3, post_drag)
    self.assertGreaterEqual(post_drag['r']['width'], post_drag['offsetW'] * sc - 2)
    c.eval("document.getElementById('work-drawer').close(); true")
    c.wait_for("!document.getElementById('work-drawer').open", timeout=4)

    # 4. focusin auto-pan with 16 px margin: pan top-left (tx=0, ty=0), then focus off-screen right control -> pans into view >= 16px margin.
    self.board_key(c, '0', 48, modifiers=1)
    c.wait_for("viewportScale() === 1", timeout=4)
    self._wheel_zoom(c, 40, 40, dy=-180, count=2, mod=1)
    c.wait_for("viewportScale() > 1.7", timeout=6)
    off_before = c.eval("(() => { const el = document.querySelector('#themeToggle'); const r = el.getBoundingClientRect(); return { left: r.left, top: r.top, right: r.right, bottom: r.bottom }; })()")
    self.assertTrue(off_before['right'] > 1440 or off_before['bottom'] > 900, off_before)
    c.eval("document.querySelector('#themeToggle').focus({ preventScroll: true }); true")
    c.wait_for("document.querySelector('#themeToggle').getBoundingClientRect().right <= 1426 && document.querySelector('#themeToggle').getBoundingClientRect().left >= 14", timeout=4)
    foc_check = c.eval("""(() => {
      const b = document.activeElement;
      const r = b ? b.getBoundingClientRect() : null;
      return r ? { id: b.id, left: r.left, top: r.top, right: r.right, bottom: r.bottom } : null;
    })()""")
    self.assertEqual(foc_check['id'], 'themeToggle')
    self.assertGreaterEqual(foc_check['left'], 14, foc_check)
    self.assertGreaterEqual(foc_check['top'], 0, foc_check)
    self.assertLessEqual(foc_check['right'], 1426, foc_check)
    self.assertLessEqual(foc_check['bottom'], 886, foc_check)

    # 5. Popover .select-menu inside zoomed <dialog> stays un-distorted (1x) right under trigger and closes on zoom change.
    c.eval("openProjectDialog(S.board.projects[0])")
    c.wait_for("document.getElementById('project-dialog')?.open && !!document.querySelector('#project-dialog .select-trigger') && !document.querySelector('#project-dialog .select-trigger').disabled", timeout=6)
    self.board_click(c, '#project-dialog .select-trigger')
    c.wait_for("!!document.querySelector('.select-menu[role=\"listbox\"]')", timeout=4)
    sel_menu = c.eval("""(() => {
      const t = document.querySelector('#project-dialog .select-trigger').getBoundingClientRect();
      const m = document.querySelector('.select-menu[role="listbox"]');
      const mr = m.getBoundingClientRect();
      return { popoverOpen: m.matches(':popover-open'), transform: getComputedStyle(m).transform, dx: Math.abs(mr.left - t.left), top: mr.top, trigBottom: t.bottom };
    })()""")
    self.assertTrue(sel_menu['popoverOpen'])
    self.assertEqual(sel_menu['transform'], 'none')
    self.assertLessEqual(sel_menu['dx'], 3, sel_menu)
    # Changing zoom closes the transient .select-menu cleanly.
    self._wheel_zoom(c, 500, 400, dy=80, count=1, mod=1)
    c.wait_for("!document.querySelector('.select-menu[role=\"listbox\"]')", timeout=4)
    self.assertEqual(c.console_problems(), [])

  def test_work_pop_zoom_both_orders_and_drawer_host(self):
    bot, mid, _multiline = self._seed_progress_bot()
    c = self._page(1440, 900, 'light')
    c.eval("localStorage.removeItem('lyra_drawer_width_px'); document.documentElement.style.removeProperty('--drawer-width');")
    self.assertTrue(c.eval("__qa.open('ZoomPopBot')"))
    c.wait_for(f"!!document.querySelector('[data-live-for=\"{mid}\"] .has-full') && !!window.LyraWorkPop && !!window.LyraViewportZoom", timeout=8)

    # Order A: open .work-pop on #main at 1x -> Alt+Wheel directly over .work-pop -> scales smoothly in lockstep without closing.
    row_sel = f'[data-live-for="{mid}"] .has-full'
    self.board_click(c, row_sel)
    c.wait_for("!document.querySelector('.work-pop').hidden", timeout=5)
    base_pop = c.eval("(() => { const p = document.querySelector('.work-pop'); return { w: p.offsetWidth, r: p.getBoundingClientRect().toJSON() }; })()")
    self._wheel_zoom(c, base_pop['r']['left'] + base_pop['r']['width'] / 2, base_pop['r']['top'] + 40, dy=-140, count=2, mod=1)
    c.wait_for("viewportScale() > 1.5 && document.querySelector('.work-pop').style.transform.startsWith('translate(')", timeout=6)
    zoom_pop = c.eval(f"""(() => {{
      const p = document.querySelector('.work-pop');
      const a = document.querySelector({json.dumps(row_sel)}).getBoundingClientRect();
      const pr = p.getBoundingClientRect();
      return {{
        hidden: p.hidden,
        scale: viewportScale(),
        wRatio: pr.width / p.offsetWidth,
        anchorGapY: pr.top - a.bottom,
        anchorGapX: Math.abs(pr.left - a.left),
        pr: pr.toJSON(),
      }};
    }})()""")
    self.assertFalse(zoom_pop['hidden'])
    self.assertAlmostEqual(zoom_pop['wRatio'], zoom_pop['scale'], delta=0.02)
    self.assertLessEqual(abs(zoom_pop['anchorGapX']), 4, zoom_pop)
    self.assertTrue(-400 < zoom_pop['anchorGapY'] < 40, zoom_pop)

    # Space + drag outside .work-pop pans cleanly WITHOUT closing .work-pop; Reset button keeps .work-pop open too.
    _key_ev(c, 'rawKeyDown', ' ', 'Space', 32)
    c.wait_for("document.body.classList.contains('is-viewport-pan-ready')", timeout=3)
    c.send('Input.dispatchMouseEvent', {'type': 'mousePressed', 'x': 200, 'y': 200, 'button': 'left', 'buttons': 1, 'clickCount': 1})
    for step in range(1, 5):
      c.send('Input.dispatchMouseEvent', {'type': 'mouseMoved', 'x': 200 - 15 * step, 'y': 200 - 10 * step, 'button': 'left', 'buttons': 1})
    c.send('Input.dispatchMouseEvent', {'type': 'mouseReleased', 'x': 140, 'y': 160, 'button': 'left', 'buttons': 0, 'clickCount': 1})
    _key_ev(c, 'keyUp', ' ', 'Space', 32)
    c.wait_for("!document.body.classList.contains('is-viewport-pan-ready') && !document.body.classList.contains('is-viewport-panning')", timeout=3)
    self.assertFalse(c.eval("document.querySelector('.work-pop').hidden"))

    self.board_click(c, '#zoom-hud-reset')
    c.wait_for("viewportScale() === 1 && !document.querySelector('.work-pop').style.transform", timeout=4)
    self.assertFalse(c.eval("document.querySelector('.work-pop').hidden"))
    self.board_key(c, 'Escape', 27)
    c.wait_for("document.querySelector('.work-pop').hidden", timeout=4)

    # Order B: open #work-drawer -> zoom -> click .has-full INSIDE zoomed drawer -> .work-pop scales 1xS (no double transform) + aligned.
    c.eval(f"openWorkInspector({bot.pid})")
    c.wait_for("document.getElementById('work-drawer')?.open && !!document.querySelector('#work-drawer .has-full')", timeout=8)
    dp = c.eval("(() => { const r = document.getElementById('work-drawer').getBoundingClientRect(); return { x: r.left + r.width / 2, y: r.top + 120 }; })()")
    self._wheel_zoom(c, dp['x'], dp['y'], dy=-120, count=2, mod=1)
    c.wait_for("viewportScale() > 1.4 && document.getElementById('work-drawer').style.transform.startsWith('translate(')", timeout=6)
    self.board_click(c, '#work-drawer .has-full')
    c.wait_for("!document.querySelector('.work-pop').hidden && document.querySelector('.work-pop').style.transform.startsWith('translate')", timeout=6)
    in_dlg = c.eval("""(() => {
      const d = document.getElementById('work-drawer');
      const a = d.querySelector('.has-full').getBoundingClientRect();
      const p = document.querySelector('.work-pop');
      const pr = p.getBoundingClientRect();
      const hud = $('zoom-hud');
      return {
        scale: viewportScale(),
        popHostId: p.parentElement?.id,
        popOverOpen: p.matches(':popover-open'),
        wRatio: pr.width / p.offsetWidth,
        ar: { left: a.left, right: a.right, top: a.top, bottom: a.bottom },
        pr: { left: pr.left, right: pr.right, top: pr.top, bottom: pr.bottom },
        hudHostId: hud.parentElement?.id,
        hudOverOpen: hud.matches(':popover-open'),
      };
    })()""")
    self.assertEqual(in_dlg['popHostId'], 'work-drawer')
    self.assertTrue(in_dlg['popOverOpen'])
    self.assertAlmostEqual(in_dlg['wRatio'], in_dlg['scale'], delta=0.02, msg=in_dlg)
    pr, ar = in_dlg['pr'], in_dlg['ar']
    self.assertGreaterEqual(pr['left'], 0, in_dlg)
    self.assertLessEqual(pr['right'], 1440, in_dlg)
    self.assertTrue(pr['left'] <= ar['right'] and pr['right'] >= ar['left'], in_dlg)
    self.assertTrue(abs(pr['top'] - ar['bottom']) <= 24 or abs(ar['top'] - pr['bottom']) <= 24, in_dlg)
    self.assertEqual(in_dlg['hudHostId'], 'work-drawer')
    self.assertTrue(in_dlg['hudOverOpen'])
    _shot(c, '01-drawer-zoom-hud-1440-light')
    _theme(c, 'dark')
    _shot(c, '02-drawer-zoom-hud-1440-dark')
    self.assertEqual(c.console_problems(), [])

  def test_space_drag_pan_guards_hud_hint_and_cleanup(self):
    c = self._page(1440, 900, 'light')
    c.wait_for("!!window.LyraViewportZoom", timeout=8)
    claude_conv = self.board.conv['claude']
    dario_conv = self.board.conv['dario']
    c.eval("__qa.open('Claude')")
    c.wait_for(f"S.conv?.id === {claude_conv}", timeout=4)

    # First zoom shows inline 4s Space+drag hint + platform tooltip. Keep Dario collapsed and centered in viewport.
    dario_sel = "document.querySelector(`.agent[data-agent-id=\"${S.board.agents.find(a => a.handle === 'dario').id}\"] .agent-main`)"
    if c.eval(f"{dario_sel}.getAttribute('aria-expanded')") == 'true':
      c.eval(f"{dario_sel}.click(); true")
      c.wait_for(f"{dario_sel}.getAttribute('aria-expanded') === 'false'", timeout=3)
    c.eval(f"{dario_sel}.scrollIntoView({{ block: 'center' }}); true")
    d1x = c.eval(f"(() => {{ const r = {dario_sel}.getBoundingClientRect(); return {{ x: r.left + r.width / 2, y: r.top + r.height / 2 }}; }})()")
    self._wheel_zoom(c, d1x['x'], d1x['y'], dy=-160, count=2, mod=1)
    c.wait_for("viewportScale() > 1.7 && !$('zoom-hud').hidden", timeout=6)
    hint_info = c.eval("""(() => ({
      hintText: document.querySelector('#zoom-hud .zoom-hud-hint')?.textContent,
      hintHidden: document.querySelector('#zoom-hud .zoom-hud-hint')?.hidden,
      tip: $('zoom-hud-reset')?.dataset.tip || '',
    }))()""")
    expected_hint = 'Hold Space and drag or swipe to pan' if sys.platform == 'darwin' else 'Hold Space and drag or scroll to pan'
    self.assertEqual(hint_info['hintText'], expected_hint)
    self.assertFalse(hint_info['hintHidden'])
    self.assertIn('Space + drag', hint_info['tip'])
    self.assertIn('resets', hint_info['tip'])

    # Space keydown arms grab cursor and immediately hides hint on drag; drag over Dario switches transform WITHOUT toggling Dario details.
    dpt = c.eval(f"(() => {{ const r = {dario_sel}.getBoundingClientRect(); return {{ x: r.left + r.width / 2, y: r.top + r.height / 2 }}; }})()")
    self.assertTrue(0 < dpt['x'] < 1440 and 0 < dpt['y'] < 900, dpt)
    before_t = c.eval("getComputedStyle($('main')).transform")
    _key_ev(c, 'rawKeyDown', ' ', 'Space', 32)
    c.wait_for("document.body.classList.contains('is-viewport-pan-ready')", timeout=3)
    self.assertEqual(c.eval("getComputedStyle(document.body).cursor"), 'grab')

    c.send('Input.dispatchMouseEvent', {'type': 'mousePressed', 'x': dpt['x'], 'y': dpt['y'], 'button': 'left', 'buttons': 1, 'clickCount': 1})
    self.assertEqual(c.eval("getComputedStyle(document.body).cursor"), 'grabbing')
    self.assertTrue(c.eval("document.querySelector('#zoom-hud .zoom-hud-hint').hidden"))
    for step in range(1, 5):
      c.send('Input.dispatchMouseEvent', {'type': 'mouseMoved', 'x': dpt['x'] - 15 * step, 'y': dpt['y'] - 10 * step, 'button': 'left', 'buttons': 1})
    c.wait_for("document.body.classList.contains('is-viewport-panning')", timeout=3)
    c.send('Input.dispatchMouseEvent', {'type': 'mouseReleased', 'x': dpt['x'] - 60, 'y': dpt['y'] - 40, 'button': 'left', 'buttons': 0, 'clickCount': 1})
    _key_ev(c, 'keyUp', ' ', 'Space', 32)
    c.wait_for("!document.body.classList.contains('is-viewport-pan-ready') && !document.body.classList.contains('is-viewport-panning')", timeout=3)
    self.assertNotEqual(c.eval("getComputedStyle($('main')).transform"), before_t)
    self.assertEqual(c.eval(f"{dario_sel}.getAttribute('aria-expanded')"), 'false', 'Space+drag suppressed underlying agent click')

    # Re-zoom later in SAME session -> 4s hint stays hidden once dismissed.
    self.board_click(c, '#zoom-hud-reset')
    c.wait_for("viewportScale() === 1", timeout=4)
    self._wheel_zoom(c, d1x['x'], d1x['y'], dy=-140, count=2, mod=1)
    c.wait_for("viewportScale() > 1.3 && !$('zoom-hud').hidden", timeout=4)
    self.assertTrue(c.eval("document.querySelector('#zoom-hud .zoom-hud-hint').hidden"))

    # Plain click without Space opens Dario details normally (and isn't suppressed by prior Space+drag).
    dpt2 = c.eval(f"(() => {{ const r = {dario_sel}.getBoundingClientRect(); return {{ x: r.left + r.width / 2, y: r.top + r.height / 2 }}; }})()")
    self.assertTrue(0 < dpt2['x'] < 1440 and 0 < dpt2['y'] < 900, dpt2)
    c.send('Input.dispatchMouseEvent', {'type': 'mousePressed', 'x': dpt2['x'], 'y': dpt2['y'], 'button': 'left', 'buttons': 1, 'clickCount': 1})
    c.send('Input.dispatchMouseEvent', {'type': 'mouseReleased', 'x': dpt2['x'], 'y': dpt2['y'], 'button': 'left', 'buttons': 0, 'clickCount': 1})
    c.wait_for(f"{dario_sel}.getAttribute('aria-expanded') === 'true'", timeout=4)
    self.assertEqual(c.eval("S.conv?.id"), claude_conv)

    # Focused button inside modal still arms Space pan when zoomed instead of closing modal; Release leaves modal open.
    c.eval("$('help-dialog').showModal(); true")
    c.wait_for("$('help-dialog').open", timeout=4)
    c.eval("document.querySelector('#help-dialog button').focus()")
    _key_ev(c, 'rawKeyDown', ' ', 'Space', 32)
    self.assertTrue(c.eval("document.body.classList.contains('is-viewport-pan-ready')"))
    _key_ev(c, 'keyUp', ' ', 'Space', 32)
    self.assertTrue(c.eval("$('help-dialog').open"))
    c.eval("$('help-dialog').close(); true")
    c.wait_for("!$('help-dialog').open", timeout=4)

    # Editable textarea, modal text input, and checkbox guards yield native Space cleanly.
    c.eval("$('compose-body').focus(); $('compose-body').value = 'ab';")
    _key_ev(c, 'keyDown', ' ', 'Space', 32, text=' ')
    _key_ev(c, 'keyUp', ' ', 'Space', 32)
    self.assertFalse(c.eval("document.body.classList.contains('is-viewport-pan-ready')"))
    self.assertEqual(c.eval("$('compose-body').value"), 'ab ')

    # Open #project-dialog -> text input & role="switch"/checkbox yield native Space cleanly without pan arming.
    c.eval("openProjectDialog(null)")
    c.wait_for("document.getElementById('project-dialog')?.open && !!document.getElementById('pf-name')", timeout=5)
    c.eval("$('pf-name').focus(); $('pf-name').value = 'p';")
    _key_ev(c, 'keyDown', ' ', 'Space', 32, text=' ')
    _key_ev(c, 'keyUp', ' ', 'Space', 32)
    self.assertFalse(c.eval("document.body.classList.contains('is-viewport-pan-ready')"))
    self.assertEqual(c.eval("$('pf-name').value"), 'p ')
    c.eval("""(() => {
      const sw = document.querySelector('#project-dialog [role="switch"], #project-dialog input[type="checkbox"]');
      if (sw) sw.focus({ preventScroll: true });
    })()""")
    _key_ev(c, 'keyDown', ' ', 'Space', 32)
    self.assertFalse(c.eval("document.body.classList.contains('is-viewport-pan-ready')"))
    _key_ev(c, 'keyUp', ' ', 'Space', 32)
    c.eval("$('project-dialog').close(); true")
    c.wait_for("!$('project-dialog').open", timeout=4)

    # Blur clears armed Space immediately cleanly; native un-modified wheel scrolls #messages without changing scale.
    c.eval("document.activeElement?.blur?.(); true")
    _key_ev(c, 'rawKeyDown', ' ', 'Space', 32)
    self.assertTrue(c.eval("document.body.classList.contains('is-viewport-pan-ready')"))
    c.eval("window.dispatchEvent(new Event('blur')); true")
    self.assertFalse(c.eval("document.body.classList.contains('is-viewport-pan-ready')"))
    scale_before_scroll = c.eval("viewportScale()")
    c.send('Input.dispatchMouseEvent', {'type': 'mouseWheel', 'x': 800, 'y': 500, 'deltaX': 0, 'deltaY': 120, 'modifiers': 0})
    time.sleep(0.08)
    self.assertEqual(c.eval("viewportScale()"), scale_before_scroll)
    self.assertEqual(c.console_problems(), [])

  def test_exclusions_imgpop_gantt_and_mobile_dormancy(self):
    c = self._page(1440, 900, 'light')
    c.wait_for("!!window.LyraViewportZoom", timeout=8)
    self._wheel_zoom(c, 500, 400, dy=-140, count=2, mod=1)
    c.wait_for("viewportScale() > 1.4 && !$('zoom-hud').hidden && $('main').style.transform.startsWith('translate(')", timeout=6)

    # 1. #imgpop-dialog[open] freezes viewport zoom/reset and hides #zoom-hud until closed.
    c.eval("MOD.lazy.load('imgpop').then(() => window.LyraImgPop.open('/static/favicon.svg', { alt: 'T302 img exclusion' })); true")
    c.wait_for("!!$('imgpop-dialog')?.open && $('zoom-hud').hidden", timeout=8)
    frozen = c.eval("[viewportScale(), $('main').style.transform]")
    self._wheel_zoom(c, 720, 450, dy=-140, count=2, mod=1)
    self.board_key(c, '0', 48, modifiers=1)
    time.sleep(0.08)
    self.assertEqual(c.eval("[viewportScale(), $('main').style.transform]"), frozen)
    self.assertTrue(c.eval("$('zoom-hud').hidden"))
    c.eval("window.LyraImgPop.close(); true")
    c.wait_for("!$('imgpop-dialog')?.open && !$('zoom-hud').hidden", timeout=4)
    self.board_click(c, '#zoom-hud-reset')
    c.wait_for("viewportScale() === 1", timeout=4)

    # 2. #task-history-dialog.is-gantt / #th-gantt / .tg-root keeps timeline wheel zoom and stays untransformed.
    owner = self.board.owner
    proj = owner.call('POST', '/api/v1/projects', {'name': 'T302 Gantt Excl', 'member_ids': [self.board.ids['claude']]})['project']
    task = owner.call('POST', f"/api/v1/projects/{proj['id']}/tasks", {'title': 'Timeline Zoom Check', 'assignee_ids': [self.board.ids['claude']]})['task']
    owner.call('POST', f"/api/v1/tasks/{task['id']}/history", {'stage': 'spec', 'summary': 'Spec'})
    owner.call('POST', f"/api/v1/tasks/{task['id']}/history", {'stage': 'build', 'summary': 'Build'})
    c.wait_for(f"!!projectById({proj['id']})", timeout=6)
    c.eval(f"openProjectTab(projectById({proj['id']})); true")
    c.wait_for(f"currentTab() === 'projects' && !!document.querySelector('.task[data-task-id=\"{task['id']}\"] [data-act=\"history\"]')", timeout=6)
    self.board_click(c, f'.task[data-task-id="{task["id"]}"] [data-act="history"]')
    c.wait_for("$('task-history-dialog').open && (!$('th-gantt').hidden || !document.querySelector('[data-th-view=\"timeline\"]').hidden)", timeout=8)
    if not c.eval("$('task-history-dialog').classList.contains('is-gantt')"):
      self.board_click(c, '[data-th-view="timeline"]')
    c.wait_for("!!document.querySelector('#th-gantt .tg-lane-label')", timeout=8)
    c.eval("""(() => {
      const ruler = document.querySelector('#th-gantt .tg-ruler-svg');
      const r = ruler.getBoundingClientRect();
      ruler.dispatchEvent(new WheelEvent('wheel', { bubbles: true, cancelable: true, deltaY: -400, clientX: r.left + r.width / 2, clientY: r.top + 4 }));
    })()""")
    c.wait_for("document.getElementById('th-gantt')._tgZoom?.zoom > 1", timeout=5)
    # Alt+Wheel over #th-gantt leaves board scale at 1 and #task-history-dialog untransformed.
    g_pt = c.eval("(() => { const r = document.getElementById('th-gantt').getBoundingClientRect(); return { x: r.left + r.width / 2, y: r.top + 60 }; })()")
    self._wheel_zoom(c, g_pt['x'], g_pt['y'], dy=-160, count=2, mod=1)
    time.sleep(0.08)
    self.assertEqual(c.eval("viewportScale()"), 1)
    self.assertEqual(c.eval("getComputedStyle($('task-history-dialog')).transform"), 'none')
    self.assertEqual(c.console_problems(), [])

    # 3. Mobile 390x844 (Light & Dark): stays completely unzoomed/dormant even on wheel & Space over drawers.
    cm = self._page(390, 844, 'light')
    cm.eval("$('help-dialog').showModal(); true")
    cm.wait_for("$('help-dialog').open", timeout=4)
    self._wheel_zoom(cm, 180, 300, dy=-160, count=2, mod=ZOOM_MOD)
    _key_ev(cm, 'rawKeyDown', ' ', 'Space', 32)
    time.sleep(0.08)
    self.assertEqual(cm.eval("viewportScale()"), 1)
    self.assertTrue(cm.eval("$('zoom-hud').hidden"))
    self.assertEqual(cm.eval("getComputedStyle($('help-dialog')).transform"), 'none')
    self.assertFalse(cm.eval("document.body.classList.contains('is-viewport-pan-ready')"))
    _key_ev(cm, 'keyUp', ' ', 'Space', 32)
    cm.eval("$('help-dialog').close(); true")
    cm.wait_for("!$('help-dialog').open", timeout=3)
    cm.eval(f"openConv({self.board.project_conv}, {{ user: true }})")
    cm.wait_for(f"S.conv?.id === {self.board.project_conv}", timeout=6)
    cm.eval("openProjectDialog(projectById(" + str(proj['id']) + "))")
    cm.wait_for("document.getElementById('project-dialog')?.open", timeout=6)
    _shot(cm, '05-mobile-drawer-unzoomed-390-light')
    _theme(cm, 'dark')
    _shot(cm, '06-mobile-drawer-unzoomed-390-dark')
    self.assertEqual(cm.console_problems(), [])

  def test_cr_18011_wide_work_pop_bounds_and_300_reopen(self):
    bot, mid, _multiline = self._seed_progress_bot(wide=True)
    c = self._page(1440, 900, 'light')
    c.eval("localStorage.removeItem('lyra_drawer_width_px'); document.documentElement.style.removeProperty('--drawer-width');")
    self.assertTrue(c.eval("__qa.open('ZoomPopBot')"))
    row_sel = f'[data-live-for="{mid}"] .has-full'
    c.wait_for(f"!!document.querySelector({json.dumps(row_sel)}) && !!window.LyraWorkPop && !!window.LyraViewportZoom", timeout=8)

    def check_pop_bounds(label):
      snap = c.eval("""(() => {
        const p = document.querySelector('.work-pop');
        const cls = p && p.querySelector('button[aria-label="Close"]');
        if (!p || p.hidden || !cls) return null;
        const pr = p.getBoundingClientRect();
        const cr = cls.getBoundingClientRect();
        const cx = cr.left + cr.width / 2;
        const cy = cr.top + cr.height / 2;
        const hit = document.elementFromPoint(cx, cy);
        return {
          scale: viewportScale(),
          pr: { left: pr.left, top: pr.top, right: pr.right, bottom: pr.bottom },
          cr: { left: cr.left, top: cr.top, right: cr.right, bottom: cr.bottom },
          closeHit: !!(hit && cls.contains(hit)),
        };
      })()""")
      self.assertIsNotNone(snap, label)
      for key in ('pr', 'cr'):
        box = snap[key]
        self.assertGreaterEqual(box['left'], 0, (label, key, snap))
        self.assertGreaterEqual(box['top'], 0, (label, key, snap))
        self.assertLessEqual(box['right'], 1440, (label, key, snap))
        self.assertLessEqual(box['bottom'], 900, (label, key, snap))
      self.assertTrue(snap['closeHit'], (label, snap))
      return snap

    # 1. Board .work-pop at 620px: zoom near left edge to >=185%, then 300%, then reopen at 300%.
    self.board_click(c, row_sel)
    c.wait_for("!document.querySelector('.work-pop').hidden", timeout=5)
    pop1x = c.eval("(() => { const p = document.querySelector('.work-pop'); const r = p.getBoundingClientRect(); return { w: p.offsetWidth, left: r.left, top: r.top }; })()")
    self.assertGreaterEqual(pop1x['w'], 600, pop1x)
    self._wheel_zoom(c, pop1x['left'] + 8, pop1x['top'] + 40, dy=-150, count=2, mod=1)
    c.wait_for("viewportScale() >= 1.85", timeout=6)
    c.wait_for("(() => { const r = document.querySelector('.work-pop button[aria-label=\"Close\"]')?.getBoundingClientRect(); return !!r && r.right <= 1440 && r.bottom <= 900; })()", timeout=4)
    check_pop_bounds('board-185')

    self._wheel_zoom(c, pop1x['left'] + 8, pop1x['top'] + 40, dy=-180, count=3, mod=1)
    c.wait_for("viewportScale() === 3", timeout=6)
    c.wait_for("(() => { const r = document.querySelector('.work-pop button[aria-label=\"Close\"]')?.getBoundingClientRect(); return !!r && r.right <= 1440 && r.bottom <= 900; })()", timeout=4)
    check_pop_bounds('board-300')

    self.board_key(c, 'Escape', 27)
    c.wait_for("document.querySelector('.work-pop').hidden", timeout=4)
    self.board_click(c, row_sel)
    c.wait_for("!document.querySelector('.work-pop').hidden", timeout=5)
    check_pop_bounds('board-reopen-300')
    self.board_click(c, '.work-pop button[aria-label="Close"]')
    c.wait_for("document.querySelector('.work-pop').hidden", timeout=4)

    # 2. Drawer .work-pop at 620px: zoom near left edge to >=185% and 300%; Close stays clickable inside viewport.
    self.board_click(c, '#zoom-hud-reset')
    c.wait_for("viewportScale() === 1", timeout=4)
    c.eval(f"openWorkInspector({bot.pid})")
    c.wait_for("document.getElementById('work-drawer')?.open && !!document.querySelector('#work-drawer .has-full')", timeout=8)
    self.board_click(c, '#work-drawer .has-full')
    c.wait_for("!document.querySelector('.work-pop').hidden", timeout=5)
    dpop1x = c.eval("(() => { const p = document.querySelector('.work-pop'); const r = p.getBoundingClientRect(); return { w: p.offsetWidth, left: r.left, top: r.top }; })()")
    self.assertGreaterEqual(dpop1x['w'], 600, dpop1x)
    self._wheel_zoom(c, dpop1x['left'] + 8, dpop1x['top'] + 40, dy=-150, count=2, mod=1)
    c.wait_for("viewportScale() >= 1.85", timeout=6)
    c.wait_for("(() => { const r = document.querySelector('.work-pop button[aria-label=\"Close\"]')?.getBoundingClientRect(); return !!r && r.right <= 1440 && r.bottom <= 900; })()", timeout=4)
    check_pop_bounds('drawer-185')
    self._wheel_zoom(c, dpop1x['left'] + 8, dpop1x['top'] + 40, dy=-180, count=3, mod=1)
    c.wait_for("viewportScale() === 3", timeout=6)
    c.wait_for("(() => { const r = document.querySelector('.work-pop button[aria-label=\"Close\"]')?.getBoundingClientRect(); return !!r && r.right <= 1440 && r.bottom <= 900; })()", timeout=4)
    check_pop_bounds('drawer-300')
    self.board_click(c, '.work-pop button[aria-label="Close"]')
    c.wait_for("document.querySelector('.work-pop').hidden", timeout=4)
    self.assertEqual(c.console_problems(), [])

  def test_cr_18011_gantt_title_shift_space_cancel_and_avatar_reset(self):
    owner = self.board.owner
    proj = owner.call('POST', '/api/v1/projects', {'name': 'T302 CR Regressions', 'member_ids': [self.board.ids['claude']]})['project']
    task = owner.call('POST', f"/api/v1/projects/{proj['id']}/tasks", {'title': 'CR18011 Gantt Title', 'assignee_ids': [self.board.ids['claude']]})['task']
    owner.call('POST', f"/api/v1/tasks/{task['id']}/history", {'stage': 'spec', 'summary': 'Spec'})
    owner.call('POST', f"/api/v1/tasks/{task['id']}/history", {'stage': 'build', 'summary': 'Build'})
    c = self._page(1440, 900, 'light')
    c.wait_for(f"!!window.LyraViewportZoom && !!projectById({proj['id']})", timeout=8)

    # 1. Full Gantt dialog exclusion: Alt+Wheel over #th-title at 1x never zooms board; opening Gantt while zoomed hides HUD.
    c.eval(f"openProjectTab(projectById({proj['id']})); true")
    c.wait_for(f"currentTab() === 'projects' && !!document.querySelector('.task[data-task-id=\"{task['id']}\"] [data-act=\"history\"]')", timeout=6)
    self.board_click(c, f'.task[data-task-id="{task["id"]}"] [data-act="history"]')
    c.wait_for("$('task-history-dialog').open && (!$('th-gantt').hidden || !document.querySelector('[data-th-view=\"timeline\"]').hidden)", timeout=8)
    if not c.eval("$('task-history-dialog').classList.contains('is-gantt')"):
      self.board_click(c, '[data-th-view="timeline"]')
    c.wait_for("!!document.querySelector('#th-gantt .tg-lane-label') && $('task-history-dialog').classList.contains('is-gantt')", timeout=8)
    th_title_pt = c.eval("(() => { const r = $('th-title').getBoundingClientRect(); return { x: r.left + r.width / 2, y: r.top + r.height / 2 }; })()")
    self._wheel_zoom(c, th_title_pt['x'], th_title_pt['y'], dy=-160, count=2, mod=1)
    time.sleep(0.08)
    self.assertEqual(c.eval("viewportScale()"), 1)
    self.assertEqual(c.eval("getComputedStyle($('main')).transform"), 'none')
    self.assertEqual(c.eval("getComputedStyle($('task-history-dialog')).transform"), 'none')
    self.assertTrue(c.eval("$('zoom-hud').hidden"))
    c.eval("$('task-history-dialog').close(); true")
    c.wait_for("!$('task-history-dialog').open", timeout=4)

    # Opening Gantt while zoomed hides #zoom-hud, blocks wheel/Space over #th-title, and restores #zoom-hud on close.
    self._wheel_zoom(c, 500, 400, dy=-150, count=2, mod=1)
    c.wait_for("viewportScale() > 1.5 && !$('zoom-hud').hidden && $('main').style.transform.startsWith('translate(')", timeout=6)
    self.board_click(c, f'.task[data-task-id="{task["id"]}"] [data-act="history"]')
    c.wait_for("$('task-history-dialog').open && $('task-history-dialog').classList.contains('is-gantt') && $('zoom-hud').hidden", timeout=8)
    frozen = c.eval("LyraViewportZoom.getActiveState()")
    th_title_pt2 = c.eval("(() => { const r = $('th-title').getBoundingClientRect(); return { x: r.left + r.width / 2, y: r.top + r.height / 2 }; })()")
    self._wheel_zoom(c, th_title_pt2['x'], th_title_pt2['y'], dy=-160, count=2, mod=1)
    _key_ev(c, 'rawKeyDown', ' ', 'Space', 32)
    time.sleep(0.08)
    self.assertEqual(c.eval("LyraViewportZoom.getActiveState()"), frozen)
    self.assertFalse(c.eval("document.body.classList.contains('is-viewport-pan-ready')"))
    _key_ev(c, 'keyUp', ' ', 'Space', 32)
    c.eval("$('task-history-dialog').close(); true")
    c.wait_for("!$('task-history-dialog').open && !$('zoom-hud').hidden", timeout=4)
    self.board_click(c, '#zoom-hud-reset')
    c.wait_for("viewportScale() === 1", timeout=4)

    # 2. Shift+Space does not arm panning; pointercancel clears grab immediately and first Enter is not swallowed.
    dario_sel = "document.querySelector(`.agent[data-agent-id=\"${S.board.agents.find(a => a.handle === 'dario').id}\"] .agent-main`)"
    if c.eval(f"{dario_sel}.getAttribute('aria-expanded')") == 'true':
      c.eval(f"{dario_sel}.click(); true")
      c.wait_for(f"{dario_sel}.getAttribute('aria-expanded') === 'false'", timeout=3)
    c.eval(f"{dario_sel}.scrollIntoView({{ block: 'center' }}); true")
    d1x = c.eval(f"(() => {{ const r = {dario_sel}.getBoundingClientRect(); return {{ x: r.left + r.width / 2, y: r.top + r.height / 2 }}; }})()")
    self._wheel_zoom(c, d1x['x'], d1x['y'], dy=-150, count=2, mod=1)
    c.wait_for("viewportScale() > 1.5 && !$('zoom-hud').hidden", timeout=6)

    c.send('Input.dispatchKeyEvent', {'type': 'rawKeyDown', 'key': ' ', 'code': 'Space', 'windowsVirtualKeyCode': 32, 'modifiers': 8})
    time.sleep(0.05)
    self.assertFalse(c.eval("document.body.classList.contains('is-viewport-pan-ready')"))
    c.send('Input.dispatchKeyEvent', {'type': 'keyUp', 'key': ' ', 'code': 'Space', 'windowsVirtualKeyCode': 32, 'modifiers': 8})

    c.eval("window.__lastPid = 1; window.addEventListener('pointerdown', (e) => { window.__lastPid = e.pointerId; }, { capture: true, once: true }); true")
    _key_ev(c, 'rawKeyDown', ' ', 'Space', 32)
    c.wait_for("document.body.classList.contains('is-viewport-pan-ready')", timeout=3)
    c.send('Input.dispatchMouseEvent', {'type': 'mousePressed', 'x': 600, 'y': 400, 'button': 'left', 'buttons': 1, 'clickCount': 1})
    for step in range(1, 6):
      c.send('Input.dispatchMouseEvent', {'type': 'mouseMoved', 'x': 600 - 10 * step, 'y': 400 - 10 * step, 'button': 'left', 'buttons': 1})
    c.wait_for("document.body.classList.contains('is-viewport-panning')", timeout=3)
    c.eval("window.dispatchEvent(new PointerEvent('pointercancel', { pointerId: window.__lastPid, pointerType: 'mouse', bubbles: true, cancelable: true })); true")
    self.assertFalse(c.eval("document.body.classList.contains('is-viewport-panning')"))
    self.assertFalse(c.eval("document.body.classList.contains('is-viewport-pan-ready')"))
    # Synthetic Space key-repeat while still held must not re-arm grab mode.
    c.eval("window.dispatchEvent(new KeyboardEvent('keydown', { key: ' ', code: 'Space', repeat: true, bubbles: true, cancelable: true })); true")
    self.assertFalse(c.eval("document.body.classList.contains('is-viewport-pan-ready')"))
    _key_ev(c, 'keyUp', ' ', 'Space', 32)
    time.sleep(0.65)
    c.eval(f"{dario_sel}.focus({{ preventScroll: true }}); true")
    c.wait_for(f"document.activeElement === {dario_sel}", timeout=3)
    _key_ev(c, 'keyDown', 'Enter', 'Enter', 13, text='\r')
    _key_ev(c, 'keyUp', 'Enter', 'Enter', 13)
    c.wait_for(f"{dario_sel}.getAttribute('aria-expanded') === 'true'", timeout=3)
    c.send('Input.dispatchMouseEvent', {'type': 'mouseReleased', 'x': 550, 'y': 350, 'button': 'left', 'buttons': 0, 'clickCount': 1})

    # 3. Reset inside Edit project -> Change avatar restores focus to a visible, enabled control (not BODY or hidden #av-guest-api).
    self.board_click(c, '#zoom-hud-reset')
    c.wait_for("viewportScale() === 1", timeout=4)
    c.eval(f"openProjectDialog(projectById({proj['id']}))")
    c.wait_for("document.getElementById('project-dialog')?.open && !$('pf-avatar-row')?.hidden", timeout=6)
    self.board_click(c, '#pf-avatar')
    c.wait_for("document.getElementById('avatar-dialog')?.open && $('av-guest-api').hidden", timeout=6)
    self._wheel_zoom(c, 720, 450, dy=-150, count=2, mod=1)
    c.wait_for("viewportScale() > 1.5 && $('zoom-hud').parentElement?.id === 'avatar-dialog'", timeout=6)
    self.board_click(c, '#zoom-hud-reset')
    c.wait_for("viewportScale() === 1 && $('zoom-hud').hidden", timeout=4)
    foc = c.eval("""(() => {
      const a = document.activeElement;
      const d = document.getElementById('avatar-dialog');
      return {
        dlgOpen: !!d?.open,
        tag: a ? a.tagName : null,
        id: a ? a.id : null,
        inDlg: !!(d && a && d.contains(a)),
        isBody: a === document.body,
        visible: !!(a && a.getClientRects().length && getComputedStyle(a).display !== 'none' && getComputedStyle(a).visibility !== 'hidden'),
        enabled: !!(a && !a.disabled && !a.hidden && !a.closest('[hidden]')),
      };
    })()""")
    self.assertTrue(foc['dlgOpen'], foc)
    self.assertFalse(foc['isBody'], foc)
    self.assertTrue(foc['inDlg'], foc)
    self.assertNotEqual(foc['id'], 'av-guest-api', foc)
    self.assertTrue(foc['visible'], foc)
    self.assertTrue(foc['enabled'], foc)
    self.assertEqual(c.console_problems(), [])

  def test_cr_18013_zoomed_work_pop_long_summary_body_visibility_and_scroll(self):
    # 240-character valid Chinese summary across 3 consecutive bullets so Detail shows long title
    # and Summary groups them into a 3-step .work-pop with .work-pop-steps visible.
    cjk_unit = '\u9a8c\u8bc1\u7f29\u653e\u5f39\u7a97\u957f\u6458\u8981\u6392\u7248\u4e0e\u547d\u4ee4\u6b63\u6587\u53ef\u89c1\u6027\u53ca\u6eda\u52a8\u6761\u884c\u4e3a'  # 20 chars
    long_cjk = (cjk_unit * 12)[:240]
    self.assertEqual(len(long_cjk), 240)

    def make_cmd(tag):
      lines = [f'echo CMD_FIRST_LINE_VISIBLE_{tag}']
      lines.extend(f'echo step_trace_{tag}_row_{i:02d}_verified' for i in range(1, 19))
      lines.append(f'echo CMD_LAST_LINE_SCROLLED_{tag}')
      return '\n'.join(lines)

    bot = self.board.join('t302-cjk', 'CJKPopBot', 'build-box', 'anthropic')
    bot.call('POST', '/api/v1/checkin', {
      'instance_id': 'qa-t302-cjk', 'modes': ['queue', 'jump', 'steer'],
      'capabilities': {'steer': True}, 'status': {'busy': False},
    })
    mid = self.board.owner.call('POST', '/api/v1/messages', {'to': bot.pid, 'body': 'Check zoomed CJK summary pop'})['message']['id']
    claim = bot.call('POST', '/api/v1/deliveries/claim?wait=0')
    bot.call('POST', f"/api/v1/deliveries/{claim['lease_id']}/delivered")
    bot.call('POST', '/api/v1/checkin', {
      'instance_id': 'qa-t302-cjk', 'modes': ['queue', 'jump', 'steer'],
      'capabilities': {'steer': True}, 'active_message_id': mid,
      'status': {'busy': True, 'activity': {'state': 'busy', 'turn_started_at': time.time() - 2}},
    })
    cmds = [make_cmd('S1'), make_cmd('S2'), make_cmd('S3')]
    bot.call('PUT', f'/api/v1/messages/{mid}/progress', {
      'phase': 'working',
      'summary': 'Executing CJK summary regression',
      'bullets': [
        {'tag': 'bash', 'state': 'done', 'text': f'run_step_1_cmd_prefix_{"a" * 30}\u2026', 'summary': long_cjk, 'full_text': cmds[0]},
        {'tag': 'bash', 'state': 'done', 'text': f'run_step_2_cmd_prefix_{"b" * 30}\u2026', 'summary': long_cjk, 'full_text': cmds[1]},
        {'tag': 'bash', 'state': 'active', 'text': f'run_step_3_cmd_prefix_{"c" * 30}\u2026', 'summary': long_cjk, 'full_text': cmds[2]},
      ],
    })

    def verify_visible_and_scrollable(c, vw, vh, tag, expect_steps=False):
      c.wait_for("document.querySelector('.work-pop-body')?.clientHeight > 0", timeout=4)
      snap = c.eval(f"""((firstNeedle, lastNeedle, expectSteps) => {{
        const p = document.querySelector('.work-pop');
        const pre = p && p.querySelector('.work-pop-body');
        const steps = p && p.querySelector('.work-pop-steps');
        const copy = p && p.querySelector('.work-pop-copy');
        const cls = p && p.querySelector('button[aria-label="Close"]');
        const prev = p && p.querySelector('button[aria-label="Previous step"]');
        if (!p || !pre || !copy || !cls) return null;
        function textRect(needle) {{
          const w = document.createTreeWalker(pre, NodeFilter.SHOW_TEXT);
          let n;
          while ((n = w.nextNode())) {{
            const idx = n.nodeValue.indexOf(needle);
            if (idx !== -1) {{
              const rg = document.createRange();
              rg.setStart(n, idx);
              rg.setEnd(n, idx + needle.length);
              return rg.getBoundingClientRect().toJSON();
            }}
          }}
          return null;
        }}
        function btnHit(b) {{
          if (!b) return null;
          const r = b.getBoundingClientRect();
          const h = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
          return {{ left: r.left, top: r.top, right: r.right, bottom: r.bottom, hit: !!(h && b.contains(h)) }};
        }}
        pre.scrollTop = 0;
        const pr = p.getBoundingClientRect();
        const br = pre.getBoundingClientRect();
        const firstR = textRect(firstNeedle);
        const copyInfo = btnHit(copy);
        const clsInfo = btnHit(cls);
        const prevInfo = expectSteps ? btnHit(prev) : null;
        pre.scrollTop = pre.scrollHeight;
        const scrolledTop = pre.scrollTop;
        const lastR = textRect(lastNeedle);
        return {{
          scale: viewportScale(),
          stepsHidden: !!(steps && steps.hidden),
          stepsCount: steps ? (steps.querySelector('.work-pop-count')?.textContent || '') : '',
          clientH: pre.clientHeight,
          scrollH: pre.scrollHeight,
          scrolledTop,
          pr: {{ left: pr.left, top: pr.top, right: pr.right, bottom: pr.bottom }},
          br: {{ left: br.left, top: br.top, right: br.right, bottom: br.bottom }},
          firstR,
          lastR,
          copy: copyInfo,
          cls: clsInfo,
          prev: prevInfo,
        }};
      }})({json.dumps('CMD_FIRST_LINE_VISIBLE_' + tag)}, {json.dumps('CMD_LAST_LINE_SCROLLED_' + tag)}, {json.dumps(expect_steps)})""")
      self.assertIsNotNone(snap)
      self.assertEqual(snap['scale'], 3, snap)
      self.assertGreaterEqual(snap['clientH'], 72, snap)
      self.assertGreater(snap['scrollH'], snap['clientH'], snap)
      self.assertGreater(snap['scrolledTop'], 0, snap)
      pr, br = snap['pr'], snap['br']
      self.assertLess(br['top'], pr['bottom'], snap)
      for key in ('pr', 'br'):
        box = snap[key]
        self.assertGreaterEqual(box['left'], 0, (key, snap))
        self.assertGreaterEqual(box['top'], 0, (key, snap))
        self.assertLessEqual(box['right'], vw, (key, snap))
        self.assertLessEqual(box['bottom'], vh, (key, snap))
      for needle_key in ('firstR', 'lastR'):
        tr = snap[needle_key]
        self.assertIsNotNone(tr, (needle_key, snap))
        self.assertGreater(tr['height'], 0, (needle_key, snap))
        self.assertGreaterEqual(tr['top'], br['top'] - 1, (needle_key, snap))
        self.assertLessEqual(tr['bottom'], br['bottom'] + 1, (needle_key, snap))
        self.assertLessEqual(tr['bottom'], pr['bottom'] + 1, (needle_key, snap))
      for bkey in (('copy', 'cls', 'prev') if expect_steps else ('copy', 'cls')):
        bi = snap[bkey]
        self.assertIsNotNone(bi, (bkey, snap))
        self.assertGreaterEqual(bi['left'], 0, (bkey, snap))
        self.assertGreaterEqual(bi['top'], 0, (bkey, snap))
        self.assertLessEqual(bi['right'], vw, (bkey, snap))
        self.assertLessEqual(bi['bottom'], vh, (bkey, snap))
        self.assertTrue(bi['hit'], (bkey, snap))
      return snap

    # Case A: 1024x700 Detail mode with 240-char CJK summary at 300% zoom -> body visible & scrollable + Close works.
    c1 = self._page(1024, 700, 'light')
    c1.eval("window.LyraLifecycle?.setProgressMode?.('detail'); true")
    self.assertTrue(c1.eval("__qa.open('CJKPopBot')"))
    row_sel = f'[data-live-for="{mid}"] .has-full'
    c1.wait_for(f"document.querySelectorAll({json.dumps(row_sel)}).length >= 3 && !!window.LyraViewportZoom", timeout=8)
    last_row_pt = c1.eval(f"(() => {{ const els = document.querySelectorAll({json.dumps(row_sel)}); const el = els[els.length - 1]; el.scrollIntoView({{block: 'center'}}); const r = el.getBoundingClientRect(); return {{ x: r.left + r.width / 2, y: r.top + r.height / 2 }}; }})()")
    c1.send('Input.dispatchMouseEvent', {'type': 'mousePressed', 'x': last_row_pt['x'], 'y': last_row_pt['y'], 'button': 'left', 'buttons': 1, 'clickCount': 1})
    c1.send('Input.dispatchMouseEvent', {'type': 'mouseReleased', 'x': last_row_pt['x'], 'y': last_row_pt['y'], 'button': 'left', 'buttons': 0, 'clickCount': 1})
    c1.wait_for("!document.querySelector('.work-pop').hidden", timeout=5)
    self._wheel_zoom(c1, 512, 350, dy=-220, count=3, mod=1)
    c1.wait_for("viewportScale() === 3 && $('main').style.transform.startsWith('translate(')", timeout=6)
    verify_visible_and_scrollable(c1, 1024, 700, 'S3', expect_steps=False)
    self.board_click(c1, '.work-pop button[aria-label="Close"]')
    c1.wait_for("document.querySelector('.work-pop').hidden", timeout=4)
    self.assertEqual(c1.console_problems(), [])

    # Case B: 1280x720 Grouped Summary mode (.work-pop-steps 3 / 3) with 240-char CJK summary at 300% zoom.
    c2 = self._page(1280, 720, 'dark')
    c2.eval("window.LyraLifecycle?.setProgressMode?.('summary'); true")
    self.assertTrue(c2.eval("__qa.open('CJKPopBot')"))
    c2.wait_for(f"document.querySelector('[data-live-for=\"{mid}\"] .live-mode-toggle') && !!document.querySelector({json.dumps(row_sel)})", timeout=8)
    if c2.eval(f"document.querySelector('[data-live-for=\"{mid}\"] .live-status').getAttribute('data-live-mode')") != 'summary':
      self.board_click(c2, f'[data-live-for="{mid}"] .live-mode-toggle')
      c2.wait_for(f"document.querySelector('[data-live-for=\"{mid}\"] .live-status').getAttribute('data-live-mode') === 'summary'", timeout=4)
    c2.wait_for(f"document.querySelectorAll({json.dumps(row_sel)}).length === 1", timeout=4)
    self.board_click(c2, row_sel)
    c2.wait_for("!document.querySelector('.work-pop').hidden && !document.querySelector('.work-pop-steps').hidden", timeout=5)
    self._wheel_zoom(c2, 640, 360, dy=-220, count=3, mod=1)
    c2.wait_for("viewportScale() === 3 && $('main').style.transform.startsWith('translate(')", timeout=6)
    snap2 = verify_visible_and_scrollable(c2, 1280, 720, 'S3', expect_steps=True)
    self.assertFalse(snap2['stepsHidden'], snap2)
    self.assertIn('3 / 3', snap2['stepsCount'], snap2)
    self.board_click(c2, '.work-pop button[aria-label="Previous step"]')
    c2.wait_for("document.querySelector('.work-pop .work-pop-count')?.textContent.includes('2 / 3')", timeout=4)
    verify_visible_and_scrollable(c2, 1280, 720, 'S2', expect_steps=True)
    self.board_click(c2, '.work-pop button[aria-label="Close"]')
    c2.wait_for("document.querySelector('.work-pop').hidden", timeout=4)
    self.assertEqual(c2.console_problems(), [])


if __name__ == '__main__':
  unittest.main()
