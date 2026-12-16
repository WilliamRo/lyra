# =============================================================================
# test_integration.py: Real server + real lyra-link connector code, no Claude.
# =============================================================================

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest

HERE = Path(__file__).resolve()
CANDIDATE_CONNECTORS = [
  HERE.parents[2] / 'connectors' / 'lyra-link' / 'scripts',
]
if len(HERE.parents) > 4:
  CANDIDATE_CONNECTORS.append(HERE.parents[4] / '.claude' / 'skills' / 'lyra-link' / 'scripts')
CONNECTOR = next((p for p in CANDIDATE_CONNECTORS if p.is_dir()), CANDIDATE_CONNECTORS[0])
sys.path.insert(0, str(HERE.parent))
if CONNECTOR.is_dir():
  sys.path.insert(0, str(CONNECTOR))

from test_server import ServerCase  # noqa: E402

try:
  from lyralib import daemon, echo, link, model_adapter, store, stream  # noqa: E402
  from lyralib.client import Client  # noqa: E402
except ImportError:  # connector not present next to this checkout
  link = None


@unittest.skipIf(link is None, 'lyra-link connector not found')
class ConnectorRoundTrip(ServerCase):

  def setUp(self):
    self.state = tempfile.mkdtemp(prefix='lyra-link-int-', dir=os.environ.get('LYRA_TEST_TMP'))
    os.environ['LYRA_LINK_STATE_DIR'] = self.state

  def tearDown(self):
    os.environ.pop('LYRA_LINK_STATE_DIR', None)

  def test_consul_directive_waits_for_turn_end_and_a_cancelled_directive_never_runs(self):
    owner = self.owner()
    operator = self.agent(owner, 'switch-operator')
    other = self.agent(owner, 'switch-other')
    target = self.agent(owner, 'switch-target', checkin=False)
    for consul in (operator, other):
      self.assertEqual(owner.call('POST', '/api/v1/senate/consuls', {'principal_id': consul.pid})[0], 200)
      self.addCleanup(owner.call, 'DELETE', f'/api/v1/senate/consuls/{consul.pid}')
    target_client = Client(self.base, target.token)
    path = f'/api/v1/consul/agents/{target.pid}/model-config'
    catalog = {'hot_switch': True, 'models': [{'id': 'a', 'efforts': ['low']}, {'id': 'b', 'efforts': ['high']}]}
    catalog_path = Path(self.state) / 'catalog.json'
    catalog_path.write_text(json.dumps(catalog), encoding='utf-8')
    settings = Path(self.state) / 'disposable-settings.json'
    settings.write_text('["a", "low"]', encoding='utf-8')
    hook = ('import json, os, sys\nfrom pathlib import Path\n'
            'pair = [os.environ["LYRA_DESIRED_MODEL"], os.environ["LYRA_DESIRED_EFFORT"]]\n'
            'Path(sys.argv[1]).write_text(json.dumps(pair), encoding="utf-8")')
    control = model_adapter.ModelControl(target.handle, {'catalog_file': str(catalog_path),
                                         'switch_cmd': [sys.executable, '-B', '-c', hook, str(settings)]})

    def checkin(busy):
      model, effort = json.loads(settings.read_text(encoding='utf-8'))
      report = {'busy': busy, 'model': model, 'effort': effort}
      payload = control.decorate({'instance_id': 'switch-target-test', 'modes': ['queue'], 'status': report})
      response = target_client.checkin(payload)
      control.after_checkin(target_client, response, busy, 'model_catalog' in payload, reported=report)
      return response

    checkin(True)
    self.assertEqual(operator.call('PUT', path, {'model': 'a', 'effort': 'low'})[0], 200)
    inspected = operator.call('GET', path)[1]['model_config']['request_id']
    status, response = other.call('PUT', path, {'model': 'b', 'effort': 'high'})
    self.assertEqual((status, response['model_config']['status']), (200, 'pending_turn_end'))
    status, conflict = operator.call('DELETE', path + '?expected_request_id=' + inspected)
    self.assertEqual((status, conflict['error'], conflict['model_config']),
                     (409, 'model_config_changed', response['model_config']))
    checkin(True)
    self.assertEqual(json.loads(settings.read_text(encoding='utf-8')), ['a', 'low'])
    checkin(False)
    self.assertEqual(json.loads(settings.read_text(encoding='utf-8')), ['b', 'high'])
    checkin(True)
    applied = operator.call('GET', path)[1]['model_config']
    self.assertEqual((applied['status'], applied['applied_model'], applied['applied_effort']), ('applied', 'b', 'high'))
    self.assertEqual(operator.call('PUT', path, {'model': 'b', 'effort': 'high'})[0], 200)
    inspected = operator.call('GET', path)[1]['model_config']['request_id']
    self.assertEqual(other.call('PUT', path, {'model': 'a', 'effort': 'low'})[0], 200)
    stale = checkin(True)
    status, conflict = operator.call('DELETE', path + '?expected_request_id=' + inspected)
    self.assertEqual((status, conflict['error']), (409, 'model_config_changed'))
    current = conflict['model_config']['request_id']
    status, cancelled = operator.call('DELETE', path + '?expected_request_id=' + current)
    self.assertEqual((status, cancelled['model_config']['request_id'], cancelled['model_config']['status']),
                     (200, current, 'cancelled'))
    # A connector that already read the pending request must also honor the cancellation.
    control.after_checkin(target_client, stale, False, False)
    checkin(False)
    self.assertEqual(json.loads(settings.read_text(encoding='utf-8')), ['b', 'high'])

  def test_my_roles_cli_passes_through_consul_role_and_visible_charters(self):
    owner = self.owner()
    agent = self.agent(owner, 'role-cli')
    self.api(owner, 'POST', 'senate/consuls', {'principal_id': agent.pid})
    self.addCleanup(owner.call, 'DELETE', f'/api/v1/senate/consuls/{agent.pid}')
    store.write_json(store.config_path(agent.handle), {'server_url': self.base})
    store.write_json(store.creds_path(agent.handle), {'token': agent.token})
    result = subprocess.run([sys.executable, '-B', str(CONNECTOR / 'lyra_link.py'), 'my-roles', agent.handle],
                            capture_output=True, text=True, timeout=15)
    self.assertEqual(result.returncode, 0, result.stderr)
    roles = json.loads(result.stdout)
    self.assertEqual(roles, self.api(agent, 'GET', 'me/roles'))
    self.assertEqual(roles['current_role'], 'consul')
    self.assertEqual(roles['effective_roles'], ['member', 'senator', 'consul'])
    self.assertEqual(roles['charter_tiers'], ['senator'])

  def test_connector_prints_group_dump_hint_verbatim(self):
    owner = self.owner()
    _, invite = owner.call('POST', '/api/v1/admin/invites', {'display_name':'Guard','handle':'guard-cli'})
    joined = link.join('guard-cli', self.base, invite['code'], script=__file__, link_session=False)
    project = owner.call('POST', '/api/v1/projects', {'name':'CLI errors',
                         'member_ids':[joined['principal']['id']]})[1]['project']
    path = f"/api/v1/conversations/{project['conversation_id']}/messages"
    mid = owner.call('POST', path, {'body':'Send a short summary.'})[1]['message']['id']
    run = subprocess.run([sys.executable, '-B', str(CONNECTOR / 'lyra_link.py'), 'reply', 'guard-cli',
                          '--to', str(mid), '--stdin'], input='G'*2000, capture_output=True, text=True)
    self.assertEqual(run.returncode, 1)
    self.assertEqual(json.loads(run.stdout), {'status':422, 'error':'dump_in_group_chat',
      'message':'Attach bundles or patches as files in a direct message; post only the commit, SHA-256 and test results here.'})

  def test_avatar_cli_standalone_and_legatus_marker(self):
    owner = self.owner()
    invite = self.api(owner, 'POST', 'admin/invites', {'handle': 'portrait'})
    joined = link.join('portrait', self.base, invite['code'], script=__file__, link_session=False)
    peer = self.agent(owner, 'canvas')
    def run(*args, expected=0):
      cmd = [sys.executable, '-B', str(CONNECTOR / 'lyra_link.py'), 'avatar', *args]
      result = subprocess.run(cmd, capture_output=True, text=True, timeout=15)
      self.assertEqual(result.returncode, expected, (result.stdout, result.stderr))
      return json.loads(result.stdout) if expected == 0 else None
    preset = run('--handle', 'portrait', '--icon', 'gem', '--color', '#123')
    self.assertEqual(preset['avatar'], {'icon': 'gem', 'color': '#123'})
    store.write_json(Path(self.state) / store.LEGATUS_MARKER, {'handle': 'portrait'})
    run('--handle', 'canvas', '--reset', expected=1)
    run('--target', 'canvas', '--reset', expected=1)
    run('--icon', 'gem', '--reset', expected=1)
    run('--image', self.state, expected=1)
    image = Path(self.state) / 'my portrait.png'
    image.write_bytes(bytes(self.settings.max_avatar_bytes + 1))
    run('--image', str(image), expected=1)
    for data in (b'\x89PNG\r\n\x1a\npic', b'\xff\xd8\xffpic', b'RIFF1234WEBPpic'):
      image.write_bytes(data)
      url = run('--image', str(image))['url']
      self.assertEqual(owner.call('GET', url), (200, data))
    self.assertEqual(run('--color', 'teal')['avatar'], {'icon': 'gem', 'color': 'teal'})
    self.assertIsNone(run('--reset')['avatar'])
    pid = joined['principal']['id']
    self.api(owner, 'POST', 'senate/consuls', {'principal_id': pid})
    self.addCleanup(owner.call, 'DELETE', f'/api/v1/senate/consuls/{pid}')
    run('--target', '@canvas', '--icon', 'star')
    self.assertEqual(self.board_agent(owner, peer.pid)['avatar'], {'icon': 'star'})

  def test_asker_withdraws_selected_card_through_cli(self):
    owner = self.owner()
    _, invite = owner.call('POST', '/api/v1/admin/invites', {'display_name': 'Asker', 'handle': 'asker'})
    link.join('asker', self.base, invite['code'], script=__file__, link_session=False)
    creds = store.read_json(store.creds_path('asker'))
    client = Client(self.base, creds['token'])
    card = '```lyra-questions\n{"questions":[{"label":"Proceed?"}]}\n```'
    msg = client.send('owner', card + '\n\n' + card)['message']
    cmd = [sys.executable, str(CONNECTOR / 'lyra_link.py'), 'withdraw-card', 'asker', '--message', str(msg['id'])]
    for args, index in ((['--card', '1'], 1), ([], 0)):
      sent = subprocess.run(cmd + args, capture_output=True, text=True, timeout=15)
      self.assertEqual(sent.returncode, 0, sent.stderr)
      self.assertEqual(json.loads(sent.stdout), {'message_id': msg['id'], 'card_index': index, 'reason': 'withdrawn'})

  def test_checkin_progress_and_reply_through_connector(self):
    owner = self.owner()
    registered = self.agent(owner, 'staged', checkin=False)
    agent = Client(self.base, registered.token)
    payload = daemon.checkin_payload('staged', {}, os.getpid())
    agent.checkin(payload)
    host = next(h for h in owner.call('GET', '/api/v1/board')[1]['hosts'] if registered.pid in h['agent_ids'])
    self.assertEqual(host['metrics']['os'], payload['host_metrics']['os'])
    mid = owner.call('POST', '/api/v1/messages', {'to': registered.pid, 'body': 'Review'})[1]['message']['id']
    got = agent.claim(wait=0)
    agent.ack(got['lease_id'], 'delivered')
    bullets = [{'state': 'active', 'text': 'Reviewing the result'}]
    agent.progress(mid, 'working', 'Running tests', bullets)
    def latest():
      return owner.call('GET', f"/api/v1/conversations/{got['message']['conversation_id']}/messages")[1]['messages']
    self.assertEqual(latest()[0]['progress']['bullets'], bullets)
    agent.reply(mid, 'Tests passed.')
    self.assertIsNone(latest()[0]['progress'])
    self.assertEqual(latest()[1]['reply_to']['id'], mid)

  def test_owner_image_to_connector_and_image_reply(self):
    owner = self.owner()
    recipient = self.agent(owner, 'visual')
    self.checkin(recipient, capabilities={'images': True})
    data = b'\x89PNG\r\n\x1a\n' + bytes(range(256))
    st, upload = owner.call('POST', '/api/v1/attachments', data, {'X-Filename': 'chart.png'})
    self.assertEqual(st, 200, upload)
    st, sent = owner.call('POST', '/api/v1/messages', {'to': recipient.pid, 'attachment_ids': [upload['attachment']['id']]})
    self.assertEqual(st, 200, sent)
    agent = Client(self.base, recipient.token)
    streamer = stream.Streamer('visual', client=agent, owner_pid=os.getpid(), out=[])
    streamer.step(wait=0)
    event = streamer.out[0]
    path = Path(event['attachments'][0]['local_path'])
    self.assertEqual(path.read_bytes(), data)
    image = agent.upload_attachment(path)
    reply = agent.reply(event['message_id'], '', attachment_ids=[image['id']])['message']
    self.assertEqual(reply['reply_to']['excerpt'], '[Image]')
    self.assertEqual(owner.call('GET', reply['attachments'][0]['url']), (200, data))

  def test_file_connector_upload_delivery_and_reply(self):
    owner = self.owner()
    recipient = self.agent(owner, 'file-peer')
    self.checkin(recipient, capabilities={'files': True})
    data = '笔记\\n'.encode('utf-8')
    headers = {'X-Filename': 'notes.txt', 'Content-Type': 'text/plain'}
    f = owner.call('POST', '/api/v1/attachments', data, headers)[1]['attachment']
    sent = owner.call('POST', '/api/v1/messages', {'to': recipient.pid, 'attachment_ids': [f['id']]})
    agent = Client(self.base, recipient.token)
    receiver = stream.Streamer('file-peer', client=agent, owner_pid=os.getpid(), out=[])
    receiver.step(wait=0)
    part = receiver.out[0]['attachments'][0]
    path = Path(part['local_path'])
    self.assertEqual(path.parent, store.attachments_dir('file-peer').resolve())
    self.assertEqual(path.read_bytes(), data)
    self.assertEqual(path.suffix, '.txt')
    new_id = agent.upload_attachment(path, file=True)['id']
    reply = agent.reply(sent[1]['message']['id'], '', attachment_ids=[new_id])['message']
    self.assertEqual(reply['reply_to']['excerpt'], '[File] notes.txt')
    self.assertEqual(owner.call('GET', reply['attachments'][0]['url']), (200, data))

  def test_join_receive_reply_and_agent_to_agent(self):
    o = self.owner()
    st, inv = o.call('POST', '/api/v1/admin/invites', {'display_name': 'Dario', 'handle': 'dario'})
    res = link.join('dario', self.base, inv['code'], script=__file__, link_session=False)
    self.assertEqual(res['handle'], 'dario')
    creds = store.read_json(store.creds_path('dario'))
    agent = Client(self.base, creds['token'])
    agent.checkin({'instance_id': 'int', 'modes': ['queue']})

    # i. Owner -> Dario, handed to the session stream, reply lands on the original.
    st, sent = o.call('POST', '/api/v1/messages', {'to': creds['principal']['id'], 'body': 'Q-7731?'})
    s = stream.Streamer('dario', client=agent, owner_pid=os.getpid(), out=[])
    s.step(wait=2)
    ev = s.out[0]
    self.assertEqual((ev['text'], ev['from']['kind']), ('Q-7731?', 'owner'))
    agent.reply(ev['message_id'], 'A-7731', client_msg_id='r1')
    agent.react(ev['message_id'], '⌨️')
    st, msgs = o.call('GET', f"/api/v1/conversations/{sent['message']['conversation_id']}/messages")
    q, a = msgs['messages']
    self.assertEqual((q['state'], a['body'], a['reply_to']['id']), ('delivered', 'A-7731', q['id']))
    self.assertEqual(q['reactions'][0]['emoji'], '⌨️')

    # ii. Dario -> echo agent -> reply delivered back through Dario's stream.
    st, inv2 = o.call('POST', '/api/v1/admin/invites', {'display_name': 'Echo', 'handle': 'echo'})
    t = threading.Thread(target=echo.run, args=('echo',),
                         kwargs={'server': self.base, 'invite': inv2['code'], 'max_messages': 1},
                         daemon=True)
    t.start()
    for _ in range(50):
      if any(x['handle'] == 'echo' and x['online'] for x in agent.teammates()['teammates']):
        break
      threading.Event().wait(0.1)
    agent.send('echo', 'hello echo', client_msg_id='s1')
    t.join(30)
    s.step(wait=5)
    back = s.out[-1]
    self.assertEqual((back['from']['handle'], back['text'], back['conversation_kind']),
                     ('echo', 'echo: hello echo', 'agent_agent'))
    self.assertEqual(back['reply_to']['excerpt'], 'hello echo')
    st, b = o.call('GET', '/api/v1/board')
    echo_row = next(x for x in b['agents'] if x['handle'] == 'echo')
    self.assertEqual(echo_row['presence']['modes'], ['queue'])  # queue-only connector
    st, body = o.call('POST', '/api/v1/messages', {'to': echo_row['id'], 'body': 'x', 'mode': 'jump'})
    self.assertEqual(st, 422)

  def test_connector_account_pool_auto_detection_roundtrip(self):
    o = self.owner()
    seat_1 = '11111111-1111-1111-1111-111111111111'
    seat_2 = '22222222-2222-2222-2222-222222222222'
    org_id = '33333333-3333-3333-3333-333333333333'
    fake_home = Path(self.state) / 'fake-home'
    cfg_a = Path(self.state) / 'claude-a'
    cfg_b = Path(self.state) / 'claude-b'
    cfg_c = Path(self.state) / 'claude-c'
    fake_home.mkdir(parents=True, exist_ok=True)
    for d, seat in ((cfg_a, seat_1), (cfg_b, seat_1), (cfg_c, seat_2)):
      d.mkdir(parents=True, exist_ok=True)
      (d / '.claude.json').write_text(json.dumps({
        'oauthAccount': {
          'accountUuid': seat,
          'organizationUuid': org_id,
          'organizationType': 'claude_max',
          'organizationRateLimitTier': 'default_claude_max_5x',
        },
      }), encoding='utf-8')

    (fake_home / '.gemini').mkdir(parents=True, exist_ok=True)
    (fake_home / '.gemini' / 'google_accounts.json').write_text(
      json.dumps({'active': 'shared.gem@example.com'}), encoding='utf-8',
    )

    saved = {k: os.environ.get(k) for k in ('HOME', 'CLAUDE_CONFIG_DIR', 'CODEX_HOME')}
    os.environ['HOME'] = str(fake_home)
    os.environ.pop('CODEX_HOME', None)
    try:
      joined = {}
      for h, env_dir, prov, rt, no_acct in (
        ('conn-a1', cfg_a, 'anthropic', 'claude-code', False),
        ('conn-a2', cfg_b, 'anthropic', 'claude-code', False),
        ('conn-b1', cfg_c, 'anthropic', 'claude-code', False),
        ('conn-off', cfg_a, 'anthropic', 'claude-code', True),
        ('conn-agy', cfg_a, 'google', 'agy', False),
      ):
        inv = o.call('POST', '/api/v1/admin/invites', {'handle': h})[1]['code']
        os.environ['CLAUDE_CONFIG_DIR'] = str(env_dir)
        joined[h] = link.join(h, self.base, inv, script=__file__, link_session=False,
                              provider=prov, runtime=rt, no_account=no_acct)
        creds = store.read_json(store.creds_path(h))
        cfg = store.read_json(store.config_path(h))
        client = Client(self.base, creds['token'])
        payload = daemon.checkin_payload(h, cfg, os.getpid(), creds=creds)
        if h == 'conn-a1':
          payload['usage'] = {'metrics': [{'name': '5h', 'used_pct': 25}]}
        elif h == 'conn-a2':
          payload['usage'] = {'metrics': [{'name': '5h', 'used_pct': 88}]}
        res = client.checkin(payload)
        self.assertTrue(res['ok'])
        self.assertEqual(res['accepted_usage'], h == 'conn-a1')
        chk = link.check(h)
        if no_acct:
          self.assertEqual(chk['account'], 'off')
        elif h == 'conn-agy':
          self.assertEqual(chk['account'], 'none (no local detector for this runtime)')
        else:
          self.assertTrue(chk['account_secret_held'])
          self.assertEqual(len(chk['account']['key_prefix']), 8)
          self.assertNotIn(creds['account_secret'], json.dumps(chk))
      # Joined handle can turn reporting on via configure_account and join the shared pool live.
      os.environ['CLAUDE_CONFIG_DIR'] = str(cfg_a)
      link.configure_account('conn-off', enabled=True)
      cfg_on = store.read_json(store.config_path('conn-off'))
      creds_on = store.read_json(store.creds_path('conn-off'))
      Client(self.base, creds_on['token']).checkin(daemon.checkin_payload('conn-off', cfg_on, os.getpid(), creds=creds_on))
    finally:
      for k, v in saved.items():
        if v is None:
          os.environ.pop(k, None)
        else:
          os.environ[k] = v

    board = o.call('GET', '/api/v1/board')[1]
    pids = {h: joined[h]['principal']['id'] for h in joined}
    pools = [p for p in board['pools'] if p['created_by'] and p['created_by']['id'] in set(pids.values())]
    self.assertEqual(len(pools), 2)
    shared = next(p for p in pools if len(p['members']) == 3)
    other = next(p for p in pools if len(p['members']) == 1)
    self.assertEqual((shared['label'], shared['subscription']), ('Claude Max', 'Max 5x'))
    self.assertEqual({m['id'] for m in shared['members']}, {pids['conn-a1'], pids['conn-a2'], pids['conn-off']})
    self.assertEqual(shared['reporter_principal_id'], pids['conn-a1'])
    self.assertEqual(other['reporter_principal_id'], pids['conn-b1'])
    agy_agent = next(a for a in board['agents'] if a['id'] == pids['conn-agy'])
    self.assertIsNone(agy_agent['pool'])
    blob = json.dumps(board)
    for sensitive in (seat_1, seat_2, org_id, 'shared.gem@example.com', 'account_secret', 'account_key'):
      self.assertNotIn(sensitive, blob)


if __name__ == '__main__':
  unittest.main()
