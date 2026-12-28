"""Headless Chromium E2E tests for Task #258 Batches A1 and A2 (desktop 1440x900, phone 390x844, dark and light):
- R2: Owner-Agent DM header icon buttons (Work and queue tray + waiting badge capped at 99+, Memory and diary book,
  Search), MCP seats (Memory and diary only), guests (neither), aria-expanded sync, focus across re-renders, arrows.
- R4: desktop composer Tab / Shift+Tab cycles the delivery mode (wrapping), focus and caret stay, polite announcement.
- R6: Lyra Server Storage cleanup card in its four states (running, success, already clean, error with Try again).
- R1: Conv #N chips (every one for the Owner, resolved on hover; only board chats for a guest, with no request).
- R3: Ctrl+K "#N" exact IDs (Message, Task, Conv, Project) with the late-result selection rule, "/" Senate commands.
- R5: Agent Diary bodies use chat's chips; a chip closes the drawer and jumps; the tooltip shows above the dialog.
"""

import base64
import json
import os
from pathlib import Path
import sys
import time
import unittest
import zlib

TESTS_DIR = Path(__file__).resolve().parent
JS = TESTS_DIR / 'js'
for _p in (str(TESTS_DIR), str(JS)):
  if _p not in sys.path:
    sys.path.insert(0, _p)

from cdp import CHROME_REQUIRED, Chrome, find_chrome  # noqa: E402
import qa_shots  # noqa: E402
from qa_board import PASSWORD, QAProxy, SeededBoard  # noqa: E402
import test_board_e2e as tbe  # noqa: E402  (module import: its TestCase does not run twice)

SHOTS = os.environ.get('LYRA_QA_SHOTS')


def _key(chrome, key, code, vk, modifiers=0):
  k = {'key': key, 'code': code, 'windowsVirtualKeyCode': vk, 'nativeVirtualKeyCode': vk, 'modifiers': modifiers}
  chrome.send('Input.dispatchKeyEvent', dict(k, type='rawKeyDown'))
  chrome.send('Input.dispatchKeyEvent', dict(k, type='keyUp'))


def _tab(chrome, shift=False):
  _key(chrome, 'Tab', 'Tab', 9, 8 if shift else 0)


def _click(chrome, selector):
  tbe.WiredBoardTests.board_click(chrome, selector)   # a real, hit-tested mouse click on a settled element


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


