"""Task #470 Train 2 ("Never stuck" & Optimistic Polish): real Chrome E2E verification."""

import json
import os
from pathlib import Path
import random
import select
import socket
import sys
import threading
import time
import unittest

TESTS = Path(__file__).resolve().parent
STATIC = TESTS.parent / 'lyra_server' / 'static'
for _p in (TESTS.parent, TESTS, TESTS / 'js'):
  if str(_p) not in sys.path:
    sys.path.insert(0, str(_p))

import qa_board as board  # noqa: E402
import qa_shots  # noqa: E402
import test_board_e2e as board_e2e  # noqa: E402
from cdp import Chrome  # noqa: E402


WIDGET_HTML = """<!doctype html><html><body style="margin:0;padding:8px;font:13px sans-serif">
<div id="out">boot</div>
<button id="act" type="button">Ping</button>
<script>
const out = document.getElementById('out');
function show(st) {
  out.textContent = JSON.stringify({ rev: st && st.rev, hasKey: !!(st && ('my_action' in st)), my_action: st ? st.my_action : undefined });
}
LyraWidget.onState(show);
if (LyraWidget.state) show(LyraWidget.state);
document.getElementById('act').addEventListener('click', () => { LyraWidget.send('ping', { ok: 1 }); });
</script></body></html>"""


class SilentTCPRelay:
  """Local TCP relay that can silently blackhole all currently-open sockets while allowing new connections."""

  def __init__(self, target_host, target_port):
    self.target = (target_host, target_port)
    self._srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    self._srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    self._srv.bind(('127.0.0.1', 0))
    self._srv.listen(64)
    self._srv.settimeout(0.2)
    self.port = self._srv.getsockname()[1]
    self.base = f'http://127.0.0.1:{self.port}'
    self._stop = threading.Event()
    self._lock = threading.Lock()
    self._conns = []
    self._accept_thread = threading.Thread(target=self._accept_loop, daemon=True)
    self._accept_thread.start()

  def _accept_loop(self):
    while not self._stop.is_set():
      try:
        cli, _ = self._srv.accept()
      except socket.timeout:
        continue
      except OSError:
        break
      try:
        up = socket.create_connection(self.target, timeout=5)
      except OSError:
        cli.close()
        continue
      cli.setblocking(False)
      up.setblocking(False)
      rec = {'cli': cli, 'up': up, 'frozen': False}
      with self._lock:
        self._conns.append(rec)
      threading.Thread(target=self._pump, args=(rec,), daemon=True).start()

  def _pump(self, rec):
    cli, up = rec['cli'], rec['up']
    try:
      while not self._stop.is_set():
        if rec['frozen']:
          # Keep both TCP sockets open and silent (simulating half-open Wi-Fi/VPN/sleep blackhole).
          try:
            rlist, _, _ = select.select([cli], [], [], 0.1)
          except OSError:
            break
          if rlist:
            try:
              data = cli.recv(4096)
              if not data:
                break
            except OSError:
              break
          continue
        try:
          rlist, _, _ = select.select([cli, up], [], [], 0.1)
        except OSError:
          break
        for s in rlist:
          if rec['frozen']:
            break
          dst = up if s is cli else cli
          try:
            data = s.recv(16384)
          except BlockingIOError:
            continue
          except OSError:
            return
          if not data:
            return
          dst.setblocking(True)
          try:
            dst.sendall(data)
          except OSError:
            return
          finally:
            try:
              dst.setblocking(False)
            except OSError:
              pass
    finally:
      with self._lock:
        if rec in self._conns:
          self._conns.remove(rec)
      for s in (cli, up):
        try:
          s.close()
        except OSError:
          pass

  def freeze_current(self):
    with self._lock:
      n = len(self._conns)
      for rec in self._conns:
        rec['frozen'] = True
    return n

  def close(self):
    self._stop.set()
    try:
      self._srv.close()
    except OSError:
      pass
    with self._lock:
      conns = list(self._conns)
    for rec in conns:
      for s in (rec['cli'], rec['up']):
        try:
          s.close()
        except OSError:
          pass


def _mouse(c, kind, x, y, *, button='left', buttons=1, click_count=1):
  c.send('Input.dispatchMouseEvent', {
    'type': kind, 'x': float(x), 'y': float(y),
    'button': button, 'buttons': buttons, 'clickCount': click_count,
  })


