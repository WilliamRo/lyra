import hashlib
from pathlib import Path
import shutil
import tempfile
import unittest

import stamp_static_versions as stamper


class StampStaticVersionsTests(unittest.TestCase):
  def _make_tree(self, root: Path):
    (root / 'app.js').write_text('console.log("v1");\n', encoding='utf-8')
    (root / 'app.css').write_text('body { margin: 0; }\n', encoding='utf-8')
    (root / 'vendor' / 'katex').mkdir(parents=True)
    (root / 'vendor' / 'katex' / 'katex.min.js').write_text('/* katex */\n', encoding='utf-8')
    (root / 'lazy.js').write_text(
      '(function () {\n'
      '  /* LYRA_ASSET_VERSIONS_START */\n'
      '  var VERSIONS = {\n'
      '  };\n'
      '  /* LYRA_ASSET_VERSIONS_END */\n'
      '})();\n',
      encoding='utf-8',
    )
    (root / 'index.html').write_text(
      '<!doctype html><head>\n'
      '<link rel="stylesheet" href="/static/app.css">\n'
      '<script src="/static/lazy.js" defer></script>\n'
      '<script src="/static/app.js" defer></script>\n'
      '</head>\n',
      encoding='utf-8',
    )

  def test_install_icons_stamp_through_manifest_without_hashing_avatars(self):
    with tempfile.TemporaryDirectory() as tmp:
      static = Path(tmp)
      self._make_tree(static)
      index = static / 'index.html'
      index.write_bytes(b'<link rel="manifest" href="/static/manifest.webmanifest">\n'
                        b'<link rel="apple-touch-icon" href="/static/touch.png">\n')
      manifest = static / 'manifest.webmanifest'
      manifest.write_bytes(b'{"icons":[{"src":"/static/icon.png"}]}')
      (static / 'touch.png').write_bytes(b'touch')
      icon = static / 'icon.png'
      icon.write_bytes(b'first')
      (static / 'avatars').mkdir()
      avatar = static / 'avatars' / 'other.png'
      avatar.write_bytes(b'avatar')
      stamper.stamp_static(static)
      before = manifest.read_bytes(), index.read_bytes()
      avatar.write_bytes(b'new avatar')
      self.assertEqual(stamper.stamp_static(static, check=True), (True, []))
      icon.write_bytes(b'second')
      self.assertEqual(stamper.stamp_static(static, check=True), (False, [manifest.name, index.name]))
      self.assertEqual((manifest.read_bytes(), index.read_bytes()), before)
      stamper.stamp_static(static)
      self.assertIn('/static/icon.png?v=' + stamper.sha256_8(b'second'), manifest.read_text())
      self.assertIn('/static/manifest.webmanifest?v=' + stamper.sha256_8(manifest.read_bytes()), index.read_text())
      self.assertIn('/static/touch.png?v=' + stamper.sha256_8(b'touch'), index.read_text())
      self.assertEqual(stamper.stamp_static(static, check=True), (True, []))

  def test_stamp_is_deterministic_idempotent_and_detects_staleness(self):
    with tempfile.TemporaryDirectory() as tmp:
      static = Path(tmp)
      self._make_tree(static)

      ok, changed = stamper.stamp_static(static, check=True)
      self.assertFalse(ok)
      self.assertEqual(changed, ['lazy.js', 'index.html'])

      ok, changed = stamper.stamp_static(static, check=False)
      self.assertFalse(ok)
      self.assertEqual(changed, ['lazy.js', 'index.html'])

      # Second pass is a strict no-op.
      ok, changed = stamper.stamp_static(static, check=True)
      self.assertTrue(ok)
      self.assertEqual(changed, [])

      # Verify hash order: app.js -> lazy.js -> index.html.
      app_h = hashlib.sha256((static / 'app.js').read_bytes()).hexdigest()[:8]
      lazy_h = hashlib.sha256((static / 'lazy.js').read_bytes()).hexdigest()[:8]
      idx = (static / 'index.html').read_text(encoding='utf-8')
      self.assertIn(f'/static/app.js?v={app_h}', idx)
      self.assertIn(f'/static/lazy.js?v={lazy_h}', idx)
      self.assertIn(f'"vendor/katex/katex.min.js"', (static / 'lazy.js').read_text(encoding='utf-8'))

      # Mutating any deferred asset invalidates lazy.js and index.html (via lazy.js hash).
      (static / 'vendor' / 'katex' / 'katex.min.js').write_text('/* katex v2 */\n', encoding='utf-8')
      ok, changed = stamper.stamp_static(static, check=True)
      self.assertFalse(ok)
      self.assertEqual(changed, ['lazy.js', 'index.html'])

      # Re-stamping brings check back to green.
      stamper.stamp_static(static, check=False)
      ok, changed = stamper.stamp_static(static, check=True)
      self.assertTrue(ok)
      self.assertEqual(changed, [])

      # Always writes canonical LF bytes matching the hashed bytes (even if input had CRLF).
      lazy_bytes = (static / 'lazy.js').read_bytes()
      index_bytes = (static / 'index.html').read_bytes()
      self.assertNotIn(b'\r\n', lazy_bytes)
      self.assertNotIn(b'\r\n', index_bytes)
      (static / 'lazy.js').write_bytes(lazy_bytes.replace(b'\n', b'\r\n'))
      ok, changed = stamper.stamp_static(static, check=True)
      self.assertFalse(ok)
      self.assertIn('lazy.js', changed)
      stamper.stamp_static(static, check=False)
      self.assertNotIn(b'\r\n', (static / 'lazy.js').read_bytes())
      ok, changed = stamper.stamp_static(static, check=True)
      self.assertTrue(ok)
      self.assertEqual(changed, [])


if __name__ == '__main__':
  unittest.main()
