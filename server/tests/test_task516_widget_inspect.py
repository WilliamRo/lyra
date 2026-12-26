"""Task #516: Read-only MCP & HTTP widget inspection (outline, SVG fast-path, raster render, sandboxed Chrome & static fallback)."""

import base64
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import struct
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
import zlib

TESTS = Path(__file__).resolve().parent
for path in (TESTS, TESTS.parent):
  if str(path) not in sys.path:
    sys.path.insert(0, str(path))

from lyra_server import config, guest_mcp, web, widget_inspect  # noqa: E402
from lyra_server.events import ApiError  # noqa: E402
from lyra_server.mcp_tools import MCP_TOOLS, _h_widget_inspect  # noqa: E402
from test_guest_federation_b1 import _GuestFederationBase  # noqa: E402
from test_task365_guest_matrix import _signup_grants  # noqa: E402

# Fast CI runs the server suite without this, so Chrome tests must ask for it, not only for an installed Chrome.
BROWSER_TESTS = os.environ.get('LYRA_BROWSER_TESTS') == '1'


def _make_png(width=24, height=24, rgb=(30, 120, 210)):
  """Create a valid stdlib-only RGB PNG byte string."""
  def chunk(ctype, data):
    return struct.pack('>I', len(data)) + ctype + data + struct.pack('>I', zlib.crc32(ctype + data) & 0xffffffff)
  raw = b''.join(b'\x00' + bytes(rgb) * width for _ in range(height))
  ihdr = struct.pack('>IIBBBBB', width, height, 8, 2, 0, 0, 0)
  return b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', ihdr) + chunk(b'IDAT', zlib.compress(raw)) + chunk(b'IEND', b'')


def _is_valid_image_bytes(raw, mime):
  if mime == 'image/png':
    return raw.startswith(b'\x89PNG\r\n\x1a\n') and len(raw) > 100
  if mime == 'image/webp':
    return raw.startswith(b'RIFF') and raw[8:12] == b'WEBP' and len(raw) > 50
  return False


