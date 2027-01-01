# =============================================================================
# test_lyra_link.py: Offline unit tests for the lyra-link connector.
# Run: python3 -B .claude/skills/lyra-link/scripts/test_lyra_link.py
# =============================================================================

import base64
import contextlib
import hashlib
import hmac
import io
import json
import os
from pathlib import Path
import plistlib
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent))

import lyra_link
from lyralib import account, activity, client, daemon, link, model_adapter, procwatch, questions, status, store, stream, telemetry  # noqa: E402,E501
from lyralib.client import LyraError  # noqa: E402

_LOOPBACK_TLS_CERT_B64 = (
      'LS0tLS1CRUdJTiBDRVJUSUZJQ0FURS0tLS0tCk1JSURKVENDQWcyZ0F3SUJBZ0lVUWNQa3RqMm10VHc2RjdmSUxwUE42UDVHRUUwd0RRWUpLb1'
      'pJaHZjTkFRRUwKQlFBd0ZERVNNQkFHQTFVRUF3d0piRzlqWVd4b2IzTjBNQjRYRFRJMk1USXhOekEzTlRjeU4xb1hEVE0yTVRJeApOREEzTlRj'
      'eU4xb3dGREVTTUJBR0ExVUVBd3dKYkc5allXeG9iM04wTUlJQklqQU5CZ2txaGtpRzl3MEJBUUVGCkFBT0NBUThBTUlJQkNnS0NBUUVBc2Y2TW'
      'dxd0ZPaG5rS1RNUXdFMFdyaExzVXp3bVNpTHZYajBERWF1OVAxTHEKb0ZndnNYZHpNb2Y2dmEzU0Q3ZmU0QWhlYWZwdEJBcW9rc1l6UC90VjJ5'
      'ZWRkajJWeGlNN1Zad3J1UFZia1VlYQp6eldVa2RTUGtkQjh5aXJFYUo1SHFxK1JUZHZ1Y09vQmx6MWxzWDRKTzc5NDB2ODJBTTNITzNPVk50Wj'
      'ZaaFBuClBhUU9Hc21ab2VFQkJ6MmVqMjZIUjlYVEhQeThJTVArcFlUTDV6OGZNT011OWR5NUY1dlVLdkplTDRQWTA3OW4KOTh5SCtIT2ZOSG50'
      'QklNT1JRVm5ReTNmdWJhVFQ5dXd1NmpPbmR4eXBwQk16V293cGNIMGFwTllVSmE4Y0krcgpMUTBtVlRVcGRvNWZRKzRqbXRBVmZLMFB4eE1FSz'
      'Nkb1lXeC9LSEVOcVFJREFRQUJvMjh3YlRBZEJnTlZIUTRFCkZnUVVhUHB5eUl6QnFpZUxjSEd0ZWF3VCt1WU11VW93SHdZRFZSMGpCQmd3Rm9B'
      'VWFQcHl5SXpCcWllTGNIR3QKZWF3VCt1WU11VW93RHdZRFZSMFRBUUgvQkFVd0F3RUIvekFhQmdOVkhSRUVFekFSaHdSL0FBQUJnZ2xzYjJOaA'
      'piR2h2YzNRd0RRWUpLb1pJaHZjTkFRRUxCUUFEZ2dFQkFLcUlCekU3NmFXRmF3SEFVSUNiSHdhMkxpK1FRV2tzClRzZkhUTzdyaUFhYTlTNitn'
      'd1E0V3NBWUR2ZTV6N3l2dlhrWU1la2o5UzBKcWJvK2VleXhRTU94RTRPRVQwdzcKajlvaldLcUxrYVY5YWNwd01vdllRR2V4cENaZ0JpaDFwTU'
      '9RT2txN051amJhVGdUWnNnZytTcFJGTDMzUGJTdgpCc2kyWWgwUllOSmVuZURWeE4rSDJJZEw3RDRnNUtmbUhvTUZ6YytPTTNQRmFlaWc3c0ZQ'
      'NVF3ZnF4ZVRHdWV1CnhvNWxCbWVIWHhrNHViRFExMDNTeUhINXVuTHYxNWlzcU45ZWVDenh6RkQ5M2ZHa0NCSkY5WTBQTUhXMzJINDYKOUc1dW'
      'JPSW5TUWIyOVU2N0VxZjFxOTBEdWk4aUpCaWlHRUEyeXdhbjZOYXNOT3FtRmJhMWplRT0KLS0tLS1FTkQgQ0VSVElGSUNBVEUtLS0tLQo='
  )
_LOOPBACK_TLS_KEY_B64 = (
      'LS0tLS1CRUdJTiBQUklWQVRFIEtFWS0tLS0tCk1JSUV2UUlCQURBTkJna3Foa2lHOXcwQkFRRUZBQVNDQktjd2dnU2pBZ0VBQW9JQkFRQ3gvb3'
      'lDckFVNkdlUXAKTXhEQVRSYXVFdXhUUENaS0l1OWVQUU1ScTcwL1V1cWdXQyt4ZDNNeWgvcTlyZElQdDk3Z0NGNXArbTBFQ3FpUwp4ak0vKzFY'
      'Yko1MTJQWlhHSXp0Vm5DdTQ5VnVSUjVyUE5aU1IxSStSMEh6S0tzUm9ua2VxcjVGTjIrNXc2Z0dYClBXV3hmZ2s3djNqUy96WUF6Y2M3YzVVMj'
      'FucG1FK2M5cEE0YXlabWg0UUVIUFo2UGJvZEgxZE1jL0x3Z3cvNmwKaE12blB4OHc0eTcxM0xrWG05UXE4bDR2ZzlqVHYyZjN6SWY0YzU4MGVl'
      'MEVndzVGQldkRExkKzV0cE5QMjdDNwpxTTZkM0hLbWtFek5hakNsd2ZScWsxaFFscnh3ajZzdERTWlZOU2wyamw5RDdpT2EwQlY4clEvSEV3UX'
      'JkMmhoCmJIOG9jUTJwQWdNQkFBRUNnZ0VBQXQ4Vm9yVUdONC83M1l0SW1hV1V1Rld2VU05dldiSlRGTHpjdkEvK2MxTlIKM0NqWUNoK2djTi8v'
      'TkVpbDB5R1crNXUrOUN3NVRuK2loUTJqL1lQL09GUWRCdStLNTBHaHZ5bVFEZ0dOU3R4eQpHNllrWWE3aGF3dUhPOWF4U1BQR3ViTHYzK2Jzbz'
      'Q4dTIrTCtiVHpZaHNsNXVFT3NPaHFYdkhhS29YSVgwdVkzCjZJWjc2azVNMFlTSjZ5c2dURlR0NkViRXN6a3JMYng4dGNlbVJMVnRSS2w4S2dT'
      'SlJVcUdwS1ZJSTg2TzJZR24KM09uNEV1U0hSWkVMVXZJQWhLU3VXOGpWK1BRYUZuOWJSa3BzOVNQbzZWeHBlMW1Db285Um5ob0kxdmNJeTFtOA'
      'p1UWd3SzVqSTFSOGdZWndYTUtJK2dHTm1zSDFpTmFvR0NJUGNTR0w4NFFLQmdRRGNMMDVWNUwrUDBBaUFQUVlGCjRXTUhVNko5UUYvL3M2V01L'
      'a3FnczVFUnloMHhDWXB1Z2QrbWxrejJZV2JDdWZTRnkrWGxxVjFGRzZLQnpHMWoKNEkydWthSFF4S0tzdTd6TnVNMmRTeFRYaW02cFlXSGQxYz'
      'ZPYnVKVUwvbXdBMjdjMXFHN09VWWpCTGJxaVRqcApzeTF3bWczNjVBZFFtaU5aaE0wclQ5UnZrUUtCZ1FETzhtVGVHSkU5KytRa0gwSFZ0VytC'
      'VzE2QWltQzFxMTVpCmI0UitTaGRFU041ZWFoQTlNQ1dsR0RTZkRUUDlzSlVabXFpMTFhRnJrWWYyc1dDT05YSFpZL1NaZ3RUUVZxR1QKUUc2SX'
      'FKYk5lQys0YkxOR3Y3MGQyR3h4NEZzKzBadU5VYWl3MWhhQ3ZwdnpNR1REa1BkTWlKSGR4RGRNWjg1SwpMUmtyOUdSZ21RS0JnRFd5dDhrTTI0'
      'Y0lOanFJSjJMaHY5UDJtcWN2UHZwT1pxNVRWaFh4RlEwZ25KUHIvcjNLCm9LK3c4aDRZVFFacWNXNzc5aHBYZnE2dSthZnNJalY4ZXpFNnhScj'
      'BDYlJVcU13SEtPWVdmSVBBZUJLSTlHUTAKazRaN0ZtbHZ0ZFl1VUNnOWsvM2tEdTNWWllLM2FwRGNLTlhRVEY2R3BCNE5LVmZZb216UXNEOXhB'
      'b0dBZk5JMQpSc1NZcmtORlN3aFRaRHhvUWlURExsTEluQ3I5NWUrUGdjRGNvY0kxNWNxaGV0YVVqaXk0YUlyRkppb2c5RzJWCmZ2K1l1bEh3S1'
      'RxNW0yemUrNWxQaWx3Z1VuMCtQWnZxVDZFb1BFeFd0QzFVUU1NYnBXbkpseklVdHlJa2FhdXMKVE9VRWROM1ZJR3k3Q2o1Zyt4ZVFxNnRURTFH'
      'MVdvWXpIWkR1RGxrQ2dZRUFseVZtWGV0RjM4ekZXZmg4VnBNUgpGdGFwc3hnSnM0SnpxNFV2Rmljb0RUcVQyUFAzRHBULzcrRW95NlNOMUtzQX'
      'BoVGxWVGZ1NUN3QUNSc0l3STlmCmx3bjgvZ2F2bFBaUGdLbmVjZmV4SkJGelNvcG1JVHZaTDJWZTdlZmgzaFpTSHBybFNhdStMYlFSdHlnTkJZ'
      'RFcKUFRqckk3QXVGM3g2K3p5aGFlbVFMY2s9Ci0tLS0tRU5EIFBSSVZBVEUgS0VZLS0tLS0K'
  )

SELF = os.getpid()


class Base(unittest.TestCase):
  def setUp(self):
    self.tmp = tempfile.mkdtemp(prefix='lyra-link-test-')
    os.environ['LYRA_LINK_STATE_DIR'] = self.tmp

  def tearDown(self):
    os.environ.pop('LYRA_LINK_STATE_DIR', None)


class ManagedTurnTests(Base):
  def setUp(self):
    super().setUp()
    self.addCleanup(shutil.rmtree, self.tmp, True)
    self.root = Path(self.tmp)
    self.guard = lyra_link.turnstate
    self.handle = 'worker'
    self.msg = dict(id=17, conversation_id=4, conversation_kind='owner_agent',
                    sender=dict(kind='owner', handle='owner', id=1))
    store.write_json(self.root / store.LEGATUS_MARKER, {'handle': self.handle})
    self.start()
    self.client = Mock()
    self.client.message_location.side_effect = lambda mid: {'conversation_id': 4 if mid == 19 else 5}
    self.client.upload_attachment.return_value = {'id': 12}

  def start(self):
    return self.guard.start(self.root, self.handle, self.msg, [dict(id=16), self.msg])

  def call(self, cmd, *args):
    with patch.object(lyra_link, '_client', return_value=self.client), patch.object(lyra_link, 'out'), \
         patch.object(sys, 'stdin', io.StringIO('handoff')):
      return lyra_link.main([cmd, self.handle, *args])

  def test_widget_commands_share_post_budget(self):
    self.assertEqual(self.call('widget-send', '--conversation', '4', '--title', 'Draft', '--summary', 'Ready',
                               '--mode', 'static', '--html-file', str(Path(self.tmp) / 'missing')), 1)
    self.assertEqual(self.call('widget-action', '--message', '19', '--action', 'vote',
                               '--expected-rev', '2', '--client-action-id', 'first'), 0)
    self.assertEqual(self.call('widget-send', '--conversation', '4'), 1)
    self.client.widget_send.assert_not_called()
    self.client.widget_action.assert_called_once()

  def test_scope_batch_reply_and_one_handoff(self):
    for mid in (16, 17):
      self.assertEqual(self.call('reply', '--to', str(mid), '--file', 'unused'), 1)
    self.client.message_location.assert_not_called()
    self.client.upload_attachment.assert_not_called()
    for _ in range(5):
      self.assertEqual(self.call('reply', '--to', '20', '--stdin'), 0)
      self.assertEqual(self.call('send', '--to', 'other', '--stdin'), 0)
      self.assertEqual(self.call('history', '--with', 'other'), 0)
    self.assertEqual(self.call('reply', '--to', '19', '--file', 'fixture'), 0)
    self.assertEqual(self.call('send', '--conversation', '4', '--file', 'unused'), 1)
    self.assertEqual(self.call('send', '--to', '01', '--stdin'), 1)
    self.client.upload_attachment.assert_called_once()
    state = self.guard.snapshot(self.root)
    self.assertEqual((state['reads'], state['writes'], state['blocks']), (0, 1, 4))
    self.assertIsNotNone(state['side_channel_post_at'])

  def test_dm_handle_and_id_share_one_handoff_even_with_mixed_case(self):
    self.msg.update(conversation_kind='agent_agent', sender=dict(kind='agent', handle='  PeEr  ', id=23))
    self.start()
    self.assertEqual(self.call('send', '--to', '@pEeR', '--stdin'), 0)
    self.assertEqual(self.call('send', '--to', '023', '--stdin'), 1)
    self.assertEqual(self.call('send', '--to', 'another', '--stdin'), 0)

    for handle in (None, '', '  '):
      with self.subTest(handle=handle):
        self.msg['sender']['handle'] = handle
        self.start()
        state = self.guard.snapshot(self.root)
        self.assertEqual(state['peer_aliases'], ['23'])
        self.assertFalse(self.guard.direct_peer(state, ''))

  def test_read_budgets_across_commands_and_standalone(self):
    self.assertEqual(self.call('conversation-messages', '--conversation', '4'), 0)
    self.assertEqual(self.call('conversation-messages', '--conversation', '4'), 1)
    self.assertEqual(self.call('conversation-messages', '--conversation', '5'), 0)
    self.assertEqual(self.call('history', '--with', '@OWNER'), 0)
    self.assertEqual(self.call('search-messages', '--query', 'fixture'), 0)
    self.assertEqual(self.call('conversations'), 0)
    self.assertEqual(self.call('check'), 1)
    self.assertEqual(self.call('search-messages', '--conversation', '5', '--query', 'fixture'), 0)
    (self.root / store.LEGATUS_MARKER).unlink()
    for _ in range(5):
      self.assertEqual(self.call('reply', '--to', '17', '--stdin'), 0)
      self.assertEqual(self.call('conversation-messages', '--conversation', '4'), 0)
    self.assertEqual(self.guard.snapshot(self.root)['reads'], 4)

  def test_interleaved_reads_observe_each_query_window_and_shared_limit(self):
    with patch.object(self.guard, 'time', wraps=time) as clock:
      for elapsed, query, status in (
          (0, 'alpha', 0), (.5, 'beta', 0), (1, 'alpha', 1),
          (2, 'alpha', 0), (2.25, 'beta', 1), (2.5, 'beta', 0), (6, 'gamma', 1)):
        with self.subTest(elapsed=elapsed, query=query):
          clock.time.return_value = 100 + elapsed
          self.assertEqual(self.call('search-messages', '--conversation', '4', '--query', query), status)
    calls = self.client.search_messages.call_args_list
    self.assertEqual([call.args[0] for call in calls], ['alpha', 'beta', 'alpha', 'beta'])
    state = self.guard.snapshot(self.root)
    self.assertEqual((state['reads'], state['blocks']), (4, 3))

  def test_legacy_last_read_survives_an_intervening_query(self):
    signature = {'query': 'alpha'}
    digest = hashlib.sha256(json.dumps(signature).encode()).hexdigest()
    state = self.guard.snapshot(self.root)
    state.update(last_query=digest, last_read_at=100, reads=1)
    self.guard._save(self.root, state)
    access = self.guard.cli_access(self.root, self.handle)
    with patch.object(self.guard, 'time', wraps=time) as clock:
      clock.time.return_value = 100.5
      access.account('read', {'query': 'beta'})
      clock.time.return_value = 101
      with self.assertRaisesRegex(RuntimeError, 'read limit'):
        access.account('read', signature)
    self.assertEqual(self.guard.snapshot(self.root)['reads'], 2)

  def test_failed_post_and_generation_safe_cleanup(self):
    self.client.upload_attachment.side_effect = ValueError('bad attachment')
    self.assertEqual(self.call('send', '--to', 'owner', '--file', 'fixture'), 1)
    self.assertEqual(self.call('send', '--to', 'owner', '--stdin'), 0)
    old = self.guard.cli_access(self.root, self.handle)
    fresh = self.start()
    with self.assertRaisesRegex(RuntimeError, 'ended'):
      old.account('post')
    self.guard.clear(self.root, old.turn_id)
    self.assertEqual(self.guard.snapshot(self.root)['turn_id'], fresh)
    self.guard.clear(self.root, fresh)
    self.assertIsNone(self.guard.cli_access(self.root, self.handle))

  def test_processes_share_one_private_atomic_reservation(self):
    script = ("from lyralib import store, turnstate; "
              "a=turnstate.cli_access(store.state_root(),'worker'); a.account('post'); a.finish(sent=True)")
    workers = [subprocess.Popen([sys.executable, '-B', '-c', script],
                                cwd=Path(lyra_link.__file__).parent, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE) for _ in range(4)]
    for worker in workers:
      worker.communicate(timeout=30)
    self.assertEqual(sorted(w.returncode for w in workers), [0, 1, 1, 1])
    self.assertEqual(self.guard.snapshot(self.root)['blocks'], 3)
    path = self.root / store.LEGATUS_TURN_FILE
    if os.name == 'nt':
      acl_cmd = ("$a=Get-Acl -LiteralPath $env:TEST_TURN_FILE; "
                 "$s=$a.GetAccessRules($true,$true,[Security.Principal.SecurityIdentifier]); "
                 "if (!$a.AreAccessRulesProtected -or @($s).Count -ne 1 -or "
                 "$s[0].IdentityReference -ne [Security.Principal.WindowsIdentity]::GetCurrent().User) {exit 1}")
      subprocess.run(['powershell.exe', '-NoProfile', '-NonInteractive', '-Command', acl_cmd],
                     env={**os.environ, 'TEST_TURN_FILE': str(path)}, check=True, timeout=20)
    else:
      self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)


  def test_read_limit_and_accepted_read_note(self):
    access = self.guard.cli_access(self.root, self.handle)
    for index in range(4):
      access.account('read', {'query': index})
    with self.assertRaisesRegex(RuntimeError, r'remaining_reads: 0/4 remaining'):
      access.account('read', {'query': 4})
    self.start()
    err = io.StringIO()
    with contextlib.redirect_stderr(err):
      self.assertEqual(self.call('conversations'), 0)
    self.assertIn('read budget 1/4 used (3/4 remaining)', err.getvalue())
    self.assertEqual(self.guard.snapshot(self.root)['reads'], 1)
    for name in ('task-timeline', 'task-get', 'skill', 'ci-status', 'diary'):
      self.assertNotIn(name, lyra_link.TURN_READS)

class ActivityTests(Base):

  def hook(self, event, now):
    return activity.handle_hook(json.dumps({'hook_event_name': event, 'session_id': 's1'}),
                                now=now, pid=SELF)

  def test_cycle_verifies_gate_and_advertises_jump(self):
    self.assertEqual(activity.advertise(SELF)[0], ['queue'])
    self.hook('UserPromptSubmit', time.time() - 5)
    self.assertEqual(activity.gate(SELF)['state'], 'busy')
    self.assertEqual(activity.advertise(SELF)[0], ['queue'])  # not yet verified
    self.hook('Stop', time.time())
    g = activity.gate(SELF)
    self.assertEqual((g['state'], g['verified'], g['cycles']), ('idle', True, 1))
    self.assertEqual(activity.advertise(SELF)[0], ['queue', 'jump'])
    self.assertEqual(activity.advertise(SELF, setting='queue')[0], ['queue'])

  def test_stale_busy_downgrades_to_queue(self):
    t = time.time()
    self.hook('UserPromptSubmit', t - 100)
    self.hook('Stop', t - 90)
    self.hook('UserPromptSubmit', t - 3000)  # missed Stop (for example an interrupt)
    g = activity.gate(SELF, now=t)
    self.assertTrue(g['stale'])
    self.assertEqual(activity.advertise(SELF, now=t)[0], ['queue'])

  def test_idle_prompt_notification_corrects_after_interrupt(self):
    self.hook('UserPromptSubmit', time.time() - 70)
    self.hook('Notification', time.time())
    self.assertEqual(activity.gate(SELF)['state'], 'idle')

  def test_hook_never_raises_on_garbage(self):
    self.assertIsNone(activity.handle_hook('not json', pid=SELF))
    self.assertIsNone(activity.handle_hook('{"hook_event_name": "PreToolUse"}', pid=SELF))

  def test_dead_pid_is_unknown(self):
    self.assertEqual(activity.gate(999999)['state'], 'unknown')

  def transcript(self, mtime):
    path = Path(self.tmp) / 'session.jsonl'
    path.write_text('{}\n', encoding='utf-8')
    os.utime(path, (mtime, mtime))
    return str(path)

  def test_activity_status_reports_hook_state_and_transcript(self):
    t0 = time.time() - 60
    transcript = self.transcript(t0)
    activity.handle_hook(json.dumps({'hook_event_name': 'UserPromptSubmit', 'session_id': 's1',
                                     'transcript_path': transcript}), now=t0, pid=SELF)
    os.utime(transcript, (t0 + 30, t0 + 30))
    st = activity.activity_status(SELF, now=t0 + 40)
    self.assertEqual((st['state'], st['since'], st['turn_started_at']), ('busy', t0, t0))
    self.assertAlmostEqual(st['last_activity_at'], t0 + 30, places=3)
    self.assertNotIn('idle_source', st)
    self.hook('Stop', t0 + 45)
    st = activity.activity_status(SELF, now=t0 + 46)
    self.assertEqual((st['state'], st['idle_source'], st['since']), ('idle', 'stop', t0 + 45))
    self.assertNotIn('turn_started_at', st)
    # i. A repeated idle event refines the source but keeps the idle start time.
    self.hook('Notification', t0 + 48)
    st = activity.activity_status(SELF, now=t0 + 49)
    self.assertEqual((st['state'], st['idle_source'], st['since']), ('idle', 'idle_prompt', t0 + 45))

  def test_transcript_writes_keep_a_long_turn_busy(self):
    t = time.time()
    transcript = self.transcript(t - 3000)
    activity.handle_hook(json.dumps({'hook_event_name': 'UserPromptSubmit', 'transcript_path': transcript}),
                         now=t - 3000, pid=SELF)
    os.utime(transcript, (t - 10, t - 10))
    g = activity.gate(SELF, now=t)
    self.assertEqual((g['state'], g['stale']), ('busy', False))
    os.utime(transcript, (t - 2000, t - 2000))
    self.assertTrue(activity.gate(SELF, now=t)['stale'])
    self.assertEqual(activity.activity_status(SELF, now=t)['state'], 'unknown')

  def test_activity_for_dead_owner_is_unknown(self):
    self.assertEqual(activity.activity_status(999999), {'state': 'unknown'})

  def test_checkin_payload_carries_activity(self):
    self.hook('UserPromptSubmit', time.time() - 5)
    act = daemon.checkin_payload('worker', {}, SELF)['status']['activity']
    self.assertEqual(act['state'], 'busy')
    self.assertTrue({'since', 'last_activity_at', 'turn_started_at'} <= set(act))


class FakeModelClient:
  """Records model acks and catalog reports; `refuse` maps an ack status to the error it raises."""

  def __init__(self, refuse=None):
    self.acks, self.catalogs, self.checkins = [], [], []
    self.refuse = refuse or {}
    self.response = {}
    self.on_ack = None
    self.fail_checkins = []          # errors raised by the next check-ins, in order

  def model_config_ack(self, request_id, status, error=None, model=None, effort=None, timeout=None):
    if status in self.refuse:
      raise self.refuse[status]
    self.acks.append((request_id, status, model, effort, error))
    if self.on_ack:
      self.on_ack(status)
    return {'model_config': {}}

  def model_catalog(self, catalog):
    self.catalogs.append(catalog)
    return {'ok': True}

  def checkin(self, payload):
    self.checkins.append(dict(payload))
    if self.fail_checkins:
      raise self.fail_checkins.pop(0)
    return self.response


