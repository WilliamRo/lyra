#!/usr/bin/env python3
"""Publish audited tree snapshots on independent public history after a private release.

Run from the operator's trusted checkout. Supply remote names, credential-free
Git URLs or absolute local repository paths. A dry run does all checks locally.
Use the server release pin and the separate connector pin it advertises.
Review the plan before repeating with --push. For a retry, confirm the
current public main and supply its full commit ID again.
"""

import argparse
from dataclasses import dataclass
from datetime import date
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile


AUDIT = Path(__file__).resolve().with_name('public_audit.py')
MAIN = 'refs/heads/main'
MANIFEST = 'server/lyra_server/legatus_manifest.json'
BAD = ('f74a52a', 'b184269')
OID = re.compile('[0-9a-f]{40}')
TAG = re.compile(r'live-([0-9]{4})([0-9]{2})([0-9]{2})-[A-Za-z0-9][A-Za-z0-9._-]{0,84}')


class Refused(Exception):
    """Only fixed, public-safe diagnostics may cross the CLI boundary."""


def require(ok, message):
    if not ok:
        raise Refused(message)


@dataclass(frozen=True)
class Pin:
    tag: str
    commit: str
    tree: str

    @property
    def ref(self):
        return 'refs/tags/' + self.tag

    def validate(self):
        match = TAG.fullmatch(self.tag)
        require(match and '..' not in self.tag and not self.tag.endswith(('.', '.lock')), 'invalid live tag')
        try:
            date(*map(int, match.groups()))
        except ValueError:
            raise Refused('invalid release date') from None
        require(OID.fullmatch(self.commit) and OID.fullmatch(self.tree), 'expected full commit and tree pins')


def environment():
    # No inherited Git directory, replace refs, templates, remote rewrites or push defaults.
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith('GIT_')}
    allowed = ('https', 'ssh', 'file')
    requested = os.environ.get('GIT_ALLOW_PROTOCOL', ':'.join(allowed)).split(':')
    protocols = ':'.join(p for p in allowed if p in requested)
    require(protocols, 'no permitted Git protocol')
    env.update(GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL=os.devnull, GIT_NO_REPLACE_OBJECTS='1',
               GIT_TERMINAL_PROMPT='0', GCM_INTERACTIVE='never', GIT_SSH_COMMAND='ssh -o BatchMode=yes',
               GIT_ALLOW_PROTOCOL=protocols, LC_ALL='C')
    return env


def run(argv, *, data=None, extra=None, failure='Git operation failed'):
    try:
        result = subprocess.run(argv, input=data, capture_output=True, timeout=300,
                                env={**environment(), **(extra or {})})
    except (OSError, subprocess.SubprocessError):
        raise Refused(failure) from None
    require(result.returncode == 0, failure)
    return result.stdout


def git(repo, *args, **kwargs):
    return run(['git', '-C', str(repo), '-c', 'http.followRedirects=false', *args], **kwargs)


def read(repo, *args, **kwargs):
    return git(repo, *args, **kwargs).decode('utf-8').strip()


def endpoint(value, *, public):
    if re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9_-]*', value):
        # Resolve the name here, then use one literal destination for reads and writes.
        urls = read('.', 'config', '--get-all', 'remote.' + value + '.url').splitlines()
        require(len(urls) == 1, 'expected one remote URL')
        require(urls == read('.', 'remote', 'get-url', '--all', value).splitlines(), 'remote URL rewrite')
        if public:
            require(urls == read('.', 'remote', 'get-url', '--push', '--all', value).splitlines(),
                    'public fetch and push destinations differ')
        value = urls[0]
    if Path(value).is_absolute():
        return str(Path(value).resolve(strict=True))
    require(re.fullmatch(r'(?:https://|ssh://git@|git@)[a-zA-Z0-9.-]+[/:][a-zA-Z0-9._/-]+', value),
            'expected a credential-free Git URL or an absolute local path')
    if public:
        require(re.fullmatch(r'(?:https://github\.com/|ssh://git@github\.com/|git@github\.com:)'
                             r'WilliamRo/lyra(?:\.git)?', value, re.I), 'unexpected public destination')
    return value


