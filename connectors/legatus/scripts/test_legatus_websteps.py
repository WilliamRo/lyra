"""Exercise §17.9 at the provider, progress publication and shared-task boundaries."""

from pathlib import Path
import asyncio
import threading
import unittest
from unittest.mock import Mock

from legatuslib.codex import CodexSession
from legatuslib.events import Summary, normalize
from legatuslib.session import LyraError, Session
from legatuslib.websteps import public_domain
from test_legatus_host import fixture


def acp(summary, ident, kind=None, *, update=False, **fields):
  packet = dict(sessionUpdate='tool_call_update' if update else 'tool_call', toolCallId=ident, **fields)
  if kind:
    packet['kind'] = kind
  for event in normalize(packet, Path.cwd(), steps=None if summary.guest else summary.steps):
    summary.consume(event)


def codex(summary, completed, **fields):
  adapter = CodexSession(Path.cwd(), summary.consume, work_steps=lambda: None if summary.guest else summary.steps)
  adapter.thought = None
  adapter.item(completed, dict(type='webSearch', id='x', **fields))


def emitted(summary):
  summary._last = summary._sent = None
  summary._dirty = True
  return summary.progress()


class WebStepsTests(unittest.TestCase):
  def test_packets_by_source_and_audience(self):
    query = 'synthetic winter weather'
    for guest in (False, True):
      for tagged in (True, False, None):
        for source in ('agy', 'grok', 'codex', 'q', 'search_query'):
          with self.subTest(guest=guest, tagged=tagged, source=source):
            s = Summary(guest=guest, tagged=tagged)
            if source == 'codex':
              codex(s, False, query='PRIVATE OPENING', action={'type':'search', 'query':'PRIVATE OPENING'})
            elif source == 'grok':
              acp(s, 'x', 'search', title='Web search:', rawInput={'variant':'WebSearch'})
            else:
              key = 'query' if source == 'agy' else source
              acp(s, 'x', 'search', rawInput={key:query}, title='PRIVATE TITLE')
            first = emitted(s)
            visible = query if tagged else 'Searched the web for ' + query
            generic = 'Searched the web'
            self.assertEqual(first['summary'], 'Searching the web')
            self.assertEqual(first['bullets'][0]['text'], generic if guest or source in ('codex','grok') else visible)
            if source == 'codex':
              codex(s, True, query='PRIVATE TOP LEVEL', results=['PRIVATE RESULTS'],
                    action={'type':'search', 'query':query, 'queries':['PRIVATE OTHER']})
            else:
              acp(s, 'x', update=True, status='completed',
                  rawOutput={'action':{'type':'search', 'query':query, 'sources':['PRIVATE SOURCES']}})
            row = {'state':'done', 'text':generic if guest else visible}
            if tagged and not guest:
              row['tag'] = 'search'
            final = emitted(s)
            self.assertEqual(final['bullets'], [row])
            self.assertEqual(emitted(s), final)
            self.assertNotIn(query, final.get('summary', ''))
            self.assertNotIn('PRIVATE', str((first, final, s.steps.find('x'))))
            if guest:
              self.assertFalse(s.steps.find('x').web_value)

  def test_only_matching_grok_completion_may_read_output(self):
    s = Summary(tagged=True)
    class NoRead(dict):
      def get(self, *args):
        raise AssertionError('Unexpected output read')
    for ident, kind, args in [('g', 'search', {'variant':'WebSearch'}), ('ordinary','search',{}), ('f','fetch',{})]:
      acp(s, ident, kind, rawInput=args)
    for ident, status in [('g','in_progress'),('ordinary','completed'),('f','completed'),('unknown','completed')]:
      acp(s, ident, update=True, status=status, rawOutput=NoRead())
    acp(s, 'g', update=True, status='completed', rawOutput={'action':{'type':'other', 'query':'private value'}})
    self.assertNotIn('private value', str(emitted(s)))

  def test_fetch_and_codex_action_switch(self):
    for guest in (False, True):
      for tagged in (True, False, None):
        for provider in ('grok', 'codex'):
          with self.subTest(guest=guest, tagged=tagged, provider=provider):
            s = Summary(guest=guest, tagged=tagged)
            uri = 'https://docs.python.org:8443/private?q#f'
            if provider == 'codex':
              codex(s, False, query=uri, action=None)
              self.assertEqual(emitted(s)['bullets'][0]['text'], 'Searched the web')
              codex(s, True, query=uri, action={'type':'openPage','url':uri}, results=['private result'])
            else:
              acp(s, 'x', _meta={'x.ai/tool':{'kind':'web_fetch'}}, rawInput={'url':uri}, title='Fetch: '+uri)
              first = emitted(s)
              self.assertEqual(first['summary'], 'Fetching a page')
              self.assertNotIn('private', str(first))
              acp(s, 'x', update=True, rawInput={'url':uri})
              acp(s, 'x', update=True, status='completed', rawOutput={'content':'private result'})
            text = 'Fetched a page' if guest else 'python.org' if tagged else 'Fetched a page from python.org'
            row = {'state':'done', 'text':text}
            if tagged and not guest:
              row['tag'] = 'fetch'
            final = emitted(s)
            self.assertEqual(final['bullets'], [row])
            self.assertEqual(emitted(s), final)
            self.assertNotIn('private', str((final, s.steps.find('x'))))

  def test_codex_fallback_requires_positive_search_action(self):
    for action, expected in [({'type':'search'}, 'fallback query'), ({'type':'search','query':'  '}, 'fallback query'),
                             (None, 'Searched the web'), ({'type':'findInPage'}, 'Searched the web'),
                             ({'type':'openPage'}, 'Fetched a page')]:
      s = Summary(tagged=True)
      codex(s, False, query='opening', action=None)
      codex(s, True, query='fallback query', action=action)
      self.assertEqual(emitted(s)['bullets'][0]['text'], expected)

  def test_domain_policy(self):
    for host, expected in [('docs.python.org.:8443', 'python.org'), ('user.github.io','user.github.io'),
                           ('www.bbc.co.uk','bbc.co.uk'), ('www.bücher.de','xn--bcher-kva.de'),
                           ('www.city.kawasaki.jp','city.kawasaki.jp'), ('foo.kawasaki.jp','')]:
      self.assertEqual(public_domain('https://'+host+'/path?a#b', set()), expected, host)
    for authority in ('user:pw@example.com', '127.1','2130706433','0x7f000001','0x7f.example.com',
                      '12.example.com','[::1]','[v1.example.com]', 'example.com\\@evil.com','ex%61mple.com','localhost','printer.local',
                      'jira.corp','nas.home.arpa','private.lan','secret.internal','localbox.example.com',
                      'prefixmarker.com','bad host.org','bad\tlabel.com','invalid_.com','-edge.com','xn--.com',
                      'co.uk','example.com:', 'example.com:70000','example.com:abc','example.com..'):
      self.assertEqual(public_domain('https://'+authority+'/', {'localbox', 'marker'}), '', authority)
    self.assertEqual(public_domain('ftp://example.com/', set()), '')

  def test_credential_queries_withheld_before_cache_and_first_packet(self):
    credentials = ['password=hunter2x','token: abc','client secret = ABC','Basic abcdefgh90','Bearer abcdefgh12345678',
                   '--token abc123','-api-key=XYZ','ghp_'+'x'*36,'sk-example','github_pat_example','xoxb-xyz',
                   'AKIA'+'A'*16,'AIza'+'Z'*35,'eyJhbGciOiJIUzI1NiJ9.eHl6.c2ln','-----BEGIN',
                   'Nv1bX6Yo4Sk2Rt7Ui9Pl3Az5Ke8Wj0Hc','CaseMarker']
    for source in ('agy','grok','codex'):
      for evidence in credentials:
        with self.subTest(source=source, evidence=evidence[:5]), self.assertNoLogs():
          s = Summary(tagged=True)
          s.steps.filter.secrets.add('casemarker')
          query = 'winter sentinel '+evidence
          if source == 'grok':
            acp(s, 'x', 'search', rawInput={'variant':'WebSearch'})
            acp(s, 'x', update=True, status='completed', rawOutput={'action':{'type':'search','query':query}})
          elif source == 'codex':
            codex(s, False, query='', action=None)
            codex(s, True, query='ignored', action={'type':'search','query':query})
          else:
            acp(s, 'x', 'search', rawInput={'query':query})
          step = s.steps.find('x')
          self.assertTrue(step.withheld)
          self.assertFalse(step.web_value)
          self.assertEqual(emitted(s)['bullets'][0]['text'], 'Searched the web')
          self.assertNotIn('sentinel', str((step, emitted(s), s.tools)))

  def test_redaction_clipping_collapse_and_late_secret(self):
    for tagged in (False, True):
      s = Summary(tagged=tagged)
      for i, text in enumerate(('winter -site options user@node 2001:db8::123 https://example.org/full',
                                'winter forecast', 'winter forecast', 'https://example.org/full')):
        acp(s, str(i), 'search', status='completed', rawInput={'query':text})
      first = emitted(s)
      self.assertEqual(len(first['bullets']), 3)
      self.assertIn('-site', first['bullets'][0]['text'])
      for private in ('user@','db8','123','example.org','/full'):
        self.assertNotIn(private, str(first))
      self.assertTrue(first['bullets'][1]['text'].endswith('winter forecast ×2'))
      self.assertEqual(first['bullets'][2]['text'], 'Searched the web')
      query = 'a pleasant winter day '*3+'weather SecretAcrossBoundary in Paris'
      acp(s, 'long', 'search', status='completed', rawInput={'query':query})
      self.assertEqual(s.steps.find('long').web_value, query)
      self.assertEqual(len(emitted(s)['bullets'][-1]['text']), 80)
      acp(s, 'fetch', 'fetch', status='completed', rawInput={'url':'https://privateforecast.com/x'})
      acp(s, 'cmd', 'execute', rawInput={'command':'git --token SecretAcrossBoundary --password forecast'})
      result = emitted(s)
      self.assertNotIn('SecretAcross', str(result))
      self.assertNotIn('privateforecast.com', str(result))
      self.assertEqual(emitted(s), result)

  def test_late_fetch_url_and_plain_retry_preserve_kind_and_count(self):
    s = Summary(tagged=True)
    acp(s, 'f', _meta={'x.ai/tool':{'kind':'web_fetch'}}, title='Fetch: private')
    self.assertEqual(emitted(s)['bullets'][0]['text'], 'Fetched a page')
    acp(s, 'f', update=True, rawInput={'url':'https://www.bbc.co.uk/news'})
    self.assertEqual(emitted(s)['bullets'][0]['text'], 'bbc.co.uk')
    for i in range(18):
      acp(s, str(i), 'search', rawInput={'query':'winter outlook'}, status='completed')
    acp(s, 'cmd', 'execute', rawInput={'command':'search', 'description':'Check the fixture'})
    acp(s, 'private', 'fetch', rawInput={'url':'https://example.com'})
    s.consume({'kind':'approval.decided', 'id':'private','denied':True,'tool':'fetch','policy':'read_only'})
    p = emitted(s)
    session = Session.__new__(Session)
    session.summary = s
    session.client = Mock()
    session.client.progress.side_effect = [LyraError(422,'bad_progress'), {}]
    with self.assertLogs('legatuslib.session', level='WARNING'):
      session.publish_progress(1, p['summary'], p['bullets'])
    self.assertEqual([r['text'] for r in session.client.progress.call_args.args[-1]], [
      'Fetched a page from bbc.co.uk', 'Searched the web for winter outlook ×18',
      'Check the fixture', 'Permission denied (read-only)'])

  def test_replaced_query_and_withheld_domain_stay_private_until_next_turn(self):
    for tagged in (True, False, None):
      s = Summary(tagged=tagged)
      acp(s, 's', 'search', rawInput={'query':'First Straße forecast for bu\u0308cher.jp'})
      acp(s, 's', update=True, status='completed', rawInput={'query':'new outlook'})
      acp(s, 'f', 'fetch', status='completed', rawInput={'url':'https://user@private.bücher.de/x'})
      self.assertEqual(emitted(s)['bullets'][-1]['text'], 'Fetched a page')
      echo = 'Checking FIRST STRASSE FORECAST FOR XN--BCHER-KVA.JP with xn--bcher-kva.de and private.BÜCHER.DE'
      for kind in ('activity.headline', 'activity.notice'):
        s.consume({'kind':kind,'text':echo})
        s.consume({'kind':'plan','entries':[{'status':'in_progress','content':echo}]})
        for packet in (emitted(s), emitted(s), s.steps.packet()):
          view = str(packet).casefold()
          for detail in ('first strasse', 'bücher.de', 'xn--bcher-kva.de'):
            self.assertNotIn(detail, view)
          self.assertIn('Checking', packet['bullets'][0]['text'])
          self.assertIn('new outlook', packet['bullets'][1]['text'])
      s.consume({'kind':'turn.started'})
      s.consume({'kind':'activity.notice','text':'First Straße forecast'})
      self.assertEqual(emitted(s)['summary'], 'First Straße forecast')

  def test_withheld_query_teaches_each_credential_to_all_progress_fields(self):
    for tagged in (True, False, None):
      s = Summary(tagged=tagged)
      secrets = ('StrAßeWord', 'AbCdefgh_12345', 'two word value', 'ghp_secret123',
                 'Nv1bX6Yo4Sk2Rt7Ui9Pl3Az5Ke8Wj0Hc')
      query = f'pwd={secrets[0]} Authorization: Bearer {secrets[1]} --token="{secrets[2]}" {secrets[3]} {secrets[4]}'
      echo = 'Verify archive '+', '.join(s.casefold() for s in secrets)
      s.consume({'kind':'plan', 'entries':[{'status':'in_progress','content':echo}]})
      acp(s, 's', 'search', status='completed', rawInput={'query':query})
      self.assertTrue(set(secrets) | {query} <= s.steps.filter.secrets)
      s.consume({'kind':'activity.notice', 'text':query})
      acp(s, 'r', 'read', title=echo, status='completed')
      for packet in (emitted(s), emitted(s), s.steps.packet(tagged=False)):
        self.assertIn('Verify archive', packet['bullets'][0]['text'])
        self.assertIn('Searched the web', str(packet))
        for secret in secrets:
          self.assertNotIn(secret.casefold(), str(packet).casefold())


