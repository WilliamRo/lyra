"""Exercise private and shared progress through provider events and the publishing reducer."""

import asyncio
from pathlib import Path
import threading
import unittest
from unittest.mock import Mock

from legatuslib.codex import CodexSession
from legatuslib.events import Summary, normalize
from legatuslib.session import Session


def update(summary, kind, ident='call', *, completed=False, **fields):
  packet = dict(toolCallId=ident, kind=kind, **fields)
  packet['sessionUpdate'] = 'tool_call_update' if completed else 'tool_call'
  if completed:
    packet['status'] = 'completed'
  for event in normalize(packet, Path.cwd(), steps=summary.steps):
    summary.consume(event)


class PrivateProgress(unittest.TestCase):
  def setUp(self):
    self.s = Summary(audience='private', tagged=True)

  def rows(self):
    return self.s.steps.packet()['bullets']

  def test_windows_and_posix_shell_wrappers(self):
    for command in (r'"C:\Program Files\PowerShell\7\pwsh.exe" -NoProfile -Command "git status --short"',
                    'powershell.exe -Command "git status --short"', 'cmd.exe /d /c git status --short',
                    ['/bin/bash', '-lc', 'git status --short'], "sh -c 'git status --short'",
                    ['/bin/zsh', '-lc', 'git status --short']):
      with self.subTest(command=command):
        self.setUp()
        update(self.s, 'execute', rawInput={'command': command})
        self.assertEqual(self.rows()[0]['text'], 'git status --short')
        self.assertEqual(self.rows()[0]['tag'], 'git')

  def test_provider_tool_names_and_allowlisted_targets(self):
    codex = CodexSession(Path.cwd(), self.s.consume, work_steps=lambda: self.s.steps)
    codex.thought = None
    cases = [
        ({'type':'mcpToolCall', 'server':'notion', 'tool':'search', 'arguments':{'query':'field notes'}},
         'notion / search — field notes'),
        ({'type':'dynamicToolCall', 'tool':'node_repl'}, 'node_repl'),
        ({'type':'collabAgentToolCall', 'tool':'wait', 'receiverThreadIds':['thread-test']}, 'wait — thread-test'),
        ({'type':'imageGeneration', 'result':'DO_NOT_EMIT'}, 'imageGeneration')]
    for n, (item, label) in enumerate(cases):
      codex.item(False, dict(item, id=str(n), result='DO_NOT_EMIT'))
      self.assertEqual(self.rows()[-1]['text'], label)
    update(self.s, 'other', title='read_index', rawInput={'target':'guide', 'body':'DO_NOT_EMIT'})
    self.assertEqual(self.rows()[-1]['text'], 'read_index — guide')
    self.assertNotIn('tag', self.rows()[-1])
    update(self.s, 'other', 'grok', _meta={'x.ai/tool':{'name':'get_summary'}}, rawOutput={'text':'DO_NOT_EMIT'})
    self.assertEqual(self.rows()[-1]['text'], 'get_summary')
    self.assertNotIn('DO_NOT_EMIT', str(self.rows()))

  def test_agy_qwen_codex_paths_and_web(self):
    for ident, kind, args in [('agy','read',{'AbsolutePath':'/outside/a file'}),
                              ('qwen','edit',{'file_path':'/outside/a file'}),
                              ('del','delete',{'path':'/outside/a file'}),
                              ('move','move',{'source':'/outside/a file', 'destination':'/dest/b'})]:
      update(self.s, kind, ident, rawInput=args)
      self.assertIn('/outside/a file', self.rows()[-1]['text'])
    self.assertIn('/dest/b', self.rows()[-1]['text'])
    codex = CodexSession(Path.cwd(), self.s.consume, work_steps=lambda: self.s.steps)
    codex.thought = None
    codex.item(False, {'type':'fileChange', 'id':'c', 'changes':[{'path':'/outside/doc', 'diff':'PRIVATE DIFF'}]})
    self.assertEqual(self.rows()[-1]['text'], '/outside/doc')
    codex.item(False, {'type':'webSearch', 'id':'w', 'query':'PRIVATE OPENING'})
    codex.item(True, {'type':'webSearch', 'id':'w', 'query':'PRIVATE OPENING', 'results':['PRIVATE OUTPUT'],
                      'action':{'type':'openPage', 'url':'https://member:pw123@test.example/docs?q=weather&sig=SignatureValue#top'}})
    self.assertEqual(self.rows()[-1]['text'], 'https://test.example/docs?q=weather#top')
    update(self.s, 'search', 'grokweb', rawInput={'variant':'WebSearch'})
    update(self.s, 'search', 'grokweb', completed=True, rawOutput={'action':{'type':'search','query':'winter outlook','sources':['PRIVATE OUTPUT']}})
    self.assertEqual(self.rows()[-1]['text'], 'winter outlook')
    self.assertNotIn('PRIVATE', str(self.rows()))
    external = str(Path.cwd().parent / 'private-fixture.md')
    self.assertNotIn(external, self.s.text.clean(external))

  def test_paths_with_numbered_directories_and_nested_url_credentials(self):
    path = '/srv/project/feature145/connectors/legatus/private_progress.py'
    update(self.s, 'read', rawInput={'path':path})
    self.assertEqual(self.rows()[-1]['text'], path)
    url = 'https://sub.example.org/docs/version/5/guide/quickstart?lang=en'
    update(self.s, 'fetch', 'url', rawInput={'url':url + '&next=https%3A%2F%2Fuser%3ANestedPW%40example.net%2Fdoc'})
    self.assertEqual(self.rows()[-1]['text'], url)
    update(self.s, 'other', 'later', title='check_target', rawInput={'target':'NestedPW', 'api_key':'NamedValue'})
    self.assertNotIn('NestedPW', str(self.rows()))

  def test_private_scrub_precedes_clipping_cache_replay_and_retry(self):
    self.s.text.header_tag = 'synthetic-private-session-tag'
    secrets = ['ShortToken', 'ghp_Test12345', 'sk-Test12345', 'InviteValue', 'ShortPW', 'SecretValue',
               'SignatureValue', 'UserValue', 'BasicValue', self.s.text.header_tag]
    body = ('git show ' + 'a '*80 + '--token ShortToken ghp_Test12345 sk-Test12345 --invite InviteValue '
            'curl -u name:ShortPW https://UserValue:ShortPW@example.com/doc?X-Amz-Signature=SignatureValue '
            'Authorization: Basic BasicValue LYRA_TEST_TOKEN=SecretValue ' + secrets[-1])
    update(self.s, 'execute', rawInput={'CommandLine':body})
    for tagged in (True, False):
      packet = self.s.steps.packet(tagged=tagged)
      self.assertLessEqual(len(packet['bullets'][0]['text']), 200)
      for secret in secrets:
        self.assertNotIn(secret, str((packet, self.s.steps.find('call').detail)))
    self.assertIn('git show', self.rows()[0]['text'])
    for n, opt in enumerate(('-EncodedCommand','-enc','-ec')):
      update(self.s, 'execute', str(n), rawInput={'argv':['pwsh', opt,'UmVhZCBQYXlsb2Fk']})
      self.assertIn('<encoded command>', self.rows()[-1]['text'])
      self.assertNotIn('UmVh', str(self.rows()))
    update(self.s, 'execute', 'env', rawInput={'command':'env SERVICE_PASSWORD=TinySecret git status'})
    self.assertNotIn('TinySecret', self.rows()[-1]['text'])

  def test_opaque_and_guest_events_never_extract_rich_fields(self):
    class Unreadable(dict):
      def get(self, key, default=None):
        if key in ('rawInput', 'rawOutput', 'locations', 'title'):
          self.fail_read(key)
        return super().get(key, default)
      def fail_read(self, key):
        raise AssertionError(key)
    coarse = Summary(audience='coarse', tagged=True)
    for event in normalize(Unreadable(sessionUpdate='tool_call', toolCallId='t', kind='execute'),
                           Path.cwd(), steps=coarse.steps):
      coarse.consume(event)
    self.assertEqual(coarse.progress()['bullets'], [{'state':'active','text':'Ran a command'}])
    update(self.s, 'execute', rawInput={'command':'cat -----BEGIN TEST DATA-----'})
    self.assertEqual(self.rows()[0]['text'], 'Ran a command')

  def test_arbitrary_authorization_scheme_is_removed_before_cache_and_replay(self):
    for scheme in ('Token', 'ApiKey', 'Bot', 'Digest', 'Signature', 'Key'):
      with self.subTest(scheme=scheme):
        self.setUp()
        payload = 'username=reader, response=Credential99' if scheme in ('Digest','Signature') else 'Credential99'
        command = f'curl -H "Authorization: {scheme} {payload}" https://api.example.com/v1'
        update(self.s, 'execute', rawInput={'argv':['bash','-lc',command]})
        self.assertNotIn('Credential99', self.s.steps.find('call').detail)
        self.assertIn('https://api.example.com/v1', self.rows()[0]['text'])
        update(self.s, 'other', 'next', title='look_up', rawInput={'target':'Credential99'})
        self.assertNotIn('Credential99', str(self.s.steps.packet(tagged=False)))

  def test_short_flags_and_small_values_do_not_redact_unrelated_work(self):
    for n, command in enumerate(('pip install -e .', 'grep -e foo server/app.py',
                                 "sed -e 's/foo/bar/' app.py", 'git push -u origin main',
                                 'python3 -u script.py', 'diff -u a.py b.py', 'sort -u list.txt')):
      update(self.s, 'execute', str(n), rawInput={'command':command})
      self.assertEqual(self.rows()[-1]['text'], command)
    update(self.s, 'execute', 'sort', rawInput={'command':'sort --key=2 data2.txt'})
    self.assertTrue(self.rows()[-1]['text'].endswith('data2.txt'))
    update(self.s, 'execute', 'short', rawInput={'command':'build --password xy --token=1'})
    self.assertNotIn('xy', self.rows()[-1]['text'])
    self.assertNotIn('=1', self.rows()[-1]['text'])
    update(self.s, 'read', 'file', rawInput={'path':'/repo/origin/xy1/server/app2.js'})
    self.assertEqual(self.rows()[-1]['text'], '/repo/origin/xy1/server/app2.js')
    update(self.s, 'execute', 'curl', rawInput={'command':'curl -s -u UserOnlyKey https://example.com'})
    self.assertNotIn('UserOnlyKey', self.rows()[-1]['text'])

  def test_build_ids_and_darwin_temp_paths_remain_readable(self):
    update(self.s, 'execute', 'key', rawInput={'command':"python -c 'd = dict(key=\"a\"); sorted(d, key=lambda x: x)'"})
    update(self.s, 'other', 'short', title='lookup', rawInput={'key':'id'})
    for n, path in enumerate(('/var/folders/t6/3p5d92j0lk8nrgtcvxhmz0wd0000gn/T/sample.txt',
                              r'C:\build\ab73255a79e548d08aab014c08fa43fe\lambda\app.js')):
      update(self.s, 'read', str(n), rawInput={'path':path})
      self.assertEqual(self.rows()[-1]['text'], path)
    update(self.s, 'read', 'credential', rawInput={'path':'/tmp/ghp_SyntheticSecret1234/file.txt'})
    self.assertNotIn('SyntheticSecret', self.rows()[-1]['text'])

  def test_acp_local_search_preserves_pattern_and_directory(self):
    for n, args in enumerate(({'Query':'needle', 'SearchPath':'/code/src'},
                              {'pattern':'*.py', 'path':'/code/src'})):
      update(self.s, 'search', str(n), rawInput=args)
      packet = self.s.steps.packet(tagged=False)
      self.assertNotIn('web', str(packet))
      self.assertIn('/code/src', packet['bullets'][-1]['text'])
      self.assertIn(args.get('Query', args.get('pattern')), packet['bullets'][-1]['text'])

  def test_host_applies_midturn_downgrade_to_live_reducer(self):
    async def run():
      update(self.s, 'execute', rawInput={'command':'git status --short'})
      worker = Session.__new__(Session)
      worker.loop = asyncio.get_running_loop()
      worker.progress_lock = threading.Lock()
      worker.close_after_working = {}
      worker.active_mid = 55
      worker.summary = self.s
      worker._recovery_summary = None
      worker.client = Mock()
      worker.client.progress.return_value = {'progress_audience':'coarse'}
      worker.report_working(55, 'Working', self.rows())
      for _ in range(100):
        if self.s.audience == 'coarse':
          break
        await asyncio.sleep(.01)
      self.assertEqual(self.s.audience, 'coarse')
      update(self.s, 'execute', completed=True, rawInput={'command':'git branch private-name'})
      self.assertEqual(self.rows(), [{'state':'done','text':'Ran a command'}])
    asyncio.run(run())
