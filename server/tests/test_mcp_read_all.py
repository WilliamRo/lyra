"""Task #242: Owner opt-in read-all for Remote MCP Senator seats.

Covers the grant rules (Owner only, Remote MCP Senator/Consul seats only), the 56-tool classification,
behaviour with the flag off and on, the locks that stay in place (other agents'
diaries, every write), zero unread/receipt side effects, the hourly read log, and fail-closed
clearing on demotion and revocation.
"""
from concurrent.futures import ThreadPoolExecutor
import http.cookiejar
import time
import base64
import json
import sqlite3
import sys
import unittest
import urllib.parse
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent
ROOT = TESTS_DIR.parent
for _p in (str(ROOT), str(TESTS_DIR)):
  if _p not in sys.path:
    sys.path.insert(0, _p)

from lyra_server import backup  # noqa: E402
from lyra_server.db import Database, SCHEMA_VERSION  # noqa: E402
from lyra_server.mcp_tools import _HANDLERS  # noqa: E402
import test_mcp as _tm  # noqa: E402

PUBLIC_URL = _tm.PUBLIC_URL
PNG_1X1 = base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==')

# Every MCP tool, classified. 'read_all' tools widen to unjoined chats when the flag is on; 'own' tools
# keep their member/own scope whatever the flag says. A new tool must be added here deliberately.
TOOL_SCOPE = {
  'widget_state': 'read_all', 'widget_audit': 'read_all', 'widget_collaborators': 'own', 'widget_bot': 'own', 'widget_chat_list': 'read_all', 'widget_send': 'own',
  'widget_rename': 'own', 'widget_code': 'own', 'widget_list': 'read_all', 'widget_search': 'read_all',
  'widget_action': 'own', 'widget_reject': 'own', 'widget_chat_send': 'own',
  'atrium': 'own', 'widget_records': 'read_all', 'widget_inspect': 'read_all',
  'widget_source': 'read_all', 'widget_media': 'read_all',
  'widget_revisions': 'read_all', 'widget_rollback': 'own', 'wakeup': 'own', 'wakeup_schedule': 'own', 'calendar': 'own',
  'list_skills': 'read_all', 'get_skill': 'read_all', 'propose_skill': 'own', 'edit_skill': 'own',
  'archive_skill': 'own', 'review_skill_proposal': 'own',
  'list_conversations': 'read_all', 'read_conversation': 'read_all', 'list_tasks': 'read_all',
  'get_task': 'read_all', 'get_memory_snapshot': 'read_all', 'list_memory': 'read_all',
  'search_messages': 'read_all', 'get_message_location': 'read_all', 'list_pins': 'read_all',
  'get_comment_thread': 'read_all', 'get_task_timeline': 'read_all', 'get_me': 'read_all',
  'get_pending_messages': 'own', 'screen': 'read_all', 'draft_message': 'own', 'send_message': 'own', 'reply_message': 'own', 'react_message': 'own',
  'ack_message': 'own', 'read_diary': 'own', 'write_diary': 'own', 'edit_diary': 'own', 'delete_diary': 'own',
  'get_memory_delta': 'own', 'ack_memory_read': 'own', 'add_memory': 'own', 'edit_memory': 'own', 'delete_memory': 'own',
  'review_memory_proposal': 'own', 'get_dm_history': 'own', 'mark_conversation_read': 'own',
  'cancel_message': 'own', 'pin_message': 'own', 'create_comment_thread': 'own', 'reply_comment_thread': 'own',
  'dismiss_comment_thread': 'own', 'ask_owner': 'own', 'withdraw_question_card': 'own',
  'read_attachment': 'read_all', 'upload_attachment': 'own', 'update_avatar': 'own',
  'list_teammates': 'own', 'add_task_event': 'own', 'update_task': 'own',
}


