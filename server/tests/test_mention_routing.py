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

    invite = self.api(owner, 'POST', 'admin/guests/invites', {'project_ids': [project['id']]})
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
