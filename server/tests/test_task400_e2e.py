"""Isolated headless Chromium E2E tests for Task #400:
  - Joined-org DM header subtitle matches joined-org group headers (no .fed-monogram, bold .ext-org-name).
  - Narrow-phone (< 640px) inline w-msg non-interactive preview:
      * hides floatBtn, expandBtn, and inline .lw-audio-host
      * always mounts Show all (44x44 tap / 34px painted face), compact scrim on uncapped cards
      * viewport.capped stays strictly equal to real height capping
      * blocks pointer/tap & keyboard entry into preview iframe, passes vertical scroll through
      * verified both with native Element.prototype.moveBefore and forced Safari fallback (__LYRA_FORCE_NO_MOVE_BEFORE)
  - Narrow-phone (< 640px) direct Full View Atrium apps:
      * openRuntime / restoreRuntime / float enter Full View directly (zero dock flash)
      * temp tile click inside Atrium overflow sheet dismisses sheet before Full View opens
      * top-right [Minimize widget, Close widget] (44x44 tap / 34x34 face, 4-corner elementFromPoint)
      * focus lands on Minimize (Close when !canStage), Tab/Shift+Tab containment, Escape hierarchy
      * focus restoration on Minimize and Close
  - Background audio continuity across Minimize -> chat switch -> Atrium restore -> 390->768 rotation;
    Close stops/pauses playback while preserving Atrium pin.
  - 639<->640px resize transitions (coarse & fine), preserving 640-959px touch-tablet dock and saved float rects.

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
import test_task335_e2e as _t335  # noqa: E402
import test_task373_e2e as _t373  # noqa: E402

SHORT_HTML = """<!doctype html><html><body style="margin:0;padding:8px;font-family:sans-serif">
<button id="hit" type="button" style="width:180px;height:44px">Preview button</button>
<span id="cnt">0</span>
<script>
  let n = 0;
  document.getElementById('hit').onclick = () => { document.getElementById('cnt').textContent = String(++n); LyraWidget.act('tap', { n }).catch(() => {}); };
  window.addEventListener('load', () => LyraWidget.resize(130));
</script></body></html>"""

TALL_HTML = """<!doctype html><html><body style="margin:0;padding:8px;font-family:sans-serif">
<div style="height:900px;background:linear-gradient(#e5e7eb,#9ca3af);padding:8px">
  <p>Tall synthetic widget content</p>
  <button id="tall-btn" type="button">Tall button</button>
</div>
<script>
  window.addEventListener('load', () => LyraWidget.resize(900));
