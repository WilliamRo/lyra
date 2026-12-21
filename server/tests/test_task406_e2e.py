"""Isolated headless Chromium E2E tests for Task #406:
Defense-in-depth mobile inline w-msg preview scroll lock (< 640px) across both
native moveBefore DOM and forced Safari fallback (__LYRA_FORCE_NO_MOVE_BEFORE):
  - Layer 1 (bridge preview lock): viewport.preview, :root[data-preview="1"],
    appended <style data-lw-preview-lock="1"> beating author CSS !important,
    data-lw-scroll-lock="1" on inner overflow auto/scroll/overlay panes,
    <textarea>, [contenteditable], and dynamically injected scrollers while
    leaving overflow: visible artwork untouched.
  - Layer 2 (iframe attribute): scrolling="no" while previewing, removed in
    Full View and at >= 640px without reloading the iframe.
  - Layer 3 (parent-DOM shield & fallback header pass-through):
      * native: .lw-preview-shield pointer-events: auto, touch-action: pan-y pinch-zoom
      * fallback (.is-stage-inline): .lw-preview-shield pointer-events: none and
        non-button .lw-head pass-through (buttons stay pointer-events: auto)
  - Vertical touch swipes and wheel events over preview (incl. inner scrollers
    and fallback non-button .lw-head strip) scroll #messages / .ext-thread-scroll
    while iframe and every inner scroller stay at scrollTop=0 / scrollLeft=0.
  - Show all -> Full View immediately restores internal Y/X scrolling with zero
    iframe reload; closing Full View re-locks cleanly.
  - 639 <-> 640px transitions restore and re-lock inline scrolling cleanly.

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

TALL_SCROLL_HTML = """<!doctype html><html><head><style>
  html, body { overflow: auto !important; touch-action: none !important; margin: 0; padding: 8px; font-family: sans-serif; }
</style></head><body>
<div style="height:1100px;background:linear-gradient(#e5e7eb,#9ca3af);padding:8px">
  <p>Tall synthetic scrollable widget</p>
  <button id="tall-btn" type="button">Tall button</button>
</div>
<script>
  window.addEventListener('message', (ev) => {
    const d = ev.data;
    if (!d || d.type !== 't406:probe') return;
    const r = document.documentElement;
    const st = document.querySelector('style[data-lw-preview-lock="1"]');
    const rcs = getComputedStyle(r), bcs = getComputedStyle(document.body);
    ev.source.postMessage({
      type: 't406:snap', req: d.req,
      preview: r.dataset.preview || '',
      hasLockStyle: !!st,
      lockStyleIsLast: !!(st && st.parentElement === r && r.lastElementChild === st),
      rootOvY: rcs.overflowY, bodyOvY: bcs.overflowY,
      rootPe: rcs.pointerEvents, bodyPe: bcs.pointerEvents,
      rootTa: rcs.touchAction,
      docScrollTop: document.scrollingElement ? document.scrollingElement.scrollTop : 0,
      docScrollLeft: document.scrollingElement ? document.scrollingElement.scrollLeft : 0,
    }, '*');
  });
  window.addEventListener('load', () => LyraWidget.resize(1100));
</script></body></html>"""

UNCAPPED_SCROLLER_HTML = """<!doctype html><html><head><style>
  html, body { margin: 0; padding: 6px; font-family: sans-serif; }
  #inner-y { height: 74px; overflow-y: auto; border: 1px solid #888; margin-bottom: 4px; }
  #inner-x { width: 100%; overflow-x: auto; white-space: nowrap; border: 1px solid #888; margin-bottom: 4px; }
  #ce { height: 42px; overflow-y: auto; border: 1px solid #888; margin-top: 4px; }
  #art { overflow: visible; height: 22px; background: #dbeafe; margin-top: 4px; }
</style></head><body>
<div id="inner-y"></div>
<div id="inner-x"><span style="display:inline-block;width:900px">Horizontal wide scroller synthetic content 1234567890</span></div>
<textarea id="ta" rows="2" style="width:100%"></textarea>
<div id="ce" contenteditable="true"></div>
<div id="art"><span>visible artwork</span></div>
<div id="dyn-host"></div>
<script>
  const lines = Array.from({ length: 24 }, (_, i) => 'Synthetic line ' + i).join('\\n');
  document.getElementById('inner-y').innerHTML = Array.from({ length: 24 }, (_, i) => '<div>Row ' + i + '</div>').join('');
  document.getElementById('ta').value = lines;
  document.getElementById('ce').innerHTML = Array.from({ length: 20 }, (_, i) => '<div>Edit ' + i + '</div>').join('');
  function addDyn(id) {
    if (document.getElementById(id)) return;
    const d = document.createElement('div');
    d.id = id;
    d.style.cssText = 'height:44px;overflow-y:auto;border:1px solid #888;margin-top:4px';
    d.innerHTML = Array.from({ length: 16 }, (_, i) => '<div>Dyn ' + id + ' ' + i + '</div>').join('');
    document.getElementById('dyn-host').appendChild(d);
  }
  LyraWidget.onState((s) => {
    addDyn('dyn-y');
    if (s && s.public && s.public.extra) addDyn('dyn2-y');
    LyraWidget.resize(document.documentElement.scrollHeight);
  });
  const rectObj = (el) => {
    if (!el) return null;
    const b = el.getBoundingClientRect();
    return { x: b.left + b.width / 2, y: b.top + b.height / 2, w: b.width, h: b.height };
  };
  window.addEventListener('message', (ev) => {
    const d = ev.data;
    if (!d || d.type !== 't406:probe') return;
    const r = document.documentElement;
    const st = document.querySelector('style[data-lw-preview-lock="1"]');
    const iy = document.getElementById('inner-y');
    const ix = document.getElementById('inner-x');
    const ta = document.getElementById('ta');
    const ce = document.getElementById('ce');
    const art = document.getElementById('art');
    const dy = document.getElementById('dyn-y');
    const dy2 = document.getElementById('dyn2-y');
    const rcs = getComputedStyle(r), bcs = getComputedStyle(document.body);
    ev.source.postMessage({
      type: 't406:snap', req: d.req,
      preview: r.dataset.preview || '',
      hasLockStyle: !!st,
      lockStyleIsLast: !!(st && st.parentElement === r && r.lastElementChild === st),
      rootOvY: rcs.overflowY, bodyOvY: bcs.overflowY,
      rootPe: rcs.pointerEvents, bodyPe: bcs.pointerEvents,
      rootTa: rcs.touchAction,
      innerYLock: iy.getAttribute('data-lw-scroll-lock'),
      innerYOvY: getComputedStyle(iy).overflowY,
      innerYScrollTop: iy.scrollTop,
      innerXLock: ix.getAttribute('data-lw-scroll-lock'),
      innerXOvX: getComputedStyle(ix).overflowX,
      innerXScrollLeft: ix.scrollLeft,
      taLock: ta.getAttribute('data-lw-scroll-lock'),
      taScrollTop: ta.scrollTop,
      ceLock: ce.getAttribute('data-lw-scroll-lock'),
      ceScrollTop: ce.scrollTop,
      dynYLock: dy ? dy.getAttribute('data-lw-scroll-lock') : null,
      dynYScrollTop: dy ? dy.scrollTop : -1,
      dyn2YLock: dy2 ? dy2.getAttribute('data-lw-scroll-lock') : null,
      dyn2YScrollTop: dy2 ? dy2.scrollTop : -1,
      artLock: art.getAttribute('data-lw-scroll-lock'),
      artOvY: getComputedStyle(art).overflowY,
      lockCount: document.querySelectorAll('[data-lw-scroll-lock]').length,
      docScrollTop: document.scrollingElement ? document.scrollingElement.scrollTop : 0,
      docScrollLeft: document.scrollingElement ? document.scrollingElement.scrollLeft : 0,
      innerYRect: rectObj(iy),
      innerXRect: rectObj(ix),
    }, '*');
  });
  window.addEventListener('load', () => LyraWidget.resize(260));
