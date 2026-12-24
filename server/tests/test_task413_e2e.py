"""Task #413 end-to-end tests in real headless Chrome (synthetic fixtures only).

Covers:
1. Lazy loading of widget-editor.js on Edit… click (absent on initial load).
2. Live & static Edit… modal (immediately after Rename… in Primary menu): Title + Rename override
   note, Summary N/500 counter, State | HTML tabs, Wrap toggle, active-bot revoke warning,
   unsaved-change Keep editing / Discard changes guard, heading focus on open, scoped Tab/Shift+Tab,
   and restoring focus to More on exit.
3. Collaborators dialog: switch label "Everyone in this chat can edit state", scoped options
   (internal gets Code + State; Guest capped at State), direct Collaborators… link from Editor
   preserving unsaved draft, and scoped Tab/Shift+Tab.
4. 2-context lease lock, takeover, displacement draft recovery (Copy draft / Review latest /
   Retry editing), controller API hot-swap rebase banner, and sign-out draft purge.
5. Reopen widget… confirmation (clean-slate notice, reset_public default off), inline & Atrium
   recovery without auto-launching/auto-focusing (Task #408), and hiding on permanent denial.
6. 390x844 mobile full-screen Editor (16px inputs, >=44px touch targets, 0 backdrop-filter).
"""

import json
import os
from pathlib import Path
import sys
import unittest

TESTS = Path(__file__).resolve().parent
for path in (TESTS.parent, TESTS, TESTS / 'js'):
  if str(path) not in sys.path:
    sys.path.insert(0, str(path))

import test_board_e2e as board  # noqa: E402
import test_task351_e2e as t351  # noqa: E402
import test_task402_e2e as t402  # noqa: E402
from cdp import Chrome  # noqa: E402

HTML_LIVE = """<!doctype html><html><head><title>Edit413</title></head>
<body style="margin:0;padding:10px;font-family:sans-serif">
<div id="out">v1</div>
<script>
  LyraWidget.on('state', (s) => {
    document.getElementById('out').textContent = s && s.public ? ('pub:' + JSON.stringify(s.public)) : 'empty';
  });
  window.addEventListener('load', () => LyraWidget.resize(120));
</script></body></html>"""

HTML_STATIC = '<!doctype html><html><head><title>Static413</title></head><body><p id="s">static-v1</p></body></html>'


def _key(c, key, code=None, vk=0, modifiers=0):
  t402._dispatch_key(c, key, code, vk, modifiers, None)


def _open_more(c, card_sel):
  c.eval(f'document.querySelector({json.dumps(card_sel)} + \' .lw-tool[aria-label="More"]\').click(), true')
  c.wait_for(f'!!document.querySelector({json.dumps(card_sel)} + " .lw-menu")', timeout=4)


