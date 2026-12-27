"""Chrome E2E tests for Task #455 (UI polish batch).

  - Comments on a joined org's floating widget while another chat, or none, is open: they are read, written and named by
    that org only, stay in that widget's chat, and their window closes with the widget
  - Phone Atrium: tiles that share a name say where they come from; a unique name keeps its single line
  - Senate and Guests navigation: 44 px targets on tablets and phones, desktop sizes unchanged
  - Guests access picker: a task title takes two lines beside its controls before it is cut
  - Stop sharing asks first, for one copy as well as for all of them
"""

import json
import os
from pathlib import Path
import sys
import unittest

TESTS = Path(__file__).resolve().parent
for _p in (TESTS.parent, TESTS, TESTS / 'js'):
  if str(_p) not in sys.path:
    sys.path.insert(0, str(_p))

import test_board_e2e as board  # noqa: E402
import test_task323_e2e as t323  # noqa: E402
import test_task371_e2e as t371  # noqa: E402
import test_task401_part2_e2e as t401  # noqa: E402
import test_task433_e2e as t433  # noqa: E402
import test_task445_e2e as t445  # noqa: E402
from cdp import CHROME_REQUIRED, Chrome, find_chrome  # noqa: E402
from test_task424_e2e import _eval_in_widget_frame, _select_in_frame, _set_textarea  # noqa: E402

J = json.dumps
BROWSER = unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
SHOTS = os.environ.get('LYRA_SHOTS')
PAGE = '<!doctype html><html><body><p>The agreed phrase is here.</p></body></html>'
WIN = '.float-shell'

# The tap area of every visible control under a root: how far a tap still reaches the control from its centre.
TARGETS = """((rootSel) => {
  const small = [];
  for (const e of document.querySelector(rootSel).querySelectorAll('button, a[href], input, select, textarea')) {
    const cs = getComputedStyle(e);
    if (cs.visibility === 'hidden' || cs.opacity === '0' || e.closest('[aria-hidden=true], [inert], svg') || !e.getClientRects().length) continue;
    e.scrollIntoView({ block: 'center', inline: 'center' });
    const box = (/checkbox|radio/.test(e.type) && e.closest('label')) || e, r = box.getBoundingClientRect();
    if (r.width < 2 || r.height < 2) continue;
    const x = r.x + r.width / 2, y = r.y + r.height / 2;
    const hit = (px, py) => { const t = document.elementFromPoint(px, py); return !!t && box.contains(t); };
    const reach = (dx, dy) => { let n = 0; while (n < 23 && hit(x + dx * n, y + dy * n)) n++; return n; };
    const w = reach(-1, 0) + reach(1, 0) - 1, h = reach(0, -1) + reach(0, 1) - 1;
    if (w < 43 || h < 43) small.push([e.id || e.className, (e.getAttribute('aria-label') || e.textContent).trim().slice(0, 30), w, h]);
  }
  return small;
})"""


# Resolves once a control has been the same node in the same place for twelve frames: the bar draws again while a page starts.
STILL = """((sel) => new Promise((done, fail) => {
  const end = performance.now() + 12000; let node = null, at = '', same = 0;
  const step = () => { const e = document.querySelector(sel), r = e && e.getBoundingClientRect(), now = r ? [r.x, r.y, r.width, r.height].join() : '';
    same = e && r.width && e === node && now === at ? same + 1 : 0; node = e; at = now;
    if (same >= 12) done(true); else if (performance.now() > end) fail(new Error('never came to rest: ' + sel)); else requestAnimationFrame(step); };
  requestAnimationFrame(step); }))"""


def shot(c, name):
  if SHOTS:
    c.screenshot(os.path.join(SHOTS, name + '.png'))


class JoinedOrgs:
  """Home with two joined orgs, from Task #401."""
  _base = t401.Task401Part2E2E
  for _n in ('board_click', 'board_point', '_click_and_wait_reload', '_start_tls_server', '_stop_server', '_setup_partner_org',
             '_login_chrome_owner', 'orgs', 'open_thread', 'key', 'open_page', 'post_widget', 'ensure_home_conv', 'clean_console'):
    locals()[_n] = t401.Task401Part2E2E.__dict__[_n]
  del _n

  @classmethod
  def setUpClass(cls):
    cls._base.setUpClass()
    cls.openssl = cls._base.openssl

  def tap(self, c, sel):
    c.eval(f'{STILL}({J(sel)})')
    self.board_click(c, sel)



