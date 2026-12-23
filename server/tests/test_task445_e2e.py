"""Task #445: the Guests access picker. Drawn checkboxes, a small Edit widgets switch, and an agent list that floats.

From 640px up the agent list is a top-layer popover: opening it never moves the row, and the clipped table can't cut it.
Below that it opens inline. A toggle inside it updates in place, so the list keeps its nodes and scroll position.
"""
import json
import os
import unittest

import test_board_e2e as board
from cdp import Chrome

FRAMES = "new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(() => requestAnimationFrame(done))))"
# Colours as painted: any CSS colour through a canvas, stacked over every ancestor's background.
PAINT = """
  const cx = Object.assign(document.createElement('canvas'), { width: 1, height: 1 }).getContext('2d', { willReadFrequently: true });
  const paint = (layers) => { cx.clearRect(0, 0, 1, 1); for (const l of layers) { cx.fillStyle = l; cx.fillRect(0, 0, 1, 1); } return [...cx.getImageData(0, 0, 1, 1).data].slice(0, 3); };
  const under = (el) => { const out = []; for (let e = el; e; e = e.parentElement) out.unshift(getComputedStyle(e).backgroundColor); return ['#fff', ...out]; };
  const lum = (rgb) => { const [r, g, b] = rgb.map((v) => { v /= 255; return v <= .04045 ? v / 12.92 : ((v + .055) / 1.055) ** 2.4; }); return .2126 * r + .7152 * g + .0722 * b; };
  const ratio = (a, b) => { const [x, y] = [lum(a), lum(b)].sort((m, n) => n - m); return (x + .05) / (y + .05); };
  const text = (el) => ratio(paint([...under(el), getComputedStyle(el).color]), paint(under(el)));
  const edge = (el) => ratio(paint([...under(el.parentElement), getComputedStyle(el).borderTopColor]), paint(under(el.parentElement)));
"""


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task445E2E(unittest.TestCase):
  click = board.WiredBoardTests.board_click
  board_click = board.WiredBoardTests.board_click
  point = staticmethod(board.WiredBoardTests.board_point)
  key = staticmethod(board.WiredBoardTests.board_key)

  @classmethod
  def setUpClass(cls):
    home = cls.home = board.SeededBoard()
    cls.addClassCleanup(home.close)
    home.seed()
    cls.gid = home.seed_guests()['people']['alice'][1]['principal_id']
    cls.proxy = board.QAProxy(home)
    cls.addClassCleanup(cls.proxy.close)
    for i in range(6):
      home.owner.call('POST', '/api/v1/projects', {'name': f'Scope {i + 1}'})
    for name in ('Atlas', 'Birch', 'Cedar', 'Delta', 'Ember', 'Fjord', 'Nova'):   # a list longer than its box
      home.join('x-' + name.lower(), name, 'build-box', 'claude')
    cls.pid = home.project_id

  # --- helpers -----------------------------------------------------------------------------------------------------

  def page(self, width=1440, height=900, theme='light', coarse=False):
    c = Chrome().open_page(width, height, mobile=width < 640 or coarse)
    self.addCleanup(c.close)
    c.send('Emulation.setEmulatedMedia', {'features': [{'name': 'prefers-color-scheme', 'value': theme}]})
    board.qa_shots._start(c, self.proxy.base)
    c.eval("setTab('guests'); true")
    c.wait_for("!!document.querySelector('#guest-admin-content .guest-invite-toggle')", timeout=10)
    return c

  def invite(self, c, listed=True):
    """Open the invite form, share the seeded project; optionally choose Listed agents and close the list it opens."""
    self.click(c, '.guest-invite-toggle')
    self.row = f'#guest-invite-panel tr.grant-project-row[data-project-id="{self.pid}"]'
    c.wait_for(f"!!document.querySelector({json.dumps(self.row)})", timeout=5)
    c.eval(f"document.querySelector({json.dumps(self.row + ' input[type=checkbox]')}).click(); true")
    c.wait_for(f"!!document.querySelector({json.dumps(self.row + ' .grant-wake-select')})", timeout=5)
    if listed:
      self.pick_listed(c, self.row)
      c.eval(f"document.querySelector({json.dumps(self.row + ' .grant-agents')}).open = false; true")
      self.closed(c)
    return self.row

  def pick_listed(self, c, row):
    c.eval(f"(() => {{ const s = document.querySelector({json.dumps(row + ' .grant-wake-select')}); s.closest('.lyra-select').querySelector('.select-trigger').focus();"
           " s.value = 'listed'; s.dispatchEvent(new Event('change', { bubbles: true })); return true; })()")
    c.wait_for(f"!!document.querySelector({json.dumps(row + ' .grant-agents[open]')})", timeout=5)
    c.eval(f"{FRAMES}.then(() => true)")

  def opened(self, c):
    c.wait_for("!!document.querySelector('.grant-agents-pop:popover-open')", timeout=5)
    c.eval(f"{FRAMES}.then(() => true)")

  def closed(self, c):
    c.wait_for("!document.querySelector('.grant-agents-pop:popover-open') && !document.querySelector('.grant-agents[open]')", timeout=5)

  def active(self, c):
    return c.eval("(() => { const a = document.activeElement; return a.dataset.grantFocus || a.className || a.tagName; })()")

  def rect(self, c, sel):
    return c.eval(f"(() => {{ const r = document.querySelector({json.dumps(sel)}).getBoundingClientRect(); return {{ x: r.x, y: r.y, w: r.width, h: r.height, b: r.bottom, r: r.right }}; }})()")

  def clean(self, c):
    self.assertEqual(c.console_problems(), [])

  # --- 1. The list floats ------------------------------------------------------------------------------------------

  def test_01_list_floats_unclipped_and_the_row_never_moves(self):
    for width, height, theme in ((1440, 900, 'light'), (1440, 900, 'dark'), (1280, 800, 'light'), (1280, 800, 'dark')):
      with self.subTest(width=width, theme=theme):
        c = self.page(width, height, theme)
        row = self.invite(c)
        trig = row + ' .grant-agents-sum'
        self.point(c, trig)
        before, table = self.rect(c, row), self.rect(c, '#guest-invite-panel .grant-table-wrap')
        flash = c.eval(f"(() => {{ const d = document.querySelector({json.dumps(row + ' .grant-agents')}); d.open = true; const n = d.querySelector('.grant-agents-pop').getClientRects().length; d.open = false; return n; }})()")
        self.assertEqual(flash, 0)                               # nothing is drawn before it has a place
        self.closed(c)
        t0 = self.rect(c, trig)
        self.click(c, trig)
        self.opened(c)
        self.assertEqual(self.rect(c, row), before)
        self.assertEqual(self.rect(c, trig), t0)
        self.assertEqual(self.rect(c, '#guest-invite-panel .grant-table-wrap'), table)
        info = c.eval(f"""(() => {{ {PAINT}
          const row = document.querySelector({json.dumps(row)}), pop = row.querySelector('.grant-agents-pop'), list = pop.querySelector('.grant-agents-list');
          const p = pop.getBoundingClientRect(), t = row.querySelector('.grant-agents-sum').getBoundingClientRect(), l = list.getBoundingClientRect();
          const wrap = row.closest('.grant-table-wrap').getBoundingClientRect(), i = 13;
          const hit = [[p.left + i, p.top + i], [p.right - i, p.top + i], [p.left + i, p.bottom - i], [p.right - i, p.bottom - i]]
            .map(([x, y]) => pop.contains(document.elementFromPoint(x, y)));
          const rows = [...list.querySelectorAll('.grant-check')], off = list.querySelector('input:not(:checked)');
          return {{ hit, inside: p.left >= 7 && p.right <= innerWidth - 7 && p.top >= 7 && p.bottom <= innerHeight - 7,
            pastTable: p.right > wrap.right || p.bottom > wrap.bottom || p.top < wrap.top, gap: Math.min(Math.abs(p.top - t.bottom), Math.abs(t.top - p.bottom)),
            rowH: rows.map((r) => r.getBoundingClientRect().height), listH: l.height, scrolls: list.scrollHeight > list.clientHeight,
            faces: rows.every((r) => r.querySelector('.avatar') && !r.querySelector('[data-agent-avatar-id]')),
            trigger: text(row.querySelector('.grant-agents-sum')), name: text(rows[0].querySelector('.grant-agent-name')), count: text(pop.querySelector('.grant-agents-count')),
            all: text(pop.querySelector('.grant-agents-act')), edit: text(row.querySelector('.grant-edit-check span')), badge: text(row.querySelector('.grant-badge')),
            box: edge(off), wakeMid: t.top + t.height / 2 }}; }})()""")
        self.assertEqual(info['hit'], [True] * 4, info)
        self.assertTrue(info['inside'] and info['scrolls'] and info['faces'], info)
        self.assertAlmostEqual(info['gap'], 4, delta=.6)
        self.assertTrue(all(29.5 <= h <= 32 for h in info['rowH']), info)
        self.assertLessEqual(info['listH'], 240.5, info)
        for k in ('trigger', 'name', 'count', 'all', 'edit', 'badge'):
          self.assertGreaterEqual(info[k], 4.5, (k, info))
        self.assertGreaterEqual(info['box'], 3, info)
        # Checked: the tonal trigger and the filled box.
        c.eval(f"document.querySelector({json.dumps(row + ' .grant-agents-list input')}).click(); true")
        c.eval("new Promise((done) => setTimeout(done, 200)).then(() => true)")   # the .12s colour change
        on = c.eval(f"""(() => {{ {PAINT}
          const row = document.querySelector({json.dumps(row)}), cb = row.querySelector('.grant-agents-list input:checked');
          return {{ trigger: text(row.querySelector('.grant-agents-sum')), box: edge(cb), tick: ratio([255, 255, 255], paint([getComputedStyle(cb).backgroundColor])),
            name: text(cb.closest('label').querySelector('.grant-agent-name')) }}; }})()""")
        for k, floor in (('trigger', 4.5), ('name', 4.5), ('box', 3), ('tick', 4.5)):
          self.assertGreaterEqual(on[k], floor, (k, on))
        # One line on the wide row, two on the narrower one; the project name stays readable on both.
        line = c.eval(f"(() => {{ const r = document.querySelector({json.dumps(row)}), n = r.querySelector('.grant-project-name'), m = (s) => {{ const b = r.querySelector(s).getBoundingClientRect(); return b.top + b.height / 2; }};"
                      " return { cut: n.scrollWidth > n.clientWidth, wake: m('.grant-wake .select-trigger') - m('.grant-agents-sum'), edit: m('.grant-edit-check') - m('.grant-badge'), name: m('.grant-project-name') - m('.grant-agents-sum') }; })()")
        self.assertFalse(line['cut'], line)
        for k in ('wake', 'edit', 'name'):
          self.assertAlmostEqual(line[k], 0, delta=2, msg=str(line))
        self.clean(c)

  def test_02_follows_its_button_flips_and_leaves_with_it(self):
    c = self.page(1440, 700)
    row = self.invite(c)
    self.click(c, row + ' .grant-agents-sum')
    self.opened(c)
    # Scroll the page under the open list, by hand, a step at a time.
    state = f"""(() => {{ const row = document.querySelector({json.dumps(row)}), pop = row.querySelector('.grant-agents-pop'), p = pop.getBoundingClientRect(), t = row.querySelector('.grant-agents-sum').getBoundingClientRect();
      return {{ open: pop.matches(':popover-open'), side: p.top >= t.bottom ? 'below' : p.bottom <= t.top ? 'above' : 'over', gap: p.top >= t.bottom ? p.top - t.bottom : t.top - p.bottom,
        dx: p.left - t.left, inside: p.top >= 7 && p.bottom <= innerHeight - 7, y: t.top }}; }})()"""
    scroller = f"(() => {{ let e = document.querySelector({json.dumps(row)}); while (e && !(/auto|scroll/.test(getComputedStyle(e).overflowY) && e.scrollHeight > e.clientHeight + 5)) e = e.parentElement; return e || document.scrollingElement; }})()"
    seen = set()
    for target in (560, 480, 380, 300, 220, 160):                # the button's height on screen
      c.eval(f"(() => {{ const s = {scroller}; s.scrollTop += document.querySelector({json.dumps(row + ' .grant-agents-sum')}).getBoundingClientRect().top - {target}; return {FRAMES}.then(() => true); }})()")
      st = c.eval(state)
      if not st['open']:
        break
      self.assertNotEqual(st['side'], 'over', st)
      self.assertAlmostEqual(st['gap'], 4, delta=.6, msg=str(st))
      self.assertTrue(st['inside'], st)
      seen.add(st['side'])
    self.assertEqual(seen, {'above', 'below'}, st)
    # Filtering shortens the list, but it stays on the side where it opened.
    c.eval(f"(() => {{ const s = {scroller}; s.scrollTop += document.querySelector({json.dumps(row + ' .grant-agents-sum')}).getBoundingClientRect().top - 480; return {FRAMES}.then(() => true); }})()")
    self.assertEqual(c.eval(state)['side'], 'above')
    c.eval("(() => { const f = document.querySelector('.grant-agents-pop:popover-open .grant-agents-filter'); f.value = 'nova'; f.dispatchEvent(new Event('input')); return true; })()")
    st = c.eval(state)
    self.assertEqual((st['side'], round(st['gap'])), ('above', 4), st)
    # Out of view: the list goes too, instead of floating over nothing.
    c.eval(f"(() => {{ const s = {scroller}; s.scrollTop += 2000; return {FRAMES}.then(() => true); }})()")
    self.assertLess(c.eval(state)['y'], 60)
    self.closed(c)
    self.clean(c)

  def test_03_resize_keeps_it_on_screen_and_phone_width_goes_inline(self):
    c = self.page(1440, 900)
    row = self.invite(c)
    self.click(c, row + ' .grant-agents-sum')
    self.opened(c)
    c.send('Emulation.setDeviceMetricsOverride', {'width': 1440, 'height': 560, 'deviceScaleFactor': 1, 'mobile': False})
    c.eval(f"{FRAMES}.then(() => true)")
    p = c.eval("(() => { const p = document.querySelector('.grant-agents-pop:popover-open')?.getBoundingClientRect(); return p && [p.top, innerHeight - p.bottom]; })()")
    self.assertTrue(p and min(p) >= 7, p)
    c.send('Emulation.setDeviceMetricsOverride', {'width': 600, 'height': 900, 'deviceScaleFactor': 1, 'mobile': False})
    self.closed(c)
    c.wait_for(f"!document.querySelector({json.dumps(row + ' .grant-agents-pop')}).popover", timeout=5)
    c.send('Emulation.setDeviceMetricsOverride', {'width': 1440, 'height': 900, 'deviceScaleFactor': 1, 'mobile': False})
    c.wait_for(f"document.querySelector({json.dumps(row + ' .grant-agents-pop')}).popover === 'manual'", timeout=5)
    self.clean(c)

  # --- 2. Toggling inside it ---------------------------------------------------------------------------------------

  def test_04_toggles_update_in_place_and_all_clear_follow_the_filter(self):
    c = self.page()
    row = self.invite(c)
    self.click(c, row + ' .grant-agents-sum')
    self.opened(c)
    q = json.dumps(row)
    get = f"""(() => {{ const r = document.querySelector({q}), l = r.querySelector('.grant-agents-list');
      return {{ kept: r.__mark === 1 && l.__mark === 1, top: l.scrollTop, sum: r.querySelector('.grant-agents-sum').textContent, tonal: r.querySelector('.grant-agents-sum').classList.contains('has-agents'),
        label: r.querySelector('.grant-agents-sum').getAttribute('aria-label'), count: r.querySelector('.grant-agents-count').textContent, open: !!r.querySelector('.grant-agents-pop:popover-open'),
        on: [...l.querySelectorAll('input:checked')].map((b) => b.closest('label').querySelector('.grant-agent-name').textContent) }}; }})()"""
    c.eval(f"(() => {{ const r = document.querySelector({q}), l = r.querySelector('.grant-agents-list'); r.__mark = l.__mark = 1; l.scrollTop = 1e4; return true; }})()")
    top = c.eval(get)['top']
    self.assertGreater(top, 40)
    x, y = c.eval(f"(() => {{ const b = [...document.querySelectorAll({json.dumps(row + ' .grant-agents-list .grant-check')})].at(-2).getBoundingClientRect(); return [b.x + b.width / 2, b.y + b.height / 2]; }})()")
    names = c.eval(f"[...document.querySelectorAll({json.dumps(row + ' .grant-agent-name')})].map((n) => n.textContent)")
    for want in ([names[-2]], []):
      for kind in ('mousePressed', 'mouseReleased'):
        c.send('Input.dispatchMouseEvent', {'type': kind, 'x': x, 'y': y, 'button': 'left', 'clickCount': 1})
      c.eval(f"{FRAMES}.then(() => true)")
      st = c.eval(get)
      self.assertEqual((st['on'], st['top'], st['kept'], st['open']), (want, top, True, True), st)
      self.assertEqual((st['sum'], st['tonal'], st['count']), ('1 agent', True, '1 selected') if want else ('Pick agents', False, '0 selected'))
      self.assertTrue(st['label'].endswith(f': {len(want)}'), st)
    # The filter matches names and handles; All and Clear touch only what it shows.
    typed = lambda text: c.eval(f"(() => {{ const f = document.querySelector({json.dumps(row + ' .grant-agents-filter')}); f.value = {json.dumps(text)}; f.dispatchEvent(new Event('input', {{ bubbles: true }})); return [...document.querySelectorAll({json.dumps(row + ' .grant-agents-list .grant-check:not([hidden])')})].map((n) => n.textContent.slice(1)); }})()")
    self.assertEqual(typed('x-de'), ['Delta'])
    self.assertEqual(typed('ATL'), ['Atlas'])
    acts = row + ' .grant-agents-act'
    self.click(c, acts + ':first-of-type')
    self.assertEqual(c.eval(get)['on'], ['Atlas'])
    typed('birch')
    self.click(c, acts + ':last-of-type')
    self.assertEqual(c.eval(get)['on'], ['Atlas'])
    self.assertEqual(typed('zzz'), [])
    self.assertEqual(c.eval(f"document.querySelector({json.dumps(row + ' .grant-agents-none')}).textContent"), 'No matching agents.')
    typed('')
    self.click(c, acts + ':first-of-type')
    st = c.eval(get)
    self.assertEqual((st['on'], st['sum'], st['kept']), (names, f'{len(names)} agents', True))
    w = self.rect(c, row + ' .grant-agents-sum')['w']
    self.click(c, acts + ':last-of-type')
    st = c.eval(get)
    self.assertEqual((st['on'], st['sum']), ([], 'Pick agents'))
    self.assertEqual(self.rect(c, row + ' .grant-agents-sum')['w'], w)   # so the row beside it stays put
    self.clean(c)

  def test_05_what_was_picked_is_what_is_saved(self):
    c = self.page()
    c.eval("(() => { window.__sent = []; const real = fetch; window.fetch = function (u, i) { if (i?.body && /admin\\/guests/.test(String(u.url || u))) window.__sent.push(JSON.parse(i.body)); return real.apply(this, arguments); }; return true; })()")
    row = self.invite(c)
    self.click(c, row + ' .grant-agents-sum')
    self.opened(c)
    ids = c.eval("[...S.board.agents].filter((a) => a.status === 'admitted' && a.kind !== 'guest').sort((a, b) => (a.display_name || a.handle).localeCompare(b.display_name || b.handle)).map((a) => a.id)")
    for i in (0, 2):
      self.click(c, f'{row} .grant-agents-list .grant-check:nth-child({i + 1})')
    self.key(c, 'Escape', 27)
    self.closed(c)
    self.click(c, row + ' .grant-edit-check')
    c.wait_for(f"document.querySelector({json.dumps(row + ' .grant-edit-check input')}).checked", timeout=5)
    self.click(c, '#guest-invite-panel button[type=submit]')
    c.wait_for("window.__sent.length === 1", timeout=8)
    self.assertEqual(c.eval("window.__sent[0].project_grants"),
                     [{'project_id': self.pid, 'wake': 'listed', 'agent_ids': sorted([ids[0], ids[2]]), 'edit_widget_state': 1}])
    self.clean(c)

  def test_11_edit_panel_keeps_an_unsaved_pick_and_sends_agents_alone(self):
    ids = sorted(a['id'] for a in self.home.owner.call('GET', '/api/v1/board')['agents'] if a.get('status') == 'admitted')
    self.home.owner.call('PATCH', f'/api/v1/admin/guests/{self.gid}', {
      'project_grants': [{'project_id': self.pid, 'wake': 'listed', 'agent_ids': [ids[0]]}], 'task_grants': []})
    c = self.page()
    card = f'#guest-admin-content .guest-card[data-guest-id="{self.gid}"]'
    row = f'{card} tr.grant-project-row[data-project-id="{self.pid}"]'
    c.wait_for(f"!!document.querySelector('{card} .guest-row-toggle')", timeout=10)
    self.click(c, card + ' .guest-row-toggle')
    c.wait_for(f"!!document.querySelector('{card} .guest-edit')", timeout=10)
    self.click(c, card + ' .guest-edit')
    c.wait_for(f"!!document.querySelector({json.dumps(row + ' .grant-agents-sum')})", timeout=8)
    self.assertEqual(c.eval(f"document.querySelector({json.dumps(row + ' .grant-agents-sum')}).textContent"), '1 agent')
    self.click(c, row + ' .grant-agents-sum')
    self.opened(c)
    self.click(c, f'{row} .grant-check:has([data-grant-focus="agent-p{self.pid}-{ids[1]}"])')
    # Opening the web address editor rebuilds the panel from its draft.
    c.eval(f"document.querySelector({json.dumps(row)}).__old = true; true")
    self.click(c, card + ' .guest-origin-edit')
    c.wait_for(f"document.querySelector({json.dumps(row)})?.__old !== true", timeout=5)
    self.closed(c)
    self.assertEqual(c.eval(f"document.querySelector({json.dumps(row + ' .grant-agents-sum')}).textContent"), '2 agents')
    self.click(c, card + ' .guest-access-actions .primary')
    c.wait_for(f"!document.querySelector('{card} .guest-access-editor')", timeout=8)
    saved = self.home.owner.call('GET', f'/api/v1/admin/guests/{self.gid}')['project_grants']
    self.assertEqual([(g['project_id'], g['wake'], sorted(g['agent_ids'])) for g in saved], [(self.pid, 'listed', ids[:2])])
    self.clean(c)

  # --- 3. Keyboard and dismissal -----------------------------------------------------------------------------------

  def test_06_keyboard(self):
    c = self.page()
    c.eval("(() => { window.__sent = 0; const real = fetch; window.fetch = function (u, i) { if (i?.method === 'POST' && /invites/.test(String(u.url || u))) window.__sent++; return real.apply(this, arguments); }; return true; })()")
    row = self.invite(c)
    trig, unread = f'agents-p{self.pid}', "!document.getElementById('unread-menu').hidden"
    first = c.eval(f"document.querySelector({json.dumps(row + ' .grant-agents-list input')}).dataset.grantFocus")
    second = c.eval(f"document.querySelectorAll({json.dumps(row + ' .grant-agents-list input')})[1].dataset.grantFocus")
    checked = lambda: c.eval(f"[...document.querySelectorAll({json.dumps(row + ' .grant-agents-list input:checked')})].map((b) => b.dataset.grantFocus)")
    c.eval(f"document.querySelector({json.dumps(row + ' .grant-agents-sum')}).focus(); true")
    self.key(c, 'ArrowDown', 40)                                 # opens, and starts in the filter
    self.opened(c)
    self.assertEqual(self.active(c), 'grant-agents-filter')
    self.key(c, 'ArrowDown', 40)
    self.assertEqual(self.active(c), first)
    c.send('Input.dispatchKeyEvent', {'type': 'keyDown', 'key': ' ', 'code': 'Space', 'text': ' ', 'windowsVirtualKeyCode': 32})
    c.send('Input.dispatchKeyEvent', {'type': 'keyUp', 'key': ' ', 'code': 'Space', 'windowsVirtualKeyCode': 32})
    self.assertEqual(checked(), [first])
    self.key(c, 'ArrowDown', 40)
    c.send('Input.dispatchKeyEvent', {'type': 'keyDown', 'key': 'Enter', 'code': 'Enter', 'text': '\r', 'windowsVirtualKeyCode': 13})
    c.send('Input.dispatchKeyEvent', {'type': 'keyUp', 'key': 'Enter', 'code': 'Enter', 'windowsVirtualKeyCode': 13})
    self.assertEqual((checked(), self.active(c)), ([first, second], second))
    ring = c.eval("(() => { const s = getComputedStyle(document.activeElement); return [s.outlineStyle, s.outlineWidth]; })()")
    self.assertEqual(ring, ['solid', '2px'])
    # A letter goes to the filter, not to a board shortcut. Enter there never submits the form around the picker.
    c.send('Input.dispatchKeyEvent', {'type': 'keyDown', 'key': 'n', 'code': 'KeyN', 'text': 'n', 'windowsVirtualKeyCode': 78})
    c.send('Input.dispatchKeyEvent', {'type': 'keyUp', 'key': 'n', 'code': 'KeyN', 'windowsVirtualKeyCode': 78})
    self.assertEqual(c.eval("[document.activeElement.className, document.activeElement.value]"), ['grant-agents-filter', 'n'])
    c.send('Input.dispatchKeyEvent', {'type': 'keyDown', 'key': 'Enter', 'code': 'Enter', 'text': '\r', 'windowsVirtualKeyCode': 13})
    self.assertTrue(self.active(c).startswith('agent-'))
    # Up from the first agent: filter, then All, Clear, and back to the button.
    for key, vk, want in (('ArrowUp', 38, 'filter'), ('ArrowUp', 38, 'All'), ('ArrowRight', 39, 'Clear'), ('ArrowLeft', 37, 'All'), ('ArrowUp', 38, trig)):
      self.key(c, key, vk)
      self.assertIn(want, c.eval("(() => { const a = document.activeElement; return [a.dataset.grantFocus, a.className, a.textContent].join(' '); })()"), key)
    # Escape and Tab both close it and return to the button; Tab must not open the unread menu.
    for key, vk in (('Escape', 27), ('Tab', 9)):
      if not c.eval("!!document.querySelector('.grant-agents-pop:popover-open')"):
        self.key(c, 'ArrowDown', 40)
        self.opened(c)
      self.key(c, key, vk)
      self.closed(c)
      self.assertEqual(self.active(c), trig, key)
      self.assertFalse(c.eval(unread), key)
    # Straight after choosing Listed agents the wake menu still has focus, and Escape closes the list from there.
    self.pick_listed(c, row)
    self.opened(c)
    self.assertIn('select-trigger', self.active(c))
    self.key(c, 'Escape', 27)
    self.closed(c)
    self.assertEqual(self.active(c), trig)
    self.assertEqual(c.eval("window.__sent"), 0)
    self.clean(c)

  def test_07_outside_click_other_controls_and_one_list_at_a_time(self):
    c = self.page()
    row = self.invite(c)
    other = '#guest-invite-panel tr.grant-project-row:not(.is-selected)'
    oid = c.eval(f"document.querySelector({json.dumps(other)}).dataset.projectId")
    other = f'#guest-invite-panel tr.grant-project-row[data-project-id="{oid}"]'
    c.eval(f"document.querySelector({json.dumps(other + ' input[type=checkbox]')}).click(); true")
    c.wait_for(f"!!document.querySelector({json.dumps(other + ' .grant-wake-select')})", timeout=5)
    self.click(c, row + ' .grant-agents-sum')
    self.opened(c)
    # Choosing Listed agents on another row leaves one list open: that row's.
    self.pick_listed(c, other)
    self.assertEqual(c.eval("[...document.querySelectorAll('.grant-agents[open]')].map((d) => d.closest('tr').dataset.projectId)"), [oid])
    self.assertEqual(c.eval("document.querySelectorAll('.grant-agents-pop:popover-open').length"), 1)
    # The same the other way round: the row just changed wins, wherever it sits in the table.
    c.eval(f"(() => {{ const s = document.querySelector({json.dumps(row + ' .grant-wake-select')}); s.value = 'all'; s.dispatchEvent(new Event('change', {{ bubbles: true }})); return true; }})()")
    self.click(c, other + ' .grant-agents-sum')
    if not c.eval(f"document.querySelector({json.dumps(other + ' .grant-agents')}).open"):
      self.click(c, other + ' .grant-agents-sum')
    self.opened(c)
    self.assertEqual(c.eval("[...document.querySelectorAll('.grant-agents[open]')].map((d) => d.closest('tr').dataset.projectId)"), [oid])
    self.pick_listed(c, row)
    self.assertEqual(c.eval("[...document.querySelectorAll('.grant-agents[open]')].map((d) => d.closest('tr').dataset.projectId)"), [str(self.pid)])
    # Redrawing the table keeps the open list open, more than once.
    for _ in range(2):
      c.eval(f"document.querySelector({json.dumps(row + ' .grant-toggle')}).click(); {FRAMES}.then(() => true)")
      self.opened(c)
    # A click on empty page, or focus moving on, closes it; a redraw in the same moment does not bring it back.
    self.click(c, '#guest-admin-content .guest-page-head .pane-title')
    self.closed(c)
    self.click(c, row + ' .grant-agents-sum')
    self.opened(c)
    c.eval(f"document.querySelector('#guest-invite-panel .grant-search').focus(); document.querySelector({json.dumps(row + ' .grant-toggle')}).click(); {FRAMES}.then(() => true)")
    self.closed(c)
    self.click(c, row + ' .grant-agents-sum')
    self.opened(c)
    # The click that dismisses it still does its own job.
    self.click(c, '#guest-invite-panel .guest-invite-live')
    self.closed(c)
    self.assertTrue(c.eval("document.querySelector('.guest-invite-live').checked"))
    # Its button closes it as well, and opening the wake menu beside it never leaves both up.
    self.click(c, row + ' .grant-agents-sum')
    self.opened(c)
    self.click(c, row + ' .grant-agents-sum')
    self.closed(c)
    self.click(c, row + ' .grant-agents-sum')
    self.opened(c)
    self.click(c, row + ' .grant-wake .select-trigger')
    self.closed(c)
    self.assertTrue(c.eval("!!document.querySelector('.select-menu')"))
    self.clean(c)

  # --- 4. Phone, touch, and the controls themselves ----------------------------------------------------------------

  def test_08_phone_opens_inline_with_44px_targets(self):
    for theme in ('light', 'dark'):
      with self.subTest(theme=theme):
        c = self.page(390, 844, theme)
        row = self.invite(c, listed=False)
        self.pick_listed(c, row)
        info = c.eval(f"""(() => {{ {PAINT}
          const row = document.querySelector({json.dumps(row)}), pop = row.querySelector('.grant-agents-pop'), sum = row.querySelector('.grant-agents-sum'), meta = row.querySelector('.grant-meta');
          const h = (n) => Math.round(n.getBoundingClientRect().height), s = getComputedStyle(meta), p = pop.getBoundingClientRect(), t = sum.getBoundingClientRect();
          const face = getComputedStyle(sum, '::before');
          return {{ float: pop.popover, room: meta.clientWidth - parseFloat(s.paddingLeft) - parseFloat(s.paddingRight) - p.width, below: p.top >= t.bottom - 1,
            left: sum.clientLeft + Math.abs(t.left - row.querySelector('.select-trigger').getBoundingClientRect().left),
            sum: h(sum), face: t.height - parseFloat(face.top) - parseFloat(face.bottom), rows: [...pop.querySelectorAll('.grant-check')].map(h), acts: [...pop.querySelectorAll('.grant-agents-act')].map(h),
            actW: [...pop.querySelectorAll('.grant-agents-act')].map((n) => n.getBoundingClientRect().width), filter: h(pop.querySelector('.grant-agents-filter')), font: parseFloat(getComputedStyle(pop.querySelector('.grant-agents-filter')).fontSize),
            edit: h(row.querySelector('.grant-edit-check')), box: edge(pop.querySelector('input[type=checkbox]:not(:checked)')), name: text(pop.querySelector('.grant-agent-name')),
            focus: document.activeElement.className, over: document.documentElement.scrollWidth > innerWidth + 1 || row.scrollWidth > row.clientWidth + 1 }}; }})()""")
        self.assertIsNone(info['float'], info)
        self.assertTrue(info['below'] and not info['over'], info)
        self.assertLess(abs(info['room']), 1.5, info)
        self.assertLess(info['left'], .6, info)
        self.assertEqual(info['face'], 34, info)
        for k in ('sum', 'filter', 'edit'):
          self.assertGreaterEqual(info[k], 44, (k, info))
        for k in ('rows', 'acts', 'actW'):
          self.assertGreaterEqual(min(info[k]), 44, (k, info))
        self.assertGreaterEqual(info['font'], 16, info)          # smaller text makes iOS zoom the page
        self.assertGreaterEqual(info['box'], 3, info)
        self.assertGreaterEqual(info['name'], 4.5, info)
        # Tapping toggles in place, and the button closes it again.
        x, y = self.point(c, row + ' .grant-agents-list .grant-check')
        c.tap(x, y)
        c.wait_for(f"document.querySelector({json.dumps(row + ' .grant-agents-sum')}).textContent === '1 agent'", timeout=5)
        self.assertTrue(c.eval(f"document.querySelector({json.dumps(row + ' .grant-agents')}).open"))
        x, y = self.point(c, row + ' .grant-agents-sum')
        c.tap(x, y)
        self.closed(c)
        self.clean(c)

  def test_09_touch_tablet_floats_with_44px_rows(self):
    c = self.page(1024, 1100, 'dark', coarse=True)
    row = self.invite(c, listed=False)
    self.pick_listed(c, row)
    self.opened(c)
    hs = c.eval("(() => { const p = document.querySelector('.grant-agents-pop:popover-open'), h = (n) => n.getBoundingClientRect().height; return [...p.querySelectorAll('.grant-check, .grant-agents-act, .grant-agents-filter')].map(h).concat(h(p.parentNode.querySelector('.grant-agents-sum'))); })()")
    self.assertGreaterEqual(min(hs), 43.9, hs)
    for want in (False, True):                                   # tapped shut, then open: no keyboard over the list
      x, y = self.point(c, row + ' .grant-agents-sum')
      c.tap(x, y)
      (self.opened if want else self.closed)(c)
    self.assertNotIn('grant-agents-filter', self.active(c))
    self.clean(c)

  def test_10_checkbox_and_switch_states(self):
    c = self.page()
    row = self.invite(c, listed=False)
    c.eval(f"document.querySelector({json.dumps(row + ' .grant-toggle')}).click(); true")
    c.wait_for("!!document.querySelector('#guest-invite-panel tr.grant-task-row')", timeout=5)
    look = """(() => [...document.querySelectorAll('#guest-invite-panel .grant-table input[type=checkbox]')].map((b) => { const s = getComputedStyle(b), r = b.getBoundingClientRect(), t = getComputedStyle(b, '::before');
      return { sw: b.classList.contains('guest-switch'), w: r.width, h: r.height, look: s.appearance, tick: t.opacity, on: b.checked, off: b.disabled, bg: s.backgroundColor }; }))()"""
    boxes = c.eval(look)
    plain, switches = [b for b in boxes if not b['sw']], [b for b in boxes if b['sw']]
    self.assertTrue(plain and all((b['w'], b['h'], b['look']) == (16, 16, 'none') for b in plain), plain)
    self.assertTrue(all((b['tick'] == '1') == b['on'] for b in plain), plain)
    self.assertEqual([(b['w'], b['h'], b['look'], b['on']) for b in switches], [(26, 16, 'none', False)])
    covered = {b['bg'] for b in plain if b['off'] and b['on']}
    self.assertEqual(len(covered), 1)
    self.assertNotIn(covered.pop(), {b['bg'] for b in plain if not b['off'] and b['on']})   # greyed, not blue
    self.assertLessEqual(self.rect(c, row + ' .grant-edit-check')['h'], 28.5)
    # The count is plain text: no outline or fill of its own.
    self.assertEqual(c.eval(f"(() => {{ const s = getComputedStyle(document.querySelector({json.dumps(row + ' .grant-badge')})); return [s.borderTopColor, s.backgroundColor]; }})()"), ['rgba(0, 0, 0, 0)'] * 2)
    # High-contrast mode gets the system's own controls back.
    c.send('Emulation.setEmulatedMedia', {'features': [{'name': 'forced-colors', 'value': 'active'}]})
    self.assertEqual({b['look'] for b in c.eval(look)}, {'auto'})
    self.clean(c)


if __name__ == '__main__':
  unittest.main()
