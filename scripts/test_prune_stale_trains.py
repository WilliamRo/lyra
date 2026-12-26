"""Tests for scripts/prune_stale_trains.py (stdlib unittest)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import prune_stale_trains as pruner  # noqa: E402


class ParseAndValidationTests(unittest.TestCase):
  def test_parse_train_branch_handles_real_repo_shapes(self):
    cases = {
      'train/144-1': (144,),
      'train/343-1': (343,),
      'train/196-197-199-1': (196, 197, 199),
      'train/196-197-199-2': (196, 197, 199),
      'train/205-2-1': (205,),
      'train/205-2a-1': (205,),
      'train/205-2a0-1': (205,),
      'train/205-2b-fix-1': (205,),
      'train/243L-10': (243,),
      'train/243S-8': (243,),
      'train/271B-2': (271,),
      'train/280-freud-1': (280,),
      'train/281B-deni-4': (281,),
      'train/400': (400,),
      'train/misc-cleanup': (),
      'train/0-1': (),
      'tasks/144-1': (),
      'main': (),
      'train/../main': (),
    }
    for branch, expected in cases.items():
      with self.subTest(branch=branch):
        self.assertEqual(pruner.parse_train_branch(branch), expected)

  def test_normalize_match_pattern_refuses_non_train_refs(self):
    self.assertEqual(pruner.normalize_match_pattern('train/343-*'), 'train/343-*')
    self.assertEqual(pruner.normalize_match_pattern('origin/train/343-1'), 'train/343-1')
    self.assertEqual(pruner.normalize_match_pattern('refs/heads/train/343-1'), 'train/343-1')
    self.assertTrue(pruner.is_specific_match('train/343-1'))
    self.assertTrue(pruner.is_specific_match('train/343-*'))
    self.assertFalse(pruner.is_specific_match('train/*'))
    self.assertFalse(pruner.is_specific_match('train/**'))
    for bad in ('main', 'origin/main', 'tasks/501-*', '*', 'train/../main', 'train/1:2', '-f', ''):
      with self.subTest(bad=bad):
        with self.assertRaises(ValueError):
          pruner.normalize_match_pattern(bad)

  def test_load_task_statuses_accepts_multiple_json_shapes(self):
    with tempfile.TemporaryDirectory() as tmp:
      root = Path(tmp)
      p1 = root / 'dict.json'
      p1.write_text(json.dumps({'144': 'done', '501': {'status': 'In_Progress'}}), encoding='utf-8')
      self.assertEqual(pruner.load_task_statuses(p1), {144: 'done', 501: 'in_progress'})

      p2 = root / 'list.json'
      p2.write_text(json.dumps([{'id': 205, 'status': 'shipped'}, {'id': 206, 'status': 'open'}]), encoding='utf-8')
      self.assertEqual(pruner.load_task_statuses(p2), {205: 'shipped', 206: 'open'})

      p3 = root / 'wrapped.json'
      p3.write_text(json.dumps({'tasks': [{'id': 300, 'status': 'cancelled'}]}), encoding='utf-8')
      self.assertEqual(pruner.load_task_statuses(p3), {300: 'cancelled'})

      p4 = root / 'bad.json'
      p4.write_text('{"tasks": [{"status": "done"}]}', encoding='utf-8')
      with self.assertRaises(ValueError):
        pruner.load_task_statuses(p4)


class PruneStaleTrainsRepoTests(unittest.TestCase):
  NOW = 1800000000

  def setUp(self):
    tmp = tempfile.TemporaryDirectory()
    self.addCleanup(tmp.cleanup)
    self.tmp = Path(tmp.name)
    self.remote = self.tmp / 'origin.git'
    self.repo = self.tmp / 'work'
    self.env = {k: v for k, v in os.environ.items() if not k.upper().startswith('GIT_')}
    self.env.update(
      GIT_CONFIG_NOSYSTEM='1',
      GIT_CONFIG_GLOBAL=os.devnull,
      GIT_ALLOW_PROTOCOL='file',
      GIT_AUTHOR_NAME='Test',
      GIT_COMMITTER_NAME='Test',
      GIT_AUTHOR_EMAIL='test@lyra.invalid',
      GIT_COMMITTER_EMAIL='test@lyra.invalid',
    )
    self.git(self.tmp, 'init', '-q', '--bare', '--template=', str(self.remote))
    self.git(self.tmp, 'init', '-q', '--template=', '-b', 'main', str(self.repo))
    self.git(self.repo, 'remote', 'add', 'origin', str(self.remote))

    old_ts = self.NOW - 20 * 86400
    recent_ts = self.NOW - 2 * 86400

    # Base commit on main
    self.commit_file('base.txt', 'base\n', ts=old_ts - 3600)
    self.git(self.repo, 'push', '-q', '-u', 'origin', 'main')

    # 1. Old merged train (144-1) -> eligible by default
    self.commit_file('t144.txt', '144\n', ts=old_ts)
    self.git(self.repo, 'push', '-q', 'origin', 'HEAD:refs/heads/train/144-1')

    # 2. Old merged multi-task train (196-197-199-2) -> merged on main
    self.commit_file('t196.txt', '196\n', ts=old_ts + 60)
    self.git(self.repo, 'push', '-q', 'origin', 'HEAD:refs/heads/train/196-197-199-2')

    # 3. Old merged letter-suffixed train (243L-10) -> merged on main
    self.commit_file('t243.txt', '243\n', ts=old_ts + 120)
    self.git(self.repo, 'push', '-q', 'origin', 'HEAD:refs/heads/train/243L-10')

    # 4. Old merged train whose task will be marked open/in_progress in task-status JSON (300-1)
    self.commit_file('t300.txt', '300\n', ts=old_ts + 180)
    self.git(self.repo, 'push', '-q', 'origin', 'HEAD:refs/heads/train/300-1')

    # 5. Old merged unparseable train name (train/misc-no-id) -> fail-closed
    self.commit_file('misc.txt', 'misc\n', ts=old_ts + 240)
    self.git(self.repo, 'push', '-q', 'origin', 'HEAD:refs/heads/train/misc-no-id')

    # 6. Recent merged train (343-1, 2 days old) -> protected by safety window unless explicitly matched
    self.commit_file('t343.txt', '343\n', ts=recent_ts)
    self.git(self.repo, 'push', '-q', 'origin', 'HEAD:refs/heads/train/343-1')

    # Advance origin/main to include all merged commits above
    self.git(self.repo, 'push', '-q', 'origin', 'main')

    # 7. Old unmerged superseded train (205-2b-fix-1)
    self.git(self.repo, 'checkout', '-qb', 'tmp-unmerged', 'HEAD~4')
    self.commit_file('unmerged205.txt', 'superseded\n', ts=old_ts + 300)
    self.git(self.repo, 'push', '-q', 'origin', 'HEAD:refs/heads/train/205-2b-fix-1')

    # 8. Non-train branch (tasks/144-work) -> must NEVER be listed or deleted
    self.git(self.repo, 'push', '-q', 'origin', 'HEAD:refs/heads/tasks/144-work')
    self.git(self.repo, 'checkout', '-q', 'main')
    self.git(self.repo, 'branch', '-qD', 'tmp-unmerged')
    self.git(self.repo, 'fetch', '-q', 'origin')

  def git(self, cwd: Path, *args: str, ts: int | None = None) -> str:
    env = dict(self.env)
    if ts is not None:
      stamp = f'{ts} +0000'
      env['GIT_AUTHOR_DATE'] = stamp
      env['GIT_COMMITTER_DATE'] = stamp
    return subprocess.check_output(['git', *args], cwd=cwd, env=env, text=True).strip()

  def commit_file(self, name: str, content: str, *, ts: int) -> None:
    path = self.repo / name
    path.write_text(content, encoding='utf-8')
    self.git(self.repo, 'add', name)
    self.git(self.repo, 'commit', '-qm', f'add {name}', ts=ts)

  def remote_heads(self) -> set[str]:
    out = self.git(self.repo, 'ls-remote', '--heads', 'origin')
    return {line.split('\t', 1)[1] for line in out.splitlines() if '\t' in line}

  def run_cli(self, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
      [sys.executable, '-B', str(HERE / 'prune_stale_trains.py'), '--root', str(self.repo), *args],
      capture_output=True, text=True, env=self.env,
    )

  def test_dry_run_default_classifies_accurately_and_deletes_nothing(self):
    before = self.remote_heads()
    report = pruner.build_plan(self.repo, now=self.NOW)
    self.assertEqual(report['mode'], 'dry_run')
    by = {item['branch']: item for item in report['branches']}
    self.assertNotIn('main', by)
    self.assertNotIn('tasks/144-work', by)
    self.assertEqual((by['train/144-1']['action'], by['train/144-1']['reason']), ('prune', 'merged_stale'))
    self.assertEqual((by['train/196-197-199-2']['action'], by['train/196-197-199-2']['task_ids']), ('prune', [196, 197, 199]))
    self.assertEqual((by['train/243L-10']['action'], by['train/243L-10']['task_ids']), ('prune', [243]))
    self.assertEqual((by['train/343-1']['action'], by['train/343-1']['reason']), ('keep', 'recent'))
    self.assertEqual((by['train/205-2b-fix-1']['action'], by['train/205-2b-fix-1']['reason']), ('keep', 'unmerged'))
    self.assertEqual((by['train/misc-no-id']['action'], by['train/misc-no-id']['reason']), ('keep', 'unparseable_task_id'))
    self.assertEqual(self.remote_heads(), before, 'dry-run must never delete any remote ref')
    text = pruner.format_report(report)
    self.assertIn('mode: dry-run', text)
    self.assertIn('train/144-1', text)
    self.assertIn('[recent]', text)

  def test_active_tasks_max_task_id_and_multi_task_guardrails(self):
    statuses = {
      144: 'done',
      196: 'done',
      197: 'in_progress',  # must protect multi-task train/196-197-199-2!
      199: 'done',
      205: 'done',
      243: 'done',
      300: 'open',         # must protect train/300-1 even if explicitly matched!
      343: 'done',
    }
    report = pruner.build_plan(
      self.repo,
      now=self.NOW,
      task_statuses=statuses,
      max_task_id=250,
      allow_unmerged=True,
    )
    by = {item['branch']: item for item in report['branches']}
    self.assertEqual(by['train/144-1']['action'], 'prune')
    self.assertEqual(by['train/205-2b-fix-1']['action'], 'prune')
    self.assertEqual(by['train/205-2b-fix-1']['reason'], 'unmerged_stale')
    self.assertEqual(by['train/243L-10']['action'], 'prune')
    self.assertEqual((by['train/196-197-199-2']['action'], by['train/196-197-199-2']['reason']), ('keep', 'active_task'))
    self.assertEqual((by['train/300-1']['action'], by['train/300-1']['reason']), ('keep', 'active_task'))
    self.assertEqual((by['train/343-1']['action'], by['train/343-1']['reason']), ('keep', 'above_max_task_id'))

    # Even explicit --match cannot override an active (open) task.
    forced = pruner.build_plan(
      self.repo,
      now=self.NOW,
      task_statuses=statuses,
      match_patterns=['train/300-1', 'train/343-1'],
    )
    by_forced = {item['branch']: item for item in forced['branches']}
    self.assertEqual((by_forced['train/300-1']['action'], by_forced['train/300-1']['reason']), ('keep', 'active_task'))
    # Explicit specific --match DOES override --keep-recent-days for closed merged train/343-1.
    self.assertEqual((by_forced['train/343-1']['action'], by_forced['train/343-1']['reason']), ('prune', 'merged_matched'))
    # Blanket --match 'train/*' must NOT bypass --keep-recent-days.
    blanket = pruner.build_plan(self.repo, now=self.NOW, match_patterns=['train/*'])
    by_blanket = {item['branch']: item for item in blanket['branches']}
    self.assertEqual((by_blanket['train/343-1']['action'], by_blanket['train/343-1']['reason']), ('keep', 'recent'))

  def test_apply_deletes_only_eligible_train_branches_and_cli_json_works(self):
    status_file = self.tmp / 'tasks.json'
    status_file.write_text(json.dumps({
      'tasks': [
        {'id': 144, 'status': 'done'},
        {'id': 196, 'status': 'done'},
        {'id': 197, 'status': 'done'},
        {'id': 199, 'status': 'done'},
        {'id': 205, 'status': 'done'},
        {'id': 243, 'status': 'done'},
        {'id': 300, 'status': 'in_progress'},
        {'id': 343, 'status': 'done'},
      ],
    }), encoding='utf-8')

    # CLI refuses non-train/* --match with exit code 2.
    bad = self.run_cli('--match', 'main')
    self.assertEqual(bad.returncode, 2)
    self.assertIn('only train/* refs are allowed', bad.stderr)
    bad_tasks = self.run_cli('--match', 'tasks/144-work')
    self.assertEqual(bad_tasks.returncode, 2)

    # Dry-run CLI --json works and deletes nothing.
    dry = self.run_cli('--task-status-json', str(status_file), '--max-task-id', '300', '--json')
    self.assertEqual(dry.returncode, 0, dry.stderr)
    dry_payload = json.loads(dry.stdout)
    self.assertEqual(dry_payload['mode'], 'dry_run')
    self.assertEqual(dry_payload['summary']['deleted'], 0)
    self.assertIn('refs/heads/train/144-1', self.remote_heads())

    # Apply with --max-task-id 300 and --task-status-json (without --allow-unmerged):
    # deletes 144-1, 196-197-199-2, 243L-10; keeps 205-2b-fix-1 (unmerged), 300-1 (active),
    # 343-1 (above_max_task_id), misc-no-id (unparseable), main, and tasks/144-work.
    report = pruner.build_plan(
      self.repo,
      now=self.NOW,
      task_statuses=pruner.load_task_statuses(status_file),
      max_task_id=300,
      apply=True,
    )
    self.assertEqual(report['mode'], 'apply')
    self.assertEqual(report['summary']['deleted'], 3)
    self.assertEqual(report['summary']['errors'], 0)
    remaining = self.remote_heads()
    for deleted in ('refs/heads/train/144-1', 'refs/heads/train/196-197-199-2', 'refs/heads/train/243L-10'):
      self.assertNotIn(deleted, remaining)
    for kept in (
      'refs/heads/main',
      'refs/heads/tasks/144-work',
      'refs/heads/train/205-2b-fix-1',
      'refs/heads/train/300-1',
      'refs/heads/train/343-1',
      'refs/heads/train/misc-no-id',
    ):
      self.assertIn(kept, remaining)
    text = pruner.format_report(report)
    self.assertIn('mode: apply', text)
    self.assertIn('3 deleted', text)


if __name__ == '__main__':
  unittest.main()
