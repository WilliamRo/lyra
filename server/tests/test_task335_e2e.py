"""Chrome E2E tests for Task #335: a joined org's chat matches the local one.

Covers the local composer (one row that grows on Enter, Ctrl+Enter sends and resets, the route hint and Send in one
row), the remote @mention list (arrows, Tab, Escape, and an IME composition that holds it back), the hover actions
(the quick thumbs up, a round trip to the remote org and back through its event stream), the message menu (React,
Reply, Copy ID, by click, right-click and keyboard), a read-only chat, an older remote org that refuses reactions
(the optimistic pill rolls back with a notice), and a 390 px phone in the dark theme where a tap reveals the actions.

The CR #2617 rework adds: a late reaction answer from one org never paints another org's message with the same id;
the menu closes when the thread does (Alt+Down to a Home chat) and survives a repaint of its row (still expanded,
Escape still returns the keyboard); signing out with a reaction pending leaves no phantom pill after signing back in;
a late answer never undoes a newer count from the event stream; a reaction on the oldest of 55 loaded messages is
painted; a resize made on another tab re-measures the message box on return; and Send by button closes the mentions.

The CR #2625 rework adds: the last reaction going from the newest message at the bottom of the thread (the repaint
clamps the scroll) keeps its open menu, on desktop and phone, light and dark; a reaction event that arrives while an
older page is out is painted once the page lands; revoking one org leaves another org's open menu alone; and items of
a menu closed by leaving for Projects act on nothing when clicked from a held reference.
"""

import io
import json
import os
from pathlib import Path
import shutil
import ssl
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

TESTS = Path(__file__).resolve().parent
SERVER = TESTS.parent
for _p in (str(SERVER), str(TESTS), str(TESTS / 'js')):
  if _p not in sys.path:
    sys.path.insert(0, _p)

from cdp import Chrome, find_chrome  # noqa: E402
from lyra_server import web  # noqa: E402
import test_board_e2e as board_e2e  # noqa: E402  (module imports: their TestCases do not run twice)
import test_task310_b2_e2e as _t310  # noqa: E402
import test_task324_e2e as _t324  # noqa: E402

