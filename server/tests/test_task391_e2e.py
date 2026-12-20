"""Headless Chrome E2E tests for Task #391 Part 1 (Atrium Custom Icon Library & Picker).

Verifies (desktop 1440x900 Light/Dark & phone 390x844 Light/Dark, synthetic fixtures):
  - Built-in / Custom tabs (defaulting to Built-in for glyph items, Custom for sha256 items).
  - Leading dashed Upload cell, 503 error + Retry, cover & contain uploads.
  - Top-bar Direction B custom tiles (.atrium-tile.is-custom > .atrium-art > img),
    folder 2x2 minis, and onerror auto-glyph fallback without broken-image icons.
  - Inline Rename & confirm-level in-use Delete reverting items to auto glyphs.
  - Role-faked Senator icon-only mode ('Change icon…', read-only label + hint).
  - Phone < 640px >= 44x44 touch targets & >= 58px custom grid cells, 0 overflow, 0 JS/CSP errors.
"""

import base64
import hashlib
import os
from pathlib import Path
import sys
import unittest
from unittest import mock

TESTS_DIR = Path(__file__).resolve().parent
for _p in (TESTS_DIR.parent, TESTS_DIR, TESTS_DIR / 'js'):
  if str(_p) not in sys.path:
    sys.path.insert(0, str(_p))

import qa_board as board  # noqa: E402
from cdp import CHROME_REQUIRED, Chrome, find_chrome  # noqa: E402
from lyra_server import atrium as atrium_mod  # noqa: E402
from lyra_server.events import ApiError  # noqa: E402


# Valid 1x1 lossless WebP (decoded natively by Chrome without Pillow).
_TINY_WEBP_BASE64 = 'UklGRh4AAABXRUJQVlA4TBEAAAAvAAAAAAfQ//73v/+BiOh/AAA='


