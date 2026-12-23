"""Task #366 Stage 2: widget-edit switches and grant scope in Guest admin, the Guest's read-only token line, the
Collaborators and History dialogs on live widgets, and the "Edited by <name>" line. Chrome against the real server
through the QA proxy."""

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

import test_board_e2e as board  # noqa: E402
import test_task351_e2e as t351  # noqa: E402
from cdp import Chrome  # noqa: E402

SPY = """(() => {
  window.__sent = [];
  const real = window.fetch;
  window.fetch = function (input, init) {
    const url = String(typeof input === 'string' ? input : input.url);
    if (init && init.body && /\\/api\\/v1\\/(admin\\/guests|messages\\/\\d+\\/widget)/.test(url))
      window.__sent.push({ url, method: init.method, body: JSON.parse(init.body) });
    return real.apply(this, arguments);
  };
  return true;
})()"""
MASKED = """(() => {
  // A Guest-masked projection (as the server sends for someone the viewer may not see): the UI must show "Member".
  const real = window.fetch;
  window.fetch = async function (input, init) {
    const url = String(typeof input === 'string' ? input : input.url);
    const res = await real.apply(this, arguments);
    if (/\\/api\\/v1\\/messages\\/\\d+\\/widget(\\/audit)?(\\?|$)/.test(url) && res.ok) {
      const data = await res.clone().json();
      if ('last_edited_by' in data && data.last_edited_by) data.last_edited_by = { display_name: 'Member' };
      for (const e of data.entries || []) {
        e.actor = { display_name: 'Member' };
        for (const side of ['before', 'after']) for (const x of (e[side] && e[side].collaborators) || []) { delete x.principal_id; x.person = { display_name: 'Member' }; }
      }
      return new Response(JSON.stringify(data), { status: res.status, headers: { 'Content-Type': 'application/json' } });
    }
    return res;
  };
  return true;
})()"""
HTML = '<!doctype html><html><head><title>Collab366</title></head><body><b>Collaborative widget</b></body></html>'


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task366E2E(unittest.TestCase):
  click = board.WiredBoardTests.board_click
  board_click = board.WiredBoardTests.board_click
  board_signin = board.WiredBoardTests.board_signin
  card = t351.Task351E2E.card
  open_conv = t351.Task351E2E.open_conv

  def setUp(self):
    home = self.home = board.SeededBoard()
    self.addCleanup(home.close)
    home.seed()
    self.people = home.seed_guests()['people']
    self.proxy = board.QAProxy(home)
    self.addCleanup(self.proxy.close)
    self.owner = home.owner
    projects = self.owner.call('GET', '/api/v1/projects')['projects']
    self.project = next(p for p in projects if p['id'] == home.project_id)
    self.agents = [a for a in self.owner.call('GET', '/api/v1/board')['agents'] if a.get('status') == 'admitted']

  # --- helpers -----------------------------------------------------------------------------------------------------

  def page(self, width=1440, height=900, theme='light'):
    c = Chrome().open_page(width, height, mobile=width < 640)
    self.addCleanup(c.close)
    c.send('Emulation.setEmulatedMedia', {'features': [{'name': 'prefers-color-scheme', 'value': theme}]})
    board.qa_shots._start(c, self.proxy.base)
    return c

  def guest_page(self, handle, width=1440, height=900):
    gproxy = board.QAProxy(self.home, browser_auth=True)
    self.addCleanup(gproxy.close)
    c = Chrome().open_page(width, height, mobile=width < 640)
    self.addCleanup(c.close)
    c.navigate(gproxy.base + '/guest')
    c.wait_for("!document.querySelector('#login').hidden && document.activeElement.matches('#login-form input')", timeout=8)
    self.board_signin(c, handle)
    c.wait_for('!!S.board', timeout=12)
    return c

  def gid(self, handle='alice'):
    return self.people[handle][1]['principal_id']

  def guests_tab(self, c):
    c.eval("setTab('guests'); true")
    c.wait_for("!!document.querySelector('#guest-admin-content .guest-invite-toggle')", timeout=10)

  def open_guest(self, c, handle='alice'):
    sel = f'#guest-admin-content .guest-card[data-guest-id="{self.gid(handle)}"]'
    c.wait_for(f"!!document.querySelector('{sel} .guest-row-toggle')", timeout=10)
    if c.eval(f"document.querySelector('{sel} .guest-row-toggle').getAttribute('aria-expanded')") != 'true':
      self.click(c, f'{sel} .guest-row-toggle')
    c.wait_for(f"!!document.querySelector('{sel} .guest-edit-switch')", timeout=10)
    return sel

  def set_select(self, c, sel, value):
    c.eval(f"(() => {{ const s = document.querySelector({json.dumps(sel)}), t = s.closest('.lyra-select')?.querySelector('.select-trigger');"
           f" (t || s).focus(); s.value = {json.dumps(value)}; s.dispatchEvent(new Event('change', {{ bubbles: true }})); return true; }})()")

  def first_task(self, project_id):
    p = next(x for x in self.owner.call('GET', '/api/v1/projects')['projects'] if x['id'] == project_id)
    tasks = p.get('tasks') or self.owner.call('GET', f'/api/v1/projects/{project_id}/tasks').get('tasks') or []
    return tasks[0]['id']

  def direct_task(self):
    detail = self.owner.call('GET', f'/api/v1/admin/guests/{self.gid()}')
    return next(t for t in detail['task_grants'] if t['grant_mode'] != 'inherit_restriction')

  def clean(self, c, allow=()):
    self.assertEqual([p for p in c.console_problems() if not any(a in p for a in allow)], [])

  def controller(self):
    proj = self.owner.call('GET', f"/api/v1/projects/{self.project['id']}")
    proj = proj.get('project', proj)
    members = {m['id'] if isinstance(m, dict) else m for m in (proj.get('members') or proj.get('member_ids') or [])}
    ctrl = next(a for a in self.agents if a['id'] in members)
    return ctrl, self.home.agents[ctrl['handle']]

  def collab_widget(self, title='Collab366'):
    """A live widget an agent controls in the shared project chat; Alice may edit it (account, project and Everyone)."""
    ctrl, agent = self.controller()
    msg = agent.call('POST', f"/api/v1/conversations/{self.project['conversation_id']}/widgets", {
      'html': HTML, 'mode': 'live', 'title': title, 'summary': 'Shared score', 'public': {'n': 0}})['message']
    self.owner.call('PATCH', f'/api/v1/admin/guests/{self.gid()}', {
      'can_edit_widget_state': True, 'project_grants': [{'project_id': self.project['id'], 'edit_widget_state': 1}]})
    self.owner.call('PUT', f"/api/v1/messages/{msg['id']}/widget/collaborators", {'everyone': True})
    return msg['id'], ctrl, agent

  def guest_edit(self, mid, handle='alice', **fields):
    g = self.people[handle][0]
    st = g.call('GET', f'/api/v1/messages/{mid}/widget')
    return g.call('PATCH', f'/api/v1/messages/{mid}/widget', dict({'expected_rev': st['rev']}, **fields))

  def more(self, c, mid):
    self.click(c, self.card(mid) + ' .lw-tool[aria-label="More"]')
    c.wait_for("!!document.querySelector('.lw-menu .lw-menu-details-btn')", timeout=5)
    c.eval("document.querySelector('.lw-menu .lw-menu-details-btn').click(), true")
    c.wait_for("document.querySelector('.lw-menu .lw-menu-details-btn')?.getAttribute('aria-expanded') === 'true'", timeout=5)
    return c.eval("[...document.querySelectorAll('.lw-menu .ctx-item')].map((b) => b.textContent)")

  def menu_pick(self, c, label):
    c.eval(f"[...document.querySelectorAll('.lw-menu .ctx-item')].find((b) => b.textContent === {json.dumps(label)}).click(); true")
    c.wait_for("!!document.querySelector('dialog.lw-dlg[open]')", timeout=5)

  def edited(self, c, mid):
    # Task #440: cards draw no "Edited by" line any more; the name lives on in Details, read here from the card's model.
    # "fits" and "inCard" now mean no line is drawn and nothing widens the card; html is what any line would hold.
    k = json.dumps(self.card(mid))
    return c.eval(f"""(() => {{ const card = document.querySelector({k}), t = card && card._lw && card._lw.editedText;
      const none = !!card && !card.querySelector('.lw-edited');
      return {{ text: t || null, fits: none && card.scrollWidth <= card.clientWidth + 1, inCard: none,
               page: document.documentElement.scrollWidth <= innerWidth + 1,
               html: t ? t.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;') : null }}; }})()""")

  # --- 1. Guest admin: invite and edit scope, untouched fields, parent removal, switches and the summary -------------

  def test_guest_admin_edit_scope_switches_and_effective_summary(self):
    pid = self.project['id']
    tid = self.first_task(pid)
    c = self.page()
    self.guests_tab(c)
    c.eval(SPY)
    # i. Invite: edits on; the project allows edits; one of its tasks turns them off (a restriction, not a grant).
    self.click(c, '.guest-invite-toggle')
    c.wait_for("!document.getElementById('guest-invite-panel').hidden", timeout=5)
    c.eval("document.querySelector('.guest-invite-edit').click(); true")
    inv = '#guest-invite-panel .grant-picker'
    row = f'{inv} tr.grant-project-row[data-project-id="{pid}"]'
    c.eval(f"document.querySelector({json.dumps(row + ' input[type=checkbox]')}).click(); true")
    c.wait_for(f"!!document.querySelector({json.dumps(row + ' .grant-edit-check input')})", timeout=5)
    c.eval(f"document.querySelector({json.dumps(row + ' .grant-edit-check input')}).click(); true")
    c.eval(f"document.querySelector({json.dumps(row + ' .grant-toggle')}).click(); true")
    trow = f'{inv} tr.grant-task-row[data-task-id="{tid}"]'
    c.wait_for(f"!!document.querySelector({json.dumps(trow + ' .grant-edit-select')})", timeout=5)
    self.assertEqual(c.eval(f"document.querySelector({json.dumps(trow + ' .grant-edit-select')}).value"), 'inherit')
    self.set_select(c, trow + ' .grant-edit-select', '0')
    self.click(c, '#guest-invite-panel button[type=submit]')
    c.wait_for("window.__sent.some((x) => x.url.endsWith('/invites'))", timeout=8)
    body = c.eval("window.__sent.find((x) => x.url.endsWith('/invites')).body")
    self.assertTrue(body['can_edit_widget_state'])
    self.assertEqual(body['project_grants'], [{'project_id': pid, 'wake': 'all', 'edit_widget_state': 1}])
    self.assertEqual(body['task_grants'], [{'task_id': tid, 'wake': 'inherit', 'grant_mode': 'inherit_restriction', 'edit_widget_state': 0}])
    # ii. Edit Alice: the project allows edits, her direct task allows them. Only the edit field goes on the wire.
    direct = self.direct_task()
    sel = self.open_guest(c)
    self.click(c, f'{sel} .guest-edit')
    ed = f'{sel} .guest-access-editor'
    prow = f'{ed} tr.grant-project-row[data-project-id="{pid}"]'
    c.wait_for(f"!!document.querySelector({json.dumps(prow + ' .grant-edit-check input')})", timeout=8)
    self.assertFalse(c.eval(f"document.querySelector({json.dumps(prow + ' .grant-edit-check input')}).checked"))
    c.eval(f"document.querySelector({json.dumps(prow + ' .grant-edit-check input')}).click(); true")
    orow = f'{ed} tr.grant-project-row[data-project-id="{direct["project_id"]}"]'
    c.eval(f"document.querySelector({json.dumps(orow + ' .grant-toggle')}).click(); true")
    drow = f'{ed} tr.grant-task-row[data-task-id="{direct["task_id"]}"]'
    c.wait_for(f"!!document.querySelector({json.dumps(drow + ' .grant-edit-select')})", timeout=5)
    # A standalone direct task offers Allow / Off (no "As project"), and a stored null reads as Off.
    self.assertEqual(c.eval(f"[...document.querySelector({json.dumps(drow + ' .grant-edit-select')}).options].map((o) => o.value)"), ['1', '0'])
    self.assertEqual(c.eval(f"document.querySelector({json.dumps(drow + ' .grant-edit-select')}).value"), '0')
    self.set_select(c, drow + ' .grant-edit-select', '1')
    self.click(c, f'{ed} .guest-access-actions .primary')
    c.wait_for(f"!document.querySelector({json.dumps(ed)})", timeout=8)
    saved = c.eval("window.__sent.filter((x) => x.method === 'PATCH').pop().body")
    self.assertIn({'project_id': pid, 'edit_widget_state': 1}, saved['project_grants'])
    self.assertIn({'task_id': direct['task_id'], 'edit_widget_state': 1}, saved['task_grants'])
    detail = self.owner.call('GET', f'/api/v1/admin/guests/{self.gid()}')
    self.assertEqual([(g['project_id'], g['wake'], g['edit_widget_state']) for g in detail['project_grants']], [(pid, 'all', 1)])
    dt = next(t for t in detail['task_grants'] if t['task_id'] == direct['task_id'])
    self.assertEqual((dt['grant_mode'], dt['wake'], dt['edit_widget_state']), ('direct', direct['wake'], 1))
    # iii. A wake edit on the direct task, and unsharing its parent in the same save, keep its edit setting.
    self.owner.call('PATCH', f'/api/v1/admin/guests/{self.gid()}', {
      'project_grants': [{'project_id': pid}, {'project_id': direct['project_id'], 'edit_widget_state': 1}],
      'task_grants': [{'task_id': direct['task_id']}]})
    c.navigate(self.proxy.base + '/')
    c.wait_for('!!S.board', timeout=12)
    self.guests_tab(c)
    c.eval(SPY)
    sel = self.open_guest(c)
    self.click(c, f'{sel} .guest-edit')
    c.wait_for(f"!!document.querySelector({json.dumps(orow + ' .grant-toggle')})", timeout=8)
    c.eval(f"document.querySelector({json.dumps(orow + ' .grant-toggle')}).click(); true")
    c.wait_for(f"!!document.querySelector({json.dumps(drow + ' .grant-edit-select')})", timeout=5)
    # Under a shared project the direct task offers "As project" too, and shows its own stored Allow.
    self.assertEqual(c.eval(f"document.querySelector({json.dumps(drow + ' .grant-edit-select')}).value"), '1')
    self.set_select(c, drow + ' .grant-wake-select', 'none')
    c.eval(f"document.querySelector({json.dumps(orow + ' input[type=checkbox]')}).click(); true")
    c.wait_for(f"!document.querySelector({json.dumps(orow)}).classList.contains('is-selected')", timeout=5)
    self.click(c, f'{ed} .guest-access-actions .primary')
    c.wait_for(f"!document.querySelector({json.dumps(ed)})", timeout=8)
    detail = self.owner.call('GET', f'/api/v1/admin/guests/{self.gid()}')
    self.assertEqual([g['project_id'] for g in detail['project_grants']], [pid])
    dt = next(t for t in detail['task_grants'] if t['task_id'] == direct['task_id'])
    self.assertEqual((dt['grant_mode'], dt['wake'], dt['edit_widget_state']), ('direct', 'none', 1))
    # iv. Switches: the token switch explains itself; the Effective summary intersects project and task.
    sel = self.open_guest(c)
    tok = f'{sel} .guest-token-edit-switch'
    self.assertEqual(c.eval(f"[document.querySelector('{tok}').disabled, document.querySelector('#guest-edit-reason-{self.gid()}').textContent]"),
                     [True, 'Turn on Widget edits for this guest first.'])
    eff = lambda: c.eval(f"[...document.querySelectorAll('{sel} .guest-effective-list li')].map((x) => x.textContent)")
    self.assertIn('Widget edits: off (the account switch is off).', eff())
    self.click(c, f'{sel} .guest-edit-switch')
    c.wait_for(f"document.querySelector('{sel} .guest-edit-switch')?.getAttribute('aria-checked') === 'true'", timeout=8)
    self.assertEqual(c.eval(f"document.querySelector('#guest-edit-reason-{self.gid()}').textContent"), 'API access must be Read and post.')
    self.set_select(c, f'{sel} .guest-api-select', 'read_post')
    c.wait_for(f"!document.querySelector('{tok}')?.disabled", timeout=8)
    self.click(c, tok)
    c.wait_for(f"document.querySelector('{tok}')?.getAttribute('aria-checked') === 'true'", timeout=8)
    detail = self.owner.call('GET', f'/api/v1/admin/guests/{self.gid()}')
    self.assertEqual((detail['can_edit_widget_state'], detail['token_can_edit_widget_state'],
                      detail['effective_token_can_edit_widget_state']), (True, True, True))
    lines = eff()
    self.assertIn('Widget edits: on in 1 project · 1 shared task.', lines)
    self.assertIn('API token widget edits: on.', lines)
    # A covered task turned off counts as a restriction, not as a shared task.
    self.owner.call('PATCH', f'/api/v1/admin/guests/{self.gid()}', {
      'task_grants': [{'task_id': direct['task_id']}, {'task_id': tid, 'grant_mode': 'inherit_restriction', 'edit_widget_state': 0}]})
    c.navigate(self.proxy.base + '/')
    c.wait_for('!!S.board', timeout=12)
    self.guests_tab(c)
    sel = self.open_guest(c)
    self.assertIn('Widget edits: on in 1 project · 1 shared task (1 task turned off).', eff())
    self.clean(c)

  def test_phone_edit_controls_reach_44px_and_fit(self):
    self.owner.call('PATCH', f'/api/v1/admin/guests/{self.gid()}', {'can_edit_widget_state': True})
    c = self.page(390, 844, 'dark')
    self.guests_tab(c)
    sel = self.open_guest(c)
    self.click(c, f'{sel} .guest-edit')
    ed = f'{sel} .guest-access-editor'
    pid = self.project['id']
    prow = f'{ed} tr.grant-project-row[data-project-id="{pid}"]'
    c.wait_for(f"!!document.querySelector({json.dumps(prow + ' .grant-edit-check')})", timeout=8)
    c.eval(f"document.querySelector({json.dumps(prow + ' .grant-toggle')}).click(); true")
    tid = self.first_task(pid)
    trow = f'{ed} tr.grant-task-row[data-task-id="{tid}"]'
    c.wait_for(f"!!document.querySelector({json.dumps(trow + ' .grant-edit-select')})", timeout=5)
    info = c.eval(f"""(() => {{ const h = (s) => {{ const n = document.querySelector(s); const t = n.closest('.lyra-select')?.querySelector('.select-trigger') || n;
        return Math.round(t.getBoundingClientRect().height); }};
      const e = document.querySelector({json.dumps(ed)});
      return {{ check: h({json.dumps(prow + ' .grant-edit-check')}), task: h({json.dumps(trow + ' .grant-edit-select')}),
               sw: h('{sel} .guest-edit-switch'), page: document.documentElement.scrollWidth <= innerWidth + 1,
               ed: e.scrollWidth <= e.clientWidth + 1 }}; }})()""")
    self.assertGreaterEqual(info['check'], 44, info)
    self.assertGreaterEqual(info['task'], 44, info)
    self.assertTrue(info['page'] and info['ed'], info)
    self.clean(c)

  # --- 2. The Guest's token panel: one read-only line for widget edits -----------------------------------------------

  def test_guest_token_panel_shows_widget_edits_read_only(self):
    gid = self.gid()
    self.owner.call('PATCH', f'/api/v1/admin/guests/{gid}', {'api_ceiling': 'read_post', 'can_edit_widget_state': True})
    self.people['alice'][0].call('PATCH', '/api/v1/me/guest-token', {'enabled': True})
    self.owner.call('PATCH', f'/api/v1/admin/guests/{gid}', {'token_can_edit_widget_state': True})
    c = self.guest_page('alice')

    def panel():
      self.click(c, '#guest-identity')
      c.wait_for("document.querySelector('#avatar-dialog').open && !document.querySelector('#av-guest-api').hidden", timeout=6)
      self.click(c, '#av-guest-api')
      c.wait_for("!!document.querySelector('#guest-token-dialog')?.open && !!document.querySelector('#guest-token-dialog .guest-token-edit')", timeout=8)
      return c.eval("document.querySelector('#guest-token-dialog .guest-token-edit').textContent")

    self.assertTrue(panel().startswith('Widget edits: on'))
    self.assertEqual(c.eval("document.querySelectorAll('#guest-token-dialog .guest-token-edit button, #guest-token-dialog .guest-token-edit input').length"), 0)
    c.eval("document.querySelector('#guest-token-dialog').close(); true")
    self.owner.call('PATCH', f'/api/v1/admin/guests/{gid}', {'token_can_edit_widget_state': False})
    self.assertEqual(panel(), 'Widget edits: offYour host has not allowed widget edits for this token.')
    c.eval("document.querySelector('#guest-token-dialog').close(); true")
    self.owner.call('PATCH', f'/api/v1/admin/guests/{gid}', {'api_ceiling': 'read_only'})
    self.assertEqual(panel(), 'Widget edits: offWidget edits need Read and post access.')
    c.eval("document.querySelector('#guest-token-dialog').close(); true")
    self.owner.call('PATCH', f'/api/v1/admin/guests/{gid}', {'can_edit_widget_state': False})
    self.assertEqual(panel(), 'Widget edits: offYour host has not allowed widget edits for your account.')
    self.clean(c, allow=('401',))

  # --- 3. Collaborators: Everyone, Allow / Deny / Default, locked rows, greyed Guests, hidden for Guests ---------------

  def test_collaborators_dialog_owner_only_with_locked_and_greyed_rows(self):
    mid, ctrl, _agent = self.collab_widget()
    c = self.page()
    c.eval(SPY)
    self.open_conv(c, self.project['conversation_id'])
    k = json.dumps(self.card(mid))
    c.wait_for(f"!!document.querySelector({k})", timeout=12)
    c.wait_for(f"!!document.querySelector({k})._lw?.state", timeout=12)
    self.assertIn('Collaborators…', self.more(c, mid))
    self.menu_pick(c, 'Collaborators…')
    c.wait_for("!!document.querySelector('dialog.lw-dlg .lw-collab-row')", timeout=8)
    rows = c.eval("""[...document.querySelectorAll('dialog.lw-dlg .lw-collab-row')].map((r) => ({
      name: r.querySelector('.lw-collab-name').textContent, locked: r.classList.contains('is-locked'), off: r.classList.contains('is-off'),
      sel: r.querySelector('select') ? { value: r.querySelector('select').value, disabled: r.querySelector('select').disabled } : null,
      why: r.querySelector('.lw-collab-why')?.textContent || null }))""")
    by = {r['name']: r for r in rows}
    self.assertTrue(by[ctrl['display_name'] or ctrl['handle']]['locked'])
    self.assertIsNone(by[ctrl['display_name'] or ctrl['handle']]['sel'])
    self.assertEqual(by['Alice']['sel'], {'value': '', 'disabled': False})
    # Bob may not edit at all (account switch off): greyed out, with the reason in words.
    self.assertTrue(by['Bob']['off'])
    self.assertEqual(by['Bob']['sel']['disabled'], True)
    self.assertEqual(by['Bob']['why'], "Widget edits are off for this guest's account.")
    self.assertEqual(c.eval("document.querySelector('dialog.lw-dlg .lw-collab-everyone').getAttribute('aria-checked')"), 'true')
    self.assertTrue(c.eval("document.querySelector('dialog.lw-dlg .lw-dlg-foot .primary').disabled"))
    # Everyone off, Alice explicitly allowed; one atomic PUT of only what changed.
    c.eval("document.querySelector('dialog.lw-dlg .lw-collab-everyone').click(); true")
    alice_sel = "[...document.querySelectorAll('dialog.lw-dlg .lw-collab-row')].find((r) => r.querySelector('.lw-collab-name').textContent === 'Alice').querySelector('select')"
    c.eval(f"(() => {{ const s = {alice_sel}; s.value = 'allow'; s.dispatchEvent(new Event('change', {{ bubbles: true }})); return true; }})()")
    self.click(c, 'dialog.lw-dlg .lw-dlg-foot .primary')
    c.wait_for("!document.querySelector('dialog.lw-dlg')", timeout=8)
    put = c.eval("window.__sent.filter((x) => x.method === 'PUT').pop().body")
    self.assertEqual(put, {'everyone': False, 'collaborators': [{'principal_id': self.gid(), 'effect': 'allow'}]})
    got = self.owner.call('GET', f'/api/v1/messages/{mid}/widget/collaborators')
    self.assertFalse(got['everyone'])
    self.assertEqual([(x['principal_id'], x['effect']) for x in got['collaborators']], [(self.gid(), 'allow')])
    # Back to Default sends "remove"; Escape closes and returns focus to More.
    self.more(c, mid)
    self.menu_pick(c, 'Collaborators…')
    c.wait_for("!!document.querySelector('dialog.lw-dlg .lw-collab-row select')", timeout=8)
    self.assertEqual(c.eval(f"{alice_sel}.value"), 'allow')
    c.eval(f"(() => {{ const s = {alice_sel}; s.value = ''; s.dispatchEvent(new Event('change', {{ bubbles: true }})); return true; }})()")
    self.click(c, 'dialog.lw-dlg .lw-dlg-foot .primary')
    c.wait_for("!document.querySelector('dialog.lw-dlg')", timeout=8)
    self.assertEqual(c.eval("window.__sent.filter((x) => x.method === 'PUT').pop().body"),
                     {'collaborators': [{'principal_id': self.gid(), 'effect': 'remove'}]})
    self.more(c, mid)
    self.menu_pick(c, 'Collaborators…')
    c.send('Input.dispatchKeyEvent', {'type': 'keyDown', 'key': 'Escape', 'code': 'Escape', 'windowsVirtualKeyCode': 27})
    c.send('Input.dispatchKeyEvent', {'type': 'keyUp', 'key': 'Escape', 'code': 'Escape', 'windowsVirtualKeyCode': 27})
    c.wait_for("!document.querySelector('dialog.lw-dlg')", timeout=5)
    more_btn = json.dumps(self.card(mid) + ' .lw-tool[aria-label="More"]')
    self.assertTrue(c.eval(f"document.activeElement === document.querySelector({more_btn})"))
    # A Guest viewer never sees Collaborators… (History stays).
    g = self.guest_page('alice')
    self.open_conv(g, self.project['conversation_id'])
    g.wait_for(f"!!document.querySelector({k})?._lw?.state", timeout=12)
    items = self.more(g, mid)
    self.assertNotIn('Collaborators…', items)
    self.assertIn('History', items)
    self.clean(c)
    self.clean(g, allow=('401',))

  # --- 4. "Edited by <name>": live over SSE, after a reload, masked for Guests, and fitting every surface ---------------

  def test_edited_by_line_live_reload_masked_and_fits(self):
    mid, _ctrl, _agent = self.collab_widget('A widget with a deliberately long title for the edited line')
    with self.home.app.db.tx() as conn:
      conn.execute('UPDATE principals SET display_name=? WHERE id=?', ('Alice <b>Bold</b> Maximilian Guestington-Smythe', self.gid()))
    c = self.page()
    self.open_conv(c, self.project['conversation_id'])
    k = json.dumps(self.card(mid))
    c.wait_for(f"!!document.querySelector({k})?._lw?.state", timeout=12)
    self.assertIsNone(self.edited(c, mid)['text'])
    # A collaborator's edit names her at once (no reload), as text: markup in a name stays text.
    self.guest_edit(mid, public={'n': 1})
    want = 'Edited by Alice <b>Bold</b> Maximilian Guestington-Smythe'
    c.wait_for(f"document.querySelector({k})?._lw?.editedText === {json.dumps(want)}", timeout=10)
    got = self.edited(c, mid)
    self.assertNotIn('<b>', got['html'].replace('&lt;b&gt;', ''))
    self.assertTrue(got['fits'] and got['inCard'] and got['page'], got)
    c.navigate(self.proxy.base + '/')
    c.wait_for('!!S.board', timeout=12)
    self.open_conv(c, self.project['conversation_id'])
    c.wait_for(f"document.querySelector({k})?._lw?.editedText === {json.dumps(want)}", timeout=12)
    # Full view and a 300px float keep it on one line inside the card.
    self.click(c, self.card(mid) + ' .lw-tool[aria-label="Open full view"]')
    c.wait_for("!!document.querySelector('.lw-card.is-expanded')", timeout=5)
    got = self.edited(c, mid)
    self.assertEqual(got['text'], want)
    self.assertTrue(got['fits'] and got['inCard'], got)
    self.click(c, self.card(mid) + ' .lw-tool.close')
    time.sleep(0.3)
    c.eval(f"localStorage.setItem('lyra.widgets.floatRect.v1:local:{mid}', JSON.stringify({{ x: 400, y: 120, w: 300, h: 220 }})); true")
    c.navigate(self.proxy.base + '/')
    c.wait_for('!!S.board', timeout=12)
    self.open_conv(c, self.project['conversation_id'])
    c.wait_for(f"!!document.querySelector({k})?._lw?.editedText", timeout=12)
    c.eval(f"document.querySelector({k}).scrollIntoView({{block: 'center'}}); true")
    self.click(c, self.card(mid) + ' .lw-tool[aria-label="Float widget"]')
    c.wait_for(f"document.querySelector({k}).matches('.is-floating')", timeout=5)
    got = self.edited(c, mid)
    self.assertEqual(c.eval(f"Math.round(document.querySelector({k}).getBoundingClientRect().width)"), 300)
    self.assertTrue(got['fits'] and got['inCard'] and got['page'], got)
    self.click(c, self.card(mid) + ' .lw-tool.float')
    # Bob, a Guest in the same chat, reads the editor's name; on a 390px phone the line still fits.
    p = self.guest_page('bob', 390, 844)
    self.open_conv(p, self.project['conversation_id'])
    p.wait_for(f"!!document.querySelector({k})?._lw?.editedText", timeout=12)
    p.eval(f"document.querySelector({k}).scrollIntoView({{block: 'center'}}); true")
    got = self.edited(p, mid)
    self.assertEqual(got['text'], want)
    self.assertTrue(got['fits'] and got['inCard'] and got['page'], got)
    # Someone the viewer may not see arrives masked as {display_name: 'Member'}: the line says "Edited by Member".
    p.eval(MASKED)
    p.navigate(p.eval('location.href'))
    p.wait_for('!!S.board', timeout=12)
    p.eval(MASKED)
    self.open_conv(p, self.project['conversation_id'])
    p.wait_for(f"document.querySelector({k})?._lw?.editedText === 'Edited by Member'", timeout=12)
    self.clean(c)
    self.clean(p, allow=('401',))

  # --- 5. History: newest first, Load more, and the Guest's masked view -----------------------------------------------

  def test_history_dialog_pages_and_masks_for_guests(self):
    mid, _ctrl, _agent = self.collab_widget()
    for n in range(18):            # Owner collaborator changes (alternating Everyone), then a few Guest edits on top
      self.owner.call('PUT', f'/api/v1/messages/{mid}/widget/collaborators', {'everyone': n % 2 == 1})
    for n in range(1, 5):
      self.guest_edit(mid, public={'n': n})
    c = self.page()
    self.open_conv(c, self.project['conversation_id'])
    k = json.dumps(self.card(mid))
    c.wait_for(f"!!document.querySelector({k})?._lw?.state?.can_view_audit", timeout=12)
    self.more(c, mid)
    self.menu_pick(c, 'History')
    c.wait_for("document.querySelectorAll('dialog.lw-dlg .lw-hist-item').length === 20", timeout=8)
    first = c.eval("""(() => { const i = document.querySelector('dialog.lw-dlg .lw-hist-item');
      return { who: i.querySelector('.lw-hist-who').textContent, kind: i.querySelector('.lw-hist-kind').textContent,
               rev: i.querySelector('.lw-hist-rev').textContent, fields: [...i.querySelectorAll('.lw-hist-field')].map((f) => f.textContent),
               diff: [...i.querySelectorAll('.lw-hist-diff li')].map((x) => x.textContent) }; })()""")
    self.assertEqual((first['who'], first['kind']), ('Alice', 'State edit'))
    self.assertTrue(first['rev'].startswith('rev '))
    self.assertIn('public', first['fields'])
    self.assertTrue(first['diff'] and first['diff'][0].startswith('public: '), first)
    self.assertFalse(c.eval("document.querySelector('dialog.lw-dlg .lw-hist-more').hidden"))
    self.click(c, 'dialog.lw-dlg .lw-hist-more')
    # 4 edits plus 19 collaborator changes (the setup's Everyone on, then 18 toggles).
    c.wait_for("document.querySelectorAll('dialog.lw-dlg .lw-hist-item').length === 23", timeout=8)
    self.assertTrue(c.eval("document.querySelector('dialog.lw-dlg .lw-hist-more').hidden"))
    last = c.eval("[...document.querySelectorAll('dialog.lw-dlg .lw-hist-item')].pop().textContent")
    self.assertIn('Collaborators', last)
    self.assertIn('Everyone: off → on', last)
    c.eval("document.querySelector('dialog.lw-dlg').close(); true")
    # Bob, a Guest in the same chat, reads the history through the Guest projection (no Collaborators… item).
    g = self.guest_page('bob')
    self.open_conv(g, self.project['conversation_id'])
    g.wait_for(f"!!document.querySelector({k})?._lw?.state?.can_view_audit", timeout=12)
    self.assertNotIn('Collaborators…', self.more(g, mid))
    self.menu_pick(g, 'History')
    g.wait_for("document.querySelectorAll('dialog.lw-dlg .lw-hist-item').length === 20", timeout=8)
    self.assertEqual(g.eval("document.querySelector('dialog.lw-dlg .lw-hist-item .lw-hist-who').textContent"), 'Alice')
    g.eval("document.querySelector('dialog.lw-dlg').close(); true")
    # A masked projection (people the Guest may not see) reads "Member", for the actor and inside collaborator changes.
    g.eval(MASKED)
    self.more(g, mid)
    self.menu_pick(g, 'History')
    g.wait_for("document.querySelectorAll('dialog.lw-dlg .lw-hist-item').length === 20", timeout=8)
    self.assertEqual(g.eval("document.querySelector('dialog.lw-dlg .lw-hist-item .lw-hist-who').textContent"), 'Member')
    self.click(g, 'dialog.lw-dlg .lw-hist-more')
    g.wait_for("document.querySelectorAll('dialog.lw-dlg .lw-hist-item').length === 23", timeout=8)
    tail = g.eval("[...document.querySelectorAll('dialog.lw-dlg .lw-hist-item')].pop().textContent")
    self.assertIn('Member', tail)
    self.assertNotIn('Member #', tail)
    self.clean(c)
    self.clean(g, allow=('401',))

  def test_history_empty_state_and_collaborator_refresh_without_reload(self):
    ctrl, agent = self.controller()
    msg = agent.call('POST', f"/api/v1/conversations/{self.project['conversation_id']}/widgets", {
      'html': HTML, 'mode': 'live', 'title': 'Quiet366', 'summary': 'Nothing yet', 'public': {'n': 0}})['message']
    mid = msg['id']
    self.owner.call('PATCH', f'/api/v1/admin/guests/{self.gid()}', {
      'can_edit_widget_state': True, 'project_grants': [{'project_id': self.project['id'], 'edit_widget_state': 1}]})
    g = self.guest_page('alice')
    self.open_conv(g, self.project['conversation_id'])
    k = json.dumps(self.card(mid))
    g.wait_for(f"!!document.querySelector({k})?._lw?.state", timeout=12)
    self.assertFalse(g.eval(f"document.querySelector({k})._lw.state.can_edit_state"))
    # The Owner lets everyone edit: the Guest's card learns it from the SSE event, without a reload.
    self.owner.call('PUT', f'/api/v1/messages/{mid}/widget/collaborators', {'everyone': True})
    g.wait_for(f"document.querySelector({k})._lw.state.can_edit_state === true", timeout=10)
    # The Owner's History has the one collaborator change; a widget with no history says so.
    c = self.page()
    self.open_conv(c, self.project['conversation_id'])
    c.wait_for(f"!!document.querySelector({k})?._lw?.state?.can_view_audit", timeout=12)
    msg2 = agent.call('POST', f"/api/v1/conversations/{self.project['conversation_id']}/widgets", {
      'html': HTML, 'mode': 'live', 'title': 'Empty366', 'summary': 'Empty', 'public': {}})['message']
    k2 = json.dumps(self.card(msg2['id']))
    c.wait_for(f"!!document.querySelector({k2})?._lw?.state", timeout=12)
    if c.eval(f"!!document.querySelector({k2})._lw.state.can_view_audit"):
      self.more(c, msg2['id'])
      self.menu_pick(c, 'History')
      c.wait_for("document.querySelector('dialog.lw-dlg .lw-dlg-empty')?.textContent === 'No edits yet.'", timeout=8)
      self.assertEqual(c.eval("document.querySelectorAll('dialog.lw-dlg .lw-hist-item').length"), 0)
      c.eval("document.querySelector('dialog.lw-dlg').close(); true")
    self.clean(c)
    self.clean(g, allow=('401',))


  # --- R2b: the six review fixes (#3349, #3350) ---------------------------------------------------------------------

  def open_editor_with_direct(self, c):
    direct = self.direct_task()
    sel = self.open_guest(c)
    self.click(c, f'{sel} .guest-edit')
    ed = f'{sel} .guest-access-editor'
    orow = f'{ed} tr.grant-project-row[data-project-id="{direct["project_id"]}"]'
    c.wait_for(f"!!document.querySelector({json.dumps(orow + ' .grant-toggle')})", timeout=8)
    c.eval(f"document.querySelector({json.dumps(orow + ' .grant-toggle')}).click(); true")
    drow = f'{ed} tr.grant-task-row[data-task-id="{direct["task_id"]}"]'
    c.wait_for(f"!!document.querySelector({json.dumps(drow + ' .grant-edit-select')})", timeout=5)
    return direct, ed, orow, drow

  def test_direct_task_edit_reset_keeps_wake_with_and_without_its_parent(self):
    pid = self.project['id']
    direct = self.direct_task()
    gid, tid, other = self.gid(), direct['task_id'], direct['project_id']
    cases = [('1', True), ('0', False)]          # Allow → As project, parent unshared; Off → As project, parent kept
    for start, unshare in cases:
      with self.subTest(start=start, unshare=unshare):
        self.owner.call('PATCH', f'/api/v1/admin/guests/{gid}', {
          'project_grants': [{'project_id': pid}, {'project_id': other}],
          'task_grants': [{'task_id': tid, 'grant_mode': 'direct', 'wake': 'inherit', 'edit_widget_state': int(start)}]})
        c = self.page()
        self.guests_tab(c)
        c.eval(SPY)
        _, ed, orow, drow = self.open_editor_with_direct(c)
        self.assertEqual(c.eval(f"document.querySelector({json.dumps(drow + ' .grant-edit-select')}).value"), start)
        self.set_select(c, drow + ' .grant-edit-select', 'inherit')
        if unshare:
          c.eval(f"document.querySelector({json.dumps(orow + ' input[type=checkbox]')}).click(); true")
          c.wait_for(f"!document.querySelector({json.dumps(orow)}).classList.contains('is-selected')", timeout=5)
          # Alone, a direct task with no own Allow does not edit: the control reads Off, and still sends the reset.
          self.assertEqual(c.eval(f"document.querySelector({json.dumps(drow + ' .grant-edit-select')}).value"), '0')
        self.click(c, f'{ed} .guest-access-actions .primary')
        c.wait_for(f"!document.querySelector({json.dumps(ed)})", timeout=8)
        sent = c.eval("window.__sent.filter((x) => x.method === 'PATCH').pop().body")
        self.assertIn({'task_id': tid, 'edit_widget_state': None}, sent['task_grants'])
        dt = next(t for t in self.owner.call('GET', f'/api/v1/admin/guests/{gid}')['task_grants'] if t['task_id'] == tid)
        self.assertEqual((dt['grant_mode'], dt['wake'], dt['edit_widget_state']), ('direct', 'inherit', None))
        self.clean(c)

  def test_history_follows_live_scope_revocation_and_closes_on_viewer_loss(self):
    mid, _ctrl, _agent = self.collab_widget()
    self.guest_edit(mid, public={'n': 1})
    self.owner.call('PUT', f'/api/v1/messages/{mid}/widget/collaborators', {'collaborators': [{'principal_id': self.gid(), 'effect': 'allow'}]})
    g = self.guest_page('bob')
    self.open_conv(g, self.project['conversation_id'])
    k = json.dumps(self.card(mid))
    g.wait_for(f"document.querySelector({k})?._lw?.editedText === 'Edited by Alice'", timeout=12)
    self.more(g, mid)
    self.menu_pick(g, 'History')
    whos = "[...document.querySelectorAll('dialog.lw-dlg .lw-hist-item .lw-hist-who')].map((x) => x.textContent)"
    g.wait_for(f"{whos}.includes('Alice')", timeout=8)
    # The Owner takes Alice's chats away: no fetch mocking, the open dialog and the card turn to "Member" in place.
    self.owner.call('PATCH', f'/api/v1/admin/guests/{self.gid()}', {'project_grants': [], 'task_grants': []})
    g.wait_for(f"document.querySelector({k})?._lw?.editedText === 'Edited by Member'", timeout=15)
    g.wait_for(f"!!document.querySelector('dialog.lw-dlg[open]') && {whos}.length > 0 && !{whos}.includes('Alice')", timeout=15)
    self.assertIn('Member', g.eval(whos))
    self.assertNotIn('Alice', g.eval("document.querySelector('dialog.lw-dlg').textContent"))
    # Bob loses the chat himself: the dialog does not outlive the card, and focus is not left on a dead node.
    self.owner.call('PATCH', f'/api/v1/admin/guests/{self.gid("bob")}', {'project_grants': [], 'task_grants': []})
    g.wait_for("!document.querySelector('dialog.lw-dlg')", timeout=15)
    self.assertTrue(g.eval("document.activeElement === document.body || document.activeElement.isConnected"))
    self.clean(g, allow=('401', '403', '404'))

  DELAY = """((ms) => {
    window.__collabGets = 0;
    const real = window.fetch;
    window.fetch = async function (input, init) {
      const url = String(typeof input === 'string' ? input : input.url);
      if (/\\/widget\\/collaborators$/.test(url) && (!init || !init.method || init.method === 'GET') && ++window.__collabGets === 1)
        await new Promise((r) => setTimeout(r, ms));   // only the first read is slow
      return real.apply(this, arguments);
    };
    return true;
  })"""

  def test_collaborator_reads_are_sequenced_and_keep_unsaved_drafts(self):
    mid, _ctrl, _agent = self.collab_widget()
    c = self.page()
    self.open_conv(c, self.project['conversation_id'])
    k = json.dumps(self.card(mid))
    c.wait_for(f"!!document.querySelector({k})?._lw?.state?.can_manage_collaborators", timeout=12)
    # A slow first read must not overwrite a newer one that an SSE change brought in.
    c.eval(self.DELAY + '(2500)')
    self.more(c, mid)
    self.menu_pick(c, 'Collaborators…')
    self.owner.call('PUT', f'/api/v1/messages/{mid}/widget/collaborators', {'everyone': False})
    c.wait_for("window.__collabGets >= 2 && document.querySelector('dialog.lw-dlg .lw-collab-everyone')?.getAttribute('aria-checked') === 'false'", timeout=8)
    time.sleep(3.0)                                # the slow first answer has arrived by now
    self.assertEqual(c.eval("document.querySelector('dialog.lw-dlg .lw-collab-everyone').getAttribute('aria-checked')"), 'false')
    # An unsaved pick survives a newer baseline (another change lands meanwhile), and Save still sees it.
    alice = "[...document.querySelectorAll('dialog.lw-dlg .lw-collab-row')].find((r) => r.querySelector('.lw-collab-name').textContent === 'Alice').querySelector('select')"
    c.eval(f"(() => {{ const s = {alice}; s.value = 'deny'; s.dispatchEvent(new Event('change', {{ bubbles: true }})); return true; }})()")
    self.assertFalse(c.eval("document.querySelector('dialog.lw-dlg .lw-dlg-foot .primary').disabled"))
    n = c.eval('window.__collabGets')
    self.owner.call('PUT', f'/api/v1/messages/{mid}/widget/collaborators', {'everyone': True})
    c.wait_for(f"window.__collabGets > {n} && document.querySelector('dialog.lw-dlg .lw-collab-everyone')?.getAttribute('aria-checked') === 'true'", timeout=8)
    time.sleep(0.4)
    self.assertEqual(c.eval(f"{alice}.value"), 'deny')
    self.assertFalse(c.eval("document.querySelector('dialog.lw-dlg .lw-dlg-foot .primary').disabled"))
    self.click(c, 'dialog.lw-dlg .lw-dlg-foot .primary')
    c.wait_for("!document.querySelector('dialog.lw-dlg')", timeout=8)
    got = self.owner.call('GET', f'/api/v1/messages/{mid}/widget/collaborators')
    self.assertTrue(got['everyone'])
    self.assertEqual([(x['principal_id'], x['effect']) for x in got['collaborators']], [(self.gid(), 'deny')])
    self.clean(c)

  def test_collaborator_drafts_reverted_or_matched_by_the_baseline_are_spent(self):
    mid, _ctrl, _agent = self.collab_widget()
    bob = self.gid('bob')
    self.owner.call('PATCH', f'/api/v1/admin/guests/{bob}', {
      'can_edit_widget_state': True, 'project_grants': [{'project_id': self.project['id'], 'edit_widget_state': 1}]})
    members = self.owner.call('GET', f'/api/v1/messages/{mid}/widget/collaborators')['members']
    editable = [i for i, m in enumerate(members) if not m.get('always_allowed') and m.get('layer1_allowed') is not False]
    other = next(i for i in editable if members[i]['id'] not in (self.gid(), bob))   # the unrelated change
    c = self.page()
    self.open_conv(c, self.project['conversation_id'])
    k = json.dumps(self.card(mid))
    c.wait_for(f"!!document.querySelector({k})?._lw?.state?.can_manage_collaborators", timeout=12)
    c.eval(self.DELAY + '(0)')                     # counts reads only
    self.more(c, mid)
    self.menu_pick(c, 'Collaborators…')
    c.wait_for("!!document.querySelector('dialog.lw-dlg .lw-collab-row select:not([disabled])')", timeout=8)
    row = lambda name: ("[...document.querySelectorAll('dialog.lw-dlg .lw-collab-row')].find((r) => "
                        f"r.querySelector('.lw-collab-name').textContent === {json.dumps(name)}).querySelector('select')")
    nth = f"document.querySelectorAll('dialog.lw-dlg .lw-collab-row')[{other}].querySelector('select')"
    pick = lambda s, v: c.eval(f"(() => {{ const s = {s}; s.value = {json.dumps(v)}; s.dispatchEvent(new Event('change', {{ bubbles: true }})); return true; }})()")
    save_off = "document.querySelector('dialog.lw-dlg .lw-dlg-foot .primary').disabled"
    every = "document.querySelector('dialog.lw-dlg .lw-collab-everyone')"
    # Reverted to the baseline: Everyone off then on again, Alice Allow then Default. Nothing is left to save.
    c.eval(f"{every}.click(); {every}.click(); true")
    pick(row('Alice'), 'allow')
    pick(row('Alice'), '')
    self.assertTrue(c.eval(save_off))
    # A draft the next baseline already matches is spent too: Bob Deny, then another admin also denies him.
    pick(row('Bob'), 'deny')
    n = c.eval('window.__collabGets')
    self.owner.call('PUT', f'/api/v1/messages/{mid}/widget/collaborators', {'everyone': False, 'collaborators': [
      {'principal_id': self.gid(), 'effect': 'deny'}, {'principal_id': bob, 'effect': 'deny'}]})
    c.wait_for(f"window.__collabGets > {n} && {every}.getAttribute('aria-checked') === 'false' && {row('Alice')}.value === 'deny'", timeout=8)
    self.assertEqual(c.eval(f"{row('Bob')}.value"), 'deny')
    self.assertTrue(c.eval(save_off))
    # The other admin clears Bob again: the spent Deny does not come back.
    n = c.eval('window.__collabGets')
    self.owner.call('PUT', f'/api/v1/messages/{mid}/widget/collaborators', {'collaborators': [{'principal_id': bob, 'effect': 'remove'}]})
    c.wait_for(f"window.__collabGets > {n} && {row('Bob')}.value === ''", timeout=8)
    time.sleep(0.4)
    self.assertFalse(c.eval(f"{every}.checked"))
    self.assertEqual(c.eval(f"{row('Alice')}.value"), 'deny')
    self.assertTrue(c.eval(save_off))
    # An unrelated change saves alone: Everyone stays off, Alice keeps the newer Deny, Bob stays Default.
    c.eval(SPY)
    pick(nth, 'allow')
    self.click(c, 'dialog.lw-dlg .lw-dlg-foot .primary')
    c.wait_for("!document.querySelector('dialog.lw-dlg')", timeout=8)
    self.assertEqual(c.eval("window.__sent.filter((x) => x.method === 'PUT').pop().body"),
                     {'collaborators': [{'principal_id': members[other]['id'], 'effect': 'allow'}]})
    got = self.owner.call('GET', f'/api/v1/messages/{mid}/widget/collaborators')
    self.assertFalse(got['everyone'])
    self.assertEqual(sorted((x['principal_id'], x['effect']) for x in got['collaborators']),
                     sorted([(self.gid(), 'deny'), (members[other]['id'], 'allow')]))
    self.clean(c)

  def stage_bounds(self, c, mid):
    k = json.dumps(self.card(mid))
    return c.eval(f"""(() => {{ const card = document.querySelector({k}), e = card.querySelector('.lw-edited'), s = card.querySelector('.lw-strip');
      const cr = card.getBoundingClientRect(), sr = s.getBoundingClientRect();
      return {{ editedH: e ? Math.round(e.getBoundingClientRect().height) : 0, stripIn: sr.bottom <= cr.bottom + 0.5,
               overflowY: card.scrollHeight - card.clientHeight }}; }})()""")

  def test_full_view_and_300px_float_leave_room_for_the_edited_line(self):
    mid, _ctrl, _agent = self.collab_widget()
    self.guest_edit(mid, public={'n': 1})
    c = self.page(1400, 860)
    c.eval(f"localStorage.setItem('lyra.widgets.floatRect.v1:local:{mid}', JSON.stringify({{ x: 400, y: 120, w: 300, h: 200 }})); true")
    c.navigate(self.proxy.base + '/')
    c.wait_for('!!S.board', timeout=12)
    self.open_conv(c, self.project['conversation_id'])
    k = json.dumps(self.card(mid))
    c.wait_for(f"!!document.querySelector({k})?._lw?.editedText", timeout=12)
    inline_h = self.stage_bounds(c, mid)['editedH']
    self.assertEqual(inline_h, 0)                       # Task #440: no line under any card; Full View and float stay whole
    self.click(c, self.card(mid) + ' .lw-tool[aria-label="Open full view"]')
    c.wait_for("!!document.querySelector('.lw-card.is-expanded')", timeout=5)
    time.sleep(0.3)
    got = self.stage_bounds(c, mid)
    self.assertEqual(got['editedH'], inline_h, got)
    self.assertTrue(got['stripIn'] and got['overflowY'] <= 1, got)
    self.click(c, self.card(mid) + ' .lw-tool.close')
    time.sleep(0.3)
    c.eval(f"document.querySelector({k}).scrollIntoView({{block: 'center'}}); true")
    self.click(c, self.card(mid) + ' .lw-tool[aria-label="Float widget"]')
    c.wait_for(f"document.querySelector({k}).matches('.is-floating')", timeout=5)
    time.sleep(0.3)
    got = self.stage_bounds(c, mid)
    self.assertEqual(got['editedH'], inline_h, got)
    self.assertTrue(got['stripIn'] and got['overflowY'] <= 1, got)
    # The line appearing while floating refits too: a fresh widget gets its first edit with the card afloat.
    self.click(c, self.card(mid) + ' .lw-tool.float')
    mid2, _c2, _a2 = self.collab_widget('Float366')
    k2 = json.dumps(self.card(mid2))
    c.wait_for(f"!!document.querySelector({k2})?._lw?.state", timeout=12)
    c.eval(f"localStorage.setItem('lyra.widgets.floatRect.v1:local:{mid2}', JSON.stringify({{ x: 400, y: 120, w: 300, h: 200 }})); true")
    c.eval(f"document.querySelector({k2}).scrollIntoView({{block: 'center'}}); true")
    self.click(c, self.card(mid2) + ' .lw-tool[aria-label="Float widget"]')
    c.wait_for(f"document.querySelector({k2}).matches('.is-floating')", timeout=5)
    self.guest_edit(mid2, public={'n': 2})
    c.wait_for(f"!!document.querySelector({k2})?._lw?.editedText", timeout=10)
    time.sleep(0.3)
    got = self.stage_bounds(c, mid2)
    self.assertEqual(got['editedH'], inline_h, got)
    self.assertTrue(got['stripIn'] and got['overflowY'] <= 1, got)
    self.clean(c)

  def test_minimized_phone_dock_hides_the_edited_line_and_dialog_targets_reach_44px(self):
    mid, _ctrl, _agent = self.collab_widget()
    self.guest_edit(mid, public={'n': 1})
    c = self.page(390, 844)
    self.open_conv(c, self.project['conversation_id'])
    k = json.dumps(self.card(mid))
    c.wait_for(f"!!document.querySelector({k})?._lw?.editedText", timeout=12)
    c.eval(f"document.querySelector({k}).scrollIntoView({{block: 'center'}}); true")
    self.click(c, self.card(mid) + ' .lw-tool[aria-label="Dock at the top"]')
    c.wait_for(f"document.querySelector({k}).matches('.is-floating.is-dock')", timeout=5)
    self.click(c, self.card(mid) + ' .lw-tool.dockt')
    c.wait_for(f"document.querySelector({k}).matches('.is-dock.is-min')", timeout=5)
    time.sleep(0.3)
    got = c.eval(f"""(() => {{ const card = document.querySelector({k}), h = card.querySelector('.lw-head');
      return {{ edited: card.querySelector('.lw-edited')?.getClientRects().length || 0, cardH: Math.round(card.getBoundingClientRect().height),
               headH: Math.round(h.getBoundingClientRect().height) }}; }})()""")
    self.assertEqual(got['edited'], 0, got)
    self.assertLessEqual(got['cardH'], got['headH'] + 2, got)
    self.click(c, self.card(mid) + ' .lw-tool.dockt')
    c.wait_for(f"!document.querySelector({k}).matches('.is-min')", timeout=5)
    self.click(c, self.card(mid) + ' .lw-tool.float')
    c.wait_for(f"!document.querySelector({k}).matches('.is-floating')", timeout=5)
    # On the phone the Collaborators selects (select.js triggers) and buttons reach 44px.
    self.more(c, mid)
    self.menu_pick(c, 'Collaborators…')
    c.wait_for("!!document.querySelector('dialog.lw-dlg .lw-collab-row select')", timeout=8)
    time.sleep(0.3)
    hs = c.eval("""[...document.querySelectorAll('dialog.lw-dlg .lw-collab-row select')].map((s) => {
      const t = s.closest('.lyra-select')?.querySelector('.select-trigger') || s; return Math.round(t.getBoundingClientRect().height); })""")
    self.assertTrue(hs and min(hs) >= 44, hs)
    self.assertGreaterEqual(c.eval("Math.round(document.querySelector('dialog.lw-dlg .lw-dlg-x').getBoundingClientRect().height)"), 44)
    self.assertLessEqual(c.eval("document.querySelector('dialog.lw-dlg').getBoundingClientRect().right"), 390)
    self.clean(c)


if __name__ == '__main__':
  unittest.main()
