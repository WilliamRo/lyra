"""Task #433 Part 1: widgets in several chats share one code bundle (Schema v64, HTTP, MCP, downgrade_v63)."""
from contextlib import closing, redirect_stderr, redirect_stdout
import hashlib
import io
import json
import os
from pathlib import Path
import sqlite3
import stat
import sys
import tempfile
import threading
from unittest import mock

TESTS = Path(__file__).resolve().parent
for path in (TESTS, TESTS.parent):
  if str(path) not in sys.path:
    sys.path.insert(0, str(path))

from lyra_server import backup, widget_sharing  # noqa: E402
from lyra_server.db import Database, SCHEMA_VERSION  # noqa: E402
from lyra_server.mcp_tools import MCP_TOOLS  # noqa: E402
from lyra_server.widgets import bundle_path  # noqa: E402
from schema_fixtures import as_v63  # noqa: E402
from test_billing import load_script  # noqa: E402
from test_guest_federation_b1 import TRUSTED_HOME, _GuestFederationBase  # noqa: E402
from test_server import Client  # noqa: E402
from test_task365_guest_matrix import _signup_grants  # noqa: E402
from test_task382_widget_media import _make_png  # noqa: E402


def _sha(html):
  return hashlib.sha256(html.encode()).hexdigest()


class _SharedCodeBase(_GuestFederationBase):
  """Chats A, B and C. actl/bctl/cctl each control one chat; `both` is an ordinary member of A and B."""
  serial = 0

  def setUp(self):
    super().setUp()
    type(self).serial += 1
    self.tag = f't{self.serial}'
    self.clock.advance(3601)
    self.o = self.owner()
    self.o.pid = self.app.db.one("SELECT id FROM principals WHERE kind='owner'")[0]
    self.actl, self.bctl, self.cctl, self.both, self.sen, self.out = (
      self.agent(self.o, f'{n}_{self.tag}') for n in ('actl', 'bctl', 'cctl', 'both', 'sen', 'out'))
    self.role(self.sen, 'senator')
    self.role(self.out, 'senator')
    self.a = self.chat('Alpha', self.actl, self.both, self.sen)
    self.b = self.chat('Beta', self.bctl, self.both, self.actl, self.sen)
    self.c = self.chat('Gamma', self.cctl, self.sen)

  def role(self, agent, role):
    with self.app.db.tx() as c:
      c.execute('UPDATE principals SET role=? WHERE id=?', (role, agent.pid))

  def chat(self, name, *members):
    return self.api(self.o, 'POST', 'projects', {
      'name': f'{name} {self.tag}', 'member_ids': [m.pid for m in members]})['project']

  def leave(self, agent, chat):
    with self.app.db.tx() as c:
      c.execute('DELETE FROM conversation_members WHERE conversation_id=? AND principal_id=?',
                (chat['conversation_id'], agent.pid))

  def publish(self, sender=None, chat=None, mode='live', html='<b>v1</b>', **extra):
    self.clock.advance(61)
    spec = dict(html=html, title='Table', mode=mode, summary='Ready', body='Intro')
    if mode == 'live':
      spec.update(public={'secret': 'alpha-only'}, private_states={str((sender or self.actl).pid): {'hand': 'AA'}})
    spec.update(extra)
    return self.api(sender or self.actl, 'POST', f"conversations/{(chat or self.a)['conversation_id']}/widgets",
                    spec, 201)['message']['id']

  def link(self, actor, src, chat, expect=201, **extra):
    self.clock.advance(15)
    res = self.api(actor, 'POST', f"conversations/{chat['conversation_id']}/widgets",
                   {'link_widget_message_id': src, **extra}, expect)
    return res['message']['id'] if expect == 201 else res

  def state(self, viewer, mid):
    return self.api(viewer, 'GET', f'messages/{mid}/widget')

  def row(self, mid):
    return dict(self.app.db.one('SELECT * FROM widget_states WHERE message_id=?', (mid,)))

  def patch(self, actor, mid, expect=200, **data):
    self.clock.advance(15)
    return self.api(actor, 'PATCH', f'messages/{mid}/widget',
                    {'expected_rev': self.row(mid)['rev'], **data}, expect)

  def code(self, actor, mid, op, expect=200):
    return self.api(actor, 'POST', f'messages/{mid}/widget/code', {'op': op}, expect)

  def group(self, mid):
    r = self.app.db.one('SELECT g.* FROM widget_code_links l JOIN widget_code_groups g ON g.id=l.code_group_id '
                        'WHERE l.message_id=?', (mid,))
    return dict(r) if r else None

  def archive(self, chat, status='archived'):
    self.api(self.o, 'PATCH', f"projects/{chat['id']}", {'status': status})

  def events_since(self, eid, mid, kind='widget'):
    return [e['payload'] for e in self.app.events.since(eid, limit=1000)
            if e['type'] == kind and e['payload'].get('message_id') == mid]

  def three(self, **extra):
    """An original in A with copies in B and C, each run by that chat's own controller."""
    src = self.publish(**extra)
    live = extra.get('mode', 'live') == 'live'
    return (src, self.link(self.actl, src, self.b, **({'controller_principal_id': self.bctl.pid} if live else {})),
            self.link(self.o, src, self.c, **({'controller_principal_id': self.cctl.pid} if live else {})))

  def image(self, client, seed, name='fig.png'):
    st, res = client.call('POST', '/api/v1/attachments', _make_png(seed), {'Content-Type': 'image/png', 'X-Filename': name})
    self.assertEqual(st, 200, res)
    return res['attachment']['id']

  def images(self, mid):
    return [tuple(r) for r in self.app.db.all(
      'SELECT a.id,a.sha256,a.storage_relpath FROM widget_attachments wa JOIN attachments a ON a.id=wa.attachment_id '
      'WHERE wa.widget_message_id=? ORDER BY wa.position', (mid,))]

  def shas(self, mid):
    return [r[1] for r in self.images(mid)]

  def mcp(self, agent, name, arguments):
    st, res = agent.call('POST', '/mcp', {'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call',
                                          'params': {'name': name, 'arguments': arguments}})
    self.assertEqual(st, 200, res)
    self.assertNotIn('error', res)
    return res['result'].get('isError', False), res['result']['structuredContent']