# === 1. Joined-org widgets ===
@BROWSER
class JoinedWidgetComments(JoinedOrgs, unittest.TestCase):
  def seed(self, name):
    """Home joined two orgs; a widget of the first is pinned, and the second has a widget with the same number."""
    o = self.o = self.orgs(name, second=True)
    self.home, self.partner, self.second = o['home'], o['partner'], o['second']
    self.org1, self.cid = o['partner_org'], self.partner['e_proj']['conversation_id']
    self.task_cid = self.partner['e_task']['conversation_id']
    self.h_cid = self.ensure_home_conv(o['h_owner'])
    mine = lambda: self.post_widget(self.partner['e_agent'], self.cid, 'Route plan', html=PAGE)
    theirs = lambda: self.post_widget(self.second['e_agent'], self.second['e_proj']['conversation_id'], 'Route plan', html=PAGE)
    a, b = mine(), theirs()
    for _ in range(30):
      if a == b:
        break
      a, b = (mine(), b) if a < b else (a, theirs())
    self.assertEqual(a, b)
    self.mid = a
    _, lay = o['h_owner'].call('GET', '/api/v1/atrium')
    st, lay = o['h_owner'].call('POST', '/api/v1/atrium/ops', {'expected_rev': lay['rev'], 'ops': [
      {'op': 'remote_pin', 'saved_guest_org_id': self.org1, 'remote_conv_id': self.cid, 'remote_message_id': self.mid,
       'cached_title': 'Route plan', 'label': None, 'icon_ref': 'glyph:doc:slate', 'folder_id': None, 'before': None}]})
    self.assertEqual(st, 200, lay)
    self.item = lay['remote_items'][0]['id']
    self.card = f'.lw-card[data-lw-scope="org:{self.org1}"][data-widget-mid="{self.mid}"]'

  def launch(self, c, phone=False):
    if phone:
      self.tap(c, '#atrium-bar .atrium-cell')
    cell = f'[data-at-remote-item="{self.item}"]'
    c.wait_for(f"!!document.querySelector('{cell}') && document.querySelector('{cell}').dataset.orgState === 'connected'", timeout=15)
    self.tap(c, cell)
    c.wait_for(f"document.querySelector({J(self.card)})?.dataset.state === 'trust'", timeout=12)
    self.tap(c, self.card + ' .lw-run')
    c.wait_for(f"document.querySelector({J(self.card)})?.dataset.state === 'ready'", timeout=12)

  def comment(self, c, words='agreed phrase'):
    c.wait_for(f"(() => {{ const w = document.querySelector({J(self.card)})?._lw; return !!w && w.env.canComment && !!w.port; }})()", timeout=8)
    _select_in_frame(c, self.mid, words)
    c.wait_for('!!document.querySelector(".lw-sel-btn:popover-open")', timeout=6)
    self.board_click(c, '.lw-sel-btn')

  def threads(self, org=None, mid=None):
    return [dict(r) for r in (org or self.partner)['ext']['app'].db.all(
      'SELECT t.id, t.quote_text, m.sender_id, m.body FROM comment_threads t JOIN messages m ON m.comment_thread_id=t.id '
      'WHERE t.parent_message_id=? ORDER BY m.id', (mid or self.mid,))]

  def comment_calls(self, srv):
    with srv['lock']:
      return [(m, p) for m, p in srv['records'] if p.startswith('/api/') and '/comment' in p]

  def test_01_comments_stay_in_the_widgets_own_org_and_chat(self):
    self.seed('float')
    guest = self.partner['guest_pid']
    c = self.open_page(self.home['base'], theme='light')
    c.eval(f'openConv({self.h_cid}); true')
    c.wait_for(f'S.conv?.id === {self.h_cid}', timeout=8)
    self.launch(c)
    self.comment(c)
    # i. A draft with the quote. Its people are that org's: nobody from Home is offered.
    c.wait_for(f'!!document.querySelector("{WIN} .comment-draft-input")', timeout=8)
    self.assertEqual(c.eval(f'document.querySelector("{WIN} .comment-quote-text").textContent.trim()'), 'agreed phrase')
    _set_textarea(c, WIN + ' .comment-draft-input', 'Is this route final?')
    self.board_click(c, WIN + ' .comment-send-btn')
    c.wait_for(f"!!document.querySelector('{WIN} .comment-card')?.textContent.includes('Is this route final?')", timeout=10)
    made = self.threads()
    self.assertEqual([(t['quote_text'], t['sender_id'], t['body']) for t in made], [('agreed phrase', guest, 'Is this route final?')])
    tid = made[0]['id']
    # ii. A reply over there appears here at once, under its author's name; an answer goes back to the same thread.
    self.partner['e_agent'].call('POST', f'/api/v1/comments/{tid}/messages', {'body': 'Yes, it is final.'})
    c.wait_for(f"document.querySelector('{WIN} .comment-card')?.textContent.includes('Yes, it is final.')", timeout=10)
    text = c.eval(f"document.querySelector('{WIN} .comment-card').textContent")
    self.assertIn('RelayBot', text)
    shot(c, 'joined_float_light')
    _set_textarea(c, WIN + ' .comment-card textarea', 'Thanks, then I book it.')
    c.eval(f"document.querySelector('{WIN} .comment-card textarea').closest('form, .comment-composer, .comment-card').querySelector('.comment-send-btn, .comment-reply-send, button[type=submit]').click(); true")
    c.wait_for(f"document.querySelector('{WIN} .comment-card')?.textContent.includes('Thanks, then I book it.')", timeout=10)
    self.assertEqual([t['body'] for t in self.threads()], ['Is this route final?', 'Yes, it is final.', 'Thanks, then I book it.'])
    # iii. The card counts it, and opens the same thread again.
    self.board_click(c, WIN + ' .float-close')
    c.wait_for(f"!document.querySelector('{WIN} .comment-card')", timeout=5)
    c.wait_for(f"(() => {{ const w = document.querySelector({J(self.card)})._lw; return (w.commentThreads || []).length === 1; }})()", timeout=8)
    # iv. Home and the other org were never asked about a comment.
    self.assertEqual(self.comment_calls(self.home), [])
    self.assertEqual(self.comment_calls(self.second['ext']), [])
    self.assertEqual(self.threads(self.second), [])
    self.assertEqual(c.eval(f'S.conv?.id'), self.h_cid)
    # v. The widget's window goes with the widget, and a new draft is not left behind.
    self.comment(c)
    c.wait_for(f'!!document.querySelector("{WIN} .comment-draft-input")', timeout=8)
    c.eval(f"widgetsUI.closeRuntime(document.querySelector({J(self.card)})._lw.key); true")
    c.wait_for(f"!document.querySelector({J(self.card)}) && !document.querySelector('.comment-panel')", timeout=8)
    self.clean_console(c)

  def test_02_no_other_chat_or_org_can_be_reached(self):
    self.seed('scope')
    owner = self.partner['e_owner']
    note = owner.call('POST', f'/api/v1/conversations/{self.task_cid}/messages', {'body': 'A note in the task chat.'})[1]['message']['id']
    other = owner.call('POST', f'/api/v1/messages/{note}/comments', {'quote_text': 'task chat', 'body': 'Elsewhere'})[1]['thread']['id']
    own = owner.call('POST', f'/api/v1/messages/{self.mid}/comments', {'quote_text': 'agreed phrase', 'body': 'Here'})[1]['thread']['id']
    c = self.open_page(self.home['base'])
    self.launch(c)
    start = len(self.comment_calls(self.partner['ext']))
    ask = """(async (method, path, body) => { const w = document.querySelector(%s)._lw;
      window.__ui ||= w.env.getCommentsUI(); return w.env.api(method, path, body).then(() => 'ok', (e) => e.message || 'refused'); })""" % J(self.card)
    call = lambda method, path, body=None: c.eval(f'{ask}({J(method)}, {J(path)}, {J(body)})')
    self.assertEqual(call('GET', f'/api/v1/conversations/{self.cid}/messages?around={self.mid}&limit=1'), 'ok')
    # The widget's own bridge still cannot write, page through the chat, or read another one.
    for method, path in (('GET', f'/api/v1/conversations/{self.task_cid}/messages?around={note}&limit=1'),
                         ('GET', f'/api/v1/conversations/{self.cid}/messages?around={self.mid}&limit=50'),
                         ('GET', f'/api/v1/conversations/{self.cid}/messages'),
                         ('GET', f'/api/v1/comments/{own}'), ('POST', f'/api/v1/comments/{other}/messages'),
                         ('POST', f'/api/v1/messages/{note}/comments'), ('POST', f'/api/v1/conversations/{self.cid}/messages')):
      self.assertNotEqual(call(method, path, {'body': 'x', 'quote_text': 'task chat'} if method == 'POST' else None), 'ok', (method, path))
    self.assertEqual(len(self.comment_calls(self.partner['ext'])), start)
    # Its comment window opens a thread of this chat, and shows nothing of one from another chat.
    show = """(async (id) => { const w = document.querySelector(%s)._lw;
      await w.env.getCommentsUI().openList({ id: w.mid, conversation_id: %d }, [{ id, conversation_id: %d, parent_message_id: w.mid }], w.moreBtn, null); return true; })"""
    show %= (J(self.card), self.cid, self.cid)
    c.eval('ensureComments().then(() => true)')
    c.eval(f'{show}({other})')
    c.wait_for("!!document.querySelector('.comment-panel')", timeout=6)
    c.wait_for("/another chat|Could not|Retry/.test(document.querySelector('.comment-panel').textContent)", timeout=8)
    self.assertNotIn('Elsewhere', c.eval("document.querySelector('.comment-panel').textContent"))
    self.assertEqual([t['body'] for t in self.threads(mid=note)], ['Elsewhere'])
    self.clean_console(c)

  def test_03_phone_full_view_in_the_dark(self):
    self.seed('phone')
    c = self.open_page(self.home['base'], 390, 844, theme='dark')
    self.launch(c, phone=True)
    pill = "(() => { const p = document.getElementById('comment-pill'); return !!p && !p.hidden && p.matches(':popover-open') && p.getBoundingClientRect().width > 0; })()"
    # The joined widget owns the pill even though its chat is not the active Home chat.
    _select_in_frame(c, self.mid, 'agreed phrase')
    c.wait_for(pill, timeout=8)
    _eval_in_widget_frame(c, self.mid, 'getSelection().removeAllRanges(); true')
    c.wait_for("$('comment-pill').hidden && !$('comment-pill').dataset.widgetPill && "
               "!$('comment-pill').matches(':popover-open')", timeout=1)
    # The button over Full View leaves with it, and is there again for the next selection.
    _select_in_frame(c, self.mid, 'agreed phrase')
    c.wait_for(pill, timeout=8)
    c.eval(f"document.querySelector({J(self.card)} + ' .lw-tool[aria-label=\"Minimize widget\"]').click(); true")
    c.wait_for(f"document.querySelector({J(self.card)})._lw.minimized && document.getElementById('comment-pill').hidden", timeout=5)
    c.eval(f"widgetsUI.restoreRuntime(document.querySelector({J(self.card)})._lw.key, {{ focus: true }}); true")
    c.wait_for(f"document.querySelector({J(self.card)}).matches('.is-expanded') && !document.querySelector({J(self.card)})._lw.minimized", timeout=5)
    _select_in_frame(c, self.mid, 'agreed phrase')
    c.wait_for(pill, timeout=8)
    c.tap(*self.board_point(c, '#comment-pill'))
    c.wait_for('!!document.querySelector("#comment-sheet[open]")', timeout=8)
    _set_textarea(c, '#comment-sheet-body', 'From the phone')
    shot(c, 'joined_phone_dark')
    c.eval('document.getElementById("comment-sheet-send").click(); true')
    c.wait_for("document.querySelector('.float-shell .comment-messages')?.textContent.includes('From the phone')", timeout=10)
    self.assertEqual([t['body'] for t in self.threads()], ['From the phone'])
    self.assertEqual(self.comment_calls(self.home), [])
    self.clean_console(c)