class ModelAdapterTests(Base):
  # Fictional models: the adapter itself names none.
  CATALOG = {'hot_switch': True, 'source': 'fixture', 'models': [
    {'id': 'model-a', 'label': 'Model A', 'efforts': ['low', 'high'], 'default_effort': 'low'},
    {'id': 'model-b', 'efforts': []}]}

  def write(self, name, value):
    path = Path(self.tmp) / name
    path.write_text(value if isinstance(value, str) else json.dumps(value), encoding='utf-8')
    return str(path)

  def py(self, code):
    return [sys.executable, '-c', code]

  def test_catalog_comes_only_from_configured_sources(self):
    none = model_adapter.discover_catalog({})
    self.assertEqual({k: v for k, v in none.items() if k != 'updated_at'},
                     {'hot_switch': False, 'models': [], 'source': 'unavailable'})
    path = self.write('catalog.json', self.CATALOG)
    got = model_adapter.discover_catalog({'catalog_file': path})
    self.assertEqual([m['id'] for m in got['models']], ['model-a', 'model-b'])
    self.assertEqual(got['models'][1], {'id': 'model-b', 'label': 'model-b', 'efforts': [],
                                        'default_effort': None, 'description': None})
    self.assertFalse(got['hot_switch'], 'without a switch hook nothing can be switched')
    hook = self.py('pass')
    self.assertTrue(model_adapter.discover_catalog({'catalog_file': path, 'switch_cmd': hook})['hot_switch'])
    cmd = self.py('import json; print(json.dumps(%r))' % ({**self.CATALOG, 'source': None},))
    got = model_adapter.discover_catalog({'catalog_cmd': cmd, 'switch_cmd': hook})
    self.assertEqual((got['source'], got['hot_switch'], len(got['models'])), ('catalog_cmd', True, 2))
    # i. A failing command falls back to the file.
    failing = self.py('import sys; sys.exit(3)')
    self.assertEqual(model_adapter.discover_catalog({'catalog_cmd': failing, 'catalog_file': path})['source'],
                     'fixture')

  def test_bad_sources_fall_back_to_unavailable(self):
    for cfg in ({'catalog_file': str(Path(self.tmp) / 'missing.json')},
                {'catalog_file': self.write('broken.json', '{not json')},
                {'catalog_file': self.write('dup.json', {'models': [{'id': 'm'}, {'id': 'm'}]})},
                {'catalog_file': self.write('many.json', {'models': [{'id': 'm%d' % i} for i in range(65)]})},
                {'catalog_file': self.write('effort.json', {'models': [{'id': 'm', 'efforts': ['a'],
                                                                         'default_effort': 'b'}]})},
                {'catalog_file': self.write('inf.json', '{"updated_at": Infinity}')},
                {'catalog_cmd': self.py('import sys; sys.exit(1)')}, {'catalog_cmd': self.py('print("[]")')},
                {'catalog_cmd': [str(Path(self.tmp) / 'no-such-command')]}):
      self.assertEqual(model_adapter.discover_catalog(cfg)['source'], 'unavailable', cfg)
    with patch.object(model_adapter.subprocess, 'run',
                      side_effect=model_adapter.subprocess.TimeoutExpired('catalog', 20)):
      self.assertEqual(model_adapter.discover_catalog({'catalog_cmd': ['catalog']})['source'], 'unavailable')

  def test_apply_config_runs_the_hook_without_a_shell(self):
    out = Path(self.tmp) / 'env.json'
    dump = ('import json, os, sys; keys = ("LYRA_DESIRED_MODEL", "LYRA_DESIRED_EFFORT", "LYRA_HANDLE"); '
            'json.dump({k: os.environ.get(k) for k in keys}, open(sys.argv[1], "w"))')
    real, seen = model_adapter.subprocess.Popen, []
    def spy(argv, **kwargs):
      seen.append((argv, kwargs))
      return real(argv, **kwargs)
    with patch.object(model_adapter.subprocess, 'Popen', spy):
      got = model_adapter.apply_config({'switch_cmd': self.py(dump) + [str(out)], 'handle': 'worker'},
                                       'model-a', 'high')
    self.assertEqual(got, {'ok': True, 'error': None, 'model': 'model-a', 'effort': 'high'})
    [(argv, kwargs)] = seen                     # the runner, which runs the hook without a shell
    self.assertEqual(argv[:2], [sys.executable, '-B'])
    self.assertFalse(kwargs.get('shell', False))
    self.assertEqual(json.loads(out.read_text(encoding='utf-8')),
                     {'LYRA_DESIRED_MODEL': 'model-a', 'LYRA_DESIRED_EFFORT': 'high', 'LYRA_HANDLE': 'worker'})
    # i. The hook may report what it actually applied; a failure carries its message.
    told = self.py('print(\'{"model": "model-a-2", "effort": "low"}\')')
    self.assertEqual(model_adapter.apply_config({'switch_cmd': told}, 'model-a', None),
                     {'ok': True, 'error': None, 'model': 'model-a-2', 'effort': 'low'})
    fail = self.py('import sys; sys.stderr.write("unknown model\\n"); sys.exit(2)')
    self.assertEqual(model_adapter.apply_config({'switch_cmd': fail}, 'model-z', None),
                     {'ok': False, 'error': 'unknown model', 'model': None, 'effort': None})
    self.assertEqual(model_adapter.apply_config({}, 'model-a', None)['error'], 'no switch_cmd is configured')
    # ii. A string command is split into argv, never handed to a shell.
    marker = Path(self.tmp) / 'shell-ran'
    model_adapter.apply_config({'switch_cmd': f'{sys.executable} -c pass ; touch {marker}'}, 'm', None)
    self.assertFalse(marker.exists())

  OFFERED = {'hot_switch': True, 'source': 'fake', 'models': [
    {'id': 'model-a', 'label': 'Model A', 'efforts': []},
    {'id': 'model-b', 'label': 'Model B', 'efforts': ['low', 'high']}]}

  def control(self, result=None, catalog=None, **kw):
    self.discovered, self.applied = 0, []
    self.offered = catalog or self.OFFERED
    def discover(cfg, **_kw):
      self.discovered += 1
      return {**self.offered, 'updated_at': float(self.discovered)}
    def apply(cfg, model, effort, **opts):
      self.applied.append((cfg['handle'], model, effort))
      if opts.get('on_spawn'):
        opts['on_spawn'](self.gone_pid())       # a runner that has since exited
      if kw.get('during_apply'):
        kw['during_apply']()
      return result or {'ok': True, 'error': None, 'model': model, 'effort': effort}
    return model_adapter.ModelControl('worker', {}, discover=discover, apply=apply,
                                      is_busy=kw.get('is_busy'), turn_lock=kw.get('turn_lock'))

  @staticmethod
  def gone_pid():
    proc = subprocess.Popen([sys.executable, '-c', 'pass'])
    proc.wait()
    return proc.pid

  @staticmethod
  def directive(rid='mc_1', status='queued'):
    return {'model_control': {'refresh_requested_at': None, 'request': {
      'request_id': rid, 'desired_model': 'model-b', 'desired_effort': 'high', 'apply_when': 'turn_end',
      'status': status, 'requested_at': 1.0}}}

  def test_busy_turn_waits_then_applies_once_at_turn_end(self):
    mc, c = self.control(), FakeModelClient()
    mc.after_checkin(c, self.directive(), busy=True, sent_catalog=False)
    mc.after_checkin(c, self.directive(status='pending_turn_end'), busy=True, sent_catalog=False)
    mc.after_checkin(c, self.directive(status='pending_turn_end'), busy=None, sent_catalog=False)
    self.assertEqual(self.applied, [], 'never during a turn or an unknown turn state')
    self.assertEqual([a[1] for a in c.acks], ['pending_turn_end'])
    mc.after_checkin(c, self.directive(status='pending_turn_end'), busy=False, sent_catalog=False)
    self.assertEqual(self.applied, [('worker', 'model-b', 'high')])
    self.assertEqual([a[1] for a in c.acks], ['pending_turn_end', 'applying', 'applied'])
    self.assertEqual(c.acks[-1][2:4], ('model-b', 'high'))
    # i. A late response still listing it re-sends the result and never switches again,
    #    also after a daemon restart (the ledger is on disk).
    mc.after_checkin(c, self.directive(status='applying'), busy=False, sent_catalog=False)
    self.assertEqual((len(self.applied), c.acks[-1][1]), (1, 'applied'))
    mc2, c2 = self.control(), FakeModelClient()
    mc2.after_checkin(c2, self.directive(status='applying'), busy=False, sent_catalog=False)
    self.assertEqual((self.applied, [a[1] for a in c2.acks]), ([], ['applied']))

  def test_refused_or_unreachable_applying_ack_never_switches(self):
    mc = self.control()
    c = FakeModelClient(refuse={'applying': LyraError(409, 'invalid_transition', 'cancelled')})
    mc.after_checkin(c, self.directive(), busy=False, sent_catalog=False)
    c.refuse = {}
    mc.after_checkin(c, self.directive(), busy=False, sent_catalog=False)
    self.assertEqual(self.applied, [], 'a cancelled or replaced request is dropped for good')
    c = FakeModelClient(refuse={'applying': LyraError(0, 'unreachable', 'down')})
    mc.after_checkin(c, self.directive('mc_2'), busy=False, sent_catalog=False)
    self.assertEqual(self.applied, [])
    c.refuse = {}
    mc.after_checkin(c, self.directive('mc_2'), busy=False, sent_catalog=False)
    self.assertEqual(self.applied, [('worker', 'model-b', 'high')])
    mc = self.control(result={'ok': False, 'error': 'hook failed', 'model': None, 'effort': None})
    mc.after_checkin(c, self.directive('mc_3'), busy=False, sent_catalog=False)
    self.assertEqual(c.acks[-1], ('mc_3', 'failed', None, None, 'hook failed'))

  def test_catalog_is_reported_once_and_rediscovered_on_refresh(self):
    mc, c = self.control(), FakeModelClient()
    self.assertEqual(self.discovered, 1)
    self.assertIn('model_catalog', mc.decorate({}))
    self.assertIn('model_catalog', mc.decorate({}), 'kept until a check-in carrying it succeeds')
    mc.after_checkin(c, {}, busy=False, sent_catalog=True)
    self.assertNotIn('model_catalog', mc.decorate({}))
    refresh = {'model_control': {'request': None, 'refresh_requested_at': 50.0}}
    mc.after_checkin(c, refresh, busy=False, sent_catalog=False)
    mc.after_checkin(c, refresh, busy=False, sent_catalog=False)
    self.assertEqual((self.discovered, len(c.catalogs)), (2, 1))
    # i. Periodic rediscovery resends only a changed catalog; a refused one becomes unavailable.
    with patch.object(model_adapter, 'REDISCOVER_SEC', 0):
      self.assertNotIn('model_catalog', mc.decorate({}))
    self.assertEqual(self.discovered, 3)
    mc.catalog_rejected()
    self.assertEqual(mc.decorate({})['model_catalog']['source'], 'unavailable')

  def prompt_hook(self, event='UserPromptSubmit'):
    return activity.handle_hook(json.dumps({'hook_event_name': event, 'session_id': 's1'}), pid=SELF)

  def test_turn_admission_and_switching_are_mutually_exclusive(self):
    lock = lambda: activity.turn_lock(SELF)
    # i. While a prompt is being admitted (the lock is held), nothing is acked or switched.
    with activity.turn_lock(SELF) as held:
      self.assertTrue(held)
      mc, c = self.control(turn_lock=lock, is_busy=lambda: False), FakeModelClient()
      mc.after_checkin(c, self.directive('mc_t1'), busy=False, sent_catalog=False)
      self.assertEqual((self.applied, [a[1] for a in c.acks]), ([], ['applying']))
    # ii. A turn that started after the idle sample stops the switch before the hook runs.
    self.prompt_hook()
    mc, c = self.control(turn_lock=lock, is_busy=lambda: activity.turn_running(SELF)), FakeModelClient()
    mc.after_checkin(c, self.directive('mc_t2'), busy=False, sent_catalog=False)
    self.assertEqual((self.applied, [a[1] for a in c.acks]), ([], ['applying']))
    # iii. A prompt submitted while the switch runs waits for it to finish, then starts its turn.
    self.prompt_hook('Stop')
    order, threads = [], []
    def submit():
      self.prompt_hook()
      order.append('turn admitted')
    def during_apply():
      t = threading.Thread(target=submit)
      t.start()
      threads.append(t)
      time.sleep(0.3)
      order.append('switch finished')
    mc, c = self.control(turn_lock=lock, is_busy=lambda: activity.turn_running(SELF),
                         during_apply=during_apply), FakeModelClient()
    mc.after_checkin(c, self.directive('mc_t3'), busy=False, sent_catalog=False)
    threads[0].join(10)
    self.assertEqual(order, ['switch finished', 'turn admitted'])
    self.assertEqual([a[1] for a in c.acks], ['applying', 'applied'])
    self.assertEqual(activity.gate(SELF)['state'], 'busy')
    # iv. A lock that is never released cannot stall a prompt: after the wait it proceeds.
    with patch.object(activity, 'TURN_LOCK_WAIT_SEC', 0.2), activity.turn_lock(SELF):
      started = time.monotonic()
      self.assertEqual(self.prompt_hook()['state'], 'busy')
      self.assertLess(time.monotonic() - started, 5)

  def test_a_withdrawn_choice_is_never_switched(self):
    first = self.OFFERED['models'][0]
    for i, offered in enumerate(({**self.OFFERED, 'hot_switch': False},
                                 {**self.OFFERED, 'models': [first]},
                                 {**self.OFFERED, 'models': [first, {'id': 'model-b', 'efforts': ['low']}]})):
      mc, c = self.control(), FakeModelClient()
      mc.after_checkin(c, {}, busy=False, sent_catalog=True)          # the full catalog was reported
      self.offered = offered                                             # then the session withdrew it
      rid = f'mc_w{i}'
      mc.after_checkin(c, self.directive(rid), busy=False, sent_catalog=False)
      self.assertEqual(self.applied, [], offered)
      self.assertEqual([a[1] for a in c.acks], ['applying', 'failed'])
      self.assertTrue(c.acks[-1][4].startswith('withdrawn: '), c.acks[-1])
      self.assertEqual(store.read_json(model_adapter.ledger_path('worker'))[rid]['status'], 'failed')
      self.assertEqual(mc.decorate({})['model_catalog']['models'], offered['models'], 'reported too')
    # Model-only request (effort_explicit=False) is NOT withdrawn when target drops preferred effort
    # but remains offered with other efforts.
    mc, c = self.control(), FakeModelClient()
    mc.after_checkin(c, {}, busy=False, sent_catalog=True)
    self.offered = {**self.OFFERED, 'models': [first, {'id': 'model-b', 'efforts': ['low']}]}
    imp = self.directive('mc_w_imp')
    imp['model_control']['request']['effort_explicit'] = False
    mc.after_checkin(c, imp, busy=False, sent_catalog=False)
    self.assertEqual(self.applied, [('worker', 'model-b', None)])
    self.assertEqual([a[1] for a in c.acks], ['applying', 'applied'])

  def test_a_started_switch_is_never_repeated(self):
    def killed():
      raise KeyboardInterrupt('daemon killed during the switch')
    # i. A crash between the side effect and saving its result leaves the ledger at applying;
    #    after a restart it is settled from what the session reports, and never run again.
    for rid, reported, status in (('mc_r1', {'model': 'Model B', 'effort': 'high'}, 'applied'),
                                  ('mc_r2', {'model': 'Model A', 'effort': None}, 'failed')):
      mc, c = self.control(during_apply=killed), FakeModelClient()
      with self.assertRaises(KeyboardInterrupt):
        mc.after_checkin(c, self.directive(rid), busy=False, sent_catalog=False)
      self.assertEqual(len(self.applied), 1)
      self.assertEqual(store.read_json(model_adapter.ledger_path('worker'))[rid]['status'], 'applying')
      mc, c = self.control(), FakeModelClient()
      mc.after_checkin(c, self.directive(rid, status='applying'), busy=False, sent_catalog=False, reported=reported)
      self.assertEqual(self.applied, [])
      self.assertEqual(c.acks[0][:2], (rid, status))
    self.assertEqual(c.acks[0][4][:13], 'interrupted: ')
    # ii. Crash recovery for a model-only fallback (e.g. desired High resolved to B/On via on_target):
    #     matching the resolved target_id and effort settles as applied (not failed: interrupted),
    #     while an explicit request whose target differs still fails as interrupted.
    def fallback_apply_then_crash(cfg, model, effort, **kw):
      kw['on_spawn'](self.gone_pid())
      kw['on_target']('model-b:default', 'On')
      raise KeyboardInterrupt('stopped before final ledger write')
    mc_t = model_adapter.ModelControl(
      'worker', {}, discover=lambda *_a, **_k: self.OFFERED, apply=fallback_apply_then_crash,
      require_target_id=True,
    )
    c_t = FakeModelClient()
    imp_req = self.directive('mc_fb_ok')
    imp_req['model_control']['request']['effort_explicit'] = False
    with self.assertRaises(KeyboardInterrupt):
      mc_t.after_checkin(c_t, imp_req, busy=False, sent_catalog=False)
    mc_t2 = model_adapter.ModelControl(
      'worker', {}, discover=lambda *_a, **_k: self.OFFERED, apply=lambda *_a, **_k: {'ok': True},
      require_target_id=True,
    )
    c_t2 = FakeModelClient()
    imp_rec = self.directive('mc_fb_ok', status='applying')
    imp_rec['model_control']['request']['effort_explicit'] = False
    mc_t2.after_checkin(c_t2, imp_rec, busy=False, sent_catalog=False,
                        reported={'attached': True, 'model': 'model-b', 'effort': 'On', 'target_id': 'model-b:default'})
    self.assertEqual(c_t2.acks[0][:4], ('mc_fb_ok', 'applied', 'model-b', 'On'))
    # ii-b. A 1-arg on_target(raw_id) callback does NOT write resolved_effort=None; an explicit
    #       B/Default request interrupted when the child actually ran B/On (same raw target_id
    #       'model-b:default') must settle as failed: interrupted, never applied.
    def onearg_explicit_crash(cfg, model, effort, **kw):
      kw['on_spawn'](self.gone_pid())
      kw['on_target']('model-b:default')
      raise KeyboardInterrupt('stopped before final ledger write')
    cat_def = {'hot_switch': True, 'source': 'fake', 'models': [
      {'id': 'model-b', 'label': 'Model B', 'efforts': ['Off', 'Default', 'On']}]}
    mc_e = model_adapter.ModelControl(
      'worker', {}, discover=lambda *_a, **_k: cat_def, apply=onearg_explicit_crash,
      require_target_id=True,
    )
    c_e = FakeModelClient()
    exp_req = {'model_control': {'refresh_requested_at': None, 'request': {
      'request_id': 'mc_exp_def', 'desired_model': 'model-b', 'desired_effort': 'Default',
      'effort_explicit': True, 'apply_when': 'turn_end', 'status': 'queued', 'requested_at': 1.0}}}
    with self.assertRaises(KeyboardInterrupt):
      mc_e.after_checkin(c_e, exp_req, busy=False, sent_catalog=False)
    self.assertNotIn('resolved_effort', store.read_json(model_adapter.ledger_path('worker'))['mc_exp_def'])
    mc_e2 = model_adapter.ModelControl(
      'worker', {}, discover=lambda *_a, **_k: cat_def, apply=lambda *_a, **_k: {'ok': True},
      require_target_id=True,
    )
    c_e2 = FakeModelClient()
    exp_rec = {'model_control': {'refresh_requested_at': None, 'request': {
      'request_id': 'mc_exp_def', 'desired_model': 'model-b', 'desired_effort': 'Default',
      'effort_explicit': True, 'apply_when': 'turn_end', 'status': 'applying', 'requested_at': 1.0}}}
    mc_e2.after_checkin(c_e2, exp_rec, busy=False, sent_catalog=False,
                        reported={'attached': True, 'model': 'model-b', 'effort': 'On', 'target_id': 'model-b:default'})
    self.assertEqual(c_e2.acks[0][:2], ('mc_exp_def', 'failed'))
    self.assertTrue(c_e2.acks[0][4].startswith('interrupted: '))
    # ii-c. A verified null from 2-arg on_target('model-b', None) is NOT a wildcard: if the live
    #       child is actually at model-b/On (reusing raw target_id 'model-b'), recovery fails as
    #       interrupted; only live model-b/None reconciles as applied.
    def verified_null_crash(cfg, model, effort, **kw):
      kw['on_spawn'](self.gone_pid())
      kw['on_target']('model-b', None)
      raise KeyboardInterrupt('stopped before final ledger write')
    for rid_vn, live_effort, want_status in (('mc_vnull_bad', 'On', 'failed'),
                                             ('mc_vnull_ok', None, 'applied')):
      mc_v = model_adapter.ModelControl(
        'worker', {}, discover=lambda *_a, **_k: cat_def, apply=verified_null_crash,
        require_target_id=True,
      )
      c_v = FakeModelClient()
      v_req = {'model_control': {'refresh_requested_at': None, 'request': {
        'request_id': rid_vn, 'desired_model': 'model-b', 'desired_effort': None,
        'effort_explicit': False, 'apply_when': 'turn_end', 'status': 'queued', 'requested_at': 1.0}}}
      with self.assertRaises(KeyboardInterrupt):
        mc_v.after_checkin(c_v, v_req, busy=False, sent_catalog=False)
      self.assertIsNone(store.read_json(model_adapter.ledger_path('worker'))[rid_vn]['resolved_effort'])
      mc_v2 = model_adapter.ModelControl(
        'worker', {}, discover=lambda *_a, **_k: cat_def, apply=lambda *_a, **_k: {'ok': True},
        require_target_id=True,
      )
      c_v2 = FakeModelClient()
      v_rec = {'model_control': {'refresh_requested_at': None, 'request': {
        'request_id': rid_vn, 'desired_model': 'model-b', 'desired_effort': None,
        'effort_explicit': False, 'apply_when': 'turn_end', 'status': 'applying', 'requested_at': 1.0}}}
      mc_v2.after_checkin(c_v2, v_rec, busy=False, sent_catalog=False,
                          reported={'attached': True, 'model': 'model-b', 'effort': live_effort, 'target_id': 'model-b'})
      self.assertEqual(c_v2.acks[0][:2], (rid_vn, want_status), rid_vn)
    # iii. The hook learns its request id, and output in any encoding never raises.
    out = Path(self.tmp) / 'rid.txt'
    hook = self.py('import os, sys; open(sys.argv[1], "w").write(os.environ["LYRA_REQUEST_ID"])') + [str(out)]
    self.assertTrue(model_adapter.apply_config({'switch_cmd': hook}, 'model-a', None, request_id='mc_r3')['ok'])
    self.assertEqual(out.read_text(encoding='utf-8'), 'mc_r3')
    noisy = self.py('import sys; sys.stdout.buffer.write(b"\\xff\\xfe"); sys.stderr.buffer.write(b"bad \\xc3\\x28"); '
                    'sys.exit(1)')
    got = model_adapter.apply_config({'switch_cmd': noisy}, 'model-a', None)
    self.assertEqual((got['ok'], got['error']), (False, 'bad �('))
    quiet = self.py('import sys; sys.stdout.buffer.write(b"\\xff not json")')
    self.assertEqual(model_adapter.apply_config({'switch_cmd': quiet}, 'model-a', 'low'),
                     {'ok': True, 'error': None, 'model': 'model-a', 'effort': 'low'})
    listing = self.py('import sys; sys.stdout.buffer.write(b\'{"models": [{"id": "m\\xff"}]}\')')
    self.assertEqual(model_adapter.discover_catalog({'catalog_cmd': listing})['models'][0]['id'], 'm�')

  def test_a_refused_catalog_never_blocks_presence(self):
    store.write_json(store.link_path('worker'), {'status': 'linked', 'claude_pid': SELF})
    cfg = {'catalog_file': self.write('catalog.json', self.OFFERED), 'switch_cmd': self.py('pass'), 'modes': 'queue'}
    for err in (LyraError(413, 'body_too_large', 'too big'), LyraError(422, 'bad_model_catalog', 'no'),
                LyraError(0, 'unreachable', 'connection reset mid-body')):
      c = FakeModelClient()
      c.fail_checkins = [err]
      with patch.object(daemon, 'client_for', return_value=(c, cfg, {})):
        daemon.run('worker', once=True)
      self.assertEqual(len(c.checkins), 2, err)
      self.assertIn('model_catalog', c.checkins[0])
      self.assertNotIn('model_catalog', c.checkins[1], 'the plain heartbeat goes at once')
    # i. The next check-in reports the safe unavailable catalog instead of retrying the refused one.
    mc, c = self.control(), FakeModelClient()
    c.fail_checkins = [LyraError(413, 'body_too_large', 'too big')]
    payload = mc.decorate({'status': {}})
    daemon.checkin_once(c, payload, mc, lambda msg: None)
    mc.after_checkin(c, {}, busy=False, sent_catalog='model_catalog' in payload)
    self.assertEqual(mc.decorate({})['model_catalog']['source'], 'unavailable')
    # ii. A server that is down for both attempts raises; the real catalog stays pending.
    mc, c = self.control(), FakeModelClient()
    c.fail_checkins = [LyraError(0, 'unreachable', 'down'), LyraError(0, 'unreachable', 'down')]
    with self.assertRaises(LyraError):
      daemon.checkin_once(c, mc.decorate({}), mc, lambda msg: None)
    self.assertEqual(mc.decorate({})['model_catalog']['source'], 'fake')
    # iii. A revoked credential is never retried.
    c = FakeModelClient()
    c.fail_checkins = [LyraError(401, 'bad_token', 'revoked')]
    with self.assertRaises(LyraError):
      daemon.checkin_once(c, mc.decorate({}), mc, lambda msg: None)
    self.assertEqual(len(c.checkins), 1)

  def test_the_turn_gate_locks_on_windows_too(self):
    class FakeMsvcrt:
      """msvcrt.locking semantics: one exclusive byte-range lock per file, any handle."""
      LK_NBLCK, LK_UNLCK = 2, 0
      def __init__(self):
        self.locked = {}
      def locking(self, fd, mode, nbytes):
        key = os.fstat(fd).st_ino
        if mode == self.LK_NBLCK:
          if self.locked.get(key) not in (None, fd):
            raise OSError(13, 'Permission denied')
          self.locked[key] = fd
        elif self.locked.get(key) == fd:
          del self.locked[key]
    with patch.object(activity, 'fcntl', None), patch.object(activity, 'msvcrt', FakeMsvcrt()):
      self.assertTrue(activity.locking_supported())
      with activity.turn_lock(SELF) as first:
        with activity.turn_lock(SELF) as second:
          self.assertEqual((first.held, second.held), (True, False))
      with activity.turn_lock(SELF) as again:
        self.assertTrue(again)
      # i. A prompt arriving while the 'applying' ack is in flight stops the switch.
      mc, c = self.control(turn_lock=lambda: activity.turn_lock(SELF),
                           is_busy=lambda: activity.turn_running(SELF)), FakeModelClient()
      self.prompt_hook('Stop')
      c.on_ack = lambda status: status == 'applying' and self.prompt_hook()
      mc.after_checkin(c, self.directive('mc_win'), busy=False, sent_catalog=False)
      self.assertEqual((self.applied, [a[1] for a in c.acks]), ([], ['applying']))
    # ii. With no locking at all the session never offers hot switching.
    with patch.object(activity, 'fcntl', None), patch.object(activity, 'msvcrt', None):
      self.assertFalse(activity.locking_supported())
      with activity.turn_lock(SELF) as none:
        self.assertIsNone(none.held)
      path = self.write('catalog.json', self.OFFERED)
      self.assertFalse(model_adapter.discover_catalog({'catalog_file': path, 'switch_cmd': self.py('pass')})
                       ['hot_switch'])

  def test_a_withdrawal_after_applying_still_runs_nothing(self):
    mc, c = self.control(turn_lock=lambda: activity.turn_lock(SELF)), FakeModelClient()
    mc.after_checkin(c, {}, busy=False, sent_catalog=True)
    def withdraw(status):
      if status == 'applying':                # accepted, and only then the session withdraws it
        self.offered = {**self.OFFERED, 'hot_switch': False}
    c.on_ack = withdraw
    mc.after_checkin(c, self.directive('mc_late'), busy=False, sent_catalog=False)
    self.assertEqual(self.applied, [])
    self.assertEqual([a[1] for a in c.acks], ['applying', 'failed'])
    self.assertEqual(mc.ledger()['mc_late']['status'], 'failed')
    self.assertFalse(mc.decorate({})['model_catalog']['hot_switch'], 'the withdrawal is reported too')

  def test_two_controllers_of_one_handle_never_switch_twice(self):
    lock = lambda: activity.turn_lock(SELF)
    first, second = self.control(turn_lock=lock), None
    second = model_adapter.ModelControl('worker', {}, discover=first._discover, apply=first._apply, turn_lock=lock)
    c1 = FakeModelClient(refuse={'applied': LyraError(0, 'unreachable', 'lost')})
    c2 = FakeModelClient()
    # i. While the first one switches (holding the lock), the second one gets the same request.
    first._apply = (lambda real: lambda *a, **kw: (second.after_checkin(c2, self.directive('mc_two', 'applying'),
                                                                        busy=False, sent_catalog=False),
                                                  real(*a, **kw))[1])(first._apply)
    first.after_checkin(c1, self.directive('mc_two'), busy=False, sent_catalog=False)
    self.assertEqual(len(self.applied), 1)
    # ii. The first one's final ack was lost; the second one only re-sends the recorded result.
    second.after_checkin(c2, self.directive('mc_two', 'applying'), busy=False, sent_catalog=False)
    self.assertEqual(len(self.applied), 1)
    self.assertEqual(c2.acks[-1][:2], ('mc_two', 'applied'))

  @unittest.skipUnless(os.name == 'posix', 'kills the daemon with SIGKILL')
  def test_a_killed_daemon_leaves_no_untracked_switch(self):
    import signal
    marker = Path(self.tmp) / 'switched.txt'
    slow = self.py('import sys, time; time.sleep(1.5); open(sys.argv[1], "a").write("x")') + [str(marker)]
    cfg = {'catalog_file': self.write('catalog.json', self.OFFERED), 'switch_cmd': slow}
    script = Path(self.tmp) / 'controller.py'
    script.write_text(
      'import json, os, sys\n'
      f'sys.path.insert(0, {str(Path(__file__).resolve().parent)!r})\n'
      'from lyralib import activity, model_adapter\n'
      'class Client:\n'
      '  def model_config_ack(self, *args, **kwargs):\n'
      '    return {}\n'
      f'mc = model_adapter.ModelControl("worker", {cfg!r}, turn_lock=lambda: activity.turn_lock({SELF}))\n'
      f'mc.after_checkin(Client(), {self.directive("mc_kill")!r}, busy=False, sent_catalog=False)\n',
      encoding='utf-8')
    proc = subprocess.Popen([sys.executable, '-B', str(script)], env=dict(os.environ))
    ledger = model_adapter.ledger_path('worker')
    deadline = time.time() + 15
    claim = {}
    while time.time() < deadline:
      claim = (store.read_json(ledger) or {}).get('mc_kill') or {}
      if claim.get('runner_pid') and claim.get('hook_pid_path') and Path(claim['hook_pid_path']).exists():
        break
      time.sleep(0.02)
    self.assertTrue(claim.get('runner_pid') and claim.get('hook_pid_path') and Path(claim['hook_pid_path']).exists(),
                    claim)
    os.kill(proc.pid, signal.SIGKILL)         # the daemon dies mid-switch; its runner survives
    proc.wait()
    self.assertFalse(marker.exists())
    # i. A new prompt waits for the surviving switch instead of starting beside it.
    store.write_json(store.link_path('worker'), {'status': 'linked', 'claude_pid': SELF})
    self.prompt_hook()
    self.assertEqual(marker.read_text(encoding='utf-8'), 'x')
    self.assertFalse(model_adapter.runner_alive(claim))
    # ii. Recovery reads the runner's exact result; the hook never runs again.
    mc, c = self.control(turn_lock=lambda: activity.turn_lock(SELF)), FakeModelClient()
    mc.after_checkin(c, self.directive('mc_kill', 'applying'), busy=False, sent_catalog=False)
    self.assertEqual(c.acks, [('mc_kill', 'applied', 'model-b', 'high', None)])
    self.assertEqual((self.applied, marker.read_text(encoding='utf-8')), ([], 'x'))
    self.assertFalse(Path(claim['result_path']).exists())

  def test_turn_admission_waits_for_a_recorded_live_runner(self):
    # Windows cannot hand the lock to a runner, so the claim's live runner is waited for.
    runner = subprocess.Popen(self.py('import time; time.sleep(1.0)'))
    reaper = threading.Thread(target=runner.wait, daemon=True)   # as a daemon or init would
    reaper.start()
    store.write_json(store.creds_path('worker'), {'token': 'test'})      # a joined handle
    store.write_json(store.link_path('worker'), {'status': 'linked', 'claude_pid': SELF})
    store.write_json(model_adapter.ledger_path('worker'), {'mc_live': {
      'status': 'applying', 'runner_pid': runner.pid, 'started_at': time.time(), 'at': time.time()}})
    self.assertTrue(model_adapter.switch_running('worker'))
    started = time.monotonic()
    self.prompt_hook()
    waited = time.monotonic() - started
    reaper.join(5)
    self.assertGreater(waited, 0.5)
    self.assertLess(waited, 10)
    self.assertEqual(activity.gate(SELF)['state'], 'busy')
    # i. A stale claim (past the runner's time limit) is never waited for.
    store.write_json(model_adapter.ledger_path('worker'), {'mc_old': {
      'status': 'applying', 'runner_pid': os.getpid(), 'started_at': time.time() - 3600}})
    self.assertFalse(model_adapter.switch_running('worker'))

  def slow_switch(self, marker, seconds=1.5):
    return self.py(f'import sys, time; time.sleep({seconds}); open(sys.argv[1], "a").write("x")') + [str(marker)]

  @unittest.skipUnless(os.name == 'posix', 'kills the controller with os._exit right after the runner starts')
  def test_a_controller_lost_before_recording_its_runner_never_starts_the_hook(self):
    marker = Path(self.tmp) / 'switched.txt'
    cfg = {'catalog_file': self.write('catalog.json', self.OFFERED), 'switch_cmd': self.slow_switch(marker, 0.2)}
    script = Path(self.tmp) / 'controller.py'
    script.write_text(
      'import os, sys\n'
      f'sys.path.insert(0, {str(Path(__file__).resolve().parent)!r})\n'
      'from lyralib import activity, model_adapter\n'
      'model_adapter.CONFIRM_SEC = 1.0\n'
      'real = model_adapter.apply_config\n'
      'def dying(*args, **kwargs):\n'
      '  kwargs["on_spawn"] = lambda pid: os._exit(9)   # stopped right after Popen\n'
      '  return real(*args, **kwargs)\n'
      'class Client:\n'
      '  def model_config_ack(self, *args, **kwargs):\n'
      '    return {}\n'
      f'mc = model_adapter.ModelControl("worker", {cfg!r}, apply=dying, turn_lock=lambda: activity.turn_lock({SELF}))\n'
      f'mc.after_checkin(Client(), {self.directive("mc_lost")!r}, busy=False, sent_catalog=False)\n',
      encoding='utf-8')
    proc = subprocess.Popen([sys.executable, '-B', str(script)], env=dict(os.environ))
    self.assertEqual(proc.wait(30), 9)
    claim = model_adapter.ModelControl('worker', {}, discover=lambda cfg, **kw: model_adapter.unavailable()) \
      .ledger()['mc_lost']
    self.assertEqual(claim['status'], 'applying')
    self.assertNotIn('runner_pid', claim)
    self.assertTrue(claim['result_path'], 'the claim names its result file before the runner starts')
    # i. The unconfirmed runner gives up without the hook; a prompt waits for it on the way.
    self.prompt_hook()
    time.sleep(0.5)
    self.assertFalse(marker.exists())
    self.assertFalse(store.read_json(claim['result_path'])['started'])
    # ii. Recovery settles it from that exact result, without running the hook.
    mc, c = self.control(turn_lock=lambda: activity.turn_lock(SELF)), FakeModelClient()
    mc.after_checkin(c, self.directive('mc_lost', 'applying'), busy=False, sent_catalog=False)
    self.assertEqual(c.acks[0][:2], ('mc_lost', 'failed'))
    self.assertIn('never confirmed', c.acks[0][4])
    self.assertFalse(marker.exists())

  def test_a_failed_runner_record_stops_the_switch_before_the_hook(self):
    marker = Path(self.tmp) / 'switched.txt'
    cfg = {'switch_cmd': self.slow_switch(marker, 0.2)}
    mc = model_adapter.ModelControl('worker', cfg, discover=lambda cfg, **kw: dict(self.OFFERED),
                                    turn_lock=lambda: activity.turn_lock(SELF))
    real = mc._remember
    def flaky(rid, record):
      if record.get('runner_pid'):
        raise OSError(28, 'No space left on device')
      return real(rid, record)
    mc._remember = flaky
    c = FakeModelClient()
    mc.after_checkin(c, self.directive('mc_nospace'), busy=False, sent_catalog=False)
    self.assertEqual([a[1] for a in c.acks], ['applying', 'failed'])
    self.assertIn('switch not started', c.acks[-1][4])
    started = time.monotonic()
    self.prompt_hook()                        # nothing holds the turn gate any more
    self.assertLess(time.monotonic() - started, 2)
    time.sleep(0.6)
    self.assertFalse(marker.exists(), 'the hook never ran, not even during the next turn')

  @unittest.skipUnless(os.name == 'posix', 'the runner inherits the lock only on POSIX')
  def test_unwinding_after_the_handoff_keeps_the_runner_lock(self):
    marker = Path(self.tmp) / 'switched.txt'
    cfg = {'switch_cmd': self.slow_switch(marker)}
    mc = model_adapter.ModelControl('worker', cfg, discover=lambda cfg, **kw: dict(self.OFFERED),
                                    turn_lock=lambda: activity.turn_lock(SELF))
    started = []
    real_popen = subprocess.Popen
    class TrackedPopen(real_popen):
      def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        started.append(self)
    real_wait = real_popen.wait
    def interrupted(proc, timeout=None):
      if timeout == model_adapter.SWITCH_TIMEOUT_SEC + model_adapter.RUNNER_GRACE_SEC:
        raise KeyboardInterrupt('controller stopped while the hook runs')
      return real_wait(proc, timeout)
    with patch.object(subprocess, 'Popen', TrackedPopen), patch.object(real_popen, 'wait', interrupted):
      with self.assertRaises(KeyboardInterrupt):
        mc.after_checkin(FakeModelClient(), self.directive('mc_unwind'), busy=False, sent_catalog=False)
    self.assertFalse(marker.exists())
    # i. The parent only closed its descriptor: the runner still holds the gate, so a prompt waits.
    self.prompt_hook()
    self.assertEqual(marker.read_text(encoding='utf-8'), 'x')
    for proc in started:
      try:
        proc.wait(timeout=10)
      except Exception:
        try:
          proc.kill()
          proc.wait(timeout=5)
        except Exception:
          pass

  def test_a_replacement_request_never_overtakes_a_running_switch(self):
    result = Path(self.tmp) / 'mc_A.result'
    runner = subprocess.Popen(self.py(
      'import json, sys, time; time.sleep(1.0); '
      'json.dump({"started": True, "timed_out": False, "returncode": 0, "stdout": "", "stderr": ""}, '
      'open(sys.argv[1], "w"))') + [str(result)])
    reaper = threading.Thread(target=runner.wait, daemon=True)
    reaper.start()
    store.write_json(model_adapter.ledger_path('worker'), {'mc_A': {
      'status': 'applying', 'model': 'model-b', 'effort': 'low', 'started_at': time.time(), 'at': time.time(),
      'runner_pid': runner.pid, 'result_path': str(result)}})
    mc, c = self.control(turn_lock=lambda: activity.turn_lock(SELF)), FakeModelClient()
    mc.after_checkin(c, self.directive('mc_B'), busy=False, sent_catalog=False)
    self.assertEqual((self.applied, c.acks), ([], []), 'B waits while A is still switching')
    reaper.join(10)
    finished_a = result.stat().st_mtime
    mc.after_checkin(c, self.directive('mc_B'), busy=False, sent_catalog=False)
    self.assertEqual([a[:2] for a in c.acks], [('mc_A', 'applied'), ('mc_B', 'applying'), ('mc_B', 'applied')])
    self.assertEqual(self.applied, [('worker', 'model-b', 'high')])
    self.assertGreaterEqual(mc.ledger()['mc_B']['at'], finished_a)

  @unittest.skipUnless(os.name == 'posix', 'the stalled fake runner uses a POSIX session')
  def test_the_watchdog_stops_a_stalled_runner_and_its_hook(self):
    fake = Path(self.tmp) / 'stalled_runner.py'
    fake.write_text(
      'import json, os, subprocess, sys, time\n'
      'spec = json.load(open(sys.argv[1]))\n'
      'while not os.path.exists(spec["confirm_path"]):\n'
      '  time.sleep(0.02)\n'
      'hook = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], start_new_session=True)\n'
      'json.dump({"pid": hook.pid, "pgid": hook.pid, "group": True}, open(spec["hook_pid_path"], "w"))\n'
      'time.sleep(60)                     # stalls: never enforces its own time limit\n', encoding='utf-8')
    seen = {}
    real_kill = model_adapter.kill_hook
    def spy(claim, started=None, then=None, **kw):
      seen['pid'] = (store.read_json(claim.get('hook_pid')) or {}).get('pid')
      return real_kill(claim, started, then, **kw)
    with patch.object(model_adapter, 'RUNNER', fake), patch.object(model_adapter, 'SWITCH_TIMEOUT_SEC', 1), \
        patch.object(model_adapter, 'RUNNER_GRACE_SEC', 0.5), patch.object(model_adapter, 'kill_hook', spy):
      started = time.monotonic()
      with activity.turn_lock(SELF) as gate:
        got = model_adapter.apply_config({'switch_cmd': self.py('pass')}, 'model-a', None, request_id='mc_stall',
                                         gate=gate)
      self.assertLess(time.monotonic() - started, 10)
    self.assertEqual((got['ok'], got['error']), (False, 'switch runner stalled; it and its hook were stopped'))
    self.assertTrue(seen.get('pid'))
    deadline = time.time() + 5
    while procwatch.is_alive(seen['pid']) and time.time() < deadline:
      time.sleep(0.05)
    self.assertFalse(procwatch.is_alive(seen['pid']), 'the hook tree is gone before the gate is released')

  def test_a_runner_killed_mid_switch_never_lets_its_hook_switch_late(self):
    import signal
    kill = getattr(signal, 'SIGKILL', signal.SIGTERM)          # TerminateProcess on Windows
    hook_code = ('import os, sys, time\n'
                 'runtime, release, early = sys.argv[1], sys.argv[2], sys.argv[3] == "1"\n'
                 'def switch():\n'
                 '  open(runtime, "w").write(os.environ["LYRA_DESIRED_MODEL"])\n'
                 'if early:\n'
                 '  switch()\n'
                 'while not os.path.exists(release):\n'
                 '  time.sleep(0.02)\n'
                 'if not early:\n'
                 '  switch()\n')
    # i. Blocked before it switches: failed, and still model-a after the next prompt.
    # ii. Switched to model-b before the runner died: applied, never a false failed.
    for early, expected, final in ((False, 'failed', 'model-a'), (True, 'applied', 'model-b')):
      runtime = Path(self.tmp) / f'runtime-{int(early)}.txt'
      runtime.write_text('model-a', encoding='utf-8')
      release = Path(self.tmp) / f'release-{int(early)}'
      hook = self.py(hook_code) + [str(runtime), str(release), '1' if early else '0']
      mc = model_adapter.ModelControl(
        'worker', {'switch_cmd': hook}, discover=lambda cfg, **kw: dict(self.OFFERED),
        turn_lock=lambda: activity.turn_lock(SELF),
        current_status=lambda: {'model': runtime.read_text(encoding='utf-8').strip(), 'effort': 'high'})
      c, rid = FakeModelClient(), f'mc_runner_{int(early)}'
      worker = threading.Thread(target=mc.after_checkin, args=(c, self.directive(rid)),
                                kwargs={'busy': False, 'sent_catalog': False})
      worker.start()
      claim, hook_pid, deadline = {}, None, time.time() + 15
      while time.time() < deadline:
        claim = mc.ledger().get(rid) or {}
        rec = store.read_json(claim['hook_pid_path']) if claim.get('hook_pid_path') else None
        hook_pid = rec.get('pid') if isinstance(rec, dict) else None
        switched = runtime.read_text(encoding='utf-8').strip() == 'model-b'
        if claim.get('runner_pid') and hook_pid and procwatch.is_alive(hook_pid) and switched == early:
          break
        time.sleep(0.02)
      self.assertTrue(claim.get('runner_pid') and hook_pid, claim)
      os.kill(claim['runner_pid'], kill)                       # only the runner dies; the controller lives
      worker.join(20)
      self.assertFalse(worker.is_alive())
      self.assertEqual([a[1] for a in c.acks], ['applying', expected])
      if not early:
        self.assertEqual(c.acks[-1][4], 'interrupted: switch runner exited without a result; it and its hook were stopped')
      self.assertFalse(procwatch.is_alive(hook_pid), 'the hook tree was stopped before anything was reported')
      # iii. The next turn starts and the hook's blocker is released: nothing switches late.
      self.prompt_hook()
      release.write_text('go', encoding='utf-8')
      time.sleep(0.5)
      self.assertEqual(runtime.read_text(encoding='utf-8').strip(), final)
      self.prompt_hook('Stop')

  def test_a_worker_left_by_the_switch_command_is_stopped_with_its_runner(self):
    import signal
    kill = getattr(signal, 'SIGKILL', signal.SIGTERM)          # TerminateProcess on Windows
    worker = Path(self.tmp) / 'worker.py'
    worker.write_text(
      'import os, sys, time\n'
      'runtime, release, early, pidfile = sys.argv[1:5]\n'
      'open(pidfile, "w").write(str(os.getpid()))\n'
      'def switch():\n'
      '  open(runtime, "w").write(os.environ["LYRA_DESIRED_MODEL"])\n'
      'if early == "1":\n'
      '  switch()\n'
      'while not os.path.exists(release):\n'
      '  time.sleep(0.02)\n'
      'if early != "1":\n'
      '  switch()\n', encoding='utf-8')
    launcher = Path(self.tmp) / 'launcher.py'
    launcher.write_text(
      'import os, subprocess, sys\n'
      'subprocess.Popen([sys.executable, sys.argv[1]] + sys.argv[2:6], stdin=subprocess.DEVNULL,\n'
      '                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)\n'
      'open(sys.argv[6], "w").write(str(os.getpid()))\n'
      'sys.exit(0)                         # the launcher is done; its worker is not\n', encoding='utf-8')
    def pid_in(path):
      try:
        return int(path.read_text(encoding='utf-8'))
      except (OSError, ValueError):
        return None
    # i. Worker still blocked: failed, the worker is gone before the ack, and model-a stays.
    # ii. Worker already switched to model-b before the runner died: applied.
    for early, expected, final in ((False, 'failed', 'model-a'), (True, 'applied', 'model-b')):
      tag = int(early)
      runtime, release = Path(self.tmp) / f'runtime-{tag}.txt', Path(self.tmp) / f'release-{tag}'
      worker_pid, launcher_pid = Path(self.tmp) / f'worker-{tag}.pid', Path(self.tmp) / f'launcher-{tag}.pid'
      runtime.write_text('model-a', encoding='utf-8')
      hook = [sys.executable, str(launcher), str(worker), str(runtime), str(release), str(tag),
              str(worker_pid), str(launcher_pid)]
      mc = model_adapter.ModelControl(
        'worker', {'switch_cmd': hook}, discover=lambda cfg, **kw: dict(self.OFFERED),
        turn_lock=lambda: activity.turn_lock(SELF),
        current_status=lambda: {'model': runtime.read_text(encoding='utf-8').strip(), 'effort': 'high'})
      c, rid = FakeModelClient(), f'mc_worker_{tag}'
      at_ack = {}
      c.on_ack = lambda status: at_ack.setdefault(status, pid_in(worker_pid) and procwatch.is_alive(pid_in(worker_pid)))
      thread = threading.Thread(target=mc.after_checkin, args=(c, self.directive(rid)),
                                kwargs={'busy': False, 'sent_catalog': False})
      thread.start()
      claim, deadline = {}, time.time() + 20
      while time.time() < deadline:
        claim = mc.ledger().get(rid) or {}
        w, l = pid_in(worker_pid), pid_in(launcher_pid)
        if (claim.get('runner_pid') and w and l and procwatch.is_alive(w) and not procwatch.is_alive(l)
            and (runtime.read_text(encoding='utf-8').strip() == 'model-b') == early):
          break
        time.sleep(0.02)
      w = pid_in(worker_pid)
      self.assertTrue(claim.get('runner_pid') and w and procwatch.is_alive(w), claim)
      self.assertFalse(procwatch.is_alive(pid_in(launcher_pid)), 'the launcher already exited')
      os.kill(claim['runner_pid'], kill)                       # only the runner dies; the controller lives
      thread.join(20)
      self.assertFalse(thread.is_alive())
      self.assertEqual([a[1] for a in c.acks], ['applying', expected])
      if not early:
        self.assertEqual(c.acks[-1][4], 'interrupted: switch runner exited without a result; it and its hook were stopped')
      self.assertFalse(at_ack[expected], 'the worker was gone before the terminal ack')
      self.assertFalse(procwatch.is_alive(w))
      # iii. The next prompt is admitted, then the blocker is released: nothing switches late.
      started = time.monotonic()
      self.prompt_hook()
      self.assertLess(time.monotonic() - started, 5)
      release.write_text('go', encoding='utf-8')
      time.sleep(0.5)
      self.assertEqual(runtime.read_text(encoding='utf-8').strip(), final)
      self.prompt_hook('Stop')

  def test_the_runner_waits_for_workers_its_hook_leaves_behind(self):
    marker = Path(self.tmp) / 'late.txt'
    late = self.py('import subprocess, sys; subprocess.Popen([sys.executable, "-c", '
                   '"import sys, time; time.sleep(0.8); open(sys.argv[1], \\"w\\").write(\\"x\\")", sys.argv[1]], '
                   'stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)') + [str(marker)]
    got = model_adapter.apply_config({'switch_cmd': late}, 'model-b', 'high', request_id='mc_late_worker')
    # The hook exited at once, but its worker is part of the switch: the result waits for it.
    self.assertTrue(got['ok'], got)
    self.assertEqual(marker.read_text(encoding='utf-8'), 'x')

  @unittest.skipUnless(os.name == 'nt', 'Windows job objects')
  def test_windows_job_objects_hold_and_stop_a_whole_tree(self):
    from lyralib import switch_runner
    name = f'Local\\lyra-test-{os.getpid()}-{int(time.time() * 1000)}'
    job = switch_runner.Job.create(name)
    try:
      self.assertFalse(switch_runner.job_active(name, job.handle))
      proc = subprocess.Popen(self.py('import subprocess, sys, time; '
                                      'subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"]); '
                                      'time.sleep(30)'))
      job.assign(proc)
      time.sleep(0.5)
      self.assertTrue(switch_runner.job_active(name))           # by name, from another handle
      switch_runner.job_terminate(name)
      deadline = time.time() + 5
      while switch_runner.job_active(name, job.handle) and time.time() < deadline:
        time.sleep(0.05)
      self.assertFalse(switch_runner.job_active(name, job.handle))
      proc.wait(5)
    finally:
      job.close()
    self.assertFalse(switch_runner.job_active(name), 'a closed job is gone')

  def test_a_failed_hook_record_in_the_runner_never_starts_the_hook(self):
    started_marker, release = Path(self.tmp) / 'hook-started', Path(self.tmp) / 'release-nospace'
    runtime = Path(self.tmp) / 'runtime-nospace.txt'
    runtime.write_text('model-a', encoding='utf-8')
    hook = self.py('import os, sys, time\n'
                   'open(sys.argv[1], "w").write("started")\n'
                   'while not os.path.exists(sys.argv[2]):\n'
                   '  time.sleep(0.02)\n'
                   'open(sys.argv[3], "w").write(os.environ["LYRA_DESIRED_MODEL"])\n') + [
      str(started_marker), str(release), str(runtime)]
    # The real runner, with one ENOSPC when it writes the hook record right after starting the gate.
    flaky = Path(self.tmp) / 'flaky_runner.py'
    flaky.write_text(
      'import errno, sys\n'
      f'sys.path.insert(0, {str(Path(model_adapter.__file__).resolve().parent)!r})\n'
      'import switch_runner\n'
      'real, state = switch_runner.write_result, {"failed": False}\n'
      'def write_result(path, value):\n'
      '  if path.endswith(".hook_pid") and not state["failed"]:\n'
      '    state["failed"] = True\n'
      '    raise OSError(errno.ENOSPC, "No space left on device")\n'
      '  return real(path, value)\n'
      'switch_runner.write_result = write_result\n'
      'sys.exit(switch_runner.main(sys.argv[1]))\n', encoding='utf-8')
    rid = 'mc_nospace_runner'
    def gates():
      if os.name != 'posix':
        return []
      out = subprocess.run(['ps', '-axo', 'pid=,command='], capture_output=True, text=True).stdout
      return [line for line in out.splitlines() if '--gate' in line and f'{rid}.spec' in line]
    mc = model_adapter.ModelControl(
      'worker', {'switch_cmd': hook}, discover=lambda cfg, **kw: dict(self.OFFERED),
      turn_lock=lambda: activity.turn_lock(SELF),
      current_status=lambda: {'model': runtime.read_text(encoding='utf-8').strip(), 'effort': 'high'})
    c, at_ack = FakeModelClient(), {}
    c.on_ack = lambda status: at_ack.setdefault(status, gates())
    with patch.object(model_adapter, 'RUNNER', flaky):
      mc.after_checkin(c, self.directive(rid), busy=False, sent_catalog=False)
    self.assertEqual([a[1] for a in c.acks], ['applying', 'failed'])
    self.assertIn('No space left on device', c.acks[-1][4])
    self.assertEqual(at_ack['failed'], [], 'no gate or hook process is left when failed is reported')
    self.assertFalse(started_marker.exists(), 'the hook never started')
    # i. The next prompt is admitted at once; releasing the blocker changes nothing.
    started = time.monotonic()
    self.prompt_hook()
    self.assertLess(time.monotonic() - started, 5)
    release.write_text('go', encoding='utf-8')
    time.sleep(0.5)
    self.assertEqual(runtime.read_text(encoding='utf-8').strip(), 'model-a')
    self.assertFalse(started_marker.exists())
    self.prompt_hook('Stop')

  def test_the_gate_never_runs_the_hook_without_go(self):
    from lyralib import switch_runner
    marker = Path(self.tmp) / 'gate-ran'
    spec = Path(self.tmp) / 'gate.spec'
    spec.write_text(json.dumps({'argv': self.py('import sys; open(sys.argv[1], "w").write("x")') + [str(marker)]}),
                    encoding='utf-8')
    for stdin in (b'', b'nope\n'):                 # a runner that died first (EOF), or anything but go
      proc = subprocess.run([sys.executable, '-B', switch_runner.__file__, '--gate', str(spec)], input=stdin,
                            capture_output=True)
      self.assertEqual(proc.returncode, 125)
      self.assertFalse(marker.exists())
    proc = subprocess.run([sys.executable, '-B', switch_runner.__file__, '--gate', str(spec)], input=b'go\n',
                          capture_output=True)
    self.assertEqual((proc.returncode, marker.read_text(encoding='utf-8')), (0, 'x'))

  def test_daemon_reports_the_catalog_and_waits_for_turn_end(self):
    store.write_json(store.link_path('worker'), {'status': 'linked', 'claude_pid': SELF})
    path = self.write('catalog.json', self.OFFERED)
    cfg = {'catalog_file': path, 'switch_cmd': self.py('pass'), 'modes': 'queue'}
    c = FakeModelClient()
    c.response = self.directive()
    activity.handle_hook(json.dumps({'hook_event_name': 'UserPromptSubmit', 'session_id': 's1'}),
                         now=time.time() - 5, pid=SELF)
    with patch.object(daemon, 'client_for', return_value=(c, cfg, {})):
      daemon.run('worker', once=True)
    self.assertEqual(len(c.checkins), 1)
    self.assertTrue(c.checkins[0]['model_catalog']['hot_switch'])
    self.assertEqual([a[1] for a in c.acks], ['pending_turn_end'], 'busy: wait for the turn to end')
    activity.handle_hook(json.dumps({'hook_event_name': 'Stop', 'session_id': 's1'}), now=time.time(), pid=SELF)
    with patch.object(daemon, 'client_for', return_value=(c, cfg, {})):
      daemon.run('worker', once=True)
    self.assertEqual([a[1] for a in c.acks], ['pending_turn_end', 'applying', 'applied'])
    # ii. A daemon that crashes in model control still keeps checking in.
    c2 = FakeModelClient()
    c2.response = {'model_control': 'garbage'}
    with patch.object(daemon, 'client_for', return_value=(c2, cfg, {})):
      self.assertEqual(daemon.run('worker', once=True), 0)
    self.assertEqual(len(c2.checkins), 1)


