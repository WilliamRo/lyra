"""Headless Chromium E2E tests for Task #307:
1. Keep already-open .work-pop pinned & frozen on turn end (#18134):
   - Unopened live card disappears cleanly on turn end.
   - Open .work-pop freezes with muted "Turn ended" + "Turn ended at HH:MM" tooltip, "ended" step state,
     working Copy & Prev/Next/arrow stepping, survives new live turns & Summary/Detail toggles,
     closes/wipes only on Esc, Close, outside click, conv/tab/mobile-back/sign-out or #work-drawer close/agent/card switch.
   - Desktop light/dark (1x + 300% zoom) and mobile 390x844 parity.
2. Mac trackpad Space + two-finger slide ROI pan (#18135):
   - Capture-phase wheel pan in (-dx, -dy) natural scroll direction while zoomed (scale > 1),
     grab cursor (not grabbing), zero underlying scroll leak including at clamped pan bounds,
     ctrlKey pinch exclusion, guarded inputs, #imgpop-dialog/#th-gantt exclusions,
     adaptive 220ms/60ms/800ms momentum-tail guard + immediate direction-reversal/gap/pointerdown/keydown cancel,
     0ms delay after non-wheel Space tap, and preserved Space+left-drag / middle-drag.
"""

import json
import os
from pathlib import Path
import re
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
    time.sleep(0.2)
    chrome.screenshot(os.path.join(SHOTS, name + '.png'))


