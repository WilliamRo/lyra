"""Task #253: attachments over MCP, the lyra.mention.received wake-up, burst coalescing, the attempt log and schema v35."""
import base64
import json
import sqlite3
import sys
import unittest
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent
ROOT = TESTS_DIR.parent
for _p in (str(ROOT), str(TESTS_DIR)):
  if _p not in sys.path:
    sys.path.insert(0, _p)

import test_mcp as _tm  # noqa: E402
from test_mcp_events import (EVENT, MENTION, SECRET, SECRET2, URL, McpEventsBase, egress, sign)  # noqa: E402
from lyra_server.db import SCHEMA_VERSION, Database  # noqa: E402

PUBLIC_URL = _tm.PUBLIC_URL
PNG = base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==')
PATCH_TEXT = '--- a/x\n+++ b/x\n@@ -1 +1 @@\n-old\n+new é\n'
BUNDLE = b'# v2 git bundle\n' + b'\x00' * 40


class Task253Base(McpEventsBase):
  _call_tool = _tm.McpPhase1Tests._call_tool

  def tool(self, name, args=None, tok=None):
    st, _rh, data = self._call_tool(self.base, tok or self.tok, name, args or {})
    self.assertEqual(st, 200, data)
    return data

  def ok(self, name, args=None, tok=None):
    data = self.tool(name, args, tok)
    self.assertNotIn('error', data, data)
    self.assertFalse(data['result']['isError'], data)
    return data['result']

  def refuse(self, name, args=None, tok=None):
    """A tool-level refusal: the structured error body."""
    data = self.tool(name, args, tok)
    self.assertNotIn('error', data, data)
    self.assertTrue(data['result']['isError'], data)
    return data['result']['structuredContent']

  def rpc_error(self, name, args=None, tok=None):
    data = self.tool(name, args, tok)
    self.assertIn('error', data, data)
    return data['error']['code']

  def upload(self, filename, *, data=None, text=None, tok=None, **extra):
    args = {'filename': filename, **extra}
    if data is not None:
      args['data_base64'] = base64.b64encode(data).decode('ascii')
    if text is not None:
      args['text'] = text
    return self.ok('upload_attachment', args, tok)['structuredContent']

  def project_chat(self, *seats):
    cat_tok, cat = self.second_seat() if not hasattr(self, 'cat') else (self.cat_tok, self.cat)
    self.cat_tok, self.cat = cat_tok, cat
    st, proj = self._json_req(self.base, 'POST', '/api/v1/projects', {
      'name': 'Wake Proj', 'pm_principal_id': cat['id'], 'member_ids': [cat['id'], self.seat['id']]},
      headers={'Origin': PUBLIC_URL}, jar=self.jar)[::2]
    self.assertEqual(st, 200, proj)
    return proj['project']['conversation_id']

  def say(self, cid, body):
    return self.app.send(self.owner, conversation_id=cid, body=body)['message']

  def pending_rows(self):
    return [r for r in self.outbox() if r['state'] == 'pending']


# =============================================================================================================
class AttachmentToolTests(Task253Base):
  def test_mcp_seats_advertise_images_and_files(self):
    caps = self.app.presence_view(self.seat['id'])['capabilities']
    self.assertTrue(caps['images'] and caps['files'])
    # So the Owner can attach to a message for the seat, which used to be refused with recipient_no_images.
    img = self.app.upload_attachment(self.owner, PNG, filename='x.png', declared_type='image/png')
    sent = self.app.send(self.owner, self.seat['id'], 'see attached', attachment_ids=[img['id']])['message']
    self.assertEqual([a['id'] for a in sent['attachments']], [img['id']])

  def test_read_attachment_returns_an_image_as_image_content(self):
    img = self.app.upload_attachment(self.owner, PNG, filename='x.png', declared_type='image/png')
    msg = self.app.send(self.owner, self.seat['id'], 'look', attachment_ids=[img['id']])['message']
    read = self.ok('read_attachment', {'attachment_id': img['id']})
    kinds = [b['type'] for b in read['content']]
    self.assertEqual(kinds, ['text', 'image'])
    image = read['content'][1]
    self.assertEqual((image['mimeType'], base64.b64decode(image['data'])), ('image/png', PNG))
    meta = read['structuredContent']
    self.assertEqual((meta['kind'], meta['inline'], meta['mime_type'], meta['size_bytes']), ('image', True, 'image/png', len(PNG)))
    self.assertEqual((meta['conversation_id'], meta['sha256']), (msg['conversation_id'], img['sha256']))
    self.assertNotIn('data', json.dumps(meta))
    # The message the seat reads carries the id it needs.
    got = self.ok('read_conversation', {'conversation_id': msg['conversation_id']})['structuredContent']
    self.assertEqual([a['id'] for m in got['messages'] for a in m['attachments']], [img['id']])

  def test_a_large_image_falls_back_to_a_preview_or_says_so(self):
    img = self.app.upload_attachment(self.owner, PNG, filename='x.png', declared_type='image/png')
    self.app.send(self.owner, self.seat['id'], 'look', attachment_ids=[img['id']])
    self.settings.mcp_inline_attachment_bytes = 10                       # smaller than the picture
    plain = self.ok('read_attachment', {'attachment_id': img['id']})
    self.assertEqual([b['type'] for b in plain['content']], ['text'])    # no Pillow here: nothing to downscale with
    self.assertEqual((plain['structuredContent']['inline'], plain['structuredContent']['kind']), (False, 'image'))
    self.assertIn('cannot be shown', plain['structuredContent']['note'])
    webp = b'RIFF\x08\x00\x00\x00WEBPVP8 '
    original = self.app.read_attachment_thumbnail
    self.app.read_attachment_thumbnail = lambda viewer, aid, include_all=False: (
      self.app.read_attachment(viewer, aid, include_all=include_all, metadata_only=True)[0], webp, True)
    self.settings.mcp_inline_attachment_bytes = 10
    try:
      self.settings.mcp_inline_attachment_bytes = len(webp)
      small = self.ok('read_attachment', {'attachment_id': img['id']})
    finally:
      self.app.read_attachment_thumbnail = original
    self.assertEqual([b['type'] for b in small['content']], ['text', 'image'])
    self.assertEqual((small['content'][1]['mimeType'], base64.b64decode(small['content'][1]['data'])), ('image/webp', webp))
    self.assertTrue(small['structuredContent']['preview'])

  def test_text_files_come_back_bounded_and_binary_files_as_metadata(self):
    txt = self.app.upload_attachment(self.owner, ('line\n' * 100).encode(), filename='n.txt', declared_type='text/plain')
    patch = self.app.upload_attachment(self.owner, PATCH_TEXT.encode(), filename='p.patch', declared_type='text/x-patch')
    bundle = self.app.upload_attachment(self.owner, BUNDLE, filename='b.bundle', declared_type='application/x-git-bundle')
    self.app.send(self.owner, self.seat['id'], 'files', attachment_ids=[txt['id'], patch['id'], bundle['id']])
    clipped = self.ok('read_attachment', {'attachment_id': txt['id'], 'max_bytes': 12})
    meta = clipped['structuredContent']
    self.assertEqual((meta['kind'], meta['truncated'], meta['text']), ('text', True, 'line\nline\nli'))
    self.assertEqual(clipped['content'][1], {'type': 'text', 'text': 'line\nline\nli'})
    self.assertFalse(self.ok('read_attachment', {'attachment_id': txt['id']})['structuredContent']['truncated'])
    whole = self.ok('read_attachment', {'attachment_id': patch['id']})['structuredContent']
    self.assertEqual((whole['text'], whole['truncated']), (PATCH_TEXT, False))
    # A byte limit that falls inside a multi-byte character never yields broken text.
    cut = self.ok('read_attachment', {'attachment_id': patch['id'], 'max_bytes': len(PATCH_TEXT.encode()) - 2})['structuredContent']
    self.assertTrue(cut['truncated'])
    self.assertEqual(cut['text'], PATCH_TEXT[:-2])
    binary = self.ok('read_attachment', {'attachment_id': bundle['id']})
    self.assertEqual([b['type'] for b in binary['content']], ['text'])
    self.assertEqual((binary['structuredContent']['kind'], binary['structuredContent']['sha256']), ('binary', bundle['sha256']))
    self.assertNotIn(base64.b64encode(BUNDLE).decode(), json.dumps(binary))
    self.assertEqual(self.rpc_error('read_attachment', {'attachment_id': txt['id'], 'max_bytes': 0}), -32602)
    self.assertEqual(self.rpc_error('read_attachment', {'attachment_id': txt['id'], 'max_bytes': 10 ** 6}), -32602)

  def test_a_seat_reads_only_attachments_of_chats_it_belongs_to(self):
    cat_tok, cat = self.second_seat()
    img = self.app.upload_attachment(self.owner, PNG, filename='x.png', declared_type='image/png')
    self.app.send(self.owner, cat['id'], 'for cat only', attachment_ids=[img['id']])
    self.assertEqual(self.refuse('read_attachment', {'attachment_id': img['id']})['error'], 'attachment_forbidden')
    self.assertEqual(self.ok('read_attachment', {'attachment_id': img['id']}, cat_tok)['structuredContent']['kind'], 'image')
    self.assertEqual(self.refuse('read_attachment', {'attachment_id': 987654})['error'], 'no_attachment')
    # An upload that is not on any message yet is readable by its uploader only.
    mine = self.upload('mine.png', data=PNG)
    self.assertEqual(self.ok('read_attachment', {'attachment_id': mine['id']})['structuredContent']['id'], mine['id'])
    self.assertEqual(self.refuse('read_attachment', {'attachment_id': mine['id']}, cat_tok)['error'], 'attachment_forbidden')

  def test_a_people_to_people_chat_attachment_is_never_readable_over_mcp(self):
    img = self.app.upload_attachment(self.owner, PNG, filename='x.png', declared_type='image/png')
    with self.app.db.tx() as c:
      cur = c.execute("INSERT INTO conversations(kind, dm_pair_key, created_at) VALUES ('human_dm', 'human:test', ?)", (self.clock.t,))
      hdm = cur.lastrowid
      c.execute('INSERT INTO conversation_members(conversation_id, principal_id) VALUES (?, ?)', (hdm, self.owner['id']))
      c.execute('INSERT INTO conversation_members(conversation_id, principal_id) VALUES (?, ?)', (hdm, self.seat['id']))
      mid = c.execute('INSERT INTO messages(conversation_id, sender_id, recipient_id, body, mode, priority, state, created_at) '
                      "VALUES (?, ?, ?, 'private', 'queue', 0, 'delivered', ?)",
                      (hdm, self.owner['id'], self.owner['id'], self.clock.t)).lastrowid
      c.execute('INSERT INTO message_attachments(message_id, attachment_id, position) VALUES (?, ?, 0)', (mid, img['id']))
    self.assertEqual(self.refuse('read_attachment', {'attachment_id': img['id']})['error'], 'attachment_forbidden')


