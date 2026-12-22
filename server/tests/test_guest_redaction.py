"""Task #275. Synthetic chat data only. Test the same stored values through all three audiences."""
import json
import unittest
from urllib.parse import unquote, urlencode

from test_server import Client, PASSWORD, ServerCase
from lyra_server.guest_redact import GuestRedactor, MASK, mask_credentials
from lyra_server.guest_stream import GuestStream

ACCOUNT = 'opalfixture'
PATH = '/Users/' + ACCOUNT + '/research/private.md'
IP = '.'.join(map(str, (100, 89, 41, 12)))
LOCAL = 'lilacfixture' + '.local'
TOKEN = 'ghp_' + 'sample' * 4
KEY = '-----BEGIN ' + 'PRIVATE KEY-----\ncodecfixture\n-----END PRIVATE KEY-----'
RAW = f'Visible {ACCOUNT} on {LOCAL} at {IP} reads {PATH}'


class MaskTests(unittest.TestCase):
  def test_local_paths_accounts_and_networks(self):
    mask = GuestRedactor()
    for path in [PATH, '/home/' + ACCOUNT + '/dir/file', '/root/dir/file',
                 'C:' + '\\Users\\' + ACCOUNT + '\\Program Files\\memo.md',
                 'D:' + '/notes/folder/file', '\\\\' + 'samplebox\\shares\\note.md',
                 '\\\\' + 'example.test\\share\\report', '"/Users/' + ACCOUNT + '/My Dir/Two Names.txt"']:
      with self.subTest(path=path):
        self.assertEqual(mask.text('see ' + path + ' now').replace('"', ''), 'see <redacted> now')
    for account in ('Opal Fixture', 'Opal Test Fixture'):
      line = account + ' in C:' + '\\Users\\' + account + '\\My Notes Folder\\notes.md'
      self.assertEqual(mask.text(line), MASK + ' in ' + MASK)
    self.assertEqual(mask.text(RAW), 'Visible <redacted> on <redacted> at <redacted> reads <redacted>')
    for first in ((10, 5), (127, 0), (172, 16), (172, 31), (192, 168), (100, 64), (100, 127), (169, 254)):
      address = '.'.join(map(str, (*first, 22, 3)))
      self.assertEqual(mask.text(address + ':987'), MASK + ':987')
    for suffix in ('local', 'lan', 'internal', 'home', 'ts.net'):
      self.assertEqual(mask.text('see host-2.test.' + suffix.upper() + '.'), 'see <redacted>.')
    plain = 'Build the local server and home page. See example.org, 8.8.8.8, 172.32.0.1 or docs/intro.md.'
    self.assertEqual(mask.text(plain), plain)

  def test_write_detector_keeps_prefixes_and_requires_token_shaped_auth(self):
    for prefix in ('sk-', 'ghp_', 'github_pat_', 'xoxb-', 'lyra_agt_', 'AIza', 'AKIA'):
      text = prefix + 'EXAMPLE' * 5 if prefix != 'AKIA' else prefix + 'EXAMPLE1' * 2
      with self.subTest(prefix=prefix):
        self.assertEqual(mask_credentials('before ' + text + ' after'), 'before ' + MASK + ' after')
    for text in ('Bearer authentication', 'Bearer ' + 'a' * 21, 'Bearer ' + '2' * 21,
                 'Authorization: Token ' + 'a' * 18 + '1'):
      self.assertEqual(mask_credentials(text), text)
    self.assertEqual(mask_credentials('authorization: bearer ' + 'a' * 19 + '1'), MASK)
    self.assertEqual(mask_credentials(KEY + '\nnext'), MASK + '\nnext')
    self.assertEqual(mask_credentials(KEY.partition('codecfixture')[0] + 'partial'), MASK)

  def test_legacy_secret_defense_and_no_mutation(self):
    original = {'body': TOKEN, 'thread': [{'latest_body': KEY}], 'count': 4}
    safe = GuestRedactor().project(original)
    self.assertEqual(safe, {'body': MASK, 'thread': [{'latest_body': MASK}], 'count': 4})
    self.assertEqual(original['body'], TOKEN)
    self.assertEqual(original['thread'][0]['latest_body'], KEY)