def init_bare(path, url):
    path.mkdir()
    git(path, 'init', '-q', '--bare', '--template=', '--initial-branch=main')
    # Allow native HTTPS credential stores without importing arbitrary Git configuration.
    if url.startswith('https://'):
        helper = subprocess.run(['git', 'config', '--get-urlmatch', 'credential.helper', url],
                                capture_output=True, timeout=10)
        name = helper.stdout.decode().strip()
        if helper.returncode == 0 and re.fullmatch(r'[a-zA-Z0-9_-]+', name):
            git(path, 'config', 'credential.helper', name)
    return path


def advertised(repo, url, pins):
    # ls-remote patterns can also match the tail of an unrelated ref.
    names = [MAIN, *(p.ref for p in pins)]
    lines = read(repo, 'ls-remote', '--refs', '--', url, *names).splitlines()
    refs = {ref: oid for oid, ref in (line.split('\t') for line in lines) if ref in names}
    require(all(OID.fullmatch(oid) for oid in refs.values()), 'invalid advertised object ID')
    return refs


def cache_path(value):
    if value is None:
        return None
    path = Path(value)
    require(path.is_absolute() and not path.drive.startswith('\\\\'), 'expected an absolute local cache path')
    try:
        path = path.resolve(strict=True)
    except (OSError, RuntimeError):
        raise Refused('public cache directory unavailable') from None
    require(path.is_dir(), 'public cache must be a directory')
    return path


def seed(repo, cache, base):
    # A cache can hold unrelated private refs or even the future release. Request only the
    # old public main by object ID, including when filling the independent verification repo.
    try:
        cached = read(cache, 'rev-parse', '--verify', '--quiet', base + '^{commit}',
                      extra={'GIT_NO_LAZY_FETCH': '1'})
    except Refused:
        return False  # Cache miss. The authoritative fetch still runs.
    if cached != base:
        return False
    ref = 'refs/cache/seed'
    git(repo, 'fetch', '--no-tags', '--no-write-fetch-head', '--', str(cache), base + ':' + ref,
        extra={'GIT_NO_LAZY_FETCH': '1'}, failure='public cache seed failed')
    git(repo, 'update-ref', '-d', ref, base)
    return True


def fetch(repo, url, refs, *, cache=None, base=None):
    # Once the seed ref is gone, give Git the exact negotiation tip so it can advertise
    # the objects it already has without retaining any cache refs.
    tips = ['--negotiation-tip=' + base] if cache is not None and seed(repo, cache, base) else []
    git(repo, 'fetch', '--no-tags', '--no-write-fetch-head', *tips, '--', url, *(r + ':' + r for r in refs))
    require(read(repo, 'rev-parse', '--is-shallow-repository') == 'false', 'incomplete history')
    for ref, oid in refs.items():
        require(read(repo, 'rev-parse', '--verify', ref) == oid, 'remote ref changed during fetch')


def audit(repo, ref, *, history_base=None):
    options = [] if history_base is None else ['--history-base', history_base]
    report = json.loads(run([sys.executable, '-B', str(AUDIT), '--root', str(repo),
                             '--git-ref', ref, '--check-history', *options, '--json'], failure='public audit failed'))
    require(report['scanned_files'] > 0 and report['findings'] == [], 'public audit failed')


def history(repo, *refs):
    commits = set(read(repo, 'rev-list', *refs).splitlines())
    require(commits and not any(c.startswith(BAD) for c in commits), 'forbidden ancestor')
    return commits


def trees(repo, ref):
    root = read(repo, 'rev-parse', '--verify', ref + '^{tree}')
    parts = {}
    for line in read(repo, 'ls-tree', root, '--', 'connectors/legatus', 'connectors/lyra-link').splitlines():
        mode, kind, oid, path = line.split()
        require(mode == '040000' and kind == 'tree', 'invalid connector tree')
        parts[path] = oid
    require(len(parts) == 2, 'missing connector tree')
    return root, parts['connectors/legatus'], parts['connectors/lyra-link']


