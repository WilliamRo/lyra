"""Headless Chromium E2E tests for Task #259 Batches A and C (desktop 1440x900, phone 390x844, dark and light):
- D-27: the hook warning is a compact pill beside Reply; opening it adds a full-width panel under the footer row, so
  Reply never moves; rule names are code; "N hook warnings" with more than one; Enter and Space toggle it; the open
  state survives live re-renders.
- The guest stream watchdog waits 60 s (the Owner's stays 30 s), so a 25 s guest tick is safe.
- Batch C: tabs of one profile share one stream (leader relays, followers open none), fail over on close and on a
  frozen leader (steal), sleep with every tab hidden (unless notifications are on and allowed), and tear down on
  sign-out and account switch.
"""

import json
import os
from pathlib import Path
import sys
import time
import unittest

TESTS_DIR = Path(__file__).resolve().parent
JS = TESTS_DIR / 'js'
for _p in (str(TESTS_DIR), str(JS)):
  if _p not in sys.path:
    sys.path.insert(0, _p)

from cdp import CHROME_REQUIRED, Chrome, find_chrome  # noqa: E402
import qa_shots  # noqa: E402
from qa_board import PASSWORD, QAProxy, SeededBoard  # noqa: E402
import test_board_e2e as tbe  # noqa: E402  (module import: its TestCase does not run twice)
from test_task215_e2e import _contrast_ratio  # noqa: E402

SHOTS = os.environ.get('LYRA_QA_SHOTS')


def _key(chrome, key, code, vk, text=''):
  for typ in ('rawKeyDown', 'keyUp'):
    ev = {'type': typ, 'key': key, 'code': code, 'windowsVirtualKeyCode': vk, 'nativeVirtualKeyCode': vk}
    if text and typ == 'rawKeyDown':
      ev['text'] = text
    chrome.send('Input.dispatchKeyEvent', ev)
  if text:
    chrome.send('Input.dispatchKeyEvent', {'type': 'char', 'key': key, 'text': text})


def _theme(chrome, theme):
  chrome.send('Emulation.setEmulatedMedia', {'features': [
    {'name': 'prefers-color-scheme', 'value': theme}, {'name': 'prefers-reduced-motion', 'value': 'reduce'}]})
  chrome.wait_for(f"effectiveTheme() === '{theme}'", timeout=4)


