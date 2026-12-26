#!/usr/bin/env python3
"""Safely inspect and prune stale remote `train/*` branches (stdlib-only, Py3.9+).

Strictly dry-run by default: pass `--apply` to delete eligible remote `train/*`
branches. Non-`train/*` refs and branches belonging to active (`open`,
`in_progress`, `blocked`) tasks are unconditionally refused.
"""

from __future__ import annotations

import argparse
import fnmatch
import json
import re
import subprocess
import sys
import time
from collections import Counter
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
TRAIN_PREFIX = 'train/'
DEFAULT_KEEP_RECENT_DAYS = 7.0
DELETE_BATCH_SIZE = 25

VALID_REMOTE_RE = re.compile(r'^[A-Za-z0-9._/@:-]+$')
VALID_TRAIN_BRANCH_RE = re.compile(r'^train/[A-Za-z0-9][A-Za-z0-9._/-]*$')
VALID_MATCH_RE = re.compile(r'^train/[A-Za-z0-9._/*?\[\]-]+$')

ACTIVE_TASK_STATUSES = frozenset({
  'open', 'in_progress', 'blocked', 'pending', 'review', 'qa', 'ready',
})
CLOSED_TASK_STATUSES = frozenset({
  'done', 'closed', 'cancelled', 'canceled', 'shipped', 'archived',
})


def _git(root: Path, *args: str, check: bool = True, input_bytes: bytes | None = None) -> subprocess.CompletedProcess:
  res = subprocess.run(['git', '-C', str(root), *args], input=input_bytes, capture_output=True)
  if check and res.returncode:
    msg = (res.stderr or res.stdout).decode('utf-8', 'replace').strip()
    raise RuntimeError(msg or 'git ' + ' '.join(args) + ' failed')
  return res


def validate_remote(remote: str) -> str:
  if not remote or remote.startswith('-') or not VALID_REMOTE_RE.fullmatch(remote):
    raise ValueError(f'invalid remote name: {remote!r}')
  return remote


def validate_train_branch(branch: str) -> bool:
  if not branch.startswith(TRAIN_PREFIX):
    return False
  if not VALID_TRAIN_BRANCH_RE.fullmatch(branch):
    return False
  if '..' in branch or '//' in branch or '@{' in branch:
    return False
  if branch.endswith('/') or branch.endswith('.') or branch.endswith('.lock'):
    return False
  return True


def normalize_match_pattern(pattern: str, remote: str = 'origin') -> str:
  raw = pattern.strip()
  if not raw or raw.startswith('-') or any(ch.isspace() for ch in raw) or ':' in raw or '..' in raw:
    raise ValueError(f'refusing invalid --match pattern: {pattern!r}')
  if raw.startswith('refs/heads/'):
    raw = raw[len('refs/heads/'):]
  elif raw.startswith(remote + '/'):
    raw = raw[len(remote) + 1:]
  if not raw.startswith(TRAIN_PREFIX):
    raise ValueError(f'refusing non-train/* --match pattern: {pattern!r} (only train/* refs are allowed)')
  if not VALID_MATCH_RE.fullmatch(raw) or '//' in raw or raw.endswith('/'):
    raise ValueError(f'refusing invalid train/* --match pattern: {pattern!r}')
  return raw


def is_specific_match(pattern: str) -> bool:
  """True when a validated `train/*` glob narrows beyond a blanket wildcard."""
  if not pattern.startswith(TRAIN_PREFIX):
    return False
  tail = pattern[len(TRAIN_PREFIX):]
  if tail in ('*', '**', '*-*'):
    return False
  return bool(tail.strip('*?'))


def parse_train_branch(branch: str) -> tuple[int, ...]:
  """Extract task IDs from a `train/<task_id>*` branch name.

  Supports single-task (`train/343-1`, `train/243L-10`, `train/205-2b-fix-1`,
  `train/281B-deni-4`) and multi-task (`train/196-197-199-2`) shapes.
  Returns an empty tuple if no positive task ID can be parsed.
  """
  if not validate_train_branch(branch):
    return ()
  tail = branch[len(TRAIN_PREFIX):]
  stem = re.sub(r'-\d+$', '', tail)
  if re.fullmatch(r'\d+(?:-\d+)+', stem):
    nums = [int(part) for part in stem.split('-')]
    if any(tid <= 0 for tid in nums):
      return ()
    if all(a < b for a, b in zip(nums, nums[1:])):
      return tuple(nums)
    return (nums[0],)
  m = re.match(r'^(\d+)(?:$|[A-Za-z_-])', stem)
  if not m:
    return ()
  tid = int(m.group(1))
  return (tid,) if tid > 0 else ()


