"""Headless Chromium E2E tests for Task #404:
Mobile Compact Atrium 2x2 Folder-Style Thumbnail Preview (First 4 Items).

Covers (synthetic fixtures only, <640px compact trigger vs >=640px desktop):
  - Amended empty-state contract (#377/#379): truly empty (atrium_count === 0) and genuine
    empty-folder-only (item_count === 0 on cold load and after unpinning last child / stopping
    last temp) keep zero footprint & zero fetch (no #atrium-bar); rendered compact trigger
    with zero previewable items (hidden-only root or hidden-child-only folder) renders the
    4-colored-square drawer SVG with exact Light & Dark .atrium-drawer-sq fills.
  - 1/2/3/4/5+ items: exact filled vs .is-ghost counts, 34x34px tile / 44x44px tap target,
    >=8px mini cells, zero mini SVGs at 34px, zero backdrop-filter, Light & Dark --at-folder-bg.
  - Custom uploaded WebP icons (cover & contain) inside .atrium-mini.is-custom[data-fit] and
    onerror fallback reverting cleanly to enamel [data-tone].
  - Folder flattening in drawer display order ahead of root items.
  - Live updates on reorder, folder move, unpin, and unpinned running temp widget start/stop
    (including .atrium-dot, .atrium-needs-pip, and aria-label updates).
  - 639px / 640px boundary transitions with zero JS/CSP console errors.
  - Remote joined-org widget preview (real dual-TLS harness): disconnected .is-dimmed clears
    live on reconnect; non-Owner roles (consul/senator/guest) see zero remote preview minis.
"""

import base64
import hashlib
import json
import os
from pathlib import Path
import sys
import time
import unittest
from unittest import mock
import urllib.request

TESTS = Path(__file__).resolve().parent
STATIC = TESTS.parent / 'lyra_server' / 'static'
for _p in (TESTS.parent, TESTS, TESTS / 'js'):
  if str(_p) not in sys.path:
    sys.path.insert(0, str(_p))

import qa_board as board  # noqa: E402
from cdp import CHROME_REQUIRED, Chrome, find_chrome  # noqa: E402
from lyra_server import atrium as atrium_mod  # noqa: E402
import test_task335_e2e as _t335  # noqa: E402
import test_task351_e2e as _t351  # noqa: E402

_TINY_WEBP_BASE64 = 'UklGRh4AAABXRUJQVlA4TBEAAAAvAAAAAAfQ//73v/+BiOh/AAA='
_ALLOWED_CONSOLE = (
  'status of 401 (Unauthorized)',
  'status of 404 (Not Found)',
  'status of 403 (Forbidden)',
)


def _real_tiny_webp(tag=b'1'):
  raw = base64.b64decode(_TINY_WEBP_BASE64)
  payload = hashlib.sha256(tag).digest()
  chunk = b'LYRA' + len(payload).to_bytes(4, 'little') + payload
  out = bytearray(raw + chunk)
  out[4:8] = (len(out) - 8).to_bytes(4, 'little')
  return bytes(out)


