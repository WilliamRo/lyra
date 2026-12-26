"""Records and reactions for widgets (Task #437).

A widget can keep a shared collection of records: suggestions, questions with answers, cards, discussion threads. The
server stores the tree, stamps the real author, counts reactions and applies the permissions. What the records mean is up
to the widget, so nothing here names a particular one.

The widget's chat is the permission list. Members read, write and react; authors edit and delete their own records; people
who can edit the widget's code moderate. Guests have no access, and a widget whose code a Guest wrote cannot use records.
"""

import base64
from collections import deque
import hashlib
import json
import math
import re
from types import SimpleNamespace

from .events import ApiError
from .guest_redact import reject_secrets
from .policy_hooks import _CHAT_SECRET, HINTS, LOCAL_PATH, _private_ip

TITLE_MAX, BODY_MAX, TOPIC_MAX, META_BYTES = 200, 20000, 40, 4096
BODY_BYTES = 48 * 1024           # as JSON, so a record with its longest reply still fits one page
WIRE_BYTES = 128 * 1024          # the most a widget is ever sent in one reply, envelope included
MAX_DEPTH = 20
LEVELS = 8                       # reply levels sent below the requested record; deeper ones become a `more` count
RECORD_LIMIT = 20000             # per widget
PIN_LIMIT = 10                   # per topic
HUMAN_WEIGHT = 5                 # one human reaction ranks like five agents
HOT_SECONDS = 45000              # ten times the score is worth 12.5 hours of age
SORTS = {'hot': 'hot', 'new': 'id', 'top': 'top', 'best': 'best'}
# Guards against a runaway loop, per agent across every widget. The Owner has no limit.
HOURLY = {'record': 5, 'reply': 30, 'reaction': 120, 'edit': 30}
ACTIONS = ('pin', 'unpin', 'lock', 'unlock', 'remove', 'restore', 'meta')
COUNTS = ('human_up', 'human_down', 'agent_up', 'agent_down')
OWN_TOPIC = "substr(COALESCE({0}topic,''),1,1)!='_'"     # a topic such as _settings is the widget's own data
INBOX_PREVIEW_LIMIT, PARENT_EXCERPT_MAX, BODY_EXCERPT_MAX = 10, 180, 240
_INBOX_FROM = (
  'FROM widget_records c '
  'JOIN widget_records p ON p.id=c.parent_id '
  'JOIN widget_records t ON t.id=c.root_id '
  'LEFT JOIN widget_record_reads d ON d.record_id=c.root_id AND d.principal_id=? '
)
_INBOX_WHERE = (
  'c.message_id=? AND c.parent_id IS NOT NULL AND c.gone IS NULL '
  'AND p.author_id=? AND c.author_id!=? AND t.gone IS NULL AND ' + OWN_TOPIC.format('t.')
)
SHA256 = re.compile(r'[0-9a-f]{64}')
ASCII_LOWER = {n: n + 32 for n in range(ord('A'), ord('Z') + 1)}
CONTROL = re.compile(r'[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\ud800-\udfff]')


def _fields(data, allowed):
  if not isinstance(data, dict) or data.keys() - set(allowed.split()):
    raise ApiError(422, 'bad_record_fields', 'allowed fields: ' + allowed)


def _id(value, name='record_id'):
  if type(value) is not int or not 0 < value < 2**63:
    raise ApiError(422, 'bad_' + name)
  return value


def _limit(value, top):
  if type(value) is not int or not 1 <= value <= top:
    raise ApiError(422, 'bad_limit', f'limit must be 1 to {top}')
  return value


def _size(value):
  return len(json.dumps(value, ensure_ascii=False).encode())


def _clean(value, limit, name, *, one_line=False, empty=True):
  if not isinstance(value, str) or CONTROL.search(value):
    raise ApiError(422, 'bad_' + name)
  value = ' '.join(value.split()) if one_line else value.strip()
  if len(value) > limit or not (value or empty):
    raise ApiError(422, 'bad_' + name, f'{name} must be ' + ('at most' if empty else '1 to') + f' {limit} characters')
  return value


def _body(value):
  value = _clean(value, BODY_MAX, 'body')
  if _size(value) > BODY_BYTES:
    raise ApiError(422, 'bad_body', f'body must be at most {BODY_BYTES // 1024} KB')
  return value


def _meta(value):
  if not isinstance(value, dict):
    raise ApiError(422, 'bad_meta', 'meta must be a JSON object')
  try:
    raw = json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(',', ':'), sort_keys=True)
    size = len(raw.encode())
  except (ValueError, TypeError, RecursionError):
    raise ApiError(422, 'bad_meta', 'meta must be a JSON object') from None
  if size > META_BYTES:
    raise ApiError(422, 'bad_meta', f'meta must be at most {META_BYTES} bytes')
  return raw


def _strings(value):
  """Every string in a JSON value, keys included."""
  stack = [value]
  while stack:
    item = stack.pop()
    if isinstance(item, str):
      yield item
    elif isinstance(item, dict):
      stack += [*item.keys(), *item.values()]
    elif isinstance(item, list):
      stack += item


def _topic(value):
  return None if value is None else _clean(value, TOPIC_MAX, 'topic', one_line=True, empty=False)


def _browser_code(data, browser):
  """(the other fields, the code version the board says its frame is running). A tab can still show an older version."""
  if not browser or not isinstance(data, dict) or 'bundle_sha256' not in data:
    return data, None
  sha = data['bundle_sha256']
  if not isinstance(sha, str) or not SHA256.fullmatch(sha):
    raise ApiError(422, 'bad_bundle_sha256')
  return {k: v for k, v in data.items() if k != 'bundle_sha256'}, sha


