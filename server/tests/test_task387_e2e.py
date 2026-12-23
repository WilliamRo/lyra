"""Unit + isolated headless Chromium E2E tests for Task #387:
Atrium App-Icon Visual Redesign — Direction B (Layered depth / Enamel).
Covers:
  - All 12 OKLCH tones (--t1, --t2, --t3) in Light & Dark, worst-case 28% gradient
    white-glyph WCAG contrast (>= 3.26 Light / >= 3.68 Dark), zero backdrop-filter, zero raster URLs
  - 34x34px top-bar tiles (20px glyph, stroke 2.2) & 54x54px picker/popover tiles (31px glyph, stroke 2.1)
  - Frosted raised folder tiles (4px/2.5px at 34px w/ 0 mini SVGs; 7px/4px at 54px w/ 12px mini SVGs stroke 2.4)
  - Ended tile saturate(0.3) + opacity 0.8 and 2px background-colored badge rings
  - Desktop 42x40px cells preserving 56px header, phone 44x44px cells, activity-dot non-overlap
  - Mobile 320px/360px single collection button (Arrange Done/Remove in sheet, zero overflow) & 390px expansion
  - Keyboard ArrowRight/Enter/Escape & touch tap activation, 0/0 JS/CSP errors
"""

import os
from pathlib import Path
import re
import sys
import time
import unittest

TESTS = Path(__file__).resolve().parent
STATIC = TESTS.parent / 'lyra_server' / 'static'
for _p in (TESTS.parent, TESTS, TESTS / 'js'):
  if str(_p) not in sys.path:
    sys.path.insert(0, str(_p))

import qa_board as board  # noqa: E402
from cdp import Chrome  # noqa: E402

FROZEN_TONES = {
  'slate':    (('#8290B3', '#6F7EA3', '#5B698E'), ('#7987AA', '#67759A', '#536185')),
  'ink':      (('#5C8EED', '#457AE0', '#3064CA'), ('#5384E2', '#3C71D5', '#275BC0')),
  'dusk':     (('#8C7FE8', '#7B6ADA', '#6754C4'), ('#8376DD', '#7261D0', '#5F4BBA')),
  'plum':     (('#B772C2', '#A75CB3', '#92469E'), ('#AE69B9', '#9E53A9', '#883D94')),
  'rose':     (('#DB647F', '#CC4B6C', '#B53258'), ('#D15A76', '#C14163', '#AA274F')),
  'clay':     (('#D76F45', '#C85827', '#B14101'), ('#CD663C', '#BE4F1C', '#A73700')),
  'ochre':    (('#C98723', '#B97300', '#A35D00'), ('#BF7E13', '#AF6A00', '#9A5400')),
  'olive':    (('#90A044', '#7E8F22', '#6A7900'), ('#87973A', '#758513', '#627000')),
  'sage':     (('#54A56D', '#399358', '#1A7E43'), ('#4B9B64', '#2E8A50', '#08753B')),
  'teal':     (('#39A49C', '#00928A', '#007D76'), ('#2C9A92', '#008981', '#00746D')),
  'harbour':  (('#1EA0C3', '#008EB4', '#00799E'), ('#0396B9', '#0085AA', '#007095')),
  'graphite': (('#8F9193', '#7D7F81', '#696A6D'), ('#86888A', '#747678', '#606264')),
}


def _hex_to_rgb(h):
  h = h.lstrip('#')
  return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))


def _rel_lum(rgb):
  def _lin(v):
    c = v / 255.0
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4
  r, g, b = rgb
  return 0.2126 * _lin(r) + 0.7152 * _lin(g) + 0.0722 * _lin(b)


def _contrast_white(rgb):
  return 1.05 / (_rel_lum(rgb) + 0.05)


def _lerp_rgb(a, b, t):
  return tuple(a[i] + (b[i] - a[i]) * t for i in range(3))


def _key(c, typ, key, code, vk, modifiers=0):
  params = {
    'type': typ, 'key': key, 'code': code, 'windowsVirtualKeyCode': vk,
    'nativeVirtualKeyCode': vk, 'modifiers': modifiers,
  }
  if typ == 'keyDown' and key == 'Enter':
    params['text'] = '\r'
    params['unmodifiedText'] = '\r'
  c.send('Input.dispatchKeyEvent', params)


def _press(c, key, code, vk, modifiers=0):
  _key(c, 'keyDown', key, code, vk, modifiers)
  _key(c, 'keyUp', key, code, vk, modifiers)