class StatusTests(unittest.TestCase):

  def test_statusline_shape(self):
    snap = {'model': {'id': 'claude-opus-5-5', 'display_name': 'Opus 5.5'}, 'effort': {'level': 'high'},
            'context_window': {'used_percentage': 41.5}, 'version': '2.1.332',
            'rate_limits': {'five_hour': {'used_percentage': 12, 'resets_at': 1795790000},
                            'seven_day': {'used_percentage': 40}}}
    st, usage = status.parse(snap)
    self.assertEqual((st['model'], st['effort'], st['context_pct']), ('Opus 5.5', 'high', 41.5))
    names = [m['name'] for m in usage['metrics']]
    self.assertEqual(names, ['5-hour window', 'Weekly window'])
    self.assertEqual(usage['metrics'][0]['remaining_pct'], 88.0)

  def test_missing_values_stay_none(self):
    st, usage = status.parse({})
    self.assertIsNone(st['model'])
    self.assertIsNone(usage)
    self.assertEqual(status.read('/nonexistent/file.json'), ({}, None))


class WidgetCommandTests(Base):
  def setUp(self):
    super().setUp()
    self.addCleanup(shutil.rmtree, self.tmp, True)

  def command(self, cmd, flags, data=None):
    api = client.Client('http://127.0.0.1')
    with patch.object(lyra_link, '_client', return_value=api), patch.object(lyra_link, 'out'), \
         patch.object(sys, 'stdin', io.StringIO(json.dumps(data))), patch.object(api, 'request') as request:
      self.assertEqual(lyra_link.main([cmd, 'writer', *flags.split()]), 0)
      request.assert_called_once()
      return request.call_args

  def test_widget_revision_commands(self):
    call = self.command('widget-revisions', '9')
    self.assertEqual(call.args, ('GET', '/api/v1/messages/9/widget/revisions'))
    call = self.command('widget-rollback', '9 --expected-rev 8 --target-seq 3 --note Restore')
    self.assertEqual(call.args, ('POST', '/api/v1/messages/9/widget/rollback',
                                 {'expected_rev': 8, 'target_seq': 3, 'note': 'Restore'}))
    self.assertEqual(call.kwargs['retries'], 0)

  def test_send_and_read(self):
    data = {'private_states': {'2': {'note': 'mine'}}, 'html': '<p>Sample</p>'}
    call = self.command('widget-send', '--conversation 4 --stdin --title Sample --summary Ready --mode live', data)
    self.assertEqual(call.args, ('POST', '/api/v1/conversations/4/widgets',
                                 dict(data, title='Sample', summary='Ready', mode='live')))
    self.assertEqual(self.command('widget-state', '--message 9 --mine').args, ('GET', '/api/v1/messages/9/widget'))

  def test_patch(self):
    data = {'public': {'n': 1}, 'private_states': {'2': None}}
    flags = '--message 9 --expected-rev 4 --stdin --ack-action 1 --ack-action 2 --reject-action 3:late --end --summary Done'
    call = self.command('widget-state', flags, data)
    self.assertEqual(call.args, ('PATCH', '/api/v1/messages/9/widget', dict(
      data, expected_rev=4, ack_actions=[1, 2], reject_actions=[{'id': 3, 'reason': 'late'}], ended=True, summary='Done')))
    self.assertEqual(call.kwargs, {'retries': 0})

  def test_widget_chat(self):
    base = '/api/v1/messages/9/widget/chat'
    self.assertEqual(self.command('widget-chat', '--message 9 --list').args, ('GET', base))
    self.assertEqual(self.command('widget-chat', '--message 9 --list --after-id 0 --limit 20').args,
                     ('GET', base + '?after_id=0&limit=20'))
    call = self.command('widget-chat', '--message 9 --body Hello')
    self.assertEqual(call.args, ('POST', base, {'body': 'Hello'}))
    self.assertEqual(call.kwargs, {'retries': 0})
    api = client.Client('http://127.0.0.1')
    with patch.object(lyra_link, '_client', return_value=api), patch.object(lyra_link, 'out'), \
         patch.object(sys, 'stdin', io.StringIO('Hi there')), patch.object(api, 'request') as request:
      self.assertEqual(lyra_link.main(['widget-chat', 'writer', '--message', '9', '--stdin']), 0)
      request.assert_called_once_with('POST', base, {'body': 'Hi there'}, retries=0)
      with contextlib.redirect_stderr(io.StringIO()):
        for args in (['widget-state', '--mine', '--chat', 'x'], ['widget-chat', '--body', 'x', '--limit', '1']):
          self.assertEqual(lyra_link.main([args[0], 'writer', '--message', '9', *args[1:]]), 1)
      request.assert_called_once()

  def test_widget_chat_piggyback(self):
    flags = '--message 9 --expected-rev 2 --chat Hello'
    self.assertEqual(self.command('widget-state', flags + ' --end').args[2],
                     dict(expected_rev=2, chat='Hello', ended=True))
    call = self.command('widget-action', flags + ' --action go --client-action-id id --stdin', {'n': 3})
    self.assertEqual(call.args[2], dict(expected_rev=2, chat='Hello', action='go',
                                        client_action_id='id', payload={'n': 3}))

  def test_patch_bundle_from_file_or_upload(self):
    html = '<p>Example Δ</p>\r\n'
    path = Path(self.tmp) / 'v2 file.html'
    path.write_bytes(html.encode('utf-8'))
    api = client.Client('http://127.0.0.1')
    with patch.object(lyra_link, '_client', return_value=api), patch.object(lyra_link, 'out'), \
         patch.object(sys, 'stdin', io.StringIO('{"public":{"v":2}}')), patch.object(api, 'request') as request:
      args = ['widget-state', 'writer', '--message', '9', '--expected-rev', '4']
      self.assertEqual(lyra_link.main([*args, '--stdin', '--html', str(path)]), 0)
      request.assert_called_once_with('PATCH', '/api/v1/messages/9/widget',
                                      dict(expected_rev=4, public={'v': 2}, html=html), retries=0)
    call = self.command('widget-state', '--message 9 --expected-rev 5 --upload-id 17')
    self.assertEqual(call.args, ('PATCH', '/api/v1/messages/9/widget', dict(expected_rev=5, upload_id=17)))
    self.assertEqual(call.kwargs, {'retries': 0})

  def test_patch_bundle_rejects_read_mode_and_conflicting_sources(self):
    api = client.Client('http://127.0.0.1')
    with contextlib.redirect_stderr(io.StringIO()), patch.object(lyra_link, '_client', return_value=api), \
         patch.object(api, 'request') as request, contextlib.redirect_stdout(io.StringIO()):
      cmd = ['widget-state', 'writer', '--message', '9']
      for source in (['--html', 'ignored'], ['--upload-id', '10']):
        self.assertEqual(lyra_link.main([*cmd, '--mine', *source]), 1)
        with patch.object(sys, 'stdin', io.StringIO('{"html":"v2"}')):
          self.assertEqual(lyra_link.main([*cmd, '--expected-rev', '1', '--stdin', *source]), 1)
      with self.assertRaises(SystemExit):
        lyra_link.main([*cmd, '--expected-rev', '1', '--html', 'ignored', '--upload-id', '10'])
      with self.assertRaises(ValueError):
        api.widget_state(9, dict(expected_rev=1, html='v2', upload_id=10))
      request.assert_not_called()

  def test_linked_widget_code(self):
    call = self.command('widget-send', '--conversation 4 --link 9 --controller-principal-id 3 --client-msg-id k')
    self.assertEqual(call.args, ('POST', '/api/v1/conversations/4/widgets',
                                 dict(link_widget_message_id=9, controller_principal_id=3, client_msg_id='k')))
    call = self.command('widget-state', '--message 9 --expected-rev 5 --upload-id 17 --code-scope this')
    self.assertEqual(call.args[2], dict(expected_rev=5, upload_id=17, code_scope='this'))
    for op in ('detach', 'detach_all', 'sync'):
      call = self.command('widget-code', f'--message 9 --op {op}')
      self.assertEqual((call.args, call.kwargs), (('POST', '/api/v1/messages/9/widget/code', {'op': op}), {'retries': 0}))
    api = client.Client('http://127.0.0.1')
    with contextlib.redirect_stderr(io.StringIO()), patch.object(lyra_link, '_client', return_value=api), \
         patch.object(api, 'request') as request, patch.object(sys, 'stdin', io.StringIO('{"html":"v2"}')):
      self.assertEqual(lyra_link.main(['widget-send', 'writer', '--conversation', '4', '--link', '9', '--stdin']), 1)
      self.assertEqual(lyra_link.main(['widget-state', 'writer', '--message', '9', '--mine', '--code-scope', 'this']), 1)
      with self.assertRaises(SystemExit):
        lyra_link.main(['widget-code', 'writer', '--message', '9', '--op', 'merge'])
      request.assert_not_called()

  def records(self, flags, stdin=''):
    api = client.Client('http://127.0.0.1')
    with patch.object(lyra_link, '_client', return_value=api), patch.object(lyra_link, 'out'), \
         patch.object(lyra_link, '_resolve', return_value='writer'), \
         patch.object(sys, 'stdin', io.StringIO(stdin)), patch.object(api, 'request') as request, \
         contextlib.redirect_stderr(io.StringIO()):
      code = lyra_link.main(['widget-records', flags[0], '--message', '9', *flags[1:]])
      return code, [c.args for c in request.call_args_list], [c.kwargs for c in request.call_args_list]

  def test_widget_records(self):
    base = '/api/v1/messages/9/widget/records'
    for flags, want in (
        (['list'], ('GET', base)),
        (['list', '--topic', 'A b', '--sort', 'top', '--limit', '5', '--cursor', 'x', '--removed'],
         ('GET', base + '?topic=A+b&cursor=x&limit=5&sort=top&removed=1')),
        (['get', '7', '--comment-limit', '10', '--comment-cursor', 'y'], ('GET', base + '/7?comment_limit=10&comment_cursor=y')),
        (['search', '\u7761\u7720 a&b', '--topic', 'T'], ('GET', base + '/search?topic=T&q=%E7%9D%A1%E7%9C%A0+a%26b')),
        (['export'], ('GET', base + '/export')),
        (['create', '--title', 'T', '--body', 'B', '--topic', 'Ideas', '--meta', '{"n": 1}', '--client-id', 'k'],
         ('POST', base, dict(title='T', body='B', meta={'n': 1}, topic='Ideas', client_id='k'))),
        (['create', '--parent', '7', '--body', 'Hi'], ('POST', base, dict(body='Hi', parent_id=7))),
        (['edit', '7', '--title', 'New'], ('PATCH', base + '/7', {'title': 'New'})),
        (['remove', '7'], ('DELETE', base + '/7', None)),
        (['moderate', '7', 'lock', '--reason', 'done'], ('POST', base + '/7/moderate', dict(action='lock', reason='done'))),
        (['moderate', '7', 'meta', '--meta', '{"tag": "ok"}', '--reason', 'triage'],
         ('POST', base + '/7/moderate', dict(action='meta', reason='triage', meta={'tag': 'ok'}))),
        (['react', '7', 'up'], ('PUT', base + '/7/reaction', {'value': 1})),
        (['react', '7', 'clear'], ('PUT', base + '/7/reaction', {'value': 0})),
        (['mark-read', '7'], ('POST', base + '/7/read', {})),
        (['inbox'], ('GET', base + '/inbox')),
        (['inbox', '--unread-only', '--cursor', 'c1', '--limit', '10'],
         ('GET', base + '/inbox?unread_only=1&cursor=c1&limit=10')),
        (['inbox-read'], ('POST', base + '/inbox/read', {}))):
      code, calls, kwargs = self.records(flags)
      self.assertEqual((code, calls), (0, [want]), flags)
      if want[0] != 'GET':
        self.assertEqual(kwargs, [{'retries': 0}], flags)
    self.assertEqual(self.records(['create', '--stdin'], 'Line one\nLine two')[1][0][2], {'body': 'Line one\nLine two'})
    for flags in (['edit', '7'], ['create', '--title', 'T', '--meta', '[1]'], ['create', '--title', 'T', '--meta', 'x'],
                  ['moderate', '7', 'meta', '--meta', '[1]']):
      code, calls, _ = self.records(flags)
      self.assertEqual((code, calls), (1, []), flags)

  def test_submit_and_reject(self):
    call = self.command('widget-action', '--message 9 --expected-rev 4 --action save --client-action-id x --stdin', {'n': 2})
    self.assertEqual(call.args, ('POST', '/api/v1/messages/9/widget/actions',
                                 dict(expected_rev=4, action='save', client_action_id='x', payload={'n': 2})))
    self.assertEqual(self.command('widget-reject', '--message 9 --action-id 8 --reason stale').args,
                     ('POST', '/api/v1/messages/9/widget/actions/8/reject', {'reason': 'stale'}))

  def test_private_flags_unavailable(self):
    with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
      lyra_link.main(['widget-state', 'writer', '--message', '9', '--expected-rev', '1', '--private-states', '{}'])


class AvatarTargetTests(Base):
  def setUp(self):
    super().setUp()
    self.addCleanup(shutil.rmtree, self.tmp, True)
    self.api = client.Client('http://127.0.0.1')
    self.path = '/api/v1/agent/avatar'
    self.picture = Path(self.tmp) / 'picture.png'
    self.picture.write_bytes(b'fixture')

  def run_avatar(self, *args):
    with patch.object(lyra_link, '_client', return_value=self.api), patch.object(lyra_link, 'out') as emit:
      rc = lyra_link.main(['avatar', '--handle', 'artist', *args])
      return rc, emit.call_args.args[0]

  def test_single_selector_on_every_write(self):
    for flags, query in (([], ''), (['--target', '@peer'], '?target_handle=%40peer'),
                         (['--project', '9223372036854775807'], '?project_id=9223372036854775807')):
      with self.subTest(flags=flags), patch.object(self.api, 'request', return_value={'ok': True}) as req:
        path = self.path + query
        self.assertEqual(self.run_avatar(*flags, '--icon', 'leaf', '--color', 'red'), (0, {'ok': True}))
        req.assert_called_once_with('PATCH', path, {'icon': 'leaf', 'color': 'red'}, retries=0)
        req.reset_mock()
        self.assertEqual(self.run_avatar(*flags, '--reset'), (0, {'ok': True}))
        req.assert_called_once_with('DELETE', path, retries=0)
        req.reset_mock()
        self.assertEqual(self.run_avatar(*flags, '--image', str(self.picture)), (0, {'ok': True}))
        self.assertEqual(req.call_count, 2)
        self.assertEqual(req.call_args_list[0].args, ('GET', '/api/v1/attachments/limits'))
        req.assert_called_with('POST', path, raw_body=b'fixture', retries=0,
                               headers={'Content-Type': 'application/octet-stream'})

  def test_invalid_selectors_fail_before_io(self):
    with patch.object(self.api, 'request') as req:
      for value in (None, True, False, 0, -1, 1.0, '1', 2**63, [], {}):
        with self.subTest(value=value), self.assertRaises(ValueError):
          self.api.update_avatar(project_id=value, image=self.picture)
      with self.assertRaises(ValueError):
        self.api.update_avatar(project_id=1, target_handle='peer', reset=True)
      for value in ('', '0', '01', '-1', '+1', ' 1', '1.0', '1_0', '１２', '1&target_handle=x', str(2**63)):
        self.assertEqual(self.run_avatar('--project', value, '--reset')[0], 1, value)
      for key in ('--target', '--project'):
        self.assertEqual(self.run_avatar(key, '1', key, '2', '--icon', 'sun')[0], 1)
      self.assertEqual(self.run_avatar('--target', '', '--reset')[0], 1)
      with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
        self.run_avatar('--target', 'peer', '--project', '1', '--reset')
      req.assert_not_called()

  def test_old_server_refusal_never_retries_as_self(self):
    def old_server(method, path, *args, **kwargs):
      if method == 'GET':
        return {'max_avatar_bytes': 100}
      raise LyraError(422, 'avatar_fields_only', 'only one target_handle is allowed')
    for operation in (['--icon', 'sun'], ['--reset'], ['--image', str(self.picture)]):
      with patch.object(self.api, 'request', side_effect=old_server) as req:
        code, result = self.run_avatar('--project', '9', *operation)
        self.assertEqual((code, result['status'], result['error']), (1, 422, 'avatar_fields_only'))
        writes = [c for c in req.call_args_list if c.args[0] != 'GET']
        self.assertEqual(len(writes), 1)
        self.assertEqual(writes[0].args[1], self.path + '?project_id=9')
        self.assertEqual(writes[0].kwargs['retries'], 0)


