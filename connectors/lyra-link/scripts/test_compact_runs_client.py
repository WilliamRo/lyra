"""Offline unit tests for Task #397 Part 3 opt-in compact client helpers."""

from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
import sys
import threading
import unittest
from urllib.parse import parse_qs, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent))

from lyralib.client import Client, LyraError  # noqa: E402


class _RecordingServer:
  """Loopback HTTP server recording requests and returning scripted JSON responses."""

  def __init__(self):
    self.requests = []
    self.responder = lambda req: (200, {'ok': True})
    owner = self

    class Handler(BaseHTTPRequestHandler):
      def log_message(self, _fmt, *_args):
        pass

      def _handle(self):
        length = int(self.headers.get('Content-Length') or '0')
        raw = self.rfile.read(length) if length else b''
        parts = urlsplit(self.path)
        rec = {
          'method': self.command,
          'path': parts.path,
          'raw_query': parts.query,
          'query': parse_qs(parts.query, keep_blank_values=True),
          'auth': self.headers.get('Authorization') or '',
          'body': raw,
        }
        owner.requests.append(rec)
        status, payload = owner.responder(rec)
        data = json.dumps(payload).encode('utf-8')
        self.send_response(status)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)

      do_GET = _handle
      do_POST = _handle

    self.httpd = HTTPServer(('127.0.0.1', 0), Handler)
    self.base = f'http://127.0.0.1:{self.httpd.server_port}'
    self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
    self.thread.start()

  def close(self):
    self.httpd.shutdown()
    self.httpd.server_close()
    self.thread.join(timeout=5)


