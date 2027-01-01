"""Task #456: static widgets in a chat's Widgets list (schema v66, rights, listing, events, MCP, downgrade_v65)."""
from contextlib import closing, redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import sqlite3
import stat
import sys
import tempfile
import unittest
from unittest import mock

TESTS = Path(__file__).resolve().parent
for path in (TESTS, TESTS.parent):
  if str(path) not in sys.path:
    sys.path.insert(0, str(path))

from lyra_server import backup  # noqa: E402
from lyra_server.db import Database, SCHEMA_VERSION  # noqa: E402
from lyra_server.web import GUEST_API, GUEST_SHELL_API, WIDGET_BOT_API, h_widget_quick_list  # noqa: E402
from schema_fixtures import as_v65  # noqa: E402
from test_billing import load_script  # noqa: E402
from test_guest_federation_b1 import _read_sse_until  # noqa: E402
from test_server import Client  # noqa: E402
from test_task365_guest_matrix import _signup_grants  # noqa: E402
from test_task381_backend import _Task381Base  # noqa: E402


class _QuickListBase(_Task381Base):
  def setUp(self):
    super().setUp()
    limits = mock.patch.object(self.app, '_check_widget_upload_limits')           # these tests send more than six a minute
    limits.start(), self.addCleanup(limits.stop)
    self.clock.advance(3601)
    self.o = self.owner()
    self.tag = self._testMethodName[-12:]                                        # one server for the class, so names must differ
    self.ann, self.ben, self.eve = (self.agent(self.o, f'{n}_{self.tag}') for n in ('ann', 'ben', 'eve'))
    self.project = self.api(self.o, 'POST', 'projects', {'name': f'Lab {self.tag}', 'member_ids': [self.ann.pid, self.ben.pid]})['project']
    self.cid = self.project['conversation_id']

  def guest(self, name, *projects):
    return _signup_grants(self, self.o, f'{name}_{self.tag}', project_ids=list(projects) or [self.project['id']])

  def static(self, title='Chart', who=None, cid=None, **extra):
    return self.api(who or self.ann, 'POST', f'conversations/{cid or self.cid}/widgets', {
      'html': f'<p>{title}</p>', 'mode': 'static', 'title': title, 'summary': title, **extra}, 201)['message']['id']

  def live(self, title='Game', who=None):
    who = who or self.ann
    return self._send_widget(who, self.cid, title, controller=who.pid)['message']['id']

  def put(self, who, mid, listed, code=200):
    status, body = who.call('POST', f'/api/v1/messages/{mid}/widget/quick-list', {'listed': listed})
    self.assertEqual(status, code, body)
    return body

  def shown(self, who=None, cid=None, query='mode=all&listed=1'):
    out = self.api(who or self.o, 'GET', f'conversations/{cid or self.cid}/widgets?limit=20&{query}')
    return [w['message_id'] for w in out['widgets']]


