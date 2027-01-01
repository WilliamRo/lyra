"""Task #562 in real headless Chrome: the header measures its lines and the room for unread counts right in Safari too.

Safari can call the width of something new "auto" until its layout is asked for. The header then counted it as 0 px. Here Chrome
answers like that from the first moment on.
"""

import os
from pathlib import Path
import sys
import unittest

TESTS = Path(__file__).resolve().parent
for path in (TESTS.parent, TESTS, TESTS / 'js'):
  if str(path) not in sys.path:
    sys.path.insert(0, str(path))

import test_task444_e2e as t444  # noqa: E402  (module imports: their TestCases do not run twice)
import test_task526_mobile_header_bar_e2e as t526  # noqa: E402

SAFARI = """{ const known = new WeakSet(), style = window.getComputedStyle, wide = Object.getOwnPropertyDescriptor(HTMLElement.prototype, 'offsetWidth').get;
  Object.defineProperty(HTMLElement.prototype, 'offsetWidth', { configurable: true, get() { known.add(this); return wide.call(this); } });
  window.getComputedStyle = (el, part) => { const all = style.call(window, el, part);
    return known.has(el) ? all : new Proxy(all, { get: (_, k) => k === 'width' ? 'auto' : typeof all[k] === 'function' ? all[k].bind(all) : all[k] }); }; }"""


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task562E2E(t526.Task526HeaderE2E):
  row, own_badges = t444.Task444E2E.row, t444.Task444E2E.own_badges

  def test_the_lines_keep_to_their_room(self):
    """Lines that count as 0 px all seem to fit. They were drawn over the logo and out of the screen."""
    for i in range(3):
      self.on(self._widget(f'Words {i}', mode='static'), t526.words(), True)
    c = self.page('phone', before=SAFARI)
    for width in (320, 360, 390, 430, 700, 960):
      self.resize(c, width)
      got = self.look(c)
      self.assertEqual((width, got['hits'], got['out'], got['wide']), (width, [], [], 0), got['mine'])
      self.assertTrue(got['words'] or width < 360, (width, got['mine']))
    self._clean(c)

  def test_the_first_unread_count_moves_no_app(self):
    """The bar keeps room beside Chats for two digits. When that was 0 px, an app left the bar as the first count came."""
    self.pin(16)
    c = self.page('desk', before=SAFARI)
    self.own_badges(c)
    for width in range(1010, 1460, 37):
      self.resize(c, width, 900, False)
      apps = self.row(c)['cells']
      c.eval("__badge('tab-unread', '48'); true")
      self.assertEqual((width, self.row(c)['cells']), (width, apps))
      c.eval("__badge('tab-unread', ''); true")
    self._clean(c)


# Only these two: the inherited ones run in their own file.
for name in [n for n in dir(t526.Task526HeaderE2E) if n.startswith('test_')]:
  setattr(Task562E2E, name, None)

if __name__ == '__main__':
  unittest.main()
