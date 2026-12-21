"""Task #353 (Midnight Batch 2): a joined org's quoted comment threads and project detail, with Home's parts.

Chrome against real servers (the Task #335 two-org TLS harness): a guest signed in from Home comments on a joined
chat's message through that org's shell API, sees replies live, dismisses and reopens only its own threads, and
nothing of one chat or org stays after a switch, a failed build or signing out. A joined project shows the detail
read from its org, and a late read for another project or org never lands."""

import json
import os
from pathlib import Path
import sys
import time
import unittest

TESTS = Path(__file__).resolve().parent
for path in (TESTS.parent, TESTS, TESTS / 'js'):
  if str(path) not in sys.path:
    sys.path.insert(0, str(path))

import test_board_e2e as board  # noqa: E402,F401  (module import: its TestCases do not run twice)
from cdp import Chrome  # noqa: E402

VIEW = '#ext-thread-view'
TA = VIEW + ' .ext-composer textarea'
ALLOWED = ('status of 401 (Unauthorized)',)


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task353E2E(unittest.TestCase):

  import test_task335_e2e as _t335
  board_click = _t335.Task335E2E.board_click
  board_point = staticmethod(_t335.Task335E2E.board_point)
  _click_and_wait_reload = _t335.Task335E2E._click_and_wait_reload
  _start_tls_server = _t335.Task335E2E._start_tls_server
  _stop_server = _t335.Task335E2E._stop_server
  _setup_partner_org = _t335.Task335E2E._setup_partner_org
  _login_chrome_owner = _t335.Task335E2E._login_chrome_owner
  orgs = _t335.Task335E2E.orgs
  open_thread = _t335.Task335E2E.open_thread
  _base = _t335.Task335E2E
  del _t335

  @classmethod
  def setUpClass(cls):
    cls._base.setUpClass()
    cls.openssl = cls._base.openssl

  def page(self, home, width=1440, height=900, mobile=False):
    c = Chrome(ignore_cert_errors=True).open_page(width, height, mobile=mobile)
    self.addCleanup(c.close)
    self._login_chrome_owner(c, home['base'])
    return c

  def clean(self, c, extra=()):
    problems = [p for p in c.console_problems() if not any(s in p for s in ALLOWED + tuple(extra))]
    self.assertEqual(problems, [], problems)

  def say(self, partner, body, who='e_owner'):
    cid = partner['e_proj']['conversation_id']
    return partner[who].call('POST', f'/api/v1/conversations/{cid}/messages', {'body': body})[1]['message']['id']

  def row(self, mid):
    return f'{VIEW} .msg[data-ext-msg-id="{mid}"]'

  def select_words(self, c, mid, words):
    """Selects `words` inside the message's body text, as a drag would."""
    return c.eval(f"""(() => {{ const body = document.querySelector({json.dumps(self.row(mid) + ' .msg-body')});
      const walk = document.createTreeWalker(body, NodeFilter.SHOW_TEXT);
      for (let n = walk.nextNode(); n; n = walk.nextNode()) {{
        const at = n.data.indexOf({json.dumps(words)});
        if (at < 0) continue;
        const r = document.createRange(); r.setStart(n, at); r.setEnd(n, at + {len(words)});
        const sel = getSelection(); sel.removeAllRanges(); sel.addRange(r);
        const b = r.getBoundingClientRect(); return [b.left + b.width / 2, b.top + b.height / 2];
      }}
      return null; }})()""")

  def right_click(self, c, x, y):
    for kind in ('mousePressed', 'mouseReleased'):
      c.send('Input.dispatchMouseEvent', {'type': kind, 'x': x, 'y': y, 'button': 'right', 'clickCount': 1})

  def start_comment(self, c, mid, words, text):
    at = self.select_words(c, mid, words)
    self.assertTrue(at)
    self.right_click(c, *at)
    c.wait_for("!!document.querySelector('.ext-msg-menu [data-act=\"comment-selection\"]')", timeout=6)
    self.board_click(c, '.ext-msg-menu [data-act="comment-selection"]')
    c.wait_for(f"!!document.querySelector({json.dumps('.float-shell .comment-draft-input')})", timeout=8)
    c.eval(f"document.querySelector({json.dumps('.float-shell .comment-draft-input')}).focus(), true")
    c.send('Input.insertText', {'text': text})

  def threads(self, partner, mid):
    return [dict(r) for r in partner['ext']['app'].db.all(
      'SELECT t.id, t.quote_text, t.created_by, t.dismissed_at, m.source FROM comment_threads t '
      'JOIN messages m ON m.comment_thread_id=t.id WHERE t.parent_message_id=? ORDER BY t.id, m.id', (mid,))]

  # --- Part A: comments ------------------------------------------------------------------------------------------

  def test_a_guest_comments_on_a_joined_message_sees_replies_live_and_dismisses_only_its_own(self):
    o = self.orgs('cm')
    home, partner, org_id = o['home'], o['partner'], o['partner_org']
    cid = partner['e_proj']['conversation_id']
    mid = self.say(partner, 'Kickoff: the renderer ships this week.')
    c = self.page(home)
    self.open_thread(c, org_id, cid)
    c.wait_for(f"!!document.querySelector({json.dumps(self.row(mid) + ' .msg-body')})", timeout=8)
    # i. Select words, right-click: Home's "Comment…" item opens the draft under the message; it sends to that org.
    self.start_comment(c, mid, 'renderer ships', 'Is Friday realistic?')
    self.board_click(c, '.float-shell .comment-send-btn')
    c.wait_for(f"!!document.querySelector({json.dumps(self.row(mid) + ' .comment-count')})"
               f" && !document.querySelector({json.dumps('.float-shell .comment-draft-input')})", timeout=10)
    made = self.threads(partner, mid)
    self.assertEqual([(t['quote_text'], t['created_by'], t['source']) for t in made],
                     [('renderer ships', partner['guest_pid'], 'guest_api')])
    tid = made[0]['id']
    card = f'.float-shell .comment-card[data-thread-id="{tid}"]'
    # ii. A reply on that org arrives live in the open thread.
    partner['e_owner'].call('POST', f'/api/v1/comments/{tid}/messages', {'body': 'Yes, Friday works.'})
    c.wait_for(f"document.querySelector({json.dumps(card)})?.textContent.includes('Yes, Friday works.')", timeout=10)
    # iii. Its own thread: dismiss and reopen, on that org. Someone else's: no dismiss control at all.
    other = partner['e_owner'].call('POST', f'/api/v1/messages/{mid}/comments', {'quote_text': 'this week', 'body': 'Owner thread'})[1]['thread']['id']
    self.board_click(c, '.float-shell .float-close')
    c.wait_for(f"document.querySelector({json.dumps(self.row(mid) + ' .comment-count')})?.textContent.includes('2 comments')", timeout=10)
    self.board_click(c, self.row(mid) + ' .comment-count')
    self.board_click(c, '.float-shell .comment-choice:last-child')
    other_card = f'.float-shell .comment-card[data-thread-id="{other}"]'
    c.wait_for(f"!!document.querySelector({json.dumps(other_card)})", timeout=10)
    self.assertFalse(c.eval(f"!!document.querySelector({json.dumps(other_card + ' .comment-dismiss-btn')})"))
    self.board_click(c, '.float-shell .float-close')
    self.board_click(c, self.row(mid) + ' .comment-count')
    self.board_click(c, '.float-shell .comment-choice:first-child')
    self.board_click(c, card + ' .comment-dismiss-btn')
    c.wait_for(f"document.querySelector({json.dumps(card)})?.classList.contains('is-dismissed')"
               f" || !document.querySelector({json.dumps(card)})", timeout=8)
    deadline = time.time() + 6
    while time.time() < deadline and self.threads(partner, mid)[0]['dismissed_at'] is None:
      time.sleep(0.1)
    self.assertIsNotNone(self.threads(partner, mid)[0]['dismissed_at'])
    self.clean(c)

  def test_comments_never_cross_chats_or_orgs_and_leave_with_a_switch_a_failed_build_or_sign_out(self):
    o = self.orgs('iso', second=True)
    home, a, b = o['home'], o['partner'], o['second']
    org_a, org_b = o['partner_org'], o['second_org']
    cid_a, cid_b = a['e_proj']['conversation_id'], b['e_proj']['conversation_id']
    # The same message id in both orgs; only Org A's has a thread.
    ma, mb = self.say(a, 'Alpha plan for the release.'), self.say(b, 'Beta plan for the release.')
    while ma != mb:
      if ma < mb:
        ma = self.say(a, 'Alpha plan for the release.')
      else:
        mb = self.say(b, 'Beta plan for the release.')
    a['e_owner'].call('POST', f'/api/v1/messages/{ma}/comments', {'quote_text': 'Alpha plan', 'body': 'Org A only'})
    c = self.page(home)
    self.open_thread(c, org_a, cid_a)
    c.wait_for(f"!!document.querySelector({json.dumps(self.row(ma) + ' .comment-count')})", timeout=10)
    # i. A draft open in Org A, then Org B: B's message with the same id shows no stack and no draft.
    self.start_comment(c, ma, 'release', 'Draft in A')
    c.eval(f"window.LyraFederation.openRemoteConv({org_b}, {cid_b}), true")
    c.wait_for(f"document.querySelector('{VIEW}').dataset.threadKey === '{org_b}:{cid_b}'"
               f" && !!document.querySelector({json.dumps(self.row(mb) + ' .msg-body')})", timeout=10)
    time.sleep(0.6)
    self.assertEqual(c.eval(f"[!!document.querySelector('{VIEW} .comment-count'), !!document.querySelector('.float-shell .comment-draft-input'),"
                            " !!document.querySelector('.comment-mention-list')]"), [False, False, False])
    # ii. Back in A with a draft, the next switch fails to build: neither the error nor B after Try again keeps it.
    self.open_thread(c, org_a, cid_a)
    c.wait_for(f"!!document.querySelector({json.dumps(self.row(ma) + ' .comment-count')})", timeout=10)
    self.start_comment(c, ma, 'release', 'Second draft')
    c.eval("""(() => { const make = Document.prototype.createElement; window.__boom = true;
      Document.prototype.createElement = function (tag, opts) {
        if (window.__boom && String(tag).toLowerCase() === 'textarea' && !(this.activeElement?.closest?.('.float-shell'))) {
          window.__boom = false; throw new Error('simulated partial rejoin'); }
        return make.call(this, tag, opts); };
      return true; })()""")
    c.eval(f"window.LyraFederation.openRemoteConv({org_b}, {cid_b}), true")
    c.wait_for(f"!!document.querySelector('{VIEW} .ext-thread-error') || document.querySelector('{VIEW}').dataset.threadKey === '{org_b}:{cid_b}'", timeout=8)
    self.assertFalse(c.eval(f"!!document.querySelector('.float-shell .comment-draft-input, {VIEW} .comment-count')"))
    c.eval(f"document.querySelector('{VIEW} .ext-thread-error button')?.click(), true")
    c.wait_for(f"document.querySelector('{VIEW}').dataset.threadKey === '{org_b}:{cid_b}' && !!document.querySelector({json.dumps(TA)})", timeout=8)
    self.assertFalse(c.eval(f"!!document.querySelector('.float-shell .comment-draft-input, {VIEW} .comment-count')"))
    # iii. A draft open, then signing out: no comment draft, sheet or pill stays over the sign-in screen.
    self.open_thread(c, org_a, cid_a)
    c.wait_for(f"!!document.querySelector({json.dumps(self.row(ma) + ' .comment-count')})", timeout=10)
    self.start_comment(c, ma, 'release', 'Third draft')
    c.eval("showLogin(true), true")
    c.wait_for("!document.querySelector('#login').hidden", timeout=6)
    self.assertEqual(c.eval(f"[!!document.querySelector('.float-shell .comment-draft-input, {VIEW} .comment-count'), !!document.querySelector('#comment-sheet')?.open,"
                            " !document.querySelector('#comment-pill')?.hidden]"), [False, False, False])
    self.clean(c, extra=('could not be drawn', 'simulated partial rejoin'))

  # --- Part B: project detail ------------------------------------------------------------------------------------

  def test_a_joined_project_shows_its_detail_read_from_the_org_and_a_late_read_never_lands(self):
    from e2e_helpers import hold
    o = self.orgs('pd', second=True)
    home, a, b = o['home'], o['partner'], o['second']
    org_a, org_b = o['partner_org'], o['second_org']
    pid_a, pid_b = a['e_proj']['id'], b['e_proj']['id']
    tid_a = a['e_task']['id']
    # Installed before the browser connects (a kept-alive connection keeps its handler); it passes reads until armed.
    late = hold(self, a['ext'], lambda method, path: method == 'GET' and path.split('?')[0] == f'/api/v1/projects/{pid_a}')
    # The list was read before this change: only a detail read can show the new description.
    c = self.page(home)
    c.eval("setTab('projects'), true")
    c.wait_for("!!document.querySelector('[data-projects-scope=\"joined\"]')", timeout=12)
    with a['ext']['app'].db.tx() as conn:
      conn.execute('UPDATE tasks SET description=? WHERE id=?', ('Detail read from the partner org.', tid_a))
    self.board_click(c, '[data-projects-scope="joined"]')
    pick = lambda org: c.eval(f"(() => {{ const s = document.querySelector('[data-fed-proj-org=\"{org}\"]');"
                              " const hit = s && (s.querySelector('.proj-card-main') || s.querySelector('.proj-card'));"
                              " if (hit) hit.click(); return !!hit; })()")
    c.wait_for(f"!!document.querySelector('[data-fed-proj-org=\"{org_a}\"] .proj-card') && !!document.querySelector('[data-fed-proj-org=\"{org_b}\"] .proj-card')", timeout=10)
    self.assertTrue(pick(org_a))
    c.wait_for(f"document.querySelector('.proj-detail .task[data-task-id=\"{tid_a}\"]')?.textContent.includes('Detail read from the partner org.')", timeout=10)
    # A late read: Org A's detail read is held while Org B's project is opened; released, it never shows in B.
    late.mode = 'after'
    with a['ext']['app'].db.tx() as conn:
      conn.execute('UPDATE tasks SET description=?, version=version+1, updated_at=updated_at+1 WHERE id=?', ('A late description.', tid_a))
    a['e_owner'].call('PATCH', f'/api/v1/projects/{pid_a}', {'description': 'Partner workspace, revised.'})
    self.assertTrue(late.seen.wait(10))
    self.assertTrue(pick(org_b), c.eval("[...document.querySelectorAll('[data-fed-proj-org]')].map((s) => s.dataset.fedProjOrg + ':' + s.querySelectorAll('.proj-card').length + ':' + s.className)"))
    c.wait_for("document.querySelector('.proj-detail .fed-proj-org-pill')?.textContent.includes('Second Org')"
               " && !!document.querySelector('.proj-detail .task')", timeout=10)
    late.mode = None
    late.release.set()
    time.sleep(1.0)
    self.assertNotIn('A late description.', c.eval("document.querySelector('.proj-detail').textContent"))
    self.assertIn('Second Org', c.eval("document.querySelector('.proj-detail .fed-proj-org-pill').textContent"))
    self.clean(c)


  # --- R2 (#3076, #3077, #3078) -------------------------------------------------------------------------------------

  def key(self, c, name, code, vk, modifiers=0, text=None):
    down = {'type': 'keyDown', 'key': name, 'code': code, 'windowsVirtualKeyCode': vk, 'modifiers': modifiers}
    if text is not None:
      down['text'] = text
    c.send('Input.dispatchKeyEvent', down)
    c.send('Input.dispatchKeyEvent', {'type': 'keyUp', 'key': name, 'code': code, 'windowsVirtualKeyCode': vk, 'modifiers': modifiers})

  def test_reply_from_the_menu_goes_to_the_chat_box_even_with_a_comment_open_above(self):
    o = self.orgs('rp')
    home, partner, org_id = o['home'], o['partner'], o['partner_org']
    cid = partner['e_proj']['conversation_id']
    m1 = self.say(partner, 'First note with a thread.')
    m2 = self.say(partner, 'Second note to reply to.')
    tid = partner['e_owner'].call('POST', f'/api/v1/messages/{m1}/comments', {'quote_text': 'First note', 'body': 'Thread under one'})[1]['thread']['id']
    c = self.page(home)
    self.open_thread(c, org_id, cid)
    card = f'.float-shell .comment-card[data-thread-id="{tid}"]'
    self.board_click(c, self.row(m1) + ' .comment-count')
    c.wait_for(f"!!document.querySelector({json.dumps(card)})", timeout=10)
    c.wait_for(f"!!document.querySelector({json.dumps(card + ' .comment-reply-input')})", timeout=8)
    # Move the independent window clear of the second message, leaving it open.
    hx, hy = self.board_point(c, '.float-shell > header')
    for kind, x, y in [('mousePressed', hx, hy), ('mouseMoved', 190, 24), ('mouseReleased', 190, 24)]:
      c.send('Input.dispatchMouseEvent', {'type': kind, 'x': x, 'y': y, 'button': 'left',
                                          'buttons': int(kind != 'mouseReleased'), 'clickCount': 1})
    self.assertTrue(c.eval("!!document.querySelector('.float-shell:popover-open')"))
    x, y = self.board_point(c, self.row(m2) + ' .msg-body')
    self.right_click(c, x, y)
    c.wait_for("!!document.querySelector('.ext-msg-menu [data-act=\"reply\"]')", timeout=5)
    self.board_click(c, '.ext-msg-menu [data-act="reply"]')
    c.wait_for(f"document.activeElement === document.querySelector({json.dumps(TA)})", timeout=5)
    self.assertIn(f'#{m2}', c.eval(f"document.querySelector('{VIEW} .ext-reply-bar').textContent"))
    c.send('Input.insertText', {'text': 'Replying in the chat.'})
    self.key(c, 'Enter', 'Enter', 13, modifiers=2)
    deadline = time.time() + 8
    got = None
    while time.time() < deadline and not got:
      got = partner['ext']['app'].db.one('SELECT reply_to_id, comment_thread_id FROM messages WHERE body=?', ('Replying in the chat.',))
      time.sleep(0.1)
    self.assertEqual(tuple(got), (m2, None))
    self.assertEqual(partner['ext']['app'].db.one('SELECT COUNT(*) FROM messages WHERE comment_thread_id=?', (tid,))[0], 1)
    self.clean(c)

  def test_a_late_answer_for_a_cancelled_comment_never_closes_or_empties_a_newer_draft(self):
    from e2e_helpers import hold
    o = self.orgs('dr')
    home, partner, org_id = o['home'], o['partner'], o['partner_org']
    cid = partner['e_proj']['conversation_id']
    mid = self.say(partner, 'Alpha plan and beta plan for the week.')
    gate = hold(self, partner['ext'], lambda method, path: method == 'POST' and path.split('?')[0] == f'/api/v1/messages/{mid}/comments')
    c = self.page(home)
    self.open_thread(c, org_id, cid)
    c.wait_for(f"!!document.querySelector({json.dumps(self.row(mid) + ' .msg-body')})", timeout=8)
    self.start_comment(c, mid, 'Alpha plan', 'First draft')
    gate.mode = 'after'
    self.board_click(c, '.float-shell .comment-send-btn')
    self.assertTrue(gate.seen.wait(10))
    # Cancelled while it is sending, then a newer draft on other words of the same message.
    self.board_click(c, '.float-shell .float-close')
    c.wait_for(f"!document.querySelector({json.dumps('.float-shell .comment-draft-input')})", timeout=5)
    self.start_comment(c, mid, 'beta plan', 'Newer draft')
    gate.mode = None
    gate.release.set()
    # The first comment lands (its thread shows); the newer draft stays open with its text.
    c.wait_for(f"!!document.querySelector({json.dumps(self.row(mid) + ' .comment-count')})", timeout=10)
    time.sleep(0.4)
    self.assertEqual(c.eval(f"[document.querySelector({json.dumps('.float-shell .comment-draft-input')})?.value,"
                            f" document.querySelector({json.dumps('.float-shell .comment-quote-banner')})?.textContent]"),
                     ['Newer draft', 'beta plan'])
    self.assertEqual([t['quote_text'] for t in self.threads(partner, mid)], ['Alpha plan'])
    self.clean(c)

  def test_phone_pill_leaves_with_the_tab_and_the_sheet_keeps_no_handlers_after_sign_out(self):
    o = self.orgs('pill')
    home, partner, org_id = o['home'], o['partner'], o['partner_org']
    cid = partner['e_proj']['conversation_id']
    mid = self.say(partner, 'Alpha plan for the phone pill.')
    c = self.page(home, 390, 844, mobile=True)
    self.board_click(c, '.tab[data-tab="chats"]')
    self.open_thread(c, org_id, cid)
    c.wait_for(f"!!document.querySelector({json.dumps(self.row(mid) + ' .msg-body')})", timeout=8)
    c.wait_for("!!window.LyraComments", timeout=8)
    pill = "document.querySelector('#comment-pill')"
    handlers = ("""(() => { const p = document.querySelector('#comment-pill'), s = document.querySelector('#comment-sheet');
      const f = s.querySelector('#comment-sheet-form'), t = s.querySelector('#comment-sheet-body'), x = s.querySelector('#comment-sheet-cancel');
      return [p.onclick, p.onpointerdown, f.onsubmit, t.oninput, t.onkeydown, x.onclick, s.oncancel, s.onclick].filter(Boolean).length; })()""")
    # i. A selection shows the pill; Projects hides it, handlers gone.
    self.select_words(c, mid, 'Alpha plan')
    c.wait_for(f"!{pill}.hidden", timeout=5)
    self.board_click(c, '.tab[data-tab="projects"]')
    c.wait_for(f"{pill}.hidden", timeout=5)
    self.assertEqual(c.eval(handlers), 0)
    # ii. Back in the chat: the pill opens the sheet; signing out closes it and leaves no handler behind.
    self.board_click(c, '.tab[data-tab="chats"]')
    c.wait_for(f"!!document.querySelector({json.dumps(self.row(mid) + ' .msg-body')})?.getClientRects().length", timeout=8)
    self.select_words(c, mid, 'Alpha plan')
    c.wait_for(f"!{pill}.hidden", timeout=5)
    self.board_click(c, '#comment-pill')
    c.wait_for("document.querySelector('#comment-sheet').open && document.querySelector('#comment-sheet-quote').textContent === 'Alpha plan'", timeout=5)
    self.assertGreater(c.eval(handlers), 0)
    c.eval("showLogin(true), true")
    c.wait_for("!document.querySelector('#login').hidden", timeout=6)
    self.assertEqual(c.eval(f"[document.querySelector('#comment-sheet').open, {pill}.hidden, {handlers}]"), [False, True, 0])
    self.clean(c)

  def test_a_joined_dm_shows_its_threads_without_any_way_to_write(self):
    o = self.orgs('hd')
    home, partner, org_id = o['home'], o['partner'], o['partner_org']
    st, r = partner['e_owner'].call('POST', '/api/v1/messages', {'to': partner['guest_pid'], 'body': 'Hello from the owner side.'})
    self.assertLess(st, 300, r)
    mid, dcid = r['message']['id'], r['message']['conversation_id']
    tid = partner['e_owner'].call('POST', f'/api/v1/messages/{mid}/comments', {'quote_text': 'owner side', 'body': 'A note on it'})[1]['thread']['id']
    c = self.page(home)
    self.open_thread(c, org_id, dcid, tab='dm')
    card = f'.float-shell .comment-card[data-thread-id="{tid}"]'
    self.board_click(c, self.row(mid) + ' .comment-count')
    c.wait_for(f"!!document.querySelector({json.dumps(card)})", timeout=10)
    c.wait_for(f"document.querySelector({json.dumps(card)}).textContent.includes('A note on it')", timeout=8)
    self.assertEqual(c.eval(f"[!!document.querySelector({json.dumps(card + ' .comment-reply-input')}),"
                            f" !!document.querySelector({json.dumps(card + ' .comment-dismiss-btn')})]"), [False, False])
    at = self.select_words(c, mid, 'owner side')
    self.right_click(c, *at)
    c.wait_for("!!document.querySelector('.ext-msg-menu [data-act=\"copy-selection\"]')", timeout=5)
    self.assertFalse(c.eval("!!document.querySelector('.ext-msg-menu [data-act=\"comment-selection\"]')"))
    self.clean(c)

  def test_signing_out_of_an_org_and_back_reads_its_project_detail_afresh(self):
    o = self.orgs('so')
    home, partner, org_id = o['home'], o['partner'], o['partner_org']
    tid = partner['e_task']['id']
    with partner['ext']['app'].db.tx() as conn:
      conn.execute('UPDATE tasks SET description=? WHERE id=?', ('First description.', tid))
    c = self.page(home)
    show = lambda: (c.eval("setTab('projects'), true"),
                    c.wait_for("!!document.querySelector('[data-projects-scope=\"joined\"]')", timeout=12),
                    self.board_click(c, '[data-projects-scope="joined"]'),
                    c.wait_for(f"!!document.querySelector('[data-fed-proj-org=\"{org_id}\"] .proj-card')", timeout=10),
                    c.eval(f"(document.querySelector('[data-fed-proj-org=\"{org_id}\"] .proj-card-main') || document.querySelector('[data-fed-proj-org=\"{org_id}\"] .proj-card')).click(), true"))
    show()
    task = f'.proj-detail .task[data-task-id="{tid}"]'
    c.wait_for(f"document.querySelector('{task}')?.textContent.includes('First description.')", timeout=10)
    # Signed out of the org, its task text changes without a new version; signed in again, the detail is read again.
    self.board_click(c, '[data-tab="guests"]')
    c.wait_for("!!document.querySelector('.fed-org-card .fed-signout-org-btn')", timeout=8)
    self.board_click(c, '.fed-org-card .fed-signout-org-btn')
    c.wait_for("document.querySelector('.fed-org-card .fed-org-status')?.textContent === 'Signed out'", timeout=8)
    with partner['ext']['app'].db.tx() as conn:
      conn.execute('UPDATE tasks SET description=? WHERE id=?', ('Fresh after sign-in.', tid))
    self.board_click(c, '.fed-org-card .fed-signin-org-btn')
    c.wait_for("!!document.querySelector('.fed-org-card .fed-org-inline-form input[type=\"password\"]')", timeout=5)
    c.eval("document.querySelector('.fed-org-card .fed-org-inline-form input[type=\"password\"]').value = " + json.dumps(__import__('test_task324_e2e').PASSWORD))
    self.board_click(c, '.fed-org-card .fed-org-inline-form button[type="submit"]')
    c.wait_for("document.querySelector('.fed-org-card .fed-org-status')?.textContent === 'Connected'", timeout=10)
    show()
    c.wait_for(f"document.querySelector('{task}')?.textContent.includes('Fresh after sign-in.')", timeout=10)
    time.sleep(0.5)
    self.assertNotIn('First description.', c.eval("document.querySelector('.proj-detail').textContent"))
    self.clean(c)


if __name__ == '__main__':
  unittest.main()
