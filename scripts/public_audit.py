#!/usr/bin/env python3
"""Read-only public-release privacy & secret audit for Lyra (stdlib-only).

Scans tracked files (or a target Git ref) for internal domains, CGNAT/LAN IPs,
real developer home paths or cloud-sync markers, non-synthetic emails, secrets/PEM
headers, internal operator handles in deploy/, and non-generic test host labels.
"""

from __future__ import annotations

import argparse
from pathlib import Path
import re
import subprocess
import sys

REPO_ROOT = Path(__file__).resolve().parents[1]

# Split literals intentionally so the audit script itself triggers zero self-hits.
_PROD_DOMAIN = 'lyra' + '.fans'
_LOC_HOST = 'Malay' + 'sia'

SKIP_EXTENSIONS = frozenset({
    '.png', '.jpg', '.jpeg', '.gif', '.webp', '.woff', '.woff2', '.ttf', '.ico', '.dat',
})

PROD_DOMAIN_RE = re.compile(re.escape(_PROD_DOMAIN), re.I)
LOC_HOST_RE = re.compile(r'\b' + re.escape(_LOC_HOST) + r'\b', re.I)
TAILSCALE_IP_RE = re.compile(r'\b100\.(?:6[4-9]|[7-9]\d|1[01]\d|12[0-7])\.\d{1,3}\.\d{1,3}\b')
RFC1918_IP_RE = re.compile(
    r'\b(?:192\.168\.\d{1,3}\.\d{1,3}|10\.\d{1,3}\.\d{1,3}\.\d{1,3}|'
    r'172\.(?:1[6-9]|2\d|3[01])\.\d{1,3}\.\d{1,3})\b'
)
POSIX_HOME_RE = re.compile(r'/(?:Users|home)/([A-Za-z0-9._-]+)(?:/[^\s\'"`)]*)?')
WIN_HOME_RE = re.compile(r'[A-Za-z]:(?:\\\\?|/)Users(?:\\\\?|/)([A-Za-z0-9._-]+)')
PERSONAL_MARKER_RE = re.compile(
    r'(?:' + 'Dropbox' + '-XAI' + r'|William' + r' Ro|lyra-task\d+|lyra-(?:boris|larry|chris|demis|serg|gem))',
    re.I,
)
EMAIL_RE = re.compile(r'\b([A-Za-z0-9._%+-]+@([A-Za-z0-9.-]+\.[A-Za-z]{2,}))\b')
PEM_RE = re.compile(r'-----BEGIN (?:RSA |EC |OPENSSH )?' + 'PRIVATE KEY-----')
SECRET_RE = re.compile(
    r'\b(?:lyra_[a-z]+_[A-Za-z0-9_-]{8,}|gh[pousr]_[A-Za-z0-9]{12,}|'
    r'github_pat_[A-Za-z0-9_]{12,}|AKIA[0-9A-Z]{16})\b'
)
SK_RE = re.compile(r'\bsk-(?!(?:badge|current|dialog|history|page|pager)-[A-Za-z0-9_-]+)[A-Za-z0-9_-]{12,}\b')
DEPLOY_HANDLE_RE = re.compile(r'\b(?:larry|boris|chris|demis|serg|gem|peter)\b', re.I)

SYNTHETIC_HOME_USERS = frozenset({'USER', 'example', 'me', 'private', 'u', 'x'})

ALLOW_HOME_USERS = {
    'server/tests/test_server.py': frozenset({'alice', 'secret'}),
}

NON_SECRET_IDENTIFIERS = frozenset({'lyra_drawer_width_px'})

ALLOW_RFC1918 = {
    'connectors/legatus/scripts/test_legatus_host_metrics.py': frozenset({'10.0.' + '0.5'}),
    'connectors/lyra-link/scripts/test_lyra_link.py': frozenset({'10.0.' + '0.1'}),
    'server/tests/test_board_e2e.py': frozenset({'10.0.' + '0.41', '10.0.' + '0.42', '10.0.' + '0.43'}),
    'server/tests/test_server.py': frozenset({'10.0.' + '0.5'}),
}

ALLOW_EMAILS = {
    'server/tests/js/test_engine.js': frozenset({'a@' + 'claude.io'}),
}