def verify_source(repo, release, target, pins):
    private = history(repo, MAIN)
    expected = {}
    for p in pins:
        require(read(repo, 'rev-parse', '--verify', p.ref + '^{commit}') == p.commit and p.commit in private,
                'private tag does not match an approved main commit')
        expected[p.ref] = trees(repo, p.ref)
        require(expected[p.ref][0] == p.tree, 'private tag tree mismatch')
    git(repo, 'merge-base', '--is-ancestor', target.commit, release.commit,
        failure='connector target is not in the release history')
    manifest = json.loads(git(repo, 'cat-file', 'blob', release.tree + ':' + MANIFEST))
    legatus = expected[target.ref][1]
    require((manifest['target_tag'], manifest['root_tree'], manifest['legatus_tree']) ==
            (target.tag, target.tree, legatus), 'manifest pin mismatch')
    epoch, floor = manifest['legatus_epoch'], manifest['min_protocol']
    require(all(type(n) is int and n >= 1 for n in (epoch, floor)), 'invalid epoch or protocol floor')
    if 'known' in manifest:
        known = manifest['known'][legatus]['epoch']
        require(type(known) is int and known == epoch, 'inconsistent target epoch')
    required = ['RELEASE_PROTOCOL', 'scripts/legatus.py', 'scripts/legatuslib/release.py']
    entries = read(repo, 'ls-tree', legatus, '--', *required).splitlines()
    require(len(entries) == len(required) and all(e.startswith(('100644 blob ', '100755 blob ')) for e in entries),
            'incomplete Legatus release')
    protocol = git(repo, 'cat-file', 'blob', legatus + ':RELEASE_PROTOCOL')
    require(re.fullmatch(rb'[0-9]+(?:\r?\n)?', protocol) and int(protocol) >= floor, 'protocol below floor')
    for p in pins:
        audit(repo, p.ref)
    return expected, private


def snapshot(source, public, pin, parent):
    # Pack from a tree, never a commit or annotated tag. No alternates or
    # private refs enter the pushing repository, even temporarily.
    pack = git(source, 'pack-objects', '--stdout', '--revs', data=(pin.tree + '\n').encode())
    git(public, 'index-pack', '--stdin', '--strict', data=pack)
    stamp = read(source, 'show', '-s', '--format=%ct', pin.commit) + ' +0000'
    env = {f'GIT_{role}_{key}': value for role in ('AUTHOR', 'COMMITTER')
           for key, value in [('NAME', 'Lyra'), ('EMAIL', 'release@lyra.invalid'), ('DATE', stamp)]}
    return read(public, 'commit-tree', pin.tree, '-p', parent, '-m', 'Public snapshot ' + pin.tag, extra=env)


def stage(source, public, existing, release, pins, expected, private):
    # An approved tree may already be a public snapshot without a tag.
    by_tree = {}
    published = set()
    for line in read(public, 'log', '--format=%H %T', MAIN).splitlines():
        commit, tree = line.split()
        by_tree.setdefault(tree, commit)
        published.add(commit)
    base = parent = existing[MAIN]
    bases = {MAIN: base}
    desired = dict(existing)
    for p in pins:  # target first, then the server release carrying its manifest
        if p.ref in existing:
            commit = read(public, 'rev-parse', '--verify', p.ref + '^{commit}')
        else:
            commit = by_tree.get(p.tree)
            # A repeated release tree must still follow the current tip and any new target.
            if not commit or (p == release and commit != parent):
                commit = snapshot(source, public, p, parent)
                if p != release:
                    parent = commit
            git(public, 'update-ref', p.ref, commit)
            desired[p.ref] = commit
        require(trees(public, p.ref) == expected[p.ref], 'public tag tree conflict')
        # On retry or tag repair the connector can predate main. If the commit is
        # provably in the old main's history, its new metadata range is empty.
        bases[p.ref] = commit if commit in published else base
        if p == release:
            git(public, 'merge-base', '--is-ancestor', parent, commit, failure='public main would not fast-forward')
            git(public, 'update-ref', MAIN, commit, base)
            desired[MAIN] = commit

    require(not history(public, *desired).intersection(private), 'public and private commit histories overlap')
    for ref in desired:
        audit(public, ref, history_base=bases[ref])
    return desired


