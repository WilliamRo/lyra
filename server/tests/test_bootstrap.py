import gzip
import hashlib
import json
import sqlite3
import struct
import sys
import tempfile
import types
import unittest
import zlib
from pathlib import Path
from unittest import mock

TESTS_DIR = Path(__file__).resolve().parent
ROOT = TESTS_DIR.parent
for _p in (str(ROOT), str(TESTS_DIR)):
  if _p not in sys.path:
    sys.path.insert(0, _p)

from lyra_server import attachments, backup  # noqa: E402
from test_server import Client, PASSWORD, ServerCase  # noqa: E402


def png_bytes(w=16, h=12):
  def chunk(kind, data):
    return struct.pack('>I', len(data)) + kind + data + struct.pack('>I', zlib.crc32(kind + data) & 0xffffffff)
  raw = b''.join(b'\x00' + bytes([0x20, 0x40, 0x80]) * w for _ in range(h))
  return (b'\x89PNG\r\n\x1a\n'
          + chunk(b'IHDR', struct.pack('>IIBBBBB', w, h, 8, 2, 0, 0, 0))
          + chunk(b'IDAT', zlib.compress(raw))
          + chunk(b'IEND', b''))


class BootstrapSnapshotTests(ServerCase):
  def test_conditional_reads_keep_legacy_shape_and_expire_presence_without_an_event(self):
    owner = self.owner()
    agent = self.agent(owner, 'snapshot-clock')
    for endpoint in ('board', 'board?compact=1', 'conversations', 'conversations?compact=1', 'people', 'projects'):
      with self.subTest(endpoint=endpoint):
        path = '/api/v1/' + endpoint
        status, body = owner.call('GET', path)
        self.assertEqual(status, 200, body)
        tag = owner.last_headers['ETag']
        self.assertTrue(tag.startswith('W/"'), tag)
        self.assertEqual(owner.last_headers['Cache-Control'], 'private, no-cache')
        self.assertIn('Cookie', owner.last_headers['Vary'])
        self.clock.advance(0.7)
        result = owner.call('GET', path, headers={'If-None-Match': '"unrelated", ' + tag[2:]})
        self.assertEqual(result, (304, {}))
        self.assertEqual(owner.last_headers['ETag'], tag)

    path = '/api/v1/board?compact=1'
    status, old = owner.call('GET', path)
    self.assertEqual(status, 200, old)
    tag = owner.last_headers['ETag']
    self.assertTrue(next(a for a in old['agents'] if a['id'] == agent.pid)['presence']['online'])
    self.clock.advance(self.settings.checkin_ttl_sec + 1)
    status, current = owner.call('GET', path, headers={'If-None-Match': tag})
    self.assertEqual(status, 200, current)
    self.assertEqual(old['last_event_id'], current['last_event_id'])
    self.assertFalse(next(a for a in current['agents'] if a['id'] == agent.pid)['presence']['online'])
    self.assertEqual(Client(self.base).call('GET', path, headers={'If-None-Match': tag})[0], 401)

  def test_364_chat_bootstrap_budget_and_compact_references(self):
    owner = self.owner()
    agents = [self.agent(owner, f'snapshot-roster-{i}', checkin=False) for i in range(16)]
    catalog = {'source': 'snapshot-test', 'hot_switch': True, 'models': [
      {'id': f'model-{i}', 'label': f'Model iteration {i}', 'description': f'Model {i} for the editor',
       'efforts': ['low', 'high'], 'default_effort': 'high'} for i in range(12)]}
    for i, agent in enumerate(agents):
      self.api(agent, 'POST', 'checkin', {
        'host': 'snapshot-test', 'provider': 'test', 'instance_id': f'instance-{i}',
        'online': True, 'model_catalog': {**catalog, 'updated_at': self.clock() + i},
      })
    ids = [a.pid for a in agents]
    project_ids = [
      self.api(owner, 'POST', 'projects', {'name': f'Fixture Project {i + 1}', 'member_ids': ids,
                                          'pm_principal_id': ids[i]})['project']['id']
      for i in range(14)]
    owner_id = self.app.owner_principal()['id']

    def content(i, label, blocks):
      return ' '.join(hashlib.sha256(f'{label}-{i}-{j}'.encode()).hexdigest() for j in range(blocks))

    with self.app.db.tx() as db:
      for i in range(350):
        pid = project_ids[i % len(project_ids)]
        title = f'Fixture task {i + 1}: build, review, and verify'
        tid = db.execute('INSERT INTO tasks(project_id,title,description,status,priority,leader_principal_id,'
                         'created_at,updated_at) VALUES(?,?,?,?,?,?,?,?)',
                         (pid, title, content(i, 'description', 18), 'open', i % 4,
                          ids[i % len(ids)], self.clock(), self.clock())).lastrowid
        db.executemany('INSERT INTO task_assignees VALUES(?,?,?)', [(tid, a, self.clock()) for a in ids[:8]])
        db.execute('INSERT INTO task_history(task_id,kind,summary,detail,actor_principal_id,created_at) VALUES(?,?,?,?,?,?)',
                   (tid, 'note', 'Implementation ready for independent review',
                    content(i, 'work', 16), owner_id, self.clock()))
        cid = self.app._ensure_group_conversation(db, 'task', f'task:{tid}', pid, tid, ids, self.clock())
        db.execute("INSERT INTO messages(conversation_id,sender_id,recipient_id,body,mode,priority,state,created_at) "
                   "VALUES(?,?,?,?,'queue',0,'delivered',?)",
                   (cid, ids[i % len(ids)], owner_id, f'Update on task {i+1}. ' + content(i, 'message', 2), self.clock() + i))
      db.executemany(
        "INSERT INTO messages(conversation_id,sender_id,recipient_id,body,mode,priority,state,created_at) "
        "VALUES(?,?,?,?,'queue',0,'delivered',?)",
        [(cid, ids[i % len(ids)], owner_id, f'Review note {i+1}. ' + content(i, 'active', 5), self.clock() + 350 + i)
         for i in range(34)])
    response = self.api(owner, 'GET', f'bootstrap?conv_id={cid}&compact=1')
    self.assertEqual(owner.last_headers['Cache-Control'], 'no-store')
    self.assertEqual(len(response['conversations']), 364)
    size = len(gzip.compress(json.dumps(response, ensure_ascii=False).encode('utf-8'), mtime=0))
    self.assertLessEqual(size, 70_000, f'{size:,} bytes gzip')
    self.assertEqual(len(response['model_catalogs']), 1)
    agent_rows = [a for a in response['board']['agents'] if a['id'] in ids]
    self.assertEqual(len({a['presence']['model_catalog_id'] for a in agent_rows}), 1)
    self.assertEqual(len({a['presence']['model_catalog_updated_at'] for a in agent_rows}), len(ids))
    self.assertNotIn('last_event_id', response['board'])
    self.assertNotIn('last_event_id', response['active_messages'])
    self.assertEqual(response['active_messages']['conversation_id'], cid)
    self.assertEqual(len(response['active_messages']['messages']), 25)
    self.assertTrue(response['active_messages']['has_more_before'])
    self.assertEqual(response['last_event_id'], self.app.events.latest_id())
    conv = next(c for c in response['conversations'] if c['id'] == cid)
    self.assertNotIn('members', conv)
    self.assertEqual(set(conv['member_ids']), {*ids, owner_id})
    self.assertTrue(all(str(p) in response['principals'] for p in conv['member_ids']))
    self.assertLessEqual(len(conv['last']['excerpt']), 120)
    project = next(p for p in response['board']['projects'] if p['id'] == pid)
    task = next(t for t in project['tasks'] if t['id'] == tid)
    self.assertNotIn('description', task)
    self.assertNotIn('current_work', task)
    self.assertNotIn('assignees', task)
    detail = self.api(owner, 'GET', f'projects/{pid}')['project']
    self.assertTrue(next(t for t in detail['tasks'] if t['id'] == tid)['description'])

  def test_compact_board_and_bootstrap_principals_match_for_owner_and_guest(self):
    owner = self.owner()
    worker = self.agent(owner, 'parity-worker')
    proj = self.api(owner, 'POST', 'projects', {
      'name': 'Parity Project', 'member_ids': [worker.pid], 'pm_principal_id': worker.pid,
    })['project']
    task = self.api(owner, 'POST', f"projects/{proj['id']}/tasks", {
      'title': 'Parity Task', 'assignee_ids': [worker.pid],
    })['task']
    invite = self.api(owner, 'POST', 'admin/guests/invites', {
      'label': 'Parity Guest', 'project_ids': [proj['id']], 'task_ids': [task['id']],
    })
    guest = Client(self.base)
    signup = self.api(guest, 'POST', 'auth/guest/signup', {
      'code': invite['code'], 'username': 'parity-guest', 'password': PASSWORD,
    })
    guest_pid = signup['user']['principal_id']
    # Start a human DM so bootstrap conversations also serialize owner <-> guest members.
    self.api(owner, 'POST', 'messages', {'to': guest_pid, 'body': 'Hello parity guest'})

    for label, cli in (('owner', owner), ('guest', guest)):
      with self.subTest(viewer=label):
        boot = self.api(cli, 'GET', 'bootstrap?compact=1')
        board = self.api(cli, 'GET', 'board?compact=1')
        self.assertGreaterEqual(len(board['principals']), 3)
        for pid, entry in board['principals'].items():
          self.assertIn(pid, boot['principals'])
          self.assertEqual(boot['principals'][pid], entry)
          self.assertEqual(list(boot['principals'][pid].keys()), list(entry.keys()))
          if label == 'guest':
            self.assertNotIn('status', entry)
            self.assertNotIn('role', entry)

  def test_archive_paging_14_day_cutoff_pins_unread_favorites_and_single_conv_fetch(self):
    owner = self.owner()
    owner_id = self.app.owner_principal()['id']
    a_live = self.agent(owner, 'arch-live')
    a_live2 = self.agent(owner, 'arch-live2')
    a_rev = self.agent(owner, 'arch-rev')

    proj_a = self.api(owner, 'POST', 'projects', {
      'name': 'Archive Project A', 'member_ids': [a_live.pid, a_live2.pid], 'pm_principal_id': a_live.pid,
    })['project']
    proj_b = self.api(owner, 'POST', 'projects', {
      'name': 'Private Project B', 'member_ids': [a_live.pid], 'pm_principal_id': a_live.pid,
    })['project']

    def make_task(pid, title):
      return self.api(owner, 'POST', f'projects/{pid}/tasks', {
        'title': title, 'assignee_ids': [a_live.pid],
      })['task']

    t_open_old = make_task(proj_a['id'], 'Old Open Task')
    t_done_old = make_task(proj_a['id'], 'Old Done Task')
    t_done_pinned = make_task(proj_a['id'], 'Old Done Pinned Task')
    t_done_unread = make_task(proj_a['id'], 'Old Done Unread Task')
    t_done_fav = make_task(proj_a['id'], 'Old Done Fav Task')
    t_done_recent = make_task(proj_a['id'], 'Recent Done Task')
    t_priv_old = make_task(proj_b['id'], 'Old Private Done Task')

    # Pin one old done task conv, favorite another old done task.
    self.api(owner, 'POST', f"conversations/{t_done_pinned['conversation_id']}/pin", {})
    self.api(owner, 'POST', 'favorites', {'item_type': 'task', 'item_id': t_done_fav['id']})

    # Seed messages in every conversation, plus two agent_agent DMs and two owner_agent DMs.
    old_ts = self.clock()
    m_done_old = self.api(owner, 'POST', f"conversations/{t_done_old['conversation_id']}/messages",
                          {'body': 'Old done task msg'})['message']['id']
    self.api(owner, 'POST', f"conversations/{t_done_old['conversation_id']}/read",
             {'last_read_message_id': m_done_old})
    self.api(a_live, 'POST', f"conversations/{t_done_unread['conversation_id']}/messages",
             {'body': 'Unread msg on old done task'})
    m_priv_old = self.api(owner, 'POST', f"conversations/{t_priv_old['conversation_id']}/messages",
                          {'body': 'Private old msg'})['message']['id']
    self.api(owner, 'POST', f"conversations/{t_priv_old['conversation_id']}/read",
             {'last_read_message_id': m_priv_old})

    dm_live_cid = self.api(owner, 'POST', 'messages', {'to': a_live.pid, 'body': 'Old live DM'})['message']['conversation_id']
    dm_rev_cid = self.api(owner, 'POST', 'messages', {'to': a_rev.pid, 'body': 'Old revoked DM'})['message']['conversation_id']
    aa_old_cid = self.api(a_live, 'POST', 'messages', {'to': a_live2.pid, 'body': 'Old team DM'})['message']['conversation_id']

    # Mark done tasks as done and revoke a_rev.
    for t in (t_done_old, t_done_pinned, t_done_unread, t_done_fav, t_done_recent, t_priv_old):
      self.api(owner, 'PATCH', f"tasks/{t['id']}", {'status': 'done'})
    self.api(owner, 'POST', f'admin/principals/{a_rev.pid}/revoke', {})

    # Invite a guest to Project A only (NOT Project B).
    inv = self.api(owner, 'POST', 'admin/guests/invites', {
      'label': 'Archive Guest', 'project_ids': [proj_a['id']],
    })
    guest = Client(self.base)
    g_signup = self.api(guest, 'POST', 'auth/guest/signup', {
      'code': inv['code'], 'username': 'arch-guest', 'password': PASSWORD,
    })
    guest_pid = g_signup['user']['principal_id']
    # Guest reads t_done_old so it is read for guest too.
    self.api(guest, 'POST', f"conversations/{t_done_old['conversation_id']}/read",
             {'last_read_message_id': m_done_old})
    # Owner <-> guest human DM (to test agent 403 on single-conv fetch).
    hdm_cid = self.api(owner, 'POST', 'messages', {'to': guest_pid, 'body': 'Hi guest'})['message']['conversation_id']

    # Backdate old conversations/messages by 15 days (avoiding 12h session idle expiry), then create recent chats.
    old_ts = self.clock() - 15 * 86400
    self.api(owner, 'POST', f"conversations/{t_done_recent['conversation_id']}/messages",
             {'body': 'Recent post on done task'})
    a_live3 = self.agent(owner, 'arch-live3')
    aa_recent_cid = self.api(a_live, 'POST', 'messages', {'to': a_live3.pid, 'body': 'Recent team DM'})['message']['conversation_id']
    with self.app.db.tx() as db:
      for cid in (t_done_old['conversation_id'], t_priv_old['conversation_id'], dm_rev_cid, aa_old_cid, dm_live_cid):
        db.execute('UPDATE conversations SET created_at=? WHERE id=?', (old_ts, cid))
        db.execute('UPDATE messages SET created_at=? WHERE conversation_id=?', (old_ts, cid))
      # Ensure owner has read all messages except t_done_unread.
      for cid in (t_done_old['conversation_id'], t_priv_old['conversation_id'], dm_rev_cid, aa_old_cid, dm_live_cid):
        last_id = db.execute('SELECT COALESCE(MAX(id), 0) FROM messages WHERE conversation_id=?', (cid,)).fetchone()[0]
        db.execute(
          'INSERT OR REPLACE INTO conversation_reads(principal_id, conversation_id, last_read_message_id, updated_at) '
          'VALUES (?, ?, ?, ?)',
          (owner_id, cid, last_id, old_ts),
        )

    # 1. Owner bootstrap keeps active, pinned, unread, favorited, admitted DM, and last 14 days; archives older done/revoked/team.
    boot = self.api(owner, 'GET', 'bootstrap?compact=1')
    boot_ids = {c['id'] for c in boot['conversations']}
    for kept in (
      proj_a['conversation_id'], t_open_old['conversation_id'], t_done_pinned['conversation_id'],
      t_done_unread['conversation_id'], t_done_fav['conversation_id'], t_done_recent['conversation_id'],
      dm_live_cid, aa_recent_cid, hdm_cid,
    ):
      self.assertIn(kept, boot_ids, f'expected conversation {kept} kept in boot')
    for archived in (t_done_old['conversation_id'], t_priv_old['conversation_id'], dm_rev_cid, aa_old_cid):
      self.assertNotIn(archived, boot_ids, f'expected conversation {archived} archived out of boot')
    meta = boot['conversations_archive']
    self.assertEqual(meta['recent_days'], 14)
    self.assertEqual(meta['archived_count'], 4)
    self.assertEqual(meta['by_group'], {'dm': 1, 'group': 2, 'team': 1})

    # 2. Requesting conv_id and tab_ids on bootstrap keeps those archived convs AND loads active_messages.
    boot_deep = self.api(owner, 'GET', f"bootstrap?compact=1&conv_id={t_done_old['conversation_id']}&tab_ids={aa_old_cid}")
    deep_ids = {c['id'] for c in boot_deep['conversations']}
    self.assertIn(t_done_old['conversation_id'], deep_ids)
    self.assertIn(aa_old_cid, deep_ids)
    self.assertEqual(boot_deep['active_messages']['conversation_id'], t_done_old['conversation_id'])
    self.assertEqual(len(boot_deep['active_messages']['messages']), 1)

    # 3. Group-scoped archived fetch returns exact group slice with principals.
    arch_team = self.api(owner, 'GET', 'conversations?compact=1&scope=archived&group=team')
    self.assertEqual([c['id'] for c in arch_team['conversations']], [aa_old_cid])
    self.assertTrue(all(str(pid) in arch_team['principals'] for pid in arch_team['conversations'][0]['member_ids']))
    arch_group = self.api(owner, 'GET', 'conversations?compact=1&scope=archived&group=group')
    self.assertEqual({c['id'] for c in arch_group['conversations']}, {t_done_old['conversation_id'], t_priv_old['conversation_id']})
    arch_dm = self.api(owner, 'GET', 'conversations?compact=1&scope=archived&group=dm')
    self.assertEqual([c['id'] for c in arch_dm['conversations']], [dm_rev_cid])
    # Legacy default GET /conversations still returns ALL conversations.
    all_convs = self.api(owner, 'GET', 'conversations')
    self.assertEqual(len(all_convs['conversations']), meta['total'])

    # 4. Single-conversation fetch GET /api/v1/conversations/<id> (owner + ETag 304 + 404 + guest scope + agent human_dm 403).
    st, one = owner.call('GET', f"/api/v1/conversations/{t_done_old['conversation_id']}?compact=1")
    self.assertEqual(st, 200, one)
    self.assertEqual(one['conversation']['id'], t_done_old['conversation_id'])
    self.assertTrue(all(str(pid) in one['principals'] for pid in one['conversation']['member_ids']))
    tag = owner.last_headers['ETag']
    self.assertEqual(owner.call('GET', f"/api/v1/conversations/{t_done_old['conversation_id']}?compact=1",
                                headers={'If-None-Match': tag}), (304, {}))
    self.assertEqual(owner.call('GET', '/api/v1/conversations/99999999')[0], 404)
    self.assertEqual(a_live.call('GET', f'/api/v1/conversations/{hdm_cid}')[0], 403)

    # 5. Guest scope parity on bootstrap archive paging, archived group fetch, and single-conv fetch.
    g_boot = self.api(guest, 'GET', 'bootstrap?compact=1')
    self.assertEqual(guest.last_headers['Cache-Control'], 'no-store')
    g_boot_ids = {c['id'] for c in g_boot['conversations']}
    self.assertNotIn(t_done_old['conversation_id'], g_boot_ids)
    self.assertNotIn(t_priv_old['conversation_id'], g_boot_ids)
    self.assertNotIn(aa_old_cid, g_boot_ids)
    self.assertGreaterEqual(g_boot['conversations_archive']['by_group']['group'], 1)
    self.assertEqual(g_boot['conversations_archive']['by_group']['team'], 0)
    self.assertEqual(self.api(guest, 'GET', 'conversations?compact=1&scope=archived&group=team')['conversations'], [])
    g_st, g_one = guest.call('GET', f"/api/v1/conversations/{t_done_old['conversation_id']}?compact=1")
    self.assertEqual(g_st, 200, g_one)
    self.assertEqual(guest.last_headers['Cache-Control'], 'no-store')
    self.assertFalse(g_one['conversation']['pinned'])
    for p in g_one['principals'].values():
      self.assertNotIn('status', p)
      self.assertNotIn('role', p)
    self.assertEqual(guest.call('GET', f"/api/v1/conversations/{t_priv_old['conversation_id']}")[0], 403)
    self.assertEqual(guest.call('GET', f'/api/v1/conversations/{aa_old_cid}')[0], 403)

  def test_attachment_thumbnails_auth_fallback_webp_cache_backup_exclusion_and_cleanup(self):
    owner = self.owner()
    agent = self.agent(owner, 'thumb-agent', checkin=False)
    self.api(agent, 'POST', 'checkin', {
      'host': 'thumb-host', 'provider': 'test', 'instance_id': 'thumb-1',
      'online': True, 'capabilities': {'images': True, 'files': True},
    })
    proj = self.api(owner, 'POST', 'projects', {'name': 'Thumb Project', 'member_ids': [agent.pid]})['project']
    inv = self.api(owner, 'POST', 'admin/guests/invites', {'label': 'Thumb Guest', 'project_ids': [proj['id']]})
    guest = Client(self.base)
    self.api(guest, 'POST', 'auth/guest/signup', {'code': inv['code'], 'username': 'thumb-guest', 'password': PASSWORD})

    raw_png = png_bytes(16, 12)
    shared_att = owner.call('POST', '/api/v1/attachments', body=raw_png,
                            headers={'Content-Type': 'image/png', 'X-Filename': 'photo.png'})[1]['attachment']
    self.api(owner, 'POST', f"conversations/{proj['conversation_id']}/messages",
             {'body': 'shared pic', 'attachment_ids': [shared_att['id']]})

    priv_att = owner.call('POST', '/api/v1/attachments', body=raw_png,
                          headers={'Content-Type': 'image/png', 'X-Filename': 'secret.png'})[1]['attachment']
    self.api(owner, 'POST', 'messages', {'to': agent.pid, 'body': 'private pic', 'attachment_ids': [priv_att['id']]})

    txt_att = owner.call('POST', '/api/v1/attachments', body=b'hello text file\n',
                         headers={'Content-Type': 'text/plain', 'X-Filename': 'notes.txt'})[1]['attachment']
    self.api(owner, 'POST', 'messages', {'to': agent.pid, 'body': 'notes', 'attachment_ids': [txt_att['id']]})

    # 1. Exact auth/scope parity on ?thumb=1 (401 unauth, 403 guest unshared, 404 unknown, 200 guest shared no-store).
    self.assertEqual(Client(self.base).call('GET', f"/api/v1/attachments/{shared_att['id']}?thumb=1")[0], 401)
    self.assertEqual(guest.call('GET', f"/api/v1/attachments/{priv_att['id']}?thumb=1")[0], 403)
    self.assertEqual(owner.call('GET', '/api/v1/attachments/99999999?thumb=1')[0], 404)

    # 2. Fail-soft fallback when Pillow is absent: serves original PNG cleanly with proper cache headers.
    with mock.patch.dict(sys.modules, {'PIL': None}):
      st, body = guest.call('GET', f"/api/v1/attachments/{shared_att['id']}?thumb=1&passive=1")
      self.assertEqual(st, 200)
      self.assertEqual(body, raw_png)
      self.assertEqual(guest.last_headers['Content-Type'], 'image/png')
      self.assertEqual(guest.last_headers['Cache-Control'], 'private, no-store')
      st_o, body_o = owner.call('GET', f"/api/v1/attachments/{shared_att['id']}?thumb=1")
      self.assertEqual(st_o, 200)
      self.assertEqual(body_o, raw_png)
      self.assertEqual(owner.last_headers['Cache-Control'], 'private, max-age=86400')

    # Non-image .txt ignores ?thumb=1 and serves original text/plain attachment.
    st_t, body_t = owner.call('GET', f"/api/v1/attachments/{txt_att['id']}?thumb=1")
    self.assertEqual(st_t, 200)
    self.assertEqual(body_t, b'hello text file\n')
    self.assertIn('text/plain', owner.last_headers['Content-Type'])
    self.assertTrue(owner.last_headers['Content-Disposition'].startswith('attachment;'))

    # 3. Verify _render_webp_thumbnail behavior with a stubbed Pillow (EXIF transpose + strip, frame 0, pixel cap, fit/no-upscale).
    calls = []
    fake_webp = b'RIFF\x18\x00\x00\x00WEBPVP8 \x0c\x00\x00\x00thumb-bytes!'

    class _FakeImg:
      def __init__(self, w, h, mode='RGB', animated=False):
        self.width, self.height, self.mode = w, h, mode
        self.is_animated = animated
        self.n_frames = 3 if animated else 1
        self.info = {'exif': b'secret-exif'}
      def __enter__(self): return self
      def __exit__(self, *a): return False
      def seek(self, n): calls.append(('seek', n))
      def convert(self, mode):
        calls.append(('convert', mode))
        return _FakeImg(self.width, self.height, mode)
      def thumbnail(self, size, resampling):
        calls.append(('thumbnail', size))
      def save(self, buf, **kwargs):
        calls.append(('save', kwargs))
        buf.write(fake_webp)

    fake_pil = types.ModuleType('PIL')
    fake_image = types.ModuleType('PIL.Image')
    fake_ops = types.ModuleType('PIL.ImageOps')
    fake_image.MAX_IMAGE_PIXELS = 89_478_485
    fake_image.LANCZOS = 1
    next_img = [_FakeImg(1600, 800, 'RGB', animated=True)]
    fake_image.open = lambda _bio: next_img[0]
    def _exif_transpose(im):
      calls.append(('exif_transpose',))
      return im
    def _fit(im, size, method=None):
      calls.append(('fit', size))
      return _FakeImg(size[0], size[1], im.mode)
    fake_ops.exif_transpose = _exif_transpose
    fake_ops.fit = _fit
    fake_pil.Image = fake_image
    fake_pil.ImageOps = fake_ops

    with mock.patch.dict(sys.modules, {'PIL': fake_pil, 'PIL.Image': fake_image, 'PIL.ImageOps': fake_ops}):
      out = attachments._render_webp_thumbnail(raw_png)
      self.assertEqual(out, fake_webp)
      self.assertIn(('seek', 0), calls)
      self.assertIn(('exif_transpose',), calls)
      self.assertIn(('fit', (240, 144)), calls)
      save_kwargs = next(c[1] for c in calls if c[0] == 'save')
      self.assertEqual(save_kwargs['format'], 'WEBP')
      self.assertNotIn('exif', save_kwargs)
      self.assertEqual(fake_image.MAX_IMAGE_PIXELS, attachments.THUMB_MAX_PIXELS)

      # Decompression bomb exceeds pixel cap -> returns None (clean fallback).
      calls.clear()
      next_img[0] = _FakeImg(10_000, 10_000)
      self.assertIsNone(attachments._render_webp_thumbnail(raw_png))
      self.assertEqual(calls, [])

      # Small 96x96 image is NOT upscaled.
      calls.clear()
      next_img[0] = _FakeImg(96, 96)
      self.assertEqual(attachments._render_webp_thumbnail(raw_png), fake_webp)
      self.assertFalse(any(c[0] in ('fit', 'thumbnail') for c in calls))

    # 4. Content-hash cache hit/miss, backup exclusion, deleted-original 410, and orphan thumb cleanup.
    render_calls = [0]
    def _stub_render(_raw):
      render_calls[0] += 1
      return fake_webp

    with mock.patch.object(attachments, '_render_webp_thumbnail', side_effect=_stub_render):
      st1, b1 = owner.call('GET', f"/api/v1/attachments/{shared_att['id']}?thumb=1")
      self.assertEqual((st1, b1), (200, fake_webp))
      self.assertEqual(owner.last_headers['Content-Type'], 'image/webp')
      self.assertIn('photo.webp', owner.last_headers['Content-Disposition'])
      self.assertEqual(render_calls[0], 1)

      # Second request hits disk cache under <data_dir>/thumbs/<sha256>_240x144.webp without re-rendering.
      cache_file = self.settings.thumbs_path / f"{shared_att['sha256']}_240x144.webp"
      self.assertTrue(cache_file.is_file())
      st2, b2 = guest.call('GET', f"/api/v1/attachments/{shared_att['id']}?thumb=1&passive=1")
      self.assertEqual((st2, b2), (200, fake_webp))
      self.assertEqual(guest.last_headers['Cache-Control'], 'private, no-store')
      self.assertEqual(render_calls[0], 1)

      # Backup MUST exclude thumbs/ (only packs original attachments + avatars).
      with tempfile.TemporaryDirectory() as btmp:
        bk_file = Path(btmp) / 'snap.sqlite'
        backup.backup(self.settings.db_path, out=bk_file)
        conn = sqlite3.connect(str(bk_file))
        try:
          tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
          self.assertNotIn('backup_thumb_bytes', tables)
          packed = dict(conn.execute('SELECT id, content FROM backup_image_bytes'))
          self.assertEqual(packed[shared_att['id']], raw_png)
        finally:
          conn.close()

      # Storage view reports thumbs; orphan upload + thumb gets swept while live thumb stays.
      orphan_raw = png_bytes(10, 10)
      orphan_att = owner.call('POST', '/api/v1/attachments', body=orphan_raw,
                              headers={'Content-Type': 'image/png', 'X-Filename': 'orphan.png'})[1]['attachment']
      self.assertEqual(owner.call('GET', f"/api/v1/attachments/{orphan_att['id']}?thumb=1")[0], 200)
      orphan_thumb = self.settings.thumbs_path / f"{orphan_att['sha256']}_240x144.webp"
      self.assertTrue(orphan_thumb.is_file())
      sv = self.app.storage_view()
      self.assertGreaterEqual(sv['thumbs_count'], 2)
      self.assertGreaterEqual(sv['thumbs_bytes'], len(fake_webp) * 2)
      self.clock.advance(self.settings.orphan_attachment_ttl_sec + 10)
      cleaned = self.app.cleanup_storage('sweep_orphans')
      self.assertGreaterEqual(cleaned['cleaned']['orphans_removed'], 1)
      self.assertGreaterEqual(cleaned['cleaned']['thumbs_removed'], 1)
      self.assertFalse(orphan_thumb.exists())
      self.assertTrue(cache_file.is_file())

      # Deleting original attachment returns 410 even when cached thumb exists.
      rel = self.app.db.one('SELECT storage_relpath FROM attachments WHERE id=?', (priv_att['id'],))[0]
      (self.settings.attachments_path / rel).unlink()
      self.assertEqual(owner.call('GET', f"/api/v1/attachments/{priv_att['id']}?thumb=1")[0], 410)