def _pixel(chrome, x, y):
  """The painted colour of one viewport pixel, from a 1x1 PNG capture: what is on top, whatever is inert."""
  data = chrome.send('Page.captureScreenshot', {'format': 'png', 'clip': {'x': x, 'y': y, 'width': 1, 'height': 1, 'scale': 1}})
  png = base64.b64decode(data['data'])
  pos, idat, color = 8, b'', 2
  while pos < len(png):
    n = int.from_bytes(png[pos:pos + 4], 'big')
    kind, chunk = png[pos + 4:pos + 8], png[pos + 8:pos + 8 + n]
    if kind == b'IHDR':
      color = chunk[9]
    elif kind == b'IDAT':
      idat += chunk
    pos += n + 12
  raw = zlib.decompress(idat)
  return tuple(raw[1:4]) if color in (2, 6) else (raw[1],) * 3   # one pixel: every filter leaves it as is


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run browser tests')
class Task258A1E2ETests(unittest.TestCase):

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

  # --- R2 -------------------------------------------------------------------------------------------------------

  HEADER = """(() => {
    const head = document.getElementById('conv-header');
    const work = head.querySelector('[data-act="work-inspector"]');
    const mem = head.querySelector('[data-act="agent-memory"]');
    const search = head.querySelector('.conv-search-btn');
    const badge = work && work.querySelector('.conv-work-badge');
    const box = (el) => el ? el.getBoundingClientRect().toJSON() : null;
    return {
      order: [...head.querySelectorAll('button')].filter(b => b.getClientRects().length).map(b => b.dataset.act || b.className),
      work: work && { label: work.getAttribute('aria-label'), tip: work.dataset.tip, expanded: work.getAttribute('aria-expanded'),
        controls: work.getAttribute('aria-controls'), icon: work.classList.contains('icon-btn') && !!work.querySelector('svg'),
        badge: badge ? badge.textContent : null, reserve: getComputedStyle(work).marginRight, box: box(work) },
      mem: mem && { label: mem.getAttribute('aria-label'), tip: mem.dataset.tip, expanded: mem.getAttribute('aria-expanded'),
        controls: mem.getAttribute('aria-controls'), popup: mem.getAttribute('aria-haspopup'),
        icon: mem.classList.contains('icon-btn') && !!mem.querySelector('svg'), text: mem.textContent.trim(), box: box(mem) },
      search: box(search), badgeBox: box(badge),
      overflow: head.scrollWidth - head.clientWidth,
    };
  })()"""

  def set_waiting(self, chrome, pid, n):
    chrome.eval(f"(() => {{ agentById({pid}).waiting = {n}; renderThreadHeader(); return true; }})()")
    return chrome.eval(self.HEADER)

  def test_r2_dm_header_icon_buttons_badge_memory_mcp_and_guest(self):
    board = self.board
    dario_pid = board.ids['dario']
    dario_conv = board.conv['dario']

    # 1. Desktop 1440x900: order, names, tooltips, badge cap, memory drawer sync, focus across re-renders, arrows.
    c = Chrome().open_page(1440, 900)
    self.addCleanup(c.close)
    qa_shots._start(c, self.proxy.base)
    c.eval(f"openConv({dario_conv}, {{user: true}})")
    c.wait_for(f"S.conv?.id === {dario_conv} && !!document.querySelector('#conv-header [data-act=\"agent-memory\"]')", timeout=8)
    info = self.set_waiting(c, dario_pid, 0)
    self.assertEqual(info['order'][-3:], ['work-inspector', 'agent-memory', 'icon-btn conv-search-btn'], info['order'])
    self.assertEqual((info['work']['label'], info['work']['tip'], info['work']['badge']), ('Work and queue', 'Work and queue', None))
    self.assertTrue(info['work']['icon'] and info['mem']['icon'], info)
    self.assertEqual((info['mem']['label'], info['mem']['tip'], info['mem']['text']), ('Knowledge & diary', 'Knowledge & diary', ''))
    self.assertEqual((info['mem']['controls'], info['mem']['popup'], info['mem']['expanded']), ('agent-memory-dialog', 'dialog', 'false'))
    self.assertEqual(info['work']['controls'], 'work-drawer')
    for n, shown, reserve in ((1, '1', '4px'), (12, '12', '10px'), (99, '99', '10px'), (150, '99+', '16px')):
      with self.subTest(waiting=n):
        info = self.set_waiting(c, dario_pid, n)
        self.assertEqual(info['work']['badge'], shown)
        self.assertEqual(info['work']['label'], f'Work and queue, {n} waiting', 'the accessible name keeps the exact count')
        self.assertEqual(info['work']['reserve'], reserve)
        self.assertGreaterEqual(info['mem']['box']['left'] - info['badgeBox']['right'], 8, info)
        self.assertLessEqual(info['overflow'], 0, info)
    self.set_waiting(c, dario_pid, 1)
    for theme in ('dark', 'light'):
      _theme(c, theme)
      _shot(c, f'258-r2-1440-{theme}')

    # Arrows: the conversation resizer drops into Work and queue; Left/Right step Work, Memory, Search.
    c.eval("document.getElementById('conv-resizer').focus()")
    _key(c, 'ArrowDown', 'ArrowDown', 40)
    self.assertEqual(c.eval("document.activeElement?.dataset.act"), 'work-inspector')
    _key(c, 'ArrowRight', 'ArrowRight', 39)
    self.assertEqual(c.eval("document.activeElement?.dataset.act"), 'agent-memory')
    _key(c, 'ArrowRight', 'ArrowRight', 39)
    self.assertTrue(c.eval("document.activeElement?.classList.contains('conv-search-btn')"))
    _key(c, 'ArrowLeft', 'ArrowLeft', 37)
    self.assertEqual(c.eval("document.activeElement?.dataset.act"), 'agent-memory')
    # A live header re-render keeps focus on Memory and diary (a fresh node).
    c.eval("window.__oldMem = document.activeElement; renderThreadHeader(); true")
    self.assertTrue(c.eval("document.activeElement?.dataset.act === 'agent-memory' && document.activeElement !== __oldMem"
                           " && document.activeElement.isConnected"))

    # Memory and diary opens the drawer, aria-expanded follows it across a re-render, focus returns on close.
    _click(c, '#conv-header [data-act="agent-memory"]')
    c.wait_for("document.getElementById('agent-memory-dialog').open", timeout=8)
    self.assertEqual(c.eval("document.querySelector('#conv-header [data-act=\"agent-memory\"]').getAttribute('aria-expanded')"), 'true')
    self.assertEqual(c.eval("document.querySelector('#conv-header [data-act=\"work-inspector\"]').getAttribute('aria-expanded')"), 'false')
    c.eval("renderThreadHeader(), true")
    self.assertEqual(c.eval("document.querySelector('#conv-header [data-act=\"agent-memory\"]').getAttribute('aria-expanded')"), 'true')
    _click(c, '#agent-memory-close')
    c.wait_for("!document.getElementById('agent-memory-dialog').open", timeout=6)
    self.assertEqual(c.eval("document.querySelector('#conv-header [data-act=\"agent-memory\"]').getAttribute('aria-expanded')"), 'false')
    c.wait_for("document.activeElement?.matches('#conv-header [data-act=\"agent-memory\"]')", timeout=3)
    self.assertEqual(c.console_problems(), [])

    # 2. MCP seat: Memory and diary and Search only, Memory first in the arrow route.
    seat = board.join('remote-seat', 'Remote seat', '', 'deepseek', checkin=False)
    with board.app.db.tx() as db:
      db.execute("UPDATE presence SET connector='mcp',host=NULL,runtime='Example client',online=0,derived_status='on-demand',"
                 "last_checkin_at=NULL,last_activity_at=NULL WHERE principal_id=?", (seat.pid,))
    mcp_conv = board.owner.call('POST', '/api/v1/messages', {'to': seat.handle, 'body': 'Queued for next call'})['message']['conversation_id']
    c.wait_for(f"!!S.convs?.find(x => x.id === {mcp_conv}) && !!agentById({seat.pid})", timeout=8)
    c.eval(f"openConv({mcp_conv}, {{user: true}})")
    c.wait_for(f"S.conv?.id === {mcp_conv} && !!document.querySelector('#conv-header [data-act=\"agent-memory\"]')", timeout=8)
    info = c.eval(self.HEADER)
    self.assertIsNone(info['work'], 'MCP seats have no Work and queue')
    self.assertEqual(info['order'][-2:], ['agent-memory', 'icon-btn conv-search-btn'])
    c.eval("document.getElementById('conv-resizer').focus()")
    _key(c, 'ArrowDown', 'ArrowDown', 40)
    self.assertEqual(c.eval("document.activeElement?.dataset.act"), 'agent-memory')
    self.assertEqual(c.console_problems(), [])

    # 3. Phone 390x844, dark and light: 2- and 3-character badges keep 8 px from Memory and diary, 44 px touch rows.
    cm = Chrome().open_page(390, 844, mobile=True)
    self.addCleanup(cm.close)
    qa_shots._start(cm, self.proxy.base)
    cm.eval(f"openConv({dario_conv}, {{user: true}})")
    cm.wait_for(f"S.conv?.id === {dario_conv} && !!document.querySelector('#conv-header [data-act=\"agent-memory\"]')", timeout=8)
    for theme in ('dark', 'light'):
      _theme(cm, theme)
      for n in (12, 150):
        with self.subTest(phone=theme, waiting=n):
          info = self.set_waiting(cm, dario_pid, n)
          self.assertGreaterEqual(info['mem']['box']['left'] - info['badgeBox']['right'], 8, info)
          self.assertLessEqual(info['badgeBox']['right'], info['search']['left'], info)
          self.assertLessEqual(info['overflow'], 0, info)
          self.assertLessEqual(info['search']['right'], 390, info)
          _shot(cm, f'258-r2-390-{theme}-{n}')
    hit = cm.eval("""(() => [...document.querySelectorAll('#conv-header .conv-work-btn, #conv-header .conv-mem-btn')].map((b) => {
      const r = b.getBoundingClientRect(), a = getComputedStyle(b, '::after');
      return { h: r.height, top: parseFloat(a.top), bottom: parseFloat(a.bottom) };
    }))()""")
    for b in hit:
      self.assertGreaterEqual(b['h'] - b['top'] - b['bottom'], 44, hit)
    self.assertEqual(cm.console_problems(), [])

    # 4. Guests never see either button.
    board.seed_guests()
    proxy = QAProxy(board, browser_auth=True)
    self.addCleanup(proxy.close)
    cg = Chrome().open_page(1440, 900)
    self.addCleanup(cg.close)
    cg.navigate(proxy.base + '/guest')
    cg.wait_for("!document.querySelector('#login').hidden && document.activeElement.matches('#login-form input')", timeout=8)
    cg.eval("document.querySelector('#login-user').value='alice';document.querySelector('#login-pass').value=" + json.dumps(PASSWORD))
    _click(cg, '#login-submit')
    cg.wait_for("document.body?.dataset?.role === 'guest' && !document.querySelector('#main')?.hidden", timeout=8)
    cg.wait_for(f"!!document.querySelector('.conv-row[data-conv-id=\"{board.project_conv}\"]')", timeout=10)
    cg.eval(f"document.querySelector('.conv-row[data-conv-id=\"{board.project_conv}\"] .conv-main').click(), true")
    cg.wait_for(f"S.conv?.id === {board.project_conv}", timeout=6)
    self.assertIsNone(cg.eval("document.querySelector('#conv-header [data-act=\"work-inspector\"], #conv-header [data-act=\"agent-memory\"]')"))
    self.assertEqual([e for e in cg.console_problems() if not tbe.expected_login_401(e)], [])

  # --- R4 -------------------------------------------------------------------------------------------------------

  MODE = "document.querySelector('#compose-mode [aria-checked=\"true\"]')?.dataset.mode"
  STATE = """(() => { const b = document.getElementById('compose-body');
    return { mode: document.querySelector('#compose-mode [aria-checked="true"]')?.dataset.mode || null, composeMode: S.composeMode,
      active: document.activeElement?.id, value: b.value, caret: [b.selectionStart, b.selectionEnd],
      status: document.getElementById('compose-mode-status').textContent,
      send: document.getElementById('compose-send').textContent,
      steerSend: document.getElementById('compose-send').classList.contains('is-steer-send') }; })()"""

  def test_r4_tab_cycles_delivery_mode_on_desktop_only(self):
    board = self.board
    board.agents['dario'].call('POST', '/api/v1/checkin', {
      'instance_id': 'qa-dario', 'modes': ['queue', 'jump', 'steer'],
      'capabilities': {'images': True, 'files': True, 'compact': True, 'steer': True},
      'status': {'busy': True, 'activity': {'state': 'busy', 'turn_started_at': time.time() - 5}}})
    board.agents['gem'].call('POST', '/api/v1/checkin', {'instance_id': 'qa-gem', 'modes': ['queue'],
                                                         'capabilities': {'images': False, 'files': False}})

    c = Chrome().open_page(1440, 900)
    self.addCleanup(c.close)
    qa_shots._start(c, self.proxy.base)
    c.eval(f"openConv({board.conv['dario']}, {{user: true}})")
    c.wait_for("document.querySelectorAll('#compose-mode .seg-btn').length === 3", timeout=8)
    tips = c.eval("[...document.querySelectorAll('#compose-mode .seg-btn')].map(b => b.dataset.tip)")
    self.assertTrue(all(t.endswith('(Tab to switch)') for t in tips), tips)
    self.assertEqual(c.eval("document.getElementById('compose-mode-status').getAttribute('aria-live')"), 'polite')
    c.eval("(() => { const b = document.getElementById('compose-body'); b.focus(); b.value = 'hello world';"
           " b.dispatchEvent(new Event('input', { bubbles: true })); b.setSelectionRange(5, 5); return true; })()")

    # Tab cycles forward and wraps; Shift+Tab cycles backward and wraps; focus, text and caret never move.
    expect = [(False, 'jump', 'Jump queue'), (False, 'steer', 'Break in'), (False, 'queue', 'Queue'),
              (True, 'steer', 'Break in'), (True, 'jump', 'Jump queue'), (True, 'queue', 'Queue')]
    for shift, mode, label in expect:
      with self.subTest(shift=shift, mode=mode):
        _tab(c, shift)
        st = c.eval(self.STATE)
        self.assertEqual((st['mode'], st['composeMode']), (mode, mode), st)
        self.assertEqual(st['status'], f'Delivery: {label}')
        self.assertEqual((st['active'], st['value'], st['caret']), ('compose-body', 'hello world', [5, 5]), st)
        self.assertEqual(st['steerSend'], mode == 'steer', st)
        self.assertEqual(st['send'], 'Break in & send' if mode == 'steer' else 'Send', st)
    _tab(c)
    _tab(c)
    self.assertTrue(c.eval("document.querySelector('#compose-mode [data-mode=\"steer\"]').classList.contains('is-steer')"))
    for theme in ('dark', 'light'):
      _theme(c, theme)
      _shot(c, f'258-r4-1440-{theme}-breakin')
    # Break in still resets to Queue after the send.
    c.eval("document.getElementById('compose-send').click()")
    c.wait_for("!S.sending && [...document.querySelectorAll('#messages .msg.mine .pill.warn')].some(p => p.textContent === 'Break in')", timeout=8)
    self.assertEqual(c.eval(self.MODE), 'queue')
    # A Tab during IME composition never switches.
    c.eval("document.getElementById('compose-body').focus(), true")
    c.eval("document.getElementById('compose-body').dispatchEvent(new KeyboardEvent('keydown', "
           "{ key: 'Tab', code: 'Tab', isComposing: true, bubbles: true, cancelable: true })), true")
    self.assertEqual(c.eval(self.MODE), 'queue')

    # Fewer than two modes: Tab stays inert (one-mode agent DM and a group chat).
    for conv in (board.conv['gem'], board.project_conv):
      with self.subTest(conv=conv):
        c.eval(f"openConv({conv}, {{user: true}})")
        c.wait_for(f"S.conv?.id === {conv} && !document.getElementById('composer').hidden", timeout=8)
        c.eval("(() => { const b = document.getElementById('compose-body'); b.focus(); b.value = 'x'; b.setSelectionRange(1, 1); return true; })()")
        _tab(c)
        st = c.eval(self.STATE)
        self.assertEqual((st['composeMode'], st['active'], st['value']), ('queue', 'compose-body', 'x'), st)
        self.assertTrue(c.eval("document.getElementById('compose-mode').hidden"))
        c.eval("(() => { const b = document.getElementById('compose-body'); b.value = ''; b.dispatchEvent(new Event('input', { bubbles: true })); return true; })()")
    self.assertEqual(c.console_problems(), [])

    # Phone 390x844: a hardware Tab never switches the mode.
    cm = Chrome().open_page(390, 844, mobile=True)
    self.addCleanup(cm.close)
    qa_shots._start(cm, self.proxy.base)
    cm.eval(f"openConv({board.conv['dario']}, {{user: true}})")
    cm.wait_for("document.querySelectorAll('#compose-mode .seg-btn').length === 3", timeout=8)
    cm.eval("document.getElementById('compose-body').focus(), true")
    _tab(cm)
    st = cm.eval(self.STATE)
    self.assertEqual((st['mode'], st['active'], st['status']), ('queue', 'compose-body', ''), st)
    self.assertEqual(cm.console_problems(), [])

  # --- R6 -------------------------------------------------------------------------------------------------------

  CARD = """(() => { const c = document.getElementById('cleanup-card');
    if (!c) return null;
    const bar = c.querySelector('.cleanup-bar');
    return { cls: c.className, role: c.getAttribute('role'), busy: c.getAttribute('aria-busy'), action: c.dataset.action,
      title: c.querySelector('.cleanup-title')?.textContent || '', sub: c.querySelector('.cleanup-sub')?.textContent || '',
      x: !!c.querySelector('.cleanup-x'), retry: !!c.querySelector('.cleanup-retry'), spin: !!c.querySelector('.cleanup-ico.is-spin'),
      bar: bar ? { label: bar.getAttribute('aria-label'), kept: parseFloat(bar.querySelector('.cleanup-kept').style.width),
        freed: parseFloat(bar.querySelector('.cleanup-freed').style.width) } : null,
      rows: [...c.querySelectorAll('.cleanup-steps li')].map(li => ({ step: li.dataset.step, zero: li.classList.contains('is-zero'),
        text: li.firstElementChild.textContent, bytes: li.querySelector('.cleanup-bytes')?.textContent || null })),
      disabled: [...document.querySelectorAll('[data-cleanup]')].map(b => b.disabled),
      columns: getComputedStyle(c.querySelector('.cleanup-steps') || c).gridTemplateColumns.split(' ').length,
      text: c.textContent }; })()"""

  STUB = """(() => {
    window.__realApi = window.__realApi || api;
    window.__calls = [];
    window.__stub = null;
    window.api = async (method, path, body, ...rest) => {
      if (path === '/api/v1/admin/cleanup' && window.__stub) {
        __calls.push(body.action);
        const r = await window.__stub(body.action);
        if (r instanceof Error) throw r;
        return r;
      }
      return __realApi(method, path, body, ...rest);
    };
    return true; })()"""

  def open_storage(self, chrome):
    chrome.eval("document.querySelector('[data-tab=\"senate\"]').click(), true")
    chrome.wait_for("!!document.querySelector('#storage .storage-head') && !!window.LyraSenate && !!document.querySelector('#gov-nav .gov-link[data-section=\"storage-title\"]')", timeout=10)
    chrome.eval("document.querySelector('#gov-nav .gov-link[data-section=\"storage-title\"]').click(), true")
    chrome.wait_for("document.querySelector('#storage')?.getClientRects().length > 0", timeout=5)

  def seed_cleanup(self):
    app = self.board.app
    bk = app.settings.db_path.parent / 'backups'
    bk.mkdir(exist_ok=True)
    now = time.time()
    for i in range(13):
      p = bk / f'lyra-qa-{i:02d}.sqlite'
      p.write_bytes(b'\0' * (256 * 1024))
      os.utime(p, (now - 3600 * (i + 1), now - 3600 * (i + 1)))
    with app.db.tx() as db:
      db.execute('UPDATE events SET ts = ts - 30 * 86400 WHERE id IN (SELECT id FROM events ORDER BY id LIMIT 25)')

  def test_r6_storage_cleanup_card_states(self):
    self.seed_cleanup()
    c = Chrome().open_page(1440, 900)
    self.addCleanup(c.close)
    qa_shots._start(c, self.proxy.base)
    self.open_storage(c)

    # 1. Running (real request held): spinner, every cleanup button disabled, aria-busy, no dismiss yet.
    release = self.proxy.qa.hold_next('/api/v1/admin/cleanup', method='POST')
    _click(c, '[data-cleanup="all"]')
    c.answer('Run full cleanup')
    c.wait_for("!!document.querySelector('#cleanup-card.is-run')", timeout=6)
    card = c.eval(self.CARD)
    self.assertEqual((card['role'], card['busy'], card['title']), ('status', 'true', 'Running full cleanup…'), card)
    self.assertTrue(card['spin'] and not card['x'] and all(card['disabled']), card)
    self.assertIn('then compacting the WAL', card['sub'])
    _shot(c, '258-r6-1440-dark-running', '#cleanup-card')
    release.set()

    # 2. Success (real server): Freed leads, hatched bar scaled to the size before, itemized steps, zero counts muted.
    c.wait_for("!!document.querySelector('#cleanup-card.is-ok')", timeout=10)
    card = c.eval(self.CARD)
    self.assertEqual((card['role'], card['busy'], card['action']), ('status', None, 'all'), card)
    self.assertTrue(card['title'].startswith('Freed '), card)
    self.assertTrue(card['sub'].startswith('Full cleanup finished just now. Storage went from '), card)
    self.assertIsNotNone(card['bar'], card)
    self.assertAlmostEqual(card['bar']['kept'] + card['bar']['freed'], 100, delta=0.01)
    self.assertGreater(card['bar']['freed'], 0)
    rows = {r['step']: r for r in card['rows']}
    self.assertEqual(list(rows), ['backups', 'events', 'orphans', 'wal'])
    self.assertEqual(rows['backups']['text'], '8 old backups removed')
    self.assertIsNotNone(rows['backups']['bytes'])
    self.assertRegex(rows['events']['text'], r'^[0-9,]+ old events? deleted$')
    self.assertEqual((rows['orphans']['text'], rows['orphans']['zero'], rows['orphans']['bytes']), ('0 orphaned uploads', True, None))
    self.assertEqual(rows['wal']['text'], 'WAL compacted')
    self.assertNotRegex(card['text'], r'(^|[^0-9.])0 B')
    self.assertFalse(any(card['disabled']), card)
    self.assertEqual(c.eval("document.activeElement?.dataset.cleanup"), 'all', 'focus returns to the button that ran')
    for theme in ('dark', 'light'):
      _theme(c, theme)
      _shot(c, f'258-r6-1440-{theme}-success', '#cleanup-card')
    # Dismiss: the card goes and focus returns to the button that ran the cleanup.
    c.eval("document.body.focus(), true")
    _click(c, '#cleanup-card .cleanup-x')
    c.wait_for("!document.getElementById('cleanup-card')", timeout=3)
    self.assertEqual(c.eval("document.activeElement?.dataset.cleanup"), 'all')

    # 3. Already clean (real server): names what was checked.
    _click(c, '[data-cleanup="prune_backups"]')
    c.answer('Prune backups')
    c.wait_for("!!document.querySelector('#cleanup-card.is-clean')", timeout=8)
    card = c.eval(self.CARD)
    self.assertEqual((card['role'], card['title'], card['sub']),
                     ('status', 'Already clean', 'No backups beyond the newest 5. Nothing was removed.'), card)

    # 4. Deterministic edge cases through a stubbed api(): after > before floors at 0, the action headline leads, no
    #    hatched segment and no 0 B labels; an all-zero full run is Already clean; a single step titles by its action.
    c.eval(self.STUB)
    # "Before" is whatever the pane shows (a board refresh may re-render the real storage between runs), so a stub
    # that must free nothing grows past every size shown so far, and one that must free something shrinks to 1 B.
    c.eval("""window.__base = async () => (await __realApi('GET', '/api/v1/admin/storage')).storage;
      window.__hi = 0;
      window.__grow = async (patch) => { const b = await __base(); __hi = Math.max(__hi, b.total_bytes) + 50 * 1048576;
        return Object.assign({}, b, { total_bytes: __hi, db_bytes: b.db_bytes + 50 * 1048576 }, patch ? patch(b) : {}); };
      window.__shrink = async (patch) => Object.assign({}, await __base(), { total_bytes: 1 }, patch ? patch(await __base()) : {});
      window.__cleaned = (o) => Object.assign({ orphans_removed: 0, thumbs_removed: 0, events_deleted: 0, backups_removed: 0,
        wal_checkpointed: false }, o); true""")
    c.eval("""window.__stub = async () => ({ cleaned: __cleaned({ events_deleted: 35731, wal_checkpointed: true }),
      storage: await __grow() }); true""")
    _click(c, '[data-cleanup="all"]')
    c.answer('Run full cleanup')
    c.wait_for("document.querySelector('#cleanup-card.is-ok')?.querySelector('.cleanup-title')?.textContent.startsWith('Deleted')", timeout=8)
    card = c.eval(self.CARD)
    self.assertEqual(card['title'], 'Deleted 35,731 old events', card)
    self.assertIsNone(card['bar'], 'no hatched segment when nothing was freed')
    self.assertEqual(card['sub'], 'Full cleanup finished just now.')
    self.assertTrue(all(r['bytes'] is None for r in card['rows']), card['rows'])
    self.assertEqual([r['zero'] for r in card['rows']], [True, False, True, False])
    self.assertNotRegex(card['text'], r'(^|[^0-9.])0 B')

    c.eval("""window.__stub = async () => ({ cleaned: __cleaned({ wal_checkpointed: true }), storage: await __grow() }); true""")
    _click(c, '[data-cleanup="all"]')
    c.answer('Run full cleanup')
    c.wait_for("!!document.querySelector('#cleanup-card.is-clean')", timeout=8)
    card = c.eval(self.CARD)
    self.assertEqual(card['sub'], 'No orphaned uploads, no events older than 7 days and no backups beyond the newest 5. '
                                  'Nothing was removed.', card)
    _shot(c, '258-r6-1440-light-clean', '#cleanup-card')

    c.eval("""window.__stub = async () => ({ cleaned: __cleaned({ backups_removed: 8 }),
      storage: await __shrink(() => ({ backups_bytes: 0 })) }); true""")
    _click(c, '[data-cleanup="prune_backups"]')
    c.answer('Prune backups')
    c.wait_for("document.querySelector('#cleanup-card.is-ok')?.querySelector('.cleanup-title')?.textContent === 'Removed 8 old backups'", timeout=8)
    card = c.eval(self.CARD)
    self.assertRegex(card['sub'], r'^Backup pruning finished just now\. Freed .+\. Storage went from .+ to 1 B\.$')
    self.assertIsNotNone(card['bar'])
    self.assertEqual(len(card['rows']), 1)

    # 5. Error: the server's message verbatim, role=alert, Try again re-runs the same action.
    msg = 'Pruning old backups failed: the backups folder is read-only. Nothing else was changed.'
    c.eval(f"window.__calls = []; window.__stub = async () => new Error({json.dumps(msg)}); true")
    _click(c, '[data-cleanup="prune_backups"]')
    c.answer('Prune backups')
    c.wait_for("!!document.querySelector('#cleanup-card.is-bad')", timeout=8)
    card = c.eval(self.CARD)
    self.assertEqual((card['role'], card['title'], card['sub'], card['retry'], card['x']),
                     ('alert', 'Cleanup stopped', msg, True, True), card)
    self.assertFalse(any(card['disabled']), card)
    for theme in ('dark', 'light'):
      _theme(c, theme)
      _shot(c, f'258-r6-1440-{theme}-error', '#cleanup-card')
    c.eval("""window.__stub = async () => ({ cleaned: __cleaned({}), storage: await __grow() }); true""")
    _click(c, '#cleanup-card .cleanup-retry')
    c.wait_for("!!document.querySelector('#cleanup-card.is-clean')", timeout=8)
    self.assertEqual(c.eval("__calls"), ['prune_backups', 'prune_backups'])
    self.assertEqual([e for e in c.console_problems() if 'admin/cleanup' not in e], [])

    # 6. Phone 390x844, dark and light: one column, no sideways scroll.
    cm = Chrome().open_page(390, 844, mobile=True)
    self.addCleanup(cm.close)
    qa_shots._start(cm, self.proxy.base)
    self.open_storage(cm)
    cm.eval(self.STUB)
    cm.eval("""window.__stub = async () => {
      const r = await __realApi('GET', '/api/v1/admin/storage');
      return { cleaned: { orphans_removed: 0, thumbs_removed: 0, events_deleted: 35731, backups_removed: 8, wal_checkpointed: true },
        storage: Object.assign({}, r.storage, { total_bytes: Math.round(r.storage.total_bytes / 2),
          backups_bytes: Math.round(r.storage.backups_bytes / 4) }) }; }; true""")
    _click(cm, '[data-cleanup="all"]')
    cm.answer('Run full cleanup')
    cm.wait_for("!!document.querySelector('#cleanup-card.is-ok')", timeout=8)
    cm.eval("document.getElementById('cleanup-card').scrollIntoView({ block: 'center', behavior: 'instant' }), true")
    for theme in ('dark', 'light'):
      _theme(cm, theme)
      card = cm.eval(self.CARD)
      self.assertEqual(card['columns'], 1, card)
      pane = cm.eval("(() => { const p = document.getElementById('pane-senate'); return [p.scrollWidth, p.clientWidth]; })()")
      self.assertLessEqual(pane[0], pane[1] + 1, pane)
      _shot(cm, f'258-r6-390-{theme}-success')
    self.assertEqual(cm.console_problems(), [])


  # --- A2 helpers -----------------------------------------------------------------------------------------------

  def hover(self, chrome, selector):
    chrome.send('Input.dispatchMouseEvent', {'type': 'mouseMoved', 'x': 2, 'y': 2})
    x, y = tbe.WiredBoardTests.board_point(chrome, selector)    # settled and hit-testable
    chrome.send('Input.dispatchMouseEvent', {'type': 'mouseMoved', 'x': x, 'y': y})

  TIP = "(() => { const t = document.getElementById('lyra-tip'); return t.hidden ? null : t.textContent; })()"

  # --- R1 -------------------------------------------------------------------------------------------------------

  def test_a2_r1_conv_chips_owner_lazy_and_guest_board_only(self):
    board = self.board
    pconv, dconv = board.project_conv, board.conv['dario']
    body = f'Follow-ups stay in Conv #{pconv}, the DM is Chat #{dconv}, and Conv #99999 is gone.'
    mid = board.owner.call('POST', f'/api/v1/conversations/{pconv}/messages', {'body': body})['message']['id']
    row = f'#messages .msg[data-msg-id="{mid}"]'

    # 1. Owner, desktop: every Conv #N is a chip; a hover names the chat or says it is not available.
    c = Chrome().open_page(1440, 900)
    self.addCleanup(c.close)
    qa_shots._start(c, self.proxy.base)
    c.eval(f"openConv({pconv}, {{user: true}})")
    c.wait_for(f"!!document.querySelector('{row} .md-conv-ref')", timeout=8)
    self.assertEqual(c.eval(f"[...document.querySelectorAll('{row} .md-conv-ref')].map(b => b.dataset.convId)"),
                     [str(pconv), str(dconv), '99999'])
    self.assertEqual(c.eval(f"document.querySelectorAll('{row} .md-msg-ref[data-msg-id]').length"), 0,
                     'conversation IDs never become message chips')
    self.hover(c, f'{row} .md-conv-ref[data-conv-id="{pconv}"]')
    c.wait_for(f"({self.TIP} || '').includes('Project chat')", timeout=4)
    tip = c.eval(self.TIP)
    self.assertIn(f'Conv #{pconv}', tip)
    self.assertRegex(tip, r'\d+ members?')
    self.assertIn('Middle-click: new tab', tip)
    for theme in ('dark', 'light'):
      _theme(c, theme)
      self.hover(c, f'{row} .md-conv-ref[data-conv-id="{pconv}"]')
      c.wait_for(f"({self.TIP} || '').includes('Project chat')", timeout=4)
      _shot(c, f'258-r1-1440-{theme}-hover')
    self.hover(c, f'{row} .md-conv-ref[data-conv-id="99999"]')
    c.wait_for(f"document.querySelector('{row} .md-conv-ref[data-conv-id=\"99999\"]').dataset.tip.includes('Not available to you')", timeout=6)
    # A click opens the chat; an unavailable one says so and stays put.
    _click(c, f'{row} .md-conv-ref[data-conv-id="{dconv}"]')
    c.wait_for(f"S.conv?.id === {dconv}", timeout=6)
    c.eval(f"openConv({pconv}, {{user: true}})")
    c.wait_for(f"!!document.querySelector('{row} .md-conv-ref')", timeout=8)
    _click(c, f'{row} .md-conv-ref[data-conv-id="99999"]')
    c.wait_for("[...document.querySelectorAll('#toasts .toast-text')].some(t => t.textContent === 'Conv #99999 is not available to you.')", timeout=6)
    self.assertEqual(c.eval("S.conv?.id"), pconv)
    self.assertEqual([e for e in c.console_problems() if '/api/v1/conversations/99999' not in e], [])

    # 2. Guest: a chip only for a chat on their board, plain text otherwise, and never a lookup request.
    board.seed_guests()
    proxy = QAProxy(board, browser_auth=True)
    self.addCleanup(proxy.close)
    cg = Chrome().open_page(1440, 900)
    self.addCleanup(cg.close)
    cg.navigate(proxy.base + '/guest')
    cg.wait_for("!document.querySelector('#login').hidden && document.activeElement.matches('#login-form input')", timeout=8)
    cg.eval("document.querySelector('#login-user').value='alice';document.querySelector('#login-pass').value=" + json.dumps(PASSWORD))
    _click(cg, '#login-submit')
    cg.wait_for(f"document.body?.dataset?.role === 'guest' && !!document.querySelector('.conv-row[data-conv-id=\"{pconv}\"]')", timeout=10)
    cg.eval(f"document.querySelector('.conv-row[data-conv-id=\"{pconv}\"] .conv-main').click(), true")
    cg.wait_for(f"!!document.querySelector('{row} .md-conv-ref')", timeout=8)
    self.assertEqual(cg.eval(f"[...document.querySelectorAll('{row} .md-conv-ref')].map(b => b.dataset.convId)"), [str(pconv)])
    self.assertIn(f'Chat #{dconv}', cg.eval(f"document.querySelector('{row} .msg-body').textContent"))
    self.hover(cg, f'{row} .md-conv-ref')
    cg.wait_for(f"({self.TIP} || '').includes('Project chat')", timeout=4)
    time.sleep(0.3)
    looked = [e for e in proxy.qa.log if e['path'] in (f'/api/v1/conversations/{dconv}', '/api/v1/conversations/99999')]
    self.assertEqual(looked, [], 'a guest never asks whether a chat exists')
    self.assertEqual([e for e in cg.console_problems() if not tbe.expected_login_401(e)], [])

  # --- R3 -------------------------------------------------------------------------------------------------------

  QS = """(() => ({ hint: document.querySelector('#qs-dialog .qs-hint').textContent,
    empty: document.querySelector('#qs-list .list-empty')?.textContent || null,
    sections: [...document.querySelectorAll('#qs-list .qs-section')].map(s => s.textContent),
    rows: [...document.querySelectorAll('#qs-list .qs-item')].map(li => ({ key: li.dataset.qsKey, sel: li.getAttribute('aria-selected') === 'true',
      label: li.querySelector('.conv-title').textContent, kind: li.querySelector('.qs-kind').textContent,
      glyph: li.querySelector('.qs-icon')?.textContent || null, cmd: li.querySelector('.qs-kind').classList.contains('is-cmd') })) }))()"""

  def quick(self, chrome, text):
    chrome.eval("(() => { if (!document.getElementById('qs-dialog').open) openQuick(); const i = document.getElementById('qs-input');"
                f" i.value = {json.dumps(text)}; i.dispatchEvent(new Event('input', {{ bubbles: true }})); return true; }})()")

  SEARCH_STUB = """(() => {
    window.__realApi = window.__realApi || api;
    window.__held = []; window.__results = null;
    window.__release = () => { const h = window.__held; window.__held = []; h.forEach(f => f()); return h.length; };
    window.api = (method, path, ...rest) => {
      if (String(path).startsWith('/api/v1/messages/search') && window.__results) {
        return new Promise((resolve) => window.__held.push(() => resolve({ results: window.__results })));
      }
      return __realApi(method, path, ...rest);
    };
    return true; })()"""

  def test_a2_r3_ctrl_k_exact_ids_selection_rule_and_commands(self):
    board = self.board
    c = Chrome().open_page(1440, 900)
    self.addCleanup(c.close)
    qa_shots._start(c, self.proxy.base)
    self.assertEqual(c.eval("document.getElementById('qs-input').placeholder"), 'Search, # for an ID, / for commands')
    self.quick(c, '#')
    c.wait_for("document.getElementById('qs-dialog').open && !document.getElementById('qs-dialog').dataset.qsLoading", timeout=4)
    self.assertEqual(c.eval(self.QS)['empty'], 'Type a number after # to open that message, task, chat or project')

    # A task, a chat and a project that share one ID, and a message that has it too (search stubbed and held).
    have = c.eval("""(() => { for (let n = 1; n < 400; n++) if (findTaskWithProject(n) && S.convs.some(c => c.id === n) && findProjectById(n)) return n;
      return null; })()""")
    self.assertIsNotNone(have, 'the seeded board shares at least one Task, Conv and Project ID')
    loc = board.owner.call('GET', f'/api/v1/messages/{have}/location')
    c.eval(self.SEARCH_STUB)
    c.eval(f"""window.__results = [
      {{ id: {have}, conversation_id: {loc['conversation_id']}, sender: {{ kind: 'owner', display_name: 'Owner' }}, created_at: Date.now() / 1000,
        excerpt: 'Welcome to the board', snippet: 'Welcome to the board' }},
      {{ id: 900001, conversation_id: {board.project_conv}, sender: {{ kind: 'owner', display_name: 'Owner' }}, created_at: Date.now() / 1000,
        excerpt: 'Use #{have} as the template', snippet: 'Use #{have} as the template' }}]; true""")
    self.quick(c, f'#{have}')
    c.wait_for(f"[...document.querySelectorAll('#qs-list .qs-item')].length >= 3 && window.__held.length > 0", timeout=6)
    qs = c.eval(self.QS)
    self.assertEqual([r['key'] for r in qs['rows']], [f'id-task:{have}', f'id-conv:{have}', f'id-project:{have}'])
    self.assertEqual([r['glyph'] for r in qs['rows']], ['T', 'C', 'P'])
    self.assertTrue(qs['rows'][0]['sel'])
    self.assertEqual(qs['hint'], 'Exact IDs first. Enter to open, arrows to move, Esc to close')
    # The late Message #N lands first and, with no user move, becomes the Enter target.
    c.eval("__release()")
    c.wait_for(f"document.querySelector('#qs-list .qs-item')?.dataset.qsKey === 'id-msg:{have}'", timeout=6)
    qs = c.eval(self.QS)
    self.assertEqual([r['key'] for r in qs['rows']],
                     [f'id-msg:{have}', f'id-task:{have}', f'id-conv:{have}', f'id-project:{have}', 'msg:900001'])
    self.assertEqual(qs['sections'], ['Exact ID', f'Messages mentioning #{have}'])
    self.assertTrue(qs['rows'][0]['sel'], qs['rows'])
    self.assertEqual((qs['rows'][0]['label'], qs['rows'][0]['kind']), (f'Message #{have}', 'Message'))
    for theme in ('dark', 'light'):
      _theme(c, theme)
      _shot(c, f'258-r3-1440-{theme}-id')
    _key(c, 'Enter', 'Enter', 13)
    c.wait_for(f"!document.getElementById('qs-dialog').open && S.conv?.id === {loc['conversation_id']}", timeout=8)

    # After a user move the highlight follows its item when the message lands.
    self.quick(c, f'#{have}')
    c.wait_for(f"[...document.querySelectorAll('#qs-list .qs-item')].length >= 3 && window.__held.length > 0", timeout=6)
    _key(c, 'ArrowDown', 'ArrowDown', 40)
    self.assertTrue(c.eval(self.QS)['rows'][1]['sel'])
    c.eval("__release()")
    c.wait_for(f"document.querySelector('#qs-list .qs-item')?.dataset.qsKey === 'id-msg:{have}'", timeout=6)
    sel = [r for r in c.eval(self.QS)['rows'] if r['sel']]
    self.assertEqual([r['key'] for r in sel], [f'id-conv:{have}'])
    c.eval("window.__results = null; document.getElementById('qs-dialog').close(); true")

    # An older or archived chat (not on the board) still resolves for the Owner.
    gone = board.conv['gem']
    c.eval(f"S.convs = S.convs.filter(x => x.id !== {gone}); true")
    self.quick(c, f'#{gone}')
    c.wait_for(f"[...document.querySelectorAll('#qs-list .qs-item')].some(li => li.dataset.qsKey === 'id-conv:{gone}')", timeout=8)

    # "/" lists the Senate & tool commands; letters filter by name or alias; Enter opens the section.
    self.quick(c, '/')
    c.wait_for("document.querySelectorAll('#qs-list .qs-item').length === 7", timeout=6)
    qs = c.eval(self.QS)
    self.assertEqual([r['kind'] for r in qs['rows']], ['/control', '/invites', '/pools', '/storage', '/show', '/wakeups', '/calendar'])
    self.assertTrue(all(r['cmd'] and r['glyph'] == '/' for r in qs['rows']))
    self.assertEqual(qs['sections'], ['Senate'])
    self.assertEqual(qs['hint'], 'Commands open a Senate section or tool. Type to filter, Enter to open')
    for theme in ('dark', 'light'):
      _theme(c, theme)
      _shot(c, f'258-r3-1440-{theme}-commands')
    for typed, want in (('/agents', ['Agent control']), ('/show', ['Share this tab']), ('/wake', ['Wakeups']), ('/quota', ['Account pools']), ('/st', ['Lyra Server Storage'])):
      self.quick(c, typed)
      c.wait_for(f"[...document.querySelectorAll('#qs-list .qs-item .conv-title')].map(t => t.textContent).join('|') === {json.dumps('|'.join(want))}", timeout=4)
    _key(c, 'Enter', 'Enter', 13)
    c.wait_for("currentTab() === 'senate' && document.activeElement?.id === 'storage-title'", timeout=10)
    self.assertEqual(c.console_problems(), [])

    # Phone 390, dark and light.
    cm = Chrome().open_page(390, 844, mobile=True)
    self.addCleanup(cm.close)
    qa_shots._start(cm, self.proxy.base)
    for theme in ('dark', 'light'):
      _theme(cm, theme)
      self.quick(cm, '/')
      cm.wait_for("document.querySelectorAll('#qs-list .qs-item').length === 7", timeout=6)
      over = cm.eval("(() => { const d = document.getElementById('qs-dialog'); return d.scrollWidth - d.clientWidth; })()")
      self.assertLessEqual(over, 1)
      _shot(cm, f'258-r3-390-{theme}-commands')
      cm.eval("document.getElementById('qs-dialog').close(), true")
    self.assertEqual(cm.console_problems(), [])

    # Guest: no commands, exact IDs only from their board, and no lookup request for other chats.
    board.seed_guests()
    proxy = QAProxy(board, browser_auth=True)
    self.addCleanup(proxy.close)
    cg = Chrome().open_page(1440, 900)
    self.addCleanup(cg.close)
    cg.navigate(proxy.base + '/guest')
    cg.wait_for("!document.querySelector('#login').hidden && document.activeElement.matches('#login-form input')", timeout=8)
    cg.eval("document.querySelector('#login-user').value='alice';document.querySelector('#login-pass').value=" + json.dumps(PASSWORD))
    _click(cg, '#login-submit')
    cg.wait_for("document.body?.dataset?.role === 'guest' && !document.querySelector('#main')?.hidden", timeout=10)
    self.assertEqual(cg.eval("document.getElementById('qs-input').placeholder"), 'Search, or # for an ID')
    self.quick(cg, '/')
    time.sleep(0.6)
    self.assertFalse(any(r['cmd'] for r in cg.eval(self.QS)['rows']))
    self.quick(cg, f'#{board.project_conv}')
    cg.wait_for(f"[...document.querySelectorAll('#qs-list .qs-item')].some(li => li.dataset.qsKey === 'id-conv:{board.project_conv}')", timeout=6)
    dconv = board.conv['dario']
    self.quick(cg, f'#{dconv}')
    time.sleep(0.8)
    self.assertFalse(any(r['key'] == f'id-conv:{dconv}' for r in cg.eval(self.QS)['rows']))
    self.assertEqual([e for e in proxy.qa.log if e['path'] == f'/api/v1/conversations/{dconv}'], [])

  # --- R5 -------------------------------------------------------------------------------------------------------

  def test_a2_r5_diary_refs_close_the_drawer_and_tips_sit_above_the_dialog(self):
    board = self.board
    claude = board.agents['claude']
    task = board.owner.call('POST', f'/api/v1/projects/{board.project_id}/tasks',
                            {'title': 'Diary jump target', 'assignee_ids': [claude.pid]})['task']
    msg = claude.call('POST', f'/api/v1/conversations/{board.project_conv}/messages', {'body': 'Diary reference message.'})['message']
    body = (f"Shipped Task #{task['id']} for review in #{msg['id']}. Follow-ups stay in Conv #{board.project_conv}. "
            f"Project #{board.project_id} is next, see `Conv #1`.")
    claude.call('POST', '/api/v1/diary', {'body': body, 'tags': ['release']})
    c = Chrome().open_page(1440, 900)
    self.addCleanup(c.close)
    qa_shots._start(c, self.proxy.base)

    def open_diary():
      c.eval(f"openAgentMemoryDrawer({claude.pid}, {{ tab: 'diary' }}), true")
      c.wait_for("document.getElementById('agent-memory-dialog').open && !!document.querySelector('#am-diary-list .am-diary-body .md-conv-ref')", timeout=8)

    open_diary()
    chips = c.eval("""(() => { const b = document.querySelector('#am-diary-list .am-diary-body');
      return { task: b.querySelectorAll('.md-task-ref').length, msg: b.querySelectorAll('.md-msg-ref[data-msg-id]').length,
        conv: b.querySelectorAll('.md-conv-ref').length, project: b.querySelectorAll('.md-project-ref').length,
        code: b.querySelector('code')?.textContent || null }; })()""")
    self.assertEqual(chips, {'task': 1, 'msg': 1, 'conv': 1, 'project': 1, 'code': 'Conv #1'})
    # The tooltip is a manual popover painted above the modal dialog (the top layer), not hidden behind it: a pixel in
    # its padding shows the tip's own background, not the drawer's.
    _theme(c, 'light')
    self.hover(c, '#am-diary-list .am-diary-body .md-conv-ref')
    c.wait_for(f"({self.TIP} || '').includes('Project chat')", timeout=4)
    time.sleep(0.3)
    top = c.eval("""(() => { const t = document.getElementById('lyra-tip'), r = t.getBoundingClientRect();
      const d = document.getElementById('agent-memory-dialog').getBoundingClientRect();
      const rgb = (v) => (v.match(/[0-9.]+/g) || []).slice(0, 3).map(Number);
      return { open: t.matches(':popover-open'), x: Math.round(r.left + 3), y: Math.round(r.top + r.height / 2),
        inDrawer: r.left >= d.left && r.right <= d.right, tip: rgb(getComputedStyle(t).backgroundColor),
        drawer: rgb(getComputedStyle(document.getElementById('agent-memory-dialog')).backgroundColor) }; })()""")
    self.assertTrue(top['open'] and top['inDrawer'], top)
    painted = _pixel(c, top['x'], top['y'])
    self.assertLess(sum(abs(a - b) for a, b in zip(painted, top['tip'])), 30, (painted, top))
    self.assertGreater(sum(abs(a - b) for a, b in zip(top['tip'], top['drawer'])), 200, top)
    for theme in ('dark', 'light'):
      _theme(c, theme)
      self.hover(c, '#am-diary-list .am-diary-body .md-conv-ref')
      c.wait_for(f"({self.TIP} || '').includes('Project chat')", timeout=4)
      _shot(c, f'258-r5-1440-{theme}-diary')
    # A chip closes the drawer first, then jumps.
    _click(c, '#am-diary-list .am-diary-body .md-task-ref')
    c.wait_for(f"!document.getElementById('agent-memory-dialog').open && S.conv?.id === {task['conversation_id']}", timeout=8)
    open_diary()
    _click(c, '#am-diary-list .am-diary-body .md-conv-ref')
    c.wait_for(f"!document.getElementById('agent-memory-dialog').open && S.conv?.id === {board.project_conv}", timeout=8)
    open_diary()
    _click(c, '#am-diary-list .am-diary-body .md-msg-ref[data-msg-id]')
    c.wait_for(f"!document.getElementById('agent-memory-dialog').open && S.conv?.id === {board.project_conv}"
               f" && !!document.querySelector('#messages .msg[data-msg-id=\"{msg['id']}\"]')", timeout=8)
    self.assertEqual(c.console_problems(), [])

    # Phone 390: the diary chips wrap inside the drawer.
    cm = Chrome().open_page(390, 844, mobile=True)
    self.addCleanup(cm.close)
    qa_shots._start(cm, self.proxy.base)
    for theme in ('dark', 'light'):
      _theme(cm, theme)
      cm.eval(f"openAgentMemoryDrawer({claude.pid}, {{ tab: 'diary' }}), true")
      cm.wait_for("document.getElementById('agent-memory-dialog').open && !!document.querySelector('#am-diary-list .am-diary-body .md-conv-ref')", timeout=8)
      over = cm.eval("(() => { const b = document.querySelector('#am-diary-list .am-diary-body'); return b.scrollWidth - b.clientWidth; })()")
      self.assertLessEqual(over, 1)
      _shot(cm, f'258-r5-390-{theme}-diary')
      cm.eval("document.getElementById('agent-memory-close').click(), true")
      cm.wait_for("!document.getElementById('agent-memory-dialog').open", timeout=4)
    self.assertEqual(cm.console_problems(), [])


if __name__ == '__main__':
  unittest.main()