class WidgetInspectUnitTests(unittest.TestCase):
  def test_svg_sanitizer_strips_scripts_events_urls_and_foreignobject_scripts(self):
    dirty = (
      '<!DOCTYPE svg [<!ENTITY xxe "evil">]>'
      '<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" '
      'viewBox="0 0 200 100" onload="alert(1)" style="color:red; background:url(http://evil.invalid/a.png)">'
      '<defs><linearGradient id="g1"><stop offset="0%" stop-color="#155ec4"/></linearGradient></defs>'
      '<script>window.pwned=1;</script>'
      '<rect x="10" y="10" width="80" height="40" fill="url(#g1)" onclick="steal()"/>'
      '<a href="javascript:alert(2)" xlink:href="vbscript:evil()"><text x="20" y="35">Label</text></a>'
      '<a href="#section-1"><text x="20" y="60">InternalLink</text></a>'
      '<image href="data:text/html,<script>x</script>" width="10" height="10"/>'
      '<foreignObject x="0" y="70" width="180" height="30">'
      '<div xmlns="http://www.w3.org/1999/xhtml"><script>bad()</script>'
      '<img src="https://evil.invalid/track.png" onerror="boom()"/><span>Safe Note</span></div>'
      '</foreignObject>'
      '</svg>'
    )
    clean = widget_inspect.sanitize_svg(dirty)
    low = clean.lower()
    self.assertIn('<svg', low)
    self.assertIn('viewbox="0 0 200 100"', low)
    self.assertIn('label', low)
    self.assertIn('internallink', low)
    self.assertIn('#section-1', low)
    self.assertIn('safe note', low)
    self.assertNotIn('<script', low)
    self.assertNotIn('onload', low)
    self.assertNotIn('onclick', low)
    self.assertNotIn('onerror', low)
    self.assertNotIn('javascript:', low)
    self.assertNotIn('vbscript:', low)
    self.assertNotIn('evil.invalid', low)
    self.assertNotIn('data:text/html', low)
    self.assertNotIn('doctype', low)

    # Malformed HTML5 SVG fragment still sanitizes cleanly via fallback parser.
    malformed = '<svg viewBox="0 0 50 50" onmouseover="x()"><script>bad()</script><g><br><text>OK</text></g></svg>'
    clean2 = widget_inspect.sanitize_svg(malformed)
    self.assertNotIn('<script', clean2.lower())
    self.assertNotIn('onmouseover', clean2.lower())
    self.assertIn('OK', clean2)

  def test_chrome_discovery_flags_env_and_config_validation(self):
    s = config.Settings(widget_inspect_chrome='none')
    self.assertIsNone(widget_inspect.discover_chrome(s))

    s_missing = config.Settings(widget_inspect_chrome='/nonexistent/chrome-bin-516')
    self.assertIsNone(widget_inspect.discover_chrome(s_missing))

    argv = widget_inspect._chrome_launch_argv('/usr/bin/google-chrome-stable', '/data/profile', 1280, 900)
    self.assertNotIn('--no-sandbox', argv)
    self.assertIn('--headless=new', argv)
    self.assertIn('--disable-dev-shm-usage', argv)
    self.assertIn('--proxy-server=http://127.0.0.1:1', argv)
    self.assertIn('--proxy-bypass-list=<-loopback>', argv)
    self.assertIn('--js-flags=--max-old-space-size=256', argv)
    self.assertIn('--user-data-dir=/data/profile', argv)

    with tempfile.TemporaryDirectory() as td:
      run_dir = Path(td) / 'run1'
      with patch.dict(os.environ, {'LYRA_SECRET_TOKEN': 'top-secret', 'PATH': os.environ.get('PATH', '/usr/bin')}):
        env = widget_inspect._sanitized_child_env(run_dir)
      self.assertNotIn('LYRA_SECRET_TOKEN', env)
      self.assertTrue(env['TMPDIR'].startswith(str(run_dir)))
      self.assertTrue(env['HOME'].startswith(str(run_dir)))
      self.assertTrue(env['XDG_CONFIG_HOME'].startswith(str(run_dir)))
      self.assertTrue(env['XDG_CACHE_HOME'].startswith(str(run_dir)))

    with tempfile.TemporaryDirectory() as td:
      bad_conc = config.Settings(data_dir=td, widget_inspect_max_concurrent=0)
      with self.assertRaises(config.ConfigError):
        config.validate(bad_conc)
      bad_to = config.Settings(data_dir=td, widget_inspect_timeout_sec=1)
      with self.assertRaises(config.ConfigError):
        config.validate(bad_to)
      bad_cache = config.Settings(data_dir=td, widget_inspect_cache_max_bytes=-1)
      with self.assertRaises(config.ConfigError):
        config.validate(bad_cache)

  def test_disk_lru_cache_eviction_and_isolation(self):
    with tempfile.TemporaryDirectory() as td:
      cache = widget_inspect._InspectCache(Path(td) / 'lru', max_bytes=4096, max_entries=2)
      cache.put('k1', {'meta': {'v': 1}, 'svg': None, 'image_b64': None, 'image_mime': None})
      time.sleep(0.02)
      cache.put('k2', {'meta': {'v': 2}, 'svg': None, 'image_b64': None, 'image_mime': None})
      time.sleep(0.02)
      # Touch k1 so k2 becomes least-recently-used.
      self.assertEqual(cache.get('k1')['meta']['v'], 1)
      time.sleep(0.02)
      cache.put('k3', {'meta': {'v': 3}, 'svg': None, 'image_b64': None, 'image_mime': None})
      self.assertIsNotNone(cache.get('k1'))
      self.assertIsNone(cache.get('k2'))
      self.assertIsNotNone(cache.get('k3'))

  def test_pillow_downscale_reports_effective_scale(self):
    png_big = _make_png(48, 48, (30, 120, 210)) + (b'\x00' * 4096)
    png_b64 = base64.b64encode(png_big).decode('ascii')

    class StubCdp:
      def __init__(self):
        self.calls = []

      def send(self, method, params=None):
        self.calls.append((method, params))
        return {'data': png_b64}

    clip = {'x': 0, 'y': 0, 'width': 800, 'height': 600}
    with patch.object(widget_inspect, '_try_pillow_compress', return_value=(b'RIFFxxxxWEBP', 'image/webp', 1.0)):
      raw, mime, scale = widget_inspect._capture_bounded_image(StubCdp(), clip, 256)
    self.assertEqual((raw, mime, scale), (b'RIFFxxxxWEBP', 'image/webp', 2.0))

    with patch.object(widget_inspect, '_try_pillow_compress', return_value=(b'RIFFxxxxWEBP', 'image/webp', 0.5)):
      raw, mime, scale = widget_inspect._capture_bounded_image(StubCdp(), clip, 256)
    self.assertEqual((raw, mime, scale), (b'RIFFxxxxWEBP', 'image/webp', 1.0))

    # Combined clip shrink factor (< 1.0) and Pillow downscale factor both multiply into reported scale.
    wide_clip = {'x': 0, 'y': 0, 'width': 3200, 'height': 4096}
    expected_shrink = (widget_inspect.MAX_CAPTURE_PIXELS / (3200.0 * 4096.0)) ** 0.5
    expected_scale = round(round(2.0 * expected_shrink, 3) * 0.75, 3)
    with patch.object(widget_inspect, '_try_pillow_compress', return_value=(b'RIFFxxxxWEBP', 'image/webp', 0.75)):
      _raw, _mime, scale = widget_inspect._capture_bounded_image(StubCdp(), wide_clip, 256)
    self.assertEqual(scale, expected_scale)


class _InspectServerBase(_GuestFederationBase):
  serial = 0

  def setUp(self):
    super().setUp()
    type(self).serial += 1
    self.tag = f'wi{self.serial}'
    self.o = self.owner()
    self.o.pid = self.app.db.one("SELECT id FROM principals WHERE kind='owner'")[0]
    self.ann, self.ben, self.con = (self.agent(self.o, f'{n}_{self.tag}') for n in ('ann', 'ben', 'con'))
    self.proj = self.api(self.o, 'POST', 'projects', {
      'name': 'Inspect ' + self.tag, 'member_ids': [self.ann.pid, self.ben.pid],
    })['project']
    self.cid = self.proj['conversation_id']
    # Reset inspect settings to clean defaults for each test.
    # Without the browser switch no test here may start Chrome, not even one that forgets to say so.
    self.app.settings.widget_inspect_chrome = '' if BROWSER_TESTS else 'none'
    self.app.settings.widget_inspect_timeout_sec = 15

  def publish_widget(self, who, html, *, cid=None, mode='static', title='Report', summary='Summary', **extra):
    payload = {'html': html, 'mode': mode, 'title': title, 'summary': summary, **extra}
    res = self.api(who, 'POST', f'conversations/{cid or self.cid}/widgets', payload, 201)
    return res['message']['id']

  def enable_mcp_read_all(self, agent):
    self.api(self.o, 'POST', 'senate/consul', {'principal_id': agent.pid}, 200)
    with self.app.db.tx() as c:
      c.execute("UPDATE presence SET connector='mcp' WHERE principal_id=?", (agent.pid,))
    self.api(self.o, 'PATCH', f'admin/principals/{agent.pid}', {'mcp_read_all': True}, 200)

  def mcp_inspect(self, agent, mid, **args):
    st, res = agent.call('POST', '/mcp', {
      'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call',
      'params': {'name': 'widget_inspect', 'arguments': dict(message_id=mid, **args)},
    })
    self.assertEqual(st, 200, res)
    if 'error' in res:
      return 'rpc', res['error'], []
    result = res['result']
    return result.get('isError', False), result.get('structuredContent', {}), result.get('content', [])


