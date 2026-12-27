"""Widget code shared across chats (Task #433).

A linked widget is an ordinary widget: it has its own widget_states row, so state, chat, actions, bots, audio,
comments and Atrium pins never mix. The widget_code_* tables only record which widgets follow the same code.

Rules that keep chats apart:
- Only people who can edit the original's code (or the Owner) can update every copy, or link onward from one.
- Another chat's author never changes, and its last editor changes only to someone who can chat there.
- Images are cloned per chat. Only images sent with a shared code update reach other chats.
"""

from contextlib import contextmanager
import os
import re
import secrets
import shutil

from .events import ApiError
from .widgets import _bot_event_seq, _bot_view, _fields, _id, _quiet_count_fields, _text, _widget_editor_fields

CODE_COPY_LIMIT = 20
CODE_LINKS_PER_MIN = 5
CODE_OPS = ('detach', 'detach_all', 'sync')
LINK_FIELDS = ('link_widget_message_id mode title summary height_hint body controller_principal_id client_msg_id '
               'quiet_actions allow_collab_with_bot quick_listed')


class WidgetSharingMixin:
  @contextmanager
  def _cloned_files(self):
    """Image files cloned inside a write transaction disappear again if it rolls back."""
    files = []
    try:
      yield files
    except BaseException:
      for path in files:
        path.unlink(missing_ok=True)
      raise

  # --- reading a group ------------------------------------------------------

  @staticmethod
  def _received_code_writer(c, mid, sha):
    """Who wrote the code this widget got from another chat: None if it was written here, 0 if the history cannot say.

    A copy's author is the person who placed it, and stays that person when the original changes. The history also
    covers copies that were detached since.
    """
    writer, seen = None, set()
    while mid not in seen:
      seen.add(mid)
      got = c.execute(
        "SELECT code_group_id,event_kind FROM widget_code_audit WHERE message_id=? AND after_sha256=? "
        "AND event_kind!='detach' AND NOT (event_kind='link' AND before_sha256 IS NOT NULL) ORDER BY id DESC LIMIT 1",
        (mid, sha)).fetchone()
      if got is None or got['event_kind'] == 'publish':
        return writer
      gid = got['code_group_id']
      row = c.execute("SELECT actor_principal_id FROM widget_code_audit WHERE code_group_id=? AND event_kind='publish' "
                      'AND after_sha256=? ORDER BY id DESC LIMIT 1', (gid, sha)).fetchone()
      if row is not None:
        return row[0]
      # Never published in this group: it is the original's first code. The original may itself have received it.
      row = c.execute("SELECT w.message_id,w.author_principal_id FROM widget_code_audit a "
                      "JOIN widget_states w ON w.message_id=a.message_id WHERE a.code_group_id=? AND a.event_kind='link' "
                      'AND a.before_sha256=? AND w.bundle_sha256=?', (gid, sha, sha)).fetchone()
      if row is None or row['author_principal_id'] is None:
        return 0
      mid, writer = row['message_id'], row['author_principal_id']
    return 0

  @staticmethod
  def _code_link(c, mid):
    return c.execute(
      'SELECT l.message_id,l.media_customized,l.code_group_id,g.lead_message_id,g.bundle_sha256,g.code_rev '
      'FROM widget_code_links l JOIN widget_code_groups g ON g.id=l.code_group_id WHERE l.message_id=?', (mid,),
    ).fetchone()

  @staticmethod
  def _code_copies(c, gid):
    return c.execute(
      'SELECT l.message_id,l.media_customized,l.code_group_id,g.lead_message_id,g.bundle_sha256,g.code_rev,'
      'w.bundle_sha256 AS own_sha256,w.ended,m.conversation_id,cv.kind AS conversation_kind,'
      "CASE WHEN cv.kind='task' THEN tk.title WHEN cv.kind='project' THEN pr.name END AS conversation_title "
      'FROM widget_code_links l JOIN widget_code_groups g ON g.id=l.code_group_id '
      'JOIN widget_states w ON w.message_id=l.message_id JOIN messages m ON m.id=l.message_id '
      'JOIN conversations cv ON cv.id=m.conversation_id '
      'LEFT JOIN projects pr ON pr.id=cv.project_id LEFT JOIN tasks tk ON tk.id=cv.task_id '
      'WHERE l.code_group_id=? ORDER BY l.message_id', (gid,),
    ).fetchall()

  def _code_copy_active(self, c, copy):
    return not copy['ended'] and self._conv_writable_for_bot(c, copy['conversation_id'])

  def _can_update_shared_code(self, c, actor, link):
    """The caller has already shown code-edit rights on the copy being edited."""
    user = self._principal(c, actor['id'])
    if not user or user['status'] != 'admitted' or user['kind'] == 'guest':
      return False
    if user['kind'] == 'owner':
      return True
    lead = self._widget_row(c, link['lead_message_id']) if link['lead_message_id'] is not None else None
    if lead is not None and not lead['ended']:
      return self._widget_edit_caps(c, actor, lead)[1]
    active = [r for r in self._code_copies(c, link['code_group_id']) if self._code_copy_active(c, r)]
    return bool(active) and all(self._widget_edit_caps(c, actor, self._widget_row(c, r['message_id']))[1]
                                for r in active)

  @staticmethod
  def _shared_media_source(c, link):
    """The copy holding newer shared images than this one, or None.

    An images row (no hashes) names the code revision that published those images, and has a rev only if this copy
    really received them. Images a copy got when it was linked, or that were changed in one chat, never count, so
    they cannot reach another chat this way.
    """
    if link['media_customized']:
      return None
    gid, mid = link['code_group_id'], link['message_id']
    held = c.execute("SELECT COALESCE(MAX(code_rev),0) FROM widget_code_audit WHERE message_id=? AND code_group_id=? "
                     "AND (after_sha256 IS NULL OR event_kind='link')", (mid, gid)).fetchone()[0]
    return c.execute(
      'SELECT a.message_id,MAX(a.code_rev) AS media_rev FROM widget_code_links l '
      'JOIN widget_code_audit a ON a.message_id=l.message_id AND a.code_group_id=l.code_group_id '
      'WHERE l.code_group_id=? AND l.message_id!=? AND l.media_customized=0 AND a.after_sha256 IS NULL '
      'AND a.rev IS NOT NULL GROUP BY a.message_id HAVING media_rev>? '
      'ORDER BY media_rev DESC,a.message_id LIMIT 1', (gid, mid, held),
    ).fetchone()

  def _code_behind(self, c, link, own_sha):
    return own_sha != link['bundle_sha256'] or self._shared_media_source(c, link) is not None

  def _shared_code_view(self, c, actor, w, *, include_all=False):
    """For people who can edit this widget's code. Names only chats they can read, and never counts the rest."""
    link = self._code_link(c, w['message_id'])
    if link is None:
      return None
    chats, hidden = [], False
    for r in self._code_copies(c, link['code_group_id']):
      if r['message_id'] == w['message_id']:
        continue
      if not (self._can_chat(c, r['conversation_id'], actor)
              or (actor['kind'] == 'owner' and self._can_observe(c, actor, r['conversation_kind'], include_all))):
        hidden = True
        continue
      chats.append(dict(
        message_id=r['message_id'], conversation_id=r['conversation_id'], conversation_kind=r['conversation_kind'],
        conversation_title=r['conversation_title'], is_original=r['message_id'] == link['lead_message_id'],
        active=self._code_copy_active(c, r), behind=self._code_behind(c, r, r['own_sha256']),
      ))
    return dict(
      code_rev=link['code_rev'], is_original=link['lead_message_id'] == w['message_id'],
      behind=self._code_behind(c, link, w['bundle_sha256']), media_customized=bool(link['media_customized']),
      can_update_shared=self._can_update_shared_code(c, actor, link), chats=chats, hidden_copies=hidden,
    )

  def _code_events(self, c, actor, w, person):
    """This widget's sharing history. Readers see only that its code or images changed."""
    can_code = self._widget_edit_caps(c, actor, w, ignore_ended=True)[1]
    rows = c.execute(
      'SELECT * FROM widget_code_audit WHERE message_id=? AND (rev IS NOT NULL OR after_sha256 IS NOT NULL) '
      + ('' if can_code else "AND event_kind IN ('update','sync') ") + 'ORDER BY id DESC LIMIT 50',
      (w['message_id'],)).fetchall()
    out = []
    for r in rows:
      editor = self._principal(c, r['actor_principal_id'])
      out.append(dict(
        id=r['id'], message_id=r['message_id'], rev=r['rev'], event_kind=r['event_kind'],
        change='images' if r['after_sha256'] is None else 'code',
        # Null means someone outside this chat: show "Code updated from the original".
        actor=person(editor['id']) if editor and self._can_chat(c, w['conversation_id'], editor) else None,
        created_at=r['created_at'],
      ))
    return out

  # --- changing a group -----------------------------------------------------

  @staticmethod
  def _audit_code(c, link, mid, actor, kind, now, *, rev, code_rev, before=None, after=None, source_message_id=None):
    # source_message_id is for retry checks only. Never return it: it may be a message in another chat.
    c.execute('INSERT INTO widget_code_audit(code_group_id,message_id,source_message_id,event_kind,actor_principal_id,'
              'rev,code_rev,before_sha256,after_sha256,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)',
              (link['code_group_id'], mid, source_message_id, kind, actor['id'], rev, code_rev, before, after, now))

  @staticmethod
  def _widget_media_rows(c, mid):
    return c.execute('SELECT a.sha256,a.mime_type,a.filename,a.size_bytes,a.storage_relpath FROM widget_attachments wa '
                     'JOIN attachments a ON a.id=wa.attachment_id WHERE wa.widget_message_id=? '
                     'ORDER BY wa.position,wa.attachment_id', (mid,)).fetchall()

  def _clone_widget_media(self, c, actor, src_mid, dst_mid, now, files):
    """Replace one widget's images with new attachments copied from another. Return whether they changed."""
    rows = self._widget_media_rows(c, src_mid)
    if [tuple(r)[:4] for r in rows] == [tuple(r)[:4] for r in self._widget_media_rows(c, dst_mid)]:
      return False
    root, copied = self.settings.attachments_path, []
    # Files first: if one is missing, the copy's rows and images stay as they were.
    for r in rows:
      token = secrets.token_hex(24)
      rel = f'{token[:2]}/{token}.{r["storage_relpath"].rpartition(".")[2]}'
      path = root / rel
      path.parent.mkdir(mode=0o700, exist_ok=True)
      files.append(path)
      copied.append(rel)
      try:
        # Stored files are never rewritten, so a second name for the same bytes is a full copy: deleting either
        # leaves the other. It also keeps large images out of the write transaction.
        try:
          os.link(root / r['storage_relpath'], path)
        except FileNotFoundError:
          raise
        except OSError:
          shutil.copyfile(root / r['storage_relpath'], path)
      except FileNotFoundError:
        for made in copied:
          (root / made).unlink(missing_ok=True)
        raise ApiError(410, 'attachment_gone', 'No longer available') from None
    c.execute('DELETE FROM widget_attachments WHERE widget_message_id=?', (dst_mid,))
    for pos, (r, rel) in enumerate(zip(rows, copied)):
      aid = c.execute('INSERT INTO attachments(uploader_id,sha256,mime_type,filename,size_bytes,storage_relpath,'
                      'created_at) VALUES(?,?,?,?,?,?,?)',
                      (actor['id'], r['sha256'], r['mime_type'], r['filename'], r['size_bytes'], rel, now)).lastrowid
      c.execute('INSERT INTO widget_attachments(widget_message_id,attachment_id,position,created_at,bound_by) '
                'VALUES(?,?,?,?,?)', (dst_mid, aid, pos, now, actor['id']))
    return True

  def _pull_shared_code(self, c, actor, w, link, rev, now, files, kind):
    """Move one copy's code, and any newer shared images, to its group. Return (code changed, images changed)."""
    mid, old, new = w['message_id'], w['bundle_sha256'], link['bundle_sha256']
    if new != old:
      # A bound upload would keep the old bundle forever.
      c.execute('UPDATE widget_uploads SET bound_message_id=NULL,expires_at=0 WHERE bound_message_id=?', (mid,))
      c.execute('UPDATE widget_states SET bundle_sha256=? WHERE message_id=?', (new, mid))
      self._audit_code(c, link, mid, actor, kind, now, rev=rev, code_rev=link['code_rev'], before=old, after=new)
    images = False
    source = self._shared_media_source(c, link)
    if source is not None:
      try:
        images = self._clone_widget_media(c, actor, source['message_id'], mid, now, files)
      except ApiError as exc:
        if exc.code != 'attachment_gone':
          raise
      # A lost file must not hold up the code: the copy keeps the images it has.
      self._audit_code(c, link, mid, actor, kind, now, rev=rev if images else None, code_rev=source['media_rev'])
    return new != old, images

  def _apply_shared_code(self, c, actor, mid, now, files, kind, *, restore_sha=None):
    """Bring one active copy up to date in its own chat. Return its event, whether a bot stopped, and any wake."""
    w, link = self._widget_row(c, mid), self._code_link(c, mid)
    rev = w['rev'] + 1
    if restore_sha is None:
      code, images = self._pull_shared_code(c, actor, w, link, rev, now, files, kind)
    else:
      # History is code-only. Never pull images or dispatch a state patch on restore.
      code, images = restore_sha != w['bundle_sha256'], False
      if code:
        c.execute('UPDATE widget_uploads SET bound_message_id=NULL,expires_at=0 WHERE bound_message_id=?', (mid,))
        c.execute('UPDATE widget_states SET bundle_sha256=? WHERE message_id=?', (restore_sha, mid))
        if link:
          self._audit_code(c, link, mid, actor, kind, now, rev=rev, code_rev=link['code_rev'],
                           before=w['bundle_sha256'], after=restore_sha)
    if not (code or images):
      return None, False, False
    bot, rejected, stopped = self._active_bot_for_widget(c, mid), [], False
    if bot is not None and (code or bot['expires_at'] <= now):
      stopped = bot['expires_at'] > now
      rejected = self._revoke_widget_bot_in_tx(c, w, bot, now, reason='bundle_swapped' if stopped else 'expired',
                                               emit_event=False)
      bot = None
    c.execute('UPDATE widget_states SET rev=?,updated_at=? WHERE message_id=?', (rev, now, mid))
    here = self._can_chat(c, w['conversation_id'], self._principal(c, actor['id']))
    if here:
      c.execute("UPDATE widget_states SET last_edited_by_principal_id=?,last_edited_by_kind='principal',"
                'last_edited_by_bot_token_id=NULL,last_edited_by_bot_label=NULL,last_edited_at=? WHERE message_id=?',
                (actor['id'], now, mid))
    # A sync is an edit in this chat, so it tells the controller as any code edit does. Elsewhere only a stopped
    # bot is worth an agent turn, and the message must not name an editor that chat cannot see.
    woke = code and (stopped or kind == 'sync') and self._wake_widget_controller_in_tx(
      c, w, actor if here else self.ensure_system_principal(c, now), now, kind='bundle', rev=rev)
    w = self._widget_row(c, mid)
    event = dict(
      conversation_id=w['conversation_id'], message_id=mid, rev=rev, ended=False, ended_reason=None,
      summary=w['summary'], bundle_sha256=w['bundle_sha256'], acked_actions=[], rejected_actions=rejected,
      author_principal_id=w['author_principal_id'], is_guest_author=(w['au_kind'] == 'guest'),
      **_widget_editor_fields(w),
      bot=_bot_view(bot, w, now, admin=False) if bot is not None else None,
      quiet_actions=bool(w['quiet_actions']), allow_collab_with_bot=bool(w['allow_collab_with_bot']),
      allow_guest_audio=bool(w['allow_guest_audio']), bot_event_seq=_bot_event_seq(c, mid),
      media_ids=self._widget_media_ids(c, mid), **_quiet_count_fields(c, w),
    )
    self.events.append(c, 'widget', **event)
    return event, stopped, woke

  def _prepare_code_edit(self, c, actor, w, data, sha, now):
    """Check sharing inside the patch transaction. Return the remaining link and publish plan."""
    new_bundle = 'html' in data or 'upload_id' in data
    scope = data.get('code_scope', 'shared')
    if scope not in ('shared', 'this') or ('code_scope' in data and not new_bundle):
      raise ApiError(422, 'bad_code_scope', 'code_scope is "shared" or "this", and needs html or upload_id')
    link = self._code_link(c, w['message_id'])
    if link is None or not new_bundle:
      return link, None
    if scope == 'this':
      # Unlink while the trigger can still see the pre-edit bundle and revision. If any
      # subsequent validation fails, the transaction rolls back both the split and its audit.
      self._detach_code(c, actor, w, link, now)
      return None, None
    # Resending the same code is not a code edit, unless the caller asks to share the images sent with it.
    if sha == w['bundle_sha256'] and not ('code_scope' in data and 'media_attachment_ids' in data):
      return link, None
    self._require_shared_update(c, actor, link)
    if self._code_behind(c, link, w['bundle_sha256']):
      raise ApiError(409, 'shared_code_behind', 'This copy is behind the shared code. Sync it, then try again.')
    return link, 'publish'

  def _require_shared_update(self, c, actor, link, message=None):
    if not self._can_update_shared_code(c, actor, link):
      raise ApiError(403, 'shared_code_forbidden', message or 'Only people who can edit the original can update every '
                     'copy. Use code_scope "this" to change only this copy.')

  def _finish_code_edit(self, c, actor, w, link, plan, sha, rev, now, files, *, media_sent, media_changed):
    """Run after the edited widget's own row is written. Return (a bot stopped, a controller was woken)."""
    mid = w['message_id']
    if sha != w['bundle_sha256']:
      self._record_widget_revision(c, mid, actor, now, link=link)
    if plan is None:
      if link is not None and media_changed:
        c.execute('UPDATE widget_code_links SET media_customized=1 WHERE message_id=?', (mid,))
      return False, False
    gid, code_rev = link['code_group_id'], link['code_rev'] + 1
    c.execute('UPDATE widget_code_groups SET bundle_sha256=?,code_rev=?,updated_at=? WHERE id=?',
              (sha, code_rev, now, gid))
    if sha != w['bundle_sha256']:
      self._audit_code(c, link, mid, actor, 'publish', now, rev=rev, code_rev=code_rev,
                       before=w['bundle_sha256'], after=sha)
    if media_sent:
      c.execute('UPDATE widget_code_links SET media_customized=0 WHERE message_id=?', (mid,))
      self._audit_code(c, link, mid, actor, 'publish', now, rev=rev, code_rev=code_rev)
    stopped = woke = False
    for copy in self._code_copies(c, gid):
      if copy['message_id'] != mid and self._code_copy_active(c, copy):
        _event, bot_stopped, controller_woken = self._apply_shared_code(c, actor, copy['message_id'], now, files, 'update')
        stopped, woke = stopped or bot_stopped, woke or controller_woken
    return stopped, woke

  def _detach_code(self, c, actor, w, link, now):
    # The schema drops a group left with one widget.
    mid = w['message_id']
    self._audit_code(c, link, mid, actor, 'detach', now, rev=w['rev'], code_rev=link['code_rev'],
                     before=w['bundle_sha256'], after=w['bundle_sha256'])
    c.execute('UPDATE widget_code_groups SET lead_message_id=NULL WHERE id=? AND lead_message_id=?',
              (link['code_group_id'], mid))
    c.execute('DELETE FROM widget_code_links WHERE message_id=?', (mid,))

  def widget_code(self, actor, mid, data):
    _fields(data, 'op')
    op = data.get('op')
    if op not in CODE_OPS:
      raise ApiError(422, 'bad_widget_code_op', 'op must be detach, detach_all, or sync')
    changed, stopped, woke = True, False, False
    with self._cloned_files() as files, self.db.tx() as c:
      w = self._widget(c, actor, mid, post=True)
      if not self._widget_edit_caps(c, actor, w, ignore_ended=True)[1]:
        raise ApiError(403, 'code_edit_forbidden', 'Code edit permission is required')
      if w['ended']:
        raise ApiError(409, 'widget_ended')
      link = self._code_link(c, mid)
      if link is None:
        raise ApiError(409, 'code_not_shared', 'This widget does not share its code')
      now = self.now()
      if op == 'detach':
        self._detach_code(c, actor, w, link, now)
      elif op == 'detach_all':
        self._require_shared_update(c, actor, link)
        for copy in self._code_copies(c, link['code_group_id']):
          self._audit_code(c, link, copy['message_id'], actor, 'detach', now, rev=None, code_rev=link['code_rev'],
                           before=copy['own_sha256'], after=copy['own_sha256'])
        # Unlink first so each card inherits its history before the last link drops the group.
        c.execute('DELETE FROM widget_code_links WHERE code_group_id=?', (link['code_group_id'],))
      else:
        lease = self._active_lease_row(c, mid, now)
        if (lease is not None and lease['holder_principal_id'] != actor['id']
            and not (actor['kind'] == 'agent' and actor['id'] == w['controller_principal_id'])):
          view = self._active_lease_view(c, actor, mid, now)
          raise ApiError(409, 'edit_locked', 'This widget is currently being edited by someone else.', **view)
        event, stopped, woke = self._apply_shared_code(c, actor, mid, now, files, 'sync')
        changed = event is not None
      w = self._widget(c, actor, mid)
      out = dict(message_id=mid, op=op, changed=changed, rev=w['rev'], bundle_sha256=w['bundle_sha256'],
                 media_ids=self._widget_media_ids(c, mid),
                 shared_code=self._shared_code_view(c, actor, w, include_all=actor['kind'] == 'owner'))
    self.events.notify()
    if woke:
      self.delivery_cv_notify()
    if stopped:
      self._widget_bot_notify()
    return out

  # --- linking --------------------------------------------------------------

  def _link_widget(self, actor, cid, data, source=None):
    """Post a widget's code into another chat as a new widget with empty state."""
    if actor['kind'] == 'guest':
      raise ApiError(403, 'widget_link_forbidden', 'Guests cannot link widgets')
    _fields(data, LINK_FIELDS)
    src_mid = _id(data['link_widget_message_id'])
    height, body = data.get('height_hint'), data.get('body', '')
    if height is not None and (type(height) is not int or not 96 <= height <= 640):
      raise ApiError(422, 'bad_height_hint')
    if not isinstance(body, str) or re.search(r'[\x00\ud800-\udfff]', body):
      raise ApiError(422, 'bad_body')
    if any(type(data.get(k, False)) is not bool for k in ('quiet_actions', 'allow_collab_with_bot')):
      raise ApiError(422, 'bad_widget')
    title = _text(data['title'], 100, 'title') if 'title' in data else None
    summary = _text(data['summary'], 500, 'summary') if 'summary' in data else None
    key = _text(data['client_msg_id'], 64, 'client_msg_id') if 'client_msg_id' in data else None
    ctrl = data.get('controller_principal_id')
    if ctrl is not None:
      _id(ctrl)
    prefix = body + '\n\n' if body.strip() else ''
    with self._cloned_files() as files, self.db.tx() as c:
      self._widget_access(c, actor, cid, post=True)
      now = self.now()
      if key:
        dup = self._linked_duplicate(c, actor, cid, src_mid, data, key, title, prefix, summary)
        if dup is not None:
          return {'message': self.message_view(dup, c=c, viewer=actor), 'duplicate': True}
      # post=True checks real membership, so read-all access is never enough here.
      src = self._widget(c, actor, src_mid, post=True)
      if not self._widget_edit_caps(c, actor, src, ignore_ended=True)[1]:
        raise ApiError(403, 'code_edit_forbidden', 'Code edit permission is required')
      if src['au_kind'] == 'guest':
        raise ApiError(409, 'guest_code_not_linkable', 'Code written by a Guest cannot be used in another chat')
      if c.execute("SELECT 1 FROM messages WHERE id=? AND state='cancelled'", (src_mid,)).fetchone():
        raise ApiError(404, 'no_widget')
      if src['ended']:
        raise ApiError(409, 'widget_ended')
      mode = src['mode']
      if data.get('mode', mode) != mode or (mode == 'static' and ctrl is not None):
        raise ApiError(422, 'bad_widget_mode', 'a linked widget keeps the mode of its original')
      quick_listed = self._new_quick_listed(actor, data, mode)
      if mode == 'live':
        if ctrl is None and actor['kind'] == 'agent':
          ctrl = actor['id']
        if ctrl is None:
          raise ApiError(422, 'controller_required', 'controller_principal_id is required for live widgets')
        if not self._admitted_agent_member(c, cid, ctrl):
          raise ApiError(422, 'bad_controller')
      link = self._join_code_group(c, actor, src, now)
      title = src['title'] if title is None else title
      if summary is None:
        # A live summary describes the game in the original's chat, so it must not follow the code.
        summary = title if mode == 'live' else src['summary']
      res = self._send_in_tx(c, actor, body=prefix + summary, conversation_id=cid, client_msg_id=key, now=now,
                             source=source or 'human')
      mid = res['message']['id']
      c.execute("UPDATE messages SET message_kind='widget' WHERE id=?", (mid,))
      c.execute('INSERT INTO widget_states(message_id,bundle_sha256,mode,title,summary,height_hint,'
                'controller_principal_id,updated_at,original_creator_principal_id,author_principal_id,'
                'quiet_actions,allow_collab_with_bot,quick_listed) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)',
                (mid, link['bundle_sha256'], mode, title, summary, src['height_hint'] if height is None else height,
                 ctrl, now, actor['id'], actor['id'], int(data.get('quiet_actions', src['quiet_actions'])),
                 int(data.get('allow_collab_with_bot', False)), quick_listed))
      self._add_code_link(c, actor, link, mid, now, rev=1, before=None, source_message_id=src_mid)
      self._clone_widget_media(c, actor, src_mid, mid, now, files)
      res['message'] = self.message_view(mid, c=c, viewer=actor)
    return self._finish_send(res)

  def _linked_duplicate(self, c, actor, cid, src_mid, data, key, title, prefix, summary):
    """The widget an earlier attempt with this key created, or None. Later edits to either widget do not matter, but
    whatever can still be compared must match: the source, the body before the summary, and the fixed settings."""
    dup = c.execute(
      'SELECT m.id,m.conversation_id,m.body,w.mode,w.controller_principal_id,w.rev,w.title,w.summary,w.height_hint,'
      "w.quiet_actions,w.allow_collab_with_bot,a.source_message_id FROM messages m LEFT JOIN widget_states w ON w.message_id=m.id "
      "LEFT JOIN widget_code_audit a ON a.message_id=m.id AND a.event_kind='link' AND a.before_sha256 IS NULL "
      'WHERE m.sender_id=? AND m.client_msg_id=?', (actor['id'], key)).fetchone()
    if dup is None:
      return None
    ctrl = data.get('controller_principal_id')
    if ctrl is None and dup['mode'] == 'live' and actor['kind'] == 'agent':
      ctrl = actor['id']
    same = (
      dup['conversation_id'] == cid and dup['source_message_id'] == src_mid
      and data.get('mode', dup['mode']) == dup['mode'] and ctrl == dup['controller_principal_id']
      and data.get('height_hint', dup['height_hint']) in (None, dup['height_hint'])
      and ('quiet_actions' not in data or data['quiet_actions'] == bool(dup['quiet_actions']))
      and dup['body'].removesuffix(dup['summary']) == prefix
    )
    if same and dup['rev'] == 1:
      same = (title in (None, dup['title']) and summary in (None, dup['summary'])
              and data.get('allow_collab_with_bot', False) == bool(dup['allow_collab_with_bot']))
    if not same:
      raise ApiError(409, 'client_msg_id_conflict')
    return dup['id']

  def _join_code_group(self, c, actor, src, now):
    """Return the source's group, creating it on first use, once there is room for another copy."""
    link = self._code_link(c, src['message_id'])
    if link is not None:
      # Someone who can edit only a copy may not pass the original's code on, or use up its places.
      self._require_shared_update(c, actor, link, 'Only people who can edit the original can use its code in another '
                                  'chat. Detach this copy to link it on its own.')
    recent = c.execute(
      "SELECT COUNT(*) FROM widget_code_audit WHERE event_kind='link' AND before_sha256 IS NULL "
      'AND actor_principal_id=? AND created_at>?', (actor['id'], now - 60)).fetchone()[0]
    if recent >= CODE_LINKS_PER_MIN:
      raise ApiError(429, 'widget_link_rate', 'Too many linked widgets. Try again shortly.', retry_after=60)
    if link is None:
      gid = c.execute('INSERT INTO widget_code_groups(mode,lead_message_id,bundle_sha256,created_by,created_at,'
                      'updated_at) VALUES(?,?,?,?,?,?)',
                      (src['mode'], src['message_id'], src['bundle_sha256'], actor['id'], now, now)).lastrowid
      link = dict(code_group_id=gid, bundle_sha256=src['bundle_sha256'], code_rev=1)
      c.execute('UPDATE widget_code_revisions SET code_group_id=?,widget_message_id=NULL '
                'WHERE widget_message_id=?', (gid, src['message_id']))
      self._add_code_link(c, actor, link, src['message_id'], now, rev=src['rev'], before=src['bundle_sha256'])
      return link
    if self._code_behind(c, link, src['bundle_sha256']):
      raise ApiError(409, 'shared_code_behind', 'This copy is behind the shared code. Sync it, then try again.')
    if sum(self._code_copy_active(c, r) for r in self._code_copies(c, link['code_group_id'])) >= CODE_COPY_LIMIT:
      raise ApiError(409, 'shared_code_limit', f'This code is already in use in {CODE_COPY_LIMIT} active widgets')
    return link

  def _add_code_link(self, c, actor, link, mid, now, *, rev, before, source_message_id=None):
    # Only the original had this code already, so only its link row has a "before" hash.
    c.execute('INSERT INTO widget_code_links(message_id,code_group_id,linked_by,linked_at) VALUES(?,?,?,?)',
              (mid, link['code_group_id'], actor['id'], now))
    self._audit_code(c, link, mid, actor, 'link', now, rev=rev, code_rev=link['code_rev'], before=before,
                     after=link['bundle_sha256'], source_message_id=source_message_id)
