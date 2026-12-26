"""Task #262 Batch A: fast-CI run reports.

A *reporter* is a project-bound bearer token that can do one thing: POST /api/v1/ci/runs. Only its SHA-256 hash is
stored, it is matched in constant time, and it is not a principal, so every other route refuses it. A *run* is one
push's result, pinned to (branch, commit, tree, base main). The server never posts a chat message for a run and never
wakes an agent; the board reads the compact `ci` summary on a task and a non-guest `ci` event.

Everything a runner sends is treated as untrusted text: the payload is size-bounded and strictly validated, and every
free-text excerpt is scrubbed of secrets, local paths and private addresses before it is stored.
"""

import hmac
import re
import time

from .db import dumps, loads
from .events import ApiError
from .security import new_token, token_hash

CI_STATES = ('queued', 'running', 'passed', 'failed', 'error', 'cancelled')
FINAL_STATES = ('passed', 'failed', 'error', 'cancelled')
CHECK_STATES = ('queued', 'running', 'passed', 'failed', 'skipped', 'flaky', 'error')
CI_STALE_SEC = 600
PRIOR_DETAIL_PER_RUN = 5
_PRIOR_CHUNK = 100
TOKEN_PREFIX = 'lyra_ci'
MAX_BODY_BYTES = 20 * 1024
MAX_EXCERPT = 2048
MAX_CHECKS = 40
MAX_NAME = 64
MAX_BRANCH = 200
MAX_REPORTER_NAME = 64
HISTORY_DEFAULT, HISTORY_MAX = 20, 50
BAD_TOKEN_WINDOW_KEY = 'ci-token-ip:'

SHA_RE = re.compile(r'[0-9a-f]{40}')
BRANCH_RE = re.compile(r'[A-Za-z0-9][A-Za-z0-9._/+-]*')
CHECK_NAME_RE = re.compile(r'[A-Za-z0-9][A-Za-z0-9 ._:/+-]*')
# tasks/260-b-claude, tasks/243S-bojack, train/236-1, train/243L-10: the leading number is the task id.
TASK_BRANCH_RE = re.compile(r'(?:tasks|train)/(\d{1,9})(?=[A-Za-z]|-|$)')

_RUN_FIELDS = {'run_id', 'branch', 'commit_sha', 'tree_sha', 'base_main_sha', 'state', 'checks', 'cold_gzip_bytes',
               'audit_findings', 'tier0_eligible'}
_CHECK_FIELDS = {'name', 'state', 'duration_ms', 'excerpt'}

# --- scrubbing -------------------------------------------------------------------------------------------------------

_WORD = r'[^\s\\/:*?"\'`<>|,;\[\]{}]+'
_SEG = rf'{_WORD}(?: {_WORD}){{0,2}}'
_SEP = r'[\\/]+'
_LAST = r'[^\s\\/:*?"\'`<>|,;()\[\]{}]+'        # the last word of a path stops at a closing parenthesis

