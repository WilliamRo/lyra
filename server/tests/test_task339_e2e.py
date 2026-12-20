"""Task #339 end-to-end tests: Threads with breathing ∞ avatar, Open/Closed states, counts, Guest parity, and conversions."""

from http import HTTPStatus
import http.client
import json
import os
from pathlib import Path
import re
import socket
import sys
import threading
import unittest
from urllib.parse import parse_qs, urlsplit

TESTS = Path(__file__).resolve().parent
for path in (TESTS.parent, TESTS, TESTS / 'js'):
  if str(path) not in sys.path:
    sys.path.insert(0, str(path))

import qa_board
import test_board_e2e as board
from browser_fixtures import BrowserHTTPServer, bind_for_chrome
from cdp import Chrome

SHOTS_DIR = Path(os.environ['LYRA_TASK339_SHOTS_DIR']) if os.environ.get('LYRA_TASK339_SHOTS_DIR') else None
TASK_STATES = ('open', 'planning', 'in_progress', 'in_review', 'blocked', 'done', 'cancelled')


class ThreadContractOverlay:
  """In-test simulation of Task #339 server contract (falls back cleanly when server lacks Thread columns)."""

  def __init__(self, home):
    self.home = home
    self.lock = threading.RLock()
    projs = home.owner.call('GET', '/api/v1/projects')['projects']
    self.native_threads = any('kind' in t for p in projs for t in (p.get('tasks') or []))
    self.threads = {}
    self.alias_to_real = {}
    self.real_to_alias = {}
    self.live_replies = {}
    self.conv_to_real_tid = {}
    self.busy_elsewhere = {}
    self.force_error = {}
    self.patch_hook = None
    self.requests = []

  def set_alias(self, real_id, alias_id):
    with self.lock:
      self.alias_to_real[int(alias_id)] = int(real_id)
      self.real_to_alias[int(real_id)] = int(alias_id)

  def _real_id_locked(self, tid):
    return self.alias_to_real.get(int(tid), int(tid))

  def _public_id_locked(self, tid):
    return self.real_to_alias.get(int(tid), int(tid))

  def _rewrite_path_locked(self, path):
    m = re.fullmatch(r'/api/v1/tasks/(\d+)', path)
    if m:
      return f'/api/v1/tasks/{self._real_id_locked(m.group(1))}'
    return path

  def real_id(self, tid):
    with self.lock:
      return self._real_id_locked(tid)

  def public_id(self, tid):
    with self.lock:
      return self._public_id_locked(tid)

  def seed_thread(self, tid, status='open', restore_preview=None):
    with self.lock:
      self.threads[int(tid)] = {
        'kind': 'thread',
        'status': status,
        'restore_preview': restore_preview,
        'version_offset': 0,
      }

  def state_for(self, real_tid):
    return self.threads.setdefault(int(real_tid), {
      'kind': 'task',
      'status': 'open',
      'restore_preview': None,
      'version_offset': 0,
    })

  def rewrite_path(self, path):
    with self.lock:
      return self._rewrite_path_locked(path)

  def transform_task(self, t, *, include_rp=False):
    if not isinstance(t, dict) or 'id' not in t:
      return t
    real_tid = int(t['id'])
    if not self.native_threads:
      st = self.threads.get(real_tid)
      if st:
        t['version'] = int(t.get('version') or 1) + st.get('version_offset', 0)
      if st and st.get('kind') == 'thread':
        t['kind'] = 'thread'
        t['status'] = st['status']
        t['priority'] = None
        t['blocked_reason'] = None
        t['watchdog'] = None
        t['active_worker'] = None
        t['active_worker_principal_id'] = None
        t['current_work'] = None
        if include_rp:
          t['restore_preview'] = st.get('restore_preview')
      else:
        t['kind'] = 'task'
        if include_rp and 'restore_preview' not in t:
          t['restore_preview'] = None
    cid = t.get('conversation_id')
    if cid is not None:
      self.conv_to_real_tid[int(cid)] = real_tid
    if cid is not None and int(cid) in self.live_replies:
      t['now'] = [{'agent_id': aid, 'agent': {'id': aid, 'handle': hdl, 'display_name': name}}
                  for hdl, aid, name in self.live_replies[int(cid)]]
    t['id'] = self._public_id_locked(real_tid)
    return t

  def transform_project(self, p):
    if not isinstance(p, dict):
      return p
    tasks = p.get('tasks') or []
    for t in tasks:
      self.transform_task(t, include_rp=False)
    if not self.native_threads:
      counts = {'total': 0, **{k: 0 for k in TASK_STATES}}
      for t in tasks:
        if t.get('kind') == 'thread':
          continue
        counts['total'] += 1
        st = t.get('status')
        if st in counts:
          counts[st] += 1
      p['task_counts'] = counts
    return p

  def transform_conv(self, c):
    if not isinstance(c, dict):
      return c
    if c.get('task_id') is not None:
      c['task_id'] = self._public_id_locked(c['task_id'])
    return c

  def transform_payload(self, path, raw_bytes):
    if not raw_bytes or not raw_bytes.lstrip().startswith(b'{'):
      return raw_bytes
    data = json.loads(raw_bytes.decode('utf-8'))
    with self.lock:
      self._transform_obj(data)
    return json.dumps(data).encode('utf-8')

  def _transform_obj(self, data):
    if not isinstance(data, dict):
      return
    if isinstance(data.get('task'), dict):
      self.transform_task(data['task'], include_rp=True)
    if isinstance(data.get('project'), dict):
      self.transform_project(data['project'])
    if isinstance(data.get('projects'), list):
      for p in data['projects']:
        self.transform_project(p)
    if isinstance(data.get('board'), dict):
      self._transform_obj(data['board'])
    if isinstance(data.get('slices'), dict):
      self._transform_obj(data['slices'])
    if isinstance(data.get('conversations'), list):
      for c in data['conversations']:
        self.transform_conv(c)
    if isinstance(data.get('conversation'), dict):
      self.transform_conv(data['conversation'])
    if isinstance(data.get('agents'), (list, dict)):
      active_by_aid = {}
      for cid, reps in self.live_replies.items():
        for _hdl, aid, _name in reps:
          active_by_aid[aid] = cid
      pairs = ((a.get('id'), a) for a in data['agents']) if isinstance(data['agents'], list) else (
        (int(k), a) for k, a in data['agents'].items())
      for aid, a in pairs:
        if not isinstance(a, dict):
          continue
        if aid in active_by_aid:
          a['status'] = 'admitted'
          a['presence'] = dict(a.get('presence') or {}, effective_status='working')
          a['current_work'] = {'conversation_id': active_by_aid[aid]}
        elif aid in self.busy_elsewhere:
          a['status'] = 'admitted'
          a['presence'] = dict(a.get('presence') or {}, effective_status='working',
                               effective_since=self.busy_elsewhere[aid])
          a['current_work'] = None
    if isinstance(data.get('task_work'), dict):
      remapped = {}
      for k, entry in data['task_work'].items():
        pub = str(self._public_id_locked(int(k)))
        remapped[pub] = entry
      for cid, reps in self.live_replies.items():
        real_tid = self.conv_to_real_tid.get(int(cid))
        if real_tid is not None:
          pub = str(self._public_id_locked(real_tid))
          remapped[pub] = dict(remapped.get(pub) or {}, now=[{'agent_id': aid} for _hdl, aid, _name in reps])
      data['task_work'] = remapped

  def handle_write(self, method, raw_path, body_bytes):
    u = urlsplit(raw_path)
    data = json.loads(body_bytes.decode('utf-8')) if body_bytes else {}
    hook = None
    with self.lock:
      rewritten = self._rewrite_path_locked(u.path)
      self.requests.append((method, u.path, data))
      err = self.force_error.pop((method, u.path), None) or self.force_error.pop((method, rewritten), None)
      if err:
        code, payload = err
        return code, payload
      if self.native_threads:
        hook = self.patch_hook if method == 'PATCH' else None
        if hook is None:
          return None
      else:
        m = re.fullmatch(r'/api/v1/tasks/(\d+)', u.path)
        real_tid = self._real_id_locked(m.group(1)) if (method == 'PATCH' and m) else None
    if hook is not None:
      res = hook(u.path, data)
      if res is not None:
        return res
    if self.native_threads:
      return None

    if method == 'POST' and re.fullmatch(r'/api/v1/projects/\d+/tasks', u.path):
      if data.get('kind') != 'thread':
        return None
      up = dict(data)
      target_status = 'closed' if data.get('status') == 'closed' else 'open'
      up.pop('kind', None)
      up['status'] = 'done' if target_status == 'closed' else 'open'
      up['priority'] = 1
      up['watchdog_enabled'] = False
      res = self.home.owner.call('POST', u.path, up)
      t = res['task']
      with self.lock:
        self.threads[int(t['id'])] = {
          'kind': 'thread',
          'status': target_status,
          'restore_preview': None,
          'version_offset': 0,
        }
        self.transform_task(t, include_rp=True)
      return 201, res

    if method == 'PATCH' and real_tid is not None:
      upstream = self.home.owner.call('GET', f'/api/v1/tasks/{real_tid}')['task']
      with self.lock:
        st = self.state_for(real_tid)
        effective_ver = int(upstream.get('version') or 1) + st['version_offset']
        if 'expected_version' in data and int(data['expected_version']) != effective_ver:
          return 409, {'error': 'version_conflict', 'message': 'Version conflict'}
        target_kind = data.get('kind', st['kind'])
        converting_to_thread = st['kind'] != 'thread' and target_kind == 'thread'
        converting_to_task = st['kind'] == 'thread' and target_kind == 'task'

        if converting_to_thread:
          wd = upstream.get('watchdog') or {}
          st['restore_preview'] = {
            'status': upstream['status'],
            'priority': upstream['priority'],
            'blocked_reason': upstream.get('blocked_reason'),
            'watchdog_enabled': bool(wd.get('enabled')),
            'watchdog_idle_sec': wd.get('idle_sec'),
          }
          st['kind'] = 'thread'
          next_st = data.get('status') or ('closed' if upstream['status'] in ('done', 'cancelled') else 'open')
          st['status'] = 'closed' if next_st == 'closed' else 'open'
          up = {'expected_version': upstream['version'],
                'status': 'done' if st['status'] == 'closed' else 'open'}
          for k in ('title', 'description', 'assignee_ids', 'leader_principal_id'):
            if k in data:
              up[k] = data[k]
          out = self.home.owner.call('PATCH', f'/api/v1/tasks/{real_tid}', up)
          st['version_offset'] += 1
          self.transform_task(out['task'], include_rp=True)
          return 200, out

        if converting_to_task:
          rp = st.get('restore_preview') or {'status': 'open', 'priority': 1, 'blocked_reason': None,
                                             'watchdog_enabled': False, 'watchdog_idle_sec': None}
          next_status = data.get('status', rp.get('status') or 'open')
          next_prio = data.get('priority', rp.get('priority') if rp.get('priority') is not None else 1)
          up = {
            'expected_version': upstream['version'],
            'status': next_status,
            'priority': next_prio,
            'blocked_reason': data.get('blocked_reason', rp.get('blocked_reason')) if next_status == 'blocked' else None,
            'watchdog_enabled': data.get('watchdog_enabled', bool(rp.get('watchdog_enabled'))),
          }
          idle = data.get('watchdog_idle_sec', rp.get('watchdog_idle_sec'))
          if idle is not None:
            up['watchdog_idle_sec'] = idle
          for k in ('title', 'description', 'assignee_ids', 'leader_principal_id'):
            if k in data:
              up[k] = data[k]
          out = self.home.owner.call('PATCH', f'/api/v1/tasks/{real_tid}', up)
          st['kind'] = 'task'
          st['restore_preview'] = None
          st['version_offset'] += 1
          self.transform_task(out['task'], include_rp=True)
          return 200, out

        if st['kind'] == 'thread':
          if 'status' in data:
            st['status'] = 'closed' if data['status'] == 'closed' else 'open'
          up = {'expected_version': upstream['version'],
                'status': 'done' if st['status'] == 'closed' else 'open'}
          for k in ('title', 'description', 'assignee_ids', 'leader_principal_id'):
            if k in data:
              up[k] = data[k]
          out = self.home.owner.call('PATCH', f'/api/v1/tasks/{real_tid}', up)
          st['version_offset'] += 1
          self.transform_task(out['task'], include_rp=True)
          return 200, out

        # Regular Task write when offset > 0: keep upstream expected_version aligned.
        if st['version_offset'] and 'expected_version' in data:
          up = dict(data)
          up.pop('kind', None)
          up['expected_version'] = upstream['version']
          out = self.home.owner.call('PATCH', f'/api/v1/tasks/{real_tid}', up)
          self.transform_task(out['task'], include_rp=True)
          return 200, out
    return None


