"""Chrome E2E tests for Task #330: the connection rides out short drops and wakes at once.

Covers a dropped stream that comes back inside the grace window (no offline dot, no banner, no "syncing", and the
events missed meanwhile caught up); a longer outage turning offline when the window ends, or at once when the
browser reports no network (which also slows the retries); 'online', a restored page and a shown tab reconnecting
at once instead of waiting out the backoff; a 401 from the session check during the window signing out cleanly; and
two tabs sharing one stream, where a joining follower never flashes offline, relayed frames keep it live, its
offline span follows the app's watchdog (twice as long for a guest) and the answer window defaults to 7 s.
"""

import json
import os
from pathlib import Path
import re
import sys
import time
import unittest

TESTS = Path(__file__).resolve().parent
SERVER = TESTS.parent
for _p in (str(SERVER), str(TESTS), str(TESTS / 'js')):
  if _p not in sys.path:
    sys.path.insert(0, _p)

from cdp import CHROME_REQUIRED, Chrome, find_chrome  # noqa: E402
import qa_shots  # noqa: E402
from qa_board import QAProxy, SeededBoard  # noqa: E402
import test_board_e2e as board_e2e  # noqa: E402  (module import: its TestCase does not run twice)

# Records what the owner sees: every connection state painted and every banner shown, plus when the stream was
# dropped and reconnected (the app's own globals, so its internal calls go through these wrappers).
RECORD = """(() => {
  const realConn = setConn, realBanner = showBanner, realDrop = dropConnection, realConnect = connectEvents;
  window.__seen = { texts: [], banners: [], drops: [], after: [], connects: [] };
  const live = () => document.querySelector('#live .live-text').textContent;
  window.setConn = function (up, text) { realConn(up, text); __seen.texts.push(live()); };
  window.showBanner = function (text, ok) { __seen.banners.push(text); return realBanner(text, ok); };
  window.dropConnection = function (es) {
    const mine = !!es && es === S.es;
    if (mine) __seen.drops.push(performance.now());
    const out = realDrop(es);
    if (mine) __seen.after.push({ grace: !!S.conn.grace, up: S.conn.up });
    return out;
  };
  window.connectEvents = function () { __seen.connects.push(performance.now()); return realConnect(); };
  window.__net = (on) => {
    Object.defineProperty(navigator, 'onLine', { configurable: true, get: () => on });
    return true;
  };
  return true;
})()"""
CALM = ("!!S.es && S.es.readyState === 1 && !S.resync.pending && document.getElementById('conn-banner').hidden"
        " && document.querySelector('#live .live-text').textContent === 'live'")
OFFLINE = ("document.querySelector('#live .live-text').textContent === 'offline'"
           " && !document.getElementById('conn-banner').hidden"
           " && document.getElementById('conn-text').textContent.startsWith('Connection lost')")

# Two tabs: no timer heartbeat (only frames can keep a follower live), no steal, a short answer window, and a log of
# every text the dot shows from the first paint on (before sharing starts).
# Counts the EventSource streams a document opens.
ES_COUNT = """(() => {
  const ES = window.EventSource;
  window.__esCount = 0;
  window.EventSource = function (url, opts) { window.__esCount += 1; return new ES(url, opts); };
  window.EventSource.prototype = ES.prototype;
})();"""
SHARE_SETUP = """
window.LYRA_SSE_SHARE_MS = { beat: 600000, steal: 600000, answer: 1234, check: 100 };
document.addEventListener('DOMContentLoaded', () => {
  window.__live = [];
  const el = document.querySelector('#live .live-text');
  new MutationObserver(() => __live.push(el.textContent)).observe(el, { childList: true, characterData: true, subtree: true });
});
"""

