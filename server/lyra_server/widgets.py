"""Message widgets. Only the authenticated state read can select a private value."""

import gzip
import hashlib
import io
import json
import math
import os
from pathlib import Path
import re
import sqlite3
import stat
import tempfile
import threading
import time
import unicodedata
import zlib

from .attachments import (
  IMAGE_TYPES,
  WIDGET_GUEST_MAX_BYTES, WIDGET_GUEST_MAX_FILES,
  shell_upload_limit,
)
from .events import ApiError
from .guest_redact import MASK, for_viewer, mask_credentials, reject_secrets
from .guests import (GUEST_CONVS, guest_one_way, guest_widget_edit_reason, human_dm_peer_status, is_active_human,
                     project_widget_chat, require_agent_guest_scope, visible_widget_org_ids, widget_person)
from .progress import GRANTED_CHATS
from .security import LoginThrottle, new_token, token_hash

HTML_LIMIT = 256 * 1024
GZIP_LIMIT = 128 * 1024
DAY = 86400
WIDGET_LEASE_TTL = 180.0
EDIT_FIELDS = frozenset(('public', 'summary', 'title', 'chat'))
EDITOR_LOCK_FIELDS = frozenset(('html', 'upload_id', 'title', 'summary'))
LIVE_ONLY_FIELDS = frozenset((
  'public', 'private_states', 'ended', 'ack_actions', 'reject_actions',
  'chat', 'allow_collab_with_bot', 'allow_guest_audio', 'media_attachment_ids',
))
CTRL_ONLY_FIELDS = frozenset(('ended', 'private_states', 'ack_actions', 'reject_actions', 'allow_collab_with_bot'))
CONTROLLER_FIELDS = frozenset(('ended', 'private_states', 'ack_actions', 'reject_actions', 'upload_id', 'html',
                               'allow_collab_with_bot', 'media_attachment_ids'))
EDITOR_COLUMNS = ('ed.handle AS ed_handle,ed.display_name AS ed_display_name,ed.kind AS ed_kind,'
                  'w.last_edited_by_principal_id,w.last_edited_at,'
                  'w.last_edited_by_kind,w.last_edited_by_bot_token_id,w.last_edited_by_bot_label,')
META = ('mode', 'title', 'summary', 'height_hint', 'rev', 'ended_at', 'updated_at')
RECEIPT = ('id', 'widget_message_id', 'action_message_id', 'action', 'status', 'reason',
           'expected_rev', 'client_action_id', 'applied_rev', 'created_at', 'resolved_at')
BOT_SCOPES = ('read_state', 'write_public', 'write_private', 'checkpoint', 'consume_actions',
              'widget_chat', 'wake_agents', 'escalate_actions', 'audio_source')
BOT_SCOPE_COLS = tuple('scope_' + s for s in BOT_SCOPES)
BOT_FORBIDDEN_FIELDS = frozenset(('html', 'upload_id', 'code_scope', 'bundle_sha256', 'ended', 'allow_guest_audio',
                                  'media_attachment_ids'))
BOT_WAKE_REASONS = frozenset(('your_turn', 'input_needed', 'state_changed'))
BOT_DEFAULT_TTL = 4 * 3600
BOT_AGENT_MAX_TTL = 24 * 3600
BOT_OWNER_MAX_TTL = 7 * DAY
BOT_REPLAY_SCAN_WINDOW = 2000
BOT_MIN_TTL = 60
BOT_OFFLINE_SECONDS = 60.0
WIDGET_PUBLIC_UNAVAILABLE = 'Widget state is not available.'
BOT_LEASE_SECONDS = 30.0
BOT_CLAIM_MAX_WAIT = 25.0
BOT_CLAIM_BATCH = 16
BOT_MAX_ORG_POLLS = 20
BOT_CHECKPOINT_LIMIT = 32 * 1024
BOT_WAKE_RATE_PER_MIN = 6
BOT_WRITE_BURST = 5.0
BOT_WRITE_RATE = 1.0
BOT_ZERO_POLL_MAX = 60
BOT_ZERO_POLL_WINDOW = 10.0
BOT_OFFLINE_REASON = "The widget's bot is offline"
WIDGET_NAME_MAX = 80
WIDGET_RENAME_RATE_PER_MIN = 30
_WIDGET_BIDI_CHARS = frozenset({
  '\u061c', '\u200e', '\u200f',
  '\u202a', '\u202b', '\u202c', '\u202d', '\u202e',
  '\u2066', '\u2067', '\u2068', '\u2069',
})


def _has_forbidden_name_chars(text):
  for ch in text:
    if ch in _WIDGET_BIDI_CHARS or unicodedata.category(ch) in ('Cc', 'Cf', 'Cs'):
      return True
  return False


def _widget_name_norm(text):
  """Idempotent NFKC(casefold(NFKC(s))) normalization with collapsed whitespace."""
  step1 = unicodedata.normalize('NFKC', text).casefold()
  return re.sub(r'\s+', ' ', unicodedata.normalize('NFKC', step1)).strip()


def _widget_search_compact(normalized):
  """Search fallback only. Keep rename uniqueness and literal ranking intact."""
  return re.sub(r'[\s._/\\\-\u2010-\u2015\u00b7]+', '', normalized)


def _widget_search_rank(value, query, compact_query, mask):
  if not value:
    return None
  # A redaction is a hard boundary, not a separator or searchable text.
  parts = mask.text(value).split(MASK) if mask is not None else (value,)
  best = None
  for i, part in enumerate(parts):
    text = _widget_name_norm(part)
    if i == 0 and text.startswith(query):
      return 0 if len(parts) == 1 and text == query else 1
    if query in text:
      best = 2
    elif best is None and compact_query and compact_query in _widget_search_compact(text):
      best = 3                      # below literal hits, so "5.1" is not crowded out by every "51"
  return best


def _clean_widget_name(raw):
  if raw is None:
    return None, None
  if not isinstance(raw, str):
    raise ApiError(422, 'bad_widget_name', 'widget name must be a string or null')
  if _has_forbidden_name_chars(raw):
    raise ApiError(422, 'bad_widget_name', 'widget name contains forbidden control or format characters')
  nfkc = unicodedata.normalize('NFKC', raw)
  if _has_forbidden_name_chars(nfkc):
    raise ApiError(422, 'bad_widget_name', 'widget name contains forbidden control or format characters')
  name = re.sub(r'\s+', ' ', nfkc).strip()
  if not (1 <= len(name) <= WIDGET_NAME_MAX):
    raise ApiError(422, 'bad_widget_name', 'widget name must be 1 to 80 characters')
  reject_secrets(name)
  return name, _widget_name_norm(name)


def _fields(data, allowed):
  if not isinstance(data, dict) or data.keys() - set(allowed.split()):
    raise ApiError(422, 'bad_widget_fields')


def _id(value):
  if type(value) is not int or not 0 < value < 2**63:
    raise ApiError(422, 'bad_widget_id')
  return value


def _text(value, limit, name):
  if (not isinstance(value, str) or not value.strip() or len(value) > limit
      or re.search(r'[\x00\ud800-\udfff]', value)):
    raise ApiError(422, 'bad_' + name)
  reject_secrets(value)
  return value


def _json(value, limit):
  try:
    raw = json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(',', ':'), sort_keys=True)
    if len(raw.encode()) > limit:
      raise ApiError(413, 'widget_state_too_large')
  except (ValueError, TypeError, RecursionError):
    raise ApiError(422, 'bad_widget_json') from None
  reject_secrets(raw)
  return raw


def bundle_path(digest):
  if not re.fullmatch('[a-f0-9]{64}', digest):
    raise ValueError('invalid widget digest')
  return f'widgets/{digest[:2]}/{digest}.html.gz'


def checked_html(data, digest):
  if len(data) > GZIP_LIMIT:
    raise ValueError('invalid bundle size')
  with gzip.GzipFile(fileobj=io.BytesIO(data)) as src:
    raw = src.read(HTML_LIMIT + 1)
  if not raw or len(raw) > HTML_LIMIT or hashlib.sha256(raw).hexdigest() != digest:
    raise ValueError('widget checksum mismatch')
  return raw.decode('utf-8')


def _pack(html):
  if not isinstance(html, str) or not html.strip():
    raise ApiError(422, 'invalid_html')
  try:
    raw = html.encode()
  except UnicodeError:
    raise ApiError(422, 'invalid_html') from None
  if len(raw) > HTML_LIMIT:
    raise ApiError(413, 'widget_html_too_large')
  reject_secrets(html)
  gz = gzip.compress(raw, compresslevel=6, mtime=0)
  if len(gz) > GZIP_LIMIT:
    raise ApiError(413, 'widget_gzip_too_large')
  return hashlib.sha256(raw).hexdigest(), len(raw), gz


def _write_bundle(path, data):
  path.parent.mkdir(mode=0o700, exist_ok=True, parents=True)
  tmp = tempfile.NamedTemporaryFile(dir=path.parent, delete=False)
  try:
    with tmp:
      tmp.write(data)
    os.replace(tmp.name, path)
  finally:
    Path(tmp.name).unlink(missing_ok=True)


def _person_meta(w, prefix, id_col):
  pid = w[id_col]
  if pid is None:
    return None
  return {'id': pid, 'handle': w[prefix + '_handle'], 'display_name': w[prefix + '_display_name'],
          'kind': w[prefix + '_kind']}


def _bot_status(bot, w, now):
  if bot is None:
    return None
  if bot['revoked_at'] is not None:
    return 'expired' if (bot['revoked_reason'] == 'expired' and w is not None and not w['ended']) else None
  if bot['expires_at'] <= now:
    return 'expired'
  ref = bot['last_seen_at'] if bot['last_seen_at'] is not None else bot['created_at']
  if (bot['scope_consume_actions'] or bot['scope_audio_source']) and (now - ref) > BOT_OFFLINE_SECONDS:
    return 'offline'
  return 'active'


def _bot_view(bot, w, now, *, admin=False):
  status = _bot_status(bot, w, now)
  if status is None:
    return None
  if not admin:
    return {'status': status, 'label': bot['label']}
  return {
    'id': bot['id'],
    'label': bot['label'],
    'status': status,
    'delivery_mode': bot['delivery_mode'],
    'expires_at': bot['expires_at'],
    'last_seen_at': bot['last_seen_at'],
    'token_prefix': bot['token_prefix'],
    'scopes': {s: bool(bot['scope_' + s]) for s in BOT_SCOPES},
  }


def _canonical_json(value):
  return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(',', ':'), sort_keys=True)


def _widget_editor_fields(w):
  ed_kind = w['last_edited_by_kind']
  ed_bot_label = w['last_edited_by_bot_label']
  if ed_kind == 'bot':
    bl = ed_bot_label or 'Widget Bot'
    editor = {'kind': 'bot', 'label': bl, 'display_name': bl}
  else:
    editor = _person_meta(w, 'ed', 'last_edited_by_principal_id')
  return dict(
    last_edited_by=editor,
    last_edited_by_kind=ed_kind,
    last_edited_by_bot_label=ed_bot_label,
    last_edited_at=w['last_edited_at'],
  )


def _quiet_count_fields(c, w):
  if not w['quiet_actions']:
    return {}
  n = c.execute(
    "SELECT COUNT(*) FROM widget_actions WHERE widget_message_id=? AND status IN ('pending','applied')",
    (w['message_id'],),
  ).fetchone()[0]
  return {'quiet_action_count': int(n)}


def _bot_event_seq(c, mid):
  return int(c.execute(
    "SELECT COALESCE(MAX(id), 0) FROM widget_bot_events "
    "WHERE widget_message_id=? AND event_kind != 'action_provenance'",
    (mid,),
  ).fetchone()[0])


def _metadata(w, editor):
  controller = None
  if w['controller_principal_id'] is not None:
    controller = dict(id=w['controller_principal_id'], handle=w['handle'], display_name=w['display_name'])
  keys = w.keys()
  oc_id = w['original_creator_principal_id'] if 'original_creator_principal_id' in keys else None
  au_id = w['author_principal_id'] if 'author_principal_id' in keys else None
  au_kind = w['au_kind'] if 'au_kind' in keys else None
  quiet_actions = bool(w['quiet_actions']) if 'quiet_actions' in keys else False
  allow_collab = bool(w['allow_collab_with_bot']) if 'allow_collab_with_bot' in keys else False
  allow_guest_audio = bool(w['allow_guest_audio']) if 'allow_guest_audio' in keys else False
  ed_kind = w['last_edited_by_kind'] if 'last_edited_by_kind' in keys else None
  ed_bot_label = w['last_edited_by_bot_label'] if 'last_edited_by_bot_label' in keys else None
  custom_name = w['custom_name'] if 'custom_name' in keys else None
  ended_reason = w['ended_reason'] if 'ended_reason' in keys else None
  return dict(
    {k: w[k] for k in META},
    custom_name=custom_name,
    display_name=(custom_name if custom_name is not None else w['title']),
    ended=bool(w['ended']),
    ended_reason=ended_reason,
    controller=controller,
    original_creator_principal_id=oc_id,
    author_principal_id=au_id,
    original_creator=_person_meta(w, 'oc', 'original_creator_principal_id') if oc_id is not None else None,
    author=_person_meta(w, 'au', 'author_principal_id') if au_id is not None else None,
    is_guest_author=(au_kind == 'guest'),
    quick_listed=bool(w['quick_listed']) if 'quick_listed' in keys else False,
    quiet_actions=quiet_actions,
    allow_collab_with_bot=allow_collab,
    allow_guest_audio=allow_guest_audio,
    last_edited_by=editor,
    last_edited_by_kind=ed_kind,
    last_edited_by_bot_label=ed_bot_label,
    last_edited_at=w['last_edited_at'],
  )


def _receipt(row, *, bot_label=None):
  if not row:
    return None
  out = {k: row[k] for k in RECEIPT}
  keys = row.keys()
  if 'authority' in keys and row['authority'] == 'guest':
    out['authority'] = 'guest'
  if 'delivery_target' in keys:
    waiting_bot = (row['status'] == 'pending' and row['delivery_target'] == 'bot')
    out['waiting_for_bot'] = waiting_bot
    if waiting_bot and bot_label:
      out['bot_label'] = bot_label
  return out


def _expect(w, data):
  if w['mode'] != 'live':
    raise ApiError(400, 'static_widget')
  if w['ended']:
    raise ApiError(409, 'widget_ended')
  if type(data.get('expected_rev')) is not int:
    raise ApiError(422, 'bad_expected_rev')
  if data['expected_rev'] != w['rev']:
    raise ApiError(409, 'stale_rev', current_rev=w['rev'])


def _chat_body(value):
  return _text(value.strip() if isinstance(value, str) else value, 300, 'widget_chat_body')


def _chat_digest(body):
  return hashlib.sha256(body.encode()).hexdigest() if body is not None else None