def _parse_task_id(raw: Any) -> int:
  if isinstance(raw, bool):
    raise ValueError(f'invalid task id: {raw!r}')
  if isinstance(raw, int):
    tid = raw
  elif isinstance(raw, str) and raw.strip().isdigit():
    tid = int(raw.strip())
  else:
    raise ValueError(f'invalid task id: {raw!r}')
  if tid <= 0:
    raise ValueError(f'task id must be positive: {raw!r}')
  return tid


def _parse_status_value(raw: Any) -> str:
  if isinstance(raw, dict):
    raw = raw.get('status')
  if not isinstance(raw, str) or not raw.strip():
    raise ValueError(f'invalid task status: {raw!r}')
  return raw.strip().lower()


def load_task_statuses(path: Path) -> dict[int, str]:
  """Load task ID -> normalized status mapping from a JSON file.

  Accepts:
    - {"tasks": [{"id": 144, "status": "done"}, ...]} (or "items")
    - [{"id": 144, "status": "done"}, ...]
    - {"144": "done", "501": {"status": "in_progress"}}
  """
  try:
    data = json.loads(Path(path).read_text(encoding='utf-8'))
  except (OSError, ValueError) as exc:
    raise ValueError(f'failed to load --task-status-json {path}: {exc}') from exc

  statuses: dict[int, str] = {}
  if isinstance(data, dict) and isinstance(data.get('tasks'), list):
    items = data['tasks']
  elif isinstance(data, dict) and isinstance(data.get('items'), list):
    items = data['items']
  elif isinstance(data, list):
    items = data
  elif isinstance(data, dict):
    for key, val in data.items():
      statuses[_parse_task_id(key)] = _parse_status_value(val)
    return statuses
  else:
    raise ValueError('task-status JSON must be an object or list of task objects')

  for entry in items:
    if not isinstance(entry, dict) or 'id' not in entry:
      raise ValueError(f'invalid task entry in task-status JSON: {entry!r}')
    statuses[_parse_task_id(entry['id'])] = _parse_status_value(entry)
  return statuses


def _resolve_base_commit(root: Path, base: str) -> str:
  if not base or base.startswith('-'):
    raise ValueError(f'invalid --base ref: {base!r}')
  res = _git(root, 'rev-parse', '--verify', '--end-of-options', f'{base}^{{commit}}', check=False)
  if res.returncode or not res.stdout.strip():
    raise ValueError(f'--base must name an existing commit: {base!r}')
  return res.stdout.decode('ascii', 'replace').strip()


def fetch_train_refs(root: Path, remote: str) -> None:
  _git(root, 'fetch', '--no-tags', '--quiet', '--prune', '--', remote,
       f'+refs/heads/train/*:refs/remotes/{remote}/train/*')


def list_remote_trains(root: Path, remote: str) -> list[tuple[str, str]]:
  res = _git(root, 'ls-remote', '--heads', '--', remote, 'refs/heads/train/*')
  found: list[tuple[str, str]] = []
  for line in res.stdout.decode('utf-8', 'replace').splitlines():
    if '\t' not in line:
      continue
    sha, ref = line.split('\t', 1)
    sha = sha.strip()
    ref = ref.strip()
    if not re.fullmatch(r'[0-9a-f]{40}', sha):
      continue
    if not ref.startswith('refs/heads/' + TRAIN_PREFIX):
      continue
    branch = ref[len('refs/heads/'):]
    found.append((branch, sha))
  found.sort(key=lambda item: item[0])
  return found


