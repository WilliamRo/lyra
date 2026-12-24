"""Headless Chromium combined E2E tests for Task #377 Stage 3 (Atrium).
Covers:
  - Zero-footprint empty state at 1440 / 1280 / 1024 / 390 (Light & Dark), 0 Atrium fetches when empty, Guest zero-leak
  - First pin via More -> Pin to Atrium (separate from Pin message), Cancel no-op, Light/Dark rims & folder shells,
    zero CSP violations, 409 stale_rev picker draft preservation & zero widget iframe reload
  - 2x2 folder thumbnails (1/2/3/4/6 apps), ghost quadrants, 216px / 3-col / phone bottom-sheet popovers,
    inherited running dot from 5th+ member, responsive header budgets (7/5/2/2, 56px desktop, 44x44 phone row 1)
  - 450ms long-press arrange/jiggle vs tap & >10px move cancel, reduced-motion dashed outline,
    middle-50% 500ms dwell atomic temp_id folder create, Escape/pointercancel drag abort,
    hidden empty folders in Owner Arrange + first-pin chooser + Delete,
    keyboard roving toolbar + Shift+F10 + Space/Arrow/Enter + 4-layer Escape focus restoration,
    Owner / Consul / Senator governance UI controls
  - Unforgeable Guest badge & Ended badge navigation without relaunch + immediate runtime detach on end
  - Live WebRTC Task #373 audio continuity across Minimize (FLIP proxy + reduced-motion & keyboard-hidden skip)
    -> Senate -> Projects -> Chats -> Restore -> Unpin last app while playing (temp icon + divider + no remove X)
    -> Close restores exact empty header, 2-tab SSE count:0 preserving local running runtime,
    hard browser restart restoring authorized pins only (0 auto-launch/autoplay/RTCPeerConnection), sign-out cleanup.
"""

import json
import os
from pathlib import Path
import sys
import time
import unittest

TESTS = Path(__file__).resolve().parent
for _p in (TESTS.parent, TESTS, TESTS / 'js'):
  if str(_p) not in sys.path:
    sys.path.insert(0, str(_p))

import qa_board as board  # noqa: E402
import test_task373_e2e as t373  # noqa: E402
from test_server import Client  # noqa: E402
from test_task365_guest_matrix import PASSWORD as GUEST_PASSWORD, TRUSTED_HOME  # noqa: E402
from test_task377_stage2_e2e import STATEFUL_WIDGET_HTML, _TabHandle  # noqa: E402
from cdp import Chrome  # noqa: E402

AGENTS = ('dario', 'gem', 'claude', 'peter', 'serg')


def _key(c, typ, key, code, vk, modifiers=0):
  c.send('Input.dispatchKeyEvent', {
    'type': typ, 'key': key, 'code': code, 'windowsVirtualKeyCode': vk,
    'nativeVirtualKeyCode': vk, 'modifiers': modifiers,
  })