class SharedCodeLinkTests(_SharedCodeBase):
  def test_copy_starts_empty_and_keeps_mode_code_and_layout(self):
    src = self.publish(height_hint=320, quiet_actions=True)
    self.api(self.actl, 'POST', f'messages/{src}/widget/chat', {'body': 'alpha chat'}, 201)
    mid = self.link(self.actl, src, self.b, controller_principal_id=self.bctl.pid)
    a, b = self.row(src), self.row(mid)
    self.assertEqual((b['bundle_sha256'], b['mode'], b['title'], b['summary'], b['height_hint'], b['quiet_actions']),
                     (a['bundle_sha256'], 'live', 'Table', 'Table', 320, 1))
    self.assertEqual((b['public_json'], b['rev'], b['controller_principal_id'], b['author_principal_id'],
                      b['original_creator_principal_id']), ('{}', 1, self.bctl.pid, self.actl.pid, self.actl.pid))
    view = self.state(self.bctl, mid)
    self.assertEqual((view['public'], view['private'], view['recent_chat'], view['media']), ({}, None, [], []))
    self.assertEqual(self.app.db.one('SELECT COUNT(*) FROM widget_private_states WHERE message_id=?', (mid,))[0], 0)
    self.assertEqual(self.api(self.bctl, 'GET', f'messages/{mid}/widget/bundle')['html'], '<b>v1</b>')
    g = self.group(mid)
    self.assertEqual((g['lead_message_id'], g['mode'], g['code_rev'], g['bundle_sha256']),
                     (src, 'live', 1, a['bundle_sha256']))
    self.assertEqual(self.group(src)['id'], g['id'])
    # Own title and layout are allowed. State and images never come from the request.
    own = self.link(self.actl, src, self.b, title='Beta table', summary='Beta', body='Hello', height_hint=200)
    self.assertEqual(tuple(self.app.db.one('SELECT title,summary,height_hint,controller_principal_id FROM widget_states '
                                           'WHERE message_id=?', (own,))), ('Beta table', 'Beta', 200, self.actl.pid))
    self.assertEqual(self.app.db.one('SELECT body FROM messages WHERE id=?', (own,))[0], 'Hello\n\nBeta')
    for bad in ({'public': {}}, {'private_states': {}}, {'media_attachment_ids': []}, {'html': 'x'}, {'upload_id': 1}):
      self.assertEqual(self.link(self.actl, src, self.b, 422, **bad)['error'], 'bad_widget_fields')
    self.assertEqual(self.link(self.actl, src, self.b, 422, mode='static')['error'], 'bad_widget_mode')
    self.assertEqual(self.link(self.o, src, self.b, 422)['error'], 'controller_required')
    self.assertEqual(self.link(self.o, src, self.b, 422, controller_principal_id=self.cctl.pid)['error'], 'bad_controller')

  def test_static_copy(self):
    src = self.publish(mode='static')
    mid = self.link(self.actl, src, self.b)
    self.assertEqual((self.row(mid)['mode'], self.row(mid)['controller_principal_id']), ('static', None))
    self.assertEqual(self.link(self.actl, src, self.b, 422, controller_principal_id=self.bctl.pid)['error'],
                     'bad_widget_mode')
    ev = self.app.events.latest_id()
    self.patch(self.actl, src, html='<i>v2</i>')
    self.assertEqual((self.row(mid)['bundle_sha256'], self.row(mid)['rev']), (_sha('<i>v2</i>'), 2))
    self.assertEqual([e['bundle_sha256'] for e in self.events_since(ev, mid)], [_sha('<i>v2</i>')])

  def test_who_can_link(self):
    src = self.publish()
    # An ordinary member of both chats can read the original but not edit its code.
    self.assertEqual(self.link(self.both, src, self.b, 403)['error'], 'code_edit_forbidden')
    # A code editor still needs to post in the target.
    self.assertEqual(self.link(self.actl, src, self.c, 403)['error'], 'not_member')
    # Read-all standing is not membership of the source.
    self.api(self.o, 'PATCH', f"projects/{self.b['id']}", {'member_ids': [
      self.bctl.pid, self.both.pid, self.actl.pid, self.sen.pid, self.out.pid]})
    self.assertEqual(self.api(self.out, 'GET', f"conversations/{self.a['conversation_id']}/messages")['read_only'], True)
    self.assertEqual(self.link(self.out, src, self.b, 403)['error'], 'not_member')
    self.assertEqual(self.link(self.actl, 10**9, self.b, 404)['error'], 'no_widget')
    self.assertEqual(self.link(self.actl, 0, self.b, 422)['error'], 'bad_widget_id')
    # A named code collaborator can.
    self.api(self.actl, 'PUT', f'messages/{src}/widget/collaborators',
             {'collaborators': [{'principal_id': self.both.pid, 'effect': 'allow', 'scope': 'code'}]})
    self.link(self.both, src, self.b)
    self.archive(self.a)
    self.assertEqual(self.link(self.actl, src, self.b, 403)['error'], 'conversation_archived')

  def test_linking_onward_from_a_copy_needs_rights_on_the_original(self):
    src = self.publish()
    b = self.link(self.actl, src, self.b, controller_principal_id=self.bctl.pid)
    d = self.chat('Delta', self.bctl)
    rows = lambda: [self.app.db.one(f'SELECT COUNT(*) FROM {t}')[0]
                    for t in ('messages', 'widget_code_links', 'widget_code_audit', 'attachments')]
    before = rows()
    # B's controller, and a named code collaborator on B, can edit that copy only.
    self.api(self.bctl, 'PUT', f'messages/{b}/widget/collaborators',
             {'collaborators': [{'principal_id': self.both.pid, 'effect': 'allow', 'scope': 'code'}]})
    for who, chat in ((self.bctl, d), (self.bctl, self.b), (self.both, self.a)):
      res = self.link(who, b, chat, 403)
      self.assertEqual((res['error'], set(res)), ('shared_code_forbidden', {'error', 'message'}))
    self.assertEqual(rows(), before)
    # The answer is the same when the group is full or the copy is behind, so it reveals neither.
    with mock.patch.object(widget_sharing, 'CODE_COPY_LIMIT', 2):
      self.assertEqual(self.link(self.bctl, b, d, 403)['error'], 'shared_code_forbidden')
      self.assertEqual(self.link(self.actl, src, self.b, 409)['error'], 'shared_code_limit')
    # Someone who can edit both the copy and the original may, and so may the Owner.
    e = self.link(self.sen, b, self.c)
    self.link(self.o, b, self.c, controller_principal_id=self.cctl.pid)
    self.assertEqual(self.group(e)['lead_message_id'], src)
    # Once detached, the copy is its controller's own widget and starts its own group.
    self.code(self.bctl, b, 'detach')
    own = self.link(self.bctl, b, d)
    self.assertEqual(self.group(own)['lead_message_id'], b)
    self.patch(self.actl, src, html='<b>v2</b>')
    self.assertEqual({self.row(m)['bundle_sha256'] for m in (b, own)}, {_sha('<b>v1</b>')})

  def test_live_copy_never_takes_the_original_summary(self):
    src = self.publish(title='Poker', summary='Hand 12: Ann folded, pot 340')
    self.patch(self.actl, src, summary='Hand 13: Bob to act')
    for extra, title, summary in (({}, 'Poker', 'Poker'), ({'title': 'Beta table'}, 'Beta table', 'Beta table'),
                                  ({'summary': 'New table'}, 'Poker', 'New table'), ({'body': 'Come play'}, 'Poker', 'Poker')):
      mid = self.link(self.actl, src, self.b, client_msg_id=f'sum-{title}-{summary}-{len(extra)}{"body" in extra}', **extra)
      row, body = self.row(mid), self.app.db.one('SELECT body FROM messages WHERE id=?', (mid,))[0]
      self.assertEqual((row['title'], row['summary'], body), (title, summary, ('Come play\n\n' if 'body' in extra else '') + summary))
      # A retry finds the same copy although the summary was not sent.
      again = self.link(self.actl, src, self.b, client_msg_id=f'sum-{title}-{summary}-{len(extra)}{"body" in extra}', **extra)
      self.assertEqual(again, mid)
    self.clock.advance(61)
    texts = [m['body'] + json.dumps(m['widget']) for m in self.api(
      self.bctl, 'GET', f"conversations/{self.b['conversation_id']}/messages")['messages'] if m.get('widget')]
    self.assertFalse([t for t in texts if 'Hand 1' in t])
    # A static summary describes the page itself, so it is kept.
    page = self.publish(mode='static', title='Chart', summary='Q3 results')
    self.assertEqual(self.row(self.link(self.actl, page, self.b))['summary'], 'Q3 results')

  def test_guests_bots_and_guest_code_are_refused(self):
    grants = [dict(project_id=p['id'], edit_widget_state=1) for p in (self.a, self.b)]
    g = _signup_grants(self, self.o, 'g_' + self.tag, can_message_agents=True, can_create_live_widget=True,
                       can_edit_widget_state=True, project_grants=grants)
    src = self.publish()
    self.checkin(self.actl, capabilities={'guest_widget_actions': True})
    body = {'link_widget_message_id': src}
    target = f"/api/v1/conversations/{self.b['conversation_id']}/widgets"
    self.assertEqual(g.call('POST', target, body)[0], 403)
    self.assertEqual(g.call('POST', f'/api/v1/messages/{src}/widget/code', {'op': 'sync'})[0], 403)
    # A joined org reaches this one as a Guest shell; the token API has the same limits.
    hdr = {'Authorization': 'Bearer ' + self._shell_login(g.username)[1]['token'], 'Origin': TRUSTED_HOME}
    self.assertEqual(self._http_raw('POST', target, hdr, body)[0], 403)
    self.assertIn(self._http_raw('POST', f'/api/v1/messages/{src}/widget/code', hdr, {'op': 'sync'})[0], (401, 403, 404))
    bot = self.api(self.actl, 'POST', f'messages/{src}/widget/bot', {
      'label': 'Dealer', 'scopes': ['read_state', 'write_public'], 'delivery_mode': 'bot_strict', 'ttl_seconds': 3600}, 201)
    bc = Client(self.base, origin=None)
    bc.token = bot['token']
    self.assertEqual(bc.call('PATCH', f'/api/v1/messages/{src}/widget', {'expected_rev': 1, 'code_scope': 'this'})[1]['error'],
                     'bot_field_forbidden')
    self.assertNotIn('shared_code', bc.call('GET', f'/api/v1/messages/{src}/widget')[1])
    for path, data in ((target, body), (f'/api/v1/messages/{src}/widget/code', {'op': 'detach'})):
      self.assertIn(bc.call('POST', path, data)[0], (401, 403))
    # Code a Guest wrote stays in its chat, for the Owner too.
    mine = self.api(g, 'POST', f"conversations/{self.a['conversation_id']}/widgets", {
      'html': '<u>guest</u>', 'mode': 'live', 'title': 'G', 'summary': 'G',
      'controller_principal_id': self.actl.pid}, 201)['message']['id']
    for who in (self.actl, self.o):
      self.assertEqual(self.link(who, mine, self.b, 409, controller_principal_id=self.actl.pid)['error'],
                       'guest_code_not_linkable')
    self.assertIsNone(self.app.db.one('SELECT 1 FROM widget_code_groups WHERE lead_message_id IN (?,?)', (src, mine)))

  def test_ended_and_cancelled_sources(self):
    src = self.publish()
    self.patch(self.actl, src, ended=True)
    self.assertEqual(self.link(self.actl, src, self.b, 409)['error'], 'widget_ended')
    gone = self.publish()
    with self.app.db.tx() as c:
      c.execute("UPDATE messages SET state='cancelled' WHERE id=?", (gone,))
    self.assertEqual(self.link(self.actl, gone, self.b, 404)['error'], 'no_widget')

  def test_client_msg_id_retry(self):
    src, other = self.publish(), self.publish(html='<b>other</b>')
    first = self.link(self.actl, src, self.b, client_msg_id='k1', title='T')
    copies = lambda: self.app.db.one('SELECT COUNT(*) FROM widget_code_links')[0]
    n = copies()
    for extra in ({'title': 'T'}, {}, {'mode': 'live'}):
      res = self.api(self.actl, 'POST', f"conversations/{self.b['conversation_id']}/widgets",
                     {'link_widget_message_id': src, 'client_msg_id': 'k1', **extra}, 201)
      self.assertEqual((res['message']['id'], res['duplicate']), (first, True))
    # A retry still answers after the copy changed, left the group, or the original ended.
    self.patch(self.actl, first, title='Renamed', html='<b>mine</b>', code_scope='this')
    self.patch(self.actl, src, ended=True)
    res = self.link(self.actl, src, self.b, client_msg_id='k1', title='T')
    self.assertEqual(res, first)
    self.assertLess(copies(), n)
    conflicts = (dict(link_widget_message_id=other), dict(controller_principal_id=self.bctl.pid), dict(height_hint=300))
    for extra in conflicts:
      st, res = self.actl.call('POST', f"/api/v1/conversations/{self.b['conversation_id']}/widgets",
                               {'link_widget_message_id': src, 'client_msg_id': 'k1', **extra})
      self.assertEqual((st, res['error']), (409, 'client_msg_id_conflict'), extra)
    # The same key cannot answer for the other kind of send, in either direction.
    st, res = self.actl.call('POST', f"/api/v1/conversations/{self.b['conversation_id']}/widgets", {
      'html': '<b>v1</b>', 'title': 'T', 'summary': 'Ready', 'mode': 'live', 'client_msg_id': 'k1'})
    self.assertEqual((st, res['error']), (409, 'client_msg_id_conflict'))
    self.publish(client_msg_id='k2')
    self.assertEqual(self.link(self.actl, other, self.a, 409, client_msg_id='k2')['error'], 'client_msg_id_conflict')

  def retry(self, src, chat, key, **extra):
    st, res = self.actl.call('POST', f"/api/v1/conversations/{chat['conversation_id']}/widgets",
                             {'link_widget_message_id': src, 'client_msg_id': key, **extra})
    if st == 201:
      self.assertTrue(res['duplicate'])
      return res['message']['id']
    self.assertEqual((st, res['error'], set(res)), (409, 'client_msg_id_conflict', {'error', 'message'}), extra)
    return None

  def test_retry_must_name_the_same_source(self):
    src = self.publish(media_attachment_ids=[self.image(self.actl, 1)])
    b = self.link(self.actl, src, self.b)
    # The two sources share code but not images, so answering for the other one would hide the wrong pictures.
    self.patch(self.actl, b, media_attachment_ids=[self.image(self.actl, 2)])
    self.assertNotEqual(self.shas(src), self.shas(b))
    from_a, from_b = (self.link(self.actl, m, self.b, client_msg_id=k) for m, k in ((src, 'from-a'), (b, 'from-b')))
    self.assertEqual((self.shas(from_a), self.shas(from_b)), (self.shas(src), self.shas(b)))
    check = lambda: [self.retry(m, self.b, k) for m, k in ((src, 'from-a'), (b, 'from-a'), (b, 'from-b'), (src, 'from-b'))]
    want = [from_a, None, from_b, None]
    self.assertEqual(check(), want)
    # The answer outlives the link, the group and the source itself.
    self.code(self.actl, from_a, 'detach')
    self.assertEqual(check(), want)
    self.code(self.actl, src, 'detach_all')
    self.assertEqual(check(), want)
    with self.app.db.tx() as c:
      c.execute("UPDATE messages SET state='cancelled' WHERE id=?", (src,))
      c.execute('DELETE FROM widget_states WHERE message_id=?', (b,))
    self.assertEqual(check(), want)
    self.assertEqual(self.app.db.all('PRAGMA foreign_key_check'), [])
    rows = {tuple(r) for r in self.app.db.all('SELECT message_id,source_message_id FROM widget_code_audit '
                                              'WHERE source_message_id IS NOT NULL AND message_id IN (?,?)', (from_a, from_b))}
    self.assertEqual(rows, {(from_a, src), (from_b, b)})

  def test_retry_must_send_the_same_body_at_every_revision(self):
    src = self.publish()
    said, quiet = self.link(self.actl, src, self.b, client_msg_id='said', body='Join us'), \
      self.link(self.actl, src, self.b, client_msg_id='plain')

    def check(when):
      for body, want in (({'body': 'Join us'}, said), ({'body': 'Other'}, None), ({}, None), ({'body': ''}, None), ({'body': ' '}, None)):
        self.assertEqual(self.retry(src, self.b, 'said', **body), want, (when, body))
      for body, want in (({}, quiet), ({'body': ''}, quiet), ({'body': 'Join us'}, None)):
        self.assertEqual(self.retry(src, self.b, 'plain', **body), want, (when, body))
    check('created')
    for mid in (said, quiet):
      self.patch(self.actl, mid, public={'n': 1})
    check('state edit')
    for mid in (said, quiet):
      self.patch(self.actl, mid, summary='Round two', title='New title')
    check('summary edit')
    self.patch(self.actl, src, html='<b>v2</b>')
    check('shared update')
    self.assertEqual(self.row(said)['rev'], 4)

  def test_retry_must_ask_for_the_same_settings(self):
    src = self.publish(quiet_actions=True)
    kept = self.link(self.actl, src, self.b, client_msg_id='kept')                      # quiet, like its original
    loud = self.link(self.actl, src, self.b, client_msg_id='loud', quiet_actions=False, allow_collab_with_bot=True)

    def quiet_checks():
      self.assertEqual([self.retry(src, self.b, 'kept', **x) for x in ({}, {'quiet_actions': True}, {'quiet_actions': False})],
                       [kept, kept, None])
      self.assertEqual([self.retry(src, self.b, 'loud', allow_collab_with_bot=True, **x)
                        for x in ({}, {'quiet_actions': False}, {'quiet_actions': True})], [loud, loud, None])
    quiet_checks()
    self.assertEqual([self.retry(src, self.b, 'loud', **x) for x in ({}, {'allow_collab_with_bot': False})], [None, None])
    self.assertEqual([self.retry(src, self.b, 'kept', **x) for x in ({'allow_collab_with_bot': False}, {'allow_collab_with_bot': True})],
                     [kept, None])
    for mid in (kept, loud):
      self.patch(self.actl, mid, public={'n': 1})
    quiet_checks()
    # The controller may change this one later, so it is compared only while the copy is untouched.
    self.patch(self.actl, loud, allow_collab_with_bot=False)
    self.assertEqual(self.retry(src, self.b, 'loud', allow_collab_with_bot=True), loud)

  def test_limits(self):
    src = self.publish()
    first = self.link(self.actl, src, self.b)
    for _ in range(widget_sharing.CODE_COPY_LIMIT - 2):
      self.link(self.actl, src, self.b)
    self.assertEqual(self.app.db.one('SELECT COUNT(*) FROM widget_code_links WHERE code_group_id=?',
                                     (self.group(src)['id'],))[0], 20)
    self.assertEqual(self.link(self.actl, src, self.b, 409)['error'], 'shared_code_limit')
    # Ended copies free their place.
    self.patch(self.actl, first, ended=True)
    self.link(self.actl, src, self.b)
    self.clock.advance(120)
    fresh = self.publish()
    for expect in (201, 201, 201, 201, 201, 429):
      st, res = self.actl.call('POST', f"/api/v1/conversations/{self.b['conversation_id']}/widgets",
                               {'link_widget_message_id': fresh})
      self.assertEqual(st, expect, res)
    self.assertEqual(res['error'], 'widget_link_rate')


