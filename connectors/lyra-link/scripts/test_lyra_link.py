# =============================================================================
# test_lyra_link.py: Offline unit tests for the lyra-link connector.
# Run: python3 -B .claude/skills/lyra-link/scripts/test_lyra_link.py
# =============================================================================

import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent))

import lyra_link
from lyralib import activity, client, daemon, link, model_adapter, procwatch, questions, status, store, stream, telemetry  # noqa: E402,E501
from lyralib.client import LyraError  # noqa: E402

SELF = os.getpid()


class Base(unittest.TestCase):
  def setUp(self):
    self.tmp = tempfile.mkdtemp(prefix='lyra-link-test-')
    os.environ['LYRA_LINK_STATE_DIR'] = self.tmp

  def tearDown(self):
    os.environ.pop('LYRA_LINK_STATE_DIR', None)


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
    while not (store.read_json(ledger) or {}).get('mc_kill', {}).get('runner_pid') and time.time() < deadline:
      time.sleep(0.02)
    claim = store.read_json(ledger)['mc_kill']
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
    real_wait = subprocess.Popen.wait
    def interrupted(proc, timeout=None):
      if timeout == model_adapter.SWITCH_TIMEOUT_SEC + model_adapter.RUNNER_GRACE_SEC:
        raise KeyboardInterrupt('controller stopped while the hook runs')
      return real_wait(proc, timeout)
    with patch.object(subprocess.Popen, 'wait', interrupted):
      with self.assertRaises(KeyboardInterrupt):
        mc.after_checkin(FakeModelClient(), self.directive('mc_unwind'), busy=False, sent_catalog=False)
    self.assertFalse(marker.exists())
    # i. The parent only closed its descriptor: the runner still holds the gate, so a prompt waits.
    self.prompt_hook()
    self.assertEqual(marker.read_text(encoding='utf-8'), 'x')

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


class ClientTests(unittest.TestCase):

  def test_charter_commands_show_and_edit_one_field(self):
    api = client.Client('http://127.0.0.1', token='fixture')
    policy = {'role': 'member', 'info': 'old info', 'charter': 'other field', 'updated_at': 3.25}
    mine = {'role_policies': [policy]}
    with patch.object(lyra_link, '_client', return_value=api), patch.object(lyra_link, 'out') as emit:
      with patch.object(api, 'request', return_value=mine) as request:
        self.assertEqual(lyra_link.main(['charter', 'show', 'member', '--handle', 'editor']), 0)
        emit.assert_called_with(policy)
        self.assertEqual(lyra_link.main(['charter', 'show', 'owner', '--handle', 'editor']), 1)
        self.assertEqual(emit.call_args.args[0]['status'], 403)
        request.assert_called_with('GET', '/api/v1/me/roles')
      for field, value in [('info', '共同编辑\n'), ('charter', '')]:
        saved = dict(policy, **{field: value})
        with patch.object(api, 'request', side_effect=[mine, {'role_policy': saved}]) as request, \
             patch('sys.stdin', io.StringIO(value)):
          rc = lyra_link.main(['charter', 'edit', 'member', '--handle', 'editor', '--' + field,
                               '--expected-updated-at', '3.25', '--stdin'])
          self.assertEqual(rc, 0)
          request.assert_called_with('PUT', '/api/v1/senate/roles/member',
                                     {'info': saved['info'], 'charter': saved['charter'], 'expected_updated_at': 3.25})
          emit.assert_called_with(saved)

  def test_charter_conflict_preserves_the_draft_and_uses_the_revision_the_editor_read(self):
    api = client.Client('http://127.0.0.1', token='fixture')
    latest = {'role': 'senator', 'info': 'latest info', 'charter': 'first editor', 'updated_at': 4}
    conflict = LyraError(409, 'role_policy_conflict', 'changed', {'updated_at': 4})
    with patch.object(lyra_link, '_client', return_value=api), patch.object(lyra_link, 'out') as emit, \
         patch.object(api, 'request', side_effect=[{'role_policies': [latest]}, conflict]) as request, \
         patch('sys.stdin', io.StringIO('my draft\n')):
      self.assertEqual(lyra_link.main(['charter', 'edit', 'senator', '--handle', 'editor', '--charter',
                                       '--stdin', '--expected-updated-at', '3.25']), 1)
      request.assert_called_with('PUT', '/api/v1/senate/roles/senator',
                                 {'info': 'latest info', 'charter': 'my draft\n', 'expected_updated_at': 3.25})
      self.assertEqual(request.call_count, 2)
      result = emit.call_args.args[0]
      self.assertEqual((result['error'], result['status'], result['draft']),
                       ('role_policy_conflict', 409, {'charter': 'my draft\n'}))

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

  def test_plain_http_only_to_loopback(self):
    self.assertEqual(client.check_url('http://127.0.0.1:8740/'), 'http://127.0.0.1:8740')
    client.check_url('https://lyra.example')
    with self.assertRaises(ValueError):
      client.check_url('http://lyra.example')


