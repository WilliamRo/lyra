# =============================================================================
# atrium.py: Atrium (中庭) pinned widget launcher, folders, governance & audit.
# =============================================================================

import hashlib
import json
import re
import unicodedata

from .db import dumps, loads
from .events import ApiError
from .guest_redact import reject_secrets
from .security import LoginThrottle


ATRIUM_MAX_ITEMS = 64
ATRIUM_MAX_FOLDERS = 16
ATRIUM_MAX_ITEMS_PER_FOLDER = 24
ATRIUM_MAX_OPS_PER_BATCH = 32
ATRIUM_TEXT_MAX = 40
ATRIUM_CLIENT_OP_ID_MAX = 128
ATRIUM_TEMP_ID_MAX = 64
ATRIUM_SORT_STEP = 1024
ATRIUM_OWNER_RATE_PER_MIN = 120
ATRIUM_CURATOR_RATE_PER_MIN = 30

# Dario's v1 catalog: 23 domain glyphs + spark fallback (24 total).
ATRIUM_GLYPHS = (
  'cards', 'dice', 'board', 'trophy',
  'note', 'radio', 'camera',
  'chart', 'trend', 'pulse', 'poll',
  'checklist', 'calendar', 'timer', 'chat',
  'doc', 'book', 'map', 'globe',
  'flask', 'code', 'term', 'palette',
  'spark',
)
ATRIUM_GLYPH_SET = frozenset(ATRIUM_GLYPHS)

# Dario's 12 muted editorial tones: 11 pickable (hashed mod 11 for auto) + graphite fallback.
ATRIUM_PICKABLE_TONES = (
  'slate', 'ink', 'dusk', 'plum', 'rose', 'clay',
  'ochre', 'olive', 'sage', 'teal', 'harbour',
)
ATRIUM_FALLBACK_TONE = 'graphite'
ATRIUM_TONES = ATRIUM_PICKABLE_TONES + (ATRIUM_FALLBACK_TONE,)
ATRIUM_TONE_SET = frozenset(ATRIUM_TONES)

# First-rule-wins deterministic keyword table from Dario's Round 1/2 visual spec.
ATRIUM_ICON_KEYWORDS = (
  (('poker', "hold'em", 'card'), 'cards'),
  (('dice', 'roll'), 'dice'),
  (('chess', 'board', 'grid'), 'board'),
  (('score', 'leaderboard'), 'trophy'),
  (('music', 'audio', 'player', 'playlist', 'song'), 'note'),
  (('radio', 'stream', 'broadcast'), 'radio'),
  (('photo', 'image', 'gallery', 'camera'), 'camera'),
  (('chart', 'stats', 'bar'), 'chart'),
  (('trend', 'forecast', 'growth'), 'trend'),
  (('monitor', 'status', 'vitals', 'eeg'), 'pulse'),
  (('poll', 'vote', 'survey'), 'poll'),
  (('todo', 'checklist', 'tasks'), 'checklist'),
  (('calendar', 'schedule'), 'calendar'),
  (('timer', 'pomodoro', 'countdown', 'clock'), 'timer'),
  (('chat', 'thread'), 'chat'),
  (('report', 'doc', 'spec'), 'doc'),
  (('book', 'reading', 'paper'), 'book'),
  (('map', 'route', 'location'), 'map'),
  (('world', 'translate', 'globe'), 'globe'),
  (('lab', 'experiment'), 'flask'),
  (('code', 'diff', 'snippet'), 'code'),
  (('terminal', 'shell', 'log'), 'term'),
  (('draw', 'design', 'colour', 'palette'), 'palette'),
)
_ATRIUM_KEYWORD_RULES = tuple(
  (
    tuple(re.compile(r'(?<![a-z0-9])' + re.escape(kw) + r'(?:s)?(?![a-z0-9])') for kw in keywords),
    glyph,
  )
  for keywords, glyph in ATRIUM_ICON_KEYWORDS
)

_GLYPH_REF_RE = re.compile(r'^glyph:([a-z][a-z0-9-]{0,31}):([a-z][a-z0-9-]{0,15})$')
_BIDI_CHARS = frozenset({
  '\u061c', '\u200e', '\u200f',
  '\u202a', '\u202b', '\u202c', '\u202d', '\u202e',
  '\u2066', '\u2067', '\u2068', '\u2069',
})

_OP_ALLOWED_KEYS = {
  'pin': frozenset({'op', 'widget_message_id', 'label', 'icon_ref', 'folder_id', 'before'}),
  'unpin': frozenset({'op', 'item_id'}),
  'move': frozenset({'op', 'target', 'folder_id', 'before'}),
  'set_label': frozenset({'op', 'item_id', 'label'}),
  'set_icon': frozenset({'op', 'item_id', 'icon_ref'}),
  'folder_create': frozenset({'op', 'name', 'before', 'temp_id'}),
  'folder_rename': frozenset({'op', 'folder_id', 'name'}),
  'folder_delete': frozenset({'op', 'folder_id', 'items'}),
  'lock': frozenset({'op', 'target', 'locked'}),
}


def fnv1a_32(value):
  """Standard 32-bit FNV-1a hash over UTF-8 bytes of str(value)."""
  h = 0x811C9DC5
  for b in str(value).encode('utf-8'):
    h ^= b
    h = (h * 0x01000193) & 0xFFFFFFFF
  return h


def resolve_auto_icon_ref(message_id, title):
  """Deterministically resolve 'auto' to an explicit glyph:<id>:<tone>."""
  text = (title or '').lower()
  glyph = 'spark'
  for patterns, candidate in _ATRIUM_KEYWORD_RULES:
    if any(rx.search(text) for rx in patterns):
      glyph = candidate
      break
  tone = ATRIUM_PICKABLE_TONES[fnv1a_32(message_id) % len(ATRIUM_PICKABLE_TONES)]
  return f'glyph:{glyph}:{tone}'