# =============================================================================================================
class UploadToolTests(Task253Base):
  def test_upload_then_send_an_image_to_the_owner(self):
    att = self.upload('shot.png', data=PNG)
    self.assertEqual((att['mime_type'], att['filename'], att['size_bytes']), ('image/png', 'shot.png', len(PNG)))
    sent = self.ok('send_message', {'to': 'owner', 'body': '', 'attachment_ids': [att['id']]})['structuredContent']
    self.assertEqual([a['id'] for a in sent['message']['attachments']], [att['id']])
    again = self.refuse('send_message', {'to': 'owner', 'body': 'x', 'attachment_ids': [att['id']]})
    self.assertEqual(again['error'], 'attachment_in_use')                         # one message per attachment

  def test_files_by_text_or_base64_and_the_extension_decides_the_type(self):
    t = self.upload('notes.txt', text='hello é')
    p = self.upload('fix.patch', text=PATCH_TEXT)
    b = self.upload('repo.bundle', data=BUNDLE)
    self.assertEqual([x['mime_type'] for x in (t, p, b)], ['text/plain', 'text/x-patch', 'application/x-git-bundle'])
    self.assertEqual(self.ok('read_attachment', {'attachment_id': t['id']})['structuredContent']['text'], 'hello é')
    img = self.upload('odd-name.bin', data=PNG)                                    # not a file type: judged as an image
    self.assertEqual((img['mime_type'], img['filename']), ('image/png', 'odd-name.png'))

  def test_validation_is_the_boards_validation(self):
    def refused(**kw):
      return self.refuse('upload_attachment', kw)
    self.assertEqual(refused(filename='fake.png', data_base64=base64.b64encode(b'not an image').decode())['error'],
                     'unsupported_media_type')                                      # spoofed extension, wrong magic bytes
    self.assertEqual(refused(filename='fake.png', text='<html>')['error'], 'unsupported_media_type')
    self.assertEqual(refused(filename='bad.txt', data_base64=base64.b64encode(b'\xff\xfe\x00').decode())['error'],
                     'unsupported_media_type')                                      # a .txt must be UTF-8
    self.assertEqual(refused(filename='bad.bundle', data_base64=base64.b64encode(b'zip').decode())['error'],
                     'unsupported_media_type')
    self.assertEqual(refused(filename='empty.png', data_base64='')['error'], 'empty_attachment')
    for args in ({'filename': 'x.png'}, {'filename': 'x.png', 'data_base64': 'AA==', 'text': 'x'},
                 {'filename': 'x.png', 'data_base64': '!!!notbase64'}, {'filename': 'x.png', 'data_base64': 'AAA'},
                 {'filename': 'x.png', 'data_base64': 7}, {'filename': 'x.txt', 'text': 7}, {'filename': 9, 'text': 'x'},
                 {'filename': 'x.png', 'text': 'x', 'extra': 1}, {'filename': 'x.txt', 'text': '\ud800'}):
      self.assertEqual(self.rpc_error('upload_attachment', args), -32602, args)

  def test_odd_unicode_in_the_filename_is_made_safe_not_fatal(self):
    att = self.upload('\ud800 report \u00e9.txt', text='x')
    self.assertEqual(att['mime_type'], 'text/plain')
    self.assertTrue(att['filename'].endswith('.txt'))
    att['filename'].encode('utf-8')

  def test_size_limits_hold_before_and_after_decoding(self):
    self.settings.mcp_upload_max_bytes = 2000
    big = PNG + b'\x00' * 2100
    self.assertEqual(self.refuse('upload_attachment', {'filename': 'big.png', 'data_base64': base64.b64encode(big).decode()})['error'],
                     'attachment_too_large')
    self.assertEqual(self.refuse('upload_attachment', {'filename': 'big.png', 'data_base64': 'A' * 6000})['error'],
                     'attachment_too_large')                                        # refused from its length, never decoded
    self.assertEqual(self.refuse('upload_attachment', {'filename': 'big.txt', 'text': 'x' * 2001})['error'],
                     'attachment_too_large')
    self.assertEqual(self.upload('ok.txt', text='x' * 2000)['size_bytes'], 2000)

  def test_a_two_megabyte_upload_fits_the_request_cap(self):
    payload = PNG + b'\x00' * (self.settings.mcp_upload_max_bytes - len(PNG))
    att = self.upload('large.png', data=payload)
    self.assertEqual(att['size_bytes'], self.settings.mcp_upload_max_bytes)
    over = payload + b'\x00'
    self.assertEqual(self.refuse('upload_attachment', {'filename': 'l.png', 'data_base64': base64.b64encode(over).decode()})['error'],
                     'attachment_too_large')

  def test_only_the_uploader_can_send_an_attachment(self):
    cat_tok, _cat = self.second_seat()
    att = self.upload('mine.png', data=PNG)
    refused = self.refuse('send_message', {'to': 'owner', 'body': 'x', 'attachment_ids': [att['id']]}, cat_tok)
    self.assertEqual(refused['error'], 'attachment_forbidden')
    self.assertEqual(self.pending_rows(), [])
    ok = self.ok('send_message', {'to': 'owner', 'body': 'x', 'attachment_ids': [att['id']]})
    self.assertTrue(ok['structuredContent']['message']['id'])

  def test_uploads_are_rate_limited_per_seat(self):
    self.app._mcp_upload_rl = type(self.app._mcp_upload_rl)(3, 600, self.app.now)
    for n in range(3):
      self.upload(f'n{n}.txt', text='x')
    self.assertEqual(self.refuse('upload_attachment', {'filename': 'n9.txt', 'text': 'x'})['error'], 'rate_limited')
    cat_tok, _ = self.second_seat()
    self.assertTrue(self.upload('other.txt', text='x', tok=cat_tok)['id'])

  def test_attachments_go_on_replies_and_comment_threads(self):
    first = self.dm('please answer with a picture')
    att = self.upload('reply.png', data=PNG)
    reply = self.ok('reply_message', {'message_id': first['id'], 'body': 'here', 'attachment_ids': [att['id']]})
    self.assertEqual([a['id'] for a in reply['structuredContent']['message']['attachments']], [att['id']])
    quoted = self.dm('quote me here')
    a2, a3 = self.upload('c1.png', data=PNG), self.upload('c2.txt', text='comment file')
    made = self.ok('create_comment_thread', {'message_id': quoted['id'], 'quote_text': 'quote me', 'body': 'see this',
                                             'attachment_ids': [a2['id']]})['structuredContent']
    tid = made['thread']['id']
    thread = self.ok('get_comment_thread', {'thread_id': tid})['structuredContent']
    self.assertEqual([a['id'] for m in thread['messages'] for a in m['attachments']], [a2['id']])
    self.ok('reply_comment_thread', {'thread_id': tid, 'body': 'and a file', 'attachment_ids': [a3['id']]})
    thread = self.ok('get_comment_thread', {'thread_id': tid})['structuredContent']
    self.assertEqual([a['id'] for m in thread['messages'] for a in m['attachments']], [a2['id'], a3['id']])

  def test_attachment_ids_are_validated(self):
    for bad in ('x', [True], [1.5], ['1']):
      self.assertEqual(self.rpc_error('send_message', {'to': 'owner', 'body': 'x', 'attachment_ids': bad}), -32602, bad)
    for bad in ([0], [1, 1], list(range(1, 12))):
      self.assertEqual(self.refuse('send_message', {'to': 'owner', 'body': 'x', 'attachment_ids': bad})['error'],
                       'bad_attachment_ids', bad)