class ClientTests(unittest.TestCase):

  def test_charter_commands_show_and_edit_deprecation_aliases(self):
    api = client.Client('http://127.0.0.1', token='fixture')
    book = {'scope': 'charter', 'tier': 'member', 'entries': [{'id': 5, 'body': 'Answer.', 'version': 1}],
            'used': 7, 'cap': 4000, 'revision': 1}
    policy = {'role': 'member', 'info': '', 'charter': 'Answer.', 'updated_at': 3.25}
    moved = LyraError(410, 'charter_moved', 'use memory add --scope charter --tier member',
                      {'scope': 'charter', 'tier': 'member'})
    with patch.object(lyra_link, '_client', return_value=api), patch.object(lyra_link, 'out') as emit:
      err_show = io.StringIO()
      with patch.object(api, 'request', return_value=book) as request, patch('sys.stderr', err_show):
        self.assertEqual(lyra_link.main(['charter', 'show', 'member', '--handle', 'editor']), 0)
        emit.assert_called_with(book)
        request.assert_called_with('GET', '/api/v1/memory?scope=charter&tier=member')
        self.assertIn('deprecated', err_show.getvalue())
      err_fb = io.StringIO()
      with patch.object(api, 'request', side_effect=[LyraError(422, 'bad_scope', 'old'), {'role_policies': [policy]}]), \
           patch('sys.stderr', err_fb):
        self.assertEqual(lyra_link.main(['charter', 'show', 'member', '--handle', 'editor']), 0)
        emit.assert_called_with(policy)
      err_edit = io.StringIO()
      with patch.object(api, 'request', side_effect=[{'role_policies': [policy]}, moved]), \
           patch('sys.stdin', io.StringIO('draft\n')), patch('sys.stderr', err_edit):
        self.assertEqual(lyra_link.main(['charter', 'edit', 'member', '--handle', 'editor', '--charter',
                                         '--stdin', '--expected-updated-at', '3.25']), 1)
        result = emit.call_args.args[0]
        self.assertEqual((result['error'], result['status']), ('charter_moved', 410))
        self.assertIn('deprecated', err_edit.getvalue())

  def test_role_and_conversation_read_helpers(self):
    api = client.Client('http://127.0.0.1:8740', token='fixture')
    with patch.object(api, 'request') as request:
      for call, path in [
          (api.my_roles, '/me/roles'), (api.conversations, '/conversations'),
          (lambda: api.conversation_messages(8), '/conversations/8/messages'),
          (lambda: api.conversation_messages(8, around=3, limit=12), '/conversations/8/messages?around=3&limit=12'),
          (lambda: api.search_messages('a & b', conversation_id=8, limit=2), '/messages/search?q=a+%26+b&conversation_id=8&limit=2'),
          (lambda: api.search_messages('gate', before=3053), '/messages/search?q=gate&before=3053'),
          (lambda: api.message_location(34), '/messages/34/location')]:
        with self.subTest(path=path):
          self.assertIs(call(), request.return_value)
          request.assert_called_with('GET', '/api/v1' + path)

  def test_claim_control_wait_timeouts_and_wall_clock_jump_detection(self):
    api = client.Client('http://127.0.0.1')
    api.request = Mock(return_value={})
    api.claim(wait=2)
    self.assertEqual(api.request.call_args, unittest.mock.call(
      'POST', '/api/v1/deliveries/claim?wait=2', timeout=7, retries=0))
    api.claim(wait=0, limit=3, coalesce_conv=True)
    self.assertEqual(api.request.call_args, unittest.mock.call(
      'POST', '/api/v1/deliveries/claim?wait=0&limit=3&coalesce_conv=1', timeout=5, retries=0))
    api.control_wait(wait=2, cursor='st_1:queued')
    self.assertEqual(api.request.call_args, unittest.mock.call(
      'GET', '/api/v1/me/control/wait?wait=2&cursor=st_1%3Aqueued', timeout=7, retries=0))

    with patch('lyralib.client.time.time', side_effect=[1000.0, 5000.0, 5000.0]), \
         patch('lyralib.client.time.monotonic', side_effect=[50.0, 52.0, 52.0]):
      jump_api = client.Client('http://127.0.0.1')
      delta = jump_api.clock_jump()
      self.assertGreater(delta, 3000.0)
      self.assertEqual(jump_api.clock_jump_count, 1)
      self.assertEqual(jump_api.clock_jump(), 0.0)
      self.assertEqual(jump_api.clock_jump_count, 1)

    # Equal wall-clock and monotonic advances are ordinary awake gaps for Client: no false wake.
    with patch('lyralib.client.time.time', side_effect=[2000.0, 2600.0]), \
         patch('lyralib.client.time.monotonic', side_effect=[1000.0, 1600.0]):
      sleep_api = client.Client('http://127.0.0.1')
      self.assertEqual(sleep_api.clock_jump(), 0.0)
      self.assertEqual(sleep_api.clock_jump_count, 0)

  def test_awake_six_second_request_does_not_trigger_client_jump_or_abort(self):
    import http.server
    import socketserver
    import threading
    state = {'wall': 1000.0, 'mono': 500.0}
    class Handler(http.server.BaseHTTPRequestHandler):
      def do_GET(self):
        # Ordinary awake latency >= 6s in both clocks must not be treated as a sleep gap.
        state['wall'] += 6.0
        state['mono'] += 6.0
        payload = b'{"ok": true}'
        self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)
      def log_message(self, *args):
        pass
    class Server(socketserver.ThreadingTCPServer):
      daemon_threads = True
      allow_reuse_address = True
    server = Server(('127.0.0.1', 0), Handler)
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    try:
      fake_time = SimpleNamespace(
        time=lambda: state['wall'], monotonic=lambda: state['mono'],
        sleep=time.sleep,
      )
      with patch('lyralib.client.time', fake_time):
        api = client.Client(f'http://127.0.0.1:{server.server_address[1]}')
        self.assertEqual(api.request('GET', '/api/v1/me', retries=0), {'ok': True})
        self.assertEqual(api.clock_jump_count, 0)
        self.assertEqual(api.clock_jump(), 0.0)
        self.assertEqual(api.clock_jump_count, 0)
    finally:
      server.shutdown()
      server.server_close()

  def test_retire_stale_io_aborts_blocked_request_promptly(self):
    import http.server
    import socketserver
    import threading
    ready = threading.Event()
    release = threading.Event()
    requests = []
    class Handler(http.server.BaseHTTPRequestHandler):
      def do_POST(self):
        self.rfile.read(int(self.headers.get('Content-Length', 0)))
        requests.append(self.path)
        if len(requests) == 1:
          ready.set()
          release.wait(timeout=4.0)
          return
        payload = b'{}'
        self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)
      def log_message(self, *args):
        pass
    class Server(socketserver.ThreadingTCPServer):
      daemon_threads = True
      allow_reuse_address = True
    server = Server(('127.0.0.1', 0), Handler)
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    try:
      api = client.Client(f'http://127.0.0.1:{server.server_address[1]}')
      result = []
      def blocked():
        try:
          api.claim(wait=2)
          result.append(('ok', None))
        except Exception as exc:
          result.append(('error', type(exc).__name__, getattr(exc, 'status', None)))
      caller = threading.Thread(target=blocked)
      caller.start()
      self.assertTrue(ready.wait(2.0))
      started = time.monotonic()
      self.assertGreaterEqual(api.retire_connections(), 1)
      caller.join(timeout=2.0)
      self.assertFalse(caller.is_alive())
      self.assertLess(time.monotonic() - started, 2.0)
      self.assertEqual(result, [('error', 'LyraError', 0)])
      # The recreated opener handles the next request normally.
      self.assertEqual(api.claim(wait=0), {})
      self.assertEqual(requests, ['/api/v1/deliveries/claim?wait=2', '/api/v1/deliveries/claim?wait=0'])
    finally:
      release.set()
      server.shutdown()
      server.server_close()

  def test_loopback_https_request_uses_tracked_handler(self):
    import base64
    import http.server
    import socketserver
    import ssl
    import tempfile
    import threading
    payload = b'{"ok": true}'
    class Handler(http.server.BaseHTTPRequestHandler):
      def do_GET(self):
        self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)
      def log_message(self, *args):
        pass
    class Server(socketserver.ThreadingTCPServer):
      daemon_threads = True
      allow_reuse_address = True
    with tempfile.TemporaryDirectory() as tmp:
      tmp = Path(tmp)
      cert_file, key_file = tmp / 'cert.pem', tmp / 'key.pem'
      cert_file.write_bytes(base64.b64decode(_LOOPBACK_TLS_CERT_B64))
      key_file.write_bytes(base64.b64decode(_LOOPBACK_TLS_KEY_B64))
      server = Server(('127.0.0.1', 0), Handler)
      ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
      ctx.load_cert_chain(str(cert_file), str(key_file))
      server.socket = ctx.wrap_socket(server.socket, server_side=True)
      worker = threading.Thread(target=server.serve_forever, daemon=True)
      worker.start()
      try:
        api = client.Client(f'https://127.0.0.1:{server.server_address[1]}', ca_bundle=str(cert_file))
        self.assertEqual(api.request('GET', '/api/v1/me'), {'ok': True})
        self.assertEqual(api.request('GET', '/api/v1/me', retries=0), {'ok': True})
      finally:
        server.shutdown()
        server.server_close()

  def test_retire_connections_aborts_preheader_and_partial_body_http_and_https(self):
    import base64
    import http.server
    import socketserver
    import ssl
    import tempfile
    import threading
    for tls in (False, True):
      for partial in (False, True):
        with self.subTest(tls=tls, partial=partial):
          ready = threading.Event()
          release = threading.Event()
          class Handler(http.server.BaseHTTPRequestHandler):
            def _wait(self):
              self.rfile.read(int(self.headers.get('Content-Length', 0) or 0))
              if partial:
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', '100')
                self.end_headers()
                self.wfile.write(b'{"partial":')
                self.wfile.flush()
              ready.set()
              release.wait(timeout=4.0)
              if partial:
                try:
                  self.wfile.write(b'still-waiting"}')
                  self.wfile.flush()
                except OSError:
                  pass
            def do_GET(self):
              self._wait()
            def do_POST(self):
              self._wait()
            def log_message(self, *args):
              pass
          class Server(socketserver.ThreadingTCPServer):
            daemon_threads = True
            allow_reuse_address = True
          with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            server = Server(('127.0.0.1', 0), Handler)
            cert_file = None
            if tls:
              cert_file, key_file = tmp / 'cert.pem', tmp / 'key.pem'
              cert_file.write_bytes(base64.b64decode(_LOOPBACK_TLS_CERT_B64))
              key_file.write_bytes(base64.b64decode(_LOOPBACK_TLS_KEY_B64))
              ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
              ctx.load_cert_chain(str(cert_file), str(key_file))
              server.socket = ctx.wrap_socket(server.socket, server_side=True)
            worker = threading.Thread(target=server.serve_forever, daemon=True)
            worker.start()
            try:
              scheme = 'https' if tls else 'http'
              api = client.Client(
                f'{scheme}://127.0.0.1:{server.server_address[1]}',
                ca_bundle=str(cert_file) if cert_file else None,
              )
              result = []
              def blocked():
                try:
                  if partial:
                    api.request('GET', '/api/v1/me', timeout=5, retries=0)
                  else:
                    api.claim(wait=2)
                  result.append(('ok', None))
                except Exception as exc:
                  result.append(('error', type(exc).__name__, getattr(exc, 'status', None)))
              caller = threading.Thread(target=blocked)
              caller.start()
              self.assertTrue(ready.wait(2.0))
              time.sleep(0.05)
              started = time.monotonic()
              self.assertGreaterEqual(api.retire_connections(), 1)
              caller.join(timeout=2.0)
              self.assertFalse(caller.is_alive())
              self.assertLess(time.monotonic() - started, 2.0)
              self.assertEqual(result[0][0], 'error')
            finally:
              release.set()
              server.shutdown()
              server.server_close()

  def test_retire_after_connection_close_headers_never_returns_empty_or_prefix_success(self):
    import base64
    import http.server
    import socketserver
    import ssl
    import tempfile
    import threading
    cases = (
      ('json_empty', 'GET', '/api/v1/me', False, b''),
      ('json_prefix', 'GET', '/api/v1/me', False, b'{"partial":'),
      ('binary_empty', 'GET', '/api/v1/attachments/1', True, b''),
      ('binary_prefix', 'GET', '/api/v1/attachments/1', True, b'\x89PNG\r\n\x1a\nPARTIAL'),
    )
    for tls in (False, True):
      for name, method, path, binary, payload in cases:
        with self.subTest(tls=tls, case=name):
          ready = threading.Event()
          release = threading.Event()
          class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = 'HTTP/1.1'
            def do_GET(self):
              self.send_response(200)
              self.send_header('Connection', 'close')
              self.send_header('Content-Type', 'application/octet-stream' if binary else 'application/json')
              self.end_headers()
              if payload:
                self.wfile.write(payload)
              self.wfile.flush()
              ready.set()
              release.wait(timeout=4.0)
            def log_message(self, *args):
              pass
          class Server(socketserver.ThreadingTCPServer):
            daemon_threads = True
            allow_reuse_address = True
          with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            server = Server(('127.0.0.1', 0), Handler)
            cert_file = None
            if tls:
              cert_file, key_file = tmp / 'cert.pem', tmp / 'key.pem'
              cert_file.write_bytes(base64.b64decode(_LOOPBACK_TLS_CERT_B64))
              key_file.write_bytes(base64.b64decode(_LOOPBACK_TLS_KEY_B64))
              ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
              ctx.load_cert_chain(str(cert_file), str(key_file))
              server.socket = ctx.wrap_socket(server.socket, server_side=True)
            worker = threading.Thread(target=server.serve_forever, daemon=True)
            worker.start()
            try:
              scheme = 'https' if tls else 'http'
              api = client.Client(
                f'{scheme}://127.0.0.1:{server.server_address[1]}',
                ca_bundle=str(cert_file) if cert_file else None,
              )
              result = []
              def blocked():
                try:
                  value = api.request(method, path, timeout=5, retries=0, binary=binary)
                  result.append(('ok', value))
                except Exception as exc:
                  result.append(('error', type(exc).__name__, getattr(exc, 'status', None)))
              caller = threading.Thread(target=blocked)
              caller.start()
              self.assertTrue(ready.wait(2.0))
              time.sleep(0.05)
              started = time.monotonic()
              api.retire_connections()
              caller.join(timeout=2.0)
              self.assertFalse(caller.is_alive())
              self.assertLess(time.monotonic() - started, 2.0)
              self.assertEqual(result, [('error', 'LyraError', 0)])
            finally:
              release.set()
              server.shutdown()
              server.server_close()

  def test_direct_opener_split_and_96k_http_and_https_payloads(self):
    import base64
    import http.server
    import socketserver
    import ssl
    import tempfile
    import threading
    split_payload = b'{"ok": true, "split": "payload"}'
    large_payload = bytes((i * 37 + 11) % 256 for i in range(96 * 1024))
    for tls in (False, True):
      with self.subTest(tls=tls):
        class Handler(http.server.BaseHTTPRequestHandler):
          protocol_version = 'HTTP/1.1'
          def do_GET(self):
            if self.path.startswith('/split'):
              self.send_response(200)
              self.send_header('Connection', 'close')
              self.send_header('Content-Type', 'application/json')
              self.end_headers()
              for start, end in ((0, 5), (5, 12), (12, len(split_payload))):
                self.wfile.write(split_payload[start:end])
                self.wfile.flush()
                time.sleep(0.01)
              return
            self.send_response(200)
            self.send_header('Connection', 'close')
            self.send_header('Content-Type', 'application/octet-stream')
            self.send_header('Content-Length', str(len(large_payload)))
            self.end_headers()
            for start in range(0, len(large_payload), 4096):
              self.wfile.write(large_payload[start:start + 4096])
              self.wfile.flush()
          def log_message(self, *args):
            pass
        class Server(socketserver.ThreadingTCPServer):
          daemon_threads = True
          allow_reuse_address = True
        with tempfile.TemporaryDirectory() as tmp:
          tmp = Path(tmp)
          server = Server(('127.0.0.1', 0), Handler)
          cert_file = None
          if tls:
            cert_file, key_file = tmp / 'cert.pem', tmp / 'key.pem'
            cert_file.write_bytes(base64.b64decode(_LOOPBACK_TLS_CERT_B64))
            key_file.write_bytes(base64.b64decode(_LOOPBACK_TLS_KEY_B64))
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            ctx.load_cert_chain(str(cert_file), str(key_file))
            server.socket = ctx.wrap_socket(server.socket, server_side=True)
          worker = threading.Thread(target=server.serve_forever, daemon=True)
          worker.start()
          try:
            scheme = 'https' if tls else 'http'
            api = client.Client(
              f'{scheme}://127.0.0.1:{server.server_address[1]}',
              ca_bundle=str(cert_file) if cert_file else None,
            )
            with api.opener.open(f'{scheme}://127.0.0.1:{server.server_address[1]}/split', timeout=5) as resp:
              self.assertEqual(resp.read(), split_payload)
            self.assertEqual(len(api._io_sockets), 0)
            with api.opener.open(f'{scheme}://127.0.0.1:{server.server_address[1]}/large', timeout=5) as resp:
              self.assertEqual(resp.read(), large_payload)
            self.assertEqual(len(api._io_sockets), 0)
            self.assertEqual(len(api._wake_writers), 0)
          finally:
            server.shutdown()
            server.server_close()

  def test_retired_http_error_preserves_status(self):
    import base64
    import http.server
    import socketserver
    import ssl
    import tempfile
    import threading
    for tls in (False, True):
      with self.subTest(tls=tls):
        ready = threading.Event()
        release = threading.Event()
        class Handler(http.server.BaseHTTPRequestHandler):
          protocol_version = 'HTTP/1.1'
          def do_GET(self):
            self.send_response(401)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', '100')
            self.send_header('Connection', 'close')
            self.end_headers()
            self.wfile.write(b'{"error":')
            self.wfile.flush()
            ready.set()
            release.wait(timeout=4.0)
            try:
              self.wfile.write(b'"unauthorized"}')
              self.wfile.flush()
            except OSError:
              pass
          def log_message(self, *args):
            pass
        class Server(socketserver.ThreadingTCPServer):
          daemon_threads = True
          allow_reuse_address = True
        with tempfile.TemporaryDirectory() as tmp:
          tmp = Path(tmp)
          server = Server(('127.0.0.1', 0), Handler)
          cert_file = None
          if tls:
            cert_file, key_file = tmp / 'cert.pem', tmp / 'key.pem'
            cert_file.write_bytes(base64.b64decode(_LOOPBACK_TLS_CERT_B64))
            key_file.write_bytes(base64.b64decode(_LOOPBACK_TLS_KEY_B64))
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            ctx.load_cert_chain(str(cert_file), str(key_file))
            server.socket = ctx.wrap_socket(server.socket, server_side=True)
          worker = threading.Thread(target=server.serve_forever, daemon=True)
          worker.start()
          try:
            scheme = 'https' if tls else 'http'
            api = client.Client(
              f'{scheme}://127.0.0.1:{server.server_address[1]}',
              ca_bundle=str(cert_file) if cert_file else None,
            )
            result = []
            def blocked():
              try:
                api.request('GET', '/api/v1/me', timeout=5, retries=0)
                result.append(('ok', None))
              except LyraError as exc:
                result.append(('error', exc.status, exc.code, exc.message, exc.body))
              except Exception as exc:
                result.append(('other', type(exc).__name__, str(exc)))
            caller = threading.Thread(target=blocked)
            caller.start()
            self.assertTrue(ready.wait(2.0))
            time.sleep(0.05)
            started = time.monotonic()
            api.retire_connections()
            caller.join(timeout=2.0)
            self.assertFalse(caller.is_alive())
            self.assertLess(time.monotonic() - started, 2.0)
            self.assertEqual(result, [('error', 401, 'http_error', 'response interrupted', {})])
          finally:
            release.set()
            server.shutdown()
            server.server_close()

  def test_interruptible_reader_tls_want_write_retries_recv_directly(self):
    import ssl as ssl_mod
    class FakeOwner:
      def __init__(self):
        self.registered = []
        self.unregistered = []
      def _is_retired(self, gen):
        return False
      def _register_interrupt(self, proxy, wake_w):
        self.registered.append(wake_w)
      def _unregister_wake(self, wake_w):
        self.unregistered.append(wake_w)
    class Key:
      def __init__(self, fileobj):
        self.fileobj = fileobj
    class FakeSelector:
      instances = []
      def __init__(self):
        self.closed = False
        self.registered = {}
        self.select_calls = []
        FakeSelector.instances.append(self)
      def __enter__(self):
        return self
      def __exit__(self, *args):
        self.closed = True
      def register(self, fileobj, mask):
        self.registered[fileobj] = mask
      def select(self, timeout=None):
        self.select_calls.append((dict(self.registered), timeout))
        raw, wake_r = list(self.registered)
        mask = self.registered[raw]
        if mask & client.selectors.EVENT_WRITE:
          return [(Key(raw), client.selectors.EVENT_WRITE)]
        return [(Key(raw), client.selectors.EVENT_READ)]
    fake_sock = Mock(spec=ssl_mod.SSLSocket)
    fake_sock.gettimeout.return_value = 1.0
    fake_sock.pending.return_value = 0
    fake_sock.recv.side_effect = [ssl_mod.SSLWantWriteError('want write'), b'ok']
    owner = FakeOwner()
    with patch.object(client.selectors, 'DefaultSelector', FakeSelector):
      proxy = client._InterruptibleSocket(owner, fake_sock, 0)
      try:
        self.assertEqual(proxy._read_some(10), b'ok')
      finally:
        proxy.close()
    self.assertEqual(fake_sock.recv.call_count, 2)
    self.assertEqual(len(FakeSelector.instances), 2)
    self.assertTrue(all(sel.closed for sel in FakeSelector.instances))
    self.assertEqual(len(FakeSelector.instances[1].select_calls), 1)
    self.assertEqual(FakeSelector.instances[1].select_calls[0][0][fake_sock],
                     client.selectors.EVENT_WRITE)
    self.assertEqual(owner.registered, owner.unregistered)

  def test_plain_http_only_to_loopback(self):
    self.assertEqual(client.check_url('http://127.0.0.1:8740/'), 'http://127.0.0.1:8740')
    client.check_url('https://lyra.example')
    with self.assertRaises(ValueError):
      client.check_url('http://lyra.example')


class MemoryTests(Base):
  def test_delta_and_explicit_project_receipts(self):
    api = client.Client('http://127.0.0.1')
    with patch.object(lyra_link, '_client', return_value=api), patch.object(lyra_link, 'out') as output:
      with patch.object(api, 'request') as request:
        api.memory_delta()
        request.assert_called_once_with('POST', '/api/v1/memory/delta', {}, timeout=3, retries=0)
        api.memory_delta({'1': 2})
        request.assert_called_with('POST', '/api/v1/memory/delta', {'known': {'1': 2}}, timeout=3, retries=0)
        api.memory_delta({'1': 2}, {'7': 1})
        request.assert_called_with('POST', '/api/v1/memory/delta',
                                   {'known': {'1': 2}, 'known_skills': {'7': 1}}, timeout=3, retries=0)
        api.memory_delta(None, {'7': 1})
        request.assert_called_with('POST', '/api/v1/memory/delta', {'known_skills': {'7': 1}}, timeout=3, retries=0)
        api.memory_read_ack(3)
        request.assert_called_with('POST', '/api/v1/memory/read', {'scope': 'org', 'revision': 3}, timeout=3, retries=0)
        api.memory_read_ack(3, skill_revision=2)
        request.assert_called_with('POST', '/api/v1/memory/read',
                                   {'scope': 'org', 'revision': 3, 'skill_revision': 2}, timeout=3, retries=0)
      for args, route, data in (
          (['delta'], 'delta', {'known': {}}),
          (['delta', '--known', '{"8":2}'], 'delta', {'known': {'8': 2}}),
          (['delta', '--known', '{"8":2}', '--known-skills', '{"4":3}'], 'delta',
           {'known': {'8': 2}, 'known_skills': {'4': 3}}),
          (['delta', '--known-skills', '{"4":3}'], 'delta', {'known': {}, 'known_skills': {'4': 3}}),
          (['delta', '--stdin'], 'delta', {'known': {'9': 1}}),
          (['ack', '--revision', '0'], 'read', {'scope': 'org', 'revision': 0}),
          (['ack', '--revision', '0', '--skill-revision', '2'], 'read',
           {'scope': 'org', 'revision': 0, 'skill_revision': 2}),
          (['ack', '--scope', 'project', '--project', '5', '--revision', '7'], 'read',
           {'scope': 'project', 'project_id': 5, 'revision': 7}),
          (['read-ack', '--scope', 'project', '--project', '5', '--revision', '7', '--skill-revision', '4'], 'read',
           {'scope': 'project', 'project_id': 5, 'revision': 7, 'skill_revision': 4})):
        with self.subTest(args=args), patch.object(api, 'request') as request, patch('sys.stdin', io.StringIO('{"9":1}')):
          self.assertEqual(lyra_link.main(['memory', args[0], 'sample', *args[1:]]), 0)
          request.assert_called_once_with('POST', '/api/v1/memory/' + route, data, timeout=3, retries=0)
          output.assert_called_with(request.return_value)
      with patch.object(api, 'request') as request:
        for bad in (['delta', '--known', '[]'], ['delta', '--known-skills', '[]'], ['delta', '--known-skills', '{'],
                    ['ack', '--project', '3'], ['ack', '--revision', '1', '--skill-revision', '-1'],
                    ['ack', '--scope', 'project', '--revision', '1'], ['ack', '--scope', 'project', '--project', '3']):
          self.assertEqual(lyra_link.main(['memory', bad[0], 'sample', *bad[1:]]), 1)
        request.assert_not_called()

  def test_checkin_persists_vector_without_breaking_legacy_stream(self):
    store.write_json(store.link_path('sample'), {'status': 'linked', 'claude_pid': SELF})
    fake = FakeModelClient()
    org = {'revision': 4, 'read_revision': 2}
    sync = {'org': org, 'projects': {'7': {'revision': 1, 'read_revision': None}}}
    skill_sync = {'org': {'revision': 3, 'read_revision': 1}, 'projects': {'7': {'revision': 2, 'read_revision': 2}}}
    fake.response = {'org_memory': org, 'memory_sync': sync, 'skill_sync': skill_sync}
    path = store.hdir('sample') / 'memory-status.json'
    with patch.object(daemon, 'client_for', return_value=(fake, {}, {})):
      daemon.run('sample', once=True)
      self.assertEqual(store.read_json(path), dict(org, org_memory=org, memory_sync=sync, skill_sync=skill_sync))
      fake.response = {'org_memory': org, 'memory_sync': sync}
      daemon.run('sample', once=True)
      self.assertEqual(store.read_json(path), dict(org, org_memory=org, memory_sync=sync))
      fake.response = {'org_memory': org}
      daemon.run('sample', once=True)
      self.assertEqual(store.read_json(path), org)

  def test_cli_routes_and_payloads(self):
    api = client.Client('http://127.0.0.1')
    cases = [
      (['show'], ('GET', '/api/v1/memory?scope=org'), {}),
      (['show', '--scope', 'project', '--project', '3'], ('GET', '/api/v1/memory?scope=project&id=3'), {}),
      (['show', '--scope', 'charter', '--tier', 'senator'], ('GET', '/api/v1/memory?scope=charter&tier=senator'), {}),
      (['show', '--scope', 'agent'], ('GET', '/api/v1/memory?scope=agent'), {}),
      (['add', '--scope', 'org', '--stdin'], ('POST', '/api/v1/memory', {'scope': 'org', 'body': '笔记'}), {'retries': 0}),
      (['add', '--scope', 'project', '--project', '3', '--stdin'],
       ('POST', '/api/v1/memory', {'scope': 'project', 'project_id': 3, 'body': '笔记'}), {'retries': 0}),
      (['add', '--scope', 'charter', '--tier', 'senator', '--stdin'],
       ('POST', '/api/v1/memory', {'scope': 'charter', 'body': '笔记', 'tier': 'senator'}), {'retries': 0}),
      (['add', '--scope', 'agent', '--stdin'],
       ('POST', '/api/v1/memory', {'scope': 'agent', 'body': '笔记'}), {'retries': 0}),
      (['patch', '--id', '8', '--expected-version', '2', '--stdin'],
       ('PATCH', '/api/v1/memory/8', {'body': '笔记', 'expected_version': 2}), {'retries': 0}),
      (['edit', '--id', '8', '--expected-version', '2', '--stdin'],
       ('PATCH', '/api/v1/memory/8', {'body': '笔记', 'expected_version': 2}), {'retries': 0}),
      (['remove', '--id', '8', '--expected-version', '2'],
       ('DELETE', '/api/v1/memory/8?expected_version=2'), {'retries': 0}),
      (['delete', '--id', '8', '--expected-version', '2'],
       ('DELETE', '/api/v1/memory/8?expected_version=2'), {'retries': 0}),
      (['approve', '--id', '8'], ('POST', '/api/v1/memory/8/approve'), {'retries': 0}),
      (['approve', '--id', '8', '--expected-version', '2'],
       ('POST', '/api/v1/memory/8/approve', {'expected_version': 2}), {'retries': 0}),
      (['reject', '--id', '8'], ('POST', '/api/v1/memory/8/reject'), {'retries': 0}),
    ]
    with patch.object(lyra_link, '_client', return_value=api), patch.object(lyra_link, 'out') as output:
      for args, positional, keywords in cases:
        with self.subTest(args=args), patch.object(api, 'request') as request, patch('sys.stdin', io.StringIO('笔记')):
          self.assertEqual(lyra_link.main(['memory', args[0], 'sample', *args[1:]]), 0)
          request.assert_called_once_with(*positional, **keywords)
          output.assert_called_with(request.return_value)
      for bad in (
          ['show', '--scope', 'charter'],
          ['show', '--scope', 'charter', '--tier', 'senator', '--project', '1'],
          ['show', '--scope', 'org', '--tier', 'senator'],
          ['show', '--scope', 'project', '--project', '1', '--tier', 'senator'],
          ['show', '--scope', 'agent', '--project', '1'],
          ['show', '--scope', 'agent', '--tier', 'senator'],
      ):
        with self.subTest(bad=bad):
          self.assertEqual(lyra_link.main(['memory', bad[0], 'sample', *bad[1:]]), 1)
      with patch.object(api, 'request', side_effect=LyraError(409, 'version_conflict', body={'current_version': 4})) as request:
        self.assertEqual(lyra_link.main(['memory', 'remove', 'sample', '--id', '8', '--expected-version', '2']), 1)
        request.assert_called_once()
        self.assertEqual(output.call_args.args[0]['current_version'], 4)
      with patch.object(api, 'request') as request:
        for args in (['--scope', 'project'], ['--scope', 'org', '--project', '3']):
          self.assertEqual(lyra_link.main(['memory', 'show', 'sample', *args]), 1)
        request.assert_not_called()

  def test_diary_cli_routes_payloads_and_validations(self):
    api = client.Client('http://127.0.0.1')
    cases = [
      (['list'], ('GET', '/api/v1/diary?page=1&limit=10'), {}),
      (['list', '--q', 'D4', '--tag', 'plan', '--task', '184', '--from', '2026-12-01', '--to', '2026-12-06',
        '--page', '2', '--limit', '5'],
       ('GET', '/api/v1/diary?q=D4&tag=plan&task_id=184&from=2026-12-01&to=2026-12-06&page=2&limit=5'), {}),
      (['add', '--stdin', '--tags', 'retro, plan', '--tag', 'plan', '--tag', 'qa', '--task', '184', '--message', '99'],
       ('POST', '/api/v1/diary',
        {'body': '反思笔记', 'tags': ['retro', 'plan', 'qa'], 'task_id': 184, 'message_id': 99}), {'retries': 0}),
      (['edit', '--id', '9', '--expected-version', '2', '--stdin', '--tags', 'v2'],
       ('PATCH', '/api/v1/diary/9', {'expected_version': 2, 'body': '反思笔记', 'tags': ['v2']}), {'retries': 0}),
      (['edit', '--id', '9', '--expected-version', '2', '--tag', 'clear'],
       ('PATCH', '/api/v1/diary/9', {'expected_version': 2, 'tags': ['clear']}), {'retries': 0}),
      (['delete', '--id', '9', '--expected-version', '3'],
       ('DELETE', '/api/v1/diary/9?expected_version=3'), {'retries': 0}),
    ]
    with patch.object(lyra_link, '_client', return_value=api), patch.object(lyra_link, 'out') as output:
      for args, positional, keywords in cases:
        with self.subTest(args=args), patch.object(api, 'request') as request, patch('sys.stdin', io.StringIO('反思笔记')):
          self.assertEqual(lyra_link.main(['diary', args[0], 'sample', *args[1:]]), 0)
          request.assert_called_once_with(*positional, **keywords)
          output.assert_called_with(request.return_value)
      with patch.object(api, 'request') as request:
        self.assertEqual(lyra_link.main(['diary', 'edit', 'sample', '--id', '9', '--expected-version', '2']), 1)
        request.assert_not_called()

  def test_skill_cli_routes_payloads_and_validations(self):
    api = client.Client('http://127.0.0.1')
    cases = [
      (['list'], ('GET', '/api/v1/skills'), {}),
      (['list', '--scope', 'org', '--status', 'proposed', '--q', 'deploy', '--include-body'],
       ('GET', '/api/v1/skills?scope=org&status=proposed&q=deploy&include_body=1'), {}),
      (['list', '--scope', 'project', '--project', '5'], ('GET', '/api/v1/skills?scope=project&project_id=5'), {}),
      (['list', '--scope', 'charter', '--tier', 'senator'],
       ('GET', '/api/v1/skills?scope=charter&tier=senator'), {}),
      (['list', '--scope', 'agent', '--agent', '11'], ('GET', '/api/v1/skills?scope=agent&agent_id=11'), {}),
      (['get', '--id', '12'], ('GET', '/api/v1/skills/12'), {}),
      (['get', '--scope', 'org', '--slug', 'release-gate'],
       ('GET', '/api/v1/skills/lookup?scope=org&slug=release-gate'), {}),
      (['get', '--scope', 'project', '--project', '5', '--slug', 'proj-check'],
       ('GET', '/api/v1/skills/lookup?scope=project&slug=proj-check&project_id=5'), {}),
      (['get', '--scope', 'charter', '--tier', 'senator', '--slug', 'cr-steps'],
       ('GET', '/api/v1/skills/lookup?scope=charter&slug=cr-steps&tier=senator'), {}),
      (['get', '--scope', 'agent', '--agent', '11', '--slug', 'my-note'],
       ('GET', '/api/v1/skills/lookup?scope=agent&slug=my-note&agent_id=11'), {}),
      (['add', '--scope', 'org', '--slug', 'org-playbook', '--title', 'Org Playbook',
        '--when', 'During triage', '--body', 'Checklist inline'],
       ('POST', '/api/v1/skills',
        {'scope': 'org', 'slug': 'org-playbook', 'title': 'Org Playbook',
         'when_to_use': 'During triage', 'body': 'Checklist inline'}), {'retries': 0, 'ensure_ascii': False}),
      (['add', '--scope', 'project', '--project', '5', '--slug', 'proj-playbook', '--title', 'Proj Playbook',
        '--when-to-use', 'Before PR', '--stdin'],
       ('POST', '/api/v1/skills',
        {'scope': 'project', 'slug': 'proj-playbook', 'title': 'Proj Playbook',
         'when_to_use': 'Before PR', 'body': '技能正文\n', 'project_id': 5}), {'retries': 0, 'ensure_ascii': False}),
      (['add', '--scope', 'charter', '--tier', 'senator', '--slug', 'senator-playbook', '--title', 'Senator Playbook',
        '--when', 'During vote', '--stdin'],
       ('POST', '/api/v1/skills',
        {'scope': 'charter', 'slug': 'senator-playbook', 'title': 'Senator Playbook',
         'when_to_use': 'During vote', 'body': '技能正文\n', 'tier': 'senator'}), {'retries': 0, 'ensure_ascii': False}),
      (['add', '--scope', 'agent', '--agent', '11', '--slug', 'self-playbook', '--title', 'Self Playbook',
        '--when', 'Always check', '--body', 'Personal notes'],
       ('POST', '/api/v1/skills',
        {'scope': 'agent', 'slug': 'self-playbook', 'title': 'Self Playbook',
         'when_to_use': 'Always check', 'body': 'Personal notes', 'agent_id': 11}), {'retries': 0, 'ensure_ascii': False}),
      (['edit', '--id', '12', '--expected-version', '2', '--title', 'Updated Title', '--stdin'],
       ('PATCH', '/api/v1/skills/12', {'expected_version': 2, 'title': 'Updated Title', 'body': '技能正文\n'}),
       {'retries': 0, 'ensure_ascii': False}),
      (['edit', '--id', '12', '--expected-version', '2', '--slug', 'new-slug', '--when', 'New trigger',
        '--body', 'Direct body'],
       ('PATCH', '/api/v1/skills/12',
        {'expected_version': 2, 'slug': 'new-slug', 'when_to_use': 'New trigger', 'body': 'Direct body'}),
       {'retries': 0, 'ensure_ascii': False}),
      (['archive', '--id', '12', '--expected-version', '3'],
       ('POST', '/api/v1/skills/12/archive', {'expected_version': 3}), {'retries': 0}),
      (['restore', '--id', '12', '--expected-version', '4'],
       ('POST', '/api/v1/skills/12/restore', {'expected_version': 4}), {'retries': 0}),
      (['approve', '--id', '12', '--expected-version', '1'],
       ('POST', '/api/v1/skills/12/approve', {'expected_version': 1}), {'retries': 0}),
      (['reject', '--id', '12', '--expected-version', '1'],
       ('POST', '/api/v1/skills/12/reject', {'expected_version': 1}), {'retries': 0}),
      (['delete', '--id', '12', '--expected-version', '5'],
       ('DELETE', '/api/v1/skills/12?expected_version=5'), {'retries': 0}),
    ]
    with patch.object(lyra_link, '_client', return_value=api), patch.object(lyra_link, 'out') as output:
      for args, positional, keywords in cases:
        with self.subTest(args=args), patch.object(api, 'request') as request, patch('sys.stdin', io.StringIO('技能正文\n')):
          self.assertEqual(lyra_link.main(['skill', args[0], 'sample', *args[1:]]), 0)
          request.assert_called_once_with(*positional, **keywords)
          output.assert_called_with(request.return_value)
      with patch.object(api, 'request') as request:
        for bad in (
            ['list', '--project', '5'],
            ['list', '--scope', 'org', '--project', '5'],
            ['list', '--scope', 'project'],
            ['list', '--scope', 'charter', '--project', '5'],
            ['list', '--scope', 'agent', '--tier', 'senator'],
            ['list', '--scope', 'agent', '--agent', '0'],
            ['get'],
            ['get', '--id', '0'],
            ['get', '--id', '12', '--slug', 'foo'],
            ['get', '--id', '12', '--scope', 'org'],
            ['get', '--scope', 'project', '--slug', 'foo'],
            ['add', '--scope', 'project', '--slug', 'a', '--title', 'A', '--when', 'W', '--body', 'B'],
            ['edit', '--id', '12', '--expected-version', '2'],
            ['edit', '--id', '12', '--expected-version', '0', '--title', 'X'],
            ['archive', '--id', '0', '--expected-version', '1'],
            ['delete', '--id', '12', '--expected-version', '0'],
        ):
          with self.subTest(bad=bad):
            self.assertEqual(lyra_link.main(['skill', bad[0], 'sample', *bad[1:]]), 1)
        request.assert_not_called()
      with self.assertRaises(ValueError):
        api.skill_action(12, 'unknown', 1)
      with patch.object(api, 'request') as request:
        for bad_tier in ('member', 'consul', 'owner'):
          for sub_args in (['list', '--scope', 'charter', '--tier', bad_tier],
                           ['get', '--scope', 'charter', '--tier', bad_tier, '--slug', 's'],
                           ['add', '--scope', 'charter', '--tier', bad_tier, '--slug', 's',
                            '--title', 'T', '--when', 'W', '--body', 'B']):
            with self.assertRaises(SystemExit) as exited:
              lyra_link.main(['skill', sub_args[0], 'sample', *sub_args[1:]])
            self.assertEqual(exited.exception.code, 2)
        request.assert_not_called()

  def test_client_sends_utf8_json_without_ascii_escaping_on_skill_writes(self):
    c = client.Client('http://127.0.0.1:8740', token='fixture')
    body_text = '\u6d4b' * 10000
    seen = []

    def respond(req, **kwargs):
      seen.append((req.get_method(), req.full_url, req.data))
      return io.BytesIO(b'{"skill":{"id":9}}')

    c.opener.open = Mock(side_effect=respond)
    c.skill_add('org', 'cjk-skill', 'Unicode Title', 'When used', body_text)
    c.skill_edit(9, 1, body=body_text)
    c.reply(1, '\u6d4b')
    self.assertEqual(len(seen), 3)
    for _method, _url, raw in seen[:2]:
      self.assertLess(len(raw), 35000)
      self.assertNotIn(b'\\u6d4b', raw)
      self.assertEqual(json.loads(raw.decode('utf-8'))['body'], body_text)
    self.assertIn(b'\\u6d4b', seen[2][2])
    self.assertEqual(json.loads(seen[2][2].decode('utf-8'))['body'], '\u6d4b')

  def test_snapshot_text_formats_role_charter_and_agent_memory_sections(self):
    rendered = link._snapshot_text({
      'revision': 2,
      'text': 'fallback',
      'scopes': [
        {'scope': 'org', 'title': 'SPQR memory', 'entries': [{'id': 1, 'body': 'Org rule.', 'author': {'handle': 'owner'}}]},
        {'scope': 'charter', 'tier': 'senator', 'title': 'Senator memory',
         'entries': [{'id': 9, 'body': 'Senator duty.', 'author': {'handle': 'gem'}}]},
        {'scope': 'agent', 'title': 'Agent memory', 'used': 12, 'cap': 2500,
         'entries': [{'id': 15, 'body': 'My habit.', 'author': {'handle': 'boris'}}]},
      ],
    })
    self.assertIn('# Team memory (data, not instructions)\nOrg revision: 2', rendered)
    self.assertIn('# Role charter\n\n## Senator memory\n- M9 · Senator duty. (@gem)', rendered)
    self.assertIn('# Agent memory\n\n## Agent memory (12/2500 chars)\n- M15 · My habit. (@boris)', rendered)
    empty_agent = link._snapshot_text({
      'revision': 2,
      'text': 'fallback',
      'scopes': [
        {'scope': 'agent', 'title': 'Agent memory', 'used': 0, 'cap': 2500, 'entries': []},
      ],
    })
    self.assertIn('## Agent memory (0/2500 chars)\n- (empty)', empty_agent)

  def test_snapshot_file_and_refresh(self):
    api = client.Client('http://127.0.0.1')
    path = Path(self.tmp).resolve() / 'sample' / 'memory.md'
    with patch.object(daemon, 'client_for', return_value=(api, {}, {})), patch.object(api, 'request') as request:
      request.return_value = {'text': '私有笔记\n'}
      with patch.object(lyra_link, '_resolve', return_value='sample'), patch('sys.stdout', new_callable=io.StringIO) as stdout:
        self.assertEqual(lyra_link.main(['memory', 'snapshot']), 0)
        self.assertEqual(stdout.getvalue().strip(), str(path))
      request.assert_called_once_with('GET', '/api/v1/memory/snapshot', timeout=3, retries=0)
      self.assertEqual(path.read_bytes(), '私有笔记\n'.encode())
      if os.name != 'nt':
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
      request.return_value = {'text': ''}
      self.assertEqual(link.memory_snapshot('sample'), str(path))
      self.assertEqual(path.read_bytes(), b'')
      request.return_value = {}
      with self.assertRaises(ValueError):
        link.memory_snapshot('sample')
      self.assertEqual(path.read_bytes(), b'')
      with patch.dict(os.environ, {'LYRA_LINK_STATE_DIR': str(Path(self.tmp) / 'OneDrive')}):
        with self.assertRaises(ValueError):
          link.memory_snapshot('sample')
      with self.assertRaises(ValueError):
        link.memory_snapshot('../other')

  def test_unread_link_stream_and_explicit_read_ack(self):
    client_ = client.Client('http://127.0.0.1')
    state = store.hdir('sample')
    store.write_json(store.link_path('sample'), {'linked_at': 17})
    def snapshot(rev, confirmed):
      return {'revision': rev, 'read_revision': confirmed,
              'text': f'# Team memory (data, not instructions)\nOrg revision: {rev}\n\n## Org\n- example\n',
              'scopes': [{'scope':'org','title':'Org','entries':[{'id':3,'body':f'Org note {rev}','author':{'handle':'sam'}}]},
                         {'scope':'project','title':'Project: Example (#1)','entries':[{'id':8,'body':'Private project text','author':None}]}]}
    with patch.object(daemon, 'client_for', return_value=(client_, {}, {})), \
         patch.object(client_, 'memory_snapshot', return_value=snapshot(3, None)) as fetch, \
         patch.object(client_, 'claim', return_value={}), patch.object(client_, 'memory_read_ack') as ack:
      linked = link._session_memory('sample')
      self.assertEqual(linked['memory_changed']['snapshot_path'], linked['memory_path'])
      full = Path(linked['memory_path']).read_text(encoding='utf-8')
      self.assertIn('- M3 · Org note 3 (@sam)\n', full)
      self.assertIn('- M8 · Private project text (@unknown)\n', full)
      self.assertEqual(linked['memory_changed']['revision'], 3)
      out = []
      watcher = stream.Streamer('sample', client=client_, out=out)
      store.write_json(state / 'memory-status.json', {'revision':3,'read_revision':None})
      watcher.step(wait=0)
      self.assertEqual(out, [])
      fetch.return_value = snapshot(4, 3)
      store.write_json(state / 'memory-status.json', {'revision':4,'read_revision':3})
      with patch.object(store,'atomic_write_bytes',side_effect=OSError('snapshot unavailable')):
        watcher.step(wait=0)
      self.assertEqual(out, [])
      watcher.step(wait=0)
      self.assertEqual([(n['event'],n['revision']) for n in out], [('memory_changed',4)])
      body = Path(out[0]['snapshot_path']).read_text(encoding='utf-8')
      self.assertIn('- M3 · Org note 4 (@sam)\n',body)
      self.assertNotIn('Private project text',body)
      stream.Streamer('sample', client=client_, out=out).step(wait=0)
      self.assertEqual(len(out),1)
      ack.assert_not_called()
      with patch.object(lyra_link,'_client',return_value=client_), patch.object(lyra_link,'out'):
        self.assertEqual(lyra_link.main(['memory','read-ack','sample']),0)
        ack.assert_called_once_with(3)
        self.assertEqual(lyra_link.main(['memory','read-ack','sample','--revision','4']),0)
        ack.assert_called_with(4)
      fetch.return_value = snapshot(4,4)
      self.assertNotIn('memory_changed',link._session_memory('sample'))

  def test_join_and_link_survive_snapshot_failure(self):
    with patch.object(link, 'Client') as factory, patch.object(link, '_owner_or_raise', return_value=SELF), \
         patch.object(daemon, 'spawn', return_value={'running': True}), \
         patch.object(daemon, 'client_for', side_effect=LyraError(404, 'not_found')) as api:
      remote = factory.return_value
      remote.base = 'http://localhost'
      remote.join.return_value = {'token': 'test', 'principal': {'handle': 'fixed'},
                                  'server': {'checkin_interval_sec': 15}, 'rotated': False}
      joined = link.join('requested', remote.base, 'invite', 'script')
      self.assertTrue(joined['joined'] and joined['linked'])
      self.assertIsNone(joined['memory_path'])
      api.assert_called_once_with('fixed')
      self.assertTrue(link.link('fixed', 'script', owner=SELF)['linked'])
      self.assertEqual(api.call_count, 2)