class SharedCodeUpdateTests(_SharedCodeBase):
  def test_update_reaches_every_copy_and_keeps_chats_apart(self):
    src, b, c = self.three()
    self.patch(self.bctl, b, public={'beta': 1}, private_states={str(self.bctl.pid): {'hand': 'KK'}}, title='B table')
    self.api(self.bctl, 'POST', f'messages/{b}/widget/chat', {'body': 'beta chat'}, 201)
    act = self.api(self.both, 'POST', f'messages/{b}/widget/actions', {
      'expected_rev': 2, 'action': 'call', 'payload': {}, 'client_action_id': 'x1'}, 202)
    before, ev = {m: self.row(m) for m in (src, b, c)}, self.app.events.latest_id()
    res = self.patch(self.actl, src, html='<b>v2</b>', title='Alpha only', summary='Alpha sum', public={'alpha': 2})
    sha = _sha('<b>v2</b>')
    self.assertNotIn('shared_code', res)
    for mid in (src, b, c):
      now = self.row(mid)
      self.assertEqual((now['bundle_sha256'], now['rev']), (sha, before[mid]['rev'] + 1))
    for mid in (b, c):
      now, was = self.row(mid), before[mid]
      for k in ('public_json', 'title', 'summary', 'author_principal_id', 'controller_principal_id',
                'original_creator_principal_id', 'ended', 'quiet_actions'):
        self.assertEqual(now[k], was[k], k)
      got = self.events_since(ev, mid)
      self.assertEqual(len(got), 1)
      self.assertEqual((got[0]['bundle_sha256'], got[0]['rev'], got[0]['ended'], got[0]['media_ids']),
                       (sha, now['rev'], False, []))
      self.assertEqual((got[0]['conversation_id'], got[0]['summary']),
                       (self.b['conversation_id'] if mid == b else self.c['conversation_id'], 'Table'))
      self.assertNotIn('alpha', json.dumps(got[0]).lower())
    state = self.state(self.bctl, b)
    self.assertEqual((state['private'], state['public'], state['recent_chat'][0]['body']),
                     ({'hand': 'KK'}, {'beta': 1}, 'beta chat'))
    self.assertEqual(self.app.db.one('SELECT status FROM widget_actions WHERE id=?', (act['action']['id'],))[0], 'pending')
    # actl posts in B, so B may name them; nobody in C can see them.
    self.assertEqual(self.row(b)['last_edited_by_principal_id'], self.actl.pid)
    self.assertIsNone(self.row(c)['last_edited_by_principal_id'])
    self.assertIsNone(self.events_since(ev, c)[0]['last_edited_by'])
    # Only the edited widget's own audit counts toward an editor's rate limit.
    self.assertEqual(self.app.db.one('SELECT COUNT(*) FROM widget_state_audit WHERE message_id IN (?,?)', (b, c))[0], 0)
    rows = self.app.db.all('SELECT message_id,event_kind,code_rev,before_sha256,after_sha256 FROM widget_code_audit '
                           "WHERE code_group_id=? AND event_kind!='link' ORDER BY id", (self.group(src)['id'],))
    old = _sha('<b>v1</b>')
    self.assertEqual([tuple(r) for r in rows], [(src, 'publish', 2, old, sha), (b, 'update', 2, old, sha), (c, 'update', 2, old, sha)])
    self.assertEqual((self.group(src)['bundle_sha256'], self.group(src)['code_rev']), (sha, 2))
    with self.assertRaises(sqlite3.IntegrityError), self.app.db.tx() as conn:
      conn.execute('UPDATE widget_code_audit SET code_rev=9')

  def test_no_agent_turn_without_a_stopped_bot(self):
    src, b, c = self.three()
    count = lambda: self.app.db.one("SELECT COUNT(*) FROM messages WHERE message_kind='widget_action'")[0]
    n = count()
    self.patch(self.actl, src, html='<b>v2</b>')
    self.assertEqual(count(), n)

  def test_who_can_update_every_copy(self):
    src, b, c = self.three()
    # B's controller edits B's code, not the original's.
    for scope in ({}, {'code_scope': 'shared'}):
      self.assertEqual(self.patch(self.bctl, b, 403, html='<b>evil</b>', **scope)['error'], 'shared_code_forbidden')
    self.assertEqual({self.row(m)['bundle_sha256'] for m in (src, b, c)}, {_sha('<b>v1</b>')})
    self.assertEqual({self.row(m)['rev'] for m in (src, b, c)}, {1})
    self.assertEqual(self.code(self.bctl, b, 'detach_all', 403)['error'], 'shared_code_forbidden')
    # A Senator in B who is not in A has code rights in B only.
    self.leave(self.sen, self.a)
    self.assertEqual(self.patch(self.sen, b, 403, html='<b>evil</b>')['error'], 'shared_code_forbidden')
    # State edits, and resending the same code, stay local and stay allowed.
    self.patch(self.bctl, b, public={'n': 1}, html='<b>v1</b>')
    self.assertEqual((self.row(b)['rev'], self.row(src)['rev'], self.row(c)['rev']), (2, 1, 1))
    # The original's editors can publish from any copy they can edit, and so can the Owner.
    self.api(self.bctl, 'PUT', f'messages/{b}/widget/collaborators',
             {'collaborators': [{'principal_id': self.actl.pid, 'effect': 'allow', 'scope': 'code'}]})
    self.patch(self.actl, b, html='<b>v2</b>')
    self.patch(self.o, c, html='<b>v3</b>')
    self.assertEqual({self.row(m)['bundle_sha256'] for m in (src, b, c)}, {_sha('<b>v3</b>')})
    # A state-only collaborator cannot use code_scope at all.
    self.api(self.bctl, 'PUT', f'messages/{b}/widget/collaborators', {'everyone': True})
    self.assertEqual(self.patch(self.both, b, 403, public={}, code_scope='this')['error'], 'collaborator_field_forbidden')
    for bad in ({'code_scope': 'all', 'html': 'x'}, {'code_scope': None, 'html': 'x'}, {'code_scope': 'this', 'public': {}}):
      self.assertEqual(self.patch(self.actl, src, 422, **bad)['error'], 'bad_code_scope')

  def test_without_an_original_every_active_copy_must_be_editable(self):
    for how in ('ended', 'cancelled', 'detached'):
      src, b, c = self.three()
      if how == 'ended':
        self.patch(self.actl, src, ended=True)
      elif how == 'cancelled':
        with self.app.db.tx() as conn:
          conn.execute("UPDATE messages SET state='cancelled' WHERE id=?", (src,))
        self.assertIsNone(self.group(src))
      else:
        self.code(self.actl, src, 'detach')
      self.assertEqual(self.group(b)['lead_message_id'], src if how == 'ended' else None, how)
      # bctl edits B only; sen edits B and C.
      self.assertEqual(self.patch(self.bctl, b, 403, html=f'<b>{how}</b>')['error'], 'shared_code_forbidden', how)
      self.patch(self.sen, b, html=f'<b>{how}</b>')
      self.assertEqual(self.row(c)['bundle_sha256'], _sha(f'<b>{how}</b>'))
      self.assertEqual(self.row(src)['bundle_sha256'], _sha('<b>v1</b>'))
      # An archived copy is not active, so B's controller is now enough.
      self.archive(self.c)
      self.patch(self.bctl, b, html=f'<b>{how}2</b>')
      self.assertEqual(self.row(c)['bundle_sha256'], _sha(f'<b>{how}</b>'))
      self.archive(self.c, 'active')

  def test_this_copy_only_detaches_in_the_same_edit(self):
    src, b, c = self.three()
    self.patch(self.bctl, b, 403, html='<b>mine</b>')
    self.patch(self.bctl, b, html='<b>mine</b>', code_scope='this')
    self.assertIsNone(self.group(b))
    self.assertIsNone(self.state(self.bctl, b)['shared_code'])
    self.assertEqual(self.row(src)['rev'], 1)
    self.patch(self.actl, src, html='<b>v2</b>')
    self.assertEqual((self.row(b)['bundle_sha256'], self.row(c)['bundle_sha256']), (_sha('<b>mine</b>'), _sha('<b>v2</b>')))
    self.assertEqual(self.code(self.bctl, b, 'sync', 409)['error'], 'code_not_shared')
    # A refused edit keeps the link.
    self.assertEqual(self.patch(self.cctl, c, 422, html='<b>x</b>', upload_id=5, code_scope='this')['error'], 'choose_widget_bundle')
    self.assertIsNotNone(self.group(c))
    # On a widget that shares nothing, code_scope changes nothing.
    self.patch(self.bctl, b, html='<b>mine2</b>', code_scope='this')
    self.patch(self.bctl, b, html='<b>mine3</b>', code_scope='shared')

  def test_detach_and_detach_all(self):
    src, b, c = self.three()
    self.assertEqual(self.code(self.both, b, 'detach', 403)['error'], 'code_edit_forbidden')
    self.assertEqual(self.code(self.cctl, b, 'detach', 403)['error'], 'not_member')
    for bad in ({}, {'op': 'x'}, {'op': ['detach']}, {'op': None}):
      self.assertIn(self.api(self.bctl, 'POST', f'messages/{b}/widget/code', bad, 422)['error'], ('bad_widget_code_op',))
    res = self.code(self.bctl, b, 'detach')
    self.assertEqual((res['changed'], res['rev'], res['shared_code'], res['bundle_sha256']),
                     (True, 1, None, _sha('<b>v1</b>')))
    self.assertIsNotNone(self.group(src))
    # One widget left means nothing is shared, so the group goes.
    self.code(self.cctl, c, 'detach')
    self.assertIsNone(self.group(src))
    self.assertEqual(self.app.db.one('SELECT COUNT(*) FROM widget_code_groups WHERE lead_message_id=?', (src,))[0], 0)
    src, b, c = self.three()
    self.code(self.actl, src, 'detach_all')
    self.assertEqual([self.group(m) for m in (src, b, c)], [None] * 3)
    self.assertEqual(self.app.db.one('SELECT COUNT(*) FROM widget_code_links WHERE message_id IN (?,?,?)', (src, b, c))[0], 0)
    self.patch(self.actl, src, html='<b>v2</b>')
    self.assertEqual(self.row(b)['bundle_sha256'], _sha('<b>v1</b>'))

  def test_revisions_and_leases(self):
    src, b, c = self.three()
    self.api(self.bctl, 'POST', f'messages/{b}/widget/lease', {'scope': 'code'})
    self.patch(self.actl, src, html='<b>v2</b>')                 # B's editor cannot hold up A
    self.assertEqual(self.row(b)['bundle_sha256'], _sha('<b>v2</b>'))
    self.assertIsNotNone(self.app.db.one('SELECT 1 FROM widget_edit_leases WHERE message_id=?', (b,)))
    st, res = self.bctl.call('PATCH', f'/api/v1/messages/{b}/widget', {'expected_rev': 1, 'public': {'n': 1}})
    self.assertEqual((st, res['error'], res['current_rev']), (409, 'stale_rev', 2))
    st, res = self.actl.call('PATCH', f'/api/v1/messages/{src}/widget', {'expected_rev': 1, 'html': '<b>v3</b>'})
    self.assertEqual((st, res['error']), (409, 'stale_rev'))
    self.assertEqual(self.row(b)['rev'], 2)
    self.clock.advance(200)
    self.api(self.actl, 'POST', f'messages/{src}/widget/lease', {'scope': 'code'})
    self.assertEqual(self.patch(self.o, src, 409, html='<b>v3</b>')['error'], 'edit_locked')
    self.assertEqual(self.row(c)['bundle_sha256'], _sha('<b>v2</b>'))


  def test_simultaneous_updates_leave_one_winner_everywhere(self):
    src, b, c = self.three()
    self.clock.advance(60)
    results = {}

    def push(name, actor, mid):
      results[name] = actor.call('PATCH', f'/api/v1/messages/{mid}/widget', {'expected_rev': 1, 'html': f'<b>{name}</b>'})[0]

    # Three editors, two of them from different copies, all starting from revision 1.
    threads = [threading.Thread(target=push, args=args) for args in (
      ('one', self.actl, src), ('two', self.sen, b), ('three', self.sen, c))]
    for t in threads:
      t.start()
    for t in threads:
      t.join(30)
    self.assertEqual(sorted(results.values()), [200, 409, 409])
    winner = next(n for n, st in results.items() if st == 200)
    self.assertEqual({(self.row(m)['rev'], self.row(m)['bundle_sha256']) for m in (src, b, c)}, {(2, _sha(f'<b>{winner}</b>'))})
    self.assertEqual(self.group(src)['code_rev'], 2)