# =============================================================================================================
class MentionEventTests(Task253Base):
  def setUp(self):
    super().setUp()
    self.dm_sub = self.subscribe()['result']['id']                               # lyra.dm.received for the Owner DM
    self.hook.calls.clear()

  def sub_mention(self, args=None, url='https://mentions.example.test/m1', **kw):
    params = {'name': MENTION, 'arguments': args if args is not None else {}, 'cursor': None,
              'delivery': {'mode': 'webhook', 'url': url, 'secret': kw.pop('secret', SECRET)}}
    return self.call('events/subscribe', params)

  def test_subscribing_to_every_chat_or_to_one(self):
    everywhere = self.sub_mention()['result']
    one = self.sub_mention({'conversation_id': self.cid})['result']
    self.assertNotEqual(everywhere['id'], one['id'])
    self.assertIsNone(self.row(everywhere['id'])['conversation_id'])
    self.assertEqual(self.row(one['id'])['conversation_id'], self.cid)
    self.assertEqual(self.row(everywhere['id'])['event_name'], MENTION)
    none_given = self.call('events/subscribe', {'name': MENTION, 'delivery': {
      'mode': 'webhook', 'url': 'https://mentions.example.test/m1', 'secret': SECRET}})
    self.assertEqual(none_given['result']['id'], everywhere['id'])               # arguments may be left out for {}
    for bad in ({'conversation_id': 'x'}, {'conversation_id': 0}, {'other': 1}, {'conversation_id': True}, [1]):
      self.assertEqual(self.sub_mention(bad)['error']['code'], -32602, bad)
    elsewhere = self.project_chat()
    other = self.call('events/subscribe', {'name': MENTION, 'arguments': {'conversation_id': 987654}, 'delivery': {
      'mode': 'webhook', 'url': 'https://mentions.example.test/m2', 'secret': SECRET}})
    self.assertEqual(other['error']['code'], -32602)                             # not a member: refused like a missing chat
    self.assertIsNone(elsewhere and None)

  def test_a_mention_wakes_the_seat_in_dms_project_and_task_chats(self):
    self.sub_mention()
    proj = self.project_chat()
    m_dm = self.dm('hello @dot are you there')
    m_proj = self.say(proj, 'please look @dot')
    self.say(proj, 'nobody is mentioned here')
    self.assertEqual(len(self.pending_rows()), 2)                                 # the DM (one wake, not two) and the project mention
    self.app.mcp_events_run_once(8)
    sent = [(c['json']['name'], c['json']['data']) for c in self.hook.events()]
    self.assertEqual(sorted(sent, key=lambda x: x[1]['message_id']), [
      (EVENT, {'conversation_id': self.cid, 'message_id': m_dm['id']}),
      (MENTION, {'conversation_id': proj, 'message_id': m_proj['id']}),
    ])
    for call in self.hook.events():
      self.assertEqual(sorted(call['json']), ['cursor', 'data', 'eventId', 'name', 'timestamp'])
      self.assertNotIn(b'please look', call['body'])

  def test_one_wake_per_seat_and_message_even_with_both_events_subscribed(self):
    self.sub_mention()
    self.sub_mention({'conversation_id': self.cid})                               # a second mention sub for the same chat
    self.sub_mention({'conversation_id': self.cid}, url='https://mentions.example.test/m1')
    msg = self.dm('@dot ping')
    rows = [r for r in self.outbox() if r['message_id'] == msg['id']]
    self.assertEqual([r['subscription_id'] for r in rows], [self.dm_sub])         # the dm subscription carries it
    # In a chat with no dm subscription the mention subscription carries it, once per distinct callback.
    proj = self.project_chat()
    other = self.say(proj, '@dot hello')
    rows = [r for r in self.outbox() if r['message_id'] == other['id']]
    self.assertEqual(len(rows), 1)
    self.assertEqual(self.row(rows[0]['subscription_id'])['event_name'], MENTION)

  def test_comment_thread_mentions_carry_the_thread_and_dm_events_do_not_fire_for_them(self):
    self.sub_mention()
    proj = self.project_chat()
    parent = self.say(proj, 'the plan is to ship quickly')
    made = self.app.create_comment_thread(self.owner, parent['id'], {'quote_text': 'ship quickly', 'body': '@dot what do you think'})
    tid = made['thread']['id']
    rows = self.pending_rows()
    self.assertEqual([(r['comment_thread_id'], r['conversation_id']) for r in rows], [(tid, proj)])
    self.app.mcp_events_run_once()
    data = self.hook.events()[-1]['json']['data']
    self.assertEqual((data['conversation_id'], data['comment_thread_id']), (proj, tid))
    self.assertEqual(self.hook.events()[-1]['json']['name'], MENTION)
    # The Owner DM has a lyra.dm.received subscription; a comment thread there must not wake it.
    dm_msg = self.dm('thread parent in the dm')
    self.hook.calls.clear()
    self.app.mcp_events_run_once()
    self.app.send(self.owner, conversation_id=self.cid, body='x')
    before = len(self.outbox())
    self.app.create_comment_thread(self.owner, dm_msg['id'], {'quote_text': 'thread parent', 'body': 'a side note'})
    self.assertEqual(len(self.outbox()), before)

  def test_self_mentions_and_other_seats_chats_never_fire(self):
    self.sub_mention()
    proj = self.project_chat()
    seat_row = self.app.db.one('SELECT * FROM principals WHERE id=?', (self.seat['id'],))
    self.app.send(seat_row, conversation_id=proj, body='note to self @dot')
    self.assertEqual(self.outbox(), [])                                           # the seat's own words never wake it
    cat_tok, cat = self.second_seat('fox')
    cat_dm = self.app.send(self.owner, cat['id'], 'hey @dot and @fox')['message']  # a chat dot is not in
    self.assertEqual([r for r in self.outbox() if r['message_id'] == cat_dm['id']], [])

  def test_read_all_never_widens_a_subscription(self):
    with self.app.db.tx() as c:
      c.execute('UPDATE principals SET mcp_read_all=1 WHERE id=?', (self.seat['id'],))
    self.sub_mention()
    cat_tok, cat = self.second_seat('fox')
    private = self.app.send(self.owner, cat['id'], '@dot you are mentioned in a chat you are not in')['message']
    self.assertEqual([r for r in self.outbox() if r['message_id'] == private['id']], [])
    refused = self.call('events/subscribe', {'name': MENTION, 'arguments': {'conversation_id': private['conversation_id']},
                                             'delivery': {'mode': 'webhook', 'url': 'https://mentions.example.test/x',
                                                          'secret': SECRET}})
    self.assertEqual(refused['error']['code'], -32602)

  def test_people_to_people_chats_never_fire(self):
    self.sub_mention()
    with self.app.db.tx() as c:
      hdm = c.execute("INSERT INTO conversations(kind, dm_pair_key, created_at) VALUES ('human_dm', 'human:test', ?)", (self.clock.t,)).lastrowid
      c.execute('INSERT INTO conversation_members(conversation_id, principal_id) VALUES (?, ?)', (hdm, self.owner['id']))
      c.execute('INSERT INTO conversation_members(conversation_id, principal_id) VALUES (?, ?)', (hdm, self.seat['id']))
      mid = c.execute('INSERT INTO messages(conversation_id, sender_id, recipient_id, body, mode, priority, state, created_at) '
                      "VALUES (?, ?, ?, '@dot private', 'queue', 0, 'delivered', ?)",
                      (hdm, self.owner['id'], self.owner['id'], self.clock.t)).lastrowid
      self.app._mcp_events_enqueue(c, hdm, mid, self.owner['id'], self.clock.t, None)
    self.assertEqual([r for r in self.outbox() if r['conversation_id'] == hdm], [])

  def test_membership_is_checked_again_before_each_attempt_and_one_lost_chat_keeps_the_subscription(self):
    sub = self.sub_mention()['result']['id']
    proj = self.project_chat()
    self.say(proj, '@dot queued while a member')
    with self.app.db.tx() as c:
      c.execute('DELETE FROM conversation_members WHERE conversation_id=? AND principal_id=?', (proj, self.seat['id']))
    self.assertEqual(self.app.mcp_events_run_once(), ['not_member'])
    self.assertEqual(self.hook.events(), [])
    self.assertEqual(self.row(sub)['status'], 'active')                           # only that chat is lost, not the subscription
    self.dm('@dot still works elsewhere')
    self.assertEqual(self.app.mcp_events_run_once(), ['delivered'])

  def test_a_revoked_seat_stops_receiving_mentions(self):
    sub = self.sub_mention()['result']['id']
    self.dm('@dot hello')
    with self.app.db.tx() as c:
      c.execute("UPDATE principals SET status='revoked' WHERE id=?", (self.seat['id'],))
    self.assertEqual(self.app.mcp_events_run_once(), ['seat_revoked'])
    self.assertEqual(self.row(self.dm_sub)['inactive_reason'], 'seat_revoked')    # the dm subscription carried that wake
    self.app.sweep_once()                                                          # the idle mention subscription follows
    self.assertEqual((self.row(sub)['status'], self.row(sub)['inactive_reason']), ('inactive', 'seat_revoked'))

  def test_a_sweep_keeps_an_all_chats_subscription_that_has_no_single_chat(self):
    sub = self.sub_mention()['result']['id']
    self.app.sweep_once()
    self.assertEqual(self.row(sub)['status'], 'active')


