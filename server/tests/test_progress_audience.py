"""Visibility changes after a delivery was claimed must apply to writes and history."""

import json
import unittest
import urllib.error

from lyra_server.progress import (
  MAX_BULLET_SUMMARY, clean_bullet_summary, coarse_progress, strip_owner_bullet_fields,
)
from test_server import Client, PASSWORD, ServerCase


class BulletSummaryCapTests(unittest.TestCase):
  """Task #257 B1: the owner-only intent summary keeps up to 240 characters."""

  def test_cap_is_240(self):
    self.assertEqual(MAX_BULLET_SUMMARY, 240)

  def test_200_char_summary_survives_intact(self):
    raw = 'Check ' + 'w' * 194
    self.assertEqual(len(raw), 200)
    self.assertEqual(clean_bullet_summary(raw), raw)

  def test_240_char_summary_is_not_clipped(self):
    raw = 'a' * 240
    self.assertEqual(clean_bullet_summary(raw), raw)

  def test_longer_summary_clips_cleanly_at_240_with_ellipsis(self):
    for extra in (1, 60):
      out = clean_bullet_summary('b' * (240 + extra))
      self.assertEqual(out, 'b' * 239 + '…')
      self.assertEqual(len(out), 240)
    # A trailing space at the cut is trimmed, so the ellipsis never follows whitespace.
    out = clean_bullet_summary('c' * 238 + ' ' + 'd' * 30)
    self.assertEqual(out, 'c' * 238 + '…')

  def test_whitespace_is_normalized_before_the_cap(self):
    raw = 'Read\r\n\t' + 'x' * 5 + '   ' + 'y' * 5
    self.assertEqual(clean_bullet_summary(raw), 'Read ' + 'x' * 5 + ' ' + 'y' * 5)
    # Control characters and runs of whitespace do not count against the cap.
    padded = ('z' * 100 + '\n\t  ' + 'z' * 100 + '\x07\x00 ' + 'z' * 30)
    self.assertEqual(clean_bullet_summary(padded), 'z' * 100 + ' ' + 'z' * 100 + ' ' + 'z' * 30)

  def test_empty_and_wrong_types_keep_their_contract(self):
    self.assertIsNone(clean_bullet_summary(None))
    self.assertIsNone(clean_bullet_summary(' \n\t\x07 '))
    self.assertIs(clean_bullet_summary(123), False)
    self.assertIs(clean_bullet_summary(['x']), False)