class WidgetInspectSecurityTests(_InspectServerBase):
  def test_guest_and_bot_blocked_and_absent_from_catalogs(self):
    self.assertIn('widget_inspect', {t['name'] for t in MCP_TOOLS})
    self.assertNotIn('widget_inspect', {t['name'] for t in guest_mcp.TOOLS})
    self.assertNotIn(web.h_widget_inspect, web.GUEST_API)
    self.assertNotIn(web.h_widget_inspect, web.GUEST_SHELL_API)
    self.assertNotIn(web.h_widget_inspect, web.WIDGET_BOT_API)

    mid = self.publish_widget(self.ann, '<html><body><h1>Hello</h1></body></html>', mode='live')
    guest = _signup_grants(
      self, self.o, f'g_{self.tag}',
      can_message_agents=True, can_create_live_widget=True,
      project_grants=[dict(project_id=self.proj['id'])],
    )
    # Guest blocked on HTTP GET and POST.
    self.api(guest, 'GET', f'messages/{mid}/widget/inspect', None, 403)
    self.api(guest, 'POST', f'messages/{mid}/widget/inspect', {'op': 'outline'}, 403)

    # Direct MCP handler also fails closed for any guest principal.
    guest_p = self.app.db.one('SELECT * FROM principals WHERE id=?', (guest.pid,))
    with self.assertRaises(ApiError) as ctx:
      _h_widget_inspect(self.app, guest_p, {'message_id': mid})
    self.assertEqual((ctx.exception.status, ctx.exception.code), (403, 'widget_inspect_forbidden'))

    # Widget bot token cannot call /widget/inspect.
    issued = self.api(self.ann, 'POST', f'messages/{mid}/widget/bot', {
      'label': 'HelperBot', 'scopes': ['read_state'], 'ttl_seconds': 600,
    }, 201)
    bot_tok = issued['token']
    st, body = self.ann.call(
      'GET', f'/api/v1/messages/{mid}/widget/inspect',
      headers={'Authorization': f'Bearer {bot_tok}'},
    )
    self.assertEqual(st, 403, body)

  def test_non_member_403_and_read_all_audit_recorded(self):
    self.app.settings.widget_inspect_chrome = 'none'
    mid = self.publish_widget(self.ann, '<html><body><h2>Panel</h2><p>Public facts</p></body></html>')

    # Non-member agent is refused on both MCP and HTTP.
    is_err, body, _ = self.mcp_inspect(self.con, mid)
    self.assertTrue(is_err)
    self.assertEqual(body['status'], 403)
    self.api(self.con, 'GET', f'messages/{mid}/widget/inspect', None, 403)
    self.api(self.con, 'POST', f'messages/{mid}/widget/inspect', {'op': 'outline'}, 403)

    # Appoint con as Remote MCP Consul + enable Owner mcp_read_all switch, and verify MCP + HTTP succeed & log audit.
    self.enable_mcp_read_all(self.con)
    is_err, data, _ = self.mcp_inspect(self.con, mid)
    self.assertFalse(is_err, data)
    self.assertEqual(data['message_id'], mid)
    self.assertIn('Public facts', data['text'])

    audit_mcp = self.app.db.one(
      'SELECT tool FROM mcp_read_all_audit WHERE principal_id=? AND conversation_id=? AND tool=?',
      (self.con.pid, self.cid, 'widget_inspect'),
    )
    self.assertIsNotNone(audit_mcp)

    http_res = self.api(self.con, 'GET', f'messages/{mid}/widget/inspect?op=outline', None, 200)
    self.assertEqual(http_res['message_id'], mid)
    audit_http = self.app.db.one(
      'SELECT tool FROM mcp_read_all_audit WHERE principal_id=? AND conversation_id=? AND tool=?',
      (self.con.pid, self.cid, 'rest:widget_inspect'),
    )
    self.assertIsNotNone(audit_http)

    # Disable mcp_read_all and dismiss Consul -> read_all immediately gone.
    self.api(self.o, 'PATCH', f'admin/principals/{self.con.pid}', {'mcp_read_all': False}, 200)
    self.api(self.o, 'DELETE', 'senate/consul', None, 200)
    is_err, body, _ = self.mcp_inspect(self.con, mid)
    self.assertTrue(is_err)
    self.assertEqual(body['status'], 403)

  def test_mid_render_revocation_cancellation_and_code_change_fail_closed_403(self):
    self.app.settings.widget_inspect_chrome = 'none'
    html_v1 = '<html><body><h1>Version 1</h1></body></html>'
    mid = self.publish_widget(self.ann, html_v1, mode='live')
    orig_exec = self.app._widget_inspect_execute

    # Case A: member removed from project between Phase 1 and Phase 3.
    def remove_ben_mid_render(principal, snapshot, params):
      res = orig_exec(principal, snapshot, params)
      with self.app.db.tx() as c:
        c.execute('DELETE FROM conversation_members WHERE conversation_id=? AND principal_id=?', (self.cid, self.ben.pid))
      return res

    with patch.object(self.app, '_widget_inspect_execute', side_effect=remove_ben_mid_render):
      is_err, body, _ = self.mcp_inspect(self.ben, mid)
    self.assertTrue(is_err)
    self.assertEqual(body['status'], 403)
    self.assertEqual(body['error'], 'not_member')

    # Case B: Consul mcp_read_all revoked between Phase 1 and Phase 3.
    self.enable_mcp_read_all(self.con)
    def revoke_consul_mid_render(principal, snapshot, params):
      res = orig_exec(principal, snapshot, params)
      with self.app.db.tx() as c:
        c.execute("UPDATE principals SET mcp_read_all=0, role='member' WHERE id=?", (self.con.pid,))
      return res

    with patch.object(self.app, '_widget_inspect_execute', side_effect=revoke_consul_mid_render):
      is_err, body, _ = self.mcp_inspect(self.con, mid)
    self.assertTrue(is_err)
    self.assertEqual(body['status'], 403)

    # Case C: widget bundle_sha256 changed between Phase 1 and Phase 3.
    def patch_code_mid_render(principal, snapshot, params):
      res = orig_exec(principal, snapshot, params)
      self.api(self.ann, 'PATCH', f'messages/{mid}/widget', {
        'expected_rev': 1, 'html': '<html><body><h1>Version 2</h1></body></html>',
      }, 200)
      return res

    with patch.object(self.app, '_widget_inspect_execute', side_effect=patch_code_mid_render):
      is_err, body, _ = self.mcp_inspect(self.ann, mid)
    self.assertTrue(is_err)
    self.assertEqual(body['status'], 403)
    self.assertEqual(body['error'], 'widget_inspect_forbidden')

    # Case D: widget message cancelled between Phase 1 and Phase 3.
    def cancel_mid_render(principal, snapshot, params):
      res = orig_exec(principal, snapshot, params)
      with self.app.db.tx() as c:
        c.execute("UPDATE messages SET state='cancelled' WHERE id=?", (mid,))
      return res

    with patch.object(self.app, '_widget_inspect_execute', side_effect=cancel_mid_render):
      is_err, body, _ = self.mcp_inspect(self.ann, mid)
    self.assertTrue(is_err)
    self.assertEqual(body['status'], 403)
    self.assertEqual(body['error'], 'widget_inspect_forbidden')


