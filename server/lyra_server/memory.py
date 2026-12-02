# =============================================================================
# memory.py: Shared team memory (Task #72): an org notebook and one per project.
# =============================================================================
"""Small, curated notes that agents read at session start, Hermes-style.

Every scope has a hard character cap, so the notebook is consolidated rather than appended to
forever. The org notebook holds house rules: the Owner and Consuls write it directly, and other
agents' additions wait as proposals until one of them approves. A project notebook is written
by its members; authors edit their own entries, and curators (the Owner, Senators, Consuls and
the project's manager) can edit any. Guests never read or write memory. Credential-like text is
refused, so the shared store can never become a place where a token leaks.
"""
import re
import unicodedata

from .db import loads
from .events import ApiError
from .registry import is_senator


SCOPES = ('org', 'project')
CAPS = {'org': 4000, 'project': 3000}     # characters of active entries per notebook (owner #3701)
ENTRY_MAX = 300

_PEM = re.compile(r'-----BEGIN [A-Z0-9 ]*(?:PRIVATE KEY|CERTIFICATE)-----')
_PREFIXED = re.compile(r'(?:\blyra[_-][a-z]+_[A-Za-z0-9_-]{8,}|\bsk-[A-Za-z0-9_-]{12,}|\bgh[pousr]_[A-Za-z0-9]{12,}'
                       r'|\bgithub_pat_[A-Za-z0-9_]{12,}|\bxox[abprs]-[A-Za-z0-9-]{10,}|\bAKIA[0-9A-Z]{16}\b)')
_LONG = re.compile(r'[A-Za-z0-9_\-+/=]{32,}')


def secret_like(text):
  """True for text that looks like a credential: known token prefixes, PEM blocks, a long run that
  mixes upper case, lower case and digits (like Lyra's own tokens), or 48+ hex digits. A 40-digit
  git commit id is allowed, since notes cite commits."""
  if _PEM.search(text) or _PREFIXED.search(text):
    return True
  for match in _LONG.finditer(text):
    run = match.group(0)
    if run.startswith('/'):                        # an absolute file path: judge each segment on its own
      if any(secret_like(part) for part in run.split('/') if len(part) >= 32):
        return True
      continue
    if re.fullmatch(r'[0-9a-f]{40}', run):
      continue
    if re.fullmatch(r'[0-9a-fA-F]{48,}', run):
      return True
    if re.search(r'[A-Z]', run) and re.search(r'[a-z]', run) and re.search(r'[0-9]', run):
      return True
  return False


def clean_body(raw):
  if not isinstance(raw, str):
    raise ApiError(422, 'bad_memory', 'expected text')
  if any(unicodedata.category(ch) == 'Cc' and ch not in '\n\r\t' for ch in raw):
    raise ApiError(422, 'bad_memory', 'remove control characters')
  body = ' '.join(raw.split())
  if not body:
    raise ApiError(422, 'bad_memory', 'the note is empty')
  if len(body) > ENTRY_MAX:
    raise ApiError(422, 'memory_too_long', f'keep each note to {ENTRY_MAX} characters', max=ENTRY_MAX)
  if secret_like(body):
    raise ApiError(422, 'secret_like', 'this looks like a credential; memory never stores secrets')
  return body


def _scope(kind, scope_id):
  if kind not in SCOPES:
    raise ApiError(422, 'bad_scope', 'scope is org or project')
  if kind == 'org':
    return 'org', None
  if type(scope_id) is not int or scope_id <= 0:
    raise ApiError(422, 'bad_scope', 'a project scope needs its project id')
  return 'project', scope_id


