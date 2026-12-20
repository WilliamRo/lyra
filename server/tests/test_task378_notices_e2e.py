"""Task #378 A2: DM read-access notices and Remote MCP disclosure.

Senator and Consul agents can read every Home human_dm and agent_guest chat (spec #3736, #3737). The board says so:
  - a persistent role=note notice in Home human_dm (existing and pending, before the first send) and agent_guest
    chats, described by the composer, never in owner_agent or group chats, hidden in the phone minimal keyboard fit;
  - the human_dm composer hint reads "Agents can't join this chat" (agents still cannot join or be mentioned);
  - the Remote MCP read-all note no longer promises that person-to-person DMs stay private.
Joined Org chats render in federation.js and stay unchanged. Synthetic fixtures only.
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

from qa_board import Http, PASSWORD, QAProxy, SeededBoard, png_bytes  # noqa: E402

STATIC = TESTS.parent / 'lyra_server' / 'static'
NOTICE = 'Senator and Consul agents in this org can read this chat, including past and future messages and sent files.'
SHOTS = os.environ.get('LYRA_TASK378_SHOTS')   # optional folder for review screenshots


# === Static copy checks (no browser) ===
class Task378NoticeCopy(unittest.TestCase):
  def test_copy_matches_the_new_read_scope(self):
    app = (STATIC / 'app.js').read_text(encoding='utf-8')
    editor = (STATIC / 'avatar-editor.js').read_text(encoding='utf-8')
    html = (STATIC / 'index.html').read_text(encoding='utf-8')
    self.assertIn(NOTICE, app)
    self.assertIn('<p id="dm-notice" class="dm-notice" role="note" hidden></p>', html)
    self.assertNotIn("Agents can't see this chat", app)
    self.assertIn("Agents can't join this chat", app)
    self.assertNotIn('Person-to-person DMs stay private', editor)
    self.assertIn('direct messages between people', editor)
    self.assertIn('leaves the board for its cloud provider', editor)

  def test_joined_org_views_do_not_gain_the_notice(self):
    fed = (STATIC / 'federation.js').read_text(encoding='utf-8')
    self.assertNotIn('dm-notice', fed)
    self.assertNotIn('Senator and Consul agents in this org', fed)


# === Browser checks ===
@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task378NoticeE2E(unittest.TestCase):
  def setUp(self):
    from cdp import Chrome
    self.Chrome = Chrome
    self.home = SeededBoard()
    self.addCleanup(self.home.close)
    self.home.seed()
    fx = self.home.seed_guests()
    self.people = fx['people']
    owner = self.home.owner
    self.alice_pid = self.people['alice'][1]['principal_id']
    self.bob_pid = self.people['bob'][1]['principal_id']
    # 1. Existing human_dm (Owner and Bob), existing agent_guest (Gem and Alice).
    self.hdm = owner.call('POST', '/api/v1/messages', {'to': self.bob_pid, 'body': 'Hello Bob'})['message']['conversation_id']
    self.agd = self.home.agents['gem'].call('POST', '/api/v1/messages',
                                            {'to': self.alice_pid, 'body': 'Hello Alice'})['message']['conversation_id']
    convs = owner.call('GET', '/api/v1/conversations')['conversations']
    kinds = {cv['id']: cv['kind'] for cv in convs}
    self.assertEqual(kinds.get(self.hdm), 'human_dm')
    self.oa = next(cv['id'] for cv in convs if cv['kind'] == 'owner_agent')

  def page(self, base, w, h, theme, path='/'):
    c = self.Chrome().open_page(w, h, mobile=w < 640, dpr=2)
    self.addCleanup(c.close)
    c.send('Emulation.setEmulatedMedia', {'features': [{'name': 'prefers-color-scheme', 'value': theme}]})
    c.navigate(base + path)
    return c

  @staticmethod
  def notice(c):
    return c.eval("""(() => {
      const n = document.getElementById('dm-notice'), b = document.getElementById('compose-body');
      const r = n.getBoundingClientRect(), pane = document.getElementById('messages').getBoundingClientRect();
      const lh = parseFloat(getComputedStyle(n).lineHeight) || 16;
      const span = n.querySelector('span');
      return { hidden: n.hidden, shown: !!n.getClientRects().length, role: n.getAttribute('role'),
        text: n.textContent, described: (b.getAttribute('aria-describedby') || '').split(/\\s+/).includes('dm-notice'),
        focusables: n.querySelectorAll('a,button,input,[tabindex]').length, w: r.width, paneW: pane.width,
        left: r.left - pane.left, lines: span ? Math.round(span.getBoundingClientRect().height / lh) : 0,
        overflowX: document.scrollingElement.scrollWidth - innerWidth,
        icon: !!n.querySelector('svg[aria-hidden="true"]') };
    })()""")

  def assert_shown(self, c, max_lines):
    n = self.notice(c)
    self.assertFalse(n['hidden'], n)
    self.assertTrue(n['shown'], n)
    self.assertEqual(n['role'], 'note', n)
    self.assertEqual(n['text'], NOTICE, n)
    self.assertTrue(n['described'], n)
    self.assertTrue(n['icon'], n)
    self.assertEqual(n['focusables'], 0, n)
    self.assertLessEqual(abs(n['w'] - n['paneW']), 1, n)
    self.assertLessEqual(abs(n['left']), 1, n)
    self.assertLessEqual(n['lines'], max_lines, n)
    self.assertLessEqual(n['overflowX'], 0, n)
    return n

  def assert_absent(self, c):
    n = self.notice(c)
    self.assertTrue(n['hidden'], n)
    self.assertFalse(n['shown'], n)
    self.assertFalse(n['described'], n)

  def shot(self, c, name):
    if SHOTS:
      c.screenshot(os.path.join(SHOTS, name + '.png'))

  def test_owner_sees_notice_in_dms_only_across_sizes_and_themes(self):
    proxy = QAProxy(self.home)
    self.addCleanup(proxy.close)
    for w, h, theme in ((1440, 900, 'light'), (1440, 900, 'dark'), (390, 844, 'light'), (390, 844, 'dark')):
      with self.subTest(w=w, theme=theme):
        c = self.page(proxy.base, w, h, theme)
        c.wait_for('!!S.board && !!document.querySelector("#conv-list .conv-row")', timeout=15)
        max_lines = 1 if w >= 1440 else 3
        # 2. Existing human_dm and agent_guest show the note; owner_agent and group chats do not.
        c.eval(f'openConv({self.hdm})')
        c.wait_for(f'S.conv?.id === {self.hdm} && !document.getElementById("dm-notice").hidden', timeout=8)
        self.assert_shown(c, max_lines)
        self.shot(c, f'hdm-{theme}-{w}')
        c.eval(f'openConv({self.oa})')
        c.wait_for(f'S.conv?.id === {self.oa}', timeout=8)
        self.assert_absent(c)
        c.eval(f'openConv({self.agd})')
        c.wait_for(f'S.conv?.id === {self.agd} && !document.getElementById("dm-notice").hidden', timeout=8)
        self.assert_shown(c, max_lines)
        self.shot(c, f'agd-{theme}-{w}')
        c.eval(f'openConv({self.home.project_conv})')
        c.wait_for(f'S.conv?.id === {self.home.project_conv}', timeout=8)
        self.assert_absent(c)
        # 3. A pending human_dm shows it before the first send.
        c.eval(f'openWithHuman(personById({self.alice_pid}) || {{ id: {self.alice_pid}, kind: "guest", display_name: "Alice", handle: "alice" }})')
        c.wait_for('S.conv?.kind === "human_dm" && S.conv.id == null && !document.getElementById("composer").hidden', timeout=8)
        self.assert_shown(c, max_lines)
        self.shot(c, f'pending-{theme}-{w}')
        self.assertNotIn('null', c.eval("document.getElementById('conv-header').textContent"))
        # 4. Phone minimal keyboard fit hides it; leaving the fit restores it.
        if w < 640:
          c.eval('document.documentElement.dataset.kbFit = "minimal"')
          self.assertFalse(c.eval('!!document.getElementById("dm-notice").getClientRects().length'))
          c.eval('document.documentElement.dataset.kbFit = "compact"')
          self.assertEqual(c.eval('getComputedStyle(document.querySelector("#dm-notice span")).whiteSpace'), 'nowrap')
          c.eval('delete document.documentElement.dataset.kbFit')
          self.assert_shown(c, max_lines)
        # 5. Composer hint: agents cannot join, and the tip says who can still read.
        c.eval(f'openConv({self.hdm})')
        c.wait_for(f'S.conv?.id === {self.hdm} && !document.getElementById("composer").hidden', timeout=8)
        c.eval("(() => { const b = document.getElementById('compose-body'); b.focus(); b.value = 'Hi @gem '; "
               "b.dispatchEvent(new Event('input', { bubbles: true })); })()")
        c.wait_for("document.getElementById('compose-route')?.textContent.includes(\"Agents can't join this chat\")", timeout=5)
        tip = c.eval("document.getElementById('compose-route').dataset.tip")
        self.assertIn('Senator and Consul agents can still read it', tip)
        c.eval("(() => { const b = document.getElementById('compose-body'); b.value = ''; "
               "b.dispatchEvent(new Event('input', { bubbles: true })); })()")
        self.assertEqual(c.console_problems() if hasattr(c, 'console_problems') else [], [])

  def test_guests_see_notice_in_their_dm_and_agent_chat(self):
    proxy = QAProxy(self.home, browser_auth=True)
    self.addCleanup(proxy.close)
    for who, conv, w, theme in (('bob', self.hdm, 1440, 'dark'), ('alice', self.agd, 390, 'light')):
      with self.subTest(who=who):
        c = self.page(proxy.base, w, 844 if w < 640 else 900, theme, '/guest')
        c.wait_for("!document.querySelector('#login').hidden", timeout=8)
        c.eval("document.querySelector('#login-user').value=" + json.dumps(who)
               + ";document.querySelector('#login-pass').value=" + json.dumps(PASSWORD))
        c.eval("document.querySelector('#login-submit').click()")
        c.wait_for("document.body?.dataset?.role === 'guest' && !document.querySelector('#main')?.hidden", timeout=10)
        c.wait_for(f"!!document.querySelector('#conv-list .conv-row[data-conv-id=\"{conv}\"]')", timeout=10)
        c.eval(f'openConv({conv})')
        c.wait_for(f'S.conv?.id === {conv} && !document.getElementById("dm-notice").hidden', timeout=8)
        self.assert_shown(c, 1 if w >= 1440 else 3)
        self.shot(c, f'guest-{who}-{theme}-{w}')

  # --- R2 (#3763, #3767): the first DM send needs the notice readable, even with a soft keyboard open ---
  KB_SIM = """((h, sticky) => {
    // A soft keyboard as iOS reports it: the visual viewport shrinks while a text field has focus. sticky keeps
    // it shrunk after blur too (a harness that never closes it); otherwise it closes once no field has focus.
    const vv = window.visualViewport;
    const field = (el) => !!(el && el.matches && el.matches('input, textarea'));
    const apply = () => { Object.defineProperty(vv, 'height', { configurable: true, get: () => h });
      Object.defineProperty(vv, 'offsetTop', { configurable: true, get: () => 0 }); vv.dispatchEvent(new Event('resize')); };
    const release = () => { delete vv.height; delete vv.offsetTop; vv.dispatchEvent(new Event('resize')); };
    window.__kbApply = apply;
    document.addEventListener('focusin', (e) => { if (field(e.target)) apply(); });
    document.addEventListener('focusout', () => { if (!sticky) setTimeout(() => { if (!field(document.activeElement)) release(); }, 30); });
    apply();
    return true;
  })"""

  def phone(self, proxy, w, h, theme='light'):
    c = self.Chrome().open_page(w, h, mobile=True, dpr=2)
    self.addCleanup(c.close)
    c.send('Emulation.setEmulatedMedia', {'features': [{'name': 'prefers-color-scheme', 'value': theme}]})
    c.send('Emulation.setTouchEmulationEnabled', {'enabled': True, 'maxTouchPoints': 5})
    c.navigate(proxy.base + '/')
    c.wait_for('!!S.board && !!document.querySelector("#conv-list .conv-row")', timeout=15)
    return c

  @staticmethod
  def tap(c, selector):
    x, y = c.eval(f"""(() => {{ const r = document.querySelector({json.dumps(selector)}).getBoundingClientRect();
      return [r.left + r.width / 2, r.top + r.height / 2]; }})()""")
    for kind in ('mousePressed', 'mouseReleased'):
      c.send('Input.dispatchMouseEvent', {'type': kind, 'x': x, 'y': y, 'button': 'left', 'clickCount': 1})

  def new_guest(self, name):
    # A fresh synthetic Guest, so every case starts before its first DM send.
    owner = self.home.owner
    proj = self.home.owner.call('GET', '/api/v1/projects')['projects'][0]
    inv = owner.call('POST', '/api/v1/admin/guests/invites', {'label': name, 'project_ids': [proj['id']]})
    user = Http(self.home.base).call('POST', '/api/v1/auth/guest/signup',
                                     {'code': inv['code'], 'username': name, 'password': PASSWORD})['user']
    with self.home.app.db.tx() as conn:
      conn.execute('UPDATE principals SET display_name=? WHERE id=?', (name.title(), user['principal_id']))
    return user['principal_id']

  def dm_messages(self, pid):
    convs = self.home.owner.call('GET', '/api/v1/conversations')['conversations']
    cv = next((x for x in convs if x['kind'] == 'human_dm' and any(m['id'] == pid for m in x.get('members', []))), None)
    if cv is None:
      return None, []
    msgs = self.home.owner.call('GET', f"/api/v1/conversations/{cv['id']}/messages")['messages']
    return cv, msgs

  def open_pending(self, c, via, pid, name):
    if via == 'quick':
      c.eval("document.getElementById('qs-open').click()")
      c.wait_for("document.getElementById('qs-dialog').open && document.activeElement?.id === 'qs-input'", timeout=5)
      c.send('Input.insertText', {'text': name.title()})
      rx = json.dumps(name.title())
      c.wait_for(f"[...document.querySelectorAll('#qs-dialog [role=option]')].some((o) => o.textContent.includes({rx}))", timeout=5)
      c.eval(f"""(() => {{ const opts = [...document.querySelectorAll('#qs-dialog [role=option]')];
        const i = opts.findIndex((o) => o.textContent.includes({rx}));
        for (let k = 0; k < i; k++) document.getElementById('qs-input').dispatchEvent(new KeyboardEvent('keydown', {{ key: 'ArrowDown', bubbles: true }}));
        return i; }})()""")
      for kind in ('keyDown', 'keyUp'):
        c.send('Input.dispatchKeyEvent', {'type': kind, 'key': 'Enter', 'code': 'Enter', 'windowsVirtualKeyCode': 13})
    else:
      c.eval(f'openWithHuman(personById({pid}))')
    c.wait_for('S.conv?.kind === "human_dm" && S.conv.id == null && document.activeElement?.id === "compose-body"', timeout=8)

  def gate_state(self, c):
    return c.eval("""(() => { const n = document.getElementById('dm-notice');
      return { gate: n.classList.contains('is-gate'), readable: dmNoticeReadable(), focus: document.activeElement?.id || '',
        cta: n.querySelector('.dm-notice-cta')?.textContent || '', text: n.querySelector('span')?.textContent || '',
        draft: document.getElementById('compose-body').value, pending: S.conv?.id == null, kb: document.documentElement.dataset.kb || '',
        fit: document.documentElement.dataset.kbFit || '', seen: !!DMN.gate?.seen }; })()""")

  def test_r2_first_send_is_held_until_the_notice_is_readable_with_a_keyboard(self):
    proxy = QAProxy(self.home)
    self.addCleanup(proxy.close)
    cases = ((390, 844, 155, False, 'quick'), (390, 844, 155, True, 'direct'), (844, 390, 175, True, 'quick'),
             (844, 390, 175, False, 'direct'), (390, 844, 220, True, 'quick'))
    guests = [(self.new_guest(f'kbguest{i}'), f'kbguest{i}') for i in range(len(cases))]
    for i, (w, h, vvh, sticky, via) in enumerate(cases):
      with self.subTest(w=w, h=h, visible=vvh, sticky=sticky, via=via):
        pid, name = guests[i]
        c = self.phone(proxy, w, h, 'dark' if i % 2 else 'light')
        c.eval(f'{self.KB_SIM}({vvh}, {json.dumps(sticky)})')
        self.open_pending(c, via, pid, name)
        c.wait_for("document.documentElement.dataset.kb === '1'", timeout=3)
        self.assertFalse(c.eval('dmNoticeReadable()'), 'the short keyboard layout hides or clips the notice')
        c.send('Input.insertText', {'text': f'First hello {i}'})
        # 1. The first Send is held: nothing is sent, the draft stays, the full notice takes focus.
        self.tap(c, '#compose-send')
        c.wait_for("document.getElementById('dm-notice').classList.contains('is-gate')", timeout=3)
        c.wait_for('dmNoticeReadable()', timeout=3)
        st = self.gate_state(c)
        send = c.eval("""(() => { const r = document.getElementById('compose-send').getBoundingClientRect();
          const vv = window.visualViewport, top = vv.offsetTop, bottom = vv.offsetTop + vv.height;
          const hit = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
          return { inView: r.top >= top - 1 && r.bottom <= bottom + 1, hit: !!hit && !!hit.closest('#compose-send') }; })()""")
        self.assertTrue(send['inView'] and send['hit'], f'Send must stay reachable beside the full notice: {send}')
        self.assertEqual(st['focus'], 'dm-notice', st)
        self.assertEqual(st['text'], NOTICE, st)
        self.assertIn('Send again', st['cta'], st)
        self.assertEqual(st['draft'], f'First hello {i}', st)
        self.assertTrue(st['pending'], st)
        if not sticky:
          c.wait_for("!document.documentElement.dataset.kb", timeout=3)
        if via == 'quick' and i == 0:
          self.shot(c, f'r2-gate-{w}x{h}-{vvh}')
        # 2. A quick second tap and Enter on the notice do not send it either.
        self.tap(c, '#compose-send')
        for kind in ('keyDown', 'keyUp'):
          c.send('Input.dispatchKeyEvent', {'type': kind, 'key': 'Enter', 'code': 'Enter', 'windowsVirtualKeyCode': 13})
        self.assertEqual(self.dm_messages(pid)[1], [])
        self.assertTrue(self.gate_state(c)['pending'])
        # 3. Once it has stayed readable, an explicit Send goes out once and focus returns to the message box.
        c.wait_for('!!DMN.gate?.seen', timeout=3)
        self.tap(c, '#compose-send')
        c.wait_for('S.conv?.id != null && !document.getElementById("dm-notice").classList.contains("is-gate")', timeout=8)
        c.wait_for("document.activeElement?.id === 'compose-body' && document.getElementById('compose-body').value === ''", timeout=5)
        if not sticky:
          c.wait_for("document.documentElement.dataset.kb === '1'", timeout=3)   # the keyboard comes back
        cv, msgs = self.dm_messages(pid)
        self.assertEqual([m['body'] for m in msgs], [f'First hello {i}'])
        self.assertEqual(sorted(m['kind'] for m in cv['members']), ['guest', 'owner'])   # no agent to deliver to
        # 4. Later sends in this chat are not held again.
        c.send('Input.insertText', {'text': 'Second'})
        self.tap(c, '#compose-send')
        c.wait_for("document.getElementById('compose-body').value === ''", timeout=5)
        self.assertFalse(self.gate_state(c)['gate'])
        self.assertEqual(len(self.dm_messages(pid)[1]), 2)
        c.close()

  def test_r2_cancel_keeps_the_draft_and_normal_layouts_send_once(self):
    proxy = QAProxy(self.home)
    self.addCleanup(proxy.close)
    pid, name = self.new_guest('cancelguest'), 'cancelguest'
    fresh = {390: self.new_guest('plainphone'), 1440: self.new_guest('plaindesk')}
    c = self.phone(proxy, 390, 844)
    c.eval(f'{self.KB_SIM}(155, false)')
    self.open_pending(c, 'direct', pid, name)
    c.wait_for("document.documentElement.dataset.kb === '1'", timeout=3)
    c.send('Input.insertText', {'text': 'Keep me'})
    self.tap(c, '#compose-send')
    c.wait_for("document.activeElement?.id === 'dm-notice'", timeout=3)
    # 1. Escape returns to the draft with the keyboard; Send stays held until the notice is read.
    for kind in ('keyDown', 'keyUp'):
      c.send('Input.dispatchKeyEvent', {'type': kind, 'key': 'Escape', 'code': 'Escape', 'windowsVirtualKeyCode': 27})
    c.wait_for("document.activeElement?.id === 'compose-body' && document.documentElement.dataset.kb === '1'", timeout=3)
    st = self.gate_state(c)
    self.assertEqual(st['draft'], 'Keep me', st)
    self.assertTrue(st['pending'], st)
    # 2. Leaving cancels: nothing sent, the hold clears, and the draft is there on return.
    c.eval(f'openConv({self.home.project_conv})')
    c.wait_for(f'S.conv?.id === {self.home.project_conv}', timeout=8)
    self.assertIsNone(c.eval('DMN.gate'))
    self.assertEqual(self.dm_messages(pid)[1], [])
    self.open_pending(c, 'direct', pid, name)
    self.assertEqual(c.eval("document.getElementById('compose-body').value"), 'Keep me')
    self.assertFalse(self.gate_state(c)['gate'])
    c.close()
    # 3. Normal 390 and 1440 layouts (no keyboard): the first Send goes out at once.
    for w, h in ((390, 844), (1440, 900)):
      with self.subTest(w=w):
        pid = fresh[w]
        c = self.phone(proxy, w, h) if w < 640 else self.page(proxy.base, w, h, 'light')
        if w >= 640:
          c.wait_for('!!S.board && !!document.querySelector("#conv-list .conv-row")', timeout=15)
        c.eval(f'openWithHuman(personById({pid}))')
        c.wait_for('S.conv?.kind === "human_dm" && S.conv.id == null && !document.getElementById("composer").hidden', timeout=8)
        c.eval("(() => { const b = document.getElementById('compose-body'); b.focus(); b.value = 'Straight away'; "
               "b.dispatchEvent(new Event('input', { bubbles: true })); })()")
        self.assertTrue(c.eval('dmNoticeReadable()'))
        self.tap(c, '#compose-send')
        c.wait_for('S.conv?.id != null', timeout=8)
        self.assertFalse(self.gate_state(c)['gate'])
        self.assertEqual([m['body'] for m in self.dm_messages(pid)[1]], ['Straight away'])
        c.close()


  # --- R3 (#3789, #3791): with a staged file, Send stays on screen and tappable in held and editing states ---
  REACH = """(() => {
    const btn = document.getElementById('compose-send'), r = btn.getBoundingClientRect();
    const pane = btn.closest('.conv-view').getBoundingClientRect(), vv = window.visualViewport;
    const lo = Math.max(pane.top, vv.offsetTop), hi = Math.min(pane.bottom, vv.offsetTop + vv.height);
    const x = r.left + r.width / 2;
    let rows = 0;
    for (let y = Math.floor(r.top); y < Math.ceil(r.bottom); y++) { const e = document.elementFromPoint(x, y); if (e && btn.contains(e)) rows++; }
    const hit = document.elementFromPoint(x, r.top + r.height / 2);
    return { top: r.top, bottom: r.bottom, lo, hi, rows, h: r.height, inView: r.top >= lo - 1 && r.bottom <= hi + 1,
      hit: !!hit && btn.contains(hit), disabled: btn.disabled };
  })()"""

  def assert_reachable(self, c, msg):
    r = c.eval(self.REACH)
    self.assertTrue(r['inView'] and r['hit'] and r['rows'] >= r['h'] - 2 and not r['disabled'], f'{msg}: Send not tappable {r}')
    return r

  @staticmethod
  def touch(c, selector):
    x, y = c.eval(f"""(() => {{ const r = document.querySelector({json.dumps(selector)}).getBoundingClientRect();
      return [r.left + r.width / 2, r.top + r.height / 2]; }})()""")
    c.send('Input.dispatchTouchEvent', {'type': 'touchStart', 'touchPoints': [{'x': x, 'y': y}]})
    c.send('Input.dispatchTouchEvent', {'type': 'touchEnd', 'touchPoints': []})

  def stage_png(self, c, n=1):
    paths = []
    for k in range(n):
      path = os.path.join(self.tmp, f'tiny-48-{k}.png')
      if not os.path.exists(path):
        with open(path, 'wb') as fh:
          fh.write(png_bytes(48, 48 + k))
      paths.append(path)
    root = c.send('DOM.getDocument', {'depth': 0})['root']['nodeId']
    field = c.send('DOM.querySelector', {'nodeId': root, 'selector': '#compose-files'})['nodeId']
    c.send('DOM.setFileInputFiles', {'nodeId': field, 'files': paths})
    c.wait_for(f"S.staged.length === {n} && S.staged.every((x) => !!x.image?.id) && !document.getElementById('compose-send').disabled", timeout=8)

  def test_r3_staged_image_keeps_send_tappable_after_blur_and_refocus(self):
    import tempfile
    self.tmp = tempfile.mkdtemp(prefix='t378r3-')
    proxy = QAProxy(self.home)
    self.addCleanup(proxy.close)
    cases = ((844, 390, 175, False), (844, 390, 175, True), (390, 844, 155, False), (390, 844, 155, True),
             (390, 844, 220, False), (390, 844, 220, True))
    guests = [self.new_guest(f'r3guest{i}') for i in range(len(cases))]
    for i, (w, h, vvh, sticky) in enumerate(cases):
      with self.subTest(w=w, h=h, visible=vvh, sticky=sticky):
        pid, name = guests[i], f'r3guest{i}'
        c = self.phone(proxy, w, h, 'dark' if i % 2 else 'light')
        c.eval(f'{self.KB_SIM}({vvh}, {json.dumps(sticky)})')
        self.open_pending(c, 'direct', pid, name)
        c.wait_for("document.documentElement.dataset.kb === '1'", timeout=3)
        c.send('Input.insertText', {'text': f'With a picture {i}'})
        self.stage_png(c)
        c.eval("document.getElementById('compose-body').focus()")
        self.assert_reachable(c, 'before the first Send')
        # 1. First tap: held, the keyboard closes (or stays), the notice is whole and Send still tappable.
        self.touch(c, '#compose-send')
        c.wait_for("document.activeElement?.id === 'dm-notice'", timeout=3)
        if not sticky:
          c.wait_for("!document.documentElement.dataset.kb", timeout=3)
        c.wait_for('dmNoticeReadable()', timeout=3)
        import time as _t
        _t.sleep(0.45)
        self.assert_reachable(c, 'held')
        self.assertTrue(c.eval('dmNoticeReadable()'))
        self.assertEqual(c.eval("document.getElementById('dm-notice').querySelector('span').textContent"), NOTICE)
        self.assertEqual(c.eval('S.staged.length'), 1)
        attached = c.eval("[...document.querySelectorAll('#compose-fit, #dm-draft-chip')].filter((e) => e.getClientRects().length).map((e) => e.textContent).join(' ')")
        self.assertIn('1 image', attached)
        if i == 0:
          self.shot(c, f'r3-held-{w}x{h}-{vvh}')
        # 2. Back to edit (Escape, then a tap on the draft): Send stays tappable and nothing is sent.
        for kind in ('keyDown', 'keyUp'):
          c.send('Input.dispatchKeyEvent', {'type': kind, 'key': 'Escape', 'code': 'Escape', 'windowsVirtualKeyCode': 27})
        c.wait_for("document.activeElement?.id === 'compose-body'", timeout=3)
        c.wait_for("document.documentElement.dataset.kb === '1'", timeout=3)
        _t.sleep(0.4)
        self.assert_reachable(c, 'editing after Escape')
        self.assertEqual(c.eval("document.getElementById('compose-body').value"), f'With a picture {i}')
        c.eval("document.getElementById('dm-notice').focus()")
        _t.sleep(0.4)
        self.touch(c, '#dm-draft-chip' if c.eval("!!document.getElementById('dm-draft-chip')?.getClientRects().length") else '#compose-body')
        c.wait_for("document.activeElement?.id === 'compose-body'", timeout=3)
        _t.sleep(0.4)
        self.assert_reachable(c, 'editing after a tap')
        self.assertEqual(self.dm_messages(pid)[1], [])
        # 3. Send from editing: held again unless the notice was already read; then one send with the picture.
        self.touch(c, '#compose-send')
        _t.sleep(0.6)
        if c.eval('S.conv?.id == null'):
          # Escape came before the notice had stayed readable: held again, still tappable, still nothing sent.
          self.assertEqual(c.eval('document.activeElement?.id'), 'dm-notice')
          self.assert_reachable(c, 'held again')
          self.assertEqual(self.dm_messages(pid)[1], [])
          c.wait_for('!!DMN.gate?.seen', timeout=4)
          self.assert_reachable(c, 'held again, read')
          self.touch(c, '#compose-send')
        c.wait_for('S.conv?.id != null', timeout=8)
        _t.sleep(0.5)
        cv, msgs = self.dm_messages(pid)
        self.assertEqual([m['body'] for m in msgs], [f'With a picture {i}'])
        self.assertEqual(len(msgs[0].get('attachments') or []), 1, msgs[0])
        self.assertEqual(sorted(m['kind'] for m in cv['members']), ['guest', 'owner'])
        c.close()

  def test_r3_notice_never_pushes_send_out_in_plain_layouts(self):
    import tempfile
    self.tmp = tempfile.mkdtemp(prefix='t378r3p-')
    proxy = QAProxy(self.home)
    self.addCleanup(proxy.close)
    pid = self.new_guest('r3plain')
    for w, h in ((844, 390), (390, 844), (1440, 900)):
      with self.subTest(w=w, h=h):
        c = self.phone(proxy, w, h) if w < 1000 else self.page(proxy.base, w, h, 'light')
        if w >= 1000:
          c.wait_for('!!S.board && !!document.querySelector("#conv-list .conv-row")', timeout=15)
        c.eval(f'openWithHuman(personById({pid}))')
        c.wait_for('S.conv?.kind === "human_dm" && !document.getElementById("composer").hidden', timeout=8)
        c.eval("(() => { const b = document.getElementById('compose-body'); b.focus(); b.value = 'Plain'; b.dispatchEvent(new Event('input', { bubbles: true })); })()")
        self.stage_png(c)
        import time as _t
        _t.sleep(0.4)
        self.assert_reachable(c, f'plain {w}x{h}')
        c.close()


  # --- R4 (#3800, #3801): the attachment count stays visible ahead of a long folded draft ---
  LONG_DRAFT = 'Please check the revised schedule before our meeting tomorrow.'
  CHIP = """(() => {
    const chip = document.getElementById('dm-draft-chip'), count = chip.querySelector('.dm-draft-count');
    const text = chip.querySelector('.dm-draft-text'), cr = chip.getBoundingClientRect(), cs = getComputedStyle(chip);
    const inner = { left: cr.left + parseFloat(cs.paddingLeft) + parseFloat(cs.borderLeftWidth),
                    right: cr.right - parseFloat(cs.paddingRight) - parseFloat(cs.borderRightWidth) };
    const pane = chip.closest('.conv-view').getBoundingClientRect(), vv = window.visualViewport;
    let cnt = null;
    if (count) { const range = document.createRange(); range.selectNodeContents(count); const b = range.getBoundingClientRect();
      const x = b.left + b.width / 2, y = b.top + b.height / 2, hit = document.elementFromPoint(x, y);
      cnt = { left: b.left, right: b.right, top: b.top, bottom: b.bottom, text: count.textContent, hit: !!hit && count.contains(hit) }; }
    return { shown: !!chip.getClientRects().length, label: chip.getAttribute('aria-label'), text: chip.textContent, inner,
      top: cr.top, bottom: cr.bottom, lo: Math.max(pane.top, vv.offsetTop), hi: Math.min(pane.bottom, vv.offsetTop + vv.height),
      paneL: pane.left, paneR: pane.right, cnt, cut: text.scrollWidth > text.clientWidth };
  })()"""

  def test_r4_count_stays_visible_ahead_of_a_long_folded_draft(self):
    import tempfile
    import time as _t
    self.tmp = tempfile.mkdtemp(prefix='t378r4-')
    proxy = QAProxy(self.home)
    self.addCleanup(proxy.close)
    for n, label in ((1, '1 image'), (2, '2 images'), (0, '')):
      with self.subTest(files=n):
        pid, name = self.new_guest(f'r4guest{n}'), f'r4guest{n}'
        c = self.phone(proxy, 390, 844, 'dark' if n == 2 else 'light')
        c.eval(f'{self.KB_SIM}(155, true)')
        self.open_pending(c, 'direct', pid, name)
        c.wait_for("document.documentElement.dataset.kb === '1'", timeout=3)
        c.send('Input.insertText', {'text': self.LONG_DRAFT})
        if n:
          self.stage_png(c, n)
          c.eval("document.getElementById('compose-body').focus()")
        self.touch(c, '#compose-send')
        c.wait_for("document.activeElement?.id === 'dm-notice' && dmNoticeReadable()", timeout=3)
        _t.sleep(0.4)
        self.assert_reachable(c, 'held')
        if not n and not c.eval("!!document.getElementById('dm-draft-chip')?.getClientRects().length"):
          # No file: the held layout fits with the draft box itself, so nothing folds; the chip label stays plain.
          self.assertEqual(c.eval("document.getElementById('compose-body').value"), self.LONG_DRAFT)
          self.assertTrue(c.eval("!!document.getElementById('compose-body').getClientRects().length"))
          c.eval('dmDraftChip()')
        ch = c.eval(self.CHIP)
        self.assertTrue(ch['shown'] or not n, ch)
        self.assertTrue(ch['top'] >= ch['lo'] - 1 and ch['bottom'] <= ch['hi'] + 1, ch)
        if n:
          k = ch['cnt']
          self.assertEqual(k['text'], label + ' ·', ch)
          self.assertTrue(ch['text'].startswith(label + ' ·'), ch)
          self.assertEqual(ch['label'], f'Edit draft, {label}', ch)
          # Whole count rendered inside the chip's content box, the pane and the visible viewport, and on top.
          self.assertGreaterEqual(k['left'], ch['inner']['left'] - 0.5, ch)
          self.assertLessEqual(k['right'], ch['inner']['right'] + 0.5, ch)
          self.assertTrue(k['left'] >= ch['paneL'] and k['right'] <= ch['paneR'], ch)
          self.assertTrue(k['top'] >= ch['lo'] - 1 and k['bottom'] <= ch['hi'] + 1, ch)
          self.assertTrue(k['hit'], ch)
          self.assertTrue(ch['cut'], 'the long draft preview is the part cut short')
        else:
          self.assertIsNone(ch['cnt'], ch)
          self.assertEqual(ch['label'], 'Edit draft', ch)
          self.assertEqual(ch['text'], 'Draft: ' + self.LONG_DRAFT, ch)
        if n == 1:
          self.shot(c, 'r4-chip-390x844-155')
        # Refocus through the chip keeps draft and files; the intentional Send goes out once with them.
        c.wait_for('!!DMN.gate?.seen', timeout=4)
        chip_on = c.eval("!!document.getElementById('dm-draft-chip')?.getClientRects().length")
        self.touch(c, '#dm-draft-chip' if chip_on else '#compose-body')
        c.wait_for("document.activeElement?.id === 'compose-body'", timeout=3)
        self.assertEqual(c.eval("document.getElementById('compose-body').value"), self.LONG_DRAFT)
        self.assertEqual(c.eval('S.staged.length'), n)
        self.assert_reachable(c, 'editing')
        self.assertEqual(self.dm_messages(pid)[1], [])
        self.touch(c, '#compose-send')
        c.wait_for('S.conv?.id != null', timeout=8)
        _t.sleep(0.5)
        cv, msgs = self.dm_messages(pid)
        self.assertEqual([m['body'] for m in msgs], [self.LONG_DRAFT])
        self.assertEqual(len(msgs[0].get('attachments') or []), n, msgs[0])
        self.assertEqual(sorted(m['kind'] for m in cv['members']), ['guest', 'owner'])
        c.close()


if __name__ == '__main__':
  unittest.main()