@unittest.skipUnless(BROWSER_TESTS, 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
@unittest.skipUnless(widget_inspect.discover_chrome(), 'Chrome is not installed')
class WidgetInspectChromeTests(_InspectServerBase):
  def test_cross_viewer_private_state_never_leaks_cached_or_uncached(self):
    html = """<!doctype html><html><body>
      <h1 id="hdr">Private State View</h1>
      <div id="out">pending</div>
      <figure><svg id="priv-svg" viewBox="0 0 240 60" width="240" height="60"></svg></figure>
      <script>
        LyraWidget.onInit((st) => {
          const secret = (st && st.private && st.private.secret) || 'NO-PRIVATE';
          const pub = (st && st.public && st.public.banner) || '';
          document.getElementById('out').textContent = pub + ' | ' + secret;
          const svg = document.getElementById('priv-svg');
          const t = document.createElementNS('http://www.w3.org/2000/svg', 'text');
          t.setAttribute('x', '10'); t.setAttribute('y', '35');
          t.textContent = secret;
          svg.appendChild(t);
        });
      </script>
    </body></html>"""
    mid = self.publish_widget(
      self.ann, html, mode='live',
      public={'banner': 'SHARED-PUB'},
      private_states={
        str(self.ann.pid): {'secret': 'ANN-PRIVATE-8811'},
        str(self.ben.pid): {'secret': 'BEN-PRIVATE-4477'},
      },
    )
    self.enable_mcp_read_all(self.con)

    # Calls with caller private state never persist to the disk cache and see ONLY their own secret.
    is_err, ann1, _ = self.mcp_inspect(self.ann, mid, op='outline')
    self.assertFalse(is_err, ann1)
    self.assertFalse(ann1['cached'])
    self.assertIn('ANN-PRIVATE-8811', ann1['text'])
    self.assertNotIn('BEN-PRIVATE-4477', ann1['text'])

    is_err, ann2, _ = self.mcp_inspect(self.ann, mid, op='outline')
    self.assertFalse(is_err, ann2)
    self.assertFalse(ann2['cached'])
    self.assertIn('ANN-PRIVATE-8811', ann2['text'])

    # ben sees ONLY ben's private state, never ann's render or disk cache.
    is_err, ben1, _ = self.mcp_inspect(self.ben, mid, op='outline')
    self.assertFalse(is_err, ben1)
    self.assertFalse(ben1['cached'])
    self.assertIn('BEN-PRIVATE-4477', ben1['text'])
    self.assertNotIn('ANN-PRIVATE-8811', ben1['text'])

    # SVG figure for ben also contains only ben's secret and is not cached on disk.
    is_err, ben_fig, blocks = self.mcp_inspect(self.ben, mid, op='figure', figure_id='priv-svg')
    self.assertFalse(is_err, ben_fig)
    self.assertFalse(ben_fig['cached'])
    self.assertEqual(ben_fig['format'], 'svg')
    self.assertIn('BEN-PRIVATE-4477', blocks[1]['text'])
    self.assertNotIn('ANN-PRIVATE-8811', blocks[1]['text'])

    # Confirm zero private secrets were written into the disk LRU cache.
    lru_dir = self.app.settings.widget_inspect_cache_path / 'lru'
    lru_files = list(lru_dir.glob('*.json')) if lru_dir.exists() else []
    for path in lru_files:
      raw = path.read_text(encoding='utf-8')
      self.assertNotIn('ANN-PRIVATE-8811', raw)
      self.assertNotIn('BEN-PRIVATE-4477', raw)

    # Spectator Consul via read_all has private=None, sees public state only, and DOES hit the disk cache.
    is_err, con1, _ = self.mcp_inspect(self.con, mid, op='outline')
    self.assertFalse(is_err, con1)
    self.assertFalse(con1['cached'])
    self.assertIn('SHARED-PUB', con1['text'])
    self.assertIn('NO-PRIVATE', con1['text'])
    self.assertNotIn('ANN-PRIVATE-8811', con1['text'])
    self.assertNotIn('BEN-PRIVATE-4477', con1['text'])

    is_err, con2, _ = self.mcp_inspect(self.con, mid, op='outline')
    self.assertFalse(is_err, con2)
    self.assertTrue(con2['cached'])
    self.assertIn('SHARED-PUB', con2['text'])
    self.assertIn('NO-PRIVATE', con2['text'])

  def test_zero_network_isolation_blocks_loopback_fetch_and_img(self):
    hits = []

    class ProbeHandler(BaseHTTPRequestHandler):
      def do_GET(self):
        hits.append(('GET', self.path))
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b'leaked')

      def do_POST(self):
        hits.append(('POST', self.path))
        self.send_response(200)
        self.end_headers()

      def log_message(self, fmt, *args):
        pass

    probe = HTTPServer(('127.0.0.1', 0), ProbeHandler)
    port = probe.server_address[1]
    t = threading.Thread(target=probe.serve_forever, daemon=True)
    t.start()
    try:
      html = f"""<!doctype html><html><body>
        <h1>Network Probe</h1>
        <img src="http://127.0.0.1:{port}/leak-img-tag" width="40" height="40">
        <iframe src="http://127.0.0.1:{port}/leak-iframe"></iframe>
        <div id="status">running</div>
        <script>
          const base = 'http://127.0.0.1:{port}';
          try {{ fetch(base + '/leak-fetch').catch(() => {{}}); }} catch (e) {{}}
          try {{ const x = new XMLHttpRequest(); x.open('GET', base + '/leak-xhr'); x.send(); }} catch (e) {{}}
          try {{ navigator.sendBeacon(base + '/leak-beacon', 'x'); }} catch (e) {{}}
          try {{ const i = new Image(); i.src = base + '/leak-js-img'; }} catch (e) {{}}
          document.getElementById('status').textContent = 'probe-finished';
        </script>
      </body></html>"""
      mid = self.publish_widget(self.ann, html)
      is_err, data, _ = self.mcp_inspect(self.ann, mid, op='outline')
      self.assertFalse(is_err, data)
      self.assertIn('probe-finished', data['text'])
      self.assertEqual(hits, [], f'Unexpected external/loopback hits escaped sandbox: {hits}')

      is_err, snap, blocks = self.mcp_inspect(self.ann, mid, op='snapshot')
      self.assertFalse(is_err, snap)
      self.assertEqual(blocks[1]['type'], 'image')
      self.assertEqual(hits, [], f'Unexpected hits during snapshot: {hits}')
    finally:
      probe.shutdown()
      probe.server_close()

  def test_multitab_js_svg_subcontrols_captions_legends_image_and_snapshot(self):
    html = """<!doctype html><html><head><title>Metrics Deck</title><style>
      :root { --chart-accent: #1d6fe2; --chart-grid: #cccccc; }
      body { padding: 16px; }
      .panel { display: none; }
      .panel.active { display: block; }
      .fig-card { border: 1px solid #ddd; padding: 12px; border-radius: 8px; margin: 12px 0; }
      .legend { display: flex; gap: 12px; font-size: 12px; }
    </style></head><body>
      <div role="tablist">
        <button role="tab" data-tab="overview" aria-selected="true" class="active">Overview</button>
        <button role="tab" data-tab="details" aria-selected="false">Details</button>
      </div>
      <section id="panel-overview" class="panel active">
        <p>Summary note<sup><button class="cite-ref">[1]</button></sup></p>
        <div class="controls">
          <button class="lw-pill" data-mode="series-a" aria-pressed="true">Series A</button>
          <button class="lw-pill" data-mode="series-b" aria-pressed="false">Series B</button>
        </div>
        <figure class="fig-card">
          <h2 class="fig-title">Throughput Trend</h2>
          <svg id="trend-svg" viewBox="0 0 360 140" width="360" height="140"></svg>
          <div class="legend"><span class="legend-item">Baseline</span><span class="legend-item">Candidate</span></div>
          <figcaption class="fig-caption">Measured across 5 balanced folds.</figcaption>
        </figure>
      </section>
      <section id="panel-details" class="panel">
        <div class="fig-card">
          <h2 class="fig-title">Breakdown Table</h2>
          <table id="detail-table" class="lw-table">
            <thead><tr><th>Split</th><th>Score</th></tr></thead>
            <tbody><tr><td>Fold 1</td><td>0.94</td></tr><tr><td>Fold 2</td><td>0.96</td></tr></tbody>
          </table>
          <p class="fig-caption">Per-fold aggregate table.</p>
        </div>
      </section>
      <script>
        let curSeries = 'Series A';
        function renderChart() {
          const svg = document.getElementById('trend-svg');
          svg.innerHTML =
            '<title>Throughput SVG</title>' +
            '<script>window.__xss=1;<\\/script>' +
            '<rect x="10" y="20" width="120" height="80" fill="var(--chart-accent)" onload="evil()"/>' +
            '<text x="20" y="65" fill="#fff">' + curSeries + ' Value</text>';
        }
        renderChart();
        document.querySelectorAll('[role="tab"]').forEach((btn) => {
          btn.addEventListener('click', () => {
            document.querySelectorAll('[role="tab"]').forEach((b) => {
              b.classList.remove('active');
              b.setAttribute('aria-selected', 'false');
            });
            btn.classList.add('active');
            btn.setAttribute('aria-selected', 'true');
            document.querySelectorAll('.panel').forEach((p) => p.classList.remove('active'));
            document.getElementById('panel-' + btn.dataset.tab).classList.add('active');
          });
        });
        document.querySelectorAll('[data-mode]').forEach((btn) => {
          btn.addEventListener('click', () => {
            curSeries = btn.textContent.trim();
            renderChart();
          });
        });
      </script>
    </body></html>"""
    mid = self.publish_widget(self.ann, html, title='Metrics Deck')

    # 1. Outline discovers both tabs, sub-controls (excluding .cite-ref), figures, captions, legends, css_vars.
    is_err, out, _ = self.mcp_inspect(self.ann, mid, op='outline')
    self.assertFalse(is_err, out)
    self.assertEqual(out['renderer'], 'chrome')
    self.assertEqual([t['tab_id'] for t in out['tabs']], ['overview', 'details'])
    self.assertIn('Series A', out['tabs'][0]['sub_controls'])
    self.assertIn('Series B', out['tabs'][0]['sub_controls'])
    self.assertNotIn('[1]', out['tabs'][0]['sub_controls'])
    self.assertEqual(len(out['figures']), 2)
    f0 = out['figures'][0]
    self.assertEqual((f0['figure_id'], f0['kind'], f0['dom_id']), ('overview:fig-1', 'svg', 'trend-svg'))
    self.assertIn('Throughput Trend', f0['headings'])
    self.assertIn('Measured across 5 balanced folds.', f0['captions'])
    self.assertIn('Baseline', f0['legends'])
    self.assertIn('Candidate', f0['legends'])
    self.assertEqual(out['css_vars'].get('--chart-accent'), '#1d6fe2')
    self.assertIn('Throughput Trend', out['text'])
    self.assertIn('Breakdown Table', out['text'])

    # 2. Figure SVG fast-path (default format='auto'): returns sanitized SVG (no script / onload).
    is_err, fig_svg, blocks = self.mcp_inspect(self.ann, mid, op='figure', figure_id='overview:fig-1')
    self.assertFalse(is_err, fig_svg)
    self.assertEqual(fig_svg['format'], 'svg')
    self.assertEqual(len(blocks), 2)
    svg_text = blocks[1]['text']
    self.assertIn('Series A Value', svg_text)
    self.assertNotIn('<script', svg_text.lower())
    self.assertNotIn('onload', svg_text.lower())
    self.assertEqual(fig_svg['css_vars'].get('--chart-accent'), '#1d6fe2')

    # 3. Sub-control toggle clicks Series B before serializing SVG.
    is_err, fig_b, blocks_b = self.mcp_inspect(
      self.ann, mid, op='figure', tab='overview', figure_index=1, sub_control='Series B', format='svg',
    )
    self.assertFalse(is_err, fig_b)
    self.assertEqual(fig_b['sub_control'], 'Series B')
    self.assertIn('Series B Value', blocks_b[1]['text'])

    # 4. Explicit format='image' on SVG captures valid PNG/WebP MCP image block.
    is_err, fig_img, blocks_img = self.mcp_inspect(
      self.ann, mid, op='figure', figure_id='overview:fig-1', format='image', include_card=True,
    )
    self.assertFalse(is_err, fig_img)
    self.assertEqual(fig_img['format'], 'image')
    self.assertEqual(blocks_img[1]['type'], 'image')
    raw_img = base64.b64decode(blocks_img[1]['data'])
    self.assertTrue(_is_valid_image_bytes(raw_img, blocks_img[1]['mimeType']))
    self.assertLessEqual(len(raw_img), self.app.settings.mcp_inline_attachment_bytes)

    # 5. Snapshot on Details tab in dark theme.
    is_err, snap, blocks_snap = self.mcp_inspect(
      self.ann, mid, op='snapshot', tab='details', theme='dark', full_page=True, width=1024,
    )
    self.assertFalse(is_err, snap)
    self.assertEqual((snap['active_tab'], snap['theme'], snap['format']), ('details', 'dark', 'image'))
    self.assertEqual(blocks_snap[1]['type'], 'image')
    raw_snap = base64.b64decode(blocks_snap[1]['data'])
    self.assertTrue(_is_valid_image_bytes(raw_snap, blocks_snap[1]['mimeType']))
    self.assertIn('Fold 2', snap['text'])

    # 6. HTTP POST & GET parity.
    http_svg = self.api(self.ann, 'POST', f'messages/{mid}/widget/inspect', {
      'op': 'figure', 'figure_id': 'overview:fig-1', 'format': 'svg',
    }, 200)
    self.assertIn('Series A Value', http_svg['svg'])
    http_snap = self.api(self.ann, 'GET', f'messages/{mid}/widget/inspect?op=snapshot&tab=details', None, 200)
    self.assertTrue(_is_valid_image_bytes(base64.b64decode(http_snap['image_base64']), http_snap['image_mime']))

  def test_canvas_figure_auto_returns_mcp_image_block(self):
    html = """<!doctype html><html><body>
      <figure class="fig-card">
        <h3>Signal Heatmap</h3>
        <canvas id="heat-canvas" width="320" height="180"></canvas>
        <figcaption>Rendered on 2D canvas.</figcaption>
      </figure>
      <script>
        const ctx = document.getElementById('heat-canvas').getContext('2d');
        ctx.fillStyle = '#155ec4'; ctx.fillRect(10, 10, 140, 120);
        ctx.fillStyle = '#ec4647'; ctx.fillRect(160, 20, 130, 110);
      </script>
    </body></html>"""
    mid = self.publish_widget(self.ann, html, title='Canvas Demo')

    is_err, meta, blocks = self.mcp_inspect(self.ann, mid, op='figure', figure_id='heat-canvas', format='auto')
    self.assertFalse(is_err, meta)
    self.assertEqual((meta['format'], meta['figure']['kind']), ('image', 'canvas'))
    self.assertEqual(blocks[1]['type'], 'image')
    raw = base64.b64decode(blocks[1]['data'])
    self.assertTrue(_is_valid_image_bytes(raw, blocks[1]['mimeType']))

    # Requesting format='svg' on a canvas figure fails with 422 figure_not_svg.
    is_err, err_body, _ = self.mcp_inspect(self.ann, mid, op='figure', figure_id='heat-canvas', format='svg')
    self.assertTrue(is_err)
    self.assertEqual((err_body['status'], err_body['error']), (422, 'figure_not_svg'))

  def test_authorized_media_renders_while_unauthorized_media_blocked(self):
    png_ok = _make_png(32, 32, (20, 150, 90))
    png_other = _make_png(32, 32, (220, 40, 40))

    # Upload authorized image in this project chat.
    st, up_ok = self.ann.call(
      'POST', f'/api/v1/attachments?conversation_id={self.cid}',
      body=png_ok, headers={'Content-Type': 'image/png', 'X-Filename': 'allowed.png'},
    )
    self.assertIn(st, (200, 201), up_ok)
    aid_ok = up_ok['attachment']['id']

    # Upload an unrelated image in a separate private project chat (NOT bound to the widget).
    other_proj = self.api(self.o, 'POST', 'projects', {
      'name': 'Other ' + self.tag, 'member_ids': [self.con.pid],
    })['project']
    st, up_other = self.con.call(
      'POST', f"/api/v1/attachments?conversation_id={other_proj['conversation_id']}",
      body=png_other, headers={'Content-Type': 'image/png', 'X-Filename': 'secret.png'},
    )
    self.assertIn(st, (200, 201), up_other)
    aid_other = up_other['attachment']['id']

    html = f"""<!doctype html><html><body>
      <img id="img-ok" width="32" height="32"/>
      <img id="img-bad" src="https://widget.invalid/media/{aid_other}" width="32" height="32"/>
      <div id="probe">loading</div>
      <script>
        (async () => {{
          const url = await LyraWidget.media.get({aid_ok});
          const okImg = document.getElementById('img-ok');
          const badImg = document.getElementById('img-bad');
          const waitImg = (el) => new Promise((res) => {{
            if (el.complete && el.src) return res();
            el.addEventListener('load', res, {{ once: true }});
            el.addEventListener('error', res, {{ once: true }});
            setTimeout(res, 1500);
          }});
          okImg.src = url;
          await Promise.all([waitImg(okImg), waitImg(badImg)]);
          document.getElementById('probe').textContent =
            'OK_W=' + okImg.naturalWidth + ' BAD_W=' + badImg.naturalWidth;
        }})();
      </script>
    </body></html>"""
    mid = self.publish_widget(self.ann, html, media_attachment_ids=[aid_ok])

    is_err, out, _ = self.mcp_inspect(self.ann, mid, op='outline')
    self.assertFalse(is_err, out)
    self.assertIn('OK_W=32', out['text'])
    self.assertIn('BAD_W=0', out['text'])

  def test_timeout_kills_process_group_cleans_profile_and_recovers(self):
    self.app.settings.widget_inspect_timeout_sec = 2
    loop_html = '<!doctype html><html><body><p>Spin</p><script>while (true) {}</script></body></html>'
    mid_loop = self.publish_widget(self.ann, loop_html, title='Loop')
    mid_ok = self.publish_widget(self.ann, '<!doctype html><html><body><h1>Healthy</h1></body></html>', title='Healthy')

    t0 = time.monotonic()
    is_err, err_body, _ = self.mcp_inspect(self.ann, mid_loop, op='outline')
    elapsed = time.monotonic() - t0
    self.assertTrue(is_err)
    self.assertEqual((err_body['status'], err_body['error']), (504, 'widget_inspect_timeout'))
    self.assertLess(elapsed, 10.0)

    # All ephemeral run directories inside widget_inspect_cache/runs must be cleaned up.
    runs_dir = self.app.settings.widget_inspect_cache_path / 'runs'
    if runs_dir.exists():
      self.assertEqual(list(runs_dir.iterdir()), [])

    # Server and semaphore remain healthy for subsequent renders.
    self.app.settings.widget_inspect_timeout_sec = 15
    is_err, ok_out, _ = self.mcp_inspect(self.ann, mid_ok, op='outline')
    self.assertFalse(is_err, ok_out)
    self.assertIn('Healthy', ok_out['text'])

  def test_concurrency_saturation_returns_503_busy(self):
    mid = self.publish_widget(self.ann, '<!doctype html><html><body><p>Busy Test</p></body></html>')
    # Saturate every semaphore slot deterministically.
    acquired = []
    while self.app._widget_inspect_sem.acquire(blocking=False):
      acquired.append(True)
    try:
      self.app.settings.widget_inspect_semaphore_wait_sec = 0.05
      is_err, err_body, _ = self.mcp_inspect(self.ann, mid, op='outline')
      self.assertTrue(is_err)
      self.assertEqual((err_body['status'], err_body['error']), (503, 'widget_inspect_busy'))
    finally:
      for _ in acquired:
        self.app._widget_inspect_sem.release()
      if hasattr(self.app.settings, 'widget_inspect_semaphore_wait_sec'):
        delattr(self.app.settings, 'widget_inspect_semaphore_wait_sec')


