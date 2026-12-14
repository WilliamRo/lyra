"""Tests for scripts/public_audit.py (stdlib unittest)."""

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

import public_audit  # noqa: E402


class HistoryBaseTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.env = {k: v for k, v in os.environ.items() if not k.upper().startswith('GIT_')}
        self.env.update(GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL=os.devnull, GIT_ALLOW_PROTOCOL='file',
                        GIT_AUTHOR_NAME='Test', GIT_COMMITTER_NAME='Test',
                        GIT_AUTHOR_EMAIL='test@lyra.invalid', GIT_COMMITTER_EMAIL='test@lyra.invalid')
        self.git('init', '-q', '--template=', '-b', 'main')
        (self.root / 'unchanged.txt').write_text('ghp_' + 'A' * 24, encoding='utf-8')
        self.git('add', '.')
        self.git('commit', '-qm', 'Previous snapshot', '--author=Test <old@other.invalid>')
        self.git('tag', '-a', 'previous', '-m', 'Legacy base')
        (self.root / 'new.txt').write_text('clean', encoding='utf-8')
        self.git('add', '.')
        self.git('commit', '-qm', 'New snapshot')

    def git(self, *args):
        return subprocess.check_output(['git', *args], cwd=self.root, env=self.env, text=True).strip()

    def audit(self, *args):
        return subprocess.run([sys.executable, '-B', str(HERE / 'public_audit.py'), '--root', str(self.root),
                               '--json', *args], capture_output=True, text=True, env=self.env)

    def test_base_excludes_only_legacy_metadata(self):
        args = ['--git-ref', 'main', '--check-history']
        report = json.loads(self.audit(*args).stdout)
        self.assertEqual({f['rule'] for f in report['findings']}, {'author_email', 'secret_token'})
        for base in ('previous', 'HEAD'):
            ranged = self.audit(*args, '--history-base', base)
            self.assertEqual(ranged.returncode, 1, ranged.stderr)
            report = json.loads(ranged.stdout)
            self.assertEqual(report['scanned_files'], 2)
            self.assertEqual([(f['path'], f['rule']) for f in report['findings']],
                             [('unchanged.txt', 'secret_token')])

    def test_history_base_requires_check_and_verified_ancestor(self):
        for args in (['--history-base', 'previous'],
                     ['--check-history', '--history-base', 'bad-revision'],
                     ['--check-history', '--history-base', 'HEAD^{tree}'],
                     ['--check-history', '--history-base', 'main', '--git-ref', 'previous']):
            with self.subTest(args=args):
                result = self.audit(*args)
                self.assertEqual(result.returncode, 2)
                self.assertIn('--history-base', result.stderr)
                self.assertNotIn('Traceback', result.stderr)


class PublicAuditTests(unittest.TestCase):
    def test_current_repository_has_zero_findings(self):
        scanned, findings = public_audit.audit_repo(REPO)
        self.assertGreater(scanned, 50)
        self.assertEqual(findings, [])

    def test_rules_catch_planted_leaks_and_allow_synthetic_fixtures(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'deploy').mkdir()
            (root / 'ok.txt').write_text('Server at http://127.0.0.1:8740 or https://lyra.example\n', encoding='utf-8')
            (root / 'bad_domain.py').write_text('URL = "https://' + 'lyra' + '.fans"\n', encoding='utf-8')
            (root / 'bad_ts.txt').write_text('host ' + '100.64.' + '12.9\n', encoding='utf-8')
            (root / 'bad_lan.txt').write_text('db ' + '192.168.' + '1.50\n', encoding='utf-8')
            (root / 'bad_home.txt').write_text('dir=/' + 'Users/alice_dev/src\n', encoding='utf-8')
            (root / 'bad_win_lower.txt').write_text('dir=' + 'c:\\' + 'Users\\alice_win\\src\n', encoding='utf-8')
            (root / 'bad_win_slash.txt').write_text('dir=' + 'C:/' + 'Users/bob_win/src\n', encoding='utf-8')
            (root / 'bad_worktree.txt').write_text('path=/' + 'Users/example/projects/' + 'lyra-' + 'boris/src\n', encoding='utf-8')
            (root / 'bad_email.txt').write_text('contact ' + 'alice@' + 'realcorp.net\n', encoding='utf-8')
            (root / 'bad_secret.txt').write_text('token=ghp_' + 'AbCdEf1234567890\n', encoding='utf-8')
            (root / 'bad_loc.txt').write_text('name=' + 'Malay' + 'sia Mac mini\n', encoding='utf-8')
            (root / 'deploy' / 'ex.toml').write_text('handle = "' + 'lar' + 'ry"\n', encoding='utf-8')

            _, findings = public_audit.audit_repo(root)
            rules = {(f['path'], f['rule']) for f in findings}
            self.assertEqual(rules, {
                ('bad_domain.py', 'prod_domain'),
                ('bad_ts.txt', 'tailscale_ip'),
                ('bad_lan.txt', 'rfc1918_ip'),
                ('bad_home.txt', 'home_path'),
                ('bad_win_lower.txt', 'home_path'),
                ('bad_win_slash.txt', 'home_path'),
                ('bad_worktree.txt', 'home_path'),
                ('bad_email.txt', 'email'),
                ('bad_secret.txt', 'secret_token'),
                ('bad_loc.txt', 'location_host'),
                ('deploy/ex.toml', 'deploy_handle'),
            })


if __name__ == '__main__':
    unittest.main()
