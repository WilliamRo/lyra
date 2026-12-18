"""Chrome E2E tests for Task #341: a joined org's chat on a phone, with files sent straight to that org.

i. Files staged in a joined chat upload from the browser to the remote org (the Home server sees no upload request),
   an attachment-only message and a reply with text and a file both arrive with their files, Send stays disabled
   while the box is empty or a file is still uploading, and Send keeps the message box focused.
ii. The remote's pending-file ceiling (409 pending_attachment_limit) leaves a chip with Retry and Remove and the draft
   intact; Retry succeeds once there is room, Remove revokes the preview URL. A guest session revoked while an upload
   is in flight ends the thread: the staged files go, and no message is sent without its files.
iii. On a 390 px phone a swipe right on the thread closes it through the Back path, keeping the draft, the reply and
   the staged files; a short swipe cancels; a swipe that starts in a wide code block scrolls the block. Above a short
   keyboard (440, 220, 155 px of height at 360, 390 and 430 px of width) Send stays on screen with files staged: the
   header shrinks, then goes, and the reply and files fold into one line.
iv. An older remote without attachment_upload_v1 keeps text sending; its paperclip is visibly off and explains why.
"""

import json
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest import mock

TESTS = Path(__file__).resolve().parent
SERVER = TESTS.parent
for _p in (str(SERVER), str(TESTS), str(TESTS / 'js')):
  if _p not in sys.path:
    sys.path.insert(0, _p)

from cdp import Chrome  # noqa: E402
from e2e_helpers import hold  # noqa: E402
from lyra_server import attachments as attachments_mod  # noqa: E402
from lyra_server.guest_tokens import GuestTokensMixin  # noqa: E402
import test_task335_e2e as _t335  # noqa: E402  (module import: its TestCase does not run twice)

