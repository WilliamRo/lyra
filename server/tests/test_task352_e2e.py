"""Task #352 (Midnight Batch 1): a joined org's chat with Home's parts, no empty thread after a failed build, roster
rows of one height, and quiet-unread dots that are centred and count only what the list shows.

Chrome against real servers: the Task #335 two-org TLS harness for joined orgs, the seeded QA board for Home."""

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

import test_board_e2e as board  # noqa: E402  (module import: its TestCases do not run twice)
from cdp import Chrome  # noqa: E402

VIEW = '#ext-thread-view'
HEAD = VIEW + ' .ext-thread-head'
TA = VIEW + ' .ext-composer textarea'
ALLOWED = ('status of 401 (Unauthorized)',)


def key(c, name, code, vk, modifiers=0, text=None):
  down = {'type': 'keyDown', 'key': name, 'code': code, 'windowsVirtualKeyCode': vk, 'modifiers': modifiers}
  if text is not None:
    down['text'] = text
  c.send('Input.dispatchKeyEvent', down)
  c.send('Input.dispatchKeyEvent', {'type': 'keyUp', 'key': name, 'code': code, 'windowsVirtualKeyCode': vk, 'modifiers': modifiers})


def frames(c):
  c.eval("new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(() => setTimeout(() => r(1), 60))))")


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task352JoinedOrgE2E(unittest.TestCase):
  """A joined org's chats, signed in through that org's worker, on two TLS servers (the Task #335 harness)."""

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
    cls._base.setUpClass()                 # Chrome and an openssl binary for the test certificates, or skip
    cls.openssl = cls._base.openssl

  def seed(self, partner):
    """Three project messages (the first pinned) and two in the task chat."""
    cid = partner['e_proj']['conversation_id']
    e_owner, e_agent = partner['e_owner'], partner['e_agent']
    _, m1 = e_owner.call('POST', f'/api/v1/conversations/{cid}/messages', {'body': 'Kickoff: the renderer ships this week.'})
    e_agent.call('POST', f'/api/v1/conversations/{cid}/messages', {'body': 'On it. Draft PR by Friday, with screenshots.'})
    _, m3 = e_owner.call('POST', f'/api/v1/conversations/{cid}/messages', {'body': 'Please keep the bundle under budget.'})
    e_owner.call('PUT', f"/api/v1/conversations/{cid}/pins/{m1['message']['id']}", {})
    tcid = partner['e_task']['conversation_id']
    e_agent.call('POST', f'/api/v1/conversations/{tcid}/messages', {'body': 'Task started: renderer parity pass.'})
    e_owner.call('POST', f'/api/v1/conversations/{tcid}/messages', {'body': 'Thanks, ping me for review.'})
    return cid, tcid, m1['message']['id'], m3['message']['id']

  def page(self, home, width=1440, height=900, mobile=False):
    c = Chrome(ignore_cert_errors=True).open_page(width, height, mobile=mobile)
    self.addCleanup(c.close)
    self._login_chrome_owner(c, home['base'])
    return c

  def clean(self, c, extra=()):
    problems = [p for p in c.console_problems() if not any(s in p for s in ALLOWED + tuple(extra))]
    self.assertEqual(problems, [], problems)

  def expand(self, c, org_id, cid):
    row = f'#ext-orgs-sidebar .conv-row[data-ext-org="{org_id}"][data-ext-conv="{cid}"]'
    if c.eval(f"document.querySelector({json.dumps(row + ' .conv-expand')})?.getAttribute('aria-expanded')") != 'true':
      self.board_click(c, row + ' .conv-expand')

  def test_a_joined_chat_has_homes_header_strip_pins_search_and_members(self):
    o = self.orgs('par')
    home, partner, org_id = o['home'], o['partner'], o['partner_org']
    cid, tcid, m1, m3 = self.seed(partner)
    c = self.page(home)
    self.open_thread(c, org_id, cid)
    c.wait_for(f"!!document.querySelector('{HEAD} .conv-who') && !!document.querySelector('{VIEW} .ext-pinned-bar:not([hidden]) .pinned-bar-jump')",
               timeout=10)
    # i. Home's header: the project's face, title, kind tag, the org line and Home's facts, the members stack, search.
    head = c.eval(f"""(() => {{ const h = document.querySelector('{HEAD}');
      return {{ conv: h.classList.contains('conv-header'), title: h.querySelector('.who-name > span').textContent,
        tag: h.querySelector('.who-name .tag-group').textContent, org: h.querySelector('.ext-thread-context').textContent,
        facts: h.querySelector('.ext-who-facts').textContent, mono: !!h.querySelector('.ext-org-line .fed-monogram'),
        stack: h.querySelector('.gs-btn .tnum').textContent, search: !!h.querySelector('.conv-search-btn'),
        back: getComputedStyle(h.querySelector('.ext-back-btn')).display }}; }})()""")
    self.assertEqual(head, {'conv': True, 'title': 'Federation Suite', 'tag': 'Project', 'org': 'Partner Org · as guest_par',
                            'facts': ' · Project #1, managed by RelayBot, 2 members', 'mono': True, 'stack': '2',
                            'search': True, 'back': 'none'}, head)
    # ii. The pinned bar shows the pinned message and jumps to it.
    self.assertIn('Kickoff', c.eval(f"document.querySelector('{VIEW} .ext-pinned-bar .pinned-bar-excerpt').textContent"))
    self.board_click(c, f'{VIEW} .ext-pinned-bar .pinned-bar-jump')
    c.wait_for(f"document.querySelector('{VIEW} .msg[data-ext-msg-id=\"{m1}\"]')?.classList.contains('is-jump-target')", timeout=6)
    # iii. Members and roles: the people of this chat on that org, read-only; Escape closes and returns the keyboard.
    self.board_click(c, f'{HEAD} .gs-btn')
    c.wait_for("!!document.querySelector('.ext-members-drawer[open]')", timeout=6)
    rows = c.eval("[...document.querySelectorAll('.ext-members-drawer .drawer-row')].map((r) => r.querySelector('.member-line').textContent)")
    self.assertEqual(rows, ['RelayBotPM', 'Owner'])
    self.assertFalse(c.eval("!!document.querySelector('.ext-members-drawer button:not(.ext-members-close)')"))
    key(c, 'Escape', 'Escape', 27)
    c.wait_for(f"!document.querySelector('.ext-members-drawer') && document.activeElement?.matches('{HEAD} .gs-btn')", timeout=6)
    # iv. Search: f opens it, the match list reads this org, Enter jumps, Escape closes and clears; Ctrl+F opens it too.
    c.eval("document.activeElement.blur(), true")
    key(c, 'f', 'KeyF', 70, text='f')
    c.wait_for("document.activeElement?.classList.contains('ext-ts-input')", timeout=5)
    c.send('Input.insertText', {'text': 'bundle'})
    c.wait_for(f"document.querySelectorAll('{VIEW} .ext-ts-results .ts-item').length === 1"
               f" && document.querySelector('{VIEW} .ext-ts-count').textContent === '1 of 1'", timeout=8)
    self.assertEqual(c.eval(f"document.querySelector('{VIEW} .ext-ts-results mark.hit').textContent"), 'bundle')
    key(c, 'Enter', 'Enter', 13)
    c.wait_for(f"document.querySelector('{VIEW} .msg[data-ext-msg-id=\"{m3}\"]')?.classList.contains('is-jump-target')"
               f" && document.querySelector('{VIEW} .ext-ts-results').hidden", timeout=6)
    key(c, 'Escape', 'Escape', 27)
    c.wait_for(f"document.querySelector('{VIEW} .ext-thread-search').hidden && document.activeElement?.matches('{HEAD} .ext-search-btn')", timeout=5)
    c.eval("document.activeElement.blur(), true")
    key(c, 'f', 'KeyF', 70, modifiers=2)                  # Ctrl+F
    c.wait_for(f"!document.querySelector('{VIEW} .ext-thread-search').hidden && document.activeElement?.classList.contains('ext-ts-input')"
               " && document.activeElement.value === ''", timeout=5)
    key(c, 'Escape', 'Escape', 27)
    # v. A task chat: Home's task badge, Task tag and status, and its strip, which opens the task's timeline.
    self.expand(c, org_id, cid)
    self.board_click(c, f'#ext-orgs-sidebar .conv-row[data-ext-org="{org_id}"][data-ext-conv="{tcid}"] .conv-main')
    c.wait_for(f"document.querySelector('{VIEW}').dataset.threadKey === '{org_id}:{tcid}' && !!document.querySelector('{HEAD} .task-badge-static')", timeout=8)
    task = c.eval(f"""(() => {{ const h = document.querySelector('{HEAD}'), s = document.querySelector('{VIEW} .ext-task-strip');
      return [h.querySelector('.tag-group').textContent, h.querySelector('.who-name .pill').textContent, s.hidden,
              s.querySelector('.strip-label').textContent]; }})()""")
    self.assertEqual(task, ['Task', 'Open', False, 'Waiting'])
    self.board_click(c, f'{VIEW} .ext-task-strip')
    c.wait_for(f"!document.querySelector('{VIEW} .ext-drawer').hidden"
               f" && document.querySelector('{VIEW} .ext-drawer').textContent.includes('Execution timeline')"
               f" && document.querySelector('{VIEW} .ext-task-strip').getAttribute('aria-expanded') === 'true'", timeout=8)
    self.clean(c)

  def test_phone_header_goes_back_and_opens_members_from_the_subtitle(self):
    o = self.orgs('ph')
    home, partner, org_id = o['home'], o['partner'], o['partner_org']
    cid, _, _, _ = self.seed(partner)
    c = self.page(home, 390, 844, mobile=True)
    self.board_click(c, '.tab[data-tab="chats"]')
    self.open_thread(c, org_id, cid)
    c.wait_for(f"!!document.querySelector('{HEAD} .gs-mobile')", timeout=10)
    got = c.eval(f"""(() => {{ const h = document.querySelector('{HEAD}'), shown = (n) => !!n && n.getClientRects().length > 0;
      return {{ back: shown(h.querySelector('.ext-back-btn')), stack: shown(h.querySelector('.gs-btn')),
        sub: h.querySelector('.gs-mobile .ext-who-facts').textContent, wide: document.documentElement.scrollWidth > innerWidth }}; }})()""")
    self.assertEqual(got, {'back': True, 'stack': False, 'sub': ' · Project #1, 2 members ›', 'wide': False}, got)
    self.board_click(c, f'{HEAD} .gs-mobile')
    c.wait_for("!!document.querySelector('.ext-members-drawer[open]')", timeout=6)
    self.board_click(c, '.ext-members-drawer .ext-members-close')
    c.wait_for("!document.querySelector('.ext-members-drawer')", timeout=6)
    self.board_click(c, f'{HEAD} .ext-back-btn')
    c.wait_for("!window.LyraFederation.hasActiveThread() && document.querySelector('.chats')?.dataset.view === 'list'", timeout=6)
    self.clean(c)

  def test_a_dm_shows_its_peers_avatar_in_the_list_and_header_and_homes_read_only_note(self):
    o = self.orgs('dm')
    home, partner, org_id = o['home'], o['partner'], o['partner_org']
    _, r = partner['e_agent'].call('POST', '/api/v1/messages', {'to': partner['guest_pid'], 'body': 'Hello from RelayBot.'})
    dcid = r['message']['conversation_id']
    c = self.page(home)
    self.open_thread(c, org_id, dcid, tab='dm')
    c.wait_for(f"!!document.querySelector('{HEAD} .conv-who') && !!document.querySelector('{VIEW} p.read-only')", timeout=10)
    got = c.eval(f"""(() => {{ const row = document.querySelector('#ext-orgs-sidebar .conv-row[data-ext-conv="{dcid}"] .conv-main'),
      h = document.querySelector('{HEAD}');
      return {{ rowFace: row.firstElementChild.classList.contains('avatar'), rowImg: !!row.querySelector(':scope > .avatar img'),
        headFace: !!h.querySelector(':scope > .avatar img'), name: h.querySelector('.who-name').textContent,
        facts: h.querySelector('.ext-who-facts').textContent, note: document.querySelector('{VIEW} p.read-only').textContent }}; }})()""")
    self.assertEqual(got, {'rowFace': True, 'rowImg': True, 'headFace': True, 'name': 'RelayBot', 'facts': ' · @relaybot · read only',
                           'note': 'Only RelayBot can write here. (Partner Org)'}, got)
    self.clean(c)

  def test_row_and_message_menus_offer_what_the_guest_can_do_there(self):
    o = self.orgs('menu')
    home, partner, org_id = o['home'], o['partner'], o['partner_org']
    cid, tcid, m1, _ = self.seed(partner)
    c = self.page(home)
    self.open_thread(c, org_id, cid)
    row = f'#ext-orgs-sidebar .conv-row[data-ext-org="{org_id}"][data-ext-conv="{cid}"] .conv-main'
    # The chat list row: right-click and Shift+F10 open the same menu.
    x, y = self.board_point(c, row)
    for kind in ('mousePressed', 'mouseReleased'):
      c.send('Input.dispatchMouseEvent', {'type': kind, 'x': x, 'y': y, 'button': 'right', 'clickCount': 1})
    c.wait_for("!!document.querySelector('.ext-row-menu [role=\"menuitem\"]:focus')", timeout=5)
    self.assertEqual(c.eval("[...document.querySelectorAll('.ext-row-menu [role=\"menuitem\"]')].map((b) => b.textContent)"),
                     ['Open chat', 'Members and roles…', 'Show task chats (1)', 'Open in Projects'])
    key(c, 'ArrowDown', 'ArrowDown', 40)
    key(c, 'ArrowDown', 'ArrowDown', 40)
    key(c, 'Enter', 'Enter', 13, text='\r')
    c.wait_for(f"!!document.querySelector('#ext-orgs-sidebar .conv-row[data-ext-conv=\"{tcid}\"]') && !document.querySelector('.ext-row-menu')", timeout=6)
    c.eval(f"document.querySelector({json.dumps(row)}).focus(), true")
    key(c, 'F10', 'F10', 121, modifiers=8)
    c.wait_for("!!document.querySelector('.ext-row-menu')", timeout=5)
    key(c, 'Escape', 'Escape', 27)
    c.wait_for(f"!document.querySelector('.ext-row-menu') && document.activeElement?.matches({json.dumps(row)})", timeout=5)
    # A message from a person: Home's @mention item puts the handle in this chat's message box. The guest may not pin
    # on that org, so no Pin item.
    x, y = self.board_point(c, f'{VIEW} .msg[data-ext-msg-id="{m1}"] .msg-body')
    for kind in ('mousePressed', 'mouseReleased'):
      c.send('Input.dispatchMouseEvent', {'type': kind, 'x': x, 'y': y, 'button': 'right', 'clickCount': 1})
    c.wait_for("!!document.querySelector('.ext-msg-menu')", timeout=5)
    items = c.eval("[...document.querySelectorAll('.ext-msg-menu [role=\"menuitem\"]')].map((b) => b.dataset.act)")
    self.assertEqual(items, ['react', 'reply', 'mention-person', 'copy-id'])
    self.board_click(c, '.ext-msg-menu [data-act="mention-person"]')
    c.wait_for(f"document.querySelector({json.dumps(TA)}).value === '@owner ' && document.activeElement?.matches({json.dumps(TA)})", timeout=5)
    self.clean(c)

  def test_a_build_that_throws_keeps_no_empty_thread_and_the_next_render_brings_the_composer_back(self):
    o = self.orgs('boom')
    home, partner, org_id = o['home'], o['partner'], o['partner_org']
    cid, tcid, _, _ = self.seed(partner)
    c = self.page(home)
    self.open_thread(c, org_id, cid)
    c.wait_for(f"!!document.querySelector({json.dumps(TA)})", timeout=8)
    # The next thread build throws once (as partial data after a rejoin can) when it makes the message box.
    c.eval("""(() => { const make = Document.prototype.createElement; window.__boom = true;
      Document.prototype.createElement = function (tag, opts) {
        if (window.__boom && String(tag).toLowerCase() === 'textarea') { window.__boom = false; throw new Error('simulated partial rejoin'); }
        return make.call(this, tag, opts); };
      return true; })()""")
    c.eval(f"window.LyraFederation.openRemoteConv({org_id}, {tcid}), true")
    c.wait_for(f"!!document.querySelector('{VIEW} .ext-thread-error')", timeout=8)
    self.assertEqual(c.eval(f"[document.querySelector('{VIEW}').dataset.threadKey || null, !!document.querySelector({json.dumps(TA)}),"
                            f" document.querySelector('{VIEW} .ext-thread-error p').textContent]"),
                     [None, False, 'This chat could not be shown.'])
    # Nothing was recorded as shown: the next render (a new message here) builds the whole chat with its message box.
    partner['e_agent'].call('POST', f'/api/v1/conversations/{tcid}/messages', {'body': 'After the failed build.'})
    c.wait_for(f"document.querySelector('{VIEW}').dataset.threadKey === '{org_id}:{tcid}' && !!document.querySelector({json.dumps(TA)})"
               f" && !document.querySelector('{VIEW} .ext-thread-error')", timeout=10,
               diagnose=f"document.querySelector('{VIEW}').outerHTML.slice(0, 600)")
    self.clean(c, extra=('could not be drawn', 'simulated partial rejoin'))

  def test_org_dots_count_only_listed_chats_and_a_collapsed_project_rolls_up_quiet_messages(self):
    o = self.orgs('dots')
    home, partner, org_id = o['home'], o['partner'], o['partner_org']
    cid, tcid, _, _ = self.seed(partner)
    e_owner, e_agent, e_guest = partner['e_owner'], partner['e_agent'], partner['e_guest']
    pid = partner['e_proj']['id']
    # A finished task's chat: the list leaves it out (Projects reaches it).
    _, done = e_owner.call('POST', f'/api/v1/projects/{pid}/tasks', {'title': 'Finished renderer audit', 'assignee_ids': [partner['e_pid']]})
    done = done['task']
    st, res = e_owner.call('PATCH', f"/api/v1/tasks/{done['id']}", {'status': 'done', 'expected_version': done.get('version')})
    self.assertLess(st, 300, res)
    # The guest has read everything so far.
    for conv in e_guest.call('GET', '/api/v1/conversations')[1]['conversations']:
      if conv.get('last'):
        e_guest.call('POST', f"/api/v1/conversations/{conv['id']}/read", {'last_read_message_id': conv['last']['id']})
    c = self.page(home)
    self.board_click(c, '.conv-seg .seg-btn[data-conv-tab="group"]')
    group = f'#ext-orgs-sidebar .ext-org-group[data-org-id="{org_id}"]'
    c.wait_for(f"!!document.querySelector('{group} .conv-row[data-ext-conv=\"{cid}\"]')", timeout=12)
    # New messages that mention no one in the finished task's chat: no row shows them, so no dot says so.
    e_agent.call('POST', f"/api/v1/conversations/{done['conversation_id']}/messages", {'body': 'Wrapping up the audit notes.'})
    time.sleep(1.5)
    self.assertFalse(c.eval(f"!!document.querySelector('{group} .ext-org-group-head .quiet-unread-dot')"))
    self.assertFalse(c.eval(f"!!document.querySelector('{group} .quiet-unread-dot, {group} .has-quiet')"))
    # In the active task chat under the collapsed project: the org header and the project's expand toggle say so.
    e_agent.call('POST', f'/api/v1/conversations/{tcid}/messages', {'body': 'A quiet progress note.'})
    proj_row = f'{group} .conv-row[data-ext-conv="{cid}"]'
    c.wait_for(f"!!document.querySelector('{group} .ext-org-group-head .quiet-unread-dot')"
               f" && document.querySelector('{proj_row} .conv-expand')?.classList.contains('has-quiet')", timeout=10)
    label = c.eval(f"document.querySelector('{proj_row} .conv-expand').getAttribute('aria-label')")
    self.assertIn('1 new message, none mention you', label)
    # The header dot sits centred on its row.
    off = c.eval(f"""(() => {{ const d = document.querySelector('{group} .ext-org-group-head .quiet-unread-dot').getBoundingClientRect(),
      t = document.querySelector('{group} .ext-org-group-toggle').getBoundingClientRect();
      return Math.abs((d.top + d.height / 2) - (t.top + t.height / 2)); }})()""")
    self.assertLess(off, 1.01)
    # Expanded, the task row has its own quiet dot and the toggle no longer rolls it up.
    self.expand(c, org_id, cid)
    c.wait_for(f"!document.querySelector('{proj_row} .conv-expand').classList.contains('has-quiet')"
               f" && !!document.querySelector('{group} .conv-row[data-ext-conv=\"{tcid}\"] .conv-meta .quiet-unread-dot')", timeout=6)
    self.clean(c)


  # --- R2 (#3051, #3052, #3054) ---------------------------------------------------------------------------------

  def record_searches(self, srv):
    """The message searches the browser sends this org, with their query strings."""
    from urllib.parse import parse_qs, urlsplit
    got = []
    server = srv['httpd']
    base = server.RequestHandlerClass

    class Rec(base):
      def _dispatch(self, method):
        u = urlsplit(self.path)
        if method == 'GET' and u.path == '/api/v1/messages/search' and self.headers.get('Origin'):
          got.append(parse_qs(u.query).get('q', [''])[0])
        return super()._dispatch(method)

    server.RequestHandlerClass = Rec
    self.addCleanup(setattr, server, 'RequestHandlerClass', base)
    return got

  def pin_two(self, p):
    """Two pinned messages in the org's project chat (the bar then offers its list of pins)."""
    cid = p['e_proj']['conversation_id']
    for body in ('Pinned one: the release plan.', 'Pinned two: the rollback steps.'):
      _, m = p['e_owner'].call('POST', f'/api/v1/conversations/{cid}/messages', {'body': body})
      p['e_owner'].call('PUT', f"/api/v1/conversations/{cid}/pins/{m['message']['id']}", {})
    return cid

  def overlays(self, c):
    return c.eval("""(() => { const pop = document.querySelector('.ext-pinned-popover'), bd = document.querySelector('.ext-pinned-backdrop');
      return { pop: !!pop && !pop.hidden, popKids: pop ? pop.children.length : 0, backdrop: !!bd && !bd.hidden,
        members: !!document.querySelector('.ext-members-drawer'), menu: !!document.querySelector('.ext-row-menu, .ext-msg-menu') }; })()""")

  CLEAR = {'pop': False, 'popKids': 0, 'backdrop': False, 'members': False, 'menu': False}

  def open_pins_list(self, c):
    self.board_click(c, f'{VIEW} .ext-pinned-bar .pinned-bar-count')
    c.wait_for("!document.querySelector('.ext-pinned-popover').hidden && document.querySelectorAll('.ext-pinned-popover .pinned-row-main').length === 2"
               " && document.activeElement?.classList.contains('pinned-row-main')", timeout=6)

  def test_a_search_typed_before_a_switch_never_reaches_the_other_org_and_stale_matches_cannot_be_clicked(self):
    o = self.orgs('sw', second=True)
    home, a, b = o['home'], o['partner'], o['second']
    org_a, org_b = o['partner_org'], o['second_org']
    cid_a, _, m1, m3 = self.seed(a)
    cid_b = b['e_proj']['conversation_id']
    b['e_owner'].call('POST', f'/api/v1/conversations/{cid_b}/messages', {'body': 'Kickoff for the second org.'})
    got_a, got_b = self.record_searches(a['ext']), self.record_searches(b['ext'])
    c = self.page(home)
    self.open_thread(c, org_a, cid_a)
    c.wait_for(f"!!document.querySelector({json.dumps(TA)})", timeout=8)
    # i. Org A's query is typed, and within its 180 ms wait the viewer opens Org B and searches there.
    key(c, 'f', 'KeyF', 70, modifiers=2)
    c.wait_for("document.activeElement?.classList.contains('ext-ts-input')", timeout=5)
    c.eval(f"""(() => {{ const i = document.activeElement; i.value = 'bundle'; i.dispatchEvent(new Event('input', {{bubbles: true}}));
      window.LyraFederation.openRemoteConv({org_b}, {cid_b}); return true; }})()""")
    c.wait_for(f"document.querySelector('{VIEW}').dataset.threadKey === '{org_b}:{cid_b}' && !!document.querySelector({json.dumps(TA)})", timeout=8)
    key(c, 'f', 'KeyF', 70, modifiers=2)
    c.wait_for("document.activeElement?.classList.contains('ext-ts-input')", timeout=5)
    c.send('Input.insertText', {'text': 'Kickoff'})
    c.wait_for(f"document.querySelectorAll('{VIEW} .ext-ts-results .ts-item').length === 1", timeout=8)
    time.sleep(0.6)
    self.assertEqual((got_a, got_b), ([], ['Kickoff']))
    # ii. Back in Org A: a match is listed; the text changes and its old option (held) is clicked during the wait.
    key(c, 'Escape', 'Escape', 27)
    self.open_thread(c, org_a, cid_a)
    c.wait_for(f"document.querySelector('{VIEW}').dataset.threadKey === '{org_a}:{cid_a}' && !!document.querySelector({json.dumps(TA)})", timeout=8)
    c.eval("document.activeElement.blur(), true")
    key(c, 'f', 'KeyF', 70, text='f')
    c.wait_for("document.activeElement?.classList.contains('ext-ts-input')", timeout=5)
    c.send('Input.insertText', {'text': 'bundle'})
    c.wait_for(f"document.querySelectorAll('{VIEW} .ext-ts-results .ts-item[data-msg-id=\"{m3}\"]').length === 1", timeout=8)
    stale = c.eval(f"""(() => {{ const old = document.querySelector('{VIEW} .ext-ts-results .ts-item'), i = document.querySelector('{VIEW} .ext-ts-input');
      i.value = 'Kickoff'; i.dispatchEvent(new Event('input', {{bubbles: true}}));
      const hidden = document.querySelector('{VIEW} .ext-ts-results').hidden;
      old.click(); return {{ hidden, connected: old.isConnected }}; }})()""")
    self.assertEqual(stale, {'hidden': True, 'connected': False})
    c.wait_for(f"document.querySelectorAll('{VIEW} .ext-ts-results .ts-item[data-msg-id=\"{m1}\"]').length === 1", timeout=8)
    self.assertFalse(c.eval(f"document.querySelector('{VIEW} .msg[data-ext-msg-id=\"{m3}\"]').classList.contains('is-jump-target')"))
    # iii. A press outside the bar closes the list; focusing the field opens it again (as on Home).
    x, y = self.board_point(c, f'{VIEW} .ext-thread-scroll')
    for kind in ('mousePressed', 'mouseReleased'):
      c.send('Input.dispatchMouseEvent', {'type': kind, 'x': x, 'y': y, 'button': 'left', 'clickCount': 1})
    c.wait_for(f"document.querySelector('{VIEW} .ext-ts-results').hidden && !document.querySelector('{VIEW} .ext-thread-search').hidden", timeout=5)
    c.eval(f"document.querySelector('{VIEW} .ext-ts-input').focus(), true")
    c.wait_for(f"!document.querySelector('{VIEW} .ext-ts-results').hidden", timeout=5)
    self.assertEqual(got_a, ['bundle', 'Kickoff'])
    self.clean(c)

  def test_signing_out_and_a_failed_switch_leave_no_overlay_and_pins_keys_never_pile_up(self):
    o = self.orgs('ov', second=True)
    home, a, b = o['home'], o['partner'], o['second']
    org_a, org_b = o['partner_org'], o['second_org']
    cid_a, cid_b = self.pin_two(a), self.pin_two(b)
    c = self.page(home)
    go = lambda org, cid: (c.eval(f"window.LyraFederation.openRemoteConv({org}, {cid}), true"),
                           c.wait_for(f"document.querySelector('{VIEW}').dataset.threadKey === '{org}:{cid}'"
                                      f" && !!document.querySelector('{VIEW} .ext-pinned-bar:not([hidden]) .pinned-bar-count')", timeout=10))
    self.board_click(c, '.conv-seg .seg-btn[data-conv-tab="group"]')
    # openRemoteConv does nothing until that org has signed in: wait for both orgs' chat rows (as open_thread does).
    for org, cid in ((org_a, cid_a), (org_b, cid_b)):
      c.wait_for(f"!!document.querySelector('#ext-orgs-sidebar .conv-row[data-ext-org=\"{org}\"][data-ext-conv=\"{cid}\"]')", timeout=12)
    # i. Four visits (A, B, A, B): one ArrowDown in the pins list moves one row.
    for org, cid in ((org_a, cid_a), (org_b, cid_b), (org_a, cid_a), (org_b, cid_b)):
      go(org, cid)
    self.open_pins_list(c)
    first = c.eval("document.activeElement.dataset.pinJump")
    key(c, 'ArrowDown', 'ArrowDown', 40)
    rows = c.eval("[...document.querySelectorAll('.ext-pinned-popover .pinned-row-main')].map((b) => b.dataset.pinJump)")
    self.assertEqual(c.eval("document.activeElement.dataset.pinJump"), rows[(rows.index(first) + 1) % 2])
    # ii. A's pins list is open when the switch to B fails to build: neither the error nor B after Try again keeps it.
    go(org_a, cid_a)
    self.open_pins_list(c)
    c.eval("""(() => { const make = Document.prototype.createElement; window.__boom = true;
      Document.prototype.createElement = function (tag, opts) {
        if (window.__boom && String(tag).toLowerCase() === 'textarea') { window.__boom = false; throw new Error('simulated partial rejoin'); }
        return make.call(this, tag, opts); };
      return true; })()""")
    c.eval(f"window.LyraFederation.openRemoteConv({org_b}, {cid_b}), true")
    c.wait_for(f"!!document.querySelector('{VIEW} .ext-thread-error')", timeout=8)
    self.assertEqual(self.overlays(c), self.CLEAR)
    c.eval(f"document.querySelector('{VIEW} .ext-thread-error button')?.click(), true")   # Try again (unless a render already did)
    c.wait_for(f"document.querySelector('{VIEW}').dataset.threadKey === '{org_b}:{cid_b}' && !!document.querySelector({json.dumps(TA)})", timeout=8)
    self.assertEqual(self.overlays(c), self.CLEAR)
    # iii. With B's pins list open, then with its members open: signing out leaves nothing over the sign-in screen.
    self.open_pins_list(c)
    c.eval(f"document.querySelector('{HEAD} .gs-btn').click(), true")
    c.wait_for("!!document.querySelector('.ext-members-drawer[open]') && document.querySelector('.ext-pinned-popover').hidden", timeout=6)
    c.eval("showLogin(true), true")
    c.wait_for("!document.querySelector('#login').hidden", timeout=6)
    self.assertEqual(self.overlays(c), self.CLEAR)
    self.clean(c, extra=('could not be drawn', 'simulated partial rejoin'))

  def test_the_task_strip_arrows_reach_the_header_and_the_pinned_bar(self):
    o = self.orgs('strip')
    home, partner, org_id = o['home'], o['partner'], o['partner_org']
    cid, tcid, _, _ = self.seed(partner)
    _, pm = partner['e_owner'].call('POST', f'/api/v1/conversations/{tcid}/messages', {'body': 'Pinned in the task chat.'})
    partner['e_owner'].call('PUT', f"/api/v1/conversations/{tcid}/pins/{pm['message']['id']}", {})
    c = self.page(home)
    self.open_thread(c, org_id, cid)
    self.expand(c, org_id, cid)
    self.board_click(c, f'#ext-orgs-sidebar .conv-row[data-ext-org="{org_id}"][data-ext-conv="{tcid}"] .conv-main')
    c.wait_for(f"!document.querySelector('{VIEW} .ext-task-strip').hidden && !!document.querySelector('{VIEW} .ext-pinned-bar:not([hidden]) .pinned-bar-jump')", timeout=10)
    c.eval(f"document.querySelector('{VIEW} .ext-task-strip').focus(), true")
    key(c, 'ArrowDown', 'ArrowDown', 40)
    self.assertTrue(c.eval(f"document.activeElement === document.querySelector('{VIEW} .ext-pinned-bar .pinned-bar-jump')"))
    key(c, 'ArrowUp', 'ArrowUp', 38)
    self.assertTrue(c.eval(f"document.activeElement === document.querySelector('{VIEW} .ext-task-strip')"))
    key(c, 'ArrowUp', 'ArrowUp', 38)
    self.assertTrue(c.eval(f"document.activeElement === document.querySelector('{HEAD} .ext-search-btn')"))
    self.clean(c)


  # --- R3 (#3060) -------------------------------------------------------------------------------------------------

  def test_a_press_outside_during_the_search_wait_keeps_the_list_closed_until_the_field_is_focused(self):
    o = self.orgs('wait')
    home, partner, org_id = o['home'], o['partner'], o['partner_org']
    cid, _, m1, m3 = self.seed(partner)
    c = self.page(home)
    self.open_thread(c, org_id, cid)
    c.wait_for(f"!!document.querySelector({json.dumps(TA)})", timeout=8)
    results = f"document.querySelector('{VIEW} .ext-ts-results')"
    field = f"document.querySelector('{VIEW} .ext-ts-input')"
    c.eval("document.activeElement.blur(), true")
    key(c, 'f', 'KeyF', 70, text='f')
    c.wait_for(f"document.activeElement === {field}", timeout=5)
    # i. Typed, then (before the 180 ms wait ends) a press in the message box: the list stays closed when the
    #    matches arrive, and focusing the field again shows them.
    c.eval(f"""(() => {{ const i = {field}, ta = document.querySelector({json.dumps(TA)});
      i.value = 'bundle'; i.dispatchEvent(new Event('input', {{bubbles: true}}));
      ta.dispatchEvent(new PointerEvent('pointerdown', {{bubbles: true}})); ta.focus(); return true; }})()""")
    c.wait_for(f"document.querySelector('{VIEW} .ext-ts-count').textContent === '1 of 1'", timeout=8)
    time.sleep(0.3)
    self.assertEqual(c.eval(f"[{results}.hidden, document.activeElement === document.querySelector({json.dumps(TA)})]"), [True, True])
    c.eval(f"{field}.focus(), true")
    c.wait_for(f"!{results}.hidden && {results}.querySelectorAll('.ts-item').length === 1", timeout=5)
    # ii. The same with Members opened (a real click) during the wait: after Escape closes it, the list stays closed.
    x, y = self.board_point(c, f'{HEAD} .gs-btn')
    c.eval(f"{field}.focus(), {field}.select(), true")
    c.send('Input.insertText', {'text': 'Kickoff'})
    for kind in ('mousePressed', 'mouseReleased'):
      c.send('Input.dispatchMouseEvent', {'type': kind, 'x': x, 'y': y, 'button': 'left', 'clickCount': 1})
    c.wait_for("!!document.querySelector('.ext-members-drawer[open]')", timeout=6)
    c.wait_for(f"document.querySelector('{VIEW} .ext-ts-count').textContent === '1 of 1'", timeout=8)
    key(c, 'Escape', 'Escape', 27)
    c.wait_for("!document.querySelector('.ext-members-drawer')", timeout=6)
    time.sleep(0.3)
    self.assertTrue(c.eval(f"{results}.hidden"))
    c.eval(f"{field}.focus(), true")
    c.wait_for(f"!{results}.hidden && !!{results}.querySelector('.ts-item[data-msg-id=\"{m1}\"]')", timeout=5)
    # iii. A kept option of the earlier list, clicked once newer matches are listed, picks nothing.
    c.eval("window.__kept = document.querySelector('#ext-thread-view .ext-ts-results .ts-item'), true")
    c.eval(f"""(() => {{ const i = {field}; i.value = 'bundle'; i.dispatchEvent(new Event('input', {{bubbles: true}})); return true; }})()""")
    c.wait_for(f"!!{results}.querySelector('.ts-item[data-msg-id=\"{m3}\"]')", timeout=8)
    c.eval("window.__kept.click(), true")
    time.sleep(0.4)
    got = c.eval(f"""[!!document.querySelector('{VIEW} .msg.is-jump-target'), {results}.hidden, window.__kept.isConnected]""")
    self.assertEqual(got, [False, False, False])
    self.clean(c)


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task352HomeE2E(unittest.TestCase):
  """Home's roster rows and chat list on the seeded QA board."""

  def setUp(self):
    home = self.home = board.SeededBoard()
    self.addCleanup(home.close)
    home.seed()
    proxy = board.QAProxy(home)
    self.addCleanup(proxy.close)
    c = self.c = Chrome().open_page(1440, 900)
    self.addCleanup(c.close)
    c.navigate(proxy.base + '/')
    c.wait_for("typeof S !== 'undefined' && !!S.board && document.querySelectorAll('#roster .agent .agent-main').length >= 3", timeout=15)

  def test_roster_rows_keep_one_height_whatever_line_two_holds(self):
    c = self.c
    ids = c.eval("[...document.querySelectorAll('#roster .agent[data-reorder-key]')].filter((el) => el.getBoundingClientRect().height > 0)"
                 ".slice(0, 2).map((el) => Number(el.dataset.agentId))")
    self.assertEqual(len(ids), 2)
    aid = ids[0]
    states = {
      'idle': "a.current_work = null; a.waiting = 0; a.unconfirmed = 0; a.hold = null;",
      'work': "a.current_work = {kind: 'task', conversation_id: 1, task: {id: 19, title: 'Pool quota sync across every provider and pool card'}};",
      'work+counts': "a.current_work = {kind: 'task', conversation_id: 1, task: {id: 19, title: 'Pool quota sync across every provider and pool card'}};"
                     " a.waiting = 12; a.unconfirmed = 3;",
      'held+counts': "a.current_work = {kind: 'project', conversation_id: 1, project: {name: 'A project with a long name for the roster'}};"
                     " a.waiting = 2; a.hold = {reason: 'Paused by the Owner'};",
    }
    got = {}
    for name, js in states.items():
      got[name] = c.eval(f"""(() => {{ const a = S.board.agents.find((x) => x.id === {aid}); {js} renderAgents();
        const row = document.querySelector('.agent[data-agent-id="{aid}"] > .agent-row'), l2 = row.querySelector('.agent-line2');
        const rows = [...document.querySelectorAll('#roster .agent > .agent-row')].filter((r) => r.getClientRects().length)
          .map((r) => Math.round(r.getBoundingClientRect().height));
        const cut = [...l2.querySelectorAll('.agent-work, .agent-extra')].filter((n) => n.scrollWidth > n.clientWidth + 1)
          .map((n) => !!n.dataset.tip);
        return {{ h: Math.round(row.getBoundingClientRect().height), l2: Math.round(l2.getBoundingClientRect().height),
          rows: [...new Set(rows)], cut, extra: (l2.querySelector('.agent-extra') || {{}}).textContent || '' }}; }})()""")
    heights = {k: v['h'] for k, v in got.items()}
    self.assertEqual(len(set(heights.values())), 1, got)
    self.assertTrue(all(len(v['rows']) == 1 for v in got.values()), got)          # every row one height: none moves the rows below
    self.assertTrue(all(v['l2'] <= 20 for v in got.values()), got)               # one line
    self.assertTrue(got['work+counts']['extra'].startswith('12 waiting, 3 unconfirmed'), got)
    self.assertTrue(got['work+counts']['cut'] and all(got['work+counts']['cut']), got)   # cut text keeps its tooltip
    # Opened, the row keeps its details below it.
    c.eval(f"document.querySelector('.agent[data-agent-id=\"{aid}\"] .agent-main').click(), true")
    c.wait_for(f"!!document.querySelector('.agent[data-agent-id=\"{aid}\"] > .agent-details')", timeout=5)
    self.assertEqual(round(c.eval(f"document.querySelector('.agent[data-agent-id=\"{aid}\"] > .agent-row').getBoundingClientRect().height")),
                     heights['idle'])

  def test_quiet_dots_centre_in_tabs_stay_low_in_rows_and_roll_up_on_a_collapsed_project(self):
    c, home = self.c, self.home
    # A fresh project and task chat (the seeded ones carry open question cards, which a quiet dot never sits beside).
    gem = home.ids['gem']
    proj_res = home.owner.call('POST', '/api/v1/projects', {'name': 'Quiet rollup', 'pm_principal_id': gem, 'member_ids': [gem]})['project']
    tc = home.owner.call('POST', f"/api/v1/projects/{proj_res['id']}/tasks", {'title': 'Quiet notes', 'assignee_ids': [gem]})['task']['conversation_id']
    home.owner.call('POST', f'/api/v1/conversations/{tc}/messages', {'body': 'Kick-off for the quiet notes.'})
    for conv in home.owner.call('GET', '/api/v1/conversations')['conversations']:
      if conv.get('last'):
        home.owner.call('POST', f"/api/v1/conversations/{conv['id']}/read", {'last_read_message_id': conv['last']['id']})
    c.eval("setConvTab('group'), true")
    proj = c.eval(f"""new Promise((done) => {{ const t0 = Date.now(); (function wait() {{
      const n = convGroupsNow().groupTree.find((x) => x.project && (x.tasksAll || x.tasks).some((t) => t.id === {tc}));
      if (n && !(n.unread || 0) && !(n.quiet || 0)) {{
        S.view.expandedProjectIds = S.view.expandedProjectIds.filter((id) => id !== n.project.id); renderConvList();
        return done(n.conv.id); }}
      if (Date.now() - t0 > 8000) return done(null); setTimeout(wait, 100); }})(); }})""")
    self.assertTrue(proj)
    # A message in the task chat that mentions no one: the collapsed project rolls the quiet dot up on its toggle.
    home.agents['gem'].call('POST', f'/api/v1/conversations/{tc}/messages', {'body': 'A quiet note on the header list.'})
    proj_row = f'#conv-list .conv-row[data-conv-id="{proj}"]'
    c.wait_for(f"document.querySelector('{proj_row} .conv-expand')?.classList.contains('has-quiet')", timeout=8)
    got = c.eval(f"""(() => {{ const b = document.querySelector('{proj_row} .conv-expand');
      return [b.getAttribute('aria-label').includes('1 new message, none mention you'),
              getComputedStyle(b, '::after').backgroundColor !== 'rgba(0, 0, 0, 0)']; }})()""")
    self.assertEqual(got, [True, True])
    # Opened, the task row shows its own dot (low in the row's meta column) and the toggle stops rolling it up.
    self.c.eval(f"document.querySelector('{proj_row} .conv-expand').click(), true")
    task_dot = f'#conv-list .conv-row[data-conv-id="{tc}"] .conv-meta .quiet-unread-dot'
    c.wait_for(f"!!document.querySelector('{task_dot}') && !document.querySelector('{proj_row} .conv-expand').classList.contains('has-quiet')", timeout=5)
    self.assertIn(c.eval(f"getComputedStyle(document.querySelector('{task_dot}')).alignSelf"), ('flex-end', 'flow-end'))
    # Anywhere else (a tab, a header) the dot is centred on its line.
    off = c.eval("""(() => { const b = document.querySelector('.conv-seg .seg-btn[data-conv-tab="dm"]');
      const d = document.createElement('span'); d.className = 'quiet-unread-dot'; b.append(d);
      const r = d.getBoundingClientRect(), l = b.querySelector('.seg-label').getBoundingClientRect(); d.remove();
      return Math.abs((r.top + r.height / 2) - (l.top + l.height / 2)); })()""")
    self.assertLess(off, 1.01)

if __name__ == '__main__':
  unittest.main()
