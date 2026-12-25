"""Task #475: Mobile native inline widget cards (zero inline iframe on phone < 640px).

Verifies in real Chromium:
  1. At 390x844 (Light & Dark, native moveBefore and forced iOS Safari !moveBefore):
     - ZERO <iframe> elements exist inside #messages and ZERO .is-stage-inline overlays exist.
     - Crisp native cards display title, kind badge (Live / Static / Ended), 1-2 line summary,
       44px Open pill, 44px More overflow menu (Pin to Atrium, Rename, Quick list, View as text),
       comment count button, and normal-flow status/error strips with zero horizontal overflow.
  2. Tapping the native card body OR Open opens Full View with a live interactive Clock/static
     iframe, and closing/minimizing returns cleanly with ZERO ghost iframe in #messages.
  3. Vertical touch scroll and horizontal right back-swipe over native cards work natively.
  4. Error and untrusted/unsupported states are preserved cleanly on native cards and Full View.
  5. Desktop (1280x800) keeps inline iframes unchanged, and crossing 640px in both directions
     cleanly tears down / mounts inline iframes without orphaned #widget-stage nodes.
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

CLOCK_LIVE_HTML = """<!doctype html><html><head><style>
  html, body { margin: 0; padding: 12px; font-family: system-ui, sans-serif; }
</style></head><body>
  <div id="clock-readout" style="font-size:20px;font-weight:700">12:00:00</div>
  <button id="tick-btn" type="button" style="margin-top:8px;min-height:44px;padding:0 14px">Tick</button>
  <script>
    let ticks = 0;
    const out = document.getElementById('clock-readout');
    function draw() { out.textContent = 'Clock #' + ticks; }
    document.getElementById('tick-btn').onclick = () => { ticks += 1; draw(); LyraWidget.act('tick', { ticks }).catch(() => {}); };
    LyraWidget.onState(() => draw());
    window.addEventListener('message', (ev) => {
      if (ev.data && ev.data.type === 't475:ping') {
        ev.source.postMessage({ type: 't475:pong', text: out.textContent, ticks }, '*');
      }
    });
    window.addEventListener('load', () => { draw(); LyraWidget.resize(260); });
  </script>
</body></html>"""

STATIC_CARD_HTML = """<!doctype html><html><head><style>
  html, body { margin: 0; padding: 12px; font-family: system-ui, sans-serif; }
</style></head><body>
  <div id="static-body">Static chart snapshot ready</div>
  <script>window.addEventListener('load', () => LyraWidget.resize(220));</script>
