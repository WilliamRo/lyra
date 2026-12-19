"""Chrome E2E tests for Task #321 Batch B1: unified switch-style Senate & Guests
navigation, Joined orgs 7-state card & collapsible Join form redesign, and paginated
collapsible My guests admin UI with per-guest Trusted Lyra origin, Shell sessions
revocation, read-only env footer, and openMyGuest() bridge.
"""

import json
import os
from pathlib import Path
import re
import secrets
import shutil
import ssl
import sys
import tempfile
import time
import unittest

TESTS = Path(__file__).resolve().parent
SERVER = TESTS.parent
for _p in (str(SERVER), str(TESTS), str(TESTS / 'js')):
  if _p not in sys.path:
    sys.path.insert(0, _p)

from cdp import CHROME_REQUIRED, Chrome, find_chrome  # noqa: E402
from qa_board import PASSWORD, QAProxy, SeededBoard  # noqa: E402
import test_board_e2e as board_e2e  # noqa: E402
import test_task310_b2_e2e as b2_e2e  # noqa: E402


def _relative_luminance(rgb):
  def chan(v):
    c = v / 255.0
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4

  return 0.2126 * chan(rgb[0]) + 0.7152 * chan(rgb[1]) + 0.0722 * chan(rgb[2])


def _contrast_ratio(fg, bg):
  l1, l2 = _relative_luminance(fg), _relative_luminance(bg)
  hi, lo = max(l1, l2), min(l1, l2)
  return (hi + 0.05) / (lo + 0.05)


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task321BatchB1E2E(unittest.TestCase):
  board_click = board_e2e.WiredBoardTests.board_click
  board_key = staticmethod(board_e2e.WiredBoardTests.board_key)
  board_signin = board_e2e.WiredBoardTests.board_signin

  @classmethod
  def setUpClass(cls):
    if not find_chrome():
      raise RuntimeError(CHROME_REQUIRED)

  def _browser(self, width, height, theme, path='/'):
    chrome = Chrome().open_page(width, height, mobile=width < 960)
    self.addCleanup(chrome.close)
    chrome.send('Emulation.setEmulatedMedia', {'features': [{'name': 'prefers-color-scheme', 'value': theme}]})
    chrome.navigate(path)
    chrome.wait_for("!document.querySelector('#login').hidden && document.activeElement.matches('#login-form input')", timeout=10)
    return chrome

  def _clean_console(self, chrome, extra_ignore=()):
    errs = [
      e for e in chrome.console_problems()
      if not board_e2e.expected_login_401(e) and not any(tok in e for tok in extra_ignore)
    ]
    self.assertEqual(errs, [], errs)

  def test_unified_switch_nav_keyboard_ctrl_k_contrast_and_phone_targets(self):
    board = SeededBoard()
    self.addCleanup(board.close)
    board.seed()
    proxy = QAProxy(board, browser_auth=True)
    self.addCleanup(proxy.close)

    for width, height, theme in ((1440, 900, 'light'), (1440, 900, 'dark'), (390, 844, 'light'), (390, 844, 'dark')):
      with self.subTest(width=width, theme=theme):
        c = self._browser(width, height, theme, proxy.base + '/')
        self.board_signin(c, 'owner', guest=False)

        self.board_click(c, '[data-tab="senate"]')
        c.wait_for("!!window.LyraSenate && document.querySelectorAll('#gov-nav .gov-link').length >= 7", timeout=10)

        nav_info = c.eval("""(() => {
          const parseRgb = (str) => {
            const m = String(str).match(/rgba?\\((\\d+),\\s*(\\d+),\\s*(\\d+)(?:,\\s*([0-9.]+))?\\)/i);
            return m ? [+m[1], +m[2], +m[3], m[4] == null ? 1 : +m[4]] : null;
          };
          const blend = (fg, bg) => {
            const a = fg[3];
            return [fg[0] * a + bg[0] * (1 - a), fg[1] * a + bg[1] * (1 - a), fg[2] * a + bg[2] * (1 - a)];
          };
          const bgRgb = parseRgb(getComputedStyle(document.body).backgroundColor) || [255, 255, 255, 1];
          const links = [...document.querySelectorAll('#gov-nav .gov-link')];
          const groups = [...document.querySelectorAll('#gov-nav .gov-nav-group')];
          const visiblePanels = [...document.querySelectorAll('#senate-governance > .gov-body > section.admin-section')]
            .filter(s => !s.hidden).map(s => s.querySelector('h2')?.id || s.id);
          const navRect = document.getElementById('gov-nav').getBoundingClientRect();
          const grpCs = getComputedStyle(groups[0]);
          const fgRgb = blend(parseRgb(grpCs.color), bgRgb);
          return {
            hasTablist: document.getElementById('gov-nav-list')?.getAttribute('role') === 'tablist',
            ariaCurrentCount: document.querySelectorAll('#gov-nav [aria-current]').length,
            selectedIds: links.filter(l => l.getAttribute('aria-selected') === 'true').map(l => l.dataset.section),
            visiblePanels,
            captions: groups.map(g => g.textContent.trim()),
            captionsVisible: groups.every(g => getComputedStyle(g).display !== 'none'),
            fgRgb: fgRgb.slice(0, 3),
            bgRgb: bgRgb.slice(0, 3),
            heights: links.map(l => Math.round(l.getBoundingClientRect().height)),
            navRect: { left: navRect.left, right: navRect.right },
            overflow: document.documentElement.scrollWidth - window.innerWidth,
            paneOverflow: document.getElementById('pane-senate').scrollWidth - document.getElementById('pane-senate').clientWidth,
          };
        })()""")
        # Task #323: one stacked page under an N3 scroll-spy rail (no tablist, no hidden panels).
        self.assertFalse(nav_info['hasTablist'], nav_info)
        self.assertEqual(nav_info['ariaCurrentCount'], 1)
        self.assertEqual(nav_info['selectedIds'], [])
        self.assertGreaterEqual(len(nav_info['visiblePanels']), 7)
        self.assertEqual(nav_info['visiblePanels'][0], 'senate-title')
        self.assertEqual(c.eval("document.querySelector('#gov-nav .gov-link[aria-current]').dataset.section"), 'senate-title')
        self.assertEqual(nav_info['captions'], ['Agent', 'Knowledge', 'Infrastructure', 'Spend', 'Rules'])
        self.assertTrue(nav_info['captionsVisible'], 'Group captions stay visible on both desktop and mobile')
        self.assertGreaterEqual(_contrast_ratio(nav_info['fgRgb'], nav_info['bgRgb']), 4.5, nav_info)
        self.assertLessEqual(nav_info['overflow'], 1)
        self.assertLessEqual(nav_info['paneOverflow'], 1)
        if width < 960:
          self.assertTrue(all(h >= 34 for h in nav_info['heights']), nav_info['heights'])

        # Keyboard on #gov-nav: the arrows step focus along the links, Enter follows one (scroll-spy marks it).
        cur = "document.querySelector('#gov-nav .gov-link[aria-current]')?.dataset.section"
        c.eval("document.querySelector('#gov-nav .gov-link[aria-current]').focus()")
        self.board_key(c, 'ArrowDown', 40)
        c.wait_for("document.activeElement?.dataset?.section === 'control-title'", timeout=4)
        self.board_key(c, 'Enter', 13)
        c.wait_for(f"{cur} === 'control-title'", timeout=6)
        self.board_key(c, 'End', 35)
        c.wait_for("document.activeElement?.dataset?.section === 'policy-hooks-title'", timeout=4)
        self.board_key(c, 'Enter', 13)
        c.wait_for(f"{cur} === 'policy-hooks-title'", timeout=6)
        self.board_key(c, 'Home', 36)
        c.wait_for("document.activeElement?.dataset?.section === 'senate-title'", timeout=4)
        self.board_key(c, 'Enter', 13)
        c.wait_for(f"{cur} === 'senate-title'", timeout=6)
        self.assertEqual(c.eval("[...document.querySelectorAll('#senate-governance > .gov-body > section.admin-section')].filter(s => s.hidden).length"), 0)

        # Ctrl+K /storage scrolls straight to Storage.
        self.board_click(c, '#qs-open')
        c.wait_for("document.getElementById('qs-dialog')?.open && !document.getElementById('qs-input')?.disabled", timeout=4)
        c.eval("(() => { const i = document.getElementById('qs-input'); i.value = '/storage'; i.dispatchEvent(new Event('input', {bubbles: true})); })()")
        c.wait_for("document.querySelectorAll('#qs-list .qs-item').length === 1", timeout=4)
        self.board_key(c, 'Enter', 13)
        c.wait_for(f"{cur} === 'storage-title'", timeout=6)

        # Guests: the same .gov-nav/.gov-link rail, no tabs; My guests and Joined orgs both stay in the flow.
        self.board_click(c, '[data-tab="guests"]')
        c.wait_for("!!document.querySelector('#guests-nav .gov-link')", timeout=8)
        gnav = c.eval("""(() => {
          const links = [...document.querySelectorAll('#guests-nav .gov-link')];
          return {
            legacyTabs: document.querySelectorAll('.guests-nav-tab').length,
            hasTablist: document.querySelector('#guests-nav .gov-nav-list')?.getAttribute('role') === 'tablist',
            labels: links.map(l => l.textContent.trim()),
            selected: links.map(l => l.getAttribute('aria-selected')),
            hidden: [document.getElementById('guest-admin-content').hidden, document.getElementById('guest-joined-orgs').hidden],
            heights: links.map(l => Math.round(l.getBoundingClientRect().height)),
          };
        })()""")
        self.assertEqual(gnav['legacyTabs'], 0)
        self.assertFalse(gnav['hasTablist'])
        self.assertEqual(gnav['labels'], ['My guests', 'Joined orgs'])
        self.assertEqual(gnav['selected'], [None, None])
        self.assertEqual(gnav['hidden'], [False, False])
        if width < 960:
          self.assertTrue(all(h >= 34 for h in gnav['heights']), gnav['heights'])

        # After a sign-in from the login screen the Joined orgs link reloads once, then lands on Joined orgs.
        gcur = "document.querySelector('#guests-nav .gov-link[aria-current]')?.dataset.guestsTab"
        self.board_click(c, '#guests-tab-orgs')
        c.wait_for(f"!!document.querySelector('#fed-join-form') && {gcur} === 'orgs'", timeout=12)
        self.board_click(c, '#guests-tab-mine')
        c.wait_for(f"{gcur} === 'mine' && !document.getElementById('guest-admin-content').hidden", timeout=8)
        c.eval("document.querySelector('#guests-tab-mine').focus()")
        self.board_key(c, 'ArrowRight', 39)
        c.wait_for("document.activeElement?.id === 'guests-tab-orgs'", timeout=4)
        self.board_key(c, 'Enter', 13)
        c.wait_for(f"{gcur} === 'orgs' && document.activeElement?.id === 'guests-tab-orgs'", timeout=8)
        self.board_key(c, 'ArrowLeft', 37)
        c.wait_for("document.activeElement?.id === 'guests-tab-mine'", timeout=4)

        if width == 1440 and theme == 'light':
          # 1024x450: End then Enter, and repeated goToSection, keep the focused link or heading onscreen.
          c.send('Emulation.setDeviceMetricsOverride', {'width': 1024, 'height': 450, 'deviceScaleFactor': 1, 'mobile': False})
          self.board_click(c, '[data-tab="senate"]')
          c.wait_for("currentTab() === 'senate' && !!document.querySelector('#gov-nav .gov-link[aria-current]')", timeout=6)
          c.eval("document.querySelector('#gov-nav .gov-link[aria-current]').focus()")
          self.board_key(c, 'End', 35)
          c.wait_for("document.activeElement?.dataset?.section === 'policy-hooks-title'", timeout=6)
          self.board_key(c, 'Enter', 13)
          c.wait_for(f"{cur} === 'policy-hooks-title'", timeout=6)
          c.wait_for("(() => { const r = document.activeElement.getBoundingClientRect(); return r.top >= 0 && r.bottom <= innerHeight + 1; })()", timeout=4)
          c.eval("(() => { const p = document.getElementById('pane-senate'); if (p) p.scrollTop = 260; window.LyraSenate.goToSection('senate-title'); window.LyraSenate.goToSection('senate-title'); })()")
          c.wait_for("document.activeElement?.id === 'senate-title' && (() => { const r = document.activeElement.getBoundingClientRect();"
                     " return r.top >= 0 && r.bottom <= innerHeight + 1; })()", timeout=6)
          c.send('Emulation.setDeviceMetricsOverride', {'width': 1440, 'height': 900, 'deviceScaleFactor': 1, 'mobile': False})

          # Re-admit selects Invites (invite-title) before showing #invite-code.
          rev_inv = board.owner.call('POST', '/api/v1/admin/invites', {'display_name': 'Rev Bot', 'handle': 'rev-bot'})
          rev_client = type(board.owner)(board.base)
          rev_j = rev_client.call('POST', '/api/v1/join', {
            'invite_code': rev_inv['code'], 'client_key': 'rev-321-bot-key-0123456', 'handle': 'rev-bot',
            'host': 'qa-box', 'provider': 'claude', 'runtime': 'claude-code', 'connector': 'lyra-link',
            'address': 'claude://qa-box/rev-bot', 'modes': ['queue'],
          })
          rev_pid = rev_j['principal']['id']
          board.owner.call('POST', f'/api/v1/admin/principals/{rev_pid}/revoke', {})
          c.eval("schedule({ board: true })")
          c.wait_for("!!document.querySelector('#roster-groups [data-focus=\"revoked-disclosure\"]')", timeout=8)
          self.board_click(c, '#roster-groups [data-focus="revoked-disclosure"]')
          c.wait_for(f"!!document.querySelector('#revoked-agents .agent[data-agent-id=\"{rev_pid}\"] .agent-main')", timeout=6)
          self.board_click(c, f'#revoked-agents .agent[data-agent-id="{rev_pid}"] .agent-main')
          c.wait_for(f"[...document.querySelectorAll('#revoked-agents .agent[data-agent-id=\"{rev_pid}\"] button')].some(b => b.textContent.trim() === 'Re-admit')", timeout=6)
          c.eval(f"[...document.querySelectorAll('#revoked-agents .agent[data-agent-id=\"{rev_pid}\"] button')].find(b => b.textContent.trim() === 'Re-admit').click()")
          c.wait_for("currentTab() === 'senate' && !document.getElementById('invite-title')?.closest('section')?.hidden && !document.getElementById('invite-code')?.hidden", timeout=8)
          self.assertGreater(c.eval("document.getElementById('invite-code').getBoundingClientRect().height"), 20)

        self._clean_console(c)

  def test_my_guests_pagination_collapsible_rows_per_guest_origin_and_shell_sessions(self):
    board = SeededBoard()
    self.addCleanup(board.close)
    board.seed()
    owner = board.owner
    board.app.settings.guest_trusted_origins = 'https://env-hub.example'
    board.app._env_origins = frozenset({'https://env-hub.example'})
    proj = owner.call('POST', '/api/v1/projects', {'name': 'Federation Docs'})['project']

    guest_ids = []
    for idx in range(1, 13):
      uname = f'guest{idx:02d}'
      inv = owner.call('POST', '/api/v1/admin/guests/invites', {
        'label': uname, 'project_ids': [proj['id']],
      })
      guest_client = type(owner)(board.base)
      gsign = guest_client.call('POST', '/api/v1/auth/guest/signup', {
        'code': inv['code'], 'username': uname, 'password': PASSWORD,
      })
      gid = gsign['user']['principal_id']
      guest_ids.append((gid, uname))
      if idx == 12:
        owner.call('PATCH', f'/api/v1/admin/guests/{gid}', {
          'trusted_origin': 'https://partner-a.example', 'can_message_agents': True,
        })
        guest_client.call('POST', '/api/v1/auth/guest/shell-login', {
          'username': uname, 'password': PASSWORD, 'remember': True,
        }, headers={'Origin': 'https://partner-a.example'})

    for idx in range(1, 4):
      uname = f'dis{idx:02d}'
      inv = owner.call('POST', '/api/v1/admin/guests/invites', {'label': uname})
      guest_client = type(owner)(board.base)
      gsign = guest_client.call('POST', '/api/v1/auth/guest/signup', {
        'code': inv['code'], 'username': uname, 'password': PASSWORD,
      })
      owner.call('DELETE', f"/api/v1/admin/guests/{gsign['user']['principal_id']}")

    for idx in range(1, 3):
      owner.call('POST', '/api/v1/admin/guests/invites', {'label': f'Pending {idx}', 'project_ids': [proj['id']]})

    proxy = QAProxy(board, browser_auth=True)
    self.addCleanup(proxy.close)
    page1_gid = guest_ids[-1][0]
    page2_gid = guest_ids[0][0]

    for width, height, theme in ((1440, 900, 'light'), (390, 844, 'dark')):
      with self.subTest(width=width, theme=theme):
        c = self._browser(width, height, theme, proxy.base + '/')
        self.board_signin(c, 'owner', guest=False)
        c.eval("""(() => {
          const orig = window.fetch;
          window.__guestApiUrls = [];
          window.fetch = (input, init) => {
            const url = typeof input === 'string' ? input : (input?.url || '');
            if (url.includes('/api/v1/admin/guests')) window.__guestApiUrls.push(url);
            return orig(input, init);
          };
        })()""")
        self.board_click(c, '[data-tab="guests"]')
        c.wait_for("document.querySelectorAll('#guest-admin-content .guest-card').length === 10", timeout=10)

        # Page 1 overview, no blank status= param, no eager detail fetches, <= 48px collapsed rows with zero nested buttons.
        overview = c.eval("""(() => ({
          title: document.querySelector('#guest-admin-content .pane-title')?.textContent,
          pill: document.querySelector('#guest-admin-content .guest-active-pill')?.textContent,
          inviteHidden: !!document.querySelector('#guest-invite-panel')?.hidden,
          openLabel: document.querySelector('.guest-open-disclosure')?.textContent.trim(),
          segTexts: [...document.querySelectorAll('.guest-status-seg .seg-btn')].map(b => b.textContent.trim()),
          cardCount: document.querySelectorAll('.guest-list .guest-card').length,
          pagerText: document.querySelector('.guest-accounts-pager')?.textContent.trim() || '',
          envText: document.querySelector('.guest-env-origins')?.textContent || '',
          hasOrgOriginForm: !!document.querySelector('.guest-origin-form'),
          nestedButtons: document.querySelectorAll('.guest-row-toggle button').length,
          rowHeights: [...document.querySelectorAll('.guest-row-toggle')].map(b => Math.round(b.getBoundingClientRect().height)),
          urls: window.__guestApiUrls.slice(),
          overflow: document.documentElement.scrollWidth - window.innerWidth,
        }))()""")
        self.assertEqual(overview['title'], 'My guests')
        self.assertEqual(overview['pill'], '12 active')
        self.assertTrue(overview['inviteHidden'])
        self.assertEqual(overview['openLabel'], 'Open invites(2)')
        self.assertEqual(overview['segTexts'], ['Active (12)', 'Disabled (3)'])
        self.assertEqual(overview['cardCount'], 10)
        self.assertIn('1/2', overview['pagerText'])
        self.assertIn('https://env-hub.example', overview['envText'])
        self.assertFalse(overview['hasOrgOriginForm'])
        self.assertEqual(overview['nestedButtons'], 0)
        self.assertTrue(all(h >= 48 for h in overview['rowHeights']), overview['rowHeights'])
        self.assertTrue(any('status=active' in u for u in overview['urls']), overview['urls'])
        self.assertFalse(any('status=&' in u or u.endswith('status=') for u in overview['urls']), overview['urls'])
        self.assertFalse(any(re.search(r'/api/v1/admin/guests/\d+(?:\?|$)', u) for u in overview['urls']), overview['urls'])
        self.assertLessEqual(overview['overflow'], 1)

        if width == 1440:
          # Invite Cancel clears label and project grants; flush .guest-invite matches .guest-card width.
          self.board_click(c, '.guest-invite-toggle')
          c.wait_for("!document.querySelector('#guest-invite-panel')?.hidden", timeout=4)
          inv_width = c.eval("""(() => {
            const inv = document.querySelector('#guest-invite-panel');
            const card = document.querySelector('.guest-list .guest-card');
            inv.querySelector('input').value = 'Temp Invite Draft';
            const chk = inv.querySelector('.grant-picker input[type="checkbox"]');
            if (chk && !chk.checked) chk.click();
            return {
              invW: Math.round(inv.getBoundingClientRect().width),
              cardW: Math.round(card.getBoundingClientRect().width),
              checkedBefore: inv.querySelectorAll('.grant-picker input[type="checkbox"]:checked').length,
            };
          })()""")
          self.assertLessEqual(abs(inv_width['invW'] - inv_width['cardW']), 4, inv_width)
          self.assertGreater(inv_width['checkedBefore'], 0, inv_width)
          self.board_click(c, '#guest-invite-panel .guest-invite-actions button.quiet')
          c.wait_for("!!document.querySelector('#guest-invite-panel')?.hidden", timeout=4)
          self.board_click(c, '.guest-invite-toggle')
          c.wait_for("!document.querySelector('#guest-invite-panel')?.hidden", timeout=4)
          after_cancel = c.eval("""(() => {
            const inv = document.querySelector('#guest-invite-panel');
            return {
              val: inv.querySelector('input')?.value || '',
              checked: inv.querySelectorAll('.grant-picker input[type="checkbox"]:checked').length,
            };
          })()""")
          self.assertEqual(after_cancel, {'val': '', 'checked': 0})
          self.board_click(c, '#guest-invite-panel .guest-invite-actions button.quiet')
          c.wait_for("!!document.querySelector('#guest-invite-panel')?.hidden", timeout=4)

          # Open invites disclosure
          self.board_click(c, '.guest-open-disclosure')
          c.wait_for("document.querySelectorAll('#guest-open-invites-panel tbody tr').length === 2", timeout=4)

          # Expand first guest -> lazy detail fetch -> flush panel with card width + all 6 rows + enabled Shell sessions revoke BEFORE changing origin
          sel1 = f'[data-guest-id="{page1_gid}"]'
          self.board_click(c, sel1 + ' .guest-row-toggle')
          c.wait_for(f"!!document.querySelector('{sel1} .guest-panel .guest-origin-edit') && !!document.querySelector('{sel1} .guest-panel .guest-shell-revoke')", timeout=6)
          panel_info = c.eval(f"""(() => {{
            const card = document.querySelector('{sel1}');
            const p = card.querySelector('.guest-panel');
            return {{
              width: Math.round(p.getBoundingClientRect().width),
              cardWidth: Math.round(card.getBoundingClientRect().width),
              labels: [...p.querySelectorAll('.guest-panel-label')].map(n => n.textContent.trim()),
              shellText: p.querySelector('.guest-shell-val')?.textContent || '',
              footBtns: [...p.querySelectorAll('.guest-panel-foot button')].map(b => b.textContent.trim()),
            }};
          }})()""")
          self.assertLessEqual(abs(panel_info['width'] - panel_info['cardWidth']), 4, panel_info)
          self.assertEqual(panel_info['labels'], ['Access', 'Agents', 'Live widgets', 'Widget edits', 'API access', 'API live widgets',
                                            'API widget edits', 'Effective', 'Trusted Lyra origin', 'Shell sessions',
                                            'Sign-in code'])   # Task #365 rows, Task #366 widget-edit rows
          self.assertIn('1 active', panel_info['shellText'])
          self.assertEqual(panel_info['footBtns'], ['Message', 'Disable guest'])

          # Exercise enabled Sign out all BEFORE changing trusted_origin
          self.board_click(c, sel1 + ' .guest-shell-revoke')
          c.wait_for(f"document.querySelector('{sel1} .guest-shell-val')?.textContent === 'None active' && !!document.querySelector('{sel1} .guest-shell-revoke')?.disabled", timeout=6)
          active_tokens = board.app.db.one(
            "SELECT COUNT(*) AS n FROM web_sessions s JOIN users u ON u.id=s.user_id"
            " WHERE u.principal_id=? AND s.id_hash GLOB 'gs:*'",
            (page1_gid,),
          )['n']
          self.assertEqual(active_tokens, 0)

          # Reject invalid origin inline (hides Change button, shows friendly HTTPS error, no duplicate bad toast) -> save valid HTTPS origin
          self.board_click(c, sel1 + ' .guest-origin-edit')
          c.wait_for(f"!!document.querySelector('{sel1} .guest-origin-input')", timeout=4)
          edit_btn_state = c.eval(f"(() => {{ const b = document.querySelector('{sel1} .guest-origin-edit'); return {{ hidden: !!b?.hidden, disabled: !!b?.disabled }}; }})()")
          self.assertTrue(edit_btn_state['hidden'] and edit_btn_state['disabled'], edit_btn_state)
          c.eval(f"document.querySelector({json.dumps(sel1 + ' .guest-origin-input')}).value = 'http://insecure.example'")
          self.board_click(c, sel1 + ' .guest-origin-save')
          c.wait_for(f"(() => {{ const el = document.querySelector('{sel1} .guest-origin-inline .guest-inline-error'); return !!el && !el.hidden; }})()", timeout=6)
          orig_err = c.eval(f"document.querySelector('{sel1} .guest-origin-inline .guest-inline-error')?.textContent || ''")
          self.assertEqual(orig_err, 'Use an HTTPS origin, for example https://lyra.example')
          toasts_txt = c.eval("document.querySelector('#toasts')?.textContent || ''")
          self.assertNotIn('Use an HTTPS origin', toasts_txt)
          c.eval(f"document.querySelector({json.dumps(sel1 + ' .guest-origin-input')}).value = 'https://partner-b.example'")
          self.board_click(c, sel1 + ' .guest-origin-save')
          c.wait_for(f"document.querySelector('{sel1} .guest-origin-val')?.textContent.includes('https://partner-b.example')", timeout=6)

          # Dismissed token never re-displays after leaving and re-selecting My guests
          self.board_click(c, sel1 + ' .guest-token-rotate')
          c.wait_for("!!document.querySelector('#guest-admin-content .guest-token-reveal code')", timeout=6)
          self.board_click(c, '#guest-admin-content .guest-token-reveal button.quiet')
          c.wait_for("!document.querySelector('#guest-admin-content .guest-token-reveal')", timeout=5)
          self.board_click(c, '[data-tab="chats"]')
          c.wait_for("currentTab() === 'chats'", timeout=4)
          self.board_click(c, '[data-tab="guests"]')
          c.wait_for(f"!!document.querySelector('{sel1} .guest-panel .guest-token-rotate')", timeout=6)
          self.assertFalse(c.eval("!!document.querySelector('#guest-admin-content .guest-token-reveal')"))

          # Stale per-guest detail response held across collapse/reopen/save must not restore removed project grant;
          # unsaved grant drafts must survive opening/cancelling the inline origin editor.
          self.board_click(c, sel1 + ' .guest-row-toggle')
          c.wait_for(f"!!document.querySelector('{sel1} .guest-panel')?.hidden", timeout=4)
          c.eval(f"""(() => {{
            const origFetch = window.fetch;
            let holdFirst = true;
            window.__staleDetailHeld = false;
            window.__releaseStaleDetail = null;
            window.fetch = (input, init) => {{
              const url = typeof input === 'string' ? input : (input?.url || '');
              const method = (init?.method || 'GET').toUpperCase();
              if (holdFirst && method === 'GET' && url.endsWith('/api/v1/admin/guests/{page1_gid}')) {{
                holdFirst = false;
                window.__staleDetailHeld = true;
                return origFetch(input, init).then(res => res.text().then(txt => new Promise(resolve => {{
                  window.__releaseStaleDetail = () => {{
                    window.fetch = origFetch;
                    resolve(new Response(txt, {{ status: res.status, headers: {{ 'Content-Type': 'application/json' }} }}));
                  }};
                }})));
              }}
              return origFetch(input, init);
            }};
          }})()""")
          self.board_click(c, sel1 + ' .guest-row-toggle')
          c.wait_for("!!window.__releaseStaleDetail", timeout=6)
          self.board_click(c, sel1 + ' .guest-row-toggle')  # collapse while 1st GET is held
          c.wait_for(f"!!document.querySelector('{sel1} .guest-panel')?.hidden", timeout=4)
          self.board_click(c, sel1 + ' .guest-row-toggle')  # reopen -> 2nd GET settles cleanly
          c.wait_for(f"!!document.querySelector('{sel1} .guest-panel .guest-edit')", timeout=6)
          self.board_click(c, sel1 + ' .guest-edit')
          fed_chk = f"[...document.querySelectorAll('{sel1} .guest-access-editor .grant-project-check')].find(l => l.textContent.includes('Federation Docs'))?.querySelector('input')"
          c.wait_for(f"!!({fed_chk})", timeout=4)
          self.assertTrue(c.eval(f"({fed_chk}).checked"))
          c.eval(f"(() => {{ const chk = {fed_chk}; chk.checked = false; chk.dispatchEvent(new Event('change', {{bubbles: true}})); }})()")
          self.board_click(c, f"{sel1} .guest-access-editor button.primary")
          c.wait_for(f"!document.querySelector('{sel1} .guest-access-editor') && document.querySelector('{sel1} .guest-panel-row-access .guest-panel-val')?.textContent.includes('No access')", timeout=6)
          c.eval("window.__releaseStaleDetail()")
          time.sleep(0.2)
          self.board_click(c, sel1 + ' .guest-edit')
          c.wait_for(f"!!({fed_chk})", timeout=4)
          self.assertFalse(c.eval(f"({fed_chk}).checked"))
          # Unsaved draft preservation across origin edit open/cancel
          c.eval(f"(() => {{ const chk = {fed_chk}; chk.checked = true; chk.dispatchEvent(new Event('change', {{bubbles: true}})); }})()")
          self.board_click(c, sel1 + ' .guest-origin-edit')
          c.wait_for(f"!!document.querySelector('{sel1} .guest-origin-cancel')", timeout=4)
          self.board_click(c, sel1 + ' .guest-origin-cancel')
          c.wait_for(f"!document.querySelector('{sel1} .guest-origin-inline')", timeout=4)
          self.assertTrue(c.eval(f"({fed_chk}).checked"))
          self.board_click(c, f"{sel1} .guest-access-actions button.quiet")
          c.wait_for(f"!document.querySelector('{sel1} .guest-access-editor')", timeout=4)

          # Search >160 chars clamped; failed Disabled filter reverts to Active with error alert.
          c.eval("window.__guestApiUrls.length = 0")
          c.eval(f"(() => {{ const s = document.querySelector('.guest-search'); s.value = {'q' * 161!r}; s.dispatchEvent(new Event('input', {{bubbles: true}})); }})()")
          c.wait_for("document.querySelector('.guest-search')?.value.length === 160 && document.querySelectorAll('.guest-list .guest-card').length === 0", timeout=6)
          self.assertTrue(all(len(re.search(r'[?&]q=([^&]*)', u).group(1)) <= 160 for u in c.eval("window.__guestApiUrls") if 'q=' in u))
          c.eval("(() => { const s = document.querySelector('.guest-search'); s.value = ''; s.dispatchEvent(new Event('input', {bubbles: true})); })()")
          c.wait_for("document.querySelectorAll('.guest-list .guest-card').length === 10", timeout=6)

          c.eval("""(() => {
            const origFetch = window.fetch;
            let armed = true;
            window.fetch = (input, init) => {
              const url = typeof input === 'string' ? input : (input?.url || '');
              if (armed && url.includes('/api/v1/admin/guests') && url.includes('status=disabled')) {
                armed = false;
                window.fetch = origFetch;
                return Promise.resolve(new Response(JSON.stringify({ message: 'Mock filter failure' }), {
                  status: 500, headers: { 'Content-Type': 'application/json' },
                }));
              }
              return origFetch(input, init);
            };
          })()""")
          self.board_click(c, '[data-guest-status="disabled"]')
          c.wait_for("(() => { const el = document.querySelector('.guest-accounts .guest-filter-error'); return !!el && !el.hidden && el.textContent.includes('Mock filter failure'); })()", timeout=6)
          self.assertEqual(c.eval("document.querySelector('[data-guest-status=\"active\"]')?.getAttribute('aria-checked')"), 'true')
          self.assertEqual(c.eval("document.querySelector('[data-guest-status=\"disabled\"]')?.getAttribute('aria-checked')"), 'false')

          # Regression: failed search restores committed query + searchInput.value across refresh
          c.eval("(() => { const s = document.querySelector('.guest-search'); s.value = 'guest01'; s.dispatchEvent(new Event('input', {bubbles: true})); })()")
          c.wait_for(f"document.querySelectorAll('.guest-list .guest-card').length === 1 && !!document.querySelector('[data-guest-id=\"{page2_gid}\"]')", timeout=6)
          c.eval("""(() => {
            const origFetch = window.fetch;
            window.__origGuestSearchFetch = origFetch;
            let armed = true;
            window.fetch = (input, init) => {
              const url = typeof input === 'string' ? input : (input?.url || '');
              if (armed && url.includes('/api/v1/admin/guests') && url.includes('q=nobody')) {
                armed = false;
                return Promise.resolve(new Response(JSON.stringify({ message: 'Mock search failure' }), {
                  status: 500, headers: { 'Content-Type': 'application/json' },
                }));
              }
              return origFetch(input, init);
            };
            const s = document.querySelector('.guest-search');
            s.value = 'nobody';
            s.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true }));
          })()""")
          c.wait_for("(() => { const el = document.querySelector('.guest-accounts .guest-filter-error'); return !!el && !el.hidden && el.textContent.includes('Mock search failure'); })()", timeout=6)
          self.assertEqual(c.eval("document.querySelector('.guest-search')?.value"), 'guest01')
          self.assertTrue(c.eval(f"document.querySelectorAll('.guest-list .guest-card').length === 1 && !!document.querySelector('[data-guest-id=\"{page2_gid}\"]')"))
          c.eval("window.fetch = window.__origGuestSearchFetch; delete window.__origGuestSearchFetch; LyraGuestAdmin.refresh();")
          c.wait_for("(() => { const el = document.querySelector('.guest-accounts .guest-filter-error'); return !!el && el.hidden; })()", timeout=6)
          self.assertEqual(c.eval("document.querySelector('.guest-search')?.value"), 'guest01')
          self.assertTrue(c.eval(f"document.querySelectorAll('.guest-list .guest-card').length === 1 && !!document.querySelector('[data-guest-id=\"{page2_gid}\"]')"))
          c.eval("(() => { const s = document.querySelector('.guest-search'); s.value = ''; s.dispatchEvent(new Event('input', {bubbles: true})); })()")
          c.wait_for("document.querySelectorAll('.guest-list .guest-card').length === 10", timeout=6)

          # Regression: failed search while Disabled switch is pending atomically restores Active state
          c.eval("""(() => {
            const origFetch = window.fetch;
            window.__origGuestRaceFetch = origFetch;
            window.__disabledPending = false;
            window.__disabledSettled = false;
            window.__releaseDisabled = null;
            window.fetch = (input, init) => {
              const url = typeof input === 'string' ? input : (input?.url || '');
              if (url.includes('/api/v1/admin/guests') && url.includes('status=disabled') && !url.includes('q=failrace')) {
                window.__disabledPending = true;
                return new Promise((resolve) => {
                  window.__releaseDisabled = () => {
                    window.__releaseDisabled = null;
                    Promise.resolve(origFetch(input, init)).then((resp) => {
                      window.__disabledSettled = true;
                      resolve(resp);
                    });
                  };
                });
              }
              if (url.includes('/api/v1/admin/guests') && url.includes('q=failrace')) {
                return Promise.resolve(new Response(JSON.stringify({ message: 'Mock race search failure' }), {
                  status: 500, headers: { 'Content-Type': 'application/json' },
                }));
              }
              return origFetch(input, init);
            };
          })()""")
          self.board_click(c, '[data-guest-status="disabled"]')
          c.wait_for("document.querySelector('[data-guest-status=\"disabled\"]')?.getAttribute('aria-checked') === 'true' && window.__disabledPending === true", timeout=6)
          c.eval("""(() => {
            const s = document.querySelector('.guest-search');
            s.value = 'failrace';
            s.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true }));
          })()""")
          c.wait_for("(() => { const el = document.querySelector('.guest-accounts .guest-filter-error'); return !!el && !el.hidden && el.textContent.includes('Mock race search failure'); })()", timeout=6)
          self.assertEqual(c.eval("document.querySelector('[data-guest-status=\"active\"]')?.getAttribute('aria-checked')"), 'true')
          self.assertEqual(c.eval("document.querySelector('[data-guest-status=\"disabled\"]')?.getAttribute('aria-checked')"), 'false')
          self.assertEqual(c.eval("document.querySelector('.guest-search')?.value"), '')
          self.assertEqual(c.eval("document.querySelectorAll('.guest-list .guest-card:not(.is-disabled)').length"), 10)
          c.eval("if (window.__releaseDisabled) window.__releaseDisabled();")
          c.wait_for("window.__disabledSettled === true", timeout=6)
          self.assertEqual(c.eval("document.querySelector('[data-guest-status=\"active\"]')?.getAttribute('aria-checked')"), 'true')
          self.assertEqual(c.eval("document.querySelector('[data-guest-status=\"disabled\"]')?.getAttribute('aria-checked')"), 'false')
          self.assertEqual(c.eval("document.querySelectorAll('.guest-list .guest-card:not(.is-disabled)').length"), 10)
          c.eval("window.fetch = window.__origGuestRaceFetch; delete window.__origGuestRaceFetch; delete window.__releaseDisabled; delete window.__disabledPending; delete window.__disabledSettled;")

          # Search & Disabled filter
          c.eval("(() => { const s = document.querySelector('.guest-search'); s.value = 'guest01'; s.dispatchEvent(new Event('input', {bubbles: true})); })()")
          c.wait_for(f"document.querySelectorAll('.guest-list .guest-card').length === 1 && !!document.querySelector('[data-guest-id=\"{page2_gid}\"]')", timeout=6)
          c.eval("(() => { const s = document.querySelector('.guest-search'); s.value = ''; s.dispatchEvent(new Event('input', {bubbles: true})); })()")
          c.wait_for("document.querySelectorAll('.guest-list .guest-card').length === 10", timeout=6)

          # Switch to Disabled (3) and verify disabled panel shows only disabled date + Re-enable
          self.board_click(c, '[data-guest-status="disabled"]')
          c.wait_for("document.querySelectorAll('.guest-list .guest-card.is-disabled').length === 3", timeout=6)
          self.board_click(c, '.guest-list .guest-card.is-disabled .guest-row-toggle')
          c.wait_for("!!document.querySelector('.guest-list .guest-card.is-disabled .guest-enable')", timeout=6)
          self.assertEqual(
            c.eval("[...document.querySelectorAll('.guest-list .guest-card.is-disabled .guest-panel button')].map(b => b.textContent.trim())"),
            ['Re-enable'],
          )

          # openMyGuest(id) bridge: switch away to Chats, call openMyGuest(page2_gid) -> jumps back, switches to Active, finds page 2, expands & focuses
          self.board_click(c, '[data-tab="chats"]')
          c.wait_for("currentTab() === 'chats'", timeout=4)
          c.eval(f"openMyGuest({page2_gid}); true")
          c.wait_for(
            f"currentTab() === 'guests' && !!document.querySelector('#guest-panel-{page2_gid}:not([hidden])')"
            f" && document.querySelector('[data-guest-status=\"active\"]')?.getAttribute('aria-checked') === 'true'",
            timeout=8,
          )
          self.assertIn('2/2', c.eval("document.querySelector('.guest-accounts-pager')?.textContent || ''"))
          self.assertEqual(c.eval("document.activeElement?.id"), f'guest-panel-{page2_gid}')

          # Filtered disable updates header active pill immediately; 960px and 1024px panel keeps API metadata readable
          c.eval("(() => { const s = document.querySelector('.guest-search'); s.value = 'guest11'; s.dispatchEvent(new Event('input', {bubbles: true})); })()")
          c.wait_for("document.querySelectorAll('.guest-list .guest-card').length === 1", timeout=6)
          self.board_click(c, '.guest-list .guest-card .guest-row-toggle')
          c.wait_for("!!document.querySelector('.guest-list .guest-card .guest-panel .guest-disable')", timeout=6)
          c.eval("window.__origConfirm321 = window.confirm; window.confirm = () => true;")
          self.board_click(c, '.guest-list .guest-card .guest-disable')
          c.wait_for("document.querySelector('#guest-admin-content .guest-active-pill')?.textContent === '11 active'", timeout=6)
          owner.call('POST', f'/api/v1/admin/guests/{guest_ids[-2][0]}/enable', {})
          c.eval("window.confirm = window.__origConfirm321; const s = document.querySelector('.guest-search'); s.value = ''; s.dispatchEvent(new Event('input', {bubbles: true}));")
          c.wait_for("document.querySelectorAll('.guest-list .guest-card').length === 10", timeout=6)
          if c.eval(f"!!document.querySelector('{sel1} .guest-panel')?.hidden"):
            self.board_click(c, sel1 + ' .guest-row-toggle')
          c.wait_for(f"!document.querySelector('{sel1} .guest-panel')?.hidden && !!document.querySelector('{sel1} .guest-token-meta')", timeout=6)
          for rw, rh in ((960, 800), (1024, 768)):
            c.send('Emulation.setDeviceMetricsOverride', {'width': rw, 'height': rh, 'deviceScaleFactor': 1, 'mobile': False})
            meta_dim = c.eval(f"""(() => {{
              const m = document.querySelector('{sel1} .guest-token-meta');
              return {{
                hidden: !!m.closest('.guest-panel')?.hidden,
                width: Math.round(m.getBoundingClientRect().width),
                overflow: document.documentElement.scrollWidth - window.innerWidth,
              }};
            }})()""")
            self.assertFalse(meta_dim['hidden'], (rw, meta_dim))
            self.assertGreaterEqual(meta_dim['width'], 100, (rw, meta_dim))
            self.assertLessEqual(meta_dim['overflow'], 1, (rw, meta_dim))
          c.send('Emulation.setDeviceMetricsOverride', {'width': 1440, 'height': 900, 'deviceScaleFactor': 1, 'mobile': False})
        else:
          # Mobile 390px: expand 1 row -> verify full-width stacked controls >= 44px & zero horizontal overflow.
          sel1 = f'[data-guest-id="{page1_gid}"]'
          self.board_click(c, sel1 + ' .guest-row-toggle')
          c.wait_for(f"!!document.querySelector('{sel1} .guest-panel .guest-origin-edit')", timeout=6)
          mob = c.eval(f"""(() => {{
            const panel = document.querySelector('{sel1} .guest-panel');
            return {{
              overflow: document.documentElement.scrollWidth - window.innerWidth,
              btnHeights: [...panel.querySelectorAll('button')].map(b => Math.round(b.getBoundingClientRect().height)),
              segHeights: [...document.querySelectorAll('.guest-status-seg .seg-btn')].map(b => Math.round(b.getBoundingClientRect().height)),
              ctlJustify: [...panel.querySelectorAll('.guest-panel-ctl')].map(el => getComputedStyle(el).justifyContent),
              ctlLeftOffsets: [...panel.querySelectorAll('.guest-panel-ctl')].map(el => {{
                const child = [...el.children].find(ch => ch.getBoundingClientRect().width > 0);
                return child ? Math.round(child.getBoundingClientRect().left - el.getBoundingClientRect().left) : 0;
              }}),
            }};
          }})()""")
          self.assertLessEqual(mob['overflow'], 1, mob)
          self.assertTrue(all(h >= 44 for h in mob['btnHeights']), mob['btnHeights'])
          self.assertTrue(all(h >= 44 for h in mob['segHeights']), mob['segHeights'])
          self.assertTrue(mob['ctlJustify'] and all(j in ('flex-start', 'flow-start', 'start') for j in mob['ctlJustify']), mob['ctlJustify'])
          self.assertTrue(mob['ctlLeftOffsets'] and all(dx <= 2 for dx in mob['ctlLeftOffsets']), mob['ctlLeftOffsets'])

        self._clean_console(c, extra_ignore=('422', '500'))

  def test_joined_orgs_all_seven_states_inline_signin_rename_and_join_collapse(self):
    openssl_bin = b2_e2e._find_openssl()
    if not openssl_bin:
      self.skipTest('openssl binary not available')
    tmp = Path(tempfile.mkdtemp(prefix='lyra-321-fed-', dir=os.environ.get('LYRA_TEST_TMP') or None))
    self.addCleanup(lambda: shutil.rmtree(tmp, ignore_errors=True))
    cert, key = b2_e2e._make_san_cert(openssl_bin, tmp)
    ssl_ctx = ssl.create_default_context(cafile=str(cert))

    home_dir, ext_dir = tmp / 'home', tmp / 'ext'
    home_dir.mkdir()
    ext_dir.mkdir()
    start_tls = b2_e2e.Task310Batch2TwoServerHttpsE2E._start_tls_server
    stop_srv = b2_e2e.Task310Batch2TwoServerHttpsE2E._stop_server

    home = start_tls(self, home_dir, cert, key, extra_env={'LYRA_ORG_NAME': 'Home Cockpit'})
    ext = start_tls(self, ext_dir, cert, key, extra_env={'LYRA_ORG_NAME': 'Partner Live'})
    self.addCleanup(lambda: stop_srv(self, home))
    self.addCleanup(lambda: stop_srv(self, ext))

    h_owner = b2_e2e._HttpsClient(home['base'], ssl_ctx)
    h_owner.call('POST', '/api/v1/auth/login', {'username': 'owner', 'password': PASSWORD, 'remember': True})
    e_owner = b2_e2e._HttpsClient(ext['base'], ssl_ctx)
    e_owner.call('POST', '/api/v1/auth/login', {'username': 'owner', 'password': PASSWORD, 'remember': True})
    _, e_inv = e_owner.call('POST', '/api/v1/admin/invites', {'display_name': 'Bot', 'handle': 'bot'})
    e_agent = b2_e2e._HttpsClient(ext['base'], ssl_ctx)
    _, e_j = e_agent.call('POST', '/api/v1/join', {
      'invite_code': e_inv['code'], 'client_key': 'fed-321-bot-0123456', 'handle': 'bot',
      'host': 'ext-box', 'provider': 'claude', 'runtime': 'claude-code', 'connector': 'lyra-link',
      'address': 'claude://ext-box/bot', 'modes': ['queue'],
    })
    _, e_proj = e_owner.call('POST', '/api/v1/projects', {'name': 'Shared 321', 'pm_principal_id': e_j['principal']['id'], 'member_ids': [e_j['principal']['id']]})
    _, e_ginv = e_owner.call('POST', '/api/v1/admin/guests/invites', {'label': 'Fed Guest', 'project_ids': [e_proj['project']['id']]})
    e_guest = b2_e2e._HttpsClient(ext['base'], ssl_ctx)
    _, e_gsign = e_guest.call('POST', '/api/v1/auth/guest/signup', {'code': e_ginv['code'], 'username': 'fedguest', 'password': PASSWORD})
    ext_pid = e_gsign['user']['principal_id']
    e_owner.call('PATCH', f'/api/v1/admin/guests/{ext_pid}', {'trusted_origin': home['base']})

    c = Chrome(ignore_cert_errors=True).open_page(1440, 900, mobile=False)
    self.addCleanup(c.close)
    c.navigate(home['base'] + '/')
    c.wait_for("!document.querySelector('#login').hidden && document.activeElement.matches('#login-form input')", timeout=10)
    c.eval("document.querySelector('#login-user').value='owner';document.querySelector('#login-pass').value=" + json.dumps(PASSWORD))
    self.board_click(c, '#login-submit')
    c.wait_for("document.body?.dataset?.role === 'owner' && !document.querySelector('#main')?.hidden", timeout=10)

    self.board_click(c, '[data-tab="guests"]')
    c.wait_for("!!document.querySelector('#guests-tab-orgs')", timeout=6)
    self.board_click(c, '#guests-tab-orgs')
    c.wait_for("!!document.querySelector('#fed-join-form')", timeout=10)

    # At 0 orgs: Join form expanded, exact label/order, 17px checkboxes, unified copy.
    join_meta = c.eval("""(() => {
      const f = document.querySelector('#fed-join-form');
      return {
        open: !document.querySelector('#fed-join-sec').hidden,
        addHidden: !!document.querySelector('.fed-toggle-join-btn')?.hidden,
        fields: [...f.querySelectorAll('.fed-form-grid input')].map(i => i.name),
        checks: [...f.querySelectorAll('label.check')].map(l => ({
          text: l.textContent.trim(),
          w: Math.round(l.querySelector('input').getBoundingClientRect().width),
          h: Math.round(l.querySelector('input').getBoundingClientRect().height),
        })),
        hint: f.querySelector('.fed-hint')?.textContent.trim(),
      };
    })()""")
    self.assertTrue(join_meta['open'])
    self.assertTrue(join_meta['addHidden'])
    self.assertEqual(join_meta['fields'], ['server_url', 'username', 'password', 'memo_name'])
    self.assertEqual([x['text'] for x in join_meta['checks']], ['Stay signed in for 90 days', 'Save quick sign-in on this server'])
    self.assertTrue(all(x['w'] >= 17 and x['h'] >= 17 for x in join_meta['checks']), join_meta['checks'])
    self.assertEqual(join_meta['hint'], 'Stores an encrypted, revocable session token, never your password.')

    # Join Partner Live -> Join form collapses behind "+ Join an org"; card has SVG pencil button, single primary CTA, Connected pill.
    c.eval(f"""(() => {{
      const f = document.querySelector('#fed-join-form');
      f.querySelector('input[name="server_url"]').value = {json.dumps(ext['base'])};
      f.querySelector('input[name="username"]').value = 'fedguest';
      f.querySelector('input[name="password"]').value = {json.dumps(PASSWORD)};
    }})()""")
    self.board_click(c, '#fed-join-form button[type="submit"]')
    c.wait_for("document.querySelector('.fed-org-card .fed-org-status')?.textContent === 'Connected'", timeout=12)
    after_join = c.eval("""(() => ({
      joinHidden: !!document.querySelector('#fed-join-sec')?.hidden,
      toggleBtn: document.querySelector('.fed-toggle-join-btn')?.textContent.trim(),
      hasSvgPencil: !!document.querySelector('.fed-org-card .fed-edit-memo-btn svg'),
      primaries: document.querySelectorAll('.fed-org-card button.primary').length,
      hasQuietRemove: !!document.querySelector('.fed-org-card .fed-remove-org-btn.quiet'),
    }))()""")
    self.assertTrue(after_join['joinHidden'])
    self.assertEqual(after_join['toggleBtn'], '+ Join an org')
    self.assertTrue(after_join['hasSvgPencil'])
    self.assertLessEqual(after_join['primaries'], 1)
    self.assertTrue(after_join['hasQuietRemove'])

    # Toggle Join form open with "+ Join an org", type a password, and Cancel clears password draft cleanly
    self.board_click(c, '.fed-toggle-join-btn')
    c.wait_for("!document.querySelector('#fed-join-sec').hidden", timeout=4)
    c.eval("(() => { const p = document.querySelector('#fed-join-form input[name=\"password\"]'); p.value = 'draft-join-secret'; })()")
    self.board_click(c, '#fed-join-form .fed-join-cancel-btn')
    c.wait_for("document.querySelector('#fed-join-sec').hidden", timeout=4)
    self.board_click(c, '.fed-toggle-join-btn')
    c.wait_for("!document.querySelector('#fed-join-sec').hidden", timeout=4)
    self.assertEqual(c.eval("document.querySelector('#fed-join-form input[name=\"password\"]').value"), '')
    c.eval("document.querySelector('#fed-join-form input[name=\"server_url\"]').focus()")
    self.board_key(c, 'Escape', 27)
    c.wait_for("document.querySelector('#fed-join-sec').hidden", timeout=4)

    # Sign out -> Signed out card (single "Sign in" primary CTA) -> wrong password keeps inline form open + clears/refocuses password -> Esc cancels.
    self.board_click(c, '.fed-org-card .fed-signout-org-btn')
    c.wait_for("document.querySelector('.fed-org-card .fed-org-status')?.textContent === 'Signed out'", timeout=8)
    self.assertEqual(c.eval("document.querySelectorAll('.fed-org-card button.primary').length"), 1)
    self.board_click(c, '.fed-org-card .fed-signin-org-btn')
    c.wait_for("!!document.querySelector('.fed-org-card .fed-org-inline-form input[type=\"password\"]')", timeout=4)
    c.eval("document.querySelector('.fed-org-card .fed-pass-input').value = 'wrong-password'")
    self.board_click(c, '.fed-org-card .fed-inline-submit')
    c.wait_for("(() => { const e = document.querySelector('.fed-org-card .fed-inline-error'); const p = document.querySelector('.fed-org-card .fed-pass-input'); return !!e && !e.hidden && !!p && document.activeElement === p; })()", timeout=8)
    self.assertEqual(c.eval("document.querySelector('.fed-org-card .fed-pass-input').value"), '')
    self.board_key(c, 'Escape', 27)
    c.wait_for("!document.querySelector('.fed-org-card .fed-org-inline-form')", timeout=4)

    # Seed additional saved_guest_orgs rows directly in DB to verify remaining card states:
    # Connecting..., Expiring warning, Sign in again (locked), Unreachable, Not supported, Access revoked, Cleanup failed.
    now = int(time.time())
    with home['app'].db.tx() as db:
      for memo, url, uname, kind, box, exp in (
        ('Expiring Studio', 'https://expiring.example', 'expg', 'none', None, now + 2 * 86400),
        ('Locked Lab', 'https://locked.example', 'lockg', 'shell_token', 'invalid-locked-box', now + 30 * 86400),
        ('Connecting Org', 'https://connecting.example', 'conng', 'none', None, None),
        ('Offline Host', 'https://offline.example', 'offg', 'none', None, None),
        ('Legacy Host', 'https://legacy.example', 'legg', 'none', None, None),
      ):
        db.execute(
          'INSERT INTO saved_guest_orgs (memo_name, server_url, username, cred_kind, cred_box, cred_expires_at, created_at, updated_at)'
          ' VALUES (?, ?, ?, ?, ?, ?, ?, ?)',
          (memo, url, uname, kind, box, exp, now, now),
        )

    c.eval("LyraFederation.renderJoinedOrgs()")
    c.wait_for("document.querySelectorAll('.fed-org-card').length === 6", timeout=8)
    locked_info = c.eval("""(() => {
      const card = [...document.querySelectorAll('.fed-org-card')].find(x => x.textContent.includes('Locked Lab'));
      return {
        status: card?.querySelector('.fed-org-status')?.textContent.trim(),
        formOpen: !!card?.querySelector('.fed-org-inline-form'),
        primaries: card?.querySelectorAll('button.primary').length,
      };
    })()""")
    self.assertEqual(locked_info['status'], 'Sign in again')
    self.assertTrue(locked_info['formOpen'])
    self.assertLessEqual(locked_info['primaries'], 1)

    # Probe Locked Lab 401, Expiring warning, Connecting..., Unreachable, and Not supported via Worker intercept on { type: 'init', orgOrigin }.
    c.eval("""(() => {
      const origWorker = window.Worker;
      window.Worker = function (url, opts) {
        const w = new origWorker(url, opts);
        const origPost = w.postMessage.bind(w);
        let workerOrigin = '';
        const reply = (payload, delay = 10) => setTimeout(() => {
          const ev = new MessageEvent('message', { data: payload });
          if (typeof w.onmessage === 'function') w.onmessage(ev);
          else w.dispatchEvent(ev);
        }, delay);
        w.postMessage = (msg, xfer) => {
          if (msg && msg.type === 'init') {
            workerOrigin = String(msg.orgOrigin || '');
            if (workerOrigin.endsWith('.example')) {
              reply({ id: msg.id, ok: true });
              return;
            }
          }
          if (workerOrigin.includes('expiring.example')) {
            if (msg.type === 'login') {
              reply({
                id: msg.id, ok: true, status: 200,
                data: {
                  token: 'exp-tok',
                  expires_at: Math.floor(Date.now() / 1000) + 2 * 86400 - 120,
                  user: { id: 91, name: 'Exp', handle: 'expg' },
                  org_name: 'Expiring Studio',
                  capabilities: {},
                },
              });
              return;
            }
            if (msg.type === 'request') {
              const p = String(msg.path || '');
              if (p.includes('/api/v1/me')) {
                reply({ id: msg.id, ok: true, status: 200, data: { user: { id: 91, name: 'Exp', handle: 'expg' }, org_name: 'Expiring Studio', capabilities: {} } });
                return;
              }
              if (p.includes('/api/v1/conversations')) {
                reply({ id: msg.id, ok: true, status: 200, data: { conversations: [] } });
                return;
              }
              if (p.includes('/api/v1/projects')) {
                reply({ id: msg.id, ok: true, status: 200, data: { projects: [] } });
                return;
              }
            }
            if (msg.type === 'set_token' || msg.type === 'logout' || msg.type === 'clear_token') {
              reply({ id: msg.id, ok: true, status: 200, data: {} });
              return;
            }
            return;
          }
          if (msg && msg.type === 'login' && workerOrigin.includes('locked.example')) {
            if (msg.password === 'correct-after-relogin') {
              reply({
                id: msg.id, ok: true, status: 200,
                data: {
                  token: 'lygs_mock_locked_relogin_token',
                  expires_at: Math.floor(Date.now() / 1000) + 30 * 86400,
                  user: { id: 92, name: 'Lock User', handle: 'lockg' },
                  org_name: 'Locked Lab',
                  capabilities: {},
                },
              }, 10);
              return;
            }
            const deliver401 = () => {
              window.__locked401Count = (window.__locked401Count || 0) + 1;
              const ev = new MessageEvent('message', {
                data: { id: msg.id, ok: false, status: 401, data: { message: 'Incorrect password.' } },
              });
              if (typeof w.onmessage === 'function') w.onmessage(ev);
              else w.dispatchEvent(ev);
            };
            if (msg.password === 'rapid-401') {
              Promise.resolve().then(deliver401);
            } else {
              setTimeout(deliver401, msg.password === 'delayed-401' ? 60 : 20);
            }
            return;
          }
          if (workerOrigin.includes('locked.example')) {
            if (msg.type === 'request') {
              const p = String(msg.path || '');
              if (p.includes('/api/v1/me')) {
                reply({ id: msg.id, ok: true, status: 200, data: { user: { id: 92, name: 'Lock User', handle: 'lockg' }, org_name: 'Locked Lab', capabilities: {} } });
                return;
              }
              if (p.includes('/api/v1/conversations')) {
                reply({ id: msg.id, ok: true, status: 200, data: { conversations: [] } });
                return;
              }
              if (p.includes('/api/v1/projects')) {
                reply({ id: msg.id, ok: true, status: 200, data: { projects: [] } });
                return;
              }
            }
            if (msg.type === 'set_token' || msg.type === 'logout' || msg.type === 'clear_token') {
              reply({ id: msg.id, ok: true, status: 200, data: {} });
              return;
            }
            return;
          }
          if (window.__forceExtUnreachableOnce && msg && msg.type === 'login' && !workerOrigin.endsWith('.example')) {
            window.__forceExtUnreachableOnce = false;
            reply({ id: msg.id, ok: false, status: 0, data: null }, 20);
            return;
          }
          if (msg && msg.type === 'login' && workerOrigin.includes('connecting.example')) {
            reply({ id: msg.id, ok: false, status: 0, data: null }, 800);
            return;
          }
          if (msg && msg.type === 'login' && workerOrigin.includes('offline.example')) {
            reply({ id: msg.id, ok: false, status: 0, data: null }, 20);
            return;
          }
          if (msg && msg.type === 'login' && workerOrigin.includes('legacy.example')) {
            reply({ id: msg.id, ok: false, status: 404, data: null }, 20);
            return;
          }
          return origPost(msg, xfer);
        };
        return w;
      };
    })()""")

    # Locked org: 401 preserves explicit opt-outs; background render preserves typed draft and focus
    c.eval("""(() => {
      const card = [...document.querySelectorAll('.fed-org-card')].find(x => x.textContent.includes('Locked Lab'));
      const chks = card.querySelectorAll('input[type="checkbox"]');
      if (chks[0].checked) chks[0].click();
      if (chks[1].checked) chks[1].click();
      card.querySelector('.fed-pass-input').value = 'wrong-locked-pass';
      card.querySelector('.fed-inline-submit').click();
    })()""")
    c.wait_for("(() => { const card = [...document.querySelectorAll('.fed-org-card')].find(x => x.textContent.includes('Locked Lab')); const e = card?.querySelector('.fed-inline-error'); const p = card?.querySelector('.fed-pass-input'); return !!e && !e.hidden && !!p && document.activeElement === p; })()", timeout=6)
    locked_after_401 = c.eval("""(() => {
      const card = [...document.querySelectorAll('.fed-org-card')].find(x => x.textContent.includes('Locked Lab'));
      const chks = [...card.querySelectorAll('input[type="checkbox"]')].map(i => i.checked);
      const p = card.querySelector('.fed-pass-input');
      p.value = 'typed-draft-2';
      p.dispatchEvent(new Event('input', { bubbles: true }));
      p.focus();
      LyraFederation.renderJoinedOrgs();
      const card2 = [...document.querySelectorAll('.fed-org-card')].find(x => x.textContent.includes('Locked Lab'));
      const p2 = card2.querySelector('.fed-pass-input');
      return {
        chksBefore: chks,
        chksAfter: [...card2.querySelectorAll('input[type="checkbox"]')].map(i => i.checked),
        draftAfter: p2?.value || '',
        focusedAfter: document.activeElement === p2,
      };
    })()""")
    self.assertEqual(locked_after_401['chksBefore'], [False, False])
    self.assertEqual(locked_after_401['chksAfter'], [False, False])
    self.assertEqual(locked_after_401['draftAfter'], 'typed-draft-2')
    self.assertTrue(locked_after_401['focusedAfter'], locked_after_401)

    # Regression: two consecutive rapid identical 401 responses clear submitted password and refocus on DOM reuse,
    # while preserving unchecked prefs and any newer draft typed after submit.
    c.eval("""(() => {
      const card = [...document.querySelectorAll('.fed-org-card')].find(x => x.textContent.includes('Locked Lab'));
      window.__lockedCardRef = card;
      window.__locked401Count = 0;
    })()""")
    for rapid_idx in (1, 2):
      c.eval("""(() => {
        const card = window.__lockedCardRef;
        const p = card.querySelector('.fed-pass-input');
        p.value = 'rapid-401';
        p.dispatchEvent(new Event('input', { bubbles: true }));
        card.querySelector('.fed-inline-submit').click();
      })()""")
      c.wait_for(
        f"(() => {{ const card = window.__lockedCardRef; const p = card?.querySelector('.fed-pass-input'); return (window.__locked401Count || 0) >= {rapid_idx} && !!p && p.value === '' && document.activeElement === p; }})()",
        timeout=6,
      )
      rapid_info = c.eval("""(() => {
        const card = [...document.querySelectorAll('.fed-org-card')].find(x => x.textContent.includes('Locked Lab'));
        const chks = [...card.querySelectorAll('input[type="checkbox"]')].map(i => i.checked);
        const err = card.querySelector('.fed-inline-error');
        return {
          sameNode: card === window.__lockedCardRef,
          chks: chks,
          errVisible: !!err && !err.hidden,
        };
      })()""")
      self.assertTrue(rapid_info['sameNode'], rapid_info)
      self.assertEqual(rapid_info['chks'], [False, False])
      self.assertTrue(rapid_info['errVisible'], rapid_info)

    c.eval("""(() => {
      const card = [...document.querySelectorAll('.fed-org-card')].find(x => x.textContent.includes('Locked Lab'));
      const p = card.querySelector('.fed-pass-input');
      p.value = 'delayed-401';
      p.dispatchEvent(new Event('input', { bubbles: true }));
      card.querySelector('.fed-inline-submit').click();
      p.value = 'newer-after-submit';
      p.dispatchEvent(new Event('input', { bubbles: true }));
    })()""")
    c.wait_for(
      "(() => { const card = [...document.querySelectorAll('.fed-org-card')].find(x => x.textContent.includes('Locked Lab')); const p = card?.querySelector('.fed-pass-input'); return (window.__locked401Count || 0) >= 3 && !!p && document.activeElement === p; })()",
      timeout=6,
    )
    post_submit_info = c.eval("""(() => {
      const card = [...document.querySelectorAll('.fed-org-card')].find(x => x.textContent.includes('Locked Lab'));
      return {
        draft: card?.querySelector('.fed-pass-input')?.value,
        chks: [...card.querySelectorAll('input[type="checkbox"]')].map(i => i.checked),
      };
    })()""")
    self.assertEqual(post_submit_info['draft'], 'newer-after-submit')
    self.assertEqual(post_submit_info['chks'], [False, False])
    c.eval("delete window.__lockedCardRef;")

    def open_and_submit_signin(memo, pw='pass'):
      c.eval(f"[...document.querySelectorAll('.fed-org-card')].find(x => x.textContent.includes({json.dumps(memo)})).querySelector('.fed-signin-org-btn').click()")
      c.wait_for(f"!![...document.querySelectorAll('.fed-org-card')].find(x => x.textContent.includes({json.dumps(memo)}))?.querySelector('.fed-pass-input')", timeout=4)
      c.eval(f"""(() => {{
        const card = [...document.querySelectorAll('.fed-org-card')].find(x => x.textContent.includes({json.dumps(memo)}));
        card.querySelector('.fed-pass-input').value = {json.dumps(pw)};
        card.querySelector('.fed-inline-submit').click();
      }})()""")

    open_and_submit_signin('Connecting Org')
    c.wait_for("[...document.querySelectorAll('.fed-org-card')].find(x => x.textContent.includes('Connecting Org'))?.querySelector('.fed-org-status')?.textContent === 'Connecting\\u2026'", timeout=4)
    conn_info = c.eval("""(() => {
      const card = [...document.querySelectorAll('.fed-org-card')].find(x => x.textContent.includes('Connecting Org'));
      return {
        busy: card?.getAttribute('aria-busy'),
        btns: [...card.querySelectorAll('button')].filter(b => !b.classList.contains('icon-btn')).map(b => b.textContent.trim()),
      };
    })()""")
    self.assertEqual(conn_info['busy'], 'true')
    self.assertEqual(conn_info['btns'], ['Remove'])

    open_and_submit_signin('Expiring Studio')
    c.wait_for("[...document.querySelectorAll('.fed-org-card')].find(x => x.textContent.includes('Expiring Studio'))?.querySelector('.fed-org-status')?.textContent === 'Expires in 2 days'", timeout=6)
    self.assertTrue(c.eval("[...document.querySelectorAll('.fed-org-card')].find(x => x.textContent.includes('Expiring Studio'))?.querySelector('.fed-org-status')?.classList.contains('warn')"))

    for memo, bad_status, want_btns in (
      ('Offline Host', 'Unreachable', ['Retry', 'Remove']),
      ('Legacy Host', 'Not supported', ['Remove']),
    ):
      open_and_submit_signin(memo)
      c.wait_for(f"[...document.querySelectorAll('.fed-org-card')].find(x => x.textContent.includes({json.dumps(memo)}))?.querySelector('.fed-org-status')?.textContent === {json.dumps(bad_status)}", timeout=6)
      btns = c.eval(f"[...[...document.querySelectorAll('.fed-org-card')].find(x => x.textContent.includes({json.dumps(memo)})).querySelectorAll('button')].filter(b => !b.classList.contains('icon-btn')).map(b => b.textContent.trim())")
      self.assertEqual(btns, want_btns)

    # Partner Live -> re-sign in with save=true -> SVG pencil rename -> Cleanup failed & Retry cleanup -> Access revoked on disable.
    c.eval("[...document.querySelectorAll('.fed-org-card')].find(x => x.textContent.includes('Partner Live')).querySelector('.fed-signin-org-btn').click()")
    c.wait_for("!![...document.querySelectorAll('.fed-org-card')].find(x => x.textContent.includes('Partner Live'))?.querySelector('.fed-pass-input')", timeout=4)
    c.eval(f"""(() => {{
      const card = [...document.querySelectorAll('.fed-org-card')].find(x => x.textContent.includes('Partner Live'));
      card.querySelector('.fed-pass-input').value = {json.dumps(PASSWORD)};
      const chks = card.querySelectorAll('input[type="checkbox"]');
      if (chks[1] && !chks[1].checked) chks[1].click();
      card.querySelector('.fed-inline-submit').click();
    }})()""")
    c.wait_for("[...document.querySelectorAll('.fed-org-card')].find(x => x.textContent.includes('Partner Live'))?.querySelector('.fed-org-status')?.textContent === 'Connected'", timeout=10)

    # SVG pencil rename while Connected
    c.eval("[...document.querySelectorAll('.fed-org-card')].find(x => x.textContent.includes('Partner Live')).querySelector('.fed-edit-memo-btn').click()")
    c.wait_for("!![...document.querySelectorAll('.fed-org-card')].find(x => x.textContent.includes('Partner Live'))?.querySelector('.fed-memo-form input')", timeout=4)
    c.eval("""(() => {
      const card = [...document.querySelectorAll('.fed-org-card')].find(x => x.textContent.includes('Partner Live'));
      card.querySelector('.fed-memo-form input').value = 'Partner Renamed';
      card.querySelector('.fed-memo-form button[type="submit"]').click();
    })()""")
    c.wait_for("[...document.querySelectorAll('.fed-org-card')].find(x => x.textContent.includes('Partner Renamed'))?.querySelector('.fed-org-status')?.textContent === 'Connected'", timeout=6)

    # Cleanup failed on Sign out when Home PATCH fails -> Retry cleanup restores Signed out
    c.eval("""(() => {
      window.__origFedFetch = window.fetch;
      let armed = true;
      window.fetch = (input, init) => {
        const u = typeof input === 'string' ? input : (input?.url || '');
        if (armed && init && init.method === 'PATCH' && u.includes('/api/v1/federation/saved-orgs/')) {
          armed = false;
          return Promise.resolve(new Response(JSON.stringify({ message: 'Mock home DB error' }), {
            status: 500, headers: { 'Content-Type': 'application/json' },
          }));
        }
        return window.__origFedFetch(input, init);
      };
    })()""")
    c.eval("[...document.querySelectorAll('.fed-org-card')].find(x => x.textContent.includes('Partner Renamed')).querySelector('.fed-signout-org-btn').click()")
    c.wait_for("[...document.querySelectorAll('.fed-org-card')].find(x => x.textContent.includes('Partner Renamed'))?.querySelector('.fed-org-status')?.textContent === 'Cleanup failed'", timeout=8)
    cleanup_info = c.eval("""(() => {
      const card = [...document.querySelectorAll('.fed-org-card')].find(x => x.textContent.includes('Partner Renamed'));
      return {
        alert: card?.querySelector('[role="alert"]')?.textContent || '',
        hasRetryCleanup: !!card?.querySelector('.fed-retry-cleanup-btn'),
      };
    })()""")
    self.assertIn('Mock home DB error', cleanup_info['alert'])
    self.assertTrue(cleanup_info['hasRetryCleanup'])
    # Cleanup failure followed by an unreachable sign-in attempt keeps Retry cleanup + error alert intact
    c.eval("window.__forceExtUnreachableOnce = true")
    open_and_submit_signin('Partner Renamed', PASSWORD)
    c.wait_for("!![...document.querySelectorAll('.fed-org-card')].find(x => x.textContent.includes('Partner Renamed'))?.querySelector('.fed-retry-org-btn')", timeout=6)
    cleanup_after_unreach = c.eval("""(() => {
      const card = [...document.querySelectorAll('.fed-org-card')].find(x => x.textContent.includes('Partner Renamed'));
      return {
        status: card?.querySelector('.fed-org-status')?.textContent.trim(),
        alert: card?.querySelector('[role="alert"]')?.textContent || '',
        hasRetryCleanup: !!card?.querySelector('.fed-retry-cleanup-btn'),
        hasRetryConn: !!card?.querySelector('.fed-retry-org-btn'),
      };
    })()""")
    self.assertEqual(cleanup_after_unreach['status'], 'Cleanup failed')
    self.assertIn('Mock home DB error', cleanup_after_unreach['alert'])
    self.assertTrue(cleanup_after_unreach['hasRetryCleanup'])
    self.assertTrue(cleanup_after_unreach['hasRetryConn'])
    c.eval("window.fetch = window.__origFedFetch")
    c.eval("[...document.querySelectorAll('.fed-org-card')].find(x => x.textContent.includes('Partner Renamed')).querySelector('.fed-retry-cleanup-btn').click()")
    c.wait_for("[...document.querySelectorAll('.fed-org-card')].find(x => x.textContent.includes('Partner Renamed'))?.querySelector('.fed-org-status')?.textContent === 'Unreachable'", timeout=8)
    self.assertFalse(c.eval("!![...document.querySelectorAll('.fed-org-card')].find(x => x.textContent.includes('Partner Renamed'))?.querySelector('.fed-retry-cleanup-btn')"))
    self.assertFalse(c.eval("!![...document.querySelectorAll('.fed-org-card')].find(x => x.textContent.includes('Partner Renamed'))?.querySelector('[role=\"alert\"]')"))

    # Retry from Unreachable -> opens inline sign-in -> test 390px spacing, 2-row Connected actions, .fed-org-host suffix, then Access revoked
    c.eval("[...document.querySelectorAll('.fed-org-card')].find(x => x.textContent.includes('Partner Renamed')).querySelector('.fed-retry-org-btn').click()")
    c.wait_for("!![...document.querySelectorAll('.fed-org-card')].find(x => x.textContent.includes('Partner Renamed'))?.querySelector('.fed-pass-input')", timeout=6)
    c.eval(f"""(() => {{
      const card = [...document.querySelectorAll('.fed-org-card')].find(x => x.textContent.includes('Partner Renamed'));
      card.querySelector('.fed-pass-input').value = {json.dumps(PASSWORD)};
      card.querySelector('.fed-inline-submit').click();
    }})()""")
    c.wait_for("[...document.querySelectorAll('.fed-org-card')].find(x => x.textContent.includes('Partner Renamed'))?.querySelector('.fed-org-status')?.textContent === 'Connected'", timeout=10)
    c.send('Emulation.setDeviceMetricsOverride', {'width': 390, 'height': 844, 'deviceScaleFactor': 1, 'mobile': True})
    mob_fed = c.eval("""(() => {
      const headBtn = document.querySelector('.fed-toggle-join-btn');
      const firstCard = document.querySelector('.fed-org-list .fed-org-card');
      const connCard = [...document.querySelectorAll('.fed-org-card')].find(x => x.textContent.includes('Partner Renamed'));
      const foot = connCard.querySelector('.fed-org-card-foot');
      const footBtns = [...foot.querySelectorAll('button')];
      const rows = new Set(footBtns.map(b => Math.round(b.getBoundingClientRect().top / 6)));
      const rm = connCard.querySelector('.fed-remove-org-btn');
      const hosts = [...connCard.querySelectorAll('.fed-org-meta-row .fed-org-host')];
      return {
        gap: Math.round(firstCard.getBoundingClientRect().top - headBtn.getBoundingClientRect().bottom),
        oldActionsWrapper: connCard.querySelectorAll('.fed-org-card-actions').length,
        actionRows: rows.size,
        removeRightRatio: (rm.getBoundingClientRect().right - foot.getBoundingClientRect().left) / foot.getBoundingClientRect().width,
        hostCount: hosts.length,
        hostSizes: hosts.map(h => getComputedStyle(h).fontSize),
        overflow: document.documentElement.scrollWidth - window.innerWidth,
      };
    })()""")
    self.assertGreaterEqual(mob_fed['gap'], 8, mob_fed)
    self.assertEqual(mob_fed['oldActionsWrapper'], 0, mob_fed)
    self.assertLessEqual(mob_fed['actionRows'], 2, mob_fed)
    self.assertGreater(mob_fed['removeRightRatio'], 0.7, mob_fed)
    self.assertEqual(mob_fed['hostCount'], 2, mob_fed)
    self.assertEqual(len(set(mob_fed['hostSizes'])), 1, mob_fed)
    self.assertLessEqual(mob_fed['overflow'], 1, mob_fed)
    c.send('Emulation.setDeviceMetricsOverride', {'width': 1440, 'height': 900, 'deviceScaleFactor': 1, 'mobile': False})

    # Regression: Home logout wipes Join + locked-org drafts and unmounts #guest-joined-orgs;
    # same-Owner re-login shows clean empty fields and allows clean locked-org sign-in retry.
    c.eval("""(() => {
      const joinBtn = document.querySelector('#guest-joined-orgs .fed-toggle-join-btn');
      if (joinBtn && joinBtn.getAttribute('aria-expanded') !== 'true') joinBtn.click();
    })()""")
    c.wait_for("(() => { const s = document.querySelector('#fed-join-sec'); return !!s && !s.hidden; })()", timeout=4)
    c.eval("""(() => {
      const jf = document.querySelector('#fed-join-form');
      jf.querySelector('input[name="server_url"]').value = 'https://stale-join.example';
      jf.querySelector('input[name="username"]').value = 'staleuser';
      jf.querySelector('input[name="password"]').value = 'stale-join-secret';
      jf.querySelector('input[name="memo_name"]').value = 'Stale Memo';
      const lockedCard = [...document.querySelectorAll('.fed-org-card')].find(x => x.textContent.includes('Locked Lab'));
      const lp = lockedCard.querySelector('.fed-pass-input');
      lp.value = 'pre-logout-locked-secret';
      lp.dispatchEvent(new Event('input', { bubbles: true }));
    })()""")
    self.board_click(c, '#guest-identity')
    c.wait_for("!!document.querySelector('#avatar-dialog')?.open && document.querySelector('#av-signout')?.offsetHeight > 0", timeout=5)
    self.board_click(c, '#av-signout')
    c.wait_for("(() => { const lg = document.querySelector('#login'); const mn = document.querySelector('#main'); return !!lg && !lg.hidden && !!mn && mn.hidden; })()", timeout=8)
    after_logout = c.eval("""(() => {
      const box = document.querySelector('#guest-joined-orgs');
      return {
        childCount: box ? box.children.length : -1,
        inputCount: box ? box.querySelectorAll('input').length : -1,
      };
    })()""")
    self.assertEqual(after_logout['childCount'], 0, after_logout)
    self.assertEqual(after_logout['inputCount'], 0, after_logout)

    c.eval("document.querySelector('#login-user').value='owner';document.querySelector('#login-pass').value=" + json.dumps(PASSWORD))
    self.board_click(c, '#login-submit')
    c.wait_for("document.body?.dataset?.role === 'owner' && !document.querySelector('#main')?.hidden", timeout=10)
    self.board_click(c, '[data-tab="guests"]')
    c.wait_for("!!document.querySelector('#guests-tab-orgs')", timeout=6)
    self.board_click(c, '#guests-tab-orgs')
    c.wait_for("document.querySelectorAll('#guest-joined-orgs .fed-org-card').length === 6", timeout=8)
    c.wait_for("[...document.querySelectorAll('.fed-org-card')].find(x => x.textContent.includes('Partner Renamed'))?.querySelector('.fed-org-status')?.textContent === 'Connected'", timeout=10)
    c.eval("document.querySelector('#guest-joined-orgs .fed-toggle-join-btn').click()")
    c.wait_for("(() => { const s = document.querySelector('#fed-join-sec'); return !!s && !s.hidden; })()", timeout=4)
    relogin_state = c.eval("""(() => {
      const jf = document.querySelector('#fed-join-form');
      const lockedCard = [...document.querySelectorAll('.fed-org-card')].find(x => x.textContent.includes('Locked Lab'));
      const lp = lockedCard?.querySelector('.fed-pass-input');
      const err = lockedCard?.querySelector('.fed-inline-error');
      return {
        joinVals: [...jf.querySelectorAll('.fed-form-grid input')].map(i => i.value),
        lockedPass: lp ? lp.value : null,
        lockedErrHidden: !err || err.hidden,
      };
    })()""")
    self.assertEqual(relogin_state['joinVals'], ['', '', '', ''], relogin_state)
    self.assertEqual(relogin_state['lockedPass'], '', relogin_state)
    self.assertTrue(relogin_state['lockedErrHidden'], relogin_state)
    c.eval("document.querySelector('#fed-join-sec .fed-join-cancel-btn').click()")
    c.eval("""(() => {
      const lockedCard = [...document.querySelectorAll('.fed-org-card')].find(x => x.textContent.includes('Locked Lab'));
      lockedCard.querySelector('.fed-pass-input').value = 'correct-after-relogin';
      lockedCard.querySelector('.fed-inline-submit').click();
    })()""")
    c.wait_for("[...document.querySelectorAll('.fed-org-card')].find(x => x.textContent.includes('Locked Lab'))?.querySelector('.fed-org-status')?.textContent === 'Connected'", timeout=10)

    e_owner.call('DELETE', f'/api/v1/admin/guests/{ext_pid}')
    c.wait_for("[...document.querySelectorAll('.fed-org-card')].find(x => x.textContent.includes('Partner Renamed'))?.querySelector('.fed-org-status')?.textContent === 'Access revoked'", timeout=10)
    self.assertEqual(
      c.eval("[...[...document.querySelectorAll('.fed-org-card')].find(x => x.textContent.includes('Partner Renamed')).querySelectorAll('button')].filter(b => !b.classList.contains('icon-btn')).map(b => b.textContent.trim())"),
      ['Remove'],
    )

    self._clean_console(c, extra_ignore=('401', '500'))


if __name__ == '__main__':
  unittest.main()