def inspect_commit_times(root: Path, shas: list[str]) -> dict[str, int]:
  """Return `{sha: committer_unix_timestamp}` for SHAs present locally as commits."""
  unique = list(dict.fromkeys(shas))
  if not unique:
    return {}
  batch_in = ''.join(f'{sha}\n' for sha in unique).encode('ascii')
  check = _git(root, 'cat-file', '--batch-check=%(objectname) %(objecttype)', input_bytes=batch_in)
  present = []
  for line in check.stdout.decode('ascii', 'replace').splitlines():
    parts = line.split()
    if len(parts) == 2 and parts[1] == 'commit':
      present.append(parts[0])
  times: dict[str, int] = {}
  chunk_size = 200
  for idx in range(0, len(present), chunk_size):
    chunk = present[idx:idx + chunk_size]
    res = _git(root, 'log', '--no-walk', '--format=%H %ct', *chunk, check=False)
    if res.returncode:
      continue
    for line in res.stdout.decode('ascii', 'replace').splitlines():
      parts = line.split()
      if len(parts) == 2 and parts[1].lstrip('-').isdigit():
        times[parts[0]] = int(parts[1])
  return times


def is_ancestor(root: Path, sha: str, base_sha: str) -> bool:
  res = _git(root, 'merge-base', '--is-ancestor', sha, base_sha, check=False)
  return res.returncode == 0


def classify_branch(
  branch: str,
  sha: str,
  *,
  commit_time: int | None,
  merged: bool | None,
  now: float,
  keep_recent_days: float,
  max_task_id: int | None,
  task_statuses: dict[int, str] | None,
  require_closed_status: bool,
  allow_unmerged: bool,
  match_patterns: list[str],
) -> dict[str, Any]:
  """Classify a single remote `train/*` branch as `prune` or `keep` with reason."""
  valid = validate_train_branch(branch)
  task_ids = parse_train_branch(branch) if valid else ()
  age_days = None if commit_time is None else round((now - commit_time) / 86400.0, 2)
  matched_patterns = [p for p in match_patterns if fnmatch.fnmatchcase(branch, p)] if match_patterns else []
  explicitly_matched = any(is_specific_match(p) for p in matched_patterns)
  branch_statuses = (
    {str(tid): task_statuses[tid] for tid in task_ids if tid in task_statuses}
    if task_statuses is not None else {}
  )

  entry: dict[str, Any] = {
    'branch': branch,
    'ref': 'refs/heads/' + branch,
    'sha': sha,
    'task_ids': list(task_ids),
    'commit_time': commit_time,
    'age_days': age_days,
    'merged': merged,
    'task_statuses': branch_statuses,
    'action': 'keep',
    'reason': '',
  }

  if not valid:
    entry['reason'] = 'invalid_ref_name'
    return entry

  if match_patterns and not matched_patterns:
    entry['reason'] = 'not_matched'
    return entry

  if not task_ids:
    entry['reason'] = 'unparseable_task_id'
    return entry

  if task_statuses is not None:
    missing = []
    for tid in task_ids:
      status = task_statuses.get(tid)
      if status is None:
        missing.append(tid)
      elif status in ACTIVE_TASK_STATUSES or status not in CLOSED_TASK_STATUSES:
        entry['reason'] = 'active_task'
        return entry
    if missing and (require_closed_status or (max_task_id is None and not explicitly_matched)):
      entry['reason'] = 'unknown_task_status'
      return entry

  if max_task_id is not None and any(tid > max_task_id for tid in task_ids):
    entry['reason'] = 'above_max_task_id'
    return entry

  if commit_time is None or merged is None:
    entry['reason'] = 'missing_local_object'
    return entry

  recent = age_days is not None and age_days < keep_recent_days
  if recent and not explicitly_matched:
    entry['reason'] = 'recent'
    return entry

  if not merged:
    if not allow_unmerged:
      entry['reason'] = 'unmerged'
      return entry
    entry['action'] = 'prune'
    entry['reason'] = 'unmerged_matched' if (recent and explicitly_matched) else 'unmerged_stale'
    return entry

  entry['action'] = 'prune'
  entry['reason'] = 'merged_matched' if (recent and explicitly_matched) else 'merged_stale'
  return entry