class SharedCodeBehindTests(_SharedCodeBase):
  def test_archived_copy_freezes_then_syncs(self):
    src, b, c = self.three()
    self.archive(self.b)
    ev = self.app.events.latest_id()
    self.patch(self.actl, src, html='<b>v2</b>')
    self.assertEqual((self.row(b)['bundle_sha256'], self.row(b)['rev'], self.events_since(ev, b)), (_sha('<b>v1</b>'), 1, []))
    self.code(self.bctl, b, 'sync', 403)
    self.archive(self.b, 'active')
    self.assertTrue(self.state(self.bctl, b)['shared_code']['behind'])
    self.patch(self.bctl, b, public={'n': 1})                    # state still works while behind
    self.assertEqual(self.patch(self.o, b, 409, html='<b>v3</b>')['error'], 'shared_code_behind')
    self.assertEqual(self.link(self.o, b, self.b, 409, controller_principal_id=self.bctl.pid)['error'], 'shared_code_behind')
    self.assertEqual(self.code(self.both, b, 'sync', 403)['error'], 'code_edit_forbidden')
    ev = self.app.events.latest_id()
    res = self.code(self.bctl, b, 'sync')                        # needs rights on this copy only
    self.assertEqual((res['changed'], res['rev'], res['bundle_sha256'], res['shared_code']['behind']),
                     (True, 3, _sha('<b>v2</b>'), False))
    self.assertEqual(len(self.events_since(ev, b)), 1)
    self.assertEqual(self.code(self.bctl, b, 'sync')['changed'], False)
    self.assertEqual(self.row(b)['rev'], 3)
    self.assertEqual(self.row(b)['public_json'], '{"n":1}')

  def test_sync_respects_another_editor(self):
    src, b, c = self.three()
    self.archive(self.b)
    self.patch(self.actl, src, html='<b>v2</b>')
    self.archive(self.b, 'active')
    self.api(self.bctl, 'POST', f'messages/{b}/widget/lease', {'scope': 'code'})
    res = self.code(self.sen, b, 'sync', 409)
    self.assertEqual((res['error'], res['holder']['id']), ('edit_locked', self.bctl.pid))

  def test_ended_copy_keeps_its_snapshot_when_reopened(self):
    src, b, c = self.three()
    self.patch(self.bctl, b, ended=True)
    self.patch(self.actl, src, html='<b>v2</b>')
    self.assertEqual((self.row(b)['bundle_sha256'], self.row(b)['rev']), (_sha('<b>v1</b>'), 2))
    for op in ('sync', 'detach', 'detach_all'):
      self.assertEqual(self.code(self.bctl, b, op, 409)['error'], 'widget_ended')
    ev = self.app.events.latest_id()
    res = self.api(self.bctl, 'POST', f'messages/{b}/widget/reopen', {'expected_rev': 2})
    self.assertEqual((res['bundle_sha256'], res['rev']), (_sha('<b>v1</b>'), 3))
    self.assertEqual(self.row(b)['bundle_sha256'], _sha('<b>v1</b>'))
    self.assertEqual([(e['reopened'], e['bundle_sha256']) for e in self.events_since(ev, b)], [(True, _sha('<b>v1</b>'))])
    self.assertEqual([e['event_kind'] for e in self.api(self.bctl, 'GET', f'messages/{b}/widget/audit')['code_events']], ['link'])
    # It says so until someone who can edit it asks for the new code. State works meanwhile.
    self.assertTrue(self.state(self.bctl, b)['shared_code']['behind'])
    self.patch(self.bctl, b, public={'n': 1})
    self.assertEqual(self.patch(self.o, b, 409, html='<b>v9</b>')['error'], 'shared_code_behind')
    self.assertEqual(self.code(self.both, b, 'sync', 403)['error'], 'code_edit_forbidden')
    self.assertEqual(self.row(b)['bundle_sha256'], _sha('<b>v1</b>'))
    res = self.code(self.bctl, b, 'sync')
    self.assertEqual((res['changed'], res['bundle_sha256'], res['shared_code']['behind']), (True, _sha('<b>v2</b>'), False))
    # Reopened but not synced, it is still active, so the next update reaches it.
    self.patch(self.cctl, c, ended=True)
    self.patch(self.actl, src, html='<b>v3</b>')
    self.api(self.cctl, 'POST', f'messages/{c}/widget/reopen', {'expected_rev': self.row(c)['rev']})
    self.assertEqual(self.row(c)['bundle_sha256'], _sha('<b>v2</b>'))
    self.patch(self.actl, src, html='<b>v4</b>')
    self.assertEqual({self.row(m)['bundle_sha256'] for m in (src, b, c)}, {_sha('<b>v4</b>')})
    self.assertFalse(self.state(self.cctl, c)['shared_code']['behind'])
    # A reopened original resumes its say over shared code.
    self.patch(self.actl, src, ended=True)
    self.api(self.actl, 'POST', f'messages/{src}/widget/reopen', {'expected_rev': self.row(src)['rev']})
    self.assertEqual(self.patch(self.bctl, b, 403, html='<b>x</b>')['error'], 'shared_code_forbidden')


