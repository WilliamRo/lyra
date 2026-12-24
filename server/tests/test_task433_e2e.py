"""Task #433 Part 2 in real headless Chrome (synthetic fixtures only): widgets that share code.

- "Use in another chat…" for live and static widgets: the chat search, who runs the copy, refusals and rate limits.
- "Update everywhere" reloads copies side by side and keeps each chat's state; "Only here" separates one.
- What someone who can edit only a copy sees, a copy that fell behind, History, and Atrium tiles that share a name.
- Light and dark, 1440x900 and 390x844: 34px faces, 44px targets, no sideways scrolling.
"""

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

import test_task351_e2e as t351  # noqa: E402
import test_task402_e2e as t402  # noqa: E402
from test_task413_e2e import _click_menu_item, _open_more  # noqa: E402

J = json.dumps
SHOTS = os.environ.get('LYRA_433_SHOTS')
LIVE = """<!doctype html><html><head><title>%s</title></head><body><div id="v">v1</div><div id="s">none</div>
<script>LyraWidget.onState((s) => { document.getElementById('s').textContent = JSON.stringify(s.public || {}); });</script></body></html>"""
STATIC = '<!doctype html><html><head><title>Static433</title></head><body><p>v1</p></body></html>'
# Someone who may edit a copy but not the original. Only the Owner and Guests have board sessions, so the page's own
# reads are changed the way the server answers such a person (test_task433_shared_code covers the server side).
COPY_ONLY = """(() => {
  const real = window.fetch;
  window.fetch = async function (input, init) {
    const url = String(typeof input === 'string' ? input : input.url), res = await real.apply(this, arguments);
    if (!/\\/api\\/v1\\/messages\\/\\d+\\/widget$/.test(url) || (init && init.method && init.method !== 'GET') || !res.ok) return res;
    const data = await res.clone().json();
    if (data.shared_code) Object.assign(data.shared_code, { can_update_shared: false, hidden_copies: true, chats: [] });
    return new Response(JSON.stringify(data), { status: 200, headers: { 'Content-Type': 'application/json' } });
  };
  return true;
})()"""


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task433SharedCodeE2E(unittest.TestCase):
  page = t351.Task351E2E.page
  open_conv = t351.Task351E2E.open_conv
  card = t351.Task351E2E.card
  ready = t351.Task351E2E.ready
  clean = t351.Task351E2E.clean

  def setUp(self):
    t351.Task351E2E.setUp(self)
    self.owner = self.home.owner
    self.dario, self.gem = self.home.agents['dario'], self.home.agents['gem']
    self.a = self.conv                                           # a task chat with Dario
    self.lab = self.chat('Lab notes', 'gem')
    self.empty_chat = self.chat('Quiet corner')

  # --- helpers ---------------------------------------------------------------------------------------------------

  def pid(self, handle):
    return self.home.app.db.one('SELECT id FROM principals WHERE handle=?', (handle,))[0]

  def chat(self, name, *handles):
    return self.owner.call('POST', '/api/v1/projects', {
      'name': name, 'member_ids': [self.pid(h) for h in handles]})['project']['conversation_id']

  def widget(self, mode='live', title='Seating', cid=None, by=None, **extra):
    body = {'html': LIVE % title if mode == 'live' else STATIC, 'mode': mode, 'title': title, 'summary': 'Round one', **extra}
    if mode == 'live':
      body.setdefault('public', {'table': 'A'})
    return (by or self.dario).call('POST', f'/api/v1/conversations/{cid or self.a}/widgets', body)['message']['id']

  def link(self, src, cid, by='gem', **extra):
    body = {'link_widget_message_id': src, **extra}
    if by:
      body['controller_principal_id'] = self.pid(by)
    return self.owner.call('POST', f'/api/v1/conversations/{cid}/widgets', body)['message']['id']

  def state(self, mid):
    return self.owner.call('GET', f'/api/v1/messages/{mid}/widget')

  def patch(self, mid, by=None, **data):
    return (by or self.owner).call('PATCH', f'/api/v1/messages/{mid}/widget', {'expected_rev': self.state(mid)['rev'], **data})

  def show(self, c, cid, mid):
    self.open_conv(c, cid)
    c.wait_for(f"!!document.querySelector({J(self.card(mid))} + ' .lw-tool[aria-label=\"More\"]')", timeout=10)
    c.eval(f"document.querySelector({J(self.card(mid))}).scrollIntoView({{ block: 'center' }}); true")
    self.ready(c, mid)

  def menu(self, c, mid, details=False):
    """Open the widget's menu and return the visible labels. A menu reads the sharing again once it is 30 s old."""
    c.eval("""(() => { if (window.__later433) return true; window.__later433 = true; window.__reads433 = 0;
      const now = Date.now.bind(Date), real = window.fetch; let skew = 0;
      Date.now = () => now() + skew; window.__wait433 = () => { skew += 31000; return true; };
      window.fetch = async function (input, init) { const res = await real.apply(this, arguments);
        if (/\\/widget$/.test(String(input && input.url || input)) && !(init && init.method && init.method !== 'GET')) setTimeout(() => { window.__reads433 += 1; }, 30);
        return res; }; return true; })()""")
    before = c.eval('window.__wait433() && window.__reads433')
    _open_more(c, self.card(mid))
    c.wait_for(f'window.__reads433 > {before}', timeout=6)
    if details:
      c.eval("document.querySelector('.lw-menu-details-btn').click(); true")
    return c.eval(f"[...document.querySelectorAll({J(self.card(mid))} + ' .lw-menu [role=menuitem]')]"
                  ".filter((b) => b.getClientRects().length).map((b) => b.textContent.trim())")

  def close_menu(self, c):
    self.key(c, 'Escape', 27)
    self.key(c, 'Escape', 27)
    c.wait_for("!document.querySelector('.lw-menu')", timeout=4)

  def key(self, c, key, vk):
    t402._dispatch_key(c, key, key, vk, 0, None)

  def link_dialog(self, c, mid):
    self.menu(c, mid)
    _click_menu_item(c, self.card(mid), 'Use in another chat…')
    c.wait_for("!!document.querySelector('.lw-link-dlg[open] .lw-link-row')", timeout=8)

  def pick(self, c, cid):
    c.eval(f"document.querySelector('.lw-link-row[data-conv-id=\"{cid}\"]').click(); true")

  def editor(self, c, mid):
    self.menu(c, mid)
    _click_menu_item(c, self.card(mid), 'Edit…')
    c.wait_for("!!document.querySelector('dialog.lw-editor-dlg[open]') && !document.querySelector('.lw-ed-input').disabled", timeout=8)
    c.eval("document.querySelector('[id$=-tab-html]').click(); true")
    c.wait_for("!document.querySelector('[id$=-panel-html]').hidden", timeout=3)

  def type_html(self, c, old, new):
    c.eval(f"""(() => {{ const h = document.querySelector('textarea[id$=-html]'); h.value = h.value.replace({J(old)}, {J(new)});
      h.dispatchEvent(new Event('input', {{ bubbles: true }})); return true; }})()""")

  def save(self, c, expect):
    self.assertEqual(c.eval("(() => { const b = document.querySelector('.lw-ed-save'); return [b.textContent, b.disabled]; })()"), [expect, False])
    c.eval("document.querySelector('.lw-ed-save').click(); true")

  def saved(self, c):
    c.wait_for("!document.querySelector('dialog.lw-editor-dlg')", timeout=8)

  def frame_shows(self, c, title, el, want):
    self.frames_show(c, title, el, [want])

  def frames_show(self, c, title, el, want):
    """Every frame with this <title>. Two board pages share one browser, so frame_eval alone could read the other page's."""
    deadline = time.time() + 10
    sessions = c.__dict__.setdefault('_frames433', {})
    while True:
      got = []
      for t in c.send('Target.getTargets', {}, session=False)['targetInfos']:
        if t['type'] != 'iframe' or 'widget-frame.html' not in t['url']:
          continue
        if t['targetId'] not in sessions:
          sessions[t['targetId']] = c.send('Target.attachToTarget', {'targetId': t['targetId'], 'flatten': True}, session=False)['sessionId']
        r = c._browser.send('Runtime.evaluate', {
          'expression': f"document.title === {J(title)} ? document.getElementById({J(el)})?.textContent : null", 'returnByValue': True},
          session_id=sessions[t['targetId']])
        got.append(r.get('result', {}).get('value'))
      got = sorted(x for x in got if x is not None)
      if got == sorted(want) or time.time() > deadline:
        self.assertEqual(got, sorted(want))
        return
      time.sleep(0.1)

  def shot(self, c, name):
    if SHOTS:
      Path(SHOTS).mkdir(parents=True, exist_ok=True)
      c.screenshot(str(Path(SHOTS) / f'{name}.png'))

  # --- using a widget in another chat ----------------------------------------------------------------------------

  def test_link_a_live_widget_with_the_keyboard(self):
    mid = self.widget()
    c = self.page()
    self.show(c, self.a, mid)
    self.assertIn('Use in another chat…', self.menu(c, mid))
    self.close_menu(c)
    self.link_dialog(c, mid)
    self.assertTrue(c.eval("document.activeElement.matches('.lw-link-q')"))
    ids = c.eval("[...document.querySelectorAll('.lw-link-row')].map((r) => Number(r.dataset.convId))")
    convs = {x['id']: x for x in self.owner.call('GET', '/api/v1/conversations')['conversations']}
    self.assertEqual(set(ids), {i for i, x in convs.items() if i != self.a and not x['read_only']})    # never this chat or a read-only one
    self.assertTrue(any(x['read_only'] for x in convs.values()))

    # No agent in the chat: a live widget has nobody to run it.
    self.pick(c, self.empty_chat)
    self.assertIn('No agent is in this chat', c.eval("document.querySelector('.lw-link-none').textContent"))
    self.assertTrue(c.eval("document.querySelector('.lw-link-go').disabled"))

    c.eval("(() => { const q = document.querySelector('.lw-link-q'); q.focus(); q.value = 'lab'; q.dispatchEvent(new Event('input', { bubbles: true })); return true; })()")
    self.assertEqual(c.eval("[...document.querySelectorAll('.lw-link-row')].map((r) => Number(r.dataset.convId))"), [self.lab])
    self.key(c, 'ArrowDown', 40)
    self.key(c, 'Enter', 13)
    self.assertEqual(c.eval("[...document.querySelectorAll('.lw-link-run option')].map((o) => o.textContent)"), ['Gem'])
    self.assertFalse(c.eval("document.querySelector('.lw-link-go').disabled"))
    c.eval("document.querySelector('.lw-link-title').value = 'Lab seating'; document.querySelector('.lw-link-go').click(); true")
    c.wait_for("!document.querySelector('.lw-link-dlg') && document.body.textContent.includes('Added to Lab notes.')", timeout=8)

    copy = self.state(mid)['shared_code']['chats'][0]['message_id']
    st = self.state(copy)
    self.assertEqual((st['conversation_id'] if 'conversation_id' in st else self.lab, st['title'], st['public'], st['mode']),
                     (self.lab, 'Lab seating', {}, 'live'))
    self.assertEqual(st['bundle_sha256'], self.state(mid)['bundle_sha256'])
    self.assertEqual(self.state(mid)['public'], {'table': 'A'})
    # The menu knows at once, and the dialog marks the chat that has a copy.
    labels = self.menu(c, mid, details=True)
    self.assertIn('Stop sharing this copy', labels)
    self.assertIn('Stop sharing all copies…', labels)
    self.assertNotIn('Sync shared code', labels)
    self.close_menu(c)
    self.link_dialog(c, mid)
    self.assertEqual(c.eval(f"document.querySelector('.lw-link-row[data-conv-id=\"{self.lab}\"] .lw-link-meta').textContent"), 'Project · has a copy')
    self.clean(c)

  def test_link_a_static_widget_and_show_refusals(self):
    mid = self.widget('static', 'Handout')
    c = self.page(theme='dark')
    self.show(c, self.a, mid)
    self.link_dialog(c, mid)
    self.assertFalse(c.eval("document.querySelector('.lw-link-dlg').textContent.includes('empty state')"))
    self.pick(c, self.empty_chat)                                # nobody needs to run a static widget
    self.assertFalse(c.eval("!!document.querySelector('.lw-link-run, .lw-link-none')"))
    c.eval("document.querySelector('.lw-link-go').click(); true")
    c.wait_for("!document.querySelector('.lw-link-dlg')", timeout=8)
    self.assertEqual([x['conversation_id'] for x in self.state(mid)['shared_code']['chats']], [self.empty_chat])

    # Five links a minute: the sixth is refused inside the dialog, which stays open and can be sent again.
    for i in range(4):
      self.link(mid, self.lab, by=None, title=f'Copy {i}')
    self.link_dialog(c, mid)
    self.pick(c, self.lab)
    c.eval("document.querySelector('.lw-link-go').click(); true")
    c.wait_for("!document.querySelector('.lw-link-dlg .lw-dlg-err').hidden", timeout=8)
    self.assertEqual(c.eval("document.querySelector('.lw-link-dlg .lw-dlg-err').textContent"), 'Too many linked widgets. Try again shortly.')
    self.assertFalse(c.eval("document.querySelector('.lw-link-go').disabled"))
    self.clean(c, allow=('429',))

  def test_filtering_away_the_chosen_chat_clears_it(self):
    mid = self.widget()
    beta = self.chat('Beta room', 'claude')
    c = self.page()
    self.show(c, self.a, mid)
    self.link_dialog(c, mid)
    look = lambda: c.eval("""(() => ({ off: document.querySelector('.lw-link-go').disabled, runs: !!document.querySelector('.lw-link-run')?.getClientRects().length,
      picked: [...document.querySelectorAll('.lw-link-row[aria-selected=true]')].map((r) => Number(r.dataset.convId)) }))()""")
    search = lambda text: c.eval(f"(() => {{ const q = document.querySelector('.lw-link-q'); q.value = {J(text)}; q.dispatchEvent(new Event('input', {{ bubbles: true }})); return true; }})()")
    none = {'off': True, 'runs': False, 'picked': []}
    self.pick(c, self.lab)
    self.assertEqual(look(), {'off': False, 'runs': True, 'picked': [self.lab]})
    search('lab')                                                 # still on screen, still chosen
    self.assertEqual(look(), {'off': False, 'runs': True, 'picked': [self.lab]})
    search('beta')
    self.assertEqual(look(), none)
    c.eval("document.querySelector('.lw-link-go').click(); true")
    search('')                                                    # showing it again does not choose it again
    self.assertEqual(look(), none)
    self.pick(c, self.lab)
    search('no such chat')
    self.assertEqual(look(), none)
    self.assertEqual(c.eval("document.querySelector('.lw-link-empty').textContent"), 'No chat matches.')
    self.assertIsNone(self.state(mid)['shared_code'])             # nothing was added on the way
    search('beta')
    self.pick(c, beta)
    self.assertEqual(look(), {'off': False, 'runs': True, 'picked': [beta]})
    c.eval("document.querySelector('.lw-link-go').click(); true")
    c.wait_for("!document.querySelector('.lw-link-dlg')", timeout=8)
    self.assertEqual([x['conversation_id'] for x in self.state(mid)['shared_code']['chats']], [beta])
    self.clean(c)

  def test_the_dialog_closes_with_its_widget_and_a_fresh_menu_reads_nothing(self):
    mid = self.widget()
    c = self.page()
    self.show(c, self.a, mid)
    c.eval("(() => { window.__n = 0; const real = window.fetch; window.fetch = function (input) { if (/\\/widget$/.test(String(input && input.url || input))) window.__n += 1; return real.apply(this, arguments); }; return true; })()")
    _open_more(c, self.card(mid))
    c.eval("new Promise((r) => setTimeout(() => r(true), 400))")
    self.assertEqual(c.eval('window.__n'), 0)
    _click_menu_item(c, self.card(mid), 'Use in another chat…')
    c.wait_for("!!document.querySelector('.lw-link-dlg[open] .lw-link-row')", timeout=8)
    self.assertIn('Lab notes', c.eval("document.querySelector('.lw-link-dlg').textContent"))
    # Losing the widget (its card is torn down) closes the dialog too, before any sign-out.
    c.eval("widgetsUI.dropScope('local'); true")
    c.wait_for("!document.querySelector('.lw-link-dlg')", timeout=4)

  def test_an_ended_widget_is_not_offered_it(self):
    mid = self.widget()
    c = self.page()
    self.show(c, self.a, mid)
    self.patch(mid, by=self.dario, ended=True)
    c.wait_for(f"!!document.querySelector({J(self.card(mid))})?.textContent.includes('nded')", timeout=8)
    _open_more(c, self.card(mid))
    c.eval("new Promise((r) => setTimeout(() => r(true), 500))")
    self.assertNotIn('Use in another chat…', c.eval("document.querySelector('.lw-menu').textContent"))

  # --- one edit, every chat --------------------------------------------------------------------------------------

  def test_update_everywhere_reloads_both_chats_and_keeps_their_state(self):
    mid = self.widget(title='Table A')
    copy = self.link(mid, self.lab, title='Table B')
    self.patch(copy, by=self.gem, public={'table': 'B'})
    left, right = self.page(), self.page(theme='dark')
    self.show(left, self.a, mid)
    self.show(right, self.lab, copy)
    states = ['{"table":"A"}', '{"table":"B"}']
    self.frames_show(left, 'Table A', 's', states)

    self.editor(left, mid)
    self.assertEqual(left.eval("document.querySelector('.lw-ed-shared-what').textContent"), 'Shared codeAlso used in Lab notes.')
    self.assertEqual(left.eval("[...document.querySelectorAll('.lw-ed-scope input')].map((r) => [r.value, r.checked, r.disabled])"),
                     [['shared', True, False], ['this', False, False]])
    self.type_html(left, 'v1', 'v2')
    self.save(left, 'Update everywhere')
    self.saved(left)
    self.frames_show(left, 'Table A', 'v', ['v2', 'v2'])            # both boards, without a reload of either
    self.frames_show(left, 'Table A', 's', states)
    a, b = self.state(mid), self.state(copy)
    self.assertEqual(a['bundle_sha256'], b['bundle_sha256'])
    self.assertEqual((a['title'], a['public'], b['title'], b['public']), ('Table A', {'table': 'A'}, 'Table B', {'table': 'B'}))

    # A state-only save never sends a scope (the server refuses one without HTML).
    self.editor(left, mid)
    left.eval("""(() => { document.querySelector('[id$=-tab-state]').click(); const s = document.querySelector('textarea[id$=-state]');
      s.value = '{"table":"A2"}'; s.dispatchEvent(new Event('input', { bubbles: true })); return true; })()""")
    self.save(left, 'Save')
    self.saved(left)
    self.assertEqual((self.state(mid)['public'], self.state(copy)['public']), ({'table': 'A2'}, {'table': 'B'}))
    self.clean(left)
    self.clean(right)

  def test_only_here_separates_this_copy_and_a_draft_remembers_it(self):
    mid = self.widget()
    copy = self.link(mid, self.lab)
    c = self.page()
    self.show(c, self.a, mid)
    self.editor(c, mid)
    c.eval("document.querySelector('.lw-ed-scope input[value=this]').click(); true")
    self.type_html(c, 'v1', 'mine')
    self.assertEqual(c.eval("document.querySelector('.lw-ed-save').textContent"), 'Save here (stops sharing)')
    # Reload with the draft unsaved: it must not come back aimed at every chat.
    c.eval('location.reload(); true')
    c.wait_for('!!window.S || typeof S !== "undefined" && !!S.board', timeout=12)
    self.show(c, self.a, mid)
    self.editor(c, mid)
    self.assertEqual(c.eval("document.querySelector('.lw-ed-scope input:checked').value"), 'this')
    self.save(c, 'Save here (stops sharing)')
    self.saved(c)
    a, b = self.state(mid), self.state(copy)
    self.assertNotEqual(a['bundle_sha256'], b['bundle_sha256'])
    self.assertIsNone(a['shared_code'])
    self.assertIsNone(b['shared_code'])
    self.assertNotIn('Stop sharing this copy', self.menu(c, mid, details=True))

  def test_code_linked_while_editing_is_not_sent_everywhere_unseen(self):
    mid = self.widget()
    c = self.page()
    self.show(c, self.a, mid)
    self.editor(c, mid)
    self.assertTrue(c.eval("document.querySelector('.lw-ed-shared').hidden"))
    self.type_html(c, 'v1', 'draft')
    copy = self.link(mid, self.lab)                               # sends the original no event
    before = self.state(copy)['bundle_sha256']
    self.save(c, 'Save')
    c.wait_for("!document.querySelector('.lw-ed-shared').hidden && !document.querySelector('.lw-ed-foot .lw-dlg-err').hidden", timeout=6)
    self.assertIn('Code sharing changed while you were editing', c.eval("document.querySelector('.lw-ed-foot .lw-dlg-err').textContent"))
    self.assertEqual(self.state(copy)['bundle_sha256'], before)
    self.save(c, 'Update everywhere')
    self.saved(c)
    self.assertEqual(self.state(copy)['bundle_sha256'], self.state(mid)['bundle_sha256'])
    self.assertNotEqual(self.state(copy)['bundle_sha256'], before)

  def test_a_failed_sharing_check_never_saves(self):
    # The page believes the widget is its own; it was linked meanwhile. If asking fails, the HTML must go nowhere.
    paused = 'Could not check code sharing status. Save paused — try again.'
    for how, reply, message in (
        ('refused', "new Response(JSON.stringify({ error: 'busy', message: 'The server is busy.' }), { status: 503 })", 'The server is busy.'),
        ('bare error', "new Response('', { status: 500 })", paused),
        ('unreadable', "new Response('<html>', { status: 200 })", paused),
        ('no connection', "Promise.reject(new TypeError('Failed to fetch'))", paused)):
      with self.subTest(how=how):
        mid = self.widget(title='Seating ' + how)
        c = self.page()
        self.show(c, self.a, mid)
        self.editor(c, mid)
        self.type_html(c, 'v1', 'draft')
        copy = self.link(mid, self.lab)
        before = (self.state(mid)['rev'], self.state(mid)['bundle_sha256'], self.state(copy)['bundle_sha256'])
        c.eval("""(() => { window.__fail = true; window.__patches = 0; const real = window.fetch;
          window.fetch = function (input, init) { const url = String(input && input.url || input), m = (init && init.method) || 'GET';
            if (/\\/widget$/.test(url)) { if (m === 'PATCH') window.__patches += 1; else if (m === 'GET' && window.__fail) return Promise.resolve().then(() => %s); }
            return real.apply(this, arguments); }; return true; })()""" % reply)
        self.save(c, 'Save')
        c.wait_for("!document.querySelector('.lw-ed-foot .lw-dlg-err').hidden", timeout=6)
        self.assertEqual(c.eval("document.querySelector('.lw-ed-foot .lw-dlg-err').textContent"), message)
        c.eval("new Promise((r) => setTimeout(() => r(true), 300))")
        self.assertEqual(c.eval('window.__patches'), 0)
        self.assertEqual((self.state(mid)['rev'], self.state(mid)['bundle_sha256'], self.state(copy)['bundle_sha256']), before)
        self.assertIn('draft', c.eval("document.querySelector('textarea[id$=-html]').value"))
        # Once the check works again, the owner sees the sharing and still has to choose.
        c.eval('window.__fail = false; true')
        if how == 'no connection':
          self.assertTrue(c.eval("document.querySelector('.lw-ed-save').disabled"))
          c.eval("[...document.querySelectorAll('.lw-ed-banners button')].find((b) => b.textContent === 'Retry editing').click(); true")
          c.wait_for("!document.querySelector('.lw-ed-input').disabled && !document.querySelector('.lw-ed-shared').hidden", timeout=8)
        else:
          self.save(c, 'Save')
          c.wait_for("!document.querySelector('.lw-ed-shared').hidden && !document.querySelector('.lw-ed-input').disabled", timeout=6)
        self.assertEqual(c.eval('window.__patches'), 0)
        c.eval("document.querySelector('.lw-ed-scope input[value=this]').click(); true")
        self.save(c, 'Save here (stops sharing)')
        self.saved(c)
        self.assertEqual(c.eval('window.__patches'), 1)
        self.assertEqual(self.state(copy)['bundle_sha256'], before[2])
        self.assertNotEqual(self.state(mid)['bundle_sha256'], before[1])

  def test_stop_sharing_from_the_menu_and_the_editor(self):
    mid = self.widget()
    copies = [self.link(mid, self.lab), self.link(mid, self.chat('Third room', 'gem'))]
    c = self.page()
    self.show(c, self.a, mid)
    self.editor(c, mid)
    self.assertEqual(c.eval("document.querySelector('.lw-ed-shared-what span').textContent"), 'Also used in Lab notes and Third room.')
    c.eval("document.querySelector('[data-ed-act=detach_all]').click(); true")
    c.wait_for("!!document.querySelector('.lw-stopall-dlg[open]')", timeout=4)
    self.assertNotIn('can’t read', c.eval("document.querySelector('.lw-share-note').textContent"))
    c.eval("[...document.querySelectorAll('.lw-stopall-dlg button')].find((b) => b.textContent === 'Cancel').click(); true")
    c.wait_for("!document.querySelector('.lw-stopall-dlg')", timeout=4)         # or the next lines find its closed button
    self.assertIsNotNone(self.state(mid)['shared_code'])
    c.eval("document.querySelector('[data-ed-act=detach_all]').click(); true")
    c.wait_for("!!document.querySelector('.lw-stopall-go')", timeout=4)
    c.eval("document.querySelector('.lw-stopall-go').click(); true")
    c.wait_for("document.querySelector('.lw-ed-shared').hidden", timeout=6)
    for m in (mid, *copies):
      self.assertIsNone(self.state(m)['shared_code'])
    c.eval("[...document.querySelectorAll('.lw-ed-foot button')].find((b) => b.textContent === 'Cancel').click(); true")
    self.saved(c)

    again = self.link(mid, self.lab)
    self.menu(c, mid, details=True)
    _click_menu_item(c, self.card(mid), 'Stop sharing this copy')
    c.wait_for("!!document.querySelector('.lw-stopall-go')", timeout=4)       # Task #455: this asks first too
    c.eval("document.querySelector('.lw-stopall-go').click(); true")
    c.wait_for("document.body.textContent.includes('This copy no longer shares its code.')", timeout=6)
    self.assertIsNone(self.state(mid)['shared_code'])
    self.assertIsNone(self.state(again)['shared_code'])
    self.clean(c)

  def test_someone_who_can_edit_only_a_copy(self):
    mid = self.widget()
    copy = self.link(mid, self.lab)
    c = self.page()
    self.assertTrue(c.eval(COPY_ONLY))
    self.show(c, self.lab, copy)
    labels = self.menu(c, copy, details=True)
    self.assertNotIn('Use in another chat…', labels)
    self.assertNotIn('Stop sharing all copies…', labels)
    self.assertIn('Stop sharing this copy', labels)
    self.close_menu(c)
    self.editor(c, copy)
    # Other chats exist, but not how many or which.
    self.assertEqual(c.eval("document.querySelector('.lw-ed-shared-what span').textContent"), 'Also used in other chats.')
    self.assertFalse(c.eval("!!document.querySelector('.lw-ed-scope, [data-ed-act=detach_all]')"))
    self.assertIn('Only people who can edit the original', c.eval("document.querySelector('.lw-ed-shared .lw-ed-help').textContent"))
    self.type_html(c, 'v1', 'local')
    self.save(c, 'Save here (stops sharing)')
    self.saved(c)
    self.assertNotEqual(self.state(copy)['bundle_sha256'], self.state(mid)['bundle_sha256'])

  # --- a copy that fell behind, and History ----------------------------------------------------------------------

  def test_reopened_copy_is_behind_until_it_syncs(self):
    mid = self.widget()
    copy = self.link(mid, self.lab)
    self.patch(copy, by=self.gem, ended=True)
    self.patch(mid, html=(LIVE % 'Seating').replace('v1', 'v2'), code_scope='shared')
    self.gem.call('POST', f'/api/v1/messages/{copy}/widget/reopen', {'expected_rev': self.state(copy)['rev'], 'reset_public': False})
    self.assertTrue(self.state(copy)['shared_code']['behind'])
    c = self.page()
    self.show(c, self.lab, copy)
    labels = self.menu(c, copy)
    self.assertIn('Sync shared code', labels)
    self.assertNotIn('Use in another chat…', labels)
    self.close_menu(c)

    self.editor(c, copy)
    self.assertEqual(c.eval("[...document.querySelectorAll('.lw-ed-scope input')].map((r) => [r.value, r.checked, r.disabled])"),
                     [['shared', False, True], ['this', False, False]])
    self.type_html(c, 'v1', 'x1')
    self.assertTrue(c.eval("document.querySelector('.lw-ed-save').disabled"))              # neither sync nor "Only here" chosen
    c.eval("document.querySelector('.lw-ed-scope input[value=this]').click(); true")
    self.assertEqual(c.eval("(() => { const b = document.querySelector('.lw-ed-save'); return [b.textContent, b.disabled]; })()"),
                     ['Save here (stops sharing)', False])
    self.type_html(c, 'x1', 'v1')
    c.eval("document.querySelector('[data-ed-act=sync]').click(); true")
    c.wait_for("!document.querySelector('[data-ed-act=sync]') && document.querySelector('textarea[id$=-html]').value.includes('>v2<')", timeout=8)
    self.assertFalse(c.eval("document.querySelector('.lw-ed-scope input[value=shared]').disabled"))
    self.assertFalse(c.eval("[...document.querySelectorAll('.lw-ed-banners .lw-ed-banner')].some((b) => /Changed/.test(b.textContent))"))
    c.eval("document.querySelector('.lw-ed-scope input[value=shared]').click(); true")
    self.type_html(c, 'v2', 'v3')                                  # still holds the edit lock
    self.save(c, 'Update everywhere')
    self.saved(c)
    self.assertEqual(self.state(copy)['bundle_sha256'], self.state(mid)['bundle_sha256'])
    self.clean(c)

  def test_sync_from_the_menu_reloads_the_frame(self):
    mid = self.widget()
    copy = self.link(mid, self.lab)
    self.patch(copy, by=self.gem, ended=True)
    self.patch(mid, html=(LIVE % 'Seating').replace('v1', 'v2'), code_scope='shared')
    self.gem.call('POST', f'/api/v1/messages/{copy}/widget/reopen', {'expected_rev': self.state(copy)['rev'], 'reset_public': False})
    c = self.page(theme='dark')
    self.show(c, self.lab, copy)
    self.frame_shows(c, 'Seating', 'v', 'v1')
    self.menu(c, copy)
    _click_menu_item(c, self.card(copy), 'Sync shared code')
    c.wait_for("document.body.textContent.includes('Shared code synced.')", timeout=6)
    self.frame_shows(c, 'Seating', 'v', 'v2')
    self.assertNotIn('Sync shared code', self.menu(c, copy))
    self.clean(c)

  def history(self, c, mid):
    self.menu(c, mid, details=True)
    _click_menu_item(c, self.card(mid), 'History')
    c.wait_for("document.querySelectorAll('.lw-hist-code li').length > 0", timeout=8)
    return c.eval("[...document.querySelectorAll('.lw-hist-code li')].map((li) => [li.querySelector('.lw-hist-who').textContent, li.querySelector('.lw-hist-kind')?.textContent ?? null])")

  def test_history_names_only_people_in_the_chat(self):
    # Dario edits the original from outside Gem's chat, so that chat hears only that its code changed.
    mid = self.widget()
    copy = self.dario_link(mid)
    self.home.app.db.conn.execute('DELETE FROM conversation_members WHERE conversation_id=? AND principal_id=?', (self.lab, self.dario.pid))
    self.home.app.db.conn.commit()
    self.dario.call('PATCH', f'/api/v1/messages/{mid}/widget', {
      'expected_rev': self.state(mid)['rev'], 'html': (LIVE % 'Seating').replace('v1', 'v2'), 'code_scope': 'shared'})
    events = self.owner.call('GET', f'/api/v1/messages/{copy}/widget/audit')['code_events']
    self.assertEqual([(e['event_kind'], e['actor']) for e in events], [('update', None), ('link', None)])
    c = self.page()
    self.show(c, self.lab, copy)
    self.assertEqual(self.history(c, copy), [['Code updated from the original', None], ['Linked shared code', None]])
    # An open History follows the next change.
    self.patch(mid, html=(LIVE % 'Seating').replace('v1', 'v3'), code_scope='shared')
    c.wait_for("document.querySelectorAll('.lw-hist-code li').length === 3", timeout=8)
    self.assertEqual(c.eval("(() => { const li = document.querySelector('.lw-hist-code li'); return [li.querySelector('.lw-hist-who').textContent, li.querySelector('.lw-hist-kind').textContent]; })()"),
                     ['Owner', 'Code updated'])
    c.eval("[...document.querySelectorAll('dialog.lw-dlg .lw-dlg-foot button')].find((b) => b.textContent === 'Close').click(); true")
    self.owner.call('POST', f'/api/v1/messages/{copy}/widget/code', {'op': 'detach'})
    got = self.history(c, copy)
    self.assertEqual(got[0], ['Owner', 'Stopped sharing code'])
    self.assertNotIn('Dario', json.dumps(got))
    c.eval("[...document.querySelectorAll('dialog.lw-dlg .lw-dlg-foot button')].find((b) => b.textContent === 'Close').click(); true")
    self.show(c, self.a, mid)
    self.assertEqual(self.history(c, mid), [['Owner', 'Updated code in every copy'], ['Dario', 'Updated code in every copy'], ['Dario', 'Linked shared code']])
    self.clean(c)

  def dario_link(self, mid):
    with self.home.app.db.tx() as cx:
      cx.execute('INSERT OR IGNORE INTO conversation_members(conversation_id, principal_id) VALUES (?, ?)', (self.lab, self.dario.pid))
    return self.dario.call('POST', f'/api/v1/conversations/{self.lab}/widgets', {
      'link_widget_message_id': mid, 'controller_principal_id': self.gem.pid})['message']['id']

  # --- Atrium ----------------------------------------------------------------------------------------------------

  def test_atrium_tiles_with_the_same_name_say_which_chat(self):
    mid = self.widget(title='Seating')
    copy = self.link(mid, self.lab)
    other = self.widget('static', 'Agenda')
    twin = self.widget('static', 'Agenda')                          # same name, same chat: nothing to tell apart
    pin = lambda m, label, folder=None: {'op': 'pin', 'widget_message_id': m, 'label': label, 'icon_ref': 'auto', 'folder_id': folder, 'before': None}
    rev = self.owner.call('GET', '/api/v1/atrium')['rev']
    self.owner.call('POST', '/api/v1/atrium/ops', {'expected_rev': rev, 'ops': [
      pin(mid, 'Seating'), {'op': 'folder_create', 'name': 'Tables', 'before': None, 'temp_id': 't'}, pin(copy, ' seating ', 't'),
      pin(other, 'Agenda'), pin(twin, 'Agenda')]})
    names = {x['id']: x['title'] for x in self.owner.call('GET', '/api/v1/conversations')['conversations']}
    c = self.page()
    want = f'Seating · {names[self.a]}'
    c.wait_for(f"document.querySelector('#atrium-bar [data-at-mid=\"{mid}\"]')?.dataset.tip === {J(want)}", timeout=10)
    tip = lambda m: c.eval(f"(() => {{ const b = document.querySelector('[data-at-mid=\"{m}\"]'); return [b.dataset.tip, b.getAttribute('aria-label')]; }})()")
    self.assertEqual(tip(mid), [want, want])
    self.assertEqual((tip(other)[0], tip(twin)[0]), ('Agenda', 'Agenda'))
    c.eval("document.querySelector('#atrium-bar [data-at-folder]').click(); true")
    c.wait_for(f"!!document.querySelector('.atrium-pop [data-at-mid=\"{copy}\"]')", timeout=5)
    got = tip(copy)
    self.assertEqual((got[0].strip().lower(), got[0]), ('seating · lab notes', got[1]))
    # Each tile opens its own chat's copy.
    c.eval(f"document.querySelector('.atrium-pop [data-at-mid=\"{copy}\"]').click(); true")
    c.wait_for(f"!!widgetsUI?.getRuntime({copy})", timeout=8)
    self.assertFalse(c.eval(f'!!widgetsUI.getRuntime({mid})'))
    # A chat missing from the viewer's own list is never named.
    c.eval("""(() => { const real = window.fetch; window.fetch = async function (input) { const res = await real.apply(this, arguments);
      if (!String(input && input.url || input).endsWith('/api/v1/conversations')) return res;
      const d = await res.clone().json(); d.conversations = d.conversations.filter((x) => x.id !== %d);
      return new Response(JSON.stringify(d), { status: 200, headers: { 'Content-Type': 'application/json' } }); };
      atriumUI.on('reset'); atriumUI.fetchLayout(); return true; })()""" % self.a)
    c.wait_for(f"document.querySelector('#atrium-bar [data-at-mid=\"{mid}\"]')?.dataset.tip === 'Seating'", timeout=8)
    c.eval("new Promise((r) => setTimeout(() => r(true), 400))")
    self.assertEqual(tip(mid)[0], 'Seating')
    # The rule itself: trimmed, any case, different chats only.
    self.assertEqual(c.eval("""[...LyraAtrium.duplicateLabels([{ label: 'Plan', convId: 1 }, { label: ' PLAN', convId: 2 },
      { label: 'Solo', convId: 1 }, { label: 'Same', convId: 3 }, { label: 'Same', convId: 3 }, { label: '', convId: 1 }, { label: '', convId: 2 }])]"""), ['plan'])
    self.clean(c)

  # --- sizes and themes ------------------------------------------------------------------------------------------

  FACES = """(() => {
    const seen = (e) => e.getClientRects().length > 0;
    const root = document.querySelector('dialog[open]') || document.querySelector('.lw-menu');
    const boxes = [...root.querySelectorAll('button, .lw-link-row, .lw-ed-scope-opt, input:not([type=radio]), .select-trigger')].filter(seen)
      .map((e) => { const r = e.getBoundingClientRect(); return { n: (e.textContent || e.className).trim().slice(0, 30), w: r.width, h: r.height }; });
    const faces = [...root.querySelectorAll('.lw-dlg-foot button, .lw-ed-shared .lw-ed-banner-acts button')].filter(seen)
      .map((e) => [e.textContent, Math.round(parseFloat(getComputedStyle(e, '::before').height) || 0)]);
    return { small: boxes.filter((b) => b.h < 43.5 || b.w < 43.5).map((b) => [b.n, Math.round(b.w), Math.round(b.h)]), faces,
      wide: document.documentElement.scrollWidth > innerWidth || (root.matches('dialog') && [root, ...root.querySelectorAll('.lw-dlg-body, .lw-link-list')].some((e) => e.scrollWidth > e.clientWidth + 1)),
      inside: (() => { const r = root.getBoundingClientRect(); return r.left >= -0.5 && r.right <= innerWidth + 0.5 && r.bottom <= innerHeight + 0.5; })() };
  })()"""

  def test_light_dark_desktop_and_phone(self):
    mid = self.widget(title='Seating plan for the spring reading group')
    self.link(mid, self.lab)
    self.link(mid, self.chat('A very long project name that has to wrap or be cut on a phone screen', 'gem'))
    for width, height, theme in ((1440, 900, 'light'), (1440, 900, 'dark'), (390, 844, 'light'), (390, 844, 'dark')):
      with self.subTest(width=width, theme=theme):
        c = self.page(width, height, theme)
        if width < 640:
          c.send('Emulation.setTouchEmulationEnabled', {'enabled': True, 'maxTouchPoints': 5})
        self.show(c, self.a, mid)
        looks = {}
        self.menu(c, mid, details=True)
        looks['menu'] = c.eval(self.FACES)
        self.shot(c, f'{theme}-{width}-menu')
        self.close_menu(c)
        self.link_dialog(c, mid)
        self.pick(c, self.lab)
        c.eval("new Promise((r) => setTimeout(() => r(true), 150))")
        looks['link'] = c.eval(self.FACES)
        self.shot(c, f'{theme}-{width}-link')
        c.eval("[...document.querySelectorAll('.lw-link-dlg button')].find((b) => b.textContent === 'Cancel').click(); true")
        self.editor(c, mid)
        self.type_html(c, 'v1', 'v9')
        looks['editor'] = c.eval(self.FACES)
        self.shot(c, f'{theme}-{width}-editor')
        for name, look in looks.items():
          self.assertFalse(look['wide'], (name, look))
          self.assertTrue(look['inside'], (name, look))
          if width < 640:
            self.assertEqual(look['small'], [], name)
            self.assertTrue(all(h == 34 for _, h in look['faces']), (name, look['faces']))
        # Leave nothing behind for the next pass: the draft goes with it.
        c.eval("[...document.querySelectorAll('.lw-ed-foot button')].find((b) => b.textContent === 'Cancel').click(); document.querySelector('.lw-ed-discard:not([data-ed-act])').click(); true")
        self.saved(c)
        self.clean(c)


if __name__ == '__main__':
  unittest.main()
