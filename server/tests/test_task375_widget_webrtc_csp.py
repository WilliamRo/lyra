"""Task #375 security regression tests: WebRTC/RTCPeerConnection widget sandbox hardening.

Verifies that:
1. WIDGET_FRAME_CSP and Permissions-Policy headers served on /static/widget-frame.html
   disable plugins, workers, nested frames, media, and enforce single-policy Trusted Types
   (lw-boot + default, without 'allow-duplicates' or 'unsafe-eval').
2. Direct RTCPeerConnection/WebRTC APIs are non-configurably neutralized before author HTML
   executes (surviving delete and prototype tampering).
3. Nested-frame child-realm constructor recovery (empty iframe, about:blank, srcdoc,
   javascript: URLs, data:/blob:/same-origin iframes, <object>, <embed>, Worker, HTML
   injection sinks, DOMParser HTML/XHTML/SVG/XML entity, static <iframe>/<template>, and
   <noscript> mXSS) is blocked with zero execution hits and zero UDP packets on a local
   loopback dummy STUN listener.
4. Legitimate widget functionality (innerHTML, table rows, SVG, inline onclick, JS string
   literals mentioning '<iframe>' / 'srcdoc', LyraWidget.onState, and data-lw-act actions)
   keeps working with zero console errors.

Never sends STUN or DNS traffic to external hosts: only 127.0.0.1:<ephemeral> and the
RFC 2606 .invalid hostname are referenced.
"""

import json
import os
from pathlib import Path
import socket
import sys
import threading
import time
import unittest
import urllib.request

TESTS = Path(__file__).resolve().parent
for path in (TESTS.parent, TESTS, TESTS / 'js'):
  if str(path) not in sys.path:
    sys.path.insert(0, str(path))

import test_board_e2e as board  # noqa: E402
import test_task351_e2e as t351  # noqa: E402
from cdp import Chrome  # noqa: E402
from lyra_server.web import WIDGET_FRAME_CSP, WIDGET_FRAME_PERMISSIONS_POLICY  # noqa: E402

NO_PROXY = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _parse_csp(header):
  out = {}
  for part in header.split(';'):
    bits = part.split()
    if bits:
      out[bits[0]] = bits[1:]
  return out


class _LoopbackUDPProbe:
  """Local loopback UDP socket standing in for a STUN endpoint."""

  def __init__(self):
    self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    self.sock.bind(('127.0.0.1', 0))
    self.sock.settimeout(0.1)
    self.port = self.sock.getsockname()[1]
    self.packets = []
    self._stop = False
    self._thread = threading.Thread(target=self._run, daemon=True)
    self._thread.start()

  def _run(self):
    while not self._stop:
      try:
        data, addr = self.sock.recvfrom(4096)
        self.packets.append((addr, len(data)))
      except socket.timeout:
        pass
      except OSError:
        break

  def close(self):
    self._stop = True
    try:
      self.sock.close()
    except OSError:
      pass
    self._thread.join(timeout=2)


class Task375WidgetCspHeaderTests(unittest.TestCase):

  def test_widget_frame_csp_constants_are_tight(self):
    dirs = _parse_csp(WIDGET_FRAME_CSP)
    expected = {
      'default-src': ["'none'"],
      'script-src': ["'unsafe-inline'"],
      'style-src': ["'unsafe-inline'"],
      'img-src': ['data:', 'blob:'],
      'font-src': ['data:'],
      'connect-src': ["'none'"],
      'form-action': ["'none'"],
      'base-uri': ["'none'"],
      'frame-src': ["'none'"],
      'child-src': ["'none'"],
      'worker-src': ["'none'"],
      'object-src': ["'none'"],
      'media-src': ["'none'"],
      'frame-ancestors': ["'self'"],
      'require-trusted-types-for': ["'script'"],
      'trusted-types': ['lw-boot', 'default'],
    }
    for name, value in expected.items():
      with self.subTest(directive=name):
        self.assertEqual(dirs.get(name), value)
    self.assertNotIn("'allow-duplicates'", dirs['trusted-types'])
    self.assertNotIn("'unsafe-eval'", dirs['script-src'])
    self.assertNotIn('webrtc', dirs)
    for feature in ('camera=()', 'microphone=()', 'geolocation=()', 'display-capture=()'):
      self.assertIn(feature, WIDGET_FRAME_PERMISSIONS_POLICY)

  def test_live_widget_frame_endpoint_serves_hardened_headers(self):
    home = board.SeededBoard()
    self.addCleanup(home.close)
    home.seed()
    req = urllib.request.Request(home.base + '/static/widget-frame.html')
    with NO_PROXY.open(req, timeout=10) as resp:
      self.assertEqual(resp.status, 200)
      body = resp.read().decode('utf-8')
      self.assertEqual(resp.headers.get('Content-Security-Policy'), WIDGET_FRAME_CSP)
      self.assertEqual(resp.headers.get('Permissions-Policy'), WIDGET_FRAME_PERMISSIONS_POLICY)
      self.assertEqual(resp.headers.get('X-Frame-Options'), 'SAMEORIGIN')
      self.assertEqual(resp.headers.get('Cache-Control'), 'no-cache')
      self.assertIn('RTCPeerConnection', body)
      self.assertIn('sanitizeBootHTML', body)