class SharedCodeBotTests(_SharedCodeBase):
  def bot(self, ctrl, mid):
    return self.api(ctrl, 'POST', f'messages/{mid}/widget/bot', {
      'label': 'Dealer', 'scopes': ['read_state', 'write_public', 'consume_actions', 'checkpoint'],
      'delivery_mode': 'bot_strict', 'ttl_seconds': 3600}, 201)['token']

  def test_update_stops_bots_and_wakes_only_their_controllers(self):
    src, b, c = self.three()
    d = self.link(self.o, src, self.c, controller_principal_id=self.cctl.pid)
    tokens = {m: self.bot(who, m) for m, who in ((src, self.actl), (b, self.bctl), (c, self.cctl))}
    act = self.api(self.sen, 'POST', f'messages/{c}/widget/actions', {
      'expected_rev': 1, 'action': 'call', 'payload': {}, 'client_action_id': 'x1'}, 202)
    last, ev = self.app.db.one('SELECT MAX(id) FROM messages')[0], self.app.events.latest_id()
    self.patch(self.actl, src, html='<b>v2</b>')
    for mid, token in tokens.items():
      bc = Client(self.base, origin=None)
      bc.token = token
      self.assertEqual(bc.call('GET', f'/api/v1/messages/{mid}/widget')[0], 401)
      self.assertEqual(self.app.db.one('SELECT revoked_reason FROM widget_bot_tokens WHERE widget_message_id=?', (mid,))[0],
                       'bundle_swapped')
    got = self.events_since(ev, c)
    self.assertEqual((len(got), got[0]['bot'], len(got[0]['rejected_actions'])), (1, None, 1), act)
    wakes = [tuple(r) for r in self.app.db.all(
      "SELECT m.widget_message_id,m.recipient_id,m.body,p.kind,m.sender_id FROM messages m JOIN principals p ON p.id=m.sender_id "
      "WHERE m.id>? AND m.message_kind='widget_action' ORDER BY m.id", (last,))]
    # actl posts in B, so B hears it from actl. C cannot see actl, so C hears it from Lyra. D had no bot.
    self.assertEqual([w[:4] for w in wakes], [
      (b, self.bctl.pid, f'Widget #{b} HTML updated at rev 2', 'agent'),
      (c, self.cctl.pid, f'Widget #{c} HTML updated at rev 2', 'system')])
    self.assertEqual(wakes[0][4], self.actl.pid)
    self.assertEqual(self.row(d)['bundle_sha256'], _sha('<b>v2</b>'))
    self.assertEqual(self.app.db.one("SELECT COUNT(*) FROM message_deliveries d JOIN messages m ON m.id=d.message_id "
                                     "WHERE m.id>? AND d.state='waiting' AND d.recipient_id IN (?,?)",
                                     (last, self.bctl.pid, self.cctl.pid))[0], 2)
    # The woken agent gets a normal delivery from Lyra, with nothing about the other chats.
    self.assertIn('Lyra', json.dumps(self.claim(self.cctl)))

  def test_expired_bot_is_not_a_stopped_bot(self):
    src, b, c = self.three()
    self.bot(self.bctl, b)
    self.clock.advance(4000)
    last = self.app.db.one('SELECT MAX(id) FROM messages')[0]
    self.patch(self.actl, src, html='<b>v2</b>')
    self.assertEqual(self.app.db.one('SELECT revoked_reason FROM widget_bot_tokens WHERE widget_message_id=?', (b,))[0], 'expired')
    self.assertEqual(self.app.db.one("SELECT COUNT(*) FROM messages WHERE id>? AND message_kind='widget_action'", (last,))[0], 0)