def _click_menu_item(c, card_sel, label):
  clicked = c.eval(f"""(() => {{
    const m = document.querySelector({json.dumps(card_sel)} + ' .lw-menu');
    if (!m) return false;
    const btn = [...m.querySelectorAll('[role=menuitem]')].find((b) => b.textContent.trim() === {json.dumps(label)});
    if (!btn) return false;
    btn.click();
    return true;
  }})()""")
  if not clicked:
    raise AssertionError(f'menu item not found: {label}')


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task413WidgetEditReopenE2E(unittest.TestCase):
  click = board.WiredBoardTests.board_click
  setUp = t351.Task351E2E.setUp
  page = t351.Task351E2E.page
  open_conv = t351.Task351E2E.open_conv
  send_widget = t351.Task351E2E.send_widget
  card = t351.Task351E2E.card
  ready = t351.Task351E2E.ready
  clean = t351.Task351E2E.clean

  def _agent_page(self, handle, width=1440, height=900):
    aproxy = board.QAProxy(self.home, browser_auth=True)
    self.addCleanup(aproxy.close)
    c = Chrome().open_page(width, height, mobile=width < 640)
    self.addCleanup(c.close)
    c.navigate(aproxy.base + '/')
    c.wait_for("!document.querySelector('#login').hidden && document.activeElement.matches('#login-form input')", timeout=8)
    board.WiredBoardTests.board_signin(self, c, handle)
    return c

  def _make_extra_agent(self, name, role=None):
    st, res = self.owner.call('POST', '/api/v1/agents', {'handle': name, 'display_name': name.title()})
    if st not in (200, 201):
      raise AssertionError((st, res))
    pid = res['agent']['principal_id'] if 'agent' in res else res['principal_id']
    if role:
      with self.home.app.db.tx() as cx:
        cx.execute('UPDATE principals SET role=? WHERE id=?', (role, pid))
    return pid

  def test_lazy_editor_live_and_static_edit_collab_and_mobile(self):
    self.home.seed_guests()
    owner = self.home.owner
    ctrl = self.home.agents['dario']
    m_live = self.send_widget('dario', HTML_LIVE, 'live', title='LiveApp', summary='Initial live', public={'n': 1})
    m_static = self.send_widget('dario', HTML_STATIC, 'static', title='StaticApp', summary='Initial static')
    mid = m_live['id']
    smid = m_static['id']
    sel = self.card(mid)
    ssel = self.card(smid)

    # Set custom shared rename override so Editor notes it.
    owner.call('PUT', f'/api/v1/messages/{mid}/widget/name', {'name': 'SharedDisplay413'})
    # Issue active bot so HTML edit shows revoke warning.
    ctrl.call('POST', f'/api/v1/messages/{mid}/widget/bot', {
      'label': 'LiveBot413', 'scopes': ['read_state', 'write_public'], 'delivery_mode': 'bot_strict', 'ttl_seconds': 3600,
    })

    c = self.page(1440, 900, 'dark')
    self.open_conv(c, self.conv)
    c.wait_for(f'!!document.querySelector({json.dumps(sel)}) && !!document.querySelector({json.dumps(ssel)})', timeout=8)
    c.wait_for(f'!!document.querySelector({json.dumps(sel)} + " iframe")', timeout=8)

    # 1. widget-editor.js is NOT loaded eagerly on initial load.
    eager = c.eval('performance.getEntriesByType("resource").some((r) => r.name.includes("widget-editor.js"))')
    self.assertFalse(eager)

    # 2. Primary menu places Edit… immediately after Rename….
    _open_more(c, sel)
    items = c.eval(f'[...document.querySelectorAll({json.dumps(sel)} + " .lw-menu [role=menuitem]")].filter((b) => !b.closest("[hidden]")).map((b) => b.textContent.trim())')
    self.assertIn('Rename…', items, items)
    self.assertIn('Edit…', items, items)
    self.assertEqual(items.index('Edit…'), items.index('Rename…') + 1, items)

    # 3. Clicking Edit… lazy-loads widget-editor.js, opens modal, focuses heading.
    _click_menu_item(c, sel, 'Edit…')
    c.wait_for('!!document.querySelector("dialog.lw-editor-dlg[open]") && !document.querySelector(".lw-ed-input").disabled', timeout=8)
    loaded = c.eval('performance.getEntriesByType("resource").some((r) => r.name.includes("widget-editor.js"))')
    self.assertTrue(loaded)
    self.assertTrue(c.eval('document.activeElement.matches("dialog.lw-editor-dlg h2")'))
    # Rename override note is shown.
    note = c.eval('document.querySelector(".lw-ed-help").textContent')
    self.assertIn('SharedDisplay413', note)

    # Verify Summary counter updates and State|HTML tabs work + active-bot revoke warning appears on HTML change.
    c.eval("""(() => {
      const s = document.querySelector('.lw-ed-summary');
      s.value = 'Edited summary text';
      s.dispatchEvent(new Event('input', { bubbles: true }));
    })()""")
    self.assertEqual(c.eval('document.querySelector(".lw-ed-count").textContent'), '19/500')

    # Switch to HTML tab, toggle Wrap, edit HTML -> bot warning appears.
    c.eval('document.querySelector("[id$=-tab-html]").click()')
    c.wait_for('!document.querySelector("[id$=-panel-html]").hidden', timeout=3)
    c.eval('document.querySelector(".lw-ed-wrap").click()')
    self.assertEqual(c.eval('document.querySelector(".lw-ed-wrap").getAttribute("aria-pressed")'), 'true')
    self.assertTrue(c.eval('document.querySelector("textarea[id$=-html]").classList.contains("is-wrap")'))
    c.eval("""(() => {
      const h = document.querySelector('textarea[id$=-html]');
      h.value = '<!doctype html><html><body><b>UpdatedHTML</b></body></html>';
      h.dispatchEvent(new Event('input', { bubbles: true }));
    })()""")
    c.wait_for('!document.querySelector("[id$=-panel-html] .lw-ed-banner.is-warn").hidden', timeout=3)
    self.assertIn('LiveBot413', c.eval('document.querySelector("[id$=-panel-html] .lw-ed-banner.is-warn").textContent'))

    # 4. Direct Collaborators… link opens stacked Collaborators modal while preserving draft + Item 4 Tab cycle skips disabled Guests.
    peer_handle = next(h for h in ('iris', 'echo', 'kimi', 'codex') if h in self.home.agents)
    peer_id = self.home.app.db.one('SELECT id FROM principals WHERE handle=?', (peer_handle,))[0]
    with self.home.app.db.tx() as cx:
      cx.execute('UPDATE principals SET role=NULL WHERE id=?', (peer_id,))
      cx.execute('INSERT OR IGNORE INTO conversation_members(conversation_id, principal_id) VALUES (?, ?)', (self.conv, peer_id))
    c.eval('document.querySelector(".lw-ed-collab").click()')
    c.wait_for('document.querySelectorAll("dialog.lw-dlg[open]").length === 2 && !!document.querySelector(".lw-collab-all-label")', timeout=5)
    self.assertEqual(c.eval('document.querySelector(".lw-collab-all-label").textContent'), 'Everyone in this chat can edit state')
    c.wait_for('[...document.querySelectorAll(".lw-collab-effect option")].some((o) => o.textContent === "Code + State")', timeout=4)
    guest_has_code = c.eval("""[...document.querySelectorAll('.lw-collab-row')].some((r) => {
      const k = r.querySelector('.lw-collab-kind')?.textContent;
      return k === 'Guest' && [...r.querySelectorAll('option')].some((o) => o.textContent === 'Code + State');
    })""")
    self.assertFalse(guest_has_code)
    # Tab cycling walks enabled controls only (never disabled Guest select / hidden select.js element).
    visited = []
    for _ in range(10):
      _key(c, 'Tab', 'Tab', 9)
      info = c.eval("""(() => {
        const a = document.activeElement;
        return { tag: a?.tagName, cls: a?.className || '', lbl: a?.getAttribute('aria-label') || a?.textContent?.trim() || '', dis: !!a?.disabled, hid: a?.getAttribute('aria-hidden') === 'true' };
      })()""")
      self.assertFalse(info['dis'], info)
      self.assertFalse(info['hid'], info)
      visited.append(info['cls'] + ':' + info['lbl'])
    self.assertTrue(any('select-trigger' in v or 'lw-collab-effect' in v for v in visited), visited)
    self.assertTrue(any('lw-collab-everyone' in v for v in visited), visited)
    self.assertTrue(any('Cancel' in v for v in visited), visited)
    _key(c, 'Tab', 'Tab', 9, 1)  # Shift+Tab moves cleanly without trapping
    self.assertFalse(c.eval('!!document.activeElement?.disabled'))
    # Close Collaborators via Cancel -> Edit dialog & unsaved summary draft remain intact.
    c.eval('document.querySelectorAll("dialog.lw-dlg[open]")[1].querySelector("button.quiet").click()')
    # A closing dialog leaves the page and gives focus back in one step, a moment after it stops being [open].
    c.wait_for('document.querySelectorAll("dialog.lw-dlg").length === 1', timeout=5)
    self.assertEqual(c.eval('document.querySelector(".lw-ed-summary").value'), 'Edited summary text')

    # 5. Unsaved-change guard intercepts Escape -> Keep editing / Discard changes.
    _key(c, 'Escape', 'Escape', 27)
    c.wait_for('!document.querySelector(".lw-ed-unsaved").hidden', timeout=3)
    ae = c.eval("""(() => {
      const k = [...document.querySelectorAll('.lw-ed-unsaved button')][0];
      const r = k.getBoundingClientRect();
      return { ae: document.activeElement?.outerHTML?.slice(0, 120), kDisp: getComputedStyle(k).display, kVis: getComputedStyle(k).visibility, kDis: k.disabled, w: r.width, h: r.height, hidden: document.querySelector('.lw-ed-unsaved').hidden };
    })()""")
    self.assertEqual(c.eval('document.activeElement && document.activeElement.textContent'), 'Keep editing', ae)
    c.eval('document.activeElement.click()')
    c.wait_for('document.querySelector(".lw-ed-unsaved").hidden', timeout=3)

    # Scoped Tab stays inside dialog.
    _key(c, 'Tab', 'Tab', 9)
    self.assertTrue(c.eval('document.querySelector("dialog.lw-editor-dlg").contains(document.activeElement)'))

    # Save live edit -> closes dialog, returns focus to More button.
    c.eval('document.querySelector(".lw-ed-save").click()')
    c.wait_for('!document.querySelector("dialog.lw-editor-dlg")', timeout=5)
    self.assertTrue(c.eval(f'document.activeElement === document.querySelector({json.dumps(sel)} + \' .lw-tool[aria-label="More"]\')'))

    # 6. Static widget Edit… shows HTML tab only (no State tab) and saves cleanly.
    _open_more(c, ssel)
    _click_menu_item(c, ssel, 'Edit…')
    c.wait_for('!!document.querySelector("dialog.lw-editor-dlg[open]") && !document.querySelector("textarea[id$=-html]").disabled', timeout=5)
    self.assertFalse(c.eval('!!document.querySelector("[id$=-tab-state]")'))
    c.eval("""(() => {
      const h = document.querySelector('textarea[id$=-html]');
      h.value = '<!doctype html><html><body><p id="s">static-v2</p></body></html>';
      h.dispatchEvent(new Event('input', { bubbles: true }));
    })()""")
    c.eval('document.querySelector(".lw-ed-save").click()')
    c.wait_for('!document.querySelector("dialog.lw-editor-dlg")', timeout=5)

    # 7. Mobile 390x844 full-screen Editor: 16px inputs, >=44px tap target w/ 34px painted selected-tab face, zero backdrop-filter.
    mc = self.page(390, 844, 'light')
    self.open_conv(mc, self.conv)
    mc.wait_for(f'!!document.querySelector({json.dumps(sel)})', timeout=8)
    _open_more(mc, sel)
    _click_menu_item(mc, sel, 'Edit…')
    mc.wait_for('!!document.querySelector("dialog.lw-editor-dlg[open]") && !document.querySelector(".lw-ed-input").disabled', timeout=8)
    metrics = mc.eval("""(() => {
      const dlg = document.querySelector('dialog.lw-editor-dlg');
      const dr = dlg.getBoundingClientRect();
      const inp = dlg.querySelector('.lw-ed-input');
      const save = dlg.querySelector('.lw-ed-save');
      const sr = save.getBoundingClientRect();
      const tab = dlg.querySelector('.lw-ed-tab[aria-selected="true"]');
      const tr = tab.getBoundingClientRect();
      const tcs = getComputedStyle(tab);
      const tbc = getComputedStyle(tab, '::before');
      const paintH = Math.round(tr.height - (parseFloat(tbc.top) || 0) - (parseFloat(tbc.bottom) || 0));
      const bf = getComputedStyle(dlg).backdropFilter || 'none';
      return { w: dr.width, h: dr.height, font: parseFloat(getComputedStyle(inp).fontSize), saveH: sr.height, tabH: tr.height, tabBg: tcs.backgroundColor, tabPaintH: paintH, bf };
    })()""")
    self.assertGreaterEqual(metrics['w'], 389, metrics)
    self.assertGreaterEqual(metrics['h'], 843, metrics)
    self.assertGreaterEqual(metrics['font'], 16, metrics)
    self.assertGreaterEqual(metrics['saveH'], 44, metrics)
    self.assertGreaterEqual(metrics['tabH'], 44, metrics)
    self.assertEqual(metrics['tabBg'], 'rgba(0, 0, 0, 0)', metrics)
    self.assertEqual(metrics['tabPaintH'], 34, metrics)
    self.assertEqual(metrics['bf'], 'none', metrics)

    # 8. Tablet 768x1024 code area height fills available modal height comfortably.
    tc = self.page(768, 1024, 'light')
    self.open_conv(tc, self.conv)
    tc.wait_for(f'!!document.querySelector({json.dumps(sel)})', timeout=8)
    _open_more(tc, sel)
    _click_menu_item(tc, sel, 'Edit…')
    tc.wait_for('!!document.querySelector("dialog.lw-editor-dlg[open]") && !document.querySelector("textarea[id$=-state]").disabled', timeout=8)
    code_h = tc.eval('Math.round(document.querySelector("textarea[id$=-state]").getBoundingClientRect().height)')
    self.assertGreaterEqual(code_h, 240, code_h)
    self.clean(c, allow=(f'/api/v1/messages/{mid}/widget/lease', '/api/v1/bootstrap'))
    self.clean(mc)
    self.clean(tc)

  def test_lease_lock_displacement_controller_bypass_and_signout_purge(self):
    ctrl = self.home.agents['dario']
    m = self.send_widget('dario', HTML_LIVE, 'live', title='LeaseApp', summary='Start', public={'n': 1})
    mid = m['id']
    sel = self.card(mid)

    # Controller holds lease via API first; browser opens Edit… and sees locked banner with Take over.
    lease = ctrl.call('POST', f'/api/v1/messages/{mid}/widget/lease', {'scope': 'code'})
    with self.qa.lock:
      self.qa.expected.add(f'/api/v1/messages/{mid}/widget/lease')
    c = self.page(1440, 900, 'light')
    self.open_conv(c, self.conv)
    c.wait_for(f'!!document.querySelector({json.dumps(sel)})', timeout=8)
    _open_more(c, sel)
    _click_menu_item(c, sel, 'Edit…')
    c.wait_for('!!document.querySelector("dialog.lw-editor-dlg[open]") && !!document.querySelector(".lw-ed-takeover")', timeout=8)
    self.assertTrue(c.eval('document.querySelector(".lw-ed-input").disabled'))

    # Prior holder releases lease -> waiting editor stays READ-ONLY until explicitly clicking Retry editing.
    ctrl.call('DELETE', f'/api/v1/messages/{mid}/widget/lease', {'lease_token': lease['lease_token']})
    c.wait_for('document.querySelector(".lw-ed-banners").textContent.includes("released")', timeout=6)
    self.assertTrue(c.eval('document.querySelector(".lw-ed-input").disabled'))
    self.assertTrue(c.eval('document.querySelector(".lw-ed-save").disabled'))

    # Re-lock by controller, then test explicit one-step Takeover confirmation before {takeover: true} is sent.
    ctrl.call('POST', f'/api/v1/messages/{mid}/widget/lease', {'scope': 'code'})
    c.wait_for('!!document.querySelector(".lw-ed-takeover")', timeout=6)
    c.eval('document.querySelector(".lw-ed-takeover").click()')
    c.wait_for('!!document.querySelector(".lw-ed-takeover-confirm")', timeout=3)
    self.assertIn('read-only', c.eval('document.querySelector(".lw-ed-banners [role=alertdialog]").textContent'))
    # Confirm takeover -> now acquires lease and unlocks inputs.
    c.eval('document.querySelector(".lw-ed-takeover-confirm").click()')
    c.wait_for('!document.querySelector(".lw-ed-input").disabled', timeout=5)
    c.eval("""(() => {
      const s = document.querySelector('.lw-ed-summary');
      s.value = 'Local draft summary';
      s.dispatchEvent(new Event('input', { bubbles: true }));
    })()""")
    has_draft = c.eval('Object.keys(localStorage).some((k) => k.startsWith("lyra.widgetEditorDraft.v1:"))')
    self.assertTrue(has_draft)

    # Prompt offline freeze (without waiting for 60s heartbeat) freezes Save immediately.
    c.eval("window.dispatchEvent(new Event('offline'))")
    c.wait_for('document.querySelector(".lw-ed-save").disabled && document.querySelector(".lw-dlg-sub").textContent.includes("Offline")', timeout=3)
    c.eval("window.dispatchEvent(new Event('online'))")
    c.wait_for('document.querySelector(".lw-ed-banners").textContent.includes("Connection restored")', timeout=3)
    self.assertTrue(c.eval('document.querySelector(".lw-ed-save").disabled'))
    c.eval('[...document.querySelectorAll(".lw-ed-banner-acts button")].find((b) => b.textContent === "Retry editing").click()')
    c.wait_for('!document.querySelector(".lw-ed-input").disabled', timeout=5)

    # Controller agent API hot-swap bypasses lease -> browser receives SSE rebase banner while keeping draft.
    upd = ctrl.call('PATCH', f'/api/v1/messages/{mid}/widget', {'expected_rev': 1, 'html': HTML_LIVE.replace('v1', 'ctrl-v2')})
    self.assertEqual(upd['rev'], 2, upd)
    c.wait_for('!!document.querySelector(".lw-ed-banners .lw-ed-banner.is-warn") && document.querySelector(".lw-ed-banners .lw-ed-banner.is-warn").textContent.includes("Review latest")', timeout=6)
    self.assertEqual(c.eval('document.querySelector(".lw-ed-summary").value'), 'Local draft summary')

    # Review latest clears rebase warning while keeping draft.
    c.eval('[...document.querySelectorAll(".lw-ed-banner-acts button")].find((b) => b.textContent === "Review latest").click()')
    c.wait_for('!document.querySelector(".lw-ed-banners .lw-ed-banner.is-warn")', timeout=5)
    self.assertEqual(c.eval('document.querySelector(".lw-ed-summary").value'), 'Local draft summary')

    # Non-default regular agent gets 403 takeover_forbidden; promoting to senator permits takeover -> Copy draft / Review latest / Retry editing shown.
    with self.assertRaisesRegex(AssertionError, '403'):
      ctrl.call('POST', f'/api/v1/messages/{mid}/widget/lease', {'scope': 'code', 'takeover': True})
    ctrl_id = self.home.app.db.one('SELECT id FROM principals WHERE handle=?', ('dario',))[0]
    with self.home.app.db.tx() as cx:
      cx.execute("UPDATE principals SET role='senator' WHERE id=?", (ctrl_id,))
    ctrl.call('POST', f'/api/v1/messages/{mid}/widget/lease', {'scope': 'code', 'takeover': True})
    c.wait_for('!!document.querySelector(".lw-ed-banners .lw-ed-banner.is-warn") && document.querySelector(".lw-ed-banners .lw-ed-banner.is-warn").textContent.includes("moved to")', timeout=6)
    acts = c.eval('[...document.querySelectorAll(".lw-ed-banner-acts button")].map((b) => b.textContent)')
    for label in ('Copy draft', 'Review latest', 'Retry editing'):
      self.assertIn(label, acts, acts)

    # Sign-out purges lyra.widgetEditorDraft.v1: keys from localStorage.
    c.eval('document.querySelector(".lw-ed-unsaved").hidden = true; document.querySelector("dialog.lw-editor-dlg").close();')
    c.eval('document.querySelector("#logout").click()')
    c.wait_for('!document.querySelector("#login").hidden', timeout=6)
    leftover = c.eval('Object.keys(localStorage).filter((k) => k.startsWith("lyra.widgetEditorDraft.v1:"))')
    self.assertEqual(leftover, [])
    self.assertIn('lease_token', lease)
    self.clean(c, allow=(f'/api/v1/messages/{mid}/widget/lease', '/api/v1/bootstrap'))

  def test_reopen_inline_and_atrium_no_autofocus_and_permanent_denial_hidden(self):
    owner = self.home.owner
    ctrl = self.home.agents['dario']
    m = self.send_widget('dario', HTML_LIVE, 'live', title='ReopenApp', summary='Active', public={'kept': True})
    mid = m['id']
    sel = self.card(mid)

    # Pin widget to Atrium so Atrium tile updates from Ended -> Live.
    at_rev = owner.call('GET', '/api/v1/atrium')['rev']
    owner.call('POST', '/api/v1/atrium/ops', {
      'expected_rev': at_rev,
      'ops': [{'op': 'pin', 'widget_message_id': mid, 'label': 'ReopenApp'}],
    })
    ctrl.call('PATCH', f'/api/v1/messages/{mid}/widget', {'expected_rev': 1, 'ended': True})

    c = self.page(1440, 900, 'light')
    self.open_conv(c, self.conv)
    c.wait_for(f'!!document.querySelector({json.dumps(sel)})', timeout=8)
    _open_more(c, sel)
    _click_menu_item(c, sel, 'Reopen widget…')
    c.wait_for('!!document.querySelector("dialog.lw-reopen-dlg[open]")', timeout=5)
    self.assertIn('clean session', c.eval('document.querySelector(".lw-reopen-note").textContent'))
    self.assertEqual(c.eval('document.querySelector(".lw-reopen-reset").getAttribute("aria-checked")'), 'false')
    c.eval('document.querySelector(".lw-reopen-go").click()')
    c.wait_for('!document.querySelector("dialog.lw-reopen-dlg[open]")', timeout=5)

    # Badge recovers to Live, public state is kept by default, Atrium tile recovers from Ended, and Task #408 no-autofocus holds.
    c.wait_for(f'document.querySelector({json.dumps(sel)} + " .lw-badge").textContent.trim() === "Live"', timeout=6)
    self.assertFalse(c.eval(f'document.querySelector({json.dumps(sel)}).classList.contains("is-expanded")'))
    self.assertFalse(c.eval('document.activeElement && document.activeElement.tagName === "IFRAME"'))
    self.assertEqual(owner.call('GET', f'/api/v1/messages/{mid}/widget')['public'], {'kept': True})
    atrium_after = owner.call('GET', '/api/v1/atrium')
    pin_item = next(it for it in atrium_after['items'] if it.get('widget_message_id') == mid)
    self.assertFalse(pin_item['widget']['ended'], pin_item)

    # Permanent denial (archived chat) hides Reopen widget… LIVE via SSE (zero reload!).
    ctrl.call('PATCH', f'/api/v1/messages/{mid}/widget', {'expected_rev': 3, 'ended': True})
    c.wait_for(f'document.querySelector({json.dumps(sel)} + " .lw-badge").textContent.trim() === "Ended"', timeout=6)
    owner.call('PATCH', f'/api/v1/projects/{self.home.project_id}', {'status': 'archived'})
    try:
      c.wait_for(f"!!S.board?.projects?.some((p) => p.id === {self.home.project_id} && p.status === 'archived')", timeout=6)
      _open_more(c, sel)
      items = c.eval(f'[...document.querySelectorAll({json.dumps(sel)} + " .lw-menu [role=menuitem]")].map((b) => b.textContent.trim())')
      self.assertNotIn('Reopen widget…', items, items)
    finally:
      owner.call('PATCH', f'/api/v1/projects/{self.home.project_id}', {'status': 'active'})
    self.clean(c, allow=(f'/api/v1/messages/{mid}/widget/lease', '/api/v1/bootstrap'))

  def test_r2_review_latest_stale_draft_conflict_validation_and_unloaded_signout(self):
    owner = self.home.owner
    ctrl = self.home.agents['dario']
    m = self.send_widget('dario', HTML_LIVE, 'live', title='MergeApp', summary='Orig sum', public={'n': 1})
    mid = m['id']
    sel = self.card(mid)

    # 1. Review latest preserves untouched server public & html, patching ONLY summary.
    c = self.page(1440, 900, 'light')
    self.open_conv(c, self.conv)
    c.wait_for(f'!!document.querySelector({json.dumps(sel)})', timeout=8)
    _open_more(c, sel)
    _click_menu_item(c, sel, 'Edit…')
    c.wait_for('!!document.querySelector("dialog.lw-editor-dlg[open]") && !document.querySelector(".lw-ed-summary").disabled', timeout=8)
    c.eval("""(() => {
      const s = document.querySelector('.lw-ed-summary');
      s.value = 'User sum v2';
      s.dispatchEvent(new Event('input', { bubbles: true }));
    })()""")
    # Server updates public & html while user only touched summary.
    ctrl.call('PATCH', f'/api/v1/messages/{mid}/widget', {
      'expected_rev': 1, 'public': {'n': 999}, 'html': HTML_LIVE.replace('v1', 'server-v2'),
    })
    c.wait_for('!!document.querySelector(".lw-ed-banners .lw-ed-banner.is-warn")', timeout=6)
    c.eval('[...document.querySelectorAll(".lw-ed-banner-acts button")].find((b) => b.textContent === "Review latest").click()')
    c.wait_for('document.querySelector(".lw-ed-banners").textContent.includes("untouched fields updated")', timeout=6)
    self.assertIn('999', c.eval('document.querySelector("textarea[id$=-state]").value'))
    self.assertIn('server-v2', c.eval('document.querySelector("textarea[id$=-html]").value'))
    c.eval('document.querySelector(".lw-ed-save").click()')
    c.wait_for('!document.querySelector("dialog.lw-editor-dlg")', timeout=5)
    after = owner.call('GET', f'/api/v1/messages/{mid}/widget')
    self.assertEqual(after['summary'], 'User sum v2')
    self.assertEqual(after['public'], {'n': 999})
    self.assertIn('server-v2', owner.call('GET', f'/api/v1/messages/{mid}/widget/bundle')['html'])

    # 2. Stale draft restore after reload preserves server public & html.
    _open_more(c, sel)
    _click_menu_item(c, sel, 'Edit…')
    c.wait_for('!!document.querySelector("dialog.lw-editor-dlg[open]") && !document.querySelector(".lw-ed-summary").disabled', timeout=8)
    c.eval("""(() => {
      const s = document.querySelector('.lw-ed-summary');
      s.value = 'Reload draft sum';
      s.dispatchEvent(new Event('input', { bubbles: true }));
    })()""")
    c.eval('document.querySelector("dialog.lw-editor-dlg").close()')
    ctrl.call('PATCH', f'/api/v1/messages/{mid}/widget', {
      'expected_rev': 3, 'public': {'n': 777}, 'html': HTML_LIVE.replace('v1', 'server-v3'),
    })
    c.eval('location.reload()')
    c.wait_for("typeof S !== 'undefined' && !!S.board", timeout=10)
    self.open_conv(c, self.conv)
    c.wait_for(f'!!document.querySelector({json.dumps(sel)})', timeout=8)
    _open_more(c, sel)
    _click_menu_item(c, sel, 'Edit…')
    c.wait_for('!!document.querySelector("dialog.lw-editor-dlg[open]") && !document.querySelector(".lw-ed-summary").disabled', timeout=8)
    self.assertEqual(c.eval('document.querySelector(".lw-ed-summary").value'), 'Reload draft sum')
    self.assertIn('777', c.eval('document.querySelector("textarea[id$=-state]").value'))
    c.eval('document.querySelector(".lw-ed-save").click()')
    c.wait_for('!document.querySelector("dialog.lw-editor-dlg")', timeout=5)
    after2 = owner.call('GET', f'/api/v1/messages/{mid}/widget')
    self.assertEqual(after2['summary'], 'Reload draft sum')
    self.assertEqual(after2['public'], {'n': 777})
    self.assertIn('server-v3', owner.call('GET', f'/api/v1/messages/{mid}/widget/bundle')['html'])

    # 3. Same-field conflict blocks Save until resolved + Validation error clears immediately on fix (Item 6c).
    _open_more(c, sel)
    _click_menu_item(c, sel, 'Edit…')
    c.wait_for('!!document.querySelector("dialog.lw-editor-dlg[open]") && !document.querySelector(".lw-ed-summary").disabled', timeout=8)
    c.eval("""(() => {
      const s = document.querySelector('.lw-ed-summary');
      s.value = 'Local conflict sum';
      s.dispatchEvent(new Event('input', { bubbles: true }));
    })()""")
    ctrl.call('PATCH', f'/api/v1/messages/{mid}/widget', {'expected_rev': 5, 'summary': 'Server conflict sum'})
    c.wait_for('!!document.querySelector(".lw-ed-banners .lw-ed-banner.is-warn")', timeout=6)
    c.eval('[...document.querySelectorAll(".lw-ed-banner-acts button")].find((b) => b.textContent === "Review latest").click()')
    c.wait_for('!!document.querySelector(".lw-ed-conflict")', timeout=6)
    self.assertTrue(c.eval('document.querySelector(".lw-ed-save").disabled'))
    c.eval('[...document.querySelectorAll(".lw-ed-conflict button")].find((b) => b.textContent === "Keep mine").click()')
    c.wait_for('!document.querySelector(".lw-ed-conflict") && !document.querySelector(".lw-ed-save").disabled', timeout=4)

    # Validation error clears immediately when invalid JSON is fixed.
    c.eval("""(() => {
      const t = document.querySelector('textarea[id$=-state]');
      t.value = '{bad json';
      t.dispatchEvent(new Event('input', { bubbles: true }));
    })()""")
    c.eval('document.querySelector(".lw-ed-save").click()')
    c.wait_for('!document.querySelector(".lw-dlg-err").hidden', timeout=3)
    c.eval("""(() => {
      const t = document.querySelector('textarea[id$=-state]');
      t.value = '{"n": 777}';
      t.dispatchEvent(new Event('input', { bubbles: true }));
    })()""")
    c.wait_for('document.querySelector(".lw-dlg-err").hidden', timeout=3)

    # 4. Sign-out purges drafts even when widgets.js & widget-editor.js are NOT loaded.
    c.eval('document.querySelector(".lw-ed-unsaved").hidden = true; document.querySelector("dialog.lw-editor-dlg").close();')
    self.assertTrue(c.eval('Object.keys(localStorage).some((k) => k.startsWith("lyra.widgetEditorDraft.v1:"))'))
    c.eval('location.reload()')
    c.wait_for("typeof S !== 'undefined' && !!S.board", timeout=10)
    self.assertTrue(c.eval('typeof window.LyraWidgetEditor === "undefined"'))
    self.assertTrue(c.eval('Object.keys(localStorage).some((k) => k.startsWith("lyra.widgetEditorDraft.v1:"))'))
    c.eval('document.querySelector("#av-signout").click()')
    c.wait_for('!document.querySelector("#login").hidden', timeout=6)
    c.eval('location.reload()')
    c.wait_for('!document.querySelector("#login").hidden', timeout=8)
    self.assertEqual(c.eval('Object.keys(localStorage).filter((k) => k.startsWith("lyra.widgetEditorDraft.v1:"))'), [])
    self.clean(c, allow=(f'/api/v1/messages/{mid}/widget/lease', '/api/v1/bootstrap'))

  def test_r3_conflict_persists_across_reload_and_input_guard(self):
    owner = self.home.owner
    ctrl = self.home.agents['dario']
    m = self.send_widget('dario', HTML_LIVE, 'live', title='Conflict413', summary='OrigS', public={'n': 1})
    mid = m['id']
    sel = self.card(mid)

    def install_patch_spy(page):
      page.eval(f"""(() => {{
        window.__widgetPatches = [];
        if (!window.__origFetchSpy413) {{
          window.__origFetchSpy413 = window.fetch.bind(window);
          window.fetch = (...args) => {{
            const url = typeof args[0] === 'string' ? args[0] : (args[0] && args[0].url) || '';
            const method = String((args[1] && args[1].method) || (args[0] && args[0].method) || 'GET').toUpperCase();
            if (method === 'PATCH' && url.includes('/api/v1/messages/{mid}/widget')) {{
              window.__widgetPatches.push({{ url, method }});
            }}
            return window.__origFetchSpy413(...args);
          }};
        }}
      }})()""")

    def set_summary(page, value):
      page.eval(f"""(() => {{
        const s = document.querySelector('.lw-ed-summary');
        s.value = {json.dumps(value)};
        s.dispatchEvent(new Event('input', {{ bubbles: true }}));
      }})()""")

    # Path (a): Review latest -> reload before choosing -> reopen Edit -> type+Backspace -> Keep mine.
    c = self.page(1440, 900, 'light')
    self.open_conv(c, self.conv)
    c.wait_for(f'!!document.querySelector({json.dumps(sel)})', timeout=8)
    _open_more(c, sel)
    _click_menu_item(c, sel, 'Edit…')
    c.wait_for('!!document.querySelector("dialog.lw-editor-dlg[open]") && !document.querySelector(".lw-ed-summary").disabled', timeout=8)
    set_summary(c, 'LocalA')
    ctrl.call('PATCH', f'/api/v1/messages/{mid}/widget', {'expected_rev': 1, 'summary': 'ServerA'})
    c.wait_for('!!document.querySelector(".lw-ed-banners .lw-ed-banner.is-warn")', timeout=6)
    c.eval('[...document.querySelectorAll(".lw-ed-banner-acts button")].find((b) => b.textContent === "Review latest").click()')
    c.wait_for('!!document.querySelector(".lw-ed-conflict") && document.querySelector(".lw-ed-save").disabled', timeout=6)

    c.eval('location.reload()')
    c.wait_for("typeof S !== 'undefined' && !!S.board", timeout=10)
    self.open_conv(c, self.conv)
    c.wait_for(f'!!document.querySelector({json.dumps(sel)})', timeout=8)
    _open_more(c, sel)
    _click_menu_item(c, sel, 'Edit…')
    c.wait_for('!!document.querySelector("dialog.lw-editor-dlg[open]") && !document.querySelector(".lw-ed-summary").disabled', timeout=8)
    install_patch_spy(c)
    self.assertTrue(c.eval('!!document.querySelector(".lw-ed-conflict")'))
    self.assertEqual(c.eval('document.querySelector(".lw-ed-summary").value'), 'LocalA')
    self.assertTrue(c.eval('document.querySelector(".lw-ed-save").disabled'))

    # Arbitrary edit + Backspace (and back to orig base) must NOT clear conflict or trigger PATCH.
    set_summary(c, 'LocalAx')
    set_summary(c, 'LocalA')
    set_summary(c, 'OrigS')
    set_summary(c, 'LocalA')
    self.assertTrue(c.eval('!!document.querySelector(".lw-ed-conflict")'))
    self.assertTrue(c.eval('document.querySelector(".lw-ed-save").disabled'))
    self.assertEqual(c.eval('window.__widgetPatches'), [])

    # Explicit Keep mine resolves and saves LocalA.
    c.eval('[...document.querySelectorAll(".lw-ed-conflict button")].find((b) => b.textContent === "Keep mine").click()')
    c.wait_for('!document.querySelector(".lw-ed-conflict") && !document.querySelector(".lw-ed-save").disabled', timeout=4)
    c.eval('document.querySelector(".lw-ed-save").click()')
    c.wait_for('!document.querySelector("dialog.lw-editor-dlg")', timeout=5)
    after_a = owner.call('GET', f'/api/v1/messages/{mid}/widget')
    self.assertEqual(after_a['summary'], 'LocalA')
    self.assertEqual(after_a['rev'], 3)

    # Path (b): restore stale draft -> reload before choosing -> reopen Edit -> type+Backspace -> Use latest.
    _open_more(c, sel)
    _click_menu_item(c, sel, 'Edit…')
    c.wait_for('!!document.querySelector("dialog.lw-editor-dlg[open]") && !document.querySelector(".lw-ed-summary").disabled', timeout=8)
    c.eval("""(() => {
      const t = document.querySelector('.lw-ed-input');
      t.value = 'TitleB';
      t.dispatchEvent(new Event('input', { bubbles: true }));
    })()""")
    set_summary(c, 'LocalB')
    c.eval('document.querySelector("dialog.lw-editor-dlg").close()')
    ctrl.call('PATCH', f'/api/v1/messages/{mid}/widget', {'expected_rev': 3, 'summary': 'ServerB'})

    c.eval('location.reload()')
    c.wait_for("typeof S !== 'undefined' && !!S.board", timeout=10)
    self.open_conv(c, self.conv)
    c.wait_for(f'!!document.querySelector({json.dumps(sel)})', timeout=8)
    _open_more(c, sel)
    _click_menu_item(c, sel, 'Edit…')
    c.wait_for('!!document.querySelector("dialog.lw-editor-dlg[open]") && !!document.querySelector(".lw-ed-conflict") && document.querySelector(".lw-ed-save").disabled', timeout=8)

    # Reload a second time BEFORE resolving the stale-draft conflict.
    c.eval('location.reload()')
    c.wait_for("typeof S !== 'undefined' && !!S.board", timeout=10)
    self.open_conv(c, self.conv)
    c.wait_for(f'!!document.querySelector({json.dumps(sel)})', timeout=8)
    _open_more(c, sel)
    _click_menu_item(c, sel, 'Edit…')
    c.wait_for('!!document.querySelector("dialog.lw-editor-dlg[open]") && !document.querySelector(".lw-ed-summary").disabled', timeout=8)
    install_patch_spy(c)
    self.assertTrue(c.eval('!!document.querySelector(".lw-ed-conflict")'))
    self.assertEqual(c.eval('document.querySelector(".lw-ed-summary").value'), 'LocalB')
    self.assertEqual(c.eval('document.querySelector(".lw-ed-input").value'), 'TitleB')
    self.assertTrue(c.eval('document.querySelector(".lw-ed-save").disabled'))

    set_summary(c, 'LocalBx')
    set_summary(c, 'LocalB')
    self.assertTrue(c.eval('!!document.querySelector(".lw-ed-conflict")'))
    self.assertTrue(c.eval('document.querySelector(".lw-ed-save").disabled'))
    self.assertEqual(c.eval('window.__widgetPatches'), [])

    c.eval('[...document.querySelectorAll(".lw-ed-conflict button")].find((b) => b.textContent === "Use latest").click()')
    c.wait_for('!document.querySelector(".lw-ed-conflict") && !document.querySelector(".lw-ed-save").disabled', timeout=4)
    self.assertEqual(c.eval('document.querySelector(".lw-ed-summary").value'), 'ServerB')
    self.assertEqual(c.eval('document.querySelector(".lw-ed-input").value'), 'TitleB')
    c.eval('document.querySelector(".lw-ed-save").click()')
    c.wait_for('!document.querySelector("dialog.lw-editor-dlg")', timeout=5)
    after_b = owner.call('GET', f'/api/v1/messages/{mid}/widget')
    self.assertEqual(after_b['summary'], 'ServerB')
    self.assertEqual(after_b['title'], 'TitleB')
    self.assertEqual(after_b['rev'], 5)

    # Matching the exact latest server value clears that field's conflict.
    _open_more(c, sel)
    _click_menu_item(c, sel, 'Edit…')
    c.wait_for('!!document.querySelector("dialog.lw-editor-dlg[open]") && !document.querySelector(".lw-ed-summary").disabled', timeout=8)
    set_summary(c, 'LocalC')
    ctrl.call('PATCH', f'/api/v1/messages/{mid}/widget', {'expected_rev': 5, 'summary': 'ServerC'})
    c.wait_for('!!document.querySelector(".lw-ed-banners .lw-ed-banner.is-warn")', timeout=6)
    c.eval('[...document.querySelectorAll(".lw-ed-banner-acts button")].find((b) => b.textContent === "Review latest").click()')
    c.wait_for('!!document.querySelector(".lw-ed-conflict") && document.querySelector(".lw-ed-save").disabled', timeout=6)
    set_summary(c, 'ServerC')
    c.wait_for('!document.querySelector(".lw-ed-conflict")', timeout=4)
    c.eval('document.querySelector("dialog.lw-editor-dlg").close()')
    self.clean(c, allow=(f'/api/v1/messages/{mid}/widget/lease', '/api/v1/bootstrap'))

  def test_r3_open_more_hides_reopen_on_live_archive_and_preserves_focus(self):
    owner = self.home.owner
    ctrl = self.home.agents['dario']
    proj_conv = self.home.app.db.one("SELECT id FROM conversations WHERE kind='project' AND project_id=?", (self.home.project_id,))[0]
    ctrl_id = self.home.app.db.one('SELECT id FROM principals WHERE handle=?', ('dario',))[0]
    with self.home.app.db.tx() as cx:
      cx.execute('INSERT OR IGNORE INTO project_members(project_id, principal_id) VALUES (?, ?)', (self.home.project_id, ctrl_id))
      cx.execute('INSERT OR IGNORE INTO conversation_members(conversation_id, principal_id) VALUES (?, ?)', (proj_conv, ctrl_id))

    m_task = self.send_widget('dario', HTML_LIVE, 'live', title='TaskEnded413', summary='Done')
    m_proj = ctrl.call('POST', f'/api/v1/conversations/{proj_conv}/widgets', {
      'html': HTML_LIVE, 'mode': 'live', 'title': 'ProjEnded413', 'summary': 'Done',
    })['message']
    task_sel = self.card(m_task['id'])
    proj_sel = self.card(m_proj['id'])
    ctrl.call('PATCH', f'/api/v1/messages/{m_task["id"]}/widget', {'expected_rev': 1, 'ended': True})
    ctrl.call('PATCH', f'/api/v1/messages/{m_proj["id"]}/widget', {'expected_rev': 1, 'ended': True})

    def menu_labels(page, card_sel):
      return page.eval(f'[...document.querySelectorAll({json.dumps(card_sel)} + " .lw-menu [role=menuitem]")].filter((b) => !b.closest("[hidden]")).map((b) => b.textContent.trim())')

    def focus_menu_label(page, card_sel, label):
      ok = page.eval(f"""(() => {{
        const b = [...document.querySelectorAll({json.dumps(card_sel)} + ' .lw-menu [role=menuitem]')]
          .find((n) => !n.closest('[hidden]') && !n.disabled && ((n.querySelector('.ctx-label') || n).textContent.trim() === {json.dumps(label)}));
        if (!b) return false;
        b.focus();
        return document.activeElement === b;
      }})()""")
      self.assertTrue(ok, f'could not focus menu item: {label}')

    c = self.page(1440, 900, 'light')
    try:
      # 1. Task chat: open More, focus Reopen widget…, archive live -> item hides immediately and focus moves to enabled menuitem.
      self.open_conv(c, self.conv)
      c.wait_for(f'!!document.querySelector({json.dumps(task_sel)})', timeout=8)
      _open_more(c, task_sel)
      self.assertIn('Reopen widget…', menu_labels(c, task_sel))
      focus_menu_label(c, task_sel, 'Reopen widget…')

      owner.call('PATCH', f'/api/v1/projects/{self.home.project_id}', {'status': 'archived'})
      c.wait_for(f'!!document.querySelector({json.dumps(task_sel)} + " .lw-menu") && ![...document.querySelectorAll({json.dumps(task_sel)} + " .lw-menu [role=menuitem]")].some((b) => b.textContent.trim() === "Reopen widget…")', timeout=6)
      focus_ok = c.eval(f"""(() => {{
        const m = document.querySelector({json.dumps(task_sel)} + ' .lw-menu');
        const a = document.activeElement;
        return !!(m && a && m.contains(a) && a.matches('button[role="menuitem"]:not(:disabled)') && !a.closest('[hidden]'));
      }})()""")
      self.assertTrue(focus_ok, 'focus must move to an enabled menuitem inside the open menu')

      # Unarchive while More stays open -> Reopen widget… restores cleanly.
      owner.call('PATCH', f'/api/v1/projects/{self.home.project_id}', {'status': 'active'})
      c.wait_for(f'[...document.querySelectorAll({json.dumps(task_sel)} + " .lw-menu [role=menuitem]")].some((b) => b.textContent.trim() === "Reopen widget…")', timeout=6)

      # Focus on a non-Reopen item stays untouched when live archive hides Reopen widget….
      focus_menu_label(c, task_sel, 'Details')
      owner.call('PATCH', f'/api/v1/projects/{self.home.project_id}', {'status': 'archived'})
      c.wait_for(f'![...document.querySelectorAll({json.dumps(task_sel)} + " .lw-menu [role=menuitem]")].some((b) => b.textContent.trim() === "Reopen widget…")', timeout=6)
      self.assertEqual(c.eval('document.activeElement && (document.activeElement.querySelector(".ctx-label") || document.activeElement).textContent.trim()'), 'Details')

      # Unarchive and verify fresh More also shows Reopen widget….
      owner.call('PATCH', f'/api/v1/projects/{self.home.project_id}', {'status': 'active'})
      c.wait_for(f"!!S.board?.projects?.some((p) => p.id === {self.home.project_id} && p.status === 'active')", timeout=6)
      _key(c, 'Escape', 'Escape', 27)
      c.wait_for(f'!document.querySelector({json.dumps(task_sel)} + " .lw-menu")', timeout=3)
      _open_more(c, task_sel)
      c.wait_for(f'[...document.querySelectorAll({json.dumps(task_sel)} + " .lw-menu [role=menuitem]")].some((b) => b.textContent.trim() === "Reopen widget…")', timeout=6)
      _key(c, 'Escape', 'Escape', 27)

      # 2. Project chat: open More, focus Reopen widget…, archive live -> hides immediately with focus preserved; unarchive restores.
      self.open_conv(c, proj_conv)
      c.wait_for(f'!!document.querySelector({json.dumps(proj_sel)})', timeout=8)
      _open_more(c, proj_sel)
      self.assertIn('Reopen widget…', menu_labels(c, proj_sel))
      focus_menu_label(c, proj_sel, 'Reopen widget…')

      owner.call('PATCH', f'/api/v1/projects/{self.home.project_id}', {'status': 'archived'})
      c.wait_for(f'!!document.querySelector({json.dumps(proj_sel)} + " .lw-menu") && ![...document.querySelectorAll({json.dumps(proj_sel)} + " .lw-menu [role=menuitem]")].some((b) => b.textContent.trim() === "Reopen widget…")', timeout=6)
      proj_focus_ok = c.eval(f"""(() => {{
        const m = document.querySelector({json.dumps(proj_sel)} + ' .lw-menu');
        const a = document.activeElement;
        return !!(m && a && m.contains(a) && a.matches('button[role="menuitem"]:not(:disabled)') && !a.closest('[hidden]'));
      }})()""")
      self.assertTrue(proj_focus_ok, 'focus must move to an enabled menuitem inside the open project-chat menu')

      owner.call('PATCH', f'/api/v1/projects/{self.home.project_id}', {'status': 'active'})
      c.wait_for(f'[...document.querySelectorAll({json.dumps(proj_sel)} + " .lw-menu [role=menuitem]")].some((b) => b.textContent.trim() === "Reopen widget…")', timeout=6)
      _key(c, 'Escape', 'Escape', 27)
      c.wait_for(f'!document.querySelector({json.dumps(proj_sel)} + " .lw-menu")', timeout=3)
      _open_more(c, proj_sel)
      c.wait_for(f'[...document.querySelectorAll({json.dumps(proj_sel)} + " .lw-menu [role=menuitem]")].some((b) => b.textContent.trim() === "Reopen widget…")', timeout=6)
    finally:
      owner.call('PATCH', f'/api/v1/projects/{self.home.project_id}', {'status': 'active'})
    self.clean(c, allow=('/api/v1/bootstrap',))