# =============================================================================================================
class DirectChatWakeTests(Task253Base):
  """Task #254: a one-to-one chat needs no @handle to wake a lyra.mention.received subscriber."""

  def sub_mention(self, args=None, url='https://mentions.example.test/m1'):
    return self.call('events/subscribe', {'name': MENTION, 'arguments': args if args is not None else {}, 'cursor': None,
                                          'delivery': {'mode': 'webhook', 'url': url, 'secret': SECRET}})['result']['id']

  def seat_row(self, seat):
    return self.app.db.one('SELECT * FROM principals WHERE id=?', (seat['id'],))

  def test_an_unmentioned_owner_dm_wakes_a_mention_only_subscriber(self):
    sub = self.sub_mention()
    msg = self.dm('good morning, no mention here')
    self.assertEqual([(r['subscription_id'], r['message_id']) for r in self.outbox()], [(sub, msg['id'])])
    self.assertEqual(self.app.mcp_events_run_once(), ['delivered'])
    call = self.hook.events()[-1]['json']
    self.assertEqual((call['name'], call['data']), (MENTION, {'conversation_id': self.cid, 'message_id': msg['id']}))
    self.assertNotIn(b'good morning', self.hook.events()[-1]['body'])

  def test_an_unmentioned_message_from_a_peer_agent_wakes_it_too(self):
    sub = self.sub_mention()
    _tok, cat = self.second_seat()
    msg = self.app.send(self.seat_row(cat), self.seat['id'], 'plain note from cat')['message']
    rows = [r for r in self.outbox() if r['message_id'] == msg['id']]
    self.assertEqual([r['subscription_id'] for r in rows], [sub])
    # A subscription narrowed to that one chat behaves the same.
    narrowed = self.sub_mention({'conversation_id': msg['conversation_id']}, url='https://mentions.example.test/narrow')
    again = self.app.send(self.seat_row(cat), self.seat['id'], 'another plain note')['message']
    rows = [r for r in self.outbox() if r['message_id'] == again['id']]
    self.assertEqual(len(rows), 1)                                                # one wake, even with two matching subscriptions
    self.assertIn(rows[0]['subscription_id'], (sub, narrowed))

  def test_group_chats_task_chats_and_comment_threads_still_need_a_mention(self):
    self.sub_mention()
    proj = self.project_chat()
    plain = self.say(proj, 'nobody is addressed here')
    self.assertEqual([r for r in self.outbox() if r['message_id'] == plain['id']], [])
    explicit = self.say(proj, 'now @dot is')
    self.assertEqual(len([r for r in self.outbox() if r['message_id'] == explicit['id']]), 1)
    parent = self.dm('a direct message to hang a thread on')
    self.app.mcp_events_run_once(8)
    before = len(self.outbox())
    self.app.create_comment_thread(self.owner, parent['id'], {'quote_text': 'direct message', 'body': 'a side note, no mention'})
    self.assertEqual(len(self.outbox()), before)                                  # a comment thread in a DM is not a direct wake
    self.app.create_comment_thread(self.owner, parent['id'], {'quote_text': 'hang a thread', 'body': 'this one says @dot'})
    self.assertEqual(len(self.outbox()), before + 1)

  def test_a_seat_with_both_events_or_two_mention_subscriptions_wakes_once(self):
    dm_sub = self.subscribe()['result']['id']
    self.sub_mention()
    self.sub_mention(url='https://mentions.example.test/other')
    msg = self.dm('unmentioned, three subscriptions match')
    rows = [r for r in self.outbox() if r['message_id'] == msg['id']]
    self.assertEqual([r['subscription_id'] for r in rows], [dm_sub])              # the DM subscription carries it
    self.hook.calls.clear()
    self.call('events/unsubscribe', {'name': EVENT, 'arguments': {'conversation_id': self.cid},
                                     'delivery': {'mode': 'webhook', 'url': URL}})
    msg2 = self.dm('unmentioned, two mention subscriptions with different callbacks')
    rows2 = [r for r in self.outbox() if r['message_id'] == msg2['id']]
    self.assertEqual(len(rows2), 1)

  def test_the_seats_own_messages_and_people_to_people_chats_never_wake_it(self):
    self.sub_mention()
    self.app.send(self.seat_row(self.seat), self.owner['id'], 'my own reply')
    self.assertEqual(self.outbox(), [])
    with self.app.db.tx() as c:
      hdm = c.execute("INSERT INTO conversations(kind, dm_pair_key, created_at) VALUES ('human_dm', 'human:direct', ?)",
                      (self.clock.t,)).lastrowid
      c.execute('INSERT INTO conversation_members(conversation_id, principal_id) VALUES (?, ?)', (hdm, self.owner['id']))
      c.execute('INSERT INTO conversation_members(conversation_id, principal_id) VALUES (?, ?)', (hdm, self.seat['id']))
      mid = c.execute('INSERT INTO messages(conversation_id, sender_id, recipient_id, body, mode, priority, state, created_at) '
                      "VALUES (?, ?, ?, 'private', 'queue', 0, 'delivered', ?)",
                      (hdm, self.owner['id'], self.owner['id'], self.clock.t)).lastrowid
      self.app._mcp_events_enqueue(c, hdm, mid, self.owner['id'], self.clock.t, None)
    self.assertEqual(self.outbox(), [])

  def test_a_chat_the_seat_is_not_in_never_wakes_it(self):
    self.sub_mention()
    _tok, cat = self.second_seat()
    other = self.app.send(self.owner, cat['id'], 'for cat only')['message']
    self.assertEqual([r for r in self.outbox() if r['message_id'] == other['id']], [])


