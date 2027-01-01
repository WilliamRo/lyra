"""Task #437: records and reactions for any widget, and the settings for idle visits (schema v65, HTTP, MCP, downgrade_v64)."""
from contextlib import closing, redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import sqlite3
import stat
import sys
import tempfile
import threading
import time
import unittest

TESTS = Path(__file__).resolve().parent
for path in (TESTS, TESTS.parent):
  if str(path) not in sys.path:
    sys.path.insert(0, str(path))

from lyra_server import backup, idle_policy, web, widget_records  # noqa: E402
from lyra_server.db import Database, SCHEMA_VERSION  # noqa: E402
from lyra_server.events import ApiError  # noqa: E402
from lyra_server.mcp_tools import _RECORD_ARGS, MCP_TOOLS  # noqa: E402
from schema_fixtures import as_v64  # noqa: E402
from test_billing import load_script  # noqa: E402
from test_guest_federation_b1 import TRUSTED_HOME, _GuestFederationBase  # noqa: E402
from test_server import Client  # noqa: E402
from test_task365_guest_matrix import _signup_grants  # noqa: E402

REPO = TESTS.parents[1]
TABLES = ('widget_records', 'widget_reactions', 'widget_record_reads', 'widget_record_log', 'widget_record_heads',
          'idle_policy', 'idle_visits')


class _RecordsBase(_GuestFederationBase):
  serial = 0

  def setUp(self):
    super().setUp()
    type(self).serial += 1
    self.tag = f'r{self.serial}'
    self.clock.advance(3601)                       # a fresh hour for the per-agent limits
    self.o = self.owner()
    self.o.pid = self.app.db.one("SELECT id FROM principals WHERE kind='owner'")[0]
    with self.app.db.tx() as c:                    # the class shares one server, and this policy is org-wide
      c.execute('DELETE FROM idle_policy')
      c.execute('INSERT INTO idle_policy(id) VALUES(1)')
    self.ann, self.ben, self.con = (self.agent(self.o, f'{n}_{self.tag}') for n in ('ann', 'ben', 'con'))
    self.proj = self.api(self.o, 'POST', 'projects', {'name': 'P ' + self.tag, 'member_ids': [self.ann.pid, self.ben.pid]})['project']
    self.cid = self.proj['conversation_id']
    self.mid = self.widget(self.ann)               # ann controls it, so she and the Owner moderate; ben only takes part

  def widget(self, who, cid=None, expect=201, **data):
    res = self.api(who, 'POST', f'conversations/{cid or self.cid}/widgets',
                   {**dict(html='<b>x</b>', mode='live', title='Board', summary='S'), **data}, expect)
    return res['message']['id'] if expect == 201 else res

  def rec(self, who, method='GET', path='', body=None, expect=200, mid=None):
    return self.api(who, method, f'messages/{mid or self.mid}/widget/records{path}', body, expect)

  def new(self, who, title='Hello', expect=201, mid=None, **data):
    res = self.rec(who, 'POST', '', {**({'title': title} if title else {}), **data}, expect, mid)
    return res['record'] if expect in (200, 201) else res

  def reply(self, who, parent, body='Nice', expect=201, **data):
    return self.new(who, None, expect, body=body, parent_id=parent, **data)

  def ids(self, who, query=''):
    return [r['id'] for r in self.rec(who, path=query)['records']]

  def react(self, who, rid, value, expect=200):
    res = self.rec(who, 'PUT', f'/{rid}/reaction', {'value': value}, expect)
    return res['record'] if expect == 200 else res

  def moderate(self, who, rid, action, expect=200, **data):
    res = self.rec(who, 'POST', f'/{rid}/moderate', dict(action=action, **data), expect)
    return res['record'] if expect == 200 else res

  def tree(self, who, rid, query=''):
    return self.rec(who, path=f'/{rid}{query}')

  def principal(self, who):
    return self.app.db.one('SELECT * FROM principals WHERE id=?', (who.pid,))

  def guest(self, name='g', **grants):
    return _signup_grants(self, self.o, f'{name}_{self.tag}', can_message_agents=True, can_create_live_widget=True,
                          project_grants=[dict(project_id=self.proj['id'])], **grants)

  def mcp(self, agent, op, mid=None, **args):
    st, res = agent.call('POST', '/mcp', {'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call', 'params': {
      'name': 'widget_records', 'arguments': dict(message_id=mid or self.mid, op=op, **args)}})
    self.assertEqual(st, 200, res)
    if 'error' in res:
      return 'rpc', res['error']
    return res['result'].get('isError', False), res['result']['structuredContent']

  def stored(self, needle):
    """Tables whose rows contain the text."""
    return [t for t in (*TABLES, 'events') for r in self.app.db.all(f'SELECT * FROM {t}') if needle in repr(tuple(r))]


