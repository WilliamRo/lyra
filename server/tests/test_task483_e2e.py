"""Task #483 end-to-end tests in real headless Chrome (synthetic fixtures only).

WebKit's UA `[popover]` stylesheet sets `height: fit-content; inset: 0;`. On iOS Safari / WebKit,
a `position: fixed; display: grid;` popover with `max-height` resolves `height: fit-content` up to
`max-height` and stretches every implicit grid row equally to fill the viewport.
These tests verify both the CSS invariants that keep WebKit out of that path (`height: auto`,
`display: flex; flex-direction: column; align-items: stretch; align-content: start`, rigid
`flex: 0 0 auto` rows, and `.lw-menu-code { display: contents }`) and the rendered geometry:
1. `.lw-menu.is-top`: hugs its rows on Phone (390x844) and Desktop (1280x800), Light and Dark,
   across inline message, floating, and full-view cards, plus Details expand/collapse.
2. Long Details on short viewports (390x500, 1280x420): clamps cleanly at `max-height`, scrolls
   every item into view without squashing rows, and collapses back to the original compact size.
3. Other widget `[popover]` surfaces (`.lw-sel-menu`, `.lw-toasts`, `.lw-sel-btn`): also use
   `height: auto` (and flex-column rigid rows for `.lw-sel-menu` / `.lw-toasts`) while keeping
   `.lw-toasts:not(:popover-open)` hidden.
"""

import json
import os
from pathlib import Path
import sys
import unittest

TESTS = Path(__file__).resolve().parent
for path in (TESTS.parent, TESTS, TESTS / 'js'):
  if str(path) not in sys.path:
    sys.path.insert(0, str(path))

import test_board_e2e as board  # noqa: E402
import test_task351_e2e as t351  # noqa: E402
import test_task356_e2e as t356  # noqa: E402
import test_task402_e2e as t402  # noqa: E402
import test_task409_e2e as t409  # noqa: E402