# === 2. Phone Atrium: tiles that share a name ===
@BROWSER
class PhoneAtriumNames(JoinedOrgs, unittest.TestCase):
  TILES = """[...document.querySelectorAll('.atrium-pop.is-sheet .atrium-grid-cell')].filter((b) => !b.matches('[data-at-folder]')).map((b) => {
    const t = b.querySelector('.atrium-grid-label'), s = b.querySelector('.atrium-grid-source'), r = b.getBoundingClientRect(), box = (e) => e.getBoundingClientRect();
    return { id: b.dataset.atMid || (b.dataset.atRemoteItem ? 'org' + b.dataset.atRemoteItem : 'running'), name: t.textContent, from: s ? s.textContent : null, says: b.getAttribute('aria-label'),
      lines: Math.round(box(t).height / parseFloat(getComputedStyle(t).lineHeight)), under: s ? box(s).top - box(t).bottom : 0, sLines: s ? Math.round(box(s).height / parseFloat(getComputedStyle(s).lineHeight)) : 0,
      inside: r.left >= 0 && r.right <= innerWidth && (!s || (box(s).left >= r.left - .5 && box(s).right <= r.right + .5 && box(s).bottom <= r.bottom + .5)) }; })"""

  def seed(self, loose=False):
    """Pins: Route plan in two chats and two joined orgs, two Agendas in one chat, and one Seating. loose: one Agenda is a
    second Seating instead, not pinned (an owner may add five widgets a minute)."""
    o = self.orgs('names', second=True)
    self.home, owner = o['home'], o['h_owner']
    self.lab = self.ensure_home_conv(owner)
    self.long = owner.call('POST', '/api/v1/projects', {'name': 'Spring reading group for new postgraduate students'})[1]['project']['conversation_id']
    w = lambda cid, title: self.post_widget(owner, cid, title, html=PAGE, mode='static')
    self.plan, self.plan2 = w(self.lab, 'Route plan'), w(self.long, ' route PLAN ')
    self.twins = [w(self.lab, 'Agenda') for _ in range(1 if loose else 2)]
    self.solo, self.loose = w(self.lab, 'Seating'), w(self.long, 'Seating') if loose else None
    pin = lambda m, label, folder=None: {'op': 'pin', 'widget_message_id': m, 'label': label, 'icon_ref': 'auto', 'folder_id': folder, 'before': None}
    far = lambda org, slot: {'op': 'remote_pin', 'saved_guest_org_id': o[org], 'remote_conv_id': o[slot]['e_proj']['conversation_id'],
      'remote_message_id': self.post_widget(o[slot]['e_agent'], o[slot]['e_proj']['conversation_id'], 'Route plan', html=PAGE),
      'cached_title': 'Route plan', 'label': None, 'icon_ref': 'glyph:doc:slate', 'folder_id': None, 'before': None}
    st, lay = owner.call('GET', '/api/v1/atrium')
    st, lay = owner.call('POST', '/api/v1/atrium/ops', {'expected_rev': lay['rev'], 'ops': [
      pin(self.plan, 'Route plan'), *[pin(m, 'Agenda') for m in self.twins], pin(self.solo, 'Seating'),
      far('partner_org', 'partner'), far('second_org', 'second'),
      {'op': 'folder_create', 'name': 'Trips', 'before': None, 'temp_id': 't'}, pin(self.plan2, ' route PLAN ', 't')]})
    self.assertEqual(st, 200, lay)
    by_org = {x['saved_guest_org_id']: 'org' + str(x['id']) for x in lay['remote_items']}
    self.far = [by_org[o['partner_org']], by_org[o['second_org']]]

  def sheet(self, c):
    if not c.eval("!!document.querySelector('.atrium-pop.is-sheet')"):
      self.tap(c, '#atrium-bar .atrium-cell')
      c.wait_for("!!document.querySelector('.atrium-pop.is-sheet .atrium-grid-cell')", timeout=6)
    c.wait_for("[...document.querySelectorAll('.atrium-pop.is-sheet .atrium-grid-source')].length && "
               "[...document.querySelectorAll('.atrium-pop.is-sheet .atrium-grid-source')].every((e) => e.textContent.trim())", timeout=8)
    return {t['id']: t for t in c.eval(self.TILES)}

  def test_01_names_used_twice_say_where_they_come_from(self):
    self.seed()
    for width, height, theme in ((390, 844, 'light'), (320, 700, 'dark')):
      with self.subTest(width=width):
        c = self.open_page(self.home['base'], width, height, theme=theme)
        c.wait_for("!!document.querySelector('#atrium-bar .atrium-cell')", timeout=12)
        t = self.sheet(c)
        self.assertEqual({k: v['from'] for k, v in t.items()}, {
          str(self.plan): 'Home Atrium Lab', str(self.solo): None, **{str(m): f'#{m}' for m in self.twins},
          self.far[0]: 'Partner Org', self.far[1]: 'Second Org'})
        for k, v in t.items():
          self.assertTrue(v['inside'], v)
          self.assertLessEqual(v['sLines'], 2, v)
          self.assertGreaterEqual(v['under'], -4.5, v)
          if v['from']:
            self.assertIn(v['from'], v['says'])
            self.assertEqual(v['says'].count(v['from']), 1, v)
        self.assertEqual((t[str(self.solo)]['lines'], t[str(self.solo)]['says']), (1, 'Seating'))
        shot(c, f'atrium_{width}_{theme}')
        # A tile in a folder is told apart from the ones outside it, and a long chat name takes two lines at most.
        self.tap(c, '.atrium-pop.is-sheet [data-at-folder]')
        c.wait_for("document.querySelector('.atrium-pop.is-sheet').classList.contains('is-folder')", timeout=5)
        inner = self.sheet(c)[str(self.plan2)]
        self.assertEqual((inner['from'], inner['sLines'], inner['inside']), ('Spring reading group for new postgraduate students', 2, True))
        shot(c, f'atrium_folder_{width}_{theme}')
        self.clean_console(c)

  def test_02_a_running_app_counts_and_the_desktop_keeps_its_tooltip(self):
    self.seed(loose=True)
    c = self.open_page(self.home['base'], 390, 844)
    c.wait_for("!!document.querySelector('#atrium-bar .atrium-cell')", timeout=12)
    c.eval('ensureWidgets().then(() => true)')
    c.wait_for(f'widgetsUI.openRuntime({self.loose}, {{ convId: {self.long} }}).then((r) => r.ok !== false)', timeout=10)
    c.wait_for(f"document.querySelector('.lw-card[data-widget-mid=\"{self.loose}\"]')?.classList.contains('is-expanded')", timeout=8)
    c.eval(f"document.querySelector('.lw-card[data-widget-mid=\"{self.loose}\"] .lw-tool[aria-label=\"Minimize widget\"]').click(); true")
    c.wait_for("!document.querySelector('.lw-card.is-expanded')", timeout=6)
    names = lambda: sorted((v['name'], v['from']) for v in self.sheet(c).values() if v['name'] == 'Seating')
    self.assertEqual(names(), [('Seating', 'Home Atrium Lab'), ('Seating', 'Spring reading group for new postgraduate students')])
    # Done with it: one Seating again, one line again.
    c.eval(f"widgetsUI.closeRuntime([...document.querySelectorAll('.lw-card')].find((n) => n.dataset.widgetMid === '{self.loose}')._lw.key); true")
    c.wait_for(f"!document.querySelector('.atrium-pop.is-sheet') || [...document.querySelectorAll('.atrium-pop.is-sheet .atrium-grid-label')].filter((e) => e.textContent === 'Seating').length === 1", timeout=6)
    self.assertEqual(names(), [('Seating', None)])
    # A desktop shows it on hover instead, and draws no second line.
    d = self.open_page(self.home['base'], 1440, 900)
    tip = f"document.querySelector('#atrium-bar [data-at-mid=\"{self.plan}\"]')?.dataset.tip"
    d.wait_for(f"{tip} === 'Route plan \u00b7 Home Atrium Lab'", timeout=12)
    self.tap(d, '#atrium-bar [data-at-folder]')
    d.wait_for("!!document.querySelector('.atrium-pop [data-at-mid]')", timeout=5)
    self.assertFalse(d.eval("!!document.querySelector('.atrium-grid-source')"))
    self.clean_console(c)
    self.clean_console(d)


