"""Headless Chromium E2E tests for Task #305 Batch 1:
- #compose-attach stays enabled regardless of agent capabilities (only Guest pending human_dm stays guarded).
- #compose-image-note (role=status) is hidden until an attachment is staged and a targeted online/MCP agent lacks support.
- Dynamic staged-hint updates for 1 / 2 / 3+ text-only group targets, mixed kinds, offline skips, human mentions, and presence changes.
- Real attachment send succeeds to text-only and offline agents without blocking Send.
"""

import json
import os
from pathlib import Path
import sys
import unittest

TESTS_DIR = Path(__file__).resolve().parent
SERVER_PKG_DIR = TESTS_DIR.parent
JS = TESTS_DIR / 'js'
for _p in (str(SERVER_PKG_DIR), str(TESTS_DIR), str(JS)):
  if _p not in sys.path:
    sys.path.insert(0, _p)

from cdp import CHROME_REQUIRED, find_chrome  # noqa: E402
import qa_shots  # noqa: E402
from qa_board import QAProxy, SeededBoard, png_bytes  # noqa: E402
import test_board_e2e as tbe  # noqa: E402


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task305E2ETests(unittest.TestCase):
  board_click = tbe.WiredBoardTests.board_click
  board_signin = tbe.WiredBoardTests.board_signin
  guest_browser = tbe.WiredBoardTests.guest_browser

  @classmethod
  def setUpClass(cls):
    if not find_chrome():
      raise RuntimeError(CHROME_REQUIRED)

  def setUp(self):
    self.board = SeededBoard()
    self.addCleanup(self.board.close)
    self.board.seed()
    self.proxy = QAProxy(self.board, browser_auth=True)
    self.addCleanup(self.proxy.close)

  @staticmethod
  def _stage_png(chrome, name='plot.png'):
    data = list(png_bytes(2, 2))
    chrome.eval(f"""(() => {{
      const input = document.getElementById('compose-files'), dt = new DataTransfer();
      dt.items.add(new File([new Uint8Array({data})], {json.dumps(name)}, {{ type: 'image/png' }}));
      input.files = dt.files;
      input.dispatchEvent(new Event('change', {{ bubbles: true }}));
      return true;
    }})()""")

  @staticmethod
  def _stage_txt(chrome, name='notes.txt', text='review notes\n'):
    chrome.eval(f"""(() => {{
      const input = document.getElementById('compose-files'), dt = new DataTransfer();
      dt.items.add(new File([{json.dumps(text)}], {json.dumps(name)}, {{ type: 'text/plain' }}));
      input.files = dt.files;
      input.dispatchEvent(new Event('change', {{ bubbles: true }}));
      return true;
    }})()""")

  def test_dm_and_group_staged_capability_hints_and_send(self):
    owner = self.board.owner
    # Seed a dedicated project group containing 4 online text-only agents + 1 offline agent + 1 capable agent.
    self.board.checkin('dario', images=True, files=True)
    self.board.checkin('sage', images=False, files=False)
    self.board.checkin('gem', images=False, files=False)
    self.board.checkin('kimi', images=False, files=False)
    self.board.checkin('echo', images=False, files=False)
    proj = owner.call('POST', '/api/v1/projects', {
      'name': 'Cap hint group',
      'member_ids': [
        self.board.ids['dario'], self.board.ids['sage'], self.board.ids['gem'],
        self.board.ids['kimi'], self.board.ids['echo'], self.board.ids['codex'],
      ],
    })['project']
    group_cid = proj['conversation_id']

    for width, height in ((1440, 900), (390, 844)):
      with self.subTest(width=width):
        c = self.guest_browser(self.proxy.base, width, height, 'light', '/')
        self.board_signin(c, 'owner', guest=False)
        c.wait_for("document.querySelectorAll('.conv-row').length >= 5 && document.querySelectorAll('#roster .agent').length >= 6", timeout=10)
        c.eval(qa_shots.HELPERS)

        # 1. 1:1 text-only agent (Kimi: images=False, files=False) keeps attach enabled and hides note until staged.
        c.eval("__qa.open('Kimi')")
        c.wait_for("!document.getElementById('composer').hidden && !document.getElementById('compose-attach').disabled", timeout=6)
        self.assertEqual(c.eval("document.getElementById('compose-attach').getAttribute('aria-disabled')"), 'false')
        self.assertTrue(c.eval("document.getElementById('compose-image-note').hidden"))
        self.assertEqual(c.eval("document.getElementById('compose-image-note').getAttribute('role')"), 'status')

        # Staging a PNG reveals muted non-blocking hint and never steals focus or disables Send.
        c.eval("document.getElementById('compose-body').focus()")
        self._stage_png(c, f'dm-img-{width}.png')
        c.wait_for("!!document.querySelector('#compose-attachments .staged-image img') && !document.getElementById('compose-send').disabled", timeout=8)
        self.assertFalse(c.eval("document.getElementById('compose-image-note').hidden"))
        self.assertEqual(c.eval("document.getElementById('compose-image-note').textContent"),
                         "Kimi can't open images and will only see the file name and size.")
        self.assertEqual(c.eval("document.activeElement.id"), 'compose-body')

        # Adding a .txt file transitions hint to "images or files"; removing the PNG transitions to "files".
        self._stage_txt(c, f'dm-file-{width}.txt')
        c.wait_for("!!document.querySelector('#compose-attachments .file-hash') && !document.getElementById('compose-send').disabled", timeout=8)
        self.assertEqual(c.eval("document.getElementById('compose-image-note').textContent"),
                         "Kimi can't open images or files and will only see the file name and size.")
        c.eval("document.querySelector('#compose-attachments .staged-image .remove').click()")
        c.wait_for("!document.querySelector('#compose-attachments .staged-image') && document.getElementById('compose-image-note').textContent.includes(\"can't open files\")", timeout=5)
        self.assertEqual(c.eval("document.getElementById('compose-image-note').textContent"),
                         "Kimi can't open files and will only see the file name and size.")

        # Send succeeds on text-only agent DM.
        self.board_click(c, '#compose-send')
        c.wait_for("document.getElementById('compose-attachments').childElementCount === 0 && document.getElementById('compose-image-note').hidden && Array.from(document.querySelectorAll('#messages .file-name')).some(n => n.textContent.includes('dm-file'))", timeout=8)
        self.assertTrue(c.eval("document.getElementById('compose-image-note').hidden"))

        if width == 1440:
          # 2. Offline agent DM (Codex): attach enabled, staging image keeps note hidden, send succeeds.
          c.eval("__qa.open('Codex')")
          c.wait_for("!document.getElementById('composer').hidden && document.getElementById('compose-attach').getAttribute('aria-disabled') === 'false'", timeout=6)
          self._stage_png(c, 'offline.png')
          c.wait_for("!!document.querySelector('#compose-attachments .staged-image img') && !document.getElementById('compose-send').disabled", timeout=8)
          self.assertTrue(c.eval("document.getElementById('compose-image-note').hidden"))
          self.board_click(c, '#compose-send')
          c.wait_for("document.getElementById('compose-attachments').childElementCount === 0 && !!document.querySelector('#messages .image-strip img')", timeout=8)

          # 3. Group chat: 1 / 2 / 3 / 4 text-only targets + offline + live capability refresh.
          c.eval(f"openConv({group_cid}, {{ user: true }})")
          c.wait_for(f"S.conv?.id === {group_cid} && !document.getElementById('composer').hidden", timeout=6)
          self._stage_png(c, 'grp.png')
          c.wait_for("!!document.querySelector('#compose-attachments .staged-image img') && !document.getElementById('compose-send').disabled", timeout=8)

          for body, expected_note in (
            ('@sage check', "Sage can't open images and will only see the file name and size."),
            ('@sage @kimi check', "Sage and Kimi can't open images and will only see the file name and size."),
            ('@sage @kimi @gem check', "Sage, Kimi and 1 other can't open images and will only see the file name and size."),
            ('@sage @kimi @gem @echo check', "Sage, Kimi and 2 others can't open images and will only see the file name and size."),
            ('@codex @dario check', ''),
            ('@owner check', ''),
          ):
            c.eval(f"""(() => {{
              const ta = document.getElementById('compose-body');
              ta.value = {json.dumps(body)};
              ta.dispatchEvent(new Event('input', {{ bubbles: true }}));
              return true;
            }})()""")
            c.wait_for(f"document.getElementById('compose-image-note').textContent === {json.dumps(expected_note)}", timeout=4)
            self.assertEqual(c.eval("document.getElementById('compose-image-note').hidden"), not expected_note)

          # Presence capability update refreshes open composer hint dynamically.
          c.eval("""(() => {
            const ta = document.getElementById('compose-body');
            ta.value = '@sage @kimi check';
            ta.dispatchEvent(new Event('input', { bubbles: true }));
            return true;
          })()""")
          c.wait_for("document.getElementById('compose-image-note').textContent.includes('Sage and Kimi')", timeout=4)
          self.board.checkin('sage', images=True, files=True)
          c.wait_for("document.getElementById('compose-image-note').textContent === \"Kimi can't open images and will only see the file name and size.\"", timeout=6)
          self.board_click(c, '#compose-send')
          c.wait_for("document.getElementById('compose-attachments').childElementCount === 0 && !!document.querySelector('#messages .image-strip img')", timeout=8)

        self.assertEqual([err for err in c.console_problems() if not tbe.expected_login_401(err)], [])

  def test_guest_pending_human_dm_stays_guarded_until_first_message(self):
    fixture = self.board.seed_guests()
    bob_pid = fixture['people']['bob'][1]['principal_id']
    alice = self.guest_browser(self.proxy.base, 390, 844, 'light')
    self.board_signin(alice, 'alice')
    alice.wait_for(f"!!document.querySelector('.conv-row[data-conv-id=\"{self.board.project_conv}\"]')", timeout=8)
    self.board_click(alice, f'.conv-row[data-conv-id="{self.board.project_conv}"] .conv-main')
    alice.wait_for(f"S.conv?.id === {self.board.project_conv}", timeout=5)
    alice.eval("[...document.querySelectorAll('#conv-header [aria-controls=\"members-drawer\"]')].find(el => el.getClientRects().length).click()")
    alice.wait_for("document.getElementById('members-drawer').open && !!document.querySelector('#members-body .drawer-row.is-human .member-msg-btn')", timeout=6)
    alice.eval("""[...document.querySelectorAll('#members-body .drawer-row.is-human .member-msg-btn')]
      .find(b => b.getAttribute('aria-label') === 'Message Bob').click()""")
    alice.wait_for(f"S.conv?.kind === 'human_dm' && S.conv.id == null && S.conv.pendingTo?.id === {bob_pid}", timeout=6)

    self.assertEqual(alice.eval("document.getElementById('compose-attach').getAttribute('aria-disabled')"), 'true')
    self.assertEqual(alice.eval("document.getElementById('compose-attach').getAttribute('aria-label')"),
                     'Send a first message before attaching images or files')
    alice.eval("""(() => {
      window.__picked = false;
      document.getElementById('compose-files').addEventListener('click', (e) => { e.preventDefault(); window.__picked = true; }, { once: true });
      document.getElementById('compose-attach').click();
      return true;
    })()""")
    self.assertFalse(alice.eval("window.__picked"))
    self.assertFalse(alice.eval("document.getElementById('compose-image-note').hidden"))
    self.assertEqual(alice.eval("document.getElementById('compose-image-note').textContent"),
                     'Send a first message before attaching images or files')

    # Sending the first message promotes S.conv.id and enables #compose-attach cleanly.
    alice.eval("""(() => {
      const ta = document.getElementById('compose-body');
      ta.value = 'First message to Bob';
      ta.dispatchEvent(new Event('input', { bubbles: true }));
      return true;
    })()""")
    self.board_click(alice, '#compose-send')
    alice.wait_for("S.conv?.id != null && document.getElementById('compose-attach').getAttribute('aria-disabled') === 'false' && document.getElementById('compose-image-note').hidden", timeout=8)
    self.assertEqual(alice.eval("document.getElementById('compose-attach').getAttribute('aria-label')"),
                     'Attach images or files (.bundle, .patch, .txt, up to 2 MB)')
    self.assertEqual([err for err in alice.console_problems() if not tbe.expected_login_401(err)], [])


if __name__ == '__main__':
  unittest.main()