class SharedCodeMediaTests(_SharedCodeBase):
  def disk(self):
    root = self.settings.attachments_path
    return {p.relative_to(root).as_posix() for p in root.rglob('*.png')}

  def test_link_clones_images_per_chat(self):
    ids = [self.image(self.actl, n, f'f{n}.png') for n in (1, 2)]
    src, b, c = self.three(media_attachment_ids=ids)
    rows = {m: self.images(m) for m in (src, b, c)}
    self.assertEqual([r[0] for r in rows[src]], ids)
    self.assertEqual({tuple(self.shas(m)) for m in (src, b, c)}, {tuple(self.shas(src))})
    self.assertEqual(len({r[0] for m in rows for r in rows[m]}), 6)
    self.assertEqual(len({r[2] for m in rows for r in rows[m]}), 6)
    # Each chat reads its own image and nobody else's.
    self.assertEqual(self.bctl.call('GET', f'/api/v1/messages/{b}/widget/media/{rows[b][0][0]}')[0], 200)
    self.assertEqual(self.bctl.call('GET', f'/api/v1/messages/{b}/widget/media/{ids[0]}')[0], 404)
    self.assertEqual(self.bctl.call('GET', f'/api/v1/attachments/{ids[0]}')[0], 403)
    self.assertEqual([m['filename'] for m in self.state(self.bctl, b)['media']], ['f1.png', 'f2.png'])
    # Deleting the original file leaves the copies whole.
    root = self.settings.attachments_path
    (root / rows[src][0][2]).unlink()
    self.assertEqual((root / rows[b][0][2]).read_bytes(), _make_png(1))

  def test_images_sent_with_code_reach_copies_that_did_not_change_theirs(self):
    src, b, c = self.three(media_attachment_ids=[self.image(self.actl, 1)])
    mine = self.image(self.bctl, 7)
    self.patch(self.bctl, b, media_attachment_ids=[mine])        # a local change
    self.assertTrue(self.state(self.bctl, b)['shared_code']['media_customized'])
    old_c, ev = self.images(c), self.app.events.latest_id()
    new = [self.image(self.actl, n) for n in (2, 3)]
    self.patch(self.actl, src, html='<b>v2</b>', media_attachment_ids=new)
    self.assertEqual([r[0] for r in self.images(src)], new)
    self.assertEqual([r[0] for r in self.images(b)], [mine])
    self.assertEqual(self.shas(c), self.shas(src))
    fresh = [r[0] for r in self.images(c)]
    self.assertFalse(set(fresh) & ({r[0] for r in old_c} | set(new)))
    self.assertEqual(self.events_since(ev, c)[0]['media_ids'], fresh)
    self.assertEqual(self.events_since(ev, b)[0]['media_ids'], [mine])
    self.assertEqual(self.row(b)['bundle_sha256'], _sha('<b>v2</b>'))
    # Replaced copies are collected by the ordinary orphan sweep.
    with self.app.db.tx() as conn:
      self.app.sweep_orphan_attachments(conn, self.app.now() + 10**6)
    self.assertFalse(self.disk() & {r[2] for r in old_c})
    self.assertLessEqual({r[2] for r in self.images(c)}, self.disk())
    # Resending identical images keeps the copies' ids.
    self.patch(self.actl, src, html='<b>v3</b>', media_attachment_ids=new)
    self.assertEqual([r[0] for r in self.images(c)], fresh)
    # An empty set is shared too.
    self.patch(self.actl, src, html='<b>v4</b>', media_attachment_ids=[])
    self.assertEqual((self.images(c), [r[0] for r in self.images(b)]), ([], [mine]))

  def test_local_images_never_reach_another_chat(self):
    src, b, c = self.three(media_attachment_ids=[self.image(self.actl, 1)])
    shared = self.shas(b)
    self.archive(self.b)
    private = self.image(self.actl, 9, 'alpha-private.png')
    self.patch(self.actl, src, media_attachment_ids=[private])
    self.assertEqual((self.shas(b), self.shas(c), self.row(c)['rev']), (shared, shared, 1))
    # A copy linked now does get what its linker sees, but it must not hand it on to B.
    d = self.link(self.sen, src, self.c)
    self.assertEqual(self.shas(d), self.shas(src))
    self.assertFalse(self.state(self.sen, d)['shared_code']['media_customized'])
    self.patch(self.actl, src, html='<b>v2</b>')
    self.archive(self.b, 'active')
    self.assertEqual(self.code(self.bctl, b, 'sync')['changed'], True)
    self.assertEqual((self.shas(b), self.shas(c)), (shared, shared))
    self.assertEqual(self.shas(d), self.shas(src))               # code-only updates leave images alone

  def test_sync_skips_a_publisher_that_later_changed_its_own_images(self):
    src, b, c = self.three(media_attachment_ids=[self.image(self.actl, 1)])
    self.archive(self.b)
    self.patch(self.actl, src, html='<b>v2</b>', media_attachment_ids=[self.image(self.actl, 2)])
    shared = self.shas(src)
    self.patch(self.actl, src, media_attachment_ids=[self.image(self.actl, 9, 'alpha-private.png')])
    self.archive(self.b, 'active')
    self.code(self.bctl, b, 'sync')
    self.assertEqual((self.shas(b), self.shas(c)), (shared, shared))        # from C, which still has the shared set
    self.archive(self.b)
    self.patch(self.actl, src, html='<b>v3</b>', media_attachment_ids=[self.image(self.actl, 3)])
    for who, mid, n in ((self.actl, src, 8), (self.cctl, c, 7)):
      self.patch(who, mid, media_attachment_ids=[self.image(who, n)])
    self.archive(self.b, 'active')
    self.code(self.bctl, b, 'sync')                                          # nobody holds it any more: code only
    self.assertEqual((self.shas(b), self.row(b)['bundle_sha256']), (shared, _sha('<b>v3</b>')))

  def test_sync_and_reopen_bring_missed_images(self):
    src, b, c = self.three(media_attachment_ids=[self.image(self.actl, 1)])
    self.archive(self.b)
    self.patch(self.cctl, c, ended=True)
    self.patch(self.actl, src, html='<b>v2</b>', media_attachment_ids=[self.image(self.actl, 2)])
    self.patch(self.actl, src, html='<b>v3</b>')
    self.archive(self.b, 'active')
    ev = self.app.events.latest_id()
    self.code(self.bctl, b, 'sync')
    self.assertEqual(self.shas(b), self.shas(src))
    self.assertEqual(self.events_since(ev, b)[0]['media_ids'], [r[0] for r in self.images(b)])
    # A reopened copy keeps its images too, until it syncs.
    kept = self.images(c)
    res = self.api(self.cctl, 'POST', f'messages/{c}/widget/reopen', {'expected_rev': 2})
    self.assertEqual((self.images(c), res['media_ids']), (kept, [r[0] for r in kept]))
    self.assertTrue(self.state(self.cctl, c)['shared_code']['behind'])
    res = self.code(self.cctl, c, 'sync')
    self.assertEqual((self.shas(c), res['media_ids']), (self.shas(src), [r[0] for r in self.images(c)]))
    # Images alone can also leave a copy behind: same code, newer images.
    self.archive(self.b)
    self.patch(self.actl, src, html='<b>v3</b>', code_scope='shared', media_attachment_ids=[self.image(self.actl, 3)])
    self.archive(self.b, 'active')
    self.assertTrue(self.state(self.bctl, b)['shared_code']['behind'])
    self.code(self.bctl, b, 'sync')
    self.assertEqual(self.shas(b), self.shas(src))
    self.assertFalse(self.state(self.bctl, b)['shared_code']['behind'])

  def test_images_only_update_needs_an_explicit_scope(self):
    src, b, c = self.three(media_attachment_ids=[self.image(self.actl, 1)])
    self.patch(self.actl, src, html='<b>v1</b>', media_attachment_ids=[self.image(self.actl, 2)])
    self.assertNotEqual(self.shas(b), self.shas(src))
    self.assertTrue(self.state(self.actl, src)['shared_code']['media_customized'])
    bot = SharedCodeBotTests.bot(self, self.bctl, b)
    self.patch(self.actl, src, html='<b>v1</b>', code_scope='shared', media_attachment_ids=[self.image(self.actl, 3)])
    self.assertEqual((self.shas(b), self.shas(c)), (self.shas(src),) * 2)
    self.assertFalse(self.state(self.actl, src)['shared_code']['media_customized'])
    bc = Client(self.base, origin=None)
    bc.token = bot
    self.assertEqual(bc.call('GET', f'/api/v1/messages/{b}/widget')[0], 200)      # same code, so the bot keeps running

  def test_missing_files_and_rollback(self):
    root = self.settings.attachments_path
    src, b, c = self.three(media_attachment_ids=[self.image(self.actl, 1)])
    self.archive(self.b)
    self.patch(self.actl, src, html='<b>v2</b>', media_attachment_ids=[self.image(self.actl, n) for n in (2, 3)])
    self.archive(self.b, 'active')
    before, disk = self.images(b), self.disk()
    lost = {self.images(m)[-1][2] for m in (src, c)}             # the second of two, after the first was cloned
    for rel in lost:
      (root / rel).unlink()
    self.assertEqual(self.link(self.actl, src, self.b, 410)['error'], 'attachment_gone')
    # A lost image does not block the code, and does not leave the copy behind for good.
    res = self.code(self.bctl, b, 'sync')
    self.assertEqual((res['bundle_sha256'], res['shared_code']['behind'], self.images(b)), (_sha('<b>v2</b>'), False, before))
    self.assertEqual(self.disk(), disk - lost)
    # A failure after cloning removes the new files and every row.
    src, b, c = self.three(media_attachment_ids=[self.image(self.actl, 4)])
    new, rows = self.image(self.actl, 5), {m: (self.row(m), self.images(m)) for m in (src, b, c)}
    disk, ev = self.disk(), self.app.events.latest_id()
    with mock.patch.object(type(self.app), '_wake_widget_controller_in_tx', side_effect=RuntimeError('boom')), \
         mock.patch.object(type(self.app), '_revoke_widget_bot_in_tx', return_value=[]):
      SharedCodeBotTests.bot(self, self.cctl, c)
      ev = self.app.events.latest_id()
      self.patch(self.actl, src, 500, html='<b>v9</b>', media_attachment_ids=[new])
    self.assertEqual(self.disk(), disk)
    self.assertEqual({m: (self.row(m), self.images(m)) for m in (src, b, c)}, rows)
    self.assertEqual((self.group(src)['code_rev'], self.app.events.latest_id()), (1, ev))

  def test_copies_bytes_where_links_are_unavailable(self):
    src = self.publish(media_attachment_ids=[self.image(self.actl, 1)])
    with mock.patch.object(widget_sharing.os, 'link', side_effect=OSError('unsupported')):
      b = self.link(self.actl, src, self.b)
    root = self.settings.attachments_path
    self.assertEqual((root / self.images(b)[0][2]).read_bytes(), _make_png(1))


