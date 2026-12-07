"""Task 126 contract tests through the same HTTP routes used by the board and connector."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import tempfile

from test_server import ServerCase
from lyra_server.db import Database, SCHEMA_VERSION


class CompactionTests(ServerCase):
  def setUp(self):
    self.o = self.owner()
    self.a = self.agent(self.o, self._testMethodName.removeprefix('test_')[:29])
    self.path = f'admin/principals/{self.a.pid}/compact'
    self.report()

  def report(self, **fields):
    return self.checkin(self.a, capabilities={'compact': True}, **fields)

  def request(self):
    return self.api(self.o, 'POST', self.path, {})

  def ack(self, status, rid=None, expected=200, **fields):
    body = {**fields, 'status': status}
    if rid is not None:
      body['request_id'] = rid
    return self.api(self.a, 'POST', 'me/compact/ack', body, expected)

  def test_authority_and_offline_cancel(self):
    other = self.agent(self.o, 'cpoperator')
    path = f'consul/agents/{self.a.pid}/compact'
    self.api(other, 'POST', path, {}, 403)
    self.api(other, 'DELETE', path, expected=403)
    self.api(self.o, 'POST', 'senate/consuls', {'principal_id': other.pid})
    self.report(status={'busy': True})
    self.clock.advance(self.settings.checkin_ttl_sec + 1)
    board = self.board_agent(self.o, self.a.pid)
    self.assertFalse(board['presence']['online'])
    self.assertTrue(board['presence']['capabilities']['compact'])
    row = self.api(other, 'POST', path, {})['compact']
    self.assertEqual((row['status'], row['requested_by_principal_id']), ('queued', other.pid))
    self.api(other, 'DELETE', path, expected=422)
    self.api(other, 'DELETE', path + '?expected_request_id=cp_old', expected=409)
    self.api(other, 'DELETE', path + '?expected_request_id=' + row['request_id'])
    row = self.api(other, 'POST', path, {})['compact']
    self.api(self.o, 'DELETE', f'senate/consuls/{other.pid}')
    self.api(other, 'POST', path, {}, 403)
    self.assertEqual(self.board_agent(self.o, self.a.pid)['compact']['status'], 'cancelled')
    self.assertEqual(self.ack('applying', row['request_id'], 409)['error'], 'invalid_transition')

  def test_capability_and_threshold(self):
    for value in (49, 96, True, 65.5, '65', None, 50, 95):
      self.report(status={'auto_compact_pct': value, 'auto_compact_paused': False})
      status = self.board_agent(self.o, self.a.pid)['presence']['status']
      self.assertNotIn('auto_compact_paused', status)
      if value in (50, 95):
        self.assertEqual(status['auto_compact_pct'], value)
      else:
        self.assertNotIn('auto_compact_pct', status)
    self.report(status={'auto_compact_pct': 65, 'auto_compact_paused': True})
    self.assertTrue(self.board_agent(self.o, self.a.pid)['presence']['status']['auto_compact_paused'])
    self.checkin(self.a, capabilities={'compact': 'true'})
    self.assertNotIn('compact', self.board_agent(self.o, self.a.pid)['presence']['capabilities'])
    self.assertEqual(self.api(self.o, 'POST', self.path, {}, 422)['error'], 'unsupported_compact')
    self.ack('applying', origin='auto', expected=422)

  def test_waiting_for_input_defers_only_while_online(self):
    self.report(status={'activity': {'state': 'waiting_input'}})
    board = self.board_agent(self.o, self.a.pid)
    self.assertEqual(board['presence']['effective_status'], 'needs_input')
    row = self.request()['compact']
    self.assertEqual(row['status'], 'pending_turn_end')
    self.api(self.o, 'DELETE', self.path + '?expected_request_id=' + row['request_id'])
    self.clock.advance(self.settings.checkin_ttl_sec + 1)
    self.assertEqual(self.request()['compact']['status'], 'queued')

  def test_manual_lifecycle(self):
    self.report(status={'busy': True})
    first = self.request()
    row = first['compact']
    rid = row['request_id']
    self.assertRegex(rid, r'^cp_[a-f0-9]+$')
    self.assertFalse(first['already_requested'])
    self.assertEqual(row['status'], 'pending_turn_end')
    self.assertEqual(self.request(), {'compact': row, 'already_requested': True})
    control = self.report()['compact_control']
    self.assertEqual(control, self.api(self.a, 'GET', 'me')['compact_control'])
    self.assertEqual(control['request'], {k: row[k] for k in ('request_id','origin','status','requested_at')})
    self.assertEqual(self.ack('applying', origin='auto', expected=409)['error'], 'manual_request_active')
    applying = self.ack('applying', rid, before_pct=86)['compact']
    self.clock.advance(2)
    self.assertEqual(self.ack('applying', rid, before_pct=75)['compact'], applying)
    self.ack('pending_turn_end', rid, expected=409)
    self.api(self.o, 'DELETE', self.path + '?expected_request_id=' + rid, expected=409)
    self.ack('applied', rid, after_pct=101, expected=422)
    completion = {'status': {'context_pct': 93}, 'compact_ack': {'request_id': rid, 'status': 'applied'}}
    result = self.report(**completion)
    self.assertIsNone(result['compact_control']['request'])
    self.assertTrue(result['compact_ack']['ok'])
    self.assertIsNone(result['compact_ack']['compact']['after_pct'])
    self.assertIsNone(self.board_agent(self.o, self.a.pid)['presence']['status']['context_pct'])
    retry = self.report(**completion)
    self.assertEqual(retry['compact_ack'], result['compact_ack'])
    board = self.board_agent(self.o, self.a.pid)
    self.assertIsNone(board['compact']['after_pct'])
    self.assertIsNone(board['presence']['status']['context_pct'])
    self.ack('failed', rid, expected=409)
    for pct in (None, True, -1, '78', 86):
      self.report(status={'context_pct': pct})
      board = self.board_agent(self.o, self.a.pid)
      self.assertEqual(board['compact'], result['compact_ack']['compact'])
      self.assertIsNone(board['presence']['status']['context_pct'])
    repeated = self.report(status={'context_pct': 21}, compact_ack={'request_id': rid, 'status': 'applied'})
    self.assertIsNone(repeated['compact_ack']['compact']['after_pct'])
    self.clock.advance(1)
    measured = self.ack('applied', rid, after_pct=21)['compact']
    self.assertEqual(measured, {**result['compact_ack']['compact'], 'after_pct': 21, 'updated_at': self.clock()})
    board = self.board_agent(self.o, self.a.pid)
    self.assertEqual(board['compact'], measured)
    self.assertEqual(board['presence']['status']['context_pct'], 21)
    self.report(status={'context_pct': 30})
    self.clock.advance(2)
    self.assertEqual(self.ack('applied', rid, after_pct=13)['compact'], measured)
    self.report(**completion)
    board = self.board_agent(self.o, self.a.pid)
    self.assertEqual((board['compact']['before_pct'], board['compact']['after_pct']), (86, 21))
    self.assertEqual(board['presence']['status']['context_pct'], 30)
    self.request()
    self.assertEqual(self.ack('applied', rid, after_pct=15, expected=409)['error'], 'stale_request')
    bad = self.report(compact_ack={'request_id': rid, 'status': 'applied'})
    self.assertEqual(bad['compact_ack']['error'], 'stale_request')
    self.assertIsNotNone(bad['compact_control']['request'])

  def test_auto_and_private_error(self):
    row = self.ack('applying', origin='auto', before_pct=80)['compact']
    rid = row['request_id']
    self.assertRegex(rid, r'^ca_[a-f0-9]+$')
    self.assertIsNone(row['requested_by_principal_id'])
    self.assertEqual(self.ack('applying', origin='auto')['compact'], row)
    self.assertTrue(self.request()['already_requested'])
    other = self.agent(self.o, 'cpother')
    self.api(other, 'POST', 'me/compact/ack', {'request_id': rid, 'status': 'applied'}, 409)
    fail = self.ack('failed', rid, error='provider on private-host.example at /home/me/secrets')['compact']
    self.assertEqual(fail['error'], 'Compaction failed.')
    row = self.report(compact_ack={'origin': 'auto', 'status': 'applying', 'before_pct': 75})['compact_ack']['compact']
    self.ack('applied', row['request_id'], after_pct=0)
    self.report(status={'context_pct': 33})
    self.assertEqual(self.board_agent(self.o, self.a.pid)['compact']['after_pct'], 0)

  def test_simultaneous_request(self):
    with ThreadPoolExecutor(max_workers=4) as pool:
      results = list(pool.map(lambda _: self.request(), range(4)))
    self.assertEqual(len({r['compact']['request_id'] for r in results}), 1)
    self.assertEqual(sum(not r['already_requested'] for r in results), 1)

  def test_auto_measurement_on_checkin(self):
    rid = self.ack('applying', origin='auto', before_pct=86)['compact']['request_id']
    ack = {'request_id': rid, 'status': 'applied'}
    self.ack('applied', rid)
    measured = self.report(status={'context_pct': 86}, compact_ack={**ack, 'after_pct': 0})
    row = measured['compact_ack']['compact']
    self.assertEqual(row['after_pct'], 0)
    self.assertEqual(self.board_agent(self.o, self.a.pid)['presence']['status']['context_pct'], 0)
    self.report(status={'context_pct': 12})
    self.clock.advance(2)
    retry = self.report(status={'context_pct': 86}, compact_ack={**ack, 'after_pct': 9})
    self.assertEqual(retry['compact_ack']['compact'], row)
    self.assertEqual(self.board_agent(self.o, self.a.pid)['presence']['status']['context_pct'], 12)

  def test_revoked_target(self):
    self.request()
    self.api(self.o, 'POST', f'admin/principals/{self.a.pid}/revoke', {})
    self.assertEqual(self.board_agent(self.o, self.a.pid)['compact']['status'], 'cancelled')
    self.assertEqual(self.api(self.o, 'POST', self.path, {}, 422)['error'], 'unsupported_compact')

  def test_v20_upgrade(self):
    with tempfile.TemporaryDirectory() as folder:
      path = Path(folder) / 'upgrade.sqlite'
      db = Database(path)
      with db.tx() as c:
        c.execute('DROP TABLE agent_compact')
        c.execute("UPDATE meta SET value='20' WHERE key='schema_version'")
        c.execute("INSERT INTO meta VALUES ('fixture','preserved')")
      db.close()
      db = Database(path)
      try:
        self.assertEqual(db.one("SELECT value FROM meta WHERE key='schema_version'")[0], str(SCHEMA_VERSION))
        self.assertEqual(db.one("SELECT value FROM meta WHERE key='fixture'")[0], 'preserved')
        self.assertEqual(db.one('SELECT count(*) FROM agent_compact')[0], 0)
      finally:
        db.close()