class RetryTests(unittest.IsolatedAsyncioTestCase):
  async def test_rejected_put_rebuilds_on_provider_loop_from_its_own_turn(self):
    for replace_turn in (False, True):
      s = Summary(tagged=True)
      acp(s, 's', 'search', rawInput={'query':'winter MarkerValue'}, status='completed')
      s.consume({'kind':'activity.notice','text':'Inspect MarkerValue records'})
      s.consume({'kind':'plan','entries':[{'status':'in_progress','content':'Inspect MarkerValue records'}]})
      initial = emitted(s)
      self.assertIn('MarkerValue', initial['summary'])
      session = Session.__new__(Session)
      session.summary, session.active_mid = s, 7
      session.loop = asyncio.get_running_loop()
      session.progress_lock, session.close_after_working = threading.Lock(), {}
      entered, release = threading.Event(), threading.Event()
      sends = []
      def put(mid, phase, header, bullets):
        sends.append((mid, header, bullets))
        if len(sends) == 1:
          entered.set()
          if not release.wait(5):
            raise AssertionError('First PUT stayed blocked')
          raise LyraError(422, 'bad_progress')
      session.client = Mock(progress=put)
      with self.assertLogs('legatuslib.session', level='WARNING'):
        session.report_working(7, initial['summary'], initial['bullets'])
        try:
          self.assertTrue(await asyncio.to_thread(entered.wait, 5))
          acp(s, 'c', 'execute', rawInput={'command':'git --token MarkerValue'}, status='completed')
          s.consume({'kind':'activity.notice', 'text':'Updated public status'})
          if replace_turn:
            session.summary, session.active_mid = Summary(tagged=True), 8
        finally:
          release.set()
        for _ in range(100):
          if not session.working_in_flight(7):
            break
          await asyncio.sleep(.02)
      self.assertFalse(session.working_in_flight(7))
      self.assertEqual(len(sends), 1 if replace_turn else 2)
      if not replace_turn:
        self.assertEqual(sends[1][1], 'Updated public status')
        self.assertNotIn('MarkerValue', str(sends[1]))
        self.assertIn('Searched the web', str(sends[1]))
        self.assertTrue(all('tag' not in row for row in sends[1][2]))