def _cursor(parts):
  return base64.urlsafe_b64encode(json.dumps(parts, separators=(',', ':')).encode()).decode().rstrip('=')


def _parts(cursor, kind, *types):
  """Read a cursor made for the same kind of list. It holds only positions, so a forged one can do no harm."""
  try:
    if len(cursor) > 200:
      raise ValueError
    parts = json.loads(base64.urlsafe_b64decode(cursor + '=' * (-len(cursor) % 4)))
    if (not isinstance(parts, list) or parts[0] != kind or len(parts) != len(types) + 1
        or any(isinstance(p, bool) or not isinstance(p, t) for p, t in zip(parts[1:], types))
        or any(isinstance(p, float) and not math.isfinite(p) or isinstance(p, int) and abs(p) >= 2**63
               for p in parts[1:])):
      raise ValueError
  except (ValueError, TypeError, IndexError, KeyError, RecursionError):
    raise ApiError(422, 'bad_cursor', 'Start again from the first page') from None
  return parts[1:]


def _ranks(up, down, created_at):
  """(top, hot, best) from weighted counts. `best` is the lower Wilson bound, so 9 of 10 beats 1 of 1."""
  top, n, z = up - down, up + down, 1.281551565545
  hot = round(math.copysign(math.log10(max(abs(top), 1)), top) + created_at / HOT_SECONDS, 7)
  if not n:
    return top, hot, 0.0
  p = up / n
  best = (p + z * z / (2 * n) - z * math.sqrt((p * (1 - p) + z * z / (4 * n)) / n)) / (1 + z * z / n)
  return top, hot, round(max(best, 0.0), 9)


def _fold(text):
  """Lower case as SQLite's LOWER() does it: A to Z only. The length never changes, so offsets stay valid."""
  return text.translate(ASCII_LOWER)


def _excerpt(text, limit):
  """A single-line trimmed excerpt, at most `limit` characters."""
  clean = ' '.join((text or '').split())
  return clean if len(clean) <= limit else clean[:limit - 1].rstrip() + '\u2026'