class SharedCodePrivacyTests(_SharedCodeBase):
  def test_only_code_editors_see_sharing_and_only_readable_chats(self):
    src, b, c = self.three()
    view = self.state(self.actl, src)['shared_code']
    self.assertEqual(view, {
      'code_rev': 1, 'is_original': True, 'behind': False, 'media_customized': False, 'can_update_shared': True,
      'chats': [{'message_id': b, 'conversation_id': self.b['conversation_id'], 'conversation_kind': 'project',
                 'conversation_title': 'Beta ' + self.tag, 'is_original': False, 'active': True, 'behind': False}],
      'hidden_copies': True})
    b_view = self.state(self.bctl, b)
    self.assertEqual(b_view['shared_code'], {
      'code_rev': 1, 'is_original': False, 'behind': False, 'media_customized': False, 'can_update_shared': False,
      'chats': [], 'hidden_copies': True})
    text = json.dumps(b_view)
    for leak in ('Alpha', 'Gamma', f'"conversation_id": {self.a["conversation_id"]}', f'"message_id": {src}', f'"message_id": {c}'):
      self.assertNotIn(leak, text)
    self.assertEqual([x['message_id'] for x in self.state(self.o, src)['shared_code']['chats']], [b, c])
    self.assertFalse(self.state(self.o, src)['shared_code']['hidden_copies'])
    # A member who cannot edit code, a read-all Senator outside the chat, and Guests are told nothing.
    g = _signup_grants(self, self.o, 'p_' + self.tag, project_grants=[dict(project_id=self.a['id'])])
    for viewer in (self.both, self.out, g):
      self.assertNotIn('shared_code', self.state(viewer, src))
      msg = [m for m in self.api(viewer, 'GET', f"conversations/{self.a['conversation_id']}/messages")['messages'] if m['id'] == src][0]
      self.assertNotIn('shared', json.dumps(msg))
    self.assertIsNone(self.state(self.actl, self.publish())['shared_code'])

  def test_history_names_only_people_in_the_chat(self):
    src, b, c = self.three()
    self.patch(self.actl, src, html='<b>v2</b>')
    audit = lambda who, mid: self.api(who, 'GET', f'messages/{mid}/widget/audit')
    kinds = lambda who, mid: [(e['event_kind'], e['change'], e['actor'] and e['actor']['id']) for e in audit(who, mid)['code_events']]
    self.assertEqual(kinds(self.cctl, c), [('update', 'code', None), ('link', 'code', self.o.pid if self.app._is_member(
      self.app.db.conn, self.c['conversation_id'], self.o.pid) else None)])
    self.assertEqual(kinds(self.both, b), [('update', 'code', self.actl.pid)])        # B can see actl
    self.assertEqual(kinds(self.both, src), [])                                       # not that A is used elsewhere
    self.assertEqual([k[0] for k in kinds(self.actl, src)], ['publish', 'link'])
    self.assertEqual(audit(self.cctl, c)['entries'], [])
    self.code(self.actl, src, 'detach_all')
    events = audit(self.cctl, c)['code_events']
    self.assertEqual((events[0]['event_kind'], events[0]['actor']), ('detach', None))
    self.assertNotIn(self.actl.handle, json.dumps(events))
    for e in events:
      self.assertEqual(set(e), {'id', 'message_id', 'rev', 'event_kind', 'change', 'actor', 'created_at'})
    g = _signup_grants(self, self.o, 'h_' + self.tag, project_grants=[dict(project_id=self.b['id'])])
    self.assertEqual([e['event_kind'] for e in audit(g, b)['code_events']], ['update'])

  def test_the_source_of_a_copy_is_never_returned(self):
    src, b, c = self.three()
    self.patch(self.actl, src, html='<b>v2</b>')
    self.assertEqual(self.app.db.one("SELECT source_message_id FROM widget_code_audit WHERE message_id=? AND event_kind='link'", (b,))[0], src)
    self.assertEqual(self.app.db.one('SELECT COUNT(*) FROM widget_code_audit WHERE source_message_id IS NOT NULL AND message_id NOT IN '
                                     "(SELECT message_id FROM widget_code_audit WHERE event_kind='link' AND before_sha256 IS NULL)")[0], 0)
    for who, mid in ((self.bctl, b), (self.o, b), (self.cctl, c), (self.actl, src)):
      for path in (f'messages/{mid}/widget/audit', f'messages/{mid}/widget'):
        self.assertNotIn('source_message', json.dumps(self.api(who, 'GET', path)))
    events = self.api(self.bctl, 'GET', f'messages/{b}/widget/audit')['code_events']
    self.assertEqual({e['message_id'] for e in events}, {b})
    self.assertNotIn('source_message', json.dumps(self.app.events.since(0, limit=100000)))
    self.assertNotIn('source_message', json.dumps(self.mcp(self.bctl, 'widget_audit', {'message_id': b})))

  def test_errors_do_not_describe_other_chats(self):
    src, b, c = self.three()
    for res in (self.patch(self.bctl, b, 403, html='<b>x</b>'), self.code(self.bctl, b, 'detach_all', 403)):
      self.assertEqual(set(res), {'error', 'message'})


class SharedCodeCleanupTests(_SharedCodeBase):
  def sweep(self):
    self.clock.advance(2 * 86400)
    with self.app.db.tx() as c:
      self.app.sweep_widget_uploads(c, self.app.now())
    pid, self.o = self.o.pid, self.owner()                       # the browser session has expired by now
    self.o.pid = pid

  def bundle(self, html):
    sha = _sha(html)
    return (self.settings.attachments_path / bundle_path(sha)).is_file(), \
      self.app.db.one('SELECT 1 FROM widget_bundles WHERE sha256=?', (sha,)) is not None

  def test_retained_code_and_current_code_are_kept(self):
    src, b, c = self.three(html='<b>gc1</b>')
    self.patch(self.actl, src, html='<b>gc2</b>')
    self.sweep()
    self.assertEqual((self.bundle('<b>gc1</b>'), self.bundle('<b>gc2</b>')), ((True, True), (True, True)))
    # A copy that published once has a bound upload of its own; a later update must retire it.
    self.patch(self.sen, c, html='<b>gc3</b>')
    self.patch(self.actl, src, html='<b>gc4</b>')
    self.assertEqual(self.app.db.one('SELECT COUNT(*) FROM widget_uploads WHERE bound_message_id=?', (c,))[0], 0)
    self.sweep()
    self.assertEqual((self.bundle('<b>gc3</b>'), self.bundle('<b>gc4</b>')), ((True, True), (True, True)))
    # Isolate the archived copy's reference from the new history retention guard.
    with self.app.db.tx() as conn:
      conn.execute('DELETE FROM widget_code_revisions WHERE code_group_id=?', (self.group(src)['id'],))
    self.archive(self.b)
    self.patch(self.actl, src, html='<b>gc5</b>')
    self.sweep()
    self.assertEqual((self.bundle('<b>gc4</b>'), self.bundle('<b>gc5</b>')), ((True, True), (True, True)))

  def test_group_reference_alone_keeps_a_bundle(self):
    src, b, c = self.three(html='<b>ref1</b>')
    self.patch(self.actl, src, html='<b>ref2</b>')
    # Every widget moved on, so only the group still names ref2. The sweep must not delete its file, then fail.
    with self.app.db.tx() as conn:
      conn.execute("INSERT OR IGNORE INTO widget_bundles(sha256,storage_path,raw_bytes,gz_bytes,created_at) VALUES(?,?,1,1,?)",
                   ('f' * 64, bundle_path('f' * 64), self.app.now()))
      conn.execute('DELETE FROM widget_code_revisions WHERE code_group_id=?', (self.group(src)['id'],))
      conn.execute('UPDATE widget_states SET bundle_sha256=? WHERE message_id IN (?,?,?)', ('f' * 64, src, b, c))
      conn.execute('UPDATE widget_uploads SET bound_message_id=NULL,expires_at=0 WHERE bound_message_id=?', (src,))
    self.sweep()
    self.assertEqual(self.bundle('<b>ref2</b>'), (True, True))
    self.code(self.o, src, 'detach_all')
    self.sweep()
    self.assertEqual(self.bundle('<b>ref2</b>'), (False, False))

  def test_deleting_widgets_prunes_the_group(self):
    src, b, c = self.three()
    gid = self.group(src)['id']
    with self.app.db.tx() as conn:
      conn.execute('DELETE FROM widget_states WHERE message_id=?', (src,))
    self.assertEqual((self.group(b)['id'], self.group(b)['lead_message_id']), (gid, None))
    with self.app.db.tx() as conn:
      conn.execute('DELETE FROM widget_states WHERE message_id=?', (b,))
    self.assertIsNone(self.group(c))
    self.assertIsNone(self.app.db.one('SELECT 1 FROM widget_code_groups WHERE id=?', (gid,)))
    self.assertEqual(self.app.db.all('PRAGMA foreign_key_check'), [])