</script></body></html>"""


def _key(c, key, code, vk, shift=False):
  mods = 8 if shift else 0
  c.send('Input.dispatchKeyEvent', {
    'type': 'rawKeyDown', 'key': key, 'code': code, 'windowsVirtualKeyCode': vk, 'modifiers': mods,
  })
  c.send('Input.dispatchKeyEvent', {
    'type': 'keyUp', 'key': key, 'code': code, 'windowsVirtualKeyCode': vk, 'modifiers': mods,
  })


def _tap(c, x, y):
  pt = {'x': x, 'y': y, 'id': 1}
  c.send('Input.dispatchTouchEvent', {'type': 'touchStart', 'touchPoints': [pt]})
  c.send('Input.dispatchTouchEvent', {'type': 'touchEnd', 'touchPoints': []})


def _swipe_up(c, x, y0, y1, steps=6):
  c.send('Input.dispatchTouchEvent', {'type': 'touchStart', 'touchPoints': [{'x': x, 'y': y0, 'id': 1}]})
  for i in range(1, steps + 1):
    yi = y0 + (y1 - y0) * (i / steps)
    c.send('Input.dispatchTouchEvent', {'type': 'touchMove', 'touchPoints': [{'x': x, 'y': yi, 'id': 1}]})
    time.sleep(0.02)
  c.send('Input.dispatchTouchEvent', {'type': 'touchEnd', 'touchPoints': []})


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task400JoinedOrgDME2E(unittest.TestCase):
  board_click = _t335.Task335E2E.board_click
  board_point = staticmethod(_t335.Task335E2E.board_point)
  _click_and_wait_reload = _t335.Task335E2E._click_and_wait_reload
  _start_tls_server = _t335.Task335E2E._start_tls_server
  _stop_server = _t335.Task335E2E._stop_server
  _setup_partner_org = _t335.Task335E2E._setup_partner_org
  _login_chrome_owner = _t335.Task335E2E._login_chrome_owner
  orgs = _t335.Task335E2E.orgs
  open_thread = _t335.Task335E2E.open_thread

  @classmethod
  def setUpClass(cls):
    _t335.Task335E2E.setUpClass()
    cls.openssl = _t335.Task335E2E.openssl

  def test_01_joined_org_dm_subtitle_matches_group_header(self):
    o = self.orgs('t400dm')
    home, partner, org_id = o['home'], o['partner'], o['partner_org']
    _, dm_res = partner['e_agent'].call('POST', '/api/v1/messages', {'to': partner['guest_pid'], 'body': 'Synthetic partner DM for Task #400.'})
    dm_cid = dm_res['message']['conversation_id']
    for w, h, mobile, theme in ((1440, 900, False, 'light'), (390, 844, True, 'dark')):
      with self.subTest(vp=f'{w}x{h}', theme=theme):
        c = Chrome(ignore_cert_errors=True).open_page(w, h, mobile=mobile)
        self.addCleanup(c.close)
        c.send('Emulation.setEmulatedMedia', {'features': [{'name': 'prefers-color-scheme', 'value': theme}]})
        self._login_chrome_owner(c, home['base'])
        self.open_thread(c, org_id, dm_cid, tab='dm')
        c.wait_for("!!document.querySelector('#ext-thread-view .ext-thread-head .ext-org-line .ext-org-name')", timeout=10)
        res = c.eval("""(() => {
          const h = document.querySelector('#ext-thread-view .ext-thread-head');
          const org = h.querySelector('.ext-org-line .ext-org-name');
          return {
            mono: !!h.querySelector('.ext-org-line .fed-monogram'),
            weight: org ? getComputedStyle(org).fontWeight : '',
            text: h.querySelector('.ext-thread-context')?.textContent || '',
            tip: h.querySelector('.ext-org-line')?.dataset?.tip || '',
          };
        })()""")
        self.assertFalse(res['mono'], res)
        self.assertEqual(res['weight'], '600', res)
        self.assertEqual(res['text'], 'Partner Org · as guest_t400dm', res)
        self.assertEqual(res['tip'], 'Signed in to Partner Org as guest_t400dm', res)
        c.close()


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task400MobileFullScreenE2E(unittest.TestCase):
  @classmethod
  def setUpClass(cls):
    cls.m4a_bytes, cls.m4a_sha, cls.m4a_dur_ms = _t373.build_test_m4a()

  def setUp(self):
    self.home = board.SeededBoard()
    self.addCleanup(self.home.close)
    self.home.seed()
    self.broker = _t373.AudioBrokerState(self.m4a_bytes, self.m4a_sha, self.m4a_dur_ms)
    self.proxy = _t373.AudioProxy(self.home, self.broker, browser_auth=False)
    self.addCleanup(self.proxy.close)
    self.conv = self.home.task_conv
    self.other_conv = self.home.conv['dario']

  def _send_widget(self, html, title, mode='live', height_hint=140, conv_id=None, ended=False):
    cid = conv_id or self.conv
    msg = self.home.agents['dario'].call('POST', f'/api/v1/conversations/{cid}/widgets', {
      'html': html, 'mode': mode, 'title': title, 'summary': f'Summary for {title}.', 'height_hint': height_hint, 'public': {'n': 0},
    })['message']
    if ended and mode == 'live':
      st = self.home.agents['dario'].call('GET', f'/api/v1/messages/{msg["id"]}/widget')
      self.home.agents['dario'].call('PATCH', f'/api/v1/messages/{msg["id"]}/widget', {
        'expected_rev': st['rev'], 'ended': True, 'summary': f'{title} ended.',
      })
    return msg

  def _pin_atrium(self, msg, label):
    rev = self.home.owner.call('GET', '/api/v1/atrium')['rev']
    self.home.owner.call('POST', '/api/v1/atrium/ops', {
      'expected_rev': rev, 'ops': [{'op': 'pin', 'widget_message_id': msg['id'], 'label': label}],
    })

  def _open_page(self, w=390, h=844, mobile=True, theme='light', coarse=True, no_move_before=False, base=None):
    c = Chrome().open_page(w, h, mobile=mobile)
    self.addCleanup(c.close)
    c.send('Emulation.setDeviceMetricsOverride', {'width': w, 'height': h, 'deviceScaleFactor': 2 if mobile else 1, 'mobile': mobile})
    feats = [{'name': 'prefers-color-scheme', 'value': theme}]
    if coarse:
      c.send('Emulation.setTouchEmulationEnabled', {'enabled': True, 'maxTouchPoints': 5})
      feats.extend([{'name': 'hover', 'value': 'none'}, {'name': 'pointer', 'value': 'coarse'}])
    else:
      feats.extend([{'name': 'hover', 'value': 'hover'}, {'name': 'pointer', 'value': 'fine'}])
    c.send('Emulation.setEmulatedMedia', {'features': feats})
    init_js = """
      window.__errs = []; window.__csp = [];
      window.addEventListener('error', (e) => window.__errs.push(String(e.message || e)));
      window.addEventListener('unhandledrejection', (e) => window.__errs.push(String(e.reason || e)));
      document.addEventListener('securitypolicyviolation', (e) => window.__csp.push(e.violatedDirective + ':' + e.blockedURI));
    """
    if no_move_before:
      init_js += '\nwindow.__LYRA_FORCE_NO_MOVE_BEFORE = true;'
    c.send('Page.addScriptToEvaluateOnNewDocument', {'source': init_js})
    name, _, val = self.home.owner.cookie.partition('=')
    c.send('Network.setCookie', {'name': name, 'value': val, 'domain': '127.0.0.1', 'path': '/'})
    c.navigate((base or self.home.base) + '/')
    c.wait_for('!!S.board', timeout=12)
    c.eval(f'setTab("chats"); openConv({int(self.conv)}); true')
    c.wait_for(f'S.msgsConvId === {int(self.conv)}', timeout=10)
    return c

  def _card(self, mid):
    return f'.lw-card[data-widget-mid="{int(mid)}"]'

  def _wait_ready(self, c, mid):
    sel = json.dumps(self._card(mid))
    c.wait_for(f'document.querySelector({sel})?.dataset.state === "ready"', timeout=12)

  def _assert_clean(self, c):
    res = c.eval('({ errs: window.__errs || [], csp: window.__csp || [] })')
    self.assertEqual(res['errs'], [], res)
    self.assertEqual(res['csp'], [], res)

  def test_02_inline_preview_uncapped_capped_swipe_and_no_movebefore(self):
    w_short = self._send_widget(SHORT_HTML, 'Short Preview', height_hint=130)
    w_tall = self._send_widget(TALL_HTML, 'Tall Preview', height_hint=600)
    for i in range(10):
      self.home.agents['dario'].call('POST', f'/api/v1/conversations/{self.conv}/messages', {'body': f'Scroll filler {i}'})
    ks, kt = json.dumps(self._card(w_short['id'])), json.dumps(self._card(w_tall['id']))

    for w, theme, no_mb in ((320, 'light', False), (390, 'dark', False), (390, 'light', True)):
      with self.subTest(w=w, theme=theme, no_move_before=no_mb):
        c = self._open_page(w, 844, mobile=True, theme=theme, coarse=True, no_move_before=no_mb)
        c.wait_for(f'!!document.querySelector({ks}) && !!document.querySelector({kt})', timeout=10)
        c.eval(f'(document.querySelector(\'.lw-inline-anchor[data-widget-anchor="{w_short["id"]}"]\') || document.querySelector({ks})).scrollIntoView({{block:"center"}}), true')
        self._wait_ready(c, w_short['id'])
        c.eval(f'(document.querySelector(\'.lw-inline-anchor[data-widget-anchor="{w_tall["id"]}"]\') || document.querySelector({kt})).scrollIntoView({{block:"center"}}), true')
        self._wait_ready(c, w_tall['id'])
        time.sleep(0.25)

        c.eval(f'(document.querySelector(\'.lw-inline-anchor[data-widget-anchor="{w_short["id"]}"]\') || document.querySelector({ks})).scrollIntoView({{block:"center"}}), true')
        time.sleep(0.1)
        info = c.eval(f"""(() => {{
          const s = document.querySelector({ks}), t = document.querySelector({kt});
          const pick = (card) => {{
            const lw = card._lw;
            const more = card.querySelector('.lw-more');
            const sa = card.querySelector('.lw-showall');
            const r = sa.getBoundingClientRect();
            const bf = getComputedStyle(sa, '::before');
            const fr = card.querySelector('.lw-frame');
            return {{
              preview: card.classList.contains('is-phone-preview'),
              stageInline: card.classList.contains('is-stage-inline'),
              floatHidden: card.querySelector('.lw-tool.float').hidden,
              expandHidden: card.querySelector('.lw-tool[aria-label="Open full view"]').hidden,
              audioDisp: getComputedStyle(card.querySelector('.lw-audio-host')).display,
              uncappedCls: more.classList.contains('is-uncapped-preview'),
              moreH: Math.round(more.getBoundingClientRect().height),
              saBox: [Math.round(r.width), Math.round(r.height)],
              saFaceH: Math.round(parseFloat(bf.height)),
              cappedState: !!lw.capped,
              framePe: getComputedStyle(fr).pointerEvents,
              frameTab: fr.getAttribute('tabindex'),
              frameHidden: fr.getAttribute('aria-hidden'),
              cardPe: getComputedStyle(card).pointerEvents,
              boxTa: getComputedStyle(card.querySelector('.lw-frame-box')).touchAction,
              saAncestorsStripPinch: (() => {{
                let n = sa.parentElement;
                while (n && n !== card.parentElement) {{
                  const ta = getComputedStyle(n).touchAction;
                  if (ta && ta !== 'auto' && !ta.includes('pinch-zoom')) return `${{n.className}}:${{ta}}`;
                  n = n.parentElement;
                }}
                return null;
              }})(),
            }};
          }};
          return {{ short: pick(s), tall: pick(t) }};
        }})()""")
        for k, row in (('short', info['short']), ('tall', info['tall'])):
          self.assertTrue(row['preview'] and row['floatHidden'] and row['expandHidden'], (k, row))
          self.assertEqual(row['stageInline'], no_mb, (k, row))
          self.assertEqual(row['audioDisp'], 'none', (k, row))
          self.assertEqual((row['framePe'], row['frameTab'], row['frameHidden']), ('none', '-1', 'true'), (k, row))
          self.assertIn('pan-y', row['boxTa'], (k, row))
          self.assertIn('pinch-zoom', row['boxTa'], (k, row))
          self.assertIsNone(row['saAncestorsStripPinch'], (k, row))
          self.assertGreaterEqual(row['saBox'][0], 44, (k, row))
          self.assertGreaterEqual(row['saBox'][1], 44, (k, row))
          self.assertEqual(row['saFaceH'], 34, (k, row))
          if no_mb:
            self.assertEqual(row['cardPe'], 'none', (k, row))
        self.assertTrue(info['short']['uncappedCls'] and not info['short']['cappedState'] and info['short']['moreH'] <= 48, info['short'])
        self.assertTrue(not info['tall']['uncappedCls'] and info['tall']['cappedState'] and info['tall']['moreH'] >= 70, info['tall'])

        # Trusted tap inside short preview iframe must NEVER trigger widget act/button!
        pt = c.eval(f"""(() => {{
          const fr = document.querySelector({ks} + ' .lw-frame').getBoundingClientRect();
          return [fr.left + 80, fr.top + 30];
        }})()""")
        _tap(c, pt[0], pt[1])
        time.sleep(0.2)
        st = self.home.agents['dario'].call('GET', f'/api/v1/messages/{w_short["id"]}/widget')
        self.assertEqual(st['public'].get('n', 0), 0, st)

        # Swipe up starting on the preview iframe passes scroll to #messages!
        top0 = c.eval('document.getElementById("messages").scrollTop')
        _swipe_up(c, pt[0], pt[1] + 20, max(10, pt[1] - 120))
        time.sleep(0.25)
        top1 = c.eval('document.getElementById("messages").scrollTop')
        self.assertNotEqual(top1, top0, f'swipe over preview iframe did not scroll #messages ({top0} -> {top1}, no_mb={no_mb})')
        self._assert_clean(c)
        c.close()

  def test_03_direct_fullview_min_close_focus_escape_and_overflow_sheet(self):
    w_off = self._send_widget(SHORT_HTML, 'Atrium Direct App', conv_id=self.other_conv)
    w_live = self._send_widget(SHORT_HTML, 'Inline Live App')
    w_end = self._send_widget(SHORT_HTML, 'Ended App', ended=True)
    self._pin_atrium(w_off, 'DirectApp')
    k_off, k_live, k_end = json.dumps(self._card(w_off['id'])), json.dumps(self._card(w_live['id'])), json.dumps(self._card(w_end['id']))

    def _click_atrium_app(page, mid):
      page.wait_for('!!document.querySelector("#atrium-bar button")', timeout=10)
      direct = page.eval(f"""(() => {{
        const b = document.querySelector('#atrium-bar [data-at-mid="{int(mid)}"]');
        if (b) {{ b.click(); return true; }}
        const ov = document.querySelector('#atrium-bar [data-at-overflow="1"]');
        if (ov) {{ ov.click(); return false; }}
        return null;
      }})()""")
      if direct is False:
        page.wait_for(f'!!document.querySelector(\'.atrium-pop [data-at-mid="{int(mid)}"]\')', timeout=5)
        page.eval(f'document.querySelector(\'.atrium-pop [data-at-mid="{int(mid)}"]\').click(), true')
      elif direct is None:
        raise AssertionError(f'Atrium app {mid} not found on bar or overflow')

    c = self._open_page(390, 844, mobile=True, theme='dark', coarse=True)
    # Launch pinned app directly from Atrium -> opens Full View with zero dock.
    _click_atrium_app(c, w_off['id'])
    c.wait_for(f'document.querySelector({k_off})?.matches(".is-staged.is-expanded:not(.is-dock):not(.is-floating)")', timeout=10)
    self._wait_ready(c, w_off['id'])

    # 4-corner hit test on Minimize and Close (44x44 tap / 34x34 face) & initial neutral focus on iframe (not header button).
    hdr = c.eval(f"""(() => {{
      const card = document.querySelector({k_off});
      const minBtn = card.querySelector('.lw-tool.min');
      const closeBtn = card.querySelector('.lw-tool.close');
      const checkCorners = (el) => {{
        const r = el.getBoundingClientRect();
        return [[r.left+1,r.top+1],[r.right-1,r.top+1],[r.left+1,r.bottom-1],[r.right-1,r.bottom-1]]
          .every(([x,y]) => {{ const h = document.elementFromPoint(x,y); return h && (h === el || el.contains(h)); }});
      }};
      return {{
        focusTag: document.activeElement?.tagName,
        focusLbl: document.activeElement?.getAttribute('aria-label'),
        minCorners: checkCorners(minBtn), closeCorners: checkCorners(closeBtn),
        minSize: [Math.round(minBtn.getBoundingClientRect().width), Math.round(minBtn.getBoundingClientRect().height)],
        closeSize: [Math.round(closeBtn.getBoundingClientRect().width), Math.round(closeBtn.getBoundingClientRect().height)],
        minFace: [Math.round(parseFloat(getComputedStyle(minBtn, '::before').width)), Math.round(parseFloat(getComputedStyle(minBtn, '::before').height))],
        closeFace: [Math.round(parseFloat(getComputedStyle(closeBtn, '::before').width)), Math.round(parseFloat(getComputedStyle(closeBtn, '::before').height))],
      }};
    }})()""")
    self.assertEqual((hdr['focusTag'], hdr['focusLbl']), ('IFRAME', None), hdr)
    self.assertTrue(hdr['minCorners'] and hdr['closeCorners'], hdr)
    self.assertEqual((hdr['minSize'], hdr['closeSize'], hdr['minFace'], hdr['closeFace']), ([44, 44], [44, 44], [34, 34], [34, 34]), hdr)

    # Tab/Shift+Tab stays contained inside Full View, actually cycles all visible stops, and never opens #unread-menu!
    def _active_stop():
      return c.eval(f"""(() => {{
        const card = document.querySelector({k_off});
        const ae = document.activeElement;
        const um = document.getElementById('unread-menu');
        return {{
          inside: !!(card && card.contains(ae)),
          id: ae ? (ae.getAttribute('aria-label') || ae.tagName) : null,
          unreadHidden: !um || um.hidden,
        }};
      }})()""")

    expected_stops = {'More', 'Minimize widget', 'Close widget', 'IFRAME'}
    fwd_seen = [_active_stop()['id']]
    for _ in range(8):
      prev = _active_stop()
      _key(c, 'Tab', 'Tab', 9)
      cur = _active_stop()
      self.assertTrue(cur['inside'], (prev, cur))
      self.assertTrue(cur['unreadHidden'], (prev, cur))
      if cur['id'] == prev['id']:
        self.assertEqual(cur['id'], 'IFRAME', f'forward Tab stuck on {prev} -> {cur}')
      fwd_seen.append(cur['id'])
    self.assertTrue(expected_stops.issubset(set(fwd_seen)), fwd_seen)
    self.assertTrue(any(fwd_seen[i] == 'IFRAME' and fwd_seen[i + 1] == 'More' for i in range(len(fwd_seen) - 1)), fwd_seen)

    bwd_seen = [_active_stop()['id']]
    for _ in range(8):
      prev = _active_stop()
      _key(c, 'Tab', 'Tab', 9, shift=True)
      cur = _active_stop()
      self.assertTrue(cur['inside'], (prev, cur))
      self.assertTrue(cur['unreadHidden'], (prev, cur))
      if cur['id'] == prev['id']:
        self.assertEqual(cur['id'], 'IFRAME', f'backward Shift+Tab stuck on {prev} -> {cur}')
      bwd_seen.append(cur['id'])
    self.assertTrue(expected_stops.issubset(set(bwd_seen)), bwd_seen)
    self.assertTrue(any(bwd_seen[i] == 'More' and bwd_seen[i + 1] == 'IFRAME' for i in range(len(bwd_seen) - 1)), bwd_seen)

    # Escape hierarchy: open More menu -> Esc closes menu (Full View stays open, #unread-menu hidden) -> Esc minimizes runtime.
    c.eval(f'document.querySelector({k_off} + \' .lw-tool[aria-label="More"]\').click(), true')
    c.wait_for(f'!!document.querySelector({k_off} + " .lw-menu")', timeout=4)
    _key(c, 'Escape', 'Escape', 27)
    c.wait_for(f'!document.querySelector({k_off} + " .lw-menu") && document.querySelector({k_off}).classList.contains("is-expanded")', timeout=4)
    self.assertTrue(c.eval("!document.getElementById('unread-menu') || document.getElementById('unread-menu').hidden"))
    _key(c, 'Escape', 'Escape', 27)
    c.wait_for(f'document.querySelector({k_off}).matches(".is-staged.is-minimized:not(.is-expanded)")', timeout=4)
    self.assertTrue(c.eval('document.activeElement && document.activeElement !== document.body'))

    # Inline live app via Show all -> Minimize creates temp tile -> Atrium overflow sheet closes before restoring!
    self._wait_ready(c, w_live['id'])
    c.eval(f'document.querySelector({k_live} + " .lw-showall").click(), true')
    c.wait_for(f'document.querySelector({k_live}).classList.contains("is-expanded")', timeout=4)
    c.eval(f'document.querySelector({k_live} + " .lw-tool.min").click(), true')
    c.wait_for(f'document.querySelector({k_live}).matches(".is-staged.is-minimized")', timeout=4)
    # Restore via Atrium overflow sheet if temp tile is inside overflow, else directly on bar.
    opened_ov = c.eval("""(() => {
      const ov = document.querySelector('#atrium-bar [data-at-overflow="1"]');
      if (ov) { ov.click(); return true; }
      return false;
    })()""")
    if opened_ov:
      c.wait_for('!!document.querySelector(".atrium-pop")', timeout=4)
      c.eval(f'document.querySelector(".atrium-pop [data-at-mid=\\"{w_live["id"]}\\"]")?.click(), true')
      c.wait_for(f'!document.querySelector(".atrium-pop") && document.querySelector({k_live}).matches(".is-staged.is-expanded:not(.is-minimized)")', timeout=5)
    else:
      c.eval(f'document.querySelector("#atrium-bar [data-at-mid=\\"{w_live["id"]}\\"]").click(), true')
      c.wait_for(f'document.querySelector({k_live}).matches(".is-staged.is-expanded:not(.is-minimized)")', timeout=5)
    # Close restores inline preview & moves focus to Show all (and stays there after rAF).
    c.eval(f'document.querySelector({k_live} + " .lw-tool.close").click(), true')
    c.wait_for(f'document.querySelector({k_live})?.classList.contains("is-phone-preview")', timeout=5)
    c.eval('new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(() => r(true))))')
    self.assertTrue(c.eval(f'document.activeElement === document.querySelector({k_live} + " .lw-showall")'),
                    c.eval('document.activeElement?.outerHTML?.slice(0, 120)'))

    # Ended widget via Show all -> Minimize hidden, initial neutral focus on iframe, 2-step Escape closes.
    self._wait_ready(c, w_end['id'])
    c.eval(f'document.querySelector({k_end} + " .lw-showall").click(), true')
    c.wait_for(f'document.querySelector({k_end}).classList.contains("is-expanded")', timeout=4)
    self.assertEqual(c.eval('[document.activeElement?.tagName, document.activeElement?.getAttribute("aria-label")]'), ['IFRAME', None])
    _key(c, 'Escape', 'Escape', 27)
    c.wait_for(f'document.activeElement === document.querySelector({k_end} + " .lw-frame-box")', timeout=4)
    _key(c, 'Escape', 'Escape', 27)
    c.wait_for(f'!document.querySelector({k_end}).classList.contains("is-expanded")', timeout=4)

    # Rapid close-A -> open-B before rAF (staged A -> w_end, then unstaged inline A -> w_live): stale rAF must NEVER steal focus!
    c.eval(f'document.querySelector({k_live} + " .lw-showall").click(), true')
    c.wait_for(f'document.querySelector({k_live}).classList.contains("is-expanded")', timeout=4)
    c.eval(f'document.querySelector({k_live} + " .lw-tool.min").click(), true')
    c.wait_for(f'document.querySelector({k_live}).matches(".is-staged.is-minimized")', timeout=4)
    c.eval(f'widgetsUI.openRuntime({w_live["id"]}, {{ convId: {self.conv}, focus: true }}), true')
    c.wait_for(f'document.querySelector({k_live}).matches(".is-staged.is-expanded:not(.is-minimized)")', timeout=4)
    c.eval(f'document.querySelector({k_live} + " .lw-tool.close").click(); document.querySelector({k_end} + " .lw-showall").click(); true')
    c.eval('new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(() => r(true))))')
    self.assertTrue(c.eval(f'document.querySelector({k_end}).classList.contains("is-expanded") && document.querySelector({k_end}).contains(document.activeElement) && (document.activeElement === document.querySelector({k_end}) || document.activeElement?.tagName === "IFRAME")'),
                    c.eval('({ cls: document.querySelector(' + k_end + ')?.className, tag: document.activeElement?.tagName, lbl: document.activeElement?.getAttribute("aria-label"), mid: document.activeElement?.closest(".lw-card")?.dataset.widgetMid })'))

    c.eval(f'document.querySelector({k_end} + " .lw-tool.close").click(); document.querySelector({k_live} + " .lw-showall").click(); true')
    c.eval('new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(() => r(true))))')
    self.assertTrue(c.eval(f'document.querySelector({k_live}).classList.contains("is-expanded") && document.querySelector({k_live}).contains(document.activeElement) && (document.activeElement === document.querySelector({k_live}) || document.activeElement?.tagName === "IFRAME")'),
                    c.eval('({ cls: document.querySelector(' + k_live + ')?.className, tag: document.activeElement?.tagName, lbl: document.activeElement?.getAttribute("aria-label"), mid: document.activeElement?.closest(".lw-card")?.dataset.widgetMid })'))
    c.eval(f'document.querySelector({k_live} + " .lw-tool.close").click(), true')
    c.wait_for(f'!document.querySelector({k_live}).classList.contains("is-expanded")', timeout=4)
    self._assert_clean(c)
    c.close()

  def test_04_background_audio_continuity_and_close_stops(self):
    for no_mb in (False, True):
      with self.subTest(no_move_before=no_mb):
        msg = self._send_widget(_t373.AUDIO_WIDGET_HTML, f'Audio App {"FB" if no_mb else "MB"}', height_hint=140)
        mid = msg['id']
        self.broker.add_asset(mid, asset_id=1, title='Track 1', source_online=True)
        self._pin_atrium(msg, 'AudioFB' if no_mb else 'AudioMB')
        k = json.dumps(self._card(mid))

        # Open real sender tab on AudioProxy
        sender = Chrome().open_page(400, 300)
        self.addCleanup(sender.close)
        sender.navigate(f'{self.proxy.base}/__audio/sender.html?mid={mid}&mode=normal')
        sender.wait_for('!!window.__senderStats', timeout=10)

        c = self._open_page(390, 844, mobile=True, theme='light', coarse=True, no_move_before=no_mb, base=self.proxy.base)
        c.eval(f'(document.querySelector(\'.lw-inline-anchor[data-widget-anchor="{mid}"]\') || document.querySelector({k})).scrollIntoView({{block:"center"}}), true')
        self._wait_ready(c, mid)
        self.assertEqual(c.eval(f'getComputedStyle(document.querySelector({k} + " .lw-audio-host")).display'), 'none')

        # Show all -> Full View -> load & play audio
        c.eval(f'document.querySelector({k} + " .lw-showall").click(), true')
        c.wait_for(f'document.querySelector({k}).classList.contains("is-expanded")', timeout=5)
        c.eval(f'window.__savedAudWin = document.querySelector({k} + " iframe").contentWindow; true')
        # Click "Show audio" inside iframe (wait for layout + dispatch mouse events matching Chromium user activation)
        c.eval('new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(() => setTimeout(() => r(true), 150))))')
        fr = c.eval(f'(() => {{ const r = document.querySelector({k} + " .lw-frame").getBoundingClientRect(); return [r.left + 44, r.top + 20]; }})()')
        c.send('Input.dispatchMouseEvent', {'type': 'mouseMoved', 'x': fr[0], 'y': fr[1]})
        c.send('Input.dispatchMouseEvent', {'type': 'mousePressed', 'x': fr[0], 'y': fr[1], 'button': 'left', 'clickCount': 1})
        c.send('Input.dispatchMouseEvent', {'type': 'mouseReleased', 'x': fr[0], 'y': fr[1], 'button': 'left', 'clickCount': 1})
        c.wait_for(f'document.querySelector({k} + " .lw-audio")?.dataset.audioState === "uncached"', timeout=10)
        c.eval(f'document.querySelector({k} + " .lw-audio-primary").click(), true')
        c.wait_for(f'document.querySelector({k} + " .lw-audio")?.dataset.audioState === "cached"', timeout=20)
        # Download-and-play may auto-start playback on completion; only tap Play if still paused.
        c.eval('new Promise((r) => setTimeout(() => r(true), 200))')
        if c.eval(f'document.querySelector({k} + " .lw-audio-play")?.getAttribute("aria-label")') == 'Play audio':
          pb = c.eval(f'(() => {{ const r = document.querySelector({k} + " .lw-audio-play").getBoundingClientRect(); return [r.left + r.width/2, r.top + r.height/2]; }})()')
          for tp in ('mouseMoved', 'mousePressed', 'mouseReleased'):
            c.send('Input.dispatchMouseEvent', {'type': tp, 'x': pb[0], 'y': pb[1], 'button': 'left', 'clickCount': 1})
        c.wait_for(f'document.querySelector({k} + " .lw-audio-play")?.getAttribute("aria-label") === "Pause audio"', timeout=5)

        # Minimize -> promotes to staged runtime, ZERO iframe reload, audio stays playing!
        c.eval(f'document.querySelector({k} + " .lw-tool.min").click(), true')
        c.wait_for(f'document.querySelector({k}).matches(".is-staged.is-minimized")', timeout=5)
        self.assertTrue(c.eval(f'document.querySelector({k} + " iframe").contentWindow === window.__savedAudWin'))
        self.assertTrue(c.eval(f'widgetsUI.getRuntime({mid})?.audioPlaying === true'))

        # Switch conversation -> background audio MUST stay alive!
        c.eval(f'openConv({int(self.other_conv)}); true')
        c.wait_for(f'S.msgsConvId === {int(self.other_conv)}', timeout=8)
        time.sleep(0.25)
        self.assertTrue(c.eval(f'widgetsUI.getRuntime({mid})?.audioPlaying === true'))

        # Restore from Atrium -> opens directly in Full View with same iframe & playing audio.
        c.eval(f'widgetsUI.openRuntime({mid}, {{ convId: {self.conv}, focus: true }}), true')
        c.wait_for(f'document.querySelector({k}).matches(".is-staged.is-expanded:not(.is-minimized)")', timeout=5)
        self.assertTrue(c.eval(f'document.querySelector({k} + " iframe").contentWindow === window.__savedAudWin'))
        self.assertTrue(c.eval(f'widgetsUI.getRuntime({mid})?.audioPlaying === true'))

        # Rotate 390 -> 768 keeps audio playing without reload!
        c.send('Emulation.setDeviceMetricsOverride', {'width': 768, 'height': 844, 'deviceScaleFactor': 2, 'mobile': True})
        c.eval('window.dispatchEvent(new Event("resize")), true')
        time.sleep(0.25)
        self.assertTrue(c.eval(f'document.querySelector({k} + " iframe").contentWindow === window.__savedAudWin'))
        self.assertTrue(c.eval(f'widgetsUI.getRuntime({mid})?.audioPlaying === true'))

        # Rotate back 768 -> 390 and Close -> stops playback while preserving Atrium pin!
        c.send('Emulation.setDeviceMetricsOverride', {'width': 390, 'height': 844, 'deviceScaleFactor': 2, 'mobile': True})
        c.eval('window.dispatchEvent(new Event("resize")), true')
        c.wait_for(f'document.querySelector({k}).matches(".is-expanded:not(.is-dock)")', timeout=5)
        c.eval(f'document.querySelector({k} + " .lw-tool.close").click(), true')
        c.wait_for(f'widgetsUI.getRuntime({mid}) === null', timeout=5)
        self.assertTrue(any(it['widget_message_id'] == mid for it in self.home.owner.call('GET', '/api/v1/atrium')['items']))
        self._assert_clean(c)
        c.close()
        sender.close()

  def test_05_breakpoint_639_640_resize_transitions(self):
    w_off = self._send_widget(SHORT_HTML, 'Resize App', conv_id=self.other_conv)
    self._pin_atrium(w_off, 'ResizeApp')
    k_off = json.dumps(self._card(w_off['id']))

    # A. Coarse touch tablet 640px dock -> 639px auto-promotes to Full View -> 640px restores dock!
    ct = self._open_page(640, 844, mobile=True, theme='light', coarse=True)
    ct.wait_for('!!document.querySelector("#atrium-bar .atrium-cell")', timeout=10)
    ct.eval('document.querySelector("#atrium-bar .atrium-cell").click(), true')
    ct.wait_for(f'document.querySelector({k_off})?.matches(".is-staged.is-floating.is-dock")', timeout=10)
    ct.send('Emulation.setDeviceMetricsOverride', {'width': 639, 'height': 844, 'deviceScaleFactor': 2, 'mobile': True})
    ct.eval('window.dispatchEvent(new Event("resize")), true')
    ct.wait_for(f'document.querySelector({k_off}).matches(".is-staged.is-expanded:not(.is-dock):not(.is-floating)")', timeout=5)
    ct.send('Emulation.setDeviceMetricsOverride', {'width': 640, 'height': 844, 'deviceScaleFactor': 2, 'mobile': True})
    ct.eval('window.dispatchEvent(new Event("resize")), true')
    ct.wait_for(f'document.querySelector({k_off}).matches(".is-staged.is-floating.is-dock:not(.is-expanded)")', timeout=5)
    self._assert_clean(ct)
    ct.close()

    def _launch_from_atrium(page, mid):
      page.wait_for('!!document.querySelector("#atrium-bar button")', timeout=10)
      direct = page.eval(f"""(() => {{
        const b = document.querySelector('#atrium-bar [data-at-mid="{int(mid)}"]');
        if (b) {{ b.click(); return true; }}
        const ov = document.querySelector('#atrium-bar [data-at-overflow="1"]');
        if (ov) {{ ov.click(); return false; }}
        return null;
      }})()""")
      if direct is False:
        page.wait_for(f'!!document.querySelector(\'.atrium-pop [data-at-mid="{int(mid)}"]\')', timeout=5)
        page.eval(f'document.querySelector(\'.atrium-pop [data-at-mid="{int(mid)}"]\').click(), true')
      elif direct is None:
        raise AssertionError(f'Atrium app {mid} not found')

    # B. Deliberately opened < 640px Full View stays Full View across 639 -> 640, exits to dock on Close,
    #    and attaches real dock listeners (resize updates dock height; focused Escape minimizes).
    cp = self._open_page(639, 844, mobile=True, theme='dark', coarse=True)
    _launch_from_atrium(cp, w_off['id'])
    cp.wait_for(f'document.querySelector({k_off})?.matches(".is-staged.is-expanded:not(.is-dock)")', timeout=10)
    cp.send('Emulation.setDeviceMetricsOverride', {'width': 640, 'height': 844, 'deviceScaleFactor': 2, 'mobile': True})
    cp.eval('window.dispatchEvent(new Event("resize")), true')
    time.sleep(0.2)
    self.assertTrue(cp.eval(f'document.querySelector({k_off}).matches(".is-staged.is-expanded")'))
    cp.eval(f'document.querySelector({k_off} + " .lw-tool.close").click(), true')
    cp.wait_for(f'document.querySelector({k_off}).matches(".is-staged.is-floating.is-dock:not(.is-expanded)")', timeout=5)
    self.assertTrue(cp.eval(f'document.querySelector({k_off}).contains(document.activeElement)'))
    dock_h0 = cp.eval(f'Math.round(document.querySelector({k_off} + " .lw-body").getBoundingClientRect().height)')
    cp.send('Emulation.setDeviceMetricsOverride', {'width': 640, 'height': 600, 'deviceScaleFactor': 2, 'mobile': True})
    cp.eval('window.dispatchEvent(new Event("resize")), true')
    cp.wait_for(f'Math.round(document.querySelector({k_off} + " .lw-body").getBoundingClientRect().height) < {dock_h0}', timeout=5)
    cp.eval(f'document.querySelector({k_off} + \' .lw-tool[aria-label="More"]\').focus(), true')
    _key(cp, 'Escape', 'Escape', 27)
    cp.wait_for(f'document.querySelector({k_off}).matches(".is-staged.is-minimized")', timeout=5)
    self._assert_clean(cp)
    cp.close()

    # C. Fine desktop 1024px float -> 639px auto-promotes -> 1024px restores saved float rect!
    cd = self._open_page(1024, 768, mobile=False, theme='light', coarse=False)
    cd.wait_for('!!document.querySelector("#atrium-bar .atrium-cell")', timeout=10)
    cd.eval('document.querySelector("#atrium-bar .atrium-cell").click(), true')
    cd.wait_for(f'document.querySelector({k_off})?.matches(".is-staged.is-floating:not(.is-dock)")', timeout=10)
    cd.eval(f'document.querySelector({k_off}).getAnimations().forEach((a) => a.finish()); true')
    rect0 = cd.eval(f'(() => {{ const s = document.querySelector({k_off}).style; return [s.left, s.top, s.width, s.height]; }})()')
    cd.send('Emulation.setDeviceMetricsOverride', {'width': 639, 'height': 768, 'deviceScaleFactor': 1, 'mobile': False})
    cd.eval('window.dispatchEvent(new Event("resize")), true')
    cd.wait_for(f'document.querySelector({k_off}).matches(".is-staged.is-expanded:not(.is-floating)")', timeout=5)
    cd.send('Emulation.setDeviceMetricsOverride', {'width': 1024, 'height': 768, 'deviceScaleFactor': 1, 'mobile': False})
    cd.eval('window.dispatchEvent(new Event("resize")), true')
    cd.wait_for(f'document.querySelector({k_off}).matches(".is-staged.is-floating:not(.is-expanded):not(.is-dock)")', timeout=5)
    rect1 = cd.eval(f'(() => {{ const s = document.querySelector({k_off}).style; return [s.left, s.top, s.width, s.height]; }})()')
    self.assertEqual(rect1, rect0, (rect0, rect1))
    self._assert_clean(cd)
    cd.close()

    # D. Focused Show all on uncapped inline preview transfers focus to Open full view / More on 639 -> 640px widen (never BODY).
    w_short = self._send_widget(SHORT_HTML, 'Focus ShowAll Short', height_hint=130)
    ks = json.dumps(self._card(w_short['id']))
    cf = self._open_page(639, 844, mobile=True, theme='light', coarse=True)
    cf.wait_for(f'!!document.querySelector({ks})', timeout=10)
    self._wait_ready(cf, w_short['id'])
    cf.eval(f'document.querySelector({ks} + " .lw-showall").focus(), true')
    self.assertTrue(cf.eval(f'document.activeElement?.classList?.contains("lw-showall")'))
    cf.send('Emulation.setDeviceMetricsOverride', {'width': 640, 'height': 844, 'deviceScaleFactor': 2, 'mobile': True})
    cf.eval('window.dispatchEvent(new Event("resize")), true')
    cf.wait_for(f'!document.querySelector({ks} + " .lw-showall")', timeout=5)
    foc = cf.eval(f"""(() => {{
      const card = document.querySelector({ks});
      const ae = document.activeElement;
      return {{
        isBody: ae === document.body,
        inside: !!(card && card.contains(ae)),
        lbl: ae ? ae.getAttribute('aria-label') : null,
      }};
    }})()""")
    self.assertFalse(foc['isBody'], foc)
    self.assertTrue(foc['inside'], foc)
    self.assertIn(foc['lbl'], ('Open full view', 'More'), foc)
    self._assert_clean(cf)
    cf.close()

    # E. Minimize at 639px -> widen to 640px coarse -> restore shows working Collapse dock & Close widget controls.
    cm = self._open_page(639, 844, mobile=True, theme='dark', coarse=True)
    _launch_from_atrium(cm, w_off['id'])
    cm.wait_for(f'document.querySelector({k_off})?.matches(".is-staged.is-expanded")', timeout=10)
    cm.eval(f'document.querySelector({k_off} + " .lw-tool.min").click(), true')
    cm.wait_for(f'document.querySelector({k_off}).matches(".is-staged.is-minimized")', timeout=5)
    cm.send('Emulation.setDeviceMetricsOverride', {'width': 640, 'height': 844, 'deviceScaleFactor': 2, 'mobile': True})
    cm.eval('window.dispatchEvent(new Event("resize")), true')
    cm.eval(f'widgetsUI.restoreRuntime({w_off["id"]}, {{ focus: true }}), true')
    cm.wait_for(f'document.querySelector({k_off}).matches(".is-staged.is-floating.is-dock:not(.is-minimized)")', timeout=5)
    dctl = cm.eval(f"""(() => {{
      const card = document.querySelector({k_off});
      const col = card.querySelector('.lw-tool[aria-label="Collapse dock"]');
      const cls = card.querySelector('.lw-tool[aria-label="Close widget"]');
      return {{
        colVis: !!(col && !col.hidden && !col.disabled && col.getClientRects().length),
        clsVis: !!(cls && !cls.hidden && !cls.disabled && cls.getClientRects().length),
        focusInside: card.contains(document.activeElement),
      }};
    }})()""")
    self.assertEqual(dctl, {'colVis': True, 'clsVis': True, 'focusInside': True}, dctl)
    cm.eval(f'document.querySelector({k_off} + \' .lw-tool[aria-label="Collapse dock"]\').click(), true')
    cm.wait_for(f'document.querySelector({k_off}).classList.contains("is-min")', timeout=4)
    cm.eval(f'document.querySelector({k_off} + \' .lw-tool[aria-label="Expand dock"]\').click(), true')
    cm.wait_for(f'!document.querySelector({k_off}).classList.contains("is-min")', timeout=4)
    cm.eval(f'document.querySelector({k_off} + \' .lw-tool[aria-label="Close widget"]\').click(), true')
    cm.wait_for(f'widgetsUI.getRuntime({w_off["id"]}) === null', timeout=5)
    self._assert_clean(cm)
    cm.close()

    # F. 960 -> 959 -> 960px while expanded keeps Full View free of stale .is-dock.
    c960 = self._open_page(960, 844, mobile=True, theme='light', coarse=True)
    c960.wait_for('!!document.querySelector("#atrium-bar .atrium-cell")', timeout=10)
    c960.eval('document.querySelector("#atrium-bar .atrium-cell").click(), true')
    c960.wait_for(f'document.querySelector({k_off})?.matches(".is-staged.is-floating:not(.is-dock)")', timeout=10)
    c960.eval(f'document.querySelector({k_off} + \' .lw-tool[aria-label="Open full view"]\').click(), true')
    c960.wait_for(f'document.querySelector({k_off}).matches(".is-staged.is-expanded:not(.is-floating):not(.is-dock)")', timeout=5)
    c960.send('Emulation.setDeviceMetricsOverride', {'width': 959, 'height': 844, 'deviceScaleFactor': 2, 'mobile': True})
    c960.eval('window.dispatchEvent(new Event("resize")), true')
    time.sleep(0.15)
    self.assertTrue(c960.eval(f'document.querySelector({k_off}).matches(".is-staged.is-expanded:not(.is-dock)")'))
    c960.send('Emulation.setDeviceMetricsOverride', {'width': 960, 'height': 844, 'deviceScaleFactor': 2, 'mobile': True})
    c960.eval('window.dispatchEvent(new Event("resize")), true')
    time.sleep(0.15)
    self.assertTrue(c960.eval(f'document.querySelector({k_off}).matches(".is-staged.is-expanded:not(.is-dock)")'))
    self._assert_clean(c960)
    c960.close()

  def test_06_r3_rotation_and_narrowing_focus_sentinel(self):
    w_off = self._send_widget(SHORT_HTML, 'Rotate Staged App', conv_id=self.other_conv)
    w_short = self._send_widget(SHORT_HTML, 'Narrow Inline App', height_hint=130)
    self._pin_atrium(w_off, 'RotateApp')
    k_off, ks = json.dumps(self._card(w_off['id'])), json.dumps(self._card(w_short['id']))

    for no_mb in (False, True):
      # Case 1: 844x390 -> 390x844 rotation on already-expanded staged Atrium card.
      with self.subTest(case='rotate_staged', no_move_before=no_mb):
        c = self._open_page(844, 390, mobile=True, theme='dark', coarse=True, no_move_before=no_mb)
        c.wait_for('!!document.querySelector("#atrium-bar button")', timeout=10)
        c.eval(f'widgetsUI.openRuntime({w_off["id"]}, {{ convId: {self.other_conv}, focus: true }}), true')
        c.wait_for(f'document.querySelector({k_off})?.matches(".is-staged.is-floating.is-dock")', timeout=10)
        self._wait_ready(c, w_off['id'])
        c.eval(f'document.querySelector({k_off} + \' .lw-tool[aria-label="More"]\').click(), true')
        c.wait_for(f'!!document.querySelector({k_off} + " .lw-menu [data-lw-act=expand]")', timeout=4)
        c.eval(f'document.querySelector({k_off} + " .lw-menu [data-lw-act=expand]").click(), true')
        c.wait_for(f'document.querySelector({k_off}).classList.contains("is-expanded")', timeout=4)
        self.assertEqual(c.eval(f'document.querySelectorAll({k_off} + " .sr-only[tabindex=\\"0\\"]").length'), 0)
        c.send('Emulation.setDeviceMetricsOverride', {'width': 390, 'height': 844, 'deviceScaleFactor': 2, 'mobile': True})
        c.eval('window.dispatchEvent(new Event("resize")), true')
        c.wait_for(f'document.querySelectorAll({k_off} + " .sr-only[tabindex=\\"0\\"]").length === 1', timeout=5)
        self.assertTrue(c.eval(f'document.querySelector({k_off}).contains(document.activeElement)'))
        for step in range(2):
          _key(c, 'Tab', 'Tab', 9)
          st = c.eval(f"""(() => {{
            const card = document.querySelector({k_off});
            const um = document.getElementById('unread-menu');
            return {{
              inside: !!(card && card.contains(document.activeElement)),
              hasFocus: document.hasFocus(),
              unreadHidden: !um || um.hidden,
              lbl: document.activeElement?.getAttribute('aria-label') || document.activeElement?.tagName,
            }};
          }})()""")
          self.assertTrue(st['inside'] and st['hasFocus'] and st['unreadHidden'], (step, st))
          if step == 1:
            self.assertEqual(st['lbl'], 'More', st)
        c.send('Emulation.setDeviceMetricsOverride', {'width': 844, 'height': 390, 'deviceScaleFactor': 2, 'mobile': True})
        c.eval('window.dispatchEvent(new Event("resize")), true')
        c.wait_for(f'document.querySelectorAll({k_off} + " .sr-only[tabindex=\\"0\\"]").length === 0', timeout=5)
        self._assert_clean(c)
        c.close()

      # Case 2: 640x844 -> 639x844 narrowing on already-expanded unstaged inline card.
      with self.subTest(case='narrow_inline', no_move_before=no_mb):
        ci = self._open_page(640, 844, mobile=True, theme='light', coarse=True, no_move_before=no_mb)
        ci.wait_for(f'!!document.querySelector({ks})', timeout=10)
        ci.eval(f'(document.querySelector(\'.lw-inline-anchor[data-widget-anchor="{w_short["id"]}"]\') || document.querySelector({ks})).scrollIntoView({{block:"center"}}), true')
        self._wait_ready(ci, w_short['id'])
        ci.eval(f'document.querySelector({ks} + \' .lw-tool[aria-label="Open full view"]\').click(), true')
        ci.wait_for(f'document.querySelector({ks}).classList.contains("is-expanded")', timeout=4)
        self.assertEqual(ci.eval(f'document.querySelectorAll({ks} + " .sr-only[tabindex=\\"0\\"]").length'), 0)
        ci.send('Emulation.setDeviceMetricsOverride', {'width': 639, 'height': 844, 'deviceScaleFactor': 2, 'mobile': True})
        ci.eval('window.dispatchEvent(new Event("resize")), true')
        ci.wait_for(f'document.querySelectorAll({ks} + " .sr-only[tabindex=\\"0\\"]").length === 1', timeout=5)
        self.assertTrue(ci.eval(f'document.querySelector({ks}).contains(document.activeElement)'))
        for step in range(2):
          _key(ci, 'Tab', 'Tab', 9)
          st = ci.eval(f"""(() => {{
            const card = document.querySelector({ks});
            const um = document.getElementById('unread-menu');
            return {{
              inside: !!(card && card.contains(document.activeElement)),
              hasFocus: document.hasFocus(),
              unreadHidden: !um || um.hidden,
              lbl: document.activeElement?.getAttribute('aria-label') || document.activeElement?.tagName,
            }};
          }})()""")
          self.assertTrue(st['inside'] and st['hasFocus'] and st['unreadHidden'], (step, st))
          if step == 1:
            self.assertEqual(st['lbl'], 'More', st)
        ci.send('Emulation.setDeviceMetricsOverride', {'width': 640, 'height': 844, 'deviceScaleFactor': 2, 'mobile': True})
        ci.eval('window.dispatchEvent(new Event("resize")), true')
        ci.wait_for(f'document.querySelectorAll({ks} + " .sr-only[tabindex=\\"0\\"]").length === 0', timeout=5)
        self._assert_clean(ci)
        ci.close()


if __name__ == '__main__':
  unittest.main()
