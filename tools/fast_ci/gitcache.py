"""The runner's own bare clone: list the remote's branches, fetch the ones we run, hand out detached worktrees."""

import os
import shutil
import signal
import subprocess
from pathlib import Path

from . import refs

EMPTY_TREE = '4b825dc642cb6eb9a060e54bf8d69288fbee4904'
BARE_CONFIG = '[core]\n\trepositoryformatversion = 0\n\tfilemode = true\n\tbare = true\n'


class GitError(RuntimeError):
  pass


def subcommand(args):
  """The git command in an argument list, skipping leading -c name=value pairs and options."""
  it = iter(args)
  for arg in it:
    if arg == '-c':
      next(it, None)
    elif not arg.startswith('-'):
      return arg
  return 'command'


class GitCache:
  def __init__(self, cfg, state_dir):
    self.cfg, self.state = cfg, Path(state_dir)
    self.seed_note = ''
    self.dir = self.state / 'cache.git'
    self.home = self.state / 'githome'
    self.config = self.state / 'gitconfig'

  def env(self):
    return {'PATH': self.cfg['path'], 'HOME': str(self.home), 'GIT_CONFIG_GLOBAL': str(self.config),
            'GIT_CONFIG_NOSYSTEM': '1', 'GIT_TERMINAL_PROMPT': '0', 'LANG': 'C.UTF-8', 'LC_ALL': 'C.UTF-8'}

  def wanted_config(self):
    lines = ['[core]\n\thooksPath = /dev/null\n', '[protocol "ext"]\n\tallow = never\n',
             '[protocol "file"]\n\tallow = always\n', '[gc]\n\tauto = 0\n']
    if self.cfg.get('git_credential_file'):
      lines.append(f'[credential]\n\thelper = store --file={self.cfg["git_credential_file"]}\n')
    return ''.join(lines)

  def ensure_config(self):
    """Write the two configuration files git reads for the service, unless they already say exactly this.

    Both git commands that touch the network read them, and a credential helper or a URL rewrite in either would run
    in the service. Nothing in the sandbox can see this folder, and the files are rewritten before every git command
    anyway, so a stray change never survives to the next one.
    """
    self.home.mkdir(parents=True, exist_ok=True)
    files = [(self.config, self.wanted_config())]
    if self.dir.exists():
      files.append((self.dir / 'config', BARE_CONFIG))
    for path, text in files:
      try:
        if path.read_text(encoding='utf-8') == text:
          continue
      except OSError:
        pass
      tmp = path.with_name(path.name + '.new')
      tmp.write_text(text, encoding='utf-8')
      os.chmod(tmp, 0o600)
      os.replace(tmp, path)

  def prepare(self):
    """Write the configuration, and make the cache. A brand new cache is first filled from the pinned install."""
    self.ensure_config()
    fresh = not self.dir.exists()
    if fresh:
      self.git('init', '--bare', '--quiet', str(self.dir), cwd=self.state)
    self.ensure_config()
    if fresh:
      self.seed_note = self.seed_from_install()

  def seed_from_install(self):
    """Copy the history the pinned install already has into an empty cache, so the first fetch from the remote only
    brings what is new. Only a plain, readable, full Git checkout is used; anything else is skipped, and a failure here
    never stops the service. Returns one line for the log."""
    if not self.cfg.get('seed_cache_from_install', True):
      return 'cache not pre-seeded: seed_cache_from_install is off'
    install = Path(self.cfg.get('install_dir') or '')
    if not (install / '.git').exists():
      return 'cache not pre-seeded: the pinned install is not a Git checkout'
    # The install belongs to another user (root, in the runbook), which git refuses to read unless told it is safe.
    safe = ['-c', f'safe.directory={install}', '-c', f'safe.directory={install}/.git']
    try:
      shallow = self.git(*safe, 'rev-parse', '--is-shallow-repository', cwd=install, check=False, timeout=30)
      if shallow.returncode != 0:
        return 'cache not pre-seeded: the pinned install is not a readable Git checkout'
      if shallow.stdout.strip() != 'false':
        return 'cache not pre-seeded: the pinned install is a shallow clone (clone it in full to speed up the first start)'
      refs = [r for r in ('HEAD', 'refs/remotes/origin/main', 'refs/heads/main')
              if self.git(*safe, 'rev-parse', '--verify', '--quiet', r + '^{commit}', cwd=install, check=False,
                          timeout=30).returncode == 0]
      if not refs:
        return 'cache not pre-seeded: the pinned install has no commits to copy'
      specs = [f'+{r}:refs/fastci/seed/{n}' for n, r in enumerate(refs)]
      self.git(*safe, 'fetch', '--no-tags', '--quiet', '--force', str(install), *specs,
               timeout=self.cfg.get('fetch_timeout_sec', 600))
    except (GitError, OSError) as exc:
      return f'cache not pre-seeded: {exc}'
    return f'cache pre-seeded from the pinned install ({len(refs)} refs)'

  def run(self, argv, cwd, timeout, input_text=None):
    """Run git in its own process group. A timeout ends the whole group (git starts helpers) and becomes a GitError."""
    proc = subprocess.Popen(argv, cwd=str(cwd), env=self.env(), text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            stdin=subprocess.DEVNULL if input_text is None else subprocess.PIPE, start_new_session=True)
    try:
      out, err = proc.communicate(input=input_text, timeout=timeout)
    except subprocess.TimeoutExpired:
      try:
        os.killpg(proc.pid, signal.SIGKILL)
      except (ProcessLookupError, PermissionError):
        proc.kill()
      proc.communicate()
      raise GitError(f'git {subcommand(argv[2:])} timed out after {timeout}s') from None
    return subprocess.CompletedProcess(argv, proc.returncode, out, err)

  def git(self, *args, cwd=None, check=True, timeout=120, input_text=None):
    self.ensure_config()
    proc = self.run(['git', '--no-replace-objects', *args], cwd or self.dir, timeout, input_text)
    if check and proc.returncode != 0:
      raise GitError(f'git {subcommand(args)} failed (exit {proc.returncode}): {proc.stderr.strip()[-300:]}')
    return proc

  def ls_remote(self):
    patterns = ['refs/heads/' + p for p in self.cfg['branch_patterns']]
    out = self.git('ls-remote', '--heads', self.cfg['git_url'], *patterns, cwd=self.state,
                   timeout=self.cfg.get('ls_remote_timeout_sec', 120)).stdout
    return refs.parse_ls_remote(out, self.cfg['branch_patterns'])

  def fetch(self, branch):
    """Fetch a branch and main into private refs; returns (commit, main_sha) as fetched, which may be newer than polled."""
    if not refs.valid_branch(branch):
      raise GitError('refusing an unusual branch name')
    specs = [f'+refs/heads/{branch}:refs/fastci/heads/{branch}', '+refs/heads/main:refs/fastci/heads/main']
    self.git('fetch', '--no-tags', '--quiet', '--force', self.cfg['git_url'], *dict.fromkeys(specs),
             timeout=self.cfg.get('fetch_timeout_sec', 600))
    return self.rev(f'refs/fastci/heads/{branch}'), self.rev('refs/fastci/heads/main')

  def rev(self, name):
    return self.git('rev-parse', '--verify', name + '^{commit}').stdout.strip()

  def tree(self, commit):
    return self.git('rev-parse', '--verify', commit + '^{tree}').stdout.strip()

  def base_for(self, branch, commit, main_sha):
    """The commit a run is measured from: the merge base with main, or the parent when this is main itself."""
    if branch == 'main':
      parent = self.git('rev-parse', '--verify', '--quiet', commit + '^', check=False)
      return parent.stdout.strip() if parent.returncode == 0 else EMPTY_TREE
    mb = self.git('merge-base', main_sha, commit, check=False)
    return mb.stdout.strip() if mb.returncode == 0 and mb.stdout.strip() else EMPTY_TREE

  def changed(self, base, commit):
    out = self.git('diff', '--name-status', '--no-renames', '-z', base, commit, '--').stdout
    parts = out.split('\0')
    return [(parts[i], parts[i + 1]) for i in range(0, len(parts) - 1, 2) if parts[i]]

  def checkout(self, path, branch, commit):
    """A separate repository for one run, with its own copy of the objects, checked out at `commit`.

    It is not a git worktree of the cache: a worktree's .git file points back into the cache, so code under test could
    reach it. Here the only link is this one-time fetch.
    """
    path = Path(path)
    path.mkdir(parents=True, exist_ok=True)
    self.git('init', '--quiet', str(path), cwd=path.parent)
    self.git('fetch', '--quiet', '--no-tags', str(self.dir), f'+refs/fastci/heads/{branch}:refs/heads/{branch}',
             '+refs/fastci/heads/main:refs/heads/main', cwd=path, timeout=240)
    self.git('checkout', '--quiet', '--detach', commit, cwd=path, timeout=240)

  @staticmethod
  def remove(path):
    shutil.rmtree(path, ignore_errors=True)
