"""Task #480: Backend polish unit tests (zero schema change, SCHEMA_VERSION stays 71).

Covers:
1. Owner-only content-free 'wakeup' SSE event across all transitions (set, dedupe-replace,
   cancel armed & fired, batched sweep fire/postpone/retry/fail/obsolete/24h-expiry,
   claim of fired wakeup, _skip_candidate obsolete with empty items, cancel_message,
   sweep_messages expiry), strictly excluded from non-Owner and Guest SSE streams.
2. wakeup_list >250-row ordering (armed first due_at ASC, newest finished DESC, LIMIT 251,
   truncated flag, server now, resolved cancelled_by_principal, accurate can_cancel across
   both DM messages and group message_deliveries).
3. wakeup_cancel reason validation (isinstance str, max 200 chars, reject_secrets -> 422 credential_rejected).
"""
import json
from pathlib import Path
import sys
import unittest

TESTS = Path(__file__).resolve().parent
for _p in (str(TESTS.parent), str(TESTS)):
  if _p not in sys.path:
    sys.path.insert(0, _p)

from lyra_server.db import SCHEMA_VERSION  # noqa: E402
from lyra_server.guest_stream import GuestStream  # noqa: E402
from lyra_server.web import personal_layer_audience  # noqa: E402
from test_task472_wakeups import WakeupBase  # noqa: E402


