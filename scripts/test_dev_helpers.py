"""Tests for scripts/test.py (stdlib unittest)."""

from __future__ import annotations

import importlib.util
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent


def _load_runner():
  spec = importlib.util.spec_from_file_location('scripts_test_runner', HERE / 'test.py')
  mod = importlib.util.module_from_spec(spec)
  spec.loader.exec_module(mod)
  return mod


test_runner = _load_runner()


def _make_stub_exe(path: Path, body: str = '#!/bin/sh\nexit 0\n') -> Path:
  path.write_text(body, encoding='utf-8')
  path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
  return path


class FindPython311Tests(unittest.TestCase):
  def test_prefers_current_interpreter_when_already_311_plus(self):
    called = []
    found = test_runner.find_python311(
      current_exe='/fake/python3.11',
      current_version=(3, 11),
      env={},
      which=lambda _: called.append('which'),
      probe=lambda _: (3, 12),
      fixed_candidates=(),
    )
    self.assertEqual(found, '/fake/python3.11')
    self.assertEqual(called, [])

  def test_falls_back_to_fixed_and_path_candidates_when_current_is_39(self):
    with tempfile.TemporaryDirectory() as tmp:
      root = Path(tmp)
      cur39 = _make_stub_exe(root / 'py39')
      old310 = _make_stub_exe(root / 'py310')
      good311 = _make_stub_exe(root / 'py311')
      versions = {
        str(cur39): (3, 9),
        str(old310): (3, 10),
        str(good311): (3, 11),
      }
      # Fixed candidate is 3.10 (skipped); PATH provides 3.11.
      found = test_runner.find_python311(
        current_exe=str(cur39),
        current_version=(3, 9),
        env={},
        fixed_candidates=(str(root / 'missing'), str(old310)),
        path_names=('python3.11', 'python3.12'),
        which=lambda name: str(good311) if name == 'python3.11' else None,
        probe=lambda exe: versions.get(exe),
      )
      self.assertEqual(found, str(good311))

  def test_returns_none_when_only_older_interpreters_exist(self):
    with tempfile.TemporaryDirectory() as tmp:
      root = Path(tmp)
      cur39 = _make_stub_exe(root / 'py39')
      old310 = _make_stub_exe(root / 'py310')
      found = test_runner.find_python311(
        current_exe=str(cur39),
        current_version=(3, 9),
        env={},
        fixed_candidates=(str(old310),),
        path_names=('python3.11',),
        which=lambda _: None,
        probe=lambda _: (3, 10),
      )
      self.assertIsNone(found)

  def test_lyra_python_override_wins_and_validates_version(self):
    with tempfile.TemporaryDirectory() as tmp:
      root = Path(tmp)
      good = _make_stub_exe(root / 'custom_py')
      found = test_runner.find_python311(
        current_exe='/fake/python3.11',
        current_version=(3, 11),
        env={'LYRA_PYTHON': str(good)},
        probe=lambda _: (3, 12),
      )
      self.assertEqual(found, str(good))

      with self.assertRaisesRegex(RuntimeError, 'Python 3.11'):
        test_runner.find_python311(
          current_exe='/fake/python3.11',
          current_version=(3, 11),
          env={'LYRA_PYTHON': str(good)},
          probe=lambda _: (3, 9),
        )

      with self.assertRaisesRegex(RuntimeError, 'not an executable'):
        test_runner.find_python311(
          current_exe='/fake/python3.11',
          current_version=(3, 11),
          env={'LYRA_PYTHON': str(root / 'nope')},
          probe=lambda _: (3, 12),
        )


