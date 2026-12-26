#!/usr/bin/env python3
"""Canonical zero-dependency verified pin report for a Lyra commit (stdlib-only)."""

from __future__ import annotations

import argparse
import ast
import gzip
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

REPO_ROOT = Path(__file__).resolve().parents[1]
COLD_GZIP_BUDGET = 358400
STATIC_PREFIX = 'server/lyra_server/static'
SUBTREES = ('server', 'server/lyra_server', 'server/lyra_server/static', 'server/tests', 'scripts', 'connectors')
WIDGET_NEUTRALITY_TOKEN = 'lyd' + 'dit'
WIDGET_NEUTRALITY_ROOTS = ('server/lyra_server', 'connectors')


def _git(root, *args, check=True):
  res = subprocess.run(['git', '-C', str(root), *args], capture_output=True)
  if check and res.returncode:
    message = (res.stderr or res.stdout).decode('utf-8', 'replace').strip()
    raise RuntimeError(message or 'git ' + ' '.join(args) + ' failed')
  return res


def _commit(root, rev, label):
  res = _git(root, 'rev-parse', '--verify', '--end-of-options', f'{rev}^{{commit}}', check=False)
  if res.returncode or not res.stdout.strip():
    raise ValueError(f'{label} must name an existing commit')
  return res.stdout.decode('ascii', 'replace').strip()


def _tree_at(root, commit, path=None):
  spec = f'{commit}^{{tree}}' if path is None else f'{commit}:{path}'
  res = _git(root, 'rev-parse', '--verify', '--quiet', spec, check=False)
  return res.stdout.decode('ascii', 'replace').strip() if res.returncode == 0 else None


def _merge_tree(root, base, head):
  res = _git(root, 'merge-tree', '--write-tree', '--no-messages', base, head, check=False)
  if res.returncode != 0:
    return None
  first = res.stdout.decode('ascii', 'replace').strip().splitlines()
  candidate = first[0].strip() if first else ''
  return candidate if re.fullmatch(r'[0-9a-f]{40}', candidate) else None


def _diff_info(root, base, head):
  names_res = _git(root, 'diff', '--name-status', '--no-renames', '-z', f'{base}...{head}')
  parts = names_res.stdout.split(b'\0')
  entries = []
  for i in range(0, len(parts) - 1, 2):
    if not parts[i]:
      continue
    entries.append((parts[i].decode('ascii', 'replace'), parts[i + 1].decode('utf-8', 'replace')))
  paths = [path for _, path in entries]
  present_paths = [path for status, path in entries if status != 'D']
  stat_res = _git(root, 'diff', '--shortstat', f'{base}...{head}')
  diffstat = stat_res.stdout.decode('utf-8', 'replace').strip()
  insertions = deletions = 0
  m = re.search(r'(\d+) insertions?\(\+\)', diffstat)
  if m:
    insertions = int(m.group(1))
  m = re.search(r'(\d+) deletions?\(-\)', diffstat)
  if m:
    deletions = int(m.group(1))
  return present_paths, {'changed_files': len(paths), 'insertions': insertions,
                         'deletions': deletions, 'diffstat': diffstat}


def _materialize_static(root, commit, dest):
  static_dir = Path(dest) / 'static'
  static_dir.mkdir(parents=True, exist_ok=True)
  res = _git(root, 'ls-tree', '-r', '-z', '--name-only', commit, '--', STATIC_PREFIX)
  for raw in res.stdout.split(b'\0'):
    if not raw:
      continue
    rel = raw.decode('utf-8', 'replace')
    prefix = STATIC_PREFIX + '/'
    if not rel.startswith(prefix):
      continue
    blob = _git(root, 'show', f'{commit}:{rel}').stdout
    target = static_dir / rel[len(prefix):]
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(blob)
  return static_dir


def _static_stamps(root, static_dir):
  script = Path(__file__).resolve().parent / 'stamp_static_versions.py'
  if not script.is_file():
    return False, 'stamp_static_versions.py is missing'
  res = subprocess.run([sys.executable, str(script), '--check', '--static-dir', str(static_dir)],
                       cwd=str(root), capture_output=True, text=True)
  out = (res.stdout or res.stderr or '').strip()
  return res.returncode == 0, out.splitlines()[-1] if out else ''


