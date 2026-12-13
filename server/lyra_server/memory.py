# =============================================================================
# memory.py: Shared team memory (Task #72), consolidated SPQR/Senator layers &
# personal Agent Memory (Task #175, Task #184).
# =============================================================================
"""Curated notebooks that agents read at session start, Hermes-style.

Every scope has a hard character cap, so notebooks stay consolidated rather than growing forever.
The SPQR notebook (`scope='org'`) holds house rules; project notebooks hold per-project context;
Senator memory (`scope='charter', tier='senator'`) holds leadership guidelines; each agent also
has a capped personal notebook (`scope='agent'`) visible only to itself and the Owner. Guests
never read or write any scope. Credential-like text is refused on new writes.
"""
import json
import logging
import re
import sqlite3
import unicodedata

from .db import dumps, loads
from .events import ApiError
from .registry import LEGACY_ROLE_TIERS, RETIRED_ROLE_TIERS, ROLE_TIERS, is_senator


log = logging.getLogger(__name__)

SCOPES = ('org', 'project', 'charter', 'agent')
CAPS = {'org': 6000, 'project': 3000, 'charter': 4000, 'agent': 2500}
ENTRY_MAX = 300
MAX_KNOWN_ENTRIES = 16384

_PEM = re.compile(r'-----BEGIN [A-Z0-9 ]*(?:PRIVATE KEY|CERTIFICATE)-----')
_PREFIXED = re.compile(r'(?:\blyra[_-][a-z]+_[A-Za-z0-9_-]{8,}|\bsk-[A-Za-z0-9_-]{12,}|\bgh[pousr]_[A-Za-z0-9]{12,}'
                       r'|\bgithub_pat_[A-Za-z0-9_]{12,}|\bxox[abprs]-[A-Za-z0-9-]{10,}|\bAKIA[0-9A-Z]{16}\b)')
_LONG = re.compile(r'[A-Za-z0-9_\-+/=]{32,}')

_HEADING_RE = re.compile(r'^\s{0,3}#{1,6}\s+(.*)$')
_LIST_ITEM_RE = re.compile(r'^\s*(?:[-*+]|\d+[.)])\s+(.*)$')
_SENTENCE_SPLIT_RE = re.compile(r'[.!?;](?=\s|$)|[\u3002\uFF01\uFF1F]')


MAX_KNOWN_SKILLS = 2048


def _known_versions(data, field='known', limit=MAX_KNOWN_ENTRIES):
  if not isinstance(data, dict) or data.keys() - {'known', 'known_skills'}:
    raise ApiError(422, 'bad_memory_delta', 'expected optional known and known_skills maps')
  known = data.get(field, {})
  if not isinstance(known, dict) or len(known) > limit:
    raise ApiError(422, 'bad_known', f'{field} must be a map of at most {limit} entries')
  for key, version in known.items():
    if (not isinstance(key, str) or not re.fullmatch(r'[1-9][0-9]{0,18}', key) or int(key) >= 2**63
        or type(version) is not int or not 0 < version < 2**63):
      raise ApiError(422, 'bad_known', 'expected decimal entry IDs and positive integer versions')
  return known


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


def _split_over_max(text, max_len):
  out = []
  rest = text.strip()
  while len(rest) > max_len:
    window = rest[:max_len + 1]
    cut = None
    for match in _SENTENCE_SPLIT_RE.finditer(window):
      if 0 < match.end() <= max_len:
        cut = match.end()
    if cut is None:
      space = window.rfind(' ')
      if 0 < space <= max_len:
        cut = space
    if cut is None:
      cut = max_len
    piece = rest[:cut].strip()
    if piece:
      out.append(piece)
    rest = rest[cut:].strip()
  if rest:
    out.append(rest)
  return out


def split_charter_text(info, charter, max_len=ENTRY_MAX):
  """Losslessly split legacy `role_policies` info + charter Markdown into <= max_len entries."""
  raw_sections = []
  for part in (info, charter):
    if isinstance(part, str) and part.strip():
      raw_sections.append(part)
  if not raw_sections:
    return []

  blocks = []
  for section in raw_sections:
    normalized = section.replace('\r\n', '\n').replace('\r', '\n')
    cleaned_chars = [
      ' ' if unicodedata.category(ch) == 'Cc' and ch not in '\n\t' else ch
      for ch in normalized
    ]
    cur = []

    def flush():
      if cur:
        joined = ' '.join(' '.join(cur).split())
        if joined:
          blocks.append(joined)
        cur.clear()

    for line in ''.join(cleaned_chars).split('\n'):
      if not line.strip():
        flush()
        continue
      hm = _HEADING_RE.match(line)
      if hm:
        flush()
        heading_text = ' '.join(hm.group(1).split())
        if heading_text:
          blocks.append(heading_text)
        continue
      lm = _LIST_ITEM_RE.match(line)
      if lm:
        flush()
        item_text = lm.group(1).strip()
        if item_text:
          cur.append(item_text)
        continue
      cur.append(line.strip())
    flush()

  entries = []
  for block in blocks:
    if len(block) <= max_len:
      entries.append(block)
    else:
      entries.extend(_split_over_max(block, max_len))
  return entries


def _retired_tier_error(tier):
  if tier == 'member':
    return ApiError(
      410, 'tier_consolidated',
      'The member charter was consolidated into SPQR memory (scope=org).',
      tier='member', replacement={'scope': 'org'},
    )
  if tier == 'consul':
    return ApiError(
      410, 'tier_consolidated',
      'The consul charter was consolidated into Senator memory (scope=charter, tier=senator).',
      tier='consul', replacement={'scope': 'charter', 'tier': 'senator'},
    )
  return ApiError(
    410, 'tier_consolidated',
    'The owner charter tier has been removed.',
    tier='owner', replacement=None,
  )


