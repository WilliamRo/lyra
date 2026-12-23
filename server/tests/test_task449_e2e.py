"""Headless Chromium E2E tests for Task #449: a comment window is never blank.

A widget kept open from the Atrium can belong to a message far outside the loaded page of its chat. Its comment window
then takes the message from the widget, from the selection, or from the server, and says so when none of them has it.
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
from cdp import CHROME_REQUIRED, Chrome, find_chrome  # noqa: E402
from test_task424_e2e import (  # noqa: E402
  _click_at, _click_el, _eval_in_widget_frame, _frame_page_pt, _press, _select_in_frame, _set_textarea,
)

HTML = '<!doctype html><html><body><p>Faraway widget phrase to quote</p><p>Second line of text</p></body></html>'
PANEL = '.float-shell .comment-panel'
DRAFT = '.float-shell .comment-draft-input'

# Every frame in which the open comment window has nothing in it, and every read of one message.
WATCH = """
  window.__errs = [];
  window.__blank = 0;
  window.addEventListener('error', (e) => window.__errs.push(String(e.message || e.error || e)));
  window.addEventListener('unhandledrejection', (e) => window.__errs.push(String(e.reason || e)));
  (function tick() {
    const p = document.querySelector('.float-shell .comment-panel');
    if (p && !p.textContent.trim() && !p.querySelector('textarea')) window.__blank += 1;
    requestAnimationFrame(tick);
  })();
  window.__reads = [];
  window.__mode = 'ok';                       // 'ok', 'hold' (wait for __release()) or 'fail'
  const realFetch = window.fetch;
  window.fetch = function (url, opts) {
    const u = String(url && url.url || url);
    if (!/\\/messages\\?around=\\d+&limit=1$/.test(u)) return realFetch.apply(this, arguments);
    window.__reads.push(u);
    if (window.__mode === 'fail') {
      return Promise.resolve(new Response('{"error":"unavailable","message":"Try later"}',
        { status: 503, headers: { 'Content-Type': 'application/json' } }));
    }
    if (window.__mode === 'hold') {
      return new Promise((go) => { window.__release = go; }).then(() => realFetch.apply(this, arguments));
    }
    return realFetch.apply(this, arguments);
  };
