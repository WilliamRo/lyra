"""Task #453: Lyra asks its questions and reports its errors inside the page, not in the browser's own boxes.

The system draws the browser's confirm and alert boxes: they end full screen, ignore the theme and freeze the page.
1. No file of ours calls them, and every question and every error notice has its words.
2. Each control that asks: its words, nothing sent before the answer or after a no, the focus back where it was.
   (Removing the missing files of a draft is in test_board_e2e.)
3. Only the answer button means yes: not a press beside the dialog, a double-click, a key still held or a zoomed board.
4. One at a time: a second one waits, the same one is not asked twice. Signing out means no, and so does a dialog whose
   file did not load.
5. An error notice says what failed and why. The focus goes back also when the page was redrawn behind the dialog.
6. A dialog opens above a full-size widget or the group drawer and leaves it as it was.
7. Light and dark, desktop and phone: size, contrast, tap targets, a long list of names.
8. While the dialog's files are still loading: every question is kept, in order and for its own target. Escape, leaving
   the view, another panel, signing out and a failed load drop them.
"""

import json
import os
from pathlib import Path
import re
import sys
import time
import unittest

TESTS = Path(__file__).resolve().parent
STATIC = TESTS.parent / 'lyra_server' / 'static'
for _p in (TESTS.parent, TESTS, TESTS / 'js'):
  if str(_p) not in sys.path:
    sys.path.insert(0, str(_p))

import qa_board as board  # noqa: E402
from cdp import CHROME_REQUIRED, Chrome, find_chrome  # noqa: E402

J = json.dumps
DIALOG = 'dialog.alert-dialog[open]'
YES = DIALOG + ' .sheet-actions button:last-child'
NO = DIALOG + ' .sheet-actions button:first-child'
READY = "MOD.lazy.isLoaded('alert-dialog')"
# confirm(…), or window.alert by any name of the window and even without a call, but not confirmDialog(…) or an object's own method
NATIVE = re.compile(r'(?<![\w$.])(?:(?:window|root|self|top|parent|globalThis)\s*\??\.\s*(?:alert|confirm|prompt)\b'
                    r'|(?:alert|confirm|prompt)\s*(?:\?\.\s*)?\()')

# __sent: every write of the page, as "METHOD /path". The ones that match __refuse get an error instead of the server.
# __quiet(): no request has been running for a moment, so nothing moves under the pointer. __hit: a real click has
# reached the element __aim selects.
WATCH = """
  window.__sent = [];
  window.addEventListener('click', (ev) => { if (ev.detail && ev.target.closest(window.__aim)) window.__hit = true; }, true);
  const realFetch = window.fetch;
  let running = 0, last = 0;
  window.fetch = async function (url, opts) {
    const call = (opts?.method || 'GET') + ' ' + (url?.url || url);
    if (!call.startsWith('GET')) window.__sent.push(call);
    if (window.__refuse?.test(call)) {
      return new Response('{"error": "conflict", "message": "The server said no."}',
        { status: 409, headers: { 'Content-Type': 'application/json' } });
    }
    running += 1;
    try { return await realFetch.apply(this, arguments); } finally { running -= 1; last = performance.now(); }
  };
  window.__quiet = async () => {
    while (running || performance.now() - last < 150) await new Promise((r) => setTimeout(r, 20));
  };
"""

# What a person sees of the dialog, and which of its buttons has the keyboard.
SHOWN = f"""(() => {{
  const d = document.querySelector({J(DIALOG)}), b = [...d.querySelectorAll('.sheet-actions button')], r = d.getBoundingClientRect();
  return {{
    words: [...d.querySelectorAll('h2, p')].map((n) => n.textContent).join(' '), buttons: b.map((x) => x.textContent),
    red: b.at(-1).classList.contains('danger'), keyboard: document.activeElement.textContent,
    onTop: d.matches(':modal') && d.contains(document.elementFromPoint(r.left + r.width / 2, r.top + 12)),
  }};
}})()"""

LOOKS = f"""(() => {{
  const d = document.querySelector({J(DIALOG)}), r = d.getBoundingClientRect(), css = getComputedStyle;
  const pen = Object.assign(document.createElement('canvas'), {{ width: 1, height: 1 }}).getContext('2d');
  const paint = (...layers) => {{
    for (const c of layers) {{ pen.fillStyle = c; pen.fillRect(0, 0, 1, 1); }}
    return [...pen.getImageData(0, 0, 1, 1).data].slice(0, 3);
  }};
  const light = (rgb) => rgb.map((v) => v / 255).map((v) => v <= .04045 ? v / 12.92 : ((v + .055) / 1.055) ** 2.4)
    .reduce((sum, v, i) => sum + v * [.2126, .7152, .0722][i], 0);
  const contrast = (color, ...under) => {{
    const [a, b] = [light(paint(...under)), light(paint(...under, color))].sort((x, y) => y - x);
    return (a + .05) / (b + .05);
  }};
  const card = css(d).backgroundColor;
  return {{
    margins: [r.left, innerWidth - r.right, r.top, innerHeight - r.bottom], width: r.width, card: paint(card),
    sideways: d.scrollWidth > d.clientWidth, scrolls: d.scrollHeight > d.clientHeight,
    words: [...d.querySelectorAll('h2, p')].map((n) => contrast(css(n).color, card)),
    buttons: [...d.querySelectorAll('.sheet-actions button')].map((b) => {{
      const own = css(b), face = css(b, '::before').content === 'none' ? own : css(b, '::before'), q = b.getBoundingClientRect();
      const hit = (x, y) => document.elementFromPoint(q.left + q.width / 2 + x, q.top + q.height / 2 + y) === b;
      return {{ face: parseFloat(face.height), contrast: contrast(own.color, card, face.backgroundColor), ink: paint(own.color),
        tall: hit(0, -21.5) && hit(0, 21.5), wide: q.width >= 44 && hit(2 - q.width / 2, 0) && hit(q.width / 2 - 2, 0) }};
    }}),
  }};
}})()"""