_SCRUBBERS = (
  (re.compile(r'-----BEGIN [A-Z0-9 ]*(?:PRIVATE KEY|CERTIFICATE)-----.*?(?:-----END [A-Z0-9 ]*-----|$)', re.S),
   '<key block>'),
  (re.compile(r'\bBearer\s+[A-Za-z0-9._~+/=-]{8,}', re.I), 'Bearer <redacted>'),
  (re.compile(r'(?i)\b(authorization|api[_-]?key|secret|token|passw(?:or)?d|pwd|credential)s?\b(\s*[:=]\s*)'
              r'(?:"[^"\n]*"|\'[^\'\n]*\'|\S+)'), r'\1\2<redacted>'),
  (re.compile(r'\b(?:lyra_[a-z]+_[A-Za-z0-9_-]{8,}|gh[pousr]_[A-Za-z0-9]{12,}|github_pat_[A-Za-z0-9_]{12,}|'
              r'AKIA[0-9A-Z]{16}|xox[abprs]-[A-Za-z0-9-]{10,}|sk-[A-Za-z0-9_-]{12,}|'
              r'eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,})\b'), '<secret>'),
  (re.compile(r'\b[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}\b'), '<email>'),
  (re.compile(r'\b(?:10\.\d{1,3}\.\d{1,3}\.\d{1,3}|127\.\d{1,3}\.\d{1,3}\.\d{1,3}|192\.168\.\d{1,3}\.\d{1,3}|'
              r'169\.254\.\d{1,3}\.\d{1,3}|172\.(?:1[6-9]|2\d|3[01])\.\d{1,3}\.\d{1,3})\b'), '<private ip>'),
  (re.compile(r'(?i)(?<![0-9a-f:])(?:fe80|fc[0-9a-f]{2}|fd[0-9a-f]{2})(?::[0-9a-f]{0,4}){2,7}(?![0-9a-f:])'),
   '<private ip>'),
  (re.compile(r'\b[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.(?:local|lan|internal|home|corp)\b', re.I), '<host>'),
  # Local paths, in the order that keeps each rule simple: file: URLs, Windows drive paths (either slash), UNC shares,
  # POSIX absolute paths (also inside a colon-separated list), then ~ and environment-variable paths. A segment may hold
  # up to three words, so "Program Files (x86)" and "Jane Doe" go with their path. Web URLs keep their host and path.
  (re.compile(r'(?i)\bfile:(?://[^\s/\'"<>]*)?/[^\s\'"<>,;)]*'), '<path>'),
  (re.compile(rf'(?<![A-Za-z0-9])[A-Za-z]:{_SEP}(?:{_SEG}{_SEP})*(?:{_LAST})?'), '<path>'),
  (re.compile(rf'(?<![\w\\/:])(?:\\\\|//)\??[\\/]?{_WORD}(?:{_SEP}{_LAST})*'), '<path>'),
  (re.compile(rf'(?<![\w/.\-~])/(?!/)(?:{_SEG}/)+(?:{_LAST})?'), '<path>'),
  (re.compile(r'(?<![\w~])~[A-Za-z0-9._-]*(?:[\\/]+[^\s\'"<>,;]*)+'), '<path>'),
  (re.compile(r'(?i)(?<![\w$%])(?:\$\{?(?:HOME|USERPROFILE)\}?|%[A-Za-z_]+%|\$env:[A-Za-z_]+)(?:[\\/]+[^\s\'"<>,;]*)*'),
   '<path>'),
)


def scrub_text(value, limit=MAX_EXCERPT):
  """Single bounded, printable string with secrets, local paths and private addresses replaced."""
  text = value if isinstance(value, str) else ''
  text = ''.join(ch for ch in text.replace('\r\n', '\n').replace('\r', '\n')
                 if ch in '\n\t' or (ch >= ' ' and ch != '\x7f' and not 0x80 <= ord(ch) < 0xa0))
  # Bound the work first: the patterns below are linear, but an excerpt never needs more than a few times its cap.
  text = text[:limit * 4]
  for rx, repl in _SCRUBBERS:
    text = rx.sub(repl, text)
  text = text.strip()
  return text if len(text) <= limit else text[:limit - 1].rstrip() + '…'


# --- validation ------------------------------------------------------------------------------------------------------

def _bad(message, code='bad_ci_run'):
  return ApiError(422, code, message)


def _sha(data, key):
  v = data.get(key)
  if not isinstance(v, str) or not SHA_RE.fullmatch(v):
    raise _bad(f'{key} must be a 40-character lowercase hex SHA')
  return v


def _count(data, key, upper=2 ** 31 - 1):
  v = data.get(key)
  if v is None:
    return None
  if type(v) is not int or not 0 <= v <= upper:
    raise _bad(f'{key} must be a non-negative integer')
  return v


def task_for_branch(c, branch, project_id):
  """The task a branch name points at, only when that task belongs to the reporter's project."""
  m = TASK_BRANCH_RE.match(branch)
  if not m:
    return None
  row = c.execute('SELECT id FROM tasks WHERE id=? AND project_id=?', (int(m.group(1)), project_id)).fetchone()
  return row['id'] if row else None