def validate_icon_ref(raw, *, message_id=None, title='', allow_auto=False):
  """Validate v1 glyph:<id>:<tone> allowlist; reject sha256: with 422 icon_ref_unsupported."""
  if allow_auto and raw == 'auto':
    return resolve_auto_icon_ref(message_id, title)
  if not isinstance(raw, str) or not raw or len(raw) > 96:
    raise ApiError(422, 'bad_icon_ref', 'invalid icon_ref')
  if raw.startswith('sha256:'):
    raise ApiError(422, 'icon_ref_unsupported', 'uploaded sha256 icon_ref is not supported in v1')
  m = _GLYPH_REF_RE.fullmatch(raw)
  if not m:
    raise ApiError(422, 'bad_icon_ref', 'icon_ref must be glyph:<id>:<tone>')
  glyph_id, tone_id = m.group(1), m.group(2)
  if glyph_id not in ATRIUM_GLYPH_SET or tone_id not in ATRIUM_TONE_SET:
    raise ApiError(422, 'bad_icon_ref', 'unknown glyph or tone in icon_ref')
  return raw


def _has_forbidden_chars(text):
  for ch in text:
    if ch in _BIDI_CHARS:
      return True
    cat = unicodedata.category(ch)
    if cat in ('Cc', 'Cs'):
      return True
  return False


def _clean_atrium_text(value, field_name):
  """NFC normalize, reject control/bidi/surrogate chars and secrets, require 1..40 chars."""
  code = f'bad_atrium_{field_name}'
  if not isinstance(value, str):
    raise ApiError(422, code, f'{field_name} must be a string')
  if _has_forbidden_chars(value):
    raise ApiError(422, code, f'{field_name} contains forbidden control or bidi characters')
  norm = unicodedata.normalize('NFC', value)
  if _has_forbidden_chars(norm):
    raise ApiError(422, code, f'{field_name} contains forbidden control or bidi characters')
  cleaned = norm.strip()
  if not (1 <= len(cleaned) <= ATRIUM_TEXT_MAX):
    raise ApiError(422, code, f'{field_name} must be between 1 and {ATRIUM_TEXT_MAX} characters')
  reject_secrets(cleaned)
  return cleaned


def _clean_client_op_id(value):
  if value is None:
    return None
  if not isinstance(value, str) or not (1 <= len(value) <= ATRIUM_CLIENT_OP_ID_MAX) or _has_forbidden_chars(value):
    raise ApiError(422, 'bad_client_op_id', 'client_op_id must be a 1-128 character string without control characters')
  return value


def _clean_temp_id(value):
  if value is None:
    return None
  if not isinstance(value, str) or not (1 <= len(value) <= ATRIUM_TEMP_ID_MAX) or _has_forbidden_chars(value):
    raise ApiError(422, 'bad_temp_id', 'temp_id must be a 1-64 character string without control characters')
  return value


def _pos_int(value, code):
  if type(value) is not int or not (1 <= value < 2**63):
    raise ApiError(422, code, 'expected a positive integer')
  return value


def _resolve_folder_ref(value, temp_folders, *, allow_none=False):
  if value is None:
    if allow_none:
      return None
    raise ApiError(422, 'bad_atrium_folder_id', 'folder_id is required')
  if isinstance(value, str):
    if value not in temp_folders:
      raise ApiError(422, 'bad_temp_id', f'unknown temp_id: {value!r}')
    return temp_folders[value]
  return _pos_int(value, 'bad_atrium_folder_id')


def _parse_ref(obj, temp_folders, *, allow_none=False, allow_folder=True, code='bad_atrium_target'):
  if obj is None:
    if allow_none:
      return None
    raise ApiError(422, code, 'target object is required')
  if not isinstance(obj, dict) or set(obj.keys()) != {'kind', 'id'}:
    raise ApiError(422, code, 'expected {kind, id}')
  kind = obj.get('kind')
  if kind == 'item':
    return ('item', _pos_int(obj.get('id'), code))
  if kind == 'folder' and allow_folder:
    return ('folder', _resolve_folder_ref(obj.get('id'), temp_folders, allow_none=False))
  raise ApiError(422, code, 'invalid target kind')


def _guest_widget_info(row):
  """Compute live Guest-written authorship; never stored on atrium_items."""
  if row['au_kind'] == 'guest':
    return True, {
      'id': row['author_principal_id'],
      'handle': row['au_handle'],
      'display_name': row['au_display_name'],
    }
  if row['oc_kind'] == 'guest':
    return True, {
      'id': row['original_creator_principal_id'],
      'handle': row['oc_handle'],
      'display_name': row['oc_display_name'],
    }
  if row['sn_kind'] == 'guest':
    return True, {
      'id': row['sender_id'],
      'handle': row['sn_handle'],
      'display_name': row['sn_display_name'],
    }
  return False, None


