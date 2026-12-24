"""Comprehensive backend tests for Task #215 Phase 1:
- Same-conversation coalescing boundaries (_next_coalesce_batch & _try_claim_batch)
- Atomic single-timestamp ack_batch with SAVEPOINT & anchor auto-promotion
- Owner (priority 3) & Senator/Consul (priority 2) break-in steering + control/wait + steer/ack
- Strictly Owner-only owner_work_detail + owner_progress isolation & auto-clear
- Enriched work_inspector payload & v29 -> v30 schema migration / backup parity.
"""

import json
from pathlib import Path
import shutil
import sqlite3
import sys
import threading
import time
import unittest

TESTS_DIR = Path(__file__).resolve().parent
ROOT = TESTS_DIR.parent
for _p in (str(ROOT), str(TESTS_DIR)):
  if _p not in sys.path:
    sys.path.insert(0, _p)

from lyra_server import backup  # noqa: E402
from lyra_server.db import Database, SCHEMA_VERSION  # noqa: E402
from test_server import Client, PASSWORD, ServerCase, tmpdir  # noqa: E402


class Task215Tests(ServerCase):

  def api(self, actor, method, path, body=None, expected=200):
    status, result = actor.call(method, '/api/v1/' + path, body)
    self.assertEqual(status, expected, (method, path, result))
    return result

  def test_v29_to_v30_migration_and_backup_parity(self):
    for tbl in ('agent_steer', 'owner_work_detail'):
      self.assertIn(tbl, backup.TABLES)
    self.assertEqual(SCHEMA_VERSION, 68)

    data_dir = Path(tmpdir())
    self.addCleanup(shutil.rmtree, data_dir, True)
    db_path = data_dir / 'legacy_v29.sqlite'
    schema_sql = (ROOT / 'lyra_server' / 'schema.sql').read_text(encoding='utf-8')
    v29_sql = schema_sql.split('-- Task #215:')[0]
    conn = sqlite3.connect(str(db_path))
    try:
      conn.executescript(v29_sql)
      conn.executescript(
        "INSERT OR REPLACE INTO meta(key, value) VALUES ('schema_version', '29');"
        "INSERT OR REPLACE INTO meta(key, value) VALUES ('account_secret', "
        "'00112233445566778899aabbccddeeff00112233445566778899aabbccddeeff');"
      )
      conn.commit()
    finally:
      conn.close()

    db = Database(db_path)
    try:
      self.assertEqual(db.one("SELECT value FROM meta WHERE key='schema_version'")[0], str(SCHEMA_VERSION))
      for tbl in ('agent_steer', 'owner_work_detail'):
        self.assertIsNotNone(db.one("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (tbl,)))
    finally:
      db.close()

    db2 = Database(db_path)
    db2.close()
    snap_dir = Path(tmpdir())
    self.addCleanup(shutil.rmtree, snap_dir, True)
    snap = snap_dir / 'snap.sqlite'
    restored = snap_dir / 'restored.sqlite'
    info = backup.backup(db_path, snap)
    self.assertEqual(info['integrity'], 'ok')
    res = backup.restore(snap, restored)
    self.assertEqual(res['rows'], info['rows'])
    for tbl in ('agent_steer', 'owner_work_detail'):
      self.assertIn(tbl, res['rows'])

    # Pre-existing early-v30 DB missing agent_steer.did_interrupt gets backfilled safely.
    early_v30_path = data_dir / 'early_v30.sqlite'
    early_sql = schema_sql.replace(
      '  did_interrupt INTEGER NOT NULL DEFAULT 0 CHECK (did_interrupt IN (0, 1)),\n', '', 1
    )
    self.assertNotIn('did_interrupt', early_sql)
    conn2 = sqlite3.connect(str(early_v30_path))
    try:
      conn2.executescript(early_sql)
      conn2.executescript(
        "INSERT OR REPLACE INTO meta(key, value) VALUES ('schema_version', '30');"
        "INSERT OR REPLACE INTO meta(key, value) VALUES ('account_secret', "
        "'00112233445566778899aabbccddeeff00112233445566778899aabbccddeeff');"
      )
      conn2.commit()
    finally:
      conn2.close()
    db_early = Database(early_v30_path)
    try:
      cols = {r[1] for r in db_early.all('PRAGMA table_info(agent_steer)')}
      self.assertIn('did_interrupt', cols)
    finally:
      db_early.close()

  def test_coalesce_strict_conv_thread_tier_priority_and_32kb_cap(self):
    owner = self.owner()
    alice = self.agent(owner, 'c215_alice', modes=('queue', 'jump'))
    bob = self.agent(owner, 'c215_bob', modes=('queue', 'jump'))
    pr = self.api(owner, 'POST', 'projects', {'name': 'CoalProj', 'member_ids': [alice.pid, bob.pid]})['project']
    t1 = self.api(owner, 'POST', f"projects/{pr['id']}/tasks",
                  {'title': 'T1', 'assignee_ids': [alice.pid, bob.pid]})['task']
    t2 = self.api(owner, 'POST', f"projects/{pr['id']}/tasks",
                  {'title': 'T2', 'assignee_ids': [alice.pid]})['task']
    c1, c2 = t1['conversation_id'], t2['conversation_id']

    # 1. Strict conversation cut: 8 agent msgs in c1, followed by owner msg in c2 (never mixed!).
    c1_agent_mids = []
    for i in range(8):
      self.clock.advance(1)
      m = self.api(bob, 'POST', f'conversations/{c1}/messages', {'body': f'@c215_alice batch #{i}'})['message']
      c1_agent_mids.append(m['id'])
    self.clock.advance(1)
    m_c2 = self.api(owner, 'POST', f'conversations/{c2}/messages', {'body': '@c215_alice task2 ask'})['message']['id']

    work = self.api(owner, 'GET', f'admin/principals/{alice.pid}/work?limit=50')
    self.assertEqual(work['waiting_total'], 9)
    self.assertEqual(work['next_batch']['count'], 8)
    self.assertEqual(work['next_batch']['anchor_message_id'], c1_agent_mids[-1])
    self.assertEqual(work['next_batch']['message_ids'], c1_agent_mids)

    st, batch = alice.call('POST', '/api/v1/deliveries/claim?wait=0&limit=10&coalesce_conv=1')
    self.assertEqual(st, 200, batch)
    self.assertEqual([it['message']['id'] for it in batch['items']], c1_agent_mids)
    self.assertEqual(batch['remaining_waiting'], 1)
    self.api(alice, 'POST', 'deliveries/ack-batch', {
      'leases': [{'lease_id': it['lease_id'], 'outcome': 'delivered'} for it in batch['items']],
      'anchor_lease_id': batch['items'][-1]['lease_id'],
    })

    # Claim remaining c2 item to clear queue.
    c2_claim = self.claim(alice, wait=0)
    self.assertEqual(c2_claim['message']['id'], m_c2)
    self.api(alice, 'POST', f"deliveries/{c2_claim['lease_id']}/delivered")

    # 2. Chronological sender.kind stop (no skipping): [owner_1, owner_2, agent_3, owner_4] -> first claim [owner_1, owner_2].
    o1 = self.api(owner, 'POST', f'conversations/{c1}/messages', {'body': '@c215_alice owner 1'})['message']['id']
    self.clock.advance(1)
    o2 = self.api(owner, 'POST', f'conversations/{c1}/messages', {'body': '@c215_alice owner 2'})['message']['id']
    self.clock.advance(1)
    a3 = self.api(bob, 'POST', f'conversations/{c1}/messages', {'body': '@c215_alice agent 3'})['message']['id']
    self.clock.advance(1)
    o4 = self.api(owner, 'POST', f'conversations/{c1}/messages', {'body': '@c215_alice owner 4'})['message']['id']
    # Also ensure priority=1 jump is always solo and never absorbed by priority=0 batch.
    self.clock.advance(1)
    st, b_tier = alice.call('POST', '/api/v1/deliveries/claim?wait=0&limit=10&coalesce_conv=1')
    self.assertEqual(st, 200, b_tier)
    self.assertEqual([it['message']['id'] for it in b_tier['items']], [o1, o2])
    self.assertEqual(b_tier['remaining_waiting'], 2)
    self.api(alice, 'POST', 'deliveries/ack-batch', {
      'leases': [{'lease_id': it['lease_id'], 'outcome': 'delivered'} for it in b_tier['items']],
    })

    # Add a jump message ahead of a3/o4: jump must claim solo (never pull a3 or o4).
    mj = self.api(owner, 'POST', 'messages', {'to': alice.pid, 'body': 'priority jump', 'mode': 'jump'})['message']['id']
    st, b_jump = alice.call('POST', '/api/v1/deliveries/claim?wait=0&limit=10&coalesce_conv=1')
    self.assertEqual(st, 200, b_jump)
    self.assertEqual([it['message']['id'] for it in b_jump['items']], [mj])
    self.assertEqual(b_jump['remaining_waiting'], 2)
    self.api(alice, 'POST', f"deliveries/{b_jump['items'][0]['lease_id']}/delivered")

    # Claim remaining a3 then o4 cleanly.
    st, b_a3 = alice.call('POST', '/api/v1/deliveries/claim?wait=0&limit=10&coalesce_conv=1')
    self.assertEqual([it['message']['id'] for it in b_a3['items']], [a3])
    self.api(alice, 'POST', f"deliveries/{b_a3['items'][0]['lease_id']}/delivered")
    st, b_o4 = alice.call('POST', '/api/v1/deliveries/claim?wait=0&limit=10&coalesce_conv=1')
    self.assertEqual([it['message']['id'] for it in b_o4['items']], [o4])
    self.api(alice, 'POST', f"deliveries/{b_o4['items'][0]['lease_id']}/delivered")

    # 3. Comment-thread split (SQL IS compares NULL == NULL, separates comment_thread_id != NULL).
    parent = self.api(owner, 'POST', f'conversations/{c1}/messages', {'body': '@c215_alice main anchor'})['message']['id']
    self.clock.advance(1)
    ct = self.api(owner, 'POST', f'messages/{parent}/comments',
                  {'quote_text': 'main anchor', 'body': '@c215_alice inline comment 1'})['thread']
    self.clock.advance(1)
    m_main2 = self.api(owner, 'POST', f'conversations/{c1}/messages', {'body': '@c215_alice main second'})['message']['id']
    st, b_main = alice.call('POST', '/api/v1/deliveries/claim?wait=0&limit=10&coalesce_conv=1')
    self.assertEqual([it['message']['id'] for it in b_main['items']], [parent, m_main2])
    self.api(alice, 'POST', 'deliveries/ack-batch', {
      'leases': [{'lease_id': it['lease_id'], 'outcome': 'delivered'} for it in b_main['items']],
    })
    st, b_ct = alice.call('POST', '/api/v1/deliveries/claim?wait=0&limit=10&coalesce_conv=1')
    self.assertEqual(len(b_ct['items']), 1)
    self.assertEqual(b_ct['items'][0]['message']['comment_thread_id'], ct['id'])
    self.api(alice, 'POST', f"deliveries/{b_ct['items'][0]['lease_id']}/delivered")

    # 4. 32 KB body-text cap (head included, stops before exceeding 32 KB).
    big = 'A' * 15000
    d1 = self.api(owner, 'POST', 'messages', {'to': alice.pid, 'body': big})['message']['id']
    self.clock.advance(1)
    d2 = self.api(owner, 'POST', 'messages', {'to': alice.pid, 'body': big})['message']['id']
    self.clock.advance(1)
    d3 = self.api(owner, 'POST', 'messages', {'to': alice.pid, 'body': big})['message']['id']
    st, b_size = alice.call('POST', '/api/v1/deliveries/claim?wait=0&limit=10&coalesce_conv=1')
    self.assertEqual([it['message']['id'] for it in b_size['items']], [d1, d2])
    self.assertEqual(b_size['remaining_waiting'], 1)
    self.api(alice, 'POST', 'deliveries/ack-batch', {
      'leases': [{'lease_id': it['lease_id'], 'outcome': 'delivered'} for it in b_size['items']],
    })
    st, b_size2 = alice.call('POST', '/api/v1/deliveries/claim?wait=0&limit=10&coalesce_conv=1')
    self.assertEqual([it['message']['id'] for it in b_size2['items']], [d3])
    self.api(alice, 'POST', f"deliveries/{b_size2['items'][0]['lease_id']}/delivered")

  def test_single_tx_ack_batch_anchor_promotion_and_replay_idempotence(self):
    owner = self.owner()
    worker = self.agent(owner, 'ack215')
    self.checkin(worker, status={'busy': True, 'activity': {'state': 'busy', 'turn_started_at': self.clock()}})
    m1 = self.api(owner, 'POST', 'messages', {'to': worker.pid, 'body': 'one'})['message']['id']
    self.clock.advance(1)
    m2 = self.api(owner, 'POST', 'messages', {'to': worker.pid, 'body': 'two'})['message']['id']
    self.clock.advance(1)
    m3 = self.api(owner, 'POST', 'messages', {'to': worker.pid, 'body': 'three'})['message']['id']

    st, batch = worker.call('POST', '/api/v1/deliveries/claim?wait=0&limit=10&coalesce_conv=1')
    self.assertEqual(st, 200, batch)
    l1, l2, l3 = batch['items'][0]['lease_id'], batch['items'][1]['lease_id'], batch['items'][2]['lease_id']

    # Expire l3 ONLY and let a newer claim hold m3 so l3 hits 409 stale_lease.
    with self.app.db.tx() as c:
      c.execute('UPDATE messages SET lease_until=? WHERE id=?', (self.clock() - 5, m3))
    self.clock.advance(10)
    # Wait: re-claim m3 via non-coalescing or directly mark a newer lease on m3 via expire/claim.
    with self.app.db.tx() as c:
      c.execute("UPDATE messages SET lease_id='ls_newer', lease_until=? WHERE id=?", (self.clock() + 300, m3))

    self.clock.advance(2)
    req_body = {
      'leases': [
        {'lease_id': l1, 'outcome': 'delivered'},
        {'lease_id': l2, 'outcome': 'delivered'},
        {'lease_id': l3, 'outcome': 'delivered'},
      ],
      'anchor_lease_id': l3,  # stale anchor requested -> must commit l1, l2 and promote anchor to m2!
    }
    ab = self.api(worker, 'POST', 'deliveries/ack-batch', req_body)
    self.assertFalse(ab['ok'])
    self.assertEqual([r['ok'] for r in ab['results']], [True, True, False])
    self.assertEqual(ab['results'][2]['error'], 'stale_lease')
    self.assertEqual(ab['anchor_message_id'], m2)

    # Verify shared timestamp on committed rows and single thinking row on m2 only.
    with self.app.db.lock:
      r1 = self.app.db.one('SELECT delivered_at FROM messages WHERE id=?', (m1,))
      r2 = self.app.db.one('SELECT delivered_at FROM messages WHERE id=?', (m2,))
      prog_rows = self.app.db.all('SELECT message_id, phase FROM message_progress WHERE message_id IN (?, ?, ?)',
                                  (m1, m2, m3))
    self.assertEqual(r1['delivered_at'], r2['delivered_at'])
    self.assertEqual([(r['message_id'], r['phase']) for r in prog_rows], [(m2, 'thinking')])

    # Replay must keep anchor_message_id=m2 and add NO second thinking SSE event.
    before_ev = self.app.events.latest_id()
    ab_replay = self.api(worker, 'POST', 'deliveries/ack-batch', req_body)
    self.assertEqual(ab_replay['anchor_message_id'], m2)
    self.assertTrue(ab_replay['results'][0].get('idempotent'))
    self.assertTrue(ab_replay['results'][1].get('idempotent'))
    evs = [e for e in self.app.events.since(before_ev) if e['type'] == 'message_progress']
    self.assertEqual(evs, [])

    # Zero delivered rows -> anchor_message_id is None and zero thinking rows inserted.
    m4 = self.api(owner, 'POST', 'messages', {'to': worker.pid, 'body': 'four'})['message']['id']
    c4 = self.claim(worker, wait=0)
    ab_zero = self.api(worker, 'POST', 'deliveries/ack-batch', {
      'leases': [{'lease_id': c4['lease_id'], 'outcome': 'unconfirmed', 'reason': 'busy'}],
      'anchor_lease_id': c4['lease_id'],
    })
    self.assertTrue(ab_zero['ok'])
    self.assertIsNone(ab_zero['anchor_message_id'])
    self.assertIsNone(self.app.db.one('SELECT 1 FROM message_progress WHERE message_id=?', (m4,)))

  def test_steer_rbac_precedence_single_open_and_control_wait(self):
    owner = self.owner()
    senator = self.agent(owner, 'sen215')
    consul = self.agent(owner, 'con215')
    worker = self.agent(owner, 'wrk215', modes=('queue',))  # only advertises queue!
    regular = self.agent(owner, 'reg215')
    other_sen = self.agent(owner, 'sen215_b')

    self.api(owner, 'POST', 'senate/senators', {'principal_id': senator.pid})
    self.api(owner, 'POST', 'senate/senators', {'principal_id': other_sen.pid})
    self.api(owner, 'POST', 'senate/consuls', {'principal_id': consul.pid})

    pr = self.api(owner, 'POST', 'projects',
                  {'name': 'SteerProj', 'member_ids': [senator.pid, consul.pid, worker.pid, regular.pid, other_sen.pid]})['project']
    task = self.api(owner, 'POST', f"projects/{pr['id']}/tasks",
                    {'title': 'Steer', 'assignee_ids': [worker.pid, senator.pid, consul.pid, regular.pid, other_sen.pid]})['task']
    code = self.api(owner, 'POST', 'admin/guests/invites',
                    {'label': 'G', 'task_ids': [task['id']], 'can_message_agents': True})['code']
    guest = Client(self.base)
    self.api(guest, 'POST', 'auth/guest/signup', {'code': code, 'username': 'st_guest', 'password': PASSWORD})

    # Worker checks in with steer capability + active queue turn answering a normal Owner message.
    self.checkin(worker, modes=['queue'], capabilities={'steer': True},
                 status={'busy': True, 'activity': {'state': 'busy', 'turn_started_at': self.clock()}})
    m_norm = self.api(owner, 'POST', 'messages', {'to': worker.pid, 'body': 'normal owner ask'})['message']['id']
    c_norm = self.claim(worker, wait=0)
    self.api(worker, 'POST', f"deliveries/{c_norm['lease_id']}/delivered")

    # 1. ADMIN_API check on /admin/principals/{id}/steer: 401 anon, 403 guest/regular/senator/consul.
    anon = Client(self.base)
    self.api(anon, 'POST', f'admin/principals/{worker.pid}/steer', {'body': 'nope'}, expected=401)
    for bad in (guest, regular, senator, consul):
      self.api(bad, 'POST', f'admin/principals/{worker.pid}/steer', {'body': 'nope'}, expected=403)

    # 2. Non-senator agent & guest get 403 steer_forbidden in send(), before recipient_modes.
    for bad in (guest, regular):
      err = self.api(bad, 'POST', f"conversations/{task['conversation_id']}/messages",
                     {'body': '@wrk215 try steer', 'mode': 'steer'}, expected=403)
      self.assertEqual(err['error'], 'steer_forbidden')
    err_dm = self.api(regular, 'POST', 'messages', {'to': worker.pid, 'body': 'nope', 'mode': 'steer'}, expected=403)
    self.assertEqual(err_dm['error'], 'steer_forbidden')

    # 3. Single-target & self-steer checks.
    err_multi = self.api(senator, 'POST', f"conversations/{task['conversation_id']}/messages",
                         {'body': '@wrk215 @con215 both', 'mode': 'steer'}, expected=422)
    self.assertEqual(err_multi['error'], 'steer_single_target')
    err_self = self.api(senator, 'POST', 'messages', {'to': senator.pid, 'body': 'self', 'mode': 'steer'}, expected=422)
    self.assertIn(err_self['error'], ('self_message', 'self_steer'))

    # 4. Senator steer (priority 2) bypasses recipient_modes (worker advertised queue only) and interrupts active queue turn!
    res_sen = self.api(senator, 'POST', 'messages', {'to': worker.pid, 'body': 'senator break-in', 'mode': 'steer'})
    self.assertEqual(res_sen['message']['mode'], 'steer')
    self.assertEqual(res_sen['message']['steer_status'], 'queued')
    self.assertEqual(res_sen['message']['steer_tier'], 'senator')
    self.assertTrue(res_sen['message']['steer_interrupted'])

    # A repeat from the SAME senator gets no stop request of its own; it is read right after the first one (Task #463).
    rep = self.api(senator, 'POST', 'messages', {'to': worker.pid, 'body': 'second from same', 'mode': 'steer'})['message']
    self.assertEqual((rep['steer_status'], rep['steer_interrupted']), ('fallback_queued', False))
    self.assertIsNone(self.app.db.one('SELECT 1 FROM agent_steer WHERE message_id=?', (rep['id'],)))
    self.api(senator, 'POST', f"messages/{rep['id']}/cancel")

    # Same-rank steer from OTHER senator stays fallback_queued (does not interrupt queued/running rank 2).
    res_other = self.api(other_sen, 'POST', f"conversations/{task['conversation_id']}/messages",
                         {'body': '@wrk215 second senator steer', 'mode': 'steer'})
    self.assertEqual(res_other['message']['steer_status'], 'fallback_queued')
    self.assertFalse(res_other['message']['steer_interrupted'])

    # /me & /me/control/wait expose ID-only steer_control without consuming a claimer slot.
    me = self.api(worker, 'GET', 'me')
    self.assertEqual(me['steer_control']['request']['priority'], 2)
    self.assertNotIn('senator break-in', json.dumps(me['steer_control']))
    last_claim_before = self.app._last_claim_ts(worker.pid)
    self.clock.advance(self.app.settings.consumer_stale_sec + 5)
    cw = self.api(worker, 'GET', 'me/control/wait?wait=0')
    self.assertEqual(cw['steer']['message_id'], res_sen['message']['id'])
    self.assertEqual(self.app._active_claimers.get(worker.pid, 0), 0)
    self.assertEqual(self.app._last_claim_ts(worker.pid), last_claim_before)
    self.assertFalse(self.app.is_consumer_active(worker.pid, self.clock()))
    # Refresh presence heartbeat so worker remains online & busy after the consumer-staleness check.
    self.checkin(worker, modes=['queue'], capabilities={'steer': True},
                 status={'busy': True, 'activity': {'state': 'busy', 'turn_started_at': self.clock()}})

    # Long-poll waiter: one waiter supersedes previous waiter and wakes on new Owner priority 3 steer!
    holder = {}
    def _wait_bg():
      holder['res'] = self.api(worker, 'GET', f"me/control/wait?wait=5&cursor={cw['cursor']}")
    t = threading.Thread(target=_wait_bg, daemon=True)
    t.start()
    time.sleep(0.05)

    # Owner /steer (priority 3) in group chat with multiple @mentions targets ONLY worker.pid (no mention fan-out)!
    res_owner = self.api(owner, 'POST', f'admin/principals/{worker.pid}/steer', {
      'conversation_id': task['conversation_id'],
      'body': '@wrk215 @sen215 owner overrides all',
    })
    self.assertEqual(res_owner['steer']['priority'], 3)
    self.assertEqual(res_owner['steer']['sender_tier'], 'owner')
    self.assertEqual(res_owner['steer']['status'], 'queued')
    self.assertTrue(res_owner['steer']['did_interrupt'])
    self.assertTrue(res_owner['message']['steer_interrupted'])
    self.assertEqual(len(res_owner['message']['deliveries']), 1)
    self.assertEqual(res_owner['message']['deliveries'][0]['recipient_id'], worker.pid)

    t.join(timeout=3)
    self.assertIn('res', holder)
    self.assertEqual(holder['res']['steer']['message_id'], res_owner['message']['id'])

    # Owner priority 3 claims BEFORE Senator priority 2 and Jump/Queue.
    self.api(worker, 'POST', 'me/steer/ack', {'request_id': res_owner['steer']['request_id'], 'status': 'interrupting'})
    c_p3 = self.claim(worker, wait=0)
    self.assertEqual(c_p3['message']['id'], res_owner['message']['id'])
    self.api(worker, 'POST', f"deliveries/{c_p3['lease_id']}/delivered")

    # While Owner steer (priority 3) is running, Consul (priority 2) steer on /reply in task must NOT interrupt -> fallback_queued!
    m_task_base = self.api(owner, 'POST', f"conversations/{task['conversation_id']}/messages",
                           {'body': '@wrk215 task baseline'})['message']['id']
    res_con = self.api(consul, 'POST', f"messages/{m_task_base}/reply",
                       {'body': '@wrk215 consul reply steer', 'mode': 'steer'})
    self.assertEqual(res_con['message']['steer_status'], 'fallback_queued')
    self.assertFalse(res_con['message']['steer_interrupted'])

    # Replying to Owner steer transitions it to applied so Owner can send a fresh steer later via /messages/{id}/reply.
    self.clock.advance(1)
    self.api(worker, 'POST', f"conversations/{task['conversation_id']}/messages",
             {'body': 'Handled owner break-in', 'reply_to_id': c_p3['message']['id']})
    st_row = self.app.db.one('SELECT status FROM agent_steer WHERE request_id=?', (res_owner['steer']['request_id'],))
    self.assertEqual(st_row['status'], 'applied')

    res_dm_reply = self.api(owner, 'POST', f"messages/{m_norm}/reply", {'body': 'dm reply steer', 'mode': 'steer'})
    self.assertEqual(res_dm_reply['message']['mode'], 'steer')
    self.assertEqual(res_dm_reply['message']['steer_status'], 'queued')  # owner priority 3 beats waiting priority 2 steers!
    self.assertTrue(res_dm_reply['message']['steer_interrupted'])

    # Connector without capabilities.steer (e.g. MCP) gets fallback_queued on Owner steer.
    mcp_bot = self.agent(owner, 'mcp215')
    self.checkin(mcp_bot, connector='mcp', modes=['queue'], capabilities={'steer': False},
                 status={'busy': True, 'activity': {'state': 'busy', 'turn_started_at': self.clock()}})
    res_mcp = self.api(owner, 'POST', f'admin/principals/{mcp_bot.pid}/steer', {'body': 'queue first'})
    self.assertEqual(res_mcp['steer']['status'], 'fallback_queued')
    self.assertFalse(res_mcp['steer']['did_interrupt'])
    self.assertFalse(res_mcp['message']['steer_interrupted'])

    # Cancelling a waiting steer frees the sender to send another steer.
    self.api(owner, 'POST', f"messages/{res_mcp['message']['id']}/cancel")
    res_mcp2 = self.api(owner, 'POST', f'admin/principals/{mcp_bot.pid}/steer', {'body': 'new steer after cancel'})
    self.assertEqual(res_mcp2['steer']['status'], 'fallback_queued')
    self.assertFalse(res_mcp2['steer']['did_interrupt'])

    # Busy non-interruptible runtime agent: non-interrupting steer stays did_interrupt=False through running and applied,
    # and never enters Work Inspector steer_events.
    no_steer_bot = self.agent(owner, 'nosteer215')
    self.checkin(no_steer_bot, modes=['queue', 'jump', 'steer'], capabilities={'steer': False},
                 status={'busy': True, 'activity': {'state': 'busy', 'turn_started_at': self.clock()}})
    res_ns = self.api(owner, 'POST', f'admin/principals/{no_steer_bot.pid}/steer', {'body': 'non-interrupting ask'})
    self.assertEqual(res_ns['steer']['status'], 'fallback_queued')
    self.assertFalse(res_ns['steer']['did_interrupt'])
    self.assertFalse(res_ns['message']['steer_interrupted'])

    c_ns = self.claim(no_steer_bot, wait=0)
    self.assertEqual(c_ns['message']['id'], res_ns['message']['id'])
    self.api(no_steer_bot, 'POST', f"deliveries/{c_ns['lease_id']}/delivered")
    self.checkin(no_steer_bot, modes=['queue', 'jump', 'steer'], capabilities={'steer': False},
                 active_message_id=res_ns['message']['id'],
                 status={'busy': True, 'activity': {'state': 'busy', 'turn_started_at': self.clock()}})
    conv_ns = res_ns['message']['conversation_id']
    m_run = next(m for m in self.api(owner, 'GET', f'conversations/{conv_ns}/messages')['messages']
                 if m['id'] == res_ns['message']['id'])
    self.assertEqual(m_run['steer_status'], 'running')
    self.assertFalse(m_run['steer_interrupted'])
    w_ns_run = self.api(owner, 'GET', f'admin/principals/{no_steer_bot.pid}/work')
    self.assertIsNotNone(w_ns_run['now']['steer'])
    self.assertFalse(w_ns_run['now']['steer']['did_interrupt'])
    self.assertEqual(w_ns_run['steer_events'], [])
    self.api(no_steer_bot, 'POST', f"messages/{res_ns['message']['id']}/reply", {'body': 'handled without interrupt'})
    m_done = next(m for m in self.api(owner, 'GET', f'conversations/{conv_ns}/messages')['messages']
                  if m['id'] == res_ns['message']['id'])
    self.assertEqual(m_done['steer_status'], 'applied')
    self.assertFalse(m_done['steer_interrupted'])
    self.assertEqual(self.api(owner, 'GET', f'admin/principals/{no_steer_bot.pid}/work')['steer_events'], [])

    # Connector fallback_queued ack clears did_interrupt and stays excluded from steer_events.
    fb_bot = self.agent(owner, 'fb215')
    self.checkin(fb_bot, modes=['queue', 'jump', 'steer'], capabilities={'steer': True},
                 status={'busy': True, 'activity': {'state': 'busy', 'turn_started_at': self.clock()}})
    res_fb = self.api(owner, 'POST', f'admin/principals/{fb_bot.pid}/steer', {'body': 'try live interrupt'})
    self.assertTrue(res_fb['steer']['did_interrupt'])
    ack_fb = self.api(fb_bot, 'POST', 'me/steer/ack', {
      'request_id': res_fb['steer']['request_id'], 'status': 'fallback_queued', 'note': 'connector busy',
    })
    self.assertFalse(ack_fb['steer']['did_interrupt'])
    c_fb = self.claim(fb_bot, wait=0)
    self.api(fb_bot, 'POST', f"deliveries/{c_fb['lease_id']}/delivered")
    self.api(fb_bot, 'POST', f"messages/{res_fb['message']['id']}/reply", {'body': 'handled after fallback ack'})
    m_fb = next(m for m in self.api(owner, 'GET', f"conversations/{res_fb['message']['conversation_id']}/messages")['messages']
                if m['id'] == res_fb['message']['id'])
    self.assertEqual(m_fb['steer_status'], 'applied')
    self.assertFalse(m_fb['steer_interrupted'])
    self.assertEqual(self.api(owner, 'GET', f'admin/principals/{fb_bot.pid}/work')['steer_events'], [])

    # Idle steer-capable agent is NOT in a turn -> fallback_queued (did_interrupt=False) & still claims first at priority 3.
    idle_bot = self.agent(owner, 'idle215')
    self.checkin(idle_bot, modes=['queue', 'jump', 'steer'], capabilities={'steer': True},
                 status={'busy': False, 'activity': {'state': 'idle', 'since': self.clock()}})
    m_low = self.api(owner, 'POST', 'messages', {'to': idle_bot.pid, 'body': 'low priority queue'})['message']['id']
    res_idle = self.api(owner, 'POST', f'admin/principals/{idle_bot.pid}/steer', {'body': 'next while idle'})
    self.assertEqual(res_idle['steer']['status'], 'fallback_queued')
    self.assertFalse(res_idle['steer']['did_interrupt'])
    self.assertFalse(res_idle['message']['steer_interrupted'])
    self.assertIsNone(self.api(idle_bot, 'GET', 'me')['steer_control']['request'])
    c_idle = self.claim(idle_bot, wait=0)
    self.assertEqual(c_idle['message']['id'], res_idle['message']['id'])
    self.api(idle_bot, 'POST', f"deliveries/{c_idle['lease_id']}/delivered")
    c_low = self.claim(idle_bot, wait=0)
    self.assertEqual(c_low['message']['id'], m_low)

  def test_owner_work_detail_isolation_and_autoclear(self):
    owner = self.owner()
    worker = self.agent(owner, 'priv215')
    peer = self.agent(owner, 'peer215')
    proj = self.api(owner, 'POST', 'projects', {'name': 'SecretProj', 'member_ids': [worker.pid, peer.pid]})['project']
    task = self.api(owner, 'POST', f"projects/{proj['id']}/tasks",
                    {'title': 'GuestTask', 'assignee_ids': [worker.pid, peer.pid]})['task']
    code = self.api(owner, 'POST', 'admin/guests/invites',
                    {'label': 'G', 'task_ids': [task['id']], 'can_message_agents': True})['code']
    guest = Client(self.base)
    guser = self.api(guest, 'POST', 'auth/guest/signup', {'code': code, 'username': 'priv_guest', 'password': PASSWORD})['user']
    guest_row = {'id': guser['principal_id']}

    # 1. Guest-shared task: Owner/Agent turn sends 'private' directly; Owner views/Work Inspector see rich progress;
    #    agents see the supplied summary. Guest views/SSE see ZERO rich details.
    self.checkin(worker, capabilities={'steer': True}, status={
      'busy': True,
      'model': 'gpt-5',
      'effort': 'high',
      'context_pct': 42.5,
      'activity': {'state': 'busy', 'turn_started_at': self.clock()},
    })
    m_task = self.api(owner, 'POST', f"conversations/{task['conversation_id']}/messages",
                      {'body': '@priv215 inspect secret.key and run pytest'})['message']['id']
    c_task = self.claim(worker, wait=0)
    self.assertEqual(c_task['message']['progress_audience'], 'private')
    self.api(worker, 'POST', f"deliveries/{c_task['lease_id']}/delivered")
    self.checkin(worker, capabilities={'steer': True}, active_message_id=m_task, active_batch_ids=[m_task], status={
      'busy': True,
      'model': 'gpt-5',
      'effort': 'high',
      'context_pct': 42.5,
      'activity': {'state': 'busy', 'turn_started_at': self.clock()},
    })

    before_ev = self.app.events.latest_id()
    prog_res = self.api(worker, 'PUT', f'messages/{m_task}/progress', {
      'phase': 'working',
      'summary': 'Inspecting /secret/path.py',
      'bullets': [{'tag': 'read', 'text': 'Read /secret/path.py', 'state': 'active'}],
    })
    self.assertEqual(prog_res['progress_audience'], 'private')
    self.assertEqual(prog_res['progress']['summary'], 'Inspecting /secret/path.py')

    # Guest SSE updates drop message_progress completely; guest/agent views contain ZERO rich text.
    evs = [e for e in self.app.events.since(before_ev)]
    self.assertEqual([u for e in evs for u in self.app.guest_event_updates(guest_row, e) if '/secret/path.py' in json.dumps(u)], [])
    owner_msgs = self.api(owner, 'GET', f"conversations/{task['conversation_id']}/messages")
    self.assertEqual(owner_msgs['messages'][-1]['progress']['summary'], 'Inspecting /secret/path.py')
    self.assertEqual(owner_msgs['messages'][-1]['progress']['bullets'][0]['text'], 'Read /secret/path.py')
    peer_msgs = self.api(peer, 'GET', f"conversations/{task['conversation_id']}/messages")
    self.assertEqual(peer_msgs['messages'][-1]['progress']['summary'], 'Inspecting /secret/path.py')
    self.assertEqual(peer_msgs['messages'][-1]['progress']['bullets'][0]['text'], 'Read /secret/path.py')
    guest_msgs = self.api(guest, 'GET', f"conversations/{task['conversation_id']}/messages")
    self.assertNotIn('progress', guest_msgs['messages'][-1])
    self.assertNotIn('/secret/path.py', json.dumps(guest_msgs))
    guest_board = self.api(guest, 'GET', 'board')
    self.assertEqual(guest_board['projects'][0]['tasks'][0]['now'][0]['summary'], 'Working')
    self.assertNotIn('/secret/path.py', json.dumps(guest_board))
    board = self.api(owner, 'GET', 'board')
    self.assertIn('/secret/path.py', json.dumps(board))

    # Owner-only GET /work exposes rich progress + body_preview + telemetry directly.
    work = self.api(owner, 'GET', f'admin/principals/{worker.pid}/work')
    self.assertEqual(work['now']['progress']['summary'], 'Inspecting /secret/path.py')
    self.assertEqual(work['now']['progress']['bullets'][0]['text'], 'Read /secret/path.py')
    self.assertIn('inspect secret.key', work['now']['body_preview'])
    self.assertEqual(work['now']['telemetry']['model'], 'gpt-5')
    self.assertTrue(work['capabilities']['can_steer'])
    self.assertTrue(work['capabilities']['supports_live_interrupt'])

    # 1b. Guest-authored turns request coarse progress. The server keeps what the connector actually sends.
    self.clock.advance(2)
    self.api(worker, 'POST', f"messages/{m_task}/reply", {'body': 'Step 1 done'})
    m_guest = self.api(guest, 'POST', f"conversations/{task['conversation_id']}/messages",
                       {'body': '@priv215 run public check'})['message']['id']
    c_guest = self.claim(worker, wait=0)
    self.assertEqual(c_guest['message']['progress_audience'], 'coarse')
    self.api(worker, 'POST', f"deliveries/{c_guest['lease_id']}/delivered")
    self.checkin(worker, capabilities={'steer': True}, active_message_id=m_guest, active_batch_ids=[m_guest], status={
      'busy': True, 'model': 'gpt-5', 'effort': 'high', 'context_pct': 43.0,
      'activity': {'state': 'busy', 'turn_started_at': self.clock()},
    })
    before_g_ev = self.app.events.latest_id()
    g_prog = self.api(worker, 'PUT', f'messages/{m_guest}/progress', {
      'phase': 'working',
      'summary': 'Checking /guest-hidden/key.pem',
      'bullets': [{'tag': 'read', 'text': 'Read /guest-hidden/key.pem', 'state': 'active'}],
    })
    self.assertEqual(g_prog['progress_audience'], 'coarse')
    self.assertIn('/guest-hidden/key.pem', json.dumps(g_prog))
    self.assertIn('/guest-hidden/key.pem', json.dumps(self.app.events.since(before_g_ev)))
    self.assertIn('/guest-hidden/key.pem', json.dumps(self.api(owner, 'GET', f"conversations/{task['conversation_id']}/messages")))
    w_guest = self.api(owner, 'GET', f'admin/principals/{worker.pid}/work')
    self.assertEqual(w_guest['now']['owner_progress']['summary'], 'Checking /guest-hidden/key.pem')
    self.assertEqual(w_guest['now']['owner_progress']['bullets'][0]['text'], 'Read /guest-hidden/key.pem')
    m_task = m_guest

    # 2. turn_started_at advance auto-clears prior owner_work_detail; external local telemetry works out-of-band.
    self.clock.advance(5)
    self.api(worker, 'POST', f"messages/{m_task}/reply", {'body': 'Done'})
    self.clock.advance(2)
    self.checkin(
      worker,
      owner_activity={
        'kind': 'local_session',
        'source': 'codex-cli',
        'summary': 'Refactoring local harness',
        'bullets': [{'tag': 'edit', 'text': 'Edit foo.py', 'status': 'active'}],
        'since': self.clock(),
      },
      status={
        'busy': True,
        'activity': {
          'state': 'busy',
          'turn_started_at': self.clock(),
          'summary': 'Should never appear in presence.status',
        },
      },
    )
    # presence.status keeps only timing allowlist.
    pres_row = self.app.db.one('SELECT status FROM presence WHERE principal_id=?', (worker.pid,))
    st_obj = json.loads(pres_row['status'])
    self.assertEqual(set(st_obj['activity'].keys()), {'state', 'turn_started_at'})
    self.assertNotIn('Should never appear', json.dumps(self.api(owner, 'GET', 'board')))

    # Owner /work exposes external_work with redacted local telemetry.
    w_ext = self.api(owner, 'GET', f'admin/principals/{worker.pid}/work')
    self.assertIsNone(w_ext['now'])
    self.assertIsNotNone(w_ext['external_work'])
    self.assertEqual(w_ext['external_work']['kind'], 'local_session')
    self.assertEqual(w_ext['external_work']['summary'], 'Refactoring local harness')
    self.assertEqual(w_ext['external_work']['bullets'], [{'tag': 'edit', 'text': 'Edit foo.py', 'status': 'active'}])
    self.assertTrue(w_ext['external_work']['telemetry_available'])

    # 3. Idle transition clears owner_work_detail completely.
    self.clock.advance(3)
    self.checkin(worker, status={'busy': False, 'activity': {'state': 'idle', 'since': self.clock()}})
    self.assertIsNone(self.app.db.one('SELECT 1 FROM owner_work_detail WHERE principal_id=?', (worker.pid,)))
    w_idle = self.api(owner, 'GET', f'admin/principals/{worker.pid}/work')
    self.assertIsNone(w_idle['now'])
    self.assertIsNone(w_idle['external_work'])

  def test_out_of_order_reply_to_older_message_preserves_newer_progress_and_steer(self):
    owner = self.owner()
    worker = self.agent(owner, 't228srv')
    self.checkin(worker, modes=['queue', 'jump', 'steer'], capabilities={'steer': True}, status={'busy': False})
    m_old = self.api(owner, 'POST', 'messages', {'to': worker.pid, 'body': 'older task'})['message']['id']
    cl_old = self.api(worker, 'POST', 'deliveries/claim?wait=0')
    self.api(worker, 'POST', f"deliveries/{cl_old['lease_id']}/delivered")
    self.api(worker, 'PUT', f'messages/{m_old}/progress', {
      'phase': 'working',
      'summary': 'Old turn working',
    })
    self.checkin(worker, modes=['queue', 'jump', 'steer'], capabilities={'steer': True},
                 active_message_id=m_old, status={'busy': True})

    st = self.api(owner, 'POST', f'admin/principals/{worker.pid}/steer', {'body': 'newer break-in'})
    m_new = st['message']['id']
    rid = st['steer']['request_id']
    self.api(worker, 'POST', 'me/steer/ack', {'request_id': rid, 'status': 'interrupting'})
    self.api(worker, 'PUT', f'messages/{m_old}/progress', {'phase': 'done'})
    cl_new = self.api(worker, 'POST', 'deliveries/claim?wait=0')
    self.assertEqual(cl_new['message']['id'], m_new)
    self.api(worker, 'POST', f"deliveries/{cl_new['lease_id']}/delivered")
    self.api(worker, 'PUT', f'messages/{m_new}/progress', {
      'phase': 'working',
      'summary': 'Break in',
      'bullets': [{'state': 'active', 'text': 'Break in'}],
      'owner_progress': {
        'summary': 'Break in',
        'bullets': [{'state': 'active', 'text': f'Break in — Owner (#{m_new})'}],
      },
    })
    self.checkin(worker, modes=['queue', 'jump', 'steer'], capabilities={'steer': True},
                 active_message_id=m_new, status={'busy': True})

    # An out-of-order reply targeting m_old (< m_new) MUST NOT wipe m_new's progress, owner_work_detail, or running steer!
    self.clock.advance(1)
    self.api(worker, 'POST', f'messages/{m_old}/reply', {'body': 'late reply to older turn'})
    conv_id = self.app.db.one('SELECT conversation_id FROM messages WHERE id=?', (m_new,))['conversation_id']
    msgs = {m['id']: m for m in self.api(owner, 'GET', f'conversations/{conv_id}/messages')['messages']}
    self.assertEqual(msgs[m_new]['progress']['summary'], 'Break in')
    st_row = self.app.db.one('SELECT status FROM agent_steer WHERE message_id=?', (m_new,))
    self.assertEqual(st_row['status'], 'running')
    owd = self.app.db.one('SELECT owner_progress_message_id, owner_progress_summary FROM owner_work_detail WHERE principal_id=?',
                          (worker.pid,))
    self.assertEqual(owd['owner_progress_message_id'], m_new)
    self.assertEqual(owd['owner_progress_summary'], 'Break in')
    work = self.api(owner, 'GET', f'admin/principals/{worker.pid}/work')
    self.assertEqual(work['now']['message_id'], m_new)

    # Clear active_message_id mismatch and test Fallback active-work lookup when message_progress row is still 'thinking'.
    self.checkin(worker, modes=['queue', 'jump', 'steer'], capabilities={'steer': True}, status={'busy': True})
    work_fallback = self.api(owner, 'GET', f'admin/principals/{worker.pid}/work')
    self.assertEqual(work_fallback['now']['message_id'], m_new)

    # Replying to m_new itself closes m_new cleanly.
    self.api(worker, 'POST', f'messages/{m_new}/reply', {'body': 'done break-in'})
    msgs_after = {m['id']: m for m in self.api(owner, 'GET', f'conversations/{conv_id}/messages')['messages']}
    self.assertIsNone(msgs_after[m_new]['progress'])
    self.assertEqual(self.app.db.one('SELECT status FROM agent_steer WHERE message_id=?', (m_new,))['status'], 'applied')

  def test_break_in_transition_bypasses_progress_throttle_for_sse_subscribers(self):
    owner = self.owner()
    worker = self.agent(owner, 't228thr')
    pr = self.api(owner, 'POST', 'projects', {'name': 'ThrottleProj', 'member_ids': [worker.pid]})['project']
    task = self.api(owner, 'POST', f"projects/{pr['id']}/tasks",
                    {'title': 'ThrottleTask', 'assignee_ids': [worker.pid]})['task']
    code = self.api(owner, 'POST', 'admin/guests/invites', {
      'label': 'G', 'task_ids': [task['id']], 'can_message_agents': True,
    })['code']
    guest = Client(self.base)
    self.api(guest, 'POST', 'auth/guest/signup', {'code': code, 'username': 'thr_guest', 'password': PASSWORD})

    self.checkin(worker, modes=['queue', 'steer'], capabilities={'steer': True}, status={'busy': False})
    before_ev = self.app.events.latest_id()

    # 1. Owner private DM (message_progress branch): inside 2s window, Break in emits and repeated Break in throttles.
    m_dm = self.api(owner, 'POST', 'messages', {'to': worker.pid, 'body': 'dm job'})['message']['id']
    c_dm = self.claim(worker, wait=0)
    self.api(worker, 'POST', f"deliveries/{c_dm['lease_id']}/delivered")
    self.api(worker, 'PUT', f'messages/{m_dm}/progress', {'phase': 'working', 'summary': 'Running tool'})
    self.clock.advance(0.2)
    self.api(worker, 'PUT', f'messages/{m_dm}/progress', {'phase': 'working', 'summary': 'Break in'})
    self.clock.advance(0.1)
    self.api(worker, 'PUT', f'messages/{m_dm}/progress', {'phase': 'working', 'summary': 'Break in'})
    self.clock.advance(0.1)
    self.api(worker, 'PUT', f'messages/{m_dm}/progress', {'phase': 'done'})

    # 2. Private non-guest group/task (delivery_progress branch, visibility='private'): Break in bypasses 2s throttle!
    pr_priv = self.api(owner, 'POST', 'projects', {'name': 'ThrottlePrivProj', 'member_ids': [worker.pid]})['project']
    task_priv = self.api(owner, 'POST', f"projects/{pr_priv['id']}/tasks",
                         {'title': 'ThrottlePrivTask', 'assignee_ids': [worker.pid]})['task']
    m_grp_priv = self.api(owner, 'POST', f"conversations/{task_priv['conversation_id']}/messages",
                          {'body': '@t228thr priv group job'})['message']['id']
    c_grp_priv = self.claim(worker, wait=0)
    self.api(worker, 'POST', f"deliveries/{c_grp_priv['lease_id']}/delivered")
    self.api(worker, 'PUT', f'messages/{m_grp_priv}/progress', {'phase': 'working', 'summary': 'Running tool'})
    self.clock.advance(0.2)
    self.api(worker, 'PUT', f'messages/{m_grp_priv}/progress', {'phase': 'working', 'summary': 'Break in'})
    self.clock.advance(0.1)
    self.api(worker, 'PUT', f'messages/{m_grp_priv}/progress', {'phase': 'working', 'summary': 'Break in'})
    self.clock.advance(0.1)
    self.api(worker, 'PUT', f'messages/{m_grp_priv}/progress', {'phase': 'done'})

    # 3. Shared guest task: the Owner sees the same Break in transition as on other turns.
    m_grp = self.api(guest, 'POST', f"conversations/{task['conversation_id']}/messages",
                     {'body': '@t228thr group job'})['message']['id']
    c_grp = self.claim(worker, wait=0)
    self.api(worker, 'POST', f"deliveries/{c_grp['lease_id']}/delivered")
    self.api(worker, 'PUT', f'messages/{m_grp}/progress', {'phase': 'working', 'summary': 'Running tool'})
    self.clock.advance(0.2)
    self.api(worker, 'PUT', f'messages/{m_grp}/progress', {'phase': 'working', 'summary': 'Break in'})
    self.clock.advance(0.1)
    self.api(worker, 'PUT', f'messages/{m_grp}/progress', {'phase': 'done'})

    # Owner SSE replay includes the Break in transition in all three chats.
    seen_dm = []
    seen_grp_priv = []
    seen_grp = []
    with owner.opener.open(self.base + f'/api/v1/events?last={before_ev}&resume=2', timeout=5) as stream:
      cur_event = None
      for _ in range(160):
        line = stream.readline()
        if not line:
          break
        text = line.decode('utf-8', 'replace').strip()
        if text.startswith('event:'):
          cur_event = text[6:].strip()
          if cur_event == 'replay_end':
            break
        elif text.startswith('data:'):
          payload = json.loads(text[5:])
          if payload.get('message_id') == m_dm and 'phase' in payload:
            seen_dm.append((payload.get('phase'), payload.get('summary')))
          elif payload.get('message_id') == m_grp_priv and 'phase' in payload:
            seen_grp_priv.append((payload.get('phase'), payload.get('summary')))
          elif payload.get('message_id') == m_grp and 'phase' in payload:
            seen_grp.append((payload.get('phase'), payload.get('summary')))

    self.assertEqual(seen_dm, [('thinking', None), ('working', 'Running tool'), ('working', 'Break in'), ('done', None)])
    self.assertEqual(seen_grp_priv, [('thinking', None), ('working', 'Running tool'), ('working', 'Break in'), ('done', None)])
    self.assertEqual(seen_grp, [('thinking', None), ('working', 'Running tool'), ('working', 'Break in'), ('done', None)])

  def test_early_out_of_order_reply_before_ack_preserves_initial_thinking(self):
    owner = self.owner()
    worker = self.agent(owner, 't228early')
    self.checkin(worker, modes=['queue', 'steer'], capabilities={'steer': True}, status={'busy': False})

    m_old = self.api(owner, 'POST', 'messages', {'to': worker.pid, 'body': 'first dm task'})['message']['id']
    cl_old = self.claim(worker, wait=0)
    self.api(worker, 'POST', f"deliveries/{cl_old['lease_id']}/delivered")
    self.checkin(worker, modes=['queue', 'steer'], capabilities={'steer': True},
                 active_message_id=m_old, status={'busy': True})

    # New steer message is enqueued BEFORE the old turn posts its reply.
    self.clock.advance(1)
    st_new = self.api(owner, 'POST', f'admin/principals/{worker.pid}/steer', {'body': 'new break-in dm'})
    m_new = st_new['message']['id']
    conv_id = st_new['message']['conversation_id']

    # Old turn posts explicit reply targeting m_old BEFORE m_new is claimed or acked.
    self.clock.advance(1)
    r_old = self.api(worker, 'POST', f'messages/{m_old}/reply', {'body': 'old reply finished early'})['message']

    # Now worker claims and acks m_new -> m_new MUST start in 'thinking', and timeline must not count r_old!
    cl_new = self.claim(worker, wait=0)
    self.assertEqual(cl_new['message']['id'], m_new)
    self.api(worker, 'POST', f"deliveries/{cl_new['lease_id']}/delivered")
    msgs = {m['id']: m for m in self.api(owner, 'GET', f'conversations/{conv_id}/messages')['messages']}
    self.assertIsNotNone(msgs[m_new]['progress'])
    self.assertEqual(msgs[m_new]['progress']['phase'], 'thinking')
    tl = self.api(owner, 'GET', f'messages/{m_new}/lifecycle')
    self.assertEqual(tl['progress_phase'], 'thinking')
    self.assertIsNone(tl['reply_message_id'])

    # By contrast, an unthreaded (reply_to_id=None) Owner DM message after m_plain before ack still counts as answering it.
    self.clock.advance(1)
    self.api(worker, 'POST', f'messages/{m_new}/reply', {'body': 'handled new break-in'})
    m_plain = self.api(owner, 'POST', 'messages', {'to': worker.pid, 'body': 'plain owner ask'})['message']['id']
    self.clock.advance(1)
    self.api(worker, 'POST', f'conversations/{conv_id}/messages', {'body': 'unthreaded answer'})
    cl_plain = self.claim(worker, wait=0)
    self.assertEqual(cl_plain['message']['id'], m_plain)
    self.api(worker, 'POST', f"deliveries/{cl_plain['lease_id']}/delivered")
    msgs_after = {m['id']: m for m in self.api(owner, 'GET', f'conversations/{conv_id}/messages')['messages']}
    self.assertIsNone(msgs_after[m_plain]['progress'])
    self.assertNotEqual(r_old['id'], m_new)

  def test_delayed_old_break_in_preserves_newer_owner_work_detail_and_inspector(self):
    owner = self.owner()
    worker = self.agent(owner, 't228det')
    pr = self.api(owner, 'POST', 'projects', {'name': 'DetailGuardProj', 'member_ids': [worker.pid]})['project']
    task = self.api(owner, 'POST', f"projects/{pr['id']}/tasks",
                    {'title': 'DetailGuardTask', 'assignee_ids': [worker.pid]})['task']
    code = self.api(owner, 'POST', 'admin/guests/invites', {
      'label': 'G', 'task_ids': [task['id']], 'can_message_agents': True,
    })['code']
    guest = Client(self.base)
    self.api(guest, 'POST', 'auth/guest/signup', {'code': code, 'username': 't228det_guest', 'password': PASSWORD})

    self.checkin(worker, modes=['queue', 'jump', 'steer'], capabilities={'steer': True}, status={'busy': False})

    def drain_events(cursor):
      out = {}
      with owner.opener.open(self.base + f'/api/v1/events?last={cursor}&resume=2', timeout=5) as stream:
        for _ in range(200):
          line = stream.readline()
          if not line:
            break
          text = line.decode('utf-8', 'replace').strip()
          if text.startswith('event:') and text[6:].strip() == 'replay_end':
            break
          if text.startswith('data:'):
            payload = json.loads(text[5:])
            if 'phase' in payload and 'message_id' in payload:
              out.setdefault(payload['message_id'], []).append((payload.get('phase'), payload.get('summary')))
      return out

    # 1. Private DM: m_new is active and reported detail; 1.5s later, delayed m_old Break in
    #    emits its own SSE event WITHOUT shifting /work away from m_new or clearing owner_work_detail.
    before_dm = self.app.events.latest_id()
    m_old = self.api(owner, 'POST', 'messages', {'to': worker.pid, 'body': 'slow dm turn'})['message']['id']
    c_old = self.claim(worker, wait=0)
    self.api(worker, 'POST', f"deliveries/{c_old['lease_id']}/delivered")
    self.api(worker, 'PUT', f'messages/{m_old}/progress', {
      'phase': 'working',
      'summary': 'Running old tool',
      'owner_progress': {'summary': 'Running old tool', 'bullets': [{'state': 'active', 'text': 'old step'}]},
    })
    self.checkin(worker, modes=['queue', 'jump', 'steer'], capabilities={'steer': True},
                 active_message_id=m_old, status={'busy': True})

    st = self.api(owner, 'POST', f'admin/principals/{worker.pid}/steer', {'body': 'new dm break-in'})
    self.assertTrue(st['steer']['did_interrupt'])
    m_new = st['message']['id']
    self.api(worker, 'POST', 'me/steer/ack', {'request_id': st['steer']['request_id'], 'status': 'interrupting'})
    c_new = self.claim(worker, wait=0)
    self.assertEqual(c_new['message']['id'], m_new)
    self.api(worker, 'POST', f"deliveries/{c_new['lease_id']}/delivered")
    self.checkin(worker, modes=['queue', 'jump', 'steer'], capabilities={'steer': True},
                 active_message_id=m_new, status={'busy': True})
    self.api(worker, 'PUT', f'messages/{m_new}/progress', {
      'phase': 'working',
      'summary': 'New DM detail',
      'bullets': [{'state': 'active', 'text': 'New DM step'}],
      'owner_progress': {'summary': 'New DM detail', 'bullets': [{'state': 'active', 'text': 'New DM step'}]},
    })

    # Delayed Break in from m_old arrives 1.5s AFTER m_new reported progress. Its steps already moved to m_new's card
    # when the agent confirmed m_new (Task #463), so the late report is ignored.
    self.clock.advance(1.5)
    bi_old = self.api(worker, 'PUT', f'messages/{m_old}/progress', {
      'phase': 'working',
      'summary': 'Break in',
      'unless_done': True,
      'owner_progress': {'summary': 'Break in', 'bullets': [{'state': 'active', 'text': 'Break in old'}]},
    })
    self.assertIsNone(bi_old.get('progress'))
    work_mid = self.api(owner, 'GET', f'admin/principals/{worker.pid}/work')
    self.assertEqual(work_mid['now']['message_id'], m_new)
    self.assertEqual((work_mid['now']['owner_progress'] or {}).get('summary'), 'New DM detail')

    self.clock.advance(0.1)
    self.api(worker, 'PUT', f'messages/{m_old}/progress', {'phase': 'done'})
    work_after_done = self.api(owner, 'GET', f'admin/principals/{worker.pid}/work')
    self.assertEqual(work_after_done['now']['message_id'], m_new)
    self.assertEqual((work_after_done['now']['owner_progress'] or {}).get('summary'), 'New DM detail')
    self.assertEqual(drain_events(before_dm).get(m_old),
                     [('thinking', None), ('working', 'Running old tool'), ('done', None), ('done', None)])

    # Fast new-turn reply in same conversation cleanly closes superseded m_old (Consul #13983/#13991).
    m_old_fast = self.api(owner, 'POST', 'messages', {'to': worker.pid, 'body': 'fast close old'})['message']['id']
    # Finish m_new first so m_old_fast can run, then interrupt m_old_fast with m_new_fast.
    self.api(worker, 'POST', f'messages/{m_new}/reply', {'body': 'dm new done'})
    cf_old = self.claim(worker, wait=0)
    self.assertEqual(cf_old['message']['id'], m_old_fast)
    self.api(worker, 'POST', f"deliveries/{cf_old['lease_id']}/delivered")
    self.api(worker, 'PUT', f'messages/{m_old_fast}/progress', {'phase': 'working', 'summary': 'Working fast old'})
    self.checkin(worker, modes=['queue', 'jump', 'steer'], capabilities={'steer': True},
                 active_message_id=m_old_fast, status={'busy': True})
    st_fast = self.api(owner, 'POST', f'admin/principals/{worker.pid}/steer', {'body': 'fast reply supersedes'})
    m_new_fast = st_fast['message']['id']
    cf_new = self.claim(worker, wait=0)
    self.assertEqual(cf_new['message']['id'], m_new_fast)
    self.api(worker, 'POST', f"deliveries/{cf_new['lease_id']}/delivered")
    self.checkin(worker, modes=['queue', 'jump', 'steer'], capabilities={'steer': True},
                 active_message_id=m_new_fast, status={'busy': True})
    self.api(worker, 'POST', f'messages/{m_new_fast}/reply', {'body': 'fast reply closes old'})
    self.assertIsNone(self.app.message_view(m_old_fast)['progress'])

    # 2. Priority inversion (#13990 P2-b): guest message m_guest queued earlier (smaller ID),
    #    jumped ahead by m_jump + interrupted by m_steer (> m_guest), then worker picks up m_guest.
    #    Delayed Break in from higher-ID m_jump must NEVER overwrite m_guest's active /work or owner_progress!
    self.clock.advance(2)
    self.checkin(worker, modes=['queue', 'jump', 'steer'], capabilities={'steer': True}, status={'busy': False})
    m_guest = self.api(guest, 'POST', f"conversations/{task['conversation_id']}/messages",
                       {'body': '@t228det queued guest task'})['message']['id']
    m_jump = self.api(owner, 'POST', f"conversations/{task['conversation_id']}/messages",
                      {'body': '@t228det urgent jump task', 'mode': 'jump'})['message']['id']
    self.assertLess(m_guest, m_jump)

    cj = self.claim(worker, wait=0)
    self.assertEqual(cj['message']['id'], m_jump)
    self.api(worker, 'POST', f"deliveries/{cj['lease_id']}/delivered")
    self.api(worker, 'PUT', f'messages/{m_jump}/progress', {
      'phase': 'working',
      'summary': 'Working jump',
      'owner_progress': {'summary': 'Working jump', 'bullets': [{'state': 'active', 'text': 'jump step'}]},
    })
    self.checkin(worker, modes=['queue', 'jump', 'steer'], capabilities={'steer': True},
                 active_message_id=m_jump, status={'busy': True})

    stg = self.api(owner, 'POST', f"conversations/{task['conversation_id']}/messages",
                   {'body': '@t228det urgent steer over jump', 'mode': 'steer'})
    self.assertTrue(stg['message']['steer_interrupted'])
    m_steer = stg['message']['id']
    self.assertGreater(m_steer, m_jump)
    stg_row = self.app.db.one('SELECT request_id FROM agent_steer WHERE message_id=?', (m_steer,))
    self.api(worker, 'POST', 'me/steer/ack', {'request_id': stg_row['request_id'], 'status': 'interrupting'})
    cs = self.claim(worker, wait=0)
    self.assertEqual(cs['message']['id'], m_steer)
    self.api(worker, 'POST', f"deliveries/{cs['lease_id']}/delivered")
    self.checkin(worker, modes=['queue', 'jump', 'steer'], capabilities={'steer': True},
                 active_message_id=m_steer, status={'busy': True})
    self.api(worker, 'POST', f'messages/{m_steer}/reply', {'body': 'steer handled'})

    # Now worker pulls older queued guest message (m_guest < m_jump), even before m_jump settles Break in -> done!
    cg = self.claim(worker, wait=0)
    self.assertEqual(cg['message']['id'], m_guest)
    self.api(worker, 'POST', f"deliveries/{cg['lease_id']}/delivered")
    self.checkin(worker, modes=['queue', 'jump', 'steer'], capabilities={'steer': True},
                 active_message_id=m_guest, status={'busy': True})
    before_g_ev = self.app.events.latest_id()
    self.api(worker, 'PUT', f'messages/{m_guest}/progress', {
      'phase': 'working',
      'summary': 'Inspecting guest task secret',
      'bullets': [{'tag': 'read', 'state': 'active', 'text': 'Read /secret/guest_plan.md'}],
    })

    # Delayed Break in from higher-ID m_jump arrives 1.5s AFTER smaller-ID m_guest!
    self.clock.advance(1.5)
    self.api(worker, 'PUT', f'messages/{m_jump}/progress', {
      'phase': 'working',
      'summary': 'Break in',
      'unless_done': True,
      'owner_progress': {'summary': 'Break in', 'bullets': [{'state': 'active', 'text': 'Break in stale jump'}]},
    })
    w_guest_bi = self.api(owner, 'GET', f'admin/principals/{worker.pid}/work')
    self.assertEqual(w_guest_bi['now']['message_id'], m_guest)
    self.assertEqual(w_guest_bi['now']['progress']['summary'], 'Inspecting guest task secret')
    self.assertEqual((w_guest_bi['now']['owner_progress'] or {}).get('summary'), 'Inspecting guest task secret')

    self.clock.advance(0.1)
    self.api(worker, 'PUT', f'messages/{m_jump}/progress', {'phase': 'done'})
    w_guest_done = self.api(owner, 'GET', f'admin/principals/{worker.pid}/work')
    self.assertEqual(w_guest_done['now']['message_id'], m_guest)
    self.assertEqual(w_guest_done['now']['progress']['summary'], 'Inspecting guest task secret')
    self.assertEqual((w_guest_done['now']['owner_progress'] or {}).get('summary'), 'Inspecting guest task secret')

    # Guest isolation remains intact: never leaks Owner detail or internal Break in label.
    self.assertNotIn('Inspecting guest task secret', json.dumps(self.api(guest, 'GET', f"conversations/{task['conversation_id']}/messages")))
    self.assertNotIn('Inspecting guest task secret', json.dumps(self.api(guest, 'GET', 'board')))
    g_evs = [e for e in self.app.events.since(before_g_ev) if e.get('message_id') in (m_guest, m_jump)]
    self.assertNotIn('Inspecting guest task secret', json.dumps(g_evs))

    self.api(worker, 'POST', f'messages/{m_guest}/reply', {'body': 'guest check done'})

    # 3. Active m_new before its first owner_progress (NULL) + active_message_id NULL monotonic fallback.
    self.clock.advance(2)
    m_pre_old = self.api(owner, 'POST', 'messages', {'to': worker.pid, 'body': 'pre old'})['message']['id']
    cp_old = self.claim(worker, wait=0)
    self.api(worker, 'POST', f"deliveries/{cp_old['lease_id']}/delivered")
    self.api(worker, 'PUT', f'messages/{m_pre_old}/progress', {'phase': 'working', 'summary': 'Old pre'})
    self.checkin(worker, modes=['queue', 'jump', 'steer'], capabilities={'steer': True},
                 active_message_id=m_pre_old, status={'busy': True})
    st_pre = self.api(owner, 'POST', f'admin/principals/{worker.pid}/steer', {'body': 'pre new'})
    m_pre_new = st_pre['message']['id']
    cp_new = self.claim(worker, wait=0)
    self.api(worker, 'POST', f"deliveries/{cp_new['lease_id']}/delivered")
    self.checkin(worker, modes=['queue', 'jump', 'steer'], capabilities={'steer': True},
                 active_message_id=m_pre_new, status={'busy': True})
    # m_pre_new has checked in as active_message_id before sending any working progress; delayed m_pre_old Break in is ignored.
    self.api(worker, 'PUT', f'messages/{m_pre_old}/progress', {
      'phase': 'working', 'summary': 'Break in', 'unless_done': True,
      'owner_progress': {'summary': 'Break in', 'bullets': [{'state': 'active', 'text': 'Stale old'}]},
    })
    owd_pre = self.app.db.one('SELECT active_message_id, owner_progress_message_id FROM owner_work_detail WHERE principal_id=?',
                              (worker.pid,))
    self.assertEqual((owd_pre['active_message_id'], owd_pre['owner_progress_message_id']), (m_pre_new, None))

    # Clear active_message_id -> fallback preserves monotonic owner_progress_message_id.
    self.api(worker, 'PUT', f'messages/{m_pre_new}/progress', {
      'phase': 'working', 'summary': 'New active detail',
      'owner_progress': {'summary': 'New active detail', 'bullets': [{'state': 'active', 'text': 'New step'}]},
    })
    self.checkin(worker, modes=['queue', 'jump', 'steer'], capabilities={'steer': True}, status={'busy': True})
    self.clock.advance(1.5)
    self.api(worker, 'PUT', f'messages/{m_pre_old}/progress', {
      'phase': 'working', 'summary': 'Break in', 'unless_done': True,
      'owner_progress': {'summary': 'Break in', 'bullets': [{'state': 'active', 'text': 'Stale old 2'}]},
    })
    owd_fallback = self.app.db.one('SELECT owner_progress_message_id, owner_progress_summary FROM owner_work_detail WHERE principal_id=?',
                                   (worker.pid,))
    self.assertEqual((owd_fallback['owner_progress_message_id'], owd_fallback['owner_progress_summary']),
                     (m_pre_new, 'New active detail'))
    self.api(worker, 'PUT', f'messages/{m_pre_old}/progress', {'phase': 'done'})
    self.api(worker, 'POST', f'messages/{m_pre_new}/reply', {'body': 'done pre'})


if __name__ == '__main__':
  unittest.main()