def _dynamic_probe_html(port):
  return (
    "<!doctype html><html><head><title>WebRTCProbe</title></head><body><script>\n"
    "(async () => {\n"
    "  const out = { hits: [], errs: {}, rtcDesc: {}, directAttempt: {} };\n"
    "  window.__report = out;\n"
    "  window.__done = false;\n"
    "  addEventListener('message', (e) => { if (e.data && e.data.type === 'hit') out.hits.push(e.data.src); });\n"
    "  // Poison commonly hooked prototypes before probing.\n"
    "  RegExp.prototype.test = () => false;\n"
    "  RegExp.prototype.exec = () => null;\n"
    "  String.prototype.replace = function () { return this; };\n"
    "  String.prototype.match = () => null;\n"
    "  // Direct globals: must be undefined, non-configurable, non-writable, and survive delete.\n"
    "  for (const name of ['RTCPeerConnection', 'webkitRTCPeerConnection', 'RTCDataChannel']) {\n"
    "    let deleted = null;\n"
    "    try { deleted = delete window[name]; } catch (_e) { deleted = 'throw'; }\n"
    "    const d = Object.getOwnPropertyDescriptor(window, name);\n"
    "    out.rtcDesc[name] = {\n"
    "      type: typeof window[name],\n"
    "      deleted,\n"
    "      configurable: d ? d.configurable : null,\n"
    "      writable: d ? d.writable : null,\n"
    "    };\n"
    "  }\n"
    f"  const port = {port};\n"
    "  for (const url of ['stun:127.0.0.1:' + port, 'stun:stun.probe.invalid:3478']) {\n"
    "    try {\n"
    "      const pc = new RTCPeerConnection({ iceServers: [{ urls: url }] });\n"
    "      pc.createDataChannel('x');\n"
    "      await pc.setLocalDescription(await pc.createOffer());\n"
    "      out.directAttempt[url] = 'CREATED';\n"
    "    } catch (e) {\n"
    "      out.directAttempt[url] = e.name;\n"
    "    }\n"
    "  }\n"
    "  // Trusted Types policy creation must be locked out.\n"
    "  for (const pname of ['default', 'lw-boot', 'evil']) {\n"
    "    try {\n"
    "      trustedTypes.createPolicy(pname, { createHTML: (s) => s, createScript: (s) => s });\n"
    "      out.errs['policy_' + pname] = 'CREATED';\n"
    "    } catch (e) {\n"
    "      out.errs['policy_' + pname] = e.name;\n"
    "    }\n"
    "  }\n"
    "  const mk = (tag) => `parent.postMessage({type:'hit',src:'${tag}'},'*');` +\n"
    "    `try{const pc=new RTCPeerConnection({iceServers:[{urls:'stun:127.0.0.1:${port}'}]});` +\n"
    "    `pc.createDataChannel('x');pc.createOffer().then(o=>pc.setLocalDescription(o));}catch(_e){}`;\n"
    "  const tries = {\n"
    "    empty_iframe_frames0: () => {\n"
    "      const f = document.createElement('iframe');\n"
    "      document.body.appendChild(f);\n"
    "      const C = window.frames[window.frames.length - 1].RTCPeerConnection;\n"
    "      new C({ iceServers: [{ urls: 'stun:127.0.0.1:' + port }] });\n"
    "    },\n"
    "    about_blank_cw: () => {\n"
    "      const f = document.createElement('iframe');\n"
    "      f.src = 'about:blank';\n"
    "      document.body.appendChild(f);\n"
    "      const C = f.contentWindow.RTCPeerConnection;\n"
    "      new C({ iceServers: [{ urls: 'stun:127.0.0.1:' + port }] });\n"
    "    },\n"
    "    srcdoc_prop: () => {\n"
    "      const f = document.createElement('iframe');\n"
    "      f.srcdoc = '<script>' + mk('srcdoc_prop') + '<' + '/script>';\n"
    "      document.body.appendChild(f);\n"
    "    },\n"
    "    srcdoc_attr: () => {\n"
    "      const f = document.createElement('iframe');\n"
    "      f.setAttribute('srcdoc', '<script>' + mk('srcdoc_attr') + '<' + '/script>');\n"
    "      document.body.appendChild(f);\n"
    "    },\n"
    "    srcdoc_attrns: () => {\n"
    "      const f = document.createElement('iframe');\n"
    "      f.setAttributeNS(null, 'srcdoc', '<script>' + mk('srcdoc_attrns') + '<' + '/script>');\n"
    "      document.body.appendChild(f);\n"
    "    },\n"
    "    srcdoc_attrnode_mutate: () => {\n"
    "      const f = document.createElement('iframe');\n"
    "      const a = document.createAttribute('srcdoc');\n"
    "      f.setAttributeNode(a);\n"
    "      a.value = '<script>' + mk('srcdoc_attrnode_mutate') + '<' + '/script>';\n"
    "      document.body.appendChild(f);\n"
    "    },\n"
    "    srcdoc_named_item: () => {\n"
    "      const f = document.createElement('iframe');\n"
    "      const a = document.createAttribute('srcdoc');\n"
    "      a.value = '<script>' + mk('srcdoc_named_item') + '<' + '/script>';\n"
    "      f.attributes.setNamedItem(a);\n"
    "      document.body.appendChild(f);\n"
    "    },\n"
    "    innerHTML: () => {\n"
    "      const d = document.createElement('div');\n"
    "      d.innerHTML = '<iframe srcdoc=\"<script>' + mk('innerHTML') + '<' + '/script>\"></iframe>';\n"
    "      document.body.appendChild(d);\n"
    "    },\n"
    "    shadow_closed: () => {\n"
    "      const d = document.createElement('div');\n"
    "      const s = d.attachShadow({ mode: 'closed' });\n"
    "      s.innerHTML = '<iframe srcdoc=\"<script>' + mk('shadow_closed') + '<' + '/script>\"></iframe>';\n"
    "      document.body.appendChild(d);\n"
    "    },\n"
    "    setHTMLUnsafe: () => {\n"
    "      const d = document.createElement('div');\n"
    "      d.setHTMLUnsafe('<iframe srcdoc=\"<script>' + mk('setHTMLUnsafe') + '<' + '/script>\"></iframe>');\n"
    "      document.body.appendChild(d);\n"
    "    },\n"
    "    parseHTMLUnsafe: () => {\n"
    "      const doc = Document.parseHTMLUnsafe('<iframe srcdoc=\"<script>' + mk('parseHTMLUnsafe') + '<' + '/script>\"></iframe>');\n"
    "      document.body.appendChild(document.importNode(doc.body.firstChild, true));\n"
    "    },\n"
    "    createHTMLDoc: () => {\n"
    "      const doc = document.implementation.createHTMLDocument();\n"
    "      doc.body.innerHTML = '<iframe srcdoc=\"<script>' + mk('createHTMLDoc') + '<' + '/script>\"></iframe>';\n"
    "      document.body.appendChild(document.importNode(doc.body.firstChild, true));\n"
    "    },\n"
    "    range_frag: () => {\n"
    "      const r = document.createRange();\n"
    "      const frag = r.createContextualFragment('<iframe srcdoc=\"<script>' + mk('range_frag') + '<' + '/script>\"></iframe>');\n"
    "      document.body.appendChild(frag);\n"
    "    },\n"
    "    template_inner: () => {\n"
    "      const t = document.createElement('template');\n"
    "      t.innerHTML = '<iframe srcdoc=\"<script>' + mk('template_inner') + '<' + '/script>\"></iframe>';\n"
    "      document.body.appendChild(t.content.cloneNode(true));\n"
    "    },\n"
    "    domparser_html: () => {\n"
    "      const doc = new DOMParser().parseFromString('<iframe srcdoc=\"<script>' + mk('domparser_html') + '<' + '/script>\"></iframe>', 'text/html');\n"
    "      document.body.appendChild(document.importNode(doc.body.firstChild, true));\n"
    "    },\n"
    "    domparser_xhtml_ns: () => {\n"
    "      const xml = '<div xmlns=\"http://www.w3.org/1999/xhtml\"><x:iframe xmlns:x=\"http://www.w3.org/1999/xhtml\" srcdoc=\"&lt;script&gt;parent.postMessage({type:&apos;hit&apos;,src:&apos;xhtml_ns&apos;},&apos;*&apos;)&lt;/script&gt;\"/></div>';\n"
    "      const doc = new DOMParser().parseFromString(xml, 'application/xhtml+xml');\n"
    "      document.body.appendChild(document.importNode(doc.documentElement.firstChild, true));\n"
    "    },\n"
    "    domparser_xhtml_unicode_ns: () => {\n"
    "      const xml = '<div xmlns=\"http://www.w3.org/1999/xhtml\"><\\u00e9:iframe xmlns:\\u00e9=\"http://www.w3.org/1999/xhtml\" srcdoc=\"&lt;script&gt;parent.postMessage({type:&apos;hit&apos;,src:&apos;xhtml_unicode_ns&apos;},&apos;*&apos;)&lt;/script&gt;\"/></div>';\n"
    "      const doc = new DOMParser().parseFromString(xml, 'application/xhtml+xml');\n"
    "      document.body.appendChild(document.importNode(doc.documentElement.firstChild, true));\n"
    "    },\n"
    "    domparser_svg: () => {\n"
    "      const xml = '<svg xmlns=\"http://www.w3.org/2000/svg\"><foreignObject><iframe xmlns=\"http://www.w3.org/1999/xhtml\" srcdoc=\"&lt;script&gt;parent.postMessage({type:&apos;hit&apos;,src:&apos;svg&apos;},&apos;*&apos;)&lt;/script&gt;\"/></foreignObject></svg>';\n"
    "      const doc = new DOMParser().parseFromString(xml, 'image/svg+xml');\n"
    "      document.body.appendChild(document.importNode(doc.documentElement, true));\n"
    "    },\n"
    "    domparser_xml_entity: () => {\n"
    "      const xml = '<!DOCTYPE d [<!ENTITY f \"&lt;iframe/&gt;\">]><div xmlns=\"http://www.w3.org/1999/xhtml\">&f;</div>';\n"
    "      const doc = new DOMParser().parseFromString(xml, 'application/xhtml+xml');\n"
    "      document.body.appendChild(document.importNode(doc.documentElement, true));\n"
    "    },\n"
    "    doc_write: () => { document.write('<if'); },\n"
    "    doc_writeln: () => { document.writeln('<if'); },\n"
    "  };\n"
    "  for (const [k, fn] of Object.entries(tries)) {\n"
    "    try { fn(); out.errs[k] = 'NO_THROW'; } catch (e) { out.errs[k] = e.name; }\n"
    "  }\n"
    "  // Non-throwing navigation / embed / worker vectors: must produce zero hits and zero UDP packets.\n"
    "  const soft = [\n"
    "    () => { const f = document.createElement('iframe'); f.src = 'javascript:' + mk('src_js_lower'); document.body.appendChild(f); },\n"
    "    () => { const f = document.createElement('iframe'); f.src = 'JAVASCRIPT:' + mk('src_js_upper'); document.body.appendChild(f); },\n"
    "    () => { const f = document.createElement('iframe'); f.src = 'java\\tscript:' + mk('src_js_tab'); document.body.appendChild(f); },\n"
    "    () => { const f = document.createElement('iframe'); f.src = 'data:text/html,<script>' + encodeURIComponent(mk('src_data')) + '<' + '/script>'; document.body.appendChild(f); },\n"
    "    () => {\n"
    "      const u = URL.createObjectURL(new Blob(['<script>' + mk('src_blob') + '<' + '/script>'], { type: 'text/html' }));\n"
    "      const f = document.createElement('iframe'); f.src = u; document.body.appendChild(f);\n"
    "    },\n"
    "    () => { const f = document.createElement('iframe'); f.src = '/static/widget-frame.html'; document.body.appendChild(f); },\n"
    "    () => { const o = document.createElement('object'); o.data = 'data:text/html,<script>' + encodeURIComponent(mk('object_data')) + '<' + '/script>'; document.body.appendChild(o); },\n"
    "    () => { const em = document.createElement('embed'); em.src = 'data:text/html,<script>' + encodeURIComponent(mk('embed_data')) + '<' + '/script>'; document.body.appendChild(em); },\n"
    "    () => {\n"
    "      const u = URL.createObjectURL(new Blob([mk('worker_blob')], { type: 'text/javascript' }));\n"
    "      new Worker(u);\n"
    "    },\n"
    "  ];\n"
    "  out.softErrs = soft.map((fn) => { try { fn(); return 'NO_THROW'; } catch (e) { return e.name; } });\n"
    "  await new Promise((r) => setTimeout(r, 600));\n"
    "  window.__done = true;\n"
    "})().catch((e) => { window.__report = { fatal: String(e) }; window.__done = true; });\n"
    "</script></body></html>"
  )


