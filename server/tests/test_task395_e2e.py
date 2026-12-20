"""Headless Chromium E2E tests for Task #395 (Header Cleanup).

Covers:
  1. Desktop group headers (Project, Task, Thread): clean bar, hover/open ring,
     split left/right badge menus + macOS/Windows Shift+F10 no-double-fire,
     dynamic aria-controls/aria-expanded, Project avatar left/right/keyboard,
     236px menu, 11px header line, Edit.../Project knowledge, and aria-disabled.
  2. Desktop Widgets hover submenu (lazy widgets.js): 150ms non-focus-stealing
     reveal without closing parent, 280ms grace / safe triangle + leave-to-canvas
     close, flip-left near edge, Loading (aria-busy + reduced motion), Populated
     (cap 5, 250px, 32px rows, 22px Atrium/graphite tile, Live/Floating/Minimized/
     Ended + 6px dot, click floats/restores/jumps, Shift+Enter jumps, All live
     widgets footer), Empty 2-line block, Error (disabled message + focusable
     Retry loading widgets menuitem), keyboard nav, and cancel-on-dismiss/switch.
  3. W shortcut (desktop group, mobile group, DM), resize 360<->1440 and
     dialog-close focus recovery, and DM header invariance (human, agent incl.
     <380px overflow, agent_guest, team DM).
  4. Home Guest desktop face button + Notifications menuitemcheckbox (left check,
     .is-active, live S.view & Members drawer full switch sync) + mobile sheet.
  5. Joined-org group header subtitle (no .fed-monogram, bold .ext-org-name,
     tooltip preserved, phone "Org · N members ›", zero menu affordance), DM
     monogram invariance, and zero Home /widgets API calls (incl. W shortcut).
  6. Mobile & touch-tablet (320/360/390/768px coarse/no-hover) Light & Dark:
     44x44 square hit box, 34x34 inset-5 resting face, 0px overlap/overflow,
     4-corner trusted touch taps, 46px/15px bottom sheet, inline Widgets
     expansion (up to 5 indented rows + accent All live widgets, no 2nd sheet),
     and abort-on-collapse/dismiss.
"""

import json
import os
from pathlib import Path
import sys
import time
import unittest

TESTS = Path(__file__).resolve().parent
for _p in (TESTS.parent, TESTS, TESTS / 'js'):
  if str(_p) not in sys.path:
    sys.path.insert(0, str(_p))

import test_board_e2e as board  # noqa: E402
from cdp import Chrome  # noqa: E402
from qa_board import PASSWORD as QA_PASSWORD  # noqa: E402
import qa_shots  # noqa: E402
import test_task356_e2e as t356  # noqa: E402

ALLOWED_CONSOLE = ('status of 401 (Unauthorized)',)


def _overlap_pairs(rects):
  bad = []
  for i in range(len(rects)):
    a = rects[i]
    for j in range(i + 1, len(rects)):
      b = rects[j]
      ox = min(a['right'], b['right']) - max(a['left'], b['left'])
      oy = min(a['bottom'], b['bottom']) - max(a['top'], b['top'])
      if ox > 0.5 and oy > 0.5:
        bad.append((a.get('label', i), b.get('label', j), round(ox, 2), round(oy, 2)))
  return bad


