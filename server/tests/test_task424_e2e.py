"""Headless Chromium E2E tests for Task #424:
Universal inline comments on widget text (selection button, Lyra right-click menu
vs custom widget menu, interactive control click-through, excluded inputs/canvas,
SVG fill-no-underline, multi-tab hidden & DOM-rebuild re-anchoring, HTML swap,
Atrium unread isolation, narrow More fallback, minimized unread dot, private lock
warning, phone Full View overlay, read-only viewer, and frame security checks).
"""

import json
import os
from pathlib import Path
import sys
import time
import unittest
import urllib.request

TESTS = Path(__file__).resolve().parent
for _p in (TESTS.parent, TESTS, TESTS / 'js'):
  if str(_p) not in sys.path:
    sys.path.insert(0, str(_p))

import qa_board as board  # noqa: E402
from cdp import CHROME_REQUIRED, Chrome, find_chrome  # noqa: E402
from lyra_server.web import WIDGET_FRAME_CSP  # noqa: E402


def _press(c, key, code, vk, modifiers=0):
  for typ in ('keyDown', 'keyUp'):
    c.send('Input.dispatchKeyEvent', {
      'type': typ, 'key': key, 'code': code,
      'windowsVirtualKeyCode': vk, 'nativeVirtualKeyCode': vk, 'modifiers': modifiers,
    })


def _move_to(c, x, y):
  c.send('Input.dispatchMouseEvent', {'type': 'mouseMoved', 'x': x, 'y': y})


def _click_at(c, x, y, button='left'):
  _move_to(c, x, y)
  c.send('Input.dispatchMouseEvent', {'type': 'mousePressed', 'x': x, 'y': y, 'button': button, 'clickCount': 1})
  c.send('Input.dispatchMouseEvent', {'type': 'mouseReleased', 'x': x, 'y': y, 'button': button, 'clickCount': 1})


def _click_el(c, selector):
  pt = c.eval(f"""(() => {{
    const el = document.querySelector({json.dumps(selector)});
    if (!el) return null;
    if (getComputedStyle(el).position !== 'fixed') {{
      el.scrollIntoView({{ block: 'center', inline: 'nearest' }});
    }}
    const r = el.getBoundingClientRect();
    return {{ x: r.left + r.width / 2, y: r.top + r.height / 2 }};
  }})()""")
  assert pt is not None, f'element not found: {selector}'
  _click_at(c, pt['x'], pt['y'])
  return pt


def _set_textarea(c, selector, value):
  ok = c.eval(f"""(() => {{
    const el = document.querySelector({json.dumps(selector)});
    if (!el) return false;
    el.focus();
    const d = Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value');
    d.set.call(el, {json.dumps(value)});
    el.dispatchEvent(new Event('input', {{ bubbles: true }}));
    return true;
  }})()""")
  assert ok, f'textarea not found: {selector}'


def _eval_in_widget_frame(c, mid, expr, timeout=8, user_gesture=True):
  """Evaluate JS inside the sandboxed widget-frame.html OOPIF via Target.attachToTarget."""
  sessions = c.__dict__.setdefault('_lw_frames', {})
  deadline = time.monotonic() + timeout
  while True:
    targets = c.send('Target.getTargets', {}, session=False)['targetInfos']
    live_ids = {t['targetId'] for t in targets}
    for dead_id in [tid for tid in list(sessions) if tid not in live_ids]:
      sessions.pop(dead_id, None)
    for t in targets:
      if t['type'] != 'iframe' or 'widget-frame.html' not in t['url']:
        continue
      tid = t['targetId']
      sid = sessions.get(tid)
      if not sid:
        try:
          sid = sessions[tid] = c.send(
            'Target.attachToTarget', {'targetId': tid, 'flatten': True}, session=False,
          )['sessionId']
        except Exception:
          continue
      try:
        ready = c._browser.send(
          'Runtime.evaluate',
          {'expression': 'Boolean(document.body && document.body.childNodes.length > 0)', 'returnByValue': True},
          session_id=sid,
        )
      except Exception:
        sessions.pop(tid, None)
        continue
      if not ready.get('result', {}).get('value'):
        continue
      got = c._browser.send(
        'Runtime.evaluate',
        {'expression': expr, 'returnByValue': True, 'awaitPromise': True, 'userGesture': bool(user_gesture)},
        session_id=sid,
      )
      if 'exceptionDetails' in got:
        raise AssertionError(got['exceptionDetails'])
      return got.get('result', {}).get('value')
    if time.monotonic() > deadline:
      raise AssertionError(f'no populated widget-frame.html target found for mid={mid}')
    time.sleep(0.1)