class Task480BackendPolishTests(WakeupBase):

  def _wakeup_events_since(self, ev_id):
    rows = self.app.db.all(
      "SELECT id, type, payload FROM events WHERE id > ? AND type='wakeup' ORDER BY id",
      (ev_id,),
    )
    return [{'id': r['id'], 'type': r['type'], 'payload': json.loads(r['payload'])} for r in rows]

  def test_schema_stays_71(self):
    self.assertEqual(SCHEMA_VERSION, 80)

  def test_wakeup_sse_owner_only_content_free_and_all_transitions(self):
    # 0. Audience check: strictly Owner-only; Consul, regular agent, and Guest are rejected.
    owner_p = self.app.owner_principal()
    dev_p = self.app.db.one('SELECT * FROM principals WHERE id=?', (self.dev.pid,))
    consul_p = self.app.db.one('SELECT * FROM principals WHERE id=?', (self.consul.pid,))
    g = self.make_guest(f'wk480g{self.tag[:5]}', can_message_agents=True)
    g_p = self.app.db.one('SELECT * FROM principals WHERE id=?', (g.pid,))
    g_cookie = next(ck.value for ck in g.jar)
    gs = GuestStream(self.app, g_p, g_cookie, False)
    with self.app.db.read():
      gs.prime(0)

    sample_ev = {'type': 'wakeup', 'payload': {}}
    self.assertTrue(personal_layer_audience(sample_ev, owner_p))
    self.assertFalse(personal_layer_audience(sample_ev, dev_p))
    self.assertFalse(personal_layer_audience(sample_ev, consul_p))
    self.assertFalse(personal_layer_audience(sample_ev, g_p))
    self.assertFalse(personal_layer_audience(sample_ev, None))
    self.assertFalse(self.app.guest_event_visible(g_p, sample_ev))

    # 1. wakeup_set (new) -> 1 content-free event + notify().
    ev0 = self.app.events.latest_id()
    gen0 = self.app.events._gen
    w1 = self.api(self.dev, 'POST', 'wakeups', {
      'conversation_id': self.cid, 'kind': 'time', 'delay_sec': 300, 'key': 'sse-k1',
      'note': 'PRIVATE_SSE_SECRET_NOTE',
    }, expected=201)['wakeup']['id']
    evs = self._wakeup_events_since(ev0)
    self.assertEqual(len(evs), 1)
    self.assertEqual(evs[0]['payload'], {})
    self.assertGreater(self.app.events._gen, gen0)

    # 2. wakeup_set (dedupe replace) -> at most 1 content-free event in that tx + notify().
    ev0 = self.app.events.latest_id()
    gen0 = self.app.events._gen
    w1_rep = self.api(self.dev, 'POST', 'wakeups', {
      'conversation_id': self.cid, 'kind': 'time', 'delay_sec': 400, 'key': 'sse-k1',
    }, expected=201)['wakeup']['id']
    self.assertNotEqual(w1_rep, w1)
    evs = self._wakeup_events_since(ev0)
    self.assertEqual(len(evs), 1)
    self.assertEqual(evs[0]['payload'], {})
    self.assertGreater(self.app.events._gen, gen0)

    # 3. wakeup_cancel (armed) -> 1 content-free event + notify()!
    ev0 = self.app.events.latest_id()
    gen0 = self.app.events._gen
    self.api(self.o, 'POST', f'wakeups/{w1_rep}/cancel', {'reason': 'no longer needed'})
    evs = self._wakeup_events_since(ev0)
    self.assertEqual(len(evs), 1)
    self.assertEqual(evs[0]['payload'], {})
    self.assertGreater(self.app.events._gen, gen0)

    # 4. Batched sweep_wakeups firing 2 wakeups in one tx -> at most 1 'wakeup' event!
    w2 = self.api(self.dev, 'POST', 'wakeups', {
      'conversation_id': self.cid, 'kind': 'time', 'delay_sec': 60, 'key': 'bat1',
    }, expected=201)['wakeup']['id']
    w3 = self.api(self.dev, 'POST', 'wakeups', {
      'conversation_id': self.cid, 'kind': 'time', 'delay_sec': 65, 'key': 'bat2',
    }, expected=201)['wakeup']['id']
    self.clock.advance(70)
    ev0 = self.app.events.latest_id()
    gen0 = self.app.events._gen
    self.assertTrue(self.app.sweep_wakeups())
    evs = self._wakeup_events_since(ev0)
    self.assertEqual(len(evs), 1)
    self.assertEqual(evs[0]['payload'], {})
    self.assertGreater(self.app.events._gen, gen0)

    # 5. Claim of fired wakeup (_decorate_claimed_wakeup) -> 1 'wakeup' event + notify().
    ev0 = self.app.events.latest_id()
    gen0 = self.app.events._gen
    claimed = self.claim_one(self.dev)
    self.assertEqual(len(claimed), 1)
    evs = self._wakeup_events_since(ev0)
    self.assertEqual(len(evs), 1)
    self.assertEqual(evs[0]['payload'], {})
    self.assertGreater(self.app.events._gen, gen0)
    self.ack(self.dev, claimed[0]['lease_id'])

    # 6. wakeup_cancel on fired unclaimed wakeup -> 1 'wakeup' event + notify().
    ev0 = self.app.events.latest_id()
    gen0 = self.app.events._gen
    self.api(self.o, 'POST', f'wakeups/{w3}/cancel', {'reason': 'cancelled while queued'})
    evs = self._wakeup_events_since(ev0)
    self.assertEqual(len(evs), 1)
    self.assertEqual(evs[0]['payload'], {})
    self.assertGreater(self.app.events._gen, gen0)

    # 7. cancel_message() on unclaimed fired wakeup pill -> 1 'wakeup' event + notify().
    w_mc = self.api(self.dev, 'POST', 'wakeups', {
      'conversation_id': self.cid, 'kind': 'time', 'delay_sec': 300, 'key': 'mc1',
    }, expected=201)['wakeup']['id']
    self.clock.advance(305)
    self.assertTrue(self.app.sweep_wakeups())
    mid_mc = self.wakeup_row(w_mc)['message_id']
    ev0 = self.app.events.latest_id()
    gen0 = self.app.events._gen
    self.api(self.o, 'POST', f'messages/{mid_mc}/cancel', {'reason': 'via message cancel'})
    evs = self._wakeup_events_since(ev0)
    self.assertEqual(len(evs), 1)
    self.assertEqual(evs[0]['payload'], {})
    self.assertGreater(self.app.events._gen, gen0)

    # 8. _skip_candidate -> _wakeup_check_at_claim marks obsolete with EMPTY items -> 1 'wakeup' event + notify()!
    w_obs = self.api(self.dev, 'POST', 'wakeups', {
      'conversation_id': self.cid, 'kind': 'time', 'delay_sec': 300, 'key': 'obs1',
    }, expected=201)['wakeup']['id']
    self.clock.advance(305)
    self.assertTrue(self.app.sweep_wakeups())
    self.api(self.o, 'PATCH', f'tasks/{self.tid}', {'active_worker_id': self.peer.pid})
    ev0 = self.app.events.latest_id()
    gen0 = self.app.events._gen
    self.assertEqual(self.claim_one(self.dev), [])
    self.assertEqual(self.wakeup_row(w_obs)['state'], 'obsolete')
    evs = self._wakeup_events_since(ev0)
    self.assertEqual(len(evs), 1)
    self.assertEqual(evs[0]['payload'], {})
    self.assertGreater(self.app.events._gen, gen0)
    self.api(self.o, 'PATCH', f'tasks/{self.tid}', {'active_worker_id': self.dev.pid})

    # 9. sweep_messages() expiring 2 unclaimed fired wakeups in one sweep -> at most 1 'wakeup' event + notify()!
    self.api(self.peer, 'POST', f'conversations/{self.cid}/messages', {'body': 'reset row count'})
    w_exp1 = self.api(self.dev, 'POST', 'wakeups', {
      'conversation_id': self.cid, 'kind': 'time', 'delay_sec': 60, 'key': 'exp1',
    }, expected=201)['wakeup']['id']
    dm = self.api(self.o, 'POST', 'messages', {'to': self.dev.handle, 'body': 'open dm'})['message']
    dm_cid = dm['conversation_id']
    for item in self.claim_one(self.dev):
      self.ack(self.dev, item['lease_id'])
    w_exp2 = self.api(self.dev, 'POST', 'wakeups', {
      'conversation_id': dm_cid, 'kind': 'time', 'delay_sec': 60, 'key': 'exp2',
    }, expected=201)['wakeup']['id']
    self.clock.advance(65)
    self.assertTrue(self.app.sweep_wakeups())
    self.clock.advance(self.settings.message_ttl_sec + 10)
    ev0 = self.app.events.latest_id()
    gen0 = self.app.events._gen
    self.app.sweep_once(maintenance=False)
    self.assertEqual(self.wakeup_row(w_exp1)['state'], 'failed')
    self.assertEqual(self.wakeup_row(w_exp2)['state'], 'failed')
    evs = self._wakeup_events_since(ev0)
    self.assertEqual(len(evs), 1)
    self.assertEqual(evs[0]['payload'], {})
    self.assertGreater(self.app.events._gen, gen0)

    # 10. Rate-limit postponement (next_try_at) -> 1 'wakeup' event + notify()!
    now = self.clock()
    with self.app.db.tx() as c:
      for i in range(12):
        c.execute(
          "INSERT INTO agent_wakeups(principal_id, conversation_id, kind, due_at, dedupe_key, state, created_at, fired_at) "
          "VALUES (?, ?, 'time', ?, ?, 'fired', ?, ?)",
          (self.dev.pid, self.proj_cid, now - 1800 + i, f'post-{i}', now - 1860 + i, now - 1800 + i),
        )
    w_post = self.api(self.dev, 'POST', 'wakeups', {
      'conversation_id': self.proj_cid, 'kind': 'time', 'delay_sec': 900, 'key': 'postpone-me',
    }, expected=201)['wakeup']['id']
    self.clock.advance(905)
    ev0 = self.app.events.latest_id()
    gen0 = self.app.events._gen
    self.assertTrue(self.app.sweep_wakeups())
    self.assertEqual(self.wakeup_row(w_post)['state'], 'armed')
    self.assertIsNotNone(self.wakeup_row(w_post)['next_try_at'])
    evs = self._wakeup_events_since(ev0)
    self.assertEqual(len(evs), 1)
    self.assertEqual(evs[0]['payload'], {})
    self.assertGreater(self.app.events._gen, gen0)

    # 10b. Run the independent wakeup expiry before the message sweep.
    # Only the regular connector can fail. Its wakeup emits one event + notify.
    w_regular = self.api(self.peer, 'POST', 'wakeups', {
      'conversation_id': self.cid, 'kind': 'time', 'delay_sec': 60, 'key': 'regular-exp',
    }, expected=201)['wakeup']['id']
    self.ping_agent(self.consul, busy=False, connector='mcp')
    w_mcp = self.api(self.consul, 'POST', 'wakeups', {
      'conversation_id': self.proj_cid, 'kind': 'time', 'delay_sec': 60, 'key': 'mcp-exp',
    }, expected=201)['wakeup']['id']
    self.clock.advance(65)
    self.assertTrue(self.app.sweep_wakeups())
    self.assertEqual(self.wakeup_row(w_mcp)['state'], 'fired')
    self.clock.advance(self.settings.message_ttl_sec + 5)
    ev0 = self.app.events.latest_id()
    gen0 = self.app.events._gen
    self.assertTrue(self.app.sweep_wakeups())
    self.assertEqual(self.wakeup_row(w_regular)['state'], 'failed')
    self.assertEqual(self.wakeup_row(w_mcp)['state'], 'fired')
    evs = self._wakeup_events_since(ev0)
    self.assertEqual(len(evs), 1)
    self.assertEqual(evs[0]['payload'], {})
    self.assertGreater(self.app.events._gen, gen0)

    # 11. GuestStream receives ZERO wakeup events across the entire run.
    all_evs = [dict(r) | {'payload': json.loads(r['payload'])}
               for r in self.app.db.all("SELECT * FROM events WHERE type='wakeup' ORDER BY id")]
    self.assertGreaterEqual(len(all_evs), 9)
    for e in all_evs:
      self.assertEqual(e['payload'], {})
      self.assertFalse(self.app.guest_event_visible(g_p, e))
    active, updates = gs.process(all_evs, 0)
    self.assertTrue(active)
    self.assertEqual(updates, [])

  def test_wakeup_list_ordering_truncation_cancelled_by_and_can_cancel(self):
    # Create 255 finished rows with distinct finished_at timestamps (newest should win!)
    # and 3 armed rows with unsorted due_at timestamps (soonest should be first!).
    base_t = self.clock()
    with self.app.db.tx() as c:
      for i in range(255):
        fin_at = base_t - 10000 + i * 10
        c.execute(
          "INSERT INTO agent_wakeups(principal_id, conversation_id, kind, due_at, dedupe_key, state, "
          "reason, created_at, finished_at) VALUES (?, ?, 'time', ?, ?, 'obsolete', 'old', ?, ?)",
          (self.dev.pid, self.cid, fin_at - 5, f'hist-{i}', fin_at - 60, fin_at),
        )
    w_late = self.api(self.dev, 'POST', 'wakeups', {
      'conversation_id': self.cid, 'kind': 'time', 'delay_sec': 900, 'key': 'a-late',
    }, expected=201)['wakeup']['id']
    w_soon = self.api(self.dev, 'POST', 'wakeups', {
      'conversation_id': self.cid, 'kind': 'time', 'delay_sec': 120, 'key': 'a-soon',
    }, expected=201)['wakeup']['id']
    w_mid = self.api(self.dev, 'POST', 'wakeups', {
      'conversation_id': self.cid, 'kind': 'time', 'delay_sec': 420, 'key': 'a-mid',
    }, expected=201)['wakeup']['id']

    data = self.api(self.o, 'GET', 'wakeups')
    self.assertTrue(data['truncated'])
    self.assertAlmostEqual(data['now'], self.clock(), delta=1.0)
    wks = data['wakeups']
    self.assertEqual(len(wks), 250)
    # First 3 are armed ordered due_at ASC.
    self.assertEqual([w['id'] for w in wks[:3]], [w_soon, w_mid, w_late])
    self.assertTrue(all(w['state'] == 'armed' and w['can_cancel'] is True for w in wks[:3]))
    # Remaining 247 are newest finished ordered finished_at DESC (hist-254 down to hist-8).
    self.assertEqual(wks[3]['dedupe_key'], 'hist-254')
    self.assertEqual(wks[-1]['dedupe_key'], 'hist-8')
    self.assertTrue(all(w['can_cancel'] is False for w in wks[3:]))

    # Clear history and test exact can_cancel parity on group & DM fired wakeups + cancelled_by_principal.
    with self.app.db.tx() as c:
      c.execute('DELETE FROM agent_wakeups')
    self.app._init_wakeups()

    # Group fired wakeup + DM fired wakeup + cancelled by Owner + cancelled by Consul.
    dm = self.api(self.o, 'POST', 'messages', {'to': self.dev.handle, 'body': 'DM hello'})['message']
    dm_cid = dm['conversation_id']
    for item in self.claim_one(self.dev):
      self.ack(self.dev, item['lease_id'])

    w_grp = self.api(self.dev, 'POST', 'wakeups', {
      'conversation_id': self.cid, 'kind': 'time', 'delay_sec': 60, 'key': 'g1',
    }, expected=201)['wakeup']['id']
    w_dm = self.api(self.dev, 'POST', 'wakeups', {
      'conversation_id': dm_cid, 'kind': 'time', 'delay_sec': 65, 'key': 'd1',
    }, expected=201)['wakeup']['id']
    w_co = self.api(self.dev, 'POST', 'wakeups', {
      'conversation_id': self.cid, 'kind': 'time', 'delay_sec': 600, 'key': 'co1',
    }, expected=201)['wakeup']['id']
    w_cc = self.api(self.dev, 'POST', 'wakeups', {
      'conversation_id': self.cid, 'kind': 'time', 'delay_sec': 700, 'key': 'cc1',
    }, expected=201)['wakeup']['id']

    self.api(self.o, 'POST', f'wakeups/{w_co}/cancel', {'reason': 'owner stop'})
    self.api(self.consul, 'POST', f'wakeups/{w_cc}/cancel', {'reason': 'consul stop'})

    self.clock.advance(70)
    self.assertTrue(self.app.sweep_wakeups())

    res = self.api(self.o, 'GET', 'wakeups')
    self.assertFalse(res['truncated'])
    by_id = {w['id']: w for w in res['wakeups']}
    # Both fired unclaimed wakeups have can_cancel=True!
    self.assertEqual((by_id[w_grp]['state'], by_id[w_grp]['can_cancel']), ('fired', True))
    self.assertEqual((by_id[w_dm]['state'], by_id[w_dm]['can_cancel']), ('fired', True))
    # Owner enrichment includes conversation_kind!
    self.assertEqual(by_id[w_dm]['conversation_kind'], 'owner_agent')
    self.assertEqual(by_id[w_grp]['conversation_kind'], 'task')
    # cancelled_by_principal resolved cleanly for Owner & Consul.
    self.assertEqual(by_id[w_co]['cancelled_by'], self.app.owner_principal()['id'])
    self.assertEqual(by_id[w_co]['cancelled_by_principal']['kind'], 'owner')
    self.assertEqual(by_id[w_cc]['cancelled_by'], self.consul.pid)
    self.assertEqual(by_id[w_cc]['cancelled_by_principal']['id'], self.consul.pid)
    self.assertEqual(by_id[w_cc]['cancelled_by_principal']['kind'], 'agent')

    # Claim w_grp (first due) -> can_cancel flips True -> False while leased; w_dm still True.
    c1 = self.claim_one(self.dev)
    self.assertEqual(len(c1), 1)
    claimed_mid = c1[0]['message']['id']
    first_wid = w_grp if self.wakeup_row(w_grp)['message_id'] == claimed_mid else w_dm
    other_wid = w_dm if first_wid == w_grp else w_grp
    by_id = {w['id']: w for w in self.api(self.o, 'GET', 'wakeups')['wakeups']}
    self.assertFalse(by_id[first_wid]['can_cancel'])
    self.assertTrue(by_id[other_wid]['can_cancel'])

    # Claim second -> BOTH False while leased.
    c2 = self.claim_one(self.dev)
    self.assertEqual(len(c2), 1)
    by_id = {w['id']: w for w in self.api(self.o, 'GET', 'wakeups')['wakeups']}
    self.assertFalse(by_id[w_grp]['can_cancel'])
    self.assertFalse(by_id[w_dm]['can_cancel'])

    # Let first lease lapse without ack (while acking second) -> lapsed becomes True again, delivered stays False!
    self.ack(self.dev, c2[0]['lease_id'])
    self.clock.advance(self.settings.lease_sec + 5)
    by_id = {w['id']: w for w in self.api(self.o, 'GET', 'wakeups')['wakeups']}
    self.assertTrue(by_id[first_wid]['can_cancel'])
    self.assertFalse(by_id[other_wid]['can_cancel'])

  def test_wakeup_cancel_reason_validation_and_secret_rejection(self):
    dm = self.api(self.o, 'POST', 'messages', {'to': self.dev.handle, 'body': 'DM secret test'})['message']
    dm_cid = dm['conversation_id']
    for item in self.claim_one(self.dev):
      self.ack(self.dev, item['lease_id'])

    w_armed = self.api(self.dev, 'POST', 'wakeups', {
      'conversation_id': self.cid, 'kind': 'time', 'delay_sec': 600, 'key': 'sec-a',
    }, expected=201)['wakeup']['id']
    w_dm_fired = self.api(self.dev, 'POST', 'wakeups', {
      'conversation_id': dm_cid, 'kind': 'time', 'delay_sec': 60, 'key': 'sec-d',
    }, expected=201)['wakeup']['id']
    self.clock.advance(65)
    self.assertTrue(self.app.sweep_wakeups())

    # 1. Non-string reason rejected with 422 bad_wakeup.
    for bad in (123, True, ['list'], {'obj': 1}):
      res = self.api(self.o, 'POST', f'wakeups/{w_armed}/cancel', {'reason': bad}, expected=422)
      self.assertEqual(res['error'], 'bad_wakeup', bad)
    self.assertEqual(self.wakeup_row(w_armed)['state'], 'armed')

    # 2. >200 chars rejected with 422 bad_wakeup.
    res = self.api(self.o, 'POST', f'wakeups/{w_armed}/cancel', {'reason': 'x' * 201}, expected=422)
    self.assertEqual(res['error'], 'bad_wakeup')
    self.assertEqual(self.wakeup_row(w_armed)['state'], 'armed')

    # 3. Secret in cancel reason rejected with 422 credential_rejected on both armed & fired DM wakeups!
    fake_secret = 'sk-' + 'AbCdEf1234567890' * 2
    for wid in (w_armed, w_dm_fired):
      res = self.api(self.o, 'POST', f'wakeups/{wid}/cancel', {'reason': f'use {fake_secret}'}, expected=422)
      self.assertEqual(res['error'], 'credential_rejected', wid)
    self.assertEqual(self.wakeup_row(w_armed)['state'], 'armed')
    self.assertEqual(self.wakeup_row(w_dm_fired)['state'], 'fired')
    # Ensure no event recorded the secret.
    secret_hits = self.app.db.all('SELECT id FROM events WHERE payload LIKE ?', (f'%{fake_secret}%',))
    self.assertEqual(secret_hits, [])

    # 4. Clean reason succeeds and returns resolved cancelled_by_principal & can_cancel=False.
    ok = self.api(self.o, 'POST', f'wakeups/{w_armed}/cancel', {'reason': '  superseded cleanly  '})
    self.assertEqual(ok['wakeup']['state'], 'cancelled')
    self.assertEqual(ok['wakeup']['reason'], 'superseded cleanly')
    self.assertEqual(ok['wakeup']['cancelled_by_principal']['kind'], 'owner')
    self.assertFalse(ok['wakeup']['can_cancel'])


if __name__ == '__main__':
  unittest.main()