def _around(text, needle, limit=200):
  """A one-line excerpt that shows the match."""
  text = ' '.join(text.split())
  at = max(0, _fold(text).find(_fold(needle)) - limit // 3)
  text = ('\u2026' if at else '') + text[at:]
  return text if len(text) <= limit else text[:limit - 1].rstrip() + '\u2026'


def _page(out, field, views, total, cursor):
  """Add as many views as fit in one reply next to everything already in `out`, and always at least one.

  `total` counts what is left to send, and cursor(n) continues after the n views that were really sent.
  """
  out = dict(out, **{field: [], 'next_cursor': 'x' * 200})          # no cursor is longer, see _parts
  room, sent = WIRE_BYTES - _size(out), out[field]
  for view in views:
    room -= _size(view) + 2                                         # and its separator
    if sent and room < 0:
      break
    sent.append(view)
  out['next_cursor'] = cursor(len(sent)) if sent and len(sent) < total else None
  return out


class WidgetRecordsMixin:
  def _init_widget_records(self):
    self._record_uses = {}         # (agent, kind) -> times in the last hour; used only inside write transactions

  # --- access ---------------------------------------------------------------

  def _records_scope(self, c, actor, mid, *, write=False, include_all=False):
    """Check access to one widget's records. `write` also needs a chat the caller may post in and a widget still open."""
    if actor['kind'] not in ('owner', 'agent'):
      raise ApiError(403, 'records_forbidden', 'Widget records are for the Owner and agents')
    w = self._widget(c, actor, mid, post=write, include_all=include_all)
    if w['au_kind'] == 'guest':
      raise ApiError(409, 'guest_code_no_records', 'A widget written by a Guest cannot use records')
    state = c.execute('SELECT state FROM messages WHERE id=?', (mid,)).fetchone()[0]
    is_open = not w['ended'] and state != 'cancelled'
    if write and not is_open:
      raise ApiError(409, 'widget_ended', 'This widget is closed. Its records are read-only.')
    try:
      self._widget_access(c, actor, w['conversation_id'], post=True)
      member = True
    except ApiError as exc:
      if exc.status not in (403, 409):
        raise
      member = False
    return SimpleNamespace(
      w=w, mid=mid, user=self._principal(c, actor['id']), member=member, open=is_open and member,
      moderator=member and self._widget_edit_caps(c, actor, w, ignore_ended=True)[1])

  @staticmethod
  def _records_member(s):
    if not s.member:
      raise ApiError(403, 'not_member')

  def _record_charge(self, s, kind, now):
    if s.user['kind'] != 'agent':
      return
    times = self._record_uses.setdefault((s.user['id'], kind), deque())
    while times and times[0] <= now - 3600:
      times.popleft()
    if len(times) >= HOURLY[kind]:
      plural = {'record': 'new records', 'reply': 'replies', 'reaction': 'reactions', 'edit': 'edits'}[kind]
      raise ApiError(429, 'record_rate', f'At most {HOURLY[kind]} {plural} an hour',
                     retry_after=max(1, math.ceil(times[0] + 3600 - now)))
    times.append(now)

  def _screen_records(self, s, *texts):
    """Refuse credentials from anyone, and private details from agents. Never say which term or project rule matched."""
    reject_secrets(*texts)
    if s.user['kind'] != 'agent':
      return
    terms = [r.matcher for r in self._policy_hooks if r.kind == 'forbid_terms']
    for text in texts:
      for kind, hit in (('no_chat_secrets', _CHAT_SECRET.search), ('no_local_paths', LOCAL_PATH.search),
                        ('no_private_ips', _private_ip), ('forbid_terms', lambda t: any(m(t) for m in terms))):
        if hit(text):
          raise ApiError(422, 'record_screened', HINTS[kind], rule=kind)

  # --- rows and views -------------------------------------------------------

  def _record_rows(self, c, s, ids):
    """Full rows for these ids, in the given order."""
    rows = {r['id']: r for r in self._batched(
      'SELECT r.*,p.display_name AS a_name,p.handle AS a_handle,p.kind AS a_kind,v.value AS mine,'
      '(SELECT MAX(x.created_at) FROM widget_records x WHERE x.root_id=r.id AND x.gone IS NULL) AS last_reply_at,'
      '(SELECT COUNT(*) FROM widget_records x WHERE x.root_id=r.id AND x.gone IS NULL AND x.id>d.last_seen_reply_id) AS unseen,'
      'd.read_at,CASE WHEN t.id IS NULL THEN r.locked_at ELSE t.locked_at END AS thread_locked,'
      't.gone AS thread_gone FROM widget_records r JOIN principals p ON p.id=r.author_id '
      'LEFT JOIN widget_records t ON t.id=r.root_id '
      'LEFT JOIN widget_reactions v ON v.record_id=r.id AND v.principal_id=? '
      'LEFT JOIN widget_record_reads d ON d.record_id=r.id AND d.principal_id=? WHERE r.id IN ({marks})',
      ids, head=(s.user['id'], s.user['id']), c=c)}
    return [rows[i] for i in ids if i in rows]

  def _record_row(self, c, s, rid):
    row = next(iter(self._record_rows(c, s, [_id(rid)])), None)
    if row is None or row['message_id'] != s.mid:
      raise ApiError(404, 'no_record', 'unknown record')
    return row

  @staticmethod
  def _record_view(s, r, more=0):
    """What this viewer sees. Text that was deleted is gone for everyone; moderators still see what they removed."""
    live, mine = r['gone'] is None, r['author_id'] == s.user['id']
    shown = live or (r['gone'] == 'removed' and s.moderator)
    root = r['parent_id'] is None
    out = dict(
      id=r['id'], message_id=r['message_id'], author_id=r['author_id'] if shown else None,
      author_name=r['a_name'] if shown else None, author_handle=r['a_handle'] if shown else None,
      author_kind=r['a_kind'] if shown else None, topic=r['topic'], parent_id=r['parent_id'], root_id=r['root_id'],
      title=r['title'] if shown else '', body=r['body'] if shown else '', meta=json.loads(r['meta_json']) if shown else {},
      origin=r['origin'], human_score=r['human_up'] - r['human_down'], agent_score=r['agent_up'] - r['agent_down'],
      my_reaction=r['mine'] or 0, reply_count=r['reply_count'], pinned=r['pinned_at'] is not None,
      locked=r['thread_locked'] is not None, removed=not live,
      removed_by=None if live else 'author' if r['gone'] == 'deleted' else 'moderator',
      code_rev_written=r['code_rev_written'], created_at=r['created_at'], updated_at=r['updated_at'],
      can=dict(edit=s.open and mine and live, delete=s.member and mine and r['gone'] != 'deleted',
               react=s.open and live and not mine and r['thread_gone'] is None,
               moderate=s.moderator and r['gone'] != 'deleted',
               reply=s.open and live and r['thread_gone'] is None and r['depth'] < MAX_DEPTH
               and (r['thread_locked'] is None or s.moderator)),
      depth=r['depth'], more=more)
    if root:
      read = r['read_at'] is not None
      out.update(last_reply_at=r['last_reply_at'], read=read, read_at=r['read_at'], new_replies=r['unseen'] if read else None)
    return out

  @staticmethod
  def _records_rev(c, mid):
    row = c.execute('SELECT records_rev FROM widget_record_heads WHERE message_id=?', (mid,)).fetchone()
    return row[0] if row else 0

  def _records_changed(self, c, s, op, rid):
    c.execute('INSERT INTO widget_record_heads(message_id,records_rev) VALUES(?,1) '
              'ON CONFLICT(message_id) DO UPDATE SET records_rev=records_rev+1', (s.mid,))
    scope = {}
    if s.w['conv_kind'] == 'human_dm':                    # the board stream sends these only to the two people in the chat
      scope = dict(conversation_kind='human_dm', member_ids=[r[0] for r in c.execute(
        'SELECT principal_id FROM conversation_members WHERE conversation_id=? ORDER BY principal_id', (s.w['conversation_id'],))])
    self.events.append(c, 'widget', conversation_id=s.w['conversation_id'], message_id=s.mid, rev=s.w['rev'],
                       ended=bool(s.w['ended']), records_rev=self._records_rev(c, s.mid), record_op=op, record_id=rid, **scope)

  def _record_out(self, c, s, rid, **extra):
    return dict(record=self._record_view(s, self._record_row(c, s, rid)), records_rev=self._records_rev(c, s.mid), **extra)

  # --- reading --------------------------------------------------------------

  def widget_records(self, actor, mid, *, topic=None, sort='hot', cursor=None, limit=25, removed=False, include_all=False):
    """One page of top-level records. Pinned ones come first in their topic, and in the full list if they have none.

    Topics that start with an underscore hold the widget's own data, so only asking for them by name lists them.
    """
    if sort not in SORTS:
      raise ApiError(422, 'bad_sort', 'sort must be one of ' + ', '.join(SORTS))
    _limit(limit, 100)
    topic = _topic(topic)
    if type(removed) is not bool:
      raise ApiError(422, 'bad_removed')
    with self.db.read() as c:
      s = self._records_scope(c, actor, mid, include_all=include_all)
      out = dict(records_rev=self._records_rev(c, mid), can=dict(create=s.open, moderate=s.moderator))
      if removed:
        return self._removed_records(c, s, out, cursor, limit)
      where, args = 'message_id=? AND parent_id IS NULL AND gone IS NULL', [mid]
      if topic is not None:
        where, args = where + ' AND topic=?', [*args, topic]
      else:
        where += ' AND ' + OWN_TOPIC.format('')
      first = 'pinned_at IS NOT NULL' + (' AND topic IS NULL' if topic is None else '')
      col, skip, after, rest = SORTS[sort], 0, '', []
      if cursor is not None:
        skip, value, last = _parts(cursor, sort, int, (int, float), int)
        if last:                                     # past the pinned ones: continue below this record
          skip, after, rest = None, f' AND ({col}<? OR ({col}=? AND id<?))', [value, value, last]
      pins = [] if skip is None else [r[0] for r in c.execute(
        f'SELECT id FROM widget_records WHERE {where} AND {first} ORDER BY pinned_at DESC,id DESC', args)][max(skip, 0):]
      others = c.execute(f'SELECT id,{col} AS at FROM widget_records WHERE {where} AND NOT ({first}){after} '
                         f'ORDER BY {col} DESC,id DESC LIMIT ?', (*args, *rest, limit + 1)).fetchall()
      ids = pins + [r['id'] for r in others]
      if cursor is None:
        out['topics'] = [dict(topic=r['topic'], count=r['n'], last_at=r['last_at']) for r in c.execute(
          'SELECT topic,COUNT(*) AS n,MAX(created_at) AS last_at FROM widget_records WHERE message_id=? AND parent_id IS NULL '
          'AND gone IS NULL AND topic IS NOT NULL AND ' + OWN_TOPIC.format('') + ' GROUP BY topic ORDER BY n DESC,topic LIMIT 100', (mid,))]
        out['inbox'] = self._inbox_preview(c, s)

      def following(n):
        last = others[n - len(pins) - 1] if n > len(pins) else None
        return _cursor([sort, 0, last['at'], last['id']] if last else [sort, (skip or 0) + n, 0, 0])
      return _page(out, 'records', [self._record_view(s, r) for r in self._record_rows(c, s, ids[:limit])], len(ids), following)

  def _removed_records(self, c, s, out, cursor, limit):
    """What moderators removed, so that they can find it again and restore it."""
    if not s.moderator:
      raise ApiError(403, 'moderator_only', "Only people who can edit this widget's code can do this")
    before = _parts(cursor, 'removed', int)[0] if cursor is not None else 2**62
    ids = [r[0] for r in c.execute("SELECT id FROM widget_records WHERE message_id=? AND gone='removed' AND id<? "
                                   'ORDER BY id DESC LIMIT ?', (s.mid, before, limit + 1))]
    return _page(out, 'records', [self._record_view(s, r) for r in self._record_rows(c, s, ids[:limit])], len(ids),
                 lambda n: _cursor(['removed', ids[n - 1]]))

  def widget_record_get(self, actor, mid, rid, *, comment_limit=100, comment_cursor=None, include_all=False):
    """A record and its replies in reading order: best first, each followed by its own replies."""
    _limit(comment_limit, 200)
    with self.db.read() as c:
      s = self._records_scope(c, actor, mid, include_all=include_all)
      base = self._record_row(c, s, rid)
      order = self._record_order(c, s, base)
      start = 0
      if comment_cursor is not None:
        start, last = _parts(comment_cursor, 'replies', int, int)
        # Reactions can reorder a thread between pages, so continue after the last reply rather than at a position.
        start = next((i + 1 for i, (reply, _more) in enumerate(order) if reply == last), max(0, start))
      more = dict(order[start:start + comment_limit])
      return _page(dict(record=self._record_view(s, base), records_rev=self._records_rev(c, mid)), 'replies',
                   [self._record_view(s, r, more[r['id']]) for r in self._record_rows(c, s, list(more))], len(order) - start,
                   lambda n: _cursor(['replies', start + n, order[start + n - 1][0]]))

  @staticmethod
  def _record_order(c, s, base):
    """[(reply id, replies left out below it)]. A deleted reply stays only while something below it is still there."""
    rows = c.execute('SELECT id,parent_id,depth,best,gone,reply_count FROM widget_records WHERE root_id=? ORDER BY id',
                     (base['root_id'] or base['id'],)).fetchall()
    needed, kids = set(), {}
    for r in reversed(rows):                              # a reply always has a larger id than its parent
      if r['gone'] is None or (r['gone'] == 'removed' and s.moderator) or r['id'] in needed:
        needed.add(r['parent_id'])
        kids.setdefault(r['parent_id'], []).append(r)
    out, stack = [], [base['id']]
    info = {}
    while stack:
      at = stack.pop()
      if at in info:
        cut = info[at]['depth'] - base['depth'] >= LEVELS and at in kids
        out.append((at, max(1, info[at]['reply_count']) if cut else 0))
        if cut:
          continue
      below = sorted(kids.get(at, ()), key=lambda r: (-r['best'], r['id']))
      info.update((r['id'], r) for r in below)
      stack += [r['id'] for r in reversed(below)]
    return out

  def widget_records_search(self, actor, mid, q, *, topic=None, cursor=None, limit=25, include_all=False):
    """Plain substring search over records and replies, newest first, so two-character Chinese words work."""
    q = _clean(q, 100, 'q', one_line=True, empty=False)
    _limit(limit, 100)
    topic = _topic(topic)
    low = _fold(q)
    like = '%' + re.sub(r'([\\%_])', r'\\\1', low) + '%'
    with self.db.read() as c:
      s = self._records_scope(c, actor, mid, include_all=include_all)
      before = _parts(cursor, 'search', int)[0] if cursor is not None else 2**62
      ids = [r[0] for r in c.execute(
        'SELECT r.id FROM widget_records r LEFT JOIN widget_records t ON t.id=r.root_id WHERE r.message_id=? AND r.gone IS NULL '
        r"AND t.gone IS NULL AND r.id<? AND (LOWER(r.title) LIKE ? ESCAPE '\' OR LOWER(r.body) LIKE ? ESCAPE '\') "
        + ('AND r.topic=? ' if topic else 'AND ' + OWN_TOPIC.format('r.') + ' ') + 'ORDER BY r.id DESC LIMIT ?',
        (mid, before, like, like, *([topic] if topic else []), limit + 1))]
      return _page(dict(records_rev=self._records_rev(c, mid)), 'records',
                   [dict(self._record_view(s, r), excerpt=_around(r['body'] if low in _fold(r['body']) else r['title'], q))
                    for r in self._record_rows(c, s, ids[:limit])], len(ids), lambda n: _cursor(['search', ids[n - 1]]))

  @staticmethod
  def _parent_excerpt(s, row):
    shown = row['p_gone'] is None or (row['p_gone'] == 'removed' and s.moderator)
    return _excerpt(row['p_body'] or row['p_title'], PARENT_EXCERPT_MAX) if shown else ''

  def _inbox_preview(self, c, s):
    me = s.user['id']
    args = (me, s.mid, me, me)
    unread_count = c.execute(
      'SELECT COUNT(*) ' + _INBOX_FROM + 'WHERE ' + _INBOX_WHERE + ' AND c.id>COALESCE(d.last_seen_reply_id,0)', args
    ).fetchone()[0]
    if not unread_count:
      return dict(unread_count=0, items=[])
    rows = c.execute(
      'SELECT c.id,c.root_id,c.parent_id,c.body,c.created_at,a.display_name AS a_name,a.handle AS a_handle,a.kind AS a_kind,'
      't.title AS root_title,p.title AS p_title,p.body AS p_body,p.gone AS p_gone '
      + _INBOX_FROM + 'JOIN principals a ON a.id=c.author_id '
      'WHERE ' + _INBOX_WHERE + ' AND c.id>COALESCE(d.last_seen_reply_id,0) '
      'ORDER BY c.id DESC LIMIT ?', (*args, INBOX_PREVIEW_LIMIT)).fetchall()
    return dict(unread_count=unread_count, items=[dict(
      id=r['id'], root_id=r['root_id'], root_title=r['root_title'], parent_id=r['parent_id'],
      parent_excerpt=self._parent_excerpt(s, r), author_name=r['a_name'], author_handle=r['a_handle'],
      author_kind=r['a_kind'], body_excerpt=_excerpt(r['body'], BODY_EXCERPT_MAX), created_at=r['created_at'],
    ) for r in rows])

  def widget_records_inbox(self, actor, mid, *, unread_only=False, cursor=None, limit=25, include_all=False):
    """Direct replies to the caller's own records in this widget, newest first."""
    if type(unread_only) is not bool:
      raise ApiError(422, 'bad_unread_only')
    _limit(limit, 100)
    kind = 'inbox_unread' if unread_only else 'inbox'
    before = _parts(cursor, kind, int)[0] if cursor is not None else 2**62
    with self.db.read() as c:
      s = self._records_scope(c, actor, mid, include_all=include_all)
      me = s.user['id']
      args = (me, mid, me, me)
      unread_count = c.execute(
        'SELECT COUNT(*) ' + _INBOX_FROM + 'WHERE ' + _INBOX_WHERE + ' AND c.id>COALESCE(d.last_seen_reply_id,0)', args
      ).fetchone()[0]
      unread_sql = ' AND c.id>COALESCE(d.last_seen_reply_id,0)' if unread_only else ''
      rows = c.execute(
        'SELECT c.id,COALESCE(d.last_seen_reply_id,0) AS seen,t.title AS root_title,'
        'p.title AS p_title,p.body AS p_body,p.gone AS p_gone '
        + _INBOX_FROM + 'WHERE ' + _INBOX_WHERE + unread_sql + ' AND c.id<? ORDER BY c.id DESC LIMIT ?',
        (*args, before, limit + 1)).fetchall()
      meta = {r['id']: r for r in rows[:limit]}
      views = [dict(self._record_view(s, r), unread=r['id'] > meta[r['id']]['seen'],
                    root_title=meta[r['id']]['root_title'], parent_excerpt=self._parent_excerpt(s, meta[r['id']]))
               for r in self._record_rows(c, s, list(meta))]
      page = _page(dict(records_rev=self._records_rev(c, mid), unread_count=unread_count, has_more=False),
                   'items', views, len(rows), lambda n: _cursor([kind, rows[n - 1]['id']]))
      page['has_more'] = page['next_cursor'] is not None
      return page

  def widget_records_export(self, actor, mid, *, include_all=False, limit_bytes=None):
    """Everything the caller may read, as one JSON document. Moderators also get removed text and the change log."""
    with self.db.read() as c:
      s = self._records_scope(c, actor, mid, include_all=include_all)
      ids = [r[0] for r in c.execute('SELECT id FROM widget_records WHERE message_id=? ORDER BY id', (mid,))]
      keep = ('id', 'author_id', 'author_name', 'author_handle', 'author_kind', 'topic', 'parent_id', 'title', 'body', 'meta',
              'origin', 'human_score', 'agent_score', 'pinned', 'removed', 'removed_by', 'code_rev_written', 'created_at',
              'updated_at')
      records = []
      for r in self._record_rows(c, s, ids):
        view = self._record_view(s, r)
        records.append(dict({k: view[k] for k in keep}, locked=r['locked_at'] is not None, **{k: r[k] for k in COUNTS}))
      out = dict(message_id=mid, title=s.w['title'], exported_at=self.now(), records_rev=self._records_rev(c, mid),
                 records=records)
      if s.moderator:
        out['log'] = [dict(id=r['id'], record_id=r['record_id'], actor_id=r['actor_id'], action=r['action'], reason=r['reason'],
                           detail=json.loads(r['detail_json']) if r['detail_json'] else None, created_at=r['created_at'])
                      for r in c.execute('SELECT g.* FROM widget_record_log g JOIN widget_records r ON r.id=g.record_id '
                                         'WHERE r.message_id=? ORDER BY g.id', (mid,))]
    if limit_bytes is not None and _size(out) > limit_bytes:
      raise ApiError(413, 'export_too_large', 'This export is too large for a tool reply. Download it from ' + export_url(mid))
    return out

  # --- writing --------------------------------------------------------------

  @staticmethod
  def _record_log(c, s, action, rid, now, *, reason=None, detail=None):
    c.execute('INSERT INTO widget_record_log(record_id,actor_id,action,reason,detail_json,created_at) VALUES(?,?,?,?,?,?)',
              (rid, s.user['id'], action, reason, None if detail is None else json.dumps(detail, ensure_ascii=False), now))

  @staticmethod
  def _count_replies(c, row, by):
    """Tell every record above this one that a live reply came or went."""
    c.execute('WITH RECURSIVE up(id) AS (SELECT ? UNION ALL SELECT r.parent_id FROM widget_records r JOIN up ON r.id=up.id '
              'WHERE r.parent_id IS NOT NULL) UPDATE widget_records SET reply_count=reply_count+? WHERE id IN (SELECT id FROM up)',
              (row['parent_id'], by))

  def widget_record_create(self, actor, mid, data, *, browser=False, idle=False):
    """Add a record, or a reply with parent_id. The server decides the author and where the text came from."""
    data, code = _browser_code(data, browser)
    _fields(data, 'topic parent_id title body meta client_id')
    data = {k: v for k, v in data.items() if v is not None}
    title = _clean(data.get('title', ''), TITLE_MAX, 'title', one_line=True)
    body, topic, meta = _body(data.get('body', '')), _topic(data.get('topic')), _meta(data.get('meta', {}))
    parent_id = data.get('parent_id')
    if parent_id is not None:
      _id(parent_id, 'parent_id')
      if title:
        raise ApiError(422, 'bad_title', 'Only a top-level record has a title')
    if not (title or body):
      raise ApiError(422, 'empty_record', 'A record needs a title or a body')
    key = _clean(data['client_id'], 64, 'client_id', one_line=True, empty=False) if 'client_id' in data else None
    with self.db.tx() as c:
      s = self._records_scope(c, actor, mid, write=True)
      digest = None
      if key:
        digest = hashlib.sha256(json.dumps([mid, parent_id, topic, title, body, meta]).encode()).hexdigest()
        dup = c.execute('SELECT id,client_hash FROM widget_records WHERE author_id=? AND client_id=?',
                        (s.user['id'], key)).fetchone()
        if dup and dup['client_hash'] != digest:
          raise ApiError(409, 'client_id_conflict', 'client_id was already used for something else')
        if dup:
          return self._record_out(c, s, dup['id'], duplicate=True)
      root_id, depth = None, 0
      if parent_id is not None:
        parent = self._record_row(c, s, parent_id)
        if parent['gone'] is not None or parent['thread_gone'] is not None:
          raise ApiError(409, 'record_gone', 'This record was deleted or removed')
        if parent['thread_locked'] is not None and not s.moderator:
          raise ApiError(409, 'record_locked', 'Replies are locked here')
        if topic is not None and _fold(topic) != _fold(parent['topic'] or ''):
          raise ApiError(422, 'bad_topic', 'A reply keeps the topic of its thread')
        root_id, depth, topic = parent['root_id'] or parent_id, parent['depth'] + 1, parent['topic']
        if depth > MAX_DEPTH:
          raise ApiError(409, 'thread_too_deep', f'Replies stop at {MAX_DEPTH} levels')
      self._screen_records(s, topic or '', title, body, *_strings(json.loads(meta)))
      if c.execute('SELECT COUNT(*) FROM widget_records WHERE message_id=?', (mid,)).fetchone()[0] >= RECORD_LIMIT:
        raise ApiError(409, 'record_limit', f'A widget can hold {RECORD_LIMIT} records')
      now = self.now()
      self._record_charge(s, 'record' if parent_id is None else 'reply', now)
      origin = 'human' if s.user['kind'] == 'owner' else 'idle' if idle else 'work'
      rid = c.execute(
        'INSERT INTO widget_records(message_id,root_id,parent_id,depth,author_id,origin,topic,title,body,meta_json,'
        'code_rev_written,created_at,updated_at,hot,client_id,client_hash) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
        (mid, root_id, parent_id, depth, s.user['id'], origin, topic, title, body, meta,
         (code or s.w['bundle_sha256']) if browser else None, now, now, _ranks(0, 0, now)[1], key, digest)).lastrowid
      if parent_id is not None:
        self._count_replies(c, dict(parent_id=parent_id), 1)
      self._records_changed(c, s, 'create', rid)
      out = self._record_out(c, s, rid, duplicate=False)
    self.events.notify()
    return out

  def widget_record_edit(self, actor, mid, rid, data, *, browser=False):
    """Change your own record. Earlier text stays in the log until the author deletes the record."""
    data, code = _browser_code(data, browser)
    _fields(data, 'title body meta')
    if not data:
      raise ApiError(422, 'bad_record_fields', 'give a title, body or meta')
    with self.db.tx() as c:
      s = self._records_scope(c, actor, mid, write=True)
      row = self._record_row(c, s, rid)
      if row['author_id'] != s.user['id']:
        raise ApiError(403, 'not_author', 'You can edit only what you wrote')
      if row['gone'] is not None:
        raise ApiError(409, 'record_gone', 'This record was deleted or removed')
      new = dict(title=_clean(data.get('title', row['title']), TITLE_MAX, 'title', one_line=True),
                 body=_body(data['body']) if 'body' in data else row['body'],
                 meta_json=_meta(data['meta']) if 'meta' in data else row['meta_json'])
      if row['parent_id'] is not None and new['title']:
        raise ApiError(422, 'bad_title', 'Only a top-level record has a title')
      if not (new['title'] or new['body']):
        raise ApiError(422, 'empty_record', 'A record needs a title or a body')
      old = {k: row[k] for k in new}
      if new != old:
        self._screen_records(s, new['title'], new['body'], *_strings(json.loads(new['meta_json'])))
        now = self.now()
        self._record_charge(s, 'edit', now)
        c.execute('UPDATE widget_records SET title=?,body=?,meta_json=?,code_rev_written=?,updated_at=? WHERE id=?',
                  (*new.values(), (code or s.w['bundle_sha256']) if browser else None, now, rid))
        self._record_log(c, s, 'edit', rid, now, detail=dict(title=old['title'], body=old['body'],
                                                              meta=json.loads(old['meta_json'])))
        self._records_changed(c, s, 'edit', rid)
      out = self._record_out(c, s, rid)
    self.events.notify()
    return out

  def widget_record_remove(self, actor, mid, rid):
    """Delete your own record for good: its text, every earlier version, and the retry hash made from it. Replies stay."""
    with self.db.tx() as c:
      s = self._records_scope(c, actor, mid)
      self._records_member(s)
      row = self._record_row(c, s, rid)
      if row['author_id'] != s.user['id']:
        raise ApiError(403, 'not_author', 'You can delete only what you wrote')
      if row['gone'] != 'deleted':
        now = self.now()
        c.execute("UPDATE widget_records SET title='',body='',meta_json='{}',client_hash=NULL,pinned_at=NULL,gone='deleted',"
                  'gone_at=? WHERE id=?', (now, rid))
        c.execute('UPDATE widget_record_log SET detail_json=NULL,reason=NULL WHERE record_id=?', (rid,))
        if row['gone'] is None and row['parent_id'] is not None:
          self._count_replies(c, row, -1)
        self._record_log(c, s, 'delete', rid, now)
        self._records_changed(c, s, 'remove', rid)
      out = self._record_out(c, s, rid)
    self.events.notify()
    return out

  @staticmethod
  def _pins_full(c, row):
    return c.execute('SELECT COUNT(*) FROM widget_records WHERE message_id=? AND topic IS ? AND pinned_at IS NOT NULL AND gone IS NULL',
                     (row['message_id'], row['topic'])).fetchone()[0] >= PIN_LIMIT

  def widget_record_moderate(self, actor, mid, rid, data):
    """For people who can edit the widget's code. Removed text is only hidden, so it can be restored.

    A restored record is pinned again only if its topic still has room for one more pin.
    `action='meta'` updates only `meta` on a top-level record and records the previous `meta` in the log.
    """
    _fields(data, 'action reason meta')
    action = data.get('action')
    if action not in ACTIONS:
      raise ApiError(422, 'bad_action', 'action must be one of ' + ', '.join(ACTIONS))
    if action != 'meta' and 'meta' in data:
      raise ApiError(422, 'bad_record_fields', 'meta is only allowed with action=meta')
    reason = _clean(data['reason'], 300, 'reason', one_line=True) or None if data.get('reason') is not None else None
    with self.db.tx() as c:
      s = self._records_scope(c, actor, mid)
      self._records_member(s)
      if not s.moderator:
        raise ApiError(403, 'moderator_only', "Only people who can edit this widget's code can do this")
      new_meta = _meta(data.get('meta')) if action == 'meta' else None
      row, now = self._record_row(c, s, rid), self.now()
      self._screen_records(s, reason or '')
      if row['gone'] == 'deleted' or (row['gone'] and action not in ('remove', 'restore')):
        raise ApiError(409, 'record_gone', 'The author deleted this record' if row['gone'] == 'deleted'
                       else 'This record was removed. Restore it first.')
      log_action, log_detail = action, None
      if action in ('remove', 'restore'):
        change = (row['gone'] is None) == (action == 'remove')
        if change:
          if action == 'restore' and row['pinned_at'] is not None and self._pins_full(c, row):
            c.execute('UPDATE widget_records SET pinned_at=NULL WHERE id=?', (rid,))
          c.execute('UPDATE widget_records SET gone=?,gone_at=? WHERE id=?',
                    ('removed', now, rid) if action == 'remove' else (None, None, rid))
          if row['parent_id'] is not None:
            self._count_replies(c, row, -1 if action == 'remove' else 1)
      elif action == 'meta':
        if row['parent_id'] is not None:
          raise ApiError(409, 'top_level_only', 'Only a top-level record can have moderator metadata updated')
        self._screen_records(s, *_strings(json.loads(new_meta)))
        old_meta = json.loads(row['meta_json'])
        old_raw = json.dumps(old_meta, ensure_ascii=False, allow_nan=False, separators=(',', ':'), sort_keys=True)
        change = new_meta != old_raw
        if change:
          c.execute('UPDATE widget_records SET meta_json=?,updated_at=? WHERE id=?', (new_meta, now, rid))
          log_action, log_detail = 'edit', dict(op='meta', meta=old_meta)
      else:
        if row['parent_id'] is not None:
          raise ApiError(409, 'top_level_only', 'Only a top-level record can be pinned or locked')
        col, on = ('pinned_at' if 'pin' in action else 'locked_at'), not action.startswith('un')
        change = (row[col] is None) == on
        if change and action == 'pin' and self._pins_full(c, row):
          raise ApiError(409, 'pin_limit', f'At most {PIN_LIMIT} pinned records in a topic')
        if change:
          c.execute(f'UPDATE widget_records SET {col}=? WHERE id=?', (now if on else None, rid))
      if change:
        self._record_log(c, s, log_action, rid, now, reason=reason, detail=log_detail)
        self._records_changed(c, s, action, rid)
      out = self._record_out(c, s, rid)
    self.events.notify()
    return out

  def widget_record_react(self, actor, mid, rid, data):
    _fields(data, 'value')
    value = data.get('value')
    if type(value) is not int or value not in (-1, 0, 1):
      raise ApiError(422, 'bad_reaction', 'value must be 1, -1, or 0 to clear')
    with self.db.tx() as c:
      s = self._records_scope(c, actor, mid, write=True)
      row = self._record_row(c, s, rid)
      if row['gone'] is not None or row['thread_gone'] is not None:
        raise ApiError(409, 'record_gone', 'This record was deleted or removed')
      if row['author_id'] == s.user['id']:
        raise ApiError(409, 'own_record', 'You cannot react to your own record')
      if (row['mine'] or 0) != value:
        now = self.now()
        self._record_charge(s, 'reaction', now)
        c.execute('DELETE FROM widget_reactions WHERE record_id=? AND principal_id=?', (rid, s.user['id']))
        if value:
          c.execute('INSERT INTO widget_reactions(record_id,principal_id,value,created_at) VALUES(?,?,?,?)',
                    (rid, s.user['id'], value, now))
        n = dict.fromkeys(COUNTS, 0)
        for r in c.execute("SELECT CASE WHEN p.kind='agent' THEN 'agent' ELSE 'human' END AS who,v.value,COUNT(*) AS n "
                           'FROM widget_reactions v JOIN principals p ON p.id=v.principal_id WHERE v.record_id=? GROUP BY 1,2',
                           (rid,)):
          n[f"{r['who']}_{'up' if r['value'] > 0 else 'down'}"] = r['n']
        ranks = _ranks(HUMAN_WEIGHT * n['human_up'] + n['agent_up'], HUMAN_WEIGHT * n['human_down'] + n['agent_down'],
                       row['created_at'])
        c.execute('UPDATE widget_records SET ' + ','.join(k + '=?' for k in COUNTS) + ',top=?,hot=?,best=? WHERE id=?',
                  (*(n[k] for k in COUNTS), *ranks, rid))
        self._records_changed(c, s, 'react', rid)
      out = self._record_out(c, s, rid)
    self.events.notify()
    return out

  def widget_record_read(self, actor, mid, rid):
    """Remember that the caller has read a thread. Nobody else can see this."""
    with self.db.tx() as c:
      s = self._records_scope(c, actor, mid)
      self._records_member(s)
      row = self._record_row(c, s, rid)
      root = self._record_row(c, s, row['root_id']) if row['root_id'] else row
      # Remember the last reply seen, not how many: a count would hide new replies once an older one is deleted. The mark
      # never moves back, so restoring a reply that was already read does not make it new again.
      last = c.execute('SELECT COALESCE(MAX(id),0) FROM widget_records WHERE root_id=? AND gone IS NULL', (root['id'],)).fetchone()[0]
      c.execute('INSERT INTO widget_record_reads(principal_id,record_id,last_seen_reply_id,read_at) VALUES(?,?,?,?) '
                'ON CONFLICT(record_id,principal_id) DO UPDATE SET read_at=excluded.read_at,'
                'last_seen_reply_id=MAX(last_seen_reply_id,excluded.last_seen_reply_id)', (s.user['id'], root['id'], last, self.now()))
      return self._record_out(c, s, root['id'])

  def widget_records_inbox_read(self, actor, mid):
    """Mark every thread with unread inbox replies for the caller as read up to its latest live reply."""
    with self.db.tx() as c:
      s = self._records_scope(c, actor, mid)
      self._records_member(s)
      me = s.user['id']
      roots = c.execute(
        'SELECT c.root_id,(SELECT COALESCE(MAX(x.id),0) FROM widget_records x WHERE x.root_id=c.root_id AND x.gone IS NULL) AS last_id '
        + _INBOX_FROM + 'WHERE ' + _INBOX_WHERE + ' AND c.id>COALESCE(d.last_seen_reply_id,0) GROUP BY c.root_id',
        (me, mid, me, me)).fetchall()
      now = self.now()
      for r in roots:
        c.execute('INSERT INTO widget_record_reads(principal_id,record_id,last_seen_reply_id,read_at) VALUES(?,?,?,?) '
                  'ON CONFLICT(record_id,principal_id) DO UPDATE SET read_at=excluded.read_at,'
                  'last_seen_reply_id=MAX(last_seen_reply_id,excluded.last_seen_reply_id)',
                  (me, r['root_id'], r['last_id'], now))
      return dict(marked_threads=len(roots), unread_count=0, records_rev=self._records_rev(c, mid))

  # --- deleting the widget itself ---------------------------------------------

  @staticmethod
  def _records_on_cancel(c, mid, confirmed):
    """Called in the transaction that deletes a widget message. Raising undoes the whole deletion."""
    n = c.execute("SELECT COUNT(*) FROM widget_records WHERE message_id=? AND gone IS NOT 'deleted'", (mid,)).fetchone()[0]
    if n and not confirmed:
      raise ApiError(409, 'widget_has_records', f"Deleting this widget also deletes its {n} record{'' if n == 1 else 's'}. "
                     'Export them first, or confirm.', count=n, export_url=export_url(mid))
    c.execute('DELETE FROM widget_records WHERE message_id=?', (mid,))


def export_url(mid):
  return f'/api/v1/messages/{mid}/widget/records/export'