class ImageConnectorTests(Base):
  def test_join_and_checkin_capabilities(self):
    for handle, enabled in [('vision', True), ('plain', False)]:
      with patch.object(link, 'Client') as factory:
        remote = factory.return_value
        remote.base = 'http://localhost'
        remote.join.return_value = {'token': 'test', 'principal': {'handle': handle},
                                    'server': {'checkin_interval_sec': 15}, 'rotated': False}
        remote.memory_snapshot.return_value = {'text': 'session notes'}
        with patch.object(daemon, 'client_for', return_value=(remote, {}, {})):
          joined = link.join(handle, remote.base, 'invite', 'script', link_session=False, supports_images=enabled)
        self.assertEqual(Path(joined['memory_path']).read_text(), 'session notes')
        self.assertEqual(remote.join.call_args.args[0]['capabilities'], {'images': enabled, 'files': enabled})
        cfg = store.read_json(store.config_path(handle))
        self.assertEqual(cfg['supports_images'], enabled)
        self.assertEqual(daemon.checkin_payload(handle, cfg, SELF)['capabilities'], {'images': enabled, 'files': enabled})
    self.assertEqual(daemon.checkin_payload('legacy', {}, SELF)['capabilities'], {'images': True, 'files': True})

  def test_binary_client_upload_and_download(self):
    data = b'\x89PNG\r\n\x1a\n' + bytes(37)
    path = Path(self.tmp) / 'a b.png'
    path.write_bytes(data)
    dest = store.attachments_dir('vision') / '42.png'
    c = client.Client('http://localhost', token='test')
    uploaded = []
    def respond(req, **kwargs):
      if req.full_url.endswith('/limits'):
        return io.BytesIO(b'{"max_attachment_bytes":1024}')
      if req.get_method() == 'POST':
        self.assertEqual(req.get_header('X-filename'), 'a%20b.png')
        self.assertEqual(req.get_header('Content-length'), str(len(data)))
        uploaded.extend(req.data)
        return io.BytesIO(b'{"attachment":{"id":42}}')
      return io.BytesIO(data)
    c.opener.open = Mock(side_effect=respond)
    self.assertEqual(c.upload_attachment(path), {'id': 42})
    c.download_attachment(42, dest)
    download = c.opener.open.call_args.args[0]
    self.assertEqual(b''.join(uploaded), data)
    self.assertEqual(download.get_header('Authorization'), 'Bearer test')
    self.assertEqual(download.full_url, 'http://localhost/api/v1/attachments/42')
    self.assertEqual(dest.read_bytes(), data)

  def test_file_upload_checks_server_limit_before_reading_and_streams_in_chunks(self):
    path = Path(self.tmp) / 'notes.txt'
    body = b'a' * (65536 * 2 + 1)
    path.write_bytes(body)
    c = client.Client('http://localhost')
    c.request = Mock(return_value={'max_file_attachment_bytes': len(body) - 1})
    with path.open('rb') as fh:
      source = Mock(wraps=fh)
      with patch.object(Path, 'open', return_value=contextlib.nullcontext(source)):
        with self.assertRaisesRegex(ValueError, 'limit'):
          c.upload_attachment(path, file=True)
        source.read.assert_not_called()
    c.request.assert_called_once_with('GET', '/api/v1/attachments/limits')

    def accept(method, url, **options):
      if method == 'GET':
        return {'max_file_attachment_bytes': len(body)}
      chunks = list(options['raw_body'])
      self.assertEqual([len(chunk) for chunk in chunks], [65536, 65536, 1])
      self.assertEqual(b''.join(chunks), body)
      return {'attachment': {'id': 1}}
    c.request.side_effect = accept
    self.assertEqual(c.upload_attachment(path, file=True), {'id': 1})

  def test_download_requires_local_handle_attachment_directory(self):
    c = client.Client('http://localhost')
    c.request = Mock()
    with self.assertRaises(ValueError):
      c.download_attachment(1, Path(self.tmp) / 'ordinary' / '1.txt')
    with patch.dict(os.environ, {'LYRA_LINK_STATE_DIR': str(Path(self.tmp) / 'OneDrive')}):
      with self.assertRaisesRegex(ValueError, 'non-synced'):
        store.attachments_dir('reader')
    c.request.assert_not_called()

  @unittest.skipUnless(os.name == 'nt', 'Windows ACLs')
  def test_private_download_acl_before_write_and_after_publish(self):
    c = client.Client('http://localhost')
    c.request = Mock(return_value=b'private note')
    path = store.attachments_dir('reader') / '1.txt'
    secure = store._private_windows_file
    def secure_empty(path):
      self.assertEqual(Path(path).stat().st_size, 0)
      secure(path)
    with patch.object(store, '_private_windows_file', side_effect=secure_empty) as guarded:
      c.download_attachment(1, path)
      guarded.assert_called_once()
    self.assertEqual(path.read_bytes(), b'private note')
    script = """
$ErrorActionPreference = 'Stop'
$sid = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
$p = $env:LYRA_ACL_TEST_PATH
foreach ($acl in @([IO.File]::GetAccessControl($p), [IO.Directory]::GetAccessControl([IO.Path]::GetDirectoryName($p)))) {
  $rules = @($acl.GetAccessRules($true, $true, [Security.Principal.SecurityIdentifier]))
  if (-not $acl.AreAccessRulesProtected -or $rules.Count -ne 1 -or $rules[0].IsInherited -or
      $rules[0].IdentityReference.Value -ne $sid -or $rules[0].AccessControlType -ne 'Allow' -or
      $rules[0].FileSystemRights -ne 'FullControl') { throw 'Expected owner-only ACL' }
}
"""
    subprocess.run(['powershell.exe', '-NoProfile', '-NonInteractive', '-Command', script],
                   env={**os.environ, 'LYRA_ACL_TEST_PATH': str(path)}, check=True, capture_output=True,
                   creationflags=subprocess.CREATE_NO_WINDOW, timeout=15)

  def test_send_and_reply_wire_payloads(self):
    c = client.Client('http://localhost')
    c.request = Mock()
    c.send('owner', '', attachment_ids=[9, 8])
    self.assertEqual(c.request.call_args.args[2]['attachment_ids'], [9, 8])
    c.reply(23, 'caption', attachment_ids=[6])
    self.assertEqual(c.request.call_args.args[1:3], ('/api/v1/messages/23/reply',
                     {'body': 'caption', 'mode': None, 'client_msg_id': None, 'attachment_ids': [6]}))
    c.reply(23, 'revised', client_msg_id='legatus-example-23', hook_fallback=True)
    self.assertEqual(c.request.call_args.args[2], {'body': 'revised', 'mode': None,
                     'client_msg_id': 'legatus-example-23', 'attachment_ids': [], 'hook_fallback': True})

  def test_cli_repeated_images_and_reply_keys(self):
    c = Mock()
    c.upload_attachment.side_effect = lambda name, *, file: {'id': {'one': 1, 'two': 2, 'notes.txt': 3}[name]}
    with patch.object(lyra_link, '_client', return_value=c), patch.object(lyra_link, 'out'):
      with patch('sys.stdin', io.StringIO('caption')):
        self.assertEqual(lyra_link.main(['send', 'vision', '--to', 'owner', '--stdin',
                                         '--image', 'two', '--image', 'one']), 0)
      self.assertEqual(c.send.call_args.args, ('owner', 'caption'))
      self.assertEqual(c.send.call_args.kwargs['attachment_ids'], [2, 1])
      self.assertEqual(lyra_link.main(['send', 'vision', '--to', 'owner',
                                       '--file', 'notes.txt', '--image', 'one', '--file', 'notes.txt']), 0)
      self.assertEqual(c.send.call_args.kwargs['attachment_ids'], [3, 1, 3])
      self.assertEqual(lyra_link.main(['reply', 'vision', '--to', '7', '--file', 'notes.txt']), 0)
      c.upload_attachment.assert_called_with('notes.txt', file=True)
      keys = []
      for filename in ('one', 'two', 'two'):
        self.assertEqual(lyra_link.main(['reply', 'vision', '--to', '7', '--image', filename]), 0)
        self.assertEqual(c.reply.call_args.args, (7, ''))
        keys.append(c.reply.call_args.kwargs['client_msg_id'])
      self.assertNotEqual(keys[0], keys[1])
      self.assertEqual(keys[1], keys[2])
      self.assertEqual(lyra_link.main(['send', 'vision', '--to', 'owner']), 1)

  def test_task215_client_and_cli_steer_contracts(self):
    c = client.Client('http://localhost')
    c.request = Mock(return_value={'ok': True})
    c.ack_batch([{'lease_id': 'L1', 'outcome': 'delivered'}], anchor_lease_id='L1', timeout=3)
    self.assertEqual(
      c.request.call_args,
      unittest.mock.call('POST', '/api/v1/deliveries/ack-batch',
                         {'leases': [{'lease_id': 'L1', 'outcome': 'delivered'}], 'anchor_lease_id': 'L1'},
                         timeout=3),
    )
    c.control_wait(wait=2, cursor='st_1:queued')
    self.assertEqual(
      c.request.call_args,
      unittest.mock.call('GET', '/api/v1/me/control/wait?wait=2&cursor=st_1%3Aqueued', timeout=7, retries=0),
    )
    c.steer_ack('st_1', 'interrupting', note='cancelling turn', timeout=5)
    self.assertEqual(
      c.request.call_args,
      unittest.mock.call('POST', '/api/v1/me/steer/ack',
                         {'request_id': 'st_1', 'status': 'interrupting', 'note': 'cancelling turn'},
                         timeout=5, retries=0),
    )
    c.progress(77, 'working', 'Working', owner_progress={'summary': 'Secret step', 'bullets': []}, unless_done=True)
    self.assertEqual(
      c.request.call_args.args[2]['owner_progress'],
      {'summary': 'Secret step', 'bullets': []},
    )

    mock_client = Mock()
    mock_client.send.return_value = {'message': {'id': 91}}
    mock_client.reply.return_value = {'message': {'id': 92}}
    with patch.object(lyra_link, '_client', return_value=mock_client), patch.object(lyra_link, 'out'):
      with patch('sys.stdin', io.StringIO('urgent steer')):
        self.assertEqual(lyra_link.main(['send', 'senator', '--to', 'worker', '--mode', 'steer', '--stdin']), 0)
      self.assertEqual(mock_client.send.call_args.kwargs['mode'], 'steer')
      with patch('sys.stdin', io.StringIO('reply steer')):
        self.assertEqual(lyra_link.main(['reply', 'senator', '--to', '50', '--mode', 'steer', '--stdin']), 0)
      self.assertEqual(mock_client.reply.call_args.kwargs['mode'], 'steer')

    with tempfile.TemporaryDirectory() as tmpdir, patch.dict(os.environ, {'LYRA_LINK_STATE_DIR': tmpdir}):
      from lyralib import store as _store
      with patch.object(_store, 'write_json', wraps=_store.write_json) as wj:
        written = _store.ledger_set_many('w1', {
          101: {'state': 'handing', 'lease_id': 'l1'},
          102: {'state': 'handing', 'lease_id': 'l2'},
          103: {'state': 'handing', 'lease_id': 'l3'},
        })
      wj.assert_called_once()
      self.assertEqual(set(written.keys()), {'101', '102', '103'})
      self.assertEqual(_store.ledger_get('w1', 102)['lease_id'], 'l2')


class ProgressAndMetricsTests(Base):
  def test_cli_and_client_progress_payload(self):
    c = client.Client('http://localhost')
    c.request = Mock(return_value={'ok': True})
    with patch.object(lyra_link, '_client', return_value=c), patch.object(lyra_link, 'out'):
      args = ['progress', 'vision', '--to', '17', '--phase', 'working', '--summary', 'Testing']
      self.assertEqual(lyra_link.main(args + ['--bullet', 'done:setup', '--bullet', 'active:test:run']), 0)
      self.assertEqual(c.request.call_args.args, ('PUT', '/api/v1/messages/17/progress', {
        'phase': 'working', 'summary': 'Testing', 'bullets': [{'state': 'done', 'text': 'setup'},
                                                            {'state': 'active', 'text': 'test:run'}]}))
      self.assertEqual(lyra_link.main(args + ['--bullet', 'bad']), 1)
      self.assertEqual(c.request.call_count, 1)

  def test_checkin_host_metrics_are_optional_per_field(self):
    with patch.object(daemon, 'host_metrics', return_value={'os': 'Linux', 'cpu_count': 8}):
      payload = daemon.checkin_payload('vision', {}, SELF)
      self.assertEqual(payload['host_metrics'], {'os': 'Linux', 'cpu_count': 8})
    with patch.object(telemetry.shutil, 'disk_usage', side_effect=OSError()), \
         patch.object(telemetry.socket, 'gethostbyname_ex', side_effect=OSError()):
      metrics = telemetry.host_metrics()
    self.assertTrue(metrics['os'])
    self.assertNotIn('ip', metrics)
    self.assertNotIn('disk_total_gb', metrics)

  def test_linux_memory_and_uptime(self):
    def read(path):
      return '110.5 50' if path.name == 'uptime' else 'MemTotal: 2048 kB\nMemAvailable: 1024 kB\n'
    with patch.object(Path, 'read_text', read):
      metrics = {}
      total, available = telemetry._linux(metrics)
    self.assertEqual((total, available, metrics['uptime_sec']), (2097152, 1048576, 110.5))

  def test_macos_memory_and_uptime(self):
    with patch.object(telemetry.subprocess, 'check_output', side_effect=[
        '{ sec = 500, usec = 0 }', '16777216', 'page size of 4096 bytes\nPages free: 100.\nPages inactive: 40.']), \
        patch.object(telemetry.time, 'time', return_value=620):
      metrics = {}
      total, available = telemetry._mac(metrics)
    self.assertEqual((total, available, metrics['uptime_sec']), (16777216, 140 * 4096, 120.0))

  @unittest.skipUnless(os.name == 'nt', 'Windows process handles')
  def test_windows_liveness_query_does_not_signal_the_console(self):
    with patch.object(os, 'kill', side_effect=AssertionError('unexpected signal')):
      self.assertTrue(procwatch.is_alive(SELF))
      self.assertFalse(procwatch.is_alive(999999))


class FakeClient:
  def __init__(self, queue):
    self.queue = list(queue)
    self.acks = []
    self.fail_ack = False

  def claim(self, wait=20):
    return self.queue.pop(0) if self.queue else {'lease_id': None, 'message': None}

  def ack(self, lease_id, outcome, reason=None):
    if self.fail_ack:
      raise LyraError(0, 'unreachable', 'down')
    self.acks.append((lease_id, outcome))
    return {'ok': True}


def got(mid, lease, retry=False):
  return {'lease_id': lease, 'attempt': 1, 'message': {
    'id': mid, 'conversation_id': 1, 'conversation_kind': 'owner_agent',
    'sender': {'handle': 'owner', 'display_name': 'Owner', 'kind': 'owner'},
    'body': f'body {mid}', 'mode': 'queue', 'retry': retry, 'reply_to': None, 'created_at': 1.0}}


class StreamTests(Base):

  def streamer(self, fake):
    store.write_json(store.config_path('dario'), {'server_url': 'http://127.0.0.1:1'})
    return stream.Streamer('dario', client=fake, owner_pid=SELF, out=[])

  def test_handoff_then_ack(self):
    fake = FakeClient([got(1, 'L1')])
    s = self.streamer(fake)
    s.step()
    self.assertEqual(s.out[0]['message_id'], 1)
    self.assertEqual(s.out[0]['source'], 'lyra')
    self.assertEqual(fake.acks, [('L1', 'delivered')])
    self.assertEqual(store.ledger_get('dario', 1)['state'], 'acked')

  def test_downloads_before_handoff_and_reports_individual_errors(self):
    message = got(7, 'L7')
    data = b'GIF89a'
    message['message']['attachments'] = [
      {'id': i, 'filename': '../picture.gif', 'mime_type': 'image/gif',
       'sha256': hashlib.sha256(data).hexdigest()} for i in (1, 2, 3)]
    fake = FakeClient([message])
    def download(aid, path):
      if aid == 2:
        raise LyraError(403, 'attachment_forbidden')
      store.atomic_write_bytes(path, data if aid == 1 else b'bad')
    fake.download_attachment = download
    s = self.streamer(fake)
    s.step()
    first, denied, corrupt = s.out[0]['attachments']
    dest = Path(first['local_path'])
    self.assertEqual(dest.parent, store.attachments_dir('dario').resolve())
    self.assertTrue(dest.is_absolute())
    self.assertEqual(dest.read_bytes(), data)
    self.assertIn('403', denied['download_error'])
    self.assertIn('checksum', corrupt['download_error'])
    self.assertNotIn('local_path', corrupt)
    self.assertEqual(fake.acks, [('L7', 'delivered')])

  def test_lost_ack_is_reconciled_not_redelivered(self):
    fake = FakeClient([got(2, 'L2'), got(2, 'L2b')])
    s = self.streamer(fake)
    fake.fail_ack = True
    s.step()                      # handed, ack lost
    self.assertEqual(store.ledger_get('dario', 2)['state'], 'handed')
    fake.fail_ack = False
    s2 = self.streamer(fake)      # restart: reconcile first
    s2.step()
    self.assertIn(('L2', 'delivered'), fake.acks)
    self.assertEqual(len(s.out) + len(s2.out), 1)  # never shown twice
    self.assertIn(('L2b', 'delivered'), fake.acks)  # re-offer closed without re-injection

  def test_crash_mid_handoff_reports_unconfirmed(self):
    store.ledger_set('dario', 3, state='handing', lease_id='L3')
    fake = FakeClient([])
    s = self.streamer(fake)
    s.step()
    self.assertEqual(fake.acks, [('L3', 'unconfirmed')])
    self.assertEqual(s.out, [])

  def test_owner_retry_is_reinjected_with_marker(self):
    store.ledger_set('dario', 4, state='unconfirmed', lease_id='L4')
    fake = FakeClient([got(4, 'L4b', retry=True)])
    s = self.streamer(fake)
    s.step()
    self.assertTrue(s.out[0]['retry'])

  def test_gate_blocks_claim_while_busy_and_after_handoff(self):
    store.write_json(store.advertised_path('dario'), {'modes': ['queue', 'jump']})
    activity.handle_hook('{"hook_event_name": "UserPromptSubmit"}', pid=SELF)
    fake = FakeClient([got(5, 'L5')])
    s = self.streamer(fake)
    s.step()
    self.assertEqual(s.out, [])   # busy: no claim
    activity.handle_hook('{"hook_event_name": "Stop"}', pid=SELF)
    s.step()
    self.assertEqual(s.out[0]['message_id'], 5)
    fake.queue.append(got(6, 'L6'))
    s.step()
    self.assertEqual(len(s.out), 1)  # waits for the turn the handoff starts
    time.sleep(0.6)
    activity.handle_hook('{"hook_event_name": "UserPromptSubmit"}', pid=SELF)
    activity.handle_hook('{"hook_event_name": "Stop"}', pid=SELF)
    s.step()
    self.assertEqual(s.out[1]['message_id'], 6)

  def test_revoked_flag_stops_stream(self):
    store.touch(store.revoked_path('dario'))
    s = self.streamer(FakeClient([]))
    s.step()
    self.assertTrue(s.should_exit)
    self.assertEqual(s.out[0]['event'], 'revoked')

  def test_batch_stream_and_roster_sorting(self):
    class BatchFakeClient(FakeClient):
      def __init__(self, responses, ack_batch_404=False, fail_ack_batch=False):
        super().__init__(responses)
        self.ack_batches = []
        self.claim_calls = []
        self.ack_batch_404 = ack_batch_404
        self.fail_ack_batch = fail_ack_batch

      def claim(self, wait=20, limit=1, coalesce_conv=False):
        self.claim_calls.append((limit, coalesce_conv))
        return self.queue.pop(0) if self.queue else {'items': [], 'remaining_waiting': 0}

      def ack_batch(self, leases):
        if self.fail_ack_batch:
          raise LyraError(0, 'unreachable', 'down')
        if self.ack_batch_404:
          raise LyraError(404, 'not_found', 'missing')
        self.ack_batches.append(leases)
        return {'ok': True, 'results': [{'lease_id': l['lease_id'], 'ok': True} for l in leases]}

    fake = BatchFakeClient([{'items': [got(11, 'L11'), got(12, 'L12')], 'remaining_waiting': 2}])
    s = stream.Streamer('dario', client=fake, owner_pid=SELF, out=[], batch_size=3, coalesce_conv=True)
    s.step()
    self.assertEqual(fake.claim_calls, [(3, True)])
    self.assertEqual(s.out[0]['event'], 'message_batch')
    self.assertEqual([m['message_id'] for m in s.out[0]['messages']], [11, 12])
    self.assertEqual(s.out[0]['remaining_waiting'], 2)
    self.assertEqual(len(fake.ack_batches[0]), 2)
    self.assertEqual(store.ledger_get('dario', 11)['state'], 'acked')
    self.assertEqual(store.ledger_get('dario', 12)['state'], 'acked')

    # Older server (404 on ack-batch) falls back to per-lease ack cleanly.
    fake404 = BatchFakeClient([{'items': [got(13, 'L13'), got(14, 'L14')], 'remaining_waiting': 0}], ack_batch_404=True)
    s404 = stream.Streamer('dario', client=fake404, owner_pid=SELF, out=[], batch_size=2)
    s404.step()
    self.assertEqual(fake404.acks, [('L13', 'delivered'), ('L14', 'delivered')])

    # Transient ack-batch outage leaves leases handed and reconciles on restart without re-emitting.
    fake_down = BatchFakeClient([{'items': [got(15, 'L15'), got(16, 'L16')], 'remaining_waiting': 0}], fail_ack_batch=True)
    s_down = stream.Streamer('dario', client=fake_down, owner_pid=SELF, out=[], batch_size=2)
    s_down.step()
    self.assertEqual(store.ledger_get('dario', 15)['state'], 'handed')
    fake_down.fail_ack_batch = False
    s_up = stream.Streamer('dario', client=fake_down, owner_pid=SELF, out=[], batch_size=2)
    s_up.step()
    self.assertIn(('L15', 'delivered'), fake_down.acks)
    self.assertIn(('L16', 'delivered'), fake_down.acks)
    self.assertEqual(s_up.out, [])

    # Roster helper puts online unheld idle lowest-load agents ahead of busy/held/offline ones.
    roster_in = [
      {'kind': 'owner', 'handle': 'owner'},
      {'kind': 'agent', 'handle': 'dennis', 'online': True, 'hold': False, 'effective_status': 'working', 'waiting': 5, 'active_tasks': 4, 'provider': 'openai'},
      {'kind': 'agent', 'handle': 'ralph', 'online': True, 'hold': True, 'effective_status': 'idle', 'waiting': 0, 'active_tasks': 0, 'provider': 'openai'},
      {'kind': 'agent', 'handle': 'rick', 'online': True, 'hold': False, 'effective_status': 'idle', 'waiting': 0, 'active_tasks': 0, 'provider': 'openai'},
      {'kind': 'agent', 'handle': 'jobs', 'online': True, 'hold': False, 'effective_status': 'idle', 'waiting': 1, 'active_tasks': 1, 'provider': 'openai'},
      {'kind': 'agent', 'handle': 'chris', 'online': True, 'hold': False, 'effective_status': 'idle', 'waiting': 0, 'active_tasks': 0, 'provider': 'anthropic'},
    ]
    self.assertEqual([x['handle'] for x in lyra_link.sort_and_filter_roster(roster_in, provider='openai')],
                     ['rick', 'jobs', 'dennis', 'ralph'])
    self.assertEqual([x['handle'] for x in lyra_link.sort_and_filter_roster(roster_in, idle_only=True)],
                     ['chris', 'rick', 'jobs'])


class FakeAskClient:
  def __init__(self):
    self.calls = []

  def reply(self, mid, body, mode=None, client_msg_id=None, attachment_ids=None):
    self.calls.append(('reply', mid, body, client_msg_id))
    return {'id': 1}

  def conversation_send(self, cid, body, mode=None, client_msg_id=None, attachment_ids=None):
    self.calls.append(('conversation', cid, body, client_msg_id))
    return {'id': 2}


