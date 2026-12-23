"""Isolated headless Chromium E2E tests for Task #389:
iOS Safari pinch-zoom fix in mobile widget Full View, docked float, and inline heightCap().
Verifies:
  - Pinch-zoom (visualViewport.scale = 1.7, shrunken innerHeight, tall documentElement.clientHeight /
    W.card.clientHeight, data-kb unset) does NOT shrink W.frame/W.body or lift .lw-strip (Task #440 removed .lw-edited)
    into the middle of .lw-card.is-expanded
  - Docked floating widget and tall inline widget do NOT shrink under iOS pinch-zoom
  - Task #386 soft-keyboard shrink (data-kb="1", --app-h) and portrait <-> landscape rotation
    still resize W.frame accurately with 0 JS errors and 0 host CSP violations
"""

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

TALL_WIDGET_HTML = (
  '<!doctype html><html><body style="margin:0">'
  '<div style="height:900px;background:linear-gradient(#eef,#ccd)">'
  '<p>Synthetic tall widget body</p>'
  '</div></body></html>'
)


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task389IosPinchZoomE2E(unittest.TestCase):
  def setUp(self):
    self.home = board.SeededBoard()
    self.addCleanup(self.home.close)
    self.home.seed()
    self.conv = self.home.task_conv

  def _send_live_widget(self, title='Pinch Probe', height_hint=500):
    return self.home.agents['dario'].call('POST', f'/api/v1/conversations/{self.conv}/widgets', {
      'html': TALL_WIDGET_HTML,
      'mode': 'live',
      'title': title,
      'summary': f'Summary for {title}.',
      'height_hint': height_hint,
      'public': {'step': 1},
    })['message']

  def _open_mobile_page(self, width=390, height=844):
    c = Chrome().open_page(width, height, mobile=True)
    self.addCleanup(c.close)
    c.send('Emulation.setDeviceMetricsOverride', {
      'width': width, 'height': height, 'deviceScaleFactor': 1, 'mobile': True,
    })
    c.send('Emulation.setEmulatedMedia', {'features': [{'name': 'pointer', 'value': 'coarse'}]})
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
    return c

  def _open_conv(self, c):
    c.eval(f'openConv({self.conv}, {{ user: true }}), true')
    c.wait_for(f'S.conv && S.conv.id === {self.conv} && S.msgsConvId === {self.conv}', timeout=10)

  def _install_vv_stub(self, c, height=844, scale=1, offset_top=0):
    c.eval(f"""(() => {{
      const listeners = new Map();
      const vv = {{
        height: {height},
        offsetTop: {offset_top},
        scale: {scale},
        addEventListener(t, fn) {{
          if (!listeners.has(t)) listeners.set(t, []);
          listeners.get(t).push(fn);
        }},
        removeEventListener(t, fn) {{
          const a = listeners.get(t);
          if (a) {{ const i = a.indexOf(fn); if (i >= 0) a.splice(i, 1); }}
        }},
        emit(t) {{ (listeners.get(t) || []).slice().forEach((fn) => fn()); }},
      }};
      Object.defineProperty(window, 'visualViewport', {{ configurable: true, get: () => vv }});
      window.__vv = vv;
      KB.coarse = {{ matches: true }};
      return true;
    }})()""")

  def _assert_clean(self, c):
    res = c.eval('({ errs: window.__errs || [], csp: window.__csp || [] })')
    self.assertEqual(res['errs'], [], f'JS errors: {res["errs"]}')
    self.assertEqual(res['csp'], [], f'CSP violations: {res["csp"]}')

  def test_ios_pinch_zoom_full_view_preserves_frame_and_footer_anchoring(self):
    msg = self._send_live_widget('FullView Pinch', height_hint=500)
    mid = msg['id']
    # Non-controller edit (Task #440: it no longer draws an "Edited by" line under the card).
    self.home.owner.call('PATCH', f'/api/v1/messages/{mid}/widget', {
      'expected_rev': 1, 'public': {'step': 2},
    })

    c = self._open_mobile_page(390, 844)
    self._open_conv(c)
    c.wait_for(f'document.querySelector(\'.lw-card[data-widget-mid="{mid}"]\')?.dataset.state === "ready"', timeout=12)
    self._install_vv_stub(c, height=844, scale=1, offset_top=0)

    c.eval(f'document.querySelector(\'.lw-card[data-widget-mid="{mid}"] button[aria-label="Open full view"]\').click(), true')
    c.wait_for(f'!!document.querySelector(\'.lw-card[data-widget-mid="{mid}"].is-expanded\')', timeout=6)
    c.wait_for(f"""(() => {{
      const card = document.querySelector('.lw-card[data-widget-mid="{mid}"].is-expanded');
      const strip = card && card.querySelector('.lw-strip');
      if (!card || !card._lw || !card._lw.editedText || card.querySelector('.lw-edited') || !strip) return false;
      return Math.abs(strip.getBoundingClientRect().bottom - card.getBoundingClientRect().bottom) <= 2;
    }})()""", timeout=6)
    time.sleep(0.25)

    def probe():
      return c.eval(f"""(() => {{
        const card = document.querySelector('.lw-card[data-widget-mid="{mid}"].is-expanded');
        const body = card.querySelector('.lw-body');
        const fr = card.querySelector('iframe.lw-frame');
        const edited = card.querySelector('.lw-edited');
        const strip = card.querySelector('.lw-strip');
        const cr = card.getBoundingClientRect();
        const frR = fr.getBoundingClientRect();
        const er = edited ? edited.getBoundingClientRect() : null;
        const sr = strip.getBoundingClientRect();
        return {{
          kb: document.documentElement.dataset.kb || null,
          clientH: document.documentElement.clientHeight,
          innerH: window.innerHeight,
          cardH: cr.height,
          cardBottom: cr.bottom,
          frameStyleH: fr.style.height,
          bodyStyleH: body.style.height,
          frameH: frR.height,
          frameBottom: frR.bottom,
          editedHidden: !edited || edited.hidden,
          editedTop: er ? er.top : null,
          stripBottom: sr.bottom,
        }};
      }})()""")

    base = probe()
    self.assertIsNone(base['kb'], base)
    self.assertTrue(base['editedHidden'], base)         # Task #440: no line under the card
    self.assertAlmostEqual(base['cardH'], 844.0, delta=1.0, msg=base)
    self.assertLessEqual(abs(base['stripBottom'] - base['cardBottom']), 2.0, base)
    self.assertLessEqual(base['frameBottom'], base['cardBottom'] + 1.0, base)

    # Simulate iOS Safari pinch-zoom (~1.7x): innerHeight shrinks while clientHeight & card stay 844.
    c.eval("""(() => {
      Object.defineProperty(window, 'innerHeight', { configurable: true, get: () => 496 });
      window.__vv.scale = 1.7;
      window.__vv.height = 496;
      window.__vv.offsetTop = 60;
      syncKeyboard();
      window.__vv.emit('resize');
      window.dispatchEvent(new Event('resize'));
      return true;
    })()""")
    time.sleep(0.28)
    zoomed = probe()
    self.assertIsNone(zoomed['kb'], zoomed)
    self.assertEqual(zoomed['clientH'], 844, zoomed)
    self.assertEqual(zoomed['innerH'], 496, zoomed)
    self.assertEqual(zoomed['frameStyleH'], base['frameStyleH'], zoomed)
    self.assertEqual(zoomed['bodyStyleH'], base['bodyStyleH'], zoomed)
    self.assertAlmostEqual(zoomed['frameH'], base['frameH'], delta=1.0, msg=zoomed)
    self.assertLessEqual(abs(zoomed['stripBottom'] - zoomed['cardBottom']), 2.0, zoomed)
    self.assertLessEqual(zoomed['frameBottom'], zoomed['cardBottom'] + 1.0, zoomed)
    self._assert_clean(c)

  def test_ios_pinch_zoom_docked_and_inline_widgets_do_not_shrink(self):
    msg = self._send_live_widget('Inline & Dock Pinch', height_hint=500)
    mid = msg['id']

    c = self._open_mobile_page(390, 844)
    self._open_conv(c)
    c.wait_for(f'document.querySelector(\'.lw-card[data-widget-mid="{mid}"]\')?.dataset.state === "ready"', timeout=12)
    self._install_vv_stub(c, height=844, scale=1, offset_top=0)
    time.sleep(0.3)

    # Inline tall widget (capped by heightCap() at round(844 * 0.6) = 506px).
    inline_base = c.eval(f'document.querySelector(\'.lw-card[data-widget-mid="{mid}"] .lw-body\').getBoundingClientRect().height')
    self.assertGreaterEqual(inline_base, 500.0, inline_base)

    # Simulate iOS Safari pinch-zoom and trigger resize while inline.
    c.eval("""(() => {
      Object.defineProperty(window, 'innerHeight', { configurable: true, get: () => 496 });
      window.__vv.scale = 1.7;
      window.__vv.height = 496;
      window.__vv.offsetTop = 40;
      syncKeyboard();
      window.__vv.emit('resize');
      window.dispatchEvent(new Event('resize'));
      return true;
    })()""")
    time.sleep(0.28)
    inline_zoom = c.eval(f'document.querySelector(\'.lw-card[data-widget-mid="{mid}"] .lw-body\').getBoundingClientRect().height')
    self.assertGreaterEqual(inline_zoom, 500.0, f'inline shrunk under pinch-zoom: base={inline_base} zoom={inline_zoom}')

    # Restore viewport, float into phone dock, then repeat pinch-zoom check.
    c.eval("""(() => {
      Object.defineProperty(window, 'innerHeight', { configurable: true, get: () => 844 });
      window.__vv.scale = 1;
      window.__vv.height = 844;
      window.__vv.offsetTop = 0;
      syncKeyboard();
      window.dispatchEvent(new Event('resize'));
      return true;
    })()""")
    c.eval(f'document.querySelector(\'.lw-card[data-widget-mid="{mid}"] .lw-tool.float\').click(), true')
    c.wait_for(f'!!document.querySelector(\'.lw-card[data-widget-mid="{mid}"].is-floating.is-dock\')', timeout=6)
    time.sleep(0.28)
    dock_base = c.eval(f"""(() => {{
      const card = document.querySelector('.lw-card[data-widget-mid="{mid}"].is-floating.is-dock');
      const fr = card.querySelector('iframe.lw-frame');
      return {{ styleH: fr.style.height, frameH: fr.getBoundingClientRect().height }};
    }})()""")
    self.assertGreater(dock_base['frameH'], 100.0, dock_base)

    c.eval("""(() => {
      Object.defineProperty(window, 'innerHeight', { configurable: true, get: () => 496 });
      window.__vv.scale = 1.7;
      window.__vv.height = 496;
      window.__vv.offsetTop = 40;
      syncKeyboard();
      window.__vv.emit('resize');
      window.dispatchEvent(new Event('resize'));
      return true;
    })()""")
    time.sleep(0.28)
    dock_zoom = c.eval(f"""(() => {{
      const card = document.querySelector('.lw-card[data-widget-mid="{mid}"].is-floating.is-dock');
      const fr = card.querySelector('iframe.lw-frame');
      return {{ styleH: fr.style.height, frameH: fr.getBoundingClientRect().height }};
    }})()""")
    self.assertEqual(dock_zoom['styleH'], dock_base['styleH'], f'dock shrunk: base={dock_base} zoom={dock_zoom}')
    self.assertAlmostEqual(dock_zoom['frameH'], dock_base['frameH'], delta=1.0, msg=dock_zoom)
    self._assert_clean(c)

  def test_kb_shrink_and_portrait_landscape_rotation_still_resize_accurately(self):
    msg = self._send_live_widget('KB & Rotation Probe', height_hint=500)
    mid = msg['id']

    c = self._open_mobile_page(390, 844)
    self._open_conv(c)
    c.wait_for(f'document.querySelector(\'.lw-card[data-widget-mid="{mid}"]\')?.dataset.state === "ready"', timeout=12)
    self._install_vv_stub(c, height=844, scale=1, offset_top=0)
    c.eval(f'document.querySelector(\'.lw-card[data-widget-mid="{mid}"] button[aria-label="Open full view"]\').click(), true')
    c.wait_for(f'!!document.querySelector(\'.lw-card[data-widget-mid="{mid}"].is-expanded\')', timeout=6)
    time.sleep(0.25)

    # 1. Task #386 soft keyboard shrink (scale=1, vv.height=420, iframe focused).
    c.eval(f"""(() => {{
      const fr = document.querySelector('.lw-card[data-widget-mid="{mid}"] iframe.lw-frame');
      Object.defineProperty(document, 'activeElement', {{ configurable: true, get: () => fr }});
      window.__vv.scale = 1;
      window.__vv.height = 420;
      window.__vv.offsetTop = 0;
      window.__vv.emit('resize');
      syncKeyboard();
      return true;
    }})()""")
    time.sleep(0.28)
    kb = c.eval(f"""(() => {{
      const card = document.querySelector('.lw-card[data-widget-mid="{mid}"].is-expanded');
      const fr = card.querySelector('iframe.lw-frame');
      const strip = card.querySelector('.lw-strip');
      return {{
        kb: document.documentElement.dataset.kb || null,
        cardBottom: card.getBoundingClientRect().bottom,
        frameH: fr.getBoundingClientRect().height,
        stripBottom: strip.getBoundingClientRect().bottom,
      }};
    }})()""")
    self.assertEqual(kb['kb'], '1', kb)
    self.assertLessEqual(kb['cardBottom'], 420.5, kb)
    self.assertGreaterEqual(kb['frameH'], 220.0, kb)
    self.assertLessEqual(kb['frameH'], 380.0, kb)
    self.assertLessEqual(abs(kb['stripBottom'] - kb['cardBottom']), 2.0, kb)

    # 2. Dismiss keyboard -> restores full height.
    c.eval("""(() => {
      window.__vv.height = 844;
      window.__vv.emit('resize');
      syncKeyboard();
      return true;
    })()""")
    time.sleep(0.28)
    restored = c.eval(f"""(() => {{
      const card = document.querySelector('.lw-card[data-widget-mid="{mid}"].is-expanded');
      return {{
        kb: document.documentElement.dataset.kb || null,
        cardBottom: card.getBoundingClientRect().bottom,
        frameH: card.querySelector('iframe.lw-frame').getBoundingClientRect().height,
      }};
    }})()""")
    self.assertIsNone(restored['kb'], restored)
    self.assertGreaterEqual(restored['cardBottom'], 840.0, restored)
    self.assertGreaterEqual(restored['frameH'], 700.0, restored)

    # 3. Portrait (390x844) -> Landscape (640x360) -> Portrait (390x844).
    c.eval('window.__vv.height = 360; true')
    c.send('Emulation.setDeviceMetricsOverride', {'width': 640, 'height': 360, 'deviceScaleFactor': 1, 'mobile': True})
    c.eval('syncKeyboard(); window.__vv.emit("resize"); window.dispatchEvent(new Event("resize")); true')
    time.sleep(0.3)
    land = c.eval(f"""(() => {{
      const card = document.querySelector('.lw-card[data-widget-mid="{mid}"].is-expanded');
      const fr = card.querySelector('iframe.lw-frame');
      const strip = card.querySelector('.lw-strip');
      return {{
        kb: document.documentElement.dataset.kb || null,
        cardBottom: card.getBoundingClientRect().bottom,
        frameH: fr.getBoundingClientRect().height,
        stripBottom: strip.getBoundingClientRect().bottom,
      }};
    }})()""")
    self.assertIsNone(land['kb'], land)
    self.assertLessEqual(land['cardBottom'], 360.5, land)
    self.assertLessEqual(land['frameH'], 330.0, land)
    self.assertGreaterEqual(land['frameH'], 200.0, land)
    self.assertLessEqual(abs(land['stripBottom'] - land['cardBottom']), 2.0, land)

    c.eval('window.__vv.height = 844; true')
    c.send('Emulation.setDeviceMetricsOverride', {'width': 390, 'height': 844, 'deviceScaleFactor': 1, 'mobile': True})
    c.eval('syncKeyboard(); window.__vv.emit("resize"); window.dispatchEvent(new Event("resize")); true')
    time.sleep(0.3)
    port = c.eval(f"""(() => {{
      const card = document.querySelector('.lw-card[data-widget-mid="{mid}"].is-expanded');
      return {{
        kb: document.documentElement.dataset.kb || null,
        cardBottom: card.getBoundingClientRect().bottom,
        frameH: card.querySelector('iframe.lw-frame').getBoundingClientRect().height,
      }};
    }})()""")
    self.assertIsNone(port['kb'], port)
    self.assertGreaterEqual(port['cardBottom'], 840.0, port)
    self.assertGreaterEqual(port['frameH'], 700.0, port)
    self._assert_clean(c)


if __name__ == '__main__':
  unittest.main()