class GuestRedactionTests(ServerCase):
  serial = 0

  def setUp(self):
    type(self).serial += 1
    tag = str(self.serial)
    self.app.throttle.clear('guest-code-ip:127.0.0.1')
    self.app.throttle.clear('guest-ip:127.0.0.1')
    self.o = self.owner()
    self.a = self.agent(self.o, 'maskworker' + tag)
    self.proj = self.api(self.o, 'POST', 'projects', {
      'name': 'Visible ' + tag + ' ' + LOCAL, 'description': RAW, 'member_ids': [self.a.pid]})['project']
    self.pid = self.proj['id']
    self.task = self.api(self.o, 'POST', f'projects/{self.pid}/tasks', {
      'title': 'Visible ' + IP, 'description': RAW, 'assignee_ids': [self.a.pid],
      'status': 'blocked', 'blocked_reason': RAW})['task']
    self.tid, self.cid = self.task['id'], self.task['conversation_id']
    self.path = f'conversations/{self.cid}/messages'
    code = self.api(self.o, 'POST', 'admin/guests/invites', {'label': 'Reader', 'project_ids': [self.pid]})['code']
    self.g = Client(self.base)
    user = self.api(self.g, 'POST', 'auth/guest/signup', {'code': code, 'username': 'maskreader' + tag,
                                                         'password': PASSWORD})['user']
    self.guest = dict(self.app.db.one('SELECT * FROM principals WHERE id=?', (user['principal_id'],)))

  def get(self, path, viewer=None):
    return self.api(viewer or self.g, 'GET', path)

  def post(self, text=RAW, actor=None):
    return self.api(actor or self.o, 'POST', self.path, {'body': text})['message']

  def safe(self, data, *, marker=True):
    encoded = json.dumps(data)
    if marker:
      self.assertIn(MASK, encoded)
    for value in (ACCOUNT, LOCAL, IP, 'private.md', TOKEN, 'codecfixture'):
      self.assertNotIn(value, encoded)

  def test_same_row_replies_pins_favorites_and_guest_write_echo(self):
    msg = self.post(actor=self.a)
    mid = msg['id']
    self.api(self.o, 'POST', f'messages/{mid}/reply', {'body': RAW})
    self.api(self.o, 'PUT', f'conversations/{self.cid}/pins/{mid}', {})
    page = self.get(self.path)
    self.safe(page)
    self.safe(page['messages'][1]['reply_to']['excerpt'])
    self.safe(page['pins'][0]['message']['excerpt'])
    self.safe(self.get(f'conversations/{self.cid}/pins'))
    self.safe(self.api(self.g, 'POST', 'favorites', {'item_type': 'message', 'item_id': mid}))
    self.safe(self.get('favorites'))
    echo = self.post(actor=self.g)
    self.safe(echo)
    self.assertEqual(self.app.db.one('SELECT body FROM messages WHERE id=?', (echo['id'],))[0], RAW)
    for viewer in (self.o, self.a):
      raw = self.get(self.path, viewer)
      self.assertEqual(raw['messages'][0]['body'], RAW)
      self.assertEqual(raw['messages'][1]['reply_to']['excerpt'], RAW)
      self.assertEqual(raw['pins'][0]['message']['excerpt'], RAW)
    self.assertEqual(self.app.db.one('SELECT body FROM messages WHERE id=?', (mid,))[0], RAW)

  def test_comments_question_cards_and_nested_answer(self):
    mid = self.post()['id']
    made = self.api(self.g, 'POST', f'messages/{mid}/comments', {'quote_text': RAW, 'body': RAW})
    self.safe(made)
    thread = made['thread']['id']
    self.safe(self.api(self.g, 'POST', f'comments/{thread}/messages', {'body': RAW}))
    self.safe(self.get(f'comments/{thread}'))
    self.safe(self.get(self.path)['messages'][0]['comment_threads'])
    self.assertEqual(self.get(f'comments/{thread}', self.o)['thread']['quote_text'], RAW)
    spec = {'title': 'Check ' + LOCAL, 'can_answer': 'all', 'questions': [{'label': 'Ready?'}]}
    card = self.post('~~~lyra-questions\n' + json.dumps(spec) + '\n~~~', self.a)
    self.safe(self.get('questions/open')['questions'][0]['title'])
    text = '**Answers: Check ' + LOCAL + '**\n- **Ready?** ' + RAW
    self.api(self.o, 'POST', f"messages/{card['id']}/reply", {'body': text})
    page = self.get(self.path)
    self.safe(page)
    self.safe(next(m for m in page['messages'] if m['id'] == card['id'])['question_replies'])

  def test_card_strings_are_masked_before_the_question_preview_is_clipped(self):
    label = 'x' * 153 + ' ' + LOCAL
    card = json.dumps({'title': label, 'can_answer': 'all', 'questions': [{'label': 'Ready?'}]})
    body = '~~~lyra-questions\n' + card.replace('.local', r'\u002elocal') + '\n~~~'
    self.post(body, self.a)
    self.assertNotIn('lilac', self.get('questions/open')['questions'][0]['title'])
    projected = self.get(self.path)['messages'][0]['body']
    self.assertIn(MASK, json.loads(projected.splitlines()[1])['title'])
    self.assertNotIn('lilac', projected)
    self.assertEqual(self.get(self.path, self.o)['messages'][0]['body'], body)
    singular_card = json.dumps({'title': 's' * 153 + ' ' + LOCAL, 'can_answer': 'all', 'questions': [{'label': 'Ready?'}]})
    singular_body = '~~~lyra-question\n' + singular_card.replace('.local', r'\u002elocal') + '\n~~~'
    self.post(singular_body, self.a)
    self.assertTrue(all('lilac' not in q['title'] for q in self.get('questions/open')['questions']))
    s_projected = self.get(self.path)['messages'][-1]['body']
    self.assertIn(MASK, json.loads(s_projected.splitlines()[1])['title'])
    self.assertNotIn('lilac', s_projected)
    self.assertEqual(self.get(self.path, self.o)['messages'][-1]['body'], singular_body)

  def test_workspace_history_timeline_and_cache(self):
    self.post()
    self.api(self.o, 'POST', f'tasks/{self.tid}/history', {'summary': RAW, 'detail': RAW})
    for path in ('conversations', f'conversations/{self.cid}', 'projects', f'projects/{self.pid}',
                 'board', 'board?compact=1', 'bootstrap', 'bootstrap?compact=1',
                 f'tasks/{self.tid}/history', f'tasks/{self.tid}/timeline'):
      with self.subTest(path=path):
        self.safe(self.get(path))
    self.safe(self.app.guest_conversations(self.guest))
    self.safe(self.app.guest_board(self.guest))
    self.safe(self.app.guest_projects_view(self.guest))
    self.safe(self.app.guest_task_history(self.guest, self.tid))
    self.safe(self.app.guest_task_timeline(self.guest, self.tid))
    for viewer in (self.o, self.a):
      self.assertEqual(self.get(f'tasks/{self.tid}/history', viewer)['history'][-1]['detail'], RAW)
      self.assertEqual(self.get(f'tasks/{self.tid}/timeline', viewer)['entries'][-1]['summary'], RAW)
    self.safe(self.get(f'tasks/{self.tid}/timeline'))

  def test_search_filters_before_snippets_pagination_and_id_navigation(self):
    older = self.post('older opalfixture visible')['id']
    newer = self.post('newer opalfixture visible')['id']
    hidden = self.post()['id']

    def search(q, **args):
      return self.get('messages/search?' + urlencode({'q': q, **args}))

    for q in ('private.md', 'opalfixture/research', IP, 'lilacfixture', 'research', '89.41'):
      for scope in ({}, {'conversation_id': self.cid}):
        data = search(q, **scope)
        self.assertEqual((data['results'], data['next_before']), ([], None))
    self.assertEqual(search(LOCAL), search('never-mentioned-here'))
    first = search(ACCOUNT, limit=1)
    self.assertEqual(([r['id'] for r in first['results']], first['next_before']), ([newer], newer))
    self.assertEqual(search(ACCOUNT, before=newer)['results'][0]['id'], older)
    for q in ('Visible', '#' + str(hidden)):
      hit = search(q)['results'][0]
      self.assertEqual(hit['id'], hidden)
      self.safe(hit)
    owner = self.get('messages/search?q=private.md', self.o)
    self.assertEqual(owner['results'][0]['id'], hidden)
    self.assertIn(PATH, owner['results'][0]['snippet'])

  def test_dynamic_hosts_checkin_flag_and_safe_words(self):
    body = 'OrchidBench orchidbench.example.org TopazBox QuartzDesk. Keep sun server build and internal prose.'
    self.post(body)
    self.assertEqual(self.get(self.path)['messages'][0]['body'], body)
    self.assertEqual(self.checkin(self.a, host='OrchidBench.example.org')['features']['guest_read_redaction'], 1)
    self.api(self.o, 'POST', 'servers', {'slug': 'sun', 'name': 'server', 'host_ref': 'TopazBox',
                                         'address': 'https://QuartzDesk.example.org:443'})
    self.api(self.o, 'POST', 'servers', {'slug': 'build', 'name': 'Build'})
    self.assertEqual(self.get(self.path)['messages'][0]['body'],
                     (MASK + ' ') * 3 + MASK + '. Keep sun server build and internal prose.')
    self.assertEqual(self.get('messages/search?q=orchidbench'), self.get('messages/search?q=nohits'))
    self.assertEqual(self.get(self.path, self.a)['messages'][0]['body'], body)

  def test_terms_are_literal_permission_checked_and_live(self):
    self.post('Visible Project+A and ProjectAA')
    route = 'guest-redaction'
    data = {'terms': ['Project+A', 'red']}
    for who in (self.a, self.g):
      self.api(who, 'GET', route, expected=403)
      self.api(who, 'PUT', route, data, expected=403)
    for bad in ({}, {'terms': [TOKEN]}, {'terms': [' ']}, {'terms': ['x']*65}):
      self.api(self.o, 'PUT', route, bad, expected=422)
    self.assertEqual(self.api(self.o, 'PUT', route, data), data)
    self.addCleanup(self.api, self.o, 'PUT', route, {'terms': []})
    self.assertEqual(self.get(self.path)['messages'][0]['body'], 'Visible <redacted> and ProjectAA')
    self.assertEqual(self.get('messages/search?q=project%2Ba')['results'], [])
    result = self.get('messages/search?q=visible')['results'][0]
    self.assertEqual(result['snippet'], 'Visible <redacted> and ProjectAA')
    with self.app.db.tx() as c:
      c.execute("UPDATE principals SET role='consul' WHERE id=?", (self.a.pid,))
    self.assertEqual(self.get(route, self.a), data)
    self.api(self.a, 'PUT', route, {'terms': []})
    self.assertEqual(self.get(self.path)['messages'][0]['body'], 'Visible Project+A and ProjectAA')

  def test_preview_cutoffs_and_exact_id_search_use_the_whole_row(self):
    host = 'tealhidden' + '.internal'
    for limit in (120, 160, 180):
      mid = self.post('a' * (limit - 6) + ' ' + host)['id']
      self.assertNotIn('teal', json.dumps(self.get('conversations')))
      self.assertNotIn('teal', json.dumps(self.get('messages/search?q=%23' + str(mid))))
      star = self.api(self.g, 'POST', 'favorites', {'item_type': 'message', 'item_id': mid})
      self.assertNotIn('teal', json.dumps(star))
      self.api(self.o, 'POST', f'messages/{mid}/reply', {'body': 'Okay'})
      self.assertNotIn('teal', json.dumps(self.get(self.path)))

  def test_attachment_download_masks_filename_only_for_guest(self):
    self.checkin(self.a, capabilities={'files': True})
    name = IP + '.txt'
    data = b'ordinary text'
    status, result = self.o.call('POST', '/api/v1/attachments', data, {'X-Filename': name, 'Content-Type': 'text/plain'})
    self.assertEqual(status, 200, result)
    file = result['attachment']
    self.api(self.o, 'POST', self.path, {'body': 'See file', 'attachment_ids': [file['id']]})
    self.assertEqual(self.get(self.path)['messages'][0]['attachments'][0]['filename'], MASK + '.txt')
    for viewer, expected in ((self.g, MASK + '.txt'), (self.o, name), (self.a, name)):
      self.assertEqual(viewer.call('GET', file['url']), (200, data))
      disposition = unquote(viewer.last_headers['Content-Disposition'])
      self.assertEqual(disposition, "attachment; filename*=UTF-8''" + expected)

  def test_guest_error_redacts_message_and_preserves_code(self):
    self.api(self.o, 'PUT', 'guest-redaction', {'terms': ['empty']})
    self.addCleanup(self.api, self.o, 'PUT', 'guest-redaction', {'terms': []})
    for viewer, expected in ((self.g, MASK), (self.o, 'empty')):
      error = self.api(viewer, 'POST', self.path, {'body': ''}, expected=422)
      self.assertEqual(error['error'], 'empty_body')
      self.assertEqual(error['message'], 'message body is ' + expected)

  def test_bearer_prose_survives_chat_tasks_presence_and_progress(self):
    prose = 'We switched to Bearer authentication last week.'
    for who in (self.o, self.a):
      self.assertEqual(self.post(prose, who)['body'], prose)
    task = self.api(self.o, 'POST', f'projects/{self.pid}/tasks',
                    {'title': prose, 'assignee_ids': [self.a.pid]})['task']
    self.assertEqual(task['title'], prose)
    self.assertEqual(self.app.db.one('SELECT title FROM tasks WHERE id=?', (task['id'],))[0], prose)
    self.assertEqual(self.post('Authorization: implementation notes')['body'], 'Authorization: implementation notes')
    mid = self.post('@' + self.a.handle + ' update')['id']
    status = {'busy': True, 'gate': 'Fixing Bearer authentication', 'activity': {'state': 'busy', 'summary': prose}}
    self.checkin(self.a, status=status)
    row = self.app.db.one('SELECT online,status FROM presence WHERE principal_id=?', (self.a.pid,))
    self.assertTrue(row['online'])
    self.assertEqual(json.loads(row['status'])['gate'], status['gate'])
    self.assertEqual(self.app.db.one('SELECT activity_summary FROM owner_work_detail WHERE principal_id=?',
                                    (self.a.pid,))[0], prose)
    self.api(self.a, 'PUT', f'messages/{mid}/progress', {'phase': 'working', 'summary': prose})
    self.assertEqual(self.app.db.one('SELECT summary FROM delivery_progress WHERE message_id=?', (mid,))[0], prose)

  def test_live_updates_mask_credentials_before_clipping_storage_and_events(self):
    mid = self.post('@' + self.a.handle + ' update')['id']
    cursor = self.app.events.latest_id()
    auth = 'Bearer ' + 'sample42' * 4
    self.checkin(self.a, status={'busy': True, 'gate': TOKEN, 'activity': {'state': 'busy'}},
                 owner_activity={'summary': 'Started ' + auth, 'bullets': [{'text': KEY, 'state': 'active'}]})
    row = self.app.db.one('SELECT online,status FROM presence WHERE principal_id=?', (self.a.pid,))
    self.assertTrue(row['online'])
    self.assertEqual(json.loads(row['status'])['gate'], MASK)
    bullet = {'text': 'Check ' + auth, 'summary': TOKEN, 'full_text': KEY, 'state': 'active'}
    update = {'phase': 'working', 'summary': 'x' * 232 + ' ' + TOKEN, 'bullets': [bullet],
              'owner_progress': {'summary': KEY, 'bullets': [bullet]}}
    response = self.api(self.a, 'PUT', f'messages/{mid}/progress', update)
    delivery = dict(self.app.db.one('SELECT summary, bullets FROM delivery_progress WHERE message_id=?', (mid,)))
    detail = dict(self.app.db.one('SELECT * FROM owner_work_detail WHERE principal_id=?', (self.a.pid,)))
    self.assertEqual(delivery['summary'], ('x' * 232 + ' ' + MASK)[:240])
    self.assertEqual(json.loads(delivery['bullets'])[0], {'text': 'Check ' + MASK, 'summary': MASK,
                                                        'full_text': MASK, 'state': 'active'})
    self.assertEqual(detail['activity_summary'], 'Started ' + MASK)
    self.assertEqual(json.loads(detail['activity_bullets'])[0]['text'], MASK)
    self.assertEqual(detail['owner_progress_summary'], MASK)
    self.assertEqual(json.loads(detail['owner_progress_bullets'])[0]['text'], 'Check ' + MASK)
    events = self.app.events.since(cursor)
    self.assertIn('message_progress', [event['type'] for event in events])
    payload = json.dumps([response, delivery, detail, events])
    for part in ('sample42', 'ghp_', 'codecfixture', 'PRIVATE KEY'):
      self.assertNotIn(part, payload)

  def test_secrets_never_written_and_old_rows_are_masked(self):
    mid = self.post('Ordinary parent')['id']
    for value in (TOKEN, KEY, 'Bearer ' + 'sample42' * 4, 'Authorization: Token ' + '9abc' * 5,
                  'Authorization: ' + 'a' * 19 + '1', 'Bearer ' + 'eyJabc.eyJdef.fake',
                  '~~~lyra-questions\n{"title":"' + TOKEN.replace('_', '\\u005f') + '"}\n~~~',
                  '~~~lyra-question\n{"title":"' + TOKEN.replace('_', '\\u005f') + '"}\n~~~'):
      for who in (self.o, self.a, self.g):
        self.api(who, 'POST', self.path, {'body': value}, expected=422)
      self.api(self.o, 'POST', f'messages/{mid}/comments', {'quote_text': value, 'body': 'Look'}, expected=422)
      self.api(self.o, 'POST', f'tasks/{self.tid}/history', {'summary': value}, expected=422)
      error = self.api(self.o, 'POST', f'projects/{self.pid}/tasks',
                       {'title': value, 'assignee_ids': [self.a.pid]}, expected=422)
      self.assertEqual(error['error'], 'credential_rejected')
    self.assertEqual(self.app.db.one('SELECT count(*) FROM messages WHERE conversation_id=?', (self.cid,))[0], 1)
    with self.app.db.tx() as c:
      c.execute('UPDATE messages SET body=? WHERE id=?', (TOKEN + '\n' + KEY, mid))
    self.safe(self.get(self.path))
    self.assertEqual(self.get('messages/search?q=codecfixture')['results'], [])

  def test_live_progress_and_stream_send_only_guest_invalidations(self):
    cookie = next(c.value for c in self.g.jar if c.name == 'lyra_session')
    stream = GuestStream(self.app, self.guest, cookie, True)
    with self.app.db.lock:
      stream.prime(self.app.events.session_seq)
    cursor = self.app.events.latest_id()
    mid = self.post('@' + self.a.handle + ' ' + RAW)['id']
    claim = self.claim(self.a)
    self.api(self.a, 'POST', f"deliveries/{claim['lease_id']}/delivered")
    self.checkin(self.a, status={'busy': True, 'activity': {'state': 'busy', 'turn_started_at': self.clock()}})
    self.api(self.a, 'PUT', f'messages/{mid}/progress', {'phase': 'working', 'summary': RAW})
    self.assertEqual(self.app.db.one('SELECT summary FROM delivery_progress WHERE message_id=?', (mid,))[0], RAW)
    for viewer in (self.o, self.a):
      self.assertEqual(self.get(self.path, viewer)['messages'][0]['progress']['summary'], RAW)
    self.assertNotIn('progress', self.get(self.path)['messages'][0])
    self.safe(self.get('board?slice=activity'), marker=False)
    event = {'id': cursor, 'type': 'favorite', 'payload': {'principal_id': self.guest['id'], 'item_id': mid,
                                                         'item_type': 'message', 'action': 'add', 'excerpt': RAW}}
    self.assertNotIn('excerpt', self.app.guest_event_updates(self.guest, event)[0][1])
    self.safe(stream.process([event], self.app.events.session_seq)[1], marker=False)
    batch = self.app.events.since(cursor)
    for event in batch:
      self.safe(self.app.guest_event_updates(self.guest, event), marker=False)
    active, frames = stream.process(batch, self.app.events.session_seq)
    self.assertTrue(active)
    self.assertIn('message', [kind for _, kind, _ in frames])
    self.assertNotIn('message_progress', [kind for _, kind, _ in frames])
    self.safe(frames, marker=False)
    with self.g.opener.open(self.base + f'/api/v1/events?last={cursor}&resume=2', timeout=5) as response:
      lines = []
      for _ in range(100):
        lines.append(response.readline().decode())
        if lines[-1] == 'event: replay_end\n':
          break
    self.assertIn('event: replay_end\n', lines)
    self.assertIn('event: message\n', lines)
    self.safe(''.join(lines), marker=False)