# =============================================================================================================
class CoalescingTests(Task253Base):
  def setUp(self):
    super().setUp()
    self.settings.mcp_events_coalesce_sec = 2.0
    self.sub_id = self.subscribe()['result']['id']
    self.hook.calls.clear()

  def test_a_burst_is_one_webhook_for_the_newest_message(self):
    ids = [self.dm(f'burst {n}')['id'] for n in range(3)]
    self.assertEqual(self.app.mcp_events_run_once(), [])                          # still inside the debounce window
    self.clock.advance(2.1)
    self.assertEqual(self.app.mcp_events_run_once(), ['delivered'])
    [call] = self.hook.events()
    self.assertEqual(call['json']['data'], {'conversation_id': self.cid, 'message_id': ids[-1], 'coalesced_count': 3})
    self.assertEqual(sorted(r['state'] for r in self.outbox()), ['delivered', 'dropped', 'dropped'])
    self.assertEqual({r['last_error'] for r in self.outbox() if r['state'] == 'dropped'}, {'coalesced'})
    self.clock.advance(60)
    self.assertEqual(self.app.mcp_events_run_once(), [])

  def test_a_single_message_has_no_count(self):
    msg = self.dm('just one')
    self.clock.advance(2.1)
    self.app.mcp_events_run_once()
    self.assertEqual(self.hook.events()[0]['json']['data'], {'conversation_id': self.cid, 'message_id': msg['id']})

  def test_zero_turns_coalescing_off(self):
    self.settings.mcp_events_coalesce_sec = 0.0
    for n in range(3):
      self.dm(f'plain {n}')
    self.assertEqual(self.app.mcp_events_run_once(), ['delivered'] * 3)
    self.assertEqual([c['json']['data'].get('coalesced_count') for c in self.hook.events()], [None] * 3)

  def test_chats_and_threads_do_not_merge(self):
    self.sub_id2 = self.call('events/subscribe', {'name': MENTION, 'arguments': {}, 'delivery': {
      'mode': 'webhook', 'url': 'https://mentions.example.test/m1', 'secret': SECRET}})['result']['id']
    proj = self.project_chat()
    a = self.say(proj, '@dot one')
    b = self.say(proj, '@dot two')
    parent = self.say(proj, 'parent to quote')
    t1 = self.app.create_comment_thread(self.owner, parent['id'], {'quote_text': 'parent', 'body': '@dot in a thread'})['thread']['id']
    self.dm('another chat')
    self.clock.advance(2.1)
    self.app.mcp_events_run_once(8)
    shapes = [(c['json']['name'], c['json']['data']['conversation_id'], c['json']['data'].get('comment_thread_id'),
               c['json']['data'].get('coalesced_count')) for c in self.hook.events()]
    want = [(EVENT, self.cid, None, None), (MENTION, proj, None, 2), (MENTION, proj, t1, None)]
    self.assertEqual(sorted(shapes, key=repr), sorted(want, key=repr))
    self.assertEqual(b['id'] > a['id'], True)

  def test_a_failed_delivery_retries_with_its_burst_attached(self):
    ids = [self.dm(f'b{n}')['id'] for n in range(3)]
    self.clock.advance(2.1)
    self.hook.script.append(egress.EgressResult(503, b'', False))
    self.assertEqual(self.app.mcp_events_run_once(), ['http_503'])
    self.assertEqual(sorted((r['state'], r['coalesced_into'] is not None) for r in self.outbox()),
                     [('pending', False), ('pending', True), ('pending', True)])  # the riders wait with their head
    late = self.dm('arrived during the retry wait')                               # a fresh row never joins a retrying head
    self.clock.advance(11)
    self.assertEqual(self.app.mcp_events_run_once(8), ['delivered', 'delivered'])  # the head again, and the late row alone
    calls = self.hook.events()
    first_attempt = calls[0]
    retried = next(c for c in calls[1:] if c['json']['data'].get('coalesced_count') == 3)
    alone = next(c for c in calls[1:] if c is not retried)
    self.assertEqual(first_attempt['json']['eventId'], retried['json']['eventId'])           # the same announcement
    self.assertEqual(retried['json']['data'], {'conversation_id': self.cid, 'message_id': ids[-1], 'coalesced_count': 3})
    self.assertEqual(alone['json']['data'], {'conversation_id': self.cid, 'message_id': late['id']})
    self.assertEqual(sorted(r['state'] for r in self.outbox()), ['delivered', 'delivered', 'dropped', 'dropped'])
    self.assertNotEqual(retried['json']['eventId'], alone['json']['eventId'])

  def test_a_burst_that_cannot_be_delivered_fails_together(self):
    for n in range(3):
      self.dm(f'b{n}')
    self.clock.advance(2.1)
    self.hook.script.append(egress.EgressResult(404, b'', False))
    self.assertEqual(self.app.mcp_events_run_once(), ['http_404'])
    self.assertEqual({r['state'] for r in self.outbox()}, {'failed'})
    self.assertEqual(self.row(self.sub_id)['failed_events'], 1)                   # one failed announcement, not three

  def test_switching_off_or_losing_membership_drops_the_whole_burst(self):
    for n in range(3):
      self.dm(f'b{n}')
    with self.app.db.tx() as c:
      c.execute('DELETE FROM conversation_members WHERE conversation_id=? AND principal_id=?', (self.cid, self.seat['id']))
    self.clock.advance(2.1)
    self.assertEqual(self.app.mcp_events_run_once(), ['not_member'])
    self.assertEqual({r['state'] for r in self.outbox()}, {'dropped'})

  def test_two_workers_cannot_both_take_a_burst(self):
    for n in range(3):
      self.dm(f'b{n}')
    self.clock.advance(2.1)
    first = self.app.mcp_events_claim(8)
    self.assertEqual(len(first), 1)                                               # the other two ride on it
    self.assertEqual(self.app.mcp_events_claim(8), [])


  def test_evicting_a_claimed_head_never_strands_its_riders(self):
    self.settings.mcp_events_pending_cap = 3
    ids = [self.dm(f'b{n}')['id'] for n in range(3)]
    self.clock.advance(2.1)
    [(head, _token)] = self.app.mcp_events_claim(8)                                # head claimed, two riders attached
    self.assertEqual(sum(1 for r in self.outbox() if r['coalesced_into'] == head), 2)
    late = [self.dm(f'late{n}')['id'] for n in range(2)]                           # the queue is full: the oldest is evicted
    self.assertEqual(self.outbox()[0]['state'], 'dropped')
    # The queue kept squeezing: the head went first, then one rider; the survivor is a plain row again.
    self.assertEqual([r['coalesced_into'] for r in self.outbox() if r['state'] == 'pending' and r['message_id'] in ids], [None])
    self.clock.advance(5)
    done = self.app.mcp_events_run_once(8)
    self.assertTrue(done and set(done) == {'delivered'}, done)
    self.assertEqual([r for r in self.outbox() if r['state'] == 'pending'], [])    # nothing left waiting on a head that is gone
    announced = {c['json']['data']['message_id'] for c in self.hook.events()}
    self.assertIn(late[-1], announced)

  def test_expiring_a_head_releases_its_riders(self):
    self.dm('first')
    self.dm('second')
    self.clock.advance(2.1)
    [(head, _token)] = self.app.mcp_events_claim(8)
    with self.app.db.tx() as c:
      c.execute('UPDATE mcp_event_outbox SET created_at=? WHERE id=?', (self.clock.t - 10 * self.settings.mcp_events_event_ttl_sec, head))
    self.app.sweep_once()
    states = {r['id']: (r['state'], r['coalesced_into']) for r in self.outbox()}
    self.assertEqual(states[head][0], 'dropped')
    self.assertEqual([v for k, v in states.items() if k != head], [('pending', None)])
    self.assertEqual(self.app.mcp_events_run_once(), ['delivered'])

  def test_a_burst_is_only_what_arrived_within_the_window(self):
    first = self.dm('t0')['id']
    self.clock.advance(1.0)
    second = self.dm('t1')['id']
    self.clock.advance(60.0)                                                       # a long gap, and then the worker catches up
    third = self.dm('t61')['id']
    self.clock.advance(2.5)
    self.assertEqual(self.app.mcp_events_run_once(8), ['delivered', 'delivered'])
    got = sorted(((c['json']['data']['message_id'], c['json']['data'].get('coalesced_count')) for c in self.hook.events()))
    self.assertEqual(got, [(second, 2), (third, None)])
    self.assertNotIn(first, [c['json']['data']['message_id'] for c in self.hook.events()])

  def test_a_rebuilt_announcement_gets_a_fresh_event_id_but_an_unchanged_one_keeps_it(self):
    ids = [self.dm(f'b{n}')['id'] for n in range(3)]
    self.clock.advance(2.1)
    self.hook.script.extend([egress.EgressResult(503, b'', False), egress.EgressResult(503, b'', False)])
    self.assertEqual(self.app.mcp_events_run_once(), ['http_503'])
    self.clock.advance(11)
    self.assertEqual(self.app.mcp_events_run_once(), ['http_503'])                 # a retry that says the same thing
    one, two = self.hook.events()
    self.assertEqual((one['json']['eventId'], one['json']['data']), (two['json']['eventId'], two['json']['data']))
    with self.app.db.tx() as c:                                                    # the newest message drops out before the next attempt
      c.execute('UPDATE messages SET sender_id=? WHERE id=?', (self.seat['id'], ids[-1]))
    self.clock.advance(70)
    self.assertEqual(self.app.mcp_events_run_once(), ['delivered'])
    rebuilt = self.hook.events()[-1]['json']
    self.assertNotEqual(rebuilt['eventId'], one['json']['eventId'])
    self.assertEqual(rebuilt['data'], {'conversation_id': self.cid, 'message_id': ids[1], 'coalesced_count': 2})
    row = [r for r in self.outbox() if r['event_id'] == rebuilt['eventId']]
    self.assertEqual(len(row), 1)


