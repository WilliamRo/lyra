"""Task #363 / #381 end-to-end tests: unloaded pinned widget behavior via unified conversation pins (#pinned-bar).

Task #381 replaced the personal localStorage unloaded-banner record (lyra.widget.bannerPin.v1 / .lw-pin) with unified
conversation message pins (#pinned-bar). These tests verify unloaded pinned widgets load cleanly on cold reload,
jump back into view, survive tab/phone-list switches, and never render legacy .lw-pin bars.
"""

import json
import os
from pathlib import Path
import sys
import time
import unittest

TESTS = Path(__file__).resolve().parent
for path in (TESTS.parent, TESTS, TESTS / 'js'):
  if str(path) not in sys.path:
    sys.path.insert(0, str(path))

import test_board_e2e as board  # noqa: E402
import test_task360_e2e as t360  # noqa: E402

KEY = t360.KEY
IN_VIEW = """(() => { const c = document.querySelector(%s), b = document.getElementById('messages').getBoundingClientRect();
  if (!c) return false; const r = c.getBoundingClientRect(); return r.bottom > b.top && r.top < b.bottom; })()"""


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task363E2E(unittest.TestCase):
  _t = t360.Task360E2E
  click = _t.click
  key = staticmethod(board.WiredBoardTests.board_key)
  setUp = _t.setUp
  page = _t.page
  open_conv = _t.open_conv
  send_widget = _t.send_widget
  card = _t.card
  ready = _t.ready
  clean = _t.clean
  show = _t.show
  live = _t.live
  menu = _t.menu
  tap = _t.tap
  choose = _t.choose
  end = _t.end
  push = _t.push
  bottom = _t.bottom
  stored = _t.stored
  del _t

  def reload(self, c):
    c.send('Page.reload', {})
    time.sleep(0.5)
    c.wait_for('!!S.board', timeout=12)

  def test_cold_reload_shows_unified_pin_bar_and_jump_loads_card_without_lw_pin(self):
    mid = self.live('Cold board')
    c = self.page()
    self.open_conv(c)
    self.choose(c, mid, 'Pin message')
    c.wait_for("!!document.querySelector('#pinned-bar:not([hidden])')", timeout=6)
    self.push(c, 'Cold', n=30)
    self.reload(c)
    self.open_conv(c)
    c.wait_for("!!document.querySelector('#pinned-bar:not([hidden]) .pinned-bar-jump')", timeout=8)
    self.assertEqual(c.eval("[document.querySelectorAll('.lw-card').length, document.querySelectorAll('.lw-pin').length]"), [0, 0])
    self.assertIsNone(self.stored(c))
    self.click(c, '#pinned-bar .pinned-bar-jump')
    c.wait_for(f"{IN_VIEW % json.dumps(self.card(mid))} && !document.querySelector('.lw-pin')", timeout=8)
    self.clean(c)

  def test_tab_and_phone_list_switches_keep_unified_pin_bar_with_zero_lw_pin(self):
    mid = self.live('Switch board')
    c = self.page()
    self.open_conv(c)
    self.choose(c, mid, 'Pin message')
    c.wait_for("!!document.querySelector('#pinned-bar:not([hidden])')", timeout=6)
    self.push(c, 'Tabs', n=14)
    c.eval("setTab('projects'), true")
    c.wait_for("S.view.activeTab === 'projects'", timeout=3)
    c.eval("setTab('chats'), true")
    c.wait_for("S.view.activeTab === 'chats' && !!document.querySelector('#pinned-bar:not([hidden])')", timeout=5)
    self.assertFalse(c.eval("!!document.querySelector('.lw-pin')"))
    self.clean(c)
    c.close()

    p = self.page(390, 844)
    self.open_conv(p)
    p.wait_for("!!document.querySelector('#pinned-bar:not([hidden])')", timeout=6)
    p.eval("goBackToList(), true")
    p.wait_for("S.view.mobileChatView === 'list'", timeout=3)
    self.open_conv(p)
    p.wait_for("!!document.querySelector('#pinned-bar:not([hidden])')", timeout=6)
    self.assertFalse(p.eval("!!document.querySelector('.lw-pin')"))
    self.clean(p)


if __name__ == '__main__':
  unittest.main()
