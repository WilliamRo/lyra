"""Offline acceptance tests for the public release snapshots. No provider or service calls."""

import contextlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / 'connectors/legatus/scripts'))

import public_sync as sync
import legatus
from legatuslib import auto_upgrade, config, release


IDENTITY = dict(GIT_AUTHOR_NAME='Fixture', GIT_COMMITTER_NAME='Fixture',
                GIT_AUTHOR_EMAIL='fixture@lyra.invalid', GIT_COMMITTER_EMAIL='fixture@lyra.invalid',
                GIT_AUTHOR_DATE='1700000000 +0000', GIT_COMMITTER_DATE='1700000000 +0000')


def git(repo, *args):
    return subprocess.check_output(['git', '-C', str(repo), *args], stderr=subprocess.PIPE,
                                   text=True, env={**os.environ, **IDENTITY}).strip()


def commit(repo, files, message):
    for path, content in files.items():
        dest = repo / path
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(content, encoding='utf-8')
    git(repo, 'add', '-A')
    git(repo, 'commit', '-qm', message)
    return git(repo, 'rev-parse', 'HEAD')


def pin(repo, tag):
    return sync.Pin(tag, git(repo, 'rev-parse', tag + '^{commit}'), git(repo, 'rev-parse', tag + '^{tree}'))


def payload(version):
    return {release.PROTOCOL_FILE: '1\n', release.MANAGER_FILE: '# fixture\n',
            'connectors/legatus/scripts/legatus.py': '# ' + version,
            'connectors/lyra-link/scripts/lyra_link.py': '# link ' + version}


class PublicSyncTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Even when the invoking shell has a real Git configuration, only file transport is allowed.
        isolate = mock.patch.dict(os.environ, {**sync.environment(), 'GIT_ALLOW_PROTOCOL': 'file'}, clear=True)
        isolate.start()
        cls.addClassCleanup(isolate.stop)
        folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(folder.cleanup)
        cls.base = Path(folder.name).resolve()
        public, private = cls.base / 'public', cls.base / 'private'
        for repo in (public, private):
            git(cls.base, 'init', '-q', '--template=', '-b', 'main', str(repo))
        cls.old = 'live-20261201-1'
        cls.original = commit(public, payload('one'), 'Previous public snapshot')
        git(public, 'tag', cls.old)
        cls.v1 = pin(public, cls.old)
        cls.hidden = commit(private, {'deleted.txt': 'private history only'}, 'Unpublished ancestor')
        (private / 'deleted.txt').unlink()
        target, server = 'live-20261202-2-2', 'live-20261203-3'
        commit(private, payload('two'), 'Approved connector')
        git(private, 'tag', '-a', target, '-m', 'Private annotation')
        cls.connector = pin(private, target)
        leg = git(private, 'rev-parse', 'HEAD:connectors/legatus')
        cls.manifest = dict(target_tag=target, root_tree=cls.connector.tree, legatus_tree=leg,
                            legatus_epoch=2, min_protocol=1, known={leg: {'tag': target, 'epoch': 2}})
        commit(private, {sync.MANIFEST: json.dumps(cls.manifest)}, 'Approved server')
        git(private, 'tag', server)
        cls.server = pin(private, server)
        for name in ('tasks/123-build', 'train/123-1'):
            git(private, 'branch', name)
        git(private, 'tag', 'live-20261203-999')
        for repo in (private, public):
            git(cls.base, 'clone', '--bare', '--no-local', str(repo), repo.name + '.git')

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=self.base)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.public = self.root / 'public.git'
        self.private = self.root / 'private.git'
        for repo in (self.public, self.private):
            shutil.copytree(self.base / repo.name, repo)
        self.before = self.refs()
        self.args = sync.parse_args(['--private', str(self.private), '--public', str(self.public),
                                     '--expected-public-main', self.original,
                                     '--release', self.server.tag, self.server.commit, self.server.tree,
                                     '--target', self.connector.tag, self.connector.commit, self.connector.tree])

    def refs(self):
        return {ref: oid for oid, ref in (line.split() for line in git(self.public, 'show-ref').splitlines())}

    def execute(self, push=True):
        self.args.push = push
        with contextlib.redirect_stdout(io.StringIO()):
            return sync.sync(self.args)

    def rejected(self, reason):
        before = self.refs()
        with self.assertRaisesRegex(sync.Refused, reason):
            self.execute()
        self.assertEqual(self.refs(), before)

    def test_default_dry_run_and_audits(self):
        self.assertFalse(self.args.push)
        with mock.patch.object(sync, 'publish') as push, mock.patch.object(sync, 'audit', wraps=sync.audit) as audit:
            self.assertIn('Dry run', self.execute(False))
        push.assert_not_called()
        self.assertEqual(self.refs(), self.before)
        self.assertCountEqual([(call.args[0].name, call.args[1]) for call in audit.call_args_list],
                              [('source', self.connector.ref), ('source', self.server.ref),
                               ('public', self.connector.ref), ('public', self.server.ref), ('public', sync.MAIN)])
        for call in audit.call_args_list:
            base = self.original if call.args[0].name == 'public' else None
            self.assertEqual(call.kwargs.get('history_base'), base)

    def test_protocol_allowlist_can_only_be_narrowed(self):
        with mock.patch.dict(os.environ):
            os.environ.pop('GIT_ALLOW_PROTOCOL', None)
            self.assertEqual(sync.environment()['GIT_ALLOW_PROTOCOL'], 'https:ssh:file')
            for value in ('file', 'ext:file:http:file'):
                os.environ['GIT_ALLOW_PROTOCOL'] = value
                self.assertEqual(sync.environment()['GIT_ALLOW_PROTOCOL'], 'file')
            for value in ('', 'ext:http'):
                os.environ['GIT_ALLOW_PROTOCOL'] = value
                with self.assertRaisesRegex(sync.Refused, 'protocol'):
                    sync.environment()

    def test_two_tags_exact_public_history_and_idempotency(self):
        self.execute()
        refs = self.refs()
        self.assertEqual(set(refs), set(self.before) | {self.connector.ref, self.server.ref})
        self.assertEqual(refs[sync.MAIN], refs[self.server.ref])
        self.assertEqual(git(self.public, 'rev-parse', 'main^'), refs[self.connector.ref])
        self.assertEqual(git(self.public, 'rev-parse', 'main^^'), self.original)
        for p in (self.connector, self.server):
            self.assertEqual(sync.trees(self.public, p.ref), sync.trees(self.private, p.ref))
            self.assertEqual(git(self.public, 'show', '-s', '--format=%ae %ce', p.ref),
                             'release@lyra.invalid release@lyra.invalid')
        private_history = git(self.private, 'rev-list', '--all').splitlines()
        self.assertTrue(set(private_history).isdisjoint(git(self.public, 'rev-list', '--all').splitlines()))
        for oid in private_history + [git(self.private, 'rev-parse', self.connector.ref),
                                      git(self.private, 'rev-parse', self.hidden + ':deleted.txt')]:
            with self.assertRaises(subprocess.CalledProcessError):
                git(self.public, 'cat-file', '-t', oid)
        self.args.expected_public_main = refs[sync.MAIN]
        with mock.patch.object(sync, 'publish') as push:
            self.execute()
            push.assert_not_called()
        self.assertEqual(self.refs(), refs)
        # Repair a missing public tag on an existing snapshot without creating new commits.
        git(self.public, 'tag', '-d', self.connector.tag)
        self.execute()
        self.assertEqual(self.refs(), refs)

    def test_external_clone_auto_stage_and_manual_upgrade(self):
        clone, state = self.root / 'clone', self.root / 'state'
        git(self.root, 'clone', '-q', '--no-local', str(self.public), str(clone))
        with mock.patch.dict(os.environ, LYRA_LEGATUS_STATE_DIR=str(state),
                             LYRA_LEGATUS_CONFIG=str(self.root / 'host.json')), \
                contextlib.redirect_stdout(io.StringIO()), mock.patch.object(release, 'restart_service') as restart:
            self.assertEqual(legatus.main(['install', '--from', str(clone), '--tag', self.old, '--tree', self.v1.tree]), 0)
            old = release.verify_active(state)
            self.execute()
            # Self-hosted server reads its own public main. The host has only the previous tag.
            manifest = json.loads(git(self.public, 'show', 'main:' + sync.MANIFEST))
            running = dict(protocol=1, legatus_tree=old['legatus_tree'])
            answer = dict(features={'legatus_release': 1},
                          legatus_release=dict(manifest, eligible=True, seat_epoch=1, drift='behind'))
            target, _ = auto_upgrade.evaluate_target(answer, running, old, {})
            cfg = config.auto_upgrade_config({'auto_upgrade': dict(enabled=True, source=str(clone),
                                                                  restart_mode='stage_only')})
            kind, reason, staged = auto_upgrade.prepare_target(state, cfg, target, running)
            self.assertEqual(kind, 'staged', reason)
            self.assertEqual(git(clone, 'tag').splitlines(), [self.old, self.connector.tag])
            self.assertEqual(release.verify_active(state), old)
            restart.assert_not_called()
            argv = ['upgrade', '--from', str(clone), '--tag', manifest['target_tag'], '--tree']
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertNotEqual(legatus.main(argv + [self.server.tree]), 0)
            self.assertEqual(release.verify_active(state), old)
            self.assertEqual(legatus.main(argv + [manifest['root_tree']]), 0)
            restart.assert_called_once()
            active = release.verify_active(state)
            self.assertEqual(active, staged)
            self.assertEqual(release.read_pointers(state)['previous'], old)
            self.assertEqual((active['tree'], active['legatus_tree'], active['lyra_link_tree']),
                             sync.trees(self.private, self.connector.ref))

    def test_conflicting_tag(self):
        git(self.public, 'tag', self.connector.tag)
        self.rejected('public tag tree conflict')

    def test_already_published_server_needs_only_tags(self):
        self.execute()
        refs = self.refs()
        git(self.public, 'tag', '-d', self.server.tag, self.connector.tag)
        self.args.expected_public_main = refs[sync.MAIN]
        self.execute()
        self.assertEqual(self.refs(), refs)

    def test_rollback_repeats_tree_without_rewinding_main(self):
        self.execute()
        first = self.refs()
        # Both repositories advance past the approved server tree before a new release restores it.
        for repo in (self.private, self.public):
            tip = git(repo, 'commit-tree', self.connector.tree, '-p', 'main', '-m', 'Intervening snapshot')
            git(repo, 'update-ref', sync.MAIN, tip)
        previous = self.refs()[sync.MAIN]
        restored = git(self.private, 'commit-tree', self.server.tree, '-p', 'main', '-m', 'Restore release')
        git(self.private, 'update-ref', sync.MAIN, restored)
        tag = 'live-20261205-5'
        git(self.private, 'tag', tag)
        self.args.release = pin(self.private, tag)
        self.args.expected_public_main = previous
        self.execute()
        refs = self.refs()
        self.assertEqual(git(self.public, 'rev-parse', 'main^'), previous)
        self.assertEqual(refs[sync.MAIN], refs[self.args.release.ref])
        self.assertEqual(git(self.public, 'rev-parse', 'main^{tree}'), self.server.tree)
        self.assertEqual(refs[self.server.ref], first[self.server.ref])
        self.assertEqual(refs[self.connector.ref], first[self.connector.ref])

    def seed_untagged_server(self):
        builder = self.root / 'legacy'
        git(self.root, 'clone', '-q', '--no-local', str(self.public), str(builder))
        tip = commit(builder, {**payload('two'), sync.MANIFEST: json.dumps(self.manifest)}, 'Server only')
        git(builder, 'push', '-q', 'origin', sync.MAIN)
        git(self.public, 'tag', '-d', self.old)
        self.assertEqual(self.refs(), {sync.MAIN: tip})
        self.assertEqual(git(self.public, 'rev-parse', 'main^{tree}'), self.server.tree)
        self.assertNotIn(self.connector.tree, git(self.public, 'log', '--format=%T', 'main').splitlines())
        self.args.expected_public_main = tip
        return tip

    def test_bootstrap_includes_new_target_in_main_history(self):
        base = self.seed_untagged_server()
        self.execute()
        refs = self.refs()
        self.assertEqual(refs[sync.MAIN], refs[self.server.ref])
        self.assertEqual(git(self.public, 'rev-parse', 'main^'), refs[self.connector.ref])
        self.assertEqual(git(self.public, 'rev-parse', 'main^^'), base)
        self.assertEqual(git(self.public, 'rev-parse', 'main^{tree}'), self.server.tree)

    def test_existing_server_tag_cannot_leave_new_target_outside_main(self):
        self.seed_untagged_server()
        git(self.public, 'tag', self.server.tag)
        self.rejected('would not fast-forward')

    def test_existing_tag_does_not_authorize_a_rewind(self):
        self.execute()
        new = git(self.public, 'commit-tree', self.v1.tree, '-p', 'main', '-m', 'Newer main')
        git(self.public, 'update-ref', sync.MAIN, new)
        self.args.expected_public_main = new
        self.rejected('would not fast-forward')

    def test_fresh_fetch_detects_remote_change_after_push(self):
        original = sync.publish

        def race(*args):
            original(*args)
            other = git(self.public, 'commit-tree', self.v1.tree, '-p', 'main', '-m', 'Concurrent update')
            git(self.public, 'update-ref', sync.MAIN, other)

        with mock.patch.object(sync, 'publish', side_effect=race):
            with self.assertRaisesRegex(sync.Refused, 'publication unconfirmed'):
                self.execute()

    def test_named_remote_rejects_separate_push_destination(self):
        git(self.private, 'remote', 'add', 'mirror', str(self.public))
        git(self.private, 'remote', 'set-url', '--push', 'mirror', str(self.private))
        self.args.public = 'mirror'
        previous = Path.cwd()
        try:
            os.chdir(self.private)
            self.rejected('destinations differ')
        finally:
            os.chdir(previous)

    def test_invalid_public_destination_is_not_echoed(self):
        args = ['--private', str(self.private), '--public', 'https://private-value@example.invalid/repo',
                '--expected-public-main', self.original, '--release', self.server.tag, self.server.commit,
                self.server.tree, '--target', self.connector.tag, self.connector.commit, self.connector.tree]
        output = io.StringIO()
        with contextlib.redirect_stderr(output), contextlib.redirect_stdout(output):
            self.assertEqual(sync.main(args), 1)
        self.assertNotIn('private-value', output.getvalue())
        self.assertNotIn(str(self.private), output.getvalue())
        self.assertEqual(self.refs(), self.before)

    def test_concurrent_main_change_after_preflight(self):
        original = sync.publish

        def race(*args):
            new = git(self.public, 'commit-tree', self.v1.tree, '-p', self.original, '-m', 'Concurrent sync')
            git(self.public, 'update-ref', sync.MAIN, new, self.original)
            self.before[sync.MAIN] = new
            original(*args)

        with mock.patch.object(sync, 'publish', side_effect=race):
            with self.assertRaisesRegex(sync.Refused, 'atomic push'):
                self.execute()
        self.assertEqual(self.refs(), self.before)

    def test_concurrent_tag_creation_is_atomic(self):
        original = sync.publish

        def race(*args):
            git(self.public, 'tag', self.server.tag)
            original(*args)

        with mock.patch.object(sync, 'publish', side_effect=race):
            with self.assertRaisesRegex(sync.Refused, 'atomic push'):
                self.execute()
        self.assertEqual(self.refs(), {**self.before, self.server.ref: self.original})

    def test_unapproved_or_unreachable_pins(self):
        self.args.expected_public_main = '0' * 40
        self.rejected('public main changed')
        self.args.expected_public_main = self.original
        self.args.target = sync.Pin('tasks/123-build', self.connector.commit, self.connector.tree)
        self.rejected('invalid live tag')
        self.args.target = sync.Pin(self.connector.tag, self.connector.commit, self.server.tree)
        self.rejected('private tag tree mismatch')
        self.args.target = self.connector
        git(self.private, 'update-ref', sync.MAIN, self.connector.commit)
        self.rejected('approved main commit')

    def test_forbidden_ancestor(self):
        self.assertEqual(sync.BAD, ('f74a52a', 'b184269'))
        with mock.patch.object(sync, 'BAD', (self.hidden[:7],)):
            self.rejected('forbidden ancestor')

    def alternate_release(self, files):
        builder = self.root / 'builder'
        if not builder.exists():
            git(self.root, 'clone', '-q', '--no-local', str(self.private), str(builder))
        tip = commit(builder, files, 'Fixture server')
        git(builder, 'tag', '-f', self.server.tag, tip)
        git(builder, 'push', '-q', 'origin', sync.MAIN, '+' + self.server.ref)
        self.args.release = pin(builder, self.server.tag)

    def test_real_source_audit_fails_without_exposing_samples(self):
        self.alternate_release({'unsafe.txt': 'ghp_' + 'X' * 24})
        self.rejected('^public audit failed$')

    def test_legacy_public_author_allows_clean_snapshots_and_retry(self):
        with mock.patch.dict(IDENTITY, GIT_AUTHOR_EMAIL='fixture@unapproved.invalid'):
            tip = git(self.public, 'commit-tree', self.v1.tree, '-p', self.original, '-m', 'Bad public author')
        git(self.public, 'update-ref', sync.MAIN, tip)
        self.args.expected_public_main = tip
        with self.assertRaisesRegex(sync.Refused, 'public audit failed'):
            sync.audit(self.public, sync.MAIN)
        self.execute()
        self.assertEqual(git(self.public, 'rev-parse', 'main^^'), tip)
        published = self.refs()
        self.args.expected_public_main = published[sync.MAIN]
        self.execute()
        self.assertEqual(self.refs(), published)

    def test_new_public_author_or_subject_fails(self):
        snapshot = sync.snapshot

        def altered(source, public, approved, parent):
            result = snapshot(source, public, approved, parent)
            if approved != self.connector:
                return result
            with mock.patch.dict(IDENTITY, GIT_AUTHOR_EMAIL=email):
                return git(public, 'commit-tree', approved.tree, '-p', parent, '-m', subject)

        for email, subject in [('fixture@unapproved.invalid', 'Snapshot'),
                               ('fixture@lyra.invalid', 'ghp_' + 'Y' * 24)]:
            with self.subTest(email=email), mock.patch.object(sync, 'snapshot', side_effect=altered):
                self.rejected('^public audit failed$')

    def test_public_tree_is_scanned_even_when_no_new_commits(self):
        self.alternate_release({'unsafe.txt': 'ghp_' + 'Z' * 24})
        staged = self.root / 'staged.git'
        git(self.root, 'init', '--bare', '-q', str(staged))
        git(staged, 'fetch', '--no-tags', str(self.public), sync.MAIN + ':' + sync.MAIN)
        pin = self.args.release
        tip = sync.snapshot(self.private, staged, pin, self.original)
        git(staged, 'update-ref', pin.ref, tip)
        for base in (self.original, tip):
            with self.subTest(base=base), self.assertRaisesRegex(sync.Refused, '^public audit failed$'):
                sync.audit(staged, pin.ref, history_base=base)

    def test_mixed_public_cache_seeds_only_the_old_public_tip(self):
        # Even if the cache contains the future snapshots, verify must get them from the public remote.
        cache = self.root / 'mixed.git'
        shutil.copytree(self.public, cache)
        self.args.public = str(cache)
        self.execute()
        git(cache, 'fetch', '--no-tags', str(self.private), sync.MAIN + ':refs/heads/private')
        self.assertEqual(git(cache, 'rev-parse', 'private'), self.server.commit)
        original_refs = git(cache, 'show-ref')
        self.args.public = str(self.public)
        self.args.public_cache = str(cache)
        expected = set(git(self.public, 'rev-list', '--objects', '--no-object-names', self.original).splitlines())
        real_git = sync.git
        seeds, remotes = [], []

        def inspect(repo, *args, **kwargs):
            if args[0] == 'fetch' and str(cache) in args:
                self.assertEqual(args[args.index(str(cache)) + 1:], (self.original + ':refs/cache/seed',))
                self.assertIn('--no-tags', args)
                self.assertIn('--no-write-fetch-head', args)
                seeds.append(repo.name)
            if args[0] == 'fetch' and str(self.public) in args:
                self.assertEqual(git(repo, 'for-each-ref'), '')
                self.assertFalse((repo / 'objects/info/alternates').exists())
                objects = git(repo, 'cat-file', '--batch-all-objects', '--batch-check=%(objectname)')
                self.assertEqual(set(objects.splitlines()), expected)
                remotes.append(repo.name)
            return real_git(repo, *args, **kwargs)

        with mock.patch.object(sync, 'git', side_effect=inspect):
            self.execute()
        self.assertEqual(seeds, ['public', 'verify'])
        self.assertEqual(remotes, seeds)
        self.assertEqual(git(cache, 'show-ref'), original_refs)
        self.assertEqual(self.refs()[sync.MAIN], git(cache, 'rev-parse', 'main'))

    def test_cache_miss_and_invalid_paths(self):
        for value in ('relative', str(self.root / 'missing'), str(self.private / 'HEAD')):
            with self.subTest(value=value):
                self.args.public_cache = value
                self.rejected('cache')
        # A cache with no verified public base cannot supply any refs.
        self.args.public_cache = str(self.private)
        self.execute()
        self.assertEqual(git(self.public, 'rev-parse', 'main^^'), self.original)

    def test_manifest_validation(self):
        for field, value, error in (
                ('root_tree', self.v1.tree, 'manifest pin'), ('target_tag', self.old, 'manifest pin'),
                ('legatus_tree', 'a' * 40, 'manifest pin'), ('legatus_epoch', True, 'invalid epoch'),
                ('legatus_epoch', 3, 'inconsistent target epoch'), ('min_protocol', 0, 'protocol floor'),
                ('min_protocol', 2, 'protocol below')):
            with self.subTest(field=field, value=value):
                self.alternate_release({sync.MANIFEST: json.dumps({**self.manifest, field: value})})
                self.rejected(error)


if __name__ == '__main__':
    unittest.main()