def _scope(kind, scope_id=None, tier=None, agent_id=None):
  if kind not in SCOPES:
    raise ApiError(422, 'bad_scope', 'scope must be org, project, charter, or agent')
  if kind == 'org':
    if tier is not None or agent_id is not None or scope_id is not None:
      raise ApiError(422, 'bad_scope', 'tier, project id, and agent_id do not apply to org scope')
    return 'org', None, None
  if kind == 'project':
    if tier is not None or agent_id is not None:
      raise ApiError(422, 'bad_scope', 'tier and agent_id do not apply to project scope')
    if type(scope_id) is not int or scope_id <= 0:
      raise ApiError(422, 'bad_scope', 'a project scope needs its project id')
    return 'project', scope_id, None
  if kind == 'agent':
    if tier is not None:
      raise ApiError(422, 'bad_scope', 'tier does not apply to agent scope')
    if scope_id is not None and agent_id is not None and scope_id != agent_id:
      raise ApiError(422, 'bad_scope', 'conflicting agent_id and id parameters')
    target_id = agent_id if agent_id is not None else scope_id
    if target_id is not None and (type(target_id) is not int or target_id <= 0):
      raise ApiError(422, 'bad_scope', 'agent_id must be a positive integer')
    return 'agent', target_id, None
  if scope_id is not None or agent_id is not None:
    raise ApiError(422, 'bad_scope', 'charter scope does not take a project id or agent_id')
  if tier in RETIRED_ROLE_TIERS:
    raise _retired_tier_error(tier)
  if tier not in ROLE_TIERS:
    raise ApiError(422, 'bad_tier', 'tier must be senator')
  return 'charter', None, tier


class UnknownMemoryIdHigh(ValueError):
  """Bookkeeping is incomplete. The readable IDs still form a lower bound."""
  def __init__(self, observed=0):
    super().__init__('Memory citation history is incomplete')
    self.observed = observed


def damaged_citation_read(exc):
  name = getattr(exc, 'sqlite_errorname', '')
  detail = str(exc).lower()
  return (name.startswith(('SQLITE_CORRUPT', 'SQLITE_NOTADB'))
          or detail.startswith(('database disk image is malformed', 'file is not a database', 'malformed database schema'))
          or detail in ('no such table: events', 'no such table: memories', 'no such table: meta',
                        'no such table: sqlite_sequence'))


def memory_id_high(c, *, verify_events=False):
  """Highest issued citation, including evidence retained by pre-citation databases."""
  damaged = False

  def readable_rows(sql):
    nonlocal damaged
    try:
      yield from c.execute(sql)
    except sqlite3.DatabaseError as exc:
      if not verify_events or not damaged_citation_read(exc):
        raise                       # e.g. locking or filesystem I/O: never move the original
      damaged = True                # retain rows already read and continue with independent sources

  live = next(readable_rows('SELECT COALESCE(MAX(id), 0) FROM memories'), (0,))[0]
  saved = next(readable_rows("SELECT CAST(value AS BLOB) FROM meta WHERE key='memory_id_high'"), None)
  digits = (saved[0] or b'') if saved is not None else b''
  valid_saved = digits.isdigit() and len(digits.lstrip(b'0')) <= 19
  saved_high = int(digits.lstrip(b'0') or b'0') if valid_saved else 0
  valid_saved = valid_saved and saved_high < 2**63
  high = max(live, saved_high if valid_saved else 0)
  if valid_saved and not verify_events:
    return high                      # the live writer maintains this mark in the same transaction
  # On restore even a numeric mark can be stale. An incomplete event cannot certify the bound,
  # but must not conceal a higher ID in a later, readable event.
  damaged = damaged or (saved is not None and not valid_saved)
  for (payload,) in readable_rows("SELECT CAST(payload AS BLOB) FROM events WHERE type='memory'"):
    try:
      record = json.loads(payload) if payload else None
    except (UnicodeDecodeError, ValueError, RecursionError):
      record = None
    ident = record.get('id') if isinstance(record, dict) else None
    if type(ident) is int and 0 < ident < 2**63:
      high = max(high, ident)
      continue
    damaged = True
    # A noncanonical representation cannot certify the history, but can provide a lower bound.
    if isinstance(ident, str):
      digits = ident.lstrip('0')
      if len(digits) <= 19 and digits.isascii() and digits.isdecimal():
        ident = int(digits)
    elif type(ident) is float and ident.is_integer():
      ident = int(ident)
    if type(ident) is int and 0 < ident < 2**63:
      high = max(high, ident)
  if verify_events and (not valid_saved or saved_high < high):
    # A contradictory or absent mark can only be reconstructed from a complete event log.
    # AUTOINCREMENT retains the issued sequence even after a sweep removes every old event.
    seq = next(readable_rows("SELECT seq FROM sqlite_sequence WHERE name='events'"), (0,))[0]
    count, latest = next(readable_rows('SELECT COUNT(*), COALESCE(MAX(id),0) FROM events'), (0, 0))
    if type(seq) is not int or max(seq, latest) != count:
      damaged = True
  if damaged:
    raise UnknownMemoryIdHigh(high)
  return high


def preview_charter_migration(conn):
  """Read-only dry run showing how legacy `role_policies` split into charter entries."""
  migrated_row = conn.execute("SELECT value FROM meta WHERE key='charter_migrated'").fetchone()
  has_rp = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='role_policies'").fetchone()
  by_tier = {}
  if has_rp:
    for r in conn.execute('SELECT role, info, charter, updated_at, updated_by_principal_id FROM role_policies'):
      by_tier[r['role']] = r
  cap = CAPS['charter']
  tiers = []
  total_entries = 0
  total_warnings = 0
  for tier in LEGACY_ROLE_TIERS:
    rp = by_tier.get(tier)
    entries = split_charter_text(rp['info'], rp['charter']) if rp else []
    chars = sum(len(e) for e in entries)
    warnings = [idx for idx, body in enumerate(entries) if secret_like(body)]
    total_entries += len(entries)
    total_warnings += len(warnings)
    tiers.append({
      'tier': tier,
      'entry_count': len(entries),
      'chars': chars,
      'cap': cap,
      'over_cap': chars > cap,
      'secret_like_warnings': len(warnings),
      'entries': entries,
    })
  return {
    'already_migrated': migrated_row is not None,
    'migrated_meta': loads(migrated_row[0]) if migrated_row else None,
    'total_entries': total_entries,
    'secret_like_warnings': total_warnings,
    'tiers': tiers,
  }