class SharedCodeMcpTests(_SharedCodeBase):
  def test_agents_link_update_detach_and_sync(self):
    tools = {t['name']: t['inputSchema'] for t in MCP_TOOLS}
    self.assertEqual(tools['widget_send']['required'], ['conversation_id'])
    self.assertEqual(tools['widget_state']['properties']['code_scope']['enum'], ['shared', 'this'])
    self.assertEqual(tools['widget_code']['properties']['op']['enum'], ['detach', 'detach_all', 'sync'])
    src = self.publish()
    err, res = self.mcp(self.actl, 'widget_send', {'conversation_id': self.b['conversation_id'], 'link_widget_message_id': src,
                                                   'controller_principal_id': self.bctl.pid})
    self.assertFalse(err, res)
    b = res['message']['id']
    c = self.link(self.o, src, self.c, controller_principal_id=self.cctl.pid)
    err, res = self.mcp(self.bctl, 'widget_state', {'message_id': b, 'expected_rev': 1, 'html': '<b>x</b>'})
    self.assertEqual((err, res['error']), (True, 'shared_code_forbidden'))
    self.assertFalse(self.mcp(self.actl, 'widget_state', {'message_id': src, 'expected_rev': 1, 'html': '<b>v2</b>',
                                                         'code_scope': 'shared'})[0])
    err, res = self.mcp(self.bctl, 'widget_state', {'message_id': b})
    self.assertEqual((res['bundle_sha256'], res['shared_code']['code_rev']), (_sha('<b>v2</b>'), 2))
    err, res = self.mcp(self.bctl, 'widget_code', {'message_id': b, 'op': 'sync'})
    self.assertEqual((err, res['changed']), (False, False))
    err, res = self.mcp(self.bctl, 'widget_code', {'message_id': b, 'op': 'detach'})
    self.assertEqual((err, res['shared_code']), (False, None))
    self.assertIsNotNone(self.group(c))
    # Sending without a bundle still names what is missing.
    err, res = self.mcp(self.actl, 'widget_send', {'conversation_id': self.a['conversation_id']})
    self.assertEqual((err, res['error']), (True, 'bad_widget_mode'))


class SharedCodeSchemaTests(_SharedCodeBase):
  def run_script(self, *args):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
      rc = load_script('downgrade_v63').main([str(a) for a in args])
    return rc, out.getvalue(), err.getvalue()

  @staticmethod
  def schema(conn):
    # Without white space: a column that was dropped and added again sits on another line.
    return {(*r[:3], ''.join(r[3].split())) for r in conn.execute(
      "SELECT type,name,tbl_name,sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'")}

  def test_v64_backup_and_downgrade_v63(self):
    self.assertEqual(SCHEMA_VERSION, 80)
    names = ('widget_code_groups', 'widget_code_links', 'widget_code_audit')
    self.assertEqual(backup.TABLES[-11:-8], names)
    script = TESTS.parents[1] / 'scripts/downgrade_v63.py'
    if os.name == 'posix':
      self.assertTrue(stat.S_IMODE(script.stat().st_mode) & 0o100)         # a checkout's umask may drop the rest
    src, b, c = self.three(media_attachment_ids=[self.image(self.actl, 1)])
    self.patch(self.actl, src, html='<b>v2</b>')
    with tempfile.TemporaryDirectory() as tmp:
      tmp = Path(tmp)
      snap, copy, empty = tmp / 'snap.sqlite', tmp / 'copy.sqlite', tmp / 'empty.sqlite'
      backup.backup(self.settings.db_path, snap)
      counts = backup.row_counts(snap)
      self.assertGreaterEqual(counts['widget_code_links'], 3)
      backup.restore(snap, copy)

      # Empty: --yes alone is enough. The result matches a v63 database and upgrades again, twice.
      def to_v64(path):
        with redirect_stdout(io.StringIO()):
          opts = ['--force', '--export', str(path) + '.history'] if path != empty else []
          self.assertEqual(load_script('downgrade_v79').main([str(path), '--yes']), 0)
          self.assertEqual(load_script('downgrade_v78').main([str(path), '--yes']), 0)
          self.assertEqual(load_script('downgrade_v77').main([str(path), '--yes']), 0)
          self.assertEqual(load_script('downgrade_v76').main([str(path), '--yes']), 0)
          self.assertEqual(load_script('downgrade_v75').main([str(path), '--yes']), 0)
          self.assertEqual(load_script('downgrade_v74').main([str(path), '--yes']), 0)
          self.assertEqual(load_script('downgrade_v73').main([str(path), '--yes']), 0)
          self.assertEqual(load_script('downgrade_v72').main([str(path), '--yes']), 0)
          self.assertEqual(load_script('downgrade_v71').main([str(path), '--yes', *opts]), 0)
          self.assertEqual(load_script('downgrade_v70').main([str(path), '--yes']), 0)
          self.assertEqual(load_script('downgrade_v69').main([str(path), '--yes']), 0)
          self.assertEqual(load_script('downgrade_v68').main([str(path), '--yes']), 0)
          self.assertEqual(load_script('downgrade_v67').main([str(path), '--yes']), 0)
          self.assertEqual(load_script('downgrade_v66').main([str(path), '--yes']), 0)
          self.assertEqual(load_script('downgrade_v65').main([str(path), '--yes']), 0)
          self.assertEqual(load_script('downgrade_v64').main([str(path), '--yes']), 0)
        with closing(sqlite3.connect(path)) as raw:
          return self.schema(raw)

      with closing(Database(empty)) as db:
        current = self.schema(db.conn)
      v64 = to_v64(empty)
      self.assertEqual(to_v64(copy), v64)
      counts = backup.row_counts(copy)
      for _ in range(2):
        rc, out, _err = self.run_script(empty)
        self.assertEqual((rc, 'Dry run' in out), (0, True))
        self.assertEqual(self.run_script(empty, '--yes')[0], 0)
        with closing(sqlite3.connect(empty)) as raw:
          self.assertEqual({row for row in v64 if not row[1].startswith(('widget_code', 'ix_widget_code', 'sqlite_autoindex_widget_code'))},
                           self.schema(raw))
          self.assertEqual(raw.execute('PRAGMA user_version').fetchone()[0], 63)
        self.assertEqual(self.run_script(empty, '--yes')[0], 2)             # already v63
        with closing(Database(empty)) as db:
          self.assertEqual((db._version(), db.one('PRAGMA user_version')[0]), (80, 80))
          self.assertEqual(self.schema(db.conn), current)
        self.assertEqual(to_v64(empty), v64)
      with closing(Database(empty)):
        pass
      as_v63(empty)
      with closing(Database(empty)) as db:
        self.assertEqual(self.schema(db.conn), current)
        db._migrate_v64()                                                  # safe to run again
        self.assertEqual(self.schema(db.conn), current)

      # Populated: refuse without an export, then keep every widget row and its code.
      export = tmp / 'shared.json'
      rc, out, _err = self.run_script(copy, '--dry-run')
      self.assertIn(f"widget_code_links: {counts['widget_code_links']}", out)
      for args in (('--yes',), ('--yes', '--force'), ('--yes', '--export', export)):
        self.assertEqual(self.run_script(copy, *args)[0], 2)
      self.assertFalse(export.exists())
      self.assertEqual(backup.row_counts(copy), counts)
      self.assertEqual(self.run_script(copy, '--yes', '--force', '--export', export)[0], 0)
      if os.name == 'posix':
        self.assertEqual(stat.S_IMODE(export.stat().st_mode), 0o600)
      saved = json.loads(export.read_text('utf-8'))
      self.assertEqual((saved['schema_version'], [len(saved[n]) for n in names]), (64, [counts[n] for n in names]))
      self.assertEqual({r['message_id']: r['source_message_id'] for r in saved['widget_code_audit'] if r['event_kind'] == 'link'
                        and r['message_id'] in (src, b, c)}, {src: None, b: src, c: src})
      after = backup.row_counts(copy)
      self.assertEqual(after, {k: v for k, v in counts.items() if k not in names})
      with closing(sqlite3.connect(copy)) as raw:
        self.assertEqual(raw.execute('PRAGMA foreign_key_check').fetchall(), [])
        self.assertEqual({r[0] for r in raw.execute('SELECT bundle_sha256 FROM widget_states WHERE message_id IN (?,?,?)', (src, b, c))},
                         {_sha('<b>v2</b>')})
        # No trigger is left behind to break message updates on v63.
        raw.execute("UPDATE messages SET state='cancelled' WHERE id=?", (b,))
        raw.rollback()
      self.assertEqual(self.run_script(copy, '--yes', '--force', '--export', tmp / 'x.json')[0], 2)
      with closing(Database(copy)) as db:
        self.assertEqual((db._version(), db.one('SELECT COUNT(*) FROM widget_code_links')[0]), (80, 0))
        self.assertEqual((db.all('PRAGMA foreign_key_check'), db.one('PRAGMA integrity_check')[0]), ([], 'ok'))
        self.assertEqual(self.schema(db.conn), current)
      # An existing export is never overwritten.
      backup.restore(snap, tmp / 'again.sqlite')
      to_v64(tmp / 'again.sqlite')
      self.assertEqual(self.run_script(tmp / 'again.sqlite', '--yes', '--force', '--export', export)[0], 2)
      self.assertEqual(backup.row_counts(tmp / 'again.sqlite'), counts)


if __name__ == '__main__':
  import unittest
  unittest.main()
