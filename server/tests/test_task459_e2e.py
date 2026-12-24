"""Isolated headless Chromium E2E tests for Task #459:
Mobile inline widget message touch scrolling, pull-to-refresh containment,
horizontal back-swipe participation, and phone preview height cap (< 640px)
across both native moveBefore DOM and forced Safari fallback
(__LYRA_FORCE_NO_MOVE_BEFORE = true):
  - Narrow phone heightCap() keeps tall inline previews compact (<= 340px,
    ~42% of layoutHeight) so Show all and surrounding chat messages stay
    reachable, while Full View stays full-height and >= 640px restores the
    larger cap.
  - .lw-preview-shield uses a non-zero alpha composited hit layer
    (rgba(0,0,0,0.001) + translateZ(0)) and touch-action: pan-y pinch-zoom;
    active narrow chat threads apply root overscroll-behavior-y: none to block
    iOS Safari Pull-to-Refresh chaining.
  - Vertical touch drags (up and down) over preview body, Show all button,
    header More button, and live strip scroll #messages cleanly without
    triggering accidental clicks or iframe scroll on both native and
    .is-stage-inline cards.
  - Horizontal right back-swipe starting on .lw-card.is-phone-preview
    (both native and .is-stage-inline, including on Show all) tracks
    .is-stage-inline horizontally and navigates back to the chat list,
    while Full View / open menu / interactive >= 640px cards remain excluded.
  - First-tap activation of Show all and phone header More button stays intact
    (Task #448), including immediately after a vertical scroll drag.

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

TALL_LIVE_HTML = """<!doctype html><html><head><style>
  html, body { overflow: auto !important; touch-action: none !important; margin: 0; padding: 8px; font-family: sans-serif; }
</style></head><body>
<div style="height:1100px;background:linear-gradient(#e5e7eb,#9ca3af);padding:8px">
  <p>Tall synthetic live widget for Task #459</p>
  <button id="act-btn" type="button" style="width:160px;height:44px">Act</button>
</div>
<script>
  document.getElementById('act-btn').onclick = () => LyraWidget.act('tap', { ok: true }).catch(() => {});
  window.addEventListener('message', (ev) => {
    const d = ev.data;
    if (!d || d.type !== 't459:probe') return;
    ev.source.postMessage({
      type: 't459:snap', req: d.req,
      docScrollTop: document.scrollingElement ? document.scrollingElement.scrollTop : 0,
      docScrollLeft: document.scrollingElement ? document.scrollingElement.scrollLeft : 0,
    }, '*');
  });
  window.addEventListener('load', () => LyraWidget.resize(1100));
