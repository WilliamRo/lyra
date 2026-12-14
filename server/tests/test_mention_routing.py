"""Markdown literals must not page agents or notify the owner."""

import json
from pathlib import Path
import unittest

from test_server import Client, PASSWORD, ServerCase
from lyra_server.messaging import _extract_mentions


class MentionSyntaxTests(unittest.TestCase):
  def test_only_prose_mentions_count(self):
    cases = [
      ('@A `@b` @a @C', ['a', 'c']),
      ('before ``@a `text` @b`` @c', ['c']),
      ('unclosed ` @a, then ``@b`` @c', ['a', 'c']),
      (r'escaped \` @a and `@b`', ['a']),
      ('a `soft\n@b` @c', ['c']),
      ('a `literal\n\n@b`', ['b']),
      ('a `literal\n---\n@b`', ['b']),
      ('- a `literal\n- @b`', ['b']),
      ('## heading `literal\n@b`', ['b']),
      ('| col |\n| --- |\n| `literal |\n| @a` |\n> @b |', ['a']),
      ('   > ```\n > @a\n@b\n> @c\n@d', ['b', 'd']),
      ('@a\r\n   ````py\r\n```\r\n> ````\r\n@b\r\n  `````\r\n@c', ['a', 'c']),
      ('    > @a\n   > @b', ['a']),
      ('~~~\n> ```\n@gem\n~~~\n@owner', ['owner']),
      ('  ~~~ lang @a\n```\n@b\n~~~~ suffix\n@c', []),
      ('text `@a`@b and foo@host.example', ['b']),
    ]
    for body, expected in cases:
      with self.subTest(body=body):
        self.assertEqual(_extract_mentions(body), expected)


class MentionFallbackTests(ServerCase):
  def test_shared_markdown_routes_and_literal_fallbacks(self):
    owner = self.owner()
    writer = self.agent(owner, 'writer')
    reader = self.agent(owner, 'reader')
    project = self.api(owner, 'POST', 'projects', {
      'name': 'Routing fixtures', 'pm_principal_id': writer.pid, 'member_ids': [reader.pid]})['project']
    path = f"conversations/{project['conversation_id']}/messages"
    fixture = Path(__file__).parent / 'js' / 'fixtures' / 'mention_routing.js'
    source = fixture.read_text(encoding='utf-8').split('var MENTION_ROUTING_CASES = ', 1)[1]
    cases, _ = json.JSONDecoder().raw_decode(source)
    for case in cases:
      with self.subTest(case=case['name']):
        message = self.api(writer, 'POST', path, {'body': case['body']})['message']
        self.assertEqual(message['mentions'], case['deliveries'])
        self.assertEqual([d['handle'] for d in message['deliveries']], case['deliveries'])

    invite = self.api(owner, 'POST', 'admin/guests/invites', {
      'project_ids': [project['id']], 'can_message_agents': True,
    })
    guest = Client(self.base)
    self.api(guest, 'POST', 'auth/guest/signup', {'code': invite['code'], 'username': 'guest-reader', 'password': PASSWORD})
    body = '> @reader'
    for sender in (owner, guest):
      msg = self.api(sender, 'POST', path, {'body': body})['message']
      self.assertEqual(msg['mentions'], [])
      history = self.api(owner, 'GET', path)['messages']
      stored = next(m for m in history if m['id'] == msg['id'])
      self.assertEqual([d['handle'] for d in stored['deliveries']], ['writer'])
    parent = self.api(reader, 'POST', path, {'body': body})['message']
    self.assertEqual(parent['deliveries'], [])
    reply = self.api(owner, 'POST', f"messages/{parent['id']}/reply", {'body': '> @writer'})['message']
    self.assertEqual(reply['mentions'], [])
    self.assertEqual([d['handle'] for d in reply['deliveries']], ['reader'])