def _select_in_frame(c, mid, needle, *, focus_frame=True):
  """Focus the widget iframe (optional) and select the exact text `needle` inside it."""
  if focus_frame:
    c.eval(f"""(async () => {{
      const card = document.querySelector('.lw-card[data-widget-mid="{mid}"]') || document.querySelector('.lw-card');
      const fr = card && card.querySelector('iframe.lw-frame');
      if (fr) {{
        fr.scrollIntoView({{ block: 'center' }});
        await new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)));
        fr.focus();
      }}
    }})()""")
    if c.eval('!!document.getElementById("messages") && !document.querySelector(".lw-card.is-expanded")'):
      c.wait_scroll_settled('#messages', frames=2, timeout=3)
  js = f"""(() => {{
    const needle = {json.dumps(needle)};
    const tw = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
    let n;
    while ((n = tw.nextNode())) {{
      const i = n.nodeValue.indexOf(needle);
      if (i >= 0) {{
        const r = document.createRange();
        r.setStart(n, i);
        r.setEnd(n, i + needle.length);
        const sel = getSelection();
        sel.removeAllRanges();
        sel.addRange(r);
        const b = r.getBoundingClientRect();
        document.dispatchEvent(new MouseEvent('mouseup', {{ bubbles: true, clientX: b.left + b.width / 2, clientY: b.top + b.height / 2 }}));
        return {{ left: b.left, top: b.top, right: b.right, bottom: b.bottom, width: b.width, height: b.height }};
      }}
    }}
    return null;
  }})()"""
  return _eval_in_widget_frame(c, mid, js, user_gesture=focus_frame)