"""


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task449E2E(unittest.TestCase):
  @classmethod
  def setUpClass(cls):
    if not find_chrome():
      raise RuntimeError(CHROME_REQUIRED)

  def setUp(self):
    self.home = board.SeededBoard()
    self.addCleanup(self.home.close)
    self.home.seed()
    self.owner = self.home.owner
    self.dario = self.home.agents['dario']                    # leads the task: the default when a sender is unknown
    self.gem = self.home.agents['gem']                        # sends the widget: the right default
    self.cid = self.home.task_conv
    self.other_cid = self.owner.call('POST', '/api/v1/messages', {
      'to': self.dario.pid, 'body': 'Another chat'})['message']['conversation_id']

  def _widget(self, title='Faraway', private_states=None):
    payload = {'html': HTML, 'mode': 'live', 'title': title, 'summary': 'Summary', 'height_hint': 240, 'public': {}}
    if private_states:
      payload['private_states'] = private_states
    return self.gem.call('POST', f'/api/v1/conversations/{self.cid}/widgets', payload)['message']['id']

  def _bury(self, n=60):
    """Newer messages push the widget's own message out of the first page the board loads."""
    now = time.time()
    owner = self.home.app.db.one("SELECT id FROM principals WHERE kind='owner'")[0]
    with self.home.app.db.tx() as c:
      for i in range(n):
        c.execute('INSERT INTO messages(conversation_id,sender_id,recipient_id,body,mode,priority,state,created_at) '
                  "VALUES (?,?,?,?,'queue',0,'delivered',?)", (self.cid, self.dario.pid, owner, f'Later {i}', now + i / 1000))

  def _page(self, width=1440, height=900, theme='light', conv=None):
    phone = width < 640
    c = Chrome().open_page(width, height, mobile=phone)
    self.addCleanup(c.close)
    c.send('Emulation.setDeviceMetricsOverride', {
      'width': width, 'height': height, 'deviceScaleFactor': 1, 'mobile': phone})
    feats = [{'name': 'prefers-color-scheme', 'value': theme}]
    if phone:
      feats.append({'name': 'pointer', 'value': 'coarse'})
    c.send('Emulation.setEmulatedMedia', {'features': feats})
    c.send('Page.addScriptToEvaluateOnNewDocument', {'source': WATCH})
    name, _, val = self.owner.cookie.partition('=')
    c.send('Network.setCookie', {'name': name, 'value': val, 'domain': '127.0.0.1', 'path': '/'})
    c.navigate(self.home.base + '/')
    c.wait_for('!!S.board', timeout=12)
    c.eval(f'document.documentElement.dataset.theme = {json.dumps(theme)}')
    target = conv or self.cid
    c.eval(f'{{ setTab("chats"); openConv({target}); }}')
    c.wait_for(f'S.conv?.id === {target} && S.msgsConvId === {target} && S.msgs.length > 0', timeout=12)
    c.eval('void ensureComments()')
    c.wait_for('!!commentsUI', timeout=8)
    return c

  def _float(self, c, mid):
    c.eval(f'void floatWidgetById({mid}, {{ convId: {self.cid} }})')
    c.wait_for(f'document.querySelector(\'.lw-card[data-widget-mid="{mid}"]\')?.dataset.state === "ready"', timeout=12)

  def _comment(self, c, mid, text='Faraway widget phrase'):
    _select_in_frame(c, mid, text)
    c.wait_for('!!document.querySelector(".lw-sel-btn:popover-open")', timeout=6)
    _click_el(c, '.lw-sel-btn')

  def _draft(self, c):
    c.wait_for(f'!!document.querySelector("{DRAFT}")', timeout=6)
    c.wait_for('!!document.querySelector(".float-shell .comment-recipient")', timeout=6)     # the agents are read first
    return c.eval(f"""(() => {{
      const p = document.querySelector({json.dumps(PANEL)}), r = (s) => {{
        const b = p.querySelector(s)?.getBoundingClientRect(); return !!b && b.width > 0 && b.height > 0; }};
      return {{ quote: p.querySelector('.comment-quote-text')?.textContent, input: r('textarea'), send: r('.comment-send-btn'),
        to: p.querySelector('.comment-recipient-text')?.textContent || null,
        target: Number(p.querySelector('.comment-draft-box').dataset.targetId) || null,
        warn: !!p.querySelector('.comment-private-warn'),
        focused: document.activeElement === p.querySelector('textarea'),
        title: document.querySelector('.float-shell .comment-head-title')?.textContent }};
    }})()""")

  def _threads(self, mid, cid=None):
    rows = self.owner.call('GET', f'/api/v1/conversations/{cid or self.cid}/messages?around={mid}&limit=1')['messages']
    return next(m for m in rows if m['id'] == mid)['comment_threads']

  def _clean(self, c):
    self.assertEqual(c.eval('window.__errs'), [])
    self.assertEqual(c.eval('window.__blank'), 0, 'the comment window was blank')

  def _ctx(self, mid, **extra):
    return json.dumps(dict({'messageId': mid, 'anchorKind': 'widget', 'quoteText': 'Faraway widget phrase', 'coords': {}},
                           **extra))

  def test_01_comment_on_a_widget_whose_message_is_not_loaded(self):
    mid = self._widget()
    self._bury()
    for n, theme in enumerate(('light', 'dark')):
      with self.subTest(theme=theme):
        c = self._page(theme=theme)
        self.assertFalse(c.eval(f'!!currentMsg({mid})'))
        self._float(c, mid)
        c.wait_for(f'!!document.querySelector(\'.lw-card[data-widget-mid="{mid}"]\')._lw.m.sender', timeout=6)
        if theme == 'light':
          self._comment(c, mid)
        else:                                                                # the same from the right-click menu
          r = _select_in_frame(c, mid, 'Second line of text')
          pt = _frame_page_pt(c, mid, r['left'] + r['width'] / 2, r['top'] + r['height'] / 2)
          _click_at(c, pt['x'], pt['y'], button='right')
          c.wait_for('!!document.querySelector(".lw-sel-menu:popover-open")', timeout=6)
          _click_el(c, '.lw-sel-menu [data-act="comment-widget-sel"]')
        got = self._draft(c)
        self.assertEqual(got, {'quote': 'Faraway widget phrase' if theme == 'light' else 'Second line of text',
                               'input': True, 'send': True, 'to': 'To Gem', 'target': self.gem.pid, 'warn': False,
                               'focused': True, 'title': 'New comment'})
        _set_textarea(c, DRAFT, f'Note {theme}')
        c.eval('window.__mode = "hold"')                                     # the widget's own re-read is still out
        _click_el(c, '.float-shell .comment-send-btn')
        c.wait_for(f'document.querySelector(".float-shell .comment-messages")?.textContent.includes("Note {theme}")', timeout=8)
        self.assertTrue(c.eval('!!document.querySelector(".float-shell .comment-reply-input")'))
        th = self._threads(mid)
        self.assertEqual(len(th), n + 1)
        self.assertEqual((th[n]['parent_message_id'], th[n]['conversation_id'], th[n]['anchor_kind']), (mid, self.cid, 'widget'))
        self.assertEqual(th[n]['default_target']['id'], self.gem.pid)
        # The widget knows the new thread at once, and the frame marks it as the open one.
        self.assertEqual(c.eval(f'document.querySelector(\'.lw-card[data-widget-mid="{mid}"]\')._lw.commentThreads.length'), n + 1)
        c.eval('{ window.__mode = "ok"; window.__release?.(); }')
        self._clean(c)
        if n == 0:
          c.close()
    # With two threads the widget's comment button lists both; each opens, and Back returns to the list.
    _press(c, 'Escape', 'Escape', 27)
    c.wait_for('!document.querySelector(".float-shell")', timeout=6)
    _click_el(c, f'.lw-card[data-widget-mid="{mid}"] .lw-comment-btn')
    c.wait_for('document.querySelectorAll(".float-shell .comment-choice").length === 2', timeout=6)
    _click_el(c, '.float-shell .comment-choice')
    c.wait_for('document.querySelector(".float-shell .comment-messages")?.textContent.includes("Note light")', timeout=8)
    # A reply that arrives while the thread is open, then one of our own, then dismissing it.
    self.dario.call('POST', f'/api/v1/comments/{th[0]["id"]}/messages', {'body': 'Agent answer'})
    c.wait_for('document.querySelector(".float-shell .comment-messages")?.textContent.includes("Agent answer")', timeout=8)
    _set_textarea(c, '.float-shell .comment-reply-input', 'Owner reply')
    _click_el(c, '.float-shell .comment-reply-form .comment-send-btn')
    c.wait_for('document.querySelector(".float-shell .comment-messages")?.textContent.includes("Owner reply")', timeout=8)
    _click_el(c, '.float-shell .comment-back')
    c.wait_for('document.querySelectorAll(".float-shell .comment-choice").length === 2', timeout=6)
    _click_el(c, '.float-shell .comment-choice')
    c.wait_for('!!document.querySelector(".float-shell .comment-dismiss")', timeout=6)
    _click_el(c, '.float-shell .comment-dismiss')
    c.wait_for('!document.querySelector(".float-shell")', timeout=6)
    c.wait_for(f'document.querySelector(\'.lw-card[data-widget-mid="{mid}"] .lw-comment-num\').textContent === "1"', timeout=6)
    self.assertEqual(c.eval('window.__reads.length'), len([r for r in c.eval('window.__reads') if f'around={mid}&' in r]))
    self._clean(c)

  def test_02_an_id_given_as_text_opens_the_same_windows(self):
    mid = self._widget()
    tid = self.dario.call('POST', f'/api/v1/messages/{mid}/comments', {
      'quote_text': 'Second line of text', 'anchor_kind': 'widget', 'body': 'First thread'})['thread']['id']
    c = self._page()
    for loaded in (True, False):
      with self.subTest(loaded=loaded):
        if not loaded:
          self._bury()
          c.close()
          c = self._page()
          self._float(c, mid)
        self.assertEqual(c.eval(f'!!currentMsg({mid})'), loaded)
        for given in (str(mid), mid):                                        # one draft, however its id was written
          c.eval(f'commentsUI.openCreate({self._ctx(given)})')
          self.assertEqual(self._draft(c)['quote'], 'Faraway widget phrase')
          if given != mid:
            _set_textarea(c, DRAFT, 'Kept text')
            pend = c.eval(f'[commentsUI.getWidgetHighlights("{mid}"), commentsUI.getWidgetHighlights({mid})].map(h => h.pending?.quote_text)')
            self.assertEqual(pend, ['Faraway widget phrase'] * 2)
        self.assertEqual(c.eval(f'document.querySelector("{DRAFT}").value'), 'Kept text')
        c.eval(f'commentsUI.refreshWidgetStatus("{mid}")')
        self.assertEqual(c.eval(f'document.querySelector("{DRAFT}").value'), 'Kept text')
        c.eval(f'commentsUI.openThreadById("{mid}", {tid})')
        c.wait_for('document.querySelector(".float-shell .comment-messages")?.textContent.includes("First thread")', timeout=8)
        self.assertEqual(c.eval(f'commentsUI.getWidgetHighlights("{mid}").activeTid'), tid)
        th = json.dumps(self._threads(mid))
        c.eval(f'commentsUI.openList({{ id: "{mid}", conversation_id: {self.cid}, comment_threads: {th} }}, {th}, null, null)')
        c.wait_for('document.querySelector(".float-shell .comment-messages")?.textContent.includes("First thread")', timeout=8)
        c.eval('commentsUI.hide()')
        self._clean(c)

  def test_03_another_chats_widget_stays_in_its_own_chat(self):
    owner_pid = self.home.app.db.one("SELECT id FROM principals WHERE kind='owner'")[0]
    mid = self._widget(private_states={str(owner_pid): {'hand': 'AK'}})
    self._bury()
    c = self._page(conv=self.other_cid)
    self._float(c, mid)
    c.wait_for(f'!!document.querySelector(\'.lw-card[data-widget-mid="{mid}"]\')._lw.m.sender', timeout=6)
    self._comment(c, mid)
    got = self._draft(c)
    self.assertEqual((got['warn'], got['target'], got['focused']), (True, self.gem.pid, True))
    _set_textarea(c, DRAFT, 'From the other chat')
    _click_el(c, '.float-shell .comment-send-btn')
    c.wait_for('document.querySelector(".float-shell .comment-messages")?.textContent.includes("From the other chat")', timeout=8)
    self.assertEqual([(t['parent_message_id'], t['conversation_id']) for t in self._threads(mid)], [(mid, self.cid)])
    _press(c, 'Escape', 'Escape', 27)
    c.wait_for('!document.querySelector(".float-shell")', timeout=6)
    # The open chat's own controller never takes the message from that widget: it asks its own chat, which says no.
    c.eval(f'commentsUI.openCreate({self._ctx(mid)})')
    c.wait_for('!!document.querySelector(".float-shell .comment-retry")', timeout=8)
    self.assertFalse(c.eval(f'!!document.querySelector("{DRAFT}")'))
    self.assertIn(f'/conversations/{self.other_cid}/messages?around={mid}&limit=1', c.eval('window.__reads.at(-1)'))
    c.eval('commentsUI.hide()')
    # Back in the widget's own chat the main controller takes over, with the same warning.
    c.eval(f'openConv({self.cid})')
    c.wait_for(f'S.msgsConvId === {self.cid} && S.msgs.length > 0', timeout=8)
    self._comment(c, mid, 'Second line of text')
    got = self._draft(c)
    self.assertEqual((got['quote'], got['warn'], got['target']), ('Second line of text', True, self.gem.pid))
    self._clean(c)

  def test_04_a_message_nobody_has_is_read_and_a_failed_read_can_be_retried(self):
    mid = self._widget()
    self._bury()
    c = self._page()
    self.assertEqual(c.eval('document.querySelectorAll(".lw-card").length'), 0)
    # Loading: said in the window, drawn when it arrives, with the cursor in the text box.
    c.eval('window.__mode = "hold"')
    c.eval(f'commentsUI.openCreate({self._ctx(mid)})')
    c.wait_for('document.querySelector(".float-shell .comment-load-status")?.textContent === "Loading message\\u2026"', timeout=6)
    self.assertEqual(c.eval('document.querySelector(".float-shell .comment-head-title").textContent'), 'New comment')
    self.assertEqual(c.eval('window.__reads'), [f'/api/v1/conversations/{self.cid}/messages?around={mid}&limit=1'])
    c.eval('{ window.__mode = "ok"; window.__release(); }')
    got = self._draft(c)
    self.assertEqual((got['quote'], got['target'], got['focused']), ('Faraway widget phrase', self.gem.pid, True))
    c.eval('commentsUI.hide()')
    # Failing: refreshes of the board leave it alone, and Retry reads again.
    for theme in ('light', 'dark'):
      with self.subTest(theme=theme):
        c.eval(f'document.documentElement.dataset.theme = {json.dumps(theme)}')
        c.eval('{ window.__reads = []; window.__mode = "fail"; }')
        c.eval(f'commentsUI.openCreate({self._ctx(mid)})')
        c.wait_for('!!document.querySelector(".float-shell .comment-retry")', timeout=6)
        self.assertIn('Could not load this message.', c.eval('document.querySelector(".float-shell [role=alert]").textContent'))
        for _ in range(3):
          c.eval('commentsUI.syncVisibleThreads()')
        self.assertEqual(c.eval('window.__reads.length'), 1)
        _click_el(c, '.float-shell .comment-retry')                          # still failing
        c.wait_for('window.__reads.length === 2 && !!document.querySelector(".float-shell .comment-retry")', timeout=6)
        c.eval('window.__mode = "ok"')
        _click_el(c, '.float-shell .comment-retry')
        got = self._draft(c)
        self.assertEqual((got['quote'], got['target'], got['focused']), ('Faraway widget phrase', self.gem.pid, True))
        self.assertEqual(c.eval('window.__reads.length'), 3)
        c.eval('commentsUI.hide()')
    # An answer for a chat that was left, or for a window that was closed, opens nothing.
    for leave in (f'openConv({self.other_cid})', 'commentsUI.hide()'):
      with self.subTest(leave=leave):
        c.eval(f'openConv({self.cid})')
        c.wait_for(f'S.msgsConvId === {self.cid}', timeout=8)
        c.eval('window.__mode = "hold"')
        c.eval(f'commentsUI.openCreate({self._ctx(mid)})')
        c.wait_for('!!document.querySelector(".float-shell .comment-load-status")', timeout=6)
        c.eval(leave)
        c.wait_for('!document.querySelector(".float-shell")', timeout=6)
        c.eval('{ window.__mode = "ok"; window.__release(); }')
        time.sleep(0.3)
        self.assertFalse(c.eval('!!document.querySelector(".float-shell")'))
    self._clean(c)

  def test_05_a_message_that_does_not_match_is_not_used(self):
    mid = self._widget()
    self._bury()
    c = self._page()
    wrong = {'sender': {'id': self.dario.pid, 'kind': 'agent', 'display_name': 'Dario', 'handle': 'dario'},
             'comment_threads': []}
    for name, extra in (('id', {'id': mid + 1, 'conversation_id': self.cid}),
                        ('conversation', {'id': mid, 'conversation_id': self.other_cid})):
      with self.subTest(mismatch=name):
        c.eval('window.__reads = []')
        c.eval(f'commentsUI.openCreate({self._ctx(mid, parentMsg=dict(wrong, **extra))})')
        self.assertEqual(self._draft(c)['target'], self.gem.pid)              # the real sender, as the server says
        self.assertEqual(c.eval('window.__reads.length'), 1)
        c.eval('commentsUI.hide()')
    # A copy that does match is enough, and nothing is read.
    c.eval('window.__reads = []')
    good = dict(wrong, id=str(mid), conversation_id=self.cid)
    c.eval(f'commentsUI.openCreate({self._ctx(mid, parentMsg=good)})')
    self.assertEqual(self._draft(c)['target'], self.dario.pid)
    self.assertEqual(c.eval('window.__reads.length'), 0)
    self._clean(c)

  def test_06_phone_sheet_and_the_thread_after_it(self):
    mid = self._widget()
    self._bury()
    c = self._page(390, 844, theme='dark')
    c.eval(f'commentsUI.openCreate({self._ctx(mid)})')
    c.wait_for('!!document.querySelector("#comment-sheet[open]")', timeout=6)
    c.wait_for('document.querySelector("#comment-sheet .comment-recipient")?.textContent.includes("Gem")', timeout=6)
    self.assertEqual(c.eval('document.querySelector("#comment-sheet-quote").textContent.trim()'), 'Faraway widget phrase')
    _set_textarea(c, '#comment-sheet-body', 'From the phone')
    c.eval('document.getElementById("comment-sheet-send").click()')
    c.wait_for('document.querySelector(".float-shell .comment-messages")?.textContent.includes("From the phone")', timeout=8)
    self.assertEqual([t['default_target']['id'] for t in self._threads(mid)], [self.gem.pid])
    self._clean(c)

  def test_07_the_default_recipient_waits_for_the_sender_and_a_choice_stays(self):
    mid = self._widget()
    self._bury()
    c = self._page()
    c.eval('window.__mode = "hold"')                                          # the widget opens before its sender is known
    self._float(c, mid)
    self._comment(c, mid)
    self.assertEqual(self._draft(c)['target'], self.dario.pid)
    _set_textarea(c, DRAFT, 'Typing already')
    c.eval('{ window.__mode = "ok"; window.__release(); }')
    c.wait_for(f'document.querySelector(".float-shell .comment-draft-box").dataset.targetId === "{self.gem.pid}"', timeout=6)
    self.assertEqual(c.eval(f'document.querySelector("{DRAFT}").value'), 'Typing already')
    _click_el(c, '.float-shell .comment-recipient')
    c.wait_for('document.querySelectorAll(".comment-recipient-opt").length > 1', timeout=6)
    c.eval('[...document.querySelectorAll(".comment-recipient-opt")].find(o => o.textContent.includes("Dario")).click()')
    c.wait_for(f'document.querySelector(".float-shell .comment-draft-box").dataset.targetId === "{self.dario.pid}"', timeout=6)
    c.eval(f'{{ commentsUI.refreshWidgetStatus({mid}); commentsUI.syncVisibleThreads(); }}')
    self.assertEqual(self._draft(c)['target'], self.dario.pid)
    # The chosen recipient is the one the comment goes to.
    _click_el(c, '.float-shell .comment-send-btn')
    c.wait_for('document.querySelector(".float-shell .comment-messages")?.textContent.includes("Typing already")', timeout=8)
    self.assertEqual(self._threads(mid)[0]['default_target']['id'], self.dario.pid)
    self._clean(c)

  def test_08_a_draft_outlives_the_page_its_message_was_on(self):
    mid = self._widget()
    c = self._page()
    self.assertTrue(c.eval(f'!!currentMsg({mid})'))
    c.eval(f'commentsUI.openCreate({self._ctx(mid)})')
    self._draft(c)
    _set_textarea(c, DRAFT, 'Half a thought')
    c.eval('window.__reads = []')
    c.eval(f'{{ S.msgs = S.msgs.filter(m => m.id !== {mid}); widgetsUI?.closeRuntime?.({mid}); commentsUI.syncVisibleThreads(); }}')
    got = self._draft(c)
    self.assertEqual((got['quote'], got['target']), ('Faraway widget phrase', self.gem.pid))
    self.assertEqual(c.eval(f'document.querySelector("{DRAFT}").value'), 'Half a thought')
    self.assertEqual(c.eval('window.__reads.length'), 0)
    self._clean(c)


if __name__ == '__main__':
  unittest.main()