class PythonPathAndTargetsTests(unittest.TestCase):
  def test_build_pythonpath_includes_all_repo_roots_and_deduplicates(self):
    pp = test_runner.build_pythonpath(
      REPO,
      existing=os.pathsep.join([str(REPO / 'server'), '/custom/extra']),
      extra=['/tmp/ext'],
    )
    parts = pp.split(os.pathsep)
    for rel in test_runner.PYTHONPATH_DIRS:
      expected = str((REPO / rel).resolve())
      self.assertIn(expected, parts)
      self.assertEqual(parts.count(expected), 1)
    self.assertIn(str(REPO.resolve()), parts)
    self.assertIn('/tmp/ext', parts)
    self.assertIn('/custom/extra', parts)

  def test_translate_file_paths_selectors_and_dotted_modules(self):
    args, extra, show_help = test_runner.translate_args(
      [
        '-v',
        '-k', 'test_clean',
        'scripts/test_verify_pin.py',
        'connectors/lyra-link/scripts/test_lyra_link.py',
        'connectors/legatus/scripts/test_legatus.py',
        'server/tests/test_js_modules.py::StaticHygieneTests::test_ui_text_is_english',
        'server.tests.test_server.ServerTests',
      ],
      repo_root=REPO,
      cwd=REPO,
    )
    self.assertFalse(show_help)
    self.assertEqual(extra, [])
    self.assertEqual(args, [
      '-v', '-k', 'test_clean',
      'test_verify_pin',
      'test_lyra_link',
      'test_legatus',
      'test_js_modules.StaticHygieneTests.test_ui_text_is_english',
      'server.tests.test_server.ServerTests',
    ])

  def test_translate_subdirectory_cwd_and_trailing_flags(self):
    args, extra, show_help = test_runner.translate_args(
      ['test_verify_pin.py::VerifyPinTests', '-f'],
      repo_root=REPO,
      cwd=REPO / 'scripts',
    )
    self.assertFalse(show_help)
    self.assertEqual(extra, [])
    self.assertEqual(args, ['-f', 'test_verify_pin.VerifyPinTests'])

  def test_translate_discover_and_directory_shorthand(self):
    args, _, show_help = test_runner.translate_args(
      ['-v', 'discover', '-s', 'scripts', '-p', 'test_*.py'],
      repo_root=REPO,
      cwd=REPO,
    )
    self.assertFalse(show_help)
    self.assertEqual(args, ['discover', '-v', '-s', 'scripts', '-p', 'test_*.py'])

    args2, _, _ = test_runner.translate_args(['-v', 'scripts'], repo_root=REPO, cwd=REPO)
    self.assertEqual(args2, ['discover', '-v', '-s', str((REPO / 'scripts').resolve()), '-p', 'test_*.py'])

    with self.assertRaisesRegex(ValueError, 'single directory'):
      test_runner.translate_args(['scripts', 'scripts/test_verify_pin.py'], repo_root=REPO, cwd=REPO)

  def test_translate_missing_path_help_and_empty(self):
    _, _, show_help = test_runner.translate_args(['--help'], repo_root=REPO, cwd=REPO)
    self.assertTrue(show_help)

    args, _, show_help = test_runner.translate_args([], repo_root=REPO, cwd=REPO)
    self.assertFalse(show_help)
    self.assertEqual(args, [])

    with self.assertRaisesRegex(ValueError, 'test path not found'):
      test_runner.translate_args(['server/tests/test_does_not_exist_xyz.py'], repo_root=REPO, cwd=REPO)

    with self.assertRaisesRegex(ValueError, 'requires an argument'):
      test_runner.translate_args(['-k'], repo_root=REPO, cwd=REPO)