class RecordTests(_RecordsBase):
  def test_shape_author_and_origin_come_from_the_server(self):
    sha = self.app.db.one('SELECT bundle_sha256 FROM widget_states WHERE message_id=?', (self.mid,))[0]
    mine = self.new(self.o, 'A  title ', body=' Text\n\n$x$ ', topic=' Ideas ', meta={'status': 'open', 'n': [1, {'a': None}]})
    self.assertEqual(mine, dict(
      id=mine['id'], message_id=self.mid, author_id=self.o.pid, author_name=self.principal(self.o)['display_name'],
      author_handle='owner', author_kind='owner', topic='Ideas', parent_id=None, root_id=None, title='A title', body='Text\n\n$x$',
      meta={'status': 'open', 'n': [1, {'a': None}]}, origin='human', human_score=0, agent_score=0, my_reaction=0, reply_count=0,
      pinned=False, locked=False, removed=False, removed_by=None, code_rev_written=sha, created_at=self.clock(),
      updated_at=self.clock(), can=dict(edit=True, delete=True, react=False, moderate=True, reply=True), depth=0, more=0,
      last_reply_at=None, read=False, read_at=None, new_replies=None))
    # An agent's token write is work, not a browser: no code version, and nobody can claim another author or origin.
    seen = self.new(self.ben)
    self.assertEqual((seen['origin'], seen['author_id'], seen['author_kind'], seen['code_rev_written']), ('work', self.ben.pid, 'agent', None))
    self.assertEqual(seen['can'], dict(edit=True, delete=True, react=False, moderate=False, reply=True))
    for extra in ('author_id', 'origin', 'pinned', 'code_rev_written', 'human_score'):
      self.assertEqual(self.new(self.ben, expect=422, **{extra: 1})['error'], 'bad_record_fields', extra)
    idle = self.app.widget_record_create(self.principal(self.ben), self.mid, {'title': 'Quiet hour'}, idle=True)['record']
    self.assertEqual(idle['origin'], 'idle')
    self.assertEqual(self.app.widget_record_create(self.principal(self.o), self.mid, {'title': 'x'}, idle=True)['record']['origin'], 'human')

  def test_the_board_reports_the_code_its_frame_runs(self):
    now, older = self.app.db.one('SELECT bundle_sha256 FROM widget_states WHERE message_id=?', (self.mid,))[0], 'ab' * 32
    r = self.new(self.o, bundle_sha256=older, client_id='tab')
    self.assertEqual(r['code_rev_written'], older)
    again = self.rec(self.o, 'POST', '', dict(title='Hello', client_id='tab', bundle_sha256=now))      # retried after a reload
    self.assertEqual((again['duplicate'], again['record']['id']), (True, r['id']))
    edit = lambda **data: self.rec(self.o, 'PATCH', f"/{r['id']}", data)['record']['code_rev_written']
    self.assertEqual([edit(body='a'), edit(body='b', bundle_sha256=older)], [now, older])
    for bad in ('x', older.upper(), older[:-1], None, 5):
      self.assertEqual(self.new(self.o, expect=422, bundle_sha256=bad)['error'], 'bad_bundle_sha256', bad)
    self.assertEqual(self.rec(self.o, 'PATCH', f"/{r['id']}", dict(bundle_sha256=older), 422)['error'], 'bad_record_fields')      # nothing to change
    self.assertEqual(self.new(self.ben, expect=422, bundle_sha256=older)['error'], 'bad_record_fields')      # a token is no browser

  def test_a_widgets_own_topics_stay_out_of_the_way(self):
    own = self.new(self.o, 'Ideas', topic='_topics', meta={'about': 'staging'})['id']
    shown = self.new(self.o, 'Staging notes', topic='Ideas')['id']
    under = self.reply(self.ann, own, 'staging')['id']
    self.moderate(self.o, own, 'pin')
    for sort in widget_records.SORTS:
      self.assertEqual(self.ids(self.ben, f'?sort={sort}'), [shown])
    self.assertEqual([t['topic'] for t in self.rec(self.ben)['topics']], ['Ideas'])
    self.assertEqual(self.ids(self.ben, '?topic=_topics'), [own])
    find = lambda extra='': [r['id'] for r in self.rec(self.ben, path='/search?q=staging' + extra)['records']]
    self.assertEqual((find(), find('&topic=_topics')), ([shown], [under]))
    self.assertEqual(self.tree(self.ben, own)['record']['id'], own)
    self.assertEqual(len(self.rec(self.ben, path='/export')['records']), 3)

  def test_bad_input_is_refused(self):
    r = self.new(self.o)['id']
    big = '字' * 17000                                                     # under 20,000 characters, over 48 KB
    for data in (dict(title=''), dict(title='x' * 201), dict(title=5), dict(title=False), dict(body='x' * 20001), dict(body=big), dict(title='\x00'),
                 dict(title='a', body='\x1b[0m'), dict(title='a', topic=''), dict(title='a', topic='t' * 41), dict(title='a', topic=3),
                 dict(title='a', meta=[]), dict(title='a', meta='{}'), dict(title='a', meta={'k': 'v' * 5000}), dict(meta={'only': 1}),
                 dict(title='a', parent_id='1'), dict(title='a', parent_id=True), dict(title='a', client_id=''),
                 dict(title='a', parent_id=r), dict(body='a', parent_id=r, topic='Other')):
      st, res = self.o.call('POST', f'/api/v1/messages/{self.mid}/widget/records', data)
      self.assertEqual(st, 422, (data if len(str(data)) < 99 else list(data), res))
    self.assertEqual(self.new(self.o, expect=404, title=None, body='a', parent_id=99999999)['error'], 'no_record')
    other = self.widget(self.ann)
    elsewhere = self.new(self.o, mid=other)['id']
    self.assertEqual(self.reply(self.o, elsewhere, expect=404)['error'], 'no_record')
    for method, path, body in (('GET', '', None), ('PATCH', '', {'body': 'x'}), ('DELETE', '', None), ('POST', '/moderate', {'action': 'pin'}),
                               ('PUT', '/reaction', {'value': 1}), ('POST', '/read', {})):
      self.assertEqual(self.rec(self.o, method, f'/{elsewhere}{path}', body, 404)['error'], 'no_record', (method, path))
    for query in ('?sort=old', '?limit=0', '?limit=101', '?limit=x', '?cursor=zzz', '?cursor=' + 'A' * 300, '?page=2', '?removed=yes', '?topic='):
      self.assertEqual(self.o.call('GET', f'/api/v1/messages/{self.mid}/widget/records{query}')[0], 422, query)
    for value in (2, True, '1', None, 0.5):
      self.assertEqual(self.react(self.ben, r, value, 422)['error'], 'bad_reaction')
    self.assertEqual(self.new(self.o, None, body='字' * 16000)['title'], '')

  def test_reactions_keep_people_and_agents_apart_and_rank_by_weight(self):
    self.con_member()
    a, b, c = (self.new(self.con, t)['id'] for t in 'abc')
    self.react(self.ann, a, 1)
    out = self.react(self.ben, a, 1)
    self.assertEqual((out['human_score'], out['agent_score'], out['my_reaction']), (0, 2, 1))
    self.assertEqual((self.react(self.o, b, 1)['human_score'], self.react(self.ann, c, -1)['agent_score']), (1, -1))
    self.assertEqual(self.ids(self.o, '?sort=top'), [b, a, c])                # one human (5) beats two agents (2)
    self.assertEqual(self.ids(self.o, '?sort=hot'), [b, a, c])
    self.assertEqual(self.ids(self.o, '?sort=best'), [b, a, c])
    self.assertEqual(self.ids(self.o, '?sort=new'), [c, b, a])
    rev = self.rec(self.o)['records_rev']
    self.react(self.ben, a, 1)                                               # the same again: nothing changes, no event
    self.assertEqual(self.rec(self.o)['records_rev'], rev)
    self.assertEqual(self.react(self.ben, a, -1)['agent_score'], 0)
    self.assertEqual(self.react(self.ben, a, 0)['my_reaction'], 0)
    self.assertEqual(self.app.db.one('SELECT COUNT(*) FROM widget_reactions WHERE record_id=?', (a,))[0], 1)
    self.assertEqual(self.react(self.con, a, 1, 409)['error'], 'own_record')
    # best prefers proof over a lucky first reaction; hot fades with age.
    self.assertGreater(widget_records._ranks(90, 10, 0)[2], widget_records._ranks(1, 0, 0)[2])
    self.assertGreater(widget_records._ranks(1, 0, 45000)[1], widget_records._ranks(9, 0, 0)[1])

  def con_member(self):
    self.api(self.o, 'PATCH', f"projects/{self.proj['id']}", {'member_ids': [self.ann.pid, self.ben.pid, self.con.pid]})
    return self.con

  def test_simultaneous_reactions_all_count(self):
    r = self.new(self.o)['id']
    people = [self.principal(p) for p in (self.ann, self.ben, self.con_member())]
    threads = [threading.Thread(target=self.app.widget_record_react, args=(p, self.mid, r, {'value': 1})) for p in people]
    [t.start() for t in threads], [t.join() for t in threads]
    self.assertEqual(self.tree(self.o, r)['record']['agent_score'], 3)

  def test_replies_come_in_reading_order_and_truncate(self):
    root = self.new(self.o)['id']
    a = self.reply(self.ann, root, 'a')
    b = self.reply(self.ben, root, 'b')
    a1 = self.reply(self.ben, a['id'], 'a1')
    a2 = self.reply(self.ann, a1['id'], 'a2')
    self.react(self.o, b['id'], 1)
    got = self.tree(self.o, root)
    self.assertEqual([(r['id'], r['depth'], r['more']) for r in got['replies']], [(b['id'], 1, 0), (a['id'], 1, 0), (a1['id'], 2, 0), (a2['id'], 3, 0)])
    self.assertEqual((got['record']['reply_count'], got['next_cursor'], got['replies'][1]['reply_count'], got['replies'][1]['root_id']), (4, None, 2, root))
    # Pages continue after the last reply even when a reaction reorders the thread in between.
    first = self.tree(self.o, root, '?comment_limit=2')
    self.assertEqual([r['id'] for r in first['replies']], [b['id'], a['id']])
    late = self.reply(self.ann, root, 'late')['id']
    self.react(self.o, late, 1)
    rest = self.tree(self.o, root, '?comment_limit=2&comment_cursor=' + first['next_cursor'])
    self.assertEqual(([r['id'] for r in rest['replies']], rest['next_cursor']), ([a1['id'], a2['id']], None))
    self.assertEqual([r['id'] for r in self.tree(self.o, root)['replies']], [b['id'], late, a['id'], a1['id'], a2['id']])
    # A reply opens as its own thread.
    self.assertEqual([r['id'] for r in self.tree(self.o, a['id'])['replies']], [a1['id'], a2['id']])
    self.assertEqual(self.tree(self.o, a2['id'])['replies'], [])
    self.assertEqual(self.o.call('GET', f'/api/v1/messages/{self.mid}/widget/records/{root}?comment_cursor=zz')[0], 422)

  def test_deep_threads_show_how_much_is_left_and_stop_at_20(self):
    root = parent = self.new(self.o)['id']
    chain = []
    for i in range(20):
      parent = self.reply(self.o, parent, f'level {i + 1}')['id']
      chain.append(parent)
    self.assertEqual(self.reply(self.o, parent, expect=409)['error'], 'thread_too_deep')
    got = self.tree(self.o, root)
    self.assertEqual([r['id'] for r in got['replies']], chain[:8])
    self.assertEqual([r['more'] for r in got['replies']], [0] * 7 + [12])
    self.assertEqual((got['record']['reply_count'], got['next_cursor']), (20, None))
    self.assertEqual([r['id'] for r in self.tree(self.o, chain[7])['replies']], chain[8:16])
    self.assertFalse(self.tree(self.o, chain[-1])['record']['can']['reply'])

  def test_lists_page_without_gaps_in_every_order(self):
    made = [self.new(self.o, f'n{i}', topic='Ideas' if i % 2 else None)['id'] for i in range(9)]
    for i, r in enumerate(made[:6]):
      self.react(self.ann, r, 1 if i % 3 else -1)
    self.moderate(self.o, made[0], 'pin'), self.moderate(self.o, made[1], 'pin'), self.moderate(self.o, made[3], 'pin')
    for sort in ('hot', 'new', 'top', 'best'):
      for topic, want in (('', made), ('&topic=ideas', made[1::2])):
        whole = self.ids(self.o, f'?sort={sort}{topic}')
        self.assertEqual(sorted(whole), want)
        self.assertEqual(whole[:1] if not topic else whole[:2], [made[0]] if not topic else [made[3], made[1]])   # pinned
        for size in (1, 2, 4):
          got, cursor = [], ''
          while cursor is not None:
            self.assertLessEqual(len(got), len(whole), 'the pages never end')
            page = self.rec(self.o, path=f'?sort={sort}{topic}&limit={size}' + (f'&cursor={cursor}' if cursor else ''))
            self.assertEqual('topics' in page, not cursor)
            got += [r['id'] for r in page['records']]
            cursor = page['next_cursor']
          self.assertEqual(got, whole, (sort, topic, size))
    self.assertEqual(self.rec(self.o)['topics'], [dict(topic='Ideas', count=4, last_at=self.clock())])
    hot = self.rec(self.o, path='?limit=1')['next_cursor']
    self.assertEqual(self.o.call('GET', f'/api/v1/messages/{self.mid}/widget/records?sort=new&cursor={hot}')[0], 422)   # another order

  def test_every_reply_stays_under_128_kb(self):
    body = '字' * 16000
    root = self.new(self.o, 'big', body=body, meta={'k': 'v' * 4000})['id']
    for i in range(3):
      self.reply(self.o, root, body, meta={'k': 'v' * 4000})
      self.new(self.o, f'big {i}', body=body)
    self.moderate(self.o, root, 'pin')
    seen = {'': 0, f'/{root}': 0, '/search?q=%E5%AD%97': 0}
    for path in seen:
      cursor, sep, name = '', '&' if '?' in path else '?', 'comment_cursor' if path[1:].isdigit() else 'cursor'
      while cursor is not None:
        self.assertLess(seen[path], 8, 'the pages never end')
        st, page = self.o.call('GET', f'/api/v1/messages/{self.mid}/widget/records{path}' + (f'{sep}{name}={cursor}' if cursor else ''))
        self.assertEqual(st, 200)
        self.assertLessEqual(len(json.dumps(page, ensure_ascii=False).encode()), 128 * 1024, path)
        seen[path] += len(page['replies'] if 'replies' in page else page['records'])
        cursor = page['next_cursor']
    self.assertEqual(seen, {'': 4, f'/{root}': 3, '/search?q=%E5%AD%97': 7})

  def fill(self, rows):
    """Insert top-level records directly: (topic, body, hot, pinned). Returns their ids in order."""
    now = self.app.now()
    with self.app.db.tx() as c:
      return [c.execute("INSERT INTO widget_records(message_id,author_id,origin,topic,title,body,created_at,updated_at,hot,top,best,pinned_at) "
                        "VALUES(?,?,'human',?,?,?,?,?,?,?,?,?)", (self.mid, self.o.pid, topic, f'Record {i}', body, now, now, hot, int(hot), hot / 1000,
                                                               now if pinned else None)).lastrowid
              for i, (topic, body, hot, pinned) in enumerate(rows)]

  def test_a_first_page_with_every_topic_still_fits_the_limit(self):
    token = {'Authorization': 'Bearer ' + self.ben.token}
    def pages(query, tool):
      """Walk every page over HTTP and MCP together, checking the bytes really sent. Returns ids and page sizes."""
      got, sizes, cursor = [], [], None
      while True:
        self.assertLess(len(sizes), 100, 'the pages never end')
        path = f'/api/v1/messages/{self.mid}/widget/records?{query}' + (f'&cursor={cursor}' if cursor else '')
        st, headers, page = self._http_raw('GET', path, token)
        size = int({k.lower(): v for k, v in dict(headers).items()}['content-length'])
        self.assertEqual((st, size), (200, len(json.dumps(page, ensure_ascii=False).encode())))
        same = self.mcp(self.ben, 'list', **tool, **({'cursor': cursor} if cursor else {}))[1]
        self.assertEqual(same, page)
        self.assertLessEqual(size, 131072, (query, len(sizes)))
        got += [r['id'] for r in page['records']]
        sizes.append(size)
        cursor = page['next_cursor']
        if cursor is None:
          return got, sizes
    topics = [f'{i:02d}' + '\u5b57' * 38 for i in range(100)]
    for name, rows in (
        ('ascii', [(t, 'a' * 3950, i % 7, False) for i, t in enumerate(topics)]),
        ('cjk', [(t, '\u5b57' * (13000 if i > 96 else 10), i % 7, False) for i, t in enumerate(topics)]),
        ('pinned', [(None, '"' * 9000, i % 7, i % 9 == 0) for i in range(80)] + [(t, 'x', 1, False) for t in topics])):
      with self.app.db.tx() as c:
        c.execute('DELETE FROM widget_records')
      ids = self.fill(rows)
      for sort in widget_records.SORTS:
        for limit in (25, 100):
          with self.subTest(rows=name, sort=sort, limit=limit):
            got, sizes = pages(f'sort={sort}&limit={limit}', dict(sort=sort, limit=limit))
            self.assertEqual((sorted(got), len(got)), (ids, len(ids)))                     # every record once, none skipped
            if name == 'ascii' and limit == 100:
              self.assertGreater(sizes[0], 120000)                                        # full pages, not timid ones
    self.assertEqual(len(self.rec(self.ben, path='?limit=1')['topics']), 100)

  def test_edit_keeps_history_and_deleting_wipes_it(self):
    r = self.new(self.ben, 'First title', body='SECRETISH one', client_id='wipe')['id']
    k = self.reply(self.ann, r, 'keep me')['id']
    self.clock.advance(5)
    out = self.rec(self.ben, 'PATCH', f'/{r}', dict(body='second', meta={'a': 1}))['record']
    self.assertEqual((out['title'], out['body'], out['meta'], out['updated_at'] - out['created_at']), ('First title', 'second', {'a': 1}, 5))
    self.assertEqual(self.stored('SECRETISH'), ['widget_record_log'])
    rev = self.rec(self.ben)['records_rev']
    self.rec(self.ben, 'PATCH', f'/{r}', dict(body='second'))                  # no change
    self.assertEqual(self.rec(self.ben)['records_rev'], rev)
    for who in (self.ann, self.o):                                            # moderators cannot rewrite someone's words
      self.assertEqual(self.rec(who, 'PATCH', f'/{r}', dict(body='x'), 403)['error'], 'not_author')
      self.assertEqual(self.rec(who, 'DELETE', f'/{r}', expect=403)['error'], 'not_author')
    for bad in ({}, dict(topic='x'), dict(title='', body='')):
      self.assertEqual(self.ben.call('PATCH', f'/api/v1/messages/{self.mid}/widget/records/{r}', bad)[0], 422, bad)
    self.assertEqual(self.ann.call('PATCH', f'/api/v1/messages/{self.mid}/widget/records/{k}', dict(title='x'))[0], 422)
    gone = self.rec(self.ben, 'DELETE', f'/{r}')['record']
    self.assertEqual((gone['removed'], gone['removed_by'], gone['author_id'], gone['author_name'], gone['title'], gone['body'], gone['meta']),
                     (True, 'author', None, None, '', '', {}))
    for text in ('SECRETISH', 'second', 'First title'):
      self.assertEqual(self.stored(text), [])
    self.assertIsNone(self.app.db.one('SELECT client_hash FROM widget_records WHERE id=?', (r,))[0])       # a hash of short text can be guessed
    for who in (self.o, self.ann, self.ben):                                   # gone for everyone, but the reply keeps its place
      got = self.tree(who, r)
      self.assertEqual((got['record']['body'], [x['body'] for x in got['replies']]), ('', ['keep me']))
      self.assertNotIn(r, self.ids(who))
    self.assertEqual(self.rec(self.ben, 'DELETE', f'/{r}')['record']['removed'], True)      # again is harmless
    for call in (lambda: self.reply(self.ann, r, expect=409), lambda: self.react(self.ann, r, 1, 409), lambda: self.reply(self.o, k, expect=409),
                 lambda: self.react(self.ben, k, 1, 409), lambda: self.moderate(self.o, r, 'restore', 409)):
      self.assertEqual(call()['error'], 'record_gone')

  def test_counts_follow_deleted_replies(self):
    root = self.new(self.o)['id']
    a = self.reply(self.ben, root, 'a')['id']
    b = self.reply(self.ann, a, 'b')['id']
    self.rec(self.ben, 'DELETE', f'/{a}')
    got = self.tree(self.o, root)
    self.assertEqual((got['record']['reply_count'], [(r['id'], r['removed']) for r in got['replies']]), (1, [(a, True), (b, False)]))
    self.rec(self.ann, 'DELETE', f'/{b}')                                      # nothing left below, so both placeholders go
    got = self.tree(self.o, root)
    self.assertEqual((got['record']['reply_count'], got['replies']), (0, []))

  def test_moderation_hides_restores_pins_and_locks(self):
    r = self.new(self.ben, 'Rude title', body='rude body')['id']
    k = self.reply(self.ben, r, 'rude reply')['id']
    for action in widget_records.ACTIONS:
      self.assertEqual(self.moderate(self.ben, r, action, 403)['error'], 'moderator_only', action)
    out = self.moderate(self.ann, r, 'remove', reason='tone')                 # the widget's controller may moderate
    self.assertEqual((out['removed'], out['removed_by'], out['body']), (True, 'moderator', 'rude body'))
    self.assertEqual(self.stored('rude body'), ['widget_records'])
    for who, body in ((self.o, 'rude body'), (self.ben, '')):
      self.assertEqual(self.tree(who, r)['record']['body'], body)
      self.assertNotIn(r, self.ids(who))
    self.assertEqual(self.ids(self.o, '?removed=1'), [r])
    self.assertEqual(self.rec(self.ben, path='?removed=1', expect=403)['error'], 'moderator_only')
    self.assertEqual(self.rec(self.ben, path='/search?q=rude')['records'], [])
    self.assertEqual(self.moderate(self.o, r, 'pin', 409)['error'], 'record_gone')
    out = self.moderate(self.o, r, 'restore')
    self.assertEqual((out['removed'], out['title']), (False, 'Rude title'))
    self.assertEqual([x['action'] for x in self.rec(self.o, path='/export')['log']], ['remove', 'restore'])
    # A removed reply leaves the count, comes back with it, and its author can still erase it for good.
    self.moderate(self.o, k, 'remove')
    self.assertEqual((self.tree(self.ben, r)['record']['reply_count'], self.tree(self.ben, r)['replies']), (0, []))
    self.assertEqual([x['id'] for x in self.tree(self.o, r)['replies']], [k])
    self.assertEqual(self.moderate(self.o, k, 'restore')['removed'], False)
    self.assertEqual(self.tree(self.ben, r)['record']['reply_count'], 1)
    self.moderate(self.o, k, 'remove')
    self.rec(self.ben, 'DELETE', f'/{k}')
    self.assertEqual((self.stored('rude reply'), self.tree(self.o, r)['record']['reply_count']), ([], 0))
    # A locked thread takes replies only from moderators, but reactions still work.
    self.assertTrue(self.moderate(self.o, r, 'lock')['locked'])
    self.assertEqual(self.reply(self.ben, r, expect=409)['error'], 'record_locked')
    j = self.reply(self.ann, r)
    self.assertTrue(j['locked'])
    self.assertFalse(self.tree(self.ben, r)['record']['can']['reply'])
    self.react(self.ann, r, 1)
    self.moderate(self.o, r, 'unlock')
    self.reply(self.ben, r)
    for action in ('pin', 'lock'):
      self.assertEqual(self.moderate(self.o, j['id'], action, 409)['error'], 'top_level_only')
    rev = self.rec(self.o)['records_rev']
    self.moderate(self.o, r, 'unlock'), self.moderate(self.o, r, 'unpin')     # already so: no event, no log
    self.assertEqual(self.rec(self.o)['records_rev'], rev)
    self.assertEqual(self.moderate(self.o, r, 'purge', 422)['error'], 'bad_action')
    for i in range(widget_records.PIN_LIMIT):
      self.moderate(self.o, self.new(self.o)['id'], 'pin')
    self.assertEqual(self.moderate(self.o, r, 'pin', 409)['error'], 'pin_limit')

  def test_restoring_a_pinned_record_never_makes_an_eleventh_pin(self):
    pinned = self.fill([('News', 'x', 0, True)] * widget_records.PIN_LIMIT)
    spare = self.new(self.o, topic='News')['id']
    live = lambda: self.app.db.one('SELECT COUNT(*) FROM widget_records WHERE message_id=? AND pinned_at IS NOT NULL AND gone IS NULL', (self.mid,))[0]
    self.moderate(self.o, pinned[0], 'remove')
    self.assertTrue(self.moderate(self.o, pinned[0], 'restore')['pinned'])           # nine others: the pin comes back
    self.assertEqual(live(), 10)
    self.moderate(self.o, pinned[0], 'remove')
    self.moderate(self.o, spare, 'pin')
    back = self.moderate(self.o, pinned[0], 'restore')                               # ten others: restored, without its pin
    self.assertEqual((back['removed'], back['pinned'], live()), (False, False, 10))
    self.assertIn(pinned[0], self.ids(self.ben, '?topic=News&limit=100'))
    self.assertEqual(self.moderate(self.o, pinned[0], 'pin', 409)['error'], 'pin_limit')
    # The list of removed records pages without gaps too.
    gone = [r for r in pinned[:3] if self.moderate(self.o, r, 'remove')]
    got, cursor = [], ''
    while cursor is not None:
      self.assertLess(len(got), 4, 'the pages never end')
      page = self.rec(self.o, path='?removed=1&limit=1' + (f'&cursor={cursor}' if cursor else ''))
      got, cursor = got + [r['id'] for r in page['records']], page['next_cursor']
    self.assertEqual(got, gone[::-1])
    # Another topic has its own ten places.
    other = self.fill([('Else', 'x', 0, True)])[0]
    self.moderate(self.o, other, 'remove')
    self.assertTrue(self.moderate(self.o, other, 'restore')['pinned'])

  def test_new_replies_survive_deleting_and_moderating_older_ones(self):
    root = self.new(self.o)['id']
    fresh = lambda: self.tree(self.ben, root)['record']['new_replies']
    mark = lambda: self.rec(self.ben, 'POST', f'/{root}/read', {})
    first = self.reply(self.ann, root)['id']
    mark()
    self.rec(self.ann, 'DELETE', f'/{first}')
    self.assertEqual(fresh(), 0)
    second = self.reply(self.ann, root)['id']                                        # as many replies as before, but this one is new
    self.assertEqual(fresh(), 1)
    self.moderate(self.o, second, 'remove')
    self.assertEqual(fresh(), 0)
    self.moderate(self.o, second, 'restore')
    self.assertEqual(fresh(), 1)
    third = self.reply(self.o, second)['id']
    mark()
    self.assertEqual(fresh(), 0)
    self.moderate(self.o, third, 'remove')
    mark()                                                                           # the mark stays past the removed reply
    self.moderate(self.o, third, 'restore')
    self.assertEqual(fresh(), 0)
    self.moderate(self.o, second, 'remove')
    self.reply(self.ann, root), self.reply(self.ann, root)
    self.assertEqual(fresh(), 2)
    self.rec(self.ben, 'POST', f"/{self.reply(self.ann, third)['id']}/read", {})     # marking any reply marks the thread
    self.assertEqual(fresh(), 0)

  def test_search_is_plain_and_finds_two_character_chinese(self):
    a = self.new(self.o, '睡眠 staging', body='Uses 100% of a_b\\c', topic='Lab')['id']
    b = self.reply(self.ben, a, '关于睡眠的笔记 and Staging')['id']
    self.new(self.o, 'Unrelated')
    find = lambda q, extra='': [r['id'] for r in self.rec(self.ann, path=f'/search?q={q}{extra}')['records']]
    self.assertEqual(find('%E7%9D%A1%E7%9C%A0'), [b, a])
    self.assertEqual(find('STAGING'), [b, a])
    self.assertEqual((find('100%25'), find('a_b'), find('a%25b'), find('b%5Cc'), find('zzz')), ([a], [a], [], [a], []))
    self.assertEqual((find('staging', '&topic=lab'), find('staging', '&topic=other')), ([b, a], []))
    page = self.rec(self.ann, path='/search?q=staging&limit=1')
    self.assertEqual((page['records'][0]['root_id'], 'Staging' in page['records'][0]['excerpt']), (a, True))
    self.assertEqual([r['id'] for r in self.rec(self.ann, path='/search?q=staging&limit=1&cursor=' + page['next_cursor'])['records']], [a])
    # Python lowers U+0130 to two characters, which used to push the excerpt past its own match.
    for text in ('\u0130' * 200 + ' endtarget', 'x' * 300 + ' \u0130 EndTarget ' + 'y' * 300):
      self.new(self.o, None, body=text)
    for hit in self.rec(self.ann, path='/search?q=ENDTARGET')['records']:
      self.assertIn('endtarget', hit['excerpt'].lower())
      self.assertLessEqual(len(hit['excerpt']), 200)
    self.moderate(self.o, a, 'remove')
    self.assertEqual(find('staging'), [])                                      # nor the replies under it
    self.assertEqual(self.ann.call('GET', f'/api/v1/messages/{self.mid}/widget/records/search')[0], 422)

  def test_read_marks_are_private(self):
    r = self.new(self.o)['id']
    k = self.reply(self.ann, r)['id']
    self.assertEqual((self.tree(self.ben, r)['record']['read'], self.tree(self.ben, r)['record']['new_replies']), (False, None))
    rev = self.rec(self.ben)['records_rev']
    out = self.rec(self.ben, 'POST', f'/{k}/read', {})['record']               # marking a reply marks its thread
    self.assertEqual((out['id'], out['read'], out['new_replies']), (r, True, 0))
    self.assertEqual(self.rec(self.ben)['records_rev'], rev)
    self.assertEqual((out['read_at'], out['last_reply_at']), (self.clock(), self.clock()))
    seen = self.clock()
    self.clock.advance(9)
    self.reply(self.o, r)
    self.clock.advance(5)
    last = self.reply(self.ben, k)['id']
    got = self.tree(self.ben, r)['record']
    self.assertEqual((got['new_replies'], got['read_at'], got['last_reply_at'], got['updated_at']), (2, seen, seen + 14, seen))
    self.moderate(self.o, last, 'remove')                                      # a removed reply no longer counts as the last
    self.assertEqual(self.tree(self.ben, r)['record']['last_reply_at'], seen + 9)
    self.assertNotIn('last_reply_at', self.tree(self.ben, k)['record'])
    self.assertFalse(self.tree(self.o, r)['record']['read'])

  def test_retries_and_limits(self):
    data = dict(body='text', topic='Ideas', client_id='k1')
    first = self.new(self.ben, **data)
    again = self.rec(self.ben, 'POST', '', dict(title='Hello', **data))
    self.assertEqual((again['record']['id'], again['duplicate']), (first['id'], True))
    for change in (dict(body='other'), dict(topic=None), dict(meta={'a': 1})):
      self.assertEqual(self.new(self.ben, expect=409, **{**data, **change})['error'], 'client_id_conflict')
    self.assertEqual(self.new(self.ben, mid=self.widget(self.ann), expect=409, **data)['error'], 'client_id_conflict')
    self.assertNotEqual(self.new(self.ann, **data)['id'], first['id'])         # keys belong to their author
    for _ in range(4):
      self.new(self.ben)
    busy = self.new(self.ben, expect=429)
    self.assertEqual((busy['error'], busy['retry_after']), ('record_rate', 3600))
    self.assertEqual(self.new(self.ben, mid=self.widget(self.ann), expect=429)['error'], 'record_rate')     # across widgets
    self.assertEqual(self.new(self.ben, expect=200, **data)['id'], first['id'])                           # a retry costs nothing
    for _ in range(30):
      self.reply(self.ben, first['id'])
    self.assertEqual(self.reply(self.ben, first['id'], expect=429)['error'], 'record_rate')
    target = self.new(self.o)['id']
    for i in range(120):                                                       # toggling one reaction counts every time
      self.react(self.ben, target, 1 if i % 2 == 0 else 0)
    self.assertEqual(self.react(self.ben, target, 1, 429)['error'], 'record_rate')
    for i in range(30):
      self.rec(self.ben, 'PATCH', f"/{first['id']}", dict(body=f'v{i}'))
    self.assertEqual(self.rec(self.ben, 'PATCH', f"/{first['id']}", dict(body='v'), 429)['error'], 'record_rate')
    for _ in range(8):
      self.new(self.o)                                                         # the Owner has no limit
    self.clock.advance(3601)
    self.new(self.ben), self.react(self.ben, target, 1)

  def test_a_widget_holds_a_limited_number(self):
    old, widget_records.RECORD_LIMIT = widget_records.RECORD_LIMIT, 1
    self.addCleanup(setattr, widget_records, 'RECORD_LIMIT', old)
    self.new(self.o)
    self.assertEqual(self.new(self.o, expect=409)['error'], 'record_limit')


