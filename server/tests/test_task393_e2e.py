"""Isolated headless Chromium E2E tests for Task #393:
Fix undeclared `port` ReferenceError deadlocking LyraWidget.act() on error in widgets.js.

Covers every branch in `async function act(W, m)` (server/lyra_server/static/widgets.js):
  1. Real HTTP 429 `widget_action_rate` (6th rapid action within 10s): cleanly rejects
     `LyraWidget.act()` with `rate_limited`, paints `W.problem`, clears pending lock,
     and allows subsequent actions to succeed without page reload.
  2. Real HTTP 409 `stale_rev`: cleanly rejects `LyraWidget.act()` with `stale_rev`,
     paints `W.problem`, triggers `refresh(W)` to catch up to the new rev, and allows
     the next action to succeed without page reload.
  3. Staged widget revoked error (`L3375`): posts `lw:act-result` (`code: 'revoked'`)
     on the active port BEFORE `closeRuntime()` closes `W.port` and removes the frame,
     with zero `ReferenceError`.
  4. Non-current staged replacement card (`L3376`): when an inline action catches a
     revoked error after the widget was staged as a new card, calls `refresh(cur)` with
     zero `ReferenceError`, plus hot-swap stale-port guard (`W.port === port`) ensures
     stale `lw:act-result` never crosses an iframe reload.
"""

import json
import os
from pathlib import Path
import sys
import time
import unittest

TESTS = Path(__file__).resolve().parent
for _p in (TESTS.parent, TESTS, TESTS / 'js'):
  if str(_p) not in sys.path:
    sys.path.insert(0, str(_p))

import qa_board as board  # noqa: E402
from cdp import Chrome  # noqa: E402


def _probe_html(frame_title, btn_label='Send Action'):
  return f"""<!doctype html>
<html>
<head><meta charset="utf-8"><title>{frame_title}</title></head>
<body style="margin:0;padding:12px;font:13px sans-serif">
  <button id="act-btn" type="button" style="padding:8px 14px">{btn_label}</button>
  <div id="rev">rev:0</div>
  <div id="status">idle</div>
  <script>
  (() => {{
    const LW = window.LyraWidget;
    const btn = document.getElementById('act-btn');
    const revEl = document.getElementById('rev');
    const stEl = document.getElementById('status');
    window.__acts = [];
    let seq = 0;
    const sync = (st) => {{
      if (!st) return;
      revEl.textContent = 'rev:' + st.rev + ':n=' + ((st.public && st.public.n) || 0);
    }};
    if (LW.state) sync(LW.state);
    LW.onState(sync);
    btn.addEventListener('click', () => {{
      const id = ++seq;
      stEl.textContent = 'sending:' + id;
      LW.act('ping', {{ seq: id }}, btn).then(
        (res) => {{
          window.__acts.push({{ id, ok: true, result: res }});
          stEl.textContent = 'ok:' + id + ':' + (res && res.action_id);
        }},
        (err) => {{
          window.__acts.push({{ id, ok: false, code: err && err.code, message: err && err.message }});
          stEl.textContent = 'err:' + id + ':' + (err && err.code);
        }}
      );
    }});
  }})();
  </script>
</body>
</html>"""


def _click_xy(c, x, y):
  c.send('Input.dispatchMouseEvent', {'type': 'mouseMoved', 'x': x, 'y': y, 'button': 'none', 'buttons': 0})
  c.send('Input.dispatchMouseEvent', {'type': 'mousePressed', 'x': x, 'y': y, 'button': 'left', 'buttons': 1, 'clickCount': 1})
  c.send('Input.dispatchMouseEvent', {'type': 'mouseReleased', 'x': x, 'y': y, 'button': 'left', 'buttons': 0, 'clickCount': 1})


