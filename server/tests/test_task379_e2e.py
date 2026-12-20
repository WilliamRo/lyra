"""Headless Chromium E2E tests for Task #379 (balanced mobile top-bar tabs).

Covers:
  - Phone (360x800, 390x844, light & dark): balanced pill widths, single-row
    non-wrapping layout, --ctl-h-phone (34px) height, zero overflow/clipping
    both unbadged and with unread (12 / 99+), needs, and external-unread dot.
  - Guest phone (360x800, 390x844, light & dark): Chats/Projects balanced 50/50.
  - Tablet (640x844) & desktop (1440x900) invariance: 44px tablet pills,
    desktop 36px/15px/56px topbar with Agents tab hidden and flexGrow == 0.
  - Mobile Atrium empty zero-footprint header and active Atrium strip sitting
    on row 1 beside Search while balanced .tabs remain cleanly on row 2.
"""

import os
from pathlib import Path
import sys
import unittest

TESTS = Path(__file__).resolve().parent
for _p in (TESTS.parent, TESTS, TESTS / 'js'):
  if str(_p) not in sys.path:
    sys.path.insert(0, str(_p))

from cdp import CHROME_REQUIRED, Chrome, find_chrome  # noqa: E402
from qa_board import PASSWORD, QAProxy, SeededBoard  # noqa: E402
import qa_shots  # noqa: E402
from test_server import Client  # noqa: E402

SIMPLE_WIDGET_HTML = '<!doctype html><html><body><p>Atrium check</p></body></html>'