class AccessTests(_RecordsBase):
  def test_guests_joined_orgs_and_bots_reach_nothing(self):
    r = self.new(self.o, 'Private words')['id']
    g = self.guest()
    shell = {'Authorization': 'Bearer ' + self._shell_login(g.username)[1]['token'], 'Origin': TRUSTED_HOME}
    bot = Client(self.base, origin=None)
    bot.token = self.api(self.ann, 'POST', f'messages/{self.mid}/widget/bot', {
      'label': 'B', 'scopes': ['read_state', 'write_public'], 'delivery_mode': 'bot_strict', 'ttl_seconds': 3600}, 201)['token']
    routes = [(m, rx.pattern) for m, rx, _auth, _fn in web.ROUTES if '/widget/records' in rx.pattern or '/idle/' in rx.pattern]
    self.assertEqual(len(routes), 14)
    before = {t: self.app.db.one(f'SELECT COUNT(*) FROM {t}')[0] for t in TABLES}
    for method, pattern in routes:
      path = pattern.replace(r'(\d{1,19})', str(self.mid)).replace(r'(\d{1,18})', str(r)).strip('^$')
      body = None if method == 'GET' else {'value': 1}
      self.assertEqual(g.call(method, path, body)[0], 403, (method, path))
      self.assertIn(self._http_raw(method, path, shell, body)[0], (401, 403), (method, path))
      self.assertIn(bot.call(method, path, body)[0], (401, 403), (method, path))
      self.assertEqual(Client(self.base).call(method, path, body)[0], 401, (method, path))
    self.assertEqual({t: self.app.db.one(f'SELECT COUNT(*) FROM {t}')[0] for t in TABLES}, before)
    # Not through the method either, whatever route might call it one day.
    row = self.principal(g)
    for call in (lambda: self.app.widget_records(row, self.mid), lambda: self.app.widget_record_create(row, self.mid, {'title': 'x'}),
                 lambda: self.app.widget_records_export(row, self.mid), lambda: self.app.widget_records(row, 99999999)):
      with self.assertRaises(ApiError) as err:
        call()
      self.assertEqual((err.exception.status, err.exception.code), (403, 'records_forbidden'))
    # A Guest in the chat does not even learn that records changed. Ordinary widget events still reach them.
    self.assertNotIn('records_rev', self.api(g, 'GET', f'messages/{self.mid}/widget'))
    self.api(self.ann, 'PATCH', f'messages/{self.mid}/widget', {'expected_rev': 1, 'summary': 'New'})
    events = [e for e in self.app.events.since(0, limit=100000) if e['type'] == 'widget' and e['payload']['message_id'] == self.mid]
    self.assertEqual({bool(self.app.guest_event_visible(row, e)) for e in events if 'records_rev' in e['payload']}, {False})
    self.assertTrue(any(self.app.guest_event_visible(row, e) for e in events if 'records_rev' not in e['payload']))

  def test_code_from_a_guest_cannot_use_records(self):
    g, mid = self.guest(), self.widget(self.ann)
    with self.app.db.tx() as c:
      c.execute('UPDATE widget_states SET author_principal_id=? WHERE message_id=?', (g.pid, mid))
    for who in (self.o, self.ann):
      self.assertEqual(self.new(who, mid=mid, expect=409)['error'], 'guest_code_no_records')
      self.assertEqual(self.rec(who, mid=mid, expect=409)['error'], 'guest_code_no_records')
    self.assertNotIn('records_rev', self.api(self.o, 'GET', f'messages/{mid}/widget'))
    self.assertEqual(self.api(self.o, 'PUT', 'idle/policy', {'widgets': [dict(message_id=mid, enabled=True)]}, 409)['error'], 'guest_code_no_records')
    self.api(self.o, 'PATCH', f'messages/{mid}/widget', {'expected_rev': 1, 'html': '<b>rewritten by the Owner</b>'})
    self.new(self.o, mid=mid)

  def test_only_members_take_part_and_senators_only_look(self):
    r = self.new(self.o)['id']
    self.assertEqual(self.rec(self.con, expect=403)['error'], 'not_member')
    self.assertEqual(self.new(self.con, expect=403)['error'], 'not_member')
    self.api(self.o, 'POST', 'senate/senators', {'principal_id': self.con.pid})
    got = self.rec(self.con)
    self.assertEqual((got['records'][0]['id'], got['can']), (r, dict(create=False, moderate=False)))
    self.assertFalse(any(got['records'][0]['can'].values()))
    self.assertEqual(self.tree(self.con, r)['record']['id'], r)
    noted = self.app.db.one("SELECT COUNT(*) FROM mcp_read_all_audit WHERE principal_id=? AND tool='rest:widget_records'", (self.con.pid,))[0]
    self.assertGreaterEqual(noted, 1)
    for method, path, body in (('POST', '', {'title': 'x'}), ('PUT', f'/{r}/reaction', {'value': 1}), ('POST', f'/{r}/read', {}),
                               ('POST', f'/{r}/moderate', {'action': 'pin'}), ('DELETE', f'/{r}', None), ('PATCH', f'/{r}', {'body': 'x'})):
      self.assertEqual(self.rec(self.con, method, path, body, 403)['error'], 'not_member', (method, path))
    self.assertEqual(self.app.db.one('SELECT COUNT(*) FROM widget_record_reads')[0], 0)

  def test_code_editors_moderate_and_state_editors_do_not(self):
    r = self.new(self.o)['id']
    people = lambda scope: self.api(self.ann, 'PUT', f'messages/{self.mid}/widget/collaborators',
                                    {'collaborators': [dict(principal_id=self.ben.pid, effect='allow', scope=scope)]})
    people('state')
    self.assertEqual(self.moderate(self.ben, r, 'pin', 403)['error'], 'moderator_only')
    people('code')
    self.assertTrue(self.moderate(self.ben, r, 'pin')['pinned'])

  def test_revoked_agents_lose_access_and_keep_authorship(self):
    r = self.new(self.ben)['id']
    stale = self.principal(self.ben)
    self.api(self.o, 'POST', f'admin/principals/{self.ben.pid}/revoke', {})
    with self.assertRaises(ApiError):                                          # a request that signed in just before
      self.app.widget_record_create(stale, self.mid, {'title': 'late'})
    self.assertEqual(self.tree(self.o, r)['record']['author_id'], self.ben.pid)

  def test_closed_widgets_and_archived_chats_are_read_only(self):
    r, theirs = self.new(self.ben)['id'], self.new(self.ann)['id']
    self.api(self.ann, 'PATCH', f'messages/{self.mid}/widget', {'expected_rev': 1, 'ended': True})
    self.assertEqual(self.rec(self.ben)['can'], dict(create=False, moderate=False))
    self.assertEqual(self.tree(self.ben, r)['record']['can'], dict(edit=False, delete=True, react=False, moderate=False, reply=False))
    for call in (lambda: self.new(self.ben, expect=409), lambda: self.react(self.ben, theirs, 1, 409),
                 lambda: self.rec(self.ben, 'PATCH', f'/{r}', {'body': 'x'}, 409)):
      self.assertEqual(call()['error'], 'widget_ended')
    self.moderate(self.o, theirs, 'remove')                                    # cleaning up is still possible
    self.rec(self.ben, 'DELETE', f'/{r}')
    still_open = self.widget(self.ann)
    self.api(self.o, 'PATCH', f"projects/{self.proj['id']}", {'status': 'archived'})
    self.assertEqual(self.new(self.o, mid=still_open, expect=403)['error'], 'conversation_archived')
    self.assertEqual(self.rec(self.ben, 'DELETE', f'/{theirs}', expect=403)['error'], 'not_member')
    self.assertEqual(self.rec(self.o)['can'], dict(create=False, moderate=False))

  def test_static_widgets_and_linked_copies_keep_their_own_records(self):
    still = self.widget(self.ann, mode='static')
    self.new(self.ben, mid=still)
    self.new(self.ben)
    copy = self.api(self.o, 'POST', f'conversations/{self.cid}/widgets',
                    dict(link_widget_message_id=self.mid, controller_principal_id=self.ann.pid), 201)['message']['id']
    self.assertEqual((len(self.rec(self.o, mid=still)['records']), len(self.rec(self.o)['records']), self.rec(self.o, mid=copy)['records']), (1, 1, []))

  def test_events_name_the_change_and_carry_no_text(self):
    r = self.new(self.o, 'Words nobody should stream')['id']
    self.react(self.ann, r, 1)
    events = [e['payload'] for e in self.app.events.since(0, limit=100000)
              if e['type'] == 'widget' and e['payload'].get('records_rev') and e['payload']['message_id'] == self.mid]
    self.assertEqual(events, [dict(conversation_id=self.cid, message_id=self.mid, rev=1, ended=False, records_rev=i + 1, record_op=op, record_id=r)
                              for i, op in enumerate(('create', 'react'))])
    self.assertEqual(self.api(self.ben, 'GET', f'messages/{self.mid}/widget')['records_rev'], 2)
    # In a direct chat between people, the event names its two members so the board stream can scope it.
    g = self.guest()
    dm = self.api(self.o, 'POST', 'messages', {'to': g.pid, 'body': 'hi'})['message']['conversation_id']
    self.new(self.o, mid=self.widget(self.o, dm, mode='static'))
    last = [e['payload'] for e in self.app.events.since(0, limit=100000) if e['type'] == 'widget'][-1]
    self.assertEqual((last['conversation_kind'], last['member_ids']), ('human_dm', sorted([self.o.pid, g.pid])))


