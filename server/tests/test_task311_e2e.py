"""Chrome E2E tests for Task #311: Guest agent-call permission switch (default OFF),
People-only composer route, people-only mention autocomplete, hidden comment target,
Owner Guest Management controls, and live SSE permission updates.
"""
import json
import os
from pathlib import Path
import sys
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent / 'js'))
from cdp import CHROME_REQUIRED, Chrome, find_chrome  # noqa: E402
from qa_board import QAProxy, SeededBoard  # noqa: E402
import test_board_e2e as board_e2e  # noqa: E402

SHOTS_DIR = os.environ.get('LYRA_TASK311_SHOTS')


def _shot(chrome, name):
  if not SHOTS_DIR:
    return
  Path(SHOTS_DIR).mkdir(parents=True, exist_ok=True)
  time.sleep(0.35)
  chrome.screenshot(str(Path(SHOTS_DIR) / f'{name}.png'))


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task311GuestAgentPermissionE2E(unittest.TestCase):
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

  def _set_compose(self, chrome, text):
    chrome.eval(
      f"(() => {{ const el = document.getElementById('compose-body'); el.value = {json.dumps(text)};"
      " el.dispatchEvent(new Event('input', {bubbles: true})); })()",
    )

  def test_owner_guest_admin_switch_pill_toast_rollback_and_persistence(self):
    alice_pid = self.fixture['people']['alice'][1]['principal_id']
    row_sel = f'#guest-admin-content [data-guest-id="{alice_pid}"]'
    sw_sel = f'{row_sel} .guest-agent-switch'
    pill_sel = f'{row_sel} .guest-agents-pill'

    for width, height, theme in ((1440, 900, 'light'), (1440, 900, 'dark'), (390, 844, 'light'), (390, 844, 'dark')):
      with self.subTest(width=width, theme=theme):
        c = self._browser(width, height, theme, '/', dpr=2 if SHOTS_DIR else 1)
        self.board_signin(c, 'owner', guest=False)
        self.board_click(c, '[data-tab="guests"]')
        c.wait_for(f"!!document.querySelector('{row_sel} .guest-row-toggle')", timeout=8)
        self.board_click(c, '#guest-admin-content .guest-invite-toggle')
        c.wait_for("!document.querySelector('#guest-admin-content .guest-invite')?.hidden", timeout=4)

        # Invite copy note present, NO switch in the invite form.
        invite_info = c.eval("""(() => ({
          lede: document.querySelector('#guest-admin-content .guest-invite .lede')?.textContent || '',
          hasInviteSwitch: !!document.querySelector('#guest-admin-content .guest-invite [role="switch"]'),
        }))()""")
        self.assertIn("Their messages don't wake agents unless you allow it on their account.", invite_info['lede'])
        self.assertFalse(invite_info['hasInviteSwitch'], invite_info)
        self.board_click(c, '#guest-admin-content .guest-invite-toggle')

        self.board_click(c, f'{row_sel} .guest-row-toggle')
        c.wait_for(f"!!document.querySelector('{sw_sel}')", timeout=8)

        # Row starts OFF by default inside expanded panel alongside API access, with only the Active pill.
        init = c.eval(f"""(() => {{
          const row = document.querySelector({json.dumps(row_sel)});
          const sw = row.querySelector('.guest-agent-switch');
          const sel = row.querySelector('.guest-api-select');
          const panel = row.querySelector('.guest-panel');
          return {{
            checked: sw.getAttribute('aria-checked'),
            role: sw.getAttribute('role'),
            samePanel: !!(panel && panel.contains(sw) && panel.contains(sel)),
            pills: [...row.querySelectorAll('.guest-row-pills .pill')].map(p => p.textContent.trim()),
            hasAgentsPill: !!row.querySelector('.guest-agents-pill'),
            name: row.querySelector('.guest-row-name')?.textContent || '',
          }};
        }})()""")
        self.assertEqual(init['checked'], 'false')
        self.assertEqual(init['role'], 'switch')
        self.assertTrue(init['samePanel'], init)
        self.assertEqual(init['pills'], ['Active'])
        self.assertFalse(init['hasAgentsPill'])
        guest_name = init['name']

        sw_idle = f"!sw.disabled && sw.getAttribute('aria-busy') !== 'true'"
        if (width, theme) == (1440, 'light'):
          _shot(c, 'owner-guests-off-desktop-light')

          # Toggle ON -> optimistic switch + "Agents on" pill beside Active + toast, then wait for PATCH completion.
          self.board_click(c, sw_sel)
          on_msg = f'{guest_name} can now message agents.'
          c.wait_for(
            f"(() => {{ const sw = document.querySelector({json.dumps(sw_sel)}); return !!sw && sw.getAttribute('aria-checked') === 'true' && {sw_idle}; }})()"
            f" && document.querySelector({json.dumps(pill_sel)})?.textContent.trim() === 'Agents on'"
            f" && document.querySelector('#guest-admin-status')?.textContent.includes({json.dumps(on_msg)})"
            f" && document.querySelector('#toasts')?.textContent.includes({json.dumps(on_msg)})",
            timeout=6,
          )
          pills_on = c.eval(f"[...document.querySelectorAll({json.dumps(row_sel + ' .guest-row-pills .pill')})].map(p => p.textContent.trim())")
          self.assertEqual(pills_on, ['Active', 'Agents on'])
          _shot(c, 'owner-guests-on-desktop-light')

          # Persistence across full page reload.
          c.navigate(self.proxy.base + '/')
          c.wait_for("document.body?.dataset?.role === 'owner' && !document.querySelector('#main')?.hidden", timeout=8)
          self.board_click(c, '[data-tab="guests"]')
          c.wait_for(f"!!document.querySelector('{row_sel} .guest-row-toggle')", timeout=8)
          self.board_click(c, f'{row_sel} .guest-row-toggle')
          c.wait_for(
            f"(() => {{ const sw = document.querySelector({json.dumps(sw_sel)}); return !!sw && sw.getAttribute('aria-checked') === 'true' && {sw_idle}; }})()"
            f" && document.querySelector({json.dumps(pill_sel)})?.textContent.trim() === 'Agents on'",
            timeout=6,
          )

          # Toggle OFF -> pill removed + toast, waiting for PATCH completion.
          self.board_click(c, sw_sel)
          off_msg = f"{guest_name}'s messages no longer reach agents."
          c.wait_for(
            f"(() => {{ const sw = document.querySelector({json.dumps(sw_sel)}); return !!sw && sw.getAttribute('aria-checked') === 'false' && {sw_idle}; }})()"
            f" && !document.querySelector({json.dumps(pill_sel)})"
            f" && document.querySelector('#guest-admin-status')?.textContent.includes({json.dumps(off_msg)})"
            f" && document.querySelector('#toasts')?.textContent.includes({json.dumps(off_msg)})",
            timeout=6,
          )

          # PATCH error rollback: intercept only PATCH to alice_pid with synthetic 500 JSON response.
          c.eval(f"""(() => {{
            const origFetch = window.fetch.bind(window);
            window._origFetch311 = origFetch;
            window.fetch = (input, init) => {{
              const url = typeof input === 'string' ? input : (input && input.url) || '';
              if (init && init.method === 'PATCH' && url.endsWith('/api/v1/admin/guests/{alice_pid}')) {{
                return Promise.resolve(new Response(JSON.stringify({{error: 'boom', message: 'simulated failure'}}), {{
                  status: 500, headers: {{'Content-Type': 'application/json'}}
                }}));
              }}
              return origFetch(input, init);
            }};
          }})()""")
          self.board_click(c, sw_sel)
          c.wait_for(
            f"(() => {{ const sw = document.querySelector({json.dumps(sw_sel)}); return !!sw && sw.getAttribute('aria-checked') === 'false' && {sw_idle}; }})()"
            f" && !document.querySelector({json.dumps(pill_sel)})"
            f" && document.querySelector('#guest-admin-status')?.textContent.includes('simulated failure')"
            f" && document.querySelector('#toasts')?.textContent.includes('simulated failure')",
            timeout=6,
          )
          c.eval("window.fetch = window._origFetch311; delete window._origFetch311;")
        else:
          # Dark desktop & light/dark phone checks: toggle ON cleanly, capture dark shot, check phone layout, restore OFF.
          self.board_click(c, sw_sel)
          c.wait_for(
            f"(() => {{ const sw = document.querySelector({json.dumps(sw_sel)}); return !!sw && sw.getAttribute('aria-checked') === 'true' && {sw_idle}; }})()"
            f" && document.querySelector({json.dumps(pill_sel)})?.textContent.trim() === 'Agents on'",
            timeout=6,
          )
          if width == 1440 and theme == 'dark':
            _shot(c, 'owner-guests-on-desktop-dark')
          if width < 640:
            box = c.eval(f"""(() => {{
              const sw = document.querySelector({json.dumps(sw_sel)});
              const pill = document.querySelector({json.dumps(pill_sel)});
              return {{
                overflow: document.documentElement.scrollWidth > window.innerWidth + 1,
                swH: sw.getBoundingClientRect().height,
                pillVisible: pill && pill.getBoundingClientRect().width > 0,
              }};
            }})()""")
            self.assertFalse(box['overflow'], box)
            self.assertGreaterEqual(box['swH'], 44, box)
            self.assertTrue(box['pillVisible'], box)
          self.board_click(c, sw_sel)
          c.wait_for(
            f"(() => {{ const sw = document.querySelector({json.dumps(sw_sel)}); return !!sw && sw.getAttribute('aria-checked') === 'false' && {sw_idle}; }})()"
            f" && !document.querySelector({json.dumps(pill_sel)})",
            timeout=6,
          )

        self._clean_console(c)
        c.close()

  def test_guest_people_only_composer_comments_and_live_sse_flip(self):
    owner = self.board.owner
    gem = self.board.agents['gem']
    task_cid = self.board.task_conv
    alice_pid = self.fixture['people']['alice'][1]['principal_id']

    # Seed an agent message with selectable prose so inline comments can anchor onto it.
    agent_msg = gem.call('POST', f'/api/v1/conversations/{task_cid}/messages', {
      'body': 'Review the deployment checklist before release.',
    })['message']
    agent_mid = agent_msg['id']

    # Verify desktop dark and mobile light/dark views while OFF first, then desktop light + live SSE flip ON.
    for width, height, theme in ((1440, 900, 'dark'), (390, 844, 'light'), (390, 844, 'dark')):
      with self.subTest(role='guest_off', width=width, theme=theme):
        gc = self._browser(width, height, theme, '/guest', dpr=2 if SHOTS_DIR else 1)
        self.board_signin(gc, 'alice')
        gc.eval(f"openConv({task_cid}, {{ user: true }})")
        gc.wait_for(
          "document.querySelector('#compose-route')?.dataset?.route === 'people_only'"
          " && document.querySelector('#compose-route')?.textContent === 'People only'",
          timeout=8,
        )
        route_info = gc.eval("""(() => {
          const el = document.querySelector('#compose-route');
          return {
            text: el.textContent,
            route: el.dataset.route,
            tip: el.dataset.tip,
            overflow: document.documentElement.scrollWidth <= window.innerWidth + 1,
          };
        })()""")
        self.assertEqual(route_info['text'], 'People only')
        self.assertEqual(route_info['route'], 'people_only')
        self.assertEqual(route_info['tip'], "Your messages here reach people. Agents aren't notified.")
        self.assertTrue(route_info['overflow'], route_info)

        # @mention autocomplete suggests people only (no agents).
        self.board_click(gc, '#compose-body')
        gc.send('Input.insertText', {'text': '@'})
        gc.wait_for("!document.getElementById('mention-list').hidden", timeout=5)
        kinds = gc.eval("Array.from(document.querySelectorAll('#mention-list .mention-item')).map(li => ({handle: li.dataset.handle, hasRolePill: !!li.querySelector('.mention-role-pill')}))")
        handles = [x['handle'] for x in kinds]
        self.assertIn('bob', handles)
        self.assertIn('owner', handles)
        self.assertNotIn('gem', handles)
        self.assertNotIn('dario', handles)
        self.assertTrue(all(x['hasRolePill'] for x in kinds), kinds)
        self._set_compose(gc, '')
        gc.wait_for("document.getElementById('mention-list').hidden", timeout=4)

        if width == 1440 and theme == 'dark':
          _shot(gc, 'guest-people-only-desktop-dark')
        self._clean_console(gc)
        gc.close()

    # Desktop light: full OFF checks (route variants, comment target suppression, 0 delivery pills) + live SSE flip ON.
    oc = self._browser(1440, 900, 'light', '/', dpr=2 if SHOTS_DIR else 1)
    self.board_signin(oc, 'owner', guest=False)
    oc.eval(f"openConv({task_cid}, {{ user: true }})")
    oc.wait_for(f"!!document.querySelector('#messages .msg[data-msg-id=\"{agent_mid}\"]')", timeout=8)

    gc = self._browser(1440, 900, 'light', '/guest', dpr=2 if SHOTS_DIR else 1)
    self.board_signin(gc, 'alice')
    gc.eval(f"openConv({task_cid}, {{ user: true }})")
    gc.wait_for(
      f"!!document.querySelector('#messages .msg[data-msg-id=\"{agent_mid}\"] .msg-body p')"
      " && document.querySelector('#compose-route')?.dataset?.route === 'people_only'",
      timeout=8,
    )
    _shot(gc, 'guest-people-only-desktop-light')

    # Typing @bob shows human-only notification route; typing @gem shows People only.
    self._set_compose(gc, '@bob please review')
    gc.wait_for(
      "document.getElementById('compose-route').dataset.route === 'human_mentions'"
      " && document.getElementById('compose-route').textContent.includes('Notifies')"
      " && document.getElementById('compose-route').textContent.includes('no agent woken')",
      timeout=5,
    )
    self._set_compose(gc, '@gem check this')
    gc.wait_for(
      "document.getElementById('compose-route').dataset.route === 'people_only'"
      " && document.getElementById('compose-route').textContent === 'People only'",
      timeout=5,
    )
    self._set_compose(gc, '')

    # Inline comment creation hides target agent selector while OFF; saves cleanly with 0 agent deliveries.
    gc.eval(f"document.querySelector('#messages .msg[data-msg-id=\"{agent_mid}\"]').scrollIntoView({{ block: 'center', behavior: 'instant' }})")
    sel_xy = gc.eval(f"""(() => {{
      const p = document.querySelector('#messages .msg[data-msg-id="{agent_mid}"] .msg-body p');
      const r = document.createRange();
      r.setStart(p.firstChild, 0);
      r.setEnd(p.firstChild, 20);
      const s = window.getSelection();
      s.removeAllRanges();
      s.addRange(r);
      const rect = r.getClientRects()[0];
      return [rect.left + 8, rect.top + rect.height / 2];
    }})()""")
    for kind in ('mousePressed', 'mouseReleased'):
      gc.send('Input.dispatchMouseEvent', {'type': kind, 'x': sel_xy[0], 'y': sel_xy[1], 'button': 'right', 'clickCount': 1})
    gc.wait_for("!document.getElementById('msg-menu').hidden", timeout=4)
    self.board_click(gc, '#msg-menu [data-act="comment-selection"]')
    gc.wait_for(f"!!document.querySelector('#messages .msg[data-msg-id=\"{agent_mid}\"] .comment-draft-input')", timeout=5)
    self.assertIsNone(gc.eval(f"document.querySelector('#messages .msg[data-msg-id=\"{agent_mid}\"] .comment-draft-box .comment-target-select')"))

    self.board_click(gc, f'#messages .msg[data-msg-id="{agent_mid}"] .comment-draft-input')
    gc.send('Input.insertText', {'text': 'Guest comment while OFF'})
    self.board_click(gc, f'#messages .msg[data-msg-id="{agent_mid}"] .comment-draft-box button[type="submit"]')
    gc.wait_for(f"!!document.querySelector('#messages .msg[data-msg-id=\"{agent_mid}\"] .comment-card[data-thread-id] .comment-reply-input')", timeout=6)
    self.assertIsNone(gc.eval(f"document.querySelector('#messages .msg[data-msg-id=\"{agent_mid}\"] .comment-card .comment-target-select')"))

    # Guest posts message while OFF -> visible in Guest & Owner views, zero delivery pills, zero DB deliveries.
    self.board_click(gc, '#compose-body')
    gc.send('Input.insertText', {'text': 'Guest note while OFF @gem'})
    self.board_click(gc, '#compose-send')
    gc.wait_for("document.querySelector('#messages').textContent.includes('Guest note while OFF @gem')", timeout=8)
    oc.wait_for("document.querySelector('#messages').textContent.includes('Guest note while OFF @gem')", timeout=8)

    self.assertNotIn('not delivered', gc.eval("document.querySelector('#messages').textContent.toLowerCase()"))
    off_owner_dom = oc.eval("""(() => {
      const m = [...document.querySelectorAll('#messages .msg')].find(x => Number(x.dataset.msgId) > 0 && x.textContent.includes('Guest note while OFF'));
      return { id: m ? Number(m.dataset.msgId) : 0, dlvCount: m ? m.querySelectorAll('.dlv, .dlv-row').length : -1 };
    })()""")
    self.assertGreater(off_owner_dom['id'], 0)
    self.assertEqual(off_owner_dom['dlvCount'], 0, off_owner_dom)
    self.assertEqual(self.board.app.db.all('SELECT * FROM message_deliveries WHERE message_id=?', (off_owner_dom['id'],)), [])

    # Live SSE flip ON while Guest remains on task_conv -> composer route, comment selector & autocomplete update live!
    owner.call('PATCH', f'/api/v1/admin/guests/{alice_pid}', {'can_message_agents': True})
    gc.wait_for(
      "document.querySelector('#compose-route')?.dataset?.route === 'leader'"
      " && document.querySelector('#compose-route')?.textContent.includes('Default:')",
      timeout=8,
    )
    gc.wait_for(f"!!document.querySelector('#messages .msg[data-msg-id=\"{agent_mid}\"] .comment-card .comment-target-select')", timeout=8)

    self.board_click(gc, '#compose-body')
    gc.send('Input.insertText', {'text': '@'})
    gc.wait_for("!document.getElementById('mention-list').hidden", timeout=5)
    on_handles = gc.eval("Array.from(document.querySelectorAll('#mention-list .mention-item')).map(li => li.dataset.handle)")
    self.assertTrue(any(h in on_handles for h in ('gem', 'dario')), on_handles)
    self._set_compose(gc, '')
    gc.wait_for("document.getElementById('mention-list').hidden", timeout=4)

    self.board_click(gc, '#compose-body')
    gc.send('Input.insertText', {'text': 'Guest note while ON'})
    self.board_click(gc, '#compose-send')
    gc.wait_for("document.querySelector('#messages').textContent.includes('Guest note while ON')", timeout=8)
    oc.wait_for("document.querySelector('#messages').textContent.includes('Guest note while ON')", timeout=8)
    on_mid = oc.eval("Number([...document.querySelectorAll('#messages .msg')].find(x => x.textContent.includes('Guest note while ON'))?.dataset.msgId || 0)")
    self.assertGreater(on_mid, 0)
    self.assertTrue(len(self.board.app.db.all('SELECT * FROM message_deliveries WHERE message_id=?', (on_mid,))) >= 1)

    self._clean_console(gc)
    self._clean_console(oc)

  def test_live_permission_flips_mobile_comment_sheet_desktop_draft_and_mentions(self):
    owner = self.board.owner
    gem = self.board.agents['gem']
    gem_pid = self.board.ids['gem']
    dario_pid = self.board.ids['dario']
    task_cid = self.board.task_conv
    alice_pid = self.fixture['people']['alice'][1]['principal_id']

    agent_msg = gem.call('POST', f'/api/v1/conversations/{task_cid}/messages', {
      'body': 'Review the deployment checklist before release.',
    })['message']
    agent_mid = agent_msg['id']

    def select_agent_quote(chrome):
      chrome.eval(f"document.querySelector('#messages .msg[data-msg-id=\"{agent_mid}\"]').scrollIntoView({{ block: 'center', behavior: 'instant' }})")
      return chrome.eval(f"""(() => {{
        const p = document.querySelector('#messages .msg[data-msg-id="{agent_mid}"] .msg-body p');
        const r = document.createRange();
        r.setStart(p.firstChild, 0);
        r.setEnd(p.firstChild, 20);
        const s = window.getSelection();
        s.removeAllRanges();
        s.addRange(r);
        document.dispatchEvent(new Event('selectionchange'));
        const rect = r.getClientRects()[0];
        return [rect.left + 8, rect.top + rect.height / 2];
      }})()""")

    # 1. Mobile (390x844): open quoted comment sheet across live ON -> OFF and OFF -> ON flips.
    owner.call('PATCH', f'/api/v1/admin/guests/{alice_pid}', {'can_message_agents': True})
    mgc = self._browser(390, 844, 'light', '/guest')
    self.board_signin(mgc, 'alice')
    mgc.eval(f"openConv({task_cid}, {{ user: true }})")
    mgc.wait_for(f"!!document.querySelector('#messages .msg[data-msg-id=\"{agent_mid}\"] .msg-body p')", timeout=8)

    # Direction A: ON -> OFF on open mobile comment sheet with stale override, draft, focus & open @mention list.
    select_agent_quote(mgc)
    mgc.wait_for("!document.getElementById('comment-pill').hidden", timeout=5)
    self.board_click(mgc, '#comment-pill')
    mgc.wait_for("document.getElementById('comment-sheet').open", timeout=5)
    self.assertFalse(mgc.eval("document.getElementById('comment-sheet-target-wrap').hidden"))
    opts = mgc.eval("Array.from(document.getElementById('comment-sheet-target').options).map(o => Number(o.value))")
    self.assertIn(gem_pid, opts)
    if dario_pid in opts and dario_pid != gem_pid:
      mgc.eval(f"""(() => {{
        const sel = document.getElementById('comment-sheet-target');
        sel.value = {json.dumps(str(dario_pid))};
        sel.dispatchEvent(new Event('change', {{ bubbles: true }}));
      }})()""")
    self.board_click(mgc, '#comment-sheet-body')
    mgc.send('Input.insertText', {'text': 'Mobile draft off @'})
    mgc.wait_for("!document.querySelector('#comment-sheet-form #comment-mention-list')?.hidden", timeout=5)
    on_sheet_handles = mgc.eval("Array.from(document.querySelectorAll('#comment-sheet-form #comment-mention-list .mention-item')).map(li => li.dataset.handle)")
    self.assertIn('gem', on_sheet_handles)
    mgc.eval("window._taMobileOff = document.getElementById('comment-sheet-body');")
    self.assertEqual(mgc.eval("document.getElementById('comment-sheet-body').selectionStart"), len('Mobile draft off @'))

    owner.call('PATCH', f'/api/v1/admin/guests/{alice_pid}', {'can_message_agents': False})
    mgc.wait_for(
      "document.getElementById('comment-sheet-target-wrap').hidden === true"
      " && document.getElementById('comment-sheet-target').options.length === 0"
      " && document.getElementById('comment-sheet-body').placeholder === 'Add comment (Ctrl+Enter to send)'"
      " && (() => { const items = [...document.querySelectorAll('#comment-sheet-form #comment-mention-list .mention-item')].map(li => li.dataset.handle); return items.includes('bob') && !items.includes('gem') && !items.includes('dario'); })()",
      timeout=8,
    )
    preserved_off = mgc.eval("""(() => {
      const ta = document.getElementById('comment-sheet-body');
      return {
        sameNode: ta === window._taMobileOff,
        focused: document.activeElement === ta,
        value: ta.value,
        selStart: ta.selectionStart,
        overflow: document.documentElement.scrollWidth <= window.innerWidth + 1,
      };
    })()""")
    self.assertTrue(preserved_off['sameNode'], preserved_off)
    self.assertTrue(preserved_off['focused'], preserved_off)
    self.assertEqual(preserved_off['value'], 'Mobile draft off @')
    self.assertEqual(preserved_off['selStart'], len('Mobile draft off @'))
    self.assertTrue(preserved_off['overflow'], preserved_off)

    self.board_click(mgc, '#comment-sheet-send')
    mgc.wait_for("!document.getElementById('comment-sheet').open", timeout=6)
    off_comment = self.board.app.db.one(
      'SELECT id FROM messages WHERE body=? AND sender_id=? ORDER BY id DESC LIMIT 1',
      ('Mobile draft off @', alice_pid),
    )
    self.assertIsNotNone(off_comment)
    self.assertEqual(self.board.app.db.all('SELECT * FROM message_deliveries WHERE message_id=?', (off_comment['id'],)), [])

    # Direction B: OFF -> ON on open mobile comment sheet with draft, focus & open @mention list.
    select_agent_quote(mgc)
    mgc.wait_for("!document.getElementById('comment-pill').hidden", timeout=5)
    self.board_click(mgc, '#comment-pill')
    mgc.wait_for("document.getElementById('comment-sheet').open", timeout=5)
    self.assertTrue(mgc.eval("document.getElementById('comment-sheet-target-wrap').hidden"))
    self.assertEqual(mgc.eval("document.getElementById('comment-sheet-body').placeholder"), 'Add comment (Ctrl+Enter to send)')

    self.board_click(mgc, '#comment-sheet-body')
    mgc.send('Input.insertText', {'text': 'Mobile draft on @'})
    mgc.wait_for("!document.querySelector('#comment-sheet-form #comment-mention-list')?.hidden", timeout=5)
    off_sheet_handles = mgc.eval("Array.from(document.querySelectorAll('#comment-sheet-form #comment-mention-list .mention-item')).map(li => li.dataset.handle)")
    self.assertIn('bob', off_sheet_handles)
    self.assertNotIn('gem', off_sheet_handles)
    mgc.eval("window._taMobileOn = document.getElementById('comment-sheet-body');")

    owner.call('PATCH', f'/api/v1/admin/guests/{alice_pid}', {'can_message_agents': True})
    mgc.wait_for(
      "document.getElementById('comment-sheet-target-wrap').hidden === false"
      f" && document.getElementById('comment-sheet-target').value === {json.dumps(str(gem_pid))}"
      " && document.getElementById('comment-sheet-body').placeholder === 'Add comment (@ to mention, Ctrl+Enter to send)'"
      " && (() => { const items = [...document.querySelectorAll('#comment-sheet-form #comment-mention-list .mention-item')].map(li => li.dataset.handle); return items.includes('gem') && items.includes('dario'); })()",
      timeout=8,
    )
    preserved_on = mgc.eval("""(() => {
      const ta = document.getElementById('comment-sheet-body');
      return {
        sameNode: ta === window._taMobileOn,
        focused: document.activeElement === ta,
        value: ta.value,
        selStart: ta.selectionStart,
        overflow: document.documentElement.scrollWidth <= window.innerWidth + 1,
      };
    })()""")
    self.assertTrue(preserved_on['sameNode'], preserved_on)
    self.assertTrue(preserved_on['focused'], preserved_on)
    self.assertEqual(preserved_on['value'], 'Mobile draft on @')
    self.assertEqual(preserved_on['selStart'], len('Mobile draft on @'))
    self.assertTrue(preserved_on['overflow'], preserved_on)

    self.board_click(mgc, '#comment-sheet-send')
    mgc.wait_for("!document.getElementById('comment-sheet').open", timeout=6)
    on_comment = self.board.app.db.one(
      'SELECT id FROM messages WHERE body=? AND sender_id=? ORDER BY id DESC LIMIT 1',
      ('Mobile draft on @', alice_pid),
    )
    self.assertIsNotNone(on_comment)
    on_dlvs = self.board.app.db.all('SELECT recipient_id FROM message_deliveries WHERE message_id=?', (on_comment['id'],))
    self.assertEqual([r['recipient_id'] for r in on_dlvs], [gem_pid])
    self._clean_console(mgc)
    mgc.close()

    # 2. Desktop (1440x900): open inline .comment-draft-box AND main composer mention menu across ON -> OFF -> ON.
    dgc = self._browser(1440, 900, 'light', '/guest')
    self.board_signin(dgc, 'alice')
    dgc.eval(f"openConv({task_cid}, {{ user: true }})")
    dgc.wait_for(f"!!document.querySelector('#messages .msg[data-msg-id=\"{agent_mid}\"] .msg-body p')", timeout=8)

    sel_xy = select_agent_quote(dgc)
    for kind in ('mousePressed', 'mouseReleased'):
      dgc.send('Input.dispatchMouseEvent', {'type': kind, 'x': sel_xy[0], 'y': sel_xy[1], 'button': 'right', 'clickCount': 1})
    dgc.wait_for("!document.getElementById('msg-menu').hidden", timeout=4)
    self.board_click(dgc, '#msg-menu [data-act="comment-selection"]')
    draft_box_sel = f'#messages .msg[data-msg-id="{agent_mid}"] .comment-draft-box'
    draft_ta_sel = f'{draft_box_sel} .comment-draft-input'
    dgc.wait_for(f"!!document.querySelector({json.dumps(draft_ta_sel)})", timeout=5)
    if dario_pid != gem_pid:
      dgc.eval(f"""(() => {{
        const sel = document.querySelector({json.dumps(draft_box_sel + ' .comment-target-select')});
        if (sel) {{ sel.value = {json.dumps(str(dario_pid))}; sel.dispatchEvent(new Event('change', {{ bubbles: true }})); }}
      }})()""")
    self.board_click(dgc, draft_ta_sel)
    dgc.send('Input.insertText', {'text': 'Desktop draft @'})
    dgc.wait_for(f"!document.querySelector({json.dumps(draft_box_sel + ' #comment-mention-list')})?.hidden", timeout=5)
    dgc.eval(f"window._deskTa = document.querySelector({json.dumps(draft_ta_sel)});")

    # Desktop ON -> OFF: target selector removed in place, agents drop from mention menu, textarea node & focus stay.
    owner.call('PATCH', f'/api/v1/admin/guests/{alice_pid}', {'can_message_agents': False})
    dgc.wait_for(
      f"!document.querySelector({json.dumps(draft_box_sel + ' .comment-target-select')})"
      f" && (() => {{ const items = [...document.querySelectorAll({json.dumps(draft_box_sel + ' #comment-mention-list .mention-item')})].map(li => li.dataset.handle); return items.includes('bob') && !items.includes('gem'); }})()",
      timeout=8,
    )
    self.assertTrue(dgc.eval(f"""(() => {{
      const ta = document.querySelector({json.dumps(draft_ta_sel)});
      return ta === window._deskTa && document.activeElement === ta && ta.value === 'Desktop draft @' && ta.selectionStart === 15;
    }})()"""))

    # Desktop OFF -> ON: target selector restored to default gem (NOT stale dario), agents return, textarea & focus stay.
    owner.call('PATCH', f'/api/v1/admin/guests/{alice_pid}', {'can_message_agents': True})
    dgc.wait_for(
      f"document.querySelector({json.dumps(draft_box_sel + ' .comment-target-select')})?.value === {json.dumps(str(gem_pid))}"
      f" && (() => {{ const items = [...document.querySelectorAll({json.dumps(draft_box_sel + ' #comment-mention-list .mention-item')})].map(li => li.dataset.handle); return items.includes('gem') && items.includes('dario'); }})()",
      timeout=8,
    )
    self.assertTrue(dgc.eval(f"""(() => {{
      const ta = document.querySelector({json.dumps(draft_ta_sel)});
      return ta === window._deskTa && document.activeElement === ta && ta.value === 'Desktop draft @' && ta.selectionStart === 15;
    }})()"""))
    self.board_click(dgc, f'{draft_box_sel} button.quiet')
    dgc.wait_for(f"!document.querySelector({json.dumps(draft_box_sel)})", timeout=4)

    # Main composer open @mention menu across ON -> OFF -> ON (in-place filter + zero-match close/reopen).
    self.board_click(dgc, '#compose-body')
    dgc.send('Input.insertText', {'text': 'Main ping @'})
    dgc.wait_for("!document.getElementById('mention-list').hidden", timeout=5)
    self.assertIn('gem', dgc.eval("Array.from(document.querySelectorAll('#mention-list .mention-item')).map(li => li.dataset.handle)"))

    owner.call('PATCH', f'/api/v1/admin/guests/{alice_pid}', {'can_message_agents': False})
    dgc.wait_for(
      "!document.getElementById('mention-list').hidden"
      " && document.getElementById('compose-route').dataset.route === 'people_only'"
      " && (() => { const h = [...document.querySelectorAll('#mention-list .mention-item')].map(li => li.dataset.handle); return h.includes('bob') && !h.includes('gem') && !h.includes('dario'); })()",
      timeout=8,
    )
    self.assertTrue(dgc.eval("document.activeElement === document.getElementById('compose-body') && document.getElementById('compose-body').value === 'Main ping @'"))

    owner.call('PATCH', f'/api/v1/admin/guests/{alice_pid}', {'can_message_agents': True})
    dgc.wait_for(
      "!document.getElementById('mention-list').hidden"
      " && document.getElementById('compose-route').dataset.route === 'leader'"
      " && [...document.querySelectorAll('#mention-list .mention-item')].some(li => li.dataset.handle === 'gem')",
      timeout=8,
    )
    self.assertTrue(dgc.eval("document.activeElement === document.getElementById('compose-body') && document.getElementById('compose-body').value === 'Main ping @'"))

    dgc.send('Input.insertText', {'text': 'g'})
    dgc.wait_for("[...document.querySelectorAll('#mention-list .mention-item')].every(li => li.dataset.handle.startsWith('g'))", timeout=4)
    owner.call('PATCH', f'/api/v1/admin/guests/{alice_pid}', {'can_message_agents': False})
    dgc.wait_for(
      "document.getElementById('mention-list').hidden"
      " && document.getElementById('compose-route').dataset.route === 'people_only'",
      timeout=8,
    )
    owner.call('PATCH', f'/api/v1/admin/guests/{alice_pid}', {'can_message_agents': True})
    dgc.wait_for(
      "!document.getElementById('mention-list').hidden"
      " && document.getElementById('compose-route').dataset.route === 'none'"
      " && [...document.querySelectorAll('#mention-list .mention-item')].some(li => li.dataset.handle === 'gem')",
      timeout=8,
    )
    self.assertTrue(dgc.eval("document.activeElement === document.getElementById('compose-body') && document.getElementById('compose-body').value === 'Main ping @g'"))
    self._clean_console(dgc)
    dgc.close()


if __name__ == '__main__':
  unittest.main()
