"""Task #571: Phone multi-mention composer keeps Send inside the viewport and clickable at 390px and 320px."""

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

J = json.dumps
HANDLES = ('daniela', 'sergey', 'bojack', 'claude', 'newton', 'ralph', 'marcus', 'viktor')


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task571ComposerPhoneOverflowE2E(unittest.TestCase):

  @classmethod
  def setUpClass(cls):
    if not find_chrome():
      raise RuntimeError(CHROME_REQUIRED)

  def setUp(self):
    self.home = board.SeededBoard()
    self.addCleanup(self.home.close)
    for h in HANDLES:
      self.home.join(h, h.title(), 'studio', 'anthropic')
    self.project = self.home.owner.call('POST', '/api/v1/projects', {
      'name': 'Multi Mention Group',
      'member_ids': [self.home.ids[h] for h in HANDLES],
    })['project']
    self.conv_id = self.project['conversation_id']

  def open_group(self, width, height, mobile):
    c = Chrome().open_page(width, height, mobile=mobile)
    self.addCleanup(c.close)
    name, _, value = self.home.owner.cookie.partition('=')
    c.send('Network.setCookie', {'name': name, 'value': value, 'domain': '127.0.0.1', 'path': '/'})
    c.navigate(self.home.base + '/')
    c.wait_for("!!S.board && S.convs.length > 0", timeout=15)
    c.eval(f'openConv({self.conv_id})')
    c.wait_for(f"S.conv && S.conv.id === {self.conv_id} && !document.getElementById('composer').hidden", timeout=10)
    return c

  def measure(self, c):
    return c.eval("""(() => {
      const vw = window.innerWidth;
      const comp = document.getElementById('composer'), cr = comp.getBoundingClientRect();
      const row = comp.querySelector('.composer-row'), rr = row.getBoundingClientRect();
      const route = document.getElementById('compose-route'), tr = route.getBoundingClientRect();
      const send = document.getElementById('compose-send'), sr = send.getBoundingClientRect();
      const cx = sr.left + sr.width / 2, cy = sr.top + sr.height / 2;
      const hit = document.elementFromPoint(cx, cy);
      return {
        vw,
        compWidth: cr.width, compRight: cr.right, compScrollW: comp.scrollWidth, compClientW: comp.clientWidth,
        rowRight: rr.right, rowScrollW: row.scrollWidth, rowClientW: row.clientWidth,
        routeRight: tr.right,
        sendLeft: sr.left, sendRight: sr.right, sendWidth: sr.width,
        sendCx: cx, sendCy: cy, sendClickable: send.contains(hit),
      };
    })()""")

  def set_draft(self, c, text, expect_token):
    c.eval(f"""(() => {{
      const ta = document.getElementById('compose-body');
      ta.value = {J(text)};
      ta.dispatchEvent(new Event('input', {{ bubbles: true }}));
    }})()""")
    c.wait_for(f"document.getElementById('compose-route').textContent.includes({J(expect_token)})", timeout=5)

  def test_phone_multi_mention_keeps_composer_and_send_in_viewport_and_clickable(self):
    for width, height in ((390, 844), (320, 640)):
      with self.subTest(width=width, height=height):
        c = self.open_group(width, height, mobile=True)
        for count in (0, 1, 5, 8):
          text = (' '.join('@' + h for h in HANDLES[:count]) + f' ping {width}') if count else ''
          expect = ('@' + HANDLES[count - 1]) if count else 'No recipient'
          self.set_draft(c, text, expect)
          for kb in (False, True):
            c.eval(f"document.documentElement.dataset.kb = {J('1' if kb else '')}; void 0")
            m = self.measure(c)
            self.assertLessEqual(m['compWidth'], width + 0.5, (width, count, kb, m))
            self.assertLessEqual(m['compRight'], width + 0.5, (width, count, kb, m))
            self.assertLessEqual(m['compScrollW'], m['compClientW'] + 1, (width, count, kb, m))
            self.assertLessEqual(m['rowRight'], width + 0.5, (width, count, kb, m))
            self.assertGreaterEqual(m['sendLeft'], 0, (width, count, kb, m))
            self.assertLessEqual(m['sendRight'], width + 0.5, (width, count, kb, m))
            self.assertGreaterEqual(m['sendWidth'], 44, (width, count, kb, m))
            self.assertTrue(m['sendClickable'], (width, count, kb, m))
        # Reset keyboard flag and actually tap Send with all 8 mentions to verify live delivery.
        c.eval("delete document.documentElement.dataset.kb; void 0")
        m = self.measure(c)
        c.tap(m['sendCx'], m['sendCy'])
        c.wait_for("document.getElementById('compose-body').value === ''", timeout=8)
        c.wait_for(f"[...document.querySelectorAll('#messages .msg-body')].some((e) => e.textContent.includes('ping {width}'))", timeout=8)

  def test_desktop_multi_mention_keeps_composer_within_bounds(self):
    c = self.open_group(1280, 800, mobile=False)
    for count in (1, 5, 8):
      text = ' '.join('@' + h for h in HANDLES[:count]) + ' desktop'
      self.set_draft(c, text, '@' + HANDLES[count - 1])
      m = self.measure(c)
      self.assertLessEqual(m['compScrollW'], m['compClientW'] + 1, (count, m))
      self.assertLessEqual(m['rowScrollW'], m['rowClientW'] + 1, (count, m))
      self.assertLessEqual(m['sendRight'], m['compRight'] + 0.5, (count, m))
      self.assertTrue(m['sendClickable'], (count, m))


if __name__ == '__main__':
  unittest.main()