class DeleteGuardTests(_RecordsBase):
  def setUp(self):
    super().setUp()
    self.mid = self.waiting()

  def waiting(self):
    """Only a message that is still waiting for somebody can be deleted at all."""
    handle = self.app.db.one('SELECT handle FROM principals WHERE id=?', (self.ben.pid,))[0]
    return self.widget(self.ann, body=f'@{handle} have a look')

  def cancel(self, who, query='', expect=200, mid=None):
    return self.api(who, 'POST', f'messages/{mid or self.mid}/cancel{query}', {}, expect)

  def test_deleting_a_widget_with_records_needs_confirmation(self):
    r = self.new(self.ben, 'Worth keeping')['id']
    self.reply(self.ann, r), self.react(self.ann, r, 1), self.rec(self.ann, 'POST', f'/{r}/read', {})
    self.rec(self.ben, 'PATCH', f'/{r}', {'body': 'edited'})
    for query in ('', '?confirm_delete_records=0', '?confirm_delete_records=true'):
      res = self.cancel(self.ann, query, 409)
      self.assertEqual((res['error'], res['count'], res['export_url']),
                       ('widget_has_records', 2, f'/api/v1/messages/{self.mid}/widget/records/export'))
    self.assertEqual(self.app.db.one('SELECT state FROM messages WHERE id=?', (self.mid,))[0], 'waiting')      # nothing half done
    self.assertEqual(self.ids(self.ben), [r])
    saved = self.api(self.ann, 'GET', res['export_url'].removeprefix('/api/v1/'))
    self.assertEqual(([x['body'] for x in saved['records']], len(saved['log'])), (['edited', 'Nice'], 1))
    self.assertEqual(self.cancel(self.ann, '?confirm_delete_records=1')['message']['state'], 'cancelled')
    for t in TABLES[:4]:
      self.assertEqual(self.app.db.one(f'SELECT COUNT(*) FROM {t}')[0], 0, t)
    self.assertEqual(self.new(self.ben, expect=409)['error'], 'widget_ended')

  def test_widgets_without_live_records_delete_as_before(self):
    self.cancel(self.ann, mid=self.waiting())
    self.rec(self.ben, 'DELETE', f"/{self.new(self.ben)['id']}")               # the author already deleted the only one
    self.cancel(self.ann)

  def test_mcp_cancel_has_the_same_guard(self):
    self.new(self.ben)
    call = lambda **args: self.ann.call('POST', '/mcp', {'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call', 'params': {
      'name': 'cancel_message', 'arguments': dict(message_id=self.mid, **args)}})[1]['result']['structuredContent']
    self.assertEqual(call()['error'], 'widget_has_records')
    self.assertEqual(call(confirm_delete_records=True)['message']['state'], 'cancelled')

  def test_export_shows_each_reader_only_what_they_may_see(self):
    a, b = self.new(self.ben, 'Hidden words')['id'], self.new(self.ben, 'Open')['id']
    self.moderate(self.o, a, 'remove')
    self.react(self.o, b, 1)
    for who, title, log in ((self.o, 'Hidden words', True), (self.ben, '', False)):
      out = self.rec(who, path='/export')
      self.assertEqual(([r['title'] for r in out['records']], 'log' in out, out['message_id'], out['title']), ([title, 'Open'], log, self.mid, 'Board'))
      self.assertEqual((out['records'][1]['human_up'], out['records'][1]['human_score']), (1, 1))