class MentionDeliveryTests(ServerCase):
  def test_direct_owner_replies_notify_once_without_changing_group_routing(self):
    owner = self.owner()
    agent = self.agent(owner, 'responder')
    peer = self.agent(owner, 'peer')
    project = self.api(owner, 'POST', 'projects', {
      'name': 'Replies', 'pm_principal_id': agent.pid, 'member_ids': [peer.pid]})['project']
    task = self.api(owner, 'POST', f"projects/{project['id']}/tasks", {
      'title': 'Replies', 'assignee_ids': [agent.pid, peer.pid]})['task']
    guest = Client(self.base)
    invite = self.api(owner, 'POST', 'admin/guests/invites', {'project_ids': [project['id']]})
    self.api(guest, 'POST', 'auth/guest/signup', {
      'code': invite['code'], 'username': 'reply-guest', 'password': PASSWORD})

    def summary(viewer, cid):
      return next(c for c in self.api(viewer, 'GET', 'conversations')['conversations'] if c['id'] == cid)

    for group in (project, task):
      cid = group['conversation_id']
      path = f'conversations/{cid}/messages'
      parent = self.api(owner, 'POST', path, {'body': 'Please confirm'})['message']
      reply = f"messages/{parent['id']}/reply"
      self.api(owner, 'POST', reply, {'body': 'Self reply'})
      self.api(agent, 'POST', path, {'body': '> @owner Please confirm'})
      other = self.api(peer, 'POST', path, {'body': 'Unrelated'})['message']
      self.api(agent, 'POST', f"messages/{other['id']}/reply", {'body': 'For peer'})
      self.assertEqual(summary(owner, cid)['unread_mention_count'], 0)
      for body, handles in [('Confirmed', []), ('@peer check', ['peer']), ('@OWNER @owner', ['owner'])]:
        with self.subTest(cid=cid, body=body):
          self.api(owner, 'POST', f'conversations/{cid}/read', {})
          data = {'body': body, 'client_msg_id': f'reply-{cid}-{body}'}
          cursor = self.app.events.latest_id()
          msg = self.api(agent, 'POST', reply, data)['message']
          self.assertEqual((msg['body'], msg['mentions']), (body, handles))
          self.assertEqual([d['handle'] for d in msg['deliveries']], ['peer'] if 'peer' in handles else [])
          self.assertTrue(self.api(agent, 'POST', reply, data)['duplicate'])
          events = [e['payload'] for e in self.app.events.since(cursor) if e['type'] == 'message']
          self.assertEqual([(e['id'], e['mentions_owner']) for e in events], [(msg['id'], True)])
          row = summary(owner, cid)
          self.assertEqual((row['unread_count'], row['unread_mention_count'],
                            row['first_unread_mention_id']), (1, 1, msg['id']))
          self.assertTrue(row['last']['mentions_me'] and row['last']['mentions_owner'])
          guest_row = summary(guest, cid)
          self.assertEqual(guest_row['unread_mention_count'], 0)
          self.assertFalse(guest_row['last']['mentions_me'])
          self.assertNotIn('mentions_owner', guest_row['last'])
          self.api(owner, 'POST', f'conversations/{cid}/read', {'last_read_message_id': msg['id']})
          self.assertTrue(self.api(agent, 'POST', reply, data)['duplicate'])
          self.assertEqual(summary(owner, cid)['unread_mention_count'], 0)

      self.api(owner, 'POST', f'conversations/{cid}/read', {})
      self.api(guest, 'POST', reply, {'body': 'Guest reply'})
      self.assertEqual(summary(owner, cid)['unread_mention_count'], 1)

  def test_owner_comment_and_dm_replies_do_not_create_implicit_mentions(self):
    owner = self.owner()
    agent = self.agent(owner, 'commenter')
    project = self.api(owner, 'POST', 'projects', {
      'name': 'Comments', 'pm_principal_id': agent.pid})['project']
    root = self.api(agent, 'POST', f"conversations/{project['conversation_id']}/messages",
                    {'body': 'Proposal'})['message']
    comment = self.api(owner, 'POST', f"messages/{root['id']}/comments",
                       {'quote_text': 'Proposal', 'body': 'Any update?'})['message']
    dm = self.api(owner, 'POST', 'messages', {'to': 'commenter', 'body': 'Update?'})['message']
    for parent in (comment, dm):
      cursor = self.app.events.latest_id()
      msg = self.api(agent, 'POST', f"messages/{parent['id']}/reply", {'body': 'Updated'})['message']
      self.assertIsNone(self.app.db.one('SELECT 1 FROM message_mentions WHERE message_id=?', (msg['id'],)))
      event = next(e for e in self.app.events.since(cursor) if e['type'] in ('comment', 'message'))
      self.assertFalse(event['payload'].get('mentions_owner'))

  def test_group_mentions_queue_and_owner_notifications(self):
    owner = self.owner()
    writer = self.agent(owner, 'writer')
    reader = self.agent(owner, 'reader')
    group = self.api(owner, 'POST', 'projects', {
      'name': 'Mention routing', 'pm_principal_id': writer.pid, 'member_ids': [reader.pid]})['project']
    cid = group['conversation_id']
    path = f'conversations/{cid}/messages'
    def send(body):
      cursor = self.app.events.latest_id()
      message = self.api(writer, 'POST', path, {'body': body})['message']
      event = next(e['payload'] for e in self.app.events.since(cursor)
                   if e['type'] == 'message' and e['payload'].get('id') == message['id'])
      summary = next(c for c in self.api(owner, 'GET', 'conversations')['conversations'] if c['id'] == cid)
      self.assertEqual(summary['last']['mentions_owner'], event['mentions_owner'])
      return message, event['mentions_owner'], summary['unread_mention_count']

    for body in ('`@reader @owner`', '``@reader ` @owner``', '```\n@reader @owner\n```',
                 '~~~js\n@reader @owner\n~~~', '   > @reader @owner'):
      with self.subTest(body=body):
        message, notified, unread = send(body)
        self.assertEqual((message['mentions'], message['deliveries'], notified, unread), ([], [], False, 0))
    self.assertEqual(self.api(reader, 'POST', 'deliveries/claim?wait=0')['reason'], 'empty')
    message, notified, unread = send('@Reader `@writer`\n> @owner\nPlease check, @OWNER.')
    self.assertEqual((message['mentions'], notified, unread), (['reader', 'owner'], True, 1))
    self.assertEqual([d['handle'] for d in message['deliveries']], ['reader'])
    self.assertEqual(self.api(reader, 'POST', 'deliveries/claim?wait=0')['message']['id'], message['id'])
    # An owner post without a prose mention still follows the project's default route.
    default = self.api(owner, 'POST', path, {'body': '> ask @reader'})['message']
    self.assertEqual(default['mentions'], [])
    self.assertEqual([d['handle'] for d in default['deliveries']], ['writer'])
