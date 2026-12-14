# =============================================================================
# qa_board.py: End-to-end QA harness for the wired v2 board (tests only).
#   SeededBoard  - a real lyra-server on loopback with realistic v6 data, seeded
#                  only through the public HTTP API (owner cookie, agent tokens);
#                  Wave 2 adds a detached agent, wake controls, a task group chat
#                  with per-recipient deliveries, question cards and server nodes
#                  (fictional names, RFC 5737 TEST-NET addresses only);
#                  Stage 4F adds a 40-message research thread with Kimi (lazy
#                  history, search, #id references and a reply quote);
#                  Stage 5E seeds reactions there (one the owner shares, one on
#                  an owner bubble, one in older history) and one in a read-only
#                  agent-to-agent DM;
#                  Stage 5F gives "Segment-wise static path checks" a five-step
#                  timeline (Initial build ... Deployed live); Task #21 puts Gem on
#                  "CSP style-src-attr" now and posts a Dario + Gem line there
#   QAProxy      - a test-only reverse proxy in front of it that signs the
#                  browser in (cookie + Origin), injects /__qa/probe.js into "/"
#                  when ?qa=probe, logs request timing, and offers hooks:
#                    /__qa/drop-sse            drop live SSE streams
#                    /__qa/fail?path&status&count   answer the next requests with an error
#                    /__qa/stall?path&ms&count      delay the next requests
#                    /__qa/reset-next          next /events asks for a cursor ahead of the
#                                              server, so it answers with `event: reset`
#                    /__qa/claim?handle&ack    let a seeded agent claim (and ack) a message
#                    /__qa/expect?path         mark a deliberate error response as expected
#                    /__qa/say?handle&text     a seeded agent posts a message to the owner
#                    /__qa/group-say?handle&conv&text  a seeded agent posts into a project or task chat
#                    /__qa/react?handle&message&emoji&remove=1  a seeded agent (or owner) adds or removes a reaction
#                    /__qa/log                 the request log as JSON
# Nothing here ships: it lives under server/tests and the server is unchanged.
# =============================================================================

import base64
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import re
from pathlib import Path
import select
import shutil
import socket
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import zlib
from urllib.parse import parse_qs, quote, urlsplit

HERE = Path(__file__).resolve().parent
SERVER = HERE.parents[1]
sys.path.insert(0, str(SERVER))

from lyra_server import config  # noqa: E402
from lyra_server.core import Lyra  # noqa: E402
from lyra_server.web import LyraHTTPServer  # noqa: E402

