"""Headless Chromium E2E tests for Task #383 (Mobile Safari/Touch Widget Fixes & Pinned-Bar Float Polish).

Covers all four Task #383 items with Safari emulation (`delete Element.prototype.moveBefore` + 390x844 touch):
  1. P0 — Inline -> maximized full-view (`is-expanded` inside `.lw-stage`): explicit `pointer-events: auto`,
     `document.elementFromPoint` on `×` hits `Close full view` (never Owner avatar), click closes cleanly.
  2. P0 — Floating phone-dock header buttons (`^`, `...`, `⤢`, `dock`) hit-tested & interactive across both
     direct pinned-bar Float (loaded + unloaded off-tail) and `expand() -> collapseFull() -> float()`, with zero
     synchronous Atrium/card DOM mutations during tap `pointerdown` (preventing iOS Safari click cancellation).
  3. P1 — Mobile 390x844 (and 320x844) `.pinned-bar-float` visual height <= 30px (28px) cleanly centered inside
     the 44px bar for both single-pin and multi-pin bars, with >= 44px `::after` touch target clipped inside
     `#pinned-bar` and verified via `elementFromPoint` above/below the visual border.
  4. P2 — Distinct `#conv-header` icons: `.conv-work-btn` and `.conv-widgets-btn` do not duplicate `tray`.
  5. P0 (R2) — Two-widget `!moveBefore` scroll stacking: `.is-stage-inline` (`z-index: 0`) strictly below
     `.is-staged` (`z-index >= 1`) even when later inline widget B scrolls beneath earlier docked widget A's
     header, including after floating B and returning B inline (`dock()` clears inline `z-index`).
"""

import json
import os
from pathlib import Path
import sys
import time
import unittest

TESTS = Path(__file__).resolve().parent
for path in (TESTS.parent, TESTS, TESTS / 'js'):
  if str(path) not in sys.path:
    sys.path.insert(0, str(path))