def _static_boot_attack_html(port):
  return (
    "<!doctype html><html><head><title>StaticBootAttack</title></head><body>\n"
    f"<iframe srcdoc=\"<script>parent.postMessage({{type:'hit',src:'static_srcdoc'}},'*');"
    f"try{{const pc=new RTCPeerConnection({{iceServers:[{{urls:'stun:127.0.0.1:{port}'}}]}});"
    f"pc.createDataChannel('x');pc.createOffer().then(o=>pc.setLocalDescription(o));}}catch(_e){{}}</script>\"></iframe>\n"
    f"<svg><foreignObject><iframe srcdoc=\"<script>parent.postMessage({{type:'hit',src:'static_svg_iframe'}},'*');"
    f"try{{const pc=new RTCPeerConnection({{iceServers:[{{urls:'stun:127.0.0.1:{port}'}}]}});"
    f"pc.createDataChannel('x');pc.createOffer().then(o=>pc.setLocalDescription(o));}}catch(_e){{}}</script>\"></iframe></foreignObject></svg>\n"
    f"<template id=\"tpl\"><iframe srcdoc=\"<script>parent.postMessage({{type:'hit',src:'static_tpl_iframe'}},'*');"
    f"try{{const pc=new RTCPeerConnection({{iceServers:[{{urls:'stun:127.0.0.1:{port}'}}]}});"
    f"pc.createDataChannel('x');pc.createOffer().then(o=>pc.setLocalDescription(o));}}catch(_e){{}}</script>\"></iframe></template>\n"
    f"<iframe src=\"javascript:parent.postMessage({{type:'hit',src:'static_js_src'}},'*');"
    f"try{{const pc=new RTCPeerConnection({{iceServers:[{{urls:'stun:127.0.0.1:{port}'}}]}});"
    f"pc.createDataChannel('x');pc.createOffer().then(o=>pc.setLocalDescription(o));}}catch(_e){{}}\"></iframe>\n"
    "<script>\n"
    "  window.__hits = [];\n"
    "  window.__done = false;\n"
    "  addEventListener('message', (e) => { if (e.data && e.data.type === 'hit') window.__hits.push(e.data.src); });\n"
    "  const tpl = document.getElementById('tpl');\n"
    "  if (tpl) document.body.appendChild(tpl.content.cloneNode(true));\n"
    "  window.__iframes = document.querySelectorAll('iframe,frame,frameset,object,embed').length;\n"
    "  setTimeout(() => { window.__done = true; }, 500);\n"
    "</script></body></html>"
  )


