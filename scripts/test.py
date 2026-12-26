#!/usr/bin/env python3
"""Python 3.11+ unittest runner for Lyra (stdlib-only, Py3.9+ launcher shim).

Auto-locates Python 3.11+ without hardcoding user home directories, configures
PYTHONPATH for the repository's Python roots, normalizes file path targets
(including path.py::Class::method) and dotted module names, and forwards all
unittest flags cleanly.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
MIN_PYTHON = (3, 11)

PYTHONPATH_DIRS = (
  'server',
  'server/tests',
  'server/tests/js',
  'connectors/lyra-link/scripts',
  'connectors/legatus/scripts',
  'deploy',
  'scripts',
)

# Standard non-user-home interpreter paths checked before PATH fallbacks.
FIXED_PYTHON_CANDIDATES = (
  '/opt/homebrew/bin/python3.11',
  '/opt/homebrew/bin/python3.12',
  '/opt/homebrew/bin/python3.13',
  '/usr/local/bin/python3.11',
  '/usr/local/bin/python3.12',
  '/usr/local/bin/python3.13',
)
PATH_PYTHON_NAMES = ('python3.11', 'python3.12', 'python3.13', 'python3.14', 'python3')

# Top-level unittest options that consume the following argv token.
_UNITTEST_VALUE_OPTS = frozenset({'-k', '--durations'})

USAGE = """Usage: scripts/test.py [unittest-flags] <module-or-path>...
       scripts/test.py discover [discover-flags]

Runs Lyra unit tests under Python 3.11+ with repository PYTHONPATH configured
(server, server/tests, server/tests/js, connectors/lyra-link/scripts,
connectors/legatus/scripts, deploy, scripts).

Targets may be:
  - File paths:          server/tests/test_server.py
  - File + selector:     server/tests/test_js_modules.py::StaticHygieneTests::test_ui_text_is_english
  - Dotted module/class: server.tests.test_task485_guest_answers
  - Single directory:    scripts  (runs unittest discover -s <dir> -p test_*.py)
  - Explicit discover:   discover -s scripts -p 'test_*.py'

Environment:
  LYRA_PYTHON            Optional explicit Python 3.11+ interpreter path.
  LYRA_BROWSER_TESTS=1   Enable headless-Chrome E2E tests.
"""


def probe_python_version(executable: str) -> tuple[int, int] | None:
  """Return (major, minor) for an interpreter path, or None if unusable."""
  try:
    res = subprocess.run(
      [executable, '-c', 'import sys; print(f"{sys.version_info[0]}.{sys.version_info[1]}")'],
      capture_output=True,
      text=True,
      timeout=5,
    )
  except (OSError, subprocess.SubprocessError):
    return None
  if res.returncode != 0:
    return None
  parts = res.stdout.strip().split('.')
  if len(parts) < 2:
    return None
  try:
    return (int(parts[0]), int(parts[1]))
  except ValueError:
    return None


def _is_executable_file(path: str) -> bool:
  return bool(path) and os.path.isfile(path) and os.access(path, os.X_OK)


def find_python311(
  *,
  current_exe: str | None = None,
  current_version: tuple[int, ...] | None = None,
  env: dict[str, str] | None = None,
  which=shutil.which,
  probe=probe_python_version,
  fixed_candidates: tuple[str, ...] = FIXED_PYTHON_CANDIDATES,
  path_names: tuple[str, ...] = PATH_PYTHON_NAMES,
) -> str | None:
  """Locate a Python 3.11+ executable, preferring the current interpreter."""
  exe = sys.executable if current_exe is None else current_exe
  ver = tuple(sys.version_info[:2]) if current_version is None else tuple(current_version[:2])
  environ = os.environ if env is None else env

  override = (environ.get('LYRA_PYTHON') or '').strip()
  if override:
    has_sep = os.path.sep in override or bool(os.path.altsep and os.path.altsep in override)
    resolved_override = override if has_sep else (which(override) or override)
    if not _is_executable_file(resolved_override):
      raise RuntimeError(f'LYRA_PYTHON is not an executable file: {override}')
    ov_ver = probe(resolved_override)
    if not ov_ver or ov_ver < MIN_PYTHON:
      found = f'{ov_ver[0]}.{ov_ver[1]}' if ov_ver else 'unknown'
      raise RuntimeError(f'LYRA_PYTHON must be Python 3.11+ (got {found}): {override}')
    return resolved_override

  if ver >= MIN_PYTHON and exe:
    return str(exe)

  candidates: list[str] = []
  candidates.extend(fixed_candidates)
  for name in path_names:
    found_path = which(name)
    if found_path:
      candidates.append(found_path)

  seen_real: set[str] = set()
  if exe and ver < MIN_PYTHON:
    seen_real.add(os.path.realpath(exe))

  for cand in candidates:
    if not _is_executable_file(cand):
      continue
    real = os.path.realpath(cand)
    if real in seen_real:
      continue
    seen_real.add(real)
    cand_ver = probe(cand)
    if cand_ver and cand_ver >= MIN_PYTHON:
      return cand
  return None


def build_pythonpath(
  repo_root: Path = REPO_ROOT,
  *,
  existing: str | None = None,
  extra: list[str] | tuple[str, ...] = (),
) -> str:
  """Assemble deduplicated PYTHONPATH containing Lyra's Python roots."""
  root = Path(repo_root).resolve()
  entries: list[str] = []
  seen: set[str] = set()

  def add(item: str) -> None:
    if not item:
      return
    key = os.path.normpath(item)
    if key not in seen:
      seen.add(key)
      entries.append(item)

  # The folder of a named file comes first: a module of the same name in the repository must not run in its place.
  for item in extra:
    add(str(item))
  for rel in PYTHONPATH_DIRS:
    candidate = root / rel
    if candidate.is_dir():
      add(str(candidate))
  add(str(root))
  if existing:
    for item in existing.split(os.pathsep):
      add(item)
  return os.pathsep.join(entries)