def _real_tiny_webp(tag=b'1'):
  """Produce distinct valid WebP bytes (appends ignored RIFF padding chunk so sha256 differs)."""
  raw = base64.b64decode(_TINY_WEBP_BASE64)
  payload = hashlib.sha256(tag).digest()
  chunk = b'LYRA' + len(payload).to_bytes(4, 'little') + payload
  out = bytearray(raw + chunk)
  out[4:8] = (len(out) - 8).to_bytes(4, 'little')
  return bytes(out)


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task391CustomIconsE2E(unittest.TestCase):

  @classmethod
  def setUpClass(cls):
    if not find_chrome():
      raise RuntimeError(CHROME_REQUIRED)

  def setUp(self):
    self.home = board.SeededBoard()
    self.addCleanup(self.home.close)
    self.home.seed()
    self.conv = self.home.task_conv

  def _make_widget(self, title='App One'):
    return self.home.agents['dario'].call('POST', f'/api/v1/conversations/{self.conv}/widgets', {
      'html': f'<!doctype html><html><body><p>{title}</p></body></html>',
      'mode': 'live',
      'title': title,
      'summary': 'Ready',
      'height_hint': 140,
      'public': {},
    })['message']

  def _pin(self, mid, *, icon_ref='auto', folder_id=None):
    cur = self.home.owner.call('GET', '/api/v1/atrium')
    return self.home.owner.call('POST', '/api/v1/atrium/ops', {
      'expected_rev': cur['rev'],
      'ops': [{'op': 'pin', 'widget_message_id': mid, 'icon_ref': icon_ref, 'folder_id': folder_id, 'before': None}],
    })

  def _open_board(self, width, height, theme='light'):
    mobile = width < 640
    c = Chrome().open_page(width, height, mobile=mobile)
    self.addCleanup(c.close)
    c.send('Emulation.setDeviceMetricsOverride', {
      'width': width, 'height': height, 'deviceScaleFactor': 1, 'mobile': mobile,
    })
    feats = [{'name': 'prefers-color-scheme', 'value': theme}]
    if mobile:
      feats.extend([
        {'name': 'pointer', 'value': 'coarse'},
        {'name': 'hover', 'value': 'none'},
      ])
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
    c.wait_for("!!S.board && document.querySelectorAll('#atrium-bar .atrium-cell').length >= 1", timeout=15)
    return c

  def _assert_clean(self, c):
    res = c.eval('({ errs: window.__errs || [], csp: window.__csp || [] })')
    self.assertEqual(res['errs'], [], f'JS errors: {res["errs"]}')
    self.assertEqual(res['csp'], [], f'CSP violations: {res["csp"]}')

  def _click(self, c, selector):
    pt = c.eval(f"""(() => {{
      const el = document.querySelector({selector!r});
      if (!el) return null;
      el.scrollIntoView({{ block: 'center', inline: 'center' }});
      const r = el.getBoundingClientRect();
      if (!r.width || !r.height) return null;
      return {{ x: r.left + r.width / 2, y: r.top + r.height / 2 }};
    }})()""")
    self.assertIsNotNone(pt, f'element not clickable: {selector}')
    c.send('Input.dispatchMouseEvent', {'type': 'mouseMoved', 'x': pt['x'], 'y': pt['y']})
    c.send('Input.dispatchMouseEvent', {'type': 'mousePressed', 'x': pt['x'], 'y': pt['y'], 'button': 'left', 'clickCount': 1})
    c.send('Input.dispatchMouseEvent', {'type': 'mouseReleased', 'x': pt['x'], 'y': pt['y'], 'button': 'left', 'clickCount': 1})

  def _stub_upload(self, tag=b'cov', *, fit='cover'):
    out = _real_tiny_webp(tag)
    sha = hashlib.sha256(out).hexdigest()
    return mock.patch.object(atrium_mod, 'sanitize_atrium_icon', return_value=(out, sha, fit, 256, 256)), sha

  def test_desktop_upload_retry_rename_folder_mini_fallback_and_delete(self):
    w1 = self._make_widget('Poker Table')
    w2 = self._make_widget('Music Box')
    p1 = self._pin(w1['id'])
    i1 = next(x['id'] for x in p1['items'] if x['widget_message_id'] == w1['id'])
    cur = self.home.owner.call('GET', '/api/v1/atrium')
    self.home.owner.call('POST', '/api/v1/atrium/ops', {
      'expected_rev': cur['rev'],
      'ops': [
        {'op': 'folder_create', 'name': 'Tools', 'temp_id': 'f1'},
        {'op': 'pin', 'widget_message_id': w2['id'], 'folder_id': 'f1', 'icon_ref': 'auto'},
      ],
    })

    for theme in ('light', 'dark'):
      with self.subTest(theme=theme):
        c = self._open_board(1440, 900, theme)
        c.wait_for(f"!!document.querySelector('#atrium-bar [data-at-item=\"{i1}\"]')", timeout=10)

        # Open picker on i1: defaults to Built-in for glyph items.
        c.eval(f"atriumUI.openPicker({{ mode: 'edit', itemId: {i1}, anchor: document.querySelector('#atrium-bar [data-at-item=\"{i1}\"]') }})")
        c.wait_for("!!(document.querySelector('.atrium-pop.is-picker') && document.getElementById('atrium-tab-custom'))", timeout=6)
        self.assertEqual(c.eval("document.getElementById('atrium-tab-builtin').getAttribute('aria-selected')"), 'true')

        # Switch to Custom tab: verify empty state + Upload cell.
        self._click(c, '#atrium-tab-custom')
        c.wait_for("(document.querySelector('.atrium-custom-empty')?.textContent || '').includes('No custom icons yet')", timeout=5)
        self.assertIn('No custom icons yet', c.eval("document.querySelector('.atrium-custom-empty').textContent"))

        # First upload fails with 503 -> verify error copy & Retry button, then Retry succeeds as 'cover'.
        fail_msg = 'Icon uploads are unavailable on this server.'
        with mock.patch.object(atrium_mod, '_pillow_webp', side_effect=ApiError(503, 'image_processing_unavailable', fail_msg)):
          c.eval("""(() => {
            const dt = new DataTransfer();
            dt.items.add(new File([new Uint8Array([137,80,78,71,13,10,26,10,1])], 'cover-art.png', { type: 'image/png' }));
            const inp = document.querySelector('.atrium-pop.is-picker input[type="file"]');
            inp.files = dt.files;
            inp.dispatchEvent(new Event('change', { bubbles: true }));
          })()""")
          c.wait_for("!!document.querySelector('.atrium-err-retry')", timeout=6)
          self.assertIn('Icon uploads are unavailable on this server.', c.eval("document.querySelector('.atrium-picker-err').textContent"))

        ctx_cov, sha_cov = self._stub_upload(f'cov-{theme}'.encode(), fit='cover')
        with ctx_cov:
          self._click(c, '.atrium-err-retry')
          c.wait_for(f"!!document.querySelector('.atrium-custom-cell[data-sha=\"{sha_cov}\"][aria-pressed=\"true\"]')", timeout=8)

        # Upload a 'contain' icon through real POST /api/v1/atrium/icons.
        ctx_con, sha1 = self._stub_upload(f'con-{theme}'.encode(), fit='contain')
        with ctx_con:
          c.eval("""(() => {
            const dt = new DataTransfer();
            dt.items.add(new File([new Uint8Array([137,80,78,71,13,10,26,10,2])], 'alpha-logo.png', { type: 'image/png' }));
            const inp = document.querySelector('.atrium-pop.is-picker input[type="file"]');
            inp.files = dt.files;
            inp.dispatchEvent(new Event('change', { bubbles: true }));
          })()""")
          c.wait_for(f"!!document.querySelector('.atrium-custom-cell[data-sha=\"{sha1}\"][aria-pressed=\"true\"]')", timeout=8)

        # Verify rename inline inside management strip.
        self._click(c, '.atrium-custom-strip button.atrium-strip-btn:not(.is-danger)')
        c.wait_for("!!document.querySelector('.atrium-strip-rename input')", timeout=4)
        c.eval("""(() => {
          const inp = document.querySelector('.atrium-strip-rename input');
          inp.value = 'Star Logo';
          inp.dispatchEvent(new Event('input', { bubbles: true }));
        })()""")
        self._click(c, '.atrium-strip-rename button.primary')
        c.wait_for("document.querySelector('.atrium-strip-name')?.textContent === 'Star Logo'", timeout=6)

        # Save item i1 with custom 'contain' icon -> top-bar tile renders .is-custom[data-fit="contain"] > .atrium-art > img.
        self._click(c, '.atrium-pop.is-picker button[type="submit"]')
        c.wait_for(f"!document.querySelector('.atrium-pop.is-picker') && !!document.querySelector('#atrium-bar [data-at-item=\"{i1}\"] .atrium-tile.is-custom[data-fit=\"contain\"] .atrium-art img')", timeout=8)
        tile_chk = c.eval(f"""(() => {{
          const t = document.querySelector('#atrium-bar [data-at-item="{i1}"] .atrium-tile.is-custom');
          const img = t.querySelector('img');
          return {{
            fit: t.getAttribute('data-fit'),
            ov: getComputedStyle(t).overflow,
            artOv: getComputedStyle(t.querySelector('.atrium-art')).overflow,
            alt: img.getAttribute('alt'),
            nw: img.naturalWidth,
          }};
        }})()""")
        self.assertEqual(tile_chk['fit'], 'contain', tile_chk)
        self.assertNotEqual(tile_chk['ov'], 'hidden', tile_chk)
        self.assertEqual(tile_chk['artOv'], 'hidden', tile_chk)
        self.assertEqual(tile_chk['alt'], '', tile_chk)
        self.assertGreater(tile_chk['nw'], 0, tile_chk)

        # Apply same custom icon to w2 inside folder -> verify 2x2 folder mini renders .atrium-mini.is-custom.
        st_l = self.home.owner.call('GET', '/api/v1/atrium')
        i2 = next(x['id'] for x in st_l['items'] if x['widget_message_id'] == w2['id'])
        self.home.owner.call('POST', '/api/v1/atrium/ops', {
          'expected_rev': st_l['rev'],
          'ops': [{'op': 'set_icon', 'item_id': i2, 'icon_ref': f'sha256:{sha1}'}],
        })
        c.eval("atriumUI.fetchLayout()")
        c.wait_for("!!document.querySelector('#atrium-bar .atrium-mini.is-custom img')", timeout=6)

        # Verify onerror fallback swaps broken image cleanly to auto-glyph tile.
        c.eval(f"""(() => {{
          const img = document.querySelector('#atrium-bar [data-at-item="{i1}"] .atrium-custom-img');
          img.dispatchEvent(new Event('error'));
        }})()""")
        c.wait_for(f"!!document.querySelector('#atrium-bar [data-at-item=\"{i1}\"] .atrium-tile[data-tone] svg.atrium-glyph')", timeout=4)

        # Re-open picker on i1 (defaults to Custom tab!), open confirm-level Delete, confirm -> resets to built-in.
        c.eval(f"atriumUI.openPicker({{ mode: 'edit', itemId: {i1}, anchor: document.querySelector('#atrium-bar [data-at-item=\"{i1}\"]') }})")
        c.wait_for("document.getElementById('atrium-tab-custom')?.getAttribute('aria-selected') === 'true' && document.querySelector('.atrium-usage-badge')?.textContent === '2'", timeout=6)
        self._click(c, '.atrium-custom-strip button.is-danger')
        c.wait_for("!!document.querySelector('.atrium-del-preview')", timeout=4)
        del_txt = c.eval("document.querySelector('.atrium-pop[aria-label=\"Delete custom icon\"]').textContent")
        self.assertIn('Used by 2 Atrium apps', del_txt)
        self.assertIn('They switch back to their built-in icons.', del_txt)
        self._click(c, '.atrium-pop[aria-label="Delete custom icon"] button.is-danger')
        c.wait_for(f"!document.querySelector('.atrium-custom-cell[data-sha=\"{sha1}\"]')", timeout=6)

        # Delete the unused cover icon too so next subTest theme starts clean.
        self._click(c, f'.atrium-custom-cell[data-sha="{sha_cov}"]')
        c.wait_for("!!document.querySelector('.atrium-custom-strip button.is-danger')", timeout=4)
        self._click(c, '.atrium-custom-strip button.is-danger')
        c.wait_for('!!document.querySelector(\'.atrium-pop[aria-label="Delete custom icon"]\')', timeout=4)
        self.assertFalse(c.eval("!!document.querySelector('.atrium-del-preview')"))
        self._click(c, '.atrium-pop[aria-label="Delete custom icon"] button.is-danger')
        c.wait_for(f"!document.querySelector('.atrium-custom-cell[data-sha=\"{sha_cov}\"]')", timeout=6)
        self.assertEqual(self.home.owner.call('GET', '/api/v1/atrium/icons')['count'], 0)
        self._assert_clean(c)

  def test_phone_touch_targets_and_role_faked_senator_icon_only_modal(self):
    w = self._make_widget('Mobile App')
    p = self._pin(w['id'])
    iid = next(x['id'] for x in p['items'] if x['widget_message_id'] == w['id'])

    for theme in ('light', 'dark'):
      with self.subTest(theme=theme):
        c = self._open_board(390, 844, theme)
        c.eval(f"""(() => {{
          const origRole = S.role;
          const st = atriumUI.getState().layout;
          const target = st.items.find((x) => x.id === {iid});
          const origPinnedBy = target.pinned_by;
          target.pinned_by = 99999;
          S.role = 'senator';
          atriumUI.openPicker({{ mode: 'edit', itemId: {iid}, anchor: document.querySelector('#atrium-bar .atrium-cell') }});
          window.__orig391 = {{ role: origRole, target, pinnedBy: origPinnedBy }};
        }})()""")
        c.wait_for("!!document.querySelector('.atrium-pop.is-picker')", timeout=6)
        self._click(c, '#atrium-tab-custom')
        c.wait_for("(document.querySelector('.atrium-custom-empty')?.textContent || '').includes('No custom icons yet')", timeout=5)
        geo = c.eval("""(() => {
          const pop = document.querySelector('.atrium-pop.is-picker');
          const tab = document.getElementById('atrium-tab-custom');
          const up = document.querySelector('.atrium-upload-cell');
          const footBtn = pop.querySelector('.atrium-picker-foot button.primary');
          const hint = pop.querySelector('.atrium-readonly-hint');
          const inp = pop.querySelector('.atrium-picker-input');
          return {
            isSheet: pop.classList.contains('is-sheet'),
            tabH: Math.round(tab.getBoundingClientRect().height),
            upH: Math.round(up.getBoundingClientRect().height),
            footH: Math.round(footBtn.getBoundingClientRect().height),
            hint: hint ? hint.textContent.trim() : '',
            hasLabelInput: !!inp,
            overflow: document.documentElement.scrollWidth > window.innerWidth + 1,
          };
        })()""")
        self.assertTrue(geo['isSheet'], geo)
        self.assertGreaterEqual(geo['tabH'], 44, geo)
        self.assertGreaterEqual(geo['upH'], 58, geo)
        self.assertGreaterEqual(geo['footH'], 44, geo)
        self.assertEqual(geo['hint'], 'Only the pinner or Owner can rename', geo)
        self.assertFalse(geo['hasLabelInput'], geo)
        self.assertFalse(geo['overflow'], geo)
        c.eval("window.__orig391.target.pinned_by = window.__orig391.pinnedBy; S.role = window.__orig391.role; atriumUI.closePopovers(false);")
        self._assert_clean(c)


if __name__ == '__main__':
  unittest.main()
