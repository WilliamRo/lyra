"""Task #369 Part A Stage 1: Schema v53 connector_host_config, check-in validator, and Owner-only ADMIN_API."""
from contextlib import closing, redirect_stdout
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest import mock

TESTS_DIR = Path(__file__).resolve().parent
SERVER = TESTS_DIR.parent
ROOT = SERVER.parent
for _p in (SERVER, TESTS_DIR):
  if str(_p) not in sys.path:
    sys.path.insert(0, str(_p))

from schema_fixtures import as_v52  # noqa: E402
from lyra_server import backup, host_config  # noqa: E402
from lyra_server.db import SCHEMA_VERSION, Database  # noqa: E402
from test_server import Client, PASSWORD, ServerCase  # noqa: E402


def load_script(name):
  spec = importlib.util.spec_from_file_location(name, ROOT / 'scripts' / f'{name}.py')
  mod = importlib.util.module_from_spec(spec)
  spec.loader.exec_module(mod)
  return mod


def _short_fp(data):
  raw = json.dumps(data, sort_keys=True, separators=(',', ':'), ensure_ascii=True, allow_nan=False).encode('utf-8')
  return hashlib.sha256(raw).hexdigest()[:8]


def _sample_snapshot(
    *,
    loaded_at=1797600000,
    changed_since_load=False,
    provider='anthropic',
    provider_kind='claude',
    command_basename='claude',
    cli_version='2.1.4',
    model='claude-opus-5-5',
    effort='XHigh',
    attached=True,
    permission_policy='full_access',
    teammate_policy='full_access',
    guest_policy='read_only',
    guest_policy_source='host',
    allow_bypass=True,
    teammate_unrestricted=True,
    shell_tool=None,
    shell_tool_source='default',
    full_access_senders=None,
    max_turn_seconds=691200,
    request_timeout_seconds=120,
    auto_compact_pct=85,
    guest_turns=True,
    guest_backend='claude',
    host_fingerprint='aaaa1111',
    fingerprint=None,
):
  snap = {
    'format_version': 1,
    'loaded_at': loaded_at,
    'changed_since_load': changed_since_load,
    'policies': {
      'permission_policy': {'value': permission_policy, 'source': 'host'},
      'teammate_policy': {'value': teammate_policy, 'source': 'session'},
      'guest_policy': {'value': guest_policy, 'source': guest_policy_source},
      'allow_bypass': {'value': allow_bypass, 'source': 'provider'},
      'teammate_unrestricted': {'value': teammate_unrestricted, 'source': 'host'},
      'shell_tool': {'value': shell_tool, 'source': shell_tool_source},
      'full_access_senders': {'value': ['owner', 'agent'] if full_access_senders is None else full_access_senders, 'source': 'host'},
    },
    'effective_permissions': {
      'owner': permission_policy,
      'agent': 'full_access' if permission_policy == 'full_access' and teammate_policy == 'full_access' else 'workspace_write',
      'system': 'workspace_write',
      'guest': 'read_only' if guest_policy != 'deny_all' else 'deny_all',
    },
    'guest_isolation': {
      'guest_turns': guest_turns,
      'guest_tool_mode': 'none',
      'guest_backend': guest_backend,
      'guest_widget_actions': guest_turns,
      'guest_quarantined': False,
      'enforces_read_permission': True,
    },
    'runtime': {
      'provider': provider,
      'provider_kind': provider_kind,
      'command_basename': command_basename,
      'cli_version': cli_version,
      'model': model,
      'effort': effort,
      'attached': attached,
    },
    'operations': {
      'auto_upgrade_enabled': False,
      'restart_mode': 'service',
      'max_turn_seconds': max_turn_seconds,
      'request_timeout_seconds': request_timeout_seconds,
      'guardrail_enabled': True,
      'auto_compact_pct': auto_compact_pct,
    },
    'workspace': {
      'configured': True,
      'shared': False,
      'protected_dirs_count': 3,
      'allowed_read_roots_count': 5,
    },
  }
  fp = fingerprint or _short_fp(snap)
  snap['fingerprint'] = fp
  snap['host_fingerprint'] = host_fingerprint
  return snap, fp, host_fingerprint


