"""Task #527: Read-Only MCP widget_source & widget_media tools."""
import base64
import hashlib
import json
import struct
import sys
import unittest
import zlib
from pathlib import Path
from unittest import mock

TESTS_DIR = Path(__file__).resolve().parent
ROOT = TESTS_DIR.parent
for _p in (str(ROOT), str(TESTS_DIR)):
  if _p not in sys.path:
    sys.path.insert(0, _p)

import lyra_server  # noqa: E402
from lyra_server import guest_mcp  # noqa: E402
from lyra_server.events import ApiError  # noqa: E402
from lyra_server.mcp_tools import (  # noqa: E402
  MCP_TOOLS,
  WIDGET_SOURCE_DEFAULT_CHARS,
  WIDGET_SOURCE_MAX_CHARS,
  WIDGET_SOURCE_MIN_CHARS,
  _h_widget_media,
  _h_widget_source,
)
from lyra_server.widgets import bundle_path  # noqa: E402
import test_mcp as _tm  # noqa: E402

PUBLIC_URL = _tm.PUBLIC_URL

# Minimal valid raster fixtures for PNG, GIF, JPEG (if Pillow available) and WebP (RIFF/VP8L).
PNG_1X1 = base64.b64decode(
  'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=='
)
GIF_1X1 = base64.b64decode(
  'R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7'
)
WEBP_1X1 = base64.b64decode(
  'UklGRh4AAABXRUJQVlA4TBEAAAAvAAAAAAfQ//73v/+BiOh/AAA='
)
JPEG_1X1 = base64.b64decode(
  '/9j/4AAQSkZJRgABAQEASABIAAD/2wBDAP//////////////////////////////////////////////////////////////////////////////////////'
  'wgALCAABAAEBAREA/8QAFBABAAAAAAAAAAAAAAAAAAAAAP/aAAgBAQABPxA='
)


def _make_png(width, height, *, noise=False):
  """Build a valid RGB PNG without requiring Pillow."""
  rows = []
  for y in range(height):
    if noise:
      row = bytes((y * 37 + x * 17 + c * 53) & 0xff for x in range(width) for c in range(3))
    else:
      row = bytes([(y * 7) & 0xff, (y * 13) & 0xff, 0x80]) * width
    rows.append(b'\x00' + row)
  raw = b''.join(rows)

  def chunk(kind, data):
    return struct.pack('>I', len(data)) + kind + data + struct.pack('>I', zlib.crc32(kind + data) & 0xffffffff)

  ihdr = struct.pack('>IIBBBBB', width, height, 8, 2, 0, 0, 0)
  return b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', ihdr) + chunk(b'IDAT', zlib.compress(raw, 1)) + chunk(b'IEND', b'')


def _make_large_incompressible_png(width=240, height=240):
  """Produce a larger valid PNG (~40-90 KB) suitable for inline-cap and WebP downshift tests."""
  rows = []
  state = 0x12345678
  for y in range(height):
    buf = bytearray(1 + width * 3)
    buf[0] = 0
    for i in range(1, len(buf)):
      state = (state * 1103515245 + 12345) & 0x7fffffff
      buf[i] = (state >> 16) & 0xff
    rows.append(bytes(buf))
  raw = b''.join(rows)

  def chunk(kind, data):
    return struct.pack('>I', len(data)) + kind + data + struct.pack('>I', zlib.crc32(kind + data) & 0xffffffff)

  ihdr = struct.pack('>IIBBBBB', width, height, 8, 2, 0, 0, 0)
  return b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', ihdr) + chunk(b'IDAT', zlib.compress(raw, 1)) + chunk(b'IEND', b'')


