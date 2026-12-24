"""Task #371 Part 1: host_config_v1 capability, 21-key host_shared validation, and host_summary projection."""
import hashlib
import json
from pathlib import Path
import sys
import unittest

TESTS_DIR = Path(__file__).resolve().parent
SERVER = TESTS_DIR.parent
for _p in (SERVER, TESTS_DIR):
  if str(_p) not in sys.path:
    sys.path.insert(0, str(_p))

from lyra_server import host_config  # noqa: E402
from lyra_server.db import SCHEMA_VERSION  # noqa: E402
from lyra_server.registry import clean_capabilities  # noqa: E402
from test_server import Client, PASSWORD, ServerCase  # noqa: E402
from test_task369_host_config import _keys_named, _sample_snapshot, _short_fp  # noqa: E402


def _sample_host_shared(**overrides):
  base = {
    'permission_policy': 'read_only',
    'teammate_policy': 'full_access',
    'guest_policy': 'deny_all',
    'teammate_unrestricted': False,
    'full_access_senders': ['owner', 'agent'],
    'auto_upgrade_enabled': True,
    'restart_mode': 'service',
    'max_turn_seconds': 3600,
    'guardrail_enabled': True,
    'drain_seconds': 30,
    'compact_timeout_seconds': 300,
    'auto_compact_min_turns': 4,
    'watchdog_triage': True,
    'watchdog_triage_seconds': 300,
    'watchdog_triage_timeout_seconds': 60,
    'watchdog_silence': True,
    'watchdog_silence_alert_seconds': 900,
    'watchdog_silence_cancel_seconds': 1800,
    'coalesce_limit': 5,
    'report_local_activity': True,
    'workspaces_count': 2,
  }
  base.update(overrides)
  return base


def _sample_v1_snapshot(*, host_shared_overrides=None, **snap_kwargs):
  hs = _sample_host_shared(**(host_shared_overrides or {}))
  hfp = _short_fp(hs)
  snap, _, _ = _sample_snapshot(host_fingerprint=hfp, **snap_kwargs)
  body = {k: v for k, v in snap.items() if k not in ('fingerprint', 'host_fingerprint')}
  body['host_shared'] = hs
  fp = _short_fp(body)
  out = dict(body)
  out['fingerprint'] = fp
  out['host_fingerprint'] = hfp
  return out, fp, hfp, hs