class WidgetsMixin:
  def _init_widgets(self):
    self._widget_bot_lock = threading.Lock()
    self._widget_bot_cv = threading.Condition(self._widget_bot_lock)
    self._widget_bot_polls = set()
    self._widget_bot_write_buckets = {}
    self._widget_bot_zero_polls = {}
    self._widget_bot_ip_throttle = LoginThrottle(max_failures=12, window_sec=60, clock=self.now)
    self._widget_rename_rl = LoginThrottle(
      max_failures=WIDGET_RENAME_RATE_PER_MIN, window_sec=60, clock=self.now,
    )
    self._widget_bot_stopping = False
    self._bot_replay_scan_after_id = 0

  def _widget_bot_notify(self):
    with self._widget_bot_lock:
      self._widget_bot_cv.notify_all()

  @staticmethod
  def _active_bot_for_widget(c, mid):
    return c.execute(
      'SELECT * FROM widget_bot_tokens WHERE widget_message_id=? AND revoked_at IS NULL '
      'ORDER BY id DESC LIMIT 1', (mid,),
    ).fetchone()

  @staticmethod
  def _latest_bot_for_widget(c, mid):
    return c.execute(
      'SELECT * FROM widget_bot_tokens WHERE widget_message_id=? ORDER BY id DESC LIMIT 1', (mid,),
    ).fetchone()

  def _widget_row(self, c, mid):
    return c.execute(
      'SELECT ' + EDITOR_COLUMNS + 'w.*, m.conversation_id,m.body,p.handle,p.display_name,'
      'wn.name AS custom_name,'
      'oc.handle AS oc_handle,oc.display_name AS oc_display_name,oc.kind AS oc_kind,'
      'au.handle AS au_handle,au.display_name AS au_display_name,au.kind AS au_kind '
      'FROM widget_states w '
      'JOIN messages m ON m.id=w.message_id '
      'LEFT JOIN widget_names wn ON wn.message_id=w.message_id '
      'LEFT JOIN principals p ON p.id=w.controller_principal_id '
      'LEFT JOIN principals ed ON ed.id=w.last_edited_by_principal_id '
      'LEFT JOIN principals oc ON oc.id=w.original_creator_principal_id '
      'LEFT JOIN principals au ON au.id=w.author_principal_id '
      'WHERE w.message_id=?', (_id(mid),),
    ).fetchone()

  def _conv_writable_for_bot(self, c, cid):
    conv = c.execute('SELECT * FROM conversations WHERE id=?', (cid,)).fetchone()
    if not conv:
      return False
    if conv['project_id'] is not None:
      proj = c.execute('SELECT status FROM projects WHERE id=?', (conv['project_id'],)).fetchone()
      if not proj or proj['status'] == 'archived':
        return False
    if conv['kind'] == 'human_dm':
      peers = c.execute('SELECT p.* FROM conversation_members cm JOIN principals p ON p.id=cm.principal_id '
                        'WHERE cm.conversation_id=?', (cid,)).fetchall()
      if len(peers) != 2 or any(not is_active_human(c, p) for p in peers):
        return False
    elif conv['kind'] == 'agent_guest':
      agent = c.execute("SELECT p.* FROM conversation_members cm JOIN principals p ON p.id=cm.principal_id "
                        "WHERE cm.conversation_id=? AND p.kind='agent'", (cid,)).fetchone()
      guest = c.execute("SELECT p.* FROM conversation_members cm JOIN principals p ON p.id=cm.principal_id "
                        "WHERE cm.conversation_id=? AND p.kind='guest'", (cid,)).fetchone()
      if not agent or not guest:
        return False
      try:
        require_agent_guest_scope(c, agent, guest, existing=True)
      except ApiError:
        return False
    return True

  @staticmethod
  def _bot_action_reject_reason(reason):
    return {
      'expired': 'Widget bot expired',
      'widget_ended': 'Widget ended',
      'bot_offline': BOT_OFFLINE_REASON,
      'replaced': "The widget's bot was replaced",
      'revoked_by_owner': "The widget's bot was revoked",
      'revoked_by_controller': "The widget's bot was revoked",
      'bundle_swapped': "The widget's bundle changed",
      'controller_reassigned': 'Widget controller changed',
      'controller_unavailable': 'Widget controller is unavailable',
      'controller_removed': 'Widget controller left the conversation',
      'issuer_revoked': 'Widget bot issuer is no longer admitted',
      'issuer_removed': 'Widget bot issuer left the conversation',
      'principal_revoked': "The widget's bot was revoked",
      'conversation_archived': 'Conversation archived',
      'conversation_unwritable': 'Conversation is read-only',
      'guest_authored': 'Widget became Guest-authored',
      'widget_deleted': 'Widget deleted',
    }.get(reason, "The widget's bot was revoked")

  def _settle_bot_pending_actions_in_tx(self, c, w, bot_id, now, *, reason):
    mid = w['message_id']
    rows = c.execute(
      "SELECT id FROM widget_actions WHERE widget_message_id=? AND status='pending' "
      "AND (delivery_target='bot' OR claimed_by_bot_id=?)",
      (mid, bot_id),
    ).fetchall()
    rejected = []
    for row in rows:
      receipt = self._resolve_widget_action(c, w, row[0], 'rejected', now, reason=reason)
      self._action_event(c, w, receipt)
      rejected.append(row[0])
    return rejected

  def _cancel_waiting_bot_wakes_in_tx(self, c, bot_id, now, *, reason):
    wake_mids = [r[0] for r in c.execute(
      'SELECT wake_message_id FROM widget_bot_wakes WHERE bot_token_id=? AND wake_message_id IS NOT NULL',
      (bot_id,),
    ).fetchall()]
    for wmid in wake_mids:
      if c.execute(
          "UPDATE message_deliveries SET state='cancelled', state_reason=?, cancelled_at=?, "
          "lease_id=NULL, lease_until=NULL WHERE message_id=? AND state='waiting'",
          (reason, now, wmid),
      ).rowcount:
        self._sync_group_message_state(c, wmid, now)
      else:
        c.execute(
          "UPDATE messages SET state='cancelled', state_reason=?, cancelled_at=?, "
          "lease_id=NULL, lease_until=NULL WHERE id=? AND state='waiting'",
          (reason, now, wmid),
        )

  def _revoke_widget_bot_in_tx(self, c, w, bot, now, *, reason, purge_checkpoint=False, emit_event=True):
    cur = c.execute(
      'UPDATE widget_bot_tokens SET revoked_at=?, revoked_reason=? WHERE id=? AND revoked_at IS NULL',
      (now, reason, bot['id']),
    )
    if cur.rowcount == 0:
      return []
    rejected = []
    if w is not None:
      rejected = self._settle_bot_pending_actions_in_tx(
        c, w, bot['id'], now, reason=self._bot_action_reject_reason(reason),
      )
      if purge_checkpoint or reason == 'widget_ended':
        c.execute('DELETE FROM widget_bot_checkpoints WHERE widget_message_id=?', (w['message_id'],))
      if reason in ('widget_ended', 'conversation_archived', 'principal_revoked', 'controller_reassigned',
                    'controller_removed', 'conversation_unwritable', 'guest_authored'):
        self._cancel_waiting_bot_wakes_in_tx(c, bot['id'], now, reason=self._bot_action_reject_reason(reason))
      c.execute(
        'INSERT INTO widget_bot_events(widget_message_id,bot_token_id,bot_label,event_kind,detail_json,created_at) '
        'VALUES(?,?,?,?,?,?)',
        (w['message_id'], bot['id'], bot['label'], 'revoked',
         json.dumps({'reason': reason, 'rejected_actions': rejected}), now),
      )
      dropped_audio = self._drop_audio_sessions_for_bot(bot['id'], reason=reason, record=False)
      if dropped_audio:
        self._record_audio_audits_in_tx(c, dropped_audio, now)
      if emit_event:
        bot_proj = {'status': 'expired', 'label': bot['label']} if (reason == 'expired' and not w['ended']) else None
        self.events.append(
          c, 'widget', conversation_id=w['conversation_id'], message_id=w['message_id'],
          rev=w['rev'], ended=bool(w['ended']), summary=w['summary'], bundle_sha256=w['bundle_sha256'],
          acked_actions=[], rejected_actions=rejected,
          author_principal_id=w['author_principal_id'], is_guest_author=(w['au_kind'] == 'guest'),
          **_widget_editor_fields(w),
          **_quiet_count_fields(c, w),
          bot_event_seq=_bot_event_seq(c, w['message_id']),
          bot_lifecycle=True,
          bot=bot_proj, quiet_actions=bool(w['quiet_actions']),
          allow_collab_with_bot=bool(w['allow_collab_with_bot']),
        )
    return rejected

  def _revoke_widget_bots_for_principal_in_tx(self, c, pid, now, *, reason='principal_revoked'):
    bots = c.execute(
      'SELECT * FROM widget_bot_tokens WHERE revoked_at IS NULL '
      'AND (controller_principal_id=? OR issued_by=?)',
      (pid, pid),
    ).fetchall()
    for bot in bots:
      w = self._widget_row(c, bot['widget_message_id'])
      self._revoke_widget_bot_in_tx(c, w, bot, now, reason=reason)

  def _revoke_widget_bots_for_removed_members_in_tx(self, c, cid, removed_ids, now):
    if not removed_ids:
      return
    marks = ','.join('?' * len(removed_ids))
    bots = c.execute(
      'SELECT bt.* FROM widget_bot_tokens bt JOIN messages m ON m.id=bt.widget_message_id '
      f'WHERE bt.revoked_at IS NULL AND m.conversation_id=? '
      f'AND (bt.controller_principal_id IN ({marks}) OR bt.issued_by IN ({marks}))',
      (cid, *removed_ids, *removed_ids),
    ).fetchall()
    removed_set = set(removed_ids)
    for bot in bots:
      w = self._widget_row(c, bot['widget_message_id'])
      reason = 'controller_removed' if bot['controller_principal_id'] in removed_set else 'issuer_removed'
      self._revoke_widget_bot_in_tx(c, w, bot, now, reason=reason)

  def _revoke_widget_bots_for_project_in_tx(self, c, project_id, now, *, reason='conversation_archived'):
    bots = c.execute(
      'SELECT bt.* FROM widget_bot_tokens bt '
      'JOIN messages m ON m.id=bt.widget_message_id '
      'JOIN conversations cv ON cv.id=m.conversation_id '
      'WHERE bt.revoked_at IS NULL AND cv.project_id=?',
      (project_id,),
    ).fetchall()
    for bot in bots:
      w = self._widget_row(c, bot['widget_message_id'])
      self._revoke_widget_bot_in_tx(c, w, bot, now, reason=reason)

  def _bot_liveness_failure_reason(self, c, bot, w, now):
    if w is None:
      return 'widget_deleted'
    if bot['expires_at'] <= now:
      return 'expired'
    if w['mode'] != 'live' or w['ended']:
      return 'widget_ended'
    if w['au_kind'] == 'guest':
      return 'guest_authored'
    if w['controller_principal_id'] != bot['controller_principal_id']:
      return 'controller_reassigned'
    if not self._admitted_agent_member(c, w['conversation_id'], w['controller_principal_id']):
      return 'controller_unavailable'
    issuer = self._principal(c, bot['issued_by'])
    if not issuer or issuer['status'] != 'admitted':
      return 'issuer_revoked'
    if issuer['kind'] == 'agent' and not self._is_member(c, w['conversation_id'], issuer['id']):
      return 'issuer_removed'
    if not self._conv_writable_for_bot(c, w['conversation_id']):
      return 'conversation_unwritable'
    return None

  def _ensure_bot_live(self, bot_id, *, expected_mid=None, require_scope=None):
    now = self.now()
    revoked = False
    err = None
    bot_dict = None
    with self.db.tx() as c:
      bot = c.execute('SELECT * FROM widget_bot_tokens WHERE id=?', (bot_id,)).fetchone()
      if not bot or bot['revoked_at'] is not None:
        err = ApiError(401, 'invalid_bot_token', 'invalid or revoked widget bot token')
      else:
        w = self._widget_row(c, bot['widget_message_id'])
        reason = self._bot_liveness_failure_reason(c, bot, w, now)
        if reason is not None:
          self._revoke_widget_bot_in_tx(c, w, bot, now, reason=reason, purge_checkpoint=(reason == 'widget_ended'))
          revoked = True
          err = ApiError(401, 'invalid_bot_token', 'widget bot token is no longer active')
        else:
          bot_dict = dict(bot)
    if revoked:
      self.events.notify()
      self._widget_bot_notify()
    if err is not None:
      raise err
    if expected_mid is not None and int(expected_mid) != bot_dict['widget_message_id']:
      raise ApiError(403, 'bot_widget_mismatch', 'widget bot credential is bound to a different widget')
    if require_scope is not None and not bot_dict.get('scope_' + require_scope):
      raise ApiError(403, 'bot_scope_missing', f'widget bot lacks required scope: {require_scope}',
                     scope=require_scope)
    return bot_dict

  def _check_bot_live_in_tx(self, c, bot_id, mid, now):
    cur_bot = c.execute('SELECT * FROM widget_bot_tokens WHERE id=?', (bot_id,)).fetchone()
    if not cur_bot or cur_bot['revoked_at'] is not None:
      return None, None, False
    w = self._widget_row(c, mid)
    reason = self._bot_liveness_failure_reason(c, cur_bot, w, now)
    if reason is not None:
      self._revoke_widget_bot_in_tx(c, w, cur_bot, now, reason=reason, purge_checkpoint=(reason == 'widget_ended'))
      return None, None, True
    return cur_bot, w, False

  def _touch_bot_seen_in_tx(self, c, w, cur_bot, now, *, emit_reconnect=True):
    was_offline = (_bot_status(cur_bot, w, now) == 'offline')
    c.execute('UPDATE widget_bot_tokens SET last_seen_at=? WHERE id=?', (now, cur_bot['id']))
    if was_offline and emit_reconnect:
      c.execute(
        'INSERT INTO widget_bot_events(widget_message_id,bot_token_id,bot_label,event_kind,detail_json,created_at) '
        'VALUES(?,?,?,?,?,?)',
        (w['message_id'], cur_bot['id'], cur_bot['label'], 'reconnected', '{}', now),
      )
      self.events.append(
        c, 'widget', conversation_id=w['conversation_id'], message_id=w['message_id'],
        rev=w['rev'], ended=bool(w['ended']), summary=w['summary'], bundle_sha256=w['bundle_sha256'],
        acked_actions=[], rejected_actions=[],
        author_principal_id=w['author_principal_id'], is_guest_author=(w['au_kind'] == 'guest'),
        **_widget_editor_fields(w),
        **_quiet_count_fields(c, w),
        bot_event_seq=_bot_event_seq(c, w['message_id']),
        bot_lifecycle=True,
        bot={'status': 'active', 'label': cur_bot['label']},
        quiet_actions=bool(w['quiet_actions']), allow_collab_with_bot=bool(w['allow_collab_with_bot']),
      )
      return True
    return False

  def _charge_bot_write(self, mid):
    now = self.now()
    with self._widget_bot_lock:
      tokens, last_ts = self._widget_bot_write_buckets.get(mid, (BOT_WRITE_BURST, now))
      tokens = min(BOT_WRITE_BURST, tokens + max(0.0, now - last_ts) * BOT_WRITE_RATE)
      if tokens < 1.0:
        raise ApiError(429, 'bot_write_rate', 'widget bot write rate limit exceeded',
                       retry_after=max(1, math.ceil(1.0 - tokens)))
      self._widget_bot_write_buckets[mid] = (tokens - 1.0, now)

  def _charge_zero_wait_poll(self, bot_id):
    now = self.now()
    with self._widget_bot_lock:
      hist = [t for t in self._widget_bot_zero_polls.get(bot_id, []) if now - t < BOT_ZERO_POLL_WINDOW]
      if len(hist) >= BOT_ZERO_POLL_MAX:
        raise ApiError(429, 'bot_poll_rate', 'too many immediate claim polls', retry_after=2)
      hist.append(now)
      self._widget_bot_zero_polls[bot_id] = hist

  def _convert_bot_action_to_controller_in_tx(self, c, w, a, now, *, source='widget_action',
                                              require_wake=True):
    mid, cid, ctrl = w['message_id'], w['conversation_id'], w['controller_principal_id']
    if not self._admitted_agent_member(c, cid, ctrl):
      if require_wake:
        raise ApiError(409, 'controller_unavailable')
      receipt = self._resolve_widget_action(c, w, a['id'], 'rejected', now,
                                            reason='Widget controller is unavailable')
      self._action_event(c, w, receipt)
      return receipt, False
    guest_authority = (a['authority'] == 'guest' or w['au_kind'] == 'guest')
    if guest_authority and not self._controller_supports_guest_widgets(c, ctrl, now):
      if require_wake:
        raise ApiError(409, 'controller_unavailable')
      receipt = self._resolve_widget_action(c, w, a['id'], 'rejected', now,
                                            reason='Widget controller is unavailable')
      self._action_event(c, w, receipt)
      return receipt, False
    actor_p = self._principal(c, a['actor_principal_id'])
    if not actor_p or actor_p['status'] != 'admitted':
      if require_wake:
        raise ApiError(403, 'not_member')
      receipt = self._resolve_widget_action(c, w, a['id'], 'rejected', now,
                                            reason='Action actor is unavailable')
      self._action_event(c, w, receipt)
      return receipt, False
    if actor_p['kind'] == 'guest' and not self.guest_can_wake(c, actor_p['id'], cid, ctrl):
      if require_wake:
        raise ApiError(403, 'guest_agent_disabled')
      receipt = self._resolve_widget_action(c, w, a['id'], 'rejected', now,
                                            reason='Agent wakeup permission revoked')
      self._action_event(c, w, receipt)
      return receipt, False
    if guest_authority:
      prov = self._load_action_provenance_in_tx(c, mid, a['id'])
      if prov is None and a['authority'] == 'guest' and actor_p['kind'] != 'guest' and w['au_kind'] != 'guest':
        if require_wake:
          raise ApiError(403, 'guest_agent_disabled')
        receipt = self._resolve_widget_action(c, w, a['id'], 'rejected', now,
                                              reason='Agent wakeup permission revoked')
        self._action_event(c, w, receipt)
        return receipt, False
      stored_origins = set(prov['guest_origins']) if prov is not None else set()
      stored_wake_revs = set(prov['wake_revs']) if prov is not None else set()
      live_origins = self._widget_guest_origins_in_tx(
        c, w, bot_id=a['claimed_by_bot_id'], revs={w['rev'], a['expected_rev'], *stored_wake_revs},
      )
      for gid in sorted(stored_origins | live_origins):
        if not self.guest_can_wake(c, gid, cid, ctrl):
          if require_wake:
            raise ApiError(403, 'guest_agent_disabled')
          receipt = self._resolve_widget_action(c, w, a['id'], 'rejected', now,
                                                reason='Agent wakeup permission revoked')
          self._action_event(c, w, receipt)
          return receipt, False
    eff_authority = ('guest' if (actor_p['kind'] == 'guest' or guest_authority) else None)
    if a['quiet']:
      body = f"Widget #{mid} quiet action #{a['id']} at rev {a['expected_rev']}"
    else:
      body = f"Widget #{mid} action {a['id']} from principal {a['actor_principal_id']} at rev {a['expected_rev']}: {a['action']}"
    eff_source = 'guest_api' if actor_p['kind'] == 'guest' else 'human'
    msg = c.execute(
      'INSERT INTO messages(conversation_id,sender_id,recipient_id,body,mode,priority,state,created_at,'
      "message_kind,widget_message_id,source) VALUES(?,?,?,?,'queue',0,'waiting',?,'widget_action',?,?)",
      (cid, a['actor_principal_id'], ctrl, body, now, mid, eff_source),
    ).lastrowid
    c.execute(
      "UPDATE widget_actions SET delivery_target='controller',claimed_by_bot_id=NULL,lease_until=NULL,"
      'action_message_id=?,authority=? WHERE id=?',
      (msg, eff_authority, a['id']),
    )
    c.execute('INSERT INTO message_deliveries(message_id,recipient_id,created_at) VALUES(?,?,?)', (msg, ctrl, now))
    updated = c.execute('SELECT * FROM widget_actions WHERE id=?', (a['id'],)).fetchone()
    receipt = _receipt(updated)
    self._action_event(c, w, receipt)
    return receipt, True

  def _widget_views(self, rows, viewer, c):
    """Batch widgets, visible guest editors and receipts without reading private state."""
    out = {}
    pid = viewer['id'] if viewer is not None else None
    is_owner = viewer is not None and (viewer['kind'] if 'kind' in viewer.keys() else None) == 'owner'
    now = self.now()
    widgets = self._batched(
        'SELECT ' + EDITOR_COLUMNS + 'w.message_id,w.bundle_sha256,w.controller_principal_id,w.ended,w.ended_reason,'
        'w.original_creator_principal_id,w.author_principal_id,w.created_via_token,w.quiet_actions,w.allow_collab_with_bot,w.allow_guest_audio,w.quick_listed,'
        + ','.join('w.' + k for k in META) + ',m.conversation_id,cv.kind AS conv_kind,wn.name AS custom_name,'
        'p.handle,p.display_name,'
        'oc.handle AS oc_handle,oc.display_name AS oc_display_name,oc.kind AS oc_kind,'
        'au.handle AS au_handle,au.display_name AS au_display_name,au.kind AS au_kind,'
        's.principal_id AS mine,'
        + ','.join('a.' + k for k in RECEIPT) + ',a.authority,a.delivery_target FROM widget_states w '
        'JOIN messages m ON m.id=w.message_id '
        'JOIN conversations cv ON cv.id=m.conversation_id '
        'LEFT JOIN widget_names wn ON wn.message_id=w.message_id '
        'LEFT JOIN principals p ON p.id=w.controller_principal_id '
        'LEFT JOIN principals ed ON ed.id=w.last_edited_by_principal_id '
        'LEFT JOIN principals oc ON oc.id=w.original_creator_principal_id '
        'LEFT JOIN principals au ON au.id=w.author_principal_id '
        'LEFT JOIN widget_private_states s ON s.message_id=w.message_id AND s.principal_id=? '
        'LEFT JOIN widget_actions a ON a.id=(SELECT id FROM widget_actions '
        'WHERE widget_message_id=w.message_id AND actor_principal_id=? ORDER BY id DESC LIMIT 1) '
        'WHERE w.message_id IN ({marks})',
        [i for i, m in rows.items() if m['message_kind'] == 'widget'], head=(pid, pid), c=c)
    widget_ids = [w['message_id'] for w in widgets]
    bot_by_mid = {}
    for b in self._batched(
        'SELECT * FROM widget_bot_tokens bt WHERE bt.id IN ('
        'SELECT MAX(id) FROM widget_bot_tokens WHERE widget_message_id IN ({marks}) GROUP BY widget_message_id)',
        widget_ids, c=c):
      bot_by_mid[b['widget_message_id']] = b
    quiet_counts = {}
    quiet_mids = [w['message_id'] for w in widgets if w['quiet_actions']]
    for qrow in self._batched(
        "SELECT widget_message_id, COUNT(*) AS n FROM widget_actions "
        "WHERE widget_message_id IN ({marks}) AND status IN ('pending','applied') GROUP BY widget_message_id",
        quiet_mids, c=c):
      quiet_counts[qrow['widget_message_id']] = int(qrow['n'])
    bot_event_seqs = {}
    for srow in self._batched(
        'SELECT widget_message_id, MAX(id) AS seq FROM widget_bot_events '
        "WHERE widget_message_id IN ({marks}) AND event_kind != 'action_provenance' GROUP BY widget_message_id",
        widget_ids, c=c):
      bot_event_seqs[srow['widget_message_id']] = int(srow['seq'])
    media_ids_by_mid = {}
    for mrow in self._batched(
        'SELECT widget_message_id, attachment_id FROM widget_attachments '
        'WHERE widget_message_id IN ({marks}) ORDER BY widget_message_id, position, attachment_id',
        widget_ids, c=c):
      media_ids_by_mid.setdefault(mrow['widget_message_id'], []).append(int(mrow['attachment_id']))
    guest = for_viewer(self.db, viewer) is not None
    if guest:
      # Check current membership once per page, including historical editors.
      org_ids = [w['last_edited_by_principal_id'] for w in widgets
                 if w['last_edited_by_kind'] != 'bot' and w['ed_kind'] in ('agent', 'owner')]
      peers = [w['last_edited_by_principal_id'] for w in widgets
               if w['last_edited_by_kind'] != 'bot' and w['ed_kind'] == 'guest'
               and w['last_edited_by_principal_id'] != pid]
      visible = {pid}
      if peers or org_ids:
        with self.db.read() as snapshot:
          visible.update(visible_widget_org_ids(c or snapshot, pid, org_ids))
          visible.update(k for k, scopes in self._shared_scopes_map(c or snapshot, viewer, peers).items() if scopes)
    agent = viewer is not None and 'kind' in viewer.keys() and viewer['kind'] == 'agent'
    joined = set()
    if agent and widget_ids:
      joined = {r[0] for r in self._batched(
        'SELECT m.id FROM messages m JOIN conversation_members cm ON cm.conversation_id=m.conversation_id '
        "JOIN conversations cv ON cv.id=m.conversation_id AND cv.kind!='human_dm' "
        'WHERE cm.principal_id=? AND m.id IN ({marks})', widget_ids, head=(pid,), c=c)}
    rename_cache = {}
    list_cache = {}
    caps_cache = {}
    if pid is not None and widgets:
      with self.db.read() as snapshot:
        conn = c or snapshot
        live_viewer = self._principal(conn, pid)
        viewer_ok = bool(live_viewer and live_viewer['status'] == 'admitted')
        viewer_default = viewer_ok and self._is_default_widget_editor(live_viewer)
        access_cache = {}
        guest_reason_cache = {}
        collab_by_mid = {}
        if viewer_ok and not viewer_default:
          for crow in self._batched(
              'SELECT message_id, principal_id, effect, scope FROM widget_collaborators '
              'WHERE message_id IN ({marks}) AND (principal_id=? OR principal_id IS NULL) '
              'ORDER BY principal_id IS NULL',
              widget_ids, tail=(pid,), c=conn):
            collab_by_mid.setdefault(crow['message_id'], crow)
        for w in widgets:
          cid = w['conversation_id']
          mid = w['message_id']
          if cid not in rename_cache:
            rename_cache[cid] = self._can_rename_widget_in_conv(conn, live_viewer, cid, w['conv_kind'])
            list_cache[cid] = self._can_quick_list_in_conv(conn, live_viewer, cid, w['conv_kind'])
          if not viewer_ok:
            caps_cache[mid] = (False, False, False)
            continue
          if cid not in access_cache:
            try:
              self._widget_access(conn, viewer, cid, post=True)
              access_cache[cid] = True
            except ApiError as exc:
              if exc.status in (403, 409):
                access_cache[cid] = False
              else:
                raise
          if not access_cache[cid]:
            can_s, can_c = False, False
          elif w['mode'] == 'static':
            if live_viewer['kind'] == 'guest':
              can_s, can_c = False, False
            elif viewer_default or (live_viewer['kind'] in ('owner', 'agent') and w['original_creator_principal_id'] == pid):
              can_s, can_c = False, True
            else:
              can_s, can_c = False, False
          elif w['ended']:
            can_s, can_c = False, False
          elif viewer_default or pid == w['controller_principal_id']:
            can_s, can_c = True, True
          else:
            if live_viewer['kind'] == 'guest':
              if cid not in guest_reason_cache:
                guest_reason_cache[cid] = guest_widget_edit_reason(conn, viewer, cid)
              blocked = bool(guest_reason_cache[cid])
            else:
              blocked = False
            crow = None if blocked else collab_by_mid.get(mid)
            if crow is None or crow['effect'] != 'allow':
              can_s, can_c = False, False
            elif live_viewer['kind'] == 'guest':
              can_s, can_c = True, False
            else:
              can_s, can_c = True, (crow['scope'] == 'code' and crow['principal_id'] is not None)
          can_r = self._widget_reopen_check(conn, viewer, w, raise_err=False)[0] if (w['mode'] == 'live' and w['ended']) else False
          caps_cache[mid] = (can_s, can_c, can_r)
    for w in widgets:
      mid = w['message_id']
      cid = w['conversation_id']
      spectator = agent and mid not in joined
      if w['last_edited_by_kind'] == 'bot':
        bl = w['last_edited_by_bot_label'] or 'Widget Bot'
        editor = {'kind': 'bot', 'label': bl, 'display_name': bl}
      else:
        editor = _person_meta(w, 'ed', 'last_edited_by_principal_id')
        if guest and editor and editor['id'] not in visible:
          editor = {'display_name': 'Member'}
      has_private = not spectator and w['au_kind'] != 'guest' and w['mine'] is not None
      bot_row = bot_by_mid.get(mid)
      admin_view = is_owner or (not spectator and pid is not None and pid == w['controller_principal_id'])
      bot_proj = _bot_view(bot_row, w, now, admin=admin_view)
      bot_label = bot_proj['label'] if bot_proj else None
      rec = _receipt(w, bot_label=bot_label) if w['id'] and not spectator else None
      can_s, can_c, can_r = caps_cache.get(mid, (False, False, False))
      wv = dict(_metadata(w, editor), bundle_sha256=w['bundle_sha256'],
                has_private=has_private, pending_action=rec, bot=bot_proj,
                bot_event_seq=bot_event_seqs.get(mid, 0),
                media_ids=media_ids_by_mid.get(mid, []),
                can_rename=rename_cache.get(cid, False),
                can_quick_list=w['mode'] == 'static' and list_cache.get(cid, False),
                can_edit_state=can_s, can_edit_code=can_c,
                can_edit=(can_s or can_c), can_reopen=can_r)
      if w['quiet_actions']:
        wv['quiet_action_count'] = quiet_counts.get(mid, 0)
        wv['my_last_action'] = rec
      out[mid] = {'widget': wv}
    action_msg_ids = [i for i, m in rows.items() if m['message_kind'] == 'widget_action']
    for a in self._batched(
        'SELECT a.id,a.action_message_id,a.widget_message_id,a.action,a.status,a.reason,a.created_at,'
        'a.authority,a.quiet,a.actor_principal_id,ws.controller_principal_id,'
        'p.id AS actor,p.handle,p.display_name FROM widget_actions a '
        'JOIN widget_states ws ON ws.message_id=a.widget_message_id '
        'JOIN principals p ON p.id=a.actor_principal_id '
        'WHERE a.action_message_id IN ({marks})',
        action_msg_ids, c=c):
      can_see_detail = (not a['quiet']) or (pid is not None and pid in (a['controller_principal_id'], a['actor_principal_id']))
      if can_see_detail:
        audit = {k: a[k] for k in ('id', 'widget_message_id', 'action', 'status', 'reason', 'created_at')}
        audit['actor'] = dict(id=a['actor'], handle=a['handle'], display_name=a['display_name'])
      else:
        audit = dict(id=a['id'], widget_message_id=a['widget_message_id'], status=a['status'],
                     created_at=a['created_at'], quiet=True)
      if a['authority'] == 'guest':
        audit['authority'] = 'guest'
        out[a['action_message_id']] = dict(widget_action=audit, widget_message_id=a['widget_message_id'],
                                           authority='guest')
      else:
        out[a['action_message_id']] = dict(widget_action=audit, widget_message_id=a['widget_message_id'])
    for wb in self._batched(
        'SELECT wb.*, m.conversation_id, ws.summary '
        'FROM widget_bot_wakes wb JOIN messages m ON m.id=wb.widget_message_id '
        'JOIN widget_states ws ON ws.message_id=wb.widget_message_id '
        'WHERE wb.wake_message_id IN ({marks})',
        action_msg_ids, c=c):
      out[wb['wake_message_id']] = {
        'widget_message_id': wb['widget_message_id'],
        'authority': 'guest',
        'widget_bot_wake': {
          'id': wb['id'],
          'widget_message_id': wb['widget_message_id'],
          'conversation_id': wb['conversation_id'],
          'rev': wb['rev'],
          'bot_id': wb['bot_token_id'],
          'bot_label': wb['bot_label'],
          'reason': wb['reason'],
          'summary': wb['summary'],
        },
      }
    return out

  def _widget_access(self, c, actor, cid, *, post=False, include_all=False):
    _id(cid)
    user = self._principal(c, actor['id'])
    if not user or user['status'] != 'admitted' or (user['kind'] == 'guest' and not is_active_human(c, user)):
      raise ApiError(403, 'not_member')
    if post and ('shell_session_hash' in actor.keys() or 'guest_digest' in actor.keys()):
      self.require_guest_post_chat(c, actor, cid)
    elif 'shell_session_hash' in actor.keys():
      self.guest_shell_session_now(c, actor)
    elif 'guest_digest' in actor.keys():
      self.guest_ceiling_now(c, actor)
    conv = c.execute('SELECT * FROM conversations WHERE id=?', (cid,)).fetchone()
    if not conv or not (self._can_chat(c, cid, user)
                        or self._can_observe(c, user, conv['kind'], include_all and not post)):
      raise ApiError(403, 'not_member')
    if post:
      if conv['project_id'] is not None:
        proj = c.execute('SELECT status FROM projects WHERE id=?', (conv['project_id'],)).fetchone()
        if not proj or proj['status'] == 'archived':
          raise ApiError(403, 'conversation_archived', 'conversation is archived')
      if user['kind'] == 'guest' and conv['kind'] == 'agent_guest':
        raise guest_one_way()
      if conv['kind'] == 'human_dm':
        peer = c.execute('SELECT p.* FROM conversation_members cm JOIN principals p ON p.id=cm.principal_id '
                         'WHERE cm.conversation_id=? AND p.id!=?', (cid, user['id'])).fetchone()
        if not human_dm_peer_status(c, user, peer)[0]:
          raise ApiError(403, 'peer_inactive')
      if user['kind'] == 'agent' and conv['kind'] == 'agent_guest':
        other = c.execute("SELECT p.* FROM conversation_members cm JOIN principals p ON p.id=cm.principal_id "
                          "WHERE cm.conversation_id=? AND p.kind='guest'", (cid,)).fetchone()
        require_agent_guest_scope(c, user, other, existing=True)
    return conv

  def _can_rename_widget_in_conv(self, c, live_viewer, cid, conv_kind):
    if not live_viewer or live_viewer['status'] != 'admitted':
      return False
    if live_viewer['kind'] == 'owner':
      return conv_kind != 'human_dm' or self._is_member(c, cid, live_viewer['id'])
    if live_viewer['kind'] == 'agent' and live_viewer['role'] in ('consul', 'senator'):
      return bool(self._can_chat(c, cid, live_viewer))
    return False

  def _can_quick_list_in_conv(self, c, live_viewer, cid, conv_kind):
    """Who chooses the static widgets in a chat's Widgets list: the Owner, as for names, and every agent in the chat."""
    if live_viewer and live_viewer['status'] == 'admitted' and live_viewer['kind'] == 'agent':
      return bool(self._can_chat(c, cid, live_viewer))
    return self._can_rename_widget_in_conv(c, live_viewer, cid, conv_kind)

  def _widget(self, c, actor, mid, *, post=False, controller=False, include_all=False):
    w = c.execute('SELECT ' + EDITOR_COLUMNS + 'w.*, m.conversation_id,m.sender_id AS msg_sender_id,m.body,m.state AS msg_state,cv.kind AS conv_kind,'
                  'wn.name AS custom_name,p.handle,p.display_name,'
                  'oc.handle AS oc_handle,oc.display_name AS oc_display_name,oc.kind AS oc_kind,'
                  'au.handle AS au_handle,au.display_name AS au_display_name,au.kind AS au_kind '
                  'FROM widget_states w '
                  'JOIN messages m ON m.id=w.message_id '
                  'JOIN conversations cv ON cv.id=m.conversation_id '
                  'LEFT JOIN widget_names wn ON wn.message_id=w.message_id '
                  'LEFT JOIN principals p ON p.id=w.controller_principal_id '
                  'LEFT JOIN principals ed ON ed.id=w.last_edited_by_principal_id '
                  'LEFT JOIN principals oc ON oc.id=w.original_creator_principal_id '
                  'LEFT JOIN principals au ON au.id=w.author_principal_id '
                  'WHERE w.message_id=?', (_id(mid),)).fetchone()
    if not w:
      raise ApiError(404, 'no_widget')
    self._widget_access(c, actor, w['conversation_id'], post=post, include_all=include_all and not controller)
    if controller:
      if w['mode'] != 'live':
        raise ApiError(400, 'static_widget')
      if actor['id'] != w['controller_principal_id']:
        raise ApiError(403, 'not_controller')
    return w

  @staticmethod
  def _check_widget_upload_limits(c, actor, now, *, pending):
    # All uploads count toward the rate, even ones bound immediately by inline sends.
    recent, active = c.execute(
      'SELECT sum(created_at>?), sum(bound_message_id IS NULL AND expires_at>?) FROM widget_uploads '
      'WHERE uploader_principal_id=? AND (created_at>? OR (bound_message_id IS NULL AND expires_at>?))',
      (now - 60, now, actor['id'], now - 60, now)).fetchone()
    if (recent or 0) >= 5:
      raise ApiError(429, 'widget_upload_rate', retry_after=60)
    if pending and (active or 0) >= 10:
      raise ApiError(429, 'pending_widget_limit')

  def _upload_widget(self, c, actor, cid, packed, now):
    sha, size, data = packed
    rel = bundle_path(sha)
    path = self.settings.attachments_path / rel
    bundle = c.execute('SELECT * FROM widget_bundles WHERE sha256=?', (sha,)).fetchone()
    if not bundle or not path.is_file() or path.stat().st_size != bundle['gz_bytes']:
      _write_bundle(path, data)
      c.execute('INSERT INTO widget_bundles(sha256,storage_path,raw_bytes,gz_bytes,created_at) VALUES(?,?,?,?,?) '
                'ON CONFLICT(sha256) DO UPDATE SET gz_bytes=excluded.gz_bytes', (sha, rel, size, len(data), now))
    uid = c.execute('INSERT INTO widget_uploads(sha256,conversation_id,uploader_principal_id,expires_at,created_at) '
                    'VALUES(?,?,?,?,?)', (sha, cid, actor['id'], now + DAY, now)).lastrowid
    return dict(upload_id=uid, sha256=sha, raw_bytes=size, gz_bytes=path.stat().st_size)

  def upload_widget(self, actor, cid, data):
    _fields(data, 'html')
    packed = _pack(data.get('html'))
    with self.db.tx() as c:
      self._widget_access(c, actor, cid, post=True)
      now = self.now()
      self._check_widget_upload_limits(c, actor, now, pending=True)
      return self._upload_widget(c, actor, cid, packed, now)

  def _pending_widget_sha(self, c, actor, cid, uid, now):
    row = c.execute('SELECT sha256 FROM widget_uploads WHERE id=? AND uploader_principal_id=? '
                    'AND conversation_id=? AND bound_message_id IS NULL AND expires_at>?',
                    (uid, actor['id'], cid, now)).fetchone()
    if not row:
      raise ApiError(422, 'invalid_widget_upload')
    try:
      with (self.settings.attachments_path / bundle_path(row[0])).open('rb') as stream:
        checked_html(stream.read(GZIP_LIMIT + 1), row[0])
    except (ValueError, OSError, EOFError, zlib.error):
      raise ApiError(422, 'invalid_widget_upload') from None
    return row[0]

  def _bind_widget_upload(self, c, actor, cid, mid, uid, packed, now):
    if packed:
      uid = self._upload_widget(c, actor, cid, packed, now)['upload_id']
    # A message has exactly one active binding. Retire its former upload without
    # making it reusable or losing recent rate accounting. Other cards keep their own rows.
    c.execute('UPDATE widget_uploads SET bound_message_id=NULL, expires_at=0 WHERE bound_message_id=?', (mid,))
    c.execute('UPDATE widget_uploads SET bound_message_id=? WHERE id=?', (mid, uid))

  def sweep_widget_uploads(self, c, now):
    c.execute('DELETE FROM widget_chat_receipts WHERE action_id IS NULL AND created_at<=?', (now - 3600,))
    c.execute('DELETE FROM widget_uploads WHERE bound_message_id IS NULL AND expires_at<=? AND created_at<=?',
              (now, now - 60))
    for row in c.execute('SELECT sha256 FROM widget_bundles b WHERE created_at<=? '
                         'AND NOT EXISTS (SELECT 1 FROM widget_uploads WHERE sha256=b.sha256) '
                         'AND NOT EXISTS (SELECT 1 FROM widget_states WHERE bundle_sha256=b.sha256) '
                         'AND NOT EXISTS (SELECT 1 FROM widget_shares WHERE bundle_sha256=b.sha256) '
                         'AND NOT EXISTS (SELECT 1 FROM widget_code_groups WHERE bundle_sha256=b.sha256) '
                         'AND NOT EXISTS (SELECT 1 FROM widget_code_revisions WHERE bundle_sha256=b.sha256) LIMIT 100',
                         (now - DAY,)).fetchall():
      (self.settings.attachments_path / bundle_path(row[0])).unlink(missing_ok=True)
      c.execute('DELETE FROM widget_bundles WHERE sha256=?', (row[0],))

  def widget_bundle(self, actor, mid, *, include_all=False, sha256=None):
    with self.db.read() as c:
      sha = self._widget(c, actor, mid, include_all=include_all)['bundle_sha256']
      if sha256 is not None:
        if not re.fullmatch('[a-fA-F0-9]{64}', sha256):
          raise ApiError(422, 'bad_bundle_sha256')
        if sha256.lower() != sha:
          raise ApiError(409, 'bundle_changed', current_sha256=sha)
      return self._verified_widget_bundle(c, sha)

  def _verified_widget_bundle(self, c, sha):
    fmt = c.execute('SELECT format_version FROM widget_bundles WHERE sha256=?', (sha,)).fetchone()
    if not fmt:
      raise ApiError(410, 'widget_bundle_unavailable')
    try:
      html = checked_html((self.settings.attachments_path / bundle_path(sha)).read_bytes(), sha)
    except (ValueError, OSError, EOFError, zlib.error):
      raise ApiError(410, 'widget_bundle_unavailable') from None
    return dict(sha256=sha, format_version=fmt[0], html=html)

  def widget_state(self, actor, mid, *, include_all=False):
    with self.db.read() as c:
      w = self._widget(c, actor, mid, include_all=include_all)
      pid = actor['id']
      now = self.now()
      member = self._can_chat(c, w['conversation_id'], actor)
      spectator = actor['kind'] == 'agent' and not member
      mine = None if spectator or w['au_kind'] == 'guest' else c.execute(
        'SELECT state_json FROM widget_private_states WHERE message_id=? AND principal_id=?',
        (mid, pid)).fetchone()
      last = None if spectator else c.execute('SELECT * FROM widget_actions WHERE widget_message_id=? AND actor_principal_id=? '
                       'ORDER BY id DESC LIMIT 1', (mid, pid)).fetchone()
      viewer = {k: actor[k] for k in ('id', 'handle', 'display_name', 'kind')}
      viewer['is_controller'] = not spectator and w['controller_principal_id'] == pid
      live = w['mode'] == 'live'
      live_actor = self._principal(c, pid)
      manage = self._is_collab_manager(c, actor, w)
      can_state, can_code = self._widget_edit_caps(c, actor, w)
      can_reopen = self._widget_reopen_check(c, actor, w, raise_err=False)[0] if (live and w['ended']) else False
      can_takeover = bool(member and (not live or not w['ended']) and self._is_default_widget_editor(live_actor))
      if w['last_edited_by_kind'] == 'bot':
        bl = w['last_edited_by_bot_label'] or 'Widget Bot'
        editor = {'kind': 'bot', 'label': bl, 'display_name': bl}
      else:
        editor = widget_person(c, actor, _person_meta(w, 'ed', 'last_edited_by_principal_id'))
      bot_row = self._latest_bot_for_widget(c, mid)
      admin_view = (actor['kind'] == 'owner') or viewer['is_controller']
      bot_proj = _bot_view(bot_row, w, now, admin=admin_view)
      rec = _receipt(last, bot_label=bot_proj['label'] if bot_proj else None)
      can_rename = self._can_rename_widget_in_conv(c, live_actor, w['conversation_id'], w['conv_kind'])
      can_quick_list = not live and self._can_quick_list_in_conv(c, live_actor, w['conversation_id'], w['conv_kind'])
      media_list = self._widget_media_manifest(c, mid, viewer=actor)
      out = dict(_metadata(w, editor), message_id=mid, bundle_sha256=w['bundle_sha256'], viewer=viewer,
                 can_edit_state=can_state, can_edit_code=can_code, can_edit=(can_state or can_code),
                 can_reopen=can_reopen, can_takeover_lease=can_takeover,
                 can_view_history=actor['kind'] != 'guest' and (can_state or can_code or
                   (bool(w['ended']) and any(self._widget_edit_caps(c, actor, w, ignore_ended=True)))),
                 can_manage_collaborators=manage, can_view_audit=(live or w['mode'] == 'static'),
                 can_rename=can_rename, can_quick_list=can_quick_list, edit_lease=self._active_lease_view(c, actor, mid, now),
                 recent_chat=self._chat_page(c, actor, w, None, 20), public=json.loads(w['public_json']),
                 private=json.loads(mine[0]) if mine else None, my_action=rec, bot=bot_proj,
                 bot_event_seq=_bot_event_seq(c, mid),
                 media=media_list, media_ids=[m['id'] for m in media_list])
      if w['msg_state'] == 'cancelled':              # a link to this widget shows its message instead of starting it
        out['cancelled'] = True
      if w['quiet_actions']:
        out['quiet_action_count'] = int(c.execute(
          "SELECT COUNT(*) FROM widget_actions WHERE widget_message_id=? AND status IN ('pending','applied')",
          (mid,),
        ).fetchone()[0])
        out['my_last_action'] = rec
      if can_code:
        out['shared_code'] = self._shared_code_view(c, actor, w, include_all=include_all)
      if actor['kind'] != 'guest' and w['au_kind'] != 'guest':
        out['records_rev'] = self._records_rev(c, mid)
      return out

  def _check_asking_widget_access(self, c, actor, by_mid, target_w, *, include_all=False):
    """Dual-principal intersection: asking widget must be readable, non-Guest, and its author/editor/controller authorized.
    For a copy of a widget from another chat, so must be whoever wrote the code it runs."""
    if type(by_mid) is not int or not 0 < by_mid < 2**63:
      raise ApiError(404, 'not_found', WIDGET_PUBLIC_UNAVAILABLE)
    ask = self._widget(c, actor, by_mid, include_all=include_all)
    if ask['msg_state'] == 'cancelled':
      raise ApiError(404, 'not_found', WIDGET_PUBLIC_UNAVAILABLE)
    if ask['au_kind'] == 'guest' or (ask['author_principal_id'] is None and ask['oc_kind'] == 'guest'):
      raise ApiError(404, 'not_found', WIDGET_PUBLIC_UNAVAILABLE)
    code_author_pid = ask['author_principal_id']
    if code_author_pid is None:
      code_author_pid = ask['original_creator_principal_id']
    if code_author_pid is None:
      code_author_pid = ask['msg_sender_id']
    if code_author_pid is None:
      raise ApiError(404, 'not_found', WIDGET_PUBLIC_UNAVAILABLE)
    required_pids = [code_author_pid]
    writer = self._received_code_writer(c, by_mid, ask['bundle_sha256'])     # a copy runs somebody else's code
    if writer is not None and writer != code_author_pid:
      required_pids.append(writer)                                          # 0 is nobody, so it is refused below
    ed_kind = ask['last_edited_by_kind']
    ed_pid = ask['last_edited_by_principal_id']
    if ed_kind == 'bot':
      if ask['mode'] != 'live' or ask['controller_principal_id'] is None:
        raise ApiError(404, 'not_found', WIDGET_PUBLIC_UNAVAILABLE)
    elif ed_pid is not None and ed_pid not in required_pids:
      required_pids.append(ed_pid)
    if ask['mode'] == 'live':
      ctrl_pid = ask['controller_principal_id']
      if ctrl_pid is None:
        raise ApiError(404, 'not_found', WIDGET_PUBLIC_UNAVAILABLE)
      if ctrl_pid not in required_pids:
        required_pids.append(ctrl_pid)
    target_cid = target_w['conversation_id']
    target_kind = target_w['conv_kind']
    for pid in required_pids:
      p = self._principal(c, pid)
      if not p or p['status'] != 'admitted':
        raise ApiError(404, 'not_found', WIDGET_PUBLIC_UNAVAILABLE)
      if p['kind'] == 'guest' and pid in (code_author_pid, ask['controller_principal_id']):
        raise ApiError(404, 'not_found', WIDGET_PUBLIC_UNAVAILABLE)
      # A Remote MCP Senator reads other chats only while the Owner's read-all switch is on (Task #242).
      p_read_all = (p['kind'] == 'owner' or self._comment_observer(c, p)) and target_kind != 'human_dm'
      self._widget_access(c, p, target_cid, post=False, include_all=p_read_all)

  def widget_public_state(self, actor, mid, *, by_mid=None, include_all=False):
    """Read-only cross-widget public state with identical 404 anti-oracle semantics."""
    if type(mid) is not int or mid <= 0:
      raise ApiError(404, 'not_found', WIDGET_PUBLIC_UNAVAILABLE)
    with self.db.read() as c:
      try:
        w = self._widget(c, actor, mid, include_all=include_all)
        if w['msg_state'] == 'cancelled':
          raise ApiError(404, 'not_found', WIDGET_PUBLIC_UNAVAILABLE)
        if by_mid is not None:
          self._check_asking_widget_access(c, actor, by_mid, w, include_all=include_all)
      except ApiError as exc:
        if exc.status == 401:
          raise
        raise ApiError(404, 'not_found', WIDGET_PUBLIC_UNAVAILABLE) from None
      display_name = w['custom_name'] if w['custom_name'] is not None else w['title']
      return {
        'message_id': mid,
        'rev': w['rev'],
        'mode': w['mode'],
        'title': w['title'],
        'display_name': display_name,
        'ended': bool(w['ended']),
        'updated_at': w['updated_at'],
        'public': json.loads(w['public_json']),
      }

  def _chat_page(self, c, actor, w, after_id, limit):
    if w['mode'] != 'live':
      return []
    # With no cursor, start at the tail. Explicit cursors page forward without skipping rows.
    order = 'DESC' if after_id is None else 'ASC'
    rows = c.execute('SELECT m.*,p.handle,p.display_name,p.kind FROM widget_chat_messages m '
                     'LEFT JOIN principals p ON p.id=m.sender_principal_id WHERE m.widget_message_id=? AND m.id>? '
                     f'ORDER BY m.id {order} LIMIT ?', (w['message_id'], after_id or 0, limit)).fetchall()
    if after_id is None:
      rows.reverse()
    messages = []
    is_guest = actor['kind'] == 'guest'
    for row in rows:
      if row['sender_kind'] == 'bot':
        bl = row['bot_label'] or 'Widget Bot'
        sender = {'kind': 'bot', 'label': bl, 'display_name': bl}
        if not is_guest:
          sender['bot_token_id'] = row['bot_token_id']
          if row['display_name']:
            sender['issuer_display_name'] = row['display_name']
        item = dict(id=row['id'], widget_message_id=w['message_id'], sender=sender,
                    sender_kind='bot', bot_label=bl, body=row['body'], created_at=row['created_at'])
      else:
        sender = dict(id=row['sender_principal_id'], handle=row['handle'], display_name=row['display_name'],
                      kind=row['kind'])
        item = dict(id=row['id'], widget_message_id=w['message_id'], sender=sender,
                    body=row['body'], created_at=row['created_at'])
      messages.append(project_widget_chat(self.db, actor, item))
    return messages

  def widget_chat_list(self, actor, mid, *, after_id=None, limit=50, include_all=False):
    if (type(limit) is not int or not 1 <= limit <= 100 or
        (after_id is not None and (type(after_id) is not int or not 0 <= after_id < 2**63))):
      raise ApiError(422, 'bad_widget_chat_page')
    with self.db.read() as c:
      w = self._widget(c, actor, mid, include_all=include_all)
      return {'messages': self._chat_page(c, actor, w, after_id, limit)}

  def _append_widget_chat(self, c, actor, w, body, now, *, action_id=None):
    if w['mode'] != 'live':
      raise ApiError(409, 'widget_not_live')
    if w['ended']:
      raise ApiError(409, 'widget_ended')
    mid, cid, pid = w['message_id'], w['conversation_id'], actor['id']
    if c.execute('SELECT 1 FROM widget_chat_receipts WHERE sender_principal_id=? AND created_at>? '
                 'AND widget_message_id=? LIMIT 1 OFFSET 4', (pid, now - 10, mid)).fetchone():
      raise ApiError(429, 'widget_chat_rate', retry_after=10)
    if actor['kind'] == 'guest':
      self._check_guest_post_limits(c, actor, cid, now)
    chat_id = c.execute('INSERT INTO widget_chat_messages(widget_message_id,sender_principal_id,body,created_at) '
                        'VALUES(?,?,?,?)', (mid, pid, body, now)).lastrowid
    c.execute('INSERT INTO widget_chat_receipts(chat_id,widget_message_id,sender_principal_id,created_at,'
              'action_id,body_sha256) VALUES(?,?,?,?,?,?)',
              (chat_id, mid, pid, now, action_id, _chat_digest(body) if action_id else None))
    c.execute('DELETE FROM widget_chat_messages WHERE widget_message_id=? AND id<=('
              'SELECT id FROM widget_chat_messages WHERE widget_message_id=? ORDER BY id DESC LIMIT 1 OFFSET 100)',
              (mid, mid))
    sender = dict(c.execute('SELECT id,handle,display_name,kind FROM principals WHERE id=?', (pid,)).fetchone())
    self.events.append(c, 'widget_chat', conversation_id=cid, message_id=mid, chat_id=chat_id,
                       sender=sender, body=body, created_at=now)
    return dict(id=chat_id, widget_message_id=mid, sender=sender, body=body, created_at=now)

  def widget_chat_send(self, actor, mid, data):
    _fields(data, 'body')
    with self.db.tx() as c:
      w = self._widget(c, actor, mid, post=True)
      item = self._append_widget_chat(c, actor, w, _chat_body(data.get('body')), self.now())
    self.events.notify()
    return {'message': project_widget_chat(self.db, actor, item)}

  def _private_changes(self, c, cid, changes):
    if not isinstance(changes, dict):
      raise ApiError(422, 'bad_private_states')
    _json(changes, 32768)
    encoded = {}
    for key, value in changes.items():
      if not isinstance(key, str) or not re.fullmatch(r'[1-9][0-9]{0,18}', key):
        raise ApiError(422, 'bad_private_viewer')
      pid = _id(int(key))
      person = self._principal(c, pid)
      if (not person or not self._can_chat(c, cid, person)
          or not (is_active_human(c, person) or (person['kind'] == 'agent' and person['status'] == 'admitted'))):
        raise ApiError(422, 'bad_private_viewer')
      encoded[pid] = None if value is None else _json(value, 8192)
    return encoded

  @staticmethod
  def _change_private(c, mid, encoded, rev, now):
    for pid, value in encoded.items():
      if value is None:
        c.execute('DELETE FROM widget_private_states WHERE message_id=? AND principal_id=?', (mid, pid))
      else:
        c.execute('INSERT INTO widget_private_states(message_id,principal_id,state_json,rev,updated_at) '
                  'VALUES(?,?,?,?,?) ON CONFLICT(message_id,principal_id) DO UPDATE SET '
                  'state_json=excluded.state_json,rev=excluded.rev,updated_at=excluded.updated_at',
                  (mid, pid, value, rev, now))
    # Charge the resulting map, including keys and punctuation, across partial updates.
    size = c.execute('SELECT 1+coalesce(sum(length(CAST(state_json AS BLOB))+length(principal_id)+4),0) '
                     'FROM widget_private_states WHERE message_id=?', (mid,)).fetchone()[0]
    if size > 32768:
      raise ApiError(413, 'widget_state_too_large')

  def _append_bot_widget_chat(self, c, w, bot, body, now):
    if w['mode'] != 'live':
      raise ApiError(409, 'widget_not_live')
    if w['ended']:
      raise ApiError(409, 'widget_ended')
    mid, cid, ctrl = w['message_id'], w['conversation_id'], w['controller_principal_id']
    chat_id = c.execute(
      'INSERT INTO widget_chat_messages(widget_message_id,sender_principal_id,body,created_at,'
      "sender_kind,bot_token_id,bot_label) VALUES(?,?,?,?,'bot',?,?)",
      (mid, ctrl, body, now, bot['id'], bot['label']),
    ).lastrowid
    c.execute('DELETE FROM widget_chat_messages WHERE widget_message_id=? AND id<=('
              'SELECT id FROM widget_chat_messages WHERE widget_message_id=? ORDER BY id DESC LIMIT 1 OFFSET 100)',
              (mid, mid))
    issuer = c.execute('SELECT display_name FROM principals WHERE id=?', (ctrl,)).fetchone()
    sender = {'kind': 'bot', 'label': bot['label'], 'display_name': bot['label'], 'bot_token_id': bot['id']}
    if issuer and issuer['display_name']:
      sender['issuer_display_name'] = issuer['display_name']
    self.events.append(c, 'widget_chat', conversation_id=cid, message_id=mid, chat_id=chat_id,
                       sender=sender, sender_kind='bot', bot_label=bot['label'], body=body, created_at=now)
    return dict(id=chat_id, widget_message_id=mid, sender=sender, sender_kind='bot',
                bot_label=bot['label'], body=body, created_at=now)

  def _end_guest_live_widgets(self, c, guest_id, now, *, token_only=False, should_end=None,
                              reason='Guest access revoked', ended_reason='guest_revoked',
                              ended_by_principal_id=None):
    sql = ('SELECT ' + EDITOR_COLUMNS + 'w.*, m.conversation_id, m.body, p.handle, p.display_name, '
           'au.kind AS au_kind '
           'FROM widget_states w JOIN messages m ON m.id=w.message_id '
           'LEFT JOIN principals p ON p.id=w.controller_principal_id '
           'LEFT JOIN principals ed ON ed.id=w.last_edited_by_principal_id '
           'LEFT JOIN principals au ON au.id=w.author_principal_id '
           "WHERE w.mode='live' AND w.ended=0 AND w.original_creator_principal_id=?")
    if token_only:
      sql += ' AND w.created_via_token=1'
    sql += ' ORDER BY w.message_id'
    ended_ids = []
    for w in c.execute(sql, (guest_id,)).fetchall():
      if should_end is not None and not should_end(w):
        continue
      mid, cid = w['message_id'], w['conversation_id']
      new_rev = w['rev'] + 1
      c.execute('DELETE FROM widget_private_states WHERE message_id=?', (mid,))
      c.execute('DELETE FROM widget_bot_checkpoints WHERE widget_message_id=?', (mid,))
      active_bot = self._active_bot_for_widget(c, mid)
      if active_bot is not None:
        self._revoke_widget_bot_in_tx(c, w, active_bot, now, reason='widget_ended',
                                      purge_checkpoint=True, emit_event=False)
      rejected = []
      for row in c.execute("SELECT id FROM widget_actions WHERE widget_message_id=? AND status='pending'", (mid,)).fetchall():
        receipt = self._resolve_widget_action(c, w, row[0], 'rejected', now, reason=reason)
        self._action_event(c, w, receipt, rev=new_rev)
        rejected.append(row[0])
      if c.execute("DELETE FROM message_deliveries WHERE message_id=? AND state='waiting' AND lease_id IS NULL",
                   (mid,)).rowcount:
        if c.execute('SELECT 1 FROM message_deliveries WHERE message_id=? LIMIT 1', (mid,)).fetchone():
          self._sync_group_message_state(c, mid, now)
        else:
          c.execute(
            "UPDATE messages SET state='delivered', state_reason=NULL, delivered_at=COALESCE(delivered_at, ?) "
            'WHERE id=?',
            (now, mid),
          )
          self.events.append(
            c, 'message_state', id=mid, state='delivered', reason=None,
            conversation_id=cid, recipient_ids=[],
          )
      c.execute('DELETE FROM widget_edit_leases WHERE message_id=?', (mid,))
      c.execute('UPDATE widget_states SET ended=1,ended_at=?,ended_reason=?,ended_by_principal_id=?,rev=?,updated_at=? '
                'WHERE message_id=?',
                (now, ended_reason, ended_by_principal_id, new_rev, now, mid))
      audit_actor = ended_by_principal_id if ended_by_principal_id is not None else guest_id
      self._audit_lifecycle(c, mid, audit_actor, 'end', {'reason': reason, 'ended_reason': ended_reason}, now, rev=new_rev)
      self.events.append(c, 'widget', conversation_id=cid, message_id=mid, rev=new_rev, ended=True,
                         ended_reason=ended_reason,
                         summary=w['summary'], bundle_sha256=w['bundle_sha256'],
                         acked_actions=[], rejected_actions=rejected,
                         author_principal_id=w['author_principal_id'],
                         last_edited_by=_person_meta(w, 'ed', 'last_edited_by_principal_id'),
                         last_edited_at=w['last_edited_at'],
                         is_guest_author=(w['au_kind'] == 'guest'),
                         bot_event_seq=_bot_event_seq(c, mid))
      ended_ids.append(mid)
    return ended_ids

  def _widget_media_caps(self, actor):
    if actor['kind'] == 'guest':
      return (
        min(self.settings.max_attachments_per_widget, WIDGET_GUEST_MAX_FILES),
        min(self.settings.max_widget_media_bytes, WIDGET_GUEST_MAX_BYTES),
      )
    return self.settings.max_attachments_per_widget, self.settings.max_widget_media_bytes

  def _validate_widget_media_ids(self, actor, raw_ids):
    if raw_ids is None:
      return []
    max_items, _max_bytes = self._widget_media_caps(actor)
    if (not isinstance(raw_ids, list) or len(raw_ids) > max_items
        or any(type(i) is not int or not 0 < i < 2**63 for i in raw_ids)
        or len(set(raw_ids)) != len(raw_ids)):
      raise ApiError(
        422, 'bad_media_attachment_ids',
        f'expected an ordered list of up to {max_items} unique positive attachment IDs',
      )
    return raw_ids

  def _widget_media_manifest(self, c, mid, *, viewer=None):
    rows = c.execute(
      'SELECT wa.position, a.id, a.mime_type, a.filename, a.size_bytes, a.sha256, a.created_at '
      'FROM widget_attachments wa JOIN attachments a ON a.id=wa.attachment_id '
      'WHERE wa.widget_message_id=? ORDER BY wa.position ASC, wa.attachment_id ASC',
      (mid,),
    ).fetchall()
    mask = for_viewer(self.db, viewer) if viewer is not None else None
    out = []
    for r in rows:
      fname = mask.text(r['filename']) if mask is not None else r['filename']
      out.append({
        'id': r['id'],
        'position': r['position'],
        'mime_type': r['mime_type'],
        'filename': fname,
        'size_bytes': r['size_bytes'],
        'sha256': r['sha256'],
        'created_at': r['created_at'],
        'url': f'/api/v1/messages/{mid}/widget/media/{r["id"]}',
      })
    return out

  @staticmethod
  def _widget_media_ids(c, mid):
    return [
      int(r[0]) for r in c.execute(
        'SELECT attachment_id FROM widget_attachments WHERE widget_message_id=? '
        'ORDER BY position ASC, attachment_id ASC',
        (mid,),
      ).fetchall()
    ]

  def _check_and_bind_widget_media(self, c, actor, cid, mid, ids, now, *, existing_ids=None):
    """Enforce bind-time origin lock, MIME/size/stat checks, and atomic widget_attachments sync."""
    _max_items, max_bytes = self._widget_media_caps(actor)
    existing = set(existing_ids) if existing_ids is not None else set(self._widget_media_ids(c, mid))
    shell = 'shell_session_hash' in actor.keys()
    is_guest = actor['kind'] == 'guest'
    is_owner = actor['kind'] == 'owner'
    total_bytes = 0

    # Strict validation order: (1) caller/origin auth & existence (uniform 403 for non-Owners),
    # (2) MIME allowlist, (3) per-file + cumulative byte caps & shell TTL, (4) disk stat.
    for aid in ids:
      row = c.execute(
        'SELECT id, uploader_id, sha256, mime_type, filename, size_bytes, storage_relpath, created_at '
        'FROM attachments WHERE id=?',
        (aid,),
      ).fetchone()
      if row is None:
        if is_owner:
          raise ApiError(404, 'no_attachment', 'unknown attachment')
        raise ApiError(403, 'attachment_forbidden', 'attachment is not available for this widget')

      already_here = aid in existing
      msg_row = c.execute(
        'SELECT m.conversation_id FROM message_attachments ma '
        'JOIN messages m ON m.id=ma.message_id WHERE ma.attachment_id=?',
        (aid,),
      ).fetchone()
      wid_rows = c.execute(
        'SELECT DISTINCT m.conversation_id FROM widget_attachments wa '
        'JOIN messages m ON m.id=wa.widget_message_id WHERE wa.attachment_id=?',
        (aid,),
      ).fetchall()
      staged_row = c.execute(
        'SELECT conversation_id FROM guest_upload_chats WHERE attachment_id=?',
        (aid,),
      ).fetchone()

      is_pending = (not already_here) and (msg_row is None) and (not wid_rows)
      if is_pending and c.execute('SELECT 1 FROM calendar_entry_attachments WHERE attachment_id=?', (aid,)).fetchone():
        raise ApiError(403, 'attachment_forbidden', 'attachment is not available for this widget')
      if is_pending and c.execute(
        'SELECT 1 FROM widget_share_media wsm JOIN widget_shares ws ON ws.id=wsm.share_id '
        'WHERE wsm.attachment_id=? AND ws.revoked_at IS NULL AND (ws.expires_at IS NULL OR ws.expires_at > ?) LIMIT 1',
        (aid, now),
      ).fetchone():
        raise ApiError(403, 'attachment_forbidden', 'attachment is not available for this widget')
      bind_denied = 'attachment is not available for this widget'
      if not already_here:
        if msg_row is not None:
          if msg_row['conversation_id'] != cid or any(r['conversation_id'] != cid for r in wid_rows):
            raise ApiError(403, 'attachment_forbidden', bind_denied)
          if staged_row is not None and staged_row['conversation_id'] != cid:
            raise ApiError(403, 'attachment_forbidden', bind_denied)
          # Normal non-spectator read required (include_all=False; never mcp_read_all widening).
          self._widget_access(c, actor, cid, post=False, include_all=False)
        elif wid_rows:
          if any(r['conversation_id'] != cid for r in wid_rows):
            raise ApiError(403, 'attachment_forbidden', bind_denied)
          if staged_row is not None and staged_row['conversation_id'] != cid:
            raise ApiError(403, 'attachment_forbidden', bind_denied)
          self._widget_access(c, actor, cid, post=False, include_all=False)
        else:
          if row['uploader_id'] != actor['id']:
            raise ApiError(403, 'attachment_forbidden', bind_denied)
          if is_guest or shell:
            if not staged_row or staged_row['conversation_id'] != cid:
              raise ApiError(403, 'attachment_forbidden', bind_denied)
          elif staged_row is not None and staged_row['conversation_id'] != cid:
            raise ApiError(403, 'attachment_forbidden', bind_denied)

      if row['mime_type'] not in IMAGE_TYPES:
        raise ApiError(415, 'unsupported_media_type', 'widget media supports PNG, JPEG, GIF, or WebP images only')

      per_file_limit = (
        shell_upload_limit(self.settings, row['filename'], row['mime_type'])
        if shell else self.settings.max_attachment_bytes
      )
      if row['size_bytes'] > per_file_limit:
        raise ApiError(413, 'attachment_too_large', 'attachment exceeds the upload limit')
      if shell and is_pending and row['created_at'] < now - self.settings.orphan_attachment_ttl_sec:
        raise ApiError(410, 'attachment_gone', 'No longer available')
      total_bytes += row['size_bytes']
      if total_bytes > max_bytes:
        raise ApiError(413, 'widget_media_too_large', 'widget media exceeds the per-widget size limit')
      try:
        info = (self.settings.attachments_path / row['storage_relpath']).stat()
      except FileNotFoundError:
        raise ApiError(410, 'attachment_gone', 'No longer available') from None
      if shell and (not stat.S_ISREG(info.st_mode) or info.st_size != row['size_bytes']):
        raise ApiError(410, 'attachment_gone', 'No longer available')

    # Atomic replace preserving original created_at/bound_by on retained bindings.
    if not ids:
      c.execute('DELETE FROM widget_attachments WHERE widget_message_id=?', (mid,))
    else:
      keep_marks = ','.join('?' * len(ids))
      c.execute(
        f'DELETE FROM widget_attachments WHERE widget_message_id=? AND attachment_id NOT IN ({keep_marks})',
        (mid, *ids),
      )
      for pos, aid in enumerate(ids):
        if aid in existing:
          c.execute(
            'UPDATE widget_attachments SET position=? WHERE widget_message_id=? AND attachment_id=?',
            (pos, mid, aid),
          )
        else:
          c.execute(
            'INSERT INTO widget_attachments(widget_message_id, attachment_id, position, created_at, bound_by) '
            'VALUES (?, ?, ?, ?, ?)',
            (mid, aid, pos, now, actor['id']),
          )

  def widget_media_list(self, actor, mid, *, include_all=False):
    with self.db.read() as c:
      w = self._widget(c, actor, mid, include_all=include_all)
      return {
        'widget_message_id': mid,
        'rev': w['rev'],
        'media': self._widget_media_manifest(c, mid, viewer=actor),
      }

  def widget_bot_media_list(self, bot, mid):
    bot = self._ensure_bot_live(bot['id'], expected_mid=mid, require_scope='read_state')
    now = self.now()
    dead = False
    newly_revoked = False
    reconnected = False
    out = None
    with self.db.tx() as c:
      cur_bot, w, newly_revoked = self._check_bot_live_in_tx(c, bot['id'], mid, now)
      if cur_bot is None:
        dead = True
      else:
        reconnected = self._touch_bot_seen_in_tx(c, w, cur_bot, now)
        out = {
          'widget_message_id': mid,
          'rev': w['rev'],
          'media': self._widget_media_manifest(c, mid),
        }
    if newly_revoked:
      self.events.notify()
      self._widget_bot_notify()
    elif reconnected:
      self.events.notify()
    if dead:
      raise ApiError(401, 'invalid_bot_token', 'widget bot token is no longer active')
    return out

  def _widget_media_row(self, c, viewer, mid, aid, *, include_all=False):
    # Caller holds a read snapshot or db.lock. Also used to recheck after file / preview I/O.
    w = self._widget(c, viewer, mid, include_all=include_all)
    row = c.execute(
      'SELECT a.*, ? AS conversation_id FROM widget_attachments wa '
      'JOIN attachments a ON a.id=wa.attachment_id '
      'WHERE wa.widget_message_id=? AND wa.attachment_id=?',
      (w['conversation_id'], _id(mid), _id(aid)),
    ).fetchone()
    if row is None:
      raise ApiError(404, 'no_widget_media', 'attachment is not bound to this widget')
    if row['mime_type'] not in IMAGE_TYPES:
      raise ApiError(415, 'unsupported_media_type', 'unsupported widget media type')
    return row

  def read_widget_media(self, viewer, mid, aid, *, include_all=False, variant='orig', metadata_only=False):
    """Authorize viewer + strict (mid, aid) widget binding under db.read(), then serve off-lock."""
    with self.db.read() as c:
      row = self._widget_media_row(c, viewer, mid, aid, include_all=include_all)
    # Release db.read() snapshot before disk I/O or Pillow transcoding.
    if variant == 'thumb':
      return self._serve_attachment_thumbnail_row(row)
    if variant == 'view':
      return self._serve_attachment_viewer_row(row)
    if not metadata_only:
      return row, self._read_whole(row), False
    try:
      (self.settings.attachments_path / row['storage_relpath']).stat()
      return row, None, False
    except FileNotFoundError:
      raise ApiError(410, 'attachment_gone', 'No longer available') from None

  def send_widget(self, actor, cid, data, *, source=None):
    if isinstance(data, dict) and 'link_widget_message_id' in data:
      return self._link_widget(actor, cid, data, source=source)
    _fields(data, 'upload_id html mode title summary height_hint body controller_principal_id public '
                  'private_states client_msg_id quiet_actions allow_collab_with_bot media_attachment_ids quick_listed')
    media_ids = (
      self._validate_widget_media_ids(actor, data['media_attachment_ids'])
      if 'media_attachment_ids' in data else []
    )
    mode = data.get('mode')
    ctrl = data.get('controller_principal_id')
    guest = actor['kind'] == 'guest'
    quiet_actions = data.get('quiet_actions', False)
    allow_collab = data.get('allow_collab_with_bot', False)
    if type(quiet_actions) is not bool or type(allow_collab) is not bool:
      raise ApiError(422, 'bad_widget')
    quick_listed = self._new_quick_listed(actor, data, mode)
    if guest and 'private_states' in data:
      raise ApiError(403, 'guest_private_states_forbidden', 'private_states are forbidden on Guest-authored widgets')
    if mode == 'static':
      if ctrl is not None:
        raise ApiError(422, 'bad_widget_mode')
      if data.get('private_states'):
        raise ApiError(422, 'static_private_states')
    elif mode == 'live':
      if not guest:
        if ctrl is None and actor['kind'] == 'agent':
          ctrl = actor['id']
        _id(ctrl)
    else:
      raise ApiError(422, 'bad_widget_mode')
    if ('html' in data) == ('upload_id' in data):
      raise ApiError(422, 'choose_widget_bundle')
    packed = _pack(data['html']) if 'html' in data else None
    uid = None if packed else _id(data['upload_id'])
    height = data.get('height_hint')
    if height is not None and (type(height) is not int or not 96 <= height <= 640):
      raise ApiError(422, 'bad_height_hint')
    title = _text(data.get('title'), 100, 'title')
    summary = _text(data.get('summary'), 500, 'summary')
    body = data.get('body', '')
    if not isinstance(body, str) or re.search(r'[\x00\ud800-\udfff]', body):
      raise ApiError(422, 'bad_body')
    fallback = (body + '\n\n' if body.strip() else '') + summary
    public = _json(data.get('public', {}), 16384)
    key = _text(data['client_msg_id'], 64, 'client_msg_id') if 'client_msg_id' in data else None
    actor_keys = actor.keys()
    via_token = int(guest and 'guest_digest' in actor_keys and 'shell_session_hash' not in actor_keys)
    src = source or ('guest_api' if guest else 'human')
    with self.db.tx() as c:
      self._widget_access(c, actor, cid, post=True)
      now = self.now()
      if key:
        dup = c.execute('SELECT m.id,m.conversation_id,m.body,w.mode,w.controller_principal_id,w.rev,'
                        'w.title,w.height_hint,w.public_json,u.id AS uid,u.sha256,'
                        "EXISTS (SELECT 1 FROM widget_code_audit a WHERE a.message_id=m.id AND a.event_kind='link' "
                        'AND a.before_sha256 IS NULL) AS was_linked '
                        'FROM messages m LEFT JOIN widget_states w ON w.message_id=m.id '
                        'LEFT JOIN widget_uploads u ON u.bound_message_id=m.id '
                        'WHERE sender_id=? AND client_msg_id=?', (actor['id'], key)).fetchone()
        if dup:
          if (dup['conversation_id'] != cid or dup['mode'] != mode or dup['controller_principal_id'] != ctrl
              or dup['height_hint'] != height or dup['was_linked']):
            raise ApiError(409, 'client_msg_id_conflict')
          # The bundle, like the summary and state, can change after publication.
          if dup['rev'] == 1:
            if ((dup['sha256'] != packed[0] if packed else dup['uid'] != uid)
                or (dup['title'], dup['body'], dup['public_json']) != (title, fallback, public)):
              raise ApiError(409, 'client_msg_id_conflict')
            private = self._private_changes(c, cid, data.get('private_states', {}))
            saved = dict(c.execute('SELECT principal_id,state_json FROM widget_private_states WHERE message_id=?',
                                   (dup['id'],)))
            if saved != {pid: v for pid, v in private.items() if v is not None}:
              raise ApiError(409, 'client_msg_id_conflict')
            if self._widget_media_ids(c, dup['id']) != media_ids:
              raise ApiError(409, 'client_msg_id_conflict')
          return {'message': self.message_view(dup['id'], c=c, viewer=actor), 'duplicate': True}
      ctrl_member = None
      if guest and mode == 'live':
        if not self.guest_can_create_live_widget(c, actor, cid):
          raise ApiError(403, 'guest_live_widget_disabled', 'live widget creation is disabled')
        if ctrl is None:
          raise ApiError(422, 'controller_required', 'controller_principal_id is required for live widgets')
        _id(ctrl)
        ctrl_row = self._principal(c, ctrl)
        if ctrl_row and ctrl_row['kind'] == 'guest':
          raise ApiError(403, 'guest_controller_forbidden', 'a Guest cannot be controller')
        ctrl_member = self._admitted_agent_member(c, cid, ctrl)
        if not ctrl_member:
          raise ApiError(422, 'bad_controller')
        if not self.guest_can_wake(c, actor['id'], cid, ctrl):
          raise ApiError(403, 'guest_agent_disabled', 'controller cannot be woken by this Guest')
        if not self._controller_supports_guest_widgets(c, ctrl, now):
          raise ApiError(409, 'controller_unavailable', 'controller does not support guest widgets')
        open_count = c.execute(
          'SELECT COUNT(*) FROM widget_states w JOIN messages m ON m.id=w.message_id '
          "WHERE m.conversation_id=? AND w.mode='live' AND w.ended=0 AND w.original_creator_principal_id=?",
          (cid, actor['id']),
        ).fetchone()[0]
        if open_count >= 3:
          raise ApiError(429, 'guest_live_widget_limit', 'at most 3 open live widgets per Guest per chat')
      elif ctrl and not self._admitted_agent_member(c, cid, ctrl):
        raise ApiError(422, 'bad_controller')
      sha = packed[0] if packed else self._pending_widget_sha(c, actor, cid, uid, now)
      private = self._private_changes(c, cid, data.get('private_states', {}))
      if guest:
        self._check_guest_post_limits(c, actor, cid, now)
      if packed:
        self._check_widget_upload_limits(c, actor, now, pending=False)
      res = self._send_in_tx(
        c, actor, body=fallback, conversation_id=cid, client_msg_id=key, now=now, source=src,
        explicit_targets=[ctrl_member] if (guest and mode == 'live') else None,
      )
      mid = res['message']['id']
      c.execute("UPDATE messages SET message_kind='widget' WHERE id=?", (mid,))
      self._bind_widget_upload(c, actor, cid, mid, uid, packed, now)
      c.execute('INSERT INTO widget_states(message_id,bundle_sha256,mode,title,summary,height_hint,'
                'controller_principal_id,public_json,updated_at,original_creator_principal_id,'
                'author_principal_id,created_via_token,quiet_actions,allow_collab_with_bot,quick_listed) '
                'VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                (mid, sha, mode, title, summary, height, ctrl, public, now, actor['id'], actor['id'],
                 via_token, int(quiet_actions), int(allow_collab), quick_listed))
      self._change_private(c, mid, private, 1, now)
      self._record_widget_revision(c, mid, actor, now)
      if media_ids:
        self._check_and_bind_widget_media(c, actor, cid, mid, media_ids, now, existing_ids=())
      res['message'] = self.message_view(mid, c=c, viewer=actor)
    return self._finish_send(res)

  def _resolve_widget_action(self, c, w, aid, status, now, *, reason=None, rev=None, actor_id=None):
    row = c.execute('SELECT * FROM widget_actions WHERE id=? AND widget_message_id=?',
                    (_id(aid), w['message_id'])).fetchone()
    if not row:
      raise ApiError(404, 'no_widget_action')
    if actor_id is not None and row['actor_principal_id'] != actor_id:
      if self._principal(c, actor_id)['kind'] == 'guest':
        raise ApiError(404, 'no_widget_action')
      raise ApiError(403, 'not_actor')
    if row['status'] != 'pending':
      raise ApiError(409, 'already_resolved')
    c.execute('UPDATE widget_actions SET status=?,resolved_at=?,reason=?,applied_rev=?,'
              'claimed_by_bot_id=NULL,lease_until=NULL WHERE id=?',
              (status, now, reason, rev, aid))
    msg = row['action_message_id']
    if msg is not None and c.execute(
        "UPDATE message_deliveries SET state='cancelled',cancelled_at=?,lease_id=NULL,lease_until=NULL "
        "WHERE message_id=? AND state='waiting'", (now, msg)).rowcount:
      self._sync_group_message_state(c, msg, now)
    return dict(_receipt(row), status=status, reason=reason, resolved_at=now, applied_rev=rev)

  @staticmethod
  def _is_default_widget_editor(user):
    return bool(
      user and user['status'] == 'admitted'
      and (user['kind'] == 'owner' or (user['kind'] == 'agent' and user['role'] in ('consul', 'senator')))
    )

  def _is_collab_manager(self, c, actor, w, *, post=False):
    if w['mode'] != 'live':
      return False
    live_actor = self._principal(c, actor['id'])
    if not live_actor or live_actor['status'] != 'admitted' or live_actor['kind'] == 'guest':
      return False
    if post:
      try:
        self._widget_access(c, actor, w['conversation_id'], post=True)
      except ApiError as exc:
        if exc.status in (403, 409):
          return False
        raise
    elif not self._can_chat(c, w['conversation_id'], live_actor):
      return False
    return (
      live_actor['kind'] == 'owner'
      or (live_actor['kind'] == 'agent' and live_actor['role'] == 'consul')
      or actor['id'] == w['controller_principal_id']
    )

  def _widget_edit_caps(self, c, actor, w, *, ignore_ended=False):
    """Return (can_edit_state, can_edit_code) in caller's snapshot."""
    cid = w['conversation_id']
    try:
      self._widget_access(c, actor, cid, post=True)
    except ApiError as exc:
      if exc.status in (403, 409):
        return False, False
      raise
    live_actor = self._principal(c, actor['id'])
    if not live_actor or live_actor['status'] != 'admitted':
      return False, False
    if w['mode'] == 'static':
      if live_actor['kind'] == 'guest':
        return False, False
      if self._is_default_widget_editor(live_actor):
        return False, True
      if live_actor['kind'] in ('owner', 'agent') and w['original_creator_principal_id'] == live_actor['id']:
        return False, True
      return False, False
    if w['ended'] and not ignore_ended:
      return False, False
    if live_actor['id'] == w['controller_principal_id'] or self._is_default_widget_editor(live_actor):
      return True, True
    if live_actor['kind'] == 'guest' and guest_widget_edit_reason(c, actor, cid):
      return False, False
    row = c.execute(
      'SELECT principal_id, effect, scope FROM widget_collaborators '
      'WHERE message_id=? AND (principal_id=? OR principal_id IS NULL) '
      'ORDER BY principal_id IS NULL LIMIT 1', (w['message_id'], live_actor['id'])).fetchone()
    if row is None or row['effect'] != 'allow':
      return False, False
    if live_actor['kind'] == 'guest':
      return True, False
    return True, (row['scope'] == 'code' and row['principal_id'] is not None)

  def _widget_edit_allowed(self, c, actor, w):
    """Shared by the authenticated view and all edit transports, in the caller's snapshot."""
    can_state, can_code = self._widget_edit_caps(c, actor, w)
    return can_state or can_code

  @staticmethod
  def _audit_widget(c, mid, actor, kind, before, after, now, rev=None):
    c.execute('INSERT INTO widget_state_audit(message_id,rev,event_kind,actor_principal_id,fields_json,'
              'before_json,after_json,created_at) VALUES(?,?,?,?,?,?,?,?)',
              (mid, rev, kind, actor['id'], json.dumps(sorted(after)), json.dumps(mask_credentials(before)),
               json.dumps(mask_credentials(after)), now))

  @staticmethod
  def _audit_lifecycle(c, mid, actor_id, kind, detail, now, rev=None):
    c.execute('INSERT INTO widget_lifecycle_audit(message_id,rev,event_kind,actor_principal_id,detail_json,created_at) '
              'VALUES(?,?,?,?,?,?)',
              (mid, rev, kind, actor_id, json.dumps(mask_credentials(detail or {})), now))

  @staticmethod
  def _active_lease_row(c, mid, now):
    return c.execute(
      'SELECT l.*, p.handle AS holder_handle, p.display_name AS holder_display_name, p.kind AS holder_kind '
      'FROM widget_edit_leases l JOIN principals p ON p.id=l.holder_principal_id '
      'WHERE l.message_id=? AND l.expires_at>?', (mid, now),
    ).fetchone()

  def _active_lease_view(self, c, viewer, mid, now):
    row = self._active_lease_row(c, mid, now)
    if not row:
      return None
    holder = widget_person(c, viewer, {
      'id': row['holder_principal_id'],
      'handle': row['holder_handle'],
      'display_name': row['holder_display_name'],
      'kind': row['holder_kind'],
    })
    return {'holder': holder, 'expires_at': row['expires_at'], 'scope': row['scope']}

  def _emit_lease_event(self, c, w, action, row, *, actor=None, taken_from_id=None):
    holder = None
    if row is not None:
      hp = self._principal(c, row['holder_principal_id'])
      holder = {k: hp[k] for k in ('id', 'handle', 'display_name', 'kind')} if hp else None
    elif actor is not None:
      holder = {k: actor[k] for k in ('id', 'handle', 'display_name', 'kind')}
    taken_from = None
    if taken_from_id is not None:
      tp = self._principal(c, taken_from_id)
      taken_from = {k: tp[k] for k in ('id', 'handle', 'display_name', 'kind')} if tp else None
    self.events.append(
      c, 'widget_lease',
      conversation_id=w['conversation_id'],
      message_id=w['message_id'],
      action=action,
      holder=holder,
      taken_from=taken_from,
      scope=row['scope'] if row is not None else None,
      expires_at=row['expires_at'] if row is not None else None,
    )

  def _wake_widget_controller_in_tx(self, c, w, actor, now, *, kind, rev):
    ctrl = w['controller_principal_id']
    cid, mid = w['conversation_id'], w['message_id']
    if ctrl is None or ctrl == actor['id']:
      return False
    if not self._admitted_agent_member(c, cid, ctrl):
      return False
    verb = 'reopened' if kind == 'reopen' else 'HTML updated'
    body = f'Widget #{mid} {verb} at rev {rev}'
    msg = c.execute(
      'INSERT INTO messages(conversation_id,sender_id,recipient_id,body,mode,priority,state,created_at,'
      "message_kind,widget_message_id,source) VALUES(?,?,?,?,'queue',0,'waiting',?,'widget_action',?,'human')",
      (cid, actor['id'], ctrl, body, now, mid),
    ).lastrowid
    c.execute('INSERT INTO message_deliveries(message_id,recipient_id,created_at) VALUES(?,?,?)', (msg, ctrl, now))
    return True

  def _widget_reopen_check(self, c, actor, w, *, raise_err=False):
    """Return (allowed, permanent, code, message)."""
    def refuse(status, permanent, code, msg):
      if raise_err:
        raise ApiError(status, code, msg)
      return False, permanent, code, msg

    if w['mode'] != 'live':
      return refuse(400, True, 'static_widget', 'Static widgets cannot be reopened')
    if not w['ended']:
      return refuse(409, True, 'not_ended', 'Widget is already active')
    live_actor = self._principal(c, actor['id'])
    if not live_actor or live_actor['status'] != 'admitted' or live_actor['kind'] == 'guest':
      return refuse(403, True, 'reopen_forbidden', 'Not allowed to reopen this widget')
    cid = w['conversation_id']
    if not self._can_chat(c, cid, live_actor):
      return refuse(403, True, 'reopen_forbidden', 'Not a member of this conversation')
    if not (live_actor['id'] == w['controller_principal_id'] or self._is_default_widget_editor(live_actor)):
      return refuse(403, True, 'reopen_forbidden', 'Not allowed to reopen this widget')

    conv = c.execute('SELECT * FROM conversations WHERE id=?', (cid,)).fetchone()
    if not conv:
      return refuse(409, True, 'conversation_archived', 'Conversation is unavailable')
    if conv['project_id'] is not None:
      proj = c.execute('SELECT status FROM projects WHERE id=?', (conv['project_id'],)).fetchone()
      if not proj or proj['status'] == 'archived':
        return refuse(409, True, 'conversation_archived', 'Conversation is archived')
    if conv['kind'] == 'human_dm':
      peer = c.execute('SELECT p.* FROM conversation_members cm JOIN principals p ON p.id=cm.principal_id '
                       'WHERE cm.conversation_id=? AND p.id!=?', (cid, live_actor['id'])).fetchone()
      if not peer or not human_dm_peer_status(c, live_actor, peer)[0]:
        return refuse(409, True, 'peer_inactive', 'Other member is no longer active')
    elif conv['kind'] == 'agent_guest':
      agent = c.execute("SELECT p.* FROM conversation_members cm JOIN principals p ON p.id=cm.principal_id "
                        "WHERE cm.conversation_id=? AND p.kind='agent'", (cid,)).fetchone()
      guest = c.execute("SELECT p.* FROM conversation_members cm JOIN principals p ON p.id=cm.principal_id "
                        "WHERE cm.conversation_id=? AND p.kind='guest'", (cid,)).fetchone()
      if not agent or not guest:
        return refuse(409, True, 'guest_scope_denied', 'Guest conversation scope is unavailable')
      try:
        require_agent_guest_scope(c, agent, guest, existing=True)
      except ApiError:
        return refuse(409, True, 'guest_scope_denied', 'Guest conversation scope is revoked')

    ctrl = w['controller_principal_id']
    if ctrl is None or not self._admitted_agent_member(c, cid, ctrl):
      return refuse(409, True, 'controller_unavailable', 'Controller agent is no longer active in this chat')

    if w['oc_kind'] == 'guest':
      oc_id = w['original_creator_principal_id']
      if w['ended_reason'] is None:
        return refuse(409, True, 'legacy_guest_widget_permanent',
                      'Legacy ended Guest-originated widgets cannot be reopened')
      oc = self._principal(c, oc_id)
      if not oc or oc['status'] != 'admitted' or not is_active_human(c, oc):
        return refuse(409, True, 'guest_inactive', 'Originating Guest is no longer active')
      if not self.guest_can_create_live_widget(c, oc, cid):
        return refuse(409, True, 'guest_live_widget_disabled', 'Guest no longer has live widget permission here')
      if w['created_via_token']:
        tok = c.execute(
          'SELECT enabled, ceiling, can_create_live_widget FROM guest_tokens WHERE principal_id=?', (oc_id,),
        ).fetchone()
        if not tok or not tok['enabled'] or tok['ceiling'] != 'read_post' or not tok['can_create_live_widget']:
          return refuse(409, True, 'guest_live_widget_disabled',
                        'Guest token no longer permits live widgets')
      if not self.guest_can_wake(c, oc_id, cid, ctrl, check_presence=False):
        return refuse(409, True, 'guest_agent_disabled', 'Guest can no longer wake this controller agent')
      now = self.now()
      if not self._controller_supports_guest_widgets(c, ctrl, now):
        return refuse(409, False, 'controller_unavailable', 'Controller does not currently support guest widgets')
      open_count = c.execute(
        'SELECT COUNT(*) FROM widget_states ws JOIN messages m ON m.id=ws.message_id '
        "WHERE m.conversation_id=? AND ws.mode='live' AND ws.ended=0 AND ws.original_creator_principal_id=?",
        (cid, oc_id),
      ).fetchone()[0]
      if open_count >= 3:
        return refuse(409, False, 'guest_live_widget_limit',
                      'At most 3 open live widgets per Guest per chat')
    return True, False, None, None

  def widget_lease_acquire(self, actor, mid, data):
    if not isinstance(data, dict):
      raise ApiError(422, 'bad_lease_request')
    _fields(data, 'scope lease_token takeover')
    req_scope = data.get('scope')
    if req_scope is not None and req_scope not in ('state', 'code'):
      raise ApiError(422, 'bad_lease_scope')
    takeover = data.get('takeover', False)
    if type(takeover) is not bool:
      raise ApiError(422, 'bad_lease_request')
    tok_arg = data.get('lease_token')
    if tok_arg is not None and not isinstance(tok_arg, str):
      raise ApiError(422, 'bad_lease_request')
    taken_from_id = None
    event_action = None
    with self.db.tx() as c:
      w = self._widget(c, actor, mid, post=True)
      if w['mode'] == 'live' and w['ended']:
        raise ApiError(409, 'widget_ended')
      can_state, can_code = self._widget_edit_caps(c, actor, w)
      if not (can_state or can_code):
        raise ApiError(403, 'not_collaborator')
      if req_scope == 'code' and not can_code:
        raise ApiError(403, 'code_edit_forbidden', 'Code edit permission is required')
      if req_scope == 'state' and not can_state:
        eff_scope = 'code' if can_code else 'state'
      else:
        eff_scope = req_scope or ('code' if can_code else 'state')
      now = self.now()
      expires = now + WIDGET_LEASE_TTL
      cur = self._active_lease_row(c, mid, now)
      live_actor = self._principal(c, actor['id'])
      if cur is not None and cur['holder_principal_id'] == actor['id']:
        if tok_arg is not None and tok_arg != cur['lease_token']:
          raise ApiError(409, 'edit_locked', 'Edit session was replaced',
                         **self._active_lease_view(c, actor, mid, now))
        token = cur['lease_token']
        c.execute('UPDATE widget_edit_leases SET scope=?, expires_at=? WHERE message_id=?',
                  (eff_scope, expires, mid))
        row = self._active_lease_row(c, mid, now)
        event_action = 'renewed'
      elif cur is not None:
        if takeover:
          if not self._is_default_widget_editor(live_actor):
            raise ApiError(403, 'takeover_forbidden', 'Only Owner, Consuls, or Senators may take over an edit lease')
          taken_from_id = cur['holder_principal_id']
          token = new_token('lywl')
          c.execute('DELETE FROM widget_edit_leases WHERE message_id=?', (mid,))
          c.execute(
            'INSERT INTO widget_edit_leases(message_id,holder_principal_id,lease_token,scope,acquired_at,expires_at,taken_from_principal_id) '
            'VALUES(?,?,?,?,?,?,?)',
            (mid, actor['id'], token, eff_scope, now, expires, taken_from_id),
          )
          self._audit_lifecycle(
            c, mid, actor['id'], 'lease_takeover',
            {'taken_from_principal_id': taken_from_id, 'scope': eff_scope}, now, rev=w['rev'],
          )
          row = self._active_lease_row(c, mid, now)
          event_action = 'takeover'
          self._emit_lease_event(c, w, event_action, row, taken_from_id=taken_from_id)
        else:
          lv = self._active_lease_view(c, actor, mid, now)
          raise ApiError(409, 'edit_locked', 'This widget is currently being edited by someone else.',
                         holder=lv['holder'], expires_at=lv['expires_at'], scope=lv['scope'])
      else:
        token = new_token('lywl')
        c.execute('DELETE FROM widget_edit_leases WHERE message_id=?', (mid,))
        c.execute(
          'INSERT INTO widget_edit_leases(message_id,holder_principal_id,lease_token,scope,acquired_at,expires_at,taken_from_principal_id) '
          'VALUES(?,?,?,?,?,?,NULL)',
          (mid, actor['id'], token, eff_scope, now, expires),
        )
        row = self._active_lease_row(c, mid, now)
        event_action = 'acquired'
        self._emit_lease_event(c, w, event_action, row)
      lv = self._active_lease_view(c, actor, mid, now)
    if event_action in ('acquired', 'takeover'):
      self.events.notify()
    return dict(lease_token=token, holder=lv['holder'], scope=lv['scope'], expires_at=lv['expires_at'],
                ttl_seconds=int(WIDGET_LEASE_TTL), taken_over=(event_action == 'takeover'))

  def widget_lease_release(self, actor, mid, data=None):
    tok_arg = None
    if data is not None:
      if not isinstance(data, dict):
        raise ApiError(422, 'bad_lease_request')
      _fields(data, 'lease_token')
      tok_arg = data.get('lease_token')
      if tok_arg is not None and not isinstance(tok_arg, str):
        raise ApiError(422, 'bad_lease_request')
    released = False
    with self.db.tx() as c:
      w = self._widget(c, actor, mid)
      cur = c.execute('SELECT * FROM widget_edit_leases WHERE message_id=?', (mid,)).fetchone()
      if cur is not None and cur['holder_principal_id'] == actor['id']:
        if tok_arg is None or tok_arg == cur['lease_token']:
          now = self.now()
          c.execute('DELETE FROM widget_edit_leases WHERE message_id=?', (mid,))
          if cur['expires_at'] > now:
            self._emit_lease_event(c, w, 'released', None, actor=actor)
            released = True
    if released:
      self.events.notify()
    return {'released': released}

  def reopen_widget(self, actor, mid, data):
    if not isinstance(data, dict):
      raise ApiError(422, 'bad_reopen_payload')
    _fields(data, 'expected_rev reset_public')
    if type(data.get('expected_rev')) is not int:
      raise ApiError(422, 'bad_expected_rev')
    reset_public = data.get('reset_public', False)
    if type(reset_public) is not bool:
      raise ApiError(422, 'bad_reopen_payload')
    woken = False
    with self.db.tx() as c:
      w = self._widget(c, actor, mid)
      if w['mode'] != 'live':
        raise ApiError(400, 'static_widget', 'Static widgets cannot be reopened')
      if not w['ended']:
        raise ApiError(409, 'not_ended', 'Widget is already active')
      self._widget_reopen_check(c, actor, w, raise_err=True)
      if data['expected_rev'] != w['rev']:
        raise ApiError(409, 'stale_rev', current_rev=w['rev'])
      now = self.now()
      rev = w['rev'] + 1
      public = '{}' if reset_public else w['public_json']
      prev_reason = w['ended_reason']
      c.execute('DELETE FROM widget_edit_leases WHERE message_id=?', (mid,))
      editor = {k: actor[k] for k in ('id', 'handle', 'display_name', 'kind')}
      c.execute(
        'UPDATE widget_states SET ended=0,ended_at=NULL,ended_reason=NULL,ended_by_principal_id=NULL,'
        'public_json=?,rev=?,updated_at=?,last_edited_by_principal_id=?,last_edited_by_kind=?,'
        'last_edited_by_bot_token_id=NULL,last_edited_by_bot_label=NULL,last_edited_at=? WHERE message_id=?',
        (public, rev, now, actor['id'], 'principal', now, mid),
      )
      self._audit_lifecycle(
        c, mid, actor['id'], 'reopen',
        {'reset_public': reset_public, 'prev_ended_reason': prev_reason}, now, rev=rev,
      )
      woken = self._wake_widget_controller_in_tx(c, w, actor, now, kind='reopen', rev=rev)
      event = dict(
        conversation_id=w['conversation_id'], message_id=mid, rev=rev, ended=False,
        ended_reason=None, reopened=True, summary=w['summary'], bundle_sha256=w['bundle_sha256'],
        acked_actions=[], rejected_actions=[],
        author_principal_id=w['author_principal_id'],
        is_guest_author=(w['au_kind'] == 'guest'),
        last_edited_by=editor, last_edited_by_kind='principal',
        last_edited_by_bot_label=None, last_edited_at=now,
        bot=None, quiet_actions=bool(w['quiet_actions']),
        allow_collab_with_bot=bool(w['allow_collab_with_bot']),
        allow_guest_audio=bool(w['allow_guest_audio']),
        bot_event_seq=_bot_event_seq(c, mid),
        media_ids=self._widget_media_ids(c, mid),
        **_quiet_count_fields(c, w),
      )
      self.events.append(c, 'widget', **event)
    self.events.notify()
    if woken:
      self.delivery_cv_notify()
    return event

  def _collaborator_view(self, c, w):
    cid, mid = w['conversation_id'], w['message_id']
    raw_grants = list(c.execute('SELECT principal_id,effect,scope FROM widget_collaborators WHERE message_id=? '
                                'ORDER BY principal_id', (mid,)))
    everyone = any(r['principal_id'] is None and r['effect'] == 'allow' for r in raw_grants)
    grants = {r['principal_id']: (r['effect'], r['scope'] or 'state') for r in raw_grants if r['principal_id'] is not None}
    members = []
    for row in c.execute(
        "SELECT p.id,p.handle,p.display_name,p.kind,p.role FROM principals p WHERE p.status='admitted' AND "
        "((p.kind IN ('agent','owner') AND EXISTS (SELECT 1 FROM conversation_members cm "
        "WHERE cm.conversation_id=? AND cm.principal_id=p.id)) OR "
        "(p.kind='guest' AND EXISTS (" + GRANTED_CHATS +
        " AND i.guest_id=p.id AND cv.id=?))) ORDER BY p.id", (cid, cid)):
      member = dict(row)
      is_guest = row['kind'] == 'guest'
      reason = guest_widget_edit_reason(c, row, cid) if is_guest else None
      controller = row['id'] == w['controller_principal_id']
      is_default = (row['kind'] == 'owner') or (row['kind'] == 'agent' and row['role'] in ('consul', 'senator'))
      always = controller or is_default
      g = grants.get(row['id'])
      eff = g[0] if g else None
      sc = ('state' if is_guest else g[1]) if (g and eff == 'allow') else None
      member.update(
        effect=eff, scope=sc, layer1_allowed=reason is None, disabled_reason=reason,
        is_controller=controller, is_default_editor=is_default, always_allowed=always,
        can_grant_code=(not always and not is_guest),
      )
      members.append(member)
    collabs_out = []
    for pid, (eff, sc) in grants.items():
      entry = dict(principal_id=pid, effect=eff)
      if eff == 'allow':
        entry['scope'] = sc
      collabs_out.append(entry)
    return dict(message_id=mid, everyone=everyone, members=members, collaborators=collabs_out)

  def widget_collaborators(self, actor, mid, data=None):
    with (self.db.read() if data is None else self.db.tx()) as c:
      w = self._widget(c, actor, mid)
      if w['mode'] != 'live':
        raise ApiError(400, 'static_widget')
      if not self._is_collab_manager(c, actor, w):
        raise ApiError(403, 'not_controller')
      current = self._collaborator_view(c, w)
      if data is None:
        return current
      _fields(data, 'everyone collaborators')
      entries = data.get('collaborators', [])
      if not isinstance(entries, list) or ('everyone' not in data and not entries):
        raise ApiError(422, 'bad_collaborators')
      desired = {}
      if 'everyone' in data:
        if type(data['everyone']) is not bool:
          raise ApiError(422, 'bad_collaborators')
        desired[None] = ('allow', 'state') if data['everyone'] else None
      member_by_id = {p['id']: p for p in current['members']}
      editable = {p['id'] for p in current['members'] if not p['always_allowed']}
      previous = {row['principal_id']: (row['effect'], row.get('scope') or 'state') for row in current['collaborators']}
      # Allow cleanup after departure, even when the person no longer appears in members.
      removable = previous.keys() - editable - {w['controller_principal_id']}
      if removable:
        removable.difference_update(
          r[0] for r in c.execute("SELECT id FROM principals WHERE kind='owner' OR (kind='agent' AND role IN ('consul','senator'))")
        )
      for entry in entries:
        _fields(entry, 'principal_id effect scope')
        pid = _id(entry.get('principal_id'))
        if (pid in desired or 'effect' not in entry
            or entry['effect'] not in ('allow', 'deny', 'remove', None)):
          raise ApiError(422, 'bad_collaborator')
        effect = None if entry['effect'] == 'remove' else entry['effect']
        scope_raw = entry.get('scope')
        if scope_raw is not None and scope_raw not in ('state', 'code'):
          raise ApiError(422, 'bad_collaborator')
        if effect == 'allow':
          scope = scope_raw or 'state'
        else:
          if scope_raw == 'code':
            raise ApiError(422, 'bad_collaborator')
          scope = 'state'
        if pid not in editable and not (effect is None and pid in removable):
          raise ApiError(422, 'bad_collaborator')
        mem = member_by_id.get(pid)
        if effect == 'allow' and scope == 'code' and mem and mem['kind'] == 'guest':
          raise ApiError(422, 'guest_code_edit_forbidden', 'Guests cannot be granted code edit access')
        desired[pid] = (effect, scope) if effect is not None else None
      if current['everyone']:
        previous[None] = ('allow', 'state')
      before, after, now = {}, {}, self.now()
      for pid, spec in desired.items():
        if previous.get(pid) == spec:
          continue
        if pid is None:
          before['everyone'], after['everyone'] = current['everyone'], spec is not None
        else:
          pv = previous.get(pid)
          before.setdefault('collaborators', []).append(
            dict(principal_id=pid, effect=pv[0] if pv else None, scope=(pv[1] if pv and pv[0] == 'allow' else None))
          )
          after.setdefault('collaborators', []).append(
            dict(principal_id=pid, effect=spec[0] if spec else None, scope=(spec[1] if spec and spec[0] == 'allow' else None))
          )
        c.execute('DELETE FROM widget_collaborators WHERE message_id=? AND principal_id IS ?', (mid, pid))
        if spec is not None:
          c.execute('INSERT INTO widget_collaborators(message_id,principal_id,effect,scope,granted_by,granted_at) '
                    'VALUES(?,?,?,?,?,?)', (mid, pid, spec[0], spec[1], actor['id'], now))
      if not after:
        return current
      self._audit_widget(c, mid, actor, 'collaborator_change', before, after, now)
      self.events.append(c, 'widget', conversation_id=w['conversation_id'], message_id=mid, rev=w['rev'],
                         ended=bool(w['ended']), collaborators_changed=True,
                         last_edited_by=_person_meta(w, 'ed', 'last_edited_by_principal_id'),
                         last_edited_at=w['last_edited_at'],
                         bot_event_seq=_bot_event_seq(c, mid))
      result = self._collaborator_view(c, w)
    self.events.notify()
    return result

  def widget_audit(self, actor, mid, *, before_id=None, limit=50, include_all=False):
    with self.db.read() as c:
      w = self._widget(c, actor, mid, include_all=include_all)
      if type(limit) is not int or not 1 <= limit <= 100:
        raise ApiError(422, 'bad_widget_audit_page')
      cursor = _id(before_id) if before_id is not None else 2**63 - 1
      rows = c.execute('SELECT * FROM widget_state_audit WHERE message_id=? AND id<? ORDER BY id DESC LIMIT ?',
                       (mid, cursor, limit + 1)).fetchall()
      mask = for_viewer(self.db, actor)
      people = {}

      def person(pid):
        if pid not in people:
          p = self._principal(c, pid)
          public = {k: p[k] for k in ('id', 'handle', 'display_name', 'kind')} if p else None
          people[pid] = widget_person(c, actor, public)
        return people[pid]

      def snapshot(row, field):
        value = json.loads(row[field])
        if not mask:
          return value
        if row['event_kind'] == 'collaborator_change':
          for entry in value.get('collaborators', []):
            entry['person'] = person(entry.pop('principal_id'))
          return value
        return {k: mask.project(v, authored=True) for k, v in value.items()}

      entries = []
      for row in rows[:limit]:
        item = {k: row[k] for k in ('id', 'message_id', 'rev', 'event_kind', 'created_at')}
        if row['actor_kind'] == 'bot':
          bl = row['bot_label'] or 'Widget Bot'
          if mask:
            bl = mask.project(bl, authored=True)
          item.update(actor={'kind': 'bot', 'label': bl, 'display_name': bl},
                      actor_kind='bot', bot_label=bl,
                      fields=json.loads(row['fields_json']),
                      before=snapshot(row, 'before_json'), after=snapshot(row, 'after_json'))
          if not mask:
            item.update(bot_token_id=row['bot_token_id'], request_id=row['request_id'])
        else:
          item.update(actor=person(row['actor_principal_id']), actor_kind='principal',
                      fields=json.loads(row['fields_json']),
                      before=snapshot(row, 'before_json'), after=snapshot(row, 'after_json'))
          if not mask:
            item.update(actor_principal_id=row['actor_principal_id'], request_id=row['request_id'])
        entries.append(item)
      lc_rows = c.execute('SELECT * FROM widget_lifecycle_audit WHERE message_id=? ORDER BY id DESC LIMIT 50',
                          (mid,)).fetchall()
      lifecycle_events = []
      for lr in lc_rows:
        detail = json.loads(lr['detail_json'] or '{}')
        if mask and isinstance(detail, dict):
          detail = dict(detail)
          if 'taken_from_principal_id' in detail:
            detail['taken_from'] = person(detail.pop('taken_from_principal_id'))
          if 'reason' in detail:
            detail['reason'] = mask.project(detail['reason'], authored=True)
        lifecycle_events.append({
          'id': lr['id'], 'message_id': lr['message_id'], 'rev': lr['rev'],
          'event_kind': lr['event_kind'], 'actor': person(lr['actor_principal_id']),
          'detail': detail, 'created_at': lr['created_at'],
        })
      more = len(rows) > limit
      return dict(entries=mask.project(entries) if mask else entries, has_more=more,
                  next_before_id=entries[-1]['id'] if more else None,
                  lifecycle_events=mask.project(lifecycle_events) if mask else lifecycle_events,
                  code_events=self._code_events(c, actor, w, person))

  def patch_widget(self, actor, mid, data):
    bot_revoked = False
    ended = False
    allow_guest_audio_disabled = False
    woke_controller = False
    lease_released = False
    static_event = None
    with self._cloned_files() as files, self.db.tx() as c:
      w = self._widget(c, actor, mid)
      if not isinstance(data, dict):
        raise ApiError(422, 'bad_widget_patch')
      if w['mode'] == 'static':
        can_state, can_code = self._widget_edit_caps(c, actor, w)
        if not can_code:
          raise ApiError(403, 'not_collaborator')
        if LIVE_ONLY_FIELDS.intersection(data):
          raise ApiError(400, 'static_widget')
        _fields(data, 'expected_rev title summary html upload_id code_scope lease_token')
        if type(data.get('expected_rev')) is not int:
          raise ApiError(422, 'bad_expected_rev')
        if data['expected_rev'] != w['rev']:
          raise ApiError(409, 'stale_rev', current_rev=w['rev'])
        if 'html' in data and 'upload_id' in data:
          raise ApiError(422, 'choose_widget_bundle')
        now, cid = self.now(), w['conversation_id']
        lease_token = data.get('lease_token')
        if lease_token is not None and not isinstance(lease_token, str):
          raise ApiError(422, 'bad_widget_patch')
        cur_lease = self._active_lease_row(c, mid, now)
        if cur_lease is not None and cur_lease['holder_principal_id'] != actor['id']:
          lv = self._active_lease_view(c, actor, mid, now)
          raise ApiError(409, 'edit_locked', 'This widget is currently being edited by someone else.',
                         holder=lv['holder'], expires_at=lv['expires_at'], scope=lv['scope'])
        if cur_lease is not None and lease_token is not None and lease_token != cur_lease['lease_token']:
          lv = self._active_lease_view(c, actor, mid, now)
          raise ApiError(409, 'edit_locked', 'Edit lease token mismatch.',
                         holder=lv['holder'], expires_at=lv['expires_at'], scope=lv['scope'])
        if c.execute("SELECT 1 FROM widget_state_audit WHERE event_kind='state_edit' AND actor_kind='principal' "
                     "AND rev IS NOT NULL AND actor_principal_id=? AND created_at>? LIMIT 1 OFFSET 4",
                     (actor['id'], now - 10)).fetchone():
          raise ApiError(429, 'widget_edit_rate', retry_after=10)
        sha = w['bundle_sha256']
        uid = packed = None
        if 'html' in data:
          self._check_widget_upload_limits(c, actor, now, pending=False)
          packed = _pack(data['html'])
          sha = packed[0]
        elif 'upload_id' in data:
          uid = _id(data['upload_id'])
          sha = self._pending_widget_sha(c, actor, cid, uid, now)
        link, plan = self._prepare_code_edit(c, actor, w, data, sha, now)
        title = _text(data.get('title', w['title']), 100, 'title')
        summary = _text(data.get('summary', w['summary']), 500, 'summary')
        before, after = {}, {}
        for key, old, new in (('title', w['title'], title), ('summary', w['summary'], summary),
                              ('bundle_sha256', w['bundle_sha256'], sha)):
          if old != new:
            before[key] = old
            after[key] = new
        if not after:
          raise ApiError(422, 'bad_widget_patch')
        if summary != w['summary']:
          body = w['body'].removesuffix(w['summary']) + summary
          if len(body) > self.settings.max_message_chars:
            raise ApiError(413, 'body_too_long')
          conv = c.execute('SELECT * FROM conversations WHERE id=?', (cid,)).fetchone()
          self.message_hook_warnings(actor, conv, body, False, False, False, False, False, c=c, has_agent_target=False)
          c.execute('UPDATE messages SET body=? WHERE id=?', (body, mid))
        new_bundle = ('html' in data) or ('upload_id' in data)
        new_author_id = w['author_principal_id']
        is_guest_author = (w['au_kind'] == 'guest')
        if new_bundle and sha != w['bundle_sha256']:
          new_author_id = actor['id']
          is_guest_author = False
        if packed or uid is not None:
          self._bind_widget_upload(c, actor, cid, mid, uid, packed, now)
        rev = w['rev'] + 1
        editor = {k: actor[k] for k in ('id', 'handle', 'display_name', 'kind')}
        self._audit_widget(c, mid, actor, 'state_edit', before, after, now, rev)
        c.execute('UPDATE widget_states SET title=?,summary=?,bundle_sha256=?,author_principal_id=?,rev=?,updated_at=?,'
                  'last_edited_by_principal_id=?,last_edited_by_kind=?,last_edited_by_bot_token_id=NULL,'
                  'last_edited_by_bot_label=NULL,last_edited_at=? WHERE message_id=?',
                  (title, summary, sha, new_author_id, rev, now, actor['id'], 'principal', now, mid))
        if cur_lease is not None and lease_token == cur_lease['lease_token']:
          c.execute('DELETE FROM widget_edit_leases WHERE message_id=?', (mid,))
          self._emit_lease_event(c, w, 'released', None, actor=actor)
          lease_released = True
        event = dict(conversation_id=cid, message_id=mid, rev=rev, ended=False, summary=summary, bundle_sha256=sha,
                     acked_actions=[], rejected_actions=[],
                     author_principal_id=new_author_id, is_guest_author=is_guest_author,
                     last_edited_by=editor, last_edited_by_kind='principal',
                     last_edited_by_bot_label=None, last_edited_at=now,
                     bot=None, quiet_actions=False, allow_collab_with_bot=False,
                     allow_guest_audio=False, bot_event_seq=0,
                     media_ids=self._widget_media_ids(c, mid))
        self.events.append(c, 'widget', **event)
        self._finish_code_edit(c, actor, w, link, plan, sha, rev, now, files, media_sent=False, media_changed=False)
        static_event = event
    if static_event is not None:
      self.events.notify()
      return static_event
    with self._cloned_files() as files, self.db.tx() as c:
      w = self._widget(c, actor, mid)
      if 'allow_guest_audio' in data and actor['kind'] != 'owner':
        raise ApiError(403, 'owner_only', 'only the Owner may change allow_guest_audio')
      controller = actor['id'] == w['controller_principal_id']
      can_state, can_code = self._widget_edit_caps(c, actor, w, ignore_ended=True)
      if controller:
        self._widget_access(c, actor, w['conversation_id'], post=True)
        _fields(data, 'expected_rev public summary title ended private_states ack_actions reject_actions '
                      'upload_id html code_scope chat allow_collab_with_bot media_attachment_ids lease_token')
      else:
        if not (can_state or can_code):
          raise ApiError(403, 'not_collaborator')
        owner_allowed_ctrl = {'media_attachment_ids'} if actor['kind'] == 'owner' else set()
        forbidden_set = set(CTRL_ONLY_FIELDS - owner_allowed_ctrl)
        if actor['kind'] != 'owner':
          forbidden_set.add('media_attachment_ids')
        if not can_code:
          forbidden_set.update(('html', 'upload_id', 'code_scope'))
        forbidden = sorted(forbidden_set.intersection(data))
        if forbidden:
          raise ApiError(403, 'collaborator_field_forbidden', fields=forbidden)
        allowed_fields = (
          'expected_rev public summary title chat lease_token'
          + (' html upload_id code_scope' if can_code else '')
          + (' allow_guest_audio media_attachment_ids' if actor['kind'] == 'owner' else '')
        )
        _fields(data, allowed_fields)
        if not (EDIT_FIELDS | {'html', 'upload_id'}).intersection(data) and not (
            actor['kind'] == 'owner' and ({'allow_guest_audio', 'media_attachment_ids'} & set(data))):
          raise ApiError(422, 'bad_widget_patch')
      _expect(w, data)
      now = self.now()
      lease_token = data.get('lease_token')
      if lease_token is not None and not isinstance(lease_token, str):
        raise ApiError(422, 'bad_widget_patch')
      cur_lease = self._active_lease_row(c, mid, now)
      bypass_lease = controller and actor['kind'] == 'agent'
      if EDITOR_LOCK_FIELDS.intersection(data) and not bypass_lease:
        if cur_lease is not None and cur_lease['holder_principal_id'] != actor['id']:
          lv = self._active_lease_view(c, actor, mid, now)
          raise ApiError(409, 'edit_locked', 'This widget is currently being edited by someone else.',
                         holder=lv['holder'], expires_at=lv['expires_at'], scope=lv['scope'])
        if cur_lease is not None and lease_token is not None and lease_token != cur_lease['lease_token']:
          lv = self._active_lease_view(c, actor, mid, now)
          raise ApiError(409, 'edit_locked', 'Edit lease token mismatch.',
                         holder=lv['holder'], expires_at=lv['expires_at'], scope=lv['scope'])
      old_media_ids = self._widget_media_ids(c, mid)
      new_media_ids = (
        self._validate_widget_media_ids(actor, data['media_attachment_ids'])
        if 'media_attachment_ids' in data else old_media_ids
      )
      allow_guest_audio = w['allow_guest_audio']
      if 'allow_guest_audio' in data:
        if type(data['allow_guest_audio']) is not bool:
          raise ApiError(422, 'bad_widget_patch')
        allow_guest_audio = int(data['allow_guest_audio'])
        allow_guest_audio_disabled = bool(w['allow_guest_audio']) and not allow_guest_audio
      rev, cid = w['rev'] + 1, w['conversation_id']
      active_bot = self._active_bot_for_widget(c, mid)
      if active_bot is not None and active_bot['expires_at'] <= now:
        self._revoke_widget_bot_in_tx(c, w, active_bot, now, reason='expired', emit_event=False)
        active_bot = None
        bot_revoked = True
      if (not controller and 'public' in data and active_bot is not None
          and active_bot['scope_write_public'] and not w['allow_collab_with_bot']):
        raise ApiError(409, 'bot_managed', 'Public state is currently managed by an active widget bot')
      allow_collab = w['allow_collab_with_bot']
      if controller and 'allow_collab_with_bot' in data:
        if type(data['allow_collab_with_bot']) is not bool:
          raise ApiError(422, 'bad_widget_patch')
        allow_collab = int(data['allow_collab_with_bot'])
      sha = w['bundle_sha256']
      uid = packed = None
      if 'html' in data and 'upload_id' in data:
        raise ApiError(422, 'choose_widget_bundle')
      if 'html' in data:
        self._check_widget_upload_limits(c, actor, now, pending=False)
        packed = _pack(data['html'])
        sha = packed[0]
      elif 'upload_id' in data:
        uid = _id(data['upload_id'])
        sha = self._pending_widget_sha(c, actor, cid, uid, now)
      link, plan = self._prepare_code_edit(c, actor, w, data, sha, now)
      new_bundle = ('html' in data) or ('upload_id' in data)
      new_author_id = w['author_principal_id']
      is_guest_author = (w['au_kind'] == 'guest')
      if new_bundle and sha != w['bundle_sha256']:
        # Non-identical bundle replacement updates current authorship; identical-byte swap never elevates trust.
        new_author_id = actor['id']
        is_guest_author = (actor['kind'] == 'guest')
      title = _text(data.get('title', w['title']), 100, 'title')
      summary = _text(data.get('summary', w['summary']), 500, 'summary')
      public = _json(data['public'], 16384) if 'public' in data else w['public_json']
      if not controller:
        chat = _chat_body(data['chat']) if 'chat' in data else None
        if actor['kind'] == 'guest':
          mask = for_viewer(self.db, actor)
          if any(mask.project(data[k], authored=True) != data[k] for k in EDIT_FIELDS.intersection(data)):
            raise ApiError(422, 'widget_content_redacted')
          self._check_guest_post_limits(c, actor, cid, now)
        if c.execute("SELECT 1 FROM widget_state_audit WHERE event_kind='state_edit' AND actor_kind='principal' "
                     "AND rev IS NOT NULL "
                     "AND actor_principal_id=? AND created_at>? LIMIT 1 OFFSET 4", (actor['id'], now - 10)).fetchone():
          raise ApiError(429, 'widget_edit_rate', retry_after=10)
        before, after = {}, {}
        for key, old, new in (('title', w['title'], title), ('summary', w['summary'], summary),
                              ('public', w['public_json'], public), ('chat', None, chat),
                              ('bundle_sha256', w['bundle_sha256'], sha),
                              ('allow_guest_audio', bool(w['allow_guest_audio']), bool(allow_guest_audio)),
                              ('media_attachment_ids', old_media_ids, new_media_ids)):
          if key in data and old != new:
            before[key] = json.loads(old) if key == 'public' else old
            after[key] = json.loads(new) if key == 'public' else new
        if new_bundle and sha != w['bundle_sha256']:
          before['bundle_sha256'] = w['bundle_sha256']
          after['bundle_sha256'] = sha
        if not after:
          raise ApiError(422, 'bad_widget_patch')
      ended = data.get('ended', False)
      ack, reject = data.get('ack_actions', []), data.get('reject_actions', [])
      if type(ended) is not bool or not isinstance(ack, list) or not isinstance(reject, list):
        raise ApiError(422, 'bad_widget_patch')
      if 'private_states' in data:
        if is_guest_author:
          raise ApiError(403, 'guest_private_states_forbidden',
                         'private_states are locked on Guest-authored widgets')
        self._change_private(c, mid, self._private_changes(c, cid, data['private_states']), rev, now)
      for aid in ack:
        self._resolve_widget_action(c, w, aid, 'applied', now, rev=rev)
      rejected = []
      for item in reject:
        _fields(item, 'id reason')
        self._resolve_widget_action(c, w, item.get('id'), 'rejected', now, reason=_text(item.get('reason'), 240, 'reason'))
        rejected.append(item['id'])
      ended_reason = w['ended_reason'] if 'ended_reason' in w.keys() else None
      ended_by = w['ended_by_principal_id'] if 'ended_by_principal_id' in w.keys() else None
      if ended:
        ended_reason = 'owner' if actor['kind'] == 'owner' else 'controller'
        ended_by = actor['id']
        c.execute('DELETE FROM widget_private_states WHERE message_id=?', (mid,))
        c.execute('DELETE FROM widget_bot_checkpoints WHERE widget_message_id=?', (mid,))
        c.execute('DELETE FROM widget_edit_leases WHERE message_id=?', (mid,))
        if active_bot is not None:
          rejected.extend(self._revoke_widget_bot_in_tx(
            c, w, active_bot, now, reason='widget_ended', purge_checkpoint=True, emit_event=False,
          ))
          active_bot = None
          bot_revoked = True
        for row in c.execute("SELECT id FROM widget_actions WHERE widget_message_id=? AND status='pending'", (mid,)).fetchall():
          self._resolve_widget_action(c, w, row[0], 'rejected', now, reason='Widget ended')
          rejected.append(row[0])
        self._audit_lifecycle(c, mid, actor['id'], 'end', {'ended_reason': ended_reason}, now, rev=rev)
      elif new_bundle and sha != w['bundle_sha256'] and active_bot is not None:
        rejected.extend(self._revoke_widget_bot_in_tx(
          c, w, active_bot, now, reason='bundle_swapped', emit_event=False,
        ))
        active_bot = None
        bot_revoked = True
      if summary != w['summary']:
        body = w['body'].removesuffix(w['summary']) + summary
        if len(body) > self.settings.max_message_chars:
          raise ApiError(413, 'body_too_long')
        conv = c.execute('SELECT * FROM conversations WHERE id=?', (cid,)).fetchone()
        self.message_hook_warnings(actor, conv, body, False, False, False, False, False, c=c, has_agent_target=False)
        c.execute('UPDATE messages SET body=? WHERE id=?', (body, mid))
      ed_kind = w['last_edited_by_kind']
      ed_bot_id = w['last_edited_by_bot_token_id']
      ed_bot_label = w['last_edited_by_bot_label']
      if ed_kind == 'bot':
        editor = {'kind': 'bot', 'label': ed_bot_label, 'display_name': ed_bot_label}
      else:
        editor = _person_meta(w, 'ed', 'last_edited_by_principal_id')
      edited_at = w['last_edited_at']
      if not controller:
        if 'media_attachment_ids' in data:
          self._check_and_bind_widget_media(c, actor, cid, mid, new_media_ids, now, existing_ids=old_media_ids)
        self._audit_widget(c, mid, actor, 'state_edit', before, after, now, rev)
        editor = {k: actor[k] for k in ('id', 'handle', 'display_name', 'kind')}
        ed_kind, ed_bot_id, ed_bot_label = 'principal', None, None
        edited_at = now
      else:
        if 'media_attachment_ids' in data:
          self._check_and_bind_widget_media(c, actor, cid, mid, new_media_ids, now, existing_ids=old_media_ids)
        if ed_kind == 'bot' and (
            public != w['public_json'] or summary != w['summary'] or title != w['title']
            or new_media_ids != old_media_ids or sha != w['bundle_sha256']):
          editor = None
          ed_kind, ed_bot_id, ed_bot_label = None, None, None
          edited_at = now
      if 'chat' in data:
        self._append_widget_chat(c, actor, w, _chat_body(data['chat']) if controller else chat, now)
      if packed or uid is not None:
        self._bind_widget_upload(c, actor, cid, mid, uid, packed, now)
      c.execute('UPDATE widget_states SET public_json=?,summary=?,title=?,ended=?,ended_at=?,ended_reason=?,'
                'ended_by_principal_id=?,rev=?,updated_at=?,'
                'bundle_sha256=?,author_principal_id=?,allow_collab_with_bot=?,allow_guest_audio=?,'
                'last_edited_by_principal_id=?,last_edited_by_kind=?,last_edited_by_bot_token_id=?,'
                'last_edited_by_bot_label=?,last_edited_at=? WHERE message_id=?',
                (public, summary, title, int(ended), now if ended else None,
                 ended_reason if ended else None, ended_by if ended else None,
                 rev, now, sha, new_author_id,
                 allow_collab, allow_guest_audio,
                 editor['id'] if (editor and ed_kind != 'bot') else None,
                 ed_kind, ed_bot_id, ed_bot_label, edited_at, mid))
      if not ended and cur_lease is not None and lease_token == cur_lease['lease_token'] and cur_lease['holder_principal_id'] == actor['id']:
        c.execute('DELETE FROM widget_edit_leases WHERE message_id=?', (mid,))
        self._emit_lease_event(c, w, 'released', None, actor=actor)
        lease_released = True
      if new_bundle and sha != w['bundle_sha256'] and not controller and actor['kind'] != 'guest':
        woke_controller = self._wake_widget_controller_in_tx(c, w, actor, now, kind='bundle', rev=rev)
      bot_proj = _bot_view(active_bot, dict(w, ended=int(ended)), now, admin=False) if active_bot is not None else None
      event = dict(conversation_id=cid, message_id=mid, rev=rev, ended=ended,
                   ended_reason=(ended_reason if ended else None), summary=summary, bundle_sha256=sha,
                   acked_actions=ack, rejected_actions=rejected,
                   author_principal_id=new_author_id, is_guest_author=is_guest_author,
                   last_edited_by=editor, last_edited_by_kind=ed_kind,
                   last_edited_by_bot_label=ed_bot_label, last_edited_at=edited_at,
                   bot=bot_proj, quiet_actions=bool(w['quiet_actions']),
                   allow_collab_with_bot=bool(allow_collab),
                   allow_guest_audio=bool(allow_guest_audio),
                   bot_event_seq=_bot_event_seq(c, mid),
                   media_ids=new_media_ids,
                   **_quiet_count_fields(c, w))
      self.events.append(c, 'widget', **event)
      copy_bot_stopped, copy_controller_woken = self._finish_code_edit(
        c, actor, w, link, plan, sha, rev, now, files,
        media_sent='media_attachment_ids' in data, media_changed=new_media_ids != old_media_ids,
      )
      bot_revoked = bot_revoked or copy_bot_stopped
      woke_controller = woke_controller or copy_controller_woken
    if ended:
      self._drop_audio_sessions_for_widget(mid, reason='widget_ended')
    elif allow_guest_audio_disabled:
      self._drop_audio_sessions_for_widget(mid, guest_only=True, reason='guest_audio_disabled')
    self.events.notify()
    if woke_controller:
      self.delivery_cv_notify()
    if bot_revoked:
      self._widget_bot_notify()
    return event

  def _action_event(self, c, w, receipt, *, rev=None):
    self.events.append(c, 'widget_action', conversation_id=w['conversation_id'], message_id=w['message_id'],
                       action_message_id=receipt['action_message_id'], action_id=receipt['id'],
                       status=receipt['status'], rev=w['rev'] if rev is None else rev)

  def resolve_widget_action(self, actor, mid, aid, rejection=None):
    with self.db.tx() as c:
      w = self._widget(c, actor, mid, controller=rejection is not None)
      if rejection is None:
        receipt = self._resolve_widget_action(c, w, aid, 'withdrawn', self.now(), actor_id=actor['id'])
      else:
        _fields(rejection, 'reason')
        reason = _text(rejection.get('reason'), 240, 'reason')
        receipt = self._resolve_widget_action(c, w, aid, 'rejected', self.now(), reason=reason)
      self._action_event(c, w, receipt)
    self.events.notify()
    # The idempotency key is only for the submitting viewer.
    if rejection is not None:
      receipt.pop('client_action_id')
    return {'action': receipt}

  @staticmethod
  def _parse_int_id_list(val):
    if not isinstance(val, list):
      return None
    out = []
    for item in val:
      if type(item) is not int or not 0 < item < 2**63:
        return None
      out.append(item)
    return out

  @classmethod
  def _load_action_provenance_in_tx(cls, c, mid, aid):
    row = c.execute(
      'SELECT detail_json FROM widget_bot_events '
      "WHERE widget_message_id=? AND bot_token_id=0 AND event_kind='action_provenance' AND idempotency_key=?",
      (mid, f'action_provenance:{int(aid)}'),
    ).fetchone()
    if row is None:
      return None
    try:
      detail = json.loads(row['detail_json'])
    except (TypeError, ValueError):
      return None
    if not isinstance(detail, dict):
      return None
    if type(detail.get('action_id')) is not int or detail['action_id'] != int(aid):
      return None
    guest_origins = cls._parse_int_id_list(detail.get('guest_origins'))
    wake_revs = cls._parse_int_id_list(detail.get('wake_revs'))
    if guest_origins is None or wake_revs is None:
      return None
    return {'guest_origins': guest_origins, 'wake_revs': wake_revs, 'detail': detail}

  @classmethod
  def _wake_event_guest_origins_in_tx(cls, c, mid, pid, wake_rows):
    if not wake_rows:
      return set()
    matched_wake_ids = {int(r['id']) for r in wake_rows}
    matched_bot_revs = {(int(r['bot_token_id']), int(r['rev'])) for r in wake_rows}
    origins = set()
    for row in c.execute(
      "SELECT bot_token_id, detail_json FROM widget_bot_events WHERE widget_message_id=? AND event_kind='wake'",
      (mid,),
    ).fetchall():
      try:
        detail = json.loads(row['detail_json'])
      except (TypeError, ValueError):
        continue
      if not isinstance(detail, dict):
        continue
      wids = cls._parse_int_id_list(detail.get('wake_ids'))
      matched = bool(wids is not None and matched_wake_ids.intersection(wids))
      if not matched:
        ev_rev = detail.get('rev')
        if type(ev_rev) is int and (int(row['bot_token_id']), ev_rev) in matched_bot_revs:
          woken = detail.get('woken')
          deduped = detail.get('deduped')
          if (isinstance(woken, list) and pid in woken) or (isinstance(deduped, list) and pid in deduped):
            matched = True
      if matched:
        gids = cls._parse_int_id_list(detail.get('guest_origins'))
        if gids:
          origins.update(gids)
    return origins

  @classmethod
  def _widget_guest_origins_in_tx(cls, c, w, *, bot_id=None, revs=None):
    """Collect originating Guest principals for #365 wake restriction enforcement."""
    guest_origins = set()
    if w['oc_kind'] == 'guest' and w['original_creator_principal_id'] is not None:
      guest_origins.add(w['original_creator_principal_id'])
    if w['au_kind'] == 'guest' and w['author_principal_id'] is not None:
      guest_origins.add(w['author_principal_id'])
    if (w['last_edited_by_kind'] != 'bot' and w['ed_kind'] == 'guest'
        and w['last_edited_by_principal_id'] is not None):
      guest_origins.add(w['last_edited_by_principal_id'])
    rev_set = sorted({int(r) for r in (revs if revs is not None else (w['rev'],))})
    if not rev_set:
      return guest_origins
    marks = ','.join('?' for _ in rev_set)
    if bot_id is not None:
      rows = c.execute(
        'SELECT DISTINCT a.actor_principal_id FROM widget_actions a '
        "JOIN principals p ON p.id=a.actor_principal_id WHERE a.widget_message_id=? AND p.kind='guest' "
        f"AND ((a.status='applied' AND a.applied_rev IN ({marks})) OR (a.status='pending' AND a.claimed_by_bot_id=?))",
        (w['message_id'], *rev_set, bot_id),
      ).fetchall()
      auth_rows = c.execute(
        "SELECT DISTINCT a.id FROM widget_actions a WHERE a.widget_message_id=? AND a.authority='guest' "
        f"AND ((a.status='applied' AND a.applied_rev IN ({marks})) OR (a.status='pending' AND a.claimed_by_bot_id=?))",
        (w['message_id'], *rev_set, bot_id),
      ).fetchall()
    else:
      rows = c.execute(
        'SELECT DISTINCT a.actor_principal_id FROM widget_actions a '
        "JOIN principals p ON p.id=a.actor_principal_id WHERE a.widget_message_id=? AND p.kind='guest' "
        f"AND a.status='applied' AND a.applied_rev IN ({marks})",
        (w['message_id'], *rev_set),
      ).fetchall()
      auth_rows = c.execute(
        "SELECT DISTINCT a.id FROM widget_actions a WHERE a.widget_message_id=? AND a.authority='guest' "
        f"AND a.status='applied' AND a.applied_rev IN ({marks})",
        (w['message_id'], *rev_set),
      ).fetchall()
    for gr in rows:
      guest_origins.add(gr[0])
    for ar in auth_rows:
      prov = cls._load_action_provenance_in_tx(c, w['message_id'], ar[0])
      if prov is not None:
        guest_origins.update(prov['guest_origins'])
    return guest_origins

  def widget_action(self, actor, mid, data):
    _fields(data, 'expected_rev action payload client_action_id chat')
    key = _text(data.get('client_action_id'), 128, 'client_action_id')
    action = data.get('action')
    if not isinstance(action, str) or not re.fullmatch('[A-Za-z0-9_.-]{1,64}', action):
      raise ApiError(422, 'bad_action')
    reject_secrets(action)
    payload = _json(data.get('payload', {}), 2048)
    pid = actor['id']
    bot_offline_err = False
    bot_woken = False
    controller_woken = False
    with self.db.tx() as c:
      w = self._widget(c, actor, mid, post=True)
      if w['quiet_actions'] and 'chat' in data:
        raise ApiError(422, 'quiet_action_chat', 'paired chat is not allowed on quiet_actions widgets')
      chat = _chat_body(data['chat']) if 'chat' in data else None
      cid, ctrl, now = w['conversation_id'], w['controller_principal_id'], self.now()
      prev = c.execute('SELECT * FROM widget_actions WHERE widget_message_id=? AND actor_principal_id=? '
                       'AND client_action_id=?', (mid, pid, key)).fetchone()
      if prev:
        saved = c.execute('SELECT body_sha256 FROM widget_chat_receipts WHERE action_id=?', (prev['id'],)).fetchone()
        if ((prev['expected_rev'], prev['action'], prev['payload_json'], saved[0] if saved else None)
            != (_id(data.get('expected_rev')), action, payload, _chat_digest(chat))):
          raise ApiError(409, 'client_action_id_conflict')
        b_row = self._latest_bot_for_widget(c, mid)
        b_label = b_row['label'] if b_row else None
        return {'action': _receipt(prev, bot_label=b_label)}
      _expect(w, data)
      is_guest_author = (w['au_kind'] == 'guest')
      # Server-authenticated wake provenance: exact-rev wakes (including post-ack retries) or any
      # still in-flight wake delivery for (widget, actor) keep guest authority across next hops.
      wake_rows = c.execute(
        'SELECT wb.id, wb.rev, wb.bot_token_id FROM widget_bot_wakes wb '
        'LEFT JOIN message_deliveries md '
        '  ON md.message_id=wb.wake_message_id AND md.recipient_id=wb.target_principal_id '
        'WHERE wb.widget_message_id=? AND wb.target_principal_id=? '
        '  AND (wb.rev=? OR (md.id IS NOT NULL AND md.delivered_at IS NULL '
        '                   AND md.failed_at IS NULL AND md.cancelled_at IS NULL))',
        (mid, pid, w['rev']),
      ).fetchall()
      from_bot_wake = bool(wake_rows)
      guest_authority = is_guest_author or from_bot_wake
      bot = self._active_bot_for_widget(c, mid)
      if bot is not None and bot['expires_at'] <= now:
        self._revoke_widget_bot_in_tx(c, w, bot, now, reason='expired')
        bot = None
      route_to_bot = False
      if bot is not None and bot['scope_consume_actions']:
        ref = bot['last_seen_at'] if bot['last_seen_at'] is not None else bot['created_at']
        offline = (now - ref) > BOT_OFFLINE_SECONDS
        if not offline:
          route_to_bot = True
        elif bot['delivery_mode'] == 'bot_strict':
          self._settle_bot_pending_actions_in_tx(c, w, bot['id'], now, reason=BOT_OFFLINE_REASON)
          bot_offline_err = True
        # bot_fallback while offline falls through to controller routing.
      if not bot_offline_err:
        origin_guest_ids = []
        if guest_authority:
          origin_revs = {w['rev'], *(int(r['rev']) for r in wake_rows)}
          live_origins = self._widget_guest_origins_in_tx(
            c, w, bot_id=(bot['id'] if bot is not None else None), revs=origin_revs,
          )
          wake_origins = self._wake_event_guest_origins_in_tx(c, mid, pid, wake_rows)
          origin_set = live_origins | wake_origins
          if actor['kind'] == 'guest':
            origin_set.add(pid)
          origin_guest_ids = sorted(origin_set)
        if not route_to_bot:
          if not self._admitted_agent_member(c, cid, ctrl):
            raise ApiError(409, 'controller_unavailable')
          if guest_authority and not self._controller_supports_guest_widgets(c, ctrl, now):
            raise ApiError(409, 'controller_unavailable')
          # A payload becomes an agent turn, so the unified guest-to-agent wake matrix still applies.
          if actor['kind'] == 'guest' and not self.guest_can_wake(c, pid, cid, ctrl):
            raise ApiError(403, 'guest_agent_disabled')
          if guest_authority:
            for gid in origin_guest_ids:
              if not self.guest_can_wake(c, gid, cid, ctrl):
                raise ApiError(403, 'guest_agent_disabled')
        if c.execute("SELECT 1 FROM widget_actions WHERE widget_message_id=? AND actor_principal_id=? AND status='pending'",
                     (mid, pid)).fetchone():
          raise ApiError(409, 'action_busy')
        if c.execute('SELECT 1 FROM widget_actions WHERE widget_message_id=? AND actor_principal_id=? AND created_at>? '
                     'LIMIT 1 OFFSET 4', (mid, pid, now - 10)).fetchone():
          raise ApiError(429, 'widget_action_rate', retry_after=10)
        if is_guest_author and c.execute(
            'SELECT 1 FROM widget_actions WHERE widget_message_id=? AND created_at>? LIMIT 1 OFFSET 29',
            (mid, now - 60)).fetchone():
          raise ApiError(429, 'widget_action_rate', retry_after=60)
        if actor['kind'] == 'guest':
          self._check_guest_post_limits(c, actor, cid, now)
        authority = 'guest' if guest_authority else None
        quiet = int(bool(w['quiet_actions']))
        target = 'bot' if route_to_bot else 'controller'
        aid = c.execute(
          'INSERT INTO widget_actions(widget_message_id,actor_principal_id,expected_rev,action,payload_json,'
          'client_action_id,created_at,authority,delivery_target,quiet) VALUES(?,?,?,?,?,?,?,?,?,?)',
          (mid, pid, w['rev'], action, payload, key, now, authority, target, quiet),
        ).lastrowid
        if authority == 'guest':
          prov_detail = {
            'action_id': aid,
            'expected_rev': int(w['rev']),
            'from_bot_wake': bool(from_bot_wake),
            'is_guest_author': bool(is_guest_author),
            'wake_ids': sorted({int(r['id']) for r in wake_rows}),
            'wake_revs': sorted({int(r['rev']) for r in wake_rows}),
            'guest_origins': origin_guest_ids,
          }
          c.execute(
            'INSERT INTO widget_bot_events(widget_message_id,bot_token_id,bot_label,event_kind,'
            'idempotency_key,detail_json,created_at) VALUES(?,?,?,?,?,?,?)',
            (mid, 0, '', 'action_provenance', f'action_provenance:{aid}', json.dumps(prov_detail), now),
          )
        if not route_to_bot:
          if quiet:
            body = f"Widget #{mid} quiet action #{aid} at rev {w['rev']}"
          else:
            body = f"Widget #{mid} action {aid} from principal {pid} at rev {w['rev']}: {action}"
          msg = c.execute(
            'INSERT INTO messages(conversation_id,sender_id,recipient_id,body,mode,priority,state,created_at,'
            "message_kind,widget_message_id,source) VALUES(?,?,?,?,'queue',0,'waiting',?,'widget_action',?,?)",
            (cid, pid, ctrl, body, now, mid, 'guest_api' if actor['kind'] == 'guest' else 'human'),
          ).lastrowid
          c.execute('UPDATE widget_actions SET action_message_id=? WHERE id=?', (msg, aid))
          c.execute('INSERT INTO message_deliveries(message_id,recipient_id,created_at) VALUES(?,?,?)', (msg, ctrl, now))
          controller_woken = True
        else:
          bot_woken = True
        # A paired Guest write accounts for both public entries. A failed chat rolls back the entire action.
        if chat is not None:
          self._append_widget_chat(c, actor, w, chat, now, action_id=aid)
        receipt = _receipt(
          c.execute('SELECT * FROM widget_actions WHERE id=?', (aid,)).fetchone(),
          bot_label=bot['label'] if route_to_bot else None,
        )
        self._action_event(c, w, receipt)
    self.events.notify()
    if bot_offline_err:
      raise ApiError(409, 'bot_offline', BOT_OFFLINE_REASON)
    if bot_woken:
      self._widget_bot_notify()
    if controller_woken:
      self.delivery_cv_notify()
    return {'action': receipt}

  # --- widget bot lifecycle & operations (Task #368, Schema v52) -----------

  def _parse_bot_scopes(self, raw):
    if raw is None:
      return {s: 0 for s in BOT_SCOPES}
    out = {s: 0 for s in BOT_SCOPES}
    if isinstance(raw, list):
      for name in raw:
        if not isinstance(name, str) or name not in BOT_SCOPES:
          raise ApiError(422, 'bad_bot_scope', f'invalid or forbidden widget bot scope: {name}')
        out[name] = 1
      return out
    if isinstance(raw, dict):
      for name, val in raw.items():
        if not isinstance(name, str) or name not in BOT_SCOPES or type(val) is not bool:
          raise ApiError(422, 'bad_bot_scope', f'invalid or forbidden widget bot scope: {name}')
        out[name] = int(val)
      return out
    raise ApiError(422, 'bad_bot_scope', 'scopes must be a list or object of known scope names')

  def widget_bot_issue(self, actor, mid, data):
    _fields(data, 'label scopes delivery_mode ttl_seconds allow_collab_with_bot')
    akeys = actor.keys()
    if actor['kind'] not in ('owner', 'agent') or 'guest_digest' in akeys or 'shell_session_hash' in akeys:
      raise ApiError(403, 'forbidden', 'only the Owner or Home controller agent may issue a widget bot token')
    label = _text(data.get('label'), 40, 'bot_label')
    scopes = self._parse_bot_scopes(data.get('scopes'))
    delivery_mode = data.get('delivery_mode', 'bot_strict')
    if delivery_mode not in ('bot_strict', 'bot_fallback'):
      raise ApiError(422, 'bad_delivery_mode', 'delivery_mode must be bot_strict or bot_fallback')
    ttl = data.get('ttl_seconds', BOT_DEFAULT_TTL)
    if type(ttl) is not int or ttl < BOT_MIN_TTL or ttl > BOT_OWNER_MAX_TTL:
      raise ApiError(422, 'bad_ttl', f'ttl_seconds must be between {BOT_MIN_TTL} and {BOT_OWNER_MAX_TTL}')
    if actor['kind'] != 'owner' and ttl > BOT_AGENT_MAX_TTL:
      raise ApiError(403, 'ttl_exceeds_limit', f'non-Owner ttl_seconds may not exceed {BOT_AGENT_MAX_TTL}')
    allow_collab_in = data.get('allow_collab_with_bot')
    if allow_collab_in is not None and type(allow_collab_in) is not bool:
      raise ApiError(422, 'bad_widget')
    raw_token = new_token('lywb')
    thash = token_hash(raw_token)
    tprefix = raw_token[:12]
    with self.db.tx() as c:
      w = self._widget(c, actor, mid, post=True)
      if w['mode'] != 'live':
        raise ApiError(400, 'static_widget')
      if w['ended']:
        raise ApiError(409, 'widget_ended')
      if actor['kind'] != 'owner' and actor['id'] != w['controller_principal_id']:
        raise ApiError(403, 'not_controller')
      if w['au_kind'] == 'guest':
        raise ApiError(403, 'guest_widget_bot_forbidden', 'Guest-authored widgets cannot issue bot tokens')
      cid = w['conversation_id']
      if not self._conv_writable_for_bot(c, cid):
        raise ApiError(403, 'conversation_archived', 'conversation is not writable')
      if not self._admitted_agent_member(c, cid, w['controller_principal_id']):
        raise ApiError(409, 'controller_unavailable')
      now = self.now()
      prior = self._active_bot_for_widget(c, mid)
      if prior is not None:
        self._revoke_widget_bot_in_tx(c, w, prior, now, reason='replaced', emit_event=False)
      allow_collab = int(allow_collab_in) if allow_collab_in is not None else w['allow_collab_with_bot']
      if allow_collab_in is not None:
        c.execute('UPDATE widget_states SET allow_collab_with_bot=?, updated_at=? WHERE message_id=?',
                  (allow_collab, now, mid))
      expires_at = now + ttl
      bid = c.execute(
        'INSERT INTO widget_bot_tokens(token_hash,token_prefix,widget_message_id,controller_principal_id,'
        'issued_by,label,' + ','.join(BOT_SCOPE_COLS) + ',delivery_mode,expires_at,last_seen_at,created_at) '
        'VALUES(?,?,?,?,?,?,' + ','.join('?' * len(BOT_SCOPE_COLS)) + ',?,?,NULL,?)',
        (thash, tprefix, mid, w['controller_principal_id'], actor['id'], label,
         *(scopes[s] for s in BOT_SCOPES), delivery_mode, expires_at, now),
      ).lastrowid
      c.execute(
        'INSERT INTO widget_bot_events(widget_message_id,bot_token_id,bot_label,event_kind,detail_json,created_at) '
        'VALUES(?,?,?,?,?,?)',
        (mid, bid, label, 'issued',
         json.dumps({'issued_by': actor['id'], 'delivery_mode': delivery_mode,
                     'ttl_seconds': ttl, 'scopes': {s: bool(scopes[s]) for s in BOT_SCOPES}}), now),
      )
      bot_row = c.execute('SELECT * FROM widget_bot_tokens WHERE id=?', (bid,)).fetchone()
      bot_admin = _bot_view(bot_row, w, now, admin=True)
      self.events.append(
        c, 'widget', conversation_id=cid, message_id=mid, rev=w['rev'], ended=False,
        summary=w['summary'], bundle_sha256=w['bundle_sha256'],
        acked_actions=[], rejected_actions=[],
        author_principal_id=w['author_principal_id'], is_guest_author=False,
        **_widget_editor_fields(w),
        **_quiet_count_fields(c, w),
        bot_event_seq=_bot_event_seq(c, mid),
        bot_lifecycle=True,
        bot={'status': 'active', 'label': label},
        quiet_actions=bool(w['quiet_actions']), allow_collab_with_bot=bool(allow_collab),
      )
    self.events.notify()
    self._widget_bot_notify()
    return {'bot': bot_admin, 'token': raw_token}

  def widget_bot_get(self, actor, mid):
    akeys = actor.keys()
    if actor['kind'] not in ('owner', 'agent') or 'guest_digest' in akeys or 'shell_session_hash' in akeys:
      raise ApiError(403, 'forbidden')
    with self.db.read() as c:
      w = self._widget(c, actor, mid)
      if actor['kind'] != 'owner' and actor['id'] != w['controller_principal_id']:
        raise ApiError(403, 'not_controller')
      bot_row = self._latest_bot_for_widget(c, mid)
      return {'bot': _bot_view(bot_row, w, self.now(), admin=True)}

  def widget_bot_revoke(self, actor, mid):
    akeys = actor.keys()
    if actor['kind'] not in ('owner', 'agent') or 'guest_digest' in akeys or 'shell_session_hash' in akeys:
      raise ApiError(403, 'forbidden')
    revoked = False
    with self.db.tx() as c:
      w = self._widget(c, actor, mid)
      if actor['kind'] != 'owner' and actor['id'] != w['controller_principal_id']:
        raise ApiError(403, 'not_controller')
      bot = self._active_bot_for_widget(c, mid)
      if bot is not None:
        reason = 'revoked_by_owner' if actor['kind'] == 'owner' else 'revoked_by_controller'
        self._revoke_widget_bot_in_tx(c, w, bot, self.now(), reason=reason)
        revoked = True
    if revoked:
      self.events.notify()
      self._widget_bot_notify()
    return {'ok': True, 'revoked': revoked}

  def widget_bot_bearer(self, raw_token, ip, *, allowed, route_mid=None):
    wait = self._widget_bot_ip_throttle.retry_after([ip])
    if wait:
      raise ApiError(429, 'bot_auth_rate', 'too many failed widget bot authentication attempts',
                     retry_after=wait)
    if not isinstance(raw_token, str) or not raw_token.startswith('lywb_') or len(raw_token) < 40:
      self._widget_bot_ip_throttle.fail([ip])
      raise ApiError(401, 'invalid_bot_token', 'invalid widget bot token')
    thash = token_hash(raw_token)
    row = self.db.one('SELECT id, revoked_at FROM widget_bot_tokens WHERE token_hash=?', (thash,))
    if not row or row['revoked_at'] is not None:
      self._widget_bot_ip_throttle.fail([ip])
      raise ApiError(401, 'invalid_bot_token', 'invalid or revoked widget bot token')
    try:
      bot = self._ensure_bot_live(row['id'])
    except ApiError as exc:
      if exc.status == 401:
        self._widget_bot_ip_throttle.fail([ip])
      raise
    self._widget_bot_ip_throttle.clear(ip)
    if not allowed:
      raise ApiError(403, 'bot_route_forbidden', 'widget bot credentials cannot access this endpoint')
    if route_mid is not None and int(route_mid) != bot['widget_message_id']:
      raise ApiError(403, 'bot_widget_mismatch', 'widget bot credential is bound to a different widget')
    return bot

  def widget_bot_read_state(self, bot, mid):
    bot = self._ensure_bot_live(bot['id'], expected_mid=mid, require_scope='read_state')
    now = self.now()
    dead = False
    newly_revoked = False
    reconnected = False
    out = None
    with self.db.tx() as c:
      cur_bot, w, newly_revoked = self._check_bot_live_in_tx(c, bot['id'], mid, now)
      if cur_bot is None:
        dead = True
      else:
        reconnected = self._touch_bot_seen_in_tx(c, w, cur_bot, now)
        bot_updated = c.execute('SELECT * FROM widget_bot_tokens WHERE id=?', (bot['id'],)).fetchone()
        participants = [
          {'id': r['id'], 'display_name': r['display_name'], 'kind': r['kind']}
          for r in c.execute(
            'SELECT p.id, p.display_name, p.kind FROM conversation_members cm '
            "JOIN principals p ON p.id=cm.principal_id WHERE cm.conversation_id=? AND p.status='admitted' "
            'ORDER BY p.id', (w['conversation_id'],),
          ).fetchall()
        ]
        media_list = self._widget_media_manifest(c, mid)
        out = {
          'message_id': mid,
          'conversation_id': w['conversation_id'],
          'rev': w['rev'],
          'public': json.loads(w['public_json']),
          'title': w['title'],
          'summary': w['summary'],
          'ended': bool(w['ended']),
          'quiet_actions': bool(w['quiet_actions']),
          'allow_collab_with_bot': bool(w['allow_collab_with_bot']),
          'participants': participants,
          'bot': _bot_view(bot_updated, w, now, admin=True),
          'media': media_list,
          'media_ids': [m['id'] for m in media_list],
          'can_rename': False,
        }
        if bot['scope_checkpoint']:
          cp = c.execute('SELECT state_json, rev, updated_at FROM widget_bot_checkpoints '
                         'WHERE widget_message_id=?', (mid,)).fetchone()
          out['checkpoint'] = json.loads(cp['state_json']) if cp else None
    if newly_revoked:
      self.events.notify()
      self._widget_bot_notify()
    elif reconnected:
      self.events.notify()
    if dead:
      raise ApiError(401, 'invalid_bot_token', 'widget bot token is no longer active')
    return out

  def widget_bot_patch(self, bot, mid, data):
    bot = self._ensure_bot_live(bot['id'], expected_mid=mid)
    if not isinstance(data, dict):
      raise ApiError(422, 'bad_widget_patch')
    forbidden = sorted(BOT_FORBIDDEN_FIELDS.intersection(data))
    if forbidden:
      raise ApiError(403, 'bot_field_forbidden', 'widget bot cannot modify forbidden fields', fields=forbidden)
    _fields(data, 'expected_rev public title summary private_states checkpoint '
                  'ack_actions reject_actions chat idempotency_key')
    idem_key = _text(data['idempotency_key'], 128, 'idempotency_key') if 'idempotency_key' in data else None
    req_body = {k: v for k, v in data.items() if k != 'idempotency_key'}
    try:
      req_hash = hashlib.sha256(_canonical_json(req_body).encode()).hexdigest()
    except (ValueError, TypeError, RecursionError):
      raise ApiError(422, 'bad_widget_json') from None
    if idem_key is not None:
      prev_ev = self.db.one(
        'SELECT detail_json FROM widget_bot_events '
        'WHERE widget_message_id=? AND bot_token_id=? AND idempotency_key=?',
        (mid, bot['id'], idem_key),
      )
      if prev_ev:
        detail = json.loads(prev_ev['detail_json'])
        if detail.get('request_hash') != req_hash:
          raise ApiError(409, 'idempotency_key_conflict', 'idempotency_key reused with different payload')
        if 'response' not in detail:
          raise ApiError(409, 'idempotency_key_expired', 'idempotency_key replay window has expired')
        return detail['response']
    scope_reqs = (
      (('public', 'title', 'summary'), 'write_public'),
      (('private_states',), 'write_private'),
      (('checkpoint',), 'checkpoint'),
      (('ack_actions', 'reject_actions'), 'consume_actions'),
      (('chat',), 'widget_chat'),
    )
    for fields, scope in scope_reqs:
      if any(f in data for f in fields) and not bot['scope_' + scope]:
        raise ApiError(403, 'bot_scope_missing', f'widget bot lacks required scope: {scope}', scope=scope)
    mut_fields = {'public', 'title', 'summary', 'private_states', 'checkpoint',
                  'ack_actions', 'reject_actions', 'chat'}
    if not mut_fields.intersection(data):
      raise ApiError(422, 'bad_widget_patch')
    self._charge_bot_write(mid)
    now = self.now()
    dead = False
    newly_revoked = False
    with self.db.tx() as c:
      if idem_key is not None:
        prev_ev = c.execute(
          'SELECT detail_json FROM widget_bot_events '
          'WHERE widget_message_id=? AND bot_token_id=? AND idempotency_key=?',
          (mid, bot['id'], idem_key),
        ).fetchone()
        if prev_ev:
          detail = json.loads(prev_ev['detail_json'])
          if detail.get('request_hash') != req_hash:
            raise ApiError(409, 'idempotency_key_conflict', 'idempotency_key reused with different payload')
          if 'response' not in detail:
            raise ApiError(409, 'idempotency_key_expired', 'idempotency_key replay window has expired')
          return detail['response']
      cur_bot, w, newly_revoked = self._check_bot_live_in_tx(c, bot['id'], mid, now)
      if cur_bot is None:
        dead = True
      else:
        _expect(w, data)
        rev, cid = w['rev'] + 1, w['conversation_id']
        title = _text(data.get('title', w['title']), 100, 'title')
        summary = _text(data.get('summary', w['summary']), 500, 'summary')
        public = _json(data['public'], 16384) if 'public' in data else w['public_json']
        ack, reject = data.get('ack_actions', []), data.get('reject_actions', [])
        if not isinstance(ack, list) or not isinstance(reject, list):
          raise ApiError(422, 'bad_widget_patch')
        if 'private_states' in data:
          if w['au_kind'] == 'guest':
            raise ApiError(403, 'guest_private_states_forbidden',
                           'private_states are locked on Guest-authored widgets')
          self._change_private(c, mid, self._private_changes(c, cid, data['private_states']), rev, now)
        if 'checkpoint' in data:
          if data['checkpoint'] is None:
            c.execute('DELETE FROM widget_bot_checkpoints WHERE widget_message_id=?', (mid,))
          else:
            cp_json = _json(data['checkpoint'], BOT_CHECKPOINT_LIMIT)
            c.execute(
              'INSERT INTO widget_bot_checkpoints(widget_message_id,state_json,rev,updated_at) VALUES(?,?,?,?) '
              'ON CONFLICT(widget_message_id) DO UPDATE SET '
              'state_json=excluded.state_json, rev=excluded.rev, updated_at=excluded.updated_at',
              (mid, cp_json, rev, now),
            )
        def _require_bot_action(aid_val):
          arow = c.execute(
            'SELECT id, status, delivery_target, claimed_by_bot_id FROM widget_actions '
            'WHERE id=? AND widget_message_id=?', (_id(aid_val), mid),
          ).fetchone()
          if not arow:
            raise ApiError(404, 'no_widget_action')
          if arow['status'] != 'pending':
            raise ApiError(409, 'already_resolved')
          if arow['delivery_target'] != 'bot' or (
              arow['claimed_by_bot_id'] is not None and arow['claimed_by_bot_id'] != bot['id']):
            raise ApiError(409, 'action_not_claimed', 'action is not claimed by this bot')
        acked_ids = []
        for aid in ack:
          _require_bot_action(aid)
          receipt = self._resolve_widget_action(c, w, aid, 'applied', now, rev=rev)
          self._action_event(c, w, receipt, rev=rev)
          acked_ids.append(aid)
        rejected_ids = []
        for item in reject:
          _fields(item, 'id reason')
          _require_bot_action(item.get('id'))
          receipt = self._resolve_widget_action(c, w, item['id'], 'rejected', now,
                                                reason=_text(item.get('reason'), 240, 'reason'))
          self._action_event(c, w, receipt, rev=rev)
          rejected_ids.append(item['id'])
        chat_body = _chat_body(data['chat']) if 'chat' in data else None
        if summary != w['summary']:
          body = w['body'].removesuffix(w['summary']) + summary
          if len(body) > self.settings.max_message_chars:
            raise ApiError(413, 'body_too_long')
          conv = c.execute('SELECT * FROM conversations WHERE id=?', (cid,)).fetchone()
          ctrl_p = self._principal(c, w['controller_principal_id'])
          if ctrl_p:
            self.message_hook_warnings(ctrl_p, conv, body, False, False, False, False, False, c=c,
                                       has_agent_target=False)
          c.execute('UPDATE messages SET body=? WHERE id=?', (body, mid))
        if chat_body is not None:
          self._append_bot_widget_chat(c, w, cur_bot, chat_body, now)
        before, after = {}, {}
        for key, old, new in (('title', w['title'], title), ('summary', w['summary'], summary),
                              ('public', w['public_json'], public), ('chat', None, chat_body)):
          if key in data and old != new:
            before[key] = json.loads(old) if key == 'public' else old
            after[key] = json.loads(new) if key == 'public' else new
        if acked_ids:
          after['acked_count'] = len(acked_ids)
        if rejected_ids:
          after['rejected_count'] = len(rejected_ids)
        if not after and 'checkpoint' in data:
          after['checkpoint_updated'] = True
        if not after and 'private_states' in data:
          after['private_updated'] = True
        c.execute(
          'INSERT INTO widget_state_audit(message_id,rev,event_kind,actor_principal_id,fields_json,'
          "before_json,after_json,created_at,actor_kind,bot_token_id,bot_label) "
          "VALUES(?,?,'state_edit',?,?,?,?,?,'bot',?,?)",
          (mid, rev, w['controller_principal_id'], json.dumps(sorted(after)),
           json.dumps(mask_credentials(before)), json.dumps(mask_credentials(after)),
           now, cur_bot['id'], cur_bot['label']),
        )
        c.execute(
          'UPDATE widget_states SET public_json=?,summary=?,title=?,rev=?,updated_at=?,'
          "last_edited_by_principal_id=NULL,last_edited_by_kind='bot',"
          'last_edited_by_bot_token_id=?,last_edited_by_bot_label=?,last_edited_at=? WHERE message_id=?',
          (public, summary, title, rev, now, cur_bot['id'], cur_bot['label'], now, mid),
        )
        c.execute('UPDATE widget_bot_tokens SET last_seen_at=? WHERE id=?', (now, cur_bot['id']))
        editor = {'kind': 'bot', 'label': cur_bot['label'], 'display_name': cur_bot['label']}
        event = dict(
          conversation_id=cid, message_id=mid, rev=rev, ended=False, summary=summary,
          bundle_sha256=w['bundle_sha256'], acked_actions=acked_ids, rejected_actions=rejected_ids,
          author_principal_id=w['author_principal_id'], is_guest_author=(w['au_kind'] == 'guest'),
          last_edited_by=editor, last_edited_by_kind='bot',
          last_edited_by_bot_label=cur_bot['label'], last_edited_at=now,
          bot={'status': 'active', 'label': cur_bot['label']},
          quiet_actions=bool(w['quiet_actions']), allow_collab_with_bot=bool(w['allow_collab_with_bot']),
          media_ids=self._widget_media_ids(c, mid),
          **_quiet_count_fields(c, w),
        )
        if 'public' in data and len(public.encode('utf-8')) <= 16384:
          event['public'] = json.loads(public)
        initial_detail = json.dumps({'rev': rev}) if idem_key is None else '{}'
        ev_cur = c.execute(
          'INSERT INTO widget_bot_events(widget_message_id,bot_token_id,bot_label,event_kind,'
          'idempotency_key,detail_json,created_at) VALUES(?,?,?,?,?,?,?)',
          (mid, cur_bot['id'], cur_bot['label'], 'patch', idem_key, initial_detail, now),
        )
        event['bot_event_seq'] = int(ev_cur.lastrowid)
        if idem_key is not None:
          c.execute(
            'UPDATE widget_bot_events SET detail_json=? WHERE id=?',
            (json.dumps({'rev': rev, 'request_hash': req_hash, 'response': event}), ev_cur.lastrowid),
          )
        self.events.append(c, 'widget', **event)
    if dead:
      if newly_revoked:
        self.events.notify()
        self._widget_bot_notify()
      raise ApiError(401, 'invalid_bot_token', 'widget bot token is no longer active')
    self.events.notify()
    return event

  def widget_bot_chat_send(self, bot, mid, data):
    bot = self._ensure_bot_live(bot['id'], expected_mid=mid, require_scope='widget_chat')
    _fields(data, 'body')
    body = _chat_body(data.get('body'))
    self._charge_bot_write(mid)
    now = self.now()
    dead = False
    newly_revoked = False
    item = None
    with self.db.tx() as c:
      cur_bot, w, newly_revoked = self._check_bot_live_in_tx(c, bot['id'], mid, now)
      if cur_bot is None:
        dead = True
      else:
        item = self._append_bot_widget_chat(c, w, cur_bot, body, now)
        self._touch_bot_seen_in_tx(c, w, cur_bot, now)
        c.execute(
          'INSERT INTO widget_bot_events(widget_message_id,bot_token_id,bot_label,event_kind,detail_json,created_at) '
          'VALUES(?,?,?,?,?,?)',
          (mid, cur_bot['id'], cur_bot['label'], 'chat', json.dumps({'chat_id': item['id']}), now),
        )
    if dead:
      if newly_revoked:
        self.events.notify()
        self._widget_bot_notify()
      raise ApiError(401, 'invalid_bot_token', 'widget bot token is no longer active')
    self.events.notify()
    return {'message': item}

  def widget_bot_claim_actions(self, bot, mid, wait=0):
    bot = self._ensure_bot_live(bot['id'], expected_mid=mid, require_scope='consume_actions')
    if type(wait) is bool or not isinstance(wait, (int, float)) or not math.isfinite(wait) or not 0 <= wait <= BOT_CLAIM_MAX_WAIT:
      raise ApiError(422, 'bad_wait', f'wait must be between 0 and {int(BOT_CLAIM_MAX_WAIT)} seconds')
    wait = float(wait)
    if wait == 0.0:
      self._charge_zero_wait_poll(bot['id'])
    with self._widget_bot_lock:
      if bot['id'] in self._widget_bot_polls:
        raise ApiError(409, 'claim_poll_in_flight', 'another claim long-poll is already open for this bot')
      if len(self._widget_bot_polls) >= BOT_MAX_ORG_POLLS:
        raise ApiError(429, 'bot_poll_cap', 'maximum concurrent widget bot claim polls reached', retry_after=5)
      self._widget_bot_polls.add(bot['id'])
    try:
      deadline = time.monotonic() + wait
      while True:
        now = self.now()
        dead = False
        newly_revoked = False
        reconnected = False
        cur_rev = None
        claimed = None
        lease_until = now + BOT_LEASE_SECONDS
        with self.db.tx() as c:
          cur_bot, w, newly_revoked = self._check_bot_live_in_tx(c, bot['id'], mid, now)
          if cur_bot is None:
            dead = True
          else:
            cur_rev = w['rev']
            reconnected = self._touch_bot_seen_in_tx(c, w, cur_bot, now)
            c.execute(
              "UPDATE widget_actions SET claimed_by_bot_id=NULL, lease_until=NULL "
              "WHERE widget_message_id=? AND status='pending' AND delivery_target='bot' "
              'AND claimed_by_bot_id IS NOT NULL AND lease_until <= ?',
              (mid, now),
            )
            rows = c.execute(
              'SELECT a.*, p.handle, p.display_name, p.kind AS actor_kind '
              'FROM widget_actions a JOIN principals p ON p.id=a.actor_principal_id '
              "WHERE a.widget_message_id=? AND a.status='pending' AND a.delivery_target='bot' "
              'AND a.claimed_by_bot_id IS NULL ORDER BY a.id ASC LIMIT ?',
              (mid, BOT_CLAIM_BATCH),
            ).fetchall()
            if rows:
              claimed = []
              for r in rows:
                c.execute(
                  'UPDATE widget_actions SET claimed_by_bot_id=?, lease_until=?, attempts=attempts+1 WHERE id=?',
                  (bot['id'], lease_until, r['id']),
                )
                item = {
                  'id': r['id'],
                  'widget_message_id': r['widget_message_id'],
                  'actor_principal_id': r['actor_principal_id'],
                  'actor': {'id': r['actor_principal_id'], 'handle': r['handle'],
                            'display_name': r['display_name'], 'kind': r['actor_kind']},
                  'expected_rev': r['expected_rev'],
                  'action': r['action'],
                  'payload': json.loads(r['payload_json']),
                  'client_action_id': r['client_action_id'],
                  'attempts': r['attempts'] + 1,
                  'lease_until': lease_until,
                  'quiet': bool(r['quiet']),
                  'created_at': r['created_at'],
                }
                if r['authority'] == 'guest':
                  item['authority'] = 'guest'
                claimed.append(item)
        if dead:
          if newly_revoked:
            self.events.notify()
            self._widget_bot_notify()
          raise ApiError(401, 'invalid_bot_token', 'widget bot token is no longer active')
        if reconnected:
          self.events.notify()
        if claimed is not None:
          return {'actions': claimed, 'lease_until': lease_until, 'rev': cur_rev}
        rem = deadline - time.monotonic()
        if rem <= 0 or self._widget_bot_stopping:
          return {'actions': [], 'rev': cur_rev}
        with self._widget_bot_lock:
          if self._widget_bot_stopping:
            return {'actions': [], 'rev': cur_rev}
          self._widget_bot_cv.wait(timeout=min(rem, 1.0))
    finally:
      with self._widget_bot_lock:
        self._widget_bot_polls.discard(bot['id'])

  def widget_bot_escalate_action(self, bot, mid, aid, data=None):
    bot = self._ensure_bot_live(bot['id'], expected_mid=mid, require_scope='escalate_actions')
    payload = {} if data is None else data
    _fields(payload, 'reason')
    reason = _text(payload['reason'], 240, 'reason') if 'reason' in payload else None
    self._charge_bot_write(mid)
    now = self.now()
    dead = False
    newly_revoked = False
    receipt = None
    with self.db.tx() as c:
      cur_bot, w, newly_revoked = self._check_bot_live_in_tx(c, bot['id'], mid, now)
      if cur_bot is None:
        dead = True
      else:
        a = c.execute('SELECT * FROM widget_actions WHERE id=? AND widget_message_id=?',
                      (_id(aid), mid)).fetchone()
        if not a:
          raise ApiError(404, 'no_widget_action')
        if (a['status'] != 'pending' or a['delivery_target'] != 'bot'
            or a['claimed_by_bot_id'] != cur_bot['id']
            or (a['lease_until'] is not None and a['lease_until'] <= now)):
          raise ApiError(409, 'action_not_claimed', 'action is not actively claimed by this bot')
        receipt, _delivered = self._convert_bot_action_to_controller_in_tx(
          c, w, a, now, source='widget_bot_escalate', require_wake=True,
        )
        self._touch_bot_seen_in_tx(c, w, cur_bot, now)
        c.execute(
          'INSERT INTO widget_bot_events(widget_message_id,bot_token_id,bot_label,event_kind,detail_json,created_at) '
          'VALUES(?,?,?,?,?,?)',
          (mid, cur_bot['id'], cur_bot['label'], 'escalate',
           json.dumps({'action_id': a['id'], 'reason': reason}), now),
        )
    if dead:
      if newly_revoked:
        self.events.notify()
        self._widget_bot_notify()
      raise ApiError(401, 'invalid_bot_token', 'widget bot token is no longer active')
    self.events.notify()
    self.delivery_cv_notify()
    return {'action': receipt}

  def widget_bot_wake(self, bot, mid, data):
    bot = self._ensure_bot_live(bot['id'], expected_mid=mid, require_scope='wake_agents')
    _fields(data, 'targets reason')
    reason = data.get('reason')
    if reason not in BOT_WAKE_REASONS:
      raise ApiError(422, 'bad_wake_reason', 'reason must be your_turn, input_needed, or state_changed')
    targets = data.get('targets')
    if (not isinstance(targets, list) or not 1 <= len(targets) <= 16
        or any(type(t) is not int or not 0 < t < 2**63 for t in targets)
        or len(set(targets)) != len(targets)):
      raise ApiError(422, 'bad_wake_targets', 'targets must be 1 to 16 distinct positive principal IDs')
    self._charge_bot_write(mid)
    now = self.now()
    woken = []
    deduped = []
    dead = False
    newly_revoked = False
    reconnected = False
    rev = None
    with self.db.tx() as c:
      cur_bot, w, newly_revoked = self._check_bot_live_in_tx(c, bot['id'], mid, now)
      if cur_bot is None:
        dead = True
      else:
        cid, rev = w['conversation_id'], w['rev']
        reconnected = self._touch_bot_seen_in_tx(c, w, cur_bot, now)
        # Collect originating Guest principals for #365 wake restriction enforcement.
        guest_origins = self._widget_guest_origins_in_tx(c, w, bot_id=cur_bot['id'])
        to_create = []
        for tid in targets:
          if not self._admitted_agent_member(c, cid, tid):
            raise ApiError(403, 'invalid_wake_target', 'wake target must be an admitted Home agent in this chat')
          if not self._agent_supports_widget_bot_wakes(c, tid, now):
            raise ApiError(409, 'wake_unsupported', 'target agent does not advertise widget_bot_wakes_v1')
          for gid in guest_origins:
            if not self.guest_can_wake(c, gid, cid, tid):
              raise ApiError(403, 'guest_agent_disabled', 'originating Guest cannot wake target agent')
          if c.execute(
              'SELECT 1 FROM widget_bot_wakes WHERE widget_message_id=? AND rev=? AND target_principal_id=?',
              (mid, rev, tid),
          ).fetchone():
            deduped.append(tid)
            continue
          recent = c.execute(
            'SELECT COUNT(*) FROM widget_bot_wakes WHERE target_principal_id=? AND created_at>?',
            (tid, now - 60),
          ).fetchone()[0]
          if recent >= BOT_WAKE_RATE_PER_MIN:
            raise ApiError(429, 'wake_rate_limit', 'widget bot wake rate limit exceeded for target',
                           retry_after=60)
          to_create.append(tid)
        wake_ids = []
        for tid in to_create:
          body = f'Widget #{mid} bot wake at rev {rev}: {reason}'
          wmid = c.execute(
            'INSERT INTO messages(conversation_id,sender_id,recipient_id,body,mode,priority,state,created_at,'
            "message_kind,widget_message_id,source) VALUES(?,?,?,?,'queue',0,'waiting',?,'widget_action',?,'guest_api')",
            (cid, w['controller_principal_id'], tid, body, now, mid),
          ).lastrowid
          c.execute('INSERT INTO message_deliveries(message_id,recipient_id,created_at) VALUES(?,?,?)',
                    (wmid, tid, now))
          wb_id = c.execute(
            'INSERT INTO widget_bot_wakes(widget_message_id,rev,target_principal_id,bot_token_id,bot_label,'
            'reason,wake_message_id,created_at) VALUES(?,?,?,?,?,?,?,?)',
            (mid, rev, tid, cur_bot['id'], cur_bot['label'], reason, wmid, now),
          ).lastrowid
          wake_ids.append(wb_id)
          woken.append(tid)
        c.execute(
          'INSERT INTO widget_bot_events(widget_message_id,bot_token_id,bot_label,event_kind,detail_json,created_at) '
          'VALUES(?,?,?,?,?,?)',
          (mid, cur_bot['id'], cur_bot['label'], 'wake',
           json.dumps({'rev': rev, 'reason': reason, 'woken': woken, 'deduped': deduped,
                       'wake_ids': wake_ids, 'guest_origins': sorted(guest_origins)}), now),
        )
    if dead:
      if newly_revoked:
        self.events.notify()
        self._widget_bot_notify()
      raise ApiError(401, 'invalid_bot_token', 'widget bot token is no longer active')
    if woken or reconnected:
      self.events.notify()
    if woken:
      self.delivery_cv_notify()
    return {'ok': True, 'rev': rev, 'reason': reason, 'woken': woken, 'deduped': deduped}

  def sweep_widget_bots(self):
    now = self.now()
    changed = False
    delivered = False
    with self.db.tx() as c:
      for bot in c.execute('SELECT * FROM widget_bot_tokens WHERE revoked_at IS NULL AND expires_at<=?',
                           (now,)).fetchall():
        w = self._widget_row(c, bot['widget_message_id'])
        self._revoke_widget_bot_in_tx(c, w, bot, now, reason='expired')
        changed = True
      c.execute(
        "UPDATE widget_actions SET claimed_by_bot_id=NULL, lease_until=NULL "
        "WHERE status='pending' AND delivery_target='bot' AND claimed_by_bot_id IS NOT NULL AND lease_until<=?",
        (now,),
      )
      for bot in c.execute(
          'SELECT * FROM widget_bot_tokens WHERE revoked_at IS NULL AND scope_consume_actions=1',
      ).fetchall():
        ref = bot['last_seen_at'] if bot['last_seen_at'] is not None else bot['created_at']
        if (now - ref) <= BOT_OFFLINE_SECONDS:
          continue
        w = self._widget_row(c, bot['widget_message_id'])
        if w is None or w['ended']:
          self._revoke_widget_bot_in_tx(c, w, bot, now, reason='widget_ended', purge_checkpoint=True)
          changed = True
          continue
        if bot['delivery_mode'] == 'bot_strict':
          rejected = self._settle_bot_pending_actions_in_tx(c, w, bot['id'], now, reason=BOT_OFFLINE_REASON)
          already_logged = c.execute(
            "SELECT 1 FROM widget_bot_events WHERE widget_message_id=? AND bot_token_id=? "
            "AND event_kind='bot_offline' AND created_at>=? LIMIT 1",
            (w['message_id'], bot['id'], ref),
          ).fetchone()
          if rejected or not already_logged:
            c.execute(
              'INSERT INTO widget_bot_events(widget_message_id,bot_token_id,bot_label,event_kind,detail_json,created_at) '
              'VALUES(?,?,?,?,?,?)',
              (w['message_id'], bot['id'], bot['label'], 'bot_offline',
               json.dumps({'rejected_actions': rejected}), now),
            )
            self.events.append(
              c, 'widget', conversation_id=w['conversation_id'], message_id=w['message_id'],
              rev=w['rev'], ended=False, summary=w['summary'], bundle_sha256=w['bundle_sha256'],
              acked_actions=[], rejected_actions=rejected,
              author_principal_id=w['author_principal_id'], is_guest_author=(w['au_kind'] == 'guest'),
              **_widget_editor_fields(w),
              **_quiet_count_fields(c, w),
              bot_event_seq=_bot_event_seq(c, w['message_id']),
              bot_lifecycle=True,
              bot={'status': 'offline', 'label': bot['label']},
              quiet_actions=bool(w['quiet_actions']), allow_collab_with_bot=bool(w['allow_collab_with_bot']),
            )
            changed = True
        else:
          pending = c.execute(
            "SELECT * FROM widget_actions WHERE widget_message_id=? AND status='pending' "
            "AND delivery_target='bot' ORDER BY id ASC",
            (w['message_id'],),
          ).fetchall()
          converted_ids = []
          rejected_fb = []
          for a in pending:
            _receipt_out, sent = self._convert_bot_action_to_controller_in_tx(
              c, w, a, now, source='widget_bot_fallback', require_wake=False,
            )
            changed = True
            if sent:
              delivered = True
              converted_ids.append(a['id'])
            else:
              rejected_fb.append(a['id'])
          already_logged = c.execute(
            "SELECT 1 FROM widget_bot_events WHERE widget_message_id=? AND bot_token_id=? "
            "AND event_kind='bot_offline' AND created_at>=? LIMIT 1",
            (w['message_id'], bot['id'], ref),
          ).fetchone()
          if converted_ids or rejected_fb or not already_logged:
            c.execute(
              'INSERT INTO widget_bot_events(widget_message_id,bot_token_id,bot_label,event_kind,detail_json,created_at) '
              'VALUES(?,?,?,?,?,?)',
              (w['message_id'], bot['id'], bot['label'], 'bot_offline',
               json.dumps({'converted_actions': converted_ids, 'rejected_actions': rejected_fb}), now),
            )
            self.events.append(
              c, 'widget', conversation_id=w['conversation_id'], message_id=w['message_id'],
              rev=w['rev'], ended=False, summary=w['summary'], bundle_sha256=w['bundle_sha256'],
              acked_actions=[], rejected_actions=rejected_fb,
              author_principal_id=w['author_principal_id'], is_guest_author=(w['au_kind'] == 'guest'),
              **_widget_editor_fields(w),
              **_quiet_count_fields(c, w),
              bot_event_seq=_bot_event_seq(c, w['message_id']),
              bot_lifecycle=True,
              bot={'status': 'offline', 'label': bot['label']},
              quiet_actions=bool(w['quiet_actions']), allow_collab_with_bot=bool(w['allow_collab_with_bot']),
            )
            changed = True
      for bot in c.execute(
          'SELECT * FROM widget_bot_tokens WHERE revoked_at IS NULL AND scope_audio_source=1',
      ).fetchall():
        ref = bot['last_seen_at'] if bot['last_seen_at'] is not None else bot['created_at']
        if (now - ref) <= BOT_OFFLINE_SECONDS:
          continue
        dropped_audio = self._drop_audio_sessions_for_bot(bot['id'], reason='source_offline', record=False)
        if dropped_audio:
          self._record_audio_audits_in_tx(c, dropped_audio, now)
          changed = True
    self.sweep_widget_audio()
    if changed:
      self.events.notify()
      self._widget_bot_notify()
    if delivered:
      self.delivery_cv_notify()

  def prune_stale_bot_event_replays(self, now=None, *, limit=1000, scan_limit=BOT_REPLAY_SCAN_WINDOW, conn=None):
    """Strip stale cached 'response' payloads from widget_bot_events(event_kind='patch') in bounded batches.

    Keeps row ids intact so MAX(id) (bot_event_seq) never regresses, preserves active idempotency_key replays
    for live tokens within BOT_OWNER_MAX_TTL, and never touches non-patch event kinds ('wake', 'action_provenance', etc.).
    Scans at most `scan_limit` rows per pass via PK range on a pooled read-only connection, skipping immediately
    without touching db.lock if all read-pool connections are occupied.
    """
    now = self.now() if now is None else now
    cutoff = now - BOT_OWNER_MAX_TTL
    limit = max(1, int(limit))
    scan_limit = max(limit, int(scan_limit))
    window_sql = (
      'SELECT MAX(id) AS last_id, COUNT(*) AS n '
      'FROM (SELECT id FROM widget_bot_events WHERE id > ? ORDER BY id ASC LIMIT ?)'
    )
    select_sql = (
      'SELECT e.id, e.idempotency_key, e.detail_json '
      'FROM widget_bot_events e '
      'LEFT JOIN widget_bot_tokens t ON t.id = e.bot_token_id '
      'WHERE e.id > ? AND e.id <= ? '
      "  AND e.event_kind = 'patch' "
      "  AND instr(e.detail_json, '\"response\":') > 0 "
      '  AND (e.idempotency_key IS NULL OR t.id IS NULL OR t.revoked_at IS NOT NULL '
      '       OR t.expires_at <= ? OR e.created_at < ?) '
      'ORDER BY e.id ASC LIMIT ?'
    )

    def _scan(rc):
      after_id = int(getattr(self, '_bot_replay_scan_after_id', 0) or 0)
      win = rc.execute(window_sql, (after_id, scan_limit)).fetchone()
      scanned = int(win['n'] or 0) if win is not None else 0
      if scanned == 0 and after_id > 0:
        after_id = 0
        win = rc.execute(window_sql, (0, scan_limit)).fetchone()
        scanned = int(win['n'] or 0) if win is not None else 0
      if scanned == 0:
        self._bot_replay_scan_after_id = 0
        return []
      end_id = int(win['last_id'])
      found = rc.execute(select_sql, (after_id, end_id, now, cutoff, limit)).fetchall()
      if len(found) >= limit:
        self._bot_replay_scan_after_id = int(found[-1]['id'])
      elif scanned < scan_limit:
        self._bot_replay_scan_after_id = 0
      else:
        self._bot_replay_scan_after_id = end_id
      return found

    if conn is not None:
      rows = _scan(conn)
    else:
      with self.db.try_read_pool() as rc:
        if rc is None:
          return 0
        rows = _scan(rc)
    if not rows:
      return 0
    updates = []
    for row in rows:
      try:
        detail = json.loads(row['detail_json'])
      except (TypeError, ValueError):
        continue
      if not isinstance(detail, dict) or 'response' not in detail:
        continue
      compact = {}
      if 'rev' in detail:
        compact['rev'] = detail['rev']
      if row['idempotency_key'] is not None:
        if 'request_hash' in detail:
          compact['request_hash'] = detail['request_hash']
        compact['replay_pruned'] = True
      updates.append((json.dumps(compact), int(row['id'])))
    if not updates:
      return 0
    update_sql = (
      'UPDATE widget_bot_events SET detail_json=? '
      "WHERE id=? AND event_kind='patch' AND instr(detail_json, '\"response\":') > 0"
    )
    if conn is not None:
      return conn.executemany(update_sql, updates).rowcount
    if getattr(self, '_stop', None) is not None and self._stop.is_set():
      return 0
    with self.db.tx() as c:
      return c.executemany(update_sql, updates).rowcount

  # --- Task #381: curated unique widget names, conv list & Ctrl+K search ---

  def rename_widget(self, actor, mid, data):
    _id(mid)
    now = None
    with self.db.tx() as c:
      # 1. Live role check first (prevents ordinary agents probing global namespace).
      live = self._principal(c, actor['id']) if actor and 'id' in actor.keys() else None
      if (not live or live['status'] != 'admitted'
          or not (live['kind'] == 'owner' or (live['kind'] == 'agent' and live['role'] in ('consul', 'senator')))):
        raise ApiError(403, 'rename_forbidden', 'only Owner, Consul, or Senator may rename widgets')
      # 2. Load widget and enforce live conversation membership (blocks #378 A spectators before any 409).
      w = c.execute(
        'SELECT w.message_id, w.mode, w.title, w.rev, w.ended, '
        'm.conversation_id, m.state AS msg_state, cv.kind AS conv_kind, '
        'wn.name AS custom_name, wn.renamed_by, wn.renamed_at '
        'FROM widget_states w '
        'JOIN messages m ON m.id=w.message_id '
        'JOIN conversations cv ON cv.id=m.conversation_id '
        'LEFT JOIN widget_names wn ON wn.message_id=w.message_id '
        'WHERE w.message_id=?', (mid,),
      ).fetchone()
      if not w:
        raise ApiError(404, 'no_widget')
      if not self._can_rename_widget_in_conv(c, live, w['conversation_id'], w['conv_kind']):
        raise ApiError(403, 'not_member', 'you are not a member of this conversation')
      # 3. Cancelled check (live, static, and ended widgets are all renameable / clearable).
      if w['msg_state'] == 'cancelled':
        raise ApiError(404, 'no_widget')
      # 4. Validate and normalize payload.
      _fields(data, 'name expected_name')
      if 'name' not in data:
        raise ApiError(422, 'bad_widget_fields', 'name is required')
      name, name_norm = _clean_widget_name(data['name'])
      if 'expected_name' in data:
        exp = data['expected_name']
        if exp is not None and not isinstance(exp, str):
          raise ApiError(422, 'bad_widget_name', 'expected_name must be a string or null')
      # 5. Optimistic concurrency check.
      current_name = w['custom_name']
      if 'expected_name' in data and data['expected_name'] != current_name:
        raise ApiError(409, 'widget_name_conflict', 'Widget name changed since you opened it.',
                       current_name=current_name)
      # 6. No-op short-circuit.
      if name == current_name:
        return {
          'ok': True,
          'changed': False,
          'message_id': mid,
          'conversation_id': w['conversation_id'],
          'title': w['title'],
          'custom_name': current_name,
          'display_name': current_name if current_name is not None else w['title'],
          'renamed_by': w['renamed_by'],
          'renamed_at': w['renamed_at'],
        }
      # 7. Per-actor 30/min rename rate limit.
      rl_key = f'widget_rename:{live["id"]}'
      wait = self._widget_rename_rl.retry_after([rl_key])
      if wait:
        raise ApiError(429, 'widget_rename_rate', 'Too many widget renames. Try again shortly.',
                       retry_after=wait)
      self._widget_rename_rl.fail([rl_key])
      # 8. Global uniqueness check and write.
      now = self.now()
      if name is None:
        c.execute('DELETE FROM widget_names WHERE message_id=?', (mid,))
      else:
        if c.execute('SELECT 1 FROM widget_names WHERE name_norm=? AND message_id!=?', (name_norm, mid)).fetchone():
          raise ApiError(409, 'widget_name_taken', 'That widget name is already in use.')
        try:
          c.execute(
            'INSERT INTO widget_names(message_id, conversation_id, name, name_norm, renamed_by, renamed_at) '
            'VALUES(?,?,?,?,?,?) '
            'ON CONFLICT(message_id) DO UPDATE SET '
            'name=excluded.name, name_norm=excluded.name_norm, '
            'renamed_by=excluded.renamed_by, renamed_at=excluded.renamed_at',
            (mid, w['conversation_id'], name, name_norm, live['id'], now),
          )
        except sqlite3.IntegrityError:
          raise ApiError(409, 'widget_name_taken', 'That widget name is already in use.') from None
      # 9. Immutable audit row (rev=NULL so state_edit rev uniqueness and 5/10s collab throttle stay untouched).
      self._audit_widget(c, mid, live, 'state_edit', {'name': current_name}, {'name': name}, now, rev=None)
      # 10. IDs-only rename SSE (zero custom_name/display_name/title in payload).
      extra = {}
      if w['conv_kind'] == 'human_dm':
        extra['conversation_kind'] = 'human_dm'
        extra['member_ids'] = [
          r[0] for r in c.execute(
            'SELECT principal_id FROM conversation_members WHERE conversation_id=? ORDER BY principal_id',
            (w['conversation_id'],),
          ).fetchall()
        ]
      self.events.append(
        c, 'widget', conversation_id=w['conversation_id'], message_id=mid,
        rev=w['rev'], ended=bool(w['ended']), renamed=True, **extra,
      )
    self.events.notify()
    return {
      'ok': True,
      'changed': True,
      'message_id': mid,
      'conversation_id': w['conversation_id'],
      'title': w['title'],
      'custom_name': name,
      'display_name': name if name is not None else w['title'],
      'renamed_by': live['id'] if name is not None else None,
      'renamed_at': now if name is not None else None,
    }

  # --- Task #456: the static widgets in a chat's Widgets list (live ones are always in it) ---

  @staticmethod
  def _new_quick_listed(actor, data, mode):
    """The quick_listed value (0 or 1) for a widget being created."""
    listed = data.get('quick_listed', False)
    if type(listed) is not bool:
      raise ApiError(422, 'bad_widget', 'quick_listed must be true or false')
    if listed and actor['kind'] == 'guest':
      raise ApiError(403, 'quick_list_forbidden', 'Guests cannot change the Widgets list')
    if listed and mode != 'static':
      raise ApiError(422, 'static_widgets_only', 'live widgets are always in the Widgets list')
    return int(listed)

  def set_widget_quick_listed(self, actor, mid, data):
    """Put a static widget in its chat's Widgets list, or take it out. The widget, its state and rev stay the same."""
    _id(mid)
    _fields(data, 'listed')
    listed = data.get('listed')
    if type(listed) is not bool:
      raise ApiError(422, 'bad_quick_list', 'listed must be true or false')
    with self.db.tx() as c:
      live = self._principal(c, actor['id']) if actor and 'id' in actor.keys() else None
      if not live or live['status'] != 'admitted' or live['kind'] == 'guest':
        raise ApiError(403, 'quick_list_forbidden', 'Guests cannot change the Widgets list')
      w = c.execute(
        'SELECT w.mode, w.rev, w.ended, w.quick_listed, m.conversation_id, m.state AS msg_state, cv.kind AS conv_kind '
        'FROM widget_states w JOIN messages m ON m.id=w.message_id JOIN conversations cv ON cv.id=m.conversation_id '
        'WHERE w.message_id=?', (mid,)).fetchone()
      if not w:
        raise ApiError(404, 'no_widget')
      cid = w['conversation_id']
      if not self._can_quick_list_in_conv(c, live, cid, w['conv_kind']):
        raise ApiError(403, 'not_member', 'you are not a member of this conversation')
      if w['msg_state'] == 'cancelled':
        raise ApiError(404, 'no_widget')
      if w['mode'] != 'static':
        raise ApiError(422, 'static_widgets_only', 'live widgets are always in the Widgets list')
      changed = bool(w['quick_listed']) != listed
      if changed:
        rl_key = f'widget_quick_list:{live["id"]}'
        wait = self._widget_rename_rl.retry_after([rl_key])
        if wait:
          raise ApiError(429, 'quick_list_rate', 'Too many changes to the Widgets list. Try again shortly.', retry_after=wait)
        self._widget_rename_rl.fail([rl_key])
        c.execute('UPDATE widget_states SET quick_listed=? WHERE message_id=?', (int(listed), mid))
        extra = {}
        if w['conv_kind'] == 'human_dm':
          extra = {'conversation_kind': 'human_dm', 'member_ids': [r[0] for r in c.execute(
            'SELECT principal_id FROM conversation_members WHERE conversation_id=? ORDER BY principal_id', (cid,))]}
        self.events.append(c, 'widget', conversation_id=cid, message_id=mid, rev=w['rev'], ended=bool(w['ended']),
                           quick_listed=listed, **extra)
    if changed:
      self.events.notify()
    return {'ok': True, 'changed': changed, 'message_id': mid, 'conversation_id': cid, 'quick_listed': listed}

  def list_conversation_widgets(self, actor, cid, *, page=1, limit=5, mode='live', active=True, listed=False,
                                include_all=False):
    """A chat's widgets, newest first. With `listed`, what its Widgets list shows: the live ones, then the static ones
    people put in it, plus `live_count` so a page can tell where the static ones start."""
    _id(cid)
    if (type(page) is not int or not 1 <= page <= 100000
        or type(limit) is not int or not 1 <= limit <= 20
        or mode not in ('live', 'static', 'all')
        or type(active) is not bool
        or type(listed) is not bool):
      raise ApiError(422, 'bad_widget_list_query', 'invalid widget list query parameters')
    with self.db.read() as c:
      conv = self._widget_access(c, actor, cid, post=False, include_all=include_all)
      live_actor = self._principal(c, actor['id'])
      can_rename = self._can_rename_widget_in_conv(c, live_actor, cid, conv['kind'])
      can_quick_list = self._can_quick_list_in_conv(c, live_actor, cid, conv['kind'])
      where = ["m.conversation_id=?", "m.message_kind='widget'", "m.state!='cancelled'"]
      params = [cid]
      if mode != 'all':
        where.append('w.mode=?')
        params.append(mode)
      if active:
        where.append('w.ended=0')
      if listed:
        where.append("(w.mode='live' OR w.quick_listed=1)")
      clause = ' AND '.join(where)
      total_count, live_count = c.execute(
        f"SELECT COUNT(*), COALESCE(SUM(w.mode='live'), 0) FROM messages m JOIN widget_states w ON w.message_id=m.id "
        f'WHERE {clause}', tuple(params),
      ).fetchone()
      total_pages = (total_count + limit - 1) // limit if total_count else 0
      offset = (page - 1) * limit
      has_more = (page * limit) < total_count
      rows = c.execute(
        'SELECT m.id AS message_id, m.conversation_id, m.created_at, '
        'w.mode, w.title, w.summary, w.ended, w.rev, w.updated_at, w.author_principal_id, w.quick_listed, '
        'wn.name AS custom_name, '
        'au.handle AS au_handle, au.display_name AS au_display_name, au.kind AS au_kind, '
        '(pm.message_id IS NOT NULL) AS is_pinned '
        'FROM messages m '
        'JOIN widget_states w ON w.message_id=m.id '
        'LEFT JOIN widget_names wn ON wn.message_id=w.message_id '
        'LEFT JOIN principals au ON au.id=w.author_principal_id '
        'LEFT JOIN pinned_messages pm ON pm.conversation_id=m.conversation_id AND pm.message_id=m.id '
        f'WHERE {clause} '
        f"ORDER BY {'w.mode, ' if listed else ''}m.id DESC LIMIT ? OFFSET ?",      # 'live' sorts before 'static'
        (*params, limit, offset),
      ).fetchall()
      items = []
      for r in rows:
        custom_name = r['custom_name']
        display_name = custom_name if custom_name is not None else r['title']
        author = widget_person(c, actor, _person_meta(r, 'au', 'author_principal_id')) if r['author_principal_id'] is not None else None
        ended = bool(r['ended'])
        items.append({
          'message_id': r['message_id'],
          'conversation_id': r['conversation_id'],
          'mode': r['mode'],
          'title': r['title'],
          'custom_name': custom_name,
          'display_name': display_name,
          'summary': r['summary'],
          'ended': ended,
          'floatable': not (r['mode'] == 'live' and ended),
          'rev': r['rev'],
          'created_at': r['created_at'],
          'updated_at': r['updated_at'],
          'can_rename': can_rename,
          'quick_listed': bool(r['quick_listed']),
          'can_quick_list': can_quick_list and r['mode'] == 'static',
          'is_pinned': bool(r['is_pinned']),
          'author': author,
        })
      out = {
        'conversation_id': cid,
        'page': page,
        'limit': limit,
        'total_count': total_count,
        'total_pages': total_pages,
        'has_more': has_more,
        'widgets': items,
      }
      if listed:
        out['live_count'] = live_count
    mask = for_viewer(self.db, actor)
    return mask.project(out) if mask else out

  def search_widgets(self, actor, query, *, limit=8, floatable_only=False, include_all=False):
    """Search readable widgets for Ctrl+K, GET /widgets/search and MCP widget_search.

    A custom name is optional. Its exact, prefix, substring and compact hits
    precede the same four ranks for titles. Ties prefer the newest rename
    (or update/creation for unnamed widgets), then the highest message ID.
    """
    if (query is not None and (not isinstance(query, str) or len(query) > 100)
        or type(limit) is not int or not 1 <= limit <= 25
        or type(floatable_only) is not bool):
      raise ApiError(422, 'bad_widget_search_query', 'invalid widget search query parameters')
    q_raw = (query or '').strip()
    q_norm = _widget_name_norm(q_raw) if q_raw else ''
    with self.db.read() as c:
      live = self._principal(c, actor['id']) if actor and 'id' in actor.keys() else None
      if not live or live['status'] != 'admitted' or (live['kind'] == 'guest' and not is_active_human(c, live)):
        raise ApiError(403, 'not_member')
      if 'shell_session_hash' in actor.keys():
        self.guest_shell_session_now(c, actor)
      elif 'guest_digest' in actor.keys():
        self.guest_ceiling_now(c, actor)
      if not q_norm:
        return {'query': '', 'results': []}
      where = ["m.message_kind='widget'", "m.state!='cancelled'"]
      params = []
      if floatable_only:
        where.append("NOT (w.mode='live' AND w.ended=1)")
      if live['kind'] == 'guest':
        where.append('m.conversation_id IN (' + GUEST_CONVS + ')')
        params.extend((live['id'], live['id']))
      elif live['kind'] == 'agent':
        if not self._agent_spectator(c, live, include_all):
          where.append("cv.kind != 'human_dm'")
          where.append('EXISTS (SELECT 1 FROM conversation_members cm '
                       'WHERE cm.conversation_id=m.conversation_id AND cm.principal_id=?)')
          params.append(live['id'])
      elif live['kind'] == 'owner':
        where.append("(cv.kind != 'human_dm' OR EXISTS (SELECT 1 FROM conversation_members cm "
                     'WHERE cm.conversation_id=m.conversation_id AND cm.principal_id=?))')
        params.append(live['id'])
      elif not include_all:
        where.append('EXISTS (SELECT 1 FROM conversation_members cm '
                     'WHERE cm.conversation_id=m.conversation_id AND cm.principal_id=?)')
        params.append(live['id'])
      rows = c.execute(
        'SELECT w.message_id, m.conversation_id, wn.name AS custom_name, wn.renamed_at, '
        'COALESCE(wn.renamed_at, w.updated_at, m.created_at) AS recency, '
        'w.mode, w.title, w.summary, w.ended, '
        'cv.kind AS conversation_kind, '
        "CASE WHEN cv.kind='task' THEN tk.title WHEN cv.kind='project' THEN pr.name ELSE NULL END AS conversation_title "
        'FROM widget_states w '
        'JOIN messages m ON m.id=w.message_id '
        'JOIN conversations cv ON cv.id=m.conversation_id '
        'LEFT JOIN widget_names wn ON wn.message_id=w.message_id '
        'LEFT JOIN projects pr ON pr.id=cv.project_id '
        'LEFT JOIN tasks tk ON tk.id=cv.task_id '
        f"WHERE {' AND '.join(where)}",
        tuple(params),
      ).fetchall()
    mask = for_viewer(self.db, actor)
    compact_query = _widget_search_compact(q_norm)
    matched = []
    for r in rows:
      for base, field in ((0, 'custom_name'), (4, 'title')):
        rank = _widget_search_rank(r[field], q_norm, compact_query, mask)
        if rank is not None:
          matched.append((base + rank, -r['recency'], -r['message_id'], r))
          break
    matched.sort(key=lambda t: (t[0], t[1], t[2]))
    results = []
    for _rank, _neg_ts, _neg_mid, r in matched[:limit]:
      ended = bool(r['ended'])
      results.append({
        'message_id': r['message_id'],
        'conversation_id': r['conversation_id'],
        'conversation_kind': r['conversation_kind'],
        'conversation_title': r['conversation_title'],
        'mode': r['mode'],
        'ended': ended,
        'floatable': not (r['mode'] == 'live' and ended),
        'title': r['title'],
        'custom_name': r['custom_name'],
        'display_name': r['custom_name'] or r['title'],
        'summary': r['summary'],
        'renamed_at': r['renamed_at'],
      })
    page = {'query': '' if mask else q_raw, 'results': results}
    return mask.project(page) if mask else page