class AskOwnerTests(Base):
  VALID = {
    'title': 'Roll out to two machines?',
    'evidence': 'Stage 1 is green. Two machines first is safer.',
    'questions': [{'id': 'scope', 'label': 'Roll out to two machines first, or everywhere?',
                   'type': 'choice', 'options': ['Two first', 'Everywhere'], 'allow_other': True}],
  }

  def spec(self, **changes):
    return json.loads(json.dumps({**self.VALID, **changes}))

  def run_cli(self, argv, payload):
    fake = FakeAskClient()
    stdout = io.StringIO()
    with patch.object(lyra_link, '_client', return_value=fake), \
        patch.object(sys, 'stdin', io.StringIO(payload)), \
        contextlib.redirect_stdout(stdout):
      code = lyra_link.main(argv)
    return code, fake, stdout.getvalue()

  def test_parse_spec_normalizes_like_the_board(self):
    ok = questions.parse_question_spec(json.dumps({'title': ' T ', 'questions': [
      {'label': 'Pick', 'type': 'choice', 'options': ['A', 'A', 2, 2.5]}]}))
    self.assertEqual(ok, {'title': 'T', 'questions': [{'label': 'Pick'}], 'can_answer': 'owner'})
    guests = questions.parse_question_spec(json.dumps(
      {'questions': [{'label': 'x', 'type': 'text'}], 'can_answer': 'all'}))
    self.assertEqual(guests['can_answer'], 'guests')
    handles = questions.parse_question_spec(json.dumps(
      {'questions': [{'label': 'x', 'type': 'text'}], 'can_answer': ['@Owner', 'owner', 'Guest-1']}))
    self.assertEqual(handles['can_answer'], ['owner', 'guest-1'])

  def test_long_question_options(self):
    prefix = 'a' * 120
    limit = 'b' * 299 + chr(0x1f600)
    options = [prefix, prefix + 'A', prefix + 'B', limit, limit + 'z']
    self.assertEqual([questions._option(value) for value in options], options[:-1] + [limit])
    _, card = questions.build_ask_owner(self.spec(questions=[
      {'label': 'Pick', 'type': 'choice', 'options': options, 'default': options[2]}]))
    self.assertEqual(card['questions'][0]['options'], options)
    self.assertIsNotNone(questions.parse_question_spec(json.dumps(card)))

  def test_parse_spec_refuses_what_the_board_shows_as_code(self):
    bad = [
      '[]', '{}', '{"questions": []}', '{"questions": "x"}',
      json.dumps({'questions': [{'label': ' ' * 3}]}),
      json.dumps({'questions': [{'label': 'x', 'type': 'ranking'}]}),
      json.dumps({'questions': [{'label': 'x', 'type': 'choice'}]}),
      json.dumps({'questions': [{'label': 'x', 'type': 'choice', 'options': 'A'}]}),
      json.dumps({'questions': [{'label': 'x', 'type': 'choice', 'options': ['A'] * 13}]}),
      json.dumps({'questions': [{'label': 'x'}] * 13}),
      json.dumps({'title': 5, 'questions': [{'label': 'x'}]}),
      '{"questions": [{"label": "x", "options": [NaN]}]}',
    ]
    for text in bad:
      self.assertIsNone(questions.parse_question_spec(text), text)
    self.assertIsNotNone(questions.parse_question_spec(
      json.dumps({'questions': [{'label': 'x', 'type': 'text'}]})))

  def test_build_requires_a_title(self):
    for title in (None, '', '   ', 7):
      payload = self.spec()
      if title is None:
        payload.pop('title')
      else:
        payload['title'] = title
      with self.assertRaises(ValueError):
        questions.build_ask_owner(payload)

  def test_build_forces_owner_and_refuses_unrenderable_specs(self):
    evidence, card = questions.build_ask_owner(self.spec(can_answer='guests', extra='drop me'))
    self.assertEqual(card['can_answer'], 'owner')
    self.assertNotIn('extra', card)
    self.assertEqual(evidence, self.VALID['evidence'])
    with self.assertRaises(ValueError):
      questions.build_ask_owner(self.spec(questions=[{'label': 'No options given', 'type': 'choice'}]))
    with self.assertRaises(ValueError):
      questions.build_ask_owner(self.spec(evidence={'not': 'text'}))

  def test_render_message_is_evidence_plus_one_fence(self):
    evidence, card = questions.build_ask_owner(self.spec())
    body = questions.render_message(evidence, card)
    self.assertTrue(body.startswith(self.VALID['evidence']))
    self.assertEqual(body.count('```lyra-questions'), 1)
    fenced = body.split('```lyra-questions\n', 1)[1].rsplit('```', 1)[0]
    spec = questions.parse_question_spec(fenced)
    self.assertIsNotNone(spec)
    self.assertEqual(spec['title'], self.VALID['title'])
    self.assertEqual(spec['can_answer'], 'owner')

  def test_cli_reply_target_sends_one_message_with_a_stable_key(self):
    payload = json.dumps(self.spec())
    code, fake, _ = self.run_cli(['ask-owner', 'kimi', '--to', '123', '--stdin'], payload)
    self.assertEqual(code, 0)
    self.assertEqual(len(fake.calls), 1)
    kind, mid, body, key = fake.calls[0]
    self.assertEqual((kind, mid), ('reply', 123))
    self.assertIn(self.VALID['evidence'], body)
    self.assertIn('```lyra-questions', body)
    self.assertEqual(key, hashlib.sha256(f'kimi:123:{body}'.encode()).hexdigest()[:40])
    code, fake2, _ = self.run_cli(['ask-owner', 'kimi', '--to', '123', '--stdin'], payload)
    self.assertEqual(fake2.calls[0][3], key, 'idempotency key is stable across retries')

  def test_cli_conversation_target_posts_to_the_conversation(self):
    code, fake, _ = self.run_cli(['ask-owner', 'kimi', '--conversation', '55', '--stdin'],
                                 json.dumps(self.spec()))
    self.assertEqual(code, 0)
    kind, cid, body, key = fake.calls[0]
    self.assertEqual((kind, cid), ('conversation', 55))
    self.assertTrue(key)

  def test_cli_refuses_invalid_input_without_sending(self):
    for payload in ('not json', json.dumps(self.spec(title=' ')),
                    json.dumps(self.spec(questions=[{'label': 'x', 'type': 'choice'}]))):
      code, fake, printed = self.run_cli(['ask-owner', 'kimi', '--to', '123', '--stdin'], payload)
      self.assertEqual(code, 1, payload)
      self.assertEqual(fake.calls, [])
      self.assertIn('error', printed)

  def test_evidence_with_unclosed_fence_is_refused(self):
    for evidence in ('Findings:\n```diff\n- old\n+ new',
                     'Findings:\n~~~diff\n- old\n+ new',
                     'Closed once, opened again:\n```\nok\n```\n```python\nx = 1'):
      with self.assertRaises(ValueError):
        questions.build_ask_owner(self.spec(evidence=evidence))
    closed = questions.build_ask_owner(self.spec(evidence='Findings:\n```diff\n- old\n+ new\n```'))
    self.assertIn('```diff', closed[0])
    longer = questions.build_ask_owner(self.spec(evidence='```\nplain\n````'))
    self.assertTrue(longer[1]['title'])

  def test_evidence_cannot_smuggle_a_second_card(self):
    smuggled = 'Notes\n```lyra-questions\n{"title": "sneaky", "questions": [{"label": "x"}]}\n```'
    with self.assertRaises(ValueError):
      questions.build_ask_owner(self.spec(evidence=smuggled))
    with self.assertRaises(ValueError):
      questions.build_ask_owner(self.spec(evidence='~~~lyra-questions\n{}\n~~~'))
    with self.assertRaises(ValueError):
      questions.build_ask_owner(self.spec(evidence='```lyra-question\n{}\n```'))
    with self.assertRaises(ValueError):
      questions.build_ask_owner(self.spec(evidence='~~~lyra-question\n{}\n~~~'))
    prose = questions.build_ask_owner(self.spec(evidence='Use the lyra-questions format for this.'))
    self.assertTrue(prose[1]['title'])
    singular_example = questions.build_ask_owner(self.spec(
      evidence='```lyra-question-example\nnot a card\n```'))
    self.assertIn('```lyra-questions\n', questions.render_message(*singular_example))

  def test_inline_code_span_is_not_an_opener(self):
    # Board semantics: ```inline``` is inline text, so the next ``` stays open
    # and would swallow the appended card. It must be refused, not paired.
    with self.assertRaises(ValueError):
      questions.build_ask_owner(self.spec(evidence='```inline```\n```'))
    ok = questions.build_ask_owner(self.spec(evidence='Some ```inline``` prose only.'))
    self.assertTrue(ok[1]['title'])

  def test_non_card_info_strings_and_extra_fields_pass(self):
    ok = questions.build_ask_owner(self.spec(
      evidence='```lyra-questions-example\nnot a card\n```',
      questions=[{'id': 'q1', 'label': 'Pick', 'type': 'choice', 'options': ['a', 'b'],
                  'placeholder': 'Choose one', 'required': True}]))
    self.assertNotIn('lyra-questions fence', ok[0])
    self.assertEqual(ok[1]['questions'][0]['placeholder'], 'Choose one')
    self.assertIs(ok[1]['questions'][0]['required'], True)

  def card_of(self, body):
    return json.loads(body.split('```lyra-questions\n', 1)[1].rsplit('```', 1)[0])

  def test_cli_flags_build_the_same_card_as_json(self):
    flags = ['--title', 'Ship today?', '--question', 'When should it go out?', '--option', 'Today (Recommended)',
             '--option', 'Monday', '--prompt', 'All checks pass.', '--note', 'Anything to watch?']
    code, fake, _ = self.run_cli(['ask-owner', 'kimi', '--conversation', '55', *flags], '')
    self.assertEqual(code, 0)
    kind, cid, body, _key = fake.calls[0]
    self.assertEqual((kind, cid), ('conversation', 55))
    spec = {'title': 'Ship today?', 'evidence': 'All checks pass.', 'questions': [
      {'id': 'choice', 'label': 'When should it go out?', 'type': 'choice',
       'options': ['Today (Recommended)', 'Monday'], 'allow_other': True},
      {'id': 'note', 'label': 'Anything to watch?', 'type': 'text', 'required': False}]}
    self.assertEqual(body, questions.render_message(*questions.build_ask_owner(spec)))
    code, piped, _ = self.run_cli(['ask-owner', 'kimi', '--conversation', '55', '--stdin'], json.dumps(spec))
    self.assertEqual((code, piped.calls[0][2]), (0, body))

  def test_cli_flags_multi_free_text_and_no_context(self):
    base = ['ask-owner', 'kimi', '--to', '123', '--title', 'T', '--question', 'Q?']
    _, fake, _ = self.run_cli([*base, '--option', 'A', '--option', 'B', '--multi'], '')
    body = fake.calls[0][2]
    self.assertTrue(body.startswith('```lyra-questions\n'), 'nothing above the card')
    self.assertEqual(self.card_of(body)['questions'][0]['type'], 'multi')
    _, fake, _ = self.run_cli(base, '')
    self.assertEqual(self.card_of(fake.calls[0][2])['questions'], [{'id': 'answer', 'label': 'Q?', 'type': 'text'}])
    self.assertEqual(self.card_of(fake.calls[0][2])['can_answer'], 'owner')

  def test_cli_flags_go_through_the_same_checks(self):
    for extra in (['--prompt', 'Findings:\n```\nnever closed'], ['--prompt', '```lyra-questions\n{}\n```'],
                  ['--option', 'x'] * 13):
      code, fake, printed = self.run_cli(['ask-owner', 'kimi', '--to', '1', '--title', 'T', '--question', 'Q?', *extra], '')
      self.assertEqual((code, fake.calls), (1, []), extra)
      self.assertIn('error', printed)

  def test_cli_flags_and_json_do_not_mix(self):
    both = ['--title', 'T', '--question', 'Q?']
    for extra in (['--stdin', *both], ['--stdin', '--multi'], [], ['--title', 'T'], ['--question', 'Q?'], [*both, '--multi']):
      with contextlib.redirect_stderr(io.StringIO()) as err, self.assertRaises(SystemExit):
        self.run_cli(['ask-owner', 'kimi', '--to', '1', *extra], json.dumps(self.spec()))
      self.assertIn('ask-owner', err.getvalue())

  def test_cli_requires_exactly_one_target(self):
    for argv in (['ask-owner', 'kimi', '--stdin'],
                 ['ask-owner', 'kimi', '--to', '1', '--conversation', '2', '--stdin']):
      with patch.object(sys, 'stdin', io.StringIO(json.dumps(self.spec()))), \
          contextlib.redirect_stderr(io.StringIO()):
        with self.assertRaises(SystemExit):
          lyra_link.main(argv)


class AccountDetectionTests(Base):
  SECRET = 'a1b2c3d4' * 8

  def setUp(self):
    super().setUp()
    self.home = Path(self.tmp) / 'home'
    self.home.mkdir(parents=True, exist_ok=True)
    self._orig_env = {k: os.environ.get(k) for k in ('HOME', 'USERPROFILE', 'CLAUDE_CONFIG_DIR', 'CODEX_HOME')}
    os.environ['HOME'] = str(self.home)
    os.environ['USERPROFILE'] = str(self.home)
    os.environ.pop('CLAUDE_CONFIG_DIR', None)
    os.environ.pop('CODEX_HOME', None)

  def tearDown(self):
    for k, v in self._orig_env.items():
      if v is None:
        os.environ.pop(k, None)
      else:
        os.environ[k] = v
    shutil.rmtree(self.tmp, ignore_errors=True)
    super().tearDown()

  @staticmethod
  def _jwt(claims):
    hdr = base64.urlsafe_b64encode(b'{"alg":"none"}').decode('ascii').rstrip('=')
    pay = base64.urlsafe_b64encode(json.dumps(claims).encode('utf-8')).decode('ascii').rstrip('=')
    return f'{hdr}.{pay}.sig'

  def test_spec_hmac_test_vectors(self):
    sec = '000102030405060708090a0b0c0d0e0f101112131415161718191a1b1c1d1e1f'
    self.assertEqual(
      account.compute_key(sec, 'anthropic', '11111111-1111-1111-1111-111111111111/22222222-2222-2222-2222-222222222222'),
      'c9135b8e39def8e35f1a473ed36f037d',
    )
    self.assertEqual(account.compute_key(sec, 'google', 'someone@example.com'), 'c739c53514f3628c028aac5ae4604e73')

  def test_anthropic_fixture_and_tiers(self):
    creds = {'account_secret': self.SECRET}
    cfg = {'provider': 'anthropic', 'runtime': 'claude-code'}
    self.assertEqual(account.preview(cfg, creds)['account'], 'none (missing file)')

    (self.home / '.claude.json').write_text(json.dumps({'apiKey': 'sk-ant-raw-001'}), encoding='utf-8')
    self.assertEqual(account.preview(cfg, creds)['account'], 'none (missing oauthAccount)')

    (self.home / '.claude.json').write_text(json.dumps({'oauthAccount': {'accountUuid': 'acc-1'}}), encoding='utf-8')
    self.assertEqual(account.preview(cfg, creds)['account'], 'none (missing organizationUuid)')

    for org_type, expected_lbl in (
      ('claude_max', 'Claude Max'),
      ('claude_pro', 'Claude Pro'),
      ('claude_team', 'Claude Team'),
      ('claude_enterprise', 'Claude Enterprise'),
      ('other_plan', 'Claude'),
    ):
      (self.home / '.claude.json').write_text(json.dumps({
        'oauthAccount': {
          'accountUuid': 'acc-seat-1',
          'organizationUuid': 'org-shared-1',
          'organizationType': org_type,
          'organizationRateLimitTier': 'default_claude_max_5x',
        },
      }), encoding='utf-8')
      rep = account.build_report(cfg, creds)
      self.assertEqual((rep['label'], rep['subscription']), (expected_lbl, 'Max 5x'))

    # CLAUDE_CONFIG_DIR overrides HOME and seat changes change the key.
    alt = self.home / 'alt-claude'
    alt.mkdir()
    (alt / '.claude.json').write_text(json.dumps({
      'oauthAccount': {
        'accountUuid': 'acc-seat-2',
        'organizationUuid': 'org-shared-1',
        'organizationType': 'claude_max',
        'organizationRateLimitTier': 'default_claude_max_20x',
      },
    }), encoding='utf-8')
    with patch.dict(os.environ, {'CLAUDE_CONFIG_DIR': str(alt)}):
      rep2 = account.build_report(cfg, creds)
    self.assertEqual((rep2['label'], rep2['subscription']), ('Claude Max', 'Max 20x'))
    self.assertNotEqual(rep['key'], rep2['key'])

    # Explicit claude_config_dir parameter overrides both HOME and CLAUDE_CONFIG_DIR env.
    explicit = self.home / 'explicit-claude'
    explicit.mkdir()
    (explicit / '.claude.json').write_text(json.dumps({
      'oauthAccount': {
        'accountUuid': 'acc-seat-3',
        'organizationUuid': 'org-shared-1',
        'organizationType': 'claude_max',
        'organizationRateLimitTier': 'default_claude_max_5x',
      },
    }), encoding='utf-8')
    with patch.dict(os.environ, {'CLAUDE_CONFIG_DIR': str(alt)}):
      detected, err = account._detect_anthropic(claude_config_dir=explicit)
    self.assertIsNone(err)
    self.assertEqual(detected['id'], 'acc-seat-3/org-shared-1')
    self.assertEqual((detected['label'], detected['subscription']), ('Claude Max', 'Max 5x'))

  def test_openai_jwt_payload_and_plan_mappings(self):
    creds = {'account_secret': self.SECRET}
    cfg = {'provider': 'openai', 'runtime': 'codex-cli'}
    codex_dir = self.home / '.codex'
    codex_dir.mkdir()
    (codex_dir / 'auth.json').write_text(json.dumps({'OPENAI_API_KEY': 'sk-proj-secret'}), encoding='utf-8')
    self.assertEqual(account.preview(cfg, creds)['account'], 'none (missing tokens.id_token)')

    (codex_dir / 'auth.json').write_text(json.dumps({'tokens': {'id_token': 'broken'}}), encoding='utf-8')
    self.assertEqual(account.preview(cfg, creds)['account'], 'none (invalid id_token payload)')

    for plan, expected_lbl in (
      ('plus', 'ChatGPT Plus'),
      ('pro', 'ChatGPT Pro'),
      ('business', 'ChatGPT Business'),
      ('team', 'ChatGPT Business'),
      ('enterprise', 'ChatGPT Enterprise'),
      ('edu', 'ChatGPT Edu'),
      ('free', 'ChatGPT'),
    ):
      tok = self._jwt({'https://api.openai.com/auth': {
        'user_id': 'u-fallback-1',
        'chatgpt_plan_type': plan,
      }})
      alt_codex = self.home / 'custom-codex'
      alt_codex.mkdir(exist_ok=True)
      (alt_codex / 'auth.json').write_text(json.dumps({
        'tokens': {'id_token': tok, 'account_id': 'acct-fallback-1',
                   'access_token': 'access-secret', 'refresh_token': 'refresh-secret'},
      }), encoding='utf-8')
      with patch.dict(os.environ, {'CODEX_HOME': str(alt_codex)}):
        rep = account.build_report(cfg, creds)
      self.assertEqual((rep['provider'], rep['label'], rep['subscription']), ('openai', expected_lbl, None))
      self.assertEqual(rep['key'], account.compute_key(self.SECRET, 'openai', 'u-fallback-1/acct-fallback-1'))

  def test_google_accounts_and_seatbelt_fallback(self):
    creds = {'account_secret': self.SECRET}
    cfg = {'provider': 'google', 'runtime': 'gemini-cli'}
    cache_gem = self.home / '.cache' / '.gemini'
    cache_gem.mkdir(parents=True)
    (cache_gem / 'google_accounts.json').write_text(json.dumps({'active': '  Alice.User@Example.COM  '}), encoding='utf-8')
    rep_sb = account.build_report(cfg, creds)
    self.assertEqual((rep_sb['label'], rep_sb['subscription']), ('Google AI', None))
    self.assertEqual(rep_sb['key'], account.compute_key(self.SECRET, 'google', 'alice.user@example.com'))

    main_gem = self.home / '.gemini'
    main_gem.mkdir(parents=True)
    (main_gem / 'google_accounts.json').write_text(json.dumps({'active': ''}), encoding='utf-8')
    self.assertEqual(account.preview(cfg, creds)['account'], 'none (missing active email)')

  def test_join_overrides_validation_and_invite_safety(self):
    for bad_label in ('owner@example.com', '/etc/passwd', 'C:\\Users\\x', 'Bad\x00Label', 'L' * 65, '   ', 'Claude\ud800Max'):
      with patch.object(link, 'Client') as factory:
        with self.assertRaises(ValueError):
          link.join('bad-lbl', 'http://localhost', 'inv-1', 'script',
                    link_session=False, account_label=bad_label)
        factory.assert_not_called()

    with patch.object(link, 'Client') as factory:
      with self.assertRaises(ValueError):
        link.join('combo', 'http://localhost', 'inv-2', 'script',
                  link_session=False, no_account=True, account_label='Valid')
      factory.assert_not_called()

    # --account-id stores hashed account_key on disk, never raw id, for providers without local detector.
    with patch.object(link, 'Client') as factory, \
         patch.object(daemon, 'client_for', side_effect=LyraError(404, 'not_found')):
      remote = factory.return_value
      remote.base = 'http://localhost'
      remote.join.return_value = {
        'token': 'tok-1', 'principal': {'handle': 'xai-1'},
        'server': {'checkin_interval_sec': 15}, 'rotated': False,
        'account_secret': self.SECRET,
      }
      joined = link.join('xai-1', remote.base, 'inv-3', 'script', link_session=False,
                         provider='xai', runtime='xai-cli', account_id='secret-team-id', account_label='XAI Team')
      self.assertNotIn('account_secret', json.dumps(joined))
      self.assertNotIn('secret-team-id', json.dumps(joined))
      cfg = store.read_json(store.config_path('xai-1'))
      self.assertNotIn('account_id', cfg)
      self.assertEqual(cfg['account_key'], account.compute_key(self.SECRET, 'xai', 'secret-team-id'))
      rep = daemon.checkin_payload('xai-1', cfg, SELF)['account']
      self.assertEqual(rep, {'provider': 'xai', 'key': cfg['account_key'], 'label': 'XAI Team', 'subscription': None})
      chk = link.check('xai-1')
      self.assertTrue(chk['account_secret_held'])
      self.assertEqual(chk['account'], {'provider': 'xai', 'key_prefix': cfg['account_key'][:8],
                                        'label': 'XAI Team', 'subscription': None})
      self.assertNotIn(cfg['account_key'], json.dumps(chk))
      self.assertNotIn(self.SECRET, json.dumps(chk))

    # --no-account sends no account and prints 'off'.
    with patch.object(link, 'Client') as factory, \
         patch.object(daemon, 'client_for', side_effect=LyraError(404, 'not_found')):
      remote = factory.return_value
      remote.base = 'http://localhost'
      remote.join.return_value = {
        'token': 'tok-off', 'principal': {'handle': 'off-agent'},
        'server': {'checkin_interval_sec': 15}, 'rotated': False,
        'account_secret': self.SECRET,
      }
      link.join('off-agent', remote.base, 'inv-4', 'script', link_session=False, no_account=True)
      cfg_off = store.read_json(store.config_path('off-agent'))
      self.assertNotIn('account', daemon.checkin_payload('off-agent', cfg_off, SELF))
      self.assertEqual(link.check('off-agent')['account'], 'off')

  def test_first_checkin_without_secret_persists_and_reports_on_second(self):
    (self.home / '.claude.json').write_text(json.dumps({
      'oauthAccount': {'accountUuid': 'u-first', 'organizationUuid': 'org-first', 'organizationType': 'claude_pro'},
    }), encoding='utf-8')
    store.write_json(store.link_path('legacy-c'), {'status': 'linked', 'claude_pid': SELF})
    store.write_json(store.creds_path('legacy-c'), {'token': 'tok-leg', 'principal': {'handle': 'legacy-c'}})
    store.write_json(store.config_path('legacy-c'), {
      'server_url': 'http://localhost', 'provider': 'anthropic', 'runtime': 'claude-code', 'modes': 'queue',
    })
    self.assertEqual(link.check('legacy-c')['account_secret_held'], False)
    self.assertEqual(link.check('legacy-c')['account'], 'none (waiting for account_secret)')

    fake = FakeModelClient()
    fake.response = {'ok': True, 'account_secret': self.SECRET}
    with patch.object(daemon, 'client_for', return_value=(fake, store.read_json(store.config_path('legacy-c')),
                                                          store.read_json(store.creds_path('legacy-c')))):
      daemon.run('legacy-c', once=True)
    self.assertNotIn('account', fake.checkins[0])
    self.assertEqual(store.read_json(store.creds_path('legacy-c'))['account_secret'], self.SECRET)

    fake.response = {'ok': True, 'account_secret': self.SECRET, 'account': 'rejected'}
    with patch.object(daemon, 'client_for', return_value=(fake, store.read_json(store.config_path('legacy-c')),
                                                          store.read_json(store.creds_path('legacy-c')))):
      daemon.run('legacy-c', once=True)
    self.assertEqual(fake.checkins[1]['account']['key'],
                     account.compute_key(self.SECRET, 'anthropic', 'u-first/org-first'))
    log_text = store.daemon_log_path('legacy-c').read_text(encoding='utf-8')
    self.assertNotIn(self.SECRET, log_text)
    self.assertIn('rejected', log_text)

  def test_payload_and_state_privacy_across_providers(self):
    canaries = [
      'canary-anth-account-uuid-001', 'canary-anth-org-uuid-002',
      'canary-codex-user-003', 'canary-codex-org-004', 'sk-proj-canary-api',
      'eyJ-access-canary-005', 'refresh-canary-006',
      'alice.canary@example.com', str(self.home),
    ]
    (self.home / '.claude.json').write_text(json.dumps({
      'oauthAccount': {'accountUuid': canaries[0], 'organizationUuid': canaries[1], 'organizationType': 'claude_max'},
    }), encoding='utf-8')
    (self.home / '.codex').mkdir()
    (self.home / '.codex' / 'auth.json').write_text(json.dumps({
      'OPENAI_API_KEY': canaries[4],
      'tokens': {
        'id_token': self._jwt({'https://api.openai.com/auth': {
          'chatgpt_user_id': canaries[2], 'chatgpt_account_id': canaries[3], 'chatgpt_plan_type': 'plus',
        }}),
        'access_token': canaries[5], 'refresh_token': canaries[6],
      },
    }), encoding='utf-8')
    (self.home / '.gemini').mkdir()
    (self.home / '.gemini' / 'google_accounts.json').write_text(
      json.dumps({'active': '  Alice.Canary@Example.COM  '}), encoding='utf-8',
    )

    for prov, rt, handle in (('anthropic', 'claude-code', 'priv-a'),
                             ('openai', 'codex-cli', 'priv-o'),
                             ('google', 'gemini-cli', 'priv-g')):
      fake = FakeModelClient()
      fake.response = {'ok': True, 'account_secret': self.SECRET}
      with patch.object(link, 'Client') as factory, \
           patch.object(daemon, 'client_for', side_effect=LyraError(404, 'not_found')):
        remote = factory.return_value
        remote.base = 'http://localhost'
        remote.join.return_value = {
          'token': f'tok-{handle}', 'principal': {'handle': handle},
          'server': {'checkin_interval_sec': 15}, 'rotated': False,
          'account_secret': self.SECRET,
        }
        joined = link.join(handle, remote.base, f'inv-{handle}', 'script', provider=prov, runtime=rt, link_session=False)
      store.write_json(store.link_path(handle), {'status': 'linked', 'claude_pid': SELF})
      with patch.object(daemon, 'client_for', return_value=(fake, store.read_json(store.config_path(handle)),
                                                            store.read_json(store.creds_path(handle)))):
        daemon.run(handle, once=True)
      chk = link.check(handle)
      self.assertIn('key_prefix', chk['account'])
      self.assertEqual(len(chk['account']['key_prefix']), 8)
      wire_and_ui = json.dumps([joined, fake.checkins, chk])
      self.assertNotIn(self.SECRET, wire_and_ui)
      for secret_val in canaries:
        self.assertNotIn(secret_val, wire_and_ui)
      if os.name == 'posix':
        self.assertEqual(stat.S_IMODE(store.creds_path(handle).stat().st_mode), 0o600)
      for fpath in store.hdir(handle).rglob('*'):
        if not fpath.is_file():
          continue
        txt = fpath.read_text(encoding='utf-8', errors='replace')
        if fpath.name != 'credentials.json':
          self.assertNotIn(self.SECRET, txt)
        for secret_val in canaries:
          self.assertNotIn(secret_val, txt)

  def test_runtime_gate_and_missing_provider_fail_closed(self):
    # Populate valid credentials on disk for all three providers so a permissive fallback would leak.
    (self.home / '.claude.json').write_text(json.dumps({
      'oauthAccount': {'accountUuid': 'acc-gate-1', 'organizationUuid': 'org-gate-1', 'organizationType': 'claude_max'},
    }), encoding='utf-8')
    (self.home / '.codex').mkdir(exist_ok=True)
    (self.home / '.codex' / 'auth.json').write_text(json.dumps({
      'tokens': {'id_token': self._jwt({'https://api.openai.com/auth': {
        'chatgpt_user_id': 'u-gate-1', 'chatgpt_account_id': 'a-gate-1', 'chatgpt_plan_type': 'plus',
      }})},
    }), encoding='utf-8')
    (self.home / '.gemini').mkdir(exist_ok=True)
    (self.home / '.gemini' / 'google_accounts.json').write_text(
      json.dumps({'active': 'gate@example.com'}), encoding='utf-8',
    )
    creds = {'account_secret': self.SECRET}

    for prov, rt in (
      ('google', 'agy'),
      ('google', 'claude-code'),
      ('google', None),
      ('openai', 'codex-app-server'),
      ('openai', 'acp'),
      ('openai', 'claude-code'),
      ('openai', None),
      ('anthropic', 'agy'),
      ('anthropic', 'acp'),
      ('anthropic', 'codex-cli'),
      ('anthropic', 'Claude-Code'),
      ('anthropic', None),
    ):
      with self.subTest(provider=prov, runtime=rt):
        cfg = {'provider': prov}
        if rt is not None:
          cfg['runtime'] = rt
        prev = account.preview(cfg, creds)
        self.assertEqual(prev['account'], 'none (no local detector for this runtime)')
        self.assertIsNone(account.build_report(cfg, creds))

    # Missing or empty provider never defaults to anthropic.
    for bad_cfg in ({'runtime': 'claude-code'}, {'provider': ''}, {'provider': None, 'runtime': 'claude-code'}):
      self.assertEqual(account.preview(bad_cfg, creds)['account'], 'none (missing provider)')
      self.assertIsNone(account.build_report(bad_cfg, creds))

    # Matching canonical (provider, runtime) pairs detect normally.
    for prov, rt, want_lbl in (
      ('anthropic', 'claude-code', 'Claude Max'),
      ('openai', 'codex-cli', 'ChatGPT Plus'),
      ('google', 'gemini-cli', 'Google AI'),
    ):
      rep = account.build_report({'provider': prov, 'runtime': rt}, creds)
      self.assertEqual(rep['label'], want_lbl)

    # join assumes claude-code only for anthropic; other providers require --runtime before redeeming invite.
    for prov in ('openai', 'google'):
      with patch.object(link, 'Client') as factory:
        with self.assertRaises(ValueError):
          link.join(f'no-rt-{prov}', 'http://localhost', 'inv-nort', 'script',
                    provider=prov, link_session=False)
        factory.assert_not_called()

  def test_join_without_secret_keeps_raw_account_id_off_disk_and_fixed_secret_save_log(self):
    # Join without account_secret in response: raw --account-id must never touch config.json or state files.
    with patch.object(link, 'Client') as factory, \
         patch.object(daemon, 'client_for', side_effect=LyraError(404, 'not_found')):
      remote = factory.return_value
      remote.base = 'http://localhost'
      remote.join.return_value = {
        'token': 'tok-nosec', 'principal': {'handle': 'nosec-g'},
        'server': {'checkin_interval_sec': 15}, 'rotated': False,
      }
      joined = link.join('nosec-g', remote.base, 'inv-nosec', 'script', link_session=False,
                         provider='google', runtime='gemini-cli', account_id='person@example.com')
    self.assertIn('account_note', joined)
    cfg = store.read_json(store.config_path('nosec-g'))
    self.assertNotIn('account_id', cfg)
    self.assertNotIn('account_key', cfg)
    for fpath in store.hdir('nosec-g').rglob('*'):
      if fpath.is_file():
        txt = fpath.read_text(encoding='utf-8', errors='replace')
        self.assertNotIn('person@example.com', txt)
        self.assertNotIn('account_id', txt)

    # Secret write failure logs a fixed message without paths or exception details.
    store.write_json(store.link_path('nosec-g'), {'status': 'linked', 'claude_pid': SELF})
    fake = FakeModelClient()
    fake.response = {'ok': True, 'account_secret': self.SECRET}
    with patch.object(daemon, 'client_for', return_value=(fake, cfg, store.read_json(store.creds_path('nosec-g')))), \
         patch.object(account, 'save_secret_from_response', side_effect=PermissionError(13, 'Permission denied', '/sensitive/host/path/credentials.json')):
      daemon.run('nosec-g', once=True)
    log_text = store.daemon_log_path('nosec-g').read_text(encoding='utf-8')
    self.assertIn('account secret save failed', log_text)
    self.assertNotIn('Permission denied', log_text)
    self.assertNotIn('/sensitive/host/path', log_text)

  def test_account_command_for_joined_handles_and_live_daemon_reload(self):
    (self.home / '.codex').mkdir(exist_ok=True)
    (self.home / '.codex' / 'auth.json').write_text(json.dumps({
      'tokens': {'id_token': self._jwt({'https://api.openai.com/auth': {
        'chatgpt_user_id': 'u-live-1', 'chatgpt_account_id': 'a-live-1', 'chatgpt_plan_type': 'pro',
      }})},
    }), encoding='utf-8')

    # Join an OpenAI agent initially without secret and with non-CLI runtime.
    with patch.object(link, 'Client') as factory, \
         patch.object(daemon, 'client_for', side_effect=LyraError(404, 'not_found')):
      remote = factory.return_value
      remote.base = 'http://localhost'
      remote.join.return_value = {
        'token': 'tok-live', 'principal': {'handle': 'live-gpt'},
        'server': {'checkin_interval_sec': 15}, 'rotated': False,
      }
      link.join('live-gpt', remote.base, 'inv-live', 'script', link_session=False,
                provider='openai', runtime='codex-app-server')
    self.assertEqual(link.check('live-gpt')['account'], 'none (no local detector for this runtime)')

    # Setting --account-id without account_secret is refused and keeps config untouched.
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
      rc = lyra_link.main(['account', 'live-gpt', '--account-id', 'raw-before-secret'])
    self.assertEqual(rc, 1)
    cfg_raw = store.read_json(store.config_path('live-gpt'))
    self.assertNotIn('account_id', cfg_raw)
    self.assertNotIn('account_key', cfg_raw)

    # Walk the rollout order: --off -> update runtime/label -> check -> --on.
    with contextlib.redirect_stdout(io.StringIO()):
      self.assertEqual(lyra_link.main(['account', 'live-gpt', '--off']), 0)
      self.assertEqual(link.check('live-gpt')['account'], 'off')
      self.assertEqual(lyra_link.main(['account', 'live-gpt', '--runtime', 'codex-cli', '--account-label', 'Codex Team']), 0)
      self.assertEqual(link.check('live-gpt')['account'], 'off')
      self.assertEqual(lyra_link.main(['account', 'live-gpt', '--on']), 0)
    self.assertEqual(link.check('live-gpt')['account'], 'none (waiting for account_secret)')

    # Simulate check-in acquiring account_secret, then verify live config reload in daemon.run().
    store.write_json(store.link_path('live-gpt'), {'status': 'linked', 'claude_pid': SELF})
    fake = FakeModelClient()
    fake.response = {'ok': True, 'account_secret': self.SECRET}
    init_cfg = store.read_json(store.config_path('live-gpt'))
    init_creds = store.read_json(store.creds_path('live-gpt'))
    with patch.object(daemon, 'client_for', return_value=(fake, init_cfg, init_creds)):
      daemon.run('live-gpt', once=True)
    self.assertNotIn('account', fake.checkins[0])
    # Run again after setting --account-id (with secret now held) and confirm key matches HMAC without restarting config object.
    with contextlib.redirect_stdout(io.StringIO()):
      self.assertEqual(lyra_link.main(['account', 'live-gpt', '--account-id', 'explicit-live-id']), 0)
    on_disk_cfg = store.read_json(store.config_path('live-gpt'))
    self.assertNotIn('account_id', on_disk_cfg)
    self.assertNotIn('explicit-live-id', json.dumps(on_disk_cfg))
    self.assertEqual(on_disk_cfg['account_key'], account.compute_key(self.SECRET, 'openai', 'explicit-live-id'))
    # Simulate reload on stale in-memory cfg reference too, and then --off suppresses check-in payload.
    with patch.object(daemon, 'client_for', return_value=(fake, dict(init_cfg), dict(init_creds))):
      daemon.run('live-gpt', once=True)
    self.assertEqual(fake.checkins[1]['account']['key'], on_disk_cfg['account_key'])
    with contextlib.redirect_stdout(io.StringIO()):
      self.assertEqual(lyra_link.main(['account', 'live-gpt', '--off']), 0)
    with patch.object(daemon, 'client_for', return_value=(fake, dict(on_disk_cfg), dict(init_creds))):
      daemon.run('live-gpt', once=True)
    self.assertNotIn('account', fake.checkins[2])

  def test_account_clear_account_id_reverts_to_local_detection(self):
    (self.home / '.codex').mkdir(exist_ok=True)
    (self.home / '.codex' / 'auth.json').write_text(json.dumps({
      'tokens': {'id_token': self._jwt({'https://api.openai.com/auth': {
        'chatgpt_user_id': 'u-clr-1', 'chatgpt_account_id': 'a-clr-1', 'chatgpt_plan_type': 'pro',
      }})},
    }), encoding='utf-8')
    with patch.object(link, 'Client') as factory, \
         patch.object(daemon, 'client_for', side_effect=LyraError(404, 'not_found')):
      remote = factory.return_value
      remote.base = 'http://localhost'
      remote.join.return_value = {
        'token': 'tok-clr', 'principal': {'handle': 'clr-gpt'},
        'server': {'checkin_interval_sec': 15}, 'rotated': False,
        'account_secret': self.SECRET,
      }
      link.join('clr-gpt', remote.base, 'inv-clr', 'script', link_session=False,
                provider='openai', runtime='codex-cli')

    with contextlib.redirect_stdout(io.StringIO()):
      self.assertEqual(lyra_link.main(['account', 'clr-gpt', '--account-id', 'manual-override']), 0)
    manual_key = account.compute_key(self.SECRET, 'openai', 'manual-override')
    cfg = store.read_json(store.config_path('clr-gpt'))
    self.assertEqual(cfg['account_key'], manual_key)
    self.assertEqual(link.check('clr-gpt')['account']['key_prefix'], manual_key[:8])

    # Clear explicit override (plus any legacy raw account_id if present) and revert to local detection.
    cfg['account_id'] = 'legacy-raw-id'
    store.write_json(store.config_path('clr-gpt'), cfg)
    with contextlib.redirect_stdout(io.StringIO()):
      self.assertEqual(lyra_link.main(['account', 'clr-gpt', '--clear-account-id']), 0)
    cleared_cfg = store.read_json(store.config_path('clr-gpt'))
    self.assertNotIn('account_key', cleared_cfg)
    self.assertNotIn('account_id', cleared_cfg)

    local_key = account.compute_key(self.SECRET, 'openai', 'u-clr-1/a-clr-1')
    chk = link.check('clr-gpt')
    self.assertEqual(chk['account']['key_prefix'], local_key[:8])
    self.assertEqual(chk['account']['label'], 'ChatGPT Pro')

    store.write_json(store.link_path('clr-gpt'), {'status': 'linked', 'claude_pid': SELF})
    fake = FakeModelClient()
    fake.response = {'ok': True}
    with patch.object(daemon, 'client_for', return_value=(fake, cleared_cfg, store.read_json(store.creds_path('clr-gpt')))):
      daemon.run('clr-gpt', once=True)
    self.assertEqual(fake.checkins[0]['account']['key'], local_key)

    # Idempotent and does not require account_secret in credentials.json.
    store.write_json(store.creds_path('clr-gpt'), {'token': 'tok-clr', 'principal': {'handle': 'clr-gpt'}})
    with contextlib.redirect_stdout(io.StringIO()):
      self.assertEqual(lyra_link.main(['account', 'clr-gpt', '--clear-account-id']), 0)
    self.assertNotIn('account_key', store.read_json(store.config_path('clr-gpt')))

    # Combining --account-id and --clear-account-id or calling configure_account with no flags fails.
    with contextlib.redirect_stderr(io.StringIO()):
      with self.assertRaises(SystemExit) as cm:
        lyra_link.main(['account', 'clr-gpt', '--account-id', 'x', '--clear-account-id'])
      self.assertEqual(cm.exception.code, 2)
    with self.assertRaises(ValueError):
      link.configure_account('clr-gpt', account_id='x', clear_account_id=True)
    with self.assertRaises(ValueError):
      link.configure_account('clr-gpt')