PNG = TESTS / 'js' / 'fixtures' / 'imgpop-120x72.png'
VIEW = '#ext-thread-view'
TA = VIEW + ' .ext-composer textarea'
SEND = VIEW + ' .ext-composer button[type="submit"]'
CLIP = VIEW + ' .ext-composer .ext-attach-btn'
CHIPS = VIEW + ' .ext-composer .ext-staged-item'


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task341E2E(_t335.Task335E2E):
  # Reuse the Task #335 two-org fixture and helpers; its own tests are not inherited.
  test_composer_mentions_reactions_menu_read_only_and_rollback = None
  test_two_orgs_late_answer_alt_down_and_sign_out_mid_reaction = None
  test_long_thread_reaction_and_resize_on_another_tab = None
  test_phone_dark_tap_reveals_actions_and_the_composer_fits = None

  # --- helpers ---------------------------------------------------------------------------------------------------

  def text_file(self, name, body='A short note.\n'):
    d = Path(tempfile.mkdtemp(prefix='lyra-341-files-'))
    self.addCleanup(lambda: [p.unlink() for p in d.iterdir()] and d.rmdir())
    p = d / name
    p.write_text(body, encoding='utf-8')
    return p

  def stage(self, c, *paths):
    root = c.send('DOM.getDocument', {'depth': 0})['root']['nodeId']
    node = c.send('DOM.querySelector', {'nodeId': root, 'selector': VIEW + ' .ext-composer input.ext-files'})['nodeId']
    c.send('DOM.setFileInputFiles', {'nodeId': node, 'files': [str(p) for p in paths]})

  def chips(self, c):
    return c.eval(f"Array.from(document.querySelectorAll({json.dumps(CHIPS)})).map((n) => n.className.split(' ').find((k) => k.startsWith('is-')))")

  def uploads(self, srv):
    with srv['lock']:
      return sum(1 for m, p in srv['records'] if m == 'POST' and p == '/api/v1/attachments')

  def last_guest_message(self, partner, cid):
    _, page = partner['e_owner'].call('GET', f'/api/v1/conversations/{cid}/messages')
    mine = [m for m in page['messages'] if m['sender']['id'] == partner['guest_pid']]
    return mine[-1] if mine else None

  def wait_clip_ready(self, c):
    c.wait_for(f"document.querySelector({json.dumps(CLIP)})?.getAttribute('aria-disabled') === 'false'", timeout=10)

  def type_text(self, c, text):
    c.eval(f"(() => {{ const ta = document.querySelector({json.dumps(TA)}); ta.focus(); }})()")
    c.send('Input.insertText', {'text': text})

  def reply_to(self, c, mid):
    self.hover(c, mid)
    self.board_click(c, self.row(mid) + ' .msg-tools .msg-more')
    c.wait_for("!!document.querySelector('.ext-msg-menu [role=\"menuitem\"]')", timeout=3)
    c.eval("Array.from(document.querySelectorAll('.ext-msg-menu [role=\"menuitem\"]')).find((b) => /Reply/.test(b.textContent)).click()")
    c.wait_for(f"!document.querySelector({json.dumps(VIEW + ' .ext-reply-bar')}).hidden", timeout=3)

  def touch(self, c, kind, at, x=None, y=None):
    points = [] if x is None else [{'x': x, 'y': y, 'id': 1}]
    c.send('Input.dispatchTouchEvent', {'type': 'touch' + kind, 'touchPoints': points, 'timestamp': at})

  def swipe(self, c, y, xs):
    # 40 ms between samples, and a 300 ms rest before the lift so no flick counts: only the distance decides.
    at = time.time()
    self.touch(c, 'Start', at, xs[0], y)
    for x in xs[1:]:
      at += .04
      self.touch(c, 'Move', at, x, y)
    self.touch(c, 'End', at + .3)

  # --- i. direct uploads -----------------------------------------------------------------------------------------

  def test_direct_upload_attachment_only_and_reply_reach_the_remote_without_home(self):
    o = self.orgs('direct')
    home, partner, org_id = o['home'], o['partner'], o['partner_org']
    cid = partner['e_proj']['conversation_id']
    _, posted = partner['e_owner'].call('POST', f'/api/v1/conversations/{cid}/messages', {'body': 'Please send the screenshot.'})
    asked = posted['message']['id']
    c = Chrome(ignore_cert_errors=True).open_page(1280, 900)
    self.addCleanup(c.close)
    self._login_chrome_owner(c, home['base'])
    self.open_thread(c, org_id, cid)
    self.wait_clip_ready(c)
    self.assertTrue(c.eval(f"document.querySelector({json.dumps(SEND)}).disabled"))          # empty box: Send is off
    self.assertIn('Attach images', c.eval(f"document.querySelector({json.dumps(VIEW + ' .ext-attach-tip')}).dataset.tip"))
    home_before, partner_before = self.uploads(home), self.uploads(partner['ext'])
    note = self.text_file('notes.txt', 'Line one.\nLine two.\n')
    self.stage(c, PNG, note)
    c.wait_for(f"document.querySelectorAll({json.dumps(CHIPS + '.is-ready')}).length === 2", timeout=10)
    self.assertFalse(c.eval(f"document.querySelector({json.dumps(SEND)}).disabled"))         # files alone can go
    self.assertEqual(self.uploads(partner['ext']) - partner_before, 2)
    self.assertEqual(self.uploads(home) - home_before, 0)
    with home['lock']:
      self.assertFalse([r for r in home['records'] if 'attachments' in r[1] and r[0] != 'GET'], home['records'][-5:])
    # Attachment-only message, both files, in the staged order.
    self.board_click(c, SEND)
    c.wait_for(f"document.querySelectorAll({json.dumps(CHIPS)}).length === 0", timeout=10)
    msg = self.last_guest_message(partner, cid)
    self.assertEqual(msg['body'], '')
    self.assertEqual([a['filename'] for a in msg['attachments']], [PNG.name, 'notes.txt'])
    # A reply with text and a file; Send keeps the box focused.
    self.reply_to(c, asked)
    patch = self.text_file('fix.patch', 'diff --git a/x b/x\n')
    self.stage(c, patch)
    c.wait_for(f"document.querySelectorAll({json.dumps(CHIPS + '.is-ready')}).length === 1", timeout=10)
    self.type_text(c, 'Here is the patch.')
    self.board_click(c, SEND)
    c.wait_for(f"document.querySelectorAll({json.dumps(CHIPS)}).length === 0 && !document.querySelector({json.dumps(TA)}).value", timeout=10)
    self.assertTrue(c.eval(f"document.activeElement === document.querySelector({json.dumps(TA)})"))
    msg = self.last_guest_message(partner, cid)
    self.assertEqual((msg['body'], msg['reply_to']['id'], [a['filename'] for a in msg['attachments']]),
                     ('Here is the patch.', asked, ['fix.patch']))
    self.assertEqual(self.uploads(home) - home_before, 0)
    self.assertTrue(c.eval(f"document.querySelector({json.dumps(VIEW + ' .ext-reply-bar')}).hidden"))
    self.clean_console(c)

  # --- ii. limits and revocation ---------------------------------------------------------------------------------

  def test_pending_limit_retry_remove_and_revocation_mid_upload(self):
    o = self.orgs('limits')
    home, partner, org_id = o['home'], o['partner'], o['partner_org']
    cid = partner['e_proj']['conversation_id']
    self.fill(partner, cid, 3)
    gate = hold(self, partner['ext'], lambda method, path: method == 'POST' and path.startswith('/api/v1/attachments?'))
    c = Chrome(ignore_cert_errors=True).open_page(1280, 900)
    self.addCleanup(c.close)
    self._login_chrome_owner(c, home['base'])
    self.open_thread(c, org_id, cid)
    self.wait_clip_ready(c)
    c.eval("window.__revoked = []; const r = URL.revokeObjectURL.bind(URL); URL.revokeObjectURL = (u) => { __revoked.push(u); r(u); };")
    self.type_text(c, 'Draft that must survive.')
    second = PNG.parent / 'imgpop-1600x800.png'
    with mock.patch.object(attachments_mod, 'SHELL_PENDING_FILES', 1):
      self.stage(c, PNG, second)
      c.wait_for(f"document.querySelectorAll({json.dumps(CHIPS + '.is-ready')}).length === 1"
                 f" && document.querySelectorAll({json.dumps(CHIPS + '.is-error')}).length === 1", timeout=10)
      err = c.eval(f"document.querySelector({json.dumps(VIEW + ' .ext-upload-error')}).textContent")
      self.assertIn('Too many unsent files', err)
      self.assertTrue(c.eval(f"document.querySelector({json.dumps(SEND)}).disabled"))        # an error chip holds Send
      self.assertEqual(c.eval(f"document.querySelector({json.dumps(TA)}).value"), 'Draft that must survive.')
      # Remove revokes the preview; staging it again meets the same ceiling.
      src = c.eval(f"document.querySelector({json.dumps(CHIPS + '.is-error img')}).src")
      c.eval(f"document.querySelector({json.dumps(CHIPS + '.is-error .remove')}).click()")
      c.wait_for(f"document.querySelectorAll({json.dumps(CHIPS)}).length === 1", timeout=5)
      self.assertIn(src, c.eval('__revoked'))
      self.assertFalse(c.eval(f"document.querySelector({json.dumps(SEND)}).disabled"))
      self.stage(c, second)
      c.wait_for(f"document.querySelectorAll({json.dumps(CHIPS + '.is-error')}).length === 1", timeout=10)
    # Room again: Retry uploads it, and the message carries both files and the draft.
    c.eval(f"document.querySelector({json.dumps(CHIPS + '.is-error .staged-retry')}).click()")
    c.wait_for(f"document.querySelectorAll({json.dumps(CHIPS + '.is-ready')}).length === 2", timeout=10)
    self.board_click(c, SEND)
    c.wait_for(f"document.querySelectorAll({json.dumps(CHIPS)}).length === 0", timeout=10)
    msg = self.last_guest_message(partner, cid)
    self.assertEqual((msg['body'], len(msg['attachments'])), ('Draft that must survive.', 2))
    # Revoked mid-upload: the reply was already computed. Send then meets the revoked session: nothing is sent.
    gate.mode = 'after'
    self.stage(c, PNG)
    self.assertTrue(gate.seen.wait(10))
    partner['e_owner'].call('POST', f"/api/v1/admin/guests/{partner['guest_pid']}/shell-sessions/revoke", {})
    before = self.last_guest_message(partner, cid)['id']
    gate.release.set()
    # The event stream may notice the revocation first (the thread closes), or Send meets the revoked session.
    c.wait_for(f"document.querySelector({json.dumps(VIEW)}).hidden"
               f" || document.querySelectorAll({json.dumps(CHIPS + '.is-ready')}).length === 1", timeout=10)
    if not c.eval(f"document.querySelector({json.dumps(VIEW)}).hidden"):
      self.board_click(c, SEND)
    c.wait_for(f"document.querySelector({json.dumps(VIEW)}).hidden", timeout=10)
    self.assertEqual(self.last_guest_message(partner, cid)['id'], before)
    unbound = partner['ext']['app'].db.all(
      'SELECT a.id FROM attachments a WHERE uploader_id=? AND NOT EXISTS '
      '(SELECT 1 FROM message_attachments ma WHERE ma.attachment_id=a.id)', (partner['guest_pid'],))
    self.assertEqual(len(unbound), 1)
    self.clean_console(c, extra=('401', 'Unauthorized', 'ERR_'))

  # --- iii. phone: swipe and keyboard fit --------------------------------------------------------------------------

  def test_phone_swipe_closes_cancels_and_keeps_wide_blocks_then_fits_short_keyboards(self):
    o = self.orgs('swipe')
    home, partner, org_id = o['home'], o['partner'], o['partner_org']
    cid = partner['e_proj']['conversation_id']
    self.fill(partner, cid, 4)
    wide = 'x = "' + 'wide-' * 60 + '"'
    _, posted = partner['e_owner'].call('POST', f'/api/v1/conversations/{cid}/messages', {'body': '```\n' + wide + '\n```'})
    code_mid = posted['message']['id']
    c = Chrome(ignore_cert_errors=True).open_page(390, 844, mobile=True)
    self.addCleanup(c.close)
    self._login_chrome_owner(c, home['base'])
    self.open_thread(c, org_id, cid)
    c.wait_for("chatsGrid.classList.contains('swipe-ready') && chatsGrid.dataset.view === 'thread'", timeout=8)
    self.wait_clip_ready(c)
    self.reply_to_phone(c, code_mid)
    self.type_text(c, 'Keep this draft.')
    self.stage(c, PNG)
    c.wait_for(f"document.querySelectorAll({json.dumps(CHIPS + '.is-ready')}).length === 1", timeout=10)
    c.eval("document.activeElement.blur()")
    y = c.eval(f"(() => {{ const r = document.querySelector({json.dumps(VIEW + ' .ext-thread-scroll')}).getBoundingClientRect(); return Math.round(r.top + 60); }})()")
    # A short swipe settles back; the thread stays.
    self.swipe(c, y, [20, 40, 60, 70])
    c.wait_for("!chatsGrid.classList.contains('is-swiping') && !chatsGrid.classList.contains('is-settling')", timeout=3)
    self.assertTrue(c.eval("window.LyraFederation.hasActiveThread() && chatsGrid.dataset.view === 'thread'"))
    # A swipe that starts in the wide code block scrolls the block instead.
    pre = c.eval(f"""(() => {{ const p = document.querySelector({json.dumps(self.row(code_mid) + ' .md-pre')});
      p.scrollIntoView({{ block: 'center' }}); const r = p.getBoundingClientRect();
      return {{ y: Math.round(r.top + r.height / 2), wide: p.scrollWidth > p.clientWidth }}; }})()""")
    self.assertTrue(pre['wide'], pre)
    self.swipe(c, pre['y'], [40, 120, 220, 330])
    c.wait_for("!chatsGrid.classList.contains('is-swiping')", timeout=3)
    self.assertTrue(c.eval("window.LyraFederation.hasActiveThread()"))
    # A full swipe on the message list closes the thread through the Back path.
    self.swipe(c, y, [15, 60, 140, 240, 330])
    c.wait_for("!window.LyraFederation.hasActiveThread() && chatsGrid.dataset.view === 'list'", timeout=5)
    self.assertTrue(c.eval(f"document.querySelector({json.dumps(VIEW)}).hidden"))
    # Draft, reply and staged file come back with the thread.
    self.open_thread(c, org_id, cid)
    c.wait_for(f"document.querySelector({json.dumps(TA)}).value === 'Keep this draft.'"
               f" && document.querySelectorAll({json.dumps(CHIPS + '.is-ready')}).length === 1"
               f" && !document.querySelector({json.dumps(VIEW + ' .ext-reply-bar')}).hidden", timeout=8)
    # Short keyboards at three phone widths: Send stays on screen with a reply and a file staged.
    for width in (360, 390, 430):
      c.send('Emulation.setDeviceMetricsOverride', {'width': width, 'height': 844, 'deviceScaleFactor': 2, 'mobile': True})
      for h in (440, 220, 155):
        got = c.eval(f"""(async () => {{
          const root = document.documentElement, fit = window.LyraBoard.keyboardFit({h});
          root.dataset.kb = '1'; root.style.setProperty('--app-h', '{h}px'); root.style.setProperty('--app-top', '0px');
          if (fit === 'full') delete root.dataset.kbFit; else root.dataset.kbFit = fit;
          await new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)));
          const q = (s) => document.querySelector('{VIEW} ' + s), shown = (n) => !!n && n.getClientRects().length > 0;
          const send = q('.ext-composer button[type="submit"]').getBoundingClientRect();
          return {{ fit, sendBottom: send.bottom, sendTop: send.top, head: shown(q('.ext-thread-head')),
            context: shown(q('.ext-thread-context')), strip: shown(q('.ext-staged')), reply: shown(q('.ext-reply-bar')),
            chip: shown(q('.ext-compose-fit')) ? q('.ext-compose-fit').textContent : '',
            overflow: root.scrollWidth > innerWidth }};
        }})()""")
        where = f'{width}x{h}'
        self.assertLessEqual(got['sendBottom'], h + .5, (where, got))
        self.assertFalse(got['overflow'], (where, got))
        self.assertEqual(got['head'], got['fit'] != 'minimal', (where, got))
        if got['fit'] == 'full':
          self.assertTrue(got['strip'] and got['reply'] and not got['chip'], (where, got))
        else:
          self.assertFalse(got['strip'] or got['reply'], (where, got))
          self.assertEqual(got['chip'], f'Replying to #{code_mid} · 1 file', (where, got))
          if got['fit'] == 'compact':
            self.assertFalse(got['context'], (where, got))
    self.clean_console(c)

  def reply_to_phone(self, c, mid):
    if not c.eval(f"document.querySelector({json.dumps(self.row(mid))}).classList.contains('is-tools')"):
      self.board_click(c, self.row(mid) + ' .msg-body')
      c.wait_for(f"document.querySelector({json.dumps(self.row(mid))}).classList.contains('is-tools')", timeout=3)
    self.board_click(c, self.row(mid) + ' .msg-tools .msg-more')
    c.wait_for("!!document.querySelector('.ext-msg-menu [role=\"menuitem\"]')", timeout=3)
    c.eval("Array.from(document.querySelectorAll('.ext-msg-menu [role=\"menuitem\"]')).find((b) => /Reply/.test(b.textContent)).click()")
    c.wait_for(f"!document.querySelector({json.dumps(VIEW + ' .ext-reply-bar')}).hidden", timeout=3)

  # --- CR #2844 rework -------------------------------------------------------------------------------------------

  def test_detached_retry_from_one_org_never_uploads_to_another_with_the_same_chat_id(self):
    o = self.orgs('detached', second=True)
    home, a, b = o['home'], o['partner'], o['second']
    cid = a['e_proj']['conversation_id']
    self.assertEqual(b['e_proj']['conversation_id'], cid)                       # both orgs call their chat the same id
    self.fill(a, cid, 2)
    self.fill(b, cid, 2)
    c = Chrome(ignore_cert_errors=True).open_page(1280, 900)
    self.addCleanup(c.close)
    self._login_chrome_owner(c, home['base'])
    self.open_thread(c, o['partner_org'], cid)
    self.wait_clip_ready(c)
    with mock.patch.object(attachments_mod, 'SHELL_PENDING_FILES', 0):
      self.stage(c, PNG)
      c.wait_for(f"document.querySelectorAll({json.dumps(CHIPS + '.is-error')}).length === 1", timeout=10)
    c.eval(f"window.__retryA = document.querySelector({json.dumps(CHIPS + '.is-error .staged-retry')})")
    a_before, b_before = self.uploads(a['ext']), self.uploads(b['ext'])
    self.open_thread(c, o['second_org'], cid)
    self.wait_clip_ready(c)
    self.assertFalse(c.eval('__retryA.isConnected'))
    c.eval('__retryA.click()')                                                   # the detached Org A button
    time.sleep(1)
    self.assertEqual((self.uploads(a['ext']), self.uploads(b['ext'])), (a_before, b_before))
    self.assertEqual(c.eval(f"document.querySelectorAll({json.dumps(CHIPS)}).length"), 0)
    # Back on Org A the file is still staged, and its live Retry goes to Org A only.
    self.open_thread(c, o['partner_org'], cid)
    c.wait_for(f"document.querySelectorAll({json.dumps(CHIPS + '.is-error')}).length === 1", timeout=8)
    self.board_click(c, CHIPS + '.is-error .staged-retry')
    c.wait_for(f"document.querySelectorAll({json.dumps(CHIPS + '.is-ready')}).length === 1", timeout=10)
    self.assertEqual((self.uploads(a['ext']), self.uploads(b['ext'])), (a_before + 1, b_before))
    self.clean_console(c)

  def test_rejoining_the_same_org_mid_upload_retires_the_old_file_and_takes_new_ones(self):
    o = self.orgs('rejoin')
    home, partner, org_id = o['home'], o['partner'], o['partner_org']
    cid = partner['e_proj']['conversation_id']
    self.fill(partner, cid, 2)
    gate = hold(self, partner['ext'], lambda method, path: method == 'POST' and path.startswith('/api/v1/attachments?'))
    c = Chrome(ignore_cert_errors=True).open_page(1280, 900)
    self.addCleanup(c.close)
    self._login_chrome_owner(c, home['base'])
    self.open_thread(c, org_id, cid)
    self.wait_clip_ready(c)
    c.eval("window.__revoked = []; const r = URL.revokeObjectURL.bind(URL); URL.revokeObjectURL = (u) => { __revoked.push(u); r(u); };")
    self.type_text(c, 'Draft across a rejoin.')
    gate.mode = 'after'
    self.stage(c, PNG)
    self.assertTrue(gate.seen.wait(10))
    old_src = c.eval(f"document.querySelector({json.dumps(CHIPS + ' img')}).src")
    # Rejoin the same org and user from Guests while the upload is still out.
    c.eval("setTab('guests', false); document.querySelector('#guests-tab-orgs')?.click()")
    c.wait_for("!!document.querySelector('#fed-join-form') || !!document.querySelector('.fed-toggle-join-btn')", timeout=10)
    if not c.eval("!!document.querySelector('#fed-join-form')?.getClientRects().length"):
      self.board_click(c, '.fed-toggle-join-btn')
      c.wait_for("!!document.querySelector('#fed-join-form')?.getClientRects().length", timeout=5)
    c.eval(f"""(() => {{
      const f = document.querySelector('#fed-join-form');
      f.querySelector('input[name="server_url"]').value = {json.dumps(partner['ext']['base'])};
      f.querySelector('input[name="username"]').value = {json.dumps(partner['guest_username'])};
      f.querySelector('input[name="password"]').value = {json.dumps(_t335._t324.PASSWORD)};
    }})()""")
    self.board_click(c, '#fed-join-form button[type="submit"]')
    c.wait_for(f"window.LyraFederation && document.querySelectorAll('.fed-org-card').length >= 1", timeout=12)
    gate.release.set()
    c.eval("setTab('chats', false)")
    # Task #352: the view is recorded as shown only once it is whole, so the key comes with the message box. If it
    # ever does not, say what the view holds and what the console said (the build error is logged there).
    c.wait_for(f"!document.querySelector({json.dumps(VIEW)}).hidden && document.querySelector({json.dumps(VIEW)}).dataset.threadKey === '{org_id}:{cid}'"
               f" && !!document.querySelector({json.dumps(TA)})", timeout=12,
               diagnose=lambda: {'view': c.eval(f"(document.querySelector({json.dumps(VIEW)})?.outerHTML || '').slice(0, 500)"),
                                 'console': c.console_problems()})
    c.wait_for(f"document.querySelectorAll({json.dumps(CHIPS)}).length === 0", timeout=8)
    self.assertIn(old_src, c.eval('__revoked'))
    self.assertEqual(c.eval(f"document.querySelector({json.dumps(TA)}).value"), 'Draft across a rejoin.')
    # No Back or reopen: a new file goes up on the new session at once, and the message carries it.
    gate.mode = None
    self.wait_clip_ready(c)
    self.stage(c, PNG)
    c.wait_for(f"document.querySelectorAll({json.dumps(CHIPS + '.is-ready')}).length === 1", timeout=10)
    self.board_click(c, SEND)
    c.wait_for(f"document.querySelectorAll({json.dumps(CHIPS)}).length === 0", timeout=10)
    msg = self.last_guest_message(partner, cid)
    self.assertEqual((msg['body'], len(msg['attachments'])), ('Draft across a rejoin.', 1))
    self.clean_console(c)

  # (width, device height, keyboard --app-h or None for a rotated phone without a keyboard), CR #2844 and #2850.
  FIT_CASES = [(360, 844, 440), (390, 844, 440), (430, 844, 440), (390, 844, 270), (390, 844, 261), (390, 844, 260),
               (390, 844, 220), (390, 844, 155), (844, 390, 300), (800, 360, None), (844, 390, None), (932, 430, None)]

  def fit(self, c, width, device_h, kb_h, controls=()):
    """Send (and any listed controls) inside the room the thread has, and hit by elementFromPoint at the centre."""
    c.send('Emulation.setDeviceMetricsOverride', {'width': width, 'height': device_h, 'deviceScaleFactor': 2, 'mobile': True})
    return c.eval(f"""(async () => {{
      const root = document.documentElement, kb = {json.dumps(kb_h)};
      if (kb) {{
        const fit = window.LyraBoard.keyboardFit(kb);
        root.dataset.kb = '1'; root.style.setProperty('--app-h', kb + 'px'); root.style.setProperty('--app-top', '0px');
        if (fit === 'full') delete root.dataset.kbFit; else root.dataset.kbFit = fit;
      }} else {{
        delete root.dataset.kb; delete root.dataset.kbFit; root.style.removeProperty('--app-h'); root.style.removeProperty('--app-top');
      }}
      await new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(() => setTimeout(r, 40))));
      const limit = kb || innerHeight, out = {{ limit, cls: document.querySelector({json.dumps(VIEW)}).className, miss: [] }};
      for (const sel of [{json.dumps(SEND)}, ...{json.dumps(list(controls))}]) {{
        const e = document.querySelector(sel);
        if (!e) {{ out.miss.push(sel + ' missing'); continue; }}
        const r = e.getBoundingClientRect(), hit = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
        if (!(r.width > 0 && r.top >= -.5 && r.bottom <= limit + .5 && hit && (hit === e || e.contains(hit))))
          out.miss.push([sel, Math.round(r.top), Math.round(r.bottom)]);
      }}
      out.enabled = !document.querySelector({json.dumps(SEND)}).disabled;
      return out;
    }})()""")

  def test_send_stays_on_screen_and_hittable_on_short_and_rotated_screens(self):
    o = self.orgs('eight')
    home, partner, org_id = o['home'], o['partner'], o['partner_org']
    cid = partner['e_proj']['conversation_id']
    self.fill(partner, cid, 3)
    _, posted = partner['e_owner'].call('POST', f'/api/v1/conversations/{cid}/messages', {'body': 'Reply to this one.'})
    mid = posted['message']['id']
    c = Chrome(ignore_cert_errors=True).open_page(390, 844, mobile=True)
    self.addCleanup(c.close)
    self._login_chrome_owner(c, home['base'])
    self.open_thread(c, org_id, cid)
    self.wait_clip_ready(c)
    self.reply_to_phone(c, mid)
    self.type_text(c, 'A caption for these files.')
    c.eval("document.activeElement.blur()")
    for count in (1, 8):
      self.stage(c, *([PNG] * (count - len(self.chips(c)))))
      c.wait_for(f"document.querySelectorAll({json.dumps(CHIPS + '.is-ready')}).length === {count}", timeout=20)
      for width, device_h, kb_h in self.FIT_CASES:
        got = self.fit(c, width, device_h, kb_h)
        where = f"{count} file(s) {width}x{kb_h or device_h}{' keyboard' if kb_h else ' rotated'}"
        self.assertEqual(got['miss'], [], (where, got))
        self.assertTrue(got['enabled'], (where, got))
        if (kb_h or device_h) <= 260:
          self.assertIn('is-tight', got['cls'], (where, got))
    self.clean_console(c)

  def test_failed_file_keeps_reachable_retry_and_remove_on_a_rotated_phone(self):
    o = self.orgs('rotated')
    home, partner, org_id = o['home'], o['partner'], o['partner_org']
    cid = partner['e_proj']['conversation_id']
    self.fill(partner, cid, 3)
    c = Chrome(ignore_cert_errors=True).open_page(390, 844, mobile=True)
    self.addCleanup(c.close)
    self._login_chrome_owner(c, home['base'])
    self.open_thread(c, org_id, cid)
    self.wait_clip_ready(c)
    self.type_text(c, 'Caption kept through a failure.')
    c.eval("document.activeElement.blur()")
    retry, remove = CHIPS + '.is-error .staged-retry', CHIPS + '.is-error .remove'
    with mock.patch.object(attachments_mod, 'SHELL_PENDING_FILES', 1):
      self.stage(c, PNG, PNG)
      c.wait_for(f"document.querySelectorAll({json.dumps(CHIPS + '.is-error')}).length === 1", timeout=10)
      for width, device_h, kb_h in ((844, 390, None), (800, 360, None), (390, 844, 220), (844, 390, 300)):
        got = self.fit(c, width, device_h, kb_h, controls=(retry, remove))
        self.assertEqual(got['miss'], [], (width, device_h, kb_h, got))
        self.assertIn('is-tight', got['cls'], got)
        self.assertFalse(got['enabled'], got)                    # a failed file holds Send until it is retried or removed
      # Real taps at the reachable spots: Remove takes the failed file away; Send is ready with the good one.
      self.fit(c, 844, 390, None)
      self.board_click(c, remove)
      c.wait_for(f"document.querySelectorAll({json.dumps(CHIPS)}).length === 1"
                 f" && !document.querySelector({json.dumps(SEND)}).disabled", timeout=5)
      self.stage(c, PNG)
      c.wait_for(f"document.querySelectorAll({json.dumps(CHIPS + '.is-error')}).length === 1", timeout=10)
    self.fit(c, 844, 390, None)
    self.board_click(c, retry)
    c.wait_for(f"document.querySelectorAll({json.dumps(CHIPS + '.is-ready')}).length === 2", timeout=10)
    got = self.fit(c, 844, 390, None)
    self.assertEqual((got['miss'], got['enabled']), ([], True), got)
    self.board_click(c, SEND)
    c.wait_for(f"document.querySelectorAll({json.dumps(CHIPS)}).length === 0", timeout=10)
    msg = self.last_guest_message(partner, cid)
    self.assertEqual((msg['body'], len(msg['attachments'])), ('Caption kept through a failure.', 2))
    self.clean_console(c)

  def test_pending_limit_copy_does_not_promise_that_removing_frees_space(self):
    o = self.orgs('copy')
    home, partner, org_id = o['home'], o['partner'], o['partner_org']
    cid = partner['e_proj']['conversation_id']
    self.fill(partner, cid, 2)
    c = Chrome(ignore_cert_errors=True).open_page(1280, 900)
    self.addCleanup(c.close)
    self._login_chrome_owner(c, home['base'])
    self.open_thread(c, org_id, cid)
    self.wait_clip_ready(c)
    with mock.patch.object(attachments_mod, 'SHELL_PENDING_FILES', 0):
      self.stage(c, PNG)
      c.wait_for(f"document.querySelectorAll({json.dumps(CHIPS + '.is-error')}).length === 1", timeout=10)
    text = c.eval(f"document.querySelector({json.dumps(VIEW + ' .ext-upload-error')}).textContent")
    self.assertIn('Send the files that are ready', text)
    self.assertIn('does not free that space', text)
    self.assertNotIn('remove some first', text.lower())
    self.clean_console(c)

  # --- iv. older remotes ------------------------------------------------------------------------------------------

  def test_older_remote_keeps_text_sending_with_the_paperclip_off(self):
    real = GuestTokensMixin.guest_capabilities

    def older(self, *, shell=False):
      caps = real(self, shell=shell)
      caps.pop('attachment_upload_v1', None)
      return caps

    with mock.patch.object(GuestTokensMixin, 'guest_capabilities', older):
      o = self.orgs('legacy')
      home, partner, org_id = o['home'], o['partner'], o['partner_org']
      cid = partner['e_proj']['conversation_id']
      self.fill(partner, cid, 2)
      c = Chrome(ignore_cert_errors=True).open_page(390, 844, mobile=True)
      self.addCleanup(c.close)
      self._login_chrome_owner(c, home['base'])
      self.open_thread(c, org_id, cid)
      c.eval("window.__picks = 0; const k = HTMLInputElement.prototype.click;"
             " HTMLInputElement.prototype.click = function () { if (this.type === 'file') __picks++; return k.call(this); };")
      self.assertEqual(c.eval(f"document.querySelector({json.dumps(CLIP)}).getAttribute('aria-disabled')"), 'true')
      self.assertIn('older Lyra', c.eval(f"document.querySelector({json.dumps(VIEW + ' .ext-attach-tip')}).dataset.tip"))
      self.board_click(c, CLIP)
      self.assertEqual(c.eval('__picks'), 0)
      self.assertTrue(c.eval(f"document.querySelector({json.dumps(SEND)}).disabled"))
      self.type_text(c, 'Text still goes to an older org.')
      self.assertFalse(c.eval(f"document.querySelector({json.dumps(SEND)}).disabled"))
      self.board_click(c, SEND)
      c.wait_for(f"!document.querySelector({json.dumps(TA)}).value", timeout=8)
      msg = self.last_guest_message(partner, cid)
      self.assertEqual((msg['body'], msg['attachments']), ('Text still goes to an older org.', []))
      with partner['ext']['lock']:
        self.assertFalse([r for r in partner['ext']['records'] if r[1].startswith('/api/v1/attachments')])
      self.clean_console(c)


if __name__ == '__main__':
  unittest.main()