THUMBS = '\N{THUMBS UP SIGN}'
TA = '#ext-thread-view .ext-composer textarea'


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task335E2E(unittest.TestCase):
  board_click = board_e2e.WiredBoardTests.board_click
  board_point = staticmethod(board_e2e.WiredBoardTests.board_point)
  _click_and_wait_reload = _t310.Task310Batch2TwoServerHttpsE2E._click_and_wait_reload
  _start_tls_server = _t324.Task324FederationPolishE2E._start_tls_server
  _stop_server = _t324.Task324FederationPolishE2E._stop_server
  _setup_partner_org = _t324.Task324FederationPolishE2E._setup_partner_org
  _login_chrome_owner = _t324.Task324FederationPolishE2E._login_chrome_owner

  @classmethod
  def setUpClass(cls):
    if not find_chrome():
      raise RuntimeError('Chrome not found')
    cls.openssl = _t310._find_openssl()
    if not cls.openssl:
      raise unittest.SkipTest('openssl binary not available for TLS test certificates')

  # --- setup -----------------------------------------------------------------------------------------------------

  def orgs(self, name, second=False):
    tmp = Path(tempfile.mkdtemp(prefix='lyra-335-' + name + '-', dir=os.environ.get('LYRA_TEST_TMP') or None))
    self.addCleanup(lambda: shutil.rmtree(tmp, ignore_errors=True))
    cert, key = _t310._make_san_cert(self.openssl, tmp)
    ctx = ssl.create_default_context(cafile=str(cert))
    home_dir = tmp / 'home'
    home_dir.mkdir()
    home = self._start_tls_server(home_dir, cert, key, extra_env={'LYRA_ORG_NAME': 'Home Base'})
    self.addCleanup(lambda: self._stop_server(home))
    h_owner = _t310._HttpsClient(home['base'], ctx)
    h_owner.call('POST', '/api/v1/auth/login', {'username': 'owner', 'password': _t324.PASSWORD, 'remember': True})
    out = {'home': home, 'h_owner': h_owner}
    for slot, memo, user in (('partner', 'Partner Org', 'guest_' + name),) + ((('second', 'Second Org', 'guest2_' + name),) if second else ()):
      partner = self._setup_partner_org(tmp, cert, key, ctx, home, memo, user)
      _, saved = h_owner.call('POST', '/api/v1/federation/saved-orgs', {
        'memo_name': memo, 'server_url': partner['ext']['base'], 'username': user,
        'cred_kind': 'shell_token', 'token': partner['shell']['token'], 'cred_expires_at': partner['shell']['expires_at'],
      })
      out[slot] = partner
      out[slot + '_org'] = saved['org']['id']
    return out

  def hold(self, srv, match):
    """Holds the browser's matching requests to a remote org (they come from the Home origin; the remote agent's test
    client sends the remote org's own). mode 'after': handled, the answer held back; 'drop': never handled, answered
    503 on release; None: passes through. Install before the browser connects: a kept-alive connection keeps its
    handler."""
    gate = {'mode': None, 'release': threading.Event(), 'seen': threading.Event()}
    base = srv['httpd'].RequestHandlerClass

    class _Held(base):
      def _dispatch(self, method):
        mode = gate['mode']
        if not mode or not match(method, self.path) or self.headers.get('Origin') == srv['base']:
          return super()._dispatch(method)
        if mode == 'after':
          real, self.wfile = self.wfile, io.BytesIO()
          try:
            super()._dispatch(method)
          finally:
            buf, self.wfile = self.wfile, real
          gate['seen'].set()
          gate['release'].wait(timeout=20)
          real.write(buf.getvalue())
          real.flush()
          return None
        gate['seen'].set()
        gate['release'].wait(timeout=20)
        return self._send_hook_json(503, {'error': 'held_reaction_dropped'})

    srv['httpd'].RequestHandlerClass = _Held
    self.addCleanup(gate['release'].set)
    return gate

  def hold_reactions(self, srv):
    return self.hold(srv, lambda method, path: method in ('PUT', 'DELETE') and '/reactions/' in path)

  def fill(self, partner, cid, n=20):
    for i in range(n):
      partner['e_owner'].call('POST', f'/api/v1/conversations/{cid}/messages', {'body': f'Earlier partner note {i + 1}.'})

  def menu_survives_clamp(self, c, partner, cid, phone=False):
    """The newest message's last reaction goes while its menu is open at the bottom of a scrollable thread. The
    repaint shrinks the bubble and the browser clamps the scroll; the menu stays, still expanded, and Escape returns
    the keyboard to the row (never the page)."""
    _, p = partner['e_owner'].call('POST', f'/api/v1/conversations/{cid}/messages', {'body': 'The last reaction on this one goes.'})
    mid = p['message']['id']
    row = json.dumps(self.row(mid))
    c.wait_for(f"!!document.querySelector({row})", timeout=8)
    partner['e_agent'].call('PUT', f'/api/v1/messages/{mid}/reactions/%F0%9F%91%8D', {})
    c.wait_for(f"document.querySelector({json.dumps(self.row(mid) + ' .rx-pill .rx-count')})?.textContent === '1'", timeout=8)
    sc = "document.querySelector('#ext-thread-view .ext-thread-scroll')"
    if phone:
      if not c.eval(f"document.querySelector({row}).classList.contains('is-tools')"):
        self.board_click(c, self.row(mid) + ' .msg-body')
        c.wait_for(f"document.querySelector({row}).classList.contains('is-tools')", timeout=3)
    else:
      self.hover(c, mid)
    self.board_click(c, self.row(mid) + ' .msg-tools .msg-more')
    c.wait_for("!!document.querySelector('.ext-msg-menu [role=\"menuitem\"]')", timeout=3)
    at = c.eval(f"(() => {{ const s = {sc}; window.__clampTop = s.scrollTop;"
                " return { scrolls: s.scrollHeight > s.clientHeight + 40, bottom: s.scrollHeight - s.scrollTop - s.clientHeight < 2 }; })()")
    self.assertEqual(at, {'scrolls': True, 'bottom': True}, at)
    partner['e_agent'].call('DELETE', f'/api/v1/messages/{mid}/reactions/%F0%9F%91%8D', {})
    c.wait_for(f"!document.querySelector({json.dumps(self.row(mid) + ' .rx-pill')})", timeout=8)
    st = c.eval(f"""(async () => {{
      await new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(() => setTimeout(r, 60))));
      const more = document.querySelector({json.dumps(self.row(mid) + ' .msg-more')});
      return {{ menu: !!document.querySelector('.ext-msg-menu'), expanded: more && more.getAttribute('aria-expanded'),
        clamped: {sc}.scrollTop < window.__clampTop }};
    }})()""")
    self.assertEqual(st, {'menu': True, 'expanded': 'true', 'clamped': True}, st)
    self.key(c, 'Escape', 27)
    c.wait_for("!document.querySelector('.ext-msg-menu')", timeout=3)
    self.assertTrue(c.eval(f"document.activeElement !== document.body && document.querySelector({row}).contains(document.activeElement)"))

  def message_reads(self, srv, cid):
    with srv['lock']:
      return sum(1 for m, p in srv['records'] if m == 'GET' and p == f'/api/v1/conversations/{cid}/messages')

  def same_mid(self, a, b):
    """Posts until the newest messages of two remote orgs have the same id."""
    def post(p, body):
      _, r = p['e_owner'].call('POST', f"/api/v1/conversations/{p['e_proj']['conversation_id']}/messages", {'body': body})
      return r['message']['id']
    ma, mb = post(a, 'A note on the first org.'), post(b, 'A note on the second org.')
    for _ in range(40):
      if ma == mb:
        return ma
      if ma < mb:
        ma = post(a, 'A note on the first org.')
      else:
        mb = post(b, 'A note on the second org.')
    self.fail(f'ids never met: {ma} vs {mb}')

  def hover(self, c, mid):
    x, y = self.board_point(c, self.row(mid) + ' .msg-body')
    c.send('Input.dispatchMouseEvent', {'type': 'mouseMoved', 'x': x, 'y': y})
    c.wait_for(f"getComputedStyle(document.querySelector({json.dumps(self.row(mid) + ' .msg-tools')})).display !== 'none'", timeout=3)

  def open_thread(self, c, org_id, cid, tab='group'):
    self.board_click(c, f'.conv-seg .seg-btn[data-conv-tab="{tab}"]')
    sel = f'#ext-orgs-sidebar .conv-row[data-ext-org="{org_id}"][data-ext-conv="{cid}"] .conv-main'
    c.wait_for(f"!!document.querySelector({json.dumps(sel)})", timeout=12)
    self.board_click(c, sel)
    c.wait_for(f"document.querySelector('#ext-thread-view')?.dataset.threadKey?.endsWith(':{cid}')"
               " && document.querySelectorAll('#ext-thread-view .ext-msg-list .msg').length > 0", timeout=12)

  def key(self, c, key, vk, modifiers=0, text=None):
    down = {'type': 'keyDown', 'key': key, 'code': key, 'windowsVirtualKeyCode': vk, 'modifiers': modifiers}
    if text is not None:
      down['text'] = text
    c.send('Input.dispatchKeyEvent', down)
    c.send('Input.dispatchKeyEvent', {'type': 'keyUp', 'key': key, 'code': key, 'windowsVirtualKeyCode': vk, 'modifiers': modifiers})

  def row(self, mid):
    return f'#ext-thread-view .msg[data-ext-msg-id="{mid}"]'

  def remote_reactions(self, partner, mid):
    return partner['ext']['app'].db.all('SELECT reactor_id, emoji FROM reactions WHERE message_id=? ORDER BY reactor_id', (mid,))

  def clean_console(self, c, extra=()):
    problems = [p for p in c.console_problems()
                if not ('status of 401 (Unauthorized)' in p and '/api/v1/bootstrap?compact=1]' in p)
                and not any(s in p for s in extra)]
    self.assertEqual(problems, [], problems)

  # --- desktop ---------------------------------------------------------------------------------------------------

  def test_composer_mentions_reactions_menu_read_only_and_rollback(self):
    o = self.orgs('desk')
    home, partner, org_id = o['home'], o['partner'], o['partner_org']
    gate = self.hold_reactions(partner['ext'])     # before the browser connects: a kept-alive connection keeps its handler
    e_owner, e_agent, cid = partner['e_owner'], partner['e_agent'], partner['e_proj']['conversation_id']
    self.fill(partner, cid)
    _, posted = e_owner.call('POST', f'/api/v1/conversations/{cid}/messages', {'body': 'React to this partner note.'})
    mid = posted['message']['id']
    c = Chrome(ignore_cert_errors=True).open_page(1440, 900, mobile=False)
    self.addCleanup(c.close)
    c.grant(home['base'], ['clipboardReadWrite', 'clipboardSanitizedWrite'])
    self._login_chrome_owner(c, home['base'])
    self.open_thread(c, org_id, cid)

    # i. The local composer: one row, the hint and Send in one row, the local shortcuts.
    shape = c.eval(f"""(() => {{
      const f = document.querySelector('#ext-thread-view form.composer.ext-composer'), ta = document.querySelector({json.dumps(TA)});
      const send = f.querySelector('.composer-row .composer-right button.primary.solid');
      return {{ rows: ta.getAttribute('rows'), resize: getComputedStyle(ta).resize, label: ta.getAttribute('aria-label'),
        keys: ta.getAttribute('aria-keyshortcuts'), hint: !!f.querySelector('.composer-row .composer-left .route-hint.ext-route-hint'),
        tip: send.dataset.tip, h: ta.getBoundingClientRect().height,
        sameRow: Math.abs(send.getBoundingClientRect().top - f.querySelector('.route-hint').getBoundingClientRect().top) < 24 }};
    }})()""")
    self.assertEqual({k: shape[k] for k in ('rows', 'resize', 'label', 'keys', 'hint', 'tip', 'sameRow')},
                     {'rows': '1', 'resize': 'none', 'label': 'Message', 'keys': 'Control+Enter Meta+Enter',
                      'hint': True, 'tip': 'Send (Ctrl+Enter)', 'sameRow': True}, shape)
    self.assertLess(shape['h'], 48, shape)
    one_row = shape['h']
    # ii. Enter is a new line and the box grows; Ctrl+Enter sends; the box is one row again.
    self.board_click(c, TA)
    c.send('Input.insertText', {'text': 'First line'})
    self.key(c, 'Enter', 13, text='\r')
    c.send('Input.insertText', {'text': 'second line'})
    self.key(c, 'Enter', 13, text='\r')
    c.send('Input.insertText', {'text': 'third line'})
    c.wait_for(f"document.querySelector({json.dumps(TA)}).getBoundingClientRect().height > {one_row + 20}", timeout=3)
    self.assertEqual(c.eval(f"document.querySelector({json.dumps(TA)}).value"), 'First line\nsecond line\nthird line')
    self.key(c, 'Enter', 13, modifiers=2)
    c.wait_for(f"document.querySelector({json.dumps(TA)}).value === ''"
               f" && document.querySelector({json.dumps(TA)}).getBoundingClientRect().height <= {one_row + 1}", timeout=8)
    sent = partner['ext']['app'].db.one("SELECT body FROM messages WHERE conversation_id=? ORDER BY id DESC LIMIT 1", (cid,))[0]
    self.assertEqual(sent, 'First line\nsecond line\nthird line')

    # iii. Remote @mentions: arrows, Tab picks, Escape closes; an IME composition holds the list back.
    c.send('Input.insertText', {'text': '@rel'})
    c.wait_for("!document.getElementById('ext-mention-list').hidden"
               " && !!document.querySelector('#ext-mention-list .mention-item[data-handle=\"relaybot\"]')", timeout=4)
    self.assertEqual(c.eval("document.querySelector('#ext-mention-list [aria-selected=\"true\"]').dataset.handle"), 'relaybot')
    self.assertEqual(c.eval(f"document.querySelector({json.dumps(TA)}).getAttribute('aria-activedescendant')"), 'ext-mention-list-0')
    self.key(c, 'Tab', 9)
    c.wait_for(f"document.querySelector({json.dumps(TA)}).value === '@relaybot ' && document.getElementById('ext-mention-list').hidden", timeout=3)
    c.send('Input.insertText', {'text': 'and @r'})
    c.wait_for("!document.getElementById('ext-mention-list').hidden", timeout=3)
    self.key(c, 'Escape', 27)
    c.wait_for("document.getElementById('ext-mention-list').hidden", timeout=3)
    self.assertEqual(c.eval("document.activeElement.matches('#ext-thread-view .ext-composer textarea')"), True)
    held = c.eval(f"""(async () => {{
      const ta = document.querySelector({json.dumps(TA)});
      ta.value = '';
      ta.dispatchEvent(new CompositionEvent('compositionstart', {{ bubbles: true }}));
      ta.value = '@rel'; ta.setSelectionRange(4, 4);
      ta.dispatchEvent(new InputEvent('input', {{ bubbles: true, isComposing: true }}));
      await new Promise((r) => requestAnimationFrame(() => r()));
      const during = !document.getElementById('ext-mention-list').hidden;
      ta.dispatchEvent(new CompositionEvent('compositionend', {{ bubbles: true, data: '@rel' }}));
      const after = !document.getElementById('ext-mention-list').hidden;
      ta.value = ''; ta.dispatchEvent(new InputEvent('input', {{ bubbles: true }}));
      return [during, after];
    }})()""")
    self.assertEqual(held, [False, True])
    # Send by button with the list open: the list goes with the message, so the next Enter is a new line.
    c.send('Input.insertText', {'text': '@rel'})
    c.wait_for("!document.getElementById('ext-mention-list').hidden", timeout=3)
    c.eval("document.querySelector('#ext-thread-view .composer-right button[type=\"submit\"]').click(), true")
    c.wait_for(f"document.querySelector({json.dumps(TA)}).value === ''", timeout=8)
    self.assertTrue(c.eval("document.getElementById('ext-mention-list').hidden"))
    self.key(c, 'Enter', 13, text='\r')
    self.assertEqual(c.eval(f"document.querySelector({json.dumps(TA)}).value"), '\n')
    c.eval(f"(() => {{ const ta = document.querySelector({json.dumps(TA)}); ta.value = ''; ta.dispatchEvent(new InputEvent('input', {{ bubbles: true }})); return true; }})()")

    # iv. Hover actions: the quick thumbs up reacts on the remote org, and the remote org's own reaction comes back
    #     over its event stream; the row is painted in place, never rebuilt.
    c.eval(f"document.querySelector({json.dumps(self.row(mid))}).__same = true, true")
    x, y = self.board_point(c, self.row(mid) + ' .msg-body')
    c.send('Input.dispatchMouseEvent', {'type': 'mouseMoved', 'x': x, 'y': y})
    c.wait_for(f"getComputedStyle(document.querySelector({json.dumps(self.row(mid) + ' .msg-tools')})).display !== 'none'", timeout=3)
    self.assertEqual(c.eval(f"[...document.querySelectorAll({json.dumps(self.row(mid) + ' .msg-tools button')})].map((b) => b.dataset.act)"),
                     ['react', 'more'])
    self.board_click(c, self.row(mid) + ' .msg-tools .rx-quick')
    c.wait_for(f"!!document.querySelector({json.dumps(self.row(mid) + ' .rx-pill.is-mine')})", timeout=3)
    deadline = time.time() + 6
    while not self.remote_reactions(partner, mid):
      self.assertLess(time.time(), deadline, 'the reaction never reached the remote org')
      time.sleep(0.05)
    self.assertEqual([tuple(r) for r in self.remote_reactions(partner, mid)], [(partner['guest_pid'], THUMBS)])
    e_agent.call('PUT', f"/api/v1/messages/{mid}/reactions/%F0%9F%91%8D", {})
    c.wait_for(f"document.querySelector({json.dumps(self.row(mid) + ' .rx-pill .rx-count')})?.textContent === '2'", timeout=8)
    self.assertTrue(c.eval(f"document.querySelector({json.dumps(self.row(mid))}).__same === true"))

    # v. The message menu from "...": React (now Remove), Reply, then Copy ID; arrows move; Copy ID keeps it open.
    self.board_click(c, self.row(mid) + ' .msg-tools .msg-more')
    c.wait_for("!!document.querySelector('.ext-msg-menu [role=\"menuitem\"]')", timeout=3)
    menu = c.eval("""(() => ({ acts: [...document.querySelectorAll('.ext-msg-menu [role="menuitem"]')].map((b) => b.dataset.act),
      labels: [...document.querySelectorAll('.ext-msg-menu .ctx-label')].map((s) => s.textContent),
      id: document.querySelector('.ext-msg-menu .ctx-id')?.textContent, focus: document.activeElement.dataset.act,
      expanded: document.querySelector('#ext-thread-view .msg-more[aria-expanded="true"]') !== null }))()""")
    self.assertEqual(menu, {'acts': ['react', 'reply', 'copy-id'], 'labels': [f'Remove your {THUMBS}', 'Reply', 'Copy ID'],
                            'id': f'#{mid}', 'focus': 'react', 'expanded': True})
    self.key(c, 'ArrowDown', 40)
    self.key(c, 'ArrowDown', 40)
    self.assertEqual(c.eval("document.activeElement.dataset.act"), 'copy-id')
    self.key(c, 'Enter', 13, text='\r')
    c.wait_for("document.querySelector('.ext-msg-menu [data-act=\"copy-id\"] .ctx-label')?.textContent === 'Copied'", timeout=3)
    self.assertEqual(c.eval("document.activeElement.dataset.act"), 'copy-id')       # the menu stays open for the keys
    self.key(c, 'Escape', 27)
    c.wait_for("!document.querySelector('.ext-msg-menu')", timeout=3)
    self.assertEqual(c.eval("document.activeElement.classList.contains('msg-more')"), True)
    # A reaction event repaints the row under an open menu: the new "..." stays expanded, the menu stays, and
    # Escape returns the keyboard to it (never the page).
    self.board_click(c, self.row(mid) + ' .msg-tools .msg-more')
    c.wait_for("!!document.querySelector('.ext-msg-menu [role=\"menuitem\"]')", timeout=3)
    c.eval(f"window.__oldMore = document.querySelector({json.dumps(self.row(mid) + ' .msg-more')}), true")
    e_agent.call('DELETE', f"/api/v1/messages/{mid}/reactions/%F0%9F%91%8D", {})
    c.wait_for(f"document.querySelector({json.dumps(self.row(mid) + ' .rx-pill .rx-count')})?.textContent === '1'"
               f" && document.querySelector({json.dumps(self.row(mid) + ' .msg-more')}) !== window.__oldMore", timeout=8)
    self.assertEqual(c.eval(f"""(() => ({{ menu: !!document.querySelector('.ext-msg-menu'),
      expanded: document.querySelector({json.dumps(self.row(mid) + ' .msg-more')}).getAttribute('aria-expanded') }}))()"""),
                     {'menu': True, 'expanded': 'true'})
    self.key(c, 'Escape', 27)
    c.wait_for("!document.querySelector('.ext-msg-menu')", timeout=3)
    self.assertTrue(c.eval(f"document.activeElement === document.querySelector({json.dumps(self.row(mid) + ' .msg-more')})"
                           " && document.activeElement.getAttribute('aria-expanded') === 'false'"))
    # Right-click opens it too; Reply fills the reply bar and puts the keyboard in the box.
    rx, ry = self.board_point(c, self.row(mid) + ' .msg-body')
    for kind in ('mousePressed', 'mouseReleased'):
      c.send('Input.dispatchMouseEvent', {'type': kind, 'x': rx, 'y': ry, 'button': 'right', 'clickCount': 1})
    c.wait_for("!!document.querySelector('.ext-msg-menu [data-act=\"reply\"]')", timeout=3)
    self.board_click(c, '.ext-msg-menu [data-act="reply"]')
    c.wait_for(f"(document.querySelector('#ext-thread-view .reply-to.ext-reply-bar')?.textContent || '').includes('#{mid}')"
               " && document.activeElement.matches('#ext-thread-view .ext-composer textarea')", timeout=4)
    self.board_click(c, '#ext-thread-view .reply-to button[aria-label="Cancel reply"]')
    c.wait_for("document.querySelector('#ext-thread-view .reply-to').hidden"
               " && document.activeElement.matches('#ext-thread-view .ext-composer textarea')", timeout=3)
    # The keyboard: ArrowUp from an empty box reaches the newest row; Enter on a row opens its menu.
    self.key(c, 'ArrowUp', 38)
    c.wait_for("document.activeElement.matches('#ext-thread-view .msg[data-ext-msg-id]')", timeout=3)
    self.key(c, 'Enter', 13)
    c.wait_for("!!document.querySelector('.ext-msg-menu [data-act=\"copy-id\"]')", timeout=3)
    self.key(c, 'Escape', 27)
    c.wait_for("!document.querySelector('.ext-msg-menu') && document.activeElement.matches('#ext-thread-view .msg[data-ext-msg-id]')", timeout=3)

    # vi. A late answer never undoes newer state: the write is stored but its answer held back while the remote
    #     agent reacts too (2 over the event stream); the answer then lands and the count stays 2.
    _, late = e_owner.call('POST', f'/api/v1/conversations/{cid}/messages', {'body': 'Order these reactions.'})
    lmid = late['message']['id']
    c.wait_for(f"!!document.querySelector({json.dumps(self.row(lmid))})", timeout=8)
    gate['mode'] = 'after'
    self.hover(c, lmid)
    self.board_click(c, self.row(lmid) + ' .msg-tools .rx-quick')
    self.assertTrue(gate['seen'].wait(timeout=6), 'the reaction write never reached the remote org')
    e_agent.call('PUT', f"/api/v1/messages/{lmid}/reactions/%F0%9F%91%8D", {})
    count = json.dumps(self.row(lmid) + ' .rx-pill .rx-count')
    c.wait_for(f"document.querySelector({count})?.textContent === '2'", timeout=8)
    c.eval(f"""(() => {{
      window.__dropped = false;
      const row = document.querySelector({json.dumps(self.row(lmid))});
      new MutationObserver(() => {{ if (document.querySelector({count})?.textContent !== '2') window.__dropped = true; }})
        .observe(row, {{ childList: true, subtree: true, characterData: true }});
      return true;
    }})()""")
    reads = self.message_reads(partner['ext'], cid)
    gate['release'].set()
    deadline = time.time() + 6
    while self.message_reads(partner['ext'], cid) <= reads and not c.eval("window.__dropped"):
      self.assertLess(time.time(), deadline, 'the settled write was never re-read')
      time.sleep(0.05)
    time.sleep(0.5)
    self.assertFalse(c.eval("window.__dropped"), 'the late answer undid the newer count')
    self.assertEqual(c.eval(f"document.querySelector({count})?.textContent"), '2')
    gate['mode'] = None

    # vii. The last reaction goes under an open menu at the bottom of the thread (the scroll clamps): light, dark.
    self.menu_survives_clamp(c, partner, cid)
    c.send('Emulation.setEmulatedMedia', {'features': [{'name': 'prefers-color-scheme', 'value': 'dark'}]})
    self.menu_survives_clamp(c, partner, cid)
    c.send('Emulation.setEmulatedMedia', {'features': [{'name': 'prefers-color-scheme', 'value': 'light'}]})

    # viii. A menu closed by leaving for Projects: its items, clicked from a held reference, act on nothing.
    c.eval("(async () => { try { await navigator.clipboard.writeText('sentinel'); } catch (_e) {} return true; })()")
    reacted = [tuple(r) for r in self.remote_reactions(partner, mid)]
    self.hover(c, mid)
    self.board_click(c, self.row(mid) + ' .msg-tools .msg-more')
    c.wait_for("!!document.querySelector('.ext-msg-menu [role=\"menuitem\"]')", timeout=3)
    c.eval("window.__held = [...document.querySelectorAll('.ext-msg-menu [role=\"menuitem\"]')], window.__held.length")
    self.board_click(c, '.tab[data-tab="projects"]')
    c.wait_for("!document.querySelector('.ext-msg-menu')", timeout=3)
    self.assertEqual(c.eval("window.__held.map((b) => b.dataset.act)"), ['react', 'reply', 'copy-id'])
    c.eval("window.__held.forEach((b) => b.click()), true")
    time.sleep(0.8)
    self.assertEqual([tuple(r) for r in self.remote_reactions(partner, mid)], reacted)
    clip = c.eval("(async () => { try { return await navigator.clipboard.readText(); } catch (_e) { return null; } })()")
    self.assertNotEqual(clip, f'#{mid}')
    self.board_click(c, '.tab[data-tab="chats"]')
    c.wait_for(f"document.querySelector({json.dumps(TA)}).offsetParent !== null", timeout=4)
    self.assertTrue(c.eval("document.querySelector('#ext-thread-view .reply-to').hidden"))

    # ix. An older remote org (its shell API has no reactions, so the CORS preflight fails): the pill rolls back
    #     and says why.
    without = web.GUEST_SHELL_API - {web.h_react_add, web.h_react_del}
    with mock.patch.object(web, 'GUEST_SHELL_API', without), \
        mock.patch.object(web, 'GUEST_SHELL_CORS_HANDLERS', without | {web.h_guest_shell_login}):
      _, other = e_owner.call('POST', f'/api/v1/conversations/{cid}/messages', {'body': 'An older server cannot take this.'})
      omid = other['message']['id']
      c.wait_for(f"!!document.querySelector({json.dumps(self.row(omid))})", timeout=8)
      ox, oy = self.board_point(c, self.row(omid) + ' .msg-body')
      c.send('Input.dispatchMouseEvent', {'type': 'mouseMoved', 'x': ox, 'y': oy})
      c.wait_for(f"getComputedStyle(document.querySelector({json.dumps(self.row(omid) + ' .msg-tools')})).display !== 'none'", timeout=3)
      c.eval(f"""(() => {{
        window.__pill = false;
        const row = document.querySelector({json.dumps(self.row(omid))});
        new MutationObserver(() => {{ if (row.querySelector('.rx-pill.is-mine')) window.__pill = true; }})
          .observe(row, {{ childList: true, subtree: true }});
        return true;
      }})()""")
      self.board_click(c, self.row(omid) + ' .msg-tools .rx-quick')
      c.wait_for("[...document.querySelectorAll('#toasts .toast')].some((t) => t.textContent.includes('Reactions are not available on Partner Org yet.'))", timeout=8)
      c.wait_for(f"!document.querySelector({json.dumps(self.row(omid) + ' .rx-pill')})", timeout=3)
      self.assertTrue(c.eval("window.__pill"), 'the optimistic pill never showed')
    self.assertEqual(self.remote_reactions(partner, omid), [])

    # x. A read-only chat (the remote agent's one-way note to the guest): no composer, no quick reaction, and the
    #      menu keeps Copy ID.
    _, dm = e_agent.call('POST', '/api/v1/messages', {'to': partner['guest_pid'], 'body': 'One-way partner note.'})
    dm_mid, dm_cid = dm['message']['id'], dm['message']['conversation_id']
    self.open_thread(c, org_id, dm_cid, tab='dm')
    st = c.eval(f"""(() => {{
      const row = document.querySelector({json.dumps(self.row(dm_mid))});
      return {{ composer: !!document.querySelector('#ext-thread-view .ext-composer'),
        readOnly: !!document.querySelector('#ext-thread-view p.read-only'),
        tools: [...row.querySelectorAll('.msg-tools button')].map((b) => b.dataset.act) }};
    }})()""")
    self.assertEqual(st, {'composer': False, 'readOnly': True, 'tools': ['more']}, st)
    dx, dy = self.board_point(c, self.row(dm_mid) + ' .msg-body')
    c.send('Input.dispatchMouseEvent', {'type': 'mouseMoved', 'x': dx, 'y': dy})
    c.wait_for(f"getComputedStyle(document.querySelector({json.dumps(self.row(dm_mid) + ' .msg-tools')})).display !== 'none'", timeout=3)
    self.board_click(c, self.row(dm_mid) + ' .msg-tools .msg-more')
    c.wait_for("!!document.querySelector('.ext-msg-menu')", timeout=3)
    self.assertEqual(c.eval("[...document.querySelectorAll('.ext-msg-menu [role=\"menuitem\"]')].map((b) => b.dataset.act)"), ['copy-id'])
    self.key(c, 'Escape', 27)
    self.clean_console(c, extra=('/reactions/',))

  def test_two_orgs_late_answer_alt_down_and_sign_out_mid_reaction(self):
    o = self.orgs('two', second=True)
    home, first, second = o['home'], o['partner'], o['second']
    org1, org2 = o['partner_org'], o['second_org']
    cid1, cid2 = first['e_proj']['conversation_id'], second['e_proj']['conversation_id']
    o['h_owner'].call('POST', '/api/v1/projects', {'name': 'Home Plan'})      # a Home chat for Alt+Down
    mid = self.same_mid(first, second)
    gate, gate2 = self.hold_reactions(first['ext']), self.hold_reactions(second['ext'])
    c = Chrome(ignore_cert_errors=True).open_page(1440, 900, mobile=False)
    self.addCleanup(c.close)
    self._login_chrome_owner(c, home['base'])

    # i. A reaction on the first org whose answer lands while the second org's thread (same message id) is open:
    #    the second org's row is never painted with it, and its own actions still act on the second org.
    gate['mode'] = 'after'
    self.open_thread(c, org1, cid1)
    self.hover(c, mid)
    self.board_click(c, self.row(mid) + ' .msg-tools .rx-quick')
    c.wait_for(f"!!document.querySelector({json.dumps(self.row(mid) + ' .rx-pill.is-mine')})", timeout=3)
    self.assertTrue(gate['seen'].wait(timeout=6), 'the reaction write never reached the first org')
    self.open_thread(c, org2, cid2)
    c.eval(f"""(() => {{
      const row = document.querySelector({json.dumps(self.row(mid))});
      row.__same = true;
      window.__leak = false;                      // even a pill that a later repaint removes again
      new MutationObserver(() => {{ if (row.querySelector('.rx-pill')) window.__leak = true; }})
        .observe(row, {{ childList: true, subtree: true }});
      return true;
    }})()""")
    reads = self.message_reads(first['ext'], cid1)
    gate['release'].set()
    deadline = time.time() + 6
    while self.message_reads(first['ext'], cid1) <= reads:
      self.assertLess(time.time(), deadline, 'the first org never re-read its settled write')
      time.sleep(0.05)
    time.sleep(0.4)
    clean = c.eval(f"""(() => {{
      const row = document.querySelector({json.dumps(self.row(mid))});
      return {{ same: row.__same === true, key: document.getElementById('ext-thread-view').dataset.threadKey, leak: window.__leak,
        pills: row.querySelectorAll('.rx-pill').length, pressed: row.querySelector('.rx-quick').getAttribute('aria-pressed') }};
    }})()""")
    self.assertEqual(clean, {'same': True, 'key': f'{org2}:{cid2}', 'leak': False, 'pills': 0, 'pressed': 'false'}, clean)
    self.hover(c, mid)
    self.board_click(c, self.row(mid) + ' .msg-tools .rx-quick')
    deadline = time.time() + 6
    while not self.remote_reactions(second, mid):
      self.assertLess(time.time(), deadline, 'the second org never got its own reaction')
      time.sleep(0.05)
    self.assertEqual([tuple(r) for r in self.remote_reactions(second, mid)], [(second['guest_pid'], THUMBS)])
    self.assertEqual([tuple(r) for r in self.remote_reactions(first, mid)], [(first['guest_pid'], THUMBS)])
    c.wait_for(f"document.querySelector({json.dumps(self.row(mid) + ' .rx-pill.is-mine .rx-count')})?.textContent === '1'", timeout=6)

    # ii. Alt+Down from an open menu moves to a Home chat: the remote thread closes and its menu goes with it.
    self.board_click(c, self.row(mid) + ' .msg-tools .msg-more')
    c.wait_for("!!document.querySelector('.ext-msg-menu [role=\"menuitem\"]')", timeout=3)
    self.key(c, 'ArrowDown', 40, modifiers=1)
    c.wait_for("!document.querySelector('.conv-view').classList.contains('is-ext-thread')", timeout=6)
    self.assertFalse(c.eval("!!document.querySelector('.ext-msg-menu')"), 'the remote menu outlived its thread')

    # iii. Sign out of the second org while a reaction is pending there, then sign back in: no phantom pill, and the
    #      next tap is sent.
    _, fresh = second['e_owner'].call('POST', f'/api/v1/conversations/{cid2}/messages', {'body': 'Sign out while this is pending.'})
    smid = fresh['message']['id']
    gate2['mode'] = 'drop'
    self.open_thread(c, org2, cid2)
    c.wait_for(f"!!document.querySelector({json.dumps(self.row(smid))})", timeout=8)
    self.hover(c, smid)
    self.board_click(c, self.row(smid) + ' .msg-tools .rx-quick')
    c.wait_for(f"!!document.querySelector({json.dumps(self.row(smid) + ' .rx-pill.is-mine')})", timeout=3)
    self.assertTrue(gate2['seen'].wait(timeout=6), 'the reaction write never reached the second org')
    card = f'.fed-org-card[data-org-id="{org2}"]'
    self.board_click(c, '[data-tab="guests"]')
    c.wait_for(f"!!document.querySelector({json.dumps(card + ' .fed-signout-org-btn')})", timeout=6)
    self.board_click(c, card + ' .fed-signout-org-btn')
    c.wait_for(f"document.querySelector({json.dumps(card + ' .fed-org-status')})?.textContent === 'Signed out'", timeout=8)
    self.board_click(c, card + ' .fed-signin-org-btn')
    pw = json.dumps(card + ' .fed-org-inline-form input[type="password"]')
    c.wait_for(f"!!document.querySelector({pw})", timeout=5)
    c.eval(f"document.querySelector({pw}).value = {json.dumps(_t324.PASSWORD)}, true")
    self.board_click(c, card + ' .fed-org-inline-form button[type="submit"]')
    c.wait_for(f"document.querySelector({json.dumps(card + ' .fed-org-status')})?.textContent === 'Connected'", timeout=10)
    gate2['mode'] = None
    self.board_click(c, '[data-tab="chats"]')
    self.open_thread(c, org2, cid2)
    c.wait_for(f"!!document.querySelector({json.dumps(self.row(smid))})", timeout=8)
    after = c.eval(f"""(() => {{ const row = document.querySelector({json.dumps(self.row(smid))});
      return {{ pills: row.querySelectorAll('.rx-pill').length, pressed: row.querySelector('.rx-quick').getAttribute('aria-pressed') }}; }})()""")
    self.assertEqual(after, {'pills': 0, 'pressed': 'false'}, after)
    self.hover(c, smid)
    self.board_click(c, self.row(smid) + ' .msg-tools .rx-quick')
    deadline = time.time() + 6
    while not self.remote_reactions(second, smid):
      self.assertLess(time.time(), deadline, 'the tap after signing back in was never sent')
      time.sleep(0.05)
    self.assertEqual([tuple(r) for r in self.remote_reactions(second, smid)], [(second['guest_pid'], THUMBS)])

    # iv. The second org revokes the guest while the first org's menu is open: that menu stays, and Escape still
    #     returns the keyboard to its row.
    self.open_thread(c, org1, cid1)
    self.hover(c, mid)
    self.board_click(c, self.row(mid) + ' .msg-tools .msg-more')
    c.wait_for("!!document.querySelector('.ext-msg-menu [role=\"menuitem\"]')", timeout=3)
    second['e_owner'].call('DELETE', f"/api/v1/admin/guests/{second['guest_pid']}")
    c.wait_for(f"!document.querySelector('#ext-orgs-sidebar .conv-row[data-ext-org=\"{org2}\"]')", timeout=10)
    kept = c.eval(f"""(() => ({{ menu: !!document.querySelector('.ext-msg-menu'),
      expanded: document.querySelector({json.dumps(self.row(mid) + ' .msg-more')}).getAttribute('aria-expanded'),
      key: document.getElementById('ext-thread-view').dataset.threadKey }}))()""")
    self.assertEqual(kept, {'menu': True, 'expanded': 'true', 'key': f'{org1}:{cid1}'}, kept)
    self.key(c, 'Escape', 27)
    c.wait_for("!document.querySelector('.ext-msg-menu')", timeout=3)
    self.assertTrue(c.eval(f"document.querySelector({json.dumps(self.row(mid))}).contains(document.activeElement)"))
    self.clean_console(c, extra=('/reactions/',))

  def test_long_thread_reaction_and_resize_on_another_tab(self):
    o = self.orgs('long')
    home, partner, org_id = o['home'], o['partner'], o['partner_org']
    e_owner, e_agent, cid = partner['e_owner'], partner['e_agent'], partner['e_proj']['conversation_id']
    ids = [e_owner.call('POST', f'/api/v1/conversations/{cid}/messages', {'body': f'Long thread note {i + 1}.'})[1]['message']['id']
           for i in range(60)]
    older = self.hold(partner['ext'], lambda method, path: method == 'GET' and '/messages?' in path and 'before=' in path)
    c = Chrome(ignore_cert_errors=True).open_page(1440, 900, mobile=False)
    self.addCleanup(c.close)
    self._login_chrome_owner(c, home['base'])
    self.open_thread(c, org_id, cid)

    # i. The older page of a 60-message thread is read, its answer held; the remote agent reacts on the oldest
    #    message meanwhile (its event arrives before that message is loaded). Once the page lands it is painted.
    c.wait_for("!document.querySelector('#ext-thread-view .ext-older-bar').hidden", timeout=6)
    self.assertIsNone(c.eval(f"document.querySelector({json.dumps(self.row(ids[0]))})"))
    older['mode'] = 'after'
    c.eval("document.querySelector('#ext-thread-view .ext-older-bar button').click(), true")
    self.assertTrue(older['seen'].wait(timeout=6), 'the older page was never read')
    e_agent.call('PUT', f"/api/v1/messages/{ids[0]}/reactions/%F0%9F%91%8D", {})
    time.sleep(0.8)                                   # the event lands while the page is still out
    self.assertIsNone(c.eval(f"document.querySelector({json.dumps(self.row(ids[0]))})"))
    older['mode'] = None
    older['release'].set()
    c.wait_for(f"!!document.querySelector({json.dumps(self.row(ids[0]))})", timeout=8)
    c.wait_for(f"document.querySelector({json.dumps(self.row(ids[0]) + ' .rx-pill .rx-count')})?.textContent === '1'", timeout=8)
    self.assertGreaterEqual(c.eval("document.querySelectorAll('#ext-thread-view .ext-msg-list .msg').length"), 60)
    # A reaction on another of the older messages, now loaded, is painted from its event too.
    e_agent.call('PUT', f"/api/v1/messages/{ids[1]}/reactions/%F0%9F%91%8D", {})
    c.wait_for(f"document.querySelector({json.dumps(self.row(ids[1]) + ' .rx-pill .rx-count')})?.textContent === '1'", timeout=8)

    # ii. A draft that wraps differently at 1440 and 1000 px; the window is resized while Projects shows. Back on
    #     Chats the box has its new height at once (the same as typing would give it).
    self.board_click(c, TA)
    c.send('Input.insertText', {'text': ' '.join(['A long draft that wraps differently at each window width.'] * 9)})
    c.wait_for(f"document.querySelector({json.dumps(TA)}).getBoundingClientRect().height > 60", timeout=3)
    wide = c.eval(f"document.querySelector({json.dumps(TA)}).getBoundingClientRect().height")
    self.board_click(c, '.tab[data-tab="projects"]')
    c.wait_for(f"document.querySelector({json.dumps(TA)}).offsetParent === null", timeout=4)
    c.send('Emulation.setDeviceMetricsOverride', {'width': 1000, 'height': 900, 'deviceScaleFactor': 1, 'mobile': False})
    c.wait_for("innerWidth === 1000", timeout=4)
    self.board_click(c, '.tab[data-tab="chats"]')
    c.wait_for(f"document.querySelector({json.dumps(TA)}).offsetParent !== null", timeout=4)
    hs = c.eval(f"""(async () => {{
      const ta = document.querySelector({json.dumps(TA)});
      const frames = () => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(() => r())));
      await frames();
      const back = ta.getBoundingClientRect().height;
      ta.dispatchEvent(new InputEvent('input', {{ bubbles: true }}));
      await frames();
      return {{ back, typed: ta.getBoundingClientRect().height }};
    }})()""")
    self.assertNotAlmostEqual(hs['back'], wide, delta=8, msg=(wide, hs))
    self.assertAlmostEqual(hs['back'], hs['typed'], delta=1, msg=hs)
    self.clean_console(c)

  # --- phone -----------------------------------------------------------------------------------------------------

  def test_phone_dark_tap_reveals_actions_and_the_composer_fits(self):
    o = self.orgs('phone')
    home, partner, org_id = o['home'], o['partner'], o['partner_org']
    e_owner, e_agent, cid = partner['e_owner'], partner['e_agent'], partner['e_proj']['conversation_id']
    self.fill(partner, cid)
    _, posted = e_owner.call('POST', f'/api/v1/conversations/{cid}/messages', {'body': 'A note to tap on a phone.'})
    mid = posted['message']['id']
    c = Chrome(ignore_cert_errors=True).open_page(390, 844, mobile=True)
    self.addCleanup(c.close)
    c.send('Emulation.setEmulatedMedia', {'features': [{'name': 'prefers-color-scheme', 'value': 'dark'}]})
    self._login_chrome_owner(c, home['base'])
    self.open_thread(c, org_id, cid)
    # i. No hover: the actions are hidden until a tap on the bubble, and a second tap hides them.
    tools = json.dumps(self.row(mid) + ' .msg-tools')
    self.assertEqual(c.eval(f"getComputedStyle(document.querySelector({tools})).display"), 'none')
    self.board_click(c, self.row(mid) + ' .msg-body')
    c.wait_for(f"document.querySelector({json.dumps(self.row(mid))}).classList.contains('is-tools')"
               f" && getComputedStyle(document.querySelector({tools})).display !== 'none'", timeout=3)
    self.board_click(c, self.row(mid) + ' .msg-tools .rx-quick')
    c.wait_for(f"!!document.querySelector({json.dumps(self.row(mid) + ' .rx-pill.is-mine')})", timeout=4)
    self.assertTrue(c.eval(f"document.querySelector({json.dumps(self.row(mid))}).classList.contains('is-tools')"))
    # The menu under a repaint on the phone: still expanded, and Escape keeps the keyboard in the row.
    self.board_click(c, self.row(mid) + ' .msg-tools .msg-more')
    c.wait_for("!!document.querySelector('.ext-msg-menu [role=\"menuitem\"]')", timeout=3)
    e_agent.call('PUT', f"/api/v1/messages/{mid}/reactions/%F0%9F%91%8D", {})
    c.wait_for(f"document.querySelector({json.dumps(self.row(mid) + ' .rx-pill .rx-count')})?.textContent === '2'", timeout=8)
    self.assertEqual(c.eval(f"""(() => ({{ menu: !!document.querySelector('.ext-msg-menu'),
      expanded: document.querySelector({json.dumps(self.row(mid) + ' .msg-more')}).getAttribute('aria-expanded') }}))()"""),
                     {'menu': True, 'expanded': 'true'})
    self.key(c, 'Escape', 27)
    c.wait_for("!document.querySelector('.ext-msg-menu')", timeout=3)
    self.assertTrue(c.eval(f"document.activeElement.closest('.msg') === document.querySelector({json.dumps(self.row(mid))})"))
    self.board_click(c, self.row(mid) + ' .msg-body')
    c.wait_for(f"!document.querySelector({json.dumps(self.row(mid))}).classList.contains('is-tools')", timeout=3)
    # ii. The composer fits the phone: one row, Send inside the screen, nothing scrolls sideways; the dark theme.
    geo = c.eval(f"""(() => {{
      const ta = document.querySelector({json.dumps(TA)}), send = document.querySelector('#ext-thread-view .composer-right .primary');
      const r = send.getBoundingClientRect();
      return {{ taH: ta.getBoundingClientRect().height, sendRight: r.right, sendH: r.height, vw: innerWidth,
        overflow: document.documentElement.scrollWidth > innerWidth,
        dark: getComputedStyle(document.querySelector('#ext-thread-view .ext-composer')).backgroundColor }};
    }})()""")
    self.assertLess(geo['taH'], 48, geo)
    self.assertLessEqual(geo['sendRight'], geo['vw'], geo)
    self.assertGreaterEqual(geo['sendH'], 34, geo)
    self.assertFalse(geo['overflow'], geo)
    rgb = [int(v) for v in geo['dark'][geo['dark'].index('(') + 1:geo['dark'].index(')')].split(',')[:3]]
    self.assertLess(sum(rgb) / 3, 80, geo)                       # a dark card behind the composer
    # iii. The last reaction goes under an open menu at the bottom of the thread (the scroll clamps): dark, light.
    self.menu_survives_clamp(c, partner, cid, phone=True)
    c.send('Emulation.setEmulatedMedia', {'features': [{'name': 'prefers-color-scheme', 'value': 'light'}]})
    self.menu_survives_clamp(c, partner, cid, phone=True)
    self.clean_console(c)


if __name__ == '__main__':
  unittest.main()