class _ContractHandler(qa_board._ProxyHandler):
  def _forward(self):
    u = urlsplit(self.path)
    if self.command in ('POST', 'PATCH') and not self.browser_auth and (
        re.fullmatch(r'/api/v1/projects/\d+/tasks', u.path) or re.fullmatch(r'/api/v1/tasks/\d+', u.path)):
      n = int(self.headers.get('Content-Length') or 0)
      body = self.rfile.read(n) if n else None
      entry = {'method': self.command, 'path': u.path, 'query': u.query,
               'start': qa_board.time.monotonic(), 'end': None, 'status': None}
      with self.qa.lock:
        self.qa.log.append(entry)
      failing = self.qa.take(self.qa.fail, u.path, u.query or '', self.command)
      if failing:
        if failing.get('event'):
          failing['event'].wait(failing['timeout'])
        self._json(failing['status'], {'error': 'qa_injected', 'message': f"QA injected {failing['status']}"})
        entry['end'], entry['status'] = qa_board.time.monotonic(), failing['status']
        return
      res = self.overlay.handle_write(self.command, self.path, body)
      if res is not None:
        code, payload_obj = res
        holding = self.qa.take(self.qa.hold, u.path, u.query or '', self.command)
        payload = json.dumps(payload_obj).encode('utf-8')
        self.send_response(code)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(payload)))
        self.end_headers()
        if holding:
          self.wfile.flush()
          entry['held'] = True
          holding['event'].wait(holding['timeout'])
          entry['held'] = False
        self.wfile.write(payload)
        entry['end'], entry['status'] = qa_board.time.monotonic(), code
        return
      # Fallback to standard forward if handle_write declined (normal POST task create).
      conn = http.client.HTTPConnection('127.0.0.1', self.board.settings.port, timeout=120)
      headers = {k: v for k, v in self.headers.items() if k.lower() not in ('host', 'cookie', 'origin', 'connection')}
      headers['Host'] = f'127.0.0.1:{self.board.settings.port}'
      headers['Cookie'] = self.board.owner.cookie
      headers['Origin'] = self.board.base
      try:
        self._relay(conn, u, u.path + ('?' + u.query if u.query else ''), body, headers, entry)
      finally:
        conn.close()
        if entry['end'] is None:
          entry['end'] = qa_board.time.monotonic()
      return
    return super()._forward()

  do_HEAD = do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = _forward

  def _relay(self, conn, u, path, body, headers, entry):
    if u.path.startswith('/api/v1/'):
      headers = {k: v for k, v in headers.items() if k.lower() != 'if-none-match'}
    real_path = path
    if u.path.startswith('/api/v1/tasks/'):
      rewritten = self.overlay.rewrite_path(u.path)
      if rewritten != u.path:
        real_path = rewritten + path[len(u.path):]
    try:
      conn.request(self.command, real_path, body=body, headers=headers)
      resp = conn.getresponse()
    except OSError:
      entry['end'], entry['status'] = qa_board.time.monotonic(), 502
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
    if not is_sse and resp.status in (200, 201) and u.path.startswith('/api/v1/'):
      payload = self.overlay.transform_payload(u.path, payload)
    self.send_response(resp.status)
    for k, v in resp.getheaders():
      kl = k.lower()
      if kl in ('content-length', 'transfer-encoding', 'connection') or (kl == 'set-cookie' and not self.browser_auth):
        continue
      if kl == 'etag' and u.path.startswith('/api/v1/'):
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
              rlist, _, _ = qa_board.select.select([self.connection, wake_r], [], [])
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
      self.wfile.flush()
      entry['held'] = True
      holding['event'].wait(holding['timeout'])
      entry['held'] = False
    self.wfile.write(payload)