class Phase2BArchiveBudgetTests(ServerCase):
  def test_realistic_364_chat_prod_shape_bootstrap_before_after_archive_paging(self):
    owner = self.owner()
    owner_id = self.app.owner_principal()['id']
    agents = [self.agent(owner, f'prod-agent-{i}', checkin=False) for i in range(30)]
    ids = [a.pid for a in agents]
    # 5 active projects, 187 tasks (12 active/recent + 175 done >14d), 142 agent_agent (6 recent + 136 >14d),
    # 30 owner_agent (18 admitted + 12 revoked >14d) => 364 total chats matching #11238 live shape.
    project_ids = [
      self.api(owner, 'POST', 'projects', {'name': f'Prod Project {i + 1}', 'member_ids': ids[:18],
                                           'pm_principal_id': ids[i]})['project']['id']
      for i in range(5)]
    recent_ts = self.clock()
    old_ts = recent_ts - 20 * 86400

    def content(i, label, blocks):
      return ' '.join(hashlib.sha256(f'{label}-{i}-{j}'.encode()).hexdigest() for j in range(blocks))

    with self.app.db.tx() as db:
      # Revoke 12 older agents.
      for a in agents[18:]:
        db.execute("UPDATE principals SET status='revoked', revoked_at=? WHERE id=?", (old_ts, a.pid))
      def ensure_dm(u, v, kind, ts):
        lo, hi = (u, v) if u < v else (v, u)
        key = f'{kind}:{lo}:{hi}'
        cid = db.execute('INSERT INTO conversations(kind, dm_pair_key, created_at) VALUES (?, ?, ?)',
                         (kind, key, ts)).lastrowid
        db.executemany('INSERT INTO conversation_members VALUES (?, ?)', [(cid, u), (cid, v)])
        return cid

      # 30 owner_agent DMs.
      for i, a in enumerate(agents):
        ts = recent_ts if i < 18 else old_ts
        cid = ensure_dm(owner_id, a.pid, 'owner_agent', ts)
        mid = db.execute("INSERT INTO messages(conversation_id,sender_id,recipient_id,body,mode,priority,state,created_at) "
                         "VALUES(?,?,?,?,'queue',0,'delivered',?)",
                         (cid, a.pid, owner_id, f'DM {i} ' + content(i, 'dm', 2), ts)).lastrowid
        db.execute(
          'INSERT OR REPLACE INTO conversation_reads(principal_id, conversation_id, last_read_message_id, updated_at) '
          'VALUES (?, ?, ?, ?)', (owner_id, cid, mid, ts))
      # 142 agent_agent DMs (6 recent, 136 older than 14 days).
      pairs = [(ids[i], ids[j]) for i in range(len(ids)) for j in range(i + 1, len(ids))][:142]
      for idx, (u, v) in enumerate(pairs):
        ts = recent_ts if idx < 6 else old_ts
        cid = ensure_dm(u, v, 'agent_agent', ts)
        mid = db.execute("INSERT INTO messages(conversation_id,sender_id,recipient_id,body,mode,priority,state,created_at) "
                         "VALUES(?,?,?,?,'queue',0,'delivered',?)",
                         (cid, u, v, f'Team {idx} ' + content(idx, 'aa', 2), ts)).lastrowid
        db.execute(
          'INSERT OR REPLACE INTO conversation_reads(principal_id, conversation_id, last_read_message_id, updated_at) '
          'VALUES (?, ?, ?, ?)', (owner_id, cid, mid, ts))
      # 187 tasks (12 open/recent, 175 done >14 days old).
      for i in range(187):
        pid = project_ids[i % len(project_ids)]
        status = 'in_progress' if i < 12 else 'done'
        ts = recent_ts if i < 12 else old_ts
        tid = db.execute('INSERT INTO tasks(project_id,title,description,status,priority,leader_principal_id,'
                         'created_at,updated_at) VALUES(?,?,?,?,?,?,?,?)',
                         (pid, f'Prod task {i + 1}', content(i, 'desc', 6), status, i % 4,
                          ids[i % 18], ts, ts)).lastrowid
        db.executemany('INSERT INTO task_assignees VALUES(?,?,?)', [(tid, a, ts) for a in ids[:6]])
        cid = self.app._ensure_group_conversation(db, 'task', f'task:{tid}', pid, tid, ids[:8], ts)
        mid = db.execute("INSERT INTO messages(conversation_id,sender_id,recipient_id,body,mode,priority,state,created_at) "
                         "VALUES(?,?,?,?,'queue',0,'delivered',?)",
                         (cid, ids[i % 18], owner_id, f'Task update {i + 1} ' + content(i, 'tm', 2), ts)).lastrowid
        db.execute(
          'INSERT OR REPLACE INTO conversation_reads(principal_id, conversation_id, last_read_message_id, updated_at) '
          'VALUES (?, ?, ?, ?)', (owner_id, cid, mid, ts))

    before = self.api(owner, 'GET', 'bootstrap?compact=1&include_archived=1')
    after = self.api(owner, 'GET', 'bootstrap?compact=1')
    before_raw = json.dumps(before, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    after_raw = json.dumps(after, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    before_gz = len(gzip.compress(before_raw, compresslevel=6, mtime=0))
    after_gz = len(gzip.compress(after_raw, compresslevel=6, mtime=0))
    self.assertEqual(len(before['conversations']), 364)
    self.assertEqual(len(after['conversations']), 41)  # 5 projects + 12 open tasks + 18 admitted DMs + 6 recent team DMs
    self.assertEqual(after['conversations_archive']['archived_count'], 323)
    self.assertLess(len(after_raw), len(before_raw) * 0.55)
    self.assertLess(after_gz, before_gz)
    self.assertLessEqual(after_gz, 70_000)


if __name__ == '__main__':
  unittest.main()
