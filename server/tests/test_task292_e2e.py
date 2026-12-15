"""Chrome E2E tests for Task #292 Batch 2: Guest API access controls, lazy token setup,
and agent->guest one-way DM privacy/read-only/source-invisibility guarantees.
"""
import json
import os
from pathlib import Path
import sys
import time
import unittest
from urllib.error import HTTPError
from urllib.request import Request, urlopen

sys.path.insert(0, str(Path(__file__).resolve().parent / 'js'))
from cdp import CHROME_REQUIRED, Chrome, find_chrome  # noqa: E402
from qa_board import PASSWORD, QAProxy, SeededBoard  # noqa: E402
import test_board_e2e as board_e2e  # noqa: E402

SHOTS_DIR = os.environ.get('LYRA_TASK292_SHOTS')


def _shot(chrome, name):
  if not SHOTS_DIR:
    return
  Path(SHOTS_DIR).mkdir(parents=True, exist_ok=True)
  time.sleep(0.35)
  chrome.screenshot(str(Path(SHOTS_DIR) / f'{name}.png'))


def _bearer_request(base, method, path, token, payload=None):
  data = json.dumps(payload).encode('utf-8') if payload is not None else None
  headers = {'Authorization': f'Bearer {token}', 'Accept': 'application/json'}
  if data is not None:
    headers['Content-Type'] = 'application/json'
  req = Request(base + path, data=data, headers=headers, method=method)
  try:
    with urlopen(req, timeout=10) as resp:
      raw = resp.read().decode('utf-8')
      return resp.status, (json.loads(raw) if raw else {})
  except HTTPError as err:
    raw = err.read().decode('utf-8')
    return err.code, (json.loads(raw) if raw else {})


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task292Batch2E2E(unittest.TestCase):
  board_click = board_e2e.WiredBoardTests.board_click
  board_key = board_e2e.WiredBoardTests.board_key
  board_signin = board_e2e.WiredBoardTests.board_signin
  guest_browser = board_e2e.WiredBoardTests.guest_browser

  @classmethod
  def setUpClass(cls):
    if not find_chrome():
      raise RuntimeError(CHROME_REQUIRED)

  def setUp(self):
    b = self.board = SeededBoard()
    self.addCleanup(b.close)
    b.seed()
    self.fixture = b.seed_guests()
    self.proxy = QAProxy(b, browser_auth=True)
    self.addCleanup(self.proxy.close)

  def _browser(self, width, height, theme, path='/guest', dpr=1):
    chrome = Chrome().open_page(width, height, mobile=width < 960, dpr=dpr)
    self.addCleanup(chrome.close)
    chrome.send('Emulation.setEmulatedMedia', {'features': [{'name': 'prefers-color-scheme', 'value': theme}]})
    chrome.navigate(self.proxy.base + path)
    chrome.wait_for("!document.querySelector('#login').hidden && document.activeElement.matches('#login-form input')", timeout=8)
    return chrome

  def _clean_console(self, chrome):
    errs = [e for e in chrome.console_problems() if not board_e2e.expected_login_401(e)]
    self.assertEqual(errs, [], errs)

  def _no_storage_secret(self, chrome):
    found = chrome.eval("""(() => {
      for (const st of [localStorage, sessionStorage]) {
        for (let i = 0; i < st.length; i++) {
          const k = st.key(i), v = st.getItem(k) || '';
          if (String(k).includes('lyg_') || String(v).includes('lyg_')) return { k, v };
        }
      }
      return null;
    })()""")
    self.assertIsNone(found, f'Guest token leaked to browser storage: {found}')

  def test_owner_guest_admin_api_controls_and_reveal(self):
    alice_pid = self.fixture['people']['alice'][1]['principal_id']
    row_sel = f'#guest-admin-content [data-guest-id="{alice_pid}"]'
    for width, height, theme in ((1440, 900, 'light'), (1440, 900, 'dark'), (390, 844, 'light'), (390, 844, 'dark')):
      with self.subTest(width=width, theme=theme):
        c = self._browser(width, height, theme, '/', dpr=2 if SHOTS_DIR else 1)
        c.grant(self.proxy.base, ['clipboardReadWrite', 'clipboardSanitizedWrite'])
        self.board_signin(c, 'owner', guest=False)
        self.board_click(c, '[data-tab="guests"]')
        c.wait_for(f"!!document.querySelector('{row_sel} .guest-row-toggle')", timeout=8)
        self.board_click(c, f'{row_sel} .guest-row-toggle')
        c.wait_for(f"!!document.querySelector('{row_sel} .guest-api-select')", timeout=8)
        if (width, theme) == (1440, 'light'):
          # Initial defaults on first pass: Read only ceiling, No token, Revoke disabled, Rotate enabled.
          init = c.eval(f"""(() => {{
            const row = document.querySelector({json.dumps(row_sel)});
            return {{
              ceiling: row.querySelector('.guest-api-select').value,
              meta: row.querySelector('.guest-token-meta').textContent,
              rotDisabled: row.querySelector('.guest-token-rotate').disabled,
              revDisabled: row.querySelector('.guest-token-revoke').disabled,
            }};
          }})()""")
          self.assertEqual(init['ceiling'], 'read_only')
          self.assertEqual(init['meta'], 'No token')
          self.assertFalse(init['rotDisabled'])
          self.assertTrue(init['revDisabled'])

          # Promote to Read and post and verify persistence after reload.
          c.eval(f"""(() => {{
            const s = document.querySelector({json.dumps(row_sel + ' .guest-api-select')});
            s.value = 'read_post';
            s.dispatchEvent(new Event('change', {{ bubbles: true }}));
          }})()""")
          c.wait_for("document.querySelector('#guest-admin-status')?.textContent.includes('API access updated')", timeout=6)
          c.navigate(self.proxy.base + '/')
          c.wait_for("document.body?.dataset?.role === 'owner' && !document.querySelector('#main')?.hidden", timeout=8)
          self.board_click(c, '[data-tab="guests"]')
          c.wait_for(f"!!document.querySelector('{row_sel} .guest-row-toggle')", timeout=6)
          self.board_click(c, f'{row_sel} .guest-row-toggle')
          c.wait_for(f"document.querySelector({json.dumps(row_sel + ' .guest-api-select')})?.value === 'read_post'", timeout=6)

          # Rotate token -> one-time reveal + Copy + Dismiss + wipe + storage check.
          self.board_click(c, row_sel + ' .guest-token-rotate')
          c.wait_for("!!document.querySelector('#guest-admin-content .guest-token-reveal code')", timeout=6)
          reveal = c.eval("""(() => {
            const box = document.querySelector('#guest-admin-content .guest-token-reveal');
            return {
              heading: box.querySelector('strong')?.textContent || '',
              hint: box.querySelector('.muted')?.textContent || '',
              token: box.querySelector('code')?.textContent || '',
            };
          })()""")
          self.assertTrue(reveal['token'].startswith('lyg_'), reveal)
          self.assertIn('alice', reveal['heading'])
          self.assertEqual(reveal['hint'], "Shown once. You won't see this again.")
          self._no_storage_secret(c)
          _shot(c, 'admin-desktop-light')

          # Copy token & dismiss cleanly.
          self.board_click(c, '#guest-admin-content .guest-token-reveal button.primary')
          c.wait_for("document.querySelector('#guest-admin-status')?.textContent === 'Token copied.'", timeout=5)
          self.assertEqual(c.eval("navigator.clipboard.readText()"), reveal['token'])
          self.board_click(c, '#guest-admin-content .guest-token-reveal button.quiet')
          c.wait_for("!document.querySelector('#guest-admin-content .guest-token-reveal')", timeout=5)
          self.assertIn(f"Token on · {reveal['token'][:10]}", c.eval(f"document.querySelector({json.dumps(row_sel + ' .guest-token-meta')}).textContent"))

          # Revoke token -> clears has_token and disables Revoke.
          self.board_click(c, row_sel + ' .guest-token-revoke')
          c.wait_for(f"document.querySelector({json.dumps(row_sel + ' .guest-token-meta')})?.textContent === 'No token'", timeout=6)
          self.assertTrue(c.eval(f"document.querySelector({json.dumps(row_sel + ' .guest-token-revoke')}).disabled"))

          # Flip to disabled -> status 'API off', Rotate disabled.
          c.eval(f"""(() => {{
            const s = document.querySelector({json.dumps(row_sel + ' .guest-api-select')});
            s.value = 'disabled';
            s.dispatchEvent(new Event('change', {{ bubbles: true }}));
          }})()""")
          c.wait_for(f"document.querySelector({json.dumps(row_sel + ' .guest-token-meta')})?.textContent === 'API off'", timeout=6)
          self.assertTrue(c.eval(f"document.querySelector({json.dumps(row_sel + ' .guest-token-rotate')}).disabled"))

          # Re-enable read_post so dark/phone subtests show active controls too.
          c.eval(f"""(() => {{
            const s = document.querySelector({json.dumps(row_sel + ' .guest-api-select')});
            s.value = 'read_post';
            s.dispatchEvent(new Event('change', {{ bubbles: true }}));
          }})()""")
          c.wait_for(f"!document.querySelector({json.dumps(row_sel + ' .guest-token-rotate')}).disabled", timeout=6)
        else:
          self.board_click(c, row_sel + ' .guest-token-rotate')
          c.wait_for("!!document.querySelector('#guest-admin-content .guest-token-reveal code')", timeout=6)
          _shot(c, f"admin-{'desktop' if width == 1440 else 'phone'}-{theme}")
          if width < 640:
            self.assertTrue(c.eval("document.documentElement.scrollWidth <= window.innerWidth + 1"))
            self.assertTrue(c.eval(f"document.querySelector({json.dumps(row_sel + ' .guest-token-rotate')}).getBoundingClientRect().height >= 44"))
        self._clean_console(c)
        c.close()

  def test_guest_self_service_lazy_load_controls_copy_and_live_disable(self):
    owner = self.board.owner
    alice_pid = self.fixture['people']['alice'][1]['principal_id']
    owner.call('PATCH', f'/api/v1/admin/guests/{alice_pid}', {'api_ceiling': 'read_post'})

    # Confirm Owner does NOT see #av-guest-api in self avatar dialog.
    oc = self._browser(1440, 900, 'light', '/')
    self.board_signin(oc, 'owner', guest=False)
    self.board_click(oc, '#guest-identity')
    oc.wait_for("document.querySelector('#avatar-dialog').open", timeout=5)
    self.assertTrue(oc.eval("document.querySelector('#av-guest-api').hidden"))
    oc.close()

    # Desktop 1440 light/dark + Phone 390 light/dark Guest self-service checks.
    for width, height, theme in ((1440, 900, 'light'), (1440, 900, 'dark'), (390, 844, 'light'), (390, 844, 'dark')):
      with self.subTest(width=width, theme=theme):
        gc = self._browser(width, height, theme, '/guest', dpr=2 if SHOTS_DIR else 1)
        gc.grant(self.proxy.base, ['clipboardReadWrite', 'clipboardSanitizedWrite'])
        self.board_signin(gc, 'alice')

        # Cold boot MUST NOT load guest-token.js!
        cold_state = gc.eval("""(() => ({
          global: typeof window.LyraGuestToken,
          fetched: performance.getEntriesByType('resource').some(r => r.name.includes('guest-token.js')),
        }))()""")
        self.assertEqual(cold_state, {'global': 'undefined', 'fetched': False})

        # Open #guest-identity sheet and verify #av-guest-api is visible.
        self.board_click(gc, '#guest-identity')
        gc.wait_for("document.querySelector('#avatar-dialog').open && !document.querySelector('#av-guest-api').hidden", timeout=6)
        self.board_click(gc, '#av-guest-api')
        gc.wait_for("!!document.querySelector('#guest-token-dialog')?.open && !!document.querySelector('#guest-token-dialog .guest-token-switch')", timeout=8)

        if (width, theme) == (1440, 'light'):
          # Lazy script was fetched only on demand.
          self.assertEqual(gc.eval("typeof window.LyraGuestToken"), 'object')
          self.assertTrue(gc.eval("performance.getEntriesByType('resource').some(r => r.name.includes('guest-token.js'))"))
          self.assertEqual(gc.eval("document.querySelector('#guest-token-dialog .guest-token-switch').getAttribute('aria-checked')"), 'false')
          self.assertIn('Access level: Read and post', gc.eval("document.querySelector('#guest-token-dialog .guest-token-ceiling').textContent"))

          # Toggle "Allow API access" ON -> auto-mints and reveals token once.
          self.board_click(gc, '#guest-token-dialog .guest-token-switch')
          gc.wait_for("!!document.querySelector('#guest-token-dialog .guest-token-reveal code')", timeout=6)
          first_tok = gc.eval("document.querySelector('#guest-token-dialog .guest-token-reveal code').textContent")
          self.assertTrue(first_tok.startswith('lyg_'), first_tok)
          self.assertEqual(gc.eval("document.querySelector('#guest-token-dialog .guest-token-switch').getAttribute('aria-checked')"), 'true')
          self._no_storage_secret(gc)
          _shot(gc, 'guest-token-desktop-light')

          # Verify all 3 Copy helpers produce valid, secret-clean payloads.
          self.board_click(gc, "#guest-token-dialog .guest-token-copy-row button:nth-child(1)")
          gc.wait_for("document.querySelector('#guest-token-dialog .guest-token-feedback')?.textContent === 'MCP config copied.'", timeout=5)
          mcp_cfg = json.loads(gc.eval("navigator.clipboard.readText()"))
          self.assertEqual(mcp_cfg['mcpServers']['lyra-guest']['url'], self.proxy.base + '/mcp')
          self.assertEqual(mcp_cfg['mcpServers']['lyra-guest']['headers']['Authorization'], f'Bearer {first_tok}')

          self.board_click(gc, "#guest-token-dialog .guest-token-copy-row button:nth-child(2)")
          gc.wait_for("document.querySelector('#guest-token-dialog .guest-token-feedback')?.textContent === 'API example copied.'", timeout=5)
          api_ex = gc.eval("navigator.clipboard.readText()")
          self.assertIn(f'Bearer {first_tok}', api_ex)
          self.assertIn(self.proxy.base + '/api/v1/conversations', api_ex)

          self.board_click(gc, "#guest-token-dialog .guest-token-copy-row button:nth-child(3)")
          gc.wait_for("document.querySelector('#guest-token-dialog .guest-token-feedback')?.textContent === 'Agent prompt copied.'", timeout=5)
          prompt_txt = gc.eval("navigator.clipboard.readText()")
          self.assertIn('Read and post', prompt_txt)
          self.assertIn('get_task_timeline', prompt_txt)

          # Click Hide -> wipes revealed token.
          self.board_click(gc, '#guest-token-dialog .guest-token-reveal button.quiet')
          gc.wait_for("!document.querySelector('#guest-token-dialog .guest-token-reveal')", timeout=5)

          # Rotate -> new token revealed; Close dialog -> wipes plaintext & returns focus.
          self.board_click(gc, '#guest-token-dialog .guest-token-action')
          gc.wait_for("!!document.querySelector('#guest-token-dialog .guest-token-reveal code')", timeout=6)
          second_tok = gc.eval("document.querySelector('#guest-token-dialog .guest-token-reveal code').textContent")
          self.assertTrue(second_tok.startswith('lyg_') and second_tok != first_tok)
          self.board_click(gc, '#guest-token-dialog .guest-token-close')
          gc.wait_for("!document.querySelector('#guest-token-dialog')?.open", timeout=5)
          self.assertFalse(gc.eval("!!document.querySelector('#guest-token-dialog .guest-token-reveal')"))

          # Reopen (old revealed token stays gone) and verify live Owner disable updates open dialog via SSE.
          self.board_click(gc, '#guest-identity')
          gc.wait_for("document.querySelector('#avatar-dialog').open", timeout=5)
          self.board_click(gc, '#av-guest-api')
          gc.wait_for("document.querySelector('#guest-token-dialog').open && !!document.querySelector('#guest-token-dialog .guest-token-status') && !document.querySelector('#guest-token-dialog .guest-token-reveal')", timeout=6)
          self.assertIn(second_tok[:10], gc.eval("document.querySelector('#guest-token-dialog .guest-token-status').textContent"))

          owner.call('PATCH', f'/api/v1/admin/guests/{alice_pid}', {'api_ceiling': 'disabled'})
          gc.wait_for("document.querySelector('#guest-token-dialog .guest-token-off')?.textContent.includes('Your host has turned API access off.')", timeout=8)
          owner.call('PATCH', f'/api/v1/admin/guests/{alice_pid}', {'api_ceiling': 'read_post'})
        else:
          # Rotate/create a visible token card on dark/phone so screenshots and phone layout assertions cover the full reveal state.
          self.board_click(gc, '#guest-token-dialog .guest-token-action')
          gc.wait_for("!!document.querySelector('#guest-token-dialog .guest-token-reveal code')", timeout=6)
          _shot(gc, f"guest-token-{'desktop' if width == 1440 else 'phone'}-{theme}")
          if width < 640:
            self.assertTrue(gc.eval("document.documentElement.scrollWidth <= window.innerWidth + 1"))
            box = gc.eval("""(() => {
              const d = document.querySelector('#guest-token-dialog');
              return {
                overflow: d.scrollWidth > d.clientWidth + 1,
                swH: d.querySelector('.guest-token-switch').getBoundingClientRect().height,
                actH: d.querySelector('.guest-token-action').getBoundingClientRect().height,
                copyH: d.querySelector('.guest-token-copy-row button').getBoundingClientRect().height,
              };
            })()""")
            self.assertFalse(box['overflow'], box)
            self.assertGreaterEqual(box['swH'], 44, box)
            self.assertGreaterEqual(box['actH'], 44, box)
            self.assertGreaterEqual(box['copyH'], 44, box)
        self._no_storage_secret(gc)
        self._clean_console(gc)
        gc.close()

  def test_agent_guest_one_way_dm_privacy_and_source_invisibility(self):
    owner = self.board.owner
    gem = self.board.agents['gem']
    alice_http, alice_user = self.fixture['people']['alice']
    alice_pid = alice_user['principal_id']
    shared_cid = self.fixture['task']['conversation_id']

    # Enable read_post + mint a Bearer token for Alice via the real API.
    owner.call('PATCH', f'/api/v1/admin/guests/{alice_pid}', {'api_ceiling': 'read_post'})
    token = alice_http.call('PATCH', '/api/v1/me/guest-token', {'enabled': True})['token']

    # Gem (admitted agent on shared project) sends a one-way agent_guest DM to Alice.
    dm_msg = gem.call('POST', '/api/v1/messages', {
      'to': alice_pid,
      'body': 'Hello Alice — quick milestone note on your shared task.',
    })['message']
    dm_cid = dm_msg['conversation_id']

    # Post 3 messages in the shared chat via browser (human), REST (guest_api), and MCP (guest_mcp).
    alice_http.call('POST', f'/api/v1/conversations/{shared_cid}/messages', {'body': 'Human web session post'})
    st_rest, res_rest = _bearer_request(self.proxy.base, 'POST', f'/api/v1/conversations/{shared_cid}/messages',
                                        token, {'body': 'Guest REST API post'})
    self.assertEqual(st_rest, 200, res_rest)
    st_mcp, res_mcp = _bearer_request(self.proxy.base, 'POST', '/mcp', token, {
      'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call',
      'params': {'name': 'send_message', 'arguments': {'conversation_id': shared_cid, 'body': 'Guest MCP tool post'}},
    })
    self.assertEqual(st_mcp, 200, res_mcp)
    self.assertFalse(res_mcp['result']['isError'], res_mcp)

    # Guest views: check 1440 light/dark and 390 phone light/dark.
    for width, height, theme in ((1440, 900, 'light'), (1440, 900, 'dark'), (390, 844, 'light'), (390, 844, 'dark')):
      with self.subTest(role='guest', width=width, theme=theme):
        gc = self._browser(width, height, theme, '/guest', dpr=2 if SHOTS_DIR else 1)
        self.board_signin(gc, 'alice')
        dm_row = f'.conv-row[data-conv-id="{dm_cid}"]'
        gc.wait_for(f"!!document.querySelector('{dm_row}')", timeout=8)
        if width < 960 or theme == 'light':
          row_info = gc.eval(f"""(() => {{
            const r = document.querySelector({json.dumps(dm_row)});
            return {{
              title: r.querySelector('.conv-title span')?.textContent || '',
              hasStatusOrTyping: !!r.querySelector('.avatar-status, .conv-working, .conv-typing'),
              hasMenuAttr: !!r.querySelector('.conv-main')?.hasAttribute('aria-haspopup'),
              hasPin: !!r.querySelector('.conv-pin'),
              rosterExists: !!document.querySelector('#roster, #pane-agents, .agent-row'),
            }};
          }})()""")
          self.assertEqual(row_info['title'], 'Gem')
          self.assertFalse(row_info['hasStatusOrTyping'], row_info)
          self.assertFalse(row_info['hasMenuAttr'], row_info)
          self.assertFalse(row_info['hasPin'], row_info)
          self.assertFalse(row_info['rosterExists'], row_info)

        self.board_click(gc, dm_row + ' .conv-main')
        gc.wait_for("document.querySelector('#messages').textContent.includes('quick milestone note')", timeout=8)
        _shot(gc, f"guest-dm-{'desktop' if width == 1440 else 'phone'}-{theme}")
        dm_state = gc.eval("""(() => ({
          who: document.querySelector('#conv-header .who-name')?.textContent || '',
          sub: document.querySelector('#conv-header .who-sub')?.textContent || '',
          roHidden: document.querySelector('#read-only').hidden,
          roText: document.querySelector('#read-only').textContent.trim(),
          compHidden: document.querySelector('#composer').hidden,
          extraBtns: document.querySelectorAll('#conv-header .work-btn, #conv-header .mem-btn').length,
          msgActions: document.querySelectorAll('#messages .rx-quick, #messages .rx-add, #messages .rx-btn, #messages .msg-reply, #messages .comment-add').length,
          msgBtns: [...document.querySelectorAll('#messages .msg-foot button')].map(b => b.textContent.trim()),
        }))()""")
        self.assertEqual(dm_state['who'], 'Gem')
        self.assertEqual(dm_state['sub'], 'Direct message · read only')
        self.assertFalse(dm_state['roHidden'])
        self.assertEqual(dm_state['roText'], 'Only Gem can write here.')
        self.assertTrue(dm_state['compHidden'])
        self.assertEqual(dm_state['extraBtns'], 0)
        self.assertEqual(dm_state['msgActions'], 0)
        self.assertEqual(dm_state['msgBtns'], [])
        if width < 640:
          self.assertTrue(gc.eval("document.documentElement.scrollWidth <= window.innerWidth + 1"))
          # Phone back button keeps sidebar accessible.
          self.board_click(gc, '#conv-header .conv-back')
          gc.wait_for(f"!!document.querySelector('{dm_row}')", timeout=5)

        # Open shared task chat and verify zero source badges on human / guest_api / guest_mcp posts.
        if (width, theme) == (1440, 'light'):
          gc.eval(f"openConv({shared_cid}, {{ user: true }})")
          gc.wait_for("document.querySelector('#messages').textContent.includes('Guest MCP tool post')", timeout=8)
          pills = gc.eval("""(() => {
            const want = ['Human web session post', 'Guest REST API post', 'Guest MCP tool post'];
            return [...document.querySelectorAll('#messages .msg')]
              .filter(m => want.some(w => m.textContent.includes(w)))
              .map(m => ({
                body: m.querySelector('.msg-body')?.textContent.trim(),
                pills: [...m.querySelectorAll('.pill')].map(p => p.textContent.trim()),
                html: m.innerHTML,
              }));
          })()""")
          self.assertEqual(len(pills), 3, pills)
          for p in pills:
            self.assertEqual(p['pills'], ['Guest'], p)
            self.assertNotIn('guest_api', p['html'])
            self.assertNotIn('guest_mcp', p['html'])
        self._clean_console(gc)
        gc.close()

    # Owner views: agent_guest audit appears under Agent DMs with 0 unread, read-only, and zero source badge in shared chat.
    oc = self._browser(1440, 900, 'light', '/')
    self.board_signin(oc, 'owner', guest=False)
    team_toggle = '.conv-group[data-group="team"] .conv-group-toggle'
    oc.wait_for(f"!!document.querySelector('{team_toggle}')", timeout=8)
    if oc.eval(f"document.querySelector('{team_toggle}').getAttribute('aria-expanded') !== 'true'"):
      self.board_click(oc, team_toggle)
    owner_dm_row = f'.conv-group[data-group="team"] .conv-row[data-conv-id="{dm_cid}"]'
    oc.wait_for(f"!!document.querySelector('{owner_dm_row}')", timeout=6)
    self.assertEqual(oc.eval(f"document.querySelector('{owner_dm_row} .conv-title span').textContent"), 'Gem and Alice')
    self.assertIsNone(oc.eval(f"document.querySelector('{owner_dm_row} .conv-counts, {owner_dm_row} .count-badge')"))
    # Opening the audit in a background tab must suppress unread/mention badges on the tab bar too.
    oc.eval(f"openConv({shared_cid}, {{ user: true }}); openConvInNewTab({dm_cid}, {{ background: true }})")
    audit_tab = f'.chat-tab[data-tab-key="conv:{dm_cid}"]'
    oc.wait_for(f"!!document.querySelector('{audit_tab}')", timeout=6)
    self.assertIsNone(oc.eval(f"document.querySelector('{audit_tab} .count-badge')"))
    self.board_click(oc, audit_tab + ' .chat-tab-open')
    oc.wait_for("document.querySelector('#messages').textContent.includes('quick milestone note')", timeout=8)
    self.assertEqual(oc.eval("document.querySelector('#conv-header .who-name')?.textContent"), 'Gem and Alice')
    self.assertEqual(oc.eval("document.querySelector('#conv-header .who-sub')?.textContent"), 'DM to guest, read only')
    self.assertEqual(oc.eval("document.querySelector('#read-only').textContent.trim()"),
                     'Agent-to-guest conversation: read-only for the owner.')
    self.assertTrue(oc.eval("document.querySelector('#composer').hidden"))

    # Owner also sees the 3 Guest posts in shared chat identically without any source badge.
    oc.eval(f"openConv({shared_cid}, {{ user: true }})")
    oc.wait_for("document.querySelector('#messages').textContent.includes('Guest MCP tool post')", timeout=8)
    owner_pills = oc.eval("""(() => {
      const want = ['Human web session post', 'Guest REST API post', 'Guest MCP tool post'];
      return [...document.querySelectorAll('#messages .msg')]
        .filter(m => want.some(w => m.textContent.includes(w)))
        .map(m => ({
          body: m.querySelector('.msg-body')?.textContent.trim(),
          pills: [...m.querySelectorAll('.pill')].map(p => p.textContent.trim()),
          html: m.innerHTML,
        }));
    })()""")
    self.assertEqual(len(owner_pills), 3, owner_pills)
    for p in owner_pills:
      self.assertEqual(p['pills'], ['Guest'], p)
      self.assertNotIn('guest_api', p['html'])
      self.assertNotIn('guest_mcp', p['html'])
    self._clean_console(oc)
    oc.close()

  def test_rework_late_reveals_and_live_refresh_during_write(self):
    owner = self.board.owner
    alice_pid = self.fixture['people']['alice'][1]['principal_id']
    owner.call('PATCH', f'/api/v1/admin/guests/{alice_pid}', {'api_ceiling': 'read_post'})

    # 1. Guest closes #guest-token-dialog while rotate POST is in flight -> late response never re-renders secret.
    gc = self._browser(1440, 900, 'light', '/guest')
    self.board_signin(gc, 'alice')
    self.board_click(gc, '#guest-identity')
    gc.wait_for("document.querySelector('#avatar-dialog').open && !document.querySelector('#av-guest-api').hidden", timeout=6)
    self.board_click(gc, '#av-guest-api')
    gc.wait_for("document.querySelector('#guest-token-dialog')?.open && !!document.querySelector('#guest-token-dialog .guest-token-action')", timeout=8)
    gc.eval("""(() => {
      const realFetch = window.fetch;
      window.__gateState = 'idle';
      window.fetch = async (url, opts) => {
        const path = String(url).split('?')[0];
        const method = (opts?.method || 'GET').toUpperCase();
        if (method === 'POST' && path.endsWith('/api/v1/me/guest-token/rotate')) {
          window.__gateState = 'holding';
          const resp = await realFetch(url, opts);
          await new Promise(resolve => { window.__releaseGate = resolve; });
          window.__gateState = 'done';
          return resp;
        }
        return realFetch(url, opts);
      };
    })()""")
    self.board_click(gc, '#guest-token-dialog .guest-token-action')
    gc.wait_for("window.__gateState === 'holding' && typeof window.__releaseGate === 'function'", timeout=6)
    self.board_click(gc, '#guest-token-dialog .guest-token-close')
    gc.wait_for("!document.querySelector('#guest-token-dialog')?.open", timeout=5)
    gc.wait_for("typeof window.__releaseGate === 'function'", timeout=5)
    gc.eval("window.__releaseGate()")
    gc.wait_for("window.__gateState === 'done'", timeout=6)
    late_guest = gc.eval("""(async () => {
      await new Promise(r => setTimeout(r, 60));
      const d = document.querySelector('#guest-token-dialog');
      return {
        open: !!d?.open,
        revealCount: d ? d.querySelectorAll('.guest-token-reveal').length : 0,
        hasSecret: /lyg_[A-Za-z0-9_-]{12,}/.test(d?.textContent || ''),
      };
    })()""")
    self.assertEqual(late_guest, {'open': False, 'revealCount': 0, 'hasSecret': False})
    self.board_click(gc, '#guest-identity')
    gc.wait_for("document.querySelector('#avatar-dialog').open", timeout=5)
    self.board_click(gc, '#av-guest-api')
    gc.wait_for("document.querySelector('#guest-token-dialog')?.open && !!document.querySelector('#guest-token-dialog .guest-token-status')", timeout=6)
    self.assertFalse(gc.eval("!!document.querySelector('#guest-token-dialog .guest-token-reveal')"))
    self.assertFalse(gc.eval("document.querySelector('#guest-token-dialog .guest-token-action').disabled"))
    self._clean_console(gc)
    gc.close()

    # 2. Owner switches away from Guests tab while rotate POST + list refresh are in flight -> late reveal is suppressed.
    oc = self._browser(1440, 900, 'light', '/')
    self.board_signin(oc, 'owner', guest=False)
    self.board_click(oc, '[data-tab="guests"]')
    row_sel = f'#guest-admin-content [data-guest-id="{alice_pid}"]'
    oc.wait_for(f"!!document.querySelector('{row_sel} .guest-row-toggle')", timeout=6)
    self.board_click(oc, f'{row_sel} .guest-row-toggle')
    oc.wait_for(f"!!document.querySelector('{row_sel} .guest-token-rotate')", timeout=6)
    oc.eval(f"""(() => {{
      const realFetch = window.fetch;
      window.__adminGate = 'idle';
      window.__adminGetCount = 0;
      window.fetch = async (url, opts) => {{
        const path = String(url).split('?')[0];
        const method = (opts?.method || 'GET').toUpperCase();
        if (method === 'POST' && path.endsWith('/api/v1/admin/guests/{alice_pid}/token/rotate')) {{
          window.__adminGate = 'holding_post';
          const resp = await realFetch(url, opts);
          await new Promise(resolve => {{ window.__releaseAdminPost = resolve; }});
          window.__adminGate = 'post_released';
          return resp;
        }}
        if (method === 'GET' && path === '/api/v1/admin/guests') {{
          window.__adminGetCount++;
        }}
        return realFetch(url, opts);
      }};
    }})()""")
    self.board_click(oc, row_sel + ' .guest-token-rotate')
    oc.wait_for("window.__adminGate === 'holding_post' && typeof window.__releaseAdminPost === 'function'", timeout=6)
    self.board_click(oc, '[data-tab="chats"]')
    oc.wait_for("!document.querySelector('#pane-guests').classList.contains('active')", timeout=5)
    before_gets = oc.eval("window.__adminGetCount")
    oc.wait_for("typeof window.__releaseAdminPost === 'function'", timeout=5)
    oc.eval("window.__releaseAdminPost()")
    oc.wait_for(f"window.__adminGate === 'post_released' && window.__adminGetCount > {before_gets}", timeout=6)
    late_admin = oc.eval("""(async () => {
      await new Promise(r => setTimeout(r, 80));
      const host = document.querySelector('#guest-admin-content');
      return {
        guestsInactive: !document.querySelector('#pane-guests').classList.contains('active'),
        revealCount: host ? host.querySelectorAll('.guest-token-reveal').length : 0,
        hasSecret: /lyg_[A-Za-z0-9_-]{12,}/.test(host?.textContent || ''),
      };
    })()""")
    self.assertEqual(late_admin, {'guestsInactive': True, 'revealCount': 0, 'hasSecret': False})
    self._clean_console(oc)
    oc.close()

    # 3. At 390x844 phone, a real workspace SSE event arriving during an in-flight write does not freeze busy
    # and reconciles to the updated host ceiling after the write settles.
    pgc = self._browser(390, 844, 'light', '/guest')
    self.board_signin(pgc, 'alice')
    self.board_click(pgc, '#guest-identity')
    pgc.wait_for("document.querySelector('#avatar-dialog').open && !document.querySelector('#av-guest-api').hidden", timeout=6)
    self.board_click(pgc, '#av-guest-api')
    pgc.wait_for("document.querySelector('#guest-token-dialog')?.open && !!document.querySelector('#guest-token-dialog .guest-token-action')", timeout=8)
    pgc.eval("""(() => {
      const realFetch = window.fetch;
      window.__phoneWrite = 'idle';
      window.__boardFetches = 0;
      window.fetch = async (url, opts) => {
        const path = String(url).split('?')[0];
        const method = (opts?.method || 'GET').toUpperCase();
        if (path === '/api/v1/board') window.__boardFetches++;
        if (method === 'POST' && path.endsWith('/api/v1/me/guest-token/rotate')) {
          window.__phoneWrite = 'holding';
          const resp = await realFetch(url, opts);
          await new Promise(resolve => { window.__releasePhoneWrite = resolve; });
          window.__phoneWrite = 'done';
          return resp;
        }
        return realFetch(url, opts);
      };
    })()""")
    before_board = pgc.eval("window.__boardFetches")
    self.board_click(pgc, '#guest-token-dialog .guest-token-action')
    pgc.wait_for("window.__phoneWrite === 'holding' && typeof window.__releasePhoneWrite === 'function' && document.querySelector('#guest-token-dialog .guest-token-action').disabled", timeout=6)
    owner.call('PATCH', f'/api/v1/admin/guests/{alice_pid}', {'api_ceiling': 'read_only'})
    # Wait until the real workspace SSE triggers startResync() (/api/v1/board) while the rotate write is still held.
    pgc.wait_for(f"window.__boardFetches > {before_board}", timeout=8)
    pgc.wait_for("typeof window.__releasePhoneWrite === 'function'", timeout=5)
    pgc.eval("window.__releasePhoneWrite()")
    pgc.wait_for("window.__phoneWrite === 'done' && !document.querySelector('#guest-token-dialog .guest-token-action')?.disabled", timeout=8)
    pgc.wait_for("document.querySelector('#guest-token-dialog .guest-token-ceiling')?.textContent === 'Access level: Read only'", timeout=8)
    reconciled = pgc.eval("""(() => ({
      switchDisabled: document.querySelector('#guest-token-dialog .guest-token-switch').disabled,
      actionDisabled: document.querySelector('#guest-token-dialog .guest-token-action').disabled,
      ceiling: document.querySelector('#guest-token-dialog .guest-token-ceiling')?.textContent || '',
      hasReveal: !!document.querySelector('#guest-token-dialog .guest-token-reveal code')?.textContent,
    }))()""")
    self.assertEqual(reconciled, {
      'switchDisabled': False,
      'actionDisabled': False,
      'ceiling': 'Access level: Read only',
      'hasReveal': True,
    })
    self._no_storage_secret(pgc)
    self._clean_console(pgc)
    pgc.close()

  def test_rework_rotation_races_and_metadata_only_state(self):
    owner = self.board.owner
    alice_http, alice_user = self.fixture['people']['alice']
    alice_pid = alice_user['principal_id']
    bob_pid = self.fixture['people']['bob'][1]['principal_id']
    owner.call('PATCH', f'/api/v1/admin/guests/{alice_pid}', {'api_ceiling': 'read_post'})

    # Case 1: Guest closes dialog during 1st rotation, reopens & completes 2nd rotation, then 1st response arrives ->
    # newer one-time display stays intact; Hide wipes token & leaves placeholder in Copy MCP config (metadata-only state).
    gc = self._browser(1440, 900, 'light', '/guest')
    gc.grant(self.proxy.base, ['clipboardReadWrite', 'clipboardSanitizedWrite'])
    self.board_signin(gc, 'alice')
    self.board_click(gc, '#guest-identity')
    gc.wait_for("document.querySelector('#avatar-dialog').open && !document.querySelector('#av-guest-api').hidden", timeout=6)
    self.board_click(gc, '#av-guest-api')
    gc.wait_for("document.querySelector('#guest-token-dialog')?.open && !!document.querySelector('#guest-token-dialog .guest-token-action')", timeout=8)
    gc.eval("""(() => {
      const realFetch = window.fetch;
      let rotCalls = 0;
      window.__rot1State = 'idle';
      window.fetch = async (url, opts) => {
        const path = String(url).split('?')[0];
        const method = (opts?.method || 'GET').toUpperCase();
        if (method === 'POST' && path.endsWith('/api/v1/me/guest-token/rotate')) {
          rotCalls++;
          if (rotCalls === 1) {
            window.__rot1State = 'holding';
            const resp = await realFetch(url, opts);
            await new Promise(resolve => { window.__releaseRot1 = resolve; });
            window.__rot1State = 'done';
            return resp;
          }
        }
        return realFetch(url, opts);
      };
    })()""")
    self.board_click(gc, '#guest-token-dialog .guest-token-action')
    gc.wait_for("window.__rot1State === 'holding' && typeof window.__releaseRot1 === 'function'", timeout=6)
    self.board_click(gc, '#guest-token-dialog .guest-token-close')
    gc.wait_for("!document.querySelector('#guest-token-dialog')?.open", timeout=5)
    self.board_click(gc, '#guest-identity')
    gc.wait_for("document.querySelector('#avatar-dialog').open", timeout=5)
    self.board_click(gc, '#av-guest-api')
    gc.wait_for("document.querySelector('#guest-token-dialog')?.open && !!document.querySelector('#guest-token-dialog .guest-token-action')", timeout=8)
    self.board_click(gc, '#guest-token-dialog .guest-token-action')
    gc.wait_for("!!document.querySelector('#guest-token-dialog .guest-token-reveal code')", timeout=8)
    tok2 = gc.eval("document.querySelector('#guest-token-dialog .guest-token-reveal code').textContent")
    self.assertTrue(tok2.startswith('lyg_'), tok2)
    gc.wait_for("typeof window.__releaseRot1 === 'function'", timeout=5)
    gc.eval("window.__releaseRot1()")
    gc.wait_for("window.__rot1State === 'done'", timeout=6)
    kept = gc.eval("""(async () => {
      await new Promise(r => setTimeout(r, 80));
      return {
        open: !!document.querySelector('#guest-token-dialog')?.open,
        code: document.querySelector('#guest-token-dialog .guest-token-reveal code')?.textContent || '',
      };
    })()""")
    self.assertEqual(kept, {'open': True, 'code': tok2})

    # Clicking Hide removes the reveal and leaves only metadata (no secret in Copy MCP config).
    self.board_click(gc, '#guest-token-dialog .guest-token-reveal button.quiet')
    gc.wait_for("!document.querySelector('#guest-token-dialog .guest-token-reveal')", timeout=5)
    self.board_click(gc, '#guest-token-dialog .guest-token-copy-row button:nth-child(1)')
    gc.wait_for("document.querySelector('#guest-token-dialog .guest-token-feedback')?.textContent === 'MCP config copied.'", timeout=5)
    copied_mcp = gc.eval("navigator.clipboard.readText()")
    self.assertIn('<YOUR_LYRA_GUEST_TOKEN>', copied_mcp)
    self.assertNotIn(tok2, copied_mcp)

    # Case 2: Older GET refresh finishes after Guest Allow API access / rotate completes ->
    # newer one-time display and switch ON state stay intact.
    self.board_click(gc, '#guest-token-dialog .guest-token-close')
    gc.wait_for("!document.querySelector('#guest-token-dialog')?.open", timeout=5)
    owner.call('POST', f'/api/v1/admin/guests/{alice_pid}/token/revoke', {})
    alice_http.call('PATCH', '/api/v1/me/guest-token', {'enabled': False})
    self.board_click(gc, '#guest-identity')
    gc.wait_for("document.querySelector('#avatar-dialog').open", timeout=5)
    self.board_click(gc, '#av-guest-api')
    gc.wait_for("document.querySelector('#guest-token-dialog .guest-token-switch')?.getAttribute('aria-checked') === 'false'", timeout=8)
    gc.eval("""(() => {
      const realFetch = window.fetch;
      let gated = false;
      window.__oldGetState = 'idle';
      window.fetch = async (url, opts) => {
        const path = String(url).split('?')[0];
        const method = (opts?.method || 'GET').toUpperCase();
        if (!gated && method === 'GET' && path.endsWith('/api/v1/me/guest-token')) {
          gated = true;
          window.__oldGetState = 'holding';
          const resp = await realFetch(url, opts);
          await new Promise(resolve => { window.__releaseOldGet = resolve; });
          window.__oldGetState = 'done';
          return resp;
        }
        return realFetch(url, opts);
      };
    })()""")
    gc.eval("window.LyraGuestToken.refresh()")
    gc.wait_for("window.__oldGetState === 'holding' && typeof window.__releaseOldGet === 'function'", timeout=6)
    self.board_click(gc, '#guest-token-dialog .guest-token-switch')
    gc.wait_for("!!document.querySelector('#guest-token-dialog .guest-token-reveal code')", timeout=8)
    tok_new = gc.eval("document.querySelector('#guest-token-dialog .guest-token-reveal code').textContent")
    self.assertTrue(tok_new.startswith('lyg_'), tok_new)
    self.assertEqual(gc.eval("document.querySelector('#guest-token-dialog .guest-token-switch').getAttribute('aria-checked')"), 'true')
    gc.wait_for("typeof window.__releaseOldGet === 'function'", timeout=5)
    gc.eval("window.__releaseOldGet()")
    gc.wait_for("window.__oldGetState === 'done'", timeout=6)
    after_old_get = gc.eval("""(async () => {
      await new Promise(r => setTimeout(r, 80));
      return {
        checked: document.querySelector('#guest-token-dialog .guest-token-switch')?.getAttribute('aria-checked'),
        code: document.querySelector('#guest-token-dialog .guest-token-reveal code')?.textContent || '',
      };
    })()""")
    self.assertEqual(after_old_get, {'checked': 'true', 'code': tok_new})
    self._clean_console(gc)
    gc.close()

    # Case 3: Owner rotates Alice's token while Bob's status changes -> Alice's one-time reveal still displays.
    oc = self._browser(1440, 900, 'light', '/')
    self.board_signin(oc, 'owner', guest=False)
    self.board_click(oc, '[data-tab="guests"]')
    alice_row = f'#guest-admin-content [data-guest-id="{alice_pid}"]'
    bob_row = f'#guest-admin-content [data-guest-id="{bob_pid}"]'
    oc.wait_for(f"!!document.querySelector('{alice_row} .guest-row-toggle') && !!document.querySelector('{bob_row} .guest-row-toggle')", timeout=8)
    self.board_click(oc, f'{alice_row} .guest-row-toggle')
    self.board_click(oc, f'{bob_row} .guest-row-toggle')
    oc.wait_for(f"!!document.querySelector('{alice_row} .guest-token-rotate') && !!document.querySelector('{bob_row} .guest-token-meta')", timeout=8)
    oc.eval(f"""(() => {{
      const realFetch = window.fetch;
      window.__aliceRot = 'idle';
      window.fetch = async (url, opts) => {{
        const path = String(url).split('?')[0];
        const method = (opts?.method || 'GET').toUpperCase();
        if (method === 'POST' && path.endsWith('/api/v1/admin/guests/{alice_pid}/token/rotate')) {{
          window.__aliceRot = 'holding';
          const resp = await realFetch(url, opts);
          await new Promise(resolve => {{ window.__releaseAliceRot = resolve; }});
          window.__aliceRot = 'done';
          return resp;
        }}
        return realFetch(url, opts);
      }};
    }})()""")
    self.board_click(oc, alice_row + ' .guest-token-rotate')
    oc.wait_for("window.__aliceRot === 'holding' && typeof window.__releaseAliceRot === 'function'", timeout=6)
    owner.call('PATCH', f'/api/v1/admin/guests/{bob_pid}', {'api_ceiling': 'disabled'})
    oc.wait_for(f"document.querySelector({json.dumps(bob_row + ' .guest-token-meta')})?.textContent === 'API off'", timeout=8)
    oc.wait_for("typeof window.__releaseAliceRot === 'function'", timeout=5)
    oc.eval("window.__releaseAliceRot()")
    oc.wait_for("window.__aliceRot === 'done' && !!document.querySelector('#guest-admin-content .guest-token-reveal code')", timeout=8)
    alice_reveal = oc.eval("""(() => ({
      heading: document.querySelector('#guest-admin-content .guest-token-reveal strong')?.textContent || '',
      token: document.querySelector('#guest-admin-content .guest-token-reveal code')?.textContent || '',
    }))()""")
    self.assertEqual(alice_reveal['heading'], 'API token for alice')
    self.assertTrue(alice_reveal['token'].startswith('lyg_'), alice_reveal)
    self._clean_console(oc)
    oc.close()

    # Case 4 (same-pane race): Owner rotates Alice, changes Bob's API access to Off in the same pane while
    # Alice's rotate POST is held, then releases Alice's response -> Alice's reveal card still appears.
    owner.call('PATCH', f'/api/v1/admin/guests/{bob_pid}', {'api_ceiling': 'read_only'})
    soc = self._browser(1440, 900, 'light', '/')
    self.board_signin(soc, 'owner', guest=False)
    self.board_click(soc, '[data-tab="guests"]')
    soc.wait_for(f"!!document.querySelector('{alice_row} .guest-row-toggle') && !!document.querySelector('{bob_row} .guest-row-toggle')", timeout=8)
    self.board_click(soc, f'{alice_row} .guest-row-toggle')
    self.board_click(soc, f'{bob_row} .guest-row-toggle')
    soc.wait_for(f"!!document.querySelector('{alice_row} .guest-token-rotate') && !!document.querySelector('{bob_row} .guest-api-select')", timeout=8)
    soc.eval(f"""(() => {{
      const realFetch = window.fetch;
      window.__samePaneState = 'idle';
      window.fetch = async (url, opts) => {{
        const path = String(url).split('?')[0];
        const method = (opts?.method || 'GET').toUpperCase();
        if (method === 'POST' && path.endsWith('/api/v1/admin/guests/{alice_pid}/token/rotate')) {{
          window.__samePaneState = 'holding';
          const resp = await realFetch(url, opts);
          await new Promise(resolve => {{ window.__releaseSamePaneAlice = resolve; }});
          window.__samePaneState = 'done';
          return resp;
        }}
        return realFetch(url, opts);
      }};
    }})()""")
    self.board_click(soc, alice_row + ' .guest-token-rotate')
    soc.wait_for("window.__samePaneState === 'holding' && typeof window.__releaseSamePaneAlice === 'function'", timeout=6)
    soc.eval(f"""(() => {{
      const s = document.querySelector({json.dumps(bob_row + ' .guest-api-select')});
      s.value = 'disabled';
      s.dispatchEvent(new Event('change', {{ bubbles: true }}));
    }})()""")
    soc.wait_for(f"document.querySelector('#guest-admin-status')?.textContent.includes('API access updated for bob') && document.querySelector({json.dumps(bob_row + ' .guest-token-meta')})?.textContent === 'API off'", timeout=8)
    soc.wait_for("typeof window.__releaseSamePaneAlice === 'function'", timeout=5)
    soc.eval("window.__releaseSamePaneAlice()")
    soc.wait_for("window.__samePaneState === 'done' && !!document.querySelector('#guest-admin-content .guest-token-reveal code')", timeout=8)
    same_pane = soc.eval(f"""(() => ({{
      heading: document.querySelector('#guest-admin-content .guest-token-reveal strong')?.textContent || '',
      token: document.querySelector('#guest-admin-content .guest-token-reveal code')?.textContent || '',
      aliceMeta: document.querySelector({json.dumps(alice_row + ' .guest-token-meta')})?.textContent || '',
      bobMeta: document.querySelector({json.dumps(bob_row + ' .guest-token-meta')})?.textContent || '',
    }}))()""")
    self.assertEqual(same_pane['heading'], 'API token for alice')
    self.assertTrue(same_pane['token'].startswith('lyg_'), same_pane)
    self.assertIn(f"Token on · {same_pane['token'][:10]}", same_pane['aliceMeta'])
    self.assertEqual(same_pane['bobMeta'], 'API off')
    self._no_storage_secret(soc)
    self._clean_console(soc)
    soc.close()
