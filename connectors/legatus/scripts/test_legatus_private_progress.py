"""Exercise private and shared progress through provider events and the publishing reducer."""

import asyncio
import base64
import hmac
from pathlib import Path
import shlex
import subprocess
import sys
import threading
import unittest
from unittest.mock import Mock

from legatuslib import private_progress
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

  def test_oversized_command_only_downgrades_its_own_step(self):
    body = 'printf ' + 'sample ' * 11568
    commands = (
      ('direct', body),
      ('argv', ['bash', '-lc', body]),
      ('shell', f"bash -lc '{body}'"),
      ('powershell', ['pwsh', '-Command', 'Write-Output ' + 'sample ' * 11568]),
    )
    for wrapper, command in commands:
      with self.subTest(wrapper=wrapper):
        self.setUp()
        update(self.s, 'execute', 'before', rawInput={'command':'git status --short'})
        update(self.s, 'execute', 'before', completed=True)
        update(self.s, 'execute', 'large', rawInput={'command':command})
        self.assertTrue(self.s.steps.find('large').command_checked)
        self.assertFalse(self.s.steps.unresolved_commands)
        update(self.s, 'execute', 'after', rawInput={'command':'git diff --stat'})
        self.s.consume({'kind':'activity.headline', 'text':'Checking project changes'})
        self.assertFalse(self.s.steps.filter.opaque)
        self.assertEqual(self.s.steps.packet()['summary'], 'Checking project changes')
        self.assertEqual(self.rows(), [
          {'state':'done', 'text':'git status --short', 'tag':'git', 'summary':'git status'},
          {'state':'active', 'text':'Ran a command'},
          {'state':'active', 'text':'git diff --stat', 'tag':'git', 'summary':'git diff'},
        ])

  def test_oversized_command_redacts_credentials_on_replay_and_later_steps(self):
    boundary = 'BoundaryCredential'
    secrets = (boundary, 'WindowCredential', 'NamedReader', 'UrlCredential', 'HeaderCredential',
               'DecodedCredential', 'EncodedNameCredential', 'CurlCredential', 'BareCredential', 'TailCredential')
    update(self.s, 'execute', 'before', rawInput={'command':f'git show {boundary}'})
    self.assertIn(boundary, self.rows()[0]['text'])
    body = 'echo ' + 'x ' * 8187 + f'--token {boundary}\n'
    body += ' ' * (32768 - len(body) - 12) + '--token WindowCredential\n'
    body += ('curl' + ' -s' * 15950 + ' -u CurlCredential -H "Authorization: Token HeaderCredential" '
             'https://NamedReader:UrlCredential@example.com/doc\n'
             'echo --password Decod%65dCredential %74oken=EncodedNameCredential\n'
             'Authorization: Token BareCredential --password TailCredential')
    update(self.s, 'execute', 'large', rawInput={'argv':['bash', '-lc', body]})
    update(self.s, 'execute', 'after', rawInput={'command':'git show ' + ' '.join(secrets)})
    self.assertFalse(self.s.steps.filter.opaque)
    rows = self.rows()
    self.assertEqual(rows[1], {'state':'active', 'text':'Ran a command'})
    self.assertEqual(rows[2]['tag'], 'git')
    cached = [self.s.steps.find(ident).detail for ident in ('before', 'large', 'after')]
    for secret in secrets:
      with self.subTest(secret=secret):
        self.assertIn(secret.casefold(), self.s.steps.filter.secrets)
        self.assertNotIn(secret, str((rows, cached)))

  def test_oversized_progress_preserves_fail_closed_inputs(self):
    pem = 'x ' * 26000 + '-----END TEST DATA-----'
    large_named = 'v' * 16385
    cases = {
      'late pem': {'command':'echo ' + pem},
      'encoded command pem': {'argv':['pwsh', '-EncodedCommand', pem]},
      'short encoded command pem': {'command':'powershell -EncodedCommand "-----BEGIN TEST DATA-----"'},
      'partial header': {'command':"curl -H 'Authorization: Digest " + 'x="fixed", ' * 3000 + '\nresponse="SyntheticValue"'},
      'named credential': {'command':'git status', 'api_key':large_named},
      'nested credential': {'command':'git status', 'env':{'SERVICE_TOKEN':large_named}},
      'secret table overflow': {'command':'echo ' + ' '.join(f'--token TestValue{n:04d}' for n in range(2049))},
      'scan limit': {'command':'echo ' + 'x ' * (512 * 1024 // 2)},
    }
    for case, args in cases.items():
      with self.subTest(case=case):
        self.setUp()
        update(self.s, 'execute', rawInput=args)
        self.assertTrue(self.s.steps.filter.opaque)
        self.assertEqual(self.rows(), [{'state':'active', 'text':'Ran a command'}])

  def test_oversized_authorization_header_harvests_late_digest_parameter(self):
    header = ('Authorization: Digest ' + ''.join(f'x{i}="fixed", ' for i in range(2500)) +
              'response="DigestCredential"')
    escaped = header.replace('"', '\\"').replace('response=', 'response = ')
    for quoting, value in (("'", header), ('"', escaped)):
      with self.subTest(quoting=quoting):
        self.setUp()
        body = f'curl -H {quoting}{value}{quoting} https://example.com'
        update(self.s, 'execute', 'oversized', rawInput={'command':body})
        update(self.s, 'execute', 'echo', rawInput={'command':'git show DigestCredential'})
        self.assertFalse(self.s.steps.filter.opaque)
        self.assertIn('digestcredential', self.s.steps.filter.secrets)
        self.assertEqual(self.rows()[0], {'state':'active', 'text':'Ran a command'})
        self.assertEqual(self.rows()[1]['tag'], 'git')
        for tagged in (True, False):
          self.assertNotIn('DigestCredential', str(self.s.steps.packet(tagged=tagged)))
        self.assertNotIn('DigestCredential', self.s.steps.find('echo').detail)

  def test_oversized_url_authority_cannot_expose_password_in_later_step(self):
    body = f"curl https://{'x' * 50000}:AuthorityCredential@example.com/"
    self.assert_oversized_command_fails_closed(body, 'AuthorityCredential')

  def assert_oversized_command_fails_closed(self, command, secret):
    self.setUp()
    update(self.s, 'execute', 'oversized', rawInput={'command':command})
    self.assertTrue(self.s.steps.filter.opaque)
    self.assertEqual(self.rows()[0], {'state':'active', 'text':'Ran a command'})
    update(self.s, 'execute', 'echo', rawInput={'command':f'git show {secret}'})
    for tagged in (True, False):
      self.assertNotIn(secret, str(self.s.steps.packet(tagged=tagged)))
    self.assertFalse(self.s.steps.find('echo').detail)

  def test_oversized_powershell_encoded_commands_fail_closed(self):
    script = 'echo ' + 'x ' * 10000 + '--token EncodedCredential'
    encoded = base64.b64encode(script.encode('utf-16le')).decode('ascii')
    commands = (
      ['pwsh', '-EncodedCommand', encoded],
      f"bash -lc 'pwsh -EncodedCommand {encoded}'",
      ['bash', '-lc', f'pwsh -NoProfile -InputFormat Text -enc {encoded}'],
    )
    for n, command in enumerate(commands):
      with self.subTest(case=n):
        self.assert_oversized_command_fails_closed(command, 'EncodedCredential')

  def test_oversized_powershell_header_with_ambiguous_quotes_fails_closed(self):
    headers = (
      '"Authorization: Digest username=`"alice`", response=`"HeaderCredential`""',
      '\u201cAuthorization: Digest username=alice, response=HeaderCredential\u201d',
    )
    for n, header in enumerate(headers):
      with self.subTest(case=n):
        body = f'curl.exe -H {header} https://example.com; echo ' + 'x ' * 10000
        self.assert_oversized_command_fails_closed(['pwsh', '-Command', body], 'HeaderCredential')

  def test_oversized_wrapper_rejects_powershell_unicode_encoded_switches(self):
    script = 'echo --token EncodedCredential'
    encoded = base64.b64encode(script.encode('utf-16le')).decode('ascii')
    for dash in '\u2010\u2011\u2012\u2013\u2014\u2015\u2212\uff0d':
      with self.subTest(dash=ord(dash)):
        body = 'echo ' + 'x ' * 10000 + f'; powershell.exe -NoProfile {dash}EncodedCommand {encoded}'
        self.assert_oversized_command_fails_closed(['bash', '-lc', body], 'EncodedCredential')

  def test_oversized_header_with_continued_shell_token_fails_closed(self):
    body = (r'curl -H "Authorization: Digest username="alice", response=\"HeaderCredential\"" '
            'https://example.com; echo ' + 'x ' * 10000)
    self.assert_oversized_command_fails_closed(['bash', '-lc', body], 'HeaderCredential')

  def test_oversized_headers_with_ambiguous_escape_boundaries_fail_closed(self):
    cases = {
      'doubled quotes': 'curl -H "Authorization: Digest username=""alice"", response=""HeaderCredential"""',
      'doubled apostrophes': "curl -H 'Authorization: Digest username=''alice'', response=HeaderCredential'",
      'shlex quoting': shlex.join([
        'curl', '-H', '''Authorization: Digest username="alice's", response="HeaderCredential"''',
      ]),
      'unquoted backslash': r'curl -H Authorization: Digest username=alice, response=\"HeaderCredential\"',
      'unquoted backtick': 'curl -H Authorization: Digest username=alice, response=`"HeaderCredential`"',
      'escaped name': r'curl -H \"Proxy-Authorization\": Digest username=alice, response="HeaderCredential"',
      'backtick-escaped name': 'curl -H `"Proxy-Authorization`": Digest username=alice, response="HeaderCredential"',
      'stacked escapes': r'curl -H "Authorization: Digest username=\\"alice\\", response=\"HeaderCredential\""',
    }
    for case, header in cases.items():
      with self.subTest(case=case):
        body = header + ' https://example.com; echo ' + 'x ' * 10000
        self.assert_oversized_command_fails_closed(['bash', '-lc', body], 'HeaderCredential')

  def test_oversized_scan_includes_its_limit(self):
    body = 'x ' * (private_progress.MAX_OVERSIZED_SCAN // 2)
    self.assertEqual(private_progress.scrub(body, self.s.steps.filter), '')
    self.assertFalse(self.s.steps.filter.opaque)

  def test_oversized_repeated_jwt_prefix_is_bounded(self):
    # Run out of process so a slow regex cannot stall the rest of the suite.
    probe = (
      'from legatuslib import private_progress\n'
      'from legatuslib.events import Summary\n'
      'limit = private_progress.MAX_OVERSIZED_SCAN\n'
      'body = ("eyJ" * ((limit + 2) // 3))[:limit]\n'
      'purpose = Summary(audience="private").steps.filter\n'
      'if private_progress.scrub(body, purpose) or purpose.opaque:\n'
      '  raise SystemExit("oversized text did not fall back locally")\n'
    )
    try:
      result = subprocess.run([sys.executable, '-B', '-c', probe], cwd=Path(__file__).parent,
                              capture_output=True, text=True, timeout=5.0)
    except subprocess.TimeoutExpired:
      raise self.failureException('Scanning repeated JWT prefixes at the cap exceeded 5 seconds') from None
    self.assertEqual(result.returncode, 0, result.stderr)

  def test_oversized_jwt_is_harvested_and_redacted_on_later_steps(self):
    header = base64.urlsafe_b64encode(b'{"alg":"HS256","typ":"JWT"}').rstrip(b'=')
    payload = base64.urlsafe_b64encode(b'{"sub":"synthetic-fixture"}').rstrip(b'=')
    message = header + b'.' + payload
    signature = hmac.digest(b'fixture-only-key', message, 'sha256')
    jwt = (message + b'.' + base64.urlsafe_b64encode(signature).rstrip(b'=')).decode('ascii')
    cases = (
      ('punctuation', f'[{jwt}]', jwt),
      ('glued', f'prefix_{jwt}', 'prefix_' + header.decode('ascii')),
    )
    for case, word, secret in cases:
      with self.subTest(case=case):
        self.setUp()
        body = 'echo ' + 'x ' * 10000 + word
        update(self.s, 'execute', 'oversized', rawInput={'command':body})
        self.assertFalse(self.s.steps.filter.opaque)
        self.assertEqual(self.rows()[0], {'state':'active', 'text':'Ran a command'})
        self.assertIn(secret.casefold(), self.s.steps.filter.secrets)
        update(self.s, 'execute', 'echo', rawInput={'command':f'git show {word}'})
        for tagged in (True, False):
          packet = str(self.s.steps.packet(tagged=tagged))
          self.assertNotIn(secret, packet)
          self.assertNotIn(jwt, packet)
        self.assertNotIn(secret, self.s.steps.find('echo').detail)
        self.assertNotIn(jwt, self.s.steps.find('echo').detail)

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

  def test_multiline_full_text_redacts_secrets_across_lines_and_respects_max_detail(self):
    script = (
      'export API_KEY=EnvLineSecret99\n'
      'echo "step ok"\n'
      'curl -H "Authorization: Bearer HeaderLineSecret99" \\\n'
      '  -u CurlLineUser:CurlLinePass \\\n'
      '  "https://UrlUser99:UrlPass99@example.com/v1?token=QueryLineSecret99&ok=1" \\\n'
      '  --password ArgLineSecret99\n'
      'echo HeaderLineSecret99 CurlLinePass ArgLineSecret99'
    )
    update(self.s, 'execute', 'multi', rawInput={'command': script})
    row = self.rows()[-1]
    self.assertIn('full_text', row)
    self.assertIn('\n', row['full_text'])
    self.assertNotIn('\n', row['text'])
    self.assertTrue(row['text'].endswith('…'))
    self.assertLessEqual(len(row['text']), 200)
    secrets = ('EnvLineSecret99', 'HeaderLineSecret99', 'CurlLineUser', 'CurlLinePass',
               'UrlUser99', 'UrlPass99', 'QueryLineSecret99', 'ArgLineSecret99')
    for secret in secrets:
      self.assertNotIn(secret, row['text'])
      self.assertNotIn(secret, row['full_text'])
      self.assertNotIn(secret, self.s.steps.find('multi').detail)
    self.assertIn('https://example.com/v1?ok=1', row['full_text'])

    # Secret revealed LATER in the turn retroactively redacts cached detail & replayed full_text.
    self.setUp()
    early = 'echo "line one SharedLateSecret"\necho "line two"'
    update(self.s, 'execute', 'early', rawInput={'command': early})
    self.assertIn('SharedLateSecret', self.rows()[-1]['full_text'])
    update(self.s, 'execute', 'reveal', rawInput={'command': 'curl --token=SharedLateSecret https://example.com'})
    replayed = self.rows()[0]
    self.assertNotIn('SharedLateSecret', replayed['text'])
    self.assertNotIn('SharedLateSecret', replayed['full_text'])
    self.assertNotIn('SharedLateSecret', self.s.steps.find('early').detail)
    self.assertIn('\n', replayed['full_text'])

    # Oversized multiline command (> MAX_DETAIL = 16_384) still fails locally with no full_text and harvests secrets.
    self.setUp()
    oversized = 'export TOP_TOKEN=OversizedMultiSecret\n' + ('echo ' + 'a' * 100 + '\n') * 170
    self.assertGreater(len(oversized), private_progress.MAX_DETAIL)
    update(self.s, 'execute', 'big', rawInput={'command': oversized})
    big_row = self.rows()[-1]
    self.assertEqual(big_row, {'state': 'active', 'text': 'Ran a command'})
    self.assertNotIn('full_text', big_row)
    update(self.s, 'execute', 'leak', rawInput={'command': 'echo OversizedMultiSecret'})
    self.assertNotIn('OversizedMultiSecret', str(self.rows()))

  def test_rich_summary_priorities_codex_fallbacks_scrubbing_and_merge_isolation(self):
    self.s.text.header_tag = 'synthetic-summary-session-tag'
    # 1. Tier 1: AGY toolSummary / Claude description / meaningful non-generic title (ignoring generic/path titles).
    update(self.s, 'execute', 'agy', rawInput={
      'command': 'python3 -c "print(1)"', 'toolSummary': 'Inspect parser behavior',
    })
    update(self.s, 'execute', 'claude', rawInput={
      'command': 'pytest server/tests/test_a.py', 'description': 'Run server unit suite',
    })
    update(self.s, 'read', 't_ok', title='Read release manifest', rawInput={'path': '/tmp/manifest.json'})
    update(self.s, 'read', 't_gen', title='Read a file', rawInput={'path': '/tmp/plain.txt'})
    update(self.s, 'read', 't_path', title='/tmp/just_path.py', rawInput={'path': '/tmp/just_path.py'})

    # 2. Tier 2: Codex-like execute/search commands without native description use semantic fallback;
    #    pure scripts/echo without intent omit summary (Tier 3) for frontend fallback.
    update(self.s, 'execute', 'pyt', rawInput={'command': 'pytest server/tests/test_server.py::TestCls::test_one'})
    update(self.s, 'execute', 'uni', rawInput={'command': 'python3.11 -m unittest test_progress_audience test_work_inspector'})
    update(self.s, 'execute', 'grp', rawInput={'command': 'cd /repo && rg -n "clean_bullet" server/lyra_server/progress.py'})
    update(self.s, 'execute', 'catf', rawInput={'command': 'sed -n "1,20p" server/lyra_server/web.py'})
    update(self.s, 'execute', 'rawp', rawInput={'command': 'python3 -c "print(42)"'})
    update(self.s, 'search', 'loc', rawInput={'pattern': 'SummaryMode', 'path': '/code/static'})

    rows = self.rows()
    by_text = {r['text']: r for r in rows}
    self.assertEqual(by_text['python3 -c "print(1)"'].get('summary'), 'Inspect parser behavior')
    self.assertEqual(by_text['pytest server/tests/test_a.py'].get('summary'), 'Run server unit suite')
    self.assertEqual(by_text['/tmp/manifest.json'].get('summary'), 'Read release manifest')
    self.assertNotIn('summary', by_text['/tmp/plain.txt'])
    self.assertNotIn('summary', by_text['/tmp/just_path.py'])
    self.assertEqual(by_text['pytest server/tests/test_server.py::TestCls::test_one'].get('summary'),
                     'pytest test_server.py::test_one')
    self.assertEqual(by_text['python3.11 -m unittest test_progress_audience test_work_inspector'].get('summary'),
                     'unittest test_progress_audience, test_work_inspector')
    self.assertEqual(by_text['cd /repo && rg -n "clean_bullet" server/lyra_server/progress.py'].get('summary'),
                     'Search clean_bullet in progress.py')
    self.assertEqual(by_text['sed -n "1,20p" server/lyra_server/web.py'].get('summary'), 'Read web.py')
    self.assertNotIn('summary', by_text['python3 -c "print(42)"'])
    self.assertEqual(by_text['SummaryMode — /code/static'].get('summary'), 'Search SummaryMode in static')

    # 3. Distinct intents do NOT merge in append_bullet, while identical intents still collapse with x2;
    #    secrets inside intent/toolSummary are redacted immediately and retroactively; >120 chars clips with '…'.
    self.setUp()
    self.s.text.header_tag = 'synthetic-summary-session-tag'
    update(self.s, 'execute', 'd1', completed=True, rawInput={
      'command': 'python3 -c "a"', 'toolSummary': 'Intent Alpha',
    })
    update(self.s, 'read', 't_raw', title='RAW_TITLE', rawInput={'path': '/tmp/raw.txt'})
    update(self.s, 'read', 't_pipe', title='PRIVATE_TITLE | read', rawInput={'path': '/tmp/pipe.txt'})
    update(self.s, 'execute', 'd2', completed=True, rawInput={
      'command': 'python3 -c "a"', 'toolSummary': 'Intent Beta',
    })
    update(self.s, 'execute', 'd3', completed=True, rawInput={
      'command': 'python3 -c "a"', 'toolSummary': 'Intent Beta',
    })
    update(self.s, 'execute', 'd4', rawInput={
      'command': 'git status',
      'toolSummary': 'Check https://user:IntentUrlPW@api.example/v1 ' + self.s.text.header_tag + ' ' + 'w' * 120,
    })
    update(self.s, 'execute', 'late_i', rawInput={
      'command': 'echo step', 'toolSummary': 'Verify LateIntentSecret99 token',
    })
    self.assertIn('LateIntentSecret99', self.rows()[-1].get('summary', ''))
    update(self.s, 'execute', 'reveal_i', rawInput={
      'command': 'curl --token LateIntentSecret99 https://example.com',
    })
    rows2 = self.rows()
    by_text2 = {r['text']: r for r in rows2}
    self.assertNotIn('summary', by_text2['/tmp/raw.txt'])
    self.assertNotIn('summary', by_text2['/tmp/pipe.txt'])
    self.assertEqual(rows2[0]['summary'], 'Intent Alpha')
    self.assertEqual(rows2[3]['text'], 'python3 -c "a" ×2')
    self.assertEqual(rows2[3]['summary'], 'Intent Beta')
    self.assertLessEqual(len(rows2[4]['summary']), 120)
    self.assertTrue(rows2[4]['summary'].endswith('…'))
    for secret in ('IntentUrlPW', 'LateIntentSecret99', self.s.text.header_tag):
      self.assertNotIn(secret, str(rows2))

    # 4. Rich owner-only intent MUST NOT promote into top-level packet['summary'] (non-Owner visible).
    self.setUp()
    update(self.s, 'execute', 'hdr', rawInput={
      'command': 'git status --short', 'toolSummary': 'Verify release notes',
    })
    pkt_hdr = self.s.steps.packet(tagged=True)
    self.assertEqual(pkt_hdr['summary'], 'Working')
    self.assertEqual(pkt_hdr['bullets'][0]['summary'], 'Verify release notes')
