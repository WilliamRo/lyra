"""Offline unit tests for Task #391 Part 2 Atrium board & custom icon client/CLI commands."""

import base64
import contextlib
import hashlib
from http.server import BaseHTTPRequestHandler, HTTPServer
import io
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, unquote, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent))

import lyra_link  # noqa: E402
from lyralib import store  # noqa: E402
from lyralib.client import ATRIUM_ICON_DEFAULT_MAX_BYTES, Client, LyraError  # noqa: E402

_PNG_BYTES = base64.b64decode(
  'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=='
)
_JPEG_BYTES = b'\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00\xff\xd9'
_WEBP_BYTES = base64.b64decode('UklGRh4AAABXRUJQVlA4TBEAAAAvAAAAAAfQ//73v/+BiOh/AAA=')
_SHA = hashlib.sha256(_WEBP_BYTES).hexdigest()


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
          'query': parse_qs(parts.query, keep_blank_values=True),
          'content_type': self.headers.get('Content-Type') or '',
          'x_filename': self.headers.get('X-Filename') or '',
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
      do_PATCH = _handle
      do_DELETE = _handle

    self.httpd = HTTPServer(('127.0.0.1', 0), Handler)
    self.base = f'http://127.0.0.1:{self.httpd.server_port}'
    self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
    self.thread.start()

  def close(self):
    self.httpd.shutdown()
    self.httpd.server_close()
    self.thread.join(timeout=5)


class AtriumClientTests(unittest.TestCase):
  def setUp(self):
    self.srv = _RecordingServer()
    self.addCleanup(self.srv.close)
    self.client = Client(self.srv.base, token='test-tok', timeout=5.0)
    self.tmp = Path(tempfile.mkdtemp(prefix='lyra-atrium-cli-'))
    self.addCleanup(shutil.rmtree, self.tmp, True)

  def test_board_list_apply_and_icons_list(self):
    self.srv.responder = lambda r: (200, {'rev': 4, 'items': [], 'folders': [], 'order': []})
    res = self.client.atrium_get()
    self.assertEqual(res['rev'], 4)
    self.assertEqual((self.srv.requests[-1]['method'], self.srv.requests[-1]['path']), ('GET', '/api/v1/atrium'))

    self.srv.responder = lambda r: (200, {'rev': 5, 'items': []})
    ops = [{'op': 'set_icon', 'item_id': 7, 'icon_ref': f'sha256:{_SHA}'}]
    self.client.atrium_apply(4, ops)
    rec = self.srv.requests[-1]
    self.assertEqual((rec['method'], rec['path']), ('POST', '/api/v1/atrium/ops'))
    self.assertEqual(json.loads(rec['body']), {'expected_rev': 4, 'ops': ops})

    self.client.atrium_apply(5, ops, client_op_id='op-key-1')
    rec2 = self.srv.requests[-1]
    self.assertEqual(json.loads(rec2['body']), {'expected_rev': 5, 'ops': ops, 'client_op_id': 'op-key-1'})

    self.srv.responder = lambda r: (200, {'icons_rev': 2, 'count': 0, 'icons': []})
    self.assertEqual(self.client.atrium_icons_list()['icons_rev'], 2)
    self.assertEqual((self.srv.requests[-1]['method'], self.srv.requests[-1]['path']), ('GET', '/api/v1/atrium/icons'))

  def test_icon_upload_png_jpeg_webp_bytes_and_dedupe(self):
    cases = (
      ('alpha logo.png', _PNG_BYTES, 'image/png', 201, False),
      ('photo.jpg', _JPEG_BYTES, 'image/jpeg', 201, False),
      ('mark.webp', _WEBP_BYTES, 'image/webp', 200, True),
    )
    for fname, raw, mime, status, dedup in cases:
      fpath = self.tmp / fname
      fpath.write_bytes(raw)
      self.srv.responder = lambda r, s=status, d=dedup: (s, {'icon': {'id': 9, 'sha256': _SHA}, 'deduplicated': d})
      res = self.client.atrium_icon_upload(fpath, name='My Icon' if mime == 'image/png' else None)
      self.assertEqual(res['deduplicated'], dedup)
      rec = self.srv.requests[-1]
      self.assertEqual((rec['method'], rec['path']), ('POST', '/api/v1/atrium/icons'))
      self.assertEqual(rec['content_type'], mime)
      self.assertEqual(unquote(rec['x_filename']), fname)
      self.assertEqual(rec['body'], raw)
      if mime == 'image/png':
        self.assertEqual(rec['query'], {'name': ['My Icon']})
      else:
        self.assertEqual(rec['query'], {})

    # Raw bytes upload with explicit matching mime_type and filename.
    self.srv.responder = lambda r: (201, {'icon': {'id': 10, 'sha256': _SHA}, 'deduplicated': False})
    self.client.atrium_icon_upload(_PNG_BYTES, mime_type='image/png', filename='/tmp/sub/custom.png')
    rec = self.srv.requests[-1]
    self.assertEqual(rec['content_type'], 'image/png')
    self.assertEqual(unquote(rec['x_filename']), 'custom.png')
    self.assertEqual(rec['body'], _PNG_BYTES)

  def test_icon_upload_and_mutation_local_validation(self):
    with self.assertRaises(ValueError):
      self.client.atrium_icon_upload(self.tmp / 'missing.png')
    with self.assertRaises(ValueError):
      self.client.atrium_icon_upload(self.tmp)
    empty = self.tmp / 'empty.png'
    empty.write_bytes(b'')
    with self.assertRaises(ValueError):
      self.client.atrium_icon_upload(empty)
    with self.assertRaises(ValueError):
      self.client.atrium_icon_upload(b'')
    svg = self.tmp / 'bad.svg'
    svg.write_bytes(b'<svg xmlns="http://www.w3.org/2000/svg"></svg>')
    with self.assertRaises(ValueError):
      self.client.atrium_icon_upload(svg)
    gif = self.tmp / 'bad.gif'
    gif.write_bytes(b'GIF89a\x01\x00\x01\x00')
    with self.assertRaises(ValueError):
      self.client.atrium_icon_upload(gif)
    big = self.tmp / 'big.png'
    big.write_bytes(_PNG_BYTES + b'\x00' * (ATRIUM_ICON_DEFAULT_MAX_BYTES + 1))
    with self.assertRaises(ValueError):
      self.client.atrium_icon_upload(big)
    with self.assertRaises(ValueError):
      self.client.atrium_icon_upload(_PNG_BYTES, max_bytes=len(_PNG_BYTES) - 1)
    with self.assertRaises(ValueError):
      self.client.atrium_icon_upload(_PNG_BYTES, mime_type='image/jpeg')
    with self.assertRaises(ValueError):
      self.client.atrium_icon_upload(_PNG_BYTES, name='   ')
    with self.assertRaises(ValueError):
      self.client.atrium_apply(-1, [{'op': 'set_icon', 'item_id': 1, 'icon_ref': 'auto'}])
    with self.assertRaises(ValueError):
      self.client.atrium_apply(0, [])
    with self.assertRaises(ValueError):
      self.client.atrium_icon_rename(0, 'X')
    with self.assertRaises(ValueError):
      self.client.atrium_icon_rename(1, '   ')
    with self.assertRaises(ValueError):
      self.client.atrium_icon_delete(True)
    self.assertEqual(self.srv.requests, [])

  def test_icon_rename_and_delete(self):
    self.srv.responder = lambda r: (200, {'icon': {'id': 12, 'name': 'Renamed'}})
    self.client.atrium_icon_rename(12, 'Renamed')
    rec = self.srv.requests[-1]
    self.assertEqual((rec['method'], rec['path']), ('PATCH', '/api/v1/atrium/icons/12'))
    self.assertEqual(json.loads(rec['body']), {'name': 'Renamed'})

    self.srv.responder = lambda r: (200, {'ok': True, 'deleted_id': 12})
    self.client.atrium_icon_delete(12, force=False)
    self.assertEqual((self.srv.requests[-1]['method'], self.srv.requests[-1]['path']), ('DELETE', '/api/v1/atrium/icons/12'))
    self.assertEqual(self.srv.requests[-1]['query'], {})

    self.client.atrium_icon_delete(12, force=True)
    self.assertEqual(self.srv.requests[-1]['query'], {'force': ['1']})


