"""Exercise Wave 1e through the ACP normalizer, turn reducer and actual publication boundary."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

from legatuslib.events import Summary, ThoughtHeadline, normalize
from legatuslib.session import Session, LyraError


class WorkStepTests(unittest.TestCase):
  def setUp(self):
    tmp = tempfile.TemporaryDirectory()
    self.addCleanup(tmp.cleanup)
    self.workspace = Path(tmp.name).resolve()
    self.clock = 0
    self.start()

  def start(self, *, tagged=True, guest=False):
    self.s = Summary(clock=lambda: self.clock, workspace=self.workspace, tagged=tagged, guest=guest)
    self.thought = ThoughtHeadline()

  def update(self, update_type, **fields):
    raw = dict(fields, sessionUpdate=update_type)
    for event in normalize(raw, self.workspace, steps=self.s.steps, thought=self.thought):
      self.s.consume(event)

  def packet(self):
    self.clock += 3
    return self.s.progress()

  def tool(self, ident, kind, **fields):
    self.update('tool_call', toolCallId=ident, kind=kind, **fields)

  def test_sources_and_header_priority(self):
    self.update('plan', entries=[{'status':'in_progress', 'content':'Verify the fixtures'}])
    self.tool('r', 'read', title='Inspect the fixture', locations=[{'path':'fixtures/source.md'}],
              rawInput={'toolSummary':'Compare expected labels'})
    self.tool('e', 'edit', title='Fix the layout')
    self.tool('s', 'search')
    self.tool('x', 'execute', title='MUST STAY LOCAL', rawInput={'command':'/usr/bin/Grep pattern'})
    p = self.packet()
    self.assertEqual([(b['tag'],b['text']) for b in p['bullets']], [
      ('plan','Verify the fixtures'), ('read','Compare expected labels'), ('edit','Fix the layout'),
      ('search','Searched the web'), ('Grep','Verify the fixtures')])
    self.assertEqual(p['summary'], 'Searching the web')
    for ident in ('r', 'e', 's', 'x'):
      self.update('tool_call_update', toolCallId=ident, status='completed')
    self.update('notice', title='Checking dependencies')
    self.assertEqual(self.packet()['summary'], 'Checking dependencies')
    self.update('agent_thought_chunk', messageId='a', content={'type':'text','text':'**Review the map**\nPRIVATE BODY'})
    self.assertEqual(self.packet()['summary'], 'Review the map')
    self.update('notice', title='Check the diagrams')
    self.assertIsNone(self.packet())  # An accepted thought still has priority.
    self.update('agent_thought_chunk', messageId='b', content={'type':'text','text':'not a headline'})
    self.assertEqual(self.packet()['summary'], 'Check the diagrams')
    self.update('notice', title='$PRIVATE')
    self.update('plan', entries=[])
    self.tool('r2','read',locations=[{'path':str(self.workspace/'note.md')}])
    self.tool('x2','execute',rawInput={'command':'git status'}, title='git status')
    self.tool('r3','read')
    p = self.packet()
    self.assertEqual(p['summary'], 'Ran git status')
    self.assertEqual([b['text'] for b in p['bullets'][-3:]], ['note.md','Ran git status','Read a file'])

  def test_grok_execute_motivation(self):
    for extra, expected in [
        ({}, 'Compare staging metrics'),
        ({'toolSummary': 'Inspect the baseline'}, 'Inspect the baseline'),
        ({'toolSummary': 'Review --token'}, 'Ran python3'),
        ({'description': 'Review --token'}, 'Ran python3')]:
      with self.subTest(extra=extra):
        self.start()
        self.update('tool_call', toolCallId='x', title='Private command line',
                    _meta={'x.ai/tool': {'kind': 'execute', 'name': 'run_terminal_command'}},
                    rawInput={'command': 'python3', 'description': 'Compare staging metrics', **extra})
        p = self.packet()
        self.assertEqual(p['bullets'], [{'tag': 'python3', 'text': expected, 'state': 'active'}])
        self.assertEqual(p['summary'], expected)

  def test_grok_description_uses_the_same_privacy_filter_as_tool_summary(self):
    for private in ('PrivateToken', 'https://example.test/private', 'node.example.test', '/outside/private.py'):
      with self.subTest(private=private):
        visible = []
        for source in ('toolSummary', 'description'):
          self.start()
          self.tool('x', 'execute', rawInput={'command': 'python3 --token=PrivateToken',
                                              source: 'Check staging metrics ' + private})
          p = self.packet()
          self.assertNotIn(private, str(p))
          visible.append((p['summary'], p['bullets']))
        self.assertEqual(visible[0], visible[1])

  def test_file_titles_display_targets_or_prose(self):
    cases = [
      ('read', 'read_file', 'read_file', 'target_file', 'src/guide.md'),
      ('edit', 'search_replace', 'search_replace', 'file_path', 'src/chapter.md'),
      ('read', None, 'read_file', 'path', 'src/guide.md'),
      ('edit', 'File Inspector', 'File Inspector', 'path', 'src/chapter.md'),
      ('read', None, 'Review read_file results', 'path', 'Review read_file results'),
    ]
    for kind, name, title, key, expected in cases:
      with self.subTest(kind=kind, name=name, title=title):
        self.start()
        path = 'src/guide.md' if kind == 'read' else 'src/chapter.md'
        provider = {'kind': kind} if name is None else {'_meta': {'x.ai/tool': {'kind': kind, 'name': name}}}
        self.update('tool_call', toolCallId='f', title=title, rawInput={key: str(self.workspace / path)}, **provider)
        p = self.packet()
        self.assertEqual(p['bullets'], [{'tag': kind, 'text': expected, 'state': 'active'}])
        self.assertEqual(p['summary'], expected)

  def test_title_only_update_recognizes_the_original_provider_name(self):
    for name in ('read_file_v2', 'File Inspector'):
      with self.subTest(name=name):
        self.start()
        self.update('tool_call', toolCallId='r', title=name, rawInput={'path': 'docs/guide.md'},
                    _meta={'x.ai/tool': {'kind': 'read', 'name': name}})
        first = self.packet()
        self.assertEqual(first['summary'], 'docs/guide.md')
        self.assertEqual(first['bullets'], [{'tag': 'read', 'state': 'active', 'text': 'docs/guide.md'}])
        self.update('tool_call_update', toolCallId='r', title=name)
        self.assertEqual(self.s.steps.packet(), first)
        self.tool('another', 'read', title=name, rawInput={'path': 'another.md'})
        self.assertEqual(self.packet()['summary'], name)  # Name suppression is local to the call.

  def test_file_targets_first_supplied_on_update(self):
    for kind, name, fields, path in [
        ('read', 'read_file', {'locations': [{'path': 'docs/guide.md'}]}, 'docs/guide.md'),
        ('edit', 'search_replace', {'rawInput': {'file_path': 'src/config.py'}}, 'src/config.py')]:
      for guest in (False, True):
        with self.subTest(kind=kind, guest=guest):
          self.start(guest=guest)
          self.update('tool_call', toolCallId='f', title=name, _meta={'x.ai/tool': {'name': name, 'kind': kind}})
          first = self.packet()
          self.update('tool_call_update', toolCallId='f', **fields)
          packet = self.s.steps.packet()
          if guest:
            self.assertEqual(packet, first)
          else:
            self.assertEqual(self.packet()['summary'], path)
            self.assertEqual(packet['bullets'], [{'tag': kind, 'text': path, 'state': 'active'}])

  def test_late_target_uses_the_initial_target_privacy_checks(self):
    self.tool('cmd', 'execute', rawInput={'command': 'git --token=MarkerCredentialValue'})
    self.tool('r', 'read')
    self.update('tool_call_update', toolCallId='r', locations=[{'path': 'docs/MarkerCredentialValue.md'}],
                rawInput={'path': 'other/file.md'})
    self.assertEqual(self.s.steps.find('r').target, 'docs/….md')
    self.assertEqual(self.s.tools['r'][1], 'Read docs/….md')
    self.assertNotIn('MarkerCredentialValue', str(self.packet()))
    self.update('tool_call_update', toolCallId='r', rawInput={'target_file': '../outside/private.md'})
    self.assertEqual(self.s.steps.find('r').target, '<outside workspace>')
    self.assertEqual(self.s.tools['r'][1], 'Read <outside workspace>')
    self.assertNotIn('private.md', str(self.packet()))

  def test_purpose_filter_and_late_argument_updates(self):
    self.s.text.header_tag = '0123456789abcdef' * 2
    self.tool('x','execute',rawInput={'argv':['grep','PrivateNeedle','--key=ValueSecret','ab cd']})
    self.tool('r','read', rawInput={'toolSummary':'Echo PrivateNeedle'}, title='Inspect fixture metadata')
    self.assertEqual(self.packet()['bullets'][-1]['text'], 'Echo PrivateNeedle')
    self.assertNotIn('ValueSecret', str(self.s.steps.packet()))
    rejected = ['a'*81, '../private/x', '/unrecognized-root/name', r'C:\private\x', 'Review --token', ': shell',
                self.s.text.header_tag, 'file:///etc/passwd', 'https://example.test/key', 'bad\nlabel']
    rejected.extend('try ' + c + ' data' for c in '|;&$<>`')
    for label in rejected:
      with self.subTest(label=label):
        self.tool('r','read', title=label, locations=[{'path':'src/file.py'}])
        self.clock += 3
        self.assertEqual(self.s.steps.packet()['bullets'][-1], {'tag':'read','text':'src/file.py','state':'active'})
    self.tool('r','read', title='Print ValueSecret', locations=[{'path':'src/file.py'}])
    self.clock += 3
    redacted = self.s.steps.packet()
    self.assertEqual(redacted['bullets'][-1]['text'], 'src/file.py')
    self.assertEqual(redacted['summary'], 'src/file.py')
    self.assertNotIn('…', str(redacted))
    self.assertNotIn('ValueSecret', str(redacted))
    for label in ('echo PrivateNeedle', 'Read ab cd', 'grep PrivateNeedle', 'Check pool quota status'):
      with self.subTest(shared=label):
        self.tool('r','read', title=label, locations=[{'path':'src/file.py'}])
        self.clock += 3
        self.assertEqual(self.s.steps.packet()['bullets'][-1]['text'], label)
    self.tool('r','read',title='Raw input phrase',rawInput='Raw input phrase')
    self.assertEqual(self.packet()['bullets'][-1]['text'], 'Raw input phrase')
    self.tool('z','execute', rawInput={'argv':['a'*33,'x']})
    self.assertNotIn('tag', self.packet()['bullets'][-1])

  def test_execute_requires_its_own_comparable_command(self):
    for missing in ({}, {'command': ''}, {'command': '   '}, {'argv': []}, {'argv': ['']}):
      with self.subTest(missing=missing):
        self.start()
        self.tool('first', 'execute', rawInput={'toolSummary': 'Inspect expected headings', **missing})
        p = self.packet()
        coarse = {'text': 'Ran a command', 'state': 'active'}
        self.assertEqual((p['summary'], p['bullets']), ('Working', [coarse]))
        self.tool('second', 'execute', rawInput={'argv': ['grep', 'FirstToken']})
        p = self.packet()
        self.assertEqual(p['bullets'][0], coarse)
        self.assertEqual(p['summary'], 'Ran grep')
        self.assertNotIn('FirstToken', str(p))
        self.update('tool_call_update', toolCallId='first', rawInput={'argv': ['grep', 'SecondToken']})
        p = self.packet()
        self.assertEqual(p['bullets'][0], {'tag': 'grep', 'text': 'Inspect expected headings', 'state': 'active'})
        self.assertEqual(p['summary'], 'Ran grep')
        self.assertNotIn('SecondToken', str(p))

  def test_unfinished_steps_survive_display_eviction(self):
    for status in ('completed', 'failed'):
      with self.subTest(status=status):
        self.start()
        self.tool('r', 'read', title='Read the guide')
        self.packet()
        for i in range(12):
          self.tool(str(i), 'search', status='completed')
        self.assertEqual(self.packet()['bullets'], [
          {'tag': 'read', 'text': 'Read the guide', 'state': 'active'},
          {'tag': 'search', 'text': 'Searched the web ×12', 'state': 'done'}])
        self.update('tool_call_update', toolCallId='r', status=status)
        p = self.packet()
        self.assertIsNotNone(p, 'Completing the visible read must publish its new state')
        label = 'Read the guide' if status == 'completed' else 'Read the guide (failed)'
        self.assertEqual(p['bullets'][0], {'tag': 'read', 'text': label, 'state': 'done'})

  def test_unclassified_call_waits_for_its_source(self):
    self.update('tool_call', toolCallId='x', title='grep HiddenToken',
                rawInput={'toolSummary': 'Review HiddenToken'})
    p = self.packet()
    self.assertEqual((p['summary'], p['bullets']), ('Working', [{'text': 'Used a tool', 'state': 'active'}]))
    self.update('tool_call_update', toolCallId='x', kind='execute', rawInput='unstructured input')
    p = self.packet()
    self.assertEqual((p['summary'], p['bullets']), ('Working', [{'text': 'Ran a command', 'state': 'active'}]))
    self.update('tool_call_update', toolCallId='x', rawInput={'argv': ['grep', 'HiddenToken']}, status='completed')
    p = self.packet()
    self.assertEqual((p['summary'], p['bullets']), ('Working', [{'tag':'grep','text':'Review HiddenToken','state':'done'}]))

  def test_shared_header_waits_for_each_unresolved_command(self):
    self.tool('a', 'execute')
    self.tool('b', 'execute')
    self.update('agent_thought_chunk', messageId='t', content={'type':'text','text':'**Check headings**\n'})
    self.assertEqual(self.packet()['summary'], 'Working')
    self.update('tool_call_update', toolCallId='b', rawInput={'argv':['cat', 'second.md']})
    self.assertEqual(self.s.steps.packet()['summary'], 'Working')
    self.update('tool_call_update', toolCallId='a', rawInput={'argv':['cat', 'first.md']})
    settled = self.s.steps.packet()
    self.assertEqual(settled['summary'], 'Working')
    self.assertNotIn('Check headings', str(settled))
    self.assertNotIn('first.md', str(settled))
    self.assertNotIn('second.md', str(settled))
    self.update('agent_thought_chunk', messageId='u', content={'type':'text','text':'**After both commands**\n'})
    self.assertEqual(self.packet()['summary'], 'After both commands')

  def test_collapsed_active_calls_finish_individually_in_start_order(self):
    for i in range(32):
      self.tool(str(i), 'search')
    self.assertEqual(self.packet()['bullets'], [{'tag':'search','text':'Searched the web ×32','state':'active'}])
    self.update('tool_call_update', toolCallId='1', status='failed')
    self.assertEqual(self.packet()['bullets'], [
      {'tag':'search','text':'Searched the web','state':'active'},
      {'tag':'search','text':'Searched the web (failed)','state':'done'},
      {'tag':'search','text':'Searched the web ×30','state':'active'}])
    for i in reversed(range(32)):
      if i != 1:
        self.update('tool_call_update', toolCallId=str(i), status='completed')
    self.assertEqual(self.packet()['bullets'], [
      {'tag':'search','text':'Searched the web','state':'done'},
      {'tag':'search','text':'Searched the web (failed)','state':'done'},
      {'tag':'search','text':'Searched the web ×30','state':'done'}])

  def test_guest_packets_and_legacy_server(self):
    for flagged in (True,False):
      self.start(guest=True, tagged=flagged)
      self.update('notice',title='Private headline')
      self.update('plan',entries=[{'status':'in_progress','content':'Private plan'}])
      self.tool('x','execute',rawInput={'command':'PrivateTool --private','toolSummary':'Private intent'})
      self.tool('r','read',locations=[{'path':'PrivateNote.md'}])
      self.update('tool_call', toolCallId='g', title='search_replace',
                  _meta={'x.ai/tool': {'kind': 'edit', 'name': 'search_replace'}},
                  rawInput={'file_path': 'PrivateChapter.md', 'description': 'Revise Private chapter'})
      self.update('tool_call', toolCallId='cmd', title='run_terminal_command',
                  _meta={'x.ai/tool': {'kind': 'execute', 'name': 'run_terminal_command'}},
                  rawInput={'command': 'python3 check.py', 'description': 'Check Private metrics'})
      self.update('agent_message_chunk',content={'type':'text','text':'Private answer text '})
      p = self.packet()
      self.assertEqual(p['summary'], 'Working')
      self.assertEqual([b['text'] for b in p['bullets']],
                       ['Plan','Ran a command','Read a file','Edited a file','Ran a command'])
      self.assertNotIn('Private', str(p))
      self.assertTrue(all('tag' not in b for b in p['bullets']))
      self.s.consume({'kind': 'approval.decided', 'id': 'x', 'denied': True,
                      'tool': 'execute', 'policy': 'read_only'})
      self.assertEqual(self.packet()['bullets'][1], {'state': 'done', 'text': 'Permission denied'})
    self.start(tagged=False)
    self.tool('x','execute',rawInput={'command':'grep secret','toolSummary':'Find the heading'})
    self.assertEqual(self.packet()['bullets'], [{'state':'active','text':'Ran `grep`'}])

  def test_consecutive_runs_and_outside_targets(self):
    for i in range(20):
      self.tool(str(i),'read',status='completed',locations=[{'path':'../private/notes'}])
    self.tool('sep','search',status='completed')
    self.tool('after','read')
    self.tool('after2','read',status='completed')
    p = self.packet()
    self.assertEqual([b['text'] for b in p['bullets']], ['Read a file ×20','Searched the web','Read a file','Read a file'])
    self.assertEqual(p['summary'], 'Working')
    self.assertNotIn('outside workspace',str(p))
    self.start()
    for path in ('notes.md', '../private/notes.md'):
      self.tool(path, 'edit', status='completed', locations=[{'path': path}])
    self.assertEqual(self.packet()['bullets'], [{'tag': 'edit', 'state': 'done', 'text': 'notes.md ×2'}])

  def test_adjacent_denied_and_completed_edits_stay_separate(self):
    for guest in (False, True):
      for denied_first in (False, True):
        for denied_outside in (True, False):
          with self.subTest(guest=guest, denied_first=denied_first, denied_outside=denied_outside):
            self.start(guest=guest)
            expected = []
            for denied in (denied_first, not denied_first):
              outside = denied == denied_outside
              path = '../private/notes.md' if outside else 'notes.md'
              ident = 'denied' if denied else 'completed'
              self.tool(ident, 'edit', locations=[{'path': path}])
              if denied:
                self.s.consume({'kind': 'approval.decided', 'id': ident, 'tool': 'edit',
                                'denied': True, 'policy': 'read_only'})
                text = 'Permission denied' if guest else 'Permission denied (read-only)'
              else:
                self.update('tool_call_update', toolCallId=ident, status='completed')
                text = 'Edited a file' if guest or outside else 'notes.md'
              row = {'state': 'done', 'text': text}
              if not guest and text != 'Edited a file':
                row['tag'] = 'edit'
              expected.append(row)
            self.assertEqual(self.packet()['bullets'], expected)

  def test_completed_edit_with_denial_text_is_not_a_denial(self):
    label = 'Permission denied (read-only)'
    self.tool('completed', 'edit', status='completed', title=label)
    self.s.consume({'kind': 'approval.decided', 'id': 'denied', 'tool': 'edit',
                    'denied': True, 'policy': 'read_only'})
    row = {'tag': 'edit', 'state': 'done', 'text': label}
    self.assertEqual(self.packet()['bullets'], [row, row])

  def test_distinct_reads_collapse_by_audience_before_the_display_limit(self):
    paths = [f'chapters/chapter-{i:02}.md' for i in range(32)]
    for guest in (True, False):
      for interleaved in (False, True):
        with self.subTest(guest=guest, interleaved=interleaved):
          self.start(guest=guest)
          for i, path in enumerate(paths):
            self.tool(str(i), 'read', status='in_progress' if interleaved else 'completed',
                      locations=[{'path':path}])
          if interleaved:
            for i in [*range(0, 32, 2), *range(1, 32, 2)]:
              self.update('tool_call_update', toolCallId=str(i), status='completed')
          p = self.packet()
          if guest:
            self.assertEqual(p, {'phase':'working', 'summary':'Working',
                                 'bullets':[{'text':'Read a file ×32','state':'done'}]})
          else:
            self.assertEqual(p['bullets'], [{'tag':'read','text':path,'state':'done'} for path in paths[-12:]])
            self.assertEqual(p['summary'], 'Working')

  def test_unchecked_call_hides_shared_text_only_while_it_is_active(self):
    self.update('plan', entries=[{'content':'Earlier plan', 'status':'in_progress'}])
    self.tool('r', 'read', rawInput={'toolSummary':'Read the notes'})
    self.assertEqual(self.packet()['summary'], 'Read the notes')
    self.tool('x', 'execute', rawInput={'command':'grep "unterminated'})
    self.update('notice', title='Do not reuse this window')
    self.update('agent_thought_chunk', messageId='t', content={'type':'text','text':'**Hidden during the call**\n'})
    p = self.packet()
    self.assertEqual(p['summary'], 'Read the notes')
    self.assertNotIn('Do not reuse', str(p))
    self.assertNotIn('Hidden during', str(p))
    self.assertNotIn('unterminated', str(p))
    self.assertEqual(p['bullets'][-1], {'text':'Ran a command','state':'active'})
    self.update('tool_call_update', toolCallId='r', status='completed')
    self.update('tool_call_update', toolCallId='x', status='completed')
    self.update('notice', title='After the call')
    p = self.packet()
    self.assertEqual(p['summary'], 'After the call')
    self.assertNotIn('Do not reuse', str(p))
    self.assertNotIn('Hidden during', str(p))
    self.assertIn('Read the notes', str(p))
    self.s.consume({'kind':'turn.started'})
    self.update('notice', title='A fresh turn')
    self.assertEqual(self.packet()['summary'], 'A fresh turn')

  def test_owner_rechecks_collapsed_rows_after_new_command_evidence(self):
    paths = [f'chapter-{i:02}.md' for i in range(32)]
    for i, path in enumerate(paths):
      self.tool(str(i), 'read', status='completed', title='Review chapters', locations=[{'path':path}])
    self.assertEqual(self.packet()['bullets'], [{'tag':'read','text':'Review chapters ×32','state':'done'}])
    self.tool('next', 'execute', status='completed',
              rawInput={'command':'grep chapters --token=SuperSecretValue'})
    p = self.packet()
    self.assertEqual(p['bullets'][0], {'tag':'read','text':'Review chapters ×32','state':'done'})
    self.assertNotIn('SuperSecretValue', str(p))
    self.assertNotIn('Review chapters', p['summary'])

  def test_acceptance_redacts_private_values_on_every_packet_and_replay(self):
    secret = 'SuperSecretValue'
    token = 'abcd' * 8
    self.update('plan', entries=[{'content': f'Check pool quota status {secret}', 'status': 'in_progress'}])
    self.tool('x', 'execute', rawInput={
        'command': f'grep pool --token={secret} AWS_SECRET_ACCESS_KEY=EnvSecretValue {token}',
        'toolSummary': f'Check pool quota status {secret} EnvSecretValue'})
    first = self.packet()
    self.tool('r', 'read', rawInput={'toolSummary': 'Quota status for the pool'},
              locations=[{'path': 'notes.md'}])
    second = self.packet()
    self.update('tool_call_update', toolCallId='x', status='completed')
    self.update('tool_call_update', toolCallId='r', status='completed')
    final = self.packet()
    replay = self.s.steps.packet()
    for packet in (first, second, final, replay):
      rendered = str(packet)
      self.assertIn('pool', rendered)
      self.assertIn('quota', rendered)
      self.assertIn('status', rendered)
      self.assertNotIn(secret, rendered)
      self.assertNotIn('EnvSecretValue', rendered)
      self.assertNotIn(token, rendered)
      self.assertNotIn('grep pool', rendered)

  def test_acceptance_malformed_call_leaves_the_checked_call_readable(self):
    self.tool('good', 'execute', rawInput={'command': 'git status', 'toolSummary': 'Show the worktree'})
    self.tool('bad', 'execute', rawInput={'command': 'curl --token=SuperSecretValue "unterminated'})
    self.update('notice', title='SuperSecretValue in a notice')
    mid = self.packet()
    self.assertEqual(mid['summary'], 'Show the worktree')
    self.assertIn('Show the worktree', [b['text'] for b in mid['bullets']])
    self.assertEqual(mid['bullets'][-1], {'text': 'Ran a command', 'state': 'active'})
    self.assertNotIn('SuperSecretValue', str(mid))
    self.assertNotIn('unterminated', str(mid))
    self.update('tool_call_update', toolCallId='good', status='completed')
    self.update('tool_call_update', toolCallId='bad', status='completed')
    self.update('notice', title='Visible after both calls')
    done = self.packet()
    replay = self.s.steps.packet()
    for packet in (done, replay):
      self.assertEqual(packet['summary'], 'Visible after both calls')
      self.assertIn('Show the worktree', [b['text'] for b in packet['bullets']])
      self.assertNotIn('SuperSecretValue', str(packet))
      self.assertNotIn('unterminated', str(packet))
      self.assertNotIn('in a notice', str(packet))

  def test_unlisted_subcommand_keeps_the_program(self):
    self.tool('x', 'execute', rawInput={'command': 'git checkout'})
    checkout = self.packet()
    self.assertEqual(checkout['summary'], 'Ran git')
    self.assertEqual(checkout['bullets'][-1], {'tag': 'git', 'text': 'Ran git', 'state': 'active'})
    self.assertNotIn('checkout', str(checkout))
    self.tool('w', 'execute', rawInput={'command': 'wget https://example.test/file'})
    generic = self.packet()
    self.assertEqual(generic['bullets'][-1], {'tag': 'wget', 'text': 'Ran a command', 'state': 'active'})
    self.assertNotIn('example.test', str(generic))
    self.assertNotIn('https', str(generic))
    self.start(guest=True)
    self.tool('w', 'execute', rawInput={'command': 'wget https://example.test/file'})
    guest = self.packet()
    self.assertEqual(guest['bullets'][-1], {'text': 'Ran a command', 'state': 'active'})
    self.assertNotIn('wget', str(guest))
    self.assertNotIn('example.test', str(guest))

  def test_acceptance_command_label_depends_on_audience(self):
    for guest, text, tagged in ((False, 'Ran git status', True), (True, 'Ran a command', False)):
      with self.subTest(guest=guest):
        self.start(guest=guest)
        self.tool('x', 'execute', rawInput={'command': 'git status'})
        mid = self.packet()
        self.update('tool_call_update', toolCallId='x', status='completed')
        final = self.packet()
        replay = self.s.steps.packet()
        for packet in (mid, final, replay):
          self.assertEqual(packet['bullets'][-1]['text'], text)
          self.assertNotIn('git status', packet['bullets'][-1]['text'][4:] if guest else '')
          if guest:
            self.assertNotIn('tag', packet['bullets'][-1])
          else:
            self.assertEqual(packet['bullets'][-1]['tag'], 'git')
        self.assertEqual(tagged, not guest)

  def test_redaction_with_no_remainder_uses_the_generic_label(self):
    self.tool('x', 'execute', rawInput={'command': 'git status --token=SuperSecretValue',
                                       'toolSummary': 'SuperSecretValue'})
    self.tool('r', 'read', title='https://example.test/secret', locations=[{'path': 'notes.md'}])
    self.update('agent_thought_chunk', messageId='t', content={'type': 'text', 'text': '**SuperSecretValue**\n'})
    p = self.packet()
    self.assertEqual(p['bullets'][0]['text'], 'Ran git status')
    self.assertEqual(p['bullets'][0]['tag'], 'git')
    self.assertEqual(p['bullets'][1]['text'], 'notes.md')
    self.assertEqual(p['summary'], 'notes.md')
    self.assertNotIn('SuperSecretValue', str(p))
    self.assertNotIn('example.test', str(p))
    self.assertNotIn('…', str(p))
    self.update('tool_call_update', toolCallId='x', status='completed')
    self.update('tool_call_update', toolCallId='r', status='completed')
    replay = self.s.steps.packet()
    self.assertNotIn('SuperSecretValue', str(replay))
    self.assertNotIn('…', str(replay))

  def test_finished_step_does_not_remain_the_header(self):
    self.tool('r', 'read', title='First attachment', locations=[{'path': 'first.md'}])
    self.packet()
    self.update('tool_call_update', toolCallId='r', status='completed')
    for ident, title in (('a', 'Second step'), ('b', 'Third step'), ('c', 'Fourth step'),
                         ('d', 'Fifth step'), ('e', 'Sixth step')):
      self.tool(ident, 'search', title=title, status='completed')
    p = self.packet()
    self.assertNotEqual(p['summary'], 'First attachment')
    self.assertEqual(p['summary'], 'Working')
    self.tool('live', 'edit', title='Active layout')
    self.assertEqual(self.packet()['summary'], 'Active layout')
    self.update('tool_call_update', toolCallId='live', status='completed')
    self.update('agent_thought_chunk', messageId='t', content={'type': 'text', 'text': '**After the tools**\n'})
    self.assertEqual(self.packet()['summary'], 'After the tools')

  def test_only_sensitive_values_are_remembered(self):
    filt = self.s.steps.filter
    line = 'pytest -q ' + ' '.join(f'word{i}' for i in range(3000))
    self.assertTrue(filt.command({'command': line}))
    self.assertFalse(filt.opaque)
    self.assertEqual(filt.secrets, set())
    self.tool('x', 'execute', rawInput={'command': 'pytest -q', 'toolSummary': 'Review pytest results'})
    shown = self.packet()
    self.assertEqual(shown['summary'], 'Review pytest results')
    self.assertIn('Review pytest results', [b['text'] for b in shown['bullets']])
    self.assertNotIn('pytest -q', str(shown))
    self.tool('y', 'execute', rawInput={'command': 'grep pool --token=test'})
    kept = self.packet()
    self.assertIn('Review pytest results', str(kept))
    self.assertNotIn('--token', str(kept))
    self.start()
    overflow = self.s.steps.filter
    for i in range(2049):
      overflow._take_secret(f'Value{i:05d}A')
    overflow._seal()
    self.assertTrue(overflow.opaque)
    self.assertEqual(overflow.secrets, set())

  def test_reply_ignores_inferred_command_values_and_masks_confirmed_values(self):
    commit = 'abcdef0123' * 4
    purpose = self.s.steps.filter
    self.assertTrue(purpose.command({'command': f'git checkout --detach {commit}'}))
    self.assertEqual(purpose.redact(f'Pin {commit}'), 'Pin …')
    self.assertEqual(self.s.clean_reply(f'Pin {commit}'), f'Pin {commit}')
    self.assertTrue(purpose.command({'command': f'example --token={commit.upper()}'}))
    self.assertEqual(self.s.clean_reply(f'Pin {commit}'), 'Pin …')

  def test_progress_capacity_and_reply_credential_capacity_are_independent(self):
    purpose = self.s.steps.filter
    purpose.remember_secrets({f'Inferred{i:05d}' for i in range(2049)}, inferred=True)
    purpose._seal()
    self.assertTrue(purpose.opaque)
    self.assertFalse(purpose.reply_opaque)
    self.assertFalse(purpose.command({'command': 'example --token=FixtureExplicitValue417'}))
    self.assertEqual(self.s.clean_reply('Known value FixtureExplicitValue417.'), 'Known value ….')
    purpose.remember_secrets({f'Explicit{i:05d}' for i in range(2049)})
    purpose._seal()
    self.assertTrue(purpose.reply_opaque)
    self.assertFalse(purpose.reply_secrets)
    self.assertEqual(self.s.clean_reply('Known value FixtureExplicitValue417.'), '')

  def test_redaction_precedes_the_length_cap(self):
    secret = 'SuperSecretValue'
    self.tool('x', 'execute', rawInput={'command': f'echo --token={secret}'})
    title = ('Check pool quota status ' + secret + ' ') * 3
    self.assertGreater(len(title), 80)
    self.tool('r', 'read', title=title, locations=[{'path': 'notes.md'}])
    packet = self.packet()
    replay = self.s.steps.packet()
    for view in (packet, replay):
      self.assertIn('pool', str(view))
      self.assertNotIn(secret, str(view))
      self.assertNotIn('notes.md', [b['text'] for b in view['bullets']])

  def test_host_shaped_workspace_name_is_kept(self):
    (self.workspace / 'notes.api.example').write_text('ok')
    self.tool('r', 'read', title='Open notes.api.example today')
    self.assertEqual(self.packet()['bullets'][-1]['text'], 'Open notes.api.example today')
    self.tool('q', 'read', title='Open missing.api.example today', locations=[{'path': 'notes.md'}])
    hidden = self.packet()
    self.assertNotIn('missing.api.example', str(hidden))
    self.assertIn('notes.api.example', str(hidden))

  def test_program_labels_follow_the_show_flag_and_target_cap(self):
    script = self.workspace / 'test_legatus.py'
    script.write_text('print(1)\n')
    self.tool('x', 'execute', rawInput={'command': 'python3 test_legatus.py'})
    shown = self.packet()
    self.assertEqual(shown['summary'], 'Ran python3 test_legatus.py')
    self.assertEqual(shown['bullets'][-1], {'tag': 'python3', 'text': 'Ran python3 test_legatus.py', 'state': 'active'})
    self.tool('m', 'execute', rawInput={'command': 'python3 -m test_legatus.py'})
    module = self.packet()
    self.assertEqual(module['bullets'][-1], {'tag': 'python3', 'text': 'Ran python3', 'state': 'active'})
    self.assertNotIn('test_legatus.py', module['bullets'][-1]['text'])
    long_name = 'p' * 38 + '.py'
    (self.workspace / long_name).write_text('x')
    self.tool('z', 'execute', rawInput={'command': f'python3 {long_name}'})
    capped = self.packet()
    self.assertTrue(capped['bullets'][-1]['text'].startswith('Ran python3'))
    self.assertNotIn(long_name, str(capped))
    self.start()
    raw = {'sessionUpdate': 'tool_call', 'toolCallId': 'h', 'kind': 'execute',
           'rawInput': {'command': 'git status --secret'}}
    for event in normalize(raw, self.workspace, steps=self.s.steps, thought=self.thought,
                           show_program_names=False):
      self.s.consume(event)
    hidden = self.packet()
    replay = self.s.steps.packet()
    for view in (hidden, replay):
      self.assertEqual(view['summary'], 'Ran a command')
      self.assertEqual(view['bullets'], [{'text': 'Ran a command', 'state': 'active'}])
      self.assertNotIn('secret', str(view))
      self.assertNotIn('git', str(view))

  def test_partial_headline_is_dropped_and_a_bare_thought_is_thinking(self):
    self.update('agent_thought_chunk', messageId='t', content={'type': 'text', 'text': '**Check the'})
    self.tool('a', 'execute')
    self.update('agent_thought_chunk', messageId='t', content={'type': 'text', 'text': ' command**\n'})
    blocked = self.s.steps.packet()
    self.assertEqual(blocked['summary'], 'Working')
    self.assertNotIn('Check the', str(blocked))
    self.start()
    self.update('agent_thought_chunk', messageId='u', content={'type': 'text', 'text': 'plain body\n'})
    self.assertEqual(self.packet()['summary'], 'Thinking')

  def _open(self, flag):
    # None is a check-in that omits progress_bullet_tag. False is an explicit off.
    self.thought = ThoughtHeadline()
    if flag is None:
      self.s = Summary(clock=lambda: self.clock, workspace=self.workspace)
    else:
      self.s = Summary(clock=lambda: self.clock, workspace=self.workspace, tagged=flag)

  def test_legacy_progress_redacts_on_emission_for_every_tag_mode(self):
    credential = 'MarkerCredentialValue'
    mailbox = 'synthuser@synthhost'
    address = '2001:db8:85a3::8a2e:370:7334'
    (self.workspace / 'notes.api.example').write_text('ok')
    (self.workspace / 'dir.api.example').mkdir()
    link = self.workspace / 'link.api.example'
    link.symlink_to(self.workspace / 'notes.api.example')
    phrase = (f'Review Bearer {credential} {mailbox} {address} pytest results '
              f'notes.api.example dir.api.example link.api.example')
    for flag in (True, False, None):
      with self.subTest(flag=flag):
        self._open(flag)
        self.update('plan', entries=[{'status': 'in_progress', 'content': phrase}])
        self.update('agent_thought_chunk', messageId='h',
                    content={'type': 'text', 'text': f'**{phrase}**\n'})
        self.tool('x', 'execute', rawInput={'command': f'curl Authorization: Bearer {credential}',
                                            'toolSummary': 'Review pytest results'})
        shown = self.packet()
        replay = self.s.steps.packet()
        for view in (shown, replay):
          rendered = str(view)
          self.assertNotIn(credential, rendered)
          self.assertNotIn(mailbox, rendered)
          self.assertNotIn(address, rendered)
          self.assertNotIn('dir.api.example', rendered)
          self.assertNotIn('link.api.example', rendered)
          self.assertIn('notes.api.example', rendered)
          self.assertIn('pytest', rendered)
          self.assertIn('results', rendered)
          self.assertIn('Bearer', rendered)
        if flag is True:
          self.assertTrue(any('tag' in bullet for bullet in shown['bullets']))
        else:
          self.assertTrue(all('tag' not in bullet for bullet in shown['bullets']))
          self.assertIn('pytest', shown['summary'])

  def test_thought_spanning_an_unchecked_window_does_not_resume(self):
    credential = 'MarkerCredentialValue'
    for flag in (True, False, None):
      with self.subTest(flag=flag):
        self._open(flag)
        self.tool('good', 'execute', rawInput={'command': 'git status',
                                               'toolSummary': 'Show the worktree'})
        self.update('agent_thought_chunk', messageId='early',
                    content={'type': 'text', 'text': '**Review the '})
        self.tool('bad', 'execute')
        self.update('agent_thought_chunk', messageId='early',
                    content={'type': 'text', 'text': f'{credential} '})
        self.update('agent_thought_chunk', messageId='span',
                    content={'type': 'text', 'text': f'**Hide {credential}'})
        self.update('tool_call_update', toolCallId='bad', status='completed')
        self.update('agent_thought_chunk', messageId='early',
                    content={'type': 'text', 'text': 'map**\n'})
        self.update('agent_thought_chunk', messageId='span',
                    content={'type': 'text', 'text': ' phrase**\n'})
        resumed = self.packet()
        replay = self.s.steps.packet()
        for view in (resumed, replay):
          rendered = str(view)
          self.assertNotIn(credential, rendered)
          self.assertNotIn('Review the', rendered)
          self.assertNotIn('Hide', rendered)
          self.assertNotIn('phrase', rendered)
        self.assertIn('Show the worktree', [bullet['text'] for bullet in replay['bullets']])
        if flag is True:
          self.assertIn('Show the worktree', [bullet['text'] for bullet in resumed['bullets']])
        else:
          self.assertIn('Ran `git`', [bullet['text'] for bullet in resumed['bullets']])
          self.assertTrue(all('tag' not in bullet for bullet in resumed['bullets']))
        self.update('tool_call_update', toolCallId='good', status='completed')
        self.update('agent_thought_chunk', messageId='later',
                    content={'type': 'text', 'text': '**After the window**\n'})
        done = self.packet()
        replay = self.s.steps.packet()
        for view in (done, replay):
          self.assertEqual(view['summary'], 'After the window')
          self.assertNotIn(credential, str(view))
        self.assertIn('Show the worktree', [bullet['text'] for bullet in replay['bullets']])
        if flag is True:
          self.assertIn('Show the worktree', [bullet['text'] for bullet in done['bullets']])
        else:
          self.assertIn('Ran `git`', [bullet['text'] for bullet in done['bullets']])

  def test_full_cache_and_legacy_fields_redact_a_later_value(self):
    credential = 'MarkerCredentialValue'
    self.assertEqual(credential[:10], 'MarkerCred')
    lead = 'Review pytest results '
    pad = 'abcdefg ' * 6
    self.assertEqual(len(lead + pad), 70)
    mailboxes = ('synthuser@synthhost.', 'synthuser@synthhost,',
                 'synthuser@synthhost)', 'synthuser@synthhost:')
    long_text = lead + pad + credential + ' ending words ' + ' '.join(mailboxes)
    # Index 69 keeps MarkerCred inside both an 80-character clip and a 79-character one.
    head = 'structdir/' + ('abcdefg/' * 7) + 'ab/'
    self.assertEqual(len(head), 69)
    rel = head + credential + '.txt'
    self.assertEqual(rel[69:79], 'MarkerCred')
    commands = (
      f'curl -H "Authorization: Bearer {credential}"',
      f'curl Authorization:Bearer {credential}',
    )
    for flag in (True, False, None):
      for command in commands:
        with self.subTest(flag=flag, command=command):
          self._open(flag)
          (self.workspace / f'{credential}.txt').write_text('x')
          self.update('plan', entries=[{'status': 'in_progress', 'content': long_text}])
          self.tool('r', 'read', locations=[{'path': f'{credential}.txt'}])
          self.tool('s', 'execute', rawInput={'command': 'pytest -q', 'toolSummary': long_text})
          self.tool('t', 'edit', title=long_text)
          self.tool('p', 'read', locations=[{'path': rel}])
          if flag is not True:
            self.s.consume({'kind': 'message.delta',
                            'text': f'Note {mailboxes[0]} then {credential} remains'})
          early = self.packet()
          cached = self.s.steps.packet()
          self.assertIsNotNone(early)
          for view in (early, cached):
            rendered = str(view)
            self.assertNotIn('synthuser@synthhost', rendered)
            for box in mailboxes:
              self.assertNotIn(box, rendered)
            self.assertIn('MarkerCred', rendered)
            self.assertIn('structdir', rendered)
            self.assertIn('pytest', rendered)
          for ident in ('s', 't'):
            intent = self.s.steps.find(ident).intent
            self.assertIn(credential, intent)
            self.assertGreater(len(intent), 80)
          stored = self.s.steps.find('p').target
          self.assertIn(credential, stored)
          self.assertGreater(len(stored), 80)
          self.assertFalse(stored.endswith('…'))
          legacy = self.s.tools['p'][1]
          self.assertIn(credential, legacy)
          self.assertGreater(len(legacy), 80)
          self.tool('a', 'execute', rawInput={'command': command})
          mid = self.packet()
          # A second progress() call rebuilds the legacy card from the cache.
          self.s._sent = None
          self.s._dirty = True
          self.clock += 3
          replay = self.s.progress()
          tagged = self.s.steps.packet()
          self.assertIsNotNone(mid)
          self.assertIsNotNone(replay)
          for view in (mid, replay, tagged):
            rendered = str(view)
            self.assertNotIn(credential, rendered)
            self.assertNotIn('MarkerCred', rendered)
            self.assertNotIn('synthuser@synthhost', rendered)
            self.assertIn('pytest', rendered)
            self.assertIn('structdir', rendered)
          if flag is True:
            self.assertTrue(any('tag' in bullet for bullet in mid['bullets']))
          else:
            for view in (mid, replay):
              self.assertTrue(all('tag' not in bullet for bullet in view['bullets']))
              self.assertNotIn(credential, view.get('summary', ''))
          self.s.consume({'kind': 'message.final', 'text': f'Answer repeats {credential}.'})
          self.s.consume({'kind': 'turn.finished', 'stop_reason': 'end_turn', 'cancel_reason': None})
          self.assertTrue(self.s.reply.startswith('Answer repeats ….'))
          self.assertNotIn(credential, self.s.reply)

  def test_known_value_is_absent_from_target_caches_on_arrival(self):
    credential = 'MarkerCredentialValue'
    head = 'structdir/' + ('abcdefg/' * 10) + 'ab/'
    self.assertGreater(len(head), 80)
    rel = head + credential + '.txt'
    kept = head + '…' + '.txt'
    for flag in (True, False, None):
      with self.subTest(flag=flag):
        self._open(flag)
        self.tool('a', 'execute', rawInput={
            'command': f'curl -H "Authorization: Bearer {credential}"'})
        self.tool('p', 'read', locations=[{'path': rel}])
        self.tool('o', 'read', locations=[{'path': '../private'}])
        stored = self.s.steps.find('p').target
        legacy = self.s.tools['p'][1]
        self.assertEqual(stored, kept)
        self.assertEqual(legacy, 'Read ' + kept)
        for cached in (stored, legacy):
          self.assertNotIn(credential, cached)
          self.assertNotIn('MarkerCred', cached)
          self.assertIn(head, cached)
        self.assertGreater(len(stored), 80)
        self.assertEqual(self.s.steps.find('o').target, '<outside workspace>')
        self.assertEqual(self.s.tools['o'][1], 'Read <outside workspace>')

  def test_suppress_stops_at_the_same_id_bound_as_feed(self):
    thought = ThoughtHeadline()
    for i in range(256):
      thought.suppress({'messageId': f'id{i}'})
    self.assertFalse(thought.ambiguous)
    self.assertEqual(len(thought.seen), 256)
    thought.suppress({'messageId': 'overflow', 'content': {
        'type': 'text', 'text': '**Hidden overflow headline**\n'}})
    self.assertTrue(thought.ambiguous)
    self.assertNotIn('overflow', thought.seen)
    self.assertIsNone(thought.feed({'messageId': 'fresh', 'content': {
        'type': 'text', 'text': '**Visible headline**\n'}}))

  def test_422_retries_exactly_once_and_only_for_rejected_tags(self):
    session = Session.__new__(Session)
    session.summary = self.s
    session.client = Mock()
    err = LyraError(422, 'bad_progress')
    self.tool('c', 'execute', rawInput={'command':'grep', 'description':'Check links'}, status='completed')
    self.update('notice', title='Checking links')
    items = self.packet()['bullets']
    plain = [{'state':'done','text':'Check links'}]
    session.client.progress.side_effect = [err, {}]
    with self.assertLogs('legatuslib.session',level='WARNING'):
      session.publish_progress(7,'Checking links',items)
    self.assertEqual([c.args for c in session.client.progress.call_args_list],
                     [(7,'working','Checking links',items),(7,'working','Checking links',plain)])
    for exc, bullets, count in [(err,items,2),(err,plain,1),(LyraError(403,'not_member'),items,1)]:
      session.client.progress.reset_mock()
      session.client.progress.side_effect = exc
      with self.assertRaises(LyraError):
        session.publish_progress(7,'Checking',bullets)
      self.assertEqual(session.client.progress.call_count,count)

  def test_full_text_emission_truncation_packet_budget_and_audience_rules(self):
    from legatuslib.worksteps import MAX_BULLET_FULL_TEXT, MAX_PACKET_FULL_TEXT

    # 1. Rich mode: short single-line command (even repeated & failed) omits full_text and ellipsis.
    rich = Summary(audience='private', tagged=True)
    for ident in ('s1', 's2'):
      for ev in normalize({'sessionUpdate': 'tool_call', 'toolCallId': ident, 'kind': 'execute',
                           'rawInput': {'command': 'git status --short'}}, Path.cwd(), steps=rich.steps):
        rich.consume(ev)
      for ev in normalize({'sessionUpdate': 'tool_call_update', 'toolCallId': ident, 'status': 'failed'},
                          Path.cwd(), steps=rich.steps):
        rich.consume(ev)
    p = rich.steps.packet()
    self.assertEqual(p['bullets'][0]['text'], 'git status --short (failed) ×2')
    self.assertNotIn('…', p['bullets'][0]['text'])
    self.assertNotIn('full_text', p['bullets'][0])

    # 2. Rich mode: short multiline -> single-line text + newline-preserved full_text.
    rich = Summary(audience='private', tagged=True)
    for ev in normalize({'sessionUpdate': 'tool_call', 'toolCallId': 'ml', 'kind': 'execute',
                         'rawInput': {'command': 'echo line1\necho line2'}}, Path.cwd(), steps=rich.steps):
      rich.consume(ev)
    b_ml = rich.steps.packet()['bullets'][0]
    self.assertEqual(b_ml['text'], 'echo line1 echo line2')
    self.assertEqual(b_ml['full_text'], 'echo line1\necho line2')

    # 3. Distinct long commands with identical 200-char prefix stay separate and clip inline with '…'.
    rich = Summary(audience='private', tagged=True)
    prefix = 'python3 -c "' + 'a' * 205
    cmd1 = prefix + '11111"'
    cmd2 = prefix + '22222"'
    for ident, cmd in (('l1', cmd1), ('l2', cmd2)):
      for ev in normalize({'sessionUpdate': 'tool_call', 'toolCallId': ident, 'kind': 'execute',
                           'rawInput': {'command': cmd}}, Path.cwd(), steps=rich.steps):
        rich.consume(ev)
    long_rows = rich.steps.packet()['bullets']
    self.assertEqual(len(long_rows), 2)
    for r, full in zip(long_rows, (cmd1, cmd2)):
      self.assertLessEqual(len(r['text']), 200)
      self.assertTrue(r['text'].endswith('…'))
      self.assertEqual(r['full_text'], full)

    # 4. Commands > 2000 chars clip full_text at 2000 with trailing '…'; 8000-char packet total prioritizes active & newest done.
    rich = Summary(audience='private', tagged=True)
    very_long = 'echo ' + 'z' * 2500
    for ev in normalize({'sessionUpdate': 'tool_call', 'toolCallId': 'vl', 'kind': 'execute',
                         'rawInput': {'command': very_long}}, Path.cwd(), steps=rich.steps):
      rich.consume(ev)
    vl_row = rich.steps.packet()['bullets'][0]
    self.assertLessEqual(len(vl_row['full_text']), MAX_BULLET_FULL_TEXT)
    self.assertTrue(vl_row['full_text'].endswith('…'))

    rich = Summary(audience='private', tagged=True)
    for i in range(6):
      cmd = f'echo step{i}-' + 'm' * 1850
      status = 'in_progress' if i == 5 else 'completed'
      for ev in normalize({'sessionUpdate': 'tool_call', 'toolCallId': f'b{i}', 'kind': 'execute',
                           'status': status, 'rawInput': {'command': cmd}}, Path.cwd(), steps=rich.steps):
        rich.consume(ev)
      if i < 5:
        for ev in normalize({'sessionUpdate': 'tool_call_update', 'toolCallId': f'b{i}', 'status': 'completed'},
                            Path.cwd(), steps=rich.steps):
          rich.consume(ev)
    budgeted = rich.steps.packet()['bullets']
    total_ft = sum(len(b.get('full_text', '')) for b in budgeted)
    self.assertLessEqual(total_ft, MAX_PACKET_FULL_TEXT)
    # 4 steps * ~1861 chars fit inside 8000 (newest 3 done + 1 active = 4); earliest 2 done steps drop full_text only.
    self.assertIn('full_text', budgeted[-1])
    self.assertIn('full_text', budgeted[-2])
    self.assertNotIn('full_text', budgeted[0])
    self.assertNotIn('full_text', budgeted[1])
    self.assertTrue(budgeted[0]['text'].endswith('…'))

    # 5. Non-rich and Guest never emit full_text or summary.
    for audience, is_guest in ((None, False), ('coarse', True)):
      s = Summary(audience=audience, tagged=True, guest=is_guest)
      for ev in normalize({'sessionUpdate': 'tool_call', 'toolCallId': 'x', 'kind': 'execute',
                           'rawInput': {'command': 'echo one\necho two', 'toolSummary': 'Inspect lines'}},
                          Path.cwd(), steps=s.steps):
        s.consume(ev)
      pkt = str(s.steps.packet())
      self.assertNotIn('full_text', pkt)
      self.assertNotIn('summary', s.steps.packet()['bullets'][0])

    # 6. publish_progress 422 retries once stripping full_text and summary even when untagged.
    session = Session.__new__(Session)
    session.summary = rich
    session.client = Mock()
    rich_items = [{'state': 'active', 'text': 'echo one echo two', 'summary': 'Run two echoes', 'full_text': 'echo one\necho two'}]
    session.client.progress.side_effect = [LyraError(422, 'bad_progress'), {}]
    with self.assertLogs('legatuslib.session', level='WARNING'):
      session.publish_progress(8, 'Working', rich_items, rebuild=lambda: {'summary': 'Working', 'bullets': rich_items})
    self.assertEqual(session.client.progress.call_count, 2)
    self.assertEqual(session.client.progress.call_args_list[1].args,
                     (8, 'working', 'Working', [{'state': 'active', 'text': 'echo one echo two'}]))

  def test_provider_intents_respect_private_audience_and_redaction_gates(self):
    secret = 'FixtureAccess901'
    host = 'private.relay.invalid'
    home = (Path.home() / 'fixture-private').as_posix()
    intent = f'Check the fixture at {home} using https://{host}/?token={secret}'
    cases = (
      ('agy', {'toolSummary': intent}, {}),
      ('grok', {'description': intent}, {'_meta': {'x.ai/tool': {'kind': 'execute', 'name': 'Shell'}}}),
      ('claude', {'description': intent}, {}),
      ('local', {}, {'progressIntent': intent}),
    )
    for adapter, args, fields in cases:
      for visibility in ('private', 'guest', 'denied', 'opaque', 'withheld'):
        with self.subTest(adapter=adapter, visibility=visibility):
          summary = Summary(workspace=self.workspace, audience='private', guest=visibility == 'guest',
                            operational=True)
          call = dict(sessionUpdate='tool_call', toolCallId='call', kind='execute',
                      rawInput={'command': 'echo fixture', **args}, **fields)
          if visibility == 'opaque':
            summary.steps.filter.opaque = True
          if visibility == 'withheld':
            call.update(kind='search', rawInput={'query': f'lookup TOKEN={secret}', **args})
            call.pop('_meta', None)
          for event in normalize(call, self.workspace, steps=summary.steps):
            summary.consume(event)
          if visibility == 'denied':
            summary.consume({'kind': 'approval.decided', 'id': 'call', 'tool': 'execute',
                             'denied': True, 'policy': 'read_only'})
          for tagged in (True, False):
            row = summary.steps.packet(tagged=tagged)['bullets'][0]
            if visibility == 'private':
              self.assertTrue(row['summary'].startswith('Check the fixture'))
              self.assertIn(home, row['summary'])
              self.assertIn(host, row['summary'])
            else:
              self.assertNotIn('summary', row)
              self.assertNotIn('full_text', row)
              self.assertNotIn(home, str(row))
              self.assertNotIn(host, str(row))
            self.assertNotIn(secret, str(row))