def _path_to_module(file_path: Path, repo_root: Path) -> tuple[str, str | None]:
  """Convert a resolved .py path to (dotted_module, optional_extra_pythonpath)."""
  resolved = file_path.resolve()
  root = Path(repo_root).resolve()

  roots: list[Path] = []
  for rel in PYTHONPATH_DIRS:
    d = (root / rel).resolve()
    if d.is_dir():
      roots.append(d)
  roots.append(root)
  # Longest prefix first so server/tests/test_foo.py -> test_foo and
  # connectors/lyra-link/scripts/test_lyra_link.py -> test_lyra_link.
  roots.sort(key=lambda p: len(p.parts), reverse=True)

  for base in roots:
    try:
      rel_path = resolved.relative_to(base)
    except ValueError:
      continue
    parts = list(rel_path.with_suffix('').parts)
    if parts and parts[-1] == '__init__':
      parts.pop()
    if parts and all(part.isidentifier() for part in parts):
      return '.'.join(parts), None

  # External or non-identifier ancestor path (e.g., temp file): put parent on PYTHONPATH.
  stem = resolved.stem
  if not stem.isidentifier():
    raise ValueError(f'cannot derive Python module name from path: {file_path}')
  return stem, str(resolved.parent)


def _resolve_existing(raw_head: str, cwd: Path, repo_root: Path) -> Path | None:
  p = Path(raw_head)
  if p.is_absolute():
    return p if p.exists() else None
  cand_cwd = cwd / p
  if cand_cwd.exists():
    return cand_cwd
  cand_root = repo_root / p
  if cand_root.exists():
    return cand_root
  return None


def _refuse_other_checkout(path: Path, repo_root: Path, token: str) -> None:
  """A test of another checkout would run against this one's code, or not at all."""
  for parent in path.parents:
    if (parent / 'server' / 'lyra_server').is_dir():
      if parent != repo_root:
        raise ValueError(f'{token} is in another checkout; use the runner there: {parent / "scripts" / "test.py"}')
      return


def _has_tests(directory: Path) -> bool:
  """Whether unittest discover would find a file: here, or in packages below."""
  if any(directory.glob('test_*.py')):
    return True
  return any((d / '__init__.py').is_file() and _has_tests(d) for d in directory.iterdir() if d.is_dir())


def _looks_like_path(token: str) -> bool:
  return token.endswith('.py') or '/' in token or '\\' in token or token in ('.', '..')


def normalize_target(
  token: str,
  *,
  repo_root: Path = REPO_ROOT,
  cwd: Path | None = None,
) -> tuple[str, str | None, Path | None]:
  """Normalize one test target.

  Returns (module_spec, extra_pythonpath, directory_path).
  When directory_path is not None, the target is a directory for unittest discover.
  """
  work_cwd = Path.cwd() if cwd is None else Path(cwd)
  root = Path(repo_root).resolve()

  if '::' in token:
    head, *raw_parts = token.split('::')
    suffix = [p for p in raw_parts if p]
    if not head:
      raise ValueError(f'invalid test target: {token}')
  else:
    head, suffix = token, []

  existing = _resolve_existing(head, work_cwd, root)
  if existing is not None:
    _refuse_other_checkout(existing.resolve(), root, token)
    if existing.is_dir():
      if suffix:
        raise ValueError(f'cannot apply :: selector to a directory: {token}')
      if not _has_tests(existing):
        raise ValueError(f'no test_*.py in {token}; name the folder that holds the tests, such as server/tests')
      return '', None, existing.resolve()
    if existing.is_file():
      if existing.suffix != '.py':
        raise ValueError(f'test file must be a .py module: {token}')
      mod, extra = _path_to_module(existing, root)
      if suffix:
        mod = '.'.join([mod, *suffix])
      return mod, extra, None

  if _looks_like_path(head):
    raise ValueError(f'test path not found: {token}')

  # Already a dotted module / class / method target.
  if suffix:
    return '.'.join([head, *suffix]), None, None
  return head, None, None