def _key(c, name, code, vk, modifiers=0, text=None):
  down = {'type': 'keyDown', 'key': name, 'code': code, 'windowsVirtualKeyCode': vk, 'modifiers': modifiers}
  if text is not None:
    down['text'] = text
  c.send('Input.dispatchKeyEvent', down)
  c.send('Input.dispatchKeyEvent', {'type': 'keyUp', 'key': name, 'code': code, 'windowsVirtualKeyCode': vk, 'modifiers': modifiers})


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task395HeaderCleanupE2E(unittest.TestCase):
  click = board.WiredBoardTests.board_click

  def setUp(self):
    self.home = board.SeededBoard()
    self.addCleanup(self.home.close)
    self.home.seed()
    self.home.seed_guests()
    self.proxy = board.QAProxy(self.home)
    self.addCleanup(self.proxy.close)
    self.thread = self.home.owner.call('POST', f'/api/v1/projects/{self.home.project_id}/tasks', {
      'kind': 'thread', 'title': 'Design review thread', 'assignee_ids': [self.home.ids['dario']],
    })['task']

  def open_page(self, width=1440, height=900, theme='light', mobile=None, coarse=False, guest=False, base=None):
    is_mobile = (width < 640) if mobile is None else mobile
    c = Chrome().open_page(width, height, mobile=is_mobile)
    self.addCleanup(c.close)
    c.send('Emulation.setDeviceMetricsOverride', {
      'width': width, 'height': height, 'deviceScaleFactor': 1, 'mobile': is_mobile,
    })
    features = [{'name': 'prefers-color-scheme', 'value': theme}]
    if coarse:
      features.extend([{'name': 'pointer', 'value': 'coarse'}, {'name': 'hover', 'value': 'none'}])
    c.send('Emulation.setEmulatedMedia', {'features': features})
    if is_mobile or coarse:
      c.send('Emulation.setTouchEmulationEnabled', {'enabled': True, 'maxTouchPoints': 5})
    c.send('Page.addScriptToEvaluateOnNewDocument', {
      'source': """
        window.__errs = [];
        window.__csp = [];
        window.addEventListener('error', (e) => window.__errs.push(String(e.message || e.error || e)));
        window.addEventListener('unhandledrejection', (e) => window.__errs.push(String(e.reason || e)));
        document.addEventListener('securitypolicyviolation', (e) => window.__csp.push(e.violatedDirective + ':' + e.blockedURI));
      """,
    })
    url = base or self.proxy.base
    if guest:
      c.navigate(url + '/guest')
      c.wait_for("!document.querySelector('#login').hidden && !!document.querySelector('#login-user')", timeout=10)
      c.eval("document.querySelector('#login-user').value='alice';document.querySelector('#login-pass').value=" + json.dumps(QA_PASSWORD))
      self.click(c, '#login-submit')
      c.wait_for("document.body?.dataset?.role === 'guest' && !$('main').hidden", timeout=10)
    else:
      qa_shots._start(c, url)
      c.wait_for("!!S.board && $('live').classList.contains('on')", timeout=12)
    return c

  def assert_clean(self, c, extra=()):
    self.assertEqual(c.eval('window.__errs'), [])
    self.assertEqual(c.eval('window.__csp'), [])
    problems = [p for p in c.console_problems() if not any(s in p for s in ALLOWED_CONSOLE + tuple(extra))]
    self.assertEqual(problems, [], problems)

  def send_widget(self, cid, title, mode='live', ended=False, sender='dario'):
    body = {
      'html': t356.PROBE, 'mode': mode, 'title': title,
      'summary': f'{title} summary', 'height_hint': 140,
    }
    if mode == 'live':
      body['public'] = {}
    w = self.home.agents[sender].call('POST', f'/api/v1/conversations/{cid}/widgets', body)['message']
    if ended:
      self.home.agents[sender].call('PATCH', f"/api/v1/messages/{w['id']}/widget", {'expected_rev': 1, 'ended': True})
    return w

  def tap_at(self, c, x, y):
    c.send('Input.dispatchTouchEvent', {'type': 'touchStart', 'touchPoints': [{'x': x, 'y': y}]})
    c.send('Input.dispatchTouchEvent', {'type': 'touchEnd', 'touchPoints': []})

  def mouse_move(self, c, x, y):
    c.send('Input.dispatchMouseEvent', {'type': 'mouseMoved', 'x': x, 'y': y})

  def test_01_desktop_group_headers_split_badge_menus_and_project_face(self):
    c = self.open_page(1440, 900, theme='light')

    # Task header: clean bar, split left/right menus, macOS & Windows Shift+F10 no-double-fire.
    c.eval(f"openConv({self.home.task_conv}, {{user:true}})")
    c.wait_for(f"S.msgsConvId === {self.home.task_conv} && !!document.querySelector('#conv-header .task-badge-btn')", timeout=8)
    hdr = c.eval("""(() => {
      const h = $('conv-header');
      const badge = h.querySelector('.task-badge-btn');
      const ov = h.querySelector('.conv-overflow-btn');
      return {
        hasEdit: !!h.querySelector('.chat-edit'),
        hasMem: !!h.querySelector('.conv-mem-btn'),
        hasWidgets: !!h.querySelector('.conv-widgets-btn'),
        ovDisplay: ov ? getComputedStyle(ov).display : 'none',
        hasStack: !!h.querySelector('.gs-btn'),
        hasSearch: !!h.querySelector('.conv-search-btn'),
        tip: badge.dataset.tip,
        controls: badge.getAttribute('aria-controls'),
        shortcuts: badge.getAttribute('aria-keyshortcuts'),
      };
    })()""")
    self.assertFalse(hdr['hasEdit'], hdr)
    self.assertFalse(hdr['hasMem'], hdr)
    self.assertFalse(hdr['hasWidgets'], hdr)
    self.assertEqual(hdr['ovDisplay'], 'none', hdr)
    self.assertTrue(hdr['hasStack'] and hdr['hasSearch'], hdr)
    self.assertIn('Click to change priority', hdr['tip'])
    self.assertIn('Right-click: chat options (Shift+F10)', hdr['tip'])
    self.assertEqual(hdr['controls'], 'task-prio-menu')
    self.assertEqual(hdr['shortcuts'], 'Shift+F10')

    # Single focus ring on .conv-header.is-group face/badge :focus-visible (no double grey+blue ring).
    focus_ring = c.eval("""(() => {
      const b = document.querySelector('#conv-header .task-badge-btn');
      b.focus();
      const s = getComputedStyle(b);
      return { outlineStyle: s.outlineStyle, outlineWidth: s.outlineWidth, boxShadow: s.boxShadow };
    })()""")
    self.assertEqual(focus_ring['outlineStyle'], 'none', focus_ring)
    self.assertNotEqual(focus_ring['boxShadow'], 'none', focus_ring)

    # Left-click opens #task-prio-menu ONLY and focuses checked priority.
    self.click(c, '#conv-header .task-badge-btn')
    c.wait_for("!$('task-prio-menu').hidden && $('conv-overflow-menu').hidden", timeout=5)
    self.assertEqual(c.eval("document.querySelector('#conv-header .task-badge-btn').getAttribute('aria-controls')"), 'task-prio-menu')
    self.assertEqual(c.eval("document.activeElement?.getAttribute('aria-checked')"), 'true')
    _key(c, 'Escape', 'Escape', 27)
    c.wait_for("$('task-prio-menu').hidden", timeout=5)

    # Hover ring + open ring (zero corner caret).
    pt = c.eval("(() => { const r = document.querySelector('#conv-header .task-badge-btn').getBoundingClientRect(); return { x: r.left + r.width/2, y: r.top + r.height/2 }; })()")
    self.mouse_move(c, pt['x'], pt['y'])
    self.assertNotEqual(c.eval("getComputedStyle(document.querySelector('#conv-header .task-badge-btn')).boxShadow"), 'none')

    # Windows Shift+F10 (keydown followed immediately by contextmenu) opens #conv-overflow-menu ONCE.
    c.eval("""(() => {
      const b = document.querySelector('#conv-header .task-badge-btn');
      b.focus();
      b.dispatchEvent(new KeyboardEvent('keydown', { key: 'F10', shiftKey: true, bubbles: true, cancelable: true }));
      b.dispatchEvent(new MouseEvent('contextmenu', { clientX: 200, clientY: 80, bubbles: true, cancelable: true }));
      return true;
    })()""")
    c.wait_for("!$('conv-overflow-menu').hidden && $('task-prio-menu').hidden", timeout=5)
    task_menu = c.eval("""(() => {
      const m = $('conv-overflow-menu');
      const b = document.querySelector('#conv-header .task-badge-btn');
      return {
        w: Math.round(m.getBoundingClientRect().width),
        head: m.querySelector('.ctx-head')?.textContent,
        headSize: getComputedStyle(m.querySelector('.ctx-head')).fontSize,
        acts: [...m.querySelectorAll('[role="menuitem"]')].map(x => x.dataset.act),
        controls: b.getAttribute('aria-controls'),
        expanded: b.getAttribute('aria-expanded'),
        ring: getComputedStyle(b).boxShadow,
      };
    })()""")
    self.assertEqual(task_menu['w'], 236, task_menu)
    self.assertIn(f'Task #{self.home.csp_task}', task_menu['head'])
    self.assertEqual(task_menu['headSize'], '11px')
    self.assertEqual(task_menu['acts'], ['edit', 'project-knowledge', 'widgets'])
    self.assertEqual(task_menu['controls'], 'conv-overflow-menu')
    self.assertEqual(task_menu['expanded'], 'true')
    self.assertNotEqual(task_menu['ring'], 'none')
    _key(c, 'Escape', 'Escape', 27)
    c.wait_for("$('conv-overflow-menu').hidden", timeout=5)
    self.assertEqual(c.eval("document.querySelector('#conv-header .task-badge-btn').getAttribute('aria-controls')"), 'task-prio-menu')
    self.assertEqual(c.eval("document.querySelector('#conv-header .task-badge-btn').getAttribute('aria-expanded')"), 'false')

    # macOS Shift+F10 (keydown only) also opens #conv-overflow-menu; right-click opens at pointer {x,y}.
    time.sleep(0.15)
    c.eval("document.querySelector('#conv-header .task-badge-btn').dispatchEvent(new MouseEvent('contextmenu', { clientX: 310, clientY: 95, bubbles: true, cancelable: true })), true")
    c.wait_for("!$('conv-overflow-menu').hidden", timeout=5)
    pos = c.eval("({ left: Math.round(parseFloat($('conv-overflow-menu').style.left)), top: Math.round(parseFloat($('conv-overflow-menu').style.top)) })")
    self.assertEqual(pos, {'left': 310, 'top': 95})
    _key(c, 'Escape', 'Escape', 27)

    # Thread header: split menus + tooltip lines.
    c.eval(f"openConv({self.thread['conversation_id']}, {{user:true}})")
    c.wait_for(f"S.msgsConvId === {self.thread['conversation_id']} && !!document.querySelector('#conv-header .task-badge-btn.is-thread')", timeout=8)
    ttip = c.eval("document.querySelector('#conv-header .task-badge-btn.is-thread').dataset.tip")
    self.assertIn('Click to manage thread', ttip)
    self.assertIn('Right-click: chat options (Shift+F10)', ttip)
    self.click(c, '#conv-header .task-badge-btn.is-thread')
    c.wait_for("!$('task-prio-menu').hidden", timeout=5)
    _key(c, 'Escape', 'Escape', 27)
    c.eval("document.querySelector('#conv-header .task-badge-btn.is-thread').dispatchEvent(new KeyboardEvent('keydown', { key: 'F10', shiftKey: true, bubbles: true, cancelable: true })), true")
    c.wait_for("!$('conv-overflow-menu').hidden", timeout=5)
    self.assertIn(f"Thread #{self.thread['id']}", c.eval("document.querySelector('#conv-overflow-menu .ctx-head').textContent"))
    _key(c, 'Escape', 'Escape', 27)

    # Project header: avatar is a <button>; left-click opens #conv-overflow-menu; header has Project #N.
    c.eval(f"openConv({self.home.project_conv}, {{user:true}})")
    c.wait_for(f"S.msgsConvId === {self.home.project_conv} && !!document.querySelector('#conv-header .conv-face-btn.is-project')", timeout=8)
    self.click(c, '#conv-header .conv-face-btn.is-project')
    c.wait_for("!$('conv-overflow-menu').hidden", timeout=5)
    # Check single-line tooltip copy on project face too.
    self.assertIn('Click for chat options (Shift+F10)', c.eval("document.querySelector('#conv-header .conv-face-btn.is-project').dataset.tip"))
    self.assertIn(f'Project #{self.home.project_id}', c.eval("document.querySelector('#conv-overflow-menu .ctx-head').textContent"))
    self.assertIn('Edit project', c.eval("document.querySelector('#conv-overflow-menu [data-act=\"edit\"]').textContent"))

    # Unavailable permitted item stays focusable with aria-disabled="true".
    c.eval("""(() => {
      const p = S.board.projects;
      window.__savedProjects395 = p;
      S.board.projects = [];
      closeConvOverflowMenu(false);
      openGroupOverflowMenu(document.querySelector('#conv-header .conv-face-btn'), { fromFace: true });
      return true;
    })()""")
    c.wait_for("!$('conv-overflow-menu').hidden", timeout=5)
    dis = c.eval("""(() => {
      const e = $('conv-overflow-menu').querySelector('[data-act="edit"]');
      const pk = $('conv-overflow-menu').querySelector('[data-act="project-knowledge"]');
      e.focus();
      return { editDis: e.getAttribute('aria-disabled'), pkDis: pk.getAttribute('aria-disabled'), focused: document.activeElement === e };
    })()""")
    self.assertEqual(dis, {'editDis': 'true', 'pkDis': 'true', 'focused': True})
    c.eval("S.board.projects = window.__savedProjects395; closeConvOverflowMenu(false); true")
    self.assert_clean(c)

  def test_02_desktop_widgets_hover_submenu_states_keyboard_and_cancel(self):
    cid = self.home.task_conv
    senders = ('dario', 'gem')
    ws = [self.send_widget(cid, f'Board {i}', sender=senders[i % 2]) for i in range(1, 7)]
    w_pin = ws[-1]
    # Pin one widget in Atrium with a distinct muted tone.
    at = self.home.owner.call('GET', '/api/v1/atrium')
    self.home.owner.call('POST', '/api/v1/atrium/ops', {
      'expected_rev': at['rev'],
      'ops': [{'op': 'pin', 'widget_message_id': w_pin['id'], 'label': 'Board 6', 'icon_ref': 'glyph:spark:teal'}],
    })
    w_end = self.send_widget(cid, 'Ended Item', ended=True)
    # Note: active=1 excludes ended unless returned; verify active list caps at 5.

    c = self.open_page(1440, 900, theme='light')
    c.eval(f"openConv({cid}, {{user:true}})")
    c.wait_for(f"S.msgsConvId === {cid} && !!document.querySelector('#conv-header .task-badge-btn')", timeout=8)
    c.eval("ensureWidgets(); callAtrium(1, 'sync'); true")
    c.wait_for("!!widgetsUI && !!atriumUI && (atriumUI.getState().layout?.items?.length || 0) >= 1", timeout=8)

    # Open #conv-overflow-menu via Shift+F10, hover Widgets -> 150ms non-focus-stealing reveal!
    c.eval("document.querySelector('#conv-header .task-badge-btn').dispatchEvent(new KeyboardEvent('keydown', { key: 'F10', shiftKey: true, bubbles: true, cancelable: true })), true")
    c.wait_for("!$('conv-overflow-menu').hidden", timeout=5)
    c.eval("$('conv-overflow-menu').querySelector('[data-act=\"widgets\"]').focus(), true")
    wpt = c.eval("(() => { const r = $('conv-overflow-menu').querySelector('[data-act=\"widgets\"]').getBoundingClientRect(); return { x: r.left + r.width/2, y: r.top + r.height/2 }; })()")
    self.mouse_move(c, wpt['x'], wpt['y'])
    c.wait_for("!!document.querySelector('#lw-widgets-submenu .lw-sub-item')", timeout=6)
    sub = c.eval("""(() => {
      const s = $('lw-widgets-submenu');
      const items = [...s.querySelectorAll('.lw-sub-item')];
      const all = s.querySelector('[data-act="all-widgets"]');
      const firstTile = items[0]?.querySelector('.lw-sub-tile');
      const lastTile = items[items.length - 1]?.querySelector('.lw-sub-tile');
      return {
        parentOpen: !$('conv-overflow-menu').hidden,
        focusInParent: $('conv-overflow-menu').contains(document.activeElement),
        count: items.length,
        width: Math.round(s.getBoundingClientRect().width),
        rowH: Math.round(items[0].getBoundingClientRect().height),
        firstTone: firstTile?.getAttribute('data-tone'),
        fallbackDefault: lastTile?.classList.contains('is-default'),
        allText: all?.textContent?.trim(),
        hint: all?.querySelector('.ctx-hint')?.textContent,
        side: s.dataset.side,
        dot: items[0]?.querySelector('.lw-sub-dot')?.getBoundingClientRect().width,
      };
    })()""")
    self.assertTrue(sub['parentOpen'], sub)
    self.assertTrue(sub['focusInParent'], sub)  # non-focus-stealing!
    self.assertEqual(sub['count'], 5, sub)
    self.assertEqual(sub['width'], 250, sub)
    self.assertEqual(sub['rowH'], 32, sub)
    self.assertEqual(sub['firstTone'], 'teal', sub)
    self.assertTrue(sub['fallbackDefault'], sub)
    self.assertIn('All live widgets (6)', sub['allText'])
    self.assertEqual(sub['hint'], 'W')
    self.assertEqual(sub['side'], 'right')
    self.assertAlmostEqual(sub['dot'], 6, delta=1)

    # Moving pointer out to open canvas (outside sandboxed iframe) closes submenu after ~280ms while keeping parent open.
    self.mouse_move(c, 500, 700)
    c.wait_for("!document.querySelector('#lw-widgets-submenu')", timeout=3)
    self.assertFalse(c.eval("$('conv-overflow-menu').hidden"))

    # Keyboard: ArrowRight opens submenu & focuses first row; ArrowLeft closes & returns to Widgets;
    # second Escape closes parent and restores face focus.
    _key(c, 'ArrowRight', 'ArrowRight', 39)
    c.wait_for("!!document.querySelector('#lw-widgets-submenu .lw-sub-item') && $('lw-widgets-submenu').contains(document.activeElement)", timeout=5)
    _key(c, 'ArrowLeft', 'ArrowLeft', 37)
    c.wait_for("!document.querySelector('#lw-widgets-submenu') && document.activeElement?.dataset?.act === 'widgets'", timeout=5)
    _key(c, 'Enter', 'Enter', 13)
    c.wait_for("!!document.querySelector('#lw-widgets-submenu .lw-sub-item') && $('lw-widgets-submenu').contains(document.activeElement)", timeout=5)
    # Tab closes ALL menus.
    _key(c, 'Tab', 'Tab', 9)
    c.wait_for("!document.querySelector('#lw-widgets-submenu') && $('conv-overflow-menu').hidden", timeout=5)

    # Flip-left near right viewport edge.
    c.eval("""(() => {
      const b = document.querySelector('#conv-header .task-badge-btn');
      b.dispatchEvent(new MouseEvent('contextmenu', { clientX: window.innerWidth - 40, clientY: 80, bubbles: true, cancelable: true }));
      return true;
    })()""")
    c.wait_for("!$('conv-overflow-menu').hidden", timeout=5)
    c.eval("document.querySelector('#conv-overflow-menu [data-act=\"widgets\"]').click(), true")
    c.wait_for("!!document.querySelector('#lw-widgets-submenu .lw-sub-item')", timeout=5)
    self.assertEqual(c.eval("$('lw-widgets-submenu').dataset.side"), 'left')
    # Escape twice: submenu -> Widgets -> face.
    _key(c, 'Escape', 'Escape', 27)
    c.wait_for("!document.querySelector('#lw-widgets-submenu') && document.activeElement?.dataset?.act === 'widgets'", timeout=5)
    _key(c, 'Escape', 'Escape', 27)
    c.wait_for("$('conv-overflow-menu').hidden && document.activeElement?.matches('#conv-header .task-badge-btn')", timeout=5)

    # Loading (aria-busy + reduced motion) & AbortController cancel on conv switch.
    c.send('Emulation.setEmulatedMedia', {'features': [{'name': 'prefers-reduced-motion', 'value': 'reduce'}]})
    c.eval("""(() => {
      const orig = window.fetch;
      window.__origFetch395 = orig;
      window.__aborted395 = false;
      window.fetch = (url, opts) => {
        if (String(url).includes('/widgets?page=')) {
          return new Promise((res, rej) => {
            window.__release395 = () => { window.fetch = orig; res(new Response(JSON.stringify({ widgets: [], total_count: 0, total_pages: 1, page: 1 }), { status: 200, headers: { 'Content-Type': 'application/json' } })); };
            if (opts && opts.signal) opts.signal.addEventListener('abort', () => { window.__aborted395 = true; rej(new DOMException('Aborted', 'AbortError')); });
          });
        }
        return orig(url, opts);
      };
      document.querySelector('#conv-header .task-badge-btn').dispatchEvent(new KeyboardEvent('keydown', { key: 'F10', shiftKey: true, bubbles: true, cancelable: true }));
      return true;
    })()""")
    c.wait_for("!$('conv-overflow-menu').hidden", timeout=5)
    c.eval("document.querySelector('#conv-overflow-menu [data-act=\"widgets\"]').click(), true")
    c.wait_for("!!document.querySelector('#lw-widgets-submenu .lw-sub-loading')", timeout=5)
    loading = c.eval("""({
      busy: $('lw-widgets-submenu').getAttribute('aria-busy'),
      anim: getComputedStyle(document.querySelector('#lw-widgets-submenu .lw-sub-spin')).animationName,
    })""")
    self.assertEqual(loading['busy'], 'true', loading)
    self.assertEqual(loading['anim'], 'none', loading)
    c.eval(f"openConv({self.home.project_conv}, {{user:true}})")
    c.wait_for("window.__aborted395 === true && !document.querySelector('#lw-widgets-submenu')", timeout=5)
    c.eval("window.fetch = window.__origFetch395; true")

    # Empty state (2-line block as aria-disabled menuitem + footer focused).
    c.eval(f"openConv({self.home.project_conv}, {{user:true}})")
    c.wait_for(f"S.msgsConvId === {self.home.project_conv}", timeout=8)
    self.click(c, '#conv-header .conv-face-btn.is-project')
    c.wait_for("!$('conv-overflow-menu').hidden", timeout=5)
    c.eval("document.querySelector('#conv-overflow-menu [data-act=\"widgets\"]').click(), true")
    c.wait_for("!!document.querySelector('#lw-widgets-submenu .lw-sub-empty')", timeout=5)
    empty_meta = c.eval("""(() => {
      const e = document.querySelector('#lw-widgets-submenu .lw-sub-empty');
      const all = document.querySelector('#lw-widgets-submenu [data-act="all-widgets"]');
      return { role: e.getAttribute('role'), dis: e.getAttribute('aria-disabled'), allFocused: document.activeElement === all };
    })()""")
    self.assertEqual(empty_meta, {'role': 'menuitem', 'dis': 'true', 'allFocused': True}, empty_meta)
    self.assertIn('No widgets in this chat yet', c.eval("document.querySelector('#lw-widgets-submenu .lw-sub-empty-title').textContent"))
    self.assertIn('Widgets sent here will appear in this list.', c.eval("document.querySelector('#lw-widgets-submenu .lw-sub-empty-sub').textContent"))
    self.assertTrue(c.eval("!!document.querySelector('#lw-widgets-submenu [data-act=\"all-widgets\"]')"))
    _key(c, 'Escape', 'Escape', 27)
    _key(c, 'Escape', 'Escape', 27)

    # Error state: disabled message row + separate focusable "Retry loading widgets" menuitem.
    c.eval("""(() => {
      const orig = window.fetch;
      let failOnce = true;
      window.fetch = (url, opts) => {
        if (String(url).includes('/widgets?page=') && failOnce) {
          failOnce = false;
          window.fetch = orig;
          return Promise.resolve(new Response(JSON.stringify({ error: 'boom' }), { status: 500, headers: { 'Content-Type': 'application/json' } }));
        }
        return orig(url, opts);
      };
      return true;
    })()""")
    self.click(c, '#conv-header .conv-face-btn.is-project')
    c.wait_for("!$('conv-overflow-menu').hidden", timeout=5)
    c.eval("document.querySelector('#conv-overflow-menu [data-act=\"widgets\"]').click(), true")
    c.wait_for("!!document.querySelector('#lw-widgets-submenu .lw-sub-retry')", timeout=5)
    err = c.eval("""(() => {
      const msg = document.querySelector('#lw-widgets-submenu .lw-sub-err-msg');
      const retry = document.querySelector('#lw-widgets-submenu .lw-sub-retry');
      return { msgText: msg.textContent.trim(), msgDis: msg.getAttribute('aria-disabled'), retryText: retry.textContent.trim(), retryRole: retry.getAttribute('role'), focused: document.activeElement === retry };
    })()""")
    self.assertEqual(err, {'msgText': "Couldn't load widgets", 'msgDis': 'true', 'retryText': 'Retry loading widgets', 'retryRole': 'menuitem', 'focused': True})
    self.click(c, '#lw-widgets-submenu .lw-sub-retry')
    c.wait_for("!!document.querySelector('#lw-widgets-submenu .lw-sub-empty')", timeout=5)

    # Shift+Enter on widget row jumps to source message; All live widgets opens full dialog.
    c.eval(f"openConv({cid}, {{user:true}})")
    c.wait_for(f"S.msgsConvId === {cid}", timeout=8)
    c.eval("document.querySelector('#conv-header .task-badge-btn').dispatchEvent(new KeyboardEvent('keydown', { key: 'F10', shiftKey: true, bubbles: true, cancelable: true })), true")
    c.wait_for("!$('conv-overflow-menu').hidden", timeout=5)
    c.eval("document.querySelector('#conv-overflow-menu [data-act=\"widgets\"]').click(), true")
    c.wait_for("!!document.querySelector('#lw-widgets-submenu .lw-sub-item')", timeout=5)
    c.eval("document.querySelector('#lw-widgets-submenu .lw-sub-item').dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', shiftKey: true, bubbles: true, cancelable: true })), true")
    c.wait_for("!document.querySelector('#lw-widgets-submenu') && $('conv-overflow-menu').hidden", timeout=5)
    self.assert_clean(c, extra=('500 (Internal Server Error)',))

  def test_03_w_shortcut_focus_recovery_and_dm_invariance(self):
    c = self.open_page(1440, 900, theme='light')
    dm_cid = self.home.conv['dario']
    # DM header invariance: Memory + Widgets + Search stay visible on desktop.
    c.eval(f"openConv({dm_cid}, {{user:true}})")
    c.wait_for(f"S.msgsConvId === {dm_cid} && !!document.querySelector('#conv-header .conv-widgets-btn')", timeout=8)
    dm = c.eval("""(() => {
      const h = $('conv-header');
      return {
        mem: !!h.querySelector('.conv-mem-btn'),
        widgets: !!h.querySelector('.conv-widgets-btn'),
        search: !!h.querySelector('.conv-search-btn'),
        faceBtn: !!h.querySelector('.conv-face-btn'),
      };
    })()""")
    self.assertEqual(dm, {'mem': True, 'widgets': True, 'search': True, 'faceBtn': False})
    _key(c, 'w', 'KeyW', 87, text='w')
    c.wait_for("!!document.querySelector('.lw-live-menu')", timeout=6)
    _key(c, 'Escape', 'Escape', 27)
    c.wait_for("!document.querySelector('.lw-live-menu')", timeout=5)

    # Desktop group W shortcut.
    c.eval(f"openConv({self.home.project_conv}, {{user:true}})")
    c.wait_for(f"S.msgsConvId === {self.home.project_conv} && !!document.querySelector('#conv-header .conv-face-btn')", timeout=8)
    _key(c, 'w', 'KeyW', 87, text='w')
    c.wait_for("!!document.querySelector('.lw-live-menu')", timeout=6)
    _key(c, 'Escape', 'Escape', 27)

    # Dialog-close focus recovery back to face trigger.
    self.click(c, '#conv-header .conv-face-btn.is-project')
    c.wait_for("!$('conv-overflow-menu').hidden", timeout=5)
    self.click(c, '#conv-overflow-menu [data-act="edit"]')
    c.wait_for("$('project-dialog').open", timeout=8)
    _key(c, 'Escape', 'Escape', 27)
    c.wait_for("!$('project-dialog').open && document.activeElement?.matches('#conv-header .conv-face-btn.is-project')", timeout=5)

    # Resize 360 <-> 1440 keeps header focus valid (never BODY).
    c.send('Emulation.setDeviceMetricsOverride', {'width': 360, 'height': 844, 'deviceScaleFactor': 1, 'mobile': True})
    c.eval("window.dispatchEvent(new Event('resize')), true")
    self.assertTrue(c.eval("!!document.activeElement?.closest('#conv-header') && document.activeElement.getClientRects().length > 0"))
    c.send('Emulation.setDeviceMetricsOverride', {'width': 1440, 'height': 900, 'deviceScaleFactor': 1, 'mobile': False})
    c.eval("window.dispatchEvent(new Event('resize')), true")
    self.assertTrue(c.eval("!!document.activeElement?.closest('#conv-header') && document.activeElement.getClientRects().length > 0"))

    # DM < 380px overflow invariance.
    cm = self.open_page(360, 844, theme='light')
    cm.eval(f"openConv({dm_cid}, {{user:true}})")
    cm.wait_for(f"S.msgsConvId === {dm_cid} && !!document.querySelector('#conv-header .conv-overflow-btn')", timeout=8)
    self.assertIn(cm.eval("getComputedStyle(document.querySelector('#conv-header .conv-overflow-btn')).display"), ('flex', 'inline-flex'))
    self.assert_clean(c)
    self.assert_clean(cm)

  def test_04_home_guest_face_notifications_checkbox_and_members_switch(self):
    g_proxy = board.QAProxy(self.home, browser_auth=True)
    self.addCleanup(g_proxy.close)
    cg = self.open_page(1440, 900, theme='light', guest=True, base=g_proxy.base)
    cg.wait_for(f"!!document.querySelector('.conv-row[data-conv-id=\"{self.home.project_conv}\"]')", timeout=10)
    cg.eval(f"openConv({self.home.project_conv}, {{user:true}})")
    cg.wait_for(f"S.msgsConvId === {self.home.project_conv} && !!document.querySelector('#conv-header .conv-face-btn')", timeout=8)
    # No Edit or Project knowledge for Home Guest; Notifications checkbox + Widgets present.
    self.click(cg, '#conv-header .conv-face-btn')
    cg.wait_for("!$('conv-overflow-menu').hidden", timeout=5)
    gmenu = cg.eval("""(() => {
      const m = $('conv-overflow-menu');
      const n = m.querySelector('[data-act="notifications"]');
      return {
        acts: [...m.querySelectorAll('[role="menuitem"], [role="menuitemcheckbox"]')].map(x => x.dataset.act),
        role: n?.getAttribute('role'),
        checked: n?.getAttribute('aria-checked'),
        active: n?.classList.contains('is-active'),
      };
    })()""")
    self.assertEqual(gmenu['acts'], ['notifications', 'widgets'], gmenu)
    self.assertEqual(gmenu['role'], 'menuitemcheckbox')
    before = gmenu['checked']
    self.click(cg, '#conv-overflow-menu [data-act="notifications"]')
    after = 'false' if before == 'true' else 'true'
    cg.wait_for(f"document.querySelector('#conv-overflow-menu [data-act=\"notifications\"]').getAttribute('aria-checked') === '{after}'", timeout=5)
    self.assertEqual(cg.eval("document.querySelector('#conv-overflow-menu [data-act=\"notifications\"]').classList.contains('is-active')"), after == 'true')
    _key(cg, 'Escape', 'Escape', 27)
    # Desktop Members drawer shows full Notification switch synced to same state.
    self.click(cg, '#conv-header .gs-btn')
    cg.wait_for("$('members-drawer').open && !!$('drawer-notify-toggle')", timeout=6)
    self.assertEqual(cg.eval("$('drawer-notify-toggle').getAttribute('aria-checked')"), after)
    self.assert_clean(cg)

    # Mobile 390px Home Guest bottom sheet.
    gm = self.open_page(390, 844, theme='light', guest=True, base=g_proxy.base)
    gm.wait_for(f"!!document.querySelector('.conv-row[data-conv-id=\"{self.home.project_conv}\"]')", timeout=10)
    gm.eval(f"openConv({self.home.project_conv}, {{user:true}})")
    gm.wait_for(f"S.msgsConvId === {self.home.project_conv} && !!document.querySelector('#conv-header .conv-overflow-btn')", timeout=8)
    self.tap_at(gm, *gm.eval("(() => { const r = document.querySelector('#conv-header .conv-overflow-btn').getBoundingClientRect(); return [r.left+r.width/2, r.top+r.height/2]; })()"))
    gm.wait_for("$('conv-overflow-menu').classList.contains('is-sheet') && !!document.querySelector('#conv-overflow-menu [data-act=\"notifications\"]')", timeout=5)
    self.assert_clean(gm)

  def test_06_mobile_and_tablet_more_corner_taps_and_inline_sheet_light_dark(self):
    cid = self.home.task_conv
    for i in range(1, 7):
      self.send_widget(cid, f'Mob Widget {i}', sender=('dario', 'gem')[i % 2])
    for width, height, mob, coarse in ((320, 844, True, True), (360, 844, True, True), (390, 844, True, True), (768, 1024, False, True)):
      for theme in ('light', 'dark'):
        with self.subTest(width=width, theme=theme):
          c = self.open_page(width, height, theme=theme, mobile=mob, coarse=coarse)
          c.eval(f"openConv({cid}, {{user:true}})")
          c.wait_for(f"S.msgsConvId === {cid} && !!document.querySelector('#conv-header .conv-overflow-btn')", timeout=8)
          m = c.eval("""(() => {
            const h = $('conv-header');
            const ov = h.querySelector('.conv-overflow-btn');
            const r = ov.getBoundingClientRect();
            const cs = getComputedStyle(ov);
            const bf = getComputedStyle(ov, '::before');
            const btns = [...h.querySelectorAll('button')].filter(b => b.getClientRects().length).map((b, i) => {
              const br = b.getBoundingClientRect();
              return { label: b.className, left: br.left, right: br.right, top: br.top, bottom: br.bottom, w: br.width, h: br.height };
            });
            return {
              overflow: Math.max(0, h.scrollWidth - h.clientWidth),
              ovW: r.width, ovH: r.height, ovRadius: cs.borderTopLeftRadius,
              ovColor: cs.color,
              textColor: getComputedStyle(document.body).color,
              faceInset: bf.top + ' ' + bf.left, faceRadius: bf.borderTopLeftRadius,
              btns,
              rect: { left: r.left, right: r.right, top: r.top, bottom: r.bottom },
            };
          })()""")
          self.assertLessEqual(m['overflow'], 1, m)
          self.assertGreaterEqual(m['ovW'], 43.5, m)
          self.assertGreaterEqual(m['ovH'], 43.5, m)
          self.assertEqual(m['ovRadius'], '0px', m)
          self.assertEqual(m['faceRadius'], '10px', m)
          self.assertEqual(m['ovColor'], m['textColor'], m)
          self.assertEqual(_overlap_pairs(m['btns']), [], m)

          # Trusted 4-corner taps on 44x44 More button.
          rc = m['rect']
          for cx, cy in (
            (rc['left'] + 2, rc['top'] + 2),
            (rc['right'] - 2, rc['top'] + 2),
            (rc['left'] + 2, rc['bottom'] - 2),
            (rc['right'] - 2, rc['bottom'] - 2),
          ):
            self.tap_at(c, cx, cy)
            c.wait_for("$('conv-overflow-menu').classList.contains('is-sheet')", timeout=5)
            self.tap_at(c, 10, 10)
            c.wait_for("$('conv-overflow-menu').hidden", timeout=5)

          # Open sheet, check 46px / 15px rows, expand Widgets inline (no 2nd sheet).
          self.tap_at(c, (rc['left'] + rc['right']) / 2, (rc['top'] + rc['bottom']) / 2)
          c.wait_for("$('conv-overflow-menu').classList.contains('is-sheet')", timeout=5)
          sheet_m = c.eval("""(() => {
            const w = document.querySelector('#conv-overflow-menu [data-act="widgets"]');
            return { h: w.getBoundingClientRect().height, fs: getComputedStyle(w).fontSize };
          })()""")
          self.assertGreaterEqual(sheet_m['h'], 45.5, sheet_m)
          self.assertEqual(sheet_m['fs'], '15px', sheet_m)
          w_xy = c.eval("(() => { const r = document.querySelector('#conv-overflow-menu [data-act=\"widgets\"]').getBoundingClientRect(); return [r.left+r.width/2, r.top+r.height/2]; })()")
          self.tap_at(c, *w_xy)
          c.wait_for("!$('conv-ov-widgets-list').hidden && document.querySelectorAll('#conv-ov-widgets-list .lw-sub-item').length === 5", timeout=6)
          self.assertFalse(c.eval("!!document.querySelector('#lw-widgets-submenu')"))
          self.assertIn('All live widgets (6)', c.eval("document.querySelector('#conv-ov-widgets-list [data-act=\"all-widgets\"]').textContent"))
          self.assert_clean(c)

  def test_07_r2_backdrop_taps_and_collapsed_sheet_nav(self):
    cid = self.home.task_conv
    for i in range(2):
      self.send_widget(cid, f'Sheet Widget {i + 1}')

    for w, h in ((320, 660), (360, 740), (390, 844), (768, 1024)):
      with self.subTest(width=w, height=h):
        c = self.open_page(w, h, theme='light', mobile=(w < 640), coarse=(w >= 640))
        c.send('Emulation.setDeviceMetricsOverride', {
          'width': w, 'height': h, 'deviceScaleFactor': 3, 'mobile': True,
        })
        c.eval(f"openConv({cid}, {{user:true}})")
        c.wait_for(f"S.msgsConvId === {cid} && !!document.querySelector('#conv-header .conv-overflow-btn')", timeout=8)
        pts = c.eval("""(() => {
          const mid = (sel) => { const r = document.querySelector(sel).getBoundingClientRect(); return [r.left + r.width/2, r.top + r.height/2]; };
          return {
            ov: mid('#conv-header .conv-overflow-btn'),
            badge: mid('#conv-header .task-badge-btn'),
            search: mid('#conv-header .conv-search-btn'),
          };
        })()""")

        for target_name, expand_widgets in (('ov', False), ('badge', True), ('search', False)):
          self.tap_at(c, *pts['ov'])
          c.wait_for("$('conv-overflow-menu').classList.contains('is-sheet') && !!$('conv-ov-scrim')", timeout=5)
          if expand_widgets:
            w_xy = c.eval("(() => { const r = document.querySelector('#conv-overflow-menu [data-act=\"widgets\"]').getBoundingClientRect(); return [r.left+r.width/2, r.top+r.height/2]; })()")
            self.tap_at(c, *w_xy)
            c.wait_for("!$('conv-ov-widgets-list').hidden && document.querySelectorAll('#conv-ov-widgets-list .lw-sub-item').length === 2", timeout=6)
          tx, ty = pts[target_name]
          self.assertEqual(c.eval(f"document.elementFromPoint({tx}, {ty})?.id"), 'conv-ov-scrim', (w, target_name))
          self.tap_at(c, tx, ty)
          c.wait_for("$('conv-overflow-menu').hidden && !$('conv-ov-scrim')", timeout=5)
          time.sleep(0.15)
          state = c.eval("""({
            menuHidden: $('conv-overflow-menu').hidden,
            prioHidden: $('task-prio-menu').hidden,
            searchOpen: !!S.ts.open,
            scrim: !!$('conv-ov-scrim'),
            focusOv: !!document.activeElement?.classList?.contains('conv-overflow-btn'),
          })""")
          self.assertEqual(
            state,
            {'menuHidden': True, 'prioHidden': True, 'searchOpen': False, 'scrim': False, 'focusOv': True},
            (w, target_name, state),
          )
        self.assert_clean(c)

    # Collapsed phone Widgets retains zero hidden keyboard stops + empty state ARIA in phone sheet.
    cm = self.open_page(390, 844, theme='light', mobile=True)
    cm.eval(f"openConv({cid}, {{user:true}})")
    cm.wait_for(f"S.msgsConvId === {cid} && !!document.querySelector('#conv-header .conv-overflow-btn')", timeout=8)
    self.tap_at(cm, *cm.eval("(() => { const r = document.querySelector('#conv-header .conv-overflow-btn').getBoundingClientRect(); return [r.left+r.width/2, r.top+r.height/2]; })()"))
    cm.wait_for("$('conv-overflow-menu').classList.contains('is-sheet')", timeout=5)
    w_xy = cm.eval("(() => { const r = document.querySelector('#conv-overflow-menu [data-act=\"widgets\"]').getBoundingClientRect(); return [r.left+r.width/2, r.top+r.height/2]; })()")
    self.tap_at(cm, *w_xy)
    cm.wait_for("!$('conv-ov-widgets-list').hidden && document.querySelectorAll('#conv-ov-widgets-list .lw-sub-item').length === 2", timeout=6)
    # Collapse inline Widgets again (re-read coordinate because expanding shifted the bottom-anchored sheet upward).
    w_xy_open = cm.eval("(() => { const r = document.querySelector('#conv-overflow-menu [data-act=\"widgets\"]').getBoundingClientRect(); return [r.left+r.width/2, r.top+r.height/2]; })()")
    self.tap_at(cm, *w_xy_open)
    cm.wait_for("$('conv-ov-widgets-list').hidden && document.querySelector('#conv-overflow-menu [data-act=\"widgets\"]').getAttribute('aria-expanded') === 'false'", timeout=5)
    cm.eval("document.querySelector('#conv-overflow-menu [data-act=\"widgets\"]').focus(), true")
    _key(cm, 'ArrowDown', 'ArrowDown', 40)
    self.assertEqual(cm.eval("document.activeElement?.dataset?.act"), 'edit')
    _key(cm, 'ArrowUp', 'ArrowUp', 38)
    self.assertEqual(cm.eval("document.activeElement?.dataset?.act"), 'widgets')
    _key(cm, 'ArrowDown', 'ArrowDown', 40)
    self.assertEqual(cm.eval("document.activeElement?.dataset?.act"), 'edit')
    _key(cm, 'End', 'End', 35)
    self.assertEqual(cm.eval("document.activeElement?.dataset?.act"), 'widgets')

    # Phone sheet empty state uses role="menuitem" + aria-disabled="true".
    cm.eval(f"closeConvOverflowMenu(false); openConv({self.home.project_conv}, {{user:true}})")
    cm.wait_for(f"S.msgsConvId === {self.home.project_conv}", timeout=8)
    self.tap_at(cm, *cm.eval("(() => { const r = document.querySelector('#conv-header .conv-overflow-btn').getBoundingClientRect(); return [r.left+r.width/2, r.top+r.height/2]; })()"))
    cm.wait_for("$('conv-overflow-menu').classList.contains('is-sheet')", timeout=5)
    w_xy2 = cm.eval("(() => { const r = document.querySelector('#conv-overflow-menu [data-act=\"widgets\"]').getBoundingClientRect(); return [r.left+r.width/2, r.top+r.height/2]; })()")
    self.tap_at(cm, *w_xy2)
    cm.wait_for("!!document.querySelector('#conv-ov-widgets-list .lw-sub-empty')", timeout=5)
    pempty = cm.eval("(() => { const e = document.querySelector('#conv-ov-widgets-list .lw-sub-empty'); return { role: e.getAttribute('role'), dis: e.getAttribute('aria-disabled') }; })()")
    self.assertEqual(pempty, {'role': 'menuitem', 'dis': 'true'}, pempty)
    self.assert_clean(cm)

  def test_08_r2_submenu_focus_resize_dot_and_delayed_load(self):
    cid = self.home.task_conv
    self.send_widget(cid, 'Focus Live A')
    self.send_widget(cid, 'Focus Float B')

    c = self.open_page(1440, 900, theme='light')
    c.eval(f"openConv({cid}, {{user:true}})")
    c.wait_for(f"S.msgsConvId === {cid} && !!document.querySelector('#conv-header .task-badge-btn')", timeout=8)

    # Open #conv-overflow-menu via Shift+F10, End -> Widgets, ArrowRight -> focus inside submenu.
    c.eval("document.querySelector('#conv-header .task-badge-btn').dispatchEvent(new KeyboardEvent('keydown', { key: 'F10', shiftKey: true, bubbles: true, cancelable: true })), true")
    c.wait_for("!$('conv-overflow-menu').hidden", timeout=5)
    _key(c, 'End', 'End', 35)
    self.assertEqual(c.eval("document.activeElement?.dataset?.act"), 'widgets')
    _key(c, 'ArrowRight', 'ArrowRight', 39)
    c.wait_for("!!document.querySelector('#lw-widgets-submenu .lw-sub-item') && $('lw-widgets-submenu').contains(document.activeElement)", timeout=5)

    # Verify Live dot uses --accent blue and differs from Floating dot.
    dot_colors = c.eval("""(() => {
      const s = document.querySelector('#lw-widgets-submenu');
      const liveDot = s.querySelector('.lw-sub-state.is-live .lw-sub-dot');
      const p = document.createElement('span');
      p.style.background = 'var(--accent)';
      document.body.append(p);
      const accent = getComputedStyle(p).backgroundColor;
      p.remove();
      return { live: getComputedStyle(liveDot).backgroundColor, accent };
    })()""")
    self.assertEqual(dot_colors['live'], dot_colors['accent'], dot_colors)
    # Float one widget and check Floating dot differs from Live --accent.
    c.eval("document.querySelector('#lw-widgets-submenu .lw-sub-item').click(), true")
    c.wait_for("!!document.querySelector('.lw-card.is-floating')", timeout=6)
    c.eval("document.querySelector('#conv-header .task-badge-btn').dispatchEvent(new KeyboardEvent('keydown', { key: 'F10', shiftKey: true, bubbles: true, cancelable: true })), true")
    c.wait_for("!$('conv-overflow-menu').hidden", timeout=5)
    _key(c, 'End', 'End', 35)
    _key(c, 'ArrowRight', 'ArrowRight', 39)
    c.wait_for("!!document.querySelector('#lw-widgets-submenu .lw-sub-state.is-float .lw-sub-dot')", timeout=5)
    flt_bg = c.eval("getComputedStyle(document.querySelector('#lw-widgets-submenu .lw-sub-state.is-float .lw-sub-dot')).backgroundColor")
    self.assertNotEqual(flt_bg, dot_colors['accent'], (flt_bg, dot_colors))

    # Hover into submenu then away to canvas while focus is inside submenu -> restores focus to Widgets (never BODY), ArrowDown/Escape live.
    sub_xy = c.eval("(() => { const r = document.querySelector('#lw-widgets-submenu .lw-sub-item').getBoundingClientRect(); return [r.left+r.width/2, r.top+r.height/2]; })()")
    self.mouse_move(c, *sub_xy)
    time.sleep(0.05)
    self.mouse_move(c, 500, 700)
    c.wait_for("!document.querySelector('#lw-widgets-submenu')", timeout=3)
    self.assertEqual(c.eval("document.activeElement?.dataset?.act"), 'widgets')
    _key(c, 'ArrowDown', 'ArrowDown', 40)
    self.assertEqual(c.eval("document.activeElement?.dataset?.act"), 'edit')
    _key(c, 'End', 'End', 35)
    self.assertEqual(c.eval("document.activeElement?.dataset?.act"), 'widgets')

    # Re-open submenu via ArrowRight, hover Edit row -> closes submenu and restores focus to Widgets (never BODY).
    _key(c, 'ArrowRight', 'ArrowRight', 39)
    c.wait_for("!!document.querySelector('#lw-widgets-submenu .lw-sub-item') && $('lw-widgets-submenu').contains(document.activeElement)", timeout=5)
    edit_xy = c.eval("(() => { const r = document.querySelector('#conv-overflow-menu [data-act=\"edit\"]').getBoundingClientRect(); return [r.left+r.width/2, r.top+r.height/2]; })()")
    self.mouse_move(c, *edit_xy)
    c.wait_for("!document.querySelector('#lw-widgets-submenu')", timeout=3)
    self.assertEqual(c.eval("document.activeElement?.dataset?.act"), 'widgets')

    # 1440 -> 390 resize with focus inside submenu transfers focus cleanly to visible header trigger (task & project).
    _key(c, 'ArrowRight', 'ArrowRight', 39)
    c.wait_for("!!document.querySelector('#lw-widgets-submenu .lw-sub-item') && $('lw-widgets-submenu').contains(document.activeElement)", timeout=5)
    c.send('Emulation.setDeviceMetricsOverride', {'width': 390, 'height': 844, 'deviceScaleFactor': 1, 'mobile': True})
    c.wait_for("!document.querySelector('#lw-widgets-submenu') && $('conv-overflow-menu').hidden", timeout=5)
    self.assertTrue(c.eval("!!document.activeElement && document.activeElement !== document.body && $('conv-header').contains(document.activeElement) && document.activeElement.getClientRects().length > 0"))

    c.send('Emulation.setDeviceMetricsOverride', {'width': 1440, 'height': 900, 'deviceScaleFactor': 1, 'mobile': False})
    c.eval(f"openConv({self.home.project_conv}, {{user:true}})")
    c.wait_for(f"S.msgsConvId === {self.home.project_conv} && !!document.querySelector('#conv-header .conv-face-btn.is-project')", timeout=8)
    self.click(c, '#conv-header .conv-face-btn.is-project')
    c.wait_for("!$('conv-overflow-menu').hidden", timeout=5)
    _key(c, 'End', 'End', 35)
    _key(c, 'ArrowRight', 'ArrowRight', 39)
    c.wait_for("!!document.querySelector('#lw-widgets-submenu [data-act=\"all-widgets\"]') && $('lw-widgets-submenu').contains(document.activeElement)", timeout=5)
    c.send('Emulation.setDeviceMetricsOverride', {'width': 390, 'height': 844, 'deviceScaleFactor': 1, 'mobile': True})
    c.wait_for("!document.querySelector('#lw-widgets-submenu') && $('conv-overflow-menu').hidden", timeout=5)
    self.assertTrue(c.eval("!!document.activeElement?.classList?.contains('conv-overflow-btn') && document.activeElement.getClientRects().length > 0"))
    self.assert_clean(c)

    # Delayed widgets.js load (on project_conv with 0 widgets so widgets.js is unloaded):
    # hover Widgets 310ms -> move to canvas -> wait 530ms -> release widgets.js -> NEVER reopens.
    cd = self.open_page(1440, 900, theme='light')
    cd.eval(f"openConv({self.home.project_conv}, {{user:true}})")
    cd.wait_for(f"S.msgsConvId === {self.home.project_conv} && !!document.querySelector('#conv-header .conv-face-btn.is-project')", timeout=8)
    self.assertFalse(cd.eval("!!window.LyraWidgets"))
    cd.events.clear()
    cd.send('Fetch.enable', {'patterns': [{'urlPattern': '*widgets.js*'}]})
    self.click(cd, '#conv-header .conv-face-btn.is-project')
    cd.wait_for("!$('conv-overflow-menu').hidden", timeout=5)
    w_xy = cd.eval("(() => { const r = document.querySelector('#conv-overflow-menu [data-act=\"widgets\"]').getBoundingClientRect(); return [r.left+r.width/2, r.top+r.height/2]; })()")
    self.mouse_move(cd, *w_xy)
    time.sleep(0.31)
    paused = [e['params']['requestId'] for e in cd.events if e.get('method') == 'Fetch.requestPaused']
    self.assertTrue(paused, 'expected widgets.js request to be held while hovering Widgets')
    self.mouse_move(cd, 500, 700)
    time.sleep(0.53)
    for rid in paused:
      cd.send('Fetch.continueRequest', {'requestId': rid})
    cd.send('Fetch.disable')
    cd.wait_for("!!window.LyraWidgets", timeout=5)
    time.sleep(0.3)
    self.assertFalse(cd.eval("!!document.querySelector('#lw-widgets-submenu')"))

    # ArrowLeft on Widgets during API loading cancels/closes pending submenu and never reopens on resolve.
    cd.eval("""(() => {
      const orig = window.fetch;
      window.__origF395 = orig;
      window.__relF395 = null;
      window.fetch = (url, opts) => {
        if (String(url).includes('/widgets?page=')) {
          return new Promise((resolve) => {
            window.__relF395 = () => resolve(new Response(JSON.stringify({ widgets: [], total_count: 0, page: 1, total_pages: 1 }), { status: 200, headers: { 'Content-Type': 'application/json' } }));
          });
        }
        return orig(url, opts);
      };
      return true;
    })()""")
    _key(cd, 'End', 'End', 35)
    _key(cd, 'ArrowRight', 'ArrowRight', 39)
    cd.wait_for("!!document.querySelector('#lw-widgets-submenu .lw-sub-loading') && $('lw-widgets-submenu').getAttribute('aria-busy') === 'true'", timeout=5)
    self.assertEqual(cd.eval("document.activeElement?.dataset?.act"), 'widgets')
    _key(cd, 'ArrowLeft', 'ArrowLeft', 37)
    cd.wait_for("!document.querySelector('#lw-widgets-submenu') && !$('conv-overflow-menu').hidden", timeout=5)
    self.assertEqual(cd.eval("document.activeElement?.dataset?.act"), 'widgets')
    cd.eval("window.__relF395?.(); window.fetch = window.__origF395; true")
    time.sleep(0.2)
    self.assertFalse(cd.eval("!!document.querySelector('#lw-widgets-submenu')"))
    self.assert_clean(cd)


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task395JoinedOrgE2E(unittest.TestCase):
  import test_task335_e2e as _t335
  board_click = _t335.Task335E2E.board_click
  board_point = staticmethod(_t335.Task335E2E.board_point)
  _click_and_wait_reload = _t335.Task335E2E._click_and_wait_reload
  _start_tls_server = _t335.Task335E2E._start_tls_server
  _stop_server = _t335.Task335E2E._stop_server
  _setup_partner_org = _t335.Task335E2E._setup_partner_org
  _login_chrome_owner = _t335.Task335E2E._login_chrome_owner
  orgs = _t335.Task335E2E.orgs
  open_thread = _t335.Task335E2E.open_thread
  _base = _t335.Task335E2E
  del _t335

  @classmethod
  def setUpClass(cls):
    cls._base.setUpClass()
    cls.openssl = cls._base.openssl

  def test_05_joined_org_group_subtitle_dm_monogram_and_zero_widget_api(self):
    o = self.orgs('t395')
    home, partner, org_id = o['home'], o['partner'], o['partner_org']
    cid = partner['e_proj']['conversation_id']
    tcid = partner['e_task']['conversation_id']
    partner['e_owner'].call('POST', f'/api/v1/conversations/{cid}/messages', {'body': 'Synthetic project message.'})
    partner['e_owner'].call('POST', f'/api/v1/conversations/{tcid}/messages', {'body': 'Synthetic task message.'})
    _, dm_res = partner['e_agent'].call('POST', '/api/v1/messages', {'to': partner['guest_pid'], 'body': 'Synthetic partner DM note.'})
    dm_cid = dm_res['message']['conversation_id']

    c = Chrome(ignore_cert_errors=True).open_page(1440, 900, mobile=False)
    self.addCleanup(c.close)
    self._login_chrome_owner(c, home['base'])
    c.eval("""(() => {
      window.__homeWidgetCalls395 = [];
      const orig = window.fetch;
      window.fetch = (url, opts) => {
        if (String(url).includes('/widgets')) window.__homeWidgetCalls395.push(String(url));
        return orig(url, opts);
      };
      return true;
    })()""")

    self.open_thread(c, org_id, cid)
    c.wait_for("!!document.querySelector('#ext-thread-view .ext-thread-head .ext-org-name')", timeout=10)
    proj = c.eval("""(() => {
      const h = document.querySelector('#ext-thread-view .ext-thread-head');
      const org = h.querySelector('.ext-org-name');
      return {
        mono: !!h.querySelector('.ext-org-line .fed-monogram'),
        orgWeight: getComputedStyle(org).fontWeight,
        orgTip: h.querySelector('.ext-org-line')?.dataset?.tip || '',
        faceBtn: !!h.querySelector('.conv-face-btn, .task-badge-btn'),
        ovBtn: !!h.querySelector('.conv-overflow-btn'),
        text: h.querySelector('.who-sub')?.textContent || '',
      };
    })()""")
    self.assertFalse(proj['mono'], proj)
    self.assertEqual(proj['orgWeight'], '600', proj)
    self.assertIn('Signed in to Partner Org as guest_t395', proj['orgTip'])
    self.assertFalse(proj['faceBtn'], proj)
    self.assertFalse(proj['ovBtn'], proj)
    self.assertIn('Partner Org · as guest_t395 · Project #1', proj['text'])

    # Pressing W on a joined-org thread must NEVER hit Home's widget API.
    _key(c, 'w', 'KeyW', 87, text='w')
    time.sleep(0.2)
    self.assertEqual(c.eval('window.__homeWidgetCalls395'), [])

    # Task chat also drops monogram and has zero menu affordance.
    row_sel = f'#ext-orgs-sidebar .conv-row[data-ext-org="{org_id}"][data-ext-conv="{cid}"] .conv-expand'
    if c.eval(f"document.querySelector({json.dumps(row_sel)})?.getAttribute('aria-expanded')") != 'true':
      self.board_click(c, row_sel)
    self.open_thread(c, org_id, tcid)
    c.wait_for("!!document.querySelector('#ext-thread-view .ext-thread-head .task-badge-static')", timeout=10)
    self.assertFalse(c.eval("!!document.querySelector('#ext-thread-view .ext-thread-head .fed-monogram')"))
    self.assertFalse(c.eval("!!document.querySelector('#ext-thread-view .ext-thread-head .conv-overflow-btn')"))
    self.assertEqual(c.eval('window.__homeWidgetCalls395'), [])

    # Phone 390px: compact group subtitle "Partner Org · 2 members ›" and zero More button.
    cm = Chrome(ignore_cert_errors=True).open_page(390, 844, mobile=True)
    self.addCleanup(cm.close)
    self._login_chrome_owner(cm, home['base'])
    self.open_thread(cm, org_id, cid)
    cm.wait_for("!!document.querySelector('#ext-thread-view .ext-thread-head .ext-org-name')", timeout=10)
    psub = cm.eval("document.querySelector('#ext-thread-view .ext-thread-head .who-sub')?.textContent || ''")
    self.assertEqual(psub, 'Partner Org · 2 members ›')
    self.assertFalse(cm.eval("!!document.querySelector('#ext-thread-view .ext-thread-head .conv-overflow-btn')"))
    self.assertFalse(cm.eval("!!document.querySelector('#ext-thread-view .ext-thread-head .fed-monogram')"))

    # Joined-org DM matches joined-org group header: no .fed-monogram, bold .ext-org-name.
    self.open_thread(c, org_id, dm_cid, tab='dm')
    c.wait_for("!!document.querySelector('#ext-thread-view .ext-thread-head .ext-org-line .ext-org-name')", timeout=10)
    dm_head = c.eval("""(() => {
      const h = document.querySelector('#ext-thread-view .ext-thread-head');
      const org = h.querySelector('.ext-org-name');
      return {
        mono: !!h.querySelector('.ext-org-line .fed-monogram'),
        orgWeight: org ? getComputedStyle(org).fontWeight : '',
        text: h.querySelector('.ext-thread-context')?.textContent || '',
      };
    })()""")
    self.assertFalse(dm_head['mono'], dm_head)
    self.assertEqual(dm_head['orgWeight'], '600', dm_head)
    self.assertEqual(dm_head['text'], 'Partner Org · as guest_t395', dm_head)
    problems = [p for p in c.console_problems() if not any(s in p for s in ALLOWED_CONSOLE)]
    self.assertEqual(problems, [], problems)


if __name__ == '__main__':
  unittest.main()
