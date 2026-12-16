"""Chrome E2E tests for Task #328: typing in the composer stays light.

Covers the draft written after 300 ms of quiet and at once on blur, a hidden page, pagehide, a chat switch and a
send; an IME composition holding back the route line and the @mention list until it commits; live events arriving
while the owner types (the refresh runs within a second, the composer redraws only after the keys stop, and focus,
caret and text survive); and a caret moving in the composer costing the comment pill no viewport or geometry read.
"""

import json
import os
from pathlib import Path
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

# Page helpers: type like a keyboard (value, caret, one input event), wait two frames, read the stored draft.
HELPERS = """(() => {
  const ta = () => document.getElementById('compose-body');
  window.__t = {
    ta,
    type(text, opts) {
      const b = ta();
      b.focus();
      b.value = text;
      b.setSelectionRange(text.length, text.length);
      b.dispatchEvent(new InputEvent('input', Object.assign({ bubbles: true }, opts || {})));
    },
    frames: () => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(() => r(true)))),
    sleep: (ms) => new Promise((r) => setTimeout(() => r(true), ms)),
    draft(key) {
      const raw = localStorage.getItem(key || draftKey());
      return raw ? JSON.parse(raw).text : null;
    },
    route: () => { const el = document.getElementById('compose-route'); return el.hidden ? '' : el.textContent; },
  };
  return true;
})()"""


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task328E2E(unittest.TestCase):

  @classmethod
  def setUpClass(cls):
    if not find_chrome():
      raise RuntimeError(CHROME_REQUIRED)
    cls.board = SeededBoard()
    cls.board.seed()
    cls.proxy = QAProxy(cls.board)
    b = cls.board.owner.call('GET', '/api/v1/board')
    project = next(p for p in b['projects'] if p['id'] == cls.board.project_id)
    cls.project_conv = project['conversation_id']
    cls.task_conv = next(t['conversation_id'] for t in project['tasks'] if t.get('conversation_id'))

  @classmethod
  def tearDownClass(cls):
    cls.proxy.close()
    cls.board.close()

  def _page(self, width=1440, height=900, conv=None):
    c = Chrome().open_page(width, height, mobile=width < 960)
    self.addCleanup(c.close)
    qa_shots._start(c, self.proxy.base)
    c.eval(HELPERS)
    thread = " && document.querySelectorAll('#messages .msg').length > 0" if conv is None else ''
    conv = self.board.conv['dario'] if conv is None else conv
    c.eval(f"openConv({int(conv)}, {{user: true}})")
    c.wait_for(f"S.conv && S.conv.id === {int(conv)} && !document.getElementById('composer').hidden" + thread, timeout=10)
    c.eval("__t.type(''), __t.ta().blur(), true")       # start every test from an empty, saved composer
    return c

  def _clean_console(self, c, allow=()):
    errs = [e for e in c.console_problems()
            if not board_e2e.expected_login_401(e) and not any(a in e for a in allow)]
    self.assertEqual(errs, [], errs)

  # --- 1. the draft ---------------------------------------------------------------------------------------------

  def test_draft_waits_for_quiet_and_flushes_on_blur_hide_switch_and_send(self):
    c = self._page()
    dario, gem = self.board.conv['dario'], self.board.conv['gem']
    # i. A burst of keys writes nothing at once (Send answers at once), then exactly one draft.
    c.eval("""(() => {
      window.__writes = 0;
      const set = Storage.prototype.setItem;
      Storage.prototype.setItem = function (k, v) { if (String(k).includes('.draft.')) window.__writes += 1; return set.call(this, k, v); };
      return true;
    })()""")
    st = c.eval("""(async () => {
      const send0 = document.getElementById('compose-send').disabled;
      for (const text of ['d', 'dr', 'dra', 'draf', 'draft', 'draft ', 'draft o', 'draft on', 'draft one']) { __t.type(text); await __t.sleep(20); }
      return { send0, send: document.getElementById('compose-send').disabled, stored: __t.draft(), writes: window.__writes,
               hint: document.getElementById('draft-hint').textContent };
    })()""")
    self.assertEqual((st['send0'], st['send'], st['stored'], st['writes'], st['hint']), (True, False, None, 0, ''), st)
    c.wait_for("__t.draft() === 'draft one' && document.getElementById('draft-hint').textContent === 'Draft saved'", timeout=3)
    self.assertEqual(c.eval("window.__writes"), 1)
    # The composer grows on the next frame, and both pills still sit 10 px above it.
    st = c.eval("""(async () => {
      __t.type('one\\ntwo\\nthree\\nfour\\nfive');
      const before = __t.ta().offsetHeight;
      await __t.frames();
      const want = document.getElementById('composer').offsetHeight + 10 + 'px';
      const pills = ['new-pill', 'latest-pill'].map((id) => getComputedStyle(document.getElementById(id)).bottom);
      const st = { before, tall: __t.ta().offsetHeight, want, pills };
      __t.type('draft one');
      await __t.frames();
      st.shrunk = __t.ta().offsetHeight;
      st.pillsAfter = ['new-pill', 'latest-pill'].map((id) => getComputedStyle(document.getElementById(id)).bottom);
      st.wantAfter = document.getElementById('composer').offsetHeight + 10 + 'px';
      return st;
    })()""")
    self.assertGreater(st['tall'], st['before'] + 40, st)
    self.assertEqual(st['pills'], [st['want'], st['want']], st)
    self.assertEqual((st['shrunk'], st['pillsAfter']), (st['before'], [st['wantAfter'], st['wantAfter']]), st)
    # ii. Blur, a hidden page and pagehide each write the pending draft in the same task.
    self.assertEqual(c.eval("(__t.type('draft blur'), __t.ta().blur(), __t.draft())"), 'draft blur')
    self.assertEqual(c.eval("""(() => {
      __t.type('draft hidden');
      const before = __t.draft();
      Object.defineProperty(document, 'hidden', { get: () => true, configurable: true });
      document.dispatchEvent(new Event('visibilitychange'));
      delete document.hidden;
      return [before, __t.draft()];
    })()"""), ['draft blur', 'draft hidden'])
    self.assertEqual(c.eval("(__t.type('draft pagehide'), window.dispatchEvent(new PageTransitionEvent('pagehide')), __t.draft())"),
                     'draft pagehide')
    # iii. Switching chats in the same task keeps the text with the chat it was typed in.
    st = c.eval(f"""(() => {{
      __t.type('draft for dario');
      const key = draftKey();
      openConv({int(gem)}, {{ user: true }});
      return {{ old: __t.draft(key), here: __t.ta().value, hereKey: draftKey() !== key }};
    }})()""")
    self.assertEqual((st['old'], st['hereKey']), ('draft for dario', True), st)
    self.assertNotEqual(st['here'], 'draft for dario', st)
    c.eval("__t.sleep(450)")
    self.assertNotEqual(c.eval("__t.draft()"), 'draft for dario')          # no late write lands on the other chat
    c.eval(f"openConv({int(dario)}, {{user: true}})")
    c.wait_for(f"S.conv && S.conv.id === {int(dario)} && __t.ta().value === 'draft for dario'", timeout=8)
    # iv. A send in the same task as the last key posts the text and leaves no draft behind.
    body = 'Task 328 sends the typed text'
    c.eval(f"(__t.type({json.dumps(body)}), document.getElementById('composer').requestSubmit(), true)")
    c.wait_for(f"[...document.querySelectorAll('#messages .msg')].some((m) => m.textContent.includes({json.dumps(body)}))"
               " && __t.ta().value === '' && !S.sending", timeout=8)
    c.eval("__t.sleep(450)")
    self.assertEqual(c.eval("[__t.draft(), __t.ta().value, document.getElementById('draft-hint').textContent]"), [None, '', ''])
    self._clean_console(c)

  # --- 2. IME ---------------------------------------------------------------------------------------------------

  def test_ime_composition_holds_route_and_mentions_until_it_commits(self):
    c = self._page(conv=self.project_conv)
    c.wait_for("__t.route() !== ''", timeout=8)
    handle = c.eval("groupInfo().members.map((m) => agentById(m.id) || m).find((m) => m.handle).handle")
    route0 = c.eval("__t.route()")
    self.assertNotIn('To:', route0)
    # i. While composing: Send answers, the text stays, the mention list and the route line wait.
    st = c.eval(f"""(async () => {{
      const b = __t.ta();
      b.focus();
      b.dispatchEvent(new CompositionEvent('compositionstart', {{ bubbles: true }}));
      __t.type('@' + {json.dumps(handle)}.slice(0, 2), {{ isComposing: true }});
      await __t.frames();
      const mid = {{ open: S.mention.open, listHidden: document.getElementById('mention-list').hidden, route: __t.route(),
                    send: document.getElementById('compose-send').disabled, value: b.value }};
      __t.type('@' + {json.dumps(handle)} + ' 你好', {{ isComposing: true }});
      await __t.frames();
      mid.route2 = __t.route();
      // ii. The commit: route, mention state and draft are current before the handler returns.
      b.dispatchEvent(new CompositionEvent('compositionend', {{ bubbles: true, data: '你好' }}));
      return {{ mid, value: b.value, route: __t.route(), draft: __t.draft(), focus: document.activeElement === b,
               caret: [b.selectionStart, b.selectionEnd] }};
    }})()""")
    mid, text = st['mid'], f'@{handle} 你好'
    self.assertEqual((mid['open'], mid['listHidden'], mid['route'], mid['route2'], mid['send']), (False, True, route0, route0, False), st)
    self.assertEqual(mid['value'], '@' + handle[:2], st)
    self.assertEqual((st['value'], st['draft'], st['focus'], st['caret']), (text, text, True, [len(text), len(text)]), st)
    self.assertIn('To:', st['route'], st)
    self.assertIn('@' + handle, st['route'], st)
    # iii. A commit that ends inside a mention opens the list; plain typing opens it on the next frame.
    st = c.eval(f"""(async () => {{
      const b = __t.ta();
      b.dispatchEvent(new CompositionEvent('compositionstart', {{ bubbles: true }}));
      __t.type('@' + {json.dumps(handle)}.slice(0, 2), {{ isComposing: true }});
      await __t.frames();
      const during = S.mention.open;
      b.dispatchEvent(new CompositionEvent('compositionend', {{ bubbles: true }}));
      const after = S.mention.open && !document.getElementById('mention-list').hidden;
      __t.type('plain');
      await __t.frames();
      const closed = !S.mention.open;
      __t.type('@');
      const sync = S.mention.open;
      await __t.frames();
      return {{ during, after, closed, sync, next: S.mention.open }};
    }})()""")
    self.assertEqual(st, {'during': False, 'after': True, 'closed': True, 'sync': False, 'next': True}, st)
    c.eval("(__t.type(''), __t.ta().blur(), true)")
    self._clean_console(c)

  # --- 3. live events while typing -------------------------------------------------------------------------------

  def test_live_events_while_typing_refresh_within_a_second_and_spare_the_composer(self):
    c = self._page()
    board = self.board
    # i. Events 100 ms apart for 2.6 s: the old trailing debounce ran nothing until they stopped.
    runs = c.eval("""(async () => {
      const real = runRefresh, t0 = performance.now(), runs = [];
      window.runRefresh = function () { runs.push(Math.round(performance.now() - t0)); return real.apply(this, arguments); };
      await new Promise((done) => {
        let n = 0;
        const id = setInterval(() => { schedule({ presence: true }); if (++n >= 26) { clearInterval(id); done(); } }, 100);
      });
      const during = runs.slice();
      await __t.sleep(400);
      window.runRefresh = real;
      return { during, all: runs };
    })()""")
    self.assertGreaterEqual(len(runs['during']), 2, runs)
    self.assertLessEqual(runs['during'][0], 1350, runs)
    self.assertTrue(all(b - a >= 900 for a, b in zip(runs['during'], runs['during'][1:])), runs)
    self.assertEqual(len(runs['all']), len(runs['during']) + 1, runs)       # and one trailing run for the rest
    # ii. A live refresh asks for a composer redraw while the owner types: it waits for 500 ms of quiet, once.
    st = c.eval("""(async () => {
      const real = renderComposer, t0 = performance.now(), draws = [], keys = [];
      window.renderComposer = function () { draws.push(Math.round(performance.now() - t0)); return real.apply(this, arguments); };
      for (let i = 1; i <= 8; i++) {
        __t.type('typing '.repeat(i));
        keys.push(Math.round(performance.now() - t0));
        renderComposerIdle();
        await __t.sleep(120);
      }
      const whileTyping = draws.length;
      await __t.sleep(700);
      const settled = draws.slice();
      __t.ta().blur();
      renderComposerIdle();                       // nobody is typing: it draws at once
      const idle = draws.length - settled.length;
      window.renderComposer = real;
      return { whileTyping, settled, lastKey: keys[keys.length - 1], idle };
    })()""")
    self.assertEqual((st['whileTyping'], len(st['settled']), st['idle']), (0, 1, 1), st)
    self.assertGreaterEqual(st['settled'][0] - st['lastKey'], 480, st)
    # iii. Real events: another agent starts working and Dario answers in the open chat while the owner types.
    ask = board.owner.call('POST', '/api/v1/messages', {'to': board.ids['gem'], 'body': 'Task 328: please look at the queue.'})['message']
    c.eval("""(() => {
      const b = __t.ta();
      b.__same = true;
      const real = renderComposer, t0 = performance.now();
      window.__live = { draws: [], keys: [], t0 };
      window.renderComposer = function () { __live.draws.push(Math.round(performance.now() - t0)); return real.apply(this, arguments); };
      window.__typing = (async () => {
        for (let i = 1; i <= 16; i++) {
          const text = 'live draft ' + 'x'.repeat(i);
          b.focus();
          b.value = text;
          b.setSelectionRange(4, 4);
          b.dispatchEvent(new InputEvent('input', { bubbles: true }));
          __live.keys.push(Math.round(performance.now() - t0));
          await __t.sleep(120);
        }
        window.renderComposer = real;
        return true;
      })();
      return true;
    })()""")
    time.sleep(0.25)
    board.agents['gem'].call('PUT', f"/api/v1/messages/{ask['id']}/progress", {'phase': 'thinking'})
    reply = 'Task 328 live reply while the owner types'
    board.agents['dario'].call('POST', '/api/v1/messages', {'to': 'owner', 'body': reply})
    c.eval("window.__typing")
    c.wait_for(f"[...document.querySelectorAll('#messages .msg')].some((m) => m.textContent.includes({json.dumps(reply)}))", timeout=8)
    st = c.eval("""(() => {
      const b = __t.ta(), L = window.__live;
      const early = L.draws.filter((d) => L.keys.some((k) => d >= k && d - k < 450));
      return { same: b.__same === true && b.isConnected, focus: document.activeElement === b, value: b.value,
               caret: [b.selectionStart, b.selectionEnd], early, draws: L.draws, keys: L.keys };
    })()""")
    self.assertEqual((st['same'], st['focus'], st['value'], st['caret']), (True, True, 'live draft ' + 'x' * 16, [4, 4]), st)
    self.assertEqual(st['early'], [], st)
    c.wait_for("__t.draft() === 'live draft ' + 'x'.repeat(16)", timeout=3)
    c.eval("(__t.type(''), __t.ta().blur(), true)")
    self._clean_console(c)

  # --- 4. selectionchange ---------------------------------------------------------------------------------------

  def test_caret_moves_in_the_composer_cost_the_comment_pill_no_viewport_or_geometry_read(self):
    c = self._page()
    c.eval("ensureComments().then(() => true)")
    c.wait_for("!!commentsUI", timeout=8)
    # i. Count what the pill's path reads: the viewport width and any element or range box.
    c.eval("""(() => {
      window.__reads = { width: 0, box: 0 };
      const d = Object.getOwnPropertyDescriptor(window, 'innerWidth');
      Object.defineProperty(window, 'innerWidth', { configurable: true, get() { __reads.width += 1; return d.get.call(window); } });
      for (const proto of [Element.prototype, Range.prototype]) {
        for (const name of ['getBoundingClientRect', 'getClientRects']) {
          const real = proto[name];
          proto[name] = function () { __reads.box += 1; return real.apply(this, arguments); };
        }
      }
      window.__sel = 0;
      document.addEventListener('selectionchange', () => { window.__sel += 1; });
      return true;
    })()""")
    st = c.eval("""(async () => {
      const b = __t.ta();
      b.focus();
      b.value = 'caret moves in the composer';
      await __t.frames();
      __reads.width = __reads.box = 0;
      window.__sel = 0;
      for (const at of [3, 9, 1, 14, 6, 20]) { b.setSelectionRange(at, at); await __t.frames(); }
      b.setSelectionRange(2, 11);
      await __t.frames();
      return { events: window.__sel, width: __reads.width, box: __reads.box, pill: document.getElementById('comment-pill').hidden };
    })()""")
    self.assertGreaterEqual(st['events'], 5, st)
    self.assertEqual((st['width'], st['box'], st['pill']), (0, 0, True), st)
    self._clean_console(c)
    # ii. On a phone the pill still follows a selection in the thread, even with the keyboard up, and leaves with it.
    c = self._page(390, 844)
    c.eval("ensureComments().then(() => true)")
    c.wait_for("!!commentsUI", timeout=8)
    st = c.eval("""(async () => {
      const b = __t.ta();
      const body = [...document.querySelectorAll('#messages .msg .msg-body')].pop();
      const walker = document.createTreeWalker(body, NodeFilter.SHOW_TEXT);
      let node = walker.nextNode();
      while (node && node.nodeValue.trim().length < 6) node = walker.nextNode();
      b.focus();
      const r = document.createRange();
      r.setStart(node, 0);
      r.setEnd(node, 5);
      const sel = getSelection();
      sel.removeAllRanges();
      sel.addRange(r);
      await __t.frames();
      const shown = { active: document.activeElement === b, pill: !document.getElementById('comment-pill').hidden };
      b.setSelectionRange(1, 1);
      sel.removeAllRanges();
      b.focus();
      b.setSelectionRange(2, 2);
      await __t.frames();
      return { shown, hiddenAgain: document.getElementById('comment-pill').hidden };
    })()""")
    self.assertEqual(st, {'shown': {'active': True, 'pill': True}, 'hiddenAgain': True}, st)
    self._clean_console(c)

  # --- 5. rework after CR #2508 ---------------------------------------------------------------------------------

  def test_a_pick_step_or_escape_straight_after_a_key_uses_the_text_as_it_is_now(self):
    c = self._page(conv=self.project_conv)
    c.wait_for("__t.route() !== ''", timeout=8)
    c.eval("""(() => {
      // A member whose handle, less its last two letters, still names it first.
      const p = groupMentions('').find((m) => m.handle.length >= 4 && groupMentions(m.handle.slice(0, -2))[0].handle === m.handle);
      Object.assign(__t, {
        handle: p.handle, pre: p.handle.slice(0, -2),
        key(key) {
          const ev = new KeyboardEvent('keydown', { key, bubbles: true, cancelable: true });
          __t.ta().dispatchEvent(ev);
          return ev.defaultPrevented;
        },
        // What a clean pick of `handle` leaves in a box holding `text` with the caret at its end.
        picked: (text, handle) => B.applyMention(text, B.mentionQuery(text, text.length), handle).text,
        state: () => ({ value: __t.ta().value, open: S.mention.open, focus: document.activeElement === __t.ta() }),
      });
      return true;
    })()""")
    # i. Tab and Enter in the same task as the key that started the mention pick from the current list.
    for key in ('Tab', 'Enter'):
      st = c.eval(f"""(() => {{
        __t.type('@' + __t.pre);
        const stale = S.mention.open;
        const prevented = __t.key({json.dumps(key)});
        return Object.assign(__t.state(), {{ stale, prevented, want: __t.picked('@' + __t.pre, __t.handle) }});
      }})()""")
      self.assertEqual((st['stale'], st['prevented'], st['value'], st['open'], st['focus']),
                       (False, True, st['want'], False, True), (key, st))
    # ii. A list opened for two letters, more letters typed, then Tab: the whole typed mention is replaced.
    st = c.eval("""(async () => {
      __t.type('@' + __t.pre.slice(0, 2));
      await __t.frames();
      const prev = S.mention.items[S.mention.sel].handle, oldEnd = S.mention.q.end;
      const text = 'hi @' + __t.pre;
      __t.type(text);
      const now = groupMentions(__t.pre);
      const want = __t.picked(text, (now.find((m) => m.handle === prev) || now[0]).handle);
      __t.key('Tab');
      return Object.assign(__t.state(), { want, oldEnd });
    })()""")
    self.assertEqual((st['value'], st['open']), (st['want'], False), st)
    # iii. A click on a row of a list that is a frame behind: applied to the text as it is, or dropped.
    st = c.eval("""(async () => {
      __t.type('@' + __t.pre.slice(0, 2));
      await __t.frames();
      const i = S.mention.items.findIndex((m) => m.handle === __t.handle);
      const text = 'see @' + __t.pre;
      __t.type(text);
      pickMention(i);
      const still = __t.state();
      still.want = __t.picked(text, __t.handle);
      __t.type('@' + __t.pre.slice(0, 2));
      await __t.frames();
      __t.type('no mention here');
      pickMention(0);
      return { i, still, gone: __t.state() };
    })()""")
    self.assertGreaterEqual(st['i'], 0, st)
    self.assertEqual((st['still']['value'], st['still']['open']), (st['still']['want'], False), st)
    self.assertEqual((st['gone']['value'], st['gone']['open']), ('no mention here', False), st)
    # iv. An arrow steps through the list the key just opened; Esc closes that list and keeps the composer.
    st = c.eval("""(async () => {
      __t.type('@');
      const down = __t.key('ArrowDown');
      const stepped = { open: S.mention.open, sel: S.mention.sel, n: S.mention.items.length, down };
      __t.type('');
      await __t.frames();
      __t.type('@');
      const esc = __t.key('Escape');
      await __t.frames();
      return { stepped, esc, after: __t.state() };
    })()""")
    self.assertGreaterEqual(st['stepped']['n'], 2, st)
    self.assertEqual((st['stepped']['open'], st['stepped']['sel'], st['stepped']['down']), (True, 1, True), st)
    self.assertEqual((st['esc'], st['after']), (True, {'value': '@', 'open': False, 'focus': True}), st)
    c.eval("(__t.type(''), __t.ta().blur(), true)")
    self._clean_console(c)

  def test_a_chat_that_fails_or_closes_keeps_what_was_typed_into_it(self):
    c = self._page()
    dario, gem = self.board.conv['dario'], self.board.conv['gem']
    path = f'/api/v1/conversations/{gem}/messages'
    fail = self.proxy.qa.fail_held(path, status=404, method='GET')
    # i. The transcript of a chat just opened answers 404 after the owner has typed into it.
    st = c.eval(f"""(() => {{
      openConv({int(gem)}, {{ user: true }});
      const key = draftKey();
      __t.type('typed before the chat failed');
      return {{ key, conv: S.conv && S.conv.id, stored: __t.draft(key) }};
    }})()""")
    self.assertEqual((st['conv'], st['stored']), (gem, None), st)
    fail.set()
    c.wait_for("!S.conv", timeout=8)
    key = json.dumps(st['key'])
    self.assertEqual(c.eval(f"[__t.draft({key}), TY.draft]"), ['typed before the chat failed', 0])
    c.eval("__t.sleep(450)")
    self.assertEqual(c.eval(f"__t.draft({key})"), 'typed before the chat failed')
    # ii. A thread cleared in the same task as the last key.
    st = c.eval(f"""(() => {{
      openConv({int(dario)}, {{ user: true }});
      const key = draftKey();
      __t.type('typed before the thread closed');
      clearSelectedThread();
      return [key !== {key}, __t.draft(key), S.conv, TY.draft];
    }})()""")
    self.assertEqual(st, [True, 'typed before the thread closed', None, 0])
    self._clean_console(c, allow=(path,))

  def test_leaving_a_chat_or_signing_out_mid_composition_leaves_nothing_waiting(self):
    c = self._page()
    mid = """(() => {
      const b = __t.ta();
      b.focus();
      b.dispatchEvent(new CompositionEvent('compositionstart', { bubbles: true }));
      __t.type(TEXT, { isComposing: true });
      renderComposerIdle();
      return { key: draftKey(), ime: TY.ime, frame: !!TY.frame, late: !!TY.late, draft: !!TY.draft };
    })()"""
    after = "({ ime: TY.ime, frame: TY.frame, late: TY.late, draft: TY.draft, at: TY.at })"
    quiet = {'ime': False, 'frame': 0, 'late': 0, 'draft': 0, 'at': 0}
    # i. A chat switch in the middle of a composition.
    st = c.eval(f"""(() => {{
      const before = {mid.replace('TEXT', "'ni'")};
      openConv({int(self.project_conv)}, {{ user: true }});
      return {{ before, after: {after}, stored: __t.draft(before.key) }};
    }})()""")
    self.assertEqual({k: st['before'][k] for k in ('ime', 'frame', 'late', 'draft')},
                     {'ime': True, 'frame': True, 'late': True, 'draft': True}, st)
    self.assertEqual((st['after'], st['stored']), (quiet, 'ni'), st)
    c.wait_for(f"S.conv && S.conv.id === {int(self.project_conv)} && __t.route() !== ''", timeout=8)
    # The next chat is not stuck in that composition: a plain @ opens its list on the next frame.
    self.assertTrue(c.eval("(async () => { __t.type('@'); await __t.frames(); return S.mention.open; })()"))
    # A click or an arrow key in the middle of a composition opens nothing.
    st = c.eval("""(async () => {
      const b = __t.ta();
      __t.type('');
      await __t.frames();
      b.dispatchEvent(new CompositionEvent('compositionstart', { bubbles: true }));
      __t.type('@', { isComposing: true });
      b.dispatchEvent(new MouseEvent('click', { bubbles: true }));
      b.dispatchEvent(new KeyboardEvent('keyup', { key: 'ArrowLeft', bubbles: true }));
      await __t.frames();
      const during = S.mention.open;
      b.dispatchEvent(new CompositionEvent('compositionend', { bubbles: true }));
      return { during, after: S.mention.open };
    })()""")
    self.assertEqual(st, {'during': False, 'after': True}, st)
    # ii. Signing out in the middle of a composition: the draft is kept and no timer outlives the session.
    st = c.eval(f"""(() => {{
      __t.type('');
      const before = {mid.replace('TEXT', "'zhong'")};
      showLogin();
      return {{ before, after: {after}, stored: __t.draft(before.key), login: !document.getElementById('login').hidden }};
    }})()""")
    self.assertEqual({k: st['before'][k] for k in ('ime', 'frame', 'late', 'draft')},
                     {'ime': True, 'frame': True, 'late': True, 'draft': True}, st)
    self.assertEqual((st['after'], st['stored'], st['login']), (quiet, 'zhong', True), st)
    c.eval("__t.sleep(700)")
    self.assertEqual(c.eval(after), quiet)
    self._clean_console(c)

  def test_comment_pill_survives_a_selection_while_the_thread_is_not_on_the_page(self):
    c = self._page()
    c.eval("ensureComments().then(() => true)")
    c.wait_for("!!commentsUI", timeout=8)
    st = c.eval("""(() => {
      const b = __t.ta(), box = document.getElementById('messages');
      b.focus();
      const r = document.createRange();
      r.selectNodeContents(document.getElementById('conv-header'));
      const sel = getSelection();
      sel.removeAllRanges();
      sel.addRange(r);
      const st = { active: document.activeElement === b, collapsed: sel.isCollapsed, threw: '' };
      box.id = 'messages-away';
      try { commentsUI.updateMobilePill(); } catch (e) { st.threw = String(e); }
      box.id = 'messages';
      sel.removeAllRanges();
      st.pill = document.getElementById('comment-pill').hidden;
      return st;
    })()""")
    self.assertEqual(st, {'active': True, 'collapsed': False, 'threw': '', 'pill': True}, st)
    self._clean_console(c)

  # --- 6. micro-rework after CR #2513 ---------------------------------------------------------------------------

  def test_a_composition_or_a_chat_switch_closes_an_open_mention_list(self):
    c = self._page(conv=self.project_conv)
    c.wait_for("__t.route() !== ''", timeout=8)
    route0 = c.eval("__t.route()")
    shown = "S.mention.open && !document.getElementById('mention-list').hidden"
    # i. A composition that starts under an open list closes it; a click on a row left over does nothing.
    st = c.eval(f"""(async () => {{
      const b = __t.ta();
      const p = groupMentions('').find((m) => m.handle.length >= 4);
      const pre = p.handle.slice(0, 2);
      __t.type('@');
      await __t.frames();
      const open = {shown};
      b.dispatchEvent(new CompositionEvent('compositionstart', {{ bubbles: true }}));
      const started = {{ ime: TY.ime, open: S.mention.open, hidden: document.getElementById('mention-list').hidden }};
      // Pinyin letters under composition spell the start of a handle, and a stale row for it is clicked.
      __t.type('@' + pre, {{ isComposing: true }});
      S.mention = {{ open: true, items: groupMentions(pre), q: B.mentionQuery(b.value, b.value.length), sel: 0 }};
      const offered = S.mention.items.length;
      pickMention(0);
      const picked = {{ value: b.value === '@' + pre, open: S.mention.open, ime: TY.ime }};
      await __t.frames();
      const mid = {{ open: S.mention.open, route: __t.route() }};
      __t.type('hello 你好', {{ isComposing: true }});
      b.dispatchEvent(new CompositionEvent('compositionend', {{ bubbles: true, data: '你好' }}));
      return {{ open, started, offered, picked, mid,
               end: {{ ime: TY.ime, value: b.value, draft: __t.draft(), route: __t.route(), open: S.mention.open, focus: document.activeElement === b }} }};
    }})()""")
    self.assertTrue(st['open'], st)
    self.assertEqual(st['started'], {'ime': True, 'open': False, 'hidden': True}, st)
    self.assertGreaterEqual(st['offered'], 1, st)
    self.assertEqual(st['picked'], {'value': True, 'open': False, 'ime': True}, st)
    self.assertEqual(st['mid'], {'open': False, 'route': route0}, st)
    self.assertEqual(st['end'], {'ime': False, 'value': 'hello 你好', 'draft': 'hello 你好', 'route': route0, 'open': False, 'focus': True}, st)
    # ii. The typing teardown closes an open list, called directly and through a switch to another group chat.
    st = c.eval(f"""(async () => {{
      __t.type('@');
      await __t.frames();
      const open1 = {shown};
      resetTyping();
      const reset = {{ open: S.mention.open, hidden: document.getElementById('mention-list').hidden }};
      __t.type('@');
      await __t.frames();
      const open2 = {shown};
      openConv({int(self.task_conv)}, {{ user: true }});
      return {{ open1, reset, open2, switched: {{ open: S.mention.open, hidden: document.getElementById('mention-list').hidden }} }};
    }})()""")
    closed = {'open': False, 'hidden': True}
    self.assertEqual(st, {'open1': True, 'reset': closed, 'open2': True, 'switched': closed}, st)
    c.wait_for(f"S.conv && S.conv.id === {int(self.task_conv)} && !document.getElementById('composer').hidden", timeout=8)
    self._clean_console(c)


if __name__ == '__main__':
  unittest.main()