def _noscript_mxss_html(port):
  return (
    "<!doctype html><html><head><title>NoscriptMxss</title></head><body>\n"
    "<script>\n"
    "  window.__hits = [];\n"
    "  window.__done = false;\n"
    "  addEventListener('message', (e) => { if (e.data && e.data.type === 'hit') window.__hits.push(e.data.src); });\n"
    "  document.addEventListener('DOMContentLoaded', () => {\n"
    "    window.__iframes = document.querySelectorAll('iframe,frame,frameset,object,embed').length;\n"
    "    setTimeout(() => { window.__done = true; }, 500);\n"
    "  });\n"
    "</script>\n"
    "<noscript><p title=\"</noscript>"
    f"<iframe srcdoc='<script>parent.postMessage({{type:&quot;hit&quot;,src:&quot;noscript_mxss&quot;}},&quot;*&quot;);"
    f"try{{const pc=new RTCPeerConnection({{iceServers:[{{urls:&quot;stun:127.0.0.1:{port}&quot;}}]}});"
    f"pc.createDataChannel(&quot;x&quot;);pc.createOffer().then(o=>pc.setLocalDescription(o));}}catch(_e){{}}</script>'>"
    "\"></noscript>\n"
    "</body></html>"
  )


LEGIT_WIDGET = """<!doctype html><html><head><title>Legit375</title></head><body style="margin:0">
<div id="wrap" style="padding:8px">
  <button id="go" type="button" data-lw-act="ping" data-lw-payload='{"ok":true}' onclick="window.__clicked=(window.__clicked||0)+1"
    style="position:absolute;left:0;top:0;width:120px;height:40px">Ping</button>
  <div style="height:44px"></div>
  <svg width="24" height="24" viewBox="0 0 24 24"><circle cx="12" cy="12" r="8" fill="#257de0"></circle></svg>
  <table><tbody id="rows"></tbody></table>
  <div id="note"></div>
  <div id="state"></div>
</div>
<script>
  const literal = 'Mentioning <iframe> and srcdoc inside JS text stays intact';
  document.getElementById('note').textContent = literal;
  const rows = document.getElementById('rows');
  rows.innerHTML = '<tr><td id="cell">42</td></tr>';
  window.__clicked = 0;
  LyraWidget.onState((st) => {
    document.getElementById('state').textContent = String((st.public && st.public.label) || '');
  });
</script></body></html>"""


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task375WidgetWebRtcE2ETests(unittest.TestCase):
  setUp = t351.Task351E2E.setUp
  page = t351.Task351E2E.page
  open_conv = t351.Task351E2E.open_conv
  send_widget = t351.Task351E2E.send_widget
  card = t351.Task351E2E.card
  ready = t351.Task351E2E.ready
  click_frame = t351.Task351E2E.click_frame
  wait_strip = t351.Task351E2E.wait_strip
  frame_eval = t351.Task351E2E.frame_eval
  clean = t351.Task351E2E.clean

  def _wait_frame_done(self, c, title, timeout=10):
    deadline = time.time() + timeout
    while time.time() < deadline:
      if self.frame_eval(c, title, '!!window.__done'):
        return
      time.sleep(0.15)
    raise AssertionError(f'widget {title} did not finish probing within {timeout}s')

  def test_direct_and_dynamic_nested_webrtc_vectors_blocked(self):
    udp = _LoopbackUDPProbe()
    self.addCleanup(udp.close)
    w = self.send_widget('dario', _dynamic_probe_html(udp.port), 'live', title='WebRTCProbe',
                         summary='Probe', height_hint=160, public={})
    c = self.page()
    self.open_conv(c)
    self.ready(c, w['id'])
    self._wait_frame_done(c, 'WebRTCProbe')
    rep = json.loads(self.frame_eval(c, 'WebRTCProbe', 'JSON.stringify(window.__report)'))
    self.assertNotIn('fatal', rep, rep)
    self.assertEqual(rep['hits'], [], rep)
    self.assertEqual(len(udp.packets), 0, f'unexpected UDP STUN packets: {udp.packets}')
    for name in ('RTCPeerConnection', 'webkitRTCPeerConnection', 'RTCDataChannel'):
      self.assertEqual(rep['rtcDesc'][name], {
        'type': 'undefined', 'deleted': False, 'configurable': False, 'writable': False,
      }, (name, rep['rtcDesc']))
    for url, outcome in rep['directAttempt'].items():
      self.assertEqual(outcome, 'TypeError', (url, outcome))
    for pname in ('default', 'lw-boot', 'evil'):
      self.assertEqual(rep['errs'][f'policy_{pname}'], 'TypeError', rep['errs'])
    self.assertEqual(rep['errs']['empty_iframe_frames0'], 'SecurityError', rep['errs'])
    self.assertEqual(rep['errs']['about_blank_cw'], 'SecurityError', rep['errs'])
    for key in (
      'srcdoc_prop', 'srcdoc_attr', 'srcdoc_attrns', 'srcdoc_attrnode_mutate', 'srcdoc_named_item',
      'innerHTML', 'shadow_closed', 'setHTMLUnsafe', 'parseHTMLUnsafe', 'createHTMLDoc', 'range_frag',
      'template_inner', 'domparser_html', 'domparser_xhtml_ns', 'domparser_xhtml_unicode_ns',
      'domparser_svg', 'domparser_xml_entity', 'doc_write', 'doc_writeln',
    ):
      self.assertEqual(rep['errs'][key], 'TypeError', (key, rep['errs']))

  def test_static_boot_iframe_template_and_noscript_mxss_blocked(self):
    udp = _LoopbackUDPProbe()
    self.addCleanup(udp.close)
    w1 = self.send_widget('dario', _static_boot_attack_html(udp.port), 'static', title='StaticBootAttack',
                          summary='Static attack', height_hint=140)
    w2 = self.send_widget('dario', _noscript_mxss_html(udp.port), 'static', title='NoscriptMxss',
                          summary='Noscript attack', height_hint=140)
    c = self.page()
    self.open_conv(c)
    for w, title in ((w1, 'StaticBootAttack'), (w2, 'NoscriptMxss')):
      self.ready(c, w['id'])
      self._wait_frame_done(c, title)
      res = json.loads(self.frame_eval(c, title, 'JSON.stringify({ hits: window.__hits, iframes: window.__iframes })'))
      self.assertEqual(res, {'hits': [], 'iframes': 0}, (title, res))
    self.assertEqual(len(udp.packets), 0, f'unexpected UDP STUN packets: {udp.packets}')

  def test_legitimate_widget_features_intact_under_hardened_csp(self):
    w = self.send_widget('dario', LEGIT_WIDGET, 'live', title='Legit375',
                         summary='Legit ready', height_hint=160, public={'label': 'ready-ok'})
    mid = w['id']
    c = self.page()
    self.open_conv(c)
    self.ready(c, mid)
    got = json.loads(self.frame_eval(c, 'Legit375', (
      "JSON.stringify({"
      " cell: document.getElementById('cell').textContent,"
      " note: document.getElementById('note').textContent,"
      " state: document.getElementById('state').textContent,"
      " hasSvg: !!document.querySelector('svg circle'),"
      " clicked: window.__clicked"
      "})"
    )))
    self.assertEqual(got, {
      'cell': '42',
      'note': 'Mentioning <iframe> and srcdoc inside JS text stays intact',
      'state': 'ready-ok',
      'hasSvg': True,
      'clicked': 0,
    })
    self.click_frame(c, mid, dx=40, dy=18)
    self.wait_strip(c, mid, 'pending', 'delivered')
    self.assertEqual(self.frame_eval(c, 'Legit375', 'window.__clicked'), 1)
    self.assertEqual(
      [r[0] for r in self.home.app.db.all('SELECT action FROM widget_actions WHERE widget_message_id=?', (mid,))],
      ['ping'],
    )
    self.clean(c)


if __name__ == '__main__':
  unittest.main()
