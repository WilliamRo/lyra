"""Headless Chromium E2E tests for Task #419:
Atrium desktop 1–9 app hotkeys (hover bind/unbind, right-click menu badge,
global 3-state open/raise/minimize cycle) and #help-dialog top-right close icon.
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

import qa_board as board  # noqa: E402
from cdp import CHROME_REQUIRED, Chrome, find_chrome  # noqa: E402

SHOT_DIR = Path(os.environ['TASK419_SHOT_DIR']) if os.environ.get('TASK419_SHOT_DIR') else None


def _press(c, key, code, vk, modifiers=0):
  for typ in ('keyDown', 'keyUp'):
    c.send('Input.dispatchKeyEvent', {
      'type': typ,
      'key': key,
      'code': code,
      'windowsVirtualKeyCode': vk,
      'nativeVirtualKeyCode': vk,
      'modifiers': modifiers,
    })


def _move_to_el(c, selector):
  pt = c.eval(f"""(() => {{
    const el = document.querySelector({json.dumps(selector)});
    if (!el) return null;
    const r = el.getBoundingClientRect();
    return {{ x: r.left + r.width / 2, y: r.top + r.height / 2 }};
  }})()""")
  assert pt is not None, f'element not found: {selector}'
  c.send('Input.dispatchMouseEvent', {'type': 'mouseMoved', 'x': pt['x'], 'y': pt['y']})
  return pt


def _move_away(c):
  c.send('Input.dispatchMouseEvent', {'type': 'mouseMoved', 'x': 400, 'y': 300})


def _right_click_el(c, selector):
  pt = _move_to_el(c, selector)
  c.send('Input.dispatchMouseEvent', {'type': 'mousePressed', 'x': pt['x'], 'y': pt['y'], 'button': 'right', 'clickCount': 1})
  c.send('Input.dispatchMouseEvent', {'type': 'mouseReleased', 'x': pt['x'], 'y': pt['y'], 'button': 'right', 'clickCount': 1})
  return pt


def _click_el(c, selector):
  pt = _move_to_el(c, selector)
  c.send('Input.dispatchMouseEvent', {'type': 'mousePressed', 'x': pt['x'], 'y': pt['y'], 'button': 'left', 'clickCount': 1})
  c.send('Input.dispatchMouseEvent', {'type': 'mouseReleased', 'x': pt['x'], 'y': pt['y'], 'button': 'left', 'clickCount': 1})
  return pt


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task419AtriumHotkeysE2E(unittest.TestCase):
  """Real headless Chromium E2E tests for Task #419."""

  @classmethod
  def setUpClass(cls):
    if not find_chrome():
      raise RuntimeError(CHROME_REQUIRED)

  def setUp(self):
    self.home = board.SeededBoard()
    self.addCleanup(self.home.close)
    self.home.seed()
    self.conv = self.home.task_conv

  def _send_widget(self, title):
    return self.home.agents['dario'].call('POST', f'/api/v1/conversations/{self.conv}/widgets', {
      'html': f'<!doctype html><html><body><p id="w">{title}</p></body></html>',
      'mode': 'live',
      'title': title,
      'summary': f'Summary for {title}.',
      'height_hint': 140,
      'public': {},
    })['message']

  def _api_ops(self, ops):
    cur = self.home.owner.call('GET', '/api/v1/atrium')
    return self.home.owner.call('POST', '/api/v1/atrium/ops', {
      'expected_rev': cur['rev'],
      'ops': ops,
    })

  def _open_page(self, width=1440, height=900, theme='light', coarse=False, wait_cell=True):
    c = Chrome().open_page(width, height, mobile=width < 640 or coarse)
    self.addCleanup(c.close)
    c.send('Emulation.setDeviceMetricsOverride', {
      'width': width, 'height': height, 'deviceScaleFactor': 1, 'mobile': width < 640 or coarse,
    })
    feats = [{'name': 'prefers-color-scheme', 'value': theme}]
    if coarse:
      feats.append({'name': 'pointer', 'value': 'coarse'})
    c.send('Emulation.setEmulatedMedia', {'features': feats})
    c.send('Page.addScriptToEvaluateOnNewDocument', {'source': """
      window.__errs = [];
      window.__csp = [];
      window.addEventListener('error', (e) => window.__errs.push(String(e.message || e.error || e)));
      window.addEventListener('unhandledrejection', (e) => window.__errs.push(String(e.reason || e)));
      document.addEventListener('securitypolicyviolation', (e) => window.__csp.push(e.violatedDirective + ':' + e.blockedURI));
    """})
    name, _, val = self.home.owner.cookie.partition('=')
    c.send('Network.setCookie', {'name': name, 'value': val, 'domain': '127.0.0.1', 'path': '/'})
    c.navigate(self.home.base + '/')
    if wait_cell:
      c.wait_for('!!S.board && !!document.querySelector("#atrium-bar .atrium-cell")', timeout=12)
    else:
      c.wait_for('!!S.board', timeout=12)
    return c

  def _assert_clean(self, c):
    res = c.eval('({ errs: window.__errs || [], csp: window.__csp || [] })')
    self.assertEqual(res['errs'], [], f'console/page errors: {res["errs"]}')
    self.assertEqual(res['csp'], [], f'CSP violations: {res["csp"]}')

  def _save_shot(self, c, filename):
    if os.environ.get('TASK419_SAVE_SHOTS') == '1' and SHOT_DIR is not None:
      SHOT_DIR.mkdir(parents=True, exist_ok=True)
      c.screenshot(SHOT_DIR / filename)

  def test_hover_bind_folder_badge_unbind_and_guards(self):
    m1 = self._send_widget('Alpha App')
    m2 = self._send_widget('Beta App')
    m3 = self._send_widget('Gamma Folder App')
    self._api_ops([
      {'op': 'pin', 'widget_message_id': m1['id'], 'label': 'Alpha App'},
      {'op': 'pin', 'widget_message_id': m2['id'], 'label': 'Beta App'},
      {'op': 'folder_create', 'name': 'Tools', 'temp_id': 'f1'},
      {'op': 'pin', 'widget_message_id': m3['id'], 'label': 'Gamma App', 'folder_id': 'f1'},
    ])
    c = self._open_page()
    sel1 = f'#atrium-bar [data-at-mid="{m1["id"]}"]'
    sel2 = f'#atrium-bar [data-at-mid="{m2["id"]}"]'
    sel_folder = '#atrium-bar [data-at-folder]'
    c.wait_for(f'!!document.querySelector({json.dumps(sel1)}) && !!document.querySelector({json.dumps(sel_folder)})', timeout=8)

    # 1. Hover top-bar app and press 1 -> binds slot 1 + toast
    _move_to_el(c, sel1)
    _press(c, '1', 'Digit1', 49)
    c.wait_for('JSON.parse(localStorage.getItem("lyra.atrium.hotkeys.v1") || "{}")["1"]?.mid === ' + str(m1['id']), timeout=4)
    toast1 = c.eval('document.getElementById("toasts")?.textContent || ""')
    self.assertIn('Shortcut 1 set for Alpha App', toast1)

    # 2. Hover folder icon and press 2 -> must NOT bind folder
    _move_to_el(c, sel_folder)
    _press(c, '2', 'Digit2', 50)
    time.sleep(0.15)
    self.assertIsNone(c.eval('JSON.parse(localStorage.getItem("lyra.atrium.hotkeys.v1") || "{}")["2"] || null'))

    # 3. Open folder popover, hover app inside folder, press 2 -> binds slot 2
    _click_el(c, sel_folder)
    sel3 = f'.atrium-pop.is-folder [data-at-mid="{m3["id"]}"]'
    c.wait_for(f'!!document.querySelector({json.dumps(sel3)})', timeout=4)
    _move_to_el(c, sel3)
    _press(c, '2', 'Digit2', 50)
    c.wait_for('JSON.parse(localStorage.getItem("lyra.atrium.hotkeys.v1") || "{}")["2"]?.mid === ' + str(m3['id']), timeout=4)
    _press(c, 'Escape', 'Escape', 27)
    c.wait_for('!document.querySelector(".atrium-pop.is-folder")', timeout=4)

    # 4. Hover app 2 and press 1 -> overwrites slot 1 cleanly
    _move_to_el(c, sel2)
    _press(c, '1', 'Digit1', 49)
    c.wait_for('JSON.parse(localStorage.getItem("lyra.atrium.hotkeys.v1") || "{}")["1"]?.mid === ' + str(m2['id']), timeout=4)
    toast2 = c.eval('document.getElementById("toasts")?.textContent || ""')
    self.assertIn('Shortcut 1 set for Beta App', toast2)

    # 5. Arrange mode delete button must NOT bind on hover
    c.eval('atriumUI.openArrange(true)')
    c.wait_for(f'!!document.querySelector({json.dumps(sel1 + " .atrium-rm")})', timeout=4)
    _move_to_el(c, f'{sel1} .atrium-rm')
    _press(c, '3', 'Digit3', 51)
    time.sleep(0.15)
    self.assertIsNone(c.eval('JSON.parse(localStorage.getItem("lyra.atrium.hotkeys.v1") || "{}")["3"] || null'))
    c.eval('atriumUI.openArrange(false)')
    c.wait_for(f'!document.querySelector({json.dumps(sel1 + " .atrium-rm")})', timeout=4)

    # 6. Right-click menu badge: bound shows right-side <kbd>, unbound omits it
    _right_click_el(c, sel2)
    c.wait_for('!!document.querySelector(".atrium-pop.is-menu .atrium-menu-title")', timeout=4)
    bound_info = c.eval("""(() => {
      const t = document.querySelector('.atrium-pop.is-menu .atrium-menu-title');
      const lbl = t.querySelector('.atrium-menu-title-text');
      const kbd = t.querySelector('.atrium-menu-key');
      const tr = t.getBoundingClientRect(), lr = lbl.getBoundingClientRect(), kr = kbd?.getBoundingClientRect();
      return {
        text: lbl.textContent,
        badge: kbd ? kbd.textContent : null,
        badgeRightOfTitle: !!(kr && kr.left >= lr.right - 1 && kr.right <= tr.right + 1),
      };
    })()""")
    self.assertEqual(bound_info['text'], 'Beta App')
    self.assertEqual(bound_info['badge'], '1')
    self.assertTrue(bound_info['badgeRightOfTitle'], bound_info)
    self._save_shot(c, 'task419_menu_badge.png')

    # Close menu & verify unbound app omits badge
    _press(c, 'Escape', 'Escape', 27)
    c.wait_for('!document.querySelector(".atrium-pop.is-menu")', timeout=4)
    _right_click_el(c, sel1)
    c.wait_for('!!document.querySelector(".atrium-pop.is-menu .atrium-menu-title")', timeout=4)
    self.assertIsNone(c.eval('document.querySelector(".atrium-pop.is-menu .atrium-menu-key")'))
    _press(c, 'Escape', 'Escape', 27)
    c.wait_for('!document.querySelector(".atrium-pop.is-menu")', timeout=4)

    # 7. Hover bound app 2 and press 0 -> unbinds slot 1
    _move_to_el(c, sel2)
    _press(c, '0', 'Digit0', 48)
    c.wait_for('!JSON.parse(localStorage.getItem("lyra.atrium.hotkeys.v1") || "{}")["1"]', timeout=4)
    toast3 = c.eval('document.getElementById("toasts")?.textContent || ""')
    self.assertIn('Shortcut 1 cleared for Beta App', toast3)

    # 8. Move binding from slot 2 to slot 5 inside folder
    _click_el(c, sel_folder)
    c.wait_for(f'!!document.querySelector({json.dumps(sel3)})', timeout=4)
    _move_to_el(c, sel3)
    _press(c, '5', 'Digit5', 53)
    c.wait_for("""(() => {
      const m = JSON.parse(localStorage.getItem('lyra.atrium.hotkeys.v1') || '{}');
      return !m['2'] && m['5'] && m['5'].mid === """ + str(m3['id']) + """;
    })()""", timeout=4)
    self._assert_clean(c)

  def test_global_three_state_cycle_iframe_focus_and_guards(self):
    m1 = self._send_widget('One Widget')
    m2 = self._send_widget('Two Widget')
    self._api_ops([
      {'op': 'pin', 'widget_message_id': m1['id'], 'label': 'One Widget'},
      {'op': 'pin', 'widget_message_id': m2['id'], 'label': 'Two Widget'},
    ])
    c = self._open_page()
    sel1 = f'#atrium-bar [data-at-mid="{m1["id"]}"]'
    sel2 = f'#atrium-bar [data-at-mid="{m2["id"]}"]'
    c.wait_for(f'!!document.querySelector({json.dumps(sel1)}) && !!document.querySelector({json.dumps(sel2)})', timeout=8)

    # Bind 1 -> m1, 2 -> m2
    _move_to_el(c, sel1)
    _press(c, '1', 'Digit1', 49)
    _move_to_el(c, sel2)
    _press(c, '2', 'Digit2', 50)
    c.wait_for('Object.keys(JSON.parse(localStorage.getItem("lyra.atrium.hotkeys.v1") || "{}")).length === 2', timeout=4)
    _move_away(c)

    # Typing guard: pressing 1 inside composer must NOT open widget
    c.eval(f'openConv({self.conv}); true')
    c.wait_for('!document.getElementById("composer").hidden', timeout=6)
    c.eval('document.getElementById("compose-body")?.focus()')
    self.assertEqual(c.eval('document.activeElement && document.activeElement.id'), 'compose-body')
    _press(c, '1', 'Digit1', 49)
    time.sleep(0.2)
    self.assertIsNone(c.eval(f'widgetsUI?.getRuntime({m1["id"]}) || null'))
    c.eval('document.activeElement?.blur()')

    # Modal dialog guard: pressing 1 with #help-dialog open must NOT open widget
    c.eval('document.getElementById("help-dialog").showModal()')
    c.wait_for('document.getElementById("help-dialog").open', timeout=4)
    _press(c, '1', 'Digit1', 49)
    time.sleep(0.2)
    self.assertIsNone(c.eval(f'widgetsUI?.getRuntime({m1["id"]}) || null'))
    c.eval('document.getElementById("help-dialog").close()')
    c.wait_for('!document.getElementById("help-dialog").open', timeout=4)

    # Context menu guard: pressing 1 with Atrium context menu open must NOT open widget
    _right_click_el(c, sel1)
    c.wait_for('!!document.querySelector(".atrium-pop.is-menu")', timeout=4)
    _press(c, '1', 'Digit1', 49)
    time.sleep(0.2)
    self.assertIsNone(c.eval(f'widgetsUI?.getRuntime({m1["id"]}) || null'))
    _press(c, 'Escape', 'Escape', 27)
    c.wait_for('!document.querySelector(".atrium-pop.is-menu")', timeout=4)

    # 3-state cycle: closed -> open W1 -> open W2 (W2 top) -> press 1 raises W1 (not minimized!) -> press 1 minimizes W1 -> press 1 restores W1
    _move_away(c)
    _press(c, '1', 'Digit1', 49)
    c.wait_for(f'!!widgetsUI?.getRuntime({m1["id"]})?.visible && widgetsUI.isRuntimeTopmost({m1["id"]})', timeout=8)

    # Open W2 via hotkey 2 (even while W1 iframe may hold focus!)
    time.sleep(0.2)
    _press(c, '2', 'Digit2', 50)
    c.wait_for(f'!!widgetsUI?.getRuntime({m2["id"]})?.visible && widgetsUI.isRuntimeTopmost({m2["id"]}) && !widgetsUI.isRuntimeTopmost({m1["id"]})', timeout=8)

    # Press 1 while W2 is topmost -> raises W1 to topmost WITHOUT minimizing W1
    time.sleep(0.2)
    _press(c, '1', 'Digit1', 49)
    c.wait_for(f'!!widgetsUI?.getRuntime({m1["id"]})?.visible && !widgetsUI.getRuntime({m1["id"]}).minimized && widgetsUI.isRuntimeTopmost({m1["id"]})', timeout=4)

    # Press 1 again while W1 is topmost -> minimizes W1
    time.sleep(0.2)
    _press(c, '1', 'Digit1', 49)
    c.wait_for(f'!!widgetsUI?.getRuntime({m1["id"]})?.minimized', timeout=4)

    # Press 1 again while W1 is minimized -> restores W1 to topmost
    time.sleep(0.2)
    _press(c, '1', 'Digit1', 49)
    c.wait_for(f'!!widgetsUI?.getRuntime({m1["id"]})?.visible && !widgetsUI.getRuntime({m1["id"]}).minimized && widgetsUI.isRuntimeTopmost({m1["id"]})', timeout=4)

    # Floating-card / parent IFRAME focus shield pass-through minimizes W1, then restores W1
    c.eval('window.focus(); document.body.focus(); true')
    self.assertEqual(c.eval('document.activeElement && document.activeElement.tagName'), 'IFRAME')
    _press(c, '1', 'Digit1', 49)
    c.wait_for(f'!!widgetsUI?.getRuntime({m1["id"]})?.minimized', timeout=4)
    _press(c, '1', 'Digit1', 49)
    c.wait_for(f'!!widgetsUI?.getRuntime({m1["id"]})?.visible && !widgetsUI.getRuntime({m1["id"]}).minimized && widgetsUI.isRuntimeTopmost({m1["id"]})', timeout=4)

    # Blur back to parent BODY and confirm parent-focus minimize works too
    c.eval('document.activeElement?.blur(); true')
    self.assertEqual(c.eval('document.activeElement && document.activeElement.tagName'), 'BODY')
    _press(c, '1', 'Digit1', 49)
    c.wait_for(f'!!widgetsUI?.getRuntime({m1["id"]})?.minimized', timeout=4)

    # Phone viewport ignores global 1–9
    c.send('Emulation.setDeviceMetricsOverride', {'width': 390, 'height': 844, 'deviceScaleFactor': 1, 'mobile': True})
    time.sleep(0.2)
    _press(c, '1', 'Digit1', 49)
    time.sleep(0.2)
    self.assertTrue(c.eval(f'!!widgetsUI?.getRuntime({m1["id"]})?.minimized'))
    self._assert_clean(c)

  def test_r2_overlay_guards_and_overflow_bind(self):
    m1 = self._send_widget('Guard One')
    m2 = self._send_widget('Guard Two')
    m3 = self._send_widget('Guard Three')
    self._api_ops([
      {'op': 'pin', 'widget_message_id': m1['id'], 'label': 'Guard One'},
      {'op': 'pin', 'widget_message_id': m2['id'], 'label': 'Guard Two'},
      {'op': 'folder_create', 'name': 'Box', 'temp_id': 'f1'},
      {'op': 'pin', 'widget_message_id': m3['id'], 'label': 'Guard Three', 'folder_id': 'f1'},
    ])
    c = self._open_page(width=1440, height=900)
    sel1 = f'#atrium-bar [data-at-mid="{m1["id"]}"]'
    sel2 = f'#atrium-bar [data-at-mid="{m2["id"]}"]'
    sel_folder = '#atrium-bar [data-at-folder]'
    c.wait_for(f'!!document.querySelector({json.dumps(sel1)}) && !!document.querySelector({json.dumps(sel2)}) && !!document.querySelector({json.dumps(sel_folder)})', timeout=8)

    # Seed slot 1 -> m1.
    _move_to_el(c, sel1)
    _press(c, '1', 'Digit1', 49)
    c.wait_for('JSON.parse(localStorage.getItem("lyra.atrium.hotkeys.v1") || "{}")["1"]?.mid === ' + str(m1['id']), timeout=4)

    # Context menu blocks hover-bind (4) and hover-unbind (0), leaving badge intact.
    _right_click_el(c, sel1)
    c.wait_for('!!document.querySelector(".atrium-pop.is-menu .atrium-menu-key")', timeout=4)
    _move_to_el(c, sel2)
    _press(c, '4', 'Digit4', 52)
    _move_to_el(c, sel1)
    _press(c, '0', 'Digit0', 48)
    time.sleep(0.15)
    m = c.eval('JSON.parse(localStorage.getItem("lyra.atrium.hotkeys.v1") || "{}")')
    self.assertEqual(m.get('1', {}).get('mid'), m1['id'])
    self.assertIsNone(m.get('4'))
    self.assertEqual(c.eval('document.querySelector(".atrium-pop.is-menu .atrium-menu-key")?.textContent'), '1')

    # Picker popover blocks hover-bind.
    _click_el(c, '.atrium-pop.is-menu button:nth-of-type(4)')  # "Change icon & label…"
    c.wait_for('!!document.querySelector(".atrium-pop.is-picker")', timeout=4)
    _move_to_el(c, sel2)
    _press(c, '4', 'Digit4', 52)
    time.sleep(0.15)
    self.assertIsNone(c.eval('JSON.parse(localStorage.getItem("lyra.atrium.hotkeys.v1") || "{}")["4"] || null'))
    _press(c, 'Escape', 'Escape', 27)
    c.wait_for('!document.querySelector(".atrium-pop.is-picker")', timeout=4)

    # Delete-folder confirm popover blocks hover-bind.
    _right_click_el(c, sel_folder)
    c.wait_for('!!document.querySelector(".atrium-pop.is-menu")', timeout=4)
    clicked_del = c.eval("""(() => {
      const btn = [...document.querySelectorAll('.atrium-pop.is-menu button')].find(b => /delete folder/i.test(b.textContent || ''));
      if (!btn) return false;
      btn.click();
      return true;
    })()""")
    self.assertTrue(clicked_del)
    c.wait_for('!!document.querySelector(".atrium-pop.is-picker[aria-label=\\"Delete folder\\"]")', timeout=4)
    _move_to_el(c, sel2)
    _press(c, '4', 'Digit4', 52)
    time.sleep(0.15)
    self.assertIsNone(c.eval('JSON.parse(localStorage.getItem("lyra.atrium.hotkeys.v1") || "{}")["4"] || null'))
    _press(c, 'Escape', 'Escape', 27)
    c.wait_for('!document.querySelector(".atrium-pop.is-picker")', timeout=4)

    # Modal #help-dialog blocks hover-bind.
    c.eval('document.getElementById("help-dialog").showModal(); true')
    c.wait_for('document.getElementById("help-dialog").open', timeout=4)
    _move_to_el(c, sel2)
    _press(c, '4', 'Digit4', 52)
    time.sleep(0.15)
    self.assertIsNone(c.eval('JSON.parse(localStorage.getItem("lyra.atrium.hotkeys.v1") || "{}")["4"] || null'))
    c.eval('document.getElementById("help-dialog").close(); true')
    c.wait_for('!document.getElementById("help-dialog").open', timeout=4)

    # Overflow popover at 1024px still allows hover-bind (1-9) and unbind (0).
    co = self._open_page(width=970, height=768)                 # room for one tile, so everything is in More
    co.wait_for('!!document.querySelector("#atrium-bar [data-at-overflow=\\"1\\"]")', timeout=8)
    _click_el(co, '#atrium-bar [data-at-overflow="1"]')
    ov_sel = f'.atrium-pop.is-overflow [data-at-mid="{m2["id"]}"]'
    co.wait_for(f'!!document.querySelector({json.dumps(ov_sel)})', timeout=4)
    _move_to_el(co, ov_sel)
    _press(co, '5', 'Digit5', 53)
    co.wait_for('JSON.parse(localStorage.getItem("lyra.atrium.hotkeys.v1") || "{}")["5"]?.mid === ' + str(m2['id']), timeout=4)
    _press(co, '0', 'Digit0', 48)
    co.wait_for('!JSON.parse(localStorage.getItem("lyra.atrium.hotkeys.v1") || "{}")["5"]', timeout=4)
    self._assert_clean(c)
    self._assert_clean(co)

  def test_r2_iframe_hover_bind_fullview_and_coarse_desktop(self):
    m1 = self._send_widget('Iframe One')
    m2 = self._send_widget('Iframe Two')
    self._api_ops([
      {'op': 'pin', 'widget_message_id': m1['id'], 'label': 'Iframe One'},
      {'op': 'pin', 'widget_message_id': m2['id'], 'label': 'Iframe Two'},
    ])
    c = self._open_page(width=1440, height=900)
    sel1 = f'#atrium-bar [data-at-mid="{m1["id"]}"]'
    sel2 = f'#atrium-bar [data-at-mid="{m2["id"]}"]'
    c.wait_for(f'!!document.querySelector({json.dumps(sel1)}) && !!document.querySelector({json.dumps(sel2)})', timeout=8)

    # Bind 1 -> m1, open W1 floating so its iframe holds focus.
    _move_to_el(c, sel1)
    _press(c, '1', 'Digit1', 49)
    c.wait_for('JSON.parse(localStorage.getItem("lyra.atrium.hotkeys.v1") || "{}")["1"]?.mid === ' + str(m1['id']), timeout=4)
    _move_away(c)
    _press(c, '1', 'Digit1', 49)
    c.wait_for(f'!!widgetsUI?.getRuntime({m1["id"]})?.visible && document.activeElement?.tagName === "IFRAME"', timeout=8)
    time.sleep(0.2)

    # Hover m2 WITHOUT clicking (iframe stays focused) -> press 4 binds, press 0 clears.
    _move_to_el(c, sel2)
    self.assertEqual(c.eval('document.activeElement && document.activeElement.tagName'), 'IFRAME')
    _press(c, '4', 'Digit4', 52)
    c.wait_for('JSON.parse(localStorage.getItem("lyra.atrium.hotkeys.v1") || "{}")["4"]?.mid === ' + str(m2['id']), timeout=4)
    _press(c, '0', 'Digit0', 48)
    c.wait_for('!JSON.parse(localStorage.getItem("lyra.atrium.hotkeys.v1") || "{}")["4"]', timeout=4)

    # Task #426: Full View allows 1–9 hotkeys (B floats above maximized A; 1 raises A, then minimizes A revealing B).
    _move_to_el(c, sel2)
    _press(c, '2', 'Digit2', 50)
    c.wait_for('JSON.parse(localStorage.getItem("lyra.atrium.hotkeys.v1") || "{}")["2"]?.mid === ' + str(m2['id']), timeout=4)
    _click_el(c, '.lw-card [aria-label="Open full view"]')
    c.wait_for(f'!!widgetsUI?.getRuntime({m1["id"]})?.expanded', timeout=4)
    c.eval('document.querySelector(".lw-card.is-expanded iframe")?.focus(); true')
    time.sleep(0.2)
    _move_away(c)
    _press(c, '2', 'Digit2', 50)
    c.wait_for(f'!!widgetsUI?.getRuntime({m2["id"]})?.visible && widgetsUI.isRuntimeTopmost({m2["id"]}) && !!widgetsUI.getRuntime({m1["id"]}).expanded && !widgetsUI.isRuntimeTopmost({m1["id"]})', timeout=8)
    _press(c, '1', 'Digit1', 49)
    c.wait_for(f'widgetsUI.isRuntimeTopmost({m1["id"]}) && !widgetsUI.getRuntime({m2["id"]}).minimized', timeout=4)
    _press(c, '1', 'Digit1', 49)
    c.wait_for(f'!!widgetsUI.getRuntime({m1["id"]}).minimized && !!widgetsUI.getRuntime({m2["id"]}).visible && widgetsUI.isRuntimeTopmost({m2["id"]})', timeout=4)
    self._assert_clean(c)

    # Coarse/no-hover desktop at 1440px must reject both iframe hotkey toggle and hover bind.
    cc = Chrome().open_page(1440, 900, mobile=True)
    self.addCleanup(cc.close)
    cc.send('Emulation.setDeviceMetricsOverride', {'width': 1440, 'height': 900, 'deviceScaleFactor': 1, 'mobile': True})
    cc.send('Emulation.setEmulatedMedia', {'features': [
      {'name': 'prefers-color-scheme', 'value': 'light'},
      {'name': 'pointer', 'value': 'coarse'},
      {'name': 'hover', 'value': 'none'},
    ]})
    name, _, val = self.home.owner.cookie.partition('=')
    cc.send('Network.setCookie', {'name': name, 'value': val, 'domain': '127.0.0.1', 'path': '/'})
    cc.navigate(self.home.base + '/')
    cc.wait_for(f'!!S.board && !!document.querySelector({json.dumps(sel1)})', timeout=12)
    self.assertFalse(cc.eval('matchMedia("(hover: hover) and (pointer: fine)").matches'))
    cc.eval(f'localStorage.setItem("lyra.atrium.hotkeys.v1", JSON.stringify({{"1":{{"kind":"item","mid":{m1["id"]}}}}})); true')
    _click_el(cc, sel1)
    cc.wait_for(f'!!widgetsUI?.getRuntime({m1["id"]})?.visible && document.activeElement?.tagName === "IFRAME"', timeout=8)
    time.sleep(0.2)
    _press(cc, '1', 'Digit1', 49)
    time.sleep(0.2)
    self.assertFalse(cc.eval(f'!!widgetsUI.getRuntime({m1["id"]}).minimized'))
    _move_to_el(cc, sel2)
    _press(cc, '3', 'Digit3', 51)
    time.sleep(0.15)
    self.assertIsNone(cc.eval('JSON.parse(localStorage.getItem("lyra.atrium.hotkeys.v1") || "{}")["3"] || null'))

  def test_r2_temp_to_pin_canonical_legacy_and_storage_error(self):
    mt = self._send_widget('Temp Promote')
    c = self._open_page(width=1440, height=900, wait_cell=False)
    c.eval(f'ensureWidgets().then(w => w.floatById({mt["id"]}, {self.conv}, {{ focus: true }})); true')
    temp_sel = f'#atrium-bar [data-at-temp="1"][data-at-rtkey="local:{mt["id"]}"]'
    c.wait_for(f'!!document.querySelector({json.dumps(temp_sel)})', timeout=10)

    # Hover temp tile and bind slot 6 -> canonical { kind: 'item', mid }.
    _move_to_el(c, temp_sel)
    _press(c, '6', 'Digit6', 54)
    c.wait_for('JSON.parse(localStorage.getItem("lyra.atrium.hotkeys.v1") || "{}")["6"]?.kind === "item"', timeout=4)
    self.assertEqual(c.eval('JSON.parse(localStorage.getItem("lyra.atrium.hotkeys.v1"))'), {'6': {'kind': 'item', 'mid': mt['id']}})
    _right_click_el(c, temp_sel)
    c.wait_for('!!document.querySelector(".atrium-pop.is-menu .atrium-menu-key")', timeout=4)
    self.assertEqual(c.eval('document.querySelector(".atrium-pop.is-menu .atrium-menu-key").textContent'), '6')
    _press(c, 'Escape', 'Escape', 27)
    c.wait_for('!document.querySelector(".atrium-pop.is-menu")', timeout=4)

    # Pin widget -> badge stays 6 on pinned tile; rebind to 7 deduplicates slot 6.
    self._api_ops([{'op': 'pin', 'widget_message_id': mt['id'], 'label': 'Temp Promote'}])
    pin_sel = f'#atrium-bar [data-at-item][data-at-mid="{mt["id"]}"]'
    c.wait_for(f'!!document.querySelector({json.dumps(pin_sel)})', timeout=8)
    _right_click_el(c, pin_sel)
    c.wait_for('!!document.querySelector(".atrium-pop.is-menu .atrium-menu-key")', timeout=4)
    self.assertEqual(c.eval('document.querySelector(".atrium-pop.is-menu .atrium-menu-key").textContent'), '6')
    _press(c, 'Escape', 'Escape', 27)
    c.wait_for('!document.querySelector(".atrium-pop.is-menu")', timeout=4)

    _move_to_el(c, pin_sel)
    _press(c, '7', 'Digit7', 55)
    c.wait_for('JSON.parse(localStorage.getItem("lyra.atrium.hotkeys.v1") || "{}")["7"]?.mid === ' + str(mt['id']), timeout=4)
    self.assertEqual(c.eval('JSON.parse(localStorage.getItem("lyra.atrium.hotkeys.v1"))'), {'7': {'kind': 'item', 'mid': mt['id']}})

    # Global 7 toggles pinned widget, hover 0 clears it & omits badge.
    _move_away(c)
    _press(c, '7', 'Digit7', 55)
    c.wait_for(f'!!widgetsUI?.getRuntime({mt["id"]})?.minimized', timeout=4)
    _move_to_el(c, pin_sel)
    _press(c, '0', 'Digit0', 48)
    c.wait_for('!localStorage.getItem("lyra.atrium.hotkeys.v1")', timeout=4)
    _right_click_el(c, pin_sel)
    c.wait_for('!!document.querySelector(".atrium-pop.is-menu .atrium-menu-title")', timeout=4)
    self.assertIsNone(c.eval('document.querySelector(".atrium-pop.is-menu .atrium-menu-key")'))
    _press(c, 'Escape', 'Escape', 27)
    c.wait_for('!document.querySelector(".atrium-pop.is-menu")', timeout=4)

    # Legacy { kind: 'temp', rtKey: 'local:<mid>' } displays badge, toggles, and migrates on rebind.
    c.eval(f'localStorage.setItem("lyra.atrium.hotkeys.v1", JSON.stringify({{"8":{{"kind":"temp","rtKey":"local:{mt["id"]}"}}}})); true')
    _right_click_el(c, pin_sel)
    c.wait_for('!!document.querySelector(".atrium-pop.is-menu .atrium-menu-key")', timeout=4)
    self.assertEqual(c.eval('document.querySelector(".atrium-pop.is-menu .atrium-menu-key").textContent'), '8')
    _press(c, 'Escape', 'Escape', 27)
    c.wait_for('!document.querySelector(".atrium-pop.is-menu")', timeout=4)
    _move_away(c)
    _press(c, '8', 'Digit8', 56)
    c.wait_for(f'!!widgetsUI?.getRuntime({mt["id"]})?.visible && !widgetsUI.getRuntime({mt["id"]}).minimized', timeout=4)
    _move_to_el(c, pin_sel)
    _press(c, '9', 'Digit9', 57)
    c.wait_for('JSON.parse(localStorage.getItem("lyra.atrium.hotkeys.v1") || "{}")["9"]?.kind === "item"', timeout=4)
    self.assertEqual(c.eval('JSON.parse(localStorage.getItem("lyra.atrium.hotkeys.v1"))'), {'9': {'kind': 'item', 'mid': mt['id']}})

    # Storage failure shows 'Could not save shortcut' toast instead of success.
    c.eval('window.__origSetItem = Storage.prototype.setItem; Storage.prototype.setItem = function() { throw new Error("quota"); }; true')
    try:
      _move_to_el(c, pin_sel)
      _press(c, '8', 'Digit8', 56)
      c.wait_for('(document.getElementById("toasts")?.textContent || "").includes("Could not save shortcut")', timeout=4)
      self.assertNotIn('Shortcut 8 set for', c.eval('document.getElementById("toasts")?.textContent || ""'))
    finally:
      c.eval('Storage.prototype.setItem = window.__origSetItem; delete window.__origSetItem; true')
    self._assert_clean(c)

  def test_help_dialog_top_right_close_icon_desktop_phone_and_dark(self):
    # Desktop light check + screenshot
    c = self._open_page(width=1440, height=900, theme='light', wait_cell=False)
    c.eval('document.getElementById("help-dialog").showModal(); true')
    c.wait_for('document.getElementById("help-dialog").open', timeout=4)
    snap = c.eval("""(() => {
      const dlg = document.getElementById('help-dialog');
      const head = dlg.querySelector('.help-head');
      const btn = document.getElementById('help-close');
      const title = document.getElementById('help-title');
      const dr = dlg.getBoundingClientRect();
      const br = btn.getBoundingClientRect();
      const tr = title.getBoundingClientRect();
      return {
        btnCount: dlg.querySelectorAll('button').length,
        hasGhost: btn.classList.contains('ghost'),
        hasPrimary: !!dlg.querySelector('button.primary'),
        hasForm: !!dlg.querySelector('form'),
        ariaLabel: btn.getAttribute('aria-label'),
        w: Math.round(br.width),
        h: Math.round(br.height),
        topAligned: Math.abs(br.top - head.getBoundingClientRect().top) <= 6,
        rightOfTitle: br.left >= tr.right,
        nearRightEdge: (dr.right - br.right) <= 36,
        docsText: dlg.textContent,
      };
    })()""")
    self.assertEqual(snap['btnCount'], 1)
    self.assertTrue(snap['hasGhost'])
    self.assertFalse(snap['hasPrimary'])
    self.assertFalse(snap['hasForm'])
    self.assertEqual(snap['ariaLabel'], 'Close')
    self.assertEqual((snap['w'], snap['h']), (36, 36))
    self.assertTrue(snap['topAligned'], snap)
    self.assertTrue(snap['rightOfTitle'], snap)
    self.assertTrue(snap['nearRightEdge'], snap)
    self.assertIn('Bind or clear an Atrium app shortcut', snap['docsText'])
    self.assertIn('Open, raise or minimize a bound Atrium app', snap['docsText'])
    self._save_shot(c, 'task419_help_dialog.png')

    # Click close button -> closes dialog and restores focus
    _click_el(c, '#help-close')
    c.wait_for('!document.getElementById("help-dialog").open', timeout=4)

    # Re-open and close with Esc
    _press(c, '?', 'Slash', 191, modifiers=8)  # Shift + /
    c.wait_for('document.getElementById("help-dialog").open', timeout=4)
    _press(c, 'Escape', 'Escape', 27)
    c.wait_for('!document.getElementById("help-dialog").open', timeout=4)
    self._assert_clean(c)

    # Phone (390x844) + dark check: 44x44 hit target / 34x34 inset face
    cm = self._open_page(width=390, height=844, theme='dark', coarse=True, wait_cell=False)
    cm.eval('document.getElementById("help-dialog").showModal(); true')
    cm.wait_for('document.getElementById("help-dialog").open', timeout=4)
    mob = cm.eval("""(() => {
      const btn = document.getElementById('help-close');
      const br = btn.getBoundingClientRect();
      const before = getComputedStyle(btn, '::before');
      return {
        w: Math.round(br.width),
        h: Math.round(br.height),
        insetX: before.getPropertyValue('left'),
        insetY: before.getPropertyValue('top'),
      };
    })()""")
    self.assertGreaterEqual(mob['w'], 44)
    self.assertGreaterEqual(mob['h'], 44)
    self.assertEqual(mob['insetX'], '5px')
    self.assertEqual(mob['insetY'], '5px')
    self._assert_clean(cm)


if __name__ == '__main__':
  unittest.main()
