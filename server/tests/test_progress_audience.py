"""Visibility changes after a delivery was claimed must apply to writes and history."""

import json

from lyra_server.progress import coarse_progress
from test_server import Client, PASSWORD, ServerCase


class ProgressAudienceTests(ServerCase):
  def test_live_and_historical_rows_follow_current_grants(self):
    owner = self.owner()
    worker, peer = (self.agent(owner, name) for name in ('aud-worker', 'aud-peer'))
    project = self.api(owner, 'POST', 'projects', {'name':'Visibility', 'member_ids':[worker.pid, peer.pid]})['project']
    task = self.api(owner, 'POST', f"projects/{project['id']}/tasks", {
        'title':'Inspect', 'assignee_ids':[worker.pid, peer.pid]})['task']
    path = f"conversations/{task['conversation_id']}/messages"
    packet = {'phase':'working', 'summary':'private summary',
              'bullets':[{'tag':'private-tool','state':'active','text':'private detail'}]}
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
    code = self.api(owner, 'POST', 'admin/guests/invites', {'label':'Guest','task_ids':[task['id']]})['code']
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
    # non-owner agents get coarse; Guests get NO progress on messages, ONLY 'Working' on board/projects/task_now,
    # and ZERO message_progress on SSE.
    self.assertIn('private detail', self.app.db.one('SELECT bullets FROM delivery_progress WHERE message_id=?',(mid,))[0])
    owner_msg = self.api(owner, 'GET', path)['messages'][-1]['progress']
    self.assertEqual((owner_msg['summary'], owner_msg['bullets']), ('private summary', packet['bullets']))
    peer_msg = self.api(peer, 'GET', path)['messages'][-1]['progress']
    self.assertEqual((peer_msg['summary'], peer_msg['bullets']), ('Working', coarse))
    self.assertNotIn('private', json.dumps(peer_msg))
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
    self.assertEqual((peer_legacy['summary'], peer_legacy['bullets']), ('Working', coarse))
    self.assertNotIn('progress', self.api(guest, 'GET', path)['messages'][-1])

    # Subsequent PUT /progress on an owner turn stays 'private' for host, rich in Owner SSE, ZERO in Guest SSE.
    before_ev = self.app.events.latest_id()
    self.clock.advance(3)
    reply = self.api(worker, 'PUT', route, packet)
    self.assertEqual((reply['progress_audience'], reply['progress']['summary'], reply['progress']['bullets']),
                     ('private', 'private summary', packet['bullets']))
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
    self.assertEqual(self.api(peer, 'GET', f'comments/{tid}')['messages'][-1]['progress']['bullets'], coarse)
    self.assertNotIn('progress', self.api(guest, 'GET', f'comments/{tid}')['messages'][-1])

    # Owner & agent turns on shared project/task always claim with 'private'; guest turns stay strictly 'coarse'.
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
    self.assertNotIn('private', str(tuple(self.app.db.one('SELECT summary,bullets FROM delivery_progress WHERE message_id=?',(queued,)))))
    self.assertEqual(self.api(owner, 'GET', path)['messages'][-1]['progress']['bullets'], coarse)
    self.assertEqual(coarse_progress('working', packet['bullets']), ('Working', coarse))
    send_claim(owner, path, 'private')
