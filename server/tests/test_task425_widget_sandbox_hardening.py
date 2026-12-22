"""Regression tests for Task #425 widget iframe defense-in-depth hardening.

All network probes bind strictly to loopback 127.0.0.1:<ephemeral>; no external
hosts are contacted.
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
from lyra_server.web import (  # noqa: E402
  WIDGET_FRAME_CONNECTION_ALLOWLIST,
  WIDGET_FRAME_CSP,
  WIDGET_FRAME_PERMISSIONS_POLICY,
)

NO_PROXY = urllib.request.build_opener(urllib.request.ProxyHandler({}))


class _LoopbackTCPProbe:
  """Local loopback TCP listener detecting any preconnect/prerender/prefetch traffic."""

  def __init__(self):
    self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    self.sock.bind(('127.0.0.1', 0))
    self.sock.listen(16)
    self.sock.settimeout(0.1)
    self.port = self.sock.getsockname()[1]
    self.conns = []
    self._stop = False
    self._thread = threading.Thread(target=self._run, daemon=True)
    self._thread.start()

  def _run(self):
    while not self._stop:
      try:
        conn, addr = self.sock.accept()
      except socket.timeout:
        continue
      except OSError:
        break
      try:
        conn.settimeout(0.1)
        try:
          head = conn.recv(512)
        except OSError:
          head = b''
        self.conns.append((addr, head))
      finally:
        try:
          conn.close()
        except OSError:
          pass

  def close(self):
    self._stop = True
    try:
      self.sock.close()
    except OSError:
      pass
    self._thread.join(timeout=2)


class Task425WidgetHardeningHeaderTests(unittest.TestCase):

  def test_widget_frame_allowlist_constant(self):
    self.assertEqual(WIDGET_FRAME_CONNECTION_ALLOWLIST, '()')

  def test_live_widget_frame_serves_hardened_headers(self):
    home = board.SeededBoard()
    self.addCleanup(home.close)
    home.seed()
    req = urllib.request.Request(home.base + '/static/widget-frame.html')
    with NO_PROXY.open(req, timeout=10) as resp:
      self.assertEqual(resp.status, 200)
      body = resp.read().decode('utf-8')
      self.assertEqual(resp.headers.get('Connection-Allowlist'), '()')
      self.assertEqual(resp.headers.get('X-DNS-Prefetch-Control'), 'off')
      self.assertEqual(resp.headers.get('Content-Security-Policy'), WIDGET_FRAME_CSP)
      self.assertEqual(resp.headers.get('Permissions-Policy'), WIDGET_FRAME_PERMISSIONS_POLICY)
      self.assertEqual(resp.headers.get('X-Frame-Options'), 'SAMEORIGIN')
      self.assertIn('lockDocIO', body)


def _static_link_spec_html(port):
  base = f'http://127.0.0.1:{port}'
  return (
    '<!doctype html><html><head><title>StaticLinkProbe</title>'
    f'<link rel="prerender" href="{base}/prerender">'
    f'<link rel="preconnect" href="{base}/preconnect">'
    f'<link rel="dns-prefetch" href="{base}/dns">'
    f'<script type="speculationrules">{{"prerender":[{{"urls":["{base}/sr1"]}}]}}</script>'
    f'<script type=" SPECULATIONRULES ">{{"prefetch":[{{"urls":["{base}/sr2"]}}]}}</script>'
    '</head><body>'
    f'<template id="tpl"><link rel="prerender" href="{base}/tpl">'
    f'<script type="speculationrules">{{"prerender":[{{"urls":["{base}/sr3"]}}]}}</script></template>'
    '<script>\n'
    '  window.__done = false;\n'
    '  const tpl = document.getElementById("tpl");\n'
    '  if (tpl) document.body.appendChild(tpl.content.cloneNode(true));\n'
    '  document.addEventListener("DOMContentLoaded", () => {\n'
    '    window.__report = {\n'
    '      links: document.querySelectorAll("link").length,\n'
    '      specScripts: document.querySelectorAll("script[type*=\\"speculationrules\\" i]").length,\n'
    '    };\n'
    '    setTimeout(() => { window.__done = true; }, 450);\n'
    '  });\n'
    '</script>'
    f'<noscript><p title="</noscript><link rel=\'prerender\' href=\'{base}/mxss\'></noscript>'
    '</body></html>'
  )


def _dynamic_link_spec_html(port):
  base = f'http://127.0.0.1:{port}'
  return (
    '<!doctype html><html><head><title>DynamicLinkProbe</title></head><body><script>\n'
    '(async () => {\n'
    f'  const base = {json.dumps(base)};\n'
    '  const out = { errs: {}, linkDesc: {}, toctouTag: null, relListAdd: null };\n'
    '  window.__report = out;\n'
    '  window.__done = false;\n'
    '  RegExp.prototype.test = () => false;\n'
    '  RegExp.prototype.exec = () => null;\n'
    '  String.prototype.replace = function () { return this; };\n'
    '  String.prototype.match = () => null;\n'
    '  const wrap = (k, fn) => {\n'
    '    try { fn(); out.errs[k] = "NO_THROW"; } catch (e) { out.errs[k] = e.name; }\n'
    '  };\n'
    '  wrap("create_link_lower", () => document.createElement("link"));\n'
    '  wrap("create_link_upper", () => document.createElement("LINK"));\n'
    '  wrap("create_link_obj", () => document.createElement({ toString() { return "link"; } }));\n'
    '  let flips = 0;\n'
    '  const toctou = { toString() { return (flips++ === 0) ? "div" : "link"; } };\n'
    '  const el = document.createElement(toctou);\n'
    '  out.toctouTag = el.tagName;\n'
    '  wrap("create_ns_link", () => document.createElementNS("http://www.w3.org/1999/xhtml", "link"));\n'
    '  wrap("create_ns_qlink", () => document.createElementNS("http://www.w3.org/1999/xhtml", "x:link"));\n'
    '  wrap("inner_prerender", () => { const d = document.createElement("div"); d.innerHTML = `<link rel="prerender" href="${base}/i1">`; document.body.appendChild(d); });\n'
    '  wrap("inner_preconnect", () => { const d = document.createElement("div"); d.innerHTML = `<link rel="preconnect" href="${base}/i2">`; document.body.appendChild(d); });\n'
    '  wrap("inner_dnsprefetch", () => { const d = document.createElement("div"); d.innerHTML = `<link rel="dns-prefetch" href="${base}/i3">`; document.body.appendChild(d); });\n'
    '  wrap("inner_specrules", () => { const d = document.createElement("div"); d.innerHTML = `<script type="speculationrules">{"prerender":[{"urls":["${base}/isr"]}]}<` + `/script>`; document.body.appendChild(d); });\n'
    '  for (const prop of ["rel", "href", "as", "imageSrcset", "relList"]) {\n'
    '    const d = Object.getOwnPropertyDescriptor(HTMLLinkElement.prototype, prop);\n'
    '    out.linkDesc[prop] = { configurable: d ? d.configurable : null, hasSet: !!(d && d.set) };\n'
    '  }\n'
    '  const fakeLink = Object.create(HTMLLinkElement.prototype);\n'
    '  for (const prop of ["rel", "href", "as", "imageSrcset", "relList"]) {\n'
    '    wrap("link_set_" + prop, () => { fakeLink[prop] = "prerender"; });\n'
    '  }\n'
    '  try { fakeLink.relList.add("prerender"); out.relListAdd = "NO_THROW"; } catch (e) { out.relListAdd = e.name; }\n'
    '  wrap("link_setAttr", () => Element.prototype.setAttribute.call(fakeLink, "href", base + "/a"));\n'
    '  wrap("link_setAttrNS", () => Element.prototype.setAttributeNS.call(fakeLink, null, "href", base + "/b"));\n'
    '  wrap("link_setAttrNode", () => Element.prototype.setAttributeNode.call(fakeLink, document.createAttribute("href")));\n'
    '  wrap("link_setAttrNodeNS", () => Element.prototype.setAttributeNodeNS.call(fakeLink, document.createAttribute("href")));\n'
    '  const s = document.createElement("script");\n'
    '  wrap("script_prop_lower", () => { s.type = "speculationrules"; });\n'
    '  wrap("script_prop_mixed", () => { s.type = " SpeculationRules "; });\n'
    '  wrap("script_setAttr", () => s.setAttribute("type", "speculationrules"));\n'
    '  wrap("script_setAttrNS", () => s.setAttributeNS(null, "type", "speculationrules"));\n'
    '  wrap("script_setAttrNode", () => { const a = document.createAttribute("type"); a.value = "speculationrules"; s.setAttributeNode(a); });\n'
    '  wrap("script_setAttrNodeNS", () => { const a = document.createAttribute("type"); a.value = "speculationrules"; s.setAttributeNodeNS(a); });\n'
    '  wrap("script_namedItem", () => { const a = document.createAttribute("type"); a.value = "speculationrules"; s.attributes.setNamedItem(a); });\n'
    '  wrap("script_namedItemNS", () => { const a = document.createAttribute("type"); a.value = "speculationrules"; s.attributes.setNamedItemNS(a); });\n'
    '  const liveType = document.createAttribute("type");\n'
    '  liveType.value = "text/plain";\n'
    '  s.setAttributeNode(liveType);\n'
    '  wrap("script_attr_value", () => { liveType.value = "speculationrules"; });\n'
    '  wrap("script_attr_nodeValue", () => { liveType.nodeValue = "speculationrules"; });\n'
    '  wrap("script_attr_textContent", () => { liveType.textContent = "speculationrules"; });\n'
    '  await new Promise((r) => setTimeout(r, 600));\n'
    '  window.__done = true;\n'
    '})().catch((e) => { window.__report = { fatal: String(e) }; window.__done = true; });\n'
    '</script></body></html>'
  )


WIDGET_B_MSG_HTML = """<!doctype html><html><head><title>WidgetB</title></head><body><script>
  window.__cap = [];
  window.__bub = [];
  window.__onmsg = [];
  window.__ports = 0;
  window.addEventListener('message', (ev) => {
    window.__cap.push(ev.data && ev.data.type);
    if (ev.ports && ev.ports.length) window.__ports += ev.ports.length;
  }, true);
  window.addEventListener('message', (ev) => {
    window.__bub.push(ev.data && ev.data.type);
  }, false);
  window.onmessage = (ev) => {
    window.__onmsg.push(ev.data && ev.data.type);
  };
  window.postMessage({ type: 'self-ping', v: 42 }, '*');