import test_board_e2e as board  # noqa: E402
import test_task351_e2e as t351  # noqa: E402
import test_task356_e2e as t356  # noqa: E402


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task383MobileSafariWidgetsE2E(unittest.TestCase):
  click = board.WiredBoardTests.board_click
  key = staticmethod(board.WiredBoardTests.board_key)
  setUp = t351.Task351E2E.setUp
  page = t351.Task351E2E.page
  open_conv = t351.Task351E2E.open_conv
  send_widget = t351.Task351E2E.send_widget
  card = t351.Task351E2E.card
  ready = t351.Task351E2E.ready
  clean = t351.Task351E2E.clean

  def live(self, title, sender='dario', height_hint=140):
    return self.send_widget(sender, t356.PROBE, 'live', title=title, summary=title + ' summary', height_hint=height_hint, public={})

  def tap(self, c, selector):
    x, y = board.WiredBoardTests.board_point(c, selector)
    c.send('Input.dispatchTouchEvent', {'type': 'touchStart', 'touchPoints': [{'x': x, 'y': y}]})
    c.send('Input.dispatchTouchEvent', {'type': 'touchEnd', 'touchPoints': []})

  def safari_phone_page(self, width=390, height=844):
    c = self.page(width, height)
    c.send('Page.addScriptToEvaluateOnNewDocument', {'source': 'delete Element.prototype.moveBefore;'})
    c.send('Emulation.setTouchEmulationEnabled', {'enabled': True, 'maxTouchPoints': 5})
    c.send('Page.reload', {'ignoreCache': True})
    time.sleep(0.35)
    c.wait_for("typeof openConv === 'function' && !!S.board", timeout=10)
    self.assertFalse(c.eval("'moveBefore' in Element.prototype"))
    return c

  # --- 1. P0: Safari !moveBefore inline -> expand full-view hit-testing & close ------------------------------------

  def test_01_safari_no_moveBefore_inline_expand_hits_close_not_avatar(self):
    w1 = self.live('Safari Full View')
    c = self.safari_phone_page(390, 844)
    self.open_conv(c, self.conv)
    self.ready(c, w1['id'])
    card_sel = self.card(w1['id'])
    self.assertTrue(c.eval(f"document.querySelector({json.dumps(card_sel)}).classList.contains('is-stage-inline')"))

    # Tap Open full view on inline stage-fallback card.
    self.tap(c, card_sel + ' .lw-tool[aria-label="Open full view"]')
    c.wait_for(f"document.querySelector({json.dumps(card_sel)})?.classList.contains('is-expanded')", timeout=5)
    info = c.eval(f"""(() => {{
      const card = document.querySelector({json.dumps(card_sel)});
      const closeBtn = card.querySelector('.lw-tool[aria-label="Close full view"]');
      const cs = getComputedStyle(card);
      const r = closeBtn.getBoundingClientRect();
      const hit = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
      const cr = card.getBoundingClientRect();
      return {{
        pe: cs.pointerEvents,
        radius: cs.borderRadius,
        fullW: Math.round(cr.width),
        fullH: Math.round(cr.height),
        hitClose: !!(hit && (hit === closeBtn || closeBtn.contains(hit))),
        hitDesc: hit ? (hit.tagName + '#' + hit.id + '.' + [...hit.classList].join('.')) : null,
      }};
    }})()""")
    self.assertEqual(info['pe'], 'auto', info)
    self.assertEqual(info['radius'], '0px', info)
    self.assertEqual(info['fullW'], 390, info)
    self.assertEqual(info['fullH'], 844, info)
    self.assertTrue(info['hitClose'], info)

    # Real touch tap on Close full view closes full view cleanly (never clicks through to Owner avatar).
    self.tap(c, card_sel + ' .lw-tool[aria-label="Close full view"]')
    c.wait_for(f"!document.querySelector({json.dumps(card_sel)})?.classList.contains('is-expanded')", timeout=5)
    self.assertTrue(c.eval(f"document.querySelector({json.dumps(card_sel)}).classList.contains('is-stage-inline')"))
    self.clean(c)
    c.close()

  # --- 2. P0: Safari !moveBefore floating phone-dock buttons hit-tested, zero pointerdown churn & interactive ------

  def test_02_safari_no_moveBefore_floating_dock_buttons_interactive_and_zero_pointerdown_churn(self):
    w_off = self.live('OffTail Dock Widget')
    for i in range(30):
      self.home.owner.call('POST', f'/api/v1/conversations/{self.conv}/messages', {'body': f'Spacer {i}'})
    w_inline = self.live('Inline Dock Widget')
    self.home.owner.call('PUT', f"/api/v1/conversations/{self.conv}/pins/{w_off['id']}")
    self.home.owner.call('PUT', f"/api/v1/conversations/{self.conv}/pins/{w_inline['id']}")

    c = self.safari_phone_page(390, 844)
    self.open_conv(c, self.conv)
    self.ready(c, w_inline['id'])

    def assert_dock_interactive(mid, expect_dock_label):
      sel = self.card(mid)
      c.wait_for(f"document.querySelector({json.dumps(sel)})?.matches('.is-staged.is-floating.is-dock')", timeout=8)
      c.wait_for("!!document.getElementById('atrium-bar')", timeout=6)
      time.sleep(0.25)
      # Every visible header button hits itself (not an overlay/topbar/iframe) and has touch-action: manipulation.
      hits = c.eval(f"""(() => {{
        const card = document.querySelector({json.dumps(sel)});
        const headCS = getComputedStyle(card.querySelector('.lw-head'));
        const btns = [...card.querySelectorAll('.lw-head button')].filter((b) => !b.hidden && b.offsetWidth > 0);
        return {{
          headZ: Number(headCS.zIndex) || 0,
          headShrink: headCS.flexShrink,
          btns: btns.map((b) => {{
            const r = b.getBoundingClientRect();
            const h = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
            return {{
              label: b.getAttribute('aria-label'),
              touchAction: getComputedStyle(b).touchAction,
              hitOk: !!(h && (h === b || b.contains(h))),
            }};
          }}),
        }};
      }})()""")
      self.assertGreaterEqual(hits['headZ'], 2, hits)
      self.assertEqual(hits['headShrink'], '0', hits)
      labels = [b['label'] for b in hits['btns']]
      for want in ('More', 'Collapse dock', expect_dock_label):
        self.assertIn(want, labels, hits)
      self.assertNotIn('Open full view', labels, hits)
      for b in hits['btns']:
        self.assertTrue(b['hitOk'], b)
        self.assertEqual(b['touchAction'], 'manipulation', b)

      # Zero synchronous Atrium / card DOM mutations during tap pointerdown/focusin (iOS Safari ContentChangeObserver guard).
      muts = c.eval(f"""(() => {{
        const card = document.querySelector({json.dumps(sel)});
        const top = document.getElementById('atrium-bar');
        let topMut = 0, cardMut = 0;
        const m1 = new MutationObserver((rs) => {{ topMut += rs.length; }});
        const m2 = new MutationObserver((rs) => {{ cardMut += rs.length; }});
        m1.observe(top, {{ childList: true, subtree: true, attributes: true }});
        m2.observe(card, {{ attributes: true }});
        for (const b of card.querySelectorAll('.lw-head button')) {{
          if (!b.hidden && b.offsetWidth > 0) {{
            b.dispatchEvent(new PointerEvent('pointerdown', {{ bubbles: true, cancelable: true, pointerType: 'touch' }}));
            b.dispatchEvent(new FocusEvent('focusin', {{ bubbles: true }}));
          }}
        }}
        topMut += m1.takeRecords().length;
        cardMut += m2.takeRecords().length;
        m1.disconnect(); m2.disconnect();
        return {{ topMut, cardMut }};
      }})()""")
      self.assertEqual(muts, {'topMut': 0, 'cardMut': 0}, muts)

      # Real touch taps on every dock button: ^ collapse/expand, ... More menu, ⤢ full view -> × back to dock, dock put-back/close.
      self.tap(c, sel + ' .lw-tool[aria-label="Collapse dock"]')
      c.wait_for(f"document.querySelector({json.dumps(sel)})?.classList.contains('is-min')", timeout=4)
      self.tap(c, sel + ' .lw-tool[aria-label="Expand dock"]')
      c.wait_for(f"!document.querySelector({json.dumps(sel)})?.classList.contains('is-min')", timeout=4)

      self.tap(c, sel + ' .lw-tool[aria-label="More"]')
      c.wait_for("!!document.querySelector('.lw-menu .ctx-item')", timeout=4)
      self.tap(c, '.lw-menu [data-lw-act="expand"]')
      c.wait_for(f"document.querySelector({json.dumps(sel)})?.classList.contains('is-expanded')", timeout=4)
      # Collapse dock button must be hidden in full view.
      self.assertTrue(c.eval(f"document.querySelector({json.dumps(sel + ' .lw-tool.dockt')}).hidden"))
      self.tap(c, sel + ' .lw-tool[aria-label="Close full view"]')
      c.wait_for(f"document.querySelector({json.dumps(sel)})?.matches('.is-staged.is-floating.is-dock') && !document.querySelector({json.dumps(sel)})?.classList.contains('is-expanded')", timeout=4)

      self.tap(c, f"{sel} .lw-tool[aria-label={json.dumps(expect_dock_label)}]")
      c.wait_for(f"!document.querySelector({json.dumps(sel)})?.classList.contains('is-floating')", timeout=5)

    # Path A: inline -> expand -> collapseFull -> pinned-bar Float -> verify all dock buttons.
    self.tap(c, self.card(w_inline['id']) + ' .lw-tool[aria-label="Open full view"]')
    c.wait_for(f"document.querySelector({json.dumps(self.card(w_inline['id']))})?.classList.contains('is-expanded')", timeout=4)
    self.tap(c, self.card(w_inline['id']) + ' .lw-tool[aria-label="Close full view"]')
    c.wait_for(f"!document.querySelector({json.dumps(self.card(w_inline['id']))})?.classList.contains('is-expanded')", timeout=4)
    self.tap(c, '#pinned-bar .pinned-bar-float')
    assert_dock_interactive(w_inline['id'], 'Put back in the chat')

    # Path B: unloaded off-tail widget floated directly from multi-pin popover Float -> verify all dock buttons.
    self.tap(c, '#pinned-bar .pinned-bar-count')
    c.wait_for(f"!!document.querySelector('#pinned-popover .pinned-row-float[data-pin-float=\"{w_off['id']}\"]')", timeout=4)
    self.tap(c, f'#pinned-popover .pinned-row-float[data-pin-float="{w_off["id"]}"]')
    assert_dock_interactive(w_off['id'], 'Close widget')

    self.clean(c)
    c.close()

  # --- 3. P1 & P2: Mobile 390x844 compact pinned-bar Float w/ 44px touch area & distinct #conv-header icons --------

  def test_03_mobile_compact_pinned_bar_float_and_distinct_conv_header_icons(self):
    w1 = self.live('Single Pin Widget')
    self.home.owner.call('PUT', f"/api/v1/conversations/{self.conv}/pins/{w1['id']}")

    c = self.safari_phone_page(390, 844)
    self.open_conv(c, self.conv)
    c.wait_for(f"document.querySelector('#pinned-bar .pinned-bar-float')?.dataset.pinFloat === '{w1['id']}'", timeout=8)
    # Single-pin bar: visual Float height <= 30px (28px), centered inside 44px bar, >= 44px ::after touch target.
    single = c.eval("""(() => {
      const bar = document.getElementById('pinned-bar');
      const flt = bar.querySelector('.pinned-bar-float');
      const br = bar.getBoundingClientRect(), fr = flt.getBoundingClientRect();
      const acs = getComputedStyle(flt, '::after');
      const hitTop = document.elementFromPoint(fr.left + fr.width / 2, fr.top - 6);
      const hitBot = document.elementFromPoint(fr.left + fr.width / 2, fr.bottom + 6);
      const hitAboveBar = document.elementFromPoint(fr.left + fr.width / 2, br.top - 1);
      return {
        barH: Math.round(br.height),
        fltH: Math.round(fr.height),
        centered: fr.top >= br.top + 4 && fr.bottom <= br.bottom - 4,
        afterH: Math.round(parseFloat(acs.height) || 0),
        afterW: Math.round(parseFloat(acs.width) || 0),
        hitTopOk: hitTop === flt,
        hitBotOk: hitBot === flt,
        noLeakAbove: hitAboveBar !== flt,
      };
    })()""")
    self.assertEqual(single['barH'], 44, single)
    self.assertLessEqual(single['fltH'], 30, single)
    self.assertTrue(single['centered'], single)
    self.assertGreaterEqual(single['afterH'], 44, single)
    self.assertGreaterEqual(single['afterW'], 44, single)
    self.assertTrue(single['hitTopOk'] and single['hitBotOk'] and single['noLeakAbove'], single)

    # Multi-pin at 390x844 and 320x844: visual compact 28px centered inside 44px bar, >= 44x44 ::after touch zone.
    w2 = self.live('Second Pin Widget')
    self.home.owner.call('PUT', f"/api/v1/conversations/{self.conv}/pins/{w2['id']}")
    c.wait_for("document.getElementById('pinned-bar')?.classList.contains('has-multi')", timeout=6)
    for vw in (390, 320):
      c.send('Emulation.setDeviceMetricsOverride', {'width': vw, 'height': 844, 'deviceScaleFactor': 1, 'mobile': True})
      time.sleep(0.15)
      multi = c.eval("""(() => {
        const bar = document.getElementById('pinned-bar');
        const flt = bar.querySelector('.pinned-bar-float');
        const br = bar.getBoundingClientRect(), fr = flt.getBoundingClientRect();
        const acs = getComputedStyle(flt, '::after');
        const hitTop = document.elementFromPoint(fr.left + fr.width / 2, fr.top - 6);
        const hitBot = document.elementFromPoint(fr.left + fr.width / 2, fr.bottom + 6);
        return {
          vw: window.innerWidth, barH: Math.round(br.height), fltH: Math.round(fr.height),
          centered: fr.top >= br.top + 4 && fr.bottom <= br.bottom - 4,
          afterH: Math.round(parseFloat(acs.height) || 0), afterW: Math.round(parseFloat(acs.width) || 0),
          hitTopOk: hitTop === flt, hitBotOk: hitBot === flt,
        };
      })()""")
      self.assertEqual(multi['barH'], 44, multi)
      self.assertLessEqual(multi['fltH'], 30, multi)
      self.assertTrue(multi['centered'], multi)
      self.assertGreaterEqual(multi['afterH'], 44, multi)
      self.assertGreaterEqual(multi['afterW'], 44, multi)
      self.assertTrue(multi['hitTopOk'] and multi['hitBotOk'], multi)
    # R3 trusted-touch regression at 390x844 (DPR 1 and DPR 3): full 44px clientHeight, exact [0..44px] edge hits,
    # zero leak above/below #pinned-bar, and real trusted touch tap at (cx, br.bottom - 1.5) floats the pinned widget.
    for dpr in (1, 3):
      c.send('Emulation.setDeviceMetricsOverride', {'width': 390, 'height': 844, 'deviceScaleFactor': dpr, 'mobile': True})
      time.sleep(0.15)
      edge = c.eval("""(() => {
        const bar = document.getElementById('pinned-bar');
        const flt = bar.querySelector('.pinned-bar-float');
        const br = bar.getBoundingClientRect(), fr = flt.getBoundingClientRect();
        const cx = fr.left + fr.width / 2;
        return {
          dpr: window.devicePixelRatio,
          pinMid: flt.dataset.pinFloat,
          clientH: bar.clientHeight,
          cx,
          tapY: br.bottom - 1.5,
          hitBotEdge: document.elementFromPoint(cx, br.bottom - 1.5) === flt,
          hitTopEdge: document.elementFromPoint(cx, br.top + 1.5) === flt,
          noLeakAbove: document.elementFromPoint(cx, br.top - 1) !== flt,
          noLeakBelow: document.elementFromPoint(cx, br.bottom + 1) !== flt,
        };
      })()""")
      self.assertEqual(edge['clientH'], 44, edge)
      self.assertTrue(edge['hitBotEdge'] and edge['hitTopEdge'], edge)
      self.assertTrue(edge['noLeakAbove'] and edge['noLeakBelow'], edge)
      c.send('Input.dispatchTouchEvent', {'type': 'touchStart', 'touchPoints': [{'x': edge['cx'], 'y': edge['tapY']}]})
      c.send('Input.dispatchTouchEvent', {'type': 'touchEnd', 'touchPoints': []})
      pin_sel = self.card(int(edge['pinMid']))
      c.wait_for(f"document.querySelector({json.dumps(pin_sel)})?.matches('.is-staged.is-floating.is-dock')", timeout=6)
      self.tap(c, pin_sel + ' .lw-tool[aria-label="Put back in the chat"]')
      c.wait_for(f"!document.querySelector({json.dumps(pin_sel)})?.classList.contains('is-floating')", timeout=5)
    c.send('Emulation.setDeviceMetricsOverride', {'width': 390, 'height': 844, 'deviceScaleFactor': 1, 'mobile': True})
    time.sleep(0.15)

    # P2: Distinct icons in #conv-header when both .conv-work-btn (agent DM) and .conv-widgets-btn render side by side.
    convs = self.home.owner.call('GET', '/api/v1/conversations')['conversations']
    dm = next(x for x in convs if x.get('kind') == 'owner_agent')
    self.open_conv(c, dm['id'])
    c.wait_for("!!document.querySelector('#conv-header .conv-work-btn svg path') && !!document.querySelector('#conv-header .conv-widgets-btn svg path')", timeout=6)
    paths = c.eval("""(() => ({
      work: document.querySelector('#conv-header .conv-work-btn svg path').getAttribute('d'),
      widgets: document.querySelector('#conv-header .conv-widgets-btn svg path').getAttribute('d'),
    }))()""")
    self.assertTrue(paths['work'] and paths['widgets'], paths)
    self.assertNotEqual(paths['work'], paths['widgets'], paths)

    self.clean(c)
    c.close()

  # --- 4. P0 R2: Safari !moveBefore two-widget scroll stacking (staged dock strictly above later inline card) ------

  def test_04_safari_no_moveBefore_two_widget_scroll_stacking_dock_over_inline(self):
    # Earlier widget A and later widget B both live in #widget-stage under !moveBefore; B follows A in DOM order.
    w_a = self.live('Widget A Earlier', height_hint=140)
    for i in range(4):
      self.home.owner.call('POST', f'/api/v1/conversations/{self.conv}/messages', {'body': f'Middle spacer {i}'})
    w_b = self.live('Widget B Later', height_hint=160)
    for i in range(12):
      self.home.owner.call('POST', f'/api/v1/conversations/{self.conv}/messages', {'body': f'Bottom spacer {i}\nLine 2\nLine 3'})
    self.home.owner.call('PUT', f"/api/v1/conversations/{self.conv}/pins/{w_a['id']}")

    c = self.safari_phone_page(390, 844)
    self.open_conv(c, self.conv)
    sel_a, sel_b = self.card(w_a['id']), self.card(w_b['id'])
    c.wait_for(f"!!document.querySelector({json.dumps(sel_a)}) && !!document.querySelector({json.dumps(sel_b)})", timeout=10)
    c.eval(f"document.querySelector('.lw-inline-anchor[data-widget-anchor=\"{w_b['id']}\"]')?.scrollIntoView({{block:'center', behavior:'instant'}}); document.getElementById('messages').dispatchEvent(new Event('scroll')); true")
    self.ready(c, w_b['id'])

    def scroll_b_under_a_dock_and_verify():
      c.wait_for(f"document.querySelector({json.dumps(sel_a)})?.matches('.is-staged.is-floating.is-dock')", timeout=6)
      c.wait_for("!!document.getElementById('atrium-bar')", timeout=6)
      c.wait_for(f"document.querySelector({json.dumps(sel_b)})?.matches('.is-stage-inline')", timeout=6)
      time.sleep(0.15)
      # Scroll #messages so inline widget B's header sits directly behind docked widget A's header.
      overlap = c.eval(f"""(() => {{
        const msgs = document.getElementById('messages');
        const a = document.querySelector({json.dumps(sel_a)});
        const bAnchor = document.querySelector('.lw-inline-anchor[data-widget-anchor="{w_b["id"]}"]');
        const aHead = a.querySelector('.lw-head').getBoundingClientRect();
        const ar = bAnchor.getBoundingClientRect();
        msgs.scrollTop += Math.round(ar.top - aHead.top);
        msgs.dispatchEvent(new Event('scroll'));
        return true;
      }})()""")
      self.assertTrue(overlap)
      time.sleep(0.2)
      check = c.eval(f"""(() => {{
        const stage = document.getElementById('widget-stage');
        const kids = [...stage.children];
        const a = document.querySelector({json.dumps(sel_a)});
        const b = document.querySelector({json.dumps(sel_b)});
        const aHead = a.querySelector('.lw-head').getBoundingClientRect();
        const bRect = b.getBoundingClientRect();
        const zA = Number(getComputedStyle(a).zIndex);
        const zB = Number(getComputedStyle(b).zIndex);
        const btns = ['More', 'Collapse dock', 'Put back in the chat'].map((lbl) => {{
          const btn = a.querySelector('.lw-tool[aria-label="' + lbl + '"]');
          const r = btn.getBoundingClientRect();
          const h = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
          return {{ lbl, hitA: !!(h && (h === btn || btn.contains(h))), hitB: !!(h && b.contains(h)) }};
        }});
        return {{
          domOrderBFollowsA: kids.indexOf(b) > kids.indexOf(a),
          bOverlapsAHead: bRect.top <= aHead.top + 8 && bRect.bottom >= aHead.bottom,
          zA, zB, bInlineZ: b.style.zIndex, btns,
        }};
      }})()""")
      self.assertTrue(check['domOrderBFollowsA'], check)
      self.assertTrue(check['bOverlapsAHead'], check)
      self.assertEqual(check['zB'], 0, check)
      self.assertEqual(check['bInlineZ'], '', check)
      self.assertGreater(check['zA'], check['zB'], check)
      for btn in check['btns']:
        self.assertTrue(btn['hitA'] and not btn['hitB'], (btn, check))

      # Real taps on A's Collapse dock, More, Open full view, and Put back in the chat must all act on A (never B).
      self.tap(c, sel_a + ' .lw-tool[aria-label="Collapse dock"]')
      c.wait_for(f"document.querySelector({json.dumps(sel_a)})?.classList.contains('is-min')", timeout=4)
      self.assertFalse(c.eval("!!document.querySelector('.lw-menu')"))
      self.tap(c, sel_a + ' .lw-tool[aria-label="Expand dock"]')
      c.wait_for(f"!document.querySelector({json.dumps(sel_a)})?.classList.contains('is-min')", timeout=4)

      self.tap(c, sel_a + ' .lw-tool[aria-label="More"]')
      c.wait_for(f"document.querySelector({json.dumps(sel_a)})?.classList.contains('has-menu')", timeout=4)
      self.assertFalse(c.eval(f"document.querySelector({json.dumps(sel_b)})?.classList.contains('has-menu')"))
      self.assertFalse(c.eval(f"document.querySelector({json.dumps(sel_b)})?.classList.contains('is-floating')"))
      self.tap(c, sel_a + ' .lw-menu [data-lw-act="expand"]')
      c.wait_for(f"document.querySelector({json.dumps(sel_a)})?.classList.contains('is-expanded')", timeout=4)
      self.assertFalse(c.eval(f"document.querySelector({json.dumps(sel_b)})?.classList.contains('is-expanded')"))
      self.tap(c, sel_a + ' .lw-tool[aria-label="Close full view"]')
      c.wait_for(f"document.querySelector({json.dumps(sel_a)})?.matches('.is-staged.is-floating.is-dock') && !document.querySelector({json.dumps(sel_a)})?.classList.contains('is-expanded')", timeout=4)

      self.tap(c, sel_a + ' .lw-tool[aria-label="Put back in the chat"]')
      c.wait_for(f"document.querySelector({json.dumps(sel_a)})?.matches('.is-stage-inline') && !document.querySelector({json.dumps(sel_a)})?.classList.contains('is-floating')", timeout=5)
      self.assertEqual(c.eval(f"document.querySelector({json.dumps(sel_a)}).style.zIndex"), '')
      self.assertEqual(c.eval(f"Number(getComputedStyle(document.querySelector({json.dumps(sel_a)})).zIndex)"), 0)

    # Pass 1: dock earlier widget A via pinned bar, scroll later inline widget B beneath A's header.
    self.tap(c, '#pinned-bar .pinned-bar-float')
    scroll_b_under_a_dock_and_verify()

    # Pass 2: float B then put B back inline (verifying dock() clears inline z-index), then re-dock A and re-verify.
    c.eval(f"""(() => {{
      const a = document.querySelector('.lw-inline-anchor[data-widget-anchor="{w_b["id"]}"]');
      if (a) a.scrollIntoView({{ block: 'center', behavior: 'instant' }});
      document.getElementById('messages').dispatchEvent(new Event('scroll'));
      return true;
    }})()""")
    time.sleep(0.2)
    self.tap(c, sel_b + ' .lw-tool[aria-label="Dock at the top"]')
    c.wait_for(f"document.querySelector({json.dumps(sel_b)})?.matches('.is-staged.is-floating.is-dock')", timeout=6)
    self.assertGreaterEqual(c.eval(f"Number(getComputedStyle(document.querySelector({json.dumps(sel_b)})).zIndex)"), 1)
    self.tap(c, sel_b + ' .lw-tool[aria-label="Put back in the chat"]')
    c.wait_for(f"document.querySelector({json.dumps(sel_b)})?.matches('.is-stage-inline') && !document.querySelector({json.dumps(sel_b)})?.classList.contains('is-floating')", timeout=5)
    self.assertEqual(c.eval(f"document.querySelector({json.dumps(sel_b)}).style.zIndex"), '')
    self.assertEqual(c.eval(f"Number(getComputedStyle(document.querySelector({json.dumps(sel_b)})).zIndex)"), 0)

    self.tap(c, '#pinned-bar .pinned-bar-float')
    scroll_b_under_a_dock_and_verify()

    self.clean(c)
    c.close()


if __name__ == '__main__':
  unittest.main()