class CompactRunsClientTests(unittest.TestCase):
  def setUp(self):
    self.srv = _RecordingServer()
    self.addCleanup(self.srv.close)
    self.client = Client(self.srv.base, token='test-tok', timeout=5.0)

  def test_opt_in_defaults_omit_compact_and_compact_runs(self):
    self.client.send('owner', 'hello')
    self.client.send('owner', 'hello', timeout=5.0)
    self.client.send('owner', 'hello', compact=None)
    self.client.reply(12, 're')
    self.client.reply(12, 're', hook_fallback=True, compact=None)
    self.client.conversation_send(7, 'msg')
    self.client.conversation_send(7, 'msg', compact=None)

    self.assertEqual(len(self.srv.requests), 7)
    for rec in self.srv.requests:
      self.assertEqual(rec['method'], 'POST')
      self.assertEqual(rec['auth'], 'Bearer test-tok')
      body = json.loads(rec['body'].decode('utf-8'))
      self.assertNotIn('compact', body)

    self.client.conversation_messages(7)
    self.client.conversation_messages(7, before=99, limit=25)
    self.client.conversation_messages(7, compact_runs=False)
    for rec in self.srv.requests[7:]:
      self.assertEqual(rec['method'], 'GET')
      self.assertEqual(rec['path'], '/api/v1/conversations/7/messages')
      self.assertNotIn('compact_runs', rec['query'])

  def test_compact_payload_serialization_on_send_reply_and_conversation_send(self):
    meta = {
      'key': 'table.alpha:round-1',
      'kind': 'table_update',
      'title': '状态更新 · Alpha',
      'summary': '第 3 轮完成',
      'quiet': True,
      'important': False,
      'widget_message_id': 42,
      'widget_rev': 5,
    }
    calls = (
      (lambda: self.client.send('owner', 'tick', mode='queue', client_msg_id='k1', compact=meta),
       '/api/v1/messages'),
      (lambda: self.client.send('owner', 'tick', timeout=5.0, compact=meta),
       '/api/v1/messages'),
      (lambda: self.client.reply(12, 'tick', mode='queue', client_msg_id='k2', compact=meta),
       '/api/v1/messages/12/reply'),
      (lambda: self.client.reply(12, 'tick', hook_fallback=True, compact=meta),
       '/api/v1/messages/12/reply'),
      (lambda: self.client.conversation_send(7, 'tick', mode='queue', client_msg_id='k3', compact=meta),
       '/api/v1/conversations/7/messages'),
    )
    for call, expected_path in calls:
      call()
      rec = self.srv.requests[-1]
      self.assertEqual((rec['method'], rec['path']), ('POST', expected_path))
      body = json.loads(rec['body'].decode('utf-8'))
      self.assertEqual(body['compact'], meta)

    # Confirm shallow-copy isolation when caller mutates dict after passing compact.
    captured = []
    orig_request = self.client.request

    def intercept(method, path, body=None, *args, **kwargs):
      captured.append(body)
      return orig_request(method, path, body, *args, **kwargs)

    mutable = {'key': 'bot.status', 'summary': 'before'}
    self.client.request = intercept
    try:
      self.client.send('owner', 's', compact=mutable)
    finally:
      self.client.request = orig_request
    mutable['summary'] = 'after'
    self.assertEqual(captured[0]['compact']['summary'], 'before')

  def test_compact_and_compact_runs_validation_rejects_bad_types_without_http(self):
    for bad in ('k', True, ['k'], 123):
      with self.subTest(bad_compact=bad):
        with self.assertRaises(ValueError):
          self.client.send('owner', 'x', compact=bad)
        with self.assertRaises(ValueError):
          self.client.reply(12, 'x', compact=bad)
        with self.assertRaises(ValueError):
          self.client.conversation_send(7, 'x', compact=bad)

    for bad_flag in ('0', 'false', 1, None):
      with self.subTest(bad_compact_runs=bad_flag):
        with self.assertRaises(ValueError):
          self.client.conversation_messages(7, compact_runs=bad_flag)

    self.assertEqual(self.srv.requests, [])

  def test_conversation_messages_compact_runs_query_combinations(self):
    cases = (
      (dict(compact_runs=True), {'compact_runs': ['1']}),
      (dict(after=10, limit=30, compact_runs=True),
       {'after': ['10'], 'limit': ['30'], 'compact_runs': ['1']}),
      (dict(before=50, limit=20, compact_runs=True),
       {'before': ['50'], 'limit': ['20'], 'compact_runs': ['1']}),
      (dict(around=25, limit=15, compact_runs=True),
       {'around': ['25'], 'limit': ['15'], 'compact_runs': ['1']}),
    )
    for kwargs, expected_query in cases:
      with self.subTest(kwargs=kwargs):
        self.client.conversation_messages(9, **kwargs)
        rec = self.srv.requests[-1]
        self.assertEqual((rec['method'], rec['path']), ('GET', '/api/v1/conversations/9/messages'))
        self.assertEqual(rec['query'], expected_query)

  def test_compact_run_defaults_params_and_pagination(self):
    self.client.compact_run(10, 42)
    rec = self.srv.requests[-1]
    self.assertEqual((rec['method'], rec['path'], rec['query'], rec['auth']),
                     ('GET', '/api/v1/conversations/10/compact-runs/42', {'limit': ['50']}, 'Bearer test-tok'))

    self.client.compact_run(cid=10, run_id=42, before=39, limit=25)
    rec = self.srv.requests[-1]
    self.assertEqual((rec['path'], rec['query']),
                     ('/api/v1/conversations/10/compact-runs/42', {'before': ['39'], 'limit': ['25']}))

    self.client.compact_run(10, 42, limit=None)
    rec = self.srv.requests[-1]
    self.assertEqual((rec['path'], rec['raw_query'], rec['query']),
                     ('/api/v1/conversations/10/compact-runs/42', '', {}))

    self.client.compact_run(10, 42, before=39, limit=None)
    rec = self.srv.requests[-1]
    self.assertEqual((rec['path'], rec['query']),
                     ('/api/v1/conversations/10/compact-runs/42', {'before': ['39']}))

    all_items = [{'id': mid, 'body': f'line {mid}'} for mid in (105, 104, 103, 102, 101)]

    def page_responder(req):
      lim = int(req['query']['limit'][0])
      bef = int(req['query']['before'][0]) if 'before' in req['query'] else None
      eligible = [row for row in all_items if bef is None or row['id'] < bef]
      page = eligible[:lim]
      has_more = len(eligible) > lim
      return 200, {
        'conversation_id': 10,
        'run_id': 101,
        'total_count': len(all_items),
        'items': page,
        'has_more': has_more,
        'next_before': page[-1]['id'] if (has_more and page) else None,
      }

    self.srv.requests.clear()
    self.srv.responder = page_responder
    collected = []
    before = None
    pages = []
    while True:
      res = self.client.compact_run(10, 101, before=before, limit=2)
      pages.append((res['has_more'], res['next_before'], [r['id'] for r in res['items']]))
      collected.extend(r['id'] for r in res['items'])
      if not res['has_more']:
        break
      before = res['next_before']

    self.assertEqual(pages, [
      (True, 104, [105, 104]),
      (True, 102, [103, 102]),
      (False, None, [101]),
    ])
    self.assertEqual(collected, [105, 104, 103, 102, 101])
    self.assertEqual(
      [(r['path'], r['query']) for r in self.srv.requests],
      [
        ('/api/v1/conversations/10/compact-runs/101', {'limit': ['2']}),
        ('/api/v1/conversations/10/compact-runs/101', {'before': ['104'], 'limit': ['2']}),
        ('/api/v1/conversations/10/compact-runs/101', {'before': ['102'], 'limit': ['2']}),
      ],
    )

  def test_compact_run_validation_and_http_errors(self):
    bad_ints = (0, -1, True, False, '10', 2**63)
    for bad in bad_ints:
      with self.subTest(bad_id=bad):
        with self.assertRaises(ValueError):
          self.client.compact_run(bad, 1)
        with self.assertRaises(ValueError):
          self.client.compact_run(1, bad)
        with self.assertRaises(ValueError):
          self.client.compact_run(1, 2, before=bad)
        with self.assertRaises(ValueError):
          self.client.compact_run(1, 2, limit=bad)
    self.assertEqual(self.srv.requests, [])

    for status, code, msg in (
      (404, 'no_compact_run', 'unknown compact run'),
      (403, 'not_member', 'you are not in this conversation'),
    ):
      self.srv.responder = lambda _r, s=status, c=code, m=msg: (s, {'error': c, 'message': m})
      with self.assertRaises(LyraError) as ctx:
        self.client.compact_run(10, 999)
      self.assertEqual((ctx.exception.status, ctx.exception.code), (status, code))


if __name__ == '__main__':
  unittest.main()