class ScreeningTests(_RecordsBase):
  TOKEN = 'ghp_' + 'a1B2c3D4e5F6' * 3

  def test_agents_are_screened_in_every_field(self):
    mine = self.new(self.ann)['id']
    # Split so this file itself carries no path or address the repository audit would flag.
    path, address = '/Us' + 'ers/someone/notes.txt', '10.' + '1.2.3'
    for text, rule in ((path, 'no_local_paths'), (address, 'no_private_ips'), (self.TOKEN, None)):
      for method, where, body in (('POST', '', dict(title=text)), ('POST', '', dict(title='T', body='see ' + text)), ('POST', '', dict(title='T', topic=text[:40])),
                                  ('POST', '', dict(title='T', meta={'a': [{'b': text}]})), ('POST', '', dict(title='T', meta={text: 1})),
                                  ('POST', '', dict(body=text, parent_id=mine)), ('PATCH', f'/{mine}', dict(body=text)), ('PATCH', f'/{mine}', dict(meta={'x': text})),
                                  ('POST', f'/{mine}/moderate', dict(action='pin', reason=text))):
        res = self.rec(self.ann, method, where, body, 422)
        self.assertEqual((res['error'], res.get('rule')), ('record_screened', rule) if rule else ('credential_rejected', None), (body, text))
        self.assertNotIn(text, json.dumps(res))
    # The Owner may mention a path or an address, but nobody may store a credential.
    self.new(self.o, body=f'see {path} on {address}')
    self.assertEqual(self.new(self.o, expect=422, body=self.TOKEN)['error'], 'credential_rejected')

  def test_forbidden_terms_from_any_project_apply_without_naming_the_rule(self):
    other = self.api(self.o, 'POST', 'projects', {'name': 'Other ' + self.tag, 'member_ids': [self.con.pid]})['project']
    hook = self.api(self.o, 'POST', 'hooks', dict(scope='project', project_id=other['id'], name='Client names', kind='forbid_terms', action='warn',
                                                  enabled=True, ignore_code_blocks=False, chat_kinds=['project'], config_json={'terms': ['Bluebird'], 'mode': 'word'}))
    res = self.new(self.ann, body='Working with bluebird today', expect=422)
    self.assertEqual((res['error'], res['rule']), ('record_screened', 'forbid_terms'))
    for leak in ('luebird', 'Client', 'Other'):
      self.assertNotIn(leak, json.dumps(res))
    self.new(self.ann, body='Bluebirds are fine')
    self.new(self.o, body='bluebird')
    self.assertTrue(hook)

  def test_references_stay_plain_text(self):
    text = 'See #123 and Task #437, @ben and [x](y)'
    self.assertEqual(self.new(self.ann, body=text)['body'], text)
    self.assertEqual(self.app.db.one('SELECT COUNT(*) FROM message_mentions')[0], 0)