class QuickListTests(_QuickListBase):
  def test_only_chosen_static_widgets_are_listed_after_the_live_ones(self):
    game, chart, plan, chess = self.live('Game'), self.static('Chart'), self.static('Plan'), self.live('Chess')
    noise = [self.static(f'Noise {i}') for i in range(3)]
    self.assertEqual(self.shown(), [chess, game])
    self.assertEqual(self.put(self.o, chart, True), {'ok': True, 'changed': True, 'message_id': chart,
                                                     'conversation_id': self.cid, 'quick_listed': True})
    self.put(self.ben, plan, True)
    self.assertEqual(self.shown(), [chess, game, plan, chart])                     # each kind newest first
    self.assertEqual(self.shown(query='mode=static&listed=1'), [plan, chart])
    # Everything that worked before the list did still returns every widget, in the same order.
    every = sorted([game, chart, plan, chess, *noise], reverse=True)
    self.assertEqual(self.shown(query='mode=all'), every)
    self.assertEqual(self.shown(query='mode=all&listed=0'), every)
    self.assertEqual(self.shown(query='mode=static'), [m for m in every if m not in (game, chess)])
    self.assertEqual(self.shown(query=''), [chess, game])
    self.assertEqual(self.shown(query='listed=1'), [chess, game])
    # Pages and totals: the live ones come first even when a page boundary splits a kind.
    pages = [self.api(self.o, 'GET', f'conversations/{self.cid}/widgets?limit=3&mode=all&listed=1&page={n}') for n in (1, 2, 3)]
    self.assertEqual([[w['message_id'] for w in p['widgets']] for p in pages], [[chess, game, plan], [chart], []])
    self.assertEqual([(p['total_count'], p['total_pages'], p['live_count'], p['has_more']) for p in pages],
                     [(4, 2, 2, True), (4, 2, 2, False), (4, 2, 2, False)])
    self.assertNotIn('live_count', self.api(self.o, 'GET', f'conversations/{self.cid}/widgets?mode=all'))
    row = pages[0]['widgets'][2]
    self.assertEqual((row['mode'], row['quick_listed'], row['can_quick_list']), ('static', True, True))
    self.assertEqual((pages[0]['widgets'][0]['quick_listed'], pages[0]['widgets'][0]['can_quick_list']), (False, False))
    # Ended live widgets leave, also from this list, unless asked for. An empty chat has a live count too.
    self.api(self.ann, 'PATCH', f'messages/{chess}/widget', {'expected_rev': 1, 'ended': True})
    self.assertEqual(self.shown(), [game, plan, chart])
    self.assertEqual(self.shown(query='mode=all&listed=1&active=0'), [chess, game, plan, chart])
    self.assertFalse(self.put(self.o, chart, False)['quick_listed'])
    self.assertEqual(self.shown(), [game, plan])
    empty = self.api(self.o, 'POST', 'projects', {'name': f'Empty {self.tag}', 'member_ids': [self.ann.pid]})['project']['conversation_id']
    out = self.api(self.o, 'GET', f'conversations/{empty}/widgets?mode=all&listed=1')
    self.assertEqual((out['widgets'], out['total_count'], out['live_count']), ([], 0, 0))
    for bad in ('listed=2', 'listed=', 'listed=true', 'listed=1&listed=1'):
      self.assertEqual(self.o.call('GET', f'/api/v1/conversations/{self.cid}/widgets?{bad}')[0], 422, bad)

  def test_who_may_choose(self):
    chart = self.static('Chart')
    guest = self.guest('gus')
    self.api(self.o, 'PATCH', f'admin/guests/{guest.pid}', {'api_ceiling': 'read_post'})
    token = Client(self.base)
    token.token = self.api(guest, 'PATCH', 'me/guest-token', {'enabled': True})['token']
    for handlers in (GUEST_API, GUEST_SHELL_API, WIDGET_BOT_API):
      self.assertNotIn(h_widget_quick_list, handlers)
    watcher = self.agent(self.o, f'watch_{self.tag}')                                     # reads every chat, belongs to none
    self.api(self.o, 'POST', 'senate/senators', {'principal_id': watcher.pid})
    self.api(watcher, 'POST', 'checkin', {'connector': 'mcp'})
    self.api(self.o, 'PATCH', f'admin/principals/{watcher.pid}', {'mcp_read_all': True})
    game = self.live()
    bot = Client(self.base)
    bot.token = self.api(self.ann, 'POST', f'messages/{game}/widget/bot', {
      'label': 'B', 'scopes': ['read_state', 'write_public'], 'ttl_seconds': 3600}, 201)['token']
    can = {}
    for name, who in (('owner', self.o), ('author', self.ann), ('member', self.ben), ('watcher', watcher), ('guest', guest)):
      state = self.api(who, 'GET', f'messages/{chart}/widget')
      msgs = self.api(who, 'GET', f'conversations/{self.cid}/messages')['messages']
      view = next(m for m in msgs if m['id'] == chart)['widget']
      self.assertEqual((state['quick_listed'], view['quick_listed'], state['can_quick_list']), (False, False, view['can_quick_list']), name)
      can[name] = state['can_quick_list']
      live = next(m for m in msgs if m['id'] == game)['widget']
      self.assertEqual((live['quick_listed'], live['can_quick_list'], self.api(who, 'GET', f'messages/{game}/widget')['can_quick_list']),
                       (False, False, False), name)
    self.assertEqual(can, {'owner': True, 'author': True, 'member': True, 'watcher': False, 'guest': False})
    for who, code in ((self.eve, 403), (watcher, 403), (guest, 403), (token, 403), (bot, 403), (Client(self.base), 401)):
      status, body = who.call('POST', f'/api/v1/messages/{chart}/widget/quick-list', {'listed': True})
      self.assertIn(status, (code, 401) if who in (token, bot) else (code,), body)
    self.assertEqual(self.put(self.eve, chart, True, 403)['error'], 'not_member')
    with self.assertRaises(Exception) as err:                                    # not only at the door
      self.app.set_widget_quick_listed(self.app.db.one('SELECT * FROM principals WHERE id=?', (guest.pid,)), chart, {'listed': True})
    self.assertEqual((err.exception.status, err.exception.code), (403, 'quick_list_forbidden'))
    self.assertEqual(self.shown(), [game])
    # A Guest sees the list. A removed member can no longer change it.
    self.put(self.ben, chart, True)
    self.assertEqual(self.shown(guest), [game, chart])
    self.assertFalse(any(w['can_quick_list'] for w in self.api(guest, 'GET', f'conversations/{self.cid}/widgets?mode=all&listed=1')['widgets']))
    self.api(self.o, 'PATCH', f"projects/{self.project['id']}", {'member_ids': [self.ann.pid]})
    self.assertEqual(self.put(self.ben, chart, False, 403)['error'], 'not_member')
    # Two Guests' private chat: the Owner is not in it. The Owner's own chat with a Guest is fine.
    other = self.guest('gil')
    self.api(guest, 'POST', 'messages', {'to': self._handle(other), 'body': 'hi'})
    self.api(self.o, 'POST', 'messages', {'to': self._handle(guest), 'body': 'hi'})
    dms = {c['id'] for c in self.api(guest, 'GET', 'conversations')['conversations'] if c['kind'] == 'human_dm'}
    mine = {c['id'] for c in self.api(self.o, 'GET', 'conversations')['conversations'] if c['kind'] == 'human_dm'}
    private = self.static('Private', guest, (dms - mine).pop())
    self.assertEqual(self.put(self.o, private, True, 403)['error'], 'not_member')
    ours = self.static('Ours', guest, (dms & mine).pop())
    before = self.app.events.latest_id()
    self.assertTrue(self.put(self.o, ours, True)['changed'])
    event = [e['payload'] for e in self.app.events.since(before) if e['type'] == 'widget'][-1]
    self.assertEqual((event['conversation_kind'], sorted(event['member_ids'])), ('human_dm', sorted([self.app.owner_principal()['id'], guest.pid])))

  def test_refusals_and_repeats(self):
    chart, game = self.static('Chart'), self.live()
    path = f'/api/v1/messages/{chart}/widget/quick-list'
    for bad in ({}, {'listed': 1}, {'listed': 'true'}, {'listed': None}, {'listed': True, 'x': 1}, []):
      self.assertIn(self.o.call('POST', path, bad)[0], (400, 422), bad)
    self.assertEqual(self.put(self.o, game, True, 422)['error'], 'static_widgets_only')
    self.assertEqual(self.put(self.o, 999999, True, 404)['error'], 'no_widget')
    text = self.api(self.o, 'POST', f'conversations/{self.cid}/messages', {'body': 'x'})['message']['id']
    self.assertEqual(self.put(self.o, text, True, 404)['error'], 'no_widget')
    gone = self.static('Gone')
    with self.app.db.tx() as c:
      c.execute("UPDATE messages SET state='cancelled' WHERE id=?", (gone,))
    self.assertEqual(self.put(self.o, gone, True, 404)['error'], 'no_widget')
    before, state = self.app.events.latest_id(), self.api(self.o, 'GET', f'messages/{chart}/widget')
    self.assertFalse(self.put(self.o, chart, False)['changed'])                  # it was not in the list
    self.assertEqual(self.app.events.latest_id(), before)
    self.put(self.o, chart, True)
    self.assertFalse(self.put(self.ann, chart, True)['changed'])
    self.assertEqual(len([e for e in self.app.events.since(before) if e['type'] == 'widget']), 1)
    # Nothing else about the widget moves: not its rev, its times, its author or its history.
    after = self.api(self.o, 'GET', f'messages/{chart}/widget')
    self.assertEqual({k for k in after if after[k] != state[k]}, {'quick_listed'})
    self.assertEqual(self.api(self.o, 'GET', f'messages/{chart}/widget/audit')['entries'], [])
    # New code keeps it in the list.
    self.api(self.ann, 'PATCH', f'messages/{chart}/widget', {'expected_rev': 1, 'html': '<p>v2</p>', 'summary': 'v2'})
    self.assertTrue(self.api(self.o, 'GET', f'messages/{chart}/widget')['quick_listed'])
    # 30 changes a minute for each person. A repeat that changes nothing is free, and names have their own limit.
    self.clock.advance(61)
    for i in range(30):
      self.assertTrue(self.put(self.o, chart, bool(i % 2))['changed'])
    self.assertFalse(self.put(self.o, chart, True)['changed'])
    limited = self.put(self.o, chart, False, 429)
    self.assertEqual((limited['error'], limited['retry_after'] > 0), ('quick_list_rate', True))
    self.api(self.o, 'PUT', f'messages/{chart}/widget/name', {'name': 'Named'})
    self.put(self.ann, chart, False)
    self.clock.advance(61)
    self.assertTrue(self.put(self.o, chart, True)['changed'])

  def test_event_reaches_members_and_guests_who_can_read_the_chat(self):
    chart = self.static('Secret title')
    clients = {'inside': self.guest('gin'),
               'outside': self.guest('gout', self.api(self.o, 'POST', 'projects', {'name': 'Other'})['project']['id'])}
    seen = {}
    for name, guest in clients.items():
      self.api(self.o, 'PATCH', f'admin/guests/{guest.pid}', {'api_ceiling': 'read_post'})
      token = self.api(guest, 'PATCH', 'me/guest-token', {'enabled': True})['token']
      since = self.app.events.latest_id()
      conn, resp = self._open_sse('/api/v1/events?resume=2', {'Authorization': 'Bearer ' + token})
      try:
        _read_sse_until(resp, lambda evs: any(e.get('event') == 'replay_end' for e in evs), timeout=2.0)
        self.put(self.o, chart, name == 'inside')
        got = _read_sse_until(resp, lambda evs: any(e.get('event') == 'widget' for e in evs), timeout=3.0 if name == 'inside' else 1.0)
        seen[name] = [json.loads(e['data']) for e in got if e.get('event') == 'widget']
      finally:
        resp.close(), conn.close()
      payload = [e['payload'] for e in self.app.events.since(since) if e['type'] == 'widget']
      self.assertEqual(payload, [{'conversation_id': self.cid, 'message_id': chart, 'rev': 1, 'ended': False,
                                  'quick_listed': name == 'inside'}])
    self.assertEqual([(e['message_id'], e['quick_listed']) for e in seen['inside']], [(chart, True)])
    self.assertEqual(seen['outside'], [])

  def test_listed_from_the_start_and_through_mcp(self):
    first = self.static('First', quick_listed=True, client_msg_id='k1')
    self.assertEqual(self.shown(), [first])
    self.put(self.o, first, False)
    again = self.api(self.ann, 'POST', f'conversations/{self.cid}/widgets', {
      'html': '<p>First</p>', 'mode': 'static', 'title': 'First', 'summary': 'First', 'quick_listed': True, 'client_msg_id': 'k1'}, 201)
    self.assertTrue(again['duplicate'])                                          # a retry finds it, and lists nothing again
    self.assertEqual(self.shown(), [])
    guest = self.guest('mak')
    base = {'html': '<p>x</p>', 'title': 'x', 'summary': 'x'}
    for who, extra, want in ((self.ann, dict(mode='static', quick_listed=1), 422), (self.ann, dict(mode='live', quick_listed=True), 422),
                             (guest, dict(mode='static', quick_listed=True), 403), (self.ann, dict(mode='live', quick_listed=False), 201),
                             (guest, dict(mode='static', quick_listed=False), 201)):
      status, body = who.call('POST', f'/api/v1/conversations/{self.cid}/widgets', {**base, **extra})
      self.assertEqual(status, want, (extra, body))
    kind, sent = self._mcp(self.ann, 'widget_send', {'conversation_id': self.cid, 'mode': 'static', **base, 'quick_listed': True})
    self.assertEqual(kind, 'ok', sent)
    mid = sent['message']['id']
    kind, out = self._mcp(self.ben, 'widget_list', {'conversation_id': self.cid, 'mode': 'all', 'listed': True})
    self.assertEqual((kind, [w['mode'] for w in out['widgets']], out['widgets'][-1]['message_id'], out['live_count']),
                     ('ok', ['live', 'static'], mid, 1))
    self.assertEqual(self._mcp(self.ben, 'widget_list', {'conversation_id': self.cid, 'listed': 'yes'})[0], 'rpc_error')
    # A copy in another chat is chosen there, not here.
    lab2 = self.api(self.o, 'POST', 'projects', {'name': f'Copy {self.tag}', 'member_ids': [self.ann.pid]})['project']['conversation_id']
    copies = [self.api(self.ann, 'POST', f'conversations/{lab2}/widgets', {'link_widget_message_id': mid, **extra}, 201)['message']['id']
              for extra in ({}, {'quick_listed': True})]
    self.assertEqual(self.shown(cid=lab2), copies[1:])
    self.put(self.ann, copies[0], True)
    self.put(self.ann, mid, False)
    self.assertEqual((self.shown(cid=lab2), mid in self.shown()), (copies[::-1], False))
    game = self.live('Linked')
    status, body = self.ann.call('POST', f'/api/v1/conversations/{lab2}/widgets', {'link_widget_message_id': game, 'quick_listed': True})
    self.assertEqual((status, body['error']), (422, 'static_widgets_only'))