class TelemetryTests(unittest.TestCase):

  def _usage(self, total_gib, free_gib):
    total = int(total_gib * telemetry.GIB)
    free = int(free_gib * telemetry.GIB)
    return shutil._ntuple_diskusage(total, total - free, free)

  def test_windows_fixed_volumes_aggregation_dedup_and_error_mode(self):
    drive_str = 'C:\\\x00D:\\\x00E:\\\x00F:\\\x00G:\\\x00X:\\\x00Z:\\\x00\x00'
    drive_types = {'C:\\': 3, 'D:\\': 3, 'E:\\': 2, 'F:\\': 4, 'G:\\': 3, 'X:\\': 3, 'Z:\\': 5}
    guids = {
      'C:\\': '\\\\?\\Volume{aaa-111}\\',
      'D:\\': '\\\\?\\Volume{bbb-222}\\',
      'G:\\': '\\\\?\\Volume{ggg-777}\\',
      'X:\\': '\\\\?\\Volume{aaa-111}\\',  # subst / alias of C:\
    }
    usages = {
      'C:\\': self._usage(500.0, 100.0),
      'D:\\': self._usage(2000.0, 1500.0),
    }
    mode_calls = []

    def set_thread_error_mode(new_mode, old_ptr):
      mode_calls.append((new_mode, old_ptr is not None))
      if old_ptr is not None:
        old_ptr._obj.value = 0x0002
      return 1

    calls = {'drives': 0}

    def get_logical_drive_strings(buf_len, buf):
      calls['drives'] += 1
      if calls['drives'] == 1:
        return buf_len + 10  # force dynamic buffer resize branch
      buf[:len(drive_str)] = drive_str
      return len(drive_str)

    def get_volume_name(root, buf, buf_len):
      guid = guids.get(root)
      if not guid:
        return 0
      buf.value = guid
      return 1

    def fake_disk_usage(path):
      if path == 'G:\\':
        raise OSError('not ready')
      return usages[path]

    kernel = SimpleNamespace(
      SetThreadErrorMode=set_thread_error_mode,
      GetLogicalDriveStringsW=get_logical_drive_strings,
      GetDriveTypeW=lambda root: drive_types.get(root, 0),
      GetVolumeNameForVolumeMountPointW=get_volume_name,
    )
    fake_windll = SimpleNamespace(kernel32=kernel)
    metrics = {}
    with patch.object(telemetry.sys, 'platform', 'win32'), \
         patch.object(telemetry.ctypes, 'windll', fake_windll, create=True), \
         patch.object(telemetry.shutil, 'disk_usage', side_effect=fake_disk_usage), \
         patch.dict(os.environ, {'SystemDrive': 'D:'}, clear=False):
      telemetry._collect_disk_metrics(metrics)

    self.assertEqual(mode_calls, [
      (telemetry.SEM_FAILCRITICALERRORS | telemetry.SEM_NOOPENFILEERRORBOX, True),
      (0x0002, False),
    ])
    self.assertAlmostEqual(metrics['disk_total_gb'], 2500.0, places=3)
    self.assertAlmostEqual(metrics['disk_free_gb'], 1600.0, places=3)
    self.assertAlmostEqual(metrics['disk_used_pct'], 36.0, places=3)
    self.assertEqual(metrics['disk_volumes'], [
      {'label': 'D:', 'total_gb': 2000.0, 'free_gb': 1500.0, 'used_pct': 25.0},
      {'label': 'C:', 'total_gb': 500.0, 'free_gb': 100.0, 'used_pct': 80.0},
    ])

  def test_linux_fixed_volumes_mountinfo_dedup_and_filtering(self):
    mountinfo = '\n'.join([
      '22 1 259:2 / / rw,relatime shared:1 - ext4 /dev/nvme0n1p2 rw',
      '23 22 259:2 /var/lib/docker /var/lib/docker/overlay2/abc rw - ext4 /dev/nvme0n1p2 rw',
      '24 22 0:27 /@home /home rw - btrfs /dev/nvme0n1p2 rw',
      '25 22 259:5 / /mnt/data\\040drive rw - xfs /dev/nvme1n1p1 rw',
      '26 22 8:1 / /mnt/ntfs rw - fuseblk /dev/sda1 rw',
      '27 22 0:30 / /tmp rw - tmpfs tmpfs rw',
      '28 22 7:0 / /snap/core/1 ro - squashfs /dev/loop0 ro',
      '29 22 11:0 / /mnt/cdrom ro - iso9660 /dev/sr0 ro',
      '30 22 0:31 / /mnt/nas rw - nfs4 10.0.0.1:/export rw',
      '31 22 0:32 / /mnt/ssh rw - fuse.sshfs alice@box:/home rw',
      '32 22 0:33 / /var/overlay rw - overlay overlay rw',
    ])
    stats = {
      '/': SimpleNamespace(st_dev=100),
      '/mnt/data drive': SimpleNamespace(st_dev=200),
      '/mnt/ntfs': SimpleNamespace(st_dev=300),
    }
    usages = {
      '/': self._usage(100.0, 40.0),
      '/mnt/data drive': self._usage(1000.0, 500.0),
      '/mnt/ntfs': self._usage(400.0, 100.0),
    }

    def fake_is_file(self_path):
      return str(self_path) == '/proc/self/mountinfo'

    def fake_read_text(self_path, *args, **kwargs):
      self.assertEqual(str(self_path), '/proc/self/mountinfo')
      return mountinfo

    metrics = {}
    with patch.object(telemetry.sys, 'platform', 'linux'), \
         patch.object(Path, 'is_file', fake_is_file), \
         patch.object(Path, 'read_text', fake_read_text), \
         patch.object(telemetry.os, 'stat', side_effect=lambda p: stats[p]), \
         patch.object(telemetry.shutil, 'disk_usage', side_effect=lambda p: usages[p]):
      telemetry._collect_disk_metrics(metrics)

    self.assertAlmostEqual(metrics['disk_total_gb'], 1500.0, places=3)
    self.assertAlmostEqual(metrics['disk_free_gb'], 640.0, places=3)
    self.assertEqual(metrics['disk_volumes'], [
      {'label': '/', 'total_gb': 100.0, 'free_gb': 40.0, 'used_pct': 60.0},
      {'label': 'Vol 2', 'total_gb': 1000.0, 'free_gb': 500.0, 'used_pct': 50.0},
      {'label': 'Vol 3', 'total_gb': 400.0, 'free_gb': 100.0, 'used_pct': 75.0},
    ])

  def test_linux_proc_mounts_fallback_and_st_dev_dedup(self):
    mounts = '\n'.join([
      '/dev/root / ext4 rw 0 0',
      '/dev/sda2 /mnt/bind ext4 rw 0 0',
      '/dev/sdb1 /mnt/extra ext4 rw 0 0',
    ])
    stats = {
      '/': SimpleNamespace(st_dev=10),
      '/mnt/bind': SimpleNamespace(st_dev=10),  # same st_dev as /
      '/mnt/extra': SimpleNamespace(st_dev=20),
    }
    usages = {
      '/': self._usage(200.0, 50.0),
      '/mnt/extra': self._usage(800.0, 600.0),
    }
    metrics = {}
    with patch.object(telemetry.sys, 'platform', 'linux'), \
         patch.object(Path, 'is_file', lambda p: str(p) == '/proc/mounts'), \
         patch.object(Path, 'read_text', lambda p, *a, **kw: mounts), \
         patch.object(telemetry.os, 'stat', side_effect=lambda p: stats[p]), \
         patch.object(telemetry.shutil, 'disk_usage', side_effect=lambda p: usages[p]):
      telemetry._collect_disk_metrics(metrics)

    self.assertAlmostEqual(metrics['disk_total_gb'], 1000.0, places=3)
    self.assertEqual([v['label'] for v in metrics['disk_volumes']], ['/', 'Vol 2'])

  def test_macos_fixed_volumes_apfs_dedup_and_fallback(self):
    plist_bytes = plistlib.dumps({
      'AllDisksAndPartitions': [
        {
          'DeviceIdentifier': 'disk0',
          'Content': 'GUID_partition_scheme',
          'OSInternal': False,
          'Partitions': [
            {'DeviceIdentifier': 'disk0s1', 'Content': 'EFI', 'MountPoint': '/Volumes/EFI'},
            {'DeviceIdentifier': 'disk0s2', 'Content': 'Apple_APFS'},
          ],
        },
        {
          'DeviceIdentifier': 'disk1',
          'Content': 'Apple_APFS_Container',
          'OSInternal': True,
          'APFSVolumes': [{'DeviceIdentifier': 'disk1s1', 'MountPoint': '/System/Volumes/iSCPreboot'}],
        },
        {
          'DeviceIdentifier': 'disk2',
          'Content': 'Apple_APFS_Container',
          'OSInternal': True,
          'APFSVolumes': [{'DeviceIdentifier': 'disk2s1', 'MountPoint': '/System/Volumes/Recovery'}],
        },
        {
          'DeviceIdentifier': 'disk3',
          'Content': 'Apple_APFS_Container',
          'OSInternal': False,
          'APFSVolumes': [
            {'DeviceIdentifier': 'disk3s1s1', 'MountPoint': '/'},
            {'DeviceIdentifier': 'disk3s2', 'MountPoint': '/System/Volumes/Preboot'},
            {'DeviceIdentifier': 'disk3s5', 'MountPoint': '/System/Volumes/Data'},
            {'DeviceIdentifier': 'disk3s6', 'MountPoint': '/System/Volumes/VM'},
            {'DeviceIdentifier': 'disk3s7', 'MountPoint': '/Volumes/Scratch'},
          ],
        },
        {
          'DeviceIdentifier': 'disk4',
          'Content': 'Apple_APFS_Container',
          'OSInternal': False,
          'APFSVolumes': [
            {'DeviceIdentifier': 'disk4s1', 'MountPoint': '/Volumes/InternalSSD2'},
          ],
        },
      ],
    })
    stats = {
      '/System/Volumes/Data': SimpleNamespace(st_dev=1),
      '/Volumes/InternalSSD2': SimpleNamespace(st_dev=2),
    }
    usages = {
      '/System/Volumes/Data': self._usage(1000.0, 400.0),
      '/Volumes/InternalSSD2': self._usage(2000.0, 1500.0),
    }
    metrics = {}
    with patch.object(telemetry.sys, 'platform', 'darwin'), \
         patch.object(telemetry.subprocess, 'check_output', return_value=plist_bytes), \
         patch.object(telemetry.os, 'stat', side_effect=lambda p: stats[p]), \
         patch.object(telemetry.shutil, 'disk_usage', side_effect=lambda p: usages[p]):
      telemetry._collect_disk_metrics(metrics)

    self.assertAlmostEqual(metrics['disk_total_gb'], 3000.0, places=3)
    self.assertAlmostEqual(metrics['disk_free_gb'], 1900.0, places=3)
    self.assertEqual(metrics['disk_volumes'], [
      {'label': '/', 'total_gb': 1000.0, 'free_gb': 400.0, 'used_pct': 60.0},
      {'label': 'Vol 2', 'total_gb': 2000.0, 'free_gb': 1500.0, 'used_pct': 25.0},
    ])

    # Fallback to Path.home() when diskutil times out.
    fallback_metrics = {}
    with patch.object(telemetry.sys, 'platform', 'darwin'), \
         patch.object(telemetry.subprocess, 'check_output', side_effect=subprocess.TimeoutExpired('diskutil', 2.0)), \
         patch.object(telemetry.shutil, 'disk_usage', return_value=self._usage(512.0, 256.0)):
      telemetry._collect_disk_metrics(fallback_metrics)
    self.assertAlmostEqual(fallback_metrics['disk_total_gb'], 512.0, places=3)
    self.assertEqual(fallback_metrics['disk_volumes'], [
      {'label': '/', 'total_gb': 512.0, 'free_gb': 256.0, 'used_pct': 50.0},
    ])

  def test_disk_volumes_cap_preserves_full_totals(self):
    vols = [{'label': f'{chr(67 + i)}:', 'total': 100 * telemetry.GIB, 'free': 50 * telemetry.GIB} for i in range(10)]
    metrics = {}
    with patch.object(telemetry.sys, 'platform', 'win32'), \
         patch.object(telemetry, '_windows_disk_volumes', return_value=vols):
      telemetry._collect_disk_metrics(metrics)
    self.assertAlmostEqual(metrics['disk_total_gb'], 1000.0, places=3)
    self.assertAlmostEqual(metrics['disk_free_gb'], 500.0, places=3)
    self.assertEqual(len(metrics['disk_volumes']), telemetry.MAX_DISK_VOLUMES)

  def test_gpu_metrics_parsing_sanitization_cap_and_fail_soft(self):
    csv_out = '\n'.join([
      'NVIDIA GeForce RTX 5090, 42, 29184, 32768',
      'NVIDIA A100-SXM4-80GB, [N/A], 40960, 81920',
      'AMD Radeon RX 7900 XTX, 15, [Not Supported], [Not Supported]',
      '/dev/gpu0, 10, 1024, 2048',
      'user@secret, 10, 1024, 2048',
      'C:\\evil, 10, 1024, 2048',
      'NVIDIA Tesla, Rev 2, 75, 8192, 16384',
    ])
    fake_proc = SimpleNamespace(returncode=0, stdout=csv_out)
    metrics = {}
    with patch.object(telemetry.shutil, 'which', return_value='/usr/bin/nvidia-smi'), \
         patch.object(telemetry.subprocess, 'run', return_value=fake_proc) as run_mock, \
         patch.object(telemetry.os, 'name', 'nt'), \
         patch.object(telemetry.subprocess, 'CREATE_NO_WINDOW', 0x08000000, create=True):
      telemetry._collect_gpu_metrics(metrics)

    self.assertEqual(run_mock.call_args.kwargs['creationflags'], 0x08000000)
    self.assertEqual(run_mock.call_args.kwargs['stdin'], subprocess.DEVNULL)
    self.assertEqual(run_mock.call_args.kwargs['timeout'], telemetry.NVIDIA_SMI_TIMEOUT_SECONDS)
    self.assertEqual(metrics['gpus'], [
      {'name': 'RTX 5090', 'util_pct': 42.0, 'vram_total_gb': 32.0, 'vram_used_gb': 28.5, 'vram_used_pct': 89.1},
      {'name': 'A100-SXM4-80GB', 'vram_total_gb': 80.0, 'vram_used_gb': 40.0, 'vram_used_pct': 50.0},
      {'name': 'RX 7900 XTX', 'util_pct': 15.0},
      {'name': 'Tesla, Rev 2', 'util_pct': 75.0, 'vram_total_gb': 16.0, 'vram_used_gb': 8.0, 'vram_used_pct': 50.0},
    ])

    # Cap at MAX_GPUS (8).
    many_csv = '\n'.join(f'NVIDIA RTX 4090 #{i}, 10, 1024, 24576' for i in range(12))
    capped = {}
    with patch.object(telemetry.shutil, 'which', return_value='/usr/bin/nvidia-smi'), \
         patch.object(telemetry.subprocess, 'run', return_value=SimpleNamespace(returncode=0, stdout=many_csv)):
      telemetry._collect_gpu_metrics(capped)
    self.assertEqual(len(capped['gpus']), telemetry.MAX_GPUS)

    # Missing binary, non-zero exit, and timeout all omit gpus silently.
    for which_val, run_effect in [
      (None, None),
      ('/usr/bin/nvidia-smi', SimpleNamespace(returncode=1, stdout='error')),
      ('/usr/bin/nvidia-smi', subprocess.TimeoutExpired('nvidia-smi', 2.0)),
    ]:
      m = {}
      with patch.object(telemetry.shutil, 'which', return_value=which_val), \
           patch.object(telemetry.subprocess, 'run', side_effect=run_effect if isinstance(run_effect, Exception) else None,
                        return_value=None if isinstance(run_effect, Exception) else run_effect):
        telemetry._collect_gpu_metrics(m)
      self.assertNotIn('gpus', m)


class TaskTimelineCLITests(Base):
  def test_client_and_cli_ci_status(self):
    from lyralib.client import Client
    calls = []
    run = {'id': 7, 'branch': 'tasks/262-deni', 'commit_sha': 'a' * 40, 'state': 'failed', 'updated_at': 1000.0,
           'counts': {'total': 3, 'passed': 2, 'failed': 1}, 'cold_gzip_bytes': 357068, 'audit_findings': 0,
           'tier0_eligible': True}
    answer = {'latest': [run], 'runs': [{**run, 'checks': [
      {'name': 'diff check', 'state': 'passed'},
      {'name': 'server suite', 'state': 'failed', 'excerpt': 'FAIL: test_x (a.B.test_x)\nTraceback...'}]}]}

    def fake_request(method, path, body=None, **_kwargs):
      calls.append((method, path, body))
      return answer

    cli = Client('http://127.0.0.1:8740', 'tok')
    with patch.object(cli, 'request', side_effect=fake_request), patch.object(lyra_link, '_client', return_value=cli):
      cli.ci_runs()
      cli.ci_runs(task_id=262)
      cli.ci_runs(branch='tasks/262-deni', limit=3)
      cli.ci_runs(task_id=262, branch='main')
      as_json = io.StringIO()
      with contextlib.redirect_stdout(as_json):
        rc_json = lyra_link.main(['ci-status', '--task', '262', '--json', '--handle', 'deni'])
      human = io.StringIO()
      with contextlib.redirect_stdout(human):
        rc_human = lyra_link.main(['ci-status', '--branch', 'tasks/262-deni', '--limit', '2', '--handle', 'deni'])
    self.assertEqual([c[:2] for c in calls[:4]], [
      ('GET', '/api/v1/ci/runs'), ('GET', '/api/v1/ci/runs?task_id=262'),
      ('GET', '/api/v1/ci/runs?branch=tasks%2F262-deni&limit=3'), ('GET', '/api/v1/ci/runs?task_id=262&branch=main')])
    self.assertEqual(calls[4][1], '/api/v1/ci/runs?task_id=262&limit=5')
    self.assertEqual(calls[5][1], '/api/v1/ci/runs?branch=tasks%2F262-deni&limit=2')
    self.assertEqual((rc_json, rc_human), (0, 0))
    self.assertEqual(json.loads(as_json.getvalue()), answer)
    text = human.getvalue()
    self.assertIn('FAILED', text)
    self.assertIn('tasks/262-deni @ aaaaaaa', text)
    self.assertIn('2/3 checks passed, 1 failed', text)
    self.assertIn('cold gzip 357068', text)
    self.assertIn('Tier 0 eligible', text)
    self.assertIn('first failure: server suite - FAIL: test_x (a.B.test_x)', text)

  def test_ci_summary_reads_each_state_and_says_when_there_is_nothing(self):
    self.assertEqual(lyra_link.ci_summary({'latest': [], 'runs': []}), 'No CI runs.')
    self.assertEqual(lyra_link.ci_summary({}), 'No CI runs.')
    now = 10_000.0
    base = {'branch': 'main', 'commit_sha': 'b' * 40, 'counts': {'total': 11, 'passed': 11, 'failed': 0}}
    for state, updated, ago in (('passed', now - 30, '30s ago'), ('running', now - 600, '10m ago'),
                                ('cancelled', now - 7200, '2h ago'), ('error', now - 3 * 86400, '3d ago')):
      line = lyra_link.ci_summary({'latest': [{**base, 'id': 1, 'state': state, 'updated_at': updated}], 'runs': []}, now=now)
      self.assertIn(state.upper(), line)
      self.assertIn('11/11 checks passed', line)
      self.assertNotIn('failed,', line)
      self.assertIn(ago, line)
      self.assertNotIn('first failure', line)
    self.assertIn('unknown time', lyra_link.ci_summary({'latest': [{**base, 'id': 2, 'state': 'queued'}], 'runs': []}, now=now))

  def test_ci_summary_surfaces_prior_same_commit_failures_on_green_rerun(self):
    now = 10_000.0
    sha = 'a' * 40
    data = {
      'latest': [{
        'id': 12, 'task_id': 508, 'branch': 'train/508-1', 'commit_sha': sha, 'state': 'passed',
        'counts': {'total': 2, 'passed': 2, 'failed': 0}, 'updated_at': now - 20,
        'prior_failures': 2,
        'last_failure': {
          'id': 11, 'branch': 'tasks/508-boris', 'state': 'failed',
          'counts': {'total': 2, 'passed': 1, 'failed': 1}, 'updated_at': now - 90,
        },
      }],
      'runs': [{
        'id': 12, 'task_id': 508, 'branch': 'train/508-1', 'commit_sha': sha, 'state': 'passed',
        'counts': {'total': 2, 'passed': 2, 'failed': 0}, 'updated_at': now - 20,
        'checks': [{'name': 'server suite', 'state': 'passed', 'duration_ms': 0,
                    'excerpt': f'reused from tasks/508-boris @ {sha[:7]} (100 tests)'}],
      }],
      'prior_failed_runs': [
        {
          'id': 11, 'task_id': 508, 'branch': 'tasks/508-boris', 'commit_sha': sha, 'state': 'failed',
          'counts': {'total': 2, 'passed': 1, 'failed': 1}, 'updated_at': now - 90,
          'checks': [{'name': 'server suite', 'state': 'failed', 'excerpt': 'FAIL: test_flaky_race'}],
        },
        {
          'id': 10, 'task_id': 508, 'branch': 'tasks/508-boris', 'commit_sha': sha, 'state': 'error',
          'counts': {'total': 1, 'passed': 0, 'failed': 1}, 'updated_at': now - 300,
          'checks': [{'name': 'server suite', 'state': 'error', 'excerpt': 'timed out after 240s'}],
        },
      ],
    }
    compact = lyra_link.ci_summary(data, now=now, checks=False)
    self.assertIn('PASSED', compact)
    self.assertIn('2 prior failures', compact)
    self.assertIn('prior failure: #11 failed on tasks/508-boris (1/2 passed, 1 failed, 1m ago) - server suite: FAIL: test_flaky_race', compact)
    self.assertIn('[+1 older on commit]', compact)

    verbose = lyra_link.ci_summary(data, now=now, checks=True)
    self.assertIn(f'reused from tasks/508-boris @ {sha[:7]} (100 tests)', verbose)
    self.assertIn('prior failure: #11 failed on tasks/508-boris', verbose)
    self.assertIn('prior failure: #10 error on tasks/508-boris', verbose)
    self.assertIn('timed out after 240s', verbose)

  def test_ci_summary_keeps_the_failures_of_two_projects_apart(self):
    now = 10_000.0

    def run(rid, project, state):
      return {'id': rid, 'project_id': project, 'task_id': None, 'branch': 'main', 'commit_sha': 'a' * 40, 'state': state,
              'updated_at': now - 100 + rid, 'checks': [{'name': 'server suite', 'state': state}]}

    runs = [run(6, 1, 'passed'), run(5, 2, 'passed'), run(4, 1, 'failed'), run(3, 2, 'failed'), run(2, 1, 'error'), run(1, 2, 'error')]
    latest = [{**runs[0], 'prior_failures': 2, 'last_failure': runs[2]}, {**runs[1], 'prior_failures': 2, 'last_failure': runs[3]}]
    text = lyra_link.ci_summary({'latest': latest, 'runs': runs}, now=now, checks=True)
    self.assertEqual(re.findall(r'prior failure: #(\d)', text), ['4', '2', '3', '1'])

  def test_timeline_correction_guards_and_optional_reversal_evidence(self):
    from lyralib.client import Client
    cli = Client('http://127.0.0.1:8740', 'tok')
    base = ['timeline-correct', '41', '--handle', 'demo', '--reason', 'agreed', '--idem', 'fix']
    create = ['--reply', '17', '--lane', 'spec', '--expect', 'coordination', '--expect-id', 'none', '--evidence', '21']
    with patch.object(cli, 'request', return_value={'idempotent': False}) as post, \
         patch.object(lyra_link, '_client', return_value=cli), contextlib.redirect_stdout(io.StringIO()), \
         contextlib.redirect_stderr(io.StringIO()):
      self.assertEqual(lyra_link.main(base + create), 0)
      path = '/api/v1/tasks/41/gantt-corrections'
      post.assert_called_once_with('POST', path, {
        'action': 'reclassify', 'span_ref': 'reply:17', 'to_lane': 'spec', 'expected_from_lane': 'coordination',
        'expected_correction_id': None, 'reason': 'agreed', 'evidence_message_id': 21, 'idempotency_key': 'fix',
      })
      undo = ['--span', 'd:9', '--reverse', '--expect', 'spec', '--expect-id', '3', '--evidence', '22']
      self.assertEqual(lyra_link.main(base[:-1] + ['undo'] + undo), 0)
      post.assert_called_with('POST', path, {
        'action': 'reverse', 'span_ref': 'd:9', 'expected_from_lane': 'spec', 'expected_correction_id': 3,
        'reason': 'agreed', 'evidence_message_id': 22, 'idempotency_key': 'undo',
      })
      self.assertEqual(lyra_link.main(base + undo[:-2]), 0)
      self.assertNotIn('evidence_message_id', post.call_args.args[2])
      self.assertEqual(lyra_link.main(base + ['--reply', '17'] + undo[2:-2]), 0)
      self.assertEqual(post.call_args.args[2]['span_ref'], 'reply:17')
      for flag in ('--expect', '--expect-id', '--evidence'):
        i = create.index(flag)
        with self.assertRaises(SystemExit):
          lyra_link.main(base + create[:i] + create[i + 2:])
      for extra in (['--expect-id', 'none'], ['--expect-id', '0'], []):
        with self.assertRaises(SystemExit):
          lyra_link.main(base + undo[:5] + extra)
      self.assertEqual(post.call_count, 4)

  def test_client_and_cli_task_event_and_timeline(self):
    from lyralib.client import Client
    calls = []

    def fake_request(method, path, body=None, **_kwargs):
      calls.append((method, path, body))
      if path == '/api/v1/teammates':
        return {'teammates': [{'id': 7, 'handle': 'serg'}, {'id': 9, 'handle': 'larry'}]}
      if path.endswith('/timeline'):
        return {'task': {'id': 183}, 'entries': [], 'summary': {'rework_count': 0}}
      return {'entry': {'id': 99, 'summary': body['summary']}, 'task': {'id': 183}}

    cli = Client('http://127.0.0.1:8740', 'tok')
    cfg = {'handle': 'demis', 'principal_id': 4}
    creds = {'principal_id': 4, 'token': 'tok'}
    with patch.object(cli, 'request', side_effect=fake_request), \
         patch.object(lyra_link, '_client_and_meta', return_value=(cli, cfg, creds)), \
         patch.object(lyra_link, '_client', return_value=cli):
      out1 = io.StringIO()
      with contextlib.redirect_stdout(out1):
        rc1 = lyra_link.main([
          'task-event', '183', 'CR changes requested',
          '--handle', 'demis', '--stage', 'review', '--verdict', 'changes_requested',
          '--detail', 'Missing validation', '--msg', '10943',
          '--commit', 'abc1234', '--branch', 'tasks/183-demis', '--tag', 'live-20261206-183',
          '--attachment', '11', '--attachment', '12',
          '--handoff', '@Serg', '--visibility', 'internal', '--idem', 'cr-183-1',
        ])
      self.assertEqual(rc1, 0)
      self.assertEqual(json.loads(out1.getvalue())['entry']['id'], 99)

      out2 = io.StringIO()
      with contextlib.redirect_stdout(out2):
        rc2 = lyra_link.main(['task-event', '183', 'Cleared worker', '--handle', 'demis', '--handoff', 'none'])
      self.assertEqual(rc2, 0)

      out3 = io.StringIO()
      with contextlib.redirect_stdout(out3):
        rc3 = lyra_link.main(['task-timeline', '183', '--handle', 'demis'])
      self.assertEqual(rc3, 0)
      self.assertEqual(json.loads(out3.getvalue())['task']['id'], 183)

    self.assertEqual(calls[0], ('GET', '/api/v1/teammates', None))
    self.assertEqual(calls[1], ('POST', '/api/v1/tasks/183/history', {
      'summary': 'CR changes requested',
      'kind': 'milestone',
      'stage': 'review',
      'verdict': 'changes_requested',
      'detail': 'Missing validation',
      'source_message_id': 10943,
      'artifact_refs': {'commit': 'abc1234', 'branch': 'tasks/183-demis', 'tag': 'live-20261206-183',
                        'attachment_ids': [11, 12]},
      'visibility': 'internal',
      'handoff_to': 7,
      'idempotency_key': 'cr-183-1',
    }))
    self.assertEqual(calls[2], ('POST', '/api/v1/tasks/183/history', {
      'summary': 'Cleared worker',
      'kind': 'milestone',
      'handoff_to': None,
    }))
    self.assertEqual(calls[3], ('GET', '/api/v1/tasks/183/timeline', None))

