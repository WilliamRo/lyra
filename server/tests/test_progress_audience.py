"""Visibility changes after a delivery was claimed must apply to writes and history."""

import json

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
    mid = send_claim(owner, path, 'private')  # Pending invite cannot read the conversation.
    route = f'messages/{mid}/progress'
    self.assertEqual(self.api(worker, 'PUT', route, packet)['progress_audience'], 'private')
    self.checkin(worker, status={'busy':True,'activity':{'state':'busy','turn_started_at':self.clock()}})
    self.assertIn('private detail', str(self.api(owner, 'GET', path)))
    guest = Client(self.base)
    person = self.api(guest, 'POST', 'auth/guest/signup', {'code':code,'username':'aud-guest','password':PASSWORD})['user']
    settings = f"admin/guests/{person['principal_id']}"
    # The stored row is still rich. Both audience projections must already be safe.
    self.assertIn('private detail', self.app.db.one('SELECT bullets FROM delivery_progress WHERE message_id=?',(mid,))[0])
    self.assertEqual(self.api(owner, 'GET', path)['messages'][-1]['progress']['bullets'], coarse)
    self.assertNotIn('progress', self.api(guest, 'GET', path)['messages'][-1])
    for surface in ('board','projects'):
      data = self.api(guest, 'GET', surface)
      self.assertEqual(data['projects'][0]['tasks'][0]['now'][0]['summary'], 'Working')
      self.assertNotIn('private summary', json.dumps(data))
    self.assertEqual(self.app.guest_task_now({'id':person['principal_id']})[task['id']][0]['summary'], 'Working')
    # Pre-fanout databases can contain progress in the single-recipient table.
    with self.app.db.tx() as c:
      c.execute('INSERT OR REPLACE INTO message_progress VALUES (?,?,?,?,?)',
                (mid,'working','private summary',json.dumps(packet['bullets']),self.clock()))
    self.assertEqual(self.api(owner, 'GET', path)['messages'][-1]['progress']['bullets'], coarse)
    reply = self.api(worker, 'PUT', route, packet)
    self.assertEqual((reply['progress_audience'],reply['progress']['summary'],reply['progress']['bullets']),
                     ('coarse','Working',coarse))
    self.assertNotIn('private', str(tuple(self.app.db.one('SELECT summary,bullets FROM delivery_progress WHERE message_id=?',(mid,)))))
    send_claim(owner, path, 'coarse')
    send_claim(peer, project_path, 'private')  # Direct task grant does not share the project chat.
    self.api(owner, 'PATCH', settings, {'project_ids':[project['id']], 'task_ids':[]})
    send_claim(peer, project_path, 'coarse')
    send_claim(peer, path, 'coarse')
    queued = self.api(guest, 'POST', path, {'body':'@aud-worker check'})['message']['id']
    self.api(owner, 'DELETE', settings)
    lease = self.claim(worker)
    self.assertEqual((lease['message']['id'],lease['message']['progress_audience']), (queued,'coarse'))
    self.api(worker, 'POST', f"deliveries/{lease['lease_id']}/delivered")
    self.assertEqual(self.api(worker, 'PUT', f'messages/{queued}/progress', packet)['progress_audience'], 'coarse')
    send_claim(owner, path, 'private')