def migrate_v24_charters(c):
  """Transactional v23 -> v24 migration: extend `memories` with `tier`, add `charter_revisions`,
  and losslessly backfill `role_policies` guarded by `meta.charter_migrated`."""
  c.execute("""CREATE TABLE IF NOT EXISTS charter_revisions (
    tier TEXT PRIMARY KEY CHECK (tier IN ('member','senator','consul','owner')),
    revision INTEGER NOT NULL DEFAULT 0 CHECK (revision >= 0)
  )""")
  c.execute("INSERT OR IGNORE INTO charter_revisions(tier, revision) VALUES "
            "('member', 0), ('senator', 0), ('consul', 0), ('owner', 0)")

  cols = {r[1] for r in c.execute('PRAGMA table_info(memories)')}
  tier_expr = 'tier' if 'tier' in cols else 'NULL'
  c.execute('DROP INDEX IF EXISTS ix_memories_scope')
  c.execute("""CREATE TABLE memories_v24 (
    id INTEGER PRIMARY KEY,
    scope TEXT NOT NULL CHECK (scope IN ('org','project','charter')),
    scope_id INTEGER,
    tier TEXT CHECK (tier IN ('member','senator','consul','owner')),
    body TEXT NOT NULL,
    author_id INTEGER NOT NULL REFERENCES principals(id),
    updated_by_id INTEGER REFERENCES principals(id),
    status TEXT NOT NULL CHECK (status IN ('active','proposed')),
    version INTEGER NOT NULL DEFAULT 1,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    CHECK (
      (scope = 'org' AND scope_id IS NULL AND tier IS NULL)
      OR (scope = 'project' AND scope_id IS NOT NULL AND tier IS NULL)
      OR (scope = 'charter' AND scope_id IS NULL AND tier IN ('member','senator','consul','owner'))
    )
  )""")
  c.execute(
    'INSERT INTO memories_v24(id, scope, scope_id, tier, body, author_id, updated_by_id, '
    'status, version, created_at, updated_at) '
    f'SELECT id, scope, scope_id, {tier_expr}, body, author_id, updated_by_id, '
    'status, version, created_at, updated_at FROM memories'
  )
  c.execute('DROP TABLE memories')
  c.execute('ALTER TABLE memories_v24 RENAME TO memories')
  c.execute('CREATE INDEX IF NOT EXISTS ix_memories_scope ON memories(scope, scope_id, tier, status, id)')

  if c.execute("SELECT 1 FROM meta WHERE key='charter_migrated'").fetchone():
    return
  has_rp = c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='role_policies'").fetchone()
  imported_tiers = {}
  total = 0
  if has_rp:
    rp_rows = {
      r['role']: r
      for r in c.execute('SELECT role, info, charter, updated_at, updated_by_principal_id FROM role_policies')
    }
    fallback_row = (
      c.execute("SELECT id FROM principals WHERE kind='owner' ORDER BY id LIMIT 1").fetchone()
      or c.execute('SELECT id FROM principals ORDER BY id LIMIT 1').fetchone()
    )
    fallback_id = fallback_row[0] if fallback_row else None
    high = memory_id_high(c)
    for tier in LEGACY_ROLE_TIERS:
      rp = rp_rows.get(tier)
      if not rp:
        continue
      entries = split_charter_text(rp['info'], rp['charter'])
      if not entries:
        continue
      author_id = None
      if rp['updated_by_principal_id'] is not None:
        exists = c.execute('SELECT id FROM principals WHERE id=?', (rp['updated_by_principal_id'],)).fetchone()
        if exists:
          author_id = exists[0]
      if author_id is None:
        author_id = fallback_id
      if author_id is None:
        log.warning('skipping charter backfill for tier=%s: no principals exist yet', tier)
        continue
      ts = rp['updated_at']
      for body in entries:
        if secret_like(body):
          log.warning('charter migration imported legacy secret-like text in tier=%s', tier)
        high += 1
        c.execute(
          'INSERT INTO memories(id, scope, scope_id, tier, body, author_id, updated_by_id, '
          'status, version, created_at, updated_at) '
          "VALUES (?, 'charter', NULL, ?, ?, ?, ?, 'active', 1, ?, ?)",
          (high, tier, body, author_id, author_id, ts, ts),
        )
      c.execute('UPDATE charter_revisions SET revision=MAX(revision, 1) WHERE tier=?', (tier,))
      imported_tiers[tier] = len(entries)
      total += len(entries)
    if total > 0:
      c.execute("INSERT OR REPLACE INTO meta(key,value) VALUES ('memory_id_high',?)", (str(high),))
  c.execute(
    "INSERT OR REPLACE INTO meta(key,value) VALUES ('charter_migrated', ?)",
    (dumps({'imported_count': total, 'tiers': imported_tiers}),),
  )


def _dedupe_consolidated(rows):
  """Group entries by exact body; prefer active over proposed, then lowest ID to preserve M<id>."""
  best_by_body = {}
  for row in sorted(rows, key=lambda r: (0 if r['status'] == 'active' else 1, r['id'])):
    if row['body'] not in best_by_body:
      best_by_body[row['body']] = row
  survivors = sorted(best_by_body.values(), key=lambda r: r['id'])
  return survivors, len(rows) - len(survivors)