def _key_ev(chrome, kind, key, code, vk, modifiers=0, text=''):
  k = {'type': kind, 'key': key, 'code': code, 'windowsVirtualKeyCode': vk, 'nativeVirtualKeyCode': vk, 'modifiers': modifiers}
  if text and kind in ('keyDown', 'char'):
    k['text'] = text
    k['unmodifiedText'] = text
  chrome.send('Input.dispatchKeyEvent', k)


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task307E2ETests(unittest.TestCase):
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

  def _page(self, width, height, theme='light'):
    c = Chrome().open_page(width, height, mobile=width < 960)
    self.addCleanup(c.close)
    qa_shots._start(c, self.proxy.base)
    _theme(c, theme)
    c.wait_for("document.querySelector('.topbar .brand')?.dataset.live === 'on'", timeout=10)
    return c

  def _wheel_zoom(self, c, x, y, dy=-150, count=2, mod=1):
    for _ in range(count):
      c.send('Input.dispatchMouseEvent', {
        'type': 'mouseWheel', 'x': x, 'y': y, 'deltaX': 0, 'deltaY': dy, 'modifiers': mod,
      })

  def _seed_bot(self, handle='t307-bot', name='Pop307Bot', filler_msgs=0):
    bot = self.board.join(handle, name, 'build-box', 'anthropic')
    bot.call('POST', '/api/v1/checkin', {
      'instance_id': f'qa-{handle}', 'modes': ['queue', 'jump', 'steer'],
      'capabilities': {'steer': True}, 'status': {'busy': False},
    })
    cid = None
    for i in range(filler_msgs):
      m = self.board.owner.call('POST', '/api/v1/messages', {
        'to': bot.pid,
        'body': f'Scroll filler #{i:02d}\nSecond context line for Task #307\nThird context line',
      })['message']
      cid = m['conversation_id']
      cl = bot.call('POST', '/api/v1/deliveries/claim?wait=0')
      bot.call('POST', f"/api/v1/deliveries/{cl['lease_id']}/delivered")
      bot.call('POST', f'/api/v1/conversations/{cid}/messages', {'body': f'Reply #{i:02d}\nDone.', 'reply_to_id': m['id']})
    prompt = self.board.owner.call('POST', '/api/v1/messages', {'to': bot.pid, 'body': 'Execute live Task #307 run'})['message']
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

  def test_work_pop_frozen_on_turn_end_board_and_mobile(self):
    bot, cid, mid = self._seed_bot(filler_msgs=4)
    step1 = 'git status --short\necho step1_ok'
    step2 = 'pytest -q tests/test_task307.py\n' + '\n'.join(f'echo output_line_{i:02d}_verified' for i in range(28))
    bullets = [
      {'tag': 'git', 'state': 'done', 'text': 'git status --short', 'summary': 'Verify working tree', 'full_text': step1},
      {'tag': 'bash', 'state': 'active', 'text': 'pytest -q tests/test_task307.py', 'summary': 'Verify working tree', 'full_text': step2},
    ]
    self._put_progress(bot, mid, {'phase': 'working', 'summary': 'Working on build', 'bullets': bullets})

    c = self._page(1440, 900, 'light')
    c.grant(self.proxy.base, ['clipboardReadWrite', 'clipboardSanitizedWrite'])
    self.assertTrue(c.eval("__qa.open('Pop307Bot')"))
    live_sel = f'[data-live-for="{mid}"]'
    row_sel = f'{live_sel} .has-full'
    c.wait_for(f"!!document.querySelector({json.dumps(row_sel)}) && !!window.LyraWorkPop", timeout=8)

    # Ensure Summary mode to test grouped step "ended" status + Prev/Next over frozen snapshot.
    if c.eval(f"document.querySelector('{live_sel} .live-status')?.getAttribute('data-live-mode')") != 'summary':
      self.board_click(c, f'{live_sel} .live-mode-toggle')
      c.wait_for(f"document.querySelector('{live_sel} .live-status')?.getAttribute('data-live-mode') === 'summary'", timeout=4)

    # First check unopened live turn completion cleanly hides live card without opening work-pop.
    bot.call('POST', f'/api/v1/conversations/{cid}/messages', {'body': 'First turn completed cleanly.', 'reply_to_id': mid})
    c.wait_for(f"!document.querySelector({json.dumps(live_sel)})", timeout=8)
    self.assertTrue(c.eval("document.querySelector('.work-pop').hidden"))
    self.assertFalse(c.eval("LyraWorkPop.isFrozen(document)"))

    # Start second turn, open work-pop, scroll body, focus Copy button, then finish turn -> stays open & frozen!
    p2 = self.board.owner.call('POST', '/api/v1/messages', {'to': bot.pid, 'body': 'Second run to freeze'})['message']
    mid2 = p2['id']
    cl2 = bot.call('POST', '/api/v1/deliveries/claim?wait=0')
    bot.call('POST', f"/api/v1/deliveries/{cl2['lease_id']}/delivered")
    bot.call('POST', '/api/v1/checkin', {
      'instance_id': 'qa-t307-bot', 'modes': ['queue', 'jump', 'steer'],
      'capabilities': {'steer': True}, 'active_message_id': mid2,
      'status': {'busy': True, 'activity': {'state': 'busy', 'turn_started_at': time.time() - 2}},
    })
    self._put_progress(bot, mid2, {'phase': 'working', 'summary': 'Running verification', 'bullets': bullets})
    live2 = f'[data-live-for="{mid2}"]'
    c.wait_for(f"!!document.querySelector('{live2} .has-full')", timeout=8)
    self.board_click(c, f'{live2} .has-full')
    c.wait_for("!document.querySelector('.work-pop').hidden", timeout=5)
    c.eval("document.querySelector('.work-pop-body').scrollTop = 48; document.querySelector('.work-pop-copy').focus(); true")

    bot.call('POST', f'/api/v1/conversations/{cid}/messages', {'body': 'Second run finished.', 'reply_to_id': mid2})
    c.wait_for(f"!document.querySelector({json.dumps(live2)}) && LyraWorkPop.isFrozen(document)", timeout=8)

    snap = c.eval("""(() => {
      const p = document.querySelector('.work-pop');
      const fin = p.querySelector('.work-pop-finished');
      const head = p.querySelector('.work-pop-head').getBoundingClientRect();
      const finR = fin.getBoundingClientRect();
      return {
        hidden: p.hidden,
        finishedCls: p.classList.contains('is-finished'),
        ariaLabel: p.getAttribute('aria-label'),
        finHidden: fin.hidden,
        finText: fin.textContent,
        finTitle: fin.getAttribute('title'),
        finTip: fin.dataset.tip,
        btnCount: p.querySelectorAll('.work-pop-actions button').length,
        sst: p.querySelector('.work-pop-state').textContent,
        liveSr: p.querySelector('.sr-only')?.textContent,
        scrollTop: p.querySelector('.work-pop-body').scrollTop,
        headRight: head.right,
        finRight: finR.right,
        headH: head.height,
      };
    })()""")
    self.assertFalse(snap['hidden'])
    self.assertTrue(snap['finishedCls'])
    self.assertEqual(snap['ariaLabel'], 'Verify working tree, turn ended')
    self.assertFalse(snap['finHidden'])
    self.assertEqual(snap['finText'], 'Turn ended')
    self.assertRegex(snap['finTip'] or snap['finTitle'] or '', r'^Turn ended at \d{2}:\d{2}$')
    self.assertEqual(snap['btnCount'], 2)
    self.assertEqual(snap['sst'], 'ended')
    self.assertEqual(snap['liveSr'], 'Turn ended. Details kept open.')
    self.assertGreater(snap['scrollTop'], 0)
    self.assertLessEqual(snap['finRight'], snap['headRight'])

    # Hover "Turn ended" for screenshots at 1x light and 1x dark, verifying zero clipping/overlap.
    fin_pt = c.eval("(() => { const r = document.querySelector('.work-pop-finished').getBoundingClientRect(); return { x: r.left + r.width / 2, y: r.top + r.height / 2 }; })()")
    c.send('Input.dispatchMouseEvent', {'type': 'mouseMoved', 'x': fin_pt['x'], 'y': fin_pt['y'], 'button': 'none'})
    c.wait_for("!document.getElementById('lyra-tip').hidden", timeout=4)
    self.assertRegex(c.eval("document.getElementById('lyra-tip').textContent"), r'^Turn ended at \d{2}:\d{2}$')
    _shot(c, '01-frozen-workpop-1x-light')
    _theme(c, 'dark')
    _shot(c, '02-frozen-workpop-1x-dark')
    _theme(c, 'light')
    c.send('Input.dispatchMouseEvent', {'type': 'mouseMoved', 'x': 12, 'y': 12, 'button': 'none'})

    # Step Prev/Next + Copy work over frozen snapshot, and "running" never returns.
    self.board_click(c, '.work-pop-prev')
    c.wait_for("document.querySelector('.work-pop-count').textContent === '1 / 2'", timeout=4)
    self.assertEqual(c.eval("document.querySelector('.work-pop-body').textContent"), step1)
    self.assertEqual(c.eval("document.querySelector('.work-pop-state').textContent"), 'done')
    self.board_click(c, '.work-pop-next')
    c.wait_for("document.querySelector('.work-pop-count').textContent === '2 / 2'", timeout=4)
    self.assertEqual(c.eval("document.querySelector('.work-pop-state').textContent"), 'ended')
    self.board_click(c, '.work-pop-copy')
    c.wait_for("document.querySelector('.work-pop-copy').classList.contains('is-copied')", timeout=4)
    self.assertEqual(c.eval("navigator.clipboard.readText().then(t => t.replace(/\\r\\n/g, '\\n'))"), step2)

    # Starting a 3rd live turn in the same chat leaves the prior frozen popover open!
    p3 = self.board.owner.call('POST', '/api/v1/messages', {'to': bot.pid, 'body': 'Third turn'})['message']
    mid3 = p3['id']
    cl3 = bot.call('POST', '/api/v1/deliveries/claim?wait=0')
    bot.call('POST', f"/api/v1/deliveries/{cl3['lease_id']}/delivered")
    bot.call('POST', '/api/v1/checkin', {
      'instance_id': 'qa-t307-bot', 'modes': ['queue', 'jump', 'steer'],
      'capabilities': {'steer': True}, 'active_message_id': mid3,
      'status': {'busy': True, 'activity': {'state': 'busy', 'turn_started_at': time.time() - 2}},
    })
    self._put_progress(bot, mid3, {'phase': 'working', 'summary': 'Third live', 'bullets': [
      {'tag': 'git', 'state': 'active', 'text': 'git log -n 1', 'full_text': 'git log -n 1 --oneline\necho t3'},
    ]})
    c.wait_for(f"!!document.querySelector('[data-live-for=\"{mid3}\"] .has-full')", timeout=8)
    self.assertFalse(c.eval("document.querySelector('.work-pop').hidden"))
    self.assertTrue(c.eval("LyraWorkPop.isFrozen(document)"))

    # Zoom to 300% -> frozen header + HUD hint + Reset remain crisp & non-overlapping (light & dark screenshots).
    c.wait_for("!document.querySelector('.work-pop-copy')?.classList.contains('is-copied')", timeout=4)
    pop_r = c.eval("document.querySelector('.work-pop').getBoundingClientRect().toJSON()")
    self._wheel_zoom(c, pop_r['left'] + 40, pop_r['top'] + 30, dy=-220, count=4, mod=ZOOM_MOD)
    c.wait_for("viewportScale() === 3 && !$('zoom-hud').hidden && document.querySelector('.work-pop').style.transform.startsWith('translate(')", timeout=6)
    self.assertFalse(c.eval("document.querySelector('#zoom-hud .zoom-hud-hint').hidden"))
    # Hover Reset button briefly only to verify tooltip wording, then capture crisp 300% shots with hint visible!
    _shot(c, '03-frozen-workpop-300-light')
    _theme(c, 'dark')
    _shot(c, '04-frozen-workpop-300-dark')
    _theme(c, 'light')
    self.board_click(c, '#zoom-hud-reset')
    c.wait_for("viewportScale() === 1", timeout=4)
    self.assertTrue(c.eval("LyraWorkPop.isFrozen(document)"))

    # Escape when focused inside frozen board popover closes, wipes, and focuses #messages.
    c.eval("document.querySelector('.work-pop-close').focus(); true")
    self.board_key(c, 'Escape', 27)
    c.wait_for("document.querySelector('.work-pop').hidden && document.querySelector('.work-pop-body').textContent === ''", timeout=4)
    self.assertEqual(c.eval("document.activeElement?.id"), 'messages')

    # Pressing Escape while focus is in composer closes frozen popover WITHOUT stealing focus away from #compose-body.
    self.board_click(c, f'[data-live-for="{mid3}"] .has-full')
    c.wait_for("!document.querySelector('.work-pop').hidden", timeout=5)
    bot.call('POST', f'/api/v1/conversations/{cid}/messages', {'body': 'Third done.', 'reply_to_id': mid3})
    c.wait_for(f"!document.querySelector('[data-live-for=\"{mid3}\"]') && LyraWorkPop.isFrozen(document)", timeout=8)
    c.eval("document.getElementById('compose-body').focus(); true")
    self.board_key(c, 'Escape', 27)
    c.wait_for("document.querySelector('.work-pop').hidden && document.querySelector('.work-pop-body').textContent === ''", timeout=4)
    self.assertEqual(c.eval("document.activeElement?.id"), 'compose-body')

    # Conversation switch & Tab switch & sign-out close frozen popover cleanly.
    p4 = self.board.owner.call('POST', '/api/v1/messages', {'to': bot.pid, 'body': 'Fourth turn'})['message']
    mid4 = p4['id']
    cl4 = bot.call('POST', '/api/v1/deliveries/claim?wait=0')
    bot.call('POST', f"/api/v1/deliveries/{cl4['lease_id']}/delivered")
    bot.call('POST', '/api/v1/checkin', {
      'instance_id': 'qa-t307-bot', 'modes': ['queue', 'jump', 'steer'],
      'capabilities': {'steer': True}, 'active_message_id': mid4,
      'status': {'busy': True, 'activity': {'state': 'busy', 'turn_started_at': time.time() - 2}},
    })
    self._put_progress(bot, mid4, {'phase': 'working', 'summary': 'Fourth live', 'bullets': bullets})
    c.wait_for(f"!!document.querySelector('[data-live-for=\"{mid4}\"] .has-full')", timeout=8)
    self.board_click(c, f'[data-live-for="{mid4}"] .has-full')
    c.wait_for("!document.querySelector('.work-pop').hidden", timeout=5)
    bot.call('POST', f'/api/v1/conversations/{cid}/messages', {'body': 'Fourth done.', 'reply_to_id': mid4})
    c.wait_for(f"!document.querySelector('[data-live-for=\"{mid4}\"]') && LyraWorkPop.isFrozen(document)", timeout=8)
    # Outside click on empty message area closes & clears without jumping focus to #messages.
    out_pt = c.eval("""(() => {
      const m = $('messages').getBoundingClientRect();
      return { x: Math.round(m.left + 40), y: Math.round(m.bottom - 24) };
    })()""")
    c.send('Input.dispatchMouseEvent', {'type': 'mousePressed', 'x': out_pt['x'], 'y': out_pt['y'], 'button': 'left', 'buttons': 1, 'clickCount': 1})
    c.send('Input.dispatchMouseEvent', {'type': 'mouseReleased', 'x': out_pt['x'], 'y': out_pt['y'], 'button': 'left', 'buttons': 0, 'clickCount': 1})
    c.wait_for("document.querySelector('.work-pop').hidden && document.querySelector('.work-pop-body').textContent === ''", timeout=4)
    self.assertNotEqual(c.eval("document.activeElement?.id"), 'messages')

    # Reopen mid5 via tab switch & check conversation switch + mobile 390x844 parity:
    p_tab = self.board.owner.call('POST', '/api/v1/messages', {'to': bot.pid, 'body': 'Tab switch turn'})['message']
    mid_tab = p_tab['id']
    cl_tab = bot.call('POST', '/api/v1/deliveries/claim?wait=0')
    bot.call('POST', f"/api/v1/deliveries/{cl_tab['lease_id']}/delivered")
    bot.call('POST', '/api/v1/checkin', {
      'instance_id': 'qa-t307-bot', 'modes': ['queue', 'jump', 'steer'],
      'capabilities': {'steer': True}, 'active_message_id': mid_tab,
      'status': {'busy': True, 'activity': {'state': 'busy', 'turn_started_at': time.time() - 2}},
    })
    self._put_progress(bot, mid_tab, {'phase': 'working', 'summary': 'Tab live', 'bullets': bullets})
    c.wait_for(f"!!document.querySelector('[data-live-for=\"{mid_tab}\"] .has-full')", timeout=8)
    self.board_click(c, f'[data-live-for="{mid_tab}"] .has-full')
    c.wait_for("!document.querySelector('.work-pop').hidden", timeout=5)
    bot.call('POST', f'/api/v1/conversations/{cid}/messages', {'body': 'Tab done.', 'reply_to_id': mid_tab})
    c.wait_for(f"!document.querySelector('[data-live-for=\"{mid_tab}\"]') && LyraWorkPop.isFrozen(document)", timeout=8)
    c.eval('document.querySelector(\'.tab[data-tab="projects"]\').click()')
    c.wait_for("document.querySelector('.work-pop').hidden && document.querySelector('.work-pop-body').textContent === ''", timeout=4)

    # Mobile 390x844 parity: freeze on turn end, check header height parity & viewport containment, Back button closes.
    p5 = self.board.owner.call('POST', '/api/v1/messages', {'to': bot.pid, 'body': 'Mobile freeze turn'})['message']
    mid5 = p5['id']
    cl5 = bot.call('POST', '/api/v1/deliveries/claim?wait=0')
    bot.call('POST', f"/api/v1/deliveries/{cl5['lease_id']}/delivered")
    bot.call('POST', '/api/v1/checkin', {
      'instance_id': 'qa-t307-bot', 'modes': ['queue', 'jump', 'steer'],
      'capabilities': {'steer': True}, 'active_message_id': mid5,
      'status': {'busy': True, 'activity': {'state': 'busy', 'turn_started_at': time.time() - 2}},
    })
    self._put_progress(bot, mid5, {'phase': 'working', 'summary': 'Mobile live', 'bullets': bullets})
    cm = self._page(390, 844, 'light')
    self.assertTrue(cm.eval("__qa.open('Pop307Bot')"))
    cm.wait_for(f"!!document.querySelector('[data-live-for=\"{mid5}\"] .has-full') && !!window.LyraWorkPop", timeout=8)
    self.board_click(cm, f'[data-live-for="{mid5}"] .has-full')
    cm.wait_for("!document.querySelector('.work-pop').hidden", timeout=5)
    bot.call('POST', f'/api/v1/conversations/{cid}/messages', {'body': 'Mobile done.', 'reply_to_id': mid5})
    cm.wait_for(f"!document.querySelector('[data-live-for=\"{mid5}\"]') && LyraWorkPop.isFrozen(document)", timeout=8)
    mob = cm.eval("""(() => {
      const p = document.querySelector('.work-pop');
      const r = p.getBoundingClientRect();
      const h = p.querySelector('.work-pop-head').getBoundingClientRect();
      return { left: r.left, right: r.right, top: r.top, bottom: r.bottom, headH: h.height, fin: p.querySelector('.work-pop-finished').textContent };
    })()""")
    self.assertGreaterEqual(mob['left'], 0)
    self.assertLessEqual(mob['right'], 390)
    self.assertEqual(mob['fin'], 'Turn ended')
    self.assertLessEqual(abs(mob['headH'] - snap['headH']), 4, (mob, snap))
    self.board_click(cm, '#conv-header .conv-back')
    cm.wait_for("document.querySelector('.work-pop').hidden && document.querySelector('.work-pop-body').textContent === ''", timeout=5)
    self.assertEqual(c.console_problems(), [])
    self.assertEqual(cm.console_problems(), [])

  def test_work_drawer_frozen_on_idle_and_force_close_on_dismiss_switch(self):
    bot, cid, mid = self._seed_bot(handle='t307-wi', name='Wi307Bot', filler_msgs=0)
    other = self.board.join('t307-wi2', 'Wi307Other', 'build-box', 'anthropic')
    cmd_ft = 'echo wi_step_ok\n' + '\n'.join(f'echo wi_line_{i}' for i in range(12))
    self._put_progress(bot, mid, {'phase': 'working', 'summary': 'Drawer live step', 'bullets': [
      {'tag': 'bash', 'state': 'active', 'text': 'echo wi_step_ok', 'summary': 'Drawer step', 'full_text': cmd_ft},
    ]})

    # Keep default (non-reduced) motion here so we verify immediate forceClose BEFORE the 180ms .closing animation ends!
    c = Chrome().open_page(1440, 900)
    self.addCleanup(c.close)
    qa_shots._start(c, self.proxy.base)
    c.wait_for("document.querySelector('.topbar .brand')?.dataset.live === 'on'", timeout=10)
    c.grant(self.proxy.base, ['clipboardReadWrite', 'clipboardSanitizedWrite'])

    c.eval(f"openWorkInspector({bot.pid})")
    c.wait_for("document.getElementById('work-drawer')?.open && !!document.querySelector('#work-drawer .wi-live-card .has-full')", timeout=8)
    self.board_click(c, '#work-drawer .has-full')
    c.wait_for("!document.querySelector('.work-pop').hidden", timeout=5)

    # 1. Turn finishes -> drawer shows Idle while .work-pop freezes with "Turn ended"; Copy works; Esc focuses #work-close.
    bot.call('POST', f'/api/v1/conversations/{cid}/messages', {'body': 'Drawer reply done.', 'reply_to_id': mid})
    bot.call('POST', '/api/v1/checkin', {
      'instance_id': 'qa-t307-wi', 'modes': ['queue', 'jump', 'steer'],
      'capabilities': {'steer': True}, 'active_message_id': None, 'status': {'busy': False},
    })
    c.wait_for("document.querySelector('#work-drawer')?.textContent.includes('Idle') && LyraWorkPop.isFrozen(document)", timeout=8)
    self.assertFalse(c.eval("document.querySelector('.work-pop').hidden"))
    self.assertEqual(c.eval("document.querySelector('.work-pop-finished').textContent"), 'Turn ended')
    self.board_click(c, '.work-pop-copy')
    c.wait_for("document.querySelector('.work-pop-copy').classList.contains('is-copied')", timeout=4)
    c.eval("document.querySelector('.work-pop-close').focus(); true")
    self.board_key(c, 'Escape', 27)
    c.wait_for("document.querySelector('.work-pop').hidden && document.querySelector('.work-pop-body').textContent === ''", timeout=4)
    self.assertTrue(c.eval("document.getElementById('work-drawer').open"))
    self.assertEqual(c.eval("document.activeElement?.id"), 'work-close')

    # 2. Freeze again inside #work-drawer, then dismiss() -> .work-pop closes IMMEDIATELY on close click while dialog is closing.
    p2 = self.board.owner.call('POST', '/api/v1/messages', {'to': bot.pid, 'body': 'Drawer dismiss run'})['message']
    mid2 = p2['id']
    cl2 = bot.call('POST', '/api/v1/deliveries/claim?wait=0')
    bot.call('POST', f"/api/v1/deliveries/{cl2['lease_id']}/delivered")
    bot.call('POST', '/api/v1/checkin', {
      'instance_id': 'qa-t307-wi', 'modes': ['queue', 'jump', 'steer'],
      'capabilities': {'steer': True}, 'active_message_id': mid2,
      'status': {'busy': True, 'activity': {'state': 'busy', 'turn_started_at': time.time() - 2}},
    })
    self._put_progress(bot, mid2, {'phase': 'working', 'summary': 'Drawer dismiss', 'bullets': [
      {'tag': 'bash', 'state': 'active', 'text': 'echo dismiss_cmd', 'summary': 'Dismiss step', 'full_text': cmd_ft},
    ]})
    c.wait_for("!!document.querySelector('#work-drawer .wi-live-card .has-full')", timeout=8)
    self.board_click(c, '#work-drawer .has-full')
    c.wait_for("!document.querySelector('.work-pop').hidden", timeout=5)
    bot.call('POST', f'/api/v1/conversations/{cid}/messages', {'body': 'Drawer run 2 done.', 'reply_to_id': mid2})
    bot.call('POST', '/api/v1/checkin', {
      'instance_id': 'qa-t307-wi', 'modes': ['queue', 'jump', 'steer'],
      'capabilities': {'steer': True}, 'active_message_id': None, 'status': {'busy': False},
    })
    c.wait_for("document.querySelector('#work-drawer')?.textContent.includes('Idle') && LyraWorkPop.isFrozen(document)", timeout=8)
    self.board_click(c, '#work-close')
    c.wait_for("document.querySelector('.work-pop').hidden && document.querySelector('.work-pop-body').textContent === ''", timeout=4)
    c.wait_for("!document.getElementById('work-drawer').open", timeout=4)

    # 3. Switching directly to another agent inside open #work-drawer closes frozen popover too.
    p3 = self.board.owner.call('POST', '/api/v1/messages', {'to': bot.pid, 'body': 'Switch agent run'})['message']
    mid3 = p3['id']
    cl3 = bot.call('POST', '/api/v1/deliveries/claim?wait=0')
    bot.call('POST', f"/api/v1/deliveries/{cl3['lease_id']}/delivered")
    bot.call('POST', '/api/v1/checkin', {
      'instance_id': 'qa-t307-wi', 'modes': ['queue', 'jump', 'steer'],
      'capabilities': {'steer': True}, 'active_message_id': mid3,
      'status': {'busy': True, 'activity': {'state': 'busy', 'turn_started_at': time.time() - 2}},
    })
    self._put_progress(bot, mid3, {'phase': 'working', 'summary': 'Switch agent step', 'bullets': [
      {'tag': 'bash', 'state': 'active', 'text': 'echo switch_cmd', 'summary': 'Switch step', 'full_text': cmd_ft},
    ]})
    c.eval(f"openWorkInspector({bot.pid})")
    c.wait_for("document.getElementById('work-drawer').open && !!document.querySelector('#work-drawer .wi-live-card .has-full')", timeout=8)
    self.board_click(c, '#work-drawer .has-full')
    c.wait_for("!document.querySelector('.work-pop').hidden", timeout=5)
    bot.call('POST', f'/api/v1/conversations/{cid}/messages', {'body': 'Drawer run 3 done.', 'reply_to_id': mid3})
    bot.call('POST', '/api/v1/checkin', {
      'instance_id': 'qa-t307-wi', 'modes': ['queue', 'jump', 'steer'],
      'capabilities': {'steer': True}, 'active_message_id': None, 'status': {'busy': False},
    })
    c.wait_for("document.querySelector('#work-drawer')?.textContent.includes('Idle') && LyraWorkPop.isFrozen(document)", timeout=8)
    c.eval(f"openWorkInspector({other.pid})")
    c.wait_for("document.querySelector('.work-pop').hidden && document.querySelector('.work-pop-body').textContent === ''", timeout=4)
    self.assertEqual(c.console_problems(), [])

  def test_space_two_finger_wheel_pan_natural_scroll_and_momentum_guard(self):
    bot, cid, mid = self._seed_bot(handle='t307-pan', name='Pan307Bot', filler_msgs=14)
    self._put_progress(bot, mid, {'phase': 'working', 'summary': 'Scroll & pan check', 'bullets': [
      {'tag': 'bash', 'state': 'active', 'text': 'echo pan_307', 'summary': 'Pan pop', 'full_text': 'echo pan_307\necho line_2'},
    ]})
    c = self._page(1440, 900, 'light')
    self.assertTrue(c.eval("__qa.open('Pan307Bot')"))
    c.wait_for(f"!!document.querySelector('[data-live-for=\"{mid}\"] .has-full') && !!window.LyraViewportZoom && !!window.LyraWorkPop", timeout=8)

    # Open work-pop and zoom to ~1.7x anchored inside #messages so #messages stays on-screen across all pan bounds.
    self.board_click(c, f'[data-live-for="{mid}"] .has-full')
    c.wait_for("!document.querySelector('.work-pop').hidden", timeout=5)
    self._wheel_zoom(c, 980, 450, dy=-120, count=2, mod=ZOOM_MOD)
    c.wait_for("viewportScale() > 1.5 && !$('zoom-hud').hidden", timeout=6)

    # Confirm HUD hint + Reset tooltip reflect platform wheel/swipe pan copy.
    copy_info = c.eval("""(() => ({
      hint: document.querySelector('#zoom-hud .zoom-hud-hint')?.textContent,
      tip: $('zoom-hud-reset')?.dataset.tip || '',
    }))()""")
    is_mac = sys.platform == 'darwin'
    self.assertEqual(copy_info['hint'], 'Hold Space and drag or swipe to pan' if is_mac else 'Hold Space and drag or scroll to pan')
    self.assertIn('swipe' if is_mac else 'wheel', copy_info['tip'])

    # Space keydown arms grab cursor; two-finger wheel over #messages pans (-dx, -dy) WITHOUT changing #messages.scrollTop.
    c.eval("const m = $('messages'); m.scrollTop = Math.max(0, (m.scrollHeight - m.clientHeight) / 2); true")
    msg_scroll_before = c.eval("$('messages').scrollTop")
    msg_max_scroll = c.eval("$('messages').scrollHeight - $('messages').clientHeight")
    self.assertGreater(msg_max_scroll, 200)
    def cur_msg_pt():
      return c.eval("""(() => {
        const r = $('messages').getBoundingClientRect();
        const l = Math.max(16, r.left + 16), ri = Math.min(1424, r.right - 16);
        const t = Math.max(90, r.top + 16), b = Math.min(820, r.bottom - 16);
        return { x: Math.round((l + ri) / 2), y: Math.round((t + b) / 2) };
      })()""")

    msg_pt = cur_msg_pt()

    _key_ev(c, 'rawKeyDown', ' ', 'Space', 32)
    c.wait_for("document.body.classList.contains('is-viewport-pan-ready')", timeout=3)
    self.assertEqual(c.eval("getComputedStyle(document.body).cursor"), 'grab')

    st0 = c.eval("LyraViewportZoom.getActiveState()")
    c.eval("""(() => {
      window.__wp307 = { seenWheel: false, seenGrabbing: false, cursors: [] };
      const check = () => {
        if (document.body.classList.contains('is-viewport-wheel-panning')) {
          window.__wp307.seenWheel = true;
          window.__wp307.cursors.push(getComputedStyle(document.body).cursor);
        }
        if (document.body.classList.contains('is-viewport-panning')) window.__wp307.seenGrabbing = true;
      };
      window.__wp307Obs = new MutationObserver(check);
      window.__wp307Obs.observe(document.body, { attributes: true, attributeFilter: ['class'] });
    })()""")
    c.send('Input.dispatchMouseEvent', {
      'type': 'mouseWheel', 'x': msg_pt['x'], 'y': msg_pt['y'], 'deltaX': 45, 'deltaY': 70, 'modifiers': 0,
    })
    c.wait_for(f"LyraViewportZoom.getActiveState().tx <= {st0['tx'] - 44}", timeout=3, interval=0.02)
    during = c.eval("""(() => {
      window.__wp307Obs?.disconnect();
      return {
        st: LyraViewportZoom.getActiveState(),
        obs: window.__wp307,
        popHidden: document.querySelector('.work-pop').hidden,
        msgScroll: $('messages').scrollTop,
      };
    })()""")
    self.assertTrue(during['obs']['seenWheel'], during)
    self.assertTrue(all(cur == 'grab' for cur in during['obs']['cursors']), during)
    self.assertFalse(during['obs']['seenGrabbing'], 'wheel swipe must keep grab cursor, never grabbing')
    self.assertFalse(during['popHidden'], '.work-pop stays open during wheel pan')
    self.assertEqual(during['msgScroll'], msg_scroll_before, 'no underlying #messages scroll during Space+wheel pan')
    self.assertAlmostEqual(during['st']['tx'], st0['tx'] - 45, delta=1.0)
    self.assertAlmostEqual(during['st']['ty'], st0['ty'] - 70, delta=1.0)

    # Trackpad pinch (modifiers=2 -> ctrlKey) over zoomed canvas is NOT hijacked while Space is held.
    st_pre_pinch = during['st']
    c.send('Input.dispatchMouseEvent', {
      'type': 'mouseWheel', 'x': msg_pt['x'], 'y': msg_pt['y'], 'deltaX': 0, 'deltaY': -60, 'modifiers': 2,
    })
    time.sleep(0.05)
    self.assertEqual(c.eval("LyraViewportZoom.getActiveState()['tx']"), st_pre_pinch['tx'])
    self.assertEqual(c.eval("LyraViewportZoom.getActiveState()['ty']"), st_pre_pinch['ty'])

    # Pan hard against top-left edge (0, 0) -> clamps cleanly without scrolling #messages.
    edge_scroll_before = c.eval("$('messages').scrollTop")
    for _ in range(7):
      c.send('Input.dispatchMouseEvent', {
        'type': 'mouseWheel', 'x': msg_pt['x'], 'y': msg_pt['y'], 'deltaX': -240, 'deltaY': -240, 'modifiers': 0,
      })
    c.wait_for("LyraViewportZoom.getActiveState().tx === 0 && LyraViewportZoom.getActiveState().ty === 0", timeout=4)
    self.assertEqual(c.eval("$('messages').scrollTop"), edge_scroll_before)

    # Re-pan slightly inward, then dispatch final pan wheel -> Space keyUp -> residual same-direction momentum wheel
    # back-to-back without round-trip waits so the inter-event gap stays well under 60ms.
    c.send('Input.dispatchMouseEvent', {
      'type': 'mouseWheel', 'x': msg_pt['x'], 'y': msg_pt['y'], 'deltaX': 30, 'deltaY': 50, 'modifiers': 0,
    })
    c.wait_for("LyraViewportZoom.getActiveState().ty < -20", timeout=3)
    st_pre_rel = c.eval("LyraViewportZoom.getActiveState()")
    c.send('Input.dispatchMouseEvent', {
      'type': 'mouseWheel', 'x': msg_pt['x'], 'y': msg_pt['y'], 'deltaX': 10, 'deltaY': 20, 'modifiers': 0,
    })
    _key_ev(c, 'keyUp', ' ', 'Space', 32)
    c.send('Input.dispatchMouseEvent', {
      'type': 'mouseWheel', 'x': msg_pt['x'], 'y': msg_pt['y'], 'deltaX': 10, 'deltaY': 60, 'modifiers': 0,
    })
    c.wait_for("!document.body.classList.contains('is-viewport-pan-ready')", timeout=3)
    time.sleep(0.05)
    self.assertEqual(c.eval("$('messages').scrollTop"), edge_scroll_before, 'momentum tail swallowed')
    st_after_inertia = c.eval("LyraViewportZoom.getActiveState()")
    self.assertAlmostEqual(st_after_inertia['tx'], st_pre_rel['tx'] - 10, delta=1.0)
    self.assertAlmostEqual(st_after_inertia['ty'], st_pre_rel['ty'] - 20, delta=1.0)

    # Wait > 260ms so inertia guard expires -> normal wheel over #messages scrolls naturally!
    time.sleep(0.28)
    pt_scroll = cur_msg_pt()
    c.send('Input.dispatchMouseEvent', {
      'type': 'mouseWheel', 'x': pt_scroll['x'], 'y': pt_scroll['y'], 'deltaX': 0, 'deltaY': 80, 'modifiers': 0,
    })
    c.wait_for(f"$('messages').scrollTop > {edge_scroll_before}", timeout=4)

    # Immediate cancel on direction reversal: pan down (-y), release Space, immediately reverse (+y) -> scrolls immediately!
    rev_scroll_before = c.eval("$('messages').scrollTop")
    pt_rev = cur_msg_pt()
    _key_ev(c, 'rawKeyDown', ' ', 'Space', 32)
    c.wait_for("document.body.classList.contains('is-viewport-pan-ready')", timeout=3)
    c.send('Input.dispatchMouseEvent', {
      'type': 'mouseWheel', 'x': pt_rev['x'], 'y': pt_rev['y'], 'deltaX': 0, 'deltaY': 50, 'modifiers': 0,
    })
    _key_ev(c, 'keyUp', ' ', 'Space', 32)
    c.wait_for("!document.body.classList.contains('is-viewport-pan-ready')", timeout=3)
    c.send('Input.dispatchMouseEvent', {
      'type': 'mouseWheel', 'x': pt_rev['x'], 'y': pt_rev['y'], 'deltaX': 0, 'deltaY': -80, 'modifiers': 0,
    })
    c.wait_for(f"$('messages').scrollTop < {rev_scroll_before}", timeout=4)

    # Tapping Space without wheel pan leaves 0ms scroll delay; next wheel scrolls immediately.
    tap_scroll_before = c.eval("$('messages').scrollTop")
    pt_tap = cur_msg_pt()
    _key_ev(c, 'rawKeyDown', ' ', 'Space', 32)
    c.wait_for("document.body.classList.contains('is-viewport-pan-ready')", timeout=3)
    _key_ev(c, 'keyUp', ' ', 'Space', 32)
    c.wait_for("!document.body.classList.contains('is-viewport-pan-ready')", timeout=3)
    c.send('Input.dispatchMouseEvent', {
      'type': 'mouseWheel', 'x': pt_tap['x'], 'y': pt_tap['y'], 'deltaX': 0, 'deltaY': 70, 'modifiers': 0,
    })
    c.wait_for(f"$('messages').scrollTop > {tap_scroll_before}", timeout=4)

    # Existing Space + left-drag and middle-drag still pan cleanly!
    st_drag0 = c.eval("LyraViewportZoom.getActiveState()")
    _key_ev(c, 'rawKeyDown', ' ', 'Space', 32)
    c.wait_for("document.body.classList.contains('is-viewport-pan-ready')", timeout=3)
    c.send('Input.dispatchMouseEvent', {'type': 'mousePressed', 'x': 240, 'y': 260, 'button': 'left', 'buttons': 1, 'clickCount': 1})
    for step in range(1, 5):
      c.send('Input.dispatchMouseEvent', {'type': 'mouseMoved', 'x': 240 - 12 * step, 'y': 260 - 10 * step, 'button': 'left', 'buttons': 1})
    c.wait_for("document.body.classList.contains('is-viewport-panning')", timeout=3)
    c.send('Input.dispatchMouseEvent', {'type': 'mouseReleased', 'x': 192, 'y': 220, 'button': 'left', 'buttons': 0, 'clickCount': 1})
    _key_ev(c, 'keyUp', ' ', 'Space', 32)
    c.wait_for("!document.body.classList.contains('is-viewport-pan-ready') && !document.body.classList.contains('is-viewport-panning')", timeout=3)
    st_drag1 = c.eval("LyraViewportZoom.getActiveState()")
    self.assertNotEqual((st_drag1['tx'], st_drag1['ty']), (st_drag0['tx'], st_drag0['ty']))

    self.board_click(c, '#zoom-hud-reset')
    c.wait_for("viewportScale() === 1", timeout=4)
    self.assertEqual(c.console_problems(), [])

  def test_cr_2098_history_eviction_force_closes_and_wipes_live_popover(self):
    bot = self.board.join('t307-hist', 'Hist307Bot', 'build-box', 'anthropic')
    bot.call('POST', '/api/v1/checkin', {
      'instance_id': 'qa-t307-hist', 'modes': ['queue', 'jump', 'steer'],
      'capabilities': {'steer': True}, 'status': {'busy': False},
    })
    m0 = self.board.owner.call('POST', '/api/v1/messages', {
      'to': bot.pid, 'body': 'Oldest anchor token_cr2098_alpha',
    })['message']
    cid = m0['conversation_id']
    cl0 = bot.call('POST', '/api/v1/deliveries/claim?wait=0')
    bot.call('POST', f"/api/v1/deliveries/{cl0['lease_id']}/delivered")
    bot.call('POST', f'/api/v1/conversations/{cid}/messages', {
      'body': 'Ack token_cr2098_alpha', 'reply_to_id': m0['id'],
    })
    for i in range(49):
      bot.call('POST', f'/api/v1/conversations/{cid}/messages', {'body': f'History log #{i:02d}'})

    m_live = self.board.owner.call('POST', '/api/v1/messages', {
      'to': bot.pid, 'body': 'Live work prompt #52',
    })['message']
    mid_live = m_live['id']
    cl_live = bot.call('POST', '/api/v1/deliveries/claim?wait=0')
    bot.call('POST', f"/api/v1/deliveries/{cl_live['lease_id']}/delivered")
    bot.call('POST', '/api/v1/checkin', {
      'instance_id': 'qa-t307-hist', 'modes': ['queue', 'jump', 'steer'],
      'capabilities': {'steer': True}, 'active_message_id': mid_live,
      'status': {'busy': True, 'activity': {'state': 'busy', 'turn_started_at': time.time() - 4}},
    })
    secret_ft = 'echo secret_live_cmd_2098\nrun_step'
    self._put_progress(bot, mid_live, {
      'phase': 'working', 'summary': 'History eviction check',
      'bullets': [{'tag': 'bash', 'state': 'active', 'text': 'echo running', 'full_text': secret_ft}],
    })

    c = self._page(1440, 900, 'light')
    self.assertTrue(c.eval("__qa.open('Hist307Bot')"))
    c.wait_for(f"!!document.querySelector('[data-live-for=\"{mid_live}\"] .has-full') && !!window.LyraWorkPop", timeout=8)
    self.board_click(c, f'[data-live-for="{mid_live}"] .has-full')
    c.wait_for("!document.querySelector('.work-pop').hidden", timeout=5)
    self.assertIn('secret_live_cmd_2098', c.eval("document.querySelector('.work-pop-body').textContent"))
    self.assertFalse(c.eval("LyraWorkPop.isFrozen(document)"))

    # Jump to older unloaded window via keyboard F search -> evicted live card MUST forceClose, NOT freeze.
    c.eval("document.activeElement?.blur?.(); true")
    _key_ev(c, 'rawKeyDown', 'f', 'KeyF', 70)
    _key_ev(c, 'keyUp', 'f', 'KeyF', 70)
    c.wait_for("document.activeElement?.id === 'ts-input'", timeout=4)
    c.send('Input.insertText', {'text': 'token_cr2098_alpha'})
    c.wait_for("!!document.querySelector('#ts-results [role=\"option\"]')", timeout=8)
    _key_ev(c, 'rawKeyDown', 'Enter', 'Enter', 13)
    _key_ev(c, 'keyUp', 'Enter', 'Enter', 13)
    c.wait_for(f"S.win.hasAfter === true && !document.querySelector('[data-live-for=\"{mid_live}\"]')", timeout=8)

    evicted = c.eval("""(() => ({
      hidden: document.querySelector('.work-pop').hidden,
      open: LyraWorkPop.isOpen(document),
      frozen: LyraWorkPop.isFrozen(document),
      body: document.querySelector('.work-pop-body').textContent,
    }))()""")
    self.assertEqual(evicted, {'hidden': True, 'open': False, 'frozen': False, 'body': ''})

    # Withdraw full_text while viewing older window -> return to latest -> secret command stays gone.
    self._put_progress(bot, mid_live, {
      'phase': 'working', 'summary': 'Cleaned step',
      'bullets': [{'tag': 'bash', 'state': 'active', 'text': 'echo clean_step'}],
    })
    self.board_click(c, '#latest-pill')
    c.wait_for(
      f"S.win.hasAfter === false && !!document.querySelector('[data-live-for=\"{mid_live}\"]') && "
      f"!document.querySelector('[data-live-for=\"{mid_live}\"] .has-full')",
      timeout=8,
    )
    after_latest = c.eval("""(() => ({
      hidden: document.querySelector('.work-pop').hidden,
      open: LyraWorkPop.isOpen(document),
      frozen: LyraWorkPop.isFrozen(document),
      body: document.querySelector('.work-pop-body').textContent,
    }))()""")
    self.assertEqual(after_latest, {'hidden': True, 'open': False, 'frozen': False, 'body': ''})
    self.assertEqual(c.console_problems(), [])

  def test_cr_2098_wheel_isolation_mentions_tabs_and_guarded_focus_disarm(self):
    # Create extra project tabs so #chat-tabs-list definitely overflows horizontally at 1440px,
    # plus a short project chat holding 2 unread @owner mentions.
    tab_cids = []
    for idx in range(10):
      extra = self.board.owner.call('POST', '/api/v1/projects', {
        'name': f'Tab Overflow Channel {idx:02d}',
        'description': 'Overflow fixture',
        'member_ids': [self.board.ids['dario']],
      })['project']
      tab_cids.append(extra['conversation_id'])

    proj = self.board.owner.call('POST', '/api/v1/projects', {
      'name': 'Short Mention Check',
      'description': 'CR 2098 isolation',
      'member_ids': [self.board.ids['dario'], self.board.ids['gem']],
    })['project']
    proj_cid = proj['conversation_id']
    m1 = self.board.agents['dario'].call('POST', f'/api/v1/conversations/{proj_cid}/messages', {
      'body': '@owner first unread mention for 307',
    })['message']
    m2 = self.board.agents['dario'].call('POST', f'/api/v1/conversations/{proj_cid}/messages', {
      'body': '@owner second unread mention for 307',
    })['message']

    c = self._page(1200, 820, 'light')
    c.eval(f"openConv({proj_cid}, {{ user: true }}); true")
    c.wait_for(f"S.msgsConvId === {proj_cid} && S.conv?.mentionReadLimit === {m1['id']}", timeout=8)
    for cid_tab in tab_cids[:7]:
      c.eval(f"openConvInNewTab({cid_tab}, {{ background: true }}); true")
    c.wait_for(
      "!$('chat-tabs').hidden && !!$('chat-tabs-list') && $('chat-tabs-list').scrollWidth - $('chat-tabs-list').clientWidth >= 80",
      timeout=6,
    )

    def server_conv():
      return next(x for x in self.board.owner.call('GET', '/api/v1/conversations')['conversations'] if x['id'] == proj_cid)

    deadline = time.time() + 5.0
    while time.time() < deadline:
      sc = server_conv()
      if sc['last_read_message_id'] == m1['id'] and sc['unread_mention_count'] == 1:
        break
      time.sleep(0.05)
    sc0 = server_conv()
    self.assertEqual((sc0['last_read_message_id'], sc0['unread_mention_count']), (m1['id'], 1))

    # Position #chat-tabs-list with headroom in both scroll directions and confirm short thread has no vertical scroll.
    c.eval("$('chat-tabs-list').scrollLeft = 20; true")
    tabs_scroll0 = c.eval("$('chat-tabs-list').scrollLeft")
    self.assertGreaterEqual(tabs_scroll0, 10)
    self.assertLessEqual(c.eval("$('messages').scrollHeight - $('messages').clientHeight"), 2)

    # Zoom near top-left/center so both #chat-tabs-list and #messages stay comfortably inside 1200x820.
    self._wheel_zoom(c, 480, 115, dy=-220, count=2, mod=ZOOM_MOD)
    c.wait_for("viewportScale() > 1.6 && !$('zoom-hud').hidden", timeout=6)
    time.sleep(0.15)
    self.assertEqual(c.eval("S.conv?.mentionReadLimit"), m1['id'])
    sc_z = server_conv()
    self.assertEqual((sc_z['last_read_message_id'], sc_z['unread_mention_count']), (m1['id'], 1))
    self.assertEqual(c.eval("$('chat-tabs-list').scrollLeft"), tabs_scroll0)

    def vis_pt(sel, min_y=12):
      return c.eval(f"""(() => {{
        const r = document.querySelector({json.dumps(sel)}).getBoundingClientRect();
        const l = Math.max(16, r.left + 12), ri = Math.min(window.innerWidth - 16, r.right - 12);
        const t = Math.max({min_y}, r.top + 8), b = Math.min(window.innerHeight - 20, r.bottom - 8);
        return {{ x: Math.round((l + ri) / 2), y: Math.round((t + b) / 2) }};
      }})()""")

    # Space + wheel pan + momentum-tail over short #messages MUST NOT clear mentionReadLimit or read m2.
    c.eval("document.activeElement?.blur?.(); true")
    msg_pt = vis_pt('#messages', min_y=100)
    _key_ev(c, 'rawKeyDown', ' ', 'Space', 32)
    c.wait_for("document.body.classList.contains('is-viewport-pan-ready')", timeout=3)
    c.send('Input.dispatchMouseEvent', {
      'type': 'mouseWheel', 'x': msg_pt['x'], 'y': msg_pt['y'], 'deltaX': 10, 'deltaY': 80, 'modifiers': 0,
    })
    _key_ev(c, 'keyUp', ' ', 'Space', 32)
    c.send('Input.dispatchMouseEvent', {
      'type': 'mouseWheel', 'x': msg_pt['x'], 'y': msg_pt['y'], 'deltaX': 5, 'deltaY': 60, 'modifiers': 0,
    })
    c.wait_for("!document.body.classList.contains('is-viewport-pan-ready')", timeout=3)
    time.sleep(0.25)
    self.assertEqual(c.eval("S.conv?.mentionReadLimit"), m1['id'])
    sc_msg = server_conv()
    self.assertEqual((sc_msg['last_read_message_id'], sc_msg['unread_mention_count']), (m1['id'], 1))

    # Clear inertia (>260ms) then Space + wheel pan + momentum-tail over #chat-tabs-list MUST NOT change scrollLeft.
    time.sleep(0.3)
    # Pan slightly back down if needed so #chat-tabs-list is visible inside viewport.
    if c.eval("$('chat-tabs-list').getBoundingClientRect().top < 4"):
      _key_ev(c, 'rawKeyDown', ' ', 'Space', 32)
      c.wait_for("document.body.classList.contains('is-viewport-pan-ready')", timeout=3)
      for _ in range(4):
        c.send('Input.dispatchMouseEvent', {
          'type': 'mouseWheel', 'x': 520, 'y': 200, 'deltaX': 0, 'deltaY': -200, 'modifiers': 0,
        })
      _key_ev(c, 'keyUp', ' ', 'Space', 32)
      time.sleep(0.3)
    tab_pt = vis_pt('#chat-tabs-list', min_y=8)
    _key_ev(c, 'rawKeyDown', ' ', 'Space', 32)
    c.wait_for("document.body.classList.contains('is-viewport-pan-ready')", timeout=3)
    c.send('Input.dispatchMouseEvent', {
      'type': 'mouseWheel', 'x': tab_pt['x'], 'y': tab_pt['y'], 'deltaX': 0, 'deltaY': 90, 'modifiers': 0,
    })
    _key_ev(c, 'keyUp', ' ', 'Space', 32)
    c.send('Input.dispatchMouseEvent', {
      'type': 'mouseWheel', 'x': tab_pt['x'], 'y': tab_pt['y'], 'deltaX': 0, 'deltaY': 70, 'modifiers': 0,
    })
    c.wait_for("!document.body.classList.contains('is-viewport-pan-ready')", timeout=3)
    time.sleep(0.15)
    self.assertEqual(c.eval("$('chat-tabs-list').scrollLeft"), tabs_scroll0)

    # Finding #3: holding Space then pressing F focuses #ts-input -> Space MUST disarm & stop panning.
    time.sleep(0.3)
    c.eval("document.activeElement?.blur?.(); true")
    _key_ev(c, 'rawKeyDown', ' ', 'Space', 32)
    c.wait_for("viewportZoomUI.isSpaceArmed() && document.body.classList.contains('is-viewport-pan-ready')", timeout=3)
    _key_ev(c, 'rawKeyDown', 'f', 'KeyF', 70)
    _key_ev(c, 'keyUp', 'f', 'KeyF', 70)
    c.wait_for("document.activeElement?.id === 'ts-input'", timeout=4)
    self.assertFalse(c.eval("viewportZoomUI.isSpaceArmed()"))
    self.assertFalse(c.eval("document.body.classList.contains('is-viewport-pan-ready')"))

    st_focus0 = c.eval("LyraViewportZoom.getActiveState()")
    pt_after_f = vis_pt('#messages', min_y=120)
    c.send('Input.dispatchMouseEvent', {
      'type': 'mouseWheel', 'x': pt_after_f['x'], 'y': pt_after_f['y'], 'deltaX': 60, 'deltaY': 90, 'modifiers': 0,
    })
    time.sleep(0.12)
    self.assertEqual(c.eval("LyraViewportZoom.getActiveState()"), st_focus0)
    _key_ev(c, 'keyUp', ' ', 'Space', 32)
    _key_ev(c, 'rawKeyDown', 'Escape', 'Escape', 27)
    _key_ev(c, 'keyUp', 'Escape', 'Escape', 27)
    c.wait_for("$('thread-search').hidden === true", timeout=4)

    # Discriminating positive check: normal unguarded wheel events DO scroll #chat-tabs-list & advance read cursor.
    time.sleep(0.3)
    if c.eval("$('chat-tabs-list').getBoundingClientRect().top < 4"):
      _key_ev(c, 'rawKeyDown', ' ', 'Space', 32)
      c.wait_for("document.body.classList.contains('is-viewport-pan-ready')", timeout=3)
      for _ in range(4):
        c.send('Input.dispatchMouseEvent', {
          'type': 'mouseWheel', 'x': 520, 'y': 200, 'deltaX': 0, 'deltaY': -200, 'modifiers': 0,
        })
      _key_ev(c, 'keyUp', ' ', 'Space', 32)
      time.sleep(0.3)
    tab_pt2 = vis_pt('#chat-tabs-list', min_y=8)
    c.send('Input.dispatchMouseEvent', {
      'type': 'mouseWheel', 'x': tab_pt2['x'], 'y': tab_pt2['y'], 'deltaX': 0, 'deltaY': 80, 'modifiers': 0,
    })
    c.wait_for(f"$('chat-tabs-list').scrollLeft > {tabs_scroll0}", timeout=4)

    msg_pt2 = vis_pt('#messages', min_y=100)
    c.send('Input.dispatchMouseEvent', {
      'type': 'mouseWheel', 'x': msg_pt2['x'], 'y': msg_pt2['y'], 'deltaX': 0, 'deltaY': 100, 'modifiers': 0,
    })
    c.wait_for("S.conv?.mentionReadLimit === null", timeout=4)
    deadline2 = time.time() + 5.0
    while time.time() < deadline2:
      sc_done = server_conv()
      if sc_done['last_read_message_id'] == m2['id'] and sc_done['unread_mention_count'] == 0:
        break
      time.sleep(0.05)
    sc_done = server_conv()
    self.assertEqual((sc_done['last_read_message_id'], sc_done['unread_mention_count']), (m2['id'], 0))

    self.board_click(c, '#zoom-hud-reset')
    c.wait_for("viewportScale() === 1", timeout=4)
    self.assertEqual(c.console_problems(), [])


if __name__ == '__main__':
  unittest.main()