def _cold_gzip(static_dir):
  index = Path(static_dir) / 'index.html'
  if not index.is_file():
    return None, False, 'missing static/index.html'
  root = Path(static_dir).resolve()
  html = index.read_text(encoding='utf-8', errors='replace')
  seen = set()
  total = 0
  for ref in re.findall(r'(?:href|src)="(/static/[^"]+)"', html):
    rel = urlsplit(ref).path[len('/static/'):]
    if rel in seen:
      continue
    seen.add(rel)
    path = Path(static_dir) / rel
    real = Path(os.path.realpath(path))
    if path.is_symlink() or root not in real.parents or not real.is_file():
      return None, False, f'missing cold asset: {rel}'
    total += len(gzip.compress(real.read_bytes(), compresslevel=6))
  return total, total <= COLD_GZIP_BUDGET, None


def _schema_version(root, commit):
  res = _git(root, 'show', f'{commit}:server/lyra_server/db.py', check=False)
  if res.returncode:
    return None
  text = res.stdout.decode('utf-8', 'replace')
  try:
    tree = ast.parse(text)
    for node in tree.body:
      if not isinstance(node, ast.Assign):
        continue
      for target in node.targets:
        if isinstance(target, ast.Name) and target.id == 'SCHEMA_VERSION':
          if isinstance(node.value, ast.Constant) and isinstance(node.value.value, int):
            return node.value.value
  except SyntaxError:
    pass
  m = re.search(r'^SCHEMA_VERSION\s*=\s*(\d+)', text, re.M)
  return int(m.group(1)) if m else None


def _py39_ast(root, commit, paths):
  checked = 0
  failures = []
  for rel in paths:
    if not rel.endswith('.py'):
      continue
    res = _git(root, 'show', f'{commit}:{rel}', check=False)
    if res.returncode:
      failures.append(f'{rel}: missing at {commit}')
      continue
    try:
      text = res.stdout.decode('utf-8')
    except UnicodeDecodeError as exc:
      failures.append(f'{rel}: invalid UTF-8 ({exc})')
      continue
    checked += 1
    try:
      ast.parse(text, filename=rel, feature_version=(3, 9))
    except (SyntaxError, ValueError) as exc:
      failures.append(f'{rel}:{getattr(exc, "lineno", 0)}: {getattr(exc, "msg", exc)}')
  return checked, failures


def _widget_neutrality(root, commit):
  """Check server/lyra_server and connectors at `commit` for widget-specific naming."""
  needle = WIDGET_NEUTRALITY_TOKEN
  needle_bytes = needle.encode('ascii')
  res = _git(root, 'ls-tree', '-r', '-z', commit, '--', *WIDGET_NEUTRALITY_ROOTS, check=False)
  if res.returncode:
    return 0, [f'ls-tree failed for widget neutrality check at {commit}']
  checked = 0
  hits = set()
  seen_dirs = set()
  blobs = []
  for entry in res.stdout.split(b'\0'):
    if not entry:
      continue
    meta_b, sep, path_b = entry.partition(b'\t')
    if not sep:
      continue
    parts = meta_b.decode('ascii', 'replace').split()
    if len(parts) < 3:
      continue
    mode, obj_type, sha = parts[0], parts[1], parts[2]
    rel = path_b.decode('utf-8', 'replace')
    checked += 1
    rel_parts = rel.split('/')
    matched_root = next((r for r in WIDGET_NEUTRALITY_ROOTS if rel == r or rel.startswith(r + '/')), None)
    root_depth = len(matched_root.split('/')) if matched_root else 0
    for idx in range(root_depth, len(rel_parts) - 1):
      dir_rel = '/'.join(rel_parts[:idx + 1])
      if dir_rel not in seen_dirs:
        seen_dirs.add(dir_rel)
        if needle in rel_parts[idx].lower():
          hits.add(dir_rel)
    if needle in rel_parts[-1].lower():
      hits.add(rel)
      continue
    if obj_type == 'blob' and mode != '120000' and '__pycache__' not in rel_parts:
      blobs.append((sha, rel))
  if blobs:
    batch_in = ''.join(f'{sha}\n' for sha, _ in blobs).encode('ascii')
    cat = subprocess.run(['git', '-C', str(root), 'cat-file', '--batch'], input=batch_in, capture_output=True)
    if cat.returncode:
      return checked, sorted(hits | {'git cat-file --batch failed during widget neutrality check'})
    buf = cat.stdout
    pos = 0
    for _, rel in blobs:
      nl = buf.find(b'\n', pos)
      if nl == -1:
        break
      header = buf[pos:nl].decode('ascii', 'replace').split()
      pos = nl + 1
      if len(header) >= 3 and header[1] == 'blob' and header[2].isdigit():
        size = int(header[2])
        content = buf[pos:pos + size]
        pos += size + 1
        if needle_bytes in content.lower():
          hits.add(rel)
      else:
        hits.add(f'{rel}: unreadable blob')
  return checked, sorted(hits)


