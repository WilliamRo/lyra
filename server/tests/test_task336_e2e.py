"""Chrome E2E tests for Task #336: joined-org headers and a thread that stays where the reader scrolled it.

Part 1: the org headers in Chats and Projects carry an 8 px colour dot after the chevron (the monogram stays on the
thread stripe), an open header reads in the text colour, and one guide line runs under the chevron centre down the
org's body. The org's chat rows stay exactly the local rows. A signed-out org's row sits inside that body, under the
line, so the header's aria-controls resolves. Checked at 1440, 390 and 360 px, light and dark.

Part 2: scrolling up from the bottom in small steps (and a focus or a visibility change between them) never snaps
back; a message that arrives 20 px above the bottom shows the new-messages pill instead of moving the thread; the pill
jumps to the bottom; at the bottom a new message keeps the thread there; and a message that arrives while Projects is
showing, with the thread at its tail, is on screen when Chats comes back.
"""

import json
import os
from pathlib import Path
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

from cdp import Chrome, find_chrome  # noqa: E402
import test_board_e2e as board_e2e  # noqa: E402  (module imports: their TestCases do not run twice)
import test_task310_b2_e2e as _t310  # noqa: E402
import test_task324_e2e as _t324  # noqa: E402

SIDEBAR = '#ext-orgs-sidebar'
SCROLL_SEL = '#ext-thread-view .ext-thread-scroll'
SCROLLER = f"document.querySelector('{SCROLL_SEL}')"


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task336E2E(unittest.TestCase):
  board_click = board_e2e.WiredBoardTests.board_click
  board_point = staticmethod(board_e2e.WiredBoardTests.board_point)
  _click_and_wait_reload = _t310.Task310Batch2TwoServerHttpsE2E._click_and_wait_reload
  _start_tls_server = _t324.Task324FederationPolishE2E._start_tls_server
  _stop_server = _t324.Task324FederationPolishE2E._stop_server
  _setup_partner_org = _t324.Task324FederationPolishE2E._setup_partner_org
  _login_chrome_owner = _t324.Task324FederationPolishE2E._login_chrome_owner

  @classmethod
  def setUpClass(cls):
    if not find_chrome():
      raise RuntimeError('Chrome not found')
    cls.openssl = _t310._find_openssl()
    if not cls.openssl:
      raise unittest.SkipTest('openssl binary not available for TLS test certificates')

  # --- setup -----------------------------------------------------------------------------------------------------

  def orgs(self, name):
    """Home (with a project chat of its own), a signed-in partner org, and a saved org with no sign-in."""
    tmp = Path(tempfile.mkdtemp(prefix='lyra-336-' + name + '-', dir=os.environ.get('LYRA_TEST_TMP') or None))
    self.addCleanup(lambda: shutil.rmtree(tmp, ignore_errors=True))
    cert, key = _t310._make_san_cert(self.openssl, tmp)
    ctx = ssl.create_default_context(cafile=str(cert))
    home_dir = tmp / 'home'
    home_dir.mkdir()
    home = self._start_tls_server(home_dir, cert, key, extra_env={'LYRA_ORG_NAME': 'Home Base'})
    self.addCleanup(lambda: self._stop_server(home))
    h_owner = _t310._HttpsClient(home['base'], ctx)
    h_owner.call('POST', '/api/v1/auth/login', {'username': 'owner', 'password': _t324.PASSWORD, 'remember': True})
    h_owner.call('POST', '/api/v1/projects', {'name': 'Home Plan'})
    partner = self._setup_partner_org(tmp, cert, key, ctx, home, 'Partner Org', 'guest_' + name)
    _, saved = h_owner.call('POST', '/api/v1/federation/saved-orgs', {
      'memo_name': 'Partner Org', 'server_url': partner['ext']['base'], 'username': 'guest_' + name,
      'cred_kind': 'shell_token', 'token': partner['shell']['token'], 'cred_expires_at': partner['shell']['expires_at'],
    })
    _, dormant = h_owner.call('POST', '/api/v1/federation/saved-orgs', {
      'memo_name': 'Dormant Org', 'server_url': f"https://localhost:{partner['ext']['port']}", 'username': 'dormant',
      'cred_kind': 'none',
    })
    return home, partner, saved['org']['id'], dormant['org']['id']

  def clean_console(self, c):
    problems = [p for p in c.console_problems()
                if not ('status of 401 (Unauthorized)' in p and '/api/v1/bootstrap?compact=1]' in p)]
    self.assertEqual(problems, [], problems)

  def theme(self, c, value):
    c.send('Emulation.setEmulatedMedia', {'features': [{'name': 'prefers-color-scheme', 'value': value}]})

  # --- Part 1 ----------------------------------------------------------------------------------------------------

  def chats_headers(self, c, org_id, dormant_id, phone):
    """Measures the Chats sidebar: dots, rows against local rows, the guide line, kids, overflow, the signed-out row."""
    self.board_click(c, '.tab[data-tab="chats"]')
    self.board_click(c, '.conv-seg .seg-btn[data-conv-tab="group"]')
    grp = f'{SIDEBAR} .ext-org-group[data-org-id="{org_id}"]'
    c.wait_for(f"!!document.querySelector({json.dumps(grp + ' > .conv-group-body > .conv-row')})"
               " && !!document.querySelector('#conv-list .conv-row:not([data-ext-org]) .conv-main')", timeout=12)
    if not c.eval(f"!!document.querySelector({json.dumps(grp + ' .conv-kids .conv-row')})"):
      self.board_click(c, grp + ' > .conv-group-body > .conv-row .conv-expand')
      c.wait_for(f"!!document.querySelector({json.dumps(grp + ' .conv-kids .conv-row .conv-title')})", timeout=6)
    m = c.eval(f"""(() => {{
      const q = (s, r) => (r || document).querySelector(s), qa = (s, r) => [...(r || document).querySelectorAll(s)];
      const px = (v) => parseFloat(v);
      const grp = q({json.dumps(grp)}), toggles = qa('#ext-orgs-sidebar .ext-org-group-toggle');
      const dots = toggles.map((t) => q(':scope > .conv-group-chev + .fed-org-dot', t));
      const dot = dots[0] ? getComputedStyle(dots[0]) : {{}};
      const rowOf = (row) => {{ const lead = q('.conv-main > :first-child', row), r = lead.getBoundingClientRect();
        return {{ av: [Math.round(r.width), Math.round(r.height)], title: getComputedStyle(q('.conv-title', row)).fontSize,
          h: Math.round(row.getBoundingClientRect().height) }}; }};
      const body = q(':scope > .conv-group-body', grp), chev = q('.ext-org-group-toggle .conv-group-chev', grp);
      const cr = chev.getBoundingClientRect(), br = body.getBoundingClientRect();
      const line = br.left + px(getComputedStyle(body).borderLeftWidth) / 2;
      const off = q('#ext-orgs-sidebar .ext-org-group[data-org-id="{dormant_id}"]');
      const offRow = off && q('.ext-org-signed-out', off), offBody = offRow && offRow.parentElement;
      const offToggle = off && q('.ext-org-group-toggle', off);
      const side = q('#ext-orgs-sidebar');
      return {{
        monograms: qa('#ext-orgs-sidebar .ext-org-group-toggle .fed-monogram').length,
        dots: dots.every(Boolean), dot: [dot.width, dot.height, dot.borderRadius],
        remote: rowOf(q(':scope > .conv-group-body > .conv-row', grp)),
        local: rowOf(q('#conv-list .conv-row:not([data-ext-org])')),
        guide: Math.abs(line - (cr.left + cr.width / 2)), guideColor: getComputedStyle(body).borderLeftStyle,
        kids: Math.min(...qa('.conv-kids .conv-row .conv-text', grp).map((t) => t.getBoundingClientRect().width)),
        overflow: document.documentElement.scrollWidth > innerWidth || side.scrollWidth > side.clientWidth + 1,
        toggleH: Math.min(...toggles.map((t) => t.getBoundingClientRect().height)),
        offInBody: !!(offBody && offBody.classList.contains('conv-group-body') && offBody.id
          && offToggle.getAttribute('aria-controls') === offBody.id && document.getElementById(offBody.id) === offBody),
        offUnderLine: !!(offBody && getComputedStyle(offBody).borderLeftWidth === '1px'
          && offRow.getBoundingClientRect().left >= offBody.getBoundingClientRect().left + 1),
        openName: getComputedStyle(q('.ext-org-group-toggle[aria-expanded="true"] .ext-org-group-name', grp)).color,
      }};
    }})()""")
    return m

  def projects_headers(self, c):
    self.board_click(c, '.tab[data-tab="projects"]')
    c.wait_for("!!document.querySelector('#projects .proj-seg [data-projects-scope=\"joined\"]')", timeout=8)
    self.board_click(c, '#projects .proj-seg [data-projects-scope="joined"]')
    c.wait_for("!!document.querySelector('#projects .fed-proj-org-toggle')", timeout=8)
    return c.eval("""(() => {
      const t = document.querySelector('#projects .fed-proj-org-toggle'), sec = t.closest('.fed-proj-org');
      const chev = t.querySelector('.conv-group-chev').getBoundingClientRect();
      const body = sec.querySelector('.fed-proj-org-body'), br = body.getBoundingClientRect();
      const dot = t.querySelector(':scope > .conv-group-chev + .fed-org-dot');
      const d = dot && getComputedStyle(dot);
      return { monograms: document.querySelectorAll('#projects .fed-proj-org-toggle .fed-monogram').length,
        dot: d ? [d.width, d.height, d.borderRadius] : null,
        guide: Math.abs(br.left + parseFloat(getComputedStyle(body).borderLeftWidth) / 2 - (chev.left + chev.width / 2)),
        toggleH: t.getBoundingClientRect().height,
        overflow: document.documentElement.scrollWidth > innerWidth };
    })()""")

  def test_org_headers_dot_guide_rows_and_signed_out_at_three_widths_light_and_dark(self):
    home, partner, org_id, dormant_id = self.orgs('heads')
    cid = partner['e_proj']['conversation_id']
    for width, height, phone in ((1440, 900, False), (390, 844, True), (360, 780, True)):
      c = Chrome(ignore_cert_errors=True).open_page(width, height, mobile=phone)
      self._login_chrome_owner(c, home['base'])
      for theme in ('light', 'dark'):
        self.theme(c, theme)
        where = f'{width}px {theme}'
        m = self.chats_headers(c, org_id, dormant_id, phone)
        self.assertEqual(m['monograms'], 0, where)
        self.assertTrue(m['dots'], where)
        self.assertEqual(m['dot'], ['8px', '8px', '50%'], where)
        self.assertEqual(m['remote'], m['local'], (where, m))              # joined rows are the local rows
        self.assertGreaterEqual(m['remote']['h'], 52, (where, m))
        self.assertLessEqual(m['guide'], 1, (where, m))
        self.assertEqual(m['guideColor'], 'solid', (where, m))
        if phone:
          self.assertGreaterEqual(m['kids'], 150, (where, m))      # the full-width list on a phone
        self.assertFalse(m['overflow'], (where, m))
        self.assertTrue(m['offInBody'], (where, m))
        self.assertTrue(m['offUnderLine'], (where, m))
        if phone:
          self.assertGreaterEqual(m['toggleH'], 44, (where, m))
        p = self.projects_headers(c)
        self.assertEqual(p['monograms'], 0, (where, p))
        self.assertEqual(p['dot'], ['8px', '8px', '50%'], (where, p))
        self.assertLessEqual(p['guide'], 1, (where, p))
        self.assertFalse(p['overflow'], (where, p))
        if phone:
          self.assertGreaterEqual(p['toggleH'], 44, (where, p))
      if not phone:
        # Task #395: joined-org group headers drop the monogram and style the org name bold.
        self.board_click(c, '.tab[data-tab="chats"]')
        sel = f'{SIDEBAR} .conv-row[data-ext-org="{org_id}"][data-ext-conv="{cid}"] .conv-main'
        self.board_click(c, sel)
        c.wait_for("!!document.querySelector('#ext-thread-view .ext-thread-head .ext-org-name')", timeout=8)
        self.assertFalse(c.eval("!!document.querySelector('#ext-thread-view .ext-thread-head .fed-monogram')"))
      self.clean_console(c)
      c.close()

  # --- Part 2 ----------------------------------------------------------------------------------------------------

  def test_scroll_up_never_snaps_back_and_new_messages_respect_the_reader(self):
    home, partner, org_id, _ = self.orgs('scroll')
    e_owner, cid = partner['e_owner'], partner['e_proj']['conversation_id']
    for i in range(30):
      e_owner.call('POST', f'/api/v1/conversations/{cid}/messages', {'body': f'Partner note {i + 1} to scroll past.'})
    c = Chrome(ignore_cert_errors=True).open_page(1440, 900, mobile=False)
    self.addCleanup(c.close)
    self._login_chrome_owner(c, home['base'])
    self.board_click(c, '.conv-seg .seg-btn[data-conv-tab="group"]')
    sel = f'{SIDEBAR} .conv-row[data-ext-org="{org_id}"][data-ext-conv="{cid}"] .conv-main'
    c.wait_for(f"!!document.querySelector({json.dumps(sel)})", timeout=12)
    self.board_click(c, sel)
    c.wait_for(f"document.querySelectorAll('#ext-thread-view .ext-msg-list .msg').length >= 30"
               f" && (() => {{ const s = {SCROLLER}; return s.scrollHeight > s.clientHeight + 300"
               " && s.scrollHeight - s.scrollTop - s.clientHeight <= 1; })()", timeout=12)
    dist = f"(() => {{ const s = {SCROLLER}; return s.scrollHeight - s.scrollTop - s.clientHeight; }})()"

    # i. Up 15, 25 and 40 px, with a focus and a visibility change between the steps: the thread never snaps back.
    tops = [c.eval(f"{SCROLLER}.scrollTop")]
    for step, poke in ((15, "window.dispatchEvent(new Event('focus'))"),
                       (25, "document.dispatchEvent(new Event('visibilitychange'))"),
                       (40, "window.dispatchEvent(new Event('focus'))")):
      c.eval(f"(() => {{ const s = {SCROLLER}; s.scrollTop = s.scrollTop - {step}; return true; }})()")
      c.wait_scroll_settled(SCROLL_SEL)
      c.eval(f"{poke}, true")
      # Keep observing through the delayed focus/visibility callbacks.
      tops.append(c.wait_scroll_settled(SCROLL_SEL, frames=12))
    self.assertEqual([round(tops[i] - tops[i + 1]) for i in range(3)], [15, 25, 40], tops)

    # ii. 20 px above the bottom, a new message shows the pill and leaves the thread where it is.
    c.eval(f"(() => {{ const s = {SCROLLER}; s.scrollTop = s.scrollHeight - s.clientHeight - 20; return true; }})()")
    before = c.wait_scroll_settled(SCROLL_SEL)
    _, m1 = e_owner.call('POST', f'/api/v1/conversations/{cid}/messages', {'body': 'Arrives while you read above.'})
    c.wait_for(f"!!document.querySelector('#ext-thread-view .msg[data-ext-msg-id=\"{m1['message']['id']}\"]')"
               " && !document.querySelector('#ext-thread-view .ext-new-pill').hidden", timeout=8)
    time.sleep(0.2)
    self.assertAlmostEqual(c.eval(f"{SCROLLER}.scrollTop"), before, delta=1)
    self.assertGreater(c.eval(dist), 20)

    # iii. The pill jumps to the bottom.
    c.click_in_place('#ext-thread-view .ext-new-pill')
    c.wait_for(f"{dist} <= 1 && document.querySelector('#ext-thread-view .ext-new-pill').hidden", timeout=4)

    # iv. At the bottom, a new message keeps the thread at the bottom.
    _, m2 = e_owner.call('POST', f'/api/v1/conversations/{cid}/messages', {'body': 'Arrives while you are at the bottom.'})
    c.wait_for(f"!!document.querySelector('#ext-thread-view .msg[data-ext-msg-id=\"{m2['message']['id']}\"]') && {dist} <= 1", timeout=8)
    self.assertTrue(c.eval("document.querySelector('#ext-thread-view .ext-new-pill').hidden"))

    # v. At the tail with Projects showing: the message that arrives meanwhile is on screen when Chats is back.
    self.board_click(c, '.tab[data-tab="projects"]')
    c.wait_for(f"{SCROLLER}.clientHeight === 0", timeout=4)
    with partner['ext']['lock']:
      reads = sum(1 for m, p in partner['ext']['records'] if m == 'GET' and p == f'/api/v1/conversations/{cid}/messages')
    _, m3 = e_owner.call('POST', f'/api/v1/conversations/{cid}/messages', {'body': 'Arrives while Projects shows.'})
    deadline = time.time() + 8
    while True:
      with partner['ext']['lock']:
        now = sum(1 for m, p in partner['ext']['records'] if m == 'GET' and p == f'/api/v1/conversations/{cid}/messages')
      if now > reads and c.eval(f"!!document.querySelector('#ext-thread-view .msg[data-ext-msg-id=\"{m3['message']['id']}\"]')"):
        break
      self.assertLess(time.time(), deadline, 'the message never reached the hidden thread')
      time.sleep(0.05)
    self.board_click(c, '.tab[data-tab="chats"]')
    c.wait_for(f"{SCROLLER}.clientHeight > 0 && {dist} <= 1", timeout=4)
    self.clean_console(c)


if __name__ == '__main__':
  unittest.main()
