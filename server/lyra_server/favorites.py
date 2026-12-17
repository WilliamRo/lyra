"""Principal-owned bookmarks. Item visibility is evaluated again on every read."""
from .db import loads
from .events import ApiError
from .guest_redact import for_viewer
from .guests import GUEST_CHATS, GUEST_CONVS
from .registry import can_read_all


# Each summary carries its chat id internally so guest grants use the same predicate as chat.
SUMMARIES = {
  'project': """SELECT p.id,p.name AS title,p.status,p.avatar,p.description,cv.id AS chat_id
    FROM projects p LEFT JOIN conversations cv ON cv.project_id=p.id AND cv.kind='project'""",
  'task': """SELECT t.id,t.kind,t.project_id,p.name AS project_title,t.title,t.status,
    CASE WHEN t.kind='task' THEN t.priority END AS priority,
    cv.id AS conversation_id,cv.id AS chat_id FROM tasks t JOIN projects p ON p.id=t.project_id
    LEFT JOIN conversations cv ON cv.task_id=t.id AND cv.kind='task'""",
  'message': """SELECT m.id,m.conversation_id,cv.id AS chat_id,cv.kind AS conversation_kind,
    CASE cv.kind WHEN 'task' THEN t.title WHEN 'project' THEN p.name
      ELSE (SELECT group_concat(display_name, ' · ') FROM principals
        WHERE id IN (SELECT principal_id FROM conversation_members WHERE conversation_id=cv.id))
    END AS conversation_title,cv.project_id,cv.task_id,s.id AS sender_id,s.handle,s.display_name,
    s.avatar,m.body,m.created_at FROM messages m JOIN conversations cv ON cv.id=m.conversation_id
    JOIN principals s ON s.id=m.sender_id LEFT JOIN projects p ON p.id=cv.project_id
    LEFT JOIN tasks t ON t.id=cv.task_id"""
}


def favorite_type(kind):
  if not isinstance(kind, str) or kind not in SUMMARIES:
    raise ApiError(400, 'bad_type', 'expected project, task or message')
  return kind


def favorite_audience(event, pid):
  return event['type'] != 'favorite' or event['payload'].get('principal_id') == pid


def summary(row, kind, mask=None):
  item = dict(row)
  item.pop('chat_id', None)
  if kind == 'project':
    item['avatar'] = loads(item['avatar'])
  if kind == 'message':
    body = item.pop('body')
    item['excerpt'] = ' '.join((mask.text(body) if mask else body).split())[:180]
    item['sender'] = {'id': item.pop('sender_id'), 'handle': item.pop('handle'),
                      'display_name': item.pop('display_name'), 'avatar': loads(item.pop('avatar'))}
  return item


class FavoritesMixin:
  def _favorite_viewer(self, c, pid):
    actor = c.execute('SELECT * FROM principals WHERE id=?', (pid,)).fetchone()
    if not actor or actor['status'] != 'admitted':
      raise ApiError(403, 'revoked', 'account access revoked')
    return actor

  def _favorite_scope(self, actor, kind):
    if actor['kind'] == 'guest':
      if kind == 'message':
        return ' AND s.chat_id IN (SELECT id FROM (' + GUEST_CONVS + '))', [actor['id'], actor['id']]
      return ' AND s.chat_id IN (SELECT id FROM (' + GUEST_CHATS + '))', [actor['id']]
    if kind == 'message':
      if actor['kind'] == 'owner':
        return (" AND (s.conversation_kind != 'human_dm' OR EXISTS ("
                'SELECT 1 FROM conversation_members cm WHERE cm.conversation_id=s.chat_id AND cm.principal_id=?))'), [actor['id']]
      if not can_read_all(actor, False):
        return ' AND s.chat_id IN (SELECT conversation_id FROM conversation_members WHERE principal_id=?)', [actor['id']]
      return (" AND s.conversation_kind != 'human_dm' AND (s.conversation_kind != 'agent_guest' OR EXISTS ("
              'SELECT 1 FROM conversation_members cm WHERE cm.conversation_id=s.chat_id AND cm.principal_id=?))'), [actor['id']]
    return '', []

  def favorites(self, pid, kind=None, compact=False):
    kinds = [favorite_type(kind)] if kind is not None else SUMMARIES
    result = []
    with self.db.read():        # Task #329: a read snapshot, not db.lock
      c = self.db.conn
      actor = self._favorite_viewer(c, pid)
      mask = for_viewer(self.db, actor)
      for key in kinds:
        scope, args = self._favorite_scope(actor, key)
        fields = 's.id' if compact else 's.*'
        rows = c.execute('SELECT f.created_at AS starred_at,' + fields + ' FROM favorites f JOIN (' +
                         SUMMARIES[key] + ') s ON s.id=f.item_id WHERE f.principal_id=? AND f.item_type=?' +
                         scope, [pid, key, *args])
        for row in rows:
          entry = {'item_type': key, 'item_id': row['id'], 'created_at': row['starred_at']}
          if not compact:
            entry['item'] = summary({k: row[k] for k in row.keys() if k != 'starred_at'}, key, mask)
          result.append(entry)
    return sorted(result, key=lambda f: (-f['created_at'], f['item_type'], f['item_id']))

  def set_favorite(self, pid, kind, item_id, add):
    favorite_type(kind)
    if type(item_id) is not int or not 0 < item_id < 2**63:
      raise ApiError(400, 'bad_item_id', 'expected a positive integer item id')
    with self.db.tx() as c:
      actor = self._favorite_viewer(c, pid)
      scope, args = self._favorite_scope(actor, kind)
      row = c.execute('SELECT * FROM (' + SUMMARIES[kind] + ') s WHERE s.id=?' + scope,
                      [item_id, *args]).fetchone()
      if row is None:
        raise ApiError(404, 'unknown_item', 'item unavailable')
      key = (pid, kind, item_id)
      event = {'principal_id': pid, 'item_type': kind, 'item_id': item_id}
      result = {'ok': True}
      if add:
        changed = c.execute('INSERT INTO favorites(principal_id,item_type,item_id,created_at) VALUES(?,?,?,?) '
                            'ON CONFLICT(principal_id,item_type,item_id) DO NOTHING', (*key, self.now())).rowcount
        stamp = c.execute('SELECT created_at FROM favorites WHERE principal_id=? AND item_type=? AND item_id=?',
                          key).fetchone()[0]
        event['created_at'] = stamp
        result['favorite'] = {'item_type': kind, 'item_id': item_id, 'created_at': stamp, 'item': summary(row, kind, for_viewer(self.db, actor))}
      else:
        changed = c.execute('DELETE FROM favorites WHERE principal_id=? AND item_type=? AND item_id=?', key).rowcount
      if changed:
        self.events.append(c, 'favorite', action='add' if add else 'remove', **event)
    if changed:
      self.events.notify()
    return result