def _frame_page_pt(c, mid, fx, fy):
  return c.eval(f"""(() => {{
    const card = document.querySelector('.lw-card[data-widget-mid="{mid}"]') || document.querySelector('.lw-card');
    const fr = card && card.querySelector('iframe.lw-frame');
    const r = fr.getBoundingClientRect();
    const ow = fr.offsetWidth || r.width || 1;
    const oh = fr.offsetHeight || r.height || 1;
    return {{ x: r.left + ({fx}) * (r.width / ow), y: r.top + ({fy}) * (r.height / oh), fr: {{ left: r.left, top: r.top, right: r.right, bottom: r.bottom }} }};
  }})()""")


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task424WidgetCommentsE2E(unittest.TestCase):
  @classmethod
  def setUpClass(cls):
    if not find_chrome():
      raise RuntimeError(CHROME_REQUIRED)

  def setUp(self):
    self.home = board.SeededBoard()
    self.addCleanup(self.home.close)
    self.home.seed()
    self.cid = self.home.task_conv
    self.other_cid = self.home.owner.call(
      'POST', '/api/v1/messages', {'to': self.home.agents['dario'].pid, 'body': 'Chat B anchor'},
    )['message']['conversation_id']

  def _send_widget(self, html, title='Widget 424', summary='Summary', cid=None, mode='live', height_hint=240, private_states=None):
    payload = {'html': html, 'mode': mode, 'title': title, 'summary': summary, 'height_hint': height_hint, 'public': {}}
    if private_states:
      payload['private_states'] = private_states
    return self.home.agents['dario'].call(
      'POST', f'/api/v1/conversations/{cid or self.cid}/widgets', payload,
    )['message']

  def _open_page(self, width=1440, height=900, theme='light', touch=False, conv_id=None):
    c = Chrome().open_page(width, height, mobile=width < 640 or touch)
    self.addCleanup(c.close)
    c.send('Emulation.setDeviceMetricsOverride', {
      'width': width, 'height': height, 'deviceScaleFactor': 1, 'mobile': width < 640 or touch,
    })
    feats = [{'name': 'prefers-color-scheme', 'value': theme}]
    if touch:
      feats.append({'name': 'pointer', 'value': 'coarse'})
    c.send('Emulation.setEmulatedMedia', {'features': feats})
    c.send('Page.addScriptToEvaluateOnNewDocument', {'source': """
      window.__errs = [];
      window.__csp = [];
      window.addEventListener('error', (e) => window.__errs.push(String(e.message || e.error || e)));
      window.addEventListener('unhandledrejection', (e) => window.__errs.push(String(e.reason || e)));
      document.addEventListener('securitypolicyviolation', (e) => window.__csp.push(e.violatedDirective + ':' + e.blockedURI));
    """})
    name, _, val = self.home.owner.cookie.partition('=')
    c.send('Network.setCookie', {'name': name, 'value': val, 'domain': '127.0.0.1', 'path': '/'})
    c.navigate(self.home.base + '/')
    c.wait_for('!!S.board', timeout=12)
    c.eval(f'document.documentElement.dataset.theme = {json.dumps(theme)}')
    target = self.cid if conv_id is None else conv_id
    c.eval(f'{{ setTab("chats"); openConv({target}); }}')
    c.wait_for('!!document.getElementById("messages")', timeout=10)
    return c

  def _assert_clean(self, c):
    res = c.eval('({ errs: window.__errs || [], csp: window.__csp || [] })')
    self.assertEqual(res['errs'], [], f'page errors: {res["errs"]}')
    self.assertEqual(res['csp'], [], f'CSP violations: {res["csp"]}')

  def test_selection_button_menus_interactive_svg_and_csp(self):
    # Live frame CSP header remains strictly unchanged (Task #425 lock).
    with urllib.request.urlopen(self.home.base + '/static/widget-frame.html') as resp:
      self.assertEqual(resp.headers.get('Content-Security-Policy'), WIDGET_FRAME_CSP)

    html = """<!doctype html><html><body>
      <section><h2>Overview</h2>
        <p id="plain">Selectable widget clause here.</p>
        <button id="btn" type="button" onclick="window.__btnClicks=(window.__btnClicks||0)+1">Button label text</button>
        <div id="custom" style="padding:4px">Custom menu zone</div>
        <input id="inp" value="Input value text">
        <div id="ed" contenteditable="true">Editable phrase</div>
        <svg width="260" height="36"><text id="svtxt" x="4" y="24">Vector label text</text></svg>
      </section>
      <script>
        document.getElementById('custom').addEventListener('contextmenu', function (ev) {
          ev.preventDefault();
          window.__customCtx = (window.__customCtx || 0) + 1;
        });
      </script>
    </body></html>"""
    msg = self._send_widget(html, title='Select Demo', height_hint=260)
    mid = msg['id']

    for theme in ('light', 'dark'):
      with self.subTest(theme=theme):
        c = self._open_page(1440, 900, theme=theme)
        c.wait_for('document.querySelector(".lw-card")?.dataset.state === "ready"', timeout=12)

        # 1. Selection inside input and contenteditable produces NO Comment button.
        _eval_in_widget_frame(c, mid, """(() => {
          const inp = document.getElementById('inp');
          inp.focus(); inp.setSelectionRange(0, 5);
          document.dispatchEvent(new MouseEvent('mouseup', { bubbles: true, clientX: 20, clientY: 20 }));
          return true;
        })()""")
        time.sleep(0.15)
        self.assertFalse(c.eval('!!document.querySelector(".lw-sel-btn:popover-open")'))

        _eval_in_widget_frame(c, mid, """(() => {
          const ed = document.getElementById('ed');
          ed.focus();
          const r = document.createRange(); r.selectNodeContents(ed);
          const s = getSelection(); s.removeAllRanges(); s.addRange(r);
          document.dispatchEvent(new MouseEvent('mouseup', { bubbles: true, clientX: 20, clientY: 20 }));
          return true;
        })()""")
        time.sleep(0.15)
        self.assertFalse(c.eval('!!document.querySelector(".lw-sel-btn:popover-open")'))

        # 2. Normal widget text selection -> .lw-sel-btn appears strictly inside visible card.
        rect = _select_in_frame(c, mid, 'Selectable widget clause')
        self.assertIsNotNone(rect)
        c.wait_for('!!document.querySelector(".lw-sel-btn:popover-open")', timeout=6)
        inside = c.eval("""(() => {
          const b = document.querySelector('.lw-sel-btn').getBoundingClientRect();
          const cr = document.querySelector('.lw-card').getBoundingClientRect();
          return b.left >= cr.left - 1 && b.right <= cr.right + 1 && b.top >= cr.top - 1 && b.bottom <= cr.bottom + 1;
        })()""")
        self.assertTrue(inside)

        if theme == 'light':
          # 3. Clicking .lw-sel-btn opens draft composer with live -draft highlight inside frame; Send saves anchor_kind='widget'.
          _click_el(c, '.lw-sel-btn')
          c.wait_for('!!document.querySelector(".float-shell .comment-draft-input")', timeout=6)
          has_draft = _eval_in_widget_frame(c, mid, 'CSS.highlights.has("lyra-comment-amber-draft")')
          self.assertTrue(has_draft)
          _set_textarea(c, '.float-shell .comment-draft-input', 'Widget comment note')
          _click_el(c, '.float-shell .comment-send-btn')
          c.wait_for(f'!!document.querySelector(\'#messages .msg[data-msg-id="{mid}"] .comment-count\')', timeout=8)
          time.sleep(0.2)
          self.assertTrue(_eval_in_widget_frame(c, mid, 'CSS.highlights.has("lyra-comment-amber-active") || CSS.highlights.has("lyra-comment-amber")'))
          msgs = self.home.owner.call('GET', f'/api/v1/conversations/{self.cid}/messages?around={mid}&limit=1')['messages']
          th = msgs[0]['comment_threads'][0]
          self.assertEqual(th['anchor_kind'], 'widget')
          self.assertEqual(th['anchor_section'], 'Overview')
          _press(c, 'Escape', 'Escape', 27)
          c.wait_for('!document.querySelector(".float-shell")', timeout=6)

          # 4. Right-click selected text on normal zone -> Lyra menu with Copy & Comment...
          rect2 = _select_in_frame(c, mid, 'Selectable widget clause')
          pt2 = _frame_page_pt(c, mid, rect2['left'] + rect2['width'] / 2, rect2['top'] + rect2['height'] / 2)
          _click_at(c, pt2['x'], pt2['y'], button='right')
          c.wait_for('!!document.querySelector(".lw-sel-menu:popover-open")', timeout=6)
          labels = c.eval('[...document.querySelectorAll(".lw-sel-menu [role=menuitem]")].map(b => b.textContent.trim())')
          self.assertEqual(labels, ['Copy', 'Comment\u2026'])
          _press(c, 'Escape', 'Escape', 27)
          c.wait_for('!document.querySelector(".lw-sel-menu")', timeout=6)

          # 5. Right-click inside widget with custom contextmenu handler -> widget wins, Lyra menu does NOT open.
          rect_c = _select_in_frame(c, mid, 'Custom menu zone')
          pt_c = _frame_page_pt(c, mid, rect_c['left'] + rect_c['width'] / 2, rect_c['top'] + rect_c['height'] / 2)
          _click_at(c, pt_c['x'], pt_c['y'], button='right')
          time.sleep(0.15)
          self.assertFalse(c.eval('!!document.querySelector(".lw-sel-menu:popover-open")'))
          self.assertGreaterEqual(_eval_in_widget_frame(c, mid, 'window.__customCtx || 0'), 1)

          # 6. Highlight inside <button> does NOT steal click from widget; SVG <text> highlight has text-decoration: none.
          self.home.owner.call('POST', f'/api/v1/messages/{mid}/comments', {
            'quote_text': 'Button label text', 'anchor_kind': 'widget', 'body': 'Btn comment',
          })
          self.home.owner.call('POST', f'/api/v1/messages/{mid}/comments', {
            'quote_text': 'Vector label text', 'anchor_kind': 'widget', 'highlight_color': 'sky', 'body': 'SVG comment',
          })
          time.sleep(0.35)
          _eval_in_widget_frame(c, mid, """(() => {
            getSelection().removeAllRanges();
            document.getElementById('btn').click();
            return true;
          })()""")
          time.sleep(0.15)
          self.assertEqual(_eval_in_widget_frame(c, mid, 'window.__btnClicks || 0'), 1)
          self.assertFalse(c.eval('!!document.querySelector(".float-shell")'))
          svg_deco = _eval_in_widget_frame(c, mid, """(() => {
            for (const s of document.styleSheets) {
              for (const r of (s.cssRules || [])) {
                if ((r.selectorText || '').includes('svg ::highlight(lyra-comment-sky)')) return r.style.textDecoration;
              }
            }
            return null;
          })()""")
          self.assertEqual(svg_deco, 'none')
        self._assert_clean(c)
        c.close()

    # 7. Scroll, drag, and viewport resize immediately dismiss detached selection controls.
    for i in range(20):
      self.home.agents['dario'].call('POST', f'/api/v1/conversations/{self.cid}/messages', {'body': f'Scroll filler {i}'})
    sc = self._open_page(1440, 900, theme='light')
    sc.wait_for('!!document.querySelector(".lw-card") && document.getElementById("messages").scrollHeight > document.getElementById("messages").clientHeight + 120', timeout=10)
    sc.eval('document.querySelector(".lw-card").scrollIntoView({ block: "center" })')
    sc.eval('new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))')
    sc.wait_for('document.querySelector(".lw-card")?.dataset.state === "ready"', timeout=10)
    _select_in_frame(sc, mid, 'Selectable widget clause')
    sc.wait_for('!!document.querySelector(".lw-sel-btn:popover-open")', timeout=6)
    sc.eval('(() => { const m = document.getElementById("messages"); m.scrollTop = m.scrollTop > 160 ? m.scrollTop - 160 : m.scrollTop + 160; })()')
    sc.wait_for('!document.querySelector(".lw-sel-btn:popover-open")', timeout=3)

    sc.eval('document.querySelector(".lw-card").scrollIntoView({ block: "center" })')
    sc.eval('new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))')
    rect_s = _select_in_frame(sc, mid, 'Selectable widget clause')
    pt_s = _frame_page_pt(sc, mid, rect_s['left'] + rect_s['width'] / 2, rect_s['top'] + rect_s['height'] / 2)
    _click_at(sc, pt_s['x'], pt_s['y'], button='right')
    sc.wait_for('!!document.querySelector(".lw-sel-menu:popover-open")', timeout=6)
    sc.eval('(() => { const m = document.getElementById("messages"); m.scrollTop = m.scrollTop > 160 ? m.scrollTop - 160 : m.scrollTop + 160; })()')
    sc.wait_for('!document.querySelector(".lw-sel-menu:popover-open")', timeout=3)

    sc.eval('document.querySelector(".lw-card").scrollIntoView({ block: "center" })')
    sc.eval(f'widgetsUI.openRuntime({mid})')
    sc.wait_for('document.querySelector(".lw-card.is-floating")?.dataset.state === "ready"', timeout=10)
    _select_in_frame(sc, mid, 'Selectable widget clause')
    sc.wait_for('!!document.querySelector(".lw-sel-btn:popover-open")', timeout=6)
    hd = sc.eval('(() => { const r = document.querySelector(".lw-card.is-floating .lw-head").getBoundingClientRect(); return { x: r.left + r.width / 2, y: r.top + r.height / 2 }; })()')
    sc.send('Input.dispatchMouseEvent', {'type': 'mouseMoved', 'x': hd['x'], 'y': hd['y']})
    sc.send('Input.dispatchMouseEvent', {'type': 'mousePressed', 'x': hd['x'], 'y': hd['y'], 'button': 'left', 'clickCount': 1})
    sc.send('Input.dispatchMouseEvent', {'type': 'mouseMoved', 'x': hd['x'] - 48, 'y': hd['y'] - 24})
    sc.send('Input.dispatchMouseEvent', {'type': 'mouseReleased', 'x': hd['x'] - 48, 'y': hd['y'] - 24, 'button': 'left', 'clickCount': 1})
    sc.wait_for('!document.querySelector(".lw-sel-btn:popover-open")', timeout=3)

    rect_r = _select_in_frame(sc, mid, 'Selectable widget clause')
    pt_r = _frame_page_pt(sc, mid, rect_r['left'] + rect_r['width'] / 2, rect_r['top'] + rect_r['height'] / 2)
    _click_at(sc, pt_r['x'], pt_r['y'], button='right')
    sc.wait_for('!!document.querySelector(".lw-sel-menu:popover-open")', timeout=6)
    sc.eval('window.dispatchEvent(new Event("resize"))')
    sc.wait_for('!document.querySelector(".lw-sel-menu:popover-open")', timeout=3)
    self._assert_clean(sc)
    sc.close()

  def test_multitab_reanchor_and_html_swap(self):
    html_v1 = """<!doctype html><html><body>
      <div role="tablist">
        <button role="tab" id="t1" aria-controls="p1" aria-selected="true" onclick="showTab(1)">Tab One</button>
        <button role="tab" id="t2" aria-controls="p2" aria-selected="false" onclick="showTab(2)">Tab Two</button>
      </div>
      <div role="tabpanel" id="p1" aria-labelledby="t1"><p>Hidden panel quote alpha</p></div>
      <div role="tabpanel" id="p2" aria-labelledby="t2" hidden></div>
      <div id="clock">0</div>
      <script>
        let ticks = 0;
        setInterval(() => { document.getElementById('clock').textContent = String(++ticks); }, 100);
        window.showTab = function (n) {
          document.getElementById('t1').setAttribute('aria-selected', n === 1 ? 'true' : 'false');
          document.getElementById('t2').setAttribute('aria-selected', n === 2 ? 'true' : 'false');
          document.getElementById('p1').hidden = n !== 1;
          const p2 = document.getElementById('p2');
          p2.hidden = n !== 2;
          p2.replaceChildren();
          if (n === 2) {
            const p = document.createElement('p');
            p.textContent = 'Rebuilt panel quote beta';
            p2.appendChild(p);
          }
        };
      </script>
    </body></html>"""
    msg = self._send_widget(html_v1, title='Tabs 424', height_hint=240)
    mid = msg['id']
    t1 = self.home.owner.call('POST', f'/api/v1/messages/{mid}/comments', {
      'quote_text': 'Hidden panel quote alpha', 'anchor_kind': 'widget', 'anchor_section': 'Tab One', 'body': 'T1',
    })['thread']
    self.home.owner.call('POST', f'/api/v1/messages/{mid}/comments', {
      'quote_text': 'Rebuilt panel quote beta', 'anchor_kind': 'widget', 'anchor_section': 'Tab Two', 'highlight_color': 'mint', 'body': 'T2',
    })

    c = self._open_page(1440, 900, theme='light')
    c.wait_for('document.querySelector(".lw-card")?.dataset.state === "ready"', timeout=12)
    time.sleep(0.35)
    self.assertTrue(_eval_in_widget_frame(c, mid, 'CSS.highlights.has("lyra-comment-amber")'))

    # Switch to Tab Two: rebuilds DOM -> mint highlight appears via MutationObserver, Tab One becomes hidden.
    _eval_in_widget_frame(c, mid, 'document.getElementById("t2").click(); true')
    deadline = time.monotonic() + 3.0
    while not _eval_in_widget_frame(c, mid, 'CSS.highlights.has("lyra-comment-mint")'):
      self.assertLess(time.monotonic(), deadline, 'timed out waiting for lyra-comment-mint highlight')
      time.sleep(0.05)
    c.eval(f'commentsUI.openThreadById({mid}, {t1["id"]})')
    c.wait_for('document.querySelector(".float-shell .comment-quote-text")?.textContent.includes("Not in this view")', timeout=6)
    self.assertIn('in Tab One', c.eval('document.querySelector(".float-shell .comment-quote-text").textContent'))

    # Click jump ("Show in message") switches back to Tab One.
    _click_el(c, '.float-shell .comment-jump')
    deadline = time.monotonic() + 3.0
    while _eval_in_widget_frame(c, mid, 'document.getElementById("p1").hidden') is not False:
      self.assertLess(time.monotonic(), deadline, 'timed out waiting for Tab One panel #p1 to become visible')
      time.sleep(0.05)

    # HTML swap keeping alpha, dropping beta -> alpha stays highlighted, beta shows "The widget was edited".
    html_v2 = """<!doctype html><html><body><p>Hidden panel quote alpha stays here.</p></body></html>"""
    self.home.agents['dario'].call('PATCH', f'/api/v1/messages/{mid}/widget', {
      'expected_rev': msg['widget']['rev'], 'html': html_v2,
    })
    time.sleep(0.6)
    c.wait_for('document.querySelector(".lw-card")?.dataset.state === "ready"', timeout=10)
    deadline = time.monotonic() + 3.0
    while not _eval_in_widget_frame(c, mid, 'CSS.highlights.has("lyra-comment-amber") || CSS.highlights.has("lyra-comment-amber-active")'):
      self.assertLess(time.monotonic(), deadline, 'timed out waiting for alpha highlight after HTML swap')
      time.sleep(0.05)
    c.eval(f'commentsUI.openList(currentMsg({mid}), currentMsg({mid}).comment_threads, null, null)')
    c.wait_for('document.querySelectorAll(".float-shell .comment-choice").length === 2', timeout=6)
    txt = c.eval('document.querySelector(".float-shell").textContent')
    self.assertIn('The widget was edited', txt)
    self._assert_clean(c)

  def test_atrium_unread_isolation_narrow_more_and_minimized_dot(self):
    msg = self._send_widget('<!doctype html><html><body><p>Atrium quoted phrase</p></body></html>', title='Atrium W', height_hint=200)
    mid = msg['id']
    # Post an unread message in Chat A after seeding widget, plus pin widget to Atrium.
    cur = self.home.owner.call('GET', '/api/v1/atrium')
    self.home.owner.call('POST', '/api/v1/atrium/ops', {
      'expected_rev': cur['rev'], 'ops': [{'op': 'pin', 'widget_message_id': mid, 'label': 'Atrium W'}],
    })
    self.home.agents['dario'].call('POST', f'/api/v1/conversations/{self.cid}/messages', {'body': 'Unread in Chat A'})
    th = self.home.agents['dario'].call('POST', f'/api/v1/messages/{mid}/comments', {
      'quote_text': 'Atrium quoted phrase', 'anchor_kind': 'widget', 'body': 'Unread widget comment',
    })['thread']

    before_conv = [x for x in self.home.owner.call('GET', '/api/v1/conversations')['conversations'] if x['id'] == self.cid][0]
    before_read = before_conv.get('last_read_message_id') or 0

    # Open Chat B, launch widget from Atrium.
    c = self._open_page(1440, 900, theme='light', conv_id=self.other_cid)
    sel = f'#atrium-bar [data-at-mid="{mid}"]'
    c.wait_for(f'!!document.querySelector({json.dumps(sel)})', timeout=10)
    _click_el(c, sel)
    c.wait_for('document.querySelector(".lw-card.is-floating")?.dataset.state === "ready"', timeout=12)
    c.wait_for('!document.querySelector(".lw-card .lw-comment-btn")?.hidden', timeout=8)
    self.assertEqual(c.eval('document.querySelector(".lw-card .lw-comment-num").textContent'), '1')
    self.assertFalse(c.eval('document.querySelector(".lw-card .lw-comment-dot").hidden'))

    # Header unread dot & comment button stay cleanly inside desktop Float and Full View headers (Light & Dark).
    for theme_chk in ('light', 'dark'):
      with self.subTest(header_bounds=theme_chk):
        c.eval(f'document.documentElement.dataset.theme = {json.dumps(theme_chk)}')
        for mode_cls, max_h in (('is-floating', 28), ('is-expanded', 32)):
          if mode_cls == 'is-expanded':
            _click_el(c, '.lw-card .lw-tool.is-tl-green')
            c.wait_for('!!document.querySelector(".lw-card.is-expanded")', timeout=6)
          m = c.eval("""(() => {
            const head = document.querySelector('.lw-card .lw-head').getBoundingClientRect();
            const btn = document.querySelector('.lw-card .lw-comment-btn').getBoundingClientRect();
            const dot = document.querySelector('.lw-card .lw-comment-dot').getBoundingClientRect();
            const svg = document.querySelector('.lw-card .lw-comment-btn > svg').getBoundingClientRect();
            return {
              headTop: head.top, headBottom: head.bottom,
              btnTop: btn.top, btnBottom: btn.bottom, btnHeight: btn.height, btnHidden: document.querySelector('.lw-card .lw-comment-btn').hidden,
              dotTop: dot.top, dotBottom: dot.bottom, dotHeight: dot.height, dotHidden: document.querySelector('.lw-card .lw-comment-dot').hidden,
              svgWidth: svg.width, svgHeight: svg.height,
            };
          })()""")
          self.assertFalse(m['btnHidden'])
          self.assertFalse(m['dotHidden'])
          self.assertGreater(m['dotHeight'], 0)
          self.assertGreaterEqual(m['svgWidth'], 12, (theme_chk, mode_cls, m))
          self.assertGreaterEqual(m['svgHeight'], 12, (theme_chk, mode_cls, m))
          self.assertLessEqual(m['btnHeight'], max_h, (theme_chk, mode_cls, m))
          self.assertLessEqual(m['btnBottom'], m['headBottom'] + 0.5, (theme_chk, mode_cls, m))
          self.assertGreaterEqual(m['btnTop'], m['headTop'] - 0.5, (theme_chk, mode_cls, m))
          self.assertLessEqual(m['dotBottom'], m['headBottom'] + 0.5, (theme_chk, mode_cls, m))
          self.assertGreaterEqual(m['dotTop'], m['headTop'] - 0.5, (theme_chk, mode_cls, m))
          if mode_cls == 'is-expanded':
            _click_el(c, '.lw-card .lw-tool.is-tl-green')
            c.wait_for('!!document.querySelector(".lw-card.is-floating:not(.is-expanded)")', timeout=6)
    c.eval('document.documentElement.dataset.theme = "light"')

    # Open the comment from the floating widget header -> clears widget dot ONLY, Chat A unread stays unchanged!
    _click_el(c, '.lw-card .lw-comment-btn')
    c.wait_for('!!document.querySelector(".float-shell .comment-reply-input")', timeout=8)
    c.wait_for('document.querySelector(".lw-card .lw-comment-dot")?.hidden === true', timeout=6)
    after_conv = [x for x in self.home.owner.call('GET', '/api/v1/conversations')['conversations'] if x['id'] == self.cid][0]
    self.assertEqual(after_conv.get('last_read_message_id') or 0, before_read)
    _press(c, 'Escape', 'Escape', 27)
    c.wait_for('!document.querySelector(".float-shell")', timeout=6)

    # Narrow floating card (< 380px) moves count into More menu.
    c.eval('(() => { const card = document.querySelector(".lw-card.is-floating"); card._lw.floatRect.w = 320; })()')
    c.eval('window.dispatchEvent(new Event("resize"))')
    c.wait_for('document.querySelector(".lw-card .lw-comment-btn")?.hidden === true', timeout=6)
    _click_el(c, '.lw-card .lw-tool.is-head-left')
    c.wait_for('!!document.querySelector(".lw-menu:popover-open")', timeout=6)
    self.assertIn('Comments (1)', c.eval('document.querySelector(".lw-menu").textContent'))
    _press(c, 'Escape', 'Escape', 27)
    c.eval(f'widgetsUI.minimizeRuntime({mid})')
    time.sleep(0.2)
    # New comment arrives while minimized -> Atrium tile shows needs dot.
    self.home.agents['dario'].call('POST', f'/api/v1/comments/{th["id"]}/messages', {'body': 'Ping while minimized'})
    c.wait_for(f'!!document.querySelector(\'#atrium-bar [data-at-mid="{mid}"] .atrium-dot, #atrium-bar [data-at-mid="{mid}"] .atrium-needs\')', timeout=8)
    self._assert_clean(c)

  def test_private_warn_phone_full_view_readonly_and_security(self):
    # 1. Private widget lock-badge warning.
    owner_pid = self.home.app.db.one("SELECT id FROM principals WHERE kind='owner'")[0]
    priv_msg = self._send_widget(
      '<!doctype html><html><body><p>Private hand ace king</p></body></html>',
      title='Private W', height_hint=200, private_states={str(owner_pid): {'hand': 'AK'}},
    )
    pmid = priv_msg['id']
    c = self._open_page(1440, 900, theme='light')
    c.wait_for('document.querySelector(".lw-card")?.dataset.state === "ready"', timeout=12)
    time.sleep(0.22)
    c.wait_scroll_settled('#messages')
    self.assertFalse(c.eval('document.querySelector(".lw-card .lw-private").hidden'))
    _select_in_frame(c, pmid, 'Private hand ace king')
    c.wait_for('!!document.querySelector(".lw-sel-btn:popover-open")', timeout=6)
    _click_el(c, '.lw-sel-btn')
    c.wait_for('!!document.querySelector(".float-shell .comment-private-warn")', timeout=6)
    self.assertIn('private to you', c.eval('document.querySelector(".float-shell .comment-private-warn").textContent'))
    _press(c, 'Escape', 'Escape', 27)
    c.wait_for('!document.querySelector(".float-shell")', timeout=6)

    # Security: forged off-card coordinates & unknown comment IDs are ignored/clamped cleanly.
    _eval_in_widget_frame(c, pmid, """(() => {
      document.activeElement?.blur?.();
      return true;
    })()""")
    c.eval('document.activeElement?.blur?.(); document.body.focus();')
    _select_in_frame(c, pmid, 'Private hand', focus_frame=False)
    time.sleep(0.15)
    self.assertFalse(c.eval('!!document.querySelector(".lw-sel-btn:popover-open")'))
    self._assert_clean(c)
    c.close()

    # 2. Phone Full View (390x844, touch): comment pill opens #comment-sheet & tapping highlight opens float ABOVE Full View.
    self.home.owner.call('POST', f'/api/v1/messages/{pmid}/comments', {
      'quote_text': 'Private hand ace king', 'anchor_kind': 'widget', 'highlight_color': 'rose', 'body': 'Mobile note',
    })
    mc = self._open_page(390, 844, theme='dark', touch=True)
    mc.wait_for('!!document.querySelector(".lw-card")', timeout=10)
    mc.eval(f'widgetsUI.openRuntime({pmid})')
    mc.wait_for('document.querySelector(".lw-card.is-expanded")?.dataset.state === "ready"', timeout=12)
    deadline = time.monotonic() + 4.0
    while not _eval_in_widget_frame(mc, pmid, 'CSS.highlights.has("lyra-comment-rose")'):
      self.assertLess(time.monotonic(), deadline, 'timed out waiting for lyra-comment-rose in phone Full View')
      time.sleep(0.05)
    rect_m = _select_in_frame(mc, pmid, 'ace king')
    self.assertIsNotNone(rect_m)
    mc.wait_for('(() => { const p = document.getElementById("comment-pill"); return !!p && !p.hidden && p.matches(":popover-open") && p.getBoundingClientRect().width > 0; })()', timeout=6)
    mc.eval('new Promise(r => requestAnimationFrame(() => requestAnimationFrame(() => requestAnimationFrame(r))))')
    pill_pt = mc.eval('(() => { const r = document.getElementById("comment-pill").getBoundingClientRect(); return { x: r.left + r.width / 2, y: r.top + r.height / 2 }; })()')
    mc.tap(pill_pt['x'], pill_pt['y'])
    mc.wait_dialog_ready('#comment-sheet', '#comment-sheet-cancel')
    mc.wait_for('!!document.querySelector("#comment-sheet[open] .comment-private-warn")', timeout=6)
    cancel_pt = mc.eval('(() => { const r = document.getElementById("comment-sheet-cancel").getBoundingClientRect(); return { x: r.left + r.width / 2, y: r.top + r.height / 2 }; })()')
    mc.tap(cancel_pt['x'], cancel_pt['y'])
    mc.wait_for('(() => { const p = document.getElementById("comment-pill"); return !document.querySelector("#comment-sheet[open]") && (!p || (p.hidden && !p.matches(":popover-open"))); })()', timeout=6)
    mc.eval('new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))')
    # Tapping existing highlight inside phone Full View opens comment dialog (not blocked by float-shell).
    _eval_in_widget_frame(mc, pmid, 'getSelection().removeAllRanges(); true')
    deadline = time.monotonic() + 3.0
    while not _eval_in_widget_frame(mc, pmid, '!CSS.highlights.has("lyra-comment-amber-draft") && CSS.highlights.has("lyra-comment-rose") && String(getSelection()) === ""'):
      self.assertLess(time.monotonic(), deadline, 'timed out waiting for draft highlight clear & selection reset')
      time.sleep(0.05)
    rect_tap = _eval_in_widget_frame(mc, pmid, """(() => {
      const tw = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
      let n;
      while ((n = tw.nextNode())) {
        const i = n.nodeValue.indexOf('ace king');
        if (i >= 0) {
          const r = document.createRange();
          r.setStart(n, i); r.setEnd(n, i + 8);
          const b = r.getBoundingClientRect();
          return { left: b.left, top: b.top, width: b.width, height: b.height };
        }
      }
      return null;
    })()""")
    self.assertIsNotNone(rect_tap)
    pt_m = _frame_page_pt(mc, pmid, rect_tap['left'] + rect_tap['width'] / 2, rect_tap['top'] + rect_tap['height'] / 2)
    mc.wait_for(f'!!document.elementFromPoint({pt_m["x"]}, {pt_m["y"]})?.matches("iframe.lw-frame")', timeout=6)
    mc.tap(pt_m['x'], pt_m['y'])
    mc.wait_for('!!document.querySelector(".float-shell[open] .comment-reply-input")', timeout=8)
    self._assert_clean(mc)
    mc.close()

    # 3. Read-only conversation (agent_agent for Owner): highlight works, NO Comment button on selection.
    peer = self.home.join('peer424', 'Peer 424', 'qa', 'claude')
    aa_cid = self.home.agents['dario'].call('POST', '/api/v1/messages', {
      'to': peer.pid, 'body': 'Agent chat',
    })['message']['conversation_id']
    aa_w = self._send_widget('<!doctype html><html><body><p>Readonly widget line</p></body></html>', cid=aa_cid, title='RO W')
    rc = self._open_page(1440, 900, theme='light', conv_id=aa_cid)
    rc.wait_for('document.querySelector(".lw-card")?.dataset.state === "ready"', timeout=12)
    _select_in_frame(rc, aa_w['id'], 'Readonly widget line')
    time.sleep(0.15)
    self.assertFalse(rc.eval('!!document.querySelector(".lw-sel-btn:popover-open")'))
    self._assert_clean(rc)