class Task453SourceTests(unittest.TestCase):

  def setUp(self):
    self.code = {p.name: p.read_text(encoding='utf-8') for p in [*STATIC.glob('*.js'), *STATIC.glob('*.html')]}

  def test_no_file_of_ours_opens_a_box_of_the_browser(self):
    for call in ('window.confirm(x)', 'if (!confirm (x))', '!root.confirm(x)', "self . prompt('x')", 'globalThis?.alert?.(x)',
                 'alert?.(x)', 'const ask = window.confirm;'):
      self.assertRegex(call, NATIVE)
    for call in ('confirmDialog(x)', 'root.confirmDialog(x)', 'ui.confirm(x)', 'onconfirm(x)', 'state.prompt?.id'):
      self.assertNotRegex(call, NATIVE)
    self.assertIn('app.js', self.code)
    self.assertEqual([f'{name}: {m.group(0)}' for name, src in self.code.items() for m in NATIVE.finditer(src)], [])

  def test_every_question_and_every_error_notice_has_its_words(self):
    words = self.code.pop('alert-dialog.js')
    used = {call for src in self.code.values() for call in re.findall(r"\b(confirm|alert)Dialog\('([\w-]+)'", src)}
    asked = re.search(r'CLEANUP_CONFIRM = \[(.+)\]', self.code['senate.js']).group(1)
    used |= {('confirm', action) for action in re.findall(r"'(\w+)'", asked)}

    def written(kind, table):
      return {(kind, key) for key in re.findall(r"^    '([\w-]+)': ", words.split(f'const {table} = {{')[1].split('\n  };')[0], re.M)}

    self.assertEqual(used, written('confirm', 'QUESTIONS') | written('alert', 'FAILED'))
    self.assertEqual(len(used), 14 + 8)


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task453E2E(unittest.TestCase):

  @classmethod
  def setUpClass(cls):
    if not find_chrome():
      raise RuntimeError(CHROME_REQUIRED)

  def setUp(self):
    self.home = board.SeededBoard()
    self.addCleanup(self.home.close)
    self.owner, self.c = self.home.owner, None
    self.addCleanup(lambda: self.c and self.c.close())
    for name in ('ada', 'bea'):
      self.home.join(name, name.title(), 'box', 'anthropic')
    self.ada, self.bea = self.home.ids['ada'], self.home.ids['bea']
    self.context = 70
    self.work()

  # --- helpers ---------------------------------------------------------------------------------------------------

  def work(self):
    """Ada's context fills up a little more, which draws her details again."""
    self.context += 1
    self.home.checkin('ada', status={'context_pct': self.context, 'activity': {'state': 'waiting_input'}}, compact=True)

  def open(self, width=1440, height=900, theme='light', tab=None, hold=()):
    if self.c:
      self.c.close()
    self.phone = width < 640
    self.c = c = Chrome().open_page(width, height, mobile=self.phone)
    name, _, value = self.owner.cookie.partition('=')
    c.send('Network.setCookie', {'name': name, 'value': value, 'domain': '127.0.0.1', 'path': '/'})
    c.send('Emulation.setEmulatedMedia', {'features': [{'name': 'prefers-color-scheme', 'value': theme}]})
    c.send('Page.addScriptToEvaluateOnNewDocument', {'source': WATCH})
    if hold:                                                   # nothing loads ahead of time, so a question has to ask for its files
      c.send('Page.addScriptToEvaluateOnNewDocument', {'source': "Object.defineProperty(navigator, 'connection', { value: { saveData: true } })"})
    c.navigate(self.home.base + '/')
    c.wait_for('!!S.board', timeout=20)
    if hold:
      self.passed = []
      c.send('Fetch.enable', {'patterns': [{'urlPattern': f'*/{name}*'} for name in hold]})
    if tab:
      c.eval(f'setTab({J(tab)})')
    return c

  def let(self, name, go='continueRequest', **how):
    """The held request for this file goes on, or fails."""
    for _ in range(160):
      asked = [e['params'] for e in self.c.events if e.get('method') == 'Fetch.requestPaused']
      held = [p['requestId'] for p in asked if f'/{name}?' in p['request']['url'] and p['requestId'] not in self.passed]
      if held:
        self.passed.append(held[0])
        return self.c.send('Fetch.' + go, {'requestId': held[0], **how})
      time.sleep(.05)
    self.fail(f'nothing asked for {name}')

  def wait_el(self, selector, timeout=8):
    self.c.wait_for(f'!!document.querySelector({J(selector)})', timeout=timeout)
    return selector

  def center(self, selector):
    x, y, hit = self.c.eval(f"""__quiet().then(() => {{ const el = document.querySelector({J(selector)}); if (!el) return [0, 0, 'missing'];
      el.scrollIntoView({{ block: el.closest('dialog') ? 'nearest' : 'center', behavior: 'instant' }});
      const r = el.getBoundingClientRect(), x = r.x + r.width / 2, y = r.y + r.height / 2, top = document.elementFromPoint(x, y);
      return [x, y, el.contains(top) ? '' : 'covered by ' + top?.outerHTML.slice(0, 160)]; }})""")
    self.assertEqual(hit, '', selector)
    return x, y

  def mouse(self, kind, at, count=1):
    x, y = at
    self.c.send('Input.dispatchMouseEvent', {'type': 'mouse' + kind, 'x': x, 'y': y, 'clickCount': count,
                                             'button': 'none' if kind == 'Moved' else 'left'})

  def press(self, start, end=None):
    if self.phone:
      return self.c.tap(*start)
    for kind, at in (('Moved', start), ('Pressed', start), ('Moved', end or start), ('Released', end or start)):
      self.mouse(kind, at)

  def click(self, selector):
    """A real click. When the page draws the control again or moves it between a look and the press, the click is lost,
    and the press is repeated."""
    for _ in range(4):
      if not self.phone:
        self.mouse('Moved', self.center(selector))             # some buttons show only under the pointer
      self.c.eval(f'window.__aim = {J(selector)}; window.__hit = false')
      self.press(self.center(selector))
      if self.c.eval('(async () => { for (let i = 0; i < 30 && !__hit; i++) await new Promise((r) => setTimeout(r, 20)); return __hit; })()'):
        return
    self.fail('no click reached ' + selector)

  def key(self, key, vk, text=None, modifiers=0, kinds=('keyDown', 'keyUp'), repeat=False):
    for kind in kinds:
      self.c.send('Input.dispatchKeyEvent', {
        'type': kind, 'key': key, 'code': {' ': 'Space', 'k': 'KeyK'}.get(key, key), 'windowsVirtualKeyCode': vk,
        'modifiers': modifiers, 'autoRepeat': repeat, **({'text': text} if text and kind == 'keyDown' else {})})

  def enter(self, **kw):
    self.key('Enter', 13, '\r', **kw)

  def escape(self):
    self.key('Escape', 27)

  def is_open(self):
    return self.c.eval(f'!!document.querySelector({J(DIALOG)})')

  def shown(self):
    self.wait_el(DIALOG)
    got = self.c.eval(SHOWN)
    self.assertTrue(got.pop('onTop'), 'above everything else')
    return got

  def answer(self, button=YES, double=False):
    """A real press. The dialog takes one in its first 0.4 s for the second half of a double-click."""
    time.sleep(.45)
    at = self.center(button)
    self.press(at)
    if double:
      self.mouse('Pressed', at, 2)
      self.mouse('Released', at, 2)

  def sent(self, call):
    return [s for s in self.c.eval('__sent') if re.search(call, s)]

  def assert_focus(self, selector):
    self.assertTrue(self.c.eval(f'document.activeElement === document.querySelector({J(selector)})'),
                    self.c.eval('document.activeElement.outerHTML.slice(0, 200)'))

  def asks(self, control, words, yes, call, no='Cancel', red=True):
    """The control asks. The page goes on behind the question. Escape sends nothing and gives the focus back. The
    answer sends its one request."""
    with self.subTest(question=words):
      self.wait_el(control)
      before = len(self.sent(call))
      self.click(control)
      self.assertEqual(self.shown(), {'words': words, 'buttons': [no, yes], 'red': red, 'keyboard': no if red else yes})
      self.redraw()
      self.escape()
      self.assertFalse(self.is_open())
      self.assert_focus(control)
      self.click(control)
      self.shown()
      self.assertEqual(len(self.sent(call)), before, 'nothing is sent before the answer')
      self.answer()
      self.c.wait_for(f'__sent.filter((s) => /{call}/.test(s)).length === {before + 1}', timeout=6)
      self.assertFalse(self.is_open())

  def fails(self, control, words, question=False, press=None, back=True):
    """The control's request is refused. The page goes on behind the notice, and the focus still finds its way back."""
    with self.subTest(error=words):
      (press or self.click)(self.wait_el(control))
      if question:
        self.shown()
        self.answer()
        self.c.wait_for(f'document.querySelector({J(DIALOG)})?.textContent.includes("The server")', timeout=6)
      self.assertEqual(self.shown(), {'words': words + ' The server said no.', 'buttons': ['OK'], 'red': False, 'keyboard': 'OK'})
      self.redraw()
      self.answer()
      self.assertFalse(self.is_open())
      if back:
        self.assert_focus(control)

  def redraw(self):
    """Something happens on the board, and a message arrives in Ada's chat."""
    self.c.eval('window.__board = S.snap.board.committed; window.__convs = S.snap.convs.committed; void 0')
    self.work()
    self.home.agents['ada'].call('POST', '/api/v1/messages', {'to': 'owner', 'body': f'Meanwhile {self.context}'})
    self.c.wait_for('S.snap.board.committed > __board && S.snap.convs.committed > __convs', timeout=8)
    self.c.eval('new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)))')

  def details(self, pid):
    """An agent's details, open in the sidebar."""
    if not self.c.eval(f"!!document.querySelector('#agent-details-{pid}')"):
      self.click(self.wait_el(f'.agent[data-agent-id="{pid}"] .agent-main'))
    return self.wait_el(f'#agent-details-{pid}') + ' '

  def unconfirmed(self, body):
    """A message to Ada whose delivery broke off halfway, so Lyra offers to send it again."""
    sent = self.owner.call('POST', '/api/v1/messages', {'to': self.ada, 'body': body})['message']
    lease = self.home.agents['ada'].call('POST', '/api/v1/deliveries/claim?wait=0')['lease_id']
    self.home.agents['ada'].call('POST', f'/api/v1/deliveries/{lease}/unconfirmed', {'reason': 'the stream stopped'})
    return sent['conversation_id'], f'.msg[data-msg-id="{sent["id"]}"] .receipt[data-kind="unconfirmed"] .rc-btn'

  def project(self):
    made = self.owner.call('POST', '/api/v1/projects', {'name': 'Garden', 'member_ids': [self.ada]})['project']
    task = self.owner.call('POST', f'/api/v1/projects/{made["id"]}/tasks', {'title': 'Water it', 'assignee_ids': [self.ada]})['task']
    return made, task

  def clean(self):
    """No box of the browser and no error in the console."""
    self.assertEqual([e['params'] for e in self.c.events if e.get('method') == 'Page.javascriptDialogOpening'], [])
    self.assertEqual(self.c.console_problems(), [])

  # --- tests -----------------------------------------------------------------------------------------------------

  def test_01_agents_and_messages(self):
    conv, retry = self.unconfirmed('Did this arrive?')
    c = self.open()
    self.asks(self.details(self.ada) + '[data-act="compact"]', "Compact Ada's context? After the current turn, the conversation "
              "so far is replaced by a summary. This can't be undone.", 'Compact', '\\/compact$', red=False)
    self.asks(self.details(self.bea) + '.control-danger button', 'Revoke Bea? Its waiting messages will fail.', 'Revoke', '\\/revoke$')
    c.eval(f'openConv({conv})')
    self.asks(retry, 'Retry delivery? The agent may have received it already; it will be marked as a retry.', 'Retry',
              '\\/retry$', red=False)
    self.clean()

  def test_02_guests_and_the_senate(self):
    invites = '/api/v1/admin/guests/invites'
    bob = board.Http(self.home.base).call('POST', '/api/v1/auth/guest/signup', {
      'code': self.owner.call('POST', invites, {'label': 'Bob'})['code'], 'username': 'bob', 'password': board.PASSWORD})
    bob = bob['user']['principal_id']
    self.owner.call('POST', invites, {'label': 'Workshop'})
    self.owner.call('POST', '/api/v1/admin/invites', {'display_name': 'Dov', 'handle': 'dov'})
    self.owner.call('POST', '/api/v1/senate/consuls', {'principal_id': self.ada})
    self.owner.call('POST', '/api/v1/senate/senators', {'principal_id': self.bea})
    self.owner.call('POST', '/api/v1/servers', {'slug': 'relay', 'name': 'Relay', 'kind': 'server', 'status': 'active'})
    invite = {'yes': 'Cancel invite', 'no': 'Keep invite'}

    c = self.open(tab='guests')
    self.click(self.wait_el('.guest-open-disclosure'))
    self.asks('.guest-invite-table .danger', 'Cancel the invite for Workshop? The code will stop working.', call='DELETE .*guests\\/invites\\/', **invite)
    self.click(f'[data-guest-id="{bob}"] .guest-row-toggle')
    self.asks('.guest-disable', 'Disable bob? Their guest sessions will end.', 'Disable guest', f'DELETE .*guests\\/{bob}$')
    c.wait_for("document.activeElement.dataset.guestStatus === 'disabled'", timeout=6)      # the list the guest is in now

    c.eval("setTab('senate')")
    self.wait_el('#storage .storage-head', timeout=12)
    self.asks('#senate-status .consul-dismiss', 'Dismiss Ada as Consul? They keep Senator standing.', 'Dismiss', 'DELETE .*\\/consuls\\/')
    self.click('.chamber-seg [data-chamber-view="list"]')
    self.asks(f'.senator-row[data-senator-id="{self.bea}"] .senator-remove', 'Remove Senator standing from Bea? They keep their '
              'conversations but lose read access to the others.', 'Remove', 'DELETE .*\\/senators\\/')
    self.asks('.invite-cancel', 'Cancel the invite for Dov? The code will stop working.', call='DELETE .*admin\\/invites\\/', **invite)
    # Lyra doesn't show its Servers page for now, so the test does.
    c.eval("document.styleSheets[0].insertRule('#senate-servers { display: block !important; }'); loadServers().then(renderServers); void 0")
    self.click(self.wait_el('.server-row'))
    self.asks('#servers-detail .danger', 'Delete Relay? It leaves the map and the list.', 'Delete', 'DELETE .*\\/servers\\/')
    for action, words, yes in (
        ('prune_events', 'Delete server events older than 7 days? Live clients that are far behind will do a full reload.', 'Prune events'),
        ('prune_backups', 'Delete all but the 5 newest backups?', 'Prune backups'),
        ('all', 'Run every cleanup step? It removes orphaned uploads, prunes events older than 7 days, keeps the 5 newest '
                'backups and compacts the WAL.', 'Run full cleanup')):
      self.asks(f'[data-cleanup="{action}"]', words, yes, 'POST .*\\/cleanup$')
      self.wait_el(f'#cleanup-card:not([aria-busy])[data-action="{action}"]')
    self.click('[data-cleanup="vacuum_wal"]')                  # this one loses nothing, so it does not ask
    self.wait_el('#cleanup-card:not([aria-busy])[data-action="vacuum_wal"]')
    self.clean()

  def test_03_an_unsent_comment_on_the_phone(self):
    message = self.home.agents['ada'].call('POST', '/api/v1/messages', {'to': 'owner', 'body': 'A sentence worth a remark.'})['message']
    c = self.open(390, 844, tab='chats')
    c.eval(f'openConv({message["conversation_id"]})')
    self.wait_el(f'.msg[data-msg-id="{message["id"]}"]')
    c.eval(f"""ensureComments().then(() => commentsUI.openCreate({{ messageId: {message['id']}, quoteText: 'A sentence', anchorKind: 'body' }})); void 0""")
    c.wait_dialog_ready('#comment-sheet', '#comment-sheet-cancel')
    c.eval("document.getElementById('comment-sheet-body').focus(); void 0")
    c.send('Input.insertText', {'text': 'Half a thought'})
    for keep in (lambda: self.answer(NO), lambda: (time.sleep(.45), self.press((195, 40))), self.escape):
      self.click('#comment-sheet-cancel')
      self.assertEqual(self.shown(), {'words': 'Discard this unsent comment?', 'buttons': ['Keep writing', 'Discard'], 'red': True,
                                      'keyboard': 'Keep writing'})
      keep()
      self.assertFalse(self.is_open())
      self.assertEqual(c.eval("document.querySelector('#comment-sheet[open] #comment-sheet-body').value"), 'Half a thought')
    self.click('#comment-sheet-cancel')
    self.shown()
    self.answer()
    c.wait_for("!document.querySelector('#comment-sheet[open]')", timeout=4)
    self.clean()

  def test_04_presses_that_are_not_an_answer(self):
    c = self.open()
    c.wait_for(READY, timeout=12)
    revoke = self.details(self.ada) + '.control-danger button'

    # A double-click asks once. Its second half is no answer, not even right on the answer button.
    at = self.center(revoke)
    for n in (1, 2):
      self.mouse('Pressed', at, n)
      self.mouse('Released', at, n)
    self.shown()
    self.escape()
    self.assertTrue(c.eval(f"""(() => {{ document.querySelector({J(revoke)}).click();
      document.querySelector({J(YES)}).dispatchEvent(new MouseEvent('click', {{ bubbles: true, detail: 2 }}));
      return !!document.querySelector({J(DIALOG)}); }})()"""))
    self.escape()

    # A press beside the dialog means no, on a zoomed board too. One that starts or ends on it means nothing.
    for zoomed in (False, True):
      if zoomed:
        self.key('Alt', 18, modifiers=1, kinds=('keyDown',))
        c.send('Input.dispatchMouseEvent', {'type': 'mouseWheel', 'x': 300, 'y': 300, 'deltaX': 0, 'deltaY': -240, 'modifiers': 1})
        self.key('Alt', 18, kinds=('keyUp',))
        c.wait_for('viewportScale() > 1.2', timeout=5)
      for start, end, closes in ((9, -40, False), (-40, 9, False), (4, 4, False), (-4, -4, True)):
        with self.subTest(zoomed=zoomed, start=start, end=end):
          c.eval(f'document.querySelector({J(revoke)}).click(); void 0')
          self.shown()
          time.sleep(.45)
          left, top = c.eval(f'(({{ left, top }}) => [left, top])(document.querySelector({J(DIALOG)}).getBoundingClientRect())')
          self.press((left + start, top + 30), (left + end, top + 30))
          self.assertEqual(self.is_open(), not closes)
          if not closes:
            self.escape()
    self.assertEqual(self.sent('\\/revoke$'), [])
    self.clean()

  def test_05_the_keyboard(self):
    c = self.open()
    c.wait_for(READY, timeout=12)
    revoke, compact = self.details(self.ada) + '.control-danger button', self.details(self.ada) + '[data-act="compact"]'
    self.key('k', 75, modifiers=2)                             # this shortcut works, and from here on without loading anything
    c.wait_for("$('qs-dialog').open", timeout=6)
    self.escape()
    c.wait_for("!$('qs-dialog').open", timeout=4)
    # Enter on a red question means no. Arrows and Tab go round its two buttons, and no shortcut of the page works.
    self.click(revoke)
    self.assertEqual(self.shown()['keyboard'], 'Cancel')
    self.enter()
    self.assertFalse(self.is_open())
    self.click(revoke)
    self.shown()
    for key, vk, modifiers, at in (('ArrowRight', 39, 0, 'Revoke'), ('ArrowRight', 39, 0, 'Cancel'), ('ArrowUp', 38, 0, 'Revoke'),
                                   ('ArrowLeft', 37, 0, 'Cancel'), ('Tab', 9, 0, 'Revoke'), ('Tab', 9, 0, 'Cancel'),
                                   ('Tab', 9, 8, 'Revoke'), ('k', 75, 2, 'Revoke')):
      self.key(key, vk, modifiers=modifiers)
      self.assertEqual(c.eval('document.activeElement.textContent'), at, key)
    self.assertFalse(c.eval("$('qs-dialog').open"))
    self.escape()
    self.assertEqual(self.sent('\\/revoke$'), [])
    # The Enter that opened a question is still held down: only a new press answers.
    c.eval(f'document.querySelector({J(compact)}).focus(); void 0')
    self.enter(kinds=('keyDown',))
    self.assertEqual(self.shown()['keyboard'], 'Compact')
    for _ in range(3):
      self.enter(kinds=('keyDown',), repeat=True)
    self.enter(kinds=('keyUp',))
    self.assertTrue(self.is_open())
    self.enter()
    c.wait_for("__sent.filter((s) => s.endsWith('/compact')).length === 1", timeout=4)
    # And the red answer.
    self.click(revoke)
    self.shown()
    self.key('Tab', 9)
    self.key(' ', 32, ' ')
    c.wait_for("__sent.filter((s) => s.endsWith('/revoke')).length === 1", timeout=4)
    self.clean()

  def test_06_one_at_a_time_and_no_answer_means_no(self):
    c = self.open()
    c.wait_for(READY, timeout=12)

    def ask(*who):
      c.eval(f"window.__got = []; {J(who)}.forEach((name, i) => confirmDialog('disable-guest', name).then((v) => {{ __got[i] = v; }})); void 0")

    ask('bob', 'bob', 'eve', 'bob', 'eve')
    self.assertEqual(c.eval('__got'), [None, False, None, False, False], 'the same question is asked once')
    self.assertIn('Disable bob?', self.shown()['words'])
    self.answer()
    self.assertIn('Disable eve?', self.shown()['words'])
    self.escape()
    self.assertEqual(c.eval('__got'), [True, False, False, False, False])
    self.assertFalse(self.is_open())
    ask('bob')
    self.shown()
    c.eval(f'document.querySelector({J(DIALOG)}).requestClose()')                          # what a phone's Back button does
    c.wait_for('__got.length === 1', timeout=4)
    self.assertEqual(c.eval('__got'), [False])
    # Signing out means no, also for the one that waits.
    ask('bob', 'eve')
    self.shown()
    c.eval('void signOut()')
    c.wait_for("!$('login').hidden && __got.length === 2", timeout=8)
    self.assertEqual(c.eval('__got'), [False, False])
    self.assertEqual(c.eval("document.querySelectorAll('.alert-dialog').length"), 0)

  def test_07_without_its_file_a_question_means_no_and_an_error_is_a_toast(self):
    c = self.open()
    c.send('Network.enable')
    c.send('Network.setBlockedURLs', {'urls': ['*/alert-dialog.js*']})
    c.navigate(self.home.base + '/')
    c.wait_for('!!S.board', timeout=20)
    self.click(self.details(self.ada) + '.control-danger button')
    c.wait_for("$('toasts').textContent.includes(\"Couldn't load this panel. Try again.\")", timeout=8)
    c.eval('window.__refuse = /hold$/; void 0')
    self.click(self.details(self.ada) + '[data-act="hold"]')
    c.wait_for("$('toasts').textContent.includes('The server said no.')", timeout=8)
    self.assertFalse(self.is_open())
    self.assertEqual(self.sent('\\/revoke$'), [])

  def test_08_error_notices_while_the_page_goes_on(self):
    conv, retry = self.unconfirmed('Did this arrive?')
    self.owner.call('PUT', '/api/v1/admin/hosts/box', {'display_name': 'Workbench'})
    self.owner.call('POST', f'/api/v1/admin/principals/{self.bea}/revoke', {})
    project, task = self.project()
    c = self.open(tab='chats')
    c.eval('window.__refuse = /(hold|revoke|admin\\/invites|pin|retry|hosts\\/box|tasks\\/\\d+)$/; void 0')

    def choose_last(select):
      self.click(select)
      self.key('End', 35)
      self.enter()

    ada = self.details(self.ada)
    c.eval(f'window.__old = document.querySelector({J(ada + ".control-danger button")}); void 0')
    self.fails(ada + '[data-act="hold"]', "Couldn't change delivery for Ada")
    self.fails(ada + '.control-danger button', "Couldn't revoke Ada", question=True)
    self.assertFalse(c.eval('__old.isConnected'), 'these details were drawn again')
    # A press on Pin draws the list again at once, so its focus is gone before anything fails.
    self.fails(f'.conv-row[data-conv-id="{conv}"] .conv-pin', "Couldn't change the pin", back=False)
    c.eval(f'openConv({conv})')
    self.fails(retry, "Couldn't retry delivery", question=True)
    self.click('[data-focus="host:box"]')
    self.fails('#host-details-box .rail-actions .quiet', "Couldn't save the machine name")
    self.click('[data-focus="revoked-disclosure"]')
    self.fails(self.details(self.bea) + '.control-actions button', "Couldn't re-admit Bea")
    c.eval(f"S.view.activeProjectId = {project['id']}; S.view.projectView = 'detail'; setTab('projects')")
    self.fails(f'[data-task-id="{task["id"]}"] .select-trigger', 'Couldn\'t update "Water it"', press=choose_last)
    self.clean()

  def test_09_above_a_full_size_widget_and_the_group_drawer(self):
    conv = self.project()[0]['conversation_id']
    widget = self.home.agents['ada'].call('POST', f'/api/v1/conversations/{conv}/widgets', {
      'html': '<!doctype html><p>A widget</p>', 'mode': 'live', 'title': 'Plan', 'summary': 'A plan', 'height_hint': 200, 'public': {}})
    c = self.open(tab='chats')
    c.eval(f'openConv({conv}); window.__refuse = /hold$/; void 0')
    # The drawer is a dialog itself. The notice opens above it and leaves it open.
    self.click(self.wait_el('#conv-header [aria-controls="members-drawer"]'))
    c.wait_dialog_ready('#members-drawer', f'[data-member-id="{self.ada}"] [data-control="tray"]')
    c.eval("Promise.all($('members-drawer').getAnimations().map((a) => a.finished)).then(() => 0)")
    self.click(f'[data-member-id="{self.ada}"] [data-control="tray"]')
    self.fails(f'[data-member-id="{self.ada}"] .drawer-actions [aria-label="Hold"]', "Couldn't change delivery for Ada")
    self.assertTrue(c.eval("$('members-drawer').open"))
    self.escape()
    c.wait_for("!$('members-drawer').open", timeout=4)
    # The widget stays full size, whatever happens to the question.
    card = f'.lw-card[data-widget-mid="{widget["message"]["id"]}"]'
    self.click(self.wait_el(card + ' [aria-label="Open full view"]'))
    for leave, answer in ((self.escape, False), (lambda: self.answer(NO), False), (self.answer, True)):
      self.wait_el(card + '.is-expanded')
      c.eval("window.__got = null; confirmDialog('retry').then((v) => { window.__got = v; }); void 0")
      self.shown()
      self.redraw()
      self.shown()
      leave()
      self.assertFalse(self.is_open())
      self.assertEqual(c.eval('__got'), answer)
    self.assertTrue(c.eval(f'!!document.querySelector({J(card + ".is-expanded")})'))
    self.clean()

  def test_10_light_and_dark_on_a_desktop_and_a_phone(self):
    names = ', '.join(f'photo-from-the-garden-{i:02d}.jpeg' for i in range(40)) + ', ' + 'x' * 120 + '.png'
    for width, height in ((1440, 900), (390, 844)):
      for theme in ('light', 'dark'):
        c = self.open(width, height, theme)
        for kind, ask in (('red', "confirmDialog('revoke', 'Ada')"), ('plain', "confirmDialog('compact', 'Ada')"),
                          ('error', "alertDialog('hold', new Error('No.'), 'Ada')"), ('long', f"confirmDialog('missing-files', {J(names)})")):
          with self.subTest(width=width, theme=theme, kind=kind):
            c.eval(f'void {ask}')
            self.shown()
            look = c.eval(LOOKS)
            left, right, top, bottom = look['margins']
            self.assertEqual((left, top), (right, bottom), 'in the middle')
            self.assertGreaterEqual(min(left, top), 12)
            self.assertEqual(look['width'], min(420, width - 24))
            self.assertEqual(max(look['card']) < 90, theme == 'dark')
            self.assertGreaterEqual(min(look['words'] + [b['contrast'] for b in look['buttons']]), 4.5)
            self.assertFalse(look['sideways'])
            self.assertEqual(look['scrolls'], kind == 'long' and self.phone)
            for button in look['buttons']:                     # in reach without scrolling
              self.assertEqual((button['face'], button['wide'], button['tall']), (34, True, True) if self.phone else (36, True, False))
            red, green, blue = look['buttons'][-1]['ink']
            self.assertEqual(red > green + 60 and red > blue + 60, kind == 'red')
            if kind == 'red':
              node = c.send('Runtime.evaluate', {'expression': f'document.querySelector({J(DIALOG)})'})['result']['objectId']
              heard = c.send('Accessibility.getPartialAXTree', {'objectId': node, 'fetchRelatives': False})['nodes'][0]
              self.assertEqual([heard[k]['value'] for k in ('role', 'name', 'description')],
                               ['alertdialog', 'Revoke Ada?', 'Its waiting messages will fail.'])
            self.escape()

  def test_11_questions_asked_while_the_dialog_is_still_loading(self):
    """Every one is asked, in the order of the presses and only once, and an answer counts for its own target."""
    conv, first = self.unconfirmed('Did this arrive?')
    second = self.unconfirmed('And this?')[1]
    styled = "[...document.styleSheets].some((s) => s.href?.includes('float-shell.css'))"
    # The later file is held longer. With only its style missing, the dialog can open already, but not ahead of the first question.
    for late, soon, there, answers in (('float-shell.css', 'alert-dialog.js', '!!window.LyraAlertDialog', (NO, NO, NO)),
                                       ('alert-dialog.js', 'float-shell.css', styled, (NO, YES, YES))):
      with self.subTest(late=late):
        c = self.open(hold=(late, soon))
        c.eval(f'openConv({conv})')
        self.click(self.wait_el(first))
        self.let(soon)
        c.wait_for(there, timeout=8)
        self.click(second)
        revoke = self.details(self.bea) + '.control-danger button'
        self.click(revoke)
        self.click(revoke)
        self.assertFalse(self.is_open())
        self.let(late)
        for words, answer in zip(('Retry delivery?', 'Retry delivery?', 'Revoke Bea?'), answers):
          self.assertIn(words, self.shown()['words'])
          self.answer(answer)
        self.assertFalse(self.is_open())
    retried = re.search(r'msg-id="(\d+)"', second).group(1)
    self.assertEqual([s.split('/', 4)[-1] for s in self.sent('retry$|revoke$')], [f'messages/{retried}/retry', f'principals/{self.bea}/revoke'])
    self.clean()

  def test_12_invites_are_told_apart_also_without_a_name(self):
    for label in ('Workshop', '', 'Reading group', ''):
      self.owner.call('POST', '/api/v1/admin/guests/invites', {'label': label})
    c = self.open(tab='guests', hold=('alert-dialog.js',))
    self.click(self.wait_el('.guest-open-disclosure'))
    row = self.wait_el('.guest-invite-table [data-invite-id]')
    ids = {}
    for number, label in c.eval(f'[...document.querySelectorAll({J(row)})].map((r) => [r.dataset.inviteId, r.cells[0].textContent])'):
      ids.setdefault(label, []).append(number)
    (one,), (other,), (unnamed, last) = ids['Workshop'], ids['Reading group'], ids['Invitation']
    for number in (one, unnamed, other, last):
      self.click(f'[data-invite-id="{number}"] .danger')
    self.let('alert-dialog.js')
    for words, answer in (('Cancel the invite for Workshop?', YES), ('Cancel this invite?', NO),
                          ('Cancel the invite for Reading group?', NO), ('Cancel this invite?', YES)):
      self.assertEqual(self.shown()['words'], words + ' The code will stop working.')
      self.answer(answer, double='Workshop' in words)          # its second half lands on the next question and is no answer
    self.assertFalse(self.is_open())
    c.wait_for(f'document.querySelectorAll({J(row)}).length === 2', timeout=6)
    self.assertEqual([s.rsplit('/', 1)[1] for s in self.sent('^DELETE')], [one, last])
    self.clean()

  def test_13_a_question_that_is_still_loading_can_be_left(self):
    c = self.open(hold=('alert-dialog.js',))
    revoke, compact = self.details(self.ada) + '.control-danger button', self.details(self.ada) + '[data-act="compact"]'
    tab = c.eval('currentTab()')
    # Escape, a look at another page and the quick switcher. Its file runs after the dialog's, so it opens last.
    for leave in (self.escape, lambda: c.eval(f"setTab('projects'); setTab({J(tab)})"), lambda: self.key('k', 75, modifiers=2)):
      self.click(revoke)
      leave()
    self.let('alert-dialog.js')
    c.wait_for("$('qs-dialog').open", timeout=8)
    self.assertFalse(self.is_open())
    self.clean()
    # When the file fails, both questions mean no. The next press asks for it again. Signing out drops that one.
    c = self.open(hold=('alert-dialog.js',))
    self.click(self.details(self.ada) + '.control-danger button')
    self.click(compact)
    self.let('alert-dialog.js', 'failRequest', errorReason='Failed')
    c.wait_for("$('toasts').textContent.includes(\"Couldn't load this panel. Try again.\")", timeout=8)
    self.assertFalse(self.is_open())
    self.click(revoke)
    c.eval('void signOut()')
    c.wait_for("!$('login').hidden", timeout=8)
    self.let('alert-dialog.js')
    c.eval("LyraLazy.load('alert-dialog').then(() => 0)")
    self.assertEqual(c.eval("document.querySelectorAll('.alert-dialog').length"), 0)
    self.assertEqual(self.sent('\\/(revoke|compact)$'), [])

  def test_14_a_panel_that_opens_above_a_question_has_the_keyboard(self):
    c = self.open(hold=('avatar-editor.js',))
    c.eval("LyraLazy.load('alert-dialog').then(() => 0)")
    details = self.details(self.ada)
    edit = details + '[data-tip="Edit name & avatar"]'
    revoke = details + '.control-danger button'
    self.click(edit)                                           # the profile editor, still loading
    self.click(revoke)
    self.shown()
    self.let('avatar-editor.js')
    c.wait_for("$('avatar-dialog').open && document.activeElement?.id === 'av-name'", timeout=8)
    c.send('Input.insertText', {'text': 'X'})
    self.assertEqual(c.eval("[$('av-name').value, document.activeElement.id]"), ['X', 'av-name'])
    self.escape()
    c.wait_for("!$('avatar-dialog').open", timeout=4)
    self.assertEqual(self.shown()['keyboard'], 'Cancel')
    self.escape()
    self.assertFalse(self.is_open())
    self.assert_focus(revoke)
    self.clean()


if __name__ == '__main__':
  unittest.main()