class McpWidgetSourceMediaTests(unittest.TestCase):
  _boot = _tm.McpPhase1Tests._boot
  _http = _tm.McpPhase1Tests._http
  _json_req = _tm.McpPhase1Tests._json_req
  _login_owner = _tm.McpPhase1Tests._login_owner
  _enroll_guest = _tm.McpPhase1Tests._enroll_guest
  _join_agent = _tm.McpPhase1Tests._join_agent
  _dcr_to_token = _tm.McpPhase1Tests._dcr_to_token
  _rpc = _tm.McpPhase1Tests._rpc
  _call_tool = _tm.McpPhase1Tests._call_tool

  def _owner(self, method, path, payload=None):
    st, _rh, data = self._json_req(self.base, method, path, payload, headers={'Origin': PUBLIC_URL}, jar=self.jar)
    return st, data

  def _call(self, name, args=None, token=None):
    st, _rh, data = self._call_tool(self.base, token or self.sen_tok, name, args or {})
    self.assertEqual(st, 200, (name, data))
    return data

  def _ok(self, name, args=None, token=None):
    data = self._call(name, args, token=token)
    self.assertNotIn('error', data, (name, data))
    res = data['result']
    self.assertFalse(res['isError'], (name, res))
    return res

  def _err(self, name, args=None, token=None):
    data = self._call(name, args, token=token)
    if 'error' in data:
      return ('rpc', data['error']['code'], data['error']['message'])
    res = data['result']
    self.assertTrue(res['isError'], (name, res))
    sc = res['structuredContent']
    return ('tool', sc.get('status'), sc.get('error'), sc)

  def _grant_read_all(self, on=True, pid=None):
    st, data = self._owner('PATCH', f"/api/v1/admin/principals/{pid or self.sen_seat['id']}", {'mcp_read_all': on})
    self.assertEqual(st, 200, data)
    return data

  def _audit_count(self, tool, cid, pid=None):
    row = self.app.db.one(
      'SELECT COALESCE(SUM(reads), 0) FROM mcp_read_all_audit WHERE principal_id=? AND conversation_id=? AND tool=?',
      (pid or self.sen_seat['id'], cid, tool),
    )
    return int(row[0]) if row else 0

  def setUp(self):
    _d, self.settings, self.clock, self.app, self.base = self._boot()
    self.jar, _ = self._login_owner(self.base, self.settings)

    # 1. Remote MCP Senator seat (not initially in hidden project).
    _c1, tok1, self.sen_seat = self._dcr_to_token(
      self.base, self.app, self.settings, owner_jar=self.jar, display_name='Remote Sen', handle='remsen',
    )
    self.sen_tok = tok1['access_token']
    st, _rh, _ = self._json_req(
      self.base, 'POST', '/api/v1/senate/senators', {'principal_id': self.sen_seat['id']},
      headers={'Origin': PUBLIC_URL}, jar=self.jar,
    )
    self.assertEqual(st, 200)

    # 2. Regular Remote MCP member agent (not a Senator).
    _c2, tok2, self.mem_seat = self._dcr_to_token(
      self.base, self.app, self.settings, owner_jar=self.jar, display_name='Member Bot', handle='membot',
    )
    self.mem_tok = tok2['access_token']

    # 3. Regular Remote MCP non-member agent (not a Senator).
    _c3, tok3, self.out_seat = self._dcr_to_token(
      self.base, self.app, self.settings, owner_jar=self.jar, display_name='Outsider Bot', handle='outbot',
    )
    self.out_tok = tok3['access_token']

    # Project where membot is a member, while remsen & outbot are NOT members.
    st, proj = self._owner('POST', '/api/v1/projects', {
      'name': 'Widget Lab', 'pm_principal_id': self.mem_seat['id'], 'member_ids': [self.mem_seat['id']],
    })
    self.assertEqual(st, 200, proj)
    self.proj = proj['project']
    self.cid = self.proj['conversation_id']

    # Project where remsen IS a member (to confirm joined reads are never logged in mcp_read_all_audit).
    st, jproj = self._owner('POST', '/api/v1/projects', {
      'name': 'Joined Lab', 'pm_principal_id': self.sen_seat['id'], 'member_ids': [self.sen_seat['id']],
    })
    self.assertEqual(st, 200, jproj)
    self.joined_cid = jproj['project']['conversation_id']

    # Guest enrolled in Widget Lab + human_dm with Owner.
    self.guest_jar, self.guest_pid, self.guest_handle = self._enroll_guest(
      self.base, self.jar, PUBLIC_URL, username='g_w527', project_ids=[self.proj['id']],
    )
    st, hdm_msg = self._owner('POST', '/api/v1/messages', {'to': self.guest_handle, 'body': 'Hello Guest'})
    self.assertEqual(st, 200, hdm_msg)
    self.hdm_cid = hdm_msg['message']['conversation_id']

  def _post_widget(self, cid, html, *, title='Sample Widget', mode='live', controller_id=None,
                   media_ids=None, private_states=None):
    payload = {
      'mode': mode,
      'title': title,
      'summary': 'Widget summary',
      'html': html,
    }
    if mode == 'live':
      payload['controller_principal_id'] = controller_id or self.mem_seat['id']
    if media_ids is not None:
      payload['media_attachment_ids'] = list(media_ids)
    if private_states is not None:
      payload['private_states'] = private_states
    st, res = self._owner('POST', f'/api/v1/conversations/{cid}/widgets', payload)
    self.assertEqual(st, 201, res)
    return res['message']['id']

  # --- Schema & catalog -----------------------------------------------------

  def test_catalog_version_and_guest_exclusion(self):
    self.assertEqual(lyra_server.__version__, '1.2.10')
    names = {t['name'] for t in MCP_TOOLS}
    self.assertIn('widget_source', names)
    self.assertIn('widget_media', names)
    guest_names = {t['name'] for t in guest_mcp.TOOLS}
    self.assertNotIn('widget_source', guest_names)
    self.assertNotIn('widget_media', guest_names)
    by_name = {t['name']: t for t in MCP_TOOLS}
    self.assertIs(by_name['widget_source']['inputSchema']['additionalProperties'], False)
    self.assertIs(by_name['widget_media']['inputSchema']['additionalProperties'], False)
    self.assertEqual(by_name['widget_source']['inputSchema']['required'], ['message_id'])
    self.assertEqual(by_name['widget_source']['inputSchema']['properties']['max_chars']['default'], WIDGET_SOURCE_DEFAULT_CHARS)
    self.assertEqual(by_name['widget_media']['inputSchema']['required'], ['message_id'])
    wm_props = by_name['widget_media']['inputSchema']['properties']
    self.assertEqual(wm_props['op'].get('default'), 'list')
    self.assertNotIn('default', wm_props['variant'])
    # Applying all advertised schema defaults on widget_media must form a valid call (no -32602 conflict).
    mid = self._post_widget(self.cid, '<p>Schema Defaults</p>', title='Defaults Widget', mode='static')
    default_args = {'message_id': mid, **{k: v['default'] for k, v in wm_props.items() if 'default' in v}}
    sc_def = self._ok('widget_media', default_args, token=self.mem_tok)['structuredContent']
    self.assertEqual(sc_def['count'], 0)

  # --- widget_source: full read, chunked UTF-8/CJK, sha256 pin, errors ------

  def test_widget_source_full_read_and_no_private_state_leak(self):
    owner_p = self.app.owner_principal()
    img = self.app.upload_attachment(owner_p, PNG_1X1, filename='chart.png',
                                     conversation_id=self.cid, declared_type='image/png')
    html = '<!doctype html><style>body{color:#222}</style><main>Widget Source Body</main><script>1+1</script>'
    mid = self._post_widget(
      self.cid, html, title='Alpha Chart', media_ids=[img['id']],
      private_states={str(self.mem_seat['id']): {'secret_token_hint': 'PRIVATE_STATE_ONLY'}},
    )
    res = self._ok('widget_source', {'message_id': mid}, token=self.mem_tok)
    sc = res['structuredContent']
    self.assertEqual(sc['message_id'], mid)
    self.assertEqual(sc['rev'], 1)
    self.assertEqual(sc['title'], 'Alpha Chart')
    self.assertEqual(sc['bundle_sha256'], hashlib.sha256(html.encode('utf-8')).hexdigest())
    self.assertEqual(sc['format_version'], 1)
    self.assertEqual(sc['total_chars'], len(html))
    self.assertEqual(sc['total_bytes'], len(html.encode('utf-8')))
    self.assertEqual(sc['offset'], 0)
    self.assertEqual(sc['returned_chars'], len(html))
    self.assertIsNone(sc['next_offset'])
    self.assertFalse(sc['has_more'])
    self.assertEqual(sc['media_count'], 1)
    self.assertEqual(sc['html'], html)
    self.assertNotIn('PRIVATE_STATE_ONLY', json.dumps(res))

  def test_widget_source_chunked_cjk_emoji_and_sha256_pin(self):
    # Mix ASCII, 3-byte CJK, and 4-byte emoji so chunk boundaries hit multi-byte codepoints.
    unit = '<div>中文测试数据🚀📊' + ('あいうえお' * 12) + '</div>\n'
    html = '<!doctype html><body>\n' + (unit * 45) + '</body>'
    self.assertGreater(len(html), WIDGET_SOURCE_MIN_CHARS * 2 + 200)
    self.assertGreater(len(html.encode('utf-8')), len(html))

    mid = self._post_widget(self.cid, html, title='CJK Widget', mode='static')
    expected_sha = hashlib.sha256(html.encode('utf-8')).hexdigest()

    # Chunked read with max_chars=1024 pinned by uppercase sha256 (case-insensitive pin check).
    chunks = []
    offset = 0
    calls = 0
    while True:
      sc = self._ok('widget_source', {
        'message_id': mid, 'offset': offset, 'max_chars': WIDGET_SOURCE_MIN_CHARS,
        'sha256': expected_sha.upper(),
      }, token=self.mem_tok)['structuredContent']
      calls += 1
      self.assertEqual(sc['offset'], offset)
      self.assertEqual(sc['bundle_sha256'], expected_sha)
      self.assertEqual(sc['total_chars'], len(html))
      self.assertEqual(sc['total_bytes'], len(html.encode('utf-8')))
      self.assertEqual(sc['returned_chars'], len(sc['html']))
      # Verify valid Unicode (no split surrogate / replacement char).
      sc['html'].encode('utf-8')
      chunks.append(sc['html'])
      if not sc['has_more']:
        self.assertIsNone(sc['next_offset'])
        break
      self.assertEqual(sc['next_offset'], offset + sc['returned_chars'])
      offset = sc['next_offset']

    self.assertGreaterEqual(calls, 3)
    self.assertEqual(''.join(chunks), html)

    # Offset at and past EOF returns empty slice cleanly.
    for eof_off in (len(html), len(html) + 500):
      sc_eof = self._ok('widget_source', {'message_id': mid, 'offset': eof_off}, token=self.mem_tok)['structuredContent']
      self.assertEqual(sc_eof['html'], '')
      self.assertEqual(sc_eof['returned_chars'], 0)
      self.assertFalse(sc_eof['has_more'])
      self.assertIsNone(sc_eof['next_offset'])

    # Update widget code -> stale sha256 pin returns 409 bundle_changed with current_sha256.
    new_html = '<!doctype html><p>Updated v2</p>'
    new_sha = hashlib.sha256(new_html.encode('utf-8')).hexdigest()
    st, patched = self._owner('PATCH', f'/api/v1/messages/{mid}/widget', {'expected_rev': 1, 'html': new_html})
    self.assertEqual(st, 200, patched)
    kind, status, code, payload = self._err(
      'widget_source', {'message_id': mid, 'offset': 1024, 'sha256': expected_sha}, token=self.mem_tok,
    )
    self.assertEqual((kind, status, code), ('tool', 409, 'bundle_changed'))
    self.assertEqual(payload['current_sha256'], new_sha)

    # Bad sha256 format -> 422 bad_bundle_sha256.
    kind, status, code, _ = self._err('widget_source', {'message_id': mid, 'sha256': 'not-a-hex'}, token=self.mem_tok)
    self.assertEqual((kind, status, code), ('tool', 422, 'bad_bundle_sha256'))

    # Out-of-bounds offset/max_chars or unknown/forbidden args -> JSON-RPC -32602.
    self.assertEqual(self._err('widget_source', {'message_id': mid, 'offset': -1}, token=self.mem_tok)[:2], ('rpc', -32602))
    self.assertEqual(
      self._err('widget_source', {'message_id': mid, 'max_chars': WIDGET_SOURCE_MIN_CHARS - 1}, token=self.mem_tok)[:2],
      ('rpc', -32602),
    )
    self.assertEqual(
      self._err('widget_source', {'message_id': mid, 'max_chars': WIDGET_SOURCE_MAX_CHARS + 1}, token=self.mem_tok)[:2],
      ('rpc', -32602),
    )
    self.assertEqual(
      self._err('widget_source', {'message_id': mid, 'include_all': True}, token=self.mem_tok)[:2],
      ('rpc', -32602),
    )
    self.assertEqual(
      self._err('widget_source', {'message_id': mid, 'extra': 1}, token=self.mem_tok)[:2],
      ('rpc', -32602),
    )

  def test_widget_source_missing_bundle_returns_410_without_audit(self):
    self._grant_read_all(True)
    html = '<p>Vanishing bundle</p>'
    sha = hashlib.sha256(html.encode('utf-8')).hexdigest()
    mid = self._post_widget(self.cid, html, title='Gone Widget', mode='static')
    (self.settings.attachments_path / bundle_path(sha)).unlink()
    kind, status, code, _ = self._err('widget_source', {'message_id': mid})
    self.assertEqual((kind, status, code), ('tool', 410, 'widget_bundle_unavailable'))
    self.assertEqual(self._audit_count('widget_source', self.cid), 0)

  # --- widget_media: list, get (variants), strict binding, caps, non-image --

  def test_widget_media_list_and_get_variants_and_strict_binding(self):
    owner_p = self.app.owner_principal()
    png_att = self.app.upload_attachment(owner_p, _make_png(40, 40, noise=True), filename='fig1.png',
                                         conversation_id=self.cid, declared_type='image/png')
    gif_att = self.app.upload_attachment(owner_p, GIF_1X1, filename='anim.gif',
                                         conversation_id=self.cid, declared_type='image/gif')
    jpg_att = self.app.upload_attachment(owner_p, JPEG_1X1, filename='photo.jpg',
                                         conversation_id=self.cid, declared_type='image/jpeg')
    webp_att = self.app.upload_attachment(owner_p, WEBP_1X1, filename='card.webp',
                                          conversation_id=self.cid, declared_type='image/webp')
    # Unrelated attachments: one on a chat message in SAME conv, one on ANOTHER widget, one pending upload.
    msg_att = self.app.upload_attachment(owner_p, PNG_1X1, filename='chat_only.png',
                                         conversation_id=self.cid, declared_type='image/png')
    st_m, _ = self._owner('POST', f'/api/v1/conversations/{self.cid}/messages', {
      'body': 'msg with pic', 'attachment_ids': [msg_att['id']],
    })
    self.assertEqual(st_m, 200)
    other_att = self.app.upload_attachment(owner_p, PNG_1X1, filename='other_widget.png',
                                           conversation_id=self.cid, declared_type='image/png')
    pending_att = self.app.upload_attachment(owner_p, PNG_1X1, filename='pending.png',
                                             conversation_id=self.cid, declared_type='image/png')

    mid_a = self._post_widget(self.cid, '<img data-i="0">', title='Media A',
                              media_ids=[png_att['id'], gif_att['id'], jpg_att['id'], webp_att['id']])
    mid_b = self._post_widget(self.cid, '<img data-i="0">', title='Media B',
                              media_ids=[other_att['id']])
    mid_empty = self._post_widget(self.cid, '<p>No images</p>', title='No Media', mode='static')

    # op omitted defaults to list; explicit op="list" returns identical manifest in binding order.
    sc_default = self._ok('widget_media', {'message_id': mid_a}, token=self.mem_tok)['structuredContent']
    sc_list = self._ok('widget_media', {'message_id': mid_a, 'op': 'list'}, token=self.mem_tok)['structuredContent']
    self.assertEqual(sc_default, sc_list)
    self.assertEqual(sc_list['message_id'], mid_a)
    self.assertEqual(sc_list['widget_message_id'], mid_a)
    self.assertEqual(sc_list['count'], 4)
    self.assertEqual([m['id'] for m in sc_list['media']], [png_att['id'], gif_att['id'], jpg_att['id'], webp_att['id']])
    self.assertEqual([m['position'] for m in sc_list['media']], [0, 1, 2, 3])

    sc_empty = self._ok('widget_media', {'message_id': mid_empty, 'op': 'list'}, token=self.mem_tok)['structuredContent']
    self.assertEqual(sc_empty['count'], 0)
    self.assertEqual(sc_empty['media'], [])

    # op="list" rejects attachment_id / variant.
    self.assertEqual(
      self._err('widget_media', {'message_id': mid_a, 'op': 'list', 'attachment_id': png_att['id']}, token=self.mem_tok)[:2],
      ('rpc', -32602),
    )
    self.assertEqual(
      self._err('widget_media', {'message_id': mid_a, 'op': 'list', 'variant': 'orig'}, token=self.mem_tok)[:2],
      ('rpc', -32602),
    )

    # op="get" across view (default), thumb, and orig for PNG and GIF.
    for variant in (None, 'view', 'thumb', 'orig'):
      req = {'message_id': mid_a, 'op': 'get', 'attachment_id': png_att['id']}
      if variant is not None:
        req['variant'] = variant
      res = self._ok('widget_media', req, token=self.mem_tok)
      sc = res['structuredContent']
      self.assertTrue(sc['inline'])
      self.assertEqual(sc['kind'], 'image')
      self.assertEqual(sc['attachment_id'], png_att['id'])
      self.assertEqual(sc['position'], 0)
      self.assertEqual(sc['requested_variant'], variant or 'view')
      self.assertEqual(len(res['content']), 2)
      img_block = res['content'][1]
      self.assertEqual(img_block['type'], 'image')
      self.assertIn(img_block['mimeType'], ('image/png', 'image/webp'))
      expected_variant = (variant or 'view') if (variant != 'orig' and img_block['mimeType'] == 'image/webp') else 'orig'
      self.assertEqual(sc['variant'], expected_variant)
      decoded = base64.b64decode(img_block['data'], validate=True)
      self.assertEqual(len(decoded), sc['delivered_bytes'])
      if variant == 'orig':
        self.assertEqual(img_block['mimeType'], 'image/png')
        self.assertTrue(decoded.startswith(b'\x89PNG\r\n\x1a\n'))

    for att, expected_pos, expected_mime, expected_bytes in (
      (gif_att, 1, 'image/gif', GIF_1X1),
      (jpg_att, 2, 'image/jpeg', JPEG_1X1),
      (webp_att, 3, 'image/webp', WEBP_1X1),
    ):
      res_r = self._ok('widget_media', {
        'message_id': mid_a, 'op': 'get', 'attachment_id': att['id'], 'variant': 'orig',
      }, token=self.mem_tok)
      self.assertEqual(res_r['structuredContent']['position'], expected_pos)
      self.assertEqual(res_r['content'][1]['mimeType'], expected_mime)
      self.assertEqual(base64.b64decode(res_r['content'][1]['data']), expected_bytes)

    # Strict widget_attachments binding: reject same-conv msg att, other-widget att, pending att, unknown att.
    for bad_aid in (msg_att['id'], other_att['id'], pending_att['id'], 999999):
      kind, status, code, _ = self._err(
        'widget_media', {'message_id': mid_a, 'op': 'get', 'attachment_id': bad_aid}, token=self.mem_tok,
      )
      self.assertEqual((kind, status, code), ('tool', 404, 'no_widget_media'), bad_aid)

    # Confirm other_att IS readable on its own widget mid_b.
    self.assertTrue(self._ok(
      'widget_media', {'message_id': mid_b, 'op': 'get', 'attachment_id': other_att['id']}, token=self.mem_tok,
    )['structuredContent']['inline'])

    # op="get" requires attachment_id and rejects bad op / bad variant.
    self.assertEqual(self._err('widget_media', {'message_id': mid_a, 'op': 'get'}, token=self.mem_tok)[:2], ('rpc', -32602))
    self.assertEqual(self._err('widget_media', {'message_id': mid_a, 'op': 'delete'}, token=self.mem_tok)[:2], ('rpc', -32602))
    self.assertEqual(
      self._err('widget_media', {'message_id': mid_a, 'op': 'get', 'attachment_id': png_att['id'], 'variant': 'raw'},
                token=self.mem_tok)[:2],
      ('rpc', -32602),
    )

  def test_widget_media_inline_size_cap_downshift_and_oversized_fallback(self):
    owner_p = self.app.owner_principal()
    big_png = _make_large_incompressible_png(220, 220)
    self.assertGreater(len(big_png), 40000)
    att = self.app.upload_attachment(owner_p, big_png, filename='large.png',
                                     conversation_id=self.cid, declared_type='image/png')
    mid = self._post_widget(self.cid, '<img data-i="0">', title='Big Media', media_ids=[att['id']])

    # 1. Tiny inline cap (smaller than even a WebP thumbnail): returns clean metadata-only (inline=False, 0 image blocks).
    orig_cap = self.settings.mcp_inline_attachment_bytes
    try:
      self.settings.mcp_inline_attachment_bytes = 64
      for variant in ('orig', 'view', 'thumb'):
        res = self._ok('widget_media', {
          'message_id': mid, 'op': 'get', 'attachment_id': att['id'], 'variant': variant,
        }, token=self.mem_tok)
        sc = res['structuredContent']
        self.assertFalse(sc['inline'], variant)
        self.assertIsNone(sc['variant'], variant)
        self.assertEqual(sc['delivered_bytes'], 0)
        self.assertEqual(len(res['content']), 1, 'must not attach an image block when over inline cap')
        self.assertIn('inline limit', sc.get('note', ''))

      # 2. Cap smaller than orig_png but big enough for view/thumb -> orig downshifts cleanly with preview=True.
      _r, thumb_bytes, is_webp = self.app.read_widget_media(
        self.app._principal(self.app.db.conn, self.mem_seat['id']), mid, att['id'], variant='thumb',
      )
      if is_webp and len(thumb_bytes) < len(big_png):
        self.settings.mcp_inline_attachment_bytes = len(thumb_bytes) + 64
        res_down = self._ok('widget_media', {
          'message_id': mid, 'op': 'get', 'attachment_id': att['id'], 'variant': 'orig',
        }, token=self.mem_tok)
        sc = res_down['structuredContent']
        self.assertTrue(sc['inline'])
        self.assertTrue(sc.get('preview'))
        self.assertIn(sc['variant'], ('view', 'thumb'))
        self.assertLessEqual(sc['delivered_bytes'], self.settings.mcp_inline_attachment_bytes)
        self.assertEqual(len(res_down['content']), 2)
    finally:
      self.settings.mcp_inline_attachment_bytes = orig_cap

  def test_widget_media_variant_reports_orig_on_render_fallback(self):
    owner_p = self.app.owner_principal()
    # 1. Compact WebP where view rendition is not smaller than original (require_smaller=True falls back to orig bytes).
    webp_att = self.app.upload_attachment(owner_p, WEBP_1X1, filename='tiny.webp',
                                          conversation_id=self.cid, declared_type='image/webp')
    # 2. Fresh PNG whose view/thumb renderers return None (e.g. Pillow unavailable).
    png_bytes = _make_png(32, 24, noise=True)
    png_att = self.app.upload_attachment(owner_p, png_bytes, filename='fallback.png',
                                         conversation_id=self.cid, declared_type='image/png')
    mid = self._post_widget(self.cid, '<img data-i="0">', title='Fallback Media',
                            media_ids=[webp_att['id'], png_att['id']])

    with mock.patch('lyra_server.attachments._render_webp_viewer', return_value=b'RIFF' + b'0' * (len(WEBP_1X1) + 64)):
      for req_var in (None, 'view'):
        req = {'message_id': mid, 'op': 'get', 'attachment_id': webp_att['id']}
        if req_var is not None:
          req['variant'] = req_var
        res = self._ok('widget_media', req, token=self.mem_tok)
        sc = res['structuredContent']
        self.assertTrue(sc['inline'])
        self.assertEqual(sc['requested_variant'], 'view')
        self.assertEqual(sc['variant'], 'orig')
        self.assertEqual(sc['delivered_mime_type'], 'image/webp')
        self.assertEqual(base64.b64decode(res['content'][1]['data']), WEBP_1X1)

    with mock.patch('lyra_server.attachments._render_webp_viewer', return_value=None), \
         mock.patch('lyra_server.attachments._render_webp_thumbnail', return_value=None):
      for req_var in (None, 'view', 'thumb'):
        req = {'message_id': mid, 'op': 'get', 'attachment_id': png_att['id']}
        if req_var is not None:
          req['variant'] = req_var
        res = self._ok('widget_media', req, token=self.mem_tok)
        sc = res['structuredContent']
        self.assertTrue(sc['inline'])
        self.assertEqual(sc['requested_variant'], req_var or 'view')
        self.assertEqual(sc['variant'], 'orig')
        self.assertEqual(sc['delivered_mime_type'], 'image/png')
        self.assertEqual(res['content'][1]['mimeType'], 'image/png')
        self.assertEqual(base64.b64decode(res['content'][1]['data']), png_bytes)

  def test_widget_media_non_image_removed_and_missing_file_fail_closed(self):
    self._grant_read_all(True)
    owner_p = self.app.owner_principal()
    img = self.app.upload_attachment(owner_p, PNG_1X1, filename='gone.png',
                                     conversation_id=self.cid, declared_type='image/png')
    txt = self.app.upload_attachment(owner_p, b'hello plain text', filename='note.txt',
                                     conversation_id=self.cid, declared_type='text/plain')
    mid = self._post_widget(self.cid, '<p>Edge media</p>', title='Edge Media', media_ids=[img['id']])

    # Force-bind a non-image attachment directly in DB (defense-in-depth check).
    with self.app.db.tx() as c:
      c.execute(
        'INSERT INTO widget_attachments(widget_message_id, attachment_id, position, created_at, bound_by) '
        'VALUES (?, ?, 1, ?, ?)',
        (mid, txt['id'], self.app.now(), owner_p['id']),
      )
    kind, status, code, _ = self._err('widget_media', {
      'message_id': mid, 'op': 'get', 'attachment_id': txt['id'],
    })
    self.assertEqual((kind, status, code), ('tool', 415, 'unsupported_media_type'))
    self.assertEqual(self._audit_count('widget_media', self.cid), 0)

    # Warm thumbnail cache, then unlink original file -> must return 410 attachment_gone without audit.
    self._ok('widget_media', {'message_id': mid, 'op': 'get', 'attachment_id': img['id'], 'variant': 'thumb'})
    before_audit = self._audit_count('widget_media', self.cid)
    rel = self.app.db.one('SELECT storage_relpath FROM attachments WHERE id=?', (img['id'],))[0]
    (self.settings.attachments_path / rel).unlink()
    for variant in ('orig', 'view', 'thumb'):
      kind, status, code, _ = self._err('widget_media', {
        'message_id': mid, 'op': 'get', 'attachment_id': img['id'], 'variant': variant,
      })
      self.assertEqual((kind, status, code), ('tool', 410, 'attachment_gone'), variant)
    self.assertEqual(self._audit_count('widget_media', self.cid), before_audit)

    # Soft-removed attachment -> 410 attachment_removed without audit.
    with self.app.db.tx() as c:
      c.execute('UPDATE attachments SET removed_at=? WHERE id=?', (self.app.now(), img['id']))
    kind, status, code, _ = self._err('widget_media', {
      'message_id': mid, 'op': 'get', 'attachment_id': img['id'], 'variant': 'view',
    })
    self.assertEqual((kind, status, code), ('tool', 410, 'attachment_removed'))
    self.assertEqual(self._audit_count('widget_media', self.cid), before_audit)

  # --- Off-lock I/O & mid-I/O TOCTOU security revalidation ------------------

  def test_widget_media_get_runs_io_off_lock_and_blocks_mid_io_revocation(self):
    self._grant_read_all(True)
    owner_p = self.app.owner_principal()
    img = self.app.upload_attachment(owner_p, PNG_1X1, filename='race.png',
                                     conversation_id=self.cid, declared_type='image/png')
    mid = self._post_widget(self.cid, '<p>Race</p>', title='Race Widget', media_ids=[img['id']])

    real_read = self.app.read_widget_media
    lock_states = []

    def observe_off_lock(*a, **kw):
      lock_states.append(self.app.db.lock._is_owned())
      return real_read(*a, **kw)

    with mock.patch.object(self.app, 'read_widget_media', side_effect=observe_off_lock):
      self._ok('widget_media', {'message_id': mid, 'op': 'get', 'attachment_id': img['id']})
    self.assertEqual(lock_states, [False], 'disk/Pillow I/O must run outside app.db.lock')
    self.assertEqual(self._audit_count('widget_media', self.cid), 1)

    # 1. Revoke mcp_read_all mid-I/O -> 403 not_member, zero bytes leaked, zero new audit.
    def revoke_read_all(*a, **kw):
      res = real_read(*a, **kw)
      with self.app.db.tx() as c:
        c.execute('UPDATE principals SET mcp_read_all=0 WHERE id=?', (self.sen_seat['id'],))
      return res

    with mock.patch.object(self.app, 'read_widget_media', side_effect=revoke_read_all):
      kind, status, code, _ = self._err('widget_media', {
        'message_id': mid, 'op': 'get', 'attachment_id': img['id'],
      })
    self.assertEqual((kind, status, code), ('tool', 403, 'not_member'))
    self.assertEqual(self._audit_count('widget_media', self.cid), 1)

    # 2. Unbind image from widget_attachments mid-I/O -> 404 no_widget_media, zero new audit.
    self._grant_read_all(True)

    def unbind_mid_io(*a, **kw):
      res = real_read(*a, **kw)
      with self.app.db.tx() as c:
        c.execute('DELETE FROM widget_attachments WHERE widget_message_id=? AND attachment_id=?', (mid, img['id']))
      return res

    with mock.patch.object(self.app, 'read_widget_media', side_effect=unbind_mid_io):
      kind, status, code, _ = self._err('widget_media', {
        'message_id': mid, 'op': 'get', 'attachment_id': img['id'],
      })
    self.assertEqual((kind, status, code), ('tool', 404, 'no_widget_media'))
    self.assertEqual(self._audit_count('widget_media', self.cid), 1)

    # Re-bind for credential revocation test.
    with self.app.db.tx() as c:
      c.execute(
        'INSERT INTO widget_attachments(widget_message_id, attachment_id, position, created_at, bound_by) '
        'VALUES (?, ?, 0, ?, ?)',
        (mid, img['id'], self.app.now(), owner_p['id']),
      )

    # 3. Soft-remove attachment mid-I/O -> 410 attachment_removed, zero new audit.
    def soft_remove_mid_io(*a, **kw):
      res = real_read(*a, **kw)
      with self.app.db.tx() as c:
        c.execute('UPDATE attachments SET removed_at=? WHERE id=?', (self.app.now(), img['id']))
      return res

    with mock.patch.object(self.app, 'read_widget_media', side_effect=soft_remove_mid_io):
      kind, status, code, _ = self._err('widget_media', {
        'message_id': mid, 'op': 'get', 'attachment_id': img['id'],
      })
    self.assertEqual((kind, status, code), ('tool', 410, 'attachment_removed'))
    self.assertEqual(self._audit_count('widget_media', self.cid), 1)
    with self.app.db.tx() as c:
      c.execute('UPDATE attachments SET removed_at=NULL WHERE id=?', (img['id'],))

    # 4. Member removed from conversation mid-I/O -> 403 not_member, zero bytes leaked.
    def remove_member_mid_io(*a, **kw):
      res = real_read(*a, **kw)
      with self.app.db.tx() as c:
        c.execute('DELETE FROM conversation_members WHERE conversation_id=? AND principal_id=?',
                  (self.cid, self.mem_seat['id']))
      return res

    with mock.patch.object(self.app, 'read_widget_media', side_effect=remove_member_mid_io):
      kind, status, code, _ = self._err('widget_media', {
        'message_id': mid, 'op': 'get', 'attachment_id': img['id'],
      }, token=self.mem_tok)
    self.assertEqual((kind, status, code), ('tool', 403, 'not_member'))

    # 5. Revoke OAuth credential mid-I/O -> 401 bad_token, zero new audit.
    def revoke_cred(*a, **kw):
      res = real_read(*a, **kw)
      with self.app.db.tx() as c:
        c.execute("UPDATE credentials SET status='revoked' WHERE principal_id=?", (self.sen_seat['id'],))
      return res

    with mock.patch.object(self.app, 'read_widget_media', side_effect=revoke_cred):
      kind, status, code, _ = self._err('widget_media', {
        'message_id': mid, 'op': 'get', 'attachment_id': img['id'],
      })
    self.assertEqual((kind, status, code), ('tool', 401, 'bad_token'))
    self.assertEqual(self._audit_count('widget_media', self.cid), 1)

  def test_widget_media_get_refuses_when_the_grant_or_the_file_changed_mid_io(self):
    self._grant_read_all(True)
    img = self.app.upload_attachment(self.app.owner_principal(), PNG_1X1, filename='swap.png',
                                     conversation_id=self.cid, declared_type='image/png')
    mid = self._post_widget(self.cid, '<p>Swap</p>', title='Swap Widget', media_ids=[img['id']])
    args = {'message_id': mid, 'op': 'get', 'attachment_id': img['id']}
    real_read = self.app.read_widget_media

    def get_while(change):
      def read_then_change(*a, **kw):
        res = real_read(*a, **kw)
        with self.app.db.tx() as c:
          change(c)
        return res
      with mock.patch.object(self.app, 'read_widget_media', side_effect=read_then_change):
        return self._err('widget_media', args)[:3]

    # A read that began under read-all stays refused after the opt-in is withdrawn, even if the seat joined meanwhile.
    def withdraw_and_join(c):
      c.execute('UPDATE principals SET mcp_read_all=0 WHERE id=?', (self.sen_seat['id'],))
      c.execute('INSERT INTO conversation_members(conversation_id, principal_id) VALUES (?, ?)',
                (self.cid, self.sen_seat['id']))
    self.assertEqual(get_while(withdraw_and_join), ('tool', 403, 'not_member'))
    with self.app.db.tx() as c:
      c.execute('DELETE FROM conversation_members WHERE conversation_id=? AND principal_id=?',
                (self.cid, self.sen_seat['id']))
    self._grant_read_all(True)

    # The bytes in hand must belong to the row the final check sees.
    for column, value in (('sha256', '0' * 64), ('mime_type', 'image/gif'), ('storage_relpath', 'ff/other')):
      old = self.app.db.one(f'SELECT {column} FROM attachments WHERE id=?', (img['id'],))[0]
      with self.subTest(column=column):
        self.assertEqual(
          get_while(lambda c: c.execute(f'UPDATE attachments SET {column}=? WHERE id=?', (value, img['id']))),
          ('tool', 403, 'attachment_forbidden'),
        )
      with self.app.db.tx() as c:
        c.execute(f'UPDATE attachments SET {column}=? WHERE id=?', (old, img['id']))
    self.assertEqual(self._audit_count('widget_media', self.cid), 0)

  def test_widget_media_refuses_unknown_arguments(self):
    mid = self._post_widget(self.cid, '<p>Args</p>', title='Args Widget')
    for args in ({'message_id': mid, 'include_all': True}, {'message_id': mid, 'op': 'get', 'attachment_id': 1, 'path': 'x'}):
      self.assertEqual(self._err('widget_media', args, token=self.mem_tok)[:2], ('rpc', -32602), args)

  # --- ACL: Senator read-all, audit, revoke/demote, human_dm, Guest ---------

  def test_senator_read_all_allow_audit_revoke_demote_and_outsider_denied(self):
    owner_p = self.app.owner_principal()
    img = self.app.upload_attachment(owner_p, PNG_1X1, filename='priv.png',
                                     conversation_id=self.cid, declared_type='image/png')
    mid = self._post_widget(self.cid, '<p>Hidden Widget</p>', title='Hidden', media_ids=[img['id']])

    # Non-member ordinary agent is denied (403 not_member), including anti-oracle on bad attachment_id.
    for tool, args in (
      ('widget_source', {'message_id': mid}),
      ('widget_source', {'message_id': mid, 'sha256': 'not-hex'}),
      ('widget_media', {'message_id': mid, 'op': 'list'}),
      ('widget_media', {'message_id': mid, 'op': 'get', 'attachment_id': img['id']}),
      ('widget_media', {'message_id': mid, 'op': 'get', 'attachment_id': 999999}),
    ):
      kind, status, code, _ = self._err(tool, args, token=self.out_tok)
      self.assertEqual((kind, status, code), ('tool', 403, 'not_member'), (tool, args))

    # Remote MCP Senator with mcp_read_all=0 is denied (zero audit).
    for tool, args in (
      ('widget_source', {'message_id': mid}),
      ('widget_media', {'message_id': mid, 'op': 'list'}),
      ('widget_media', {'message_id': mid, 'op': 'get', 'attachment_id': img['id']}),
    ):
      kind, status, code, _ = self._err(tool, args)
      self.assertEqual((kind, status, code), ('tool', 403, 'not_member'), (tool, args))
    self.assertEqual(self._audit_count('widget_source', self.cid), 0)
    self.assertEqual(self._audit_count('widget_media', self.cid), 0)

    # Enable mcp_read_all=1 -> succeeds and audits unjoined conversation reads under exact tool names.
    self._grant_read_all(True)
    self.assertEqual(self._ok('widget_source', {'message_id': mid})['structuredContent']['html'], '<p>Hidden Widget</p>')
    # Even a 409 bundle_changed revealing current_sha256 is audited on unjoined chat.
    kind, status, code, _ = self._err('widget_source', {'message_id': mid, 'sha256': '0' * 64})
    self.assertEqual((kind, status, code), ('tool', 409, 'bundle_changed'))
    self.assertEqual(self._ok('widget_media', {'message_id': mid, 'op': 'list'})['structuredContent']['count'], 1)
    self.assertTrue(
      self._ok('widget_media', {'message_id': mid, 'op': 'get', 'attachment_id': img['id']})['structuredContent']['inline']
    )
    self.assertEqual(self._audit_count('widget_source', self.cid), 2)
    self.assertEqual(self._audit_count('widget_media', self.cid), 2)

    # Joined conversation reads do NOT write to mcp_read_all_audit even when mcp_read_all=1.
    j_img = self.app.upload_attachment(owner_p, PNG_1X1, filename='joined.png',
                                       conversation_id=self.joined_cid, declared_type='image/png')
    j_mid = self._post_widget(self.joined_cid, '<p>Joined</p>', title='Joined',
                              controller_id=self.sen_seat['id'], media_ids=[j_img['id']])
    self._ok('widget_source', {'message_id': j_mid})
    self._ok('widget_media', {'message_id': j_mid, 'op': 'list'})
    self._ok('widget_media', {'message_id': j_mid, 'op': 'get', 'attachment_id': j_img['id']})
    self.assertEqual(self._audit_count('widget_source', self.joined_cid), 0)
    self.assertEqual(self._audit_count('widget_media', self.joined_cid), 0)

    # Revoking mcp_read_all takes effect immediately.
    self._grant_read_all(False)
    for tool, args in (
      ('widget_source', {'message_id': mid}),
      ('widget_media', {'message_id': mid, 'op': 'list'}),
      ('widget_media', {'message_id': mid, 'op': 'get', 'attachment_id': img['id']}),
    ):
      kind, status, code, _ = self._err(tool, args)
      self.assertEqual((kind, status, code), ('tool', 403, 'not_member'), (tool, args))

    # Re-grant then demote from Senator -> takes effect immediately.
    self._grant_read_all(True)
    self.assertEqual(self._ok('widget_source', {'message_id': mid})['structuredContent']['title'], 'Hidden')
    st, _rh, _ = self._json_req(
      self.base, 'DELETE', f"/api/v1/senate/senators/{self.sen_seat['id']}",
      headers={'Origin': PUBLIC_URL}, jar=self.jar,
    )
    self.assertEqual(st, 200)
    self.assertEqual(self._err('widget_source', {'message_id': mid})[:3], ('tool', 403, 'not_member'))
    self.assertEqual(self._err('widget_media', {'message_id': mid, 'op': 'list'})[:3], ('tool', 403, 'not_member'))

    # Re-appoint, re-grant, then revoke seat -> immediately fails auth (HTTP 401).
    st, _rh, _ = self._json_req(
      self.base, 'POST', '/api/v1/senate/senators', {'principal_id': self.sen_seat['id']},
      headers={'Origin': PUBLIC_URL}, jar=self.jar,
    )
    self.assertEqual(st, 200)
    self._grant_read_all(True)
    self.assertEqual(self._owner('POST', f"/api/v1/admin/principals/{self.sen_seat['id']}/revoke")[0], 200)
    st_rev, _, _ = self._call_tool(self.base, self.sen_tok, 'widget_source', {'message_id': mid})
    self.assertEqual(st_rev, 401)
    st_revm, _, _ = self._call_tool(self.base, self.sen_tok, 'widget_media', {'message_id': mid, 'op': 'list'})
    self.assertEqual(st_revm, 401)

  def test_human_dm_widget_follows_task378_scope_and_denies_without_opt_in(self):
    owner_p = self.app.owner_principal()
    img = self.app.upload_attachment(owner_p, PNG_1X1, filename='hdm.png',
                                     conversation_id=self.hdm_cid, declared_type='image/png')
    hdm_mid = self._post_widget(self.hdm_cid, '<p>Human DM Widget</p>', title='HDM Widget',
                                mode='static', media_ids=[img['id']])

    # Non-Senator agent is unconditionally denied on human_dm.
    self.assertEqual(self._err('widget_source', {'message_id': hdm_mid}, token=self.out_tok)[:3], ('tool', 403, 'not_member'))
    self.assertEqual(
      self._err('widget_media', {'message_id': hdm_mid, 'op': 'get', 'attachment_id': img['id']}, token=self.out_tok)[:3],
      ('tool', 403, 'not_member'),
    )

    # Senator with mcp_read_all=0 is denied on human_dm (zero audit).
    self.assertEqual(self._err('widget_source', {'message_id': hdm_mid})[:3], ('tool', 403, 'not_member'))
    self.assertEqual(self._err('widget_media', {'message_id': hdm_mid, 'op': 'list'})[:3], ('tool', 403, 'not_member'))
    self.assertEqual(
      self._err('widget_media', {'message_id': hdm_mid, 'op': 'get', 'attachment_id': img['id']})[:3],
      ('tool', 403, 'not_member'),
    )
    self.assertEqual(self._audit_count('widget_source', self.hdm_cid), 0)
    self.assertEqual(self._audit_count('widget_media', self.hdm_cid), 0)

    # Senator with live mcp_read_all=1 matches Task #378 unified scope (read-only + audited) and fails closed on revoke.
    self._grant_read_all(True)
    self.assertEqual(
      self._ok('widget_source', {'message_id': hdm_mid})['structuredContent']['html'],
      '<p>Human DM Widget</p>',
    )
    self.assertTrue(
      self._ok('widget_media', {'message_id': hdm_mid, 'op': 'get', 'attachment_id': img['id']})['structuredContent']['inline']
    )
    self.assertEqual(self._audit_count('widget_source', self.hdm_cid), 1)
    self.assertEqual(self._audit_count('widget_media', self.hdm_cid), 1)
    self._grant_read_all(False)
    self.assertEqual(self._err('widget_source', {'message_id': hdm_mid})[:3], ('tool', 403, 'not_member'))
    self.assertEqual(
      self._err('widget_media', {'message_id': hdm_mid, 'op': 'get', 'attachment_id': img['id']})[:3],
      ('tool', 403, 'not_member'),
    )

  def test_guest_and_non_agent_unconditionally_rejected(self):
    owner_p = self.app.owner_principal()
    img = self.app.upload_attachment(owner_p, PNG_1X1, filename='g.png',
                                     conversation_id=self.cid, declared_type='image/png')
    mid = self._post_widget(self.cid, '<p>Shared with guest</p>', title='Guest Visible', media_ids=[img['id']])

    # 1. Guest over /mcp (valid Guest MCP token) cannot list or call widget_source / widget_media.
    st_t, _rh, tok_res = self._json_req(
      self.base, 'PATCH', '/api/v1/me/guest-token', {'enabled': True},
      headers={'Origin': PUBLIC_URL}, jar=self.guest_jar,
    )
    self.assertEqual(st_t, 200, tok_res)
    gtok = tok_res['token']
    st_l, _, d_l = self._rpc(self.base, gtok, {'jsonrpc': '2.0', 'id': 1, 'method': 'tools/list'})
    self.assertEqual(st_l, 200, d_l)
    gnames = {t['name'] for t in d_l['result']['tools']}
    self.assertNotIn('widget_source', gnames)
    self.assertNotIn('widget_media', gnames)
    for tool, args in (
      ('widget_source', {'message_id': mid}),
      ('widget_media', {'message_id': mid, 'op': 'list'}),
      ('widget_media', {'message_id': mid, 'op': 'get', 'attachment_id': img['id']}),
    ):
      st_c, _, d_c = self._call_tool(self.base, gtok, tool, args)
      self.assertEqual(st_c, 200, d_c)
      self.assertEqual(d_c['error']['code'], -32602, (tool, d_c))
      st_cookie, _, _ = self._rpc(self.base, None, {
        'jsonrpc': '2.0', 'id': 2, 'method': 'tools/call', 'params': {'name': tool, 'arguments': args},
      }, jar=self.guest_jar)
      self.assertIn(st_cookie, (401, 403))

    # 2. Direct handler defense-in-depth rejects Guest with 403 and Owner (non-agent) with 403.
    guest_p = self.app.db.one('SELECT * FROM principals WHERE id=?', (self.guest_pid,))
    with self.assertRaises(ApiError) as ctx_s:
      _h_widget_source(self.app, guest_p, {'message_id': mid})
    self.assertEqual((ctx_s.exception.status, ctx_s.exception.code), (403, 'widget_source_forbidden'))
    with self.assertRaises(ApiError) as ctx_m:
      _h_widget_media(self.app, guest_p, {'message_id': mid, 'op': 'list'})
    self.assertEqual((ctx_m.exception.status, ctx_m.exception.code), (403, 'widget_media_forbidden'))
    with self.assertRaises(ApiError) as ctx_os:
      _h_widget_source(self.app, owner_p, {'message_id': mid})
    self.assertEqual((ctx_os.exception.status, ctx_os.exception.code), (403, 'agent_required'))
    with self.assertRaises(ApiError) as ctx_om:
      _h_widget_media(self.app, owner_p, {'message_id': mid, 'op': 'list'})
    self.assertEqual((ctx_om.exception.status, ctx_om.exception.code), (403, 'agent_required'))

  def test_unknown_and_non_widget_message_ids_return_404(self):
    st, msg = self._owner('POST', f'/api/v1/conversations/{self.cid}/messages', {'body': 'plain message'})
    self.assertEqual(st, 200, msg)
    plain_mid = msg['message']['id']
    for bad_mid in (plain_mid, 9999999):
      self.assertEqual(self._err('widget_source', {'message_id': bad_mid}, token=self.mem_tok)[:3], ('tool', 404, 'no_widget'))
      self.assertEqual(
        self._err('widget_media', {'message_id': bad_mid, 'op': 'list'}, token=self.mem_tok)[:3],
        ('tool', 404, 'no_widget'),
      )
      self.assertEqual(
        self._err('widget_media', {'message_id': bad_mid, 'op': 'get', 'attachment_id': 1}, token=self.mem_tok)[:3],
        ('tool', 404, 'no_widget'),
      )


if __name__ == '__main__':
  unittest.main()