class McpReadAllTests(unittest.TestCase):
  _boot = _tm.McpPhase1Tests._boot
  _http = _tm.McpPhase1Tests._http
  _json_req = _tm.McpPhase1Tests._json_req
  _login_owner = _tm.McpPhase1Tests._login_owner
  _enroll_guest = _tm.McpPhase1Tests._enroll_guest
  _join_agent = _tm.McpPhase1Tests._join_agent
  _dcr_to_token = _tm.McpPhase1Tests._dcr_to_token
  _rpc = _tm.McpPhase1Tests._rpc
  _call_tool = _tm.McpPhase1Tests._call_tool

  # --- fixture --------------------------------------------------------------

  def _owner(self, method, path, payload=None):
    st, _rh, data = self._json_req(self.base, method, path, payload, headers={'Origin': PUBLIC_URL}, jar=self.jar)
    return st, data

  def _tool(self, name, args=None, token=None):
    st, _rh, data = self._call_tool(self.base, token or self.tok, name, args or {})
    self.assertEqual(st, 200, data)
    return data['result']

  def _ok(self, name, args=None, token=None):
    res = self._tool(name, args, token)
    self.assertFalse(res['isError'], (name, res))
    return res['structuredContent']

  def _err(self, name, args=None, token=None):
    st, _rh, data = self._call_tool(self.base, token or self.tok, name, args or {})
    self.assertEqual(st, 200, data)
    if 'error' in data:  # refused at the JSON-RPC layer
      return {'error': data['error'].get('message')}
    res = data['result']
    self.assertTrue(res['isError'], (name, res))
    return res['structuredContent']

  def _denied(self, name, args=None):
    err = self._err(name, args)
    self.assertEqual(err.get('status'), 403, (name, err))
    return err

  def _grant(self, on=True, pid=None):
    return self._owner('PATCH', f"/api/v1/admin/principals/{pid or self.seat['id']}", {'mcp_read_all': on})

  def setUp(self):
    _d, self.settings, self.clock, self.app, self.base = self._boot()
    self.jar, _ = self._login_owner(self.base, self.settings)
    _cid, tok, self.seat = self._dcr_to_token(self.base, self.app, self.settings, owner_jar=self.jar,
                                              display_name='Read Seat', handle='readseat')
    self.tok = tok['access_token']
    self.assertEqual(self._rpc(self.base, self.tok, {'jsonrpc': '2.0', 'id': 'p0', 'method': 'ping'})[0], 200)
    self.legacy_tok, self.legacy = self._join_agent(self.base, self.jar, PUBLIC_URL, handle='legacyz',
                                                    display_name='Legacy Z')
    # A project and task the seat is not in, with a pin and a comment thread.
    st, proj = self._owner('POST', '/api/v1/projects', {
      'name': 'Hidden Proj', 'pm_principal_id': self.legacy['id'], 'member_ids': [self.legacy['id']]})
    self.assertEqual(st, 200, proj)
    self.proj = proj['project']
    self.proj_cid = self.proj['conversation_id']
    st, task = self._owner('POST', f"/api/v1/projects/{self.proj['id']}/tasks", {
      'title': 'Hidden Task', 'assignee_ids': [self.legacy['id']]})
    self.assertEqual(st, 200, task)
    self.task = task['task']
    st, m = self._owner('POST', f'/api/v1/conversations/{self.proj_cid}/messages', {'body': 'PROJ_SECRET_TEXT alpha'})
    self.assertEqual(st, 200, m)
    self.proj_msg = m['message']
    up = self.app.upload_attachment(self.app.owner_principal(), PNG_1X1, filename='secret.png', declared_type='image/png')
    with self.app.db.tx() as c:          # bound straight to the message: the chat's legacy agents cannot take images
      c.execute('INSERT INTO message_attachments(message_id, attachment_id, position) VALUES (?, ?, 0)',
                (self.proj_msg['id'], up['id']))
    self.proj_att = up
    self.assertEqual(self._owner('POST', f'/api/v1/conversations/{self.proj_cid}/pins',
                                 {'message_id': self.proj_msg['id']})[0], 200)
    st, th = self._owner('POST', f"/api/v1/messages/{self.proj_msg['id']}/comments",
                         {'body': 'COMMENT_SECRET_TEXT', 'quote_text': 'PROJ_SECRET_TEXT'})
    self.assertEqual(st, 200, th)
    self.thread_id = th['thread']['id']
    # Guest-shared project chat (in scope by Owner decision #14607) and a person-to-person DM (Task #378).
    st, gproj = self._owner('POST', '/api/v1/projects', {
      'name': 'Guest Proj', 'pm_principal_id': self.legacy['id'], 'member_ids': [self.legacy['id']]})
    self.gproj_cid = gproj['project']['conversation_id']
    self._owner('POST', f'/api/v1/conversations/{self.gproj_cid}/messages', {'body': 'GUEST_SHARED_TEXT'})
    self.gproj_id = gproj['project']['id']
    self.guest_jar, _gpid, ghandle = self._enroll_guest(self.base, self.jar, PUBLIC_URL, username='g_ra',
                                                        project_ids=[gproj['project']['id']])
    self.guest_handle = ghandle
    st, hdm = self._owner('POST', '/api/v1/messages', {'to': ghandle, 'body': 'HUMAN_DM_SECRET'})
    self.assertEqual(st, 200, hdm)
    self.hdm_cid = hdm['message']['conversation_id']
    # Another agent's diary.
    st, _rh, diary = self._json_req(self.base, 'POST', '/api/v1/diary', {'body': 'LEGACY_DIARY_SECRET'},
                                    headers={'Authorization': f'Bearer {self.legacy_tok}'})
    self.assertEqual(st, 200, diary)
    self.legacy_diary_id = (diary.get('entry') or diary)['id']
    # A note in the hidden project's notebook, and the hidden task's origin in the hidden project chat.
    st, mem = self._owner('POST', '/api/v1/memory', {'scope': 'project', 'project_id': self.proj['id'],
                                                     'body': 'PROJECT_NOTE_SECRET'})
    self.assertEqual(st, 200, mem)
    self.mem_id = (mem.get('entry') or mem)['id']
    with self.app.db.tx() as c:
      c.execute('UPDATE tasks SET origin_message_id=? WHERE id=?', (self.proj_msg['id'], self.task['id']))
    # The seat's own joined chat with the Owner.
    st, own = self._owner('POST', '/api/v1/messages', {'to': 'readseat', 'body': 'OWN_DM_TEXT'})
    self.own_cid = own['message']['conversation_id']

  def _appoint(self, pid=None):
    st, _rh, data = self._json_req(self.base, 'POST', '/api/v1/senate/senators',
                                   {'principal_id': pid or self.seat['id']}, headers={'Origin': PUBLIC_URL}, jar=self.jar)
    self.assertEqual(st, 200, data)

  # --- tests -----------------------------------------------------------------

  def test_all_56_tools_are_classified(self):
    self.assertEqual(len(_HANDLERS), 73)
    self.assertEqual(set(TOOL_SCOPE), set(_HANDLERS))

  def test_calendar_v80_shared_fields_holidays_and_private_reminders(self):
    self._appoint()
    self.assertEqual(self._grant()[0], 200)
    args = dict(kind='errand', title='Meeting report', day_date='2027-01-31',
                due_minute=600, importance='critical', location='Room 52')
    entry = self._ok('calendar', dict(args, action='create'))['entry']
    self.assertEqual({k: entry[k] for k in args}, args)
    self.assertTrue(entry['important'])
    args = dict(action='update', entry_id=entry['id'], expected_version=entry['version'], reason='Later')
    self.assertIn('error', self._err('calendar', dict(args, reminder_minutes=0)))
    updated = self._ok('calendar', dict(args, due_minute=None, important=True))['entry']
    self.assertIsNone(updated['due_minute'])
    self.assertEqual(updated['importance'], 'critical')
    record = self._ok('calendar', dict(action='get', entry_id=entry['id']))['entry']
    self.assertEqual(record['creator']['id'], entry['created_by'])
    self.assertNotIn('reminder_minutes', json.dumps(record))
    result = self._ok('calendar', {'action': 'list', 'from': '2027-01-31'})
    self.assertEqual(result['holidays'][0]['type'], 'work')
    self.assertNotIn('show_cn_holidays', result)

  def test_calendar_locked_entries_keep_the_same_boundary_with_read_all(self):
    times = dict(day_date='2032-01-01', timezone='UTC', start_minute=600, end_minute=660)
    window = {'from': times['day_date'], 'to': times['day_date'], 'tz': 'UTC'}
    secret = 'Private calendar detail'
    for fields in (dict(kind='errand', day_date=times['day_date']), dict(kind='event', **times)):
      st, data = self._owner('POST', '/api/v1/calendar/entries', dict(fields, title=secret, notes=secret))
      self.assertEqual(st, 201, data)
      self.assertTrue(data['entry']['locked'])
    eid = data['entry']['id']
    self.assertEqual(self._denied('calendar', {'action': 'list'})['error'], 'forbidden')
    self._appoint()
    for grant in (False, True):
      if grant:
        self.assertEqual(self._grant()[0], 200)
      for action in ('list', 'free_busy'):
        result = self._tool('calendar', dict(window, action=action))
        self.assertNotIn(secret, json.dumps(result))
        self.assertEqual(json.loads(result['content'][0]['text']), result['structuredContent'])
        busy, = result['structuredContent']['entries']
        self.assertEqual(set(busy), {'busy_only', *times, 'kind', 'start_at', 'end_at'})
        self.assertTrue(busy['busy_only'])
        if action == 'list':
          self.assertEqual(result['structuredContent']['next_event'], busy)
      preview = self._ok('calendar', dict(times, action='conflicts'))
      self.assertEqual(preview['conflicts'], [dict(busy_only=True, day_date=times['day_date'],
                                                   start_minute=600, end_minute=660)])
      for action in ('get', 'history', 'move', 'complete', 'reopen', 'cancel', 'update'):
        args = dict(action=action, entry_id=eid)
        if action not in ('get', 'history'):
          args.update(expected_version=999, reason='Stale test')
        err = self._denied('calendar', args)
        self.assertEqual(err['error'], 'entry_locked')
        self.assertNotIn('current', err)
        self.assertNotIn(secret, json.dumps(err))

  def test_calendar_source_writes_keep_membership_checks(self):
    self._appoint()
    fields = dict(action='create', kind='errand', day_date='2032-01-01', title='Follow up')
    for grant in (False, True):
      if grant:
        self.assertEqual(self._grant()[0], 200)
      for source in (dict(source_message_id=self.proj_msg['id']), dict(source_task_id=self.task['id']),
                     dict(source_conversation_id=self.proj_cid), dict(source_conversation_id=self.hdm_cid)):
        self.assertEqual(self._err('calendar', dict(fields, **source))['status'], 422)
    self.assertFalse(self._ok('calendar', {'action': 'list', 'from': fields['day_date']})['entries'])

  def test_calendar_annual_entries_parts_and_previews(self):
    self._appoint()
    base = dict(action='create', title='Review', day_date='2032-01-01', important=True, attachment_ids=[])
    b = self._ok('calendar', dict(base, kind='birthday'))['entry']
    self.assertEqual((b['important'], b['kind'], b['start_at']), (1, 'birthday', None))
    event = self._ok('calendar', dict(base, start_minute=600, end_minute=720))['entry']
    child = self._ok('calendar', dict(base, parent_id=event['id'], start_minute=660, end_minute=700,
                                       notes='x'*16384))['entry']
    self.assertEqual(child['parent_id'], event['id'])
    result = self._ok('calendar', {'action': 'list', 'from': '2032-01-01'})
    self.assertFalse(any('notes' in entry for entry in result['entries']))
    self.assertEqual(sum(row['child_count'] for row in result['entries']), 1)

  def test_calendar_collaborative_actions_and_version_conflicts(self):
    self._appoint()
    entry = self._ok('calendar', dict(action='create', kind='event', title='Review', day_date='2032-01-01',
                                     timezone='UTC', start_minute=600, end_minute=660))['entry']
    self.assertEqual((entry['locked'], entry['scope'], entry['weekday']), (0, 'lyra', 'Thursday'))
    eid = entry['id']
    detail = self._ok('calendar', dict(action='get', entry_id=eid))['entry']
    self.assertEqual(detail.pop('history')[0]['action'], 'create')
    self.assertEqual(detail.pop('creator')['id'], entry['created_by'])
    self.assertEqual(detail, dict(entry, children=[], attachments=[]))
    for fields in (dict(action='move', day_date='2032-01-02'), dict(action='update', title='New title'),
                   dict(action='cancel')):
      self.assertEqual(self._err('calendar', dict(fields, entry_id=eid, expected_version=1))['status'], 422)
    for fields in (dict(action='update', locked=True), dict(action='put_back'), dict(action='unlock'),
                   dict(action='complete', scope='personal')):
      _, _, data = self._call_tool(self.base, self.tok, 'calendar', dict(fields, entry_id=eid, expected_version=1))
      self.assertEqual(data['error']['code'], -32602, data)
    changes = [dict(action='update', title='Updated', reason='Clarify'),
               dict(action='move', day_date='2032-01-02', reason='Reschedule'),
               dict(action='complete'), dict(action='reopen'), dict(action='cancel', reason='Cancelled')]
    for version, fields in enumerate(changes, 1):
      result = self._ok('calendar', dict(fields, entry_id=eid, expected_version=version))
      self.assertEqual(result['entry']['version'], version + 1)
      self.assertEqual(result['conflicts'], [])
    self.assertEqual(result['entry']['status'], 'cancelled')
    err = self._err('calendar', dict(action='reopen', entry_id=eid, expected_version=1))
    self.assertEqual((err['status'], err['error'], err['current']), (409, 'version_conflict', result['entry']))
    records = self._ok('calendar', dict(action='history', entry_id=eid))['history']
    self.assertEqual([row['action'] for row in records], ['create'] + [x['action'] for x in changes])

  def test_memory_delta_member_scope_project_ack_and_behind_only_hints(self):
    self._appoint()
    self.assertEqual(self._grant(True)[0], 200)
    self.assertIn('PROJECT_NOTE_SECRET', self._ok('get_memory_snapshot')['text'])
    self.assertEqual(self._owner('POST', '/api/v1/memory', {'scope': 'org', 'body': 'Org note'})[0], 200)
    st, data = self._owner('POST', '/api/v1/projects', {'name': 'Joined', 'member_ids': [self.seat['id']]})
    self.assertEqual(st, 200, data)
    pid = data['project']['id']
    note = self._ok('add_memory', {'scope': 'project', 'project_id': pid, 'body': 'Member note'})['entry']
    full = self._ok('get_memory_delta')
    self.assertTrue(full['full'])
    self.assertIn('Member note', full['text'])
    self.assertNotIn('PROJECT_NOTE_SECRET', json.dumps(full))
    self.assertEqual(full['revisions']['projects'], {str(pid): 1})
    self.assertEqual(full['known'][str(note['id'])], 1)
    self.assertEqual(self._ok('get_memory_delta', {'known': full['known']})['text'], '')
    self.assertEqual(self._err('get_memory_delta', {'known': {'1': True}})['status'], 422)
    self.assertEqual(self._err('ack_memory_read', {'scope': 'project', 'revision': 1})['status'], 422)
    self.assertEqual(self._err('ack_memory_read', {'revision': 1, 'project_id': pid})['status'], 422)
    self._denied('ack_memory_read', {'scope': 'project', 'project_id': self.proj['id'], 'revision': 1})
    ack = {'scope': 'project', 'project_id': pid, 'revision': 1}
    self.assertEqual(self._err('ack_memory_read', {**ack, 'revision': 0})['error'], 'stale_revision')
    self.assertEqual(self._ok('ack_memory_read', ack), {'revision': 1, 'read_revision': 1})
    reads = [('get_pending_messages', {}), ('read_conversation', {'conversation_id': self.own_cid})]
    for name, args in reads:
      self.assertEqual(self._ok(name, args)['memory_sync_hint'],
                       {'org_revision': 1, 'org_read_revision': None, 'behind': True})
      status, _, out = self._rpc(self.base, None, {
        'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call', 'params': {'name': name, 'arguments': args}
      }, jar=self.guest_jar)
      self.assertIn(status, (401, 403))
      self.assertNotIn('memory_sync_hint', json.dumps(out))
    self.assertNotIn('memory_sync_hint', self._ok('get_me'))
    self.assertEqual(self._ok('ack_memory_read', {'revision': 1})['read_revision'], 1)
    for name, args in reads:
      self.assertNotIn('memory_sync_hint', self._ok(name, args))
    self.assertEqual(self._owner('POST', '/api/v1/memory', {'scope': 'org', 'body': 'Next note'})[0], 200)
    for name, args in reads:
      self.assertEqual(self._ok(name, args)['memory_sync_hint'],
                       {'org_revision': 2, 'org_read_revision': 1, 'behind': True})
    delta = self._ok('get_memory_delta', {'known': full['known']})
    self.assertIn('Next note', delta['text'])
    self.assertNotIn('Member note', delta['text'])

  def test_skill_tools_private_scopes_and_receipt_hint(self):
    self._appoint()
    self.assertEqual(self._grant(True)[0], 200)
    fields = {'slug': 'examples', 'title': 'Examples', 'body': 'On demand only', 'when_to_use': 'When learning'}
    peer = self.app.skill_add(self.app.owner_principal(), True,
                              {**fields, 'scope': 'agent', 'agent_id': self.legacy['id']})['skill']
    self._denied('get_skill', {'skill_id': peer['id']})
    self.assertNotIn('On demand only', json.dumps(self._ok('list_skills', {'include_body': True})))
    self._denied('edit_skill', {'skill_id': peer['id'], 'expected_version': 1, 'title': 'No'})
    personal = self._ok('propose_skill', {**fields, 'scope': 'agent'})['skill']
    self.assertEqual(personal['scope_id'], self.seat['id'])
    body = self._ok('get_skill', {'scope': 'agent', 'slug': 'examples'})['skill']
    self.assertEqual(body, personal)
    self.assertIn('data_notice', body)
    self.assertNotIn('body', self._ok('list_skills', {'scope': 'agent'})['skills'][0])
    item = {'skill_id': personal['id'], 'expected_version': 1}
    self.assertEqual(self._ok('edit_skill', {**item, 'title': 'Renamed'})['skill']['version'], 2)
    self.assertEqual(self._ok('archive_skill', {**item, 'expected_version': 2})['skill']['status'], 'archived')
    proposal = self._ok('propose_skill', {**fields, 'scope': 'org'})['skill']
    review = {'skill_id': proposal['id'], 'expected_version': 1, 'decision': 'approve'}
    self._denied('review_skill_proposal', review)
    self._ok('ack_memory_read', {'revision': 0})
    self.assertNotIn('memory_sync_hint', self._ok('get_pending_messages'))
    self.assertEqual(self._owner('POST', '/api/v1/senate/consuls', {'principal_id': self.seat['id']})[0], 200)
    self.assertEqual(self._ok('review_skill_proposal', review)['skill']['status'], 'active')
    self._denied('get_skill', {'skill_id': peer['id']})
    for method, args in [('get_pending_messages', {}), ('read_conversation', {'conversation_id': self.own_cid})]:
      self.assertEqual(self._ok(method, args)['memory_sync_hint'],
                       {'org_revision': 0, 'org_read_revision': 0, 'behind': False, 'skills_behind': True})
    delta = self._ok('get_memory_delta')
    self.assertNotIn('On demand only', json.dumps(delta))
    self.assertEqual(delta['known_skills'], {str(proposal['id']): 2})
    self.assertEqual(self._ok('get_memory_delta', {'known_skills': delta['known_skills']})['skills_changed'], [])
    self.assertEqual(self._ok('ack_memory_read', {'revision': 0, 'skill_revision': 1})['skill_revision'], 1)
    self.assertNotIn('memory_sync_hint', self._ok('get_pending_messages'))

  def test_schema_v33_migration_and_backup_allowlist(self):
    self.assertEqual(SCHEMA_VERSION, 80)
    self.assertIn('mcp_read_all_audit', backup.TABLES)
    cols = {r[1] for r in self.app.db.conn.execute('PRAGMA table_info(principals)')}
    self.assertTrue({'mcp_read_all', 'mcp_read_all_granted_at', 'mcp_read_all_granted_by'} <= cols)
    # A v32 database migrates in place.
    path = Path(self.settings.data_path) / 'v32.sqlite3'
    db = Database(path)
    db.close()
    conn = sqlite3.connect(path)
    conn.execute('DROP TABLE mcp_read_all_audit')
    conn.execute("UPDATE meta SET value='32' WHERE key='schema_version'")
    conn.commit()
    conn.close()
    db = Database(path)
    try:
      self.assertEqual(db.one("SELECT value FROM meta WHERE key='schema_version'")[0], '80')
      self.assertIsNotNone(db.one("SELECT name FROM sqlite_master WHERE name='mcp_read_all_audit'"))
    finally:
      db.close()

  def test_grant_rules_owner_only_mcp_senator_only(self):
    # Not a Senator yet -> 422.
    st, data = self._grant(True)
    self.assertEqual((st, data['error']), (422, 'not_senator'))
    # A non-MCP seat -> 422 (legacy is made Senator, then Consul, for the Consul checks below).
    self._appoint(self.legacy['id'])
    st, data = self._grant(True, pid=self.legacy['id'])
    self.assertEqual((st, data['error']), (422, 'not_mcp_seat'))
    st, consul = self._owner('POST', '/api/v1/senate/consuls', {'principal_id': self.legacy['id']})
    self.assertEqual(st, 200, consul)
    self.assertEqual(self.app.db.one('SELECT role FROM principals WHERE id=?', (self.legacy['id'],))[0], 'consul')
    # Not a boolean -> 422.
    self._appoint()
    st, data = self._grant('yes')
    self.assertEqual((st, data['error']), (422, 'bad_mcp_read_all'))
    # A Consul is refused with 403 on both routes that edit a seat.
    bearer = {'Authorization': f'Bearer {self.legacy_tok}'}
    st, _rh, data = self._json_req(self.base, 'PATCH', f"/api/v1/admin/principals/{self.seat['id']}",
                                   {'mcp_read_all': True}, headers=bearer)
    self.assertEqual(st, 403, data)
    st, _rh, data = self._json_req(self.base, 'PATCH', f"/api/v1/consul/agents/{self.seat['id']}/mcp",
                                   {'mcp_read_all': True}, headers=bearer)
    self.assertEqual((st, data['error']), (403, 'owner_only'))
    self.assertEqual(self.app.db.one('SELECT mcp_read_all FROM principals WHERE id=?', (self.seat['id'],))[0], 0)
    # A save that fails on another field leaves read-all off (one transaction).
    st, data = self._owner('PATCH', f"/api/v1/admin/principals/{self.seat['id']}",
                           {'mcp_read_all': True, 'provider': 'Not A Slug!'})
    self.assertEqual((st, data['error']), (422, 'bad_provider'))
    self.assertEqual(self.app.db.one('SELECT mcp_read_all FROM principals WHERE id=?', (self.seat['id'],))[0], 0)
    self.assertFalse(self._ok('get_me')['principal']['mcp_read_all'])
    # The Owner grants it, together with another field, in one save.
    st, data = self._owner('PATCH', f"/api/v1/admin/principals/{self.seat['id']}",
                           {'mcp_read_all': True, 'runtime': 'Example client'})
    self.assertEqual(st, 200, data)
    self.assertTrue(data['mcp_read_all'])
    owner_pid = self.app.db.one("SELECT id FROM principals WHERE kind='owner'")[0]
    self.assertEqual(data['mcp_read_all_granted_by'], owner_pid)
    actions = [json.loads(r[0]).get('action') for r in self.app.db.all(
      "SELECT payload FROM events WHERE type='principal' ORDER BY id DESC LIMIT 3")]
    self.assertIn('mcp_read_all', actions)
    self.assertTrue(self._ok('get_me')['principal']['mcp_read_all'])
    # A valid OAuth consent page never offers read-all.
    st_d, _rh, client = self._json_req(self.base, 'POST', '/oauth/register',
                                       {'client_name': 'Consent Probe', 'redirect_uris': [_tm.DEFAULT_REDIRECT]})
    self.assertEqual(st_d, 201, client)
    _v, challenge = _tm._pkce_pair('consent_probe_' + 'v' * 40)
    q = urllib.parse.urlencode({
      'response_type': 'code', 'client_id': client['client_id'], 'redirect_uri': _tm.DEFAULT_REDIRECT,
      'code_challenge': challenge, 'code_challenge_method': 'S256', 'resource': self.app.mcp_resource_uri(),
      'scope': 'mcp', 'state': 'st_probe'})
    st, _rh, html = self._http(self.base, 'GET', f'/oauth/authorize?{q}', jar=self.jar)
    self.assertEqual(st, 200)
    text = html.decode('utf-8', 'replace')
    self.assertIn('name="pending_id"', text)       # the real consent form, not an error page
    for word in ('read_all', 'read-all', 'read all', 'Read all'):
      self.assertNotIn(word, text)

  def test_every_tool_with_flag_off_and_on(self):
    """Every tool is called with the flag off and on. Read-all tools reveal the hidden project only when
    it is on; every other tool gives the same outcome either way."""
    self._appoint()
    project = {'scope': 'project', 'project_id': self.proj['id']}
    fields = {'slug': 'hidden-project', 'title': 'Hidden project guide', 'when_to_use': 'Only here', 'body': 'Manual'}
    skill = self.app.skill_add(self.app.owner_principal(), True, {**project, **fields})['skill']
    target = {'skill_id': skill['id'], 'expected_version': 1}
    w_att = self.app.upload_attachment(self.app.owner_principal(), PNG_1X1, filename='board.png',
                                       conversation_id=self.proj_cid, declared_type='image/png')
    widget = dict(mode='live', title='Test', summary='Summary', html='<b>Board</b>',
                  controller_principal_id=self.legacy['id'], media_attachment_ids=[w_att['id']])
    st, sent = self._owner('POST', f'/api/v1/conversations/{self.proj_cid}/widgets', widget)
    self.assertEqual(st, 201, sent)
    mid = sent['message']['id']
    self.assertEqual(self._owner('POST', f'/api/v1/messages/{mid}/widget/chat', {'body': 'hidden line'})[0], 201)
    self.assertEqual(self._owner('PUT', f'/api/v1/messages/{mid}/widget/name', {'name': 'HIDDEN_WIDGET_NAME'})[0], 200)
    self.assertEqual(self._owner('POST', f'/api/v1/messages/{mid}/widget/records', {'title': 'hidden record'})[0], 201)
    tab = 'read-all-matrix-tab'
    st, grant = self._owner('POST', '/api/v1/screen/start', dict(tab_id=tab, agent_id=self.seat['id']))
    self.assertEqual(st, 200, grant)
    sec = {
      'screen': ({'action': 'look'}, lambda r: r == {'at': 'project', 'project_id': self.proj['id']}),
      'widget_records': ({'message_id': mid, 'op': 'list'}, lambda r: r['records'][0]['title'] == 'hidden record'),
      'widget_inspect': ({'message_id': mid}, lambda r: 'Board' in r.get('text', '')),
      'widget_revisions': ({'message_id': mid}, lambda r: r['revisions'][0]['seq'] == 1),
      'widget_source': ({'message_id': mid}, lambda r: r['html'] == '<b>Board</b>' and r['media_count'] == 1),
      'widget_media': ({'message_id': mid, 'op': 'get', 'attachment_id': w_att['id']},
                       lambda r: r['attachment_id'] == w_att['id'] and r['inline'] is True),
      'widget_state': ({'message_id': mid}, lambda r: r['title'] == 'Test' and r['private'] is None),
      'widget_audit': ({'message_id': mid}, lambda r: bool(r['entries'])),
      'widget_chat_list': ({'message_id': mid}, lambda r: r['messages'][0]['body'] == 'hidden line'),
      'widget_list': ({'conversation_id': self.proj_cid}, lambda r: any(w['message_id'] == mid for w in r['widgets'])),
      'widget_search': ({'q': 'HIDDEN_WIDGET_NAME'}, lambda r: any(w['message_id'] == mid for w in r['results'])),
      'list_skills': (project, lambda r: 'Hidden project guide' in json.dumps(r)),
      'get_skill': ({'skill_id': skill['id']}, lambda r: r['skill']['body'] == 'Manual'),
      'list_conversations': ({}, lambda r: str(self.proj_cid) in json.dumps([c['id'] for c in r['conversations']])),
      'read_conversation': ({'conversation_id': self.proj_cid}, lambda r: 'PROJ_SECRET_TEXT' in json.dumps(r)),
      'search_messages': ({'query': 'PROJ_SECRET_TEXT'}, lambda r: bool(r['results'])),
      'get_message_location': ({'message_id': self.proj_msg['id']}, lambda r: r.get('conversation_id') == self.proj_cid),
      'list_pins': ({'conversation_id': self.proj_cid}, lambda r: str(self.proj_msg['id']) in json.dumps(r)),
      'get_comment_thread': ({'thread_id': self.thread_id}, lambda r: 'COMMENT_SECRET_TEXT' in json.dumps(r)),
      'get_task_timeline': ({'task_id': self.task['id']}, lambda r: r['task']['id'] == self.task['id']),
      'list_tasks': ({}, lambda r: any(t['id'] == self.task['id'] and t['origin_message_id'] == self.proj_msg['id']
                                       for t in r['tasks'])),
      'get_task': ({'task_id': self.task['id']}, lambda r: r['task']['origin_message_id'] == self.proj_msg['id']),
      'list_memory': ({'scope': 'project', 'project_id': self.proj['id']},
                      lambda r: 'PROJECT_NOTE_SECRET' in json.dumps(r)),
      'get_memory_snapshot': ({}, lambda r: 'PROJECT_NOTE_SECRET' in json.dumps(r)),
      'get_me': ({}, lambda r: r['principal']['mcp_read_all'] is True),
      'read_attachment': ({'attachment_id': self.proj_att['id']}, lambda r: r['id'] == self.proj_att['id']),
    }
    own = {
      'widget_send': dict(widget, conversation_id=self.proj_cid),
      'widget_collaborators': dict(message_id=mid),
      'widget_bot': dict(message_id=mid, op='get'),
      'widget_action': dict(message_id=mid, expected_rev=1, action='mark', client_action_id='one'),
      'widget_reject': dict(message_id=mid, action_id=1, reason='test'),
      'widget_chat_send': dict(message_id=mid, body='own-chat'),
      'widget_rename': dict(message_id=mid, name='SenatorProbeName'),
      'widget_code': dict(message_id=mid, op='detach'),
      'widget_rollback': dict(message_id=mid, expected_rev=1, target_seq=1),
      'atrium': dict(op='apply', expected_rev=0, ops=[dict(op='pin', widget_message_id=mid)]),
      'calendar': {'action': 'list'},
      'wakeup': {'action': 'set', 'conversation_id': self.proj_cid, 'kind': 'time', 'delay_sec': 120},
      'wakeup_schedule': {'action': 'set', 'conversation_id': self.proj_cid, 'kind': 'daily',
                          'time_hhmm': '12:00', 'timezone': 'UTC'},
      'propose_skill': {**project, **fields, 'slug': 'own-guide'},
      'edit_skill': {**target, 'title': 'Own title'},
      'archive_skill': target,
      'review_skill_proposal': {**target, 'decision': 'approve'},
      'draft_message': {'conversation_id': self.proj_cid, 'text': ''},
      'get_pending_messages': {'wait': 0}, 'send_message': {'conversation_id': self.proj_cid, 'body': 'own-1'},
      'reply_message': {'message_id': self.proj_msg['id'], 'body': 'own-2'},
      'react_message': {'message_id': self.proj_msg['id'], 'emoji': '\U0001f44d'},
      'ack_message': {'lease_id': 'no-such-lease', 'outcome': 'delivered'},
      'read_diary': {}, 'write_diary': {'body': 'seat diary line'},
      'edit_diary': {'entry_id': self.legacy_diary_id, 'body': 'own-3', 'expected_version': 1},
      'delete_diary': {'entry_id': self.legacy_diary_id, 'expected_version': 1},
      'get_memory_delta': {}, 'ack_memory_read': {'revision': 0},
      'add_memory': {'scope': 'project', 'project_id': self.proj['id'], 'body': 'own-4'},
      'edit_memory': {'entry_id': self.mem_id, 'body': 'own-5', 'expected_version': 1},
      'delete_memory': {'entry_id': self.mem_id, 'expected_version': 1},
      'review_memory_proposal': {'entry_id': self.mem_id, 'decision': 'approve', 'expected_version': 1},
      'get_dm_history': {'with_handle': 'legacyz'},
      'mark_conversation_read': {'conversation_id': self.proj_cid, 'last_read_message_id': self.proj_msg['id']},
      'cancel_message': {'message_id': self.proj_msg['id']},
      'pin_message': {'conversation_id': self.proj_cid, 'message_id': self.proj_msg['id'], 'pinned': False},
      'create_comment_thread': {'message_id': self.proj_msg['id'], 'body': 'own-6', 'quote_text': 'PROJ_SECRET_TEXT'},
      'reply_comment_thread': {'thread_id': self.thread_id, 'body': 'own-7'},
      'dismiss_comment_thread': {'thread_id': self.thread_id},
      'ask_owner': {'conversation_id': self.proj_cid, 'title': 'Q', 'evidence': 'e',
                    'questions': [{'label': 'Pick?', 'type': 'choice', 'options': ['A', 'B']}]},
      'withdraw_question_card': {'message_id': self.proj_msg['id'], 'card_index': 0},
      'list_teammates': {}, 'upload_attachment': {'filename': 'note.txt', 'text': 'hello'},
      'update_avatar': {'icon': 'gem', 'target_handle': 'legacyz'},
      'add_task_event': {'task_id': self.task['id'], 'summary': 'own-8'},
      'update_task': {'task_id': self.task['id'], 'status': 'done', 'expected_version': self.task.get('version', 1)},
    }
    self.assertEqual(set(sec) | set(own), set(_HANDLERS))
    self.assertEqual({k for k, v in TOOL_SCOPE.items() if v == 'read_all'}, set(sec))

    def outcome(name, args):
      if name == 'screen':
        with ThreadPoolExecutor(1) as pool:
          pending = pool.submit(self._call_tool, self.base, self.tok, name, args)
          for _ in range(150):
            key = self._owner('GET', '/api/v1/screen?tab_id=' + tab)[1].get('command_id')
            if key or pending.done():
              break
            time.sleep(.01)
          self.assertTrue(key)
          body = dict(tab_id=tab, session_id=grant['session']['id'], command_id=key)
          self.assertEqual(self._owner('POST', '/api/v1/screen/claim', body)[0], 200)
          page = dict(at='project', project_id=self.proj['id'])
          self.assertEqual(self._owner('POST', '/api/v1/screen/ack', dict(body, status='ok', page=page))[0], 200)
          st, _rh, data = pending.result(timeout=2)
      else:
        st, _rh, data = self._call_tool(self.base, self.tok, name, args)
      self.assertEqual(st, 200, (name, data))
      if 'error' in data:
        return ('rpc', data['error'].get('code')), None
      res = data['result']
      sc = res.get('structuredContent') or {}
      return (('error', sc.get('error'), sc.get('status')) if res['isError'] else ('ok',)), sc

    off = {name: outcome(name, args) for name, (args, _check) in sec.items()}
    own_off = {name: outcome(name, args)[0] for name, args in own.items()}
    self.assertEqual(self._grant(True)[0], 200)
    for name, (args, check) in sec.items():
      with self.subTest(tool=name, flag='on'):
        kind, body = outcome(name, args)
        self.assertEqual(kind, ('ok',), body)
        self.assertTrue(check(body), (name, body))
      with self.subTest(tool=name, flag='off'):
        kind, body = off[name]
        self.assertFalse(kind == ('ok',) and check(body), (name, kind, body))
    for name, args in own.items():
      with self.subTest(tool=name):
        self.assertEqual(outcome(name, args)[0], own_off[name])
    self.assertEqual(self.app.db.one('SELECT version FROM skills WHERE id=?', (skill['id'],))[0], 1)
    self.assertNotIn('Hidden project guide', json.dumps(self._ok('get_memory_delta')))
    # None of the own-scope calls landed anything in the hidden project.
    self.assertIsNone(self.app.db.one("SELECT 1 FROM messages WHERE body LIKE 'own-%'"))
    self.assertEqual(self.app.db.one('SELECT status FROM tasks WHERE id=?', (self.task['id'],))[0],
                     self.task['status'])

  def test_read_attachment_is_audited_beyond_membership_including_human_dm(self):
    self._appoint()
    self.assertEqual(self._err('read_attachment', {'attachment_id': self.proj_att['id']})['error'], 'attachment_forbidden')
    self.assertEqual(self._grant(True)[0], 200)
    self.assertEqual(self._ok('read_attachment', {'attachment_id': self.proj_att['id']})['kind'], 'image')
    logged = self.app.db.one("SELECT reads FROM mcp_read_all_audit WHERE tool='read_attachment' AND conversation_id=?",
                             (self.proj_cid,))
    self.assertEqual(logged[0], 1)                                                  # reaching beyond membership is logged
    mid = self.app.db.one('SELECT id FROM messages WHERE conversation_id=? LIMIT 1', (self.hdm_cid,))[0]
    secret = self.app.upload_attachment(self.app.owner_principal(), PNG_1X1, filename='dm.png', declared_type='image/png')
    with self.app.db.tx() as c:
      c.execute('INSERT INTO message_attachments(message_id, attachment_id, position) VALUES (?, ?, 0)', (mid, secret['id']))
    self.assertEqual(self._ok('read_attachment', {'attachment_id': secret['id']})['kind'], 'image')
    self.assertEqual(self._grant(False)[0], 200)
    self._denied('read_attachment', {'attachment_id': secret['id']})
    self.assertEqual(self.app.db.one(
      "SELECT reads FROM mcp_read_all_audit WHERE principal_id=? AND conversation_id=? AND tool='read_attachment'",
      (self.seat['id'], self.hdm_cid))[0], 1)

  def test_flag_off_keeps_member_scope_then_on_opens_reads(self):
    self._appoint()
    # Flag off: a Senator over /mcp still reads only its own chats.
    ids = {c['id'] for c in self._ok('list_conversations')['conversations']}
    self.assertNotIn(self.proj_cid, ids)
    self.assertNotIn(self.hdm_cid, ids)
    self.assertEqual(self._err('read_conversation', {'conversation_id': self.proj_cid})['error'], 'not_member')
    self.assertEqual(self._ok('search_messages', {'query': 'PROJ_SECRET_TEXT'})['results'], [])
    self._err('list_pins', {'conversation_id': self.proj_cid})
    self._err('get_comment_thread', {'thread_id': self.thread_id})
    self._err('get_message_location', {'message_id': self.proj_msg['id']})
    self._err('get_task_timeline', {'task_id': self.task['id']})
    self.assertFalse(self._ok('get_me')['principal']['mcp_read_all'])

    self.assertEqual(self._grant(True)[0], 200)
    ids = {c['id'] for c in self._ok('list_conversations')['conversations']}
    self.assertTrue({self.proj_cid, self.task['conversation_id'], self.gproj_cid} <= ids)
    self.assertIn(self.hdm_cid, ids)
    rc = self._ok('read_conversation', {'conversation_id': self.proj_cid})
    self.assertIn('PROJ_SECRET_TEXT alpha', json.dumps(rc))
    self.assertIn('GUEST_SHARED_TEXT', json.dumps(self._ok('read_conversation', {'conversation_id': self.gproj_cid})))
    hits = self._ok('search_messages', {'query': 'PROJ_SECRET_TEXT'})['results']
    self.assertIn(self.proj_msg['id'], {h['id'] for h in hits})
    self.assertIn(str(self.proj_msg['id']), json.dumps(self._ok('list_pins', {'conversation_id': self.proj_cid})))
    self.assertIn('COMMENT_SECRET_TEXT', json.dumps(self._ok('get_comment_thread', {'thread_id': self.thread_id})))
    self.assertEqual(self._ok('get_message_location', {'message_id': self.proj_msg['id']})['conversation_id'],
                     self.proj_cid)
    tl = self._ok('get_task_timeline', {'task_id': self.task['id']})
    self.assertEqual(tl['task']['id'], self.task['id'])
    self.assertEqual(self._ok('get_task', {'task_id': self.task['id']})['task']['id'], self.task['id'])

  def test_corrections_keep_remote_seat_scope_and_audit_only_readable_evidence(self):
    from lyra_server.events import ApiError
    from lyra_server.gantt_corrections import correct_gantt

    self._appoint()
    tid, cid = self.task['id'], self.task['conversation_id']
    st, data = self._owner('POST', f'/api/v1/conversations/{cid}/messages', {'body': '@legacyz please plan'})
    self.assertEqual(st, 200, data)
    mid = data['message']['id']
    with self.app.db.tx() as c:
      c.execute("UPDATE message_deliveries SET state='delivered', delivered_at=? WHERE message_id=? AND recipient_id=?",
                (self.app.now(), mid, self.legacy['id']))
      c.execute("INSERT INTO delivery_progress(message_id,recipient_id,phase,updated_at) VALUES(?,?,'done',?)",
                (mid, self.legacy['id'], self.app.now()))
      did = c.execute('SELECT id FROM message_deliveries WHERE message_id=? AND recipient_id=?',
                      (mid, self.legacy['id'])).fetchone()[0]
    st, data = self._owner('POST', f'/api/v1/conversations/{cid}/messages', {'body': 'Task approval'})
    self.assertEqual(st, 200, data)
    evidence = data['message']['id']
    path = f'/api/v1/tasks/{tid}/gantt-corrections'
    body = {'action': 'reclassify', 'span_ref': f'd:{did}', 'expected_correction_id': None,
            'expected_from_lane': 'coordination', 'to_lane': 'spec', 'idempotency_key': 'move',
            'reason': 'Synthetic plan', 'evidence_message_id': evidence}
    # OAuth tokens have no REST audience. Even at the service layer the seat lacks correction authority.
    st, _, _ = self._json_req(self.base, 'POST', path, body, headers={'Authorization': f'Bearer {self.tok}'})
    self.assertEqual(st, 401)
    with self.assertRaises(ApiError) as denied:
      correct_gantt(self.app, self.seat, False, tid, body)
    self.assertEqual((denied.exception.status, denied.exception.code), (403, 'correction_forbidden'))
    st, result = self._owner('POST', path, body)
    self.assertEqual(st, 201, result)
    self._denied('get_task_timeline', {'task_id': tid})
    st, data = self._owner('PATCH', f"/api/v1/projects/{self.proj['id']}",
                           {'member_ids': [self.legacy['id'], self.seat['id']]})
    self.assertEqual(st, 200, data)

    def audit():
      return self._ok('get_task_timeline', {'task_id': tid})['gantt']['corrections']

    self.assertEqual(audit(), [])   # In the project, still outside the task chat.
    self.assertEqual(self._grant(True)[0], 200)
    self.assertEqual(audit()[0]['evidence_message_id'], evidence)
    self.assertIsNotNone(self.app.db.one(
      "SELECT 1 FROM mcp_read_all_audit WHERE principal_id=? AND conversation_id=? AND tool='get_task_timeline'",
      (self.seat['id'], cid)))
    self.assertEqual(self._grant(False)[0], 200)
    self.assertEqual(audit(), [])
    st, data = self._owner('PATCH', f'/api/v1/tasks/{tid}', {
      'assignee_ids': [self.legacy['id'], self.seat['id']], 'expected_version': self.task['version']})
    self.assertEqual(st, 200, data)
    self.assertEqual(audit()[0]['evidence_message_id'], evidence)

  def test_locks_hold_with_flag_on(self):
    self._appoint()
    self.assertEqual(self._grant(True)[0], 200)
    # DM reads inherit the opt-in. They never make the seat a participant.
    dm = self._ok('read_conversation', {'conversation_id': self.hdm_cid})
    self.assertTrue(dm['read_only'])
    self.assertFalse(dm['can_pin'])
    self.assertEqual(len(self._ok('search_messages', {'query': 'HUMAN_DM_SECRET'})['results']), 1)
    self._ok('list_pins', {'conversation_id': self.hdm_cid})
    self._denied('mark_conversation_read', {'conversation_id': self.hdm_cid,
                                           'last_read_message_id': dm['messages'][0]['id']})
    # Other agents' diaries stay locked.
    self.assertNotIn('LEGACY_DIARY_SECRET', json.dumps(self._ok('read_diary')))
    # Every write stays scoped to joined chats and projects.
    self._denied('mark_conversation_read', {'conversation_id': self.proj_cid,
                                         'last_read_message_id': self.proj_msg['id']})
    self._denied('send_message', {'conversation_id': self.proj_cid, 'body': 'should not land'})
    self._denied('pin_message', {'conversation_id': self.proj_cid, 'message_id': self.proj_msg['id'], 'pinned': False})
    self._denied('create_comment_thread', {'message_id': self.proj_msg['id'], 'body': 'no',
                                        'quote_text': 'PROJ_SECRET_TEXT'})
    self._denied('reply_comment_thread', {'thread_id': self.thread_id, 'body': 'no'})
    self._denied('add_task_event', {'task_id': self.task['id'], 'summary': 'no'})
    self._denied('update_task', {'task_id': self.task['id'], 'status': 'done',
                               'expected_version': self.task.get('version', 1)})
    self._denied('add_memory', {'scope': 'project', 'project_id': self.proj['id'], 'body': 'no'})
    self.assertIsNone(self.app.db.one("SELECT 1 FROM messages WHERE body='should not land'"))

  def test_reads_have_no_side_effects_and_are_logged_hourly(self):
    self._appoint()
    self.assertEqual(self._grant(True)[0], 200)
    pid = self.seat['id']

    def snapshot():
      return (
        self.app.db.all('SELECT * FROM conversation_reads WHERE principal_id=?', (pid,)),
        self.app.db.all('SELECT id, state FROM messages WHERE conversation_id=? ORDER BY id', (self.proj_cid,)),
        self.app.db.all('SELECT id, state FROM message_deliveries ORDER BY id'),
      )

    before = [[tuple(r) for r in rows] for rows in snapshot()]
    self._ok('read_conversation', {'conversation_id': self.proj_cid})
    self._ok('read_conversation', {'conversation_id': self.proj_cid})
    self._ok('list_pins', {'conversation_id': self.proj_cid})
    self._ok('get_comment_thread', {'thread_id': self.thread_id})
    self._ok('read_conversation', {'conversation_id': self.own_cid})  # joined: not logged
    after = [[tuple(r) for r in rows] for rows in snapshot()]
    self.assertEqual(before, after)
    rows = {(r['conversation_id'], r['tool']): r['reads'] for r in self.app.db.all(
      'SELECT conversation_id, tool, reads FROM mcp_read_all_audit WHERE principal_id=?', (pid,))}
    self.assertEqual(rows[(self.proj_cid, 'read_conversation')], 2)
    self.assertEqual(rows[(self.proj_cid, 'list_pins')], 1)
    self.assertEqual(rows[(self.proj_cid, 'get_comment_thread')], 1)
    self.assertNotIn((self.own_cid, 'read_conversation'), rows)
    # A scoped search into an unjoined chat is logged even with zero hits.
    self.assertEqual(self._ok('search_messages', {'query': 'zz-no-such-text', 'conversation_id': self.proj_cid})['results'], [])
    self.assertIsNotNone(self.app.db.one(
      "SELECT 1 FROM mcp_read_all_audit WHERE principal_id=? AND conversation_id=? AND tool='search_messages'",
      (pid, self.proj_cid)))
    # Task views and the timeline log every unjoined chat they draw on (here the origin in the project chat).
    with self.app.db.tx() as c:
      c.execute('UPDATE tasks SET origin_message_id=? WHERE id=?', (self.proj_msg['id'], self.task['id']))
    self._ok('list_tasks')
    self._ok('get_task', {'task_id': self.task['id']})
    self._ok('get_task_timeline', {'task_id': self.task['id']})
    logged = {(r['conversation_id'], r['tool']) for r in self.app.db.all(
      'SELECT conversation_id, tool FROM mcp_read_all_audit WHERE principal_id=?', (pid,))}
    for tool in ('list_tasks', 'get_task', 'get_task_timeline'):
      self.assertIn((self.proj_cid, tool), logged)
    self.assertIn((self.task['conversation_id'], 'get_task_timeline'), logged)
    # A new hour starts a new row.
    self.clock.advance(3600)
    self._ok('read_conversation', {'conversation_id': self.proj_cid})
    self.assertEqual(self.app.db.one(
      "SELECT COUNT(*) FROM mcp_read_all_audit WHERE principal_id=? AND tool='read_conversation' "
      'AND conversation_id=?', (pid, self.proj_cid))[0], 2)
    # The Owner can read the log; an agent cannot.
    st, log = self._owner('GET', f'/api/v1/admin/principals/{pid}/mcp-read-log')
    self.assertEqual(st, 200, log)
    self.assertTrue(any(r['conversation_id'] == self.proj_cid for r in log['reads']))
    st, _rh, _ = self._json_req(self.base, 'GET', f'/api/v1/admin/principals/{pid}/mcp-read-log',
                                headers={'Authorization': f'Bearer {self.legacy_tok}'})
    self.assertIn(st, (401, 403))

  def test_eligibility_read_and_audit_share_one_lock(self):
    """The live grant check, the data read and the audit happen under one database lock, so a revoke cannot
    commit between the check and the read."""
    self._appoint()
    self.assertEqual(self._grant(True)[0], 200)
    w_att = self.app.upload_attachment(self.app.owner_principal(), PNG_1X1, filename='lock.png',
                                       conversation_id=self.proj_cid, declared_type='image/png')
    st_w, sent_w = self._owner('POST', f'/api/v1/conversations/{self.proj_cid}/widgets', {
      'mode': 'static', 'title': 'Lock Widget', 'summary': 'Lock summary',
      'html': '<p>LockCheck</p>', 'media_attachment_ids': [w_att['id']],
    })
    self.assertEqual(st_w, 201, sent_w)
    w_mid = sent_w['message']['id']
    seen = []
    real_eff, real_note = self.app.mcp_read_all_effective, self.app.note_mcp_read_all
    lock = self.app.db.lock

    def eff(pid, c=None):
      seen.append(('check', lock._is_owned()))
      return real_eff(pid, c)

    def note(pid, cids, tool):
      seen.append(('audit', lock._is_owned()))
      return real_note(pid, cids, tool)

    self.app.mcp_read_all_effective, self.app.note_mcp_read_all = eff, note
    try:
      for name, args in [('list_conversations', {}), ('read_conversation', {'conversation_id': self.proj_cid}),
                         ('search_messages', {'query': 'PROJ_SECRET_TEXT'}),
                         ('get_message_location', {'message_id': self.proj_msg['id']}),
                         ('list_pins', {'conversation_id': self.proj_cid}),
                         ('get_comment_thread', {'thread_id': self.thread_id}),
                         ('get_task_timeline', {'task_id': self.task['id']}), ('list_tasks', {}),
                         ('get_task', {'task_id': self.task['id']}), ('get_memory_snapshot', {}),
                         ('list_memory', {'scope': 'project', 'project_id': self.proj['id']}),
                         ('widget_source', {'message_id': w_mid}),
                         ('widget_media', {'message_id': w_mid, 'op': 'list'}),
                         ('widget_media', {'message_id': w_mid, 'op': 'get', 'attachment_id': w_att['id']})]:
        seen.clear()
        self._ok(name, args)
        with self.subTest(tool=name):
          self.assertTrue(seen and seen[0][0] == 'check', seen)
          self.assertTrue(all(owned for _kind, owned in seen), seen)
    finally:
      self.app.mcp_read_all_effective, self.app.note_mcp_read_all = real_eff, real_note

  def test_no_event_notify_while_holding_the_database_lock(self):
    """Event waiters take the event lock and then the database lock, so notifying under the database lock could
    deadlock. Reads settle and notify only after the lock is released; joined reads still settle."""
    self._appoint()
    self.assertEqual(self._grant(True)[0], 200)
    st, waiting = self._owner('POST', '/api/v1/messages', {'to': 'readseat', 'body': 'SETTLE_ME'})
    self.assertEqual(st, 200, waiting)
    calls = []
    lock = self.app.db.lock
    real_notify = self.app.events.notify

    def notify():
      calls.append(lock._is_owned())
      return real_notify()

    self.app.events.notify = notify
    try:
      self._ok('read_conversation', {'conversation_id': self.own_cid})
      for name, args in [('list_conversations', {}), ('read_conversation', {'conversation_id': self.proj_cid}),
                         ('search_messages', {'query': 'PROJ_SECRET_TEXT'}), ('list_pins', {'conversation_id': self.proj_cid}),
                         ('get_comment_thread', {'thread_id': self.thread_id}),
                         ('get_task_timeline', {'task_id': self.task['id']}), ('list_tasks', {}),
                         ('get_memory_snapshot', {}), ('list_memory', {'scope': 'project', 'project_id': self.proj['id']})]:
        self._ok(name, args)
    finally:
      self.app.events.notify = real_notify
    self.assertTrue(calls, 'the joined read should have settled and notified')
    self.assertFalse(any(calls), calls)
    state = self.app.db.one('SELECT state FROM messages WHERE id=?', (waiting['message']['id'],))[0]
    self.assertEqual(state, 'delivered')

  def test_blank_scoped_search_logs_nothing(self):
    self._appoint()
    self.assertEqual(self._grant(True)[0], 200)
    self.assertEqual(self._ok('search_messages', {'query': '   ', 'conversation_id': self.proj_cid})['results'], [])
    self.assertIsNone(self.app.db.one("SELECT 1 FROM mcp_read_all_audit WHERE tool='search_messages'"))

  def test_board_lists_read_own_seats_for_the_bronze_coin(self):
    """v2: the Owner's board names Senator/Consul Remote MCP seats with read-all off; a guest's board does not."""
    def owner_ids():
      st, board = self._owner('GET', '/api/v1/board')
      self.assertEqual(st, 200, board)
      return board['read_own_ids']

    self.assertNotIn(self.seat['id'], owner_ids())      # not a Senator yet
    self._appoint()
    self.assertIn(self.seat['id'], owner_ids())         # Senator, read-all off -> bronze
    self.assertEqual(self._grant(True)[0], 200)
    self.assertNotIn(self.seat['id'], owner_ids())      # read-all on -> normal coin
    self.assertEqual(self._grant(False)[0], 200)
    # Guests never see Senate coins, so their board carries no read-all state, even for a seat they can see.
    gjar = self.guest_jar
    st, _ = self._owner('PATCH', f"/api/v1/projects/{self.gproj_id}",
                        {'member_ids': [self.legacy['id'], self.seat['id']]})
    self.assertEqual(st, 200)
    st, _rh, gboard = self._json_req(self.base, 'GET', '/api/v1/board', headers={'Origin': _tm.PUBLIC_URL}, jar=gjar)
    self.assertEqual(st, 200, gboard)
    self.assertNotIn('read_own_ids', gboard)
    # A read-all change emits only the Owner-side event, which guests never receive.
    last = self.app.db.one('SELECT MAX(id) FROM events')[0]
    self.assertEqual(self._grant(True)[0], 200)
    new = [json.loads(r[0]).get('action') for r in self.app.db.all(
      "SELECT payload FROM events WHERE type='principal' AND id>?", (last,))]
    self.assertEqual(new, ['mcp_read_all'])

  def test_one_way_dm_and_attachment_require_current_opt_in(self):
    self._appoint()
    sender = self.app.principal_for_token(self.legacy_tok)
    att = self.app.upload_attachment(sender, PNG_1X1, filename='example.png', declared_type='image/png')
    st, _, sent = self._json_req(self.base, 'POST', '/api/v1/messages',
                                 {'to': self.guest_handle, 'body': 'FixtureParcel', 'attachment_ids': [att['id']]},
                                 headers={'Authorization': f'Bearer {self.legacy_tok}'})
    self.assertEqual(st, 200, sent)
    mid, cid = sent['message']['id'], sent['message']['conversation_id']
    calls = [('get_message_location', {'message_id': mid}), ('read_conversation', {'conversation_id': cid}),
             ('read_attachment', {'attachment_id': att['id']})]
    for enabled in (False, True, False):
      self.assertEqual(self._grant(enabled)[0], 200)
      for name, args in calls:
        if enabled:
          response = self._ok(name, args)
          if name == 'read_conversation':
            self.assertTrue(response['read_only'])
          self.assertEqual(response['conversation_id'], cid)
        else:
          self._denied(name, args)
    self.assertEqual({r['tool']: r['reads'] for r in self.app.db.all(
      'SELECT * FROM mcp_read_all_audit WHERE principal_id=? AND conversation_id=?',
      (self.seat['id'], cid))}, {name: 1 for name, _ in calls})

  def test_dm_rechecks_opt_in_and_current_credential_before_auditing(self):
    self._appoint()
    pid = self.seat['id']
    args = {'conversation_id': self.hdm_cid}
    self._denied('read_conversation', args)
    self.assertEqual(self._grant(True)[0], 200)
    original = self.app.conversation_messages

    def change_after_projection(*a, **kw):
      result = original(*a, **kw)
      with self.app.db.tx() as c:
        c.execute(change, (pid,))
      return result

    self.app.conversation_messages = change_after_projection
    try:
      change = 'UPDATE principals SET mcp_read_all=0 WHERE id=?'
      self._denied('read_conversation', args)
      self.assertEqual(self._grant(True)[0], 200)
      change = "UPDATE credentials SET status='revoked' WHERE principal_id=?"
      self.assertEqual(self._err('read_conversation', args)['status'], 401)
    finally:
      self.app.conversation_messages = original
    self.assertIsNone(self.app.db.one('SELECT 1 FROM mcp_read_all_audit WHERE principal_id=?', (pid,)))

  def test_demotion_and_revocation_clear_the_flag_on_the_next_call(self):
    self._appoint()
    self.assertEqual(self._grant(True)[0], 200)
    self.assertIn(self.proj_cid, {c['id'] for c in self._ok('list_conversations')['conversations']})
    st, _rh, _ = self._json_req(self.base, 'DELETE', f"/api/v1/senate/senators/{self.seat['id']}",
                                headers={'Origin': PUBLIC_URL}, jar=self.jar)
    self.assertEqual(st, 200)
    self.assertNotIn(self.proj_cid, {c['id'] for c in self._ok('list_conversations')['conversations']})
    self.assertEqual(self.app.db.one('SELECT mcp_read_all FROM principals WHERE id=?', (self.seat['id'],))[0], 0)
    # Re-appointing does not bring it back: the Owner must grant it again.
    self._appoint()
    self.assertNotIn(self.proj_cid, {c['id'] for c in self._ok('list_conversations')['conversations']})
    # Even a stale flag is ignored once the seat stops being a Senator (live check, not the stored value).
    self.assertEqual(self._grant(True)[0], 200)
    self.app.db.conn.execute("UPDATE principals SET role=NULL WHERE id=?", (self.seat['id'],))
    self.assertFalse(self.app.mcp_read_all_effective(self.seat['id']))
    self.app.db.conn.execute("UPDATE principals SET role='senator' WHERE id=?", (self.seat['id'],))
    # Revocation clears it too.
    self.assertEqual(self._owner('POST', f"/api/v1/admin/principals/{self.seat['id']}/revoke")[0], 200)
    self.assertEqual(self.app.db.one('SELECT mcp_read_all FROM principals WHERE id=?', (self.seat['id'],))[0], 0)
    self.assertFalse(self.app.mcp_read_all_effective(self.seat['id']))


if __name__ == '__main__':
  unittest.main()