# =============================================================================================================
class BodyInclusionTests(Task253Base):
  """Task #255: the sender and message text in the webhook are opt-in, bounded and read only after every check."""

  def setUp(self):
    super().setUp()
    self.sub_id = self.subscribe()['result']['id']
    self.hook.calls.clear()

  def delivered(self):
    self.assertEqual(self.app.mcp_events_run_once(8)[:1], ['delivered'])
    return self.hook.events()[-1]

  def test_the_switch_and_limit_come_from_the_environment(self):
    from lyra_server import config
    self.assertFalse(config.load(env={}).mcp_events_include_body)
    loaded = config.load(env={'LYRA_MCP_EVENTS_INCLUDE_BODY': 'true', 'LYRA_MCP_EVENTS_BODY_MAX_BYTES': '2048',
                              'LYRA_MCP_EVENTS_COALESCE_SEC': '0.5'})
    self.assertEqual((loaded.mcp_events_include_body, loaded.mcp_events_body_max_bytes, loaded.mcp_events_coalesce_sec),
                     (True, 2048, 0.5))
    self.assertEqual(config.load(env={'LYRA_MCP_EVENTS_INCLUDE_BODY': '0'}).mcp_events_include_body, False)

  def test_the_default_is_ids_only_byte_for_byte(self):
    self.assertFalse(self.settings.mcp_events_include_body)
    msg = self.dm('a private sentence that must not leave')
    call = self.delivered()
    self.assertEqual(call['json']['data'], {'conversation_id': self.cid, 'message_id': msg['id']})
    self.assertNotIn(b'private sentence', call['body'])
    self.assertNotIn(b'sender', call['body'])
    self.assertNotIn('body', json.dumps(self.call('events/list')['result']['events'][0]['payloadSchema']))

  def test_enabled_a_single_message_carries_sender_text_and_attachment_metadata(self):
    self.settings.mcp_events_include_body = True
    img = self.app.upload_attachment(self.owner, PNG, filename='shot.png', declared_type='image/png')
    msg = self.app.send(self.owner, self.seat['id'], 'look at this', attachment_ids=[img['id']])['message']
    data = self.delivered()['json']['data']
    self.assertEqual(data['conversation_id'], self.cid)
    self.assertEqual((data['message_id'], data['body'], data['sender_handle']), (msg['id'], 'look at this', 'owner'))
    self.assertEqual(data['sender_name'], self.owner['display_name'])
    self.assertEqual(data['attachments'], [{'id': img['id'], 'filename': 'shot.png', 'mime_type': 'image/png',
                                            'size_bytes': len(PNG)}])
    self.assertNotIn('body_truncated', data)
    self.assertNotIn(base64.b64encode(PNG).decode(), json.dumps(data))             # metadata only, never the bytes
    schema = self.call('events/list')['result']['events'][0]['payloadSchema']['properties']
    self.assertTrue({'body', 'sender_handle', 'sender_name', 'attachments', 'messages'} <= set(schema))

  def test_text_is_cut_on_a_character_boundary_and_the_limit_is_kept_in_range(self):
    self.settings.mcp_events_include_body = True
    self.settings.mcp_events_body_max_bytes = 1000
    self.dm('\u20ac' * 3000)                                                        # three bytes per character
    data = self.delivered()['json']['data']
    self.assertEqual((data['body'], data['body_truncated']), ('\u20ac' * 333, True))
    self.assertLessEqual(len(data['body'].encode('utf-8')), 1000)
    self.settings.mcp_events_body_max_bytes = 10                                    # below the floor: 256
    self.dm('x' * 1000)
    self.assertEqual(len(self.delivered()['json']['data']['body']), 256)
    self.settings.mcp_events_body_max_bytes = 10 ** 9                               # above the ceiling: 16 KiB
    self.settings.max_message_chars = 40000
    self.dm('y' * 40000)
    self.assertEqual(len(self.delivered()['json']['data']['body']), 16384)

  def test_a_burst_lists_its_messages_within_one_budget_and_never_loses_the_newest(self):
    self.settings.mcp_events_include_body = True
    self.settings.mcp_events_coalesce_sec = 2.0
    self.settings.mcp_events_body_max_bytes = 256
    ids = [self.dm(ch * 200)['id'] for ch in 'abc']
    self.clock.advance(2.1)
    data = self.delivered()['json']['data']
    self.assertEqual((data['message_id'], data['coalesced_count']), (ids[-1], 3))
    self.assertNotIn('body', data)                                                  # a burst reads from `messages`
    self.assertEqual(data['sender_handle'], 'owner')
    listed = data['messages']
    self.assertEqual([m['message_id'] for m in listed], ids)                         # oldest first
    self.assertEqual(listed[-1]['body'], 'c' * 200)                                  # the newest spends the budget first
    self.assertNotIn('body_truncated', listed[-1])
    self.assertEqual(listed[1]['body'], 'b' * 56)
    self.assertTrue(listed[1]['body_truncated'])
    self.assertEqual((listed[0]['body'], listed[0]['body_truncated']), ('', True))
    self.assertLessEqual(sum(len(m['body'].encode('utf-8')) for m in listed), 256)

  def test_a_long_burst_lists_only_its_newest_messages(self):
    self.settings.mcp_events_include_body = True
    self.settings.mcp_events_coalesce_sec = 2.0
    self.settings.mcp_events_pending_cap = 200
    ids = [self.dm(f'm{n}')['id'] for n in range(25)]
    self.clock.advance(2.1)
    data = self.delivered()['json']['data']
    self.assertEqual(data['coalesced_count'], 25)
    self.assertEqual([m['message_id'] for m in data['messages']], ids[-20:])
    self.assertEqual(data['omitted_count'], 5)

  def test_no_text_is_read_for_a_seat_or_message_that_fails_a_check(self):
    self.settings.mcp_events_include_body = True
    reads = []
    original = self.app._mcp_events_message_detail
    self.app._mcp_events_message_detail = staticmethod(lambda c, mid: reads.append(mid) or original(c, mid))
    # i. a revoked seat
    self.dm('for a seat that is about to be revoked')
    with self.app.db.tx() as c:
      c.execute("UPDATE principals SET status='revoked' WHERE id=?", (self.seat['id'],))
    self.assertEqual(self.app.mcp_events_run_once(), ['seat_revoked'])
    with self.app.db.tx() as c:
      c.execute("UPDATE principals SET status='admitted' WHERE id=?", (self.seat['id'],))
    # ii. a removed member (a fresh subscription, since the revoke switched the first one off)
    self.sub_id = self.subscribe()['result']['id']
    self.dm('for a seat that has just been removed')
    with self.app.db.tx() as c:
      c.execute('DELETE FROM conversation_members WHERE conversation_id=? AND principal_id=?', (self.cid, self.seat['id']))
    self.assertEqual(self.app.mcp_events_run_once(), ['not_member'])
    with self.app.db.tx() as c:
      c.execute('INSERT INTO conversation_members(conversation_id, principal_id) VALUES (?, ?)', (self.cid, self.seat['id']))
    # iii. a message that no longer qualifies (it became the seat's own)
    self.sub_id = self.subscribe()['result']['id']
    gone = self.dm('a message that stops being eligible')
    with self.app.db.tx() as c:
      c.execute('UPDATE messages SET sender_id=? WHERE id=?', (self.seat['id'], gone['id']))
    self.assertEqual(self.app.mcp_events_run_once(), ['message_gone'])
    # iv. an expired subscription
    self.sub_id = self.subscribe()['result']['id']
    self.dm('queued, then the subscription lapses')
    self.clock.advance(self.settings.mcp_events_default_ttl_sec + 5)
    self.assertEqual(self.app.mcp_events_run_once(), ['expired'])
    self.assertEqual((reads, self.hook.events()), ([], []))
    # v. a people-to-people chat is never queued at all, and if one were it would not be read
    with self.app.db.tx() as c:
      hdm = c.execute("INSERT INTO conversations(kind, dm_pair_key, created_at) VALUES ('human_dm', 'human:body', ?)",
                      (self.clock.t,)).lastrowid
      mid = c.execute('INSERT INTO messages(conversation_id, sender_id, recipient_id, body, mode, priority, state, created_at) '
                      "VALUES (?, ?, ?, 'private', 'queue', 0, 'delivered', ?)",
                      (hdm, self.owner['id'], self.owner['id'], self.clock.t)).lastrowid
      self.app._mcp_events_enqueue(c, hdm, mid, self.owner['id'], self.clock.t, None)
      self.assertEqual([r for r in self.outbox() if r['conversation_id'] == hdm], [])
    self.assertEqual(reads, [])

  def test_a_retry_reads_the_text_again_so_an_edit_is_never_sent_stale(self):
    self.settings.mcp_events_include_body = True
    msg = self.dm('first wording')
    self.hook.script.append(egress.EgressResult(503, b'', False))
    self.assertEqual(self.app.mcp_events_run_once(), ['http_503'])
    with self.app.db.tx() as c:
      c.execute("UPDATE messages SET body='second wording' WHERE id=?", (msg['id'],))
    self.clock.advance(11)
    self.assertEqual(self.app.mcp_events_run_once(), ['delivered'])
    first, second = self.hook.events()
    self.assertEqual((first['json']['data']['body'], second['json']['data']['body']), ('first wording', 'second wording'))
    self.assertEqual(first['json']['eventId'], second['json']['eventId'])           # same message, same announcement

  def test_mention_events_carry_the_text_of_their_comment_thread_message(self):
    self.settings.mcp_events_include_body = True
    mention = self.call('events/subscribe', {'name': MENTION, 'arguments': {}, 'delivery': {
      'mode': 'webhook', 'url': 'https://mentions.example.test/m1', 'secret': SECRET}})['result']['id']
    proj = self.project_chat()
    parent = self.say(proj, 'the parent text')
    self.app.create_comment_thread(self.owner, parent['id'], {'quote_text': 'parent', 'body': '@dot thread text'})
    self.app.mcp_events_run_once(8)
    event = [c for c in self.hook.events() if c['json']['name'] == MENTION][-1]['json']
    self.assertEqual((event['data']['body'], event['data']['sender_handle']), ('@dot thread text', 'owner'))
    self.assertIn('comment_thread_id', event['data'])
    self.assertTrue(mention)