def _press(c, key, code, vk, modifiers=0):
  _key(c, 'keyDown', key, code, vk, modifiers)
  _key(c, 'keyUp', key, code, vk, modifiers)


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task377AtriumE2E(unittest.TestCase):
  @classmethod
  def setUpClass(cls):
    cls.fixture_bytes, cls.fixture_sha, cls.fixture_dur_ms = t373.build_test_m4a()

  def setUp(self):
    self.home = board.SeededBoard()
    self.addCleanup(self.home.close)
    self.home.seed()
    self.broker = t373.AudioBrokerState(self.fixture_bytes, self.fixture_sha, self.fixture_dur_ms)
    self.proxy = t373.AudioProxy(self.home, self.broker, browser_auth=False)
    self.addCleanup(self.proxy.close)
    self.conv = self.home.task_conv
    self.owner_id = self.home.owner.call('GET', '/api/v1/board')['owner']['id']
    self._agent_seq = 0
    convs = self.home.owner.call('GET', '/api/v1/conversations')['conversations']
    self._agent_convs = {}
    for cv in convs:
      if cv['kind'] == 'owner_agent':
        for m in cv.get('members', []):
          if m['handle'] in self.home.agents:
            self._agent_convs[m['handle']] = cv['id']

  def _next_agent(self):
    names = [h for h in self._agent_convs if h != 'old']
    h = names[self._agent_seq % len(names)]
    self._agent_seq += 1
    return h

  def send_widget(self, title, html=STATEFUL_WIDGET_HTML, mode='live', handle=None, in_task_conv=False):
    h = handle or ('dario' if in_task_conv else self._next_agent())
    cid = self.conv if in_task_conv else self._agent_convs[h]
    body = {
      'html': html, 'mode': mode, 'title': title,
      'summary': f'Summary for {title}.', 'height_hint': 140,
    }
    if mode == 'live':
      body['public'] = {'n': 0}
    return self.home.agents[h].call('POST', f'/api/v1/conversations/{cid}/widgets', body)['message']

  def open_page(self, width=1440, height=900, theme='light', reduced_motion=False, cookie=None, spy_pc=False, base=None):
    ch = Chrome().open_page(width, height, mobile=width < 640)
    self.addCleanup(ch.close)
    ch.send('Emulation.setDeviceMetricsOverride', {
      'width': width, 'height': height, 'deviceScaleFactor': 1, 'mobile': width < 640,
    })
    feats = [{'name': 'prefers-color-scheme', 'value': theme}]
    if reduced_motion:
      feats.append({'name': 'prefers-reduced-motion', 'value': 'reduce'})
    ch.send('Emulation.setEmulatedMedia', {'features': feats})
    spy = """
      window.__errs = [];
      window.__csp = [];
      window.__fetches = [];
      window.addEventListener('error', (e) => window.__errs.push(String(e.message || e.error || e)));
      window.addEventListener('unhandledrejection', (e) => window.__errs.push(String(e.reason || e)));
      document.addEventListener('securitypolicyviolation', (e) => window.__csp.push(e.violatedDirective + ':' + e.blockedURI));
      const _origFetch = window.fetch;
      window.fetch = function (url, ...rest) {
        try { window.__fetches.push(String(url)); } catch (_e) {}
        return _origFetch.call(this, url, ...rest);
      };
    """
    if spy_pc:
      spy += """
        window.__pcCount = 0;
        const _PC = window.RTCPeerConnection;
        if (_PC) {
          window.RTCPeerConnection = function (...args) { window.__pcCount += 1; return new _PC(...args); };
          window.RTCPeerConnection.prototype = _PC.prototype;
        }
      """
    ch.send('Page.addScriptToEvaluateOnNewDocument', {'source': spy})
    if cookie:
      name, _, value = cookie.partition('=')
      ch.send('Network.setCookie', {'name': name, 'value': value, 'domain': '127.0.0.1', 'path': '/'})
    ch.navigate((base or self.proxy.base) + '/')
    ch.wait_for('!!S.board', timeout=15)
    return ch

  def open_conv(self, c, cid=None):
    target = cid if cid is not None else self.conv
    c.eval(f'setTab("chats"); openConv({int(target)}); true')
    c.wait_for(f'S.conv && S.conv.id === {int(target)} && S.msgsConvId === {int(target)}', timeout=12)

  def assert_clean(self, c):
    res = c.eval('({ errs: window.__errs || [], csp: window.__csp || [] })')
    self.assertEqual(res['errs'], [], f'JS errors: {res["errs"]}')
    self.assertEqual(res['csp'], [], f'CSP violations: {res["csp"]}')

  def api_ops(self, ops, expected_rev=None):
    if expected_rev is None:
      expected_rev = self.home.owner.call('GET', '/api/v1/atrium')['rev']
    return self.home.owner.call('POST', '/api/v1/atrium/ops', {'expected_rev': expected_rev, 'ops': ops})

  def test_01_zero_footprint_empty_and_guest_isolation(self):
    # Ordinary inline chat widget must NOT trigger Atrium bundle or API fetch when empty.
    w = self.send_widget('Chat Calc', in_task_conv=True)
    for width, height in ((1440, 900), (1280, 800), (1024, 768), (390, 844)):
      for theme in ('light', 'dark'):
        c = self.open_page(width=width, height=height, theme=theme)
        self.open_conv(c)
        c.wait_for(f'!!document.querySelector(\'.lw-card[data-widget-mid="{w["id"]}"]\')', timeout=10)
        st = c.eval("""(() => {
          const tb = document.querySelector('.topbar');
          const r = tb.getBoundingClientRect();
          const f = window.__fetches.filter((u) => u.includes('atrium'));
          return {
            hasBar: !!document.getElementById('atrium-bar'),
            hasLive: !!document.getElementById('atrium-live'),
            hasCss: !!document.querySelector('link[href*="atrium.css"]'),
            atriumFetches: f,
            tbH: Math.round(r.height),
          };
        })()""")
        self.assertFalse(st['hasBar'])
        self.assertFalse(st['hasLive'])
        self.assertFalse(st['hasCss'])
        self.assertEqual(st['atriumFetches'], [])
        if width >= 960:
          self.assertEqual(st['tbH'], 56)
        self.assert_clean(c)

    # Pin one widget as Owner, verify a Guest sees zero Atrium DOM/fetches/menu items.
    self.api_ops([{'op': 'pin', 'widget_message_id': w['id'], 'label': 'Calc', 'icon_ref': 'auto', 'folder_id': None, 'before': None}])
    inv = self.home.owner.call('POST', '/api/v1/admin/guests/invites', {'label': 'at_g1'})
    g_cli = Client(self.home.base)
    st, _ = g_cli.call('POST', '/api/v1/auth/guest/signup', {
      'code': inv['code'], 'username': 'at_g1', 'password': GUEST_PASSWORD,
    })
    self.assertEqual(st, 200)
    g_cookie = next(f'{ck.name}={ck.value}' for ck in g_cli.jar)
    gc = self.open_page(width=1280, height=800, cookie=g_cookie, base=self.home.base)
    gc.wait_for('S.me && S.me.role === "guest" && !!S.board', timeout=12)
    gst = gc.eval("""({
      bar: !!document.getElementById('atrium-bar'),
      live: !!document.getElementById('atrium-live'),
      fetches: window.__fetches.filter((u) => u.includes('atrium')),
      hasRev: 'atrium_rev' in S.board,
      hasCount: 'atrium_count' in S.board,
    })""")
    self.assertFalse(gst['bar'])
    self.assertFalse(gst['live'])
    self.assertEqual(gst['fetches'], [])
    self.assertFalse(gst['hasRev'])
    self.assertFalse(gst['hasCount'])
    self.assert_clean(gc)

  def test_02_first_pin_picker_conflict_and_zero_reload(self):
    w = self.send_widget('Poker Table', in_task_conv=True)
    c = self.open_page(width=1440, height=900, theme='light')
    self.open_conv(c)
    sel = f'.lw-card[data-widget-mid="{w["id"]}"]'
    c.wait_for(f'!!document.querySelector(\'{sel} iframe\')', timeout=12)
    # Wait for frame ready so __loads is recorded.
    c.wait_for(f'document.querySelector(\'{sel}\').dataset.state === "ready"', timeout=12)

    # Open More menu: confirm Pin to Atrium is separate from Pin message.
    c.eval(f'document.querySelector(\'{sel} .lw-tool[aria-label="More"]\').click()')
    menu_labels = c.eval('Array.from(document.querySelectorAll(".lw-menu button")).map((b) => b.textContent)')
    self.assertIn('Pin message', menu_labels)
    self.assertIn('Pin to Atrium', menu_labels)

    # Click Pin to Atrium -> Cancel leaves header empty.
    c.eval('Array.from(document.querySelectorAll(".lw-menu button")).find((b) => b.textContent === "Pin to Atrium").click()')
    c.wait_for('!!document.querySelector(".atrium-pop.is-picker")', timeout=10)
    pw = c.eval('Math.round(document.querySelector(".atrium-pop.is-picker").getBoundingClientRect().width)')
    self.assertLessEqual(pw, 322)
    c.eval('Array.from(document.querySelectorAll(".atrium-pop.is-picker button")).find((b) => b.textContent === "Cancel").click()')
    time.sleep(0.15)
    self.assertIsNone(c.eval('document.getElementById("atrium-bar")'))

    # Open picker again, pick glyph + tone, change label -> Pin commits.
    c.eval(f'document.querySelector(\'{sel} .lw-tool[aria-label="More"]\').click()')
    c.eval('Array.from(document.querySelectorAll(".lw-menu button")).find((b) => b.textContent === "Pin to Atrium").click()')
    c.wait_for('!!document.querySelector(".atrium-pop.is-picker")', timeout=10)
    c.eval("""(() => {
      const inp = document.querySelector('.atrium-picker-input');
      inp.value = 'Poker Night';
      inp.dispatchEvent(new Event('input', { bubbles: true }));
      document.querySelector('.atrium-glyph-btn[data-glyph="trophy"]').click();
      document.querySelector('.atrium-swatch-btn[data-tone="teal"]').click();
      document.querySelector('.atrium-picker-foot button[type="submit"]').click();
    })()""")
    c.wait_for('!!document.querySelector(\'#atrium-bar [data-at-mid="' + str(w['id']) + '"]\')', timeout=10)

    # Verify Light & Dark computed multi-layer bevel + drop shadow on Direction B tiles.
    rim_light = c.eval('getComputedStyle(document.querySelector("#atrium-bar .atrium-tile")).boxShadow')
    self.assertIn('inset', rim_light)
    self.assertIn('0.36', rim_light)
    c.eval('document.documentElement.dataset.theme = "dark"')
    c.wait_for('getComputedStyle(document.querySelector("#atrium-bar .atrium-tile")).boxShadow.includes("0.26")', timeout=3)
    c.eval('document.documentElement.dataset.theme = "light"')
    c.wait_for('getComputedStyle(document.querySelector("#atrium-bar .atrium-tile")).boxShadow.includes("0.36")', timeout=3)

    # Launch widget into persistent stage, confirm iframe loads count stays 1 across edit + 409 stale_rev.
    c.eval(f'document.querySelector(\'#atrium-bar [data-at-mid="{w["id"]}"]\').click()')
    c.wait_for(f'!!document.querySelector(\'#widget-stage .lw-card[data-widget-mid="{w["id"]}"] iframe\')', timeout=12)
    c.wait_for(f'document.querySelector(\'#widget-stage .lw-card[data-widget-mid="{w["id"]}"]\').dataset.state === "ready"', timeout=12)
    frame_ref_ok = c.eval(f'window.__savedFrame = document.querySelector(\'#widget-stage .lw-card[data-widget-mid="{w["id"]}"] iframe\'); !!window.__savedFrame')
    self.assertTrue(frame_ref_ok)

    # R3: Open context menu at r1 ("Poker Night"), rename via server to "Remote Label" (r2), wait for SSE BEFORE clicking Change icon & label!
    srv_item = next(x for x in self.home.owner.call('GET', '/api/v1/atrium')['items'] if x['widget_message_id'] == w['id'])
    c.eval(f"""(() => {{
      const b = document.querySelector('#atrium-bar [data-at-mid="{w["id"]}"]');
      b.dispatchEvent(new MouseEvent('contextmenu', {{ bubbles: true, cancelable: true }}));
    }})()""")
    c.wait_for('!!document.querySelector(".atrium-pop.is-menu")', timeout=5)
    r_pre = self.api_ops([{'op': 'set_label', 'item_id': srv_item['id'], 'label': 'Remote Label'}])
    c.wait_for(f'atriumUI && atriumUI.getState().rev === {r_pre["rev"]}', timeout=10)
    c.eval('Array.from(document.querySelectorAll(".atrium-pop.is-menu button")).find((b) => b.textContent.startsWith("Change icon")).click()')
    c.wait_for('!!document.querySelector(".atrium-pop.is-picker")', timeout=5)
    self.assertEqual(c.eval('document.querySelector(".atrium-picker-input").value'), 'Remote Label', 'picker must load live r2 label, never stale r1 menu snapshot')
    # Saving without changes keeps "Remote Label" intact.
    c.eval('document.querySelector(\'.atrium-picker-foot button[type="submit"]\').click()')
    c.wait_for('!document.querySelector(".atrium-pop.is-picker")', timeout=8)
    srv_after_noop = next(x for x in self.home.owner.call('GET', '/api/v1/atrium')['items'] if x['widget_message_id'] == w['id'])
    self.assertEqual(srv_after_noop['label'], 'Remote Label')

    # Open Customize picker, bump rev out-of-band via server BEFORE clicking Save -> 409 stale_rev preserves draft!
    c.eval(f"""(() => {{
      const b = document.querySelector('#atrium-bar [data-at-mid="{w["id"]}"]');
      b.dispatchEvent(new MouseEvent('contextmenu', {{ bubbles: true, cancelable: true }}));
    }})()""")
    c.wait_for('!!document.querySelector(".atrium-pop.is-menu")', timeout=5)
    c.eval('Array.from(document.querySelectorAll(".atrium-pop.is-menu button")).find((b) => b.textContent.startsWith("Change icon")).click()')
    c.wait_for('!!document.querySelector(".atrium-pop.is-picker")', timeout=5)
    c.eval("""(() => {
      const inp = document.querySelector('.atrium-picker-input');
      inp.value = 'Draft Saved';
      inp.dispatchEvent(new Event('input', { bubbles: true }));
      document.querySelector('.atrium-swatch-btn[data-tone="ochre"]').click();
    })()""")
    # Force out-of-band server rev bump AND wait for SSE r2 to arrive BEFORE clicking Save!
    bumped = self.api_ops([{'op': 'folder_create', 'name': 'Other', 'before': None, 'temp_id': 'f1'}])
    c.wait_for(f'atriumUI && atriumUI.getState().rev === {bumped["rev"]}', timeout=10)
    # Click Save -> expect inline conflict warning with draft preserved, server NOT overwritten!
    c.eval('document.querySelector(\'.atrium-picker-foot button[type="submit"]\').click()')
    c.wait_for('!document.querySelector(".atrium-picker-warn").hidden', timeout=8)
    kept = c.eval('document.querySelector(".atrium-picker-input").value')
    self.assertEqual(kept, 'Draft Saved')
    srv_mid = next(x for x in self.home.owner.call('GET', '/api/v1/atrium')['items'] if x['widget_message_id'] == w['id'])
    self.assertEqual(srv_mid['label'], 'Remote Label', 'first Save after concurrent SSE must not overwrite server')
    # Re-click Save -> succeeds cleanly against bumped rev without reloading iframe, restoring focus to item button.
    c.eval('document.querySelector(\'.atrium-picker-foot button[type="submit"]\').click()')
    c.wait_for('!document.querySelector(".atrium-pop.is-picker")', timeout=8)
    c.wait_for(f'document.querySelector(\'#atrium-bar [data-at-mid="{w["id"]}"]\').getAttribute("aria-label") === "Draft Saved"', timeout=8)
    active_info = c.eval('({ tag: document.activeElement?.tagName, mid: document.activeElement?.getAttribute("data-at-mid") })')
    self.assertNotEqual(active_info['tag'], 'BODY', f'focus must not fall back to BODY after label save: {active_info}')
    self.assertEqual(active_info['mid'], str(w['id']))
    same_frame = c.eval(f'document.querySelector(\'#widget-stage .lw-card[data-widget-mid="{w["id"]}"] iframe\') === window.__savedFrame')
    self.assertTrue(same_frame, 'editing icon/label must never reload widget iframe')
    self.assert_clean(c)

  def test_03_folders_2x2_popovers_overflow_and_responsive_budgets(self):
    ws = [self.send_widget(f'App {i}') for i in range(1, 8)]
    # Create folder F1 with 1 app, then grow to 6 apps (verifying ghost quadrants -> 3-col -> inherited dot).
    self.api_ops([
      {'op': 'folder_create', 'name': 'Lab', 'before': None, 'temp_id': 'lab'},
      {'op': 'pin', 'widget_message_id': ws[0]['id'], 'label': 'One', 'icon_ref': 'glyph:flask:sage', 'folder_id': 'lab', 'before': None},
    ])
    c = self.open_page(width=1440, height=900, theme='dark')
    c.wait_for('!!document.querySelector("#atrium-bar [data-at-folder]")', timeout=10)
    f_info = c.eval("""(() => {
      const f = document.querySelector('#atrium-bar .atrium-tile.is-folder');
      const minis = Array.from(f.querySelectorAll('.atrium-mini')).map((el) => {
        const r = el.getBoundingClientRect();
        return { w: r.width, h: r.height };
      });
      return {
        bg: getComputedStyle(f).backgroundColor,
        shadow: getComputedStyle(f).boxShadow,
        ghosts: f.querySelectorAll('.atrium-mini.is-ghost').length,
        filled: f.querySelectorAll('.atrium-mini:not(.is-ghost)').length,
        miniSvgs: f.querySelectorAll('.atrium-mini svg').length,
        minis,
      };
    })()""")
    self.assertEqual(f_info['bg'], 'rgba(255, 255, 255, 0.09)')
    self.assertIn('inset', f_info['shadow'])
    self.assertEqual(f_info['filled'], 1)
    self.assertEqual(f_info['ghosts'], 3)
    self.assertEqual(f_info['miniSvgs'], 0, '28px folder minis must not draw glyphs')
    for mr in f_info['minis']:
      self.assertGreaterEqual(mr['w'], 8.0, f'28px dark folder mini collapsed: {mr}')
      self.assertGreaterEqual(mr['h'], 8.0, f'28px dark folder mini collapsed: {mr}')
    c.eval('document.documentElement.dataset.theme = "light"')
    light_minis = c.eval('Array.from(document.querySelectorAll("#atrium-bar .atrium-tile.is-folder .atrium-mini")).map((el) => ({ w: el.getBoundingClientRect().width, h: el.getBoundingClientRect().height }))')
    for mr in light_minis:
      self.assertGreaterEqual(mr['w'], 8.0, f'28px light folder mini collapsed: {mr}')
      self.assertGreaterEqual(mr['h'], 8.0, f'28px light folder mini collapsed: {mr}')
    c.eval('document.documentElement.dataset.theme = "dark"')

    # Add 5 more apps to Lab (6 total) + 1 top-level app.
    ops = [{'op': 'pin', 'widget_message_id': ws[i]['id'], 'label': f'App {i+1}', 'icon_ref': 'auto', 'folder_id': 1, 'before': None} for i in range(1, 6)]
    ops.append({'op': 'pin', 'widget_message_id': ws[6]['id'], 'label': 'Top 7', 'icon_ref': 'auto', 'folder_id': None, 'before': None})
    self.api_ops(ops)
    c.wait_for('document.querySelector("#atrium-bar [data-at-folder]").getAttribute("aria-label").includes("6 apps")', timeout=10)

    # Open Lab popover (6 apps -> 3 columns, 48px tiles with 10px glyphs).
    c.eval('document.querySelector("#atrium-bar [data-at-folder]").click()')
    c.wait_for('!!document.querySelector(".atrium-pop.is-folder.is-cols-3")', timeout=6)
    self.assertEqual(c.eval('document.querySelectorAll(".atrium-pop.is-folder .atrium-grid-cell").length'), 6)
    # Verify 48px folder mini geometry inside an overflowed nested folder check via direct build helper.
    lg_minis = c.eval("""(() => {
      const d = document.createElement('div');
      d.className = 'atrium-tile is-folder is-lg';
      for (let i = 0; i < 4; i++) { const m = document.createElement('span'); m.className = 'atrium-mini'; d.appendChild(m); }
      document.body.appendChild(d);
      const rs = Array.from(d.querySelectorAll('.atrium-mini')).map((el) => ({ w: el.getBoundingClientRect().width, h: el.getBoundingClientRect().height }));
      d.remove();
      return rs;
    })()""")
    for mr in lg_minis:
      self.assertGreaterEqual(mr['w'], 14.0, f'48px folder mini collapsed: {mr}')
      self.assertGreaterEqual(mr['h'], 14.0, f'48px folder mini collapsed: {mr}')
    # Launch 6th app (outside first 4 thumbnails) -> folder inherits activity dot!
    c.eval(f'document.querySelector(\'.atrium-pop.is-folder [data-at-mid="{ws[5]["id"]}"]\').click()')
    c.wait_for('!!document.querySelector("#atrium-bar [data-at-folder] .atrium-dot")', timeout=12)

    # Verify top-right Needs you pip coexists with bottom running dot.
    c.eval(f'atriumUI.on("rt", [{{ mid: {ws[6]["id"]}, title: "Top 7", minimized: true, needsYou: true, audioPlaying: false, visible: false, staged: true }}])')
    coexist = c.eval(f'(() => {{ const b = document.querySelector(\'#atrium-bar [data-at-mid="{ws[6]["id"]}"]\'); return {{ dot: !!b?.querySelector(".atrium-dot"), pip: !!b?.querySelector(".atrium-needs-pip") }}; }})()')
    self.assertTrue(coexist['dot'] and coexist['pip'], f'Needs you pip must coexist with bottom dot: {coexist}')

    # Check responsive width budgets with 7 top-level items (Lab + 6 more top items).
    extra_ws = [self.send_widget(f'Top {i}') for i in range(1, 7)]
    self.api_ops([{'op': 'pin', 'widget_message_id': m['id'], 'label': f'T{i}', 'icon_ref': 'auto', 'folder_id': None, 'before': None} for i, m in enumerate(extra_ws)])
    c.send('Emulation.setDeviceMetricsOverride', {'width': 1100, 'height': 900, 'deviceScaleFactor': 1, 'mobile': False})
    c.wait_for('!!document.querySelector("#atrium-bar [data-at-overflow]")', timeout=10)

    for w, h in ((1440, 900), (1280, 800), (1024, 768), (390, 844)):
      c.send('Emulation.setDeviceMetricsOverride', {'width': w, 'height': h, 'deviceScaleFactor': 1, 'mobile': w < 640})
      time.sleep(0.25)
      m = c.eval("""(() => {
        const bar = document.getElementById('atrium-bar');
        const qs = document.getElementById('qs-open');
        const tb = document.querySelector('.topbar');
        const cells = Array.from(bar.querySelectorAll('.atrium-cell'));
        return {
          count: cells.length,
          guestsGap: bar.getBoundingClientRect().left - document.querySelector('.tab[data-tab="guests"]').getBoundingClientRect().right,
          tbH: Math.round(tb.getBoundingClientRect().height),
          barRight: Math.round(bar.getBoundingClientRect().right),
          qsLeft: Math.round(qs.getBoundingClientRect().left),
          barTop: Math.round(bar.getBoundingClientRect().top),
          qsTop: Math.round(qs.getBoundingClientRect().top),
          cellW: cells[0] ? Math.round(cells[0].getBoundingClientRect().width) : 0,
          cellH: cells[0] ? Math.round(cells[0].getBoundingClientRect().height) : 0,
        };
      })()""")
      if w < 640:
        self.assertEqual(m['count'], 1, f'width={w} cells={m}')
      else:                                                  # Task #444: the free room decides, not a fixed cap
        self.assertGreaterEqual(m['guestsGap'], 8, f'width={w} cells={m}')
      self.assertLessEqual(m['barRight'], m['qsLeft'] + 2, f'width={w} bar must sit before Search')
      if w >= 960:
        self.assertEqual(m['tbH'], 56, f'width={w} desktop header height')
      else:
        self.assertEqual(m['cellW'], 44)
        self.assertEqual(m['cellH'], 44)
        self.assertLess(abs(m['barTop'] - m['qsTop']), 6, '390px Atrium must sit on row 1 beside Search')

    # On a desktop too narrow for every app, verify the focused app in More keeps focus across SSE repaint BEFORE Escape.
    c.send('Emulation.setDeviceMetricsOverride', {'width': 1100, 'height': 900, 'deviceScaleFactor': 1, 'mobile': False})
    c.wait_for('!!document.querySelector("#atrium-bar [data-at-overflow]") && document.querySelectorAll("#atrium-bar .atrium-cell").length > 1', timeout=5)
    c.eval('document.querySelector("#atrium-bar [data-at-overflow]").click()')
    c.wait_for('!!document.querySelector(".atrium-pop.is-overflow")', timeout=6)
    at_1440 = c.eval('document.activeElement?.matches(".atrium-pop.is-overflow .atrium-grid-cell") && document.activeElement.getAttribute("data-at-key")')
    self.assertTrue(at_1440, 'a keyboard open starts on the first app (Task #457: no Arrange button)')
    bumped_1440 = self.api_ops([{'op': 'folder_rename', 'folder_id': 1, 'name': 'Lab D1440'}])
    c.wait_for(f'atriumUI.getState().rev === {bumped_1440["rev"]}', timeout=10)
    foc_1440 = c.eval('({ tag: document.activeElement?.tagName, key: document.activeElement?.getAttribute("data-at-key"), conn: !!document.activeElement?.isConnected })')
    self.assertEqual(foc_1440, {'tag': 'BUTTON', 'key': at_1440, 'conn': True}, f'desktop More focus lost on SSE repaint: {foc_1440}')
    _press(c, 'Escape', 'Escape', 27)
    c.wait_for('!document.querySelector(".atrium-pop.is-overflow")', timeout=5)

    # On 390px, verify overflow opens as a bottom sheet and aria-expanded + header focus hold across SSE repaint BEFORE Escape.
    c.send('Emulation.setDeviceMetricsOverride', {'width': 390, 'height': 844, 'deviceScaleFactor': 1, 'mobile': True})
    time.sleep(0.25)
    self.assertEqual(c.eval('document.querySelector("#atrium-bar [data-at-overflow]").getAttribute("aria-expanded")'), 'false')
    c.eval('document.querySelector("#atrium-bar [data-at-overflow]").click()')
    c.wait_for('!!document.querySelector(".atrium-pop.is-overflow.is-sheet")', timeout=6)
    self.assertEqual(c.eval('document.querySelector("#atrium-bar [data-at-overflow]").getAttribute("aria-expanded")'), 'true')
    c.eval('document.querySelector(\'.atrium-pop.is-overflow [data-at-pop-act="ov-close"]\').focus()')
    # Trigger SSE repaint while More popover is open -> focus stays on the header's Close button BEFORE Escape!
    bumped_ov = self.api_ops([{'op': 'folder_rename', 'folder_id': 1, 'name': 'Lab R2'}])
    c.wait_for(f'atriumUI.getState().rev === {bumped_ov["rev"]}', timeout=10)
    foc_390 = c.eval('({ tag: document.activeElement?.tagName, act: document.activeElement?.getAttribute("data-at-pop-act"), conn: !!document.activeElement?.isConnected })')
    self.assertEqual(foc_390, {'tag': 'BUTTON', 'act': 'ov-close', 'conn': True}, f'390px More focus lost on SSE repaint: {foc_390}')
    self.assertEqual(c.eval('document.querySelector("#atrium-bar [data-at-overflow]").getAttribute("aria-expanded")'), 'true')
    _press(c, 'Escape', 'Escape', 27)
    c.wait_for('!document.querySelector(".atrium-pop.is-overflow")', timeout=5)
    self.assertEqual(c.eval('document.querySelector("#atrium-bar [data-at-overflow]").getAttribute("aria-expanded")'), 'false')
    self.assertNotEqual(c.eval('document.activeElement?.tagName'), 'BODY')
    self.assert_clean(c)

  def test_04_arrange_jiggle_folder_dwell_empty_folders_keyboard_and_governance(self):
    w1 = self.send_widget('Alpha')
    w2 = self.send_widget('Beta')
    w3 = self.send_widget('Gamma')
    # Create an empty folder (hidden from bar) and pin 3 apps.
    self.api_ops([
      {'op': 'folder_create', 'name': 'HiddenEmpty', 'before': None, 'temp_id': 'e1'},
      # Task #430: a new pin goes to the left, so pin in reverse for Alpha, Beta, Gamma.
      {'op': 'pin', 'widget_message_id': w3['id'], 'label': 'Gamma', 'icon_ref': 'auto', 'folder_id': None, 'before': None},
      {'op': 'pin', 'widget_message_id': w2['id'], 'label': 'Beta', 'icon_ref': 'auto', 'folder_id': None, 'before': None},
      {'op': 'pin', 'widget_message_id': w1['id'], 'label': 'Alpha', 'icon_ref': 'auto', 'folder_id': None, 'before': None},
    ])
    c = self.open_page(width=1440, height=900, theme='light', reduced_motion=True)
    c.wait_for('document.querySelectorAll("#atrium-bar .atrium-cell").length === 3', timeout=10)
    self.assertIsNone(c.eval('document.querySelector("#atrium-bar [data-at-folder]")'), 'empty folder must stay hidden from bar')

    # 1. Short hold / >10px move must NOT enter Arrange mode.
    c.eval("""(() => {
      const b = document.querySelector('#atrium-bar .atrium-cell');
      b.dispatchEvent(new PointerEvent('pointerdown', { pointerId: 1, button: 0, clientX: 500, clientY: 28, bubbles: true }));
      b.dispatchEvent(new PointerEvent('pointermove', { pointerId: 1, clientX: 520, clientY: 28, bubbles: true }));
      b.dispatchEvent(new PointerEvent('pointerup', { pointerId: 1, bubbles: true }));
    })()""")
    time.sleep(0.5)
    self.assertFalse(c.eval('document.getElementById("atrium-bar").classList.contains("is-arranging")'))

    # 2. 450ms hold enters Arrange mode; reduced-motion renders stationary dashed outline.
    c.eval("""(() => {
      const b = document.querySelector('#atrium-bar .atrium-cell');
      b.dispatchEvent(new PointerEvent('pointerdown', { pointerId: 2, button: 0, clientX: 500, clientY: 28, bubbles: true }));
    })()""")
    c.wait_for('document.getElementById("atrium-bar").classList.contains("is-arranging")', timeout=3)
    c.eval('document.dispatchEvent(new PointerEvent("pointerup", { pointerId: 2, bubbles: true }))')
    outline = c.eval('getComputedStyle(document.querySelector("#atrium-bar .atrium-cell.is-editable .atrium-tile")).outlineStyle')
    self.assertEqual(outline, 'dashed')

    # 3. Hidden empty folder is visible in Owner Arrange overflow and can be deleted cleanly.
    c.eval('document.querySelector("#atrium-bar [data-at-overflow]").click()')
    c.wait_for('!!document.querySelector(".atrium-pop.is-overflow [data-at-empty-folder]")', timeout=5)
    c.eval('document.querySelector(".atrium-empty-row button:last-child").click()')
    c.wait_for('!document.querySelector("[data-at-empty-folder]")', timeout=5)
    self.assertEqual(self.home.owner.call('GET', '/api/v1/atrium')['folders'], [])

    # 4. 4-layer Escape: close overflow -> exit Arrange.
    _press(c, 'Escape', 'Escape', 27)
    c.wait_for('!document.querySelector(".atrium-pop.is-overflow")', timeout=5)
    _press(c, 'Escape', 'Escape', 27)
    c.wait_for('!document.getElementById("atrium-bar").classList.contains("is-arranging")', timeout=5)

    # 4b. Consecutive long-press after a completed hold: 1px move must NOT abort 2nd hold (no leaked listeners).
    c.eval("""(() => {
      const b = document.querySelector('#atrium-bar .atrium-cell');
      b.dispatchEvent(new PointerEvent('pointerdown', { pointerId: 12, button: 0, clientX: 500, clientY: 28, bubbles: true }));
    })()""")
    time.sleep(0.1)
    c.eval("""(() => {
      document.dispatchEvent(new PointerEvent('pointermove', { pointerId: 12, clientX: 501, clientY: 28, bubbles: true }));
    })()""")
    c.wait_for('document.getElementById("atrium-bar").classList.contains("is-arranging")', timeout=3)
    c.eval('document.dispatchEvent(new PointerEvent("pointerup", { pointerId: 12, bubbles: true }))')
    _press(c, 'Escape', 'Escape', 27)
    c.wait_for('!document.getElementById("atrium-bar").classList.contains("is-arranging")', timeout=5)

    # 5. Keyboard roving + Shift+F10 -> Arrange -> Space grab -> ArrowRight -> Enter commits move.
    c.eval('document.querySelector("#atrium-bar .atrium-cell").focus()')
    _press(c, 'F10', 'F10', 121, modifiers=8)
    c.wait_for('!!document.querySelector(".atrium-pop.is-menu")', timeout=5)
    c.eval('Array.from(document.querySelectorAll(".atrium-pop.is-menu button")).find((b) => b.textContent === "Arrange").click()')
    c.wait_for('document.getElementById("atrium-bar").classList.contains("is-arranging")', timeout=5)
    c.eval('document.querySelector("#atrium-bar .atrium-cell").focus()')
    _press(c, ' ', 'Space', 32)
    c.wait_for('!!document.querySelector("#atrium-bar .atrium-cell.is-kb-grabbed")', timeout=5)
    _press(c, 'ArrowRight', 'ArrowRight', 39)
    _press(c, 'Enter', 'Enter', 13)
    c.wait_for('document.querySelector("#atrium-bar .atrium-cell").getAttribute("aria-label") === "Beta"', timeout=8)

    # 6. Drag cancel on Escape (920ms dwell at 125% DPR) & pointercancel leaves order unchanged, clears drop class & consumes trailing click.
    rev_before_cancel = self.home.owner.call('GET', '/api/v1/atrium')['rev']
    c.send('Emulation.setDeviceMetricsOverride', {'width': 1440, 'height': 900, 'deviceScaleFactor': 1.25, 'mobile': False})
    geo = c.eval("""(() => {
      const cells = Array.from(document.querySelectorAll('#atrium-bar .atrium-cell'));
      const src = cells[0], dst = cells[1];
      const sr = src.getBoundingClientRect(), dr = dst.getBoundingClientRect();
      window.__released = 0;
      const origRel = src.releasePointerCapture;
      src.releasePointerCapture = function (id) { window.__released += 1; if (origRel) try { return origRel.call(this, id); } catch (_e) {} };
      return { sx: sr.left + sr.width / 2, sy: sr.top + sr.height / 2, dx: dr.left + dr.width / 2, dy: dr.top + dr.height / 2 };
    })()""")
    c.send('Input.dispatchMouseEvent', {'type': 'mouseMoved', 'x': geo['sx'], 'y': geo['sy']})
    c.send('Input.dispatchMouseEvent', {'type': 'mousePressed', 'x': geo['sx'], 'y': geo['sy'], 'button': 'left', 'buttons': 1, 'clickCount': 1})
    c.send('Input.dispatchMouseEvent', {'type': 'mouseMoved', 'x': geo['dx'], 'y': geo['dy'], 'button': 'left', 'buttons': 1})
    time.sleep(0.92)
    c.wait_for('!!document.querySelector("#atrium-bar .atrium-cell.is-drop-folder")', timeout=2)
    _press(c, 'Escape', 'Escape', 27)
    self.assertIsNone(c.eval('document.querySelector("#atrium-bar .atrium-cell.is-drop-folder")'))
    self.assertGreaterEqual(c.eval('window.__released || 0'), 1, 'Escape during drag must release pointer capture')
    # Release mouse on source (real trailing click on source must NOT open menu!).
    c.send('Input.dispatchMouseEvent', {'type': 'mouseReleased', 'x': geo['sx'], 'y': geo['sy'], 'button': 'left', 'buttons': 0, 'clickCount': 1})
    time.sleep(0.1)
    self.assertIsNone(c.eval('document.querySelector(".atrium-pop.is-menu")'), 'trailing click after Escape drag cancel must not open menu')
    self.assertEqual(self.home.owner.call('GET', '/api/v1/atrium')['rev'], rev_before_cancel)
    c.send('Emulation.setDeviceMetricsOverride', {'width': 1440, 'height': 900, 'deviceScaleFactor': 1, 'mobile': False})

    # Slow 820ms reorder drop must NOT open source menu on trailing click.
    c.eval("""(() => {
      const cells = Array.from(document.querySelectorAll('#atrium-bar .atrium-cell'));
      const src = cells[0], dst = cells[1];
      const dr = dst.getBoundingClientRect();
      src.dispatchEvent(new PointerEvent('pointerdown', { pointerId: 11, button: 0, clientX: src.getBoundingClientRect().left + 18, clientY: 28, bubbles: true }));
      src.dispatchEvent(new PointerEvent('pointermove', { pointerId: 11, clientX: dr.right - 2, clientY: 28, bubbles: true }));
    })()""")
    time.sleep(0.82)
    c.eval("""(() => {
      const src = document.querySelector('#atrium-bar .atrium-cell');
      document.dispatchEvent(new PointerEvent('pointerup', { pointerId: 11, bubbles: true }));
      src.dispatchEvent(new MouseEvent('click', { bubbles: true, cancelable: true }));
    })()""")
    time.sleep(0.1)
    self.assertIsNone(c.eval('document.querySelector(".atrium-pop.is-menu")'), 'trailing click after slow 820ms drag must not open menu')
    c.wait_for('document.querySelector("#atrium-bar .atrium-cell").getAttribute("aria-label") === "Alpha"', timeout=8)

    rev_before_pcancel = self.home.owner.call('GET', '/api/v1/atrium')['rev']
    c.eval("""(() => {
      const cells = Array.from(document.querySelectorAll('#atrium-bar .atrium-cell'));
      const src = cells[0], dst = cells[1];
      const dr = dst.getBoundingClientRect();
      src.dispatchEvent(new PointerEvent('pointerdown', { pointerId: 10, button: 0, clientX: src.getBoundingClientRect().left + 18, clientY: 28, bubbles: true }));
      src.dispatchEvent(new PointerEvent('pointermove', { pointerId: 10, clientX: dr.left + 4, clientY: 28, bubbles: true }));
      src.dispatchEvent(new PointerEvent('pointercancel', { pointerId: 10, bubbles: true }));
    })()""")
    self.assertEqual(self.home.owner.call('GET', '/api/v1/atrium')['rev'], rev_before_pcancel)

    # 7. Middle-50% 500ms dwell creates folder atomically via temp_id + rename dialog opens; Escape restores focus to folder button (not BODY).
    c.eval("""(() => {
      const cells = Array.from(document.querySelectorAll('#atrium-bar .atrium-cell'));
      const src = cells[0];
      const dst = cells[1];
      const dr = dst.getBoundingClientRect();
      src.dispatchEvent(new PointerEvent('pointerdown', { pointerId: 3, button: 0, clientX: src.getBoundingClientRect().left + 18, clientY: 28, bubbles: true }));
      src.dispatchEvent(new PointerEvent('pointermove', { pointerId: 3, clientX: dr.left + dr.width / 2, clientY: dr.top + dr.height / 2, bubbles: true }));
    })()""")
    c.wait_for('!!document.querySelector("#atrium-bar .atrium-cell.is-drop-folder")', timeout=4)
    c.eval('document.dispatchEvent(new PointerEvent("pointerup", { pointerId: 3, bubbles: true }))')
    c.wait_for('!!document.querySelector("#atrium-bar [data-at-folder]") && !!document.querySelector(".atrium-pop.is-picker")', timeout=8)
    _press(c, 'Escape', 'Escape', 27)
    c.wait_for('!document.querySelector(".atrium-pop.is-picker")', timeout=5)
    after_esc = c.eval('({ tag: document.activeElement?.tagName, fid: document.activeElement?.getAttribute("data-at-folder") })')
    self.assertNotEqual(after_esc['tag'], 'BODY', f'Escape after drag-created folder rename must not leave focus on BODY: {after_esc}')
    self.assertTrue(bool(after_esc['fid']))
    self.assertEqual(len(self.home.owner.call('GET', '/api/v1/atrium')['folders']), 1)
    self.assertEqual(self.home.owner.call('GET', '/api/v1/atrium')['folders'][0]['item_count'], 2)
    self.assert_clean(c)

  def test_05_guest_and_ended_badges_and_navigation(self):
    w_live = self.send_widget('Live Stats', in_task_conv=True)
    # Create a real Guest-authored widget via invite project_grants + trusted origin.
    proj_id = self.home.owner.call('GET', '/api/v1/board')['projects'][0]['id']
    proj_cid = self.home.owner.call('GET', '/api/v1/board')['projects'][0]['conversation_id']
    inv = self.home.owner.call('POST', '/api/v1/admin/guests/invites', {
      'label': 'at_g2',
      'can_message_agents': True,
      'can_create_live_widget': True,
      'project_grants': [{'project_id': proj_id, 'edit_widget_state': 1, 'wake': 'all'}],
    })
    g_client = Client(self.home.base)
    st, gs = g_client.call('POST', '/api/v1/auth/guest/signup', {
      'code': inv['code'], 'username': 'at_g2', 'password': GUEST_PASSWORD,
    })
    self.assertEqual(st, 200, gs)
    g_pid = gs['user']['principal_id']
    self.home.owner.call('PATCH', f'/api/v1/admin/guests/{g_pid}', {'trusted_origin': TRUSTED_HOME})
    st, g_resp = g_client.call('POST', f'/api/v1/conversations/{proj_cid}/widgets', {
      'html': '<b>guest</b>', 'mode': 'static', 'title': 'Guest App', 'summary': 'gsum',
    })
    self.assertEqual(st, 201, g_resp)
    g_msg = g_resp['message']
    self.api_ops([
      {'op': 'pin', 'widget_message_id': g_msg['id'], 'label': 'GApp', 'icon_ref': 'auto', 'folder_id': None, 'before': None},
      {'op': 'pin', 'widget_message_id': w_live['id'], 'label': 'Stats', 'icon_ref': 'auto', 'folder_id': None, 'before': None},
    ])
    c = self.open_page(width=1280, height=800)
    c.wait_for(f'!!document.querySelector(\'#atrium-bar [data-at-mid="{g_msg["id"]}"] .atrium-guest-pip\')', timeout=10)

    # Open Stats runtime, then end it from the server -> immediate runtime detach + Ended badge.
    c.eval(f'document.querySelector(\'#atrium-bar [data-at-mid="{w_live["id"]}"]\').click()')
    c.wait_for(f'!!document.querySelector(\'#widget-stage .lw-card[data-widget-mid="{w_live["id"]}"]\')', timeout=12)
    st_live = self.home.agents['dario'].call('GET', f'/api/v1/messages/{w_live["id"]}/widget')
    self.home.agents['dario'].call('PATCH', f'/api/v1/messages/{w_live["id"]}/widget', {'expected_rev': st_live['rev'], 'ended': True})
    c.wait_for(f'!!document.querySelector(\'#atrium-bar [data-at-mid="{w_live["id"]}"] .atrium-ended-pip\')', timeout=10)
    self.assertIsNone(c.eval(f'document.querySelector(\'#widget-stage .lw-card[data-widget-mid="{w_live["id"]}"]\')'))

    # Click Ended tile -> navigates to original message without relaunching runtime.
    c.eval(f'document.querySelector(\'#atrium-bar [data-at-mid="{w_live["id"]}"]\').click()')
    c.wait_for(f'S.conv && S.conv.id === {self.conv}', timeout=10)
    self.assertIsNone(c.eval(f'document.querySelector(\'#widget-stage .lw-card[data-widget-mid="{w_live["id"]}"]\')'))
    self.assert_clean(c)

  def open_sender(self, mid, mode='normal'):
    s = Chrome().open_page(400, 300)
    self.addCleanup(s.close)
    s.navigate(f'{self.proxy.base}/__audio/sender.html?mid={mid}&mode={mode}')
    return s

  def click_frame_btn(self, c, mid, idx_offset_y=20, dx=44):
    sel = json.dumps(f'.lw-card[data-widget-mid="{mid}"] iframe')
    c.eval(f'document.querySelector({sel}).scrollIntoView({{block: "center"}}), true')
    c.eval('new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(() => setTimeout(() => r(true), 150))))')
    r = c.eval(f'(() => {{ const b = document.querySelector({sel}).getBoundingClientRect(); return [b.left, b.top]; }})()')
    x, y = r[0] + dx, r[1] + idx_offset_y
    c.send('Input.dispatchMouseEvent', {'type': 'mouseMoved', 'x': x, 'y': y})
    c.send('Input.dispatchMouseEvent', {'type': 'mousePressed', 'x': x, 'y': y, 'button': 'left', 'clickCount': 1})
    c.send('Input.dispatchMouseEvent', {'type': 'mouseReleased', 'x': x, 'y': y, 'button': 'left', 'clickCount': 1})

  def test_06_audio_continuity_unpin_last_flip_multitab_and_restart(self):
    w_audio = self.send_widget('Music Player', html=t373.AUDIO_WIDGET_HTML, in_task_conv=True)
    w_other = self.send_widget('Notes App')
    self.broker.add_asset(w_audio['id'], asset_id=1, title='Long track.m4a', source_online=True)
    sender = self.open_sender(w_audio['id'])
    self.assertIsNotNone(sender)
    self.api_ops([
      {'op': 'pin', 'widget_message_id': w_audio['id'], 'label': 'Music', 'icon_ref': 'glyph:note:teal', 'folder_id': None, 'before': None},
      {'op': 'pin', 'widget_message_id': w_other['id'], 'label': 'Notes', 'icon_ref': 'glyph:doc:slate', 'folder_id': None, 'before': None},
    ])
    c = self.open_page(width=1440, height=900, spy_pc=True)
    c.wait_for(f'!!document.querySelector(\'#atrium-bar [data-at-mid="{w_audio["id"]}"]\')', timeout=10)
    # Launch audio widget from Atrium, present track via frame button, start real P2P transfer.
    c.eval(f'document.querySelector(\'#atrium-bar [data-at-mid="{w_audio["id"]}"]\').click()')
    sel = f'#widget-stage .lw-card[data-widget-mid="{w_audio["id"]}"]'
    c.wait_for(f'document.querySelector(\'{sel}\')?.dataset.state === "ready"', timeout=12)
    self.click_frame_btn(c, w_audio['id'], idx_offset_y=20, dx=44)
    c.wait_for(f'document.querySelector(\'{sel} .lw-audio\')?.dataset.audioState === "uncached"', timeout=10)
    c.eval(f'document.querySelector(\'{sel} .lw-audio-primary\').click()')

    # Minimize -> FLIP proxy created; skipped when html[data-kb="1"] hides topbar.
    c.eval(f'document.querySelector(\'{sel} .lw-tool[aria-label="Minimize widget"]\').click()')
    c.wait_for(f'document.querySelector(\'{sel}\').classList.contains("is-minimized")', timeout=5)
    c.eval('setTab("senate"); setTab("projects"); setTab("chats"); true')
    c.wait_for(f'document.querySelector(\'{sel} .lw-audio\')?.dataset.audioState === "cached"', timeout=25)
    self.assertEqual(c.eval('window.__pcCount'), 1, 'audio P2P transfer stays on single RTCPeerConnection')
    self.assertTrue(c.eval(f'document.querySelector(\'{sel}\').classList.contains("is-minimized")'))

    # Restore -> still same runtime; verify keyboard-hidden data-kb="1" skips FLIP proxy.
    c.eval(f'document.querySelector(\'#atrium-bar [data-at-mid="{w_audio["id"]}"]\').click()')
    c.wait_for(f'!document.querySelector(\'{sel}\').classList.contains("is-minimized")', timeout=5)
    c.eval('document.documentElement.dataset.kb = "1"')
    c.eval(f'document.querySelector(\'{sel} .lw-tool[aria-label="Minimize widget"]\').click()')
    c.wait_for(f'document.querySelector(\'{sel}\').classList.contains("is-minimized")', timeout=5)
    self.assertIsNone(c.eval('document.querySelector(".atrium-flip-proxy")'), 'FLIP proxy must be skipped when data-kb=1 hides topbar')
    c.eval('delete document.documentElement.dataset.kb')
    c.eval(f'document.querySelector(\'#atrium-bar [data-at-mid="{w_audio["id"]}"]\').click()')
    c.wait_for(f'!document.querySelector(\'{sel}\').classList.contains("is-minimized")', timeout=5)

    # Confirm active audio controller before unpinning.
    c.wait_for(f'(() => {{ const s = widgetAudioUI?.getControllerState?.("local:{w_audio["id"]}"); return !!s && (s.playing || s.playBlocked); }})()', timeout=5)
    aud_before = c.eval(f'widgetAudioUI.getControllerState("local:{w_audio["id"]}")')

    # Unpin Music while Notes stays pinned -> divider appears between Notes (curated) and Music (temp)!
    item_music = next(x for x in self.home.owner.call('GET', '/api/v1/atrium')['items'] if x['widget_message_id'] == w_audio['id'])
    self.api_ops([{'op': 'unpin', 'item_id': item_music['id']}])
    c.wait_for('!!document.querySelector("#atrium-bar .atrium-sep")', timeout=10)
    self.assertTrue(c.eval(f'!!document.querySelector(\'#atrium-bar [data-at-mid="{w_audio["id"]}"][data-at-temp="1"]\')'))
    aud_after = c.eval(f'widgetAudioUI.getControllerState("local:{w_audio["id"]}")')
    self.assertEqual(bool(aud_after and (aud_after.get('playing') or aud_after.get('playBlocked'))), bool(aud_before and (aud_before.get('playing') or aud_before.get('playBlocked'))))

    # In Arrange mode, temp icon must NOT show a corner minus button.
    c.eval('document.querySelector("#atrium-bar [data-at-temp]").dispatchEvent(new MouseEvent("contextmenu", { bubbles: true, cancelable: true }))')
    c.wait_for('!!document.querySelector(".atrium-pop.is-menu")', timeout=5)
    c.eval('Array.from(document.querySelectorAll(".atrium-pop.is-menu button")).find((b) => b.textContent === "Arrange").click()')
    c.wait_for('document.getElementById("atrium-bar").classList.contains("is-arranging")', timeout=5)
    self.assertIsNone(c.eval('document.querySelector("#atrium-bar [data-at-temp] .atrium-rm")'))

    # Open Tab 2, unpin last item (Notes) -> SSE count:0 must preserve Tab 1's local temp running runtime!
    t2 = _TabHandle(c, width=1440, height=900)
    self.addCleanup(t2.close)
    t2.navigate(self.proxy.base + '/')
    t2.wait_for('!!S.board', timeout=12)
    item_notes = next(x for x in self.home.owner.call('GET', '/api/v1/atrium')['items'] if x['widget_message_id'] == w_other['id'])
    self.api_ops([{'op': 'unpin', 'item_id': item_notes['id']}])
    c.wait_for('!document.querySelector("#atrium-bar .atrium-sep") && !!document.querySelector("#atrium-bar [data-at-temp]")', timeout=10)
    self.assertTrue(c.eval(f'!!document.querySelector(\'{sel}\')'), 'local running widget survives SSE count:0')

    # Close the temp widget -> exact original empty header restored!
    c.eval(f'document.querySelector(\'{sel} .lw-tool[aria-label="More"]\').click()')
    c.eval('Array.from(document.querySelectorAll(".lw-menu button")).find((b) => b.textContent === "Close widget").click()')
    c.wait_for('!document.getElementById("atrium-bar") && !document.getElementById("atrium-live")', timeout=10)

    # Re-pin Music, simulate hard browser restart -> pin restored, ZERO auto-launch / ZERO RTCPeerConnection!
    self.api_ops([{'op': 'pin', 'widget_message_id': w_audio['id'], 'label': 'Music', 'icon_ref': 'glyph:note:teal', 'folder_id': None, 'before': None}])
    c2 = self.open_page(width=1440, height=900, spy_pc=True)
    c2.wait_for(f'!!document.querySelector(\'#atrium-bar [data-at-mid="{w_audio["id"]}"]\')', timeout=10)
    time.sleep(0.5)
    self.assertEqual(c2.eval('document.querySelectorAll("#widget-stage .lw-card").length'), 0)
    self.assertEqual(c2.eval('window.__pcCount || 0'), 0)

    # Sign-out removes #atrium-bar and #atrium-live cleanly.
    c2.eval('signOut()')
    c2.wait_for('!document.getElementById("atrium-bar") && !document.getElementById("atrium-live")', timeout=10)
    self.assert_clean(c)
    self.assert_clean(c2)

  def test_07_r2_stale_delete_empty_cap_touch_drag_and_consul_peers(self):
    # --- A. Stale folder delete: SSE BEFORE clicking Delete folder AND SSE AFTER dialog open ---
    wa = self.send_widget('App A')
    wb = self.send_widget('App B')
    wc = self.send_widget('App C')
    self.api_ops([
      {'op': 'folder_create', 'name': 'Docs', 'before': None, 'temp_id': 'd1'},
      {'op': 'pin', 'widget_message_id': wa['id'], 'label': 'App A', 'icon_ref': 'auto', 'folder_id': 'd1', 'before': None},
    ])
    c = self.open_page(width=1440, height=900, theme='light')
    c.wait_for('!!document.querySelector("#atrium-bar [data-at-folder]")', timeout=10)
    fid = self.home.owner.call('GET', '/api/v1/atrium')['folders'][0]['id']
    c.eval('document.querySelector("#atrium-bar [data-at-folder]").dispatchEvent(new MouseEvent("contextmenu", { bubbles: true, cancelable: true }))')
    c.wait_for('!!document.querySelector(".atrium-pop.is-menu")', timeout=5)
    # R3: Concurrently add App B into the folder and wait for SSE r2 while context menu is open BEFORE clicking Delete folder!
    bumped_menu = self.api_ops([{'op': 'pin', 'widget_message_id': wb['id'], 'label': 'App B', 'icon_ref': 'auto', 'folder_id': fid, 'before': None}])
    c.wait_for(f'atriumUI.getState().rev === {bumped_menu["rev"]}', timeout=10)
    c.eval('Array.from(document.querySelectorAll(".atrium-pop.is-menu button")).find((b) => b.textContent === "Delete folder").click()')
    c.wait_for('!!document.querySelector(".atrium-confirm-desc")', timeout=5)
    desc_open = c.eval('document.querySelector(".atrium-confirm-desc").textContent')
    self.assertIn('2 apps', desc_open)
    self.assertIn('App B', desc_open)
    # Concurrently add App C into the folder AND wait for SSE r3 AFTER dialog opened!
    bumped = self.api_ops([{'op': 'pin', 'widget_message_id': wc['id'], 'label': 'App C', 'icon_ref': 'auto', 'folder_id': fid, 'before': None}])
    c.wait_for(f'atriumUI.getState().rev === {bumped["rev"]}', timeout=10)
    c.eval('Array.from(document.querySelectorAll(".atrium-confirm-acts button")).find((b) => b.textContent.includes("Unpin apps")).click()')
    c.wait_for('!document.querySelector(".atrium-picker-warn").hidden', timeout=5)
    desc_refreshed = c.eval('document.querySelector(".atrium-confirm-desc").textContent')
    self.assertIn('3 apps', desc_refreshed)
    self.assertIn('App C', desc_refreshed)
    # Verify App B & App C were NOT unpinned!
    srv_folder = self.home.owner.call('GET', '/api/v1/atrium')['folders'][0]
    self.assertEqual(srv_folder['item_count'], 3, 'stale Unpin apps must NOT silently unpin newly added App C')
    # Explicit second click succeeds cleanly.
    c.eval('Array.from(document.querySelectorAll(".atrium-confirm-acts button")).find((b) => b.textContent.includes("Unpin apps")).click()')
    c.wait_for('!document.querySelector(".atrium-pop.is-picker") && !document.getElementById("atrium-bar")', timeout=8)
    self.assertEqual(self.home.owner.call('GET', '/api/v1/atrium')['items'], [])

    # --- B. Empty-folder management adds More inside the free room & clean teardown when last pin removed ---
    ws7 = [self.send_widget(f'Item {i}') for i in range(1, 8)]
    ops7 = [{'op': 'folder_create', 'name': 'EmptyOne', 'before': None, 'temp_id': 'ef1'}]
    ops7 += [{'op': 'pin', 'widget_message_id': m['id'], 'label': f'I{i}', 'icon_ref': 'auto', 'folder_id': None, 'before': None} for i, m in enumerate(ws7, 1)]
    self.api_ops(ops7)
    c.wait_for('document.querySelectorAll("#atrium-bar .atrium-cell").length === 7', timeout=10)
    c.eval('atriumUI.openArrange(true)')
    c.wait_for('document.getElementById("atrium-bar").classList.contains("is-arranging")', timeout=5)
    cap_st = c.eval('''({ cells: document.querySelectorAll("#atrium-bar .atrium-cell").length, hasMore: !!document.querySelector("#atrium-bar [data-at-overflow]"),
      gap: document.getElementById("atrium-bar").getBoundingClientRect().left - document.querySelector('.tab[data-tab="guests"]').getBoundingClientRect().right })''')
    self.assertEqual(cap_st['cells'], 8, f'1440px has room for all seven apps and More: {cap_st}')
    self.assertTrue(cap_st['hasMore'])
    self.assertGreaterEqual(cap_st['gap'], 8, cap_st)
    # Remove all pins while empty folder remains -> bar tears down completely (no lingering More/Done).
    all_items = self.home.owner.call('GET', '/api/v1/atrium')['items']
    self.api_ops([{'op': 'unpin', 'item_id': it['id']} for it in all_items])
    c.wait_for('!document.getElementById("atrium-bar")', timeout=10)

    # --- C. Consul "Create folder with" omits Owner-locked peers ---
    wl1 = self.send_widget('Unlocked A')
    wl2 = self.send_widget('Locked B')
    wl3 = self.send_widget('Unlocked C')
    self.api_ops([
      {'op': 'pin', 'widget_message_id': wl1['id'], 'label': 'Unlocked A', 'icon_ref': 'auto', 'folder_id': None, 'before': None},
      {'op': 'pin', 'widget_message_id': wl2['id'], 'label': 'Locked B', 'icon_ref': 'auto', 'folder_id': None, 'before': None},
      {'op': 'pin', 'widget_message_id': wl3['id'], 'label': 'Unlocked C', 'icon_ref': 'auto', 'folder_id': None, 'before': None},
    ])
    it_locked = next(x for x in self.home.owner.call('GET', '/api/v1/atrium')['items'] if x['label'] == 'Locked B')
    locked_res = self.api_ops([{'op': 'lock', 'target': {'kind': 'item', 'id': it_locked['id']}, 'locked': True}])
    c.wait_for(f'atriumUI && atriumUI.getState().rev === {locked_res["rev"]}', timeout=10)
    c.wait_for('document.querySelectorAll("#atrium-bar .atrium-cell").length === 3', timeout=10)
    c.eval('S.role = "consul"')
    c.eval(f'document.querySelector(\'#atrium-bar [data-at-mid="{wl1["id"]}"]\').dispatchEvent(new MouseEvent("contextmenu", {{ bubbles: true, cancelable: true }}))')
    c.wait_for('!!document.querySelector(".atrium-pop.is-menu")', timeout=5)
    c.eval('Array.from(document.querySelectorAll(".atrium-pop.is-menu button")).find((b) => b.textContent.startsWith("Create folder with")).click()')
    c.wait_for('document.querySelector(".atrium-menu-title")?.textContent === "Create folder with"', timeout=5)
    peer_labels = c.eval('Array.from(document.querySelectorAll(".atrium-pop.is-menu button")).map((b) => b.textContent)')
    self.assertIn('Unlocked C', peer_labels)
    self.assertNotIn('Locked B', peer_labels, f'Consul Create folder with must omit locked peer: {peer_labels}')
    _press(c, 'Escape', 'Escape', 27)
    c.eval('S.role = "owner"')

    # --- D. 390px phone touch drag reorder inside overflow bottom sheet ---
    c.send('Emulation.setDeviceMetricsOverride', {'width': 390, 'height': 844, 'deviceScaleFactor': 2, 'mobile': True})
    c.send('Emulation.setTouchEmulationEnabled', {'enabled': True, 'maxTouchPoints': 5})
    time.sleep(0.25)
    c.eval('atriumUI.openArrange(true)')
    c.wait_for('!!document.querySelector("#atrium-bar [data-at-overflow]")', timeout=5)
    c.eval('document.querySelector("#atrium-bar [data-at-overflow]").click()')
    c.wait_for('!!document.querySelector(".atrium-pop.is-overflow.is-sheet .atrium-grid-cell.is-editable")', timeout=5)
    ta = c.eval("""(() => {
      const pop = document.querySelector('.atrium-pop.is-overflow');
      const cell = pop.querySelector('.atrium-grid-cell.is-editable');
      return { pop: getComputedStyle(pop).touchAction, cell: getComputedStyle(cell).touchAction };
    })()""")
    self.assertEqual(ta['pop'], 'pan-y')
    self.assertEqual(ta['cell'], 'none')
    c.eval('window.__pcancels = 0; document.addEventListener("pointercancel", () => { window.__pcancels += 1; }, true);')
    cells_geo = c.eval("""Array.from(document.querySelectorAll('.atrium-pop.is-overflow .atrium-grid-cell')).map((el) => {
      const r = el.getBoundingClientRect();
      return { id: el.getAttribute('data-at-item'), label: el.textContent, x: r.left + r.width / 2, y: r.top + r.height / 2, right: r.right };
    })""")
    self.assertGreaterEqual(len(cells_geo), 2)
    s0, s1 = cells_geo[0], cells_geo[1]
    c.send('Input.dispatchTouchEvent', {'type': 'touchStart', 'touchPoints': [{'x': s0['x'], 'y': s0['y'], 'id': 1}]})
    for step in range(1, 6):
      tx = s0['x'] + (s1['right'] - 4 - s0['x']) * (step / 5.0)
      c.send('Input.dispatchTouchEvent', {'type': 'touchMove', 'touchPoints': [{'x': tx, 'y': s1['y'], 'id': 1}]})
      time.sleep(0.03)
    c.send('Input.dispatchTouchEvent', {'type': 'touchEnd', 'touchPoints': []})
    self.assertEqual(c.eval('window.__pcancels'), 0, 'touch drag inside overflow sheet must not fire pointercancel')
    c.wait_for(f'(() => {{ const items = atriumUI.getState().layout.order.filter((e) => e.kind === "item"); return items[0]?.id === {int(s1["id"])} && items[1]?.id === {int(s0["id"])}; }})()', timeout=8)
    self.assert_clean(c)

  def test_08_r4_stale_lock_menu_intent(self):
    w_in = self.send_widget('In Folder')
    w_solo = self.send_widget('Solo App')
    self.api_ops([
      {'op': 'folder_create', 'name': 'LockDocs', 'before': None, 'temp_id': 'ld1'},
      {'op': 'pin', 'widget_message_id': w_in['id'], 'label': 'In Folder', 'icon_ref': 'auto', 'folder_id': 'ld1', 'before': None},
      {'op': 'pin', 'widget_message_id': w_solo['id'], 'label': 'Solo App', 'icon_ref': 'auto', 'folder_id': None, 'before': None},
    ])
    state0 = self.home.owner.call('GET', '/api/v1/atrium')
    fid = state0['folders'][0]['id']
    iid = next(x['id'] for x in state0['items'] if x['widget_message_id'] == w_solo['id'])

    c = self.open_page(width=1440, height=900, theme='light')
    c.wait_for(f'!!document.querySelector(\'#atrium-bar [data-at-folder="{fid}"]\') && !!document.querySelector(\'#atrium-bar [data-at-mid="{w_solo["id"]}"]\')', timeout=10)
    c.eval("""(() => {
      const origFetch = window.fetch;
      window.__atriumOpsPosts = 0;
      window.fetch = function (input, opts) {
        const url = String((input && input.url) || input || '');
        const method = String((opts && opts.method) || (input && input.method) || 'GET').toUpperCase();
        if (method === 'POST' && url.includes('/api/v1/atrium/ops')) {
          window.__atriumOpsPosts += 1;
        }
        return origFetch.apply(this, arguments);
      };
    })()""")

    def open_menu(sel, expected_label):
      c.eval(f'document.querySelector({sel!r}).dispatchEvent(new MouseEvent("contextmenu", {{ bubbles: true, cancelable: true }}))')
      c.wait_for('!!document.querySelector(".atrium-pop.is-menu")', timeout=5)
      labels = c.eval('Array.from(document.querySelectorAll(".atrium-pop.is-menu button")).map((b) => b.textContent)')
      self.assertIn(expected_label, labels, f'expected {expected_label!r} in menu {labels}')

    def click_menu_btn(label):
      c.eval(f'Array.from(document.querySelectorAll(".atrium-pop.is-menu button")).find((b) => b.textContent === {label!r}).click()')
      c.wait_for('!document.querySelector(".atrium-pop.is-menu")', timeout=5)

    folder_sel = f'#atrium-bar [data-at-folder="{fid}"]'
    item_sel = f'#atrium-bar [data-at-mid="{w_solo["id"]}"]'

    # 1. Stale Lock folder: unlocked menu -> lock via API + SSE -> click stale Lock folder -> stays locked, 0 writes.
    open_menu(folder_sel, 'Lock folder')
    r1 = self.api_ops([{'op': 'lock', 'target': {'kind': 'folder', 'id': fid}, 'locked': True}])
    c.wait_for(f'atriumUI && atriumUI.getState().rev === {r1["rev"]}', timeout=10)
    c.eval('window.__atriumOpsPosts = 0')
    click_menu_btn('Lock folder')
    time.sleep(0.2)
    self.assertEqual(c.eval('window.__atriumOpsPosts'), 0)
    s1 = self.home.owner.call('GET', '/api/v1/atrium')
    self.assertEqual(s1['rev'], r1['rev'])
    self.assertTrue(next(f for f in s1['folders'] if f['id'] == fid)['locked'])

    # 2. Stale Unlock folder: locked menu -> unlock via API + SSE -> click stale Unlock folder -> stays unlocked, 0 writes.
    open_menu(folder_sel, 'Unlock folder')
    r2 = self.api_ops([{'op': 'lock', 'target': {'kind': 'folder', 'id': fid}, 'locked': False}])
    c.wait_for(f'atriumUI && atriumUI.getState().rev === {r2["rev"]}', timeout=10)
    c.eval('window.__atriumOpsPosts = 0')
    click_menu_btn('Unlock folder')
    time.sleep(0.2)
    self.assertEqual(c.eval('window.__atriumOpsPosts'), 0)
    s2 = self.home.owner.call('GET', '/api/v1/atrium')
    self.assertEqual(s2['rev'], r2['rev'])
    self.assertFalse(next(f for f in s2['folders'] if f['id'] == fid)['locked'])

    # 3. Stale Lock item: unlocked menu -> lock via API + SSE -> click stale Lock item -> stays locked, 0 writes.
    open_menu(item_sel, 'Lock item')
    r3 = self.api_ops([{'op': 'lock', 'target': {'kind': 'item', 'id': iid}, 'locked': True}])
    c.wait_for(f'atriumUI && atriumUI.getState().rev === {r3["rev"]}', timeout=10)
    c.eval('window.__atriumOpsPosts = 0')
    click_menu_btn('Lock item')
    time.sleep(0.2)
    self.assertEqual(c.eval('window.__atriumOpsPosts'), 0)
    s3 = self.home.owner.call('GET', '/api/v1/atrium')
    self.assertEqual(s3['rev'], r3['rev'])
    self.assertTrue(next(x for x in s3['items'] if x['id'] == iid)['locked'])

    # 4. Stale Unlock item: locked menu -> unlock via API + SSE -> click stale Unlock item -> stays unlocked, 0 writes.
    open_menu(item_sel, 'Unlock item')
    r4 = self.api_ops([{'op': 'lock', 'target': {'kind': 'item', 'id': iid}, 'locked': False}])
    c.wait_for(f'atriumUI && atriumUI.getState().rev === {r4["rev"]}', timeout=10)
    c.eval('window.__atriumOpsPosts = 0')
    click_menu_btn('Unlock item')
    time.sleep(0.2)
    self.assertEqual(c.eval('window.__atriumOpsPosts'), 0)
    s4 = self.home.owner.call('GET', '/api/v1/atrium')
    self.assertEqual(s4['rev'], r4['rev'])
    self.assertFalse(next(x for x in s4['items'] if x['id'] == iid)['locked'])

    # 5. Fresh Lock item still succeeds normally with 1 write.
    open_menu(item_sel, 'Lock item')
    c.eval('window.__atriumOpsPosts = 0')
    click_menu_btn('Lock item')
    c.wait_for(f'atriumUI && atriumUI.getState().rev === {r4["rev"] + 1}', timeout=10)
    self.assertEqual(c.eval('window.__atriumOpsPosts'), 1)
    s5 = self.home.owner.call('GET', '/api/v1/atrium')
    self.assertTrue(next(x for x in s5['items'] if x['id'] == iid)['locked'])
    self.assert_clean(c)


if __name__ == '__main__':
  unittest.main()
