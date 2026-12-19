"""Browser coverage for Task #264.

Batch 0: the agent context menu moved out of app.js into the lazy agent-menu.js. The board must not fetch the module at
boot. The first right-click, Shift+F10 or long-press loads it and opens the same menu as before (items, focus, arrows, Escape
focus return, dialog-free placement, actions). An open still waiting for the module is dropped by a close, a newer open or a
removed anchor, but not by a re-rendered row. A failed load says so, and the next try works. A guest never loads it.

Batch A: subscription quota bars colour by pace (the share of the window still to run, with a 1px tick there), fall back to
the old 10% and 30% lines when the reset is unknown, elapsed or the pool is stale, and repaint on the 15-second tick. Pool
cards show their whole name on up to two lines, no runtime line and no raw "acp"; the model shows with an ellipsis and never
clips the agent's name; the grip takes room only in Reorder mode. Viewports: 1440x900 desktop and 390x844 phone, light and
dark.

Batch D: API pool cards show the server's spend label and the soft monthly cap bar, and open the lazy Spend Sheet (periods,
seats, models, provenance, cap editor, price overrides, reconciliation, board time zone). Owner agent details show Billing and
the Legatus row; only a seat below the compatibility floor gets the red card pill. The Senate gains Connectors and API spend.
A guest sees none of it and fetches nothing billing-related."""
import json
import os
from pathlib import Path
import sys
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent / 'js'))
from cdp import CHROME_REQUIRED, Chrome, find_chrome  # noqa: E402
from qa_board import PASSWORD, Http, QAProxy, SeededBoard  # noqa: E402
from qa_shots import _start  # noqa: E402
import test_board_e2e as board_e2e  # noqa: E402

