"""Headless Chromium E2E tests for Task #385 Phase 3 (Site-Wide Mobile Button Adoption).

Covers:
  1. 320x844 & 360x844 toolbar stress (Light & Dark):
     - Topbar Row 1 (0 demotions, >=44x44px, 0px overlap) + Row 2 .tabs (44px transparent
       hit box, 34px ::before face, trusted top-edge tap at tab.top + 1 switching tabs
       with zero Row 1 overlap).
     - DM, Project, and Task headers: exact < 380px overflow demotions into #conv-overflow-menu,
       >= 44x44px hit boxes, 0px pairwise overlap, >= 64px title budget, and working menu actions;
       390x844 keeps buttons directly visible without overflow.
  2. Live widget inline (< 380px Dock demotion to openMore) & phone dock (< 640px hidden .lw-i,
     gap: 2px, all 4 dock controls directly accessible at 44x44px with 0px overlap & >= 64px title).
  3. Pinned sheet (#pinned-popover) Float & Unpin touch/edge tap isolation (>= 44x44px outer
     transparent box, 28px ::before compact face, 1px inner edge taps with zero bleed) while
     #pinned-bar + .pinned-bar-float stay untouched per Task #383.
  4. Non-Senate lazy surfaces (Guest admin, Task timeline passive span.tl-chip vs interactive
     button.tl-chip, passive .proj-memory > p, markdown question card ::after check, position:absolute
     sanity, CDP :focus-visible non-clipping in .tabs / .ctl-seg), plus 640x844 & 1440x900 desktop
     invariance and 0/0 JS/CSP errors.
"""

import json
import os
from pathlib import Path
import sys
import unittest

TESTS = Path(__file__).resolve().parent
for _p in (TESTS.parent, TESTS, TESTS / 'js'):
  if str(_p) not in sys.path:
    sys.path.insert(0, str(_p))

from cdp import CHROME_REQUIRED, Chrome, find_chrome  # noqa: E402
from qa_board import QAProxy, SeededBoard  # noqa: E402
import qa_shots  # noqa: E402
import test_task356_e2e as t356  # noqa: E402

STATIC_WIDGET_HTML = '<!doctype html><html><body><p>Synthetic static widget</p></body></html>'


