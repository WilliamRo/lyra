"""Headless Chromium E2E tests for Task #304:
- Immutable edge-locked .work-pop screen coordinates across live SSE updates, >= 500 px scroll,
  above-placed bottom-edge growth, and narrow/restore viewport resize.
- Folded-row retention when the active bullet scrolls out of visibleWindow (`earlier steps done`),
  live redaction while folded, final-reply close, mobile 390x844 parity, and 1x-300% zoom/pan + Reset.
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
from qa_board import QAProxy, SeededBoard  # noqa: E402
import test_board_e2e as tbe  # noqa: E402


def _key_ev(chrome, kind, key, code, vk, modifiers=0):
  chrome.send('Input.dispatchKeyEvent', {
    'type': kind, 'key': key, 'code': code,
    'windowsVirtualKeyCode': vk, 'nativeVirtualKeyCode': vk, 'modifiers': modifiers,
  })


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task304E2ETests(unittest.TestCase):
  board_click = tbe.WiredBoardTests.board_click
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
    self._last_prog = {}

  def _put_progress(self, bot, mid, payload, throttle=True):
    if throttle:
      last = self._last_prog.get(mid, 0.0)
      wait = 2.1 - (time.time() - last)
      if wait > 0:
        time.sleep(wait)
    res = bot.call('PUT', f'/api/v1/messages/{mid}/progress', payload)
    self._last_prog[mid] = time.time()
    return res

  def _page(self, width, height):
    c = Chrome().open_page(width, height, mobile=width < 960)
    self.addCleanup(c.close)
    qa_shots._start(c, self.proxy.base)
    c.send('Emulation.setEmulatedMedia', {'features': [
      {'name': 'prefers-color-scheme', 'value': 'light'},
      {'name': 'prefers-reduced-motion', 'value': 'reduce'},
    ]})
    c.wait_for("document.querySelector('.topbar .brand')?.dataset.live === 'on' && effectiveTheme() === 'light'", timeout=10)
    return c

  def _wheel_zoom(self, c, x, y, dy=-150, count=2, mod=1):
    for _ in range(count):
      c.send('Input.dispatchMouseEvent', {
        'type': 'mouseWheel', 'x': x, 'y': y, 'deltaX': 0, 'deltaY': dy, 'modifiers': mod,
      })

  def _seed_bot(self, handle='t304-bot', name='Pop304Bot', filler_msgs=0):
    bot = self.board.join(handle, name, 'build-box', 'anthropic')
    bot.call('POST', '/api/v1/checkin', {
      'instance_id': f'qa-{handle}', 'modes': ['queue', 'jump', 'steer'],
      'capabilities': {'steer': True}, 'status': {'busy': False},
    })
    cid = None
    for i in range(filler_msgs):
      m = self.board.owner.call('POST', '/api/v1/messages', {
        'to': bot.pid,
        'body': f'History check #{i:02d}\nLine two context for scroll height\nLine three context',
      })['message']
      cid = m['conversation_id']
      cl = bot.call('POST', '/api/v1/deliveries/claim?wait=0')
      bot.call('POST', f"/api/v1/deliveries/{cl['lease_id']}/delivered")
      bot.call('POST', f'/api/v1/conversations/{cid}/messages', {'body': f'Ack #{i:02d}\nDone.', 'reply_to_id': m['id']})
    prompt = self.board.owner.call('POST', '/api/v1/messages', {'to': bot.pid, 'body': 'Execute live run'})['message']
    cid = prompt['conversation_id']
    mid = prompt['id']
    claim = bot.call('POST', '/api/v1/deliveries/claim?wait=0')
    bot.call('POST', f"/api/v1/deliveries/{claim['lease_id']}/delivered")
    bot.call('POST', '/api/v1/checkin', {
      'instance_id': f'qa-{handle}', 'modes': ['queue', 'jump', 'steer'],
      'capabilities': {'steer': True}, 'active_message_id': mid,
      'status': {'busy': True, 'activity': {'state': 'busy', 'turn_started_at': time.time() - 2}},
    })
    return bot, cid, mid

  def _pop_box(self, c):
    return c.eval("""(() => {
      const p = document.querySelector('.work-pop');
      const pre = p && p.querySelector('.work-pop-body');
      const cls = p && p.querySelector('button[aria-label="Close"]');
      if (!p || p.hidden || !pre) return null;
      const pr = p.getBoundingClientRect();
      const cr = cls ? cls.getBoundingClientRect() : null;
      const hit = cr ? document.elementFromPoint(cr.left + cr.width / 2, cr.top + cr.height / 2) : null;
      return {
        left: pr.left, top: pr.top, right: pr.right, bottom: pr.bottom, width: pr.width, height: pr.height,
        offsetW: p.offsetWidth, transform: p.style.transform || '',
        text: pre.textContent, scrollTop: pre.scrollTop, scrollH: pre.scrollHeight, clientH: pre.clientHeight,
        closeRect: cr ? { left: cr.left, top: cr.top, right: cr.right, bottom: cr.bottom } : null,
        closeHit: !!(cls && hit && cls.contains(hit)),
      };
    })()""")

  def test_desktop_and_mobile_live_lock_scroll_fold_redaction_and_reply_close(self):
    bot, cid, mid = self._seed_bot(filler_msgs=14)
    cmd0 = 'export T304_SECRET=tok_live_99\n' + '\n'.join(f'echo cmd0_line_{i:02d}_verified' for i in range(24))
    cmd0_redacted = cmd0.replace('tok_live_99', '[redacted]')
    bullets = [
      {'tag': 'bash', 'state': 'done', 'text': 'export T304_SECRET=tok_live_99', 'summary': 'Run initial step', 'full_text': cmd0},
      {'tag': 'git', 'state': 'active', 'text': 'git status --short', 'summary': 'Inspect tree'},
    ]
    self._put_progress(bot, mid, {'phase': 'working', 'summary': 'Working', 'bullets': bullets})

    c = self._page(1440, 900)
    c.eval("window.LyraLifecycle?.setProgressMode?.('detail'); true")
    self.assertTrue(c.eval("__qa.open('Pop304Bot')"))
    live_sel = f'[data-live-for="{mid}"]'
    row_sel = f'{live_sel} .has-full'
    c.wait_for(f"!!document.querySelector({json.dumps(row_sel)}) && !!window.LyraWorkPop", timeout=8)
    self.board_click(c, row_sel)
    c.wait_for("!document.querySelector('.work-pop').hidden", timeout=5)
    c.eval("const pre = document.querySelector('.work-pop-body'); pre.scrollTop = 44; true")
    base = self._pop_box(c)
    self.assertIsNotNone(base)
    self.assertGreater(base['scrollTop'], 0, base)

    # Stream 10 updates pushing idx 0 out of visibleWindow (`earlier steps done`), while keeping coords locked.
    bullets[1]['state'] = 'done'
    for i in range(2, 11):
      bullets.append({'tag': 'git', 'state': 'done', 'text': f'git log -n {i}', 'summary': f'Step {i}'})
      self._put_progress(bot, mid, {'phase': 'working', 'summary': f'Step {i}', 'bullets': bullets}, throttle=(i == 2))
    bullets.append({'tag': 'git', 'state': 'active', 'text': 'git log -n 11', 'summary': 'Step 11'})
    self._put_progress(bot, mid, {'phase': 'working', 'summary': 'Step 11', 'bullets': bullets})
    c.wait_for(f"document.querySelector({json.dumps(live_sel + ' .work-more')})?.textContent.includes('earlier steps done') && !document.querySelector({json.dumps(row_sel)})", timeout=8)

    folded = self._pop_box(c)
    self.assertIsNotNone(folded)
    self.assertLessEqual(abs(folded['left'] - base['left']), 1.0, (base, folded))
    self.assertLessEqual(abs(folded['top'] - base['top']), 1.0, (base, folded))
    self.assertEqual(folded['scrollTop'], base['scrollTop'], (base, folded))
    self.assertEqual(folded['text'], cmd0)

    # Scroll #messages by >= 500 px and confirm popover position stays locked.
    scrolled = c.eval("""(() => {
      const m = $('messages');
      const maxS = m.scrollHeight - m.clientHeight;
      m.scrollTop = Math.max(0, maxS - 520);
      m.dispatchEvent(new Event('scroll'));
      return { maxS, before: maxS, after: m.scrollTop };
    })()""")
    self.assertGreaterEqual(scrolled['maxS'], 500, scrolled)
    after_scroll = self._pop_box(c)
    self.assertLessEqual(abs(after_scroll['left'] - base['left']), 1.0, (base, after_scroll))
    self.assertLessEqual(abs(after_scroll['top'] - base['top']), 1.0, (base, after_scroll))

    # Folded in-place redaction updates .work-pop-body live and Copy stays functional.
    bullets[0] = {'tag': 'bash', 'state': 'done', 'text': 'export T304_SECRET=[redacted]', 'summary': 'Run initial step', 'full_text': cmd0_redacted}
    self._put_progress(bot, mid, {'phase': 'working', 'summary': 'Redacted step 0', 'bullets': bullets})
    c.wait_for("document.querySelector('.work-pop-body')?.textContent.includes('[redacted]')", timeout=6)
    red_box = self._pop_box(c)
    self.assertEqual(red_box['text'], cmd0_redacted)
    self.assertLessEqual(abs(red_box['left'] - base['left']), 1.0, (base, red_box))
    self.board_click(c, '.work-pop-copy')
    c.wait_for("document.querySelector('.work-pop-copy')?.classList.contains('is-copied')", timeout=4)

    # Escape closes folded popover cleanly.
    self.board_key(c, 'Escape', 27)
    c.wait_for("document.querySelector('.work-pop').hidden", timeout=4)

    # Unfold -> reopen -> re-fold -> final reply hides live bubble while freezing open folded popover, Copy works, Esc closes & wipes.
    short_bullets = bullets[:2]
    self._put_progress(bot, mid, {'phase': 'working', 'summary': 'Reopen', 'bullets': short_bullets})
    c.wait_for(f"!!document.querySelector({json.dumps(row_sel)})", timeout=6)
    self.board_click(c, row_sel)
    c.wait_for("!document.querySelector('.work-pop').hidden", timeout=5)
    self._put_progress(bot, mid, {'phase': 'working', 'summary': 'Fold again', 'bullets': bullets})
    c.wait_for(f"!document.querySelector({json.dumps(row_sel)})", timeout=6)
    self.assertFalse(c.eval("document.querySelector('.work-pop').hidden"))
    bot.call('POST', f'/api/v1/conversations/{cid}/messages', {'body': 'Final verified reply.', 'reply_to_id': mid})
    c.wait_for(
      f"!document.querySelector({json.dumps(live_sel)}) && document.querySelector('.work-pop')?.classList.contains('is-finished')",
      timeout=8,
    )
    self.assertFalse(c.eval("document.querySelector('.work-pop').hidden"))
    self.assertEqual(c.eval("document.querySelector('.work-pop-finished').textContent"), 'Turn ended')
    self.board_click(c, '.work-pop-copy')
    c.wait_for("document.querySelector('.work-pop-copy')?.classList.contains('is-copied')", timeout=4)
    self.board_key(c, 'Escape', 27)
    c.wait_for("document.querySelector('.work-pop').hidden && document.querySelector('.work-pop-body').textContent === ''", timeout=5)
    self.assertEqual(c.console_problems(), [])

    # Mobile 390x844 parity: open -> live fold -> locked within [0..390, 0..844] -> Close button closes.
    m_prompt = self.board.owner.call('POST', '/api/v1/messages', {'to': bot.pid, 'body': 'Mobile run'})['message']
    m_cid, m_id = m_prompt['conversation_id'], m_prompt['id']
    m_cl = bot.call('POST', '/api/v1/deliveries/claim?wait=0')
    bot.call('POST', f"/api/v1/deliveries/{m_cl['lease_id']}/delivered")
    m_buls = [
      {'tag': 'bash', 'state': 'done', 'text': 'echo mobile_step_0', 'summary': 'Mobile s0', 'full_text': cmd0},
      {'tag': 'git', 'state': 'active', 'text': 'git status', 'summary': 'Mobile s1'},
    ]
    self._put_progress(bot, m_id, {'phase': 'working', 'summary': 'Mobile', 'bullets': m_buls})
    mc = self._page(390, 844)
    mc.eval("window.LyraLifecycle?.setProgressMode?.('detail'); true")
    self.assertTrue(mc.eval("__qa.open('Pop304Bot')"))
    m_row = f'[data-live-for="{m_id}"] .has-full'
    mc.wait_for(f"!!document.querySelector({json.dumps(m_row)}) && !!window.LyraWorkPop", timeout=8)
    self.board_click(mc, m_row)
    mc.wait_for("!document.querySelector('.work-pop').hidden", timeout=5)
    m_base = self._pop_box(mc)
    m_buls[1]['state'] = 'done'
    for k in range(2, 11):
      m_buls.append({'tag': 'git', 'state': 'active' if k == 10 else 'done', 'text': f'git log -{k}', 'summary': f'M {k}'})
    self._put_progress(bot, m_id, {'phase': 'working', 'summary': 'Mobile folded', 'bullets': m_buls})
    mc.wait_for(f"!document.querySelector({json.dumps(m_row)}) && document.querySelector('[data-live-for=\"{m_id}\"] .work-more')?.textContent.includes('earlier steps done')", timeout=8)
    m_fold = self._pop_box(mc)
    self.assertIsNotNone(m_fold)
    self.assertLessEqual(abs(m_fold['left'] - m_base['left']), 1.0, (m_base, m_fold))
    self.assertLessEqual(abs(m_fold['top'] - m_base['top']), 1.0, (m_base, m_fold))
    self.assertGreaterEqual(m_fold['left'], 0, m_fold)
    self.assertLessEqual(m_fold['right'], 390, m_fold)
    self.assertGreaterEqual(m_fold['top'], 0, m_fold)
    self.assertLessEqual(m_fold['bottom'], 844, m_fold)
    self.board_click(mc, '.work-pop button[aria-label="Close"]')
    mc.wait_for("document.querySelector('.work-pop').hidden", timeout=4)
    self.assertEqual(mc.console_problems(), [])

  def test_above_growth_bottom_lock_and_resize_narrow_restore(self):
    bot, _cid, mid = self._seed_bot(handle='t304-above', name='Above304Bot', filler_msgs=12)
    step_tall = '\n'.join(f'echo tall_above_step_line_{i:02d}_value' for i in range(22))
    step_short = '\n'.join(f'echo medium_above_line_{i:02d}' for i in range(9))
    bot.call('PUT', f'/api/v1/messages/{mid}/progress', {
      'phase': 'working', 'summary': 'Above lock check',
      'bullets': [
        {'tag': 'bash', 'state': 'done', 'text': 'echo step_1', 'summary': 'Grouped above', 'full_text': step_tall},
        {'tag': 'bash', 'state': 'active', 'text': 'echo step_2', 'summary': 'Grouped above', 'full_text': step_short},
      ],
    })
    c = self._page(1440, 900)
    c.eval("window.LyraLifecycle?.setProgressMode?.('summary'); true")
    self.assertTrue(c.eval("__qa.open('Above304Bot')"))
    row_sel = f'[data-live-for="{mid}"] .has-full'
    c.wait_for(f"!!document.querySelector({json.dumps(row_sel)}) && !!window.LyraWorkPop", timeout=8)
    if c.eval(f"document.querySelector('[data-live-for=\"{mid}\"] .live-status').getAttribute('data-live-mode')") != 'summary':
      self.board_click(c, f'[data-live-for="{mid}"] .live-mode-toggle')
      c.wait_for(f"document.querySelector('[data-live-for=\"{mid}\"] .live-status').getAttribute('data-live-mode') === 'summary'", timeout=4)
    c.eval("$('messages').scrollTop = $('messages').scrollHeight; true")
    self.board_click(c, row_sel)
    c.wait_for("!document.querySelector('.work-pop').hidden && !document.querySelector('.work-pop-steps').hidden", timeout=5)

    anchor_r = c.eval(f"document.querySelector({json.dumps(row_sel)}).getBoundingClientRect().toJSON()")
    above_1 = self._pop_box(c)
    self.assertLessEqual(above_1['bottom'], anchor_r['top'] + 2, (above_1, anchor_r))

    # Prev switches to much taller step 1 -> bottom edge stays locked and popover grows upward.
    self.board_click(c, '.work-pop button[aria-label="Previous step"]')
    c.wait_for("document.querySelector('.work-pop .work-pop-count')?.textContent.includes('1 / 2')", timeout=4)
    above_2 = self._pop_box(c)
    self.assertGreater(above_2['height'], above_1['height'] + 20, (above_1, above_2))
    self.assertLess(above_2['top'], above_1['top'] - 20, (above_1, above_2))
    self.assertLessEqual(abs(above_2['bottom'] - above_1['bottom']), 1.0, (above_1, above_2))
    self.board_click(c, '.work-pop button[aria-label="Close"]')
    c.wait_for("document.querySelector('.work-pop').hidden", timeout=4)

    # Open .work-pop inside #work-drawer (right-docked -> left > 600), narrow to 640x900, then restore 1440x900.
    c.eval("localStorage.removeItem('lyra_drawer_width_px'); document.documentElement.style.removeProperty('--drawer-width');")
    c.eval(f"openWorkInspector({bot.pid})")
    c.wait_for("document.getElementById('work-drawer')?.open && !!document.querySelector('#work-drawer .has-full')", timeout=8)
    self.board_click(c, '#work-drawer .has-full')
    c.wait_for("!document.querySelector('.work-pop').hidden", timeout=5)
    wide_box = self._pop_box(c)
    self.assertGreater(wide_box['left'], 600, wide_box)
    c.send('Emulation.setDeviceMetricsOverride', {'width': 640, 'height': 900, 'deviceScaleFactor': 1, 'mobile': False})
    c.wait_for("document.querySelector('.work-pop').getBoundingClientRect().right <= 640 && document.querySelector('.work-pop').getBoundingClientRect().left < 400", timeout=5)
    narrow_box = self._pop_box(c)
    self.assertLessEqual(narrow_box['right'], 640, narrow_box)
    self.assertLess(narrow_box['left'], wide_box['left'], (wide_box, narrow_box))
    c.send('Emulation.setDeviceMetricsOverride', {'width': 1440, 'height': 900, 'deviceScaleFactor': 1, 'mobile': False})
    c.wait_for(f"Math.abs(document.querySelector('.work-pop').getBoundingClientRect().left - {wide_box['left']}) <= 1.0", timeout=5)
    restored = self._pop_box(c)
    self.assertLessEqual(abs(restored['left'] - wide_box['left']), 1.0, (wide_box, restored))
    self.assertEqual(c.console_problems(), [])

  def test_board_and_drawer_zoom_pan_live_fold_and_reset(self):
    bot, _cid, mid = self._seed_bot(handle='t304-zoom', name='Zoom304Bot', filler_msgs=4)
    wide_ft = 'export ZOOM_304=1\n' + '\n'.join(f'echo wide_304_segment_{i:02d}_' + 'x' * 90 for i in range(10))
    bullets = [
      {'tag': 'bash', 'state': 'done', 'text': 'export ZOOM_304=1 echo wide_304...', 'summary': 'Run wide cmd', 'full_text': wide_ft},
      {'tag': 'git', 'state': 'active', 'text': 'git status', 'summary': 'Status'},
    ]
    self._put_progress(bot, mid, {'phase': 'working', 'summary': 'Zoom 304', 'bullets': bullets})

    c = self._page(1440, 900)
    c.eval("window.LyraLifecycle?.setProgressMode?.('detail'); localStorage.removeItem('lyra_drawer_width_px'); document.documentElement.style.removeProperty('--drawer-width');")
    self.assertTrue(c.eval("__qa.open('Zoom304Bot')"))
    row_sel = f'[data-live-for="{mid}"] .has-full'
    c.wait_for(f"!!document.querySelector({json.dumps(row_sel)}) && !!window.LyraWorkPop && !!window.LyraViewportZoom", timeout=8)

    # 1. Board .work-pop: open at 1x -> zoom 1x -> >=185% -> 300% -> Space+drag pan -> fold live -> Reset.
    self.board_click(c, row_sel)
    c.wait_for("!document.querySelector('.work-pop').hidden", timeout=5)
    pop_1x = self._pop_box(c)
    self.assertGreaterEqual(pop_1x['offsetW'], 600, pop_1x)

    self._wheel_zoom(c, pop_1x['left'] + 8, pop_1x['top'] + 40, dy=-150, count=2, mod=1)
    c.wait_for("viewportScale() >= 1.85", timeout=6)
    self._wheel_zoom(c, pop_1x['left'] + 8, pop_1x['top'] + 40, dy=-180, count=3, mod=1)
    c.wait_for("viewportScale() === 3 && document.querySelector('.work-pop').style.transform.startsWith('translate(')", timeout=6)

    box_300 = self._pop_box(c)
    self.assertGreaterEqual(box_300['left'], 0, box_300)
    self.assertLessEqual(box_300['right'], 1440, box_300)
    self.assertLessEqual(box_300['bottom'], 900, box_300)
    self.assertTrue(box_300['closeHit'], box_300)

    # Space+drag pan leaves .work-pop open and updates main transform.
    before_t = c.eval("getComputedStyle($('main')).transform")
    _key_ev(c, 'rawKeyDown', ' ', 'Space', 32)
    c.wait_for("document.body.classList.contains('is-viewport-pan-ready')", timeout=3)
    c.send('Input.dispatchMouseEvent', {'type': 'mousePressed', 'x': 120, 'y': 140, 'button': 'left', 'buttons': 1, 'clickCount': 1})
    for step in range(1, 5):
      c.send('Input.dispatchMouseEvent', {'type': 'mouseMoved', 'x': 120 - 14 * step, 'y': 140 - 10 * step, 'button': 'left', 'buttons': 1})
    c.send('Input.dispatchMouseEvent', {'type': 'mouseReleased', 'x': 64, 'y': 100, 'button': 'left', 'buttons': 0, 'clickCount': 1})
    _key_ev(c, 'keyUp', ' ', 'Space', 32)
    c.wait_for("!document.body.classList.contains('is-viewport-pan-ready') && !document.body.classList.contains('is-viewport-panning')", timeout=3)
    self.assertNotEqual(c.eval("getComputedStyle($('main')).transform"), before_t)
    self.assertFalse(c.eval("document.querySelector('.work-pop').hidden"))

    # Fold step 1 while zoomed at 300% -> stays open, in viewport bounds, Close clickable.
    zoom_bullets = [dict(b) for b in bullets]
    zoom_bullets[1]['state'] = 'done'
    for k in range(2, 11):
      zoom_bullets.append({'tag': 'git', 'state': 'active' if k == 10 else 'done', 'text': f'git log -n {k}', 'summary': f'Z {k}'})
    self._put_progress(bot, mid, {'phase': 'working', 'summary': 'Fold while zoomed', 'bullets': zoom_bullets})
    c.wait_for(f"!document.querySelector({json.dumps(row_sel)}) && document.querySelector('[data-live-for=\"{mid}\"] .work-more')?.textContent.includes('earlier steps done')", timeout=8)
    box_fold_300 = self._pop_box(c)
    self.assertIsNotNone(box_fold_300)
    self.assertGreaterEqual(box_fold_300['left'], 0, box_fold_300)
    self.assertLessEqual(box_fold_300['right'], 1440, box_fold_300)
    self.assertLessEqual(box_fold_300['bottom'], 900, box_fold_300)
    self.assertTrue(box_fold_300['closeHit'], box_fold_300)
    self.assertEqual(box_fold_300['text'], wide_ft)

    # Reset back to 100% with folded anchor -> stays open and restores full 1x width & locked coordinates.
    self.board_click(c, '#zoom-hud-reset')
    c.wait_for("viewportScale() === 1 && !document.querySelector('.work-pop').style.transform", timeout=5)
    box_reset = self._pop_box(c)
    self.assertIsNotNone(box_reset)
    self.assertLessEqual(abs(box_reset['offsetW'] - pop_1x['offsetW']), 2, (pop_1x, box_reset))
    self.assertLessEqual(abs(box_reset['left'] - pop_1x['left']), 2.0, (pop_1x, box_reset))
    self.assertLessEqual(abs(box_reset['top'] - pop_1x['top']), 2.0, (pop_1x, box_reset))
    self.board_key(c, 'Escape', 27)
    c.wait_for("document.querySelector('.work-pop').hidden", timeout=4)

    # 2. #work-drawer: open wide step -> zoom 1x -> >=185% -> 300% -> live progress update -> Reset -> Close.
    c.eval(f"openWorkInspector({bot.pid})")
    c.wait_for("document.getElementById('work-drawer')?.open && !!document.querySelector('#work-drawer .has-full')", timeout=8)
    self.board_click(c, '#work-drawer .has-full')
    c.wait_for("!document.querySelector('.work-pop').hidden", timeout=5)
    d_1x = self._pop_box(c)
    self.assertGreaterEqual(d_1x['offsetW'], 600, d_1x)
    self._wheel_zoom(c, d_1x['left'] + 8, d_1x['top'] + 40, dy=-150, count=2, mod=1)
    c.wait_for("viewportScale() >= 1.85", timeout=6)
    self._wheel_zoom(c, d_1x['left'] + 8, d_1x['top'] + 40, dy=-180, count=3, mod=1)
    c.wait_for("viewportScale() === 3 && document.querySelector('.work-pop').style.transform.startsWith('translate(')", timeout=6)
    zoom_bullets.append({'tag': 'git', 'state': 'done', 'text': 'git diff --stat', 'summary': 'Z 11'})
    self._put_progress(bot, mid, {'phase': 'working', 'summary': 'Drawer live update', 'bullets': zoom_bullets})
    c.wait_for("document.querySelector('#work-drawer')?.textContent.includes('git diff --stat')", timeout=6)
    d_300 = self._pop_box(c)
    self.assertIsNotNone(d_300)
    self.assertGreaterEqual(d_300['left'], 0, d_300)
    self.assertLessEqual(d_300['right'], 1440, d_300)
    self.assertLessEqual(d_300['bottom'], 900, d_300)
    self.assertTrue(d_300['closeHit'], d_300)
    self.board_click(c, '#zoom-hud-reset')
    c.wait_for("viewportScale() === 1 && !document.querySelector('.work-pop').style.transform", timeout=5)
    d_reset = self._pop_box(c)
    self.assertLessEqual(abs(d_reset['left'] - d_1x['left']), 2.0, (d_1x, d_reset))
    self.board_click(c, '.work-pop button[aria-label="Close"]')
    c.wait_for("document.querySelector('.work-pop').hidden", timeout=4)
    self.assertEqual(c.console_problems(), [])


if __name__ == '__main__':
  unittest.main()
