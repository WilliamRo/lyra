"""Isolated headless Chromium E2E tests for Task #394 Part A:
  - Item 1: Chats tab pill overflow fix (app.css) — 320/360/390px Light & Dark, >= 4px inner clearance between
    every visible badge (#tab-unread, #tab-mentions, #tab-questions, #tab-ext-unread) and .tab.active::before inner
    border edge, unclipped first/last tab focus-visible outlines inside .tabs, and desktop >= 640px invariance.
  - Item 2: Mobile widget header / dock / Full View Proposal A (widgets.js, widgets.css) — dedicated .has-phone-menu
    & .is-phone-menu classes (zero desktop bleed), top-left 44x44 widget-icon menu (34px --hover resting face,
    --btn-primary-bg open, left-aligned menu), max 2 right dock actions (Collapse + tinted Put back/Close; Full View
    in menu), single round 34px x button in Full View (Dock at top in menu; Peter's unanchored staged Full View exit
    never closes runtime), .lw-badge.live-only 7px accent dot on dock/Full View (Reconnecting/Error/Ended stay text),
    640-959px no-hover touch tablet 44x44 dock parity, MutationObserver 0/0 guard, and 1440px desktop invariance.

Strictly synthetic fixtures only.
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
from cdp import Chrome  # noqa: E402

WIDGET_HTML = (
  '<!doctype html><html><body style="margin:0;padding:8px;font-family:sans-serif">'
  '<p>Synthetic Task 394 Part A probe</p>'
  '</body></html>'
)


def _overlap_pairs(boxes):
  bad = []
  for i in range(len(boxes)):
    for j in range(i + 1, len(boxes)):
      a, b = boxes[i], boxes[j]
      if a['right'] - b['left'] > 0.5 and b['right'] - a['left'] > 0.5 and a['bottom'] - b['top'] > 0.5 and b['bottom'] - a['top'] > 0.5:
        bad.append((a['label'], b['label']))
  return bad


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task394PartAE2E(unittest.TestCase):
  def setUp(self):
    self.home = board.SeededBoard()
    self.addCleanup(self.home.close)
    self.home.seed()
    self.conv = self.home.task_conv
    self.other_conv = self.home.conv['dario']

  def _send_widget(self, title='Synthetic Mobile Probe', mode='live', conv_id=None, ended=False, priv=False):
    cid = conv_id or self.conv
    payload = {
      'html': WIDGET_HTML,
      'mode': mode,
      'title': title,
      'summary': f'Summary for {title}.',
      'height_hint': 200,
      'public': {'n': 1},
    }
    if priv:
      owner_pid = self.home.owner.call('GET', '/api/v1/auth/me')['user']['principal_id']
      payload['private_states'] = {str(owner_pid): {'secret': 'synthetic'}}
    msg = self.home.agents['dario'].call('POST', f'/api/v1/conversations/{cid}/widgets', payload)['message']
    if ended and mode == 'live':
      st = self.home.agents['dario'].call('GET', f'/api/v1/messages/{msg["id"]}/widget')
      self.home.agents['dario'].call('PATCH', f'/api/v1/messages/{msg["id"]}/widget', {
        'expected_rev': st['rev'], 'ended': True, 'summary': f'{title} ended.',
      })
    return msg

  def _pin_atrium(self, msg, label):
    rev = self.home.owner.call('GET', '/api/v1/atrium')['rev']
    self.home.owner.call('POST', '/api/v1/atrium/ops', {
      'expected_rev': rev,
      'ops': [{'op': 'pin', 'widget_message_id': msg['id'], 'label': label}],
    })

  def _open_page(self, w=390, h=844, mobile=True, theme='light', dpr=2, open_conv=True, wait_widgets=False):
    c = Chrome().open_page(w, h, mobile=mobile)
    self.addCleanup(c.close)
    c.send('Emulation.setDeviceMetricsOverride', {
      'width': w, 'height': h, 'deviceScaleFactor': dpr, 'mobile': mobile,
    })
    c.send('Emulation.setEmulatedMedia', {
      'features': [{'name': 'prefers-color-scheme', 'value': theme}],
    })
    c.send('Page.addScriptToEvaluateOnNewDocument', {'source': """
      window.__errs = [];
      window.__csp = [];
      window.addEventListener('error', (e) => window.__errs.push(String(e.message || e.error || e)));
      window.addEventListener('unhandledrejection', (e) => window.__errs.push(String(e.reason || e)));
      document.addEventListener('securitypolicyviolation', (e) => window.__csp.push(e.violatedDirective + ':' + e.blockedURI));
    """})
    name, _, val = self.home.owner.cookie.partition('=')
    c.send('Network.setCookie', {'name': name, 'value': val, 'domain': '127.0.0.1', 'path': '/'})
    c.navigate(self.home.base + '/')
    c.wait_for('!!S.board', timeout=12)
    if open_conv:
      c.eval(f'setTab("chats"); openConv({int(self.conv)}); true')
      if wait_widgets:
        c.wait_for('typeof widgetsUI !== "undefined" && !!widgetsUI && document.querySelectorAll("#messages .msg").length >= 1', timeout=10)
      else:
        c.wait_for(f'S.msgsConvId === {int(self.conv)}', timeout=10)
    return c

  def _card(self, mid):
    return f'.lw-card[data-widget-mid="{int(mid)}"]'

  def _assert_clean(self, c):
    res = c.eval('({ errs: window.__errs || [], csp: window.__csp || [] })')
    self.assertEqual(res['errs'], [], f'JS errors: {res["errs"]}')
    self.assertEqual(res['csp'], [], f'CSP violations: {res["csp"]}')

  def _wait_ready(self, c, mid):
    sel = json.dumps(self._card(mid))
    c.wait_for(f'!!document.querySelector({sel})', timeout=10)
    c.eval(f'document.querySelector({sel}).scrollIntoView({{block:"center"}}), true')
    c.wait_for(f'document.querySelector({sel})?.dataset.state === "ready"', timeout=12)

  # --- 1. Item 1: Chats tab pill clearance (>= 4px inner border), focus outline unclipped, desktop invariance -----

  def test_01_chats_tab_pill_badges_clearance_focus_ring_and_desktop_invariance(self):
    for width in (320, 360, 390):
      for theme in ('light', 'dark'):
        with self.subTest(width=width, theme=theme):
          c = self._open_page(width, 844, mobile=True, theme=theme, dpr=2, open_conv=False)
          c.eval('setTab("chats"); true')
          c.wait_for('document.querySelector(\'.topbar .tab[data-tab="chats"]\')?.classList.contains("active")', timeout=4)

          # Case A: unread (99) + mention (@9) on active Chats tab -> >= 4px inside active ::before inner border.
          res_ab = c.eval("""(() => {
            const tab = document.querySelector('.topbar .tab[data-tab="chats"]');
            const u = document.getElementById('tab-unread');
            const m = document.getElementById('tab-mentions');
            const q = document.getElementById('tab-questions');
            const e = document.getElementById('tab-ext-unread');
            u.textContent = '99'; u.hidden = false;
            m.textContent = '@9'; m.hidden = false;
            q.hidden = true; e.hidden = true;
            const nav = document.querySelector('.topbar .tabs');
            const tr = tab.getBoundingClientRect();
            const cs = getComputedStyle(tab);
            const bcs = getComputedStyle(tab, '::before');
            const insetX = parseFloat(cs.getPropertyValue('--ctl-inset-x')) || 0;
            const borderW = parseFloat(bcs.borderLeftWidth) || 0;
            const innerLeft = tr.left + insetX + borderW;
            const innerRight = tr.right - insetX - borderW;
            const badges = [u, m].map((el) => {
              const r = el.getBoundingClientRect();
              return {
                id: el.id,
                leftGap: +(r.left - innerLeft).toFixed(2),
                rightGap: +(innerRight - r.right).toFixed(2),
              };
            });
            const allTabs = [...nav.querySelectorAll('.tab')].filter((t) => getComputedStyle(t).display !== 'none').map((t) => {
              const r = t.getBoundingClientRect();
              return { label: t.dataset.tab, left: +r.left.toFixed(2), right: +r.right.toFixed(2),
                top: +r.top.toFixed(2), bottom: +r.bottom.toFixed(2), w: +r.width.toFixed(2), h: +r.height.toFixed(2) };
            });
            return {
              docOverflow: document.documentElement.scrollWidth - innerWidth,
              tabsScrollDiff: nav.scrollWidth - nav.clientWidth,
              insetX, borderW,
              faceH: +(parseFloat(bcs.height) || 0).toFixed(2),
              minW: cs.minWidth,
              badges,
              allTabs,
            };
          })()""")
          self.assertEqual(res_ab['docOverflow'], 0, res_ab)
          self.assertEqual(res_ab['insetX'], 0, res_ab)
          self.assertEqual(res_ab['minW'], 'max-content', res_ab)
          self.assertEqual(round(res_ab['faceH']), 34, res_ab)
          self.assertEqual(_overlap_pairs(res_ab['allTabs']), [], res_ab)
          for t in res_ab['allTabs']:
            self.assertGreaterEqual(t['w'], 43.5, t)
            self.assertEqual(round(t['h']), 44, t)
          for b in res_ab['badges']:
            self.assertGreaterEqual(b['leftGap'], 4.0, (width, theme, b, res_ab))
            self.assertGreaterEqual(b['rightGap'], 4.0, (width, theme, b, res_ab))
          if width == 390:
            self.assertLessEqual(res_ab['tabsScrollDiff'], 1, res_ab)

          # Case B: all 4 badges (#tab-unread, #tab-mentions, #tab-questions, #tab-ext-unread) -> every badge >= 4px inside inner border.
          res_all = c.eval("""(() => {
            const tab = document.querySelector('.topbar .tab[data-tab="chats"]');
            const u = document.getElementById('tab-unread');
            const m = document.getElementById('tab-mentions');
            const q = document.getElementById('tab-questions');
            const e = document.getElementById('tab-ext-unread');
            u.textContent = '12'; u.hidden = false;
            m.textContent = '@3'; m.hidden = false;
            q.textContent = '?1'; q.hidden = false;
            e.hidden = false;
            const tr = tab.getBoundingClientRect();
            const cs = getComputedStyle(tab);
            const bcs = getComputedStyle(tab, '::before');
            const insetX = parseFloat(cs.getPropertyValue('--ctl-inset-x')) || 0;
            const borderW = parseFloat(bcs.borderLeftWidth) || 0;
            const innerLeft = tr.left + insetX + borderW;
            const innerRight = tr.right - insetX - borderW;
            return {
              docOverflow: document.documentElement.scrollWidth - innerWidth,
              badges: [u, m, q, e].map((el) => {
                const r = el.getBoundingClientRect();
                return {
                  id: el.id,
                  leftGap: +(r.left - innerLeft).toFixed(2),
                  rightGap: +(innerRight - r.right).toFixed(2),
                };
              }),
            };
          })()""")
          self.assertEqual(res_all['docOverflow'], 0, res_all)
          for b in res_all['badges']:
            self.assertGreaterEqual(b['leftGap'], 4.0, (width, theme, b, res_all))
            self.assertGreaterEqual(b['rightGap'], 4.0, (width, theme, b, res_all))

          # Peter #23355: first and last tabs have >= 2px padding room inside .tabs so 2px focus-visible outline is unclipped.
          c.eval("""(() => {
            for (const id of ['tab-unread', 'tab-mentions', 'tab-questions', 'tab-ext-unread']) {
              document.getElementById(id).hidden = true;
            }
            return true;
          })()""")
          ring = c.eval("""(() => {
            const nav = document.querySelector('.topbar .tabs');
            const vis = [...nav.querySelectorAll('.tab')].filter((t) => getComputedStyle(t).display !== 'none');
            const first = vis[0], last = vis[vis.length - 1];
            nav.scrollLeft = 0;
            const nr = nav.getBoundingClientRect();
            const fr = first.getBoundingClientRect();
            nav.scrollLeft = nav.scrollWidth;
            const lr = last.getBoundingClientRect();
            const cs = getComputedStyle(nav);
            return {
              padL: parseFloat(cs.paddingLeft) || 0,
              padR: parseFloat(cs.paddingRight) || 0,
              firstRoom: +(fr.left - nr.left).toFixed(2),
              lastRoom: +(nr.right - lr.right).toFixed(2),
            };
          })()""")
          self.assertGreaterEqual(ring['padL'], 2.0, ring)
          self.assertGreaterEqual(ring['padR'], 2.0, ring)
          self.assertGreaterEqual(ring['firstRoom'], 1.8, ring)
          self.assertGreaterEqual(ring['lastRoom'], 1.8, ring)
          self._assert_clean(c)
          c.close()

    # Desktop 1440px invariance: .tab keeps desktop layout (not phone .ctl-face overrides).
    cd = self._open_page(1440, 900, mobile=False, theme='light', dpr=1, open_conv=False)
    desk_tab = cd.eval("""(() => {
      const tab = document.querySelector('.topbar .tab[data-tab="chats"]');
      const cs = getComputedStyle(tab);
      return { h: Math.round(tab.getBoundingClientRect().height), flexGrow: cs.flexGrow };
    })()""")
    self.assertLess(desk_tab['h'], 44, desk_tab)
    self.assertEqual(desk_tab['flexGrow'], '0', desk_tab)
    self._assert_clean(cd)
    cd.close()

  # --- 2. Item 2: Mobile Proposal A widget chrome (phone + 640-959px touch tablet + unanchored Full View + desktop) ---

  def test_02_mobile_widget_proposal_a_dock_fullview_live_dot_and_tablet_parity(self):
    w_live = self._send_widget('Long Synthetic Title For Mobile Header Polish', mode='live', priv=True)
    w_ended = self._send_widget('Ended Mobile Probe', mode='live', ended=True)
    w_off = self._send_widget('Offchat Atrium Mobile', mode='live', conv_id=self.other_conv)
    self._pin_atrium(w_off, 'Offchat Atrium Mobile')
    k_live = json.dumps(self._card(w_live['id']))
    k_end = json.dumps(self._card(w_ended['id']))
    k_off = json.dumps(self._card(w_off['id']))

    for width, height, label in ((320, 844, 'phone-320'), (390, 844, 'phone-390'), (768, 430, 'tablet-768-landscape')):
      for theme in ('light', 'dark'):
        with self.subTest(vp=label, theme=theme):
          c = self._open_page(width, height, mobile=True, theme=theme, dpr=2, open_conv=True, wait_widgets=True)
          if width < 640:
            c.wait_for(f'document.querySelector({k_live})?.dataset.state === "card"', timeout=12)
          else:
            self._wait_ready(c, w_live['id'])

          # A. Inline card: .has-phone-menu & .is-phone-menu (never .has-left-menu / .is-head-left),
          #    resting 34px --hover face, Live stays text pill, right side has Float (>=380) + Full View.
          inl = c.eval(f"""(() => {{
            const card = document.querySelector({k_live});
            const head = card.querySelector('.lw-head');
            const more = card.querySelector('.lw-tool[aria-label="More"]');
            const badge = card.querySelector('.lw-badge');
            const mr = more.getBoundingClientRect();
            const mb = getComputedStyle(more, '::before');
            const rightBtns = [...card.querySelectorAll('.lw-tools .lw-tool')]
              .filter((b) => !b.hidden && getComputedStyle(b).display !== 'none')
              .map((b) => ({{ lbl: b.getAttribute('aria-label'), w: Math.round(b.getBoundingClientRect().width), h: Math.round(b.getBoundingClientRect().height) }}));
            return {{
              hasPhoneMenu: head.classList.contains('has-phone-menu'),
              hasLeftMenu: head.classList.contains('has-left-menu'),
              isPhoneMenu: more.classList.contains('is-phone-menu'),
              isHeadLeft: more.classList.contains('is-head-left'),
              firstIsMore: head.firstElementChild === more,
              headIcoHidden: getComputedStyle(card.querySelector('.lw-head-ico')).display === 'none',
              icon: more.querySelector('svg')?.dataset.icon,
              moreBox: [Math.round(mr.width), Math.round(mr.height)],
              moreFace: [Math.round(parseFloat(mb.width)), Math.round(parseFloat(mb.height))],
              moreFaceBg: mb.backgroundColor,
              badgeTxt: badge.textContent.trim(),
              badgeIsDot: badge.classList.contains('is-dot'),
              rightBtns,
            }};
          }})()""")
          self.assertTrue(inl['hasPhoneMenu'] and not inl['hasLeftMenu'], inl)
          self.assertTrue(inl['isPhoneMenu'] and not inl['isHeadLeft'], inl)
          self.assertTrue(inl['firstIsMore'] and inl['headIcoHidden'], inl)
          self.assertEqual((inl['icon'], inl['moreBox'], inl['moreFace']), ('widget', [44, 44], [34, 34]), inl)
          self.assertNotEqual(inl['moreFaceBg'], 'rgba(0, 0, 0, 0)', inl)
          self.assertEqual((inl['badgeTxt'], inl['badgeIsDot']), ('Live', False), inl)
          if width < 640:
            # Task #400: < 640px inline preview hides both float & expand header buttons; Show all opens Full View.
            self.assertEqual(inl['rightBtns'], [], inl)
            sa = c.eval(f"""(() => {{
              const card = document.querySelector({k_live});
              const btn = card.querySelector('.lw-showall');
              const r = btn.getBoundingClientRect();
              const bf = getComputedStyle(btn, '::before');
              return {{
                preview: card.classList.contains('is-phone-preview'),
                box: [Math.round(r.width), Math.round(r.height)],
                faceH: Math.round(parseFloat(bf.height)),
              }};
            }})()""")
            self.assertTrue(sa['preview'] and sa['box'][1] >= 44 and sa['faceH'] == 34, sa)
            c.eval(f'document.querySelector({k_live} + " .lw-showall").click(), true')
            c.wait_for(f'document.querySelector({k_live}).classList.contains("is-expanded")', timeout=4)
            self._wait_ready(c, w_live['id'])
            fv = c.eval(f"""(() => {{
              const card = document.querySelector({k_live});
              const right = [...card.querySelectorAll('.lw-tools .lw-tool')]
                .filter((b) => !b.hidden && getComputedStyle(b).display !== 'none');
              const badge = card.querySelector('.lw-badge');
              const minBtn = card.querySelector('.lw-tool.min');
              const closeBtn = card.querySelector('.lw-tool.close');
              const mf = getComputedStyle(minBtn, '::before');
              const cf = getComputedStyle(closeBtn, '::before');
              return {{
                rightLabels: right.map((b) => b.getAttribute('aria-label')),
                minBox: [Math.round(minBtn.getBoundingClientRect().width), Math.round(minBtn.getBoundingClientRect().height)],
                minFace: [Math.round(parseFloat(mf.width)), Math.round(parseFloat(mf.height))],
                closeBox: [Math.round(closeBtn.getBoundingClientRect().width), Math.round(closeBtn.getBoundingClientRect().height)],
                closeFace: [Math.round(parseFloat(cf.width)), Math.round(parseFloat(cf.height))],
                badgeIsDot: badge.classList.contains('is-dot'),
                focusedTag: document.activeElement?.tagName,
                focusedLbl: document.activeElement?.getAttribute('aria-label'),
              }};
            }})()""")
            self.assertEqual(fv['rightLabels'], ['Minimize widget', 'Close full view'], fv)
            self.assertEqual((fv['minBox'], fv['minFace'], fv['closeBox'], fv['closeFace']), ([44, 44], [34, 34], [44, 44], [34, 34]), fv)
            self.assertTrue(fv['badgeIsDot'] and fv['focusedTag'] == 'IFRAME' and fv['focusedLbl'] is None, fv)
            # Close non-staged inline Full View returns to inline preview cleanly.
            c.eval(f'document.querySelector({k_live} + " .lw-tool.close").click(), true')
            c.wait_for(f'!document.querySelector({k_live}).classList.contains("is-expanded") && document.querySelector({k_live}).classList.contains("is-phone-preview")', timeout=4)
            self._assert_clean(c)
            c.close()
            continue
          want_right = ['Dock at the top', 'Open full view']
          self.assertEqual([b['lbl'] for b in inl['rightBtns']], want_right, inl)
          for b in inl['rightBtns']:
            self.assertEqual((b['w'], b['h']), (44, 44), b)

          # B. Top Dock: left More + MAX 2 right actions (Collapse + tinted Put back), all 44x44 (even 768x430 landscape!),
          #    Live becomes 7px accent dot BEFORE title, title room generous, zero MutationObserver churn on pointerdown.
          if width < 380:
            c.eval(f'document.querySelector({k_live} + \' .lw-tool[aria-label="More"]\').click(), true')
            c.wait_for(f'!!document.querySelector({k_live} + " .lw-menu [data-lw-act=float]")', timeout=4)
            c.eval(f'document.querySelector({k_live} + " .lw-menu [data-lw-act=float]").click(), true')
          else:
            c.eval(f'document.querySelector({k_live} + \' .lw-tool[aria-label="Dock at the top"]\').click(), true')
          c.wait_for(f'document.querySelector({k_live}).classList.contains("is-dock")', timeout=5)
          c.wait_for(
            f'getComputedStyle(document.querySelector({k_live} + " .lw-tool.float"), "::before").backgroundColor !== "rgba(0, 0, 0, 0)"',
            timeout=3,
          )

          dock = c.eval(f"""(() => {{
            const card = document.querySelector({k_live});
            const head = card.querySelector('.lw-head');
            const badge = head.querySelector('.lw-badge');
            const title = head.querySelector('.lw-title');
            const more = head.querySelector('.lw-tool.is-phone-menu');
            const right = [...head.querySelectorAll('.lw-tools .lw-tool')]
              .filter((b) => !b.hidden && getComputedStyle(b).display !== 'none');
            const allVis = [more, ...right].map((b) => {{
              const r = b.getBoundingClientRect();
              const bf = getComputedStyle(b, '::before');
              return {{
                label: b.getAttribute('aria-label'),
                left: +r.left.toFixed(1), right: +r.right.toFixed(1),
                top: +r.top.toFixed(1), bottom: +r.bottom.toFixed(1),
                w: Math.round(r.width), h: Math.round(r.height),
                fw: Math.round(parseFloat(bf.width)), fh: Math.round(parseFloat(bf.height)),
                fbg: bf.backgroundColor,
              }};
            }});
            const br = badge.getBoundingClientRect();
            const tr = title.getBoundingClientRect();
            return {{
              rightLabels: right.map((b) => b.getAttribute('aria-label')),
              allVis,
              badgeIsDot: badge.classList.contains('is-dot'),
              badgeAria: badge.getAttribute('aria-label'),
              badgeRole: badge.getAttribute('role'),
              badgeTxt: badge.textContent,
              badgeSize: [Math.round(br.width), Math.round(br.height)],
              dotBeforeTitle: br.right <= tr.left + 1,
              titleW: Math.round(tr.width),
              hasStripPriv: !!card.querySelector('.lw-strip'),
            }};
          }})()""")
          self.assertEqual(dock['rightLabels'], ['Collapse dock', 'Put back in the chat'], dock)
          self.assertEqual(_overlap_pairs(dock['allVis']), [], dock)
          for b in dock['allVis']:
            self.assertEqual((b['w'], b['h']), (44, 44), (label, b))
            self.assertEqual((b['fw'], b['fh']), (34, 34), (label, b))
          # Put back button has tinted --btn-primary-bg face.
          self.assertNotEqual(dock['allVis'][-1]['fbg'], 'rgba(0, 0, 0, 0)', dock)
          self.assertTrue(dock['badgeIsDot'] and dock['dotBeforeTitle'], dock)
          self.assertEqual((dock['badgeAria'], dock['badgeRole'], dock['badgeTxt'], dock['badgeSize']),
                           ('Live', 'img', '', [7, 7]), dock)
          min_title = 140 if width == 320 else 200
          self.assertGreaterEqual(dock['titleW'], min_title, dock)

          # Zero synchronous DOM mutations on pointerdown/focusin.
          muts = c.eval(f"""(() => {{
            const card = document.querySelector({k_live});
            const top = document.getElementById('atrium-bar');
            let topMut = 0, cardMut = 0;
            const m1 = top ? new MutationObserver((rs) => {{ topMut += rs.length; }}) : null;
            const m2 = new MutationObserver((rs) => {{ cardMut += rs.length; }});
            if (m1) m1.observe(top, {{ childList: true, subtree: true, attributes: true }});
            m2.observe(card, {{ attributes: true }});
            for (const b of card.querySelectorAll('.lw-head button')) {{
              if (!b.hidden && b.offsetWidth > 0) {{
                b.dispatchEvent(new PointerEvent('pointerdown', {{ bubbles: true, cancelable: true, pointerType: 'touch' }}));
                b.dispatchEvent(new FocusEvent('focusin', {{ bubbles: true }}));
              }}
            }}
            if (m1) {{ topMut += m1.takeRecords().length; m1.disconnect(); }}
            cardMut += m2.takeRecords().length; m2.disconnect();
            return {{ topMut, cardMut }};
          }})()""")
          self.assertEqual(muts, {'topMut': 0, 'cardMut': 0}, muts)

          # Non-Live badge states (Reconnecting .warn, Error .bad, Ended .ended) stay text pills in dock via real paint(W)!
          non_live = c.eval(f"""(() => {{
            const card = document.querySelector({k_live});
            const badge = card.querySelector('.lw-badge');
            const W = card._lw;
            const out = [];
            // 1. Reconnecting (.warn) via real connection drop
            W.reconnecting = true;
            widgetsUI.connection(false);
            out.push({{ k: 'warn', cls: badge.className, txt: badge.textContent, isDot: badge.classList.contains('is-dot'), role: badge.getAttribute('role'), w: Math.round(badge.getBoundingClientRect().width) }});
            W.reconnecting = false;
            // 2. Error (.bad) via real failed state
            W.failed = true;
            widgetsUI.connection(false);
            out.push({{ k: 'bad', cls: badge.className, txt: badge.textContent, isDot: badge.classList.contains('is-dot'), role: badge.getAttribute('role'), w: Math.round(badge.getBoundingClientRect().width) }});
            W.failed = false;
            // 3. Ended (.ended) via real ended state
            const prevEnded = W.state && W.state.ended;
            if (W.state) W.state.ended = true;
            widgetsUI.connection(false);
            out.push({{ k: 'ended', cls: badge.className, txt: badge.textContent, isDot: badge.classList.contains('is-dot'), role: badge.getAttribute('role'), w: Math.round(badge.getBoundingClientRect().width) }});
            if (W.state) W.state.ended = prevEnded;
            // Restore Live -> returns cleanly to 7x7 dot with role=img, aria-label=Live
            widgetsUI.connection(true);
            out.push({{ k: 'live', cls: badge.className, txt: badge.textContent, isDot: badge.classList.contains('is-dot'), role: badge.getAttribute('role'), aria: badge.getAttribute('aria-label'), w: Math.round(badge.getBoundingClientRect().width) }});
            return out;
          }})()""")
          for item in non_live[:3]:
            self.assertFalse(item['isDot'], item)
            self.assertIsNone(item['role'], item)
            self.assertGreater(item['w'], 25, item)
          self.assertEqual((non_live[0]['txt'], non_live[1]['txt'], non_live[2]['txt']), ('Reconnecting', 'Error', 'Ended'), non_live)
          self.assertTrue(non_live[3]['isDot'], non_live[3])
          self.assertEqual((non_live[3]['role'], non_live[3]['aria'], non_live[3]['txt'], non_live[3]['w']), ('img', 'Live', '', 7), non_live[3])

          # C. Dock -> Full View via top-left More menu: single round 34px x button, Live dot, floatBtn hidden.
          c.eval(f'document.querySelector({k_live} + \' .lw-tool[aria-label="More"]\').click(), true')
          c.wait_for(f'!!document.querySelector({k_live} + " .lw-menu [data-lw-act=expand]")', timeout=4)
          menu_align = c.eval(f"""(() => {{
            const card = document.querySelector({k_live});
            const br = card.querySelector('.lw-tool[aria-label="More"]').getBoundingClientRect();
            const mr = card.querySelector('.lw-menu').getBoundingClientRect();
            return Math.abs(mr.left - br.left);
          }})()""")
          self.assertLessEqual(menu_align, 6, menu_align)
          c.eval(f'document.querySelector({k_live} + " .lw-menu [data-lw-act=expand]").click(), true')
          c.wait_for(f'document.querySelector({k_live}).classList.contains("is-expanded")', timeout=4)

          fv = c.eval(f"""(() => {{
            const card = document.querySelector({k_live});
            const right = [...card.querySelectorAll('.lw-tools .lw-tool')]
              .filter((b) => !b.hidden && getComputedStyle(b).display !== 'none');
            const xBtn = card.querySelector('.lw-tool[aria-label="Close full view"]');
            const xf = getComputedStyle(xBtn, '::before');
            const badge = card.querySelector('.lw-badge');
            return {{
              rightLabels: right.map((b) => b.getAttribute('aria-label')),
              floatHidden: card.querySelector('.lw-tool.float').hidden,
              xBox: [Math.round(xBtn.getBoundingClientRect().width), Math.round(xBtn.getBoundingClientRect().height)],
              xFace: [Math.round(parseFloat(xf.width)), Math.round(parseFloat(xf.height))],
              xRadius: parseFloat(xf.borderTopLeftRadius) || 0,
              xBg: xf.backgroundColor,
              badgeIsDot: badge.classList.contains('is-dot'),
            }};
          }})()""")
          self.assertEqual(fv['rightLabels'], ['Close full view'], fv)
          self.assertTrue(fv['floatHidden'] and fv['badgeIsDot'], fv)
          self.assertEqual((fv['xBox'], fv['xFace']), ([44, 44], [34, 34]), fv)
          self.assertGreaterEqual(fv['xRadius'], 17, fv)
          self.assertNotEqual(fv['xBg'], 'rgba(0, 0, 0, 0)', fv)

          # Close Full View returns to dock, Put back returns inline cleanly.
          c.eval(f'document.querySelector({k_live} + \' .lw-tool[aria-label="Close full view"]\').click(), true')
          c.wait_for(f'document.querySelector({k_live}).matches(".is-dock:not(.is-expanded)")', timeout=4)
          c.eval(f'document.querySelector({k_live} + \' .lw-tool[aria-label="Put back in the chat"]\').click(), true')
          c.wait_for(f'!document.querySelector({k_live}).classList.contains("is-dock")', timeout=4)
          self._assert_clean(c)
          c.close()

    # D. Task #400 (< 640px): off-chat Atrium openRuntime opens directly in Full View (no dock).
    #    Minimize keeps iframe alive; openRuntime restores same iframe in Full View; Close removes runtime cleanly.
    cp = self._open_page(390, 844, mobile=True, theme='light', dpr=2, open_conv=True, wait_widgets=True)
    cp.eval(f'widgetsUI.openRuntime({w_off["id"]}, {{ convId: {self.other_conv}, focus: true }}), true')
    cp.wait_for(f'document.querySelector({k_off})?.matches(".is-staged.is-expanded:not(.is-dock):not(.is-floating)") && !!document.querySelector({k_off} + " iframe")', timeout=10)
    cp.eval(f'window.__savedOffWin = document.querySelector({k_off} + " iframe").contentWindow; true')
    cp.eval(f'document.querySelector({k_off} + \' .lw-tool[aria-label="More"]\').click(), true')
    cp.wait_for(f'!!document.querySelector({k_off} + " .lw-menu")', timeout=4)
    off_menu = cp.eval(f"""(() => {{
      const card = document.querySelector({k_off});
      return {{
        floatHidden: card.querySelector('.lw-tool.float').hidden,
        rightLabels: [...card.querySelectorAll('.lw-tools .lw-tool')].filter((b) => !b.hidden && getComputedStyle(b).display !== 'none').map((b) => b.getAttribute('aria-label')),
        items: [...card.querySelectorAll('.lw-menu [role="menuitem"]')].map((b) => b.textContent.trim()),
      }};
    }})()""")
    self.assertTrue(off_menu['floatHidden'], off_menu)
    self.assertEqual(off_menu['rightLabels'], ['Minimize widget', 'Close widget'], off_menu)
    self.assertIn('Minimize', off_menu['items'], off_menu)
    self.assertIn('Close widget', off_menu['items'], off_menu)
    self.assertNotIn('Dock at the top', off_menu['items'], off_menu)
    self.assertNotIn('Put back in the chat', off_menu['items'], off_menu)
    cp.eval(f'document.querySelector({k_off} + " .lw-menu [data-lw-act=minimize]").click(), true')
    cp.wait_for(f'document.querySelector({k_off}).matches(".is-staged.is-minimized:not(.is-expanded):not(.is-dock)")', timeout=4)
    cp.eval(f'widgetsUI.openRuntime({w_off["id"]}, {{ convId: {self.other_conv}, focus: true }}), true')
    cp.wait_for(f'document.querySelector({k_off}).matches(".is-staged.is-expanded:not(.is-minimized):not(.is-dock)")', timeout=4)
    self.assertTrue(cp.eval(f'document.querySelector({k_off} + " iframe").contentWindow === window.__savedOffWin'))
    # Close widget removes runtime cleanly.
    cp.eval(f'document.querySelector({k_off} + \' .lw-tool[aria-label="Close widget"]\').click(), true')
    cp.wait_for(f'!document.querySelector({k_off})', timeout=4)
    # Inline Open -> Full View -> Minimize promotes to Atrium; Close removes runtime & restores native phone card.
    cp.wait_for(f'document.querySelector({k_live})?.dataset.state === "card"', timeout=12)
    cp.eval(f'document.querySelector({k_live} + " .lw-showall").click(), true')
    cp.wait_for(f'document.querySelector({k_live}).classList.contains("is-expanded")', timeout=4)
    self._wait_ready(cp, w_live['id'])
    cp.eval(f'document.querySelector({k_live} + \' .lw-tool[aria-label="Minimize widget"]\').click(), true')
    cp.wait_for(f'document.querySelector({k_live}).matches(".is-staged.is-minimized")', timeout=5)
    cp.eval(f'document.querySelector(".lw-atrium-held[data-widget-held=\\"{w_live["id"]}\\"] button").click(), true')
    cp.wait_for(f'document.querySelector({k_live}).matches(".is-staged.is-expanded:not(.is-minimized):not(.is-dock)")', timeout=4)
    cp.eval(f'document.querySelector({k_live} + \' .lw-tool[aria-label="Close widget"]\').click(), true')
    cp.wait_for(f'document.querySelector({k_live})?.classList.contains("is-phone-preview")', timeout=4)
    # Ended widget keeps "Ended" text badge on phone Full View and hides Minimize (!canStage).
    cp.eval(f'document.querySelector({k_end} + " .lw-showall").click(), true')
    cp.wait_for(f'document.querySelector({k_end}).classList.contains("is-expanded")', timeout=4)
    end_fv = cp.eval(f"""(() => {{
      const card = document.querySelector({k_end});
      const b = card.querySelector('.lw-badge');
      return {{ txt: b.textContent.trim(), isDot: b.classList.contains('is-dot'), minHidden: card.querySelector('.lw-tool.min').hidden }};
    }})()""")
    self.assertEqual(end_fv, {'txt': 'Ended', 'isDot': False, 'minHidden': True}, end_fv)
    self._assert_clean(cp)
    cp.close()

    # D2. Tablet 768x844 coarse dock regression (restored from pre-#400 D): unanchored Atrium openRuntime opens as dock
    #     with explicit Close widget (close icon); Full View via More hides floatBtn and omits Dock at the top;
    #     round x restores dock with same iframe; inline Full View offers Dock at the top and docks cleanly.
    ct = self._open_page(768, 844, mobile=True, theme='light', dpr=2, open_conv=True, wait_widgets=True)
    ct.eval(f'widgetsUI.openRuntime({w_off["id"]}, {{ convId: {self.other_conv}, focus: true }}), true')
    ct.wait_for(f'document.querySelector({k_off})?.matches(".is-staged.is-dock") && !!document.querySelector({k_off} + " iframe")', timeout=10)
    ct.eval(f'window.__savedOffWin = document.querySelector({k_off} + " iframe").contentWindow; true')
    off_dock = ct.eval(f"""(() => {{
      const btn = document.querySelector({k_off} + ' .lw-tool.float');
      return {{ lbl: btn.getAttribute('aria-label'), icon: btn.querySelector('svg')?.dataset.icon }};
    }})()""")
    self.assertEqual(off_dock, {'lbl': 'Close widget', 'icon': 'close'}, off_dock)
    ct.eval(f'document.querySelector({k_off} + \' .lw-tool[aria-label="More"]\').click(), true')
    ct.wait_for(f'!!document.querySelector({k_off} + " .lw-menu [data-lw-act=expand]")', timeout=4)
    ct.eval(f'document.querySelector({k_off} + " .lw-menu [data-lw-act=expand]").click(), true')
    ct.wait_for(f'document.querySelector({k_off}).classList.contains("is-expanded")', timeout=4)
    ct.eval(f'document.querySelector({k_off} + \' .lw-tool[aria-label="More"]\').click(), true')
    ct.wait_for(f'!!document.querySelector({k_off} + " .lw-menu")', timeout=4)
    tb_menu = ct.eval(f"""(() => {{
      const card = document.querySelector({k_off});
      return {{
        floatHidden: card.querySelector('.lw-tool.float').hidden,
        items: [...card.querySelectorAll('.lw-menu [role="menuitem"]')].map((b) => b.textContent.trim()),
      }};
    }})()""")
    self.assertTrue(tb_menu['floatHidden'], tb_menu)
    self.assertIn('Exit full view', tb_menu['items'], tb_menu)
    self.assertIn('Close widget', tb_menu['items'], tb_menu)
    self.assertNotIn('Dock at the top', tb_menu['items'], tb_menu)
    ct.eval(f'document.querySelector({k_off} + \' .lw-tool[aria-label="Close full view"]\').click(), true')
    ct.wait_for(f'document.querySelector({k_off}).matches(".is-staged.is-dock:not(.is-expanded)")', timeout=4)
    self.assertTrue(ct.eval(f'document.querySelector({k_off} + " iframe").contentWindow === window.__savedOffWin'))
    self._wait_ready(ct, w_live['id'])
    ct.eval(f'document.querySelector({k_live} + \' .lw-tool[aria-label="Open full view"]\').click(), true')
    ct.wait_for(f'document.querySelector({k_live}).classList.contains("is-expanded")', timeout=4)
    ct.eval(f'document.querySelector({k_live} + \' .lw-tool[aria-label="More"]\').click(), true')
    ct.wait_for(f'!!document.querySelector({k_live} + " .lw-menu [data-lw-act=float]")', timeout=4)
    ct.eval(f'document.querySelector({k_live} + " .lw-menu [data-lw-act=float]").click(), true')
    ct.wait_for(f'document.querySelector({k_live}).matches(".is-staged.is-dock:not(.is-expanded)")', timeout=5)
    self._assert_clean(ct)
    ct.close()

    # E. Desktop 1440x900 invariance: #392 desktop classes (.has-left-menu / .is-head-left / .lw-tl / Live text pill) untouched.
    cd = self._open_page(1440, 900, mobile=False, theme='light', dpr=1, open_conv=True, wait_widgets=True)
    self._wait_ready(cd, w_live['id'])
    cd.eval(f'document.querySelector({k_live} + \' .lw-tool[aria-label="Float widget"]\').click(), true')
    cd.wait_for(f'document.querySelector({k_live}).matches(".is-staged.is-floating:not(.is-dock)")', timeout=5)
    desk = cd.eval(f"""(() => {{
      const card = document.querySelector({k_live});
      const head = card.querySelector('.lw-head');
      const more = card.querySelector('.lw-tool[aria-label="More"]');
      const badge = card.querySelector('.lw-badge');
      const tl = card.querySelector('.lw-tl');
      return {{
        hasLeftMenu: head.classList.contains('has-left-menu'),
        hasPhoneMenu: head.classList.contains('has-phone-menu'),
        isHeadLeft: more.classList.contains('is-head-left'),
        isPhoneMenu: more.classList.contains('is-phone-menu'),
        tlVisible: !tl.hidden && tl.children.length === 3,
        badgeTxt: badge.textContent.trim(),
        badgeIsDot: badge.classList.contains('is-dot'),
      }};
    }})()""")
    self.assertEqual(desk, {
      'hasLeftMenu': True, 'hasPhoneMenu': False,
      'isHeadLeft': True, 'isPhoneMenu': False,
      'tlVisible': True, 'badgeTxt': 'Live', 'badgeIsDot': False,
    }, desk)
    self._assert_clean(cd)
    cd.close()

  # --- 3. R2 Regressions: Collapsed-dock 4-corner clearance, 959x620 post-FV Collapse tap, sticky hover, 960->959 focus ---

  def test_03_r2_dock_corner_isolation_post_fullview_and_960_to_959_focus(self):
    w_live = self._send_widget('R2 Dock Isolation Probe', mode='live')
    w_off = self._send_widget('R2 Offchat Resize Probe', mode='live', conv_id=self.other_conv)
    self._pin_atrium(w_off, 'R2 Offchat Resize Probe')
    k_live = json.dumps(self._card(w_live['id']))
    k_off = json.dumps(self._card(w_off['id']))

    def tap_xy(page, x, y, radius=0):
      pt = {'x': x, 'y': y, 'id': 1}
      if radius:
        pt['radiusX'] = radius
        pt['radiusY'] = radius
      page.send('Input.dispatchTouchEvent', {'type': 'touchStart', 'touchPoints': [pt]})
      page.send('Input.dispatchTouchEvent', {'type': 'touchEnd', 'touchPoints': []})

    def tap_sel(page, css_sel):
      page.wait_for(
        f'(() => {{ const e = document.querySelector({json.dumps(css_sel)}); if (!e) return false; '
        'const r = e.getBoundingClientRect(); const h = document.elementFromPoint(r.left + r.width/2, r.top + r.height/2); '
        'return !!(h && (h === e || e.contains(h))); })()',
        timeout=5,
      )
      pt = page.eval(
        f'(() => {{ const r = document.querySelector({json.dumps(css_sel)}).getBoundingClientRect(); '
        'return [r.left + r.width / 2, r.top + r.height / 2]; })()'
      )
      tap_xy(page, pt[0], pt[1])

    # A. Collapsed dock 4-corner hit clearance across 640/768/959px touch tablets (< 640px has no dock per Task #400).
    for width, height in ((640, 844), (768, 430), (959, 620)):
      with self.subTest(collapsed_corners=f'{width}x{height}'):
        c = self._open_page(width, height, mobile=True, theme='dark', dpr=2, open_conv=True, wait_widgets=True)
        c.send('Emulation.setTouchEmulationEnabled', {'enabled': True, 'maxTouchPoints': 5})
        c.send('Emulation.setEmulatedMedia', {
          'features': [
            {'name': 'prefers-color-scheme', 'value': 'dark'},
            {'name': 'hover', 'value': 'none'},
            {'name': 'pointer', 'value': 'coarse'},
          ],
        })
        self._wait_ready(c, w_live['id'])
        c.eval(f'document.querySelector({k_live} + " .lw-tool.float").click(), true')
        c.wait_for(f'document.querySelector({k_live}).classList.contains("is-dock")', timeout=5)
        c.eval(f'document.querySelector({k_live} + " .lw-tool.dockt").click(), true')
        c.wait_for(f'document.querySelector({k_live}).matches(".is-dock.is-min")', timeout=5)

        corners = c.eval(f"""(() => {{
          const card = document.querySelector({k_live});
          const cs = getComputedStyle(card);
          const out = {{ bl: cs.borderBottomLeftRadius, br: cs.borderBottomRightRadius, checks: [] }};
          for (const sel of ['.lw-tool[aria-label="More"]', '.lw-tool.dockt', '.lw-tool.float']) {{
            const b = card.querySelector(sel);
            const r = b.getBoundingClientRect();
            const pts = [
              ['tl', r.left + 1, r.top + 1],
              ['tr', r.right - 1, r.top + 1],
              ['bl', r.left + 1, r.bottom - 1],
              ['br', r.right - 1, r.bottom - 1],
            ];
            for (const [k, x, y] of pts) {{
              const hit = document.elementFromPoint(x, y);
              out.checks.push({{
                btn: b.getAttribute('aria-label'), corner: k, x: +x.toFixed(1), y: +y.toFixed(1),
                ok: !!(hit && (hit === b || b.contains(hit))),
                hit: hit ? (hit.tagName + '#' + (hit.id || '') + '.' + (hit.className || '')) : null,
              }});
            }}
          }}
          const flt = card.querySelector('.lw-tool.float').getBoundingClientRect();
          out.brPt = [flt.right - 1, flt.bottom - 1];
          return out;
        }})()""")
        self.assertEqual((corners['bl'], corners['br']), ('0px', '0px'), corners)
        for chk in corners['checks']:
          self.assertTrue(chk['ok'], chk)
        # Real trusted touch 1px inside bottom-right corner of Put back cleanly undocks!
        tap_xy(c, corners['brPt'][0], corners['brPt'][1])
        c.wait_for(f'!document.querySelector({k_live}).classList.contains("is-dock")', timeout=5)
        self.assertFalse(c.eval('!!document.querySelector("#task-history-dialog[open]")'))
        self._assert_clean(c)
        c.close()

    # B. Exact Peter 959x620 dark DPR 3 post-Full-View Collapse dock regression + touch non-sticky hover.
    c = self._open_page(959, 620, mobile=True, theme='dark', dpr=3, open_conv=True, wait_widgets=True)
    c.send('Emulation.setTouchEmulationEnabled', {'enabled': True, 'maxTouchPoints': 5})
    c.send('Emulation.setEmulatedMedia', {
      'features': [
        {'name': 'prefers-color-scheme', 'value': 'dark'},
        {'name': 'hover', 'value': 'none'},
        {'name': 'pointer', 'value': 'coarse'},
      ],
    })
    self._wait_ready(c, w_live['id'])
    time.sleep(0.1)
    card_sel = self._card(w_live['id'])
    # Dock -> More -> Open full view -> More -> Escape -> round Close full view -> settle 650ms
    tap_sel(c, card_sel + ' .lw-tool.float')
    c.wait_for(f'document.querySelector({k_live}).classList.contains("is-dock")', timeout=5)
    tap_sel(c, card_sel + ' .lw-tool[aria-label="More"]')
    c.wait_for(f'!!document.querySelector({k_live} + " .lw-menu [data-lw-act=expand]")', timeout=5)
    tap_sel(c, card_sel + ' .lw-menu [data-lw-act="expand"]')
    c.wait_for(f'document.querySelector({k_live}).classList.contains("is-expanded")', timeout=5)
    tap_sel(c, card_sel + ' .lw-tool[aria-label="More"]')
    c.wait_for(f'!!document.querySelector({k_live} + " .lw-menu")', timeout=5)
    c.send('Input.dispatchKeyEvent', {'type': 'rawKeyDown', 'key': 'Escape', 'code': 'Escape', 'windowsVirtualKeyCode': 27})
    c.send('Input.dispatchKeyEvent', {'type': 'keyUp', 'key': 'Escape', 'code': 'Escape', 'windowsVirtualKeyCode': 27})
    c.wait_for(f'!document.querySelector({k_live} + " .lw-menu")', timeout=5)
    tap_sel(c, card_sel + ' .lw-tool[aria-label="Close full view"]')
    c.wait_for(f'document.querySelector({k_live}).matches(".is-dock:not(.is-expanded)")', timeout=5)
    time.sleep(0.65)

    c.eval("""(() => {
      window.__r2Ev = [];
      for (const t of ['pointerdown', 'click']) {
        document.addEventListener(t, (ev) => {
          window.__r2Ev.push({
            t, id: ev.target.id || '', aria: ev.target.getAttribute?.('aria-label') || '',
            cls: ev.target.className || '',
          });
        }, true);
      }
      return true;
    })()""")
    for radius in (0, 12):
      c.eval('window.__r2Ev = []; true')
      pt = c.eval(f"""(() => {{
        const b = document.querySelector({k_live} + ' .lw-tool.dockt');
        const r = b.getBoundingClientRect();
        return {{ tx: r.left + 1, ty: r.top + 1 }};
      }})()""")
      tap_xy(c, pt['tx'], pt['ty'], radius=radius)
      c.wait_for(f'document.querySelector({k_live}).classList.contains("is-min")', timeout=4)
      res = c.eval(f"""(() => {{
        const b = document.querySelector({k_live} + ' .lw-tool.dockt');
        return {{
          ev: window.__r2Ev,
          timelineOpen: !!document.querySelector('#task-history-dialog[open]'),
          stickyHoverBg: getComputedStyle(b, '::before').backgroundColor,
        }};
      }})()""")
      self.assertFalse(res['timelineOpen'], (radius, res))
      self.assertTrue(any(e['t'] == 'pointerdown' and 'dockt' in e['cls'] for e in res['ev']), (radius, res))
      self.assertFalse(any(e['id'] == 'task-strip' for e in res['ev']), (radius, res))
      # Claude nit: touch device (hover: none) must NOT retain a sticky :hover fill after tap.
      self.assertEqual(res['stickyHoverBg'], 'rgba(0, 0, 0, 0)', (radius, res))
      if radius == 0:
        tap_sel(c, card_sel + ' .lw-tool.dockt')
        c.wait_for(f'!document.querySelector({k_live}).classList.contains("is-min")', timeout=4)
    self._assert_clean(c)
    c.close()

    # C. 960 -> 959 touch resize on off-chat floating widget with focus on Open full view -> transfers focus to visible More.
    cr = self._open_page(960, 710, mobile=False, theme='light', dpr=2, open_conv=True, wait_widgets=True)
    cr.send('Emulation.setTouchEmulationEnabled', {'enabled': True, 'maxTouchPoints': 5})
    cr.send('Emulation.setEmulatedMedia', {
      'features': [
        {'name': 'prefers-color-scheme', 'value': 'light'},
        {'name': 'hover', 'value': 'none'},
        {'name': 'pointer', 'value': 'coarse'},
      ],
    })
    cr.wait_for('!!document.querySelector("#atrium-bar .atrium-cell")', timeout=10)
    cr.eval('document.querySelector("#atrium-bar .atrium-cell").click(), true')
    self._wait_ready(cr, w_off['id'])
    cr.wait_for(f'document.querySelector({k_off}).matches(".is-staged.is-floating:not(.is-dock)")', timeout=5)
    before = cr.eval(f"""(() => {{
      const card = document.querySelector({k_off});
      const exp = card.querySelector('.lw-tool[aria-label="Open full view"]');
      exp.focus({{ preventScroll: true }});
      return {{ focused: document.activeElement === exp, hidden: exp.hidden, hasTL: !card.querySelector('.lw-tl').hidden }};
    }})()""")
    self.assertEqual(before, {'focused': True, 'hidden': False, 'hasTL': True}, before)

    cr.send('Emulation.setDeviceMetricsOverride', {
      'width': 959, 'height': 710, 'deviceScaleFactor': 2, 'mobile': False,
    })
    cr.eval('window.dispatchEvent(new Event("resize")), true')
    cr.wait_for(f'document.querySelector({k_off}).classList.contains("is-dock")', timeout=5)
    after = cr.eval(f"""(() => {{
      const card = document.querySelector({k_off});
      const ae = document.activeElement;
      return {{
        tag: ae ? ae.tagName : null,
        label: ae ? ae.getAttribute('aria-label') : null,
        inCard: !!(ae && card.contains(ae)),
        vis: !!(ae && ae.getClientRects().length),
        expHidden: card.querySelector('.lw-tool[aria-label="Open full view"]').hidden,
      }};
    }})()""")
    self.assertEqual(after, {
      'tag': 'BUTTON', 'label': 'More', 'inCard': True, 'vis': True, 'expHidden': True,
    }, after)
    self._assert_clean(cr)
    cr.close()


if __name__ == '__main__':
  unittest.main()