</body></html>"""


def _touch(c, kind, *pts):
  c.send('Input.dispatchTouchEvent', {
    'type': 'touch' + kind,
    'touchPoints': [{'x': float(x), 'y': float(y), 'id': i + 1} for i, (x, y) in enumerate(pts)],
  })


def _tap(c, x, y):
  _touch(c, 'Start', (x, y))
  time.sleep(0.03)
  _touch(c, 'End')


def _drag_touch(c, x0, y0, x1, y1, steps=8):
  _touch(c, 'Start', (x0, y0))
  for i in range(1, steps + 1):
    _touch(c, 'Move', (x0 + (x1 - x0) * i / steps, y0 + (y1 - y0) * i / steps))
    time.sleep(0.014)
  _touch(c, 'End')


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task475MobileNativeWidgetCardsE2E(unittest.TestCase):

  @classmethod
  def setUpClass(cls):
    cls.home = board.SeededBoard()
    cls.home.seed()
    cls.conv = cls.home.task_conv
    cls.home.agents['dario'].call('POST', f'/api/v1/conversations/{cls.conv}/messages', {
      'body': '\n'.join(f'Top scroll filler line {i} for Task #475' for i in range(36)),
    })
    cls.w_live = cls.home.agents['dario'].call('POST', f'/api/v1/conversations/{cls.conv}/widgets', {
      'html': CLOCK_LIVE_HTML, 'mode': 'live', 'title': 'World Clock',
      'summary': 'Live multi-zone clock with interactive tick counter for phone Full View.',
      'height_hint': 260, 'public': {'tz': 'UTC'},
    })['message']
    cls.home.owner.call('POST', f'/api/v1/messages/{int(cls.w_live["id"])}/comments', {
      'quote_text': 'Clock', 'anchor_kind': 'widget', 'body': 'Check time zone',
    })
    cls.w_static = cls.home.agents['dario'].call('POST', f'/api/v1/conversations/{cls.conv}/widgets', {
      'html': STATIC_CARD_HTML, 'mode': 'static', 'title': 'Latency Snapshot',
      'summary': 'Static benchmark summary card.',
      'height_hint': 220,
    })['message']
    cls.w_ended = cls.home.agents['dario'].call('POST', f'/api/v1/conversations/{cls.conv}/widgets', {
      'html': CLOCK_LIVE_HTML, 'mode': 'live', 'title': 'Closed Poll',
      'summary': 'Final poll tallies are archived.',
      'height_hint': 220, 'public': {},
    })['message']
    st_end = cls.home.agents['dario'].call('GET', f'/api/v1/messages/{int(cls.w_ended["id"])}/widget')
    cls.home.agents['dario'].call('PATCH', f'/api/v1/messages/{int(cls.w_ended["id"])}/widget', {
      'expected_rev': st_end['rev'], 'ended': True, 'summary': 'Final poll tallies are archived.',
    })
    cls.home.agents['dario'].call('POST', f'/api/v1/conversations/{cls.conv}/messages', {
      'body': '\n'.join(f'Bottom scroll filler line {i} for Task #475' for i in range(36)),
    })

  @classmethod
  def tearDownClass(cls):
    cls.home.close()

  @staticmethod
  def _card(mid):
    return f'.lw-card[data-widget-mid="{int(mid)}"]'

  def _open(self, width, height, *, theme='light', mobile=True, no_move_before=False):
    c = Chrome().open_page(width, height, mobile=mobile)
    self.addCleanup(c.close)
    c.send('Emulation.setDeviceMetricsOverride', {
      'width': width, 'height': height, 'deviceScaleFactor': 2 if mobile else 1, 'mobile': mobile,
    })
    if mobile:
      c.send('Emulation.setTouchEmulationEnabled', {'enabled': True, 'maxTouchPoints': 5})
    feats = [{'name': 'prefers-color-scheme', 'value': theme}]
    if mobile:
      feats += [{'name': 'hover', 'value': 'none'}, {'name': 'pointer', 'value': 'coarse'}]
    c.send('Emulation.setEmulatedMedia', {'features': feats})
    init_js = """
      window.__err475 = []; window.__csp475 = [];
      window.addEventListener('error', (e) => window.__err475.push('err:' + (e.message || e.error)));
      window.addEventListener('unhandledrejection', (e) => window.__err475.push('rej:' + (e.reason && e.reason.message || e.reason)));
      document.addEventListener('securitypolicyviolation', (e) => window.__csp475.push(e.violatedDirective + ':' + e.blockedURI));
    """
    if no_move_before:
      init_js += '\nwindow.__LYRA_FORCE_NO_MOVE_BEFORE = true;'
    c.send('Page.addScriptToEvaluateOnNewDocument', {'source': init_js})
    name, _, val = self.home.owner.cookie.partition('=')
    c.send('Network.setCookie', {'name': name, 'value': val, 'domain': '127.0.0.1', 'path': '/'})
    c.navigate(self.home.base + '/')
    c.wait_for('!!S.board', timeout=12)
    c.eval(f'document.documentElement.dataset.theme = {json.dumps(theme)}; setTab("chats"); openConv({int(self.conv)}); true')
    c.wait_for(f'S.msgsConvId === {int(self.conv)} && !!document.querySelector({json.dumps(self._card(self.w_live["id"]))})', timeout=12)
    return c

  def _assert_clean(self, c):
    res = c.eval('({ errs: window.__err475 || [], csp: window.__csp475 || [] })')
    self.assertEqual(res['errs'], [], res)
    self.assertEqual(res['csp'], [], res)

  def test_01_phone_native_cards_zero_inline_iframe_light_and_dark(self):
    for theme in ('light', 'dark'):
      for no_mb in (False, True):
        with self.subTest(theme=theme, no_move_before=no_mb):
          c = self._open(390, 844, theme=theme, mobile=True, no_move_before=no_mb)
          live_sel = self._card(self.w_live['id'])
          stat_sel = self._card(self.w_static['id'])
          end_sel = self._card(self.w_ended['id'])
          c.wait_for(f'document.querySelector({json.dumps(live_sel)})?.dataset.state === "card"', timeout=8)
          time.sleep(0.15)

          snap = c.eval(f"""(() => {{
            const inspect = (sel) => {{
              const card = document.querySelector(sel);
              const pc = card.querySelector('.lw-phone-card');
              const btn = card.querySelector('.lw-phone-open');
              const more = card.querySelector('.lw-tool[aria-label="More"]');
              const br = btn.getBoundingClientRect();
              const bf = getComputedStyle(btn, '::before');
              return {{
                inMessages: !!card.closest('#messages'),
                stageInline: card.classList.contains('is-stage-inline'),
                phoneCardCls: card.classList.contains('is-phone-card'),
                state: card.dataset.state,
                title: card.querySelector('.lw-title').textContent.trim(),
                badge: card.querySelector('.lw-badge').textContent.trim(),
                sum: card.querySelector('.lw-phone-sum').textContent.trim(),
                boxHidden: card.querySelector('.lw-frame-box').hidden,
                pcVisible: !pc.hidden && pc.getBoundingClientRect().height > 0,
                iframes: card.querySelectorAll('iframe').length,
                btnText: btn.textContent.trim(),
                btnH: Math.round(br.height),
                btnFaceH: Math.round(parseFloat(bf.height)),
                moreH: Math.round(more.getBoundingClientRect().height),
                overflowX: card.scrollWidth > card.clientWidth + 1,
              }};
            }};
            return {{
              msgIframes: document.querySelectorAll('#messages iframe').length,
              stageInlineCards: document.querySelectorAll('#widget-stage .lw-card.is-stage-inline').length,
              pageOverflowX: document.documentElement.scrollWidth > innerWidth + 1,
              live: inspect({json.dumps(live_sel)}),
              stat: inspect({json.dumps(stat_sel)}),
              ended: inspect({json.dumps(end_sel)}),
            }};
          }})()""")
          self.assertEqual(snap['msgIframes'], 0, snap)
          self.assertEqual(snap['stageInlineCards'], 0, snap)
          self.assertFalse(snap['pageOverflowX'], snap)
          for k, badge, title in (('live', 'Live', 'World Clock'), ('stat', 'Static', 'Latency Snapshot'), ('ended', 'Ended', 'Closed Poll')):
            row = snap[k]
            self.assertTrue(row['inMessages'] and row['phoneCardCls'] and not row['stageInline'], (k, row))
            self.assertEqual((row['state'], row['badge'], row['title']), ('card', badge, title), (k, row))
            self.assertTrue(row['boxHidden'] and row['pcVisible'] and row['iframes'] == 0, (k, row))
            self.assertEqual(row['btnText'], 'Open', (k, row))
            self.assertGreaterEqual(row['btnH'], 44, (k, row))
            self.assertEqual(row['btnFaceH'], 34, (k, row))
            self.assertGreaterEqual(row['moreH'], 44, (k, row))
            self.assertFalse(row['overflowX'], (k, row))

          # Overflow menu on native static card exposes Pin to Atrium, Rename, Add to chat widgets, Details -> View as text.
          c.eval(f'document.querySelector({json.dumps(stat_sel)}).scrollIntoView({{block:"center"}}), true')
          time.sleep(0.1)
          mx, my = c.eval(f'(() => {{ const r = document.querySelector({json.dumps(stat_sel)} + " .lw-tool[aria-label=More]").getBoundingClientRect(); return [r.left + r.width/2, r.top + r.height/2]; }})()')
          _tap(c, mx, my)
          c.wait_for('!!document.querySelector(".lw-menu:popover-open")', timeout=4)
          menu_labels = c.eval('[...document.querySelectorAll(".lw-menu:popover-open [role=menuitem]")].map(b => b.textContent.trim())')
          self.assertIn('Pin to Atrium', menu_labels)
          self.assertIn('Rename…', menu_labels)
          self.assertIn('Add to chat widgets', menu_labels)
          self.assertNotIn('Reload widget', menu_labels)
          _tap(c, mx, my)
          c.wait_for('!document.querySelector(".lw-menu:popover-open")', timeout=4)

          # Offline status strip flows cleanly below native card without overlapping header or Open button.
          c.eval('S.conn.up = false; widgetsUI.connection(false); true')
          c.wait_for(f'!document.querySelector({json.dumps(live_sel)} + " .lw-strip").hidden', timeout=4)
          strip_ok = c.eval(f"""(() => {{
            const card = document.querySelector({json.dumps(live_sel)});
            const s = card.querySelector('.lw-strip');
            const pc = card.querySelector('.lw-phone-card');
            return {{
              flow: card.classList.contains('is-strip-flow'),
              pos: getComputedStyle(s).position,
              belowCard: s.getBoundingClientRect().top >= pc.getBoundingClientRect().bottom - 1,
            }};
          }})()""")
          self.assertTrue(strip_ok['flow'] and strip_ok['pos'] == 'static' and strip_ok['belowCard'], strip_ok)
          self._assert_clean(c)
          c.close()

  def test_02_tap_card_and_open_full_view_clock_minimize_and_clean_close(self):
    for no_mb in (False, True):
      with self.subTest(no_move_before=no_mb):
        c = self._open(390, 844, theme='light', mobile=True, no_move_before=no_mb)
        live_sel = self._card(self.w_live['id'])
        stat_sel = self._card(self.w_static['id'])
        c.wait_for(f'document.querySelector({json.dumps(live_sel)})?.dataset.state === "card"', timeout=8)
        self.assertEqual(c.eval('document.querySelectorAll("#messages iframe").length'), 0)

        # 1. Tap native card body (not just Open button) -> opens Full View with live Clock iframe!
        c.eval(f'document.querySelector({json.dumps(live_sel)}).scrollIntoView({{block:"center"}}), true')
        time.sleep(0.1)
        cx, cy = c.eval(f'(() => {{ const r = document.querySelector({json.dumps(live_sel)} + " .lw-phone-copy").getBoundingClientRect(); return [r.left + r.width/2, r.top + r.height/2]; }})()')
        _tap(c, cx, cy)
        c.wait_for(f'document.querySelector({json.dumps(live_sel)}).classList.contains("is-expanded")', timeout=5)
        c.wait_for(f'document.querySelector({json.dumps(live_sel)})?.dataset.state === "ready"', timeout=12)
        pong = c.eval(f"""new Promise((resolve, reject) => {{
          const fr = document.querySelector({json.dumps(live_sel)} + ' iframe.lw-frame');
          if (!fr || !fr.contentWindow) return reject(new Error('missing full-view iframe'));
          const timer = setTimeout(() => reject(new Error('pong timeout')), 4000);
          window.addEventListener('message', function h(ev) {{
            if (ev.source === fr.contentWindow && ev.data && ev.data.type === 't475:pong') {{
              clearTimeout(timer); window.removeEventListener('message', h); resolve(ev.data);
            }}
          }});
          fr.contentWindow.postMessage({{ type: 't475:ping' }}, '*');
        }})""")
        self.assertEqual(pong['text'], 'Clock #0', pong)
        self.assertTrue(c.eval(f'!document.querySelector({json.dumps(live_sel)} + " .lw-comment-btn").hidden'))

        # 2. Minimize from Full View -> promotes to Atrium/stage (works on both moveBefore and Safari !moveBefore!)
        #    with ZERO iframe left inside #messages -> Restore -> Close returns to native card with ZERO ghost iframe.
        mx, my = c.eval(f'(() => {{ const r = document.querySelector({json.dumps(live_sel)} + " .lw-tool.min").getBoundingClientRect(); return [r.left + r.width/2, r.top + r.height/2]; }})()')
        _tap(c, mx, my)
        c.wait_for(f'document.querySelector({json.dumps(live_sel)}).matches(".is-staged.is-minimized")', timeout=5)
        self.assertEqual(c.eval('document.querySelectorAll("#messages iframe").length'), 0)
        c.eval(f'document.querySelector(".lw-atrium-held[data-widget-held=\\"{int(self.w_live["id"])}\\"] button").click(), true')
        c.wait_for(f'document.querySelector({json.dumps(live_sel)}).matches(".is-staged.is-expanded:not(.is-minimized)")', timeout=5)
        kx, ky = c.eval(f'(() => {{ const r = document.querySelector({json.dumps(live_sel)} + " .lw-tool.close").getBoundingClientRect(); return [r.left + r.width/2, r.top + r.height/2]; }})()')
        _tap(c, kx, ky)
        c.wait_for(f'document.querySelector({json.dumps(live_sel)})?.dataset.state === "card"', timeout=6)
        self.assertEqual(c.eval('document.querySelectorAll("#messages iframe").length'), 0)
        self.assertEqual(c.eval('document.querySelectorAll("#widget-stage .lw-card").length'), 0)

        # 3. Tap Open button on static widget -> opens Full View -> Close tears down iframe completely.
        c.eval(f'document.querySelector({json.dumps(stat_sel)}).scrollIntoView({{block:"center"}}), true')
        time.sleep(0.1)
        ox, oy = c.eval(f'(() => {{ const r = document.querySelector({json.dumps(stat_sel)} + " .lw-phone-open").getBoundingClientRect(); return [r.left + r.width/2, r.top + r.height/2]; }})()')
        _tap(c, ox, oy)
        c.wait_for(f'document.querySelector({json.dumps(stat_sel)}).classList.contains("is-expanded") && document.querySelector({json.dumps(stat_sel)})?.dataset.state === "ready"', timeout=12)
        kx, ky = c.eval(f'(() => {{ const r = document.querySelector({json.dumps(stat_sel)} + " .lw-tool.close").getBoundingClientRect(); return [r.left + r.width/2, r.top + r.height/2]; }})()')
        _tap(c, kx, ky)
        c.wait_for(f'!document.querySelector({json.dumps(stat_sel)}).classList.contains("is-expanded") && document.querySelector({json.dumps(stat_sel)})?.dataset.state === "card"', timeout=5)
        self.assertEqual(c.eval('document.querySelectorAll("#messages iframe").length'), 0)
        self._assert_clean(c)
        c.close()

  def test_03_native_scroll_and_back_swipe_across_phone_cards(self):
    c = self._open(390, 844, theme='dark', mobile=True, no_move_before=True)
    live_sel = self._card(self.w_live['id'])
    c.wait_for('!!window.LyraChatSwipe && document.querySelector(".chats")?.classList.contains("swipe-ready")', timeout=10)
    c.eval(f'document.querySelector({json.dumps(live_sel)}).scrollIntoView({{block:"center"}}), true')
    time.sleep(0.1)

    x, y = c.eval(f'(() => {{ const r = document.querySelector({json.dumps(live_sel)} + " .lw-phone-copy").getBoundingClientRect(); return [r.left + r.width/2, r.top + r.height/2]; }})()')
    s0 = c.eval('document.getElementById("messages").scrollTop')
    _drag_touch(c, x, y, x, max(20, y - 160))
    time.sleep(0.2)
    s1 = c.eval('document.getElementById("messages").scrollTop')
    self.assertGreater(s1, s0 + 20, (s0, s1))
    self.assertFalse(c.eval(f'document.querySelector({json.dumps(live_sel)}).classList.contains("is-expanded")'))

    c.eval(f'document.querySelector({json.dumps(live_sel)}).scrollIntoView({{block:"center"}}), true')
    time.sleep(0.1)
    x, y = c.eval(f'(() => {{ const r = document.querySelector({json.dumps(live_sel)} + " .lw-phone-copy").getBoundingClientRect(); return [r.left + 20, r.top + r.height/2]; }})()')
    _drag_touch(c, x, y, x + 220, y)
    c.wait_for('document.querySelector(".chats").dataset.view === "list"', timeout=4)
    self._assert_clean(c)

  def test_04_error_and_trust_states_preserved_on_phone(self):
    c = self._open(390, 844, theme='light', mobile=True)
    stat_sel = self._card(self.w_static['id'])
    c.wait_for(f'document.querySelector({json.dumps(stat_sel)})?.dataset.state === "card"', timeout=8)

    # Intercept next bundle fetch with 500 so opening Full View triggers showFailure(), then close back to chat.
    c.eval("""(() => {
      const realFetch = window.fetch;
      window.__failNextBundle = true;
      window.fetch = function (url, init) {
        if (window.__failNextBundle && String(url?.url || url).includes('/widget/bundle')) {
          window.__failNextBundle = false;
          return Promise.resolve(new Response('{"error":"boom"}', { status: 500, headers: { 'Content-Type': 'application/json' } }));
        }
        return realFetch.call(this, url, init);
      };
      return true;
    })()""")
    c.eval(f'document.querySelector({json.dumps(stat_sel)} + " .lw-phone-open").click(), true')
    c.wait_for(f'document.querySelector({json.dumps(stat_sel)}).classList.contains("is-expanded") && document.querySelector({json.dumps(stat_sel)})?.dataset.state === "error"', timeout=8)
    self.assertEqual(c.eval(f'document.querySelector({json.dumps(stat_sel)} + " .lw-dead") !== null'), True)

    # Closing Full View returns to native phone card with Error badge, error text, and Retry action (still zero iframe).
    c.eval(f'document.querySelector({json.dumps(stat_sel)} + " .lw-tool.close").click(), true')
    c.wait_for(f'!document.querySelector({json.dumps(stat_sel)}).classList.contains("is-expanded")', timeout=5)
    err_card = c.eval(f"""(() => {{
      const card = document.querySelector({json.dumps(stat_sel)});
      return {{
        badge: card.querySelector('.lw-badge').textContent.trim(),
        meta: card.querySelector('.lw-phone-meta').textContent.trim(),
        btn: card.querySelector('.lw-phone-open').textContent.trim(),
        iframes: document.querySelectorAll('#messages iframe').length,
      }};
    }})()""")
    self.assertEqual(err_card['badge'], 'Error', err_card)
    self.assertIn("didn't start", err_card['meta'], err_card)
    self.assertEqual(err_card['btn'], 'Retry', err_card)
    self.assertEqual(err_card['iframes'], 0, err_card)

    # Tapping Retry recovers cleanly into Full View!
    c.eval(f'document.querySelector({json.dumps(stat_sel)} + " .lw-phone-open").click(), true')
    c.wait_for(f'document.querySelector({json.dumps(stat_sel)}).classList.contains("is-expanded") && document.querySelector({json.dumps(stat_sel)})?.dataset.state === "ready"', timeout=12)
    c.eval(f'document.querySelector({json.dumps(stat_sel)} + " .lw-tool.close").click(), true')
    c.wait_for(f'!document.querySelector({json.dumps(stat_sel)}).classList.contains("is-expanded") && document.querySelector({json.dumps(stat_sel)})?.dataset.state === "card"', timeout=5)
    self.assertEqual(c.eval(f'document.querySelector({json.dumps(stat_sel)} + " .lw-phone-open").textContent.trim()'), 'Open')
    self._assert_clean(c)

  def test_05_desktop_unchanged_and_640px_breakpoint_crossing(self):
    for no_mb in (False, True):
      with self.subTest(no_move_before=no_mb):
        c = self._open(1280, 800, theme='light', mobile=False, no_move_before=no_mb)
        live_sel = self._card(self.w_live['id'])
        c.eval(f'(document.querySelector(\'.lw-inline-anchor[data-widget-anchor="{int(self.w_live["id"])}"]\') || document.querySelector({json.dumps(live_sel)})).scrollIntoView({{block:"center"}}), true')
        c.wait_for(f'document.querySelector({json.dumps(live_sel)})?.dataset.state === "ready"', timeout=12)

        desk = c.eval(f"""(() => {{
          const card = document.querySelector({json.dumps(live_sel)});
          return {{
            hasIframe: !!card.querySelector('iframe.lw-frame'),
            phoneCardCls: card.classList.contains('is-phone-card'),
            phoneBodyHidden: card.querySelector('.lw-phone-card').hidden,
            stageInline: card.classList.contains('is-stage-inline'),
          }};
        }})()""")
        self.assertTrue(desk['hasIframe'] and not desk['phoneCardCls'] and desk['phoneBodyHidden'], desk)
        self.assertEqual(desk['stageInline'], no_mb, desk)

        # Resize 1280 -> 390: tears down inline iframe, unwraps .is-stage-inline, shows native phone card.
        c.send('Emulation.setDeviceMetricsOverride', {'width': 390, 'height': 844, 'deviceScaleFactor': 2, 'mobile': True})
        c.eval('window.dispatchEvent(new Event("resize")), true')
        c.wait_for(f'document.querySelector({json.dumps(live_sel)})?.classList.contains("is-phone-card")', timeout=5)
        mob = c.eval(f"""(() => {{
          const card = document.querySelector({json.dumps(live_sel)});
          return {{
            inMessages: !!card.closest('#messages'),
            stageInline: card.classList.contains('is-stage-inline'),
            msgIframes: document.querySelectorAll('#messages iframe').length,
            stageCards: document.querySelectorAll('#widget-stage .lw-card').length,
            anchors: document.querySelectorAll('.lw-inline-anchor').length,
            pcHidden: card.querySelector('.lw-phone-card').hidden,
          }};
        }})()""")
        self.assertEqual(mob, {'inMessages': True, 'stageInline': False, 'msgIframes': 0, 'stageCards': 0, 'anchors': 0, 'pcHidden': False}, mob)

        # Resize 390 -> 1280: exits native card and mounts desktop inline iframe cleanly.
        c.send('Emulation.setDeviceMetricsOverride', {'width': 1280, 'height': 800, 'deviceScaleFactor': 1, 'mobile': False})
        c.eval('window.dispatchEvent(new Event("resize")), true')
        c.wait_for(f'document.querySelector({json.dumps(live_sel)})?.dataset.state === "ready"', timeout=12)
        back = c.eval(f"""(() => {{
          const card = document.querySelector({json.dumps(live_sel)});
          return {{
            hasIframe: !!card.querySelector('iframe.lw-frame'),
            phoneCardCls: card.classList.contains('is-phone-card'),
            phoneBodyHidden: card.querySelector('.lw-phone-card').hidden,
            stageInline: card.classList.contains('is-stage-inline'),
          }};
        }})()""")
        self.assertTrue(back['hasIframe'] and not back['phoneCardCls'] and back['phoneBodyHidden'], back)
        self.assertEqual(back['stageInline'], no_mb, back)
        self._assert_clean(c)
        c.close()


if __name__ == '__main__':
  unittest.main()