def _press(c, key, code, vk):
  for typ in ('keyDown', 'keyUp'):
    c.send('Input.dispatchKeyEvent', {
      'type': typ, 'key': key, 'code': code, 'windowsVirtualKeyCode': vk,
      'nativeVirtualKeyCode': vk,
    })


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task404MobilePreviewE2E(unittest.TestCase):

  @classmethod
  def setUpClass(cls):
    if not find_chrome():
      raise RuntimeError(CHROME_REQUIRED)

  def setUp(self):
    self.home = board.SeededBoard()
    self.addCleanup(self.home.close)
    self.home.seed()
    self.conv = self.home.task_conv

  def _send_widget(self, title):
    return self.home.agents['dario'].call('POST', f'/api/v1/conversations/{self.conv}/widgets', {
      'html': f'<!doctype html><html><body><p>{title}</p></body></html>',
      'mode': 'live',
      'title': title,
      'summary': f'Summary for {title}.',
      'height_hint': 140,
      'public': {},
    })['message']

  def _api_ops(self, ops):
    cur = self.home.owner.call('GET', '/api/v1/atrium')
    return self.home.owner.call('POST', '/api/v1/atrium/ops', {
      'expected_rev': cur['rev'],
      'ops': ops,
    })

  def _open_page(self, width=390, height=844, theme='light', coarse=True):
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

  def _probe_preview(self, c):
    return c.eval("""(() => {
      const ov = document.querySelector('#atrium-bar [data-at-overflow="1"]');
      if (!ov) return null;
      const tile = ov.querySelector('.atrium-tile.is-overflow');
      const or_ = ov.getBoundingClientRect();
      const tr = tile.getBoundingClientRect();
      const minis = Array.from(tile.querySelectorAll('.atrium-mini'));
      return {
        label: ov.getAttribute('aria-label'),
        hasPreview: tile.classList.contains('is-folder') && tile.classList.contains('is-preview'),
        hasDrawerSvg: !!tile.querySelector('svg.atrium-glyph.is-drawer'),
        hasNeedsPip: !!tile.querySelector('.atrium-needs-pip'),
        dotCls: ov.querySelector('.atrium-dot')?.className || '',
        bg: getComputedStyle(tile).backgroundColor,
        backdrop: getComputedStyle(tile).backdropFilter || 'none',
        ow: or_.width, oh: or_.height, tw: tr.width, th: tr.height,
        miniCount: minis.length,
        filledCount: tile.querySelectorAll('.atrium-mini:not(.is-ghost)').length,
        ghostCount: tile.querySelectorAll('.atrium-mini.is-ghost').length,
        miniSvgCount: tile.querySelectorAll('.atrium-mini svg').length,
        tones: minis.map((m) => m.classList.contains('is-ghost') ? 'ghost' : (m.classList.contains('is-custom') ? ('custom:' + m.getAttribute('data-fit')) : m.getAttribute('data-tone'))),
        minMiniW: minis.length ? Math.min(...minis.map((m) => m.getBoundingClientRect().width)) : 0,
        minMiniH: minis.length ? Math.min(...minis.map((m) => m.getBoundingClientRect().height)) : 0,
      };
    })()""")

  def _upload_webp_icon(self, tag, fit='cover'):
    blob = _real_tiny_webp(tag)
    sha = hashlib.sha256(blob).hexdigest()
    png_bytes = b'\x89PNG\r\n\x1a\n' + tag
    req = urllib.request.Request(
      self.home.base + '/api/v1/atrium/icons',
      data=png_bytes,
      headers={
        'Content-Type': 'image/png',
        'Cookie': self.home.owner.cookie,
        'Origin': self.home.base,
      },
      method='POST',
    )
    with mock.patch.object(atrium_mod, 'sanitize_atrium_icon', return_value=(blob, sha, fit, 256, 256)):
      with board.NO_PROXY.open(req, timeout=30) as resp:
        res = json.loads(resp.read().decode('utf-8'))
    return res['icon']['sha256']

  def test_01_zero_footprint_empty_folder_and_hidden_fallback_light_dark(self):
    # Truly empty Atrium (atrium_count === 0) keeps zero footprint & zero fetch at 390px.
    c = self._open_page(390, 844, theme='light', coarse=True)
    time.sleep(0.25)
    self.assertIsNone(c.eval('document.getElementById("atrium-bar")'))
    self.assertIsNone(c.eval('atriumUI'))

    # Genuine empty-folder-only (folder_create, item_count === 0) preserves #377/#379 zero footprint
    # on cold load, after unpinning the last child, and after stopping the last temp runtime.
    lay = self._api_ops([{'op': 'folder_create', 'name': 'EmptyOnly', 'before': None, 'temp_id': 'ef'}])
    ef_id = lay['folders'][0]['id']
    c_ef = self._open_page(390, 844, theme='light', coarse=True)
    time.sleep(0.25)
    self.assertIsNone(c_ef.eval('document.getElementById("atrium-bar")'))
    self.assertIsNone(c_ef.eval('atriumUI'))

    w = self._send_widget('Solo Folder Child')
    lay = self._api_ops([
      {'op': 'pin', 'widget_message_id': w['id'], 'label': 'Solo', 'icon_ref': 'glyph:spark:sage', 'folder_id': ef_id, 'before': None},
    ])
    item_id = lay['items'][0]['id']
    c_ef.wait_for('!!document.querySelector("#atrium-bar .atrium-tile.is-overflow.is-folder.is-preview")', timeout=10)
    pe = self._probe_preview(c_ef)
    self.assertEqual((pe['filledCount'], pe['ghostCount'], pe['tones']), (1, 3, ['sage', 'ghost', 'ghost', 'ghost']), pe)

    self._api_ops([{'op': 'unpin', 'item_id': item_id}])
    c_ef.wait_for('!document.getElementById("atrium-bar")', timeout=8)

    c_ef.eval(f'atriumUI.onRuntimes([{{ mid: {w["id"]}, convId: {self.conv}, title: "Solo Temp", visible: false, minimized: true, audioPlaying: false, needsYou: false }}]); true')
    c_ef.wait_for('!!document.querySelector("#atrium-bar .atrium-tile.is-overflow.is-folder.is-preview")', timeout=6)
    pt = self._probe_preview(c_ef)
    self.assertEqual((pt['filledCount'], pt['ghostCount']), (1, 3), pt)
    c_ef.eval('atriumUI.onRuntimes([]); true')
    c_ef.wait_for('!document.getElementById("atrium-bar")', timeout=6)
    self._assert_clean(c_ef)

    # Rendered compact trigger with zero previewable items (hidden-only root placeholder)
    # renders the 4-colored-square drawer SVG with exact Light & Dark fills.
    hidden_root = {
      'rev': 50,
      'order': [{'kind': 'item', 'id': 901}],
      'folders': [],
      'items': [{
        'id': 901, 'folder_id': None, 'locked': False, 'pinned_by': 1,
        'icon_ref': 'glyph:spark:sage', 'hidden': True,
      }],
    }
    with mock.patch.object(self.home.app, 'atrium_list', return_value=hidden_root):
      c.eval('callAtrium(1, "atrium", { rev: 50 }); true')
      c.wait_for('!!document.querySelector("#atrium-bar svg.atrium-glyph.is-drawer")', timeout=8)
    p = self._probe_preview(c)
    self.assertFalse(p['hasPreview'], p)
    self.assertTrue(p['hasDrawerSvg'], p)
    self.assertEqual(p['miniCount'], 0, p)

    light_fills = c.eval("['is-tl','is-tr','is-bl','is-br'].map(cls => getComputedStyle(document.querySelector('#atrium-bar svg.is-drawer .' + cls)).fill)")
    self.assertEqual(light_fills, ['rgb(69, 122, 224)', 'rgb(215, 111, 69)', 'rgb(57, 147, 88)', 'rgb(123, 106, 218)'], light_fills)
    c.eval('document.documentElement.dataset.theme = "dark"')
    c.wait_for('getComputedStyle(document.querySelector("#atrium-bar svg.is-drawer .is-tl")).fill === "rgb(92, 142, 237)"', timeout=4)
    dark_fills = c.eval("['is-tl','is-tr','is-bl','is-br'].map(cls => getComputedStyle(document.querySelector('#atrium-bar svg.is-drawer .' + cls)).fill)")
    self.assertEqual(dark_fills, ['rgb(92, 142, 237)', 'rgb(224, 125, 85)', 'rgb(84, 165, 109)', 'rgb(140, 127, 232)'], dark_fills)

    # Rendered compact trigger with a folder containing only hidden child(ren) (item_count === 1)
    # also falls back to the 4-colored-square drawer SVG.
    hidden_folder = {
      'rev': 51,
      'order': [{'kind': 'folder', 'id': 50}],
      'folders': [{'id': 50, 'name': 'Private', 'item_ids': [902], 'item_count': 1, 'locked': False}],
      'items': [{
        'id': 902, 'folder_id': 50, 'locked': False, 'pinned_by': 1,
        'icon_ref': 'glyph:doc:clay', 'hidden': True,
      }],
    }
    with mock.patch.object(self.home.app, 'atrium_list', return_value=hidden_folder):
      c.eval('atriumUI.fetchLayout()')
      c.wait_for('atriumUI.getState().rev === 51', timeout=8)
    pf = self._probe_preview(c)
    self.assertFalse(pf['hasPreview'], pf)
    self.assertTrue(pf['hasDrawerSvg'], pf)
    self.assertEqual(pf['miniCount'], 0, pf)
    self._assert_clean(c)

  def test_02_counts_1_to_5_custom_icon_404_folder_flatten_temp_and_live_updates(self):
    specs = [
      ('One', 'glyph:spark:sage'),
      ('Two', 'glyph:doc:clay'),
      ('Three', 'glyph:code:ink'),
      ('Four', 'glyph:chart:ochre'),
      ('Five', 'glyph:flask:plum'),
    ]
    ws = [self._send_widget(t) for t, _ in specs]
    sha_cover = self._upload_webp_icon(b'cover-404', fit='cover')
    sha_contain = self._upload_webp_icon(b'contain-404', fit='contain')

    # Start with 1 pinned item.
    lay = self._api_ops([
      {'op': 'pin', 'widget_message_id': ws[0]['id'], 'label': 'One', 'icon_ref': specs[0][1], 'folder_id': None, 'before': None},
    ])
    c = self._open_page(390, 844, theme='light', coarse=True)
    c.wait_for('!!document.querySelector("#atrium-bar .atrium-tile.is-overflow.is-folder.is-preview")', timeout=12)

    p1 = self._probe_preview(c)
    self.assertTrue(p1['hasPreview'], p1)
    self.assertFalse(p1['hasDrawerSvg'], p1)
    self.assertEqual((p1['miniCount'], p1['filledCount'], p1['ghostCount']), (4, 1, 3), p1)
    self.assertEqual(p1['tones'], ['sage', 'ghost', 'ghost', 'ghost'], p1)
    self.assertEqual(p1['miniSvgCount'], 0, p1)
    self.assertEqual(p1['backdrop'], 'none', p1)
    self.assertAlmostEqual(p1['ow'], 44.0, delta=0.5, msg=p1)
    self.assertAlmostEqual(p1['oh'], 44.0, delta=0.5, msg=p1)
    self.assertAlmostEqual(p1['tw'], 34.0, delta=0.5, msg=p1)
    self.assertAlmostEqual(p1['th'], 34.0, delta=0.5, msg=p1)
    self.assertGreaterEqual(p1['minMiniW'], 8.0, p1)
    self.assertGreaterEqual(p1['minMiniH'], 8.0, p1)
    self.assertEqual(p1['bg'], 'rgba(255, 255, 255, 0.66)', p1)

    # Dark theme --at-folder-bg token check.
    c.eval('document.documentElement.dataset.theme = "dark"')
    c.wait_for('getComputedStyle(document.querySelector("#atrium-bar .atrium-tile.is-overflow.is-preview")).backgroundColor === "rgba(255, 255, 255, 0.09)"', timeout=4)
    c.eval('document.documentElement.dataset.theme = "light"')

    # Unpinned running temp widget appears in slot 2 with dot, needs pip, and aria-label, then vanishes on stop.
    c.eval(f'atriumUI.onRuntimes([{{ mid: {ws[4]["id"]}, convId: {self.conv}, title: "Temp Five", visible: false, minimized: true, audioPlaying: false, needsYou: true }}]); true')
    c.wait_for('document.querySelectorAll("#atrium-bar .atrium-tile.is-preview .atrium-mini:not(.is-ghost)").length === 2', timeout=6)
    pt = self._probe_preview(c)
    self.assertEqual((pt['filledCount'], pt['ghostCount']), (2, 2), pt)
    self.assertIn('is-minimized', pt['dotCls'], pt)
    self.assertTrue(pt['hasNeedsPip'], pt)
    self.assertEqual(pt['label'], 'Atrium, 1 running, 1 needs you', pt)
    c.eval('atriumUI.onRuntimes([]); true')
    c.wait_for('document.querySelectorAll("#atrium-bar .atrium-tile.is-preview .atrium-mini:not(.is-ghost)").length === 1', timeout=6)

    # Grow to 2, 3, 4, and 5 pinned items via live SSE updates; each new pin leads (Task #430).
    for idx, exp_filled, exp_ghost, exp_tones in (
      (1, 2, 2, ['clay', 'sage', 'ghost', 'ghost']),
      (2, 3, 1, ['ink', 'clay', 'sage', 'ghost']),
      (3, 4, 0, ['ochre', 'ink', 'clay', 'sage']),
      (4, 4, 0, ['plum', 'ochre', 'ink', 'clay']),
    ):
      lay = self._api_ops([
        {'op': 'pin', 'widget_message_id': ws[idx]['id'], 'label': specs[idx][0], 'icon_ref': specs[idx][1], 'folder_id': None, 'before': None},
      ])
      c.wait_for(f'atriumUI.getState().rev === {lay["rev"]}', timeout=8)
      pn = self._probe_preview(c)
      self.assertEqual((pn['filledCount'], pn['ghostCount'], pn['tones']), (exp_filled, exp_ghost, exp_tones), pn)

    # Live reorder: move Five to front -> preview immediately updates.
    item_by_mid = {it['widget_message_id']: it['id'] for it in lay['items']}
    # Moves without `before` still append, which gives One, Two, Three, Four, Five.
    lay = self._api_ops([
      {'op': 'move', 'target': {'kind': 'item', 'id': item_by_mid[w['id']]}, 'folder_id': None, 'before': None} for w in ws[1:5]
    ])
    c.wait_for(f'atriumUI.getState().rev === {lay["rev"]}', timeout=8)
    self.assertEqual(self._probe_preview(c)['tones'], ['sage', 'clay', 'ink', 'ochre'])
    lay = self._api_ops([
      {'op': 'move', 'target': {'kind': 'item', 'id': item_by_mid[ws[4]['id']]}, 'folder_id': None, 'before': {'kind': 'item', 'id': item_by_mid[ws[0]['id']]}},
    ])
    c.wait_for(f'atriumUI.getState().rev === {lay["rev"]}', timeout=8)
    self.assertEqual(self._probe_preview(c)['tones'], ['plum', 'sage', 'clay', 'ink'])

    # Live folder flattening: put [Two(clay), Three(ink)] into a folder at the front ahead of root items.
    lay = self._api_ops([
      {'op': 'folder_create', 'name': 'Pair', 'before': {'kind': 'item', 'id': item_by_mid[ws[4]['id']]}, 'temp_id': 'fp'},
      {'op': 'move', 'target': {'kind': 'item', 'id': item_by_mid[ws[1]['id']]}, 'folder_id': 'fp', 'before': None},
      {'op': 'move', 'target': {'kind': 'item', 'id': item_by_mid[ws[2]['id']]}, 'folder_id': 'fp', 'before': None},
    ])
    c.wait_for(f'atriumUI.getState().rev === {lay["rev"]}', timeout=8)
    self.assertEqual(self._probe_preview(c)['tones'], ['clay', 'ink', 'plum', 'sage'])

    # Live move out & unpin updates preview immediately.
    lay = self._api_ops([
      {'op': 'unpin', 'item_id': item_by_mid[ws[1]['id']]},
    ])
    c.wait_for(f'atriumUI.getState().rev === {lay["rev"]}', timeout=8)
    self.assertEqual(self._probe_preview(c)['tones'], ['ink', 'plum', 'sage', 'ochre'])

    # Custom uploaded icons (cover & contain) render .atrium-mini.is-custom[data-fit] img.atrium-mini-img.
    lay = self._api_ops([
      {'op': 'set_icon', 'item_id': item_by_mid[ws[2]['id']], 'icon_ref': f'sha256:{sha_cover}'},
      {'op': 'set_icon', 'item_id': item_by_mid[ws[4]['id']], 'icon_ref': f'sha256:{sha_contain}'},
    ])
    c.wait_for(f'atriumUI.getState().rev === {lay["rev"]}', timeout=8)
    c.wait_for('(() => { const imgs = Array.from(document.querySelectorAll("#atrium-bar .atrium-tile.is-preview .atrium-mini.is-custom img.atrium-mini-img")); return imgs.length === 2 && imgs.every((im) => im.complete && im.naturalWidth > 0); })()', timeout=8)
    cust = c.eval("""Array.from(document.querySelectorAll('#atrium-bar .atrium-tile.is-preview .atrium-mini.is-custom')).map((m) => ({
      fit: m.getAttribute('data-fit'),
      nw: m.querySelector('img.atrium-mini-img').naturalWidth,
      alt: m.querySelector('img.atrium-mini-img').getAttribute('alt'),
    }))""")
    self.assertEqual(cust[0]['fit'], 'cover', cust)
    self.assertGreater(cust[0]['nw'], 0, cust)
    self.assertEqual(cust[0]['alt'], '', cust)
    self.assertEqual(cust[1]['fit'], 'contain', cust)
    self.assertGreater(cust[1]['nw'], 0, cust)
    self.assertEqual(self._probe_preview(c)['tones'], ['custom:cover', 'custom:contain', 'sage', 'ochre'])

    # Broken/404 custom icon image falls back cleanly to enamel .atrium-mini[data-tone] with zero mini SVG.
    c.eval('document.querySelector("#atrium-bar .atrium-tile.is-preview .atrium-mini.is-custom img.atrium-mini-img").dispatchEvent(new Event("error"))')
    c.wait_for('document.querySelectorAll("#atrium-bar .atrium-tile.is-preview .atrium-mini.is-custom").length === 1', timeout=4)
    fb = c.eval("""(() => {
      const m = document.querySelector('#atrium-bar .atrium-tile.is-preview .atrium-mini');
      return {
        isCustom: m.classList.contains('is-custom'),
        hasFit: m.hasAttribute('data-fit'),
        tone: m.getAttribute('data-tone'),
        hasImg: !!m.querySelector('img'),
        hasSvg: !!m.querySelector('svg'),
      };
    })()""")
    self.assertFalse(fb['isCustom'], fb)
    self.assertFalse(fb['hasFit'], fb)
    self.assertTrue(fb['tone'], fb)
    self.assertFalse(fb['hasImg'], fb)
    self.assertFalse(fb['hasSvg'], fb)

    # 639px <-> 640px boundary transition.
    c.send('Emulation.setDeviceMetricsOverride', {'width': 639, 'height': 844, 'deviceScaleFactor': 1, 'mobile': True})
    c.wait_for('!!document.querySelector("#atrium-bar .atrium-tile.is-overflow.is-folder.is-preview")', timeout=6)
    c.send('Emulation.setDeviceMetricsOverride', {'width': 640, 'height': 844, 'deviceScaleFactor': 1, 'mobile': True})
    c.wait_for('!document.querySelector("#atrium-bar .atrium-tile.is-overflow.is-preview") && !document.querySelector("#atrium-bar svg.atrium-glyph.is-drawer")', timeout=6)
    c.send('Emulation.setDeviceMetricsOverride', {'width': 639, 'height': 844, 'deviceScaleFactor': 1, 'mobile': True})
    c.wait_for('!!document.querySelector("#atrium-bar .atrium-tile.is-overflow.is-folder.is-preview")', timeout=6)
    self._assert_clean(c)


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task404RemoteMobilePreviewE2E(unittest.TestCase):
  board_click = _t335.Task335E2E.board_click
  board_point = staticmethod(_t335.Task335E2E.board_point)
  _click_and_wait_reload = _t335.Task335E2E._click_and_wait_reload
  _start_tls_server = _t335.Task335E2E._start_tls_server
  _stop_server = _t335.Task335E2E._stop_server
  _setup_partner_org = _t335.Task335E2E._setup_partner_org
  _login_chrome_owner = _t335.Task335E2E._login_chrome_owner
  orgs = _t335.Task335E2E.orgs
  _base = _t335.Task335E2E

  @classmethod
  def setUpClass(cls):
    cls._base.setUpClass()
    cls.openssl = cls._base.openssl

  def _post_widget(self, client, cid, title, mode='live'):
    st, data = client.call('POST', f'/api/v1/conversations/{cid}/widgets', {
      'html': _t351.PROBE, 'mode': mode, 'title': title,
      'summary': f'Summary for {title}.', 'height_hint': 120, 'public': {},
    })
    self.assertEqual(st, 201, data)
    return data['message']['id']

  def _ensure_home_conv(self, h_owner):
    st, b = h_owner.call('GET', '/api/v1/board')
    self.assertEqual(st, 200, b)
    for cv in (b.get('conversations') or []):
      if cv.get('kind') in ('project', 'task', 'group'):
        return cv['id']
    st, pr = h_owner.call('POST', '/api/v1/projects', {'name': 'Home Preview Lab'})
    self.assertIn(st, (200, 201), pr)
    return pr['project']['conversation_id']

  def _open_page(self, base, width=390, height=844, theme='light'):
    c = Chrome(ignore_cert_errors=True).open_page(width, height, mobile=width < 640)
    self.addCleanup(c.close)
    c.send('Emulation.setEmulatedMedia', {'features': [{'name': 'prefers-color-scheme', 'value': theme}]})
    self._login_chrome_owner(c, base)
    return c

  def _clean_console(self, c):
    bad = [e for e in c.console_problems() if not any(a in e for a in _ALLOWED_CONSOLE)]
    self.assertEqual(bad, [], bad)

  def test_remote_dimmed_clears_on_reconnect_and_non_owner_exclusion(self):
    o = self.orgs('mprev')
    home, partner, org_id = o['home'], o['partner'], o['partner_org']
    h_owner = o['h_owner']
    p_cid = partner['e_proj']['conversation_id']
    h_cid = self._ensure_home_conv(h_owner)
    local_mid = self._post_widget(h_owner, h_cid, 'Local Pin', mode='static')
    r_mid1 = self._post_widget(partner['e_agent'], p_cid, 'Remote Root')
    r_mid2 = self._post_widget(partner['e_agent'], p_cid, 'Remote Folded')

    st, lay = h_owner.call('GET', '/api/v1/atrium')
    self.assertEqual(st, 200, lay)
    st, lay = h_owner.call('POST', '/api/v1/atrium/ops', {
      'expected_rev': lay['rev'],
      'ops': [
        # Task #430: a new pin goes to the left, so the local pin comes second to lead.
        {'op': 'remote_pin', 'saved_guest_org_id': org_id, 'remote_conv_id': p_cid, 'remote_message_id': r_mid1,
         'cached_title': 'Remote Root', 'label': 'Remote Root', 'icon_ref': 'glyph:spark:dusk', 'folder_id': None, 'before': None},
        {'op': 'pin', 'widget_message_id': local_mid, 'label': 'Local Pin', 'icon_ref': 'glyph:board:sage', 'folder_id': None, 'before': None},
        {'op': 'folder_create', 'name': 'Ext', 'before': None, 'temp_id': 'fe'},
        {'op': 'remote_pin', 'saved_guest_org_id': org_id, 'remote_conv_id': p_cid, 'remote_message_id': r_mid2,
         'cached_title': 'Remote Folded', 'label': 'Remote Folded', 'icon_ref': 'glyph:doc:clay', 'folder_id': 'fe', 'before': None},
      ],
    })
    self.assertEqual(st, 200, lay)
    r_item1 = next(x for x in lay['remote_items'] if x['remote_message_id'] == r_mid1)

    # Boot disconnected so both remote preview minis render dimmed (0.55 / saturate(0.35)).
    h_owner.call('PATCH', f'/api/v1/federation/saved-orgs/{org_id}', {'cred_kind': 'none'})
    c = self._open_page(home['base'], 390, 844, theme='light')
    c.wait_for('!!document.querySelector("#atrium-bar .atrium-tile.is-overflow.is-folder.is-preview")', timeout=10)
    dis = c.eval("""(() => {
      const tile = document.querySelector('#atrium-bar .atrium-tile.is-overflow.is-folder.is-preview');
      const minis = Array.from(tile.querySelectorAll('.atrium-mini'));
      return minis.map((m) => ({
        tone: m.classList.contains('is-ghost') ? 'ghost' : m.getAttribute('data-tone'),
        dimmed: m.classList.contains('is-dimmed'),
        opacity: getComputedStyle(m).opacity,
        filter: getComputedStyle(m).filter,
      }));
    })()""")
    self.assertEqual([m['tone'] for m in dis], ['sage', 'dusk', 'clay', 'ghost'], dis)
    self.assertFalse(dis[0]['dimmed'], dis)
    self.assertTrue(dis[1]['dimmed'] and dis[2]['dimmed'], dis)
    self.assertEqual(dis[1]['opacity'], '0.55', dis)
    self.assertIn('saturate(0.35)', dis[1]['filter'], dis)

    # Restore saved credentials and silently reconnect via clicking the remote tile in the drawer.
    h_owner.call('PATCH', f'/api/v1/federation/saved-orgs/{org_id}', {
      'cred_kind': 'shell_token',
      'token': partner['shell']['token'],
      'cred_expires_at': partner['shell']['expires_at'],
    })
    self.board_click(c, '#atrium-bar [data-at-overflow="1"]')
    rid1 = r_item1['id']
    c.wait_for(f'!!document.querySelector("#atrium-drawer-sheet [data-at-remote-item=\'{rid1}\']")', timeout=6)
    self.board_click(c, f'#atrium-drawer-sheet [data-at-remote-item="{rid1}"]')
    c.wait_for('document.querySelectorAll("#atrium-bar .atrium-tile.is-preview .atrium-mini.is-dimmed").length === 0', timeout=12)
    conn = c.eval("""Array.from(document.querySelectorAll('#atrium-bar .atrium-tile.is-preview .atrium-mini')).map((m) => ({
      tone: m.classList.contains('is-ghost') ? 'ghost' : m.getAttribute('data-tone'),
      dimmed: m.classList.contains('is-dimmed'),
      opacity: getComputedStyle(m).opacity,
    }))""")
    self.assertEqual([m['tone'] for m in conn], ['sage', 'dusk', 'clay', 'ghost'], conn)
    self.assertTrue(all(not m['dimmed'] and m['opacity'] == '1' for m in conn[:3]), conn)

    # Non-Owner projection: Consul & Senator see only the 1 local mini + 3 ghosts (zero remote minis).
    for role in ('consul', 'senator'):
      c.eval('S.role = "owner"; atriumUI.onRuntimes([]); true')
      c.wait_for('document.querySelectorAll("#atrium-bar .atrium-tile.is-preview .atrium-mini:not(.is-ghost)").length === 3', timeout=6)
      c.eval(f"""(() => {{
        S.role = {json.dumps(role)};
        atriumUI.onRuntimes([]);
      }})(), true""")
      c.wait_for('document.querySelectorAll("#atrium-bar .atrium-tile.is-preview .atrium-mini:not(.is-ghost)").length === 1', timeout=6)
      ro = c.eval("""Array.from(document.querySelectorAll('#atrium-bar .atrium-tile.is-preview .atrium-mini')).map((m) => m.classList.contains('is-ghost') ? 'ghost' : m.getAttribute('data-tone'))""")
      self.assertEqual(ro, ['sage', 'ghost', 'ghost', 'ghost'], f'{role}: {ro}')
    c.eval('S.role = "guest"; atriumUI.on("reset"); true')
    c.wait_for('!document.getElementById("atrium-bar")', timeout=5)
    self._clean_console(c)


if __name__ == '__main__':
  unittest.main()
