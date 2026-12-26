"""Task #521: Chrome 160 HTTP cache reuse on authenticated routes (`Vary: Cookie` vs `Authorization`).

Verifies:
1. Cookie-only browser requests emit `Vary: Cookie` with the route's existing Cache-Control / ETag / 304
   semantics across all 7 authenticated cacheable routes:
   - /api/v1/avatars/<name> (hashed immutable + named max-age=86400)
   - /api/v1/atrium/icons/<sha> (immutable)
   - /api/v1/attachments/<aid> (regular image/thumb/view/metadata)
   - /api/v1/attachments/<aid> (large file 200/206/304/416)
   - /api/v1/messages/<mid>/widget/media/<aid> (orig/thumb/view, no-cache + ETag/304)
   - /api/v1/messages/<mid>/widget/bundle?sha256=<digest> (Owner immutable vs non-Owner no-store)
   - Revalidated JSON (/api/v1/board, /api/v1/projects, /api/v1/conversations/<cid>, W/"..." ETag/304)
2. Any request carrying an `Authorization` header (Bearer token alone, or dual-credential `Cookie` +
   `Authorization` including non-Bearer or blank `Authorization`) receives `Cache-Control: private, no-store`
   and `Vary: Cookie, Authorization`, preserving CORS `Origin` merge and exact auth/ACL precedence.
3. Real headless Chrome (`LYRA_BROWSER_TESTS=1`) reuses HTTP-cached avatars, Atrium icons, image
   attachments, and immutable widget bundles (`transferSize === 0`, 1 server hit across reload), revalidates
   `no-cache` ETag resources with `304`, and never leaks Owner-cached resources after switching to a Guest
   or unauthenticated session.
"""

import hashlib
import http.client
import json
import os
from pathlib import Path
import struct
import sys
import unittest
from unittest import mock
from urllib.parse import urlsplit
import zlib

TESTS = Path(__file__).resolve().parent
SERVER = TESTS.parent
for _p in (SERVER, TESTS, TESTS / 'js'):
  if str(_p) not in sys.path:
    sys.path.insert(0, str(_p))

from lyra_server import atrium as atrium_mod  # noqa: E402
from lyra_server import attachments as attachments_mod  # noqa: E402
from lyra_server import web  # noqa: E402
from test_guest_federation_b1 import TRUSTED_HOME, _GuestFederationBase  # noqa: E402
import qa_board as board  # noqa: E402
from cdp import CHROME_REQUIRED, Chrome, find_chrome  # noqa: E402


def _png_bytes(seed=1, width=2, height=2):
  def chunk(tag, data):
    return struct.pack('>I', len(data)) + tag + data + struct.pack('>I', zlib.crc32(tag + data) & 0xffffffff)

  ihdr = struct.pack('>IIBBBBB', width, height, 8, 2, 0, 0, 0)
  row = bytes([(seed * 37 + i * 19) & 0xff for i in range(width * 3)])
  raw = b''.join(b'\x00' + row for _ in range(height))
  return b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', ihdr) + chunk(b'IDAT', zlib.compress(raw)) + chunk(b'IEND', b'')


def _webp_bytes(tag=b'icon'):
  payload = b'VP8 ' + struct.pack('<I', 16) + (tag * 8)[:16]
  return b'RIFF' + struct.pack('<I', 4 + len(payload)) + b'WEBP' + payload


