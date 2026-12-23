"""Headless Chromium E2E tests for Task #416:
Atrium context menu 'Copy reference' and single-app 'Put in new folder'.
"""

import json
import os
from pathlib import Path
import sys
import unittest

TESTS = Path(__file__).resolve().parent
for _p in (TESTS.parent, TESTS, TESTS / 'js'):
  if str(_p) not in sys.path:
    sys.path.insert(0, str(_p))

import qa_board as board  # noqa: E402
from cdp import CHROME_REQUIRED, Chrome, find_chrome  # noqa: E402


def _press(c, key, code, vk, modifiers=0):
  for typ in ('keyDown', 'keyUp'):
    c.send('Input.dispatchKeyEvent', {
      'type': typ, 'key': key, 'code': code, 'windowsVirtualKeyCode': vk,
      'nativeVirtualKeyCode': vk, 'modifiers': modifiers,
    })


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task416AtriumContextMenuE2E(unittest.TestCase):
  """Real headless Chromium E2E tests for Task #416."""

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
      'html': f'<!doctype html><html><body><p>{title}</p></body></html>',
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

  def _save_org(self, memo_name='North Org'):
    return self.home.owner.call('POST', '/api/v1/federation/saved-orgs', {
      'memo_name': memo_name,
      'server_url': 'https://north.example.test',
      'username': 'alice',
      'cred_kind': 'none',
    })['org']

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
    self.assertEqual(res['errs'], [], f'JS errors: {res["errs"]}')
    self.assertEqual(res['csp'], [], f'CSP violations: {res["csp"]}')

  def _open_ctx_menu(self, c, selector):
    c.wait_for(f'!!document.querySelector({json.dumps(selector)})', timeout=6)
    c.eval(f"""(() => {{
      const el = document.querySelector({json.dumps(selector)});
      el.dispatchEvent(new MouseEvent('contextmenu', {{ bubbles: true, cancelable: true, button: 2 }}));
      return true;
    }})()""")
    c.wait_for('!!document.querySelector(".atrium-pop.is-menu [role=\\"menuitem\\"]")', timeout=5)
    return c.eval("""Array.from(document.querySelectorAll('.atrium-pop.is-menu [role="menuitem"]')).map((b) => b.textContent.trim())""")

  def _click_menu_item(self, c, label):
    clicked = c.eval(f"""(() => {{
      const btn = Array.from(document.querySelectorAll('.atrium-pop.is-menu [role="menuitem"]'))
        .find((b) => b.textContent.trim() === {json.dumps(label)});
      if (!btn) return false;
      btn.click();
      return true;
    }})()""")
    self.assertTrue(clicked, f'menu item {label!r} not found')

  def _close_menu(self, c):
    if c.eval('!!document.querySelector(".atrium-pop.is-menu")'):
      _press(c, 'Escape', 'Escape', 27)
      c.wait_for('!document.querySelector(".atrium-pop.is-menu")', timeout=5)

  def test_copy_reference_active_ended_temp_hidden_remote_and_error(self):
    w_active = self._send_widget('Active App')
    w_ended = self._send_widget('Ended App')
    w_temp = self._send_widget('Temp App')
    self.home.agents['dario'].call('PATCH', f'/api/v1/messages/{w_ended["id"]}/widget', {
      'expected_rev': 1, 'ended': True,
    })
    org = self._save_org('North Org')
    self._api_ops([
      {'op': 'pin', 'widget_message_id': w_active['id'], 'label': 'Active App', 'icon_ref': 'auto', 'folder_id': None, 'before': None},
      {'op': 'pin', 'widget_message_id': w_ended['id'], 'label': 'Ended App', 'icon_ref': 'auto', 'folder_id': None, 'before': None},
      {
        'op': 'remote_pin',
        'saved_guest_org_id': org['id'],
        'remote_conv_id': 88,
        'remote_message_id': 501,
        'cached_title': 'Remote App',
        'label': 'Remote App',
        'folder_id': None,
        'before': None,
      },
    ])

    c = self._open_page(1440, 900, theme='light', coarse=False)
    c.grant(self.home.base, ['clipboardReadWrite', 'clipboardSanitizedWrite'])
    c.eval(f"""callAtrium(1, 'rt', [
      {{ key: 'local:{w_temp["id"]}', remote: false, mid: {w_temp["id"]}, convId: {self.conv}, title: 'Temp Conv', visible: false, minimized: true, audioPlaying: false, needsYou: false }},
      {{ key: 'local:999901', remote: false, mid: 999901, convId: null, title: 'Temp NoConv', visible: false, minimized: true, audioPlaying: false, needsYou: false }},
      {{ key: 'org:{org["id"]}:502', remote: true, orgId: {org["id"]}, orgName: 'North Org', convId: 88, mid: 502, title: 'Remote Temp', visible: false, minimized: true, audioPlaying: false, needsYou: false }},
    ]); true""")
    c.wait_for(f'!!document.querySelector("#atrium-bar [data-at-temp=\\"1\\"][data-at-mid=\\"{w_temp["id"]}\\"]")', timeout=6)
    c.wait_for(f'!!document.querySelector("#atrium-bar [data-at-temp=\\"1\\"][data-at-rtkey=\\"org:{org["id"]}:502\\"]")', timeout=6)

    def assert_copy(selector, expected_ref, after_label):
      c.eval('document.querySelectorAll("#toasts .toast").forEach((t) => t.remove()); true')
      labels = self._open_ctx_menu(c, selector)
      self.assertIn(after_label, labels, (selector, labels))
      self.assertIn('Copy reference', labels, (selector, labels))
      self.assertEqual(labels.index('Copy reference'), labels.index(after_label) + 1, (selector, labels))
      self._click_menu_item(c, 'Copy reference')
      c.wait_for(
        f'Array.from(document.querySelectorAll("#toasts .toast.is-ok .toast-text")).some((e) => e.textContent === {json.dumps("Copied " + expected_ref)})',
        timeout=5,
      )
      clip = c.eval('navigator.clipboard.readText()')
      self.assertEqual(clip, expected_ref, (selector, clip))

    # 1. Active pinned home item: after 'Go to original'.
    assert_copy(f'#atrium-bar [data-at-mid="{w_active["id"]}"]:not([data-at-temp="1"])', f'#{w_active["id"]}', 'Go to original')
    # 2. Ended pinned home item: after 'Go to original'.
    assert_copy(f'#atrium-bar [data-at-mid="{w_ended["id"]}"]:not([data-at-temp="1"])', f'#{w_ended["id"]}', 'Go to original')
    # 3. Local temp with convId: after 'Go to original'.
    assert_copy(f'#atrium-bar [data-at-temp="1"][data-at-mid="{w_temp["id"]}"]', f'#{w_temp["id"]}', 'Go to original')
    # 4. Local temp without convId: 'Go to original' absent, 'Copy reference' right after 'Keep in Atrium'.
    no_conv_labels = self._open_ctx_menu(c, '#atrium-bar [data-at-temp="1"][data-at-mid="999901"]')
    self.assertNotIn('Go to original', no_conv_labels, no_conv_labels)
    self._close_menu(c)
    assert_copy('#atrium-bar [data-at-temp="1"][data-at-mid="999901"]', '#999901', 'Keep in Atrium')

    # 5. Remote pinned item and remote temp: omit 'Copy reference'.
    rem_labels = self._open_ctx_menu(c, '#atrium-bar [data-at-remote-item]')
    self.assertNotIn('Copy reference', rem_labels, rem_labels)
    self._close_menu(c)
    rem_temp_labels = self._open_ctx_menu(c, f'#atrium-bar [data-at-temp="1"][data-at-rtkey="org:{org["id"]}:502"]')
    self.assertNotIn('Copy reference', rem_temp_labels, rem_temp_labels)
    self._close_menu(c)

    # 7. Clipboard failure reports error toast with zero unhandled rejections.
    c.eval("""(() => {
      document.querySelectorAll('#toasts .toast').forEach((t) => t.remove());
      window.__origWriteText = navigator.clipboard.writeText.bind(navigator.clipboard);
      window.__origExecCommand = document.execCommand;
      navigator.clipboard.writeText = () => Promise.reject(new Error('denied'));
      document.execCommand = () => false;
      return true;
    })()""")
    try:
      self._open_ctx_menu(c, f'#atrium-bar [data-at-mid="{w_active["id"]}"]:not([data-at-temp="1"])')
      self._click_menu_item(c, 'Copy reference')
      c.wait_for(
        'Array.from(document.querySelectorAll("#toasts .toast.is-bad .toast-text")).some((e) => e.textContent === "Could not copy reference")',
        timeout=5,
      )
    finally:
      c.eval("""(() => {
        if (window.__origWriteText) { navigator.clipboard.writeText = window.__origWriteText; delete window.__origWriteText; }
        if (window.__origExecCommand) { document.execCommand = window.__origExecCommand; delete window.__origExecCommand; }
        return true;
      })()""")
    self._assert_clean(c)

    # 6. Hidden item (even with widget_message_id populated) never exposes 'Copy reference' or leaks the ID.
    c_hid = self._open_page(1440, 900, theme='light', coarse=False)
    c_hid.eval("""(() => {
      atriumUI.destroy();
      window.__hidCopied = null;
      window.__hidInst = window.LyraAtrium.create({
        api: async () => ({
          rev: 1,
          folders: [],
          order: [{ kind: 'item', id: 501 }],
          items: [{ id: 501, folder_id: null, locked: false, pinned_by: 1, icon_ref: 'glyph:spark:ink', hidden: true, widget_message_id: 777 }],
          remote_items: [],
        }),
        toast: () => {},
        copyText: async (t) => { window.__hidCopied = t; return true; },
        isPhone: () => false,
        viewer: () => ({ id: 999 }),
        role: () => 'consul',
        jump: () => {},
        getWidgets: () => null,
        sess: () => 1,
      });
      window.__hidInst.on('board', 1, 1);
      return true;
    })()""")
    try:
      c_hid.wait_for('!!document.querySelector("#atrium-bar [data-at-item=\\"501\\"]")', timeout=6)
      hid_labels = self._open_ctx_menu(c_hid, '#atrium-bar [data-at-item="501"]')
      self.assertNotIn('Copy reference', hid_labels, hid_labels)
      menu_text = c_hid.eval('document.querySelector(".atrium-pop.is-menu").textContent')
      self.assertNotIn('777', menu_text, menu_text)
      self.assertIsNone(c_hid.eval('window.__hidCopied'))
      c_hid.eval('window.__hidInst.on("esc"); true')
      c_hid.wait_for('!document.querySelector(".atrium-pop.is-menu")', timeout=5)
      self._assert_clean(c_hid)
    finally:
      c_hid.eval('window.__hidInst && window.__hidInst.destroy(); true')

  def test_single_app_new_folder_rename_interactions_reload_and_mobile(self):
    w_solo = self._send_widget('Solo App')
    self._api_ops([
      {'op': 'pin', 'widget_message_id': w_solo['id'], 'label': 'Solo App', 'icon_ref': 'auto', 'folder_id': None, 'before': None},
    ])

    c = self._open_page(1440, 900, theme='light', coarse=False)
    labels = self._open_ctx_menu(c, '#atrium-bar [data-at-item]')
    self.assertIn('Put in new folder', labels, labels)
    self.assertNotIn('Create folder with\u2026', labels, labels)
    self._click_menu_item(c, 'Put in new folder')

    c.wait_for('!!document.querySelector(".atrium-pop.is-picker[aria-label=\\"Rename folder\\"] .atrium-picker-input")', timeout=6)
    self.assertEqual(c.eval('document.querySelector(".atrium-pop.is-picker[aria-label=\\"Rename folder\\"] .atrium-picker-input").value'), 'New folder')
    c.eval("""(() => {
      const inp = document.querySelector('.atrium-pop.is-picker[aria-label="Rename folder"] .atrium-picker-input');
      inp.value = 'Solo Box';
      document.querySelector('.atrium-pop.is-picker[aria-label="Rename folder"] form').requestSubmit();
      return true;
    })()""")
    c.wait_for('document.querySelector("#atrium-bar [data-at-folder]")?.getAttribute("aria-label") === "Solo Box"', timeout=6)

    layout = self.home.owner.call('GET', '/api/v1/atrium')
    self.assertEqual(len(layout['folders']), 1, layout)
    self.assertEqual(layout['folders'][0]['name'], 'Solo Box')
    self.assertEqual(layout['folders'][0]['item_count'], 1)

    # Open/close 1-item folder popover, keyboard focus, and Arrange mode toggle.
    c.eval('document.querySelector("#atrium-bar [data-at-folder]").click()')
    c.wait_for('!!document.querySelector(".atrium-pop.is-folder .atrium-grid-cell")', timeout=5)
    self.assertIn('Solo App', c.eval('document.querySelector(".atrium-pop.is-folder").textContent'))
    _press(c, 'Escape', 'Escape', 27)
    c.wait_for('!document.querySelector(".atrium-pop.is-folder")', timeout=5)
    c.eval('document.querySelector("#atrium-bar [data-at-folder]").focus()')
    self.assertEqual(c.eval('document.activeElement?.getAttribute("aria-label")'), 'Solo Box')
    c.eval('atriumUI.openArrange(true)')
    c.wait_for('document.getElementById("atrium-bar").classList.contains("is-arranging") && !document.querySelector(".atrium-done")', timeout=5)
    c.eval('atriumUI.openArrange(false)')               # Task #440: no Done button; Esc, a click outside or the menu end it
    c.wait_for('!document.getElementById("atrium-bar").classList.contains("is-arranging")', timeout=5)
    self._assert_clean(c)

    # Reload persistence.
    c.navigate(self.home.base + '/')
    c.wait_for('document.querySelector("#atrium-bar [data-at-folder]")?.getAttribute("aria-label") === "Solo Box"', timeout=12)
    c.eval('document.querySelector("#atrium-bar [data-at-folder]").click()')
    c.wait_for('!!document.querySelector(".atrium-pop.is-folder .atrium-grid-cell")', timeout=5)
    self.assertIn('Solo App', c.eval('document.querySelector(".atrium-pop.is-folder").textContent'))
    _press(c, 'Escape', 'Escape', 27)
    c.wait_for('!document.querySelector(".atrium-pop.is-folder")', timeout=5)
    self._assert_clean(c)

    # Mobile 390x844 drawer sheet view & back navigation.
    mc = self._open_page(390, 844, theme='light', coarse=True)
    mc.eval('document.querySelector("#atrium-bar [data-at-overflow]").click()')
    mc.wait_for('!!document.querySelector("#atrium-drawer-sheet .atrium-grid-cell[data-at-folder]")', timeout=6)
    mc.eval('document.querySelector("#atrium-drawer-sheet .atrium-grid-cell[data-at-folder]").click()')
    mc.wait_for('!!document.querySelector("#atrium-drawer-sheet [data-at-pop-act^=\\"f-back:\\"]")', timeout=5)
    self.assertIn('Solo App', mc.eval('document.querySelector("#atrium-drawer-sheet").textContent'))
    mc.eval('document.querySelector("#atrium-drawer-sheet [data-at-pop-act^=\\"f-back:\\"]").click()')
    mc.wait_for('!document.querySelector("#atrium-drawer-sheet [data-at-pop-act^=\\"f-back:\\"]")', timeout=5)
    self._assert_clean(mc)

  def test_put_in_new_folder_remote_single_and_with_peers_and_mobile_create(self):
    org = self._save_org('North Org')
    self._api_ops([
      {
        'op': 'remote_pin',
        'saved_guest_org_id': org['id'],
        'remote_conv_id': 88,
        'remote_message_id': 701,
        'cached_title': 'Remote Solo',
        'label': 'Remote Solo',
        'folder_id': None,
        'before': None,
      },
    ])

    # 1. Single remote item: no Copy reference, Put in new folder present, Create folder with… absent.
    c = self._open_page(1440, 900, theme='light', coarse=False)
    r_labels = self._open_ctx_menu(c, '#atrium-bar [data-at-remote-item]')
    self.assertNotIn('Copy reference', r_labels, r_labels)
    self.assertIn('Put in new folder', r_labels, r_labels)
    self.assertNotIn('Create folder with\u2026', r_labels, r_labels)
    self._click_menu_item(c, 'Put in new folder')
    c.wait_for('!!document.querySelector(".atrium-pop.is-picker[aria-label=\\"Rename folder\\"] .atrium-picker-input")', timeout=6)
    c.eval("""(() => {
      const inp = document.querySelector('.atrium-pop.is-picker[aria-label="Rename folder"] .atrium-picker-input');
      inp.value = 'Remote Solo Box';
      document.querySelector('.atrium-pop.is-picker[aria-label="Rename folder"] form').requestSubmit();
      return true;
    })()""")
    c.wait_for('document.querySelector("#atrium-bar [data-at-folder]")?.getAttribute("aria-label") === "Remote Solo Box"', timeout=6)
    r_layout = self.home.owner.call('GET', '/api/v1/atrium')
    self.assertEqual(len(r_layout['folders']), 1, r_layout)
    self.assertEqual(r_layout['folders'][0]['name'], 'Remote Solo Box')
    self.assertEqual(r_layout['folders'][0]['item_count'], 1)
    self._assert_clean(c)

    # 2. With peers present: both 'Put in new folder' and 'Create folder with…' appear in order.
    w1 = self._send_widget('Alpha')
    w2 = self._send_widget('Beta')
    res_peers = self._api_ops([
      {'op': 'pin', 'widget_message_id': w1['id'], 'label': 'Alpha', 'icon_ref': 'auto', 'folder_id': None, 'before': None},
      {'op': 'pin', 'widget_message_id': w2['id'], 'label': 'Beta', 'icon_ref': 'auto', 'folder_id': None, 'before': None},
    ])
    c.wait_for(f'atriumUI.getState().rev >= {res_peers["rev"]} && !!document.querySelector("#atrium-bar [data-at-mid=\\"{w1["id"]}\\"]")', timeout=8)
    p_labels = self._open_ctx_menu(c, f'#atrium-bar [data-at-mid="{w1["id"]}"]')
    self.assertIn('Put in new folder', p_labels, p_labels)
    self.assertIn('Create folder with\u2026', p_labels, p_labels)
    self.assertEqual(p_labels.index('Create folder with\u2026'), p_labels.index('Put in new folder') + 1, p_labels)
    self._close_menu(c)
    self._assert_clean(c)

    # 3. Mobile 390x844 single-app folder creation inside #atrium-drawer-sheet.
    cur = self.home.owner.call('GET', '/api/v1/atrium')
    cleanup_ops = []
    for f in cur['folders']:
      cleanup_ops.append({'op': 'folder_delete', 'folder_id': f['id'], 'items': 'unpin'})
    for ri in cur.get('remote_items', ()):
      if ri['folder_id'] is None:
        cleanup_ops.append({'op': 'remote_unpin', 'remote_item_id': ri['id']})
    for it in cur['items']:
      if it['folder_id'] is None and it['widget_message_id'] != w1['id']:
        cleanup_ops.append({'op': 'unpin', 'item_id': it['id']})
    if cleanup_ops:
      self._api_ops(cleanup_ops)

    mc = self._open_page(390, 844, theme='light', coarse=True)
    mc.eval('document.querySelector("#atrium-bar [data-at-overflow]").click()')
    mc.wait_for('!!document.querySelector("#atrium-drawer-sheet .atrium-grid-cell")', timeout=6)
    m_labels = self._open_ctx_menu(mc, '#atrium-drawer-sheet .atrium-grid-cell')
    self.assertIn('Put in new folder', m_labels, m_labels)
    self.assertNotIn('Create folder with\u2026', m_labels, m_labels)
    self._click_menu_item(mc, 'Put in new folder')
    mc.wait_for('!!document.querySelector(".atrium-pop.is-picker[aria-label=\\"Rename folder\\"] .atrium-picker-input")', timeout=6)
    mc.eval("""(() => {
      const inp = document.querySelector('.atrium-pop.is-picker[aria-label="Rename folder"] .atrium-picker-input');
      inp.value = 'Mob Solo';
      document.querySelector('.atrium-pop.is-picker[aria-label="Rename folder"] form').requestSubmit();
      return true;
    })()""")
    mc.wait_for('document.querySelector("#atrium-drawer-sheet .atrium-grid-cell[data-at-folder]")?.getAttribute("aria-label") === "Mob Solo"', timeout=6)
    mc.eval('document.querySelector("#atrium-drawer-sheet .atrium-grid-cell[data-at-folder]").click()')
    mc.wait_for('!!document.querySelector("#atrium-drawer-sheet [data-at-pop-act^=\\"f-back:\\"]")', timeout=5)
    self.assertIn('Alpha', mc.eval('document.querySelector("#atrium-drawer-sheet").textContent'))
    self._assert_clean(mc)


if __name__ == '__main__':
  unittest.main()
