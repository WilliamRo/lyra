"""Headless Chromium E2E tests for Task #410, as revised by Task #440:
Task #410 put Arrange mode's Done button at the left edge of #atrium-bar so icons never shift. Task #440 removed the
button (a click outside, Esc or the menu end arranging), so these tests now check that no Done appears anywhere and
that curated/temp icons still keep 0px horizontal shift on enter/exit, with the empty-folder More on the left.
"""

import os
from pathlib import Path
import re
import sys
import time
import unittest

TESTS = Path(__file__).resolve().parent
STATIC = TESTS.parent / 'lyra_server' / 'static'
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
class Task410AtriumDoneLeftE2E(unittest.TestCase):
  """Real headless Chromium E2E tests for Task #410 left-edge Done button."""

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

  def _open_page(self, width=1440, height=900, theme='light', coarse=False):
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
    c.wait_for('!!S.board && !!document.querySelector("#atrium-bar .atrium-cell")', timeout=12)
    return c

  def _assert_clean(self, c):
    res = c.eval('({ errs: window.__errs || [], csp: window.__csp || [] })')
    self.assertEqual(res['errs'], [], f'JS errors: {res["errs"]}')
    self.assertEqual(res['csp'], [], f'CSP violations: {res["csp"]}')

  def _snapshot_cells(self, c):
    return c.eval("""Array.from(document.querySelectorAll('#atrium-bar .atrium-cell')).map((el) => {
      const r = el.getBoundingClientRect();
      return { key: el.getAttribute('data-at-key'), label: el.getAttribute('aria-label'), left: r.left, right: r.right };
    })""")

  def test_desktop_done_left_zero_shift_roving_and_themes(self):
    w1 = self._send_widget('Alpha')
    w2 = self._send_widget('Beta')
    w3 = self._send_widget('Gamma')
    self._api_ops([
      # Task #430: a new pin goes to the left, so pin in reverse.
      {'op': 'pin', 'widget_message_id': w3['id'], 'label': 'Gamma', 'icon_ref': 'glyph:note:rose', 'folder_id': None, 'before': None},
      {'op': 'pin', 'widget_message_id': w2['id'], 'label': 'Beta', 'icon_ref': 'glyph:flask:teal', 'folder_id': None, 'before': None},
      {'op': 'pin', 'widget_message_id': w1['id'], 'label': 'Alpha', 'icon_ref': 'glyph:chart:ink', 'folder_id': None, 'before': None},
    ])

    for vw, vh in ((1440, 900), (1280, 800)):
      for theme in ('light', 'dark'):
        with self.subTest(width=vw, theme=theme):
          c = self._open_page(vw, vh, theme=theme, coarse=False)
          before = self._snapshot_cells(c)
          self.assertEqual(len(before), 3, before)

          c.eval('atriumUI.openArrange(true)')
          c.wait_for('document.getElementById("atrium-bar").classList.contains("is-arranging") && !document.querySelector(".atrium-done")', timeout=5)
          probe = c.eval("""(() => {
            const bar = document.getElementById('atrium-bar');
            const done = bar.querySelector('.atrium-done');
            const cells = Array.from(bar.querySelectorAll('.atrium-cell'));
            return {
              hasDone: !!done || [...bar.querySelectorAll('button')].some((b) => b.textContent.trim() === 'Done'),
              cells: cells.map((el) => ({ key: el.getAttribute('data-at-key'), left: el.getBoundingClientRect().left })),
            };
          })()""")
          self.assertFalse(probe['hasDone'], probe)
          for b, a in zip(before, probe['cells']):
            self.assertEqual(b['key'], a['key'])
            self.assertAlmostEqual(b['left'], a['left'], delta=0.5, msg=(vw, theme, b, a))

          # Keyboard roving tabindex traverses .atrium-cell only.
          c.eval('document.querySelector("#atrium-bar .atrium-cell").focus()')
          _press(c, 'ArrowLeft', 'ArrowLeft', 37)
          self.assertEqual(c.eval('document.activeElement?.getAttribute("aria-label")'), 'Gamma')
          _press(c, 'ArrowRight', 'ArrowRight', 39)
          self.assertEqual(c.eval('document.activeElement?.getAttribute("aria-label")'), 'Alpha')
          _press(c, 'End', 'End', 35)
          self.assertEqual(c.eval('document.activeElement?.getAttribute("aria-label")'), 'Gamma')
          _press(c, 'Home', 'Home', 36)
          self.assertEqual(c.eval('document.activeElement?.getAttribute("aria-label")'), 'Alpha')

          # Leaving arrange mode keeps every icon at 0px shift.
          c.eval('atriumUI.openArrange(false)')
          c.wait_for('!document.getElementById("atrium-bar").classList.contains("is-arranging") && !document.querySelector("#atrium-bar .atrium-done")', timeout=5)
          after = self._snapshot_cells(c)
          for b, a in zip(before, after):
            self.assertEqual(b['key'], a['key'])
            self.assertAlmostEqual(b['left'], a['left'], delta=0.5, msg=(vw, theme, b, a))
          self._assert_clean(c)

  def test_drag_reorder_drop_line_and_folder_to_top_with_done_left(self):
    w1 = self._send_widget('One')
    w2 = self._send_widget('Two')
    w3 = self._send_widget('InFolder')
    self._api_ops([
      # Task #430: a new pin goes to the left, so pin in reverse.
      {'op': 'pin', 'widget_message_id': w2['id'], 'label': 'Two', 'icon_ref': 'glyph:flask:teal', 'folder_id': None, 'before': None},
      {'op': 'pin', 'widget_message_id': w1['id'], 'label': 'One', 'icon_ref': 'glyph:chart:ink', 'folder_id': None, 'before': None},
      {'op': 'folder_create', 'name': 'Box', 'before': None, 'temp_id': 'fb'},
      {'op': 'pin', 'widget_message_id': w3['id'], 'label': 'InFolder', 'icon_ref': 'glyph:note:rose', 'folder_id': 'fb', 'before': None},
    ])
    c = self._open_page(1440, 900, theme='light', coarse=False)
    c.eval('atriumUI.openArrange(true)')
    c.wait_for('!document.querySelector(".atrium-done") && !!document.querySelector("#atrium-bar [data-at-folder]")', timeout=5)

    # 1. A top-bar drag onto the left edge of cell[0] reorders live (Task #440): a ghost, no drop line.
    rev_before = self.home.owner.call('GET', '/api/v1/atrium')['rev']
    drag_probe = c.eval("""(() => {
      const bar = document.getElementById('atrium-bar');
      const cells = Array.from(bar.querySelectorAll('.atrium-cell'));
      const r0 = cells[0].getBoundingClientRect();
      const r1 = cells[1].getBoundingClientRect();
      const mk = (type, x, y) => new PointerEvent(type, {
        bubbles: true, cancelable: true, clientX: x, clientY: y,
        pointerId: 11, pointerType: 'mouse', button: 0, buttons: type === 'pointerup' ? 0 : 1,
      });
      cells[1].dispatchEvent(mk('pointerdown', r1.left + r1.width / 2, r1.top + r1.height / 2));
      document.dispatchEvent(mk('pointermove', (r0.left + r1.left) / 2 + r1.width / 2, r1.top + r1.height / 2));
      document.dispatchEvent(mk('pointermove', r0.left + 4, r0.top + r0.height / 2));
      const line = !!bar.querySelector('.atrium-drop-line');
      const ghost = !!document.querySelector('.atrium-drag-ghost');
      document.dispatchEvent(mk('pointerup', r0.left + 4, r0.top + r0.height / 2));
      return { line, ghost };
    })()""")
    self.assertEqual(drag_probe, {'line': False, 'ghost': True})
    c.wait_for(f'atriumUI.getState().rev > {rev_before}', timeout=8)
    reordered = c.eval("Array.from(document.querySelectorAll('#atrium-bar .atrium-cell')).map((e) => e.getAttribute('aria-label'))")
    self.assertEqual(reordered[:2], ['Two', 'One'], reordered)

    # 2. Dragging a folder child onto the right edge of the last curated cell places the drop line there and promotes it to the top.
    rev_before_top = self.home.owner.call('GET', '/api/v1/atrium')['rev']
    c.eval('document.querySelector("#atrium-bar [data-at-folder]").click()')
    c.wait_for('!!document.querySelector(".atrium-pop.is-folder .atrium-grid-cell")', timeout=5)
    top_probe = c.eval("""(() => {
      const bar = document.getElementById('atrium-bar');
      const curated = Array.from(bar.querySelectorAll('.atrium-cell:not([data-at-temp="1"]):not([data-at-overflow="1"])'));
      const last = curated[curated.length - 1];
      const child = document.querySelector('.atrium-pop.is-folder .atrium-grid-cell');
      const lr = last.getBoundingClientRect();
      const dr = { left: lr.right - 9, width: 6, top: lr.top, height: lr.height };
      const cr = child.getBoundingClientRect();
      const mk = (type, x, y) => new PointerEvent(type, {
        bubbles: true, cancelable: true, clientX: x, clientY: y,
        pointerId: 12, pointerType: 'mouse', button: 0, buttons: type === 'pointerup' ? 0 : 1,
      });
      child.dispatchEvent(mk('pointerdown', cr.left + cr.width / 2, cr.top + cr.height / 2));
      document.dispatchEvent(mk('pointermove', dr.left + dr.width / 2, dr.top + dr.height / 2));
      const line = bar.querySelector('.atrium-drop-line');
      const lineRect = line ? line.getBoundingClientRect() : null;
      document.dispatchEvent(mk('pointerup', dr.left + dr.width / 2, dr.top + dr.height / 2));
      return {
        hasLine: !!lineRect,
        lineLeft: lineRect ? lineRect.left : null,
        lastRight: lr.right,
      };
    })()""")
    self.assertTrue(top_probe['hasLine'], top_probe)
    self.assertGreaterEqual(top_probe['lineLeft'], top_probe['lastRight'] - 3, top_probe)
    c.wait_for(f'atriumUI.getState().rev > {rev_before_top}', timeout=8)
    promoted = c.eval("Array.from(document.querySelectorAll('#atrium-bar .atrium-cell')).map((e) => e.getAttribute('aria-label'))")
    self.assertIn('InFolder', promoted, promoted)

    # Box is now an empty folder created live during Arrange: More sits at the left; leaving arrange mode causes 0px shift.
    c.wait_for('!!document.querySelector("#atrium-bar [data-at-overflow=\\"1\\"]")', timeout=5)
    order_arr = c.eval("""(() => {
      const bar = document.getElementById('atrium-bar');
      return Array.from(bar.children).map((e) =>
        e.classList.contains('atrium-done') ? 'done' :
        e.getAttribute('data-at-overflow') === '1' ? 'more' :
        e.getAttribute('aria-label')
      );
    })()""")
    self.assertEqual(order_arr, ['more', 'Two', 'One', 'InFolder'], order_arr)
    before_exit = self._snapshot_cells(c)
    survivors_before = [x for x in before_exit if x['label'] in ('Two', 'One', 'InFolder')]
    c.eval('atriumUI.openArrange(false)')
    c.wait_for('!document.getElementById("atrium-bar").classList.contains("is-arranging") && !document.querySelector("#atrium-bar .atrium-done") && !document.querySelector("#atrium-bar [data-at-overflow=\\"1\\"]")', timeout=5)
    after_exit = self._snapshot_cells(c)
    self.assertEqual([x['label'] for x in after_exit], ['Two', 'One', 'InFolder'])
    for b, a in zip(survivors_before, after_exit):
      self.assertAlmostEqual(b['left'], a['left'], delta=0.5, msg=(b, a))
    self._assert_clean(c)

  def test_empty_folder_more_left_zero_shift_popover_and_roving(self):
    w1 = self._send_widget('Alpha')
    w2 = self._send_widget('Beta')
    self._api_ops([
      # Task #430: a new pin goes to the left, so pin in reverse.
      {'op': 'pin', 'widget_message_id': w2['id'], 'label': 'Beta', 'icon_ref': 'glyph:flask:teal', 'folder_id': None, 'before': None},
      {'op': 'pin', 'widget_message_id': w1['id'], 'label': 'Alpha', 'icon_ref': 'glyph:chart:ink', 'folder_id': None, 'before': None},
      {'op': 'folder_create', 'name': 'EmptyBox', 'before': None, 'temp_id': 'eb'},
    ])

    for vw, vh in ((1440, 900), (1280, 800)):
      for theme in ('light', 'dark'):
        with self.subTest(width=vw, theme=theme):
          c = self._open_page(vw, vh, theme=theme, coarse=False)
          before = self._snapshot_cells(c)
          self.assertEqual([x['label'] for x in before], ['Alpha', 'Beta'], before)

          c.eval('atriumUI.openArrange(true)')
          c.wait_for('document.getElementById("atrium-bar").classList.contains("is-arranging") && !document.querySelector(".atrium-done") && !!document.querySelector("#atrium-bar [data-at-overflow=\\"1\\"]")', timeout=5)
          probe = c.eval("""(() => {
            const bar = document.getElementById('atrium-bar');
            const kids = Array.from(bar.children);
            const done = bar.querySelector('.atrium-done');
            const more = bar.querySelector('[data-at-overflow="1"]');
            const alpha = kids[1];
            const beta = kids[2];
            const mr = more.getBoundingClientRect();
            const ar = alpha.getBoundingClientRect();
            const br = beta.getBoundingClientRect();
            return {
              order: kids.map((e) =>
                e.classList.contains('atrium-done') ? 'done' :
                e.getAttribute('data-at-overflow') === '1' ? 'more' :
                e.getAttribute('aria-label')
              ),
              hasDone: !!done,
              moreLeft: mr.left,
              moreRight: mr.right,
              alphaLeft: ar.left,
              betaLeft: br.left,
            };
          })()""")
          self.assertEqual(probe['order'], ['more', 'Alpha', 'Beta'], probe)
          self.assertFalse(probe['hasDone'], probe)
          self.assertLessEqual(probe['moreRight'], probe['alphaLeft'] + 0.01, probe)
          self.assertAlmostEqual(before[0]['left'], probe['alphaLeft'], delta=0.5, msg=(vw, theme, before, probe))
          self.assertAlmostEqual(before[1]['left'], probe['betaLeft'], delta=0.5, msg=(vw, theme, before, probe))

          # Roving keyboard navigation follows left-to-right order: More -> Alpha -> Beta -> More.
          c.eval('document.querySelector("#atrium-bar [data-at-overflow=\\"1\\"]").focus()')
          _press(c, 'ArrowRight', 'ArrowRight', 39)
          self.assertEqual(c.eval('document.activeElement?.getAttribute("aria-label")'), 'Alpha')
          _press(c, 'ArrowRight', 'ArrowRight', 39)
          self.assertEqual(c.eval('document.activeElement?.getAttribute("aria-label")'), 'Beta')
          _press(c, 'ArrowRight', 'ArrowRight', 39)
          self.assertEqual(c.eval('document.activeElement?.getAttribute("data-at-overflow")'), '1')
          _press(c, 'ArrowLeft', 'ArrowLeft', 37)
          self.assertEqual(c.eval('document.activeElement?.getAttribute("aria-label")'), 'Beta')
          _press(c, 'Home', 'Home', 36)
          self.assertEqual(c.eval('document.activeElement?.getAttribute("data-at-overflow")'), '1')
          _press(c, 'End', 'End', 35)
          self.assertEqual(c.eval('document.activeElement?.getAttribute("aria-label")'), 'Beta')

          # More popover opens cleanly anchored to left More and manages the empty folder.
          c.eval('document.querySelector("#atrium-bar [data-at-overflow=\\"1\\"]").click()')
          c.wait_for('!!document.querySelector(".atrium-pop.is-overflow [data-at-empty-folder]")', timeout=5)
          pop = c.eval("""(() => {
            const p = document.querySelector('.atrium-pop.is-overflow');
            const m = document.querySelector('#atrium-bar [data-at-overflow="1"]');
            const pr = p.getBoundingClientRect();
            const mr = m.getBoundingClientRect();
            return {
              text: p.textContent,
              inViewport: pr.left >= 0 && pr.right <= window.innerWidth,
              nearMore: Math.abs(pr.left - mr.left) <= 12,
            };
          })()""")
          self.assertIn('EmptyBox', pop['text'], pop)
          self.assertTrue(pop['inViewport'], pop)
          self.assertTrue(pop['nearMore'], pop)
          _press(c, 'Escape', 'Escape', 27)
          c.wait_for('!document.querySelector(".atrium-pop.is-overflow")', timeout=5)

          # Leaving arrange mode removes More with 0px shift on Alpha and Beta.
          c.eval('atriumUI.openArrange(false)')
          c.wait_for('!document.getElementById("atrium-bar").classList.contains("is-arranging") && !document.querySelector("#atrium-bar .atrium-done") && !document.querySelector("#atrium-bar [data-at-overflow=\\"1\\"]")', timeout=5)
          after = self._snapshot_cells(c)
          self.assertEqual([x['label'] for x in after], ['Alpha', 'Beta'])
          for b, a in zip(before, after):
            self.assertAlmostEqual(b['left'], a['left'], delta=0.5, msg=(vw, theme, b, a))
          self._assert_clean(c)

  def test_temp_only_with_empty_folder_and_real_overflow_left_of_pins(self):
    # 1. Temp-only + empty folder: [More, sep, T1] with 0px shift on T1.
    tw = self._send_widget('Temp One')
    self._api_ops([
      {'op': 'folder_create', 'name': 'SoloEmpty', 'before': None, 'temp_id': 'se'},
    ])
    tc = Chrome().open_page(1440, 900, mobile=False)
    self.addCleanup(tc.close)
    tc.send('Emulation.setDeviceMetricsOverride', {'width': 1440, 'height': 900, 'deviceScaleFactor': 1, 'mobile': False})
    name, _, val = self.home.owner.cookie.partition('=')
    tc.send('Network.setCookie', {'name': name, 'value': val, 'domain': '127.0.0.1', 'path': '/'})
    tc.send('Page.addScriptToEvaluateOnNewDocument', {'source': """
      window.__errs = []; window.__csp = [];
      window.addEventListener('error', (e) => window.__errs.push(String(e.message || e.error || e)));
      window.addEventListener('unhandledrejection', (e) => window.__errs.push(String(e.reason || e)));
      document.addEventListener('securitypolicyviolation', (e) => window.__csp.push(e.violatedDirective + ':' + e.blockedURI));
    """})
    tc.navigate(self.home.base + '/')
    tc.wait_for('!!S.board', timeout=12)
    tc.eval(f'callAtrium(1, "rt", [{{ mid: {tw["id"]}, convId: {self.conv}, title: "T1", visible: false, minimized: true, audioPlaying: false, needsYou: false }}]); true')
    tc.wait_for('!!document.querySelector("#atrium-bar .atrium-cell[data-at-temp=\\"1\\"]") && !!atriumUI', timeout=8)
    tc.eval('atriumUI.fetchLayout(); true')
    tc.wait_for('(atriumUI.getState().layout?.folders || []).length === 1', timeout=6)
    t_before = tc.eval('document.querySelector("#atrium-bar .atrium-cell[data-at-temp=\\"1\\"]").getBoundingClientRect().left')
    tc.eval('atriumUI.openArrange(true)')
    tc.wait_for('!document.querySelector(".atrium-done") && !!document.querySelector("#atrium-bar [data-at-overflow=\\"1\\"]")', timeout=5)
    t_order = tc.eval("""Array.from(document.getElementById('atrium-bar').children).map((e) =>
      e.classList.contains('atrium-done') ? 'done' :
      e.getAttribute('data-at-overflow') === '1' ? 'more' :
      e.classList.contains('atrium-sep') ? 'sep' :
      e.getAttribute('data-at-temp') === '1' ? 'temp' : e.tagName
    )""")
    self.assertEqual(t_order, ['more', 'sep', 'temp'], t_order)
    t_during = tc.eval('document.querySelector("#atrium-bar .atrium-cell[data-at-temp=\\"1\\"]").getBoundingClientRect().left')
    self.assertAlmostEqual(t_before, t_during, delta=0.5, msg=(t_before, t_during))
    tc.eval('atriumUI.openArrange(false)')
    tc.wait_for('!document.getElementById("atrium-bar").classList.contains("is-arranging")', timeout=5)
    t_after = tc.eval('document.querySelector("#atrium-bar .atrium-cell[data-at-temp=\\"1\\"]").getBoundingClientRect().left')
    self.assertAlmostEqual(t_before, t_after, delta=0.5, msg=(t_before, t_after))
    self._assert_clean(tc)

    # 2. Real overflow (8 curated, too many for 1160px) keeps More directly left of the curated cells (Task #430).
    with self.home.app.db.tx() as cx:
      cx.execute('UPDATE widget_uploads SET created_at = created_at - 120')
    ws = []
    for i in range(8):
      if i and i % 4 == 0:
        with self.home.app.db.tx() as cx:
          cx.execute('UPDATE widget_uploads SET created_at = created_at - 120')
      ws.append(self._send_widget(f'Ov {i}'))
    self._api_ops([
      {'op': 'pin', 'widget_message_id': ws[i]['id'], 'label': f'P{i + 1}', 'icon_ref': 'auto', 'folder_id': None, 'before': None}
      for i in range(8)
    ])
    oc = self._open_page(1160, 900, theme='light', coarse=False)
    o_before = self._snapshot_cells(oc)
    oc.eval('atriumUI.openArrange(true)')
    oc.wait_for('document.getElementById("atrium-bar").classList.contains("is-arranging") && !document.querySelector(".atrium-done")', timeout=5)
    o_order = oc.eval("""Array.from(document.getElementById('atrium-bar').children).map((e) =>
      e.classList.contains('atrium-done') ? 'done' :
      e.getAttribute('data-at-overflow') === '1' ? 'more' : 'cell'
    )""")
    self.assertEqual(o_order[0], 'more', o_order)
    self.assertEqual(set(o_order[1:]), {'cell'}, o_order)
    o_after = self._snapshot_cells(oc)
    for b, a in zip(o_before, o_after):
      self.assertEqual(b['key'], a['key'])
      self.assertAlmostEqual(b['left'], a['left'], delta=0.5, msg=(b, a))
    self._assert_clean(oc)

  def test_open_more_popover_tracks_live_overflow_transitions(self):
    # Open desktop More popover must rebind its anchor and reposition immediately
    # on live unpin/pin flips between real overflow (More after the running app and divider) and
    # empty-folder-only (More at the left edge, ahead of the running app).
    with self.home.app.db.tx() as cx:
      cx.execute('UPDATE widget_uploads SET created_at = created_at - 120')
    ws = []
    for i in range(8):
      if i and i % 4 == 0:
        with self.home.app.db.tx() as cx:
          cx.execute('UPDATE widget_uploads SET created_at = created_at - 120')
      ws.append(self._send_widget(f'Live {i}'))
    self._api_ops([
      {'op': 'folder_create', 'name': 'LiveEmpty', 'before': None, 'temp_id': 'le'},
    ])
    pinned_count = 0
    probe_js = """(() => {
      const bar = document.getElementById('atrium-bar');
      const pop = document.querySelector('.atrium-pop.is-overflow');
      const more = bar && bar.querySelector('[data-at-overflow="1"]');
      if (!bar || !pop || !more) return null;
      const pr = pop.getBoundingClientRect();
      const mr = more.getBoundingClientRect();
      const pw = pop.offsetWidth || 216;
      const expectedLeft = Math.max(8, Math.min(window.innerWidth - pw - 8, Math.round(mr.left)));
      return {
        moreAfterSep: !!more.previousElementSibling?.classList.contains('atrium-sep'),
        moreIsFirst: bar.children[0] === more,
        popLeft: pr.left,
        moreLeft: mr.left,
        expectedLeft,
        inViewport: pr.left >= 0 && pr.right <= window.innerWidth,
      };
    })()"""

    for vw, vh, start in ((1100, 800, 2), (1180, 900, 3)):
      with self.subTest(width=vw):
        pins = max(start, pinned_count)
        if pinned_count < pins:
          self._api_ops([
            {'op': 'pin', 'widget_message_id': ws[i]['id'], 'label': f'L{i + 1}', 'icon_ref': 'auto', 'folder_id': None, 'before': None}
            for i in range(pinned_count, pins)
          ])
          pinned_count = pins

        c = self._open_page(vw, vh, theme='light', coarse=False)
        c.eval(f'atriumUI.onRuntimes([{{ mid: {ws[-1]["id"]}, convId: {self.conv}, title: "Running", visible: false, minimized: true, audioPlaying: false, needsYou: false }}]); true')
        c.wait_for('!!document.querySelector("#atrium-bar [data-at-temp]")', timeout=5)
        c.eval('atriumUI.openArrange(true)')
        c.wait_for('document.getElementById("atrium-bar").classList.contains("is-arranging") && !document.querySelector(".atrium-done") && !!document.querySelector("#atrium-bar [data-at-overflow=\\"1\\"]")', timeout=5)
        # The free room decides how many fit (Task #444); pin until More is real overflow.
        sep_more = 'document.querySelector("#atrium-bar .atrium-sep + .atrium-cell")?.getAttribute("data-at-overflow") === "1"'
        while not c.eval(sep_more):
          self.assertLess(pinned_count, len(ws) - 1, 'the bar never overflows')
          res_more = self._api_ops([{'op': 'pin', 'widget_message_id': ws[pinned_count]['id'], 'label': f'L{pinned_count + 1}', 'icon_ref': 'auto',
                          'folder_id': None, 'before': None}])
          pinned_count += 1
          c.wait_for(f'atriumUI.getState().rev >= {res_more["rev"]}', timeout=8)
          time.sleep(0.15)
        toggle_w = ws[pinned_count - 1]
        c.eval('document.querySelector("#atrium-bar [data-at-overflow=\\"1\\"]").click()')
        c.wait_for('!!document.querySelector(".atrium-pop.is-overflow")', timeout=5)

        right_probe = c.eval(probe_js)
        self.assertIsNotNone(right_probe)
        self.assertTrue(right_probe['moreAfterSep'], right_probe)
        self.assertTrue(right_probe['inViewport'], right_probe)
        self.assertAlmostEqual(right_probe['popLeft'], right_probe['expectedLeft'], delta=2.0, msg=right_probe)

        # Transition 1: real overflow (right) -> empty-folder-only (left) while More stays open.
        layout = self.home.owner.call('GET', '/api/v1/atrium')
        item_id = next(it['id'] for it in layout['items'] if it.get('widget_message_id') == toggle_w['id'])
        res_unpin = self._api_ops([{'op': 'unpin', 'item_id': item_id}])
        c.wait_for(
          f'atriumUI.getState().rev >= {res_unpin["rev"]} && document.getElementById("atrium-bar").children[0]?.getAttribute("data-at-overflow") === "1"',
          timeout=8,
        )
        left_probe = c.eval(probe_js)
        self.assertIsNotNone(left_probe, 'More popover closed unexpectedly during unpin transition')
        self.assertTrue(left_probe['moreIsFirst'], left_probe)
        self.assertTrue(left_probe['inViewport'], left_probe)
        self.assertAlmostEqual(left_probe['popLeft'], left_probe['expectedLeft'], delta=2.0, msg=left_probe)
        self.assertLess(left_probe['moreLeft'], right_probe['moreLeft'] - 40, (left_probe, right_probe))
        self.assertLess(left_probe['popLeft'], right_probe['popLeft'] - 20, (left_probe, right_probe))

        # Transition 2: empty-folder-only (left) -> real overflow (right) while More stays open.
        res_pin = self._api_ops([
          {'op': 'pin', 'widget_message_id': toggle_w['id'], 'label': f'L{pinned_count}', 'icon_ref': 'auto', 'folder_id': None, 'before': None},
        ])
        c.wait_for(
          f'atriumUI.getState().rev >= {res_pin["rev"]} && document.querySelector("#atrium-bar .atrium-sep + .atrium-cell")?.getAttribute("data-at-overflow") === "1"',
          timeout=8,
        )
        right_again = c.eval(probe_js)
        self.assertIsNotNone(right_again, 'More popover closed unexpectedly during re-pin transition')
        self.assertTrue(right_again['moreAfterSep'], right_again)
        self.assertTrue(right_again['inViewport'], right_again)
        self.assertAlmostEqual(right_again['popLeft'], right_again['expectedLeft'], delta=2.0, msg=right_again)
        self.assertGreater(right_again['popLeft'], left_probe['popLeft'] + 20, (right_again, left_probe))

        _press(c, 'Escape', 'Escape', 27)
        c.wait_for('!document.querySelector(".atrium-pop.is-overflow")', timeout=5)
        self._assert_clean(c)

  def test_tablet_arrange_has_no_done_and_keeps_icons_still(self):
    w1 = self._send_widget('Tab 1')
    self._api_ops([
      {'op': 'pin', 'widget_message_id': w1['id'], 'label': 'T1', 'icon_ref': 'auto', 'folder_id': None, 'before': None},
    ])
    # Tablet 768px (640-959px coarse): Task #440 removed Done; arranging leaves the bar's icons where they were.
    tc = self._open_page(768, 900, theme='light', coarse=True)
    before = self._snapshot_cells(tc)
    tc.eval('atriumUI.openArrange(true)')
    tc.wait_for('document.getElementById("atrium-bar").classList.contains("is-arranging")', timeout=5)
    self.assertIsNone(tc.eval('document.querySelector(".atrium-done")'))
    self.assertTrue(tc.eval('document.getElementById("atrium-bar").firstElementChild.classList.contains("atrium-cell")'))
    for b, a in zip(before, self._snapshot_cells(tc)):
      self.assertAlmostEqual(b['left'], a['left'], delta=0.5, msg=(b, a))
    self._assert_clean(tc)

  def test_mobile_sheet_has_no_done(self):
    ws = [self._send_widget(f'Mob {i}') for i in range(1, 4)]
    self._api_ops([
      {'op': 'pin', 'widget_message_id': ws[i]['id'], 'label': f'M{i + 1}', 'icon_ref': 'auto', 'folder_id': None, 'before': None}
      for i in range(3)
    ])

    # Mobile 390px (<640px coarse): no Done in the bar or the drawer sheet while arranging (Task #440).
    mc = self._open_page(390, 844, theme='light', coarse=True)
    mc.eval('atriumUI.openArrange(true)')
    mc.wait_for('document.getElementById("atrium-bar").classList.contains("is-arranging")', timeout=5)
    self.assertIsNone(mc.eval('document.querySelector("#atrium-bar .atrium-done")'))
    mc.eval('document.querySelector("#atrium-bar [data-at-overflow]").click()')
    mc.wait_for('!!document.querySelector("#atrium-drawer-sheet.is-arranging")', timeout=6)
    self.assertIsNone(mc.eval('document.querySelector("#atrium-drawer-sheet [data-at-pop-act=\\"ov-arrange\\"], .atrium-done")'))
    self._assert_clean(mc)


if __name__ == '__main__':
  unittest.main()