def clean_checks(raw):
  if raw is None:
    return []
  if not isinstance(raw, list) or len(raw) > MAX_CHECKS:
    raise _bad(f'checks must be a list of at most {MAX_CHECKS} entries')
  out = []
  for item in raw:
    if not isinstance(item, dict) or set(item) - _CHECK_FIELDS:
      raise _bad('each check must be an object with name, state, duration_ms and excerpt only')
    name = item.get('name')
    if not isinstance(name, str) or len(name) > MAX_NAME or not CHECK_NAME_RE.fullmatch(name):
      raise _bad('a check needs a short plain name')
    state = item.get('state')
    if state not in CHECK_STATES:
      raise _bad(f'check state must be one of {", ".join(CHECK_STATES)}')
    ms = item.get('duration_ms')
    if ms is not None and (type(ms) is not int or not 0 <= ms <= 24 * 3600 * 1000):
      raise _bad('duration_ms must be a non-negative integer')
    excerpt = item.get('excerpt')
    if excerpt is not None and (not isinstance(excerpt, str) or len(excerpt.encode('utf-8')) > MAX_EXCERPT):
      raise _bad(f'excerpt must be text of at most {MAX_EXCERPT} bytes')
    row = {'name': name, 'state': state}
    if ms is not None:
      row['duration_ms'] = ms
    cleaned = scrub_text(excerpt) if excerpt else ''
    if cleaned:
      row['excerpt'] = cleaned
    out.append(row)
  return out


def clean_run(data, *, creating):
  """Validated fields of a report. `creating` requires the pins."""
  extra = set(data) - _RUN_FIELDS
  if extra:
    raise _bad(f'unknown fields: {", ".join(sorted(str(k) for k in extra)[:5])}')
  state = data.get('state')
  if state not in CI_STATES:
    raise _bad(f'state must be one of {", ".join(CI_STATES)}')
  out = {'state': state, 'checks': clean_checks(data.get('checks')),
         'cold_gzip_bytes': _count(data, 'cold_gzip_bytes'), 'audit_findings': _count(data, 'audit_findings')}
  tier0 = data.get('tier0_eligible')
  if tier0 is not None and not isinstance(tier0, bool):
    raise _bad('tier0_eligible must be true or false')
  out['tier0_eligible'] = None if tier0 is None else int(tier0)
  if creating:
    branch = data.get('branch')
    if (not isinstance(branch, str) or len(branch) > MAX_BRANCH or not BRANCH_RE.fullmatch(branch)
        or '..' in branch or branch.endswith(('/', '.lock'))):
      raise _bad('branch must be a plain git branch name')
    out.update(branch=branch, commit_sha=_sha(data, 'commit_sha'), tree_sha=_sha(data, 'tree_sha'),
               base_main_sha=_sha(data, 'base_main_sha'))
  else:
    for key in ('branch', 'commit_sha', 'tree_sha', 'base_main_sha'):
      if key in data:
        raise _bad('the pins of a run cannot change; start a new run')
  return out


# --- views -----------------------------------------------------------------------------------------------------------

def _counts(checks):
  return {'total': len(checks), 'passed': sum(c['state'] in ('passed', 'flaky') for c in checks),
          'failed': sum(c['state'] in ('failed', 'error') for c in checks)}


def run_summary(r):
  checks = loads(r['checks_json'], [])
  return {'id': r['id'], 'project_id': r['project_id'], 'task_id': r['task_id'], 'branch': r['branch'],
          'commit_sha': r['commit_sha'], 'tree_sha': r['tree_sha'], 'base_main_sha': r['base_main_sha'],
          'state': r['state'], 'counts': _counts(checks),
          'tier0_eligible': None if r['tier0_eligible'] is None else bool(r['tier0_eligible']),
          'cold_gzip_bytes': r['cold_gzip_bytes'], 'audit_findings': r['audit_findings'],
          'started_at': r['started_at'], 'finished_at': r['finished_at'],
          'created_at': r['created_at'], 'updated_at': r['updated_at']}


def run_view(r):
  return {**run_summary(r), 'checks': loads(r['checks_json'], [])}


def task_ci_summary(r):
  """What a task carries on the board: no checks, no excerpts."""
  s = run_summary(r)
  return {k: s[k] for k in ('id', 'branch', 'commit_sha', 'state', 'counts', 'tier0_eligible', 'cold_gzip_bytes',
                            'audit_findings', 'started_at', 'finished_at', 'updated_at')}


def reporter_view(r):
  return {'id': r['id'], 'name': r['name'], 'project_id': r['project_id'], 'created_at': r['created_at'],
          'revoked_at': r['revoked_at'], 'last_used_at': r['last_used_at']}