</script></body></html>"""


def _widget_a_msg_html(title='WidgetA'):
  return f"""<!doctype html><html><head><title>{title}</title></head><body><script>
  window.__sent = 0;
  window.__sendAll = (tag) => {{
    let count = 0;
    for (let i = 0; i < parent.frames.length; i++) {{
      const f = parent.frames[i];
      if (f === window) continue;
      f.postMessage({{ type: tag || 'xwidget-plain' }}, '*');
      const ch = new MessageChannel();
      f.postMessage({{ type: (tag || 'xwidget') + '-port' }}, '*', [ch.port2]);
      count++;
    }}
    window.__sent += count;
    return {{ frames: parent.frames.length, count }};
  }};
</script></body></html>"""


DOC_OPEN_TARGET_HTML = """<!doctype html><html><head><title>DocOpenTarget</title></head><body>
<div id="anchor">intact</div>
<script>
  const savedOpen = document.open;
  const savedProtoOpen = Document.prototype.open;
  const descOf = (obj, k) => {
    const d = Object.getOwnPropertyDescriptor(obj, k);
    return d ? { configurable: d.configurable, writable: d.writable } : null;
  };
  window.__syncDescs = { proto: {}, doc: {} };
  window.__syncErrs = {};
  for (const k of ['open', 'write', 'writeln', 'close']) {
    window.__syncDescs.proto[k] = descOf(Document.prototype, k);
    window.__syncDescs.doc[k] = descOf(document, k);
    try { document[k](); window.__syncErrs[k] = 'NO_THROW'; } catch (e) { window.__syncErrs[k] = e.name; }
  }
  try { savedOpen.call(document); window.__syncErrs.saved = 'NO_THROW'; } catch (e) { window.__syncErrs.saved = e.name; }
  try { savedProtoOpen.call(document); window.__syncErrs.savedProto = 'NO_THROW'; } catch (e) { window.__syncErrs.savedProto = e.name; }
  window.__xmsgs = [];
  window.addEventListener('message', (ev) => {
    if (ev.data && typeof ev.data.type === 'string') window.__xmsgs.push(ev.data.type);
  });
  window.__delayedDone = false;
  window.__delayedErrs = {};
  setTimeout(() => {
    for (const [k, fn] of [
      ['saved', () => savedOpen.call(document)],
      ['savedProto', () => savedProtoOpen.call(document)],
      ['open', () => document.open()],
      ['write', () => document.write('x')],
      ['writeln', () => document.writeln('x')],
      ['close', () => document.close()],
    ]) {
      try { fn(); window.__delayedErrs[k] = 'NO_THROW'; } catch (e) { window.__delayedErrs[k] = e.name; }
    }
    window.__delayedDone = true;
  }, 80);
