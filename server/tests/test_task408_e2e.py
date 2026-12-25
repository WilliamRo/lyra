"""Task #408 end-to-end tests in real headless Chrome (synthetic fixtures only).

Covers the frozen neutral focus contract when maximizing, opening, floating, or restoring widgets:
1. Zero auto-focused host or iframe controls and zero unsolicited :focus-visible rings across:
   header double-click maximize, Open full view, Show all, Float widget, Atrium desktop & <640px
   launch, minimize-tray restore, and inline-placeholder restore (native & no-moveBefore fallback).
2. Delayed lw:ready handoff: focus starts on neutral W.card (tabindex="-1", outline: none) while
   bundle GET is held, then upgrades to W.frame + document.body on lw:ready; if the user tabs to
   More, focuses #compose-body, or launches another widget (rapid A -> B), lw:ready never steals.
3. <input autofocus> & <button autofocus> widget bundle: autofocus attributes are stripped and
   blurred before lw:ready, zero caret/ring, Space does not activate button, Tab enters #af-in.
4. Canvas-only game widget: immediate WASD/Space/Ctrl+K isolation, Tab/Shift+Tab wrap from
   document.body via lw:tab-out (+1/-1) in both Full View & Float, game-consumed Escape stays in
   iframe, unhandled 2-step Escape moves to .lw-frame-box then exits/docks/minimizes.
5. Error (.lw-dead) and joined-org Trust (.lw-trust) overlays: initial launch focuses the neutral
   labeled container (tabindex="-1", role="region" with accessible name & description, outline: none,
   zero buttons focused), 1 Tab reaches Reload / Run widget, Shift+Tab reaches preceding header
   button, Escape dismisses, and mid-interaction SSE hot-swap preserves .lw-run focus.
6. Regressions: drag <input> caret preservation, >=640 -> <640 auto-promote (iframe preserved,
   other in-card -> W.card, out-of-card -> no steal), and close/minimize/dock focus restoration.
"""

import json
import os
from pathlib import Path
import sys
import threading
import time
import unittest

TESTS = Path(__file__).resolve().parent
for path in (TESTS.parent, TESTS, TESTS / 'js'):
  if str(path) not in sys.path:
    sys.path.insert(0, str(path))

import test_board_e2e as board  # noqa: E402
import test_task335_e2e as t335  # noqa: E402
import test_task351_e2e as t351  # noqa: E402
import test_task356_e2e as t356  # noqa: E402
import test_task401_part2_e2e as t401  # noqa: E402
import test_task402_e2e as t402  # noqa: E402

AUTOFOCUS_HTML = """<!doctype html><html><head><title>Autofocus408</title>
<script>window.__afFocusIns=[];document.addEventListener('focusin',(e)=>{const t=e.target;window.__afFocusIns.push(t&&(t.id||t.tagName)||'?');},true);</script></head>
<body style="margin:0;padding:10px;font-family:sans-serif">
<div id="root" style="height:var(--lw-full-h,auto);min-height:130px;display:flex;flex-direction:column;gap:8px;align-items:flex-start">
  <input id="af-in" type="text" autofocus aria-label="Auto input" value="hello" style="width:180px;height:32px">
  <button id="af-btn" type="button" autofocus style="width:140px;height:36px">Auto button</button>
  <span id="af-cnt">0</span>
</div>
<script>
  window.__afClicks = 0;
  window.__keys = [];
  window.addEventListener('keydown', (e) => window.__keys.push(e.key));
  document.getElementById('af-btn').addEventListener('click', () => {
    window.__afClicks += 1;
    document.getElementById('af-cnt').textContent = String(window.__afClicks);
  });
  window.addEventListener('load', () => LyraWidget.resize(150));
</script></body></html>"""

CANVAS_408 = t402.CANVAS_GAME.replace('CanvasGame402', 'CanvasGame408')
TWO_CTRL_408 = t402.TWO_CTRL_402.replace('TwoCtrl402', 'TwoCtrl408')


def _key(c, key, code=None, vk=0, modifiers=0, text=None):
  t402._dispatch_key(c, key, code, vk, modifiers, text)


def _dblclick(c, x, y):
  t402._dblclick(c, x, y)


def _drag_step(c, x, y, dx, dy, steps=5):
  t402._drag_step(c, x, y, dx, dy, steps)