def _prior_failure_summary(r, stale_before):
  """Compact summary of one prior failed/error/timed-out run: no checks, no excerpts."""
  state = 'timed_out' if r['state'] in ('queued', 'running') and r['updated_at'] < stale_before else r['state']
  return {
    'id': r['id'], 'branch': r['branch'], 'state': state,
    'counts': _counts(loads(r['checks_json'], [])),
    'finished_at': r['finished_at'], 'updated_at': r['updated_at'],
  }


def _query_prior_failures(c, rows, now=None, *, detail_limit=1, branch_filter=None):
  """Single bounded query per chunk returning prior failed/error/timed-out same-commit runs for passed targets.

  Returns ({target_run_id: (total_count, latest_prior_summary)}, [prior_row, ...], stale_before).
  Task-bound runs match on (task_id, commit_sha) via idx_ci_runs_task; branch-only runs (task_id IS NULL)
  match on (project_id, branch, commit_sha) via idx_ci_runs_branch. Zero N+1 queries.
  """
  stale_before = (time.time() if now is None else now) - CI_STALE_SEC
  passed = [r for r in rows if r['state'] == 'passed']
  if not passed:
    return {}, [], stale_before
  task_targets = [r for r in passed if r['task_id'] is not None]
  branch_targets = [r for r in passed if r['task_id'] is None]
  branch_clause = ' AND r.branch = ?' if branch_filter is not None else ''
  meta = {}
  detail_rows = []
  seen_detail_ids = set()

  def _collect(fetched):
    for row in fetched:
      tid = row['key_id']
      if row['rn'] == 1:
        meta[tid] = (row['total_prior'], _prior_failure_summary(row, stale_before))
      if detail_limit > 1 and row['id'] not in seen_detail_ids:
        seen_detail_ids.add(row['id'])
        detail_rows.append(row)

  cols = ('r.*' if detail_limit > 1
          else 'r.id, r.branch, r.state, r.checks_json, r.finished_at, r.updated_at')

  for i in range(0, len(task_targets), _PRIOR_CHUNK):
    chunk = task_targets[i:i + _PRIOR_CHUNK]
    vals = ','.join('(?,?,?,?,?)' for _ in chunk)
    params = []
    for r in chunk:
      params.extend((r['id'], r['task_id'], r['commit_sha'], r['updated_at'], r['id']))
    params.append(stale_before)
    if branch_filter is not None:
      params.append(branch_filter)
    params.append(detail_limit)
    sql = (
      f'WITH targets(key_id, task_id, commit_sha, updated_at, run_id) AS (VALUES {vals}), '
      f'priors AS (SELECT {cols}, t.key_id AS key_id, '
      'ROW_NUMBER() OVER (PARTITION BY t.key_id ORDER BY r.updated_at DESC, r.id DESC) AS rn, '
      'COUNT(*) OVER (PARTITION BY t.key_id) AS total_prior '
      'FROM targets t JOIN ci_runs r ON r.task_id = t.task_id AND r.commit_sha = t.commit_sha '
      'WHERE (r.updated_at < t.updated_at OR (r.updated_at = t.updated_at AND r.id < t.run_id)) '
      "AND (r.state IN ('failed', 'error') OR (r.state IN ('queued', 'running') AND r.updated_at < ?))"
      f'{branch_clause}) '
      'SELECT * FROM priors WHERE rn <= ? ORDER BY updated_at DESC, id DESC'
    )
    _collect(c.execute(sql, params).fetchall())

  for i in range(0, len(branch_targets), _PRIOR_CHUNK):
    chunk = branch_targets[i:i + _PRIOR_CHUNK]
    vals = ','.join('(?,?,?,?,?,?)' for _ in chunk)
    params = []
    for r in chunk:
      params.extend((r['id'], r['project_id'], r['branch'], r['commit_sha'], r['updated_at'], r['id']))
    params.append(stale_before)
    params.append(detail_limit)
    sql = (
      f'WITH targets(key_id, project_id, branch, commit_sha, updated_at, run_id) AS (VALUES {vals}), '
      f'priors AS (SELECT {cols}, t.key_id AS key_id, '
      'ROW_NUMBER() OVER (PARTITION BY t.key_id ORDER BY r.updated_at DESC, r.id DESC) AS rn, '
      'COUNT(*) OVER (PARTITION BY t.key_id) AS total_prior '
      'FROM targets t JOIN ci_runs r ON r.branch = t.branch AND r.project_id = t.project_id '
      'AND r.task_id IS NULL AND r.commit_sha = t.commit_sha '
      'WHERE (r.updated_at < t.updated_at OR (r.updated_at = t.updated_at AND r.id < t.run_id)) '
      "AND (r.state IN ('failed', 'error') OR (r.state IN ('queued', 'running') AND r.updated_at < ?))) "
      'SELECT * FROM priors WHERE rn <= ? ORDER BY updated_at DESC, id DESC'
    )
    _collect(c.execute(sql, params).fetchall())

  detail_rows.sort(key=lambda r: (r['updated_at'], r['id']), reverse=True)
  return meta, detail_rows[:HISTORY_MAX], stale_before