# =============================================================================================================
class AttemptLogTests(Task253Base):
  def log(self):
    return self.app.mcp_events_admin_view()['attempts']

  def test_subscribe_and_unsubscribe_attempts_are_recorded_without_secrets_or_urls(self):
    self.subscribe()
    self.subscribe()                                                              # cached
    self.hook.script.append(egress.EgressResult(500, b'', False))
    self.call('events/subscribe', self.sub_params(url='https://failing.example.test/secretpath'))
    self.call('events/subscribe', self.sub_params(secret='plain'))
    self.call('events/subscribe', self.sub_params(cid=987654))
    self.call('events/unsubscribe', {'name': EVENT, 'arguments': {'conversation_id': self.cid},
                                     'delivery': {'mode': 'webhook', 'url': URL}})
    got = [(e['method'], e['outcome'], e['reason'], e['callback_status']) for e in self.log()]
    self.assertEqual(got, [
      ('events/unsubscribe', 'ok', 'removed', None),
      ('events/subscribe', 'error', 'not_member', None),
      ('events/subscribe', 'error', 'bad_secret', None),
      ('events/subscribe', 'error', 'challenge_failed', 500),
      ('events/subscribe', 'ok', 'cached', None),
      ('events/subscribe', 'ok', 'verified', 200),
    ])
    first = self.log()[-1]
    self.assertEqual((first['handle'], first['event_name'], first['conversation_id']), ('dot', EVENT, self.cid))
    self.assertIsInstance(first['elapsed_ms'], int)
    dumped = json.dumps(self.app.mcp_events_admin_view())
    for leak in (SECRET, base64.b64encode(bytes(range(32))).decode(), 'secretpath', 'TOKENPATH', 'hooks.example.test',
                 'failing.example.test'):
      self.assertNotIn(leak, dumped)

  def test_limits_and_internal_errors_are_named(self):
    self.settings.mcp_events_max_per_seat = 1
    self.subscribe()
    self.subscribe(url='https://second.example.test/x')
    self.assertEqual(self.log()[0]['reason'], 'seat_limit')
    self.app._mcp_events_rl = type(self.app._mcp_events_rl)(1, 600, self.app.now)
    self.subscribe()
    self.subscribe()
    self.assertEqual(self.log()[0]['reason'], 'rate_limited')
    original = self.app._mcp_events_subscribe

    def boom(*a, **k):
      raise RuntimeError('simulated')
    self.app._mcp_events_subscribe = boom
    self.app._mcp_events_rl = type(self.app._mcp_events_rl)(30, 600, self.app.now)
    self.assertEqual(self.subscribe()['error']['code'], -32603)
    self.app._mcp_events_subscribe = original
    self.assertEqual((self.log()[0]['outcome'], self.log()[0]['reason']), ('error', 'internal'))

  def test_the_log_is_bounded_newest_first_and_owner_only(self):
    for n in range(60):
      self.call('events/unsubscribe', {'name': EVENT, 'arguments': {'conversation_id': self.cid},
                                       'delivery': {'mode': 'webhook', 'url': f'https://u{n}.example.test/x'}})
    log = self.log()
    self.assertEqual(len(log), 50)
    self.assertGreaterEqual(log[0]['at'], log[-1]['at'])
    st, _rh, view = self._json_req(self.base, 'GET', '/api/v1/admin/mcp-events', headers={'Origin': PUBLIC_URL}, jar=self.jar)
    self.assertEqual((st, len(view['attempts'])), (200, 50))
    st, _rh, _data = self._json_req(self.base, 'GET', '/api/v1/admin/mcp-events', headers={'Authorization': f'Bearer {self.tok}'})
    self.assertIn(st, (401, 403))

  def test_listing_events_is_not_logged(self):
    self.call('events/list')
    self.assertEqual(self.log(), [])