PASSWORD = 'correct horse battery'
THUMBS = '\U0001F44D'
PARTY = '\U0001F389'
NO_PROXY = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def png_bytes(w=320, h=180):
  """Small gradient PNG built with zlib only."""
  rows = []
  for y in range(h):
    row = bytearray([0])
    for x in range(w):
      row += bytes((45 + x * 150 // w, 91 + y * 100 // h, 210 - x * 80 // w))
    rows.append(bytes(row))
  raw = b''.join(rows)

  def chunk(tag, data):
    c = tag + data
    return len(data).to_bytes(4, 'big') + c + zlib.crc32(c).to_bytes(4, 'big')
  ihdr = w.to_bytes(4, 'big') + h.to_bytes(4, 'big') + bytes([8, 2, 0, 0, 0])
  return b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', ihdr) + chunk(b'IDAT', zlib.compress(raw, 9)) + chunk(b'IEND', b'')


class Http:
  def __init__(self, base, token=None, cookie=None):
    self.base = base
    self.token = token
    self.cookie = cookie

  def call(self, method, path, body=None, raw=None, headers=None):
    data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
    req = urllib.request.Request(self.base + path, data=data, method=method)
    if raw is None:
      req.add_header('Content-Type', 'application/json')
    req.add_header('Origin', self.base)
    if self.token:
      req.add_header('Authorization', 'Bearer ' + self.token)
    if self.cookie:
      req.add_header('Cookie', self.cookie)
    for k, v in (headers or {}).items():
      req.add_header(k, v)
    try:
      with NO_PROXY.open(req, timeout=30) as r:
        cookie = r.headers.get('Set-Cookie')
        if cookie and not self.cookie:
          self.cookie = cookie.split(';', 1)[0]
        return json.loads(r.read() or b'{}')
    except urllib.error.HTTPError as e:
      raise AssertionError(f'{method} {path} -> {e.code} {e.read()[:300]!r}') from None


class SeededBoard:
  """A live server plus seed data that exercises every board feature."""

  def __init__(self):
    self.dir = tempfile.mkdtemp(prefix='lyra-qa-', dir=os.environ.get('LYRA_TEST_TMP'))
    # Long QA probes on slower hosts can exceed the 60s consumer-staleness default without claiming;
    # Iris stays detached via status.attached=False regardless of consumer_stale_sec.
    env = {'LYRA_DATA_DIR': self.dir, 'LYRA_PORT': '0', 'LYRA_CONSUMER_STALE_SEC': '600'}
    self.settings = config.validate(config.load(env=env))
    self.app = Lyra(self.settings)
    self.app.init_admin('owner', PASSWORD, display_name='Owner')
    self.httpd = LyraHTTPServer(self.app)
    self.settings.port = self.httpd.server_address[1]
    self.base = f'http://127.0.0.1:{self.settings.port}'
    self.thread = threading.Thread(target=self.httpd.serve_forever, kwargs={'poll_interval': 0.05}, daemon=True)
    self.thread.start()
    self.app.start(interval=1.0)
    self.owner = Http(self.base)
    self.owner.call('POST', '/api/v1/auth/login', {'username': 'owner', 'password': PASSWORD, 'remember': True})
    self.agents = {}
    self.ids = {}
    self.live = {}
    self.avatar_files = {}
    self._stop = threading.Event()
    threading.Thread(target=self._keepalive, daemon=True).start()

  def _keepalive(self):
    while not self._stop.wait(10):
      for handle, kw in list(self.live.items()):
        try:
          self.checkin(handle, **kw)
        except AssertionError:
          pass

  def close(self):
    self._stop.set()
    self.app.stop()
    self.httpd.shutdown()
    self.httpd.server_close()
    self.app.db.close()
    shutil.rmtree(self.dir, ignore_errors=True)

  # --- seeding helpers -------------------------------------------------------

  def seed_pool(self, provider, label, account_label=None, subscription=None, notes=None):
    with self.app.db.tx() as c:
      cur = c.execute(
        'INSERT INTO pools(provider, label, account_label, subscription, notes, created_at) '
        'VALUES (?, ?, ?, ?, ?, ?)',
        (provider, label, account_label, subscription, notes, time.time()),
      )
      return cur.lastrowid

  def join(self, handle, name, host, provider, pool=None, images=False, metrics=None, status=None, usage=None,
           checkin=True):
    inv = self.owner.call('POST', '/api/v1/admin/invites', {'display_name': name, 'handle': handle})
    a = Http(self.base)
    j = a.call('POST', '/api/v1/join', {
      'invite_code': inv['code'], 'client_key': f'qa-{handle}-client-key-0123', 'handle': handle,
      'host': host, 'provider': provider, 'runtime': 'claude-code', 'connector': 'lyra-link',
      'address': f'{provider}://{host}/{handle}', 'modes': ['queue', 'jump'],
      'capabilities': {'images': images}})
    a.token = j['token']
    a.pid = j['principal']['id']
    a.handle = handle
    self.agents[handle] = a
    self.ids[handle] = a.pid
    if pool is not None:
      with self.app.db.tx() as c:
        c.execute('UPDATE principals SET pool_id=?, pool_since=COALESCE(admitted_at, created_at) WHERE id=?',
                  (pool, a.pid))
    if checkin:
      self.checkin(handle, metrics=metrics, status=status, usage=usage, images=images)
    return a

  def checkin(self, handle, metrics=None, status=None, usage=None, images=False, host=None, files=False, compact=False):
    a = self.agents[handle]
    body = {'instance_id': f'qa-{handle}', 'modes': ['queue', 'jump'], 'capabilities': {'images': images, 'files': files},
            'status': status or {}, 'host_metrics': metrics or {}}
    if compact:
      body['capabilities']['compact'] = True
    if host:
      body['host'] = host
    if usage:
      body['usage'] = usage
    self.live[handle] = {'metrics': metrics, 'status': status, 'usage': usage, 'images': images,
                         'host': host, 'files': files, 'compact': compact}
    return a.call('POST', '/api/v1/checkin', body)

  def deliver_until(self, handle, message_id, limit=10):
    """Claim and deliver an agent's queue up to and including one message."""
    for _ in range(limit):
      got = self.deliver(handle)
      if not got or got['id'] == message_id:
        return got
    raise AssertionError(f'{handle} never received message {message_id}')

  def deliver(self, handle):
    a = self.agents[handle]
    got = a.call('POST', '/api/v1/deliveries/claim?wait=0')
    if got.get('message'):
      a.call('POST', f"/api/v1/deliveries/{got['lease_id']}/delivered", {})
    return got.get('message')

  def seed_guests(self):
    """Independent browser identities for the guest shell (all requests go through the real API)."""
    owner = self.owner
    projects = owner.call('GET', '/api/v1/projects')['projects']
    project = next(p for p in projects if p['id'] == self.project_id)
    other = next(p for p in projects if p['id'] != self.project_id)
    task = owner.call('POST', f"/api/v1/projects/{other['id']}/tasks",
                      {'title': 'Shared task only', 'assignee_ids': [self.ids['gem']]})['task']
    grants = {'project_ids': [project['id']], 'task_ids': [task['id']]}
    people = {}
    for handle, scope in [('alice', grants), ('bob', grants), ('no-grants', {}), ('disabled-guest', {})]:
      invite = owner.call('POST', '/api/v1/admin/guests/invites', {'label': handle, **scope})
      guest = Http(self.base)
      user = guest.call('POST', '/api/v1/auth/guest/signup',
                        {'code': invite['code'], 'username': handle, 'password': PASSWORD})['user']
      people[handle] = (guest, user)
    owner.call('DELETE', '/api/v1/admin/guests/' + str(people['disabled-guest'][1]['principal_id']))
    # Guest profile editing is outside this UI. Give the fixture its separate display names.
    with self.app.db.tx() as conn:
      for handle in ('alice', 'bob'):
        conn.execute('UPDATE principals SET display_name=? WHERE id=?', (handle.title(), people[handle][1]['principal_id']))
    endpoint = f'/api/v1/conversations/{self.task_conv}/messages'
    for handle in ('alice', 'bob'):
      people[handle][0].call('POST', endpoint, {'body': 'Checking in as ' + handle.title()})
    cards = {}
    for title, policy in [('C1', None), ('C2', 'guests'), ('C3', ['@Alice'])]:
      spec = {'title': title, 'questions': [{'id': 'choice', 'label': 'Choose a time', 'type': 'choice',
              'options': ['Today', 'Tomorrow']}, {'id': 'note', 'label': 'Any notes?'}]}
      if policy is not None:
        spec['can_answer'] = policy
      result = self.agents['gem'].call('POST', endpoint, {'body': '```lyra-questions\n' + json.dumps(spec) + '\n```'})
      cards[title] = result['message']['id']
    invites = [owner.call('POST', '/api/v1/admin/guests/invites', {'label': name, **grants})
               for name in ('Guest invitation A', 'Guest invitation B')]
    return {'people': people, 'cards': cards, 'invites': invites, 'project': project, 'partial_project': other, 'task': task}

  def seed(self):
    o = self.owner
    pa = self.seed_pool('anthropic', 'Claude Max', account_label='Lab workspace',
                        subscription='Max', notes='Shared by the research group')
    pb = self.seed_pool('anthropic', 'Claude Pro', account_label='Personal',
                        subscription='Pro')
    pc = self.seed_pool('openai', 'Codex team', subscription='Team')
    # A long label repeated as account and plan (owner screenshot #131): shown once, never overflowing.
    pg = self.seed_pool('google', 'Google AI Ultra (Studio Mac)',
                        account_label='Google AI Ultra (Studio Mac)',
                        subscription='Google AI Ultra (Studio Mac)')
    pk = self.seed_pool('moonshot', 'Kimi Coding', account_label='Moonshot console',
                        subscription='Allegretto')
    t0 = time.time()
    mac = {'os': 'macOS 26.2', 'arch': 'arm64', 'ip': '192.0.2.108', 'cpu_count': 10, 'mem_total_gb': 32,
           'mem_used_gb': 18.4, 'mem_used_pct': 57.5, 'disk_total_gb': 1800, 'disk_free_gb': 412, 'disk_used_pct': 77.1,
           'uptime_sec': 432100}
    lin = {'os': 'Ubuntu 24.04', 'arch': 'x86_64', 'ip': '192.0.2.21', 'cpu_count': 32, 'mem_total_gb': 128,
           'mem_used_gb': 117, 'mem_used_pct': 91.4, 'disk_total_gb': 3700, 'disk_free_gb': 2900, 'disk_used_pct': 21.6,
           'uptime_sec': 86400 * 9}
    self.join('dario', 'Dario', 'mac-mini.local', 'anthropic', pool=pa, images=True, metrics=mac,
              status={'model': 'Opus 5.5', 'effort': 'high', 'context_pct': 41, 'busy': False})
    self.join('claude', 'Claude', 'mac-mini.local', 'anthropic', pool=pb, metrics=mac,
              status={'model': 'Opus 5.5', 'effort': 'medium', 'context_pct': 12, 'busy': False})
    self.join('sage', 'Sage', 'mac-mini.local', 'anthropic', pool=pb, metrics=mac,
              status={'model': 'Opus 5.5', 'effort': 'medium', 'busy': False})
    self.join('gem', 'Gem', 'studio-linux', 'google', pool=pg, metrics=lin,
              status={'model': 'Gemini 3 Pro', 'context_pct': 63, 'busy': True})
    # Echo is busy but its last activity is 15 minutes old: the server derives "stalled".
    self.join('echo', 'Echo', 'studio-linux', 'google', metrics=lin, status={'model': 'echo', 'busy': True, 'activity': {
              'state': 'busy', 'since': t0 - 1500, 'last_activity_at': t0 - 900, 'turn_started_at': t0 - 1500}})
    box = {'os': 'Debian 13', 'arch': 'x86_64', 'ip': '192.0.2.40', 'cpu_count': 16, 'mem_total_gb': 64, 'mem_used_gb': 22.5,
           'mem_used_pct': 35.2, 'disk_total_gb': 1858, 'disk_free_gb': 1366, 'disk_used_pct': 26.5, 'uptime_sec': 86400 * 2}
    self.join('kimi', 'Kimi', 'build-box', 'moonshot', pool=pk, metrics=box,
              status={'model': 'Kimi K3', 'effort': 'high', 'context_pct': 86, 'busy': False})
    self.join('codex', 'Codex', 'build-box', 'openai', pool=pc, checkin=False)
    # Stage 4B: Iris checks in, but its session stream is detached, so no consumer takes its messages.
    self.join('iris', 'Iris', 'build-box', 'openai', metrics=box,
              status={'model': 'GPT-5.5', 'effort': 'medium', 'context_pct': 22, 'busy': False, 'attached': False})
    self.agents['iris'].call('PUT', '/api/v1/me/control', {'wake_kind': 'tmux', 'wake_target': 'lyra:iris.0'})
    self.agents['dario'].call('PUT', '/api/v1/me/control', {'wake_kind': 'claim_wait'})
    self.agents['gem'].call('PUT', '/api/v1/me/control', {'wake_kind': 'desktop_thread', 'wake_target': 'Gem desktop thread'})
    # The repository ships no avatar images: QAProxy serves these generated ones the way an
    # operator's local /static/avatars/ files would be served.
    self.avatar_files = {'qa-gem.png': png_bytes(96, 96), 'qa-kimi.png': png_bytes(96, 96)}
    o.call('PATCH', f"/api/v1/admin/principals/{self.ids['gem']}", {'avatar': {'image': '/static/avatars/qa-gem.png', 'icon': 'gem'}})
    o.call('PATCH', f"/api/v1/admin/principals/{self.ids['kimi']}", {'avatar': {'image': '/static/avatars/qa-kimi.png'}})
    o.call('PUT', '/api/v1/admin/hosts/mac-mini.local', {'display_name': 'Lab Mac mini'})
    old = self.join('old', 'Old helper', 'mac-mini.local', 'anthropic', checkin=False)
    self.ids['old'] = old.pid
    o.call('PATCH', f"/api/v1/admin/principals/{old.pid}", {'avatar': {'icon': 'leaf', 'color': 'emerald'}})
    old.call('POST', '/api/v1/messages', {'to': 'gem', 'body': 'Handing over before I go: the old notes are in /archive.'})
    o.call('POST', f'/api/v1/admin/principals/{old.pid}/revoke', {})
    o.call('PATCH', f'/api/v1/admin/pools/{pa}', {'reporter_principal_id': self.ids['dario']})
    o.call('PATCH', f'/api/v1/admin/pools/{pb}', {'reporter_principal_id': self.ids['claude']})
    self.checkin('dario', metrics=mac, images=True,
                 status={'model': 'Opus 5.5', 'effort': 'high', 'context_pct': 41, 'busy': False},
                 # Reset times relative to now, so the countdowns read "in 1 h 34 min" and "in 1 d 20 h"
                 # (an ISO date and a connector-style epoch string). The extra 30 s keeps the minute stable.
                 usage={'metrics': [{'name': '5-hour window', 'used_pct': 82, 'resets_at': time.strftime(
                                       '%Y-%m-%dT%H:%M:%SZ', time.gmtime(time.time() + 94 * 60 + 30))},
                                    {'name': 'Weekly window', 'used_pct': 40,
                                     'resets_at': str(int(time.time() + 44 * 3600 + 30))}]})
    self.checkin('claude', metrics=mac, status={'model': 'Opus 5.5', 'effort': 'medium', 'context_pct': 12, 'busy': False},
                 usage={'metrics': [{'name': '5-hour window', 'used_pct': 95}, {'name': 'Weekly window', 'used_pct': 71}]})
    o.call('POST', '/api/v1/senate/consul', {'principal_id': self.ids['gem']})

    # Owner and Dario: delivered, working progress, rich reply with an image.
    ask = o.call('POST', '/api/v1/messages', {'to': self.ids['dario'], 'body': 'Please audit the **static routes** and report blockers.',
                                              'client_sent_at': time.time() - 0.05})['message']
    self.deliver('dario')
    d = self.agents['dario']
    d.call('PUT', f"/api/v1/messages/{ask['id']}/progress", {'phase': 'working', 'summary': 'Auditing REST routes and CSP headers',
           'bullets': [{'text': 'Inspect static file handler', 'state': 'done'},
                       {'text': 'Draft CSP and KaTeX rules', 'state': 'active'},
                       {'text': 'Write acceptance QA checks', 'state': 'pending'}]})
    att = d.call('POST', '/api/v1/attachments', raw=png_bytes(), headers={'X-Filename': 'latency.png'})['attachment']
    reply = '\n'.join([
      '### Route audit', '==green:PASS== static paths ==amber:REVIEW== cache headers', '',
      '| Check | Result | ms |', '| --- | :---: | ---: |', '| KaTeX CSS | ==green:200== | 12 |', '| KaTeX fonts | ==green:200== | 3 |', '',
      'Expected load is $\\mathbb{E}[x_t] = \\alpha + \\beta_i$:', '$$\\sum_{i=1}^{n} x_i^2 \\le n \\max_i x_i^2$$',
      '```python', 'def is_safe(part):', "    return part not in ('', '.', '..')", '```'])
    d.call('POST', f"/api/v1/messages/{ask['id']}/reply", {'body': reply, 'attachment_ids': [att['id']]})
    follow = o.call('POST', '/api/v1/messages', {'to': self.ids['dario'], 'body': 'Thanks. Next: wire the board and post screenshots.',
                                                 'client_sent_at': time.time() - 0.02})['message']
    self.deliver('dario')
    d.call('PUT', f"/api/v1/messages/{follow['id']}/progress", {'phase': 'working', 'summary': 'Wiring the v2 board',
           'bullets': [{'text': 'Rebase on upstream', 'state': 'done'}, {'text': 'Wire modules', 'state': 'done'},
                       {'text': 'Run QA in Chrome', 'state': 'active'}, {'text': 'Commit', 'state': 'pending'}]})
    # Agent to agent (team, read only for the owner).
    t = d.call('POST', '/api/v1/messages', {'to': 'claude', 'body': 'Handing over the CSP checklist; see the table above.'})['message']
    self.deliver('claude')
    self.agents['claude'].call('POST', f"/api/v1/messages/{t['id']}/reply", {'body': 'Got it, starting now.'})
    self.deliver('dario')
    # Owner and Claude: queued (never claimed), unread agent note first.
    self.agents['claude'].call('POST', '/api/v1/messages', {'to': 'owner', 'body': 'Ready when you are. Quota is low on my pool.'})
    o.call('POST', '/api/v1/messages', {'to': self.ids['claude'], 'body': 'Hold on, I will queue two tasks.', 'mode': 'queue',
                                        'client_sent_at': time.time() - 0.04})
    o.call('POST', '/api/v1/messages', {'to': self.ids['claude'], 'body': 'Urgent: check the CI run first.', 'mode': 'jump'})
    dropped = o.call('POST', '/api/v1/messages', {'to': self.ids['claude'], 'body': 'Never mind the lint pass.'})['message']
    o.call('POST', f"/api/v1/messages/{dropped['id']}/cancel", {'reason': 'changed my mind'})
    # Claude's delivery is held: messages wait on the server until the owner resumes it.
    # Holding Claude also falls back Claude Pro's reporter to Sage, who reports the low quota.
    o.call('POST', f"/api/v1/admin/principals/{self.ids['claude']}/hold", {'reason': 'quota nearly used up'})
    self.checkin('sage', metrics=mac, status={'model': 'Opus 5.5', 'effort': 'medium', 'busy': False},
                 usage={'metrics': [{'name': '5-hour window', 'used_pct': 95}, {'name': 'Weekly window', 'used_pct': 71}]})
    # Stage 4F: a long, already read research thread with Kimi, before Kimi's input request.
    self.seed_history(ask['id'])
    # Kimi needs the owner's input; Codex is offline with mail waiting.
    k = o.call('POST', '/api/v1/messages', {'to': self.ids['kimi'], 'body': 'Run the ablation on the new dataset.',
                                            'client_sent_at': time.time() - 0.03})['message']
    self.deliver('kimi')
    self.agents['kimi'].call('PUT', f"/api/v1/messages/{k['id']}/progress", {'phase': 'input_required',
                             'summary': 'Which dataset split should I use for the ablation?'})
    o.call('POST', '/api/v1/messages', {'to': self.ids['codex'], 'body': 'Please rebase the release branch when you are back.'})
    # An upload never attached to a message: counted as an orphan in Server Storage.
    o.call('POST', '/api/v1/attachments', raw=png_bytes(64, 40), headers={'X-Filename': 'orphan.png'})
    # Owner and Gem (Consul): thinking.
    g = o.call('POST', '/api/v1/messages', {'to': self.ids['gem'], 'body': 'As Consul, please review the invite ledger.'})['message']
    self.deliver_until('gem', g['id'])          # the old helper's note to Gem is queued ahead of it
    self.agents['gem'].call('PUT', f"/api/v1/messages/{g['id']}/progress", {'phase': 'thinking'})
    # Owner and Echo: unconfirmed handoff.
    o.call('POST', '/api/v1/messages', {'to': self.ids['echo'], 'body': 'Echo this back, please.'})
    e = self.agents['echo']
    got = e.call('POST', '/api/v1/deliveries/claim?wait=0')
    e.call('POST', f"/api/v1/deliveries/{got['lease_id']}/unconfirmed", {'reason': 'stream stopped during handoff'})
    # Pins.
    convs = o.call('GET', '/api/v1/conversations')['conversations']
    self.conv = {}
    for c in convs:
      names = sorted(m['handle'] for m in c['members'] if m['kind'] == 'agent')
      self.conv['+'.join(names)] = c['id']
    o.call('POST', f"/api/v1/conversations/{self.conv['gem']}/pin", {})
    # Projects and tasks.
    proj = o.call('POST', '/api/v1/projects', {'name': 'Route audit', 'description': 'Harden **static serving** and CSP for v2.',
                                               'pm_principal_id': self.ids['dario'],
                                               'member_ids': [self.ids['dario'], self.ids['claude'], self.ids['gem']]})['project']
    for title, status, prio, who in [
        ('Segment-wise static path checks', 'done', 2, ['dario']),
        ('KaTeX font MIME types', 'in_review', 1, ['claude']),
        ('CSP style-src-attr', 'in_progress', 3, ['dario', 'gem']),
        ('Load test on studio-linux', 'blocked', 1, ['gem']),
        ('Write QA checklist', 'open', 0, ['claude']),
        ('Port the legacy migration script', 'cancelled', 0, ['dario'])]:
      body = {'title': title, 'status': status, 'priority': prio, 'assignee_ids': [self.ids[x] for x in who]}
      if status == 'blocked':
        body['blocked_reason'] = 'Waiting for the GPU node to come back online'
      if title == 'CSP style-src-attr':                   # Task #21: Gem is on it right now
        body['active_worker_id'] = self.ids['gem']
      if title == 'Segment-wise static path checks':       # Stage 5F: a task with a real timeline
        body.update(status='in_progress', history_note='Initial build',
                    history_detail='Static paths are checked one segment at a time.')
      task = o.call('POST', f"/api/v1/projects/{proj['id']}/tasks", body)['task']
      if title == 'Segment-wise static path checks':
        self.seed_timeline(task)
      if title == 'CSP style-src-attr':                   # Task #21: two workers, posted by the owner
        o.call('POST', f"/api/v1/tasks/{task['id']}/history", {'summary': 'Pair review of the nonce rollout',
                                                               'worker_ids': [self.ids['dario'], self.ids['gem']]})
        self.csp_task = task['id']
      if title == 'Port the legacy migration script':     # Task #46: inline avatars, retired worker, protected code tokens
        o.call('POST', f"/api/v1/tasks/{task['id']}/history", {
          'summary': 'Pair @gem and Old helper on QA review',
          'detail': ('Inspect server/lyra_server/projects.py, `Claude` in claude.md, '
                     'boris/task46-history-avatars, 1d982a2e, and coordinate with Dario/Gem.'),
          'worker_ids': [self.ids['dario']],
        })
    self.project_id = proj['id']
    o.call('POST', '/api/v1/projects', {'name': 'Lecture notes v2', 'description': 'Course materials refresh.',
                                        'pm_principal_id': self.ids['gem'], 'member_ids': [self.ids['gem']]})
    self.seed_wave2()
    # More agent-to-agent DMs, sent last so they queue behind the owner's messages (and never to Echo or
    # Codex, whose queues other tests claim from): ten in all, so "DM Between Agents" pages (five per
    # page) and Gem's context menu pages too (six DMs).
    for sender, to, text in [('claude', 'gem', 'Can you double-check the KaTeX font MIME list?'),
                             ('claude', 'kimi', 'Sharing the benchmark seeds for the ablation.'),
                             ('dario', 'gem', 'CSP header draft attached in the project thread.'),
                             ('dario', 'kimi', 'Need your GPU numbers for the route audit.'),
                             ('gem', 'kimi', 'Consul note: please log the dataset split you pick.'),
                             ('echo', 'dario', 'Echo test ping between agents.'),
                             ('echo', 'gem', 'Echo test ping, second pair.'),
                             ('codex', 'gem', 'Release branch is ready for review.')]:
      sent = self.agents[sender].call('POST', '/api/v1/messages', {'to': to, 'body': text})['message']
      if sender == 'echo' and to == 'dario':
        # Stage 5E: a reaction the owner can read but not change (agent-to-agent threads are read-only).
        self.react('dario', sent['id'], THUMBS)
        self.team_reaction = {'conv': sent['conversation_id'], 'message': sent['id']}
    return self

  def react(self, who, message_id, emoji, remove=False):
    """who is an agent handle or 'owner'."""
    client = self.owner if who == 'owner' else self.agents[who]
    return client.call('DELETE' if remove else 'PUT', f'/api/v1/messages/{int(message_id)}/reactions/{quote(emoji, safe="")}')

  TIMELINE = ['Initial build', 'Independent QA review', 'Requested fixes', 'QA sign-off', 'Deployed live']

  def seed_timeline(self, task):
    """Stage 5F: the release story of one task, through the public API (status edits with a note, and
    posted lines), ending done with "Deployed live" as its current work."""
    o, d = self.owner, self.agents['dario']
    tid = task['id']
    t = o.call('PATCH', f'/api/v1/tasks/{tid}', {'status': 'in_review', 'history_note': 'Independent QA review',
                                                 'history_detail': 'Round 1 with the path fuzzer.',
                                                 'expected_version': task['version']})['task']
    o.call('POST', f'/api/v1/tasks/{tid}/history', {'summary': 'Requested fixes', 'kind': 'note',
                                                     'detail': 'Also reject encoded dot segments (%2e%2e).'})
    d.call('POST', f'/api/v1/tasks/{tid}/history', {'summary': 'QA sign-off', 'detail': 'Fuzzer: 0 escapes in 10,000 paths.'})
    o.call('PATCH', f'/api/v1/tasks/{tid}', {'status': 'done', 'history_note': 'Deployed live',
                                             'history_detail': 'Serving from the hardened path since this morning.',
                                             'expected_version': t['version']})
    self.timeline_task = tid

  HISTORY_TOPICS = [
    'removed the reranker; recall@10 drops to 0.571.',
    'doubled the context window; latency up 38 percent, recall flat.',
    'swapped the tokenizer; no measurable change.',
    'checkpoint-17 saved; training loss 1.84.',
    'hard negatives from split B; recall@10 0.627.',
    'temperature 0.05 instead of 0.07; within noise.',
    'mixed precision off; same numbers, twice the time.',
    'query expansion on; recall@10 0.633, precision drops.',
    'smaller embedding (384); recall@10 0.589.',
    'curriculum on easy pairs first; converges two epochs sooner.',
    'dropout 0.2; slightly worse on split A.',
    'warmup 2000 steps; the loss spike at step 900 is gone.',
    'batch 512 with gradient accumulation; recall@10 0.641.',
    'evaluated on the held-out split; recall@10 0.618.',
    'error analysis: most misses are dates and unit conversions.',
  ]

  def seed_history(self, dario_ask_id):
    """Stage 4F: 40 messages between the owner and Kimi (more than one 25-message window), all
    delivered and read. Late messages reference early ones (#id, a reply quote) and a message in
    Dario's DM, so the board must load older history lazily and jump across windows and chats."""
    o = self.owner
    k = self.agents['kimi']
    me = lambda body: k.call('POST', '/api/v1/messages', {'to': 'owner', 'body': body})['message']

    def owner(body):
      m = o.call('POST', '/api/v1/messages', {'to': self.ids['kimi'], 'body': body})['message']
      self.deliver('kimi')
      return m
    first = me('Ablation log 1: baseline retrieval on split A finished. recall@10 = 0.612 with seed 4417.')
    owner('Good. Keep split A and seed 4417 fixed for every later run.')
    sweep = me('Ablation log 2: learning-rate sweep queued for 1e-4, 3e-4 and 1e-3.')
    owner('Fine. Report the validation loss curves, not only the final numbers.')
    table = me('\n'.join(['Ablation log 3: results so far', '', '| Run | LR | recall@10 |', '| --- | ---: | ---: |',
                          '| base | 3e-4 | 0.612 |', '| lr-low | 1e-4 | 0.598 |', '| lr-high | 1e-3 | 0.604 |']))
    owner('Thanks, the table helps. Keep going down the list.')
    for n, topic in enumerate(self.HISTORY_TOPICS, start=4):
      me(f'Ablation log {n}: {topic}')
      owner('Noted.' if n % 3 else f'Noted. Log {n} goes into the weekly summary.')
    reply = o.call('POST', f"/api/v1/messages/{sweep['id']}/reply",
                   {'body': 'Re the sweep: use 3e-4 for the final run.'})['message']
    self.deliver('kimi')
    refs = me(f"Run 17 reproduces the baseline from #{first['id']} within 0.002; the full table is in #{table['id']}.")
    cross = me(f'Cross-check: the CSP checklist from #{dario_ask_id} applies to the eval server too.')
    # Stage 5E: reactions in the open tail (a pill the owner shares, one on an owner bubble) and in older history.
    self.react('owner', refs['id'], THUMBS)
    self.react('kimi', refs['id'], THUMBS)
    self.react('kimi', reply['id'], PARTY)
    self.react('owner', table['id'], THUMBS)
    o.call('POST', f"/api/v1/conversations/{first['conversation_id']}/read", {'last_read_message_id': cross['id']})
    self.history = {'conv': first['conversation_id'], 'first': first['id'], 'sweep': sweep['id'], 'table': table['id'],
                    'reply': reply['id'], 'refs': refs['id'], 'cross': cross['id'], 'dario_ask': dario_ask_id}

  def seed_wave2(self):
    """Wave 2 data: a task group chat with per-recipient deliveries and a question card, a DM with an
    answered and an open question card plus a typography sample, and server nodes. Every node name is
    fictional and every address is an RFC 5737 TEST-NET address."""
    o = self.owner
    board = o.call('GET', '/api/v1/board')
    route = next(p for p in board['projects'] if p['id'] == self.project_id)
    csp = next(t for t in route['tasks'] if t['title'] == 'CSP style-src-attr')
    self.project_conv = route['conversation_id']
    self.task_conv = csp['conversation_id']
    # i. The owner mentions both members: Gem takes it, Dario's connector fails the handoff.
    o.call('POST', f'/api/v1/conversations/{self.task_conv}/messages', {
      'body': '@gem please confirm the header list before Friday. @dario keep the KaTeX style rule as is.'})
    self.deliver('gem')
    d = self.agents['dario']
    got = d.call('POST', '/api/v1/deliveries/claim?wait=0')
    d.call('POST', f"/api/v1/deliveries/{got['lease_id']}/failed", {'reason': 'connector restarted during handoff'})
    # ii. Gem answers in the chat (no mention: it reaches the owner only), then asks two questions.
    g = self.agents['gem']
    g.call('POST', f'/api/v1/conversations/{self.task_conv}/messages', {'body': '\n'.join([
      '## Header review', 'Confirmed for **v2**; the KaTeX sizing rule stays.', '',
      '> [!NOTE]', '> `style-src-attr` keeps `unsafe-inline` for KaTeX sizing attributes only.', '',
      '- `script-src` stays `self`', '- `style-src-elem` stays `self`'])})
    g.call('POST', f'/api/v1/conversations/{self.task_conv}/messages', {'body': 'Two choices before I lock the policy:\n\n'
           '```lyra-questions\n' + json.dumps({'title': 'CSP rollout', 'questions': [
             {'id': 'scope', 'label': 'Where should the new policy apply first?', 'type': 'choice',
              'options': ['Staging', 'Production', 'Both'], 'required': True},
             {'id': 'reports', 'label': 'Which reports do you want?', 'type': 'multi',
              'options': ['Violations', 'Weekly summary'], 'allow_other': True},
             {'id': 'notes', 'label': 'Anything else?', 'placeholder': 'Optional'}]}) + '\n```'})
    # iii. Codex (offline) in its DM: an answered question card, a typography sample, an open card.
    c = self.agents['codex']
    q1 = c.call('POST', '/api/v1/messages', {'to': 'owner', 'body': '```lyra-questions\n' + json.dumps({
      'title': 'Merge window', 'questions': [{'id': 'when', 'label': 'When should I merge?', 'type': 'choice',
                                              'options': ['Tonight', 'Tomorrow morning'], 'required': True}]}) + '\n```'})['message']
    o.call('POST', f"/api/v1/messages/{q1['id']}/reply",
           {'body': '**Answers: Merge window**\n- **When should I merge?** Tomorrow morning'})
    c.call('POST', '/api/v1/messages', {'to': 'owner', 'body': '\n'.join([
      '# Release 2.1 rebase plan', 'The branch is **14 commits** behind `main`; three touch the board.', '',
      '## Conflicts', '### Static routes', 'Both sides changed `web.py`; I keep the segment-wise checks.', '',
      '#### Order of work', '1. Rebase and resolve `web.py`', '2. Run the unit suite', '3. Run browser QA', '',
      '> [!TIP]', '> Review commit by commit; each one builds on its own.', '',
      '> [!WARNING]', '> `schema.sql` changed upstream: back up the data directory first.', '',
      '> [!CAUTION]', '> Do not force-push `main`.', '',
      '| Step | Owner | Minutes |', '| --- | --- | ---: |', '| Rebase | Codex | 20 |', '| Unit suite | Codex | 4 |',
      '| Browser QA | Dario | 9 |'])})
    c.call('POST', '/api/v1/messages', {'to': 'owner', 'body': 'Before I start the rebase:\n\n```lyra-questions\n' + json.dumps({
      'title': 'Release branch', 'questions': [
        {'id': 'base', 'label': 'Rebase onto which branch?', 'type': 'choice', 'options': ['main', 'release/2.1'],
         'allow_other': True, 'required': True},
        {'id': 'checks', 'label': 'Run which checks first?', 'type': 'multi',
         'options': ['Unit tests', 'Browser QA', 'Lint'], 'default': ['Unit tests']},
        {'id': 'note', 'label': 'Note for the changelog', 'placeholder': 'Optional'}]}) + '\n```'})
    # iv. Server topology: fictional nodes on TEST-NET addresses, one without coordinates.
    for s in [
        {'slug': 'aurora-sg-01', 'name': 'Aurora edge', 'kind': 'server', 'status': 'active', 'provider': 'Example Cloud',
         'city': 'Singapore', 'region': 'Asia Pacific', 'lat': 1.35, 'lon': 103.82, 'address': '203.0.113.10',
         'purpose': 'Edge relay for the APAC agents'},
        {'slug': 'boreal-fra-01', 'name': 'Boreal relay', 'kind': 'proxy', 'status': 'active', 'city': 'Frankfurt',
         'region': 'Europe', 'lat': 50.11, 'lon': 8.68, 'address': '198.51.100.21'},
        {'slug': 'cedar-iad-01', 'name': 'Cedar build', 'kind': 'server', 'status': 'maintenance', 'city': 'Ashburn',
         'region': 'North America', 'lat': 39.04, 'lon': -77.49, 'address': '192.0.2.30', 'notes': 'Disk swap on Friday'},
        {'slug': 'dune-syd-01', 'name': 'Dune archive', 'kind': 'server', 'status': 'offline', 'city': 'Sydney',
         'region': 'Oceania', 'lat': -33.87, 'lon': 151.21, 'address': '203.0.113.44'},
        {'slug': 'ember-gru-01', 'name': 'Ember lab', 'kind': 'pc', 'status': 'retired', 'city': 'Sao Paulo',
         'region': 'South America', 'lat': -23.55, 'lon': -46.63, 'address': '198.51.100.77'},
        {'slug': 'fjord-bastion', 'name': 'Fjord bastion', 'kind': 'bastion', 'status': 'active', 'address': '192.0.2.9',
         'host_ref': 'mac-mini.local', 'purpose': 'SSH entry point'}]:
      o.call('POST', '/api/v1/servers', s)


# =============================================================================
# Test-only proxy
# =============================================================================

QA_FILES = {'probe.js': 'text/javascript', 'favicon.html': 'text/html', 'favicon.css': 'text/css'}


class QAState:
  """Hooks and the request log shared by one proxy's handler threads."""

  def __init__(self):
    self.lock = threading.Lock()
    self.fail = []          # [{'path', 'status', 'count'}], fail_held adds 'event', 'timeout', 'method'
    self.stall = []         # [{'path', 'ms', 'count'}]
    self.hold = []          # [{'path', 'count', 'event'}]: forward now, send headers, deliver the body on release
    self.reset_next = False
    self.log = []           # [{'method', 'path', 'start', 'end', 'status'}]
    self.expected = set()   # paths with injected failures or stalls (their console noise is expected)


  def hold_next(self, path, timeout=30, query_re=None, method=None):
    """Hold the next response body for `path` after the server produced it; set the event to release.

    query_re (a full-match regular expression for the query) and method narrow it to one request, so a
    background refresh of the same path (a board-driven transcript reload, a dialog re-read) is not
    the one held by accident."""
    ev = threading.Event()
    with self.lock:
      self.hold.append({'path': path, 'count': 1, 'event': ev, 'timeout': timeout,
                        'query_re': re.compile(query_re) if query_re else None, 'method': method})
    return ev

  def fail_held(self, path, status=503, method=None, timeout=30):
    """Fail the next `path` request with `status` without forwarding it, once the event is set: a write
    that never reaches the server and fails late (the board shows its waiting state meanwhile)."""
    ev = threading.Event()
    with self.lock:
      self.fail.append({'path': path, 'count': 1, 'status': status, 'event': ev, 'timeout': timeout, 'method': method})
      self.expected.add(path)
    return ev

  def take(self, rules, path, query='', method=''):
    with self.lock:
      for r in rules:
        if r['path'] != path or r['count'] <= 0:
          continue
        if r.get('method') and r['method'] != method:
          continue
        if r.get('query_re') is not None and not r['query_re'].fullmatch(query or ''):
          continue
        r['count'] -= 1
        return r
    return None


class _ProxyHandler(BaseHTTPRequestHandler):
  protocol_version = 'HTTP/1.1'
  board = None
  sse = set()
  sse_lock = threading.Lock()

  def log_message(self, *_a):
    pass

  def _serve_qa(self, name):
    path = HERE / 'qa' / name
    if name not in QA_FILES or not path.is_file():
      self.send_error(404)
      return
    data = path.read_bytes()
    self.send_response(200)
    self.send_header('Content-Type', QA_FILES[name] + '; charset=utf-8')
    self.send_header('Content-Length', str(len(data)))
    self.send_header('Cache-Control', 'no-store')
    self.end_headers()
    self.wfile.write(data)

  def _json(self, status, obj):
    body = json.dumps(obj).encode()
    self.send_response(status)
    self.send_header('Content-Type', 'application/json')
    self.send_header('Content-Length', str(len(body)))
    self.send_header('Cache-Control', 'no-store')
    self.end_headers()
    self.wfile.write(body)
    return True

  def _hook(self, name, q):
    qa = self.qa
    one = lambda k, d=None: (q.get(k) or [d])[0]
    if name in ('fail', 'stall'):
      rule = {'path': one('path'), 'count': int(one('count', 1))}
      if name == 'fail':
        rule['status'] = int(one('status', 503))
      else:
        rule['ms'] = int(one('ms', 1500))
      with qa.lock:
        if rule['count'] == 0:               # count=0 disarms every pending rule for that path
          for r in getattr(qa, name):
            if r['path'] == rule['path']:
              r['count'] = 0
        else:
          getattr(qa, name).append(rule)
        qa.expected.add(rule['path'])
      return self._json(200, {'armed': rule})
    if name == 'expect':                       # a deliberate error response (e.g. a 409 under test)
      with qa.lock:
        qa.expected.add(one('path'))
      return self._json(200, {'expected': one('path')})
    if name == 'reset-next':
      qa.reset_next = True
      return self._json(200, {'armed': True})
    if name == 'claim':
      agent = self.board.agents[one('handle')]
      got = agent.call('POST', '/api/v1/deliveries/claim?wait=0')
      ack = one('ack', 'delivered')
      if got.get('lease_id') and ack != 'none':
        agent.call('POST', f"/api/v1/deliveries/{got['lease_id']}/{ack}", {})
      return self._json(200, {'message_id': (got.get('message') or {}).get('id'), 'reason': got.get('reason')})
    if name == 'say':                          # a seeded agent posts a message to the owner
      self.board.agents[one('handle')].call('POST', '/api/v1/messages', {'to': 'owner', 'body': one('text', 'hello')})
      return self._json(200, {'said': True})
    if name == 'group-say':                    # a seeded agent posts into a project or task chat
      self.board.agents[one('handle')].call('POST', f"/api/v1/conversations/{int(one('conv'))}/messages",
                                            {'body': one('text', 'hello')})
      return self._json(200, {'said': True})
    if name == 'react':                        # Stage 5E: a seeded agent adds or removes a reaction
      got = self.board.react(one('handle'), int(one('message')), one('emoji', THUMBS), remove=one('remove') == '1')
      return self._json(200, {'reactions': got.get('reactions')})
    # Stage 5D: the seeded agent itself reports its catalog and acknowledges requests through the real
    # agent routes (PUT /me/model-catalog, POST /me/model-config/ack); the server emits the events.
    if name == 'model':                    # /__qa/model?handle=h&catalog=<json|none>
      raw = one('catalog', 'none')
      agent = self.board.agents[one('handle')]
      out = agent.call('PUT', '/api/v1/me/model-catalog', {'model_catalog': None if raw == 'none' else json.loads(raw)})
      return self._json(200, out)
    if name == 'model-status':             # /__qa/model-status?handle=h&status=s[&error=e]
      agent = self.board.agents[one('handle')]
      req = (agent.call('GET', '/api/v1/me').get('model_control') or {}).get('request')
      if not req:
        return self._json(409, {'error': 'no_active_request'})
      body = {'request_id': req['request_id'], 'status': one('status'), 'error': one('error')}
      if one('status') == 'applied':
        body.update({'model': req.get('desired_model'), 'effort': req.get('desired_effort')})
        # The simulated connector now runs the applied pair and reports it on subsequent heartbeats.
        live = self.board.live[agent.handle]
        live['status'] = {**(live['status'] or {}), 'model': body['model'], 'effort': body['effort']}
        self.board.checkin(agent.handle, **live)
      return self._json(200, agent.call('POST', '/api/v1/me/model-config/ack', body))
    if name == 'log':
      with qa.lock:
        return self._json(200, {'log': list(qa.log), 'expected': sorted(qa.expected)})
    return False

  def _forward(self):
    u = urlsplit(self.path)
    if self.command == 'GET' and u.path.startswith('/static/avatars/'):
      data = self.board.avatar_files.get(u.path[len('/static/avatars/'):])
      if data is not None:
        self.send_response(200)
        self.send_header('Content-Type', 'image/png')
        self.send_header('Content-Length', str(len(data)))
        self.send_header('Cache-Control', 'public, max-age=86400')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.end_headers()
        self.wfile.write(data)
        return
    if u.path.startswith('/__qa/'):
      name = u.path[len('/__qa/'):]
      if self._hook(name, parse_qs(u.query)):
        return
      if name == 'drop-sse':
        with self.sse_lock:
          for sock in list(self.sse):
            try:
              sock.shutdown(2)      # the browser-facing socket: EventSource sees a dropped stream
            except OSError:
              pass
        body = b'{"dropped": true}'
        self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)
        return
      return self._serve_qa(name)
    n = int(self.headers.get('Content-Length') or 0)
    body = self.rfile.read(n) if n else None
    board = self.board
    entry = {'method': self.command, 'path': u.path, 'query': u.query, 'start': time.monotonic(), 'end': None,
             'status': None}
    with self.qa.lock:
      self.qa.log.append(entry)
    failing = self.qa.take(self.qa.fail, u.path, u.query or '', self.command)
    if failing:
      if failing.get('event'):
        failing['event'].wait(failing['timeout'])
      self._json(failing['status'], {'error': 'qa_injected', 'message': f"QA injected {failing['status']}"})
      entry['end'], entry['status'] = time.monotonic(), failing['status']
      return
    stalling = self.qa.take(self.qa.stall, u.path)
    if stalling:
      time.sleep(stalling['ms'] / 1000)
    query = u.query
    if u.path == '/api/v1/events' and self.qa.reset_next:
      self.qa.reset_next = False
      query = 'last=999999999'                 # ahead of the server: it answers with event: reset
    conn = http.client.HTTPConnection('127.0.0.1', board.settings.port, timeout=120)
    headers = {k: v for k, v in self.headers.items() if k.lower() not in ('host', 'cookie', 'origin', 'connection')}
    headers['Host'] = f'127.0.0.1:{board.settings.port}'
    if self.browser_auth:
      if self.headers.get('Cookie'):
        headers['Cookie'] = self.headers['Cookie']
    else:
      headers['Cookie'] = board.owner.cookie
    if self.command not in ('GET', 'HEAD'):
      headers['Origin'] = board.base
    path = u.path + ('?' + query if query and not query.startswith('qa=') else '')
    try:
      self._relay(conn, u, path, body, headers, entry)
    finally:
      conn.close()                        # on every exit, including a browser that hung up mid-write
      if entry['end'] is None:
        entry['end'] = time.monotonic()

  def _relay(self, conn, u, path, body, headers, entry):
    try:
      conn.request(self.command, path, body=body, headers=headers)
      resp = conn.getresponse()
    except OSError:                       # the seeded server already stopped (test teardown)
      entry['end'], entry['status'] = time.monotonic(), 502
      try:
        self._json(502, {'error': 'upstream_gone'})
      except OSError:
        pass
      return
    entry['status'] = resp.status
    is_sse = (resp.getheader('Content-Type') or '').startswith('text/event-stream')
    payload = None if is_sse else resp.read()
    holding = None if is_sse else self.qa.take(self.qa.hold, u.path, u.query or '', self.command)
    if u.path == '/' and 'qa=probe' in (u.query or '') and payload:
      payload = payload.replace(b'</head>', b'<script src="/__qa/probe.js" defer></script>\n</head>')
    self.send_response(resp.status)
    for k, v in resp.getheaders():
      kl = k.lower()
      if kl in ('content-length', 'transfer-encoding', 'connection') or (kl == 'set-cookie' and not self.browser_auth):
        continue
      self.send_header(k, v)
    if is_sse:
      self.send_header('Connection', 'close')
      self.end_headers()
      self.close_connection = True
      with self.sse_lock:
        self.sse.add(self.connection)
      up_sock = getattr(getattr(resp.fp, 'raw', None), '_sock', None) or getattr(conn, 'sock', None)
      wake_r, wake_w = socket.socketpair()
      watcher = None
      if self.connection is not None and up_sock is not None:
        def _watch_client():
          while True:
            try:
              rlist, _, _ = select.select([self.connection, wake_r], [], [])
            except (OSError, ValueError):
              break
            if wake_r in rlist:
              break
            if self.connection in rlist:
              try:
                if not self.connection.recv(1, socket.MSG_PEEK):
                  try:
                    up_sock.shutdown(socket.SHUT_RDWR)
                  except OSError:
                    pass
                  break
              except OSError:
                try:
                  up_sock.shutdown(socket.SHUT_RDWR)
                except OSError:
                  pass
                break
              break
        watcher = threading.Thread(target=_watch_client, daemon=True)
        watcher.start()
      try:
        while True:
          chunk = resp.read1(4096)
          if not chunk:
            break
          self.wfile.write(chunk)
          self.wfile.flush()
      except (OSError, ValueError):
        pass
      finally:
        try:
          wake_w.send(b'1')
        except OSError:
          pass
        if watcher is not None:
          watcher.join(timeout=1.0)
        for s in (wake_r, wake_w):
          try:
            s.close()
          except OSError:
            pass
        with self.sse_lock:
          self.sse.discard(self.connection)
      return
    if self.command == 'HEAD':
      up_len = resp.getheader('Content-Length')
      if up_len is not None:
        self.send_header('Content-Length', up_len)
      self.end_headers()
      return
    self.send_header('Content-Length', str(len(payload)))
    self.end_headers()
    if holding:
      # The server already answered and the browser has the headers; the body waits for the
      # release, so this response resolves after any newer request for the same resource.
      self.wfile.flush()
      entry['held'] = True
      holding['event'].wait(holding['timeout'])
      entry['held'] = False
    self.wfile.write(payload)


  do_HEAD = do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = _forward


class _QuietServer(ThreadingHTTPServer):
  daemon_threads = True

  def handle_error(self, request, client_address):
    # Browsers drop idle keep-alive connections at will; only report real handler errors.
    if isinstance(sys.exc_info()[1], OSError):
      return
    super().handle_error(request, client_address)


class QAProxy:
  def __init__(self, board, *, browser_auth=False):
    self.qa = QAState()
    handler = type('BoundProxy', (_ProxyHandler,), {'board': board, 'sse': set(), 'sse_lock': threading.Lock(),
                                                    'qa': self.qa, 'browser_auth': browser_auth})
    self.httpd = _QuietServer(('127.0.0.1', 0), handler)
    self.base = f'http://127.0.0.1:{self.httpd.server_address[1]}'
    threading.Thread(target=self.httpd.serve_forever, kwargs={'poll_interval': 0.05}, daemon=True).start()

  def close(self):
    self.httpd.shutdown()
    self.httpd.server_close()


if __name__ == '__main__':
  # Manual QA: python3 -B server/tests/js/qa_board.py  -> prints a URL to open in a browser.
  b = SeededBoard().seed()
  p = QAProxy(b)
  print('board', b.base, 'proxy (signed in):', p.base, flush=True)
  try:
    threading.Event().wait()
  except KeyboardInterrupt:
    p.close()
    b.close()