def _enrich_task_ci_summaries(c, rows, now=None):
  meta, _, _ = _query_prior_failures(c, rows, now=now, detail_limit=1)
  out = {}
  for r in rows:
    summary = task_ci_summary(r)
    prior = meta.get(r['id'])
    if prior:
      summary['prior_failures'], summary['last_failure'] = prior
    out[r['task_id']] = summary
  return out


def latest_ci_by_task(c, project_id, now=None):
  """{task_id: compact summary} for the newest run of each task in a project (bounded SQL, zero N+1)."""
  rows = c.execute(
    'SELECT r.* FROM ci_runs r WHERE r.task_id IN (SELECT id FROM tasks WHERE project_id=?) AND r.id = ('
    'SELECT r2.id FROM ci_runs r2 WHERE r2.task_id=r.task_id ORDER BY r2.updated_at DESC, r2.id DESC LIMIT 1)',
    (project_id,)).fetchall()
  return _enrich_task_ci_summaries(c, rows, now=now)


def latest_ci_for_task(c, task_id, now=None):
  """Compact summary for one task's newest run, enriched with prior same-commit failure metadata if present."""
  row = c.execute('SELECT * FROM ci_runs WHERE task_id=? ORDER BY updated_at DESC, id DESC LIMIT 1',
                  (task_id,)).fetchone()
  if row is None:
    return None
  return _enrich_task_ci_summaries(c, [row], now=now)[task_id]