ALLOW_SECRETS = {
    'connectors/legatus/scripts/test_legatus_private_progress.py': frozenset({'ghp_' + 'SyntheticSecret1234'}),
    'connectors/lyra-link/scripts/test_lyra_link.py': frozenset({'sk-' + 'proj-canary-api'}),
    'server/tests/test_board_e2e.py': frozenset({'sk-' + 'abc1234567890abcd'}),
    'server/tests/test_server.py': frozenset({
        '-----BEGIN OPENSSH ' + 'PRIVATE KEY-----',
        'sk-' + 'ant-raw-token-999',
    }),
    'server/tests/test_memory_layers.py': frozenset({'-----BEGIN OPENSSH ' + 'PRIVATE KEY-----'}),
}

ALLOW_AUTHOR_EMAIL_DOMAINS = frozenset({'lyra.invalid', 'users.noreply.github.com'})


def _is_synthetic_email(relpath, address, domain):
    low_dom = domain.lower()
    if (low_dom in ('example.com', 'example.org', 'example.test', 'example.invalid', 'lyra.invalid')
            or low_dom.endswith(('.example', '.test', '.invalid'))):
        return True
    return address in ALLOW_EMAILS.get(relpath, ())


def scan_text(relpath, text):
    """Return list of finding dicts for one text file."""
    findings = []

    def add(rule, line_no, sample):
        findings.append({'path': relpath, 'line': line_no, 'rule': rule, 'sample': sample})

    for line_no, line in enumerate(text.splitlines(), 1):
        for m in PROD_DOMAIN_RE.finditer(line):
            add('prod_domain', line_no, m.group(0))
        for m in LOC_HOST_RE.finditer(line):
            add('location_host', line_no, m.group(0))
        for m in TAILSCALE_IP_RE.finditer(line):
            add('tailscale_ip', line_no, m.group(0))
        for m in RFC1918_IP_RE.finditer(line):
            ip = m.group(0)
            if ip not in ALLOW_RFC1918.get(relpath, ()):
                add('rfc1918_ip', line_no, ip)
        for m in PERSONAL_MARKER_RE.finditer(line):
            add('home_path', line_no, m.group(0))
        for rx in (POSIX_HOME_RE, WIN_HOME_RE):
            for m in rx.finditer(line):
                user = m.group(1)
                if user not in SYNTHETIC_HOME_USERS and user not in ALLOW_HOME_USERS.get(relpath, ()):
                    add('home_path', line_no, m.group(0))
        for m in EMAIL_RE.finditer(line):
            addr, dom = m.group(1), m.group(2)
            if not _is_synthetic_email(relpath, addr, dom):
                add('email', line_no, addr)
        for rx in (PEM_RE, SECRET_RE, SK_RE):
            for m in rx.finditer(line):
                tok = m.group(0)
                if tok not in NON_SECRET_IDENTIFIERS and tok not in ALLOW_SECRETS.get(relpath, ()):
                    add('secret_token', line_no, tok)
        if relpath.startswith('deploy/'):
            for m in DEPLOY_HANDLE_RE.finditer(line):
                add('deploy_handle', line_no, m.group(0))
    return findings


def _iter_git_files(root, git_ref):
    cmd = ['git', '-C', str(root), 'ls-tree', '-r', '-z', '--name-only', git_ref]
    res = subprocess.run(cmd, capture_output=True, check=True)
    for raw in res.stdout.split(b'\0'):
        if not raw:
            continue
        relpath = raw.decode('utf-8')
        if Path(relpath).suffix.lower() in SKIP_EXTENSIONS:
            continue
        blob = subprocess.run(
            ['git', '-C', str(root), 'show', f'{git_ref}:{relpath}'],
            capture_output=True, check=True,
        ).stdout
        try:
            yield relpath, blob.decode('utf-8')
        except UnicodeDecodeError:
            continue