SHOTS = os.environ.get('LYRA_TASK264_SHOTS')
MODULE = '/static/agent-menu.js'
MENU_OPEN = "!document.getElementById('agent-menu').hidden"
MENU_CLOSED = "document.getElementById('agent-menu').hidden"
LABELS = "[...document.querySelectorAll('#agent-menu [role=\"menuitem\"]')].map((b) => b.textContent)"
SHIFT = 8


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task264AgentMenuE2E(unittest.TestCase):
  board_click = board_e2e.WiredBoardTests.board_click
  board_point = staticmethod(board_e2e.WiredBoardTests.board_point)
  board_key = staticmethod(board_e2e.WiredBoardTests.board_key)
  guest_browser = board_e2e.WiredBoardTests.guest_browser
  board_signin = board_e2e.WiredBoardTests.board_signin

  @classmethod
  def setUpClass(cls):
    if not find_chrome():
      raise RuntimeError(CHROME_REQUIRED)

  def setUp(self):
    self.board = SeededBoard()
    self.addCleanup(self.board.close)
    self.board.seed()
    self.proxy = QAProxy(self.board)
    self.addCleanup(self.proxy.close)

  # --- helpers ----------------------------------------------------------------------------------------------------

  def module_requests(self, since):
    return [e for e in self.proxy.qa.log[since:] if e['path'] == MODULE]

  def page(self, width, height, theme='light'):
    c = Chrome().open_page(width, height, mobile=width < 960)
    self.addCleanup(c.close)
    c.send('Emulation.setEmulatedMedia', {'features': [{'name': 'prefers-color-scheme', 'value': theme}]})
    since = len(self.proxy.qa.log)
    _start(c, self.proxy.base)
    return c, since

  def row(self, handle):
    return f'#roster .agent[data-agent-id="{self.board.ids[handle]}"] .agent-main'

  def agents_tab(self, c):
    self.board_click(c, '.tab[data-tab="agents"]')
    c.wait_for("currentTab() === 'agents' && !!document.querySelector('#roster .agent-main')", timeout=5)

  def open_menu(self, c, handle, phone):
    """Right-click on desktop, a real long-press on the phone."""
    if not phone:
      self.board_click(c, self.row(handle), button='right')
      c.wait_for(MENU_OPEN, timeout=5)
      return
    x, y = self.board_point(c, self.row(handle))
    c.send('Input.dispatchTouchEvent', {'type': 'touchStart', 'touchPoints': [{'x': x, 'y': y}]})
    try:
      c.wait_for(MENU_OPEN, timeout=5)
    finally:
      c.send('Input.dispatchTouchEvent', {'type': 'touchEnd', 'touchPoints': []})

  def wait_held(self, since):
    deadline = time.monotonic() + 8
    while not any(e.get('held') for e in self.module_requests(since)):
      self.assertLess(time.monotonic(), deadline, f'{MODULE} did not start loading')
      time.sleep(0.05)

  def shot(self, c, name):
    if SHOTS:
      Path(SHOTS).mkdir(parents=True, exist_ok=True)
      c.screenshot(Path(SHOTS) / f'{name}.png')

  def assert_in_viewport(self, c):
    self.assertTrue(c.eval("""(() => {
      const r = document.getElementById('agent-menu').getBoundingClientRect();
      return r.width > 0 && r.left >= 0 && r.right <= innerWidth && r.top >= 0 && r.bottom <= innerHeight;
    })()"""))

  # --- tests ------------------------------------------------------------------------------------------------------

  def test_menu_loads_on_first_use_with_the_same_items_focus_and_actions(self):
    for width, height in ((1440, 900), (390, 844)):
      for theme in ('light', 'dark'):
        with self.subTest(width=width, theme=theme):
          c, since = self.page(width, height, theme)
          phone = width < 960
          # Boot never fetches the menu.
          self.assertTrue(c.eval("typeof window.LyraAgentMenu === 'undefined'"))
          self.assertEqual(self.module_requests(since), [])
          if phone:
            self.agents_tab(c)
          self.open_menu(c, 'dario', phone)
          labels = c.eval(LABELS)
          self.assertEqual(labels[:4], ['Work and queue…', 'Memory & diary…', 'Edit name & avatar…', 'Message Dario'])
          self.assertTrue(set(labels[4:]) <= {'Message Dario in new tab'}, labels)
          self.assertEqual(c.eval("document.activeElement.dataset.act"), 'work-inspector')
          self.assertEqual(c.eval("S.agentMenu.agent.handle"), 'dario')
          self.assert_in_viewport(c)
          self.assertEqual(len(self.module_requests(since)), 1)
          self.shot(c, f'agent-menu-{width}-{theme}')
          # Arrows move through the items; Escape closes and returns focus to the agent's row.
          self.board_key(c, 'ArrowDown', 40)
          self.assertEqual(c.eval("document.activeElement.dataset.act"), 'agent-memory')
          self.board_key(c, 'Escape', 27)
          c.wait_for(f"{MENU_CLOSED} && document.activeElement === document.querySelector({json.dumps(self.row('dario'))})", timeout=3)
          if not phone:
            # Shift+F10 on the focused row: the keyboard path places the menu by the row (left + 24, top + 24).
            c.eval(f"document.querySelector({json.dumps(self.row('gem'))}).focus()")
            self.board_key(c, 'F10', 121, SHIFT)
            c.wait_for(MENU_OPEN + " && S.agentMenu.agent.handle === 'gem'", timeout=3)
            self.assertTrue(c.eval(f"""(() => {{
              const r = document.querySelector({json.dumps(self.row('gem'))}).getBoundingClientRect();
              const m = document.getElementById('agent-menu').getBoundingClientRect();
              return Math.abs(m.left - Math.min(r.left + 24, innerWidth - m.width - 8)) < 1.5
                && Math.abs(m.top - Math.min(r.top + 24, innerHeight - m.height - 8)) < 1.5;
            }})()"""))
            self.board_key(c, 'Escape', 27)
            c.wait_for(MENU_CLOSED, timeout=3)
            # An avatar inside the open DM: the document-level handler with an anchor; Message is left out there.
            c.eval("__qa.open('Dario')")
            avatar = f'#messages [data-agent-avatar-id="{self.board.ids["dario"]}"]'
            c.wait_for(f"!!document.querySelector({json.dumps(avatar)})", timeout=5)
            self.board_click(c, avatar, button='right')
            c.wait_for(MENU_OPEN, timeout=3)
            self.assertNotIn('Message Dario', c.eval(LABELS))
            self.board_key(c, 'Escape', 27)
            c.wait_for(MENU_CLOSED, timeout=3)
          # An action still works: Message from the Agents list opens the DM and closes the menu.
          if phone:
            self.agents_tab(c)
          self.open_menu(c, 'kimi', phone)
          self.assertEqual(c.eval("S.agentMenu.agent.handle"), 'kimi')
          self.board_click(c, '#agent-menu [data-act="message"]')
          c.wait_for(f"{MENU_CLOSED} && S.conv && (S.conv.pendingTo?.id === {self.board.ids['kimi']}"
                     f" || (S.conv.members || []).some((m) => m.id === {self.board.ids['kimi']}))", timeout=5)
          self.assertEqual(len(self.module_requests(since)), 1)

  def test_a_pending_open_is_dropped_by_a_close_a_newer_open_or_a_removed_anchor(self):
    # A pointerdown elsewhere while the module loads: no menu once it arrives.
    c, since = self.page(1440, 900)
    hold = self.proxy.qa.hold_next(MODULE)
    self.board_click(c, self.row('dario'), button='right')
    self.wait_held(since)
    self.assertTrue(c.eval(MENU_CLOSED))
    self.board_click(c, '#agents-title')
    hold.set()
    c.wait_for("!!window.LyraAgentMenu", timeout=5)
    time.sleep(0.3)
    self.assertTrue(c.eval(MENU_CLOSED))
    self.assertIsNone(c.eval("S.agentMenu"))

    # Two opens before the module arrives: only the newer one shows.
    c, since = self.page(1440, 900)
    hold = self.proxy.qa.hold_next(MODULE)
    self.board_click(c, self.row('dario'), button='right')
    self.wait_held(since)
    self.board_click(c, self.row('gem'), button='right')
    hold.set()
    c.wait_for(MENU_OPEN, timeout=5)
    self.assertEqual(c.eval("S.agentMenu.agent.handle"), 'gem')
    self.assertIn('Message Gem', c.eval(LABELS))
    self.assertEqual(len(self.module_requests(since)), 1)

    # The roster re-renders the right-clicked row before the module arrives (a check-in does that): the menu still
    # opens where the click was, and Escape finds the agent's new row.
    c, since = self.page(1440, 900)
    hold = self.proxy.qa.hold_next(MODULE)
    x, y = self.board_point(c, self.row('dario'))
    self.board_click(c, self.row('dario'), button='right')
    self.wait_held(since)
    c.eval(f"window.__old = document.querySelector({json.dumps(self.row('dario'))}); window.__old.remove(); renderAgents()")
    c.wait_for(f"!!document.querySelector({json.dumps(self.row('dario'))}) && !window.__old.isConnected", timeout=3)
    hold.set()
    c.wait_for(MENU_OPEN + " && S.agentMenu.agent.handle === 'dario'", timeout=5)
    box = c.eval("(() => { const r = document.getElementById('agent-menu').getBoundingClientRect(); return [r.left, r.top]; })()")
    self.assertLess(abs(box[0] - x) + abs(box[1] - y), 2, (box, x, y))
    self.board_key(c, 'Escape', 27)
    c.wait_for(f"{MENU_CLOSED} && document.activeElement === document.querySelector({json.dumps(self.row('dario'))})", timeout=3)

    # An anchored open (an avatar in the thread) whose avatar leaves the page before the module arrives: no menu.
    c, since = self.page(1440, 900)
    c.eval("__qa.open('Dario')")
    avatar = f'#messages [data-agent-avatar-id="{self.board.ids["dario"]}"]'
    c.wait_for(f"!!document.querySelector({json.dumps(avatar)})", timeout=5)
    hold = self.proxy.qa.hold_next(MODULE)
    self.board_click(c, avatar, button='right')
    self.wait_held(since)
    c.eval(f"document.querySelectorAll({json.dumps(avatar)}).forEach((n) => n.remove())")
    hold.set()
    c.wait_for("!!window.LyraAgentMenu", timeout=5)
    time.sleep(0.3)
    self.assertTrue(c.eval(MENU_CLOSED))

  def test_a_failed_load_says_so_and_the_next_try_works(self):
    c, since = self.page(1440, 900)
    self.proxy.qa.fail_held(MODULE, 503).set()
    self.board_click(c, self.row('dario'), button='right')
    c.wait_for("[...document.querySelectorAll('#toasts .toast.is-bad')].some((t) => t.textContent.includes(\"Couldn't load the agent menu.\"))",
               timeout=8)
    self.assertTrue(c.eval(MENU_CLOSED))
    self.board_click(c, self.row('dario'), button='right')
    c.wait_for(MENU_OPEN + " && S.agentMenu.agent.handle === 'dario'", timeout=8)

  def test_a_guest_never_loads_the_agent_menu(self):
    guests = self.board.seed_guests()
    self.assertIn('alice', guests['people'])
    guest_proxy = QAProxy(self.board, browser_auth=True)          # no Owner cookie: the real sign-in page
    self.addCleanup(guest_proxy.close)
    since = len(guest_proxy.qa.log)
    c = self.guest_browser(guest_proxy.base, 1440, 900, 'light')
    self.board_signin(c, 'alice')
    prevented = c.eval("""(() => {
      const ev = new MouseEvent('contextmenu', { bubbles: true, cancelable: true, clientX: 50, clientY: 50 });
      openAgentMenu(ev, { id: 1, display_name: 'Anyone' }, document.body);
      return ev.defaultPrevented;
    })()""")
    time.sleep(0.4)
    self.assertFalse(prevented)                      # the browser's own menu stays
    self.assertTrue(c.eval("document.body.dataset.role === 'guest' && !document.querySelector('#agent-menu:not([hidden])')"))
    self.assertTrue(c.eval("typeof window.LyraAgentMenu === 'undefined'"))
    self.assertEqual([e for e in guest_proxy.qa.log[since:] if e['path'] == MODULE], [])