# === 3. Touch targets in Senate and Guests ===
@BROWSER
class TouchTargets(unittest.TestCase):
  board_click = board.WiredBoardTests.board_click
  board_key = staticmethod(board.WiredBoardTests.board_key)
  _join_seat = t371.Task371SenateRedesignE2E._join_seat
  _checkin = t371.Task371SenateRedesignE2E._checkin
  _seed_twelve_hosts = t371.Task371SenateRedesignE2E._seed_twelve_hosts

  maxDiff = None

  def setUp(self):
    if not find_chrome():
      raise RuntimeError(CHROME_REQUIRED)
    t371.Task371SenateRedesignE2E.setUp(self)
    self._seed_twelve_hosts()
    t323.seed_chamber(self.board, 16)                            # enough Senators for the list's filter

  def page(self, width, height, theme, coarse, tab):
    c = Chrome().open_page(width, height, mobile=coarse)
    self.addCleanup(c.close)
    if coarse:
      c.send('Emulation.setTouchEmulationEnabled', {'enabled': True, 'maxTouchPoints': 5})
    c.send('Emulation.setEmulatedMedia', {'features': [{'name': 'prefers-color-scheme', 'value': theme}]})
    c.navigate(self.proxy.base + '/')
    c.wait_for("document.querySelectorAll('#roster .agent').length >= 5", timeout=15)
    c.eval(f"setTab('{tab}'); true")
    self.assertEqual(c.eval("matchMedia('(pointer: coarse)').matches"), coarse)
    return c

  def senate(self, width, height, theme, coarse):
    c = self.page(width, height, theme, coarse, 'senate')
    c.wait_for("document.querySelectorAll('#gov-nav-list .gov-nav-group').length === 5 && !!document.querySelector('#chamber-stage svg.hc')"
               " && document.querySelector('#connectors .conn-refresh')?.getAttribute('aria-disabled') === 'false'", timeout=15)
    return c

  def test_01_senate_on_tablet_and_phone(self):
    for width, height, theme in ((768, 1024, 'light'), (1024, 768, 'dark'), (390, 844, 'light')):
      with self.subTest(width=width, theme=theme):
        c = self.senate(width, height, theme, True)
        # Appoint Senator, the list view with its filter, a filtered Agent control, and a fresh invite.
        c.eval("document.querySelector('#senator-add').click(); [...document.querySelectorAll('.chamber-seg .seg-btn')][1].click(); true")
        c.wait_for("!!document.querySelector('#senator-form .primary')?.getClientRects().length && !!document.querySelector('.senator-filter input')", timeout=6)
        c.eval("document.querySelector('#connectors .conn-card[data-host=\"node-06\"] .conn-view-btn').click(); true")
        c.wait_for("!!document.getElementById('control-clear-host') && !!document.querySelector('#senate-control .conn-cfg-btn')", timeout=8)
        c.eval("$('inv-name').value = 'Qwen Local'; $('inv-handle').value = 'qwen-local'; $('invite-form').requestSubmit(); true")
        c.wait_for("!$('invite-code').hidden && !!document.querySelector('#invite-code .invite-mode')", timeout=8)
        self.assertEqual(c.eval(TARGETS + "('#pane-senate')"), [])
        look = c.eval("""(() => { const p = document.getElementById('pane-senate'), f = (s) => document.querySelector(s).getBoundingClientRect();
          return { wide: document.documentElement.scrollWidth > innerWidth || p.scrollWidth > p.clientWidth + 1, field: getComputedStyle(document.querySelector('.senator-filter input')).fontSize,
            add: f('#senator-add').height, nav: f('#gov-nav .gov-link').height }; })()""")
        self.assertFalse(look['wide'], look)
        self.assertEqual(look['field'], '16px')
        self.assertGreaterEqual(look['add'] if width >= 640 else 44, 44, look)
        c.eval("document.getElementById('pane-senate').scrollTop = 0; document.querySelector('#senator-add').scrollIntoView({ block: 'center' }); true")
        shot(c, f'senate_test_{width}_{theme}')
        self.assertEqual(c.console_problems(), [])

  def test_02_the_desktop_keeps_its_sizes(self):
    c = self.senate(1440, 900, 'light', False)
    c.eval("document.querySelector('#senator-add').click(); [...document.querySelectorAll('.chamber-seg .seg-btn')][1].click(); true")
    c.wait_for("!!document.querySelector('.senator-filter input')", timeout=6)
    self.assertEqual(c.eval("""['#gov-nav .gov-link', '#senator-add', '.senator-filter input', '#ac-search', '#ac-attention', '#connectors .conn-refresh']
      .map((s) => Math.round(document.querySelector(s).getBoundingClientRect().height))"""), [32, 36, 32, 32, 32, 32])
    self.assertEqual(c.console_problems(), [])

  def test_03_guests_navigation(self):
    for width, height in ((768, 1024), (1024, 768)):
      with self.subTest(width=width):
        c = self.page(width, height, 'dark', True, 'guests')
        c.wait_for("!!document.querySelector('#guest-admin-content .guest-invite-toggle') && !!document.querySelector('#guests-nav .gov-link')", timeout=12)
        self.assertEqual(c.eval(TARGETS + "('#guests-nav')"), [])
        self.assertEqual(c.console_problems(), [])