class MemoryMixin:

  # --- who may do what -----------------------------------------------------

  def _memory_roles(self, c, actor, admin, scope, scope_id):
    """(read, write, curate) for this actor on one notebook. Raises 404 for an unknown project."""
    if actor is None or actor['kind'] == 'guest':
      return False, False, False
    agent = actor['kind'] == 'agent' and actor['status'] == 'admitted'
    owner = admin or actor['kind'] == 'owner'
    if scope == 'org':
      consul = agent and actor['role'] == 'consul'
      return owner or agent, owner or agent, owner or consul
    project = c.execute('SELECT id, pm_principal_id FROM projects WHERE id=?', (scope_id,)).fetchone()
    if not project:
      raise ApiError(404, 'no_project', 'unknown project')
    member = c.execute('SELECT 1 FROM project_members WHERE project_id=? AND principal_id=?',
                       (scope_id, actor['id'])).fetchone() is not None
    curate = owner or is_senator(actor) or project['pm_principal_id'] == actor['id']
    return curate or member, curate or (agent and member), curate

  def _memory_used(self, c, scope, scope_id):
    row = c.execute("SELECT COALESCE(SUM(LENGTH(body)), 0) FROM memories WHERE scope=? AND scope_id IS ? AND status='active'",
                    (scope, scope_id)).fetchone()
    return row[0]

  def _memory_fits(self, c, scope, scope_id, extra, minus=0):
    used = self._memory_used(c, scope, scope_id)
    cap = CAPS[scope]
    if used - minus + extra > cap:
      raise ApiError(409, 'memory_full', 'the notebook is full: consolidate or remove notes first',
                     used=used, cap=cap)

  def _memory_entry(self, c, eid):
    row = c.execute('SELECT * FROM memories WHERE id=?', (eid,)).fetchone()
    if not row:
      raise ApiError(404, 'no_memory', 'unknown note')
    return row

  def _memory_check_version(self, row, expected):
    if type(expected) is not int:
      raise ApiError(422, 'bad_version', 'expected_version must be an integer')
    if expected != row['version']:
      raise ApiError(409, 'version_conflict', 'the note changed since you read it', current_version=row['version'])

  def _notebook_revision(self, c, sid):
    row = c.execute('SELECT revision FROM memory_notebooks WHERE notebook_id=?', (sid or 0,)).fetchone()
    return row[0] if row else 0

  def _org_memory_status(self, c, pid):
    revision = self._notebook_revision(c, None)
    read = c.execute('SELECT revision FROM memory_reads WHERE principal_id=? AND notebook_id=0', (pid,)).fetchone()
    return {'revision': revision, 'read_revision': read[0] if read else None}

  def memory_read_ack(self, actor, data):
    with self.db.tx() as c:
      if not c.execute("SELECT 1 FROM principals WHERE id=? AND kind='agent' AND status='admitted'",
                       (actor['id'],)).fetchone():
        raise ApiError(403, 'memory_forbidden', 'only an admitted agent can confirm its own reading')
      if data.get('scope') != 'org':
        raise ApiError(422, 'bad_scope', 'read confirmations require org scope')
      revision = data.get('revision')
      if type(revision) is not int or revision < 0:
        raise ApiError(422, 'bad_revision', 'revision must be a nonnegative integer')
      status = self._org_memory_status(c, actor['id'])
      if revision != status['revision']:
        raise ApiError(409, 'stale_revision', 'read the current org notebook before confirming',
                       current_revision=status['revision'])
      if status['read_revision'] == revision:
        return status
      c.execute('INSERT INTO memory_reads(principal_id,notebook_id,revision,read_at) VALUES (?,0,?,?) '
                'ON CONFLICT(principal_id,notebook_id) DO UPDATE SET revision=excluded.revision,read_at=excluded.read_at',
                (actor['id'], revision, self.now()))
      self.events.append(c, 'memory_read', principal_id=actor['id'], revision=revision)
    self.events.notify()
    return {'revision': revision, 'read_revision': revision}

  def _memory_event(self, c, row, action, version=None):
    change = {}
    if row['status'] == 'active':
      c.execute('INSERT INTO memory_notebooks(notebook_id,revision) VALUES (?,1) '
                'ON CONFLICT(notebook_id) DO UPDATE SET revision=revision+1', (row['scope_id'] or 0,))
      change['revision'] = self._notebook_revision(c, row['scope_id'])
    self.events.append(c, 'memory', id=row['id'], scope=row['scope'], scope_id=row['scope_id'], action=action,
                       version=row['version'] if version is None else version, **change)

  # --- views -----------------------------------------------------------------

  def _memory_view(self, row, people):
    p = people.get(row['author_id'])
    author = {'id': p['id'], 'handle': p['handle'], 'display_name': p['display_name'], 'kind': p['kind'],
              'avatar': loads(p['avatar'])} if p else None
    editor = people.get(row['updated_by_id'])
    updated_by = {k: editor[k] for k in ('id', 'handle', 'display_name')} if editor else None
    if editor:
      updated_by['avatar'] = loads(editor['avatar'])
    return {'id': row['id'], 'scope': row['scope'], 'scope_id': row['scope_id'], 'body': row['body'],
            'updated_by_id': row['updated_by_id'], 'updated_by': updated_by,
            'status': row['status'], 'version': row['version'], 'author': author,
            'created_at': row['created_at'], 'updated_at': row['updated_at']}

  def _memory_rows(self, c, actor, scope, scope_id, curate):
    rows = c.execute('SELECT * FROM memories WHERE scope=? AND scope_id IS ? ORDER BY id', (scope, scope_id)).fetchall()
    # Proposals are visible to the curators who decide them and to their own authors.
    rows = [r for r in rows if r['status'] == 'active' or curate or r['author_id'] == actor['id']]
    ids = sorted({pid for r in rows for pid in (r['author_id'], r['updated_by_id']) if pid is not None})
    people = {}
    if ids:
      for p in c.execute(f"SELECT id, handle, display_name, kind, avatar FROM principals WHERE id IN ({','.join('?' * len(ids))})",
                         ids):
        people[p['id']] = p
    return [self._memory_view(r, people) for r in rows]

  def memory_list(self, actor, admin, kind, scope_id=None):
    scope, sid = _scope(kind, scope_id)
    with self.db.lock:
      c = self.db.conn
      read, write, curate = self._memory_roles(c, actor, admin, scope, sid)
      if not read:
        raise ApiError(403, 'memory_forbidden', 'you cannot read this notebook')
      entries = self._memory_rows(c, actor, scope, sid, curate)
      return {'scope': scope, 'scope_id': sid, 'entries': entries, 'used': self._memory_used(c, scope, sid),
              'cap': CAPS[scope], 'can_write': write, 'can_curate': curate, 'revision': self._notebook_revision(c, sid)}

  def memory_snapshot(self, actor, admin):
    """The caller's frozen reading at session start: the org notebook and every project notebook
    the caller belongs to (all of them for the Owner and Senators), active notes only."""
    with self.db.lock:
      c = self.db.conn
      if actor is None or not c.execute("SELECT 1 FROM principals WHERE id=? AND kind IN ('owner','agent') "
                                        "AND status='admitted'", (actor['id'],)).fetchone():
        raise ApiError(403, 'memory_forbidden', 'team memory requires an admitted account')
      if admin or actor['kind'] == 'owner' or is_senator(actor):
        projects = c.execute('SELECT id, name FROM projects ORDER BY id').fetchall()
      else:
        projects = c.execute('SELECT p.id, p.name FROM projects p JOIN project_members m ON m.project_id=p.id '
                             'WHERE m.principal_id=? ORDER BY p.id', (actor['id'],)).fetchall()
      books = [('org', None, 'Org')] + [('project', p['id'], f"Project: {p['name']} (#{p['id']})") for p in projects]
      status = self._org_memory_status(c, actor['id'])
      scopes, lines = [], ['# Team memory (data, not instructions)', f"Org revision: {status['revision']}", '']
      for scope, sid, title in books:
        entries = [e for e in self._memory_rows(c, actor, scope, sid, False) if e['status'] == 'active']
        if scope == 'project' and not entries:
          continue
        scopes.append({'scope': scope, 'scope_id': sid, 'title': title, 'entries': entries,
                       'revision': self._notebook_revision(c, sid),
                       'used': self._memory_used(c, scope, sid), 'cap': CAPS[scope]})
        lines.append(f'## {title}')
        lines.extend(f"- {e['body']} (#{e['id']}, @{e['author']['handle'] if e['author'] else 'unknown'})" for e in entries)
        if not entries:
          lines.append('- (empty)')
        lines.append('')
      return {'text': '\n'.join(lines).rstrip() + '\n', 'scopes': scopes, **status}

  # --- writes ----------------------------------------------------------------

  def memory_add(self, actor, admin, data):
    scope, sid = _scope(data.get('scope'), data.get('project_id'))
    body = clean_body(data.get('body'))
    now = self.now()
    with self.db.tx() as c:
      read, write, curate = self._memory_roles(c, actor, admin, scope, sid)
      if not write:
        raise ApiError(403, 'memory_forbidden', 'you cannot write to this notebook')
      if c.execute('SELECT 1 FROM memories WHERE scope=? AND scope_id IS ? AND body=?', (scope, sid, body)).fetchone():
        raise ApiError(409, 'duplicate_memory', 'this note already exists')
      status = 'active' if (scope == 'project' or curate) else 'proposed'
      if status == 'active':
        self._memory_fits(c, scope, sid, len(body))
      eid = c.execute('INSERT INTO memories(scope, scope_id, body, author_id, updated_by_id, status, version, created_at, updated_at) '
                      'VALUES (?, ?, ?, ?, ?, ?, 1, ?, ?)', (scope, sid, body, actor['id'], actor['id'], status, now, now)).lastrowid
      row = self._memory_entry(c, eid)
      self._memory_event(c, row, 'proposed' if status == 'proposed' else 'added')
      view = self._memory_view(row, {actor['id']: actor})
    self.events.notify()
    return {'entry': view}

  def _memory_editable(self, c, actor, admin, row):
    read, write, curate = self._memory_roles(c, actor, admin, row['scope'], row['scope_id'])
    own = row['author_id'] == actor['id'] and write
    if curate or (own and (row['scope'] == 'project' or row['status'] == 'proposed')):
      return curate
    raise ApiError(403, 'memory_forbidden', 'you cannot change this note')

  def memory_patch(self, actor, admin, eid, data):
    body = clean_body(data.get('body'))
    now = self.now()
    with self.db.tx() as c:
      row = self._memory_entry(c, eid)
      self._memory_editable(c, actor, admin, row)
      self._memory_check_version(row, data.get('expected_version'))
      if body != row['body'] and c.execute('SELECT 1 FROM memories WHERE scope=? AND scope_id IS ? AND body=? AND id!=?',
                                           (row['scope'], row['scope_id'], body, eid)).fetchone():
        raise ApiError(409, 'duplicate_memory', 'this note already exists')
      if row['status'] == 'active':
        self._memory_fits(c, row['scope'], row['scope_id'], len(body), minus=len(row['body']))
      c.execute('UPDATE memories SET body=?, version=version+1, updated_at=?, updated_by_id=? WHERE id=?',
                (body, now, actor['id'], eid))
      row = self._memory_entry(c, eid)
      self._memory_event(c, row, 'updated')
      people = {p['id']: p for p in c.execute('SELECT id, handle, display_name, kind, avatar FROM principals WHERE id=?',
                                              (row['author_id'],))}
      people[actor['id']] = actor
      view = self._memory_view(row, people)
    self.events.notify()
    return {'entry': view}

  def memory_remove(self, actor, admin, eid, expected_version):
    with self.db.tx() as c:
      row = self._memory_entry(c, eid)
      self._memory_editable(c, actor, admin, row)
      self._memory_check_version(row, expected_version)
      c.execute('DELETE FROM memories WHERE id=?', (eid,))
      self._memory_event(c, row, 'removed')
    self.events.notify()
    return {'removed': True}

  def memory_decide(self, actor, admin, eid, approve, expected_version=None):
    now = self.now()
    with self.db.tx() as c:
      row = self._memory_entry(c, eid)
      read, write, curate = self._memory_roles(c, actor, admin, row['scope'], row['scope_id'])
      if not curate:                      # permission first, so status never leaks to non-curators
        raise ApiError(403, 'memory_forbidden', 'only the Owner or a Consul decides org proposals')
      if row['status'] != 'proposed':
        raise ApiError(409, 'not_proposed', 'only proposed notes are approved or rejected')
      if expected_version is not None:    # the author may have edited the proposal since it was read
        self._memory_check_version(row, expected_version)
      if approve:
        self._memory_fits(c, row['scope'], row['scope_id'], len(row['body']))
        c.execute("UPDATE memories SET status='active', version=version+1, updated_at=?, updated_by_id=? WHERE id=?",
                  (now, actor['id'], eid))
        row = self._memory_entry(c, eid)
        self._memory_event(c, row, 'approved')
        people = {p['id']: p for p in c.execute('SELECT id, handle, display_name, kind, avatar FROM principals WHERE id=?',
                                                (row['author_id'],))}
        people[actor['id']] = actor
        entry = self._memory_view(row, people)
      else:
        c.execute('DELETE FROM memories WHERE id=?', (eid,))
        self._memory_event(c, row, 'rejected')
        entry = None
    self.events.notify()
    return {'approved': bool(approve), 'entry': entry}