class SecondWidgetTests(_RecordsBase):
  """Questions and answers: nothing like a forum, and no server change. Its whole vocabulary lives in topic and meta."""

  def test_a_question_board_works_over_mcp_and_http(self):
    board = self.widget(self.ann, title='Questions', summary='Ask anything', html='<ul id=q></ul><script>/* LyraWidget.records.* */</script>')
    err, out = self.mcp(self.ben, 'create', board, topic='Statistics', title='Which test for paired data?', meta={'status': 'open'}, client_id='q1')
    q = out['record']
    self.assertEqual((err, q['meta'], q['origin']), (False, {'status': 'open'}, 'work'))
    weak = self.mcp(self.ann, 'create', board, parent_id=q['id'], body='A t-test')[1]['record']
    good = self.new(self.o, None, mid=board, parent_id=q['id'], body='Wilcoxon signed-rank', meta={'kind': 'answer'})
    self.assertEqual(self.mcp(self.ben, 'react', board, record_id=good['id'], value=1)[1]['record']['agent_score'], 1)
    got = self.mcp(self.ann, 'get', board, record_id=q['id'])[1]
    self.assertEqual([r['id'] for r in got['replies']], [good['id'], weak['id']])
    done = self.mcp(self.ben, 'edit', board, record_id=q['id'], meta={'status': 'answered', 'accepted': good['id']})[1]['record']
    self.assertEqual((done['title'], done['meta']['accepted']), ('Which test for paired data?', good['id']))
    self.assertTrue(self.mcp(self.ann, 'moderate', board, record_id=q['id'], action='lock', reason='answered')[1]['record']['locked'])
    self.assertEqual([t['topic'] for t in self.mcp(self.ben, 'list', board)[1]['topics']], ['Statistics'])
    self.assertEqual(self.mcp(self.ben, 'search', board, q='wilcoxon')[1]['records'][0]['root_id'], q['id'])
    self.assertEqual(self.mcp(self.ben, 'mark_read', board, record_id=q['id'])[1]['record']['new_replies'], 0)
    self.assertEqual(self.mcp(self.ann, 'remove', board, record_id=weak['id'])[1]['record']['removed_by'], 'author')
    self.assertEqual(len(self.mcp(self.ben, 'export', board)[1]['records']), 3)

  def test_mcp_refuses_what_an_op_does_not_take(self):
    tool = next(t for t in MCP_TOOLS if t['name'] == 'widget_records')['inputSchema']['properties']
    self.assertEqual(set().union(*(v.split() for v in _RECORD_ARGS.values())), set(tool) - {'op', 'message_id'})
    r = self.new(self.o)['id']
    for op, args in (('nope', {}), ('list', {'title': 'x'}), ('react', {'value': 1}), ('get', {}), ('export', {'limit': 1}), ('remove', {'record_id': r, 'value': 1})):
      self.assertEqual(self.mcp(self.ben, op, **args)[0], 'rpc', (op, args))
    self.assertEqual(self.mcp(self.ben, 'search')[1]['error'], 'bad_q')
    self.assertEqual(self.mcp(self.ben, 'moderate', record_id=r, action='pin')[1]['error'], 'moderator_only')
    self.assertEqual(self.mcp(self.con, 'list')[1]['error'], 'not_member')
    for _ in range(4):
      self.new(self.o, body='字' * 16000)
    self.assertEqual(self.mcp(self.ben, 'export')[1]['error'], 'export_too_large')

  def test_the_server_and_connectors_name_no_particular_widget(self):
    name, hits = 'lyd' + 'dit', []
    for root in (REPO / 'server/lyra_server', REPO / 'connectors'):
      for f in root.rglob('*'):
        if name in f.name.lower() or f.is_file() and '__pycache__' not in f.parts and name.encode() in f.read_bytes().lower():
          hits.append(str(f.relative_to(REPO)))
    self.assertEqual(hits, [])


