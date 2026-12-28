"""Standalone top-edge sampling surfaces. These exercise page layout, not the iOS compositor."""
import os
from pathlib import Path
import sys
import unittest

TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS))
import test_task526_mobile_header_bar_e2e as header  # noqa: E402
import test_task542_e2e as webapp  # noqa: E402


# Chrome's media emulation does not switch display-mode. Activate only the shipped
# standalone rules in this tab, after measuring the normal browser layout.
STANDALONE = """(() => {
  let count = 0;
  for (const sheet of document.styleSheets) {
    for (const rule of sheet.cssRules) {
      if (rule.conditionText === '(display-mode: standalone)') {
        rule.media.mediaText = 'all';
        count++;
      }
    }
  }
  return count;
})()"""
BOUNDS = """Array.from(document.querySelectorAll(
  '.topbar, .brand, .tabs, #qs-open, #themeToggle, #atrium-bar, .atrium-runway, .conv-header, #wa-app, dialog.calendar, .lw-body iframe'
), n => { const r = n.getBoundingClientRect(); return [r.left, r.top, r.width, r.height]; })"""


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class StandaloneTopEdgeTests(unittest.TestCase):
  setUpClass = classmethod(webapp.WebAppE2E.setUpClass.__func__)
  setUp = webapp.WebAppE2E.setUp
  launch = webapp.WebAppE2E.launch
  loaded = header.Task526HeaderE2E.loaded
  look = header.Task526HeaderE2E.look
  _widget = header.Task526HeaderE2E._widget
  _ops = header.Task526HeaderE2E._ops
  _open_conv = header.Task526HeaderE2E._open_conv
  at = header.Task526HeaderE2E.at

  def cover(self, c, width, inset, behind, top=0):
    self.assertEqual(c.eval("""(() => {
      const head = document.head, s = getComputedStyle(head), r = head.getBoundingClientRect();
      return [s.position, s.pointerEvents, r.x, r.y, r.width, r.height, s.backgroundClip, s.backgroundColor,
              Array.from(head.children).some(el => el.getClientRects().length > 0)];
    })()"""), ['fixed', 'none', 0, top, width, max(12, inset), 'text', c.eval(
      f"getComputedStyle(document.querySelector('{behind}')).backgroundColor"), False])
    self.assertTrue(c.eval("getComputedStyle(document.head).backgroundColor.startsWith('rgb(')"))
    self.assertTrue(c.eval('document.documentElement.scrollWidth <= innerWidth'))

  def shot(self, c, name):
    if folder := os.environ.get('TASK547_SHOTS'):
      c.screenshot(str(Path(folder) / (name + '.png')))

  def test_board_and_thread(self):
    mid = self._widget('Reading', 'static')
    self._ops([{'op': 'folder_create', 'name': 'Notes', 'temp_id': 'f'},
               {'op': 'pin', 'widget_message_id': mid, 'folder_id': 'f'}])
    self.home.owner.call('POST', f'/api/v1/atrium/bar/{mid}', {'doc': header.figure(), 'mobile': True})
    for width, height, inset in ((390, 844, 59), (1440, 900, 0)):
      for theme in ('light', 'dark'):
        with self.subTest(width=width, theme=theme):
          phone = width < 640
          c = self.launch('/', phone, theme, size=(width, height))
          self.loaded(c)
          if phone:
            c.send('Emulation.setSafeAreaInsetsOverride', {'insets': {'top': inset, 'bottom': 34}})
            c.eval("window.dispatchEvent(new Event('resize'))")
          c.wait_for("!!document.querySelector('.atrium-figure path[d]') && !!document.querySelector('#atrium-bar .atrium-cell')", timeout=8)
          c.wait_for("document.querySelector('.atrium-figure').getBoundingClientRect().top >= " + str(inset), timeout=8)
          self.assertEqual(c.eval('getComputedStyle(document.head).display'), 'none')
          self.look(c)
          normal = c.eval(BOUNDS)
          self.assertGreater(c.eval(STANDALONE), 0)
          self.assertEqual(c.eval(BOUNDS), normal)
          self.cover(c, width, inset, '.topbar')
          self.assertGreaterEqual(c.eval("""Math.min(...[...document.querySelectorAll(
            '.brand, #qs-open, #themeToggle, #atrium-bar, .atrium-runway, .atrium-figure'
          )].map(n => n.getBoundingClientRect().top))"""), inset)
          self.shot(c, f'board-{width}-{theme}')
          if phone:
            # A change to the safe area alone need not trigger a window resize.
            for safe in (0, inset):
              c.send('Emulation.setSafeAreaInsetsOverride', {'insets': {'top': safe, 'bottom': 34}})
              self.cover(c, width, safe, '.topbar')
              self.assertEqual(c.eval("""['#qs-open', '.atrium-runway', '.atrium-line'].map(
                s => document.querySelector(s).getBoundingClientRect().top)"""), [safe, safe, safe + 2])
            c.tap(*self.at(c, '#atrium-bar [data-at-overflow]'))
            c.wait_for("!!document.querySelector('#atrium-drawer-sheet [data-at-pop-act=ov-close]')", timeout=8)
            c.tap(*self.at(c, '#atrium-drawer-sheet [data-at-pop-act=ov-close]'))
            c.wait_for("!document.querySelector('#atrium-drawer-sheet [data-at-pop-act=ov-close]')", timeout=8)
            self._open_conv(c, self.conv_of[mid])
            c.wait_for("!!document.querySelector('#conv-back')?.offsetWidth", timeout=8)
            self.cover(c, width, inset, '.conv-view')
            self.assertEqual(c.eval("document.querySelector('#conv-back').getBoundingClientRect().top"), inset)
            self.shot(c, 'thread-' + theme)
            c.eval("document.documentElement.dataset.kbFit = 'compact'")
            self.assertEqual(c.eval('getComputedStyle(document.head).display'), 'none')
            c.eval('delete document.documentElement.dataset.kbFit')
            self.cover(c, width, inset, '.conv-view')
            c.tap(*self.at(c, '#conv-back'))
            c.wait_for("!!document.querySelector('.topbar').offsetWidth", timeout=8)
            self.cover(c, width, inset, '.topbar')
            c.eval('openCalendar(); true')
            c.wait_dialog_ready('dialog.calendar', '.cal-day.is-today .cal-head')
            self.assertTrue(c.eval("document.elementFromPoint(195, 4).matches('dialog.calendar')"))
          c.close()

  def test_web_apps_and_keyboard(self):
    mid = self._widget('Field notes', 'static')
    for route, content in (('/app/calendar', 'dialog.calendar'), (f'/app/widget/{mid}', '.lw-body iframe')):
      for theme in ('light', 'dark'):
        with self.subTest(route=route, theme=theme):
          c = self.launch(route, True, theme, 'navigator')
          c.send('Emulation.setSafeAreaInsetsOverride', {'insets': {'top': 59, 'bottom': 34}})
          c.wait_for(f"!!document.querySelector('{content}')?.offsetHeight", timeout=8)
          self.assertEqual(c.eval('getComputedStyle(document.head).display'), 'none')
          normal = c.eval(BOUNDS)
          self.assertGreaterEqual(c.eval(STANDALONE), 2)
          self.assertEqual(c.eval(BOUNDS), normal)
          self.cover(c, 390, 59, 'body')
          box = f"document.querySelector('{content}').getBoundingClientRect()"
          self.assertEqual(c.eval(box + '.top'), 59)
          self.shot(c, ('calendar-' if 'calendar' in route else 'widget-') + theme)
          c.eval("""document.documentElement.style.setProperty('--app-top', '17px');
                    document.documentElement.style.setProperty('--app-h', '475px');
                    document.body.classList.add('is-typing'); true""")
          self.cover(c, 390, 59, 'body', top=17)
          self.assertEqual(c.eval(box + '.top'), 76)
          self.assertLessEqual(c.eval(box + '.bottom'), 492)
          c.close()