class AtriumMixin:
  """Atrium persistent widget launcher backend: folders, pins, ACLs, atomic ops, audit."""

  def _init_atrium(self):
    self._atrium_owner_rl = LoginThrottle(
      max_failures=ATRIUM_OWNER_RATE_PER_MIN, window_sec=60, clock=self.now,
    )
    self._atrium_curator_rl = LoginThrottle(
      max_failures=ATRIUM_CURATOR_RATE_PER_MIN, window_sec=60, clock=self.now,
    )

  # --- live role & state helpers -------------------------------------------

  @staticmethod
  def _atrium_rev(c):
    row = c.execute("SELECT value FROM meta WHERE key='atrium_rev'").fetchone()
    return int(row[0]) if row and row[0] is not None else 0

  @staticmethod
  def _atrium_item_count(c):
    row = c.execute('SELECT COUNT(*) FROM atrium_items').fetchone()
    return int(row[0]) if row else 0

  def atrium_summary(self, c):
    """Owner-only (atrium_rev, atrium_count) for core.py:board(). Empty folders excluded."""
    return self._atrium_rev(c), self._atrium_item_count(c)

  def _atrium_actor_role(self, c, actor):
    """Re-read live principal status & governance role on every call."""
    aid = actor['id'] if actor and 'id' in actor.keys() else None
    if aid is None:
      raise ApiError(403, 'atrium_forbidden', 'Atrium access requires Owner, Consul, or Senator role')
    live = c.execute('SELECT * FROM principals WHERE id=?', (aid,)).fetchone()
    if not live or live['status'] != 'admitted':
      raise ApiError(403, 'atrium_forbidden', 'Atrium access requires an admitted principal')
    if live['kind'] == 'owner':
      return live, 'owner'
    if live['kind'] == 'agent' and live['role'] in ('consul', 'senator'):
      return live, live['role']
    raise ApiError(403, 'atrium_forbidden', 'Atrium access requires Owner, Consul, or Senator role')

  @staticmethod
  def _container_entries(c, folder_id):
    """Deterministic ordered list of (kind, id) in container; folder precedes item on ties."""
    if folder_id is None:
      folders = c.execute('SELECT id, sort_key FROM atrium_folders').fetchall()
      items = c.execute('SELECT id, sort_key FROM atrium_items WHERE folder_id IS NULL').fetchall()
      merged = [(r['sort_key'], 0, r['id'], 'folder') for r in folders]
      merged.extend((r['sort_key'], 1, r['id'], 'item') for r in items)
      merged.sort(key=lambda t: (t[0], t[1], t[2]))
      return [(kind, eid) for _sk, _ko, eid, kind in merged]
    rows = c.execute(
      'SELECT id FROM atrium_items WHERE folder_id=? ORDER BY sort_key ASC, id ASC',
      (folder_id,),
    ).fetchall()
    return [('item', r['id']) for r in rows]

  @staticmethod
  def _renumber_container(c, entries):
    """Densely renumber container entries with sort_key = 1024 * (index + 1)."""
    for idx, (kind, eid) in enumerate(entries):
      sk = ATRIUM_SORT_STEP * (idx + 1)
      if kind == 'folder':
        c.execute('UPDATE atrium_folders SET sort_key=? WHERE id=?', (sk, eid))
      else:
        c.execute('UPDATE atrium_items SET sort_key=? WHERE id=?', (sk, eid))

  @staticmethod
  def _insert_entry(entries, new_entry, before_ref):
    entries = [e for e in entries if e != new_entry]
    if before_ref is None:
      entries.append(new_entry)
      return entries
    try:
      pos = entries.index(before_ref)
    except ValueError:
      raise ApiError(422, 'bad_before_target', 'before reference is not in the target container') from None
    entries.insert(pos, new_entry)
    return entries

  @staticmethod
  def _atrium_layout(c):
    """Build the canonical Atrium projection shared by REST GET, REST ops, and MCP."""
    rev = AtriumMixin._atrium_rev(c)
    folder_rows = c.execute(
      'SELECT id, name, sort_key, locked, created_by FROM atrium_folders ORDER BY sort_key ASC, id ASC'
    ).fetchall()
    item_rows = c.execute(
      'SELECT i.id, i.widget_message_id, i.folder_id, i.label, i.icon_ref, i.sort_key, i.locked, '
      'i.pinned_by, i.pinned_at, m.conversation_id, m.sender_id, '
      'w.mode, w.title, w.ended, w.original_creator_principal_id, w.author_principal_id, '
      'oc.handle AS oc_handle, oc.display_name AS oc_display_name, oc.kind AS oc_kind, '
      'au.handle AS au_handle, au.display_name AS au_display_name, au.kind AS au_kind, '
      'sn.handle AS sn_handle, sn.display_name AS sn_display_name, sn.kind AS sn_kind '
      'FROM atrium_items i '
      'JOIN widget_states w ON w.message_id = i.widget_message_id '
      'JOIN messages m ON m.id = w.message_id '
      'LEFT JOIN principals oc ON oc.id = w.original_creator_principal_id '
      'LEFT JOIN principals au ON au.id = w.author_principal_id '
      'LEFT JOIN principals sn ON sn.id = m.sender_id '
      'ORDER BY i.folder_id IS NOT NULL, i.folder_id ASC, i.sort_key ASC, i.id ASC'
    ).fetchall()

    folder_item_ids = {r['id']: [] for r in folder_rows}
    top_merged = [(r['sort_key'], 0, r['id'], 'folder') for r in folder_rows]
    items_out = []
    for r in item_rows:
      fid = r['folder_id']
      if fid is None:
        top_merged.append((r['sort_key'], 1, r['id'], 'item'))
      elif fid in folder_item_ids:
        folder_item_ids[fid].append(r['id'])
      guest_written, guest_author = _guest_widget_info(r)
      custom_label = r['label']
      items_out.append({
        'id': r['id'],
        'widget_message_id': r['widget_message_id'],
        'conversation_id': r['conversation_id'],
        'label': custom_label,
        'effective_label': custom_label if custom_label is not None else r['title'],
        'icon_ref': r['icon_ref'],
        'locked': bool(r['locked']),
        'folder_id': fid,
        'pinned_by': r['pinned_by'],
        'pinned_at': r['pinned_at'],
        'widget': {
          'mode': r['mode'],
          'ended': bool(r['ended']),
          'guest_written': guest_written,
          'guest_author': guest_author,
          'title': r['title'],
        },
      })

    top_merged.sort(key=lambda t: (t[0], t[1], t[2]))
    order_out = [{'kind': kind, 'id': eid} for _sk, _ko, eid, kind in top_merged]
    folders_out = []
    for r in folder_rows:
      iids = folder_item_ids[r['id']]
      folders_out.append({
        'id': r['id'],
        'name': r['name'],
        'locked': bool(r['locked']),
        'created_by': r['created_by'],
        'item_ids': iids,
        'item_count': len(iids),
      })
    return {
      'rev': rev,
      'order': order_out,
      'folders': folders_out,
      'items': items_out,
    }

  @staticmethod
  def _redact_atrium_item(item):
    """Strict 6-key placeholder for items in conversations unreadable by a curator."""
    return {
      'id': item['id'],
      'folder_id': item['folder_id'],
      'locked': bool(item['locked']),
      'pinned_by': item['pinned_by'],
      'icon_ref': item['icon_ref'],
      'hidden': True,
    }

  def _project_layout_for_actor(self, c, live_actor, actor_role, layout):
    """Project Atrium layout against live per-conversation readability for curators."""
    if actor_role == 'owner':
      return layout
    readable = {}
    items_out = []
    for item in layout.get('items', ()):
      if item.get('hidden') is True:
        items_out.append(self._redact_atrium_item(item))
        continue
      cid = item.get('conversation_id')
      if type(cid) is not int or cid < 1:
        items_out.append(self._redact_atrium_item(item))
        continue
      ok = readable.get(cid)
      if ok is None:
        try:
          # Curators strictly use normal access (include_all=False, never mcp_read_all).
          self._widget_access(c, live_actor, cid, post=False, include_all=False)
          ok = True
        except ApiError:
          ok = False
        readable[cid] = ok
      items_out.append(item if ok else self._redact_atrium_item(item))
    return {
      'rev': layout['rev'],
      'order': layout['order'],
      'folders': layout['folders'],
      'items': items_out,
    }

  # --- read endpoints ------------------------------------------------------

  def atrium_list(self, actor):
    """Return Atrium layout for Owner, Consul, or Senator (redacting unreadable curator items)."""
    with self.db.read() as c:
      live_actor, actor_role = self._atrium_actor_role(c, actor)
      return self._project_layout_for_actor(c, live_actor, actor_role, self._atrium_layout(c))

  def atrium_audit_list(self, actor, *, before=None, limit=50):
    """Owner-only paginated Atrium audit log, newest first."""
    if type(limit) is not int or not (1 <= limit <= 100):
      raise ApiError(422, 'bad_atrium_audit_page', 'limit must be between 1 and 100')
    cursor = _pos_int(before, 'bad_atrium_audit_page') if before is not None else 2**63 - 1
    with self.db.read() as c:
      _live, role = self._atrium_actor_role(c, actor)
      if role != 'owner':
        raise ApiError(403, 'owner_only', 'Atrium audit log is Owner-only')
      rows = c.execute(
        'SELECT a.id, a.rev, a.actor_principal_id, a.op, a.target_kind, a.target_id, '
        'a.widget_message_id, a.before_json, a.after_json, a.client_op_id, a.created_at, '
        'p.handle AS actor_handle, p.display_name AS actor_display_name, p.kind AS actor_kind '
        'FROM atrium_audit a '
        'LEFT JOIN principals p ON p.id = a.actor_principal_id '
        'WHERE a.id < ? ORDER BY a.id DESC LIMIT ?',
        (cursor, limit + 1),
      ).fetchall()
    has_more = len(rows) > limit
    page = rows[:limit]
    entries = []
    for r in page:
      actor_info = None
      if r['actor_principal_id'] is not None:
        actor_info = {
          'id': r['actor_principal_id'],
          'handle': r['actor_handle'],
          'display_name': r['actor_display_name'],
          'kind': r['actor_kind'],
        }
      entry = {
        'id': r['id'],
        'rev': r['rev'],
        'actor_principal_id': r['actor_principal_id'],
        'actor': actor_info,
        'op': r['op'],
        'target_kind': r['target_kind'],
        'target_id': r['target_id'],
        'widget_message_id': r['widget_message_id'],
        'before': loads(r['before_json']),
        'after': loads(r['after_json']),
        'created_at': r['created_at'],
      }
      if r['client_op_id'] is not None:
        entry['client_op_id'] = r['client_op_id']
      entries.append(entry)
    return {
      'entries': entries,
      'has_more': has_more,
      'next_before': entries[-1]['id'] if has_more and entries else None,
    }

  # --- atomic mutation engine (REST POST /api/v1/atrium/ops & MCP apply) ---

  def _load_widget_for_pin(self, c, live_actor, actor_role, widget_message_id):
    row = c.execute(
      'SELECT w.message_id, w.mode, w.title, w.ended, '
      'w.original_creator_principal_id, w.author_principal_id, '
      'm.conversation_id, m.sender_id, '
      'oc.handle AS oc_handle, oc.display_name AS oc_display_name, oc.kind AS oc_kind, '
      'au.handle AS au_handle, au.display_name AS au_display_name, au.kind AS au_kind, '
      'sn.handle AS sn_handle, sn.display_name AS sn_display_name, sn.kind AS sn_kind '
      'FROM widget_states w '
      'JOIN messages m ON m.id = w.message_id '
      'LEFT JOIN principals oc ON oc.id = w.original_creator_principal_id '
      'LEFT JOIN principals au ON au.id = w.author_principal_id '
      'LEFT JOIN principals sn ON sn.id = m.sender_id '
      'WHERE w.message_id = ?',
      (widget_message_id,),
    ).fetchone()
    if row is None:
      if actor_role == 'owner':
        raise ApiError(404, 'no_widget', 'widget not found')
      raise ApiError(403, 'not_readable', 'widget is not readable by this seat')
    try:
      # Owner reads all org chats (still requiring membership for human_dm).
      # Curators strictly use normal access (include_all=False, never mcp_read_all).
      self._widget_access(
        c, live_actor, row['conversation_id'], post=False, include_all=(actor_role == 'owner'),
      )
    except ApiError:
      raise ApiError(403, 'not_readable', 'widget is not readable by this seat') from None
    guest_written, _guest_author = _guest_widget_info(row)
    if guest_written and actor_role != 'owner':
      raise ApiError(403, 'guest_widget_owner_pin_only', 'only the Owner may pin Guest-written widgets')
    return row

  def _check_item_mutable(self, c, item, actor_id, actor_role):
    """Enforce folder lock, item lock, and Senator own-item rule."""
    if actor_role != 'owner':
      if item['folder_id'] is not None:
        folder = c.execute('SELECT locked FROM atrium_folders WHERE id=?', (item['folder_id'],)).fetchone()
        if folder and folder['locked']:
          raise ApiError(403, 'owner_locked', 'item is inside an Owner-locked folder')
      if item['locked']:
        raise ApiError(403, 'owner_locked', 'item is locked by the Owner')
      if actor_role == 'senator' and item['pinned_by'] != actor_id:
        raise ApiError(403, 'atrium_forbidden', 'Senators may only modify items they pinned')

  def _check_folder_unlocked(self, folder, actor_role):
    if folder['locked'] and actor_role != 'owner':
      raise ApiError(403, 'owner_locked', 'folder is locked by the Owner')

  def atrium_apply(self, actor, data):
    """Atomically apply 1..32 Atrium operations in one transaction with single rev bump."""
    if not isinstance(data, dict):
      raise ApiError(422, 'bad_atrium_ops', 'request body must be a JSON object')
    extra = set(data.keys()) - {'expected_rev', 'client_op_id', 'ops'}
    if extra:
      raise ApiError(422, 'bad_atrium_ops', f'unexpected field(s): {", ".join(sorted(extra))}')
    expected_rev = data.get('expected_rev')
    if type(expected_rev) is not int or expected_rev < 0 or expected_rev >= 2**63:
      raise ApiError(422, 'bad_expected_rev', 'expected_rev must be a non-negative integer')
    client_op_id = _clean_client_op_id(data.get('client_op_id'))
    ops = data.get('ops')
    if not isinstance(ops, list) or not (1 <= len(ops) <= ATRIUM_MAX_OPS_PER_BATCH):
      raise ApiError(422, 'bad_atrium_ops', f'ops must contain 1 to {ATRIUM_MAX_OPS_PER_BATCH} operations')
    for op in ops:
      if not isinstance(op, dict) or not isinstance(op.get('op'), str):
        raise ApiError(422, 'bad_atrium_op', 'each operation must be an object with a string op')
    try:
      canonical_ops = json.dumps(ops, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)
    except (TypeError, ValueError):
      raise ApiError(422, 'bad_atrium_ops', 'ops contains non-JSON values') from None
    req_hash = hashlib.sha256(canonical_ops.encode('utf-8')).hexdigest()

    with self.db.tx() as c:
      now = self.now()
      live_actor, actor_role = self._atrium_actor_role(c, actor)
      actor_id = live_actor['id']

      # Actor-scoped idempotency check BEFORE rate limit and stale_rev check.
      if client_op_id is not None:
        existing = c.execute(
          'SELECT request_hash, response_json FROM atrium_audit '
          'WHERE actor_principal_id=? AND client_op_id=? LIMIT 1',
          (actor_id, client_op_id),
        ).fetchone()
        if existing is not None:
          if existing['request_hash'] != req_hash:
            raise ApiError(409, 'client_op_id_conflict', 'client_op_id already used with different operations')
          return self._project_layout_for_actor(c, live_actor, actor_role, loads(existing['response_json']))

      rl = self._atrium_owner_rl if actor_role == 'owner' else self._atrium_curator_rl
      rl_key = f'atrium:{actor_id}'
      wait = rl.retry_after([rl_key])
      if wait:
        raise ApiError(429, 'rate_limited', 'too many Atrium updates', retry_after=wait)

      current_rev = self._atrium_rev(c)
      if expected_rev != current_rev:
        raise ApiError(409, 'stale_rev', 'Atrium revision is stale', current_rev=current_rev)

      # Charge rate limit after idempotency & stale_rev check (bounds probing and rapid writes).
      rl.fail([rl_key])

      temp_folders = {}
      pending_audits = []

      for raw_op in ops:
        op_name = raw_op['op']
        allowed_keys = _OP_ALLOWED_KEYS.get(op_name)
        if allowed_keys is None:
          raise ApiError(422, 'bad_atrium_op', f'unknown Atrium op: {op_name!r}')
        bad_keys = set(raw_op.keys()) - allowed_keys
        if bad_keys:
          raise ApiError(422, 'bad_atrium_op', f'unexpected key(s) for {op_name}: {", ".join(sorted(bad_keys))}')

        if op_name == 'folder_create':
          if actor_role not in ('owner', 'consul'):
            raise ApiError(403, 'atrium_forbidden', 'only Owner or Consul may create folders')
          f_count = c.execute('SELECT COUNT(*) FROM atrium_folders').fetchone()[0]
          if f_count >= ATRIUM_MAX_FOLDERS:
            raise ApiError(409, 'atrium_full', f'Atrium folder limit ({ATRIUM_MAX_FOLDERS}) reached')
          name = _clean_atrium_text(raw_op.get('name'), 'name')
          temp_id = _clean_temp_id(raw_op.get('temp_id'))
          if temp_id is not None and temp_id in temp_folders:
            raise ApiError(422, 'duplicate_temp_id', f'duplicate temp_id: {temp_id!r}')
          before_ref = _parse_ref(raw_op.get('before'), temp_folders, allow_none=True, allow_folder=True,
                                  code='bad_before_target')
          top_entries = self._container_entries(c, None)
          if before_ref is not None and before_ref not in top_entries:
            raise ApiError(422, 'bad_before_target', 'before reference is not at top level')
          cur = c.execute(
            'INSERT INTO atrium_folders(name, sort_key, locked, created_by, created_at, updated_at) '
            'VALUES (?, ?, 0, ?, ?, ?)',
            (name, ATRIUM_SORT_STEP * (len(top_entries) + 1), actor_id, now, now),
          )
          fid = cur.lastrowid
          new_entries = self._insert_entry(top_entries, ('folder', fid), before_ref)
          self._renumber_container(c, new_entries)
          if temp_id is not None:
            temp_folders[temp_id] = fid
          sk = c.execute('SELECT sort_key FROM atrium_folders WHERE id=?', (fid,)).fetchone()[0]
          pending_audits.append((
            'folder_create', 'folder', fid, None, None,
            {'id': fid, 'name': name, 'locked': False, 'sort_key': sk},
          ))

        elif op_name == 'folder_rename':
          if actor_role not in ('owner', 'consul'):
            raise ApiError(403, 'atrium_forbidden', 'only Owner or Consul may rename folders')
          fid = _resolve_folder_ref(raw_op.get('folder_id'), temp_folders)
          folder = c.execute('SELECT * FROM atrium_folders WHERE id=?', (fid,)).fetchone()
          if folder is None:
            raise ApiError(404, 'no_atrium_folder', 'folder not found')
          self._check_folder_unlocked(folder, actor_role)
          name = _clean_atrium_text(raw_op.get('name'), 'name')
          old_name = folder['name']
          c.execute('UPDATE atrium_folders SET name=?, updated_at=? WHERE id=?', (name, now, fid))
          pending_audits.append((
            'folder_rename', 'folder', fid, None,
            {'name': old_name}, {'name': name},
          ))

        elif op_name == 'folder_delete':
          if actor_role not in ('owner', 'consul'):
            raise ApiError(403, 'atrium_forbidden', 'only Owner or Consul may delete folders')
          fid = _resolve_folder_ref(raw_op.get('folder_id'), temp_folders)
          disposition = raw_op.get('items')
          if disposition not in ('move_to_top', 'unpin'):
            raise ApiError(422, 'bad_folder_delete_mode', 'items must be "move_to_top" or "unpin"')
          folder = c.execute('SELECT * FROM atrium_folders WHERE id=?', (fid,)).fetchone()
          if folder is None:
            raise ApiError(404, 'no_atrium_folder', 'folder not found')
          self._check_folder_unlocked(folder, actor_role)
          children = c.execute(
            'SELECT * FROM atrium_items WHERE folder_id=? ORDER BY sort_key ASC, id ASC',
            (fid,),
          ).fetchall()
          if actor_role != 'owner':
            for ch in children:
              if ch['locked']:
                raise ApiError(403, 'owner_locked', 'folder contains an Owner-locked item')
          top_entries = self._container_entries(c, None)
          folder_pos = top_entries.index(('folder', fid))
          remaining_top = [e for e in top_entries if e != ('folder', fid)]
          child_ids = [ch['id'] for ch in children]
          if disposition == 'move_to_top':
            for ch in children:
              c.execute(
                'UPDATE atrium_items SET folder_id=NULL, updated_by=?, updated_at=? WHERE id=?',
                (actor_id, now, ch['id']),
              )
            for offset, ch_id in enumerate(child_ids):
              remaining_top.insert(folder_pos + offset, ('item', ch_id))
          else:
            for ch_id in child_ids:
              c.execute('DELETE FROM atrium_items WHERE id=?', (ch_id,))
          c.execute('DELETE FROM atrium_folders WHERE id=?', (fid,))
          self._renumber_container(c, remaining_top)
          pending_audits.append((
            'folder_delete', 'folder', fid, None,
            {
              'id': fid, 'name': folder['name'], 'locked': bool(folder['locked']),
              'disposition': disposition, 'disposed_item_ids': child_ids,
            },
            None,
          ))

        elif op_name == 'pin':
          wmid = _pos_int(raw_op.get('widget_message_id'), 'bad_widget_message_id')
          wrow = self._load_widget_for_pin(c, live_actor, actor_role, wmid)
          if c.execute('SELECT 1 FROM atrium_items WHERE widget_message_id=?', (wmid,)).fetchone():
            raise ApiError(409, 'already_pinned', 'widget is already pinned in Atrium')
          if self._atrium_item_count(c) >= ATRIUM_MAX_ITEMS:
            raise ApiError(409, 'atrium_full', f'Atrium item limit ({ATRIUM_MAX_ITEMS}) reached')
          fid = _resolve_folder_ref(raw_op.get('folder_id'), temp_folders, allow_none=True)
          if fid is not None:
            folder = c.execute('SELECT * FROM atrium_folders WHERE id=?', (fid,)).fetchone()
            if folder is None:
              raise ApiError(404, 'no_atrium_folder', 'folder not found')
            self._check_folder_unlocked(folder, actor_role)
            in_folder = c.execute('SELECT COUNT(*) FROM atrium_items WHERE folder_id=?', (fid,)).fetchone()[0]
            if in_folder >= ATRIUM_MAX_ITEMS_PER_FOLDER:
              raise ApiError(409, 'atrium_full', f'folder item limit ({ATRIUM_MAX_ITEMS_PER_FOLDER}) reached')
          raw_label = raw_op.get('label')
          label = _clean_atrium_text(raw_label, 'label') if raw_label is not None else None
          raw_icon = raw_op.get('icon_ref')
          if raw_icon is None:
            raw_icon = 'auto'
          icon_ref = validate_icon_ref(raw_icon, message_id=wmid, title=wrow['title'], allow_auto=True)
          before_ref = _parse_ref(
            raw_op.get('before'), temp_folders, allow_none=True, allow_folder=(fid is None),
            code='bad_before_target',
          )
          entries = self._container_entries(c, fid)
          if before_ref is not None and before_ref not in entries:
            raise ApiError(422, 'bad_before_target', 'before reference is not in the target container')
          cur = c.execute(
            'INSERT INTO atrium_items(widget_message_id, folder_id, label, icon_ref, sort_key, locked, '
            'pinned_by, pinned_at, updated_by, updated_at) VALUES (?, ?, ?, ?, ?, 0, ?, ?, ?, ?)',
            (wmid, fid, label, icon_ref, ATRIUM_SORT_STEP * (len(entries) + 1), actor_id, now, actor_id, now),
          )
          iid = cur.lastrowid
          new_entries = self._insert_entry(entries, ('item', iid), before_ref)
          self._renumber_container(c, new_entries)
          sk = c.execute('SELECT sort_key FROM atrium_items WHERE id=?', (iid,)).fetchone()[0]
          pending_audits.append((
            'pin', 'item', iid, wmid, None,
            {'id': iid, 'widget_message_id': wmid, 'folder_id': fid, 'label': label, 'icon_ref': icon_ref,
             'sort_key': sk},
          ))

        elif op_name == 'unpin':
          iid = _pos_int(raw_op.get('item_id'), 'bad_atrium_item_id')
          item = c.execute('SELECT * FROM atrium_items WHERE id=?', (iid,)).fetchone()
          if item is None:
            raise ApiError(404, 'no_atrium_item', 'item not found')
          self._check_item_mutable(c, item, actor_id, actor_role)
          old_fid = item['folder_id']
          c.execute('DELETE FROM atrium_items WHERE id=?', (iid,))
          self._renumber_container(c, self._container_entries(c, old_fid))
          pending_audits.append((
            'unpin', 'item', iid, item['widget_message_id'],
            {'id': iid, 'widget_message_id': item['widget_message_id'], 'folder_id': old_fid,
             'label': item['label'], 'icon_ref': item['icon_ref'], 'locked': bool(item['locked'])},
            None,
          ))

        elif op_name == 'move':
          target_kind, target_id = _parse_ref(raw_op.get('target'), temp_folders, allow_none=False,
                                              allow_folder=True, code='bad_atrium_target')
          dest_fid = _resolve_folder_ref(raw_op.get('folder_id'), temp_folders, allow_none=True)
          if target_kind == 'folder':
            if actor_role not in ('owner', 'consul'):
              raise ApiError(403, 'atrium_forbidden', 'only Owner or Consul may reorder folders')
            if dest_fid is not None:
              raise ApiError(422, 'nested_folder_unsupported', 'folders cannot be placed inside folders')
            folder = c.execute('SELECT * FROM atrium_folders WHERE id=?', (target_id,)).fetchone()
            if folder is None:
              raise ApiError(404, 'no_atrium_folder', 'folder not found')
            self._check_folder_unlocked(folder, actor_role)
            before_ref = _parse_ref(raw_op.get('before'), temp_folders, allow_none=True, allow_folder=True,
                                    code='bad_before_target')
            entries = self._container_entries(c, None)
            old_sk = folder['sort_key']
            if before_ref != ('folder', target_id):
              entries = self._insert_entry(entries, ('folder', target_id), before_ref)
              self._renumber_container(c, entries)
            c.execute('UPDATE atrium_folders SET updated_at=? WHERE id=?', (now, target_id))
            new_sk = c.execute('SELECT sort_key FROM atrium_folders WHERE id=?', (target_id,)).fetchone()[0]
            pending_audits.append((
              'move', 'folder', target_id, None,
              {'sort_key': old_sk}, {'sort_key': new_sk},
            ))
          else:
            item = c.execute('SELECT * FROM atrium_items WHERE id=?', (target_id,)).fetchone()
            if item is None:
              raise ApiError(404, 'no_atrium_item', 'item not found')
            self._check_item_mutable(c, item, actor_id, actor_role)
            old_fid = item['folder_id']
            old_sk = item['sort_key']
            if dest_fid is not None:
              dest_folder = c.execute('SELECT * FROM atrium_folders WHERE id=?', (dest_fid,)).fetchone()
              if dest_folder is None:
                raise ApiError(404, 'no_atrium_folder', 'destination folder not found')
              self._check_folder_unlocked(dest_folder, actor_role)
              if dest_fid != old_fid:
                in_folder = c.execute('SELECT COUNT(*) FROM atrium_items WHERE folder_id=?', (dest_fid,)).fetchone()[0]
                if in_folder >= ATRIUM_MAX_ITEMS_PER_FOLDER:
                  raise ApiError(409, 'atrium_full', f'folder item limit ({ATRIUM_MAX_ITEMS_PER_FOLDER}) reached')
            before_ref = _parse_ref(
              raw_op.get('before'), temp_folders, allow_none=True, allow_folder=(dest_fid is None),
              code='bad_before_target',
            )
            if dest_fid != old_fid:
              dest_entries = self._container_entries(c, dest_fid)
              if before_ref is not None and before_ref not in dest_entries:
                raise ApiError(422, 'bad_before_target', 'before reference is not in destination container')
              c.execute(
                'UPDATE atrium_items SET folder_id=?, updated_by=?, updated_at=? WHERE id=?',
                (dest_fid, actor_id, now, target_id),
              )
              self._renumber_container(c, self._container_entries(c, old_fid))
              dest_entries = self._insert_entry(dest_entries, ('item', target_id), before_ref)
              self._renumber_container(c, dest_entries)
            else:
              entries = self._container_entries(c, old_fid)
              if before_ref is not None and before_ref != ('item', target_id) and before_ref not in entries:
                raise ApiError(422, 'bad_before_target', 'before reference is not in container')
              if before_ref != ('item', target_id):
                entries = self._insert_entry(entries, ('item', target_id), before_ref)
                self._renumber_container(c, entries)
              c.execute('UPDATE atrium_items SET updated_by=?, updated_at=? WHERE id=?', (actor_id, now, target_id))
            new_sk = c.execute('SELECT sort_key FROM atrium_items WHERE id=?', (target_id,)).fetchone()[0]
            pending_audits.append((
              'move', 'item', target_id, item['widget_message_id'],
              {'folder_id': old_fid, 'sort_key': old_sk},
              {'folder_id': dest_fid, 'sort_key': new_sk},
            ))

        elif op_name == 'set_label':
          if 'label' not in raw_op:
            raise ApiError(422, 'bad_atrium_label', 'label is required (string or null)')
          iid = _pos_int(raw_op.get('item_id'), 'bad_atrium_item_id')
          item = c.execute('SELECT * FROM atrium_items WHERE id=?', (iid,)).fetchone()
          if item is None:
            raise ApiError(404, 'no_atrium_item', 'item not found')
          self._check_item_mutable(c, item, actor_id, actor_role)
          raw_label = raw_op['label']
          new_label = _clean_atrium_text(raw_label, 'label') if raw_label is not None else None
          old_label = item['label']
          c.execute(
            'UPDATE atrium_items SET label=?, updated_by=?, updated_at=? WHERE id=?',
            (new_label, actor_id, now, iid),
          )
          pending_audits.append((
            'set_label', 'item', iid, item['widget_message_id'],
            {'label': old_label}, {'label': new_label},
          ))

        elif op_name == 'set_icon':
          if 'icon_ref' not in raw_op:
            raise ApiError(422, 'bad_icon_ref', 'icon_ref is required')
          iid = _pos_int(raw_op.get('item_id'), 'bad_atrium_item_id')
          item = c.execute('SELECT * FROM atrium_items WHERE id=?', (iid,)).fetchone()
          if item is None:
            raise ApiError(404, 'no_atrium_item', 'item not found')
          self._check_item_mutable(c, item, actor_id, actor_role)
          w_title = c.execute(
            'SELECT title FROM widget_states WHERE message_id=?', (item['widget_message_id'],)
          ).fetchone()
          title_str = w_title['title'] if w_title else ''
          new_icon = validate_icon_ref(
            raw_op['icon_ref'], message_id=item['widget_message_id'], title=title_str, allow_auto=True,
          )
          old_icon = item['icon_ref']
          c.execute(
            'UPDATE atrium_items SET icon_ref=?, updated_by=?, updated_at=? WHERE id=?',
            (new_icon, actor_id, now, iid),
          )
          pending_audits.append((
            'set_icon', 'item', iid, item['widget_message_id'],
            {'icon_ref': old_icon}, {'icon_ref': new_icon},
          ))

        elif op_name == 'lock':
          if actor_role != 'owner':
            raise ApiError(403, 'owner_only', 'only the Owner may lock or unlock Atrium entries')
          locked = raw_op.get('locked')
          if type(locked) is not bool:
            raise ApiError(422, 'bad_lock_flag', 'locked must be a boolean')
          target_kind, target_id = _parse_ref(raw_op.get('target'), temp_folders, allow_none=False,
                                              allow_folder=True, code='bad_atrium_target')
          if target_kind == 'folder':
            folder = c.execute('SELECT * FROM atrium_folders WHERE id=?', (target_id,)).fetchone()
            if folder is None:
              raise ApiError(404, 'no_atrium_folder', 'folder not found')
            old_locked = bool(folder['locked'])
            c.execute(
              'UPDATE atrium_folders SET locked=?, updated_at=? WHERE id=?',
              (1 if locked else 0, now, target_id),
            )
            pending_audits.append((
              'lock', 'folder', target_id, None,
              {'locked': old_locked}, {'locked': locked},
            ))
          else:
            item = c.execute('SELECT * FROM atrium_items WHERE id=?', (target_id,)).fetchone()
            if item is None:
              raise ApiError(404, 'no_atrium_item', 'item not found')
            old_locked = bool(item['locked'])
            c.execute(
              'UPDATE atrium_items SET locked=?, updated_by=?, updated_at=? WHERE id=?',
              (1 if locked else 0, actor_id, now, target_id),
            )
            pending_audits.append((
              'lock', 'item', target_id, item['widget_message_id'],
              {'locked': old_locked}, {'locked': locked},
            ))

      # Bump meta.atrium_rev exactly once per batch.
      new_rev = current_rev + 1
      c.execute("INSERT OR REPLACE INTO meta(key, value) VALUES ('atrium_rev', ?)", (str(new_rev),))

      # Build the layout response (projected per actor readability) before inserting audit rows.
      full_layout = self._atrium_layout(c)
      result = self._project_layout_for_actor(c, live_actor, actor_role, full_layout)
      resp_json = dumps(result) if client_op_id is not None else None

      for idx, (op_name, t_kind, t_id, wmid, before_obj, after_obj) in enumerate(pending_audits):
        c.execute(
          'INSERT INTO atrium_audit(rev, actor_principal_id, op, target_kind, target_id, '
          'widget_message_id, before_json, after_json, client_op_id, request_hash, response_json, created_at) '
          'VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
          (
            new_rev, actor_id, op_name, t_kind, t_id, wmid,
            dumps(before_obj) if before_obj is not None else None,
            dumps(after_obj) if after_obj is not None else None,
            client_op_id if idx == 0 else None,
            req_hash if idx == 0 else None,
            resp_json if idx == 0 else None,
            now,
          ),
        )

      # Single Owner-only SSE event carrying {rev, count}.
      self.events.append(c, 'atrium', rev=new_rev, count=len(full_layout['items']))

    self.events.notify()
    return result