KEY_A, KEY_B = 'a' * 32, 'b' * 32
SPEND_FETCH = ('/api/v1/billing/', '/api/v1/admin/connectors', '/static/spend.js', '/static/senate.js')


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task264SpendE2E(unittest.TestCase):
  board_click = board_e2e.WiredBoardTests.board_click
  board_key = staticmethod(board_e2e.WiredBoardTests.board_key)
  guest_browser = board_e2e.WiredBoardTests.guest_browser
  board_signin = board_e2e.WiredBoardTests.board_signin
  shot = Task264AgentMenuE2E.shot

  @classmethod
  def setUpClass(cls):
    if not find_chrome():
      raise RuntimeError(CHROME_REQUIRED)

  def setUp(self):
    from unittest import mock
    from lyra_server import billing
    b = self.board = SeededBoard()
    self.addCleanup(b.close)
    self.proxy = QAProxy(b)
    self.addCleanup(self.proxy.close)
    real = billing.legatus_manifest()
    # Protocol 2 is the floor here, so a protocol-1 host is below it; the target tree is current.
    patch = mock.patch.object(billing, 'legatus_manifest', return_value={**real, 'min_protocol': 2})
    patch.start()
    self.addCleanup(patch.stop)
    old_tree = next(t for t, i in real['known'].items() if i['epoch'] < real['legatus_epoch'])
    current = {'tag': real['target_tag'], 'legatus_tree': real['legatus_tree'], 'protocol': 2}
    seats = [   # handle, name, provider, runtime, api key, connector_release, capabilities
      ('atlas', 'Atlas', 'anthropic', 'claude', KEY_A, current, {'usage_ledger': True}),
      ('sol', 'Sol', 'anthropic', 'claude', KEY_A, None, {'usage_ledger': True}),
      ('lumen', 'Lumen', 'openai', 'codex', KEY_B, {'tag': 'live-20261209-248', 'legatus_tree': old_tree, 'protocol': 2}, {}),
      ('bare', 'Bare', 'openai', 'codex', None, current, {}),
      ('orion', 'Orion', 'google', 'acp', None, {'tag': 'live-20261128-212', 'legatus_tree': old_tree, 'protocol': 1}, {}),
    ]
    for handle, name, provider, runtime, key, release, caps in seats:
      inv = b.owner.call('POST', '/api/v1/admin/invites', {'display_name': name, 'handle': handle})
      a = Http(b.base)
      j = a.call('POST', '/api/v1/join', {
        'invite_code': inv['code'], 'client_key': f'qa-{handle}-client-key-0123', 'handle': handle, 'host': 'studio',
        'provider': provider, 'runtime': runtime, 'connector': 'legatus', 'address': f'{provider}://studio/{handle}',
        'modes': ['queue', 'jump'], 'capabilities': {'images': True}})
      a.token, a.pid, a.handle = j['token'], j['principal']['id'], handle
      b.agents[handle], b.ids[handle] = a, a.pid
      body = {'instance_id': f'qa-{handle}', 'modes': ['queue', 'jump'], 'connector': 'legatus', 'runtime': runtime,
              'capabilities': {'images': True, **caps}, 'status': {'model': 'Sonnet 5.5', 'busy': False}, 'host_metrics': {}}
      if provider != 'google':
        body['billing_mode'] = 'api'
      if key:
        body['api_account'] = {'provider': provider, 'key': key}
      if release:
        body['connector_release'] = release
      a.call('POST', '/api/v1/checkin', body)
    now = time.time()
    row = lambda turn, model, **kw: {'turn_id': turn, 'line_no': 0, 'model': model, 'finished_at': now - 120, **kw}
    b.agents['atlas'].call('POST', '/api/v1/usage/turns', {'rows': [
      row('a1', 'claude-sonnet-5-5', input_tokens=1_000_000, cache_read_tokens=1_000_000, output_tokens=50_000)]})
    b.agents['sol'].call('POST', '/api/v1/usage/turns', {'rows': [row('s1', 'claude-haiku-5-5', input_tokens=200_000, output_tokens=10_000)]})
    b.agents['lumen'].call('POST', '/api/v1/usage/turns', {'rows': [row('l1', 'gpt-5.6-preview', input_tokens=900_000, output_tokens=40_000)]})
    pools = {p['label']: p['id'] for p in b.owner.call('GET', '/api/v1/board')['pools'] if p.get('pool_kind') == 'api'}
    self.pa, self.pb = pools['Anthropic API'], pools['OpenAI API']
    month = b.owner.call('GET', f'/api/v1/billing/usage?period=month&pool={self.pa}')['pools'][0]['month']
    self.cap = round(month['spend_nusd'] / 0.9 / 1e9, 2)           # about 90% used: the amber "near" state
    b.owner.call('PATCH', f'/api/v1/billing/pools/{self.pa}', {'monthly_cap_usd': self.cap})

  # --- helpers ----------------------------------------------------------------------------------------------------

  def page(self, width, height, theme='light', proxy=None):
    c = Chrome().open_page(width, height, mobile=width < 960)
    self.addCleanup(c.close)
    c.send('Emulation.setEmulatedMedia', {'features': [{'name': 'prefers-color-scheme', 'value': theme}]})
    since = len((proxy or self.proxy).qa.log)
    c.navigate((proxy or self.proxy).base + '/')
    c.wait_for("document.querySelectorAll('#roster .agent').length >= 5", timeout=15)
    return c, since

  def by_provider(self, c, width):
    if width < 960:
      self.board_click(c, '.tab[data-tab="agents"]')
      c.wait_for("currentTab() === 'agents'", timeout=5)
    c.eval("document.querySelector('.seg-btn[data-group=\"provider\"]').click()")
    c.wait_for(f"!!document.querySelector('.pool-card[data-pool-id=\"{self.pa}\"] .spend')", timeout=8)

  def fetched(self, since, proxy=None):
    return [e['path'] + ('?' + e['query'] if e['query'] else '') for e in (proxy or self.proxy).qa.log[since:]
            if e['path'].startswith(SPEND_FETCH)]

  def details(self, c, handle):
    pid = self.board.ids[handle]
    c.eval(f"openRosterAgent({pid})")
    c.wait_for(f"!!document.querySelector('.agent[data-agent-id=\"{pid}\"] .agent-details')", timeout=5)
    return c.eval(f"""(() => {{
      const d = document.querySelector('.agent[data-agent-id="{pid}"] .agent-details .kv'), out = {{}};
      d.querySelectorAll('dt').forEach((dt) => {{ out[dt.textContent] = dt.nextElementSibling.textContent; }});
      const pill = [...d.querySelectorAll('dt')].find((dt) => dt.textContent === 'Legatus')?.nextElementSibling.querySelector('.pill');
      out.pill = pill ? pill.className : null;
      out.billingLink = !!d.querySelector('button[data-act="spend"]');
      return out;
    }})()""")

  def open_sheet(self, c, selector):
    self.board_click(c, selector)
    c.wait_for("document.getElementById('spend-dialog')?.open && !!document.querySelector('#spend-dialog .sp-tiles')", timeout=10)

  def sheet(self, c):
    return c.eval("""(() => {
      const d = document.getElementById('spend-dialog');
      return { title: d.querySelector('#spend-title').textContent, tab: d.querySelector('.sp-tab.is-active').textContent,
        tabs: [...d.querySelectorAll('.sp-tab')].map((t) => t.textContent),
        tiles: [...d.querySelectorAll('.sp-body > .sp-tiles .sp-tile b')].map((b) => b.textContent),
        sections: [...d.querySelectorAll('.sp-sec > h3')].map((h) => h.firstChild.textContent),
        seats: [...d.querySelectorAll('.sp-sec')].find((s) => s.querySelector('h3').textContent === 'Seats')
          .querySelectorAll('.sp-who b').length,
        text: d.textContent, inView: (() => { const r = d.getBoundingClientRect(); return r.left >= 0 && r.right <= innerWidth + 1; })() };
    })()""")

  # --- tests ------------------------------------------------------------------------------------------------------

  def test_api_pool_cards_cap_bar_billing_and_legatus_rows(self):
    for width, height in ((1440, 900), (390, 844)):
      for theme in ('light', 'dark'):
        with self.subTest(width=width, theme=theme):
          c, since = self.page(width, height, theme)
          self.by_provider(c, width)
          card = c.eval(f"""(() => {{
            const card = document.querySelector('.pool-card[data-pool-id="{self.pa}"]'), cap = card.querySelector('.cap-bar');
            return {{ spend: card.querySelector('.spend').firstChild.textContent, chip: card.querySelector('.spend .rail-sub').textContent,
                     fill: cap.querySelector('.fill').className, tip: cap.dataset.tip, val: cap.querySelector('.qbar-val').textContent,
                     popup: card.getAttribute('aria-haspopup'), expanded: card.getAttribute('aria-expanded'),
                     quota: !!card.querySelector('.quota-bars'), fits: card.scrollWidth <= card.clientWidth + 1 }};
          }})()""")
          self.assertRegex(card['spend'], r'^Today ~US\$\d+\.\d\d · \d[\d.]*[KM]? tok$')     # Task #281: US$ everywhere
          self.assertRegex(card['chip'], r'^API Est\. · \d+% cached$')
          self.assertEqual((card['fill'], card['val'], card['popup'], card['expanded'], card['quota'], card['fits']),
                           ('fill warn', '90%', 'dialog', None, False, True))
          self.assertIn(f'of US${self.cap:.2f} cap', card['tip'])
          self.assertIn('a soft cap, nothing is held', card['tip'])
          other = c.eval(f"document.querySelector('.pool-card[data-pool-id=\"{self.pb}\"] .spend').textContent")
          self.assertTrue(other.startswith('Today 940K tok · unpriced'), other)
          self.assertFalse(c.eval(f"!!document.querySelector('.pool-card[data-pool-id=\"{self.pb}\"] .cap-bar')"))
          self.shot(c, f'd-pools-{width}-{theme}')
          atlas = self.details(c, 'atlas')
          self.assertTrue(atlas['Billing'].startswith('Anthropic API · Today ~US$'), atlas)
          self.assertTrue(atlas['billingLink'])
          self.assertNotIn('Pool', atlas)
          self.assertTrue(atlas['Legatus'].endswith('Current'), atlas)
          self.assertEqual(atlas['pill'], 'pill ok')
          self.shot(c, f'd-details-{width}-{theme}')
          sol = self.details(c, 'sol')
          self.assertEqual((sol['Legatus'], sol['pill']), ('Version not reported Update available', 'pill warn'))
          self.assertEqual(self.details(c, 'bare')['Billing'], 'API · No telemetry')
          lumen = self.details(c, 'lumen')
          self.assertEqual((lumen['Legatus'], lumen['pill']), ('live-20261209-248 Update available', 'pill warn'))
          orion = self.details(c, 'orion')
          self.assertEqual((orion['Legatus'], orion['pill']), ('live-20261128-212 Update required', 'pill bad'))
          # Only the seat below the floor gets the collapsed card's red pill.
          pills = c.eval("""[...document.querySelectorAll('#roster .agent')].filter((a) =>
            [...a.querySelectorAll('.agent-line2 .pill.bad')].some((p) => p.textContent === 'Update Legatus')).map((a) => +a.dataset.agentId)""")
          self.assertEqual(pills, [self.board.ids['orion']])
          # Nothing billing-related is fetched until the Owner opens it.
          self.assertEqual(self.fetched(since), [])

  def test_spend_sheet_loads_lazily_with_its_controls(self):
    c, since = self.page(1440, 900)
    self.by_provider(c, 1440)
    self.assertEqual(self.fetched(since), [])
    self.assertTrue(c.eval("typeof window.LyraSpend === 'undefined'"))
    self.open_sheet(c, f'.pool-card[data-pool-id="{self.pa}"]')
    got = self.sheet(c)
    self.assertEqual((got['title'], got['tab']), ('Anthropic API', 'Today'))
    self.assertEqual(got['tabs'], ['Today', '7 days', '30 days', 'Month', 'Task'])
    self.assertRegex(got['tiles'][0], r'^~US\$\d+\.\d\d$')
    self.assertEqual(got['seats'], 2)
    self.assertEqual(got['sections'], ['Seats', 'Models', 'Tokens', 'Pool currency', 'Pricing', 'Monthly cap', 'Adjustments',
                                       'Reconciliation', 'Board time zone'])
    self.assertIn('bundled catalog', got['text'])
    self.assertIn('Near the cap. A soft warning only: nothing is held.', got['text'])
    paths = self.fetched(since)
    self.assertIn('/static/spend.js', [p.split('?')[0] for p in paths])
    self.assertIn(f'/api/v1/billing/usage?period=today&pool={self.pa}', paths)
    self.shot(c, 'd-sheet-1440-light')
    # Arrow keys move between the periods; each period is its own request.
    c.eval("document.querySelector('#spend-dialog .sp-tab.is-active').focus()")
    self.board_key(c, 'ArrowRight', 39)
    c.wait_for("document.querySelector('#spend-dialog .sp-tab.is-active')?.textContent === '7 days' && "
               "!!document.querySelector('#spend-dialog .sp-tiles')", timeout=6)
    self.assertTrue(c.eval("document.activeElement.classList.contains('sp-tab')"))
    self.assertIn(f'/api/v1/billing/usage?period=7d&pool={self.pa}', self.fetched(since))
    # Task: a number first, then that task's turns.
    self.board_click(c, '#spend-dialog .sp-tab[data-period="task"]')
    c.wait_for("document.querySelector('#spend-dialog .sp-body')?.textContent.includes('Enter a task number')", timeout=5)
    c.eval("document.querySelector('#spend-dialog .sp-task input').value = '1'")
    self.board_click(c, '#spend-dialog .sp-task button[type="submit"]')
    c.wait_for(f"!!document.querySelector('#spend-dialog .sp-tiles')", timeout=6)
    self.assertIn(f'/api/v1/billing/usage?period=task&pool={self.pa}&task=1', self.fetched(since))
    self.board_click(c, '#spend-dialog .sp-tab[data-period="today"]')
    c.wait_for("!!document.querySelector('#spend-dialog .sp-tiles') && document.querySelector('#spend-dialog .sp-tab.is-active').textContent === 'Today'", timeout=6)
    # The cap editor: a lower cap puts the pool over it, on the sheet and then on the card (soft only).
    cap_form = "[...document.querySelectorAll('#spend-dialog .sp-sec')].find((s) => s.querySelector('h3').textContent === 'Monthly cap')"
    c.eval(f"{cap_form}.querySelector('input').value = '0.01'")
    self.board_click(c, '#spend-dialog .sp-sec:nth-of-type(6) .sp-task button[type="submit"]')
    c.wait_for("document.querySelector('#spend-dialog')?.textContent.includes('Over the cap.')", timeout=6)
    c.wait_for(f"document.querySelector('.pool-card[data-pool-id=\"{self.pa}\"] .cap-bar .fill')?.className === 'fill bad'", timeout=8)
    self.assertIsNone(self.board.app.db.one('SELECT hold_since FROM principals WHERE id=?', (self.board.ids['atlas'],))[0])
    # Reconcile an official bill.
    self.board_click(c, '#spend-dialog .sp-sec:nth-of-type(8) .sp-actions > button')
    c.eval("document.querySelector('#spend-dialog .sp-sec:nth-of-type(8) input[name=\"official\"]').value = '10'")
    self.board_click(c, '#spend-dialog .sp-sec:nth-of-type(8) .sp-form button[type="submit"]')
    c.wait_for("document.querySelector('#spend-dialog')?.textContent.includes('Official billUS$10.00')", timeout=6)
    self.assertTrue(c.eval("!!document.querySelector('#spend-dialog .sp-sec h3 .pill.ok')"))
    # The board time zone.
    c.eval("const s = document.querySelector('#spend-dialog select[name=\"tz\"]'); s.value = 'Asia/Kuala_Lumpur';")
    self.board_click(c, '#spend-dialog .sp-sec:nth-of-type(9) button[type="submit"]')
    c.wait_for("document.querySelector('#spend-dialog')?.textContent.includes('Since midnight, Asia/Kuala_Lumpur')", timeout=6)
    self.assertEqual(self.board.owner.call('GET', '/api/v1/billing/settings')['timezone'], 'Asia/Kuala_Lumpur')
    # Escape closes it and focus returns to the card.
    self.board_key(c, 'Escape', 27)
    c.wait_for(f"!document.getElementById('spend-dialog').open && document.activeElement?.dataset.poolId === '{self.pa}'", timeout=5)

  def test_price_override_prices_and_revoke_from_the_sheet(self):
    c, since = self.page(1440, 900)
    self.by_provider(c, 1440)
    self.open_sheet(c, f'.pool-card[data-pool-id="{self.pb}"]')
    self.assertEqual(self.sheet(c)['tiles'][0], 'unpriced')
    self.board_click(c, '#spend-dialog .sp-sec:nth-of-type(5) .sp-actions > button')
    self.assertEqual(c.eval("document.querySelector('#spend-dialog input[name=\"model\"]').value"), 'gpt-5.6-preview')
    self.assertEqual(c.eval("document.querySelector('#spend-dialog input[name=\"provider\"]').value"), 'openai')
    c.eval("""const f = document.querySelector('#spend-dialog .sp-sec:nth-of-type(5) .sp-form');
      f.elements.input.value = '1'; f.elements.output.value = '4'; f.elements.note.value = 'Preview list price';""")
    self.board_click(c, '#spend-dialog .sp-sec:nth-of-type(5) .sp-form button[type="submit"]')
    c.wait_for("document.querySelector('#spend-dialog .sp-body > .sp-tiles .sp-tile b')?.textContent === '~US$1.06'", timeout=6)
    self.assertIn('rate card', self.sheet(c)['text'])
    self.board_click(c, '#spend-dialog .sp-overrides button')
    c.wait_for("!!document.querySelector('#spend-dialog .sp-overrides .pill')", timeout=6)
    self.assertEqual(c.eval("document.querySelector('#spend-dialog .sp-overrides .pill').textContent"), 'Revoked')
    self.shot(c, 'd-sheet-override-1440-light')

  def test_sheet_from_agent_details_on_the_phone(self):
    for theme in ('light', 'dark'):
      with self.subTest(theme=theme):
        c, since = self.page(390, 844, theme)
        self.by_provider(c, 390)
        self.details(c, 'sol')
        self.open_sheet(c, f'.agent[data-agent-id="{self.board.ids["sol"]}"] button[data-act="spend"]')
        got = self.sheet(c)
        self.assertEqual(got['title'], 'Anthropic API')
        self.assertTrue(got['inView'])
        self.assertTrue(c.eval("document.querySelector('#spend-dialog .sp-row.is-focus b')?.textContent === 'Sol'"))
        self.assertEqual(c.eval("Math.round(document.getElementById('spend-dialog').getBoundingClientRect().width)"), 390)
        self.shot(c, f'd-sheet-390-{theme}')

  def test_senate_connectors_and_api_spend(self):
    for width, height, theme in ((1440, 900, 'light'), (1440, 900, 'dark'), (390, 844, 'light')):
      with self.subTest(width=width, theme=theme):
        c, since = self.page(width, height, theme)
        self.board_click(c, '.tab[data-tab="senate"]')
        c.wait_for("!!document.querySelector('#connectors .conn-row') && !!document.querySelector('#api-spend .spend-row .spend-cell b')"
                   " && !document.querySelector('#api-spend')?.textContent.includes('…')", timeout=12)
        got = c.eval("""(() => ({
          nav: [...document.querySelectorAll('#gov-nav-list .gov-link')].map((a) => a.textContent),
          hosts: [...document.querySelectorAll('#connectors .conn-row')].map((r) => [r.dataset.state, r.querySelector('.pill').textContent]),
          note: document.querySelector('#connectors .conn-note')?.textContent || '',
          cmd: document.querySelector('#connectors .conn-cmd code')?.textContent || '',
          pools: [...document.querySelectorAll('#api-spend .spend-row')].map((r) => [r.querySelector('.grow b').textContent,
            [...r.querySelectorAll('.spend-cell small.muted')].map((s) => s.textContent), r.querySelector('.pill')?.textContent || null,
            [...r.querySelectorAll('.spend-cell .spend-gap')].map((s) => s.textContent)]),
        }))()""")
        self.assertLess(got['nav'].index('Connectors'), got['nav'].index('Account pools'))
        self.assertEqual(got['nav'][got['nav'].index('Connectors') + 1], 'Lyra Server Storage')
        self.assertEqual(got['nav'][got['nav'].index('API spend') + 1], 'Account pools')
        self.assertEqual(got['hosts'], [['floor', 'Update required']])         # one host; its worst seat decides
        self.assertIn('Version not reported', got['note'])
        self.assertRegex(got['cmd'], r'^legatus upgrade --from <checkout> --tag live-\S+ --tree [0-9a-f]+$')
        self.assertNotIn('/Users/', c.eval("document.getElementById('connectors').textContent"))
        # Task #281: an unpriced turn is named under every total it leaves out.
        self.assertEqual(sorted(got['pools']), [['Anthropic API', ['Today', '7 days', '30 days', 'Month'], 'Near cap', []],
                                                ['OpenAI API', ['Today', '7 days', '30 days', 'Month'], 'Unpriced model',
                                                 ['1 unpriced'] * 4]])
        c.eval("LyraSenate.goToSection('connectors-title')")
        c.eval("new Promise((r) => setTimeout(r, 400))")
        self.shot(c, f'd-senate-{width}-{theme}')
        c.eval("LyraSenate.goToSection('api-spend-title', {focus: false})")
        c.wait_for(f"!!document.querySelector('#api-spend .spend-row[data-pool-id=\"{self.pb}\"] button')?.getClientRects().length", timeout=5)
        self.board_click(c, f'#api-spend .spend-row[data-pool-id="{self.pb}"] button')
        c.wait_for("document.getElementById('spend-dialog')?.open && document.querySelector('#spend-title')?.textContent === 'OpenAI API'", timeout=8)

  def test_a_guest_sees_no_spend_and_fetches_nothing(self):
    inv = self.board.owner.call('POST', '/api/v1/admin/guests/invites', {'label': 'Spend guest'})
    Http(self.board.base).call('POST', '/api/v1/auth/guest/signup', {'code': inv['code'], 'username': 'spendguest', 'password': PASSWORD})
    guest_proxy = QAProxy(self.board, browser_auth=True)
    self.addCleanup(guest_proxy.close)
    since = len(guest_proxy.qa.log)
    c = self.guest_browser(guest_proxy.base, 1440, 900, 'light')
    self.board_signin(c, 'spendguest')
    time.sleep(0.5)
    self.assertEqual(c.eval("""JSON.stringify(S.board).match(/"(spend|month|legatus|cap_usd)"/g)"""), None)
    self.assertEqual(c.eval("document.querySelectorAll('.spend, .cap-bar, [data-act=\"spend\"], #spend-dialog, #connectors, #api-spend').length"), 0)
    self.assertEqual(c.eval("typeof window.LyraSpend"), 'undefined')
    c.eval("openSpend({ pool: 1 }, null).catch(() => {})")      # even a direct call opens nothing for a guest
    time.sleep(0.6)
    self.assertFalse(c.eval("!!document.getElementById('spend-dialog')?.open"))
    self.assertEqual(self.fetched(since, guest_proxy), [])