class TestRunnerEndToEndTests(unittest.TestCase):
  def test_runs_the_named_file_and_no_other_of_that_name(self):
    def write(path):
      path.parent.mkdir(parents=True, exist_ok=True)
      path.write_text(f'import unittest\nclass T(unittest.TestCase):\n  def test_x(self):\n    print("ran", {str(path)!r})\n',
                      encoding='utf-8')
      return path

    def run(*args, cwd):
      return subprocess.run([str(HERE / 'test.py'), *map(str, args)], cwd=cwd, capture_output=True, text=True)

    with tempfile.TemporaryDirectory() as tmp:
      root = Path(tmp).resolve()
      # 1. The same name as a test of this repository, and as another file.
      mine = write(root / 'a' / 'test_public_audit.py')
      res = run(mine, cwd=root)
      self.assertEqual((res.returncode, res.stdout), (0, f'ran {mine}\n'), res.stderr)
      res = run(mine, write(root / 'b' / 'test_public_audit.py'), cwd=root)
      self.assertEqual(res.returncode, 2)
      self.assertIn('two test files are named test_public_audit.py', res.stderr)
      # 2. A file or folder of another checkout, by its full path and from inside that checkout.
      other = root / 'other'
      (other / 'server' / 'lyra_server').mkdir(parents=True)
      test = write(other / 'server' / 'tests' / 'test_export_claude_skill.py')
      for target, cwd in ((test, root), ('server/tests/test_export_claude_skill.py', other), (test.parent, root), ('.', test.parent)):
        with self.subTest(target=str(target)):
          res = run(target, cwd=cwd)
          self.assertEqual((res.returncode, res.stdout), (2, ''))
          self.assertIn(f'another checkout; use the runner there: {other / "scripts" / "test.py"}', res.stderr)
      # 3. Standing there, a test of this repository is still this repository's.
      for target in (HERE / 'test_export_claude_skill.py', 'test_export_claude_skill'):
        res = run(target, cwd=test.parent)
        self.assertEqual((res.returncode, 'ran' in res.stdout), (0, False), res.stderr)

  def test_a_folder_without_tests_is_an_error(self):
    for folder in ('server', 'deploy', 'connectors/legatus'):
      res = subprocess.run([str(HERE / 'test.py'), folder], capture_output=True, text=True)
      self.assertEqual(res.returncode, 2, folder)
      self.assertIn(f'no test_*.py in {folder}', res.stderr)
    for folder in ('scripts', 'server/tests', 'connectors/legatus/scripts'):
      args, _, _ = test_runner.translate_args([folder], repo_root=REPO, cwd=REPO)
      self.assertEqual(args[:2], ['discover', '-s'])

  def test_executes_external_test_under_py311_with_repo_pythonpath(self):
    with tempfile.TemporaryDirectory() as tmp:
      sample = Path(tmp) / 'test_runner_smoke.py'
      sample.write_text(
        'import os, sys, unittest\n'
        'class Smoke(unittest.TestCase):\n'
        '  def test_env(self):\n'
        '    self.assertGreaterEqual(sys.version_info[:2], (3, 11))\n'
        '    import lyra_server, verify_pin, lyra_link, legatus, release\n'
        '    self.assertTrue(all(m is not None for m in (lyra_server, verify_pin, lyra_link, legatus, release)))\n'
        '    self.assertIn("PYTHONPATH", os.environ)\n',
        encoding='utf-8',
      )
      clean_env = {k: v for k, v in os.environ.items() if k not in ('PYTHONPATH', 'LYRA_PYTHON')}
      # Test direct execution via script path AND (when present on macOS/Linux) re-exec from Py3.9.
      invocations = [[str(HERE / 'test.py'), '-v', str(sample)]]
      sys_py3 = Path('/usr/bin/python3')
      if sys_py3.is_file() and os.access(sys_py3, os.X_OK):
        invocations.append([str(sys_py3), str(HERE / 'test.py'), '-v', str(sample)])
      for cmd in invocations:
        with self.subTest(cmd=cmd[0]):
          res = subprocess.run(cmd, cwd=tmp, env=clean_env, capture_output=True, text=True)
          self.assertEqual(res.returncode, 0, f'stdout:\n{res.stdout}\nstderr:\n{res.stderr}')
          self.assertIn('test_env', res.stderr)
          self.assertIn('OK', res.stderr)

  def test_cli_help_and_error_exit_codes(self):
    res_help = subprocess.run([str(HERE / 'test.py'), '--help'], capture_output=True, text=True)
    self.assertEqual(res_help.returncode, 0)
    self.assertIn('Usage: scripts/test.py', res_help.stdout)

    res_empty = subprocess.run([str(HERE / 'test.py')], capture_output=True, text=True)
    self.assertEqual(res_empty.returncode, 2)
    self.assertIn('Usage: scripts/test.py', res_empty.stderr)

    res_missing = subprocess.run(
      [str(HERE / 'test.py'), 'server/tests/test_missing_xyz.py'],
      capture_output=True, text=True,
    )
    self.assertEqual(res_missing.returncode, 2)
    self.assertIn('test path not found', res_missing.stderr)

    env = dict(os.environ, LYRA_PYTHON='/nonexistent/python3.11')
    res_bad_py = subprocess.run(
      [str(HERE / 'test.py'), 'scripts/test_verify_pin.py'],
      env=env, capture_output=True, text=True,
    )
    self.assertEqual(res_bad_py.returncode, 2)
    self.assertIn('LYRA_PYTHON', res_bad_py.stderr)


if __name__ == '__main__':
  unittest.main()