class ProgressAudienceTests(ServerCase):
  def test_live_and_historical_rows_follow_current_grants(self):
    owner = self.owner()
    worker, peer = (self.agent(owner, name) for name in ('aud-worker', 'aud-peer'))
    project = self.api(owner, 'POST', 'projects', {'name':'Visibility', 'member_ids':[worker.pid, peer.pid]})['project']
    task = self.api(owner, 'POST', f"projects/{project['id']}/tasks", {
        'title':'Inspect', 'assignee_ids':[worker.pid, peer.pid]})['task']
    path = f"conversations/{task['conversation_id']}/messages"
    packet = {'phase':'working', 'summary':'private summary',
              'bullets':[{'tag':'private-tool','state':'active','text':'private detail',
                          'summary':'owner intent sentinel', 'full_text':'owner command sentinel'}]}
    coarse = [{'state':'active','text':'Used a tool'}]

    def send_claim(sender, route, visibility):
      mid = self.api(sender, 'POST', route, {'body':'@aud-worker inspect'})['message']['id']
      claim = self.claim(worker)
      self.assertEqual((claim['message']['id'], claim['message']['progress_audience']), (mid, visibility))
      self.api(worker, 'POST', f"deliveries/{claim['lease_id']}/delivered")
      return mid

    dm = self.api(owner, 'POST', 'messages', {'to':worker.pid,'body':'Inspect'})['message']['id']
    claim = self.claim(worker)
    self.assertEqual((claim['message']['id'], claim['message']['progress_audience']), (dm,'private'))
    self.api(worker, 'POST', f"deliveries/{claim['lease_id']}/delivered")
    project_path = f"conversations/{project['conversation_id']}/messages"
    send_claim(peer, project_path, 'private')
    code = self.api(owner, 'POST', 'admin/guests/invites', {
      'label': 'Guest', 'task_ids': [task['id']], 'can_message_agents': True,
    })['code']
    mid = send_claim(owner, path, 'private')
    route = f'messages/{mid}/progress'
    self.assertEqual(self.api(worker, 'PUT', route, packet)['progress_audience'], 'private')
    self.checkin(worker, status={'busy':True,'activity':{'state':'busy','turn_started_at':self.clock()}})
    self.assertIn('private detail', str(self.api(owner, 'GET', path)))
    guest = Client(self.base)
    person = self.api(guest, 'POST', 'auth/guest/signup', {'code':code,'username':'aud-guest','password':PASSWORD})['user']
    guest_row = {'id': person['principal_id']}
    settings = f"admin/guests/{person['principal_id']}"

    # Owner sees rich summary & bullets directly on guest-shared chat for owner/agent turns;
    # peers see ordinary fields. Guests get NO progress on messages, ONLY 'Working' on board/projects/task_now,
    # and ZERO message_progress on SSE.
    self.assertIn('private detail', self.app.db.one('SELECT bullets FROM delivery_progress WHERE message_id=?',(mid,))[0])
    owner_msg = self.api(owner, 'GET', path)['messages'][-1]['progress']
    self.assertEqual((owner_msg['summary'], owner_msg['bullets']), ('private summary', packet['bullets']))
    peer_msg = self.api(peer, 'GET', path)['messages'][-1]['progress']
    peer_bullets = strip_owner_bullet_fields(packet['bullets'])
    self.assertEqual((peer_msg['summary'], peer_msg['bullets']), ('private summary', peer_bullets))
    self.assertNotIn('sentinel', json.dumps(peer_msg))
    self.assertNotIn('progress', self.api(guest, 'GET', path)['messages'][-1])
    for surface in ('board','projects'):
      data = self.api(guest, 'GET', surface)
      self.assertEqual(data['projects'][0]['tasks'][0]['now'][0]['summary'], 'Working')
      self.assertNotIn('private summary', json.dumps(data))
      self.assertNotIn('private detail', json.dumps(data))
    self.assertEqual(self.app.guest_task_now(guest_row)[task['id']][0]['summary'], 'Working')

    # Pre-fanout databases can contain progress in the single-recipient table; viewer isolation holds identically.
    with self.app.db.tx() as c:
      c.execute('INSERT OR REPLACE INTO message_progress VALUES (?,?,?,?,?)',
                (mid,'working','private summary',json.dumps(packet['bullets']),self.clock()))
    owner_legacy = self.api(owner, 'GET', path)['messages'][-1]['progress']
    self.assertEqual((owner_legacy['summary'], owner_legacy['bullets']), ('private summary', packet['bullets']))
    peer_legacy = self.api(peer, 'GET', path)['messages'][-1]['progress']
    self.assertEqual((peer_legacy['summary'], peer_legacy['bullets']), ('private summary', peer_bullets))
    self.assertNotIn('progress', self.api(guest, 'GET', path)['messages'][-1])

    # Repeated identical PUT /progress refreshes updated_at without duplicating message_progress events;
    # changing content stays 'private' for host, rich in Owner SSE, ZERO in Guest SSE.
    prev_ts = self.app.db.one('SELECT updated_at FROM delivery_progress WHERE message_id=?', (mid,))[0]
    before_dup_ev = self.app.events.latest_id()
    self.clock.advance(3)
    self.api(worker, 'PUT', route, packet)
    self.assertGreater(self.app.db.one('SELECT updated_at FROM delivery_progress WHERE message_id=?', (mid,))[0], prev_ts)
    self.assertEqual([e for e in self.app.events.since(before_dup_ev) if e['type'] == 'message_progress'], [])

    before_ev = self.app.events.latest_id()
    self.clock.advance(3)
    packet_v2 = {
      'phase': 'working', 'summary': 'private summary v2',
      'bullets': [{'tag': 'private-tool', 'state': 'active', 'text': 'private detail', 'full_text': 'private\ndetail full', 'summary': 'owner intent sentinel'}],
    }
    reply = self.api(worker, 'PUT', route, packet_v2)
    self.assertEqual((reply['progress_audience'], reply['progress']['summary'], reply['progress']['bullets']),
                     ('private', 'private summary v2', packet_v2['bullets']))
    prog_evs = [e for e in self.app.events.since(before_ev) if e['type'] == 'message_progress']
    self.assertEqual(len(prog_evs), 1)
    self.assertFalse(self.app.guest_event_visible(guest_row, prog_evs[0]))
    self.assertEqual(self.app.guest_event_updates(guest_row, prog_evs[0]), [])
    self.api(owner, 'POST', path, {'body': 'Guest visible ping'})
    with guest.opener.open(self.base + f'/api/v1/events?last={before_ev}', timeout=5) as gstream:
      seen = []
      for _ in range(30):
        line = gstream.readline()
        if not line:
          break
        seen.append(line.decode('utf-8', 'replace'))
        if 'event: message\n' in seen[-4:] and line == b'\n':
          break
    joined_guest_sse = ''.join(seen)
    self.assertNotIn('message_progress', joined_guest_sse)
    self.assertNotIn('private summary', joined_guest_sse)
    self.assertNotIn('private detail', joined_guest_sse)
    self.assertNotIn('full_text', joined_guest_sse)

    # Attach before the next write for live delivery, then reconnect from the same cursor for replay.
    # The visible checkpoint bounds both negative guest assertions without a timeout.
    cursor = self.app.events.latest_id()
    url = self.base + f'/api/v1/events?last={cursor}&resume=2'

    def through(stream, event):
      lines = []
      for _ in range(120):
        line = stream.readline().decode('utf-8')
        self.assertTrue(line, 'SSE ended before checkpoint')
        lines.append(line)
        if line == '\n' and any(x == f'event: {event}\n' for x in lines[-4:]):
          return ''.join(lines)
      self.fail(f'missing {event} in SSE stream')

    def check_views(owner_stream, guest_stream):
      visible = through(owner_stream, 'message_progress')
      self.assertIn('owner intent sentinel', visible)
      self.assertIn('owner command sentinel', visible)
      safe = through(guest_stream, 'message')
      for field in ('message_progress', 'full_text', 'owner intent sentinel', 'owner command sentinel'):
        self.assertNotIn(field, safe)

    with owner.opener.open(url, timeout=5) as os_live, guest.opener.open(url, timeout=5) as gs_live:
      for stream in (os_live, gs_live):
        through(stream, 'replay_end')
      self.clock.advance(3)
      self.api(worker, 'PUT', route, packet)
      self.api(owner, 'POST', path, {'body': 'Stream checkpoint'})
      check_views(os_live, gs_live)
    with owner.opener.open(url, timeout=5) as os_replay, guest.opener.open(url, timeout=5) as gs_replay:
      check_views(os_replay, gs_replay)

    # Comment threads on guest-shared tasks follow the same strict viewer isolation.
    thread_res = self.api(owner, 'POST', f'messages/{mid}/comments', {
      'body': '@aud-worker check inline thread', 'quote_text': 'inspect', 'anchor_kind': 'body',
    })
    tid = thread_res['thread']['id']
    cmid = thread_res['message']['id']
    c_claim = None
    for _ in range(5):
      cand = self.claim(worker)
      self.api(worker, 'POST', f"deliveries/{cand['lease_id']}/delivered")
      if cand['message']['id'] == cmid:
        c_claim = cand
        break
    self.assertIsNotNone(c_claim)
    self.assertEqual((c_claim['message']['id'], c_claim['message']['progress_audience']), (cmid, 'private'))
    self.api(worker, 'PUT', f'messages/{cmid}/progress', packet)
    self.assertEqual(self.api(owner, 'GET', f'comments/{tid}')['messages'][-1]['progress']['bullets'], packet['bullets'])
    self.assertEqual(self.api(peer, 'GET', f'comments/{tid}')['messages'][-1]['progress']['bullets'], peer_bullets)
    self.assertNotIn('progress', self.api(guest, 'GET', f'comments/{tid}')['messages'][-1])

    # Owner & agent turns on shared project/task always claim with 'private'; guest turns still request a coarse packet from the connector.
    send_claim(owner, path, 'private')
    send_claim(peer, project_path, 'private')
    self.api(owner, 'PATCH', settings, {'project_ids':[project['id']], 'task_ids':[]})
    send_claim(peer, project_path, 'private')
    send_claim(peer, path, 'private')
    queued = self.api(guest, 'POST', path, {'body':'@aud-worker check'})['message']['id']
    self.api(owner, 'DELETE', settings)
    lease = self.claim(worker)
    self.assertEqual((lease['message']['id'],lease['message']['progress_audience']), (queued,'coarse'))
    self.api(worker, 'POST', f"deliveries/{lease['lease_id']}/delivered")
    self.assertEqual(self.api(worker, 'PUT', f'messages/{queued}/progress', packet)['progress_audience'], 'coarse')
    self.assertIn('private', str(tuple(self.app.db.one('SELECT summary,bullets FROM delivery_progress WHERE message_id=?',(queued,)))))
    self.assertEqual(self.api(owner, 'GET', path)['messages'][-1]['progress']['bullets'], packet['bullets'])
    self.assertEqual(coarse_progress('working', packet['bullets']), ('Working', coarse))
    send_claim(owner, path, 'private')

  def test_full_text_validation_budget_and_non_owner_isolation(self):
    owner = self.owner()
    worker, peer = (self.agent(owner, name) for name in ('ft-worker', 'ft-peer'))
    priv_proj = self.api(owner, 'POST', 'projects', {'name': 'FTPriv', 'member_ids': [worker.pid, peer.pid]})['project']
    priv_task = self.api(owner, 'POST', f"projects/{priv_proj['id']}/tasks",
                         {'title': 'FTTask', 'assignee_ids': [worker.pid, peer.pid]})['task']
    priv_path = f"conversations/{priv_task['conversation_id']}/messages"
    mid = self.api(owner, 'POST', priv_path, {'body': '@ft-worker inspect'})['message']['id']
    c1 = self.claim(worker)
    self.api(worker, 'POST', f"deliveries/{c1['lease_id']}/delivered")

    # 1. Invalid non-string full_text or summary -> 422; omitted / None / empty / control-only / equal-to-text -> omitted;
    #    summary normalized single-line & clipped at 240 with '…'; full_text >2000 clipped with '…'; >8000 packet total capped.
    self.api(worker, 'PUT', f'messages/{mid}/progress', {
      'phase': 'working',
      'bullets': [{'state': 'active', 'text': 'cmd', 'full_text': 123}],
    }, 422)
    self.api(worker, 'PUT', f'messages/{mid}/progress', {
      'phase': 'working',
      'bullets': [{'state': 'active', 'text': 'cmd', 'full_text': ['bad']}],
    }, 422)
    self.api(worker, 'PUT', f'messages/{mid}/progress', {
      'phase': 'working',
      'bullets': [{'state': 'active', 'text': 'cmd', 'summary': 123}],
    }, 422)

    long_script = 'echo\t1\x00\x07\x1b\x7f\n' + 'x' * 2200
    long_summary = 'Verify\r\n\tbuild\x07 ' + 's' * 250
    bullets_in = [
      {'tag': 'bash', 'state': 'done', 'text': 'step0 ' + 'a' * 190 + '…', 'full_text': 'step0 ' + 'a' * 1850,
       'summary': 'Check\tfirst\nstep'},
      {'tag': 'bash', 'state': 'done', 'text': 'step1 ' + 'b' * 190 + '…', 'full_text': 'step1 ' + 'b' * 1850},
      {'tag': 'bash', 'state': 'done', 'text': 'step2 ' + 'c' * 190 + '…', 'full_text': 'step2 ' + 'c' * 1850},
      {'tag': 'bash', 'state': 'done', 'text': 'step3 ' + 'd' * 190 + '…', 'full_text': 'step3 ' + 'd' * 1850},
      {'tag': 'bash', 'state': 'active', 'text': 'step4', 'full_text': long_script, 'summary': long_summary},
      {'tag': 'git', 'state': 'done', 'text': 'git status', 'full_text': 'git status', 'summary': '\x00\x07 \n\t'},
      {'tag': 'git', 'state': 'done', 'text': 'git diff', 'full_text': '\x00\x07   \n', 'summary': None},
      {'tag': 'read', 'state': 'done', 'text': 'README.md', 'full_text': None},
      {'tag': 'bash', 'state': 'done', 'text': 'step8', 'summary': 'k' * 200},
      {'tag': 'bash', 'state': 'done', 'text': 'step9', 'summary': 'm' * 241},
    ]
    before_ev = self.app.events.latest_id()
    res = self.api(worker, 'PUT', f'messages/{mid}/progress', {
      'phase': 'working', 'summary': 'Running steps', 'bullets': bullets_in,
    })
    saved = res['progress']['bullets']
    self.assertLessEqual(len(saved[4]['full_text']), 2000)
    self.assertTrue(saved[4]['full_text'].endswith('…'))
    self.assertIn('\n', saved[4]['full_text'])
    self.assertIn('\t', saved[4]['full_text'])
    for bad in ('\x00', '\x07', '\x1b', '\x7f'):
      self.assertNotIn(bad, saved[4]['full_text'])
    self.assertEqual(saved[0]['summary'], 'Check first step')
    self.assertEqual(len(saved[4]['summary']), 240)
    self.assertEqual(saved[4]['summary'], 'Verify build ' + 's' * 226 + '…')
    self.assertNotIn('\n', saved[4]['summary'])
    self.assertNotIn('summary', saved[5])
    self.assertNotIn('summary', saved[6])
    self.assertEqual(saved[8]['summary'], 'k' * 200)
    self.assertEqual(saved[9]['summary'], 'm' * 239 + '…')
    total_ft = sum(len(b.get('full_text', '')) for b in saved)
    self.assertLessEqual(total_ft, 8000)
    self.assertIn('full_text', saved[4])
    self.assertIn('full_text', saved[3])
    self.assertNotIn('full_text', saved[0])
    self.assertNotIn('full_text', saved[5])
    self.assertNotIn('full_text', saved[6])
    self.assertNotIn('full_text', saved[7])

    # 2. Owner GET + SSE include summary + full_text; Peer GET + coarse_progress + strip_owner_bullet_fields strip BOTH;
    #    agents cannot subscribe to BROWSER /api/v1/events (401).
    owner_buls = self.api(owner, 'GET', priv_path)['messages'][-1]['progress']['bullets']
    peer_buls = self.api(peer, 'GET', priv_path)['messages'][-1]['progress']['bullets']
    self.assertIn('full_text', owner_buls[4])
    self.assertIn('summary', owner_buls[4])
    self.assertTrue(all('full_text' not in b and 'summary' not in b for b in peer_buls))

    with self.assertRaises(urllib.error.HTTPError) as exc:
      peer.opener.open(self.base + f'/api/v1/events?last={before_ev}&resume=2', timeout=5)
    self.assertEqual(exc.exception.code, 401)
    stripped_buls = strip_owner_bullet_fields(owner_buls)
    self.assertTrue(all('full_text' not in b and 'summary' not in b for b in stripped_buls))

    with owner.opener.open(self.base + f'/api/v1/events?last={before_ev}&resume=2', timeout=5) as ostream:
      owner_sse = []
      for _ in range(40):
        line = ostream.readline().decode('utf-8', 'replace')
        if not line or 'event: replay_end' in line:
          break
        owner_sse.append(line)
    joined_owner_sse = ''.join(owner_sse)
    self.assertIn('full_text', joined_owner_sse)
    self.assertIn('Check first step', joined_owner_sse)

    # 3. coarse_progress strips both summary and full_text too.
    _, coarse_out = coarse_progress('working', saved)
    self.assertTrue(all('full_text' not in b and 'summary' not in b for b in coarse_out))

    # 4. End-to-end provider event -> Server progress: owner-only intent never leaks into top-level summary or Peer view.
    from pathlib import Path
    import sys
    leg_dir = str(Path(__file__).resolve().parents[2] / 'connectors' / 'legatus' / 'scripts')
    if leg_dir not in sys.path:
      sys.path.insert(0, leg_dir)
    from legatuslib.events import Summary, normalize

    summ = Summary(audience='private', tagged=True)
    for ev in normalize({'sessionUpdate': 'tool_call', 'toolCallId': 'p1', 'kind': 'execute',
                         'rawInput': {'command': 'git status --short', 'description': 'Verify release notes'}},
                        Path.cwd(), steps=summ.steps):
      summ.consume(ev)
    pkt = summ.steps.packet(tagged=True)
    self.assertEqual(pkt['summary'], 'Working')
    self.assertEqual(pkt['bullets'][0]['summary'], 'Verify release notes')
    mid2 = self.api(owner, 'POST', priv_path, {'body': '@ft-worker e2e event'})['message']['id']
    c2 = self.claim(worker)
    self.api(worker, 'POST', f"deliveries/{c2['lease_id']}/delivered")
    self.api(worker, 'PUT', f'messages/{mid2}/progress', pkt)
    owner_prog2 = self.api(owner, 'GET', priv_path)['messages'][-1]['progress']
    peer_prog2 = self.api(peer, 'GET', priv_path)['messages'][-1]['progress']
    self.assertEqual(owner_prog2['summary'], 'Working')
    self.assertEqual(owner_prog2['bullets'][0]['summary'], 'Verify release notes')
    self.assertEqual(peer_prog2['summary'], 'Working')
    self.assertNotIn('Verify release notes', json.dumps(peer_prog2))