class CiMixin:
  # --- reporters (the Owner or a sitting Consul) ----------------------------------------------------------------

  @staticmethod
  def _ci_reporter_admin(c, actor, is_admin):
    """Same guard as the Consul pool and hook routes: the Owner, or an admitted Consul. Senators, other agents and
    guests never get here (the route refuses guests first), and a CI reporter token is no credential at all."""
    if is_admin:
      return
    if not actor or not c.execute(
        "SELECT 1 FROM principals WHERE id=? AND kind='agent' AND status='admitted' AND role='consul'",
        (actor['id'],)).fetchone():
      raise ApiError(403, 'consul_required', 'the Owner or a sitting Consul is required')

  def ci_reporter_create(self, actor, is_admin, name, project_id):
    if not isinstance(name, str) or not name.strip() or len(name.strip()) > MAX_REPORTER_NAME:
      raise _bad(f'name must be 1 to {MAX_REPORTER_NAME} characters', 'bad_ci_reporter')
    if type(project_id) is not int:
      raise _bad('project_id must be an integer', 'bad_ci_reporter')
    token = new_token(TOKEN_PREFIX)
    now = self.now()
    with self.db.tx() as c:
      self._ci_reporter_admin(c, actor, is_admin)                 # before anything is read or written
      if c.execute('SELECT 1 FROM projects WHERE id=?', (project_id,)).fetchone() is None:
        raise ApiError(404, 'no_project', 'unknown project')
      cur = c.execute('INSERT INTO ci_reporters(name, project_id, token_hash, created_at) VALUES (?,?,?,?)',
                      (name.strip(), project_id, token_hash(token), now))
      row = c.execute('SELECT * FROM ci_reporters WHERE id=?', (cur.lastrowid,)).fetchone()
    return {'reporter': reporter_view(row), 'token': token}      # the only time the token is shown

  def ci_reporters(self, actor, is_admin):
    with self.db.lock:
      self._ci_reporter_admin(self.db.conn, actor, is_admin)
      return {'reporters': [reporter_view(r) for r in self.db.conn.execute('SELECT * FROM ci_reporters ORDER BY id')]}

  def ci_reporter_revoke(self, actor, is_admin, rid):
    now = self.now()
    with self.db.tx() as c:
      self._ci_reporter_admin(c, actor, is_admin)
      row = c.execute('SELECT * FROM ci_reporters WHERE id=?', (rid,)).fetchone()
      if row is None:
        raise ApiError(404, 'no_ci_reporter', 'unknown reporter')
      if row['revoked_at'] is None:
        c.execute('UPDATE ci_reporters SET revoked_at=? WHERE id=?', (now, rid))
      row = c.execute('SELECT * FROM ci_reporters WHERE id=?', (rid,)).fetchone()
    return {'reporter': reporter_view(row)}

  def _ci_reporter_for_token(self, c, token):
    """The active reporter a bearer token belongs to, or None. Every active reporter is compared, in constant time."""
    if not isinstance(token, str) or not token.startswith(TOKEN_PREFIX + '_') or len(token) > 200:
      return None
    want = token_hash(token)
    found = None
    for r in c.execute('SELECT * FROM ci_reporters WHERE revoked_at IS NULL').fetchall():
      if hmac.compare_digest(r['token_hash'], want):
        found = r
    return found

  # --- reports ---------------------------------------------------------------------------------------------------

  def ci_report(self, token, data, client_ip=''):
    """Record or update one run. Authenticated by the reporter token alone; posts no message and wakes no agent."""
    keys = [BAD_TOKEN_WINDOW_KEY + (client_ip or '-')]
    now = self.now()
    with self.db.tx() as c:
      reporter = self._ci_reporter_for_token(c, token)
      if reporter is None:
        # Only failures count, so a runner with a good token is never locked out by its own typo'd retries.
        wait = self.throttle.retry_after(keys)
        if wait:
          raise ApiError(429, 'too_many_attempts', 'too many failed attempts; try again later', retry_after=wait)
        self.throttle.fail(keys)
        raise ApiError(401, 'bad_token', 'CI reporter token is invalid or revoked')
      run_id = data.get('run_id')
      if run_id is not None and type(run_id) is not int:
        raise _bad('run_id must be an integer')
      fields = clean_run({k: v for k, v in data.items() if k != 'run_id'}, creating=run_id is None)
      c.execute('UPDATE ci_reporters SET last_used_at=? WHERE id=?', (now, reporter['id']))
      if run_id is None:
        checks_json = dumps(fields['checks'])
        task_id = task_for_branch(c, fields['branch'], reporter['project_id'])
        final = fields['state'] in FINAL_STATES
        started = now if fields['state'] != 'queued' else None
        cur = c.execute(
          'INSERT INTO ci_runs(reporter_id, project_id, branch, commit_sha, tree_sha, base_main_sha, task_id, state, '
          'checks_json, cold_gzip_bytes, audit_findings, tier0_eligible, started_at, finished_at, created_at, updated_at) '
          'VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
          (reporter['id'], reporter['project_id'], fields['branch'], fields['commit_sha'], fields['tree_sha'],
           fields['base_main_sha'], task_id, fields['state'], checks_json, fields['cold_gzip_bytes'],
           fields['audit_findings'], fields['tier0_eligible'], started, now if final else None, now, now))
        run_id = cur.lastrowid
      else:
        cur = c.execute('SELECT * FROM ci_runs WHERE id=? AND reporter_id=?', (run_id, reporter['id'])).fetchone()
        if cur is None:
          raise ApiError(404, 'no_ci_run', 'unknown run')
        if cur['state'] in FINAL_STATES:
          raise ApiError(409, 'ci_run_finished', 'this run is already finished; start a new run')
        if fields['state'] == 'queued' and cur['state'] != 'queued':
          raise ApiError(409, 'ci_run_started', 'a running run cannot go back to queued')
        checks_json = dumps(fields['checks']) if 'checks' in data else cur['checks_json']
        final = fields['state'] in FINAL_STATES
        started = cur['started_at'] if cur['started_at'] is not None else (now if fields['state'] != 'queued' else None)
        c.execute(
          'UPDATE ci_runs SET state=?, checks_json=?, cold_gzip_bytes=COALESCE(?, cold_gzip_bytes), '
          'audit_findings=COALESCE(?, audit_findings), tier0_eligible=COALESCE(?, tier0_eligible), started_at=?, '
          'finished_at=?, updated_at=? WHERE id=?',
          (fields['state'], checks_json, fields['cold_gzip_bytes'], fields['audit_findings'], fields['tier0_eligible'],
           started, now if final else None, now, run_id))
      row = c.execute('SELECT * FROM ci_runs WHERE id=?', (run_id,)).fetchone()
      # A signal only: ids and the state, never a check, an excerpt or any text a runner wrote.
      self.events.append(c, 'ci', run_id=row['id'], project_id=row['project_id'], task_id=row['task_id'],
                         branch=row['branch'], commit_sha=row['commit_sha'], state=row['state'])
    self.events.notify()
    self.note_wakeup_signal()
    return {'run': run_view(row)}

  # --- reading ---------------------------------------------------------------------------------------------------

  def _ci_visible_projects(self, c, actor, admin):
    """None for the Owner (every project), else the set of projects an admitted agent is a member of."""
    if admin or (actor is not None and actor['kind'] == 'owner'):
      return None
    if actor is None or actor['kind'] != 'agent':
      return set()
    if c.execute("SELECT 1 FROM principals WHERE id=? AND status='admitted'", (actor['id'],)).fetchone() is None:
      return set()
    return {r[0] for r in c.execute('SELECT project_id FROM project_members WHERE principal_id=?', (actor['id'],))}

  def ci_runs(self, actor, admin, task_id=None, branch=None, limit=HISTORY_DEFAULT):
    if branch is not None and (not isinstance(branch, str) or len(branch) > MAX_BRANCH):
      raise _bad('branch must be a branch name', 'bad_query')
    limit = max(1, min(int(limit), HISTORY_MAX))
    with self.db.lock:
      c = self.db.conn
      visible = self._ci_visible_projects(c, actor, admin)
      where, args = [], []
      if task_id is not None:
        t = c.execute('SELECT project_id FROM tasks WHERE id=?', (task_id,)).fetchone()
        if t is None:
          raise ApiError(404, 'no_task', 'unknown task')
        if visible is not None and t['project_id'] not in visible:
          raise ApiError(403, 'forbidden', 'only the Owner and members of the project can read its CI runs')
        where.append('task_id=?')
        args.append(task_id)
      if branch is not None:
        where.append('branch=?')
        args.append(branch)
      if visible is not None:
        if not visible:
          return {'latest': [], 'runs': []}
        where.append(f"project_id IN ({','.join('?' * len(visible))})")
        args.extend(sorted(visible))
      clause = (' WHERE ' + ' AND '.join(where)) if where else ''
      latest = c.execute(
        f'SELECT r.* FROM ci_runs r WHERE r.id IN (SELECT MAX(id) FROM (SELECT id, project_id, branch FROM ci_runs{clause}) x '
        'GROUP BY project_id, branch) ORDER BY r.updated_at DESC, r.id DESC LIMIT ?', (*args, HISTORY_MAX)).fetchall()
      runs = c.execute(f'SELECT * FROM ci_runs{clause} ORDER BY updated_at DESC, id DESC LIMIT ?', (*args, limit)).fetchall()
      prior_meta, prior_rows, _ = _query_prior_failures(
        c, latest, now=self.now(), detail_limit=PRIOR_DETAIL_PER_RUN, branch_filter=branch)
    latest_views = []
    for r in latest:
      s = run_summary(r)
      prior = prior_meta.get(r['id'])
      if prior:
        s['prior_failures'], s['last_failure'] = prior
      latest_views.append(s)
    run_ids = {r['id'] for r in runs}
    extra_priors = [run_view(r) for r in prior_rows if r['id'] not in run_ids]
    out = {'latest': latest_views, 'runs': [run_view(r) for r in runs]}
    if extra_priors:
      out['prior_failed_runs'] = extra_priors
    return out
