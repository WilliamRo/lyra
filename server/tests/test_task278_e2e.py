"""Headless Chromium E2E tests for Task #278: an unloading tab never retries or takes the shared event-stream lock.

WebKit rejects an unloading document's lock requests at once: the outstanding request with AbortError shortly after
a non-persisted pagehide, then every new request with InvalidStateError. sse-share.js used to answer each rejection
with a new request, so the exiting document spun in a retry loop and Safari reloads stalled. Chromium does not reject
those requests, so a stub around navigator.locks reproduces WebKit's rejections (right after sse-share's own pagehide
handler) and counts the requests made after them in sessionStorage, which survives the reload. The stub
caps the loop at 50 requests, so the old code fails the test instead of hanging it.
"""

import json
import os
from pathlib import Path
import sys
import time
import unittest

TESTS_DIR = Path(__file__).resolve().parent
JS = TESTS_DIR / 'js'
for _p in (str(TESTS_DIR), str(JS)):
  if _p not in sys.path:
    sys.path.insert(0, _p)

from cdp import CHROME_REQUIRED, Chrome, find_chrome  # noqa: E402
from qa_board import PASSWORD, QAProxy, SeededBoard  # noqa: E402
import test_board_e2e as tbe  # noqa: E402  (module import: its TestCase does not run twice)

# Short share timings (the same code paths as the 10 s / 30 s / 60 s defaults) and the WebKit teardown stub.
SETUP = """
window.LYRA_SSE_SHARE_MS = JSON.parse(sessionStorage.getItem('shareMs') || 'null')
  || { beat: 300, steal: 4000, answer: 600, retry: 50, sleep: 1200, check: 200, stale: 600 };
document.addEventListener('DOMContentLoaded', () => {
  window.__liveLog = [];
  const el = document.querySelector('#live .live-text');
  new MutationObserver(() => __liveLog.push(el.textContent)).observe(el, { childList: true, characterData: true, subtree: true });
});
(() => {
  const real = navigator.locks, pending = new Set();
  let tearing = false;
  const bump = () => {
    const n = Number(sessionStorage.getItem('lockRequestsAfterTeardown') || 0) + 1;
    sessionStorage.setItem('lockRequestsAfterTeardown', String(n));
    return n;
  };
  const teardown = (ev) => {
    if (ev.persisted || tearing) return;
    tearing = true;
    for (const p of [...pending]) p.reject(new DOMException('The operation was aborted.', 'AbortError'));
  };
  // Reject after sse-share's own pagehide handler, the order WebKit shows (its first rejection lands 20-30 ms later).
  const add = EventTarget.prototype.addEventListener;
  window.addEventListener = function (type, fn, opts) {
    add.call(this, type, fn, opts);
    if (type === 'pagehide' && window.LyraSseShare) add.call(this, 'pagehide', (ev) => teardown(ev));
  };
  const request = (name, opts, cb) => {
    if (typeof opts === 'function') { cb = opts; opts = {}; }
    if (tearing) {
      if (bump() > 50) return new Promise(() => {});
      return Promise.reject(new DOMException('The document is not fully active.', 'InvalidStateError'));
    }
    let entry;
    const out = new Promise((resolve, reject) => {
      entry = { reject };
      real.request(name, opts, cb).then(resolve, reject);
    });
    pending.add(entry);
    out.then(() => pending.delete(entry), () => pending.delete(entry));
    return out;
  };
  Object.defineProperty(navigator, 'locks', { configurable: true, value: { request, query: () => real.query() } });
})();
"""
LIVE = ("!document.querySelector('#main')?.hidden && document.querySelector('#live')?.classList.contains('on')"
        " && !!S.share")
