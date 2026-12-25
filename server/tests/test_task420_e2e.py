"""Headless Chromium E2E tests for Task #420 (Mobile UI Overhaul).

Covers all frozen P0/P1 items and edge states across 320/390/420/639/640/1440px
in Light & Dark themes, plus lazy CSS extraction (favorites.css, avatar-editor.css,
quick-switcher.css), button face vs hit-box invariants, and desktop invariance.
"""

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

from cdp import CHROME_REQUIRED, Chrome, find_chrome  # noqa: E402
from qa_board import QAProxy, SeededBoard  # noqa: E402
import qa_shots  # noqa: E402


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task420MobileOverhaulE2E(unittest.TestCase):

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

  def open_page(self, width, height, theme='light', mobile=None):
    is_mobile = (width < 640) if mobile is None else mobile
    c = Chrome().open_page(width, height, mobile=is_mobile, dpr=1)
    self.addCleanup(c.close)
    c.send('Emulation.setDeviceMetricsOverride', {
      'width': width, 'height': height, 'deviceScaleFactor': 1, 'mobile': is_mobile,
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
      el.scrollIntoView({{ block: 'center' }});
      const r = el.getBoundingClientRect();
      return {{ x: r.left + r.width / 2, y: r.top + r.height / 2 }};
    }})()""")
    self.assertIsNotNone(pt, f'missing selector {sel}')
    self.tap_at(c, pt['x'], pt['y'])

  def assert_clean(self, c):
    res = c.eval('({ errs: window.__errs || [], csp: window.__csp || [] })')
    self.assertEqual(res['errs'], [], f'JS errors: {res["errs"]}')
    self.assertEqual(res['csp'], [], f'CSP violations: {res["csp"]}')

  def test_01_topbar_flat_tabs_edge_to_edge_and_theme_toggle(self):
    for width in (320, 390, 420, 639):
      for theme in ('light', 'dark'):
        with self.subTest(width=width, theme=theme):
          c = self.open_page(width, 844, theme=theme)
          m = c.eval("""(() => {
            const tb = document.querySelector('.topbar');
            const lay = document.getElementById('layout');
            const pane = document.getElementById('pane-agents');
            const act = document.querySelector('.topbar .tab.active');
            const actCs = getComputedStyle(act);
            const actB = getComputedStyle(act, '::before');
            const actA = getComputedStyle(act, '::after');
            const tt = document.getElementById('themeToggle');
            const tcs = getComputedStyle(lay);
            const pcs = getComputedStyle(pane);
            return {
              tbH: Math.round(tb.getBoundingClientRect().height),
              overflow: document.documentElement.scrollWidth - innerWidth,
              layPad: [tcs.paddingTop, tcs.paddingRight, tcs.paddingBottom, tcs.paddingLeft],
              paneBd: [pcs.borderTopWidth, pcs.borderRadius],
              actH: Math.round(act.getBoundingClientRect().height),
              actW: Math.round(act.getBoundingClientRect().width),
              actBg: actCs.backgroundColor,
              actFaceBg: actB.backgroundColor,
              actFaceShadow: actB.boxShadow,
              actLineH: actA.height,
              actLineBg: actA.backgroundColor,
              ttHasTrack: !!tt.querySelector('.tt-track'),
              ttHasSun: !!tt.querySelector('.tt-sun'),
              ttHasMoon: !!tt.querySelector('.tt-moon'),
              ttHasKnob: !!tt.querySelector('.tt-knob'),
            };
          })()""")
          self.assertLessEqual(m['tbH'], 91, m)
          self.assertEqual(m['overflow'], 0, m)
          self.assertEqual(m['layPad'], ['0px', '0px', '0px', '0px'], m)
          self.assertEqual(m['paneBd'], ['0px', '0px'], m)
          self.assertEqual(m['actH'], 44, m)
          self.assertGreaterEqual(m['actW'], 44, m)
          self.assertEqual(m['actBg'], 'rgba(0, 0, 0, 0)', m)
          self.assertEqual(m['actFaceBg'], 'rgba(0, 0, 0, 0)', m)
          self.assertEqual(m['actFaceShadow'], 'none', m)
          self.assertEqual(m['actLineH'], '2px', m)
          self.assertNotEqual(m['actLineBg'], 'rgba(0, 0, 0, 0)', m)
          self.assertTrue(m['ttHasTrack'] and m['ttHasSun'] and m['ttHasMoon'] and m['ttHasKnob'], m)

          # Check zero horizontal overflow across all 5 tabs.
          for tab in ('chats', 'projects', 'senate', 'guests', 'agents'):
            c.eval(f"setTab('{tab}'); true")
            c.wait_for(f"document.querySelector('.tab[data-tab=\"{tab}\"]').classList.contains('active')", timeout=5)
            ov = c.eval("document.documentElement.scrollWidth - innerWidth")
            self.assertEqual(ov, 0, (width, theme, tab, ov))
          self.assert_clean(c)

  def test_02_agents_header_states_stacked_quota_and_single_pool_merge(self):
    for width in (320, 390):
      for theme in ('light', 'dark'):
        with self.subTest(width=width, theme=theme):
          c = self.open_page(width, 844, theme=theme)
          c.eval("setTab('agents'); true")
          c.wait_for("document.querySelector('#pane-agents').classList.contains('active')", timeout=5)
          # Switch to Provider view and inject deterministic single-account + multi-account + multi-group pools + Needs you + low quota + long count.
          info = c.eval("""(() => {
            S.view.agentGroupMode = 'provider';
            S.view.expandedProviderIds = [];
            S.view.expandedPoolIds = [];
            S.view.quotaAlertDismissed = [];
            const agents = S.board.agents.filter(a => a.status === 'admitted');
            const mkPool = (id, prov, name, metrics) => ({
              id, provider: prov, label: name, name, pool_kind: 'subscription',
              stale: false, reported_at: Date.now() / 1000 - 30,
              usage: { metrics },
            });
            const pSingle = mkPool(901, 'anthropic', 'Claude Max', [
              { name: 'Weekly', label: 'Week', remaining_pct: 79, resets_at: Date.now() / 1000 + 86400 * 3 },
              { name: '5-hour', label: '5h', remaining_pct: 40, resets_at: Date.now() / 1000 + 7200 },
            ]);
            const pMulti1 = mkPool(902, 'google', 'Google AI Ultra', [
              { group: 'Gemini', name: 'Weekly', label: 'Week', remaining_pct: 82, resets_at: Date.now() / 1000 + 86400 * 2 },
              { group: 'Gemini', name: '5-hour', label: '5h', remaining_pct: 61, resets_at: Date.now() / 1000 + 3600 },
              { group: 'Claude/GPT', name: 'Weekly', label: 'Week', remaining_pct: 7, resets_at: Date.now() / 1000 + 86400 * 2 },
              { group: 'Claude/GPT', name: '5-hour', label: '5h', remaining_pct: 55, resets_at: Date.now() / 1000 + 3600 },
            ]);
            const pMulti2 = mkPool(903, 'google', 'Google AI Pro', [
              { name: 'Weekly', label: 'Week', remaining_pct: 68, resets_at: Date.now() / 1000 + 86400 * 4 },
            ]);
            S.board.pools = [pSingle, pMulti1, pMulti2];
            if (agents[0]) { agents[0].pool = { id: 901 }; agents[0].presence = Object.assign({}, agents[0].presence, { online: true, provider: 'anthropic', model: 'Opus 4.6 (xhigh)' }); }
            if (agents[1]) { agents[1].pool = { id: 902 }; agents[1].presence = Object.assign({}, agents[1].presence, { online: true, provider: 'google', model: 'Gemini 2.5 Pro' }); }
            if (agents[2]) { agents[2].pool = { id: 903 }; agents[2].presence = Object.assign({}, agents[2].presence, { online: true, provider: 'google', model: 'Orchestrator' }); }
            // Also seed a revoked agent for disclosure check.
            S.board.agents.push({ id: 99999, display_name: 'Old Bot', handle: 'oldbot', status: 'revoked', presence: { online: false, provider: 'anthropic' } });
            // Simulate Needs you item.
            S.failed.set(agents[0].id, { at: Date.now() / 1000, convId: 1 });
            renderAgents();
            const head = document.querySelector('#pane-agents .pane-head');
            const title = document.getElementById('agents-title');
            const seg = document.querySelector('#pane-agents .seg');
            const segBtns = [...seg.querySelectorAll('.seg-btn')];
            const rb = document.getElementById('roster-reorder-toggle');
            const rbCs = getComputedStyle(rb, '::before');
            const rbIco = rb.querySelector('.roster-reorder-ico');
            const rbLbl = rb.querySelector('.roster-reorder-lbl');
            const singleSec = document.querySelector('.provider-section[data-provider="anthropic"]');
            const singleHead = singleSec.querySelector('.provider-head');
            const singleIco = singleSec.querySelector('.pool-prov-ico');
            const multiSec = document.querySelector('.provider-section[data-provider="google"]');
            const multiHead = multiSec.querySelector('.provider-head');
            const qShow = document.querySelector('#quota-alert .quota-show');
            const revBtn = document.querySelector('[data-focus="revoked-disclosure"]');
            const models = [...document.querySelectorAll('#roster .agent-model')].map(el => ({
              text: el.textContent,
              truncated: el.scrollWidth > el.clientWidth + 0.5,
            }));
            const rowHs = [...document.querySelectorAll('#roster .agent-row')].map(r => Math.round(r.getBoundingClientRect().height));
            return {
              overflow: document.documentElement.scrollWidth - innerWidth,
              titleW: Math.round(title.getBoundingClientRect().width),
              segW: Math.round(seg.getBoundingClientRect().width),
              segTexts: segBtns.map(b => b.innerText.trim()),
              segTrackH: Math.round(parseFloat(getComputedStyle(seg, '::before').height) || 0),
              segBtnHs: segBtns.map(b => Math.round(b.getBoundingClientRect().height)),
              segFaceHs: segBtns.map(b => Math.round(parseFloat(getComputedStyle(b, '::before').height) || 0)),
              rbBox: [Math.round(rb.getBoundingClientRect().width), Math.round(rb.getBoundingClientRect().height)],
              rbFace: [Math.round(parseFloat(rbCs.width) || 0), Math.round(parseFloat(rbCs.height) || 0)],
              rbIcoDisp: getComputedStyle(rbIco).display,
              rbLblDisp: getComputedStyle(rbLbl).display,
              singleClass: singleSec.classList.contains('is-single-pool'),
              singleHeadDisp: getComputedStyle(singleHead).display,
              singleIcoDisp: getComputedStyle(singleIco).display,
              multiHeadH: Math.round(multiHead.getBoundingClientRect().height),
              qAlertVis: !document.getElementById('quota-alert').hidden,
              qShowH: qShow ? Math.round(qShow.getBoundingClientRect().height) : 0,
              needsVis: !document.getElementById('needs').hidden,
              revH: revBtn ? Math.round(revBtn.getBoundingClientRect().height) : 0,
              headHWithAlert: Math.round(head.getBoundingClientRect().height),
              rowHs,
              models,
            };
          })()""")
          self.assertEqual(info['overflow'], 0, info)
          self.assertLessEqual(info['titleW'], 2, info)
          self.assertEqual(info['segTexts'], ['Machine', 'Provider'], info)
          self.assertEqual(info['segTrackH'], 34, info)
          self.assertEqual(info['segBtnHs'], [44, 44], info)
          self.assertEqual(info['segFaceHs'], [30, 30], info)
          self.assertEqual(info['rbBox'], [44, 44], info)
          self.assertEqual(info['rbFace'], [34, 34], info)
          self.assertEqual(info['rbIcoDisp'], 'block', info)
          self.assertEqual(info['rbLblDisp'], 'none', info)
          self.assertTrue(info['singleClass'], info)
          self.assertEqual(info['singleHeadDisp'], 'none', info)
          self.assertNotEqual(info['singleIcoDisp'], 'none', info)
          self.assertGreaterEqual(info['multiHeadH'], 44, info)
          self.assertTrue(info['qAlertVis'], info)
          self.assertGreaterEqual(info['qShowH'], 44, info)
          self.assertTrue(info['needsVis'], info)
          self.assertGreaterEqual(info['revH'], 44, info)
          self.assertTrue(all(h >= 48 for h in info['rowHs']), info)
          if width == 390:
            self.assertFalse(any(m['truncated'] for m in info['models']), info['models'])

          # Hide alert + Needs you -> measure clean 1-row header height (~45px).
          clean_h = c.eval("""(() => {
            document.getElementById('quota-alert').hidden = true;
            document.getElementById('needs').hidden = true;
            return Math.round(document.querySelector('#pane-agents .pane-head').getBoundingClientRect().height);
          })()""")
          self.assertLessEqual(clean_h, 46, clean_h)

          # Expand single-account pool card -> rail-details opens underneath; expand agent -> control-switch-row >= 44px.
          self.tap_sel(c, '.pool-card[data-pool-id="901"]')
          c.wait_for("!!document.getElementById('pool-details-901')", timeout=5)
          self.tap_sel(c, '.provider-section[data-provider="anthropic"] .agent-main')
          c.wait_for("!!document.querySelector('.provider-section[data-provider=\"anthropic\"] .control-switch-row')", timeout=5)
          sw_h = c.eval("Math.round(document.querySelector('.provider-section[data-provider=\"anthropic\"] .control-switch-row').getBoundingClientRect().height)")
          self.assertGreaterEqual(sw_h, 44, sw_h)

          # Reorder mode ON + long on-demand count.
          c.eval("""(() => {
            document.getElementById('agents-count').textContent = '31/32 online · 1 on-demand';
            setRosterReorderMode(true);
            return true;
          })()""")
          rm = c.eval("""(() => {
            const pane = document.getElementById('pane-agents');
            const rb = document.getElementById('roster-reorder-toggle');
            const singleHead = document.querySelector('.provider-section[data-provider="anthropic"] .provider-head');
            const grip = document.querySelector('#roster .roster-grip');
            return {
              overflow: document.documentElement.scrollWidth - innerWidth,
              isMode: pane.classList.contains('is-reorder-mode'),
              pressed: rb.getAttribute('aria-pressed'),
              lbl: rb.querySelector('.roster-reorder-lbl')?.textContent?.trim(),
              singleHeadDisp: getComputedStyle(singleHead).display,
              gripW: grip ? Math.round(grip.getBoundingClientRect().width) : 0,
              gripH: grip ? Math.round(grip.getBoundingClientRect().height) : 0,
            };
          })()""")
          self.assertEqual(rm['overflow'], 0, rm)
          self.assertTrue(rm['isMode'], rm)
          self.assertEqual((rm['pressed'], rm['lbl']), ('true', 'Done'), rm)
          self.assertNotEqual(rm['singleHeadDisp'], 'none', rm)
          self.assertEqual((rm['gripW'], rm['gripH']), (44, 44), rm)
          self.assert_clean(c)

  def test_03_open_chat_hides_topbar_and_back_unread_badge(self):
    for width in (320, 390, 639):
      for theme in ('light', 'dark'):
        with self.subTest(width=width, theme=theme):
          c = self.open_page(width, 844, theme=theme)
          # Make another chat unread (zero others first so badge equals exactly 3).
          c.eval(f"""(() => {{
            S.convs.forEach(x => x.unread_count = 0);
            const other = S.convs.find(x => x.id !== {self.board.conv['dario']} && !B.isTeam(x));
            if (other) other.unread_count = 3;
            renderTitle();
            return true;
          }})()""")
          self.assertEqual(c.eval("document.documentElement.dataset.chatThread || ''"), '')
          self.assertNotEqual(c.eval("getComputedStyle(document.querySelector('.topbar')).display"), 'none')

          c.eval(f"openConv({self.board.conv['dario']}, {{user:true}})")
          c.wait_for(f"S.msgsConvId === {self.board.conv['dario']} && !!document.getElementById('conv-back')", timeout=8)
          op = c.eval("""(() => {
            const tb = document.querySelector('.topbar');
            const back = document.getElementById('conv-back');
            const badge = back.querySelector('.conv-back-badge');
            return {
              attr: document.documentElement.dataset.chatThread,
              tbDisp: getComputedStyle(tb).display,
              badgeHidden: badge.hidden,
              badgeText: badge.textContent.trim(),
              aria: back.getAttribute('aria-label'),
              overflow: document.documentElement.scrollWidth - innerWidth,
            };
          })()""")
          self.assertEqual(op['attr'], '1', op)
          self.assertEqual(op['tbDisp'], 'none', op)
          self.assertFalse(op['badgeHidden'], op)
          self.assertEqual(op['badgeText'], '3', op)
          self.assertIn('3 unread', op['aria'], op)
          self.assertEqual(op['overflow'], 0, op)

          # Compose cleanly with data-kb="1".
          c.eval("document.documentElement.dataset.kb = '1'; true")
          self.assertEqual(c.eval("getComputedStyle(document.querySelector('.topbar')).display"), 'none')
          c.eval("delete document.documentElement.dataset.kb; true")

          # Back restores .topbar.
          self.tap_sel(c, '#conv-back')
          c.wait_for("document.documentElement.dataset.chatThread === ''", timeout=5)
          self.assertNotEqual(c.eval("getComputedStyle(document.querySelector('.topbar')).display"), 'none')

          # Zero unread in other chats hides badge.
          c.eval("""(() => { S.convs.forEach(x => x.unread_count = 0); renderTitle(); return true; })()""")
          c.eval(f"openConv({self.board.conv['dario']}, {{user:true}})")
          c.wait_for("!!document.getElementById('conv-back')", timeout=5)
          self.assertTrue(c.eval("document.querySelector('#conv-back .conv-back-badge').hidden"))
          self.assert_clean(c)

  def test_04_projects_guests_senate_and_question_alignment(self):
    c = self.open_page(390, 844, theme='light')
    # Projects: single scrolling filter row (measure inside active detail pane).
    c.eval(f"openProjectTab(projectById({self.board.project_id})); true")
    c.wait_for("!!document.querySelector('#pane-projects .proj-detail .filters')", timeout=8)
    pm = c.eval("""(() => {
      const f = document.querySelector('#pane-projects .proj-detail .filters');
      const fcs = getComputedStyle(f);
      const btns = [...f.querySelectorAll('.filter')];
      return {
        overflow: document.documentElement.scrollWidth - innerWidth,
        flexWrap: fcs.flexWrap,
        overflowX: fcs.overflowX,
        filterH: Math.round(f.getBoundingClientRect().height),
        btnHs: btns.map(b => Math.round(b.getBoundingClientRect().height)),
      };
    })()""")
    self.assertEqual(pm['overflow'], 0, pm)
    self.assertEqual(pm['flexWrap'], 'nowrap', pm)
    self.assertEqual(pm['overflowX'], 'auto', pm)
    self.assertLessEqual(pm['filterH'], 46, pm)
    self.assertTrue(all(h == 44 for h in pm['btnHs']), pm)

    # Guests: tightened top + >= 44px permission switches.
    c.eval("setTab('guests'); true")
    c.wait_for("!!document.querySelector('#guest-admin-content .guest-card .guest-row-toggle')", timeout=8)
    self.tap_sel(c, '#guest-admin-content .guest-card .guest-row-toggle')
    c.wait_for("!!document.querySelector('#guest-admin-content .guest-agent-switch')", timeout=8)
    gm = c.eval("""(() => {
      const card = document.querySelector('#guest-admin-content .guest-card');
      const tog = document.querySelector('#guest-admin-content .guest-invite-toggle');
      const sws = [...document.querySelectorAll('#guest-admin-content .guest-agent-switch')];
      return {
        overflow: document.documentElement.scrollWidth - innerWidth,
        cardTop: Math.round(card.getBoundingClientRect().top),
        togW: Math.round(tog.getBoundingClientRect().width),
        swSizes: sws.map(s => [Math.round(s.getBoundingClientRect().width), Math.round(s.getBoundingClientRect().height)]),
        knobSizes: sws.map(s => {
          const k = s.querySelector('.notify-switch').getBoundingClientRect();
          return [Math.round(k.width), Math.round(k.height)];
        }),
      };
    })()""")
    self.assertEqual(gm['overflow'], 0, gm)
    self.assertLess(gm['cardTop'], 360, gm)
    self.assertLess(gm['togW'], 220, gm)
    self.assertTrue(gm['swSizes'] and all(w >= 44 and h >= 44 for w, h in gm['swSizes']), gm)
    self.assertTrue(all(w == 30 and h == 18 for w, h in gm['knobSizes']), gm)

    # Senate: Create one-time invite, 5 cleanup buttons, Manage rules >= 44px hit / 34px face.
    c.eval("setTab('senate'); true")
    c.wait_for("!!document.querySelector('#invite-form button[type=\"submit\"]')", timeout=8)
    sm = c.eval("""(() => {
      const hooksSec = document.getElementById('manage-hooks')?.closest('section');
      const wasHidden = hooksSec ? hooksSec.hidden : false;
      if (hooksSec) hooksSec.hidden = false;
      const sels = ['#invite-form button[type="submit"]', ...document.querySelectorAll('.storage-actions button'), '#manage-hooks'];
      const els = sels.map(x => typeof x === 'string' ? document.querySelector(x) : x).filter(Boolean);
      const out = els.map(el => ({
        txt: el.textContent.trim(),
        cls: el.className,
        h: Math.round(el.getBoundingClientRect().height),
        faceH: Math.round(parseFloat(getComputedStyle(el, '::before').height) || 0),
      }));
      if (hooksSec) hooksSec.hidden = wasHidden;
      return out;
    })()""")
    self.assertGreaterEqual(len(sm), 7, sm)
    for row in sm:
      self.assertEqual(row['h'], 44, row)
      self.assertEqual(row['faceH'], 34, row)

    # Question card .md-q-opt.ctl-face vertical centering (single & multi-line, radio & checkbox).
    qm = c.eval("""(() => {
      const wrap = document.createElement('div');
      wrap.className = 'md-q';
      const mk = (role, checked, txt) => {
        const b = document.createElement('button');
        b.type = 'button';
        b.className = 'md-q-opt ctl-face';
        b.setAttribute('role', role);
        b.setAttribute('aria-checked', checked);
        b.textContent = txt;
        return b;
      };
      wrap.append(
        mk('radio', 'true', 'Short option'),
        mk('checkbox', 'true', 'A longer multi-line checkbox option label that wraps cleanly across two lines at phone width')
      );
      document.body.append(wrap);
      const res = [...wrap.querySelectorAll('.md-q-opt')].map(el => ({
        role: el.getAttribute('role'),
        align: getComputedStyle(el).alignItems,
        h: Math.round(el.getBoundingClientRect().height),
        afterMt: getComputedStyle(el, '::after').marginTop,
      }));
      wrap.remove();
      return res;
    })()""")
    for row in qm:
      self.assertEqual(row['align'], 'center', row)
      self.assertGreaterEqual(row['h'], 44, row)
    self.assert_clean(c)

  def test_05_lazy_css_and_item9_oversized_controls(self):
    c = self.open_page(390, 844, theme='light')
    # Lazy dialog stylesheets stay absent from <head> before opening; quick-switcher.css is first-load (Task #470 1c).
    initial = c.eval("""['favorites.css', 'avatar-editor.css', 'quick-switcher.css']
      .map(f => !!document.querySelector(`link[href*="/static/${f}"]`))""")
    self.assertEqual(initial, [False, False, True], initial)

    # Quick Switcher loads quick-switcher.css.
    self.tap_sel(c, '#qs-open')
    c.wait_for("$('qs-dialog').open && !!document.querySelector('link[href*=\"/static/quick-switcher.css\"]')", timeout=8)
    self.assertEqual(c.eval("document.querySelector('#qs-dialog').scrollWidth <= document.querySelector('#qs-dialog').clientWidth"), True)
    c.eval("$('qs-dialog').close(); true")

    # Avatar editor loads avatar-editor.css; .av-swatch paints 34px face inside 44x44 hit box.
    self.tap_sel(c, '#guest-identity')
    c.wait_for("$('avatar-dialog').open && !!document.querySelector('link[href*=\"/static/avatar-editor.css\"]')", timeout=8)
    self.tap_sel(c, '#av-profile')
    c.wait_for("!!document.querySelector('#av-colors .av-swatch')", timeout=5)
    sw = c.eval("""(() => {
      const icon = document.querySelector('#av-icons .av-swatch');
      const col = document.querySelector('#av-colors .av-swatch:not(.is-auto)');
      const read = (el) => {
        const r = el.getBoundingClientRect();
        const b = getComputedStyle(el, '::before');
        return { box: [Math.round(r.width), Math.round(r.height)], face: [Math.round(parseFloat(b.width)||0), Math.round(parseFloat(b.height)||0)], bg: getComputedStyle(el).backgroundColor, faceBg: b.backgroundColor };
      };
      return { icon: read(icon), col: read(col) };
    })()""")
    for k in ('icon', 'col'):
      self.assertEqual(sw[k]['box'], [44, 44], sw)
      self.assertEqual(sw[k]['face'], [34, 34], sw)
      self.assertEqual(sw[k]['bg'], 'rgba(0, 0, 0, 0)', sw)
      self.assertNotEqual(sw[k]['faceBg'], 'rgba(0, 0, 0, 0)', sw)

    # Return to Account overview and open Favorites -> loads favorites.css before showModal.
    self.tap_sel(c, '#av-back')
    c.wait_for("!$('fav-open').hidden", timeout=5)
    self.tap_sel(c, '#fav-open')
    c.wait_for("$('fav-dialog').open && !!document.querySelector('link[href*=\"/static/favorites.css\"]')", timeout=8)
    self.assertTrue(c.eval("$('fav-dialog').scrollWidth <= $('fav-dialog').clientWidth"))
    c.eval("$('fav-dialog').close(); true")

    # Atrium & Widget Item 9 controls (load atrium.css and widgets.css cleanly and probe exact classes).
    aw = c.eval("""(async () => {
      await Promise.all([LyraLazy.loadCss('atrium.css'), LyraLazy.loadCss('widgets.css')]);
      const box = document.createElement('div');
      const mk = (tag, cls) => { const e = document.createElement(tag); e.className = cls; return e; };
      const gBtn = mk('button', 'atrium-glyph-btn ctl-face is-icon');
      const sBtn = mk('button', 'primary atrium-strip-btn ctl-face');
      const aBtn = mk('button', 'lw-audio-btn lw-audio-primary ctl-face');
      const pBtn = mk('button', 'lw-audio-btn lw-audio-play ctl-face is-icon');
      const pill = mk('div', 'lw-min-pill');
      const rest = mk('button', 'lw-min-restore ctl-face');
      rest.textContent = 'Widget';
      const cls = mk('button', 'lw-min-close ctl-face is-icon');
      cls.textContent = 'x';
      pill.append(rest, cls);
      box.append(gBtn, sBtn, aBtn, pBtn, pill);
      document.body.append(box);
      const read = (el) => {
        const r = el.getBoundingClientRect();
        const b = getComputedStyle(el, '::before');
        return { w: Math.round(r.width), h: Math.round(r.height), fw: Math.round(parseFloat(b.width)||0), fh: Math.round(parseFloat(b.height)||0) };
      };
      const out = { gBtn: read(gBtn), sBtn: read(sBtn), aBtn: read(aBtn), pBtn: read(pBtn), pill: read(pill), rest: read(rest), cls: read(cls) };
      box.remove();
      return out;
    })()""")
    self.assertEqual((aw['gBtn']['w'], aw['gBtn']['h'], aw['gBtn']['fw'], aw['gBtn']['fh']), (44, 44, 34, 34), aw)
    self.assertEqual((aw['sBtn']['h'], aw['sBtn']['fh']), (44, 34), aw)
    self.assertEqual((aw['aBtn']['h'], aw['aBtn']['fh']), (44, 34), aw)
    self.assertEqual((aw['pBtn']['w'], aw['pBtn']['h'], aw['pBtn']['fw'], aw['pBtn']['fh']), (44, 44, 34, 34), aw)
    self.assertEqual((aw['pill']['h'], aw['pill']['fh']), (44, 34), aw)
    self.assertEqual((aw['rest']['h'], aw['rest']['fh']), (44, 34), aw)
    self.assertEqual((aw['cls']['w'], aw['cls']['h'], aw['cls']['fh']), (44, 44, 34), aw)
    self.assert_clean(c)

  def test_06_desktop_640_and_1440_invariance(self):
    for width in (640, 1440):
      with self.subTest(width=width):
        c = self.open_page(width, 900, theme='light', mobile=(width == 640))
        if width < 960:
          c.eval("setTab('agents'); true")
          c.wait_for("document.querySelector('#pane-agents').classList.contains('active')", timeout=5)
        c.eval("""(() => {
          S.view.agentGroupMode = 'provider';
          S.view.expandedProviderIds = [];
          const agents = S.board.agents.filter(a => a.status === 'admitted');
          S.board.pools = [{ id: 901, provider: 'anthropic', label: 'Claude Max', name: 'Claude Max', pool_kind: 'subscription', stale: false, usage: { metrics: [{ name: 'Weekly', label: 'Week', remaining_pct: 79 }] } }];
          if (agents[0]) agents[0].pool = { id: 901 };
          renderAgents();
          return true;
        })()""")
        d = c.eval("""(() => {
          const singleHead = document.querySelector('.provider-section[data-provider="anthropic"] .provider-head');
          const segTexts = [...document.querySelectorAll('#pane-agents .seg-btn')].map(b => b.innerText.trim());
          const rg = document.querySelector('.rail-group');
          const cols = getComputedStyle(rg).gridTemplateColumns.split(' ').filter(Boolean);
          return {
            titleDisp: getComputedStyle(document.getElementById('agents-title')).position,
            segTexts,
            singleHeadDisp: getComputedStyle(singleHead).display,
            colCount: cols.length,
          };
        })()""")
        self.assertNotEqual(d['titleDisp'], 'absolute', d)
        self.assertEqual(d['segTexts'], ['By machine', 'By provider'], d)
        self.assertNotEqual(d['singleHeadDisp'], 'none', d)
        self.assertEqual(d['colCount'], 2, d)
        c.eval(f"openConv({self.board.conv['dario']}, {{user:true}})")
        c.wait_for(f"S.msgsConvId === {self.board.conv['dario']}", timeout=8)
        self.assertNotEqual(c.eval("getComputedStyle(document.querySelector('.topbar')).display"), 'none')
        self.assert_clean(c)

  def test_07_r2_vanished_home_chat_kb_inset_swatches_and_mouse_invariance(self):
    # Item 1a: vanished Home chat (404 on /messages) restores .topbar & exits thread on phone.
    c = self.open_page(390, 844, theme='light')
    target_cid = self.board.conv['dario']
    c.eval(f"openConv({target_cid}, {{user:true}})")
    c.wait_for(f"S.msgsConvId === {target_cid} && document.documentElement.dataset.chatThread === '1'", timeout=8)
    self.assertEqual(c.eval("getComputedStyle(document.querySelector('.topbar')).display"), 'none')
    ev404 = self.proxy.qa.fail_held(f'/api/v1/conversations/{target_cid}/messages', status=404, method='GET', timeout=10)
    ev404.set()
    c.eval(f"loadWindow('limit=25'); true")
    c.wait_for("S.conv === null && document.documentElement.dataset.chatThread === '' && chatsGrid.dataset.view === 'list'", timeout=8)
    self.assertNotEqual(c.eval("getComputedStyle(document.querySelector('.topbar')).display"), 'none')

    # Item 2: simulated 34px bottom safe-area inset leaves 0px bottom padding under data-kb="1".
    c.send('Emulation.setSafeAreaInsetsOverride', {'insets': {'bottom': 34}})
    c.eval("delete document.documentElement.dataset.kb; true")
    c.wait_for("getComputedStyle(document.getElementById('layout')).paddingBottom === '34px'", timeout=5)
    c.eval("document.documentElement.dataset.kb = '1'; true")
    kb_pad = c.eval("""(() => {
      const cs = getComputedStyle(document.getElementById('layout'));
      return [cs.paddingTop, cs.paddingBottom];
    })()""")
    self.assertEqual(kb_pad, ['0px', '0px'], kb_pad)
    c.eval("delete document.documentElement.dataset.kb; true")

    # Item 3: phone .av-swatch reset beats [aria-checked="true"], .is-auto, and .is-custom.
    self.tap_sel(c, '#guest-identity')
    c.wait_for("$('avatar-dialog').open && !!document.querySelector('link[href*=\"/static/avatar-editor.css\"]')", timeout=8)
    self.tap_sel(c, '#av-profile')
    c.wait_for("!!document.querySelector('#av-colors .av-swatch.is-auto')", timeout=5)
    c.eval("""(() => {
      AV.custom = { icon: '★', color: '#123456' };
      AV.draft.icon = '★';
      AV.draft.color = null; // check .is-auto too
      renderAvatarDialog();
      return true;
    })()""")
    sw = c.eval("""(() => {
      const read = (el) => {
        const r = el.getBoundingClientRect();
        const cs = getComputedStyle(el);
        const b = getComputedStyle(el, '::before');
        return {
          box: [Math.round(r.width), Math.round(r.height)],
          face: [Math.round(parseFloat(b.width)||0), Math.round(parseFloat(b.height)||0)],
          hostBg: cs.backgroundColor, hostBgImg: cs.backgroundImage,
          hostShadow: cs.boxShadow, hostOutline: cs.outlineStyle, hostOpacity: cs.opacity,
          faceBgImg: b.backgroundImage, faceShadow: b.boxShadow, faceOutline: b.outlineStyle,
        };
      };
      return {
        checkedAuto: read(document.querySelector('#av-colors .av-swatch.is-auto[aria-checked="true"]')),
        customIconChecked: read(document.querySelector('#av-icons .av-swatch.is-custom[aria-checked="true"]')),
        customCol: read(document.querySelector('#av-colors .av-swatch.is-custom')),
      };
    })()""")
    for k, d in sw.items():
      self.assertEqual(d['box'], [44, 44], (k, d))
      self.assertEqual(d['face'], [34, 34], (k, d))
      self.assertEqual(d['hostBg'], 'rgba(0, 0, 0, 0)', (k, d))
      self.assertEqual(d['hostBgImg'], 'none', (k, d))
      self.assertEqual(d['hostShadow'], 'none', (k, d))
      self.assertEqual(d['hostOutline'], 'none', (k, d))
      self.assertEqual(d['hostOpacity'], '1', (k, d))
    self.assertIn('conic-gradient', sw['checkedAuto']['faceBgImg'], sw['checkedAuto'])
    self.assertNotEqual(sw['checkedAuto']['faceShadow'], 'none', sw['checkedAuto'])
    self.assertNotEqual(sw['customIconChecked']['faceShadow'], 'none', sw['customIconChecked'])
    self.assertEqual(sw['customCol']['faceOutline'], 'dashed', sw['customCol'])
    c.eval("$('avatar-dialog').close(); true")
    self.assert_clean(c)

    # Item 4: >= 640px mouse windows (pointer: fine) stay invariant; 640px coarse keeps 44px.
    for width in (640, 768, 959):
      with self.subTest(mouse_width=width):
        cm = self.open_page(width, 844, theme='light', mobile=False)
        cm.eval(f"""(() => {{
          S.convs.forEach(x => x.unread_count = 0);
          const other = S.convs.find(x => x.id !== {target_cid} && !B.isTeam(x));
          if (other) other.unread_count = 3;
          renderTitle();
          return true;
        }})()""")
        wm = cm.eval("""(async () => {
          await LyraLazy.loadCss('widgets.css');
          const box = document.createElement('div');
          const mk = (tag, cls) => { const e = document.createElement(tag); e.className = cls; return e; };
          const rest = mk('button', 'lw-min-restore'); rest.textContent = 'W';
          const cls = mk('button', 'lw-min-close'); cls.textContent = 'x';
          const ab = mk('button', 'lw-audio-btn'); ab.textContent = 'Play';
          const ap = mk('button', 'lw-audio-btn lw-audio-play'); ap.textContent = '>';
          box.append(rest, cls, ab, ap);
          document.body.append(box);
          const sz = el => [Math.round(el.getBoundingClientRect().width), Math.round(el.getBoundingClientRect().height)];
          const out = { restH: sz(rest)[1], clsSz: sz(cls), abH: sz(ab)[1], apSz: sz(ap) };
          box.remove();
          return out;
        })()""")
        self.assertLessEqual(wm['restH'], 36, wm)
        # On 640-959px mouse, widgets.css keeps base width: 30px (not 44px touch override), while app.css:2010 sets button min-height: 44px.
        self.assertEqual(wm['clsSz'], [30, 44], wm)
        self.assertEqual(wm['abH'], 32, wm)
        self.assertEqual(wm['apSz'], [34, 32], wm)
        cm.eval("setTab('agents'); true")
        cm.wait_for("!!document.querySelector('#roster .agent .agent-main')", timeout=5)
        cm.eval("document.querySelector('#roster .agent .agent-main').click(); true")
        cm.wait_for("!!document.querySelector('#roster .agent-details .control-switch-row')", timeout=5)
        self.assertEqual(cm.eval("getComputedStyle(document.querySelector('#roster .agent-details .control-switch-row')).minHeight"), '30px')
        cm.eval(f"openConv({target_cid}, {{user:true}})")
        cm.wait_for(f"S.msgsConvId === {target_cid} && !!document.getElementById('conv-back')", timeout=8)
        bb = cm.eval("""(() => {
          const b = document.querySelector('#conv-back .conv-back-badge');
          return { disp: b ? getComputedStyle(b).display : 'missing', aria: document.getElementById('conv-back').getAttribute('aria-label') };
        })()""")
        self.assertEqual(bb, {'disp': 'none', 'aria': 'Back to conversations'}, bb)
        self.assert_clean(cm)

    # 640px coarse (tablet touch) keeps 44px on minimized close & agent control switch row.
    ct = self.open_page(640, 844, theme='light', mobile=True)
    ct.eval("setTab('agents'); true")
    ct.wait_for("!!document.querySelector('#roster .agent .agent-main')", timeout=5)
    ct.eval("document.querySelector('#roster .agent .agent-main').click(); true")
    ct.wait_for("!!document.querySelector('#roster .agent-details .control-switch-row')", timeout=5)
    self.assertEqual(ct.eval("getComputedStyle(document.querySelector('#roster .agent-details .control-switch-row')).minHeight"), '44px')
    ct_min = ct.eval("""(async () => {
      await LyraLazy.loadCss('widgets.css');
      const d = document.createElement('button'); d.className = 'lw-min-close'; d.textContent = 'x';
      document.body.append(d); const h = Math.round(d.getBoundingClientRect().height); d.remove(); return h;
    })()""")
    self.assertEqual(ct_min, 44, ct_min)
    self.assert_clean(ct)

  def test_08_r2_cancel_stale_late_favorites_open(self):
    for close_kind in ('button', 'escape'):
      with self.subTest(close_kind=close_kind):
        c = self.open_page(390, 844, theme='dark')
        seen = threading.Event()
        release = self.proxy.qa.hold_next('/static/favorites.css', timeout=10, method='GET', seen=seen)
        try:
          self.tap_sel(c, '#guest-identity')
          c.wait_for("$('avatar-dialog').open && !$('fav-open').hidden", timeout=8)
          c.eval("document.getElementById('fav-open').click(); true")
          self.assertTrue(seen.wait(timeout=5), 'favorites.css request did not start')
          if close_kind == 'button':
            self.tap_sel(c, '#av-account-close')
          else:
            c.send('Input.dispatchKeyEvent', {'type': 'keyDown', 'key': 'Escape', 'code': 'Escape', 'windowsVirtualKeyCode': 27})
            c.send('Input.dispatchKeyEvent', {'type': 'keyUp', 'key': 'Escape', 'code': 'Escape', 'windowsVirtualKeyCode': 27})
          c.wait_for("!$('avatar-dialog').open", timeout=5)
          self.tap_sel(c, '.tab[data-tab="projects"]')
          c.wait_for("currentTab() === 'projects'", timeout=5)
          c.eval("document.querySelector('.tab[data-tab=\"projects\"]').focus(); true")
        finally:
          release.set()
        c.wait_for("!!document.querySelector('link[href*=\"/static/favorites.css\"]')", timeout=8)
        time.sleep(0.25)
        st = c.eval("""({
          favOpen: !!$('fav-dialog')?.open,
          tab: currentTab(),
          aeId: document.activeElement?.id || '',
          aeTab: document.activeElement?.dataset?.tab || '',
          inFav: !!(document.getElementById('fav-dialog')?.contains(document.activeElement)),
        })""")
        self.assertFalse(st['favOpen'], st)
        self.assertEqual(st['tab'], 'projects', st)
        self.assertFalse(st['inFav'], st)
        self.assertEqual(st['aeTab'], 'projects', st)
        self.assert_clean(c)

    # Control: keeping Account open lets delayed favorites.css finish and open #fav-dialog.
    cc = self.open_page(390, 844, theme='light')
    seen2 = threading.Event()
    release2 = self.proxy.qa.hold_next('/static/favorites.css', timeout=10, method='GET', seen=seen2)
    try:
      self.tap_sel(cc, '#guest-identity')
      cc.wait_for("$('avatar-dialog').open && !$('fav-open').hidden", timeout=8)
      cc.eval("document.getElementById('fav-open').click(); true")
      self.assertTrue(seen2.wait(timeout=5), 'favorites.css control request did not start')
      time.sleep(0.2)
    finally:
      release2.set()
    cc.wait_for("$('fav-dialog').open && !$('avatar-dialog').open", timeout=8)
    self.assert_clean(cc)

  def test_09_r2_projects_filter_scroll_preserved(self):
    for width in (320, 390, 420, 639):
      with self.subTest(width=width):
        c = self.open_page(width, 844, theme='light')
        c.eval(f"openProjectTab(projectById({self.board.project_id})); true")
        c.wait_for("!!document.querySelector('#pane-projects .proj-detail .filters')", timeout=8)
        for status in ('done', 'cancelled'):
          c.eval("(() => { const f = document.querySelector('#pane-projects .proj-detail .filters'); f.scrollLeft = f.scrollWidth; return true; })()")
          self.tap_sel(c, f'#pane-projects .proj-detail .filters .filter[data-task-filter="{status}"]')
          c.wait_for(f"document.querySelector('#pane-projects .proj-detail .filters .filter[data-task-filter=\"{status}\"]')?.getAttribute('aria-pressed') === 'true'", timeout=5)
          res = c.eval("""(() => {
            const f = document.querySelector('#pane-projects .proj-detail .filters');
            const a = f.querySelector('.filter[aria-pressed="true"]');
            const fr = f.getBoundingClientRect(), ar = a.getBoundingClientRect();
            return {
              sl: f.scrollLeft, sw: f.scrollWidth, cw: f.clientWidth,
              aLeft: ar.left, aRight: ar.right, fLeft: fr.left, fRight: fr.right,
              winX: window.scrollX, winY: window.scrollY,
            };
          })()""")
          self.assertGreaterEqual(res['aLeft'], res['fLeft'] - 0.5, (width, status, res))
          self.assertLessEqual(res['aRight'], res['fRight'] + 0.5, (width, status, res))
          self.assertEqual((res['winX'], res['winY']), (0, 0), (width, status, res))
        # Also verify project-list .filters preserves scroll & active chip visibility at 320px.
        if width == 320:
          c.eval("S.view.projectView = 'list'; saveView(); renderProjects(); renderTabs(); true")
          c.wait_for("!!document.querySelector('#pane-projects .proj-list .filters')", timeout=5)
          c.eval("(() => { const f = document.querySelector('#pane-projects .proj-list .filters'); f.scrollLeft = f.scrollWidth; return true; })()")
          lbtns = c.eval("document.querySelectorAll('#pane-projects .proj-list .filters .filter').length")
          self.tap_sel(c, f'#pane-projects .proj-list .filters .filter:nth-child({lbtns})')
          c.wait_for(f"document.querySelector('#pane-projects .proj-list .filters .filter:nth-child({lbtns})')?.getAttribute('aria-pressed') === 'true'", timeout=5)
          lres = c.eval("""(() => {
            const f = document.querySelector('#pane-projects .proj-list .filters');
            const a = f.querySelector('.filter[aria-pressed="true"]');
            const fr = f.getBoundingClientRect(), ar = a.getBoundingClientRect();
            return { aLeft: ar.left, aRight: ar.right, fLeft: fr.left, fRight: fr.right, winX: window.scrollX, winY: window.scrollY };
          })()""")
          self.assertGreaterEqual(lres['aLeft'], lres['fLeft'] - 0.5, lres)
          self.assertLessEqual(lres['aRight'], lres['fRight'] + 0.5, lres)
          self.assertEqual((lres['winX'], lres['winY']), (0, 0), lres)
        self.assert_clean(c)

  def _swipe_filters_rtl(self, c, sel):
    m = c.eval(f"""(() => {{
      const f = document.querySelector({json.dumps(sel)});
      if (!f) return null;
      const r = f.getBoundingClientRect();
      return {{ x0: r.right - 20, x1: r.left + 20, y: r.top + r.height / 2, sl: f.scrollLeft }};
    }})()""")
    self.assertIsNotNone(m, f'missing filters strip {sel}')
    steps = 8
    c.send('Input.dispatchTouchEvent', {'type': 'touchStart', 'touchPoints': [{'x': m['x0'], 'y': m['y']}]})
    for i in range(1, steps + 1):
      xi = m['x0'] + (m['x1'] - m['x0']) * (i / steps)
      c.send('Input.dispatchTouchEvent', {'type': 'touchMove', 'touchPoints': [{'x': xi, 'y': m['y']}]})
    c.send('Input.dispatchTouchEvent', {'type': 'touchEnd', 'touchPoints': []})
    c.wait_for(f"document.querySelector({json.dumps(sel)})?.scrollLeft > {m['sl']}", timeout=3)
    time.sleep(0.15)
    return c.eval(f"document.querySelector({json.dumps(sel)}).scrollLeft")

  def _tap_visible_sel(self, c, sel):
    pt = c.eval(f"""(() => {{
      const el = document.querySelector({json.dumps(sel)});
      if (!el) return null;
      const r = el.getBoundingClientRect();
      return {{ x: r.left + r.width / 2, y: r.top + r.height / 2 }};
    }})()""")
    self.assertIsNotNone(pt, f'missing selector {sel}')
    self.tap_at(c, pt['x'], pt['y'])

  def test_11_r3_projects_filter_no_snapback_on_live_redraw(self):
    # Detail pane (390x844): swipe horizontally, trigger live redraw, assert no snap-back.
    c = self.open_page(390, 844, theme='light')
    c.eval(f"openProjectTab(projectById({self.board.project_id})); true")
    c.wait_for("!!document.querySelector('#pane-projects .proj-detail .filters')", timeout=8)
    bar_sel = '#pane-projects .proj-detail .filters'
    geom = c.eval(f"(() => {{ const f = document.querySelector({json.dumps(bar_sel)}); return {{ sw: f.scrollWidth, cw: f.clientWidth }}; }})()")
    self.assertGreater(geom['sw'], geom['cw'] + 20, geom)
    before_sl = self._swipe_filters_rtl(c, bar_sel)
    # Ensure Done is scrolled into view if the strip is wider than one swipe.
    if not c.eval(f"""(() => {{
      const f = document.querySelector({json.dumps(bar_sel)});
      const d = f.querySelector('.filter[data-task-filter="done"]');
      const fr = f.getBoundingClientRect(), dr = d.getBoundingClientRect();
      return dr.left >= fr.left - 0.5 && dr.right <= fr.right + 0.5;
    }})()"""):
      before_sl = self._swipe_filters_rtl(c, bar_sel)
    self.assertGreater(before_sl, 40, before_sl)
    pre = c.eval(f"""(() => {{
      const f = document.querySelector({json.dumps(bar_sel)});
      window.__r3OldBar = f;
      const a = f.querySelector('.filter[data-task-filter="all"]');
      const d = f.querySelector('.filter[data-task-filter="done"]');
      const fr = f.getBoundingClientRect(), ar = a.getBoundingClientRect(), dr = d.getBoundingClientRect();
      return {{ sl: f.scrollLeft, allLeft: ar.left, fLeft: fr.left, fRight: fr.right, dLeft: dr.left, dRight: dr.right }};
    }})()""")
    self.assertLess(pre['allLeft'], pre['fLeft'], pre)
    self.assertGreaterEqual(pre['dLeft'], pre['fLeft'] - 0.5, pre)
    self.assertLessEqual(pre['dRight'], pre['fRight'] + 0.5, pre)

    self.board.owner.call('POST', f'/api/v1/projects/{self.board.project_id}/tasks', {'title': 'Live redraw probe', 'assignee_ids': [self.board.ids['gem']]})
    c.wait_for(f"(() => {{ const f = document.querySelector({json.dumps(bar_sel)}); return !!f && f !== window.__r3OldBar; }})()", timeout=10)
    time.sleep(0.1)
    post = c.eval(f"""(() => {{
      const f = document.querySelector({json.dumps(bar_sel)});
      const a = f.querySelector('.filter[data-task-filter="all"]');
      const d = f.querySelector('.filter[data-task-filter="done"]');
      const fr = f.getBoundingClientRect(), ar = a.getBoundingClientRect(), dr = d.getBoundingClientRect();
      return {{ sl: f.scrollLeft, allLeft: ar.left, fLeft: fr.left, fRight: fr.right, dLeft: dr.left, dRight: dr.right }};
    }})()""")
    self.assertLessEqual(abs(post['sl'] - pre['sl']), 1.5, (pre, post))
    self.assertLess(post['allLeft'], post['fLeft'], post)
    self.assertGreaterEqual(post['dLeft'], post['fLeft'] - 0.5, post)
    self.assertLessEqual(post['dRight'], post['fRight'] + 0.5, post)

    # Tapping Done directly (without scrollIntoView) selects and keeps it in view.
    self._tap_visible_sel(c, f'{bar_sel} .filter[data-task-filter="done"]')
    c.wait_for(f"document.querySelector('{bar_sel} .filter[data-task-filter=\"done\"]')?.getAttribute('aria-pressed') === 'true'", timeout=5)
    done_box = c.eval(f"""(() => {{
      const f = document.querySelector({json.dumps(bar_sel)});
      const a = f.querySelector('.filter[aria-pressed="true"]');
      const fr = f.getBoundingClientRect(), ar = a.getBoundingClientRect();
      return {{ aLeft: ar.left, aRight: ar.right, fLeft: fr.left, fRight: fr.right, winX: window.scrollX, winY: window.scrollY }};
    }})()""")
    self.assertGreaterEqual(done_box['aLeft'], done_box['fLeft'] - 0.5, done_box)
    self.assertLessEqual(done_box['aRight'], done_box['fRight'] + 0.5, done_box)
    self.assertEqual((done_box['winX'], done_box['winY']), (0, 0), done_box)

    # Select Cancelled, toggle list -> detail (strip was hidden), confirm Cancelled is brought into view.
    if not c.eval(f"""(() => {{
      const f = document.querySelector({json.dumps(bar_sel)});
      const x = f.querySelector('.filter[data-task-filter="cancelled"]');
      const fr = f.getBoundingClientRect(), xr = x.getBoundingClientRect();
      return xr.left >= fr.left - 0.5 && xr.right <= fr.right + 0.5;
    }})()"""):
      self._swipe_filters_rtl(c, bar_sel)
    self._tap_visible_sel(c, f'{bar_sel} .filter[data-task-filter="cancelled"]')
    c.wait_for(f"document.querySelector('{bar_sel} .filter[data-task-filter=\"cancelled\"]')?.getAttribute('aria-pressed') === 'true'", timeout=5)
    c.eval("S.view.projectView = 'list'; saveView(); renderProjects(); renderTabs(); true")
    c.wait_for("document.getElementById('projects')?.dataset.view === 'list'", timeout=5)
    c.eval("S.view.projectView = 'detail'; saveView(); renderProjects(); renderTabs(); true")
    c.wait_for("document.getElementById('projects')?.dataset.view === 'detail'", timeout=5)
    re_box = c.eval(f"""(() => {{
      const f = document.querySelector({json.dumps(bar_sel)});
      const a = f.querySelector('.filter[data-task-filter="cancelled"]');
      const fr = f.getBoundingClientRect(), ar = a.getBoundingClientRect();
      return {{ pressed: a.getAttribute('aria-pressed'), aLeft: ar.left, aRight: ar.right, fLeft: fr.left, fRight: fr.right }};
    }})()""")
    self.assertEqual(re_box['pressed'], 'true', re_box)
    self.assertGreaterEqual(re_box['aLeft'], re_box['fLeft'] - 0.5, re_box)
    self.assertLessEqual(re_box['aRight'], re_box['fRight'] + 0.5, re_box)
    self.assert_clean(c)

    # List pane (320x844): swipe horizontally, trigger live board redraw, assert no snap-back, then tap last chip.
    cl = self.open_page(320, 844, theme='light')
    cl.eval("S.view.projectView = 'list'; saveView(); setTab('projects'); true")
    list_sel = '#pane-projects .proj-list .filters'
    cl.wait_for(f"!!document.querySelector({json.dumps(list_sel)})", timeout=8)
    lbefore = self._swipe_filters_rtl(cl, list_sel)
    self.assertGreater(lbefore, 15, lbefore)
    lpre = cl.eval(f"""(() => {{
      const f = document.querySelector({json.dumps(list_sel)});
      window.__r3OldListBar = f;
      return {{ sl: f.scrollLeft, n: f.querySelectorAll('.filter').length }};
    }})()""")
    self.board.owner.call('POST', f'/api/v1/projects/{self.board.project_id}/tasks', {'title': 'Live list redraw probe', 'assignee_ids': [self.board.ids['gem']]})
    cl.wait_for(f"(() => {{ const f = document.querySelector({json.dumps(list_sel)}); return !!f && f !== window.__r3OldListBar; }})()", timeout=10)
    time.sleep(0.1)
    lpost = cl.eval(f"document.querySelector({json.dumps(list_sel)}).scrollLeft")
    self.assertLessEqual(abs(lpost - lpre['sl']), 1.5, (lpre, lpost))
    self._tap_visible_sel(cl, f"{list_sel} .filter:nth-child({lpre['n']})")
    cl.wait_for(f"document.querySelector('{list_sel} .filter:nth-child({lpre['n']})')?.getAttribute('aria-pressed') === 'true'", timeout=5)
    lbox = cl.eval(f"""(() => {{
      const f = document.querySelector({json.dumps(list_sel)});
      const a = f.querySelector('.filter[aria-pressed="true"]');
      const fr = f.getBoundingClientRect(), ar = a.getBoundingClientRect();
      return {{ aLeft: ar.left, aRight: ar.right, fLeft: fr.left, fRight: fr.right, winX: window.scrollX, winY: window.scrollY }};
    }})()""")
    self.assertGreaterEqual(lbox['aLeft'], lbox['fLeft'] - 0.5, lbox)
    self.assertLessEqual(lbox['aRight'], lbox['fRight'] + 0.5, lbox)
    self.assertEqual((lbox['winX'], lbox['winY']), (0, 0), lbox)
    self.assert_clean(cl)


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task420JoinedOrgR2E2E(unittest.TestCase):
  import test_task335_e2e as _t335
  board_click = _t335.Task335E2E.board_click
  board_point = staticmethod(_t335.Task335E2E.board_point)
  _click_and_wait_reload = _t335.Task335E2E._click_and_wait_reload
  _start_tls_server = _t335.Task335E2E._start_tls_server
  _stop_server = _t335.Task335E2E._stop_server
  _setup_partner_org = _t335.Task335E2E._setup_partner_org
  _login_chrome_owner = _t335.Task335E2E._login_chrome_owner
  orgs = _t335.Task335E2E.orgs
  open_thread = _t335.Task335E2E.open_thread
  _base = _t335.Task335E2E
  del _t335

  @classmethod
  def setUpClass(cls):
    cls._base.setUpClass()
    cls.openssl = cls._base.openssl

  def test_10_r2_joined_org_back_unread_and_revoked_chat_exit(self):
    o = self.orgs('t420')
    home, partner, org_id = o['home'], o['partner'], o['partner_org']
    proj_id = partner['e_proj']['id']
    proj_cid = partner['e_proj']['conversation_id']
    gid = partner['guest_pid']
    partner['e_owner'].call('POST', f'/api/v1/conversations/{proj_cid}/messages', {'body': 'Joined project kickoff.'})

    c = Chrome(ignore_cert_errors=True).open_page(390, 844, mobile=True)
    self.addCleanup(c.close)
    self._login_chrome_owner(c, home['base'])
    c.eval("S.convs.forEach(x => x.unread_count = 0); renderTitle(); true")

    # Open joined-org project chat on phone (.topbar hidden).
    self.open_thread(c, org_id, proj_cid)
    c.wait_for("document.documentElement.dataset.chatThread === '1'", timeout=8)
    self.assertEqual(c.eval("getComputedStyle(document.querySelector('.topbar')).display"), 'none')
    self.assertTrue(c.eval("document.querySelector('#ext-thread-view .conv-back .conv-back-badge').hidden"))

    # Item 8: incoming DM in same joined org surfaces unread cue & aria-label on #ext-thread-view .conv-back.
    _, dm = partner['e_agent'].call('POST', '/api/v1/messages', {'to': gid, 'body': 'Unread DM in joined org.'})
    dm_cid = dm['message']['conversation_id']
    c.wait_for("""(() => {
      const btn = document.querySelector('#ext-thread-view .conv-back');
      const b = btn?.querySelector('.conv-back-badge');
      return !!b && !b.hidden && b.textContent.trim() === '1' && btn.classList.contains('has-unread');
    })()""", timeout=10)
    badge = c.eval("""(() => {
      const btn = document.querySelector('#ext-thread-view .conv-back');
      const b = btn.querySelector('.conv-back-badge');
      return {
        hasCls: btn.classList.contains('has-unread'),
        aria: btn.getAttribute('aria-label'),
        hidden: b.hidden, disp: getComputedStyle(b).display, text: b.textContent.trim(),
      };
    })()""")
    self.assertTrue(badge['hasCls'], badge)
    self.assertFalse(badge['hidden'], badge)
    self.assertNotEqual(badge['disp'], 'none', badge)
    self.assertEqual(badge['text'], '1', badge)
    self.assertIn('1 unread', badge['aria'], badge)

    # Opening that joined-org DM marks it read and clears the Back badge.
    c.eval(f"window.LyraFederation.openRemoteConv({org_id}, {dm_cid}); true")
    c.wait_for("""(() => {
      const btn = document.querySelector('#ext-thread-view .conv-back');
      const b = btn?.querySelector('.conv-back-badge');
      return !!b && b.hidden && !btn.classList.contains('has-unread') && btn.getAttribute('aria-label') === 'Back to conversations';
    })()""", timeout=10)
    self.assertEqual(c.eval("document.querySelector('#ext-thread-view .conv-back').getAttribute('aria-label')"), 'Back to conversations')

    # Item 1b (grant removal mid-chat): vanished joined-org chat exits thread and restores .topbar.
    c.eval(f"window.LyraFederation.openRemoteConv({org_id}, {proj_cid}); true")
    c.wait_for(f"document.querySelector('#ext-thread-view')?.dataset.threadKey?.endsWith(':{proj_cid}') && document.documentElement.dataset.chatThread === '1'", timeout=10)
    partner['e_owner'].call('PATCH', f'/api/v1/admin/guests/{gid}', {'project_ids': [], 'task_ids': []})
    c.wait_for("document.documentElement.dataset.chatThread === '' && chatsGrid.dataset.view === 'list'", timeout=12)
    self.assertNotEqual(c.eval("getComputedStyle(document.querySelector('.topbar')).display"), 'none')

    # Item 1b (principal revocation mid-chat): handleSessionInvalidated exits thread and restores .topbar.
    partner['e_owner'].call('PATCH', f'/api/v1/admin/guests/{gid}', {'project_ids': [proj_id], 'task_ids': []})
    c.wait_for("true", timeout=2)
    c.eval(f"window.LyraFederation.openRemoteConv({org_id}, {proj_cid}); true")
    c.wait_for(f"document.querySelector('#ext-thread-view')?.dataset.threadKey?.endsWith(':{proj_cid}') && document.documentElement.dataset.chatThread === '1'", timeout=10)
    partner['e_owner'].call('DELETE', f'/api/v1/admin/guests/{gid}')
    c.wait_for("document.documentElement.dataset.chatThread === '' && chatsGrid.dataset.view === 'list'", timeout=12)
    self.assertNotEqual(c.eval("getComputedStyle(document.querySelector('.topbar')).display"), 'none')


if __name__ == '__main__':
  unittest.main()
