"""Tests for scripts/verify_pin.py (stdlib unittest)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
sys.path.insert(0, str(HERE))

import stamp_static_versions as stamper  # noqa: E402
import verify_pin  # noqa: E402


class VerifyPinTests(unittest.TestCase):
  def setUp(self):
    tmp = tempfile.TemporaryDirectory()
    self.addCleanup(tmp.cleanup)
    self.root = Path(tmp.name)
    self.env = {k: v for k, v in os.environ.items() if not k.upper().startswith('GIT_')}
    self.env.update(
      GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL=os.devnull, GIT_ALLOW_PROTOCOL='file',
      GIT_AUTHOR_NAME='Test', GIT_COMMITTER_NAME='Test',
      GIT_AUTHOR_EMAIL='test@lyra.invalid', GIT_COMMITTER_EMAIL='test@lyra.invalid',
    )
    self.git('init', '-q', '--template=', '-b', 'main')
    static = self.root / 'server' / 'lyra_server' / 'static'
    static.mkdir(parents=True)
    (self.root / 'server' / 'lyra_server' / 'db.py').write_text('SCHEMA_VERSION = 46\n', encoding='utf-8')
    (static / 'app.js').write_text("console.log('base');\n", encoding='utf-8')
    (static / 'lazy.js').write_text(
      '(function () {\n  /* LYRA_ASSET_VERSIONS_START */\n  var VERSIONS = {\n  };\n'
      '  /* LYRA_ASSET_VERSIONS_END */\n})();\n', encoding='utf-8')
    (static / 'index.html').write_text(
      '<!doctype html><head>\n<link rel="stylesheet" href="/static/app.css">\n'
      '<script src="/static/lazy.js" defer></script>\n<script src="/static/app.js" defer></script>\n</head>\n',
      encoding='utf-8')
    (static / 'app.css').write_text('body { margin: 0; }\n', encoding='utf-8')
    stamper.stamp_static(static, check=False)
    (self.root / 'server' / 'tests').mkdir(parents=True)
    (self.root / 'server' / 'tests' / 'test_placeholder.py').write_text('# placeholder\n', encoding='utf-8')
    (self.root / 'scripts').mkdir(parents=True)
    (self.root / 'scripts' / 'placeholder.py').write_text('"""placeholder."""\n', encoding='utf-8')
    (self.root / 'connectors' / 'legatus').mkdir(parents=True)
    (self.root / 'connectors' / 'legatus' / 'placeholder.txt').write_text('placeholder\n', encoding='utf-8')
    self.git('add', '.')
    self.git('commit', '-qm', 'Base snapshot')
    self.git('checkout', '-qb', 'feature')
    (self.root / 'scripts' / 'feature.py').write_text('VALUE = 1\n', encoding='utf-8')
    self.git('add', '.')
    self.git('commit', '-qm', 'Feature change')

  def git(self, *args):
    return subprocess.check_output(['git', *args], cwd=self.root, env=self.env, text=True).strip()

  def run_cli(self, *args):
    return subprocess.run([sys.executable, '-B', str(HERE / 'verify_pin.py'), '--root', str(self.root), *args],
                          capture_output=True, text=True, env=self.env)

  def test_clean_fast_forward_branch_is_verified(self):
    report = verify_pin.build_report(self.root, ref='feature', base='main')
    self.assertEqual(report['ahead'], 1)
    self.assertEqual(report['behind'], 0)
    self.assertTrue(report['merge_tree_matches_head'])
    self.assertEqual(report['merge_tree'], report['head_tree'])
    self.assertEqual(report['changed_files'], 1)
    self.assertGreaterEqual(report['insertions'], 1)
    self.assertEqual(report['schema_version'], 46)
    self.assertTrue(report['diff_check_ok'])
    self.assertTrue(report['static_stamps_ok'])
    self.assertGreater(report['cold_gzip_bytes'], 0)
    self.assertTrue(report['cold_gzip_ok'])
    self.assertEqual(report['cold_gzip_headroom'], verify_pin.COLD_GZIP_BUDGET - report['cold_gzip_bytes'])
    self.assertEqual(report['py39_ast_checked'], 1)
    self.assertTrue(report['py39_ast_ok'])
    self.assertEqual(report['public_audit_findings'], 0)
    self.assertTrue(report['verified'])
    text = verify_pin.format_report(report)
    self.assertIn('merge-tree == HEAD^{tree}: yes', text)
    self.assertIn('Py3.9 AST: ok (1 changed .py files)', text)
    self.assertIn('VERIFIED', text)
    res = self.run_cli('--ref', 'feature', '--base', 'main', '--json')
    self.assertEqual(res.returncode, 0, res.stderr)
    payload = json.loads(res.stdout)
    self.assertEqual(payload['head'], report['head'])
    self.assertTrue(payload['verified'])
    human = self.run_cli('--ref', 'feature', '--base', 'main')
    self.assertEqual(human.returncode, 0, human.stderr)
    self.assertIn('VERIFIED', human.stdout)

  def test_advanced_base_breaks_merge_tree_pin(self):
    self.git('checkout', '-q', 'main')
    (self.root / 'main-extra.txt').write_text('extra\n', encoding='utf-8')
    self.git('add', '.')
    self.git('commit', '-qm', 'Main moved')
    report = verify_pin.build_report(self.root, ref='feature', base='main')
    self.assertEqual(report['ahead'], 1)
    self.assertEqual(report['behind'], 1)
    self.assertNotEqual(report['merge_tree'], report['head_tree'])
    self.assertFalse(report['merge_tree_matches_head'])
    self.assertFalse(report['verified'])
    res = self.run_cli('--ref', 'feature', '--base', 'main')
    self.assertEqual(res.returncode, 1)
    self.assertIn('NOT VERIFIED', res.stdout)

  def test_stale_stamps_whitespace_and_py39_syntax_are_reported(self):
    self.git('checkout', '-q', 'feature')
    static = self.root / 'server' / 'lyra_server' / 'static'
    (static / 'app.js').write_text("console.log('changed');\n", encoding='utf-8')
    (self.root / 'scripts' / 'bad_syntax.py').write_text(
      'def bad(x):\n    match x:\n        case 1:\n            return x\n', encoding='utf-8')
    (self.root / 'note.txt').write_text('trailing space \n', encoding='utf-8')
    self.git('add', '.')
    self.git('commit', '-qm', 'Unstamped syntax and whitespace')
    report = verify_pin.build_report(self.root, ref='feature', base='main')
    self.assertFalse(report['static_stamps_ok'])
    self.assertFalse(report['py39_ast_ok'])
    self.assertTrue(any('bad_syntax.py' in item for item in report['py39_ast_failures']))
    self.assertFalse(report['diff_check_ok'])
    self.assertFalse(report['verified'])
    text = verify_pin.format_report(report)
    self.assertIn('static stamps: FAIL', text)
    self.assertIn('Py3.9 AST: FAIL', text)

  def test_cold_gzip_budget_and_missing_asset(self):
    with tempfile.TemporaryDirectory() as tmp:
      static = Path(tmp)
      (static / 'index.html').write_text(
        '<script src="/static/big.bin"></script><script src="/static/big.bin?v=1"></script>\n', encoding='utf-8')
      (static / 'big.bin').write_bytes(os.urandom(400_000))
      size, ok, error = verify_pin._cold_gzip(static)
      self.assertFalse(ok)
      self.assertIsNone(error)
      self.assertGreater(size, verify_pin.COLD_GZIP_BUDGET)
      (static / 'index.html').write_text('<script src="/static/missing.js"></script>\n', encoding='utf-8')
      size, ok, error = verify_pin._cold_gzip(static)
      self.assertIsNone(size)
      self.assertFalse(ok)
      self.assertIn('missing', error)


if __name__ == '__main__':
  unittest.main()