class SharedTaskWebTests(fixture.ServerCase):
  def api(self, client, method, path, body=None):
    status, response = client.call(method, '/api/v1/'+path, body)
    self.assertEqual(status, 200, response)
    return response

  def test_member_bullets_stay_out_of_guest_current_work(self):
    owner = self.owner()
    agent, peer = (self.agent(owner, name) for name in ('worker', 'peer'))
    project = self.api(owner, 'POST', 'projects', {
        'name':'Forecast', 'member_ids':[agent.pid,peer.pid]})['project']
    task = self.api(owner, 'POST', f"projects/{project['id']}/tasks", {
        'title':'Outlook', 'assignee_ids':[agent.pid,peer.pid]})['task']
    invite = self.api(owner, 'POST', 'admin/guests/invites',
                      {'label':'Reader','task_ids':[task['id']],'can_message_agents':True})
    guest = fixture.Client(self.base)
    self.api(guest, 'POST', 'auth/guest/signup', {
        'code':invite['code'], 'username':'forecast-reader', 'password':fixture.PASSWORD})
    for sender in (owner, peer, guest):
      mid = self.api(sender, 'POST', f"conversations/{task['conversation_id']}/messages",
                     {'body':'@worker please check'})['message']['id']
      self.api(agent, 'POST', f"deliveries/{self.claim(agent)['lease_id']}/delivered")
      self.checkin(agent, status={'busy':True, 'activity':{'state':'busy', 'turn_started_at':self.clock()}})

      def publish(packet):
        self.api(agent, 'PUT', f'messages/{mid}/progress', packet)
        for path in ('board', 'projects'):
          result = self.api(guest, 'GET', path)
          now = result['projects'][0]['tasks'][0]['now']
          self.assertEqual(now[0]['summary'], 'Working')
          for detail in ('winter outlook', 'python.org', 'bücher.de', 'xn--bcher-kva.de',
                         'bücher。de', 'bücher．de', 'bücher｡de'):
            self.assertNotIn(detail, str(result))
        if sender is guest:
          self.assertNotIn('winter outlook', str(packet))
          self.assertNotIn('python.org', str(packet))

      for tagged in (True, False, None):
        s = Summary(guest=sender is guest, tagged=tagged)
        acp(s, 's', 'search', rawInput={'query':'winter outlook'})
        active = emitted(s)
        self.assertEqual(active['summary'], 'Searching the web')
        publish(active)
        acp(s, 'f', 'fetch', rawInput={'url':'https://docs.python.org/x'})
        active = emitted(s)
        self.assertEqual(active['summary'], 'Fetching a page')
        publish(active)
        if sender is not guest:
          self.assertIn('winter outlook', str(active['bullets']))
          self.assertIn('python.org', str(active['bullets']))
        if tagged and sender is not guest:
          session = Session.__new__(Session)
          session.summary = s
          session.client = Mock()
          session.client.progress.side_effect = [LyraError(422,'bad_progress'), {}]
          with self.assertLogs('legatuslib.session', level='WARNING'):
            session.publish_progress(mid, active['summary'], active['bullets'])
          _, phase, header, rows = session.client.progress.call_args.args
          self.assertEqual([r['text'] for r in rows], ['Searched the web for winter outlook',
                                                      'Fetched a page from python.org'])
          publish({'phase':phase, 'summary':header, 'bullets':rows})
        for ident in ('f', 's'):
          acp(s, ident, update=True, status='completed')
          publish(emitted(s))
        s.consume({'kind':'activity.notice', 'text':'Finished winter outlook on python.org'})
        publish(emitted(s))
        acp(s, 'idn', 'fetch', status='completed', rawInput={'url':'https://www.xn--bcher-kva.de/'})
        for dot in ('.', '。', '．', '｡'):
          s.consume({'kind':'activity.notice', 'text':f'Finished reading bücher{dot}de today'})
          publish(emitted(s))
          publish(emitted(s))
      self.api(agent, 'PUT', f'messages/{mid}/progress', {'phase':'done'})
