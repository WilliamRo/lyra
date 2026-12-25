"""Task #409 end-to-end tests in real headless Chrome (synthetic fixtures only).

Covers all 5 widget chrome simplification items across Light/Dark and 320/390/639/640/768/1440px
plus 300x200 Float:
1. Compact Full View header (36px desktop fine pointer, 46px mobile/coarse) & float geometry.
2. Custom Atrium app icon on W.moreBtn (cover/contain, loading fallback, live lyra:atrium-layout
   sync, Guest zero-404 guard, zero-pin Owner skip, liveRowTile consistency, onerror fallback).
3. Widget icon menu (264px cap, Primary items incl. Rename…, inline expandable Details ▸ with
   passive host-rendered rows & secondary actions, keyboard nav & 2-step Escape, placement recalc).
4. Exception-only .lw-strip (0px routine, SR-only live status, inline absolute overlay with 0px
   scroll jump, Full View/Float normal-flow refit), compact 12px .lw-edited, minimal .lw-private.
5. Collaborators <button role="switch"> reusing .notify-switch (click/Space/Enter, Save, 44px).
"""

import hashlib
import json
import os
from pathlib import Path
import sys
import threading
import time
import unittest
from unittest import mock

TESTS = Path(__file__).resolve().parent
for path in (TESTS.parent, TESTS, TESTS / 'js'):
  if str(path) not in sys.path:
    sys.path.insert(0, str(path))

import test_board_e2e as board  # noqa: E402
import test_task351_e2e as t351  # noqa: E402
import test_task356_e2e as t356  # noqa: E402
import test_task391_e2e as t391  # noqa: E402
import test_task402_e2e as t402  # noqa: E402
from lyra_server import atrium as atrium_mod  # noqa: E402

ACTION_HTML = """<!doctype html><html><head><title>Action409</title></head>
<body style="margin:0;padding:10px;font-family:sans-serif">
<div id="root" style="min-height:120px;display:flex;flex-direction:column;gap:8px;align-items:flex-start">
  <button id="act" type="button" data-lw-act="poke" style="height:36px;padding:0 12px">Poke</button>
  <span id="out">idle</span>
</div>
<script>
  LyraWidget.on('state', (s) => {
    document.getElementById('out').textContent = s && s.public ? JSON.stringify(s.public) : 'empty';
  });
  window.addEventListener('load', () => LyraWidget.resize(150));
</script></body></html>"""


def _key(c, key, code=None, vk=0, modifiers=0, text=None):
  t402._dispatch_key(c, key, code, vk, modifiers, text)