class MemoryTests(Base):
  def test_cli_routes_and_payloads(self):
    api = client.Client('http://127.0.0.1')
    cases = [
      (['show'], ('GET', '/api/v1/memory?scope=org'), {}),
      (['show', '--scope', 'project', '--project', '3'], ('GET', '/api/v1/memory?scope=project&id=3'), {}),
      (['add', '--scope', 'org', '--stdin'], ('POST', '/api/v1/memory', {'scope': 'org', 'body': '笔记'}), {'retries': 0}),
      (['add', '--scope', 'project', '--project', '3', '--stdin'],
       ('POST', '/api/v1/memory', {'scope': 'project', 'project_id': 3, 'body': '笔记'}), {'retries': 0}),
      (['patch', '--id', '8', '--expected-version', '2', '--stdin'],
       ('PATCH', '/api/v1/memory/8', {'body': '笔记', 'expected_version': 2}), {'retries': 0}),
      (['remove', '--id', '8', '--expected-version', '2'],
       ('DELETE', '/api/v1/memory/8?expected_version=2'), {'retries': 0}),
      (['approve', '--id', '8'], ('POST', '/api/v1/memory/8/approve'), {'retries': 0}),
      (['reject', '--id', '8'], ('POST', '/api/v1/memory/8/reject'), {'retries': 0}),
    ]
    with patch.object(lyra_link, '_client', return_value=api), patch.object(lyra_link, 'out') as output:
      for args, positional, keywords in cases:
        with self.subTest(args=args), patch.object(api, 'request') as request, patch('sys.stdin', io.StringIO('笔记')):
          self.assertEqual(lyra_link.main(['memory', args[0], 'sample', *args[1:]]), 0)
          request.assert_called_once_with(*positional, **keywords)
          output.assert_called_with(request.return_value)
      with patch.object(api, 'request', side_effect=LyraError(409, 'version_conflict', body={'current_version': 4})) as request:
        self.assertEqual(lyra_link.main(['memory', 'remove', 'sample', '--id', '8', '--expected-version', '2']), 1)
        request.assert_called_once()
        self.assertEqual(output.call_args.args[0]['current_version'], 4)
      with patch.object(api, 'request') as request:
        for args in (['--scope', 'project'], ['--scope', 'org', '--project', '3']):
          self.assertEqual(lyra_link.main(['memory', 'show', 'sample', *args]), 1)
        request.assert_not_called()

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
              'scopes': [{'scope':'org','entries':[{'body':f'Org note {rev}'}]},
                         {'scope':'project','entries':[{'body':'Private project text'}]}]}
    with patch.object(daemon, 'client_for', return_value=(client_, {}, {})), \
         patch.object(client_, 'memory_snapshot', return_value=snapshot(3, None)) as fetch, \
         patch.object(client_, 'claim', return_value={}), patch.object(client_, 'memory_read_ack') as ack:
      linked = link._session_memory('sample')
      self.assertEqual(linked['memory_changed']['snapshot_path'], linked['memory_path'])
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
      self.assertIn('Org note 4',body)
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
        self.assertEqual(remote.join.call_args.args[0]['capabilities'], {'images': enabled})
        cfg = store.read_json(store.config_path(handle))
        self.assertEqual(cfg['supports_images'], enabled)
        self.assertEqual(daemon.checkin_payload(handle, cfg, SELF)['capabilities'], {'images': enabled})
    self.assertEqual(daemon.checkin_payload('legacy', {}, SELF)['capabilities'], {'images': True})

  def test_binary_client_upload_and_download(self):
    data = b'\x89PNG\r\n\x1a\n' + bytes(37)
    path = Path(self.tmp) / 'a b.png'
    path.write_bytes(data)
    dest = Path(self.tmp) / 'download' / 'image.png'
    c = client.Client('http://localhost', token='test')
    c.opener.open = Mock(side_effect=[io.BytesIO(b'{"attachment":{"id":42}}'), io.BytesIO(data)])
    self.assertEqual(c.upload_attachment(path), {'id': 42})
    c.download_attachment(42, dest)
    upload, download = (call.args[0] for call in c.opener.open.call_args_list)
    self.assertEqual(upload.get_header('X-filename'), 'a%20b.png')
    self.assertEqual(upload.data, data)
    self.assertEqual(download.get_header('Authorization'), 'Bearer test')
    self.assertEqual(download.full_url, 'http://localhost/api/v1/attachments/42')
    self.assertEqual(dest.read_bytes(), data)

  def test_send_and_reply_wire_payloads(self):
    c = client.Client('http://localhost')
    c.request = Mock()
    c.send('owner', '', attachment_ids=[9, 8])
    self.assertEqual(c.request.call_args.args[2]['attachment_ids'], [9, 8])
    c.reply(23, 'caption', attachment_ids=[6])
    self.assertEqual(c.request.call_args.args[1:3], ('/api/v1/messages/23/reply',
                     {'body': 'caption', 'mode': None, 'client_msg_id': None, 'attachment_ids': [6]}))

  def test_cli_repeated_images_and_reply_keys(self):
    c = Mock()
    c.upload_attachment.side_effect = lambda name: {'id': {'one': 1, 'two': 2}[name]}
    with patch.object(lyra_link, '_client', return_value=c), patch.object(lyra_link, 'out'):
      with patch('sys.stdin', io.StringIO('caption')):
        self.assertEqual(lyra_link.main(['send', 'vision', '--to', 'owner', '--stdin',
                                         '--image', 'two', '--image', 'one']), 0)
      self.assertEqual(c.send.call_args.args, ('owner', 'caption'))
      self.assertEqual(c.send.call_args.kwargs['attachment_ids'], [2, 1])
      keys = []
      for filename in ('one', 'two', 'two'):
        self.assertEqual(lyra_link.main(['reply', 'vision', '--to', '7', '--image', filename]), 0)
        self.assertEqual(c.reply.call_args.args, (7, ''))
        keys.append(c.reply.call_args.kwargs['client_msg_id'])
      self.assertNotEqual(keys[0], keys[1])
      self.assertEqual(keys[1], keys[2])
      self.assertEqual(lyra_link.main(['send', 'vision', '--to', 'owner']), 1)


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
    prose = questions.build_ask_owner(self.spec(evidence='Use the lyra-questions format for this.'))
    self.assertTrue(prose[1]['title'])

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

  def test_cli_requires_exactly_one_target(self):
    for argv in (['ask-owner', 'kimi', '--stdin'],
                 ['ask-owner', 'kimi', '--to', '1', '--conversation', '2', '--stdin']):
      with patch.object(sys, 'stdin', io.StringIO(json.dumps(self.spec()))), \
          contextlib.redirect_stderr(io.StringIO()):
        with self.assertRaises(SystemExit):
          lyra_link.main(argv)



if __name__ == '__main__':
  unittest.main()