class Task371HostSummaryTests(ServerCase):
  _n = 0
  _guests = 0

  def setUp(self):
    self.o = self.owner()
    self.manifest = self.o.call('GET', '/api/v1/admin/connectors')[1]['manifest']
    self.cur_rel = {
      'tag': self.manifest['target_tag'],
      'legatus_tree': self.manifest['legatus_tree'],
      'protocol': self.manifest['min_protocol'],
    }
    self.old_rel = {
      'tag': 'live-20261204-91-3',
      'legatus_tree': '1dc128f6727f2f5226c872307be5da8fcc1ab5b3',
      'protocol': self.manifest['min_protocol'],
    }
    self.cur_caps = {cap: True for cap in self.manifest['recommended_capabilities']}

  def _seat(self, *, host='lab-a', role=None, connector='legatus'):
    Task371HostSummaryTests._n += 1
    handle = f't371seat{Task371HostSummaryTests._n}'
    seat = self.agent(self.o, handle, provider='anthropic')
    seat._inst = f'inst-{handle}'
    if role:
      with self.app.db.tx() as c:
        c.execute('UPDATE principals SET role=? WHERE id=?', (role, seat.pid))
    st, res = seat.call('POST', '/api/v1/checkin', {
      'connector': connector, 'provider': 'anthropic', 'runtime': 'claude',
      'host': host, 'instance_id': seat._inst,
      'status': {'attached': True, 'busy': False, 'model': 'opus', 'effort': 'XHigh'},
    })
    self.assertEqual(st, 200, res)
    return seat

  def _checkin(self, seat, *, host='lab-a', release=None, caps=None, **extra):
    payload = {
      'connector': 'legatus', 'provider': 'anthropic', 'runtime': 'claude',
      'host': host, 'instance_id': seat._inst,
      'capabilities': {'images': True, **(caps or {})},
      'status': {'attached': True, 'busy': False, 'model': 'opus', 'effort': 'XHigh'},
      **extra,
    }
    if release is not None:
      payload['connector_release'] = release
    st, res = seat.call('POST', '/api/v1/checkin', payload)
    self.assertEqual(st, 200, res)
    self.assertTrue(res['ok'])
    return res

  def _guest(self):
    Task371HostSummaryTests._guests += 1
    name = f't371guest{Task371HostSummaryTests._guests}'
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

  def test_schema_unchanged_and_host_config_v1_capability(self):
    self.assertEqual(SCHEMA_VERSION, 68)
    self.assertTrue(clean_capabilities({'host_config_v1': True}).get('host_config_v1'))
    for bad in (False, 1, 'true', None, []):
      self.assertNotIn('host_config_v1', clean_capabilities({'host_config_v1': bad}))
    self.assertNotIn('host_config_v1', clean_capabilities({}))

  def test_validate_host_shared_allowlist_fingerprint_and_bounds(self):
    # Legacy 11-key snapshot still accepted cleanly.
    legacy_snap, legacy_fp, legacy_hfp = _sample_snapshot()
    clean, _, fp, hfp, _, _, err = host_config.validate_host_config(
      legacy_snap, expected_fp=legacy_fp, expected_host_fp=legacy_hfp,
    )
    self.assertIsNone(err)
    self.assertNotIn('host_shared', clean)
    self.assertEqual((fp, hfp), (legacy_fp, legacy_hfp))

    # New 12-key snapshot with all 21 keys accepted cleanly.
    v1_snap, v1_fp, v1_hfp, v1_hs = _sample_v1_snapshot()
    clean12, encoded12, fp12, hfp12, _, _, err12 = host_config.validate_host_config(
      v1_snap, expected_fp=v1_fp, expected_host_fp=v1_hfp,
    )
    self.assertIsNone(err12)
    self.assertEqual(clean12['host_shared'], v1_hs)
    self.assertEqual(len(clean12['host_shared']), 21)
    self.assertEqual((fp12, hfp12), (v1_fp, v1_hfp))
    self.assertLessEqual(len(encoded12.encode('utf-8')), host_config.MAX_SNAPSHOT_BYTES)

    # Nullable fields set to None also pass cleanly.
    v1_null, v1_null_fp, v1_null_hfp, _ = _sample_v1_snapshot(host_shared_overrides={
      'full_access_senders': ['owner'],
      'max_turn_seconds': None,
      'guardrail_enabled': None,
      'auto_compact_min_turns': None,
      'watchdog_triage': None,
      'watchdog_triage_seconds': None,
      'watchdog_triage_timeout_seconds': None,
      'watchdog_silence_alert_seconds': None,
      'watchdog_silence_cancel_seconds': None,
      'coalesce_limit': None,
      'report_local_activity': None,
      'workspaces_count': 0,
    })
    _, _, _, _, _, _, err_null = host_config.validate_host_config(
      v1_null, expected_fp=v1_null_fp, expected_host_fp=v1_null_hfp,
    )
    self.assertIsNone(err_null)

    # Mismatched host_fingerprint vs host_shared -> bad_fingerprint.
    bad_hfp_snap = json.loads(json.dumps(v1_snap))
    bad_hfp_snap['host_fingerprint'] = 'deadbeef'
    self.assertEqual(host_config.validate_host_config(bad_hfp_snap)[-1], 'bad_fingerprint')

    # Schema rejection cases (keep fail-open heartbeat semantics via check-in too).
    def with_hs(mutator):
      s = json.loads(json.dumps(v1_snap))
      mutator(s)
      if isinstance(s.get('host_shared'), dict):
        try:
          s['host_fingerprint'] = _short_fp(s['host_shared'])
        except Exception:
          pass
      return s

    schema_cases = [
      ('hs-none', lambda s: s.__setitem__('host_shared', None)),
      ('hs-extra-key', lambda s: s['host_shared'].__setitem__('secret_path', '/etc/shadow')),
      ('hs-missing-key', lambda s: s['host_shared'].pop('workspaces_count')),
      ('hs-bad-perm', lambda s: s['host_shared'].__setitem__('permission_policy', 'root')),
      ('hs-bad-guest', lambda s: s['host_shared'].__setitem__('guest_policy', 'full_access')),
      ('hs-senders-empty', lambda s: s['host_shared'].__setitem__('full_access_senders', [])),
      ('hs-senders-order', lambda s: s['host_shared'].__setitem__('full_access_senders', ['agent', 'owner'])),
      ('hs-senders-dup', lambda s: s['host_shared'].__setitem__('full_access_senders', ['owner', 'owner'])),
      ('hs-senders-guest', lambda s: s['host_shared'].__setitem__('full_access_senders', ['guest'])),
      ('hs-max-turn-low', lambda s: s['host_shared'].__setitem__('max_turn_seconds', 59)),
      ('hs-max-turn-bool', lambda s: s['host_shared'].__setitem__('max_turn_seconds', True)),
      ('hs-drain-neg', lambda s: s['host_shared'].__setitem__('drain_seconds', -1)),
      ('hs-drain-bool', lambda s: s['host_shared'].__setitem__('drain_seconds', False)),
      ('hs-compact-zero', lambda s: s['host_shared'].__setitem__('compact_timeout_seconds', 0)),
      ('hs-min-turns-neg', lambda s: s['host_shared'].__setitem__('auto_compact_min_turns', -1)),
      ('hs-triage-sec-low', lambda s: s['host_shared'].__setitem__('watchdog_triage_seconds', 59)),
      ('hs-triage-to-low', lambda s: s['host_shared'].__setitem__('watchdog_triage_timeout_seconds', 14)),
      ('hs-triage-to-high', lambda s: s['host_shared'].__setitem__('watchdog_triage_timeout_seconds', 301)),
      ('hs-silence-bool', lambda s: s['host_shared'].__setitem__('watchdog_silence', 1)),
      ('hs-alert-low', lambda s: s['host_shared'].__setitem__('watchdog_silence_alert_seconds', 59)),
      ('hs-cancel-high', lambda s: s['host_shared'].__setitem__('watchdog_silence_cancel_seconds', 86401)),
      ('hs-coalesce-zero', lambda s: s['host_shared'].__setitem__('coalesce_limit', 0)),
      ('hs-coalesce-high', lambda s: s['host_shared'].__setitem__('coalesce_limit', 11)),
      ('hs-ws-high', lambda s: s['host_shared'].__setitem__('workspaces_count', 1001)),
      ('hs-ws-bool', lambda s: s['host_shared'].__setitem__('workspaces_count', True)),
      ('hs-restart-bad', lambda s: s['host_shared'].__setitem__('restart_mode', 'reboot')),
      ('hs-upgrade-int', lambda s: s['host_shared'].__setitem__('auto_upgrade_enabled', 1)),
    ]
    for label, fn in schema_cases:
      with self.subTest(label=label):
        self.assertEqual(host_config.validate_host_config(with_hs(fn))[-1], 'bad_schema')

    # Fail-open check-in stores invalid_reason without leaking extra values.
    seat = self._seat(host='host-failopen')
    bad_payload = with_hs(lambda s: s['host_shared'].__setitem__('env_secret', 'do-not-store-token'))
    self._checkin(seat, host='host-failopen', release=self.cur_rel, caps={**self.cur_caps, 'host_config_v1': True},
                  host_config=bad_payload)
    health = self.app.connector_health()
    host_row = next(h for h in health['hosts'] if h['host'] == 'host-failopen')
    self.assertEqual(host_row['sessions'][0]['host_config']['state'], 'invalid')
    self.assertEqual(host_row['sessions'][0]['host_config']['invalid_reason'], 'bad_schema')
    self.assertNotIn('do-not-store-token', json.dumps(host_row))

  def test_host_summary_all_scenarios_and_privacy_boundaries(self):
    # 1. Host with host_shared + 100% session overrides -> shared remains authoritative & needs_attention False.
    s_v1_a = self._seat(host='host-v1')
    s_v1_b = self._seat(host='host-v1')
    hfp_v1 = None
    for seat, perm in ((s_v1_a, 'workspace_write'), (s_v1_b, 'allow_all')):
      snap, fp, hfp_v1, _ = _sample_v1_snapshot(
        permission_policy=perm,
        host_shared_overrides={'permission_policy': 'read_only', 'teammate_policy': 'full_access', 'guest_policy': 'deny_all'},
      )
      snap['policies']['permission_policy']['source'] = 'session'
      body = {k: v for k, v in snap.items() if k not in ('fingerprint', 'host_fingerprint')}
      fp = _short_fp(body)
      snap['fingerprint'] = fp
      self._checkin(seat, host='host-v1', release=self.cur_rel, caps={**self.cur_caps, 'host_config_v1': True},
                    host_config=snap, host_config_fingerprint=fp, host_config_host_fingerprint=hfp_v1)

    # 2. Legacy 11-key host with 100% permission_policy override -> shared.permission_policy is None, others derived.
    s_leg_a = self._seat(host='host-legacy')
    s_leg_b = self._seat(host='host-legacy')
    for seat, perm in ((s_leg_a, 'workspace_write'), (s_leg_b, 'full_access')):
      snap, _, hfp = _sample_snapshot(permission_policy=perm, teammate_policy='read_only', guest_policy='deny_all',
                                      guest_policy_source='host', host_fingerprint='11112222')
      snap['policies']['permission_policy']['source'] = 'session'
      snap['policies']['teammate_policy']['source'] = 'host'
      body = {k: v for k, v in snap.items() if k not in ('fingerprint', 'host_fingerprint')}
      fp = _short_fp(body)
      snap['fingerprint'] = fp
      self._checkin(seat, host='host-legacy', release=self.cur_rel, caps=self.cur_caps,
                    host_config=snap, host_config_fingerprint=fp, host_config_host_fingerprint=hfp)

    # 3. Mismatched host (two distinct online host_fingerprints) -> shared is None, config_disagreement True.
    s_mis_a = self._seat(host='host-mismatch')
    s_mis_b = self._seat(host='host-mismatch')
    snap_m1, fp_m1, hfp_m1, _ = _sample_v1_snapshot(host_shared_overrides={'permission_policy': 'read_only'})
    snap_m2, fp_m2, hfp_m2, _ = _sample_v1_snapshot(host_shared_overrides={'permission_policy': 'workspace_write'})
    self.assertNotEqual(hfp_m1, hfp_m2)
    self._checkin(s_mis_a, host='host-mismatch', release=self.cur_rel, caps={**self.cur_caps, 'host_config_v1': True},
                  host_config=snap_m1, host_config_fingerprint=fp_m1, host_config_host_fingerprint=hfp_m1)
    self._checkin(s_mis_b, host='host-mismatch', release=self.cur_rel, caps={**self.cur_caps, 'host_config_v1': True},
                  host_config=snap_m2, host_config_fingerprint=fp_m2, host_config_host_fingerprint=hfp_m2)

    # 4. Pre-reporting host (old release, not host_config_v1 capable) vs capable-awaiting-snapshot host.
    s_pre = self._seat(host='host-pre')
    self._checkin(s_pre, host='host-pre', release=self.old_rel, caps=self.cur_caps)

    s_cap = self._seat(host='host-capable-empty')
    self._checkin(s_cap, host='host-capable-empty', release=self.cur_rel, caps={**self.cur_caps, 'host_config_v1': True})

    # 5. Mixed host: stale + quarantined + invalid + offline last-known.
    s_mix_stale = self._seat(host='host-mixed')
    s_mix_inv = self._seat(host='host-mixed')
    s_mix_off = self._seat(host='host-mixed')
    snap_q, _, hfp_q, _ = _sample_v1_snapshot(changed_since_load=True)
    snap_q['guest_isolation']['guest_quarantined'] = True
    body_q = {k: v for k, v in snap_q.items() if k not in ('fingerprint', 'host_fingerprint')}
    fp_q = _short_fp(body_q)
    snap_q['fingerprint'] = fp_q
    self._checkin(s_mix_stale, host='host-mixed', release=self.cur_rel, caps={**self.cur_caps, 'host_config_v1': True},
                  host_config=snap_q, host_config_fingerprint=fp_q, host_config_host_fingerprint=hfp_q)
    self._checkin(s_mix_inv, host='host-mixed', release=self.old_rel, caps=self.cur_caps, host_config={'bad': 1})
    snap_off, fp_off, hfp_off, _ = _sample_v1_snapshot()
    self._checkin(s_mix_off, host='host-mixed', release=self.cur_rel, caps={**self.cur_caps, 'host_config_v1': True},
                  host_config=snap_off, host_config_fingerprint=fp_off, host_config_host_fingerprint=hfp_off)

    # 6. All-offline host with last-known snapshot -> shared is None, reporting_count=1, offline_count=1.
    s_all_off = self._seat(host='host-offline')
    self._checkin(s_all_off, host='host-offline', release=self.cur_rel, caps={**self.cur_caps, 'host_config_v1': True},
                  host_config=snap_off, host_config_fingerprint=fp_off, host_config_host_fingerprint=hfp_off)
    with self.app.db.tx() as c:
      c.execute('UPDATE presence SET online=0 WHERE principal_id IN (?, ?)', (s_mix_off.pid, s_all_off.pid))

    # Fetch via HTTP ADMIN_API and verify headers + summary payloads.
    st, data = self.o.call('GET', '/api/v1/admin/connectors')
    self.assertEqual(st, 200)
    self.assertEqual(self.o.last_headers.get('Cache-Control'), 'no-store')
    by_host = {h['host']: h for h in data['hosts']}

    # Verify host-v1
    hv1 = by_host['host-v1']
    hs1 = hv1['host_summary']
    self.assertTrue(all(s['host_config_capable'] is True for s in hv1['sessions']))
    self.assertEqual(hs1['agents_total'], 2)
    self.assertEqual(hs1['agents_online'], 2)
    self.assertEqual(hs1['reporting_count'], 2)
    self.assertEqual(hs1['current_count'], 2)
    self.assertEqual(hs1['override_count'], 2)
    self.assertEqual(hs1['capable_count'], 2)
    self.assertFalse(hs1['needs_attention'])
    self.assertFalse(hs1['config_disagreement'])
    self.assertEqual(hs1['host_fingerprint'], hfp_v1)
    self.assertEqual(hs1['shared']['permission_policy'], 'read_only')
    self.assertEqual(hs1['shared']['teammate_policy'], 'full_access')
    self.assertEqual(hs1['shared']['guest_policy'], 'deny_all')
    self.assertEqual(hs1['shared']['workspaces_count'], 2)

    # Verify host-legacy (100% permission override -> None; host-sourced teammate & guest preserved)
    hleg = by_host['host-legacy']
    hs_leg = hleg['host_summary']
    self.assertTrue(all(s['host_config_capable'] is False for s in hleg['sessions']))
    self.assertEqual(hs_leg['capable_count'], 0)
    self.assertEqual(hs_leg['override_count'], 2)
    self.assertEqual(hs_leg['host_fingerprint'], '11112222')
    self.assertIsNone(hs_leg['shared']['permission_policy'])
    self.assertEqual(hs_leg['shared']['teammate_policy'], 'read_only')
    self.assertEqual(hs_leg['shared']['guest_policy'], 'deny_all')
    self.assertFalse(hs_leg['shared']['auto_upgrade_enabled'])
    self.assertEqual(hs_leg['shared']['restart_mode'], 'service')
    self.assertIsNone(hs_leg['shared']['workspaces_count'])

    # Verify host-mismatch
    hmis = by_host['host-mismatch']
    hs_mis = hmis['host_summary']
    self.assertTrue(hmis['config_disagreement'])
    self.assertTrue(hs_mis['config_disagreement'])
    self.assertIsNone(hs_mis['host_fingerprint'])
    self.assertIsNone(hs_mis['shared'])
    self.assertTrue(hs_mis['needs_attention'])

    # Verify host-pre vs host-capable-empty
    hs_pre = by_host['host-pre']['host_summary']
    self.assertEqual((hs_pre['reporting_count'], hs_pre['unreported_count'], hs_pre['capable_count']), (0, 1, 0))
    self.assertIsNone(hs_pre['shared'])
    self.assertTrue(hs_pre['needs_attention'])

    hs_cap = by_host['host-capable-empty']['host_summary']
    self.assertEqual((hs_cap['reporting_count'], hs_cap['unreported_count'], hs_cap['capable_count']), (0, 1, 1))
    self.assertIsNone(hs_cap['shared'])
    self.assertTrue(hs_cap['needs_attention'])

    # Verify host-mixed
    hs_mix = by_host['host-mixed']['host_summary']
    self.assertEqual(hs_mix['agents_total'], 3)
    self.assertEqual(hs_mix['agents_online'], 2)
    self.assertEqual(hs_mix['reporting_count'], 2)
    self.assertEqual(hs_mix['stale_count'], 1)
    self.assertEqual(hs_mix['invalid_count'], 1)
    self.assertEqual(hs_mix['offline_count'], 1)
    self.assertEqual(hs_mix['quarantine_count'], 1)
    self.assertEqual(hs_mix['capable_count'], 2)
    self.assertTrue(hs_mix['needs_attention'])
    self.assertEqual(hs_mix['release_counts'], {self.cur_rel['tag']: 2, self.old_rel['tag']: 1})
    self.assertIsNotNone(hs_mix['latest_checkin_at'])
    self.assertIsNotNone(hs_mix['latest_reported_at'])

    # Verify host-offline
    hs_off = by_host['host-offline']['host_summary']
    self.assertEqual((hs_off['agents_total'], hs_off['agents_online'], hs_off['reporting_count'], hs_off['offline_count']), (1, 0, 1, 1))
    self.assertIsNone(hs_off['host_fingerprint'])
    self.assertIsNone(hs_off['shared'])
    self.assertTrue(hs_off['needs_attention'])

    # Privacy & authorization boundaries: non-Owner refused on ADMIN_API; zero leakage on /board, /teammates, presence, SSE, MCP.
    senator = self._seat(host='host-auth', role='senator')
    consul = self._seat(host='host-auth', role='consul')
    guest = self._guest()
    for client in (senator, consul, guest):
      self.assertEqual(client.call('GET', '/api/v1/admin/connectors')[0], 403)
    forbidden = {'host_config', 'host_summary', 'host_shared', 'config_disagreement'}
    for client, path in ((self.o, '/api/v1/board'), (guest, '/api/v1/board'),
                         (senator, '/api/v1/teammates'), (consul, '/api/v1/teammates')):
      st_b, payload = client.call('GET', path)
      self.assertEqual(st_b, 200)
      leaked = _keys_named(payload, forbidden)
      self.assertEqual(leaked, [], f'leaked keys on {path}: {leaked}')
      self.assertNotIn(hfp_v1, json.dumps(payload))
    pv = self.app.presence_view(s_v1_a.pid)
    self.assertEqual(_keys_named(pv, forbidden), [])
    for ev in self.app.db.all('SELECT payload FROM events'):
      self.assertNotIn('host_summary', ev['payload'])
      self.assertNotIn('host_shared', ev['payload'])
      self.assertNotIn(hfp_v1, ev['payload'])
    p_row = self.app.db.one('SELECT * FROM principals WHERE id=?', (s_v1_a.pid,))
    for tool_name in ('list_teammates', 'get_me'):
      _, _, mcp_res = self.app.mcp_handle_rpc(p_row, {
        'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call',
        'params': {'name': tool_name, 'arguments': {}},
      })
      dumped = json.dumps(mcp_res)
      self.assertNotIn('host_summary', dumped)
      self.assertNotIn('host_shared', dumped)
      self.assertNotIn(hfp_v1, dumped)


if __name__ == '__main__':
  unittest.main()