def delete_remote_branches(root: Path, remote: str, entries: list[dict[str, Any]]) -> None:
  """Delete eligible `train/*` branches on `remote`, mutating `entries` in place."""
  validate_remote(remote)
  candidates = [item for item in entries if item['action'] == 'prune']
  for item in candidates:
    branch = item['branch']
    if not validate_train_branch(branch) or item.get('ref') != 'refs/heads/' + branch:
      raise RuntimeError(f'refusing to delete non-train or invalid ref: {branch!r}')

  for idx in range(0, len(candidates), DELETE_BATCH_SIZE):
    chunk = candidates[idx:idx + DELETE_BATCH_SIZE]
    refspecs = [f':refs/heads/{item["branch"]}' for item in chunk]
    res = _git(root, 'push', '--', remote, *refspecs, check=False)
    if res.returncode == 0:
      for item in chunk:
        item['action'] = 'deleted'
      continue
    # Batch push failed (e.g. one ref vanished concurrently): retry individually for exact reporting.
    for item in chunk:
      single = _git(root, 'push', '--', remote, f':refs/heads/{item["branch"]}', check=False)
      if single.returncode == 0:
        item['action'] = 'deleted'
      else:
        item['action'] = 'error'
        msg = (single.stderr or single.stdout).decode('utf-8', 'replace').strip()
        item['error'] = msg.splitlines()[-1] if msg else 'git push delete failed'


def build_plan(
  root: Path = REPO_ROOT,
  *,
  remote: str = 'origin',
  base: str = 'origin/main',
  keep_recent_days: float = DEFAULT_KEEP_RECENT_DAYS,
  max_task_id: int | None = None,
  task_statuses: dict[int, str] | None = None,
  require_closed_status: bool = False,
  allow_unmerged: bool = False,
  match_patterns: list[str] | None = None,
  fetch: bool = False,
  apply: bool = False,
  now: float | None = None,
) -> dict[str, Any]:
  root = Path(root).resolve()
  validate_remote(remote)
  if keep_recent_days < 0:
    raise ValueError('--keep-recent-days must be >= 0')
  if max_task_id is not None and max_task_id <= 0:
    raise ValueError('--max-task-id must be a positive integer')
  normalized_matches = [normalize_match_pattern(p, remote=remote) for p in (match_patterns or [])]
  if fetch:
    fetch_train_refs(root, remote)
  base_sha = _resolve_base_commit(root, base)
  remote_trains = list_remote_trains(root, remote)
  commit_times = inspect_commit_times(root, [sha for _, sha in remote_trains])
  now_ts = time.time() if now is None else float(now)

  branches = []
  for branch, sha in remote_trains:
    ctime = commit_times.get(sha)
    merged = is_ancestor(root, sha, base_sha) if ctime is not None else None
    branches.append(classify_branch(
      branch,
      sha,
      commit_time=ctime,
      merged=merged,
      now=now_ts,
      keep_recent_days=keep_recent_days,
      max_task_id=max_task_id,
      task_statuses=task_statuses,
      require_closed_status=require_closed_status,
      allow_unmerged=allow_unmerged,
      match_patterns=normalized_matches,
    ))

  if apply:
    delete_remote_branches(root, remote, branches)

  kept_reasons = Counter(item['reason'] for item in branches if item['action'] == 'keep')
  summary = {
    'total': len(branches),
    'prune': sum(1 for item in branches if item['action'] == 'prune'),
    'deleted': sum(1 for item in branches if item['action'] == 'deleted'),
    'keep': sum(1 for item in branches if item['action'] == 'keep'),
    'errors': sum(1 for item in branches if item['action'] == 'error'),
    'kept_by_reason': dict(sorted(kept_reasons.items())),
  }
  return {
    'mode': 'apply' if apply else 'dry_run',
    'remote': remote,
    'base': base,
    'base_sha': base_sha,
    'keep_recent_days': keep_recent_days,
    'max_task_id': max_task_id,
    'allow_unmerged': allow_unmerged,
    'match': normalized_matches,
    'summary': summary,
    'branches': branches,
  }


def _fmt_branch_line(item: dict[str, Any]) -> str:
  tasks = ','.join(str(tid) for tid in item['task_ids']) if item['task_ids'] else '-'
  age = f"{item['age_days']:.1f}d" if item['age_days'] is not None else '?'
  ancestry = 'merged' if item['merged'] is True else ('unmerged' if item['merged'] is False else 'unknown')
  status_note = ''
  if item.get('task_statuses'):
    pairs = ','.join(f'{k}={v}' for k, v in item['task_statuses'].items())
    status_note = f'  status={pairs}'
  err_note = f"  error={item['error']}" if item.get('error') else ''
  return f"  {item['branch']}  task={tasks}  age={age}  {ancestry}{status_note}  [{item['reason']}]{err_note}"