MENU = """(() => {
  const m = document.querySelector('.lw-menu'), r = m.getBoundingClientRect(), cs = getComputedStyle(m);
  const rows = [...m.querySelectorAll('.ctx-item')].filter((e) => e.getClientRects().length);
  const kids = [...m.children].flatMap((e) => e.classList.contains('lw-menu-code') ? [...e.children] : [e]);
  const codeWraps = [...m.querySelectorAll('.lw-menu-code')];
  const detailParts = [...m.querySelectorAll('.lw-menu-details, .lw-menu-meta, .lw-menu-sec')];
  return {
    top: r.top, bottom: r.bottom, h: r.height, vh: innerHeight, maxH: parseFloat(m.style.maxHeight),
    scrollH: m.scrollHeight, clientH: m.clientHeight,
    rows: rows.map((e) => e.getBoundingClientRect().height),
    display: cs.display, dir: cs.flexDirection, alignItems: cs.alignItems, alignContent: cs.alignContent,
    height: m.computedStyleMap().get('height').toString(),
    popover: m.matches('.is-top:popover-open'),
    rigid: kids.every((e) => getComputedStyle(e).flex === '0 0 auto'),
    codeContents: codeWraps.every((e) => getComputedStyle(e).display === 'contents'),
    detailPartsRigid: detailParts.every((e) => getComputedStyle(e).flex === '0 0 auto'),
  };
})()"""


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task483WidgetMenuHeightE2E(unittest.TestCase):
  click = board.WiredBoardTests.board_click
  setUp = t351.Task351E2E.setUp
  page = t351.Task351E2E.page
  open_conv = t351.Task351E2E.open_conv
  send_widget = t351.Task351E2E.send_widget
  card = t351.Task351E2E.card
  ready = t351.Task351E2E.ready
  clean = t351.Task351E2E.clean
  show = t356.Task356E2E.show
  _page_opts = t402.Task402E2E._page_opts

  # === Helpers ===

  def _widget_page(self, width, height, theme='light'):
    w = self.send_widget('dario', t409.ACTION_HTML, 'live', title='Menu 483', summary='Ready', height_hint=150, public={'k': 1})
    c = self._page_opts(width, height, theme=theme, coarse=width < 640)
    k = json.dumps(self.card(w['id']))
    self.open_conv(c)
    self.show(c, w['id'])
    if width < 640:
      c.wait_for(f"document.querySelector({k})?.dataset.state === 'card' && !!document.querySelector({k})._lw?.state", timeout=8)
    else:
      self.ready(c, w['id'])
    return c, k

  def _full_view(self, c, k):
    c.eval(f"document.querySelector({k} + (innerWidth < 640 ? ' .lw-phone-card' : ' .lw-tool[aria-label=\"Open full view\"]')).click(), true")
    c.wait_for(f"document.querySelector({k}).matches('.is-expanded:popover-open')", timeout=6)

  def _open_menu(self, c, k):
    c.eval(f"""[...document.querySelectorAll({k} + ' .lw-head button')]
      .find((b) => b.getAttribute('aria-label') === 'More' && b.getClientRects().length).click(), true""")
    c.wait_for("!!document.querySelector('.lw-menu .lw-menu-details-btn')", timeout=4)
    return c.eval(MENU)

  def _details(self, c, open_):
    c.eval("document.querySelector('.lw-menu-details-btn').click(), true")
    c.wait_for(f"document.querySelector('.lw-menu-details-btn').getAttribute('aria-expanded') === '{str(open_).lower()}'", timeout=3)
    return c.eval(MENU)

  def _close_menu(self, c):
    c.eval("document.body.dispatchEvent(new PointerEvent('pointerdown', { bubbles: true })), true")
    c.wait_for("!document.querySelector('.lw-menu')", timeout=3)

  def assertHugs(self, m, row, where):
    """The popover hugs its rows (~44px touch / ~34px desktop), never stretching to availH."""
    self.assertTrue(m['popover'], (where, m))
    self.assertEqual(
      (m['display'], m['dir'], m['alignItems'], m['alignContent'], m['height'], m['rigid'], m['codeContents'], m['detailPartsRigid']),
      ('flex', 'column', 'stretch', 'start', 'auto', True, True, True),
      (where, m),
    )
    self.assertTrue(m['rows'] and all(abs(h - row) <= 1 and h <= 52 for h in m['rows']), (where, m))
    self.assertLess(m['h'], len(m['rows']) * (row + 1) + 40, (where, m))
    self.assertLess(m['h'], 420, (where, m))
    self.assertEqual(m['scrollH'], m['clientH'], (where, m))

  # === Tests ===

  def test_01_menu_hugs_its_rows_everywhere(self):
    for width, height, theme, row in ((390, 844, 'light', 44), (390, 844, 'dark', 44), (1280, 800, 'light', 34), (1280, 800, 'dark', 34)):
      with self.subTest(vp=f'{width}x{height}', theme=theme):
        c, k = self._widget_page(width, height, theme)
        if width >= 640:
          self.assertHugs(self._open_menu(c, k), row, 'message')
          self._close_menu(c)
          c.eval(f"document.querySelector({k} + ' .lw-tool.float').click(), true")
          c.wait_for(f"document.querySelector({k}).classList.contains('is-floating')", timeout=6)
          self.assertHugs(self._open_menu(c, k), row, 'floating')
          self._close_menu(c)
        self._full_view(c, k)
        first = self._open_menu(c, k)
        self.assertHugs(first, row, 'full view')
        # Expanding Details adds its rows without stretching existing rows.
        more = self._details(c, True)
        self.assertGreater(len(more['rows']), len(first['rows']), more)
        self.assertTrue(all(abs(h - row) <= 1 and h <= 52 for h in more['rows']), more)
        self.assertEqual(more['scrollH'], more['clientH'], more)
        self.assertLess(more['bottom'], more['vh'] - 40, more)
        # Collapsing Details returns to the exact initial compact height and top position.
        again = self._details(c, False)
        self.assertEqual((again['top'], again['h']), (first['top'], first['h']), again)
        self.clean(c)
        c.close()

  def test_02_long_details_stop_at_the_screen_and_scroll(self):
    for width, height, row in ((390, 500, 44), (1280, 420, 34)):
      with self.subTest(vp=f'{width}x{height}'):
        c, k = self._widget_page(width, height)
        self._full_view(c, k)
        first = self._open_menu(c, k)
        m = self._details(c, True)
        self.assertTrue(all(abs(h - row) <= 1 and h <= 52 for h in m['rows']), m)
        self.assertTrue(m['rigid'] and m['detailPartsRigid'], m)
        self.assertGreater(m['scrollH'], m['clientH'] + 100, m)
        self.assertAlmostEqual(m['h'], m['maxH'], delta=1, msg=str(m))
        self.assertLessEqual(m['bottom'], m['vh'] - 7, m)
        gap = c.eval("""(() => { const m = document.querySelector('.lw-menu'); m.scrollTop = 9999;
          const last = [...m.querySelectorAll('.ctx-item')].filter((e) => e.getClientRects().length).pop();
          return m.getBoundingClientRect().bottom - last.getBoundingClientRect().bottom; })()""")
        self.assertTrue(0 <= gap <= 12, gap)
        again = self._details(c, False)
        self.assertEqual((again['top'], again['h']), (first['top'], first['h']), again)
        self.clean(c)
        c.close()

  def test_03_other_widget_popovers_avoid_safari_stretch(self):
    c, _k = self._widget_page(390, 844)
    got = c.eval("""(() => {
      const probe = (tag, cls, html) => {
        const d = document.createElement(tag);
        d.className = cls; d.popover = 'manual'; d.innerHTML = html;
        document.body.append(d);
        const closedDisplay = getComputedStyle(d).display;
        d.showPopover();
        const cs = getComputedStyle(d);
        const out = {
          closedDisplay,
          h: d.getBoundingClientRect().height,
          height: d.computedStyleMap().get('height').toString(),
          display: cs.display, dir: cs.flexDirection, alignContent: cs.alignContent,
          rigid: [...d.children].every((e) => getComputedStyle(e).flex === '0 0 auto'),
          kids: [...d.children].map((e) => e.getBoundingClientRect().height),
        };
        d.remove();
        return out;
      };
      const row = '<button type="button" class="ctx-item"><span class="ctx-label">Copy</span></button>';
      return {
        sel: probe('div', 'ctx-menu lw-sel-menu', row + row),
        toast: probe('div', 'toasts lw-toasts', '<div class="toast"><span class="toast-text">Pinned to your Atrium</span></div>'),
        selBtn: probe('button', 'lw-sel-btn', '<span>Comment</span>'),
      };
    })()""")
    for name, max_h in (('sel', 120), ('toast', 80)):
      self.assertEqual(
        (got[name]['height'], got[name]['display'], got[name]['dir'], got[name]['alignContent'], got[name]['rigid']),
        ('auto', 'flex', 'column', 'start', True),
        got,
      )
      self.assertLess(got[name]['h'], max_h, got)
    self.assertEqual(got['toast']['closedDisplay'], 'none', got)
    self.assertEqual(got['selBtn']['height'], 'auto', got)
    self.assertLess(got['selBtn']['h'], 48, got)
    self.clean(c)
    c.close()


if __name__ == '__main__':
  unittest.main()