def _overlap_pairs(rects):
  """Return list of (a, b) indices whose rects overlap by > 0.5px on both axes."""
  bad = []
  for i in range(len(rects)):
    a = rects[i]
    for j in range(i + 1, len(rects)):
      b = rects[j]
      ox = min(a['right'], b['right']) - max(a['left'], b['left'])
      oy = min(a['bottom'], b['bottom']) - max(a['top'], b['top'])
      if ox > 0.5 and oy > 0.5:
        bad.append((a.get('label', i), b.get('label', j), round(ox, 2), round(oy, 2)))
  return bad


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task385Phase3ButtonsE2E(unittest.TestCase):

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

  def open_page(self, width, height, theme='light', mobile=None, dpr=1):
    is_mobile = (width < 640) if mobile is None else mobile
    c = Chrome().open_page(width, height, mobile=is_mobile, dpr=dpr)
    self.addCleanup(c.close)
    c.send('Emulation.setDeviceMetricsOverride', {
      'width': width, 'height': height, 'deviceScaleFactor': dpr, 'mobile': is_mobile,
    })
    c.send('Emulation.setEmulatedMedia', {
      'features': [{'name': 'prefers-color-scheme', 'value': theme}],
    })
    if is_mobile:
      c.send('Emulation.setTouchEmulationEnabled', {'enabled': True, 'maxTouchPoints': 5})
    c.send('Page.addScriptToEvaluateOnNewDocument', {
      'source': """
        window.__errs = [];
        window.__csp = [];
        window.addEventListener('error', (e) => window.__errs.push(String(e.message || e.error || e)));
        window.addEventListener('unhandledrejection', (e) => window.__errs.push(String(e.reason || e)));
        document.addEventListener('securitypolicyviolation', (e) => window.__csp.push(e.violatedDirective + ':' + e.blockedURI));
      """,
    })
    qa_shots._start(c, self.proxy.base)
    c.wait_for("!!document.querySelector('#roster .agent') && $('live').classList.contains('on')", timeout=12)
    return c

  def tap_at(self, c, x, y):
    c.send('Input.dispatchTouchEvent', {'type': 'touchStart', 'touchPoints': [{'x': x, 'y': y}]})
    c.send('Input.dispatchTouchEvent', {'type': 'touchEnd', 'touchPoints': []})

  def tap_sel(self, c, sel):
    pt = c.eval(f"""(() => {{
      const el = document.querySelector({json.dumps(sel)});
      if (!el) return null;
      const r = el.getBoundingClientRect();
      return {{ x: r.left + r.width / 2, y: r.top + r.height / 2 }};
    }})()""")
    self.assertIsNotNone(pt, f'missing selector {sel}')
    self.tap_at(c, pt['x'], pt['y'])

  def assert_clean(self, c):
    res = c.eval('({ errs: window.__errs || [], csp: window.__csp || [] })')
    self.assertEqual(res['errs'], [], f'JS errors: {res["errs"]}')
    self.assertEqual(res['csp'], [], f'CSP violations: {res["csp"]}')

  def send_widget(self, cid, mode, title, html=None, public=None):
    body = {
      'html': html if html is not None else (t356.PROBE if mode == 'live' else STATIC_WIDGET_HTML),
      'mode': mode,
      'title': title,
      'summary': f'{title} summary.',
      'height_hint': 140,
    }
    if mode == 'live':
      body['public'] = public if public is not None else {}
    return self.board.agents['dario'].call('POST', f'/api/v1/conversations/{cid}/widgets', body)['message']

  def _measure_conv_header(self, c):
    return c.eval("""(() => {
      const hdr = document.querySelector('#conv-header');
      const title = hdr.querySelector('.who-name') || hdr.querySelector('.conv-who');
      const tr = title ? title.getBoundingClientRect() : { width: 0 };
      const visBtns = [...hdr.querySelectorAll('button')]
        .filter((b) => !b.hidden && getComputedStyle(b).display !== 'none' && b.getClientRects().length > 0)
        .map((b) => {
          const r = b.getBoundingClientRect();
          const cs = getComputedStyle(b);
          const bcs = getComputedStyle(b, '::before');
          return {
            label: b.getAttribute('aria-label') || b.className,
            cls: b.className,
            left: +r.left.toFixed(2),
            right: +r.right.toFixed(2),
            top: +r.top.toFixed(2),
            bottom: +r.bottom.toFixed(2),
            w: +r.width.toFixed(2),
            h: +r.height.toFixed(2),
            bg: cs.backgroundColor,
            faceH: bcs.content !== 'none' ? +(parseFloat(bcs.height) || 0).toFixed(2) : 0,
            isCtl: b.classList.contains('ctl-face'),
          };
        });
      const hiddenOverflow = [...hdr.querySelectorAll('.is-hdr-overflow')]
        .filter((b) => getComputedStyle(b).display === 'none')
        .map((b) => b.getAttribute('aria-label') || b.className);
      const ovBtn = hdr.querySelector('.conv-overflow-btn');
      return {
        overflow: document.documentElement.scrollWidth - innerWidth,
        titleW: +tr.width.toFixed(2),
        visBtns,
        hiddenOverflow,
        ovVisible: !!(ovBtn && getComputedStyle(ovBtn).display !== 'none'),
      };
    })()""")

  # --- 1. 320px & 360px Toolbar Stress + Trusted Top-Edge Tab Taps ------------------------------------------

  def test_01_320_and_360_toolbar_stress_and_top_edge_tab_taps(self):
    for width in (320, 360):
      for theme in ('light', 'dark'):
        with self.subTest(width=width, theme=theme):
          c = self.open_page(width, 844, theme=theme)
          # Topbar Row 1 (0 demotions) + Row 2 (.tabs 44px hit / 34px face, 0px Row 1 overlap)
          top = c.eval("""(() => {
            const row1Ids = ['#qs-open', '#themeToggle', '#guest-identity'];
            const row1 = row1Ids.map((sel) => {
              const el = document.querySelector(sel);
              const r = el.getBoundingClientRect();
              const cs = getComputedStyle(el);
              const bcs = getComputedStyle(el, '::before');
              return {
                label: sel,
                left: +r.left.toFixed(2), right: +r.right.toFixed(2),
                top: +r.top.toFixed(2), bottom: +r.bottom.toFixed(2),
                w: +r.width.toFixed(2), h: +r.height.toFixed(2),
                bg: cs.backgroundColor,
                faceH: sel === '#themeToggle'
                  ? +el.querySelector('.tt-track').getBoundingClientRect().height.toFixed(2)
                  : +(parseFloat(bcs.height) || 0).toFixed(2),
              };
            });
            const tabs = [...document.querySelectorAll('.topbar .tab')]
              .filter((t) => getComputedStyle(t).display !== 'none')
              .map((t) => {
                const r = t.getBoundingClientRect();
                const cs = getComputedStyle(t);
                const bcs = getComputedStyle(t, '::before');
                return {
                  label: t.dataset.tab,
                  left: +r.left.toFixed(2), right: +r.right.toFixed(2),
                  top: +r.top.toFixed(2), bottom: +r.bottom.toFixed(2),
                  w: +r.width.toFixed(2), h: +r.height.toFixed(2),
                  bg: cs.backgroundColor,
                  faceH: +(parseFloat(bcs.height) || 0).toFixed(2),
                };
              });
            return {
              overflow: document.documentElement.scrollWidth - innerWidth,
              row1, tabs,
            };
          })()""")
          self.assertEqual(top['overflow'], 0, top)
          self.assertEqual(len(top['row1']), 3, top['row1'])
          self.assertEqual(len(top['tabs']), 5, top['tabs'])
          for b in top['row1']:
            self.assertGreaterEqual(b['w'], 43.5, b)
            self.assertGreaterEqual(b['h'], 43.5, b)
            self.assertEqual(b['bg'], 'rgba(0, 0, 0, 0)', b)
            self.assertEqual(round(b['faceH']), 30 if b['label'] == '#themeToggle' else 34, b)
          for t in top['tabs']:
            self.assertGreaterEqual(t['w'], 43.5, t)
            self.assertEqual(round(t['h']), 44, t)
            self.assertEqual(round(t['faceH']), 34, t)
            self.assertEqual(t['bg'], 'rgba(0, 0, 0, 0)', t)
          self.assertEqual(_overlap_pairs(top['row1']), [], top['row1'])
          self.assertEqual(_overlap_pairs(top['tabs']), [], top['tabs'])
          max_row1_bottom = max(b['bottom'] for b in top['row1'])
          min_tab_top = min(t['top'] for t in top['tabs'])
          self.assertGreaterEqual(min_tab_top, max_row1_bottom - 0.5, (max_row1_bottom, min_tab_top))

          # Trusted top-edge tap (tab.top + 1) on Projects tab must hit tab, not Row 1, and switch panes.
          proj_tab = next(t for t in top['tabs'] if t['label'] == 'projects')
          edge_x = (proj_tab['left'] + proj_tab['right']) / 2
          edge_y = proj_tab['top'] + 1
          hit_tab = c.eval(f"""(() => {{
            const el = document.elementFromPoint({edge_x}, {edge_y});
            const t = el && el.closest('.tab');
            return t ? t.dataset.tab : (el ? el.id || el.className : null);
          }})()""")
          self.assertEqual(hit_tab, 'projects')
          self.tap_at(c, edge_x, edge_y)
          c.wait_for("document.querySelector('.tab[data-tab=\"projects\"]').classList.contains('active')", timeout=5)
          chats_tab = next(t for t in top['tabs'] if t['label'] == 'chats')
          self.tap_at(c, (chats_tab['left'] + chats_tab['right']) / 2, chats_tab['top'] + 1)
          c.wait_for("document.querySelector('.tab[data-tab=\"chats\"]').classList.contains('active')", timeout=5)

          # DM header: Memory + Widgets demoted to More menu; title >= 64px; 0px overlap.
          c.eval(f"openConv({self.board.conv['dario']}, {{user:true}})")
          c.wait_for(f"S.msgsConvId === {self.board.conv['dario']} && !!document.querySelector('#conv-header .conv-overflow-btn')", timeout=8)
          dm = self._measure_conv_header(c)
          self.assertEqual(dm['overflow'], 0, dm)
          self.assertTrue(dm['ovVisible'], dm)
          self.assertGreaterEqual(dm['titleW'], 64, dm)
          self.assertEqual(_overlap_pairs(dm['visBtns']), [], dm)
          for b in dm['visBtns']:
            self.assertGreaterEqual(b['w'], 43.5, b)
            self.assertGreaterEqual(b['h'], 43.5, b)
          self.tap_sel(c, '#conv-header .conv-overflow-btn')
          c.wait_for("!$('conv-overflow-menu').hidden", timeout=5)
          dm_items = c.eval("""[...document.querySelectorAll('#conv-overflow-menu .ctx-item')].map(b => ({
            text: b.textContent.trim(), h: Math.round(b.getBoundingClientRect().height)
          }))""")
          dm_texts = [it['text'] for it in dm_items]
          self.assertTrue(any('Knowledge' in t or 'Memory' in t for t in dm_texts), dm_items)
          self.assertTrue(any('widget' in t.lower() for t in dm_texts), dm_items)
          self.assertTrue(all(it['h'] >= 44 for it in dm_items), dm_items)
          c.eval("""[...document.querySelectorAll('#conv-overflow-menu .ctx-item')].find(b => b.textContent.toLowerCase().includes('widget')).click(); true""")
          c.wait_for("!!document.querySelector('.lw-live-menu')", timeout=8)
          self.tap_at(c, 10, 10)
          c.wait_for("!document.querySelector('.lw-live-menu')", timeout=5)

          # Project header (Task #395): clean header with More bottom sheet containing Edit project…, Project knowledge & Widgets (inline).
          c.eval(f"openConv({self.board.project_conv}, {{user:true}})")
          c.wait_for(f"S.msgsConvId === {self.board.project_conv} && !!document.querySelector('#conv-header .conv-overflow-btn')", timeout=8)
          proj = self._measure_conv_header(c)
          self.assertEqual(proj['overflow'], 0, proj)
          self.assertTrue(proj['ovVisible'], proj)
          self.assertGreaterEqual(proj['titleW'], 64, proj)
          self.assertEqual(_overlap_pairs(proj['visBtns']), [], proj)
          self.assertFalse(any('chat-edit' in b['cls'] for b in proj['visBtns']), proj['visBtns'])
          for b in proj['visBtns']:
            self.assertGreaterEqual(b['w'], 43.5, b)
            self.assertGreaterEqual(b['h'], 43.5, b)
          self.tap_sel(c, '#conv-header .conv-overflow-btn')
          c.wait_for("!$('conv-overflow-menu').hidden", timeout=5)
          proj_texts = c.eval("[...document.querySelectorAll('#conv-overflow-menu .ctx-item')].map(b => b.textContent.trim())")
          self.assertTrue(any('Edit project' in t for t in proj_texts), proj_texts)
          self.assertTrue(any('Project knowledge' in t for t in proj_texts), proj_texts)
          self.assertTrue(any('widget' in t.lower() for t in proj_texts), proj_texts)
          self.tap_at(c, 10, 10)
          c.wait_for("$('conv-overflow-menu').hidden", timeout=5)

          # Task header (Task #395): clean header with More bottom sheet; Edit task… opens #task-dialog.
          c.eval(f"openConv({self.board.task_conv}, {{user:true}})")
          c.wait_for(f"S.msgsConvId === {self.board.task_conv} && !!document.querySelector('#conv-header .conv-overflow-btn')", timeout=8)
          task = self._measure_conv_header(c)
          self.assertEqual(task['overflow'], 0, task)
          self.assertTrue(task['ovVisible'], task)
          self.assertGreaterEqual(task['titleW'], 64, task)
          self.assertEqual(_overlap_pairs(task['visBtns']), [], task)
          self.assertFalse(any('chat-edit' in b['cls'] for b in task['visBtns']), task['visBtns'])
          for b in task['visBtns']:
            self.assertGreaterEqual(b['w'], 43.5, b)
            self.assertGreaterEqual(b['h'], 43.5, b)
          self.tap_sel(c, '#conv-header .conv-overflow-btn')
          c.wait_for("!$('conv-overflow-menu').hidden", timeout=5)
          task_texts = c.eval("[...document.querySelectorAll('#conv-overflow-menu .ctx-item')].map(b => b.textContent.trim())")
          self.assertTrue(any('Edit task' in t for t in task_texts), task_texts)
          self.assertTrue(any('Project knowledge' in t for t in task_texts), task_texts)
          self.assertTrue(any('widget' in t.lower() for t in task_texts), task_texts)
          c.eval("""[...document.querySelectorAll('#conv-overflow-menu .ctx-item')].find(b => b.textContent.includes('Edit task')).click(); true""")
          c.wait_for("$('task-dialog').open", timeout=8)
          c.eval("$('task-dialog').close(); true")
          self.assert_clean(c)

    # 390px guardrail (Task #395): group header uses More button on phone (< 640px); no .chat-edit / .conv-widgets-btn.
    c390 = self.open_page(390, 844, theme='light')
    c390.eval(f"openConv({self.board.task_conv}, {{user:true}})")
    c390.wait_for(f"S.msgsConvId === {self.board.task_conv}", timeout=8)
    m390 = self._measure_conv_header(c390)
    self.assertTrue(m390['ovVisible'], m390)
    self.assertFalse(any('chat-edit' in b['cls'] for b in m390['visBtns']), m390['visBtns'])
    self.assertFalse(any('conv-widgets-btn' in b['cls'] for b in m390['visBtns']), m390['visBtns'])
    self.assert_clean(c390)

  # --- 2. Live Widget Inline (< 380px Dock demotion) & Phone Dock (all 4 buttons directly accessible) -------

  def test_02_live_widget_inline_320_360_overflow_and_phone_dock(self):
    cid = self.board.conv['dario']
    w = self.send_widget(cid, 'live', 'Synthetic Board')
    wid = w['id']
    card_sel = f'.lw-card[data-widget-mid="{wid}"]'

    for width in (320, 360, 379):
      for theme in ('light', 'dark'):
        with self.subTest(width=width, theme=theme):
          c = self.open_page(width, 844, theme=theme)
          c.eval(f"openConv({cid}, {{user:true}})")
          c.wait_for(f"document.querySelector({json.dumps(card_sel)})?.dataset.state === 'ready'", timeout=12)

          inline = c.eval(f"""(() => {{
            const card = document.querySelector({json.dumps(card_sel)});
            const flt = card.querySelector('.lw-tool.float');
            const title = card.querySelector('.lw-title');
            const vis = [...card.querySelectorAll('.lw-head .lw-tool')]
              .filter((b) => !b.hidden && getComputedStyle(b).display !== 'none')
              .map((b) => {{
                const r = b.getBoundingClientRect();
                const cs = getComputedStyle(b);
                const bcs = getComputedStyle(b, '::before');
                return {{
                  label: b.getAttribute('aria-label') || b.className,
                  left: +r.left.toFixed(2), right: +r.right.toFixed(2),
                  top: +r.top.toFixed(2), bottom: +r.bottom.toFixed(2),
                  w: +r.width.toFixed(2), h: +r.height.toFixed(2),
                  bg: cs.backgroundColor,
                  faceW: +(parseFloat(bcs.width) || 0).toFixed(2),
                  faceH: +(parseFloat(bcs.height) || 0).toFixed(2),
                }};
              }});
            return {{
              overflow: document.documentElement.scrollWidth - innerWidth,
              floatHidden: !flt || getComputedStyle(flt).display === 'none',
              titleW: +title.getBoundingClientRect().width.toFixed(2),
              vis,
            }};
          }})()""")
          self.assertEqual(inline['overflow'], 0, inline)
          self.assertTrue(inline['floatHidden'], inline)
          self.assertGreaterEqual(inline['titleW'], 64, inline)
          self.assertEqual(_overlap_pairs(inline['vis']), [], inline)
          for b in inline['vis']:
            self.assertEqual((round(b['w']), round(b['h'])), (44, 44), b)
            self.assertEqual((round(b['faceW']), round(b['faceH'])), (34, 34), b)
            self.assertEqual(b['bg'], 'rgba(0, 0, 0, 0)', b)

          # Open inline More menu -> Dock at the top must be unclipped in viewport, hit-tested, and docked by real touch.
          self.tap_sel(c, card_sel + ' .lw-tool[aria-label="More"]')
          c.wait_for("!!document.querySelector('.lw-menu')", timeout=5)
          menu_chk = c.eval(f"""(() => {{
            const card = document.querySelector({json.dumps(card_sel)});
            const menu = card.querySelector('.lw-menu');
            const items = [...menu.querySelectorAll('button')];
            const dockBtn = items.find(b => b.textContent.trim() === 'Dock at the top');
            const mr = menu.getBoundingClientRect();
            const br = dockBtn ? dockBtn.getBoundingClientRect() : null;
            const cx = br ? br.left + br.width / 2 : -1;
            const cy = br ? br.top + br.height / 2 : -1;
            const hit = br ? document.elementFromPoint(cx, cy) : null;
            return {{
              inCard: !!menu,
              isPopoverOpen: !!(menu && menu.matches(':popover-open')),
              menuRect: {{ top: +mr.top.toFixed(1), bottom: +mr.bottom.toFixed(1), left: +mr.left.toFixed(1), right: +mr.right.toFixed(1) }},
              btnRect: br ? {{ top: +br.top.toFixed(1), bottom: +br.bottom.toFixed(1), left: +br.left.toFixed(1), right: +br.right.toFixed(1) }} : null,
              cx: +cx.toFixed(1), cy: +cy.toFixed(1),
              hitIsDock: !!(hit && dockBtn && (hit === dockBtn || dockBtn.contains(hit))),
              hitId: hit ? (hit.id || hit.className) : null,
            }};
          }})()""")
          self.assertTrue(menu_chk['inCard'] and menu_chk['isPopoverOpen'], menu_chk)
          self.assertIsNotNone(menu_chk['btnRect'], menu_chk)
          self.assertGreaterEqual(menu_chk['btnRect']['top'], 0, menu_chk)
          self.assertLessEqual(menu_chk['btnRect']['bottom'], 844, menu_chk)
          self.assertGreaterEqual(menu_chk['btnRect']['left'], 0, menu_chk)
          self.assertLessEqual(menu_chk['btnRect']['right'], width + 0.5, menu_chk)
          self.assertTrue(menu_chk['hitIsDock'], menu_chk)
          self.tap_at(c, menu_chk['cx'], menu_chk['cy'])
          c.wait_for(f"document.querySelector({json.dumps(card_sel)})?.classList.contains('is-dock')", timeout=6)
          self.assertFalse(c.eval("!!$('fav-dialog')?.open"))

          # Task #394 Proposal A phone dock header: .lw-i hidden, gap: 4px, left More + 2 right actions (Collapse + Put back) at 44x44px.
          dock = c.eval(f"""(() => {{
            const card = document.querySelector({json.dumps(card_sel)});
            const head = card.querySelector('.lw-head');
            const ico = head.querySelector(':scope > .lw-i');
            const title = head.querySelector('.lw-title');
            const vis = [...head.querySelectorAll('.lw-tool')]
              .filter((b) => !b.hidden && getComputedStyle(b).display !== 'none')
              .map((b) => {{
                const r = b.getBoundingClientRect();
                const cs = getComputedStyle(b);
                const bcs = getComputedStyle(b, '::before');
                return {{
                  label: b.getAttribute('aria-label') || b.className,
                  left: +r.left.toFixed(2), right: +r.right.toFixed(2),
                  top: +r.top.toFixed(2), bottom: +r.bottom.toFixed(2),
                  w: +r.width.toFixed(2), h: +r.height.toFixed(2),
                  bg: cs.backgroundColor,
                  faceW: +(parseFloat(bcs.width) || 0).toFixed(2),
                  faceH: +(parseFloat(bcs.height) || 0).toFixed(2),
                }};
              }});
            return {{
              overflow: document.documentElement.scrollWidth - innerWidth,
              icoHidden: !ico || getComputedStyle(ico).display === 'none',
              headGap: getComputedStyle(head).columnGap,
              titleW: +title.getBoundingClientRect().width.toFixed(2),
              vis,
            }};
          }})()""")
          self.assertEqual(dock['overflow'], 0, dock)
          self.assertTrue(dock['icoHidden'], dock)
          self.assertEqual(dock['headGap'], '4px', dock)
          self.assertEqual(len(dock['vis']), 3, dock)
          self.assertGreaterEqual(dock['titleW'], 64, dock)
          self.assertEqual(_overlap_pairs(dock['vis']), [], dock)
          for b in dock['vis']:
            self.assertEqual((round(b['w']), round(b['h'])), (44, 44), b)
            self.assertEqual((round(b['faceW']), round(b['faceH'])), (34, 34), b)
            self.assertEqual(b['bg'], 'rgba(0, 0, 0, 0)', b)

          # Trusted tap on dock "Put back in the chat" restores focus to visible More (never hidden Float or BODY).
          self.tap_sel(c, card_sel + ' .lw-tool[aria-label="Put back in the chat"]')
          c.wait_for(f"!document.querySelector({json.dumps(card_sel)})?.classList.contains('is-dock')", timeout=5)
          ret = c.eval(f"""(() => {{
            const ae = document.activeElement;
            const card = document.querySelector({json.dumps(card_sel)});
            return {{
              tag: ae ? ae.tagName : null,
              label: ae ? ae.getAttribute('aria-label') : null,
              inCard: !!(card && ae && card.contains(ae)),
              visible: !!(ae && ae.getClientRects().length),
            }};
          }})()""")
          self.assertEqual(ret['tag'], 'BUTTON', ret)
          self.assertEqual(ret['label'], 'More', ret)
          self.assertTrue(ret['inCard'] and ret['visible'], ret)

          # Re-dock via real touch and verify dock More -> Open full view -> Close full view.
          self.tap_sel(c, card_sel + ' .lw-tool[aria-label="More"]')
          c.wait_for("!!document.querySelector('.lw-menu')", timeout=5)
          dxy = c.eval("""(() => {
            const b = [...document.querySelectorAll('.lw-menu button')].find(x => x.textContent.trim() === 'Dock at the top');
            const r = b.getBoundingClientRect();
            return [r.left + r.width / 2, r.top + r.height / 2];
          })()""")
          self.tap_at(c, dxy[0], dxy[1])
          c.wait_for(f"document.querySelector({json.dumps(card_sel)})?.classList.contains('is-dock')", timeout=6)
          self.tap_sel(c, card_sel + ' .lw-tool[aria-label="More"]')
          c.wait_for("!!document.querySelector('.lw-menu [data-lw-act=\"expand\"]')", timeout=5)
          exy = c.eval("""(() => {
            const b = document.querySelector('.lw-menu [data-lw-act="expand"]');
            const r = b.getBoundingClientRect();
            return [r.left + r.width / 2, r.top + r.height / 2];
          })()""")
          self.tap_at(c, exy[0], exy[1])
          c.wait_for(f"document.querySelector({json.dumps(card_sel)})?.classList.contains('is-expanded')", timeout=5)
          self.tap_sel(c, card_sel + ' .lw-tool[aria-label="Close full view"]')
          c.wait_for(f"!document.querySelector({json.dumps(card_sel)})?.classList.contains('is-expanded')", timeout=5)
          self.assert_clean(c)

  # --- 3. Pinned Sheet Float/Unpin Touch Isolation & Pinned Bar Invariance ----------------------------------

  def test_03_pinned_sheet_float_unpin_touch_and_bar_invariance(self):
    cid = self.board.conv['dario']
    w = self.send_widget(cid, 'static', 'Pinned Chart')
    note = self.board.agents['dario'].call('POST', f'/api/v1/conversations/{cid}/messages', {'body': 'Synthetic pinned note.'})['message']
    # Pin note first, then static widget second so the latest pin in #pinned-bar is the widget (exposing .pinned-bar-float).
    self.board.owner.call('PUT', f'/api/v1/conversations/{cid}/pins/{note["id"]}', {})
    self.board.owner.call('PUT', f'/api/v1/conversations/{cid}/pins/{w["id"]}', {})

    for theme in ('light', 'dark'):
      with self.subTest(theme=theme):
        c = self.open_page(390, 844, theme=theme)
        c.eval(f"openConv({cid}, {{user:true}})")
        c.wait_for("!$('pinned-bar').hidden && !!document.querySelector('#pinned-bar .pinned-bar-count')", timeout=10)

        # #pinned-bar + .pinned-bar-float remain untouched per Task #383.
        bar = c.eval("""(() => {
          const b = $('pinned-bar');
          const f = b.querySelector('.pinned-bar-float');
          const br = b.getBoundingClientRect();
          const fr = f.getBoundingClientRect();
          const af = getComputedStyle(f, '::after');
          return { barH: Math.round(br.height), fltH: Math.round(fr.height), afterH: Math.round(parseFloat(af.height) || 0) };
        })()""")
        self.assertEqual(bar['barH'], 44, bar)
        self.assertLessEqual(bar['fltH'], 30, bar)
        self.assertGreaterEqual(bar['afterH'], 44, bar)

        # Open pinned sheet (#pinned-popover) and inspect Float & Unpin controls.
        self.tap_sel(c, '#pinned-bar .pinned-bar-count')
        c.wait_for("!$('pinned-popover').hidden && !!document.querySelector('#pinned-popover .pinned-row-float')", timeout=6)
        sheet = c.eval("""(() => {
          const pop = $('pinned-popover');
          const cls = pop.querySelector('.pinned-pop-close');
          const flt = pop.querySelector('.pinned-row-float');
          const row = flt.closest('.pinned-row');
          const unp = row.querySelector('.pinned-row-unpin');
          const pack = (el) => {
            const r = el.getBoundingClientRect();
            const cs = getComputedStyle(el);
            const bcs = getComputedStyle(el, '::before');
            return {
              left: +r.left.toFixed(2), right: +r.right.toFixed(2),
              top: +r.top.toFixed(2), bottom: +r.bottom.toFixed(2),
              w: +r.width.toFixed(2), h: +r.height.toFixed(2),
              bg: cs.backgroundColor,
              faceH: +(parseFloat(bcs.height) || 0).toFixed(2),
            };
          };
          const fr = flt.getBoundingClientRect();
          const ur = unp.getBoundingClientRect();
          const midY = fr.top + fr.height / 2;
          const hit = (x, y) => {
            const el = document.elementFromPoint(x, y);
            if (!el) return null;
            if (el === flt || flt.contains(el)) return 'float';
            if (el === unp || unp.contains(el)) return 'unpin';
            return el.className;
          };
          return {
            overflow: document.documentElement.scrollWidth - innerWidth,
            close: pack(cls),
            flt: pack(flt),
            unp: pack(unp),
            midY,
            hits: [
              hit(fr.left + fr.width / 2, midY),
              hit(fr.right - 1, midY),
              hit(ur.left + 1, midY),
              hit(ur.left + ur.width / 2, midY),
            ],
          };
        })()""")
        self.assertEqual(sheet['overflow'], 0, sheet)
        self.assertEqual((round(sheet['close']['w']), round(sheet['close']['h'])), (44, 44), sheet['close'])
        self.assertEqual(round(sheet['close']['faceH']), 34, sheet['close'])
        self.assertEqual(sheet['close']['bg'], 'rgba(0, 0, 0, 0)', sheet['close'])
        for btn in (sheet['flt'], sheet['unp']):
          self.assertGreaterEqual(btn['w'], 43.5, btn)
          self.assertEqual(round(btn['h']), 44, btn)
          self.assertEqual(round(btn['faceH']), 28, btn)
          self.assertEqual(btn['bg'], 'rgba(0, 0, 0, 0)', btn)
        self.assertEqual(_overlap_pairs([sheet['flt'], sheet['unp']]), [], sheet)
        self.assertEqual(sheet['hits'], ['float', 'float', 'unpin', 'unpin'], sheet)

        # Trusted touch tap 1px inside Float's right edge -> floats widget without unpinning.
        self.tap_at(c, sheet['flt']['right'] - 1, sheet['midY'])
        c.wait_for(f"!!document.querySelector('.lw-card[data-widget-mid=\"{w['id']}\"].is-dock')", timeout=8)
        self.assertFalse(c.eval("$('pinned-bar').hidden"))
        self.assert_clean(c)

  # --- 4. Lazy Surfaces, Passive Non-Buttons, Position/Focus Sanity & Desktop Invariance --------------------

  def test_04_lazy_surfaces_passive_non_buttons_focus_and_desktop_invariance(self):
    for theme in ('light', 'dark'):
      with self.subTest(viewport='390x844', theme=theme):
        c = self.open_page(390, 844, theme=theme)
        c.send('DOM.enable')
        c.send('CSS.enable')

        # 4a. Focus-ring non-clipping in .tabs & .ctl-seg via CDP CSS.forcePseudoState
        doc_root = c.send('DOM.getDocument', {'depth': 1})['root']['nodeId']
        for sel, parent_sel in (('.topbar .tab[data-tab="chats"]', '.topbar .tabs'), ('#pane-agents .seg-btn', '#pane-agents .seg')):
          nid = c.send('DOM.querySelector', {'nodeId': doc_root, 'selector': sel})['nodeId']
          self.assertGreater(nid, 0, sel)
          c.send('CSS.forcePseudoState', {'nodeId': nid, 'forcedPseudoClasses': ['focus-visible']})
          fchk = c.eval(f"""(() => {{
            const el = document.querySelector({json.dumps(sel)});
            const par = document.querySelector({json.dumps(parent_sel)});
            const b = getComputedStyle(el, '::before');
            const er = el.getBoundingClientRect();
            const pr = par.getBoundingClientRect();
            const insetL = parseFloat(b.left) || 0;
            const insetR = parseFloat(b.right) || 0;
            return {{
              hostOutline: getComputedStyle(el).outlineStyle,
              faceOutlineW: b.outlineWidth,
              faceOutlineStyle: b.outlineStyle,
              faceLeft: +(er.left + insetL).toFixed(2),
              faceRight: +(er.right - insetR).toFixed(2),
              parLeft: +pr.left.toFixed(2),
              parRight: +pr.right.toFixed(2),
            }};
          }})()""")
          c.send('CSS.forcePseudoState', {'nodeId': nid, 'forcedPseudoClasses': []})
          self.assertEqual(fchk['hostOutline'], 'none', (sel, fchk))
          self.assertEqual(fchk['faceOutlineW'], '2px', (sel, fchk))
          self.assertNotEqual(fchk['faceOutlineStyle'], 'none', (sel, fchk))
          self.assertGreaterEqual(fchk['faceLeft'], fchk['parLeft'] - 0.5, (sel, fchk))
          self.assertLessEqual(fchk['faceRight'], fchk['parRight'] + 0.5, (sel, fchk))

        # 4b. Guest admin: .guest-status-seg ctl-seg + .grant-toggle ::after chevron + 16px anti-zoom
        self.tap_sel(c, '.tab[data-tab="guests"]')
        c.wait_for("!!document.querySelector('#guest-admin-content .guest-status-seg')", timeout=8)
        self.tap_sel(c, '#guest-admin-content .guest-invite-toggle')
        c.wait_for("!!document.querySelector('form .grant-project-row .grant-toggle')", timeout=8)
        guest_m = c.eval("""(() => {
          const seg = document.querySelector('#guest-admin-content .guest-status-seg');
          const segBtns = [...seg.querySelectorAll('.seg-btn')];
          const tog = document.querySelector('form .grant-project-row .grant-toggle');
          const srch = document.querySelector('#guest-admin-content .guest-search');
          const trackB = getComputedStyle(seg, '::before');
          const togA = getComputedStyle(tog, '::after');
          const togB = getComputedStyle(tog, '::before');
          return {
            overflow: document.documentElement.scrollWidth - innerWidth,
            segH: Math.round(seg.getBoundingClientRect().height),
            trackH: Math.round(parseFloat(trackB.height) || 0),
            segBtnHs: segBtns.map(b => Math.round(b.getBoundingClientRect().height)),
            segFaceHs: segBtns.map(b => Math.round(parseFloat(getComputedStyle(b, '::before').height) || 0)),
            togBox: [Math.round(tog.getBoundingClientRect().width), Math.round(tog.getBoundingClientRect().height)],
            togFace: [Math.round(parseFloat(togB.width) || 0), Math.round(parseFloat(togB.height) || 0)],
            togChevron: togA.content !== 'none' && parseFloat(togA.borderRightWidth) >= 1.5,
            srchFont: parseFloat(getComputedStyle(srch).fontSize),
          };
        })()""")
        self.assertEqual(guest_m['overflow'], 0, guest_m)
        self.assertEqual((guest_m['segH'], guest_m['trackH']), (44, 34), guest_m)
        self.assertTrue(all(h == 44 for h in guest_m['segBtnHs']), guest_m)
        self.assertTrue(all(h == 30 for h in guest_m['segFaceHs']), guest_m)
        self.assertEqual(guest_m['togBox'], [44, 44], guest_m)
        self.assertEqual(guest_m['togFace'], [34, 34], guest_m)
        self.assertTrue(guest_m['togChevron'], guest_m)
        self.assertGreaterEqual(guest_m['srchFont'], 16.0, guest_m)

        # 4c. Task timeline: passive span.tl-chip compact vs interactive button.tl-chip / .tl-leg-btn / .th-close-x
        c.eval(f"""(() => {{
          const p = projectById({self.board.project_id});
          const t = p.tasks.find(x => (x.history_count || 0) > 0) || p.tasks[0];
          openTaskHistory(p, t);
          return true;
        }})()""")
        c.wait_for("$('task-history-dialog').open && !!document.querySelector('#task-history-dialog .tl-leg-btn')", timeout=10)
        tl = c.eval("""(() => {
          const dlg = $('task-history-dialog');
          const closeX = dlg.querySelector('.th-close-x');
          const leg = dlg.querySelector('.tl-leg-btn');
          const passive = dlg.querySelector('span.tl-chip');
          const btnChip = dlg.querySelector('button.tl-chip');
          return {
            closeBox: [Math.round(closeX.getBoundingClientRect().width), Math.round(closeX.getBoundingClientRect().height)],
            closeFace: Math.round(parseFloat(getComputedStyle(closeX, '::before').height) || 0),
            legH: Math.round(leg.getBoundingClientRect().height),
            legFace: Math.round(parseFloat(getComputedStyle(leg, '::before').height) || 0),
            legBg: getComputedStyle(leg).backgroundColor,
            passiveH: passive ? Math.round(passive.getBoundingClientRect().height) : null,
            btnChipH: btnChip ? Math.round(btnChip.getBoundingClientRect().height) : null,
            btnChipFace: btnChip ? Math.round(parseFloat(getComputedStyle(btnChip, '::before').height) || 0) : null,
          };
        })()""")
        self.assertEqual(tl['closeBox'], [44, 44], tl)
        self.assertEqual(tl['closeFace'], 34, tl)
        self.assertEqual((tl['legH'], tl['legFace']), (44, 28), tl)
        self.assertEqual(tl['legBg'], 'rgba(0, 0, 0, 0)', tl)
        if tl['passiveH'] is not None:
          self.assertLess(tl['passiveH'], 30, tl)
        if tl['btnChipH'] is not None:
          self.assertEqual((tl['btnChipH'], tl['btnChipFace']), (44, 28), tl)
        c.eval("$('task-history-dialog').close(); true")

        # 4d. Passive .proj-memory > p has no 44px button footprint; #new-pill & .staged-image .remove stay absolute
        #     and markdown question card option/submit adopt .ctl-face with ::after checkmark.
        c.eval(f"openConv({self.board.task_conv}, {{user:true}})")
        c.wait_for(f"S.msgsConvId === {self.board.task_conv} && !!document.querySelector('#messages .md-q-opt[role=\"checkbox\"]')", timeout=10)
        misc = c.eval("""(() => {
          const opt = document.querySelector('#messages .md-q-opt[role="checkbox"]');
          const sub = document.querySelector('#messages .md-q-submit');
          opt.click();
          const optB = getComputedStyle(opt, '::before');
          const optA = getComputedStyle(opt, '::after');
          const subB = getComputedStyle(sub, '::before');
          const npPos = getComputedStyle($('new-pill')).position;
          // Synthetic detached-safe check for passive .proj-memory > p and .staged-image .remove position
          const pm = document.createElement('section');
          pm.className = 'proj-memory';
          const p = document.createElement('p');
          p.textContent = 'Loading project memory…';
          pm.appendChild(p);
          const si = document.createElement('span');
          si.className = 'staged-image';
          const rm = document.createElement('button');
          rm.type = 'button';
          rm.className = 'remove';
          si.appendChild(rm);
          document.body.append(pm, si);
          const pmH = Math.round(p.getBoundingClientRect().height);
          const rmPos = getComputedStyle(rm).position;
          const rmBox = [Math.round(rm.getBoundingClientRect().width), Math.round(rm.getBoundingClientRect().height)];
          pm.remove();
          si.remove();
          return {
            optH: Math.round(opt.getBoundingClientRect().height),
            optBg: getComputedStyle(opt).backgroundColor,
            optFaceH: Math.round(parseFloat(optB.height) || 0),
            optCheckAfter: optA.content !== 'none' && optA.order === '-1',
            subH: Math.round(sub.getBoundingClientRect().height),
            subFaceH: Math.round(parseFloat(subB.height) || 0),
            npPos, pmH, rmPos, rmBox,
          };
        })()""")
        self.assertGreaterEqual(misc['optH'], 44, misc)
        self.assertEqual(misc['optBg'], 'rgba(0, 0, 0, 0)', misc)
        self.assertGreaterEqual(misc['optFaceH'], 34, misc)
        self.assertTrue(misc['optCheckAfter'], misc)
        self.assertEqual((misc['subH'], misc['subFaceH']), (44, 34), misc)
        self.assertEqual(misc['npPos'], 'absolute', misc)
        self.assertLess(misc['pmH'], 34, misc)
        self.assertEqual(misc['rmPos'], 'absolute', misc)
        self.assertEqual(misc['rmBox'], [44, 44], misc)
        self.assert_clean(c)

    # 4e. Tablet (640x844) & Desktop (1440x900) invariance
    for width, height, expected_send, expected_tb in ((640, 844, 44, None), (1440, 900, 36, 56)):
      with self.subTest(viewport=f'{width}x{height}'):
        c = self.open_page(width, height, theme='light', mobile=(width == 640))
        c.eval(f"openConv({self.board.conv['dario']}, {{user:true}})")
        c.wait_for(f"S.msgsConvId === {self.board.conv['dario']} && !$('compose-mode').hidden", timeout=10)
        desk = c.eval("""(() => {
          const ov = document.querySelector('#conv-header .conv-overflow-btn');
          const send = $('compose-send');
          const tb = document.querySelector('.topbar');
          return {
            ovDisplay: ov ? getComputedStyle(ov).display : 'none',
            sendH: Math.round(send.getBoundingClientRect().height),
            sendBefore: getComputedStyle(send, '::before').content,
            tbH: Math.round(tb.getBoundingClientRect().height),
          };
        })()""")
        self.assertEqual(desk['ovDisplay'], 'none', desk)
        self.assertEqual(desk['sendH'], expected_send, desk)
        self.assertEqual(desk['sendBefore'], 'none', desk)
        if expected_tb is not None:
          self.assertEqual(desk['tbH'], expected_tb, desk)
        self.assert_clean(c)

  # --- 5. R2 Focus Restoration (<380px ArrowUp, More->Edit->Esc, 379<->380 Resize) & 320px DM Composer -----

  def test_05_r2_focus_restoration_and_320_dm_composer(self):
    c = self.open_page(360, 844, theme='light')
    c.eval(f"openConv({self.board.task_conv}, {{user:true}})")
    c.wait_for(f"S.msgsConvId === {self.board.task_conv} && !!document.querySelector('#conv-header .conv-overflow-btn')", timeout=8)

    # 5a. ArrowUp from #task-strip below 380px must focus a visible header button (never hidden Edit / BODY).
    c.eval("$('task-strip').focus(), true")
    c.send('Input.dispatchKeyEvent', {'type': 'keyDown', 'key': 'ArrowUp', 'code': 'ArrowUp', 'windowsVirtualKeyCode': 38})
    c.send('Input.dispatchKeyEvent', {'type': 'keyUp', 'key': 'ArrowUp', 'code': 'ArrowUp', 'windowsVirtualKeyCode': 38})
    up_res = c.eval("""(() => {
      const ae = document.activeElement;
      return { cls: ae?.className || '', tag: ae?.tagName || '', vis: !!(ae && ae.getClientRects().length) };
    })()""")
    self.assertTrue(any(k in up_res['cls'] for k in ('task-badge-btn', 'conv-overflow-btn')), up_res)
    self.assertTrue(up_res['vis'], up_res)

    # 5b. Task More -> Edit -> Escape restores focus to visible .conv-overflow-btn (never BODY).
    self.tap_sel(c, '#conv-header .conv-overflow-btn')
    c.wait_for("!$('conv-overflow-menu').hidden", timeout=5)
    edit_xy = c.eval("""(() => {
      const b = [...document.querySelectorAll('#conv-overflow-menu .ctx-item')].find(x => x.textContent.includes('Edit task'));
      const r = b.getBoundingClientRect();
      return { x: r.left + r.width / 2, y: r.top + r.height / 2 };
    })()""")
    self.tap_at(c, edit_xy['x'], edit_xy['y'])
    c.wait_for("$('task-dialog').open", timeout=8)
    c.send('Input.dispatchKeyEvent', {'type': 'keyDown', 'key': 'Escape', 'code': 'Escape', 'windowsVirtualKeyCode': 27})
    c.send('Input.dispatchKeyEvent', {'type': 'keyUp', 'key': 'Escape', 'code': 'Escape', 'windowsVirtualKeyCode': 27})
    c.wait_for("!$('task-dialog').open", timeout=5)
    esc_res = c.eval("""(() => {
      const ae = document.activeElement;
      return { cls: ae?.className || '', tag: ae?.tagName || '', vis: !!(ae && ae.getClientRects().length) };
    })()""")
    self.assertIn('conv-overflow-btn', esc_res['cls'], esc_res)
    self.assertTrue(esc_res['vis'], esc_res)

    # 5c. Task #395: 379 <-> 1440 resize with open overflow sheet, focused badge, and closed overflow trigger never drops to BODY.
    def set_w(w, mob):
      c.send('Emulation.setDeviceMetricsOverride', {'width': w, 'height': 844, 'deviceScaleFactor': 1, 'mobile': mob})
      c.eval("window.dispatchEvent(new Event('resize')), true")

    set_w(379, True)
    self.tap_sel(c, '#conv-header .conv-overflow-btn')
    c.wait_for("!$('conv-overflow-menu').hidden", timeout=5)
    set_w(1440, False)
    c.wait_for("$('conv-overflow-menu').hidden", timeout=5)
    r_379_1440 = c.eval("""(() => {
      const ae = document.activeElement;
      return { cls: ae?.className || '', tag: ae?.tagName || '', vis: !!(ae && ae.getClientRects().length) };
    })()""")
    self.assertTrue(any(k in r_379_1440['cls'] for k in ('task-badge-btn', 'conv-search-btn', 'gs-btn')), r_379_1440)
    self.assertTrue(r_379_1440['vis'], r_379_1440)

    # Narrow 1440 -> 379 while closed .task-badge-btn is focused -> stays visible in header (never BODY).
    c.eval("document.querySelector('#conv-header .task-badge-btn')?.focus(), true")
    set_w(379, True)
    r_1440_379 = c.eval("""(() => {
      const ae = document.activeElement;
      return { tag: ae?.tagName || '', inHdr: !!ae?.closest?.('#conv-header'), vis: !!(ae && ae.getClientRects().length) };
    })()""")
    self.assertEqual(r_1440_379['tag'], 'BUTTON', r_1440_379)
    self.assertTrue(r_1440_379['inHdr'] and r_1440_379['vis'], r_1440_379)

    # Widen 379 -> 1440 while closed .conv-overflow-btn trigger is focused -> moves to visible header button (never BODY).
    c.eval("document.querySelector('#conv-header .conv-overflow-btn')?.focus(), true")
    set_w(1440, False)
    r_trig_1440 = c.eval("""(() => {
      const ae = document.activeElement;
      return { tag: ae?.tagName || '', inHdr: !!ae?.closest?.('#conv-header'), vis: !!(ae && ae.getClientRects().length) };
    })()""")
    self.assertEqual(r_trig_1440['tag'], 'BUTTON', r_trig_1440)
    self.assertTrue(r_trig_1440['inHdr'] and r_trig_1440['vis'], r_trig_1440)
    self.assert_clean(c)

    # 5d. 320px DM composer: both 2-mode (queue+jump) and 3-mode armed Steer have 0px overlap, >=44px targets & touch isolation.
    cid = self.board.conv['dario']
    for modes in (['queue', 'jump'], ['queue', 'jump', 'steer']):
      for theme in ('light', 'dark'):
        self.board.agents['dario'].call('POST', '/api/v1/checkin', {
          'instance_id': 'qa-dario', 'modes': modes,
          'capabilities': {'images': True, 'files': True, 'compact': True, 'steer': 'steer' in modes},
        })
        with self.subTest(modes=modes, theme=theme):
          cm = self.open_page(320, 844, theme=theme)
          cm.eval(f"openConv({cid}, {{user:true}})")
          cm.wait_for(f"S.msgsConvId === {cid} && document.querySelectorAll('#compose-mode .seg-btn').length === {len(modes)}", timeout=10)
          # Trusted touch on Jump (2-mode) or Steer (3-mode) must select mode without triggering Send.
          target_mode = 'steer' if 'steer' in modes else 'jump'
          self.tap_sel(cm, f'#compose-mode [data-mode="{target_mode}"]')
          cm.wait_for(f"document.querySelector('#compose-mode [data-mode=\"{target_mode}\"]')?.getAttribute('aria-checked') === 'true'", timeout=5)
          comp = cm.eval("""(() => {
            const left = document.querySelector('.composer-left');
            const boxes = [...document.querySelectorAll('#compose-attach, #compose-mode button, #compose-send')].map(b => {
              const r = b.getBoundingClientRect();
              return { label: b.id || b.dataset.mode, txt: b.textContent.trim(),
                left: +r.left.toFixed(2), right: +r.right.toFixed(2),
                top: +r.top.toFixed(2), bottom: +r.bottom.toFixed(2),
                w: +r.width.toFixed(2), h: +r.height.toFixed(2) };
            });
            return {
              docOverflow: document.documentElement.scrollWidth - innerWidth,
              leftOverflow: left.scrollWidth - left.clientWidth,
              sending: !!S.sending,
              sendTxt: $('compose-send').textContent.trim(),
              boxes,
            };
          })()""")
          self.assertEqual(comp['docOverflow'], 0, comp)
          self.assertLessEqual(comp['leftOverflow'], 0, comp)
          self.assertFalse(comp['sending'], comp)
          self.assertEqual(_overlap_pairs(comp['boxes']), [], comp)
          self.assertLessEqual(comp['boxes'][-1]['right'], 320.5, comp)
          for b in comp['boxes']:
            self.assertGreaterEqual(b['w'], 43.5, b)
            self.assertGreaterEqual(b['h'], 43.5, b)
          if 'steer' in modes:
            self.assertEqual(comp['sendTxt'], '⚡ Send', comp)
          self.assert_clean(cm)

  # --- 6. R2 640px/Tablet Invariance, 600-639px Boundary & Active #compose-error Keyboard Fit --------------

  def test_06_r2_640_invariance_tablet_icons_and_kb_error_notice(self):
    # 6a. Exact 640px has zero half-switched roster-head-btn / steer-mode rules; 620px (< 640px) enables phone primitives;
    #     800px fine preserves exact live sizes on .pinned-pop-close (30px), .cleanup-x (30px), .th-download-svg (34px).
    self.board.agents['dario'].call('POST', '/api/v1/checkin', {
      'instance_id': 'qa-dario', 'modes': ['queue', 'jump', 'steer'],
      'capabilities': {'images': True, 'files': True, 'compact': True, 'steer': True},
    })
    c640 = self.open_page(640, 844, theme='light', mobile=False)
    c640.send('Emulation.setEmulatedMedia', {'features': [{'name': 'pointer', 'value': 'fine'}]})
    c640.eval(f"openConv({self.board.conv['dario']}, {{user:true}})")
    c640.wait_for("document.querySelectorAll('#compose-mode .seg-btn').length === 3", timeout=8)
    m640 = c640.eval("""(async () => {
      for (const href of ['/static/comments.css', '/static/widgets.css']) {
        if (!document.querySelector(`link[href^="${href}"]`)) {
          await new Promise((res, rej) => {
            const l = document.createElement('link'); l.rel = 'stylesheet'; l.href = href;
            l.onload = res; l.onerror = () => rej(new Error(href)); document.head.append(l);
          });
        }
      }
      const segBtn = document.querySelector('#compose-mode .seg-btn');
      const segCs = getComputedStyle(segBtn);
      const rb = document.querySelector('#pane-agents .roster-head-btn');
      const rbCs = getComputedStyle(rb);
      const probe = document.createElement('div');
      probe.innerHTML = '<div class="comment-composer-bar"><button class="primary solid comment-send-btn ctl-face">Send</button></div>'
        + '<div class="lw-min-bar"><button class="lw-min-close ctl-face is-icon">x</button></div>';
      document.body.append(probe);
      const cBtn = probe.querySelector('.comment-composer-bar button');
      const mClose = probe.querySelector('.lw-min-close');
      const out = {
        segMinH: segCs.minHeight, segPadT: segCs.paddingTop, segFont: segCs.fontSize,
        segBefore: getComputedStyle(segBtn, '::before').content,
        rbPadL: rbCs.paddingLeft, rbBefore: getComputedStyle(rb, '::before').content,
        commentBtnH: Math.round(cBtn.getBoundingClientRect().height),
        commentBtnBefore: getComputedStyle(cBtn, '::before').content,
        minCloseH: Math.round(mClose.getBoundingClientRect().height),
        minCloseBefore: getComputedStyle(mClose, '::before').content,
      };
      probe.remove();
      return out;
    })()""")
    self.assertEqual(m640['segMinH'], '36px', m640)
    self.assertEqual(m640['segBefore'], 'none', m640)
    self.assertEqual(m640['rbBefore'], 'none', m640)
    self.assertAlmostEqual(float(m640['rbPadL'].rstrip('px')), 4.8, delta=0.6, msg=m640)
    self.assertEqual((m640['commentBtnH'], m640['commentBtnBefore']), (28, 'none'), m640)
    self.assertEqual((m640['minCloseH'], m640['minCloseBefore']), (44, 'none'), m640)
    self.assert_clean(c640)

    c620 = self.open_page(620, 844, theme='light', mobile=True)
    c620.eval(f"openConv({self.board.conv['dario']}, {{user:true}})")
    c620.wait_for("document.querySelectorAll('#compose-mode .seg-btn').length === 3", timeout=8)
    m620 = c620.eval("""(async () => {
      for (const href of ['/static/comments.css', '/static/widgets.css']) {
        if (!document.querySelector(`link[href^="${href}"]`)) {
          await new Promise((res, rej) => {
            const l = document.createElement('link'); l.rel = 'stylesheet'; l.href = href;
            l.onload = res; l.onerror = () => rej(new Error(href)); document.head.append(l);
          });
        }
      }
      const segBtn = document.querySelector('#compose-mode .seg-btn');
      const dis = $('compose-error-dismiss');
      $('compose-error').textContent = 'Synthetic notice';
      $('compose-error-wrap').hidden = false;
      const dr = dis.getBoundingClientRect();
      const db = getComputedStyle(dis, '::before');
      const probe = document.createElement('div');
      probe.innerHTML = '<div class="comment-composer-bar"><button class="primary solid comment-send-btn ctl-face">Send</button></div>'
        + '<div class="lw-min-bar"><button class="lw-min-close ctl-face is-icon">x</button></div>';
      document.body.append(probe);
      const cBtn = probe.querySelector('.comment-composer-bar button');
      const mClose = probe.querySelector('.lw-min-close');
      const out = {
        segH: Math.round(segBtn.getBoundingClientRect().height),
        segFaceH: Math.round(parseFloat(getComputedStyle(segBtn, '::before').height) || 0),
        disBox: [Math.round(dr.width), Math.round(dr.height)],
        disFace: [Math.round(parseFloat(db.width) || 0), Math.round(parseFloat(db.height) || 0)],
        disBg: getComputedStyle(dis).backgroundColor,
        commentBtnH: Math.round(cBtn.getBoundingClientRect().height),
        commentBtnFaceH: Math.round(parseFloat(getComputedStyle(cBtn, '::before').height) || 0),
        minCloseH: Math.round(mClose.getBoundingClientRect().height),
        minCloseFaceH: Math.round(parseFloat(getComputedStyle(mClose, '::before').height) || 0),
      };
      probe.remove();
      return out;
    })()""")
    self.assertEqual((m620['segH'], m620['segFaceH']), (44, 30), m620)
    self.assertEqual(m620['disBox'], [44, 44], m620)
    self.assertEqual(m620['disFace'], [34, 34], m620)
    self.assertEqual(m620['disBg'], 'rgba(0, 0, 0, 0)', m620)
    self.assertEqual((m620['commentBtnH'], m620['commentBtnFaceH']), (44, 34), m620)
    self.assertEqual((m620['minCloseH'], m620['minCloseFaceH']), (44, 34), m620)
    self.assert_clean(c620)

    c800 = self.open_page(800, 844, theme='light', mobile=False)
    c800.send('Emulation.setEmulatedMedia', {'features': [{'name': 'pointer', 'value': 'fine'}]})
    t800 = c800.eval("""(async () => {
      for (const href of ['/static/senate.css', '/static/task-gantt.css']) {
        if (!document.querySelector(`link[href^="${href}"]`)) {
          await new Promise((res, rej) => {
            const l = document.createElement('link'); l.rel = 'stylesheet'; l.href = href;
            l.onload = res; l.onerror = () => rej(new Error(href)); document.head.append(l);
          });
        }
      }
      const box = document.createElement('div');
      box.innerHTML = '<div class="pinned-popover"><button class="icon-btn pinned-pop-close">x</button></div>'
        + '<div class="cleanup-card"><button class="icon-btn cleanup-x">x</button></div>'
        + '<div class="th-head"><button class="icon-btn th-download-svg">d</button></div>';
      document.body.append(box);
      const sz = (sel) => { const r = box.querySelector(sel).getBoundingClientRect(); return [Math.round(r.width), Math.round(r.height)]; };
      const out = { pinClose: sz('.pinned-pop-close'), cleanupX: sz('.cleanup-x'), thDl: sz('.th-download-svg') };
      box.remove();
      return out;
    })()""")
    self.assertEqual(t800['pinClose'], [30, 30], t800)
    self.assertEqual(t800['cleanupX'][0], 30, t800)
    self.assertEqual(t800['thDl'][0], 34, t800)
    self.assert_clean(c800)

    # 6b. Active #compose-error notice under Task #386 keyboard-fit (portrait 390x420 & 155px landscape minimal).
    for label, vw, vh, kb_h, fit, exp_dis_h, min_msgs in (
      ('portrait-kb', 390, 844, 420, '', 44, 180),
      ('landscape-narrow-minimal', 580, 320, 155, 'minimal', 28, 20),
      ('landscape-wide-minimal', 844, 390, 155, 'minimal', 28, 20),
    ):
      with self.subTest(kb_case=label):
        ck = self.open_page(vw, vh, theme='light', mobile=True)
        ck.eval(f"openConv({self.board.task_conv}, {{user:true}})")
        ck.wait_for(f"S.msgsConvId === {self.board.task_conv}", timeout=10)
        kb = ck.eval(f"""(() => {{
          document.documentElement.dataset.kb = '1';
          if ({json.dumps(fit)}) document.documentElement.dataset.kbFit = {json.dumps(fit)};
          else delete document.documentElement.dataset.kbFit;
          document.documentElement.style.setProperty('--app-top', '0px');
          document.documentElement.style.setProperty('--app-h', '{kb_h}px');
          $('compose-error').textContent = 'Synthetic delivery error notice.';
          $('compose-error-wrap').hidden = false;
          const comp = $('composer').getBoundingClientRect();
          const msgs = $('messages').getBoundingClientRect();
          const dis = $('compose-error-dismiss');
          const dr = dis.getBoundingClientRect();
          const cx = dr.left + dr.width / 2, cy = dr.top + dr.height / 2;
          const hit = document.elementFromPoint(cx, cy);
          return {{
            msgsH: +msgs.height.toFixed(1),
            compH: +comp.height.toFixed(1),
            disW: Math.round(dr.width), disH: Math.round(dr.height),
            disBottom: +dr.bottom.toFixed(1),
            cx: +cx.toFixed(1), cy: +cy.toFixed(1),
            hitOk: !!(hit && dis.contains(hit)),
          }};
        }})()""")
        self.assertGreaterEqual(kb['msgsH'], min_msgs, kb)
        self.assertEqual((kb['disW'], kb['disH']), (44, exp_dis_h), kb)
        self.assertLessEqual(kb['disBottom'], kb_h + 0.5, kb)
        self.assertTrue(kb['hitOk'], kb)
        self.tap_at(ck, kb['cx'], kb['cy'])
        ck.wait_for("$('compose-error-wrap').hidden", timeout=5)
        self.assert_clean(ck)

  # --- 7. R3 Widget Resize Focus (379<->380), In-Menu Wheel Scroll & DPR-3 Composer 44x44 Corners ----------

  def test_07_r3_widget_resize_wheel_and_dpr3_composer_corners(self):
    cid = self.board.conv['dario']
    w = self.send_widget(cid, 'live', 'Synthetic Board R3')
    wid = w['id']
    card_sel = f'.lw-card[data-widget-mid="{wid}"]'

    # 7a. Widget resize focus preservation (379 -> 380 Dock-focused & non-Dock-focused, and 380 -> 379 Float-focused)
    #     plus in-menu wheel scrolling (stays open & scrolls) and outside-wheel dismissal (restores focus to More).
    c = self.open_page(379, 520, theme='light', mobile=True)
    c.eval(f"openConv({cid}, {{user:true}})")
    c.wait_for(f"document.querySelector({json.dumps(card_sel)})?.dataset.state === 'ready'", timeout=12)

    def wait_stable_tap(page, sel):
      page.wait_for(f"""(() => {{
        const el = document.querySelector({json.dumps(sel)});
        if (!el) return false;
        const r = el.getBoundingClientRect();
        if (r.width < 1 || r.height < 1 || r.top < 0 || r.bottom > innerHeight) return false;
        const cx = r.left + r.width / 2, cy = r.top + r.height / 2;
        const hit = document.elementFromPoint(cx, cy);
        if (!hit || (hit !== el && !el.contains(hit))) return false;
        const prev = el.__t385Prev;
        el.__t385Prev = [cx, cy];
        return !!(prev && Math.abs(prev[0] - cx) < 0.5 && Math.abs(prev[1] - cy) < 0.5);
      }})()""", timeout=6)
      pt = page.eval(f"""(() => {{
        const el = document.querySelector({json.dumps(sel)});
        const r = el.getBoundingClientRect();
        const cx = r.left + r.width / 2, cy = r.top + r.height / 2;
        const hit = document.elementFromPoint(cx, cy);
        return {{ x: cx, y: cy, hitOk: !!(hit && (hit === el || el.contains(hit))) }};
      }})()""")
      self.assertTrue(pt['hitOk'], (sel, pt))
      self.tap_at(page, pt['x'], pt['y'])

    def set_dim(width, height=520):
      c.send('Emulation.setDeviceMetricsOverride', {'width': width, 'height': height, 'deviceScaleFactor': 1, 'mobile': True})
      c.eval("window.dispatchEvent(new Event('resize')), true")

    # 379 -> 380 with "Dock at the top" focused inside .lw-menu -> transfers focus to visible W.floatBtn (never BODY).
    wait_stable_tap(c, card_sel + ' .lw-tool[aria-label="More"]')
    c.wait_for("!!document.querySelector('.lw-menu')", timeout=5)
    self.assertEqual(c.eval("document.activeElement?.textContent?.trim()"), 'Dock at the top')
    set_dim(380)
    c.wait_for("!document.querySelector('.lw-menu')", timeout=5)
    f_dock = c.eval(f"""(() => {{
      const ae = document.activeElement;
      const card = document.querySelector({json.dumps(card_sel)});
      return {{ cls: ae?.className || '', tag: ae?.tagName || '', inCard: !!(card && ae && card.contains(ae)), vis: !!(ae && ae.getClientRects().length) }};
    }})()""")
    self.assertEqual(f_dock['tag'], 'BUTTON', f_dock)
    self.assertIn('float', f_dock['cls'], f_dock)
    self.assertTrue(f_dock['inCard'] and f_dock['vis'], f_dock)

    # 380 -> 379 while inline W.floatBtn has focus and becomes display:none -> transfers focus to visible More (never BODY).
    set_dim(379)
    f_more = c.eval(f"""(() => {{
      const ae = document.activeElement;
      const card = document.querySelector({json.dumps(card_sel)});
      return {{ label: ae?.getAttribute?.('aria-label') || '', tag: ae?.tagName || '', inCard: !!(card && ae && card.contains(ae)), vis: !!(ae && ae.getClientRects().length) }};
    }})()""")
    self.assertEqual(f_more['tag'], 'BUTTON', f_more)
    self.assertEqual(f_more['label'], 'More', f_more)
    self.assertTrue(f_more['inCard'] and f_more['vis'], f_more)

    # 379 -> 380 with a non-Dock item focused inside .lw-menu -> restores focus to visible More (never BODY).
    wait_stable_tap(c, card_sel + ' .lw-tool[aria-label="More"]')
    c.wait_for("!!document.querySelector('.lw-menu')", timeout=5)
    c.eval("""(() => {
      const b = [...document.querySelectorAll('.lw-menu button')].find(x => x.textContent.includes('Copy link'));
      if (b) b.focus();
      return !!b;
    })()""")
    set_dim(380)
    c.wait_for("!document.querySelector('.lw-menu')", timeout=5)
    f_nondock = c.eval("""(() => {
      const ae = document.activeElement;
      return { label: ae?.getAttribute?.('aria-label') || '', tag: ae?.tagName || '', vis: !!(ae && ae.getClientRects().length) };
    })()""")
    self.assertEqual(f_nondock['tag'], 'BUTTON', f_nondock)
    self.assertEqual(f_nondock['label'], 'More', f_nondock)
    self.assertTrue(f_nondock['vis'], f_nondock)

    # In-menu wheel scroll at 379x520: wheel inside tall .lw-menu keeps menu open and scrolls; wheel outside closes & restores More.
    set_dim(379, 520)
    wait_stable_tap(c, card_sel + ' .lw-tool[aria-label="More"]')
    c.wait_for("!!document.querySelector('.lw-menu')", timeout=5)
    mgeom = c.eval("""(() => {
      const m = document.querySelector('.lw-menu');
      const r = m.getBoundingClientRect();
      return {
        cx: +(r.left + r.width / 2).toFixed(1),
        cy: +(r.top + r.height / 2).toFixed(1),
        left: +r.left.toFixed(1),
        scrollH: m.scrollHeight,
        clientH: m.clientHeight,
        scrollTop0: m.scrollTop,
      };
    })()""")
    # Dispatch wheel inside .lw-menu (must NOT dismiss it; tall menu scrolls cleanly).
    c.send('Input.dispatchMouseEvent', {
      'type': 'mouseWheel', 'x': mgeom['cx'], 'y': mgeom['cy'], 'deltaX': 0, 'deltaY': 120,
    })
    if mgeom['scrollH'] > mgeom['clientH'] + 2:
      c.wait_for("(document.querySelector('.lw-menu')?.scrollTop || 0) > 0", timeout=4)
    after_in_wheel = c.eval("""(() => {
      const m = document.querySelector('.lw-menu');
      return { open: !!m, scrollTop: m ? m.scrollTop : -1, scrollH: m ? m.scrollHeight : 0, clientH: m ? m.clientHeight : 0 };
    })()""")
    self.assertTrue(after_in_wheel['open'], (mgeom, after_in_wheel))
    self.assertGreater(after_in_wheel['scrollH'], after_in_wheel['clientH'] + 2, after_in_wheel)
    self.assertGreater(after_in_wheel['scrollTop'], mgeom['scrollTop0'], after_in_wheel)

    # Dispatch wheel on #messages OUTSIDE .lw-menu -> closes menu and restores focus to visible More (never BODY).
    out_pt = c.eval("""(() => {
      const msgs = $('messages').getBoundingClientRect();
      const mr = document.querySelector('.lw-menu').getBoundingClientRect();
      const xs = [msgs.right - 6, msgs.left + 6, Math.min(msgs.right - 12, mr.right + 12), msgs.left + 12];
      const ys = [msgs.top + 8, msgs.top + Math.min(60, msgs.height / 2), msgs.bottom - 8];
      for (const y of ys) {
        for (const x of xs) {
          const hit = document.elementFromPoint(x, y);
          if (hit && $('messages').contains(hit) && !hit.closest('.lw-menu') && hit.tagName !== 'IFRAME') {
            return { x: +x.toFixed(1), y: +y.toFixed(1) };
          }
        }
      }
      return { x: +(msgs.right - 6).toFixed(1), y: +(msgs.top + 8).toFixed(1) };
    })()""")
    c.send('Input.dispatchMouseEvent', {
      'type': 'mouseWheel', 'x': out_pt['x'], 'y': out_pt['y'], 'deltaX': 0, 'deltaY': 60,
    })
    c.wait_for("!document.querySelector('.lw-menu')", timeout=5)
    f_out = c.eval("""(() => {
      const ae = document.activeElement;
      return { label: ae?.getAttribute?.('aria-label') || '', tag: ae?.tagName || '', vis: !!(ae && ae.getClientRects().length) };
    })()""")
    self.assertEqual(f_out['tag'], 'BUTTON', f_out)
    self.assertEqual(f_out['label'], 'More', f_out)
    self.assertTrue(f_out['vis'], f_out)
    self.assert_clean(c)

    # 7a-fallback. With __LYRA_FORCE_NO_MOVE_BEFORE = true (W.stageInline inside .lw-stage, W.inlineAnchor inside #messages):
    #     wheel inside .lw-menu keeps it open & scrolls; wheel on #messages outside .lw-menu dismisses & restores focus to More.
    cf = self.open_page(379, 520, theme='light', mobile=True)
    cf.eval("window.__LYRA_FORCE_NO_MOVE_BEFORE = true; true")
    cf.eval(f"openConv({cid}, {{user:true}})")
    cf.wait_for(f"document.querySelector({json.dumps(card_sel)})?.dataset.state === 'ready'", timeout=12)
    # Trigger stageInline topology via Dock -> Put back (just like Safari without moveBefore).
    wait_stable_tap(cf, card_sel + ' .lw-tool[aria-label="More"]')
    cf.wait_for("!!document.querySelector('.lw-menu')", timeout=5)
    dpt = cf.eval("""(() => {
      const b = [...document.querySelectorAll('.lw-menu button')].find(x => x.textContent.trim() === 'Dock at the top');
      const r = b.getBoundingClientRect();
      return [r.left + r.width / 2, r.top + r.height / 2];
    })()""")
    self.tap_at(cf, dpt[0], dpt[1])
    cf.wait_for(f"document.querySelector({json.dumps(card_sel)})?.classList.contains('is-dock')", timeout=6)
    wait_stable_tap(cf, card_sel + ' .lw-tool[aria-label="Put back in the chat"]')
    cf.wait_for(f"document.querySelector({json.dumps(card_sel)})?.classList.contains('is-stage-inline')", timeout=6)
    topo = cf.eval(f"""(() => {{
      const card = document.querySelector({json.dumps(card_sel)});
      const W = card && card._lw;
      return {{
        stageInline: !!(W && W.stageInline),
        cardInStage: !!card?.closest('#widget-stage, .lw-stage'),
        cardInMsgs: !!card?.closest('#messages'),
        anchorInMsgs: !!(W && W.inlineAnchor && W.inlineAnchor.closest('#messages')),
      }};
    }})()""")
    self.assertEqual(topo, {'stageInline': True, 'cardInStage': True, 'cardInMsgs': False, 'anchorInMsgs': True}, topo)
    wait_stable_tap(cf, card_sel + ' .lw-tool[aria-label="More"]')
    cf.wait_for("!!document.querySelector('.lw-menu')", timeout=5)
    fmg = cf.eval("""(() => {
      const m = document.querySelector('.lw-menu');
      const r = m.getBoundingClientRect();
      return { cx: +(r.left + r.width / 2).toFixed(1), cy: +(r.top + r.height / 2).toFixed(1), scrollH: m.scrollHeight, clientH: m.clientHeight };
    })()""")
    cf.send('Input.dispatchMouseEvent', {
      'type': 'mouseWheel', 'x': fmg['cx'], 'y': fmg['cy'], 'deltaX': 0, 'deltaY': 120,
    })
    if fmg['scrollH'] > fmg['clientH'] + 2:
      cf.wait_for("(document.querySelector('.lw-menu')?.scrollTop || 0) > 0", timeout=4)
    self.assertTrue(cf.eval("!!document.querySelector('.lw-menu')"))
    fout_pt = cf.eval("""(() => {
      const msgs = $('messages').getBoundingClientRect();
      const mr = document.querySelector('.lw-menu').getBoundingClientRect();
      const xs = [msgs.right - 6, msgs.left + 6, Math.min(msgs.right - 12, mr.right + 12), msgs.left + 12];
      const ys = [msgs.top + 8, msgs.top + Math.min(60, msgs.height / 2), msgs.bottom - 8];
      for (const y of ys) {
        for (const x of xs) {
          const hit = document.elementFromPoint(x, y);
          if (hit && $('messages').contains(hit) && !hit.closest('.lw-menu') && hit.tagName !== 'IFRAME') {
            return { x: +x.toFixed(1), y: +y.toFixed(1) };
          }
        }
      }
      return { x: +(msgs.right - 6).toFixed(1), y: +(msgs.top + 8).toFixed(1) };
    })()""")
    cf.send('Input.dispatchMouseEvent', {
      'type': 'mouseWheel', 'x': fout_pt['x'], 'y': fout_pt['y'], 'deltaX': 0, 'deltaY': 60,
    })
    cf.wait_for("!document.querySelector('.lw-menu')", timeout=5)
    ff_out = cf.eval("""(() => {
      const ae = document.activeElement;
      return { label: ae?.getAttribute?.('aria-label') || '', tag: ae?.tagName || '', vis: !!(ae && ae.getClientRects().length) };
    })()""")
    self.assertEqual(ff_out['tag'], 'BUTTON', ff_out)
    self.assertEqual(ff_out['label'], 'More', ff_out)
    self.assertTrue(ff_out['vis'], ff_out)
    self.assert_clean(cf)

    # 7b. DPR 3 trusted corner tap probes (cx +- 21.5, cy +- 21.5) across 320/360/390x844 in 3-mode DM composer:
    #     36/36 mode corner hits (Queue/Jump/Break x 4 corners x 3 widths) + Send/Attach corner hit-tests,
    #     outer border-radius: 0px while ::before visual faces keep rounded 10px / pill radii.
    corner_hits = 0
    for width in (320, 360, 390):
      self.board.agents['dario'].call('POST', '/api/v1/checkin', {
        'instance_id': 'qa-dario', 'modes': ['queue', 'jump', 'steer'],
        'capabilities': {'images': True, 'files': True, 'compact': True, 'steer': True},
      })
      with self.subTest(dpr3_width=width):
        cm = self.open_page(width, 844, theme='light', mobile=True, dpr=3)
        cm.eval(f"openConv({cid}, {{user:true}})")
        cm.wait_for(f"S.msgsConvId === {cid} && document.querySelectorAll('#compose-mode .seg-btn').length === 3", timeout=10)
        radii = cm.eval("""(() => {
          const check = (sel) => {
            const el = document.querySelector(sel);
            return {
              hostR: getComputedStyle(el).borderTopLeftRadius,
              faceR: getComputedStyle(el, '::before').borderTopLeftRadius,
            };
          };
          return {
            attach: check('#compose-attach'),
            queue: check('#compose-mode [data-mode="queue"]'),
            jump: check('#compose-mode [data-mode="jump"]'),
            steer: check('#compose-mode [data-mode="steer"]'),
            send: check('#compose-send'),
          };
        })()""")
        for k, v in radii.items():
          self.assertEqual(v['hostR'], '0px', (width, k, v))
          self.assertGreaterEqual(float(v['faceR'].rstrip('px')), 9.5, (width, k, v))

        # Check all 4 corners (cx +- 21.5, cy +- 21.5) on Queue, Jump, Break with real DPR-3 trusted touches.
        for mode in ('jump', 'queue', 'steer'):
          # Start from a different mode so every tap proves a real state transition.
          reset_to = 'queue' if mode != 'queue' else 'jump'
          for dx in (-21.5, 21.5):
            for dy in (-21.5, 21.5):
              cm.eval(f"pickMode({json.dumps(reset_to)}, false), true")
              pt = cm.eval(f"""(() => {{
                const b = document.querySelector('#compose-mode [data-mode="{mode}"]');
                const r = b.getBoundingClientRect();
                const x = r.left + r.width / 2 + ({dx});
                const y = r.top + r.height / 2 + ({dy});
                const hit = document.elementFromPoint(x, y);
                return {{ x, y, hitOk: !!(hit && (hit === b || b.contains(hit))), hitCls: hit ? hit.className : null }};
              }})()""")
              self.assertTrue(pt['hitOk'], (width, mode, dx, dy, pt))
              self.tap_at(cm, pt['x'], pt['y'])
              cm.wait_for(f"document.querySelector('#compose-mode [data-mode=\"{mode}\"]')?.getAttribute('aria-checked') === 'true'", timeout=5)
              if mode != 'steer':
                self.assertEqual(cm.eval("document.querySelector('#compose-mode [data-mode=\"steer\"]')?.getAttribute('aria-checked')"), 'false')
              else:
                self.assertEqual(cm.eval("$('compose-send').textContent.trim()"), '⚡ Send')
              corner_hits += 1
        # Reset back to queue so Break is never left armed, and verify Send + Attach 4 corners hit directly.
        cm.eval("pickMode('queue', false), true")
        send_attach = cm.eval("""(() => {
          const out = {};
          for (const sel of ['#compose-attach', '#compose-send']) {
            const b = document.querySelector(sel);
            const r = b.getBoundingClientRect();
            const pts = [[-21.5, -21.5], [21.5, -21.5], [-21.5, 21.5], [21.5, 21.5],
              [-(r.width/2 - 0.5), -(r.height/2 - 0.5)], [r.width/2 - 0.5, r.height/2 - 0.5]];
            out[sel] = pts.map(([dx, dy]) => {
              const hit = document.elementFromPoint(r.left + r.width / 2 + dx, r.top + r.height / 2 + dy);
              return !!(hit && (hit === b || b.contains(hit)));
            });
          }
          return out;
        })()""")
        self.assertEqual(send_attach['#compose-attach'], [True] * 6, (width, send_attach))
        self.assertEqual(send_attach['#compose-send'], [True] * 6, (width, send_attach))
        # Tap all 4 (cx +- 21.5, cy +- 21.5) corners of #compose-send with a draft (intercepting submit) -> 4/4 real corner hits.
        cm.eval("""(() => {
          $('compose-body').value = 'Synthetic corner tap check';
          $('compose-body').dispatchEvent(new Event('input', { bubbles: true }));
          window.__sendClicks = 0;
          $('composer').addEventListener('submit', (ev) => { ev.preventDefault(); ev.stopImmediatePropagation(); window.__sendClicks += 1; }, true);
          return !$('compose-send').disabled;
        })()""")
        for dx, dy in ((-21.5, -21.5), (21.5, -21.5), (-21.5, 21.5), (21.5, 21.5)):
          pt = cm.eval(f"""(() => {{
            const r = $('compose-send').getBoundingClientRect();
            return {{ x: r.left + r.width / 2 + ({dx}), y: r.top + r.height / 2 + ({dy}) }};
          }})()""")
          self.tap_at(cm, pt['x'], pt['y'])
        cm.wait_for("window.__sendClicks === 4", timeout=5)
        self.assertEqual(cm.eval("document.querySelector('#compose-mode [data-mode=\"steer\"]')?.getAttribute('aria-checked')"), 'false')
        self.assert_clean(cm)
    self.assertEqual(corner_hits, 36)

    # 7c. >= 640px invariance: composer buttons keep exact rounded host border-radius untouched.
    cd = self.open_page(640, 844, theme='light', mobile=False)
    cd.eval(f"openConv({cid}, {{user:true}})")
    cd.wait_for(f"S.msgsConvId === {cid} && document.querySelectorAll('#compose-mode .seg-btn').length === 3", timeout=10)
    r640 = cd.eval("""(() => ({
      attach: getComputedStyle($('compose-attach')).borderTopLeftRadius,
      seg: getComputedStyle(document.querySelector('#compose-mode .seg-btn')).borderTopLeftRadius,
      send: getComputedStyle($('compose-send')).borderTopLeftRadius,
    }))()""")
    self.assertEqual(r640['attach'], '10px', r640)
    self.assertGreaterEqual(float(r640['seg'].rstrip('px')), 100.0, r640)
    self.assertGreaterEqual(float(r640['send'].rstrip('px')), 100.0, r640)
    self.assert_clean(cd)


if __name__ == '__main__':
  unittest.main()