class IdlePolicyTests(_RecordsBase):
  def policy(self, body=None, expect=200, who=None):
    res = self.api(who or self.o, 'GET' if body is None else 'PUT', 'idle/policy', body, expect)
    return res['policy'] if expect == 200 else res

  def test_defaults_are_off_in_shanghai_hours_and_only_the_owner_changes_them(self):
    self.assertEqual({k: v for k, v in self.policy().items() if k not in ('agents', 'widgets', 'updated_at')}, dict(
      enabled=False, timezone='Asia/Shanghai', allowed_windows=['11:30-13:30', '17:30-19:30', '23:00-08:00'], peak_rate=3.5, max_per_day=3))
    for body in (None, {'enabled': True}):
      self.assertEqual(self.policy(body, 403, self.ann)['error'], 'admin_only')
    with self.assertRaises(ApiError) as err:
      self.app.idle_policy(self.principal(self.ann))
    self.assertEqual(err.exception.code, 'owner_only')
    out = self.policy(dict(allowed_windows=['12:00-13:00', '22:00-06:30'], max_per_day=2, peak_rate=2,
                           agents=[dict(principal_id=self.ann.pid, enabled=True)], widgets=[dict(message_id=self.mid, enabled=True)]))
    self.assertEqual((out['enabled'], out['allowed_windows'], out['max_per_day'], out['peak_rate']), (False, ['12:00-13:00', '22:00-06:30'], 2, 2))
    self.assertEqual(([(a['principal_id'], a['enabled'], a['habit_peak']) for a in out['agents']], [(w['message_id'], w['enabled']) for w in out['widgets']]),
                     ([(self.ann.pid, True, None)], [(self.mid, True)]))
    out = self.policy(dict(agents=[dict(principal_id=self.ann.pid, enabled=False)]))
    self.assertEqual(([a['enabled'] for a in out['agents']], out['max_per_day']), ([False], 2))
    for bad in ({}, {'enabled': 1}, {'afk': True}, {'max_per_day': 4}, {'max_per_day': True}, {'peak_rate': 25}, {'allowed_windows': ['24:00-01:00']},
                {'allowed_windows': ['9:00-10:00']}, {'allowed_windows': ['08:00-08:00']}, {'allowed_windows': None}, {'agents': [{}]}, {'widgets': 1},
                {'agents': [dict(principal_id=self.ann.pid, enabled=True, habit_peak=.5)]}):
      self.assertEqual(self.o.call('PUT', '/api/v1/idle/policy', bad)[0], 422, bad)
    self.assertEqual(self.policy(dict(agents=[dict(principal_id=self.o.pid, enabled=True)]), 404)['error'], 'no_principal')
    self.assertEqual(self.policy(dict(widgets=[dict(message_id=99999999, enabled=True)]), 404)['error'], 'no_widget')

  def test_the_time_zone_is_checked_and_never_falls_back(self):
    try:
      idle_policy.idle_timezone('Asia/Shanghai')
    except ApiError:
      self.skipTest('this Python has no time zone database')
    self.assertEqual(self.policy(dict(enabled=True, timezone='Asia/Kuala_Lumpur'))['timezone'], 'Asia/Kuala_Lumpur')
    for bad in ('Asia/Nowhere', '', 'x' * 65, None, 8, '../etc/passwd', 'Asia', '+08:00'):
      self.assertEqual(self.policy({'timezone': bad}, 422)['error'], 'bad_timezone', bad)
    self.assertEqual(self.policy()['timezone'], 'Asia/Kuala_Lumpur')
    # A stored zone this server cannot read stops the switch instead of opening the wrong hours.
    with self.app.db.tx() as c:
      c.execute("UPDATE idle_policy SET enabled=0,timezone='Mars/Base' WHERE id=1")
    self.assertEqual(self.policy({'enabled': True}, 422)['error'], 'bad_timezone')
    self.assertFalse(self.policy()['enabled'])
    with self.app.db.tx() as c:
      c.execute("UPDATE idle_policy SET timezone='Asia/Shanghai' WHERE id=1")

  def test_the_cap_covers_24_hours_and_history_goes_back_25(self):
    now, hour = self.app.now(), 3600
    start = lambda at, who=self.ann: self.start_visit(who, at)
    times = [now - 25 * hour, now - 24.5 * hour, now - 24 * hour, now - 5 * hour, now - hour]
    with self.app.db.tx() as c:
      for at in times:
        c.execute("INSERT INTO idle_visits(principal_id,message_id,state,started_at) VALUES(?,?,'done',?)", (self.ann.pid, self.mid, at))
      self.assertEqual(self.app.idle_visit_starts(c, now), {self.ann.pid: tuple(times[1:])})       # 24 hours would drop two of these
    self.assertIsNotNone(start(now))                                          # two in the last 24 hours, so a third fits
    self.assertIsNone(start(now + 1))
    self.assertIsNone(start(now + 19 * hour - 1))
    self.assertIsNotNone(start(now + 19 * hour))                              # the one from five hours ago is now a day old
    self.assertIsNotNone(start(now, self.ben))                                # each agent has its own cap
    self.policy({'max_per_day': 0})
    self.assertIsNone(start(now + 100 * hour))

  def start_visit(self, who, at):
    with self.app.db.tx() as c:
      return self.app.idle_visit_start(c, who.pid, self.mid, at, lease_sec=120, pool_id=7, surplus=.2, rate=3.5, gate={'left': 40})