# === 4. Task titles in the Guests access picker ===
@BROWSER
class TaskTitles(t445.Task445E2E):
  for _n in [n for n in dir(t445.Task445E2E) if n.startswith('test')]:
    locals()[_n] = None                                          # only its helpers
  del _n
  TITLES = ('Short one', 'Write the week fifteen reading guide and check every citation twice',
            'Prepare the seminar on agent harness design with three worked examples, a lab sheet, and grading notes for the whole term')

  @classmethod
  def setUpClass(cls):
    super().setUpClass()
    for title in cls.TITLES:
      cls.home.owner.call('POST', f'/api/v1/projects/{cls.pid}/tasks', {'title': title, 'assignee_ids': [cls.home.ids['gem']]})

  def rows(self, c):
    """Each task row with every control it can show, and whether its title is cut."""
    self.click(c, '.guest-invite-toggle')
    row = f'#guest-invite-panel tr.grant-project-row[data-project-id="{self.pid}"]'
    c.wait_for(f'!!document.querySelector({J(row)})', timeout=5)
    c.eval(f"document.querySelector({J(row + ' .grant-toggle')}).click(); true")
    c.wait_for("document.querySelectorAll('#guest-invite-panel tr.grant-task-row').length >= 3", timeout=5)
    for i in range(c.eval("document.querySelectorAll('#guest-invite-panel tr.grant-task-row').length")):
      c.eval(f"(() => {{ const b = document.querySelectorAll('#guest-invite-panel tr.grant-task-row')[{i}].querySelector('input[type=checkbox]'); if (!b.checked) b.click(); return true; }})()")
    c.eval("(() => { for (const s of document.querySelectorAll('#guest-invite-panel tr.grant-task-row .grant-wake-select')) { s.value = 'listed';"
           " s.dispatchEvent(new Event('change', { bubbles: true })); } for (const d of document.querySelectorAll('.grant-agents[open]')) d.open = false; return true; })()")
    c.eval(f'{t445.FRAMES}.then(() => true)')
    got = c.eval("""[...document.querySelectorAll('#guest-invite-panel tr.grant-task-row')].map((r) => {
      const t = r.querySelector('.grant-task-title'), a = t.getBoundingClientRect(), m = r.querySelector('.grant-meta').getBoundingClientRect(), b = r.getBoundingClientRect();
      const n = (h) => Math.round(h / parseFloat(getComputedStyle(t).lineHeight));
      return { text: t.textContent.trim(), lines: n(a.height), needs: n(t.scrollHeight), row: Math.round(b.height), beside: m.top < a.bottom && m.left >= a.right - 1,
        inside: a.top >= b.top - .5 && a.bottom <= b.bottom + .5 && a.right <= b.right + .5 }; })""")
    shot(c, f"titles_{c.eval('innerWidth')}")
    return {g['text']: g for g in got if g['text'] in self.TITLES}

  def test_two_lines_beside_the_controls_and_all_of_it_below(self):
    short, middle, long = self.TITLES
    for width, theme in ((1440, 'light'), (1280, 'dark')):
      with self.subTest(width=width):
        c = self.page(width, 860, theme)
        got = self.rows(c)
        self.assertEqual(len(got), 3)
        self.assertEqual((got[short]['lines'], got[middle]['lines'], got[long]['lines']), (1, 2, 2), got)
        self.assertTrue(all(g['beside'] and g['inside'] for g in got.values()), got)
        self.assertEqual(len({g['row'] for g in got.values()}), 1, got)               # the second line costs no height
        self.clean(c)
    for width, coarse in ((768, True), (390, False)):
      with self.subTest(width=width):
        c = self.page(width, 860, 'light', coarse)
        got = self.rows(c)
        self.assertTrue(all(g['lines'] == g['needs'] and g['inside'] for g in got.values()), got)   # never cut
        self.clean(c)


