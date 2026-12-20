"""Synthetic CLI/HTTP fixtures for explicit, private attachment reads (Task #378)."""
import contextlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import os
from pathlib import Path
import stat
import subprocess
import tempfile
import threading
import unittest
from unittest.mock import patch

import lyra_link
from lyralib import store, turnstate


TOKEN = 'synthetic-reader-token'
CONTENT = b'private-fixture-content'
ROUTE = '/api/v1/attachments/42'


class AttachmentReadTests(unittest.TestCase):
  def setUp(self):
    tmp = tempfile.TemporaryDirectory()
    self.addCleanup(tmp.cleanup)
    self.root = Path(tmp.name).resolve()
    env = patch.dict(os.environ, LYRA_LINK_STATE_DIR=str(self.root))
    env.start()
    self.addCleanup(env.stop)
    self.calls = []
    self.reply = (200, 'application/json; charset=utf-8', b'{"available":true}')
    self.truncated = False
    fixture = self

    class Handler(BaseHTTPRequestHandler):
      def log_message(self, *args):
        pass

      def do_GET(self):
        fixture.calls.append((self.path, self.headers.get('Authorization') == 'Bearer ' + TOKEN,
                              self.headers.get('Cache-Control'), self.headers.get('If-None-Match')))
        status, mime, data = fixture.reply
        self.send_response(status)
        if mime:
          self.send_header('Content-Type', mime)
        if status == 302 and self.path != '/other':
          self.send_header('Location', '/other')
        self.send_header('Content-Disposition', 'attachment; filename="../../untrusted.cmd"')
        self.send_header('Content-Length', str(len(data) + int(fixture.truncated)))
        self.end_headers()
        self.wfile.write(data)

    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    self.addCleanup(server.server_close)
    worker = threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True)
    worker.start()
    self.addCleanup(worker.join, 5)
    self.addCleanup(server.shutdown)
    self.cfg = {'server_url': 'http://127.0.0.1:%d' % server.server_port}
    store.write_json(store.config_path('reader'), self.cfg)
    store.write_json(store.creds_path('reader'), {'token': TOKEN, 'principal': {'handle': 'reader'}})
    self.directory = self.root / 'reader' / 'attachments'

  def run_cli(self, *options, handle='reader', code=0):
    stdout, stderr = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
      result = lyra_link.main(['attachment-read', handle, *options])
    output = stdout.getvalue() + stderr.getvalue()
    for hidden in (TOKEN, CONTENT.decode(), 'untrusted.cmd', 'Traceback'):
      self.assertNotIn(hidden, output)
    self.assertEqual(result, code, output)
    self.stderr = stderr.getvalue()
    return json.loads(stdout.getvalue())

  def test_availability_only_and_explicit_variants(self):
    self.reply = (200, 'application/json', json.dumps(
        {'available': True, 'name': CONTENT.decode(), 'extra': TOKEN}).encode())
    self.assertEqual(self.run_cli('--id', '42'), {'available': True})
    self.assertEqual(self.run_cli('--id', '42', '--variant', 'metadata'), {'available': True})
    self.assertFalse(self.directory.exists())
    paths = []
    for variant, mime, extension, data in [
        ('original', 'text/plain; charset=utf-8', '.txt', CONTENT + b'\r\n'),
        ('original', 'text/plain', '.txt', CONTENT + b' changed'),
        ('thumb', 'image/webp', '.webp', b'RIFF\x00\xff' + CONTENT),
        ('view', 'image/png', '.png', b'\x89PNG\r\n\x1a\n' + CONTENT)]:
      self.reply = (200, mime, data)
      result = self.run_cli('--id', '42', '--variant', variant)
      path = Path(result['local_path'])
      self.assertEqual(path.parent, self.directory)
      self.assertEqual(path.suffix, extension)
      self.assertEqual(result['variant'], variant)
      self.assertEqual(result['size_bytes'], len(data))
      self.assertEqual(path.read_bytes(), data)
      paths.append(path)
    self.assertEqual(len(set(paths)), len(paths))
    self.assertEqual(paths[0].read_bytes(), CONTENT + b'\r\n')
    self.assertEqual(self.calls, [(ROUTE + query, True, 'no-cache, no-store', None)
                                 for query in ('?metadata=1', '?metadata=1', '', '', '?thumb=1', '?view=1')])

  def test_revocation_denial_and_no_fallback(self):
    self.reply = (200, 'image/webp', CONTENT)
    previous = self.run_cli('--id', '42', '--variant', 'view')
    body = json.dumps({'error': TOKEN, 'message': CONTENT.decode()}).encode()
    for status in (403, 401, 404, 410, 503, 302, 304):
      self.reply = (status, 'application/json', body)
      denied = self.run_cli('--id', '42', '--variant', 'view', code=1)
      self.assertEqual(denied['status'], status)
      self.assertNotIn('local_path', denied)
    self.assertEqual([call[0] for call in self.calls], [ROUTE + '?view=1'] * 8)
    self.assertEqual(list(self.directory.iterdir()), [Path(previous['local_path'])])
    self.assertFalse((self.root / 'reader' / 'daemon.log').exists())
    self.assertFalse((self.root / 'reader' / 'ledger.json').exists())

  def test_old_server_wrong_response_is_never_a_success(self):
    for mime, data in [('image/jpeg', CONTENT), ('application/json', CONTENT),
                       ('application/json', b'{"available":1}'), ('application/json', b'[]')]:
      self.reply = (200, mime, data)
      self.run_cli('--id', '42', code=1)
    for mime in ('application/json', 'text/html', None):
      self.reply = (200, mime, CONTENT)
      self.run_cli('--id', '42', '--variant', 'thumb', code=1)
    self.assertEqual([call[0] for call in self.calls],
                     [ROUTE + '?metadata=1'] * 4 + [ROUTE + '?thumb=1'] * 3)
    self.assertFalse(list(self.directory.glob('*')))

  def test_local_capabilities_follow_actual_media_type(self):
    store.write_json(store.config_path('reader'), dict(self.cfg, supports_files=False))
    # Older servers can serve file bytes for a preview request.
    self.reply = (200, 'text/plain', CONTENT)
    self.run_cli('--id', '42', '--variant', 'thumb', code=1)
    self.assertFalse(list(self.directory.glob('*')))
    self.reply = (200, 'image/jpeg', CONTENT)
    self.run_cli('--id', '42', '--variant', 'view')
    store.write_json(store.config_path('reader'), dict(self.cfg, supports_images=False))
    self.run_cli('--id', '42', '--variant', 'original', code=1)
    self.assertEqual([call[0] for call in self.calls], [ROUTE + '?thumb=1', ROUTE + '?view=1'])
    self.assertEqual(len(list(self.directory.iterdir())), 1)

  def test_interrupted_body_is_neither_published_nor_retried(self):
    self.reply = (200, 'text/plain', CONTENT)
    self.truncated = True
    self.run_cli('--id', '42', '--variant', 'original', code=1)
    self.assertEqual(len(self.calls), 1)
    self.assertFalse(self.directory.exists())

  def test_handle_and_id_are_explicit_and_bound(self):
    for raw in ('0', '-1', '9223372036854775808', '1_2', '1?view=1', '１２'):
      self.run_cli('--id', raw, code=1)
    self.run_cli('--id', '1', '--id', '2', code=1)
    self.run_cli('--id', '1', '--variant', 'thumb', '--variant', 'original', code=1)
    for args in (['--id', '42'], ['reader', '--id', '42', '--output', 'other'],
                 ['reader', '--id', '42', '--variant', 'binary']):
      with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
        lyra_link.main(['attachment-read', *args])
    for handle in ('', '../reader', 'missing'):
      self.run_cli('--id', '42', handle=handle, code=1)
    for principal in ({'handle': 'other'}, {}):
      store.write_json(store.creds_path('reader'), {'token': TOKEN, 'principal': principal})
      self.run_cli('--id', '42', code=1)
    self.assertEqual(self.calls, [])

  def test_managed_reads_share_budget_and_canonical_signature(self):
    store.write_json(self.root / store.LEGATUS_MARKER, {'handle': 'reader'})
    turnstate.start(self.root, 'reader', {'id': 9, 'conversation_id': 11}, [{'id': 9}])
    self.run_cli('--id', '42', handle='other', code=1)
    with patch.object(turnstate.time, 'time', return_value=1234567890):
      self.run_cli('--id', '42')
      self.assertIn('read budget 1/4', self.stderr)
      self.run_cli('--id', '042', '--variant', 'metadata', code=1)
      self.reply = (403, 'application/json', b'{}')
      for variant in ('original', 'thumb', 'view'):
        self.assertEqual(self.run_cli('--id', '42', '--variant', variant, code=1)['status'], 403)
      denied = self.run_cli('--id', '43', code=1)
    self.assertIn('0/4 remaining', denied['message'])
    state = turnstate.snapshot(self.root)
    self.assertEqual((state['reads'], state['writes'], state['blocks']), (4, 0, 2))
    self.assertEqual(len(self.calls), 4)

  def test_local_failure_is_private_and_cleans_new_file(self):
    with patch.dict(os.environ, OneDrive=str(self.root)):
      self.run_cli('--id', '42', '--variant', 'original', code=1)
    self.assertFalse(self.calls)
    self.reply = (200, 'text/plain', CONTENT)
    delivery = store.attachments_dir('reader') / '42.txt'
    delivery.write_bytes(b'earlier')
    with patch.object(os, 'fsync', side_effect=OSError(TOKEN)):
      self.run_cli('--id', '42', '--variant', 'original', code=1)
    self.assertEqual(list(self.directory.iterdir()), [delivery])
    self.assertEqual(delivery.read_bytes(), b'earlier')

  def test_private_before_write_and_on_disk(self):
    self.reply = (200, 'text/plain', CONTENT)
    if os.name != 'nt':
      path = Path(self.run_cli('--id', '42', '--variant', 'original')['local_path'])
      self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
      self.assertEqual(stat.S_IMODE(self.directory.stat().st_mode), 0o700)
      return
    with patch.object(store, '_private_windows_file', side_effect=subprocess.TimeoutExpired(TOKEN, 1)):
      self.run_cli('--id', '42', '--variant', 'original', code=1)
    self.assertFalse(list(self.directory.iterdir()))
    secure = store._private_windows_file

    def private_empty_file(name):
      self.assertEqual(Path(name).stat().st_size, 0)
      secure(name)

    with patch.object(store, '_private_windows_file', side_effect=private_empty_file) as guard:
      path = Path(self.run_cli('--id', '42', '--variant', 'original')['local_path'])
      guard.assert_called_once()
    script = """
$ErrorActionPreference = 'Stop'
$sid = [Security.Principal.WindowsIdentity]::GetCurrent().User
foreach ($p in @($env:TEST_FILE, [IO.Path]::GetDirectoryName($env:TEST_FILE))) {
  $a = Get-Acl -LiteralPath $p
  $rules = @($a.GetAccessRules($true, $true, [Security.Principal.SecurityIdentifier]))
  if (!$a.AreAccessRulesProtected -or $rules.Count -ne 1 -or $rules[0].IsInherited -or
      $rules[0].IdentityReference -ne $sid -or $rules[0].AccessControlType -ne 'Allow' -or
      $rules[0].FileSystemRights -ne 'FullControl') { throw 'Expected private ACL' }
}
"""
    subprocess.run(['powershell.exe', '-NoProfile', '-NonInteractive', '-Command', script],
                   env={**os.environ, 'TEST_FILE': str(path)}, timeout=15, check=True,
                   creationflags=subprocess.CREATE_NO_WINDOW, capture_output=True)


if __name__ == '__main__':
  unittest.main()
