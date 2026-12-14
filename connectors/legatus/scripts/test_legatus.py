"""M1 contract tests. All configuration and subprocesses live in a temporary home."""

import asyncio
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from legatuslib.acp import AcpSession
from legatuslib.events import OutboundText, Summary, ThoughtHeadline, guest_denial, normalize, relative_target
from legatuslib.jsonrpc import Connection, RpcError, TransportError
from legatuslib.policy import decide


OPTIONS = [{'kind': kind, 'optionId': 'id-' + kind} for kind in
           ('allow_always', 'reject_always', 'reject_once', 'allow_once')]
FAKE = Path(__file__).resolve().with_name('fake_acp_agent.py')


class IsolatedHome:
  def setUp(self):
    super().setUp()
    temp = tempfile.TemporaryDirectory()
    self.addCleanup(temp.cleanup)
    self.home = Path(temp.name).resolve()
    self.workspace = self.home / 'workspace'
    self.workspace.mkdir()
    env = patch.dict(os.environ, {
      'HOME': str(self.home), 'USERPROFILE': str(self.home),
      'XDG_CONFIG_HOME': str(self.home / 'config'), 'APPDATA': str(self.home / 'config'),
      'LYRA_LEGATUS_STATE_DIR': str(self.home / 'state'),
      'LYRA_LEGATUS_CONFIG': str(self.home / 'config' / 'host.json')})
    env.start()
    self.addCleanup(env.stop)