def _shot(chrome, name, scroll=None):
  if SHOTS:
    os.makedirs(SHOTS, exist_ok=True)
    if scroll:
      chrome.eval(f"document.querySelector({json.dumps(scroll)})?.scrollIntoView({{ block: 'center', behavior: 'instant' }}), true")
    time.sleep(0.3)
    chrome.screenshot(os.path.join(SHOTS, name + '.png'))


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run browser tests')
class Task259AE2ETests(unittest.TestCase):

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

  FOOT = """(() => {
    const row = msgNode(%d), foot = row.querySelector('.msg-foot'), pill = foot.querySelector('.hook-warning');
    const panel = document.getElementById(pill.getAttribute('aria-controls'));
    const reply = [...foot.querySelectorAll('button')].find(b => b.textContent.trim() === 'Reply');
    const box = (el) => el && el.getBoundingClientRect().toJSON();
    const cs = getComputedStyle(pill);
    return { label: pill.textContent.trim(), expanded: pill.getAttribute('aria-expanded'), tag: pill.tagName,
      panelHidden: panel.hidden, panelInFoot: foot.contains(panel), codes: [...panel.querySelectorAll('code')].map(c => c.textContent),
      hints: [...panel.querySelectorAll('.muted')].map(c => c.textContent), pill: box(pill), panel: panel.hidden ? null : box(panel),
      foot: box(foot), reply: box(reply), color: cs.color, bg: cs.backgroundColor, card: getComputedStyle(row.querySelector('.bubble')).backgroundColor,
      overflow: document.documentElement.scrollWidth - innerWidth };
  })()"""

  def open_hooked(self, chrome, conv, mid):
    chrome.eval(f"openConv({conv}, {{user: true}})")
    chrome.wait_for(f"S.conv?.id === {conv} && !!msgNode({mid})?.querySelector('.hook-warning')", timeout=8)
    chrome.eval(f"msgNode({mid}).scrollIntoView({{ block: 'center', behavior: 'instant' }}), true")

  def test_d27_hook_warning_pill_panel_keyboard_and_live_rerender(self):
    agent = self.board.join('policy-seat', 'Policy seat', '', 'example')
    message = agent.call('POST', '/api/v1/messages', {'to': 'owner', 'body': 'Ready for a decision?', 'awaiting_owner': True})['message']
    mid, conv = message['id'], message['conversation_id']
    two = [{'rule_name': 'valid_question_card', 'hint': 'Use a valid top-level question card in the main conversation.'},
           {'rule_name': 'reply_in_thread', 'hint': 'Answer in the task chat, not in a comment thread.'}]

    for width, height in ((1440, 900), (390, 844)):
      c = Chrome().open_page(width, height, mobile=width < 600)
      self.addCleanup(c.close)
      qa_shots._start(c, self.proxy.base)
      self.open_hooked(c, conv, mid)
      with self.subTest(width=width, state='closed'):
        f = c.eval(self.FOOT % mid)
        self.assertEqual((f['tag'], f['label'], f['expanded'], f['panelHidden'], f['panelInFoot']),
                         ('BUTTON', 'Hook warning', 'false', True, True), f)
        self.assertLessEqual(f['pill']['width'], 160, 'a compact pill, not a full-width bar')
        closed_reply = f['reply']
        mid_y = lambda b: b['top'] + b['height'] / 2
        self.assertAlmostEqual(mid_y(f['pill']), mid_y(f['reply']), delta=3, msg='the pill sits on the Reply row')
        self.assertLessEqual(f['overflow'], 0)
      for theme in ('dark', 'light'):
        _theme(c, theme)
        f = c.eval(self.FOOT % mid)
        self.assertGreaterEqual(_contrast_ratio(f['color'], f['bg'], f['card']), 4.5, (theme, f['color'], f['bg']))
        _shot(c, f'259-d27-{width}-{theme}-closed', f'.msg[data-msg-id="{mid}"]')

      # Opening adds a full-width panel under the footer row; Reply does not move.
      tbe.WiredBoardTests.board_click(c, f'.msg[data-msg-id="{mid}"] .hook-warning')
      with self.subTest(width=width, state='open'):
        f = c.eval(self.FOOT % mid)
        self.assertEqual((f['expanded'], f['panelHidden']), ('true', False))
        self.assertEqual(len(f['codes']), 1, f)
        self.assertTrue(f['codes'][0] and f['hints'][0], f)
        self.assertGreaterEqual(f['panel']['top'], f['pill']['bottom'] - 1, 'the panel is below the footer row')
        self.assertGreaterEqual(f['panel']['width'], f['foot']['width'] - 2, 'the panel spans the footer')
        self.assertEqual((round(f['reply']['left']), round(f['reply']['top'])), (round(closed_reply['left']), round(closed_reply['top'])),
                         'Reply never moves')
        self.assertLessEqual(f['overflow'], 0)
      # A live re-render keeps it open; two warnings are counted and listed with their rule names as code.
      c.eval(f"(() => {{ const m = S.msgs.find(x => x.id === {mid}); m.hook_warnings = {json.dumps(two)}; renderMessages(); return true; }})()")
      c.wait_for(f"msgNode({mid}).querySelector('.hook-warning').textContent.trim() === '2 hook warnings'", timeout=4)
      f = c.eval(self.FOOT % mid)
      self.assertEqual((f['expanded'], f['panelHidden'], f['codes']), ('true', False, ['valid_question_card', 'reply_in_thread']))
      self.assertEqual(f['hints'], [w['hint'] for w in two])
      for theme in ('dark', 'light'):
        _theme(c, theme)
        _shot(c, f'259-d27-{width}-{theme}-open', f'.msg[data-msg-id="{mid}"]')
      # Keyboard: Enter closes, Space opens again, and focus stays on the pill.
      c.eval(f"msgNode({mid}).querySelector('.hook-warning').focus(), true")
      _key(c, 'Enter', 'Enter', 13, '\r')
      c.wait_for(f"msgNode({mid}).querySelector('.hook-warning').getAttribute('aria-expanded') === 'false'", timeout=3)
      self.assertTrue(c.eval(f"document.getElementById(msgNode({mid}).querySelector('.hook-warning').getAttribute('aria-controls')).hidden"))
      _key(c, ' ', 'Space', 32, ' ')
      c.wait_for(f"msgNode({mid}).querySelector('.hook-warning').getAttribute('aria-expanded') === 'true'", timeout=3)
      self.assertTrue(c.eval(f"document.activeElement === msgNode({mid}).querySelector('.hook-warning')"))
      self.assertEqual(c.console_problems(), [])

  # Freeze the last heartbeat at "now - N ms" so a real tick cannot reset it mid-check; thaw it after.
  WATCHDOG = """(() => { window.__es = S.es; const at = Date.now() - %d;
    Object.defineProperty(S.conn, 'lastBeat', { configurable: true, get: () => at, set: () => {} }); return !!S.es; })()"""
  THAW = "(() => { delete S.conn.lastBeat; S.conn.lastBeat = Date.now(); return true; })()"

  def test_guest_watchdog_waits_60_s_and_the_owner_30_s(self):
    # Owner: a stream silent for 45 s is dropped within one 5 s watchdog round.
    c = Chrome().open_page(1440, 900)
    self.addCleanup(c.close)
    qa_shots._start(c, self.proxy.base)
    c.wait_for("document.querySelector('.topbar .brand').dataset.live === 'on' && !!S.es", timeout=8)
    self.assertTrue(c.eval(self.WATCHDOG % 45000))
    c.wait_for("S.es !== window.__es", timeout=8)
    c.eval(self.THAW)

    # Guest: 45 s of silence is fine; 65 s is dropped.
    self.board.seed_guests()
    proxy = QAProxy(self.board, browser_auth=True)
    self.addCleanup(proxy.close)
    cg = Chrome().open_page(1440, 900)
    self.addCleanup(cg.close)
    cg.navigate(proxy.base + '/guest')
    cg.wait_for("!document.querySelector('#login').hidden && document.activeElement.matches('#login-form input')", timeout=8)
    cg.eval("document.querySelector('#login-user').value='alice';document.querySelector('#login-pass').value=" + json.dumps(PASSWORD))
    tbe.WiredBoardTests.board_click(cg, '#login-submit')
    cg.wait_for("document.body?.dataset?.role === 'guest' && !document.querySelector('#main')?.hidden && !!S.es"
                " && document.querySelector('#live')?.classList.contains('on')", timeout=10)
    self.assertTrue(cg.eval(self.WATCHDOG % 45000))
    time.sleep(6.5)
    self.assertTrue(cg.eval("S.es === window.__es"), 'a guest stream silent for about 50 s is kept')
    self.assertTrue(cg.eval(self.WATCHDOG % 65000))
    cg.wait_for("S.es !== window.__es", timeout=8)
    cg.eval(self.THAW)
    self.assertEqual([e for e in cg.console_problems() if not tbe.expected_login_401(e)], [])