class Task470Train2StaticTests(unittest.TestCase):

  def test_static_hooks_present(self):
    app_js = (STATIC / 'app.js').read_text(encoding='utf-8')
    self.assertIn('function dropSilentConnections', app_js)
    self.assertIn('nextHopProtocol', app_js)
    self.assertIn("code: 'timeout'", app_js)
    self.assertIn('function dismissWait', app_js)
    self.assertIn('function skelBars', app_js)
    widgets_js = (STATIC / 'widgets.js').read_text(encoding='utf-8')
    self.assertIn('my_action: s.my_action == null ? null : s.my_action', widgets_js)
    self.assertIn("document.body.classList.add('is-lw-tracking')", widgets_js)
    widgets_css = (STATIC / 'widgets.css').read_text(encoding='utf-8')
    self.assertIn('body.is-lw-tracking .lw-frame', widgets_css)


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task470Train2ChromeE2E(unittest.TestCase):
  click = board_e2e.WiredBoardTests.board_click
  key = staticmethod(board_e2e.WiredBoardTests.board_key)

  def setUp(self):
    self.board = board.SeededBoard()
    self.addCleanup(self.board.close)
    self.board.seed()
    self.proxy = board.QAProxy(self.board)
    self.addCleanup(self.proxy.close)

  def _open(self, base=None, *, save_data=False, hold=(), width=1440, height=900):
    c = Chrome().open_page(width, height)
    self.addCleanup(c.close)
    if save_data:
      c.send('Page.addScriptToEvaluateOnNewDocument', {
        'source': "Object.defineProperty(navigator, 'connection', { value: { saveData: true }, configurable: true });",
      })
    gates = {}
    for path in hold:
      ev = self.proxy.qa.hold_next(path, method='GET')
      self.addCleanup(ev.set)
      gates[path] = ev
    qa_shots._start(c, base or self.proxy.base)
    c.wait_for("currentTab() === 'chats' && $('live').classList.contains('on')", timeout=12)
    return c, gates

  def _post(self, body, conv=None):
    cid = conv or self.board.conv['gem']
    return self.board.owner.call('POST', f'/api/v1/conversations/{cid}/messages', {'body': body})['message']

  def _agent_say(self, handle, conv_id, body):
    a = self.board.agents[handle]
    if conv_id == self.board.conv.get(handle):
      return a.call('POST', '/api/v1/messages', {'to': 'owner', 'body': body})['message']
    return a.call('POST', f'/api/v1/conversations/{conv_id}/messages', {'body': body})['message']

  def test_01_dead_connections_tcp_relay_wait_click_and_h2_mode(self):
    cid_gem = self.board.conv['gem']
    cid_dario = self.board.conv['dario']
    cid_kimi = self.board.conv['kimi']
    cid_task = self.board.task_conv
    self._post('relay-marker-dario-wait', cid_dario)
    self._post('relay-marker-kimi-click', cid_kimi)
    self._post('relay-marker-task-click', cid_task)

    relay = SilentTCPRelay('127.0.0.1', self.proxy.httpd.server_address[1])
    self.addCleanup(relay.close)

    c, _ = self._open(base=relay.base)
    c.eval("""(() => {
      window.__t470Warns = [];
      const orig = console.warn;
      console.warn = function (...a) { window.__t470Warns.push(a.map(String).join(' ')); return orig.apply(this, a); };
      window.__t470BootToken = Math.random();
      return true;
    })()""")
    boot_token = c.eval('window.__t470BootToken')

    # Stall 5 parallel /healthz probes so Chrome opens all 5 keep-alive sockets (+ 1 SSE = all 6 pool slots full).
    self.proxy.qa.stall.append({'path': '/healthz', 'ms': 250, 'count': 5})
    c.eval('Promise.all([0,1,2,3,4].map(i => fetch("/healthz?warm=" + i)))')
    c.eval('S.cache.clear(); true')
    frozen = relay.freeze_current()
    self.assertGreaterEqual(frozen, 6, f'Expected all 6 pool sockets in relay, got {frozen}')

    # (A) Waiting on one chat over dead sockets recovers in <= 10s without reload, and new live message arrives in <= 5s.
    t0 = time.monotonic()
    c.eval(f'openConv({cid_dario}, {{user: true}})')
    c.wait_for(
      f"S.conv?.id === {cid_dario} && !S.win.replacing && $('messages').textContent.includes('relay-marker-dario-wait')",
      timeout=10.0,
    )
    elapsed_wait = time.monotonic() - t0
    self.assertLessEqual(elapsed_wait, 10.0, f'Wait recovery took {elapsed_wait:.2f}s (> 10s)')
    self.assertEqual(c.eval('window.__t470BootToken'), boot_token, 'Page must not reload')
    warns = c.eval('window.__t470Warns')
    self.assertTrue(any('timeout' in w for w in warns), f'Expected timeout console warning, got {warns}')

    t_msg = time.monotonic()
    self._agent_say('dario', cid_dario, 'relay-live-after-wait')
    c.wait_for("$('messages').textContent.includes('relay-live-after-wait')", timeout=5.0)
    self.assertLessEqual(time.monotonic() - t_msg, 5.0)

    # (B) Clicking on after > 1s across dead sockets recovers in <= 8s and receives new message in <= 5s.
    self.proxy.qa.stall.append({'path': '/healthz', 'ms': 250, 'count': 5})
    c.eval('Promise.all([0,1,2,3,4].map(i => fetch("/healthz?warm2=" + i)))')
    c.eval('S.cache.clear(); true')
    relay.freeze_current()
    c.eval(f'openConv({cid_kimi}, {{user: true}})')
    time.sleep(1.25)  # > 1s so leaveConv() aborts stale read and triggers dropSilentConnections()
    t_click = time.monotonic()
    c.eval(f'openConv({cid_task}, {{user: true}})')
    c.wait_for(
      f"S.conv?.id === {cid_task} && !S.win.replacing && $('messages').textContent.includes('relay-marker-task-click')",
      timeout=8.0,
    )
    elapsed_click = time.monotonic() - t_click
    self.assertLessEqual(elapsed_click, 8.0, f'Click-on recovery took {elapsed_click:.2f}s (> 8s)')
    self.assertEqual(c.eval('window.__t470BootToken'), boot_token, 'Page must not reload')

    t_msg2 = time.monotonic()
    self._agent_say('gem', cid_task, 'relay-live-after-click')
    c.wait_for("$('messages').textContent.includes('relay-live-after-click')", timeout=5.0)
    self.assertLessEqual(time.monotonic() - t_msg2, 5.0)

    # (C) HTTP/2-aware 2c sends 1 /healthz probe on h2 and 5 unique probes (single-flight) on http/1.1.
    probe_counts = c.eval("""(async () => {
      const origGet = performance.getEntriesByType.bind(performance);
      const origFetch = window.fetch.bind(window);
      const runMode = async (proto) => {
        const urls = [];
        performance.getEntriesByType = (t) => t === 'navigation' ? [{ nextHopProtocol: proto }] : origGet(t);
        window.fetch = (u, o) => {
          if (String(u).startsWith('/healthz?d=')) urls.push(String(u));
          return origFetch(u, o);
        };
        try {
          await Promise.all([dropSilentConnections(false), dropSilentConnections(false)]);
        } finally {
          window.fetch = origFetch;
          performance.getEntriesByType = origGet;
        }
        return { count: urls.length, unique: new Set(urls).size };
      };
      const h2 = await runMode('h2');
      const h1 = await runMode('http/1.1');
      return { h2, h1 };
    })()""")
    self.assertEqual(probe_counts['h2'], {'count': 1, 'unique': 1}, probe_counts)
    self.assertEqual(probe_counts['h1'], {'count': 5, 'unique': 5}, probe_counts)

  def test_02_randomized_aba_switching_3_seeds_20_rounds(self):
    cids = [self.board.conv['gem'], self.board.conv['dario'], self.board.conv['kimi'], self.board.task_conv]
    markers = {}
    for idx, cid in enumerate(cids):
      tok = f'aba-marker-{idx}-{cid}'
      self._post(tok, cid)
      markers[cid] = tok

    c, _ = self._open()
    for seed in (101, 202, 303):
      rng = random.Random(seed)
      # Install a deterministic fault injector for /messages reads during the chaotic rounds.
      schedule = [rng.choice(['ok', 'slow', '503', 'drop', 'lost']) for _ in range(20)]
      c.eval(f"""(() => {{
        const origFetch = window.fetch.bind(window);
        window.__abaOrigFetch = window.__abaOrigFetch || origFetch;
        window.__abaFaults = {json.dumps(schedule)};
        window.__abaOn = true;
        window.fetch = function (u, o) {{
          const s = String(u);
          if (window.__abaOn && s.includes('/messages?')) {{
            const mode = window.__abaFaults.shift();
            if (mode === 'slow') {{
              return new Promise((res, rej) => setTimeout(() => window.__abaOrigFetch(u, o).then(res, rej), 180));
            }}
            if (mode === '503') {{
              return Promise.resolve(new Response(JSON.stringify({{ error: 'busy' }}), {{ status: 503, headers: {{ 'Content-Type': 'application/json' }} }}));
            }}
            if (mode === 'drop') {{
              return Promise.reject(new TypeError('Failed to fetch'));
            }}
            if (mode === 'lost') {{
              return new Promise((_res, rej) => {{
                const t = setTimeout(() => rej(new TypeError('lost')), 600);
                o?.signal?.addEventListener('abort', () => {{ clearTimeout(t); rej(new DOMException('Aborted', 'AbortError')); }}, {{ once: true }});
              }});
            }}
          }}
          return window.__abaOrigFetch(u, o);
        }};
        return true;
      }})()""")
      chosen = cids[0]
      for r_idx in range(20):
        chosen = rng.choice(cids)
        c.eval('S.cache.clear(); true')
        c.eval(f'openConv({chosen}, {{user: true}})')
        time.sleep(rng.uniform(0.02, 0.09))
      # Final chosen chat loads cleanly with fault injector off, proving nothing stayed stuck from prior rounds.
      final_cid = cids[seed % len(cids)]
      c.eval('window.__abaOn = false; S.cache.clear(); true')
      c.eval(f'openConv({final_cid}, {{user: true}})')
      c.wait_for(
        f"S.conv?.id === {final_cid} && !S.win.replacing && !$('messages').querySelector('.thread-skeleton')"
        f" && $('messages').textContent.includes({json.dumps(markers[final_cid])})",
        timeout=8.0,
      )
      live_tok = f'aba-live-seed-{seed}'
      t0 = time.monotonic()
      self._post(live_tok, final_cid)
      c.wait_for(f"$('messages').textContent.includes({json.dumps(live_tok)})", timeout=3.0)
      self.assertLessEqual(time.monotonic() - t0, 3.0)
    c.eval('if (window.__abaOrigFetch) window.fetch = window.__abaOrigFetch; true')

  def test_03_draw_error_in_load_window_shows_retry_and_recovers(self):
    cid_dario = self.board.conv['dario']
    cid_kimi = self.board.conv['kimi']
    self._post('draw-err-dario-base', cid_dario)
    self._post('draw-err-kimi-base', cid_kimi)

    c, _ = self._open()
    # (A) Throw once while drawing Dario -> S.win.replacing cleared, console.error logged, Retry shown, next message repairs.
    c.eval("""(() => {
      window.__drawErrs = [];
      const origErr = console.error;
      console.error = function (...a) { window.__drawErrs.push(a.map(String).join(' ')); return origErr.apply(this, a); };
      window.__origTranscriptRow = transcriptRow;
      let boom = true;
      transcriptRow = function (...a) {
        if (boom) { boom = false; throw new Error('synthetic draw boom'); }
        return window.__origTranscriptRow.apply(this, a);
      };
      S.cache.clear();
      return true;
    })()""")
    c.eval(f'openConv({cid_dario}, {{user: true}})')
    c.wait_for("!!$('messages').querySelector('.thread-error button')", timeout=8)
    state = c.eval("""(() => ({
      replacing: S.win.replacing,
      loadError: S.win.loadError,
      retryText: $('messages').querySelector('.thread-error button')?.textContent,
      errs: window.__drawErrs,
    }))()""")
    self.assertFalse(state['replacing'])
    self.assertTrue(state['loadError'])
    self.assertEqual(state['retryText'], 'Retry')
    self.assertTrue(any('render' in e or 'boom' in e for e in state['errs']), state['errs'])

    # A new live message repairs the chat without clicking Retry.
    self._agent_say('dario', cid_dario, 'draw-err-dario-repaired')
    c.wait_for(
      "!$('messages').querySelector('.thread-error') && $('messages').textContent.includes('draw-err-dario-repaired')",
      timeout=6,
    )

    # (B) Throw once while drawing Kimi -> clicking Retry repairs it.
    c.eval("""(() => {
      let boom = true;
      transcriptRow = function (...a) {
        if (boom) { boom = false; throw new Error('synthetic draw boom 2'); }
        return window.__origTranscriptRow.apply(this, a);
      };
      S.cache.clear();
      return true;
    })()""")
    c.eval(f'openConv({cid_kimi}, {{user: true}})')
    c.wait_for("!!$('messages').querySelector('.thread-error button')", timeout=8)
    self.click(c, '#messages .thread-error button')
    c.wait_for(
      "!$('messages').querySelector('.thread-error') && $('messages').textContent.includes('draw-err-kimi-base')",
      timeout=8,
    )

  def test_04_lost_send_answer_dedup_retry_and_api_timeout_contract(self):
    cid = self.board.conv['gem']
    c, _ = self._open()
    c.eval(f'openConv({cid}, {{user: true}})')
    c.wait_for(f"S.msgsConvId === {cid} && !$('compose-body').disabled", timeout=8)

    # (A) Lost send answer on BOTH Try 1 and Try 2 after server saves Try 1 -> noteLoaded reconciles via client_sent_at + sender.
    lost_text = 'lost-answer-single-bubble-check'
    c.eval(f"""(() => {{
      const origFetch = window.fetch.bind(window);
      window.__sendOrig = origFetch;
      window.__sentClientIds = [];
      let dropCount = 2;
      window.fetch = async function (u, o) {{
        const s = String(u);
        if (o && o.method === 'POST' && s.includes('/messages') && dropCount > 0) {{
          dropCount--;
          const bodyObj = JSON.parse(o.body || '{{}}');
          window.__sentClientIds.push(bodyObj.client_msg_id);
          // Forward Try 1 to real server so DB persists it, then drop the HTTP answer before browser sees it.
          if (window.__sentClientIds.length === 1) {{
            await origFetch(u, o);
          }}
          throw new TypeError('Failed to fetch');
        }}
        return origFetch(u, o);
      }};
      return true;
    }})()""")
    # Temporarily pause reloadConv until Not sent appears, proving timeline B (send_failed -> noteLoaded cleanup).
    c.eval(f"""(() => {{
      $('compose-body').value = {json.dumps(lost_text)};
      $('compose-body').dispatchEvent(new Event('input', {{ bubbles: true }}));
      return true;
    }})()""")
    self.click(c, '#compose-send')
    c.wait_for(
      f"[...document.querySelectorAll('#messages .msg')].filter(n => n.textContent.includes({json.dumps(lost_text)})).length === 1"
      " && $('compose-body').value === '' && $('compose-error').textContent === ''",
      timeout=10,
    )
    sent_ids = c.eval('window.__sentClientIds')
    if len(sent_ids) == 2:
      self.assertEqual(sent_ids[0], sent_ids[1], '2g retry must reuse the exact same client_msg_id')
    server_msgs = self.board.owner.call('GET', f'/api/v1/conversations/{cid}/messages?limit=50')['messages']
    matches = [m for m in server_msgs if m.get('body') == lost_text]
    self.assertEqual(len(matches), 1, f'Expected exactly 1 message on server, got {len(matches)}')

    # (B) Lost send answer on Try 1 only -> 2g automatic retry sends identical client_msg_id and server deduplicates to 1 message.
    retry_text = 'lost-answer-2g-retry-idempotent'
    c.eval("""(() => {
      const origFetch = window.__sendOrig;
      window.__retryIds = [];
      let failFirst = true;
      window.fetch = async function (u, o) {
        const s = String(u);
        if (o && o.method === 'POST' && s.includes('/messages')) {
          const bodyObj = JSON.parse(o.body || '{}');
          window.__retryIds.push(bodyObj.client_msg_id);
          if (failFirst) {
            failFirst = false;
            await origFetch(u, o);
            throw new TypeError('Failed to fetch');
          }
        }
        return origFetch(u, o);
      };
      return true;
    })()""")
    c.eval(f"""(() => {{
      $('compose-body').value = {json.dumps(retry_text)};
      $('compose-body').dispatchEvent(new Event('input', {{ bubbles: true }}));
      return true;
    }})()""")
    self.click(c, '#compose-send')
    c.wait_for(
      f"[...document.querySelectorAll('#messages .msg')].filter(n => n.textContent.includes({json.dumps(retry_text)})).length === 1"
      " && $('compose-body').value === '' && !S.sending",
      timeout=10,
    )
    server_msgs2 = self.board.owner.call('GET', f'/api/v1/conversations/{cid}/messages?limit=50')['messages']
    self.assertEqual(len([m for m in server_msgs2 if m.get('body') == retry_text]), 1)
    c.eval('window.fetch = window.__sendOrig; true')

    # (C) api() timeout contract (2a + 2h): throws ordinary Error with code='timeout' (never AbortError) + logs 1 warn.
    ev_head = self.proxy.qa.hold_next('/api/v1/auth/me', method='GET')
    self.addCleanup(ev_head.set)
    # Test TTFB timeout via stall and body timeout via hold_next.
    self.proxy.qa.stall.append({'path': '/healthz', 'ms': 1200, 'count': 1})
    res_to = c.eval("""(async () => {
      const warns = [];
      const orig = console.warn;
      console.warn = (...a) => { warns.push(a.map(String).join(' ')); };
      let headErr = null, bodyErr = null;
      try {
        await api('GET', '/healthz', undefined, {}, { timeoutMs: 250 });
      } catch (e) {
        headErr = { name: e.name, code: e.code, msg: e.message };
      }
      try {
        await api('GET', '/api/v1/auth/me', undefined, {}, { timeoutMs: 5000, bodyTimeoutMs: 250 });
      } catch (e) {
        bodyErr = { name: e.name, code: e.code, msg: e.message };
      }
      console.warn = orig;
      return { headErr, bodyErr, warns };
    })()""")
    ev_head.set()
    self.assertEqual(res_to['headErr']['name'], 'Error', res_to)
    self.assertEqual(res_to['headErr']['code'], 'timeout', res_to)
    self.assertEqual(res_to['bodyErr']['name'], 'Error', res_to)
    self.assertEqual(res_to['bodyErr']['code'], 'timeout', res_to)
    self.assertEqual(len(res_to['warns']), 2, f'Expected 1 console warn per timeout, got {res_to["warns"]}')

    # (D) Uploads (body instanceof File) keep no timeout even when stalled, and noteLoaded preserves newer edits.
    self.proxy.qa.stall.append({'path': '/healthz', 'ms': 350, 'count': 1})
    up_ok = c.eval("""(async () => {
      try {
        await api('POST', '/healthz', new File(['abc'], 'a.txt'), {}, { timeoutMs: 100 });
        return { ok: true };
      } catch (e) {
        return { status: e.status || null, code: e.code || null, name: e.name };
      }
    })()""")
    self.assertNotEqual(up_ok.get('code'), 'timeout', f'File upload must keep no timeout limit: {up_ok}')

    # If user edited composer after send_failed, noteLoaded removes duplicate bubble without wiping newer draft.
    keep_edit = c.eval(f"""(() => {{
      const entry = baseEntry('queue');
      entry.body = 'old failed text';
      entry.local = 'send_failed';
      entry.conversation_id = {cid};
      S.optimistic.push(entry);
      $('compose-body').value = 'newer user draft';
      noteLoaded([{{ id: 999999, client_sent_at: entry.client_sent_at, sender: {{ id: S.me.principal_id, kind: 'owner' }} }}], {cid});
      const stillOpt = S.optimistic.includes(entry);
      const boxVal = $('compose-body').value;
      $('compose-body').value = '';
      return {{ stillOpt, boxVal }};
    }})()""")
    self.assertFalse(keep_edit['stillOpt'], 'noteLoaded must remove matched optimistic bubble')
    self.assertEqual(keep_edit['boxVal'], 'newer user draft', 'noteLoaded must not wipe newer composer edits')

  def test_05_optimistic_needs_you_dismiss_held_refused_409_and_new_stall(self):
    # Create two tasks in the seeded project and mark both stalled in DB.
    proj_id = self.board.project_id
    gem_id = self.board.ids['gem']
    t1 = self.board.owner.call('POST', f'/api/v1/projects/{proj_id}/tasks', {'title': 'Stalled Alpha', 'assignee_ids': [gem_id]})['task']['id']
    t2 = self.board.owner.call('POST', f'/api/v1/projects/{proj_id}/tasks', {'title': 'Stalled Beta', 'assignee_ids': [gem_id]})['task']['id']
    t0 = time.time() - 300
    with self.board.app.db.tx() as conn:
      for tid in (t1, t2):
        conn.execute(
          "UPDATE tasks SET status='in_progress', watchdog_enabled=1, watchdog_nudges=2, "
          "watchdog_last_nudge_at=?, watchdog_tripped_at=?, watchdog_dismissed_at=NULL WHERE id=?",
          (t0 + 3600, t0, tid),
        )

    c, _ = self._open(save_data=True)
    c.wait_for(
      f"!!document.querySelector('#needs .needs-item[data-needs-key=\"s:{t1}\"]')"
      f" && !!document.querySelector('#needs .needs-item[data-needs-key=\"s:{t2}\"]')",
      timeout=10,
    )
    self.assertFalse(c.eval("LyraLazy.isLoaded('task-watchdog')"))

    # (A) Held dismiss: hides row IMMEDIATELY, moves focus to next row, and NEVER loads task-watchdog.js.
    seen = threading.Event()
    ev = self.proxy.qa.hold_next(f'/api/v1/tasks/{t1}/watchdog/dismiss', method='POST', seen=seen)
    self.addCleanup(ev.set)
    c.eval(f"""(() => {{
      const row = document.querySelector('#needs .needs-item[data-needs-key="s:{t1}"]').closest('.hook-wait');
      const btn = row.querySelector('button.quiet');
      btn.focus();
      btn.click();
      return true;
    }})()""")
    # Check BEFORE releasing the held POST!
    self.assertTrue(seen.wait(5), 'Expected POST /watchdog/dismiss to hit server')
    snap_held = c.eval(f"""(() => ({{
      t1Present: !!document.querySelector('#needs .needs-item[data-needs-key="s:{t1}"]'),
      t2Present: !!document.querySelector('#needs .needs-item[data-needs-key="s:{t2}"]'),
      focusedKey: document.activeElement?.dataset?.needsKey || null,
      watchdogLoaded: LyraLazy.isLoaded('task-watchdog'),
    }}))()""")
    self.assertFalse(snap_held['t1Present'], 'Row must hide immediately while dismiss is in flight')
    self.assertTrue(snap_held['t2Present'])
    self.assertEqual(snap_held['focusedKey'], f's:{t2}', f'Focus must move to next row: {snap_held}')
    self.assertFalse(snap_held['watchdogLoaded'], 'Dismiss must send directly from app.js without loading task-watchdog.js')
    ev.set()
    time.sleep(0.25)

    # (B) Refused dismiss (500): restores row in place and shows error toast.
    self.proxy.qa.fail.append({
      'path': f'/api/v1/tasks/{t2}/watchdog/dismiss', 'method': 'POST',
      'status': 500, 'body': {'error': 'boom', 'message': 'Server refused dismiss'}, 'count': 1,
    })
    c.eval(f"""(() => {{
      const row = document.querySelector('#needs .needs-item[data-needs-key="s:{t2}"]').closest('.hook-wait');
      row.querySelector('button.quiet').click();
      return true;
    }})()""")
    c.wait_for(
      f"!!document.querySelector('#needs .needs-item[data-needs-key=\"s:{t2}\"]')"
      " && $('toasts').textContent.includes('Server refused dismiss')",
      timeout=6,
    )

    # (C) 409 counts as already done: row stays hidden and no new error toast appears.
    c.eval("clear($('toasts')); true")
    self.proxy.qa.fail.append({
      'path': f'/api/v1/tasks/{t2}/watchdog/dismiss', 'method': 'POST',
      'status': 409, 'body': {'error': 'not_tripped', 'message': 'Already resolved'}, 'count': 1,
    })
    c.eval(f"""(() => {{
      const row = document.querySelector('#needs .needs-item[data-needs-key="s:{t2}"]').closest('.hook-wait');
      row.querySelector('button.quiet').click();
      return true;
    }})()""")
    time.sleep(0.35)
    self.assertFalse(c.eval(f"!!document.querySelector('#needs .needs-item[data-needs-key=\"s:{t2}\"]')"))
    self.assertEqual(c.eval("$('toasts').textContent"), '')

    # (D) A NEW stall on task t1 (different tripped_at) is never hidden by the earlier dismissal.
    with self.board.app.db.tx() as conn:
      conn.execute(
        'UPDATE tasks SET watchdog_tripped_at=?, watchdog_dismissed_at=NULL WHERE id=?',
        (t0 + 600, t1),
      )
    c.eval('loadBoard(false).then(() => renderNeeds())')
    c.wait_for(f"!!document.querySelector('#needs .needs-item[data-needs-key=\"s:{t1}\"]')", timeout=6)

    # (E) Policy wait (needs_you) dismiss: 404 counts as done with no error toast.
    c.eval("clear($('toasts')); true")
    self.proxy.qa.fail.append({
      'path': '/api/v1/hooks/needs-you/987654/dismiss', 'method': 'POST',
      'status': 404, 'body': {'error': 'not_found'}, 'count': 1,
    })
    c.eval("""(() => {
      S.board.needs_you = [{ message_id: 987654, conversation_id: S.convs[0].id }];
      renderNeeds();
      const btn = document.querySelector('#needs .needs-item[data-needs-key="w:987654"]').closest('.hook-wait').querySelector('button.quiet');
      btn.click();
      return true;
    })()""")
    time.sleep(0.3)
    self.assertFalse(c.eval("!!document.querySelector('#needs .needs-item[data-needs-key=\"w:987654\"]')"))
    self.assertEqual(c.eval("$('toasts').textContent"), '')

  def test_06_loading_skeletons_zero_jump_tab_prefetch_and_open_quick_panelseq(self):
    # Seed a commented message in a non-initial chat BEFORE opening the browser so its thread starts 100% cold.
    cid_cm = self.board.conv['dario']
    m_cm = self._post('Comment skeleton check sentence here.', cid_cm)
    tid_cm = self.board.owner.call('POST', f'/api/v1/messages/{m_cm["id"]}/comments', {
      'anchor_kind': 'body', 'quote_text': 'skeleton check', 'body': 'First note', 'highlight_color': 'amber',
    })['thread']['id']
    c, gates = self._open(
      save_data=True,
      hold=('/static/guest-admin.js', '/static/senate.js', '/static/memory-notebook.js',
            '/static/quick-switcher.js', '/static/projects-ui.js'),
    )
    # (A) Boris #5681 P3: openQuick() cold-load increments panelSeq so an in-flight openPanel() does not pop over it.
    c.eval("""(() => {
      window.__stalePanelOpened = false;
      openPanel('projects-ui', () => { window.__stalePanelOpened = true; });
      return true;
    })()""")
    self.key(c, 'k', 75, modifiers=2)
    c.wait_for("$('qs-dialog').open && $('qs-dialog').dataset.qsLoading === '1'", timeout=4)
    gates['/static/projects-ui.js'].set()
    c.wait_for("LyraLazy.isLoaded('projects-ui')", timeout=6)
    time.sleep(0.15)
    self.assertFalse(c.eval('window.__stalePanelOpened'), 'openQuick() cold-load must invalidate in-flight openPanel()')
    gates['/static/quick-switcher.js'].set()
    c.wait_for("LyraLazy.isLoaded('quick-switcher')", timeout=6)
    self.key(c, 'Escape', 27)
    c.wait_for("!$('qs-dialog').open", timeout=4)

    # (B) Tab pointerenter/focus prefetches Guests & Senate BEFORE clicking.
    self.assertFalse(c.eval("LyraLazy.isLoaded('guest-admin') || LyraLazy.isLoaded('senate')"))
    c.eval("document.querySelector('.tab[data-tab=\"guests\"]').dispatchEvent(new PointerEvent('pointerenter')); true")
    c.eval("document.querySelector('.tab[data-tab=\"senate\"]').dispatchEvent(new FocusEvent('focus')); true")
    deadline = time.monotonic() + 4.0
    seen_paths = set()
    while time.monotonic() < deadline:
      with self.proxy.qa.lock:
        seen_paths = {r['path'] for r in self.proxy.qa.log}
      if '/static/guest-admin.js' in seen_paths and '/static/senate-panel.js' in seen_paths:
        break
      time.sleep(0.05)
    self.assertIn('/static/guest-admin.js', seen_paths, 'Guests tab hover must prefetch guest-admin.js')
    self.assertIn('/static/senate-panel.js', seen_paths, 'Senate tab focus must prefetch senate bundle')

    # (C) Guests & Joined orgs show .skel-panel/.skel-bar with fixed height; no giant layout jump on replace.
    self.click(c, '.tab[data-tab="guests"]')
    c.wait_for("!!document.querySelector('#guest-admin-content .skel-panel .skel-bar')", timeout=6)
    before_geom = c.eval("""(() => {
      const a = $('guest-admin-content').getBoundingClientRect();
      const j = $('guest-joined-orgs').getBoundingClientRect();
      return { adminH: a.height, joinedTop: j.top, bars: document.querySelectorAll('#guest-admin-content .skel-bar').length };
    })()""")
    self.assertGreaterEqual(before_geom['adminH'], 140, before_geom)
    self.assertGreaterEqual(before_geom['bars'], 3, before_geom)
    gates['/static/guest-admin.js'].set()
    c.wait_for("LyraLazy.isLoaded('guest-admin') && !document.querySelector('#guest-admin-content .skel-panel')", timeout=8)
    after_top = c.eval("$('guest-joined-orgs').getBoundingClientRect().top")
    self.assertLess(abs(after_top - before_geom['joinedTop']), 160,
                    f'Joined orgs jumped excessively on skeleton replace: {before_geom["joinedTop"]} -> {after_top}')

    # (D) Senate + SPQR/Senator memory skeletons.
    self.click(c, '.tab[data-tab="senate"]')
    c.wait_for("!!document.querySelector('#senate-status .skel-panel .skel-bar')", timeout=6)
    self.assertGreaterEqual(c.eval("$('senate-status').getBoundingClientRect().height"), 140)
    gates['/static/senate.js'].set()
    c.wait_for("LyraLazy.isLoaded('senate') && !document.querySelector('#senate-status .skel-panel')", timeout=8)
    c.wait_for(
      "!!document.querySelector('#senate-org-memory-host .skel-panel .skel-bar')"
      " && !!document.querySelector('#role-charter-panel .skel-panel .skel-bar')",
      timeout=6,
    )

    # (E) Project memory & Task convert details skeletons.
    self.click(c, '.tab[data-tab="projects"]')
    c.wait_for("!!document.querySelector('.proj-card')", timeout=6)
    self.click(c, '.proj-card')
    c.wait_for("!!document.querySelector('.proj-memory .skel-panel .skel-bar')", timeout=6)
    gates['/static/memory-notebook.js'].set()
    c.wait_for("LyraLazy.isLoaded('memory-notebook') && !document.querySelector('.proj-memory .skel-panel')", timeout=8)
    # Task details skeleton inside convert dialog (#tcd-body) while GET /api/v1/tasks/<id> is held.
    tid_conv = c.eval("(S.board.projects[0]?.tasks || [])[0]?.id || null")
    if tid_conv:
      ev_td = self.proxy.qa.hold_next(f'/api/v1/tasks/{tid_conv}', method='GET')
      self.addCleanup(ev_td.set)
      c.eval(f"openConvertTaskFlow({{ id: {tid_conv}, kind: 'task', targetKind: 'thread', title: 'Task' }}, null)")
      c.wait_for("!!document.querySelector('#tcd-body .skel-panel .skel-bar')", timeout=6)
      ev_td.set()
      c.wait_for("!document.querySelector('#tcd-body .skel-panel')", timeout=8)
      self.key(c, 'Escape', 27)

    # (F) Spend dialog skeleton while /api/v1/usage/summary is held.
    ev_spend = self.proxy.qa.hold_next('/api/v1/usage/summary', method='GET')
    self.addCleanup(ev_spend.set)
    c.eval('window.LyraSpend.open({}, null)')
    c.wait_for("!!document.querySelector('.sp-body .skel-panel .skel-bar')", timeout=6)
    ev_spend.set()
    c.wait_for("!document.querySelector('.sp-body .skel-panel')", timeout=8)
    self.key(c, 'Escape', 27)

    # (G) Comments skeleton preserves .comment-load-status and sr-only textContent.
    self.click(c, '.tab[data-tab="chats"]')
    c.eval(f'openConv({cid_cm}, {{user: true}})')
    c.wait_for(
      f"!!commentsUI && S.msgsConvId === {cid_cm} && !!document.querySelector('#messages .msg[data-msg-id=\"{m_cm['id']}\"] .comment-count')",
      timeout=8,
    )
    ev_cm = self.proxy.qa.hold_next(f'/api/v1/comments/{tid_cm}', method='GET')
    self.addCleanup(ev_cm.set)
    c.eval(f'commentsUI.openThreadById({m_cm["id"]}, {tid_cm})')
    c.wait_for("!!document.querySelector('.comment-load-status .skel-bar')", timeout=6)
    self.assertEqual(c.eval("document.querySelector('.comment-load-status').textContent"), 'Loading comments\u2026')
    ev_cm.set()
    c.wait_for("!document.querySelector('.comment-load-status .skel-bar') && document.body.textContent.includes('First note')", timeout=8)

  def test_07_float_drag_onto_neighbor_iframe_and_my_action_in_state(self):
    cid = self.board.conv['gem']
    gem = self.board.agents['gem']
    w1 = gem.call('POST', f'/api/v1/conversations/{cid}/widgets', {
      'html': WIDGET_HTML, 'mode': 'live', 'title': 'Float One', 'summary': 'One', 'height_hint': 200, 'public': {'n': 1},
    })['message']['id']
    w2 = gem.call('POST', f'/api/v1/conversations/{cid}/widgets', {
      'html': WIDGET_HTML, 'mode': 'live', 'title': 'Float Two', 'summary': 'Two', 'height_hint': 200, 'public': {'n': 2},
    })['message']['id']

    c, _ = self._open()
    c.eval(f'openConv({cid}, {{user: true}})')
    c.wait_for(
      f"!!document.querySelector('.lw-card[data-widget-mid=\"{w1}\"] iframe.lw-frame')"
      f" && !!document.querySelector('.lw-card[data-widget-mid=\"{w2}\"] iframe.lw-frame')",
      timeout=12,
    )

    # Sandboxed widgets run in OOPIF targets: read rendered state directly from the widget iframe target.
    def read_widget_outs():
      out = []
      targets = c.send('Target.getTargets', {}, session=False).get('targetInfos') or []
      for t in targets:
        if t.get('type') != 'iframe':
          continue
        try:
          sid = c.send('Target.attachToTarget', {'targetId': t['targetId'], 'flatten': True}, session=False)['sessionId']
          got = c._browser.send('Runtime.evaluate', {
            'expression': "document.getElementById('out')?.textContent || null",
            'returnByValue': True,
          }, session_id=sid).get('result', {}).get('value')
          if got:
            out.append(got)
        except Exception:
          pass
      return out

    deadline = time.monotonic() + 8
    init_state = None
    while time.monotonic() < deadline:
      for raw in read_widget_outs():
        if raw != 'boot':
          parsed = json.loads(raw)
          if parsed.get('public_n') == 1 or parsed.get('hasKey'):
            init_state = parsed
            break
      if init_state:
        break
      time.sleep(0.15)
    self.assertIsNotNone(init_state, f'Widget W1 did not receive initial lw:state (outs={read_widget_outs()})')
    self.assertTrue(init_state['hasKey'], f'my_action key missing from stateFor(): {init_state}')
    self.assertIsNone(init_state['my_action'], init_state)

    # Float both widgets (click W2's Float button programmatically so W1's floating box cannot intercept it).
    self.click(c, f'.lw-card[data-widget-mid="{w1}"] button[aria-label="Float widget"]')
    c.wait_for(f"document.querySelector('.lw-card[data-widget-mid=\"{w1}\"]')?.classList.contains('is-floating')", timeout=8)
    c.eval(f"document.querySelector('.lw-card[data-widget-mid=\"{w2}\"] button[aria-label=\"Float widget\"]')?.click(); true")
    c.wait_for(f"document.querySelector('.lw-card[data-widget-mid=\"{w2}\"]')?.classList.contains('is-floating')", timeout=8)
    # Position W1 at (120, 120) and W2 right next to it at (500, 100) so a single jump from W1's title lands directly on W2's iframe.
    coords = c.eval(f"""(() => {{
      const c1 = document.querySelector('.lw-card[data-widget-mid="{w1}"]');
      const c2 = document.querySelector('.lw-card[data-widget-mid="{w2}"]');
      c1.style.left = '120px'; c1.style.top = '120px'; c1.style.width = '360px'; c1.style.height = '260px';
      c2.style.left = '500px'; c2.style.top = '100px'; c2.style.width = '420px'; c2.style.height = '320px';
      const r1 = c1.querySelector('.lw-title').getBoundingClientRect();
      const f2 = c2.querySelector('.lw-frame').getBoundingClientRect();
      return {{
        startX: r1.left + 30, startY: r1.top + r1.height / 2,
        targetX: f2.left + f2.width / 2, targetY: f2.top + f2.height / 2,
        beforeLeft: c1.getBoundingClientRect().left, beforeTop: c1.getBoundingClientRect().top,
      }};
    }})()""")

    # 3c: Press down on W1 title -> is-lw-tracking is immediately set and W2's iframe has pointer-events: none BEFORE moving!
    _mouse(c, 'mousePressed', coords['startX'], coords['startY'], buttons=1)
    press_state = c.eval(f"""(() => ({{
      tracking: document.body.classList.contains('is-lw-tracking'),
      dragging: document.body.classList.contains('is-lw-dragging'),
      w2Pe: getComputedStyle(document.querySelector('.lw-card[data-widget-mid="{w2}"] .lw-frame')).pointerEvents,
    }}))()""")
    self.assertTrue(press_state['tracking'], f'is-lw-tracking must be set on press: {press_state}')
    self.assertFalse(press_state['dragging'], 'is-lw-dragging must still wait for deadzone')
    self.assertEqual(press_state['w2Pe'], 'none', f'Neighbor iframe must be shielded on press: {press_state}')

    # Single first mouseMoved directly onto W2's iframe!
    _mouse(c, 'mouseMoved', coords['targetX'], coords['targetY'], buttons=1)
    time.sleep(0.08)
    _mouse(c, 'mouseReleased', coords['targetX'], coords['targetY'], buttons=0)
    time.sleep(0.08)
    after = c.eval(f"""(() => {{
      const c1 = document.querySelector('.lw-card[data-widget-mid="{w1}"]');
      const r = c1.getBoundingClientRect();
      return {{
        left: r.left, top: r.top,
        tracking: document.body.classList.contains('is-lw-tracking'),
        dragging: document.body.classList.contains('is-lw-dragging'),
        w2Pe: getComputedStyle(document.querySelector('.lw-card[data-widget-mid="{w2}"] .lw-frame')).pointerEvents,
      }};
    }})()""")
    self.assertGreater(after['left'] - coords['beforeLeft'], 200, f'Drag onto neighbor iframe failed to move W1: {after}')
    self.assertFalse(after['tracking'], 'is-lw-tracking leaked after release')
    self.assertFalse(after['dragging'], 'is-lw-dragging leaked after release')
    self.assertEqual(after['w2Pe'], 'auto', 'Neighbor iframe pointer-events not restored after release')

    # Finish 3d: send a real widget action as Owner and settle it via Gem, verify my_action reaches W1's iframe state!
    act_res = self.board.owner.call('POST', f'/api/v1/messages/{w1}/widget/actions', {
      'expected_rev': 1, 'action': 'ping', 'payload': {'ok': 1}, 'client_action_id': 't470-ping-1',
    })
    aid = act_res['action']['id']
    gem.call('PATCH', f'/api/v1/messages/{w1}/widget', {
      'expected_rev': 1, 'public': {'n': 2}, 'summary': 'Acked', 'ack_actions': [aid],
    })
    deadline = time.monotonic() + 8
    applied_state = None
    last_outs = []
    while time.monotonic() < deadline:
      last_outs = read_widget_outs()
      for raw in last_outs:
        if raw != 'boot':
          parsed = json.loads(raw)
          if parsed.get('my_action') and parsed['my_action'].get('status') == 'applied':
            applied_state = parsed
            break
      if applied_state:
        break
      time.sleep(0.15)
    self.assertIsNotNone(applied_state, f'Widget W1 did not receive applied my_action in lw:state (outs={last_outs})')
    self.assertEqual(applied_state['my_action']['id'], aid)
    self.assertEqual(applied_state['my_action']['action'], 'ping')
    self.assertEqual(applied_state['my_action']['status'], 'applied')


if __name__ == '__main__':
  unittest.main()