class AtriumCliTests(unittest.TestCase):
  def setUp(self):
    self.tmp = tempfile.mkdtemp(prefix='lyra-atrium-cli-state-')
    self.addCleanup(shutil.rmtree, self.tmp, True)
    os.environ['LYRA_LINK_STATE_DIR'] = self.tmp
    self.addCleanup(lambda: os.environ.pop('LYRA_LINK_STATE_DIR', None))
    self.client = Mock()

  def _run(self, *args):
    buf = io.StringIO()
    with patch.object(lyra_link, '_client', return_value=self.client), contextlib.redirect_stdout(buf):
      rc = lyra_link.main(['atrium', *args])
    raw = buf.getvalue().strip()
    return rc, json.loads(raw) if raw else None

  def test_list_icons_upload_rename_delete_and_set_icon(self):
    self.client.atrium_get.return_value = {'rev': 7, 'items': []}
    rc, data = self._run('list', 'larry')
    self.assertEqual((rc, data['rev']), (0, 7))

    self.client.atrium_icons_list.return_value = {'icons_rev': 3, 'icons': []}
    rc, data = self._run('icons', '--handle', 'larry')
    self.assertEqual((rc, data['icons_rev']), (0, 3))

    rc, err = self._run('list', 'larry', '--handle', 'other')
    self.assertEqual((rc, err['error']), (1, 'local'))

    png = Path(self.tmp) / 'badge.png'
    png.write_bytes(_PNG_BYTES)
    self.client.atrium_icon_upload.return_value = {'icon': {'id': 5, 'sha256': _SHA}, 'deduplicated': False}
    rc, data = self._run('upload-icon', '--handle', 'larry', str(png), '--name', 'Badge')
    self.assertEqual((rc, data['icon']['id']), (0, 5))
    self.client.atrium_icon_upload.assert_called_once_with(str(png), name='Badge')

    self.client.atrium_icon_rename.return_value = {'icon': {'id': 5, 'name': 'New'}}
    rc, data = self._run('rename-icon', '--handle', 'larry', '5', '--name', 'New')
    self.assertEqual((rc, data['icon']['name']), (0, 'New'))
    self.client.atrium_icon_rename.assert_called_once_with(5, 'New')

    self.client.atrium_icon_delete.return_value = {'ok': True, 'deleted_id': 5}
    rc, _ = self._run('delete-icon', '--handle', 'larry', '5', '--force')
    self.assertEqual(rc, 0)
    self.client.atrium_icon_delete.assert_called_once_with(5, force=True)

    # set-icon auto-fetches rev when --base-rev omitted.
    self.client.atrium_get.reset_mock()
    self.client.atrium_apply.return_value = {'rev': 8}
    rc, data = self._run('set-icon', '--handle', 'larry', '42', f'sha256:{_SHA}')
    self.assertEqual((rc, data['rev']), (0, 8))
    self.client.atrium_get.assert_called_once()
    self.client.atrium_apply.assert_called_once_with(
      7, [{'op': 'set_icon', 'item_id': 42, 'icon_ref': f'sha256:{_SHA}'}], client_op_id=None,
    )

    # set-icon with explicit --base-rev skips atrium_get and supports glyph + auto + client_op_id.
    self.client.atrium_get.reset_mock()
    self.client.atrium_apply.reset_mock()
    rc, _ = self._run('set-icon', '--handle', 'larry', '--item-id', '42', '--icon', 'glyph:cards:teal',
                      '--base-rev', '9', '--client-op-id', 'cli-1')
    self.assertEqual(rc, 0)
    self.client.atrium_get.assert_not_called()
    self.client.atrium_apply.assert_called_once_with(
      9, [{'op': 'set_icon', 'item_id': 42, 'icon_ref': 'glyph:cards:teal'}], client_op_id='cli-1',
    )

    self.client.atrium_apply.reset_mock()
    rc, _ = self._run('set-icon', '--handle', 'larry', '42', 'auto', '--expected-rev', '10')
    self.assertEqual(rc, 0)
    self.client.atrium_apply.assert_called_once_with(
      10, [{'op': 'set_icon', 'item_id': 42, 'icon_ref': 'auto'}], client_op_id=None,
    )

    # Malformed icon_ref rejected locally without calling API.
    self.client.atrium_apply.reset_mock()
    rc, err = self._run('set-icon', '--handle', 'larry', '42', 'sha256:bad')
    self.assertEqual((rc, err['error']), (1, 'local'))
    self.client.atrium_apply.assert_not_called()

  def test_error_guidance_messages(self):
    cases = (
      (404, 'no_atrium_icon', {}, "That icon was deleted. Run 'atrium icons' to refresh."),
      (409, 'stale_rev', {'current_rev': 12}, "atrium list"),
      (403, 'owner_locked', {}, 'locked by the Owner'),
      (403, 'guest_widget_owner_only', {}, 'Guest-written'),
      (403, 'not_readable', {}, 'conversation'),
      (403, 'atrium_forbidden', {}, 'Senator, Consul, or Owner'),
      (409, 'icon_in_use', {'usage_count': 3}, '--force'),
      (503, 'image_processing_unavailable', {}, 'Pillow'),
      (413, 'icon_too_large', {}, '1 MiB'),
      (409, 'icon_library_full', {}, 'Delete an icon first'),
      (429, 'rate_limited', {'retry_after': 120}, '2 min'),
    )
    for status, code, extra, expected in cases:
      with self.subTest(code=code):
        body = {'error': code, 'message': 'server msg', **extra}
        self.client.atrium_apply.side_effect = LyraError(status, code, 'server msg', body)
        rc, out = self._run('set-icon', '--handle', 'larry', '1', 'glyph:cards:teal', '--base-rev', '0')
        self.assertEqual(rc, 1)
        self.assertEqual((out['error'], out['status']), (code, status))
        self.assertIn(expected, out['hint'])
        self.assertEqual(out['message'], out['hint'])
        if code == 'icon_in_use':
          self.assertIn('3 Atrium app(s)', out['hint'])

  def test_legatus_marker_ownership_enforced(self):
    root = Path(self.tmp)
    store.write_json(root / store.LEGATUS_MARKER, {'handle': 'larry'})
    self.client.atrium_icons_list.return_value = {'icons_rev': 0, 'icons': []}
    rc, data = self._run('icons')
    self.assertEqual((rc, data['icons_rev']), (0, 0))
    rc, err = self._run('icons', '--handle', 'other')
    self.assertEqual((rc, err['error']), (1, 'local'))


if __name__ == '__main__':
  unittest.main()