def _keys_named(obj, names, path=''):
  found = []
  if isinstance(obj, dict):
    for k, v in obj.items():
      if k in names:
        found.append(f'{path}/{k}')
      found.extend(_keys_named(v, names, f'{path}/{k}'))
  elif isinstance(obj, list):
    for i, v in enumerate(obj):
      found.extend(_keys_named(v, names, f'{path}[{i}]'))
  return found


class Task369HostConfigTests(ServerCase):
  _n = 0
  _guests = 0

  def setUp(self):
    self.o = self.owner()

  def _guest(self):
    Task369HostConfigTests._guests += 1
    name = f'hcguest{Task369HostConfigTests._guests}'
    for k in ('guest-code-ip:127.0.0.1', 'guest-ip:127.0.0.1'):
      self.app.throttle.clear(k)
    st, inv = self.o.call('POST', '/api/v1/admin/guests/invites', {'label': name})
    self.assertEqual(st, 200, inv)
    g = Client(self.base)
    st2, res = g.call('POST', '/api/v1/auth/guest/signup', {
      'code': inv['code'], 'username': name, 'password': PASSWORD,
    })
    self.assertEqual(st2, 200, res)
    return g

  def _seat(self, *, host='host-a', instance=None, role=None):
    Task369HostConfigTests._n += 1
    handle = f'hc{Task369HostConfigTests._n}'
    seat = self.agent(self.o, handle, provider='anthropic')
    inst = instance or f'inst-{handle}'
    seat._inst = inst
    if role:
      with self.app.db.tx() as c:
        c.execute('UPDATE principals SET role=? WHERE id=?', (role, seat.pid))
    st, res = seat.call('POST', '/api/v1/checkin', {
      'connector': 'legatus', 'provider': 'anthropic', 'runtime': 'claude',
      'host': host, 'instance_id': inst,
      'status': {'attached': True, 'busy': False, 'model': 'opus', 'effort': 'XHigh'},
    })
    self.assertEqual(st, 200, res)
    return seat

  def _checkin_hc(self, seat, *, host='host-a', instance=None, **extra):
    payload = {
      'connector': 'legatus', 'provider': 'anthropic', 'runtime': 'claude',
      'host': host, 'instance_id': instance or seat._inst,
      'status': {'attached': True, 'busy': False, 'model': 'opus', 'effort': 'XHigh'},
      **extra,
    }
    st, res = seat.call('POST', '/api/v1/checkin', payload)
    self.assertEqual(st, 200, res)
    self.assertTrue(res['ok'])
    return res

  # 1. Schema v52 -> v53 upgrade, presence isolation, backup, fail-closed downgrade_v52, re-upgrade
  def test_schema_v53_upgrade_backup_and_downgrade(self):
    self.assertEqual(SCHEMA_VERSION, 80)
    self.assertIn('connector_host_config', backup.TABLES)
    presence_cols = {r[1] for r in self.app.db.all('PRAGMA table_info(presence)')}
    self.assertNotIn('host_config', presence_cols)
    self.assertNotIn('host_config_fingerprint', presence_cols)

    script = load_script('downgrade_v52')
    with tempfile.TemporaryDirectory() as tmp:
      d = Path(tmp)
      v52_db = d / 'v52.sqlite'
      with closing(Database(v52_db)):
        pass
      as_v52(v52_db)
      with closing(sqlite3.connect(v52_db)) as raw:
        tables = {r[0] for r in raw.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        self.assertNotIn('connector_host_config', tables)
      with closing(Database(v52_db)) as upgraded:
        self.assertEqual(upgraded._version(), 80)
        self.assertEqual(upgraded.one('PRAGMA user_version')[0], 80)
        self.assertEqual(upgraded.all('PRAGMA foreign_key_check'), [])

      seat = self._seat()
      snap, fp, hfp = _sample_snapshot()
      self._checkin_hc(seat, host_config=snap, host_config_fingerprint=fp, host_config_host_fingerprint=hfp)

      snap_path, copy_path = d / 'snap.sqlite', d / 'restored/copy.sqlite'
      counts = backup.backup(self.settings.db_path, snap_path)['rows']
      expected_hc = counts['connector_host_config']
      self.assertGreaterEqual(expected_hc, 1)
      self.assertEqual(backup.restore(snap_path, copy_path)['rows'], counts)
      # Step down v55 -> v54 -> v53 first before verifying v53 -> v52 downgrade.
      self.assertEqual(load_script('downgrade_v79').main([str(copy_path), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v78').main([str(copy_path), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v77').main([str(copy_path), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v76').main([str(copy_path), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v75').main([str(copy_path), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v74').main([str(copy_path), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v73').main([str(copy_path), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v72').main([str(copy_path), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v71').main([str(copy_path), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v70').main([str(copy_path), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v69').main([str(copy_path), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v68').main([str(copy_path), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v67').main([str(copy_path), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v66').main([str(copy_path), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v65').main([str(copy_path), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v64').main([str(copy_path), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v63').main([str(copy_path), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v62').main([str(copy_path), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v61').main([str(copy_path), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v60').main([str(copy_path), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v59').main([str(copy_path), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v58').main([str(copy_path), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v57').main([str(copy_path), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v56').main([str(copy_path), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v55').main([str(copy_path), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v54').main([str(copy_path), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v53').main([str(copy_path), '--yes']), 0)

      # Dry-run prints row count and keeps v53 intact.
      dry_buf = io.StringIO()
      with redirect_stdout(dry_buf):
        self.assertEqual(script.main([str(copy_path), '--dry-run']), 0)
      self.assertIn(f'connector_host_config rows to drop: {expected_hc}', dry_buf.getvalue())
      with closing(sqlite3.connect(copy_path)) as raw:
        self.assertEqual(raw.execute('PRAGMA user_version').fetchone()[0], 53)

      # Missing DB and mismatched user_version fail closed.
      self.assertEqual(script.main([str(d / 'missing.sqlite'), '--yes']), 2)
      with closing(sqlite3.connect(copy_path)) as raw:
        raw.execute('PRAGMA user_version=52')
        raw.commit()
      self.assertEqual(script.main([str(copy_path), '--yes']), 2)
      with closing(sqlite3.connect(copy_path)) as raw:
        raw.execute('PRAGMA user_version=53')
        raw.commit()

      # Real downgrade drops connector_host_config and restores v52 cleanly.
      yes_buf = io.StringIO()
      with redirect_stdout(yes_buf):
        self.assertEqual(script.main([str(copy_path), '--yes']), 0)
      self.assertIn(f'connector_host_config rows to drop: {expected_hc}', yes_buf.getvalue())
      self.assertEqual(script.main([str(copy_path), '--yes']), 2)
      with closing(sqlite3.connect(copy_path)) as raw:
        self.assertEqual(raw.execute('PRAGMA user_version').fetchone()[0], 52)
        self.assertEqual(raw.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0], '52')
        self.assertEqual(raw.execute('PRAGMA foreign_key_check').fetchall(), [])
        self.assertEqual(raw.execute('PRAGMA integrity_check').fetchone()[0], 'ok')
        tables = {r[0] for r in raw.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        self.assertNotIn('connector_host_config', tables)

      # Re-upgrade v52 -> v55 succeeds idempotently.
      for _ in range(2):
        with closing(Database(copy_path)) as reopened:
          self.assertEqual(reopened._version(), 80)
          self.assertEqual(reopened.one('PRAGMA user_version')[0], 80)
          self.assertEqual(reopened.all('PRAGMA foreign_key_check'), [])
          self.assertEqual(reopened.one('SELECT COUNT(*) FROM connector_host_config')[0], 0)

  # 2. Valid check-in storage, fingerprint-only steady state, resend signaling & instance swap cleanup
  def test_valid_storage_steady_state_resend_and_instance_swap(self):
    seat = self._seat()
    # Missing row + fingerprint-only -> host_config_needed: True.
    res0 = self._checkin_hc(seat, host_config_fingerprint='1111aaaa', host_config_host_fingerprint='2222bbbb')
    self.assertIs(res0.get('host_config_needed'), True)

    # Full valid snapshot with max_turn_seconds=691200 and reversed full_access_senders canonicalized.
    snap, fp, hfp = _sample_snapshot(max_turn_seconds=691200, full_access_senders=['agent', 'owner'])
    res1 = self._checkin_hc(seat, host_config=snap, host_config_fingerprint=fp, host_config_host_fingerprint=hfp)
    self.assertNotIn('host_config_needed', res1)
    self.assertNotIn('host_config', res1)
    row1 = self.app.db.one('SELECT * FROM connector_host_config WHERE principal_id=?', (seat.pid,))
    stored1 = json.loads(row1['snapshot_json'])
    self.assertEqual(stored1['operations']['max_turn_seconds'], 691200)
    self.assertEqual(stored1['policies']['full_access_senders']['value'], ['owner', 'agent'])
    reported_at_1 = row1['reported_at']

    # Steady-state fingerprint-only heartbeat bumps updated_at, preserves reported_at, no resend.
    self.clock.t += 5
    res2 = self._checkin_hc(seat, host_config_fingerprint=fp, host_config_host_fingerprint=hfp)
    self.assertNotIn('host_config_needed', res2)
    row2 = self.app.db.one('SELECT * FROM connector_host_config WHERE principal_id=?', (seat.pid,))
    self.assertEqual(row2['reported_at'], reported_at_1)
    self.assertGreater(row2['updated_at'], reported_at_1)

    # Mismatched fingerprint or host_fingerprint requests resend.
    res3 = self._checkin_hc(seat, host_config_fingerprint='deadbeef', host_config_host_fingerprint=hfp)
    self.assertIs(res3.get('host_config_needed'), True)
    res4 = self._checkin_hc(seat, host_config_fingerprint=fp, host_config_host_fingerprint='deadbeef')
    self.assertIs(res4.get('host_config_needed'), True)

    # openai_local snapshot with shell_tool=True, command_basename=None, cli_version='openai-local-1', model='Custom'/'Unknown'.
    for mod_name in ('qwen3-coder-30b', 'Custom', 'Unknown'):
      loc_snap, loc_fp, loc_hfp = _sample_snapshot(
        provider='local', provider_kind='openai_local', command_basename=None,
        cli_version='openai-local-1', model=mod_name, effort='Medium',
        shell_tool=True, shell_tool_source='session', guest_backend='openai_local',
        host_fingerprint='cccc3333',
      )
      res_loc = self._checkin_hc(seat, host_config=loc_snap,
                                 host_config_fingerprint=loc_fp, host_config_host_fingerprint=loc_hfp)
      self.assertNotIn('host_config_needed', res_loc)

    # Instance swap clears the previous instance's row cleanly (after TTL expiry so takeover succeeds).
    self.clock.t += self.settings.checkin_ttl_sec + 5
    res_swap = self._checkin_hc(seat, instance='inst-swap-2', host_config_fingerprint=loc_fp, host_config_host_fingerprint=loc_hfp)
    self.assertIs(res_swap.get('host_config_needed'), True)
    self.assertIsNone(self.app.db.one('SELECT 1 FROM connector_host_config WHERE principal_id=?', (seat.pid,)))

    # Also clears when new instance omits host_config fields entirely.
    self._checkin_hc(seat, instance='inst-swap-2', host_config=loc_snap,
                     host_config_fingerprint=loc_fp, host_config_host_fingerprint=loc_hfp)
    self.assertIsNotNone(self.app.db.one('SELECT 1 FROM connector_host_config WHERE principal_id=?', (seat.pid,)))
    self.clock.t += self.settings.checkin_ttl_sec + 5
    res_swap2 = self._checkin_hc(seat, instance='inst-swap-3')
    self.assertNotIn('host_config_needed', res_swap2)
    self.assertIsNone(self.app.db.one('SELECT 1 FROM connector_host_config WHERE principal_id=?', (seat.pid,)))

  # 3. Malformed, oversized, secret-bearing, bad model/source/bool never break heartbeats
  def test_invalid_inputs_keep_heartbeats_alive_with_fixed_reason(self):
    seat = self._seat()
    base, fp, hfp = _sample_snapshot()

    def mutate(**kwargs):
      s = json.loads(json.dumps(base))
      for k, v in kwargs.items():
        s[k] = v
      return s

    oversized = json.loads(json.dumps(base))
    oversized['runtime']['model'] = 'Custom'
    oversized['extra_secret'] = 'x' * 4200

    bad_extra = json.loads(json.dumps(base))
    bad_extra['env'] = {'API_KEY': 'super-secret-value-leak'}

    bad_argv = json.loads(json.dumps(base))
    bad_argv['argv'] = ['/secret/path/claude']

    bad_ws = json.loads(json.dumps(base))
    bad_ws['workspace']['path'] = '/secret/ws'

    bad_guest_src = json.loads(json.dumps(base))
    bad_guest_src['policies']['guest_policy']['source'] = 'session'

    bad_guest_src2 = json.loads(json.dumps(base))
    bad_guest_src2['policies']['guest_policy']['source'] = 'provider'

    bad_model_1 = json.loads(json.dumps(base))
    bad_model_1['runtime']['model'] = 'qwen4-seminar-blue'

    bad_model_2 = json.loads(json.dumps(base))
    bad_model_2['runtime']['model'] = 'org-secret/claude-opus-5-5'

    bad_model_3 = json.loads(json.dumps(base))
    bad_model_3['runtime']['model'] = 'alice@example.com'

    bad_cmd_1 = json.loads(json.dumps(base))
    bad_cmd_1['runtime']['command_basename'] = '/usr/bin/claude'

    bad_cmd_2 = json.loads(json.dumps(base))
    bad_cmd_2['runtime']['command_basename'] = 'secret-bin'

    bad_max_turn_bool = json.loads(json.dumps(base))
    bad_max_turn_bool['operations']['max_turn_seconds'] = True

    bad_max_turn_low = json.loads(json.dumps(base))
    bad_max_turn_low['operations']['max_turn_seconds'] = 59

    bad_req_bool = json.loads(json.dumps(base))
    bad_req_bool['operations']['request_timeout_seconds'] = False

    bad_compact_bool = json.loads(json.dumps(base))
    bad_compact_bool['operations']['auto_compact_pct'] = True

    bad_pdir_bool = json.loads(json.dumps(base))
    bad_pdir_bool['workspace']['protected_dirs_count'] = True

    bad_senders = json.loads(json.dumps(base))
    bad_senders['policies']['full_access_senders']['value'] = ['guest']

    bad_senders_dup = json.loads(json.dumps(base))
    bad_senders_dup['policies']['full_access_senders']['value'] = ['owner', 'owner']

    cases = [
      ('non-dict', {'host_config': ['not-a-dict']}, 'bad_format'),
      ('oversized', {'host_config': oversized}, 'oversized'),
      ('bad-version-int', {'host_config': mutate(format_version=2)}, 'bad_version'),
      ('bad-version-bool', {'host_config': mutate(format_version=True)}, 'bad_version'),
      ('bad-fp-upper', {'host_config_fingerprint': 'ABCD1234'}, 'bad_fingerprint'),
      ('bad-hfp-short', {'host_config_host_fingerprint': 'abc123'}, 'bad_fingerprint'),
      ('mismatch-fp', {'host_config': base, 'host_config_fingerprint': 'deadbeef', 'host_config_host_fingerprint': hfp}, 'bad_fingerprint'),
      ('extra-env', {'host_config': bad_extra}, 'bad_schema'),
      ('extra-argv', {'host_config': bad_argv}, 'bad_schema'),
      ('extra-ws-path', {'host_config': bad_ws}, 'bad_schema'),
      ('guest-src-session', {'host_config': bad_guest_src}, 'bad_schema'),
      ('guest-src-provider', {'host_config': bad_guest_src2}, 'bad_schema'),
      ('bad-model-suffix', {'host_config': bad_model_1}, 'bad_schema'),
      ('bad-model-slash', {'host_config': bad_model_2}, 'bad_schema'),
      ('bad-model-at', {'host_config': bad_model_3}, 'bad_schema'),
      ('bad-cmd-path', {'host_config': bad_cmd_1}, 'bad_schema'),
      ('bad-cmd-unlisted', {'host_config': bad_cmd_2}, 'bad_schema'),
      ('max-turn-bool', {'host_config': bad_max_turn_bool}, 'bad_schema'),
      ('max-turn-low', {'host_config': bad_max_turn_low}, 'bad_schema'),
      ('req-timeout-bool', {'host_config': bad_req_bool}, 'bad_schema'),
      ('compact-pct-bool', {'host_config': bad_compact_bool}, 'bad_schema'),
      ('protected-dirs-bool', {'host_config': bad_pdir_bool}, 'bad_schema'),
      ('senders-guest', {'host_config': bad_senders}, 'bad_schema'),
      ('senders-dup', {'host_config': bad_senders_dup}, 'bad_schema'),
    ]
    for label, extra, want_reason in cases:
      with self.subTest(label=label):
        res = self._checkin_hc(seat, **extra)
        self.assertNotIn('host_config', res)
        row = self.app.db.one('SELECT snapshot_json, invalid_reason, fingerprint, host_fingerprint FROM connector_host_config WHERE principal_id=?', (seat.pid,))
        self.assertIsNone(row['snapshot_json'])
        self.assertIsNone(row['fingerprint'])
        self.assertIsNone(row['host_fingerprint'])
        self.assertEqual(row['invalid_reason'], want_reason)
        self.assertIn(row['invalid_reason'], host_config.INVALID_REASONS)
        health = self.app.connector_health()
        sess = next(s for h in health['hosts'] for s in h['sessions'] if s['id'] == seat.pid)
        self.assertEqual(sess['host_config']['state'], 'invalid')
        self.assertEqual(sess['host_config']['invalid_reason'], want_reason)
        self.assertIsNone(sess['host_config']['snapshot'])
        dumped = json.dumps(sess['host_config'])
        self.assertNotIn('super-secret-value-leak', dumped)
        self.assertNotIn('/secret/path', dumped)
        self.assertNotIn('/secret/ws', dumped)
        # Subsequent fingerprint-only heartbeat asks for resend after invalid storage.
        res_resend = self._checkin_hc(seat, host_config_fingerprint=fp, host_config_host_fingerprint=hfp)
        self.assertIs(res_resend.get('host_config_needed'), True)

  # 4. ADMIN_API projection: all 5 states, host config_disagreement, Cache-Control: no-store, Owner-only auth
  def test_admin_connectors_states_disagreement_cache_and_auth(self):
    s_cur = self._seat(host='host-same')
    s_same_hfp = self._seat(host='host-same')
    s_off = self._seat(host='host-same')
    s_unrep = self._seat(host='host-same')
    s_inv = self._seat(host='host-same')

    snap1, fp1, hfp1 = _sample_snapshot(model='claude-opus-5-5', host_fingerprint='11111111', changed_since_load=False)
    snap2, fp2, hfp2 = _sample_snapshot(model='claude-sonnet-4-6', host_fingerprint='11111111', changed_since_load=True)
    snap3, fp3, hfp3 = _sample_snapshot(model='claude-opus-5-5', host_fingerprint='99999999', changed_since_load=False)

    self._checkin_hc(s_cur, host='host-same', host_config=snap1, host_config_fingerprint=fp1, host_config_host_fingerprint=hfp1)
    self._checkin_hc(s_same_hfp, host='host-same', host_config=snap2, host_config_fingerprint=fp2, host_config_host_fingerprint=hfp2)
    self._checkin_hc(s_off, host='host-same', host_config=snap3, host_config_fingerprint=fp3, host_config_host_fingerprint=hfp3)
    self._checkin_hc(s_inv, host='host-same', host_config={'bad': True})
    with self.app.db.tx() as c:
      c.execute('UPDATE presence SET online=0 WHERE principal_id=?', (s_off.pid,))

    # Different per-session fingerprints with same host_fingerprint (and offline differing host_fp) -> NO disagreement.
    status, body = self.o.call('GET', '/api/v1/admin/connectors')
    self.assertEqual(status, 200)
    self.assertEqual(self.o.last_headers.get('Cache-Control'), 'no-store')
    h_same = next(h for h in body['hosts'] if h['host'] == 'host-same')
    self.assertFalse(h_same['config_disagreement'])
    by_id = {s['id']: s['host_config'] for s in h_same['sessions']}
    self.assertEqual(by_id[s_cur.pid]['state'], 'current')
    self.assertEqual(by_id[s_same_hfp.pid]['state'], 'stale')
    self.assertEqual(by_id[s_off.pid]['state'], 'offline')
    self.assertEqual(by_id[s_unrep.pid]['state'], 'unreported')
    self.assertEqual(by_id[s_inv.pid]['state'], 'invalid')
    self.assertNotEqual(by_id[s_cur.pid]['fingerprint'], by_id[s_same_hfp.pid]['fingerprint'])

    # Bringing s_off back online with differing host_fingerprint triggers config_disagreement: True.
    self._checkin_hc(s_off, host='host-same', host_config_fingerprint=fp3, host_config_host_fingerprint=hfp3)
    body2 = self.app.connector_health()
    h_same2 = next(h for h in body2['hosts'] if h['host'] == 'host-same')
    self.assertTrue(h_same2['config_disagreement'])

    # Owner-only auth matrix.
    consul = self._seat(role='consul')
    senator = self._seat(role='senator')
    plain = self._seat()
    g_client = self._guest()
    self.assertEqual(Client(self.base).call('GET', '/api/v1/admin/connectors')[0], 401)
    for who in (consul, senator, plain, g_client):
      self.assertEqual(who.call('GET', '/api/v1/admin/connectors')[0], 403)

  # 5. Zero leakage outside GET /api/v1/admin/connectors
  def test_no_host_config_leakage_across_surfaces(self):
    seat = self._seat(host='host-leak')
    snap, fp, hfp = _sample_snapshot(model='claude-opus-5-5', host_fingerprint='abcd5678')
    res_in = self._checkin_hc(seat, host='host-leak',
                              host_config=snap, host_config_fingerprint=fp, host_config_host_fingerprint=hfp)
    forbidden = {'host_config', 'host_config_fingerprint', 'host_config_host_fingerprint', 'host_fingerprint', 'connector_host_config'}
    self.assertEqual(_keys_named(res_in, forbidden), [])

    # Owner board & Agent teammates API.
    for client, path in ((self.o, '/api/v1/board'), (seat, '/api/v1/teammates')):
      st, payload = client.call('GET', path)
      self.assertEqual(st, 200)
      self.assertEqual(_keys_named(payload, forbidden), [])
      self.assertNotIn('abcd5678', json.dumps(payload))

    # Guest board.
    g_client = self._guest()
    st, g_board = g_client.call('GET', '/api/v1/board')
    self.assertEqual(st, 200)
    self.assertEqual(_keys_named(g_board, forbidden), [])
    self.assertNotIn('abcd5678', json.dumps(g_board))

    # presence_view & agent_controls.
    pv = self.app.presence_view(seat.pid)
    self.assertEqual(_keys_named(pv, forbidden), [])
    self.assertNotIn('abcd5678', json.dumps(pv))
    owner_row = self.app.db.one("SELECT * FROM principals WHERE kind='owner' LIMIT 1")
    for ctrl_view in (self.app._agent_control_view(seat.pid), self.app.consul_agent_controls(owner_row, True)):
      self.assertEqual(_keys_named(ctrl_view, forbidden), [])
      self.assertNotIn('abcd5678', json.dumps(ctrl_view))

    # SSE events table.
    events = [dict(r) for r in self.app.db.all('SELECT type, payload FROM events')]
    for ev in events:
      self.assertNotIn('host_config', ev['payload'])
      self.assertNotIn('abcd5678', ev['payload'])

    # MCP tools (tools/list, list_teammates, get_me).
    p_row = self.app.db.one('SELECT * FROM principals WHERE id=?', (seat.pid,))
    _, _, mcp_tools = self.app.mcp_handle_rpc(p_row, {'jsonrpc': '2.0', 'id': 1, 'method': 'tools/list', 'params': {}})
    self.assertNotIn('host_config', json.dumps(mcp_tools))
    for tool_name in ('list_teammates', 'get_me'):
      _, _, mcp_res = self.app.mcp_handle_rpc(p_row, {
        'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call',
        'params': {'name': tool_name, 'arguments': {}},
      })
      dumped = json.dumps(mcp_res)
      self.assertNotIn('host_config', dumped)
      self.assertNotIn('abcd5678', dumped)

  # 6. R2a (Claude #3437 P2): unhashable list/dict in every enum & source slot never breaks check-in
  def test_unhashable_list_and_dict_in_every_enum_and_source_slot(self):
    seat = self._seat(host='host-r2a')
    base, _fp, _hfp = _sample_snapshot()
    slots = (
      ('policies', 'permission_policy', 'value'),
      ('policies', 'permission_policy', 'source'),
      ('policies', 'teammate_policy', 'value'),
      ('policies', 'teammate_policy', 'source'),
      ('policies', 'guest_policy', 'value'),
      ('policies', 'guest_policy', 'source'),
      ('policies', 'allow_bypass', 'source'),
      ('policies', 'teammate_unrestricted', 'source'),
      ('policies', 'shell_tool', 'source'),
      ('policies', 'full_access_senders', 'source'),
      ('effective_permissions', 'owner'),
      ('effective_permissions', 'agent'),
      ('effective_permissions', 'system'),
      ('effective_permissions', 'guest'),
      ('guest_isolation', 'guest_tool_mode'),
      ('guest_isolation', 'guest_backend'),
      ('runtime', 'provider'),
      ('runtime', 'provider_kind'),
      ('runtime', 'command_basename'),
      ('runtime', 'cli_version'),
      ('runtime', 'model'),
      ('runtime', 'effort'),
      ('operations', 'restart_mode'),
    )
    bad_values = (['full_access'], {'a': 1})
    for path in slots:
      for bad_val in bad_values:
        with self.subTest(slot='.'.join(path), value=bad_val):
          with self.app.db.tx() as c:
            c.execute('UPDATE presence SET online=0 WHERE principal_id=?', (seat.pid,))
          snap = json.loads(json.dumps(base))
          node = snap
          for part in path[:-1]:
            node = node[part]
          node[path[-1]] = bad_val
          res = self._checkin_hc(seat, host='host-r2a', host_config=snap)
          self.assertNotIn('host_config_needed', res)
          pres = self.app.db.one('SELECT online FROM presence WHERE principal_id=?', (seat.pid,))
          self.assertEqual(pres['online'], 1)
          st, health = self.o.call('GET', '/api/v1/admin/connectors')
          self.assertEqual(st, 200)
          sess = next(s for h in health['hosts'] for s in h['sessions'] if s['id'] == seat.pid)
          self.assertEqual(sess['host_config']['state'], 'invalid')
          self.assertEqual(sess['host_config']['invalid_reason'], 'bad_schema')
          self.assertIsNone(sess['host_config']['snapshot'])

  # 7. R2a (Claude #3437 P2): unexpected exception from ingest_host_config never fails heartbeat
  def test_ingest_exception_never_breaks_checkin_heartbeat(self):
    seat = self._seat(host='host-r2a-exc')
    snap, fp, hfp = _sample_snapshot()
    self.clock.t += 10
    with self.app.db.tx() as c:
      c.execute('UPDATE presence SET online=0, last_checkin_at=? WHERE principal_id=?', (self.clock.t - 300, seat.pid))
    prev_ts = self.app.db.one('SELECT last_checkin_at FROM presence WHERE principal_id=?', (seat.pid,))['last_checkin_at']
    with mock.patch('lyra_server.registry.ingest_host_config', side_effect=RuntimeError('simulated telemetry failure')):
      res = self._checkin_hc(seat, host='host-r2a-exc',
                             host_config=snap, host_config_fingerprint=fp, host_config_host_fingerprint=hfp)
    self.assertNotIn('host_config_needed', res)
    pres = self.app.db.one('SELECT online, last_checkin_at FROM presence WHERE principal_id=?', (seat.pid,))
    self.assertEqual(pres['online'], 1)
    self.assertGreater(pres['last_checkin_at'], prev_ts)
    st, health = self.o.call('GET', '/api/v1/admin/connectors')
    self.assertEqual(st, 200)
    sess = next(s for h in health['hosts'] for s in h['sessions'] if s['id'] == seat.pid)
    self.assertEqual(sess['host_config']['state'], 'invalid')
    self.assertEqual(sess['host_config']['invalid_reason'], 'bad_format')
    self.assertIsNone(sess['host_config']['snapshot'])


if __name__ == '__main__':
  unittest.main()