class ThreadContractProxy:
  def __init__(self, board_obj, overlay, *, browser_auth=False):
    self.qa = qa_board.QAState()
    handler = type('BoundContractProxy', (_ContractHandler,), {
      'board': board_obj, 'sse': set(), 'sse_lock': threading.Lock(),
      'qa': self.qa, 'browser_auth': browser_auth, 'overlay': overlay,
    })
    self.httpd = bind_for_chrome(BrowserHTTPServer, ('127.0.0.1', 0), handler)
    self.base = f'http://127.0.0.1:{self.httpd.server_address[1]}'
    threading.Thread(target=self.httpd.serve_forever, kwargs={'poll_interval': 0.05}, daemon=True).start()

  def close(self):
    self.httpd.shutdown()
    self.httpd.server_close()


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task339E2E(unittest.TestCase):
  board_point = board.WiredBoardTests.board_point
  board_click = board.WiredBoardTests.board_click
  click = board.WiredBoardTests.board_click
  guest_browser = board.WiredBoardTests.guest_browser
  board_signin = board.WiredBoardTests.board_signin

  def _setup_board(self):
    home = board.SeededBoard()
    self.addCleanup(home.close)
    home.seed()
    overlay = ThreadContractOverlay(home)
    self.assertTrue(overlay.native_threads, 'The integrated browser tests must use the real Thread API')
    proxy = ThreadContractProxy(home, overlay)
    self.addCleanup(proxy.close)
    return home, overlay, proxy

  def _new_task(self, home, title, *, status='open', priority=1, assignees=None, blocked_reason=None, watchdog=False, pid=None):
    body = {
      'title': title,
      'status': status,
      'priority': priority,
      'assignee_ids': assignees or [home.ids['gem'], home.ids['dario']],
      'leader_principal_id': (assignees or [home.ids['gem']])[0],
      'watchdog_enabled': watchdog,
    }
    if blocked_reason:
      body['blocked_reason'] = blocked_reason
    return home.owner.call('POST', f'/api/v1/projects/{pid or home.project_id}/tasks', body)['task']

  def _new_thread(self, home, overlay, title, *, status='open', pid=None, assignees=None):
    team = assignees or [home.ids['gem'], home.ids['dario']]
    if overlay.native_threads:
      return home.owner.call('POST', f'/api/v1/projects/{pid or home.project_id}/tasks', {
        'title': title,
        'kind': 'thread',
        'status': status,
        'assignee_ids': team,
        'leader_principal_id': team[0],
      })['task']
    t = self._new_task(home, title, pid=pid, assignees=team)
    overlay.seed_thread(t['id'], status)
    return {**t, 'kind': 'thread', 'status': status, 'priority': None}

  def test_overlay_write_path_no_deadlock(self):
    home, overlay, _proxy = self._setup_board()
    # Exercise the legacy overlay only in its lock regression, even on a schema 47 backend.
    overlay.native_threads = False
    t = self._new_task(home, 'Alias deadlock regression check')
    overlay.set_alias(t['id'], 2041)
    result = []
    err = []

    def worker():
      try:
        out = overlay.handle_write('PATCH', '/api/v1/tasks/2041',
                                   json.dumps({'kind': 'thread', 'status': 'open', 'expected_version': t['version']}).encode())
        result.append(out)
      except BaseException as exc:
        err.append(exc)

    th = threading.Thread(target=worker, daemon=True)
    th.start()
    th.join(timeout=2.0)
    self.assertFalse(th.is_alive(), 'ThreadContractOverlay.handle_write deadlocked on nested lock')
    self.assertEqual(err, [])
    self.assertEqual(result[0][0], 200)
    self.assertEqual(result[0][1]['task']['kind'], 'thread')
    self.assertEqual(result[0][1]['task']['id'], 2041)

  def _open_owner(self, proxy, w=1440, h=900, theme='light', *, save_data=False):
    c = Chrome().open_page(w, h, mobile=(w < 960))
    self.addCleanup(c.close)
    c.send('Emulation.setEmulatedMedia', {'features': [{'name': 'prefers-color-scheme', 'value': theme}]})
    if save_data:
      c.send('Page.addScriptToEvaluateOnNewDocument', {
        'source': "Object.defineProperty(navigator, 'connection', {value:{saveData:true}, configurable:true});",
      })
    board.qa_shots._start(c, proxy.base)
    c.wait_for("!!S.board && $('live').classList.contains('on')", timeout=10)
    return c

  def test_thread_visuals_desktop_and_phone_light_dark(self):
    home, overlay, proxy = self._setup_board()
    pid = home.project_id
    if SHOTS_DIR:
      SHOTS_DIR.mkdir(parents=True, exist_ok=True)

    task_ord = self._new_task(home, 'Sprint release gate check', status='planning', priority=2)
    th_live = self._new_thread(home, overlay, 'Architecture notes (#2041)', status='open')
    overlay.set_alias(th_live['id'], 2041)
    overlay.live_replies[th_live['conversation_id']] = [('gem', home.ids['gem'], 'Gem')]

    th_open = self._new_thread(home, overlay, 'Weekly research cadence', status='open')

    th_closed = self._new_thread(home, overlay, 'Q3 retrospective archive', status='closed')
    spec = {'title': 'Publish retro notes?', 'can_answer': 'owner',
            'questions': [{'id': 'ok', 'label': 'Publish?', 'type': 'choice', 'options': ['Yes', 'No']}]}
    home.agents['gem'].call('POST', f"/api/v1/conversations/{task_ord['conversation_id']}/messages",
                            {'body': 'Release checklist ready for final gate review.'})
    home.agents['gem'].call('POST', f"/api/v1/conversations/{th_open['conversation_id']}/messages",
                            {'body': 'Open thread tracking weekly cadence notes.'})
    home.agents['gem'].call('POST', f"/api/v1/conversations/{th_closed['conversation_id']}/messages",
                            {'body': '```lyra-questions\n' + json.dumps(spec) + '\n```'})
    home.agents['gem'].call('POST', f"/api/v1/conversations/{th_live['conversation_id']}/messages",
                            {'body': 'Summarizing options for the next architecture round.'})

    for w, h, theme, open_conv_id, shot_name in [
      (1440, 900, 'light', th_live['conversation_id'], 'desktop-light.png'),
      (1440, 900, 'dark', th_closed['conversation_id'], 'desktop-dark.png'),
      (390, 844, 'light', th_live['conversation_id'], 'phone-light.png'),
      (390, 844, 'dark', th_closed['conversation_id'], 'phone-dark.png'),
    ]:
      c = self._open_owner(proxy, w, h, theme)
      c.eval("setConvTab('group')")
      c.eval(f"toggleProject({pid}, true)")
      c.wait_for(f"!!document.querySelector('.conv-row[data-conv-id=\"{th_live['conversation_id']}\"] .task-badge.is-thread.is-live')", timeout=8)
      row_metrics = c.eval(f"""(() => {{
        const rowLive = document.querySelector('.conv-row[data-conv-id="{th_live["conversation_id"]}"]');
        const rowOpen = document.querySelector('.conv-row[data-conv-id="{th_open["conversation_id"]}"]');
        const rowClosed = document.querySelector('.conv-row[data-conv-id="{th_closed["conversation_id"]}"]');
        const rowTask = document.querySelector('.conv-row[data-conv-id="{task_ord["conversation_id"]}"]');
        const bLive = rowLive.querySelector('.task-badge.is-thread');
        const svgLive = bLive.querySelector('.tb-inf svg');
        const svgIdle = rowOpen.querySelector('.task-badge.is-thread .tb-inf svg');
        const num2041 = bLive.querySelector('.tb-num');
        return {{
          rowBadgeRect: {{ w: Math.round(bLive.getBoundingClientRect().width), h: Math.round(bLive.getBoundingClientRect().height) }},
          rowIdleSvgRect: {{ w: Math.round(svgIdle.getBoundingClientRect().width), h: Math.round(svgIdle.getBoundingClientRect().height) }},
          rowLiveSvgAttrs: {{ w: svgLive.getAttribute('width'), h: svgLive.getAttribute('height') }},
          rowLiveSvgWidth: Math.round(svgLive.getBoundingClientRect().width),
          rowCornerStatus: !!bLive.querySelector('.tb-status'),
          num2041Long: num2041.classList.contains('long') && num2041.textContent === '#2041',
          num2041Clip: num2041.scrollWidth > num2041.clientWidth + 1,
          openIdleNotLive: !rowOpen.querySelector('.task-badge').classList.contains('is-live'),
          closedOpacity: parseFloat(getComputedStyle(rowClosed.querySelector('.task-badge')).opacity),
          closedRowPill: !!rowClosed.querySelector('.thread-closed-pill'),
          taskRowNormalBadge: !!rowTask.querySelector('.task-badge:not(.is-thread) .tb-prio'),
          listOverflow: document.documentElement.scrollWidth > window.innerWidth,
        }};
      }})()""")

      c.eval(f"openConv({open_conv_id}, {{user:true}})")
      c.wait_for(f"S.msgsConvId === {open_conv_id} && !!document.querySelector('#conv-header .task-badge.is-thread')", timeout=8)

      hdr_metrics = c.eval("""(() => {
        const hdr = $('conv-header');
        const hBtn = hdr.querySelector('.task-badge-btn.is-thread');
        const hBadge = hBtn.querySelector('.task-badge.is-thread');
        const hSvg = hBadge.querySelector('.tb-inf svg');
        const hClosedPill = hdr.querySelector('.thread-closed-pill');
        const hTitle = hdr.querySelector('.who-name > span:first-child');
        return {
          hdrH: Math.round(hdr.getBoundingClientRect().height),
          hdrTitleRect: hTitle ? { w: Math.round(hTitle.getBoundingClientRect().width), h: Math.round(hTitle.getBoundingClientRect().height) } : null,
          hdrBadgeRect: { w: Math.round(hBadge.getBoundingClientRect().width), h: Math.round(hBadge.getBoundingClientRect().height) },
          hdrSvgAttrs: { w: hSvg.getAttribute('width'), h: hSvg.getAttribute('height') },
          hdrSvgRect: { w: Math.round(hSvg.getBoundingClientRect().width), h: Math.round(hSvg.getBoundingClientRect().height) },
          hdrBtnRect: { w: Math.round(hBtn.getBoundingClientRect().width), h: Math.round(hBtn.getBoundingClientRect().height) },
          hdrClosedPillVisible: !!hClosedPill && hClosedPill.offsetWidth > 0 && getComputedStyle(hClosedPill).display !== 'none',
          overflow: document.documentElement.scrollWidth > window.innerWidth,
        };
      })()""")

      self.assertEqual(row_metrics['rowBadgeRect'], {'w': 38, 'h': 28}, (theme, w, row_metrics))
      self.assertEqual(row_metrics['rowIdleSvgRect'], {'w': 14, 'h': 7}, (theme, w, row_metrics))
      self.assertEqual(row_metrics['rowLiveSvgAttrs'], {'w': '14', 'h': '7'}, (theme, w, row_metrics))
      self.assertIn(row_metrics['rowLiveSvgWidth'], (13, 14), (theme, w, row_metrics))
      self.assertFalse(row_metrics['rowCornerStatus'])
      self.assertTrue(row_metrics['num2041Long'])
      self.assertFalse(row_metrics['num2041Clip'], row_metrics)
      self.assertTrue(row_metrics['openIdleNotLive'])
      self.assertAlmostEqual(row_metrics['closedOpacity'], 0.8, places=2)
      self.assertTrue(row_metrics['closedRowPill'])
      self.assertTrue(row_metrics['taskRowNormalBadge'])
      self.assertFalse(row_metrics['listOverflow'], (theme, w, row_metrics))
      self.assertLessEqual(hdr_metrics['hdrH'], 64, hdr_metrics)
      self.assertIsNotNone(hdr_metrics['hdrTitleRect'])
      self.assertGreater(hdr_metrics['hdrTitleRect']['w'], 40, hdr_metrics)
      self.assertGreater(hdr_metrics['hdrTitleRect']['h'], 10, hdr_metrics)
      self.assertEqual(hdr_metrics['hdrBadgeRect'], {'w': 42, 'h': 32}, (theme, w, hdr_metrics))
      self.assertEqual(hdr_metrics['hdrSvgAttrs'], {'w': '16', 'h': '8'}, (theme, w, hdr_metrics))
      if open_conv_id == th_closed['conversation_id']:
        self.assertEqual(hdr_metrics['hdrSvgRect'], {'w': 16, 'h': 8}, (theme, w, hdr_metrics))
      else:
        self.assertIn(hdr_metrics['hdrSvgRect']['w'], (15, 16), (theme, w, hdr_metrics))
      if w < 640:
        self.assertGreaterEqual(hdr_metrics['hdrBtnRect']['w'], 44, hdr_metrics)
        self.assertGreaterEqual(hdr_metrics['hdrBtnRect']['h'], 44, hdr_metrics)
      if open_conv_id == th_closed['conversation_id']:
        self.assertTrue(hdr_metrics['hdrClosedPillVisible'], hdr_metrics)
      self.assertFalse(hdr_metrics['overflow'], (theme, w, hdr_metrics))
      if SHOTS_DIR:
        c.screenshot(str(SHOTS_DIR / shot_name))
      self.assertEqual(c.console_problems(), [])

  def test_thread_breathing_settle_cancel_continuity_and_reduced_motion(self):
    home, overlay, proxy = self._setup_board()
    pid = home.project_id
    th_a = self._new_thread(home, overlay, 'Live breath continuity thread', status='open')
    th_b = self._new_thread(home, overlay, 'Idle neighbor thread', status='open')
    cid_a = th_a['conversation_id']
    cid_b = th_b['conversation_id']

    # Post last message as gem so busy_elsewhere triggers kind === 'work'.
    msg = home.agents['gem'].call('POST', f'/api/v1/conversations/{cid_a}/messages', {'body': 'Posted earlier.'})['message']
    overlay.busy_elsewhere[home.ids['gem']] = msg['created_at'] - 5

    c = self._open_owner(proxy, 1440, 900, 'light')
    c.eval(f"toggleProject({pid}, true); openConv({cid_a}, {{user:true}})")
    c.wait_for(f"S.msgsConvId === {cid_a} && !!document.querySelector('#conv-header .task-badge.is-thread')", timeout=8)

    # 1. Working elsewhere (kind === 'work') must NOT breathe the Thread or draw .conv-working bar.
    work_state = c.eval(f"""(() => {{
      const row = document.querySelector('.conv-row[data-conv-id="{cid_a}"]');
      const hb = document.querySelector('#conv-header .task-badge.is-thread');
      return {{
        rowLive: row.querySelector('.task-badge.is-thread').classList.contains('is-live'),
        rowWorkingDot: !!row.querySelector('.conv-working'),
        hdrLive: hb.classList.contains('is-live'),
      }};
    }})()""")
    self.assertEqual(work_state, {'rowLive': False, 'rowWorkingDot': False, 'hdrLive': False})

    # 2. Actual reply in conv_id A starts breathing in both Chats row & open Header, keeps focus + open menu.
    overlay.busy_elsewhere.clear()
    overlay.live_replies[cid_a] = [('gem', home.ids['gem'], 'Gem')]
    c.eval("schedule({board:true})")
    c.wait_for(f"!!document.querySelector('.conv-row[data-conv-id=\"{cid_a}\"] .task-badge.is-thread.is-live') && !!document.querySelector('#conv-header .task-badge.is-thread.is-live')", timeout=8)

    # Focus header badge button and open Thread controls menu before 2nd responder joins.
    self.click(c, '#conv-header .task-badge-btn.is-thread')
    c.wait_for("!$('task-prio-menu').hidden", timeout=4)
    c.wait_for(f"(document.querySelector('.conv-row[data-conv-id=\"{cid_a}\"] .tb-inf')?.getAnimations()[0]?.currentTime || 0) >= 220", timeout=4)

    anim_info = c.eval(f"""(() => {{
      const rowBadge = document.querySelector('.conv-row[data-conv-id="{cid_a}"] .task-badge.is-thread');
      const rowInf = rowBadge.querySelector('.tb-inf');
      const csInf = getComputedStyle(rowInf);
      const csBadge = getComputedStyle(rowBadge);
      const hdrInf = document.querySelector('#conv-header .task-badge.is-thread .tb-inf');
      return {{
        rowAnim: csInf.animationName,
        rowDur: csInf.animationDuration,
        badgeAnim: csBadge.animationName,
        rowOpacity: parseFloat(csInf.opacity),
        rowCt: rowInf.getAnimations()[0]?.currentTime || 0,
        hdrCt: hdrInf.getAnimations()[0]?.currentTime || 0,
        hdrTip: document.querySelector('#conv-header .task-badge.is-thread').dataset.tip,
      }};
    }})()""")
    self.assertEqual(anim_info['rowAnim'], 'lyra-thread-breathe')
    self.assertEqual(anim_info['rowDur'], '2.4s')
    self.assertEqual(anim_info['badgeAnim'], 'none')
    self.assertGreaterEqual(anim_info['rowOpacity'], 0.61)

    # 3. Second responder joins: breathing phase stays continuous (>= previous ct) & menu stays open/anchored.
    overlay.live_replies[cid_a] = [('gem', home.ids['gem'], 'Gem'), ('dario', home.ids['dario'], 'Dario')]
    c.eval("schedule({board:true})")
    c.wait_for(f"(document.querySelector('#conv-header .task-badge.is-thread')?.dataset.tip || '').includes('2 replying')", timeout=8)
    after_join = c.eval(f"""(() => {{
      const rowInf = document.querySelector('.conv-row[data-conv-id="{cid_a}"] .tb-inf');
      const hdrInf = document.querySelector('#conv-header .task-badge.is-thread .tb-inf');
      return {{
        rowCt: rowInf.getAnimations().find(a => a.animationName === 'lyra-thread-breathe')?.currentTime || 0,
        hdrCt: hdrInf.getAnimations().find(a => a.animationName === 'lyra-thread-breathe')?.currentTime || 0,
        menuOpen: !$('task-prio-menu').hidden && !!S.taskPrioMenu?.anchor?.isConnected,
        btnAria: document.querySelector('#conv-header .task-badge-btn')?.getAttribute('aria-label') || '',
      }};
    }})()""")
    self.assertGreaterEqual(after_join['rowCt'], anim_info['rowCt'] - 20, (anim_info, after_join))
    self.assertGreaterEqual(after_join['hdrCt'], anim_info['hdrCt'] - 20, (anim_info, after_join))
    self.assertTrue(after_join['menuOpen'])
    self.assertIn('2 replying', after_join['btnAria'])

    # 4. Last reply completes -> immediate .is-live drop + <= 400ms WAAPI settle -> settled idle state.
    overlay.live_replies.pop(cid_a, None)
    c.eval("schedule({board:true})")
    c.wait_for(f"!document.querySelector('#conv-header .task-badge.is-thread.is-live') && !!document.querySelector('#conv-header .tb-inf')?._settle", timeout=8)
    settle_meta = c.eval(f"""(() => {{
      const hdrInf = document.querySelector('#conv-header .tb-inf');
      const rowInf = document.querySelector('.conv-row[data-conv-id="{cid_a}"] .tb-inf');
      return {{
        rowLive: document.querySelector('.conv-row[data-conv-id="{cid_a}"] .task-badge.is-thread').classList.contains('is-live'),
        hdrDur: hdrInf?._settle?.effect?.getTiming?.().duration ?? null,
        rowDur: rowInf?._settle?.effect?.getTiming?.().duration ?? null,
      }};
    }})()""")
    self.assertFalse(settle_meta['rowLive'])
    self.assertLessEqual(settle_meta['hdrDur'], 400)
    self.assertLessEqual(settle_meta['rowDur'], 400)
    c.wait_for("!document.querySelector('#conv-header .tb-inf')?._settle", timeout=3)
    self.assertEqual(c.eval("parseFloat(getComputedStyle(document.querySelector('#conv-header .tb-inf')).opacity)"), 1.0)

    # 5. Mid-settle cancellation on new reply.
    overlay.live_replies[cid_a] = [('gem', home.ids['gem'], 'Gem')]
    c.eval("schedule({board:true})")
    c.wait_for("!!document.querySelector('#conv-header .task-badge.is-thread.is-live')", timeout=8)
    c.wait_for("(document.querySelector('#conv-header .tb-inf')?.getAnimations()[0]?.currentTime || 0) >= 300", timeout=4)
    overlay.live_replies.pop(cid_a, None)
    c.eval("schedule({board:true})")
    c.wait_for("!document.querySelector('#conv-header .task-badge.is-thread.is-live') && document.querySelector('#conv-header .tb-inf')?._settle?.playState === 'running'", timeout=8)
    overlay.live_replies[cid_a] = [('gem', home.ids['gem'], 'Gem')]
    c.eval("schedule({board:true})")
    c.wait_for("!!document.querySelector('#conv-header .task-badge.is-thread.is-live') && !document.querySelector('#conv-header .tb-inf')?._settle", timeout=8)

    # 6. Switching from live Thread A to idle Thread B must NOT settle B.
    c.eval(f"openConv({cid_b}, {{user:true}})")
    c.wait_for(f"S.msgsConvId === {cid_b} && !!document.querySelector('#conv-header .task-badge.is-thread')", timeout=8)
    b_anims = c.eval("document.querySelector('#conv-header .tb-inf').getAnimations().length")
    self.assertEqual(b_anims, 0)

    # 7. prefers-reduced-motion: reduce -> steady accent ∞ and accent badge border.
    c.send('Emulation.setEmulatedMedia', {'features': [
      {'name': 'prefers-color-scheme', 'value': 'light'},
      {'name': 'prefers-reduced-motion', 'value': 'reduce'},
    ]})
    c.eval(f"openConv({cid_a}, {{user:true}})")
    c.wait_for(f"S.msgsConvId === {cid_a} && !!document.querySelector('#conv-header .task-badge.is-thread.is-live')", timeout=8)
    rm = c.eval("""(() => {
      const acc = document.createElement('span');
      acc.style.color = 'var(--accent)';
      document.body.append(acc);
      const accentColor = getComputedStyle(acc).color;
      acc.remove();
      const b = document.querySelector('#conv-header .task-badge.is-thread.is-live');
      const inf = b.querySelector('.tb-inf');
      return {
        accentColor,
        animName: getComputedStyle(inf).animationName,
        infColor: getComputedStyle(inf).color,
        infOpacity: parseFloat(getComputedStyle(inf).opacity),
        borderColor: getComputedStyle(b).borderTopColor,
      };
    })()""")
    self.assertEqual(rm['animName'], 'none')
    self.assertEqual(rm['infColor'], rm['accentColor'])
    self.assertEqual(rm['infOpacity'], 1.0)
    self.assertEqual(rm['borderColor'], rm['accentColor'])
    self.assertEqual(c.console_problems(), [])

  def test_thread_states_navigation_counts_and_guest_parity(self):
    home, overlay, proxy = self._setup_board()
    pid = home.project_id
    t_open = self._new_task(home, 'Backend count open task', status='open', priority=1)
    t_done = self._new_task(home, 'Backend count done task', status='done', priority=0)
    th_open = self._new_thread(home, overlay, 'Closable active thread', status='open')
    th_q = self._new_thread(home, overlay, 'Closed thread with owner question', status='closed')
    home.agents['gem'].call('POST', f"/api/v1/conversations/{th_q['conversation_id']}/messages",
                            {'body': '```lyra-questions\n' + json.dumps({'title': 'Decision needed', 'can_answer': 'owner',
                              'questions': [{'id': 'q', 'label': 'Approve?'}]}) + '\n```'})

    guests = home.seed_guests()
    other_pid = guests['partial_project']['id']
    th_shared_closed = self._new_thread(home, overlay, 'Guest shared closed thread', status='closed', pid=other_pid, assignees=[home.ids['gem']])
    th_shared_open = self._new_thread(home, overlay, 'Guest shared open thread', status='open', pid=other_pid, assignees=[home.ids['gem']])
    home.owner.call('PATCH', f"/api/v1/admin/guests/{guests['people']['alice'][1]['principal_id']}", {
      'project_ids': [pid], 'task_ids': [guests['task']['id'], th_shared_closed['id'], th_shared_open['id']]})

    c = self._open_owner(proxy, 1440, 900, 'light')
    c.eval(f"toggleProject({pid}, true); openConv({th_open['conversation_id']}, {{user:true}})")
    c.wait_for(f"S.msgsConvId === {th_open['conversation_id']} && !!document.querySelector('#conv-header .task-badge-btn.is-thread')", timeout=8)

    # Open Thread controls menu, verify items, keep unsent draft while closing Thread.
    c.eval("$('compose-body').value = 'Unsent draft stays put'; $('compose-body').dispatchEvent(new Event('input'))")
    self.click(c, '#conv-header .task-badge-btn.is-thread')
    c.wait_for("!$('task-prio-menu').hidden", timeout=4)
    menu_meta = c.eval("""(() => ({
      aria: $('task-prio-menu').getAttribute('aria-label'),
      radios: [...$('task-prio-menu').querySelectorAll('[role="menuitemradio"]')].map(b => [b.dataset.threadStatus, b.getAttribute('aria-checked')]),
      convert: $('task-prio-menu').querySelector('[data-act="convert-task"]')?.textContent?.trim(),
    }))()""")
    self.assertEqual(menu_meta['aria'], 'Thread controls')
    self.assertEqual(menu_meta['radios'], [['open', 'true'], ['closed', 'false']])
    self.assertEqual(menu_meta['convert'], 'Convert to Task')

    overlay.requests.clear()
    self.click(c, '#task-prio-menu [data-thread-status="closed"]')
    c.wait_for(f"!document.querySelector('.conv-row[data-conv-id=\"{th_open['conversation_id']}\"]') && !!document.querySelector('#conv-header .thread-closed-pill')", timeout=8)

    # Verify PATCH omitted task-only fields, pane + draft stayed open, focus stayed on badge, toast visible, Needs you intact.
    patch_req = next(r for r in overlay.requests if r[0] == 'PATCH' and r[1] == f"/api/v1/tasks/{th_open['id']}")
    self.assertEqual(set(patch_req[2].keys()), {'status', 'expected_version'})
    self.assertEqual(patch_req[2]['status'], 'closed')
    post_close = c.eval(f"""(() => ({{
      draft: $('compose-body').value,
      sameConv: S.msgsConvId === {th_open['conversation_id']},
      focused: document.activeElement?.matches('#conv-header .task-badge-btn.is-thread'),
      toast: [...document.querySelectorAll('#toasts .toast')].map(el => el.textContent).join(' '),
      questionRowKept: !!document.querySelector('.conv-row[data-conv-id="{th_q["conversation_id"]}"]'),
      needsYouCardKept: !!document.querySelector('[data-needs-key^="q:{th_q["conversation_id"]}:"]') || S.questions.some(q => q.conversation_id === {th_q["conversation_id"]}),
      needsYouCount: document.querySelectorAll('[data-needs-key]').length,
    }}))()""")
    self.assertEqual(post_close['draft'], 'Unsent draft stays put')
    self.assertTrue(post_close['sameConv'])
    self.assertTrue(post_close['focused'], post_close)
    self.assertIn('Projects under All', post_close['toast'])
    self.assertTrue(post_close['questionRowKept'])
    self.assertTrue(post_close['needsYouCardKept'], post_close)
    self.assertGreaterEqual(post_close['needsYouCount'], 1)

    # Check Projects tab: counts exclude Threads, no extra Threads chip, filter chips exclude Threads, closed Threads reachable in All.
    self.click(c, '.tab[data-tab="projects"]')
    c.wait_for(f"!!document.querySelector('.proj-card[data-project-id=\"{pid}\"]')", timeout=8)
    card_text = c.eval(f"document.querySelector('.proj-card[data-project-id=\"{pid}\"] .project-counts')?.textContent")
    self.assertIn('done', card_text)
    self.click(c, f'.proj-card[data-project-id="{pid}"] .proj-card-main')
    c.wait_for("!!document.querySelector('.proj-detail .filters')", timeout=8)

    proj_state = c.eval(f"""(() => {{
      const filters = [...document.querySelectorAll('.proj-detail .filter')].map(b => b.dataset.taskFilter);
      const countTxt = document.querySelector('.proj-detail .filter[data-task-filter="open"]').textContent;
      const doneTxt = document.querySelector('.proj-detail .filter[data-task-filter="done"]').textContent;
      const thRow = document.querySelector('.task[data-task-id="{th_open["id"]}"]');
      const bar = document.querySelector('.proj-detail .count-bar');
      return {{
        filters,
        hasThreadsChip: filters.includes('thread') || filters.includes('threads'),
        openCountText: countTxt.trim(),
        doneCountText: doneTxt.trim(),
        barLabel: bar.getAttribute('aria-label'),
        thPrioPill: thRow?.querySelector('.prio.is-thread')?.textContent?.trim(),
        thWorkLine: !!thRow?.querySelector('.task-now'),
        thBlockedLine: !!thRow?.querySelector('.task-blocked'),
      }};
    }})()""")
    self.assertFalse(proj_state['hasThreadsChip'])
    self.assertEqual(proj_state['thPrioPill'], '∞ Thread')
    self.assertFalse(proj_state['thWorkLine'])
    self.assertFalse(proj_state['thBlockedLine'])
    # Filtering by Open hides Threads cleanly; All brings them back.
    self.click(c, '.proj-detail .filter[data-task-filter="open"]')
    c.wait_for(f"!document.querySelector('.task[data-task-id=\"{th_open['id']}\"]') && !!document.querySelector('.task[data-task-id=\"{t_open['id']}\"]')", timeout=4)
    self.click(c, '.proj-detail .filter[data-task-filter="all"]')
    c.wait_for(f"!!document.querySelector('.task[data-task-id=\"{th_open['id']}\"]')", timeout=4)

    # Create a new Thread directly via #task-dialog Type selector: omits task-only fields!
    self.click(c, '.proj-detail .proj-toolbar .add-btn')
    c.wait_for("$('task-dialog').open && !$('tf-assignees').hasAttribute('aria-busy') && !!document.querySelector('#tf-assignees .pick')", timeout=8)
    # Routing is Task-only. Changing type must also cancel a pending automatic assignment.
    self.click(c, '#tf-tab-agents')
    self.click(c, '#tf-assignees .assign-mode [value="auto"]')
    c.eval("$('tf-kind').value = 'thread'; $('tf-kind').dispatchEvent(new Event('change', {bubbles:true}));")
    self.assertTrue(c.eval("$('tf-priority-wrap').hidden && $('tf-watchdog').hidden && $('tf-submit').textContent === 'Create thread'"))
    c.eval("refreshTaskAssignment()")
    self.assertFalse(c.eval("!!document.querySelector('#tf-assignees .assign-mode, #tf-assignees .auto-panel')"))
    self.assertTrue(c.eval("$('tf-submit').disabled"))
    c.eval("$('tf-title').value = 'Created directly as Thread';")
    self.click(c, '#tf-assignees .pick')
    c.wait_for("!!document.querySelector('#tf-assignees .is-lead') && !$('tf-submit').disabled", timeout=3)
    c.eval("$('tf-kind').value = 'task'; $('tf-kind').dispatchEvent(new Event('change', {bubbles:true}));")
    self.assertTrue(c.eval("!!document.querySelector('#tf-assignees .assign-mode [value=manual][aria-checked=true]')"))
    c.eval("$('tf-kind').value = 'thread'; $('tf-kind').dispatchEvent(new Event('change', {bubbles:true}));")
    self.assertTrue(c.eval("!!document.querySelector('#tf-assignees .is-lead') && !$('tf-submit').disabled"))
    overlay.requests.clear()
    self.click(c, '#tf-submit')
    c.wait_for("!$('task-dialog').open", timeout=6)
    post_req = next(r for r in overlay.requests if r[0] == 'POST' and r[1] == f'/api/v1/projects/{pid}/tasks')
    self.assertEqual(post_req[2]['kind'], 'thread')
    self.assertEqual(post_req[2]['status'], 'open')
    for forbidden in ('priority', 'blocked_reason', 'watchdog_enabled', 'watchdog_idle_sec', 'auto_assign'):
      self.assertNotIn(forbidden, post_req[2])

    # Check bar excludes Threads cleanly on live board state.
    p_now = next(p for p in c.eval("S.board.projects") if p['id'] == pid)
    non_thread_tasks = [t for t in p_now['tasks'] if t.get('kind') != 'thread']
    self.assertEqual(c.eval(f"taskCounts(S.board.projects.find(p => p.id === {pid})).total"), len(non_thread_tasks))
    self.assertGreater(len(p_now['tasks']), len(non_thread_tasks))

    # Guest parity: static Thread badge, closed Thread omitted in access='project' AND access='task', counts exclude Threads.
    guest_proxy = ThreadContractProxy(home, overlay, browser_auth=True)
    self.addCleanup(guest_proxy.close)
    cg = self.guest_browser(guest_proxy.base, 1440, 900, 'light')
    self.board_signin(cg, 'alice')
    cg.wait_for(f"!!document.querySelector('.conv-row[data-conv-id=\"{guests['project']['conversation_id']}\"]')", timeout=8)
    cg.eval(f"toggleProject({pid}, true); toggleProject({other_pid}, true)")
    cg.wait_for(f"!!document.querySelector('.conv-row[data-conv-id=\"{th_shared_open['conversation_id']}\"] .task-badge.is-thread')", timeout=8)
    guest_chats = cg.eval(f"""(() => ({{
      closedInProjHidden: !document.querySelector('.conv-row[data-conv-id="{th_open["conversation_id"]}"]'),
      sharedClosedHidden: !document.querySelector('.conv-row[data-conv-id="{th_shared_closed["conversation_id"]}"]'),
      sharedOpenShown: !!document.querySelector('.conv-row[data-conv-id="{th_shared_open["conversation_id"]}"] .task-badge.is-thread'),
    }}))()""")
    self.assertEqual(guest_chats, {'closedInProjHidden': True, 'sharedClosedHidden': True, 'sharedOpenShown': True})
    cg.eval(f"openConv({th_shared_open['conversation_id']}, {{user:true}})")
    cg.wait_for(f"S.msgsConvId === {th_shared_open['conversation_id']} && !!document.querySelector('#conv-header .conv-face-btn.is-badge-face .task-badge.is-thread')", timeout=8)
    self.assertFalse(cg.eval("!!document.querySelector('#conv-header .task-badge-btn') || !!document.querySelector('#conv-header .chat-edit')"))
    cg.eval("document.querySelector('.tab[data-tab=\"projects\"]').click()")
    cg.wait_for(f"!!document.querySelector('.proj-card[data-project-id=\"{other_pid}\"]')", timeout=8)
    guest_counts = cg.eval(f"document.querySelector('.proj-card[data-project-id=\"{other_pid}\"] .project-counts')?.textContent")
    self.assertIn('/1 done', guest_counts, guest_counts)  # Only guests['task'], NOT the 2 shared Threads.
    self.assertEqual(c.console_problems(), [])
    self.assertEqual([e for e in cg.console_problems() if '401 (Unauthorized)' not in e], [])

  def test_edit_after_conversion_fetches_private_preview_even_with_description(self):
    home, _overlay, proxy = self._setup_board()
    task = self._new_task(home, 'Imported task', status='planning', priority=17)
    path = f"/api/v1/tasks/{task['id']}"
    thread = home.owner.call('PATCH', path, {'kind': 'thread', 'expected_version': task['version']})['task']
    self.assertIn('description', thread)
    self.assertNotIn('restore_preview', thread)
    c = self._open_owner(proxy)
    # A mutation response may be in the board before the compact SSE refresh arrives.
    c.eval(f"openTaskDialog(projectById({home.project_id}), {json.dumps(thread)})")
    c.wait_for("$('task-dialog').open && !$('tf-submit').disabled", timeout=8)
    c.eval("$('tf-kind').value = 'task'; $('tf-kind').dispatchEvent(new Event('change', {bubbles:true}))")
    self.assertEqual(c.eval("[$('tf-status').value, $('tf-priority').value]"), ['planning', '17'])
    self.assertIn('17', c.eval("$('tf-convert-note').textContent"))
    self.click(c, '#tf-submit')
    c.wait_for("!$('task-dialog').open", timeout=8)
    restored = home.owner.call('GET', path)['task']
    self.assertEqual((restored['kind'], restored['status'], restored['priority']), ('task', 'planning', 17))
    self.assertEqual(restored['version'], thread['version'] + 1)

  def test_conflict_requires_confirmation_if_save_now_converts_active_work(self):
    home, overlay, proxy = self._setup_board()
    thread = self._new_thread(home, overlay, 'Quiet discussion')
    path = f"/api/v1/tasks/{thread['id']}"
    c = self._open_owner(proxy)
    c.eval(f"openTaskDialog(projectById({home.project_id}), {json.dumps(thread)})")
    c.wait_for("$('task-dialog').open && !$('tf-submit').disabled", timeout=8)
    c.eval("$('tf-title').value = 'Draft title'")
    # Another editor turns the Thread into an active Task before this save.
    active = home.owner.call('PATCH', path, {'kind': 'task', 'expected_version': thread['version'],
                                             'status': 'in_progress', 'watchdog_enabled': True})['task']
    self.click(c, '#tf-submit')
    c.wait_for("!$('tf-conflict').hidden", timeout=8)
    self.assertTrue(c.eval("!!$('tf-convert-confirm') && !$('tf-convert-confirm').checked"))
    self.assertIn('Idle reminders', c.eval("$('tf-convert-note').textContent"))
    self.assertEqual(c.eval("$('tf-title').value"), 'Draft title')
    self.click(c, '#tf-submit')
    c.wait_for("$('tf-error').textContent.includes('Confirm the conversion')", timeout=4)
    self.assertEqual(home.owner.call('GET', path)['task']['version'], active['version'])
    self.click(c, '#tf-use-latest')
    self.assertTrue(c.eval("$('tf-kind').value === 'task' && $('tf-convert-note').hidden"))

  def test_thread_conversion_and_task338_parity(self):
    home, overlay, proxy = self._setup_board()
    pid = home.project_id
    t_quiet_done = self._new_task(home, 'Quiet completed task', status='done', priority=1)
    t_active_blocked = self._new_task(home, 'Blocked high priority task', status='blocked', priority=2,
                                      blocked_reason='Need token', watchdog=True)
    th_direct = self._new_thread(home, overlay, 'Direct created thread', status='open')

    c = self._open_owner(proxy, 1440, 900, 'light', save_data=True)
    c.eval(f"toggleProject({pid}, true)")

    # 1. Quiet done task -> 1-click Task -> Closed Thread (no extra confirm dialog).
    c.eval(f"openConv({t_quiet_done['conversation_id']}, {{user:true}})")
    c.wait_for(f"S.msgsConvId === {t_quiet_done['conversation_id']} && !!document.querySelector('#conv-header .task-badge-btn')", timeout=8)
    self.click(c, '#conv-header .task-badge-btn')
    c.wait_for("!$('task-prio-menu').hidden", timeout=4)
    overlay.requests.clear()
    self.click(c, '#task-prio-menu [data-act="convert-thread"]')
    c.wait_for("!!document.querySelector('#conv-header .task-badge.is-thread.st-closed') && !$('task-convert-dialog')?.open", timeout=8)
    req_done = next(r for r in overlay.requests if r[0] == 'PATCH' and r[1] == f"/api/v1/tasks/{t_quiet_done['id']}")
    self.assertEqual(req_done[2]['kind'], 'thread')
    self.assertEqual(req_done[2]['status'], 'closed')

    # 2. Active blocked task with live reply + idle reminders -> requires confirmation, keeps live breath uninterrupted.
    overlay.live_replies[t_active_blocked['conversation_id']] = [('gem', home.ids['gem'], 'Gem')]
    c.eval(f"openConv({t_active_blocked['conversation_id']}, {{user:true}})")
    c.wait_for(f"S.msgsConvId === {t_active_blocked['conversation_id']} && !!document.querySelector('#conv-header .task-badge-btn')", timeout=8)
    self.click(c, '#conv-header .task-badge-btn')
    c.wait_for("!$('task-prio-menu').hidden", timeout=4)
    self.click(c, '#task-prio-menu [data-act="convert-thread"]')
    c.wait_for("$('task-convert-dialog')?.open && !!document.querySelector('#tcd-actions .primary')", timeout=8)
    self.assertIn('Target status: Open', c.eval("$('tcd-body').textContent"))
    self.assertIn('live reply', c.eval("$('tcd-body').textContent"))
    self.click(c, '#tcd-actions .primary')
    c.wait_for("!$('task-convert-dialog').open && !!document.querySelector('#conv-header .task-badge.is-thread.st-open.is-live')", timeout=8)

    # 3. 409 conflict & 403 handling inside #task-convert-dialog, then restore_preview Thread -> Task round trip + Edit first...
    overlay.force_error[('PATCH', f"/api/v1/tasks/{t_active_blocked['id']}")] = (409, {'error': 'version_conflict', 'message': 'Changed externally'})
    self.click(c, '#conv-header .task-badge-btn.is-thread')
    c.wait_for("!$('task-prio-menu').hidden", timeout=4)
    self.click(c, '#task-prio-menu [data-act="convert-task"]')
    c.wait_for("$('task-convert-dialog').open && !!document.querySelector('.conv-convert-preview')", timeout=8)
    preview_txt = c.eval("$('tcd-body').textContent")
    self.assertIn('Blocked', preview_txt)
    self.assertIn('High', preview_txt)
    self.assertIn('Need token', preview_txt)
    self.assertIn('Enabled (starts fresh)', preview_txt)
    self.assertNotIn('{', preview_txt)

    # Trigger 409 refresh banner cleanly inside convert dialog.
    self.click(c, '#tcd-actions .primary')
    c.wait_for("$('tcd-body').textContent.includes('Someone updated this item meanwhile')", timeout=8)

    # Trigger 403 error message inside convert dialog.
    overlay.force_error[('PATCH', f"/api/v1/tasks/{t_active_blocked['id']}")] = (403, {'error': 'forbidden', 'message': 'Forbidden'})
    self.click(c, '#tcd-actions .primary')
    c.wait_for("$('tcd-error').textContent.includes('permission')", timeout=8)

    # Click Edit first... -> opens #task-dialog prefilled with restore_preview & #tf-convert-note.
    self.click(c, '#tcd-actions button:nth-child(2)')
    c.wait_for("!$('task-convert-dialog').open && $('task-dialog').open && !$('tf-submit').disabled", timeout=8)
    self.assertEqual(c.eval("[$('tf-kind').value, $('tf-status').value, $('tf-priority').value, $('tf-blocked').value]"),
                     ['task', 'blocked', '2', 'Need token'])
    self.assertFalse(c.eval("$('tf-convert-note').hidden"))
    c.eval("document.querySelector('#task-dialog [data-close]').click()")
    c.wait_for("!$('task-dialog').open", timeout=4)

    # Reopen Convert to Task and restore directly -> verify PATCH { kind: 'task', expected_version } restores High blocked task.
    self.click(c, '#conv-header .task-badge-btn.is-thread')
    c.wait_for("!$('task-prio-menu').hidden", timeout=4)
    self.click(c, '#task-prio-menu [data-act="convert-task"]')
    c.wait_for("$('task-convert-dialog').open && !!document.querySelector('#tcd-actions .primary')", timeout=8)
    overlay.requests.clear()
    self.click(c, '#tcd-actions .primary')
    c.wait_for("!$('task-convert-dialog').open && !!document.querySelector('#conv-header .task-badge.p2.st-blocked:not(.is-thread)')", timeout=8)
    restore_req = next(r for r in overlay.requests if r[0] == 'PATCH' and r[1] == f"/api/v1/tasks/{t_active_blocked['id']}")
    self.assertEqual(set(restore_req[2].keys()), {'kind', 'expected_version'})

    # Round-trip once more via Edit first... with modified priority -> confirm override survives server snapshot restore.
    self.click(c, '#conv-header .task-badge-btn')
    c.wait_for("!$('task-prio-menu').hidden", timeout=4)
    self.click(c, '#task-prio-menu [data-act="convert-thread"]')
    c.wait_for("$('task-convert-dialog')?.open && !!document.querySelector('#tcd-actions .primary')", timeout=8)
    self.click(c, '#tcd-actions .primary')
    c.wait_for("!$('task-convert-dialog').open && !!document.querySelector('#conv-header .task-badge.is-thread')", timeout=8)
    self.click(c, '#conv-header .task-badge-btn.is-thread')
    c.wait_for("!$('task-prio-menu').hidden", timeout=4)
    self.click(c, '#task-prio-menu [data-act="convert-task"]')
    c.wait_for("$('task-convert-dialog').open && !!document.querySelector('#tcd-actions button:nth-child(2)')", timeout=8)
    self.click(c, '#tcd-actions button:nth-child(2)')
    c.wait_for("!$('task-convert-dialog').open && $('task-dialog').open && !$('tf-submit').disabled", timeout=8)
    c.eval("$('tf-priority').value = '3'; $('tf-priority').dispatchEvent(new Event('change', {bubbles:true}));")
    self.click(c, '#tf-submit')
    c.wait_for("$('tf-error').textContent.includes('Confirm the conversion')", timeout=4)
    self.click(c, '#tf-convert-confirm')
    self.click(c, '#tf-submit')
    c.wait_for("!$('task-dialog').open && !!document.querySelector('#conv-header .task-badge.p3.st-blocked:not(.is-thread)')", timeout=8)

    # 4. Direct Thread (restore_preview: null) -> Convert to Task opens #task-dialog with defaults, Cancel keeps Thread, Save converts.
    c.eval(f"openConv({th_direct['conversation_id']}, {{user:true}})")
    c.wait_for(f"S.msgsConvId === {th_direct['conversation_id']} && !!document.querySelector('#conv-header .task-badge-btn.is-thread')", timeout=8)
    self.click(c, '#conv-header .task-badge-btn.is-thread')
    c.wait_for("!$('task-prio-menu').hidden", timeout=4)
    self.click(c, '#task-prio-menu [data-act="convert-task"]')
    c.wait_for("$('task-dialog').open && !$('tf-submit').disabled", timeout=8)
    self.assertFalse(c.eval("$('task-convert-dialog')?.open"))
    self.assertEqual(c.eval("[$('tf-kind').value, $('tf-status').value, $('tf-priority').value]"), ['task', 'open', '1'])
    c.eval("document.querySelector('#task-dialog [data-close]').click()")
    c.wait_for("!$('task-dialog').open", timeout=4)
    self.assertTrue(c.eval("!!document.querySelector('#conv-header .task-badge.is-thread')"))

    # Task #338 instant-open + concurrent 409 conflict parity when editing a Thread (priority: null must not crash conflict UI).
    path = f"/api/v1/tasks/{th_direct['id']}"
    c.eval(f"""(() => {{
      const orig = window.fetch;
      window.fetch = async (url, opts) => {{
        if (url === {json.dumps(path)} && (!opts || opts.method === 'GET')) {{
          window.fetch = orig;
          await new Promise(r => {{ window.__rel338 = r; }});
        }}
        return orig(url, opts);
      }};
    }})()""")
    c.wait_for("!!document.querySelector('#conv-header .task-badge-btn')", timeout=8)
    c.eval("""document.querySelector('#conv-header .task-badge-btn').dispatchEvent(new KeyboardEvent('keydown', { key: 'F10', shiftKey: true, bubbles: true, cancelable: true })); true""")
    c.wait_for("!$('conv-overflow-menu').hidden && !!document.querySelector('#conv-overflow-menu [data-act=\"edit\"]')", timeout=5)
    self.click(c, '#conv-overflow-menu [data-act="edit"]')
    c.wait_for("$('task-dialog').open && $('tf-title').value === 'Direct created thread' && $('tf-kind').value === 'thread' && $('tf-priority-wrap').hidden", timeout=4)
    c.eval("$('tf-title').value = 'Edited thread title'")
    proxy.qa.fail_held  # confirm attribute access safe; advance upstream version externally to induce 409.
    home.owner.call('PATCH', path, {'title': 'Server bumped thread', 'expected_version': th_direct['version']})
    c.eval("window.__rel338()")
    c.wait_for("!$('tf-submit').disabled && !!$('tf-notify')", timeout=8)
    self.click(c, '#tf-submit')
    c.wait_for("!$('tf-conflict').hidden && $('tf-conflict-fields').textContent.includes('Thread')", timeout=8)
    conflict_text = c.eval("$('tf-conflict-fields').textContent")
    self.assertIn('Type', conflict_text)
    self.assertNotIn('Priority', conflict_text)
    self.click(c, '#tf-use-latest')
    self.assertTrue(c.eval("$('tf-kind').value === 'thread' && $('tf-priority-wrap').hidden && $('tf-submit').textContent === 'Save thread'"))
    c.eval("document.querySelector('#task-dialog [data-close]').click()")
    c.wait_for("!$('task-dialog').open", timeout=4)

    # Filter only the intentional 409/403 responses triggered during conflict & permission checks above.
    unexpected = [e for e in c.console_problems()
                  if not ((f'/api/v1/tasks/{t_active_blocked["id"]}' in e and ('409' in e or '403' in e))
                          or (f'/api/v1/tasks/{th_direct["id"]}' in e and '409' in e))]
    self.assertEqual(unexpected, [])

  def _wait_held_proxy(self, proxy, path, method='GET', timeout=5.0):
    until = qa_board.time.monotonic() + timeout
    while qa_board.time.monotonic() < until:
      with proxy.qa.lock:
        if any(r['path'] == path and r['method'] == method and r.get('held') for r in proxy.qa.log):
          return
      qa_board.time.sleep(0.02)
    self.fail(f'Timed out waiting for proxy hold on {method} {path}')

  def test_stale_convert_detail_get_stops_and_never_reverses(self):
    home, overlay, proxy = self._setup_board()
    t = self._new_task(home, 'Done task converted externally during detail GET', status='done', priority=1)
    path = f"/api/v1/tasks/{t['id']}"
    th = home.owner.call('PATCH', path, {'kind': 'thread', 'expected_version': t['version']})['task']
    c = self._open_owner(proxy)
    c.eval(f"openConv({th['conversation_id']}, {{user:true}})")
    c.wait_for(f"S.msgsConvId === {th['conversation_id']} && !!document.querySelector('#conv-header .task-badge-btn.is-thread')", timeout=8)
    self.click(c, '#conv-header .task-badge-btn.is-thread')
    c.wait_for("!$('task-prio-menu').hidden", timeout=4)
    # Hold GET before forwarding so the read sees the concurrent Task restore (regression for P1 reversal).
    c.eval(f"""(() => {{
      const orig = window.fetch;
      window.fetch = async (url, opts) => {{
        if (url === {json.dumps(path)} && (!opts || opts.method === 'GET')) {{
          window.fetch = orig;
          await new Promise(r => {{ window.__relConvertGet = r; }});
        }}
        return orig(url, opts);
      }};
    }})()""")
    self.click(c, '#task-prio-menu [data-act="convert-task"]')
    c.wait_for("$('task-convert-dialog')?.open && !!window.__relConvertGet", timeout=8)
    restored = home.owner.call('PATCH', path, {'kind': 'task', 'expected_version': th['version']})['task']
    overlay.requests.clear()
    c.eval("window.__relConvertGet()")
    c.wait_for("$('tcd-body').textContent.includes('already a Task') && !!document.querySelector('#tcd-actions button')", timeout=8)
    self.assertEqual([r for r in overlay.requests if r[0] == 'PATCH' and r[1] == path], [])
    latest = home.owner.call('GET', path)['task']
    self.assertEqual((latest['kind'], latest['status'], latest['version']), ('task', 'done', restored['version']))
    self.assertEqual(c.eval("[...document.querySelectorAll('#tcd-actions button')].map(b => b.textContent.trim())"), ['Close'])
    self.assertEqual(c.eval("document.activeElement?.textContent?.trim()"), 'Close')
    self.click(c, '#tcd-actions button')
    c.wait_for("!$('task-convert-dialog').open && !!document.querySelector('#conv-header .task-badge.st-done:not(.is-thread)')", timeout=8)

    # Same hold during Task -> Thread on a quiet Done task whose status becomes in_progress concurrently.
    t2 = self._new_task(home, 'Quiet done becomes in-progress during GET', status='done', priority=1)
    path2 = f"/api/v1/tasks/{t2['id']}"
    c.eval(f"openConv({t2['conversation_id']}, {{user:true}})")
    c.wait_for(f"S.msgsConvId === {t2['conversation_id']} && !!document.querySelector('#conv-header .task-badge-btn:not(.is-thread)')", timeout=8)
    self.click(c, '#conv-header .task-badge-btn')
    c.wait_for("!$('task-prio-menu').hidden", timeout=4)
    c.eval(f"""(() => {{
      const orig = window.fetch;
      window.fetch = async (url, opts) => {{
        if (url === {json.dumps(path2)} && (!opts || opts.method === 'GET')) {{
          window.fetch = orig;
          await new Promise(r => {{ window.__relConvertGet2 = r; }});
        }}
        return orig(url, opts);
      }};
    }})()""")
    self.click(c, '#task-prio-menu [data-act="convert-thread"]')
    c.wait_for("$('task-convert-dialog')?.open && !!window.__relConvertGet2", timeout=8)
    prog = home.owner.call('PATCH', path2, {'status': 'in_progress', 'watchdog_enabled': True, 'expected_version': t2['version']})['task']
    overlay.requests.clear()
    c.eval("window.__relConvertGet2()")
    c.wait_for("$('tcd-body').textContent.includes('Someone updated this item meanwhile') && !!document.querySelector('#tcd-actions .primary')", timeout=8)
    self.assertEqual([r for r in overlay.requests if r[0] == 'PATCH' and r[1] == path2], [])
    self.assertEqual((home.owner.call('GET', path2)['task']['kind'], prog['status'], prog['version']), ('task', 'in_progress', t2['version'] + 1))
    self.assertEqual(c.console_problems(), [])

  def test_stale_thread_menu_invalidates_and_preserves_blocked_reason_and_activity_focus(self):
    home, overlay, proxy = self._setup_board()
    t = self._new_task(home, 'Blocked task behind stale menu', status='blocked', priority=2, blocked_reason='Waiting on review')
    path = f"/api/v1/tasks/{t['id']}"
    th = home.owner.call('PATCH', path, {'kind': 'thread', 'expected_version': t['version']})['task']
    th_closed = home.owner.call('PATCH', path, {'status': 'closed', 'expected_version': th['version']})['task']
    c = self._open_owner(proxy)
    c.eval(f"openConv({t['conversation_id']}, {{user:true}})")
    c.wait_for(f"S.msgsConvId === {t['conversation_id']} && !!document.querySelector('#conv-header .task-badge.is-thread.st-closed')", timeout=8)
    self.click(c, '#conv-header .task-badge-btn.is-thread')
    c.wait_for("!$('task-prio-menu').hidden", timeout=4)
    self.assertTrue(c.eval("$('task-prio-menu').contains(document.activeElement)"))

    # Activity-only updates must NOT invalidate an open menu or steal focus from its menu items.
    overlay.live_replies[t['conversation_id']] = [('gem', home.ids['gem'], 'Gem')]
    c.eval("schedule({presence:true});")
    c.wait_for("!!document.querySelector('#conv-header .task-badge.is-thread.is-live')", timeout=8)
    self.assertTrue(c.eval("!$ ('task-prio-menu').hidden && $('task-prio-menu').contains(document.activeElement)".replace('$ (', '$(')))
    overlay.live_replies.clear()

    # Clicking a stale menu item BEFORE SSE refreshes the client must fail 409 via expected_version and never clear blocked_reason.
    hold_board = proxy.qa.hold_next('/api/v1/board', timeout=15, query_re='.*', method='GET')
    self.addCleanup(hold_board.set)
    restored = home.owner.call('PATCH', path, {'kind': 'task', 'expected_version': th_closed['version']})['task']
    overlay.requests.clear()
    self.click(c, '#task-prio-menu [data-thread-status="open"]')
    c.wait_for("$('task-prio-menu').hidden", timeout=4)
    hold_board.set()
    c.wait_for("!!document.querySelector('#conv-header .task-badge.p2.st-blocked:not(.is-thread)')", timeout=8)
    cur = home.owner.call('GET', path)['task']
    self.assertEqual((cur['kind'], cur['status'], cur['priority'], cur['blocked_reason'], cur['version']),
                     ('task', 'blocked', 2, 'Waiting on review', restored['version']))

    # Re-open menu on Closed Thread, let SSE/board refresh run on external restore -> menu closes safely & focus returns to badge.
    th2 = home.owner.call('PATCH', path, {'kind': 'thread', 'expected_version': cur['version']})['task']
    th2_closed = home.owner.call('PATCH', path, {'status': 'closed', 'expected_version': th2['version']})['task']
    c.wait_for("!!document.querySelector('#conv-header .task-badge.is-thread.st-closed')", timeout=8)
    self.click(c, '#conv-header .task-badge-btn.is-thread')
    c.wait_for("!$('task-prio-menu').hidden && $('task-prio-menu').contains(document.activeElement)", timeout=4)
    restored2 = home.owner.call('PATCH', path, {'kind': 'task', 'expected_version': th2_closed['version']})['task']
    c.wait_for("$('task-prio-menu').hidden && !!document.querySelector('#conv-header .task-badge.p2.st-blocked:not(.is-thread)')", timeout=8)
    self.assertTrue(c.eval("document.activeElement === document.querySelector('#conv-header .task-badge-btn')"))
    cur2 = home.owner.call('GET', path)['task']
    self.assertEqual((cur2['kind'], cur2['status'], cur2['blocked_reason'], cur2['version']),
                     ('task', 'blocked', 'Waiting on review', restored2['version']))

    unexpected = [e for e in c.console_problems() if not (path in e and '409' in e)]
    self.assertEqual(unexpected, [])

  def test_partial_restore_recovery_503_and_409_and_reconvert_consent(self):
    home, overlay, proxy = self._setup_board()
    t = self._new_task(home, 'Partial restore recovery item', status='blocked', priority=2,
                       blocked_reason='Need token', watchdog=True)
    path = f"/api/v1/tasks/{t['id']}"
    th = home.owner.call('PATCH', path, {'kind': 'thread', 'expected_version': t['version']})['task']
    c = self._open_owner(proxy)
    c.eval(f"openConv({t['conversation_id']}, {{user:true}})")
    c.wait_for(f"S.msgsConvId === {t['conversation_id']} && !!document.querySelector('#conv-header .task-badge-btn.is-thread')", timeout=8)

    # Case A: First PATCH restores Blocked Task (v3), second PATCH hits 503. Editor immediately rebases and preserves overrides.
    restored_v = th['version'] + 1
    def fail_second_503(req_path, data):
      if req_path == path and data.get('expected_version') == restored_v and data.get('priority') == 3 and 'kind' not in data:
        overlay.patch_hook = None
        return (503, {'error': 'injected_503', 'message': 'Backend temporarily unavailable'})
      return None

    overlay.patch_hook = fail_second_503
    self.click(c, '#conv-header .task-badge-btn.is-thread')
    c.wait_for("!$('task-prio-menu').hidden", timeout=4)
    self.click(c, '#task-prio-menu [data-act="convert-task"]')
    c.wait_for("$('task-convert-dialog')?.open && !!document.querySelector('#tcd-actions button:nth-child(2)')", timeout=8)
    self.click(c, '#tcd-actions button:nth-child(2)')
    c.wait_for("!$('task-convert-dialog').open && $('task-dialog').open && !$('tf-submit').disabled", timeout=8)
    c.eval("$('tf-priority').value = '3'; $('tf-priority').dispatchEvent(new Event('change', {bubbles:true}));")
    self.click(c, '#tf-submit')
    c.wait_for("$('tf-error').textContent.includes('Converted to Task')", timeout=8)
    self.assertTrue(c.eval("!!document.querySelector('#conv-header .task-badge.p2.st-blocked:not(.is-thread)')"))
    self.assertEqual(c.eval("[$('tf-kind').value, $('tf-priority').value, $('tf-blocked').value, $('tf-convert-note').hidden, $('tf-submit').textContent]"),
                     ['task', '3', 'Need token', True, 'Save task'])
    # Switching back to Thread after partial restore MUST require confirmation for the restored Blocked Task.
    c.eval("$('tf-kind').value = 'thread'; $('tf-kind').dispatchEvent(new Event('change', {bubbles:true}));")
    self.assertTrue(c.eval("!$ ('tf-convert-note').hidden && !!$('tf-convert-confirm') && !$('tf-convert-confirm').checked".replace('$ (', '$(')))
    self.click(c, '#tf-submit')
    c.wait_for("$('tf-error').textContent.includes('Confirm the conversion')", timeout=4)
    mid = home.owner.call('GET', path)['task']
    self.assertEqual((mid['kind'], mid['status'], mid['priority'], mid['blocked_reason'], mid['version']),
                     ('task', 'blocked', 2, 'Need token', restored_v))
    c.eval("document.querySelector('#task-dialog [data-close]').click()")
    c.wait_for("!$('task-dialog').open", timeout=4)

    # Case A2: Retry right after second-PATCH 503 sends ONLY outstanding edits (not full convert payload) and succeeds.
    th2 = home.owner.call('PATCH', path, {'kind': 'thread', 'expected_version': mid['version']})['task']
    restored_v2 = th2['version'] + 1
    def fail_second_503_retry(req_path, data):
      if req_path == path and data.get('expected_version') == restored_v2 and data.get('priority') == 3 and 'kind' not in data:
        overlay.patch_hook = None
        return (503, {'error': 'injected_503', 'message': 'Temporary 503'})
      return None

    overlay.patch_hook = fail_second_503_retry
    self.click(c, '#conv-header .task-badge-btn.is-thread')
    c.wait_for("!$('task-prio-menu').hidden", timeout=4)
    self.click(c, '#task-prio-menu [data-act="convert-task"]')
    c.wait_for("$('task-convert-dialog')?.open && !!document.querySelector('#tcd-actions button:nth-child(2)')", timeout=8)
    self.click(c, '#tcd-actions button:nth-child(2)')
    c.wait_for("!$('task-convert-dialog').open && $('task-dialog').open && !$('tf-submit').disabled", timeout=8)
    c.eval("$('tf-priority').value = '3'; $('tf-priority').dispatchEvent(new Event('change', {bubbles:true}));")
    self.click(c, '#tf-submit')
    c.wait_for("$('tf-error').textContent.includes('Converted to Task')", timeout=8)
    overlay.requests.clear()
    self.click(c, '#tf-submit')
    c.wait_for("!$('task-dialog').open && !!document.querySelector('#conv-header .task-badge.p3.st-blocked:not(.is-thread)')", timeout=8)
    retry_patches = [r for r in overlay.requests if r[0] == 'PATCH' and r[1] == path]
    self.assertEqual(len(retry_patches), 1)
    self.assertEqual(retry_patches[0][2], {'expected_version': restored_v2, 'priority': 3})
    after_retry = home.owner.call('GET', path)['task']
    self.assertEqual((after_retry['kind'], after_retry['status'], after_retry['priority'], after_retry['blocked_reason'],
                      bool(after_retry['watchdog']['enabled'])),
                     ('task', 'blocked', 3, 'Need token', True))

    # Case B: Second PATCH hits a real 409 conflict; both conflict choices preserve drafts & blocked_reason.
    th3 = home.owner.call('PATCH', path, {'kind': 'thread', 'expected_version': after_retry['version']})['task']
    restored_v3 = th3['version'] + 1
    def induce_second_409_a(req_path, data):
      if req_path == path and data.get('expected_version') == restored_v3 and data.get('priority') == 0 and 'kind' not in data:
        overlay.patch_hook = None
        home.owner.call('PATCH', path, {'title': 'Concurrent title', 'expected_version': restored_v3})
      return None

    overlay.patch_hook = induce_second_409_a
    self.click(c, '#conv-header .task-badge-btn.is-thread')
    c.wait_for("!$('task-prio-menu').hidden", timeout=4)
    self.click(c, '#task-prio-menu [data-act="convert-task"]')
    c.wait_for("$('task-convert-dialog')?.open && !!document.querySelector('#tcd-actions button:nth-child(2)')", timeout=8)
    self.click(c, '#tcd-actions button:nth-child(2)')
    c.wait_for("!$('task-convert-dialog').open && $('task-dialog').open && !$('tf-submit').disabled", timeout=8)
    c.eval("$('tf-priority').value = '0'; $('tf-priority').dispatchEvent(new Event('change', {bubbles:true}));")
    self.click(c, '#tf-submit')
    c.wait_for("!$('tf-conflict').hidden", timeout=8)
    self.assertIn('Converted to Task', c.eval("$('tf-error').textContent"))
    self.assertEqual(c.eval("[$('tf-priority').value, $('tf-blocked').value]"), ['0', 'Need token'])
    # Choice 1: Use their version.
    self.click(c, '#tf-use-latest')
    self.assertEqual(c.eval("[$('tf-conflict').hidden, $('tf-title').value, $('tf-priority').value, $('tf-blocked').value, $('tf-error').textContent]"),
                     [True, 'Concurrent title', '3', 'Need token', ''])
    c.eval("document.querySelector('#task-dialog [data-close]').click()")
    c.wait_for("!$('task-dialog').open", timeout=4)

    # Choice 2: Save my version atop the concurrent update.
    cur_v = home.owner.call('GET', path)['task']['version']
    th4 = home.owner.call('PATCH', path, {'kind': 'thread', 'expected_version': cur_v})['task']
    restored_v4 = th4['version'] + 1
    def induce_second_409_b(req_path, data):
      if req_path == path and data.get('expected_version') == restored_v4 and data.get('priority') == 0 and 'kind' not in data:
        overlay.patch_hook = None
        home.owner.call('PATCH', path, {'title': 'Concurrent title 2', 'expected_version': restored_v4})
      return None

    overlay.patch_hook = induce_second_409_b
    self.click(c, '#conv-header .task-badge-btn.is-thread')
    c.wait_for("!$('task-prio-menu').hidden", timeout=4)
    self.click(c, '#task-prio-menu [data-act="convert-task"]')
    c.wait_for("$('task-convert-dialog')?.open && !!document.querySelector('#tcd-actions button:nth-child(2)')", timeout=8)
    self.click(c, '#tcd-actions button:nth-child(2)')
    c.wait_for("!$('task-convert-dialog').open && $('task-dialog').open && !$('tf-submit').disabled", timeout=8)
    c.eval("$('tf-priority').value = '0'; $('tf-priority').dispatchEvent(new Event('change', {bubbles:true}));")
    self.click(c, '#tf-submit')
    c.wait_for("!$('tf-conflict').hidden", timeout=8)
    self.click(c, '#tf-submit')
    c.wait_for("!$('task-dialog').open && !!document.querySelector('#conv-header .task-badge.p0.st-blocked:not(.is-thread)')", timeout=8)
    final_task = home.owner.call('GET', path)['task']
    self.assertEqual((final_task['kind'], final_task['status'], final_task['priority'], final_task['blocked_reason'],
                      bool(final_task['watchdog']['enabled'])),
                     ('task', 'blocked', 0, 'Need token', True))

    unexpected = [e for e in c.console_problems() if not (path in e and ('503' in e or '409' in e))]
    self.assertEqual(unexpected, [])

  def test_live_activity_recheck_no_null_text_and_quiet_convert_503_recovery(self):
    home, overlay, proxy = self._setup_board()
    pid = home.project_id
    t_open = self._new_task(home, 'Quiet open task for live reply recheck', status='open', priority=1)
    t_done = self._new_task(home, 'Quiet done for 503 recovery', status='done', priority=1)
    t_done2 = self._new_task(home, 'Quiet done externally changed before retry', status='done', priority=1)
    c = self._open_owner(proxy)

    # P2-1 & P2-2: Open quiet task in editor, switch kind to thread (no confirmation needed yet, no "null" text).
    c.eval(f"openTaskDialog(projectById({pid}), findTaskWithProject({t_open['id']}).task)")
    c.wait_for("$('task-dialog').open && !$('tf-submit').disabled", timeout=8)
    c.eval("$('tf-kind').value = 'thread'; $('tf-kind').dispatchEvent(new Event('change', {bubbles:true}));")
    self.assertFalse(c.eval("!!$('tf-convert-confirm')"))
    self.assertNotIn('null', c.eval("$('tf-convert-note').textContent"))
    # Live reply starts before Save is clicked -> Save must require fresh acknowledgement & focus checkbox.
    overlay.live_replies[t_open['conversation_id']] = [('gem', home.ids['gem'], 'Gem')]
    c.eval("schedule({presence:true});")
    c.wait_for(f"!!taskHasActiveWork(findTaskWithProject({t_open['id']}).task).liveReply", timeout=8)
    overlay.requests.clear()
    self.click(c, '#tf-submit')
    c.wait_for("$('tf-error').textContent.includes('Confirm the conversion') && !!$('tf-convert-confirm')", timeout=4)
    self.assertTrue(c.eval("document.activeElement === $('tf-convert-confirm')"))
    self.assertNotIn('null', c.eval("$('tf-convert-note').textContent"))
    self.assertEqual([r for r in overlay.requests if r[0] == 'PATCH'], [])
    self.click(c, '#tf-convert-confirm')
    self.click(c, '#tf-submit')
    c.wait_for("!$('task-dialog').open", timeout=8)
    self.assertEqual(home.owner.call('GET', f"/api/v1/tasks/{t_open['id']}")['task']['kind'], 'thread')
    overlay.live_replies.clear()

    # P2-3 & P2-2: Quiet convert 503 offers Retry/Close with focus on Retry and no "null" text, then Retry succeeds.
    path_done = f"/api/v1/tasks/{t_done['id']}"
    overlay.force_error[('PATCH', path_done)] = (503, {'error': 'unavailable', 'message': 'Temporary outage'})
    c.eval(f"openConv({t_done['conversation_id']}, {{user:true}})")
    c.wait_for(f"S.msgsConvId === {t_done['conversation_id']} && !!document.querySelector('#conv-header .task-badge-btn')", timeout=8)
    self.click(c, '#conv-header .task-badge-btn')
    c.wait_for("!$('task-prio-menu').hidden", timeout=4)
    self.click(c, '#task-prio-menu [data-act="convert-thread"]')
    c.wait_for("$('task-convert-dialog')?.open && $('tcd-error').textContent.includes('Temporary outage')", timeout=8)
    self.assertEqual(c.eval("[...document.querySelectorAll('#tcd-actions button')].map(b => b.textContent.trim())"), ['Retry', 'Close'])
    self.assertEqual(c.eval("document.activeElement?.textContent?.trim()"), 'Retry')
    self.assertNotIn('null', c.eval("$('tcd-body').textContent + $('tcd-actions').textContent"))
    self.assertEqual(home.owner.call('GET', path_done)['task']['kind'], 'task')
    self.click(c, '#tcd-actions .primary')
    c.wait_for("!$('task-convert-dialog').open && !!document.querySelector('#conv-header .task-badge.is-thread.st-closed')", timeout=8)

    # Retry after 503 when externally converted meanwhile must stop safely with Close only.
    path_done2 = f"/api/v1/tasks/{t_done2['id']}"
    overlay.force_error[('PATCH', path_done2)] = (503, {'error': 'unavailable', 'message': 'Temporary outage'})
    c.eval(f"openConv({t_done2['conversation_id']}, {{user:true}})")
    c.wait_for(f"S.msgsConvId === {t_done2['conversation_id']} && !!document.querySelector('#conv-header .task-badge-btn')", timeout=8)
    self.click(c, '#conv-header .task-badge-btn')
    c.wait_for("!$('task-prio-menu').hidden", timeout=4)
    self.click(c, '#task-prio-menu [data-act="convert-thread"]')
    c.wait_for("$('task-convert-dialog')?.open && !!document.querySelector('#tcd-actions .primary')", timeout=8)
    home.owner.call('PATCH', path_done2, {'kind': 'thread', 'expected_version': t_done2['version']})
    overlay.requests.clear()
    self.click(c, '#tcd-actions .primary')
    c.wait_for("$('tcd-body').textContent.includes('already a Thread') && document.querySelectorAll('#tcd-actions button').length === 1", timeout=8)
    self.assertEqual([r for r in overlay.requests if r[0] == 'PATCH' and r[1] == path_done2], [])

    unexpected = [e for e in c.console_problems()
                  if not ((path_done in e and '503' in e) or (path_done2 in e and '503' in e))]
    self.assertEqual(unexpected, [])

  def test_kind_aware_counts_and_labels_in_project_tip_and_quick_switcher(self):
    home, overlay, proxy = self._setup_board()
    pid = home.owner.call('POST', '/api/v1/projects', {
      'name': 'Kind Counts Audit',
      'member_ids': [home.ids['gem'], home.ids['dario']],
      'pm_principal_id': home.ids['gem'],
    })['project']['id']
    # 6 ordinary tasks (4 active, 1 done, 1 cancelled) + 2 threads (1 open, 1 closed).
    for i, st in enumerate(('open', 'planning', 'in_progress', 'blocked', 'done', 'cancelled')):
      self._new_task(home, f'Task {i} ({st})', status=st, priority=1, pid=pid,
                     blocked_reason='Wait' if st == 'blocked' else None)
    th_open = self._new_thread(home, overlay, 'Open design thread', status='open', pid=pid)
    th_closed = self._new_thread(home, overlay, 'Closed archive thread', status='closed', pid=pid)

    c = self._open_owner(proxy)
    tip = c.eval(f"projectChipInfo({pid}).tip")
    self.assertIn('4 open tasks', tip)
    self.assertNotIn('6 open tasks', tip)
    self.click(c, 'button.tab[data-tab="projects"]')
    c.wait_for(f"!!document.querySelector('.proj-card[data-project-id=\"{pid}\"] .project-counts')", timeout=8)
    counts_text = c.eval(f"document.querySelector('.proj-card[data-project-id=\"{pid}\"] .project-counts')?.textContent")
    self.assertIn('1/5 done', counts_text)

    # Open Quick Switcher and inspect #project, #thread (open/closed), and #conv rows.
    c.eval("openQuick()")
    c.wait_for("$('qs-dialog').open", timeout=4)

    def query_qs(q, expected_key):
      c.eval(f"(() => {{ const i = $('qs-input'); i.value = {json.dumps(q)}; i.dispatchEvent(new Event('input', {{bubbles:true}})); return true; }})()")
      c.wait_for(f"[...document.querySelectorAll('#qs-list .qs-item')].some(li => li.dataset.qsKey === {json.dumps(expected_key)})", timeout=6)
      return c.eval("""[...document.querySelectorAll('#qs-list .qs-item')].map(li => ({
        key: li.dataset.qsKey,
        glyph: li.querySelector('.qs-icon')?.textContent?.trim() || null,
        kind: li.querySelector('.qs-kind')?.textContent?.trim() || null,
        label: li.querySelector('.conv-title')?.textContent?.trim() || null,
        sub: li.querySelector('.conv-sub')?.textContent?.trim() || li.textContent,
      }))""")

    proj_rows = query_qs(f'#{pid}', f'id-project:{pid}')
    p_row = next(r for r in proj_rows if r['key'] == f'id-project:{pid}')
    self.assertIn('6 tasks', p_row['sub'])
    self.assertNotIn('8 tasks', p_row['sub'])

    th_open_rows = query_qs(f"#{th_open['id']}", f"id-task:{th_open['id']}")
    t_row = next(r for r in th_open_rows if r['key'] == f"id-task:{th_open['id']}")
    self.assertEqual((t_row['glyph'], t_row['kind']), ('∞', 'Thread'))
    self.assertTrue(t_row['label'].startswith(f"Thread #{th_open['id']}:"))
    self.assertIn('Kind Counts Audit, open', t_row['sub'])

    th_closed_rows = query_qs(f"#{th_closed['id']}", f"id-task:{th_closed['id']}")
    tc_row = next(r for r in th_closed_rows if r['key'] == f"id-task:{th_closed['id']}")
    self.assertEqual((tc_row['glyph'], tc_row['kind']), ('∞', 'Thread'))
    self.assertTrue(tc_row['label'].startswith(f"Thread #{th_closed['id']}:"))
    self.assertIn('Kind Counts Audit, closed', tc_row['sub'])

    conv_rows = query_qs(f"#{th_open['conversation_id']}", f"id-conv:{th_open['conversation_id']}")
    c_row = next(r for r in conv_rows if r['key'] == f"id-conv:{th_open['conversation_id']}")
    self.assertIn('Thread', c_row['sub'])
    self.assertNotIn('Task chat', c_row['sub'])
    self.assertEqual(c.console_problems(), [])

  def test_late_held_get_response_after_sse_stop_stays_closed_both_directions(self):
    home, overlay, proxy = self._setup_board()
    t_blk = self._new_task(home, 'Blocked task held past SSE stop', status='blocked', priority=2, blocked_reason='Hold test')
    path_blk = f"/api/v1/tasks/{t_blk['id']}"
    th_direct = self._new_thread(home, overlay, 'Direct thread held past SSE stop', status='open')
    path_dir = f"/api/v1/tasks/{th_direct['id']}"
    c = self._open_owner(proxy)

    # Direction 1: Blocked Task -> Thread, GET held after 200 until SSE flips dialog to Close-only.
    c.eval(f"openConv({t_blk['conversation_id']}, {{user:true}})")
    c.wait_for(f"S.msgsConvId === {t_blk['conversation_id']} && !!document.querySelector('#conv-header .task-badge-btn')", timeout=8)
    hold_blk = proxy.qa.hold_next(path_blk, timeout=15, method='GET')
    self.addCleanup(hold_blk.set)
    self.click(c, '#conv-header .task-badge-btn')
    c.wait_for("!$('task-prio-menu').hidden", timeout=4)
    self.click(c, '#task-prio-menu [data-act="convert-thread"]')
    self._wait_held_proxy(proxy, path_blk, method='GET')
    home.owner.call('PATCH', path_blk, {'kind': 'thread', 'expected_version': t_blk['version']})
    c.wait_for("$('task-convert-dialog')?.open && $('tcd-body').textContent.includes('already a Thread')"
               " && document.querySelectorAll('#tcd-actions button').length === 1", timeout=8)
    overlay.requests.clear()
    hold_blk.set()
    qa_board.time.sleep(0.25)
    self.assertIn('already a Thread', c.eval("$('tcd-body').textContent"))
    self.assertEqual(c.eval("[...document.querySelectorAll('#tcd-actions button')].map(b => b.textContent.trim())"), ['Close'])
    self.assertEqual([r for r in overlay.requests if r[0] == 'PATCH' and r[1] == path_blk], [])
    self.click(c, '#tcd-actions button')
    c.wait_for("!$('task-convert-dialog').open", timeout=4)

    # Direction 2: Direct Thread (restore_preview: null) -> Task, GET held after 200 until SSE stops flow.
    c.eval(f"openConv({th_direct['conversation_id']}, {{user:true}})")
    c.wait_for(f"S.msgsConvId === {th_direct['conversation_id']} && !!document.querySelector('#conv-header .task-badge-btn.is-thread')", timeout=8)
    hold_dir = proxy.qa.hold_next(path_dir, timeout=15, method='GET')
    self.addCleanup(hold_dir.set)
    self.click(c, '#conv-header .task-badge-btn.is-thread')
    c.wait_for("!$('task-prio-menu').hidden", timeout=4)
    self.click(c, '#task-prio-menu [data-act="convert-task"]')
    self._wait_held_proxy(proxy, path_dir, method='GET')
    home.owner.call('PATCH', path_dir, {'kind': 'task', 'expected_version': th_direct['version']})
    c.wait_for("$('task-convert-dialog')?.open && $('tcd-body').textContent.includes('already a Task')"
               " && document.querySelectorAll('#tcd-actions button').length === 1", timeout=8)
    overlay.requests.clear()
    hold_dir.set()
    qa_board.time.sleep(0.25)
    self.assertFalse(c.eval("$('task-dialog').open"))
    self.assertIn('already a Task', c.eval("$('tcd-body').textContent"))
    self.assertEqual(c.eval("[...document.querySelectorAll('#tcd-actions button')].map(b => b.textContent.trim())"), ['Close'])
    self.assertEqual([r for r in overlay.requests if r[0] == 'PATCH' and r[1] == path_dir], [])
    self.assertEqual(c.console_problems(), [])

  def test_status_redraw_resets_consent_when_live_reply_starts(self):
    home, overlay, proxy = self._setup_board()
    t = self._new_task(home, 'Blocked task status redraw consent test', status='blocked', priority=2, blocked_reason='Live ack guard')
    path = f"/api/v1/tasks/{t['id']}"
    c = self._open_owner(proxy)
    c.eval(f"openConv({t['conversation_id']}, {{user:true}})")
    c.wait_for(f"S.msgsConvId === {t['conversation_id']} && !!document.querySelector('#conv-header .task-badge-btn')", timeout=8)
    c.eval("""document.querySelector('#conv-header .task-badge-btn').dispatchEvent(new KeyboardEvent('keydown', { key: 'F10', shiftKey: true, bubbles: true, cancelable: true })); true""")
    c.wait_for("!$('conv-overflow-menu').hidden && !!document.querySelector('#conv-overflow-menu [data-act=\"edit\"]')", timeout=5)
    self.click(c, '#conv-overflow-menu [data-act="edit"]')
    c.wait_for("$('task-dialog').open && !$('tf-submit').disabled", timeout=8)
    c.eval("$('tf-kind').value = 'thread'; $('tf-kind').dispatchEvent(new Event('change', {bubbles:true}));")
    c.wait_for("!!$('tf-convert-confirm') && !$('tf-convert-confirm').checked", timeout=4)
    self.click(c, '#tf-convert-confirm')
    self.assertTrue(c.eval("$('tf-convert-confirm').checked"))

    # Live reply arrives after ack, then target status changes Open -> Closed (redraw gains live activity).
    overlay.live_replies[t['conversation_id']] = [('gem', home.ids['gem'], 'Gem')]
    c.eval("schedule({presence:true});")
    c.wait_for(f"!!taskHasActiveWork(findTaskWithProject({t['id']}).task).liveReply", timeout=8)
    c.eval("$('tf-status').value = 'closed'; $('tf-status').dispatchEvent(new Event('change', {bubbles:true}));")
    self.assertIn('live reply', c.eval("$('tf-convert-note').textContent"))
    self.assertFalse(c.eval("$('tf-convert-confirm').checked"))

    overlay.requests.clear()
    self.click(c, '#tf-submit')
    c.wait_for("$('tf-error').textContent.includes('Confirm the conversion')", timeout=4)
    self.assertEqual([r for r in overlay.requests if r[0] == 'PATCH'], [])
    mid = home.owner.call('GET', path)['task']
    self.assertEqual((mid['kind'], mid['status'], mid['blocked_reason']), ('task', 'blocked', 'Live ack guard'))

    self.click(c, '#tf-convert-confirm')
    self.click(c, '#tf-submit')
    c.wait_for("!$('task-dialog').open", timeout=8)
    done = home.owner.call('GET', path)['task']
    self.assertEqual((done['kind'], done['status']), ('thread', 'closed'))
    overlay.live_replies.clear()
    self.assertEqual(c.console_problems(), [])

  def test_convert_dialog_coalesces_same_version_board_refreshes_and_handles_newer(self):
    home, overlay, proxy = self._setup_board()
    t = self._new_task(home, 'Coalesce same-version reads', status='blocked', priority=2, blocked_reason='Coalesce test')
    path = f"/api/v1/tasks/{t['id']}"
    c = self._open_owner(proxy)
    c.eval(f"openConv({t['conversation_id']}, {{user:true}})")
    c.wait_for(f"S.msgsConvId === {t['conversation_id']} && !!document.querySelector('#conv-header .task-badge-btn')", timeout=8)
    self.click(c, '#conv-header .task-badge-btn')
    c.wait_for("!$('task-prio-menu').hidden", timeout=4)
    self.click(c, '#task-prio-menu [data-act="convert-thread"]')
    c.wait_for("$('task-convert-dialog')?.open && !!document.querySelector('#tcd-actions .primary')", timeout=8)

    # Hold v2 read while 3 extra same-version board refreshes fire -> must coalesce into 1 GET with 0 aborts.
    with proxy.qa.lock:
      base_gets = sum(1 for r in proxy.qa.log if r['method'] == 'GET' and r['path'] == path)
    hold_v2 = proxy.qa.hold_next(path, timeout=15, method='GET')
    self.addCleanup(hold_v2.set)
    v2 = home.owner.call('PATCH', path, {'title': 'Updated v2', 'expected_version': t['version']})['task']
    self._wait_held_proxy(proxy, path, method='GET')
    c.eval("(() => { window.__bRef = 0; Promise.resolve().then(() => refreshWanted({board:true}))"
           ".then(() => { window.__bRef++; return refreshWanted({board:true}); })"
           ".then(() => { window.__bRef++; return refreshWanted({board:true}); })"
           ".then(() => { window.__bRef++; }); return true; })()")
    c.wait_for("window.__bRef === 3", timeout=8)
    with proxy.qa.lock:
      during_gets = sum(1 for r in proxy.qa.log if r['method'] == 'GET' and r['path'] == path) - base_gets
    self.assertEqual(during_gets, 1)
    hold_v2.set()
    c.wait_for("$('tcd-body').textContent.includes('Someone updated this item meanwhile') && !!document.querySelector('#tcd-actions .primary')", timeout=8)

    # Newer version while v3 GET is held -> supersedes v3 with v4 read and converts cleanly at v4.
    hold_v3 = proxy.qa.hold_next(path, timeout=15, method='GET')
    self.addCleanup(hold_v3.set)
    v3 = home.owner.call('PATCH', path, {'title': 'Updated v3', 'expected_version': v2['version']})['task']
    self._wait_held_proxy(proxy, path, method='GET')
    with proxy.qa.lock:
      done_before_v4 = sum(1 for r in proxy.qa.log
                           if r['method'] == 'GET' and r['path'] == path and r.get('status') == 200 and r.get('end') is not None)
    v4 = home.owner.call('PATCH', path, {'title': 'Updated v4', 'expected_version': v3['version']})['task']
    until = qa_board.time.monotonic() + 8.0
    while qa_board.time.monotonic() < until:
      with proxy.qa.lock:
        done_now = sum(1 for r in proxy.qa.log
                       if r['method'] == 'GET' and r['path'] == path and r.get('status') == 200 and r.get('end') is not None)
      if done_now > done_before_v4:
        break
      qa_board.time.sleep(0.02)
    else:
      self.fail('Expected v4 detail GET to complete')
    hold_v3.set()
    c.wait_for("!!document.querySelector('#tcd-actions .primary') && !$('tcd-actions .primary')?.disabled", timeout=8)
    overlay.requests.clear()
    self.click(c, '#tcd-actions .primary')
    c.wait_for("!$('task-convert-dialog').open && !!document.querySelector('#conv-header .task-badge.is-thread')", timeout=8)
    patch_req = next(r for r in overlay.requests if r[0] == 'PATCH' and r[1] == path)
    self.assertEqual(patch_req[2]['expected_version'], v4['version'])
    self.assertEqual(c.console_problems(), [])


if __name__ == '__main__':
  unittest.main()
