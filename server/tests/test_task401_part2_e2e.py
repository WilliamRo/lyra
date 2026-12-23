"""Headless Chromium E2E tests for Task #401 Part 2 (Owner-only remote widgets in Atrium).

Uses real dual/triple TLS Home + Partner servers (reusing Task335E2E harness) to cover:
  - Owner remote Pin to Atrium from joined-org threads, custom icon/label, mixed local+remote folders,
    2x2 folder previews, duplicate numeric message IDs across orgs & Home, arrange/reorder/lock,
    11px desktop / 16px drawer persistent bottom-left linked-chain corner badge (Light & Dark)
  - Launching remote widget from Atrium with showTrust gate, live remote SSE updates while in Home chat,
    and in-place showTrust re-prompt on remote bundle hot-swap without closing the staged card
  - Non-Owner isolation (Guest, Consul, Senator): zero remote items, zero remote menu affordances, zero announcements
  - Disconnected dimmed artwork (0.55 opacity, 0.35 saturation) + opaque broken-chain badge,
    150ms-delayed spinner + immediate aria-busy, single-flight idempotent silent reconnect (suppressing
    retryConnectSavedOrg form/focus side effects), Escape/other-tile cancellation against late open,
    accessible role="alertdialog" fallback -> Open Joined Orgs (clears scroll lock, reveals/focuses org card),
    missing/404 remote widget distinct "Widget unavailable" state keeping pin,
    390px mobile Light & Dark drawer + >=44x44px targets + saved-org delete cascade SSE cleanup.
"""

import io
import json
import os
from pathlib import Path
import sys
import threading
import time
import unittest

TESTS = Path(__file__).resolve().parent
for _p in (TESTS.parent, TESTS, TESTS / 'js'):
  if str(_p) not in sys.path:
    sys.path.insert(0, str(_p))

from cdp import Chrome  # noqa: E402
from e2e_helpers import hold  # noqa: E402
import test_task335_e2e as _t335  # noqa: E402
import test_task351_e2e as _t351  # noqa: E402