def _public_audit(root, commit):
  script = Path(__file__).resolve().parent / 'public_audit.py'
  if not script.is_file():
    return None, False
  res = subprocess.run([sys.executable, str(script), '--root', str(root), '--git-ref', commit,
                        '--check-history', '--json'],
                       cwd=str(root), capture_output=True, text=True)
  out = (res.stdout or '').strip()
  try:
    data = json.loads(out[out.index('{'):])
    findings = len(data.get('findings') or [])
  except (ValueError, TypeError):
    return None, False
  return findings, findings == 0 and res.returncode == 0


def build_report(root=REPO_ROOT, ref='HEAD', base='origin/main'):
  root = Path(root).resolve()
  head = _commit(root, ref, '--ref')
  base_sha = _commit(root, base, '--base')
  parent_res = _git(root, 'rev-parse', '--verify', '--quiet', f'{head}^', check=False)
  parent = parent_res.stdout.decode('ascii', 'replace').strip() if parent_res.returncode == 0 else None
  counts = _git(root, 'rev-list', '--left-right', '--count', f'{base_sha}...{head}')
  parts = counts.stdout.decode('ascii', 'replace').split()
  behind, ahead = (int(parts[0]), int(parts[1])) if len(parts) == 2 else (0, 0)
  head_tree = _tree_at(root, head)
  merge_tree = _merge_tree(root, base_sha, head)
  merge_matches = bool(merge_tree and head_tree and merge_tree == head_tree)
  subtrees = {path: _tree_at(root, head, path) for path in SUBTREES}
  changed_paths, diff_info = _diff_info(root, base_sha, head)
  diff_check_res = _git(root, 'diff', '--check', f'{base_sha}...{head}', check=False)
  diff_check_ok = diff_check_res.returncode == 0
  diff_check_raw = diff_check_res.stdout or diff_check_res.stderr or b''
  diff_check_output = diff_check_raw.decode('utf-8', 'replace').strip()
  schema_version = _schema_version(root, head)
  ast_checked, ast_failures = _py39_ast(root, head, changed_paths)
  neutrality_checked, neutrality_hits = _widget_neutrality(root, head)
  audit_findings, audit_ok = _public_audit(root, head)
  report = {
    'head': head,
    'parent': parent,
    'base': base_sha,
    'ref_label': ref,
    'base_label': base,
    'ahead': ahead,
    'behind': behind,
    'head_tree': head_tree,
    'merge_tree': merge_tree,
    'merge_tree_matches_head': merge_matches,
    'subtrees': subtrees,
    'changed_files': diff_info['changed_files'],
    'insertions': diff_info['insertions'],
    'deletions': diff_info['deletions'],
    'diffstat': diff_info['diffstat'],
    'schema_version': schema_version,
    'diff_check_ok': diff_check_ok,
    'diff_check': diff_check_output,
    'py39_ast_ok': not ast_failures,
    'py39_ast_checked': ast_checked,
    'py39_ast_failures': ast_failures,
    'widget_neutrality_ok': not neutrality_hits,
    'widget_neutrality_checked': neutrality_checked,
    'widget_neutrality_hits': neutrality_hits,
    'public_audit_findings': audit_findings,
    'public_audit_ok': audit_ok,
  }
  with tempfile.TemporaryDirectory(prefix='lyra-pin-') as tmp:
    try:
      static_dir = _materialize_static(root, head, tmp)
    except RuntimeError:
      static_dir = None
    if static_dir is None:
      stamps_ok, stamps_text = False, 'static tree unavailable'
      cold_bytes, cold_ok, cold_error = None, False, 'static tree unavailable'
    else:
      stamps_ok, stamps_text = _static_stamps(root, static_dir)
      cold_bytes, cold_ok, cold_error = _cold_gzip(static_dir)
  report.update({
    'static_stamps_ok': stamps_ok,
    'static_stamps': stamps_text,
    'cold_gzip_bytes': cold_bytes,
    'cold_gzip_budget': COLD_GZIP_BUDGET,
    'cold_gzip_headroom': None if cold_bytes is None else COLD_GZIP_BUDGET - cold_bytes,
    'cold_gzip_ok': cold_ok,
    'cold_gzip_error': cold_error,
  })
  report['verified'] = bool(
    merge_matches and diff_check_ok and stamps_ok and cold_ok and not ast_failures
    and not neutrality_hits and audit_ok and audit_findings == 0
  )
  report['repair_hints'] = [{'check': check, 'hint': hint} for check, hint in _repair_hints(report)]
  return report