class FilterTests(IsolatedHome, unittest.TestCase):
  def setUp(self):
    super().setUp()
    for override in (
        patch.dict(os.environ, {'USER': 'qa-user', 'USERNAME': 'qa', 'LOGNAME': 'qa-user'}),
        patch('legatuslib.events.socket.gethostname', return_value='Qa-Node.example.test'),
        patch('legatuslib.events._posix_roots', return_value={
            'etc', 'outside', 'outside shared folder', 'private folder', 'my documents', 'private', 'root'}),
        patch('legatuslib.events.pwd', None)):
      override.start()
      self.addCleanup(override.stop)

  def test_permission_table(self):
    for policy in ('deny_all', 'read_only', 'allow_all'):
      for kind in ('read', 'search', 'think', 'edit', 'execute', 'fetch', 'future', None):
        with self.subTest(policy=policy, kind=kind):
          allow = policy == 'allow_all' or (policy == 'read_only' and kind in ('read', 'search', 'think'))
          reply = decide({'kind': kind}, OPTIONS, policy)
          self.assertEqual(reply['outcome'], {'outcome': 'selected',
                           'optionId': 'id-' + ('allow_once' if allow else 'reject_once')})

  def test_permission_options_fail_closed(self):
    self.assertEqual(decide({'kind': 'read'}, OPTIONS[:2]), {'outcome': {'outcome': 'cancelled'}})
    self.assertEqual(decide({'kind': 'read'}, OPTIONS[:3])['outcome']['optionId'], 'id-reject_once')
    self.assertEqual(decide({'kind': 'edit'}, [OPTIONS[-1]])['outcome']['outcome'], 'cancelled')
    self.assertEqual(decide({}, None)['outcome']['outcome'], 'cancelled')
    with self.assertRaises(ValueError):
      decide({'kind': 'read'}, OPTIONS, 'read-only-typo')

  def test_targets(self):
    for raw in ('src/book.py', str(self.workspace / 'src' / 'book.py')):
      self.assertEqual(relative_target(raw, self.workspace), 'src/book.py')
    for raw in ('../private', str(self.home / 'outside.txt')):
      self.assertEqual(relative_target(raw, self.workspace), '<outside workspace>')
    self.assertFalse(relative_target('https://user@machine/private', self.workspace))
    self.assertFalse(relative_target('one\ntwo', self.workspace))
    self.assertFalse(relative_target('user@host:private', self.workspace))
    with patch.dict(os.environ, {'USER': 'example-user'}):
      self.assertFalse(relative_target('dir/example-user/file', self.workspace))
    self.assertEqual(relative_target('x' * 90, self.workspace), 'x' * 90)

  def test_symlink_escape(self):
    link = self.workspace / 'linked'
    try:
      link.symlink_to(self.home, target_is_directory=True)
    except (OSError, NotImplementedError):
      self.skipTest('symlink creation unavailable')
    self.assertEqual(relative_target('linked/outside', self.workspace), '<outside workspace>')

  def test_grok_tool_kind_and_raw_input_path(self):
    meta = {'_meta': {'x.ai/tool': {'kind': 'execute', 'name': 'run_terminal_command'}}}
    call = {'sessionUpdate': 'tool_call', 'toolCallId': 't', 'title': 'run_terminal_command',
            'rawInput': {'command': 'git status --secret', 'description': 'secret'}, **meta}
    event, = normalize(call, self.workspace)
    self.assertEqual((event['tool_kind'], event['program']), ('execute', 'git'))
    self.assertNotIn('secret', str(event))
    agy_read, = normalize(
        {'sessionUpdate': 'tool_call', 'toolCallId': 't', 'kind': 'read',
         'locations': [{'path': 'src/book.py'}]}, self.workspace)
    self.assertEqual((agy_read['tool_kind'], agy_read['target']), ('read', 'src/book.py'))
    self.assertNotIn('program', agy_read)
    shadowed, = normalize(
        {'sessionUpdate': 'tool_call', 'toolCallId': 't', 'kind': 'other',
         'rawInput': {'command': 'git diff --secret'}, **meta}, self.workspace)
    self.assertEqual((shadowed['tool_kind'], shadowed['program']), ('execute', 'git'))
    self.assertNotIn('secret', str(shadowed))
    kept, = normalize(
        {'sessionUpdate': 'tool_call', 'toolCallId': 't', 'kind': 'read',
         'locations': [{'path': 'src/book.py'}],
         'rawInput': {'path': 'other.txt'}}, self.workspace)
    self.assertEqual((kept['tool_kind'], kept['target']), ('read', 'src/book.py'))
    for key in ('path', 'file_path', 'filePath', 'target_file', 'filename'):
      with self.subTest(key=key):
        event, = normalize(
            {'sessionUpdate': 'tool_call', 'toolCallId': 't', 'locations': [{}],
             'rawInput': {key: 'src/book.py', 'command': 'rm secret'},
             '_meta': {'x.ai/tool': {'kind': 'edit'}}}, self.workspace)
        self.assertEqual((event['tool_kind'], event['target']), ('edit', 'src/book.py'))
        self.assertNotIn('secret', str(event))
    preferred, = normalize(
        {'sessionUpdate': 'tool_call', 'toolCallId': 't', 'kind': 'delete', 'locations': [],
         'rawInput': {'filename': 'other.txt', 'path': 'src/book.py'}}, self.workspace)
    self.assertEqual(preferred['target'], 'src/book.py')
    outside = str(self.home / 'secret.txt')
    hidden, = normalize(
        {'sessionUpdate': 'tool_call', 'toolCallId': 't', 'kind': 'move', 'locations': [{'path': ''}],
         'rawInput': {'file_path': outside, 'command': 'mv secret'}}, self.workspace)
    self.assertEqual(hidden['target'], '<outside workspace>')
    self.assertNotIn('secret', str(hidden))
    self.assertNotIn(str(self.home), str(hidden))
    tagged, = normalize(
        {'sessionUpdate': 'tool_call', 'toolCallId': 't', 'kind': 'read',
         'rawInput': {'path': 'secret-token.txt'}}, self.workspace,
        hide_tag=lambda text: text.replace('secret-token', 'HIDDEN'))
    self.assertEqual(tagged['target'], 'HIDDEN.txt')
    unknown, = normalize(
        {'sessionUpdate': 'tool_call', 'toolCallId': 't',
         '_meta': {'x.ai/tool': {'kind': 'shell'}},
         'rawInput': {'path': 'src/book.py', 'command': 'secret'}}, self.workspace)
    self.assertEqual(unknown['tool_kind'], 'other')
    self.assertFalse(unknown['target'])
    self.assertNotIn('secret', str(unknown))
    summary = Summary(workspace=self.workspace, tagged=True)
    for event in normalize(call, self.workspace, steps=summary.steps):
      summary.consume(event)
    packet = summary.progress()
    self.assertEqual(packet['bullets'], [{'tag': 'git', 'state': 'active', 'text': 'Ran git status'}])
    self.assertNotIn('secret', str(packet))

  def test_normalization_and_privacy(self):
    now = [0]
    summary = Summary(clock=lambda: now[0])
    call = {'sessionUpdate': 'tool_call', 'toolCallId': 'A', 'kind': 'read',
            'title': 'raw-secret', 'locations': [{'path': str(self.workspace / 'note.md')}],
            'rawInput': 'raw-secret', 'rawOutput': 'raw-secret', 'content': ['raw-secret']}
    start, = normalize(call, self.workspace)
    summary.consume(start)
    self.assertEqual(summary.progress()['bullets'], [{'state': 'active', 'text': 'Read note.md'}])
    for upd in ({'sessionUpdate': 'plan', 'entries': [{'content': 'raw-secret'}]},
                {'sessionUpdate': 'usage_update', 'used': 6, 'size': 100, 'noise': 'raw-secret'},
                {'sessionUpdate': 'agent_message_chunk', 'content': {'type': 'text', 'text': 'raw-secret'}},
                {'sessionUpdate': 'tool_call_update', 'toolCallId': 'A', 'status': 'failed', 'rawOutput': 'raw-secret'}):
      event, = normalize(upd, self.workspace)
      summary.consume(event)
    self.assertIsNone(summary.reply)
    now[0] = 2.999
    self.assertIsNone(summary.progress())
    now[0] = 3
    self.assertEqual(summary.progress(), {'phase': 'working', 'bullets': [
      {'state': 'done', 'text': 'Read note.md (failed)'}]})
    self.assertIsNone(summary.progress())
    self.assertEqual(normalize({'sessionUpdate': 'future', 'secret': 1}, self.workspace), [])
    self.assertEqual(normalize({'sessionUpdate': 'agent_message_chunk', 'content': {'type': 'image'}}, self.workspace), [])

  def assert_read_bullet(self, path, expected):
    summary = Summary()
    call = {'sessionUpdate': 'tool_call', 'toolCallId': 'x', 'kind': 'read',
            'locations': [{'path': path}]}
    for event in normalize(call, self.workspace):
      summary.consume(event)
    self.assertEqual(summary.progress()['bullets'], [{'state': 'active', 'text': expected}])

  def test_progress_omits_targets_containing_local_identities(self):
    cases = [
      ('dir/draft-qa-user.txt', 'Read'),
      ('qa-node.log', 'Read'),
      ('logs/QA-NODE.Example.TEST.log', 'Read'),
      ('archived-QA-USER/notes.md', 'Read'),
      ('docs/qa-guide.md', 'Read docs/qa-guide.md'),
    ]
    for path, expected in cases:
      with self.subTest(path=path):
        self.assert_read_bullet(path, expected)

  def test_progress_uses_logname_in_a_service_environment(self):
    with patch.dict(os.environ, {'LOGNAME': 'qa-user'}):
      for key in ('USER', 'USERNAME', 'LNAME'):
        os.environ.pop(key, None)
      self.assert_read_bullet('draft-QA-USER.txt', 'Read')
      self.assert_read_bullet('docs/draft.md', 'Read docs/draft.md')

  def test_progress_checks_passwd_independently_of_login_lookup(self):
    with patch('legatuslib.events.getpass.getuser', return_value='qa-alias') as login, \
         patch('legatuslib.events.pwd') as accounts, \
         patch.object(os, 'getuid', return_value=1234, create=True):
      accounts.getpwuid.return_value.pw_name = 'qa-account'
      self.assert_read_bullet('src/draft-QA-ACCOUNT.txt', 'Read')
      accounts.getpwuid.assert_called_once_with(1234)
      login.side_effect = OSError('no login')
      self.assert_read_bullet('QA-ACCOUNT/report.txt', 'Read')
      accounts.getpwuid.side_effect = KeyError(1234)
      self.assert_read_bullet('docs/draft.md', 'Read docs/draft.md')

  def test_non_path_targets_only_report_kind(self):
    cases = [('execute', 'echo private'), ('fetch', 'https://machine/private'),
             ('search', 'find /home/private'), ('search', 'private search terms')]
    for kind, value in cases:
      call = {'sessionUpdate': 'tool_call', 'toolCallId': 'x', 'kind': kind,
              'title': value, 'locations': [{'path': value}]}
      with self.subTest(kind=kind, value=value):
        summary = Summary()
        for event in normalize(call, self.workspace):
          summary.consume(event)
        self.assertEqual(summary.progress()['bullets'][0]['text'], {'execute': 'Ran a command', 'fetch': 'Fetched a page', 'search': 'Searched the web'}[kind])

  def test_outbound_prose_paths_and_local_names(self):
    root = self.workspace / 'project folder'
    root.mkdir()
    render = OutboundText(root).clean
    self.assertEqual(render(f'Read `{root}/src/first file.py` in {root}.'),
                     'Read `src/first file.py` in <workspace>.')
    self.assertEqual(render(f'查阅{root}/source.md'), '查阅source.md')
    self.assertEqual(render((root / 'src' / 'first file.py').as_uri()), 'src/first file.py')
    for outside in (str(self.home / 'somewhere'), '/outside/personal notes/file.md',
                    '~/private/key', r'Z:\Other Dir\Private.md', r'\\Remote\Share\Notes.md',
                    'file://internal/share/private', str(root / '..' / 'outside')):
      with self.subTest(outside=outside):
        self.assertEqual(render('Check ' + outside + ' now.'), 'Check <outside workspace> now.')
    self.assertEqual(render('qa / QA-USER on qa-node.Example.Test.'),
                     '<redacted> / <redacted> on <redacted>.')
    self.assertEqual(render('https://example.com/docs/guide'), 'https://example.com/docs/guide')
    try:
      (root / 'alias').symlink_to(self.home, target_is_directory=True)
    except (OSError, NotImplementedError):
      return
    self.assertEqual(render(str(root / 'alias' / 'report.md')), '<outside workspace>')

  @patch('legatuslib.events._local_identities', return_value={'fixture-user'})
  def test_slash_punctuation_and_commands_survive_the_prose_filter(self, _identities):
    render = OutboundText(self.workspace).clean
    for prose in ('Ready for CR / QA now.', 'Options: A / B / C.', '| A / B |', 'Compare foo / bar.py',
                  'Use "/" or /plan, /status and /compact.', 'Try "/plan".'):
      with self.subTest(prose=prose):
        self.assertEqual(render(prose), prose)
    self.assertEqual(render('Open /etc/passwd and "/private folder/notes.md".'),
                     'Open <outside workspace> and "<outside workspace>".')
    self.assertEqual(render(f'Open "{self.workspace}" or {self.workspace}/entry.md.'),
                     'Open "<workspace>" or entry.md.')

  def test_unquoted_multiword_paths_in_final_and_across_stream_chunks(self):
    render = OutboundText(self.workspace).clean
    outside = ('/private folder/notes.md', '/My Documents/secret.txt',
               '/Outside Shared Folder/private.txt', '/outside/Shared Team Project/private.txt',
               r'Z:\Offsite Shared Area\New Project\private.txt')
    for path in outside:
      with self.subTest(path=path):
        self.assertEqual(render(f'Read {path} for review.'), 'Read <outside workspace> for review.')
    for value in ('/private folder/notes.md', '/My Documents/secret.txt'):
      for quote in ('', '"'):
        with self.subTest(value=value, quote=quote):
          text = f'Read {quote}{value}{quote} now. '
          for end in range(1, len(text) + 1):
            shown = render(text[:end], partial=True)
            self.assertNotIn(value, shown)
            self.assertNotIn(value.split('/', 2)[1].split()[0], shown)
          self.assertEqual(render(text), f'Read {quote}<outside workspace>{quote} now. ')
    self.assertEqual(render(f'Changed {self.workspace}/Shared Team Project/run.py.'), 'Changed Shared Team Project/run.py.')
    self.assertEqual(render('/plan src/app.py and /status'), '/plan src/app.py and /status')
    for prefix in ('/Outside ', '/Outside Shared ', '/outside/Shared Team ', '/outside/Shared Team Project/priv'):
      with self.subTest(prefix=prefix):
        snapshot = render('Reviewing ' + prefix, partial=True)
        self.assertNotIn('Shared', snapshot)
        self.assertNotIn('Outside', snapshot)
        self.assertNotIn('Project', snapshot)
    self.assertEqual(render('Reviewing /Outside Shared Folder/private.txt now. ', partial=True),
                     'Reviewing <outside workspace> now. ')

  def test_unknown_routes_regexes_and_generic_account_words_remain_readable(self):
    with patch.dict(os.environ, {'LOGNAME': 'admin', 'USERNAME': 'root', 'USER': 'user'}), \
         patch('legatuslib.events.getpass.getuser', return_value='ubuntu'), \
         patch('legatuslib.events._posix_roots', return_value={'etc', 'root'}) as roots:
      render = OutboundText(self.workspace).clean
      for text in ('PATCH /api/v1/admin/pools/3', 'GET /api/v1/tasks/97', 'PUT /messages/{id}/progress',
                   'Use /foo/g or "/foo/g".', 'The root user runs the admin page on ubuntu.',
                   'http://localhost:8080/admin/'):
        with self.subTest(text=text):
          self.assertEqual(render(text), text)
      self.assertEqual(render('/etc/passwd and /root/secret'), '<outside workspace> and <outside workspace>')
      self.assertEqual(render(f'{self.home}/personal.txt'), '<outside workspace>')
      self.assertEqual(render('file:///unknown/path, //remote/private/file'),
                       '<outside workspace>, <outside workspace>')
      self.assertEqual(render('Run on QA-NODE.'), 'Run on <redacted>.')
      roots.assert_called_once()
      self.assertEqual(relative_target('old-admin/notes.md', self.workspace), '')

  def test_short_local_names_only_redact_whole_prose_tokens(self):
    with patch('legatuslib.events._local_identities', return_value={'dev', 'sam', 'ops', 'qa-node'}):
      render = OutboundText(self.workspace).clean
      sentence = 'The same sample device was developed for DevOps.'
      self.assertEqual(render(sentence), sentence)
      self.assertEqual(render('sam, my_dev_box, QA-NODE.local, @ops, and 在dev旁.'),
                       '<redacted>, my_<redacted>_box, <redacted>.local, @<redacted>, and 在<redacted>旁.')

  def test_stream_filters_before_truncation_and_resets_on_terminal_events(self):
    clock = [0]
    summary = Summary(clock=lambda: clock[0], workspace=self.workspace)
    chunk = lambda s: summary.consume({'kind': 'message.delta', 'text': s})
    chunk('Reviewing qa-no')
    self.assertEqual(summary.progress()['summary'], 'Reviewing')
    chunk('de.example.test ' + str(self.workspace) + '/src/right.md and /outside/' + 'x'*460)
    clock[0] = 3
    view = summary.progress()['summary']
    self.assertIn('<redacted>', view)
    self.assertIn('src/right.md', view)
    self.assertNotIn('qa-no', view.lower())
    chunk('/secret.txt verified. ')
    clock[0] = 6
    view = summary.progress()['summary']
    self.assertIn('<outside workspace>', view)
    self.assertNotIn('secret', view)
    for terminal in ({'kind': 'turn.started'}, {'kind': 'error', 'error_kind': 'agent_exited'},
                     {'kind': 'turn.finished', 'stop_reason': 'cancelled', 'cancel_reason': 'interrupt'},
                     {'kind': 'turn.finished', 'stop_reason': 'cancelled', 'cancel_reason': 'shutdown'}):
      chunk('previous-turn ')
      summary.consume(terminal)
      self.assertIsNone(summary.progress())
      if terminal['kind'] != 'turn.started':
        chunk('late event from closed turn ')
        self.assertIsNone(summary.progress())
        summary.consume({'kind': 'turn.started'})
      chunk('fresh ')
      self.assertEqual(summary.progress()['summary'], 'fresh')

  def test_stream_keeps_complete_sentences_and_releases_last_token_on_final(self):
    clock = [0]
    s = Summary(clock=lambda: clock[0], workspace=self.workspace)
    s.consume({'kind': 'message.delta', 'text': '已完成初步核查。正在处'})
    self.assertEqual(s.progress()['summary'], '已完成初步核查。')
    s.consume({'kind': 'message.final', 'text': '已完成初步核查。正在处理'})
    clock[0] = 3
    self.assertEqual(s.progress()['summary'], '已完成初步核查。正在处理')

  def test_bounded_live_view_retains_plan_recent_tools_and_visible_text(self):
    clock = [0]
    summary = Summary(clock=lambda: clock[0], workspace=self.workspace)
    def update(**update):
      for event in normalize(update, self.workspace):
        summary.consume(event)
    update(sessionUpdate='plan', entries=[
      {'status': state, 'content': f'Inspect {self.workspace}/p{i}.md QA-NODE ' + '😀'*180,
       'extra': 'HIDDEN'} for i, state in enumerate(('completed','in_progress','pending')*4)])
    for i in range(14):
      update(sessionUpdate='tool_call', toolCallId=str(i), kind='think',
             locations=[{'path':'HIDDEN'}], rawOutput='HIDDEN', title='HIDDEN')
    update(sessionUpdate='agent_thought_chunk', content={'type':'text','text':'HIDDEN'})
    update(sessionUpdate='agent_message_chunk', content={'type':'text','text':'😀'*90+'z'*120+' '})
    packet = summary.progress()
    units = lambda t: len(t.encode('utf-16-le')) // 2
    self.assertEqual(packet['phase'], 'working')
    self.assertEqual(len(packet['bullets']), 12)
    self.assertEqual([b['state'] for b in packet['bullets'][:4]], ['done','active','pending','done'])
    self.assertIn('p0.md <redacted>', packet['bullets'][0]['text'])
    self.assertEqual([b['text'] for b in packet['bullets'][4:-1]], ['Used `think`']*7)
    self.assertEqual(units(packet['summary'] + packet['bullets'][-1]['text']),300)
    self.assertTrue(all(units(b['text']) <= 200 for b in packet['bullets']))
    self.assertLessEqual(units(packet['summary']),240)
    self.assertNotIn('HIDDEN', str(packet))
    update(sessionUpdate='plan', entries=[])
    clock[0] = 2.999
    self.assertIsNone(summary.progress())
    clock[0] = 3
    self.assertNotIn('p0.md', str(summary.progress()))

  def test_execute_labels_use_only_the_validated_first_word(self):
    tag = '0123456789abcdef0123456789abcdef'
    cases = [
      ({'command': '/usr/bin/git status --token HIDDEN'}, 'Ran `git`'),
      ({'CommandLine': r'"C:\Program Files (x86)\Git\git.exe" --private'}, 'Ran `git.exe`'),
      ({'argv': ['/usr/bin/g++', 'HIDDEN']}, 'Ran `g++`'),
      ({'command': ['tool.9-rc', '--private']}, 'Ran `tool.9-rc`'),
      ({'command': 'x' * 33}, 'Ran a command'),
      ({'command': 'env=private /usr/bin/git'}, 'Ran a command'),
      ({'command': '$(echo /tmp/key) ignored'}, 'Ran a command'),
      ({'command': 'echo;/tmp/secret'}, 'Ran a command'),
      ({'command': 'qa-user --private'}, 'Ran a command'),
      ({'command': tag + ' --private'}, 'Ran a command'),
      ({'command': [None]}, 'Ran a command'),
      ({'command': '"unterminated'}, 'Ran a command'),
      ('unstructured HIDDEN', 'Ran a command'),
    ]
    for raw, expected in cases:
      for enabled in (False, True):
        with self.subTest(raw=raw, enabled=enabled):
          summary = Summary(workspace=self.workspace)
          summary.text.header_tag = tag
          call = dict(sessionUpdate='tool_call', toolCallId='one', kind='execute', status='completed',
                      rawInput=raw, title='HIDDEN', locations=[{'path': 'HIDDEN'}])
          events = normalize(call, self.workspace, show_program_names=enabled)
          for event in events:
            summary.consume(event)
          self.assertEqual(summary.progress()['bullets'], [
              {'state': 'done', 'text': expected if enabled else 'Ran a command'}])
          self.assertNotIn('HIDDEN', str(events))
          if not enabled:
            self.assertNotIn('program', events[0])

  def test_every_progress_packet_is_invariant_to_thought_chunk_splits(self):
    # The expected board state depends on the logical prefix received, never its partition.
    transcripts = [
      ('**Checking fixtures**\r\nbody **PRIVATE**\n', 'Checking fixtures'),
      ('**Checking fixtures**\r\n\n**PRIVATE body heading**\n', 'Checking fixtures'),
      ('**PRIVATE** is inline prose\n**PRIVATE body heading**\n', None),
      ('ordinary body **PRIVATE**\n', None),
      ('ordinary body\n**PRIVATE**\n', None),
      ('**PRIVATE**', None),
      ('**Broken\u2028PRIVATE**\n', None),
    ]
    for transcript, heading in transcripts:
      partitions = [[transcript[:i], transcript[i:]] for i in range(len(transcript) + 1)]
      partitions.append(list(transcript))
      for chunks in partitions:
        with self.subTest(transcript=transcript, chunks=chunks):
          clock = [0]
          summary = Summary(clock=lambda: clock[0], workspace=self.workspace)
          adapter = AcpSession(self.workspace, summary.consume)
          adapter.session_id = 'test'
          adapter._active = True
          current = None
          prefix = ''
          for chunk in chunks:
            if not chunk:
              continue
            prefix += chunk
            update = dict(sessionUpdate='agent_thought_chunk', content={'type': 'text', 'text': chunk})
            adapter._notification('session/update', {'sessionId': 'test', 'update': update})
            adapter._notification('session/update', {'sessionId': 'test', 'update': {'sessionUpdate': 'usage_update'}})
            clock[0] += 4
            packet = summary.progress()
            if packet is not None:
              self.assertNotIn('PRIVATE', str(packet))
              current = packet.get('summary')
            expected = heading if heading and '\r' in prefix else 'Working'
            self.assertEqual(current, expected)

  def test_oversized_title_replaces_the_previous_title_without_exposing_a_prefix(self):
    for split in (0, 1, 2, 4095, 4096, 4097, 4204):
      parser = ThoughtHeadline()
      clock = [0]
      summary = Summary(clock=lambda: clock[0], workspace=self.workspace)
      def deliver(text, mid):
        update = dict(sessionUpdate='agent_thought_chunk', messageId=mid, content={'type': 'text', 'text': text})
        for event in normalize(update, self.workspace, thought=parser):
          summary.consume(event)
        clock[0] += 4
        return summary.progress()
      self.assertEqual(deliver('**Previous**\n', 'a')['summary'], 'Previous')
      large = '**' + 'x' * 4200 + '**\n'
      for chunk in (large[:split], large[split:]):
        if chunk:
          packet = deliver(chunk, 'b')
          if packet:
            self.assertEqual(packet['summary'], 'Working')
      self.assertEqual(summary.headline, '')
      self.assertEqual(deliver('**' + 'y' * 100 + '**\n', 'c')['summary'], 'y' * 80)
      self.assertIsNone(deliver('**PRIVATE late body**\n', 'b'))

  def test_mixed_or_invalid_ids_remain_ambiguous_until_the_next_turn(self):
    for ids in (('a', None, 'b', 'b', 'c'), (None, 'a', 'a', 'b', 'c'),
                ('a', [], 'b', None, 'c'), ('a', '', 'b', 'a', 'd')):
      with self.subTest(ids=ids):
        parser = ThoughtHeadline()
        clock = [0]
        summary = Summary(clock=lambda: clock[0], workspace=self.workspace)
        def progress(update):
          for event in normalize(update, self.workspace, thought=parser):
            self.assertNotIn('PRIVATE', str(event))
            summary.consume(event)
          clock[0] += 4
          return summary.progress()
        current = None
        for i, mid in enumerate(ids):
          text = ('**Initial**\n' if i == 0 else 'ordinary body ' if i == 1 else '**PRIVATE**\n')
          update = dict(sessionUpdate='agent_thought_chunk', content={'type': 'text', 'text': text})
          if mid is not None:
            update['messageId'] = mid
          packet = progress(update)
          if packet:
            current = packet['summary']
          self.assertEqual(current, 'Initial' if i == 0 else 'Working')
        self.assertEqual(progress(dict(sessionUpdate='notice', title='Reviewing tests'))['summary'],
                         'Reviewing tests')

  def test_settled_title_survives_body_lines_at_every_split(self):
    logical = '**Checking fixtures**\n\n**PRIVATE body heading**\n'
    for mid in ('one', None):
      def update(parser, text):
        item = dict(content={'type': 'text', 'text': text, 'annotations': {'audience': ['user']}})
        if mid is not None:
          item['messageId'] = mid
        return parser.feed(item)
      for split in range(len(logical) + 1):
        with self.subTest(mid=mid, split=split):
          parser = ThoughtHeadline()
          last = None
          prefix = ''
          for part in (logical[:split], logical[split:]):
            if not part:
              continue
            result = update(parser, part)
            prefix += part
            if result is not None:
              last = result
            self.assertEqual(last, 'Checking fixtures' if '\n' in prefix else '')
          self.assertIsNone(update(parser, '**' + 'x' * 4200 + '**\n'))
          self.assertIsNone(parser.feed(dict(messageId=mid, content={
              'type': 'text', 'text': 'PRIVATE', 'annotations': {'audience': ['assistant']}})))

  def test_private_thought_and_public_notice(self):
    parser = ThoughtHeadline()
    clock = [0]
    summary = Summary(clock=lambda: clock[0], workspace=self.workspace)
    def deliver(update):
      for event in normalize(update, self.workspace, thought=parser):
        self.assertNotIn('PRIVATE', str(event))
        summary.consume(event)
      clock[0] += 4
      return summary.progress()
    private = {'type': 'text', 'text': '**PRIVATE**\n', 'annotations': {'audience': ['assistant']}}
    self.assertEqual(deliver(dict(sessionUpdate='agent_thought_chunk', content=private))['summary'], 'Working')
    notice = dict(sessionUpdate='notice', severity='info', title='Checking qa-user', description='PRIVATE')
    self.assertEqual(deliver(notice)['summary'], 'Checking <redacted>')
    self.assertIsNone(deliver(dict(sessionUpdate='agent_thought_chunk', messageId='other', content=private)))
    self.assertEqual(deliver(dict(notice, title='x' * 4200))['summary'], 'Working')
    summary.consume({'kind': 'message.final', 'text': 'Answer.'})
    self.assertIsNone(summary.reply)
    summary.consume({'kind': 'turn.finished', 'stop_reason': 'end_turn', 'cancel_reason': None})
    self.assertEqual(summary.reply, 'Answer.')

  def test_late_command_input_only_updates_an_active_execute_call(self):
    summary = Summary(workspace=self.workspace)
    def update(**fields):
      for event in normalize(fields, self.workspace):
        summary.consume(event)
    for ident, kind in [('exec', 'execute'), ('read', 'read')]:
      update(sessionUpdate='tool_call', toolCallId=ident, kind=kind)
      update(sessionUpdate='tool_call_update', toolCallId=ident, rawInput={'command': 'git --private'},
             status='completed')
    update(sessionUpdate='tool_call_update', toolCallId='exec', rawInput={'command': 'other --private'})
    self.assertEqual(summary.progress()['bullets'], [
        {'state': 'done', 'text': 'Ran `git`'}, {'state': 'done', 'text': 'Read'}])

  def test_headline_replaces_summary_is_filtered_before_limit_and_is_turn_local(self):
    clock = [0]
    summary = Summary(clock=lambda: clock[0], workspace=self.workspace)
    tag = summary.text.header_tag = '0123456789abcdef0123456789abcdef'
    parser = ThoughtHeadline()
    def thought(chunk, mid):
      update = dict(sessionUpdate='agent_thought_chunk', messageId=mid, content={'type': 'text', 'text': chunk})
      for event in normalize(update, self.workspace, thought=parser):
        summary.consume(event)
    thought('**Checking qa-user in ' + str(self.workspace / 'test.py') + '**\n\nPRIVATE', 'first')
    self.assertEqual(summary.progress()['summary'], 'Checking <redacted> in test.py')
    thought('body only\n**PRIVATE**', 'first')
    clock[0] += 3
    self.assertIsNone(summary.progress())
    prefix = 'x' * 65 + ' '
    thought('**' + prefix + tag + ' 😀😀😀😀😀😀😀😀😀😀**\nPRIVATE', 'second')
    summary.consume({'kind': 'message.delta', 'text': 'The answer.'})
    self.assertEqual(summary.progress()['summary'], (prefix + '<redacted> 😀😀😀😀😀😀😀😀😀😀')[:80])
    summary.consume({'kind': 'message.final', 'text': 'The answer.'})
    self.assertIsNone(summary.reply)
    summary.consume({'kind': 'turn.finished', 'stop_reason': 'end_turn', 'cancel_reason': None})
    self.assertEqual(summary.reply, 'The answer.')
    summary.consume({'kind': 'turn.started'})
    self.assertIsNone(summary.progress())

  def test_denial_uses_last_kind_and_effective_policy_and_resets(self):
    summary = Summary()
    summary.consume({'kind': 'approval.decided', 'id': '1', 'tool': 'fetch', 'denied': True, 'policy': 'read_only'})
    summary.consume({'kind': 'approval.decided', 'id': '2', 'tool': 'raw command', 'denied': True, 'policy': 'deny_all'})
    summary.consume({'kind': 'message.final', 'text': ''})
    self.assertIsNone(summary.reply)
    summary.consume({'kind': 'turn.finished', 'stop_reason': 'end_turn', 'cancel_reason': None})
    self.assertEqual(summary.reply, "Stopped: this host's no-tools setting doesn't allow that tool action. "
                                    "Ask the host owner for more access, or ask again without that step.")
    summary.consume({'kind': 'turn.started'})
    summary.consume({'kind': 'message.final', 'text': ''})
    summary.consume({'kind': 'turn.finished', 'stop_reason': 'end_turn', 'cancel_reason': None})
    self.assertEqual(summary.reply, 'The turn produced no text.')

  def test_guest_denial_uses_guest_wording(self):
    for policy in ('read_only', 'deny_all'):
      with self.subTest(policy=policy):
        # Empty / <no-reply> / error / pre-denial narration with no post-denial text settles silently.
        for final_text, errored in (('', False), ('<no-reply>', False), ('', True)):
          summary = Summary(guest=True)
          summary.consume({'kind': 'turn.started'})
          summary.consume({'kind': 'message.delta', 'text': 'Let me check that file first.'})
          summary.consume({'kind': 'approval.decided', 'id': '1', 'tool': 'execute', 'denied': True, 'policy': policy})
          if errored:
            summary.consume({'kind': 'error', 'error_kind': 'agent_error'})
          else:
            summary.consume({'kind': 'message.final', 'text': final_text})
            summary.consume({'kind': 'turn.finished', 'stop_reason': 'end_turn', 'cancel_reason': None})
          self.assertEqual(summary.reply, '')
          self.assertTrue(summary.silent_guest_denial)
          self.assertFalse(summary._has_final_answer)

        # Clean post-denial answer text is delivered without denial spam.
        recovered = Summary(guest=True)
        recovered.consume({'kind': 'turn.started'})
        recovered.consume({'kind': 'approval.decided', 'id': '1', 'tool': 'execute', 'denied': True, 'policy': policy})
        recovered.consume({'kind': 'message.final', 'text': 'Hello! How can I help?'})
        recovered.consume({'kind': 'turn.finished', 'stop_reason': 'end_turn', 'cancel_reason': None})
        self.assertEqual(recovered.reply, 'Hello! How can I help?')
        self.assertFalse(recovered.silent_guest_denial)
        self.assertTrue(recovered._has_final_answer)

        # Defensive mixed-batch guard (allow_silent_guest_denial=False) preserves explicit wording.
        guarded = Summary(guest=True, allow_silent_guest_denial=False)
        guarded.consume({'kind': 'approval.decided', 'id': '1', 'tool': 'execute', 'denied': True, 'policy': policy})
        guarded.consume({'kind': 'message.final', 'text': ''})
        guarded.consume({'kind': 'turn.finished', 'stop_reason': 'end_turn', 'cancel_reason': None})
        self.assertEqual(guarded.reply, guest_denial(policy))
        self.assertFalse(guarded.silent_guest_denial)

  def test_header_tag_is_hidden_in_live_text_plans_targets_and_final(self):
    clock = [0]
    summary = Summary(clock=lambda: clock[0], workspace=self.workspace)
    tag = summary.text.header_tag = '187b42c0fb453d36f9c10cabcc778245'
    summary.consume({'kind': 'plan', 'entries': [{'status': 'pending', 'content': 'Inspect ' + tag}]})
    summary.consume({'kind': 'tool.started', 'id': 'r', 'tool_kind': 'read', 'target': tag + '.txt'})
    summary.consume({'kind': 'message.delta', 'text': 'Echo ' + tag[:12]})
    self.assertNotIn(tag[:12], str(summary.progress()))
    clock[0] += 3
    summary.consume({'kind': 'message.delta', 'text': tag[12:] + ' done. '})
    view = summary.progress()
    self.assertEqual(view['summary'], 'Echo <redacted> done.')
    self.assertNotIn(tag, str(view))
    summary.consume({'kind': 'message.final', 'text': 'Echo ' + tag + ' done. '})
    self.assertIsNone(summary.reply)
    summary.consume({'kind': 'turn.finished', 'stop_reason': 'end_turn', 'cancel_reason': None})
    self.assertEqual(summary.reply, 'Echo <redacted> done. ')

  def test_summary_limits_and_safe_replies(self):
    s = Summary()
    for i in range(20):
      for e in normalize({'sessionUpdate': 'tool_call', 'toolCallId': str(i), 'kind': 'edit',
                          'status': 'completed'}, self.workspace):
        s.consume(e)
    bullets = s.progress()['bullets']
    self.assertEqual(len(bullets), 12)
    self.assertEqual(bullets[-1]['text'], 'Edited')
    s.consume({'kind': 'message.final', 'text': 'answer'})
    self.assertIsNone(s.reply)
    s.consume({'kind': 'turn.finished', 'stop_reason': 'refusal', 'cancel_reason': None})
    self.assertEqual(s.reply, 'answer')
    s.consume({'kind': 'turn.started'})
    s.consume({'kind': 'error', 'error_kind': 'raw-secret'})
    self.assertNotIn('raw-secret', s.reply)

  def test_ordinary_finish_resolves_reply_once(self):
    summary = Summary(workspace=self.workspace)
    with patch.object(summary, '_resolve_reply', wraps=summary._resolve_reply) as resolve:
      summary.consume({'kind': 'turn.started'})
      summary.consume({'kind': 'message.delta', 'text': 'final answer'})
      summary.consume({'kind': 'message.final', 'text': 'final answer'})
      self.assertEqual(resolve.call_count, 0)
      self.assertIsNone(summary.reply)
      summary.consume({'kind': 'turn.finished', 'stop_reason': 'end_turn', 'cancel_reason': None})
      self.assertEqual(resolve.call_count, 1)
      self.assertEqual(summary.reply, 'final answer')

  def test_provider_cancelled_without_local_cause_is_not_an_interrupt(self):
    denial = ("Stopped: this host's read-only setting doesn't allow running commands. "
              "Ask the host owner for more access, or ask again without that step.")
    for base in ({'kind': 'turn.finished', 'stop_reason': 'cancelled'},
                 {'kind': 'turn.finished', 'stop_reason': 'cancelled', 'cancel_reason': None}):
      with self.subTest(event=base):
        summary = Summary()
        summary.consume({'kind': 'turn.started'})
        summary.consume({'kind': 'message.final', 'text': 'partial answer'})
        summary.consume(dict(base))
        self.assertEqual(summary.reply, 'partial answer')

        denied = Summary()
        denied.consume({'kind': 'turn.started'})
        denied.consume({'kind': 'approval.decided', 'id': '1', 'tool': 'execute', 'denied': True, 'policy': 'read_only'})
        denied.consume({'kind': 'message.final', 'text': 'trailing'})
        denied.consume(dict(base))
        self.assertEqual(denied.reply, denial)

        empty = Summary()
        empty.consume({'kind': 'turn.started'})
        empty.consume({'kind': 'message.final', 'text': ''})
        empty.consume(dict(base))
        self.assertEqual(empty.reply, 'The turn produced no text.')

    for reason, expected in (
        ('interrupt', 'Stopped on request.'),
        ('shutdown', 'The host restarted before the turn could finish. Please send it again.')):
      with self.subTest(cancel_reason=reason):
        summary = Summary()
        summary.consume({'kind': 'turn.started'})
        summary.consume({'kind': 'approval.decided', 'id': '1', 'tool': 'execute', 'denied': True, 'policy': 'read_only'})
        summary.consume({'kind': 'message.final', 'text': 'trailing'})
        summary.consume({'kind': 'turn.finished', 'stop_reason': 'cancelled', 'cancel_reason': reason})
        self.assertEqual(summary.reply, expected)