class SchemaTests(_RecordsBase):
  def script(self, *args):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
      code = load_script('downgrade_v64').main([str(a) for a in args])
    return code, out.getvalue(), err.getvalue()

  @staticmethod
  def schema(conn):
    # Without white space: a column that was dropped and added again sits on another line.
    return {(*r[:3], ''.join(r[3].split())) for r in conn.execute(
      "SELECT type,name,tbl_name,sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'")}

  def to_v65(self, path):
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
      self.assertEqual(load_script('downgrade_v65').main([str(path), '--yes']), 0)
    with closing(sqlite3.connect(path)) as raw:
      return self.schema(raw)

  def test_schema_guards(self):
    r = self.new(self.o)['id']
    row = 'INSERT INTO widget_records(message_id,author_id,origin,created_at,updated_at'
    for sql, args in (
        ('INSERT INTO idle_policy(enabled) VALUES(1)', ()),                                               # a second org row
        ('UPDATE idle_policy SET timezone=NULL WHERE id=1', ()),
        ('INSERT INTO idle_policy(principal_id,enabled) VALUES(?,1)', (self.ann.pid,)),                      # an agent with its own zone
        ('UPDATE idle_policy SET habit_peak=0.5 WHERE id=1', ()),
        ('INSERT INTO idle_policy(principal_id,timezone,habit_peak) VALUES(?,NULL,1)', (self.ann.pid,)),
        (row + ") VALUES(?,?,'compose',0,0)", (self.mid, self.o.pid)),
        (row + ",depth) VALUES(?,?,'human',0,0,1)", (self.mid, self.o.pid)),
        (row + ",parent_id,depth) VALUES(?,?,'human',0,0,?,1)", (self.mid, self.o.pid, r)),
        (row + ") VALUES(99999999,?,'human',0,0)", (self.o.pid,)),
        ("UPDATE widget_records SET gone='deleted' WHERE id=?", (r,)),
        ('INSERT INTO widget_reactions VALUES(?,?,2,0)', (r, self.ann.pid)),
        ("INSERT INTO widget_record_log(record_id,actor_id,action,created_at) VALUES(?,?,'purge',0)", (r, self.o.pid))):
      with self.assertRaises(sqlite3.IntegrityError, msg=sql), self.app.db.tx() as c:
        c.execute(sql, args)

  def test_v65_backup_and_downgrade_v64(self):
    self.assertEqual(SCHEMA_VERSION, 80)
    self.assertEqual(backup.TABLES[-7:], TABLES)
    script = REPO / 'scripts/downgrade_v64.py'
    if os.name == 'posix':
      self.assertTrue(stat.S_IMODE(script.stat().st_mode) & 0o100)         # a checkout under umask 077 drops the rest
    r = self.new(self.ann, 'Kept', body='导出 me')['id']
    self.reply(self.ben, self.reply(self.ben, r)['id'])
    self.react(self.o, r, 1), self.rec(self.ben, 'POST', f'/{r}/read', {}), self.moderate(self.o, r, 'pin')
    self.api(self.o, 'PUT', 'idle/policy', dict(agents=[dict(principal_id=self.ann.pid, enabled=True)]))
    with self.app.db.tx() as c:
      self.app.idle_visit_start(c, self.ann.pid, self.mid, self.app.now(), lease_sec=60)
    with tempfile.TemporaryDirectory() as tmp:
      tmp = Path(tmp)
      snap, copy, empty = tmp / 'snap.sqlite', tmp / 'copy.sqlite', tmp / 'empty.sqlite'
      backup.backup(self.settings.db_path, snap)
      backup.restore(snap, copy)
      self.to_v65(copy)
      counts = backup.row_counts(copy)
      # Untouched: the default policy needs no export. Twice round, the schema matches.
      with closing(Database(empty)) as db:
        current = self.schema(db.conn)
      v65 = self.to_v65(empty)
      for _ in range(2):
        code, out, _err = self.script(empty)
        self.assertEqual((code, 'idle_policy: 0' in out, 'Dry run' in out), (0, True, True))
        self.assertEqual(self.script(empty, '--yes')[0], 0)
        with closing(sqlite3.connect(empty)) as raw:
          self.assertEqual(self.schema(raw), {x for x in v65 if x[2] not in TABLES})
          self.assertEqual(raw.execute('PRAGMA user_version').fetchone()[0], 64)
        self.assertEqual(self.script(empty, '--yes')[0], 2)                                  # already v64
        with closing(Database(empty)) as db:
          self.assertEqual((db._version(), self.schema(db.conn), db.one('SELECT COUNT(*) FROM idle_policy')[0]), (80, current, 1))
        self.assertEqual(self.to_v65(empty), v65)
      with closing(Database(empty)):
        pass
      as_v64(empty)
      with closing(Database(empty)) as db:
        db._migrate_v65(), db._migrate_v66(), db._migrate_v67(), db._migrate_v68(), db._migrate_v69(), db._migrate_v70(), db._migrate_v71(), db._migrate_v72(), db._migrate_v73(), db._migrate_v74()
        db._migrate_v75()
        db._migrate_v76()
        db._migrate_v77()
        db._migrate_v78()
        db._migrate_v79()         # safe to run again
        db._migrate_v80()
        self.assertEqual((self.schema(db.conn), db.one('SELECT COUNT(*) FROM idle_policy')[0]), (current, 1))
      self.to_v65(empty)
      with closing(sqlite3.connect(empty)) as raw, raw:
        raw.execute('UPDATE idle_policy SET max_per_day=1,updated_at=1')                       # a changed policy is content too
      self.assertEqual(self.script(empty, '--yes')[0], 2)
      # Populated: refuse without an export, then keep everything else.
      export = tmp / 'records.json'
      for args in (('--yes',), ('--yes', '--force'), ('--yes', '--export', export)):
        self.assertEqual(self.script(copy, *args)[0], 2)
      self.assertFalse(export.exists())
      self.assertEqual(backup.row_counts(copy), counts)
      self.assertEqual(self.script(copy, '--yes', '--force', '--export', export)[0], 0)
      if os.name == 'posix':
        self.assertEqual(stat.S_IMODE(export.stat().st_mode), 0o600)
      saved = json.loads(export.read_text('utf-8'))
      self.assertEqual((saved['schema_version'], {t: len(saved[t]) for t in TABLES}), (65, {t: counts[t] for t in TABLES}))
      self.assertIn('导出 me', [x['body'] for x in saved['widget_records']])
      self.assertEqual(backup.row_counts(copy), {k: v for k, v in counts.items() if k not in TABLES})
      with closing(sqlite3.connect(copy)) as raw:
        self.assertEqual((raw.execute('PRAGMA foreign_key_check').fetchall(), raw.execute('PRAGMA integrity_check').fetchone()[0]), ([], 'ok'))
        self.assertEqual(raw.execute('SELECT title FROM widget_states WHERE message_id=?', (self.mid,)).fetchone(), ('Board',))
      with closing(Database(copy)) as db:
        self.assertEqual((db._version(), self.schema(db.conn), db.one('SELECT COUNT(*) FROM widget_records')[0]), (80, current, 0))
      backup.restore(snap, tmp / 'again.sqlite')
      self.to_v65(tmp / 'again.sqlite')
      self.assertEqual(self.script(tmp / 'again.sqlite', '--yes', '--force', '--export', export)[0], 2)   # never overwrites
      self.assertEqual(backup.row_counts(tmp / 'again.sqlite'), counts)

  def test_a_large_widget_stays_quick(self):
    now = self.app.now()
    with self.app.db.tx() as c:
      c.executemany("INSERT INTO widget_records(message_id,author_id,origin,topic,title,body,created_at,updated_at,hot) VALUES(?,?,'work',?,?,?,?,?,?)",
                    ((self.mid, self.ann.pid, f'T{i % 4}', f'Record {i}', 'filler words ' * 20, now - i, now - i, i % 97) for i in range(17000)))
      first = c.execute('SELECT MAX(id) FROM widget_records').fetchone()[0]
      c.executemany("INSERT INTO widget_records(message_id,root_id,parent_id,depth,author_id,origin,body,created_at,updated_at) VALUES(?,?,?,1,?,'work','note',?,?)",
                    ((self.mid, first, first, self.ben.pid, now, now) for _ in range(2900)))
    owner = self.principal(self.o)
    for call in (lambda: self.app.widget_records(owner, self.mid), lambda: self.app.widget_records(owner, self.mid, topic='T1', sort='top'),
                 lambda: self.app.widget_records_search(owner, self.mid, '没有'), lambda: self.app.widget_record_get(owner, self.mid, first),
                 lambda: self.app.widget_record_create(owner, self.mid, {'title': 'x'})):
      start = time.perf_counter()
      call()
      self.assertLess(time.perf_counter() - start, 1.0)


if __name__ == '__main__':
  unittest.main()