def _repair_hints(report):
  """Return ordered (check_key, actionable_hint) pairs for every failing gate."""
  base_label = report.get('base_label') or 'origin/main'
  ref_label = report.get('ref_label') or 'HEAD'
  hints = []
  # A rebase moves whatever is checked out, which need not be the commit that was verified.
  there = '' if ref_label == 'HEAD' else f'with {ref_label} checked out, '
  if not report.get('merge_tree_matches_head'):
    behind = report.get('behind') or 0
    rebase_cmd = (
      f'git fetch origin && git rebase {base_label}'
      if base_label.startswith('origin/') else f'git rebase {base_label}'
    )
    if behind > 0 and not report.get('merge_tree'):
      hints.append((
        'merge_tree',
        f'Rebase onto {base_label} ({behind} behind) and resolve conflicts: {there}{rebase_cmd}',
      ))
    elif behind > 0:
      hints.append((
        'merge_tree',
        f'Branch is {behind} commit(s) behind {base_label}; rebase cleanly: {there}{rebase_cmd}',
      ))
    else:
      hints.append((
        'merge_tree',
        f'Rebase onto {base_label} so merge-tree matches HEAD^{{tree}}: {there}{rebase_cmd}',
      ))
  if not report.get('diff_check_ok'):
    hints.append((
      'diff_check',
      f'Remove trailing whitespace or conflict markers shown by: git diff --check {base_label}...{ref_label}',
    ))
  if not report.get('static_stamps_ok'):
    hints.append((
      'static_stamps',
      'Run scripts/stamp_static_versions.py (then stage server/lyra_server/static/lazy.js '
      'and index.html and commit).',
    ))
  if not report.get('cold_gzip_ok'):
    cold_bytes = report.get('cold_gzip_bytes')
    budget = report.get('cold_gzip_budget') or COLD_GZIP_BUDGET
    if cold_bytes is not None:
      over = cold_bytes - budget
      hints.append((
        'cold_gzip',
        f'Over cold budget by {over} B; move non-critical CSS/JS into lazy bundles (lazy.js) '
        'or trim cold assets in index.html.',
      ))
    else:
      hints.append((
        'cold_gzip',
        'Verify every /static/... reference in server/lyra_server/static/index.html exists '
        'under server/lyra_server/static/.',
      ))
  if not report.get('py39_ast_ok'):
    hints.append((
      'py39_ast',
      'Update listed .py file(s) to Python 3.9-compatible syntax '
      '(use "from __future__ import annotations" for PEP 604 hints; avoid match/case).',
    ))
  if not report.get('widget_neutrality_ok', True):
    hits = report.get('widget_neutrality_hits') or []
    sample = ', '.join(hits[:3])
    suffix = f' ({sample})' if sample else ''
    hints.append((
      'widget_neutrality',
      f'Remove widget-specific naming from server/lyra_server/ and connectors/{suffix} '
      '(keep core server and connectors widget-neutral; matches '
      'test_the_server_and_connectors_name_no_particular_widget).',
    ))
  if not report.get('public_audit_ok') or report.get('public_audit_findings') != 0:
    hints.append((
      'public_audit',
      f'Inspect and scrub findings: python3 scripts/public_audit.py --git-ref {ref_label} --check-history',
    ))
  return hints