def format_report(report: dict[str, Any]) -> str:
  summary = report['summary']
  mode_note = (
    f"apply (deleted on {report['remote']})"
    if report['mode'] == 'apply'
    else f"dry-run (pass --apply to delete on {report['remote']})"
  )
  kept_breakdown = ', '.join(f'{k}: {v}' for k, v in summary['kept_by_reason'].items())
  kept_detail = f' ({kept_breakdown})' if kept_breakdown else ''
  lines = [
    f"mode: {mode_note}",
    (f"remote: {report['remote']}  base: {report['base']} ({report['base_sha'][:8]})  "
     f"keep-recent-days: {report['keep_recent_days']:g}"
     + (f"  max-task-id: {report['max_task_id']}" if report['max_task_id'] is not None else '')
     + ('  allow-unmerged: yes' if report['allow_unmerged'] else '')),
  ]
  if report['mode'] == 'apply':
    lines.append(
      f"summary: {summary['total']} train branch(es) — "
      f"{summary['deleted']} deleted, {summary['keep']} kept{kept_detail}, {summary['errors']} error(s)"
    )
  else:
    lines.append(
      f"summary: {summary['total']} train branch(es) — "
      f"{summary['prune']} eligible to prune, {summary['keep']} kept{kept_detail}"
    )

  for label, action in (('deleted', 'deleted'), ('prune', 'prune'), ('errors', 'error'), ('keep', 'keep')):
    group = [item for item in report['branches'] if item['action'] == action]
    if not group:
      continue
    lines.append(f'{label} ({len(group)}):')
    for item in group:
      lines.append(_fmt_branch_line(item))
  return '\n'.join(lines)


def main(argv: list[str] | None = None) -> int:
  parser = argparse.ArgumentParser(description=__doc__)
  parser.add_argument('--root', type=Path, default=REPO_ROOT, help='repository root (default: this checkout)')
  parser.add_argument('--remote', default='origin', help='git remote name (default: origin)')
  parser.add_argument('--base', default='origin/main', help='base commit/ref for ancestry check (default: origin/main)')
  parser.add_argument('--keep-recent-days', type=float, default=DEFAULT_KEEP_RECENT_DAYS,
                      help=f'protect branches newer than N days unless explicitly matched (default: {DEFAULT_KEEP_RECENT_DAYS:g})')
  parser.add_argument('--max-task-id', type=int, default=None,
                      help='only prune branches whose parsed task IDs are all <= N')
  parser.add_argument('--task-status-json', type=Path, default=None,
                      help='JSON file mapping task IDs to statuses (refuses open/in_progress/blocked tasks)')
  parser.add_argument('--require-closed-status', action='store_true',
                      help='when --task-status-json is given, also keep tasks not present in the JSON')
  parser.add_argument('--allow-unmerged', action='store_true',
                      help='allow pruning stale unmerged train/* branches (e.g. superseded review rounds)')
  parser.add_argument('--match', action='append', default=[],
                      help='limit to matching train/* glob(s); specific matches also override --keep-recent-days (repeatable)')
  parser.add_argument('--fetch', action='store_true',
                      help='fetch refs/heads/train/* from the remote before inspecting timestamps/ancestry')
  mode_group = parser.add_mutually_exclusive_group()
  mode_group.add_argument('--dry-run', action='store_true', default=False,
                          help='inspect and report only without deleting remote refs (default)')
  mode_group.add_argument('--apply', action='store_true', default=False,
                          help='actually delete eligible remote train/* branches')
  parser.add_argument('--json', action='store_true', help='emit structured JSON output')
  args = parser.parse_args(argv)

  try:
    task_statuses = load_task_statuses(args.task_status_json) if args.task_status_json else None
    report = build_plan(
      args.root,
      remote=args.remote,
      base=args.base,
      keep_recent_days=args.keep_recent_days,
      max_task_id=args.max_task_id,
      task_statuses=task_statuses,
      require_closed_status=args.require_closed_status,
      allow_unmerged=args.allow_unmerged,
      match_patterns=args.match,
      fetch=args.fetch,
      apply=args.apply,
    )
  except (RuntimeError, ValueError) as exc:
    parser.error(str(exc))

  if args.json:
    print(json.dumps(report, indent=2, ensure_ascii=False))
  else:
    print(format_report(report))
  return 1 if report['summary']['errors'] else 0


if __name__ == '__main__':
  raise SystemExit(main())
