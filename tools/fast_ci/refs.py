"""Which Git refs the runner follows, and nothing else: a ref name is checked here before it reaches any command."""

import re

SHA_RE = re.compile(r'[0-9a-f]{40}')
BRANCH_RE = re.compile(r'(?:main|(?:tasks|train)/[A-Za-z0-9][A-Za-z0-9._+/-]*)')
TASK_BRANCH_RE = re.compile(r'(?:tasks|train)/(\d{1,9})(?=[A-Za-z]|-|$)')    # the server's rule (ci.py)
MAX_BRANCH = 200


def valid_branch(name):
  return (isinstance(name, str) and len(name) <= MAX_BRANCH and BRANCH_RE.fullmatch(name) is not None
          and '..' not in name and '//' not in name and not name.endswith(('/', '.lock', '.')) and '/.' not in name)


def wanted(name, patterns):
  """True for a branch the configuration follows. Anything else, and any odd name, is ignored."""
  if not valid_branch(name):
    return False
  return any(name == p or (p.endswith('/*') and name.startswith(p[:-1])) for p in patterns)


def parse_ls_remote(text, patterns):
  """{branch: sha} for the followed branches in `git ls-remote --heads` output. Malformed lines are skipped."""
  out = {}
  for line in text.splitlines():
    sha, sep, ref = line.partition('\t')
    if not sep or not ref.startswith('refs/heads/') or not SHA_RE.fullmatch(sha):
      continue
    branch = ref[len('refs/heads/'):]
    if wanted(branch, patterns):
      out[branch] = sha
  return out


def task_hint(branch):
  m = TASK_BRANCH_RE.match(branch)
  return int(m.group(1)) if m else None