def migrate_memory_consolidation_and_personal(c):
  """Transactional v27 -> v28 migration (Task #184):
  - Consolidate `charter:member` -> `org` (SPQR) and `charter:consul` -> `charter:senator`
    keeping exact entry IDs (`M<id>`) and monotonic `meta.memory_id_high`.
  - Archive any non-empty `charter:owner` rows to `meta.legacy_owner_charter_archive`.
  - Rebuild `memories` CHECK constraints for `scope='agent'` and `tier='senator'`, and
    rebuild `charter_revisions` for `'senator'` only.
  - Create `agent_memory_revisions` and `agent_diary` tables/indexes idempotently.
  """
  c.execute("""CREATE TABLE IF NOT EXISTS agent_memory_revisions (
    principal_id INTEGER PRIMARY KEY REFERENCES principals(id) ON DELETE CASCADE,
    revision INTEGER NOT NULL DEFAULT 0 CHECK (revision >= 0)
  )""")
  c.execute("""CREATE TABLE IF NOT EXISTS agent_diary (
    id INTEGER PRIMARY KEY,
    principal_id INTEGER NOT NULL REFERENCES principals(id) ON DELETE CASCADE,
    body TEXT NOT NULL,
    tags TEXT NOT NULL DEFAULT '[]',
    task_id INTEGER REFERENCES tasks(id) ON DELETE SET NULL,
    message_id INTEGER REFERENCES messages(id) ON DELETE SET NULL,
    version INTEGER NOT NULL DEFAULT 1,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
  )""")
  c.execute('CREATE INDEX IF NOT EXISTS ix_agent_diary_principal_created '
            'ON agent_diary(principal_id, created_at DESC, id DESC)')

  if c.execute("SELECT 1 FROM meta WHERE key='memory_layers_consolidated'").fetchone():
    return

  existing = [dict(r) for r in c.execute('SELECT * FROM memories ORDER BY id')]
  high = max(memory_id_high(c), max((r['id'] for r in existing), default=0))
  c.execute("INSERT OR REPLACE INTO meta(key,value) VALUES ('memory_id_high',?)", (str(high),))

  owner_rows = [r for r in existing if r['scope'] == 'charter' and r['tier'] == 'owner']
  if owner_rows:
    archive = [
      {
        'id': r['id'], 'body': r['body'], 'author_id': r['author_id'],
        'updated_by_id': r['updated_by_id'], 'status': r['status'],
        'version': r['version'], 'created_at': r['created_at'], 'updated_at': r['updated_at'],
      }
      for r in owner_rows
    ]
    c.execute("INSERT OR REPLACE INTO meta(key,value) VALUES ('legacy_owner_charter_archive', ?)",
              (dumps(archive),))

  org_candidates = [
    r for r in existing
    if r['scope'] == 'org' or (r['scope'] == 'charter' and r['tier'] == 'member')
  ]
  org_survivors, org_deduped = _dedupe_consolidated(org_candidates)
  moved_member = sum(1 for r in org_survivors if r['scope'] == 'charter' and r['tier'] == 'member')

  senator_candidates = [
    r for r in existing
    if r['scope'] == 'charter' and r['tier'] in ('senator', 'consul')
  ]
  senator_survivors, sen_deduped = _dedupe_consolidated(senator_candidates)
  moved_consul = sum(1 for r in senator_survivors if r['scope'] == 'charter' and r['tier'] == 'consul')

  other_rows = [r for r in existing if r['scope'] in ('project', 'agent')]

  c.execute('DROP INDEX IF EXISTS ix_memories_scope')
  c.execute("""CREATE TABLE memories_v28 (
    id INTEGER PRIMARY KEY,
    scope TEXT NOT NULL CHECK (scope IN ('org','project','charter','agent')),
    scope_id INTEGER,
    tier TEXT CHECK (tier IN ('senator')),
    body TEXT NOT NULL,
    author_id INTEGER NOT NULL REFERENCES principals(id),
    updated_by_id INTEGER REFERENCES principals(id),
    status TEXT NOT NULL CHECK (status IN ('active','proposed')),
    version INTEGER NOT NULL DEFAULT 1,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    CHECK (
      (scope = 'org' AND scope_id IS NULL AND tier IS NULL)
      OR (scope = 'project' AND scope_id IS NOT NULL AND tier IS NULL)
      OR (scope = 'charter' AND scope_id IS NULL AND tier = 'senator')
      OR (scope = 'agent' AND scope_id IS NOT NULL AND tier IS NULL AND status = 'active')
    )
  )""")

  final_rows = []
  for r in org_survivors:
    final_rows.append({**r, 'scope': 'org', 'scope_id': None, 'tier': None})
  for r in senator_survivors:
    final_rows.append({**r, 'scope': 'charter', 'scope_id': None, 'tier': 'senator'})
  final_rows.extend(other_rows)
  final_rows.sort(key=lambda r: r['id'])

  for r in final_rows:
    c.execute(
      'INSERT INTO memories_v28(id, scope, scope_id, tier, body, author_id, updated_by_id, '
      'status, version, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
      (r['id'], r['scope'], r['scope_id'], r['tier'], r['body'], r['author_id'], r['updated_by_id'],
       r['status'], r['version'], r['created_at'], r['updated_at']),
    )

  c.execute('DROP TABLE memories')
  c.execute('ALTER TABLE memories_v28 RENAME TO memories')
  c.execute('CREATE INDEX IF NOT EXISTS ix_memories_scope ON memories(scope, scope_id, tier, status, id)')

  if moved_member > 0:
    c.execute('INSERT INTO memory_notebooks(notebook_id, revision) VALUES (0, 1) '
              'ON CONFLICT(notebook_id) DO UPDATE SET revision=revision+1')

  rev_rows = {
    r['tier']: r['revision']
    for r in c.execute('SELECT tier, revision FROM charter_revisions').fetchall()
  } if c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='charter_revisions'").fetchone() else {}
  sen_rev = max(rev_rows.get('senator', 0), rev_rows.get('consul', 0) if moved_consul > 0 else 0)
  if moved_consul > 0:
    sen_rev += 1

  c.execute('DROP TABLE IF EXISTS charter_revisions')
  c.execute("""CREATE TABLE charter_revisions (
    tier TEXT PRIMARY KEY CHECK (tier IN ('senator')),
    revision INTEGER NOT NULL DEFAULT 0 CHECK (revision >= 0)
  )""")
  c.execute('INSERT INTO charter_revisions(tier, revision) VALUES (?, ?)', ('senator', sen_rev))

  c.execute(
    "INSERT OR REPLACE INTO meta(key,value) VALUES ('memory_layers_consolidated', ?)",
    (dumps({
      'moved_member_to_org': moved_member,
      'moved_consul_to_senator': moved_consul,
      'archived_owner': len(owner_rows),
      'deduped': org_deduped + sen_deduped,
    }),),
  )