def _frame_eval(c, frame_title, expr, timeout=8):
  """Evaluate JS inside the sandboxed OOPIF widget frame matching `document.title == frame_title`."""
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
        got = c._browser.send('Runtime.evaluate', {'expression': 'document.title', 'returnByValue': True}, session_id=sid)
      except Exception:
        sessions.pop(tid, None)
        continue
      if got.get('result', {}).get('value') == frame_title:
        got = c._browser.send(
          'Runtime.evaluate', {'expression': expr, 'returnByValue': True, 'awaitPromise': True}, session_id=sid,
        )
        if 'exceptionDetails' in got:
          raise AssertionError(got['exceptionDetails'])
        return got.get('result', {}).get('value')
    if time.monotonic() > deadline:
      raise AssertionError(f'no widget frame titled {frame_title!r}')
    time.sleep(0.1)


def _click_widget_btn(c, mid, frame_title, card_selector=None):
  sel = card_selector or f'.lw-card[data-widget-mid="{mid}"]'
  rect = c.eval(f'''(() => {{
    const card = document.querySelector({json.dumps(sel)});
    if (!card) return null;
    card.scrollIntoView({{ block: 'center' }});
    const fr = card.querySelector('iframe');
    return fr ? fr.getBoundingClientRect().toJSON() : null;
  }})()''')
  assert rect, f'iframe rect missing for {sel}'
  btn = _frame_eval(c, frame_title, '''(() => {
    const b = document.getElementById('act-btn');
    const r = b.getBoundingClientRect();
    return { x: r.left + r.width / 2, y: r.top + r.height / 2, disabled: b.disabled, busy: b.getAttribute('aria-busy') };
  })()''')
  assert btn, 'act-btn rect missing'
  _click_xy(c, rect['left'] + btn['x'], rect['top'] + btn['y'])
  return btn


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task393WidgetActErrorE2E(unittest.TestCase):
  def setUp(self):
    self.home = board.SeededBoard()
    self.addCleanup(self.home.close)
    self.home.seed()
    self.conv = self.home.task_conv

  def _send_widget(self, title, frame_title, btn_label='Send Action'):
    return self.home.agents['dario'].call('POST', f'/api/v1/conversations/{self.conv}/widgets', {
      'html': _probe_html(frame_title, btn_label=btn_label),
      'mode': 'live',
      'title': title,
      'summary': f'Summary for {title}.',
      'height_hint': 160,
      'public': {'n': 0},
    })['message']

  def _open_page(self):
    c = Chrome().open_page(1440, 900, mobile=False)
    self.addCleanup(c.close)
    c.send('Page.addScriptToEvaluateOnNewDocument', {'source': """
      window.__errs = [];
      window.__csp = [];
      window.addEventListener('error', (e) => window.__errs.push(String(e.message || e.error || e)));
      window.addEventListener('unhandledrejection', (e) => window.__errs.push(String(e.reason || e)));
      document.addEventListener('securitypolicyviolation', (e) => window.__csp.push(e.violatedDirective + ':' + e.blockedURI));
    """})
    name, _, value = self.home.owner.cookie.partition('=')
    c.send('Network.setCookie', {'name': name, 'value': value, 'domain': '127.0.0.1', 'path': '/'})
    c.navigate(self.home.base + '/')
    c.wait_for('!!S.board', timeout=12)
    c.eval(f'openConv({self.conv}, {{ user: true }}), true')
    return c

  def _wait_ready(self, c, mid, card_sel=None):
    sel = card_sel or f'.lw-card[data-widget-mid="{mid}"]'
    c.wait_for(f'document.querySelector({json.dumps(sel)})?.dataset.state === "ready"', timeout=12)
    time.sleep(0.15)

  def _ack_latest_action(self, mid, expected_rev, next_n):
    with self.home.app.db.read() as db:
      row = db.execute(
        "SELECT id FROM widget_actions WHERE widget_message_id=? AND status='pending' ORDER BY id DESC LIMIT 1",
        (mid,),
      ).fetchone()
    self.assertIsNotNone(row, f'expected pending action on widget {mid}')
    aid = int(row['id'])
    res = self.home.agents['dario'].call('PATCH', f'/api/v1/messages/{mid}/widget', {
      'expected_rev': expected_rev,
      'public': {'n': next_n},
      'ack_actions': [aid],
    })
    return aid, int(res['rev'])

  def test_429_widget_action_rate_rejects_paints_problem_and_recovers(self):
    ft = 'T393-RateLimit'
    msg = self._send_widget('Rate Limit Probe', ft)
    mid = msg['id']
    c = self._open_page()
    self._wait_ready(c, mid)

    # Send and ack 5 real actions inside the 10-second rate window.
    rev = 1
    for i in range(1, 6):
      _click_widget_btn(c, mid, ft)
      deadline = time.monotonic() + 8
      while time.monotonic() < deadline:
        st = _frame_eval(c, ft, 'document.getElementById("status").textContent')
        if st.startswith(f'ok:{i}:'):
          break
        time.sleep(0.05)
      self.assertTrue(st.startswith(f'ok:{i}:'), f'action {i} did not succeed: {st}')
      _, rev = self._ack_latest_action(mid, rev, i)
      deadline = time.monotonic() + 8
      while time.monotonic() < deadline:
        rv = _frame_eval(c, ft, 'document.getElementById("rev").textContent')
        if rv == f'rev:{rev}:n={i}':
          break
        time.sleep(0.05)
      self.assertEqual(rv, f'rev:{rev}:n={i}')

    # 6th click within 10s hits REAL server HTTP 429 widget_action_rate.
    _click_widget_btn(c, mid, ft)
    deadline = time.monotonic() + 8
    while time.monotonic() < deadline:
      st6 = _frame_eval(c, ft, 'document.getElementById("status").textContent')
      if st6.startswith('err:6:'):
        break
      time.sleep(0.05)
    self.assertEqual(st6, 'err:6:rate_limited', f'expected clean rate_limited rejection, got {st6}')

    # Host strip must paint W.problem with .error, and button must be re-enabled (no deadlock).
    strip = c.eval(f'''(() => {{
      const s = document.querySelector('.lw-card[data-widget-mid="{mid}"] .lw-strip');
      return s ? {{ cls: s.className, text: s.textContent }} : null;
    }})()''')
    self.assertIsNotNone(strip)
    self.assertIn('error', strip['cls'])
    self.assertIn('Too many actions. Wait a few seconds.', strip['text'])
    btn_after = _frame_eval(c, ft, '({ disabled: document.getElementById("act-btn").disabled, busy: document.getElementById("act-btn").getAttribute("aria-busy") })')
    self.assertFalse(btn_after['disabled'])
    self.assertIsNone(btn_after['busy'])

    # Age out the 5 actions in DB so the 10s rate window reopens, then click #7 WITHOUT reloading.
    with self.home.app.db.tx() as db:
      db.execute('UPDATE widget_actions SET created_at = created_at - 15 WHERE widget_message_id=?', (mid,))

    _click_widget_btn(c, mid, ft)
    deadline = time.monotonic() + 8
    while time.monotonic() < deadline:
      st7 = _frame_eval(c, ft, 'document.getElementById("status").textContent')
      if st7.startswith('ok:7:'):
        break
      time.sleep(0.05)
    self.assertTrue(st7.startswith('ok:7:'), f'subsequent action after 429 must succeed without reload, got {st7}')
    _, rev = self._ack_latest_action(mid, rev, 7)
    deadline = time.monotonic() + 8
    while time.monotonic() < deadline:
      rv7 = _frame_eval(c, ft, 'document.getElementById("rev").textContent')
      if rv7 == f'rev:{rev}:n=7':
        break
      time.sleep(0.05)
    self.assertEqual(rv7, f'rev:{rev}:n=7')
    self.assertEqual(c.eval('window.__errs'), [])
    self.assertEqual(c.eval('window.__csp'), [])

  def test_409_stale_rev_rejects_paints_problem_refreshes_and_recovers(self):
    ft = 'T393-StaleRev'
    msg = self._send_widget('Stale Rev Probe', ft)
    mid = msg['id']
    c = self._open_page()
    self._wait_ready(c, mid)

    # Bump server state to rev 2 while forcing the first POST /widget/actions to send stale expected_rev: 1.
    self.home.agents['dario'].call('PATCH', f'/api/v1/messages/{mid}/widget', {
      'expected_rev': 1,
      'public': {'n': 99},
    })
    c.eval(f'''(() => {{
      const orig = window.fetch;
      let fired = false;
      window.fetch = function(input, init) {{
        const url = typeof input === 'string' ? input : (input && input.url) || '';
        if (!fired && init && init.method === 'POST' && url.includes('/api/v1/messages/{mid}/widget/actions')) {{
          fired = true;
          const body = JSON.parse(init.body || '{{}}');
          body.expected_rev = 1;
          init = Object.assign({{}}, init, {{ body: JSON.stringify(body) }});
        }}
        return orig.call(this, input, init);
      }};
    }})()''')

    _click_widget_btn(c, mid, ft)
    deadline = time.monotonic() + 8
    while time.monotonic() < deadline:
      st1 = _frame_eval(c, ft, 'document.getElementById("status").textContent')
      if st1.startswith('err:1:'):
        break
      time.sleep(0.05)
    self.assertEqual(st1, 'err:1:stale_rev', f'expected stale_rev rejection, got {st1}')

    strip = c.eval(f'''(() => {{
      const s = document.querySelector('.lw-card[data-widget-mid="{mid}"] .lw-strip');
      return s ? {{ cls: s.className, text: s.textContent }} : null;
    }})()''')
    self.assertIn('error', strip['cls'])
    self.assertIn('The widget changed. Try again.', strip['text'])

    # Verify refresh(W) updated the frame state to rev 2 / n=99.
    deadline = time.monotonic() + 8
    while time.monotonic() < deadline:
      rv = _frame_eval(c, ft, 'document.getElementById("rev").textContent')
      if rv == 'rev:2:n=99':
        break
      time.sleep(0.05)
    self.assertEqual(rv, 'rev:2:n=99')

    # Clicking again without page reload must immediately succeed at rev 2.
    _click_widget_btn(c, mid, ft)
    deadline = time.monotonic() + 8
    while time.monotonic() < deadline:
      st2 = _frame_eval(c, ft, 'document.getElementById("status").textContent')
      if st2.startswith('ok:2:'):
        break
      time.sleep(0.05)
    self.assertTrue(st2.startswith('ok:2:'), f'recovery click after stale_rev failed: {st2}')
    self.assertEqual(c.eval('window.__errs'), [])
    self.assertEqual(c.eval('window.__csp'), [])

  def test_staged_revoked_rejects_before_teardown_and_non_current_refreshes(self):
    ft1 = 'T393-RevokedStaged'
    ft3 = 'T393-NonCurrentStaged'
    msg1 = self._send_widget('Revoked Staged Probe', ft1)
    mid1 = msg1['id']
    msg3 = self._send_widget('NonCurrent Staged Probe', ft3)
    mid3 = msg3['id']
    # Pin msg1 and msg3 to Atrium so we can launch them into #widget-stage (W.staged === true).
    self.home.owner.call('POST', '/api/v1/atrium/ops', {
      'expected_rev': 0,
      'ops': [
        {'op': 'pin', 'widget_message_id': mid1, 'label': 'RevokeProbe', 'icon_ref': 'auto', 'folder_id': None, 'before': None},
        {'op': 'pin', 'widget_message_id': mid3, 'label': 'ReplaceProbe', 'icon_ref': 'auto', 'folder_id': None, 'before': None},
      ],
    })
    c = self._open_page()
    c.wait_for(f'!!document.querySelector(\'#atrium-bar [data-at-mid="{mid1}"]\')', timeout=10)

    # Spy on MessagePort.prototype.postMessage and close() to verify exact ordering on staged revocation.
    c.eval('''(() => {
      window.__portEvents = [];
      const origPost = MessagePort.prototype.postMessage;
      const origClose = MessagePort.prototype.close;
      let nextPid = 0;
      const pidOf = (p) => (p.__t393Id || (p.__t393Id = ++nextPid));
      MessagePort.prototype.postMessage = function(msg, ...rest) {
        if (msg && msg.type === 'lw:act-result') {
          window.__portEvents.push({ kind: 'post', pid: pidOf(this), ok: msg.ok, code: msg.error && msg.error.code, id: msg.id });
        }
        return origPost.call(this, msg, ...rest);
      };
      MessagePort.prototype.close = function(...rest) {
        window.__portEvents.push({ kind: 'close', pid: pidOf(this) });
        return origClose.call(this, ...rest);
      };
    })()''')

    # 1. Stage mid1 into #widget-stage and return 403 not_member on POST /widget/actions (L3375).
    c.eval(f'document.querySelector(\'#atrium-bar [data-at-mid="{mid1}"]\').click(), true')
    staged_sel1 = f'#widget-stage .lw-card[data-widget-mid="{mid1}"]'
    self._wait_ready(c, mid1, card_sel=staged_sel1)

    c.eval(f'''(() => {{
      const orig = window.fetch;
      window.__origFetch = orig;
      window.fetch = function(input, init) {{
        const url = typeof input === 'string' ? input : (input && input.url) || '';
        if (init && init.method === 'POST' && url.includes('/api/v1/messages/{mid1}/widget/actions')) {{
          return Promise.resolve(new Response(JSON.stringify({{ error: 'not_member', message: 'Not a member' }}), {{
            status: 403,
            headers: {{ 'Content-Type': 'application/json' }},
          }}));
        }}
        return orig.call(this, input, init);
      }};
    }})()''')

    _click_widget_btn(c, mid1, ft1, card_selector=staged_sel1)
    c.wait_for(f'!document.querySelector({json.dumps(staged_sel1)})', timeout=8)
    events = c.eval('window.__portEvents')
    rev_idx = next((i for i, e in enumerate(events) if e['kind'] == 'post' and e['ok'] is False and e['code'] == 'revoked'), None)
    self.assertIsNotNone(rev_idx, f'expected revoked lw:act-result before teardown, got {events}')
    rev_pid = events[rev_idx]['pid']
    close_idx = next((i for i, e in enumerate(events) if e['kind'] == 'close' and e['pid'] == rev_pid), None)
    self.assertIsNotNone(close_idx, f'expected port.close() during closeRuntime teardown, got {events}')
    self.assertLess(rev_idx, close_idx, f'revoked lw:act-result must post BEFORE closeRuntime closes port: {events}')

    # 2. Non-current port on a staged card receiving revoked error after hot-swap (L3376).
    c.eval(f'document.querySelector(\'#atrium-bar [data-at-mid="{mid3}"]\').click(), true')
    staged_sel3 = f'#widget-stage .lw-card[data-widget-mid="{mid3}"]'
    self._wait_ready(c, mid3, card_sel=staged_sel3)
    ft3_v2 = 'T393-NonCurrentStagedV2'
    c.eval(f'''(() => {{
      const orig = window.__origFetch || window.fetch;
      window.__held3Resolve = null;
      window.__mid3Gets = 0;
      window.fetch = function(input, init) {{
        const url = typeof input === 'string' ? input : (input && input.url) || '';
        if (!window.__held3Fired && init && init.method === 'POST' && url.includes('/api/v1/messages/{mid3}/widget/actions')) {{
          window.__held3Fired = true;
          return new Promise((resolve) => {{ window.__held3Resolve = resolve; }});
        }}
        if ((!init || !init.method || init.method === 'GET') && url.endsWith('/api/v1/messages/{mid3}/widget')) {{
          window.__mid3Gets += 1;
        }}
        return orig.call(this, input, init);
      }};
    }})()''')

    _click_widget_btn(c, mid3, ft3, card_selector=staged_sel3)
    c.wait_for('typeof window.__held3Resolve === "function"', timeout=8)
    # Hot-swap staged mid3 while action is in flight -> W.port changes (W.port !== port), cur.staged stays true.
    self.home.agents['dario'].call('PATCH', f'/api/v1/messages/{mid3}/widget', {
      'expected_rev': 1,
      'html': _probe_html(ft3_v2, btn_label='Send Action S2'),
    })
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
      try:
        txt3 = _frame_eval(c, ft3_v2, 'document.getElementById("act-btn")?.textContent', timeout=1.5)
        if txt3 == 'Send Action S2':
          break
      except AssertionError:
        pass
      time.sleep(0.1)
    self.assertEqual(txt3, 'Send Action S2')
    gets_before = c.eval('window.__mid3Gets')
    c.eval('''(() => {
      window.__held3Resolve(new Response(JSON.stringify({ error: 'not_member', message: 'Not a member' }), {
        status: 403,
        headers: { 'Content-Type': 'application/json' },
      }));
    })()''')
    c.wait_for(f'window.__mid3Gets > {gets_before}', timeout=8)
    self.assertEqual(c.eval('window.__errs'), [])
    self.assertEqual(c.eval('window.__csp'), [])

  def test_hotswap_stale_port_guard_never_crosses_reloaded_iframe(self):
    ft2 = 'T393-HotSwapV1'
    ft2_v2 = 'T393-HotSwapV2'
    msg2 = self._send_widget('HotSwap Stale Port Probe', ft2)
    mid2 = msg2['id']
    c = self._open_page()
    self._wait_ready(c, mid2)

    c.eval(f'''(() => {{
      const orig = window.fetch;
      window.__portPosts = [];
      const origPost = MessagePort.prototype.postMessage;
      MessagePort.prototype.postMessage = function(msg, ...rest) {{
        if (msg && msg.type === 'lw:act-result') {{
          window.__portPosts.push({{ ok: msg.ok, code: msg.error && msg.error.code }});
        }}
        return origPost.call(this, msg, ...rest);
      }};
      window.__held2Resolve = null;
      window.fetch = function(input, init) {{
        const url = typeof input === 'string' ? input : (input && input.url) || '';
        if (!window.__held2Fired && init && init.method === 'POST' && url.includes('/api/v1/messages/{mid2}/widget/actions')) {{
          window.__held2Fired = true;
          return new Promise((resolve) => {{ window.__held2Resolve = resolve; }});
        }}
        return orig.call(this, input, init);
      }};
    }})()''')

    _click_widget_btn(c, mid2, ft2)
    c.wait_for('typeof window.__held2Resolve === "function"', timeout=8)
    self.home.agents['dario'].call('PATCH', f'/api/v1/messages/{mid2}/widget', {
      'expected_rev': 1,
      'html': _probe_html(ft2_v2, btn_label='Send Action V2'),
    })
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
      try:
        txt = _frame_eval(c, ft2_v2, 'document.getElementById("act-btn")?.textContent', timeout=1.5)
        if txt == 'Send Action V2':
          break
      except AssertionError:
        pass
      time.sleep(0.1)
    self.assertEqual(txt, 'Send Action V2')

    c.eval('''(() => {
      window.__held2Resolve(new Response(JSON.stringify({ error: 'stale_rev', message: 'Stale' }), {
        status: 409,
        headers: { 'Content-Type': 'application/json' },
      }));
    })()''')
    time.sleep(0.35)
    self.assertEqual(_frame_eval(c, ft2_v2, 'document.getElementById("status").textContent'), 'idle')
    self.assertEqual(c.eval('window.__portPosts'), [], 'stale reply must never post to reloaded iframe port')

    _click_widget_btn(c, mid2, ft2_v2)
    deadline = time.monotonic() + 8
    while time.monotonic() < deadline:
      st_v2 = _frame_eval(c, ft2_v2, 'document.getElementById("status").textContent')
      if st_v2.startswith('ok:1:'):
        break
      time.sleep(0.05)
    self.assertTrue(st_v2.startswith('ok:1:'), f'click on reloaded V2 widget failed: {st_v2}')
    self.assertEqual(c.eval('window.__errs'), [])
    self.assertEqual(c.eval('window.__csp'), [])


if __name__ == '__main__':
  unittest.main()
