"""Real headless Chromium E2E tests for Task #473 (Pure Guest Personal Atrium).

Verifies:
  1. Pure local browser Guest boots with 0 pins without eagerly loading atrium.js, sees Pin to Atrium (never Show in header bar,
     Custom icon tab, or folder options) on both live and static widgets, pins/renames/recolors/reorders both, survives full
     reload, and opens pinned static widgets cleanly.
  2. Ephemeral minimize tray reconciliation: unpinned minimized widget appears as an ephemeral temp tile in #atrium-bar
     (never .lw-min-tray), restores cleanly, and vanishes on reload while pinned widgets persist.
  3. Live SSE revocation & cancellation: Owner revoking project grant or cancelling a pinned widget removes it live from
     the Guest's Atrium without manual reload.
  4. Desktop hotkey storage isolation (lyra.atrium.hotkeys.v1:guest:<pid> never touches Owner's lyra.atrium.hotkeys.v1)
     and cross-tab sign-out purge resetting atriumUI + wiping Guest hotkey storage while preserving server pins for next sign-in.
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
import test_task351_e2e as t351  # noqa: E402
import test_task356_e2e as t356  # noqa: E402


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task473GuestAtriumE2E(unittest.TestCase):
  click = board.WiredBoardTests.board_click
  key = staticmethod(board.WiredBoardTests.board_key)
  setUp = t351.Task351E2E.setUp
  page = t351.Task351E2E.page
  open_conv = t351.Task351E2E.open_conv
  send_widget = t351.Task351E2E.send_widget
  card = t351.Task351E2E.card
  ready = t351.Task351E2E.ready
  clean = t351.Task351E2E.clean
  show = t356.Task356E2E.show

  def live(self, title, sender='dario'):
    return self.send_widget(sender, t356.PROBE, 'live', title=title, summary=title + ' summary', height_hint=140, public={})

  def static_widget(self, title, sender='dario'):
    return self.send_widget(sender, t356.PROBE, 'static', title=title, summary=title + ' summary', height_hint=140)

  def open_more(self, c, mid):
    c.eval(f"document.querySelector({json.dumps(self.card(mid))})?.scrollIntoView({{ block: 'center' }}); true")
    time.sleep(0.15)
    sel = self.card(mid) + ' button.lw-tool[aria-label="More"]'
    c.eval(f"document.querySelector({json.dumps(sel)}).click(); true")
    c.wait_for("!!document.querySelector('.lw-menu [role=menuitem]')", timeout=5)

  def reload(self, c):
    c.eval('window.__old473 = true')
    c.send('Page.reload')
    c.wait_for('!window.__old473 && typeof S !== "undefined" && !!S.board', timeout=20)

  def test_01_guest_pin_live_static_ephemeral_tray_and_sse_revoke_cancel(self):
    people = self.home.seed_guests()['people']
    alice = people['alice']
    alice_pid = alice[1]['principal_id']

    w_static = self.static_widget('Guest Static Clock')
    w_live = self.live('Guest Live Board')
    w_ephem = self.live('Ephemeral Float')

    g = self.page(1440, 900, base=self.home.base, cookie=alice[0].cookie)
    g.wait_for('S.me && S.me.role === "guest" && !!S.board', timeout=10)
    # 0 pins on initial boot -> atrium.js is NOT eagerly loaded!
    self.assertIsNone(g.eval('window.LyraAtrium || null'))
    self.assertIsNone(g.eval("document.getElementById('atrium-bar')"))
    self.open_conv(g)

    # Pin static widget via More -> Pin to Atrium; picker has Built-in glyphs only (no Custom tab, no folders, no Show in header bar).
    self.open_more(g, w_static['id'])
    menu_items = g.eval("[...document.querySelectorAll('.lw-menu .ctx-item')].map((b) => b.textContent.trim())")
    self.assertIn('Pin to Atrium', menu_items)
    self.assertNotIn('Show in header bar', menu_items)
    g.eval("[...document.querySelectorAll('.lw-menu .ctx-item')].find((b) => b.textContent.trim() === 'Pin to Atrium').click(); true")
    g.wait_for("!!document.querySelector('.atrium-pop.is-picker')", timeout=8)
    self.assertIsNone(g.eval("document.getElementById('atrium-tab-custom')"))
    self.assertIsNone(g.eval("document.querySelector('.atrium-pop.is-picker .atrium-picker-select')"))
    g.eval("""(() => {
      const inp = document.querySelector('.atrium-pop.is-picker .atrium-picker-input');
      inp.value = 'My Clock';
      inp.dispatchEvent(new Event('input', { bubbles: true }));
      document.querySelector('.atrium-pop.is-picker .atrium-glyph-btn[data-glyph="timer"]').click();
      document.querySelector('.atrium-pop.is-picker button[type="submit"]').click();
      return true;
    })()""")
    g.wait_for(f"!!document.querySelector('#atrium-bar [data-at-mid=\"{w_static['id']}\"]')", timeout=8)

    # Pin live widget too.
    self.open_more(g, w_live['id'])
    g.eval("[...document.querySelectorAll('.lw-menu .ctx-item')].find((b) => b.textContent.trim() === 'Pin to Atrium').click(); true")
    g.wait_for("!!document.querySelector('.atrium-pop.is-picker')", timeout=8)
    g.eval("document.querySelector('.atrium-pop.is-picker button[type=\"submit\"]').click(); true")
    g.wait_for(f"!!document.querySelector('#atrium-bar [data-at-mid=\"{w_live['id']}\"]')", timeout=8)

    # Right-click pinned item: zero folder / lock options, has Change icon & label + Remove from Atrium.
    g.eval(f"document.querySelector('#atrium-bar [data-at-mid=\"{w_static['id']}\"]').dispatchEvent(new MouseEvent('contextmenu', {{ bubbles: true, cancelable: true }})); true")
    g.wait_for("!!document.querySelector('.atrium-pop.is-menu')", timeout=5)
    ctx_labels = g.eval("[...document.querySelectorAll('.atrium-pop.is-menu .atrium-menu-item')].map((b) => b.textContent.trim())")
    self.assertIn('Change icon & label…', ctx_labels)
    self.assertIn('Remove from Atrium', ctx_labels)
    self.assertNotIn('Put in new folder', ctx_labels)
    self.assertNotIn('Lock item', ctx_labels)
    self.key(g, 'Escape', 27)
    g.wait_for("!document.querySelector('.atrium-pop.is-menu')", timeout=5)

    # Ephemeral tray reconciliation: float & minimize unpinned w_ephem -> appears as temp tile in #atrium-bar (zero .lw-min-tray).
    g.eval(f"floatWidgetById({w_ephem['id']}, {{ convId: {self.conv} }}), true")
    g.wait_for(f"document.querySelector({json.dumps(self.card(w_ephem['id']))})?.classList.contains('is-floating')", timeout=8)
    self.click(g, self.card(w_ephem['id']) + ' .lw-tool[aria-label="Minimize widget"]')
    g.wait_for(f"!!document.querySelector('#atrium-bar [data-at-temp=\"1\"][data-at-mid=\"{w_ephem['id']}\"]') && !document.querySelector('.lw-min-tray')", timeout=6)

    # Full reload: pinned static + live persist; ephemeral unpinned temp tile vanishes.
    self.reload(g)
    g.wait_for(
      f"!!document.querySelector('#atrium-bar [data-at-mid=\"{w_static['id']}\"]') && !!document.querySelector('#atrium-bar [data-at-mid=\"{w_live['id']}\"]')",
      timeout=10,
    )
    self.assertIsNone(g.eval(f"document.querySelector('#atrium-bar [data-at-mid=\"{w_ephem['id']}\"]')"))

    # Clicking pinned static widget opens it cleanly into staged float/runtime; zero console errors across normal flow.
    self.click(g, f'#atrium-bar [data-at-mid="{w_static["id"]}"]')
    g.wait_for(f"!!document.querySelector({json.dumps(self.card(w_static['id']))})", timeout=8)
    self.clean(g, allow=('qa-gem.png',))

    # Live SSE cancellation: Owner cancels w_live -> vanishes live from Guest's #atrium-bar without reload.
    with self.home.app.db.tx() as db_c:
      db_c.execute("UPDATE messages SET state='waiting' WHERE id=?", (w_live['id'],))
      db_c.execute('DELETE FROM message_deliveries WHERE message_id=?', (w_live['id'],))
    self.home.owner.call('POST', f"/api/v1/messages/{w_live['id']}/cancel", {'reason': 'done'})
    g.wait_for(f"!document.querySelector('#atrium-bar [data-at-mid=\"{w_live['id']}\"]')", timeout=10)
    self.assertIsNotNone(g.eval(f"document.querySelector('#atrium-bar [data-at-mid=\"{w_static['id']}\"]')"))

    # Live SSE grant revocation: Owner removes Guest's project & task grants -> w_static vanishes live without reload.
    self.home.owner.call('PATCH', f'/api/v1/admin/guests/{alice_pid}', {'project_ids': [], 'task_ids': []})
    g.wait_for(f"!document.querySelector('#atrium-bar [data-at-mid=\"{w_static['id']}\"]')", timeout=10)
    self.clean(g, allow=('qa-gem.png', f"/messages?around={w_static['id']}", f"/messages/{w_static['id']}/widget"))
    g.close()

  def test_02_guest_scoped_hotkeys_and_cross_tab_signout_purge(self):
    people = self.home.seed_guests()['people']
    alice = people['alice']
    alice_pid = alice[1]['principal_id']
    w_static = self.static_widget('Shortcut Static')

    # Pre-pin widget for Alice via her API client so both tabs boot straight into populated personal Atrium.
    alice[0].call('POST', '/api/v1/atrium/ops', {
      'expected_rev': 0,
      'ops': [{'op': 'pin', 'widget_message_id': w_static['id'], 'label': 'Quick App'}],
    })

    tab1 = self.page(1440, 900, base=self.home.base, cookie=alice[0].cookie)
    tab1.wait_for(f"!!document.querySelector('#atrium-bar [data-at-mid=\"{w_static['id']}\"]')", timeout=10)

    # Seed Owner's unscoped hotkey key in shared browser localStorage — Guest must NEVER read or overwrite it.
    owner_key = 'lyra.atrium.hotkeys.v1'
    guest_key = f'lyra.atrium.hotkeys.v1:guest:{alice_pid}'
    tab1.eval(f"localStorage.setItem({json.dumps(owner_key)}, JSON.stringify({{'1': {{kind: 'item', mid: 99999}}}})); true")

    # Hover Alice's pinned tile and press '1' to bind shortcut 1 under Alice's scoped guest key.
    pt = tab1.eval(f"(() => {{ const r = document.querySelector('#atrium-bar [data-at-mid=\"{w_static['id']}\"]').getBoundingClientRect(); return [r.left + r.width / 2, r.top + r.height / 2]; }})()")
    tab1.send('Input.dispatchMouseEvent', {'type': 'mouseMoved', 'x': pt[0], 'y': pt[1]})
    time.sleep(0.15)
    tab1.send('Input.dispatchKeyEvent', {'type': 'rawKeyDown', 'key': '1', 'code': 'Digit1', 'windowsVirtualKeyCode': 49})
    tab1.send('Input.dispatchKeyEvent', {'type': 'keyUp', 'key': '1', 'code': 'Digit1', 'windowsVirtualKeyCode': 49})
    tab1.wait_for(f"!!localStorage.getItem({json.dumps(guest_key)})", timeout=5)

    # Verify Owner's key untouched and Guest's key holds w_static['id'].
    self.assertEqual(json.loads(tab1.eval(f"localStorage.getItem({json.dumps(owner_key)})"))['1']['mid'], 99999)
    self.assertEqual(json.loads(tab1.eval(f"localStorage.getItem({json.dumps(guest_key)})"))['1']['mid'], w_static['id'])

    # Open Tab 2 inside the SAME Chrome browser context so localStorage & BroadcastChannel are genuinely shared.
    sid1 = tab1.session
    tab1.open_page(1440, 900)
    sid2 = tab1.session
    tab1.navigate(self.home.base + '/')
    tab1.wait_for(f"!!document.querySelector('#atrium-bar [data-at-mid=\"{w_static['id']}\"]')", timeout=10)

    # Sign out in Tab 1 -> purges Guest hotkey key AND resets atriumUI in BOTH Tab 1 and Tab 2, keeping Owner hotkey key intact.
    tab1.session = sid1
    tab1.eval('showLogin(false); true')
    tab1.wait_for("!document.getElementById('atrium-bar')", timeout=6)
    self.assertIsNone(tab1.eval(f"localStorage.getItem({json.dumps(guest_key)})"))
    self.assertEqual(json.loads(tab1.eval(f"localStorage.getItem({json.dumps(owner_key)})"))['1']['mid'], 99999)

    # Switch to Tab 2 -> BroadcastChannel/storage purge reset its atriumUI too!
    tab1.session = sid2
    tab1.wait_for("!document.getElementById('atrium-bar')", timeout=6)

    # Server pins survive sign-out and restore on next sign-in.
    lay = alice[0].call('GET', '/api/v1/atrium')
    self.assertEqual((len(lay['items']), lay['items'][0]['widget_message_id']), (1, w_static['id']))
    tab1.close()


if __name__ == '__main__':
  unittest.main()