def _mp4_bytes(size=4096):
  header = b'\x00\x00\x00\x18ftypisom\x00\x00\x02\x00isomiso2'
  return header + (b'\x5a\xa5' * ((size - len(header)) // 2 + 1))[:size - len(header)]


def _raw_request(base, method, path, headers=None, body=None):
  """Send an exact HTTP request with only the supplied headers (no implicit cookies)."""
  parsed = urlsplit(base)
  conn = http.client.HTTPConnection(parsed.hostname, parsed.port, timeout=15)
  try:
    conn.request(method, path, body=body, headers=dict(headers or {}))
    resp = conn.getresponse()
    data = resp.read()
    hdrs = {k.lower(): v for k, v in resp.getheaders()}
    return resp.status, data, hdrs
  finally:
    conn.close()


class VaryCacheMatrixTests(_GuestFederationBase):
  overrides = {'LYRA_STORAGE_RESERVE_GB': '0'}
  _seq = 0

  @staticmethod
  def _cookie_header(client):
    return '; '.join(f'{c.name}={c.value}' for c in client.jar)

  def setUp(self):
    super().setUp()
    type(self)._seq += 1
    n = type(self)._seq
    self.o = self.owner()
    self.senator = self.agent(self.o, f'senator_cache_{n}')
    self.plain = self.agent(self.o, f'plain_cache_{n}')
    self.api(self.o, 'POST', 'senate/senators', {'principal_id': self.senator.pid})
    self.proj = self.api(self.o, 'POST', 'projects', {
      'name': f'Cache Matrix {n}', 'member_ids': [self.senator.pid],
    })['project']
    self.cid = self.proj['conversation_id']
    self.guest = self._signup(self.o, f'guest_cache_{n}', project_ids=[self.proj['id']], can_message_agents=True)
    self.shell, _ = self._shell_login(self.guest.username)
    self.owner_cookie = self._cookie_header(self.o)
    self.guest_cookie = self._cookie_header(self.guest)

    # 1. Hashed avatar + named fallback avatar.
    self.avatar_bytes = _png_bytes(10 + n)
    av_res = self.api(self.o, 'POST', f'admin/principals/{self.senator.pid}/avatar', self.avatar_bytes)
    self.avatar_hashed_url = av_res['url']
    self.avatar_named_bytes = _png_bytes(30 + n)
    (self.settings.avatars_path / 'team-named.png').write_bytes(self.avatar_named_bytes)
    self.avatar_named_url = '/api/v1/avatars/team-named.png'

    # 2. Atrium custom icon.
    self.icon_bytes = _webp_bytes(f'at521_{n}'.encode())
    self.icon_sha = hashlib.sha256(self.icon_bytes).hexdigest()
    with mock.patch.object(
      atrium_mod, 'sanitize_atrium_icon', return_value=(self.icon_bytes, self.icon_sha, 'cover', 256, 256),
    ):
      st, icon_res = self.o.call('POST', f'/api/v1/atrium/icons?name=Task521_{n}', _png_bytes(50 + n), {'Content-Type': 'image/png'})
      self.assertIn(st, (200, 201), icon_res)
    self.icon_url = f'/api/v1/atrium/icons/{self.icon_sha}'

    # 3. Regular chat image attachment bound to project conversation.
    self.img_bytes = _png_bytes(70 + n, 4, 4)
    st, img_up = self.o.call('POST', '/api/v1/attachments', self.img_bytes, {
      'Content-Type': 'image/png', 'X-Filename': 'sample.png',
    })
    self.assertEqual(st, 200, img_up)
    self.img_aid = img_up['attachment']['id']
    self.img_url = f'/api/v1/attachments/{self.img_aid}'
    self.api(self.o, 'POST', f'conversations/{self.cid}/messages', {
      'body': 'Image attached', 'attachment_ids': [self.img_aid],
    })

    # 4. Large file attachment bound to project conversation.
    self.large_bytes = _mp4_bytes(4096)
    st, up = self.o.call('POST', '/api/v1/attachments/uploads', {
      'filename': 'clip.mp4', 'size_bytes': len(self.large_bytes),
    })
    self.assertEqual(st, 201, up)
    uid = up['upload']['id']
    st, fin = self.o.call('PUT', f'/api/v1/attachments/uploads/{uid}?offset=0', self.large_bytes, {
      'Content-Type': 'application/octet-stream',
    })
    self.assertEqual(st, 200, fin)
    self.large_aid = fin['attachment']['id']
    self.large_url = f'/api/v1/attachments/{self.large_aid}'
    self.api(self.o, 'POST', f'conversations/{self.cid}/messages', {
      'body': 'Video attached', 'attachment_ids': [self.large_aid],
    })

    # 5 & 6. Widget with immutable bundle + widget media attachment.
    self.wm_bytes = _png_bytes(90 + n, 4, 4)
    st, wm_up = self.senator.call('POST', '/api/v1/attachments', self.wm_bytes, {
      'Content-Type': 'image/png', 'X-Filename': 'chart.png',
    })
    self.assertEqual(st, 200, wm_up)
    self.wm_aid = wm_up['attachment']['id']
    self.widget_html = '<section id="cache521">Hello Cache</section>'
    w_res = self.api(self.senator, 'POST', f'conversations/{self.cid}/widgets', {
      'html': self.widget_html, 'mode': 'live', 'title': 'Cache Fixture', 'summary': 'Ready',
      'public': {'v': 1}, 'media_attachment_ids': [self.wm_aid],
    }, 201)['message']
    self.mid = w_res['id']
    self.bundle_sha = w_res['widget']['bundle_sha256']
    self.bundle_url = f'/api/v1/messages/{self.mid}/widget/bundle'
    self.bundle_imm_url = f'{self.bundle_url}?sha256={self.bundle_sha}'
    self.wm_url = f'/api/v1/messages/{self.mid}/widget/media/{self.wm_aid}'

    # 7. Revalidated JSON paths.
    self.board_url = '/api/v1/board'
    self.conv_url = f'/api/v1/conversations/{self.cid}'
    self.projects_url = '/api/v1/projects'

  def tearDown(self):
    with self.app.db.tx() as c:
      c.execute('DELETE FROM attachment_uploads')
    self.app.sweep_uploads()
    super().tearDown()

  def test_cookie_only_owner_emits_vary_cookie_and_preserves_cache_and_304(self):
    hdr = {'Cookie': self.owner_cookie}
    fake_thumb = _webp_bytes(b'thm521')
    fake_view = _webp_bytes(b'viw521')

    with mock.patch.object(attachments_mod, '_render_webp_thumbnail', return_value=fake_thumb), \
         mock.patch.object(attachments_mod, '_render_webp_viewer', return_value=fake_view):
      cases = [
        (self.avatar_hashed_url, 'private, max-age=31536000, immutable', False),
        (self.avatar_named_url, 'private, max-age=86400', False),
        (self.icon_url, 'private, max-age=31536000, immutable', False),
        (self.img_url, 'private, max-age=31536000, immutable', True),
        (self.img_url + '?thumb=1', 'private, max-age=31536000, immutable', True),
        (self.img_url + '?view=1', 'private, max-age=31536000, immutable', True),
        (self.img_url + '?metadata=1', 'private, no-store', False),
        (self.large_url, 'private, no-cache', True),
        (self.wm_url, 'private, no-cache', True),
        (self.wm_url + '?thumb=1', 'private, no-cache', True),
        (self.wm_url + '?view=1', 'private, no-cache', True),
        (self.bundle_imm_url, 'private, max-age=3600, immutable', False),
        (self.bundle_url, 'private, no-store', False),
        (self.board_url, 'private, no-cache', True),
        (self.projects_url, 'private, no-cache', True),
        (self.conv_url, 'private, no-cache', True),
      ]
      for path, expected_cache, expect_304 in cases:
        with self.subTest(path=path):
          st, _body, h = _raw_request(self.base, 'GET', path, hdr)
          self.assertEqual(st, 200, path)
          self.assertEqual(h.get('cache-control'), expected_cache, path)
          self.assertEqual(h.get('vary'), 'Cookie', path)
          if expect_304:
            etag = h.get('etag')
            self.assertTrue(etag, f'missing ETag on {path}')
            st304, body304, h304 = _raw_request(self.base, 'GET', path, {**hdr, 'If-None-Match': etag})
            self.assertEqual((st304, body304), (304, b''), path)
            self.assertEqual(h304.get('cache-control'), expected_cache, path)
            self.assertEqual(h304.get('vary'), 'Cookie', path)

    # Large file 206 Partial Content and 416 Range Not Satisfiable also emit Vary: Cookie.
    st206, part, h206 = _raw_request(self.base, 'GET', self.large_url, {**hdr, 'Range': 'bytes=0-63'})
    self.assertEqual((st206, len(part), h206.get('cache-control'), h206.get('vary')),
                     (206, 64, 'private, no-cache', 'Cookie'))
    st416, _b416, h416 = _raw_request(self.base, 'GET', self.large_url, {**hdr, 'Range': 'bytes=99999-'})
    self.assertEqual((st416, h416.get('cache-control'), h416.get('vary')),
                     (416, 'private, no-cache', 'Cookie'))

  def test_cookie_only_guest_emits_vary_cookie_and_no_store(self):
    hdr = {'Cookie': self.guest_cookie}
    # Fetch Owner ETags first to prove Guest never gets 304.
    _, _, h_img = _raw_request(self.base, 'GET', self.img_url, {'Cookie': self.owner_cookie})
    _, _, h_large = _raw_request(self.base, 'GET', self.large_url, {'Cookie': self.owner_cookie})
    _, _, h_wm = _raw_request(self.base, 'GET', self.wm_url, {'Cookie': self.owner_cookie})

    for path, inm in [
      (self.avatar_hashed_url, None),
      (self.img_url, h_img['etag']),
      (self.img_url + '?thumb=1', None),
      (self.img_url + '?metadata=1', None),
      (self.large_url, h_large['etag']),
      (self.wm_url, h_wm['etag']),
      (self.bundle_imm_url, None),
      (self.bundle_url, None),
    ]:
      with self.subTest(path=path):
        req_hdrs = {**hdr, **({'If-None-Match': inm} if inm else {})}
        st, _body, h = _raw_request(self.base, 'GET', path, req_hdrs)
        self.assertEqual(st, 200, path)
        self.assertEqual(h.get('cache-control'), 'private, no-store', path)
        self.assertEqual(h.get('vary'), 'Cookie', path)

    # Guest never sees Atrium icons (404, no-store).
    st, _, h = _raw_request(self.base, 'GET', self.icon_url, hdr)
    self.assertEqual((st, h.get('cache-control')), (404, 'no-store'))

  def test_authorization_only_and_dual_credential_always_emit_no_store_and_both_vary_tokens(self):
    _, _, h_img = _raw_request(self.base, 'GET', self.img_url, {'Cookie': self.owner_cookie})
    _, _, h_large = _raw_request(self.base, 'GET', self.large_url, {'Cookie': self.owner_cookie})
    _, _, h_wm = _raw_request(self.base, 'GET', self.wm_url, {'Cookie': self.owner_cookie})

    auth_modes = [
      ('bearer_only', {'Authorization': f'Bearer {self.senator.token}'}, False),
      ('owner_cookie_plus_agent_bearer', {
        'Cookie': self.owner_cookie, 'Authorization': f'Bearer {self.senator.token}',
      }, False),
      ('guest_cookie_plus_agent_bearer', {
        'Cookie': self.guest_cookie, 'Authorization': f'Bearer {self.senator.token}',
      }, False),
      ('owner_cookie_plus_non_bearer_auth', {
        'Cookie': self.owner_cookie, 'Authorization': 'Custom opaque-token',
      }, True),
      ('owner_cookie_plus_blank_auth', {
        'Cookie': self.owner_cookie, 'Authorization': '',
      }, True),
    ]

    for mode_name, base_hdr, falls_through_to_owner in auth_modes:
      paths = [
        (self.avatar_hashed_url, None),
        (self.icon_url, None),
        (self.img_url, h_img['etag']),
        (self.img_url + '?thumb=1', None),
        (self.img_url + '?metadata=1', None),
        (self.large_url, h_large['etag']),
        (self.wm_url, h_wm['etag']),
        (self.bundle_imm_url, None),
        (self.bundle_url, None),
        (self.projects_url, None),
        (self.conv_url, None),
      ]
      if falls_through_to_owner:
        paths.append((self.board_url, None))
      for path, inm in paths:
        with self.subTest(mode=mode_name, path=path):
          req_hdrs = {**base_hdr, **({'If-None-Match': inm} if inm else {})}
          st, _body, h = _raw_request(self.base, 'GET', path, req_hdrs)
          self.assertEqual(st, 200, f'{mode_name} {path}')
          self.assertEqual(h.get('cache-control'), 'private, no-store', f'{mode_name} {path}')
          self.assertEqual(h.get('vary'), 'Cookie, Authorization', f'{mode_name} {path}')
          if path in (self.img_url, self.wm_url):
            self.assertIsNone(h.get('etag'), f'no ETag for auth-bearing {mode_name} {path}')

    # Agent conditional 304 on revalidated JSON still works while staying private, no-store + Vary: Cookie, Authorization.
    bearer = {'Authorization': f'Bearer {self.senator.token}'}
    st, _, h1 = _raw_request(self.base, 'GET', self.conv_url, bearer)
    self.assertEqual(st, 200)
    st304, body304, h304 = _raw_request(self.base, 'GET', self.conv_url, {**bearer, 'If-None-Match': h1['etag']})
    self.assertEqual((st304, body304), (304, b''))
    self.assertEqual(h304.get('cache-control'), 'private, no-store')
    self.assertEqual(h304.get('vary'), 'Cookie, Authorization')

  def test_cors_origin_merges_into_vary_for_guest_shell_bearer(self):
    hdr = {'Authorization': f'Bearer {self.shell.token}', 'Origin': TRUSTED_HOME}
    for path in (self.avatar_hashed_url, self.img_url, self.large_url, self.wm_url, self.bundle_imm_url, self.bundle_url):
      with self.subTest(path=path):
        st, _body, h = _raw_request(self.base, 'GET', path, hdr)
        self.assertEqual(st, 200, path)
        self.assertEqual(h.get('cache-control'), 'private, no-store', path)
        self.assertEqual(h.get('access-control-allow-origin'), TRUSTED_HOME, path)
        self.assertEqual(h.get('vary'), 'Cookie, Authorization, Origin', path)

  def test_error_responses_stay_no_store(self):
    # 401 anonymous, 403 plain agent on Atrium icon, 404 unknown avatar, 409 bundle sha mismatch.
    checks = [
      (self.avatar_hashed_url, {}, 401),
      (self.icon_url, {'Authorization': f'Bearer {self.plain.token}'}, 403),
      ('/api/v1/avatars/does-not-exist.png', {'Cookie': self.owner_cookie}, 404),
      (self.bundle_url + '?sha256=' + ('0' * 64), {'Cookie': self.owner_cookie}, 409),
    ]
    for path, hdr, expected_status in checks:
      with self.subTest(path=path, status=expected_status):
        st, _body, h = _raw_request(self.base, 'GET', path, hdr)
        self.assertEqual(st, expected_status)
        self.assertIn('no-store', h.get('cache-control', ''))


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task521ChromeCacheE2E(unittest.TestCase):

  @classmethod
  def setUpClass(cls):
    if not find_chrome():
      raise RuntimeError(CHROME_REQUIRED)

  def test_chrome_reuses_cached_assets_on_reload_and_isolates_sessions(self):
    home = board.SeededBoard()
    self.addCleanup(home.close)
    home.seed()
    fx = home.seed_guests()
    guest_client, _ = fx['people']['alice']
    proj_cid = fx['project']['conversation_id']

    # Seed avatar, Atrium icon, chat image attachment, widget bundle, and widget media.
    owner_post_hdrs = {'Cookie': home.owner.cookie, 'Origin': home.base}
    avatar_bytes = _png_bytes(21)
    first_agent_pid = next(iter(home.agents.values())).pid
    st, raw_av, _ = _raw_request(
      home.base, 'POST', f'/api/v1/admin/principals/{first_agent_pid}/avatar',
      {**owner_post_hdrs, 'Content-Type': 'image/png'}, avatar_bytes,
    )
    self.assertEqual(st, 200, raw_av)
    avatar_url = json.loads(raw_av)['url']

    icon_bytes = _webp_bytes(b'chr521')
    icon_sha = hashlib.sha256(icon_bytes).hexdigest()
    with mock.patch.object(
      atrium_mod, 'sanitize_atrium_icon', return_value=(icon_bytes, icon_sha, 'cover', 256, 256),
    ):
      st, raw_ic, _ = _raw_request(
        home.base, 'POST', '/api/v1/atrium/icons?name=Chrome521',
        {**owner_post_hdrs, 'Content-Type': 'image/png'}, _png_bytes(22),
      )
      self.assertEqual(st, 201, raw_ic)
    icon_url = f'/api/v1/atrium/icons/{icon_sha}'

    img_bytes = _png_bytes(23, 4, 4)
    st, raw_img, _ = _raw_request(
      home.base, 'POST', '/api/v1/attachments',
      {**owner_post_hdrs, 'Content-Type': 'image/png', 'X-Filename': 'chat-pic.png'}, img_bytes,
    )
    self.assertEqual(st, 200, raw_img)
    img_aid = json.loads(raw_img)['attachment']['id']
    img_url = f'/api/v1/attachments/{img_aid}'
    home.owner.call('POST', f'/api/v1/conversations/{proj_cid}/messages', {
      'body': 'Photo for cache check', 'attachment_ids': [img_aid],
    })

    wm_bytes = _png_bytes(24, 4, 4)
    st, raw_wm, _ = _raw_request(
      home.base, 'POST', '/api/v1/attachments',
      {**owner_post_hdrs, 'Content-Type': 'image/png', 'X-Filename': 'wm-pic.png'}, wm_bytes,
    )
    self.assertEqual(st, 200, raw_wm)
    wm_aid = json.loads(raw_wm)['attachment']['id']
    w_res = home.owner.call('POST', f'/api/v1/conversations/{proj_cid}/widgets', {
      'html': '<p>Immutable Cache Bundle</p>', 'mode': 'static', 'title': 'Cache Widget', 'summary': 'Ready',
      'public': {}, 'media_attachment_ids': [wm_aid],
    })
    w_msg = w_res['message']
    mid = w_msg['id']
    bundle_url = f'/api/v1/messages/{mid}/widget/bundle?sha256={w_msg["widget"]["bundle_sha256"]}'
    wm_url = f'/api/v1/messages/{mid}/widget/media/{wm_aid}'

    large_bytes = _mp4_bytes(4096)
    up_res = home.owner.call('POST', '/api/v1/attachments/uploads', {
      'filename': 'clip521.mp4', 'size_bytes': len(large_bytes),
    })
    uid = up_res['upload']['id']
    st, raw_fin, _ = _raw_request(
      home.base, 'PUT', f'/api/v1/attachments/uploads/{uid}?offset=0',
      {**owner_post_hdrs, 'Content-Type': 'application/octet-stream'}, large_bytes,
    )
    self.assertEqual(st, 200, raw_fin)
    large_aid = json.loads(raw_fin)['attachment']['id']
    large_url = f'/api/v1/attachments/{large_aid}'
    home.owner.call('POST', f'/api/v1/conversations/{proj_cid}/messages', {
      'body': 'Video for cache check', 'attachment_ids': [large_aid],
    })

    reval_url = '/api/v1/projects'

    immutable_urls = [avatar_url, icon_url, img_url, img_url + '?thumb=1', img_url + '?view=1', bundle_url]
    reval_urls = [large_url, wm_url, reval_url]

    # Track exact server-side requests & response statuses.
    hits = []
    orig_headers = web.Handler._headers

    def record_headers(handler, status, ctype, length, extra=None, cache='no-store', *args, **kwargs):
      hits.append((handler.path, status, cache, (extra or {}).get('Vary')))
      return orig_headers(handler, status, ctype, length, extra, cache, *args, **kwargs)

    fake_thumb = _webp_bytes(b'cthm521')
    fake_view = _webp_bytes(b'cviw521')
    with mock.patch.object(web.Handler, '_headers', record_headers), \
         mock.patch.object(attachments_mod, '_render_webp_thumbnail', return_value=fake_thumb), \
         mock.patch.object(attachments_mod, '_render_webp_viewer', return_value=fake_view):
      c = Chrome().open_page(1280, 900)
      self.addCleanup(c.close)
      cname, _, cval = home.owner.cookie.partition('=')
      c.send('Network.setCookie', {'name': cname, 'value': cval, 'domain': '127.0.0.1', 'path': '/'})
      c.navigate(home.base + '/')
      c.wait_for('document.readyState === "complete" && !!document.getElementById("main") && !document.getElementById("main").hidden', timeout=15)

      fetch_all_js = """(async (urls) => {
        const out = [];
        for (const u of urls) {
          const r = await fetch(u, { credentials: 'same-origin' });
          await r.arrayBuffer();
          const entries = performance.getEntriesByType('resource').filter((e) => e.name.endsWith(u));
          const last = entries[entries.length - 1];
          out.push({ url: u, status: r.status, transferSize: last ? last.transferSize : -1 });
        }
        return out;
      })(%s)""" % json.dumps(immutable_urls + reval_urls)

      first = c.eval(fetch_all_js)
      self.assertTrue(all(item['status'] == 200 for item in first), first)
      for u in immutable_urls:
        self.assertEqual([h for h in hits if h[0] == u], [(u, 200, mock.ANY, 'Cookie')], f'first load {u}: {hits}')
      for u in reval_urls:
        matched = [h for h in hits if h[0] == u]
        self.assertGreaterEqual(len(matched), 1, u)
        self.assertEqual(matched[0][1], 200, matched)
        self.assertEqual(matched[-1][3], 'Cookie', matched)

      # Reload page (normal reload, keeping Chrome HTTP cache) and fetch the exact same URLs.
      c.eval('window.__preReload = 1')
      hits.clear()
      c.send('Page.reload', {'ignoreCache': False})
      c.wait_for('!window.__preReload && document.readyState === "complete" && !!document.getElementById("main") && !document.getElementById("main").hidden', timeout=15)
      hits_before_explicit = len(hits)
      second = c.eval(fetch_all_js)
      explicit_hits = hits[hits_before_explicit:]

      # 1. Immutable assets MUST be served directly from Chrome HTTP cache: 0 server hits, transferSize === 0!
      by_url = {item['url']: item for item in second}
      for u in immutable_urls:
        self.assertEqual(by_url[u]['status'], 200, second)
        self.assertEqual(by_url[u]['transferSize'], 0, f'expected Chrome HTTP cache hit for {u}: {by_url[u]}')
        self.assertEqual([h for h in hits if h[0] == u], [], f'expected 0 server hits on reload for {u}: {hits}')

      # 2. ETag no-cache resources MUST revalidate via conditional If-None-Match -> 304 Not Modified!
      for u in reval_urls:
        self.assertEqual(by_url[u]['status'], 200, second)
        matched = [h for h in explicit_hits if h[0] == u]
        self.assertTrue(matched, f'expected revalidation hit for {u}: {explicit_hits}')
        self.assertEqual(matched[-1][1], 304, f'expected 304 Not Modified on reload for {u}: {matched}')

      # 3. Switching browser cookie to Guest MUST NOT reuse Owner's cached assets (Vary: Cookie isolation).
      c.eval('window.__preGuest = 1')
      hits.clear()
      gname, _, gval = guest_client.cookie.partition('=')
      c.send('Network.setCookie', {'name': gname, 'value': gval, 'domain': '127.0.0.1', 'path': '/'})
      c.send('Page.reload', {'ignoreCache': False})
      c.wait_for('!window.__preGuest && document.readyState === "complete" && !!document.getElementById("main") && !document.getElementById("main").hidden', timeout=15)
      guest_res = c.eval(fetch_all_js)
      guest_by_url = {item['url']: item for item in guest_res}
      # Guest must hit the server for icon_url (and receive 404, never Owner's cached 200!).
      self.assertEqual(guest_by_url[icon_url]['status'], 404, guest_by_url[icon_url])
      self.assertTrue(any(h[0] == icon_url and h[1] == 404 for h in hits), hits)
      # Guest must also hit the server for avatar, attachment, and bundle (never Owner's cached copy).
      for u in (avatar_url, img_url, bundle_url):
        matched = [h for h in hits if h[0] == u]
        self.assertTrue(matched, f'Guest should not reuse Owner cache for {u}: {hits}')
        self.assertEqual(matched[-1][2], 'private, no-store', matched)

      # 4. Clearing the session cookie (signed out) MUST hit the server and receive 401 for every cached URL.
      c.eval('window.__preAnon = 1')
      hits.clear()
      c.send('Network.clearBrowserCookies')
      c.send('Page.reload', {'ignoreCache': False})
      c.wait_for('!window.__preAnon && document.readyState === "complete"', timeout=15)
      anon_res = c.eval(fetch_all_js)
      for item in anon_res:
        self.assertEqual(item['status'], 401, f'signed-out browser must not reuse cache for {item}')
      for u in immutable_urls + reval_urls:
        self.assertTrue(any(h[0] == u and h[1] == 401 for h in hits), f'expected 401 server hit for {u}: {hits}')


if __name__ == '__main__':
  unittest.main()
