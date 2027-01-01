"""Task #414 comment scope, delivery and reversible schema tests."""
import json
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path

import test_comments as fixtures
from lyra_server.db import Database
from test_server import ServerCase


class FloatingComments(ServerCase):
  _setup_group = fixtures.CommentsTests._setup_group
  _enroll_guest = fixtures.CommentsTests._enroll_guest
  admin_guests = fixtures.CommentsTests.admin_guests
  auth_guest = fixtures.CommentsTests.auth_guest

  def senator(self, owner, name):
    seat = self.agent(owner, name)
    with self.app.db.tx() as c:
      c.execute("UPDATE principals SET role='senator' WHERE id=?", (seat.pid,))
    return seat

  def candidates(self, actor, cid):
    st, rows = actor.call('GET', f'/api/v1/conversations/{cid}/comment-mention-candidates')
    self.assertEqual(st, 200, rows)
    return {r['handle']: r['relation'] for r in rows}

  def test_owner_dm_thread_only_and_lifetime(self):
    owner = self.owner()
    peer, obs = self.agent(owner, 'peer414'), self.senator(owner, 'observer414')
    m = self.api(owner, 'POST', 'messages', {'to': peer.pid, 'body': 'mark first mark'})['message']
    cid, mid = m['conversation_id'], m['id']
    roster = self.candidates(owner, cid)
    self.assertEqual(roster[peer.handle], 'member')
    self.assertEqual(roster[obs.handle], 'observer')
    url = f'messages/{mid}/comments'
    data = dict(quote_text='mark', body='please check @observer414', quote_prefix='first ',
                quote_suffix='', quote_occurrence=1, highlight_color='lilac')
    for bad in [dict(quote_prefix='x'*33), dict(quote_suffix=False), dict(quote_occurrence=True),
                dict(quote_occurrence=-1), dict(highlight_color='purple')]:
      self.assertEqual(owner.call('POST', '/api/v1/' + url, {**data, **bad})[0], 422)
    result = self.api(owner, 'POST', url, data)
    t = result['thread']
    tid = t['id']
    self.assertEqual((t['highlight_color'], t['quote_occurrence']), ('lilac', 1))
    self.assertEqual(len(t['parent_body_sha']), 64)
    self.assertEqual([d['recipient_id'] for d in result['message']['deliveries']], [obs.pid])
    claim = self.api(obs, 'POST', 'deliveries/claim?wait=0', {})
    self.assertEqual(claim['message']['comment_thread']['parent_excerpt'], m['body'])
    self.api(obs, 'POST', f"deliveries/{claim['lease_id']}/delivered", {})
    self.api(obs, 'POST', f'comments/{tid}/messages', {'body': 'ok'})
    self.assertEqual(obs.call('POST', f'/api/v1/conversations/{cid}/messages', {'body': 'no'})[0], 403)
    self.assertEqual(obs.call('POST', '/api/v1/' + url, data)[0], 403)
    self.assertEqual(peer.call('PATCH', f'/api/v1/comment-threads/{tid}', {'highlight_color': 'sky'})[0], 403)
    self.assertEqual(self.api(owner, 'PATCH', f'comment-threads/{tid}',
                              {'highlight_color': 'rose'})['thread']['highlight_color'], 'rose')
    other = self.api(owner, 'POST', url, {'quote_text': 'first', 'body': 'plain'})['thread']['id']
    self.assertEqual(obs.call('POST', f'/api/v1/comments/{other}/messages', {'body': 'no'})[0], 403)
    for role in (None, 'consul'):
      with self.app.db.tx() as c:
        c.execute('UPDATE principals SET role=? WHERE id=?', (role, obs.pid))
      st = obs.call('POST', f'/api/v1/comments/{tid}/messages', {'body': 'check'})[0]
      self.assertEqual(st, 200 if role else 403)
    for dismissed in [True, False]:
      self.api(owner, 'PATCH', f'comments/{tid}', {'dismissed': dismissed})
      self.assertEqual(obs.call('POST', f'/api/v1/comments/{tid}/messages', {'body': 'no'})[0], 403)

  def test_guest_scope_and_group_observer(self):
    owner = self.owner()
    project, task, pm, lead, worker = self._setup_group(owner, 'x414')
    obs = self.senator(owner, 'seen414')
    cid = project['conversation_id']
    guest = self._enroll_guest(owner, 'guest414', project_ids=[project['id']])
    self.assertNotIn(obs.handle, self.candidates(guest, cid))
    self.assertEqual(self.candidates(pm, cid)[obs.handle], 'observer')
    self.assertEqual(self.candidates(lead, task['conversation_id'])[obs.handle], 'observer')
    parent = self.api(pm, 'POST', f'conversations/{cid}/messages', {'body': 'Project text'})['message']
    url = f"messages/{parent['id']}/comments"
    result = self.api(guest, 'POST', url, {'quote_text': 'text', 'body': '@seen414 @unknown414 note'})
    tid = result['thread']['id']
    self.assertIsNone(self.app.db.one('SELECT 1 FROM message_deliveries WHERE message_id=?', (result['message']['id'],)))
    self.assertNotIn('parent_body_sha', result['thread'])
    self.api(guest, 'PATCH', f'comment-threads/{tid}', {'highlight_color': 'peach'})
    t = self.api(pm, 'POST', url, {'quote_text': 'text', 'body': '@seen414 check'})['thread']
    self.assertEqual(guest.call('PATCH', f"/api/v1/comment-threads/{t['id']}", {'highlight_color': 'mint'})[0], 403)
    self.api(obs, 'POST', f"comments/{t['id']}/messages", {'body': 'review'})
    dm = self.api(owner, 'POST', 'messages', {'to': guest.handle, 'body': 'hello'})['message']
    self.assertFalse(self.candidates(owner, dm['conversation_id']))
    self.assertFalse(self.candidates(guest, dm['conversation_id']))
    self.assertEqual(obs.call('GET', f"/api/v1/conversations/{dm['conversation_id']}/comment-mention-candidates")[0], 403)
    aa = self.api(pm, 'POST', 'messages', {'to': worker.handle, 'body': 'hello'})['message']['conversation_id']
    self.assertEqual(self.candidates(pm, aa), {worker.handle: 'member'})
    self.assertFalse(self.candidates(owner, aa))
    with self.app.db.tx() as c:
      c.execute("UPDATE projects SET status='archived' WHERE id=?", (project['id'],))
    self.assertEqual(obs.call('POST', f"/api/v1/comments/{t['id']}/messages", {'body': 'no'})[0], 403)

  def test_human_dm_read_all_does_not_create_comment_participants(self):
    owner = self.owner()
    guest = self._enroll_guest(owner, 'reader414')
    observer = self.senator(owner, 'watch414')
    dm = self.api(owner, 'POST', 'messages', {'to': guest.handle, 'body': 'discussion'})['message']
    cid = dm['conversation_id']
    self.assertFalse(self.candidates(owner, cid))
    self.assertFalse(self.candidates(guest, cid))
    post = self.api(owner, 'POST', f"messages/{dm['id']}/comments",
                    {'quote_text': 'discussion', 'body': '@watch414 comment'})
    tid = post['thread']['id']
    self.api(guest, 'POST', f'comments/{tid}/messages', {'body': 'reply @watch414'})
    self.assertIsNone(self.app.db.one('SELECT 1 FROM comment_thread_participants WHERE thread_id=?', (tid,)))
    self.assertIsNone(self.app.db.one(
      'SELECT 1 FROM message_deliveries d JOIN messages m ON m.id=d.message_id WHERE m.comment_thread_id=?', (tid,)))
    seen = self.api(observer, 'GET', f'comments/{tid}')
    self.assertEqual(len(seen['messages']), 2)
    self.api(observer, 'POST', f'comments/{tid}/messages', {'body': 'read only'}, expected=403)

  def test_parent_excerpt_masks_whole_value_before_word_boundary_and_omits_quiet_action(self):
    owner = self.owner()
    project, _, pm, member, _ = self._setup_group(owner, 'excerpt414')
    cid = project['conversation_id']
    guest = self._enroll_guest(owner, 'excerptreader414', project_ids=[project['id']])
    with self.app.db.tx() as c:
      c.execute("INSERT OR REPLACE INTO meta(key,value) VALUES('guest_redaction_terms',?)",
                (json.dumps(['orchid-private-sample']),))
    prefix = 'sample ' * 21
    parent = self.api(pm, 'POST', f'conversations/{cid}/messages',
                      {'body': prefix + 'orchid-private-sample boundary'})['message']
    post = self.api(owner, 'POST', f"messages/{parent['id']}/comments", {'quote_text': 'sample', 'body': 'note'})

    def excerpt(reader, message):
      viewer = self.app.db.one('SELECT * FROM principals WHERE id=?', (reader.pid,))
      return self.app.message_view(message['id'], viewer=viewer)['comment_thread']['parent_excerpt']

    self.assertEqual(excerpt(member, post['message']), prefix.rstrip())
    self.assertEqual(excerpt(guest, post['message']), prefix + '<redacted>')
    widget = self.api(pm, 'POST', f'conversations/{cid}/widgets',
                      dict(mode='live', public={}, quiet_actions=True, title='Test',
                           summary='Ready', html='<b>Test</b>'), 201)['message']
    act = self.api(member, 'POST', f"messages/{widget['id']}/widget/actions",
                   dict(action='vote', expected_rev=1, client_action_id='test-q414', payload={'choice': 'A'}), 202)
    mid = act['action']['action_message_id']
    note = self.api(pm, 'POST', f'messages/{mid}/comments', {'quote_text': 'vote', 'body': 'noted'})['message']
    self.assertIsNotNone(excerpt(pm, note))
    self.assertIsNotNone(excerpt(member, note))
    self.assertIsNone(excerpt(guest, note))

  def test_roundtrip(self):
    owner = self.owner()
    peer, obs = self.agent(owner, 'round414'), self.senator(owner, 'audit414')
    parent = self.api(owner, 'POST', 'messages', {'to': peer.pid, 'body': 'hello'})['message']
    thread = self.api(owner, 'POST', f"messages/{parent['id']}/comments", {
      'body': '@audit414 hi', 'quote_text': 'hello', 'highlight_color': 'sky'})['thread']
    with tempfile.TemporaryDirectory() as directory:
      path = Path(directory) / 'copy.sqlite'
      dest = sqlite3.connect(path)
      with self.app.db.lock:
        self.app.db.conn.backup(dest)
      dest.close()
      export = path.with_suffix('.json')
      for step in ('downgrade_v79.py', 'downgrade_v78.py', 'downgrade_v77.py', 'downgrade_v76.py', 'downgrade_v75.py', 'downgrade_v74.py', 'downgrade_v73.py', 'downgrade_v72.py', 'downgrade_v71.py', 'downgrade_v70.py', 'downgrade_v69.py', 'downgrade_v68.py', 'downgrade_v67.py', 'downgrade_v66.py', 'downgrade_v65.py', 'downgrade_v64.py', 'downgrade_v63.py', 'downgrade_v62.py'):
        subprocess.run([sys.executable, str(Path(__file__).resolve().parents[2] / 'scripts' / step), str(path), '--yes'], check=True)
      command = [sys.executable, str(Path(__file__).resolve().parents[2] / 'scripts/downgrade_v61.py'), str(path)]
      self.assertNotEqual(subprocess.run(command + ['--yes'], capture_output=True).returncode, 0)
      subprocess.run(command + ['--yes', '--force', '--export', str(export)], check=True)
      snapshot = json.loads(export.read_text('utf-8'))
      self.assertEqual(snapshot['comment_thread_participants'][-1]['principal_id'], obs.pid)
      self.assertEqual(snapshot['comment_threads'][-1]['highlight_color'], 'sky')
      db = Database(path)
      try:
        self.assertEqual(db.one('PRAGMA temp_store')[0], 2)
        self.assertEqual(db.one('PRAGMA user_version')[0], 80)
        self.assertEqual(tuple(db.one('SELECT quote_text, highlight_color, quote_occurrence FROM comment_threads WHERE id=?',
                                      (thread['id'],))), ('hello', 'amber', None))
        self.assertIsNone(db.one('PRAGMA foreign_key_check'))
      finally:
        db.close()