class MemoryMixin:

  # --- who may do what -----------------------------------------------------

  @staticmethod
  def _ensure_not_guest(actor):
    if actor is None or dict(actor).get('kind') == 'guest':
      raise ApiError(403, 'memory_forbidden', 'memory is unavailable to guests')

  @staticmethod
  def _resolve_agent_scope(c, actor, admin, target_id):
    if actor is None:
      raise ApiError(403, 'memory_forbidden', 'you cannot access agent memory')
    who = c.execute('SELECT id, kind, status, role FROM principals WHERE id=?', (actor['id'],)).fetchone()
    if not who or who['kind'] == 'guest' or who['status'] != 'admitted':
      raise ApiError(403, 'memory_forbidden', 'you cannot access agent memory')
    if admin or who['kind'] == 'owner':
      if type(target_id) is not int or target_id <= 0:
        raise ApiError(422, 'bad_scope', 'agent_id is required when inspecting agent memory')
      target = c.execute("SELECT id FROM principals WHERE id=? AND kind='agent'", (target_id,)).fetchone()
      if not target:
        raise ApiError(404, 'no_principal', 'unknown agent')
      return target_id
    if who['kind'] != 'agent':
      raise ApiError(403, 'memory_forbidden', 'you cannot access agent memory')
    if target_id is not None and target_id != who['id']:
      raise ApiError(403, 'memory_forbidden', 'agents may only access their own agent memory')
    return who['id']

  def _memory_roles(self, c, actor, admin, scope, scope_id, tier=None, *, allow_read_all=True):
    """(read, write, curate) for this actor on one notebook. Raises 404 for an unknown project."""
    if actor is None:
      return False, False, False
    # Re-read status and role inside the current transaction so mid-flight revocations/demotions take effect immediately.
    who = c.execute('SELECT id, kind, status, role FROM principals WHERE id=?', (actor['id'],)).fetchone()
    if not who or who['kind'] == 'guest' or who['status'] != 'admitted':
      return False, False, False
    owner = bool(admin or who['kind'] == 'owner')
    agent = who['kind'] == 'agent'
    senator = agent and who['role'] in ('senator', 'consul')
    consul = agent and who['role'] == 'consul'
    if scope == 'org':
      return owner or agent, owner or agent, owner or consul
    if scope == 'charter':
      if tier == 'senator':
        return owner or senator, owner or senator, owner or senator
      return False, False, False
    if scope == 'agent':
      # Strictly Self + Owner ONLY: Consuls, Senators, peer agents, and Guests have zero access.
      if owner:
        if c.execute("SELECT 1 FROM principals WHERE id=? AND kind='agent'", (scope_id,)).fetchone() is None:
          raise ApiError(404, 'no_principal', 'unknown agent')
        return True, True, True
      if agent and who['id'] == scope_id:
        return True, True, True
      return False, False, False
    project = c.execute('SELECT id, pm_principal_id FROM projects WHERE id=?', (scope_id,)).fetchone()
    if not project:
      raise ApiError(404, 'no_project', 'unknown project')
    member = c.execute('SELECT 1 FROM project_members WHERE project_id=? AND principal_id=?',
                       (scope_id, who['id'])).fetchone() is not None
    if not allow_read_all and not owner and not member:
      return False, False, False
    curate = owner or senator or project['pm_principal_id'] == who['id']
    return curate or member, curate or (agent and member), curate

  def _memory_used(self, c, scope, scope_id, tier=None):
    row = c.execute(
      "SELECT COALESCE(SUM(LENGTH(body)), 0) FROM memories "
      "WHERE scope=? AND scope_id IS ? AND tier IS ? AND status='active'",
      (scope, scope_id, tier),
    ).fetchone()
    return row[0]

  def _memory_fits(self, c, scope, scope_id, tier, extra, minus=0):
    used = self._memory_used(c, scope, scope_id, tier)
    cap = CAPS[scope]
    if used - minus + extra > cap:
      # Over-cap migrated tiers still permit edits that strictly shrink an existing active entry.
      if minus > 0 and extra < minus:
        return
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

  def _notebook_revision(self, c, sid, scope=None, tier=None):
    if scope == 'charter':
      row = c.execute('SELECT revision FROM charter_revisions WHERE tier=?', (tier,)).fetchone()
      return row[0] if row else 0
    if scope == 'agent':
      row = c.execute('SELECT revision FROM agent_memory_revisions WHERE principal_id=?', (sid,)).fetchone()
      return row[0] if row else 0
    row = c.execute('SELECT revision FROM memory_notebooks WHERE notebook_id=?', (sid or 0,)).fetchone()
    return row[0] if row else 0

  def _notebook_status(self, c, pid, notebook_id=0):
    row = c.execute(
      'SELECT n.revision, r.revision AS read_revision FROM memory_notebooks n '
      'LEFT JOIN memory_reads r ON r.notebook_id=n.notebook_id AND r.principal_id=? '
      'WHERE n.notebook_id=?', (pid, notebook_id)).fetchone()
    return dict(row) if row else {'revision': 0, 'read_revision': None}

  @staticmethod
  def _memory_reader(c, actor):
    who = None if actor is None else c.execute(
      "SELECT id, kind, status, role FROM principals WHERE id=? AND kind IN ('owner','agent') AND status='admitted'",
      (actor['id'],),
    ).fetchone()
    if not who:
      raise ApiError(403, 'memory_forbidden', 'team memory requires an admitted account')
    return who

  def _memory_sync(self, c, actor):
    """Only revision metadata on the check-in path, including as-yet empty member notebooks."""
    who = self._memory_reader(c, actor)
    pid = who['id']
    projects = c.execute(
      'SELECT p.id, COALESCE(n.revision, 0) AS revision, r.revision AS read_revision '
      'FROM projects p LEFT JOIN memory_notebooks n ON n.notebook_id=p.id '
      'LEFT JOIN memory_reads r ON r.notebook_id=p.id AND r.principal_id=? '
      'WHERE ? OR p.id IN (SELECT project_id FROM project_members WHERE principal_id=?) ORDER BY p.id',
      (pid, who['kind'] == 'owner', pid))
    sync = {'org': self._notebook_status(c, pid),
            'projects': {str(p['id']): {'revision': p['revision'], 'read_revision': p['read_revision']}
                         for p in projects}}
    if who['kind'] == 'owner' or is_senator(who):
      sync['charter'] = {'revision': self._notebook_revision(c, None, scope='charter', tier='senator')}
    if who['kind'] == 'agent':
      sync['agent'] = {'revision': self._notebook_revision(c, pid, scope='agent')}
    return sync

  def memory_read_ack(self, actor, data):
    with self.db.tx() as c:
      if not c.execute("SELECT 1 FROM principals WHERE id=? AND kind='agent' AND status='admitted'",
                       (actor['id'],)).fetchone():
        raise ApiError(403, 'memory_forbidden', 'only an admitted agent can confirm its own reading')
      scope = data.get('scope')
      if scope == 'project':
        notebook_id = data.get('project_id')
        if type(notebook_id) is not int or not 0 < notebook_id < 2**63:
          raise ApiError(422, 'bad_scope', 'project scope requires a positive project_id')
        if not c.execute('SELECT 1 FROM project_members WHERE project_id=? AND principal_id=?',
                         (notebook_id, actor['id'])).fetchone():
          raise ApiError(403, 'memory_forbidden', 'project membership required')
      elif scope == 'org' and 'project_id' not in data:
        notebook_id = 0
      else:
        raise ApiError(422, 'bad_scope', 'confirm org or a project with its project_id')
      revision = data.get('revision')
      if type(revision) is not int or revision < 0:
        raise ApiError(422, 'bad_revision', 'revision must be a nonnegative integer')
      status = self._notebook_status(c, actor['id'], notebook_id)
      if revision != status['revision']:
        raise ApiError(409, 'stale_revision', f'read the current {scope} notebook before confirming',
                       current_revision=status['revision'])
      changed = status['read_revision'] != revision
      skill_changed = 'skill_revision' in data and self._ack_skills(
        c, actor['id'], scope, notebook_id, data['skill_revision'])
      if changed:
        if notebook_id:
          c.execute('INSERT OR IGNORE INTO memory_notebooks(notebook_id,revision) VALUES (?,0)', (notebook_id,))
        c.execute('INSERT INTO memory_reads(principal_id,notebook_id,revision,read_at) VALUES (?,?,?,?) '
                  'ON CONFLICT(principal_id,notebook_id) DO UPDATE SET revision=excluded.revision,read_at=excluded.read_at',
                  (actor['id'], notebook_id, revision, self.now()))
        if scope == 'org':  # Only the org receipt is public on the board.
          self.events.append(c, 'memory_read', principal_id=actor['id'], revision=revision)
    if skill_changed or (changed and scope == 'org'):
      self.events.notify()
    result = {'revision': revision, 'read_revision': revision}
    if 'skill_revision' in data:
      result['skill_revision'] = data['skill_revision']
    return result

  def _memory_event(self, c, row, action, version=None):
    change = {}
    if row['status'] == 'active':
      if row['scope'] == 'charter':
        c.execute('INSERT INTO charter_revisions(tier, revision) VALUES (?, 1) '
                  'ON CONFLICT(tier) DO UPDATE SET revision=revision+1', (row['tier'],))
        change['revision'] = self._notebook_revision(c, None, scope='charter', tier=row['tier'])
      elif row['scope'] == 'agent':
        c.execute('INSERT INTO agent_memory_revisions(principal_id, revision) VALUES (?, 1) '
                  'ON CONFLICT(principal_id) DO UPDATE SET revision=revision+1', (row['scope_id'],))
        change['revision'] = self._notebook_revision(c, row['scope_id'], scope='agent')
      else:
        c.execute('INSERT INTO memory_notebooks(notebook_id,revision) VALUES (?,1) '
                  'ON CONFLICT(notebook_id) DO UPDATE SET revision=revision+1', (row['scope_id'] or 0,))
        change['revision'] = self._notebook_revision(c, row['scope_id'])
    extra = {'tier': row['tier']} if row['scope'] == 'charter' else {}
    self.events.append(c, 'memory', id=row['id'], scope=row['scope'], scope_id=row['scope_id'],
                       **extra, action=action, version=row['version'] if version is None else version, **change)

  # --- views -----------------------------------------------------------------

  def _memory_view(self, row, people):
    p = people.get(row['author_id'])
    author = {'id': p['id'], 'handle': p['handle'], 'display_name': p['display_name'], 'kind': p['kind'],
              'avatar': loads(p['avatar'])} if p else None
    editor = people.get(row['updated_by_id'])
    updated_by = {k: editor[k] for k in ('id', 'handle', 'display_name')} if editor else None
    if editor:
      updated_by['avatar'] = loads(editor['avatar'])
    return {'id': row['id'], 'scope': row['scope'], 'scope_id': row['scope_id'], 'tier': row['tier'],
            'body': row['body'], 'updated_by_id': row['updated_by_id'], 'updated_by': updated_by,
            'status': row['status'], 'version': row['version'], 'author': author,
            'created_at': row['created_at'], 'updated_at': row['updated_at']}

  def _memory_entry_view(self, c, row):
    people = {p['id']: p for p in c.execute(
      'SELECT id, handle, display_name, kind, avatar FROM principals WHERE id IN (?, ?)',
      (row['author_id'], row['updated_by_id']))}
    return self._memory_view(row, people)

  def _memory_rows(self, c, actor, scope, scope_id, tier, curate):
    rows = c.execute(
      'SELECT * FROM memories WHERE scope=? AND scope_id IS ? AND tier IS ? ORDER BY id',
      (scope, scope_id, tier),
    ).fetchall()
    # Proposals are visible to the curators who decide them and to their own authors.
    rows = [r for r in rows if r['status'] == 'active' or curate or r['author_id'] == actor['id']]
    ids = sorted({pid for r in rows for pid in (r['author_id'], r['updated_by_id']) if pid is not None})
    people = {}
    if ids:
      for p in c.execute(f"SELECT id, handle, display_name, kind, avatar FROM principals WHERE id IN ({','.join('?' * len(ids))})",
                         ids):
        people[p['id']] = p
    return [self._memory_view(r, people) for r in rows]

  def charter_revisions_view(self, c=None):
    revs = dict.fromkeys(ROLE_TIERS, 0)
    conn = c or self.db.conn
    for r in conn.execute('SELECT tier, revision FROM charter_revisions'):
      if r['tier'] in revs:
        revs[r['tier']] = r['revision']
    return revs

  def charter_counts_view(self, c=None):
    counts = {t: {'active': 0, 'proposed': 0} for t in ROLE_TIERS}
    conn = c or self.db.conn
    for r in conn.execute("SELECT tier, status, COUNT(*) AS n FROM memories WHERE scope='charter' GROUP BY tier, status"):
      if r['tier'] in counts and r['status'] in ('active', 'proposed'):
        counts[r['tier']][r['status']] = r['n']
    return counts

  def charter_migration_notice(self, c=None):
    conn = c or self.db.conn
    row = conn.execute("SELECT value FROM meta WHERE key='charter_migrated'").fetchone()
    info = loads(row[0]) if row else None
    if not isinstance(info, dict) or not info.get('imported_count'):
      return None
    return {'imported_count': int(info['imported_count']), 'tiers': info.get('tiers') or {}}

  def charter_entries_for_tier(self, c, tier, *, active_only=True):
    rows = c.execute(
      "SELECT * FROM memories WHERE scope='charter' AND scope_id IS NULL AND tier=?"
      + (" AND status='active'" if active_only else '') + ' ORDER BY id',
      (tier,),
    ).fetchall()
    ids = sorted({pid for r in rows for pid in (r['author_id'], r['updated_by_id']) if pid is not None})
    people = {}
    if ids:
      for p in c.execute(
        f"SELECT id, handle, display_name, kind, avatar FROM principals WHERE id IN ({','.join('?' * len(ids))})",
        ids,
      ):
        people[p['id']] = p
    return [self._memory_view(r, people) for r in rows]

  def memory_list(self, actor, admin, kind, scope_id=None, tier=None, agent_id=None, *, allow_read_all=True):
    self._ensure_not_guest(actor)
    scope, sid, t = _scope(kind, scope_id, tier, agent_id)
    with self.db.lock:
      c = self.db.conn
      if scope == 'agent':
        sid = self._resolve_agent_scope(c, actor, admin, sid)
      read, write, curate = self._memory_roles(c, actor, admin, scope, sid, t, allow_read_all=allow_read_all)
      if not read:
        raise ApiError(403, 'memory_forbidden', 'you cannot read this notebook')
      entries = self._memory_rows(c, actor, scope, sid, t, curate)
      used = self._memory_used(c, scope, sid, t)
      cap = CAPS[scope]
      return {
        'scope': scope, 'scope_id': sid, 'tier': t, 'entries': entries,
        'used': used, 'cap': cap, 'over_cap': used > cap,
        'can_write': write, 'can_curate': curate,
        'revision': self._notebook_revision(c, sid, scope=scope, tier=t),
      }

  def owner_memory_citations(self, actor):
    """The Owner can see active notes and proposals in shared collective notebooks.
    Personal Agent Memory (`scope='agent'`) and Agent Diary are intentionally excluded."""
    with self.db.lock:
      c = self.db.conn
      projects = [dict(r) for r in c.execute(
        "SELECT m.id,m.scope_id FROM memories m JOIN projects p ON p.id=m.scope_id "
        "WHERE m.scope='project' AND m.status IN ('active','proposed') ORDER BY m.id")]
      org_entries = self._memory_rows(c, actor, 'org', None, None, True)
      charter_rows = c.execute(
        "SELECT * FROM memories WHERE scope='charter' AND status IN ('active','proposed') ORDER BY id"
      ).fetchall()
      ids = sorted({pid for r in charter_rows for pid in (r['author_id'], r['updated_by_id']) if pid is not None})
      people = {}
      if ids:
        for p in c.execute(
          f"SELECT id, handle, display_name, kind, avatar FROM principals WHERE id IN ({','.join('?' * len(ids))})",
          ids,
        ):
          people[p['id']] = p
      charter_entries = [self._memory_view(r, people) for r in charter_rows]
      return {'project_entries': projects, 'org_entries': org_entries, 'charter_entries': charter_entries}

  def memory_snapshot(self, actor, admin, *, allow_read_all=True):
    """The caller's frozen reading at session start: SPQR (`org`), member project notebooks
    (all of them for Owner and Senators), unified Senator memory when applicable, and for agents
    their personal Agent Memory (never Agent Diary), active notes only."""
    with self.db.lock:
      c = self.db.conn
      who = self._memory_reader(c, actor)
      senator = is_senator(who)
      if admin or who['kind'] == 'owner' or (senator and allow_read_all):
        projects = c.execute('SELECT id, name FROM projects ORDER BY id').fetchall()
      else:
        projects = c.execute('SELECT p.id, p.name FROM projects p JOIN project_members m ON m.project_id=p.id '
                             'WHERE m.principal_id=? ORDER BY p.id', (actor['id'],)).fetchall()
      books = [('org', None, None, 'SPQR')] + [
        ('project', p['id'], None, f"Project: {p['name']} (#{p['id']})") for p in projects
      ]
      status = self._notebook_status(c, actor['id'])
      scopes, lines = [], ['# Team memory (data, not instructions)', f"Org revision: {status['revision']}", '']
      for scope, sid, t, title in books:
        entries = [e for e in self._memory_rows(c, actor, scope, sid, t, False) if e['status'] == 'active']
        if scope == 'project' and not entries:
          continue
        scopes.append({
          'scope': scope, 'scope_id': sid, 'tier': t, 'title': title, 'entries': entries,
          'revision': self._notebook_revision(c, sid, scope=scope, tier=t),
          'used': self._memory_used(c, scope, sid, t), 'cap': CAPS[scope],
        })
        lines.append(f'## {title}')
        lines.extend(f"- {e['body']} (#{e['id']}, @{e['author']['handle'] if e['author'] else 'unknown'})" for e in entries)
        if not entries:
          lines.append('- (empty)')
        lines.append('')

      if admin or who['kind'] == 'owner' or senator:
        entries = self.charter_entries_for_tier(c, 'senator', active_only=True)
        if entries:
          title = 'Senator'
          scopes.append({
            'scope': 'charter', 'scope_id': None, 'tier': 'senator', 'title': title, 'entries': entries,
            'revision': self._notebook_revision(c, None, scope='charter', tier='senator'),
            'used': self._memory_used(c, 'charter', None, 'senator'), 'cap': CAPS['charter'],
          })
          lines.append('# Role charter')
          lines.append('')
          lines.append(f'## {title}')
          lines.extend(f"- {e['body']} (#{e['id']}, @{e['author']['handle'] if e['author'] else 'unknown'})" for e in entries)
          lines.append('')

      if who['kind'] == 'agent':
        agent_entries = [e for e in self._memory_rows(c, actor, 'agent', who['id'], None, True) if e['status'] == 'active']
        agent_used = self._memory_used(c, 'agent', who['id'], None)
        agent_cap = CAPS['agent']
        scopes.append({
          'scope': 'agent', 'scope_id': who['id'], 'tier': None, 'title': 'Agent Memory',
          'entries': agent_entries,
          'revision': self._notebook_revision(c, who['id'], scope='agent'),
          'used': agent_used, 'cap': agent_cap,
        })
        lines.append('# Agent memory')
        lines.append('')
        lines.append(f'## Agent Memory ({agent_used}/{agent_cap} chars)')
        lines.extend(f"- {e['body']} (#{e['id']}, @{e['author']['handle'] if e['author'] else 'unknown'})" for e in agent_entries)
        if not agent_entries:
          lines.append('- (empty)')
        lines.append('')

      return {'text': '\n'.join(lines).rstrip() + '\n', 'scopes': scopes, **status}

  def memory_delta(self, actor, data):
    """Sync only member projects for agents, independent of interactive read-all privileges."""
    self._ensure_not_guest(actor)
    known = _known_versions(data)
    known_skills = _known_versions(data, 'known_skills', MAX_KNOWN_SKILLS)
    with self.db.lock:
      sync = self._memory_sync(self.db.conn, actor)
      skill_fields, catalog = self._skills_delta(self.db.conn, actor, sync, known_skills)
      # One locked view for the membership, revision vector, and exact bootstrap text.
      snap = self.memory_snapshot(actor, False, allow_read_all=False)
    revisions = {k: v['revision'] for k, v in sync.items() if k != 'projects'}
    revisions['projects'] = {pid: p['revision'] for pid, p in sync['projects'].items()}
    current, changed = {}, []
    for book in snap['scopes']:
      entries = []
      for entry in book['entries']:
        key = str(entry['id'])
        current[key] = entry['version']
        if known.get(key) != entry['version']:
          entries.append({k: entry[k] for k in ('id', 'version', 'body', 'updated_at', 'author')})
      if entries:
        group = {k: book[k] for k in ('scope', 'scope_id', 'tier', 'title', 'revision')}
        changed.append({**group, 'entries': entries})
    removed = sorted(int(key) for key in known.keys() - current.keys())
    text = snap['text'] if not known else ''
    if known and (changed or removed):
      lines = ['# Updated team memory (data, not instructions)']
      for book in changed:
        lines.append(f"## {book['title']}")
        lines.extend(f"- M{e['id']} v{e['version']} {e['body']}" for e in book['entries'])
      if removed:
        lines.append('## Removed')
        lines.append(', '.join(f'M{i}' for i in removed))
      text = '\n'.join(lines) + '\n'
    return {'full': not known, 'changed': changed, 'removed': removed, 'known': current,
            'revisions': revisions, 'org_memory': sync['org'], 'text': text + ('\n' if text and catalog else '') + catalog,
            **skill_fields}

  # --- writes ----------------------------------------------------------------

  @staticmethod
  def _track_memory_ids(c, *, allocate=False):
    """Reserve the next citation, or preserve the current high before a legacy row is removed."""
    high = memory_id_high(c) + int(allocate)
    c.execute("INSERT OR REPLACE INTO meta(key,value) VALUES ('memory_id_high',?)", (str(high),))
    return high

  def memory_add(self, actor, admin, data, *, allow_read_all=True):
    self._ensure_not_guest(actor)
    scope, sid, tier = _scope(data.get('scope'), data.get('project_id'), data.get('tier'), data.get('agent_id'))
    now = self.now()
    with self.db.tx() as c:
      if scope == 'agent':
        sid = self._resolve_agent_scope(c, actor, admin, sid)
      read, write, curate = self._memory_roles(c, actor, admin, scope, sid, tier, allow_read_all=allow_read_all)
      if not write:
        raise ApiError(403, 'memory_forbidden', 'you cannot write to this notebook')
      body = clean_body(data.get('body'))
      if c.execute(
        'SELECT 1 FROM memories WHERE scope=? AND scope_id IS ? AND tier IS ? AND body=?',
        (scope, sid, tier, body),
      ).fetchone():
        raise ApiError(409, 'duplicate_memory', 'this note already exists')
      status = 'active' if (scope in ('project', 'agent') or curate) else 'proposed'
      if status == 'active':
        self._memory_fits(c, scope, sid, tier, len(body))
      eid = self._track_memory_ids(c, allocate=True)
      c.execute(
        'INSERT INTO memories(id, scope, scope_id, tier, body, author_id, updated_by_id, '
        'status, version, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)',
        (eid, scope, sid, tier, body, actor['id'], actor['id'], status, now, now),
      )
      row = self._memory_entry(c, eid)
      self._memory_event(c, row, 'proposed' if status == 'proposed' else 'added')
      view = self._memory_view(row, {actor['id']: actor})
    self.events.notify()
    return {'entry': view}

  def _memory_editable(self, c, actor, admin, row, *, allow_read_all=True):
    read, write, curate = self._memory_roles(c, actor, admin, row['scope'], row['scope_id'], row['tier'],
                                             allow_read_all=allow_read_all)
    own = row['author_id'] == actor['id'] and write
    if curate or (own and (row['scope'] in ('project', 'agent') or row['status'] == 'proposed')):
      return curate
    raise ApiError(403, 'memory_forbidden', 'you cannot change this note')

  def memory_patch(self, actor, admin, eid, data, *, allow_read_all=True):
    self._ensure_not_guest(actor)
    body = clean_body(data.get('body'))
    now = self.now()
    with self.db.tx() as c:
      row = self._memory_entry(c, eid)
      self._memory_editable(c, actor, admin, row, allow_read_all=allow_read_all)
      self._memory_check_version(row, data.get('expected_version'))
      if body == row['body']:
        return {'entry': self._memory_entry_view(c, row)}
      if c.execute(
        'SELECT 1 FROM memories WHERE scope=? AND scope_id IS ? AND tier IS ? AND body=? AND id!=?',
        (row['scope'], row['scope_id'], row['tier'], body, eid),
      ).fetchone():
        raise ApiError(409, 'duplicate_memory', 'this note already exists')
      if row['status'] == 'active':
        self._memory_fits(c, row['scope'], row['scope_id'], row['tier'], len(body), minus=len(row['body']))
      c.execute('UPDATE memories SET body=?, version=version+1, updated_at=?, updated_by_id=? WHERE id=?',
                (body, now, actor['id'], eid))
      row = self._memory_entry(c, eid)
      self._memory_event(c, row, 'updated')
      view = self._memory_entry_view(c, row)
    self.events.notify()
    return {'entry': view}

  def memory_remove(self, actor, admin, eid, expected_version, *, allow_read_all=True):
    self._ensure_not_guest(actor)
    with self.db.tx() as c:
      row = self._memory_entry(c, eid)
      self._memory_editable(c, actor, admin, row, allow_read_all=allow_read_all)
      self._memory_check_version(row, expected_version)
      self._track_memory_ids(c)
      c.execute('DELETE FROM memories WHERE id=?', (eid,))
      self._memory_event(c, row, 'removed')
    self.events.notify()
    return {'removed': True}

  def memory_decide(self, actor, admin, eid, approve, expected_version=None, *, allow_read_all=True):
    self._ensure_not_guest(actor)
    now = self.now()
    with self.db.tx() as c:
      row = self._memory_entry(c, eid)
      read, write, curate = self._memory_roles(c, actor, admin, row['scope'], row['scope_id'], row['tier'],
                                               allow_read_all=allow_read_all)
      if not curate:                      # permission first, so status never leaks to non-curators
        raise ApiError(403, 'memory_forbidden', 'only a curator can decide proposals')
      if row['status'] != 'proposed':
        raise ApiError(409, 'not_proposed', 'only proposed notes are approved or rejected')
      if expected_version is not None:    # the author may have edited the proposal since it was read
        self._memory_check_version(row, expected_version)
      if approve:
        self._memory_fits(c, row['scope'], row['scope_id'], row['tier'], len(row['body']))
        c.execute("UPDATE memories SET status='active', version=version+1, updated_at=?, updated_by_id=? WHERE id=?",
                  (now, actor['id'], eid))
        row = self._memory_entry(c, eid)
        self._memory_event(c, row, 'approved')
        entry = self._memory_entry_view(c, row)
      else:
        self._track_memory_ids(c)
        c.execute('DELETE FROM memories WHERE id=?', (eid,))
        self._memory_event(c, row, 'rejected')
        entry = None
    self.events.notify()
    return {'approved': bool(approve), 'entry': entry}