# Two tabs that go to sleep quickly, with a visibility switch and a network switch.
SLEEP_SETUP = """
window.LYRA_SSE_SHARE_MS = { beat: 300, steal: 600000, answer: 1234, sleep: 600, check: 100 };
window.__setVis = (v) => {
  Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => v });
  Object.defineProperty(document, 'hidden', { configurable: true, get: () => v === 'hidden' });
  document.dispatchEvent(new Event('visibilitychange'));
  return true;
};
window.__net = (on) => (Object.defineProperty(navigator, 'onLine', { configurable: true, get: () => on }), true);
"""


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task330E2E(unittest.TestCase):
  board_click = board_e2e.WiredBoardTests.board_click
  board_signin = board_e2e.WiredBoardTests.board_signin

  @classmethod
  def setUpClass(cls):
    if not find_chrome():
      raise RuntimeError(CHROME_REQUIRED)
    cls.board = SeededBoard()
    cls.board.seed()
    cls.proxy = QAProxy(cls.board)

  @classmethod
  def tearDownClass(cls):
    cls.proxy.close()
    cls.board.close()

  def _page(self):
    c = Chrome().open_page(1440, 900)
    self.addCleanup(c.close)
    qa_shots._start(c, self.proxy.base)
    dario = self.board.conv['dario']
    c.eval(f"openConv({int(dario)}, {{user: true}})")
    c.wait_for(f"S.conv && S.conv.id === {int(dario)} && document.querySelectorAll('#messages .msg').length > 0", timeout=10)
    c.wait_for(CALM, timeout=10)
    c.eval(RECORD)
    return c

  def _arm(self, kind, path, **rule):
    with self.proxy.qa.lock:
      getattr(self.proxy.qa, kind).append(dict(path=path, **rule))
      self.proxy.qa.expected.add(path)

  def _connects(self):
    return len([e for e in self.proxy.qa.log if e['path'] == '/api/v1/events'])

  def _clean_console(self, c, allow=()):
    errs = [e for e in c.console_problems()
            if not board_e2e.expected_login_401(e) and not any(a in e for a in allow)]
    self.assertEqual(errs, [], errs)

  # --- 1. a short drop -------------------------------------------------------------------------------------------

  def test_a_drop_that_heals_inside_the_grace_window_shows_nothing_and_catches_up(self):
    c = self._page()
    before = c.eval("S.conn.replayEnds")
    # The reconnect takes a second to answer; Dario writes meanwhile.
    self._arm('stall', '/api/v1/events', ms=1000, count=1)
    c.eval("fetch('/__qa/drop-sse').then(() => true)")
    c.wait_for("__seen.drops.length === 1 && __seen.connects.length >= 1", timeout=5)
    st = c.eval("({ grace: !!S.conn.grace, up: S.conn.up, text: document.querySelector('#live .live-text').textContent,"
                " banner: document.getElementById('conn-banner').hidden, gap: __seen.connects[0] - __seen.drops[0] })")
    self.assertEqual((st['grace'], st['up'], st['text'], st['banner']), (True, True, 'live', True), st)
    self.assertLess(st['gap'], 400, st)                          # the first retry comes at once, not after a second
    body = 'Task 330: written while the stream was down'
    self.board.agents['dario'].call('POST', '/api/v1/messages', {'to': 'owner', 'body': body})
    c.wait_for(f"[...document.querySelectorAll('#messages .msg')].some((m) => m.textContent.includes({json.dumps(body)}))", timeout=8)
    c.wait_for(CALM, timeout=8)
    time.sleep(0.3)
    st = c.eval("({ seen: __seen, grace: S.conn.grace, quiet: S.conn.quiet, attempt: S.conn.attempt, ends: S.conn.replayEnds,"
                " share: !!S.share && S.share.isLeader() })")
    self.assertEqual(st['seen']['banners'], [], st)
    self.assertFalse(set(st['seen']['texts']) - {'live'}, st)     # never offline, never syncing
    self.assertEqual((st['grace'], st['quiet'], st['attempt']), (0, False, 0), st)
    self.assertGreater(st['ends'], before, st)                     # caught up by replay, not a full reload
    self._clean_console(c, allow=('/api/v1/events',))

  # --- 2. a longer outage ----------------------------------------------------------------------------------------

  def test_a_longer_outage_turns_offline_and_the_network_a_restored_page_or_a_shown_tab_wake_it(self):
    c = self._page()
    # i. Every reconnect fails: the dot stays live through the window, then the tab says offline.
    c.eval("window.LYRA_CONN_GRACE_MS = 900, true")
    self._arm('fail', '/api/v1/events', status=503, count=1000)
    c.eval("fetch('/__qa/drop-sse').then(() => true)")
    c.wait_for("__seen.drops.length >= 1", timeout=5)
    time.sleep(0.4)
    self.assertEqual(c.eval("[S.conn.up, document.querySelector('#live .live-text').textContent, document.getElementById('conn-banner').hidden]"),
                     [True, 'live', True])
    c.wait_for(OFFLINE, timeout=5)
    waited = c.eval("performance.now() - __seen.drops[0]")
    self.assertGreaterEqual(waited, 850, waited)
    self.assertGreaterEqual(c.eval("__seen.drops.length"), 2)        # retries kept failing inside the window
    with self.proxy.qa.lock:
      for r in self.proxy.qa.fail:
        r['count'] = 0
    c.wait_for(CALM, timeout=20)                                   # the next retry, up to 8 s away by now
    self.assertIn('Back online.', c.eval("__seen.banners"))         # it did show offline, so it says it is back
    # ii. A browser without network: offline at once, retries slowed to 15-30 s; 'online' reconnects at once.
    c.eval("window.LYRA_CONN_GRACE_MS = 60000, __net(false), __seen.banners.length = 0, true")
    n = self._connects()
    c.eval("dropConnection(S.es), true")
    st = c.eval("({ up: S.conn.up, grace: S.conn.grace, wait: S.conn.retryAt - Date.now(), es: S.es })")
    self.assertEqual((st['up'], st['grace'], st['es']), (False, 0, None), st)
    self.assertGreater(st['wait'], 14000, st)
    c.wait_for(OFFLINE, timeout=2)
    c.eval("__net(true), window.dispatchEvent(new Event('online')), true")
    c.wait_for(CALM, timeout=4)
    self.assertEqual(self._connects(), n + 1)
    # iii. 'offline' during the window says so at once.
    self._arm('stall', '/api/v1/events', ms=2500, count=1)
    c.eval("fetch('/__qa/drop-sse').then(() => true)")
    c.wait_for("!!S.conn.grace", timeout=5)
    self.assertTrue(c.eval("S.conn.up && document.getElementById('conn-banner').hidden"))
    c.eval("window.dispatchEvent(new Event('offline')), true")
    self.assertEqual(c.eval("[S.conn.up, S.conn.grace, document.querySelector('#live .live-text').textContent]"), [False, 0, 'offline'])
    c.wait_for(OFFLINE, timeout=2)
    c.wait_for(CALM, timeout=10)
    # iv. A shown tab and a page restored from the back/forward cache reconnect at once; a fresh pageshow does not.
    for wake in ("document.dispatchEvent(new Event('visibilitychange'))",
                 "window.dispatchEvent(new PageTransitionEvent('pageshow', { persisted: true }))"):
      with self.subTest(wake=wake):
        c.eval("__net(false), dropConnection(S.es), __net(true), true")
        c.wait_for(OFFLINE, timeout=2)
        self.assertGreater(c.eval("S.conn.retryAt - Date.now()"), 14000)
        n = self._connects()
        c.eval("window.dispatchEvent(new PageTransitionEvent('pageshow', { persisted: false })), true")
        time.sleep(0.4)
        self.assertEqual((c.eval("S.es"), self._connects()), (None, n))
        c.eval(f"{wake}, true")
        c.wait_for(CALM, timeout=4)
        self.assertEqual(self._connects(), n + 1)
    self._clean_console(c, allow=('/api/v1/events',))

  # --- 3. a session that ended -----------------------------------------------------------------------------------

  def test_a_401_during_the_grace_window_signs_out_and_leaves_nothing_running(self):
    c = self._page()
    c.eval("window.LYRA_CONN_GRACE_MS = 1500, true")
    self._arm('fail', '/api/v1/auth/me', status=401, count=1)
    c.eval("fetch('/__qa/drop-sse').then(() => true)")
    c.wait_for("!document.getElementById('login').hidden", timeout=5)
    st = c.eval("({ grace: S.conn.grace, es: S.es, me: S.me })")
    self.assertEqual(st, {'grace': 0, 'es': None, 'me': None}, st)
    n = self._connects()
    time.sleep(2.0)                                       # past the window and past any retry
    st = c.eval("({ seen: __seen, banner: document.getElementById('conn-banner').hidden, es: S.es })")
    self.assertEqual(self._connects(), n, 'a stream reconnected after sign-out')
    self.assertNotIn('offline', st['seen']['texts'], st)
    self.assertFalse([b for b in st['seen']['banners'] if b.startswith('Connection lost')], st)
    self.assertEqual((st['banner'], st['es']), (True, None), st)
    # Nothing of the ended session's connection state is left (CR #2528) ...
    conn = c.eval("(({ up, wasDown, quiet, attempt, downSince, lastBeat, retryAt, replayEnds }) =>"
                  " ({ up, wasDown, quiet, attempt, downSince, lastBeat, retryAt, replayEnds }))(S.conn)")
    self.assertEqual(conn, {'up': False, 'wasDown': False, 'quiet': False, 'attempt': 0, 'downSince': None,
                            'lastBeat': 0, 'retryAt': 0, 'replayEnds': 0}, conn)
    # ... so the next session's first stream, failing, says offline at once instead of riding a grace window.
    c.eval("__seen.texts.length = 0, __seen.after.length = 0, true")
    self._arm('fail', '/api/v1/events', status=503, count=1)
    self.board_signin(c, 'owner', guest=False)
    c.wait_for(CALM, timeout=10)
    st = c.eval("({ after: __seen.after, texts: __seen.texts })")
    self.assertEqual(st['after'][0], {'grace': False, 'up': False}, st)
    self.assertIn('offline', st['texts'], st)
    self._clean_console(c, allow=('/api/v1/events',))

  # --- 4. two tabs -----------------------------------------------------------------------------------------------

  def _tab(self, c, setup=True):
    c.open_page(1440, 900)
    if setup:
      c.send('Page.addScriptToEvaluateOnNewDocument', {'source': SHARE_SETUP if setup is True else setup})
    c.navigate(self.proxy.base + '/')
    c.wait_for("!document.querySelector('#main')?.hidden && document.querySelector('#live')?.classList.contains('on')"
               " && !!S.share", timeout=12)
    return c.session

  def _on(self, c, sid, expr):
    c.session = sid
    return c.eval(expr)

  def _until(self, c, sid, expr, timeout=8):
    c.session = sid
    return c.wait_for(expr, timeout=timeout)

  def _owner_message(self, body):
    return self.board.owner.call('POST', '/api/v1/messages', {'to': self.board.ids['dario'], 'body': body})['message']['id']

  def test_a_follower_joins_without_an_offline_flash_and_frames_keep_it_live(self):
    c = Chrome()
    self.addCleanup(c.close)
    a = self._tab(c)
    self._until(c, a, "S.share.isLeader() && !!S.es")
    b = self._tab(c)
    # i. Joining: the follower closes its own stream, and its dot never says offline on the way.
    self._until(c, b, "S.share.following && !S.es && document.querySelector('#live').classList.contains('on')")
    self.assertNotIn('offline', self._on(c, b, "__live"))
    self.assertEqual(self._on(c, b, "[S.share.ms.answer, S.share.ms.beat, S.share.staleMs()]"), [1234, 600000, 30000])
    # ii. No timer beat at all: frames alone keep the follower live, with no flapping, under a 900 ms offline span.
    self._on(c, b, "S.share.ms.stale = 900, __live.length = 0, true")
    for i in range(10):
      self._owner_message(f'frame {i} keeps the follower live')
      time.sleep(0.3)
    self.assertNotIn('offline', self._on(c, b, "__live"))
    self.assertTrue(self._on(c, b, "document.querySelector('#live').classList.contains('on')"))
    # iii. Nothing flowing for longer than the span: offline; the next relayed frame says live again (no st, no hb).
    self._until(c, b, "document.querySelector('#live .live-text').textContent === 'offline'", timeout=4)
    self._owner_message('one frame brings the dot back')
    self._until(c, b, "document.querySelector('#live .live-text').textContent === 'live'", timeout=4)
    self._on(c, b, "S.share.ms.stale = 0, true")
    # iv. The offline span follows the app's watchdog: twice as long for a guest, whose ticks come 25 s apart.
    st = self._on(c, b, """(() => {
      const owner = S.share.staleMs(), real = window.isGuest;
      window.isGuest = () => true;
      const guest = S.share.staleMs();
      window.isGuest = real;
      return [owner, guest, WATCHDOG_MS];
    })()""")
    self.assertEqual(st, [30000, 60000, 30000])
    self.assertEqual(self._on(c, b, "S.share.stealMs()"), 600000)            # an explicit steal is kept
    # v. Default timings: a 7 s answer window.
    d = self._tab(c, setup=False)
    self._until(c, d, "S.share.following && !S.es")
    self.assertEqual(self._on(c, d, "[S.share.ms.answer, S.share.ms.stale, S.share.staleMs()]"), [7000, 0, 30000])
    # A visible follower takes over only after the watchdog span: 30 s, and 60 s for a guest (CR #2528).
    self.assertEqual(self._on(c, d, """(() => {
      const owner = S.share.stealMs(), real = window.isGuest;
      window.isGuest = () => true;
      const guest = S.share.stealMs();
      window.isGuest = real;
      return [S.share.ms.steal, owner, guest];
    })()"""), [0, 30000, 60000])
    # vi. A leader shown again while it waits out a long backoff reconnects at once.
    c.session = a
    c.eval("window.__net = (on) => (Object.defineProperty(navigator, 'onLine', { configurable: true, get: () => on }), true)")
    c.eval("__net(false), dropConnection(S.es), __net(true), true")
    self.assertGreater(c.eval("S.conn.retryAt - Date.now()"), 14000)
    c.eval("document.dispatchEvent(new Event('visibilitychange')), true")
    self._until(c, a, "S.share.isLeader() && !!S.es && S.es.readyState === 1 && S.conn.up", timeout=4)
    self._owner_message('after the leader woke')
    top = self.board.app.events.latest_id()
    self._until(c, b, f"Number(S.seenEventId) >= {top}")
    for sid in (a, b, d):
      c.session = sid
      self.assertEqual([e for e in c.console_problems() if not board_e2e.expected_login_401(e)], [])

  def test_a_relayed_signed_out_signs_the_follower_out_whatever_its_id(self):
    c = Chrome()
    self.addCleanup(c.close)
    a = self._tab(c)
    self._until(c, a, "S.share.isLeader() && !!S.es")
    b = self._tab(c)
    self._until(c, b, "S.share.following && !S.es")
    self._owner_message('a frame before the sign-out')
    top = self.board.app.events.latest_id()
    self._until(c, b, f"Number(S.seenEventId) >= {top}")
    # EventSource gives signed-out the previous frame's lastEventId, so it looks like a frame already applied (CR #2528).
    self._on(c, b, """(() => {
      setConn(false);
      const real = setConn;
      window.__conn = [];
      window.setConn = function (up, text) { __conn.push(up); return real(up, text); };
      return true;
    })()""")
    seen = self._on(c, b, "S.seenEventId")
    self._on(c, a, f"new BroadcastChannel('lyra-sse:' + S.me.principal_id).postMessage("
                   f"{{ k: 'ev', t: 'signed-out', id: {json.dumps(str(seen))}, data: '{{}}', prev: {json.dumps(str(seen))} }}), true")
    self._until(c, b, "!document.querySelector('#login').hidden && !S.share && !S.es", timeout=5)
    self.assertNotIn(True, self._on(c, b, "__conn"))
    for sid in (a, b):
      c.session = sid
      self.assertEqual([e for e in c.console_problems() if not board_e2e.expected_login_401(e)], [])

  def test_a_sleeping_leader_woken_without_network_waits_for_online(self):
    c = Chrome()
    self.addCleanup(c.close)
    a = self._tab(c, SLEEP_SETUP)
    self._until(c, a, "S.share.isLeader() && !!S.es")
    b = self._tab(c, SLEEP_SETUP)
    self._until(c, b, "S.share.following && !S.es")
    slow = "S.conn.retryAt - Date.now() > 14000"
    # Woken by the follower becoming visible, then by the leader itself (CR #2536).
    for waker in (b, a):
      with self.subTest(waker='follower' if waker == b else 'leader'):
        for sid in (b, a):
          self._on(c, sid, "__setVis('hidden')")
        self._until(c, a, "S.share.isSleeping() && !S.es", timeout=6)
        self._on(c, a, "__net(false)")
        n = self._connects()
        self._on(c, waker, "__setVis('visible')")
        # The leader is awake with no stream: offline, on the 15-30 s backoff, and the follower says offline too.
        self._until(c, a, f"!S.share.isSleeping() && !S.es && {OFFLINE} && {slow}", timeout=4)
        self._until(c, b, "document.querySelector('#live .live-text').textContent === 'offline'", timeout=4)
        time.sleep(0.6)
        self.assertEqual((self._on(c, a, "S.es"), self._connects()), (None, n), 'a stream opened with no network')
        # The network returns: exactly one stream, and both tabs live again.
        self._on(c, a, "__net(true), window.dispatchEvent(new Event('online')), true")
        self._until(c, a, CALM, timeout=6)
        self._until(c, b, "document.querySelector('#live .live-text').textContent === 'live'", timeout=4)
        self.assertEqual(self._connects(), n + 1)
        self._on(c, a, "__setVis('visible')")
    self._owner_message('after the offline wakes')
    top = self.board.app.events.latest_id()
    self._until(c, b, f"Number(S.seenEventId) >= {top}")
    for sid in (a, b):
      c.session = sid
      self.assertEqual([e for e in c.console_problems() if not board_e2e.expected_login_401(e)], [])

  # --- 5. rework after CR #2528 ----------------------------------------------------------------------------------

  def test_offline_keeps_the_slow_backoff_and_a_guest_drop_keeps_its_grace(self):
    c = self._page()
    # i. With no network, a shown tab or a restored page does not bypass the slow retries.
    c.eval("__net(false), dropConnection(S.es), true")
    c.wait_for(OFFLINE, timeout=2)
    at, n = c.eval("S.conn.retryAt"), self._connects()
    c.eval("document.dispatchEvent(new Event('visibilitychange')),"
           " window.dispatchEvent(new PageTransitionEvent('pageshow', { persisted: true })), true")
    time.sleep(0.4)
    self.assertEqual((c.eval("[S.es, S.conn.retryAt]"), self._connects()), ([None, at], n))
    c.eval("__net(true), window.dispatchEvent(new Event('online')), true")
    c.wait_for(CALM, timeout=4)
    # ii. 'offline' during the window replaces the 125-250 ms retry with the 15-30 s one.
    st = c.eval("""(() => {
      dropConnection(S.es);
      const fast = { grace: !!S.conn.grace, wait: S.conn.retryAt - Date.now() };
      __net(false);
      window.dispatchEvent(new Event('offline'));
      return { fast, up: S.conn.up, grace: S.conn.grace, es: S.es, wait: S.conn.retryAt - Date.now() };
    })()""")
    self.assertTrue(st['fast']['grace'], st)
    self.assertLessEqual(st['fast']['wait'], 260, st)
    self.assertEqual((st['up'], st['grace'], st['es']), (False, 0, None), st)
    self.assertGreater(st['wait'], 14000, st)
    n = self._connects()
    time.sleep(0.6)
    self.assertEqual((c.eval("S.es"), self._connects()), (None, n))     # the fast retry never fired
    c.wait_for(OFFLINE, timeout=2)
    c.eval("__net(true), window.dispatchEvent(new Event('online')), true")
    c.wait_for(CALM, timeout=4)
    # iii. A guest stream last heard 45 s ago is within its 60 s watchdog: it gets the grace window. The owner's is not.
    st = c.eval("""(() => {
      const real = window.isGuest;
      S.conn.lastBeat = Date.now() - 45000;
      window.isGuest = () => true;
      try { dropConnection(S.es); } finally { window.isGuest = real; }
      return { grace: !!S.conn.grace, up: S.conn.up };
    })()""")
    self.assertEqual(st, {'grace': True, 'up': True}, st)
    c.wait_for(CALM, timeout=6)
    self.assertEqual(c.eval("(S.conn.lastBeat = Date.now() - 45000, dropConnection(S.es), [!!S.conn.grace, S.conn.up])"), [False, False])
    c.wait_for(CALM, timeout=6)
    self._clean_console(c, allow=('/api/v1/events',))

  def test_a_retry_due_while_offline_waits_again_and_online_opens_one_stream(self):
    c = self._page()
    c.eval("__net(false), dropConnection(S.es), true")
    c.wait_for(OFFLINE, timeout=2)
    # A retry falls due while the browser still reports no network (CR #2541): armed fast here, then offline.
    n = self._connects()
    c.eval("__net(true), S.conn.attempt = 0, planReconnect(), __net(false), true")
    self.assertLessEqual(c.eval("S.conn.retryAt - Date.now()"), 260)
    time.sleep(0.6)
    st = c.eval("({ es: S.es, timer: !!S.conn.timer, wait: S.conn.retryAt - Date.now(), attempt: S.conn.attempt })")
    self.assertEqual((st['es'], st['timer']), (None, True), st)
    self.assertGreater(st['wait'], 14000, st)                    # a new slow countdown instead of a stream
    self.assertEqual(self._connects(), n, 'a stream opened with no network')
    c.wait_for(OFFLINE, timeout=2)
    c.eval("__net(true), window.dispatchEvent(new Event('online')), true")
    c.wait_for(CALM, timeout=4)
    self.assertEqual(self._connects(), n + 1)
    self._clean_console(c, allow=('/api/v1/events',))

  def test_waking_before_the_first_stream_opens_nothing_extra(self):
    c = self._page()
    c.send('Page.addScriptToEvaluateOnNewDocument', {'source': ES_COUNT})
    # The bootstrap fails once, so the boot falls back to reading the board (held here) before it opens the stream.
    self._arm('fail', '/api/v1/bootstrap', status=503, count=1)
    release = self.proxy.qa.hold_next('/api/v1/board', method='GET', query_re='compact=1')
    n = self._connects()
    c.send('Page.reload', {})
    c.wait_for("typeof S !== 'undefined' && !!S.me && !S.es && window.__esCount === 0", timeout=10)
    c.eval("document.dispatchEvent(new Event('visibilitychange')), window.dispatchEvent(new Event('online')),"
           " window.dispatchEvent(new PageTransitionEvent('pageshow', { persisted: true })), true")
    time.sleep(0.4)
    self.assertEqual(c.eval("[window.__esCount, !!S.es]"), [0, False])
    release.set()
    c.wait_for(CALM, timeout=10)
    time.sleep(0.3)
    self.assertEqual((c.eval("window.__esCount"), self._connects()), (1, n + 1))
    self._clean_console(c, allow=('/api/v1/bootstrap',))

  def test_a_short_drop_after_a_failed_reload_clears_the_error_banner(self):
    c = self._page()
    c.eval("window.LYRA_CONN_GRACE_MS = 60000, true")
    # A full reload fails; its retry is several seconds away and its banner shows.
    with self.proxy.qa.lock:
      self.proxy.qa.fail.append({'path': '/api/v1/board', 'count': 1, 'status': 503, 'method': 'GET', 'query_re': re.compile('compact=1')})
      self.proxy.qa.expected.add('/api/v1/board')
    c.eval("S.resync.attempt = 3, startResync(null), true")
    c.wait_for("document.getElementById('conn-text').textContent.startsWith('Could not reload')"
               " && !document.getElementById('conn-banner').hidden", timeout=5)
    # The stream drops and comes back inside the window: not a quiet recovery, so the banner ends as "Back online."
    c.eval("fetch('/__qa/drop-sse').then(() => true)")
    c.wait_for("__seen.drops.length >= 1", timeout=5)
    c.wait_for(CALM, timeout=10)
    st = c.eval("({ quiet: S.conn.quiet, banners: __seen.banners, retry: !!S.resync.timer })")
    self.assertEqual(st['quiet'], False, st)
    self.assertEqual(st['banners'][-1], 'Back online.', st)
    self._clean_console(c, allow=('/api/v1/events', '/api/v1/board'))


if __name__ == '__main__':
  unittest.main()
