"""Code-only history. A widget and a linked group each own one sequence of content addresses."""

from .events import ApiError
from .widgets import _fields, _id, _text

MAX_WIDGET_CODE_REVISIONS = 30


def _scope(mid, link):
  return ('code_group_id', link['code_group_id']) if link else ('widget_message_id', mid)


class WidgetRevisionsMixin:
  def _record_widget_revision(self, c, mid, actor, now, *, link=None, restored_from=None, note=''):
    """Called inside the writer's transaction, after changing the initiating widget."""
    key, value = _scope(mid, link)
    w = self._widget_row(c, mid)
    # _finish_code_edit compares against this card's pre-edit code. A detached card can
    # legitimately publish the same bytes as the last inherited group entry, under a new editor.
    seq = c.execute(f'SELECT COALESCE(MAX(seq),0)+1 FROM widget_code_revisions WHERE {key}=?',
                    (value,)).fetchone()[0]
    c.execute(f'INSERT INTO widget_code_revisions({key},seq,widget_rev,bundle_sha256,title,summary,change_note,'
              'restored_from_seq,actor_principal_id,actor_label,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)',
              (value, seq, w['rev'], w['bundle_sha256'], w['title'], w['summary'], note, restored_from,
               actor['id'], actor['display_name'], now))
    if seq > MAX_WIDGET_CODE_REVISIONS:
      c.execute(f'DELETE FROM widget_code_revisions WHERE {key}=? AND seq<=?',
                (value, seq - MAX_WIDGET_CODE_REVISIONS))
    return seq

  def _history_access(self, c, actor, mid, *, allow_read_all=False, write=False):
    if actor['kind'] not in ('owner', 'agent'):
      raise ApiError(403, 'widget_history_forbidden')
    observe = not write and (actor['kind'] == 'owner' or self._agent_spectator(c, actor, allow_read_all))
    w = self._widget(c, actor, mid, post=write, include_all=observe)
    if w['msg_state'] == 'cancelled':
      raise ApiError(404, 'no_widget')
    state, code = self._widget_edit_caps(c, actor, w, ignore_ended=True)
    if not (observe or state or code) or (write and not code):
      raise ApiError(403, 'widget_history_forbidden', 'You need permission to edit this widget.')
    return w, self._code_link(c, mid), code

  @staticmethod
  def _revision(c, mid, link, seq):
    key, value = _scope(mid, link)
    row = c.execute(f'SELECT * FROM widget_code_revisions WHERE {key}=? AND seq=?', (value, _id(seq))).fetchone()
    if not row:
      raise ApiError(404, 'revision_not_found')
    return row

  def widget_revisions(self, actor, mid, *, allow_read_all=False):
    with self.db.read() as c:
      w, link, code = self._history_access(c, actor, mid, allow_read_all=allow_read_all)
      key, value = _scope(mid, link)
      shared = self._shared_code_view(c, actor, w, include_all=actor['kind'] == 'owner') if link else None
      count = 1
      if shared:
        count = None if shared['hidden_copies'] else (
          int(self._code_copy_active(c, w)) + sum(x['active'] for x in shared['chats']))
      restore = code and not w['ended'] and (not shared or (shared['can_update_shared'] and not shared['behind']))
      rows = c.execute(
        'SELECT r.*,b.raw_bytes,p.display_name,cm.principal_id AS local_actor FROM widget_code_revisions r '
        'JOIN widget_bundles b ON b.sha256=r.bundle_sha256 LEFT JOIN principals p ON p.id=r.actor_principal_id '
        'LEFT JOIN conversation_members cm ON cm.conversation_id=? AND cm.principal_id=r.actor_principal_id '
        f'WHERE r.{key}=? ORDER BY r.seq DESC LIMIT ?',
        (w['conversation_id'], value, MAX_WIDGET_CODE_REVISIONS)).fetchall()
      current, items = None, []
      for r in rows:
        same = r['bundle_sha256'] == w['bundle_sha256']
        if current is None and same:
          current = r['seq']
        pid = r['actor_principal_id']
        if r['local_actor'] is None and actor['kind'] != 'owner':
          pid = None
        label = (r['actor_label'] or r['display_name']) if pid else ('System' if r['actor_kind'] == 'system' else 'Editor')
        # Shared revisions can originate in another conversation. Never copy its live summary into this one.
        local = not link or actor['kind'] == 'owner'
        items.append(dict(seq=r['seq'], widget_rev=r['widget_rev'], bundle_sha256=r['bundle_sha256'],
                          title=r['title'] if local else w['title'], summary=r['summary'] if local else '',
                          change_note=r['change_note'], restored_from_seq=r['restored_from_seq'],
                          actor_principal_id=pid, actor_kind=r['actor_kind'], actor_label=label,
                          created_at=r['created_at'], raw_bytes=r['raw_bytes'], current=current == r['seq'],
                          can_restore=bool(restore and not same)))
      return dict(message_id=mid, title=w['title'], rev=w['rev'], ended=bool(w['ended']), current_seq=current,
                  linked=bool(link), linked_count=count, can_restore=bool(restore), revisions=items)

  def widget_revision_bundle(self, actor, mid, seq):
    with self.db.read() as c:
      _, link, _ = self._history_access(c, actor, mid)
      target = self._revision(c, mid, link, seq)
      return self._verified_widget_bundle(c, target['bundle_sha256'])

  def widget_rollback(self, actor, mid, data):
    with self.db.tx() as c:
      w, link, _ = self._history_access(c, actor, mid, write=True)
      _fields(data, 'expected_rev target_seq note')
      if w['ended']:
        raise ApiError(409, 'widget_ended')
      if link:
        self._require_shared_update(c, actor, link)
        if self._code_behind(c, link, w['bundle_sha256']):
          raise ApiError(409, 'shared_code_behind', 'Sync this card before restoring shared code.')
      if type(data.get('expected_rev')) is not int:
        raise ApiError(422, 'bad_expected_rev')
      if data['expected_rev'] != w['rev']:
        raise ApiError(409, 'stale_rev', current_rev=w['rev'])
      note = _text(data['note'], 500, 'note') if 'note' in data else ''
      target = self._revision(c, mid, link, data.get('target_seq'))
      sha = target['bundle_sha256']
      if sha == w['bundle_sha256']:
        raise ApiError(409, 'already_current')
      now = self.now()
      lease = self._active_lease_row(c, mid, now)
      if lease and lease['holder_principal_id'] != actor['id'] and actor['id'] != w['controller_principal_id']:
        raise ApiError(409, 'edit_locked', 'This widget is currently being edited by someone else.')
      self._verified_widget_bundle(c, sha)
      mids = [mid]
      if link:
        gid = link['code_group_id']
        c.execute('UPDATE widget_code_groups SET bundle_sha256=?,code_rev=code_rev+1,updated_at=? WHERE id=?',
                  (sha, now, gid))
        mids.extend(row['message_id'] for row in self._code_copies(c, gid)
                    if row['message_id'] != mid and self._code_copy_active(c, row))
      stopped = woke = False
      for dest in mids:
        _, bot, wake = self._apply_shared_code(c, actor, dest, now, None, 'publish' if dest == mid else 'update',
                                               restore_sha=sha)
        stopped, woke = stopped or bot, woke or wake
      seq = self._record_widget_revision(c, mid, actor, now, link=link, restored_from=target['seq'], note=note)
      rev = w['rev'] + 1
      self._audit_widget(c, mid, actor, 'state_edit', {'bundle_sha256': w['bundle_sha256']},
                         {'bundle_sha256': sha, 'restored_from_seq': target['seq']}, now, rev)
    self.events.notify()
    if stopped:
      self._widget_bot_notify()
    if woke:
      self.delivery_cv_notify()
    return dict(message_id=mid, rev=rev, seq=seq, restored_from_seq=target['seq'], bundle_sha256=sha)
