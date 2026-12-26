"""Headless Chromium E2E tests for Task #497: Mobile Soft-Keyboard (IME) Viewport Standard.

Covers both iOS Safari visualViewport shrink (unchanged innerHeight + non-zero offsetTop, data-kb="1")
and Android Chrome interactive-widget=resizes-content shrink (plus short landscape data-kb-fit):
  1. Add to Atrium (Pin to Atrium), Customize icon (Edit), and Rename folder on phone
  2. Reaction picker search, Pinned messages sheet, Project guests sheet
  3. Main #composer, #comment-sheet / dialog.float-shell[data-phone], #task-dialog, #qs-dialog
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

from cdp import CHROME_REQUIRED, Chrome, find_chrome  # noqa: E402
from qa_board import QAProxy, SeededBoard  # noqa: E402
from qa_shots import _start  # noqa: E402
import test_board_e2e as board_e2e  # noqa: E402

SHOTS = os.environ.get('LYRA_TASK497_SHOTS')
WIDGET_HTML = '<!doctype html><html><body><p>IME probe widget</p></body></html>'


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task497MobileImeE2E(unittest.TestCase):
  board_click = board_e2e.WiredBoardTests.board_click

  @classmethod
  def setUpClass(cls):
    if not find_chrome():
      raise RuntimeError(CHROME_REQUIRED)

  def setUp(self):
    self.board = SeededBoard()
    self.addCleanup(self.board.close)
    self.board.seed()
    self.owner = self.board.owner
    self.proxy = QAProxy(self.board)
    self.addCleanup(self.proxy.close)
    self.conv = self.board.task_conv

  def _open_mobile(self, width=390, height=844, theme='light'):
    c = Chrome().open_page(width, height, mobile=True)
    self.addCleanup(c.close)
    c.send('Emulation.setDeviceMetricsOverride', {
      'width': width, 'height': height, 'deviceScaleFactor': 1, 'mobile': True,
    })
    c.send('Emulation.setEmulatedMedia', {'features': [
      {'name': 'prefers-color-scheme', 'value': theme},
      {'name': 'prefers-reduced-motion', 'value': 'reduce'},
    ]})
    c.send('Emulation.setTouchEmulationEnabled', {'enabled': True, 'maxTouchPoints': 5})
    _start(c, self.proxy.base)
    c.wait_for('!!S.board', timeout=15)
    return c

  def _install_ios_vv(self, c, full_w=390, full_h=844):
    c.eval(f"""(() => {{
      const listeners = new Map();
      const vv = {{
        width: {full_w},
        height: {full_h},
        offsetTop: 0,
        offsetLeft: 0,
        scale: 1,
        addEventListener(t, fn) {{
          if (!listeners.has(t)) listeners.set(t, []);
          listeners.get(t).push(fn);
        }},
        removeEventListener(t, fn) {{
          const a = listeners.get(t);
          if (a) {{ const i = a.indexOf(fn); if (i >= 0) a.splice(i, 1); }}
        }},
        emit(t) {{ (listeners.get(t) || []).slice().forEach((fn) => fn()); }},
      }};
      Object.defineProperty(window, 'visualViewport', {{ configurable: true, get: () => vv }});
      window.__vv = vv;
      KB.coarse = {{ matches: true }};
      // Bind our stub directly to scheduleKeyboard (the real visualViewport listeners were bound at boot).
      vv.addEventListener('resize', scheduleKeyboard);
      vv.addEventListener('scroll', scheduleKeyboard);
      return true;
    }})()""")

  def _set_ios_ime(self, c, vv_h, vv_top=0, expect_kb=True):
    c.eval(f"""(() => {{
      window.__vv.height = {vv_h};
      window.__vv.offsetTop = {vv_top};
      window.__vv.scale = 1;
      window.__vv.emit('resize');
      window.__vv.emit('scroll');
      syncKeyboard();
      return true;
    }})()""")
    if expect_kb:
      c.wait_for(
        f"document.documentElement.dataset.kb === '1' && "
        f"document.documentElement.style.getPropertyValue('--app-h') === '{vv_h}px' && "
        f"document.documentElement.style.getPropertyValue('--app-top') === '{vv_top}px'",
        timeout=5,
      )
    else:
      c.wait_for("document.documentElement.dataset.kb !== '1'", timeout=5)

  def _resize_android(self, c, width, height):
    c.send('Emulation.setDeviceMetricsOverride', {
      'width': width, 'height': height, 'deviceScaleFactor': 1, 'mobile': True,
    })
    c.eval("KB.coarse = { matches: true }; window.dispatchEvent(new Event('resize')); syncKeyboard(); true")
    c.wait_for(f"window.innerHeight === {height}", timeout=5)

  def _open_conv(self, c, cid=None):
    target = cid if cid is not None else self.conv
    c.eval(f'setTab("chats"); openConv({int(target)}, {{user: true}}); true')
    c.wait_for(f'S.conv && S.conv.id === {int(target)} && S.msgsConvId === {int(target)}', timeout=12)

  def _send_widget(self, title='Pulse Monitor'):
    return self.board.agents['dario'].call('POST', f'/api/v1/conversations/{self.conv}/widgets', {
      'html': WIDGET_HTML, 'mode': 'live', 'title': title,
      'summary': f'Summary for {title}', 'height_hint': 140, 'public': {'n': 1},
    })['message']

  def _shot(self, c, name):
    if SHOTS:
      Path(SHOTS).mkdir(parents=True, exist_ok=True)
      c.screenshot(Path(SHOTS) / (name + '.png'))

  def _assert_rect_in_band(self, rect, v_top, v_bottom, label):
    self.assertGreater(rect['height'], 0, f'{label} has zero height: {rect}')
    self.assertGreaterEqual(rect['top'], v_top - 1.5, f'{label} clips above visualViewport [{v_top}, {v_bottom}]: {rect}')
    self.assertLessEqual(rect['bottom'], v_bottom + 1.5, f'{label} clips behind IME [{v_top}, {v_bottom}]: {rect}')

  def test_ios_safari_add_to_atrium_edit_and_rename_folder(self):
    msg = self._send_widget('Weekly Metrics')
    mid = msg['id']
    c = self._open_mobile(390, 844, theme='light')
    self._install_ios_vv(c, 390, 844)
    self._open_conv(c)
    c.wait_for(f'!!document.querySelector(\'.lw-card[data-widget-mid="{mid}"] .lw-tool[aria-label="More"]\')', timeout=12)

    # Open "Pin to Atrium" from the widget's real More menu on phone.
    c.eval(f'document.querySelector(\'.lw-card[data-widget-mid="{mid}"] .lw-tool[aria-label="More"]\').click(); true')
    c.wait_for('!![...document.querySelectorAll(".lw-menu button")].find(b => b.textContent === "Pin to Atrium")', timeout=6)
    c.eval('[...document.querySelectorAll(".lw-menu button")].find(b => b.textContent === "Pin to Atrium").click(); true')
    c.wait_for('!!document.querySelector(".atrium-pop.is-sheet.is-picker input.atrium-picker-input")', timeout=8)

    # Focus the Label input and open iOS IME with non-zero visualViewport.offsetTop!
    v_top, v_h = 28, 410
    v_bottom = v_top + v_h
    c.eval('document.querySelector(".atrium-pop.is-picker input.atrium-picker-input").focus(); true')
    self._set_ios_ime(c, v_h, v_top, expect_kb=True)
    # Wait one frame for ensureFocusedFieldVisible / layout settle.
    c.eval('new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))')

    box = c.eval("""(() => {
      const pop = document.querySelector('.atrium-pop.is-sheet.is-picker');
      const inp = pop.querySelector('input.atrium-picker-input');
      const foot = pop.querySelector('.atrium-picker-foot');
      const submit = foot.querySelector('button[type="submit"]');
      const rect = el => { const r = el.getBoundingClientRect(); return { top: r.top, bottom: r.bottom, left: r.left, right: r.right, height: r.height, width: r.width }; };
      const sr = submit.getBoundingClientRect();
      const hit = document.elementFromPoint(sr.left + sr.width / 2, sr.top + sr.height / 2);
      return {
        pop: rect(pop),
        inp: rect(inp),
        foot: rect(foot),
        submit: rect(submit),
        submitText: submit.textContent,
        submitHit: !!(hit && (hit === submit || submit.contains(hit))),
        hitDesc: hit ? (hit.tagName + '#' + hit.id + '.' + String(hit.className)) : 'null',
        kbH: document.documentElement.style.getPropertyValue('--kb-h'),
        topbarHidden: getComputedStyle(document.querySelector('.topbar')).display === 'none',
      };
    })()""")
    self.assertEqual(box['kbH'], '406px')
    self.assertTrue(box['topbarHidden'])
    self.assertEqual(box['submitText'], 'Pin')
    self._assert_rect_in_band(box['pop'], v_top, v_bottom, 'Atrium picker sheet (iOS)')
    self._assert_rect_in_band(box['inp'], v_top, v_bottom, 'Atrium label input (iOS)')
    self._assert_rect_in_band(box['foot'], v_top, v_bottom, 'Atrium footer (iOS)')
    self._assert_rect_in_band(box['submit'], v_top, v_bottom, 'Add to Atrium button (iOS)')
    self.assertLessEqual(box['inp']['bottom'], box['foot']['top'] + 1.5, f'input overlaps docked footer: {box}')
    self.assertTrue(box['submitHit'], f'Add to Atrium button obstructed at center point: {box}')
    self._shot(c, '497-atrium-pin-ios-light')

    # Type a custom label and submit via the visible "Add to Atrium" button!
    c.eval("""(() => {
      const inp = document.querySelector('.atrium-pop.is-picker input.atrium-picker-input');
      inp.value = 'Daily Pulse';
      inp.dispatchEvent(new Event('input', { bubbles: true }));
      document.querySelector('.atrium-pop.is-picker .atrium-picker-foot button[type="submit"]').click();
      return true;
    })()""")
    c.wait_for('!document.querySelector(".atrium-pop.is-picker")', timeout=8)
    self._set_ios_ime(c, 844, 0, expect_kb=False)
    layout = self.owner.call('GET', '/api/v1/atrium')
    self.assertTrue(any(it['label'] == 'Daily Pulse' for it in layout['items']), layout['items'])
    item_id = next(it['id'] for it in layout['items'] if it['label'] == 'Daily Pulse')

    # Create a folder + item via Atrium ops so we can verify both Customize icon (edit) and Rename folder under iOS IME!
    msg2 = self._send_widget('Folder App')
    rev = layout['rev']
    f_out = self.owner.call('POST', '/api/v1/atrium/ops', {
      'expected_rev': rev,
      'ops': [
        {'op': 'folder_create', 'name': 'Tools', 'before': None, 'temp_id': 'f1'},
        {'op': 'pin', 'widget_message_id': msg2['id'], 'label': 'Folder App', 'icon_ref': 'auto', 'folder_id': 'f1', 'before': None},
      ],
    })
    folder_id = f_out['folders'][0]['id']
    c.wait_for('document.querySelectorAll(".atrium-bar .atrium-cell").length > 0', timeout=8)

    # Open Atrium phone drawer sheet and trigger Customize icon (edit) on Daily Pulse under iOS IME!
    c.eval("""(() => {
      const more = document.querySelector('.atrium-bar [data-at-overflow="1"], .atrium-bar .atrium-cell');
      if (more) more.click();
      return true;
    })()""")
    c.wait_for('!!document.querySelector(".atrium-pop.is-sheet")', timeout=6)
    c.eval(f"""(() => {{
      const cell = document.querySelector('.atrium-pop .atrium-grid-cell[data-at-item="{item_id}"]');
      if (cell) cell.dispatchEvent(new MouseEvent('contextmenu', {{ bubbles: true, cancelable: true, clientX: 80, clientY: 120 }}));
      return true;
    }})()""")
    c.wait_for('!!document.querySelector(".atrium-pop.is-menu")', timeout=6)
    c.eval("""(() => {
      const btn = [...document.querySelectorAll('.atrium-pop.is-menu button')].find(b => b.textContent.includes('Change icon'));
      if (btn) btn.click();
      return true;
    })()""")
    c.wait_for('!!document.querySelector(".atrium-pop.is-sheet.is-picker[aria-label=\\"Customize Atrium icon\\"] input")', timeout=6)
    self._set_ios_ime(c, 360, 20, expect_kb=True)
    c.eval('new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))')
    ed = c.eval("""(() => {
      const pop = document.querySelector('.atrium-pop.is-sheet.is-picker');
      const inp = pop.querySelector('input.atrium-picker-input');
      const foot = pop.querySelector('.atrium-picker-foot');
      const submit = foot.querySelector('button[type="submit"]');
      const rect = el => { const r = el.getBoundingClientRect(); return { top: r.top, bottom: r.bottom, height: r.height }; };
      return { pop: rect(pop), inp: rect(inp), foot: rect(foot), submit: rect(submit), submitText: submit.textContent };
    })()""")
    self.assertEqual(ed['submitText'], 'Save')
    self._assert_rect_in_band(ed['pop'], 20, 380, 'Customize icon sheet (iOS)')
    self._assert_rect_in_band(ed['inp'], 20, 380, 'Customize icon input (iOS)')
    self._assert_rect_in_band(ed['submit'], 20, 380, 'Customize icon Save (iOS)')
    self.assertLessEqual(ed['inp']['bottom'], ed['foot']['top'] + 1.5, ed)
    c.eval("""(() => {
      const inp = document.querySelector('.atrium-pop.is-picker input.atrium-picker-input');
      inp.value = 'Pulse Edited';
      inp.dispatchEvent(new Event('input', { bubbles: true }));
      document.querySelector('.atrium-pop.is-picker .atrium-picker-foot button[type="submit"]').click();
      return true;
    })()""")
    c.wait_for('!document.querySelector(".atrium-pop.is-picker")', timeout=8)
    self._set_ios_ime(c, 844, 0, expect_kb=False)
    self.assertTrue(any(it['label'] == 'Pulse Edited' for it in self.owner.call('GET', '/api/v1/atrium')['items']))

    # Trigger Rename folder via context action on the folder cell inside the Atrium sheet under short landscape IME (185px -> minimal!).
    c.eval(f"""(() => {{
      const cell = document.querySelector('.atrium-pop .atrium-grid-cell[data-at-folder="{folder_id}"]');
      if (cell) cell.dispatchEvent(new MouseEvent('contextmenu', {{ bubbles: true, cancelable: true, clientX: 80, clientY: 120 }}));
      return true;
    }})()""")
    c.wait_for('!!document.querySelector(".atrium-pop.is-menu")', timeout=6)
    c.eval("""(() => {
      const btn = [...document.querySelectorAll('.atrium-pop.is-menu button')].find(b => b.textContent.includes('Rename folder'));
      if (btn) btn.click();
      return true;
    })()""")
    c.wait_for('!!document.querySelector(".atrium-pop.is-sheet.is-picker[aria-label=\\"Rename folder\\"] input")', timeout=6)
    self._set_ios_ime(c, 185, 16, expect_kb=True)
    c.wait_for("document.documentElement.dataset.kbFit === 'minimal'", timeout=5)
    ren = c.eval("""(() => {
      const pop = document.querySelector('.atrium-pop.is-sheet.is-picker');
      const inp = pop.querySelector('input.atrium-picker-input');
      const submit = pop.querySelector('.atrium-picker-foot button[type="submit"]');
      const rect = el => { const r = el.getBoundingClientRect(); return { top: r.top, bottom: r.bottom, height: r.height }; };
      return { pop: rect(pop), inp: rect(inp), submit: rect(submit) };
    })()""")
    self._assert_rect_in_band(ren['pop'], 16, 201, 'Rename folder sheet (iOS minimal)')
    self._assert_rect_in_band(ren['inp'], 16, 201, 'Rename folder input (iOS minimal)')
    self._assert_rect_in_band(ren['submit'], 16, 201, 'Rename folder Save (iOS minimal)')
    self.assertLessEqual(ren['inp']['bottom'], ren['submit']['top'] + 1.5, ren)
    c.eval("""(() => {
      const inp = document.querySelector('.atrium-pop.is-picker input.atrium-picker-input');
      inp.value = 'Ops';
      inp.dispatchEvent(new Event('input', { bubbles: true }));
      document.querySelector('.atrium-pop.is-picker .atrium-picker-foot button[type="submit"]').click();
      return true;
    })()""")
    c.wait_for('!document.querySelector(".atrium-pop.is-picker[aria-label=\\"Rename folder\\"]")', timeout=8)
    self.assertEqual(self.owner.call('GET', '/api/v1/atrium')['folders'][0]['name'], 'Ops')
    self.assertEqual(c.console_problems(), [])

  def test_android_resizes_content_portrait_and_short_landscape_atrium(self):
    msg = self._send_widget('Android Pin Check')
    mid = msg['id']
    c = self._open_mobile(390, 844, theme='dark')
    self._open_conv(c)
    c.wait_for(f'!!document.querySelector(\'.lw-card[data-widget-mid="{mid}"] .lw-tool[aria-label="More"]\')', timeout=12)

    # Open Pin to Atrium on phone.
    c.eval(f'document.querySelector(\'.lw-card[data-widget-mid="{mid}"] .lw-tool[aria-label="More"]\').click(); true')
    c.wait_for('!![...document.querySelectorAll(".lw-menu button")].find(b => b.textContent === "Pin to Atrium")', timeout=6)
    c.eval('[...document.querySelectorAll(".lw-menu button")].find(b => b.textContent === "Pin to Atrium").click(); true')
    c.wait_for('!!document.querySelector(".atrium-pop.is-sheet.is-picker input.atrium-picker-input")', timeout=8)

    # Focus the Label input BEFORE onRuntimes/resize so we prove removeBarDom(false) preserves focus on empty Atrium!
    c.eval('document.querySelector(".atrium-pop.is-picker input.atrium-picker-input").focus(); atriumUI.onRuntimes([]); true')
    self.assertTrue(
      c.eval('document.activeElement === document.querySelector(".atrium-pop.is-picker input.atrium-picker-input")'),
      'removeBarDom(false) must not steal focus from the kept mode=pin picker input',
    )

    # 1. Android portrait IME shrink: 390x420 (layout & visualViewport shrink together, data-kb NOT set!).
    self._resize_android(c, 390, 420)
    self.assertTrue(
      c.eval('document.activeElement === document.querySelector(".atrium-pop.is-picker input.atrium-picker-input")'),
      'portrait resize must keep focus inside the kept mode=pin picker input',
    )
    c.eval('new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))')
    port = c.eval("""(() => {
      const pop = document.querySelector('.atrium-pop.is-sheet.is-picker');
      const scrim = document.querySelector('.atrium-scrim');
      const inp = pop.querySelector('input.atrium-picker-input');
      const foot = pop.querySelector('.atrium-picker-foot');
      const submit = foot.querySelector('button[type="submit"]');
      const rect = el => { const r = el.getBoundingClientRect(); return { top: r.top, bottom: r.bottom, height: r.height }; };
      return {
        kb: document.documentElement.dataset.kb || '',
        scrimBeforePop: !!(scrim && pop && (scrim.compareDocumentPosition(pop) & Node.DOCUMENT_POSITION_FOLLOWING)),
        sheetLock: document.documentElement.classList.contains('atrium-sheet-open'),
        pop: rect(pop), inp: rect(inp), foot: rect(foot), submit: rect(submit),
      };
    })()""")
    self.assertEqual(port['kb'], '', 'Android resizes-content must not set data-kb=1')
    self.assertTrue(port['scrimBeforePop'], port)
    self.assertTrue(port['sheetLock'], port)
    self._assert_rect_in_band(port['pop'], 0, 420, 'Atrium picker sheet (Android portrait)')
    self._assert_rect_in_band(port['inp'], 0, 420, 'Atrium label input (Android portrait)')
    self._assert_rect_in_band(port['submit'], 0, 420, 'Add to Atrium button (Android portrait)')
    self.assertLessEqual(port['inp']['bottom'], port['foot']['top'] + 1.5, port)
    self._shot(c, '497-atrium-pin-android-dark')

    # 1b. Sheet -> floating transition (1024x700): removes .atrium-scrim and unlocks sheet scroll, keeping picker open.
    self._resize_android(c, 1024, 700)
    flt = c.eval("""(() => {
      const pop = document.querySelector('.atrium-pop.is-picker');
      return {
        hasPop: !!pop,
        isSheet: !!(pop && pop.classList.contains('is-sheet')),
        hasScrim: !!document.querySelector('.atrium-scrim'),
        sheetLock: document.documentElement.classList.contains('atrium-sheet-open'),
      };
    })()""")
    self.assertEqual(flt, {'hasPop': True, 'isSheet': False, 'hasScrim': False, 'sheetLock': False}, flt)

    # 1c. Floating -> sheet via coarse short height (1024x420, non-compact width): recreates .atrium-scrim before popover!
    self._resize_android(c, 1024, 420)
    sh2 = c.eval("""(() => {
      const pop = document.querySelector('.atrium-pop.is-sheet.is-picker');
      const scrim = document.querySelector('.atrium-scrim');
      return {
        hasSheet: !!pop,
        scrimBeforePop: !!(scrim && pop && (scrim.compareDocumentPosition(pop) & Node.DOCUMENT_POSITION_FOLLOWING)),
      };
    })()""")
    self.assertEqual(sh2, {'hasSheet': True, 'scrimBeforePop': True}, sh2)

    # 2. Android short landscape IME shrink: 667x185 -> data-kb-fit="minimal", scrim + input + submit all valid!
    self._resize_android(c, 667, 185)
    self.assertTrue(c.eval('!!document.querySelector(".atrium-pop.is-picker input.atrium-picker-input")'),
                    c.eval('[...document.querySelectorAll(".atrium-pop")].map(e => e.className)'))
    c.eval('document.querySelector(".atrium-pop.is-picker input.atrium-picker-input").focus(); syncKeyboard(); true')
    c.wait_for("document.documentElement.dataset.kbFit === 'minimal'", timeout=5)
    c.eval('new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))')
    land = c.eval("""(() => {
      const pop = document.querySelector('.atrium-pop.is-sheet.is-picker');
      const scrim = document.querySelector('.atrium-scrim');
      const inp = pop.querySelector('input.atrium-picker-input');
      const foot = pop.querySelector('.atrium-picker-foot');
      const submit = foot.querySelector('button[type="submit"]');
      const rect = el => { const r = el.getBoundingClientRect(); return { top: r.top, bottom: r.bottom, height: r.height }; };
      return {
        scrimBeforePop: !!(scrim && pop && (scrim.compareDocumentPosition(pop) & Node.DOCUMENT_POSITION_FOLLOWING)),
        pop: rect(pop), inp: rect(inp), foot: rect(foot), submit: rect(submit),
      };
    })()""")
    self.assertTrue(land['scrimBeforePop'], land)
    self._assert_rect_in_band(land['pop'], 0, 185, 'Atrium picker sheet (Android short landscape)')
    self._assert_rect_in_band(land['inp'], 0, 185, 'Atrium label input (Android short landscape)')
    self._assert_rect_in_band(land['submit'], 0, 185, 'Add to Atrium button (Android short landscape)')
    self.assertLessEqual(land['inp']['bottom'], land['foot']['top'] + 1.5, land)

    # Submit cleanly from Android short landscape!
    c.eval("""(() => {
      const inp = document.querySelector('.atrium-pop.is-picker input.atrium-picker-input');
      inp.value = 'Landscape Pin';
      inp.dispatchEvent(new Event('input', { bubbles: true }));
      document.querySelector('.atrium-pop.is-picker .atrium-picker-foot button[type="submit"]').click();
      return true;
    })()""")
    c.wait_for('!document.querySelector(".atrium-pop.is-picker")', timeout=8)
    self.assertTrue(any(it['label'] == 'Landscape Pin' for it in self.owner.call('GET', '/api/v1/atrium')['items']))
    self.assertEqual(c.console_problems(), [])

  def test_aligned_mobile_sheets_reaction_picker_pins_guests_dialogs_and_composers(self):
    # Seed two agent messages + pins + guest on a project so every real overlay (incl. .rx-add and #pinned-popover) opens!
    sent = self.board.agents['dario'].call('POST', f'/api/v1/conversations/{self.conv}/messages', {
      'body': 'Mobile IME alignment message for reactions, pins, and comments.',
    })['message']
    sent2 = self.board.agents['dario'].call('POST', f'/api/v1/conversations/{self.conv}/messages', {
      'body': 'Second pinned message for pinned sheet verification.',
    })['message']
    mid = sent['id']
    self.owner.call('POST', f'/api/v1/conversations/{self.conv}/pins', {'message_id': mid})
    self.owner.call('POST', f'/api/v1/conversations/{self.conv}/pins', {'message_id': sent2['id']})
    alice = self.board.seed_guests()['people']['alice'][1]['principal_id']
    proj_id = self.owner.call('GET', '/api/v1/projects')['projects'][0]['id']
    self.owner.call('PATCH', f'/api/v1/admin/guests/{alice}', {'project_ids': [proj_id], 'task_ids': []})

    c = self._open_mobile(390, 844, theme='light')
    self._install_ios_vv(c, 390, 844)
    self._open_conv(c)
    c.wait_for(f'!!document.querySelector(\'.msg[data-msg-id="{mid}"]\')', timeout=10)

    v_top, v_h = 24, 410
    v_bottom = v_top + v_h

    # 1. Main chat #composer under iOS IME + short landscape minimal fit
    c.eval('document.getElementById("compose-body").focus(); true')
    self._set_ios_ime(c, v_h, v_top, expect_kb=True)
    comp = c.eval("""(() => {
      const rect = id => { const r = document.getElementById(id).getBoundingClientRect(); return { top: r.top, bottom: r.bottom, height: r.height }; };
      return { composer: rect('composer'), body: rect('compose-body'), send: rect('compose-send') };
    })()""")
    self._assert_rect_in_band(comp['composer'], v_top, v_bottom, 'Main composer (iOS)')
    self._assert_rect_in_band(comp['body'], v_top, v_bottom, 'Main compose-body (iOS)')
    self._assert_rect_in_band(comp['send'], v_top, v_bottom, 'Main compose-send (iOS)')

    # Short landscape iOS IME (180px -> minimal)
    self._set_ios_ime(c, 180, 12, expect_kb=True)
    c.wait_for("document.documentElement.dataset.kbFit === 'minimal'", timeout=5)
    comp_min = c.eval("""(() => {
      const rect = id => { const r = document.getElementById(id).getBoundingClientRect(); return { top: r.top, bottom: r.bottom, height: r.height }; };
      return { body: rect('compose-body'), send: rect('compose-send') };
    })()""")
    self._assert_rect_in_band(comp_min['body'], 12, 192, 'Main compose-body (iOS minimal)')
    self._assert_rect_in_band(comp_min['send'], 12, 192, 'Main compose-send (iOS minimal)')
    c.eval('document.getElementById("compose-body").blur(); true')
    self._set_ios_ime(c, 844, 0, expect_kb=False)

    # 2. Reaction picker search (.rx-picker.is-sheet) under iOS IME
    c.wait_for(f'!!document.querySelector(\'.msg[data-msg-id="{mid}"] .msg-foot .rx-add\')', timeout=6)
    c.eval(f'document.querySelector(\'.msg[data-msg-id="{mid}"] .msg-foot .rx-add\').click(); true')
    c.wait_for('!!document.querySelector(".rx-picker.is-sheet:popover-open .rp-search")', timeout=8)
    c.eval('document.querySelector(".rx-picker .rp-search").focus(); true')
    self._set_ios_ime(c, v_h, v_top, expect_kb=True)
    rx = c.eval("""(() => {
      const p = document.querySelector('.rx-picker.is-sheet:popover-open');
      const inp = p.querySelector('.rp-search');
      const rect = el => { const r = el.getBoundingClientRect(); return { top: r.top, bottom: r.bottom, height: r.height }; };
      return { box: rect(p), search: rect(inp), padB: getComputedStyle(p).paddingBottom };
    })()""")
    self._assert_rect_in_band(rx['box'], v_top, v_bottom, 'Reaction picker sheet (iOS)')
    self._assert_rect_in_band(rx['search'], v_top, v_bottom, 'Reaction picker search (iOS)')
    self.assertEqual(rx['padB'], '0px')
    c.eval('document.querySelector(".rx-picker .rp-search").blur(); window.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape" })); true')
    c.wait_for('!document.querySelector(".rx-picker:popover-open")', timeout=6)
    self._set_ios_ime(c, 844, 0, expect_kb=False)

    # 3. Pinned messages sheet (.pinned-popover.is-sheet) under iOS IME
    c.wait_for('!!document.querySelector("#pinned-bar:not([hidden]) .pinned-bar-count")', timeout=6)
    c.eval('document.querySelector("#pinned-bar .pinned-bar-count").click(); true')
    c.wait_for('!!document.querySelector("#pinned-popover.is-sheet:not([hidden])")', timeout=6)
    self._set_ios_ime(c, v_h, v_top, expect_kb=True)
    pin_box = c.eval("""(() => {
      const r = document.querySelector('#pinned-popover.is-sheet').getBoundingClientRect();
      return { top: r.top, bottom: r.bottom, height: r.height };
    })()""")
    self._assert_rect_in_band(pin_box, v_top, v_bottom, 'Pinned messages sheet (iOS)')
    c.eval('document.querySelector("#pinned-popover .pinned-pop-close")?.click(); true')
    c.wait_for('document.querySelector("#pinned-popover").hidden', timeout=6)
    self._set_ios_ime(c, 844, 0, expect_kb=False)

    # 4. Comment sheet (#comment-sheet) under iOS IME
    c.eval(f"""(() => {{
      return ensureComments().then(() => {{
        const m = S.msgs.find(x => x.id === {mid});
        commentsUI.openCreate({{ messageId: {mid}, quoteText: 'IME alignment', parentMsg: m, anchorKind: 'body', coords: {{ anchor_start: 0, anchor_end: 10 }} }});
        return true;
      }});
    }})()""")
    c.wait_for('!!document.querySelector("#comment-sheet[open] #comment-sheet-body")', timeout=8)
    c.eval('document.getElementById("comment-sheet-body").focus(); true')
    self._set_ios_ime(c, v_h, v_top, expect_kb=True)
    cs = c.eval("""(() => {
      const rect = sel => { const r = document.querySelector(sel).getBoundingClientRect(); return { top: r.top, bottom: r.bottom, height: r.height }; };
      return {
        sheet: rect('#comment-sheet'),
        body: rect('#comment-sheet-body'),
        send: rect('#comment-sheet .comment-send-btn'),
      };
    })()""")
    self._assert_rect_in_band(cs['sheet'], v_top, v_bottom, 'Comment sheet (iOS)')
    self._assert_rect_in_band(cs['body'], v_top, v_bottom, 'Comment sheet textarea (iOS)')
    self._assert_rect_in_band(cs['send'], v_top, v_bottom, 'Comment sheet send button (iOS)')
    c.eval('document.getElementById("comment-sheet").close(); true')
    self._set_ios_ime(c, 844, 0, expect_kb=False)

    # 5. Project guests sheet (.project-guests-popover.is-sheet) under iOS IME
    c.eval('setTab("projects"); true')
    c.wait_for(f'!!document.querySelector(\'.proj-card[data-project-id="{proj_id}"]\')', timeout=8)
    c.eval(f'document.querySelector(\'.proj-card[data-project-id="{proj_id}"]\').click(); true')
    c.wait_for('!!document.querySelector(".project-guests-btn")', timeout=8)
    c.eval('document.querySelector(".project-guests-btn").click(); true')
    c.wait_for('!!document.querySelector("#project-guests-popover.is-sheet:not([hidden])")', timeout=6)
    self._set_ios_ime(c, v_h, v_top, expect_kb=True)
    pg_box = c.eval("""(() => {
      const r = document.querySelector('#project-guests-popover.is-sheet').getBoundingClientRect();
      return { top: r.top, bottom: r.bottom, height: r.height };
    })()""")
    self._assert_rect_in_band(pg_box, v_top, v_bottom, 'Project guests sheet (iOS)')
    c.eval('document.querySelector("#project-guests-popover .pinned-pop-close")?.click(); true')
    self._set_ios_ime(c, 844, 0, expect_kb=False)

    # 6. Task dialog (#task-dialog) under short iOS IME (220px -> compact, .tf-head unsticks!)
    c.eval(f'openTaskDialog(S.board.projects.find(p => p.id === {proj_id})); true')
    c.wait_for('!!document.querySelector("#task-dialog[open] #tf-title")', timeout=8)
    c.eval('document.getElementById("tf-desc").focus(); true')
    self._set_ios_ime(c, 220, 16, expect_kb=True)
    c.wait_for("document.documentElement.dataset.kbFit === 'compact'", timeout=5)
    c.eval('new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))')
    td = c.eval("""(() => {
      const rect = sel => { const r = document.querySelector(sel).getBoundingClientRect(); return { top: r.top, bottom: r.bottom, height: r.height }; };
      return {
        dlg: rect('#task-dialog'),
        desc: rect('#tf-desc'),
        save: rect('#task-dialog .tf-foot button[type="submit"]'),
        headPos: getComputedStyle(document.querySelector('#task-dialog .tf-head')).position,
      };
    })()""")
    self.assertEqual(td['headPos'], 'static')
    self._assert_rect_in_band(td['dlg'], 16, 236, 'Task dialog (iOS compact)')
    self._assert_rect_in_band(td['desc'], 16, 236, 'Task description (iOS compact)')
    self._assert_rect_in_band(td['save'], 16, 236, 'Task Save button (iOS compact)')
    c.eval('document.getElementById("task-dialog").close(); true')
    self._set_ios_ime(c, 844, 0, expect_kb=False)

    # 7. Quick Switcher (#qs-dialog) under iOS IME (opened via real Search trigger)
    c.eval('document.querySelector(".search-trigger").click(); true')
    c.wait_for('!!document.querySelector("#qs-dialog[open] #qs-input")', timeout=6)
    c.eval('document.getElementById("qs-input").focus(); true')
    self._set_ios_ime(c, v_h, v_top, expect_kb=True)
    qs = c.eval("""(() => {
      const rect = sel => { const r = document.querySelector(sel).getBoundingClientRect(); return { top: r.top, bottom: r.bottom, height: r.height }; };
      return { dlg: rect('#qs-dialog'), inp: rect('#qs-input') };
    })()""")
    self._assert_rect_in_band(qs['dlg'], v_top, v_bottom, 'Quick Switcher dialog (iOS)')
    self._assert_rect_in_band(qs['inp'], v_top, v_bottom, 'Quick Switcher input (iOS)')
    c.eval('document.getElementById("qs-dialog").close(); true')
    self._set_ios_ime(c, 844, 0, expect_kb=False)

    # 8. Conversation overflow actions sheet (.conv-actions-menu.is-sheet) under iOS IME
    self._open_conv(c)
    c.wait_for('!!document.querySelector(".conv-overflow-btn")', timeout=6)
    c.eval('document.querySelector(".conv-overflow-btn").click(); true')
    c.wait_for('!!document.querySelector(".conv-actions-menu.is-sheet:not([hidden])")', timeout=6)
    self._set_ios_ime(c, v_h, v_top, expect_kb=True)
    ov = c.eval("""(() => {
      const r = document.querySelector('.conv-actions-menu.is-sheet').getBoundingClientRect();
      return { top: r.top, bottom: r.bottom, height: r.height };
    })()""")
    self._assert_rect_in_band(ov, v_top, v_bottom, 'Conv actions menu sheet (iOS)')
    c.eval('document.querySelector(".conv-ov-scrim")?.click(); true')
    self._set_ios_ime(c, 844, 0, expect_kb=False)

    self.assertEqual(c.console_problems(), [])


if __name__ == '__main__':
  unittest.main()