# Short timings so the two-tab test runs in seconds; the same code paths as the 10 s / 30 s / 60 s defaults.
SHARE_SETUP = """
window.LYRA_SSE_SHARE_MS = { beat: 300, steal: 1500, sleep: 1200, check: 200 };
window.__setVis = (v) => {
  Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => v });
  Object.defineProperty(document, 'hidden', { configurable: true, get: () => v === 'hidden' });
  document.dispatchEvent(new Event('visibilitychange'));
  return true;
};
"""
STATE = """(() => ({ share: !!S.share, leader: !!S.share && S.share.isLeader(), following: !!S.share?.following,
  sleeping: !!S.share?.isSleeping?.(), es: !!S.es, seen: Number(S.seenEventId || 0), banner: !$('conn-banner').hidden,
  role: S.role || null }))()"""


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run browser tests')
class Task259CE2ETests(unittest.TestCase):

  @classmethod
  def setUpClass(cls):
    if not find_chrome():
      raise RuntimeError(CHROME_REQUIRED)

  def setUp(self):
    self.board = SeededBoard()
    self.addCleanup(self.board.close)
    self.board.seed()
    self.proxy = QAProxy(self.board, browser_auth=True)
    self.addCleanup(self.proxy.close)

  def tab(self, chrome, signin=None):
    """Open one more tab in the same profile (shared cookies, locks and channels) and wait for its board."""
    chrome.open_page(1440, 900)
    chrome.send('Page.addScriptToEvaluateOnNewDocument', {'source': SHARE_SETUP})
    chrome.navigate(self.proxy.base + ('/guest' if signin == 'guest' else '/'))
    if signin:
      chrome.wait_for("!document.querySelector('#login').hidden && document.activeElement.matches('#login-form input')", timeout=8)
      user = 'owner' if signin == 'owner' else 'alice'
      chrome.eval(f"document.querySelector('#login-user').value={json.dumps(user)};"
                  f"document.querySelector('#login-pass').value={json.dumps(PASSWORD)}")
      tbe.WiredBoardTests.board_click(chrome, '#login-submit')
    chrome.wait_for("!document.querySelector('#main')?.hidden && document.querySelector('#live')?.classList.contains('on')"
                    " && !!S.share", timeout=12)
    return chrome.session

  def on(self, chrome, sid, expr):
    chrome.session = sid
    return chrome.eval(expr)

  def until(self, chrome, sid, expr, timeout=8):
    chrome.session = sid
    return chrome.wait_for(expr, timeout=timeout)

  def owner_message(self, body):
    return self.board.owner.call('POST', '/api/v1/messages', {'to': self.board.ids['dario'], 'body': body})['message']['id']

  def event_id_after(self, before):
    return self.board.app.events.latest_id()

  def test_tabs_share_one_stream_fail_over_sleep_and_tear_down(self):
    c = Chrome()
    self.addCleanup(c.close)
    a = self.tab(c, 'owner')
    b = self.tab(c)
    # 1. One stream: A (first) leads and keeps its stream; B follows with none and still gets every frame.
    self.until(c, a, "S.share.isLeader() && !!S.es")
    self.until(c, b, "S.share.following && !S.es")
    self.owner_message('relayed to the follower')
    top = self.board.app.events.latest_id()
    self.until(c, b, f"Number(S.seenEventId) >= {top}")
    self.until(c, a, f"Number(S.seenEventId) >= {top}")
    self.assertFalse(self.on(c, b, STATE)['banner'])

    # 2. The leader closes: B takes the lock at once and reconnects from its own cursor.
    c.send('Target.closeTarget', {'targetId': c._targets[0]}, session=False)
    self.until(c, b, "S.share.isLeader() && !!S.es", timeout=6)
    self.owner_message('after failover')
    top = self.board.app.events.latest_id()
    self.until(c, b, f"Number(S.seenEventId) >= {top}")

    # 3. A frozen leader (JS paused, lock still held): a visible follower takes over with steal.
    t3 = self.tab(c)
    self.until(c, t3, "S.share.following && !S.es")
    c.session = b
    c.send('Debugger.enable')
    c.send('Debugger.pause')
    self.until(c, t3, "S.share.isLeader() && !!S.es", timeout=8)
    c.session = b
    c.send('Debugger.resume')
    self.until(c, b, "S.share.following && !S.es", timeout=6)
    self.assertEqual([self.on(c, sid, STATE)['leader'] for sid in (b, t3)], [False, True])
    self.owner_message('after the steal')
    top = self.board.app.events.latest_id()
    self.until(c, b, f"Number(S.seenEventId) >= {top}")

    # 4. Every tab hidden: the leader sleeps (stream closed, lock kept, no banner); frames wait on the server
    #    until a tab is visible again, and then both tabs catch up through resume=2.
    for sid in (b, t3):
      self.on(c, sid, "__setVis('hidden')")
    self.until(c, t3, "S.share.isSleeping() && !S.es", timeout=6)
    asleep = self.board.app.events.latest_id()
    self.owner_message('sent while every tab sleeps')
    top = self.board.app.events.latest_id()
    time.sleep(1.0)
    self.assertLessEqual(self.on(c, b, STATE)['seen'], asleep)
    for sid in (b, t3):
      st = self.on(c, sid, STATE)
      self.assertFalse(st['banner'], (sid, st))
    self.on(c, b, "__setVis('visible')")
    self.until(c, t3, "!S.share.isSleeping() && !!S.es", timeout=6)
    self.until(c, b, f"Number(S.seenEventId) >= {top}", timeout=8)
    self.until(c, t3, f"Number(S.seenEventId) >= {top}", timeout=8)
    self.assertFalse(self.on(c, b, STATE)['banner'])
    self.assertFalse(self.on(c, t3, STATE)['banner'])

    # 5. Notifications on and allowed keep the shared stream awake while every tab is hidden.
    c.grant(self.proxy.base, ['notifications'])
    self.on(c, t3, "S.view.notify = true")
    for sid in (b, t3):
      self.on(c, sid, "__setVis('hidden')")
    time.sleep(2.0)
    self.assertEqual({k: self.on(c, t3, STATE)[k] for k in ('sleeping', 'es')}, {'sleeping': False, 'es': True})
    self.on(c, t3, "S.view.notify = false")
    for sid in (b, t3):
      self.on(c, sid, "__setVis('visible')")

    # 6. Sign-out in one tab ends the shared stream everywhere and frees the lock; signing in as someone else
    #    keys a new stream by that principal.
    owner_pid = self.on(c, b, "S.me.principal_id")
    self.on(c, b, "document.getElementById('guest-identity').click(), true")
    self.until(c, b, "document.getElementById('avatar-dialog').open && document.getElementById('av-signout').offsetHeight > 0", timeout=5)
    self.on(c, b, "document.getElementById('av-signout').click(), true")
    for sid in (b, t3):
      self.until(c, sid, "!document.querySelector('#login').hidden && !S.share && !S.es", timeout=8)
    held = self.on(c, t3, "navigator.locks.query().then(q => q.held.map(l => l.name))")
    self.assertNotIn(f'lyra-sse:{owner_pid}', held)
    self.board.seed_guests()
    c.session = t3
    c.navigate(self.proxy.base + '/guest')
    c.wait_for("!document.querySelector('#login').hidden && document.activeElement.matches('#login-form input')", timeout=8)
    c.eval(f"document.querySelector('#login-user').value='alice';document.querySelector('#login-pass').value={json.dumps(PASSWORD)}")
    tbe.WiredBoardTests.board_click(c, '#login-submit')
    c.wait_for("document.body?.dataset?.role === 'guest' && !!S.share && S.share.isLeader() && !!S.es", timeout=12)
    guest_pid = c.eval("S.me.principal_id")
    held = c.eval("navigator.locks.query().then(q => q.held.map(l => l.name))")
    self.assertIn(f'lyra-sse:{guest_pid}', held)
    self.assertNotIn(f'lyra-sse:{owner_pid}', held)


if __name__ == '__main__':
  unittest.main()
