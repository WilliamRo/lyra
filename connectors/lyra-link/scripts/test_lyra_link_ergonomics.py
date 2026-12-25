"""Offline unit tests for Task #491 (Task #488 Package 2): lyra_link.py CLI ergonomics, preflight & --brief."""

import contextlib
import io
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent))

import lyra_link  # noqa: E402
from lyralib import store, turnstate  # noqa: E402
from lyralib.client import Client  # noqa: E402


class LyraLinkErgonomicsTests(unittest.TestCase):
  def setUp(self):
    self.tmp = tempfile.mkdtemp(prefix='lyra-link-491-')
    self.addCleanup(shutil.rmtree, self.tmp, True)
    self._old_state = os.environ.get('LYRA_LINK_STATE_DIR')
    os.environ['LYRA_LINK_STATE_DIR'] = self.tmp
    self.addCleanup(self._restore_env)

  def _restore_env(self):
    if self._old_state is None:
      os.environ.pop('LYRA_LINK_STATE_DIR', None)
    else:
      os.environ['LYRA_LINK_STATE_DIR'] = self._old_state

  def _run(self, argv, *, client=None, meta=None, stdin_text=None):
    out_buf = io.StringIO()
    err_buf = io.StringIO()
    patches = []
    if client is not None:
      patches.append(patch.object(lyra_link, '_client', return_value=client))
      if meta is None:
        meta = (client, {'handle': 'demo', 'principal_id': 4}, {'principal_id': 4, 'token': 'tok'})
      patches.append(patch.object(lyra_link, '_client_and_meta', return_value=meta))
    if stdin_text is not None:
      patches.append(patch('sys.stdin', io.StringIO(stdin_text)))
    with contextlib.ExitStack() as stack:
      for p in patches:
        stack.enter_context(p)
      stack.enter_context(contextlib.redirect_stdout(out_buf))
      stack.enter_context(contextlib.redirect_stderr(err_buf))
      rc = lyra_link.main(argv)
    return rc, out_buf.getvalue(), err_buf.getvalue()

  def _run_exit(self, argv):
    out_buf = io.StringIO()
    err_buf = io.StringIO()
    with contextlib.redirect_stdout(out_buf), contextlib.redirect_stderr(err_buf):
      with self.assertRaises(SystemExit) as cm:
        lyra_link.main(argv)
    return cm.exception.code, out_buf.getvalue(), err_buf.getvalue()

  def test_universal_handle_forms_and_conflict_detection(self):
    cli = Mock()
    cli.send.return_value = {'id': 1}
    cli.reply.return_value = {'id': 2}
    cli.history.return_value = {'conversation_id': 3, 'messages': []}
    cli.conversation_messages.return_value = {'conversation_id': 9, 'messages': []}
    cli.conversations.return_value = {'conversations': []}
    cli.teammates.return_value = {'teammates': []}
    cli.memory_show.return_value = {'scope': 'org', 'notes': []}
    cli.update_avatar.return_value = {'ok': True}
    cli.role_policy.return_value = {'info': '', 'charter': ''}
    cli.timeline_correct.return_value = {'ok': True}
    cli.widget_records.return_value = {'records': []}
    cli.comment_get.return_value = {'thread': {'id': 7}}
    cli.atrium_icon_rename.return_value = {'icon': {'id': 5, 'name': 'X'}}

    cases = [
      # Previously positional-only commands now accept --handle (and root --handle).
      (['send', '--handle', 'demo', '--to', 'gem', '--stdin'], 'demo', 'hi'),
      (['send', 'demo', '--handle', 'demo', '--to', 'gem', '--stdin'], 'demo', 'hi'),
      (['--handle', 'demo', 'send', '--to', 'gem', '--stdin'], 'demo', 'hi'),
      (['reply', '--handle', 'demo', '--to', '55', '--stdin'], 'demo', 'yo'),
      (['history', '--handle', 'demo', '--with', 'gem'], 'demo', None),
      (['conversation-messages', '--handle', 'demo', '--conversation', '9'], 'demo', None),
      (['conversations', '--handle', 'demo'], 'demo', None),
      (['roster', '--handle', 'demo'], 'demo', None),
      (['memory', 'show', '--handle', 'demo', '--scope', 'org'], 'demo', None),
      (['memory', '--handle', 'demo', 'show', '--scope', 'org'], 'demo', None),
      # Previously --handle-only commands now accept bare positional handle.
      (['avatar', 'demo', '--reset'], 'demo', None),
      (['charter', 'show', 'demo', 'senator'], 'demo', None),
      (['charter', 'show', 'senator', 'demo'], 'demo', None),
      (['timeline-correct', 'demo', '41', '--reply', '99', '--lane', 'build', '--expect', 'spec',
        '--expect-id', 'none', '--reason', 'fix', '--evidence', '99', '--idem', 'k1'], 'demo', None),
      (['widget-records', 'list', 'demo', '--message', '10'], 'demo', None),
      (['widget-records', 'get', 'demo', '7', '--message', '10'], 'demo', None),
      (['widget-records', 'search', 'demo', 'needle', '--message', '10'], 'demo', None),
      (['widget-records', 'moderate', 'demo', '7', 'pin', '--message', '10'], 'demo', None),
      (['widget-records', 'react', 'demo', '7', 'up', '--message', '10'], 'demo', None),
      (['comment', 'get', 'demo', '7'], 'demo', None),
      (['comment', 'get', '7', 'demo'], 'demo', None),
      (['atrium', 'rename-icon', 'demo', '5', '--name', 'X'], 'demo', None),
    ]
    for argv, expected_handle, stdin_text in cases:
      with self.subTest(argv=argv):
        with patch.object(lyra_link, '_client', return_value=cli) as factory, \
             contextlib.redirect_stdout(io.StringIO()), \
             contextlib.redirect_stderr(io.StringIO()), \
             patch('sys.stdin', io.StringIO(stdin_text or '')):
          rc = lyra_link.main(argv)
        self.assertEqual(rc, 0)
        self.assertEqual(factory.call_args.args[0], expected_handle)

    # Required-handle commands accept --handle too (checkins pause/resume).
    rc, out_s, _ = self._run(['checkins', '--handle', 'demo', 'pause'])
    self.assertEqual(rc, 0)
    self.assertEqual(json.loads(out_s), {'handle': 'demo', 'checkins': 'paused'})
    rc, out_s, _ = self._run(['checkins', 'resume', '--handle', 'demo'])
    self.assertEqual(rc, 0)
    self.assertEqual(json.loads(out_s), {'handle': 'demo', 'checkins': 'running'})

    # Conflicting handles fail locally before any HTTP call.
    for bad in (
      ['send', 'demo', '--handle', 'other', '--to', 'gem', '--stdin'],
      ['--handle', 'demo', 'conversations', '--handle', 'other'],
      ['memory', '--handle', 'demo', 'show', '--handle', 'other'],
      ['conversation-messages', 'demo', '9', '--handle', 'other'],
      ['comment', 'get', 'demo', '7', '--handle', 'other'],
    ):
      with self.subTest(bad=bad):
        cli.reset_mock()
        rc, out_s, _ = self._run(bad, client=cli, stdin_text='hi')
        self.assertEqual(rc, 1)
        payload = json.loads(out_s)
        self.assertEqual(payload['error'], 'local')
        self.assertIn('conflicting handles', payload['message'])

  def test_skill_get_by_bare_name_and_id_without_slug_or_scope(self):
    cli = Mock()
    cli.skill_list.return_value = {
      'skills': [
        {'id': 42, 'scope': 'org', 'scope_id': None, 'slug': 'lyra-button-design', 'title': 'Button Design'},
        {'id': 43, 'scope': 'org', 'scope_id': None, 'slug': 'lyra-button-design-v2', 'title': 'Button Design v2'},
      ]
    }
    cli.skill_get.return_value = {'skill': {'id': 42, 'slug': 'lyra-button-design', 'body': '# Buttons'}}

    # Inside a Legatus-owned CLI state, bare `skill get <name>` needs no handle, --slug, or --scope.
    store.write_json(Path(self.tmp) / store.LEGATUS_MARKER, {'handle': 'demo'})
    for argv in (
      ['skill', 'get', 'lyra-button-design'],
      ['skill', 'get', 'lyra-button-design', '--handle', 'demo'],
      ['skill', 'get', '--handle', 'demo', 'lyra-button-design'],
      ['skill', '--handle', 'demo', 'get', 'lyra-button-design'],
      ['skill', 'get', 'demo', 'lyra-button-design'],
      ['skill', 'get', '--slug', 'lyra-button-design'],
    ):
      with self.subTest(argv=argv):
        cli.reset_mock()
        rc, out_s, _ = self._run(argv, client=cli)
        self.assertEqual(rc, 0, out_s)
        cli.skill_list.assert_called_once_with(q='lyra-button-design')
        cli.skill_get.assert_called_once_with(42)
        self.assertEqual(json.loads(out_s)['skill']['id'], 42)

    # Bare numeric ID skips skill_list and fetches directly.
    cli.reset_mock()
    rc, out_s, _ = self._run(['skill', 'get', '42'], client=cli)
    self.assertEqual(rc, 0)
    cli.skill_list.assert_not_called()
    cli.skill_get.assert_called_once_with(42)

    # Explicit --scope + --slug still uses direct lookup without listing.
    cli.reset_mock()
    rc, _, _ = self._run(['skill', 'get', '--scope', 'org', '--slug', 'lyra-button-design'], client=cli)
    self.assertEqual(rc, 0)
    cli.skill_list.assert_not_called()
    cli.skill_get.assert_called_once_with(scope='org', slug='lyra-button-design',
                                          project_id=None, tier=None, agent_id=None)

    # Missing skill returns 404 no_skill.
    cli.reset_mock()
    cli.skill_list.return_value = {'skills': []}
    rc, out_s, _ = self._run(['skill', 'get', 'does-not-exist'], client=cli)
    self.assertEqual(rc, 1)
    self.assertEqual(json.loads(out_s)['error'], 'no_skill')

    # Ambiguous slug across scopes explains how to disambiguate.
    cli.reset_mock()
    cli.skill_list.return_value = {
      'skills': [
        {'id': 10, 'scope': 'org', 'scope_id': None, 'slug': 'shared-slug', 'title': 'Org'},
        {'id': 20, 'scope': 'project', 'scope_id': 1, 'slug': 'shared-slug', 'title': 'Proj'},
      ]
    }
    rc, out_s, _ = self._run(['skill', 'get', 'shared-slug'], client=cli)
    self.assertEqual(rc, 1)
    msg = json.loads(out_s)['message']
    self.assertIn('ambiguous skill', msg)
    self.assertIn('id=10 [org]', msg)
    self.assertIn('id=20 [project 1]', msg)

  def test_history_with_conversation_and_managed_budget(self):
    cli = Mock()
    cli.conversation_messages.return_value = {'conversation_id': 768, 'messages': []}
    cli.history.return_value = {'conversation_id': 3, 'messages': []}

    rc, out_s, _ = self._run(['history', '--handle', 'demo', '--conversation', '768', '--limit', '15'], client=cli)
    self.assertEqual(rc, 0, out_s)
    cli.conversation_messages.assert_called_once_with(768, limit=15)
    cli.history.assert_not_called()

    # Default `history` (without --conversation) stays compatible with --with owner.
    cli.reset_mock()
    rc, _, _ = self._run(['history', '--handle', 'demo'], client=cli)
    self.assertEqual(rc, 0)
    cli.history.assert_called_once_with('owner', 20)

    # Combining --with and --conversation is refused with history's own help.
    code, _, err = self._run_exit(['history', '--with', 'gem', '--conversation', '768'])
    self.assertEqual(code, 2)
    self.assertIn('lyra_link.py history', err)
    self.assertNotIn('echo-agent', err)

    # Managed turn read budget accounts history --conversation for the active conv, not other convs.
    root = Path(self.tmp)
    store.write_json(root / store.LEGATUS_MARKER, {'handle': 'demo'})
    turnstate.start(root, 'demo', {'id': 9, 'conversation_id': 768, 'conversation_kind': 'task'}, [{'id': 9}])
    rc, _, err = self._run(['history', '--conversation', '768'], client=cli)
    self.assertEqual(rc, 0)
    self.assertIn('read budget 1/4', err)
    rc, _, err2 = self._run(['history', '--conversation', '999'], client=cli)
    self.assertEqual(rc, 0)
    self.assertEqual(err2, '')

  def test_bare_numeric_ids_for_conv_messages_location_and_attachments(self):
    cli = Mock()
    cli.conversation_messages.return_value = {'conversation_id': 768, 'messages': []}
    cli.message_location.return_value = {'message_id': 29925, 'conversation_id': 765}
    cli.read_attachment.return_value = {'available': True}

    for argv in (
      ['conversation-messages', '768', '--handle', 'demo'],
      ['conversation-messages', 'demo', '768'],
      ['conversation-messages', '768', 'demo'],
      ['conversation-messages', '--handle', 'demo', '--limit', '5', '768'],
    ):
      with self.subTest(argv=argv):
        cli.reset_mock()
        rc, _, _ = self._run(argv, client=cli)
        self.assertEqual(rc, 0)
        self.assertEqual(cli.conversation_messages.call_args.args[0], 768)

    for argv in (
      ['message-location', '29925', '--handle', 'demo'],
      ['message-location', 'demo', '29925'],
      ['message-location', '29925', 'demo'],
    ):
      with self.subTest(argv=argv):
        cli.reset_mock()
        rc, _, _ = self._run(argv, client=cli)
        self.assertEqual(rc, 0)
        cli.message_location.assert_called_once_with(29925)

    # Attachment-read supports bare numeric ID with explicit handle (positional or --handle).
    meta = (cli, {'supports_images': True, 'supports_files': True}, {'principal': {'handle': 'demo'}})
    for argv in (
      ['attachment-read', 'demo', '2803'],
      ['attachment-read', '2803', '--handle', 'demo'],
      ['attachment-read', '--handle', 'demo', '2803'],
    ):
      with self.subTest(argv=argv):
        cli.reset_mock()
        rc, out_s, _ = self._run(argv, client=cli, meta=meta)
        self.assertEqual(rc, 0, out_s)
        self.assertEqual(cli.read_attachment.call_args.args[:2], (2803, 'metadata'))

    # Outside Legatus, attachment-read with bare ID alone still refuses (explicit handle required).
    code, _, err = self._run_exit(['attachment-read', '2803'])
    self.assertEqual(code, 2)
    self.assertIn('lyra_link.py attachment-read', err)

    # Inside Legatus marker dir, bare numeric ID works for all three and canonicalizes read dedup.
    root = Path(self.tmp)
    store.write_json(root / store.LEGATUS_MARKER, {'handle': 'demo'})
    turnstate.start(root, 'demo', {'id': 9, 'conversation_id': 768, 'conversation_kind': 'task'}, [{'id': 9}])
    with patch.object(turnstate.time, 'time', return_value=1234567890):
      rc1, _, _ = self._run(['conversation-messages', '768'], client=cli)
      rc2, out2, _ = self._run(['conversation-messages', '--conversation', '768'], client=cli)
    self.assertEqual(rc1, 0)
    self.assertEqual(rc2, 1)
    self.assertIn('repeat query', json.loads(out2)['message'])
    cli.reset_mock()
    rc3, _, _ = self._run(['attachment-read', '2803'], client=cli, meta=meta)
    self.assertEqual(rc3, 0)
    self.assertEqual(cli.read_attachment.call_args.args[:2], (2803, 'metadata'))

  def test_scoped_argparse_refusals_and_unknown_command_version_hint(self):
    # Empty `task-event` shows its own usage/limits rather than all 46 root commands.
    code, _, err = self._run_exit(['task-event'])
    self.assertEqual(code, 2)
    self.assertIn('lyra_link.py task-event', err)
    self.assertIn('240', err)
    self.assertNotIn('echo-agent', err)

    # Subcommand unknown flag shows ONLY that subcommand's help, not all 46 root commands.
    code, _, err = self._run_exit(['task-event', '491', 'Hello', '--bogus'])
    self.assertEqual(code, 2)
    self.assertIn('lyra_link.py task-event', err)
    self.assertIn('unrecognized arguments: --bogus', err)
    self.assertIn('240', err)
    self.assertNotIn('echo-agent', err)
    self.assertNotIn('withdraw-card', err)

    # Missing required ID on subcommand shows ONLY that subcommand's usage & options.
    code, _, err = self._run_exit(['conversation-messages'])
    self.assertEqual(code, 2)
    self.assertIn('lyra_link.py conversation-messages', err)
    self.assertIn('--conversation', err)
    self.assertNotIn('echo-agent', err)

    # Unknown root command prints installed tool version, hint, and typo suggestion.
    with patch.object(lyra_link, 'tool_version', return_value='live-20261219-371-2 (e351b2c3)'):
      code, _, err = self._run_exit(['task-evnt'])
    self.assertEqual(code, 2)
    self.assertIn("unknown command 'task-evnt'", err)
    self.assertIn('live-20261219-371-2 (e351b2c3)', err)
    self.assertIn('Did you mean: task-event', err)
    self.assertIn('may be older than the docs', err)
    self.assertNotIn('echo-agent', err)

    # tool_version reads pin.json, VERSION, git HEAD, and falls back cleanly.
    fake_root = Path(self.tmp) / 'rel'
    script = fake_root / 'connectors' / 'lyra-link' / 'scripts' / 'lyra_link.py'
    script.parent.mkdir(parents=True)
    script.write_text('# stub\n', encoding='utf-8')
    self.assertEqual(lyra_link.tool_version(script), 'source')
    (fake_root / '.git').mkdir()
    (fake_root / '.git' / 'HEAD').write_text('0123456789abcdef0123456789abcdef01234567\n', encoding='utf-8')
    self.assertEqual(lyra_link.tool_version(script), 'git:01234567')
    (fake_root / 'connectors' / 'lyra-link' / 'VERSION').write_text('2.1.0\n', encoding='utf-8')
    self.assertEqual(lyra_link.tool_version(script), '2.1.0')
    (fake_root / 'pin.json').write_text(json.dumps({'tag': 'live-20261226-491-1', 'tree': 'abcdef1234567890'}),
                                        encoding='utf-8')
    self.assertEqual(lyra_link.tool_version(script), 'live-20261226-491-1 (abcdef12)')

  def test_task_event_help_preflight_validation_and_plan_alias(self):
    # --help documents exact server limits, assignee rule, and plan alias.
    code, help_out, _ = self._run_exit(['task-event', '--help'])
    self.assertEqual(code, 0)
    for expected in ('240', '2000', 'assignee', 'plan', 'approved', 'changes_requested', '--brief'):
      self.assertIn(expected, help_out)

    calls = []
    cli = Client('http://127.0.0.1:8740', 'tok')
    cfg = {'handle': 'demo', 'principal_id': 4}
    creds = {'principal_id': 4, 'token': 'tok'}

    def fake_request(method, path, body=None, **kw):
      calls.append((method, path, body))
      return {
        'entry': {'id': 5931, 'task_id': 491, 'summary': body['summary'], 'stage': body.get('stage')},
        'timeline_entry': {
          'id': 5931, 'task_id': 491, 'kind': 'milestone', 'stage': body.get('stage'),
          'verdict': body.get('verdict'), 'summary': body['summary'],
          'actor': {'handle': 'demo'}, 'artifact_refs': body.get('artifact_refs') or {},
        },
        'task': {'id': 491, 'active_worker': {'handle': 'gem'}},
      }

    with patch.object(cli, 'request', side_effect=fake_request):
      # Conflicting positional + --task IDs rejected locally before HTTP.
      rc, out_s, _ = self._run(['task-event', '491', '--task', '999', '--summary', 'ok', '--handle', 'demo'],
                               client=cli, meta=(cli, cfg, creds))
      self.assertEqual(rc, 1)
      self.assertIn('conflicting task IDs', json.loads(out_s)['message'])
      self.assertEqual(calls, [])

      # Summary > 240 chars is refused locally with exact length before HTTP.
      long_summary = 'x' * 287
      rc, out_s, _ = self._run(['task-event', '491', long_summary, '--handle', 'demo'],
                               client=cli, meta=(cli, cfg, creds))
      self.assertEqual(rc, 1)
      msg = json.loads(out_s)['message']
      self.assertIn('287 of 240', msg)
      self.assertEqual(calls, [])

      # Detail > 2000 chars is refused locally with exact length before HTTP.
      long_detail = 'd' * 2050
      rc, out_s, _ = self._run(['task-event', '491', 'ok', '--detail', long_detail, '--handle', 'demo'],
                               client=cli, meta=(cli, cfg, creds))
      self.assertEqual(rc, 1)
      self.assertIn('2050 of 2000', json.loads(out_s)['message'])
      self.assertEqual(calls, [])

      # Exact boundaries (240 trimmed summary, 2000 trimmed detail) + `--stage plan` -> `'spec'` pass!
      exact_summary = '  ' + ('s' * 240) + '  '
      exact_detail = ' ' + ('d' * 2000) + ' '
      rc, out_s, _ = self._run(
        ['task-event', '--task', '491', '--summary', exact_summary, '--detail', exact_detail,
         '--stage', 'plan', '--handle', 'demo'],
        client=cli, meta=(cli, cfg, creds),
      )
      self.assertEqual(rc, 0, out_s)
      self.assertEqual(len(calls), 1)
      self.assertEqual(calls[0][1], '/api/v1/tasks/491/history')
      self.assertEqual(calls[0][2]['stage'], 'spec')
      # Default output stays full JSON.
      parsed = json.loads(out_s)
      self.assertEqual(parsed['timeline_entry']['id'], 5931)

      # `--brief` prints a compact one-line receipt.
      rc, brief_s, _ = self._run(
        ['task-event', '491', 'Built Package 2', 'demo', '--stage', 'build',
         '--commit', 'abcdef1234567890', '--branch', 'tasks/491-demo', '--brief'],
        client=cli, meta=(cli, cfg, creds),
      )
      self.assertEqual(rc, 0, brief_s)
      lines = [ln for ln in brief_s.splitlines() if ln.strip()]
      self.assertEqual(len(lines), 1)
      self.assertIn('Task #491 milestone #5931 [build]', lines[0])
      self.assertIn('@demo', lines[0])
      self.assertIn('active=@gem', lines[0])
      self.assertIn('abcdef12', lines[0])
      self.assertIn('tasks/491-demo', lines[0])
      self.assertIn('Built Package 2', lines[0])

  def test_brief_output_for_large_readers_preserves_default_json(self):
    cli = Mock()
    now = 1798215000.0
    convs_payload = {
      'conversations': [
        {
          'id': 768, 'kind': 'task', 'title': 'Task #488 Package 2', 'task_id': 491, 'unread_count': 2,
          'members': [{'handle': f'agent{i}', 'avatar': {'image': '/x' * 50}} for i in range(25)],
          'last_message': {'id': 29974, 'created_at': now - 120},
        },
        {
          'id': 3, 'kind': 'owner_agent', 'title': None,
          'members': [{'handle': 'owner'}, {'handle': 'demo'}],
          'last_message': {'id': 29900, 'created_at': now - 3600},
        },
      ]
    }
    msgs_payload = {
      'conversation_id': 768, 'kind': 'task', 'task_id': 491, 'title': 'Package 2', 'total_count': 5,
      'messages': [
        {
          'id': 29974, 'sender': {'handle': 'gem'}, 'created_at': now - 45,
          'reply_to': {'id': 29973}, 'comment_thread_id': None,
          'attachments': [{'id': 2803}], 'body': 'Line one\nLine two   with   spaces',
        },
      ],
    }
    timeline_payload = {
      'task': {'id': 491, 'status': 'in_progress', 'version': 4, 'title': 'CLI Ergonomics',
               'active_worker': {'handle': 'demo'}},
      'entries': [
        {
          'id': 5930, 'kind': 'milestone', 'stage': 'kickoff', 'verdict': None,
          'actor': {'handle': 'gem'}, 'handoff': {'to': {'handle': 'demo'}},
          'created_at': now - 300, 'artifact_refs': {'commit': 'cac9a235906e54f5', 'branch': 'main'},
          'summary': 'Pivoted to demo',
        },
      ],
      'gantt': {'huge': 'x' * 5000},
      'people': [],
    }
    teammates_payload = {
      'teammates': [
        {'handle': 'demo', 'kind': 'agent', 'role': 'senator', 'online': True, 'busy': False,
         'effective_status': 'idle', 'waiting': 0, 'active_tasks': 1, 'hold': False,
         'provider': 'google', 'model': 'gemini-3-pro', 'avatar': {'image': '/a' * 100}},
        {'handle': 'larry', 'kind': 'agent', 'role': 'senator', 'online': True, 'busy': True,
         'effective_status': 'working', 'waiting': 2, 'active_tasks': 2, 'hold': False,
         'provider': 'google', 'model': 'gemini-3-pro'},
      ]
    }
    cli.conversations.return_value = convs_payload
    cli.conversation_messages.return_value = msgs_payload
    cli.history.return_value = msgs_payload
    cli.task_timeline.return_value = timeline_payload
    cli.teammates.return_value = teammates_payload

    with patch.object(lyra_link.time, 'time', return_value=now):
      # Default JSON output is unchanged.
      rc, raw_c, _ = self._run(['conversations', '--handle', 'demo'], client=cli)
      self.assertEqual((rc, json.loads(raw_c)), (0, convs_payload))
      rc, raw_m, _ = self._run(['conversation-messages', '768', '--handle', 'demo'], client=cli)
      self.assertEqual((rc, json.loads(raw_m)), (0, msgs_payload))
      rc, raw_t, _ = self._run(['task-timeline', '491', '--handle', 'demo'], client=cli)
      self.assertEqual((rc, json.loads(raw_t)), (0, timeline_payload))
      rc, raw_r, _ = self._run(['roster', '--handle', 'demo'], client=cli)
      self.assertEqual((rc, len(json.loads(raw_r)['roster'])), (0, 2))

      # --brief outputs compact text dramatically smaller than raw JSON.
      rc, brief_c, _ = self._run(['conversations', '--handle', 'demo', '--brief'], client=cli)
      self.assertEqual(rc, 0)
      self.assertIn('#768 [task] Task #488 Package 2', brief_c)
      self.assertIn('task=#491', brief_c)
      self.assertIn('unread=2', brief_c)
      self.assertIn('last=#29974', brief_c)
      self.assertIn('#3 [owner_agent] @owner, @demo', brief_c)
      self.assertLess(len(brief_c), len(raw_c) // 4)

      rc, brief_m, _ = self._run(['conversation-messages', '768', '--handle', 'demo', '--brief'], client=cli)
      self.assertEqual(rc, 0)
      self.assertIn('conv #768 (task) task #491', brief_m)
      self.assertIn('#29974 @gem (45s ago) ->#29973 [att:2803]: Line one Line two with spaces', brief_m)

      rc, brief_h, _ = self._run(['history', '--conversation', '768', '--handle', 'demo', '--brief'], client=cli)
      self.assertEqual((rc, brief_h), (0, brief_m))

      rc, brief_t, _ = self._run(['task-timeline', '491', '--handle', 'demo', '--brief'], client=cli)
      self.assertEqual(rc, 0)
      self.assertIn('Task #491 [in_progress] active=@demo v4 - CLI Ergonomics', brief_t)
      self.assertIn('#5930 [kickoff] @gem ->@demo (5m ago) [cac9a235, main]: Pivoted to demo', brief_t)
      self.assertLess(len(brief_t), 300)

      rc, brief_r, _ = self._run(['roster', '--handle', 'demo', '--brief'], client=cli)
      self.assertEqual(rc, 0)
      self.assertIn('@demo (senator)  idle  wait=0 tasks=1  google/gemini-3-pro', brief_r)
      self.assertIn('@larry (senator)  working  wait=2 tasks=2  google/gemini-3-pro', brief_r)


if __name__ == '__main__':
  unittest.main()