class WidgetInspectStaticFallbackTests(_InspectServerBase):
  def setUp(self):
    super().setUp()
    self.app.settings.widget_inspect_chrome = 'none'

  def test_static_outline_svg_and_fail_closed_for_raster_or_snapshot(self):
    html = """<!doctype html><html><head><title>Static Chart</title>
      <style>:root { --ink: #222222; }</style></head><body>
      <div role="tablist"><button role="tab" data-tab="t1" aria-selected="true">Summary</button></div>
      <figure>
        <h2>Static Vector</h2>
        <svg id="static-svg" viewBox="0 0 100 40" width="100" height="40" onload="bad()">
          <script>evil()</script>
          <rect x="0" y="0" width="50" height="20" fill="#155ec4"/>
        </svg>
        <figcaption>Inline vector figure.</figcaption>
      </figure>
      <canvas id="js-canvas" width="200" height="100"></canvas>
    </body></html>"""
    mid = self.publish_widget(self.ann, html, title='Static Chart')

    # Outline succeeds with renderer='static'.
    is_err, out, _ = self.mcp_inspect(self.ann, mid, op='outline')
    self.assertFalse(is_err, out)
    self.assertEqual(out['renderer'], 'static')
    self.assertEqual(out['css_vars'].get('--ink'), '#222222')
    self.assertEqual(len(out['figures']), 2)
    self.assertEqual(out['figures'][0]['dom_id'], 'static-svg')

    # Static <svg> figure succeeds and sanitizes markup.
    is_err, fig, blocks = self.mcp_inspect(self.ann, mid, op='figure', figure_id='static-svg')
    self.assertFalse(is_err, fig)
    self.assertEqual((fig['renderer'], fig['format']), ('static', 'svg'))
    self.assertIn('<rect', blocks[1]['text'])
    self.assertNotIn('<script', blocks[1]['text'].lower())
    self.assertNotIn('onload', blocks[1]['text'].lower())

    # format='image', canvas figure, JS-only figure, and snapshot fail closed 503 widget_renderer_unavailable.
    for kw in (
      {'op': 'figure', 'figure_id': 'static-svg', 'format': 'image'},
      {'op': 'figure', 'figure_id': 'js-canvas', 'format': 'auto'},
      {'op': 'figure', 'figure_id': 'js-only-fig', 'format': 'auto'},
      {'op': 'snapshot'},
    ):
      is_err, err_body, _ = self.mcp_inspect(self.ann, mid, **kw)
      self.assertTrue(is_err, kw)
      self.assertEqual((err_body['status'], err_body['error']), (503, 'widget_renderer_unavailable'), kw)

  def test_static_svg_ignores_script_strings_handles_self_closing_and_nested_svg(self):
    html = (
      '<!doctype html><html><body>\r\n'
      '<script>const tpl = "<svg id=\\"fake\\"><text>FROM_SCRIPT</text></svg>";</script>\r\n'
      '<svg id="empty-svg" width="12" height="12" data-gt="a>b"/>\n'
      '<svg id="nested-svg" viewBox="0 0 80 40" width="80" height="40">\r\n'
      '  <svg id="inner-svg" width="20" height="20"><rect width="10" height="10"/></svg>\n'
      '  <svg id="inner-empty" width="6" height="6"/>\n'
      '  <text>OUTER-NESTED</text>\n'
      '</svg>\n'
      '<svg id="real-svg" viewBox="0 0 120 40" width="120" height="40"><text>REAL-CHART</text></svg>\n'
      '<svg id="unclosed-svg" width="30" height="20"><text>UNCLOSED-TAIL</text>'
      '</body></html>'
    )
    mid = self.publish_widget(self.ann, html, title='SVG Pairing Edge Cases')

    is_err, out, _ = self.mcp_inspect(self.ann, mid, op='outline')
    self.assertFalse(is_err, out)
    self.assertEqual(
      [f['dom_id'] for f in out['figures']],
      ['empty-svg', 'nested-svg', 'real-svg', 'unclosed-svg'],
    )

    is_err, f_empty, b_empty = self.mcp_inspect(self.ann, mid, op='figure', figure_id='empty-svg')
    self.assertFalse(is_err, f_empty)
    self.assertIn('id="empty-svg"', b_empty[1]['text'])
    self.assertNotIn('FROM_SCRIPT', b_empty[1]['text'])

    is_err, f_nested, b_nested = self.mcp_inspect(self.ann, mid, op='figure', figure_id='nested-svg')
    self.assertFalse(is_err, f_nested)
    self.assertIn('OUTER-NESTED', b_nested[1]['text'])
    self.assertIn('id="inner-svg"', b_nested[1]['text'])
    self.assertNotIn('REAL-CHART', b_nested[1]['text'])

    is_err, f_real, b_real = self.mcp_inspect(self.ann, mid, op='figure', figure_id='real-svg')
    self.assertFalse(is_err, f_real)
    self.assertIn('REAL-CHART', b_real[1]['text'])
    self.assertNotIn('FROM_SCRIPT', b_real[1]['text'])
    self.assertNotIn('OUTER-NESTED', b_real[1]['text'])

    is_err, f_unclosed, b_unclosed = self.mcp_inspect(self.ann, mid, op='figure', figure_id='unclosed-svg')
    self.assertFalse(is_err, f_unclosed)
    self.assertIn('UNCLOSED-TAIL', b_unclosed[1]['text'])


if __name__ == '__main__':
  unittest.main()