class AdapterTests(IsolatedHome, unittest.IsolatedAsyncioTestCase):
  async def start(self, script, *, resume=None, policy='read_only', observer=None):
    self.events = []
    self.trace = self.home / 'trace.jsonl'
    self.log = self.home / 'state' / 'child.log'
    spec = self.home / 'script.json'
    spec.write_text(json.dumps(script), encoding='utf-8')
    client = AcpSession(self.workspace, self.events.append, policy=policy)
    client.probe_observer = observer
    argv = [sys.executable, '-B', str(FAKE), '--script', str(spec), '--trace', str(self.trace)]
    self.addAsyncCleanup(client.close)
    await client.open(argv, log_path=self.log, profile_dir=self.home / 'unused-profile', resume_id=resume)
    self.assertFalse((self.home / 'unused-profile').exists())
    return client

  def messages(self):
    return [json.loads(line) for line in self.trace.read_text(encoding='utf-8').splitlines()]

  async def test_session_turn_permissions_and_model(self):
    text = lambda s: {'sessionUpdate': 'agent_message_chunk', 'content': {'type': 'text', 'text': s}}
    steps = [{'update': text('Hi '), 'split': True},
             {'update': {'sessionUpdate': 'tool_call', 'toolCallId': 't', 'kind': 'read',
                         'title': 'private output', 'locations': [{'path': str(self.workspace / 'doc')}]}},
             {'permission': {'toolCall': {'kind': 'read'}, 'options': OPTIONS}},
             {'permission': {'toolCall': {'kind': 'edit'}, 'options': OPTIONS}},
             {'update': {'sessionUpdate': 'tool_call_update', 'toolCallId': 't', 'status': 'completed',
                         'rawOutput': 'private output'}},
             {'update': {'sessionUpdate': 'plan', 'entries': [{'content': 'private output'}]}},
             {'update': {'sessionUpdate': 'usage_update', 'used': 2, 'size': 100}},
             {'update': {'sessionUpdate': 'future_kind'}}, {'update': text('世界')}, {'stop': 'end_turn'}]
    client = await self.start({'authMethods': [{'id': 'login'}], 'steps': steps,
                               'session': {'models': {'availableModels': [{'modelId': 'm'}]},
                                           'modes': {'currentModeId': 'ask'}}})
    self.assertEqual(client.auth_methods, [{'id': 'login'}])
    self.assertEqual(client.modes['currentModeId'], 'ask')
    self.assertEqual((await client.prompt('question'))['stopReason'], 'end_turn')
    self.assertEqual(client.unknown_updates['future_kind'], 1)
    self.assertEqual(self.events[-1], {'kind': 'turn.finished', 'stop_reason': 'end_turn', 'usage': {'used': 2, 'size': 100},
                                       'cancel_reason': None})
    self.assertEqual(self.events[-2], {'kind': 'message.final', 'text': 'Hi 世界'})
    await client.set_model('m')
    msgs = self.messages()
    self.assertEqual(msgs[0]['params'], {'protocolVersion': 1, 'clientCapabilities': {
      'fs': {'readTextFile': False, 'writeTextFile': False}, 'terminal': False, 'session': {'notices': {}}}})
    self.assertEqual(msgs[1]['params'], {'cwd': str(self.workspace), 'mcpServers': []})
    self.assertEqual([m['result']['outcome']['optionId'] for m in msgs if 'result' in m],
                     ['id-allow_once', 'id-reject_once'])
    self.assertEqual(msgs[-1]['params'], {'sessionId': 'fake-session', 'modelId': 'm'})
    summary = Summary()
    for event in self.events:
      summary.consume(event)
    self.assertEqual(summary.reply, '世界')
    progress = summary.progress()
    self.assertEqual(progress['summary'], 'Hi 世界')
    self.assertNotIn('private output', json.dumps(progress))

  async def test_resume_and_unsupported_model(self):
    client = await self.start({}, resume='saved-session')
    self.assertEqual(client.session_id, 'saved-session')
    self.assertEqual(self.messages()[1]['method'], 'session/load')
    self.assertFalse(client.can_set_model)
    with self.assertRaisesRegex(TransportError, 'unsupported'):
      await client.set_model('m')

  async def test_resume_without_load_capability(self):
    client = await self.start({'agentCapabilities': {}}, resume='old')
    self.assertEqual(client.session_id, 'fake-session')
    self.assertEqual(self.messages()[1]['method'], 'session/new')

  async def test_cancel_and_stall(self):
    client = await self.start({'steps': [{'update': {'sessionUpdate': 'plan', 'entries': []}}, {'wait_cancel': True}]})
    turn = asyncio.create_task(client.prompt('slow'))
    try:
      async def wait_started():
        while not any(e['kind'] == 'plan' for e in self.events):
          await asyncio.sleep(.01)
      await asyncio.wait_for(wait_started(), 4)
      client.last_update -= 601
      self.assertTrue(client.stalled)
      await client.cancel()
      self.assertEqual((await asyncio.wait_for(turn, 4))['stopReason'], 'cancelled')
      self.assertFalse(client.stalled)
    finally:
      if not turn.done():
        turn.cancel()
        await asyncio.gather(turn, return_exceptions=True)

  async def test_refusal_and_crash(self):
    client = await self.start({'steps': [{'update': {'sessionUpdate': 'agent_message_chunk',
                               'content': {'type': 'text', 'text': 'keep this answer'}}}, {'stop': 'refusal'}]})
    await client.prompt('question')
    self.assertEqual(self.events[-2]['text'], 'keep this answer')
    self.assertEqual(self._summary_reply(), 'keep this answer')
    await client.close()
    client = await self.start({'steps': [{'stop': 'refusal'}]})
    await client.prompt('empty refusal')
    self.assertEqual(self._summary_reply(), 'The turn produced no text.')
    await client.close()
    client = await self.start({'steps': [{'crash': True}]})
    with self.assertRaisesRegex(TransportError, 'agent_exited'):
      await asyncio.wait_for(client.prompt('crash'), 4)
    self.assertEqual(self.events[-1], {'kind': 'error', 'error_kind': 'agent_exited'})

  async def test_child_crash_discards_partial_text_and_rotates_private_stderr(self):
    partial = {'sessionUpdate': 'agent_message_chunk', 'content': {'type': 'text', 'text': 'lost'}}
    client = await self.start({'steps': [{'update': partial}, {'stderr': 'x' * (1100 * 1024)}, {'crash': True}]})
    with self.assertRaisesRegex(TransportError, 'agent_exited'):
      await asyncio.wait_for(client.prompt('first'), 6)
    (self.home / 'script.json').write_text(json.dumps({'steps': []}), encoding='utf-8')
    await asyncio.wait_for(client.prompt('new'), 6)
    self.assertEqual(self.events[-2], {'kind': 'message.final', 'text': ''})
    self.assertTrue(self.log.with_suffix('.log.1').exists())
    if os.name == 'posix':
      self.assertEqual(self.log.stat().st_mode & 0o077, 0)

  async def test_rpc_error(self):
    client = await self.start({})
    with self.assertRaises(RpcError) as ctx:
      await client.connection.request('unknown', {})
    self.assertEqual(ctx.exception.code, -32601)
    self.assertEqual((await client.prompt('again'))['stopReason'], 'end_turn')

  async def test_malformed_oversized_and_unknown_request_during_prompt(self):
    peer = """import json,sys
read=lambda:json.loads(sys.stdin.buffer.readline())
def send(m):print(json.dumps(dict(jsonrpc='2.0',**m)),flush=True)
p=read()
out=sys.stdout.buffer
out.write(b'\\n{broken secret}\\n'+b'x'*(8*1024*1024+1)+b'\\n');out.flush()
send({'id':p['id'],'method':'future/request','params':{}})
answer=read()
send({'id':p['id'],'result':answer['error']['code']})
sys.stdin.buffer.read()
"""
    def reject(method, params):
      raise RpcError(-32601)
    with self.assertLogs('legatuslib.jsonrpc', level='WARNING') as log:
      conn = await Connection.open([sys.executable, '-B', '-c', peer], self.workspace,
                                   self.home / 'log', lambda m, p: None, reject)
      self.addAsyncCleanup(conn.close)
      self.assertEqual(await conn.request('session/prompt', {}, timeout=10), -32601)
    self.assertTrue(any('oversized' in line for line in log.output))
    self.assertTrue(any('malformed' in line for line in log.output))
    self.assertNotIn('secret', str(log.output))

  async def test_cancel_during_restart_backoff_never_sends_prompt(self):
    client = await self.start({'steps': [{'crash': True}]})
    with self.assertRaisesRegex(TransportError, 'agent_exited'):
      await asyncio.wait_for(client.prompt('first'), 4)

    replacement = {'steps': [{'update': {'sessionUpdate': 'agent_message_chunk',
                                         'content': {'type': 'text', 'text': 'fresh reply'}}}]}
    (self.home / 'script.json').write_text(json.dumps(replacement), encoding='utf-8')
    second = asyncio.create_task(client.prompt('withdrawn'))
    async def wait_for_backoff():
      # Only recovery detaches the exited child; the replacement is not open yet.
      while client.connection is not None:
        await asyncio.sleep(0)
    await asyncio.wait_for(wait_for_backoff(), 4)
    await asyncio.wait_for(client.cancel(), 4)
    self.assertEqual(await second, {'stopReason': 'cancelled'})
    self.assertEqual(self.events[-2], {'kind': 'message.final', 'text': 'Stopped on request.'})

    self.assertEqual((await asyncio.wait_for(client.prompt('fresh'), 4))['stopReason'], 'end_turn')
    self.assertEqual(self.events[-2], {'kind': 'message.final', 'text': 'fresh reply'})
    trace = self.messages()
    self.assertEqual(sum(m.get('method') == 'initialize' for m in trace), 2)
    self.assertEqual([m['params']['prompt'][0]['text'] for m in trace
                      if m.get('method') == 'session/prompt'], ['first', 'fresh'])

  async def test_pending_cancel_write_uses_turn_deadline(self):
    client = await self.start({'steps': [
      {'update': {'sessionUpdate': 'plan', 'entries': []}}, {'wait_cancel': True}]})
    client.CANCEL_GRACE = client.TERMINATE_GRACE = .1
    conn = client.connection
    turn = asyncio.create_task(client.prompt('first'))
    try:
      async def wait_for_plan():
        while not any(e['kind'] == 'plan' for e in self.events):
          await asyncio.sleep(.01)
      await asyncio.wait_for(wait_for_plan(), 4)
      # The transport write can complete only after escalation starts.
      terminated = asyncio.Event()
      async def pending_write(method, params):
        self.assertEqual(method, 'session/cancel')
        await terminated.wait()

      terminate = conn.terminate
      async def terminate_child(grace):
        terminated.set()
        await terminate(grace)

      with patch.object(conn, 'notify', side_effect=pending_write) as write, \
           patch.object(conn, 'terminate', side_effect=terminate_child) as stop:
        await asyncio.wait_for(client.cancel(), 4)
        write.assert_awaited_once()
        stop.assert_awaited_once_with(client.TERMINATE_GRACE)
      self.assertEqual(await asyncio.wait_for(turn, 4), {'stopReason': 'cancelled'})
      self.assertEqual(self.events[-2], {'kind': 'message.final', 'text': 'Stopped on request.'})
    finally:
      if not turn.done():
        turn.cancel()
      await asyncio.gather(turn, return_exceptions=True)

  async def test_forced_cancel_recovers_without_replaying(self):
    await self.check_forced_cancel_recovery()

  async def test_cancel_write_error_still_stops_and_recovers(self):
    await self.check_forced_cancel_recovery(write_error=TransportError('agent_exited'))

  async def check_forced_cancel_recovery(self, write_error=None):
    client = await self.start({'ignore_cancel': True, 'ignore_term': True, 'steps': [
      {'update': {'sessionUpdate': 'agent_message_chunk', 'content': {'type': 'text', 'text': 'aborted-secret'}}},
      {'wait_cancel': True}]})
    client.CANCEL_GRACE = client.TERMINATE_GRACE = .1
    turn = asyncio.create_task(client.prompt('first'))
    async def wait_for_chunk():
      while not any(e['kind'] == 'message.delta' for e in self.events):
        await asyncio.sleep(.01)
    await asyncio.wait_for(wait_for_chunk(), 4)
    conn = client.connection
    with patch.object(conn, 'notify', wraps=conn.notify, side_effect=write_error) as notify:
      await asyncio.wait_for(client.cancel(), 4)
      notify.assert_awaited_once_with('session/cancel', {'sessionId': client.session_id})
    self.assertEqual((await turn)['stopReason'], 'cancelled')
    self.assertEqual(self.events[-2], {'kind': 'message.final', 'text': 'Stopped on request.'})
    self.assertFalse(client.stalled)
    (self.home / 'script.json').write_text(json.dumps({'steps': [{'update': {
      'sessionUpdate': 'agent_message_chunk', 'content': {'type': 'text', 'text': 'fresh'}}}]}), encoding='utf-8')
    await asyncio.wait_for(client.prompt('second'), 5)
    self.assertEqual(self.events[-2], {'kind': 'message.final', 'text': 'fresh'})
    self.assertEqual([m['params']['prompt'][0]['text'] for m in self.messages()
                      if m.get('method') == 'session/prompt'], ['first', 'second'])
    self.assertIn('session/load', [m.get('method') for m in self.messages()])

  def _summary_reply(self):
    summary = Summary()
    for event in self.events:
      summary.consume(event)
    return summary.reply

  async def test_ordinary_adapter_turn_resolves_summary_once(self):
    client = await self.start({'steps': [
      {'update': {'sessionUpdate': 'agent_message_chunk', 'content': {'type': 'text', 'text': 'hello'}}},
      {'stop': 'end_turn'}]})
    summary = Summary(workspace=self.workspace)
    with patch.object(summary, '_resolve_reply', wraps=summary._resolve_reply) as resolve:
      client.on_event = summary.consume
      await client.prompt('once')
      self.assertEqual(resolve.call_count, 1)
      self.assertEqual(summary.reply, 'hello')

  async def test_provider_cancel_preserves_text_without_local_interrupt(self):
    client = await self.start({'steps': [
      {'update': {'sessionUpdate': 'agent_message_chunk', 'content': {'type': 'text', 'text': 'unfinished'}}},
      {'stop': 'cancelled'}]})
    await client.prompt('first')
    self.assertEqual(self.events[-2], {'kind': 'message.final', 'text': 'unfinished'})
    self.assertEqual(self.events[-1]['stop_reason'], 'cancelled')
    self.assertIsNone(self.events[-1]['cancel_reason'])
    self.assertEqual(self._summary_reply(), 'unfinished')
    self.assertNotIn('Stopped on request.', [event.get('text') for event in self.events])

  async def test_provider_cancel_without_text_uses_section_13_3_fallback(self):
    client = await self.start({'steps': [{'stop': 'cancelled'}]})
    await client.prompt('first')
    self.assertIsNone(self.events[-1]['cancel_reason'])
    self.assertEqual(self._summary_reply(), 'The turn produced no text.')

  async def test_permission_denial_survives_provider_cancel_and_end_turn(self):
    denial = ("Stopped: this host's read-only setting doesn't allow running commands. "
              "Ask the host owner for more access, or ask again without that step.")
    step_end = 'Ended after a tool step, without a final answer.'
    permission = {'toolCall': {'toolCallId': 'exec-1', 'kind': 'execute'},
                  'options': [{'kind': 'reject_once', 'optionId': 'no'},
                              {'kind': 'allow_once', 'optionId': 'yes'}]}
    chunk = lambda text: {'update': {'sessionUpdate': 'agent_message_chunk',
                                     'content': {'type': 'text', 'text': text}}}
    for reason in ('end_turn', 'max_tokens', 'max_turn_requests', 'refusal', 'cancelled'):
      for denied in (False, True):
        for trailing in (None, 'trailing answer'):
          with self.subTest(reason=reason, denied=denied, trailing=trailing):
            steps = []
            if denied:
              steps.append({'permission': permission})
            if trailing is not None:
              steps.append(chunk(trailing))
            steps.append({'stop': reason})
            client = await self.start({'steps': steps})
            await client.prompt('matrix')
            if denied:
              expected = denial
            elif trailing is not None:
              expected = trailing + '\n' + step_end if reason == 'max_turn_requests' else trailing
            else:
              expected = 'The turn produced no text.'
            self.assertEqual(self._summary_reply(), expected)
            self.assertNotIn('Stopped on request.', [event.get('text') for event in self.events])
            await client.close()

  async def test_local_cancel_beats_recorded_denial_and_trailing_text(self):
    permission = {'toolCall': {'toolCallId': 'exec-1', 'kind': 'execute'},
                  'options': [{'kind': 'reject_once', 'optionId': 'no'},
                              {'kind': 'allow_once', 'optionId': 'yes'}]}
    client = await self.start({'steps': [
      {'permission': permission},
      {'update': {'sessionUpdate': 'agent_message_chunk', 'content': {'type': 'text', 'text': 'after denial'}}},
      {'wait_cancel': True}]})
    turn = asyncio.create_task(client.prompt('cancel-after-denial'))
    try:
      async def wait_for_denied_chunk():
        while not (any(e['kind'] == 'approval.decided' and e.get('denied') for e in self.events)
                   and any(e['kind'] == 'message.delta' for e in self.events)):
          await asyncio.sleep(.01)
      await asyncio.wait_for(wait_for_denied_chunk(), 4)
      await asyncio.wait_for(client.cancel(), 4)
      self.assertEqual((await asyncio.wait_for(turn, 4))['stopReason'], 'cancelled')
      self.assertEqual(self.events[-1]['cancel_reason'], 'interrupt')
      self.assertEqual(self._summary_reply(), 'Stopped on request.')
    finally:
      if not turn.done():
        turn.cancel()
      await asyncio.gather(turn, return_exceptions=True)
      await client.close()

  async def test_usage_fallback_uses_total_tokens_over_context_window(self):
    client = await self.start({
      'promptMeta': {'usage': {'totalTokens': 1280, 'cachedReadTokens': 9000}, 'totalTokens': 5},
      'steps': [{'stop': 'end_turn'}],
      'session': {'models': {'currentModelId': 'grok-4.7', 'availableModels': [
        {'modelId': 'grok-4.7', 'name': 'Grok 4.7', '_meta': {'totalContextTokens': 256000}}]}}})
    await client.prompt('measure')
    usage = [event for event in self.events if event['kind'] == 'usage']
    self.assertEqual(usage, [{'kind': 'usage', 'usage': {'used': 1280, 'size': 256000}}])
    self.assertEqual(self.events[-1]['usage'], {'used': 1280, 'size': 256000})

  async def test_live_context_tokens_beat_summed_prompt_usage(self):
    client = await self.start({
      'promptMeta': {'usage': {'totalTokens': 900000, 'modelCalls': 8}, 'totalTokens': 5},
      'steps': [
        {'update': {'sessionUpdate': 'agent_message_chunk', 'content': {'type': 'text', 'text': 'a'}},
         'meta': {'totalTokens': 40000}},
        {'update': {'sessionUpdate': 'agent_message_chunk', 'content': {'type': 'text', 'text': 'b'}},
         'meta': {'totalTokens': 120000}},
        {'update': {'sessionUpdate': 'agent_message_chunk', 'content': {'type': 'text', 'text': 'c'}},
         'meta': {'totalTokens': 120000}},
        {'stop': 'end_turn'}],
      'session': {'models': {'currentModelId': 'grok-4.7', 'availableModels': [
        {'modelId': 'grok-4.7', 'name': 'Grok 4.7', '_meta': {'totalContextTokens': 256000}}]}}})
    await client.prompt('measure')
    usage = [event['usage'] for event in self.events if event['kind'] == 'usage']
    self.assertEqual(usage, [
      {'used': 40000, 'size': 256000},
      {'used': 120000, 'size': 256000}])
    self.assertEqual(self.events[-1]['usage'], {'used': 120000, 'size': 256000})
    self.assertNotIn(900000, [item.get('used') for item in usage])

  async def test_usage_update_beats_live_context_tokens(self):
    client = await self.start({
      'promptMeta': {'usage': {'totalTokens': 900000}},
      'steps': [
        {'update': {'sessionUpdate': 'usage_update', 'used': 2, 'size': 100}},
        {'update': {'sessionUpdate': 'agent_message_chunk', 'content': {'type': 'text', 'text': 'a'}},
         'meta': {'totalTokens': 120000}},
        {'stop': 'end_turn'}],
      'session': {'models': {'currentModelId': 'grok-4.7', 'availableModels': [
        {'modelId': 'grok-4.7', 'name': 'Grok 4.7', '_meta': {'totalContextTokens': 256000}}]}}})
    await client.prompt('measure')
    self.assertEqual(self.events[-1]['usage'], {'used': 2, 'size': 100})

  async def test_usage_update_beats_prompt_meta(self):
    client = await self.start({
      'promptMeta': {'usage': {'totalTokens': 1280}},
      'steps': [{'update': {'sessionUpdate': 'usage_update', 'used': 2, 'size': 100}}, {'stop': 'end_turn'}],
      'session': {'models': {'currentModelId': 'grok-4.7', 'availableModels': [
        {'modelId': 'grok-4.7', 'name': 'Grok 4.7', '_meta': {'totalContextTokens': 256000}}]}}})
    await client.prompt('measure')
    self.assertEqual(self.events[-1]['usage'], {'used': 2, 'size': 100})

  async def test_config_option_update_is_idle_and_value_is_a_bare_string(self):
    options = [
      {'id': 'model', 'category': 'model', 'type': 'select', 'currentValue': 'grok-4.7', 'options': [
        {'value': 'grok-4.7'}, {'value': 'grok-4.5'}]},
      {'id': 'reasoning_effort', 'category': 'thought_level', 'type': 'select', 'currentValue': 'high',
       'options': [{'value': 'high'}, {'value': 'low'}]}]
    client = await self.start({'session': {
      'configOptions': options,
      'models': {'currentModelId': 'grok-4.7', 'availableModels': [
        {'modelId': 'grok-4.7', 'name': 'Grok 4.7'}, {'modelId': 'grok-4.5', 'name': 'Grok 4.5'}]}}})
    self.assertTrue(client.can_set_model)
    self.assertIn('--gemini-dir', client._launch[0])
    client._notification('session/update', {'sessionId': client.session_id, 'update': {
      'sessionUpdate': 'config_option_update', 'configOptions': [
        dict(options[0], currentValue='grok-4.5'), options[1]]}})
    self.assertEqual(client.config_options[0]['currentValue'], 'grok-4.5')
    self.assertIsNone(client.last_update)
    self.assertEqual([event['kind'] for event in self.events], ['session.opened'])
    await client.set_config_option('reasoning_effort', 'low')
    await client.set_config_option('model', 'grok-4.5')
    sent = [message for message in self.messages() if message.get('method') == 'session/set_config_option']
    self.assertEqual([message['params']['value'] for message in sent], ['low', 'grok-4.5'])
    self.assertTrue(all(isinstance(message['params']['value'], str) for message in sent))
    self.assertEqual(client.models['currentModelId'], 'grok-4.5')
    self.assertIsNone(client.last_update)
    self.assertNotIn('authenticate', [message.get('method') for message in self.messages()])

  async def test_handshake_config_option_update_preserves_wire_order(self):
    base_model = {'id': 'model', 'category': 'model', 'type': 'select', 'currentValue': 'qwen4',
                  'options': [{'value': 'qwen4'}]}
    efforts = [{'value': 'none', 'name': 'Thinking off'}, {'value': 'default', 'name': 'Default'}]
    default_opts = [base_model, {'id': 'reasoning_effort', 'category': 'thought_level', 'type': 'select',
                                 'currentValue': 'default', 'options': efforts}]
    off_opts = [base_model, {'id': 'reasoning_effort', 'category': 'thought_level', 'type': 'select',
                             'currentValue': 'none', 'options': efforts}]
    models = {'currentModelId': 'qwen4', 'availableModels': [{'modelId': 'qwen4', 'name': 'qwen4'}]}
    for method, resume_id in (('session/new', None), ('session/load', 'fake-session')):
      for label, session_opts, phase, update_opts, expected in [
        ('after_overrides_default', default_opts, 'after', off_opts, 'none'),
        ('after_overrides_empty_reply', [], 'after', off_opts, 'none'),
        ('before_retained_when_reply_omitted', None, 'before', off_opts, 'none'),
        ('explicit_empty_reply_overrides_earlier_before', [], 'before', off_opts, None),
        ('reply_overrides_earlier_before', off_opts, 'before', default_opts, 'none'),
      ]:
        with self.subTest(method=method, label=label):
          session_payload = {'models': models}
          if session_opts is not None:
            session_payload['configOptions'] = session_opts
          update_received = asyncio.Event()

          def observe(direction, msg):
            if (direction == 'in' and msg.get('method') == 'session/update'
                and msg['params']['update'].get('sessionUpdate') == 'config_option_update'):
              update_received.set()

          client = await self.start({
            'session': session_payload,
            'handshake': {method: {phase: [
              {'update': {'sessionUpdate': 'config_option_update', 'configOptions': update_opts}}
            ]}},
          }, resume=resume_id, observer=observe)
          if phase == 'after':
            # The peer flushes the reply and update separately. open() can finish between them.
            await asyncio.wait_for(update_received.wait(), 4)
          if expected is None:
            self.assertEqual(client.config_options, [])
          else:
            effort_opt = next(o for o in client.config_options if o.get('category') == 'thought_level')
            self.assertEqual(effort_opt['currentValue'], expected)
          await client.close()

  async def test_profile_arg_is_omitted_when_unset(self):
    self.events = []
    spec = self.home / 'script.json'
    spec.write_text('{}', encoding='utf-8')
    client = AcpSession(self.workspace, self.events.append)
    argv = [sys.executable, '-B', str(FAKE), '--script', str(spec)]
    self.addAsyncCleanup(client.close)
    await client.open(argv, log_path=self.home / 'state' / 'child.log',
                      profile_dir=self.home / 'unused-profile', profile_arg=None)
    self.assertNotIn('--gemini-dir', client._launch[0])
    self.assertFalse((self.home / 'unused-profile').exists())

  async def test_wrong_protocol(self):
    with self.assertRaisesRegex(TransportError, 'unsupported_protocol'):
      await self.start({'protocolVersion': 2})

  async def test_framing_correlated_ids_late_reply_and_timeout(self):
    # Deliberately split a notification across writes, then return responses out of order.
    peer = """import sys,json,time
read=lambda:json.loads(sys.stdin.buffer.readline())
a,b=read(),read()
line=b'{"jsonrpc":"2.0","method":"test","params":{}}'
sys.stdout.buffer.write(line[:7]);sys.stdout.buffer.flush();time.sleep(.03)
sys.stdout.buffer.write(line[7:]+bytes([10]));sys.stdout.buffer.flush()
for req in (b,a):
 print(json.dumps({'jsonrpc':'2.0','id':req['id'],'result':req['method']}),flush=True)
late=read();time.sleep(.15)
print(json.dumps({'jsonrpc':'2.0','id':late['id'],'result':'too late'}),flush=True)
last=read();print(json.dumps({'jsonrpc':'2.0','id':last['id'],'result':'alive'}),flush=True)
sys.stdin.buffer.read()
"""
    notes = []
    conn = await Connection.open([sys.executable, '-B', '-c', peer], self.workspace, self.home / 'log',
                                 lambda m, p: notes.append(m), lambda m, p: {})
    self.addAsyncCleanup(conn.close)
    self.assertEqual(await asyncio.gather(conn.request('first', {}), conn.request('second', {})), ['first', 'second'])
    self.assertEqual(notes, ['test'])
    with self.assertRaises(asyncio.TimeoutError):
      await conn.request('timeout', {}, timeout=.03)
    self.assertEqual(await conn.request('last', {}), 'alive')


if __name__ == '__main__':
  unittest.main()
