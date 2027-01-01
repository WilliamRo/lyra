"""Task #565. Pictures of the window: who gets one, what may be in it, and that nothing of it stays."""
import argparse
import base64
from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import types
import unittest
from unittest.mock import patch

TESTS = Path(__file__).resolve().parent
sys.path[:0] = [str(TESTS.parent), str(TESTS), str(TESTS.parents[1] / 'connectors/lyra-link/scripts')]
from lyra_server import screen, screen_capture, screen_picture as pictures
import lyra_link
from lyralib import store
import test_task549_screen as guide
import test_task561_screen as leases

try:
  from PIL import Image, PngImagePlugin
except ImportError:
  Image = None


OWNER_ONLY = """
$ErrorActionPreference = 'Stop'
$me = [Security.Principal.WindowsIdentity]::GetCurrent().User
$acl = Get-Acl -LiteralPath $env:TEST_FILE
$rules = @($acl.GetAccessRules($true, $true, [Security.Principal.SecurityIdentifier]))
if (!$acl.AreAccessRulesProtected -or $rules.Count -ne 1 -or $rules[0].IsInherited -or
    $rules[0].IdentityReference -ne $me -or $rules[0].AccessControlType -ne 'Allow' -or
    $rules[0].FileSystemRights -ne 'FullControl') { throw 'Expected a private file' }
"""


def drawn(size=(144, 90), kind='PNG', color='orange', **args):
  buf = io.BytesIO()
  (color if isinstance(color, Image.Image) else Image.new('RGB', size, color)).save(buf, format=kind, **args)
  return base64.b64encode(buf.getvalue()).decode()


class PictureCase(leases.Unified):
  """One agent, one project chat, one page that answers like the board's own."""

  def act(self, op, expected=200, who=None, **args):
    if op in ('visible', 'picture'):
      args.setdefault('grant_epoch', self.epoch)
      args.setdefault('n', 1)
    return super().act(op, expected, who, **args)

  def start(self, pictures=True, **kwargs):
    return super().start(**({'pictures': True} if pictures else {}), **kwargs)

  def write(self, body='Notes', who=None, chat=None):
    return self.api(who or self.author, 'POST', (chat or self.chat) + '/messages', dict(body=body))['message']['id']

  def page(self, *mids):
    return dict(at='chat', conversation_id=self.cid, message_ids=list(mids), protected=False,
                elements=[dict(id=f'm:{mid}', box=[.1, .2, .3, .1]) for mid in mids])

  def asked(self, fmt='both', **args):
    """The agent asks, the page takes the step. Returns the waiting call, the command and the step."""
    self.clock.advance(2)
    f, key = self.command(action='look', format=fmt, **args)
    return f, key, self.act('claim', command_id=key, step_ack=True)['steps'][0]

  def send(self, key, page, ids=(), expected=200, **args):
    body = dict(dict(status='ok', page=page, ids=list(ids), viewport=[1440, 900], image_b64=drawn()), **args)
    return self.act('picture', expected, command_id=key, **body)

  def refused(self, answer, reason):
    self.assertEqual((answer['status'], answer['blocked_reason'], answer['usable_now']), ('blocked', reason, False))
    self.assertNotIn('image', answer)

  def reads(self):
    """Chats that someone who has not joined them has read through this tool, as the server wrote them down."""
    return [r[0] for r in self.app.db.all("SELECT conversation_id FROM mcp_read_all_audit WHERE tool='screen' ORDER BY rowid")]

  def call(self, **args):
    """The whole MCP answer, not only its JSON."""
    status, out = self.author.call('POST', '/mcp', {'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call',
                                                    'params': {'name': 'screen', 'arguments': args}})
    self.assertEqual(status, 200)
    return out['result']


for name in dir(leases.Unified):                # its helpers are needed here, its tests run in their own module
  if name.startswith('test_'):
    setattr(PictureCase, name, None)


