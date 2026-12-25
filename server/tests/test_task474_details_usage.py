"""Task #474: Per-turn token & cost audit inside GET /api/v1/messages/<id>/lifecycle."""

from datetime import datetime, timezone
import sys
import unittest
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent
SERVER = TESTS_DIR.parent
for _p in (SERVER, TESTS_DIR):
  if str(_p) not in sys.path:
    sys.path.insert(0, str(_p))

from test_server import Client, PASSWORD, ServerCase  # noqa: E402


class Task474DetailsUsageTests(ServerCase):
  @classmethod
  def setUpClass(cls):
    super().setUpClass()
    now = datetime.now(timezone.utc)
    cls.clock.t = datetime(now.year, now.month, 15, 12, tzinfo=timezone.utc).timestamp()

  _n = 0

  def setUp(self):
    Task474DetailsUsageTests._n += 1
    n = Task474DetailsUsageTests._n
    self.app.settings.billing_ingest = True
    self.o = self.owner()
    self.seat_a = self.agent(self.o, f'u474a{n}', provider='anthropic')
    self.seat_b = self.agent(self.o, f'u474b{n}', provider='anthropic')
    self.consul = self.agent(self.o, f'u474c{n}', provider='openai')
    self.senator = self.agent(self.o, f'u474s{n}', provider='openai')
    self.plain = self.agent(self.o, f'u474p{n}', provider='openai')
    with self.app.db.tx() as c:
      c.execute("UPDATE principals SET role=NULL, consul_since=NULL WHERE role='consul'")
    self.api(self.o, 'POST', 'senate/consul', {'principal_id': self.consul.pid})
    self.api(self.o, 'POST', 'senate/senators', {'principal_id': self.senator.pid})
    self.checkin(self.seat_a, provider='anthropic', connector='legatus', capabilities={'usage_ledger': True})
    self.checkin(self.seat_b, provider='anthropic', connector='legatus', capabilities={'usage_ledger': True})

  def _post_usage(self, seat, rows):
    return self.api(seat, 'POST', 'usage/turns', {'rows': rows}, expected=200)

  def _guest(self, project_ids=()):
    name = f'g474_{Task474DetailsUsageTests._n}_{id(project_ids) % 10000}'
    for k in ('guest-code-ip:127.0.0.1', 'guest-ip:127.0.0.1'):
      self.app.throttle.clear(k)
    body = {'label': name}
    if project_ids:
      body['project_ids'] = list(project_ids)
    code = self.api(self.o, 'POST', 'admin/guests/invites', body)['code']
    g = Client(self.base)
    self.api(g, 'POST', 'auth/guest/signup', {'code': code, 'username': name, 'password': PASSWORD})
    return g

  def test_single_agent_multi_line_aggregation_and_reply_reverse_lookup(self):
    prompt = self.api(self.o, 'POST', 'messages', {'to': self.seat_a.pid, 'body': 'Summarize this report'})['message']
    t = self.clock()
    self._post_usage(self.seat_a, [
      {'turn_id': 'turn-1', 'line_no': 0, 'message_id': prompt['id'], 'model': 'claude-opus-5-5',
       'input_tokens': 10_000, 'cache_read_tokens': 40_000, 'cache_write_tokens': 5_000,
       'output_tokens': 1_200, 'thinking_tokens': 800, 'finished_at': t - 30, 'outcome': 'ok'},
      {'turn_id': 'turn-1', 'line_no': 1, 'message_id': prompt['id'], 'model': 'claude-opus-5-5',
       'input_tokens': 2_000, 'cache_read_tokens': 10_000, 'cache_write_tokens': 0,
       'output_tokens': 1_800, 'thinking_tokens': 200, 'finished_at': t - 10, 'outcome': 'ok'},
    ])
    reply = self.api(self.seat_a, 'POST', f"messages/{prompt['id']}/reply", {'body': 'Here is the summary.'})['message']
    owner_reply = self.api(self.o, 'POST', f"messages/{prompt['id']}/reply", {'body': 'Thanks!'})['message']
    unlinked_agent = self.api(self.seat_a, 'POST', f"conversations/{prompt['conversation_id']}/messages",
                              {'body': 'Standalone note without reply_to'})['message']

    lc_prompt = self.api(self.o, 'GET', f"messages/{prompt['id']}/lifecycle")
    self.assertEqual(len(lc_prompt['usage']), 1)
    u = lc_prompt['usage'][0]
    self.assertEqual(u['principal_id'], self.seat_a.pid)
    self.assertEqual(u['display_name'], self.seat_a.handle.capitalize())
    self.assertEqual(u['provider'], 'anthropic')
    self.assertEqual(u['model'], 'claude-opus-5-5')
    self.assertEqual(u['input_tokens'], 12_000)
    self.assertEqual(u['cache_read_tokens'], 50_000)
    self.assertEqual(u['cache_write_tokens'], 5_000)
    self.assertEqual(u['output_tokens'], 3_000)
    self.assertEqual(u['thinking_tokens'], 1_000)
    self.assertEqual(u['total_tokens'], 71_000)
    self.assertEqual(u['tokens_text'], '71K')
    self.assertEqual(u['cached_pct'], round(100 * 50_000 / 67_000))
    self.assertIn('in 12K / cache 50K (75%) / write 5K / out 3K / think 1K', u['breakdown_text'])
    self.assertEqual(u['cost_source'], 'catalog')
    self.assertTrue(u['cost_text'] and u['cost_text'].startswith('US$'))
    self.assertEqual(u['outcome'], 'ok')
    self.assertEqual(u['turn_id'], 'turn-1')
    self.assertNotIn('pool_share_est', u)

    # Reverse-lookup on the agent's reply resolves the exact same turn entry.
    lc_reply = self.api(self.o, 'GET', f"messages/{reply['id']}/lifecycle")
    self.assertEqual(lc_reply['usage'], lc_prompt['usage'])

    # An owner reply or an unlinked agent message must NOT borrow prompt usage.
    self.assertEqual(self.api(self.o, 'GET', f"messages/{owner_reply['id']}/lifecycle")['usage'], [])
    self.assertEqual(self.api(self.o, 'GET', f"messages/{unlinked_agent['id']}/lifecycle")['usage'], [])

  def test_group_chat_multi_agent_and_reply_scoping(self):
    proj = self.api(self.o, 'POST', 'projects', {
      'name': f'Audit Group {self._n}',
      'member_ids': [self.seat_a.pid, self.seat_b.pid, self.consul.pid, self.senator.pid, self.plain.pid],
    })['project']
    conv_id = proj['conversation_id']
    ask = self.api(self.o, 'POST', f'conversations/{conv_id}/messages', {
      'body': f'@{self.seat_a.handle} @{self.seat_b.handle} please review this change',
    })['message']
    t = self.clock()
    self._post_usage(self.seat_a, [{
      'turn_id': 'grp-a', 'line_no': 0, 'message_id': ask['id'], 'model': 'claude-opus-5-5',
      'input_tokens': 4_000, 'output_tokens': 500, 'finished_at': t - 40, 'outcome': 'ok',
    }])
    self._post_usage(self.seat_b, [{
      'turn_id': 'grp-b', 'line_no': 0, 'message_id': ask['id'], 'model': 'claude-sonnet-4-6',
      'input_tokens': 2_000, 'cache_read_tokens': 8_000, 'output_tokens': 600,
      'finished_at': t - 20, 'outcome': 'ok',
    }])
    rep_a = self.api(self.seat_a, 'POST', f"messages/{ask['id']}/reply", {'body': 'Looks solid from A.'})['message']
    rep_b = self.api(self.seat_b, 'POST', f"messages/{ask['id']}/reply", {'body': 'Looks solid from B.'})['message']

    lc_ask = self.api(self.o, 'GET', f"messages/{ask['id']}/lifecycle")
    self.assertEqual([e['principal_id'] for e in lc_ask['usage']], [self.seat_a.pid, self.seat_b.pid])
    self.assertEqual([e['turn_id'] for e in lc_ask['usage']], ['grp-a', 'grp-b'])

    # Each agent's reply resolves ONLY that agent's own turn.
    lc_a = self.api(self.o, 'GET', f"messages/{rep_a['id']}/lifecycle")
    self.assertEqual([e['turn_id'] for e in lc_a['usage']], ['grp-a'])
    lc_b = self.api(self.o, 'GET', f"messages/{rep_b['id']}/lifecycle")
    self.assertEqual([e['turn_id'] for e in lc_b['usage']], ['grp-b'])

    # Role isolation: Owner + sitting Consul see usage; Senator, plain agent, acting seat, and Guest NEVER do.
    consul_c = Client(self.base, origin=None)
    consul_c.token = self.consul.token
    senator_c = Client(self.base, origin=None)
    senator_c.token = self.senator.token
    plain_c = Client(self.base, origin=None)
    plain_c.token = self.plain.token
    seat_a_c = Client(self.base, origin=None)
    seat_a_c.token = self.seat_a.token
    guest_c = self._guest(project_ids=[proj['id']])

    consul_lc = self.api(consul_c, 'GET', f"messages/{ask['id']}/lifecycle")
    self.assertEqual(consul_lc['usage'], lc_ask['usage'])

    for client in (senator_c, plain_c, seat_a_c):
      st, body = client.call('GET', f"/api/v1/messages/{ask['id']}/lifecycle")
      self.assertEqual(st, 200)
      self.assertNotIn('usage', body)
      st2, body2 = client.call('GET', f"/api/v1/messages/{rep_a['id']}/lifecycle")
      self.assertEqual(st2, 200)
      self.assertNotIn('usage', body2)

    st_g, body_g = guest_c.call('GET', f"/api/v1/messages/{ask['id']}/lifecycle")
    self.assertEqual(st_g, 403)
    self.assertNotIn('usage', body_g)

    # Defense-in-depth: even calling message_lifecycle directly with a Guest principal strictly omits 'usage'.
    guest_row = self.app.db.one("SELECT * FROM principals WHERE kind='guest' ORDER BY id DESC LIMIT 1")
    direct_guest = self.app.message_lifecycle(guest_row, ask['id'], include_all=False, is_admin=False)
    self.assertNotIn('usage', direct_guest)

  def test_partial_pricing_multi_model_and_missing_usage_fallback(self):
    m_partial = self.api(self.o, 'POST', 'messages', {'to': self.seat_a.pid, 'body': 'Mixed model turn'})['message']
    m_missing = self.api(self.o, 'POST', 'messages', {'to': self.seat_a.pid, 'body': 'Failed turn'})['message']
    m_empty = self.api(self.o, 'POST', 'messages', {'to': self.seat_a.pid, 'body': 'No usage yet'})['message']
    t = self.clock()
    self._post_usage(self.seat_a, [
      {'turn_id': 'mix-1', 'line_no': 0, 'message_id': m_partial['id'], 'model': 'claude-opus-5-5',
       'input_tokens': 5_000, 'output_tokens': 500, 'finished_at': t - 50, 'outcome': 'ok'},
      {'turn_id': 'mix-1', 'line_no': 1, 'message_id': m_partial['id'], 'model': 'claude-mystery-99',
       'input_tokens': 1_000, 'output_tokens': 200, 'finished_at': t - 45, 'outcome': 'ok'},
      {'turn_id': 'miss-1', 'line_no': 0, 'message_id': m_missing['id'], 'model': 'claude-opus-5-5',
       'usage_missing': True, 'finished_at': t - 30, 'outcome': 'error'},
    ])
    u_mix = self.api(self.o, 'GET', f"messages/{m_partial['id']}/lifecycle")['usage'][0]
    self.assertEqual(u_mix['model'], 'claude-opus-5-5 + claude-mystery-99')
    self.assertEqual(u_mix['total_tokens'], 6_700)
    self.assertEqual(u_mix['cost_source'], 'partial')
    self.assertTrue(u_mix['cost_text'] and u_mix['cost_text'].startswith('US$'))

    u_miss = self.api(self.o, 'GET', f"messages/{m_missing['id']}/lifecycle")['usage'][0]
    self.assertIsNone(u_miss['total_tokens'])
    self.assertIsNone(u_miss['tokens_text'])
    self.assertEqual(u_miss['breakdown_text'], '')
    self.assertIsNone(u_miss['cost_text'])
    self.assertEqual(u_miss['cost_source'], 'unpriced')
    self.assertEqual(u_miss['outcome'], 'error')
    self.assertNotIn('pool_share_est', u_miss)

    self.assertEqual(self.api(self.o, 'GET', f"messages/{m_empty['id']}/lifecycle")['usage'], [])

  def test_subscription_pool_5h_share_estimate_and_omission_guards(self):
    t = self.clock()
    with self.app.db.tx() as c:
      pool_id = c.execute(
        'INSERT INTO pools(provider, label, created_at) VALUES (?, ?, ?)',
        ('anthropic', f'Claude Sub {self._n}', t),
      ).lastrowid
      c.execute('UPDATE principals SET pool_id=? WHERE id IN (?, ?)', (pool_id, self.seat_a.pid, self.seat_b.pid))
    self.api(self.o, 'PATCH', f'admin/pools/{pool_id}', {'reporter_principal_id': self.seat_a.pid})

    # Active 5h window: [resets - 18000, resets], used_pct = 40%.
    resets_at = int(t + 7200)
    self.checkin(self.seat_a, provider='anthropic', connector='legatus', capabilities={'usage_ledger': True},
                 usage={'metrics': [{'name': '5-hour window', 'used_pct': 40, 'resets_at': str(resets_at)}]})

    m_old = self.api(self.o, 'POST', 'messages', {'to': self.seat_a.pid, 'body': 'Before window'})['message']
    m_a = self.api(self.o, 'POST', 'messages', {'to': self.seat_a.pid, 'body': 'Inside window A'})['message']
    m_b = self.api(self.o, 'POST', 'messages', {'to': self.seat_b.pid, 'body': 'Inside window B'})['message']

    self._post_usage(self.seat_a, [
      {'turn_id': 'old-win', 'line_no': 0, 'message_id': m_old['id'], 'model': 'claude-opus-5-5',
       'input_tokens': 50_000, 'output_tokens': 10_000, 'finished_at': resets_at - 20_000, 'outcome': 'ok'},
      {'turn_id': 'cur-a', 'line_no': 0, 'message_id': m_a['id'], 'model': 'claude-opus-5-5',
       'input_tokens': 25_000, 'output_tokens': 5_000, 'finished_at': t - 60, 'outcome': 'ok'},
    ])
    self._post_usage(self.seat_b, [
      {'turn_id': 'cur-b', 'line_no': 0, 'message_id': m_b['id'], 'model': 'claude-opus-5-5',
       'input_tokens': 8_000, 'output_tokens': 2_000, 'finished_at': t - 30, 'outcome': 'ok'},
    ])

    # Window total = 30k + 10k = 40k (old-win excluded). Shares: 40% * 30/40 = 30.0%, 40% * 10/40 = 10.0%.
    ua = self.api(self.o, 'GET', f"messages/{m_a['id']}/lifecycle")['usage'][0]
    ub = self.api(self.o, 'GET', f"messages/{m_b['id']}/lifecycle")['usage'][0]
    u_old = self.api(self.o, 'GET', f"messages/{m_old['id']}/lifecycle")['usage'][0]
    self.assertEqual(ua['pool_share_est'], 30.0)
    self.assertEqual(ub['pool_share_est'], 10.0)
    self.assertNotIn('pool_share_est', u_old)

    # Stale pool snapshot (> 600s old) must omit pool_share_est.
    with self.app.db.tx() as c:
      c.execute('UPDATE pools SET reported_at=? WHERE id=?', (t - 700, pool_id))
    ua_stale = self.api(self.o, 'GET', f"messages/{m_a['id']}/lifecycle")['usage'][0]
    self.assertNotIn('pool_share_est', ua_stale)

    # Multiple model-grouped 5h metrics without an ungrouped overall metric must omit pool_share_est.
    self.checkin(self.seat_a, provider='anthropic', connector='legatus', capabilities={'usage_ledger': True},
                 usage={'metrics': [
                   {'name': '5-hour window', 'group': 'Model A', 'used_pct': 30, 'resets_at': str(resets_at)},
                   {'name': '5-hour window', 'group': 'Model B', 'used_pct': 10, 'resets_at': str(resets_at)},
                 ]})
    ua_ambig = self.api(self.o, 'GET', f"messages/{m_a['id']}/lifecycle")['usage'][0]
    self.assertNotIn('pool_share_est', ua_ambig)

    # API pool turns must never emit pool_share_est.
    api_seat = self.agent(self.o, f'u474api{self._n}', provider='anthropic')
    self.checkin(api_seat, provider='anthropic', connector='legatus', billing_mode='api',
                 api_account={'provider': 'anthropic', 'key': f'{self._n:032x}'},
                 capabilities={'usage_ledger': True})
    m_api = self.api(self.o, 'POST', 'messages', {'to': api_seat.pid, 'body': 'API turn'})['message']
    self._post_usage(api_seat, [{
      'turn_id': 'api-1', 'line_no': 0, 'message_id': m_api['id'], 'model': 'claude-opus-5-5',
      'input_tokens': 5_000, 'output_tokens': 1_000, 'finished_at': t - 15, 'outcome': 'ok',
    }])
    u_api = self.api(self.o, 'GET', f"messages/{m_api['id']}/lifecycle")['usage'][0]
    self.assertNotIn('pool_share_est', u_api)


if __name__ == '__main__':
  unittest.main()