def format_report(report):
  hint_map = dict(_repair_hints(report))
  lines = [
    f"HEAD {report['head']} parent {report['parent'] or '-'}",
    f"base {report['base']} ahead {report['ahead']} behind {report['behind']}",
    ("merge-tree == HEAD^{tree}: " + ('yes' if report['merge_tree_matches_head'] else 'no') +
     (f" ({report['merge_tree']})" if report['merge_tree'] else ' (conflict/unavailable)')),
  ]
  if 'merge_tree' in hint_map:
    lines.append(f"  fix: {hint_map['merge_tree']}")
  lines.extend([
    'subtrees: ' + ' '.join(f"{path}={report['subtrees'].get(path) or '-'}" for path in SUBTREES),
    (f"changed: {report['changed_files']} files, +{report['insertions']}/-{report['deletions']}"
     + (f" ({report['diffstat']})" if report['diffstat'] else '')),
    f"SCHEMA_VERSION {report['schema_version'] if report['schema_version'] is not None else '-'}",
    f"diff --check: {'ok' if report['diff_check_ok'] else 'FAIL'}"
    + (f" - {report['diff_check'].splitlines()[0][:160]}" if not report['diff_check_ok'] and report['diff_check'] else ''),
  ])
  if 'diff_check' in hint_map:
    lines.append(f"  fix: {hint_map['diff_check']}")
  lines.append(
    f"static stamps: {'ok' if report['static_stamps_ok'] else 'FAIL'}"
    + (f" - {report['static_stamps']}" if not report['static_stamps_ok'] and report['static_stamps'] else ''),
  )
  if 'static_stamps' in hint_map:
    lines.append(f"  fix: {hint_map['static_stamps']}")
  if report['cold_gzip_bytes'] is not None:
    lines.append(f"cold gzip-6: {report['cold_gzip_bytes']} / {report['cold_gzip_budget']} B "
                 f"({report['cold_gzip_headroom']:+d} headroom)")
  else:
    lines.append(f"cold gzip-6: FAIL - {report['cold_gzip_error'] or 'unavailable'}")
  if 'cold_gzip' in hint_map:
    lines.append(f"  fix: {hint_map['cold_gzip']}")
  if report['py39_ast_ok']:
    lines.append(f"Py3.9 AST: ok ({report['py39_ast_checked']} changed .py files)")
  else:
    lines.append('Py3.9 AST: FAIL - ' + '; '.join(report['py39_ast_failures'][:3]))
  if 'py39_ast' in hint_map:
    lines.append(f"  fix: {hint_map['py39_ast']}")
  if report.get('widget_neutrality_ok', True):
    lines.append(f"widget neutrality: ok ({report.get('widget_neutrality_checked', 0)} files)")
  else:
    hits = report.get('widget_neutrality_hits') or []
    lines.append('widget neutrality: FAIL - ' + '; '.join(hits[:5]))
  if 'widget_neutrality' in hint_map:
    lines.append(f"  fix: {hint_map['widget_neutrality']}")
  findings = report['public_audit_findings']
  lines.append(f"public audit: {findings if findings is not None else 'FAIL'} finding(s)")
  if 'public_audit' in hint_map:
    lines.append(f"  fix: {hint_map['public_audit']}")
  lines.append('VERIFIED' if report['verified'] else 'NOT VERIFIED')
  return '\n'.join(lines)


def main(argv=None):
  parser = argparse.ArgumentParser(description=__doc__)
  parser.add_argument('--ref', default='HEAD', help='commit to verify (default: HEAD)')
  parser.add_argument('--base', default='origin/main', help='base commit to compare against (default: origin/main)')
  parser.add_argument('--root', type=Path, default=REPO_ROOT, help='repository root (default: this checkout)')
  parser.add_argument('--json', action='store_true', help='emit the report as JSON')
  args = parser.parse_args(argv)
  try:
    report = build_report(args.root, ref=args.ref, base=args.base)
  except (RuntimeError, ValueError) as exc:
    parser.error(str(exc))
  if args.json:
    print(json.dumps(report, indent=2, ensure_ascii=False))
  else:
    print(format_report(report))
  return 0 if report['verified'] else 1


if __name__ == '__main__':
  raise SystemExit(main())