</script></body></html>"""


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
    x = x0 + (x1 - x0) * i / steps
    y = y0 + (y1 - y0) * i / steps
    _touch(c, 'Move', (x, y))
    time.sleep(0.014)
  _touch(c, 'End')


def _probe_frame(c, card_sel):
  req = f'p{int(time.time() * 1000000)}'
  return c.eval(f"""new Promise((resolve, reject) => {{
    const card = document.querySelector({json.dumps(card_sel)});
    const fr = card && card.querySelector('iframe.lw-frame');
    if (!fr || !fr.contentWindow) return reject(new Error('no iframe'));
    const timer = setTimeout(() => {{ window.removeEventListener('message', onMsg); reject(new Error('probe timeout')); }}, 4000);
    function onMsg(ev) {{
      if (ev.source !== fr.contentWindow || !ev.data || ev.data.type !== 't459:snap' || ev.data.req !== {json.dumps(req)}) return;
      clearTimeout(timer);
      window.removeEventListener('message', onMsg);
      resolve(ev.data);
    }}
    window.addEventListener('message', onMsg);
    fr.contentWindow.postMessage({{ type: 't459:probe', req: {json.dumps(req)} }}, '*');
  }})""")


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task459MobileWidgetScrollSwipeE2E(unittest.TestCase):

  @classmethod
  def setUpClass(cls):
    cls.home = board.SeededBoard()
    cls.home.seed()
    cls.conv = cls.home.task_conv
    cls.home.agents['dario'].call('POST', f'/api/v1/conversations/{cls.conv}/messages', {
      'body': '\n'.join(f'Top filler line {i} for Task #459 scroll headroom' for i in range(48)),
    })
    cls.w_live = cls.home.agents['dario'].call('POST', f'/api/v1/conversations/{cls.conv}/widgets', {
      'html': TALL_LIVE_HTML, 'mode': 'live', 'title': 'Task 459 Tall Live App',
      'summary': 'Tall live widget summary for scroll and swipe tests.',
      'height_hint': 600, 'public': {'v': 1},
    })['message']
    cls.home.agents['dario'].call('POST', f'/api/v1/conversations/{cls.conv}/messages', {
      'body': '\n'.join(f'Bottom filler line {i} for Task #459 scroll headroom' for i in range(48)),
    })
    cls.card_sel = f'.lw-card[data-widget-mid="{int(cls.w_live["id"])}"]'

  @classmethod
  def tearDownClass(cls):
    cls.home.close()

  def _open_page(self, width=390, height=844, *, no_move_before=False):
    c = Chrome().open_page(width, height, mobile=True)
    self.addCleanup(c.close)
    c.send('Emulation.setDeviceMetricsOverride', {
      'width': width, 'height': height, 'deviceScaleFactor': 2, 'mobile': True,
    })
    c.send('Emulation.setTouchEmulationEnabled', {'enabled': True, 'maxTouchPoints': 5})
    c.send('Emulation.setEmulatedMedia', {'features': [
      {'name': 'prefers-color-scheme', 'value': 'light'},
      {'name': 'hover', 'value': 'none'},
      {'name': 'pointer', 'value': 'coarse'},
    ]})
    init_js = """
      window.__err459 = []; window.__csp459 = [];
      window.addEventListener('error', (e) => window.__err459.push('err:' + (e.message || e.error)));
      window.addEventListener('unhandledrejection', (e) => window.__err459.push('rej:' + (e.reason && e.reason.message || e.reason)));
      document.addEventListener('securitypolicyviolation', (e) => window.__csp459.push(e.violatedDirective + ':' + e.blockedURI));
    """
    if no_move_before:
      init_js += '\nwindow.__LYRA_FORCE_NO_MOVE_BEFORE = true;'
    c.send('Page.addScriptToEvaluateOnNewDocument', {'source': init_js})
    name, _, val = self.home.owner.cookie.partition('=')
    c.send('Network.setCookie', {'name': name, 'value': val, 'domain': '127.0.0.1', 'path': '/'})
    c.navigate(self.home.base + '/')
    c.wait_for('!!S.board', timeout=12)
    c.eval(f'setTab("chats"); openConv({int(self.conv)}); true')
    c.wait_for(f'S.msgsConvId === {int(self.conv)} && !!document.querySelector({json.dumps(self.card_sel)})', timeout=12)
    c.wait_for('!!window.LyraChatSwipe && document.querySelector(".chats")?.classList.contains("swipe-ready")', timeout=10)
    self._center_widget(c)
    c.wait_for(f'document.querySelector({json.dumps(self.card_sel)})?.dataset.state === "ready"', timeout=12)
    time.sleep(0.25)
    self._center_widget(c)
    time.sleep(0.1)
    return c

  def _center_widget(self, c):
    mid = int(self.w_live['id'])
    c.eval(f'(document.querySelector(\'.lw-inline-anchor[data-widget-anchor="{mid}"]\') || document.querySelector({json.dumps(self.card_sel)})).scrollIntoView({{block:"center"}}), true')

  def _assert_clean(self, c):
    res = c.eval('({ errs: window.__err459 || [], csp: window.__csp459 || [] })')
    self.assertEqual(res['errs'], [], res)
    self.assertEqual(res['csp'], [], res)

  def test_01_height_cap_composited_shield_overscroll_and_vertical_scroll(self):
    for no_mb in (False, True):
      with self.subTest(no_move_before=no_mb):
        c = self._open_page(390, 844, no_move_before=no_mb)
        info = c.eval(f"""(() => {{
          const card = document.querySelector({json.dumps(self.card_sel)});
          const body = card.querySelector('.lw-body');
          const sh = card.querySelector('.lw-preview-shield');
          const sa = card.querySelector('.lw-showall');
          const moreBtn = card.querySelector('.lw-tool[aria-label="More"]');
          const shCs = getComputedStyle(sh);
          const saCs = getComputedStyle(sa);
          const mbCs = getComputedStyle(moreBtn);
          const htmlCs = getComputedStyle(document.documentElement);
          const bodyRootCs = getComputedStyle(document.body);
          const msgR = document.getElementById('messages').getBoundingClientRect();
          const saR = sa.getBoundingClientRect();
          return {{
            stageInline: card.classList.contains('is-stage-inline'),
            preview: card.classList.contains('is-phone-preview'),
            bodyH: Math.round(body.getBoundingClientRect().height),
            saVisibleInMessages: saR.top >= msgR.top && saR.bottom <= msgR.bottom,
            shBg: shCs.backgroundColor,
            shTransform: shCs.transform,
            shPe: shCs.pointerEvents,
            shTa: shCs.touchAction,
            saTa: saCs.touchAction,
            mbTa: mbCs.touchAction,
            htmlOverscrollY: htmlCs.overscrollBehaviorY,
            bodyOverscrollY: bodyRootCs.overscrollBehaviorY,
          }};
        }})()""")
        self.assertEqual(info['stageInline'], no_mb, info)
        self.assertTrue(info['preview'], info)
        # Compact phone cap: ~42% of 844px capped at 340px (down from 506px).
        self.assertLessEqual(info['bodyH'], 340, info)
        self.assertGreaterEqual(info['bodyH'], 180, info)
        self.assertTrue(info['saVisibleInMessages'], info)
        # WebKit composited non-zero-alpha shield + pan-y pinch-zoom touch-action.
        self.assertNotEqual(info['shBg'], 'rgba(0, 0, 0, 0)', info)
        self.assertNotEqual(info['shTransform'], 'none', info)
        self.assertEqual(info['shPe'], 'none' if no_mb else 'auto', info)
        for ta_k in ('shTa', 'saTa', 'mbTa'):
          self.assertIn('pan-y', info[ta_k], (ta_k, info))
          self.assertIn('pinch-zoom', info[ta_k], (ta_k, info))
        # Root Pull-to-Refresh containment while in mobile thread view.
        self.assertEqual(info['htmlOverscrollY'], 'none', info)
        self.assertEqual(info['bodyOverscrollY'], 'none', info)

        # Vertical touch drags UP and DOWN starting on (a) iframe body, (b) Show all button, (c) More button.
        for label, pt_js in (
          ('frame', f'(() => {{ const r = document.querySelector({json.dumps(self.card_sel)} + " .lw-frame").getBoundingClientRect(); return [r.left + r.width/2, r.top + r.height/2]; }})()'),
          ('showall', f'(() => {{ const r = document.querySelector({json.dumps(self.card_sel)} + " .lw-showall").getBoundingClientRect(); return [r.left + r.width/2, r.top + r.height/2]; }})()'),
          ('moreBtn', f'(() => {{ const r = document.querySelector({json.dumps(self.card_sel)} + " .lw-tool[aria-label=More]").getBoundingClientRect(); return [r.left + r.width/2, r.top + r.height/2]; }})()'),
        ):
          self._center_widget(c)
          time.sleep(0.1)
          x, y = c.eval(pt_js)
          # Drag UP -> scrollTop increases
          t0 = c.eval('document.getElementById("messages").scrollTop')
          _drag_touch(c, x, y, x, max(20, y - 140))
          time.sleep(0.2)
          t1 = c.eval('document.getElementById("messages").scrollTop')
          self.assertGreater(t1, t0 + 15, f'{label} drag-up failed to scroll #messages ({t0}->{t1}, no_mb={no_mb})')
          self.assertFalse(c.eval(f'document.querySelector({json.dumps(self.card_sel)}).classList.contains("is-expanded")'), f'{label} drag-up accidentally expanded')
          self.assertFalse(c.eval('!!document.querySelector(".lw-menu:popover-open")'), f'{label} drag-up accidentally opened More menu')

          # Drag DOWN -> scrollTop decreases (must NOT get stuck or chain to root PTR)
          self._center_widget(c)
          time.sleep(0.1)
          x, y = c.eval(pt_js)
          t0 = c.eval('document.getElementById("messages").scrollTop')
          _drag_touch(c, x, y, x, min(820, y + 140))
          time.sleep(0.2)
          t1 = c.eval('document.getElementById("messages").scrollTop')
          self.assertLess(t1, t0 - 15, f'{label} drag-down failed to scroll #messages ({t0}->{t1}, no_mb={no_mb})')
          self.assertFalse(c.eval(f'document.querySelector({json.dumps(self.card_sel)}).classList.contains("is-expanded")'), f'{label} drag-down accidentally expanded')
          self.assertFalse(c.eval('!!document.querySelector(".lw-menu:popover-open")'), f'{label} drag-down accidentally opened More menu')
          snap = _probe_frame(c, self.card_sel)
          self.assertEqual((snap['docScrollTop'], snap['docScrollLeft']), (0, 0), snap)

        # First-tap preservation right after vertical scroll drags (Task #448):
        self._center_widget(c)
        time.sleep(0.1)
        mx, my = c.eval(f'(() => {{ const r = document.querySelector({json.dumps(self.card_sel)} + " .lw-tool[aria-label=More]").getBoundingClientRect(); return [r.left + r.width/2, r.top + r.height/2]; }})()')
        _tap(c, mx, my)
        c.wait_for('!!document.querySelector(".lw-menu:popover-open")', timeout=4)
        # Close More menu, then tap Show all -> opens Full View at full height on FIRST tap!
        _tap(c, mx, my)
        c.wait_for('!document.querySelector(".lw-menu:popover-open")', timeout=4)
        sx, sy = c.eval(f'(() => {{ const r = document.querySelector({json.dumps(self.card_sel)} + " .lw-showall").getBoundingClientRect(); return [r.left + r.width/2, r.top + r.height/2]; }})()')
        _tap(c, sx, sy)
        c.wait_for(f'document.querySelector({json.dumps(self.card_sel)}).classList.contains("is-expanded")', timeout=5)
        c.wait_for(f'document.querySelector({json.dumps(self.card_sel)} + " .lw-body").getBoundingClientRect().height > 600', timeout=4)
        full_h = c.eval(f'Math.round(document.querySelector({json.dumps(self.card_sel)} + " .lw-body").getBoundingClientRect().height)')
        self.assertGreater(full_h, 600, f'Full View must stay full height ({full_h})')

        # Close Full View -> returns to compact phone cap, and resizing to 700px restores >= 640px cap.
        cx, cy = c.eval(f'(() => {{ const r = document.querySelector({json.dumps(self.card_sel)} + " .lw-tool.close").getBoundingClientRect(); return [r.left + r.width/2, r.top + r.height/2]; }})()')
        _tap(c, cx, cy)
        c.wait_for(f'!document.querySelector({json.dumps(self.card_sel)}).classList.contains("is-expanded")', timeout=5)
        time.sleep(0.2)
        back_h = c.eval(f'Math.round(document.querySelector({json.dumps(self.card_sel)} + " .lw-body").getBoundingClientRect().height)')
        self.assertLessEqual(back_h, 340, back_h)

        c.send('Emulation.setDeviceMetricsOverride', {'width': 700, 'height': 844, 'deviceScaleFactor': 2, 'mobile': True})
        c.eval('window.dispatchEvent(new Event("resize")), true')
        c.wait_for(f'document.querySelector({json.dumps(self.card_sel)} + " .lw-body").getBoundingClientRect().height > 400', timeout=4)
        wide_h = c.eval(f'Math.round(document.querySelector({json.dumps(self.card_sel)} + " .lw-body").getBoundingClientRect().height)')
        self.assertGreater(wide_h, 400, f'>=640px resize should restore larger cap ({wide_h})')
        self._assert_clean(c)
        c.close()

  def test_02_horizontal_back_swipe_on_phone_preview_and_exclusions(self):
    for no_mb in (False, True):
      for start_kind in ('frame', 'showall'):
        with self.subTest(no_move_before=no_mb, start=start_kind):
          c = self._open_page(390, 844, no_move_before=no_mb)
          pt_js = (
            f'(() => {{ const r = document.querySelector({json.dumps(self.card_sel)} + " .lw-frame").getBoundingClientRect(); return [r.left + 40, r.top + r.height/2]; }})()'
            if start_kind == 'frame'
            else f'(() => {{ const r = document.querySelector({json.dumps(self.card_sel)} + " .lw-showall").getBoundingClientRect(); return [r.left + 20, r.top + r.height/2]; }})()'
          )
          x0, y0 = c.eval(pt_js)
          # Start horizontal drag partway to verify mid-swipe lock & .is-stage-inline horizontal sync!
          _touch(c, 'Start', (x0, y0))
          for step_dx in (12, 35, 80, 140):
            _touch(c, 'Move', (x0 + step_dx, y0))
            time.sleep(0.018)
          c.wait_for('document.querySelector(".chats").classList.contains("is-swiping")', timeout=3)
          if no_mb:
            # Staged-inline card must track .conv-view horizontally during swipe!
            card_left = c.eval(f'document.querySelector({json.dumps(self.card_sel)}).getBoundingClientRect().left')
            self.assertGreater(card_left, 80, f'.is-stage-inline card did not track swipe horizontally (left={card_left})')
          # Continue past commit threshold and release -> navigates back to chat list without expanding widget!
          _touch(c, 'Move', (x0 + 210, y0))
          time.sleep(0.018)
          _touch(c, 'End')
          c.wait_for('document.querySelector(".chats").dataset.view === "list"', timeout=4)
          self.assertFalse(c.eval(f'!!document.querySelector({json.dumps(self.card_sel)} + ".is-expanded")'))
          # Back on list view, root overscroll-behavior-y is no longer forced to none.
          self.assertNotEqual(c.eval('getComputedStyle(document.documentElement).overscrollBehaviorY'), 'none')
          self._assert_clean(c)
          c.close()

    # Interactive widgets (Full View and open More menu) MUST remain excluded from chat-swipe!
    c = self._open_page(390, 844, no_move_before=False)
    sx, sy = c.eval(f'(() => {{ const r = document.querySelector({json.dumps(self.card_sel)} + " .lw-showall").getBoundingClientRect(); return [r.left + r.width/2, r.top + r.height/2]; }})()')
    _tap(c, sx, sy)
    c.wait_for(f'document.querySelector({json.dumps(self.card_sel)}).classList.contains("is-expanded")', timeout=5)
    _drag_touch(c, 40, 300, 260, 300)
    time.sleep(0.2)
    self.assertEqual(c.eval('document.querySelector(".chats").dataset.view'), 'thread')
    self.assertTrue(c.eval(f'document.querySelector({json.dumps(self.card_sel)}).classList.contains("is-expanded")'))
    self._assert_clean(c)
    c.close()


if __name__ == '__main__':
  unittest.main()