def _install_icon_gate(proxy):
  state = {'hold_sha': None, 'fail_sha': None, 'seen': threading.Event(), 'fail_seen': threading.Event(), 'release': threading.Event()}
  state['release'].set()
  httpd = proxy.httpd
  orig_cls = httpd.RequestHandlerClass

  class IconGateHandler(orig_cls):
    def do_GET(self):
      p = self.path.split('?', 1)[0]
      if p.startswith('/api/v1/atrium/icons/'):
        sha = p.rsplit('/', 1)[-1]
        if state['fail_sha'] == sha:
          state['fail_seen'].set()
          with self.qa.lock:
            self.qa.expected.add(p)
          return self._json(500, {'error': 'icon_boom', 'message': 'QA injected 500'})
        if state['hold_sha'] == sha and not state['release'].is_set():
          state['seen'].set()
          state['release'].wait(10)
      return super().do_GET()

  httpd.RequestHandlerClass = IconGateHandler
  return state, orig_cls


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task409WidgetChromeE2E(unittest.TestCase):
  click = board.WiredBoardTests.board_click
  setUp = t351.Task351E2E.setUp
  page = t351.Task351E2E.page
  open_conv = t351.Task351E2E.open_conv
  send_widget = t351.Task351E2E.send_widget
  card = t351.Task351E2E.card
  ready = t351.Task351E2E.ready
  clean = t351.Task351E2E.clean
  show = t356.Task356E2E.show
  _page_opts = t402.Task402E2E._page_opts

  def _upload_icon(self, c, tag, fit):
    out = t391._real_tiny_webp(tag)
    sha = hashlib.sha256(out).hexdigest()
    with mock.patch.object(atrium_mod, 'sanitize_atrium_icon', return_value=(out, sha, fit, 256, 256)):
      res = c.eval(f"""(async () => {{
        const fd = new FormData();
        fd.append('file', new File([new Uint8Array([137,80,78,71,13,10,26,10,1])], 'icon.png', {{ type: 'image/png' }}));
        fd.append('label', 'Icon {fit}');
        const r = await fetch('/api/v1/atrium/icons', {{ method: 'POST', body: fd }});
        return {{ status: r.status, body: await r.json() }};
      }})()""")
    self.assertEqual(res['status'], 201, res)
    return sha

  def _pin(self, mid, label, icon_ref=None):
    rev = self.home.owner.call('GET', '/api/v1/atrium')['rev']
    op = {'op': 'pin', 'widget_message_id': mid, 'label': label}
    if icon_ref:
      op['icon_ref'] = icon_ref
    return self.home.owner.call('POST', '/api/v1/atrium/ops', {'expected_rev': rev, 'ops': [op]})

  def test_01_compact_fullview_header_and_float_geometry(self):
    long_title = 'Very Long Compact Full View Header Title That Must Ellipsize Cleanly'
    w = self.send_widget('dario', ACTION_HTML, 'live', title=long_title, summary='Ready', height_hint=150, public={'k': 1})
    k = json.dumps(self.card(w['id']))

    # Desktop fine pointer: 1440x900 Light/Dark + 641x900 Light + 300x200 Float.
    for width, height, theme in ((1440, 900, 'light'), (1440, 900, 'dark'), (641, 900, 'light')):
      with self.subTest(vp=f'{width}x{height}', theme=theme):
        c = self._page_opts(width, height, theme=theme, coarse=False)
        self.open_conv(c)
        self.show(c, w['id'])
        if width < 640:
          c.wait_for(f"document.querySelector({json.dumps(self.card(w['id']))})?.dataset.state === 'card' && !!document.querySelector({json.dumps(self.card(w['id']))})?._lw?.state", timeout=8)
        else:
          self.ready(c, w['id'])
        self.click(c, self.card(w['id']) + ' .lw-tool[aria-label="Open full view"]')
        c.wait_for(f"document.querySelector({k}).matches('.is-expanded:popover-open')", timeout=4)
        info = c.eval(f"""(() => {{
          const card = document.querySelector({k});
          const head = card.querySelector('.lw-head');
          const hcs = getComputedStyle(head);
          const after = getComputedStyle(head, '::after');
          const more = head.querySelector('.lw-tool.is-head-left');
          const title = head.querySelector('.lw-title');
          const tcs = getComputedStyle(title);
          const tls = [...head.querySelectorAll('.lw-tl > button')];
          return {{
            headH: Math.round(head.getBoundingClientRect().height),
            padL: parseFloat(hcs.paddingLeft),
            padR: parseFloat(hcs.paddingRight),
            gap: parseFloat(hcs.columnGap || hcs.gap),
            afterH: parseFloat(after.height),
            afterL: parseFloat(after.left),
            afterR: parseFloat(after.right),
            moreSize: [Math.round(more.getBoundingClientRect().width), Math.round(more.getBoundingClientRect().height)],
            tlSizes: tls.map((b) => [Math.round(b.getBoundingClientRect().width), Math.round(b.getBoundingClientRect().height)]),
            tlDots: tls.map((b) => Math.round(parseFloat(getComputedStyle(b, '::before').width))),
            titleFont: [tcs.fontSize, tcs.fontWeight, tcs.textOverflow, tcs.whiteSpace],
            activeTag: document.activeElement?.tagName,
            kbdCount: card.querySelectorAll('.lw-kbd-focus').length,
          }};
        }})()""")
        self.assertEqual(info['headH'], 36, info)
        self.assertEqual((info['padL'], info['padR'], info['gap']), (8, 6, 6), info)
        self.assertEqual((info['afterH'], info['afterL'], info['afterR']), (1, 8, 8), info)
        self.assertEqual(info['moreSize'], [32, 32], info)
        self.assertEqual(info['tlSizes'], [[24, 30], [24, 30], [24, 30]], info)
        self.assertEqual(info['tlDots'], [14, 14, 14], info)
        self.assertEqual(info['titleFont'], ['14px', '650', 'ellipsis', 'nowrap'], info)
        self.assertEqual((info['activeTag'], info['kbdCount']), ('IFRAME', 0), info)
        # Task #408 keyboard ring still appears on Shift+Tab.
        _key(c, 'Tab', 'Tab', 9, modifiers=8)
        c.wait_for(f"document.activeElement?.classList?.contains('lw-kbd-focus') && document.querySelector({k}).contains(document.activeElement)", timeout=4)
        _key(c, 'Escape', 'Escape', 27)
        c.wait_for(f"!document.querySelector({k}).classList.contains('is-expanded')", timeout=4)
        if width == 1440 and theme == 'light':
          # 300x200 Float fit check.
          self.click(c, self.card(w['id']) + ' .lw-tool[aria-label="Float widget"]')
          c.wait_for(f"document.querySelector({k}).classList.contains('is-floating')", timeout=4)
          fl = c.eval(f"""(() => {{
            const card = document.querySelector({k});
            card.style.width = '300px'; card.style.height = '200px';
            const head = card.querySelector('.lw-head');
            return {{ overflowX: head.scrollWidth > head.clientWidth + 1, h: Math.round(head.getBoundingClientRect().height) }};
          }})()""")
          self.assertFalse(fl['overflowX'], fl)
          self.assertLessEqual(fl['h'], 40, fl)
        self.clean(c)
        c.close()

    # Mobile, <=640 phone breakpoint, & coarse touch tablet: 320x568, 390x844, 639x844, 640x900, 768x1024.
    for width, height, theme, coarse in (
      (320, 568, 'light', True),
      (390, 844, 'dark', True),
      (639, 844, 'light', True),
      (640, 900, 'light', False),
      (768, 1024, 'dark', True),
    ):
      with self.subTest(vp=f'{width}x{height}', theme=theme, coarse=coarse):
        c = self._page_opts(width, height, theme=theme, coarse=coarse)
        self.open_conv(c)
        self.show(c, w['id'])
        if width < 640:
          c.wait_for(f"document.querySelector({k})?.dataset.state === 'card' && !!document.querySelector({k} + ' .lw-showall')", timeout=8)
          c.eval(f"document.querySelector({k} + ' .lw-showall').click(), true")
          c.wait_for(f"document.querySelector({k}).classList.contains('is-expanded')", timeout=4)
          self.ready(c, w['id'])
        else:
          self.ready(c, w['id'])
          self.click(c, self.card(w['id']) + ' .lw-tool[aria-label="Open full view"]')
          c.wait_for(f"document.querySelector({k}).classList.contains('is-expanded')", timeout=4)
        info = c.eval(f"""(() => {{
          const card = document.querySelector({k});
          const head = card.querySelector('.lw-head');
          const hcs = getComputedStyle(head);
          const btns = [...head.querySelectorAll('button.lw-tool')].filter((b) => !b.hidden && b.getClientRects().length);
          return {{
            headH: Math.round(head.getBoundingClientRect().height),
            padL: parseFloat(hcs.paddingLeft),
            padR: parseFloat(hcs.paddingRight),
            gap: parseFloat(hcs.columnGap || hcs.gap),
            boxes: btns.map((b) => [Math.round(b.getBoundingClientRect().width), Math.round(b.getBoundingClientRect().height)]),
            faces: btns.map((b) => [Math.round(parseFloat(getComputedStyle(b, '::before').width)), Math.round(parseFloat(getComputedStyle(b, '::before').height))]),
            overflowX: document.documentElement.scrollWidth > innerWidth + 1,
          }};
        }})()""")
        self.assertEqual(info['headH'], 46, info)
        self.assertEqual((info['padL'], info['padR'], info['gap']), (4, 4, 4), info)
        self.assertTrue(all(b == [44, 44] for b in info['boxes']), info)
        if width < 640:
          self.assertTrue(all(f == [34, 34] for f in info['faces']), info)
        self.assertFalse(info['overflowX'], info)
        self.clean(c)
        c.close()

  def test_02_custom_atrium_icon_on_more_btn_live_sync_and_guest_guard(self):
    # First confirm zero-pin Owner does NOT trigger atrium.js load.
    w1 = self.send_widget('dario', ACTION_HTML, 'live', title='CoverApp', summary='C', height_hint=140)
    w2 = self.send_widget('dario', ACTION_HTML, 'live', title='ContainApp', summary='K', height_hint=140)
    k1, k2 = json.dumps(self.card(w1['id'])), json.dumps(self.card(w2['id']))
    c0 = self._page_opts(1440, 900, theme='light', coarse=False)
    self.open_conv(c0)
    self.show(c0, w1['id'])
    self.ready(c0, w1['id'])
    self.assertTrue(c0.eval("typeof atriumUI === 'undefined' || atriumUI === null"))
    self.assertEqual(c0.eval(f"!!document.querySelector({k1} + ' .lw-more-icon')"), False)
    self.clean(c0)
    c0.close()

    # Upload cover + contain custom icons and pin both widgets.
    gate, orig_cls = _install_icon_gate(self.proxy)
    self.addCleanup(setattr, self.proxy.httpd, 'RequestHandlerClass', orig_cls)
    self.addCleanup(gate['release'].set)
    c = self._page_opts(1440, 900, theme='light', coarse=False)
    self.open_conv(c)
    sha_cov = self._upload_icon(c, b't409-cov', 'cover')
    sha_con = self._upload_icon(c, b't409-con', 'contain')
    self._pin(w1['id'], 'CoverApp', f'sha256:{sha_cov}')
    self._pin(w2['id'], 'ContainApp', f'sha256:{sha_con}')

    # Hold cover icon GET so default glyph remains until image load completes.
    gate['seen'].clear()
    gate['release'].clear()
    gate['hold_sha'] = sha_cov
    c.navigate(self.proxy.base + '/')
    c.wait_for("!!S.board", timeout=15)
    self.open_conv(c)
    self.show(c, w1['id'])
    self.show(c, w2['id'])
    c.wait_for(f"!!document.querySelector({k1} + ' .lw-tool[aria-label=\"More\"]')", timeout=8)
    c.wait_for(f"!!document.querySelector({k2} + ' .lw-more-icon[data-fit=\"contain\"] img')", timeout=8)
    self.assertTrue(gate['seen'].wait(8), 'cover icon GET did not hit gate')
    self.assertTrue(c.eval(f"!!document.querySelector({k1} + ' .lw-tool[aria-label=\"More\"] svg[data-icon=\"widget\"]')"))
    self.assertFalse(c.eval(f"!!document.querySelector({k1} + ' .lw-more-icon')"))
    gate['hold_sha'] = None
    gate['release'].set()
    c.wait_for(f"!!document.querySelector({k1} + ' .lw-more-icon[data-fit=\"cover\"] img')", timeout=8)

    # Check fixed slot sizes & fit rules (20px inline, 22px desktop Full View).
    inline_icons = c.eval(f"""(() => {{
      const read = (sel) => {{
        const s = document.querySelector(sel + ' .lw-more-icon');
        const img = s.querySelector('img');
        const cs = getComputedStyle(s);
        const ics = getComputedStyle(img);
        return {{ w: Math.round(s.getBoundingClientRect().width), h: Math.round(s.getBoundingClientRect().height),
          r: cs.borderRadius, fit: s.dataset.fit, objFit: ics.objectFit, alt: img.getAttribute('alt'),
          imgW: Math.round(img.getBoundingClientRect().width) }};
      }};
      return {{ cov: read({k1}), con: read({k2}) }};
    }})()""")
    self.assertEqual((inline_icons['cov']['w'], inline_icons['cov']['h'], inline_icons['cov']['r'], inline_icons['cov']['objFit'], inline_icons['cov']['alt']),
      (20, 20, '5px', 'cover', ''), inline_icons)
    self.assertEqual((inline_icons['con']['w'], inline_icons['con']['h'], inline_icons['con']['objFit'], inline_icons['con']['alt']),
      (20, 20, 'contain', ''), inline_icons)
    self.assertLessEqual(inline_icons['con']['imgW'], 15, inline_icons)

    # Live lyra:atrium-layout update swaps cover -> contain without stealing focus or resizing header.
    c.eval("document.getElementById('compose-body').focus(), true")
    head_h0 = c.eval(f"document.querySelector({k1} + ' .lw-head').getBoundingClientRect().height")
    layout = self.home.owner.call('GET', '/api/v1/atrium')
    item1 = next(x for x in layout['items'] if x['widget_message_id'] == w1['id'])
    self.home.owner.call('POST', '/api/v1/atrium/ops', {
      'expected_rev': layout['rev'],
      'ops': [{'op': 'set_icon', 'item_id': item1['id'], 'icon_ref': f'sha256:{sha_con}'}],
    })
    c.wait_for(f"!!document.querySelector({k1} + ' .lw-more-icon[data-fit=\"contain\"]')", timeout=8)
    self.assertEqual(c.eval("document.activeElement?.id"), 'compose-body')
    self.assertEqual(c.eval(f"document.querySelector({k1} + ' .lw-head').getBoundingClientRect().height"), head_h0)

    # Desktop Full View slot is 22x22 / 6px radius.
    self.click(c, self.card(w1['id']) + ' .lw-tool[aria-label="Open full view"]')
    c.wait_for(f"document.querySelector({k1}).matches('.is-expanded:popover-open')", timeout=4)
    fv_ic = c.eval(f"(() => {{ const s = document.querySelector({k1} + ' .lw-more-icon'); return [Math.round(s.getBoundingClientRect().width), getComputedStyle(s).borderRadius]; }})()")
    self.assertEqual(fv_ic, [22, '6px'], fv_ic)
    _key(c, 'Escape', 'Escape', 27)
    c.wait_for("document.activeElement?.tagName !== 'IFRAME'", timeout=4)
    _key(c, 'Escape', 'Escape', 27)
    c.wait_for(f"!document.querySelector({k1}).classList.contains('is-expanded')", timeout=4)

    # Unpin reverts silently to default glyph.
    layout2 = self.home.owner.call('GET', '/api/v1/atrium')
    self.home.owner.call('POST', '/api/v1/atrium/ops', {
      'expected_rev': layout2['rev'],
      'ops': [{'op': 'unpin', 'item_id': item1['id']}],
    })
    c.wait_for(f"!document.querySelector({k1} + ' .lw-more-icon') && !!document.querySelector({k1} + ' .lw-tool[aria-label=\"More\"] svg[data-icon=\"widget\"]')", timeout=8)

    # Broken icon GET (fresh uncached sha) falls back silently to default glyph.
    sha_bad = self._upload_icon(c, b't409-bad', 'cover')
    gate['fail_seen'].clear()
    gate['fail_sha'] = sha_bad
    self._pin(w1['id'], 'BrokenCov', f'sha256:{sha_bad}')
    self.assertTrue(gate['fail_seen'].wait(8), 'broken icon GET did not hit 500 gate')
    c.wait_for(f"!!document.querySelector({k1} + ' .lw-tool[aria-label=\"More\"] svg[data-icon=\"widget\"]')", timeout=8)
    time.sleep(0.25)
    self.assertFalse(c.eval(f"!!document.querySelector({k1} + ' .lw-more-icon')"))
    self.clean(c, ('status of 500',))
    gate['fail_sha'] = None
    c.close()

    # Mobile 390x844 slot is 24x24 / 6px radius.
    m = self._page_opts(390, 844, theme='dark', coarse=True)
    self.open_conv(m)
    self.show(m, w2['id'])
    m.wait_for(f"!!document.querySelector({k2} + ' .lw-more-icon[data-fit=\"contain\"] img')", timeout=8)
    mob_ic = m.eval(f"(() => {{ const s = document.querySelector({k2} + ' .lw-more-icon'); return [Math.round(s.getBoundingClientRect().width), getComputedStyle(s).borderRadius]; }})()")
    self.assertEqual(mob_ic, [24, '6px'], mob_ic)
    self.clean(m)
    m.close()

    # Guest skips Atrium icon lookup completely (zero 404/401 console errors).
    alice = self.home.seed_guests()['people']['alice']
    gproxy = board.QAProxy(self.home, browser_auth=True)
    self.addCleanup(gproxy.close)
    g = self.page(base=gproxy.base, cookie=alice[0].cookie)
    self.open_conv(g)
    self.show(g, w2['id'])
    self.ready(g, w2['id'])
    self.assertFalse(g.eval(f"!!document.querySelector({k2} + ' .lw-more-icon')"))
    self.clean(g)
    g.close()

  def test_03_widget_menu_primary_details_keyboard_and_placement(self):
    owner_id = self.home.app.db.one("SELECT id FROM principals WHERE kind='owner'")[0]
    w = self.send_widget('dario', ACTION_HTML, 'live', title='Menu409', summary='M', height_hint=140,
      public={'v': 1}, private_states={str(owner_id): {'note': 'secret'}}, quiet_actions=True)
    self.home.owner.call('PATCH', f'/api/v1/messages/{w["id"]}/widget', {'expected_rev': 1, 'public': {'v': 2}})
    k = json.dumps(self.card(w['id']))
    c = self._page_opts(1440, 900, theme='light', coarse=False)
    self.open_conv(c)
    self.show(c, w['id'])
    self.ready(c, w['id'])
    c.wait_for(f"!!document.querySelector({k})?._lw?.state?.can_view_audit", timeout=8)

    # Open menu: width <= 264px, Rename… in Primary, Details collapsed, secondary items hidden.
    aria_audit_js = """(() => {
      const m = document.querySelector('.lw-menu');
      const allowed = new Set(['menuitem', 'separator', 'group', 'none']);
      const bad = [];
      const walk = (node) => {
        for (const ch of node.children) {
          if (ch.hidden || ch.closest('[hidden]') || ch.getAttribute('aria-hidden') === 'true') continue;
          const r = ch.getAttribute('role');
          if (!allowed.has(r)) bad.push({ tag: ch.tagName, cls: ch.className, role: r });
          if (r === 'group' || r === 'none') walk(ch);
        }
      };
      walk(m);
      const db = m.querySelector('.lw-menu-details-btn');
      const descId = db.getAttribute('aria-describedby');
      const descEl = descId ? document.getElementById(descId) : null;
      return {
        menuRole: m.getAttribute('role'),
        bad,
        descId,
        descHidden: descEl ? descEl.getAttribute('aria-hidden') : null,
        descText: descEl ? descEl.textContent.trim() : '',
      };
    })()"""
    self.click(c, self.card(w['id']) + ' .lw-tool[aria-label="More"]')
    c.wait_for("!!document.querySelector('.lw-menu .lw-menu-details-btn')", timeout=4)
    closed = c.eval("""(() => {
      const m = document.querySelector('.lw-menu');
      const mr = m.getBoundingClientRect();
      const vis = [...m.querySelectorAll('button[role="menuitem"]')].filter((b) => !b.closest('[hidden]'))
        .map((b) => b.textContent.replace('▸', '').trim());
      return { w: Math.round(mr.width), vis, exp: m.querySelector('.lw-menu-details-btn').getAttribute('aria-expanded') };
    })()""")
    closed_aria = c.eval(aria_audit_js)
    self.assertEqual((closed_aria['menuRole'], closed_aria['bad']), ('menu', []), closed_aria)
    self.assertEqual(closed_aria['descHidden'], 'true', closed_aria)
    for needle in ('Actions go to Dario', 'Private to you', 'Updated', 'Edited by'):
      self.assertIn(needle, closed_aria['descText'], closed_aria)
    self.assertLessEqual(closed['w'], 264, closed)
    self.assertEqual(closed['exp'], 'false', closed)
    self.assertIn('Rename…', closed['vis'], closed)
    self.assertIn('Pin to Atrium', closed['vis'], closed)
    self.assertIn('Details', closed['vis'], closed)
    for sec in ('Reload widget', 'Copy link', 'Collaborators…', 'Widget Bot…', 'History', 'View as text'):
      self.assertNotIn(sec, closed['vis'], closed)

    # ArrowDown / End skip hidden secondary items and passive rows; ArrowRight expands Details.
    _key(c, 'End', 'End', 35)
    c.wait_for("document.activeElement?.classList?.contains('lw-menu-details-btn')", timeout=3)
    _key(c, 'ArrowRight', 'ArrowRight', 39)
    c.wait_for("document.querySelector('.lw-menu .lw-menu-details-btn')?.getAttribute('aria-expanded') === 'true'", timeout=3)
    opened = c.eval("""(() => {
      const m = document.querySelector('.lw-menu');
      const mr = m.getBoundingClientRect();
      const meta = [...m.querySelectorAll('.lw-menu-meta-row')].map((x) => x.textContent.trim());
      const vis = [...m.querySelectorAll('button[role="menuitem"]')].filter((b) => !b.closest('[hidden]'))
        .map((b) => b.textContent.replace('▸', '').trim());
      return { inView: mr.top >= 6 && mr.bottom <= innerHeight - 6, meta, vis };
    })()""")
    opened_aria = c.eval(aria_audit_js)
    self.assertEqual((opened_aria['menuRole'], opened_aria['bad']), ('menu', []), opened_aria)
    self.assertEqual(opened_aria['descHidden'], 'true', opened_aria)
    self.assertTrue(opened['inView'], opened)
    meta_text = ' | '.join(opened['meta'])
    for needle in ('Actions go to Dario', 'Private to you', 'Updated', 'Edited by'):
      self.assertIn(needle, meta_text, meta_text)
    for sec in ('Reload widget', 'Copy link', 'Collaborators…', 'Widget Bot…', 'History', 'View as text'):
      self.assertIn(sec, opened['vis'], opened)

    # ArrowLeft collapses Details and focuses Details button; Escape x2 closes Details first then menu -> More.
    _key(c, 'ArrowDown', 'ArrowDown', 40)
    c.wait_for("document.activeElement?.textContent?.trim() === 'Reload widget'", timeout=3)
    _key(c, 'ArrowLeft', 'ArrowLeft', 37)
    c.wait_for("document.activeElement?.classList?.contains('lw-menu-details-btn') && document.activeElement.getAttribute('aria-expanded') === 'false'", timeout=3)
    _key(c, 'Enter', 'Enter', 13, text='\r')
    c.wait_for("document.querySelector('.lw-menu .lw-menu-details-btn')?.getAttribute('aria-expanded') === 'true'", timeout=3)
    _key(c, ' ', 'Space', 32, text=' ')
    c.wait_for("document.querySelector('.lw-menu .lw-menu-details-btn')?.getAttribute('aria-expanded') === 'false'", timeout=3)
    _key(c, 'Enter', 'Enter', 13, text='\r')
    c.wait_for("document.querySelector('.lw-menu .lw-menu-details-btn')?.getAttribute('aria-expanded') === 'true'", timeout=3)
    _key(c, 'Escape', 'Escape', 27)
    c.wait_for("!!document.querySelector('.lw-menu') && document.activeElement?.classList?.contains('lw-menu-details-btn') && document.activeElement.getAttribute('aria-expanded') === 'false'", timeout=3)
    _key(c, 'Escape', 'Escape', 27)
    c.wait_for("!document.querySelector('.lw-menu') && document.activeElement?.getAttribute('aria-label') === 'More'", timeout=3)
    self.clean(c)
    c.close()

    # 320px width cap & 44px touch rows.
    m = self._page_opts(320, 568, theme='dark', coarse=True)
    self.open_conv(m)
    self.show(m, w['id'])
    m.wait_for(f"document.querySelector({k})?.dataset.state === 'card'", timeout=8)
    self.click(m, self.card(w['id']) + ' .lw-tool[aria-label="More"]')
    m.wait_for("!!document.querySelector('.lw-menu .lw-menu-details-btn')", timeout=4)
    mob = m.eval("""(() => {
      const m = document.querySelector('.lw-menu');
      const rows = [...m.querySelectorAll('button[role="menuitem"]')].filter((b) => !b.closest('[hidden]'));
      return { w: Math.round(m.getBoundingClientRect().width), minRowH: Math.min(...rows.map((b) => Math.round(b.getBoundingClientRect().height))) };
    })()""")
    self.assertLessEqual(mob['w'], 264, mob)
    self.assertGreaterEqual(mob['minRowH'], 44, mob)
    self.clean(m)
    m.close()

    # Scrollable expanded menu (short viewport + scrollable chat): ArrowDown/ArrowUp/Home/End/ArrowLeft
    # keep the focused item inside .lw-menu with 0px chat/window scroll delta.
    for i in range(14):
      self.home.owner.call('POST', f'/api/v1/conversations/{self.conv}/messages',
        {'body': f'Scroll filler message {i} for Task #409 R2 menu reveal verification.'})
    sc = self._page_opts(320, 420, theme='light', coarse=True)
    self.open_conv(sc)
    self.show(sc, w['id'])
    sc.wait_for(f"document.querySelector({k})?.dataset.state === 'card'", timeout=8)
    sc.eval(f"""(() => {{
      const box = document.getElementById('messages');
      const card = document.querySelector({k});
      box.scrollTop = Math.max(10, box.scrollTop - 120);
      if (card.getBoundingClientRect().top < 40 || card.getBoundingClientRect().top > 180) {{
        box.scrollTop += card.getBoundingClientRect().top - 90;
      }}
      return true;
    }})()""")
    self.click(sc, self.card(w['id']) + ' .lw-tool[aria-label="More"]')
    sc.wait_for("!!document.querySelector('.lw-menu .lw-menu-details-btn')", timeout=4)
    _key(sc, 'End', 'End', 35)
    sc.wait_for("document.activeElement?.classList?.contains('lw-menu-details-btn')", timeout=3)
    _key(sc, 'ArrowRight', 'ArrowRight', 39)
    sc.wait_for("document.querySelector('.lw-menu .lw-menu-details-btn')?.getAttribute('aria-expanded') === 'true'", timeout=3)
    menu_state_js = """(() => {
      const m = document.querySelector('.lw-menu');
      const box = document.getElementById('messages');
      const mr = m.getBoundingClientRect();
      const ae = document.activeElement;
      const ar = ae && m.contains(ae) ? ae.getBoundingClientRect() : null;
      return {
        scrollH: m.scrollHeight, clientH: m.clientHeight, menuTop: Math.round(m.scrollTop),
        msgTop: Math.round(box.scrollTop), winY: Math.round(window.scrollY),
        inMenu: !!ar && ar.top >= mr.top - 1 && ar.bottom <= mr.bottom + 1,
        label: ae ? ae.textContent.replace('▸', '').trim() : '',
        count: [...m.querySelectorAll('button[role="menuitem"]:not(:disabled)')].filter((b) => !b.closest('[hidden]')).length,
      };
    })()"""
    st0 = sc.eval(menu_state_js)
    self.assertGreater(st0['scrollH'], st0['clientH'] + 20, st0)
    self.assertGreater(st0['msgTop'], 0, st0)
    msg_top0, win_y0 = st0['msgTop'], st0['winY']
    # End scrolls menu down and keeps last item inside menu bounds without moving chat/window.
    _key(sc, 'End', 'End', 35)
    st_end = sc.eval(menu_state_js)
    self.assertTrue(st_end['inMenu'], st_end)
    self.assertGreater(st_end['menuTop'], 0, st_end)
    self.assertEqual((st_end['msgTop'], st_end['winY']), (msg_top0, win_y0), st_end)
    # Home scrolls menu back to top (within margin).
    _key(sc, 'Home', 'Home', 36)
    st_home = sc.eval(menu_state_js)
    self.assertTrue(st_home['inMenu'], st_home)
    self.assertLessEqual(st_home['menuTop'], 4, st_home)
    self.assertEqual((st_home['msgTop'], st_home['winY']), (msg_top0, win_y0), st_home)
    # Step ArrowDown through every item, then ArrowUp back to top.
    for _ in range(st0['count']):
      _key(sc, 'ArrowDown', 'ArrowDown', 40)
      cur = sc.eval(menu_state_js)
      self.assertTrue(cur['inMenu'], cur)
      self.assertEqual((cur['msgTop'], cur['winY']), (msg_top0, win_y0), cur)
    for _ in range(st0['count'] - 1):
      _key(sc, 'ArrowUp', 'ArrowUp', 38)
      cur = sc.eval(menu_state_js)
      self.assertTrue(cur['inMenu'], cur)
      self.assertEqual((cur['msgTop'], cur['winY']), (msg_top0, win_y0), cur)
    # Jump to bottom item and press ArrowLeft to collapse Details and reveal Details button.
    _key(sc, 'End', 'End', 35)
    _key(sc, 'ArrowLeft', 'ArrowLeft', 37)
    st_left = sc.eval(menu_state_js)
    self.assertEqual(st_left['label'], 'Details', st_left)
    self.assertTrue(st_left['inMenu'], st_left)
    self.assertEqual((st_left['msgTop'], st_left['winY']), (msg_top0, win_y0), st_left)
    self.clean(sc)
    sc.close()

    # Guest omits Pin/Rename/Collaborators/Widget Bot.
    alice = self.home.seed_guests()['people']['alice']
    gproxy = board.QAProxy(self.home, browser_auth=True)
    self.addCleanup(gproxy.close)
    g = self.page(base=gproxy.base, cookie=alice[0].cookie)
    self.open_conv(g)
    self.show(g, w['id'])
    self.ready(g, w['id'])
    self.click(g, self.card(w['id']) + ' .lw-tool[aria-label="More"]')
    g.wait_for("!!document.querySelector('.lw-menu .lw-menu-details-btn')", timeout=4)
    g.eval("document.querySelector('.lw-menu .lw-menu-details-btn').click(), true")
    g_items = g.eval("[...document.querySelectorAll('.lw-menu button[role=\"menuitem\"]')].map((b) => b.textContent.replace('▸','').trim())")
    for forbid in ('Pin to Atrium', 'Rename…', 'Pin message', 'Collaborators…', 'Widget Bot…'):
      self.assertNotIn(forbid, g_items, g_items)
    self.clean(g)
    g.close()

  def test_04_exception_only_strip_sr_live_edited_byline_and_privacy_lock(self):
    owner_id = self.home.app.db.one("SELECT id FROM principals WHERE kind='owner'")[0]
    w = self.send_widget('dario', ACTION_HTML, 'live', title='Strip409', summary='S', height_hint=150,
      public={'n': 0}, private_states={str(owner_id): {'p': 'mine'}})
    self.home.owner.call('PATCH', f'/api/v1/messages/{w["id"]}/widget', {'expected_rev': 1, 'public': {'n': 1}})
    k = json.dumps(self.card(w['id']))
    c = self._page_opts(1440, 900, theme='light', coarse=False)
    self.open_conv(c)
    self.show(c, w['id'])
    self.ready(c, w['id'])
    c.wait_for(f"(() => {{ const card = document.querySelector({k}); const fr = card.querySelector('iframe'); const b = card.querySelector('.lw-body'); return !!(fr.style.height && b.style.height) && Math.round(fr.getBoundingClientRect().height) === Math.round(parseFloat(fr.style.height)) && Math.round(b.getBoundingClientRect().height) === Math.round(parseFloat(b.style.height)); }})()", timeout=5)

    # Routine state: .lw-strip is hidden (0px), .lw-private is minimal 20x20 lock icon; Task #440: no .lw-edited line, the
    # editor's name lives on in Details (the card's model).
    routine = c.eval(f"""(() => {{
      const card = document.querySelector({k});
      const strip = card.querySelector('.lw-strip');
      const live = card.querySelector('.lw-status-live');
      const ed = card.querySelector('.lw-edited');
      const pv = card.querySelector('.lw-private');
      return {{
        stripHidden: strip.hidden, stripH: strip.offsetHeight,
        hasLive: !!live && live.classList.contains('sr-only') && live.getAttribute('role') === 'status',
        edLine: !!ed, edText: card._lw.editedText || '',
        pvHidden: pv.hidden, pvRole: pv.getAttribute('role'), pvLbl: pv.getAttribute('aria-label'),
        pvW: Math.round(pv.getBoundingClientRect().width), pvTxt: pv.textContent.trim(),
        cardH: Math.round(card.getBoundingClientRect().height),
      }};
    }})()""")
    self.assertTrue(routine['stripHidden'] and routine['stripH'] == 0 and routine['hasLive'], routine)
    self.assertFalse(routine['edLine'], routine)
    self.assertTrue(routine['edText'].startswith('Edited by '), routine)
    self.assertEqual((routine['pvHidden'], routine['pvRole'], routine['pvLbl'], routine['pvW'], routine['pvTxt']),
      (False, 'img', 'Private to you', 20, ''), routine)

    # Inline exception state (offline) overlays at top of body directly below .lw-head with 0px card height delta and names recipient.
    c.eval("S.conn.up = false; widgetsUI.connection(false); true")
    c.wait_for(f"!document.querySelector({k} + ' .lw-strip').hidden", timeout=4)
    off = c.eval(f"""(() => {{
      const card = document.querySelector({k});
      const s = card.querySelector('.lw-strip');
      const h = card.querySelector('.lw-head');
      const ed = card.querySelector('.lw-edited');
      const sr = s.getBoundingClientRect(), hr = h.getBoundingClientRect(), er = ed ? ed.getBoundingClientRect() : null;
      return {{ pos: getComputedStyle(s).position, cls: s.className, text: s.textContent,
        h: Math.round(sr.height), cardH: Math.round(card.getBoundingClientRect().height),
        topGap: Math.round(Math.abs(sr.top - hr.bottom)),
        ovHead: sr.top < hr.bottom - 1 && sr.bottom > hr.top + 1,
        ovEdited: !!er && sr.bottom > er.top + 1 && sr.top < er.bottom - 1 }};
    }})()""")
    self.assertEqual(off['pos'], 'absolute', off)
    self.assertIn('warn', off['cls'], off)
    self.assertIn('Dario', off['text'], off)
    self.assertGreaterEqual(off['h'], 32, off)
    self.assertLessEqual(off['topGap'], 1, off)
    self.assertFalse(off['ovHead'] or off['ovEdited'], off)
    self.assertEqual(off['cardH'], routine['cardH'], off)
    c.eval("S.conn.up = true; widgetsUI.connection(true); true")
    c.wait_for(f"document.querySelector({k} + ' .lw-strip').hidden", timeout=4)

    # Full View: iframe fills innerHeight - headH - editedH when routine; refits for error strip and restores on Dismiss.
    self.click(c, self.card(w['id']) + ' .lw-tool[aria-label="Open full view"]')
    c.wait_for(f"document.querySelector({k}).matches('.is-expanded:popover-open')", timeout=4)
    c.wait_for(f"(() => {{ const card = document.querySelector({k}); const want = Math.round(innerHeight - card.querySelector('.lw-head').offsetHeight - (card.querySelector('.lw-edited')?.offsetHeight || 0)); return Math.round(card.querySelector('iframe').getBoundingClientRect().height) === want; }})()", timeout=5)
    c.eval(f"(() => {{ const card = document.querySelector({k}); card._lw.problem = 'Rejected probe'; card._lw.reconnecting = false; widgetsUI.connection(true); return true; }})()")
    c.wait_for(f"!!document.querySelector({k} + ' .lw-strip.error button')", timeout=4)
    c.wait_for(f"(() => {{ const card = document.querySelector({k}); const s = card.querySelector('.lw-strip'); const want = Math.round(innerHeight - card.querySelector('.lw-head').offsetHeight - (card.querySelector('.lw-edited')?.offsetHeight || 0) - s.offsetHeight); return Math.round(card.querySelector('iframe').getBoundingClientRect().height) === want; }})()", timeout=5)
    err_info = c.eval(f"(() => {{ const card = document.querySelector({k}); const s = card.querySelector('.lw-strip'); const want = Math.round(innerHeight - card.querySelector('.lw-head').offsetHeight - (card.querySelector('.lw-edited')?.offsetHeight || 0) - s.offsetHeight); return {{ text: s.textContent, pos: getComputedStyle(s).position, frH: Math.round(card.querySelector('iframe').getBoundingClientRect().height), want }}; }})()")
    self.assertEqual(err_info['pos'], 'static', err_info)
    self.assertIn('Rejected probe', err_info['text'], err_info)
    self.assertIn('Dario', err_info['text'], err_info)
    self.assertEqual(err_info['frH'], err_info['want'], err_info)
    self.click(c, self.card(w['id']) + ' .lw-strip button')
    c.wait_for(f"document.querySelector({k} + ' .lw-strip').hidden", timeout=4)
    c.wait_for(f"(() => {{ const card = document.querySelector({k}); const want = Math.round(innerHeight - card.querySelector('.lw-head').offsetHeight - (card.querySelector('.lw-edited')?.offsetHeight || 0)); return Math.round(card.querySelector('iframe').getBoundingClientRect().height) === want; }})()", timeout=5)
    self.clean(c)
    c.close()

    # 320x568 mobile inline exception states: native phone card flows .lw-strip cleanly below card without covering header or Open.
    m = self._page_opts(320, 568, theme='light', coarse=True)
    self.open_conv(m)
    self.show(m, w['id'])
    m.wait_for(f"document.querySelector({k})?.dataset.state === 'card'", timeout=8)
    m.wait_for(f"!!document.querySelector({k} + ' .lw-showall')", timeout=6)
    probe_320_js = f"""(() => {{
      const card = document.querySelector({k});
      const s = card.querySelector('.lw-strip');
      const h = card.querySelector('.lw-head');
      const more = card.querySelector('.lw-tool[aria-label="More"]');
      const sa = card.querySelector('.lw-showall');
      const ed = card.querySelector('.lw-edited');
      const ov = (a, b) => !!(a && b && a.left < b.right - 0.5 && a.right > b.left + 0.5 && a.top < b.bottom - 0.5 && a.bottom > b.top + 0.5);
      const hitOk = (node) => {{
        if (!node) return false;
        node.scrollIntoView({{ block: 'center', behavior: 'instant' }});
        const r = node.getBoundingClientRect();
        const hit = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
        return !!hit && (hit === node || node.contains(hit));
      }};
      const sr = s.getBoundingClientRect(), hr = h.getBoundingClientRect();
      const mr = more.getBoundingClientRect();
      const sar = sa && !sa.hidden ? sa.getBoundingClientRect() : null;
      const edr = ed && !ed.hidden ? ed.getBoundingClientRect() : null;
      return {{
        pos: getComputedStyle(s).position,
        isFlow: card.classList.contains('is-strip-flow'),
        belowHead: sr.top >= hr.bottom - 1,
        ovMore: ov(sr, mr), ovShowAll: ov(sr, sar), ovEdited: ov(sr, edr),
        moreHit: hitOk(more), showAllHit: sar ? hitOk(sa) : true,
      }};
    }})()"""
    # Native phone card (Task #475): .lw-strip flows cleanly in normal flow (.is-strip-flow) for offline + rejected error.
    m.eval("S.conn.up = false; widgetsUI.connection(false); true")
    m.wait_for(f"!document.querySelector({k} + ' .lw-strip').hidden", timeout=4)
    mob_off = m.eval(probe_320_js)
    self.assertEqual((mob_off['pos'], mob_off['isFlow']), ('static', True), mob_off)
    self.assertFalse(mob_off['ovMore'] or mob_off['ovShowAll'] or mob_off['ovEdited'], mob_off)
    self.assertTrue(mob_off['moreHit'] and mob_off['showAllHit'] and mob_off['belowHead'], mob_off)

    m.eval(f"(() => {{ const card = document.querySelector({k}); S.conn.up = true; card._lw.problem = 'Rejected mobile probe'; card._lw.reconnecting = false; widgetsUI.connection(false); return true; }})()")
    m.wait_for(f"!!document.querySelector({k} + ' .lw-strip.error button')", timeout=4)
    mob_err = m.eval(probe_320_js)
    self.assertFalse(mob_err['ovMore'] or mob_err['ovShowAll'] or mob_err['ovEdited'], mob_err)
    self.assertTrue(mob_err['moreHit'] and mob_err['showAllHit'] and mob_err['belowHead'], mob_err)
    self.click(m, self.card(w['id']) + ' .lw-strip button')
    m.wait_for(f"document.querySelector({k} + ' .lw-strip').hidden", timeout=4)

    # Short inline body (80px) with Show all visible falls back to normal flow (.is-strip-flow).
    m.eval(f"(() => {{ const card = document.querySelector({k}); card.querySelector('.lw-body').style.height = '80px'; card._lw.problem = 'Rejected short'; card._lw.reconnecting = false; widgetsUI.connection(false); return true; }})()")
    m.wait_for(f"document.querySelector({k}).classList.contains('is-strip-flow')", timeout=4)
    mob_short = m.eval(probe_320_js)
    self.assertEqual((mob_short['pos'], mob_short['isFlow']), ('static', True), mob_short)
    self.assertFalse(mob_short['ovMore'] or mob_short['ovShowAll'] or mob_short['ovEdited'], mob_short)
    self.assertTrue(mob_short['moreHit'] and mob_short['showAllHit'] and mob_short['belowHead'], mob_short)

    # Collapsed card at 320x568 keeps .lw-strip in normal flow below .lw-head; More stays clickable.
    self.click(m, self.card(w['id']) + ' .lw-tool[aria-label="More"]')
    m.wait_for("!!document.querySelector('.lw-menu .ctx-item')", timeout=4)
    m.eval("[...document.querySelectorAll('.lw-menu .ctx-item')].find((b) => b.textContent.trim() === 'Collapse widget').click(), true")
    m.wait_for(f"document.querySelector({k}).classList.contains('is-collapsed')", timeout=4)
    for mode in ('offline', 'error'):
      if mode == 'offline':
        m.eval("S.conn.up = false; widgetsUI.connection(false); true")
        m.wait_for(f"!!document.querySelector({k} + ' .lw-strip.warn:not([hidden])')", timeout=4)
      else:
        m.eval(f"(() => {{ const card = document.querySelector({k}); S.conn.up = true; card._lw.problem = 'Rejected collapsed'; widgetsUI.connection(false); return true; }})()")
        m.wait_for(f"!!document.querySelector({k} + ' .lw-strip.error:not([hidden])')", timeout=4)
      col = m.eval(probe_320_js)
      self.assertEqual((col['pos'], col['isFlow']), ('static', False), (mode, col))
      self.assertTrue(col['belowHead'] and not col['ovMore'] and col['moreHit'], (mode, col))
    self.click(m, self.card(w['id']) + ' .lw-tool[aria-label="More"]')
    m.wait_for("!!document.querySelector('.lw-menu .lw-menu-details-btn')", timeout=4)
    self.clean(m)
    m.close()

  def test_05_collaborators_toggle_switch(self):
    w = self.send_widget('dario', ACTION_HTML, 'live', title='Collab409', summary='C', height_hint=140, public={})
    for width, height, coarse in ((1440, 900, False), (390, 844, True)):
      with self.subTest(vp=f'{width}x{height}'):
        c = self._page_opts(width, height, theme='light', coarse=coarse)
        self.open_conv(c)
        self.show(c, w['id'])
        if width < 640:
          c.wait_for(f"document.querySelector({json.dumps(self.card(w['id']))})?.dataset.state === 'card' && !!document.querySelector({json.dumps(self.card(w['id']))})?._lw?.state", timeout=8)
        else:
          self.ready(c, w['id'])
        self.click(c, self.card(w['id']) + ' .lw-tool[aria-label="More"]')
        c.wait_for("!!document.querySelector('.lw-menu .lw-menu-details-btn')", timeout=4)
        c.eval("document.querySelector('.lw-menu .lw-menu-details-btn').click(), true")
        c.wait_for("!!document.querySelector('.lw-menu .lw-menu-details:not([hidden])')", timeout=4)
        c.eval("[...document.querySelectorAll('.lw-menu .ctx-item')].find((b) => b.textContent === 'Collaborators…').click(), true")
        c.wait_for("!!document.querySelector('dialog.lw-dlg .lw-collab-everyone')", timeout=6)
        sw = c.eval("""(() => {
          const b = document.querySelector('dialog.lw-dlg .lw-collab-everyone');
          return {
            tag: b.tagName, role: b.getAttribute('role'),
            checked: b.getAttribute('aria-checked'),
            hasPill: !!b.querySelector('.notify-switch'),
            hasCheckbox: !!document.querySelector('dialog.lw-dlg input[type="checkbox"]'),
            h: Math.round(b.getBoundingClientRect().height),
          };
        })()""")
        self.assertEqual((sw['tag'], sw['role'], sw['hasPill'], sw['hasCheckbox']), ('BUTTON', 'switch', True, False), sw)
        if width < 640:
          self.assertGreaterEqual(sw['h'], 44, sw)
          self.clean(c)
          c.close()
          continue
        init_chk = sw['checked']
        want_next = 'false' if init_chk == 'true' else 'true'
        # Toggle via click -> Space -> Enter -> click (ends at want_next and Save enabled).
        self.click(c, 'dialog.lw-dlg .lw-collab-everyone')
        self.assertEqual(c.eval("document.querySelector('dialog.lw-dlg .lw-collab-everyone').getAttribute('aria-checked')"), want_next)
        _key(c, ' ', 'Space', 32, text=' ')
        self.assertEqual(c.eval("document.querySelector('dialog.lw-dlg .lw-collab-everyone').getAttribute('aria-checked')"), init_chk)
        _key(c, 'Enter', 'Enter', 13, text='\r')
        self.assertEqual(c.eval("document.querySelector('dialog.lw-dlg .lw-collab-everyone').getAttribute('aria-checked')"), want_next)
        self.assertFalse(c.eval("document.querySelector('dialog.lw-dlg .lw-dlg-foot .primary').disabled"))
        self.click(c, 'dialog.lw-dlg .lw-dlg-foot .primary')
        c.wait_for("!document.querySelector('dialog.lw-dlg')", timeout=6)
        self.assertEqual(self.home.owner.call('GET', f'/api/v1/messages/{w["id"]}/widget/collaborators')['everyone'], want_next == 'true')
        self.clean(c)
        c.close()


if __name__ == '__main__':
  unittest.main()
