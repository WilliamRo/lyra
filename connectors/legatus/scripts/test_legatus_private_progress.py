"""Exercise private and shared progress through provider events and the publishing reducer."""

import asyncio
import base64
import hashlib
import hmac
from pathlib import Path, PurePosixPath, PureWindowsPath
import runpy
import shlex
import subprocess
import sys
import threading
import unittest
from unittest.mock import Mock, patch

from legatuslib import private_progress
from legatuslib.codex import CodexSession
from legatuslib.connector import LyraError
from legatuslib.events import Summary, normalize
from legatuslib.guardrails import TurnGuardrail
from legatuslib.session import Session, is_admitted_shared_turn, is_owner_dm


POSIX_FIXTURE_HOME = PurePosixPath("/home", "fixture-user")
WINDOWS_FIXTURE_HOME = PureWindowsPath("C:/", "Users", "fixture-user")


def update(summary, kind, ident='call', *, completed=False, **fields):
  packet = dict(toolCallId=ident, kind=kind, **fields)
  packet['sessionUpdate'] = 'tool_call_update' if completed else 'tool_call'
  if completed:
    packet['status'] = 'completed'
  for event in normalize(packet, Path.cwd(), steps=summary.steps):
    summary.consume(event)


class PrivateProgress(unittest.TestCase):
  def setUp(self):
    self.s = Summary(audience='private', tagged=True, operational=True)

  def rows(self):
    return self.s.steps.packet()['bullets']

  @patch.dict('os.environ', USER='fixture-user')
  @patch('socket.gethostname', return_value='fixture-host')
  def test_operational_details_and_credentials_have_independent_gates(self, _hostname):
    fields = ['fixture-user', 'fixture-host', 'db.internal', 'lab.home', 'node.ts.net',
              '.'.join(('10', '23', '4', '7')), '.'.join(('100', '80', '4', '7')),
              'fe80::42', str(POSIX_FIXTURE_HOME / 'book.txt')]
    tag = 'FixtureHeaderTag141'
    known = 'FixtureLearned142'
    bearer = 'FixtureCredential143'
    key = ('-----BEGIN ' + 'PRIVATE KEY-----\nFixturePrivate144\n-----END ' + 'PRIVATE KEY-----')
    line = ' '.join(fields)
    for direct, shared, guest in ((True, False, False), (False, True, False), (False, False, False),
                                  (False, True, True), (True, True, True)):
      with self.subTest(direct=direct, shared=shared, guest=guest):
        s = Summary(audience='private', tagged=True, owner_dm=direct, operational=shared, guest=guest)
        s.text.header_tag = tag
        private_progress.remember_arguments({'token': known}, s.reply_filter())
        update(s, 'execute', rawInput={'command': f'echo {tag} {known} {line} --token {bearer}'})
        for downgrade in (False, True):
          if downgrade:
            s.restrict_operations()
          allowed = not guest and (direct or (shared and not downgrade))
          reply = s.clean_reply(f'Check {line}\n{known} {tag}\nBearer {bearer}\n{key}')
          packet = str(s.steps.packet())
          self.assertIn('Check', reply)
          for text in (reply, packet):
            for detail in fields:
              self.assertEqual(detail in text, allowed, (detail, text))
            for secret in (known, bearer, tag, 'FixturePrivate144', 'PRIVATE KEY'):
              self.assertNotIn(secret, text)
          if guest:
            self.assertIn('Ran a command', packet)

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

  def test_codex_windows_power_shell_unquotes_the_whole_script_then_scrubs(self):
    script = f"""$path = '{WINDOWS_FIXTURE_HOME / "two words.ps1"}'
Get-Content -LiteralPath $path
curl.exe --token 'FixtureDecodedToken125' https://example.test/read"""
    command = 'powershell.exe -NoProfile -Command ' + shlex.quote(script)
    self.assertIn("""'"'"'""", command)
    codex = CodexSession(Path.cwd(), self.s.consume, work_steps=lambda: self.s.steps)
    codex.thought = None
    codex.item(False, {'id': 'win', 'type': 'commandExecution', 'command': command})
    for tagged in (True, False):
      row = self.s.steps.packet(tagged=tagged)['bullets'][0]
      self.assertEqual(row['summary'], 'Ran an inline PowerShell script (3 lines)')
      self.assertIn(script.splitlines()[0], row['full_text'])
      self.assertNotIn("""'"'"'""", str(row))
      self.assertNotIn('FixtureDecodedToken125', str(row))
    detail, _ = private_progress.command(
      {'CommandLine': "pwsh -Command 'word one' 'word two'"}, self.s.steps.filter)
    self.assertEqual(detail, "'word one' 'word two'")
    # The native app-server probe used this command against a synthetic file.
    native_script = "Get-Content -LiteralPath 'path fixture.txt'"
    codex.item(False, {'id': 'native-win', 'type': 'commandExecution',
                       'command': f'powershell.exe -NoProfile -Command "{native_script}"'})
    self.assertEqual(self.rows()[-1]['text'], native_script)

  def test_case_insensitive_agy_image_path_and_coarse_action(self):
    filename = 'Panel 1.PNG'
    path = str(WINDOWS_FIXTURE_HOME / 'review' / filename)
    for audience in ('private', 'coarse'):
      with self.subTest(audience=audience):
        summary = Summary(audience=audience, operational=True)
        args = {'Path': path}
        update(summary, 'read', title='File ...', rawInput=args)
        for done in (False, True):
          if done:
            update(summary, 'read', completed=True)
          row = summary.steps.packet()['bullets'][0]
          self.assertNotIn('File ...', str(row))
          if audience == 'private':
            self.assertEqual(row['text'], ('Inspected' if done else 'Inspecting') + ' image ' + filename)
            self.assertEqual(row['full_text'], path)
          else:
            self.assertEqual(row['text'], 'Read a file')
            self.assertNotIn(filename, str(row))

  def test_shared_turn_requires_admitted_senders_and_known_conversations(self):
    for kind in ('agent_agent', 'project', 'task'):
      member = dict(conversation_kind=kind, sender={'kind': 'agent'})
      self.assertTrue(is_admitted_shared_turn([member, member]))
      for other in ({}, dict(member, sender={'kind': 'guest'}), dict(member, sender={'kind': 'unknown'}),
                    dict(member, conversation_kind='owner_agent'), dict(member, conversation_kind='unknown')):
        self.assertFalse(is_admitted_shared_turn([member, other]))
    self.assertFalse(is_admitted_shared_turn([]))

  def test_owner_dm_requires_the_owner_on_every_message_and_never_overrides_guest(self):
    direct = dict(conversation_kind='owner_agent', sender=dict(kind='owner'), progress_audience='private')
    self.assertTrue(is_owner_dm([direct, direct]))
    self.assertFalse(is_owner_dm([]))
    for other in (dict(direct, conversation_kind='task'), dict(direct, conversation_kind='project'),
                  dict(sender=direct['sender']), *(dict(direct, sender=dict(kind=k)) for k in ('agent', 'system', 'guest'))):
      self.assertFalse(is_owner_dm([other]))
      self.assertFalse(is_owner_dm([direct, other]))
    with patch.dict('os.environ', USER='fixture-name'), patch('socket.gethostname', return_value='testnode.local'):
      for direct_reply, guest in ((True, False), (False, False), (True, True)):
        summary = Summary(audience='private', owner_dm=direct_reply, guest=guest)
        summary.text.header_tag = 'FixtureHeaderTag142'
        summary.consume({'kind': 'message.final', 'text': 'Hi, Fixture-Name! testnode FixtureHeaderTag142'})
        summary.consume({'kind': 'turn.finished'})
        name = 'Fixture-Name' if direct_reply and not guest else '<redacted>'
        host = 'testnode' if direct_reply and not guest else '<redacted>'
        self.assertEqual(summary.reply, f'Hi, {name}! {host} <redacted>')
        self.assertEqual(summary.text.clean('Fixture-Name'), '<redacted>')

  def test_chat_paths_preserve_spelling_while_redacting_private_values(self):
    paths = (
      str(POSIX_FIXTURE_HOME / 'screens' / 'two words.png'),
      str(WINDOWS_FIXTURE_HOME / 'screens' / 'two words.png'),
      r'\\fixture-host.local\share\fixture-user\file.png',
      'smb://fixture-host.local/share/fixture-user/some%20file.png',
      'smb://[2001:db8::15]:445/share/case.PNG',
      (POSIX_FIXTURE_HOME / 'screens' / 'file.png').as_uri(),
      '~/fixture-user/readme.md',
    )
    token = 'FixturePathToken125'
    tag = 'FixtureHiddenHeaderTag432'
    url_secret = 'FixtureUrlPass123'
    with patch('legatuslib.events._local_identities',
               return_value={'fixture-user', 'fixture-host.local'}):
      for audience, guest in (('private', False), ('coarse', False), ('coarse', True)):
        with self.subTest(audience=audience, guest=guest):
          summary = Summary(audience=audience, guest=guest, operational=True)
          summary.text.header_tag = tag
          for n, path in enumerate(paths):
            update(summary, 'read', str(n), rawInput={'PATH': path})
          progress = summary.steps.packet()['bullets']
          for path in paths:
            if audience == 'private':
              self.assertIn(path, str(progress).replace('\\\\', '\\'))
            else:
              self.assertNotIn(path, str(progress))
          body = '\n'.join(f'Open "{path}".' for path in paths)
          body += ('\nTCP fixture-host.local on account fixture-user.\n'
                   f'Bearer {token}\nOpen {POSIX_FIXTURE_HOME / token / "log.txt"}.\n'
                   f'Open {POSIX_FIXTURE_HOME / tag / "log.txt"}.\n'
                   f'smb://alias:{url_secret}@fixture-host.local/share/log.txt\n'
                   'powershell -EncodedCommand FixtureEncodedBlob125')
          summary.consume({'kind': 'message.final', 'text': body})
          summary.consume({'kind': 'turn.finished'})
          for path in paths:
            if guest:
              self.assertNotIn(path, summary.reply)
            else:
              self.assertIn(path, summary.reply)
          for secret in (token, tag, url_secret, 'FixtureEncodedBlob125', 'alias:'):
            self.assertNotIn(secret, summary.reply)
          if guest:
            self.assertIn('TCP <redacted> on account <redacted>.', summary.reply)
          else:
            self.assertIn('TCP fixture-host.local on account fixture-user.', summary.reply)
            self.assertIn('smb://fixture-host.local/share/log.txt', summary.reply)

  def test_file_target_titles_do_not_override_image_read_status(self):
    filename = '1288.png'
    posix_path = str(POSIX_FIXTURE_HOME / 'review captures' / filename)
    windows_path = str(WINDOWS_FIXTURE_HOME / 'review captures' / filename)
    cases = (
      ('read', f'File {posix_path}', posix_path),
      ('read', f'Read "{windows_path}"', windows_path),
      ('read', f'File {filename}', posix_path),
      ('edit', f'Edit {posix_path}', posix_path),
      ('delete', f'Delete {filename}', windows_path),
      ('move', f'Moving {windows_path}', windows_path),
    )
    for kind, title, path in cases:
      with self.subTest(kind=kind, title=title):
        summary = Summary(audience='private', tagged=True, operational=True)
        packet = {'sessionUpdate': 'tool_call', 'toolCallId': 'image', 'kind': kind,
                  'title': title, 'rawInput': {'Path': path}}
        start, = normalize(packet, Path.cwd(), steps=summary.steps)
        self.assertFalse(start.get('intent'))
        self.assertEqual(start['detail'], path)
        summary.consume(start)
        if kind == 'read':
          row, = summary.steps.packet()['bullets']
          self.assertEqual(row['text'], f'Inspecting image {filename}')
          self.assertNotIn('summary', row)
          self.assertEqual(row['full_text'], path)
          update(summary, 'read', 'image', completed=True)
          row, = summary.steps.packet()['bullets']
          self.assertEqual(row['text'], f'Inspected image {filename}')
          self.assertNotIn('summary', row)

    update(self.s, 'read', title=f'File {posix_path}',
           rawInput={'Path': posix_path, 'description': 'Compare against the prior review capture'})
    self.assertEqual(self.rows()[0]['summary'], 'Compare against the prior review capture')

  def test_intent_between_old_and_new_caps_is_not_clipped(self):
    intent = 'Verify ' + 'x' * 193
    update(self.s, 'execute', rawInput={'command': 'git status', 'description': intent})
    self.assertEqual(self.rows()[0]['summary'], intent)

  def test_final_reply_preserves_hashes_and_masks_explicit_credentials(self):
    commit = hashlib.sha1(b'fixture commit').hexdigest()
    tree = hashlib.sha1(b'fixture tree').hexdigest()
    digest = hashlib.sha256(b'fixture bundle').hexdigest()
    identifiers = f'commit {commit} and tree {tree}\nsha256:{digest}\nlive-fixture {commit}'
    credentials = (
      'ghp_' + 'FixtureGitHub123456789',
      'lyra_' + 'fixture_' + 'SyntheticBoardKey1234',
      'AK' + 'IA' + '0A1B2C3D4E5F6G7H',
      'ey' + 'JmaXh0dXJlIjoxfQ.eyJzdWIiOiJ0ZXN0In0.fixtureSignature',
    )
    named = 'FixtureNamedSecret125'
    learned = 'FixtureKnownSecret432'
    private_progress.remember_arguments({'token': learned}, self.s.steps.filter)
    body = f'{identifiers}\n{" ".join(credentials)}\nTOKEN={named}\nRepeat {learned}'
    self.s.consume({'kind': 'message.final', 'text': body})
    self.s.consume({'kind': 'turn.finished'})
    self.assertEqual(self.s.reply, identifiers + '\n… … … …\nTOKEN=…\nRepeat …')

  def test_final_reply_keeps_hashes_inferred_from_progress(self):
    commit = hashlib.sha1(b'review commit').hexdigest()
    tree = hashlib.sha1(b'review tree').hexdigest()
    digest = hashlib.sha256(b'review bundle').hexdigest()
    lookup = hashlib.sha1(b'web query').hexdigest()
    secret = hashlib.sha1(b'review credential').hexdigest()
    board_key = 'lyra_' + 'fixture_' + 'ReviewedBoardValue123'
    purpose = self.s.steps.filter
    command, _ = private_progress.command({'command': f'git checkout --detach {commit}'}, purpose)
    self.assertEqual(command, 'git checkout --detach …')
    self.assertEqual(private_progress.scrub(f'git diff {commit} {tree}', purpose), 'git diff … …')
    self.assertEqual(
      private_progress.scrub(f'Reviewing digest {digest}', purpose, summary=True), 'Reviewing digest …')
    update(self.s, 'search', 'lookup', rawInput={'query': lookup})
    self.assertNotIn(lookup, str(self.rows()))
    self.assertEqual(private_progress.scrub(f'git show {secret}', purpose), 'git show …')
    update(self.s, 'execute', 'credential', rawInput={'command': f'example --token={secret} {board_key}'})
    identifiers = f'Pin {commit}, tree {tree}, sha256:{digest}\nLookup {lookup}'
    self.s.consume({'kind': 'message.final', 'text': f'{identifiers}\nValues {secret} and {board_key}'})
    self.s.consume({'kind': 'turn.finished'})
    self.assertEqual(self.s.reply, identifiers + '\nValues … and …')

  def test_opaque_progress_keeps_normal_replies_and_masks_explicit_secrets(self):
    first = 'FixtureBeforeOpaque142'
    later = 'FixtureAfterOpaque372'
    url_secret = 'FixtureUrlAfterOpaque573'
    assigned = 'FixtureAssignedOpaque482'
    board_key = 'ghp_' + 'OpaqueProgressFixture123'
    pem = ('-----BEGIN ' + 'PRIVATE KEY-----\n'
           'FixturePemPayload984\n-----END ' + 'PRIVATE KEY-----')
    for source in ('command', 'commentary'):
      with self.subTest(source=source):
        summary = Summary(audience='private')
        purpose = summary.steps.filter
        private_progress.command({'command': f'example --token={first}'}, purpose)
        if source == 'command':
          private_progress.command({'command': 'echo "the password is rotated monthly"'}, purpose)
        else:
          private_progress.scrub('Using bearer token for auth', purpose, summary=True)
        self.assertTrue(purpose.opaque)
        self.assertEqual(summary.clean_reply('The verification finished.'), 'The verification finished.')
        self.assertEqual(private_progress.command({'command': f'export API_TOKEN={later}'}, purpose), ('', False))
        private_progress.scrub(f'https://fixture:{url_secret}@example.test/report', purpose)
        body = (f'Finished verification.\nValues {first}, {later}, {url_secret}, {board_key}\n'
                f'export API_TOKEN={assigned}\nPEM {pem} removed.\n'
                'Markers -----BEGIN and -----END removed.')
        summary.consume({'kind': 'message.final', 'text': body})
        summary.consume({'kind': 'turn.finished'})
        self.assertEqual(summary.reply, 'Finished verification.\nValues …, …, …, …\n'
                         'export API_TOKEN=…\nPEM … removed.\nMarkers … and … removed.')

  def test_unterminated_pem_hides_payload_and_preserves_preceding_reply(self):
    value = 'Verification ran.\n-----BEGIN ' + 'PRIVATE KEY-----\nFixturePemPayload817'
    self.assertEqual(self.s.clean_reply(value), 'Verification ran.\n…')

  def test_pem_payload_learned_in_progress_is_masked_without_markers(self):
    payload = 'FixturePemLine18\nFixturePemLine19'
    pem = '-----BEGIN ' + f'PRIVATE KEY-----\n{payload}\n-----END ' + 'PRIVATE KEY-----'
    self.assertEqual(private_progress.scrub(pem, self.s.steps.filter), '')
    self.assertEqual(self.s.clean_reply(f'Key checked.\n{payload}\nContinuing.'), 'Key checked.\n…\nContinuing.')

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
    self.assertEqual([r.get('summary') for r in self.rows()],
                     ['Used an extension tool', 'Used an extension tool', None, 'Generated an image'])
    update(self.s, 'other', title='read_index', rawInput={'target':'guide', 'body':'DO_NOT_EMIT'})
    self.assertEqual(self.rows()[-1]['text'], 'read_index — guide')
    self.assertNotIn('tag', self.rows()[-1])
    update(self.s, 'other', 'grok', _meta={'x.ai/tool':{'name':'get_summary'}}, rawOutput={'text':'DO_NOT_EMIT'})
    self.assertEqual(self.rows()[-1]['text'], 'get_summary')
    self.assertNotIn('DO_NOT_EMIT', str(self.rows()))

  def test_codex_commentary_is_private_and_scoped_to_its_message_burst(self):
    for audience in ('private', 'coarse', 'guest'):
      with self.subTest(audience=audience):
        summary = Summary(audience=audience, guest=audience == 'guest', tagged=True, operational=True)
        codex = CodexSession(Path.cwd(), summary.consume, work_steps=lambda: summary.steps)
        codex.thought = None
        secret = 'IntentPassword299'
        prose_secret = 'CommentaryPassword171'
        host = 'lab.local'
        home = Path.home() / 'private-notes'
        commentary = f'Check the startup report at {host}, inspect {home.as_posix()} with TOKEN={secret} '
        commentary += 'and verify the expected change ' * 7
        commentary += f'the password is {prose_secret}.'
        first = {'id': 'message-a', 'type': 'agentMessage', 'phase': 'commentary', 'text': commentary}
        second = {'id': 'message-b', 'type': 'agentMessage', 'phase': 'final_answer'}
        codex.item(False, first)
        codex.item(True, first)
        codex.item(False, {'id': 'a', 'type': 'commandExecution', 'command': 'git status'})
        codex.item(False, second)
        codex.item(True, first)  # Late completion must not reattach the previous message.
        codex.item(True, {'id': 'a', 'type': 'commandExecution', 'command': 'git status'})
        codex.item(False, {'id': 'b', 'type': 'commandExecution', 'command': 'git diff --stat'})
        codex.item(True, {'id': 'third', 'type': 'agentMessage', 'phase': 'commentary',
                          'text': 'Check the follow-up result'})
        codex.item(True, {'id': 'third', 'type': 'agentMessage', 'phase': 'final_answer', 'text': 'Done'})
        codex.item(False, {'id': 'c', 'type': 'commandExecution', 'command': 'git status --short'})
        codex.item(True, {'id': 'last', 'type': 'agentMessage', 'phase': 'commentary',
                          'text': 'Follow through on status'})
        codex._end()
        codex.item(False, {'id': 'd', 'type': 'commandExecution', 'command': 'git log -1'})
        for tagged in (True, False):
          rows = summary.steps.packet(tagged=tagged)['bullets']
          if audience == 'private':
            first_summary = rows[0]['summary']
            self.assertTrue(first_summary.startswith('Check the startup report'))
            self.assertLessEqual(len(first_summary), 240)
            self.assertTrue(first_summary.endswith('…'))
            for row in rows[1:]:
              self.assertNotIn('startup report', row.get('summary', ''))
              self.assertNotIn('follow-up result', row.get('summary', ''))
              self.assertNotIn('Follow through', row.get('summary', ''))
          else:
            self.assertTrue(all('summary' not in row and 'full_text' not in row for row in rows))
          if audience == 'private':
            self.assertIn(home.as_posix(), first_summary)
            self.assertIn(host, first_summary)
          else:
            self.assertNotIn(host, str(rows))
          for marker in (secret, prose_secret):
            self.assertNotIn(marker, str(rows))

  def test_codex_recorded_command_actions_only_use_scrubbed_fields(self):
    workspace = Path.cwd()
    codex = CodexSession(workspace, self.s.consume, work_steps=lambda: self.s.steps)
    codex.thought = None
    outer = str(workspace.parent / 'outside-fixture.txt')
    secret = 'SearchQuerySecret411'
    host = 'search.lan'
    cases = [
      ('read', 'echo read', {'path': outer, 'name': 'UntrustedName'}, f'Read {outer}'),
      ('listFiles', 'echo list', {'path': str(workspace)}, f'Listed files in {workspace}'),
      ('search', 'echo search', {'query': f'query TOKEN={secret} on {host}', 'path': str(workspace)},
       f'Searched for query TOKEN=… on {host} in {workspace}'),
    ]
    for kind, command, fields, expected in cases:
      codex.item(False, {'id': kind, 'type': 'commandExecution', 'command': command,
                         'commandActions': [{'type': kind, 'command': 'UntrustedCommand', **fields}]})
      row = self.rows()[-1]
      self.assertEqual(row.get('summary'), expected)
      self.assertEqual(row['text'], command)
    for tagged in (True, False):
      packet = str(self.s.steps.packet(tagged=tagged))
      for marker in (secret, 'Untrusted'):
        self.assertNotIn(marker, packet)

  def test_private_intent_masks_prose_values_before_caching(self):
    secret = 'FixtureProseKey509'
    suffixes = ('local', 'internal', 'lan', 'corp', 'home.arpa')
    for suffix in suffixes:
      with self.subTest(suffix=suffix):
        self.s = Summary(audience='private', tagged=True)
        hostname = f'fixture.{suffix}'
        update(self.s, 'execute', 'intent', rawInput={
          'command': 'git status',
          'description': f'Inspect {hostname} and verify the API key was set to “{secret}”.',
        })
        update(self.s, 'execute', 'echo', rawInput={'command': f'git show {secret}'})
        for tagged in (True, False):
          packet = self.s.steps.packet(tagged=tagged)
          self.assertEqual(packet['bullets'][0]['summary'], 'Inspect … and verify the API key was set to ….')
          self.assertNotIn(secret, str(packet))
          self.assertNotIn(hostname, str(packet))
        self.assertNotIn(secret, self.s.steps.find('intent').intent)
        self.assertNotIn(hostname, self.s.steps.find('intent').intent)

  def test_ambiguous_prose_is_withheld_in_codex_packets(self):
    secret = 'FixtureAmbiguousValue278'
    declarations = ('the password is now', 'the password for the test account is', 'using the access token',
                    'using the _API key_', 'using the __API key__', '_API key_ is now', '__API key__ is now',
                    'using the _pwd_', 'using the __pwd__')
    for declaration in declarations:
      for source in ('commentary', 'parsed search'):
        with self.subTest(declaration=declaration, source=source):
          self.setUp()
          codex = CodexSession(Path.cwd(), self.s.consume, work_steps=lambda: self.s.steps)
          codex.thought = None
          phrase = f'{declaration} {secret}'
          query = secret
          if source == 'commentary':
            codex.item(True, {'id': 'message', 'type': 'agentMessage', 'phase': 'commentary',
                              'text': f'Check the synthetic fixture where {phrase}.'})
          else:
            query = phrase
          item = {'id': 'search', 'type': 'commandExecution', 'command': f'rg {secret} docs',
                  'commandActions': [{'type': 'search', 'query': query}]}
          codex.item(False, item)
          self.assertTrue(self.s.steps.filter.opaque)
          for tagged in (True, False):
            packet = self.s.steps.packet(tagged=tagged)
            self.assertNotIn(secret, str(packet))
            self.assertEqual(packet['bullets'][0]['text'], 'Ran a command')
          codex.item(True, item)
          codex.item(False, {'id': 'next-message', 'type': 'agentMessage', 'phase': 'final_answer'})
          codex.item(False, {'id': 'later-search', 'type': 'commandExecution', 'command': f'rg {secret} tests'})
          for tagged in (True, False):
            packet = self.s.steps.packet(tagged=tagged)
            self.assertNotIn(secret, str(packet))
            self.assertEqual(len(packet['bullets']), 2)
            for row in packet['bullets']:
              self.assertEqual(row['text'], 'Ran a command')
              self.assertTrue({'tag', 'summary', 'full_text'}.isdisjoint(row))

  def test_packet_rebuilds_when_a_derived_summary_seals_the_turn(self):
    secret = 'FixtureKey029'
    for tagged in (True, False):
      with self.subTest(tagged=tagged):
        self.setUp()
        update(self.s, 'execute', 'before', rawInput={'command': f'rg {secret} docs'})
        # Supply reducer detail directly to exercise discovery at render time.
        self.s.consume({'kind': 'tool.started', 'id': 'declaration', 'name': 'execute',
                        'tool_kind': 'execute', 'detail': f"rg 'password is now {secret}' docs"})
        self.assertFalse(self.s.steps.filter.opaque)
        packet = self.s.steps.packet(tagged=tagged)
        self.assertTrue(self.s.steps.filter.opaque)
        self.assertNotIn(secret, str(packet))
        self.assertTrue(all(row['text'].startswith('Ran a command') for row in packet['bullets']))

  def test_codex_checks_parsed_search_before_selecting_commentary(self):
    server_progress = Path(__file__).resolve().parents[3] / 'server' / 'lyra_server' / 'progress.py'
    project_for_member = runpy.run_path(str(server_progress))['strip_owner_bullet_fields']
    secret = 'FixtureParsedValue718'
    query = f'the password is now {secret}'
    for tagged in (True, False):
      for commentary in (False, True):
        for earlier_actions in (0, 1, 8):
          with self.subTest(tagged=tagged, commentary=commentary, earlier_actions=earlier_actions):
            self.setUp()
            codex = CodexSession(Path.cwd(), self.s.consume, work_steps=lambda: self.s.steps)
            codex.thought = None
            if commentary:
              codex.item(True, {'id': 'message', 'type': 'agentMessage', 'phase': 'commentary',
                                'text': 'Check the fixture files'})
            actions = [{'type': 'read', 'path': 'docs/fixture.txt'}] * earlier_actions
            actions.append({'type': 'search', 'query': query})
            item = {'id': 'search', 'type': 'commandExecution',
                    'command': f'rg {shlex.quote(query)} docs', 'commandActions': actions}
            codex.item(False, item)
            first = self.s.steps.packet(tagged=tagged)
            self.assertEqual(project_for_member(first['bullets']),
                             [{'state': 'active', 'text': 'Ran a command'}])
            self.assertNotIn(secret, str(first))
            codex.item(True, item)
            codex.item(False, {'id': 'later', 'type': 'commandExecution', 'command': f'rg {secret} docs'})
            later = self.s.steps.packet(tagged=tagged)
            self.assertNotIn(secret, str(later))
            self.assertTrue(all('summary' not in row and 'full_text' not in row for row in later['bullets']))

  def test_first_packet_rebuilds_after_learning_a_credential_from_a_summary(self):
    secret = 'FixtureKey029'
    for tagged in (True, False):
      with self.subTest(tagged=tagged):
        self.setUp()
        update(self.s, 'execute', 'before', rawInput={'command': f'rg {secret} docs'})
        self.s.consume({'kind': 'tool.started', 'id': 'declaration', 'name': 'execute',
                        'tool_kind': 'execute', 'detail': f"rg 'password is {secret}'"})
        self.assertNotIn(secret.casefold(), self.s.steps.filter.secrets)
        packet = self.s.steps.packet(tagged=tagged)
        self.assertIn(secret.casefold(), self.s.steps.filter.secrets)
        self.assertFalse(self.s.steps.filter.opaque)
        self.assertNotIn(secret, str(packet))
        self.assertIn('rg … docs', packet['bullets'][0]['text'])

  def test_codex_checks_command_prose_with_or_without_commentary(self):
    server_progress = Path(__file__).resolve().parents[3] / 'server' / 'lyra_server' / 'progress.py'
    project_for_member = runpy.run_path(str(server_progress))['strip_owner_bullet_fields']
    secret = 'FixtureCommandValue541'
    for tagged in (True, False):
      for commentary in (False, True):
        for parsed in (None, [], [{'type': 'unknown'}]):
          with self.subTest(tagged=tagged, commentary=commentary, parsed=parsed):
            self.setUp()
            codex = CodexSession(Path.cwd(), self.s.consume, work_steps=lambda: self.s.steps)
            codex.thought = None
            if commentary:
              codex.item(True, {'id': 'message', 'type': 'agentMessage', 'phase': 'commentary',
                                'text': 'Check the fixture files'})
            item = {'id': 'search', 'type': 'commandExecution',
                    'command': f"rg 'the password is now {secret}' docs"}
            if parsed is not None:
              item['commandActions'] = parsed
            codex.item(False, item)
            first = self.s.steps.packet(tagged=tagged)
            self.assertEqual(project_for_member(first['bullets']),
                             [{'state': 'active', 'text': 'Ran a command'}])
            self.assertNotIn(secret, str(first))
            codex.item(True, item)
            codex.item(False, {'id': 'later', 'type': 'commandExecution', 'command': f'rg {secret} docs'})
            later = self.s.steps.packet(tagged=tagged)
            self.assertNotIn(secret, str(later))
            self.assertTrue(all('summary' not in row and 'full_text' not in row for row in later['bullets']))

  def test_full_text_preserves_home_prefix_and_separator_spelling(self):
    pairs = (
      ('/fixture/profile', '/fixture/profile', '/fixture/profile-old'),
      (r'X:\Fixture\Example Profile', 'x:/fixture/example profile', 'x:/fixture/example profile-old'),
    )
    for home, command_home, sibling in pairs:
      with self.subTest(home=home):
        self.setUp()
        command = f'echo "{command_home}/notes"\necho "{sibling}/notes"'
        update(self.s, 'execute', rawInput={'command': command})
        with patch.object(Path, 'home', return_value=home):
          row = self.rows()[0]
        self.assertEqual(row['full_text'], command)
        self.assertIn(command_home, row['text'])
        self.setUp()
        update(self.s, 'execute', rawInput={'command': f'echo "{command_home}/notes"'})
        with patch.object(Path, 'home', return_value=home):
          self.assertNotIn('full_text', self.rows()[0])

  def test_inline_script_summaries_use_only_language_counts_and_http_methods(self):
    secret = 'CurlHeaderSecret171'
    host = 'private.service.invalid'
    cases = (
      ("python3 -c 'print(42)\nprint(43)'", 'Ran an inline Python script (2 lines)'),
      ("python3 - <<'PY'\nprint(42)\n\nPY", 'Ran an inline Python script (2 lines)'),
      ("node -e 'console.log(42)'", 'Ran an inline JavaScript script (1 line)'),
      (['pwsh', '-Command', 'Write-Output "one"\nWrite-Output "two"'], 'Ran an inline PowerShell script (2 lines)'),
      (f"curl -H 'Authorization: Bearer {secret}' -d '{{\"key\":\"{secret}\"}}' https://{host}/api",
       'Sent an HTTP POST'),
      (f'curl --request={secret} https://{host}/api', 'Sent an HTTP request'),
      (f'curl -sI https://{host}/api', 'Sent an HTTP HEAD'),
      (f'curl -sX POST https://{host}/api', 'Sent an HTTP POST'),
      (f'curl -sXPATCH https://{host}/api', 'Sent an HTTP PATCH'),
      (f'curl -sH "-XDELETE" -d \'{{}}\' https://{host}/api', 'Sent an HTTP POST'),
    )
    for command, expected in cases:
      with self.subTest(expected=expected):
        self.setUp()
        update(self.s, 'execute', rawInput={'command': command})
        self.assertEqual(self.rows()[0].get('summary'), expected)

  def test_multiline_powershell_summary_does_not_classify_script_body(self):
    body = 'rg FixtureSearchWord docs\nWrite-Output complete'
    for command in (['pwsh', '-Command', body],
                    f'powershell.exe -NoProfile -Command "{body}"',
                    ['bash', '-lc', shlex.join(['pwsh', '-c', body])]):
      with self.subTest(command=command):
        self.setUp()
        update(self.s, 'execute', rawInput={'command': command})
        for tagged in (True, False):
          row = self.s.steps.packet(tagged=tagged)['bullets'][0]
          self.assertEqual(row['summary'], 'Ran an inline PowerShell script (2 lines)')
          self.assertIn(body, row['full_text'])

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

  def test_capability_loss_discards_queued_or_rejected_shared_progress(self):
    worker = Session.__new__(Session)
    worker.progress_lock = threading.Lock()
    worker.close_after_working = {}
    worker.client = Mock()
    worker.summary = self.s
    worker._guest_read_redaction = True
    update(self.s, 'execute', rawInput={'command': 'echo fixture.lan'})
    rows = self.rows()
    self.assertIn('fixture.lan', str(rows))
    with patch('legatuslib.session.threading.Thread') as thread:
      worker.report_working(55, 'Working', rows)
      worker._guest_read_redaction = False
      self.s.restrict_operations()
      thread.call_args.kwargs['target']()
    worker.client.progress.assert_not_called()
    self.assertFalse(worker.working_in_flight(55))

    worker.summary = Summary(audience='private', tagged=True, operational=True)
    worker._guest_read_redaction = True
    def reject(*args, **kwargs):
      worker._guest_read_redaction = False
      worker.summary.restrict_operations()
      raise LyraError(422, 'bad_progress')
    worker.client.progress.side_effect = reject
    worker.publish_progress(56, 'Working', rows, owner_progress={'bullets': rows})
    self.assertEqual(worker.client.progress.call_count, 1)

  def test_host_applies_midturn_downgrade_to_live_reducer(self):
    async def run():
      update(self.s, 'execute', rawInput={'command':'git status --short'})
      worker = Session.__new__(Session)
      worker.loop = asyncio.get_running_loop()
      worker.progress_lock = threading.Lock()
      worker.close_after_working = {}
      worker.active_mid = 55
      worker.summary = self.s
      worker._guest_read_redaction = True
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
    #    inline scripts get a language and line count when there is no native intent.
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
    self.assertEqual(by_text['python3 -c "print(42)"']['summary'], 'Ran an inline Python script (1 line)')
    self.assertEqual(by_text['SummaryMode — /code/static'].get('summary'), 'Search SummaryMode in static')

    # 3. Distinct intents do NOT merge in append_bullet, while identical intents still collapse with x2;
    #    secrets inside intent/toolSummary are redacted immediately and retroactively; >240 chars clips with '…'.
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
      'toolSummary': 'Check https://user:IntentUrlPW@api.example/v1 ' + self.s.text.header_tag + ' ' + 'w' * 240,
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
    self.assertLessEqual(len(rows2[4]['summary']), 240)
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

  def test_collab_and_other_guardrail_metadata_stays_private_and_out_of_wire(self):
    secrets = (
      'CollabSecretPrompt901',
      'SecretMessage902',
      'SecretArg903',
      'SecretAgentOutput904',
      'McpSecret905',
      'DynSecret906',
      'ImgPromptSecret907',
      'SecretImageFile908',
    )
    for audience in ('private', 'coarse', 'guest'):
      with self.subTest(audience=audience):
        summary = Summary(workspace=Path.cwd(), audience=audience, guest=(audience == 'guest'), tagged=True, operational=True)
        guardrail = TurnGuardrail(enabled=True)
        emitted = []

        def dispatch(event):
          emitted.append(event)
          guardrail.on_event(event)
          summary.consume(event)

        codex = CodexSession(Path.cwd(), dispatch, work_steps=lambda: summary.steps)
        codex.thought = None
        dispatch({'kind': 'turn.started'})
        items = [
          {
            'id': 'c1', 'type': 'collabAgentToolCall', 'tool': 'spawnAgent',
            'prompt': secrets[0], 'message': secrets[1], 'input': {'k': secrets[2]},
            'arguments': {'secret': secrets[2]}, 'receiverThreadIds': ['thr-secret-1'],
            'agentsStates': {'thr-secret-1': {'status': 'completed', 'output': secrets[3]}},
          },
          {
            'id': 'm1', 'type': 'mcpToolCall', 'server': 'notion', 'tool': 'search',
            'arguments': {'token': secrets[4]},
          },
          {
            'id': 'd1', 'type': 'dynamicToolCall', 'tool': 'py',
            'arguments': {'payload': secrets[5]},
          },
          {
            'id': 'i1', 'type': 'imageGeneration',
            'prompt': secrets[6], 'savedPath': f'out/{secrets[7]}.png',
          },
        ]
        for item in items:
          codex.item(False, dict(item))
          codex.item(True, {**item, 'status': 'completed'})

        # Events carry only pre-hashed 16-hex _guardrail_key (and scalar _guardrail_tag on collab).
        flagged = [e for e in emitted if '_guardrail_key' in e]
        self.assertEqual([e['kind'] for e in flagged], ['tool.started', 'tool.intent', 'tool.finished'] * 4)
        keys = [e.get('_guardrail_key') for e in flagged]
        self.assertTrue(all(isinstance(k, str) and len(k) == 16 and set(k) <= set('0123456789abcdef') for k in keys))

        # Wire packets and Summary progress must never include guardrail keys/tags or secret payloads.
        wire_blobs = [str(summary.progress())]
        for tagged in (True, False):
          pkt = summary.steps.packet(tagged=tagged)
          wire_blobs.append(str(pkt))
          for row in pkt.get('bullets', []):
            self.assertNotIn('_guardrail_key', row)
            self.assertNotIn('_guardrail_tag', row)
        guardrail_state = '\n'.join([
          str(codex._item_guardrail_fields),
          str(guardrail._active_tools),
          str(guardrail._last_tool_sig),
          str(guardrail._seen_ok_sigs),
          str(guardrail.snapshot()),
        ])
        wire_combined = '\n'.join(wire_blobs)
        emitted_str = str(emitted)
        self.assertNotIn('_guardrail_key', wire_combined)
        self.assertNotIn('_guardrail_tag', wire_combined)
        self.assertNotIn('_guardrail_key', guardrail_state)
        self.assertNotIn('_guardrail_tag', guardrail_state)
        for secret in secrets[:7]:
          self.assertNotIn(secret, wire_combined)
          self.assertNotIn(secret, emitted_str)
        if audience != 'private':
          self.assertNotIn(secrets[7], wire_combined)
          self.assertNotIn(secrets[7], emitted_str)
        for secret in secrets:
          self.assertNotIn(secret, guardrail_state)