# =============================================================================================================
class SchemaV35Tests(Task253Base):
  V34_SUBS = """CREATE TABLE mcp_event_subscriptions (
    id TEXT PRIMARY KEY, principal_id INTEGER NOT NULL REFERENCES principals(id) ON DELETE CASCADE,
    event_name TEXT NOT NULL, conversation_id INTEGER NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
    arguments TEXT NOT NULL, callback_url TEXT NOT NULL, secret_box TEXT NOT NULL DEFAULT '', prev_secret_box TEXT,
    prev_secret_until REAL, status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'inactive')),
    inactive_reason TEXT, created_at REAL NOT NULL, refreshed_at REAL NOT NULL, expires_at REAL NOT NULL,
    verified_at REAL, last_success_at REAL, last_failure_at REAL, failed_events INTEGER NOT NULL DEFAULT 0,
    generation INTEGER NOT NULL DEFAULT 1)"""
  V34_OUTBOX = """CREATE TABLE mcp_event_outbox (
    id INTEGER PRIMARY KEY AUTOINCREMENT, event_id TEXT NOT NULL UNIQUE,
    subscription_id TEXT NOT NULL REFERENCES mcp_event_subscriptions(id) ON DELETE CASCADE,
    message_id INTEGER NOT NULL, conversation_id INTEGER NOT NULL, occurred_at REAL NOT NULL,
    state TEXT NOT NULL DEFAULT 'pending' CHECK (state IN ('pending', 'delivered', 'failed', 'dropped')),
    attempts INTEGER NOT NULL DEFAULT 0, next_attempt_at REAL NOT NULL, leased_until REAL, lease_token TEXT,
    last_status INTEGER, last_error TEXT, created_at REAL NOT NULL, completed_at REAL, UNIQUE (subscription_id, message_id))"""

  def make_v34_copy(self):
    self.subscribe()
    self.dm('queued before the upgrade')
    path = self.data_dir / 'v34.sqlite'
    dest = sqlite3.connect(str(path))
    with self.app.db.lock:
      self.app.db.conn.backup(dest)
    dest.row_factory = sqlite3.Row
    saved_subs = [dict(r) for r in dest.execute('SELECT * FROM mcp_event_subscriptions')]
    saved_out = [dict(r) for r in dest.execute('SELECT * FROM mcp_event_outbox')]
    dest.executescript('PRAGMA foreign_keys=OFF; DROP TABLE mcp_event_outbox; DROP TABLE mcp_event_subscriptions;')
    dest.executescript(self.V34_SUBS + ';' + self.V34_OUTBOX + ';')
    for r in saved_subs:
      cols = ', '.join(r)
      dest.execute(f'INSERT INTO mcp_event_subscriptions({cols}) VALUES ({",".join("?" * len(r))})', list(r.values()))
    for r in saved_out:
      for column in ('comment_thread_id', 'coalesced_into', 'payload_message_id', 'payload_count'):
        r.pop(column, None)
      cols = ', '.join(r)
      dest.execute(f'INSERT INTO mcp_event_outbox({cols}) VALUES ({",".join("?" * len(r))})', list(r.values()))
    dest.execute("UPDATE meta SET value='34' WHERE key='schema_version'")
    dest.execute("UPDATE presence SET capabilities='{\"images\":false,\"files\":false}' WHERE connector='mcp'")
    dest.commit()
    dest.close()
    return path, saved_subs, saved_out

  def test_a_v34_database_upgrades_keeping_its_subscriptions_queue_and_foreign_keys(self):
    self.assertEqual(SCHEMA_VERSION, 37)
    path, subs, out = self.make_v34_copy()
    self.assertTrue(subs and out)
    db = Database(path)
    try:
      self.assertEqual(db.one("SELECT value FROM meta WHERE key='schema_version'")[0], '37')
      cols = {r[1]: r for r in db.conn.execute('PRAGMA table_info(mcp_event_subscriptions)')}
      self.assertEqual(cols['conversation_id'][3], 0)                              # nullable now
      out_cols = {r[1] for r in db.conn.execute('PRAGMA table_info(mcp_event_outbox)')}
      self.assertTrue({'comment_thread_id', 'coalesced_into', 'payload_message_id', 'payload_count'} <= out_cols)
      kept = [dict(r) for r in db.conn.execute('SELECT * FROM mcp_event_subscriptions')]
      self.assertEqual({k: v for k, v in kept[0].items()}, subs[0])
      self.assertEqual(db.one('SELECT COUNT(*), MIN(event_id) FROM mcp_event_outbox')[0], len(out))   # not cascade-deleted
      self.assertEqual(db.conn.execute('PRAGMA foreign_key_check').fetchall(), [])
      fk = [r for r in db.conn.execute('PRAGMA foreign_key_list(mcp_event_outbox)') if r[2] == 'mcp_event_subscriptions']
      self.assertEqual(len(fk), 1)                                                  # still points at the live table
      self.assertEqual(db.one("SELECT COUNT(*) FROM sqlite_master WHERE name='mcp_event_subscriptions_v34'")[0], 0)
      idx = {r[1] for r in db.conn.execute("PRAGMA index_list(mcp_event_subscriptions)")}
      self.assertTrue({'idx_mcp_event_subs_conv', 'idx_mcp_event_subs_principal'} <= idx)
      caps = json.loads(db.one("SELECT capabilities FROM presence WHERE connector='mcp' LIMIT 1")[0])
      self.assertTrue(caps['images'] and caps['files'])                             # backfilled for existing MCP seats
      db.conn.execute("INSERT INTO mcp_event_subscriptions(id, principal_id, event_name, conversation_id, arguments, "
                      "callback_url, created_at, refreshed_at, expires_at) VALUES ('sub_x', ?, 'lyra.mention.received', NULL, '{}', "
                      "'https://x.example.test/', 1, 1, 2)", (self.seat['id'],))      # a NULL chat is now allowed
    finally:
      db.close()
    again = Database(path)                                                          # re-opening changes nothing
    try:
      self.assertEqual(again.one("SELECT value FROM meta WHERE key='schema_version'")[0], '37')
    finally:
      again.close()

  def test_a_failed_backfill_leaves_the_version_alone_so_the_next_start_resumes(self):
    import lyra_server.db as db_module
    path, _subs, _out = self.make_v34_copy()
    original = db_module.dumps

    def failing(value):
      raise RuntimeError('injected failure while backfilling capabilities')
    db_module.dumps = failing
    try:
      with self.assertRaises(RuntimeError):
        Database(path)
    finally:
      db_module.dumps = original
    raw = sqlite3.connect(str(path))
    try:
      self.assertEqual(raw.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0], '34')
      caps = json.loads(raw.execute("SELECT capabilities FROM presence WHERE connector='mcp' LIMIT 1").fetchone()[0])
      self.assertFalse(caps['images'])
    finally:
      raw.close()
    db = Database(path)                                                             # the next start finishes the job
    try:
      self.assertEqual(db.one("SELECT value FROM meta WHERE key='schema_version'")[0], '37')
      caps = json.loads(db.one("SELECT capabilities FROM presence WHERE connector='mcp' LIMIT 1")[0])
      self.assertTrue(caps['images'] and caps['files'])
    finally:
      db.close()

  def test_fresh_and_v33_databases_have_the_final_shape(self):
    cols = {r[1]: r for r in self.app.db.conn.execute('PRAGMA table_info(mcp_event_subscriptions)')}
    self.assertEqual(cols['conversation_id'][3], 0)
    out_cols = {r[1] for r in self.app.db.conn.execute('PRAGMA table_info(mcp_event_outbox)')}
    self.assertTrue({'comment_thread_id', 'coalesced_into'} <= out_cols)
    schema = (ROOT / 'lyra_server' / 'schema.sql').read_text(encoding='utf-8')
    path = self.data_dir / 'v33.sqlite'
    conn = sqlite3.connect(str(path))
    try:
      conn.executescript(schema.split('-- MCP Events v34 begin')[0])
      conn.executescript("INSERT OR REPLACE INTO meta(key, value) VALUES ('schema_version', '33');"
                         "INSERT OR REPLACE INTO meta(key, value) VALUES ('account_secret', '" + '00' * 32 + "');")
      conn.commit()
    finally:
      conn.close()
    db = Database(path)
    try:
      self.assertEqual(db.one("SELECT value FROM meta WHERE key='schema_version'")[0], '37')
      cols = {r[1]: r for r in db.conn.execute('PRAGMA table_info(mcp_event_subscriptions)')}
      self.assertEqual(cols['conversation_id'][3], 0)
    finally:
      db.close()

  def test_new_seats_get_attachment_capabilities_at_creation(self):
    row = self.app.db.one('SELECT capabilities FROM presence WHERE principal_id=?', (self.seat['id'],))
    caps = json.loads(row[0])
    self.assertTrue(caps['images'] and caps['files'])


if __name__ == '__main__':
  unittest.main()
