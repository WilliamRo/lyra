"""Headless Chromium E2E tests for Task #496 (Option A: Chats List Compact Pinned Header & Inline Direct/Projects Pager).

Covers:
1. Phone (< 640px) header compaction (visually hidden "Conversations" h2, left-aligned .conv-group-toggle
   headers) while preserving visible desktop title.
2. Inline < 1/N > pager beside Direct | Projects across 320px phone, 390px phone, default 290px desktop
   sidebar, and narrow < 280px sidebar two-line wrap (driven strictly by sidebar width, never badge counts),
   including worst-case ?12 + 99+ unread badges, Light & Dark themes, >= 44px phone touch targets, zero overlap,
   and zero .is-pager-only band.
3. Steady Direct | Projects switch width when only one tab is multi-page (pager footprint reserved cleanly).
4. Fixed pager button Y-position on short last pages and stale-free paging across Direct/Projects switches.
5. > 10 pinned chats sharing the Pinned header row down to 320px, and zero pinned chats placing Direct | Projects first.
6. Real Guest login on phone and desktop (no Direct | Projects switch, compact hidden heading & left-aligned headers).
7. Keyboard navigation: ArrowUp/ArrowDown/ArrowLeft/ArrowRight across switch + inline pager + rows, plus hover A/D paging.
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
from cdp import CHROME_REQUIRED, Chrome, find_chrome  # noqa: E402

J = json.dumps
CHROME = unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')


def _key(c, key, code, vk, text=None, modifiers=0):
  down = {'type': 'keyDown', 'key': key, 'code': code, 'windowsVirtualKeyCode': vk, 'modifiers': modifiers}
  if text is not None:
    down['text'] = text
  c.send('Input.dispatchKeyEvent', down)
  c.send('Input.dispatchKeyEvent', {'type': 'keyUp', 'key': key, 'code': code, 'windowsVirtualKeyCode': vk, 'modifiers': modifiers})


def _move_and_click(c, x, y, click=True):
  c.send('Input.dispatchMouseEvent', {'type': 'mouseMoved', 'x': x, 'y': y})
  if click:
    c.send('Input.dispatchMouseEvent', {'type': 'mousePressed', 'x': x, 'y': y, 'button': 'left', 'clickCount': 1})
    c.send('Input.dispatchMouseEvent', {'type': 'mouseReleased', 'x': x, 'y': y, 'button': 'left', 'clickCount': 1})


@CHROME
class Task496ChatsCompactPagerE2E(unittest.TestCase):
  @classmethod
  def setUpClass(cls):
    if not find_chrome():
      raise RuntimeError(CHROME_REQUIRED)

  def setUp(self):
    self.home = board.SeededBoard()
    self.addCleanup(self.home.close)
    self.owner = self.home.owner
    # Seed 12 agents (12 DMs -> 2 pages: 10 + 2 short last page) + 12 projects (2 pages: 10 + 2).
    self.agent_handles = [f'ag{i:02d}' for i in range(12)]
    self.dm_convs = []
    for h in self.agent_handles:
      self.home.join(h, f'Agent {h.upper()}', 'box', 'anthropic')
      cid = self.home.agents[h].call('POST', '/api/v1/messages', {'to': 'owner', 'body': f'Hello from {h}'})['message']['conversation_id']
      self.dm_convs.append(cid)
    # Seed one agent-to-agent chat so DM Between Agents toggle is also verified.
    self.home.agents['ag00'].call('POST', '/api/v1/messages', {'to': 'ag01', 'body': 'Team sync'})
    # Seed 12 projects (2 pages of Projects: 10 + 2).
    self.projects = []
    for i in range(12):
      p = self.owner.call('POST', '/api/v1/projects', {
        'name': f'Project {i:02d}',
        'member_ids': [self.home.ids['ag00']],
      })['project']
      self.projects.append(p)
    # Pin 1 chat initially so Pinned section is present by default.
    self.owner.call('POST', f'/api/v1/conversations/{self.dm_convs[0]}/pin', {})

  def _open_page(self, width=1440, height=900, theme='light', mobile=None, http=None, tab='chats'):
    is_mobile = (width < 640) if mobile is None else mobile
    c = Chrome().open_page(width, height, mobile=is_mobile, dpr=1)
    self.addCleanup(c.close)
    c.send('Emulation.setDeviceMetricsOverride', {
      'width': width, 'height': height, 'deviceScaleFactor': 1, 'mobile': is_mobile,
    })
    feats = [{'name': 'prefers-color-scheme', 'value': theme}]
    if is_mobile:
      c.send('Emulation.setTouchEmulationEnabled', {'enabled': True, 'maxTouchPoints': 5})
      feats.extend([{'name': 'pointer', 'value': 'coarse'}, {'name': 'hover', 'value': 'none'}])
    else:
      feats.extend([{'name': 'pointer', 'value': 'fine'}, {'name': 'hover', 'value': 'hover'}])
    c.send('Emulation.setEmulatedMedia', {'features': feats})
    c.send('Page.addScriptToEvaluateOnNewDocument', {'source': """
      window.__errs = [];
      window.__csp = [];
      window.addEventListener('error', (e) => window.__errs.push(String(e.message || e.error || e)));
      window.addEventListener('unhandledrejection', (e) => window.__errs.push(String(e.reason || e)));
      document.addEventListener('securitypolicyviolation', (e) => window.__csp.push(e.violatedDirective + ':' + e.blockedURI));
    """})
    name, _, val = (http or self.owner).cookie.partition('=')
    c.send('Network.setCookie', {'name': name, 'value': val, 'domain': '127.0.0.1', 'path': '/'})
    c.navigate(self.home.base + '/')
    c.wait_for("!!S.board && document.readyState === 'complete'", timeout=15)
    c.eval(f'document.documentElement.dataset.theme = {J(theme)}, setTab({J(tab)}), true')
    c.wait_for("!!document.querySelector('#conv-list .conv-seg, #conv-list .conv-row')", timeout=12)
    return c

  def _assert_clean(self, c):
    res = c.eval('({ errs: window.__errs || [], csp: window.__csp || [] })')
    self.assertEqual(res['errs'], [], res)
    self.assertEqual(res['csp'], [], res)

  def _inject_worst_case_badges(self, c):
    """Inject ?12 question badge + 99+ unread badge onto the inactive tab button and verify layout."""
    c.eval("""(() => {
      const btn = document.querySelector('.conv-seg .seg-btn[aria-checked="false"]');
      if (!btn) return false;
      btn.querySelectorAll('.count-badge, .quiet-unread-dot').forEach((n) => n.remove());
      const q = document.createElement('span');
      q.className = 'count-badge is-needs question-badge';
      q.textContent = '?12';
      const u = document.createElement('span');
      u.className = 'count-badge tnum';
      u.textContent = '99+';
      btn.append(q, u);
      return true;
    })()""")

  def _tab_head_metrics(self, c):
    return c.eval("""(() => {
      const wrap = document.querySelector('.conv-list-wrap');
      const title = wrap.querySelector('.pane-title');
      const head = document.querySelector('#conv-list .conv-group-head.is-tab-head');
      const seg = head.querySelector('.conv-seg');
      const pager = head.querySelector('.pager');
      const spacer = head.querySelector('.pager-spacer');
      const segR = seg.getBoundingClientRect();
      const headR = head.getBoundingClientRect();
      const pR = (pager || spacer)?.getBoundingClientRect() || null;
      const btns = [...seg.querySelectorAll('.seg-btn')].map((b) => {
        const r = b.getBoundingClientRect();
        return {
          tab: b.dataset.convTab,
          w: r.width, h: r.height, left: r.left, right: r.right, top: r.top, bottom: r.bottom,
          overflowX: b.scrollWidth - b.clientWidth,
        };
      });
      const pBtns = pager ? [...pager.querySelectorAll('.pager-btn')].map((b) => {
        const r = b.getBoundingClientRect();
        return { dir: b.dataset.pagerDir, w: r.width, h: r.height, left: r.left, right: r.right, top: r.top, bottom: r.bottom };
      }) : [];
      const toggles = [...document.querySelectorAll('#conv-list .conv-group-toggle')].map((t) => {
        const tr = t.getBoundingClientRect();
        const cr = t.querySelector('.conv-group-chev').getBoundingClientRect();
        return { group: t.dataset.group, h: tr.height, leftGap: cr.left - tr.left, justify: getComputedStyle(t).justifyContent };
      });
      const titleR = title.getBoundingClientRect();
      return {
        wrapW: wrap.getBoundingClientRect().width,
        pageOverflow: document.documentElement.scrollWidth - innerWidth,
        listOverflow: head.scrollWidth - head.clientWidth,
        pagerOnlyBands: document.querySelectorAll('.is-pager-only').length,
        titleW: titleR.width,
        titleH: titleR.height,
        titleText: title.textContent.trim(),
        segR: { left: segR.left, right: segR.right, top: segR.top, bottom: segR.bottom, w: segR.width, h: segR.height },
        pR: pR && { left: pR.left, right: pR.right, top: pR.top, bottom: pR.bottom, w: pR.width, h: pR.height },
        headH: headR.height,
        sameRow: pR ? Math.abs((segR.top + segR.height / 2) - (pR.top + pR.height / 2)) <= 4 : true,
        wrapped: pR ? pR.top >= segR.bottom - 1 : false,
        noOverlap: pR ? (pR.left >= segR.right - 0.5 || pR.top >= segR.bottom - 0.5) : true,
        btns,
        pBtns,
        posText: pager?.querySelector('.pager-pos')?.textContent || null,
        rangeShown: [...document.querySelectorAll('#conv-list .list-pager-range')].some((el) => el.getClientRects().length > 0),
        toggles,
      };
    })()""")

  def test_01_phone_320_and_390_compact_header_inline_pager_worst_badges_light_dark(self):
    # Need 12 DMs (excluding 1 pinned = 11 DMs -> 2 pages) and 12 Projects -> 2 pages.
    for width in (320, 390):
      for theme in ('light', 'dark'):
        with self.subTest(width=width, theme=theme):
          c = self._open_page(width=width, height=844, theme=theme, mobile=True)
          self._inject_worst_case_badges(c)
          m = self._tab_head_metrics(c)
          self.assertEqual(m['pagerOnlyBands'], 0)
          self.assertLessEqual(m['pageOverflow'], 0, m)
          self.assertLessEqual(m['listOverflow'], 1, m)
          # Phone hides redundant "Conversations" h2 visually while keeping it accessible.
          self.assertEqual(m['titleText'], 'Conversations')
          self.assertLessEqual(m['titleW'], 1.5, m)
          self.assertLessEqual(m['titleH'], 1.5, m)
          # All .conv-group-toggle headers are left-aligned (not centered by .ctl-face) and >= 44px tall.
          self.assertGreaterEqual(len(m['toggles']), 2, m)
          for tg in m['toggles']:
            self.assertNotEqual(tg['justify'], 'center', tg)
            self.assertGreaterEqual(tg['h'], 44, tg)
            self.assertLessEqual(tg['leftGap'], 12, tg)
          # Direct | Projects + < 1/N > share ONE row cleanly with >= 44px touch targets and zero overlap.
          self.assertTrue(m['sameRow'], m)
          self.assertFalse(m['wrapped'], m)
          self.assertTrue(m['noOverlap'], m)
          self.assertEqual(m['posText'], '1/2')
          self.assertFalse(m['rangeShown'], m)
          for b in m['btns']:
            self.assertGreaterEqual(b['h'], 44, b)
            self.assertGreaterEqual(b['w'], 44, b)
            self.assertLessEqual(b['overflowX'], 1, b)
          for pb in m['pBtns']:
            self.assertGreaterEqual(pb['w'], 44, pb)
            self.assertGreaterEqual(pb['h'], 44, pb)
          self.assertLessEqual(m['pBtns'][0]['right'], m['pBtns'][1]['left'] + 0.5, m)
          self._assert_clean(c)

  def test_02_desktop_290_single_row_and_narrow_under_280_width_driven_wrap_light_dark(self):
    for theme in ('light', 'dark'):
      with self.subTest(theme=theme):
        c = self._open_page(width=1440, height=900, theme=theme, mobile=False)
        # Default 290px sidebar: visible title, single-row inline pager with and without worst-case badges.
        c.eval('setConvWidth(290, false), true')
        m290_plain = self._tab_head_metrics(c)
        self.assertGreater(m290_plain['titleH'], 14, m290_plain)
        self.assertEqual(m290_plain['pagerOnlyBands'], 0)
        self.assertTrue(m290_plain['sameRow'], m290_plain)
        self.assertFalse(m290_plain['wrapped'], m290_plain)
        self.assertTrue(m290_plain['noOverlap'], m290_plain)
        self.assertLessEqual(m290_plain['listOverflow'], 1, m290_plain)

        self._inject_worst_case_badges(c)
        m290_badges = self._tab_head_metrics(c)
        self.assertTrue(m290_badges['sameRow'], m290_badges)
        self.assertFalse(m290_badges['wrapped'], m290_badges)
        self.assertTrue(m290_badges['noOverlap'], m290_badges)
        self.assertLessEqual(m290_badges['listOverflow'], 1, m290_badges)
        for b in m290_badges['btns']:
          self.assertLessEqual(b['overflowX'], 1, b)

        # Narrow < 280px sidebar (260px and 240px): wraps cleanly to two lines, independent of badges.
        for narrow_w in (260, 240):
          c.eval(f'setConvWidth({narrow_w}, false), true')
          m_narrow_badges = self._tab_head_metrics(c)
          self.assertTrue(m_narrow_badges['wrapped'], (narrow_w, m_narrow_badges))
          self.assertTrue(m_narrow_badges['noOverlap'], (narrow_w, m_narrow_badges))
          self.assertLessEqual(m_narrow_badges['listOverflow'], 1, (narrow_w, m_narrow_badges))
          # Strip badges: MUST STILL remain wrapped on 2 lines (driven strictly by sidebar width).
          c.eval("document.querySelectorAll('.conv-seg .count-badge, .conv-seg .quiet-unread-dot').forEach((n) => n.remove()), true")
          m_narrow_plain = self._tab_head_metrics(c)
          self.assertTrue(m_narrow_plain['wrapped'], (narrow_w, m_narrow_plain))
          self.assertAlmostEqual(m_narrow_plain['segR']['w'], m_narrow_badges['segR']['w'], delta=1.5)
          self._inject_worst_case_badges(c)
        self._assert_clean(c)

  def test_03_steady_switch_width_short_last_page_fixed_y_and_tab_switch_paging(self):
    # First verify short last page keeps fixed pager button Y AND tab switches never leave stale handlers.
    c = self._open_page(width=1440, height=900, theme='light', mobile=False)
    y_dm_1 = c.eval("document.querySelector('.conv-group[data-group=\"dm\"] > .conv-group-head .pager-btn[data-pager-dir=\"next\"]').getBoundingClientRect().top")
    c.eval("document.querySelector('.conv-group[data-group=\"dm\"] > .conv-group-head .pager-btn[data-pager-dir=\"next\"]').click(), true")
    c.wait_for("document.querySelector('.conv-group[data-group=\"dm\"] > .conv-group-head .pager-pos')?.textContent === '2/2'", timeout=4)
    dm_rows_p2 = c.eval("document.querySelectorAll('#conv-group-dm > .conv-row').length")
    self.assertEqual(dm_rows_p2, 1)  # 12 DMs - 1 pinned = 11 -> page 2 has 1 row (short last page!)
    y_dm_2 = c.eval("document.querySelector('.conv-group[data-group=\"dm\"] > .conv-group-head .pager-btn[data-pager-dir=\"prev\"]').getBoundingClientRect().top")
    self.assertAlmostEqual(y_dm_1, y_dm_2, delta=0.5)

    # Switch to Projects (also 2 pages) -> pager buttons update live via _d datum (not stale DM callback).
    c.eval("document.querySelector('.conv-seg .seg-btn[data-conv-tab=\"group\"]').click(), true")
    c.wait_for("document.querySelector('.conv-group[data-group=\"group\"] > .conv-group-head .pager-pos')?.textContent === '1/2'", timeout=4)
    y_grp_1 = c.eval("document.querySelector('.conv-group[data-group=\"group\"] > .conv-group-head .pager-btn[data-pager-dir=\"next\"]').getBoundingClientRect().top")
    c.eval("document.querySelector('.conv-group[data-group=\"group\"] > .conv-group-head .pager-btn[data-pager-dir=\"next\"]').click(), true")
    c.wait_for("document.querySelector('.conv-group[data-group=\"group\"] > .conv-group-head .pager-pos')?.textContent === '2/2'", timeout=4)
    self.assertEqual(c.eval("document.querySelectorAll('#conv-group-group > .conv-row').length"), 2)
    y_grp_2 = c.eval("document.querySelector('.conv-group[data-group=\"group\"] > .conv-group-head .pager-btn[data-pager-dir=\"prev\"]').getBoundingClientRect().top")
    self.assertAlmostEqual(y_grp_1, y_grp_2, delta=0.5)
    self.assertEqual(c.eval('S.dmPage'), 2)  # Direct stayed on page 2 while Projects paged independently!

    # Now make ONLY Direct multi-page (archive/remove extra projects so Projects has 1 page):
    # verify .conv-seg keeps exact steady width across Direct <-> Projects on both desktop & 390px phone.
    for p in self.projects[3:]:
      self.owner.call('PATCH', f'/api/v1/projects/{p["id"]}', {'status': 'archived'})
    for width, mobile in ((1440, False), (390, True)):
      with self.subTest(steady_width=width):
        c2 = self._open_page(width=width, height=844 if mobile else 900, mobile=mobile)
        c2.eval("setConvTab('dm'), true")
        c2.wait_for("!!document.querySelector('.conv-group[data-group=\"dm\"] > .conv-group-head .pager')", timeout=4)
        w_dm = c2.eval("document.querySelector('.conv-seg').getBoundingClientRect().width")
        c2.eval("document.querySelector('.conv-seg .seg-btn[data-conv-tab=\"group\"]').click(), true")
        c2.wait_for("!!document.querySelector('.conv-group[data-group=\"group\"] > .conv-group-head .pager-spacer')", timeout=4)
        w_grp = c2.eval("document.querySelector('.conv-seg').getBoundingClientRect().width")
        self.assertAlmostEqual(w_dm, w_grp, delta=0.5, msg=(w_dm, w_grp))
        # Spacer is invisible, aria-hidden, and not matched as a real .pager.
        self.assertEqual(c2.eval("""(() => {
          const sp = document.querySelector('.conv-group-head .pager-spacer');
          return [sp.getAttribute('aria-hidden'), getComputedStyle(sp).visibility, !!document.querySelector('.conv-group[data-group="group"] .pager')];
        })()"""), ['true', 'hidden', False])
        self._assert_clean(c2)

  def test_04_over_ten_pinned_chats_and_zero_pinned_chats(self):
    # (a) > 10 pinned chats (12 pinned): Pinned pager shares the Pinned header row cleanly down to 320px.
    for cid in self.dm_convs[1:]:
      self.owner.call('POST', f'/api/v1/conversations/{cid}/pin', {})
    for width, mobile in ((320, True), (1440, False)):
      with self.subTest(pinned_12=width):
        c = self._open_page(width=width, height=844 if mobile else 900, mobile=mobile)
        c.wait_for("document.querySelector('.conv-group[data-group=\"pinned\"] .pager-pos')?.textContent === '1/2'", timeout=6)
        pm = c.eval("""(() => {
          const head = document.querySelector('.conv-group[data-group="pinned"] > .conv-group-head');
          const tog = head.querySelector('.conv-group-toggle');
          const pg = head.querySelector('.pager');
          const tr = tog.getBoundingClientRect(), pr = pg.getBoundingClientRect();
          const btns = [...pg.querySelectorAll('.pager-btn')].map((b) => {
            const r = b.getBoundingClientRect();
            return { w: r.width, h: r.height };
          });
          const rangeVis = head.querySelector('.list-pager-range')?.getClientRects().length > 0;
          return {
            sameRow: Math.abs((tr.top + tr.height / 2) - (pr.top + pr.height / 2)) <= 4,
            noOverlap: pr.left >= tr.right - 0.5,
            overflow: head.scrollWidth - head.clientWidth,
            btns, rangeVis,
            rows: document.querySelectorAll('#conv-group-pinned > .conv-row').length,
          };
        })()""")
        self.assertTrue(pm['sameRow'], pm)
        self.assertTrue(pm['noOverlap'], pm)
        self.assertLessEqual(pm['overflow'], 1, pm)
        self.assertEqual(pm['rows'], 10, pm)
        if mobile:
          self.assertFalse(pm['rangeVis'], pm)
          for b in pm['btns']:
            self.assertGreaterEqual(b['w'], 44, b)
            self.assertGreaterEqual(b['h'], 44, b)
        c.eval("document.querySelector('.conv-group[data-group=\"pinned\"] .pager-btn[data-pager-dir=\"next\"]').click(), true")
        c.wait_for("document.querySelector('.conv-group[data-group=\"pinned\"] .pager-pos')?.textContent === '2/2'", timeout=4)
        self.assertEqual(c.eval("document.querySelectorAll('#conv-group-pinned > .conv-row').length"), 2)
        self._assert_clean(c)

    # (b) Zero pinned chats: Direct | Projects becomes the first row in #conv-list.
    for cid in self.dm_convs:
      self.owner.call('DELETE', f'/api/v1/conversations/{cid}/pin')
    c0 = self._open_page(width=390, height=844, mobile=True)
    first = c0.eval("""(() => {
      const list = document.getElementById('conv-list');
      const firstChild = list.firstElementChild;
      const seg = list.querySelector('.conv-seg');
      const wrap = document.querySelector('.conv-list-wrap');
      return {
        hasPinned: !!list.querySelector('[data-group="pinned"]'),
        firstGroup: firstChild?.dataset?.group || null,
        segInFirst: !!(firstChild && seg && firstChild.contains(seg)),
        topGap: seg.getBoundingClientRect().top - wrap.getBoundingClientRect().top,
      };
    })()""")
    self.assertFalse(first['hasPinned'], first)
    self.assertEqual(first['firstGroup'], 'dm', first)
    self.assertTrue(first['segInFirst'], first)
    self.assertLessEqual(first['topGap'], 16, first)
    self._assert_clean(c0)

  def test_05_real_guest_login_phone_and_desktop(self):
    # Invite a real Guest with access to all 12 projects (multi-page) plus a DM from an agent.
    code = self.owner.call('POST', '/api/v1/admin/guests/invites', {
      'label': 'alice',
      'project_ids': [p['id'] for p in self.projects],
    })['code']
    guest = board.Http(self.home.base)
    signup = guest.call('POST', '/api/v1/auth/guest/signup', {
      'code': code, 'username': 'alice', 'password': board.PASSWORD,
    })
    self.home.agents['ag00'].call('POST', '/api/v1/messages', {
      'to': signup['user']['principal_id'], 'body': 'Welcome Guest!',
    })

    for width, mobile, theme in ((320, True, 'light'), (390, True, 'dark'), (1440, False, 'light')):
      with self.subTest(width=width, theme=theme):
        c = self._open_page(width=width, height=844 if mobile else 900, theme=theme, mobile=mobile, http=guest)
        self.assertTrue(c.eval('isGuest()'))
        gm = c.eval("""(() => {
          const wrap = document.querySelector('.conv-list-wrap');
          const titleR = wrap.querySelector('.pane-title').getBoundingClientRect();
          const toggles = [...document.querySelectorAll('#conv-list .conv-group-toggle')].map((t) => {
            const tr = t.getBoundingClientRect();
            const cr = t.querySelector('.conv-group-chev').getBoundingClientRect();
            return { group: t.dataset.group, h: tr.height, leftGap: cr.left - tr.left, justify: getComputedStyle(t).justifyContent };
          });
          return {
            hasSeg: !!document.querySelector('.conv-seg'),
            titleW: titleR.width, titleH: titleR.height,
            toggles,
            projPos: document.querySelector('.conv-group[data-group="group"] .pager-pos')?.textContent || null,
            overflow: document.documentElement.scrollWidth - innerWidth,
          };
        })()""")
        self.assertFalse(gm['hasSeg'], gm)
        self.assertEqual(gm['projPos'], '1/2', gm)
        self.assertLessEqual(gm['overflow'], 0, gm)
        self.assertEqual([t['group'] for t in gm['toggles']], ['dm', 'group'], gm)
        if mobile:
          self.assertLessEqual(gm['titleW'], 1.5, gm)
          self.assertLessEqual(gm['titleH'], 1.5, gm)
          for tg in gm['toggles']:
            self.assertNotEqual(tg['justify'], 'center', tg)
            self.assertGreaterEqual(tg['h'], 44, tg)
            self.assertLessEqual(tg['leftGap'], 12, tg)
        else:
          self.assertGreater(gm['titleH'], 14, gm)
        self._assert_clean(c)

  def test_06_keyboard_arrow_navigation_and_hover_a_d_paging(self):
    c = self._open_page(width=1440, height=900, theme='light', mobile=False)
    # 1. ArrowDown from .conv-seg reaches inline pager button, then first DM row; ArrowUp returns.
    c.eval("document.querySelector('.conv-seg .seg-btn[tabindex=\"0\"]').focus(), true")
    self.assertEqual(c.eval("document.activeElement.dataset.convTab"), 'dm')
    _key(c, 'ArrowDown', 'ArrowDown', 40)
    self.assertEqual(c.eval("document.activeElement.dataset.pagerDir"), 'next')
    _key(c, 'ArrowDown', 'ArrowDown', 40)
    self.assertTrue(c.eval("document.activeElement.classList.contains('conv-main') && !!document.activeElement.closest('#conv-group-dm')"))
    _key(c, 'ArrowUp', 'ArrowUp', 38)
    self.assertEqual(c.eval("document.activeElement.dataset.pagerDir"), 'next')
    _key(c, 'ArrowUp', 'ArrowUp', 38)
    self.assertEqual(c.eval("document.activeElement.dataset.convTab"), 'dm')

    # 2. ArrowRight / ArrowLeft on .conv-seg switches Direct <-> Projects repeatedly without stale tab closure.
    _key(c, 'ArrowRight', 'ArrowRight', 39)
    c.wait_for("document.activeElement?.dataset?.convTab === 'group' && document.activeElement.getAttribute('aria-checked') === 'true'", timeout=4)
    _key(c, 'ArrowLeft', 'ArrowLeft', 37)
    c.wait_for("document.activeElement?.dataset?.convTab === 'dm' && document.activeElement.getAttribute('aria-checked') === 'true'", timeout=4)

    # 3. Hover over Direct list and press 'd' / 'a' -> inline pager turns pages cleanly without moving focus.
    c.eval("document.querySelector('.tab[data-tab=\"chats\"]').focus(), true")
    row_pt = c.eval("(() => { const r = document.querySelector('#conv-group-dm .conv-row').getBoundingClientRect(); return [r.left + r.width / 2, r.top + r.height / 2]; })()")
    _move_and_click(c, row_pt[0], row_pt[1], click=False)
    _key(c, 'd', 'KeyD', 68, text='d')
    c.wait_for("document.querySelector('.conv-group[data-group=\"dm\"] > .conv-group-head .pager-pos')?.textContent === '2/2'", timeout=4)
    self.assertEqual(c.eval("document.activeElement.dataset.tab"), 'chats')
    _key(c, 'a', 'KeyA', 65, text='a')
    c.wait_for("document.querySelector('.conv-group[data-group=\"dm\"] > .conv-group-head .pager-pos')?.textContent === '1/2'", timeout=4)
    self.assertEqual(c.eval("document.activeElement.dataset.tab"), 'chats')

    # 4. Hover over Projects list and press 'd' / 'a' -> inline pager turns pages cleanly too.
    c.eval("setConvTab('group'), document.querySelector('.tab[data-tab=\"chats\"]').focus(), true")
    c.wait_for("document.querySelector('.conv-group[data-group=\"group\"] > .conv-group-head .pager-pos')?.textContent === '1/2'", timeout=4)
    grp_pt = c.eval("(() => { const r = document.querySelector('#conv-group-group .conv-row').getBoundingClientRect(); return [r.left + r.width / 2, r.top + r.height / 2]; })()")
    _move_and_click(c, grp_pt[0], grp_pt[1], click=False)
    _key(c, 'd', 'KeyD', 68, text='d')
    c.wait_for("document.querySelector('.conv-group[data-group=\"group\"] > .conv-group-head .pager-pos')?.textContent === '2/2'", timeout=4)
    _key(c, 'a', 'KeyA', 65, text='a')
    c.wait_for("document.querySelector('.conv-group[data-group=\"group\"] > .conv-group-head .pager-pos')?.textContent === '1/2'", timeout=4)
    self._assert_clean(c)


if __name__ == '__main__':
  unittest.main()