# === 5. Stop sharing ===
@BROWSER
class StopSharing(t433.Task433SharedCodeE2E):
  for _n in [n for n in dir(t433.Task433SharedCodeE2E) if n.startswith('test')]:
    locals()[_n] = None                                          # only its helpers
  del _n
  DLG = "document.querySelector('.lw-stopall-dlg[open]')"

  def dialog(self, c):
    c.wait_for(f'!!{self.DLG}', timeout=5)
    return c.eval(f"(() => {{ const d = {self.DLG}; return [d.querySelector('h2, h3, .lw-dlg-title').textContent, [...d.querySelectorAll('.lw-share-note')].map((p) => p.textContent).join(' '),"
                  " d.querySelector('.lw-stopall-go').textContent, document.activeElement.textContent]; })()")

  def answer(self, c, go):
    c.eval(f"[...{self.DLG}.querySelectorAll('.lw-dlg-foot button')].find((b) => b.matches('.lw-stopall-go') === {J(go)}).click(); true")
    c.wait_for("!document.querySelector('.lw-stopall-dlg')", timeout=5)

  def shares(self, *mids):
    return [bool(self.state(m)['shared_code']) for m in mids]

  def test_every_way_out_asks_first(self):
    mid = self.widget()
    one, two = self.link(mid, self.lab), self.link(mid, self.chat('Third room', 'gem'))
    c = self.page()
    c.eval("window.confirm = () => { window.__native = true; return true; }; true")
    self.show(c, self.a, mid)
    # i. The original, from its menu. Cancel and Escape change nothing.
    self.menu(c, mid, details=True)
    t433._click_menu_item(c, self.card(mid), 'Stop sharing this copy')
    title, text, go, focus = self.dialog(c)
    self.assertEqual((title, go), ('Stop sharing this copy?', 'Stop sharing'))
    self.assertIn('can’t join again', text)
    self.assertIn('The other copies keep sharing without this original', text)
    self.assertNotEqual(focus, go)                               # Enter by habit does not stop it
    shot(c, 'stop_original_light')
    self.answer(c, False)
    self.menu(c, mid, details=True)
    t433._click_menu_item(c, self.card(mid), 'Stop sharing this copy')
    self.dialog(c)
    self.key(c, 'Escape', 27)
    c.wait_for("!document.querySelector('.lw-stopall-dlg')", timeout=5)
    self.assertEqual(self.shares(mid, one, two), [True, True, True])
    # ii. The editor asks the same, over itself, and stays open with its draft.
    self.editor(c, mid)
    self.type_html(c, 'v1', 'draft')
    c.eval("document.querySelector('[data-ed-act=detach]').click(); true")
    self.assertEqual(self.dialog(c), [title, text, go, focus])
    self.answer(c, False)
    self.assertEqual(self.shares(mid, one, two), [True, True, True])
    c.eval("document.querySelector('[data-ed-act=detach]').click(); true")
    self.dialog(c)
    self.answer(c, True)
    c.wait_for("document.querySelector('.lw-ed-shared').hidden", timeout=6)
    self.assertIn('draft', c.eval("document.querySelector('textarea[id$=-html]').value"))
    # The others go on together without the original.
    self.assertEqual(self.shares(mid, one, two), [False, True, True])
    c.eval("[...document.querySelectorAll('.lw-ed-foot button')].find((b) => b.textContent === 'Cancel').click(); document.querySelector('.lw-ed-discard:not([data-ed-act])').click(); true")
    self.saved(c)
    # iii. One of the last two takes the other along, and says so.
    self.show(c, self.lab, one)
    self.menu(c, one, details=True)
    t433._click_menu_item(c, self.card(one), 'Stop sharing this copy')
    text = self.dialog(c)[1]
    self.assertIn('The other copy stops sharing too', text)
    self.assertNotIn('original', text)
    self.answer(c, True)
    c.wait_for("document.body.textContent.includes('This copy no longer shares its code.')", timeout=6)
    self.assertEqual(self.shares(mid, one, two), [False, False, False])
    self.assertFalse(c.eval('!!window.__native'))
    self.clean(c)

  def test_phone_in_the_dark(self):
    mid = self.widget()
    copy = self.link(mid, self.lab)
    self.link(mid, self.chat('Third room', 'gem'))
    c = self.page(390, 844, 'dark')
    c.send('Emulation.setTouchEmulationEnabled', {'enabled': True, 'maxTouchPoints': 5})
    self.show(c, self.lab, copy)
    self.menu(c, copy, details=True)
    t433._click_menu_item(c, self.card(copy), 'Stop sharing this copy')
    self.assertNotIn('original', self.dialog(c)[1])
    look = c.eval(self.FACES)
    self.assertEqual((look['small'], look['wide'], look['inside']), ([], False, True), look)
    self.assertTrue(all(h == 34 for _, h in look['faces']), look)
    shot(c, 'stop_copy_390_dark')
    self.answer(c, True)
    c.wait_for("document.body.textContent.includes('This copy no longer shares its code.')", timeout=6)
    self.assertEqual(self.shares(mid, copy), [True, False])
    self.clean(c)


if __name__ == '__main__':
  unittest.main()