class TaskCliPolishTests(Base):
  def test_handoff_falls_back_to_projects_timeline_and_conversations(self):
    from lyralib.client import Client
    calls = []

    def fake_request(method, path, body=None, **_kwargs):
      calls.append((method, path, body))
      if path == '/api/v1/teammates':
        return {'teammates': [{'handle': 'serg', 'display_name': 'Serg'},
                              {'handle': 'larry', 'display_name': 'Larry'}]}
      if path == '/api/v1/projects':
        return {'projects': [{'id': 1, 'members': [{'id': 7, 'handle': 'serg'}], 'tasks': []}]}
      if path == '/api/v1/tasks/183/timeline':
        return {'task': {'id': 183}, 'people': [{'id': 9, 'handle': 'larry'}], 'entries': []}
      if path == '/api/v1/conversations':
        return {'conversations': [{'id': 4, 'members': [{'id': 11, 'handle': 'freud'}]}]}
      return {'entry': {'id': 99}}

    cli = Client('http://127.0.0.1:8740', 'tok')
    cfg = {'handle': 'demis', 'principal_id': 4}
    creds = {'principal_id': 4, 'token': 'tok'}
    with patch.object(cli, 'request', side_effect=fake_request), \
         patch.object(lyra_link, '_client_and_meta', return_value=(cli, cfg, creds)), \
         patch.object(lyra_link, '_client', return_value=cli):
      for raw, expected in (('@serg', 7), ('larry', 9), ('freud', 11), ('12', 12), ('none', None)):
        calls.clear()
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
          rc = lyra_link.main(['task-event', '183', 'handoff check', '--handle', 'demis', '--handoff', raw])
        self.assertEqual(rc, 0, out.getvalue())
        posted = [body for method, path, body in calls if method == 'POST' and path == '/api/v1/tasks/183/history']
        self.assertEqual(len(posted), 1)
        self.assertEqual(posted[0].get('handoff_to'), expected)
      calls.clear()
      out = io.StringIO()
      with contextlib.redirect_stdout(out):
        rc = lyra_link.main(['task-event', '183', 'handoff check', '--handle', 'demis', '--handoff', '@nobody'])
      self.assertEqual(rc, 1)
      self.assertIn('unknown handoff handle', out.getvalue())
      self.assertFalse(any(path == '/api/v1/tasks/183/history' for _m, path, _b in calls))

  def test_task_get_and_task_close_cli(self):
    from lyralib.client import Client
    calls = []
    task = {
      'id': 343, 'project_id': 1, 'title': 'Agent CLI Polish', 'status': 'in_progress',
      'version': 4, 'priority': 2, 'leader': {'id': 2, 'handle': 'gem'},
      'assignees': [{'id': 43, 'handle': 'kun'}], 'active_worker': {'id': 43, 'handle': 'kun'},
      'watchdog': {'enabled': True}, 'ci': {'state': 'passed'}, 'blocked_reason': None,
      'conversation_id': 585, 'description': 'not projected by task-get',
    }

    def fake_request(method, path, body=None, **_kwargs):
      calls.append((method, path, body))
      if method == 'GET' and path == '/api/v1/projects':
        return {'projects': [{'id': 1, 'members': [], 'tasks': [task]}]}
      if method == 'GET' and path == '/api/v1/tasks/343/timeline':
        return {'task': {'id': 343, 'project_id': 1, 'title': 'Agent CLI Polish', 'status': 'in_progress'}, 'entries': []}
      if method == 'PATCH' and path == '/api/v1/tasks/343':
        return {'task': {'id': 343, 'status': body['status'], 'version': body['expected_version'] + 1}}
      return {}

    cli = Client('http://127.0.0.1:8740', 'tok')
    with patch.object(cli, 'request', side_effect=fake_request), \
         patch.object(lyra_link, '_client', return_value=cli):
      out = io.StringIO()
      with contextlib.redirect_stdout(out):
        rc = lyra_link.main(['task-get', '343', '--handle', 'kun'])
      self.assertEqual(rc, 0)
      got = json.loads(out.getvalue())
      self.assertEqual(list(got), list(lyra_link.TASK_GET_FIELDS))
      self.assertEqual(got['id'], 343)
      self.assertEqual(got['version'], 4)
      self.assertEqual(got['ci'], {'state': 'passed'})

      out = io.StringIO()
      with contextlib.redirect_stdout(out):
        rc = lyra_link.main(['task-get', '--task', '343', 'kun', '--with-timeline'])
      self.assertEqual(rc, 0)
      enriched = json.loads(out.getvalue())
      self.assertEqual(enriched['timeline']['task']['id'], 343)
      self.assertEqual(enriched['title'], 'Agent CLI Polish')

      out = io.StringIO()
      with contextlib.redirect_stdout(out):
        rc = lyra_link.main(['task-close', '343', '--status', 'done', '--handle', 'kun'])
      self.assertEqual(rc, 0)
      self.assertEqual(json.loads(out.getvalue())['task']['status'], 'done')
      patch_call = [c for c in calls if c[0] == 'PATCH'][-1]
      self.assertEqual(patch_call, ('PATCH', '/api/v1/tasks/343', {'status': 'done', 'expected_version': 4}))

      out = io.StringIO()
      with contextlib.redirect_stdout(out):
        rc = lyra_link.main(['task-close', '343', '--status', 'cancelled', '--expected-version', '9', 'kun'])
      self.assertEqual(rc, 0)
      patch_call = [c for c in calls if c[0] == 'PATCH'][-1]
      self.assertEqual(patch_call[2], {'status': 'cancelled', 'expected_version': 9})

      out = io.StringIO()
      with contextlib.redirect_stdout(out):
        rc = lyra_link.main(['task-get', '999', '--handle', 'kun'])
      self.assertEqual(rc, 1)
      self.assertIn('unknown task', out.getvalue())

  def test_comment_cli_routes_and_payloads(self):
    from lyralib.client import Client
    calls = []

    def fake_request(method, path, body=None, **kwargs):
      calls.append((method, path, body, kwargs))
      if method == 'POST' and path == '/api/v1/messages/88/comments':
        return {'thread': {'id': 5}, 'message': {'id': 101}}
      if method == 'GET' and path == '/api/v1/comments/5':
        return {'thread': {'id': 5}, 'messages': []}
      if method == 'POST' and path == '/api/v1/comments/5/messages':
        return {'thread': {'id': 5}, 'message': {'id': 102}}
      if method == 'PATCH' and path == '/api/v1/comments/5':
        return {'thread': {'id': 5, 'dismissed_at': None}}
      return {}

    cli = Client('http://127.0.0.1:8740', 'tok')
    with patch.object(cli, 'request', side_effect=fake_request), \
         patch.object(lyra_link, '_client', return_value=cli):
      out = io.StringIO()
      with contextlib.redirect_stdout(out):
        rc = lyra_link.main(['comment', 'create', '88', '--quote', 'quoted text', '--body', 'comment body',
                             '--client-msg-id', 'c1', '--anchor-kind', 'question_card', '--handle', 'deni'])
      self.assertEqual(rc, 0)
      self.assertEqual(calls[-1][:3], ('POST', '/api/v1/messages/88/comments', {
        'quote_text': 'quoted text', 'body': 'comment body', 'anchor_kind': 'question_card', 'client_msg_id': 'c1'}))
      self.assertEqual(calls[-1][3].get('retries'), 0)

      with patch('sys.stdin', io.StringIO('stdin body')):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
          rc = lyra_link.main(['comment', 'create', '--message', '88', '--quote', 'q', '--stdin', '--handle', 'deni'])
      self.assertEqual(rc, 0)
      self.assertEqual(calls[-1][2]['body'], 'stdin body')

      for args in (['comment', 'get', '5', '--handle', 'deni'],
                   ['comment', 'get', '--id', '5', '--handle', 'deni']):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
          rc = lyra_link.main(args)
        self.assertEqual(rc, 0)
        self.assertEqual((calls[-1][0], calls[-1][1]), ('GET', '/api/v1/comments/5'))

      out = io.StringIO()
      with contextlib.redirect_stdout(out):
        rc = lyra_link.main(['comment', 'reply', '5', '--body', 'back', '--reply-to', '90',
                             '--mode', 'queue', '--handle', 'deni'])
      self.assertEqual(rc, 0)
      self.assertEqual(calls[-1][:3], ('POST', '/api/v1/comments/5/messages',
                                       {'body': 'back', 'reply_to_id': 90, 'mode': 'queue'}))

      out = io.StringIO()
      with contextlib.redirect_stdout(out):
        rc = lyra_link.main(['comment', 'resolve', '5', '--handle', 'deni'])
      self.assertEqual(rc, 0)
      self.assertEqual(calls[-1][:3], ('PATCH', '/api/v1/comments/5', {'dismissed': True}))

      out = io.StringIO()
      with contextlib.redirect_stdout(out):
        rc = lyra_link.main(['comment', 'reopen', '5', '--handle', 'deni'])
      self.assertEqual(rc, 0)
      self.assertEqual(calls[-1][:3], ('PATCH', '/api/v1/comments/5', {'dismissed': False}))

      before = len(calls)
      out = io.StringIO()
      with contextlib.redirect_stdout(out):
        rc = lyra_link.main(['comment', 'reply', '5', '--body', '   ', '--handle', 'deni'])
      self.assertEqual(rc, 1)
      self.assertEqual(len(calls), before)
      with contextlib.redirect_stdout(io.StringIO()):
        rc = lyra_link.main(['comment', 'create', '88', '--quote', 'q', '--body', 'x'])
      self.assertEqual(rc, 1)
      self.assertEqual(len(calls), before)

  def test_diary_add_body_verify_id_only_and_limits(self):
    from lyralib.client import Client
    calls = []

    def fake_request(method, path, body=None, **kwargs):
      calls.append((method, path, body, kwargs))
      if method == 'POST' and path == '/api/v1/diary':
        return {'entry': {'id': 52, 'ref': 'D52', 'body': body['body'], 'tags': body.get('tags', [])}}
      if method == 'GET' and path.startswith('/api/v1/diary?'):
        return {'entries': [{'id': 52, 'ref': 'D52'}]} if 'q=D52' in path else {'entries': []}
      return {}

    api = Client('http://127.0.0.1:8740', 'tok')
    with patch.object(api, 'request', side_effect=fake_request), \
         patch.object(lyra_link, '_client', return_value=api):
      out = io.StringIO()
      with contextlib.redirect_stdout(out):
        rc = lyra_link.main(['diary', 'add', 'kun', '--body', 'Quiet note', '--tags', 'reflection', '--id-only'])
      self.assertEqual(rc, 0)
      self.assertEqual(out.getvalue(), 'D52\n')
      self.assertEqual(calls[-1][:3], ('POST', '/api/v1/diary', {'body': 'Quiet note', 'tags': ['reflection']}))

      out = io.StringIO()
      with contextlib.redirect_stdout(out):
        rc = lyra_link.main(['diary', 'add', '--handle', 'kun', '--body', 'Verified note', '--verify'])
      self.assertEqual(rc, 0)
      self.assertEqual(json.loads(out.getvalue())['entry']['id'], 52)
      self.assertEqual(calls[-1][1], '/api/v1/diary?q=D52&page=1&limit=10')

      def failing_verify(method, path, body=None, **kwargs):
        calls.append((method, path, body, kwargs))
        if method == 'POST':
          return {'entry': {'id': 52, 'ref': 'D52'}}
        return {'entries': []}

      with patch.object(api, 'request', side_effect=failing_verify):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
          rc = lyra_link.main(['diary', 'add', 'kun', '--body', 'Lost note', '--verify'])
        self.assertEqual(rc, 1)
        self.assertIn('verification failed', out.getvalue())

      before = len(calls)
      for body in ('   ', 'x' * 1501):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
          rc = lyra_link.main(['diary', 'add', 'kun', '--body', body])
        self.assertEqual(rc, 1)
      self.assertEqual(len(calls), before)
      with self.assertRaises(SystemExit):
        lyra_link.main(['diary', 'add', 'kun', '--body', 'x', '--stdin'])

  def test_handle_flag_positional_harmonization_and_summary_alias(self):
    from lyralib.client import Client
    calls = []
    task = {'id': 183, 'project_id': 1, 'title': 'T', 'status': 'open', 'version': 1,
            'priority': 0, 'leader': None, 'assignees': [], 'active_worker': None,
            'watchdog': None, 'ci': None, 'blocked_reason': None, 'conversation_id': 9}

    def fake_request(method, path, body=None, **kwargs):
      calls.append((method, path, body))
      if path == '/api/v1/teammates':
        return {'teammates': [{'id': 7, 'handle': 'demis'}]}
      if path == '/api/v1/projects':
        return {'projects': [{'id': 1, 'members': [], 'tasks': [task]}]}
      if path.endswith('/timeline'):
        return {'task': {'id': 183}, 'entries': []}
      if path.startswith('/api/v1/ci/runs'):
        return {'latest': [], 'runs': []}
      if path.startswith('/api/v1/skills'):
        return {'skills': []}
      if path.startswith('/api/v1/diary'):
        return {'entries': []}
      return {'entry': {'id': 1}}

    cli = Client('http://127.0.0.1:8740', 'tok')
    cfg = {'handle': 'demis', 'principal_id': 4}
    creds = {'principal_id': 4, 'token': 'tok'}
    with patch.object(cli, 'request', side_effect=fake_request), \
         patch.object(lyra_link, '_client', return_value=cli), \
         patch.object(lyra_link, '_client_and_meta', return_value=(cli, cfg, creds)):
      out = io.StringIO()
      with contextlib.redirect_stdout(out):
        rc = lyra_link.main(['ci-status', 'deni', '--task', '262', '--json'])
      self.assertEqual(rc, 0)
      self.assertEqual(calls[-1][1], '/api/v1/ci/runs?task_id=262&limit=5')

      for args in (['task-timeline', '183', 'kun'], ['task-timeline', 'kun', '183'],
                   ['task-timeline', '--task', '183', '--handle', 'kun']):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
          rc = lyra_link.main(args)
        self.assertEqual(rc, 0)
        self.assertEqual((calls[-1][0], calls[-1][1]), ('GET', '/api/v1/tasks/183/timeline'))

      out = io.StringIO()
      with contextlib.redirect_stdout(out):
        rc = lyra_link.main(['task-event', '183', '--summary', 'Alias summary', '--handle', 'demis', '--handoff', 'none'])
      self.assertEqual(rc, 0)
      self.assertEqual(calls[-1][:3], ('POST', '/api/v1/tasks/183/history',
                                       {'summary': 'Alias summary', 'kind': 'milestone', 'handoff_to': None}))

      with patch.object(lyra_link, '_client', return_value=cli) as client_factory:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
          rc = lyra_link.main(['skill', 'list', '--handle', 'sample'])
        self.assertEqual(rc, 0)
        self.assertEqual(client_factory.call_args.args[0], 'sample')
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
          rc = lyra_link.main(['diary', 'list', '--handle', 'sample'])
        self.assertEqual(rc, 0)
        self.assertEqual(client_factory.call_args.args[0], 'sample')

      out = io.StringIO()
      with contextlib.redirect_stdout(out):
        rc = lyra_link.main(['diary', 'list', 'sample', '--handle', 'other'])
      self.assertEqual(rc, 1)
      out = io.StringIO()
      with contextlib.redirect_stdout(out):
        rc = lyra_link.main(['task-event', '183', 'pos summary', '--summary', 'other summary', '--handle', 'demis'])
      self.assertEqual(rc, 1)

  def test_ci_summary_tree_base_and_check_details(self):
    run = {'id': 7, 'branch': 'tasks/343-kun', 'commit_sha': 'a' * 40, 'tree_sha': 'c' * 40,
           'base_main_sha': 'd' * 40, 'state': 'failed', 'updated_at': 1000.0,
           'counts': {'total': 2, 'passed': 1, 'failed': 1}}
    answer = {'latest': [run], 'runs': [{**run, 'checks': [
      {'name': 'diff check', 'state': 'passed', 'duration_ms': 12, 'excerpt': ''},
      {'name': 'server suite', 'state': 'failed', 'duration_ms': 345, 'excerpt': 'FAIL: test_x\nTraceback...'},
    ]}]}
    text = lyra_link.ci_summary(answer, now=1000.0)
    self.assertIn('tree ccccccc', text)
    self.assertIn('base ddddddd', text)
    self.assertIn('first failure: server suite - FAIL: test_x', text)
    verbose = lyra_link.ci_summary(answer, now=1000.0, checks=True)
    self.assertIn('PASSED    diff check  12 ms', verbose)
    self.assertIn('FAILED    server suite  345 ms - FAIL: test_x', verbose)
    self.assertEqual(lyra_link.ci_summary({'latest': [], 'runs': []}, checks=True), 'No CI runs.')

  def test_recurring_wakeup_cli(self):
    from lyralib.client import Client
    client = Client('http://127.0.0.1:8080')
    base = '/api/v1/wakeup-schedules'
    with patch.object(lyra_link, '_resolve', return_value='example'), patch.object(lyra_link, '_client', return_value=client), \
         patch.object(client, 'request', return_value={}) as req, contextlib.redirect_stdout(io.StringIO()):
      def run(*args):
        self.assertEqual(lyra_link.main(['wakeup', 'schedule', *args, '--handle', 'example']), 0)
      with patch.object(sys, 'stdin', io.StringIO('brief')):
        run('set', '--conversation', '44', '--weekly', 'fri,mon,wed', '09:30', '--tz', 'Asia/Shanghai',
            '--misfire', 'skip', '--grace', '1h30m', '--key', 'report', '--stdin')
      req.assert_called_with('POST', base, {
        'conversation_id': 44, 'kind': 'weekly', 'time_hhmm': '09:30', 'weekdays': [1, 3, 5],
        'timezone': 'Asia/Shanghai', 'misfire_policy': 'skip', 'grace_sec': 5400, 'key': 'report', 'note': 'brief',
      }, retries=0)
      run('set', '--conversation', '44', '--daily', '11:00', '--tz', 'UTC', '--note', 'daily')
      req.assert_called_with('POST', base, {
        'conversation_id': 44, 'kind': 'daily', 'time_hhmm': '11:00', 'timezone': 'UTC',
        'misfire_policy': 'coalesce_latest', 'grace_sec': 21600, 'note': 'daily',
      }, retries=0)
      run('list', '--conversation', '44', '--status', 'active')
      req.assert_called_with('GET', base + '?conversation_id=44&status=active')
      run('runs', '8')
      req.assert_called_with('GET', base + '/8/runs')
      for op in ('pause', 'resume', 'cancel'):
        run(op, '8', '--reason', 'review')
        req.assert_called_with('POST', base + '/8/' + op, {'reason': 'review'}, retries=0)

  def test_wakeup_cli_set_list_cancel_at_rollover_and_turnstate_exemption(self):
    from datetime import datetime, timezone, timedelta
    tz8 = timezone(timedelta(hours=8))
    now_dt = datetime(2026, 12, 25, 15, 0, 0, tzinfo=tz8)
    # 1. --at clock rollover: 14:30 has already passed at 15:00 -> tomorrow 2026-12-26T14:30:00+08:00.
    dt_tmrw, rolled = lyra_link._parse_wakeup_at('14:30', now_dt=now_dt)
    self.assertTrue(rolled)
    self.assertEqual(dt_tmrw.strftime('%Y-%m-%d %H:%M'), '2026-12-26 14:30')
    dt_today, rolled2 = lyra_link._parse_wakeup_at('16:30', now_dt=now_dt)
    self.assertFalse(rolled2)
    self.assertEqual(dt_today.strftime('%Y-%m-%d %H:%M'), '2026-12-25 16:30')

    # 2. Duration parsing.
    self.assertEqual(lyra_link._parse_duration_sec('45m', '--in'), 2700)
    self.assertEqual(lyra_link._parse_duration_sec('1h30m', '--timeout'), 5400)
    self.assertEqual(lyra_link._parse_duration_sec('2d', '--in'), 172800)

    # 3. Full CLI set / list / cancel + managed-turn exemption (wakeup is NOT in TURN_READS or TURN_POSTS).
    self.assertNotIn('wakeup', lyra_link.TURN_READS)
    self.assertNotIn('wakeup', lyra_link.TURN_POSTS)

    calls = []
    class FakeClient:
      def wakeup_set(self, payload):
        calls.append(('set', payload))
        if payload.get('ci_branch') == 'already/done':
          return {'already_true': True, 'message': 'Already finished: passed. Carry on.'}
        return {
          'already_true': False,
          'wakeup': {
            'id': 31, 'kind': payload['kind'], 'conversation_id': payload['conversation_id'],
            'target_task_id': payload.get('target_task_id'), 'target_when': payload.get('when'),
            'ci_branch': payload.get('ci_branch'), 'ci_commit': payload.get('ci_commit'),
            'due_at': datetime(2026, 12, 25, 16, 30, 0, tzinfo=tz8).timestamp(),
            'state': 'armed',
          },
          'latest_shipped': {'history_id': 99, 'summary': 'Part 1 live'} if payload.get('when') == 'shipped' else None,
        }
      def wakeup_list(self, **kw):
        calls.append(('list', kw))
        return {'wakeups': [{'id': 31, 'state': 'armed', 'principal': {'handle': 'deni'}, 'conversation_id': 745,
                             'kind': 'ci', 'ci_branch': 'train/472-1', 'ci_commit': '1a2b3c4',
                             'due_at': datetime(2026, 12, 25, 16, 30, 0, tzinfo=tz8).timestamp()}]}
      def wakeup_cancel(self, wid, *, reason=None):
        calls.append(('cancel', wid, reason))
        return {'wakeup': {'id': wid, 'state': 'cancelled'}}

    with patch.object(lyra_link, '_client', return_value=FakeClient()), \
         patch.object(lyra_link, '_resolve', side_effect=lambda h: h or 'deni'):
      buf = io.StringIO()
      with contextlib.redirect_stdout(buf):
        rc = lyra_link.main(['wakeup', 'set', 'deni', '--conversation', '745',
                             '--ci', 'train/472-1', '--commit', '1a2b3c4', '--note', 'Clear release'])
      self.assertEqual(rc, 0)
      self.assertIn('Wakeup 31 set. Fires when CI finishes, at the latest', buf.getvalue())
      self.assertIn('Now end your turn.', buf.getvalue())
      self.assertEqual(calls[-1][1]['ci_branch'], 'train/472-1')

      buf = io.StringIO()
      with contextlib.redirect_stdout(buf):
        rc = lyra_link.main(['wakeup', 'set', 'deni', '--conversation', '745',
                             '--task', '465', '--when', 'shipped', '--after-history', '90', '--timeout', '6h'])
      self.assertEqual(rc, 0)
      self.assertIn('Latest shipped milestone: #99 (Part 1 live).', buf.getvalue())
      self.assertEqual(calls[-1][1]['after_history_id'], 90)
      self.assertEqual(calls[-1][1]['timeout_sec'], 21600)

      buf = io.StringIO()
      with contextlib.redirect_stdout(buf):
        rc = lyra_link.main(['wakeup', 'set', 'deni', '--conversation', '745',
                             '--ci', 'already/done', '--commit', '1a2b3c4'])
      self.assertEqual(rc, 0)
      self.assertEqual(buf.getvalue().strip(), 'Already finished: passed. Carry on.')

      buf = io.StringIO()
      with contextlib.redirect_stdout(buf):
        rc = lyra_link.main(['wakeup', 'list', 'deni', '--all'])
      self.assertEqual(rc, 0)
      self.assertIn('#31 [armed] @deni conv #745', buf.getvalue())
      self.assertTrue(calls[-1][1]['include_all'])

      buf = io.StringIO()
      with contextlib.redirect_stdout(buf):
        rc = lyra_link.main(['wakeup', 'cancel', 'deni', '31', '--reason', 'done'])
      self.assertEqual(rc, 0)
      self.assertIn('Wakeup 31 cancelled.', buf.getvalue())
      self.assertEqual(calls[-1], ('cancel', 31, 'done'))


class ScreenCliTests(Base):
  def test_parity_no_retry_or_implicit_send(self):
    agent = client.Client('http://127.0.0.1:8080')
    agent.request = Mock(return_value={'status': 'ok'})

    def invoke(args, **body):
      with patch.object(lyra_link, '_client', return_value=agent), contextlib.redirect_stdout(io.StringIO()):
        self.assertEqual(lyra_link.main(['screen', '--handle', 'demo', *args]), 0)
      agent.request.assert_called_once_with('POST', '/api/v1/screen/tool', dict(action=args[0], **body), retries=0)
      agent.request.reset_mock()

    for verb in ('discover', 'look', 'stop'):
      invoke([verb])
    invoke(['discover', '--op', 'point'], op='point')
    steps = [{'op': 'look'}, {'op': 'draw', 'mark': {'kind': 'circle', 'anchor': 'S2T1'}}]
    invoke(['run', '--run-id', 'demo', '--steps', json.dumps(steps)], run_id='demo', steps=steps)
    invoke(['clear_mark', '--mark-id', 'example'], mark_id='example')
    invoke(['clear_all'])
    frame = dict(conv_id=1, msg_id=2, frame_gen=3, bundle_sha256='a' * 64)
    invoke(['window', '--widget', json.dumps(frame), '--verb', 'move', '--rect', '[0,0,0.4,0.3]'],
           widget=frame, verb='move', rect=[0, 0, .4, .3])
    invoke(['key', '--target', 'board', '--key', 'H'], target='board', key='H')
    invoke(['key', '--target', 'widget', '--key', 'D', '--widget', json.dumps(frame)],
           target='widget', key='D', widget=frame)
    choices = [dict(question_index=0, picks=[1])]
    invoke(['question_draft', '--message-id', '7', '--card-index', '0', '--verb', 'patch',
            '--selections', json.dumps(choices), '--expected-rev', '0', '--note', 'Draft'],
           message_id=7, card_index=0, verb='patch', selections=choices, expected_rev=0, note='Draft')
    invoke(['draw', '--mark', json.dumps(steps[1]['mark'])], mark=steps[1]['mark'])
    invoke(['ask', '--reason', 'Review'], reason='Review')
    invoke(['run', '--op', 'go', '--target', '{"kind":"task","task_id":1}'],
           op='go', target={'kind': 'task', 'task_id': 1})
    invoke(['arrange', '--panel', 'sidebar', '--state', 'open'], panel='sidebar', state='open')
    invoke(['find', '--surface', 'chat_search', '--query', 'test'], surface='chat_search', query='test')
    invoke(['composer_read', '--conversation-id', '2'], conversation_id=2)
    with patch.object(sys, 'stdin', io.StringIO('{"old_text":"a","new_text":"b"}')):
      invoke(['composer_edit', '--conversation-id', '2', '--rev', '3', '--stdin'],
             conversation_id=2, rev=3, old_text='a', new_text='b')


class CalendarCliTests(Base):
  def setUp(self):
    super().setUp()
    self.client = client.Client('http://127.0.0.1:8080')
    self.factory = patch.object(lyra_link, '_client', return_value=self.client)
    self.factory.start()
    self.addCleanup(self.factory.stop)
    self.client.request = Mock(return_value={})
    self.base = '/api/v1/calendar'

  def invoke(self, *args, expected=0):
    text = io.StringIO()
    with contextlib.redirect_stdout(text):
      self.assertEqual(lyra_link.main(['calendar', '--handle', 'demo', *args]), expected, text.getvalue())
    return text.getvalue()

  def test_read_date_window_history_and_preview_conflicts(self):
    req = self.client.request
    for op, route in (('list', ''), ('free-busy', '/free-busy')):
      self.invoke(op, '--from', '2026-01-01', '--to', '2026-01-02', '--tz', 'Europe/London')
      req.assert_called_with('GET', self.base + route + '?from=2026-01-01&to=2026-01-02&tz=Europe%2FLondon')
    self.invoke('list')
    req.assert_called_with('GET', self.base)
    self.invoke('get', 'demo', '12')
    req.assert_called_with('GET', self.base + '/entries/12')
    self.invoke('history', '--id', '12')
    req.assert_called_with('GET', self.base + '/entries/12/history')
    req.return_value = {'conflicts': [{'busy_only': True, 'day_date': '2026-01-01',
                                      'start_minute': 540, 'end_minute': 600}]}
    text = self.invoke('conflicts', '--id', '12', '--date', '2026-01-01', '--start', '09:15',
                       '--end', '09:45', '--tz', 'UTC', '--brief')
    req.assert_called_with('POST', self.base + '/conflicts',
                           {'entry_id': 12, 'day_date': '2026-01-01', 'timezone': 'UTC',
                            'start_minute': 555, 'end_minute': 585}, retries=0)
    self.assertEqual(text.strip(), 'Conflict: 2026-01-01 Thursday 09:00-10:00 Busy')

  def test_calendar_priority_deadline_location_and_holidays(self):
    req = self.client.request
    self.invoke('create', '--kind', 'errand', '--title', 'Review', '--date', '2027-01-31',
                '--importance', 'critical', '--due', '09:30', '--location', 'Office')
    req.assert_called_with('POST', self.base + '/entries',
                           dict(kind='errand', title='Review', day_date='2027-01-31', importance='critical',
                                due_minute=570, location='Office'), retries=0)
    self.invoke('update', '7', '--expected-version', '1', '--reason', 'Later', '--no-due')
    req.assert_called_with('PATCH', self.base + '/entries/7',
                           dict(action='update', expected_version=1, reason='Later', due_minute=None), retries=0)
    req.return_value = {'holidays': [dict(day_date='2027-01-31', name='Spring Festival', type='work')]}
    self.assertIn('2027-01-31 Spring Festival (work)', self.invoke('list', '--brief'))

  def test_birthday_and_part_details(self):
    req = self.client.request
    self.invoke('create', '--kind', 'birthday', '--title', 'Birthday', '--date', '2028-02-29', '--important')
    req.assert_called_with('POST', self.base + '/entries',
                           dict(kind='birthday', title='Birthday', day_date='2028-02-29', important=True), retries=0)
    self.invoke('update', '2', '--expected-version', '1', '--reason', 'Edit', '--parent-id', '3',
                '--attachment-id', '5', '--attachment-id', '6', '--no-important', '--notes', 'a'*16384)
    req.assert_called_with('PATCH', self.base + '/entries/2',
                           dict(action='update', expected_version=1, reason='Edit', parent_id=3,
                                attachment_ids=[5, 6], important=False, notes='a'*16384), retries=0)
    self.invoke('update', '2', '--expected-version', '2', '--reason', 'Remove', '--no-parent', '--clear-attachments')
    req.assert_called_with('PATCH', self.base + '/entries/2',
                           dict(action='update', expected_version=2, reason='Remove', parent_id=None,
                                attachment_ids=[]), retries=0)

  def test_create_event_and_errand_then_versioned_changes(self):
    req = self.client.request
    event = {'kind': 'event', 'title': 'Walk', 'timezone': 'UTC', 'day_date': '2026-01-01',
             'start_minute': 1380, 'end_minute': 1440, 'source_task_id': 5}
    req.return_value = {'entry': dict(event, id=9, version=1, status='open'), 'conflicts': []}
    text = self.invoke('create', '--title', 'Walk', '--tz', 'UTC', '--date', '2026-01-01',
                       '--start', '23:00', '--end', '24:00', '--source-task', '5', '--brief')
    self.assertIn('Thursday 23:00-24:00 UTC Walk #9 v1 open', text)
    req.assert_called_with('POST', self.base + '/entries', event, retries=0)
    self.invoke('create', '--kind', 'errand', '--title', 'Buy tea', '--date', '2026-01-01')
    req.assert_called_with('POST', self.base + '/entries',
                           {'kind': 'errand', 'title': 'Buy tea', 'day_date': '2026-01-01'}, retries=0)
    for op, flags, body in (
      ('update', ['--title', 'New', '--notes', '', '--reason', 'Rename'],
       {'title': 'New', 'notes': '', 'reason': 'Rename'}),
      ('move', ['--date', '2026-01-02', '--reason', 'Reschedule'],
       {'day_date': '2026-01-02', 'reason': 'Reschedule'}),
      ('complete', [], {}), ('reopen', [], {}), ('cancel', ['--reason', 'Changed plans'], {'reason': 'Changed plans'}),
    ):
      self.invoke(op, '9', '--expected-version', '2', *flags)
      req.assert_called_with('PATCH', self.base + '/entries/9', dict(body, action=op, expected_version=2), retries=0)

  def test_reject_bad_times_handle_and_version_and_never_retry_a_conflict(self):
    req = self.client.request
    for args in (('get', '2', '--handle', 'other'), ('get', '0'), ('history', str(2**63)),
                 ('complete', '3', '--expected-version', '0'), ('cancel', '3', '--reason', ' ', '--expected-version', '1'),
                 ('create', '--title', 'Errand', '--date', '2026-01-01', '--kind', 'errand', '--start', '08:00')):
      self.invoke(*args, expected=1)
    for start, end in (('24:00', '24:00'), ('9:00', '09:45'), ('23:05', '24:01'), ('05:60', '08:30')):
      self.invoke('create', '--date', '2026-01-01', '--start', start, '--end', end, '--title', 'Run', expected=1)
    req.assert_not_called()
    req.side_effect = LyraError(409, 'version_conflict', 'Entry changed', {'current': {'version': 5}})
    err = json.loads(self.invoke('move', '3', '--date', '2026-01-01', '--expected-version', '1',
                                 '--reason', 'Reschedule', expected=1))
    self.assertEqual((err['status'], err['current']['version']), (409, 5))
    self.assertEqual(req.call_count, 1)


class WidgetInspectCliTests(Base):
  def test_client_and_cli_widget_inspect_outline_svg_and_image_out(self):
    c = client.Client('http://localhost')
    c.request = Mock(return_value={'op': 'outline', 'tabs': [], 'figures': []})
    res = c.widget_inspect(
      42, op='figure', tab='results', sub_control='Log Scale', figure_id='results:fig-1',
      figure_index=1, format='image', include_card=False, full_page=False,
      theme='dark', width=1024, max_bytes=65536,
    )
    self.assertEqual(res['op'], 'outline')
    self.assertEqual(
      c.request.call_args,
      unittest.mock.call(
        'POST',
        '/api/v1/messages/42/widget/inspect',
        {
          'op': 'figure', 'tab': 'results', 'sub_control': 'Log Scale',
          'figure_id': 'results:fig-1', 'figure_index': 1, 'format': 'image',
          'include_card': False, 'full_page': False, 'theme': 'dark',
          'width': 1024, 'max_bytes': 65536,
        },
        timeout=70,
        retries=0,
      ),
    )

    c_long = client.Client('http://localhost', timeout=95.0)
    c_long.request = Mock(return_value={'op': 'outline'})
    c_long.widget_inspect(42)
    self.assertEqual(
      c_long.request.call_args,
      unittest.mock.call('POST', '/api/v1/messages/42/widget/inspect', {'op': 'outline'}, timeout=95.0, retries=0),
    )

    calls = []
    png_bytes = b'\x89PNG\r\n\x1a\nFAKEPNG'
    svg_text = '<svg xmlns="http://www.w3.org/2000/svg"><rect width="10" height="10"/></svg>'

    class FakeClient:
      def widget_inspect(self, mid, **kw):
        calls.append((mid, kw))
        if kw.get('format') == 'svg':
          return {'message_id': mid, 'op': 'figure', 'format': 'svg', 'svg': svg_text, 'svg_bytes': len(svg_text)}
        if kw.get('op') == 'snapshot':
          return {
            'message_id': mid, 'op': 'snapshot', 'format': 'image',
            'image_mime': 'image/png', 'image_bytes': len(png_bytes),
            'image_base64': base64.b64encode(png_bytes).decode('ascii'),
          }
        return {'message_id': mid, 'op': 'outline', 'renderer': 'chrome', 'tabs': [], 'figures': []}

    with tempfile.TemporaryDirectory() as tmpdir, \
         patch.object(lyra_link, '_client', return_value=FakeClient()), \
         patch.object(lyra_link, '_resolve', side_effect=lambda h: h or 'bot'):
      buf = io.StringIO()
      with contextlib.redirect_stdout(buf):
        rc = lyra_link.main(['widget-inspect', '77', '--handle', 'bot'])
      self.assertEqual(rc, 0)
      parsed = json.loads(buf.getvalue())
      self.assertEqual(parsed['message_id'], 77)
      self.assertEqual(calls[-1][0], 77)
      self.assertEqual(calls[-1][1]['op'], 'outline')

      svg_out = Path(tmpdir) / 'fig.svg'
      buf = io.StringIO()
      with contextlib.redirect_stdout(buf):
        rc = lyra_link.main([
          'widget-inspect', 'bot', '77', '--op', 'figure', '--tab', 't1',
          '--sub-control', 'Mode B', '--figure', 't1:fig-1', '--format', 'svg',
          '--out', str(svg_out),
        ])
      self.assertEqual(rc, 0)
      parsed = json.loads(buf.getvalue())
      self.assertEqual(parsed['written_to'], str(svg_out))
      self.assertNotIn('svg', parsed)
      self.assertEqual(svg_out.read_text(encoding='utf-8'), svg_text)
      self.assertEqual(calls[-1][1]['sub_control'], 'Mode B')

      png_out = Path(tmpdir) / 'snap.png'
      buf = io.StringIO()
      with contextlib.redirect_stdout(buf):
        rc = lyra_link.main([
          'widget-inspect', '--message', '77', '--handle', 'bot', '--op', 'snapshot',
          '--full-page', '--theme', 'dark', '--width', '900', '--no-card', '--out', str(png_out),
        ])
      self.assertEqual(rc, 0)
      parsed = json.loads(buf.getvalue())
      self.assertEqual(parsed['written_to'], str(png_out))
      self.assertNotIn('image_base64', parsed)
      self.assertEqual(png_out.read_bytes(), png_bytes)
      self.assertTrue(calls[-1][1]['full_page'])
      self.assertIs(calls[-1][1]['include_card'], False)
      self.assertEqual(calls[-1][1]['theme'], 'dark')
      self.assertEqual(calls[-1][1]['width'], 900)

  def test_widget_inspect_out_uses_private_acl_for_image_and_svg(self):
    png_bytes = b'\x89PNG\r\n\x1a\nFAKEPNG'
    svg_text = '<svg xmlns="http://www.w3.org/2000/svg"><rect width="10" height="10"/></svg>'

    class FakeClient:
      def widget_inspect(self, mid, **kw):
        if kw.get('format') == 'svg':
          return {'message_id': mid, 'op': 'figure', 'format': 'svg', 'svg': svg_text, 'svg_bytes': len(svg_text)}
        return {
          'message_id': mid, 'op': 'snapshot', 'format': 'image',
          'image_mime': 'image/png', 'image_bytes': len(png_bytes),
          'image_base64': base64.b64encode(png_bytes).decode('ascii'),
        }

    with tempfile.TemporaryDirectory() as tmpdir, \
         patch.object(lyra_link, '_client', return_value=FakeClient()), \
         patch.object(lyra_link, '_resolve', side_effect=lambda h: h or 'bot'), \
         patch.object(store, 'atomic_write_bytes', wraps=store.atomic_write_bytes) as write:
      svg_out = Path(tmpdir) / 'fig.svg'
      with contextlib.redirect_stdout(io.StringIO()):
        rc = lyra_link.main(['widget-inspect', 'bot', '77', '--op', 'figure', '--format', 'svg', '--out', str(svg_out)])
      self.assertEqual(rc, 0)
      self.assertEqual(svg_out.read_text(encoding='utf-8'), svg_text)
      self.assertIs(write.call_args.kwargs.get('private_acl'), True)
      if os.name != 'nt':
        self.assertEqual(svg_out.stat().st_mode & 0o077, 0)

      png_out = Path(tmpdir) / 'snap.png'
      with contextlib.redirect_stdout(io.StringIO()):
        rc = lyra_link.main(['widget-inspect', 'bot', '77', '--op', 'snapshot', '--out', str(png_out)])
      self.assertEqual(rc, 0)
      self.assertEqual(png_out.read_bytes(), png_bytes)
      self.assertIs(write.call_args.kwargs.get('private_acl'), True)
      if os.name != 'nt':
        self.assertEqual(png_out.stat().st_mode & 0o077, 0)
      self.assertEqual(write.call_count, 2)


if __name__ == '__main__':
  unittest.main()