def _install_bundle_gate(proxy):
  state = {'armed_mid': None, 'fail_mid': None, 'seen': threading.Event(), 'release': threading.Event()}
  state['release'].set()
  httpd = proxy.httpd
  orig_cls = httpd.RequestHandlerClass

  class BundleGateHandler(orig_cls):
    def do_GET(self):
      p = self.path.split('?', 1)[0]
      if p.endswith('/widget/bundle'):
        parts = p.split('/')
        try:
          mid = int(parts[4])
        except (IndexError, ValueError):
          mid = None
        if mid is not None and state['fail_mid'] == mid:
          with self.qa.lock:
            self.qa.expected.add(p)
          return self._json(503, {'error': 'temp_unavailable', 'message': 'QA injected 503'})
        if mid is not None and state['armed_mid'] == mid:
          state['armed_mid'] = None
          state['seen'].set()
          state['release'].wait(10)
      return super().do_GET()

  httpd.RequestHandlerClass = BundleGateHandler
  return state, orig_cls


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task408NeutralFocusE2E(unittest.TestCase):
  click = board.WiredBoardTests.board_click
  key = staticmethod(board.WiredBoardTests.board_key)
  setUp = t351.Task351E2E.setUp
  page = t351.Task351E2E.page
  open_conv = t351.Task351E2E.open_conv
  send_widget = t351.Task351E2E.send_widget
  card = t351.Task351E2E.card
  ready = t351.Task351E2E.ready
  click_frame = t351.Task351E2E.click_frame
  frame_eval = t351.Task351E2E.frame_eval
  clean = t351.Task351E2E.clean
  show = t356.Task356E2E.show
  rect = t356.Task356E2E.rect
  _page_opts = t402.Task402E2E._page_opts

  def _pin(self, mid, label):
    rev = self.home.owner.call('GET', '/api/v1/atrium')['rev']
    self.home.owner.call('POST', '/api/v1/atrium/ops', {
      'expected_rev': rev,
      'ops': [{'op': 'pin', 'widget_message_id': mid, 'label': label}],
    })

  def _other_conv(self):
    return self.home.conv['dario']

  def _show_card(self, c, mid):
    k = json.dumps(self.card(mid))
    c.wait_for(f"!!(document.querySelector('.lw-inline-anchor[data-widget-anchor=\"{mid}\"]') || document.querySelector({k}))", timeout=8)
    c.eval(f"(document.querySelector('.lw-inline-anchor[data-widget-anchor=\"{mid}\"]') || document.querySelector({k})).scrollIntoView({{ block: 'center' }}), true")
    c.eval("new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(() => r(true))))")

  def _send(self, handle, html, mode='live', *, title, summary, height_hint=150, public=None, cid=None):
    return self.home.agents[handle].call('POST', f'/api/v1/conversations/{cid or self.conv}/widgets', {
      'html': html,
      'mode': mode,
      'title': title,
      'summary': summary,
      'height_hint': height_hint,
      'public': {} if public is None else public,
    })['message']

  def _start_focusin_log(self, c):
    c.eval("""(() => {
      if (window.__t408FocusInFn) document.removeEventListener('focusin', window.__t408FocusInFn, true);
      window.__t408FocusIns = [];
      window.__t408FocusInFn = (e) => {
        const t = e.target;
        if (!t || t.nodeType !== 1) return;
        window.__t408FocusIns.push({
          tag: t.tagName,
          id: t.id || '',
          cls: typeof t.className === 'string' ? t.className : '',
          label: t.getAttribute('aria-label') || null,
          inMenu: !!t.closest('.lw-menu'),
          isControl: !!t.matches('button, a, input, select, textarea, [role="button"]'),
        });
      };
      document.addEventListener('focusin', window.__t408FocusInFn, true);
      return true;
    })()""")

  def _stop_focusin_log(self, c):
    return c.eval("""(() => {
      if (window.__t408FocusInFn) {
        document.removeEventListener('focusin', window.__t408FocusInFn, true);
        window.__t408FocusInFn = null;
      }
      return window.__t408FocusIns || [];
    })()""")

  def _assert_neutral_iframe(self, c, k, title, ctx_label):
    c.wait_for("document.activeElement?.tagName === 'IFRAME'", timeout=6)
    host_info = c.eval(f"""(() => {{
      const card = document.querySelector({k});
      const ae = document.activeElement;
      const badRings = [...card.querySelectorAll('button, a, input, select, textarea, [role="button"]')]
        .filter((el) => {{ try {{ return el.matches(':focus-visible'); }} catch (_e) {{ return false; }} }})
        .map((el) => el.getAttribute('aria-label') || el.tagName);
      return {{
        inCard: !!(card && ae && card.contains(ae)),
        aeTag: ae ? ae.tagName : null,
        aeLabel: ae ? ae.getAttribute('aria-label') : null,
        badRings,
      }};
    }})()""")
    self.assertTrue(host_info['inCard'] and host_info['aeTag'] == 'IFRAME' and host_info['aeLabel'] is None, (ctx_label, host_info))
    self.assertEqual(host_info['badRings'], [], (ctx_label, host_info))
    inner = self.frame_eval(c, title, """(() => {
      const ae = document.activeElement;
      const cs = ae ? getComputedStyle(ae) : null;
      const badRings = [...document.querySelectorAll('button, a, input, select, textarea, [data-lw-act]')]
        .filter((el) => { try { return el.matches(':focus-visible'); } catch (_e) { return false; } })
        .map((el) => el.id || el.tagName);
      return {
        isBody: ae === document.body,
        bodyTi: document.body ? document.body.tabIndex : null,
        outline: cs ? cs.outlineStyle : null,
        badRings,
      };
    })()""")
    self.assertTrue(inner['isBody'], (ctx_label, inner))
    self.assertEqual(inner['bodyTi'], -1, (ctx_label, inner))
    self.assertEqual(inner['outline'], 'none', (ctx_label, inner))
    self.assertEqual(inner['badRings'], [], (ctx_label, inner))

  def _assert_neutral_container(self, c, sel, ctx_label):
    info = c.eval(f"""(() => {{
      const el = document.querySelector({json.dumps(sel)});
      const ae = document.activeElement;
      const cs = ae ? getComputedStyle(ae) : null;
      const badRings = el ? [...el.querySelectorAll('button, a, input, select, textarea')]
        .filter((b) => {{ try {{ return b.matches(':focus-visible'); }} catch (_e) {{ return false; }} }})
        .map((b) => b.getAttribute('aria-label') || b.textContent.trim()) : [];
      return {{
        isMatch: !!(el && ae === el),
        ti: el ? el.tabIndex : null,
        outline: cs ? cs.outlineStyle : null,
        role: el ? el.getAttribute('role') : null,
        badRings,
      }};
    }})()""")
    self.assertTrue(info['isMatch'], (ctx_label, info))
    self.assertEqual(info['ti'], -1, (ctx_label, info))
    self.assertEqual(info['outline'], 'none', (ctx_label, info))
    self.assertEqual(info['badRings'], [], (ctx_label, info))
    return info

  def test_01_neutral_focus_across_launch_maximize_float_and_restore(self):
    other_cid = self._other_conv()
    w_in = self.send_widget('dario', AUTOFOCUS_HTML, 'live', title='Inline408', summary='Inline ready', height_hint=150, public={})
    w_at = self._send('dario', AUTOFOCUS_HTML, 'live', title='Atrium408', summary='Atrium ready', height_hint=150, public={}, cid=other_cid)
    self._pin(w_at['id'], 'Atrium408')
    k_in = json.dumps(self.card(w_in['id']))
    k_at = json.dumps(self.card(w_at['id']))

    for no_mb in (False, True):
      # Desktop 1440x900
      with self.subTest(vp='1440x900', no_move_before=no_mb):
        c = self._page_opts(1440, 900, theme='light', coarse=False, no_move_before=no_mb)
        self.open_conv(c)
        self._show_card(c, w_in['id'])
        self.ready(c, w_in['id'])

        # 1a. Open full view button
        self.click(c, self.card(w_in['id']) + ' .lw-tool[aria-label="Open full view"]')
        c.wait_for(f"document.querySelector({k_in}).matches('.is-expanded:popover-open')", timeout=4)
        self._assert_neutral_iframe(c, k_in, 'Autofocus408', f'desk-open-full-{no_mb}')
        _key(c, 'Escape', 'Escape', 27)
        c.wait_for(f"document.activeElement === document.querySelector({k_in} + ' .lw-frame-box')", timeout=3)
        _key(c, 'Escape', 'Escape', 27)
        c.wait_for(f"!document.querySelector({k_in}).classList.contains('is-expanded')", timeout=4)
        self.assertEqual(c.eval("document.activeElement?.getAttribute('aria-label')"), 'Open full view')

        # 1b. Header dblclick maximize
        hx, hy = c.eval(f"(() => {{ const r = document.querySelector({k_in} + ' .lw-title').getBoundingClientRect(); return [r.left + 16, r.top + r.height / 2]; }})()")
        _dblclick(c, hx, hy)
        c.wait_for(f"document.querySelector({k_in}).matches('.is-expanded:popover-open')", timeout=4)
        self._assert_neutral_iframe(c, k_in, 'Autofocus408', f'desk-dblclick-{no_mb}')
        hx2, hy2 = c.eval(f"(() => {{ const r = document.querySelector({k_in} + ' .lw-title').getBoundingClientRect(); return [r.left + 16, r.top + r.height / 2]; }})()")
        _dblclick(c, hx2, hy2)
        c.wait_for(f"!document.querySelector({k_in}).classList.contains('is-expanded')", timeout=4)

        # 1b2. More menu -> Open full view (pointer click or Enter): zero transient More/control focusin, Escape returns to More.
        self.click(c, self.card(w_in['id']) + ' .lw-tool[aria-label="More"]')
        c.wait_for("!!document.querySelector('.lw-menu [data-lw-act=\"expand\"]')", timeout=3)
        self.frame_eval(c, 'Autofocus408', 'window.__afFocusIns = []; true')
        self._start_focusin_log(c)
        if no_mb:
          _key(c, 'Enter', 'Enter', 13, text='\r')
        else:
          self.click(c, '.lw-menu [data-lw-act="expand"]')
        c.wait_for(f"document.querySelector({k_in}).matches('.is-expanded:popover-open')", timeout=4)
        self._assert_neutral_iframe(c, k_in, 'Autofocus408', f'desk-more-expand-{no_mb}')
        flog = self._stop_focusin_log(c)
        bad_host = [e for e in flog if (e['isControl'] and not e['inMenu']) or e['label'] == 'More']
        self.assertEqual(bad_host, [], (f'desk-more-expand-{no_mb}', flog))
        af_ins = self.frame_eval(c, 'Autofocus408', 'window.__afFocusIns')
        self.assertEqual([x for x in af_ins if x not in ('BODY', 'HTML')], [], (f'desk-more-expand-{no_mb}', af_ins))
        _key(c, 'Escape', 'Escape', 27)
        c.wait_for(f"document.activeElement === document.querySelector({k_in} + ' .lw-frame-box')", timeout=3)
        _key(c, 'Escape', 'Escape', 27)
        c.wait_for(f"!document.querySelector({k_in}).classList.contains('is-expanded')", timeout=4)
        self.assertEqual(c.eval("document.activeElement?.getAttribute('aria-label')"), 'More')

        # 1b3. More menu -> Float widget (pointer click or Enter): zero transient More/control focusin.
        self.click(c, self.card(w_in['id']) + ' .lw-tool[aria-label="More"]')
        c.wait_for("!!document.querySelector('.lw-menu [data-lw-act=\"float\"]')", timeout=3)
        self.frame_eval(c, 'Autofocus408', 'window.__afFocusIns = []; true')
        self._start_focusin_log(c)
        if no_mb:
          c.eval("document.querySelector('.lw-menu [data-lw-act=\"float\"]').focus({ preventScroll: true }), true")
          _key(c, 'Enter', 'Enter', 13, text='\r')
        else:
          self.click(c, '.lw-menu [data-lw-act="float"]')
        c.wait_for(f"document.querySelector({k_in}).classList.contains('is-floating')", timeout=4)
        self._assert_neutral_iframe(c, k_in, 'Autofocus408', f'desk-more-float-{no_mb}')
        flog = self._stop_focusin_log(c)
        bad_host = [e for e in flog if (e['isControl'] and not e['inMenu']) or e['label'] == 'More']
        self.assertEqual(bad_host, [], (f'desk-more-float-{no_mb}', flog))
        af_ins = self.frame_eval(c, 'Autofocus408', 'window.__afFocusIns')
        self.assertEqual([x for x in af_ins if x not in ('BODY', 'HTML')], [], (f'desk-more-float-{no_mb}', af_ins))
        _key(c, 'Escape', 'Escape', 27)
        c.wait_for(f"document.activeElement === document.querySelector({k_in} + ' .lw-frame-box')", timeout=3)
        _key(c, 'Escape', 'Escape', 27)
        c.wait_for(f"!document.querySelector({k_in}).classList.contains('is-floating')", timeout=4)

        # 1c. Float widget button -> minimize -> placeholder Restore -> dock
        self.click(c, self.card(w_in['id']) + ' .lw-tool[aria-label="Float widget"]')
        c.wait_for(f"document.querySelector({k_in}).classList.contains('is-floating')", timeout=4)
        self._assert_neutral_iframe(c, k_in, 'Autofocus408', f'desk-float-{no_mb}')
        self.click(c, self.card(w_in['id']) + ' .lw-tool[aria-label="Minimize widget"]')
        c.wait_for(f"document.querySelector({k_in}).classList.contains('is-minimized')", timeout=4)
        ph_btn = f'.lw-atrium-held[data-widget-held="{w_in["id"]}"] button'
        c.wait_for(f"!!document.querySelector({json.dumps(ph_btn)})", timeout=4)
        self.click(c, ph_btn)
        c.wait_for(f"!document.querySelector({k_in}).classList.contains('is-minimized')", timeout=4)
        self._assert_neutral_iframe(c, k_in, 'Autofocus408', f'desk-placeholder-restore-{no_mb}')
        # The restore animation grows from the Atrium tile: let the header settle before aiming at a 20 px button.
        c.wait_for(f"document.querySelector({k_in}).getAnimations().length === 0", timeout=4)
        # Minimize again -> restore via Atrium temp tile (Owner has Atrium launcher, no guest min tray)
        self.click(c, self.card(w_in['id']) + ' .lw-tool[aria-label="Minimize widget"]')
        c.wait_for(f"document.querySelector({k_in}).classList.contains('is-minimized')", timeout=4)
        temp_btn = f'#atrium-bar [data-at-mid="{w_in["id"]}"]'
        c.wait_for(f"!!document.querySelector({json.dumps(temp_btn)})", timeout=4)
        self.click(c, temp_btn)
        c.wait_for(f"!document.querySelector({k_in}).classList.contains('is-minimized')", timeout=4)
        self._assert_neutral_iframe(c, k_in, 'Autofocus408', f'desk-atrium-temp-restore-{no_mb}')
        # 2-step Escape docks back to Float widget button
        _key(c, 'Escape', 'Escape', 27)
        c.wait_for(f"document.activeElement === document.querySelector({k_in} + ' .lw-frame-box')", timeout=3)
        _key(c, 'Escape', 'Escape', 27)
        c.wait_for(f"!document.querySelector({k_in}).classList.contains('is-floating')", timeout=4)
        self.assertEqual(c.eval("document.activeElement?.getAttribute('aria-label')"), 'Float widget')

        # 1d. Atrium desktop launch -> neutral iframe -> Minimize leaves no focus on the Atrium tile (Task #440)
        c.wait_for(f"!!document.querySelector('#atrium-bar [data-at-mid=\"{w_at['id']}\"]')", timeout=8)
        self.click(c, f'#atrium-bar [data-at-mid="{w_at["id"]}"]')
        c.wait_for(f"document.querySelector({k_at})?.matches('.is-staged.is-floating')", timeout=8)
        self.ready(c, w_at['id'])
        self._assert_neutral_iframe(c, k_at, 'Autofocus408', f'desk-atrium-{no_mb}')
        _key(c, 'Escape', 'Escape', 27)
        c.wait_for(f"document.activeElement === document.querySelector({k_at} + ' .lw-frame-box')", timeout=3)
        _key(c, 'Escape', 'Escape', 27)
        c.wait_for(f"document.querySelector({k_at}).classList.contains('is-minimized')", timeout=4)
        self.assertFalse(c.eval("!!document.activeElement?.closest('#atrium-bar, .atrium-pop')"))
        self.clean(c)
        c.close()

      if not no_mb:
        # 1e. Guest minimize-tray restore (.lw-min-restore) lands neutrally on iframe document.body.
        alice = self.home.seed_guests()['people']['alice']
        gproxy = board.QAProxy(self.home, browser_auth=True)
        self.addCleanup(gproxy.close)
        g = self.page(base=gproxy.base, cookie=alice[0].cookie)
        self.open_conv(g)
        self._show_card(g, w_in['id'])
        self.ready(g, w_in['id'])
        self.click(g, self.card(w_in['id']) + ' .lw-tool[aria-label="Float widget"]')
        g.wait_for(f"document.querySelector({k_in}).classList.contains('is-floating')", timeout=4)
        self._assert_neutral_iframe(g, k_in, 'Autofocus408', 'guest-float')
        self.click(g, self.card(w_in['id']) + ' .lw-tool[aria-label="Minimize widget"]')
        g.wait_for(f"document.querySelector({k_in}).classList.contains('is-minimized')", timeout=4)
        tray_btn = f'.lw-min-restore[data-mid="{w_in["id"]}"]'
        g.wait_for(f"!!document.querySelector({json.dumps(tray_btn)})", timeout=4)
        self.click(g, tray_btn)
        g.wait_for(f"!document.querySelector({k_in}).classList.contains('is-minimized')", timeout=4)
        self._assert_neutral_iframe(g, k_in, 'Autofocus408', 'guest-tray-restore')
        self.clean(g)
        g.close()

      # Phone 390x844
      with self.subTest(vp='390x844', no_move_before=no_mb):
        p = self._page_opts(390, 844, theme='dark', coarse=True, no_move_before=no_mb)
        self.open_conv(p)
        self._show_card(p, w_in['id'])
        p.wait_for(f"document.querySelector({k_in})?.dataset.state === 'card'", timeout=8)
        p.wait_for(f"!!document.querySelector({k_in} + ' .lw-showall')", timeout=6)
        p.eval(f"document.querySelector({k_in} + ' .lw-showall').click(), true")
        p.wait_for(f"document.querySelector({k_in}).classList.contains('is-expanded')", timeout=4)
        self.ready(p, w_in['id'])
        p.wait_for("document.activeElement?.tagName === 'IFRAME'", timeout=4)
        self._assert_neutral_iframe(p, k_in, 'Autofocus408', f'phone-showall-{no_mb}')
        p.eval(f"document.querySelector({k_in} + ' .lw-tool.close').click(), true")
        p.wait_for(f"document.querySelector({k_in}).classList.contains('is-phone-preview')", timeout=4)
        p.eval("new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(() => r(true))))")
        self.assertTrue(p.eval(f"document.activeElement === document.querySelector({k_in} + ' .lw-showall')"))

        # Atrium <640px launch -> neutral iframe -> minimize restores overflow/tile focus
        p.wait_for("!!document.querySelector('#atrium-bar button')", timeout=8)
        direct = p.eval(f"""(() => {{
          const b = document.querySelector('#atrium-bar [data-at-mid="{w_at["id"]}"]');
          if (b) {{ b.click(); return true; }}
          const ov = document.querySelector('#atrium-bar [data-at-overflow="1"]');
          if (ov) {{ ov.click(); return false; }}
          return null;
        }})()""")
        if direct is False:
          p.wait_for(f"!!document.querySelector('.atrium-pop [data-at-mid=\"{w_at['id']}\"]')", timeout=5)
          p.eval(f"document.querySelector('.atrium-pop [data-at-mid=\"{w_at['id']}\"]').click(), true")
        p.wait_for(f"document.querySelector({k_at})?.matches('.is-staged.is-expanded:not(.is-floating)')", timeout=8)
        self.ready(p, w_at['id'])
        self._assert_neutral_iframe(p, k_at, 'Autofocus408', f'phone-atrium-{no_mb}')
        _key(p, 'Escape', 'Escape', 27)
        p.wait_for(f"document.activeElement === document.querySelector({k_at} + ' .lw-frame-box')", timeout=3)
        _key(p, 'Escape', 'Escape', 27)
        p.wait_for(f"document.querySelector({k_at}).classList.contains('is-minimized')", timeout=4)
        self.assertTrue(p.eval("document.activeElement && document.activeElement !== document.body"))
        self.clean(p)
        p.close()

  def test_02_delayed_ready_handoff_no_steal_and_rapid_ab(self):
    other_cid = self._other_conv()
    w_a = self._send('dario', AUTOFOCUS_HTML + '<!-- slow-a -->', 'live', title='SlowA', summary='Slow A', height_hint=140, public={}, cid=other_cid)
    w_b = self._send('dario', CANVAS_408 + '<!-- fast-b -->', 'live', title='FastB', summary='Fast B', height_hint=140, public={}, cid=other_cid)
    self._pin(w_a['id'], 'SlowA')
    self._pin(w_b['id'], 'FastB')
    gate, orig_cls = _install_bundle_gate(self.proxy)
    self.addCleanup(setattr, self.proxy.httpd, 'RequestHandlerClass', orig_cls)
    self.addCleanup(gate['release'].set)
    k_a, k_b = json.dumps(self.card(w_a['id'])), json.dumps(self.card(w_b['id']))

    # Case A: Delayed lw:ready upgrades W.card -> W.frame (desktop & 390px)
    for width, height in ((1440, 900), (390, 844)):
      with self.subTest(case='upgrade', width=width):
        gate['seen'].clear()
        gate['release'].clear()
        gate['armed_mid'] = w_a['id']
        c = self._page_opts(width, height, theme='light', coarse=width < 640)
        self.open_conv(c)
        c.wait_for("!!document.querySelector('#atrium-bar button')", timeout=8)
        self._start_focusin_log(c)
        c.eval(f"ensureWidgets().then((u) => u.openRuntime({w_a['id']}, {{ convId: {other_cid}, focus: true }})); true")
        self.assertTrue(gate['seen'].wait(8), 'bundle GET did not hit gate')
        c.wait_for(f"!!document.querySelector({k_a})", timeout=5)
        self._assert_neutral_container(c, self.card(w_a['id']), f'loading-card-{width}')
        gate['release'].set()
        self.ready(c, w_a['id'])
        self._assert_neutral_iframe(c, k_a, 'Autofocus408', f'upgraded-after-ready-{width}')
        flog = self._stop_focusin_log(c)
        self.assertEqual([e for e in flog if e['isControl']], [], (f'delayed-ready-host-{width}', flog))
        self.assertTrue(any('lw-card' in e['cls'] for e in flog) and any(e['tag'] == 'IFRAME' for e in flog), (width, flog))
        af_ins = self.frame_eval(c, 'Autofocus408', 'window.__afFocusIns')
        self.assertEqual([x for x in af_ins if x not in ('BODY', 'HTML')], [], (f'delayed-ready-iframe-{width}', af_ins))
        self.clean(c)
        c.close()

    # Case B: User tabs to More while loading -> lw:ready MUST NOT steal focus.
    gate['seen'].clear()
    gate['release'].clear()
    gate['armed_mid'] = w_a['id']
    cb = self._page_opts(1440, 900)
    self.open_conv(cb)
    cb.wait_for("!!document.querySelector('#atrium-bar button')", timeout=8)
    cb.eval(f"ensureWidgets().then((u) => u.openRuntime({w_a['id']}, {{ convId: {other_cid}, focus: true }})); true")
    self.assertTrue(gate['seen'].wait(8))
    cb.wait_for(f"document.activeElement === document.querySelector({k_a})", timeout=5)
    _key(cb, 'Tab', 'Tab', 9)
    cb.wait_for(f"document.activeElement === document.querySelector({k_a} + ' .lw-tool[aria-label=\"More\"]')", timeout=4)
    gate['release'].set()
    self.ready(cb, w_a['id'])
    time.sleep(0.15)
    self.assertTrue(cb.eval(f"document.activeElement === document.querySelector({k_a} + ' .lw-tool[aria-label=\"More\"]')"))
    self.clean(cb)
    cb.close()

    # Case C: User focuses #compose-body while loading -> lw:ready MUST NOT steal focus.
    gate['seen'].clear()
    gate['release'].clear()
    gate['armed_mid'] = w_a['id']
    cc = self._page_opts(1440, 900)
    self.open_conv(cc)
    cc.eval(f"ensureWidgets().then((u) => u.openRuntime({w_a['id']}, {{ convId: {other_cid}, focus: true }})); true")
    self.assertTrue(gate['seen'].wait(8))
    cc.wait_for(f"document.activeElement === document.querySelector({k_a})", timeout=5)
    cc.eval("document.getElementById('compose-body').focus(), true")
    cc.wait_for("document.activeElement?.id === 'compose-body'", timeout=3)
    gate['release'].set()
    self.ready(cc, w_a['id'])
    time.sleep(0.15)
    self.assertEqual(cc.eval("document.activeElement?.id"), 'compose-body')
    self.clean(cc)
    cc.close()

    # Case D: Rapid A -> B launch while A is held -> A finishing MUST NOT steal focus from B.
    gate['seen'].clear()
    gate['release'].clear()
    gate['armed_mid'] = w_a['id']
    cd = self._page_opts(1440, 900)
    self.open_conv(cd)
    cd.eval(f"ensureWidgets().then((u) => u.openRuntime({w_a['id']}, {{ convId: {other_cid}, focus: true }})); true")
    self.assertTrue(gate['seen'].wait(8))
    cd.wait_for(f"document.activeElement === document.querySelector({k_a})", timeout=5)
    cd.eval(f"ensureWidgets().then((u) => u.openRuntime({w_b['id']}, {{ convId: {other_cid}, focus: true }})); true")
    self.ready(cd, w_b['id'])
    self._assert_neutral_iframe(cd, k_b, 'CanvasGame408', 'rapid-b-owns-focus')
    gate['release'].set()
    self.ready(cd, w_a['id'])
    time.sleep(0.15)
    self.assertTrue(cd.eval(f"document.querySelector({k_b}).contains(document.activeElement)"))
    self.clean(cd)
    cd.close()

  def test_03_autofocus_controls_canvas_keys_tab_wrap_and_two_step_escape(self):
    w_af = self.send_widget('dario', AUTOFOCUS_HTML, 'live', title='AutoFocusTest', summary='AF', height_hint=150, public={})
    w_cv = self.send_widget('dario', CANVAS_408, 'live', title='CanvasOnly', summary='Game', height_hint=150, public={})
    k_af, k_cv = json.dumps(self.card(w_af['id'])), json.dumps(self.card(w_cv['id']))

    c = self._page_opts(1440, 900)
    self.open_conv(c)
    self.ready(c, w_af['id'])
    self.ready(c, w_cv['id'])

    # Inline autofocus attributes were stripped and nothing auto-focused (not even transiently) inside iframe.
    self.assertEqual(self.frame_eval(c, 'Autofocus408', "document.querySelectorAll('[autofocus]').length"), 0)
    self.assertEqual(self.frame_eval(c, 'Autofocus408', 'document.activeElement === document.body'), True)
    af_init_ins = self.frame_eval(c, 'Autofocus408', 'window.__afFocusIns')
    self.assertEqual([x for x in af_init_ins if x not in ('BODY', 'HTML')], [], af_init_ins)

    # Maximize AF widget -> Space must NOT activate #af-btn; first Tab enters #af-in; Shift+Tab returns to header.
    self.frame_eval(c, 'Autofocus408', 'window.__afFocusIns = []; true')
    self._start_focusin_log(c)
    self.click(c, self.card(w_af['id']) + ' .lw-tool[aria-label="Open full view"]')
    c.wait_for(f"document.querySelector({k_af}).matches('.is-expanded:popover-open')", timeout=4)
    self._assert_neutral_iframe(c, k_af, 'Autofocus408', 'af-max')
    flog = self._stop_focusin_log(c)
    self.assertEqual([e for e in flog if e['isControl'] and e['label'] != 'Open full view'], [], flog)
    iframe_idx = next((i for i, e in enumerate(flog) if e['tag'] == 'IFRAME'), len(flog))
    self.assertFalse(any(e['label'] == 'Open full view' for e in flog[iframe_idx:]), flog)
    af_max_ins = self.frame_eval(c, 'Autofocus408', 'window.__afFocusIns')
    self.assertEqual([x for x in af_max_ins if x not in ('BODY', 'HTML')], [], af_max_ins)
    _key(c, ' ', 'Space', 32, text=' ')
    time.sleep(0.1)
    self.assertEqual(self.frame_eval(c, 'Autofocus408', 'window.__afClicks'), 0)
    _key(c, 'Tab', 'Tab', 9)
    c.wait_for("document.activeElement?.tagName === 'IFRAME'", timeout=3)
    deadline = time.time() + 4
    while time.time() < deadline:
      if self.frame_eval(c, 'Autofocus408', 'document.activeElement?.id') == 'af-in':
        break
      time.sleep(0.05)
    self.assertEqual(self.frame_eval(c, 'Autofocus408', 'document.activeElement?.id'), 'af-in')
    _key(c, 'Tab', 'Tab', 9, modifiers=8)
    c.wait_for(f"document.hasFocus() && document.activeElement?.tagName === 'BUTTON' && document.querySelector({k_af}).contains(document.activeElement)", timeout=4)
    _key(c, 'Escape', 'Escape', 27)
    c.wait_for(f"!document.querySelector({k_af}).classList.contains('is-expanded')", timeout=4)

    # Canvas-only widget: Float AND Full View -> immediate WASD/Space/Ctrl+K isolation, Tab/Shift+Tab wrap, 2-step & swallowed Escape.
    for mode in ('float', 'expand'):
      with self.subTest(canvas_mode=mode):
        lbl = 'Float widget' if mode == 'float' else 'Open full view'
        self.click(c, self.card(w_cv['id']) + f' .lw-tool[aria-label="{lbl}"]')
        cls = '.is-floating' if mode == 'float' else '.is-expanded:popover-open'
        c.wait_for(f"document.querySelector({k_cv}).matches({json.dumps(cls)})", timeout=4)
        self._assert_neutral_iframe(c, k_cv, 'CanvasGame408', f'canvas-{mode}')
        self.frame_eval(c, 'CanvasGame408', 'window.__keys = []; window.__swallowEsc = false; true')
        for ch, code, vk in (('w', 'KeyW', 87), ('a', 'KeyA', 65), ('d', 'KeyD', 68), (' ', 'Space', 32)):
          _key(c, ch, code, vk, text=ch)
        _key(c, 'k', 'KeyK', 75, modifiers=2)
        deadline = time.time() + 4
        while time.time() < deadline:
          ks = self.frame_eval(c, 'CanvasGame408', 'window.__keys.map(x => x.k)')
          if all(x in ks for x in ('w', 'a', 'd', ' ')):
            break
          time.sleep(0.05)
        self.assertTrue(all(x in ks for x in ('w', 'a', 'd', ' ')), ks)
        self.assertFalse(c.eval("!!document.getElementById('qs-dialog')?.open"))

        # Tab from document.body on control-less canvas wraps forward to More.
        _key(c, 'Tab', 'Tab', 9)
        c.wait_for(f"document.hasFocus() && document.activeElement === document.querySelector({k_cv} + ' .lw-tool[aria-label=\"More\"]')", timeout=4)
        # Shift+Tab from More wraps symmetrically to IFRAME in BOTH Full View and Float.
        _key(c, 'Tab', 'Tab', 9, modifiers=8)
        c.wait_for("document.activeElement?.tagName === 'IFRAME'", timeout=4)
        _key(c, 'Tab', 'Tab', 9, modifiers=8)
        c.wait_for(f"document.hasFocus() && document.activeElement?.tagName === 'BUTTON' && document.querySelector({k_cv}).contains(document.activeElement)", timeout=4)
        self.assertNotEqual(c.eval("document.activeElement?.getAttribute('aria-label')"), 'More')

        # Re-enter via click on canvas; swallowed Escape keeps iframe focused; unhandled 2-step Escape leaves -> exits/docks.
        self.click_frame(c, w_cv['id'], 80, 60)
        c.wait_for("document.activeElement?.tagName === 'IFRAME'", timeout=4)
        self.frame_eval(c, 'CanvasGame408', 'window.__swallowEsc = true; window.__keys = []; true')
        _key(c, 'Escape', 'Escape', 27)
        time.sleep(0.15)
        self.assertEqual(self.frame_eval(c, 'CanvasGame408', 'window.__keys.map(x => x.k)'), ['Escape'])
        self.assertEqual(c.eval("document.activeElement?.tagName"), 'IFRAME')
        self.frame_eval(c, 'CanvasGame408', 'window.__swallowEsc = false; true')
        _key(c, 'Escape', 'Escape', 27)
        c.wait_for(f"document.activeElement === document.querySelector({k_cv} + ' .lw-frame-box')", timeout=4)
        _key(c, 'Escape', 'Escape', 27)
        c.wait_for(f"!document.querySelector({k_cv}).matches({json.dumps('.is-floating' if mode == 'float' else '.is-expanded')})", timeout=4)

    self.clean(c)
    c.close()

  def test_04_error_overlay_and_drag_and_breakpoint_regressions(self):
    other_cid = self._other_conv()
    w_err = self._send('dario', AUTOFOCUS_HTML + '<!-- err-408 -->', 'live', title='Err408', summary='Err', height_hint=140, public={}, cid=other_cid)
    w_two = self.send_widget('dario', TWO_CTRL_408, 'live', title='Two408', summary='Two', height_hint=140, public={})
    self._pin(w_err['id'], 'Err408')
    gate, orig_cls = _install_bundle_gate(self.proxy)
    self.addCleanup(setattr, self.proxy.httpd, 'RequestHandlerClass', orig_cls)
    k_err, k_two = json.dumps(self.card(w_err['id'])), json.dumps(self.card(w_two['id']))

    # 4a. Error overlay (.lw-dead): neutral container focus, Tab -> Reload, Shift+Tab -> header button, Escape minimizes.
    gate['fail_mid'] = w_err['id']
    c = self._page_opts(1440, 900)
    self.open_conv(c)
    c.wait_for("!!document.querySelector('#atrium-bar button')", timeout=8)
    c.eval(f"ensureWidgets().then((u) => u.openRuntime({w_err['id']}, {{ convId: {other_cid}, focus: true }})); true")
    c.wait_for(f"document.querySelector({k_err})?.dataset.state === 'error'", timeout=6)
    dead_info = self._assert_neutral_container(c, self.card(w_err['id']) + ' .lw-dead', 'error-overlay')
    self.assertEqual(dead_info['role'], 'region', dead_info)
    dead_a11y = c.eval(f"""(() => {{
      const el = document.querySelector({json.dumps(self.card(w_err['id']) + ' .lw-dead')});
      const descIds = (el.getAttribute('aria-describedby') || '').trim().split(/\\s+/).filter(Boolean);
      return {{
        label: el.getAttribute('aria-label'),
        descText: descIds.map((id) => document.getElementById(id)?.textContent?.trim() || '').join(' '),
      }};
    }})()""")
    self.assertEqual(dead_a11y['label'], 'Widget error', dead_a11y)
    self.assertTrue(dead_a11y['descText'], dead_a11y)
    _key(c, 'Tab', 'Tab', 9)
    c.wait_for(f"document.activeElement?.textContent?.trim() === 'Reload'", timeout=4)
    c.eval(f"document.querySelector({k_err} + ' .lw-dead').focus({{ preventScroll: true }}), true")
    _key(c, 'Tab', 'Tab', 9, modifiers=8)
    c.wait_for(f"document.activeElement?.tagName === 'BUTTON' && document.querySelector({k_err} + ' .lw-head').contains(document.activeElement)", timeout=4)
    _key(c, 'Escape', 'Escape', 27)
    c.wait_for(f"document.querySelector({k_err}).classList.contains('is-minimized')", timeout=4)
    gate['fail_mid'] = None

    # 4b. Drag <input> caret preservation & >=640 -> <640 auto-promote cases.
    self.show(c, w_two['id'])
    self.ready(c, w_two['id'])
    self.click(c, self.card(w_two['id']) + ' .lw-tool[aria-label="Float widget"]')
    c.wait_for(f"document.querySelector({k_two}).classList.contains('is-floating')", timeout=4)
    self.click_frame(c, w_two['id'], 50, 68)
    c.wait_for("document.activeElement?.tagName === 'IFRAME'", timeout=4)
    self.frame_eval(c, 'TwoCtrl408', "(() => { const el = document.getElementById('in2'); el.focus(); el.setSelectionRange(2, 2); return true; })()")
    tx, ty = c.eval(f"(() => {{ const r = document.querySelector({k_two} + ' .lw-title').getBoundingClientRect(); return [r.left + 20, r.top + r.height / 2]; }})()")
    _drag_step(c, tx, ty, -60, -20)
    c.wait_for("document.activeElement?.tagName === 'IFRAME'", timeout=4)
    self.assertEqual(self.frame_eval(c, 'TwoCtrl408', "[document.activeElement.id, document.activeElement.selectionStart]"), ['in2', 2])

    # Auto-promote while iframe focused -> preserves #in2!
    c.send('Emulation.setDeviceMetricsOverride', {'width': 639, 'height': 844, 'deviceScaleFactor': 1, 'mobile': False})
    c.eval('window.dispatchEvent(new Event("resize")), true')
    c.wait_for(f"document.querySelector({k_two}).matches('.is-staged.is-expanded')", timeout=4)
    self.assertEqual(c.eval("document.activeElement?.tagName"), 'IFRAME')
    self.assertEqual(self.frame_eval(c, 'TwoCtrl408', 'document.activeElement?.id'), 'in2')

    # Back to 1440 -> focus header More -> auto-promote -> moves focus to neutral W.card!
    c.send('Emulation.setDeviceMetricsOverride', {'width': 1440, 'height': 900, 'deviceScaleFactor': 1, 'mobile': False})
    c.eval('window.dispatchEvent(new Event("resize")), true')
    c.wait_for(f"document.querySelector({k_two}).matches('.is-staged.is-floating:not(.is-expanded)')", timeout=4)
    c.eval(f"document.querySelector({k_two} + ' .lw-tool[aria-label=\"More\"]').focus({{ preventScroll: true }}), true")
    c.send('Emulation.setDeviceMetricsOverride', {'width': 639, 'height': 844, 'deviceScaleFactor': 1, 'mobile': False})
    c.eval('window.dispatchEvent(new Event("resize")), true')
    c.wait_for(f"document.querySelector({k_two}).matches('.is-staged.is-expanded')", timeout=4)
    self._assert_neutral_container(c, self.card(w_two['id']), 'autopromote-header-to-card')

    # Back to 1440 -> open thread with user:true so data-view="thread" stays visible at 639 -> focus #compose-body -> auto-promote -> does NOT steal focus!
    c.send('Emulation.setDeviceMetricsOverride', {'width': 1440, 'height': 900, 'deviceScaleFactor': 1, 'mobile': False})
    c.eval('window.dispatchEvent(new Event("resize")), true')
    c.wait_for(f"document.querySelector({k_two}).matches('.is-staged.is-floating:not(.is-expanded)')", timeout=4)
    c.eval("S.view.mobileChatView = 'thread'; saveView(); renderTabs(); true")
    c.wait_for("document.querySelector('.chats')?.dataset.view === 'thread' && document.getElementById('compose-body').getClientRects().length > 0", timeout=4)
    c.eval("document.getElementById('compose-body').focus(), true")
    c.wait_for("document.activeElement?.id === 'compose-body'", timeout=3)
    c.send('Emulation.setDeviceMetricsOverride', {'width': 639, 'height': 844, 'deviceScaleFactor': 1, 'mobile': False})
    c.eval('window.dispatchEvent(new Event("resize")), true')
    c.wait_for(f"document.querySelector({k_two}).matches('.is-staged.is-expanded')", timeout=4)
    self.assertEqual(c.eval("document.activeElement?.id"), 'compose-body')
    self.assertFalse(c.eval(f"document.querySelector({k_two}).contains(document.activeElement)"))
    self.clean(c, ('status of 503',))
    c.close()

  def _host_focus_info(self, c, k):
    return c.eval(f"""(() => {{
      const card = document.querySelector({k});
      const ae = document.activeElement;
      if (!ae) return null;
      const cs = getComputedStyle(ae);
      const bcs = getComputedStyle(ae, '::before');
      const g = ae.querySelector?.('.lw-tl-g');
      return {{
        inCard: !!(card && card.contains(ae)),
        tag: ae.tagName,
        id: ae.id || '',
        label: ae.getAttribute('aria-label') || null,
        isTl: ae.classList.contains('is-tl'),
        isHeadLeft: ae.classList.contains('is-head-left'),
        inPhoneHead: !!ae.closest('.lw-head.has-phone-menu'),
        hasKbd: ae.classList.contains('lw-kbd-focus'),
        outlineStyle: cs.outlineStyle,
        outlineWidth: cs.outlineWidth,
        beforeOutlineStyle: bcs.outlineStyle,
        beforeOutlineWidth: bcs.outlineWidth,
        beforeBoxShadow: bcs.boxShadow,
        glyphOpacity: g ? getComputedStyle(g).opacity : null,
        anyKbdCount: card ? card.querySelectorAll('.lw-kbd-focus').length : 0,
      }};
    }})()""")

  def _iframe_focus_info(self, c, title):
    return self.frame_eval(c, title, """(() => {
      const ae = document.activeElement;
      const cs = ae ? getComputedStyle(ae) : null;
      return {
        id: ae ? (ae.id || ae.tagName) : null,
        hasKbd: !!(ae && ae.classList && ae.classList.contains('lw-kbd-focus')),
        outlineStyle: cs ? cs.outlineStyle : null,
        outlineWidth: cs ? cs.outlineWidth : null,
        anyKbdCount: document.querySelectorAll('.lw-kbd-focus').length,
      };
    })()""")

  def _wait_host_kbd_ring(self, c, k, label, timeout=2):
    deadline = time.time() + timeout
    info = None
    while time.time() < deadline:
      info = self._host_focus_info(c, k)
      if info and info['inCard'] and info['hasKbd']:
        if info['isTl']:
          if info['outlineStyle'] == 'none' and '0px 0px 0px 4px' in (info['beforeBoxShadow'] or '') and (info['glyphOpacity'] is None or info['glyphOpacity'] == '1'):
            return info
        elif info['inPhoneHead']:
          if info['outlineStyle'] == 'none' and info['beforeOutlineStyle'] != 'none' and info['beforeOutlineWidth'] == '2px':
            return info
        else:
          if info['outlineStyle'] != 'none' and info['outlineWidth'] == '2px':
            return info
      time.sleep(0.05)
    self._assert_host_kbd_ring(info, label)
    return info

  def _assert_host_kbd_ring(self, info, label):
    self.assertTrue(info and info['inCard'] and info['hasKbd'], (label, info))
    if info['isTl']:
      self.assertEqual(info['outlineStyle'], 'none', (label, info))
      self.assertIn('0px 0px 0px 4px', info['beforeBoxShadow'] or '', (label, info))
      if info['glyphOpacity'] is not None:
        self.assertEqual(info['glyphOpacity'], '1', (label, info))
    elif info['inPhoneHead']:
      self.assertEqual(info['outlineStyle'], 'none', (label, info))
      self.assertNotEqual(info['beforeOutlineStyle'], 'none', (label, info))
      self.assertEqual(info['beforeOutlineWidth'], '2px', (label, info))
    else:
      self.assertNotEqual(info['outlineStyle'], 'none', (label, info))
      self.assertEqual(info['outlineWidth'], '2px', (label, info))

  def _wait_iframe_id(self, c, title, want_id, timeout=4):
    deadline = time.time() + timeout
    info = None
    while time.time() < deadline:
      info = self._iframe_focus_info(c, title)
      if info and info['id'] == want_id:
        return info
      time.sleep(0.05)
    self.fail(f'timed out waiting for iframe activeElement {want_id}, got {info}')

  def _assert_iframe_kbd_ring(self, c, title, want_id, label):
    info = self._wait_iframe_id(c, title, want_id)
    self.assertTrue(info['hasKbd'], (label, info))
    self.assertNotEqual(info['outlineStyle'], 'none', (label, info))
    self.assertEqual(info['outlineWidth'], '2px', (label, info))
    return info

  def test_06_pointer_launch_visible_kbd_focus_and_float_bidirectional_tab(self):
    w_two = self.send_widget('dario', TWO_CTRL_408, 'live', title='TwoKbd408', summary='Two', height_hint=140, public={})
    k_two = json.dumps(self.card(w_two['id']))

    # Desktop 1440x900 (fine pointer): Full View & Float pointer launch -> visible .lw-kbd-focus ring, clear on blur/pointerdown,
    # and symmetric Float bidirectional Tab cycle (#b1 -> #in2 -> More -> Shift+Tab -> #in2 -> More -> ... -> #b1).
    c = self._page_opts(1440, 900, theme='light', coarse=False)
    self.open_conv(c)
    self.show(c, w_two['id'])
    self.ready(c, w_two['id'])

    for mode in ('expand', 'float'):
      with self.subTest(vp='1440x900', mode=mode):
        btn_lbl = 'Open full view' if mode == 'expand' else 'Float widget'
        cls = '.is-expanded:popover-open' if mode == 'expand' else '.is-floating'
        self.click(c, self.card(w_two['id']) + f' .lw-tool[aria-label="{btn_lbl}"]')
        c.wait_for(f"document.querySelector({k_two}).matches({json.dumps(cls)})", timeout=4)
        self._assert_neutral_iframe(c, k_two, 'TwoCtrl408', f'desk-launch-{mode}')
        self.assertEqual(self._host_focus_info(c, k_two)['anyKbdCount'], 0)
        self.assertEqual(self._iframe_focus_info(c, 'TwoCtrl408')['anyKbdCount'], 0)

        # Shift+Tab from neutral iframe -> last traffic light with visible ::before focus ring & glyph reveal.
        _key(c, 'Tab', 'Tab', 9, modifiers=8)
        c.wait_for(f"document.hasFocus() && document.activeElement?.classList?.contains('is-tl') && document.querySelector({k_two}).contains(document.activeElement)", timeout=4)
        self._wait_host_kbd_ring(c, k_two, f'desk-tl-{mode}')

        # Tab wraps into iframe #b1; host traffic light loses .lw-kbd-focus on blur; #b1 shows 2px ring.
        _key(c, 'Tab', 'Tab', 9)
        c.wait_for("document.activeElement?.tagName === 'IFRAME'", timeout=4)
        b1_info = self._assert_iframe_kbd_ring(c, 'TwoCtrl408', 'b1', f'desk-b1-{mode}')
        self.assertEqual(self._host_focus_info(c, k_two)['anyKbdCount'], 0)

        # Pointer-down inside iframe clears .lw-kbd-focus.
        self.click_frame(c, w_two['id'], 50, 26)
        self.assertEqual(self._iframe_focus_info(c, 'TwoCtrl408')['anyKbdCount'], 0)

        if mode == 'float':
          # Exact bidirectional Float cycle: #b1 -> Tab -> #in2 -> Tab -> More -> Shift+Tab -> #in2 -> Tab -> More -> Tab... -> #b1.
          self.frame_eval(c, 'TwoCtrl408', "document.getElementById('b1').focus(), true")
          self._wait_iframe_id(c, 'TwoCtrl408', 'b1')
          _key(c, 'Tab', 'Tab', 9)
          self._wait_iframe_id(c, 'TwoCtrl408', 'in2')
          _key(c, 'Tab', 'Tab', 9)
          c.wait_for(f"document.hasFocus() && document.activeElement === document.querySelector({k_two} + ' .lw-tool[aria-label=\"More\"]')", timeout=4)
          more_info = self._host_focus_info(c, k_two)
          self._assert_host_kbd_ring(more_info, 'float-more-fwd')
          self.assertEqual(self._iframe_focus_info(c, 'TwoCtrl408')['anyKbdCount'], 0)

          # Shift+Tab from More MUST enter #in2 (never escaping to Composer Attach).
          _key(c, 'Tab', 'Tab', 9, modifiers=8)
          c.wait_for("document.activeElement?.tagName === 'IFRAME'", timeout=4)
          self._assert_iframe_kbd_ring(c, 'TwoCtrl408', 'in2', 'float-shift-tab-in2')
          self.assertEqual(self._host_focus_info(c, k_two)['anyKbdCount'], 0)

          # Tab forward back to More, then step across all header buttons and wrap back to #b1.
          _key(c, 'Tab', 'Tab', 9)
          c.wait_for(f"document.hasFocus() && document.activeElement === document.querySelector({k_two} + ' .lw-tool[aria-label=\"More\"]')", timeout=4)
          self._wait_host_kbd_ring(c, k_two, 'float-more-again')
          wrapped_b1 = False
          for step in range(10):
            _key(c, 'Tab', 'Tab', 9)
            time.sleep(0.05)
            hi = self._host_focus_info(c, k_two)
            if hi and hi['tag'] == 'IFRAME':
              self._assert_iframe_kbd_ring(c, 'TwoCtrl408', 'b1', f'float-wrap-b1-{step}')
              self.assertEqual(hi['anyKbdCount'], 0)
              wrapped_b1 = True
              break
            self._wait_host_kbd_ring(c, k_two, f'float-header-stop-{step}')
          self.assertTrue(wrapped_b1, 'Float forward Tab did not wrap back to #b1')

          # Host pointerdown clears .lw-kbd-focus and outside click moves focus to #compose-body cleanly.
          _key(c, 'Tab', 'Tab', 9, modifiers=8)
          c.wait_for(f"document.hasFocus() && document.activeElement?.classList?.contains('is-tl')", timeout=4)
          self._wait_host_kbd_ring(c, k_two, 'float-before-outside-click')
          self.click(c, '#compose-body')
          c.wait_for("document.activeElement?.id === 'compose-body'", timeout=4)
          self.assertEqual(c.eval("document.querySelectorAll('.lw-kbd-focus').length"), 0)

          # Refocus floating header button via keyboard check -> 2-step Escape docks cleanly.
          self.click_frame(c, w_two['id'], 50, 26)
          c.wait_for("document.activeElement?.tagName === 'IFRAME'", timeout=4)

        _key(c, 'Escape', 'Escape', 27)
        c.wait_for(f"document.activeElement === document.querySelector({k_two} + ' .lw-frame-box')", timeout=3)
        _key(c, 'Escape', 'Escape', 27)
        c.wait_for(f"!document.querySelector({k_two}).matches({json.dumps('.is-expanded' if mode == 'expand' else '.is-floating')})", timeout=4)
    self.clean(c)
    c.close()

    # Tablet 768x1024 (coarse pointer, .lw-head.has-phone-menu): Full View & Dock/Float pointer launches -> visible ::before ring (no double outline).
    t = self._page_opts(768, 1024, theme='dark', coarse=True)
    self.open_conv(t)
    self.show(t, w_two['id'])
    t.wait_for(f"!!document.querySelector({k_two} + ' .lw-head.has-phone-menu')", timeout=6)
    self.ready(t, w_two['id'])

    for mode in ('expand', 'float'):
      with self.subTest(vp='768x1024', mode=mode):
        act = 'expand' if mode == 'expand' else 'float'
        cls = '.is-expanded:popover-open' if mode == 'expand' else '.is-floating'
        direct_lbl = 'Open full view' if mode == 'expand' else 'Dock at the top'
        has_direct = t.eval(f"(() => {{ const b = document.querySelector({k_two} + ' .lw-tool[aria-label={json.dumps(direct_lbl)}]'); return !!(b && !b.hidden && b.getClientRects().length); }})()")
        if has_direct:
          self.click(t, self.card(w_two['id']) + f' .lw-tool[aria-label="{direct_lbl}"]')
        else:
          self.click(t, self.card(w_two['id']) + ' .lw-tool[aria-label="More"]')
          t.wait_for(f"!!document.querySelector('.lw-menu [data-lw-act={json.dumps(act)}]')", timeout=3)
          self.click(t, f'.lw-menu [data-lw-act="{act}"]')
        t.wait_for(f"document.querySelector({k_two}).matches({json.dumps(cls)})", timeout=4)
        self._assert_neutral_iframe(t, k_two, 'TwoCtrl408', f'tab-launch-{mode}')
        self.assertEqual(self._host_focus_info(t, k_two)['anyKbdCount'], 0)
        self.assertEqual(self._iframe_focus_info(t, 'TwoCtrl408')['anyKbdCount'], 0)

        # Shift+Tab from neutral iframe -> .lw-head.has-phone-menu .lw-tool with ::before outline only (no double outline).
        _key(t, 'Tab', 'Tab', 9, modifiers=8)
        t.wait_for(f"document.hasFocus() && document.activeElement?.classList?.contains('lw-tool') && document.querySelector({k_two}).contains(document.activeElement)", timeout=4)
        self._wait_host_kbd_ring(t, k_two, f'tab-shift-tab-{mode}')

        # Tab back into iframe #b1 -> host loses .lw-kbd-focus; #b1 shows 2px outline.
        _key(t, 'Tab', 'Tab', 9)
        t.wait_for("document.activeElement?.tagName === 'IFRAME'", timeout=4)
        self._assert_iframe_kbd_ring(t, 'TwoCtrl408', 'b1', f'tab-b1-{mode}')
        self.assertEqual(self._host_focus_info(t, k_two)['anyKbdCount'], 0)

        # Pointer-down on card title clears any .lw-kbd-focus.
        _key(t, 'Tab', 'Tab', 9, modifiers=8)
        t.wait_for(f"document.hasFocus() && document.activeElement?.classList?.contains('lw-kbd-focus')", timeout=4)
        self.click(t, self.card(w_two['id']) + ' .lw-title')
        t.wait_for("document.querySelectorAll('.lw-kbd-focus').length === 0", timeout=3)

        # Exit cleanly via Escape.
        self.click_frame(t, w_two['id'], 50, 26)
        t.wait_for("document.activeElement?.tagName === 'IFRAME'", timeout=4)
        _key(t, 'Escape', 'Escape', 27)
        t.wait_for(f"document.activeElement === document.querySelector({k_two} + ' .lw-frame-box')", timeout=3)
        _key(t, 'Escape', 'Escape', 27)
        t.wait_for(f"!document.querySelector({k_two}).matches({json.dumps('.is-expanded' if mode == 'expand' else '.is-floating')})", timeout=4)
    self.clean(t)
    t.close()


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task408RemoteTrustE2E(unittest.TestCase):
  board_click = t335.Task335E2E.board_click
  board_point = staticmethod(t335.Task335E2E.board_point)
  _click_and_wait_reload = t335.Task335E2E._click_and_wait_reload
  _start_tls_server = t335.Task335E2E._start_tls_server
  _stop_server = t335.Task335E2E._stop_server
  _setup_partner_org = t335.Task335E2E._setup_partner_org
  _login_chrome_owner = t335.Task335E2E._login_chrome_owner
  orgs = t335.Task335E2E.orgs
  open_thread = t335.Task335E2E.open_thread
  key = t335.Task335E2E.key
  _base = t335.Task335E2E
  open_page = t401.Task401Part2E2E.open_page
  post_widget = t401.Task401Part2E2E.post_widget
  clean_console = t401.Task401Part2E2E.clean_console

  @classmethod
  def setUpClass(cls):
    cls._base.setUpClass()
    cls.openssl = cls._base.openssl

  def test_05_remote_trust_neutral_container_tab_escape_and_sse_swap(self):
    for width, height in ((1440, 900), (390, 844)):
      with self.subTest(width=width):
        o = self.orgs(f't408-{width}')
        home, partner, org_id = o['home'], o['partner'], o['partner_org']
        h_owner = o['h_owner']
        cid = partner['e_proj']['conversation_id']
        r_mid = self.post_widget(partner['e_agent'], cid, 'Trust408')
        st, lay = h_owner.call('GET', '/api/v1/atrium')
        self.assertEqual(st, 200, lay)
        st, lay = h_owner.call('POST', '/api/v1/atrium/ops', {
          'expected_rev': lay['rev'],
          'ops': [{
            'op': 'remote_pin', 'saved_guest_org_id': org_id, 'remote_conv_id': cid, 'remote_message_id': r_mid,
            'cached_title': 'Trust408', 'label': 'Trust408', 'icon_ref': 'glyph:spark:dusk', 'folder_id': None, 'before': None,
          }],
        })
        self.assertEqual(st, 200, lay)
        r_item = next(x for x in lay['remote_items'] if x['remote_message_id'] == r_mid)
        staged_sel = f'#widget-stage .lw-card[data-lw-scope="org:{org_id}"][data-widget-mid="{r_mid}"]'

        c = self.open_page(home['base'], width, height, theme='light')
        if width < 640:
          c.wait_for("!!document.querySelector('#atrium-bar [data-at-overflow=\"1\"]')", timeout=10)
          self.board_click(c, '#atrium-bar [data-at-overflow="1"]')
          c.wait_for(f"document.querySelector('#atrium-drawer-sheet [data-at-remote-item=\"{r_item['id']}\"]')?.getAttribute('data-org-state') === 'connected'", timeout=12)
          self.board_click(c, f'#atrium-drawer-sheet [data-at-remote-item="{r_item["id"]}"]')
        else:
          c.wait_for(f"document.querySelector('#atrium-bar [data-at-remote-item=\"{r_item['id']}\"]')?.getAttribute('data-org-state') === 'connected'", timeout=12)
          self.board_click(c, f'#atrium-bar [data-at-remote-item="{r_item["id"]}"]')
        c.wait_for(f"document.querySelector({json.dumps(staged_sel)})?.dataset.state === 'trust'", timeout=12)

        info = c.eval(f"""(() => {{
          const t = document.querySelector({json.dumps(staged_sel + ' .lw-trust')});
          const ae = document.activeElement;
          const cs = ae ? getComputedStyle(ae) : null;
          const lblIds = (t?.getAttribute('aria-labelledby') || '').trim().split(/\\s+/).filter(Boolean);
          const descIds = (t?.getAttribute('aria-describedby') || '').trim().split(/\\s+/).filter(Boolean);
          return {{
            isTrust: !!(t && ae === t),
            ti: t ? t.tabIndex : null,
            role: t ? t.getAttribute('role') : null,
            lblText: lblIds.map((id) => document.getElementById(id)?.textContent?.trim() || '').join(' '),
            descText: descIds.map((id) => document.getElementById(id)?.textContent?.trim() || '').join(' '),
            outline: cs ? cs.outlineStyle : null,
            anyBtn: !!t?.querySelector('button:focus-visible'),
          }};
        }})()""")
        self.assertEqual({k: info[k] for k in ('isTrust', 'ti', 'role', 'outline', 'anyBtn')},
          {'isTrust': True, 'ti': -1, 'role': 'region', 'outline': 'none', 'anyBtn': False}, info)
        self.assertTrue(info['lblText'].startswith('Widget from '), info)
        self.assertIn('sandboxed', info['descText'], info)

        # Shift+Tab from .lw-trust reaches preceding header button; Tab from .lw-trust reaches Run widget.
        self.key(c, 'Tab', 9, modifiers=8)
        c.wait_for(f"document.activeElement?.tagName === 'BUTTON' && document.querySelector({json.dumps(staged_sel + ' .lw-head')}).contains(document.activeElement)", timeout=4)
        c.eval(f"document.querySelector({json.dumps(staged_sel + ' .lw-trust')}).focus({{ preventScroll: true }}), true")
        self.key(c, 'Tab', 9)
        c.wait_for(f"document.activeElement?.matches({json.dumps(staged_sel + ' .lw-trust .lw-run')})", timeout=4)

        # Mid-interaction SSE swap preserves .lw-run focus.
        partner['e_agent'].call('PATCH', f'/api/v1/messages/{r_mid}/widget', {
          'expected_rev': 1, 'html': t351.PROBE_V2 + '<!-- t408-sse -->', 'summary': 'SSE swap 2',
        })
        c.wait_for(f"document.querySelector({json.dumps(staged_sel + ' .lw-trust-sum')})?.textContent === 'SSE swap 2'", timeout=10)
        self.assertTrue(c.eval(f"document.activeElement?.matches({json.dumps(staged_sel + ' .lw-trust .lw-run')})"))

        # Escape minimizes.
        self.key(c, 'Escape', 27)
        # Task #440: minimizing never hands focus to the Atrium launcher; it rests on the chat or the page.
        c.wait_for(f"(() => {{ const a = document.activeElement; return !!a && !a.closest({json.dumps(staged_sel)}) && !a.closest('#atrium-bar, .atrium-pop'); }})()", timeout=6)
        self.clean_console(c)


if __name__ == '__main__':
  unittest.main()