AFTER = "Number(sessionStorage.getItem('lockRequestsAfterTeardown') || 0)"


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run browser tests')
class Task278E2ETests(unittest.TestCase):

  @classmethod
  def setUpClass(cls):
    if not find_chrome():
      raise RuntimeError(CHROME_REQUIRED)

  def setUp(self):
    self.board = SeededBoard()
    self.addCleanup(self.board.close)
    self.board.seed()
    self.proxy = QAProxy(self.board, browser_auth=True)
    self.addCleanup(self.proxy.close)

  def tab(self, chrome, signin=False):
    chrome.open_page(390, 844, mobile=True)
    chrome.send('Page.addScriptToEvaluateOnNewDocument', {'source': SETUP})
    chrome.navigate(self.proxy.base + '/')
    if signin:
      chrome.wait_for("!document.querySelector('#login').hidden && document.activeElement.matches('#login-form input')",
                      timeout=8)
      chrome.eval(f"document.querySelector('#login-user').value='owner';"
                  f"document.querySelector('#login-pass').value={json.dumps(PASSWORD)}")
      tbe.WiredBoardTests.board_click(chrome, '#login-submit')
    chrome.wait_for(LIVE, timeout=12)
    return chrome.session

  def until(self, chrome, sid, expr, timeout=8):
    chrome.session = sid
    return chrome.wait_for(expr, timeout=timeout)

  def reload(self, chrome, sid):
    """Reload one tab, then return how many lock requests its old document made after teardown and the
    seconds until the new document showed the live dot."""
    chrome.session = sid
    chrome.eval("window.oldDocument = true, sessionStorage.removeItem('lockRequestsAfterTeardown'), true")
    started = time.monotonic()
    chrome.send('Page.reload', {})
    chrome.wait_for('!window.oldDocument && ' + LIVE, timeout=12)
    return chrome.eval(AFTER), round(time.monotonic() - started, 2)

  def message_reaches(self, chrome, sids, body):
    self.board.owner.call('POST', '/api/v1/messages', {'to': self.board.ids['dario'], 'body': body})
    top = self.board.app.events.latest_id()
    for sid in sids:
      self.until(chrome, sid, f"Number(S.seenEventId) >= {top}")

  def test_an_unloading_tab_never_retries_or_takes_the_stream_lock(self):
    c = Chrome()
    self.addCleanup(c.close)
    # 1. A sole tab holds the lock. Its old document must not spin after teardown; the new one leads.
    a = self.tab(c, signin=True)
    self.until(c, a, "S.share?.isLeader() && !!S.es")
    after, ready = self.reload(c, a)
    self.assertEqual(after, 0, 'the sole tab retried the lock after teardown')
    self.until(c, a, "S.share?.isLeader() && !!S.es")
    self.assertLess(ready, 8)

    # 2. With a second tab queued behind it, reloading the leader hands the stream over once.
    b = self.tab(c)
    self.until(c, b, "S.share?.following && !S.es")
    after, ready = self.reload(c, a)
    self.assertEqual(after, 0, 'the reloading leader retried the lock after teardown')
    self.until(c, b, "S.share?.isLeader() && !!S.es", timeout=6)
    self.until(c, a, "S.share?.following && !S.es", timeout=6)
    self.message_reaches(c, (a, b), 'after the leader reloaded')

    # 3. A queued follower reloads: its abandoned request must not come back, and the leader keeps the stream.
    after, ready = self.reload(c, a)
    self.assertEqual(after, 0, 'the reloading follower retried the lock after teardown')
    self.until(c, a, "S.share?.following && !S.es", timeout=6)
    self.until(c, b, "S.share?.isLeader() && !!S.es")
    self.message_reaches(c, (a, b), 'after the follower reloaded')
    held = self.until(c, b, "navigator.locks.query().then(q => q.held.length)")
    self.assertEqual(held, 1)

    # 4. A pagehide that keeps the page for back/forward does not end sharing.
    c.session = b
    c.eval("window.dispatchEvent(new PageTransitionEvent('pagehide', { persisted: true })), true")
    time.sleep(0.5)
    self.assertTrue(c.eval("S.share?.isLeader() && !!S.es"))
    self.message_reaches(c, (a, b), 'after a back/forward pagehide')

    # 5. A reload behind a frozen leader: no answer to its vis within `answer` (600 ms here, 7 s by default), so
    #    it takes the lock on its own timer. The share poll keeps its default 5 s period and the silent-leader
    #    steal its 30 s, so neither can rescue a slow answer check.
    c.session = b
    c.send('Debugger.enable')
    c.send('Debugger.pause')
    c.session = a
    c.eval("window.oldDocument = true, sessionStorage.setItem('shareMs', JSON.stringify("
           "{ beat: 5000, check: 5000, steal: 30000, answer: 600, retry: 50, sleep: 60000 })), true")
    started = time.monotonic()
    c.send('Page.reload', {})
    # Task #330: while it waits for an answer the follower's dot does not flash offline (a live leader answers in
    # milliseconds); once the window passes unanswered it says offline, then live again on its own stream.
    self.until(c, a, "!window.oldDocument && !!S.share?.following", timeout=6)
    self.assertEqual(c.eval("[S.share.following, document.querySelector('#live .live-text').textContent !== 'offline']"), [True, True])
    self.until(c, a, "!window.oldDocument && S.share?.isLeader() && !!S.es && document.querySelector('#live').classList.contains('on')",
               timeout=6)
    self.assertLess(time.monotonic() - started, 3.0)
    log = c.eval("__liveLog")
    self.assertIn('offline', log, log)
    self.assertEqual(log[-1], 'live', log)
    c.session = b
    c.send('Debugger.resume')
    self.until(c, b, "S.share?.following && !S.es", timeout=6)
    self.message_reaches(c, (a, b), 'after the frozen leader lost the lock')

    # 6. A leader waking from a suspension drops a stream that went silent at once, instead of showing a green
    #    dot over stale data until the next 5 s watchdog check.
    c.session = a
    self.assertEqual(c.eval("window.staleEs = S.es; S.conn.lastBeat = Date.now() - 3 * 3600e3;"
                            " document.dispatchEvent(new Event('visibilitychange')); [S.conn.up, S.es === window.staleEs]"),
                     [False, False])
    self.until(c, a, "S.conn.up && !!S.es && S.es !== window.staleEs", timeout=8)
    self.message_reaches(c, (a, b), 'after the wake check')

    # 7. A follower whose leader goes silent shows offline after its stale span (600 ms here; the app's watchdog span
    #    by default, Task #330), before it steals the lock.
    c.session = a
    c.eval("window.oldDocument = true, sessionStorage.removeItem('shareMs'), true")
    c.send('Page.reload', {})
    self.until(c, a, "!window.oldDocument && S.share?.following && document.querySelector('#live').classList.contains('on')",
               timeout=8)
    self.until(c, b, "S.share?.isLeader() && !!S.es")
    c.session = b
    c.send('Debugger.pause')
    started = time.monotonic()
    self.until(c, a, "S.share.following && !document.querySelector('#live').classList.contains('on')", timeout=3)
    self.assertLess(time.monotonic() - started, 2.5)
    self.until(c, a, "S.share.isLeader() && !!S.es && document.querySelector('#live').classList.contains('on')", timeout=8)
    c.session = b
    c.send('Debugger.resume')
    self.until(c, b, "S.share?.following && !S.es", timeout=6)
    self.message_reaches(c, (a, b), 'after the silent leader was replaced')
    for sid in (a, b):
      c.session = sid
      self.assertEqual([e for e in c.console_problems() if not tbe.expected_login_401(e)], [])


  def test_a_leader_whose_stream_opened_before_sharing_started_reports_live(self):
    # The sharing script loads after first paint; when the boot stream has already opened by then, the leader must
    # report that stream as up, or every follower shows a false offline while events still arrive.
    self.proxy.qa.stall.append({'path': '/static/sse-share.js', 'ms': 1500, 'count': 1})
    c = Chrome()
    self.addCleanup(c.close)
    a = self.tab(c, signin=True)
    self.until(c, a, "S.share?.isLeader() && !!S.es")
    b = self.tab(c)
    self.until(c, b, "S.share?.following && !S.es")
    time.sleep(1.0)
    self.assertTrue(c.eval("document.querySelector('#live').classList.contains('on')"), 'the follower shows a false offline')
    self.message_reaches(c, (a, b), 'with a late sharing start')
    c.session = b
    self.assertTrue(c.eval("document.querySelector('#live').classList.contains('on')"))


if __name__ == '__main__':
  unittest.main()