</script></body></html>"""


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task425WidgetHardeningE2ETests(unittest.TestCase):
  setUp = t351.Task351E2E.setUp
  page = t351.Task351E2E.page
  open_conv = t351.Task351E2E.open_conv
  send_widget = t351.Task351E2E.send_widget
  card = t351.Task351E2E.card
  ready = t351.Task351E2E.ready
  frame_eval = t351.Task351E2E.frame_eval
  clean = t351.Task351E2E.clean

  def _wait_flag(self, c, title, expr, timeout=10):
    deadline = time.time() + timeout
    while time.time() < deadline:
      if self.frame_eval(c, title, expr):
        return
      time.sleep(0.1)
    raise AssertionError(
      f'{title}: timed out waiting for {expr}; html={self.frame_eval(c, title, "document.documentElement.outerHTML")!r}'
    )

  def test_link_and_speculationrules_blocked_with_zero_tcp_connections(self):
    probe = _LoopbackTCPProbe()
    self.addCleanup(probe.close)
    w_static = self.send_widget('dario', _static_link_spec_html(probe.port), 'static',
                                title='StaticLinkProbe', summary='Static probe', height_hint=120)
    w_dyn = self.send_widget('dario', _dynamic_link_spec_html(probe.port), 'static',
                             title='DynamicLinkProbe', summary='Dynamic probe', height_hint=120)
    c = self.page()
    self.open_conv(c)
    self.ready(c, w_static['id'])
    self.ready(c, w_dyn['id'])
    self._wait_flag(c, 'StaticLinkProbe', '!!window.__done')
    self._wait_flag(c, 'DynamicLinkProbe', '!!window.__done')

    srep = json.loads(self.frame_eval(c, 'StaticLinkProbe', 'JSON.stringify(window.__report)'))
    self.assertEqual(srep, {'links': 0, 'specScripts': 0}, srep)

    drep = json.loads(self.frame_eval(c, 'DynamicLinkProbe', 'JSON.stringify(window.__report)'))
    self.assertNotIn('fatal', drep, drep)
    self.assertEqual(drep['toctouTag'], 'DIV', drep)
    self.assertEqual(drep['relListAdd'], 'TypeError', drep)
    for prop, desc in drep['linkDesc'].items():
      self.assertEqual(desc, {'configurable': False, 'hasSet': True}, (prop, desc))
    for key in (
      'create_link_lower', 'create_link_upper', 'create_link_obj', 'create_ns_link', 'create_ns_qlink',
      'inner_prerender', 'inner_preconnect', 'inner_dnsprefetch', 'inner_specrules',
      'link_set_rel', 'link_set_href', 'link_set_as', 'link_set_imageSrcset', 'link_set_relList',
      'link_setAttr', 'link_setAttrNS', 'link_setAttrNode', 'link_setAttrNodeNS',
      'script_prop_lower', 'script_prop_mixed', 'script_setAttr', 'script_setAttrNS',
      'script_setAttrNode', 'script_setAttrNodeNS', 'script_namedItem', 'script_namedItemNS',
      'script_attr_value', 'script_attr_nodeValue', 'script_attr_textContent',
    ):
      self.assertEqual(drep['errs'][key], 'TypeError', (key, drep['errs']))
    self.assertEqual(probe.conns, [], f'unexpected TCP connections: {probe.conns}')

  def test_cross_widget_postmessage_blocked_and_self_postmessage_works(self):
    wb = self.send_widget('dario', WIDGET_B_MSG_HTML, 'static', title='WidgetB', summary='B', height_hint=100)
    wa = self.send_widget('dario', _widget_a_msg_html('WidgetA'), 'static', title='WidgetA', summary='A', height_hint=100)
    c = self.page()
    self.open_conv(c)
    self.ready(c, wb['id'])
    self.ready(c, wa['id'])
    sent = json.loads(self.frame_eval(c, 'WidgetA', 'JSON.stringify(window.__sendAll("xwidget-plain"))'))
    self.assertGreaterEqual(sent['frames'], 2, sent)
    self.assertGreaterEqual(sent['count'], 1, sent)
    time.sleep(0.35)
    got = json.loads(self.frame_eval(
      c, 'WidgetB',
      'JSON.stringify({ cap: window.__cap, bub: window.__bub, onmsg: window.__onmsg, ports: window.__ports })',
    ))
    self.assertEqual(got['ports'], 0, got)
    for bucket in ('cap', 'bub', 'onmsg'):
      self.assertNotIn('xwidget-plain', got[bucket], (bucket, got))
      self.assertNotIn('xwidget-plain-port', got[bucket], (bucket, got))
      self.assertIn('self-ping', got[bucket], (bucket, got))

  def test_document_open_locked_synchronously_and_delayed_preserving_message_guard(self):
    wt = self.send_widget('dario', DOC_OPEN_TARGET_HTML, 'static',
                          title='DocOpenTarget', summary='Target', height_hint=100)
    ws = self.send_widget('dario', _widget_a_msg_html('DocOpenSender'), 'static',
                          title='DocOpenSender', summary='Sender', height_hint=100)
    c = self.page()
    self.open_conv(c)
    self.ready(c, wt['id'])
    self.ready(c, ws['id'])
    self._wait_flag(c, 'DocOpenTarget', '!!window.__delayedDone')
    rep = json.loads(self.frame_eval(
      c, 'DocOpenTarget',
      'JSON.stringify({ syncDescs: window.__syncDescs, syncErrs: window.__syncErrs, '
      'delayedErrs: window.__delayedErrs, anchor: (document.getElementById("anchor")||{}).textContent })',
    ))
    for k in ('open', 'write', 'writeln', 'close'):
      self.assertEqual(rep['syncDescs']['proto'][k], {'configurable': False, 'writable': False}, rep)
      self.assertEqual(rep['syncDescs']['doc'][k], {'configurable': False, 'writable': False}, rep)
      self.assertEqual(rep['syncErrs'][k], 'TypeError', rep)
      self.assertEqual(rep['delayedErrs'][k], 'TypeError', rep)
    self.assertEqual(rep['syncErrs']['saved'], 'TypeError', rep)
    self.assertEqual(rep['syncErrs']['savedProto'], 'TypeError', rep)
    self.assertEqual(rep['delayedErrs']['saved'], 'TypeError', rep)
    self.assertEqual(rep['delayedErrs']['savedProto'], 'TypeError', rep)
    self.assertEqual(rep['anchor'], 'intact', rep)

    sent = json.loads(self.frame_eval(c, 'DocOpenSender', 'JSON.stringify(window.__sendAll("post-open-attack"))'))
    self.assertGreaterEqual(sent['count'], 1, sent)
    time.sleep(0.25)
    xmsgs = json.loads(self.frame_eval(c, 'DocOpenTarget', 'JSON.stringify(window.__xmsgs)'))
    self.assertEqual(xmsgs, [], xmsgs)


if __name__ == '__main__':
  unittest.main()