def translate_args(
  argv: list[str],
  *,
  repo_root: Path = REPO_ROOT,
  cwd: Path | None = None,
) -> tuple[list[str], list[str], bool]:
  """Translate runner argv into (unittest_args, extra_pythonpaths, show_help)."""
  work_cwd = Path.cwd() if cwd is None else Path(cwd)
  root = Path(repo_root).resolve()

  flags: list[str] = []
  targets: list[str] = []
  extra_paths: list[str] = []
  dir_targets: list[Path] = []
  expect_value = False
  after_double_dash = False

  i = 0
  while i < len(argv):
    arg = argv[i]
    if expect_value:
      flags.append(arg)
      expect_value = False
      i += 1
      continue
    if after_double_dash:
      targets.append(arg)
      i += 1
      continue
    if arg == '--':
      after_double_dash = True
      i += 1
      continue
    if not targets and arg in ('-h', '--help'):
      return [], [], True
    if not targets and arg == 'discover':
      # Forward discover and all trailing arguments untouched.
      return ['discover', *flags, *argv[i + 1:]], [], False
    if arg.startswith('-') and arg != '-':
      flags.append(arg)
      if arg in _UNITTEST_VALUE_OPTS:
        expect_value = True
      i += 1
      continue
    targets.append(arg)
    i += 1

  if expect_value:
    raise ValueError(f'option requires an argument: {flags[-1]}')
  if not targets:
    return [], [], False

  normalized_modules: list[str] = []
  external: dict[str, str] = {}
  for raw in targets:
    mod, extra, dir_path = normalize_target(raw, repo_root=root, cwd=work_cwd)
    if dir_path is not None:
      dir_targets.append(dir_path)
    else:
      normalized_modules.append(mod)
      if extra:
        name = mod.split('.')[0]
        if external.setdefault(name, extra) != extra:
          raise ValueError(f'two test files are named {name}.py; run them one at a time')
        extra_paths.append(extra)

  if dir_targets:
    if len(dir_targets) > 1 or normalized_modules:
      raise ValueError('pass a single directory (runs unittest discover) or one or more test files/modules')
    return ['discover', *flags, '-s', str(dir_targets[0]), '-p', 'test_*.py'], extra_paths, False

  return [*flags, *normalized_modules], extra_paths, False


def main(argv: list[str] | None = None) -> int:
  args = list(sys.argv[1:] if argv is None else argv)
  try:
    unittest_args, extra_paths, show_help = translate_args(args, repo_root=REPO_ROOT)
  except ValueError as exc:
    print(f'scripts/test.py: {exc}', file=sys.stderr)
    return 2

  if show_help:
    print(USAGE, end='')
    return 0
  if not unittest_args:
    print(USAGE, end='', file=sys.stderr)
    return 2

  env = os.environ.copy()
  env['PYTHONPATH'] = build_pythonpath(
    REPO_ROOT,
    existing=env.get('PYTHONPATH'),
    extra=extra_paths,
  )

  try:
    python_exe = find_python311(env=env)
  except RuntimeError as exc:
    print(f'scripts/test.py: {exc}', file=sys.stderr)
    return 2

  if not python_exe:
    cur = f'{sys.version_info[0]}.{sys.version_info[1]}'
    print(
      f'scripts/test.py: Python 3.11+ is required (current: {cur}). '
      'Install Python 3.11+ or set LYRA_PYTHON.',
      file=sys.stderr,
    )
    return 2

  # -P (Python 3.11+): the current folder is not searched, so standing in another checkout changes nothing.
  cmd = [python_exe, '-P', '-m', 'unittest', *unittest_args]
  sys.stdout.flush()
  sys.stderr.flush()
  if os.name == 'nt':
    return subprocess.call(cmd, env=env)
  os.execve(python_exe, cmd, env)
  return 1  # pragma: no cover


if __name__ == '__main__':
  raise SystemExit(main())