@unittest.skipUnless(Image, 'Pictures need Pillow')
class PictureTests(PictureCase):
  def test_formats_are_typed_and_plain_json_stays_as_it_was(self):
    self.start()
    for bad in (dict(format='png'), dict(format=1), dict(include_chalk='no'), dict(format='both', width=100)):
      self.assertEqual(self.api(self.author, 'POST', 'screen/tool', dict(bad, action='look'), 422)['error'], 'invalid_params')
    look = dict(op='look', format='image')
    for steps in ([look, dict(op='look')], [look, look], [dict(op='look', format='svg')]):
      self.assertEqual(self.api(self.author, 'POST', 'screen/tool',
                                dict(action='run', run_id='early', steps=steps), 422)['error'], 'invalid_params')
    mid = self.write()
    for args in ({}, dict(format='json'), dict(format='json', include_chalk=False)):
      f, key = self.command(action='look', **args)
      claim = self.act('claim', command_id=key, step_ack=True)
      self.assertEqual(claim['steps'], [dict(n=1, op='look', args={})])
      self.assertEqual(claim['deadline'], self.app.now() + 5)
      self.act('visible', 409, command_id=key, page=self.page(mid), ids=[])
      self.send(key, self.page(mid), expected=409)
      self.act('ack', command_id=key, status='ok', page=self.page(mid))
      self.assertEqual(set(f.result(1)), {'at', 'conversation_id', 'message_ids', 'elements'})
    found = self.probe('look')
    self.assertEqual(found['limits']['picture'], dict(per_minute=12, apart_sec=2, max_bytes=524288, max_pixels=1500000,
                                                      max_edge=2000, mime_types=['image/png', 'image/jpeg']))
    self.assertIs(found['window']['pictures'], True)
    info = found['operations']['look']
    self.assertEqual(info['example'], dict(action='look', format='json'))
    self.assertEqual(info['schema']['properties']['format']['enum'], ['json', 'image', 'both'])
    self.assertEqual(info['schema']['required'], ['action'])
    steps = self.probe('run')['operations']['run']['schema']['properties']['steps']['items']['properties']
    self.assertEqual(set(steps) & {'format', 'include_chalk'}, {'format', 'include_chalk'})
    self.app.settings.screen_control_v2 = False
    self.restart()
    self.assertEqual(self.api(self.author, 'POST', 'screen/tool', dict(action='look', format='json'), 404)['error'], 'not_found')
    self.assertEqual(self.tool('look', format='json')['error'], 'invalid_params')

  def test_both_formats_over_mcp_and_rest(self):
    self.start()
    mid = self.write()
    page, ids = dict(self.page(mid), composer='empty'), [f'c:{self.cid}', f'b:{mid}']
    f, key, step = self.asked('both')
    self.assertEqual(step, dict(n=1, op='look', args=dict(format='both', include_chalk=True)))
    seen = self.act('visible', command_id=key, page=page, ids=ids + ['b:999999', 't:7'])
    self.assertEqual(seen, dict(now=self.app.now(), ids=ids))
    self.assertEqual(self.send(key, page, ids), dict(now=self.app.now(), next=False))
    answer = f.result(1)
    self.assertEqual(answer['message_ids'], [mid])
    self.assertEqual(answer['elements'][0]['id'], f'm:{mid}')
    image = answer['image']
    self.assertEqual({k: image[k] for k in image if k != 'bytes'},
                     dict(width=144, height=90, mime_type='image/png', includes_chalk=True, coord_space='viewport_0_1'))

    # MCP: a block of its own, and nothing of it in the JSON.
    self.clock.advance(2)
    f = self.pool.submit(self.call, action='look', format='image', include_chalk=False)
    key = self.wait_key()
    self.assertEqual(self.act('claim', command_id=key, step_ack=True)['steps'][0]['args'], dict(format='image', include_chalk=False))
    self.send(key, page, ids, image_b64=drawn(kind='JPEG'))
    out = f.result(1)
    text, block = out['content']
    self.assertEqual((block['type'], block['mimeType']), ('image', 'image/jpeg'))
    raw = base64.b64decode(block['data'])
    self.assertTrue(raw.startswith(b'\xff\xd8'))
    self.assertEqual(out['structuredContent'], dict(at='chat', conversation_id=self.cid, image=dict(
      width=144, height=90, mime_type='image/jpeg', bytes=len(raw), includes_chalk=False, coord_space='viewport_0_1')))
    self.assertEqual(json.loads(text['text']), out['structuredContent'])

    # REST: as text beside the facts.
    self.clock.advance(2)
    f = self.pool.submit(self.api, self.author, 'POST', 'screen/tool', dict(action='look', format='both'))
    key = self.wait_key()
    self.act('claim', command_id=key, step_ack=True)
    self.send(key, page, ids)
    image = f.result(1)['image']
    self.assertEqual(len(base64.b64decode(image['data_base64'])), image['bytes'])
    self.assertNotIn('data', image)

  def wait_key(self):
    for _ in range(200):
      key = self.status().get('command_id')
      if key:
        return key
      guide.time.sleep(.01)
    self.fail('no command')

  def test_last_step_of_a_run_brings_the_picture(self):
    page, ids = self.deck(), []
    mid = page['message_id']
    ids = [f'w:{mid}', f'b:{mid}']
    self.start()
    for fmt in ('both', 'image'):
      self.clock.advance(3)
      seq = dict(action='run', run_id='walk-' + fmt[0], steps=[
        dict(op='go', target=dict(kind='widget', message_id=mid)), dict(op='look', format=fmt, include_chalk=False)])
      f, key = self.command(**seq)
      cmd = self.act('claim', command_id=key, page=dict(at='projects'), step_ack=True)
      self.act('visible', 409, command_id=key, page=page, ids=ids)             # not yet its turn
      cmd = self.act('ack', command_id=key, n=1, status='ok', page=page)
      self.assertEqual(cmd['steps'], [dict(n=2, op='look', args=dict(format=fmt, include_chalk=False))])
      self.act('visible', 409, command_id=key, n=1, page=page, ids=ids)
      self.assertEqual(self.act('visible', command_id=key, n=2, page=page, ids=ids)['ids'], ids)
      self.assertFalse(self.send(key, page, ids, n=2)['next'])
      result = f.result(1)
      self.assertEqual([r['status'] for r in result['results']], ['ok', 'ok'])
      self.assertEqual(result['image']['width'], 144)
      self.assertIs(result['image']['includes_chalk'], False)
      self.assertEqual('elements' in result['scene'], fmt == 'both')
      self.assertEqual(result['scene']['frame']['msg_id'], mid)
      # What is kept of a run to answer it twice holds no picture.
      again = self.api(self.author, 'POST', 'screen/tool', seq)
      self.assertTrue(again['replay'])
      self.assertFalse({'image', 'scene'} & set(again))
      self.assertNotIn('image', repr(self.screen.active.lease.receipts))

  def test_rights_are_the_agents_own(self):
    team = self.agent(self.own, f'opal{self.seq}')
    kinds = self.api(self.own, 'POST', 'projects', {'name': 'Elsewhere', 'member_ids': [team.pid]})['project']
    away, far = kinds['conversation_id'], f"conversations/{kinds['conversation_id']}"
    task = lambda project, who: self.api(self.own, 'POST', f"projects/{project['id']}/tasks",
                                         {'title': 'Task', 'assignee_ids': [who.pid]})['task']
    mine, other = task(self.project, self.author), task(kinds, team)
    said, hidden = self.write(), self.write(who=team, chat=far)
    card = self.write('Look\n```lyra-questions\n' + json.dumps(dict(questions=[dict(
      id='a', kind='choice', label='Which one?', options=['One', 'Two'])])) + '\n```')
    deck, withdrawn = self.deck()['message_id'], self.write('Withdrawn')
    visitor = self.agent(self.own, f'mira{self.seq}')
    dm = self.api(self.own, 'POST', 'messages', {'to': self.author.pid, 'body': 'Hello'})['message']
    with self.app.db.tx() as c:
      human = c.execute("INSERT INTO conversations(kind,dm_pair_key,created_at) VALUES('human_dm','two',1)").lastrowid
      c.execute('INSERT INTO conversation_members VALUES(?,?)', (human, self.author.pid))
      c.execute("UPDATE messages SET state='cancelled' WHERE id=?", (withdrawn,))
      c.execute('INSERT INTO conversation_members VALUES(?,?)', (self.cid, visitor.pid))
      sql = ('INSERT INTO comment_threads(parent_message_id,conversation_id,quote_text,created_at,updated_at,created_by) '
             "VALUES(?,?,'Notes',1,1,?)")
      thread = c.execute(sql, (said, self.cid, self.author.pid)).lastrowid
      foreign = c.execute(sql, (hidden, away, team.pid)).lastrowid
    theirs = self.api(visitor, 'POST', self.chat + '/widgets', dict(html='<b>Mine</b>', mode='static', title='Mine', summary='Mine'), 201)['message']['id']
    with self.app.db.tx() as c:
      c.execute("UPDATE principals SET kind='guest' WHERE id=?", (visitor.pid,))
    free = self.entry('Review')
    locked = self.entry('Private', locked=True)
    self.start()
    page, before = self.page(said), self.reads()
    good = [f'c:{self.cid}', f'c:{dm["conversation_id"]}', f'c:{mine["conversation_id"]}', f'b:{said}', f'm:{said}', f'b:{card}',
            f'b:{deck}', f'm:{deck}', f'w:{deck}', f't:{mine["id"]}', f'p:{self.project["id"]}', f'h:{thread}', f'e:{free}']
    bad = [f'c:{away}', f'c:{human}', 'c:99999', f'b:{hidden}', f'm:{hidden}', f'm:{card}', f'b:{withdrawn}', f'w:{said}', f'w:{theirs}', f'b:{theirs}', f'm:{theirs}',
           f't:{other["id"]}', f'p:{kinds["id"]}', f'h:{foreign}', f'e:{locked}']
    f, key, _ = self.asked()
    self.assertEqual(self.act('visible', command_id=key, page=page, ids=bad + good + good)['ids'], good)
    for ids in (['x:1'], ['b:0'], ['b:01'], ['b:-1'], [5], 'b:1', None, [f'b:{said}'] * 601, ['b:1 ']):
      self.clock.advance(0)
      self.screen.active.command.shot.asks = 0
      self.act('visible', 422, command_id=key, page=page, ids=ids)
    # One single thing that may not be seen, and the picture is gone. The JSON is fine.
    self.send(key, page, good + [f'b:{hidden}'])
    answer = f.result(1)
    self.assertEqual(answer['image_error'], 'unavailable')
    self.assertEqual(answer['message_ids'], [said])
    self.assertNotIn('image', answer)
    self.assertEqual(self.reads(), before)

  def entry(self, title, locked=False):
    return self.api(self.own, 'POST', 'calendar/entries', dict(title=title, day_date='2029-05-04', start_minute=600, end_minute=625,
                                                                locked=locked), 201)['entry']['id']

  def test_a_seat_that_reads_all_sees_the_open_chat_but_not_the_names_of_others(self):
    other = self.api(self.own, 'POST', 'projects', {'name': 'Quiet'})['project']['conversation_id']
    third = self.api(self.own, 'POST', 'projects', {'name': 'Third'})['project']['conversation_id']
    with self.app.db.tx() as c:
      c.execute('UPDATE principals SET mcp_read_all=1 WHERE id=?', (self.pid,))
      c.execute("INSERT INTO presence(principal_id,connector) VALUES(?,'mcp') ON CONFLICT(principal_id) "
                "DO UPDATE SET connector='mcp'", (self.pid,))
    self.start()
    page = dict(at='chat', conversation_id=other, message_ids=[], protected=False)
    ids, before = [f'c:{other}', f'c:{third}', f'c:{self.cid}'], self.reads()
    f, key, _ = self.asked()
    self.assertEqual(self.act('visible', command_id=key, page=page, ids=ids)['ids'], [f'c:{other}', f'c:{self.cid}'])
    self.assertEqual(self.reads(), before)          # asking discloses nothing
    self.send(key, page, [f'c:{other}', f'c:{self.cid}'])
    self.assertIn('image', f.result(1))
    self.assertEqual(self.reads(), before + [other])
    # Behind a dialog the page says which chat is open.
    board = dict(at='projects')
    f, key, _ = self.asked()
    self.assertEqual(self.act('visible', command_id=key, page=board, ids=ids, conversation_id=third)['ids'], [f'c:{third}', f'c:{self.cid}'])
    self.send(key, board, [f'c:{third}'], conversation_id=third)
    self.assertIn('image', f.result(1))
    # One that is dropped on its way has shown nothing, and neither has the page with it.
    fourth = self.api(self.own, 'POST', 'projects', {'name': 'Fourth'})['project']['conversation_id']
    page, before = dict(page, conversation_id=fourth), self.reads()
    for run in (False, True):
      with self.subTest(run=run):
        self.clock.advance(3)
        if run:
          f, key = self.command(action='run', run_id='unseen', steps=[dict(op='clear_all'), dict(op='look', format='image')])
          self.act('claim', command_id=key, page=page, step_ack=True)
          self.act('ack', command_id=key, n=1, status='ok', page=page)
        else:
          f, key, _ = self.asked('image')
        with patch.object(pictures, 'clear', side_effect=[([f'c:{fourth}'], {fourth}), ([], set())]):
          self.send(key, page, [f'c:{fourth}'], n=1 + run)
          self.refused(f.result(1), 'unavailable')
        self.assertEqual(self.reads(), before)

  def test_rights_withdrawn_between_the_two_requests(self):
    mid = self.write()
    free = self.entry('Review')
    self.start()
    page, ids = self.page(mid), [f'c:{self.cid}', f'b:{mid}', f'e:{free}']
    for fmt in ('both', 'image'):
      with self.subTest(fmt):
        self.app.screen.active.lease.must_reobserve = True
        f, key, _ = self.asked(fmt)
        self.assertEqual(self.act('visible', command_id=key, page=page, ids=ids)['ids'], ids)
        with self.app.db.tx() as c:
          c.execute('UPDATE calendar_entries SET locked=1 WHERE id=?', (free,))
        self.send(key, page, ids)
        answer = f.result(1)
        if fmt == 'image':
          self.refused(answer, 'unavailable')
        else:
          self.assertEqual((answer['image_error'], answer['message_ids']), ('unavailable', [mid]))
        # Valid JSON is an observation. No picture and no JSON is none.
        self.assertEqual(self.app.screen.active.lease.must_reobserve, fmt == 'image')
        with self.app.db.tx() as c:
          c.execute('UPDATE calendar_entries SET locked=0 WHERE id=?', (free,))
    # The whole chat: then the page itself is private.
    f, key, _ = self.asked()
    self.act('visible', command_id=key, page=page, ids=ids)
    with self.app.db.tx() as c:
      c.execute('DELETE FROM conversation_members WHERE conversation_id=? AND principal_id=?', (self.cid, self.pid))
      c.execute('DELETE FROM project_members WHERE principal_id=?', (self.pid,))
    self.assertEqual(self.act('visible', command_id=key, page=page, ids=ids), dict(now=self.app.now(), private=True, ids=[]))
    self.send(key, page, ids)
    self.assertEqual(f.result(1), dict(at='private', image_error='protected'))

  def test_rights_withdrawn_while_the_answer_is_on_its_way(self):
    mid = self.write()
    self.start()
    page, ids, real = self.page(mid), [f'b:{mid}'], pictures.clear
    for fmt in ('both', 'image'):
      with self.subTest(fmt):
        self.app.screen.active.lease.must_reobserve = True
        f, key, _ = self.asked(fmt)
        calls = []

        def clear(app, c, *args):
          calls.append(1)
          if len(calls) == 2:
            c.execute("UPDATE messages SET state='cancelled' WHERE id=?", (mid,))
          return real(app, c, *args)
        with patch.object(pictures, 'clear', clear):
          self.send(key, page, ids)
          answer = f.result(1)
        self.assertEqual(len(calls), 2)
        if fmt == 'image':
          self.refused(answer, 'unavailable')
        else:
          self.assertEqual((answer['image_error'], 'image' in answer), ('unavailable', False))
        self.assertEqual(self.app.screen.active.lease.must_reobserve, fmt == 'image')
        with self.app.db.tx() as c:
          c.execute("UPDATE messages SET state='delivered' WHERE id=?", (mid,))

  def test_a_run_for_a_picture_alone_ends_the_same_way_whenever_it_fails(self):
    mid = self.write()
    self.start()
    page, real, ends = self.page(mid), pictures.clear, []
    for fmt, moment in (('image', 1), ('image', 2), ('both', 2)):                # as the picture arrives, and as it is handed over
      with self.subTest(fmt=fmt, moment=moment):
        seq = dict(action='run', run_id=f'{fmt}-{moment}', steps=[dict(op='clear_all'), dict(op='look', format=fmt)])
        self.clock.advance(3)
        f, key = self.command(**seq)
        self.act('claim', command_id=key, page=page, step_ack=True)
        self.act('ack', command_id=key, n=1, status='ok', page=page)
        calls = []

        def clear(app, c, *args):
          calls.append(1)
          if len(calls) == moment:
            c.execute("UPDATE messages SET state='cancelled' WHERE id=?", (mid,))
          return real(app, c, *args)
        with patch.object(pictures, 'clear', clear):
          self.send(key, page, [f'b:{mid}'], n=2)
          answer = f.result(1)
        self.assertEqual(len(calls), moment)
        again = self.api(self.author, 'POST', 'screen/tool', seq)
        self.assertEqual(again, dict({k: answer[k] for k in ('run_id', 'status', 'results')}, replay=True))
        last = [(e['event_kind'], e['outcome'], e['reason']) for e in self.history()][:2]
        if fmt == 'image':
          self.refused(answer, 'unavailable')
          self.assertNotIn('scene', answer)
          self.assertEqual(answer['results'][-1], dict(n=2, op='look', status='blocked', blocked_reason='unavailable'))
          ends.append({k: v for k, v in answer.items() if k != 'run_id'})
        else:
          self.assertEqual((answer['status'], answer['image_error'], 'image' in answer), ('ok', 'unavailable', False))
          self.assertEqual((answer['scene']['at'], answer['results'][-1]), ('chat', dict(n=2, op='look', status='ok')))
        self.assertEqual(last[0], ('run', 'blocked', 'unavailable'))
        self.assertEqual(last[1] == ('run', 'ok', 'picture'), moment == 2)       # taken, and then not handed over
        self.assertFalse(self.screen.active.lease.must_reobserve)
        with self.app.db.tx() as c:
          c.execute("UPDATE messages SET state='delivered' WHERE id=?", (mid,))
    self.assertEqual(*ends)

  def test_only_the_bound_page_and_only_while_the_look_lasts(self):
    mid = self.write()
    self.start()
    page, ids = self.page(mid), [f'b:{mid}']
    f, key, _ = self.asked()
    for op in ('visible', 'picture'):
      body = dict(command_id=key, page=page, ids=ids, status='ok', viewport=[1440, 900], image_b64=drawn())
      for bad in (dict(grant_epoch=self.epoch + 1), dict(grant_epoch=None), dict(tab_id=guide.OTHER), dict(session_id='stale'),
                  dict(command_id='other'), dict(n=2), dict(n=True), dict(n=None)):
        self.assertEqual(self.act(op, 409, **dict(body, **bad))['error'], 'stale_command', bad)
      code, _ = self.author.call('POST', '/api/v1/screen/' + op, dict(body, session_id=self.session, tab_id=guide.TAB,
                                                                     grant_epoch=self.epoch, n=1))
      self.assertIn(code, (401, 403))
    self.send(key, page, ids)
    self.assertIn('image', f.result(1))
    self.send(key, page, ids, expected=409)                                    # once
    # Stopped, loaded again, or too late: nothing is taken.
    for end in ('stop', 'reload', 'late'):
      with self.subTest(end):
        f, key, _ = self.asked('image')
        self.act('visible', command_id=key, page=page, ids=ids)
        if end == 'stop':
          self.act('stop')
        elif end == 'reload':
          self.status(load='second-document')
        else:
          self.clock.advance(12)
        self.act('visible', 409, command_id=key, page=page, ids=ids)
        self.send(key, page, ids, expected=409)
        self.assertEqual(f.result(1)['status'], 'unknown')
        if end == 'stop':
          self.start()
        elif end == 'reload':
          self.load, self.epoch = 'second-document', self.epoch + 1

  def test_an_interrupted_run_gives_no_picture(self):
    mid = self.write()
    self.start()
    page, ids = self.page(mid), [f'b:{mid}']
    f, key = self.command(action='run', run_id='cut', steps=[dict(op='look', format='image')])
    self.act('claim', command_id=key, page=page, step_ack=True)
    self.assertEqual(self.act('visible', command_id=key, page=page, ids=ids)['ids'], ids)
    self.act('activity', grant_epoch=self.epoch, command_id=key, interrupt=True)
    self.act('visible', 409, command_id=key, page=page, ids=ids)
    self.send(key, page, ids, expected=409)
    self.act('ack', command_id=key, n=1, status='ok', page=page, interrupted=True)
    answer = f.result(1)
    self.assertEqual((answer['status'], answer['results'][0]['blocked_reason']), ('interrupted', 'interrupted'))
    self.assertNotIn('image', answer)
    self.assertTrue(self.screen.active.lease.must_reobserve)

  def test_stop_while_the_picture_is_read(self):
    """The bytes are decoded outside the lock. What happens meanwhile counts."""
    mid = self.write()
    self.start()
    f, key, _ = self.asked('image')
    real = pictures.decode

    def decode(data):
      out = real(data)
      self.assertTrue(self.screen.active.command.shot.uploading)
      self.send(key, self.page(mid), [f'b:{mid}'], expected=409)               # one at a time
      self.act('stop')
      return out
    with patch.object(pictures, 'decode', decode):
      self.send(key, self.page(mid), [f'b:{mid}'], expected=409)
    self.assertEqual(f.result(1)['status'], 'unknown')

  def test_older_grants_give_json_only(self):
    mid = self.write()
    page = self.page(mid)
    self.start(pictures=False)
    self.assertIs(self.tool('discover', op='ask')['window']['pictures'], False)
    self.clock.advance(2)
    answer = self.tool('look', format='image')
    self.assertEqual((answer['status'], answer['clears']), ('limited', 'owner'))
    self.assertNotIn('command_id', self.status())                              # the page is not even asked
    self.clock.advance(2)
    answer = self.tool('run', run_id='again', steps=[dict(op='clear_all'), dict(op='look', format='image')])
    self.assertEqual(answer['status'], 'limited')
    f, key = self.command(action='look', format='both')
    self.assertEqual(self.act('claim', command_id=key, step_ack=True)['steps'][0]['args'], {})
    self.send(key, page, [], expected=409)
    self.act('ack', command_id=key, status='ok', page=page)
    answer = f.result(1)
    self.assertEqual((answer['image_error'], answer['message_ids']), ('limited', [mid]))
    self.clock.advance(2)
    f, key = self.command(action='run', run_id='again', steps=[dict(op='clear_all'), dict(op='look', format='both')])
    self.act('claim', command_id=key, step_ack=True)
    step, = self.act('ack', n=1, command_id=key, status='ok', page=page)['steps']
    self.assertEqual(step, dict(n=2, op='look', args={}))
    self.act('ack', n=2, command_id=key, status='ok', page=page)
    self.assertEqual(f.result(1)['image_error'], 'limited')
    # A grant without a lease, from a page of an earlier version.
    self.act('stop')
    self.session = self.act('start', agent_id=self.pid)['session']['id']
    self.assertEqual(self.tool('look', format='image')['status'], 'limited')

  def consents(self):
    return [r[0] for r in self.app.db.all("SELECT key FROM meta WHERE key GLOB 'screen_picture:*'")]

  def test_the_right_lasts_as_long_as_the_grant_even_over_a_restart(self):
    mid = self.write()
    grant = self.start()
    self.assertEqual(self.consents(), ['screen_picture:' + grant['id']])
    self.restart()
    self.assertIs(self.screen.active.pictures, True)
    self.epoch = self.status(load=self.load)['session']['grant_epoch']
    f, key, _ = self.asked('image')
    self.send(key, self.page(mid), [f'b:{mid}'])
    self.assertIn('image', f.result(1))
    for end in ('stop', 'replaced', 'expired', 'idle', 'off'):
      with self.subTest(end):
        if end == 'replaced':
          before = self.start()['id']
          after = self.start()['id']
          self.assertEqual(self.consents(), ['screen_picture:' + after])
          self.assertNotEqual(before, after)
        self.start() if not self.screen.active else None
        if end == 'stop' or end == 'replaced':
          self.act('stop')
        elif end == 'expired':
          self.clock.advance(7200)
          self.status()
        elif end == 'idle':
          self.clock.advance(900)
          self.restart()
        else:
          self.app.settings.screen_control_v2 = False
          self.restart()
          self.app.settings.screen_control_v2 = True
          self.restart()
        self.assertEqual(self.consents(), [])
    # One that a crash has left behind goes, and never comes to another grant.
    with self.app.db.tx() as c:
      c.execute("INSERT INTO meta(key,value) VALUES('screen_picture:old','1')")
    grant = self.start(pictures=False)
    self.restart()
    self.assertEqual(self.consents(), [])
    self.assertIs(self.screen.active.pictures, False)
    self.act('stop')
    for value in (1, 'true', None):
      self.start(pictures=False, **({} if value is None else dict(duration_sec=900)))
      self.assertIs(self.screen.active.pictures, False)
      self.act('stop')
    self.session = self.act('start', agent_id=self.pid, mode='unified', pictures='true')['session']['id']
    self.assertIs(self.screen.active.pictures, False)

  def test_private_pages_and_failures_of_the_page(self):
    mid = self.write()
    self.start()
    page = self.page(mid)
    for fmt in ('both', 'image'):
      for name, answer in dict(private=dict(page=dict(at='private'), protected=True), stale=dict(page=page, image_error='stale'),
                               unavailable=dict(page=page, image_error='unavailable'), unsupported=dict(page=page),
                               made_up=dict(page=page, image_error='<b>'), odd=dict(page=page, image_error=[1])).items():
        with self.subTest(fmt=fmt, name=name):
          self.screen.active.lease.must_reobserve = True
          self.screen.active.shots.clear()
          f, key, _ = self.asked(fmt)
          self.act('ack', command_id=key, status='ok', **answer)
          out, why = f.result(1), {'private': 'protected', 'made_up': 'unavailable', 'odd': 'unavailable'}.get(name, name)
          if fmt == 'image':
            self.refused(out, why)
          else:
            self.assertEqual(out['image_error'], why)
            self.assertEqual(out['at'], 'private' if name == 'private' else 'chat')
          self.assertEqual(self.screen.active.lease.must_reobserve, fmt == 'image' or name == 'private')
    # A picture of a page that says it is private is not even looked at.
    for more in (dict(protected=True), dict(page=dict(page, protected=True)), dict(page=dict(at='chat', conversation_id=99999))):
      self.screen.active.shots.clear()
      f, key, _ = self.asked()
      self.send(key, **dict(dict(page=page, ids=[f'b:{mid}']), **more))
      self.assertEqual(f.result(1), dict(at='private', image_error='protected'))
    # A page that cannot be looked at now says so, as ever.
    self.screen.active.shots.clear()
    f, key, _ = self.asked()
    self.act('ack', command_id=key, status='blocked', reason='hidden')
    self.refused(f.result(1), 'hidden')

  def test_limits(self):
    mid = self.write()
    self.start()
    page = self.page(mid)

    def one(fmt='both'):
      f, key = self.command(action='look', format=fmt)
      args = self.act('claim', command_id=key, step_ack=True)['steps'][0]['args']
      if args:
        self.send(key, page, [f'b:{mid}'])
      else:
        self.act('ack', command_id=key, status='ok', page=page)
      return f.result(1)
    self.clock.advance(2)
    self.assertIn('image', one())
    self.clock.advance(1)
    self.assertEqual(one()['image_error'], 'rate_limited')
    answer = self.tool('look', format='image')
    self.assertEqual((answer['status'], answer['clears'], answer['usable_now']), ('rate_limited', 'wait', False))
    self.assertEqual(self.observe(page)['message_ids'], [mid])                 # JSON has no such limit
    for _ in range(11):
      self.clock.advance(2)
      self.assertIn('image', one())
    self.clock.advance(2)
    self.assertEqual(one()['image_error'], 'rate_limited')
    self.clock.advance(60 - 12*2)
    self.assertIn('image', one())
    self.clock.advance(60)
    f, key, _ = self.asked()
    self.assertEqual(self.screen.active.command.deadline, self.app.now() + 12)
    for _ in range(4):
      self.act('visible', command_id=key, page=page, ids=[])
    self.assertEqual(self.act('visible', 429, command_id=key, page=page, ids=[])['error'], 'rate_limited')
    self.send(key, page, [])
    self.assertIn('image', f.result(1))

  def test_only_one_still_picture_of_the_windows_shape(self):
    still, second = Image.new('RGB', (160, 100), 'red'), Image.new('RGB', (160, 100), 'blue')
    noise = Image.effect_noise((1300, 1000), 90).convert('RGB')
    bad = dict(svg=base64.b64encode(b'<svg xmlns="http://www.w3.org/2000/svg"/>').decode(), text='not base64!', empty='', number=5,
               gif=drawn(kind='GIF'), webp=drawn(kind='WEBP'), animated=drawn(color=still, save_all=True, append_images=[second]),
               shape=drawn((160, 110)), many=drawn((1600, 1000)), long=drawn((2016, 20)), heavy=drawn(color=noise))
    self.assertGreater(len(bad['heavy']), 720000)
    for name, image in bad.items():
      with self.subTest(name), self.assertRaises(ValueError):
        pictures.decode(dict(image_b64=image, viewport=[2016, 20] if name == 'long' else [1300, 1000] if name == 'heavy' else [1600, 1000]))
    for size in ([1600], [1600, True], [0, 5], 'ab', None, [99999, 1]):
      with self.subTest(size=size), self.assertRaises(ValueError):
        pictures.decode(dict(image_b64=drawn((160, 100)), viewport=size))
    # What a browser may round.
    self.assertEqual(pictures.decode(dict(image_b64=drawn((333, 721)), viewport=[390, 844]))['height'], 721)
    # A tag with words in it does not come along, nor does a place.
    info = PngImagePlugin.PngInfo()
    info.add_text('Comment', 'a private note')
    exif = Image.Exif()
    exif[0x010e] = 'a private note'
    for image, kind in ((drawn((160, 100), pnginfo=info), 'image/png'), (drawn((160, 100), 'JPEG', exif=exif), 'image/jpeg'),
                        (drawn((160, 100), 'JPEG', comment=b'a private note'), 'image/jpeg'), (drawn((160, 100), 'JPEG', icc_profile=b'a private note'), 'image/jpeg')):
      out = pictures.decode(dict(image_b64=image, viewport=[1600, 1000]))
      self.assertIn(b'private note', base64.b64decode(image))
      self.assertNotIn(b'private note', out['data'])
      self.assertEqual((out['mime_type'], out['bytes']), (kind, len(out['data'])))
    # A browser packs PNG better than this library. Then it becomes a JPEG and not an error.
    grainy = Image.effect_noise((700, 438), 60).convert('L').convert('RGB')
    packed = drawn(color=grainy, optimize=True)
    size = len(base64.b64decode(packed))
    self.assertGreater(len(base64.b64decode(drawn(color=grainy))), size)
    with patch.object(screen_capture, 'MAX_BYTES', size):
      out = pictures.decode(dict(image_b64=packed, viewport=[1600, 1001]))
    self.assertEqual(out['mime_type'], 'image/jpeg')
    self.assertLessEqual(out['bytes'], size)
    mid = self.write()
    self.start()
    f, key, _ = self.asked()
    self.send(key, self.page(mid), [f'b:{mid}'], image_b64=bad['gif'])
    self.assertEqual(f.result(1)['image_error'], 'unavailable')

  def test_nothing_of_it_stays(self):
    mid = self.write()
    self.start()
    f, key, _ = self.asked('image')
    self.send(key, self.page(mid), [f'b:{mid}'], image_b64=drawn(color=Image.effect_noise((144, 90), 50).convert('RGB')))
    data = f.result(1)['image']
    self.assertGreater(data['bytes'], 4000)
    dump = '\n'.join(self.app.db.conn.iterdump())
    self.assertNotIn(base64.b64encode(b'\x89PNG').decode()[:5], dump)
    self.assertNotIn('89504E47', dump.upper())
    self.assertFalse(self.app.db.one("SELECT 1 FROM attachments"))
    look = next(e for e in self.history() if e['event_kind'] == 'look')
    self.assertEqual((look['outcome'], look['reason'], look['conversation_id']), ('ok', 'picture', None))
    self.assertIsNone(self.screen.active.command)
    f, key, _ = self.asked('both')
    self.act('ack', command_id=key, status='ok', page=self.page(mid), image_error='stale')
    f.result(1)
    self.assertEqual([e['reason'] for e in self.history() if e['event_kind'] == 'look'][:2], ['', 'picture'])