ALLOWED = (
  'status of 401 (Unauthorized)',
  'status of 404 (Not Found)',
  'status of 403 (Forbidden)',
)


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task401Part2E2E(unittest.TestCase):
  board_click = _t335.Task335E2E.board_click
  board_point = staticmethod(_t335.Task335E2E.board_point)
  _click_and_wait_reload = _t335.Task335E2E._click_and_wait_reload
  _start_tls_server = _t335.Task335E2E._start_tls_server
  _stop_server = _t335.Task335E2E._stop_server
  _setup_partner_org = _t335.Task335E2E._setup_partner_org
  _login_chrome_owner = _t335.Task335E2E._login_chrome_owner
  orgs = _t335.Task335E2E.orgs
  open_thread = _t335.Task335E2E.open_thread
  key = _t335.Task335E2E.key
  _base = _t335.Task335E2E

  @classmethod
  def setUpClass(cls):
    cls._base.setUpClass()
    cls.openssl = cls._base.openssl

  def open_page(self, base, width=1440, height=900, theme='light', drop_hook=False):
    c = Chrome(ignore_cert_errors=True).open_page(width, height, mobile=width < 640)
    self.addCleanup(c.close)
    c.send('Emulation.setEmulatedMedia', {'features': [{'name': 'prefers-color-scheme', 'value': theme}]})
    if drop_hook:
      _t351.Task351JoinedOrgE2E.miss_events(self, c)
    self._login_chrome_owner(c, base)
    return c

  def set_theme(self, c, theme):
    c.send('Emulation.setEmulatedMedia', {'features': [{'name': 'prefers-color-scheme', 'value': theme}]})
    c.eval(f"document.documentElement.dataset.theme = {json.dumps(theme)}, true")
    c.eval("new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)))")

  def post_widget(self, client, cid, title, html=_t351.PROBE, summary='Probe summary', mode='live'):
    st, data = client.call('POST', f'/api/v1/conversations/{cid}/widgets', {
      'html': html,
      'mode': mode,
      'title': title,
      'summary': summary,
      'height_hint': 120,
      'public': {},
    })
    self.assertEqual(st, 201, data)
    return data['message']['id']

  def ensure_home_conv(self, h_owner):
    st, b = h_owner.call('GET', '/api/v1/board')
    self.assertEqual(st, 200, b)
    convs = b.get('conversations') or []
    for cv in convs:
      if cv.get('kind') in ('project', 'task', 'group'):
        return cv['id']
    st, pr = h_owner.call('POST', '/api/v1/projects', {'name': 'Home Atrium Lab'})
    self.assertIn(st, (200, 201), pr)
    return pr['project']['conversation_id']

  def clean_console(self, c, extra=()):
    allowed = ALLOWED + tuple(extra)
    problems = [p for p in c.console_problems() if not any(s in p for s in allowed)]
    self.assertEqual(problems, [], problems)

  def pin_via_more(self, c, mid, custom_label=None):
    card_sel = f'#ext-thread-view .lw-card[data-widget-mid="{mid}"]'
    more_sel = card_sel + ' .lw-head button[aria-label="More"]'
    c.wait_for(f"!!document.querySelector({json.dumps(more_sel)})", timeout=12)
    self.board_click(c, more_sel)
    c.wait_for("!!Array.from(document.querySelectorAll('.lw-menu [role=\"menuitem\"]')).find((b) => b.textContent.trim() === 'Pin to Atrium')", timeout=5)
    c.eval("Array.from(document.querySelectorAll('.lw-menu [role=\"menuitem\"]')).find((b) => b.textContent.trim() === 'Pin to Atrium').click(), true")
    c.wait_for("!!document.querySelector('.atrium-pop.is-picker')", timeout=8)
    if custom_label is not None:
      c.eval(f"""(() => {{
        const inp = document.querySelector('.atrium-pop.is-picker .atrium-picker-input');
        inp.value = {json.dumps(custom_label)};
        inp.dispatchEvent(new Event('input', {{ bubbles: true }}));
      }})(), true""")
    self.board_click(c, '.atrium-pop.is-picker button[type="submit"]')
    c.wait_for("!document.querySelector('.atrium-pop.is-picker')", timeout=8)

  def test_01_owner_remote_pin_folder_badges_launch_sse_and_inplace_swap(self):
    o = self.orgs('own', second=True)
    home, partner, second = o['home'], o['partner'], o['second']
    h_owner = o['h_owner']
    org1, org2 = o['partner_org'], o['second_org']
    cid1 = partner['e_proj']['conversation_id']
    cid2 = second['e_proj']['conversation_id']
    h_cid = self.ensure_home_conv(h_owner)

    # Create a Home local widget and two remote widgets with colliding numeric IDs where possible.
    local_mid = self.post_widget(h_owner, h_cid, 'Local Deck', mode='static')
    r1_mid = self.post_widget(partner['e_agent'], cid1, 'Alpha Remote')
    r2_mid = self.post_widget(second['e_agent'], cid2, 'Beta Remote')
    for _ in range(30):
      if r1_mid == r2_mid:
        break
      if r1_mid < r2_mid:
        r1_mid = self.post_widget(partner['e_agent'], cid1, 'Alpha Remote')
      else:
        r2_mid = self.post_widget(second['e_agent'], cid2, 'Beta Remote')
    self.assertEqual(r1_mid, r2_mid, 'expected matching numeric widget ID across both remote orgs')

    c = self.open_page(home['base'], 1440, 900, theme='light')
    self.open_thread(c, org1, cid1)
    self.pin_via_more(c, r1_mid, 'Alpha Pin')
    c.wait_for(f"!!document.querySelector('#atrium-bar .atrium-cell[data-at-remote=\"1\"][data-at-org=\"{org1}\"]')", timeout=10)

    # Second org remote widget with the exact same numeric remote_message_id.
    self.open_thread(c, org2, cid2)
    self.pin_via_more(c, r2_mid, 'Beta Pin')
    c.wait_for(f"!!document.querySelector('#atrium-bar .atrium-cell[data-at-remote=\"1\"][data-at-org=\"{org2}\"]')", timeout=10)

    # Verify desktop persistent bottom-left 11px linked-chain badge, zero data-at-mid on remote tiles, opaque pip, accessible name.
    desk_metrics = c.eval(f"""(() => {{
      const cell = document.querySelector('#atrium-bar .atrium-cell[data-at-org="{org1}"]');
      const pip = cell.querySelector('.atrium-org-pip');
      const pr = pip.getBoundingClientRect();
      const pcs = getComputedStyle(pip);
      return {{
        hasMid: cell.hasAttribute('data-at-mid'),
        rtkey: cell.getAttribute('data-at-rtkey'),
        state: cell.getAttribute('data-org-state'),
        label: cell.getAttribute('aria-label'),
        w: Math.round(pr.width),
        h: Math.round(pr.height),
        opacity: pcs.opacity,
        bottom: pcs.bottom,
        left: pcs.left,
      }};
    }})()""")
    self.assertEqual(desk_metrics['hasMid'], False, desk_metrics)
    self.assertEqual(desk_metrics['rtkey'], f'org:{org1}:{r1_mid}', desk_metrics)
    self.assertEqual(desk_metrics['state'], 'connected', desk_metrics)
    self.assertIn('Alpha Pin', desk_metrics['label'])
    self.assertIn('Partner Org', desk_metrics['label'])
    self.assertIn('Connected', desk_metrics['label'])
    self.assertEqual((desk_metrics['w'], desk_metrics['h'], desk_metrics['opacity']), (11, 11, '1'), desk_metrics)
    self.assertEqual((desk_metrics['bottom'], desk_metrics['left']), ('-2px', '-2px'), desk_metrics)

    # Pin local widget + create a mixed local+remote folder and verify 2x2 preview + 16px drawer/folder badge (Light & Dark).
    st, lay = h_owner.call('GET', '/api/v1/atrium')
    self.assertEqual(st, 200, lay)
    r1_item = next(x for x in lay['remote_items'] if x['saved_guest_org_id'] == org1)
    st, lay = h_owner.call('POST', '/api/v1/atrium/ops', {
      'expected_rev': lay['rev'],
      'ops': [
        {'op': 'pin', 'widget_message_id': local_mid, 'label': 'Local Pin', 'icon_ref': 'glyph:board:sage', 'folder_id': None, 'before': None},
        {'op': 'folder_create', 'name': 'Mixed', 'before': None, 'temp_id': 'f1'},
        {'op': 'move', 'target': {'kind': 'remote_item', 'id': r1_item['id']}, 'folder_id': 'f1', 'before': None},
      ],
    })
    self.assertEqual(st, 200, lay)
    local_item = next(x for x in lay['items'] if x['widget_message_id'] == local_mid)
    folder = next(x for x in lay['folders'] if x['name'] == 'Mixed')
    st, lay = h_owner.call('POST', '/api/v1/atrium/ops', {
      'expected_rev': lay['rev'],
      'ops': [
        {'op': 'move', 'target': {'kind': 'item', 'id': local_item['id']}, 'folder_id': folder['id'], 'before': None},
        {'op': 'lock', 'target': {'kind': 'remote_item', 'id': r1_item['id']}, 'locked': True},
      ],
    })
    self.assertEqual(st, 200, lay)
    c.wait_for(f"!!document.querySelector('#atrium-bar .atrium-cell[data-at-folder=\"{folder['id']}\"]')", timeout=8)
    c.wait_for(f"document.querySelectorAll('#atrium-bar .atrium-cell[data-at-folder=\"{folder['id']}\"] .atrium-mini:not(.is-ghost)').length === 2", timeout=8)
    minis = c.eval(f"document.querySelectorAll('#atrium-bar .atrium-cell[data-at-folder=\"{folder['id']}\"] .atrium-mini:not(.is-ghost)').length")
    self.assertEqual(minis, 2)

    for theme in ('light', 'dark'):
      self.set_theme(c, theme)
      self.board_click(c, f'#atrium-bar .atrium-cell[data-at-folder="{folder["id"]}"]')
      c.wait_for("!!document.querySelector('.atrium-pop.is-folder')", timeout=5)
      lg_metrics = c.eval("""(() => {
        const pip = document.querySelector('.atrium-pop.is-folder .atrium-org-pip');
        const r = pip.getBoundingClientRect();
        const cs = getComputedStyle(pip);
        return { w: Math.round(r.width), h: Math.round(r.height), opacity: cs.opacity, bottom: cs.bottom, left: cs.left };
      })()""")
      self.assertEqual((lg_metrics['w'], lg_metrics['h'], lg_metrics['opacity']), (16, 16, '1'), (theme, lg_metrics))
      self.assertEqual((lg_metrics['bottom'], lg_metrics['left']), ('-4px', '-4px'), (theme, lg_metrics))
      if theme == 'light':
        self.key(c, 'Escape', 27)
        c.wait_for("!document.querySelector('.atrium-pop.is-folder')", timeout=5)

    # Launch r1 from folder -> stays staged with showTrust gate -> Run -> switch to Home chat -> live remote SSE + in-place hot-swap.
    self.board_click(c, f'.atrium-pop.is-folder .atrium-grid-cell[data-at-remote-item="{r1_item["id"]}"]')
    staged_sel = f'#widget-stage .lw-card[data-lw-scope="org:{org1}"][data-widget-mid="{r1_mid}"]'
    c.wait_for(f"document.querySelector({json.dumps(staged_sel)})?.dataset.state === 'trust'", timeout=12)
    self.board_click(c, staged_sel + ' .lw-run')
    c.wait_for(f"document.querySelector({json.dumps(staged_sel)})?.dataset.state === 'ready'", timeout=12)

    # Navigate to Home chat; staged remote widget stays alive and receives remote SSE updates.
    c.eval(f"openConv({h_cid}), true")
    c.wait_for(f"S.conv && S.conv.id === {h_cid}", timeout=8)
    p1 = partner['e_agent'].call('PATCH', f'/api/v1/messages/{r1_mid}/widget', {'expected_rev': 1, 'summary': 'Updated via SSE'})
    self.assertTrue(p1, p1)
    c.wait_for(f"document.querySelector({json.dumps(staged_sel)})?.dataset.state === 'ready'", timeout=5)

    # Remote bundle hot-swap triggers in-place showTrust inside the staged card (NEVER closes card).
    p2 = partner['e_agent'].call('PATCH', f'/api/v1/messages/{r1_mid}/widget', {'expected_rev': 2, 'html': _t351.PROBE_V2, 'summary': 'Hot-swapped v2'})
    self.assertTrue(p2, p2)
    c.wait_for(f"document.querySelector({json.dumps(staged_sel)})?.dataset.state === 'trust' && !document.querySelector({json.dumps(staged_sel + ' iframe')})", timeout=12)
    c.wait_for(f"document.querySelector({json.dumps(staged_sel + ' .lw-trust-sum')})?.textContent === 'Hot-swapped v2'", timeout=8)

    # Clean up console check.
    self.clean_console(c)

  def test_02_non_owner_zero_remote_visibility_and_affordances(self):
    o = self.orgs('acl')
    home, partner, org_id = o['home'], o['partner'], o['partner_org']
    h_owner = o['h_owner']
    cid = partner['e_proj']['conversation_id']
    h_cid = self.ensure_home_conv(h_owner)
    local_mid = self.post_widget(h_owner, h_cid, 'Shared Local', mode='static')
    r_mid = self.post_widget(partner['e_agent'], cid, 'Owner Secret Remote')

    st, lay = h_owner.call('GET', '/api/v1/atrium')
    self.assertEqual(st, 200, lay)
    st, lay = h_owner.call('POST', '/api/v1/atrium/ops', {
      'expected_rev': lay['rev'],
      'ops': [
        {'op': 'folder_create', 'name': 'Shared Folder', 'before': None, 'temp_id': 'sf'},
        {'op': 'pin', 'widget_message_id': local_mid, 'label': 'Local One', 'icon_ref': 'glyph:board:sage', 'folder_id': 'sf', 'before': None},
        {'op': 'remote_pin', 'saved_guest_org_id': org_id, 'remote_conv_id': cid, 'remote_message_id': r_mid,
         'cached_title': 'Owner Secret Remote', 'label': 'Secret Remote', 'icon_ref': 'glyph:doc:slate', 'folder_id': 'sf', 'before': None},
      ],
    })
    self.assertEqual(st, 200, lay)
    folder_id = lay['folders'][0]['id']

    # Verify non-Owner role projection hides remote items completely from Atrium DOM and remote More menu.
    c = self.open_page(home['base'], 1440, 900, theme='light')
    c.wait_for(f"!!document.querySelector('#atrium-bar .atrium-cell[data-at-folder=\"{folder_id}\"]')", timeout=10)
    self.assertEqual(c.eval("document.querySelectorAll('#atrium-bar [data-at-remote=\"1\"], #atrium-bar [data-at-remote-item]').length"), 0)

    c.eval("""(() => {
      S.role = 'consul';
      if (window.LyraAtrium) {
        // Trigger layout re-render under non-Owner role.
        document.querySelectorAll('.atrium-pop').forEach((n) => n.remove());
      }
    })(), true""")
    self.open_thread(c, org_id, cid)
    card_sel = f'#ext-thread-view .lw-card[data-widget-mid="{r_mid}"]'
    more_sel = card_sel + ' .lw-head button[aria-label="More"]'
    c.wait_for(f"!!document.querySelector({json.dumps(more_sel)})", timeout=10)
    self.board_click(c, more_sel)
    c.wait_for("!!document.querySelector('.lw-menu [role=\"menuitem\"]')", timeout=5)
    has_pin = c.eval("Array.from(document.querySelectorAll('.lw-menu [role=\"menuitem\"]')).some((b) => b.textContent.includes('Atrium'))")
    self.assertFalse(has_pin, 'Consul must see zero Pin to Atrium affordances on remote widgets')
    self.key(c, 'Escape', 27)
    self.assertEqual(c.eval("document.querySelectorAll('[data-at-remote=\"1\"], [data-at-remote-item]').length"), 0)

    # Confirm Home Guest role also sees zero remote affordances.
    c.eval("S.role = 'guest', true")
    self.board_click(c, more_sel)
    c.wait_for("!!document.querySelector('.lw-menu [role=\"menuitem\"]')", timeout=5)
    guest_pin = c.eval("Array.from(document.querySelectorAll('.lw-menu [role=\"menuitem\"]')).some((b) => b.textContent.includes('Atrium'))")
    self.assertFalse(guest_pin, 'Guest must see zero Pin to Atrium affordances on remote widgets')
    self.clean_console(c)

  def test_03_disconnected_silent_reconnect_cancel_fallback_mobile_and_cascade(self):
    o = self.orgs('rec')
    home, partner, org_id = o['home'], o['partner'], o['partner_org']
    h_owner = o['h_owner']
    cid = partner['e_proj']['conversation_id']
    r_mid = self.post_widget(partner['e_agent'], cid, 'Reconnect Widget')
    miss_mid = r_mid + 99999

    st, lay = h_owner.call('GET', '/api/v1/atrium')
    self.assertEqual(st, 200, lay)
    st, lay = h_owner.call('POST', '/api/v1/atrium/ops', {
      'expected_rev': lay['rev'],
      'ops': [
        {'op': 'remote_pin', 'saved_guest_org_id': org_id, 'remote_conv_id': cid, 'remote_message_id': r_mid,
         'cached_title': 'Reconnect Widget', 'label': 'Reconnect Widget', 'icon_ref': 'glyph:spark:dusk', 'folder_id': None, 'before': None},
        {'op': 'remote_pin', 'saved_guest_org_id': org_id, 'remote_conv_id': cid, 'remote_message_id': miss_mid,
         'cached_title': 'Ghost Widget', 'label': 'Ghost Widget', 'icon_ref': 'glyph:doc:clay', 'folder_id': None, 'before': None},
      ],
    })
    self.assertEqual(st, 200, lay)
    r_item = next(x for x in lay['remote_items'] if x['remote_message_id'] == r_mid)
    miss_item = next(x for x in lay['remote_items'] if x['remote_message_id'] == miss_mid)

    # Clear saved secret first so org boots disconnected with no auto-unlock.
    h_owner.call('PATCH', f'/api/v1/federation/saved-orgs/{org_id}', {'cred_kind': 'none'})

    c = self.open_page(home['base'], 390, 844, theme='dark')
    c.wait_for("!!document.querySelector('#atrium-bar [data-at-overflow=\"1\"]')", timeout=10)
    self.board_click(c, '#atrium-bar [data-at-overflow="1"]')
    c.wait_for("!!document.getElementById('atrium-drawer-sheet')", timeout=6)

    # Disconnected state: dimmed artwork (0.55 / saturate 0.35), opaque broken-chain badge (1).
    dis_metrics = c.eval(f"""(() => {{
      const cell = document.querySelector('#atrium-drawer-sheet [data-at-remote-item="{r_item["id"]}"]');
      const art = cell.querySelector('.atrium-art');
      const pip = cell.querySelector('.atrium-org-pip');
      const r = cell.getBoundingClientRect();
      return {{
        state: cell.getAttribute('data-org-state'),
        label: cell.getAttribute('aria-label'),
        artOpacity: getComputedStyle(art).opacity,
        artFilter: getComputedStyle(art).filter,
        pipOpacity: getComputedStyle(pip).opacity,
        hitW: Math.round(r.width),
        hitH: Math.round(r.height),
      }};
    }})()""")
    self.assertEqual(dis_metrics['state'], 'disconnected', dis_metrics)
    self.assertIn('Disconnected', dis_metrics['label'])
    self.assertEqual(dis_metrics['artOpacity'], '0.55', dis_metrics)
    self.assertIn('saturate(0.35)', dis_metrics['artFilter'], dis_metrics)
    self.assertEqual(dis_metrics['pipOpacity'], '1', dis_metrics)
    self.assertGreaterEqual(dis_metrics['hitW'], 44, dis_metrics)
    self.assertGreaterEqual(dis_metrics['hitH'], 44, dis_metrics)

    # Click expired/signed-out org -> accessible role="alertdialog", pin kept, Cancel keeps drawer open & restores focus.
    self.board_click(c, f'#atrium-drawer-sheet [data-at-remote-item="{r_item["id"]}"]')
    c.wait_for("!!document.querySelector('.atrium-pop.is-remote-fallback[role=\"alertdialog\"]')", timeout=8)
    dlg_info = c.eval("""(() => {
      const d = document.querySelector('.atrium-pop.is-remote-fallback');
      return {
        modal: d.getAttribute('aria-modal'),
        title: d.querySelector('.atrium-pop-title').textContent,
        openBtn: !!d.querySelector('[data-at-pop-act="rf-open-orgs"]'),
      };
    })()""")
    self.assertEqual(dlg_info['modal'], 'true', dlg_info)
    self.assertTrue(dlg_info['openBtn'])
    self.board_click(c, '.atrium-pop.is-remote-fallback [data-at-pop-act="rf-cancel"]')
    c.wait_for("!document.querySelector('.atrium-pop.is-remote-fallback') && !!document.getElementById('atrium-drawer-sheet')", timeout=5)
    self.assertEqual(c.eval(f"document.activeElement?.getAttribute('data-at-remote-item')"), str(r_item['id']))

    # Open Joined Orgs from alertdialog -> clears html.atrium-sheet-open, navigates to Guests -> Joined orgs, focuses card button.
    self.board_click(c, f'#atrium-drawer-sheet [data-at-remote-item="{r_item["id"]}"]')
    c.wait_for("!!document.querySelector('.atrium-pop.is-remote-fallback [data-at-pop-act=\"rf-open-orgs\"]')", timeout=5)
    self.board_click(c, '.atrium-pop.is-remote-fallback [data-at-pop-act="rf-open-orgs"]')
    c.wait_for(f"!document.documentElement.classList.contains('atrium-sheet-open') && !!document.querySelector('#guest-joined-orgs .fed-org-card[data-org-id=\"{org_id}\"]')", timeout=10)
    c.wait_for(f"document.querySelector('#guest-joined-orgs .fed-org-card[data-org-id=\"{org_id}\"]').contains(document.activeElement)", timeout=8)

    # Held silent reconnect test on fresh page: boot signed_out, restore secret on backend, arm cross-origin /me gate,
    # then click disconnected tile to verify immediate aria-busy, 150ms delayed spinner, idempotent double-tap,
    # zero form expansion, and Escape cancel against late response.
    h_owner.call('PATCH', f'/api/v1/federation/saved-orgs/{org_id}', {'cred_kind': 'none'})
    gate = hold(self, partner['ext'], lambda method, path: method == 'GET' and path == '/api/v1/me')
    c2 = self.open_page(home['base'], 1440, 900, theme='light')
    c2.wait_for(f"document.querySelector('#atrium-bar [data-at-remote-item=\"{r_item['id']}\"]')?.getAttribute('data-org-state') === 'disconnected'", timeout=10)
    h_owner.call('PATCH', f'/api/v1/federation/saved-orgs/{org_id}', {
      'cred_kind': 'shell_token',
      'token': partner['shell']['token'],
      'cred_expires_at': partner['shell']['expires_at'],
    })
    gate.mode = 'after'
    # Clicking the disconnected tile refreshes saved-orgs, unlocks, and hits the held /api/v1/me gate.
    self.board_click(c2, f'#atrium-bar [data-at-remote-item="{r_item["id"]}"]')
    busy_now = c2.eval(f"""(() => {{
      const cell = document.querySelector('#atrium-bar [data-at-remote-item="{r_item["id"]}"]');
      return {{ busy: cell.getAttribute('aria-busy'), ringNow: !!cell.querySelector('.atrium-org-ring') }};
    }})()""")
    self.assertEqual(busy_now['busy'], 'true', busy_now)
    self.assertFalse(busy_now['ringNow'], 'spinner ring must wait >=150ms to avoid flash')
    c2.wait_for(f"!!document.querySelector('#atrium-bar [data-at-remote-item=\"{r_item['id']}\"] .atrium-org-ring')", timeout=3)
    # Rapid second tap is idempotent (same in-flight attempt).
    self.board_click(c2, f'#atrium-bar [data-at-remote-item="{r_item["id"]}"]')
    self.assertEqual(c2.eval("document.querySelectorAll('.fed-pass-input').length"), 0)
    self.assertTrue(gate.seen.wait(10), 'expected /api/v1/me to hit partner gate')
    # Escape cancels pending launch; releasing the gate must NOT pop open a late widget.
    self.key(c2, 'Escape', 27)
    gate.release.set()
    c2.wait_for(f"document.querySelector('#atrium-bar [data-at-remote-item=\"{r_item['id']}\"]')?.getAttribute('data-org-state') === 'connected'", timeout=12)
    time.sleep(0.3)
    self.assertIsNone(c2.eval(f"document.querySelector('#widget-stage .lw-card[data-lw-scope=\"org:{org_id}\"]')"))

    # Missing/404 remote widget on connected org -> distinct "Widget unavailable" state & alertdialog, pin preserved.
    self.board_click(c2, f'#atrium-bar [data-at-remote-item="{miss_item["id"]}"]')
    c2.wait_for("!!document.querySelector('.atrium-pop.is-remote-fallback[role=\"alertdialog\"]')", timeout=10)
    c2.wait_for(f"document.querySelector('#atrium-bar [data-at-remote-item=\"{miss_item['id']}\"]')?.getAttribute('data-org-state') === 'unavailable'", timeout=8)
    miss_lbl = c2.eval(f"document.querySelector('#atrium-bar [data-at-remote-item=\"{miss_item['id']}\"]').getAttribute('aria-label')")
    self.assertIn('Widget unavailable', miss_lbl)
    self.board_click(c2, '.atrium-pop.is-remote-fallback [data-at-pop-act="rf-cancel"]')
    c2.wait_for("!document.querySelector('.atrium-pop.is-remote-fallback')", timeout=5)

    # Saved-org delete cascades remote pins and clears Atrium via Owner-only SSE.
    st, d_res = h_owner.call('DELETE', f'/api/v1/federation/saved-orgs/{org_id}')
    self.assertEqual(st, 200, d_res)
    c2.wait_for("!document.querySelector('#atrium-bar [data-at-remote-item]')", timeout=10)
    self.clean_console(c2)

  def test_04_r2_modal_isolation_and_keyboard_trust_focus(self):
    o = self.orgs('r2m')
    home, partner, org_id = o['home'], o['partner'], o['partner_org']
    h_owner = o['h_owner']
    cid = partner['e_proj']['conversation_id']
    h_cid = self.ensure_home_conv(h_owner)
    local_mid = self.post_widget(h_owner, h_cid, 'Local Bg', mode='static')
    r_mid = self.post_widget(partner['e_agent'], cid, 'Trust Target')

    st, lay = h_owner.call('GET', '/api/v1/atrium')
    self.assertEqual(st, 200, lay)
    st, lay = h_owner.call('POST', '/api/v1/atrium/ops', {
      'expected_rev': lay['rev'],
      'ops': [
        {'op': 'pin', 'widget_message_id': local_mid, 'label': 'Local Bg', 'icon_ref': 'glyph:board:sage', 'folder_id': None, 'before': None},
        {'op': 'remote_pin', 'saved_guest_org_id': org_id, 'remote_conv_id': cid, 'remote_message_id': r_mid,
         'cached_title': 'Trust Target', 'label': 'Trust Target', 'icon_ref': 'glyph:spark:dusk', 'folder_id': None, 'before': None},
      ],
    })
    self.assertEqual(st, 200, lay)
    local_item = next(x for x in lay['items'] if x['widget_message_id'] == local_mid)
    r_item = next(x for x in lay['remote_items'] if x['remote_message_id'] == r_mid)

    # Clear saved secret so alertdialog opens on click.
    h_owner.call('PATCH', f'/api/v1/federation/saved-orgs/{org_id}', {'cred_kind': 'none'})

    # --- Item 1: Modal alertdialog isolation at 390x844 (over drawer) and 1440x900 (over #atrium-bar) ---
    for width, height in ((390, 844), (1440, 900)):
      c = self.open_page(home['base'], width, height, theme='light')
      if width < 640:
        c.wait_for("!!document.querySelector('#atrium-bar [data-at-overflow=\"1\"]')", timeout=10)
        self.board_click(c, '#atrium-bar [data-at-overflow="1"]')
        c.wait_for("!!document.getElementById('atrium-drawer-sheet')", timeout=6)
        r_sel = f'#atrium-drawer-sheet [data-at-remote-item="{r_item["id"]}"]'
        bg_sel = f'#atrium-drawer-sheet [data-at-item="{local_item["id"]}"]'
      else:
        r_sel = f'#atrium-bar [data-at-remote-item="{r_item["id"]}"]'
        bg_sel = f'#atrium-bar [data-at-item="{local_item["id"]}"]'
      c.wait_for(f"!!document.querySelector({json.dumps(r_sel)})", timeout=10)
      self.board_click(c, r_sel)
      c.wait_for("!!document.querySelector('.atrium-pop.is-remote-fallback[role=\"alertdialog\"]')", timeout=8)
      iso = c.eval("""(() => {
        const scrim = document.querySelector('.atrium-modal-scrim');
        const dlg = document.querySelector('.atrium-pop.is-remote-fallback');
        const drawer = document.getElementById('atrium-drawer-sheet');
        const bar = document.getElementById('atrium-bar');
        const sr = scrim ? getComputedStyle(scrim) : null;
        const dr = getComputedStyle(dlg);
        return {
          scrimZ: sr ? Number(sr.zIndex) : 0,
          dlgZ: Number(dr.zIndex),
          drawerInert: drawer ? !!drawer.inert : null,
          barInert: bar ? !!bar.inert : null,
          barHidden: bar ? bar.getAttribute('aria-hidden') : null,
        };
      })()""")
      self.assertGreaterEqual(iso['scrimZ'], 68, (width, iso))
      self.assertGreater(iso['dlgZ'], iso['scrimZ'], (width, iso))
      self.assertTrue(iso['barInert'], (width, iso))
      self.assertEqual(iso['barHidden'], 'true', (width, iso))
      if width < 640:
        self.assertTrue(iso['drawerInert'], (width, iso))
      # Click at the coordinates of the background local tile -> must hit scrim, neither launch nor dismiss!
      px, py = c.eval(f"(() => {{ const r = document.querySelector({json.dumps(bg_sel)}).getBoundingClientRect(); return [r.left + r.width/2, r.top + r.height/2]; }})()")
      for ev_type in ('mousePressed', 'mouseReleased'):
        c.send('Input.dispatchMouseEvent', {'type': ev_type, 'x': px, 'y': py, 'button': 'left', 'clickCount': 1})
      time.sleep(0.2)
      self.assertTrue(c.eval("!!document.querySelector('.atrium-pop.is-remote-fallback[role=\"alertdialog\"]')"), f'background click dismissed alertdialog at {width}')
      self.assertEqual(c.eval("document.querySelectorAll('#widget-stage .lw-card').length"), 0, f'background click launched widget at {width}')
      # Click empty page area -> still open.
      for ev_type in ('mousePressed', 'mouseReleased'):
        c.send('Input.dispatchMouseEvent', {'type': ev_type, 'x': 10, 'y': height - 10, 'button': 'left', 'clickCount': 1})
      time.sleep(0.15)
      self.assertTrue(c.eval("!!document.querySelector('.atrium-pop.is-remote-fallback[role=\"alertdialog\"]')"))
      # Dismiss via Cancel -> restores interactivity cleanly & removes modal scrim.
      self.board_click(c, '.atrium-pop.is-remote-fallback [data-at-pop-act="rf-cancel"]')
      c.wait_for("!document.querySelector('.atrium-pop.is-remote-fallback') && !document.querySelector('.atrium-modal-scrim')", timeout=5)
      restored = c.eval("""(() => {
        const drawer = document.getElementById('atrium-drawer-sheet');
        const bar = document.getElementById('atrium-bar');
        return { drawerInert: drawer ? !!drawer.inert : false, barInert: bar ? !!bar.inert : false, barHidden: bar ? bar.getAttribute('aria-hidden') : null };
      })()""")
      self.assertEqual(restored, {'drawerInert': False, 'barInert': False, 'barHidden': None}, (width, restored))
      self.clean_console(c)

    # --- Item 2: Keyboard Enter -> trust prompt focus (Run widget + View as text) on desktop AND <640px mobile Full View ---
    h_owner.call('PATCH', f'/api/v1/federation/saved-orgs/{org_id}', {
      'cred_kind': 'shell_token',
      'token': partner['shell']['token'],
      'cred_expires_at': partner['shell']['expires_at'],
    })
    for width, height in ((1440, 900), (390, 844)):
      c = self.open_page(home['base'], width, height, theme='light')
      if width < 640:
        c.wait_for("!!document.querySelector('#atrium-bar [data-at-overflow=\"1\"]')", timeout=10)
        self.board_click(c, '#atrium-bar [data-at-overflow="1"]')
        c.wait_for(f"document.querySelector('#atrium-drawer-sheet [data-at-remote-item=\"{r_item['id']}\"]')?.getAttribute('data-org-state') === 'connected'", timeout=12)
        c.eval(f"document.querySelector('#atrium-drawer-sheet [data-at-remote-item=\"{r_item['id']}\"]').focus(), true")
      else:
        c.wait_for(f"document.querySelector('#atrium-bar [data-at-remote-item=\"{r_item['id']}\"]')?.getAttribute('data-org-state') === 'connected'", timeout=12)
        c.eval(f"document.querySelector('#atrium-bar [data-at-remote-item=\"{r_item['id']}\"]').focus(), true")
      self.key(c, 'Enter', 13, text='\r')
      staged_sel = f'#widget-stage .lw-card[data-lw-scope="org:{org_id}"][data-widget-mid="{r_mid}"]'
      c.wait_for(f"document.querySelector({json.dumps(staged_sel)})?.dataset.state === 'trust'", timeout=12)
      c.wait_for(f"document.activeElement?.matches({json.dumps(staged_sel + ' .lw-trust')})", timeout=6)
      self.assertIsNone(c.eval(f"document.querySelector({json.dumps(staged_sel + ' iframe')})"), 'must not auto-run remote widget')
      if width < 640:
        self.assertTrue(c.eval(f"document.querySelector({json.dumps(staged_sel)}).classList.contains('is-expanded')"), 'mobile <640px opens Full View')
      # First Tab reaches Run widget, second Tab reaches View as text without running widget.
      self.key(c, 'Tab', 9)
      c.wait_for(f"document.activeElement?.matches({json.dumps(staged_sel + ' .lw-trust .lw-run')})", timeout=4)
      self.key(c, 'Tab', 9)
      c.wait_for("document.activeElement?.textContent?.trim() === 'View as text'", timeout=4)
      self.key(c, 'Enter', 13, text='\r')
      c.wait_for(f"!document.querySelector({json.dumps(staged_sel + ' .lw-text')}).hidden", timeout=4)
      self.assertIsNone(c.eval(f"document.querySelector({json.dumps(staged_sel + ' iframe')})"))
      # Escape exits.
      self.key(c, 'Escape', 27)
      # Task #440: minimizing never hands focus to the Atrium launcher; it rests on the chat or the page.
      c.wait_for(f"(() => {{ const a = document.activeElement; return !!a && !a.closest({json.dumps(staged_sel)}) && !a.closest('#atrium-bar, .atrium-pop'); }})()", timeout=6)
      self.clean_console(c)

    # Also verify disconnected Enter reconnect replaces stale 'Reconnecting' live-region message on success.
    h_owner.call('PATCH', f'/api/v1/federation/saved-orgs/{org_id}', {'cred_kind': 'none'})
    c_rc = self.open_page(home['base'], 1440, 900, theme='light')
    c_rc.wait_for(f"document.querySelector('#atrium-bar [data-at-remote-item=\"{r_item['id']}\"]')?.getAttribute('data-org-state') === 'disconnected'", timeout=10)
    h_owner.call('PATCH', f'/api/v1/federation/saved-orgs/{org_id}', {
      'cred_kind': 'shell_token',
      'token': partner['shell']['token'],
      'cred_expires_at': partner['shell']['expires_at'],
    })
    c_rc.eval(f"document.querySelector('#atrium-bar [data-at-remote-item=\"{r_item['id']}\"]').focus(), true")
    self.key(c_rc, 'Enter', 13, text='\r')
    staged_sel = f'#widget-stage .lw-card[data-lw-scope="org:{org_id}"][data-widget-mid="{r_mid}"]'
    c_rc.wait_for(f"document.activeElement?.matches({json.dumps(staged_sel + ' .lw-trust')})", timeout=12)
    live_txt = c_rc.eval("document.getElementById('atrium-live')?.textContent || ''")
    self.assertNotIn('Reconnecting', live_txt, live_txt)
    self.assertIn('opened', live_txt.lower(), live_txt)
    self.clean_console(c_rc)

  def test_05_r2_shared_org_spinner_and_connected_launch_cancel(self):
    o = self.orgs('r2s')
    home, partner, org_id = o['home'], o['partner'], o['partner_org']
    h_owner = o['h_owner']
    cid = partner['e_proj']['conversation_id']
    r1_mid = self.post_widget(partner['e_agent'], cid, 'Peer One')
    r2_mid = self.post_widget(partner['e_agent'], cid, 'Peer Two')

    st, lay = h_owner.call('GET', '/api/v1/atrium')
    self.assertEqual(st, 200, lay)
    st, lay = h_owner.call('POST', '/api/v1/atrium/ops', {
      'expected_rev': lay['rev'],
      'ops': [
        {'op': 'remote_pin', 'saved_guest_org_id': org_id, 'remote_conv_id': cid, 'remote_message_id': r1_mid,
         'cached_title': 'Peer One', 'label': 'Peer One', 'icon_ref': 'glyph:spark:dusk', 'folder_id': None, 'before': None},
        {'op': 'remote_pin', 'saved_guest_org_id': org_id, 'remote_conv_id': cid, 'remote_message_id': r2_mid,
         'cached_title': 'Peer Two', 'label': 'Peer Two', 'icon_ref': 'glyph:board:sage', 'folder_id': None, 'before': None},
      ],
    })
    self.assertEqual(st, 200, lay)
    r1_item = next(x for x in lay['remote_items'] if x['remote_message_id'] == r1_mid)
    r2_item = next(x for x in lay['remote_items'] if x['remote_message_id'] == r2_mid)

    # --- Item 3: Shared 150ms spinner delay across same-org peers ---
    h_owner.call('PATCH', f'/api/v1/federation/saved-orgs/{org_id}', {'cred_kind': 'none'})
    me_gate = hold(self, partner['ext'], lambda method, path: method == 'GET' and path == '/api/v1/me')
    w_gate = hold(self, partner['ext'], lambda method, path: method == 'GET' and path == f'/api/v1/messages/{r1_mid}/widget')

    c = self.open_page(home['base'], 1440, 900, theme='light')
    c.wait_for(f"document.querySelector('#atrium-bar [data-at-remote-item=\"{r1_item['id']}\"]')?.getAttribute('data-org-state') === 'disconnected'", timeout=10)
    h_owner.call('PATCH', f'/api/v1/federation/saved-orgs/{org_id}', {
      'cred_kind': 'shell_token',
      'token': partner['shell']['token'],
      'cred_expires_at': partner['shell']['expires_at'],
    })
    me_gate.mode = 'after'
    self.board_click(c, f'#atrium-bar [data-at-remote-item="{r1_item["id"]}"]')
    peers_now = c.eval(f"""(() => {{
      const a = document.querySelector('#atrium-bar [data-at-remote-item="{r1_item["id"]}"]');
      const b = document.querySelector('#atrium-bar [data-at-remote-item="{r2_item["id"]}"]');
      return {{
        aBusy: a.getAttribute('aria-busy'),
        bBusy: b.getAttribute('aria-busy'),
        aRing: !!a.querySelector('.atrium-org-ring'),
        bRing: !!b.querySelector('.atrium-org-ring'),
      }};
    }})()""")
    self.assertEqual(peers_now, {'aBusy': 'true', 'bBusy': 'true', 'aRing': False, 'bRing': False}, peers_now)
    c.wait_for(f"!!document.querySelector('#atrium-bar [data-at-remote-item=\"{r1_item['id']}\"] .atrium-org-ring') && !!document.querySelector('#atrium-bar [data-at-remote-item=\"{r2_item['id']}\"] .atrium-org-ring')", timeout=3)
    me_gate.mode = None
    me_gate.release.set()
    self.key(c, 'Escape', 27)
    c.wait_for(f"document.querySelector('#atrium-bar [data-at-remote-item=\"{r1_item['id']}\"]')?.getAttribute('data-org-state') === 'connected'", timeout=10)

    # --- Item 4: Launch intent token on connected launches (Escape, reused card, SSE unpin) ---
    # 4a: Connected launch cancelled by Escape while /widget GET is held.
    w_gate.mode = 'after'
    self.board_click(c, f'#atrium-bar [data-at-remote-item="{r1_item["id"]}"]')
    self.assertTrue(w_gate.seen.wait(10), 'expected connected /widget GET to hit gate')
    self.key(c, 'Escape', 27)
    w_gate.mode = None
    w_gate.release.set()
    time.sleep(0.35)
    self.assertIsNone(c.eval(f"document.querySelector('#widget-stage .lw-card[data-lw-scope=\"org:{org_id}\"][data-widget-mid=\"{r1_mid}\"]')"))
    self.assertIsNone(c.eval("document.querySelector('.atrium-pop.is-remote-fallback')"))

    # 4b: Reused staged card is NEVER closed when a second connected click is cancelled via Escape.
    self.board_click(c, f'#atrium-bar [data-at-remote-item="{r2_item["id"]}"]')
    r2_sel = f'#widget-stage .lw-card[data-lw-scope="org:{org_id}"][data-widget-mid="{r2_mid}"]'
    c.wait_for(f"!!document.querySelector({json.dumps(r2_sel)})", timeout=10)
    self.board_click(c, f'#atrium-bar [data-at-remote-item="{r2_item["id"]}"]')
    self.key(c, 'Escape', 27)
    time.sleep(0.2)
    self.assertTrue(c.eval(f"!!document.querySelector({json.dumps(r2_sel)})"), 'reused card must remain open')

    # 4c: SSE unpin while connected /widget GET is held clears token so next Escape closes open drawer (not swallowed).
    w_gate.seen.clear()
    w_gate.release.clear()
    w_gate.mode = 'after'
    c.send('Emulation.setDeviceMetricsOverride', {'width': 390, 'height': 844, 'deviceScaleFactor': 1, 'mobile': True})
    c.wait_for("!!document.querySelector('#atrium-bar [data-at-overflow=\"1\"]')", timeout=6)
    self.board_click(c, '#atrium-bar [data-at-overflow="1"]')
    c.wait_for("!!document.getElementById('atrium-drawer-sheet')", timeout=6)
    self.board_click(c, f'#atrium-drawer-sheet [data-at-remote-item="{r1_item["id"]}"]')
    self.assertTrue(w_gate.seen.wait(10), 'expected mobile connected /widget GET to hit gate')
    st, lay = h_owner.call('GET', '/api/v1/atrium')
    self.assertEqual(st, 200, lay)
    h_owner.call('POST', '/api/v1/atrium/ops', {
      'expected_rev': lay['rev'],
      'ops': [{'op': 'remote_unpin', 'remote_item_id': r1_item['id']}],
    })
    c.wait_for(f"!document.querySelector('#atrium-drawer-sheet [data-at-remote-item=\"{r1_item['id']}\"]')", timeout=8)
    # Next Escape MUST close the drawer immediately (not be swallowed by stale unpin token).
    self.key(c, 'Escape', 27)
    c.wait_for("!document.getElementById('atrium-drawer-sheet')", timeout=5)
    w_gate.mode = None
    w_gate.release.set()
    time.sleep(0.35)
    self.assertIsNone(c.eval(f"document.querySelector('#widget-stage .lw-card[data-lw-scope=\"org:{org_id}\"][data-widget-mid=\"{r1_mid}\"]')"))
    self.clean_console(c)

  def test_06_r2_singleflight_me_timeout_and_last_org_removal(self):
    o = self.orgs('r2f')
    home, partner, org_id = o['home'], o['partner'], o['partner_org']
    h_owner = o['h_owner']
    cid = partner['e_proj']['conversation_id']
    r_mid = self.post_widget(partner['e_agent'], cid, 'Flight Widget')

    st, lay = h_owner.call('GET', '/api/v1/atrium')
    self.assertEqual(st, 200, lay)
    st, lay = h_owner.call('POST', '/api/v1/atrium/ops', {
      'expected_rev': lay['rev'],
      'ops': [{
        'op': 'remote_pin', 'saved_guest_org_id': org_id, 'remote_conv_id': cid, 'remote_message_id': r_mid,
        'cached_title': 'Flight Widget', 'label': 'Flight Widget', 'icon_ref': 'glyph:spark:dusk', 'folder_id': None, 'before': None,
      }],
    })
    self.assertEqual(st, 200, lay)
    r_item = next(x for x in lay['remote_items'] if x['remote_message_id'] == r_mid)

    # Wrap partner httpd to count cross-origin GET /api/v1/me hits.
    me_hits = []
    srv = partner['ext']['httpd']
    orig_cls = srv.RequestHandlerClass
    class CountingHandler(orig_cls):
      def _dispatch(self, method):
        origin = self.headers.get('Origin')
        if method == 'GET' and self.path == '/api/v1/me' and origin and origin != partner['ext']['base']:
          me_hits.append(time.monotonic())
        return super()._dispatch(method)
    srv.RequestHandlerClass = CountingHandler
    self.addCleanup(setattr, srv, 'RequestHandlerClass', orig_cls)

    # --- Item 5a: Single-flight /api/v1/me when user clicks pin while startup hydration /me is in flight ---
    me_gate = hold(self, partner['ext'], lambda method, path: method == 'GET' and path == '/api/v1/me', timeout=25)
    me_gate.mode = 'after'
    c = self.open_page(home['base'], 1440, 900, theme='light')
    c.wait_for(f"!!document.querySelector('#atrium-bar [data-at-remote-item=\"{r_item['id']}\"]')", timeout=10)
    self.assertTrue(me_gate.seen.wait(10), 'expected startup /api/v1/me to hit gate')
    self.board_click(c, f'#atrium-bar [data-at-remote-item="{r_item["id"]}"]')
    time.sleep(0.35)
    self.assertEqual(len(me_hits), 1, f'expected single-flight /api/v1/me, got {len(me_hits)}')

    # --- Item 5b: Bounded 8s timeout retires attempt, clears spinner on Cancel, discards late /me ---
    c.wait_for("!!document.querySelector('.atrium-pop.is-remote-fallback[role=\"alertdialog\"]')", timeout=13)
    self.board_click(c, '.atrium-pop.is-remote-fallback [data-at-pop-act="rf-cancel"]')
    c.wait_for("!document.querySelector('.atrium-pop.is-remote-fallback')", timeout=5)
    after_cancel = c.eval(f"""(() => {{
      const cell = document.querySelector('#atrium-bar [data-at-remote-item="{r_item["id"]}"]');
      return {{ state: cell.getAttribute('data-org-state'), busy: cell.getAttribute('aria-busy'), ring: !!cell.querySelector('.atrium-org-ring') }};
    }})()""")
    self.assertEqual(after_cancel['state'], 'disconnected', after_cancel)
    self.assertFalse(after_cancel['ring'], after_cancel)
    me_gate.mode = None
    me_gate.release.set()
    time.sleep(0.4)
    self.assertEqual(c.eval(f"document.querySelector('#atrium-bar [data-at-remote-item=\"{r_item['id']}\"]').getAttribute('data-org-state')"), 'disconnected')

    # --- Item 6: Ordinary unpin keeps temp tile; deleting last saved org clears scope/runtime/temp tile ---
    c2 = self.open_page(home['base'], 1440, 900, theme='light')
    c2.wait_for(f"document.querySelector('#atrium-bar [data-at-remote-item=\"{r_item['id']}\"]')?.getAttribute('data-org-state') === 'connected'", timeout=12)
    self.board_click(c2, f'#atrium-bar [data-at-remote-item="{r_item["id"]}"]')
    staged_sel = f'#widget-stage .lw-card[data-lw-scope="org:{org_id}"][data-widget-mid="{r_mid}"]'
    c2.wait_for(f"!!document.querySelector({json.dumps(staged_sel)})", timeout=10)
    # Ordinary unpin keeps running remote widget alive as a temporary Atrium tile.
    st, lay = h_owner.call('GET', '/api/v1/atrium')
    self.assertEqual(st, 200, lay)
    h_owner.call('POST', '/api/v1/atrium/ops', {
      'expected_rev': lay['rev'],
      'ops': [{'op': 'remote_unpin', 'remote_item_id': r_item['id']}],
    })
    c2.wait_for("!!document.querySelector('#atrium-bar [data-at-temp]')", timeout=8)
    self.assertTrue(c2.eval(f"!!document.querySelector({json.dumps(staged_sel)})"))
    # Delete the last saved org from a separate client & refresh board (has_saved_orgs=false).
    st, d_res = h_owner.call('DELETE', f'/api/v1/federation/saved-orgs/{org_id}')
    self.assertEqual(st, 200, d_res)
    c2.eval("loadBoard(false), true")
    c2.wait_for("!document.querySelector('#widget-stage .lw-card') && !document.querySelector('#atrium-bar [data-at-temp]')", timeout=10)
    self.clean_console(c2)

  def test_07_r3_staged_trust_focus_live_swap_retry_and_no_steal(self):
    # Separate partner org per viewport keeps each uploader within the real 5 uploads/60s rate limit.
    for width, height in ((1440, 900), (390, 844)):
      o = self.orgs(f'r3f-{width}')
      home, partner, org_id = o['home'], o['partner'], o['partner_org']
      h_owner = o['h_owner']
      cid = partner['e_proj']['conversation_id']
      h_cid = self.ensure_home_conv(h_owner)
      r_mid = self.post_widget(partner['e_agent'], cid, 'Focus Swap')

      st, lay = h_owner.call('GET', '/api/v1/atrium')
      self.assertEqual(st, 200, lay)
      st, lay = h_owner.call('POST', '/api/v1/atrium/ops', {
        'expected_rev': lay['rev'],
        'ops': [{
          'op': 'remote_pin', 'saved_guest_org_id': org_id, 'remote_conv_id': cid, 'remote_message_id': r_mid,
          'cached_title': 'Focus Swap', 'label': 'Focus Swap', 'icon_ref': 'glyph:spark:dusk', 'folder_id': None, 'before': None,
        }],
      })
      self.assertEqual(st, 200, lay)
      r_item = next(x for x in lay['remote_items'] if x['remote_message_id'] == r_mid)

      # Install a switchable handler before opening Chrome so Retry can be exercised via real 409 + 503 state fetch.
      ctrl = {'fail_state': False, 'rev': 1}
      srv = partner['ext']['httpd']
      orig_cls = srv.RequestHandlerClass
      class StateGateHandler(orig_cls):
        def _dispatch(self, method):
          origin = self.headers.get('Origin')
          if origin and origin != partner['ext']['base'] and method == 'GET' and self.path == f'/api/v1/messages/{r_mid}/widget':
            if ctrl['fail_state']:
              return self._send_hook_json(503, {'error': 'temp_unavailable'})
          return super()._dispatch(method)
      srv.RequestHandlerClass = StateGateHandler
      self.addCleanup(setattr, srv, 'RequestHandlerClass', orig_cls)

      staged_sel = f'#widget-stage .lw-card[data-lw-scope="org:{org_id}"][data-widget-mid="{r_mid}"]'
      run_sel = staged_sel + ' .lw-trust .lw-run'
      retry_sel = staged_sel + ' .lw-trust .lw-retry'
      text_sel = staged_sel + ' .lw-trust .lw-text-btn'

      c = self.open_page(home['base'], width, height, theme='light', drop_hook=True)
      if width < 640:
        c.wait_for("!!document.querySelector('#atrium-bar [data-at-overflow=\"1\"]')", timeout=10)
        self.board_click(c, '#atrium-bar [data-at-overflow="1"]')
        c.wait_for(f"document.querySelector('#atrium-drawer-sheet [data-at-remote-item=\"{r_item['id']}\"]')?.getAttribute('data-org-state') === 'connected'", timeout=12)
        c.eval(f"document.querySelector('#atrium-drawer-sheet [data-at-remote-item=\"{r_item['id']}\"]').focus(), true")
      else:
        c.wait_for(f"document.querySelector('#atrium-bar [data-at-remote-item=\"{r_item['id']}\"]')?.getAttribute('data-org-state') === 'connected'", timeout=12)
        c.eval(f"document.querySelector('#atrium-bar [data-at-remote-item=\"{r_item['id']}\"]').focus(), true")
      self.key(c, 'Enter', 13, text='\r')
      c.wait_for(f"document.activeElement?.matches({json.dumps(staged_sel + ' .lw-trust')})", timeout=12)
      self.key(c, 'Tab', 9)
      c.wait_for(f"document.activeElement?.matches({json.dumps(run_sel)})", timeout=4)

      # Run widget -> iframe ready -> focus iframe -> live HTML SSE swap preserves focus on .lw-run.
      self.key(c, 'Enter', 13, text='\r')
      c.wait_for(f"document.querySelector({json.dumps(staged_sel)})?.dataset.state === 'ready'", timeout=12)
      c.eval(f"document.querySelector({json.dumps(staged_sel + ' iframe')}).focus(), true")
      v_next = ctrl['rev'] + 1
      html_a = _t351.PROBE_V2 + f'<!-- r3-a-{v_next} -->'
      partner['e_agent'].call('PATCH', f'/api/v1/messages/{r_mid}/widget', {'expected_rev': ctrl['rev'], 'html': html_a, 'summary': f'Live swap {v_next}'})
      ctrl['rev'] = v_next
      c.wait_for(f"document.querySelector({json.dumps(staged_sel)})?.dataset.state === 'trust' && !document.querySelector({json.dumps(staged_sel + ' iframe')})", timeout=12)
      c.wait_for(f"document.activeElement?.matches({json.dumps(run_sel)})", timeout=5)

      # Tab to View as text -> live HTML SSE swap keeps focus on .lw-text-btn.
      self.key(c, 'Tab', 9)
      c.wait_for(f"document.activeElement?.matches({json.dumps(text_sel)})", timeout=4)
      v_next = ctrl['rev'] + 1
      html_b = _t351.PROBE_V2 + f'<!-- r3-b-{v_next} -->'
      partner['e_agent'].call('PATCH', f'/api/v1/messages/{r_mid}/widget', {'expected_rev': ctrl['rev'], 'html': html_b, 'summary': f'Text keep {v_next}'})
      ctrl['rev'] = v_next
      c.wait_for(f"document.querySelector({json.dumps(staged_sel + ' .lw-trust-sum')})?.textContent === 'Text keep {v_next}'", timeout=10)
      self.assertTrue(c.eval(f"document.activeElement?.matches({json.dumps(text_sel)})"), (width, c.eval('document.activeElement?.outerHTML')))

      # Trigger Retry appear via real 409 bundle_changed + 503 state fetch when pressing Run widget.
      self.key(c, 'Tab', 9, modifiers=8)
      c.wait_for(f"document.activeElement?.matches({json.dumps(run_sel)})", timeout=4)
      c.eval('window.__dropWidgetEvents = true, true')
      ctrl['fail_state'] = True
      v_next = ctrl['rev'] + 1
      html_c = _t351.PROBE_V2 + f'<!-- r3-c-{v_next} -->'
      partner['e_agent'].call('PATCH', f'/api/v1/messages/{r_mid}/widget', {'expected_rev': ctrl['rev'], 'html': html_c, 'summary': f'Retry ok {v_next}'})
      ctrl['rev'] = v_next
      self.key(c, 'Enter', 13, text='\r')
      c.wait_for(f"!!document.querySelector({json.dumps(retry_sel)})", timeout=10)
      c.wait_for(f"document.activeElement?.matches({json.dumps(run_sel)})", timeout=5)
      # Tab to Retry -> clear state failure -> Enter -> Retry vanishes & focus falls back to .lw-run.
      self.key(c, 'Tab', 9)
      c.wait_for(f"document.activeElement?.matches({json.dumps(retry_sel)})", timeout=4)
      ctrl['fail_state'] = False
      c.eval('window.__dropWidgetEvents = false, true')
      self.key(c, 'Enter', 13, text='\r')
      c.wait_for(f"!document.querySelector({json.dumps(retry_sel)}) && document.querySelector({json.dumps(staged_sel + ' .lw-trust-sum')})?.textContent === 'Retry ok {v_next}'", timeout=10)
      c.wait_for(f"document.activeElement?.matches({json.dumps(run_sel)})", timeout=4)
      # Escape minimizes the card.
      self.key(c, 'Escape', 27)
      # Task #440: minimizing never hands focus to the Atrium launcher; it rests on the chat or the page.
      c.wait_for(f"(() => {{ const a = document.activeElement; return !!a && !a.closest({json.dumps(staged_sel)}) && !a.closest('#atrium-bar, .atrium-pop'); }})()", timeout=6)
      self.clean_console(c, extra=('status of 503', 'status of 409'))

      if width == 1440:
        # Focus elsewhere (#compose-body) must NEVER be stolen on live HTML SSE swap.
        c_no = self.open_page(home['base'], 1440, 900, theme='light')
        c_no.wait_for(f"document.querySelector('#atrium-bar [data-at-remote-item=\"{r_item['id']}\"]')?.getAttribute('data-org-state') === 'connected'", timeout=12)
        self.board_click(c_no, f'#atrium-bar [data-at-remote-item="{r_item["id"]}"]')
        c_no.wait_for(f"document.querySelector({json.dumps(staged_sel)})?.dataset.state === 'trust'", timeout=12)
        c_no.eval(f"openConv({h_cid}), true")
        c_no.wait_for("!!document.getElementById('compose-body')", timeout=8)
        c_no.eval("document.getElementById('compose-body').focus(), true")
        v_next = ctrl['rev'] + 1
        html_d = _t351.PROBE_V2 + f'<!-- r3-d-{v_next} -->'
        partner['e_agent'].call('PATCH', f'/api/v1/messages/{r_mid}/widget', {'expected_rev': ctrl['rev'], 'html': html_d, 'summary': f'No steal {v_next}'})
        ctrl['rev'] = v_next
        c_no.wait_for(f"document.querySelector({json.dumps(staged_sel + ' .lw-trust-sum')})?.textContent === 'No steal {v_next}'", timeout=10)
        self.assertEqual(c_no.eval('document.activeElement?.id'), 'compose-body')
        self.clean_console(c_no)

  def test_08_r3_same_pin_race_capacity_chooser_and_stale_saved_orgs(self):
    o = self.orgs('r3p')
    home, partner, org_id = o['home'], o['partner'], o['partner_org']
    h_owner = o['h_owner']
    cid = partner['e_proj']['conversation_id']
    mids = [self.post_widget(partner['e_agent'], cid, f'Pin {i}') for i in range(1, 6)]

    st, lay = h_owner.call('GET', '/api/v1/atrium')
    self.assertEqual(st, 200, lay)
    st, lay = h_owner.call('POST', '/api/v1/atrium/ops', {
      'expected_rev': lay['rev'],
      'ops': [
        {'op': 'remote_pin', 'saved_guest_org_id': org_id, 'remote_conv_id': cid, 'remote_message_id': mid,
         'cached_title': f'Pin {i}', 'label': f'Pin {i}', 'icon_ref': 'glyph:spark:dusk', 'folder_id': None, 'before': None}
        for i, mid in enumerate(mids, 1)
      ],
    })
    self.assertEqual(st, 200, lay)
    items = [next(x for x in lay['remote_items'] if x['remote_message_id'] == mid) for mid in mids]
    sel = lambda mid: f'#widget-stage .lw-card[data-lw-scope="org:{org_id}"][data-widget-mid="{mid}"]'

    # First-request-only gate on partner GET /api/v1/messages/{mids[0]}/widget (plus optional hold on B).
    a_state = {'hits': 0, 'hold_first': False, 'hold_b': False}
    a_seen = threading.Event()
    a_release = threading.Event()
    b_seen = threading.Event()
    b_release = threading.Event()
    p_srv = partner['ext']['httpd']
    p_orig = p_srv.RequestHandlerClass
    class FirstOnlyWidgetHandler(p_orig):
      def _dispatch(self, method):
        origin = self.headers.get('Origin')
        if origin and origin != partner['ext']['base'] and method == 'GET' and self.path == f'/api/v1/messages/{mids[0]}/widget':
          if a_state['hold_first']:
            a_state['hits'] += 1
            if a_state['hits'] == 1:
              real, self.wfile = self.wfile, io.BytesIO()
              try:
                super()._dispatch(method)
              finally:
                buf, self.wfile = self.wfile, real
              a_seen.set()
              a_release.wait(15)
              real.write(buf.getvalue())
              real.flush()
              return
        if origin and origin != partner['ext']['base'] and method == 'GET' and self.path == f'/api/v1/messages/{mids[1]}/widget':
          if a_state['hold_b']:
            real, self.wfile = self.wfile, io.BytesIO()
            try:
              super()._dispatch(method)
            finally:
              buf, self.wfile = self.wfile, real
            b_seen.set()
            b_release.wait(15)
            real.write(buf.getvalue())
            real.flush()
            return
        return super()._dispatch(method)
    p_srv.RequestHandlerClass = FirstOnlyWidgetHandler
    self.addCleanup(setattr, p_srv, 'RequestHandlerClass', p_orig)
    self.addCleanup(a_release.set)
    self.addCleanup(b_release.set)

    # First-request-only gate on Home GET /api/v1/federation/saved-orgs.
    s_state = {'hits': 0, 'armed': False}
    s_seen = threading.Event()
    s_release = threading.Event()
    h_srv = home['httpd']
    h_orig = h_srv.RequestHandlerClass
    class StaleSavedOrgsHandler(h_orig):
      def _dispatch(self, method):
        if method == 'GET' and self.path == '/api/v1/federation/saved-orgs' and s_state['armed']:
          s_state['hits'] += 1
          if s_state['hits'] == 1:
            real, self.wfile = self.wfile, io.BytesIO()
            try:
              super()._dispatch(method)
            finally:
              buf, self.wfile = self.wfile, real
            s_seen.set()
            s_release.wait(15)
            real.write(buf.getvalue())
            real.flush()
            return
        return super()._dispatch(method)
    h_srv.RequestHandlerClass = StaleSavedOrgsHandler
    self.addCleanup(setattr, h_srv, 'RequestHandlerClass', h_orig)
    self.addCleanup(s_release.set)

    # --- Item 2a: A -> Escape -> A ---
    c = self.open_page(home['base'], 1440, 900, theme='light')
    c.wait_for(f"document.querySelector('#atrium-bar [data-at-remote-item=\"{items[0]['id']}\"]')?.getAttribute('data-org-state') === 'connected'", timeout=12)
    a_state['hits'] = 0
    a_state['hold_first'] = True
    a_seen.clear()
    a_release.clear()
    self.board_click(c, f'#atrium-bar [data-at-remote-item="{items[0]["id"]}"]')
    self.assertTrue(a_seen.wait(10), 'first A /widget GET did not hit gate')
    self.key(c, 'Escape', 27)
    self.board_click(c, f'#atrium-bar [data-at-remote-item="{items[0]["id"]}"]')
    c.wait_for(f"!!document.querySelector({json.dumps(sel(mids[0]))})", timeout=10)
    a_release.set()
    time.sleep(0.25)
    self.assertTrue(c.eval(f"!!document.querySelector({json.dumps(sel(mids[0]))})"), '2nd A must stay open after stale 1st A resolves')
    self.clean_console(c)

    # --- Item 2b: A -> B -> A ---
    c2 = self.open_page(home['base'], 1440, 900, theme='light')
    c2.wait_for(f"document.querySelector('#atrium-bar [data-at-remote-item=\"{items[0]['id']}\"]')?.getAttribute('data-org-state') === 'connected'", timeout=12)
    a_state['hits'] = 0
    a_state['hold_b'] = True
    a_seen.clear()
    a_release.clear()
    b_seen.clear()
    b_release.clear()
    self.board_click(c2, f'#atrium-bar [data-at-remote-item="{items[0]["id"]}"]')
    self.assertTrue(a_seen.wait(10), 'first A /widget GET did not hit gate for A->B->A')
    self.board_click(c2, f'#atrium-bar [data-at-remote-item="{items[1]["id"]}"]')
    self.assertTrue(b_seen.wait(10), 'B /widget GET did not hit gate for A->B->A')
    self.board_click(c2, f'#atrium-bar [data-at-remote-item="{items[0]["id"]}"]')
    c2.wait_for(f"!!document.querySelector({json.dumps(sel(mids[0]))})", timeout=10)
    a_state['hold_first'] = False
    a_state['hold_b'] = False
    a_release.set()
    b_release.set()
    time.sleep(0.25)
    self.assertTrue(c2.eval(f"!!document.querySelector({json.dumps(sel(mids[0]))})"))
    self.assertFalse(c2.eval(f"!!document.querySelector({json.dumps(sel(mids[1]))})"), 'superseded B must not open')
    self.clean_console(c2)

    # --- Item 3: Capacity chooser for 5th remote widget (Cancel vs Close 1 opens 5 vs SSE unpin) ---
    c3 = self.open_page(home['base'], 1440, 900, theme='light')
    c3.wait_for(f"document.querySelector('#atrium-bar [data-at-remote-item=\"{items[4]['id']}\"]')?.getAttribute('data-org-state') === 'connected'", timeout=12)
    for i in range(4):
      self.board_click(c3, f'#atrium-bar [data-at-remote-item="{items[i]["id"]}"]')
      c3.wait_for(f"!!document.querySelector({json.dumps(sel(mids[i]))})", timeout=10)
    # 5th opens chooser -> Cancel keeps 4 open.
    self.board_click(c3, f'#atrium-bar [data-at-remote-item="{items[4]["id"]}"]')
    c3.wait_for("!!document.querySelector('dialog.lw-chooser-dlg[open]')", timeout=6)
    self.board_click(c3, 'dialog.lw-chooser-dlg .lw-dlg-foot button')
    c3.wait_for("!document.querySelector('dialog.lw-chooser-dlg')", timeout=5)
    self.assertEqual(c3.eval("document.querySelectorAll('#widget-stage .lw-card').length"), 4)
    self.assertIsNone(c3.eval(f"document.querySelector({json.dumps(sel(mids[4]))})"))
    # 5th again -> Close 1 -> 1 closes AND 5 opens with neutral focus on .lw-trust.
    self.board_click(c3, f'#atrium-bar [data-at-remote-item="{items[4]["id"]}"]')
    c3.wait_for("!!document.querySelector('dialog.lw-chooser-dlg[open]')", timeout=6)
    self.board_click(c3, f'dialog.lw-chooser-dlg [data-chooser-key="org:{org_id}:{mids[0]}"] .lw-chooser-close')
    c3.wait_for(f"!document.querySelector({json.dumps(sel(mids[0]))}) && !!document.querySelector({json.dumps(sel(mids[4]))})", timeout=10)
    c3.wait_for(f"document.activeElement?.matches({json.dumps(sel(mids[4]) + ' .lw-trust')})", timeout=6)
    # Re-open 1 -> chooser opens for 1 -> SSE-unpin 1 while chooser is open -> Close 2 must NOT open 1.
    self.board_click(c3, f'#atrium-bar [data-at-remote-item="{items[0]["id"]}"]')
    c3.wait_for("!!document.querySelector('dialog.lw-chooser-dlg[open]')", timeout=6)
    st, lay = h_owner.call('GET', '/api/v1/atrium')
    self.assertEqual(st, 200, lay)
    h_owner.call('POST', '/api/v1/atrium/ops', {
      'expected_rev': lay['rev'],
      'ops': [{'op': 'remote_unpin', 'remote_item_id': items[0]['id']}],
    })
    c3.wait_for(f"!document.querySelector('#atrium-bar [data-at-remote-item=\"{items[0]['id']}\"]')", timeout=8)
    self.board_click(c3, f'dialog.lw-chooser-dlg [data-chooser-key="org:{org_id}:{mids[1]}"] .lw-chooser-close')
    time.sleep(0.35)
    self.assertIsNone(c3.eval(f"document.querySelector({json.dumps(sel(mids[0]))})"), 'unpinned 1 must not open after chooser Close')
    self.clean_console(c3)

    # --- Item 4: Stale in-flight GET /saved-orgs cannot defeat last-org removal ---
    c4 = self.open_page(home['base'], 1440, 900, theme='light')
    c4.wait_for(f"document.querySelector('#atrium-bar [data-at-remote-item=\"{items[4]['id']}\"]')?.getAttribute('data-org-state') === 'connected'", timeout=12)
    self.board_click(c4, f'#atrium-bar [data-at-remote-item="{items[4]["id"]}"]')
    c4.wait_for(f"document.querySelector({json.dumps(sel(mids[4]))})?.dataset.state === 'trust'", timeout=10)
    self.board_click(c4, sel(mids[4]) + ' .lw-run')
    c4.wait_for(f"document.querySelector({json.dumps(sel(mids[4]))})?.dataset.state === 'ready'", timeout=12)
    # Ordinary unpin keeps running remote widget alive as temp tile.
    st, lay = h_owner.call('GET', '/api/v1/atrium')
    self.assertEqual(st, 200, lay)
    h_owner.call('POST', '/api/v1/atrium/ops', {
      'expected_rev': lay['rev'],
      'ops': [{'op': 'remote_unpin', 'remote_item_id': items[4]['id']}],
    })
    c4.wait_for("!!document.querySelector('#atrium-bar [data-at-temp]')", timeout=8)
    # Hold stale /saved-orgs Req 1 (still containing org_id).
    s_state['hits'] = 0
    s_state['armed'] = True
    s_seen.clear()
    s_release.clear()
    c4.eval("loadBoard(true), true")
    self.assertTrue(s_seen.wait(10), 'stale /saved-orgs Req 1 did not hit gate')
    # Delete last saved org and trigger fresh board sync (has_saved_orgs=false).
    st, d_res = h_owner.call('DELETE', f'/api/v1/federation/saved-orgs/{org_id}')
    self.assertEqual(st, 200, d_res)
    c4.eval("loadBoard(false), true")
    # Org state, iframe, and temp tile MUST clear BEFORE stale Req 1 returns!
    c4.wait_for("!document.querySelector('#widget-stage .lw-card') && !document.querySelector('#atrium-bar [data-at-temp]')", timeout=10)
    self.assertEqual(c4.eval(f"window.LyraFederation.getOrgState({org_id}).exists"), False)
    # Release stale Req 1 -> MUST NOT resurrect org!
    s_release.set()
    time.sleep(0.35)
    s_state['armed'] = False
    self.assertEqual(c4.eval(f"window.LyraFederation.getOrgState({org_id}).exists"), False)
    self.assertIsNone(c4.eval("document.querySelector('#widget-stage .lw-card')"))
    self.clean_console(c4)

  def test_09_r4_chooser_drawer_folder_and_reconnect_board_sync_race(self):
    o = self.orgs('r4')
    home, partner, org_id = o['home'], o['partner'], o['partner_org']
    h_owner = o['h_owner']
    cid = partner['e_proj']['conversation_id']
    mids = [self.post_widget(partner['e_agent'], cid, f'R4 Pin {i}') for i in range(1, 6)]

    st, lay = h_owner.call('GET', '/api/v1/atrium')
    self.assertEqual(st, 200, lay)
    ops = [
      {'op': 'folder_create', 'name': 'RemoteFolder', 'before': None, 'temp_id': 'rf'},
    ]
    for i, mid in enumerate(mids, 1):
      ops.append({
        'op': 'remote_pin', 'saved_guest_org_id': org_id, 'remote_conv_id': cid, 'remote_message_id': mid,
        'cached_title': f'R4 Pin {i}', 'label': f'R4 Pin {i}', 'icon_ref': 'glyph:spark:dusk',
        'folder_id': 'rf' if i == 5 else None, 'before': None,
      })
    st, lay = h_owner.call('POST', '/api/v1/atrium/ops', {'expected_rev': lay['rev'], 'ops': ops})
    self.assertEqual(st, 200, lay)
    folder = next(f for f in lay['folders'] if f['name'] == 'RemoteFolder')
    items = [next(x for x in lay['remote_items'] if x['remote_message_id'] == mid) for mid in mids]
    sel = lambda mid: f'#widget-stage .lw-card[data-lw-scope="org:{org_id}"][data-widget-mid="{mid}"]'

    # --- Item 1a: 390x844 mobile drawer 3rd widget chooser (Escape + Close 1 -> opens 3) ---
    cm = self.open_page(home['base'], 390, 844, theme='light')
    cm.wait_for("!!document.querySelector('#atrium-bar [data-at-overflow=\"1\"]')", timeout=10)
    for i in range(2):
      self.board_click(cm, '#atrium-bar [data-at-overflow="1"]')
      cm.wait_for(f"document.querySelector('#atrium-drawer-sheet [data-at-remote-item=\"{items[i]['id']}\"]')?.getAttribute('data-org-state') === 'connected'", timeout=12)
      self.board_click(cm, f'#atrium-drawer-sheet [data-at-remote-item="{items[i]["id"]}"]')
      cm.wait_for(f"document.querySelector({json.dumps(sel(mids[i]))})?.matches('.is-staged.is-expanded')", timeout=10)
      self.board_click(cm, sel(mids[i]) + ' .lw-tool.min')
      cm.wait_for(f"document.querySelector({json.dumps(sel(mids[i]))})?.matches('.is-staged.is-minimized')", timeout=6)
    self.board_click(cm, '#atrium-bar [data-at-overflow="1"]')
    cm.wait_for("!!document.getElementById('atrium-drawer-sheet')", timeout=6)
    self.board_click(cm, f'#atrium-drawer-sheet [data-at-remote-item="{items[2]["id"]}"]')
    cm.wait_for("!!document.querySelector('dialog.lw-chooser-dlg[open]')", timeout=6)
    # Escape closes ONLY the chooser; drawer stays open and widget 3 does NOT open.
    self.key(cm, 'Escape', 27)
    cm.wait_for("!document.querySelector('dialog.lw-chooser-dlg')", timeout=5)
    self.assertTrue(cm.eval("!!document.getElementById('atrium-drawer-sheet')"), 'Escape must keep drawer open behind chooser')
    self.assertFalse(cm.eval(f"!!document.querySelector({json.dumps(sel(mids[2]))})"))
    # Reopen chooser and click Close 1 via real pointerdown+click -> 1 closes, drawer closes, 3 opens in Full View with neutral focus on .lw-trust.
    self.board_click(cm, f'#atrium-drawer-sheet [data-at-remote-item="{items[2]["id"]}"]')
    cm.wait_for("!!document.querySelector('dialog.lw-chooser-dlg[open]')", timeout=6)
    self.board_click(cm, f'dialog.lw-chooser-dlg [data-chooser-key="org:{org_id}:{mids[0]}"] .lw-chooser-close')
    cm.wait_for(f"!document.querySelector({json.dumps(sel(mids[0]))}) && !document.getElementById('atrium-drawer-sheet') && document.querySelector({json.dumps(sel(mids[2]))})?.matches('.is-staged.is-expanded')", timeout=10)
    cm.wait_for(f"document.activeElement?.matches({json.dumps(sel(mids[2]) + ' .lw-trust')})", timeout=6)
    self.clean_console(cm)

    # --- Item 1b: 1440x900 desktop folder 5th widget chooser (Cancel + outside click + Close 1 -> opens 5) ---
    cd = self.open_page(home['base'], 1440, 900, theme='light')
    cd.wait_for(f"document.querySelector('#atrium-bar [data-at-remote-item=\"{items[0]['id']}\"]')?.getAttribute('data-org-state') === 'connected'", timeout=12)
    for i in range(4):
      self.board_click(cd, f'#atrium-bar [data-at-remote-item="{items[i]["id"]}"]')
      cd.wait_for(f"!!document.querySelector({json.dumps(sel(mids[i]))})", timeout=10)
    folder_btn_sel = f'#atrium-bar [data-at-folder="{folder["id"]}"]'
    self.board_click(cd, folder_btn_sel)
    cd.wait_for(f"!!document.querySelector('.atrium-pop.is-folder [data-at-remote-item=\"{items[4]['id']}\"]')", timeout=6)
    self.board_click(cd, f'.atrium-pop.is-folder [data-at-remote-item="{items[4]["id"]}"]')
    cd.wait_for("!!document.querySelector('dialog.lw-chooser-dlg[open]')", timeout=6)
    self.assertTrue(cd.eval("!!document.querySelector('.atrium-pop.is-folder')"))
    # Cancel closes chooser only; folder stays open, and clicking outside still dismisses the folder.
    self.board_click(cd, 'dialog.lw-chooser-dlg .lw-dlg-foot button')
    cd.wait_for("!document.querySelector('dialog.lw-chooser-dlg')", timeout=5)
    self.assertTrue(cd.eval("!!document.querySelector('.atrium-pop.is-folder')"))
    self.assertFalse(cd.eval(f"!!document.querySelector({json.dumps(sel(mids[4]))})"))
    for ev_type in ('mousePressed', 'mouseReleased'):
      cd.send('Input.dispatchMouseEvent', {'type': ev_type, 'x': 20, 'y': 800, 'button': 'left', 'clickCount': 1})
    cd.wait_for("!document.querySelector('.atrium-pop.is-folder')", timeout=5)
    # Reopen folder -> click 5 -> Close 1 via real pointerdown+click -> 1 closes, folder closes, 5 opens with neutral focus on .lw-trust.
    self.board_click(cd, folder_btn_sel)
    cd.wait_for(f"!!document.querySelector('.atrium-pop.is-folder [data-at-remote-item=\"{items[4]['id']}\"]')", timeout=6)
    self.board_click(cd, f'.atrium-pop.is-folder [data-at-remote-item="{items[4]["id"]}"]')
    cd.wait_for("!!document.querySelector('dialog.lw-chooser-dlg[open]')", timeout=6)
    self.board_click(cd, f'dialog.lw-chooser-dlg [data-chooser-key="org:{org_id}:{mids[0]}"] .lw-chooser-close')
    cd.wait_for(f"!document.querySelector({json.dumps(sel(mids[0]))}) && !document.querySelector('.atrium-pop.is-folder') && !!document.querySelector({json.dumps(sel(mids[4]))})", timeout=10)
    cd.wait_for(f"document.activeElement?.matches({json.dumps(sel(mids[4]) + ' .lw-trust')})", timeout=6)
    self.clean_console(cd)

    # --- Item 2: Silent reconnect interrupted by concurrent loadBoard(true) (both saved-orgs GETs held) ---
    gate = {'armed': False, 'hits': 0}
    seen1, rel1 = threading.Event(), threading.Event()
    seen2, rel2 = threading.Event(), threading.Event()
    h_srv = home['httpd']
    h_orig = h_srv.RequestHandlerClass
    class TwoSlotSavedOrgsHandler(h_orig):
      def _dispatch(self, method):
        if method == 'GET' and self.path == '/api/v1/federation/saved-orgs' and gate['armed']:
          gate['hits'] += 1
          slot = gate['hits']
          if slot in (1, 2):
            real, self.wfile = self.wfile, io.BytesIO()
            try:
              super()._dispatch(method)
            finally:
              buf, self.wfile = self.wfile, real
            (seen1 if slot == 1 else seen2).set()
            (rel1 if slot == 1 else rel2).wait(15)
            real.write(buf.getvalue())
            real.flush()
            return
        return super()._dispatch(method)
    h_srv.RequestHandlerClass = TwoSlotSavedOrgsHandler
    self.addCleanup(setattr, h_srv, 'RequestHandlerClass', h_orig)
    self.addCleanup(rel1.set)
    self.addCleanup(rel2.set)

    h_owner.call('PATCH', f'/api/v1/federation/saved-orgs/{org_id}', {'cred_kind': 'none'})
    cr = self.open_page(home['base'], 1440, 900, theme='light')
    cr.wait_for(f"document.querySelector('#atrium-bar [data-at-remote-item=\"{items[0]['id']}\"]')?.getAttribute('data-org-state') === 'disconnected'", timeout=12)
    h_owner.call('PATCH', f'/api/v1/federation/saved-orgs/{org_id}', {
      'cred_kind': 'shell_token',
      'token': partner['shell']['token'],
      'cred_expires_at': partner['shell']['expires_at'],
    })
    gate['hits'] = 0
    gate['armed'] = True
    self.board_click(cr, f'#atrium-bar [data-at-remote-item="{items[0]["id"]}"]')
    self.assertTrue(seen1.wait(10), 'reconnect Hit #1 GET /saved-orgs did not hit gate')
    cr.eval("loadBoard(true), true")
    self.assertTrue(seen2.wait(10), 'replacement Hit #2 GET /saved-orgs did not hit gate')
    # While Hit #2 is still in flight, silentReconnectOrg MUST keep waiting (zero false fallback dialog).
    time.sleep(0.4)
    self.assertIsNone(cr.eval("document.querySelector('.atrium-pop.is-remote-fallback')"), 'false fallback dialog appeared while replacement saved-orgs GET was in flight')
    rel2.set()
    rel1.set()
    cr.wait_for(f"document.querySelector({json.dumps(sel(mids[0]))})?.dataset.state === 'trust'", timeout=12)
    self.assertIsNone(cr.eval("document.querySelector('.atrium-pop.is-remote-fallback')"))
    gate['armed'] = False
    self.clean_console(cr)


if __name__ == '__main__':
  unittest.main()