MEASURE_TABS_JS = """((mode, stress) => {
  const needs = document.getElementById('tab-needs');
  const unread = document.getElementById('tab-unread');
  const mentions = document.getElementById('tab-mentions');
  const qs = document.getElementById('tab-questions');
  const ext = document.getElementById('tab-ext-unread');
  const nav = document.querySelector('.tabs');
  if (mode === 'unbadged') {
    [needs, unread, mentions, qs, ext].forEach((el) => { if (el) el.hidden = true; });
  } else if (mode === 'badged_seeded_q') {
    if (needs) { needs.hidden = false; needs.textContent = '5'; }
    if (unread) { unread.hidden = false; unread.textContent = '5'; }
    if (mentions) mentions.hidden = true;
    if (qs) { qs.hidden = false; qs.textContent = '?4'; }
    if (ext) ext.hidden = true;
  } else if (mode === 'badged_12') {
    if (needs) { needs.hidden = false; needs.textContent = '3'; }
    if (unread) { unread.hidden = false; unread.textContent = '12'; }
    if (mentions) mentions.hidden = true;
    if (qs) qs.hidden = true;
    if (ext) ext.hidden = true;
  } else if (mode === 'badged_99') {
    if (needs) { needs.hidden = false; needs.textContent = '3'; }
    if (unread) { unread.hidden = false; unread.textContent = '99+'; }
    if (mentions) mentions.hidden = true;
    if (qs) qs.hidden = true;
    if (ext) ext.hidden = false;
  }
  const origFF = nav.style.fontFamily;
  const origLS = nav.style.letterSpacing;
  const visibleTabs = Array.from(nav.querySelectorAll('.tab'))
    .filter((t) => getComputedStyle(t).display !== 'none');
  const origFlex = visibleTabs.map((t) => t.style.flex);
  try {
    if (stress) {
      nav.style.fontFamily = 'Arial, "DejaVu Sans", "Liberation Sans", sans-serif';
      nav.style.letterSpacing = '0.03em';
    }
    const nr = nav.getBoundingClientRect();
    const tb = document.querySelector('.topbar').getBoundingClientRect();
    const tabs = visibleTabs.map((t) => {
      const r = t.getBoundingClientRect();
      const cs = getComputedStyle(t);
      const bcs = getComputedStyle(t, '::before');
      const badges = Array.from(t.querySelectorAll('.count-badge, .tab-ext-dot'))
        .filter((b) => !b.hidden && getComputedStyle(b).display !== 'none')
        .map((b) => {
          const br = b.getBoundingClientRect();
          return {
            id: b.id,
            text: b.textContent,
            leftInset: +(br.left - r.left).toFixed(2),
            rightInset: +(r.right - br.right).toFixed(2),
          };
        });
      return {
        tab: t.dataset.tab,
        w: +r.width.toFixed(2),
        h: +r.height.toFixed(2),
        faceH: bcs.content !== 'none' ? +(parseFloat(bcs.height) || 0).toFixed(2) : 0,
        hostBg: cs.backgroundColor,
        top: +r.top.toFixed(2),
        bottom: +r.bottom.toFixed(2),
        left: +r.left.toFixed(2),
        right: +r.right.toFixed(2),
        sw: t.scrollWidth,
        cw: t.clientWidth,
        sh: t.scrollHeight,
        ch: t.clientHeight,
        flexGrow: cs.flexGrow,
        jc: cs.justifyContent,
        fs: parseFloat(cs.fontSize),
        badges,
      };
    });
    const navCW = nav.clientWidth;
    const navSW = nav.scrollWidth;
    const gap = parseFloat(getComputedStyle(nav).columnGap) || 0;
    visibleTabs.forEach((t) => { t.style.flex = '0 0 auto'; });
    const intrinsicSum = visibleTabs.reduce((s, t) => s + t.getBoundingClientRect().width, 0);
    const intrinsicTotal = +(intrinsicSum + gap * Math.max(0, visibleTabs.length - 1)).toFixed(2);
    return {
      innerWidth,
      docOverflow: document.documentElement.scrollWidth - innerWidth,
      tbH: Math.round(tb.height),
      navTop: +nr.top.toFixed(2),
      navCW,
      navSW,
      navGap: getComputedStyle(nav).columnGap,
      intrinsicTotal,
      margin: +(navCW - intrinsicTotal).toFixed(2),
      tabs,
    };
  } finally {
    visibleTabs.forEach((t, i) => { t.style.flex = origFlex[i]; });
    nav.style.fontFamily = origFF;
    nav.style.letterSpacing = origLS;
  }
})"""


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task379MobileTabsE2E(unittest.TestCase):

  @classmethod
  def setUpClass(cls):
    if not find_chrome():
      raise RuntimeError(CHROME_REQUIRED)

  def setUp(self):
    self.board = SeededBoard()
    self.addCleanup(self.board.close)
    self.board.seed()
    self.board.seed_guests()
    self.proxy = QAProxy(self.board)
    self.addCleanup(self.proxy.close)

  def open_board(self, width, height, theme='light', cookie=None, base=None):
    mobile = width < 640
    ch = Chrome().open_page(width, height, mobile=mobile)
    self.addCleanup(ch.close)
    ch.send('Emulation.setDeviceMetricsOverride', {
      'width': width, 'height': height, 'deviceScaleFactor': 1, 'mobile': mobile,
    })
    ch.send('Emulation.setEmulatedMedia', {
      'features': [{'name': 'prefers-color-scheme', 'value': theme}],
    })
    if mobile:
      ch.send('Emulation.setTouchEmulationEnabled', {'enabled': True, 'maxTouchPoints': 5})
    ch.send('Page.addScriptToEvaluateOnNewDocument', {
      'source': """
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
      """,
    })
    if cookie:
      name, _, value = cookie.partition('=')
      ch.send('Network.setCookie', {'name': name, 'value': value, 'domain': '127.0.0.1', 'path': '/'})
      ch.send('Page.navigate', {'url': base or self.board.base})
      ch.wait_for('(() => { const m = document.getElementById("main"); return !!m && !m.hidden && !!document.querySelector(".topbar .tabs"); })()', timeout=12)
    else:
      qa_shots._start(ch, self.proxy.base)
      ch.wait_for("!!document.querySelector('#roster .agent') && $('live').classList.contains('on')", timeout=12)
    return ch

  def assert_clean(self, c):
    res = c.eval('({ errs: window.__errs || [], csp: window.__csp || [] })')
    self.assertEqual(res['errs'], [], f'JS errors: {res["errs"]}')
    self.assertEqual(res['csp'], [], f'CSP violations: {res["csp"]}')

  def assert_single_row_bounds(self, data, expected_h, width, msg='', expected_face_h=None):
    tabs = data['tabs']
    self.assertEqual(data['docOverflow'], 0, f'{msg}: horizontal overflow {data}')
    self.assertLessEqual(data['navSW'], data['navCW'] + 1, f'{msg}: .tabs overflow {data}')
    tops = [t['top'] for t in tabs]
    bottoms = [t['bottom'] for t in tabs]
    self.assertLessEqual(max(tops) - min(tops), 1, f'{msg}: tabs wrapped {tabs}')
    self.assertLessEqual(max(bottoms) - min(bottoms), 1, f'{msg}: uneven tab bottoms {tabs}')
    for t in tabs:
      self.assertEqual(round(t['h']), expected_h, f'{msg}: tab height {t}')
      if expected_face_h is not None:
        self.assertEqual(round(t['faceH']), expected_face_h, f'{msg}: tab face height {t}')
        self.assertEqual(t['hostBg'], 'rgba(0, 0, 0, 0)', f'{msg}: tab outer bg not transparent {t}')
      self.assertLessEqual(t['sh'], t['ch'] + 1, f'{msg}: tab vertical wrap {t}')
      self.assertLessEqual(t['sw'], t['cw'] + 1, f'{msg}: tab content clipped {t}')
      self.assertLessEqual(t['right'], width + 0.5, f'{msg}: tab off screen {t}')
      for b in t['badges']:
        self.assertGreaterEqual(b['leftInset'], -0.5, f'{msg}: badge clipped left {t}')
        self.assertGreaterEqual(b['rightInset'], -0.5, f'{msg}: badge clipped right {t}')

  def test_01_phone_balanced_tabs_and_badges(self):
    for width, height, min_unbadged in ((360, 800, 64), (390, 844, 70)):
      for theme in ('light', 'dark'):
        with self.subTest(width=width, theme=theme):
          c = self.open_board(width, height, theme=theme)
          # Real seeded badges render before any synthetic worst-case check.
          seeded = c.eval(f'{MEASURE_TABS_JS}("current")')
          self.assertEqual([t['tab'] for t in seeded['tabs']], ['agents', 'chats', 'projects', 'senate', 'guests'])
          self.assert_single_row_bounds(seeded, 44, width, f'{width}/{theme}/seeded', expected_face_h=34)

          unbadged = c.eval(f'{MEASURE_TABS_JS}("unbadged")')
          self.assert_single_row_bounds(unbadged, 44, width, f'{width}/{theme}/unbadged', expected_face_h=34)
          widths = [t['w'] for t in unbadged['tabs']]
          self.assertGreaterEqual(min(widths), min_unbadged, f'{width}/{theme}: narrow tab {widths}')
          self.assertLessEqual(max(widths) - min(widths), 2, f'{width}/{theme}: unbalanced tabs {widths}')
          self.assertTrue(all(t['jc'] == 'center' for t in unbadged['tabs']), unbadged['tabs'])

          for mode in ('badged_seeded_q', 'badged_12', 'badged_99'):
            badged = c.eval(f'{MEASURE_TABS_JS}("{mode}", false)')
            self.assert_single_row_bounds(badged, 44, width, f'{width}/{theme}/{mode}', expected_face_h=34)
            self.assertTrue(any(b['id'] == 'tab-needs' for t in badged['tabs'] for b in t['badges']))
            self.assertTrue(any(b['id'] == 'tab-unread' for t in badged['tabs'] for b in t['badges']))
            if mode == 'badged_seeded_q':
              self.assertTrue(any(b['id'] == 'tab-questions' for t in badged['tabs'] for b in t['badges']))
            if mode == 'badged_99':
              self.assertTrue(any(b['id'] == 'tab-ext-unread' for t in badged['tabs'] for b in t['badges']))
            if width == 360 and mode in ('badged_seeded_q', 'badged_99'):
              self.assertGreaterEqual(badged['margin'], 10.0, f'{width}/{theme}/{mode}: margin {badged["margin"]}px < 10px')
              stressed = c.eval(f'{MEASURE_TABS_JS}("{mode}", true)')
              self.assert_single_row_bounds(stressed, 44, width, f'{width}/{theme}/{mode}/stress', expected_face_h=34)
              self.assertGreaterEqual(stressed['margin'], 10.0, f'{width}/{theme}/{mode}/stress: margin {stressed["margin"]}px < 10px')
          self.assert_clean(c)

  def test_02_guest_mobile_balanced_tabs(self):
    inv = self.board.owner.call('POST', '/api/v1/admin/guests/invites', {
      'label': 't379_g1', 'project_ids': [self.board.project_id],
    })
    g_cli = Client(self.board.base)
    st, _ = g_cli.call('POST', '/api/v1/auth/guest/signup', {
      'code': inv['code'], 'username': 't379_g1', 'password': PASSWORD,
    })
    self.assertEqual(st, 200)
    g_cookie = next(f'{ck.name}={ck.value}' for ck in g_cli.jar)
    for width, height in ((360, 800), (390, 844)):
      for theme in ('light', 'dark'):
        with self.subTest(width=width, theme=theme):
          c = self.open_board(width, height, theme=theme, cookie=g_cookie, base=self.board.base)
          c.wait_for('typeof S !== "undefined" && S.me && S.me.role === "guest" && !!S.board', timeout=10)
          data = c.eval(f'{MEASURE_TABS_JS}("unbadged")')
          self.assertEqual([t['tab'] for t in data['tabs']], ['chats', 'projects'])
          self.assert_single_row_bounds(data, 44, width, f'guest/{width}/{theme}', expected_face_h=34)
          w0, w1 = data['tabs'][0]['w'], data['tabs'][1]['w']
          self.assertLessEqual(abs(w0 - w1), 2, f'guest tabs unbalanced: {w0} vs {w1}')
          self.assertGreaterEqual(min(w0, w1), 165, f'guest tabs too narrow: {w0}, {w1}')
          self.assert_clean(c)

  def test_03_tablet_and_desktop_invariance(self):
    c_tab = self.open_board(640, 844, theme='light')
    tab_data = c_tab.eval(f'{MEASURE_TABS_JS}("unbadged")')
    self.assertEqual([t['tab'] for t in tab_data['tabs']], ['agents', 'chats', 'projects', 'senate', 'guests'])
    self.assert_single_row_bounds(tab_data, 44, 640, 'tablet-640')
    t_widths = [t['w'] for t in tab_data['tabs']]
    self.assertLessEqual(max(t_widths) - min(t_widths), 2, f'tablet tabs unbalanced: {t_widths}')
    self.assertTrue(all(t['jc'] == 'center' for t in tab_data['tabs']), tab_data['tabs'])
    self.assert_clean(c_tab)

    c_desk = self.open_board(1440, 900, theme='light')
    self.assertEqual(c_desk.eval('getComputedStyle(document.querySelector(".tab-agents")).display'), 'none')
    desk_data = c_desk.eval(f'{MEASURE_TABS_JS}("unbadged")')
    self.assertEqual([t['tab'] for t in desk_data['tabs']], ['chats', 'projects', 'senate', 'guests'])
    self.assertEqual(desk_data['tbH'], 56)
    self.assertEqual(desk_data['docOverflow'], 0)
    self.assertLessEqual(desk_data['navSW'], desk_data['navCW'] + 1)
    for t in desk_data['tabs']:
      self.assertAlmostEqual(t['fs'], 15.0, delta=0.25, msg=t)
      self.assertAlmostEqual(t['h'], 36.0, delta=1.0, msg=t)
      self.assertEqual(t['flexGrow'], '0', msg=t)
    self.assert_clean(c_desk)

  def test_04_mobile_atrium_empty_and_active(self):
    # Empty Atrium: zero bar footprint and balanced row-2 tabs.
    for width, height, min_unbadged in ((360, 800, 64), (390, 844, 70)):
      for theme in ('light', 'dark'):
        with self.subTest(state='empty', width=width, theme=theme):
          c = self.open_board(width, height, theme=theme)
          self.assertFalse(c.eval('!!document.getElementById("atrium-bar")'))
          self.assertEqual(c.eval('window.__fetches.filter((u) => u.includes("atrium"))'), [])
          data = c.eval(f'{MEASURE_TABS_JS}("unbadged")')
          self.assert_single_row_bounds(data, 44, width, f'atrium-empty/{width}/{theme}', expected_face_h=34)
          widths = [t['w'] for t in data['tabs']]
          self.assertGreaterEqual(min(widths), min_unbadged, widths)
          self.assertLessEqual(max(widths) - min(widths), 2, widths)
          self.assert_clean(c)

    # Active Atrium: pin 2 widgets and confirm row 1 Atrium + row 2 balanced tabs.
    cid = self.board.conv['dario']
    wids = []
    for title in ('Alpha', 'Beta'):
      msg = self.board.agents['dario'].call('POST', f'/api/v1/conversations/{cid}/widgets', {
        'html': SIMPLE_WIDGET_HTML, 'mode': 'static', 'title': title,
        'summary': f'Summary for {title}.', 'height_hint': 100,
      })['message']
      wids.append((msg['id'], title))
    rev = self.board.owner.call('GET', '/api/v1/atrium')['rev']
    self.board.owner.call('POST', '/api/v1/atrium/ops', {
      'expected_rev': rev,
      'ops': [
        {'op': 'pin', 'widget_message_id': wid, 'label': title, 'icon_ref': 'auto', 'folder_id': None, 'before': None}
        for wid, title in wids
      ],
    })
    for width, height, min_unbadged in ((360, 800, 64), (390, 844, 70)):
      for theme in ('light', 'dark'):
        with self.subTest(state='active', width=width, theme=theme):
          c = self.open_board(width, height, theme=theme)
          c.wait_for('!!document.querySelector("#atrium-bar .atrium-cell")', timeout=10)
          data = c.eval(f'{MEASURE_TABS_JS}("unbadged")')
          self.assert_single_row_bounds(data, 44, width, f'atrium-active/{width}/{theme}', expected_face_h=34)
          widths = [t['w'] for t in data['tabs']]
          self.assertGreaterEqual(min(widths), min_unbadged, widths)
          self.assertLessEqual(max(widths) - min(widths), 2, widths)
          bar = c.eval("""(() => {
            const b = document.getElementById('atrium-bar');
            const qs = document.getElementById('qs-open');
            const nav = document.querySelector('.tabs');
            const br = b.getBoundingClientRect();
            const qr = qs.getBoundingClientRect();
            const nr = nav.getBoundingClientRect();
            const cell = b.querySelector('.atrium-cell').getBoundingClientRect();
            return {
              barTop: Math.round(br.top),
              barBottom: Math.round(br.bottom),
              barRight: Math.round(br.right),
              qsTop: Math.round(qr.top),
              qsLeft: Math.round(qr.left),
              navTop: Math.round(nr.top),
              cellW: Math.round(cell.width),
              cellH: Math.round(cell.height),
            };
          })()""")
          self.assertEqual((bar['cellW'], bar['cellH']), (44, 44), bar)
          self.assertLess(abs(bar['barTop'] - bar['qsTop']), 6, bar)
          self.assertLessEqual(bar['barRight'], bar['qsLeft'] + 2, bar)
          self.assertGreaterEqual(bar['navTop'], bar['barBottom'] - 1, bar)
          self.assert_clean(c)


if __name__ == '__main__':
  unittest.main()