class PictureCommandLine(unittest.TestCase):
  def run_cli(self, *args, answer=None):
    sent = []

    def ask(body):
      sent.append(body)
      return json.loads(json.dumps(answer or {'at': 'chat'}))
    parser = argparse.ArgumentParser()
    lyra_link.screen_commands(parser.add_subparsers())
    with patch.object(lyra_link, '_client', lambda handle: types.SimpleNamespace(screen=ask)), \
         patch.object(lyra_link, '_resolve', lambda handle: handle), redirect_stdout(io.StringIO()) as buf:
      args = parser.parse_args(['screen', *args])
      args.handle = 'iris'
      lyra_link.screen_command(args)
    return sent, buf.getvalue()

  def test_the_picture_goes_into_a_file_and_never_to_the_terminal(self):
    data = base64.b64encode(b'\x89PNG picture').decode()
    answer = {'at': 'chat', 'image': {'width': 2, 'height': 1, 'mime_type': 'image/png', 'bytes': 12, 'data_base64': data}}
    with tempfile.TemporaryDirectory() as folder:
      out = Path(folder) / 'window.png'
      sent, text = self.run_cli('look', 'iris', '--format', 'both', '--no-chalk', '--out', str(out), answer=answer)
      self.assertEqual(sent, [{'action': 'look', 'format': 'both', 'include_chalk': False}])
      self.assertEqual(out.read_bytes(), b'\x89PNG picture')
      if os.name != 'nt':
        self.assertEqual(out.stat().st_mode & 0o077, 0)
      self.assertNotIn(data, text)
      self.assertEqual(json.loads(text)['image']['written_to'], str(out))
      steps = json.dumps([{'op': 'clear_all'}, {'op': 'look', 'format': 'image'}])
      self.assertEqual(self.run_cli('run', 'iris', '--run-id', 'a', '--steps', steps, '--out', str(out), answer=answer)[0][0]['action'], 'run')
      # No picture came: the JSON says why, and a file from before stays as it is.
      self.assertIn('limited', self.run_cli('look', 'iris', '--format', 'both', '--out', str(out), answer={'image_error': 'limited'})[1])
      for args in (['look', 'iris', '--format', 'image'], ['run', 'iris', '--run-id', 'a', '--steps', steps],
                   ['look', 'iris', '--out', str(out)], ['look', 'iris', '--format', 'both', '--out', str(Path(folder) / 'no' / 'a.png')]):
        with self.subTest(args), self.assertRaises(ValueError):
          self.run_cli(*args)
    self.assertEqual(self.run_cli('look', 'iris')[0], [{'action': 'look'}])

  def test_the_file_takes_no_permissions_from_its_folder(self):
    data, real = base64.b64encode(b'\x89PNG picture').decode(), store._private_windows_file
    answer = {'at': 'chat', 'image': {'width': 2, 'height': 1, 'mime_type': 'image/png', 'bytes': 12, 'data_base64': data}}

    def private(name):
      self.assertEqual(Path(name).stat().st_size, 0)         # closed before the first byte is in it
      real(name)
    with tempfile.TemporaryDirectory() as folder, patch.object(store, '_private_windows_file', side_effect=private) as guard, \
         patch.object(store, 'atomic_write_bytes', wraps=store.atomic_write_bytes) as write:
      out = Path(folder) / 'window.png'
      if os.name == 'nt':                                    # every user of this machine may read what is new in here
        subprocess.run(['icacls', folder, '/grant', '*S-1-5-32-545:(OI)(CI)R'], check=True, capture_output=True, timeout=15)
      self.run_cli('look', 'iris', '--format', 'both', '--out', str(out), answer=answer)
      self.assertEqual(out.read_bytes(), b'\x89PNG picture')
      self.assertIs(write.call_args.kwargs.get('private_acl'), True)
      self.assertEqual(guard.call_count, int(os.name == 'nt'))
      if os.name == 'nt':
        subprocess.run(['powershell.exe', '-NoProfile', '-NonInteractive', '-Command', OWNER_ONLY], check=True, capture_output=True,
                       env={**os.environ, 'TEST_FILE': str(out)}, creationflags=subprocess.CREATE_NO_WINDOW, timeout=15)


if __name__ == '__main__':
  unittest.main()