def _iter_fs_files(root):
    git_dir = root / '.git'
    if git_dir.exists():
        res = subprocess.run(
            ['git', '-C', str(root), 'ls-files', '-z'],
            capture_output=True,
        )
        if res.returncode == 0:
            for raw in res.stdout.split(b'\0'):
                if not raw:
                    continue
                relpath = raw.decode('utf-8')
                p = root / relpath
                if p.is_file() and p.suffix.lower() not in SKIP_EXTENSIONS:
                    try:
                        yield relpath, p.read_text(encoding='utf-8')
                    except UnicodeDecodeError:
                        continue
            return
    for p in sorted(root.rglob('*')):
        if not p.is_file():
            continue
        rel = p.relative_to(root).as_posix()
        if rel.startswith(('.git/', '__pycache__/')) or '/__pycache__/' in rel:
            continue
        if p.suffix.lower() in SKIP_EXTENSIONS:
            continue
        try:
            yield rel, p.read_text(encoding='utf-8')
        except UnicodeDecodeError:
            continue


def _commit(root, rev, option):
    result = subprocess.run(
        ['git', '-C', str(root), 'rev-parse', '--verify', '--end-of-options', f'{rev}^{{commit}}'],
        capture_output=True, text=True,
    )
    if not rev or result.returncode:
        raise ValueError(f'{option} must name an existing commit')
    return result.stdout.strip()


def audit_history(root, git_ref='HEAD', *, history_base=None):
    """Check commit author/committer emails and subjects on git_ref."""
    if history_base is not None:
        base = _commit(root, history_base, '--history-base')
        tip = _commit(root, git_ref, '--git-ref')
        check = subprocess.run(['git', '-C', str(root), 'merge-base', '--is-ancestor', base, tip],
                               capture_output=True)
        if check.returncode:
            raise ValueError('--history-base must be an ancestor of the audited commit')
        git_ref = f'{base}..{tip}'
    findings = []
    res = subprocess.run(
        ['git', '-C', str(root), 'log', '--format=%H\t%ae\t%ce\t%s', git_ref],
        capture_output=True, text=True, check=True,
    )
    for idx, row in enumerate(res.stdout.splitlines(), 1):
        sha, ae, ce, subj = row.split('\t', 3)
        for label, email in (('author_email', ae), ('committer_email', ce)):
            dom = email.rsplit('@', 1)[-1].lower() if '@' in email else ''
            if dom not in ALLOW_AUTHOR_EMAIL_DOMAINS:
                findings.append({'path': sha[:12], 'line': idx, 'rule': label, 'sample': email})
        for f in scan_text(sha[:12], subj):
            findings.append(f)
    return findings


def audit_repo(root=REPO_ROOT, *, git_ref=None, check_history=False, history_base=None):
    root = Path(root).resolve()
    if history_base is not None:
        if not check_history:
            raise ValueError('--history-base requires --check-history')
        if git_ref is not None:
            # Pin a moving ref once for both scans. Only the metadata scan takes a range.
            git_ref = _commit(root, git_ref, '--git-ref')
    files = list(_iter_git_files(root, git_ref) if git_ref else _iter_fs_files(root))
    findings = []
    for relpath, text in files:
        findings.extend(scan_text(relpath, text))
    if check_history:
        findings.extend(audit_history(root, git_ref or 'HEAD', history_base=history_base))
    return len(files), findings


def main(argv=None):
    import json

    parser = argparse.ArgumentParser(description='Audit Lyra repository files for public GitHub sync safety.')
    parser.add_argument('--root', type=Path, default=REPO_ROOT, help='Repository root directory')
    parser.add_argument('--git-ref', help='Optional git ref/tree to scan instead of working tree')
    parser.add_argument('--check-history', action='store_true', help='Also verify commit author/committer emails and subjects')
    parser.add_argument('--history-base', help='Exclude this verified ancestor and its history from metadata checks only')
    parser.add_argument('--json', action='store_true', help='Emit machine-readable JSON output')
    args = parser.parse_args(argv)

    try:
        scanned, findings = audit_repo(args.root, git_ref=args.git_ref, check_history=args.check_history,
                                       history_base=args.history_base)
    except ValueError as exc:
        parser.error(str(exc))
    if args.json:
        print(json.dumps({'scanned_files': scanned, 'findings': findings}, indent=2))
    elif findings:
        for item in findings:
            print(f"{item['path']}:{item['line']} [{item['rule']}] {item['sample']}", file=sys.stderr)
        print(f'FAIL: {len(findings)} privacy finding(s) across {scanned} files', file=sys.stderr)
    else:
        print(f'OK: 0 privacy findings across {scanned} files')
    return 1 if findings else 0


if __name__ == '__main__':
    raise SystemExit(main())