class QuickListSchemaTests(_QuickListBase):
  def script(self, *args):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
      code = load_script('downgrade_v65').main([str(a) for a in args])
    return code, out.getvalue(), err.getvalue()

  def to_v66(self, path):
    with redirect_stdout(io.StringIO()):
      self.assertEqual(load_script('downgrade_v79').main([str(path), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v78').main([str(path), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v77').main([str(path), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v76').main([str(path), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v75').main([str(path), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v74').main([str(path), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v73').main([str(path), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v72').main([str(path), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v71').main([str(path), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v70').main([str(path), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v69').main([str(path), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v68').main([str(path), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v67').main([str(path), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v66').main([str(path), '--yes']), 0)

  @staticmethod
  def shape(conn):
    """Columns with their types and defaults, and every other object. The text of a column added later differs only in white space."""
    return {(*r[:3], ''.join(r[3].split())) for r in conn.execute(
      "SELECT type,name,tbl_name,sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'")}

  def test_migration_and_downgrade(self):
    self.assertEqual(SCHEMA_VERSION, 80)
    script = Path(__file__).resolve().parents[2] / 'scripts/downgrade_v65.py'
    if os.name == 'posix':
      self.assertTrue(stat.S_IMODE(script.stat().st_mode) & 0o100)
    kept, plain = self.static('Kept'), self.static('Plain')
    self.live()
    self.put(self.o, kept, True)
    with tempfile.TemporaryDirectory() as tmp:
      tmp = Path(tmp)
      snap, copy, empty, fixture = (tmp / f'{n}.sqlite' for n in ('snap', 'copy', 'empty', 'fixture'))
      backup.backup(self.settings.db_path, snap)
      backup.restore(snap, copy)
      self.to_v66(copy)
      counts = backup.row_counts(copy)
      with closing(Database(empty)) as db:
        current = self.shape(db.conn)
      # Nobody chose anything: --yes is enough. Down and up twice, and the schema is the same each time.
      down = None
      for _ in range(2):
        self.to_v66(empty)
        code, out, _err = self.script(empty)
        self.assertEqual((code, 'list: 0' in out, 'Dry run' in out), (0, True, True))
        self.assertEqual(self.script(empty, '--yes')[0], 0)
        with closing(sqlite3.connect(empty)) as raw:
          self.assertNotIn('quick_listed', {r[1] for r in raw.execute('PRAGMA table_info(widget_states)')})
          self.assertEqual((raw.execute('PRAGMA user_version').fetchone()[0],
                            raw.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0]), (65, '65'))
          self.assertIn(down, (None, self.shape(raw)))
          down = self.shape(raw)
        self.assertEqual(self.script(empty, '--yes')[0], 2)                      # already v65
        with closing(Database(empty)) as db:
          self.assertEqual((db._version(), db.one('PRAGMA user_version')[0], self.shape(db.conn)), (80, 80, current))
          db._migrate_v66(), db._migrate_v67(), db._migrate_v68(), db._migrate_v69(), db._migrate_v70(), db._migrate_v71(), db._migrate_v72(), db._migrate_v73(), db._migrate_v74()
          db._migrate_v75()
          db._migrate_v76()
          db._migrate_v77()
          db._migrate_v78()
          db._migrate_v79()                # safe to run again
          db._migrate_v80()
          self.assertEqual(self.shape(db.conn), current)
      with closing(Database(fixture)):
        pass
      as_v65(fixture)
      with closing(sqlite3.connect(fixture)) as raw:
        self.assertEqual(self.shape(raw), down)
      # Somebody chose: refuse without an export, and leave the file as it was.
      export = tmp / 'list.json'
      self.assertIn('list: 1', self.script(copy, '--dry-run')[1])
      raw_bytes = copy.read_bytes()
      for args in (('--yes',), ('--yes', '--force'), ('--yes', '--export', export)):
        self.assertEqual(self.script(copy, *args)[0], 2)
      self.assertEqual((export.exists(), copy.read_bytes()), (False, raw_bytes))
      self.assertEqual(self.script(copy, '--yes', '--force', '--export', export)[0], 0)
      if os.name == 'posix':
        self.assertEqual(stat.S_IMODE(export.stat().st_mode), 0o600)
      self.assertEqual(json.loads(export.read_text('utf-8')),
                       {'schema_version': 66, 'quick_listed_widgets': [{'message_id': kept, 'conversation_id': self.cid}]})
      self.assertEqual(backup.row_counts(copy), counts)
      with closing(sqlite3.connect(copy)) as raw:
        raw.execute('PRAGMA foreign_keys=ON')
        self.assertEqual((raw.execute('PRAGMA foreign_key_check').fetchall(), raw.execute('PRAGMA integrity_check').fetchone()[0]), ([], 'ok'))
        with closing(sqlite3.connect(snap)) as old:                              # every other column of every widget is the same
          cols = ','.join(r[1] for r in raw.execute('PRAGMA table_info(widget_states)'))
          query = f'SELECT {cols} FROM widget_states ORDER BY 1'
          self.assertEqual(raw.execute(query).fetchall(), old.execute(query).fetchall())
      with closing(Database(copy)) as db:
        self.assertEqual((db._version(), self.shape(db.conn)), (80, current))
        self.assertEqual([r[0] for r in db.all('SELECT quick_listed FROM widget_states WHERE message_id IN (?,?)', (kept, plain))], [0, 0])
        self.assertEqual((db.all('PRAGMA foreign_key_check'), db.one('PRAGMA integrity_check')[0]), ([], 'ok'))
        with self.assertRaises(sqlite3.IntegrityError), db.tx() as c:
          c.execute('UPDATE widget_states SET quick_listed=2')
      backup.restore(snap, tmp / 'again.sqlite')
      self.to_v66(tmp / 'again.sqlite')
      self.assertEqual(self.script(tmp / 'again.sqlite', '--yes', '--force', '--export', export)[0], 2)   # never overwrites
      self.assertEqual(self.script(tmp / 'missing.sqlite', '--yes')[0], 2)


if __name__ == '__main__':
  unittest.main()