if __name__ == '__main__':
  unittest.main()


H = 3600.0


def _reset(sec):
  """An ISO reset time `sec` seconds from now (as Legatus reports it)."""
  return time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(time.time() + sec))


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task264PaceE2E(unittest.TestCase):
  board_click = board_e2e.WiredBoardTests.board_click
  guest_browser = board_e2e.WiredBoardTests.guest_browser
  board_signin = board_e2e.WiredBoardTests.board_signin

  @classmethod
  def setUpClass(cls):
    if not find_chrome():
      raise RuntimeError(CHROME_REQUIRED)

  def setUp(self):
    b = self.board = SeededBoard()
    self.addCleanup(b.close)
    self.proxy = QAProxy(b)
    self.addCleanup(self.proxy.close)
    self.pools = {
      'ultra': b.seed_pool('google', 'Google AI Ultra'),
      'pro': b.seed_pool('google', 'Google AI Pro'),
      'max': b.seed_pool('anthropic', 'Claude Max', subscription='Max'),
      'gpt': b.seed_pool('openai', 'ChatGPT Pro', subscription='Pro'),
      'kimi': b.seed_pool('moonshot', 'Kimi Coding'),
    }
    seats = [
      ('nova', 'Nova', 'google', 'acp', 'ultra', 'Gemini 3.1 Pro', 'high'),
      ('vega', 'Vega', 'google', 'acp', 'ultra', 'Claude Opus 4.6 (Thinking)', None),
      ('orion', 'Orion', 'google', 'acp', 'pro', 'Gemini 3 Flash', 'medium'),
      ('juno', 'Juno', 'anthropic', 'claude', 'max', 'Opus 5.5', 'high'),
      ('rhea', 'Rhea', 'openai', 'codex', 'gpt', 'GPT-5.5-Codex', 'xhigh'),
      ('kai', 'Kai', 'moonshot', 'acp', 'kimi', 'Kimi K3', 'high'),
      ('atlas', 'Atlas', 'anthropic', 'claude', None, 'Sonnet 5.5', 'high'),
    ]
    for handle, name, provider, runtime, pool, model, effort in seats:
      inv = b.owner.call('POST', '/api/v1/admin/invites', {'display_name': name, 'handle': handle})
      a = Http(b.base)
      j = a.call('POST', '/api/v1/join', {
        'invite_code': inv['code'], 'client_key': f'qa-{handle}-client-key-0123', 'handle': handle, 'host': 'studio',
        'provider': provider, 'runtime': runtime, 'connector': 'legatus', 'address': f'{provider}://studio/{handle}',
        'modes': ['queue', 'jump'], 'capabilities': {'images': True}})
      a.token, a.pid, a.handle = j['token'], j['principal']['id'], handle
      b.agents[handle], b.ids[handle] = a, a.pid
      if pool:
        with b.app.db.tx() as c:
          c.execute('UPDATE principals SET pool_id=?, pool_since=COALESCE(admitted_at, created_at) WHERE id=?', (self.pools[pool], a.pid))
      status = {'model': model, 'busy': False, 'context_pct': 30}
      if effort:
        status['effort'] = effort
      b.checkin(handle, status=status)
    usage = {
      # Gemini Week: 24% left with 28 h of 168 h to run (17%) is green; 5 h: 48% with 3 h 20 min of 5 h (67%) is amber;
      # Claude/GPT Week 7% is red; Claude/GPT 5 h has no reset, so no pace.
      'nova': [{'name': 'Gemini Weekly', 'group': 'Gemini', 'remaining_pct': 24, 'used_pct': 76, 'resets_at': _reset(28 * H)},
               {'name': 'Gemini 5-hour', 'group': 'Gemini', 'remaining_pct': 48, 'used_pct': 52, 'resets_at': _reset(10 / 3 * H)},
               {'name': 'Claude/GPT Weekly', 'group': 'Claude/GPT', 'remaining_pct': 7, 'used_pct': 93, 'resets_at': _reset(52 * H)},
               {'name': 'Claude/GPT 5-hour', 'group': 'Claude/GPT', 'remaining_pct': 100, 'used_pct': 0}],
      'orion': [{'name': 'Gemini Weekly', 'remaining_pct': 68, 'used_pct': 32, 'resets_at': _reset(72 * H)}],
      # Claude Max: the 5 h reset has passed (old 30% line, no tick); Week 65% left with 71% to run is amber.
      'juno': [{'name': '5-hour window', 'used_pct': 78, 'resets_at': _reset(-120)},
               {'name': 'Weekly window', 'used_pct': 35, 'resets_at': _reset(120 * H)}],
      # ChatGPT Pro goes stale below: 19% left would be green against 20% to run, but stale keeps the old amber.
      'rhea': [{'name': '5-hour window', 'used_pct': 81, 'resets_at': _reset(1 * H)}],
      # Kimi's Daily window (as Grok's): 30% left with 6 h of 24 h (25%) is green.
      'kai': [{'name': 'Daily window', 'used_pct': 70, 'resets_at': _reset(6 * H)}],
    }
    pool_of = {'nova': 'ultra', 'orion': 'pro', 'juno': 'max', 'rhea': 'gpt', 'kai': 'kimi'}
    for handle, metrics in usage.items():
      b.owner.call('PATCH', f"/api/v1/admin/pools/{self.pools[pool_of[handle]]}", {'reporter_principal_id': b.ids[handle]})
      live = b.live[handle]
      b.checkin(handle, status=live['status'], usage={'metrics': metrics})
    b.live.pop('rhea')                               # no more reports from ChatGPT Pro's reporter
    with b.app.db.tx() as c:
      c.execute('UPDATE pools SET reported_at=? WHERE id=?', (time.time() - 3600, self.pools['gpt']))

  # --- helpers ----------------------------------------------------------------------------------------------------

  def page(self, width, height, theme):
    c = Chrome().open_page(width, height, mobile=width < 960)
    self.addCleanup(c.close)
    c.send('Emulation.setEmulatedMedia', {'features': [{'name': 'prefers-color-scheme', 'value': theme}]})
    c.navigate(self.proxy.base + '/')
    c.wait_for("document.querySelectorAll('#roster .agent').length >= 7", timeout=15)
    if width < 960:
      self.board_click(c, '.tab[data-tab="agents"]')
      c.wait_for("currentTab() === 'agents'", timeout=5)
    c.eval("document.querySelector('.seg-btn[data-group=\"provider\"]').click()")
    c.wait_for("document.querySelectorAll('.pool-card').length === 5 && document.querySelectorAll('.qbar').length >= 7", timeout=8)
    return c

  def bar(self, c, pool, window, group=None):
    sel = f'.pool-card[data-pool-id="{self.pools[pool]}"] .qbar[data-window="{window}"]' + (f'[data-group="{group}"]' if group else '')
    return c.eval(f"""(() => {{
      const bar = document.querySelector({json.dumps(sel)});
      const track = bar.querySelector('.track'), tick = track.querySelector('.pace');
      const t = track.getBoundingClientRect(), p = tick && !tick.hidden ? tick.getBoundingClientRect() : null;
      return {{ fill: bar.querySelector('.fill').className, tip: bar.dataset.tip, aria: track.getAttribute('aria-label'),
               at: p && (p.left + p.width / 2 - t.left) / t.width * 100, w: p && p.width, h: p && p.height, th: t.height,
               halo: tick ? getComputedStyle(tick).boxShadow : null, overflow: getComputedStyle(track).overflow }};
    }})()""")

  def assert_tick(self, got, pct, cls):
    self.assertEqual(got['fill'], 'fill ' + cls, got)
    self.assertIsNotNone(got['at'], got)
    self.assertAlmostEqual(got['at'], pct, delta=2.5, msg=got)
    # Task #362: a 2px cutout pip, 2px over the track at each end, with a surface-coloured halo; the track does not clip it.
    self.assertEqual((got['w'], got['h']), (2, got['th'] + 4), got)
    self.assertNotIn(got['halo'], (None, '', 'none'), got)
    self.assertEqual(got['overflow'], 'visible', got)
    self.assertIn(f'{round(pct)}% of time left', got['tip'])
    self.assertIn('of time left', got['aria'])

  def assert_no_tick(self, got, cls):
    self.assertEqual(got['fill'], 'fill ' + cls, got)
    self.assertIsNone(got['at'], got)
    self.assertNotIn('of time left', got['tip'])

  # --- tests ------------------------------------------------------------------------------------------------------

  def test_pace_ticks_pool_cards_and_model_ellipsis(self):
    for width, height in ((1440, 900), (390, 844)):
      for theme in ('light', 'dark'):
        with self.subTest(width=width, theme=theme):
          c = self.page(width, height, theme)
          phone = width < 960
          # Pace: ahead of it green below 30%, behind it amber above 30%, the 10% floor red; no reset, an elapsed reset
          # or a stale pool keep the old lines with no tick.
          self.assert_tick(self.bar(c, 'ultra', 'Week', 'Gemini'), 100 * 28 / 168, 'ok')
          self.assert_tick(self.bar(c, 'ultra', '5h', 'Gemini'), 100 * (10 / 3) / 5, 'warn')
          self.assert_tick(self.bar(c, 'ultra', 'Week', 'Claude/GPT'), 100 * 52 / 168, 'bad')
          self.assert_no_tick(self.bar(c, 'ultra', '5h', 'Claude/GPT'), 'ok')
          self.assert_no_tick(self.bar(c, 'max', '5h'), 'warn')
          self.assert_tick(self.bar(c, 'max', 'Week'), 100 * 120 / 168, 'warn')
          self.assert_no_tick(self.bar(c, 'gpt', '5h'), 'warn')
          self.assert_tick(self.bar(c, 'kimi', 'Daily'), 25, 'ok')
          # Pool cards: the whole name on at most two lines, no runtime line, no raw acp; the runtime is in the tooltip.
          cards = c.eval("""[...document.querySelectorAll('.pool-card')].map((card) => {
            const n = card.querySelector('.rail-name'), lh = parseFloat(getComputedStyle(n).lineHeight);
            return { name: n.textContent, clipped: n.scrollHeight > n.clientHeight + 1 || n.scrollWidth > n.clientWidth + 1,
                     lines: Math.round(n.clientHeight / lh), text: card.textContent, tip: card.dataset.tip,
                     sub: [...card.querySelectorAll(':scope > .rail-sub')].map((s) => s.textContent),
                     grip: getComputedStyle(card.querySelector('.rail-title > .roster-grip')).display };
          })""")
          self.assertEqual(sorted(x['name'] for x in cards), ['ChatGPT Pro', 'Claude Max', 'Google AI Pro', 'Google AI Ultra', 'Kimi Coding'])
          for card in cards:
            self.assertFalse(card['clipped'], card)
            self.assertLessEqual(card['lines'], 2, card)
            self.assertNotRegex(card['text'], r'(?i)\bacp\b', card)
            self.assertEqual(card['sub'], [], card)
            self.assertEqual(card['grip'], 'none', card)
          tips = {x['name']: x['tip'] for x in cards}
          self.assertIn('Antigravity CLI', tips['Google AI Ultra'])
          self.assertIn('Kimi CLI', tips['Kimi Coding'])
          self.assertIn('Codex CLI', tips['ChatGPT Pro'])
          # The model shows (with an ellipsis when long) and never clips the name.
          rows = c.eval("""[...document.querySelectorAll('#roster .agent')].map((a) => {
            const n = a.querySelector('.agent-name'), m = a.querySelector('.agent-model');
            return { name: n.textContent, nameClipped: n.scrollWidth > n.clientWidth, model: m && m.textContent,
                     modelShown: !!m && m.getBoundingClientRect().width > 8, ellipsis: !!m && getComputedStyle(m).textOverflow === 'ellipsis' };
          })""")
          self.assertEqual(len(rows), 7)
          for row in rows:
            self.assertFalse(row['nameClipped'], row)
            self.assertTrue(row['modelShown'] and row['ellipsis'], row)
          # Expanded: no "Gemini, Gemini Weekly", and the pace text under each paced bar.
          self.board_click(c, f'.pool-card[data-pool-id="{self.pools["ultra"]}"]')
          c.wait_for(f"!!document.getElementById('pool-details-{self.pools['ultra']}')", timeout=5)
          meters = c.eval(f"""[...document.querySelectorAll('#pool-details-{self.pools['ultra']} .meter')].map((m) => ({{
            label: m.querySelector('.muted').textContent, val: m.querySelector('.val').textContent,
            aria: m.querySelector('.track').getAttribute('aria-label'), tick: !!m.querySelector('.track > .pace:not([hidden])') }}))""")
          self.assertEqual([m['label'] for m in meters], ['Gemini Weekly', 'Gemini 5\u2011hour', 'Claude/GPT Weekly', 'Claude/GPT 5\u2011hour'])
          self.assertEqual([m['tick'] for m in meters], [True, True, True, False])
          for m in meters[:3]:
            self.assertIn('of time left', m['val'])
            self.assertIn('of time left', m['aria'])
          self.assertIn('Antigravity CLI', c.eval(f"document.getElementById('pool-details-{self.pools['ultra']}').textContent"))
          self.board_click(c, f'.pool-card[data-pool-id="{self.pools["ultra"]}"]')
          # The 15-second repaint: two hours on, the 5 h window has 27% to run, so 48% left turns green and the tick moves.
          c.eval("window.__now = Date.now; Date.now = () => window.__now() + 2 * 3600e3; paintResetCountdowns()")
          self.assert_tick(self.bar(c, 'ultra', '5h', 'Gemini'), 100 * (4 / 3) / 5, 'ok')
          c.eval("Date.now = window.__now; paintResetCountdowns()")
          self.assert_tick(self.bar(c, 'ultra', '5h', 'Gemini'), 100 * (10 / 3) / 5, 'warn')
          if phone:
            # Reorder mode: the grip comes back at full touch size and goes again on Done.
            self.board_click(c, '#roster-reorder-toggle')
            c.wait_for("document.getElementById('pane-agents').classList.contains('is-reorder-mode')", timeout=8)
            grip = c.eval("(() => { const g = document.querySelector('.pool-card .rail-title > .roster-grip'); "
                          "return [getComputedStyle(g).display, g.getBoundingClientRect().width]; })()")
            self.assertNotEqual(grip[0], 'none')
            self.assertEqual(grip[1], 44)
            self.board_click(c, '#roster-reorder-toggle')
            c.wait_for("!document.getElementById('pane-agents').classList.contains('is-reorder-mode')", timeout=8)
            self.assertEqual(c.eval("getComputedStyle(document.querySelector('.pool-card .rail-title > .roster-grip')).display"), 'none')
          if SHOTS:
            Path(SHOTS).mkdir(parents=True, exist_ok=True)
            c.eval("document.getElementById('roster').scrollTop = 0")
            c.screenshot(Path(SHOTS) / f'pace-{width}-{theme}.png')

  def test_cutout_pip_card_polish_and_dimmed_dark_fills(self):
    ultra = f'.pool-card[data-pool-id="{self.pools["ultra"]}"]'
    kimi = f'.pool-card[data-pool-id="{self.pools["kimi"]}"]'
    for width, height in ((1440, 900), (390, 844)):
      for theme in ('light', 'dark'):
        with self.subTest(width=width, theme=theme):
          c = self.page(width, height, theme)
          # Dimmed fills: dark mode draws bars from --ok-fill (toward the card); light keeps --ok itself.
          fills = c.eval(f"""(() => {{
            const probe = document.createElement('span'); document.body.append(probe);
            const col = (v) => {{ probe.style.color = v; return getComputedStyle(probe).color; }};
            const out = {{ fill: getComputedStyle(document.querySelector('{kimi} .fill.ok')).backgroundColor,
                          ok: col('var(--ok)'), okFill: col('var(--ok-fill)') }};
            probe.remove(); return out;
          }})()""")
          self.assertEqual(fills['fill'], fills['okFill'], fills)
          if theme == 'dark':
            self.assertNotEqual(fills['okFill'], fills['ok'], fills)
          else:
            self.assertEqual(fills['okFill'], fills['ok'], fills)
          # Group sections: uppercase muted headers with a hairline; the low group (Claude/GPT Week 7%) carries a 2px
          # red accent, its label stays muted and its value is bold red; the multi-group card has no whole-card accent.
          sec = c.eval(f"""(() => {{
            const secs = [...document.querySelectorAll('{ultra} .qbar-section')], low = secs.find((x) => x.classList.contains('is-low'));
            const head = secs[0].querySelector('.qbar-group'), hs = getComputedStyle(head), line = getComputedStyle(head, '::after');
            const lowBar = low.querySelector('.qbar.is-low'), card = document.querySelector('{ultra}');
            return {{ n: secs.length, lowName: low.querySelector('.qbar-group').textContent, transform: hs.textTransform,
                     headColor: hs.color, lowHeadColor: getComputedStyle(low.querySelector('.qbar-group')).color,
                     hairline: line.content !== 'none' && parseFloat(line.height) === 1,
                     border: getComputedStyle(low).borderLeftWidth, label: getComputedStyle(lowBar.querySelector('.qbar-label')).color,
                     val: getComputedStyle(lowBar.querySelector('.qbar-val')).color, weight: getComputedStyle(lowBar.querySelector('.qbar-val')).fontWeight,
                     bad: (() => {{ const s = document.createElement('span'); s.style.color = 'var(--bad)'; document.body.append(s);
                                    const v = getComputedStyle(s).color; s.remove(); return v; }})(),
                     muted: getComputedStyle(secs[0].querySelector('.qbar-label')).color,
                     cardShadow: getComputedStyle(card).boxShadow }};
          }})()""")
          self.assertEqual((sec['n'], sec['lowName'], sec['transform'], sec['hairline'], sec['border']),
                           (2, 'Claude/GPT', 'uppercase', True, '2px'), sec)
          self.assertEqual(sec['lowHeadColor'], sec['headColor'], sec)
          self.assertEqual(sec['label'], sec['muted'], sec)
          self.assertEqual((sec['val'], sec['weight']), (sec['bad'], '700'), sec)
          self.assertNotIn(' 2px 0px 0px 0px inset', sec['cardShadow'], sec)
          self.assertIn(' 1px 0px 0px inset', sec['cardShadow'], sec)    # the format is what we think it is
          # Edge pips stay inside the track.
          edges = c.eval(f"""(() => {{
            const bar = document.querySelector('{kimi} .qbar'), t = bar.querySelector('.track').getBoundingClientRect(), out = [];
            for (const at of [0, 2, 98, 100]) {{
              paintPace(bar, at);
              const p = bar.querySelector('.pace').getBoundingClientRect();
              out.push([at, p.left >= t.left - 0.01 && p.right <= t.right + 0.01]);
            }}
            paintResetCountdowns(); return out;
          }})()""")
          self.assertEqual(edges, [[0, True], [2, True], [98, True], [100, True]])
          # 0% left: no red sliver, and a muted "resets in" caption the 15-second repaint keeps current.
          c.eval(f"""(() => {{
            const pool = S.board.pools.find((x) => x.id === {self.pools['kimi']}), m = pool.usage.metrics[0];
            m.used_pct = 99.6; if ('remaining_pct' in m) m.remaining_pct = 0.4; renderAgents();   // 0.4% left, shown as 0%
          }})()""")
          zero = f"{kimi} .qbar.is-zero"
          c.wait_for(f"!!document.querySelector('{zero}')", timeout=5)
          got = c.eval(f"""(() => {{ const b = document.querySelector('{zero}'), cap = b.querySelector('.qbar-reset');
            return {{ fill: b.querySelector('.fill').getBoundingClientRect().width, cap: cap && cap.textContent, shown: !!cap && !cap.hidden,
                     tip: b.dataset.tip, aria: b.querySelector('.track').getAttribute('aria-label') }}; }})()""")
          self.assertEqual(got['fill'], 0, got)
          self.assertTrue(got['shown'] and got['cap'].startswith('resets '), got)
          self.assertIn('0% left', got['tip'])
          c.eval("window.__now = Date.now; Date.now = () => window.__now() + 5 * 3600e3; paintResetCountdowns()")
          later = c.eval(f"document.querySelector('{zero} .qbar-reset').textContent")
          self.assertNotEqual(later, got['cap'])
          c.eval("Date.now = () => window.__now() + 7 * 3600e3; paintResetCountdowns()")
          self.assertTrue(c.eval(f"document.querySelector('{zero} .qbar-reset').hidden"))
          c.eval("Date.now = window.__now; paintResetCountdowns()")
          # The expanded drawer's meter is empty too.
          self.board_click(c, kimi)
          c.wait_for(f"!!document.querySelector('#pool-details-{self.pools['kimi']} .meter.is-zero')", timeout=5)
          self.assertEqual(c.eval(f"document.querySelector('#pool-details-{self.pools['kimi']} .meter.is-zero .fill')"
                                  ".getBoundingClientRect().width"), 0)
          self.board_click(c, kimi)
          self.assertEqual([e for e in c.console_problems() if 'favicon' not in e], [])

  def test_low_quota_card_accent_falls_back_when_no_low_group_is_shown(self):
    ultra = f'.pool-card[data-pool-id="{self.pools["ultra"]}"]'
    c = self.page(1440, 900, 'dark')
    def show(metrics):
      return c.eval(f"""(() => {{
        const reset = new Date(Date.now() + 30 * 3600e3).toISOString().replace(/\\.\\d+Z$/, 'Z');
        const pool = S.board.pools.find((x) => x.id === {self.pools['ultra']});
        pool.usage = Object.assign({{}}, pool.usage, {{ metrics: {json.dumps(metrics)}.map((m) => Object.assign({{ resets_at: reset }}, m)) }});
        renderAgents();
        const card = document.querySelector('{ultra}');
        return {{ low: card.classList.contains('is-low'), lowSection: !!card.querySelector('.qbar-section.is-low'),
                 accent: getComputedStyle(card).boxShadow.includes(' 2px 0px 0px 0px inset') }};   // Chrome serializes inset last
      }})()""")
    def wk(group, left):
      m = {'name': f'{group} Weekly' if group else 'Weekly window', 'remaining_pct': left, 'used_pct': 100 - left}
      if group:
        m['group'] = group
      return m
    # A low fifth group is not drawn (only four groups are): the whole card keeps its accent.
    self.assertEqual(show([wk('G1', 80), wk('G2', 80), wk('G3', 80), wk('G4', 80), wk('G5', 5)]),
                     {'low': True, 'lowSection': False, 'accent': True})
    # A low unnamed window beside two healthy groups: the same.
    self.assertEqual(show([wk('G1', 80), wk('G2', 80), wk(None, 6)]), {'low': True, 'lowSection': False, 'accent': True})
    # A visible low group carries the accent itself; the card drops its own.
    self.assertEqual(show([wk('G1', 80), wk('G2', 5)]), {'low': True, 'lowSection': True, 'accent': False})

  def test_a_guest_sees_no_pools_or_pace(self):
    inv = self.board.owner.call('POST', '/api/v1/admin/guests/invites', {'label': 'Pace guest'})
    Http(self.board.base).call('POST', '/api/v1/auth/guest/signup', {'code': inv['code'], 'username': 'paceguest', 'password': PASSWORD})
    guest_proxy = QAProxy(self.board, browser_auth=True)
    self.addCleanup(guest_proxy.close)
    c = self.guest_browser(guest_proxy.base, 1440, 900, 'light')
    self.board_signin(c, 'paceguest')
    self.assertEqual(c.eval("(S.board.pools || []).length + document.querySelectorAll('.qbar, .pool-card, .track > .pace').length"), 0)