class Task387AtriumPaletteUnitTests(unittest.TestCase):
  """Fast non-browser checks for Direction B CSS tokens, contrast, and asset hygiene."""

  def test_all_12_tones_contrast_and_pure_css_hygiene(self):
    css = (STATIC / 'atrium.css').read_text(encoding='utf-8')
    self.assertNotIn('backdrop-filter', css, 'Direction B must not use backdrop-filter')
    self.assertIsNone(re.search(r'url\s*\(', css), 'Direction B must not embed raster assets')

    for tone, (light_stops, dark_stops) in FROZEN_TONES.items():
      m = re.search(rf'\[data-tone="{tone}"\]\s*\{{([^}}]+)\}}', css)
      self.assertIsNotNone(m, f'missing tone rule for {tone}')
      body = m.group(1)
      for idx in range(3):
        tok = f'--t{idx + 1}: light-dark({light_stops[idx]}, {dark_stops[idx]})'
        self.assertIn(tok, body, f'{tone} missing {tok}')

      # White-glyph contrast at 28% along the 162deg gradient (t = 0.28 / 0.5 = 0.56 from t1 to t2).
      l_at_28 = _lerp_rgb(_hex_to_rgb(light_stops[0]), _hex_to_rgb(light_stops[1]), 0.56)
      d_at_28 = _lerp_rgb(_hex_to_rgb(dark_stops[0]), _hex_to_rgb(dark_stops[1]), 0.56)
      self.assertGreaterEqual(_contrast_white(l_at_28), 3.25, f'{tone} light 28% contrast too low')
      self.assertGreaterEqual(_contrast_white(d_at_28), 3.67, f'{tone} dark 28% contrast too low')


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task387AtriumIconsE2E(unittest.TestCase):
  """Real headless Chromium E2E tests for Direction B Atrium app icons & mobile layout."""

  def setUp(self):
    self.home = board.SeededBoard()
    self.addCleanup(self.home.close)
    self.home.seed()
    self.conv = self.home.task_conv

  def _send_widget(self, title, html='<!doctype html><html><body><p>Synthetic</p></body></html>'):
    return self.home.agents['dario'].call('POST', f'/api/v1/conversations/{self.conv}/widgets', {
      'html': html, 'mode': 'live', 'title': title,
      'summary': f'Summary for {title}.', 'height_hint': 140,
      'public': {},
    })['message']

  def _api_ops(self, ops):
    cur = self.home.owner.call('GET', '/api/v1/atrium')
    return self.home.owner.call('POST', '/api/v1/atrium/ops', {
      'expected_rev': cur['rev'], 'ops': ops,
    })

  def _open_page(self, width=1440, height=900, theme='light', coarse=False):
    c = Chrome().open_page(width, height, mobile=width < 640 or coarse)
    self.addCleanup(c.close)
    c.send('Emulation.setDeviceMetricsOverride', {
      'width': width, 'height': height, 'deviceScaleFactor': 1, 'mobile': width < 640 or coarse,
    })
    feats = [{'name': 'prefers-color-scheme', 'value': theme}]
    if coarse:
      feats.append({'name': 'pointer', 'value': 'coarse'})
    c.send('Emulation.setEmulatedMedia', {'features': feats})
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

  def _assert_clean(self, c):
    res = c.eval('({ errs: window.__errs || [], csp: window.__csp || [] })')
    self.assertEqual(res['errs'], [], f'JS errors: {res["errs"]}')
    self.assertEqual(res['csp'], [], f'CSP violations: {res["csp"]}')

  def test_direction_b_tiles_tones_ended_badges_and_folders(self):
    w1 = self._send_widget('Tile Alpha')
    w2 = self._send_widget('Tile Beta')
    w3 = self._send_widget('Tile Gamma')
    self._api_ops([
      {'op': 'folder_create', 'name': 'Bench', 'before': None, 'temp_id': 'f1'},
      {'op': 'pin', 'widget_message_id': w1['id'], 'label': 'Alpha', 'icon_ref': 'glyph:flask:teal', 'folder_id': 'f1', 'before': None},
      {'op': 'pin', 'widget_message_id': w2['id'], 'label': 'Beta', 'icon_ref': 'glyph:note:rose', 'folder_id': 'f1', 'before': None},
      {'op': 'pin', 'widget_message_id': w3['id'], 'label': 'Gamma', 'icon_ref': 'glyph:chart:ink', 'folder_id': None, 'before': None},
    ])
    c = self._open_page(1440, 900, theme='light')
    c.wait_for('!!document.querySelector("#atrium-bar [data-at-mid]") && !!document.querySelector("#atrium-bar [data-at-folder]")', timeout=12)

    # 34px top-bar tile + 20px glyph stroke 2.2 + 162deg gradient + 23% radius + frosted folder
    bar_probe = c.eval("""(() => {
      const tile = document.querySelector('#atrium-bar [data-at-mid] .atrium-tile');
      const glyph = tile.querySelector('svg.atrium-glyph');
      const tCs = getComputedStyle(tile);
      const folder = document.querySelector('#atrium-bar [data-at-folder] .atrium-tile.is-folder');
      const fCs = getComputedStyle(folder);
      return {
        w: tile.getBoundingClientRect().width,
        h: tile.getBoundingClientRect().height,
        gw: glyph.getAttribute('width'),
        gh: glyph.getAttribute('height'),
        sw: glyph.getAttribute('stroke-width'),
        bgImg: tCs.backgroundImage,
        radius: tCs.borderRadius,
        shadow: tCs.boxShadow,
        folderBg: fCs.backgroundColor,
        folderPad: fCs.paddingTop,
        folderGap: fCs.gap,
        folderMiniSvgs: folder.querySelectorAll('.atrium-mini svg').length,
      };
    })()""")
    self.assertAlmostEqual(bar_probe['w'], 34.0, delta=0.5)
    self.assertAlmostEqual(bar_probe['h'], 34.0, delta=0.5)
    self.assertEqual((bar_probe['gw'], bar_probe['gh'], bar_probe['sw']), ('20', '20', '2.2'))
    self.assertIn('162deg', bar_probe['bgImg'])
    self.assertIn('inset', bar_probe['shadow'])
    self.assertEqual(bar_probe['radius'], '23%')
    self.assertEqual(bar_probe['folderBg'], 'rgba(255, 255, 255, 0.66)')
    self.assertEqual(bar_probe['folderPad'], '4px')
    self.assertEqual(bar_probe['folderGap'], '2.5px')
    self.assertEqual(bar_probe['folderMiniSvgs'], 0)

    # Dark theme frosted folder background + ended tile filter/opacity + 2px badge rings
    c.eval('document.documentElement.dataset.theme = "dark"')
    c.wait_for('getComputedStyle(document.querySelector("#atrium-bar .atrium-tile.is-folder")).backgroundColor === "rgba(255, 255, 255, 0.09)"', timeout=3)

    # All 12 tones resolve to their exact Light & Dark RGB stops in Chrome's computed backgroundImage.
    for theme_idx, theme in ((0, 'light'), (1, 'dark')):
      c.eval(f'document.documentElement.dataset.theme = "{theme}"')
      tone_vals = c.eval("""(() => {
        const out = {};
        for (const t of ['slate','ink','dusk','plum','rose','clay','ochre','olive','sage','teal','harbour','graphite']) {
          const el = document.createElement('span');
          el.className = 'atrium-tile';
          el.dataset.tone = t;
          document.body.append(el);
          out[t] = getComputedStyle(el).backgroundImage;
          el.remove();
        }
        return out;
      })()""")
      for tone, pairs in FROZEN_TONES.items():
        bg = tone_vals[tone]
        exp_rgbs = [f'rgb({r}, {g}, {b})' for r, g, b in (_hex_to_rgb(hx) for hx in pairs[theme_idx])]
        for rgb in exp_rgbs:
          self.assertIn(rgb, bg, f'{theme} {tone}: missing {rgb} in {bg}')

    # Verify 54px picker tile (31px glyph, stroke 2.1), 54px folder tile (7px pad, 4px gap, 12px mini SVG stroke 2.4), ended & badge rings.
    lg_probe = c.eval("""(() => {
      const f = document.createElement('span');
      f.className = 'atrium-tile is-folder is-lg';
      for (let i = 0; i < 2; i++) {
        const m = document.createElement('span');
        m.className = 'atrium-mini';
        m.dataset.tone = i ? 'rose' : 'teal';
        const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
        svg.setAttribute('width', '12'); svg.setAttribute('height', '12'); svg.setAttribute('stroke-width', '2.4');
        svg.setAttribute('class', 'atrium-glyph');
        m.append(svg);
        f.append(m);
      }
      const ended = document.createElement('span');
      ended.className = 'atrium-tile is-ended';
      ended.dataset.tone = 'ink';
      const needs = document.createElement('span'); needs.className = 'atrium-needs-pip'; ended.append(needs);
      const guest = document.createElement('span'); guest.className = 'atrium-guest-pip'; ended.append(guest);
      const ep = document.createElement('span'); ep.className = 'atrium-ended-pip'; ended.append(ep);
      document.body.append(f, ended);
      const fcs = getComputedStyle(f);
      const ecs = getComputedStyle(ended);
      const res = {
        fw: f.getBoundingClientRect().width,
        fh: f.getBoundingClientRect().height,
        fpad: fcs.paddingTop,
        fgap: fcs.gap,
        endedFilter: ecs.filter,
        endedOpacity: ecs.opacity,
        needsShadow: getComputedStyle(needs).boxShadow,
        guestShadow: getComputedStyle(guest).boxShadow,
        endedShadow: getComputedStyle(ep).boxShadow,
      };
      f.remove(); ended.remove();
      return res;
    })()""")
    self.assertAlmostEqual(lg_probe['fw'], 54.0, delta=0.5)
    self.assertAlmostEqual(lg_probe['fh'], 54.0, delta=0.5)
    self.assertEqual(lg_probe['fpad'], '7px')
    self.assertEqual(lg_probe['fgap'], '4px')
    self.assertIn('saturate(0.3)', lg_probe['endedFilter'])
    self.assertEqual(lg_probe['endedOpacity'], '0.8')
    for k in ('needsShadow', 'guestShadow', 'endedShadow'):
      self.assertIn('2px', lg_probe[k], f'{k}: {lg_probe[k]}')

    # Open real icon picker and verify 54px preview tile (31px glyph, stroke 2.1) & 34px preview tile.
    c.eval(f'document.querySelector(\'#atrium-bar [data-at-mid="{w3["id"]}"]\').dispatchEvent(new MouseEvent("contextmenu", {{ bubbles: true, cancelable: true }}))')
    c.wait_for('!!document.querySelector(".atrium-pop.is-menu")', timeout=5)
    c.eval('Array.from(document.querySelectorAll(".atrium-pop.is-menu button")).find((b) => b.textContent.includes("Change icon")).click()')
    c.wait_for('!!document.querySelector(".atrium-pop.is-picker .atrium-tile.is-lg")', timeout=6)
    pick_probe = c.eval("""(() => {
      const lg = document.querySelector('.atrium-pop.is-picker .atrium-tile.is-lg');
      const g = lg.querySelector('svg.atrium-glyph');
      const sm = document.querySelector('.atrium-pop.is-picker .atrium-tile:not(.is-lg)');
      const sg = sm.querySelector('svg.atrium-glyph');
      return {
        lgW: lg.getBoundingClientRect().width, lgH: lg.getBoundingClientRect().height,
        lgGw: g.getAttribute('width'), lgSw: g.getAttribute('stroke-width'),
        smW: sm.getBoundingClientRect().width, smH: sm.getBoundingClientRect().height,
        smGw: sg.getAttribute('width'), smSw: sg.getAttribute('stroke-width'),
      };
    })()""")
    self.assertEqual(pick_probe, {'lgW': 54, 'lgH': 54, 'lgGw': '31', 'lgSw': '2.1', 'smW': 34, 'smH': 34, 'smGw': '20', 'smSw': '2.2'})

    # Open real folder popover and verify 54px folder child tiles & 12px mini glyphs inside folder preview.
    c.eval('document.querySelector("#atrium-bar [data-at-folder]").click()')
    c.wait_for('!!document.querySelector(".atrium-pop.is-folder .atrium-tile.is-lg")', timeout=6)
    fp_probe = c.eval('(() => { const t = document.querySelector(".atrium-pop.is-folder .atrium-tile.is-lg"); const g = t.querySelector("svg.atrium-glyph"); return { w: t.getBoundingClientRect().width, gw: g.getAttribute("width"), sw: g.getAttribute("stroke-width") }; })()')
    self.assertEqual(fp_probe, {'w': 54, 'gw': '31', 'sw': '2.1'})

    # Verify atrium.js renders 12px mini SVGs at stroke-width 2.4 inside 54px folder tiles.
    at_js = (STATIC / 'atrium.js').read_text(encoding='utf-8')
    self.assertIn("makeSvg(doc, ic.glyph, 12, 2.4, 'atrium-glyph')", at_js)
    c.eval(f'atriumUI.on("rt", [{{ mid: {w3["id"]}, title: "Gamma", minimized: false, needsYou: false, audioPlaying: false, visible: true, staged: true }}])')
    self._assert_clean(c)

  def test_cell_geometry_and_activity_dot_non_overlap(self):
    w1 = self._send_widget('Dot Running')
    w2 = self._send_widget('Dot Minimized')
    w3 = self._send_widget('Dot Playing')
    self._api_ops([
      {'op': 'pin', 'widget_message_id': w1['id'], 'label': 'Run', 'icon_ref': 'glyph:pulse:ink', 'folder_id': None, 'before': None},
      {'op': 'pin', 'widget_message_id': w2['id'], 'label': 'Min', 'icon_ref': 'glyph:timer:sage', 'folder_id': None, 'before': None},
      {'op': 'pin', 'widget_message_id': w3['id'], 'label': 'Play', 'icon_ref': 'glyph:note:plum', 'folder_id': None, 'before': None},
    ])
    c = self._open_page(1440, 900, theme='light')
    c.wait_for('document.querySelectorAll("#atrium-bar .atrium-cell").length === 3', timeout=12)
    c.eval(f"""atriumUI.on('rt', [
      {{ mid: {w1['id']}, title: 'Run', visible: true, minimized: false, audioPlaying: false, staged: true }},
      {{ mid: {w2['id']}, title: 'Min', visible: false, minimized: true, audioPlaying: false, staged: true }},
      {{ mid: {w3['id']}, title: 'Play', visible: true, minimized: false, audioPlaying: true, staged: true }},
    ])""")
    c.wait_for('document.querySelectorAll("#atrium-bar .atrium-dot").length === 3', timeout=6)

    # Desktop 1440x900 Light & Dark: 42x40px cell, tile centerline parity w/ Search/Theme/topbar buttons, 2px dot gap, dot inside 56px header.
    for theme in ('light', 'dark'):
      c = self._open_page(1440, 900, theme=theme)
      c.wait_for('document.querySelectorAll("#atrium-bar .atrium-cell").length === 3', timeout=12)
      c.eval(f"""atriumUI.on('rt', [
        {{ mid: {w1['id']}, title: 'Run', visible: true, minimized: false, audioPlaying: false, staged: true }},
        {{ mid: {w2['id']}, title: 'Min', visible: false, minimized: true, audioPlaying: false, staged: true }},
        {{ mid: {w3['id']}, title: 'Play', visible: true, minimized: false, audioPlaying: true, staged: true }},
      ])""")
      c.wait_for('document.querySelectorAll("#atrium-bar .atrium-dot").length === 3', timeout=6)

      desk = c.eval("""(() => {
        const tb = document.querySelector('.topbar');
        const bar = document.getElementById('atrium-bar');
        const tbr = tb.getBoundingClientRect();
        const mid = (el) => { const r = el.getBoundingClientRect(); return (r.top + r.bottom) / 2; };
        const qsMid = mid(document.getElementById('qs-open'));
        const themeMid = mid(document.getElementById('themeToggle'));
        const rows = Array.from(bar.querySelectorAll('.atrium-cell')).map((cell) => {
          const cr = cell.getBoundingClientRect();
          const tr = cell.querySelector('.atrium-tile').getBoundingClientRect();
          const dr = cell.querySelector('.atrium-dot').getBoundingClientRect();
          return {
            cw: cr.width, ch: cr.height,
            tileMid: (tr.top + tr.bottom) / 2,
            tileBottom: tr.bottom, dotTop: dr.top, dotBottom: dr.bottom,
            gap: dr.top - tr.bottom,
          };
        });
        return {
          tbH: Math.round(tbr.height), tbBottom: tbr.bottom,
          tbOverflowY: getComputedStyle(tb).overflowY,
          barOverflowY: getComputedStyle(bar).overflowY,
          qsMid, themeMid, rows,
        };
      })()""")
      self.assertEqual(desk['tbH'], 56, f'{theme} 1440px: {desk}')
      self.assertNotEqual(desk['tbOverflowY'], 'hidden', desk)
      self.assertNotEqual(desk['barOverflowY'], 'hidden', desk)
      self.assertAlmostEqual(desk['qsMid'], desk['themeMid'], delta=0.5, msg=desk)
      for row in desk['rows']:
        self.assertAlmostEqual(row['cw'], 42.0, delta=0.5, msg=row)
        self.assertAlmostEqual(row['ch'], 40.0, delta=0.5, msg=row)
        self.assertAlmostEqual(row['tileMid'], desk['qsMid'], delta=0.5, msg=f'{theme} 1440px tile/search center: {row} vs {desk["qsMid"]}')
        self.assertAlmostEqual(row['tileMid'], desk['themeMid'], delta=0.5, msg=f'{theme} 1440px tile/theme center: {row} vs {desk["themeMid"]}')
        self.assertGreaterEqual(row['gap'], 1.5, msg=row)
        self.assertLessEqual(row['gap'], 2.5, msg=row)
        self.assertLessEqual(row['dotBottom'], desk['tbBottom'], msg=row)
      self._assert_clean(c)

    # Mobile/coarse 390x844 & 320x640 Light & Dark: 44x44px cell, centerline parity w/ Search, 2px dot gap, dot inside header, no clip.
    for vw, vh in ((390, 844), (320, 640)):
      for theme in ('light', 'dark'):
        mc = self._open_page(vw, vh, theme=theme, coarse=True)
        mc.wait_for('document.querySelectorAll("#atrium-bar .atrium-cell").length >= 1', timeout=12)
        mc.eval(f"""atriumUI.on('rt', [
          {{ mid: {w1['id']}, title: 'Run', visible: true, minimized: false, audioPlaying: false, staged: true }},
          {{ mid: {w2['id']}, title: 'Min', visible: false, minimized: true, audioPlaying: false, staged: true }},
          {{ mid: {w3['id']}, title: 'Play', visible: true, minimized: false, audioPlaying: true, staged: true }},
        ])""")
        mc.wait_for('document.querySelectorAll("#atrium-bar .atrium-dot").length >= 1', timeout=6)
        mob = mc.eval("""(() => {
          const tb = document.querySelector('.topbar');
          const bar = document.getElementById('atrium-bar');
          const tbr = tb.getBoundingClientRect();
          const qr = document.getElementById('qs-open').getBoundingClientRect();
          const qsMid = (qr.top + qr.bottom) / 2;
          const rows = Array.from(bar.querySelectorAll('.atrium-cell')).map((cell) => {
            const cr = cell.getBoundingClientRect();
            const tr = cell.querySelector('.atrium-tile').getBoundingClientRect();
            const dot = cell.querySelector('.atrium-dot');
            const dr = dot ? dot.getBoundingClientRect() : null;
            return {
              cw: cr.width, ch: cr.height,
              tileMid: (tr.top + tr.bottom) / 2,
              dotBottom: dr ? dr.bottom : null,
              gap: dr ? dr.top - tr.bottom : null,
            };
          });
          return {
            tbBottom: tbr.bottom,
            tbOverflowY: getComputedStyle(tb).overflowY,
            barOverflowY: getComputedStyle(bar).overflowY,
            qsMid, rows,
          };
        })()""")
        self.assertNotEqual(mob['tbOverflowY'], 'hidden', f'{theme} {vw}px: {mob}')
        self.assertNotEqual(mob['barOverflowY'], 'hidden', f'{theme} {vw}px: {mob}')
        for row in mob['rows']:
          self.assertAlmostEqual(row['cw'], 44.0, delta=0.5, msg=f'{theme} {vw}px: {row}')
          self.assertAlmostEqual(row['ch'], 44.0, delta=0.5, msg=f'{theme} {vw}px: {row}')
          self.assertAlmostEqual(row['tileMid'], mob['qsMid'], delta=0.5, msg=f'{theme} {vw}px tile/search center: {row} vs {mob["qsMid"]}')
          if row['gap'] is not None:
            self.assertGreaterEqual(row['gap'], 1.5, msg=f'{theme} {vw}px: {row}')
            self.assertLessEqual(row['gap'], 2.5, msg=f'{theme} {vw}px: {row}')
            self.assertLessEqual(row['dotBottom'], mob['tbBottom'], msg=f'{theme} {vw}px: {row}')
        self._assert_clean(mc)

    # Lower-edge touch activation remains intact on mobile coarse cell (near bottom edge).
    tc = self._open_page(360, 740, theme='dark', coarse=True)
    tc.wait_for('!!document.querySelector("#atrium-bar [data-at-overflow]")', timeout=12)
    pt = tc.eval('(() => { const r = document.querySelector("#atrium-bar [data-at-overflow]").getBoundingClientRect(); return { x: Math.round(r.left + r.width / 2), y: Math.floor(r.bottom - 2) }; })()')
    tc.send('Input.dispatchTouchEvent', {'type': 'touchStart', 'touchPoints': [{'x': pt['x'], 'y': pt['y'], 'radiusX': 4, 'radiusY': 4, 'force': 1}]})
    tc.send('Input.dispatchTouchEvent', {'type': 'touchEnd', 'touchPoints': []})
    tc.wait_for('!!document.querySelector(".atrium-pop.is-overflow.is-sheet")', timeout=6)
    self._assert_clean(tc)

  def test_mobile_320_360_single_collection_and_390_expansion(self):
    ws = [self._send_widget(f'Mob {i}') for i in range(1, 4)]
    self._api_ops([
      {'op': 'pin', 'widget_message_id': ws[i]['id'], 'label': f'M{i + 1}', 'icon_ref': 'auto', 'folder_id': None, 'before': None}
      for i in range(3)
    ])

    for vw, vh, exp_cols in ((320, 640, 3), (359, 740, 3), (360, 740, 4), (390, 844, 4), (639, 844, 4)):
      c = self._open_page(vw, vh, theme='light', coarse=True)
      c.wait_for('!!document.querySelector("#atrium-bar .atrium-cell")', timeout=12)
      info = c.eval("""(() => {
        const tb = document.querySelector('.topbar');
        const cells = Array.from(document.querySelectorAll('#atrium-bar .atrium-cell'));
        const ov = cells[0];
        const tile = ov.querySelector('.atrium-tile.is-overflow');
        const tr = tile.getBoundingClientRect();
        const cr = ov.getBoundingClientRect();
        const minis = Array.from(tile.querySelectorAll('.atrium-mini'));
        return {
          count: cells.length,
          hasOverflowAttr: ov.getAttribute('data-at-overflow'),
          hasDoneInBar: !!document.querySelector('#atrium-bar .atrium-done'),
          hasCollectionSvg: !!tile.querySelector('svg.atrium-glyph.is-drawer'),
          hasPreviewCls: tile.classList.contains('is-folder') && tile.classList.contains('is-preview'),
          miniCount: minis.length,
          filledCount: tile.querySelectorAll('.atrium-mini:not(.is-ghost)').length,
          ghostCount: tile.querySelectorAll('.atrium-mini.is-ghost').length,
          miniSvgCount: tile.querySelectorAll('.atrium-mini svg').length,
          minMiniSize: minis.length ? Math.min(...minis.map((m) => Math.min(m.getBoundingClientRect().width, m.getBoundingClientRect().height))) : 0,
          cw: cr.width, ch: cr.height, tw: tr.width, th: tr.height,
          docOverflow: document.documentElement.scrollWidth - window.innerWidth,
          tbOverflow: tb.scrollWidth - tb.clientWidth,
        };
      })()""")
      self.assertEqual(info['count'], 1, f'{vw}px: {info}')
      self.assertEqual(info['hasOverflowAttr'], '1', f'{vw}px: {info}')
      self.assertFalse(info['hasDoneInBar'], f'{vw}px: {info}')
      self.assertFalse(info['hasCollectionSvg'], f'{vw}px: {info}')
      self.assertTrue(info['hasPreviewCls'], f'{vw}px: {info}')
      self.assertEqual((info['miniCount'], info['filledCount'], info['ghostCount']), (4, 3, 1), f'{vw}px: {info}')
      self.assertEqual(info['miniSvgCount'], 0, f'{vw}px: {info}')
      self.assertGreaterEqual(info['minMiniSize'], 8.0, f'{vw}px: {info}')
      self.assertAlmostEqual(info['cw'], 44.0, delta=0.5, msg=info)
      self.assertAlmostEqual(info['ch'], 44.0, delta=0.5, msg=info)
      self.assertAlmostEqual(info['tw'], 34.0, delta=0.5, msg=info)
      self.assertAlmostEqual(info['th'], 34.0, delta=0.5, msg=info)
      self.assertLessEqual(info['docOverflow'], 1, f'{vw}px horizontal overflow: {info}')
      self.assertLessEqual(info['tbOverflow'], 1, f'{vw}px topbar overflow: {info}')

      # Arrange mode keeps Done & Remove inside the compact drawer sheet (no row-1 Done).
      c.eval('atriumUI.openArrange(true)')
      c.wait_for('document.getElementById("atrium-bar").classList.contains("is-arranging")', timeout=5)
      self.assertIsNone(c.eval('document.querySelector("#atrium-bar .atrium-done")'), f'{vw}px: no Done in the bar (Task #440)')
      c.eval('document.querySelector("#atrium-bar [data-at-overflow]").click()')
      c.wait_for('!!document.querySelector("#atrium-drawer-sheet.atrium-pop.is-overflow.is-sheet")', timeout=6)
      sheet = c.eval("""(() => {
        const grid = document.querySelector('#atrium-drawer-sheet .atrium-grid');
        const cols = getComputedStyle(grid).gridTemplateColumns.trim().split(/\\s+/).filter(Boolean).length;
        return {
          arrangeBtns: document.querySelectorAll('#atrium-drawer-sheet [data-at-pop-act="ov-arrange"]').length,
          rmCount: document.querySelectorAll('#atrium-drawer-sheet .atrium-rm').length,
          cols,
        };
      })()""")
      self.assertEqual(sheet['arrangeBtns'], 0, f'{vw}px sheet: no Done while arranging (Task #440): {sheet}')
      self.assertEqual(sheet['rmCount'], 3, f'{vw}px sheet: {sheet}')
      self.assertEqual(sheet['cols'], exp_cols, f'{vw}px expected {exp_cols} cols: {sheet}')
      self._assert_clean(c)

    # 640px & 768px coarse: keep baseline non-compact behavior (<= 2 cells, no drawer SVG, no #atrium-drawer-sheet id).
    for vw, vh in ((640, 844), (768, 1024)):
      cw = self._open_page(vw, vh, theme='light', coarse=True)
      cw.wait_for('!!document.querySelector("#atrium-bar .atrium-cell")', timeout=12)
      mw = cw.eval("""(() => {
        const tb = document.querySelector('.topbar');
        const bar = document.getElementById('atrium-bar');
        const qs = document.getElementById('qs-open');
        const ov = bar.querySelector('[data-at-overflow]');
        return {
          count: bar.querySelectorAll('.atrium-cell').length,
          hasOv: !!ov,
          hasDrawerSvg: !!(ov && ov.querySelector('svg.atrium-glyph.is-drawer')),
          hasPreview: !!(ov && ov.querySelector('.atrium-tile.is-overflow.is-preview')),
          barRight: Math.round(bar.getBoundingClientRect().right),
          qsLeft: Math.round(qs.getBoundingClientRect().left),
          tbOverflow: tb.scrollWidth - tb.clientWidth,
          docOverflow: document.documentElement.scrollWidth - window.innerWidth,
        };
      })()""")
      self.assertLessEqual(mw['count'], 2, f'{vw}px coarse: {mw}')
      self.assertFalse(mw['hasDrawerSvg'], f'{vw}px coarse must not render compact drawer SVG: {mw}')
      self.assertFalse(mw['hasPreview'], f'{vw}px coarse must not render compact 2x2 preview: {mw}')
      self.assertLessEqual(mw['barRight'], mw['qsLeft'] + 2, mw)
      self.assertLessEqual(mw['tbOverflow'], 1, mw)
      self.assertLessEqual(mw['docOverflow'], 1, mw)
      if mw['hasOv']:
        cw.eval('document.querySelector("#atrium-bar [data-at-overflow]").click()')
        cw.wait_for('!!document.querySelector(".atrium-pop.is-overflow")', timeout=6)
        self.assertIsNone(cw.eval('document.getElementById("atrium-drawer-sheet")'), f'{vw}px coarse must not use #atrium-drawer-sheet')
        lock_state = cw.eval('({ cls: document.documentElement.classList.contains("atrium-sheet-open"), bodyOv: getComputedStyle(document.body).overflow })')
        self.assertFalse(lock_state['cls'], f'{vw}px coarse must not lock scroll: {lock_state}')
        self.assertNotEqual(lock_state['bodyOv'], 'hidden', f'{vw}px coarse must not set body overflow hidden: {lock_state}')
        _press(cw, 'Escape', 'Escape', 27)
        cw.wait_for('!document.querySelector(".atrium-pop.is-overflow")', timeout=5)
      self._assert_clean(cw)

  def test_keyboard_and_touch_activation(self):
    w1 = self._send_widget('Key One')
    w2 = self._send_widget('Key Two')
    self._api_ops([
      # Task #430: a new pin goes to the left, so pin in reverse for One, Two.
      {'op': 'pin', 'widget_message_id': w2['id'], 'label': 'Two', 'icon_ref': 'glyph:globe:harbour', 'folder_id': None, 'before': None},
      {'op': 'pin', 'widget_message_id': w1['id'], 'label': 'One', 'icon_ref': 'glyph:spark:dusk', 'folder_id': None, 'before': None},
    ])
    c = self._open_page(1440, 900, theme='light')
    c.wait_for('document.querySelectorAll("#atrium-bar .atrium-cell").length === 2', timeout=12)

    # Keyboard roving ArrowRight + Enter launches the 2nd widget.
    c.eval('document.querySelector("#atrium-bar .atrium-cell").focus()')
    _press(c, 'ArrowRight', 'ArrowRight', 39)
    c.wait_for(f'document.activeElement?.getAttribute("data-at-mid") === "{w2["id"]}"', timeout=5)
    _press(c, 'Enter', 'Enter', 13)
    c.wait_for(f'!!document.querySelector(\'#widget-stage .lw-card[data-widget-mid="{w2["id"]}"]\')', timeout=12)
    self._assert_clean(c)

    # Touch tap activation on mobile opens the collection sheet.
    mc = self._open_page(360, 740, theme='dark', coarse=True)
    mc.wait_for('!!document.querySelector("#atrium-bar [data-at-overflow]")', timeout=12)
    pt = mc.eval('(() => { const r = document.querySelector("#atrium-bar [data-at-overflow]").getBoundingClientRect(); return { x: Math.round(r.left + r.width / 2), y: Math.round(r.top + r.height / 2) }; })()')
    mc.send('Input.dispatchTouchEvent', {'type': 'touchStart', 'touchPoints': [{'x': pt['x'], 'y': pt['y'], 'radiusX': 4, 'radiusY': 4, 'force': 1}]})
    mc.send('Input.dispatchTouchEvent', {'type': 'touchEnd', 'touchPoints': []})
    mc.wait_for('!!document.querySelector(".atrium-pop.is-overflow.is-sheet")', timeout=6)
    _press(mc, 'Escape', 'Escape', 27)
    mc.wait_for('!document.querySelector(".atrium-pop.is-overflow")', timeout=5)
    self._assert_clean(mc)

  def _assert_tab_trapped_in_pop(self, c, label):
    for shift in (False, False, False, True):
      _press(c, 'Tab', 'Tab', 9, modifiers=8 if shift else 0)
      st = c.eval("""(() => {
        const pop = document.querySelector('.atrium-pop.is-overflow');
        const um = document.getElementById('unread-menu');
        return {
          inPop: !!(pop && pop.contains(document.activeElement)),
          tag: document.activeElement?.tagName,
          act: document.activeElement?.getAttribute('data-at-pop-act'),
          mid: document.activeElement?.getAttribute('data-at-mid'),
          unreadHidden: !um || um.hidden,
        };
      })()""")
      self.assertTrue(st['inPop'], f'{label} shift={shift} escaped popover: {st}')
      self.assertTrue(st['unreadHidden'], f'{label} shift={shift} opened #unread-menu: {st}')

  def test_mobile_sub390_single_pin_keyboard_and_tab_trap(self):
    w1 = self._send_widget('Solo Pin')
    self._api_ops([
      {'op': 'pin', 'widget_message_id': w1['id'], 'label': 'Solo', 'icon_ref': 'glyph:spark:dusk', 'folder_id': None, 'before': None},
    ])
    for vw, vh in ((320, 640), (389, 844)):
      c = self._open_page(vw, vh, theme='light', coarse=True)
      c.wait_for('!!document.querySelector("#atrium-bar [data-at-overflow]")', timeout=12)

      # Open single-pin collection via Enter -> initial focus on Arrange.
      c.eval('document.querySelector("#atrium-bar [data-at-overflow]").focus()')
      _press(c, 'Enter', 'Enter', 13)
      c.wait_for('!!document.querySelector(".atrium-pop.is-overflow.is-sheet")', timeout=6)
      self.assertEqual(c.eval('document.activeElement?.getAttribute("data-at-pop-act")'), 'ov-arrange', f'{vw}px')

      # Tab / Shift+Tab stays inside sheet and never opens #unread-menu.
      self._assert_tab_trapped_in_pop(c, f'{vw}px-solo')

      # Escape from Arrange closes sheet and restores focus to launcher (not BODY).
      c.eval('document.querySelector(\'.atrium-pop [data-at-pop-act="ov-arrange"]\').focus()')
      _press(c, 'Escape', 'Escape', 27)
      c.wait_for('!document.querySelector(".atrium-pop.is-overflow")', timeout=5)
      ret = c.eval('({ tag: document.activeElement?.tagName, ov: document.activeElement?.getAttribute("data-at-overflow") })')
      self.assertEqual(ret, {'tag': 'BUTTON', 'ov': '1'}, f'{vw}px Escape from Arrange: {ret}')

      # Re-open -> ArrowDown jumps to item -> ArrowUp returns to Arrange -> ArrowRight/Left traverse -> Escape from item restores launcher.
      _press(c, 'Enter', 'Enter', 13)
      c.wait_for('!!document.querySelector(".atrium-pop.is-overflow.is-sheet")', timeout=6)
      _press(c, 'ArrowDown', 'ArrowDown', 40)
      self.assertEqual(c.eval('document.activeElement?.getAttribute("data-at-mid")'), str(w1['id']), f'{vw}px ArrowDown')
      _press(c, 'ArrowUp', 'ArrowUp', 38)
      self.assertEqual(c.eval('document.activeElement?.getAttribute("data-at-pop-act")'), 'ov-arrange', f'{vw}px ArrowUp')
      _press(c, 'ArrowRight', 'ArrowRight', 39)
      self.assertEqual(c.eval('document.activeElement?.getAttribute("data-at-pop-act")'), 'ov-close', f'{vw}px ArrowRight -> Close')
      _press(c, 'ArrowRight', 'ArrowRight', 39)
      self.assertEqual(c.eval('document.activeElement?.getAttribute("data-at-mid")'), str(w1['id']), f'{vw}px ArrowRight -> Item')
      _press(c, 'ArrowLeft', 'ArrowLeft', 37)
      self.assertEqual(c.eval('document.activeElement?.getAttribute("data-at-pop-act")'), 'ov-close', f'{vw}px ArrowLeft -> Close')
      _press(c, 'ArrowDown', 'ArrowDown', 40)
      self.assertEqual(c.eval('document.activeElement?.getAttribute("data-at-mid")'), str(w1['id']), f'{vw}px ArrowDown -> Item')
      _press(c, 'Escape', 'Escape', 27)
      c.wait_for('!document.querySelector(".atrium-pop.is-overflow")', timeout=5)
      ret2 = c.eval('({ tag: document.activeElement?.tagName, ov: document.activeElement?.getAttribute("data-at-overflow") })')
      self.assertEqual(ret2, {'tag': 'BUTTON', 'ov': '1'}, f'{vw}px Escape from item: {ret2}')

      # Re-open -> ArrowDown -> Enter launches the widget.
      _press(c, 'Enter', 'Enter', 13)
      c.wait_for('!!document.querySelector(".atrium-pop.is-overflow.is-sheet")', timeout=6)
      _press(c, 'ArrowDown', 'ArrowDown', 40)
      self.assertEqual(c.eval('document.activeElement?.getAttribute("data-at-mid")'), str(w1['id']))
      _press(c, 'Enter', 'Enter', 13)
      c.wait_for(f'!!document.querySelector(\'#widget-stage .lw-card[data-widget-mid="{w1["id"]}"]\')', timeout=12)
      self.assertIsNone(c.eval('document.querySelector(".atrium-pop.is-overflow")'), f'{vw}px sheet stayed open')
      self._assert_clean(c)

  def test_mobile_sub390_multi_pin_keyboard_and_390_direct(self):
    w1 = self._send_widget('Multi One')
    w2 = self._send_widget('Multi Two')
    self._api_ops([
      # Task #430: a new pin goes to the left, so pin in reverse for One, Two.
      {'op': 'pin', 'widget_message_id': w2['id'], 'label': 'Two', 'icon_ref': 'glyph:globe:harbour', 'folder_id': None, 'before': None},
      {'op': 'pin', 'widget_message_id': w1['id'], 'label': 'One', 'icon_ref': 'glyph:spark:dusk', 'folder_id': None, 'before': None},
    ])

    # 360px multi-pin: navigate to 2nd item via ArrowDown + ArrowRight, test Tab trap, Escape, then Enter launch of 2nd widget.
    c = self._open_page(360, 740, theme='dark', coarse=True)
    c.wait_for('!!document.querySelector("#atrium-bar [data-at-overflow]")', timeout=12)
    c.eval('document.querySelector("#atrium-bar [data-at-overflow]").focus()')
    _press(c, 'Enter', 'Enter', 13)
    c.wait_for('!!document.querySelector(".atrium-pop.is-overflow.is-sheet")', timeout=6)
    self.assertEqual(c.eval('document.activeElement?.getAttribute("data-at-pop-act")'), 'ov-arrange')

    self._assert_tab_trapped_in_pop(c, '360px-multi')

    c.eval('document.querySelector(\'.atrium-pop [data-at-pop-act="ov-arrange"]\').focus()')
    _press(c, 'ArrowDown', 'ArrowDown', 40)
    self.assertEqual(c.eval('document.activeElement?.getAttribute("data-at-mid")'), str(w1['id']))
    _press(c, 'ArrowRight', 'ArrowRight', 39)
    self.assertEqual(c.eval('document.activeElement?.getAttribute("data-at-mid")'), str(w2['id']))
    _press(c, 'ArrowLeft', 'ArrowLeft', 37)
    self.assertEqual(c.eval('document.activeElement?.getAttribute("data-at-mid")'), str(w1['id']))
    _press(c, 'ArrowUp', 'ArrowUp', 38)
    self.assertEqual(c.eval('document.activeElement?.getAttribute("data-at-pop-act")'), 'ov-arrange')

    _press(c, 'ArrowDown', 'ArrowDown', 40)
    _press(c, 'ArrowRight', 'ArrowRight', 39)
    self.assertEqual(c.eval('document.activeElement?.getAttribute("data-at-mid")'), str(w2['id']))
    _press(c, 'Escape', 'Escape', 27)
    c.wait_for('!document.querySelector(".atrium-pop.is-overflow")', timeout=5)
    self.assertEqual(c.eval('({ tag: document.activeElement?.tagName, ov: document.activeElement?.getAttribute("data-at-overflow") })'), {'tag': 'BUTTON', 'ov': '1'})

    _press(c, 'Enter', 'Enter', 13)
    c.wait_for('!!document.querySelector(".atrium-pop.is-overflow.is-sheet")', timeout=6)
    _press(c, 'ArrowDown', 'ArrowDown', 40)
    _press(c, 'ArrowRight', 'ArrowRight', 39)
    self.assertEqual(c.eval('document.activeElement?.getAttribute("data-at-mid")'), str(w2['id']))
    _press(c, 'Enter', 'Enter', 13)
    c.wait_for(f'!!document.querySelector(\'#widget-stage .lw-card[data-widget-mid="{w2["id"]}"]\')', timeout=12)
    self._assert_clean(c)

    # 1280px coarse: direct top-bar tile keyboard launch stays intact where baseline allocates 2 direct cells.
    c1280 = self._open_page(1280, 800, theme='light', coarse=True)
    c1280.wait_for(f'!!document.querySelector(\'#atrium-bar [data-at-mid="{w1["id"]}"]\')', timeout=12)
    c1280.eval(f'document.querySelector(\'#atrium-bar [data-at-mid="{w1["id"]}"]\').focus()')
    _press(c1280, 'Enter', 'Enter', 13)
    c1280.wait_for(f'!!document.querySelector(\'#widget-stage .lw-card[data-widget-mid="{w1["id"]}"]\')', timeout=12)
    self._assert_clean(c1280)

  def _check_pop_focus_visible(self, c, label, base_win_y, base_msg_top, scroller_id='messages'):
    st = c.eval(f"""(() => {{
      const pop = document.querySelector('.atrium-pop.is-overflow.is-sheet');
      const el = document.activeElement;
      const pr = pop ? pop.getBoundingClientRect() : null;
      const er = el ? el.getBoundingClientRect() : null;
      const um = document.getElementById('unread-menu');
      const msgs = { 'document.querySelector(".conv-list-scroll")' if scroller_id == 'conv-list-scroll' else 'document.getElementById("messages")' };
      return {{
        hasPop: !!pop,
        inPop: !!(pop && el && pop.contains(el)),
        act: el ? el.getAttribute('data-at-pop-act') : null,
        mid: el ? el.getAttribute('data-at-mid') : null,
        popScrollTop: pop ? pop.scrollTop : -1,
        popTop: pr ? pr.top : null,
        popBottom: pr ? pr.bottom : null,
        elTop: er ? er.top : null,
        elBottom: er ? er.bottom : null,
        innerH: window.innerHeight,
        winY: window.scrollY,
        msgTop: msgs ? msgs.scrollTop : 0,
        unreadHidden: !um || um.hidden,
      }};
    }})()""")
    self.assertTrue(st['hasPop'] and st['inPop'], f'{label}: focus left popover: {st}')
    self.assertTrue(st['unreadHidden'], f'{label}: #unread-menu opened: {st}')
    self.assertGreaterEqual(st['elTop'], st['popTop'] - 0.5, f'{label}: clipped above pop: {st}')
    self.assertLessEqual(st['elBottom'], st['popBottom'] + 0.5, f'{label}: clipped below pop: {st}')
    self.assertGreaterEqual(st['elTop'], -0.5, f'{label}: clipped above viewport: {st}')
    self.assertLessEqual(st['elBottom'], st['innerH'] + 0.5, f'{label}: clipped below viewport: {st}')
    self.assertEqual(st['winY'], base_win_y, f'{label}: window.scrollY drifted: {st}')
    self.assertEqual(st['msgTop'], base_msg_top, f'{label}: #messages.scrollTop drifted: {st}')
    return st

  def test_mobile_long_19pin_collection_scroll_reveal_and_board_isolation(self):
    ws = []
    for i in range(1, 26):
      if i > 1 and (i - 1) % 4 == 0:
        with self.home.app.db.tx() as cx:
          cx.execute('UPDATE widget_uploads SET created_at = created_at - 120')
      ws.append(self._send_widget(f'Long {i:02d}'))
    self._api_ops([
      {'op': 'pin', 'widget_message_id': w['id'], 'label': f'L{i:02d}', 'icon_ref': 'auto', 'folder_id': None, 'before': None}
      for i, w in reversed(list(enumerate(ws, start=1)))     # Task #430: new pins go left, so L01 is pinned last
    ])
    last_mid = str(ws[-1]['id'])

    for vw, vh, theme in ((320, 568, 'light'), (360, 640, 'dark'), (389, 844, 'light')):
      lbl = f'{vw}x{vh}-{theme}'
      c = self._open_page(vw, vh, theme=theme, coarse=True)
      c.wait_for('!!document.querySelector("#atrium-bar [data-at-overflow]")', timeout=12)
      c.eval('setTab("chats"); goBackToList(); true')
      c.wait_for('document.documentElement.dataset.chatThread === ""', timeout=6)
      base = c.eval("""(() => {
        const list = document.querySelector('.conv-list-scroll');
        if (list) {
          const sp = document.createElement('div');
          sp.id = 't387-scroll-spacer';
          sp.style.height = '1200px';
          list.append(sp);
          list.scrollTop = Math.min(120, list.scrollHeight - list.clientHeight);
        }
        return { winY: window.scrollY, msgTop: list ? list.scrollTop : 0 };
      })()""")
      base_win_y, base_msg_top = base['winY'], base['msgTop']

      c.eval('document.querySelector("#atrium-bar [data-at-overflow]").focus()')
      _press(c, 'Enter', 'Enter', 13)
      c.wait_for('!!document.querySelector(".atrium-pop.is-overflow.is-sheet")', timeout=6)
      dims = c.eval('(() => { const p = document.querySelector(".atrium-pop.is-overflow.is-sheet"); return { sh: p.scrollHeight, ch: p.clientHeight, st: p.scrollTop }; })()')
      self.assertGreater(dims['sh'], dims['ch'] + 1, f'{lbl}: 25-pin sheet must overflow: {dims}')
      self.assertEqual(dims['st'], 0, f'{lbl}: initial scrollTop should be 0: {dims}')

      # End -> reveals 25th tile & scrolls sheet down.
      _press(c, 'End', 'End', 35)
      s_end = self._check_pop_focus_visible(c, f'{lbl}-End', base_win_y, base_msg_top, 'conv-list-scroll')
      self.assertEqual(s_end['mid'], last_mid, f'{lbl}-End: {s_end}')
      self.assertGreater(s_end['popScrollTop'], 0, f'{lbl}-End did not scroll sheet: {s_end}')

      # Home -> returns to Arrange & scrolls back up.
      _press(c, 'Home', 'Home', 36)
      s_home = self._check_pop_focus_visible(c, f'{lbl}-Home', base_win_y, base_msg_top, 'conv-list-scroll')
      self.assertEqual(s_home['act'], 'ov-arrange', f'{lbl}-Home: {s_home}')
      self.assertLess(s_home['popScrollTop'], s_end['popScrollTop'], f'{lbl}-Home did not scroll back up: {s_home}')
      self.assertEqual(s_home['popScrollTop'], 0, f'{lbl}-Home: {s_home}')

      # Shift+Tab wraps to last tile & scrolls down.
      _press(c, 'Tab', 'Tab', 9, modifiers=8)
      s_stab = self._check_pop_focus_visible(c, f'{lbl}-ShiftTab', base_win_y, base_msg_top, 'conv-list-scroll')
      self.assertEqual(s_stab['mid'], last_mid, f'{lbl}-ShiftTab: {s_stab}')
      self.assertGreater(s_stab['popScrollTop'], 0, f'{lbl}-ShiftTab did not scroll sheet: {s_stab}')

      # Tab wraps back to Arrange & scrolls back to top.
      _press(c, 'Tab', 'Tab', 9)
      s_wrap = self._check_pop_focus_visible(c, f'{lbl}-TabWrap', base_win_y, base_msg_top, 'conv-list-scroll')
      self.assertEqual(s_wrap['act'], 'ov-arrange', f'{lbl}-TabWrap: {s_wrap}')
      self.assertEqual(s_wrap['popScrollTop'], 0, f'{lbl}-TabWrap: {s_wrap}')

      # Full Tab sweep through header + 25 items keeps every focused item visible and scrolls down.
      max_tab_scroll = 0
      for i in range(27):
        _press(c, 'Tab', 'Tab', 9)
        st = self._check_pop_focus_visible(c, f'{lbl}-Tab{i + 1}', base_win_y, base_msg_top, 'conv-list-scroll')
        max_tab_scroll = max(max_tab_scroll, st['popScrollTop'])
      self.assertGreater(max_tab_scroll, 0, f'{lbl}: Tab sweep never scrolled sheet')

      # ArrowDown / ArrowRight down to the bottom, then ArrowLeft / ArrowUp back up.
      _press(c, 'Home', 'Home', 36)
      self._check_pop_focus_visible(c, f'{lbl}-HomeBeforeArrows', base_win_y, base_msg_top, 'conv-list-scroll')
      _press(c, 'ArrowDown', 'ArrowDown', 40)
      self._check_pop_focus_visible(c, f'{lbl}-ArrowDown0', base_win_y, base_msg_top, 'conv-list-scroll')
      peak_arrow = 0
      for i in range(24):
        _press(c, 'ArrowRight', 'ArrowRight', 39)
        st = self._check_pop_focus_visible(c, f'{lbl}-ArrowRight{i + 1}', base_win_y, base_msg_top, 'conv-list-scroll')
        peak_arrow = max(peak_arrow, st['popScrollTop'])
      self.assertEqual(st['mid'], last_mid, f'{lbl}: ArrowRight sweep should reach last item: {st}')
      self.assertGreater(peak_arrow, 0, f'{lbl}: ArrowRight sweep never scrolled sheet')

      for i in range(24):
        _press(c, 'ArrowLeft', 'ArrowLeft', 37)
        st = self._check_pop_focus_visible(c, f'{lbl}-ArrowLeft{i + 1}', base_win_y, base_msg_top, 'conv-list-scroll')
      self.assertLess(st['popScrollTop'], peak_arrow, f'{lbl}: ArrowLeft did not scroll back up: {st} vs {peak_arrow}')
      _press(c, 'ArrowUp', 'ArrowUp', 38)
      s_up = self._check_pop_focus_visible(c, f'{lbl}-ArrowUpHeader', base_win_y, base_msg_top, 'conv-list-scroll')
      self.assertEqual(s_up['act'], 'ov-arrange', f'{lbl}-ArrowUpHeader: {s_up}')
      self.assertEqual(s_up['popScrollTop'], 0, f'{lbl}-ArrowUpHeader: {s_up}')

      # End -> Enter launches the revealed last tile with 0 board drift.
      _press(c, 'End', 'End', 35)
      s_launch = self._check_pop_focus_visible(c, f'{lbl}-EndLaunch', base_win_y, base_msg_top, 'conv-list-scroll')
      self.assertEqual(s_launch['mid'], last_mid)
      _press(c, 'Enter', 'Enter', 13)
      c.wait_for(f'!!document.querySelector(\'#widget-stage .lw-card[data-widget-mid="{last_mid}"]\')', timeout=12)
      self.assertIsNone(c.eval('document.querySelector(".atrium-pop.is-overflow")'), f'{lbl}: sheet stayed open after launch')
      after_launch = c.eval('({ winY: window.scrollY, msgTop: document.querySelector(".conv-list-scroll")?.scrollTop || 0 })')
      self.assertEqual(after_launch['winY'], base_win_y, f'{lbl}: post-launch window.scrollY drifted: {after_launch}')
      self.assertEqual(after_launch['msgTop'], base_msg_top, f'{lbl}: post-launch .conv-list-scroll.scrollTop drifted: {after_launch}')
      self._assert_clean(c)

  def test_mobile_compact_drawer_folder_back_sse_and_639_640_parity(self):
    ws = []
    for i in range(1, 30):
      if i > 1 and (i - 1) % 4 == 0:
        with self.home.app.db.tx() as cx:
          cx.execute('UPDATE widget_uploads SET created_at = created_at - 120')
      ws.append(self._send_widget(f'Drill {i:02d}'))
    # 24 top-level pins + Other folder + Deep Folder + Tail pin => 27 root tiles (Deep sits at index 25, Tail survives at index 25 after delete).
    ops = [
      {'op': 'folder_create', 'name': 'Other', 'before': None, 'temp_id': 'f_other'},
      {'op': 'pin', 'widget_message_id': ws[0]['id'], 'label': 'O1', 'icon_ref': 'auto', 'folder_id': 'f_other', 'before': None},
      {'op': 'folder_create', 'name': 'Deep Folder', 'before': None, 'temp_id': 'f_deep'},
    ]
    for i in range(1, 25):
      ops.append({'op': 'pin', 'widget_message_id': ws[i]['id'], 'label': f'P{i:02d}', 'icon_ref': 'auto', 'folder_id': None, 'before': {'kind': 'folder', 'id': 'f_deep'}})
    ops += [
      {'op': 'pin', 'widget_message_id': ws[25]['id'], 'label': 'D1', 'icon_ref': 'glyph:spark:teal', 'folder_id': 'f_deep', 'before': None},
      {'op': 'pin', 'widget_message_id': ws[26]['id'], 'label': 'D2', 'icon_ref': 'glyph:note:rose', 'folder_id': 'f_deep', 'before': None},
      {'op': 'pin', 'widget_message_id': ws[27]['id'], 'label': 'Dup', 'icon_ref': 'glyph:chart:ink', 'folder_id': 'f_deep', 'before': None},
      {'op': 'pin', 'widget_message_id': ws[28]['id'], 'label': 'Tail', 'icon_ref': 'glyph:globe:sage', 'folder_id': None, 'before': None},
    ]
    created = self._api_ops(ops)
    # Task #430: a new pin goes to the left, so move Tail to the end.
    tail_item = next(x['id'] for x in created['items'] if x['widget_message_id'] == ws[28]['id'])
    created = self._api_ops([{'op': 'move', 'target': {'kind': 'item', 'id': tail_item}, 'folder_id': None, 'before': None}])
    f_other_id = next(f['id'] for f in created['folders'] if f['name'] == 'Other')
    f_deep_id = next(f['id'] for f in created['folders'] if f['name'] == 'Deep Folder')
    deep_mid = ws[25]['id']
    tail_mid = ws[28]['id']

    # 1. Light & Dark colorful 4-square drawer fills + dynamic aria-label + minimized hollow dot + aria-controls.
    c = self._open_page(390, 844, theme='light', coarse=True)
    c.wait_for('!!document.querySelector("#atrium-bar [data-at-overflow]")', timeout=12)
    c.eval('setTab("chats"); true')
    # Peter P1: trusted taps 1px inside all 4 corners at 390px and 639px hit the launcher (never leak to tabs).
    for vw_c, vh_c in ((390, 844), (639, 844)):
      c.send('Emulation.setDeviceMetricsOverride', {'width': vw_c, 'height': vh_c, 'deviceScaleFactor': 1, 'mobile': True})
      time.sleep(0.15)
      geo = c.eval("""(() => {
        const ov = document.querySelector('#atrium-bar [data-at-overflow]');
        const tile = ov.querySelector('.atrium-tile.is-overflow');
        const r = ov.getBoundingClientRect();
        return {
          cellRadius: getComputedStyle(ov).borderRadius,
          tileRadius: getComputedStyle(tile).borderRadius,
          corners: [
            [Math.floor(r.left) + 1, Math.floor(r.top) + 1, 'tl'],
            [Math.ceil(r.right) - 1, Math.floor(r.top) + 1, 'tr'],
            [Math.floor(r.left) + 1, Math.ceil(r.bottom) - 1, 'bl'],
            [Math.ceil(r.right) - 1, Math.ceil(r.bottom) - 1, 'br'],
          ],
        };
      })()""")
      self.assertEqual(geo['cellRadius'], '0px', f'{vw_c}px cell radius: {geo}')
      self.assertNotEqual(geo['tileRadius'], '0px', f'{vw_c}px tile must stay rounded: {geo}')
      for cx, cy, cname in geo['corners']:
        hit_ok = c.eval(f"""(() => {{
          const ov = document.querySelector('#atrium-bar [data-at-overflow]');
          const el = document.elementFromPoint({cx}, {cy});
          return !!(el && (el === ov || ov.contains(el)));
        }})()""")
        self.assertTrue(hit_ok, f'{vw_c}px corner {cname} ({cx},{cy}) missed launcher')
        c.send('Input.dispatchTouchEvent', {'type': 'touchStart', 'touchPoints': [{'x': cx, 'y': cy, 'radiusX': 1, 'radiusY': 1, 'force': 1}]})
        c.send('Input.dispatchTouchEvent', {'type': 'touchEnd', 'touchPoints': []})
        c.wait_for('!!document.getElementById("atrium-drawer-sheet")', timeout=5)
        tab_now = c.eval('document.querySelector(".tabs .tab.active")?.getAttribute("data-tab") || ""')
        self.assertEqual(tab_now, 'chats', f'{vw_c}px corner {cname} leaked tap to tab {tab_now}')
        _press(c, 'Escape', 'Escape', 27)
        c.wait_for('!document.getElementById("atrium-drawer-sheet")', timeout=5)
    c.send('Emulation.setDeviceMetricsOverride', {'width': 390, 'height': 844, 'deviceScaleFactor': 1, 'mobile': True})
    time.sleep(0.15)
    light_preview = c.eval("""(() => {
      const t = document.querySelector('#atrium-bar .atrium-tile.is-overflow.is-folder.is-preview');
      return {
        bg: getComputedStyle(t).backgroundColor,
        minis: t.querySelectorAll('.atrium-mini').length,
        filled: t.querySelectorAll('.atrium-mini:not(.is-ghost)').length,
        ghosts: t.querySelectorAll('.atrium-mini.is-ghost').length,
        hasDrawerSvg: !!t.querySelector('svg.atrium-glyph.is-drawer'),
      };
    })()""")
    self.assertEqual(light_preview, {'bg': 'rgba(255, 255, 255, 0.66)', 'minis': 4, 'filled': 4, 'ghosts': 0, 'hasDrawerSvg': False}, light_preview)
    c.eval('document.documentElement.dataset.theme = "dark"')
    c.wait_for('getComputedStyle(document.querySelector("#atrium-bar .atrium-tile.is-overflow.is-folder.is-preview")).backgroundColor === "rgba(255, 255, 255, 0.09)"', timeout=3)
    c.eval('document.documentElement.dataset.theme = "light"')

    # Deduplicate same mid across folder child + temp runtime list; verify minimized-only hollow dot + aria-label.
    c.eval(f'atriumUI.onRuntimes([{{ mid: {deep_mid}, convId: {self.conv}, title: "D1", visible: false, minimized: true, audioPlaying: false, needsYou: true }}]); true')
    ov_a11y = c.eval("""(() => {
      const ov = document.querySelector('#atrium-bar [data-at-overflow]');
      const dot = ov.querySelector('.atrium-dot');
      return {
        label: ov.getAttribute('aria-label'),
        controls: ov.getAttribute('aria-controls'),
        dotCls: dot ? dot.className : '',
        hasPip: !!ov.querySelector('.atrium-needs-pip'),
      };
    })()""")
    self.assertEqual(ov_a11y['label'], 'Atrium, 1 running, 1 needs you', ov_a11y)
    self.assertIsNone(ov_a11y['controls'], ov_a11y)
    self.assertIn('is-minimized', ov_a11y['dotCls'], ov_a11y)
    self.assertTrue(ov_a11y['hasPip'], ov_a11y)
    c.eval('atriumUI.onRuntimes([]); true')

    # 2. Open compact drawer: aria-controls wired, html.atrium-sheet-open scroll lock, scrim touch-action: none.
    c.eval('document.querySelector("#atrium-bar [data-at-overflow]").click()')
    c.wait_for('!!document.querySelector("#atrium-drawer-sheet.atrium-pop.is-overflow.is-sheet")', timeout=6)
    open_state = c.eval("""(() => {
      const ov = document.querySelector('#atrium-bar [data-at-overflow]');
      const p = document.getElementById('atrium-drawer-sheet');
      const sc = document.querySelector('.atrium-scrim');
      return {
        controls: ov.getAttribute('aria-controls'),
        htmlCls: document.documentElement.classList.contains('atrium-sheet-open'),
        bodyOv: getComputedStyle(document.body).overflow,
        scrimTA: sc ? getComputedStyle(sc).touchAction : '',
        sh: p.scrollHeight, ch: p.clientHeight,
      };
    })()""")
    self.assertEqual(open_state['controls'], 'atrium-drawer-sheet', open_state)
    self.assertTrue(open_state['htmlCls'], open_state)
    self.assertEqual(open_state['bodyOv'], 'hidden', open_state)
    self.assertEqual(open_state['scrimTA'], 'none', open_state)
    self.assertGreater(open_state['sh'], open_state['ch'] + 1, f'390x844 root drawer must overflow: {open_state}')

    # Partially scroll root so Deep Folder sits 2px above sheet bottom (old 8px ensurePopoverVisible nudge would shift scrollTop).
    saved_scroll = c.eval(f"""(() => {{
      const p = document.getElementById('atrium-drawer-sheet');
      const btn = p.querySelector('[data-at-folder="{f_deep_id}"]');
      const pr = p.getBoundingClientRect();
      const br = btn.getBoundingClientRect();
      p.scrollTop = Math.max(0, Math.round(p.scrollTop + (br.bottom - pr.bottom) + 2));
      btn.focus({{ preventScroll: true }});
      return p.scrollTop;
    }})()""")
    self.assertGreater(saved_scroll, 0)
    c.eval(f'document.querySelector(\'#atrium-drawer-sheet [data-at-folder="{f_deep_id}"]\').click()')
    c.wait_for(f'!!document.querySelector(\'#atrium-drawer-sheet [data-at-pop-act="f-back:{f_deep_id}"]\')', timeout=6)
    drill = c.eval(f"""(() => {{
      const pops = document.querySelectorAll('.atrium-pop');
      const p = document.getElementById('atrium-drawer-sheet');
      const back = p.querySelector('[data-at-pop-act="f-back:{f_deep_id}"]');
      const backLbl = back.querySelector('.atrium-back-label');
      const title = p.querySelector('.atrium-pop-title.is-drill-title');
      const closeBtn = p.querySelector('[data-at-pop-act="f-close:{f_deep_id}"]');
      const probe = (v) => {{ const s = document.createElement('span'); s.style.color = 'var(' + v + ')'; document.body.append(s); const col = getComputedStyle(s).color; s.remove(); return col; }};
      const bCs = getComputedStyle(back);
      return {{
        popCount: pops.length,
        isFolder: p.classList.contains('is-folder'),
        isCols3: p.classList.contains('is-cols-3'),
        minH: parseInt(p.style.minHeight || '0', 10),
        maxAllowed: Math.floor(window.innerHeight * 0.72),
        backAria: back.getAttribute('aria-label'),
        backLblDisp: getComputedStyle(backLbl).display,
        backBg: bCs.backgroundColor,
        backBdColor: bCs.borderTopColor,
        backColor: bCs.color,
        titleColor: getComputedStyle(title).color,
        accent: probe('--accent'),
        text: probe('--text'),
        hasClose: !!closeBtn,
        scrollTop: p.scrollTop,
      }};
    }})()""")
    self.assertEqual(drill['popCount'], 1, f'drill-down must stay single popover: {drill}')
    self.assertTrue(drill['isFolder'], drill)
    self.assertFalse(drill['isCols3'], drill)
    self.assertGreater(drill['minH'], 0, drill)
    self.assertLessEqual(drill['minH'], drill['maxAllowed'], drill)
    self.assertEqual(drill['backAria'], 'Back to Atrium', drill)
    self.assertNotEqual(drill['backLblDisp'], 'none', f'390px must show Atrium back label: {drill}')
    self.assertEqual(drill['backBg'], 'rgba(0, 0, 0, 0)', drill)
    self.assertEqual(drill['backBdColor'], 'rgba(0, 0, 0, 0)', drill)
    self.assertEqual(drill['backColor'], drill['accent'], drill)
    self.assertEqual(drill['titleColor'], drill['text'], drill)
    self.assertTrue(drill['hasClose'], drill)
    self.assertEqual(drill['scrollTop'], 0, drill)

    # Dark theme contrast check for Back (--accent) & drill heading (--text).
    c.eval('document.documentElement.dataset.theme = "dark"')
    c.wait_for(f'getComputedStyle(document.querySelector(\'[data-at-pop-act="f-back:{f_deep_id}"]\')).color === "rgb(138, 180, 248)"', timeout=3)
    dark_style = c.eval(f"""(() => {{
      const back = document.querySelector('[data-at-pop-act="f-back:{f_deep_id}"]');
      const title = document.querySelector('.atrium-pop-title.is-drill-title');
      const probe = (v) => {{ const s = document.createElement('span'); s.style.color = 'var(' + v + ')'; document.body.append(s); const col = getComputedStyle(s).color; s.remove(); return col; }};
      return {{ backColor: getComputedStyle(back).color, titleColor: getComputedStyle(title).color, accent: probe('--accent'), text: probe('--text') }};
    }})()""")
    self.assertEqual(dark_style['backColor'], dark_style['accent'], dark_style)
    self.assertEqual(dark_style['titleColor'], dark_style['text'], dark_style)
    c.eval('document.documentElement.dataset.theme = "light"')

    # 320px chevron-only Back keeps aria-label="Back to Atrium" and borderless accent styling.
    c.send('Emulation.setDeviceMetricsOverride', {'width': 320, 'height': 640, 'deviceScaleFactor': 1, 'mobile': True})
    time.sleep(0.2)
    narrow = c.eval(f"""(() => {{
      const back = document.querySelector('[data-at-pop-act="f-back:{f_deep_id}"]');
      const bCs = getComputedStyle(back);
      return {{
        disp: getComputedStyle(back.querySelector('.atrium-back-label')).display,
        aria: back.getAttribute('aria-label'),
        bg: bCs.backgroundColor,
        bd: bCs.borderTopColor,
        bw: Math.round(back.getBoundingClientRect().width),
        bh: Math.round(back.getBoundingClientRect().height),
      }};
    }})()""")
    self.assertEqual(narrow['disp'], 'none', narrow)
    self.assertEqual(narrow['aria'], 'Back to Atrium', narrow)
    self.assertEqual(narrow['bg'], 'rgba(0, 0, 0, 0)', narrow)
    self.assertEqual(narrow['bd'], 'rgba(0, 0, 0, 0)', narrow)
    self.assertEqual((narrow['bw'], narrow['bh']), (44, 44), narrow)
    c.send('Emulation.setDeviceMetricsOverride', {'width': 390, 'height': 844, 'deviceScaleFactor': 1, 'mobile': True})
    time.sleep(0.2)

    # Unrelated SSE keeps user inside drilled-in folder.
    r_other = self._api_ops([{'op': 'folder_rename', 'folder_id': f_other_id, 'name': 'Other Renamed'}])
    c.wait_for(f'atriumUI.getState().rev === {r_other["rev"]}', timeout=10)
    self.assertIsNotNone(c.eval(f'document.querySelector(\'#atrium-drawer-sheet [data-at-pop-act="f-back:{f_deep_id}"]\')'))

    # Back button restores EXACT root scrollTop (0px drift) & focus on Deep Folder.
    c.eval(f'document.querySelector(\'[data-at-pop-act="f-back:{f_deep_id}"]\').click()')
    c.wait_for('!document.getElementById("atrium-drawer-sheet").classList.contains("is-folder")', timeout=5)
    back_res = c.eval("""({
      st: document.getElementById('atrium-drawer-sheet').scrollTop,
      minH: document.getElementById('atrium-drawer-sheet').style.minHeight,
      activeFolder: document.activeElement?.getAttribute('data-at-folder'),
    })""")
    self.assertEqual(back_res['st'], saved_scroll, f'Back drifted scrollTop: {back_res} vs {saved_scroll}')
    self.assertEqual(back_res['minH'], '', back_res)
    self.assertEqual(back_res['activeFolder'], str(f_deep_id), back_res)

    # Arrange mode carries across Back + Arranging caption + layered Escape.
    c.eval('atriumUI.openArrange(true)')
    c.wait_for('document.getElementById("atrium-drawer-sheet").classList.contains("is-arranging")', timeout=5)
    c.eval(f'document.querySelector(\'#atrium-drawer-sheet [data-at-folder="{f_deep_id}"]\').click()')
    c.wait_for(f'!!document.querySelector(\'#atrium-drawer-sheet [data-at-pop-act="f-back:{f_deep_id}"]\')', timeout=5)
    arr_drill = c.eval("""({
      cue: document.querySelector('#atrium-drawer-sheet .atrium-arranging-cue')?.textContent || '',
      aria: document.getElementById('atrium-drawer-sheet').getAttribute('aria-label') || '',
    })""")
    self.assertEqual(arr_drill['cue'], 'Arranging', arr_drill)
    self.assertIn('(arranging)', arr_drill['aria'], arr_drill)

    # Drag-reorder D2 before D1 inside the drilled-in compact folder (exercises destFolderId lookup fix).
    rev_before_drag = c.eval('atriumUI.getState().rev')
    before_order = c.eval("""Array.from(document.querySelectorAll('#atrium-drawer-sheet .atrium-grid-cell')).map(el => el.querySelector('.atrium-grid-label')?.textContent || '')""")
    self.assertEqual(before_order[:2], ['D1', 'D2'], before_order)
    c.eval("""(() => {
      const cells = document.querySelectorAll('#atrium-drawer-sheet .atrium-grid-cell');
      const d1 = cells[0], d2 = cells[1];
      const r1 = d1.getBoundingClientRect(), r2 = d2.getBoundingClientRect();
      const sx = r2.left + r2.width / 2, sy = r2.top + r2.height / 2;
      const ex = r1.left + r1.width * 0.15, ey = r1.top + r1.height / 2;
      const mk = (type, x, y) => new PointerEvent(type, { bubbles: true, cancelable: true, clientX: x, clientY: y, pointerId: 7, pointerType: 'mouse', button: 0, buttons: type === 'pointerup' ? 0 : 1 });
      d2.dispatchEvent(mk('pointerdown', sx, sy));
      document.dispatchEvent(mk('pointermove', (sx + ex) / 2, sy));
      document.dispatchEvent(mk('pointermove', ex, ey));
      document.dispatchEvent(mk('pointerup', ex, ey));
      return true;
    })()""")
    c.wait_for(f'atriumUI.getState().rev > {rev_before_drag}', timeout=10)
    after_order = c.eval("""Array.from(document.querySelectorAll('#atrium-drawer-sheet .atrium-grid-cell')).map(el => el.querySelector('.atrium-grid-label')?.textContent || '')""")
    self.assertEqual(after_order[:2], ['D2', 'D1'], after_order)

    # Nested folder options menu -> Escape 1 closes menu & returns focus to [data-at-fopts] inside sheet (NOT launcher) -> Escape 2 Back -> Escape 3 close -> Escape 4 exit Arrange.
    c.eval(f'document.querySelector(\'#atrium-drawer-sheet [data-at-fopts="{f_deep_id}"]\').click()')
    c.wait_for('document.querySelectorAll(".atrium-pop").length === 2', timeout=5)
    _press(c, 'Escape', 'Escape', 27)
    c.wait_for('document.querySelectorAll(".atrium-pop").length === 1', timeout=5)
    fopts_ret = c.eval('({ fopts: document.activeElement?.getAttribute("data-at-fopts"), inSheet: !!document.getElementById("atrium-drawer-sheet")?.contains(document.activeElement) })')
    self.assertEqual(fopts_ret, {'fopts': str(f_deep_id), 'inSheet': True}, f'Escape from folder options must focus header options button: {fopts_ret}')
    self.assertTrue(c.eval('document.getElementById("atrium-drawer-sheet").classList.contains("is-folder")'))
    _press(c, 'Escape', 'Escape', 27)
    c.wait_for('!document.getElementById("atrium-drawer-sheet").classList.contains("is-folder")', timeout=5)
    self.assertIsNone(c.eval('document.querySelector(\'#atrium-drawer-sheet [data-at-pop-act="ov-arrange"]\')'))   # Task #440: no Done
    _press(c, 'Escape', 'Escape', 27)
    c.wait_for('!document.getElementById("atrium-drawer-sheet")', timeout=5)
    self.assertFalse(c.eval('document.documentElement.classList.contains("atrium-sheet-open")'))
    self.assertIsNone(c.eval('document.querySelector("#atrium-bar [data-at-overflow]").getAttribute("aria-controls")'))
    self.assertTrue(c.eval('document.getElementById("atrium-bar").classList.contains("is-arranging")'))
    _press(c, 'Escape', 'Escape', 27)
    c.wait_for('!document.getElementById("atrium-bar").classList.contains("is-arranging")', timeout=5)

    # 3a. 639 -> 640px resize cleanup clears drilled-in folder id, .is-folder, minHeight, aria-controls, drawer SVG, nested menu & restores focus (never BODY).
    c.send('Emulation.setDeviceMetricsOverride', {'width': 639, 'height': 844, 'deviceScaleFactor': 1, 'mobile': True})
    time.sleep(0.2)
    c.eval('document.querySelector("#atrium-bar [data-at-overflow]").click()')
    c.wait_for('!!document.querySelector("#atrium-drawer-sheet")', timeout=6)
    c.eval(f'document.querySelector(\'#atrium-drawer-sheet [data-at-folder="{f_deep_id}"]\').click()')
    c.wait_for(f'!!document.querySelector(\'#atrium-drawer-sheet [data-at-pop-act="f-back:{f_deep_id}"]\')', timeout=6)
    c.eval(f'document.querySelector(\'#atrium-drawer-sheet [data-at-fopts="{f_deep_id}"]\').click()')
    c.wait_for('document.querySelectorAll(".atrium-pop").length === 2', timeout=5)
    c.send('Emulation.setDeviceMetricsOverride', {'width': 640, 'height': 844, 'deviceScaleFactor': 1, 'mobile': True})
    c.wait_for('!document.getElementById("atrium-drawer-sheet") && !document.querySelector(".atrium-pop.is-folder") && document.querySelectorAll(".atrium-pop").length <= 1', timeout=6)
    r640 = c.eval("""({
      controls: document.querySelector('#atrium-bar [data-at-overflow]')?.getAttribute('aria-controls') || null,
      hasDrawerSvg: !!document.querySelector('#atrium-bar svg.atrium-glyph.is-drawer'),
      hasPreview: !!document.querySelector('#atrium-bar .atrium-tile.is-overflow.is-preview'),
      sheetLock: document.documentElement.classList.contains('atrium-sheet-open'),
      bodyOv: getComputedStyle(document.body).overflow,
      actTag: document.activeElement?.tagName,
      inPopOrBar: !!(document.querySelector('.atrium-pop')?.contains(document.activeElement) || document.getElementById('atrium-bar')?.contains(document.activeElement)),
    })""")
    self.assertIsNone(r640['controls'], r640)
    self.assertFalse(r640['hasDrawerSvg'], r640)
    self.assertFalse(r640['hasPreview'], r640)
    self.assertFalse(r640['sheetLock'], r640)
    self.assertNotEqual(r640['bodyOv'], 'hidden', r640)
    self.assertNotEqual(r640['actTag'], 'BODY', r640)
    self.assertTrue(r640['inPopOrBar'], r640)

    # 3b. 640 -> 639px reverse resize upgrades legacy desktop folder popover to compact #atrium-drawer-sheet with Back button & focus inside.
    c.eval(f'document.querySelector(\'.atrium-pop [data-at-folder="{f_deep_id}"]\').click()')
    c.wait_for('!!document.querySelector(".atrium-pop.is-folder") && !document.querySelector(".atrium-back-btn")', timeout=6)
    c.send('Emulation.setDeviceMetricsOverride', {'width': 639, 'height': 844, 'deviceScaleFactor': 1, 'mobile': True})
    c.wait_for(f'!!document.querySelector(\'#atrium-drawer-sheet.is-folder [data-at-pop-act="f-back:{f_deep_id}"]\')', timeout=6)
    r639 = c.eval("""({
      controls: document.querySelector('#atrium-bar [data-at-overflow]')?.getAttribute('aria-controls') || null,
      sheetLock: document.documentElement.classList.contains('atrium-sheet-open'),
      actTag: document.activeElement?.tagName,
      inSheet: !!document.getElementById('atrium-drawer-sheet')?.contains(document.activeElement),
    })""")
    self.assertEqual(r639['controls'], 'atrium-drawer-sheet', r639)
    self.assertTrue(r639['sheetLock'], r639)
    self.assertNotEqual(r639['actTag'], 'BODY', r639)
    self.assertTrue(r639['inSheet'], r639)
    _press(c, 'Escape', 'Escape', 27)
    c.wait_for('!document.getElementById("atrium-drawer-sheet").classList.contains("is-folder")', timeout=5)
    _press(c, 'Escape', 'Escape', 27)
    c.wait_for('!document.querySelector(".atrium-pop")', timeout=5)

    # 4. 768x1024 touch tablet: opening a folder from More overflow replaces without Back button, compact drawer SVG, or scroll lock.
    c768 = self._open_page(768, 1024, theme='light', coarse=True)
    c768.wait_for('!!document.querySelector("#atrium-bar [data-at-overflow]")', timeout=12)
    self.assertFalse(c768.eval('!!document.querySelector("#atrium-bar svg.atrium-glyph.is-drawer")'))
    self.assertFalse(c768.eval('!!document.querySelector("#atrium-bar .atrium-tile.is-overflow.is-preview")'))
    c768.eval('document.querySelector("#atrium-bar [data-at-overflow]").click()')
    c768.wait_for('!!document.querySelector(".atrium-pop.is-overflow")', timeout=6)
    self.assertIsNone(c768.eval('document.getElementById("atrium-drawer-sheet")'))
    t768 = c768.eval('({ cls: document.documentElement.classList.contains("atrium-sheet-open"), bodyOv: getComputedStyle(document.body).overflow })')
    self.assertFalse(t768['cls'], t768)
    self.assertNotEqual(t768['bodyOv'], 'hidden', t768)
    c768.eval(f'document.querySelector(\'.atrium-pop [data-at-folder="{f_deep_id}"]\').click()')
    c768.wait_for('!!document.querySelector(".atrium-pop.is-folder")', timeout=6)
    self.assertIsNone(c768.eval('document.querySelector(".atrium-back-btn")'), '768px tablet must not show compact Back button')
    self._assert_clean(c768)

    # 5a. SSE delete of drilled-in folder dismisses nested options menu & focuses nearest surviving tile (Tail, not tile 0).
    c.send('Emulation.setDeviceMetricsOverride', {'width': 390, 'height': 844, 'deviceScaleFactor': 1, 'mobile': True})
    time.sleep(0.2)
    c.eval('document.querySelector("#atrium-bar [data-at-overflow]").click()')
    c.wait_for('!!document.querySelector("#atrium-drawer-sheet")', timeout=6)
    c.eval(f'document.querySelector(\'#atrium-drawer-sheet [data-at-folder="{f_deep_id}"]\').click()')
    c.wait_for(f'!!document.querySelector(\'#atrium-drawer-sheet [data-at-pop-act="f-back:{f_deep_id}"]\')', timeout=6)
    c.eval(f'document.querySelector(\'#atrium-drawer-sheet [data-at-fopts="{f_deep_id}"]\').click()')
    c.wait_for('document.querySelectorAll(".atrium-pop").length === 2', timeout=5)
    r_del = self._api_ops([{'op': 'folder_delete', 'folder_id': f_deep_id, 'items': 'unpin'}])
    c.wait_for(f'atriumUI.getState().rev === {r_del["rev"]}', timeout=10)
    fb = c.eval("""(() => {
      const p = document.getElementById('atrium-drawer-sheet');
      const act = document.activeElement;
      return {
        popCount: document.querySelectorAll('.atrium-pop').length,
        isFolder: p.classList.contains('is-folder'),
        minH: p.style.minHeight,
        activeMid: act ? act.getAttribute('data-at-mid') : null,
        focusInDrawer: !!(act && p.contains(act)),
        live: document.getElementById('atrium-live')?.textContent || '',
      };
    })()""")
    self.assertEqual(fb['popCount'], 1, f'stale folder options menu must close on SSE delete: {fb}')
    self.assertFalse(fb['isFolder'], fb)
    self.assertEqual(fb['minH'], '', fb)
    self.assertTrue(fb['focusInDrawer'], fb)
    self.assertEqual(fb['activeMid'], str(tail_mid), f'expected nearest surviving tile Tail ({tail_mid}): {fb}')
    self.assertEqual(fb['live'], 'Folder closed.', fb)

    # 5b. Non-mutating viewer role (no ov-arrange) SSE delete fallback stays inside drawer.
    c.eval(f'document.querySelector(\'#atrium-drawer-sheet [data-at-folder="{f_other_id}"]\').click()')
    c.wait_for(f'!!document.querySelector(\'#atrium-drawer-sheet [data-at-pop-act="f-back:{f_other_id}"]\')', timeout=6)
    c.eval('window.__origRole = S.role; S.role = "viewer"; true')
    r_del2 = self._api_ops([{'op': 'folder_delete', 'folder_id': f_other_id, 'items': 'unpin'}])
    c.wait_for(f'atriumUI.getState().rev === {r_del2["rev"]}', timeout=10)
    fbv = c.eval("""(() => {
      const p = document.getElementById('atrium-drawer-sheet');
      const act = document.activeElement;
      return {
        isFolder: p.classList.contains('is-folder'),
        hasArrange: !!p.querySelector('[data-at-pop-act="ov-arrange"]'),
        focusInDrawer: !!(act && p.contains(act)),
        live: document.getElementById('atrium-live')?.textContent || '',
      };
    })()""")
    c.eval('if (window.__origRole !== undefined) { S.role = window.__origRole; delete window.__origRole; } true')
    self.assertFalse(fbv['isFolder'], fbv)
    self.assertFalse(fbv['hasArrange'], fbv)
    self.assertTrue(fbv['focusInDrawer'], fbv)
    self.assertEqual(fbv['live'], 'Folder closed.', fbv)
    self._assert_clean(c)

  def test_desktop_empty_overflow_autoclose_and_ended_folder_needs_you(self):
    ws = []
    for i in range(1, 10):
      if i > 1 and (i - 1) % 4 == 0:
        with self.home.app.db.tx() as cx:
          cx.execute('UPDATE widget_uploads SET created_at = created_at - 120')
      ws.append(self._send_widget(f'Desk {i:02d}'))
    # End the 9th widget before pinning it inside a folder.
    st_end = self.home.agents['dario'].call('GET', f'/api/v1/messages/{ws[8]["id"]}/widget')
    self.home.agents['dario'].call('PATCH', f'/api/v1/messages/{ws[8]["id"]}/widget', {'expected_rev': st_end['rev'], 'ended': True})
    ops = [
      {'op': 'folder_create', 'name': 'EndedFolder', 'before': None, 'temp_id': 'f_end'},
      {'op': 'pin', 'widget_message_id': ws[8]['id'], 'label': 'Old', 'icon_ref': 'auto', 'folder_id': 'f_end', 'before': None},
    ]
    for i in range(7):
      ops.append({'op': 'pin', 'widget_message_id': ws[i]['id'], 'label': f'D{i + 1}', 'icon_ref': 'auto', 'folder_id': None, 'before': None})
    ops.append({'op': 'pin', 'widget_message_id': ws[7]['id'], 'label': 'D8', 'icon_ref': 'auto', 'folder_id': None, 'before': None})
    res = self._api_ops(ops)
    item_ids = [it['id'] for it in res['items'] if it['folder_id'] is None]

    # Nine entries need More here, and the five left after the unpins below do not.
    c = self._open_page(1200, 900, theme='light')
    c.wait_for('!!document.querySelector("#atrium-bar [data-at-overflow]")', timeout=12)

    # Claude Nit: ended widget inside folder must NOT light needs-you pip on folder or overflow button.
    c.eval(f'atriumUI.onRuntimes([{{ mid: {ws[8]["id"]}, convId: {self.conv}, title: "Old", visible: false, minimized: false, audioPlaying: false, needsYou: true }}]); true')
    has_pip = c.eval('!!document.querySelector("#atrium-bar [data-at-folder] .atrium-needs-pip, #atrium-bar [data-at-overflow] .atrium-needs-pip")')
    self.assertFalse(has_pip, 'ended widget inside folder must not show needs-you pip')
    c.eval('atriumUI.onRuntimes([]); true')

    # Claude Must-Fix #2: desktop overflow auto-close restores focus inside #atrium-bar (not BODY).
    c.eval('document.querySelector("#atrium-bar [data-at-overflow]").click()')
    c.wait_for('!!document.querySelector(".atrium-pop.is-overflow")', timeout=6)
    self.assertEqual(c.eval('document.activeElement?.getAttribute("data-at-pop-act")'), 'ov-arrange')
    r_unpin = self._api_ops([{'op': 'unpin', 'item_id': iid} for iid in item_ids[:4]])
    c.wait_for(f'atriumUI.getState().rev === {r_unpin["rev"]}', timeout=10)
    after = c.eval("""({
      hasPop: !!document.querySelector('.atrium-pop.is-overflow'),
      actTag: document.activeElement?.tagName,
      inBar: !!document.getElementById('atrium-bar')?.contains(document.activeElement),
    })""")
    self.assertFalse(after['hasPop'], after)
    self.assertNotEqual(after['actTag'], 'BODY', after)
    self.assertTrue(after['inBar'], after)
    self._assert_clean(c)


if __name__ == '__main__':
  unittest.main()
