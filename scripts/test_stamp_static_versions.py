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