</script></body></html>"""


RESPONSIVE_HTML = """<!doctype html><html><head><style>
  html, body { margin: 0; padding: 6px; font-family: sans-serif; }
  body:last-child { padding-bottom: 18px; }
  #resp-panel { border: 1px solid #888; margin-bottom: 6px; }
  @media (max-width: 480px) { #resp-panel { height: 60px; overflow-y: auto; } }
  @media (min-width: 481px) { #resp-panel { height: auto; overflow: visible; } }
  #tog-panel { border: 1px solid #888; }
  #tog-panel.can-scroll { height: 60px; overflow-y: auto; }
</style></head><body>
<div id="resp-panel"></div>
<div id="tog-panel" class="can-scroll"></div>
<script>
  const rows = Array.from({ length: 18 }, (_, i) => '<div>Row ' + i + '</div>').join('');
  document.getElementById('resp-panel').innerHTML = rows;
  document.getElementById('tog-panel').innerHTML = rows;
  window.addEventListener('message', (ev) => {
    const d = ev.data;
    if (!d) return;
    if (d.type === 't406:cmd') {
      const tp = document.getElementById('tog-panel');
      if (d.action === 'togOff') tp.classList.remove('can-scroll');
      if (d.action === 'togOn') tp.classList.add('can-scroll');
      LyraWidget.resize(document.documentElement.scrollHeight);
      ev.source.postMessage({ type: 't406:snap', req: d.req, ok: true }, '*');
      return;
    }
    if (d.type !== 't406:probe') return;
    const r = document.documentElement;
    const st = document.querySelector('style[data-lw-preview-lock="1"]');
    const rp = document.getElementById('resp-panel');
    const tp = document.getElementById('tog-panel');
    ev.source.postMessage({
      type: 't406:snap', req: d.req,
      preview: r.dataset.preview || '',
      hasLockStyle: !!st,
      lockStyleIsLast: !!(st && st.parentElement === r && r.lastElementChild === st),
      bodyIsLastChild: document.body.matches('body:last-child'),
      bodyPadBottom: getComputedStyle(document.body).paddingBottom,
      respLock: rp.getAttribute('data-lw-scroll-lock'),
      respOvY: getComputedStyle(rp).overflowY,
      togLock: tp.getAttribute('data-lw-scroll-lock'),
      togOvY: getComputedStyle(tp).overflowY,
    }, '*');
  });
  window.addEventListener('load', () => LyraWidget.resize(document.documentElement.scrollHeight));
</script></body></html>"""

IMPORTANT_TAMPER_HTML = """<!doctype html><html><head><style>
  html, body { margin: 0; padding: 6px; font-family: sans-serif; }
  #id-imp { height: 64px; overflow: auto !important; border: 1px solid #888; margin-bottom: 6px; }
</style></head><body>
<div id="id-imp"></div>
<div id="inl-imp" style="height: 64px; overflow-y: scroll !important; color: rgb(12, 34, 56); border: 1px solid #888; margin-bottom: 6px"></div>
<div id="mut-inl" style="height: 64px; overflow-y: auto; border: 1px solid #888; margin-bottom: 6px"></div>
<div id="mut-vis" style="height: 64px; overflow-y: auto; border: 1px solid #888"></div>
<script>
  const rows = Array.from({ length: 20 }, (_, i) => '<div>Imp row ' + i + '</div>').join('');
  for (const id of ['id-imp', 'inl-imp', 'mut-inl', 'mut-vis']) document.getElementById(id).innerHTML = rows;
  const rectObj = (el) => {
    const b = el.getBoundingClientRect();
    return { x: b.left + b.width / 2, y: b.top + b.height / 2, w: b.width, h: b.height };
  };
  window.addEventListener('message', (ev) => {
    const d = ev.data;
    if (!d) return;
    if (d.type === 't406:cmd') {
      const st = document.querySelector('style[data-lw-preview-lock="1"]');
      if (d.action === 'removeStyle' && st) st.remove();
      if (d.action === 'clearStyle' && st) st.textContent = '';
      if (d.action === 'charDataStyle' && st && st.firstChild) st.firstChild.data = '';
      if (d.action === 'reparentStyle' && st) document.head.appendChild(st);
      if (d.action === 'mutInl') document.getElementById('mut-inl').style.setProperty('overflow-y', 'scroll', 'important');
      if (d.action === 'mutVis') document.getElementById('mut-vis').style.overflowY = 'visible';
      ev.source.postMessage({ type: 't406:snap', req: d.req, ok: true }, '*');
      return;
    }
    if (d.type !== 't406:probe') return;
    const r = document.documentElement;
    const st = document.querySelector('style[data-lw-preview-lock="1"]');
    const idImp = document.getElementById('id-imp');
    const inlImp = document.getElementById('inl-imp');
    const mutInl = document.getElementById('mut-inl');
    const mutVis = document.getElementById('mut-vis');
    const rcs = getComputedStyle(r);
    const idcs = getComputedStyle(idImp);
    ev.source.postMessage({
      type: 't406:snap', req: d.req,
      preview: r.dataset.preview || '',
      hasLockStyle: !!st,
      lockStyleIsLast: !!(st && st.parentElement === r && r.lastElementChild === st),
      styleTextIntact: !!(st && st.textContent.includes(':root[data-preview="1"]') && st.textContent.includes('overflow:hidden!important')),
      rootOvY: rcs.overflowY,
      idLock: idImp.getAttribute('data-lw-scroll-lock'),
      idHasStyle: idImp.hasAttribute('style'),
      idOvX: idcs.overflowX,
      idOvY: idcs.overflowY,
      idScrollTop: idImp.scrollTop,
      idRect: rectObj(idImp),
      inlLock: inlImp.getAttribute('data-lw-scroll-lock'),
      inlOvY: getComputedStyle(inlImp).overflowY,
      inlRawY: inlImp.style.getPropertyValue('overflow-y'),
      inlRawPriY: inlImp.style.getPropertyPriority('overflow-y'),
      inlColor: getComputedStyle(inlImp).color,
      mutInlLock: mutInl.getAttribute('data-lw-scroll-lock'),
      mutInlOvY: getComputedStyle(mutInl).overflowY,
      mutInlRawY: mutInl.style.getPropertyValue('overflow-y'),
      mutInlRawPriY: mutInl.style.getPropertyPriority('overflow-y'),
      mutVisLock: mutVis.getAttribute('data-lw-scroll-lock'),
      mutVisOvY: getComputedStyle(mutVis).overflowY,
      mutVisRawY: mutVis.style.getPropertyValue('overflow-y'),
      docScrollTop: document.scrollingElement ? document.scrollingElement.scrollTop : 0,
    }, '*');
  });
  window.addEventListener('load', () => LyraWidget.resize(document.documentElement.scrollHeight));
</script></body></html>"""


CSS_VAR_SHORTHAND_HTML = """<!doctype html><html><head><style>
  html, body { margin: 0; padding: 4px; font-family: sans-serif; font-size: 12px; }
  .grid { display: grid; grid-template-columns: 1fr 1fr; gap: 4px; }
  .box { height: 54px; min-width: 0; border: 1px solid #888; box-sizing: border-box; }
  .wide { width: 1200px; height: 24px; }
  .tall { height: 140px; }
</style></head><body><div class="grid">
<div id="var-norm" class="box" style="--behavior: auto; overflow: var(--behavior)"></div>
<div id="var-imp" class="box" style="--behavior: scroll; overflow: var(--behavior) !important"></div>
<div id="var-mut" class="box" style="--behavior: auto; --other: scroll; overflow: var(--behavior)"></div>
<div id="var-mut-vis" class="box" style="--behavior: auto; --vis: visible; overflow: var(--behavior)"></div>
<div id="px-norm" class="box" style="--behavior: scroll; overflow: var(--behavior)"><div class="wide">Wide norm 1200px</div></div>
<div id="px-imp" class="box" style="--behavior: scroll; overflow: var(--behavior) !important"><div class="wide">Wide imp 1200px</div></div>
<div id="py-norm" class="box" style="--behavior: scroll; overflow: var(--behavior)"><div class="tall">Tall norm 140px</div></div>
<div id="py-imp" class="box" style="--behavior: scroll; overflow: var(--behavior) !important"><div class="tall">Tall imp 140px</div></div>
</div><script>
  const rows = Array.from({ length: 12 }, (_, i) => '<div>Var row ' + i + '</div>').join('');
  for (const id of ['var-norm', 'var-imp', 'var-mut', 'var-mut-vis']) document.getElementById(id).innerHTML = rows;
  const rectObj = (el) => {
    const b = el.getBoundingClientRect();
    return { x: b.left + b.width / 2, y: b.top + b.height / 2, w: b.width, h: b.height };
  };
  const info = (id) => {
    const el = document.getElementById(id);
    const cs = getComputedStyle(el);
    return {
      lock: el.getAttribute('data-lw-scroll-lock'),
      ov: el.style.getPropertyValue('overflow'),
      ovPri: el.style.getPropertyPriority('overflow'),
      ovX: el.style.getPropertyValue('overflow-x'),
      ovXPri: el.style.getPropertyPriority('overflow-x'),
      ovY: el.style.getPropertyValue('overflow-y'),
      ovYPri: el.style.getPropertyPriority('overflow-y'),
      csX: cs.overflowX,
      csY: cs.overflowY,
      color: cs.color,
      scrollLeft: el.scrollLeft,
      scrollTop: el.scrollTop,
      rect: rectObj(el),
    };
  };
  const SINGLE_IDS = ['px-norm', 'px-imp', 'py-norm', 'py-imp'];
  window.addEventListener('message', (ev) => {
    const d = ev.data;
    if (!d) return;
    if (d.type === 't406:cmd') {
      if (d.action === 'mutAll') {
        document.getElementById('var-mut').style.overflow = 'var(--other)';
        document.getElementById('var-mut-vis').style.overflow = 'var(--vis)';
        document.getElementById('px-norm').style.overflowY = 'visible';
        document.getElementById('px-imp').style.overflowY = 'visible';
        document.getElementById('py-norm').style.overflowX = 'visible';
        document.getElementById('py-imp').style.overflowX = 'visible';
      }
      if (d.action === 'touchColor') {
        for (const id of SINGLE_IDS) document.getElementById(id).style.color = 'rgb(10, 20, 30)';
      }
      if (d.action === 'mutSecondAxis') {
        document.getElementById('px-norm').style.overflowX = 'visible';
        document.getElementById('px-imp').style.overflowX = 'visible';
        document.getElementById('py-norm').style.overflowY = 'visible';
        document.getElementById('py-imp').style.overflowY = 'visible';
      }
      ev.source.postMessage({ type: 't406:snap', req: d.req, ok: true }, '*');
      return;
    }
    if (d.type !== 't406:probe') return;
    ev.source.postMessage({
      type: 't406:snap', req: d.req,
      preview: document.documentElement.dataset.preview || '',
      docScrollTop: document.scrollingElement ? document.scrollingElement.scrollTop : 0,
      norm: info('var-norm'),
      imp: info('var-imp'),
      mut: info('var-mut'),
      mutVis: info('var-mut-vis'),
      pxNorm: info('px-norm'),
      pxImp: info('px-imp'),
      pyNorm: info('py-norm'),
      pyImp: info('py-imp'),
    }, '*');
  });
  window.addEventListener('load', () => LyraWidget.resize(document.documentElement.scrollHeight));
</script></body></html>"""


def _key(c, key, code, vk):
  c.send('Input.dispatchKeyEvent', {
    'type': 'rawKeyDown', 'key': key, 'code': code, 'windowsVirtualKeyCode': vk,
  })
  c.send('Input.dispatchKeyEvent', {
    'type': 'keyUp', 'key': key, 'code': code, 'windowsVirtualKeyCode': vk,
  })


def _tap(c, x, y):
  c.send('Input.dispatchTouchEvent', {'type': 'touchStart', 'touchPoints': [{'x': x, 'y': y, 'id': 1}]})
  c.send('Input.dispatchTouchEvent', {'type': 'touchEnd', 'touchPoints': []})


def _swipe_up(c, x, y0, y1, steps=8):
  c.send('Input.dispatchTouchEvent', {'type': 'touchStart', 'touchPoints': [{'x': x, 'y': y0, 'id': 1}]})
  for i in range(1, steps + 1):
    yi = y0 + (y1 - y0) * (i / steps)
    c.send('Input.dispatchTouchEvent', {'type': 'touchMove', 'touchPoints': [{'x': x, 'y': yi, 'id': 1}]})
    time.sleep(0.02)
  c.send('Input.dispatchTouchEvent', {'type': 'touchEnd', 'touchPoints': []})


def _wheel(c, x, y, dx=0, dy=220, steps=3):
  for _ in range(steps):
    c.send('Input.dispatchMouseEvent', {
      'type': 'mouseWheel', 'x': x, 'y': y, 'deltaX': dx, 'deltaY': dy,
    })
    time.sleep(0.03)


def _probe_frame(c, card_sel, timeout=5.0, msg_type='t406:probe', extra=None):
  ks = json.dumps(card_sel)
  c.eval("""(() => {
    if (window.__t406Installed) return true;
    window.__t406Installed = true;
    window.__t406Seq = 0;
    window.__t406Res = {};
    window.addEventListener('message', (ev) => {
      if (ev.data && ev.data.type === 't406:snap') window.__t406Res[ev.data.req] = ev.data;
    });
    return true;
  })()""")
  payload = dict(extra or {})
  payload['type'] = msg_type
  req = c.eval(f"""(() => {{
    const fr = document.querySelector({ks} + ' iframe');
    if (!fr || !fr.contentWindow) return null;
    const req = 'r' + (++window.__t406Seq);
    fr.contentWindow.postMessage(Object.assign({json.dumps(payload)}, {{ req }}), '*');
    return req;
  }})()""")
  if not req:
    raise AssertionError(f'missing iframe for {card_sel}')
  c.wait_for(f'!!window.__t406Res[{json.dumps(req)}]', timeout=timeout)
  return c.eval(f'window.__t406Res[{json.dumps(req)}]')


def _cmd_frame(c, card_sel, action, timeout=5.0):
  return _probe_frame(c, card_sel, timeout=timeout, msg_type='t406:cmd', extra={'action': action})


def _card_frame_point(c, card_sel, fx_off=None, fy_off=None):
  ks = json.dumps(card_sel)
  return c.eval(f"""(() => {{
    const fr = document.querySelector({ks} + ' iframe').getBoundingClientRect();
    return [fr.left + {json.dumps(fx_off) if fx_off is not None else 'fr.width / 2'},
            fr.top + {json.dumps(fy_off) if fy_off is not None else 'Math.min(60, fr.height / 2)'}];
  }})()""")


def _card_head_title_point(c, card_sel):
  ks = json.dumps(card_sel)
  return c.eval(f"""(() => {{
    const t = document.querySelector({ks} + ' .lw-head .lw-title').getBoundingClientRect();
    return [t.left + Math.min(24, t.width / 2), t.top + t.height / 2];
  }})()""")


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task406MobilePreviewScrollE2E(unittest.TestCase):
  def setUp(self):
    self.home = board.SeededBoard()
    self.addCleanup(self.home.close)
    self.home.seed()
    self.conv = self.home.task_conv

  def _send_widget(self, html, title, height_hint=240):
    return self.home.agents['dario'].call('POST', f'/api/v1/conversations/{self.conv}/widgets', {
      'html': html, 'mode': 'live', 'title': title, 'summary': f'Summary for {title}.',
      'height_hint': height_hint, 'public': {'n': 0},
    })['message']

  def _open_page(self, w=390, h=844, no_move_before=False, dpr=2):
    c = Chrome().open_page(w, h, mobile=True)
    self.addCleanup(c.close)
    c.send('Emulation.setDeviceMetricsOverride', {'width': w, 'height': h, 'deviceScaleFactor': dpr, 'mobile': True})
    c.send('Emulation.setTouchEmulationEnabled', {'enabled': True, 'maxTouchPoints': 5})
    c.send('Emulation.setEmulatedMedia', {'features': [
      {'name': 'prefers-color-scheme', 'value': 'light'},
      {'name': 'hover', 'value': 'none'},
      {'name': 'pointer', 'value': 'coarse'},
    ]})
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
    c.navigate(self.home.base + '/')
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

  def _assert_zero_inner_scroll(self, snap, ctx):
    self.assertEqual(snap['docScrollTop'], 0, (ctx, snap))
    self.assertEqual(snap['docScrollLeft'], 0, (ctx, snap))
    if 'innerYScrollTop' in snap:
      self.assertEqual(snap['innerYScrollTop'], 0, (ctx, snap))
      self.assertEqual(snap['innerXScrollLeft'], 0, (ctx, snap))
      self.assertEqual(snap['taScrollTop'], 0, (ctx, snap))
      self.assertEqual(snap['ceScrollTop'], 0, (ctx, snap))
      self.assertEqual(snap['dynYScrollTop'], 0, (ctx, snap))
      if snap['dyn2YScrollTop'] >= 0:
        self.assertEqual(snap['dyn2YScrollTop'], 0, (ctx, snap))

  def test_01_phone_preview_scroll_lock_native_and_safari_fallback(self):
    for i in range(6):
      self.home.agents['dario'].call('POST', f'/api/v1/conversations/{self.conv}/messages', {'body': f'Top filler {i}'})
    w_tall = self._send_widget(TALL_SCROLL_HTML, 'Tall Scroll Preview', height_hint=560)
    w_unc = self._send_widget(UNCAPPED_SCROLLER_HTML, 'Uncapped Scroller Preview', height_hint=260)
    for i in range(10):
      self.home.agents['dario'].call('POST', f'/api/v1/conversations/{self.conv}/messages', {'body': f'Bottom filler {i}'})

    st_unc = self.home.agents['dario'].call('GET', f'/api/v1/messages/{w_unc["id"]}/widget')
    self.home.agents['dario'].call('PATCH', f'/api/v1/messages/{w_unc["id"]}/widget', {
      'expected_rev': st_unc['rev'], 'public': {'n': 1, 'extra': True},
    })

    ct_sel, cu_sel = self._card(w_tall['id']), self._card(w_unc['id'])
    for no_mb in (False, True):
      with self.subTest(no_move_before=no_mb):
        c = self._open_page(390, 844, no_move_before=no_mb)
        c.wait_for(f'!!document.querySelector({json.dumps(ct_sel)}) && !!document.querySelector({json.dumps(cu_sel)})', timeout=10)
        c.eval(f'(document.querySelector(\'.lw-inline-anchor[data-widget-anchor="{w_tall["id"]}"]\') || document.querySelector({json.dumps(ct_sel)})).scrollIntoView({{block:"center"}}), true')
        self._wait_ready(c, w_tall['id'])
        c.eval(f'(document.querySelector(\'.lw-inline-anchor[data-widget-anchor="{w_unc["id"]}"]\') || document.querySelector({json.dumps(cu_sel)})).scrollIntoView({{block:"center"}}), true')
        self._wait_ready(c, w_unc['id'])
        time.sleep(0.35)

        for label, sel, mid in (('tall', ct_sel, w_tall['id']), ('uncapped', cu_sel, w_unc['id'])):
          c.eval(f'(document.querySelector(\'.lw-inline-anchor[data-widget-anchor="{mid}"]\') || document.querySelector({json.dumps(sel)})).scrollIntoView({{block:"center"}}), true')
          time.sleep(0.15)
          dom = c.eval(f"""(() => {{
            const card = document.querySelector({json.dumps(sel)});
            const fr = card.querySelector('.lw-frame');
            const sh = card.querySelector('.lw-preview-shield');
            const shCs = getComputedStyle(sh);
            const moreCs = getComputedStyle(card.querySelector('.lw-more'));
            const saCs = getComputedStyle(card.querySelector('.lw-showall'));
            const bodyCs = getComputedStyle(card.querySelector('.lw-body'));
            const headCs = getComputedStyle(card.querySelector('.lw-head'));
            const moreBtn = card.querySelector('.lw-tool[aria-label="More"]');
            return {{
              stageInline: card.classList.contains('is-stage-inline'),
              scrolling: fr.getAttribute('scrolling'),
              tabindex: fr.getAttribute('tabindex'),
              ariaHidden: fr.getAttribute('aria-hidden'),
              shDisplay: shCs.display,
              shZ: shCs.zIndex,
              shPe: shCs.pointerEvents,
              shTa: shCs.touchAction,
              moreZ: moreCs.zIndex,
              saTa: saCs.touchAction,
              bodyOv: bodyCs.overflow,
              headPe: headCs.pointerEvents,
              headTa: headCs.touchAction,
              moreBtnPe: moreBtn ? getComputedStyle(moreBtn).pointerEvents : null,
            }};
          }})()""")
          self.assertEqual(dom['stageInline'], no_mb, (label, dom))
          self.assertEqual((dom['scrolling'], dom['tabindex'], dom['ariaHidden']), ('no', '-1', 'true'), (label, dom))
          self.assertEqual((dom['shDisplay'], dom['shZ']), ('block', '1'), (label, dom))
          self.assertEqual(dom['shPe'], 'none' if no_mb else 'auto', (label, dom))
          self.assertIn('pan-y', dom['shTa'], (label, dom))
          self.assertIn('pinch-zoom', dom['shTa'], (label, dom))
          self.assertEqual(dom['moreZ'], '2', (label, dom))
          self.assertIn('pan-y', dom['saTa'], (label, dom))
          self.assertIn('pinch-zoom', dom['saTa'], (label, dom))
          self.assertEqual(dom['bodyOv'], 'hidden', (label, dom))
          if no_mb:
            self.assertEqual(dom['headPe'], 'none', (label, dom))
            self.assertIn('pan-y', dom['headTa'], (label, dom))
            self.assertIn('pinch-zoom', dom['headTa'], (label, dom))
            self.assertEqual(dom['moreBtnPe'], 'auto', (label, dom))

          snap = _probe_frame(c, sel)
          self.assertEqual(snap['preview'], '1', (label, no_mb, snap))
          self.assertTrue(snap['hasLockStyle'] and snap['lockStyleIsLast'], (label, no_mb, snap))
          self.assertEqual((snap['rootOvY'], snap['bodyOvY']), ('hidden', 'hidden'), (label, no_mb, snap))
          self.assertEqual((snap['rootPe'], snap['bodyPe']), ('none', 'none'), (label, no_mb, snap))
          self.assertIn('pan-y', snap['rootTa'], (label, no_mb, snap))
          if label == 'uncapped':
            self.assertEqual(snap['innerYLock'], '1', snap)
            self.assertEqual(snap['innerYOvY'], 'hidden', snap)
            self.assertEqual(snap['innerXLock'], '1', snap)
            self.assertEqual(snap['innerXOvX'], 'hidden', snap)
            self.assertEqual(snap['taLock'], '1', snap)
            self.assertEqual(snap['ceLock'], '1', snap)
            self.assertEqual(snap['dynYLock'], '1', snap)
            self.assertEqual(snap['dyn2YLock'], '1', snap)
            self.assertIsNone(snap['artLock'], snap)
            self.assertEqual(snap['artOvY'], 'visible', snap)

          # Vertical touch swipe over preview body scrolls #messages, never iframe/inner scrollers.
          fx, fy = _card_frame_point(c, sel)
          if label == 'uncapped' and snap['innerYRect']:
            fr_box = c.eval(f'(() => {{ const r = document.querySelector({json.dumps(sel)} + " iframe").getBoundingClientRect(); return [r.left, r.top]; }})()')
            fx = fr_box[0] + snap['innerYRect']['x']
            fy = fr_box[1] + snap['innerYRect']['y']
          t0 = c.eval('document.getElementById("messages").scrollTop')
          _swipe_up(c, fx, fy + 25, max(20, fy - 140))
          time.sleep(0.25)
          t1 = c.eval('document.getElementById("messages").scrollTop')
          self.assertGreater(t1, t0, f'swipe over {label} preview did not scroll #messages ({t0}->{t1}, no_mb={no_mb})')
          self._assert_zero_inner_scroll(_probe_frame(c, sel), f'{label}-swipe-no_mb={no_mb}')

          # Vertical wheel over preview body scrolls #messages, never iframe/inner scrollers.
          c.eval(f'(document.querySelector(\'.lw-inline-anchor[data-widget-anchor="{mid}"]\') || document.querySelector({json.dumps(sel)})).scrollIntoView({{block:"center"}}), true')
          time.sleep(0.1)
          fx, fy = _card_frame_point(c, sel)
          t0 = c.eval('document.getElementById("messages").scrollTop')
          _wheel(c, fx, fy, dy=200)
          time.sleep(0.2)
          t1 = c.eval('document.getElementById("messages").scrollTop')
          self.assertGreater(t1, t0, f'wheel over {label} preview did not scroll #messages ({t0}->{t1}, no_mb={no_mb})')
          self._assert_zero_inner_scroll(_probe_frame(c, sel), f'{label}-wheel-no_mb={no_mb}')

          # In fallback mode, swipe over non-button .lw-head title strip passes straight to #messages.
          if no_mb:
            c.eval(f'(document.querySelector(\'.lw-inline-anchor[data-widget-anchor="{mid}"]\') || document.querySelector({json.dumps(sel)})).scrollIntoView({{block:"center"}}), true')
            time.sleep(0.1)
            hx, hy = _card_head_title_point(c, sel)
            t0 = c.eval('document.getElementById("messages").scrollTop')
            _swipe_up(c, hx, hy, max(20, hy - 140))
            time.sleep(0.25)
            t1 = c.eval('document.getElementById("messages").scrollTop')
            self.assertGreater(t1, t0, f'head swipe did not scroll #messages ({t0}->{t1}, {label})')

        # Tap Show all on uncapped scroller widget -> Full View immediately restores internal scrolling (zero reload).
        c.eval(f'(document.querySelector(\'.lw-inline-anchor[data-widget-anchor="{w_unc["id"]}"]\') || document.querySelector({json.dumps(cu_sel)})).scrollIntoView({{block:"center"}}), true')
        time.sleep(0.15)
        c.eval(f'window.__savedWin = document.querySelector({json.dumps(cu_sel)} + " iframe").contentWindow; true')
        sa_pt = c.eval(f'(() => {{ const r = document.querySelector({json.dumps(cu_sel)} + " .lw-showall").getBoundingClientRect(); return [r.left + r.width / 2, r.top + r.height / 2]; }})()')
        _tap(c, sa_pt[0], sa_pt[1])
        c.wait_for(f'document.querySelector({json.dumps(cu_sel)}).classList.contains("is-expanded")', timeout=5)
        time.sleep(0.25)
        self.assertTrue(c.eval(f'document.querySelector({json.dumps(cu_sel)} + " iframe").contentWindow === window.__savedWin'))
        self.assertIsNone(c.eval(f'document.querySelector({json.dumps(cu_sel)} + " iframe").getAttribute("scrolling")'))
        full_snap = _probe_frame(c, cu_sel)
        self.assertEqual((full_snap['preview'], full_snap['lockCount'], full_snap['innerYOvY'], full_snap['innerXOvX']),
                         ('0', 0, 'auto', 'auto'), full_snap)
        fr_origin = c.eval(f'(() => {{ const r = document.querySelector({json.dumps(cu_sel)} + " iframe").getBoundingClientRect(); return [r.left, r.top]; }})()')
        _wheel(c, fr_origin[0] + full_snap['innerYRect']['x'], fr_origin[1] + full_snap['innerYRect']['y'], dy=160)
        _wheel(c, fr_origin[0] + full_snap['innerXRect']['x'], fr_origin[1] + full_snap['innerXRect']['y'], dx=220, dy=0)
        time.sleep(0.2)
        after_full = _probe_frame(c, cu_sel)
        self.assertGreater(after_full['innerYScrollTop'], 0, after_full)
        self.assertGreater(after_full['innerXScrollLeft'], 0, after_full)

        # Close Full View -> returns to inline preview and re-locks cleanly.
        c.eval(f'document.querySelector({json.dumps(cu_sel)} + " .lw-tool.close").click(), true')
        c.wait_for(f'!document.querySelector({json.dumps(cu_sel)}).classList.contains("is-expanded")', timeout=5)
        time.sleep(0.2)
        self.assertEqual(c.eval(f'document.querySelector({json.dumps(cu_sel)} + " iframe").getAttribute("scrolling")'), 'no')
        relock = _probe_frame(c, cu_sel)
        self.assertEqual((relock['preview'], relock['innerYLock'], relock['innerXLock']), ('1', '1', '1'), relock)
        self._assert_clean(c)
        c.close()

  def test_02_639_to_640_resize_restores_and_relocks_inline_scroll(self):
    for i in range(6):
      self.home.agents['dario'].call('POST', f'/api/v1/conversations/{self.conv}/messages', {'body': f'Resize filler {i}'})
    w_unc = self._send_widget(UNCAPPED_SCROLLER_HTML, 'Resize Scroller', height_hint=260)
    cu_sel = self._card(w_unc['id'])

    for no_mb in (False, True):
      with self.subTest(no_move_before=no_mb):
        # Use DPR 1 with mobile+touch+coarse emulation so Chromium's inline OOPIF viewport/wheel coords stay 1:1.
        c = self._open_page(390, 844, no_move_before=no_mb, dpr=1)
        c.wait_for(f'!!document.querySelector({json.dumps(cu_sel)})', timeout=10)
        self._wait_ready(c, w_unc['id'])
        time.sleep(0.25)
        c.eval(f'window.__savedWin = document.querySelector({json.dumps(cu_sel)} + " iframe").contentWindow; true')
        self.assertEqual(c.eval(f'document.querySelector({json.dumps(cu_sel)} + " iframe").getAttribute("scrolling")'), 'no')
        s0 = _probe_frame(c, cu_sel)
        self.assertEqual((s0['preview'], s0['innerYLock']), ('1', '1'), s0)

        # Widen 390 -> 640: restores inline scrolling without reload.
        c.send('Emulation.setDeviceMetricsOverride', {'width': 640, 'height': 844, 'deviceScaleFactor': 1, 'mobile': True})
        c.eval('window.dispatchEvent(new Event("resize")), true')
        c.wait_for(f'!document.querySelector({json.dumps(cu_sel)}).classList.contains("is-phone-preview")', timeout=5)
        time.sleep(0.25)
        self.assertTrue(c.eval(f'document.querySelector({json.dumps(cu_sel)} + " iframe").contentWindow === window.__savedWin'))
        self.assertIsNone(c.eval(f'document.querySelector({json.dumps(cu_sel)} + " iframe").getAttribute("scrolling")'))
        self.assertEqual(c.eval(f'getComputedStyle(document.querySelector({json.dumps(cu_sel)} + " .lw-preview-shield")).display'), 'none')
        s640 = _probe_frame(c, cu_sel)
        self.assertEqual((s640['preview'], s640['lockCount'], s640['innerYOvY']), ('0', 0, 'auto'), s640)
        c.eval(f'document.querySelector({json.dumps(cu_sel)}).scrollIntoView({{block:"center"}}), true')
        time.sleep(0.1)
        fr_origin = c.eval(f'(() => {{ const r = document.querySelector({json.dumps(cu_sel)} + " iframe").getBoundingClientRect(); return [r.left, r.top]; }})()')
        _wheel(c, fr_origin[0] + s640['innerYRect']['x'], fr_origin[1] + s640['innerYRect']['y'], dy=160)
        time.sleep(0.2)
        s640_after = _probe_frame(c, cu_sel)
        self.assertGreater(s640_after['innerYScrollTop'], 0, s640_after)
        y_at_640 = s640_after['innerYScrollTop']

        # Narrow 640 -> 639: re-locks cleanly and blocks further inner scrolling.
        c.send('Emulation.setDeviceMetricsOverride', {'width': 639, 'height': 844, 'deviceScaleFactor': 1, 'mobile': True})
        c.eval('window.dispatchEvent(new Event("resize")), true')
        c.wait_for(f'document.querySelector({json.dumps(cu_sel)}).classList.contains("is-phone-preview")', timeout=5)
        time.sleep(0.25)
        self.assertEqual(c.eval(f'document.querySelector({json.dumps(cu_sel)} + " iframe").getAttribute("scrolling")'), 'no')
        self.assertEqual(c.eval(f'getComputedStyle(document.querySelector({json.dumps(cu_sel)} + " .lw-preview-shield")).display'), 'block')
        s639 = _probe_frame(c, cu_sel)
        self.assertEqual((s639['preview'], s639['innerYLock'], s639['innerYOvY']), ('1', '1', 'hidden'), s639)
        fr_origin = c.eval(f'(() => {{ const r = document.querySelector({json.dumps(cu_sel)} + " iframe").getBoundingClientRect(); return [r.left, r.top]; }})()')
        _wheel(c, fr_origin[0] + s639['innerYRect']['x'], fr_origin[1] + s639['innerYRect']['y'], dy=160)
        time.sleep(0.2)
        s639_after = _probe_frame(c, cu_sel)
        self.assertEqual(s639_after['innerYScrollTop'], y_at_640, (y_at_640, s639_after))
        self._assert_clean(c)
        c.close()

  def test_04_responsive_and_class_toggle_release_stale_locks(self):
    w_resp = self._send_widget(RESPONSIVE_HTML, 'Responsive Lock Release', height_hint=240)
    sel = self._card(w_resp['id'])
    ks = json.dumps(sel)

    # A. 390 -> 639 -> 390 responsive media query & class toggle release stale locks (DPR 1).
    c = self._open_page(390, 844, no_move_before=False, dpr=1)
    c.wait_for(f'!!document.querySelector({ks})', timeout=10)
    self._wait_ready(c, w_resp['id'])
    time.sleep(0.25)

    s390 = _probe_frame(c, sel)
    self.assertEqual((s390['preview'], s390['respLock'], s390['respOvY'], s390['togLock'], s390['togOvY']),
                     ('1', '1', 'hidden', '1', 'hidden'), s390)

    c.send('Emulation.setDeviceMetricsOverride', {'width': 639, 'height': 844, 'deviceScaleFactor': 1, 'mobile': True})
    c.eval('window.dispatchEvent(new Event("resize")), true')
    time.sleep(0.25)
    s639 = _probe_frame(c, sel)
    self.assertEqual((s639['preview'], s639['respLock'], s639['respOvY'], s639['togLock']),
                     ('1', None, 'visible', '1'), s639)

    c.send('Emulation.setDeviceMetricsOverride', {'width': 390, 'height': 844, 'deviceScaleFactor': 1, 'mobile': True})
    c.eval('window.dispatchEvent(new Event("resize")), true')
    time.sleep(0.25)
    s390_b = _probe_frame(c, sel)
    self.assertEqual((s390_b['preview'], s390_b['respLock'], s390_b['respOvY']), ('1', '1', 'hidden'), s390_b)

    _cmd_frame(c, sel, 'togOff')
    time.sleep(0.2)
    s_off = _probe_frame(c, sel)
    self.assertEqual((s_off['togLock'], s_off['togOvY']), (None, 'visible'), s_off)

    _cmd_frame(c, sel, 'togOn')
    time.sleep(0.2)
    s_on = _probe_frame(c, sel)
    self.assertEqual((s_on['togLock'], s_on['togOvY']), ('1', 'hidden'), s_on)
    self._assert_clean(c)
    c.close()

    # B. 640 -> 639 -> 640 detaches <style data-lw-preview-lock="1"> and restores body:last-child layout.
    c2 = self._open_page(640, 844, no_move_before=False, dpr=1)
    c2.wait_for(f'!!document.querySelector({ks})', timeout=10)
    self._wait_ready(c2, w_resp['id'])
    time.sleep(0.25)
    fresh640 = _probe_frame(c2, sel)
    self.assertEqual((fresh640['preview'], fresh640['hasLockStyle'], fresh640['bodyIsLastChild'], fresh640['bodyPadBottom']),
                     ('0', False, True, '18px'), fresh640)

    c2.send('Emulation.setDeviceMetricsOverride', {'width': 639, 'height': 844, 'deviceScaleFactor': 1, 'mobile': True})
    c2.eval('window.dispatchEvent(new Event("resize")), true')
    c2.wait_for(f'document.querySelector({ks}).classList.contains("is-phone-preview")', timeout=5)
    time.sleep(0.25)
    at639 = _probe_frame(c2, sel)
    self.assertEqual((at639['preview'], at639['hasLockStyle'], at639['lockStyleIsLast']), ('1', True, True), at639)

    c2.send('Emulation.setDeviceMetricsOverride', {'width': 640, 'height': 844, 'deviceScaleFactor': 1, 'mobile': True})
    c2.eval('window.dispatchEvent(new Event("resize")), true')
    c2.wait_for(f'!document.querySelector({ks}).classList.contains("is-phone-preview")', timeout=5)
    time.sleep(0.25)
    back640 = _probe_frame(c2, sel)
    self.assertEqual((back640['preview'], back640['hasLockStyle'], back640['bodyIsLastChild'], back640['bodyPadBottom']),
                     ('0', False, True, '18px'), back640)
    self._assert_clean(c2)
    c2.close()

  def test_05_author_important_inline_preservation_and_style_tamper_recovery(self):
    for i in range(6):
      self.home.agents['dario'].call('POST', f'/api/v1/conversations/{self.conv}/messages', {'body': f'Imp top {i}'})
    w_imp = self._send_widget(IMPORTANT_TAMPER_HTML, 'Important Override Lock', height_hint=290)
    for i in range(10):
      self.home.agents['dario'].call('POST', f'/api/v1/conversations/{self.conv}/messages', {'body': f'Imp bot {i}'})
    sel = self._card(w_imp['id'])
    ks = json.dumps(sel)

    c = self._open_page(390, 844, no_move_before=False, dpr=1)
    c.wait_for(f'!!document.querySelector({ks})', timeout=10)
    c.eval(f'document.querySelector({ks}).scrollIntoView({{block:"center"}}), true')
    self._wait_ready(c, w_imp['id'])
    time.sleep(0.25)
    c.eval(f'document.querySelector({ks}).scrollIntoView({{block:"center"}}), true')
    time.sleep(0.15)
    c.eval(f'window.__savedImpWin = document.querySelector({ks} + " iframe").contentWindow; true')

    s0 = _probe_frame(c, sel)
    self.assertEqual((s0['preview'], s0['idLock'], s0['idOvX'], s0['idOvY']), ('1', '1', 'hidden', 'hidden'), s0)
    self.assertEqual((s0['inlLock'], s0['inlOvY'], s0['inlColor']), ('1', 'hidden', 'rgb(12, 34, 56)'), s0)

    fr_origin = c.eval(f'(() => {{ const r = document.querySelector({ks} + " iframe").getBoundingClientRect(); return [r.left, r.top]; }})()')
    px, py = fr_origin[0] + s0['idRect']['x'], fr_origin[1] + s0['idRect']['y']
    t0 = c.eval('document.getElementById("messages").scrollTop')
    _swipe_up(c, px, py + 20, max(20, py - 120))
    time.sleep(0.2)
    self.assertGreater(c.eval('document.getElementById("messages").scrollTop'), t0)
    c.eval(f'document.querySelector({ks}).scrollIntoView({{block:"center"}}), true')
    time.sleep(0.1)
    fr_origin = c.eval(f'(() => {{ const r = document.querySelector({ks} + " iframe").getBoundingClientRect(); return [r.left, r.top]; }})()')
    t0 = c.eval('document.getElementById("messages").scrollTop')
    _wheel(c, fr_origin[0] + s0['idRect']['x'], fr_origin[1] + s0['idRect']['y'], dy=200)
    time.sleep(0.2)
    self.assertGreater(c.eval('document.getElementById("messages").scrollTop'), t0)
    s_after_scroll = _probe_frame(c, sel)
    self.assertEqual((s_after_scroll['docScrollTop'], s_after_scroll['idScrollTop']), (0, 0), s_after_scroll)

    # Tamper recovery: remove, clear textContent, clear text node data, reparent into <head>.
    for action in ('removeStyle', 'clearStyle', 'charDataStyle', 'reparentStyle'):
      _cmd_frame(c, sel, action)
      time.sleep(0.2)
      sr = _probe_frame(c, sel)
      self.assertTrue(sr['hasLockStyle'] and sr['lockStyleIsLast'] and sr['styleTextIntact'], (action, sr))
      self.assertEqual(sr['rootOvY'], 'hidden', (action, sr))

    # In-preview author inline mutations (scroll back onscreen so rAF runs on the frame).
    c.eval(f'document.querySelector({ks}).scrollIntoView({{block:"center"}}), true')
    time.sleep(0.15)
    _cmd_frame(c, sel, 'mutInl')
    _cmd_frame(c, sel, 'mutVis')
    time.sleep(0.2)
    sm = _probe_frame(c, sel)
    self.assertEqual((sm['mutInlLock'], sm['mutInlOvY']), ('1', 'hidden'), sm)
    self.assertEqual((sm['mutVisLock'], sm['mutVisOvY'], sm['mutVisRawY']), (None, 'visible', 'visible'), sm)

    # Exit via Show all -> Full View (zero reload): verbatim restore + author mutations preserved + real scroll works.
    c.eval(f'document.querySelector({ks} + " .lw-showall").click(), true')
    c.wait_for(f'document.querySelector({ks}).classList.contains("is-expanded")', timeout=5)
    time.sleep(0.25)
    self.assertTrue(c.eval(f'document.querySelector({ks} + " iframe").contentWindow === window.__savedImpWin'))
    sf = _probe_frame(c, sel)
    self.assertEqual((sf['preview'], sf['hasLockStyle'], sf['idLock'], sf['idHasStyle'], sf['idOvY']),
                     ('0', False, None, False, 'auto'), sf)
    self.assertEqual((sf['inlLock'], sf['inlRawY'], sf['inlRawPriY'], sf['inlColor']),
                     (None, 'scroll', 'important', 'rgb(12, 34, 56)'), sf)
    self.assertEqual((sf['mutInlLock'], sf['mutInlRawY'], sf['mutInlRawPriY']),
                     (None, 'scroll', 'important'), sf)
    self.assertEqual((sf['mutVisLock'], sf['mutVisRawY']), (None, 'visible'), sf)

    fr_origin = c.eval(f'(() => {{ const r = document.querySelector({ks} + " iframe").getBoundingClientRect(); return [r.left, r.top]; }})()')
    _wheel(c, fr_origin[0] + sf['idRect']['x'], fr_origin[1] + sf['idRect']['y'], dy=160)
    time.sleep(0.2)
    self.assertGreater(_probe_frame(c, sel)['idScrollTop'], 0)
    self._assert_clean(c)
    c.close()

  def test_06_more_button_4_corners_dpr2_and_top_edge_swipe(self):
    for i in range(6):
      self.home.agents['dario'].call('POST', f'/api/v1/conversations/{self.conv}/messages', {'body': f'Corner top {i}'})
    w_tall = self._send_widget(TALL_SCROLL_HTML, 'Corner Tall', height_hint=560)
    w_unc = self._send_widget(UNCAPPED_SCROLLER_HTML, 'Corner Uncapped', height_hint=260)
    for i in range(10):
      self.home.agents['dario'].call('POST', f'/api/v1/conversations/{self.conv}/messages', {'body': f'Corner bot {i}'})

    for width in (320, 390, 639):
      with self.subTest(width=width):
        c = self._open_page(width, 844, no_move_before=False, dpr=2)
        cards = (('tall', w_tall), ('uncapped', w_unc))
        for _, msg in cards:
          ks = json.dumps(self._card(msg['id']))
          c.wait_for(f'!!document.querySelector({ks})', timeout=10)
          c.eval(f'document.querySelector({ks}).scrollIntoView({{block:"center"}}), true')
          self._wait_ready(c, msg['id'])
        time.sleep(0.3)

        def _settle_and_pos(ks):
          c.eval(f"""(() => {{
            const m = document.getElementById('messages'), card = document.querySelector({ks});
            const mr = m.getBoundingClientRect(), cr = card.getBoundingClientRect();
            m.scrollTop += (cr.top - mr.top - 90);
            return true;
          }})()""")
          prev = None
          for _ in range(15):
            time.sleep(0.12)
            cur = c.eval(f'[document.getElementById("messages").scrollTop, Math.round(document.querySelector({ks} + \' .lw-tool[aria-label="More"]\').getBoundingClientRect().top * 10)]')
            if prev == cur:
              return cur
            prev = cur
          return prev

        for label, msg in cards:
          sel = self._card(msg['id'])
          ks = json.dumps(sel)
          _settle_and_pos(ks)
          pad_b = c.eval(f'getComputedStyle(document.querySelector({ks} + " .lw-head.has-phone-menu")).paddingBottom')
          self.assertEqual(pad_b, '7px', (width, label, pad_b))
          cx, cy = c.eval(f"""(() => {{
            const b = document.querySelector({ks} + ' .lw-tool[aria-label="More"]').getBoundingClientRect();
            return [b.left + b.width / 2, b.top + b.height / 2];
          }})()""")
          for dx, dy in ((0, 0), (-21.5, -21.5), (21.5, -21.5), (-21.5, 21.5), (21.5, 21.5)):
            _tap(c, cx + dx, cy + dy)
            c.wait_for(f'document.querySelector({ks} + \' .lw-tool[aria-label="More"]\').getAttribute("aria-expanded") === "true"', timeout=3)
            self.assertTrue(c.eval('!!document.querySelector(".lw-menu")'), (width, label, dx, dy))
            _key(c, 'Escape', 'Escape', 27)
            c.wait_for(f'document.querySelector({ks} + \' .lw-tool[aria-label="More"]\').getAttribute("aria-expanded") === "false"', timeout=3)
          # Clear focus so the pre-existing app.css :focus-within message tools bar on the upper card
          # does not collapse mid-tap and shift the lower card upward between pointerdown and click.
          c.eval('document.activeElement && document.activeElement.blur && document.activeElement.blur(); true')

        for label, msg in cards:
          sel = self._card(msg['id'])
          ks = json.dumps(sel)
          _settle_and_pos(ks)
          sh_pt = c.eval(f"""(() => {{
            const s = document.querySelector({ks} + ' .lw-preview-shield').getBoundingClientRect();
            return [s.left + s.width / 2, s.top + 6];
          }})()""")
          t0 = c.eval('document.getElementById("messages").scrollTop')
          c.send('Input.dispatchTouchEvent', {'type': 'touchStart', 'touchPoints': [{'x': sh_pt[0], 'y': sh_pt[1], 'id': 1}]})
          y1 = max(20, sh_pt[1] - 120)
          for i in range(1, 9):
            yi = sh_pt[1] + (y1 - sh_pt[1]) * (i / 8)
            c.send('Input.dispatchTouchEvent', {'type': 'touchMove', 'touchPoints': [{'x': sh_pt[0], 'y': yi, 'id': 1}]})
            time.sleep(0.02)
          time.sleep(0.08)
          c.send('Input.dispatchTouchEvent', {'type': 'touchEnd', 'touchPoints': []})
          same = 0
          prev_t = None
          for _ in range(15):
            time.sleep(0.15)
            cur_t = c.eval('document.getElementById("messages").scrollTop')
            if prev_t == cur_t:
              same += 1
              if same >= 3:
                break
            else:
              same = 0
              prev_t = cur_t
          t1 = c.eval('document.getElementById("messages").scrollTop')
          self.assertGreater(t1, t0, (width, label, t0, t1))
          self.assertEqual(_probe_frame(c, sel)['docScrollTop'], 0, (width, label))
        self._assert_clean(c)
        c.close()

  def test_07_inline_css_var_shorthand_restore_and_mutation(self):
    for i in range(6):
      self.home.agents['dario'].call('POST', f'/api/v1/conversations/{self.conv}/messages', {'body': f'Var top {i}'})
    w_var = self._send_widget(CSS_VAR_SHORTHAND_HTML, 'CSS Var Shorthand', height_hint=240)
    for i in range(10):
      self.home.agents['dario'].call('POST', f'/api/v1/conversations/{self.conv}/messages', {'body': f'Var bot {i}'})
    sel = self._card(w_var['id'])
    ks = json.dumps(sel)
    scroll_var = f'(document.querySelector(\'.lw-inline-anchor[data-widget-anchor="{w_var["id"]}"]\') || document.querySelector({ks})).scrollIntoView({{block:"center"}}), true'
    single_keys = ('pxNorm', 'pxImp', 'pyNorm', 'pyImp')

    def _sig(item):
      return (item['csX'], item['csY'], item['ovX'], item['ovXPri'], item['ovY'], item['ovYPri'], item['color'])

    def _wheel_box(page, item_rect, dx=0, dy=0):
      fo = page.eval(f'(() => {{ const r = document.querySelector({ks} + " iframe").getBoundingClientRect(); return [r.left, r.top]; }})()')
      _wheel(page, fo[0] + item_rect['x'], fo[1] + item_rect['y'], dx=dx, dy=dy, steps=1)

    # Fresh 640px control baseline for single-axis pending-substitution parity.
    ctrl = self._open_page(640, 844, no_move_before=False, dpr=1)
    ctrl.wait_for(f'!!document.querySelector({ks})', timeout=10)
    ctrl.eval(scroll_var)
    self._wait_ready(ctrl, w_var['id'])
    time.sleep(0.25)
    _cmd_frame(ctrl, sel, 'mutAll')
    _cmd_frame(ctrl, sel, 'touchColor')
    time.sleep(0.2)
    ctrl_snap = _probe_frame(ctrl, sel)
    self.assertEqual(ctrl_snap['preview'], '0', ctrl_snap)
    ctrl.eval(scroll_var)
    time.sleep(0.1)
    for k in ('pxNorm', 'pxImp'):
      _wheel_box(ctrl, ctrl_snap[k]['rect'], dx=160, dy=0)
    for k in ('pyNorm', 'pyImp'):
      _wheel_box(ctrl, ctrl_snap[k]['rect'], dx=0, dy=60)
    time.sleep(0.2)
    ctrl_after = _probe_frame(ctrl, sel)
    for k in ('pxNorm', 'pxImp'):
      self.assertGreater(ctrl_after[k]['scrollLeft'], 0, (k, ctrl_after[k]))
    for k in ('pyNorm', 'pyImp'):
      self.assertGreater(ctrl_after[k]['scrollTop'], 0, (k, ctrl_after[k]))
    _cmd_frame(ctrl, sel, 'mutSecondAxis')
    time.sleep(0.15)
    ctrl_both = _probe_frame(ctrl, sel)
    for k in single_keys:
      self.assertEqual((ctrl_both[k]['csX'], ctrl_both[k]['csY']), ('visible', 'visible'), (k, ctrl_both[k]))
    ctrl.close()

    # All 8 combinations: 2 axes (normal & !important) x 2 exits (showall, widen640) x 2 DOM modes (native, no_move_before).
    for no_mb in (False, True):
      for exit_mode in ('showall', 'widen640'):
        with self.subTest(no_move_before=no_mb, exit_mode=exit_mode):
          c = self._open_page(390, 844, no_move_before=no_mb, dpr=1)
          c.wait_for(f'!!document.querySelector({ks})', timeout=10)
          c.eval(scroll_var)
          self._wait_ready(c, w_var['id'])
          time.sleep(0.25)
          c.eval(scroll_var)
          time.sleep(0.15)
          c.eval(f'window.__savedVarWin = document.querySelector({ks} + " iframe").contentWindow; true')

          s0 = _probe_frame(c, sel)
          self.assertEqual(s0['preview'], '1', s0)
          for k in ('norm', 'imp') + single_keys:
            self.assertEqual((s0[k]['lock'], s0[k]['csX'], s0[k]['csY']), ('1', 'hidden', 'hidden'), (k, s0[k]))

          # Swipe + wheel over preview body scroll #messages, keeping iframe & inner boxes at 0.
          fr_origin = c.eval(f'(() => {{ const r = document.querySelector({ks} + " iframe").getBoundingClientRect(); return [r.left, r.top]; }})()')
          px, py = fr_origin[0] + s0['norm']['rect']['x'], fr_origin[1] + s0['norm']['rect']['y']
          t0 = c.eval('document.getElementById("messages").scrollTop')
          _swipe_up(c, px, py + 16, max(20, py - 120))
          time.sleep(0.25)
          self.assertGreater(c.eval('document.getElementById("messages").scrollTop'), t0)
          c.eval(scroll_var)
          time.sleep(0.1)
          fr_origin = c.eval(f'(() => {{ const r = document.querySelector({ks} + " iframe").getBoundingClientRect(); return [r.left, r.top]; }})()')
          t0 = c.eval('document.getElementById("messages").scrollTop')
          _wheel(c, fr_origin[0] + s0['norm']['rect']['x'], fr_origin[1] + s0['norm']['rect']['y'], dy=200)
          time.sleep(0.2)
          self.assertGreater(c.eval('document.getElementById("messages").scrollTop'), t0)
          sa = _probe_frame(c, sel)
          self.assertEqual((sa['docScrollTop'], sa['norm']['scrollTop'], sa['pxNorm']['scrollLeft'], sa['pyNorm']['scrollTop']),
                           (0, 0, 0, 0), sa)

          # Mutate var(--other), var(--vis), and single axes (leaving orthogonal axis pending!).
          c.eval(scroll_var)
          time.sleep(0.15)
          _cmd_frame(c, sel, 'mutAll')
          time.sleep(0.25)
          sm = _probe_frame(c, sel)
          self.assertEqual((sm['mut']['lock'], sm['mut']['csY']), ('1', 'hidden'), sm['mut'])
          self.assertEqual((sm['mutVis']['lock'], sm['mutVis']['csY'], sm['mutVis']['ov']), (None, 'visible', 'var(--vis)'), sm['mutVis'])
          for k in single_keys:
            self.assertEqual((sm[k]['lock'], sm[k]['csX'], sm[k]['csY']), ('1', 'hidden', 'hidden'), (k, sm[k]))

          # Trigger repeated reconciles during preview: unrelated style.color edit + viewport resize 390 -> 420 -> 390.
          _cmd_frame(c, sel, 'touchColor')
          c.send('Emulation.setDeviceMetricsOverride', {'width': 420, 'height': 844, 'deviceScaleFactor': 1, 'mobile': True})
          c.eval('window.dispatchEvent(new Event("resize")), true')
          time.sleep(0.2)
          c.send('Emulation.setDeviceMetricsOverride', {'width': 390, 'height': 844, 'deviceScaleFactor': 1, 'mobile': True})
          c.eval('window.dispatchEvent(new Event("resize")), true')
          time.sleep(0.25)
          sr = _probe_frame(c, sel)
          for k in single_keys:
            self.assertEqual((sr[k]['lock'], sr[k]['csX'], sr[k]['csY'], sr[k]['color']),
                             ('1', 'hidden', 'hidden', 'rgb(10, 20, 30)'), (k, sr[k]))

          # Exit preview (zero iframe reload) and verify verbatim parity with fresh 640px control + orthogonal wheel scroll.
          if exit_mode == 'showall':
            c.eval(f'document.querySelector({ks} + " .lw-showall").click(), true')
            c.wait_for(f'document.querySelector({ks}).classList.contains("is-expanded")', timeout=5)
          else:
            c.send('Emulation.setDeviceMetricsOverride', {'width': 640, 'height': 844, 'deviceScaleFactor': 1, 'mobile': True})
            c.eval('window.dispatchEvent(new Event("resize")), true')
            c.wait_for(f'!document.querySelector({ks}).classList.contains("is-phone-preview")', timeout=5)
          time.sleep(0.25)
          self.assertTrue(c.eval(f'document.querySelector({ks} + " iframe").contentWindow === window.__savedVarWin'))
          sx = _probe_frame(c, sel)
          self.assertEqual(sx['preview'], '0', sx)
          self.assertEqual((sx['norm']['lock'], sx['norm']['ov'], sx['norm']['ovPri'], sx['norm']['csY']),
                           (None, 'var(--behavior)', '', 'auto'), sx['norm'])
          self.assertEqual((sx['imp']['lock'], sx['imp']['ov'], sx['imp']['ovPri'], sx['imp']['csY']),
                           (None, 'var(--behavior)', 'important', 'scroll'), sx['imp'])
          self.assertEqual((sx['mut']['lock'], sx['mut']['ov'], sx['mut']['ovPri'], sx['mut']['csY']),
                           (None, 'var(--other)', '', 'scroll'), sx['mut'])
          self.assertEqual((sx['mutVis']['lock'], sx['mutVis']['ov'], sx['mutVis']['csY']),
                           (None, 'var(--vis)', 'visible'), sx['mutVis'])
          for k in single_keys:
            self.assertIsNone(sx[k]['lock'], (k, sx[k]))
            self.assertEqual(_sig(sx[k]), _sig(ctrl_snap[k]), (no_mb, exit_mode, k, sx[k], ctrl_snap[k]))

          if exit_mode == 'widen640':
            c.eval(scroll_var)
            time.sleep(0.15)
          _wheel_box(c, sx['norm']['rect'], dx=0, dy=60)
          _wheel_box(c, sx['imp']['rect'], dx=0, dy=60)
          for k in ('pxNorm', 'pxImp'):
            _wheel_box(c, sx[k]['rect'], dx=160, dy=0)
          for k in ('pyNorm', 'pyImp'):
            _wheel_box(c, sx[k]['rect'], dx=0, dy=60)
          time.sleep(0.2)
          sx_after = _probe_frame(c, sel)
          self.assertGreater(sx_after['norm']['scrollTop'], 0, sx_after['norm'])
          self.assertGreater(sx_after['imp']['scrollTop'], 0, sx_after['imp'])
          for k in ('pxNorm', 'pxImp'):
            self.assertGreater(sx_after[k]['scrollLeft'], 0, (k, sx_after[k]))
          for k in ('pyNorm', 'pyImp'):
            self.assertGreater(sx_after[k]['scrollTop'], 0, (k, sx_after[k]))

          # Re-enter preview and verify follow-up edit to the second axis releases cleanly.
          if exit_mode == 'showall':
            c.eval(f'document.querySelector({ks} + " .lw-tool.close").click(), true')
            c.wait_for(f'!document.querySelector({ks}).classList.contains("is-expanded")', timeout=5)
          else:
            c.send('Emulation.setDeviceMetricsOverride', {'width': 639, 'height': 844, 'deviceScaleFactor': 1, 'mobile': True})
            c.eval('window.dispatchEvent(new Event("resize")), true')
            c.wait_for(f'document.querySelector({ks}).classList.contains("is-phone-preview")', timeout=5)
          time.sleep(0.25)
          s_re = _probe_frame(c, sel)
          for k in single_keys:
            self.assertEqual((s_re[k]['lock'], s_re[k]['csX'], s_re[k]['csY']), ('1', 'hidden', 'hidden'), (k, s_re[k]))
          c.eval(scroll_var)
          time.sleep(0.1)
          _cmd_frame(c, sel, 'mutSecondAxis')
          time.sleep(0.25)
          s_rel = _probe_frame(c, sel)
          for k in single_keys:
            self.assertEqual((s_rel[k]['lock'], s_rel[k]['csX'], s_rel[k]['csY']), (None, 'visible', 'visible'), (k, s_rel[k]))
          self._assert_clean(c)
          c.close()


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task406JoinedOrgPreviewScrollE2E(unittest.TestCase):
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

  def test_03_joined_org_ext_thread_scroll_preview_lock(self):
    o = self.orgs('t406ext')
    home, partner, org_id = o['home'], o['partner'], o['partner_org']
    _, dm_res = partner['e_agent'].call('POST', '/api/v1/messages', {
      'to': partner['guest_pid'], 'body': '\n'.join(f'Partner top filler line {i}' for i in range(45)),
    })
    cid = dm_res['message']['conversation_id']
    _, w_res = partner['e_agent'].call('POST', f'/api/v1/conversations/{cid}/widgets', {
      'html': UNCAPPED_SCROLLER_HTML, 'mode': 'live', 'title': 'Partner Scroller',
      'summary': 'Synthetic partner scroller widget.', 'height_hint': 260, 'public': {'n': 0},
    })
    mid = w_res['message']['id']
    partner['e_agent'].call('POST', f'/api/v1/conversations/{cid}/messages', {
      'body': '\n'.join(f'Partner bottom filler line {i}' for i in range(45)),
    })

    c = Chrome(ignore_cert_errors=True).open_page(390, 844, mobile=True)
    self.addCleanup(c.close)
    c.send('Emulation.setDeviceMetricsOverride', {'width': 390, 'height': 844, 'deviceScaleFactor': 2, 'mobile': True})
    c.send('Emulation.setTouchEmulationEnabled', {'enabled': True, 'maxTouchPoints': 5})
    c.send('Emulation.setEmulatedMedia', {'features': [
      {'name': 'prefers-color-scheme', 'value': 'light'},
      {'name': 'hover', 'value': 'none'},
      {'name': 'pointer', 'value': 'coarse'},
    ]})
    self._login_chrome_owner(c, home['base'])
    self.open_thread(c, org_id, cid, tab='dm')
    card_sel = f'#ext-thread-view .lw-card[data-widget-mid="{int(mid)}"]'
    c.wait_for(f'document.querySelector({json.dumps(card_sel)})?.dataset.state === "trust"', timeout=12)
    # Trust card must NOT be blocked by .lw-preview-shield before clicking Run widget.
    self.assertEqual(c.eval(f'getComputedStyle(document.querySelector({json.dumps(card_sel)} + " .lw-preview-shield")).display'), 'none')
    self.board_click(c, f'{card_sel} .lw-run')
    c.wait_for(f'document.querySelector({json.dumps(card_sel)})?.dataset.state === "ready"', timeout=12)
    time.sleep(0.3)

    c.eval(f'document.querySelector({json.dumps(card_sel)}).scrollIntoView({{block:"center"}}), true')
    time.sleep(0.15)
    self.assertEqual(c.eval(f'document.querySelector({json.dumps(card_sel)} + " iframe").getAttribute("scrolling")'), 'no')
    self.assertEqual(c.eval(f'getComputedStyle(document.querySelector({json.dumps(card_sel)} + " .lw-preview-shield")).display'), 'block')
    snap = _probe_frame(c, card_sel)
    self.assertEqual((snap['preview'], snap['innerYLock'], snap['innerYOvY']), ('1', '1', 'hidden'), snap)

    fx, fy = _card_frame_point(c, card_sel)
    t0 = c.eval('document.querySelector("#ext-thread-view .ext-thread-scroll").scrollTop')
    _swipe_up(c, fx, fy + 25, max(20, fy - 140))
    time.sleep(0.25)
    t1 = c.eval('document.querySelector("#ext-thread-view .ext-thread-scroll").scrollTop')
    self.assertGreater(t1, t0, f'swipe over joined-org preview did not scroll .ext-thread-scroll ({t0}->{t1})')
    after_sw = _probe_frame(c, card_sel)
    self.assertEqual((after_sw['docScrollTop'], after_sw['innerYScrollTop']), (0, 0), after_sw)

    c.eval(f'document.querySelector({json.dumps(card_sel)}).scrollIntoView({{block:"center"}}), true')
    time.sleep(0.1)
    fx, fy = _card_frame_point(c, card_sel)
    t0 = c.eval('document.querySelector("#ext-thread-view .ext-thread-scroll").scrollTop')
    _wheel(c, fx, fy, dy=200)
    time.sleep(0.2)
    t1 = c.eval('document.querySelector("#ext-thread-view .ext-thread-scroll").scrollTop')
    self.assertGreater(t1, t0, f'wheel over joined-org preview did not scroll .ext-thread-scroll ({t0}->{t1})')
    after_wh = _probe_frame(c, card_sel)
    self.assertEqual((after_wh['docScrollTop'], after_wh['innerYScrollTop']), (0, 0), after_wh)
    c.close()


if __name__ == '__main__':
  unittest.main()