def publish(repo, url, existing, desired):
    changes = [r for r in desired if r not in existing or r == MAIN]
    leases = ['--force-with-lease=' + r + ':' + existing.get(r, '') for r in changes]
    git(repo, 'push', '--atomic', '--no-follow-tags', '--recurse-submodules=no', *leases, '--', url,
        *(desired[r] + ':' + r for r in changes), failure='atomic push rejected or unconfirmed, verify remote refs')


def sync(args):
    release, target = args.release, args.target
    pins = list(dict.fromkeys([target, release]))
    for pin in pins:
        pin.validate()
    require(len({p.tag for p in pins}) == len(pins), 'inconsistent pins for one tag')
    require(OID.fullmatch(args.expected_public_main), 'expected a full public main pin')
    cache = cache_path(args.public_cache)
    private_url = endpoint(args.private, public=False)
    public_url = endpoint(args.public, public=True)
    require(private_url != public_url, 'source and destination must differ')
    with tempfile.TemporaryDirectory(prefix='lyra-sync-') as tmp:
        root = Path(tmp)
        source = init_bare(root / 'source', private_url)
        public = init_bare(root / 'public', public_url)
        existing = advertised(public, public_url, pins)
        require(existing.get(MAIN) == args.expected_public_main, 'public main changed')
        approved = advertised(source, private_url, pins)
        require(set(approved) == {MAIN, *(p.ref for p in pins)}, 'missing private main or tag')
        fetch(source, private_url, approved)
        expected, private = verify_source(source, release, target, pins)
        fetch(public, public_url, existing, cache=cache, base=existing[MAIN])
        desired = stage(source, public, existing, release, pins, expected, private)
        expected[MAIN] = expected[release.ref]
        for ref, oid in desired.items():
            print(ref, oid, 'tree', expected[ref][0])
        if not args.push:
            return 'Dry run passed. No refs published.'
        require(advertised(source, private_url, pins) == approved, 'private refs changed')
        require(advertised(public, public_url, pins) == existing, 'public refs changed')
        if desired != existing:
            publish(public, public_url, existing, desired)
        try:
            verify = init_bare(root / 'verify', public_url)
            fetch(verify, public_url, desired, cache=cache, base=existing[MAIN])
            for ref, want in expected.items():
                require(trees(verify, ref) == want, 'unexpected public trees')
        except (Refused, OSError, ValueError, subprocess.SubprocessError):
            raise Refused('publication unconfirmed, inspect public refs before retrying') from None
        return 'Public refs and connector trees verified.'


def parse_args(argv):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('--private', default='origin')
    parser.add_argument('--public', required=True, help='public GitHub mirror remote/URL or absolute local path')
    parser.add_argument('--expected-public-main', required=True)
    parser.add_argument('--public-cache', help='absolute local Git directory to seed the verified old public main')
    for name in ('release', 'target'):
        parser.add_argument('--' + name, nargs=3, required=True, metavar=('TAG', 'COMMIT', 'ROOT_TREE'))
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--dry-run', action='store_true', help='default')
    mode.add_argument('--push', action='store_true', help='publish only the verified main and missing tags')
    args = parser.parse_args(argv)
    args.release, args.target = Pin(*args.release), Pin(*args.target)
    return args


def main(argv=None):
    try:
        print(sync(parse_args(argv)))
        return 0
    except Refused as exc:
        print('Refused:', exc, file=sys.stderr)
    except (ValueError, KeyError, TypeError, OSError, subprocess.SubprocessError):
        print('Refused: invalid metadata or unavailable repository. Verify refs before retrying.', file=sys.stderr)
    return 1


if __name__ == '__main__':
    sys.exit(main())
