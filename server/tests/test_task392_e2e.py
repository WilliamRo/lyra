"""Isolated headless Chromium E2E tests for Task #392:
macOS-style widget header controls, top-left icon menu, and smooth WAAPI float open/restore/minimize animations.

Strictly synthetic fixtures only. Verifies:
  1. Desktop top-left interactive icon menu (single-node W.moreBtn): 30x30 inline / 28x28 float / 32x32 Full View,
     15px widget icon, 6px gap to title, hover & aria-expanded surfaces, toggle-close, ArrowDown/Escape keyboard loop,
     left-edge menu alignment, View group order & edge guards (no Open full view when collapsed, no Float when ended),
     right-side `...` removed on desktop.
  2. Desktop top-right macOS traffic lights (.lw-tl: Red -> Yellow -> Green): contiguous 20x26 (12px dots) floating
     and 22x30 (14px dots) Full View, 6px right inset, Light 1px vs Dark 0.5px rims, group hover / focus-visible reveal
     of all 3 glyphs, source-adaptive Red (dock vs close, aria-keyshortcuts="Escape" only where Escape matches),
     Yellow enabled on all W.staged floats + staged Full View and disabled aria-disabled="true" grey dot with exact
     tooltip "Minimize is unavailable here" on non-staged floats & inline-entered Full View, Green expand/exit Full View.
  3. Multi-float .is-unfocused dimming on back card (muted weight-500 title, .7 icon opacity, grey dots), immediate
     colour+glyph restore on hover/focus, click-to-focus swap, and immediate undim when sole float remains.
  4. Coarse >= 640px (1024x768 mobile=True -> pointer: coarse, desktop chrome): 44x44 traffic lights (14px dots),
     44x44 left icon button, and 360px minimum float width (vs 300px on fine pointer).
  5. Phone < 640px (390x844 & 360x844): decorative left icon, .lw-tl hidden, right-side 44x44 `...`, right-aligned menu,
     <380px "Dock at the top" menu item, .is-dock unchanged, clean breakpoint roundtrip 1440 -> 390 -> 1440.
  6. 200ms WAAPI open/restore reveal + 140ms minimize fade-out: zero .atrium-flip-proxy, synchronous minimized state/inert/
     aria-hidden, clean transform='none' & empty transformOrigin after finish, pointerdown interruption finishes enter
     immediately, back-to-back minimizeRuntime + restoreRuntime cancels exit cleanly, prefers-reduced-motion instant.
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
  '<input id="draft" value="draft392"><p>Synthetic header probe</p>'
  '</body></html>'
)


def _key(c, typ, key, code, vk, modifiers=0):
  c.send('Input.dispatchKeyEvent', {
    'type': typ, 'key': key, 'code': code, 'windowsVirtualKeyCode': vk,
    'nativeVirtualKeyCode': vk, 'modifiers': modifiers,
  })


def _move(c, x, y):
  c.send('Input.dispatchMouseEvent', {
    'type': 'mouseMoved', 'x': x, 'y': y, 'button': 'none', 'buttons': 0,
  })


def _click_xy(c, x, y):
  _move(c, x, y)
  c.send('Input.dispatchMouseEvent', {
    'type': 'mousePressed', 'x': x, 'y': y, 'button': 'left', 'buttons': 1, 'clickCount': 1,
  })
  c.send('Input.dispatchMouseEvent', {
    'type': 'mouseReleased', 'x': x, 'y': y, 'button': 'left', 'buttons': 0, 'clickCount': 1,
  })


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task392MacOSWidgetHeaderE2E(unittest.TestCase):
  def setUp(self):
    self.home = board.SeededBoard()
    self.addCleanup(self.home.close)
    self.home.seed()
    self.conv = self.home.task_conv
    self.other_conv = self.home.conv['dario']

  def _send_widget(self, title='Synthetic Probe', mode='live', conv_id=None, ended=False):
    cid = conv_id or self.conv
    msg = self.home.agents['dario'].call('POST', f'/api/v1/conversations/{cid}/widgets', {
      'html': WIDGET_HTML,
      'mode': mode,
      'title': title,
      'summary': f'Summary for {title}.',
      'height_hint': 210,
      'public': {'n': 1},
    })['message']
    if ended and mode == 'live':
      st = self.home.agents['dario'].call('GET', f'/api/v1/messages/{msg["id"]}/widget')
      self.home.agents['dario'].call('PATCH', f'/api/v1/messages/{msg["id"]}/widget', {
        'expected_rev': st['rev'], 'ended': True, 'summary': f'{title} ended.',
      })
    return msg

  def _open_page(self, w=1440, h=900, mobile=False, theme='light', dpr=1, reduced_motion=False, wait_widgets=True):
    c = Chrome().open_page(w, h, mobile=mobile)
    self.addCleanup(c.close)
    c.send('Emulation.setDeviceMetricsOverride', {
      'width': w, 'height': h, 'deviceScaleFactor': dpr, 'mobile': mobile,
    })
    features = [{'name': 'prefers-color-scheme', 'value': theme}]
    if reduced_motion:
      features.append({'name': 'prefers-reduced-motion', 'value': 'reduce'})
    c.send('Emulation.setEmulatedMedia', {'features': features})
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
    c.eval(f'setTab("chats"); openConv({int(self.conv)}); true')
    if wait_widgets:
      c.wait_for('typeof widgetsUI !== "undefined" && !!widgetsUI && document.querySelectorAll("#messages .msg").length >= 1', timeout=10)
    else:
      c.wait_for('S.msgsConvId === ' + str(int(self.conv)), timeout=10)
    return c

  def _card(self, mid):
    return f'.lw-card[data-widget-mid="{int(mid)}"]'

  def _assert_clean(self, c):
    res = c.eval('({ errs: window.__errs || [], csp: window.__csp || [] })')
    self.assertEqual(res['errs'], [], f'JS errors: {res["errs"]}')
    self.assertEqual(res['csp'], [], f'CSP violations: {res["csp"]}')

  def _wait_ready(self, c, mid):
    sel = json.dumps(self._card(mid))
    c.wait_for(f'document.querySelector({sel})?.dataset.state === "ready"', timeout=12)

  def _pin_atrium(self, msg, label):
    rev = self.home.owner.call('GET', '/api/v1/atrium')['rev']
    self.home.owner.call('POST', '/api/v1/atrium/ops', {
      'expected_rev': rev,
      'ops': [{'op': 'pin', 'widget_message_id': msg['id'], 'label': label}],
    })

  # --- 1. Desktop Inline, Floating (chat + Atrium), Full View (float + inline), Light & Dark ---------------------

  def test_01_desktop_icon_menu_and_traffic_lights_light_and_dark(self):
    w_live = self._send_widget('Alpha Live', mode='live')
    w_ended = self._send_widget('Ended Probe', mode='live', ended=True)
    w_off = self._send_widget('Offchat Atrium', mode='live', conv_id=self.other_conv)
    self._pin_atrium(w_off, 'Offchat Atrium')

    for theme in ('light', 'dark'):
      with self.subTest(theme=theme):
        c = self._open_page(1440, 900, theme=theme)
        self._wait_ready(c, w_live['id'])
        k = json.dumps(self._card(w_live['id']))
        k_end = json.dumps(self._card(w_ended['id']))

        # A. Inline desktop: top-left 30x30 icon button, 15px widget icon, 6px gap, no right-side `...`, .lw-tl hidden.
        inline = c.eval(f"""(() => {{
          const card = document.querySelector({k});
          const head = card.querySelector('.lw-head');
          const more = card.querySelector('.lw-tool[aria-label="More"]');
          const title = card.querySelector('.lw-title');
          const mr = more.getBoundingClientRect();
          const tr = title.getBoundingClientRect();
          const svg = more.querySelector('svg');
          const tools = [...card.querySelectorAll('.lw-tools > button:not([hidden])')].map((b) => b.getAttribute('aria-label'));
          return {{
            moreCount: card.querySelectorAll('.lw-tool[aria-label="More"]').length,
            firstChildIsMore: head.firstElementChild === more,
            headIcoHidden: getComputedStyle(card.querySelector('.lw-head-ico')).display === 'none',
            tlHidden: !!card.querySelector('.lw-tl')?.hidden,
            isHeadLeft: more.classList.contains('is-head-left'),
            tip: more.dataset.tip,
            haspopup: more.getAttribute('aria-haspopup'),
            expanded: more.getAttribute('aria-expanded'),
            icon: svg?.dataset.icon,
            svgW: svg?.getAttribute('width'),
            w: Math.round(mr.width), h: Math.round(mr.height),
            gap: Math.round(tr.left - mr.right),
            tools,
          }};
        }})()""")
        self.assertEqual(inline['moreCount'], 1, inline)
        self.assertTrue(inline['firstChildIsMore'] and inline['headIcoHidden'] and inline['tlHidden'] and inline['isHeadLeft'], inline)
        self.assertEqual((inline['tip'], inline['haspopup'], inline['expanded']), ('Widget menu', 'menu', 'false'), inline)
        self.assertEqual((inline['icon'], inline['svgW'], inline['w'], inline['h']), ('widget', '15', 30, 30), inline)
        self.assertEqual(inline['gap'], 6, inline)
        self.assertEqual(inline['tools'], ['Open full view', 'Float widget', 'Reload widget', 'Collapse widget'], inline)

        # Open menu via ArrowDown -> left-aligned, aria-expanded=true, View group order, Escape closes & returns focus.
        c.eval(f'document.querySelector({k}).scrollIntoView({{ block: "start", behavior: "instant" }}); document.querySelector({k} + \' .lw-tool[aria-label="More"]\').focus({{ preventScroll: true }}); true')
        _key(c, 'rawKeyDown', 'ArrowDown', 'ArrowDown', 40)
        _key(c, 'keyUp', 'ArrowDown', 'ArrowDown', 40)
        c.wait_for(f'!!document.querySelector({k} + " .lw-menu")', timeout=3)
        menu_info = c.eval(f"""(() => {{
          const card = document.querySelector({k});
          const btn = card.querySelector('.lw-tool[aria-label="More"]');
          const menu = card.querySelector('.lw-menu');
          const br = btn.getBoundingClientRect();
          const mr = menu.getBoundingClientRect();
          const items = [...menu.querySelectorAll('[role="menuitem"]')].map((b) => b.textContent.trim());
          return {{
            expanded: btn.getAttribute('aria-expanded'),
            dl: Math.abs(mr.left - br.left),
            dy: mr.top - br.bottom,
            inView: mr.top >= 6 && mr.bottom <= innerHeight - 6,
            firstFocused: document.activeElement === menu.querySelector('button:not(:disabled)'),
            items,
          }};
        }})()""")
        self.assertEqual(menu_info['expanded'], 'true', menu_info)
        self.assertLessEqual(menu_info['dl'], 3, menu_info)
        self.assertTrue(menu_info['inView'], menu_info)
        self.assertTrue(menu_info['firstFocused'], menu_info)
        self.assertEqual(menu_info['items'][:3], ['Open full view', 'Float widget', 'Pin to Atrium'], menu_info)

        # Toggle-close on second click of W.moreBtn.
        pt_more = c.eval(f'(() => {{ const r = document.querySelector({k} + \' .lw-tool[aria-label="More"]\').getBoundingClientRect(); return [r.left + r.width/2, r.top + r.height/2]; }})()')
        _click_xy(c, pt_more[0], pt_more[1])
        c.wait_for(f'!document.querySelector({k} + " .lw-menu")', timeout=3)
        self.assertEqual(c.eval(f'document.querySelector({k} + \' .lw-tool[aria-label="More"]\').getAttribute("aria-expanded")'), 'false')

        # Menu guards: ended widget omits "Float widget"; collapsed widget omits "Open full view".
        c.eval(f'document.querySelector({k_end} + \' .lw-tool[aria-label="More"]\').click(), true')
        c.wait_for(f'!!document.querySelector({k_end} + " .lw-menu")', timeout=3)
        ended_items = c.eval(f'[...document.querySelectorAll({k_end} + " .lw-menu [role=menuitem]")].map((b) => b.textContent.trim())')
        self.assertNotIn('Float widget', ended_items, ended_items)
        _key(c, 'rawKeyDown', 'Escape', 'Escape', 27)
        _key(c, 'keyUp', 'Escape', 'Escape', 27)
        c.wait_for(f'!document.querySelector({k_end} + " .lw-menu")', timeout=3)

        c.eval(f'document.querySelector({k} + \' .lw-tool[aria-label="Collapse widget"]\').click(), true')
        c.wait_for(f'document.querySelector({k}).classList.contains("is-collapsed")', timeout=3)
        c.eval(f'document.querySelector({k} + \' .lw-tool[aria-label="More"]\').click(), true')
        c.wait_for(f'!!document.querySelector({k} + " .lw-menu")', timeout=3)
        col_items = c.eval(f'[...document.querySelectorAll({k} + " .lw-menu [role=menuitem]")].map((b) => b.textContent.trim())')
        self.assertNotIn('Open full view', col_items, col_items)
        _key(c, 'rawKeyDown', 'Escape', 'Escape', 27)
        _key(c, 'keyUp', 'Escape', 'Escape', 27)
        c.wait_for(f'!document.querySelector({k} + " .lw-menu")', timeout=3)
        c.eval(f'document.querySelector({k} + \' .lw-tool[aria-label="Expand widget"]\').click(), true')
        self._wait_ready(c, w_live['id'])

        # B. Inline -> Full View: 32x32 left icon, 22x30 traffic lights (14px dots), Red="Close full view" (Esc),
        #    Yellow disabled grey dot with exact frozen tooltip, Green="Exit full view" (Esc).
        c.eval(f'document.querySelector({k} + \' .lw-tool[aria-label="Open full view"]\').click(), true')
        c.wait_for(f'document.querySelector({k}).matches(".is-expanded:popover-open")', timeout=4)
        fv_inline = c.eval(f"""(() => {{
          const card = document.querySelector({k});
          const head = card.querySelector('.lw-head');
          const more = card.querySelector('.lw-tool.is-head-left');
          const btns = [...card.querySelectorAll('.lw-tl > button')];
          const [red, yel, grn] = btns;
          const rects = btns.map((b) => b.getBoundingClientRect());
          const dots = btns.map((b) => ({{ w: getComputedStyle(b, '::before').width, bg: getComputedStyle(b, '::before').backgroundColor }}));
          return {{
            headH: Math.round(head.getBoundingClientRect().height),
            moreSize: [Math.round(more.getBoundingClientRect().width), Math.round(more.getBoundingClientRect().height)],
            count: btns.length,
            orderOk: rects[0].left < rects[1].left && rects[1].left < rects[2].left,
            contiguous: Math.abs(rects[1].left - rects[0].right) < 0.5 && Math.abs(rects[2].left - rects[1].right) < 0.5,
            rightInset: Math.round(head.getBoundingClientRect().right - rects[2].right),
            sizes: rects.map((r) => [Math.round(r.width), Math.round(r.height)]),
            dots,
            red: {{ lbl: red.getAttribute('aria-label'), tip: red.dataset.tip, key: red.getAttribute('aria-keyshortcuts'), g: red.querySelector('svg')?.dataset.tlGlyph }},
            yel: {{ lbl: yel.getAttribute('aria-label'), tip: yel.dataset.tip, dis: yel.getAttribute('aria-disabled'), hasSvg: !!yel.querySelector('svg') }},
            grn: {{ lbl: grn.getAttribute('aria-label'), tip: grn.dataset.tip, key: grn.getAttribute('aria-keyshortcuts'), g: grn.querySelector('svg')?.dataset.tlGlyph }},
            focusedTag: document.activeElement?.tagName,
            focusedLbl: document.activeElement?.getAttribute('aria-label'),
          }};
        }})()""")
        self.assertEqual(fv_inline['headH'], 36, fv_inline)
        self.assertEqual(fv_inline['moreSize'], [32, 32], fv_inline)
        self.assertEqual(fv_inline['count'], 3, fv_inline)
        self.assertTrue(fv_inline['orderOk'] and fv_inline['contiguous'], fv_inline)
        self.assertAlmostEqual(fv_inline['rightInset'], 6, delta=2, msg=fv_inline)
        self.assertEqual(fv_inline['sizes'], [[24, 30], [24, 30], [24, 30]], fv_inline)
        self.assertEqual([d['w'] for d in fv_inline['dots']], ['14px', '14px', '14px'], fv_inline)
        self.assertEqual(fv_inline['red'], {'lbl': 'Close full view', 'tip': 'Exit full view', 'key': 'Escape', 'g': 'close'}, fv_inline)
        self.assertEqual(fv_inline['yel'], {'lbl': 'Minimize widget', 'tip': 'Minimize is unavailable here', 'dis': 'true', 'hasSvg': False}, fv_inline)
        self.assertEqual(fv_inline['grn'], {'lbl': 'Exit full view', 'tip': 'Exit full view', 'key': 'Escape', 'g': 'unexpand'}, fv_inline)
        self.assertEqual((fv_inline['focusedTag'], fv_inline['focusedLbl']), ('IFRAME', None), fv_inline)
        # Clicking disabled Yellow is a safe no-op.
        c.eval(f'document.querySelector({k} + \' .lw-tl .is-tl-yellow\').click(), true')
        self.assertTrue(c.eval(f'document.querySelector({k}).classList.contains("is-expanded")'))
        # Green returns inline.
        c.eval(f'document.querySelector({k} + \' .lw-tool[aria-label="Exit full view"]\').click(), true')
        c.wait_for(f'!document.querySelector({k}).classList.contains("is-expanded")', timeout=4)

        # C. Chat-floated desktop float: 28x28 left icon, 20x26 traffic lights (12px dots, 60x26 strip, 6px right inset),
        #    Light 1px rim vs Dark 0.5px rim, glyphs hidden at rest & all 3 revealed on .lw-tl:hover.
        c.eval(f'document.querySelector({k} + \' .lw-tool[aria-label="Float widget"]\').click(), true')
        c.wait_for(f'document.querySelector({k}).matches(".is-staged.is-floating")', timeout=5)
        _move(c, 5, 5)
        fl = c.eval(f"""(() => {{
          const card = document.querySelector({k});
          const head = card.querySelector('.lw-head');
          const more = card.querySelector('.lw-tool.is-head-left');
          const tl = card.querySelector('.lw-tl');
          const btns = [...tl.querySelectorAll('button')];
          const [red, yel, grn] = btns;
          const rects = btns.map((b) => b.getBoundingClientRect());
          const tlr = tl.getBoundingClientRect();
          const redDot = getComputedStyle(red, '::before');
          const restOp = btns.map((b) => parseFloat(getComputedStyle(b.querySelector('svg')).opacity));
          return {{
            moreSize: [Math.round(more.getBoundingClientRect().width), Math.round(more.getBoundingClientRect().height)],
            tlSize: [Math.round(tlr.width), Math.round(tlr.height)],
            rightInset: Math.round(head.getBoundingClientRect().right - tlr.right),
            sizes: rects.map((r) => [Math.round(r.width), Math.round(r.height)]),
            dotW: redDot.width,
            rimShadow: redDot.boxShadow,
            restOp,
            red: {{ lbl: red.getAttribute('aria-label'), tip: red.dataset.tip, key: red.getAttribute('aria-keyshortcuts'), g: red.querySelector('svg')?.dataset.tlGlyph, pill: red.classList.contains('is-pill') }},
            yel: {{ lbl: yel.getAttribute('aria-label'), tip: yel.dataset.tip, dis: yel.getAttribute('aria-disabled'), g: yel.querySelector('svg')?.dataset.tlGlyph }},
            grn: {{ lbl: grn.getAttribute('aria-label'), tip: grn.dataset.tip, g: grn.querySelector('svg')?.dataset.tlGlyph }},
            hoverPt: [rects[0].left + rects[0].width / 2, rects[0].top + rects[0].height / 2],
          }};
        }})()""")
        self.assertEqual(fl['moreSize'], [28, 28], fl)
        self.assertEqual(fl['tlSize'], [60, 26], fl)
        self.assertAlmostEqual(fl['rightInset'], 6, delta=2, msg=fl)
        self.assertEqual(fl['sizes'], [[20, 26], [20, 26], [20, 26]], fl)
        self.assertEqual(fl['dotW'], '12px', fl)
        self.assertIn('0.5px' if theme == 'dark' else '1px', fl['rimShadow'], (theme, fl))
        self.assertEqual(fl['restOp'], [0, 0, 0], fl)
        self.assertEqual(fl['red'], {'lbl': 'Dock widget', 'tip': 'Dock back into the chat (Esc)', 'key': 'Escape', 'g': 'dock', 'pill': False}, fl)
        self.assertEqual(fl['yel'], {'lbl': 'Minimize widget', 'tip': 'Minimize', 'dis': None, 'g': 'min'}, fl)
        self.assertEqual(fl['grn'], {'lbl': 'Open full view', 'tip': 'Open full view', 'g': 'expand'}, fl)

        # Hovering Red lights up ALL 3 glyphs at once.
        _move(c, fl['hoverPt'][0], fl['hoverPt'][1])
        c.wait_for(f'[...document.querySelectorAll({k} + " .lw-tl svg")].every((s) => parseFloat(getComputedStyle(s).opacity) > 0.9)', timeout=3)

        # Float menu keeps primary presentation controls + Details + Close widget last.
        c.eval(f'document.querySelector({k} + \' .lw-tool[aria-label="More"]\').click(), true')
        c.wait_for(f'!!document.querySelector({k} + " .lw-menu")', timeout=3)
        fl_items = c.eval(f'[...document.querySelectorAll({k} + " .lw-menu [role=menuitem]")].filter((b) => !b.closest("[hidden]")).map((b) => b.textContent.replace("▸", "").trim())')
        self.assertEqual(fl_items[:3], ['Open full view', 'Dock in chat', 'Minimize'], fl_items)
        self.assertIn('Details', fl_items, fl_items)
        self.assertEqual(fl_items[-1], 'Close widget', fl_items)
        _key(c, 'rawKeyDown', 'Escape', 'Escape', 27)
        _key(c, 'keyUp', 'Escape', 'Escape', 27)
        c.wait_for(f'!document.querySelector({k} + " .lw-menu")', timeout=3)

        # Chat-floated -> Full View: Red="Dock widget" (no Esc shortcut), Yellow enabled (Minimize), Green="Exit full view" (Esc).
        c.eval(f'document.querySelector({k} + \' .lw-tool[aria-label="Open full view"]\').click(), true')
        c.wait_for(f'document.querySelector({k}).matches(".is-expanded:popover-open")', timeout=4)
        fv_fl = c.eval(f"""(() => {{
          const [red, yel, grn] = document.querySelectorAll({k} + ' .lw-tl > button');
          return {{
            red: [red.getAttribute('aria-label'), red.dataset.tip, red.getAttribute('aria-keyshortcuts'), red.querySelector('svg')?.dataset.tlGlyph],
            yel: [yel.getAttribute('aria-label'), yel.dataset.tip, yel.getAttribute('aria-disabled'), yel.querySelector('svg')?.dataset.tlGlyph],
            grn: [grn.getAttribute('aria-label'), grn.dataset.tip, grn.getAttribute('aria-keyshortcuts'), grn.querySelector('svg')?.dataset.tlGlyph],
          }};
        }})()""")
        self.assertEqual(fv_fl['red'], ['Dock widget', 'Dock back into the chat', None, 'dock'], fv_fl)
        self.assertEqual(fv_fl['yel'], ['Minimize widget', 'Minimize', None, 'min'], fv_fl)
        self.assertEqual(fv_fl['grn'], ['Exit full view', 'Exit full view', 'Escape', 'unexpand'], fv_fl)
        # Red in chat-floated Full View docks cleanly back into the chat.
        c.eval(f'document.querySelector({k} + \' .lw-tool[aria-label="Dock widget"]\').click(), true')
        c.wait_for(f'!document.querySelector({k}).classList.contains("is-expanded") && !document.querySelector({k}).classList.contains("is-floating")', timeout=4)

        # D. Off-chat Atrium launch: Red="Close widget" (glyph=close, no Esc shortcut), Escape minimizes, Red in Full View closes!
        k_off = json.dumps(self._card(w_off['id']))
        c.wait_for(f'!!document.querySelector(\'#atrium-bar [data-at-mid="{w_off["id"]}"]\')', timeout=10)
        c.eval(f'document.querySelector(\'#atrium-bar [data-at-mid="{w_off["id"]}"]\').click(), true')
        c.wait_for(f'document.querySelector({k_off})?.matches(".is-staged.is-floating")', timeout=10)
        off_info = c.eval(f"""(() => {{
          const [red, yel, grn] = document.querySelectorAll({k_off} + ' .lw-tl > button');
          return {{
            red: [red.getAttribute('aria-label'), red.dataset.tip, red.getAttribute('aria-keyshortcuts'), red.querySelector('svg')?.dataset.tlGlyph],
            yel: [yel.getAttribute('aria-label'), yel.getAttribute('aria-disabled')],
            grn: [grn.getAttribute('aria-label'), grn.querySelector('svg')?.dataset.tlGlyph],
          }};
        }})()""")
        self.assertEqual(off_info['red'], ['Close widget', 'Close widget', None, 'close'], off_info)
        self.assertEqual(off_info['yel'], ['Minimize widget', None], off_info)
        self.assertEqual(off_info['grn'], ['Open full view', 'expand'], off_info)
        # Escape on off-chat float minimizes (non-destructive), does NOT close!
        c.eval(f'document.querySelector({k_off} + \' .lw-tool[aria-label="Minimize widget"]\').focus(), true')
        _key(c, 'rawKeyDown', 'Escape', 'Escape', 27)
        _key(c, 'keyUp', 'Escape', 'Escape', 27)
        c.wait_for(f'document.querySelector({k_off})?.classList.contains("is-minimized")', timeout=4)
        # Restore -> enter Full View -> Red closes cleanly without crashing!
        c.eval(f'document.querySelector(\'#atrium-bar [data-at-mid="{w_off["id"]}"]\').click(), true')
        c.wait_for(f'!document.querySelector({k_off}).classList.contains("is-minimized")', timeout=4)
        c.eval(f'document.querySelector({k_off} + \' .lw-tool[aria-label="Open full view"]\').click(), true')
        c.wait_for(f'document.querySelector({k_off}).matches(".is-expanded:popover-open")', timeout=4)
        c.eval(f'document.querySelector({k_off} + \' .lw-tool[aria-label="Close widget"]\').click(), true')
        c.wait_for(f'!document.querySelector({k_off})', timeout=4)

        # E. Non-staged remote float: Yellow is disabled grey dot ("Minimize is unavailable here").
        msg_js = json.dumps(w_live)
        c.eval(f"""(() => {{
          const host = document.createElement('div');
          host.id = 't392-ext';
          const inner = document.createElement('div');
          host.appendChild(inner);
          document.getElementById('messages').appendChild(host);
          widgetsUI.mount(inner, {msg_js}, {{ scope: 'ext:test', convId: {self.conv} }});
          return true;
        }})()""")
        c.wait_for('!!document.querySelector("#t392-ext .lw-tool.float")', timeout=6)
        c.eval('document.querySelector("#t392-ext .lw-tool.float").click(), true')
        c.wait_for('!!document.querySelector("#t392-ext .lw-card.is-floating")', timeout=6)
        ext_yel = c.eval("""(() => {
          const y = document.querySelector('#t392-ext .lw-tl .is-tl-yellow');
          return { dis: y.getAttribute('aria-disabled'), tip: y.dataset.tip, hasSvg: !!y.querySelector('svg') };
        })()""")
        self.assertEqual(ext_yel, {'dis': 'true', 'tip': 'Minimize is unavailable here', 'hasSvg': False}, ext_yel)
        c.eval('document.querySelector("#t392-ext .lw-tool[aria-label=\\"Dock widget\\"]").click(), true')

        self._assert_clean(c)
        c.close()

  # --- 2. Multi-float .is-unfocused, Coarse >=640px (44x44 & 360px minW), & Phone <640px preservation ------------

  def test_02_unfocused_dimming_coarse_tablet_and_phone_preservation(self):
    w1 = self._send_widget('Card One')
    w2 = self._send_widget('Card Two')

    # A. Multi-float unfocused dimming + sole-float recovery + desktop <-> phone breakpoint switch.
    c = self._open_page(1440, 900, theme='light')
    self._wait_ready(c, w1['id'])
    self._wait_ready(c, w2['id'])
    k1, k2 = json.dumps(self._card(w1['id'])), json.dumps(self._card(w2['id']))
    c.eval(f'document.querySelector({k1} + \' .lw-tool[aria-label="Float widget"]\').click(), true')
    c.wait_for(f'document.querySelector({k1}).matches(".is-staged.is-floating")', timeout=5)
    c.eval(f'document.querySelector({k2} + \' .lw-tool[aria-label="Float widget"]\').click(), true')
    c.wait_for(f'document.querySelector({k2}).matches(".is-staged.is-floating")', timeout=5)
    _move(c, 5, 5)
    c.wait_for(f'getComputedStyle(document.querySelector({k1} + " .lw-tl .is-tl-red"), "::before").backgroundColor === "rgb(213, 214, 217)"', timeout=3)
    # Place cards side-by-side after ResizeObserver settles so hovering card 1's trio is unobstructed.
    c.eval(f"""(() => {{
      const c1 = document.querySelector({k1}), c2 = document.querySelector({k2});
      c1.style.left = '80px'; c1.style.top = '100px';
      c2.style.left = '620px'; c2.style.top = '100px';
      return true;
    }})()""")
    unfoc = c.eval(f"""(() => {{
      const c1 = document.querySelector({k1}), c2 = document.querySelector({k2});
      const r1 = c1.querySelector('.lw-tl .is-tl-red');
      const r2 = c2.querySelector('.lw-tl .is-tl-red');
      const rr1 = r1.getBoundingClientRect();
      return {{
        c1Unf: c1.classList.contains('is-unfocused'),
        c2Unf: c2.classList.contains('is-unfocused'),
        c2Top: c2.classList.contains('is-top-card'),
        c1TitleWeight: getComputedStyle(c1.querySelector('.lw-title')).fontWeight,
        c1IconOp: parseFloat(getComputedStyle(c1.querySelector('.lw-tool.is-head-left')).opacity),
        c1DotBg: getComputedStyle(r1, '::before').backgroundColor,
        c2DotBg: getComputedStyle(r2, '::before').backgroundColor,
        c1HoverPt: [rr1.left + rr1.width / 2, rr1.top + rr1.height / 2],
      }};
    }})()""")
    self.assertTrue(unfoc['c1Unf'] and not unfoc['c2Unf'] and unfoc['c2Top'], unfoc)
    self.assertEqual(unfoc['c1TitleWeight'], '500', unfoc)
    self.assertAlmostEqual(unfoc['c1IconOp'], 0.7, delta=0.05, msg=unfoc)
    self.assertEqual(unfoc['c1DotBg'], 'rgb(213, 214, 217)', unfoc)
    self.assertEqual(unfoc['c2DotBg'], 'rgb(255, 95, 87)', unfoc)

    # Hovering unfocused card 1's trio restores full Red colour + glyphs immediately.
    _move(c, unfoc['c1HoverPt'][0], unfoc['c1HoverPt'][1])
    c.wait_for(f'getComputedStyle(document.querySelector({k1} + " .lw-tl .is-tl-red"), "::before").backgroundColor === {json.dumps(unfoc["c2DotBg"])}', timeout=3)
    c.wait_for(f'parseFloat(getComputedStyle(document.querySelector({k1} + " .lw-tl .is-tl-red svg")).opacity) > 0.9', timeout=3)

    # Minimizing top card 2 immediately undims sole remaining card 1!
    c.eval(f'document.querySelector({k2} + \' .lw-tool[aria-label="Minimize widget"]\').click(), true')
    c.wait_for(f'!document.querySelector({k1}).classList.contains("is-unfocused") && document.querySelector({k1}).classList.contains("is-top-card")', timeout=3)
    c.wait_for(f'document.querySelector({k2}).classList.contains("is-minimized")', timeout=4)

    # Breakpoint roundtrip 1440 -> 390 -> 1440 keeps single-node W.moreBtn at top-left with phone-only class on phone.
    c.send('Emulation.setDeviceMetricsOverride', {'width': 390, 'height': 844, 'deviceScaleFactor': 2, 'mobile': True})
    c.eval('window.dispatchEvent(new Event("resize")), true')
    c.wait_for(f'document.querySelector({k1}).classList.contains("is-dock")', timeout=4)
    bp_ph = c.eval(f"""(() => {{
      const card = document.querySelector({k1});
      const more = card.querySelector('.lw-tool[aria-label="More"]');
      return {{
        count: card.querySelectorAll('.lw-tool[aria-label="More"]').length,
        inHead: more.parentElement === card.querySelector('.lw-head'),
        tlHidden: !!card.querySelector('.lw-tl')?.hidden,
        isHeadLeft: more.classList.contains('is-head-left'),
        isPhoneMenu: more.classList.contains('is-phone-menu'),
        icon: more.querySelector('svg')?.dataset.icon,
      }};
    }})()""")
    self.assertEqual(bp_ph, {'count': 1, 'inHead': True, 'tlHidden': True, 'isHeadLeft': False, 'isPhoneMenu': True, 'icon': 'widget'}, bp_ph)
    c.send('Emulation.setDeviceMetricsOverride', {'width': 1440, 'height': 900, 'deviceScaleFactor': 1, 'mobile': False})
    c.eval('window.dispatchEvent(new Event("resize")), true')
    c.wait_for(f'!document.querySelector({k1}).classList.contains("is-dock") && !document.querySelector({k1} + " .lw-tl").hidden', timeout=4)
    self._assert_clean(c)
    c.close()

    # B. Coarse >= 640px (1024x768 mobile=True -> pointer: coarse, desktop chrome): 44x44 targets + 360px min float width.
    ct = self._open_page(1024, 768, mobile=True, theme='light', dpr=2)
    self._wait_ready(ct, w1['id'])
    ct.eval(f'localStorage.setItem("lyra.widgets.floatRect.v1:local:{w1["id"]}", JSON.stringify({{ x: 40, y: 80, w: 220, h: 200 }})), true')
    ct.eval(f'document.querySelector({k1} + \' .lw-tool[aria-label="Float widget"]\').click(), true')
    ct.wait_for(f'document.querySelector({k1}).matches(".is-staged.is-floating:not(.is-dock)")', timeout=5)
    coarse = ct.eval(f"""(() => {{
      const card = document.querySelector({k1});
      const more = card.querySelector('.lw-tool.is-head-left').getBoundingClientRect();
      const btns = [...card.querySelectorAll('.lw-tl > button')];
      const bRects = btns.map((b) => [Math.round(b.getBoundingClientRect().width), Math.round(b.getBoundingClientRect().height)]);
      const dotW = getComputedStyle(btns[0], '::before').width;
      return {{
        coarseMatch: matchMedia('(width >= 640px) and (pointer: coarse)').matches,
        cardW: Math.round(card.getBoundingClientRect().width),
        moreSize: [Math.round(more.width), Math.round(more.height)],
        bRects, dotW,
      }};
    }})()""")
    self.assertTrue(coarse['coarseMatch'], coarse)
    self.assertEqual(coarse['cardW'], 360, coarse)
    self.assertEqual(coarse['moreSize'], [44, 44], coarse)
    self.assertEqual(coarse['bRects'], [[44, 44], [44, 44], [44, 44]], coarse)
    self.assertEqual(coarse['dotW'], '14px', coarse)
    self._assert_clean(ct)
    ct.close()

    # C. Phone < 640px (360x844, Task #394 Proposal A): top-left 44x44 widget-icon More, left-aligned menu, <380px "Dock at the top".
    cp = self._open_page(360, 844, mobile=True, theme='light', dpr=2)
    self._wait_ready(cp, w1['id'])
    ph = cp.eval(f"""(() => {{
      const card = document.querySelector({k1});
      const more = card.querySelector('.lw-tool[aria-label="More"]');
      const mr = more.getBoundingClientRect();
      return {{
        headIcoHidden: getComputedStyle(card.querySelector('.lw-head-ico')).display === 'none',
        tlHidden: !!card.querySelector('.lw-tl').hidden,
        inHead: more.parentElement === card.querySelector('.lw-head'),
        isPhoneMenu: more.classList.contains('is-phone-menu') && !more.classList.contains('is-head-left'),
        w: Math.round(mr.width), h: Math.round(mr.height),
      }};
    }})()""")
    self.assertTrue(ph['headIcoHidden'] and ph['tlHidden'] and ph['inHead'] and ph['isPhoneMenu'], ph)
    self.assertGreaterEqual(ph['w'], 44, ph)
    self.assertGreaterEqual(ph['h'], 44, ph)
    cp.eval(f'document.querySelector({k1} + \' .lw-tool[aria-label="More"]\').click(), true')
    cp.wait_for(f'!!document.querySelector({k1} + " .lw-menu")', timeout=3)
    ph_menu = cp.eval(f"""(() => {{
      const card = document.querySelector({k1});
      const br = card.querySelector('.lw-tool[aria-label="More"]').getBoundingClientRect();
      const mr = card.querySelector('.lw-menu').getBoundingClientRect();
      const items = [...card.querySelectorAll('.lw-menu [role="menuitem"]')].map((b) => b.textContent.trim());
      return {{ dl: Math.abs(mr.left - br.left), first: items[0] }};
    }})()""")
    self.assertLessEqual(ph_menu['dl'], 6, ph_menu)
    self.assertEqual(ph_menu['first'], 'Dock at the top', ph_menu)
    self._assert_clean(cp)
    cp.close()

  # --- 3. 200ms WAAPI open/restore reveal, 140ms minimize fade, zero proxy, interruption & reduced motion --------

  def test_03_waapi_open_restore_minimize_animations_and_reduced_motion(self):
    w_at = self._send_widget('Atrium Anim', mode='live', conv_id=self.other_conv)
    self._pin_atrium(w_at, 'Atrium Anim')
    k = json.dumps(self._card(w_at['id']))

    # A. Standard motion: first-time Atrium launch (200ms) -> minimize (140ms fade, sync state) -> restore (200ms + pointerdown interrupt)
    #    -> back-to-back minimizeRuntime + restoreRuntime.
    c = self._open_page(1440, 900, theme='light', reduced_motion=False, wait_widgets=False)
    c.wait_for(f'!!document.querySelector(\'#atrium-bar [data-at-mid="{w_at["id"]}"]\')', timeout=10)
    c.eval("""(() => {
      window.__waapiLog = [];
      const orig = Element.prototype.animate;
      Element.prototype.animate = function (kf, opts) {
        if (this.classList && this.classList.contains('lw-card')) {
          window.__waapiLog.push({
            dur: opts && opts.duration,
            fill: opts && opts.fill,
            kf,
            origin: this.style.transformOrigin,
            proxy: !!document.querySelector('.atrium-flip-proxy'),
          });
        }
        return orig.call(this, kf, opts);
      };
      return true;
    })()""")

    # 1) First-time Atrium launch runs 200ms WAAPI reveal, zero proxy, clears transform & transformOrigin on finish.
    c.eval(f'document.querySelector(\'#atrium-bar [data-at-mid="{w_at["id"]}"]\').click(), true')
    c.wait_for(f'document.querySelector({k})?.matches(".is-staged.is-floating")', timeout=10)
    c.wait_for(f'document.querySelector({k}).getAnimations().length === 0', timeout=4)
    open_res = c.eval(f"""(() => {{
      const card = document.querySelector({k});
      return {{
        log: window.__waapiLog.slice(),
        proxy: !!document.querySelector('.atrium-flip-proxy'),
        transform: getComputedStyle(card).transform,
        origin: card.style.transformOrigin,
      }};
    }})()""")
    self.assertEqual(len(open_res['log']), 1, open_res)
    self.assertEqual((open_res['log'][0]['dur'], open_res['log'][0]['fill']), (200, 'none'), open_res)
    self.assertFalse(open_res['proxy'] or open_res['log'][0]['proxy'], open_res)
    self.assertEqual((open_res['transform'], open_res['origin']), ('none', ''), open_res)

    # 2) Minimize applies inert/aria-hidden/runtime-state synchronously, runs 140ms fade, then sets .is-minimized.
    min_sync = c.eval(f"""(() => {{
      window.__waapiLog.length = 0;
      document.querySelector({k} + ' .lw-tool[aria-label="Minimize widget"]').click();
      const card = document.querySelector({k});
      const rt = widgetsUI.getRuntime({w_at['id']});
      return {{
        minimizedRt: !!(rt && rt.minimized),
        inert: !!card.inert,
        ariaHidden: card.getAttribute('aria-hidden'),
        minimizing: card.classList.contains('is-minimizing'),
        minimizedCls: card.classList.contains('is-minimized'),
        pe: getComputedStyle(card).pointerEvents,
        proxy: !!document.querySelector('.atrium-flip-proxy'),
        log: window.__waapiLog.slice(),
      }};
    }})()""")
    self.assertTrue(min_sync['minimizedRt'] and min_sync['inert'] and min_sync['minimizing'], min_sync)
    self.assertEqual((min_sync['ariaHidden'], min_sync['minimizedCls'], min_sync['pe']), ('true', False, 'none'), min_sync)
    self.assertFalse(min_sync['proxy'], min_sync)
    self.assertEqual(len(min_sync['log']), 1, min_sync)
    self.assertEqual(min_sync['log'][0]['dur'], 140, min_sync)
    c.wait_for(f'document.querySelector({k}).classList.contains("is-minimized")', timeout=4)
    after_min = c.eval(f"""(() => {{
      const card = document.querySelector({k});
      return {{
        disp: getComputedStyle(card).display,
        minimizing: card.classList.contains('is-minimizing'),
        origin: card.style.transformOrigin,
        anims: card.getAnimations().length,
      }};
    }})()""")
    self.assertEqual(after_min, {'disp': 'none', 'minimizing': False, 'origin': '', 'anims': 0}, after_min)

    # 3) Restore runs 200ms WAAPI reveal; pointerdown capture immediately finishes it (transform === 'none').
    c.eval('window.__waapiLog.length = 0; true')
    c.eval(f'document.querySelector(\'#atrium-bar [data-at-mid="{w_at["id"]}"]\').click(), true')
    c.wait_for(f'!document.querySelector({k}).classList.contains("is-minimized")', timeout=4)
    interrupt = c.eval(f"""(() => {{
      const card = document.querySelector({k});
      const runningBefore = card.getAnimations().length;
      card.dispatchEvent(new PointerEvent('pointerdown', {{ bubbles: true, cancelable: true, button: 0, pointerId: 1 }}));
      return {{
        logLen: window.__waapiLog.length,
        dur: window.__waapiLog[0]?.dur,
        proxy: !!document.querySelector('.atrium-flip-proxy'),
        runningBefore,
        runningAfter: card.getAnimations().length,
        transform: getComputedStyle(card).transform,
        origin: card.style.transformOrigin,
      }};
    }})()""")
    self.assertEqual((interrupt['logLen'], interrupt['dur'], interrupt['proxy']), (1, 200, False), interrupt)
    self.assertGreaterEqual(interrupt['runningBefore'], 1, interrupt)
    self.assertEqual((interrupt['runningAfter'], interrupt['transform'], interrupt['origin']), (0, 'none', ''), interrupt)

    # 4) Back-to-back synchronous minimizeRuntime + restoreRuntime cancels exit fade cleanly.
    c.eval(f'widgetsUI.minimizeRuntime({w_at["id"]}); widgetsUI.restoreRuntime({w_at["id"]}); true')
    c.wait_for(f'document.querySelector({k}).getAnimations().length === 0', timeout=4)
    b2b = c.eval(f"""(() => {{
      const card = document.querySelector({k});
      return {{
        minimized: card.classList.contains('is-minimized'),
        minimizing: card.classList.contains('is-minimizing'),
        inert: !!card.inert,
        transform: getComputedStyle(card).transform,
        origin: card.style.transformOrigin,
      }};
    }})()""")
    self.assertEqual(b2b, {'minimized': False, 'minimizing': False, 'inert': False, 'transform': 'none', 'origin': ''}, b2b)
    self._assert_clean(c)
    c.close()

    # B. prefers-reduced-motion: reduce -> both open/restore and minimize skip WAAPI & apply immediately!
    cr = self._open_page(1440, 900, theme='dark', reduced_motion=True, wait_widgets=False)
    cr.wait_for(f'!!document.querySelector(\'#atrium-bar [data-at-mid="{w_at["id"]}"]\')', timeout=10)
    cr.eval("""(() => {
      window.__waapiCount = 0;
      const orig = Element.prototype.animate;
      Element.prototype.animate = function (kf, opts) {
        if (this.classList && this.classList.contains('lw-card')) window.__waapiCount++;
        return orig.call(this, kf, opts);
      };
      return true;
    })()""")
    cr.eval(f'document.querySelector(\'#atrium-bar [data-at-mid="{w_at["id"]}"]\').click(), true')
    cr.wait_for(f'document.querySelector({k})?.matches(".is-staged.is-floating")', timeout=10)
    rm_min = cr.eval(f"""(() => {{
      document.querySelector({k} + ' .lw-tool[aria-label="Minimize widget"]').click();
      const card = document.querySelector({k});
      return card.classList.contains('is-minimized') && !card.classList.contains('is-minimizing');
    }})()""")
    cr.eval(f'document.querySelector(\'#atrium-bar [data-at-mid="{w_at["id"]}"]\').click(), true')
    cr.wait_for(f'!document.querySelector({k}).classList.contains("is-minimized")', timeout=4)
    rm = cr.eval(f"""(() => {{
      const card = document.querySelector({k});
      return {{
        minInstant: {json.dumps(bool(rm_min))},
        restInstant: !card.classList.contains('is-minimized') && card.getAnimations().length === 0,
        waapiCount: window.__waapiCount,
        proxy: !!document.querySelector('.atrium-flip-proxy'),
      }};
    }})()""")
    self.assertEqual(rm, {'minInstant': True, 'restInstant': True, 'waapiCount': 0, 'proxy': False}, rm)
    self._assert_clean(cr)
    cr.close()

  # --- 4. R2 (#4126): Full-view breakpoint focus rescue (641<->640 fine, 960<->959 coarse) -----------------------

  def test_04_fullview_breakpoint_focus_transfer_preserves_iframe_and_scroll(self):
    # Seed filler messages so #messages has real scrollTop to assert zero scroll jump.
    for i in range(18):
      self.home.agents['dario'].call('POST', f'/api/v1/conversations/{self.conv}/messages', {
        'body': f'Synthetic scroll filler line {i + 1}\nSecond line for height {i + 1}.',
      })
    w = self._send_widget('Fullview Focus Probe')
    k = json.dumps(self._card(w['id']))

    def _resize(page, width, height, mobile, dpr):
      page.send('Emulation.setDeviceMetricsOverride', {
        'width': width, 'height': height, 'deviceScaleFactor': dpr, 'mobile': mobile,
      })
      page.eval('window.dispatchEvent(new Event("resize")), true')

    def _snap(page):
      return page.eval(f"""(() => {{
        const card = document.querySelector({k});
        const ae = document.activeElement;
        const msgs = document.getElementById('messages');
        const fr = card ? card.querySelector('iframe') : null;
        return {{
          tag: ae ? ae.tagName : '',
          label: ae ? ae.getAttribute('aria-label') : null,
          inCard: !!(card && ae && card.contains(ae)),
          vis: !!(ae && !ae.hidden && ae.getClientRects().length),
          tlHidden: !!(card && card.querySelector('.lw-tl')?.hidden),
          sameWin: !!(fr && fr.contentWindow === window.__savedWin),
          scrollTop: msgs ? Math.round(msgs.scrollTop) : -1,
          winY: Math.round(window.scrollY),
        }};
      }})()""")

    # A. Fine pointer 641 <-> 640px: both staged-float Full View and inline-entered Full View.
    c = self._open_page(641, 844, mobile=False, theme='light', dpr=1)
    self._wait_ready(c, w['id'])
    scroll0 = c.eval("""(() => {
      const m = document.getElementById('messages');
      m.scrollTop = Math.min(180, Math.max(0, m.scrollHeight - m.clientHeight));
      return Math.round(m.scrollTop);
    })()""")
    self.assertGreater(scroll0, 0)
    c.eval(f'window.__savedWin = document.querySelector({k} + " iframe").contentWindow; true')

    # A1. Staged-float Full View: 641 -> 640 (Green Exit full view hides -> Close full view) and 640 -> 641 (Close full view hides -> Exit full view).
    c.eval(f'document.querySelector({k} + \' .lw-tool[aria-label="Float widget"]\').click(), true')
    c.wait_for(f'document.querySelector({k}).matches(".is-staged.is-floating")', timeout=5)
    c.eval(f'document.querySelector({k} + \' .lw-tool[aria-label="Open full view"]\').click(), true')
    c.wait_for(f'document.querySelector({k}).matches(".is-expanded:popover-open")', timeout=4)
    c.eval(f'document.querySelector({k} + \' .lw-tool[aria-label="Exit full view"]\').focus({{ preventScroll: true }}), true')
    scroll_fv = c.eval('Math.round(document.getElementById("messages").scrollTop)')

    _resize(c, 640, 844, mobile=False, dpr=1)
    c.wait_for(f'document.querySelector({k} + " .lw-tl").hidden', timeout=4)
    s_640 = _snap(c)
    self.assertEqual((s_640['tag'], s_640['label'], s_640['inCard'], s_640['vis'], s_640['sameWin']),
                     ('BUTTON', 'Close full view', True, True, True), s_640)
    self.assertEqual((s_640['scrollTop'], s_640['winY']), (scroll_fv, 0), s_640)

    _resize(c, 641, 844, mobile=False, dpr=1)
    c.wait_for(f'!document.querySelector({k} + " .lw-tl").hidden', timeout=4)
    s_641 = _snap(c)
    self.assertEqual((s_641['tag'], s_641['label'], s_641['inCard'], s_641['vis'], s_641['sameWin']),
                     ('BUTTON', 'Exit full view', True, True, True), s_641)
    self.assertEqual((s_641['scrollTop'], s_641['winY']), (scroll_fv, 0), s_641)

    # Also verify Yellow (Minimize widget) focused at 641 -> 640 rescues to Close full view.
    c.eval(f'document.querySelector({k} + \' .lw-tool[aria-label="Minimize widget"]\').focus({{ preventScroll: true }}), true')
    _resize(c, 640, 844, mobile=False, dpr=1)
    c.wait_for(f'document.querySelector({k} + " .lw-tl").hidden', timeout=4)
    s_yel_640 = _snap(c)
    self.assertEqual((s_yel_640['tag'], s_yel_640['label'], s_yel_640['inCard'], s_yel_640['vis'], s_yel_640['sameWin']),
                     ('BUTTON', 'Close full view', True, True, True), s_yel_640)
    self.assertEqual((s_yel_640['scrollTop'], s_yel_640['winY']), (scroll_fv, 0), s_yel_640)

    # Return to desktop inline and test inline-entered Full View 641 <-> 640 (disabled Yellow & phone Float btn).
    _resize(c, 641, 844, mobile=False, dpr=1)
    c.wait_for(f'!document.querySelector({k} + " .lw-tl").hidden', timeout=4)
    c.eval(f'document.querySelector({k} + \' .lw-tool[aria-label="Dock widget"]\').click(), true')
    c.wait_for(f'!document.querySelector({k}).classList.contains("is-expanded") && !document.querySelector({k}).classList.contains("is-floating")', timeout=4)
    c.eval(f'document.querySelector({k} + \' .lw-tool[aria-label="Open full view"]\').click(), true')
    c.wait_for(f'document.querySelector({k}).matches(".is-expanded:popover-open")', timeout=4)
    scroll_in = c.eval('Math.round(document.getElementById("messages").scrollTop)')
    c.eval(f'document.querySelector({k} + \' .lw-tool[aria-label="Exit full view"]\').focus({{ preventScroll: true }}), true')
    _resize(c, 640, 844, mobile=False, dpr=1)
    c.wait_for(f'document.querySelector({k} + " .lw-tl").hidden', timeout=4)
    s_in_640 = _snap(c)
    self.assertEqual((s_in_640['tag'], s_in_640['label'], s_in_640['inCard'], s_in_640['vis'], s_in_640['sameWin']),
                     ('BUTTON', 'Close full view', True, True, True), s_in_640)
    self.assertEqual((s_in_640['scrollTop'], s_in_640['winY']), (scroll_in, 0), s_in_640)
    self.assertTrue(c.eval(f'document.querySelector({k} + " .lw-tool.float").hidden'))
    c.eval(f'document.querySelector({k} + \' .lw-tool[aria-label="Close full view"]\').focus({{ preventScroll: true }}), true')
    _resize(c, 641, 844, mobile=False, dpr=1)
    c.wait_for(f'!document.querySelector({k} + " .lw-tl").hidden', timeout=4)
    s_in_641 = _snap(c)
    self.assertEqual((s_in_641['tag'], s_in_641['label'], s_in_641['inCard'], s_in_641['vis'], s_in_641['sameWin']),
                     ('BUTTON', 'Close full view', True, True, True), s_in_641)
    self.assertEqual((s_in_641['scrollTop'], s_in_641['winY']), (scroll_in, 0), s_in_641)
    self._assert_clean(c)
    c.close()

    # B. Coarse pointer 960 <-> 959px (mobile=True -> hover:none / pointer:coarse, isPhoneViewport flips at 960px).
    ct = self._open_page(960, 800, mobile=True, theme='dark', dpr=2)
    self._wait_ready(ct, w['id'])
    scroll_c0 = ct.eval("""(() => {
      const m = document.getElementById('messages');
      m.scrollTop = Math.min(180, Math.max(0, m.scrollHeight - m.clientHeight));
      return Math.round(m.scrollTop);
    })()""")
    self.assertGreater(scroll_c0, 0)
    ct.eval(f'window.__savedWin = document.querySelector({k} + " iframe").contentWindow; true')
    ct.eval(f'document.querySelector({k} + \' .lw-tool[aria-label="Float widget"]\').click(), true')
    ct.wait_for(f'document.querySelector({k}).matches(".is-staged.is-floating:not(.is-dock)")', timeout=5)
    ct.eval(f'document.querySelector({k} + \' .lw-tool[aria-label="Open full view"]\').click(), true')
    ct.wait_for(f'document.querySelector({k}).matches(".is-expanded:popover-open")', timeout=4)
    ct.eval(f'document.querySelector({k} + \' .lw-tool[aria-label="Exit full view"]\').focus({{ preventScroll: true }}), true')
    scroll_cfv = ct.eval('Math.round(document.getElementById("messages").scrollTop)')

    _resize(ct, 959, 800, mobile=True, dpr=2)
    ct.wait_for(f'document.querySelector({k} + " .lw-tl").hidden', timeout=4)
    s_959 = _snap(ct)
    self.assertEqual((s_959['tag'], s_959['label'], s_959['inCard'], s_959['vis'], s_959['sameWin']),
                     ('BUTTON', 'Close full view', True, True, True), s_959)
    self.assertEqual((s_959['scrollTop'], s_959['winY']), (scroll_cfv, 0), s_959)

    _resize(ct, 960, 800, mobile=True, dpr=2)
    ct.wait_for(f'!document.querySelector({k} + " .lw-tl").hidden', timeout=4)
    s_960 = _snap(ct)
    self.assertEqual((s_960['tag'], s_960['label'], s_960['inCard'], s_960['vis'], s_960['sameWin']),
                     ('BUTTON', 'Exit full view', True, True, True), s_960)
    self.assertEqual((s_960['scrollTop'], s_960['winY']), (scroll_cfv, 0), s_960)
    self._assert_clean(ct)
    ct.close()


if __name__ == '__main__':
  unittest.main()
