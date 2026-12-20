"""Task #365 Stage 2: Guest admin wake matrix and live-widget switches, the Guest's read-only token panel, and the
"by <name> · Guest" chip on Guest-authored widgets. Chrome against the real server through the QA proxy."""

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
from qa_board import PASSWORD, Http  # noqa: E402

SPY = """(() => {
  window.__sent = [];
  const real = window.fetch;
  window.fetch = function (input, init) {
    const url = String(typeof input === 'string' ? input : input.url);
    if (init && init.body && /\\/api\\/v1\\/admin\\/guests/.test(url)) window.__sent.push({ url, method: init.method, body: JSON.parse(init.body) });
    return real.apply(this, arguments);
  };
  return true;
})()"""
GUEST_HTML = '<!doctype html><html><head><title>Guest365</title></head><body><b>Guest widget</b></body></html>'


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task365E2E(unittest.TestCase):
  click = board.WiredBoardTests.board_click
  board_click = board.WiredBoardTests.board_click
  board_signin = board.WiredBoardTests.board_signin
  card = t351.Task351E2E.card
  ready = t351.Task351E2E.ready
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

  def guests_tab(self, c):
    c.eval("setTab('guests'); true")
    c.wait_for("!!document.querySelector('#guest-admin-content .guest-invite-toggle')", timeout=10)

  def alice(self):
    return self.people['alice'][1]['principal_id']

  def open_alice(self, c):
    gid = self.alice()
    sel = f'#guest-admin-content .guest-card[data-guest-id="{gid}"]'
    c.wait_for(f"!!document.querySelector('{sel} .guest-row-toggle')", timeout=10)
    if c.eval(f"document.querySelector('{sel} .guest-row-toggle').getAttribute('aria-expanded')") != 'true':
      self.click(c, f'{sel} .guest-row-toggle')
    c.wait_for(f"!!document.querySelector('{sel} .guest-live-switch')", timeout=10)
    return sel

  def set_select(self, c, sel, value):
    # The visible control is select.js's trigger; the native select owns the value and the change handler.
    c.eval(f"(() => {{ const s = document.querySelector({json.dumps(sel)}), t = s.closest('.lyra-select')?.querySelector('.select-trigger');"
           f" (t || s).focus(); s.value = {json.dumps(value)}; s.dispatchEvent(new Event('change', {{ bubbles: true }})); return true; }})()")

  def task_in(self, project_id):
    p = self.owner.call('GET', '/api/v1/projects')['projects']
    proj = next(x for x in p if x['id'] == project_id)
    tasks = proj.get('tasks') or self.owner.call('GET', f'/api/v1/projects/{project_id}/tasks').get('tasks') or []
    return tasks[0]['id']

  def clean(self, c, allow=()):
    self.assertEqual([p for p in c.console_problems() if not any(a in p for a in allow)], [])

  # --- 1. Guest admin: invite, edit, persistence, switches, effective summary ----------------------------------------

  def test_guest_admin_wake_matrix_live_switches_and_effective_summary(self):
    pid, agent = self.project['id'], self.agents[0]['id']
    tid = self.task_in(pid)
    c = self.page()
    self.guests_tab(c)
    c.eval(SPY)
    # i. Invite: live widgets on; project wakes only a listed agent; one of its tasks wakes no one.
    self.click(c, '.guest-invite-toggle')
    c.wait_for("!document.getElementById('guest-invite-panel').hidden", timeout=5)
    c.eval("document.querySelector('.guest-invite-live').click(); true")
    inv = '#guest-invite-panel .grant-picker'
    row = f'{inv} tr.grant-project-row[data-project-id="{pid}"]'
    c.eval(f"document.querySelector({json.dumps(row + ' input[type=checkbox]')}).click(); true")
    c.wait_for(f"!!document.querySelector({json.dumps(row + ' .grant-wake-select')})", timeout=5)
    self.set_select(c, row + ' .grant-wake-select', 'listed')
    # The select keeps focus across the re-render, and the agent picker opens.
    c.wait_for(f"document.activeElement === document.querySelector({json.dumps(row + ' .grant-wake-select')})"
               f"?.closest('.lyra-select')?.querySelector('.select-trigger')", timeout=5)
    c.wait_for(f"!!document.querySelector({json.dumps(row + ' details.grant-agents[open]')})", timeout=5)
    c.eval(f"[...document.querySelectorAll({json.dumps(row + ' .grant-agents-list input')})][0].click(); true")
    c.eval(f"document.querySelector({json.dumps(row + ' .grant-toggle')}).click(); true")
    trow = f'{inv} tr.grant-task-row[data-task-id="{tid}"]'
    c.wait_for(f"!!document.querySelector({json.dumps(trow + ' .grant-wake-select')})", timeout=5)
    self.assertEqual(c.eval(f"document.querySelector({json.dumps(trow + ' .grant-wake-select')}).value"), 'inherit')
    self.set_select(c, trow + ' .grant-wake-select', 'none')
    self.click(c, '#guest-invite-panel button[type=submit]')
    c.wait_for("window.__sent.some((x) => x.url.endsWith('/invites'))", timeout=8)
    body = c.eval("window.__sent.find((x) => x.url.endsWith('/invites')).body")
    self.assertTrue(body['can_create_live_widget'])
    self.assertNotIn('project_ids', body)
    self.assertNotIn('task_ids', body)
    first_agent = c.eval("S.board.agents.filter((a) => a.status === 'admitted').map((a) => ({ id: a.id, n: a.display_name || a.handle }))"
                         ".sort((a, b) => a.n.localeCompare(b.n))[0].id")
    self.assertEqual(body['project_grants'], [{'project_id': pid, 'wake': 'listed', 'agent_ids': [first_agent]}])
    self.assertEqual(body['task_grants'], [{'task_id': tid, 'wake': 'none', 'grant_mode': 'inherit_restriction'}])
    # ii. Edit Alice: her shared project wakes no one; her directly shared task wakes a listed agent.
    gid = self.alice()
    detail = self.owner.call('GET', f'/api/v1/admin/guests/{gid}')
    direct = next(t for t in detail['task_grants'] if t['grant_mode'] != 'inherit_restriction')
    sel = self.open_alice(c)
    self.click(c, f'{sel} .guest-edit')
    ed = f'{sel} .guest-access-editor'
    c.wait_for(f"!!document.querySelector({json.dumps(ed + ' .grant-picker')})", timeout=8)
    prow = f'{ed} tr.grant-project-row[data-project-id="{pid}"]'
    self.assertEqual(c.eval(f"document.querySelector({json.dumps(prow + ' .grant-wake-select')}).value"), 'all')
    self.set_select(c, prow + ' .grant-wake-select', 'none')
    orow = f'{ed} tr.grant-project-row[data-project-id="{direct["project_id"]}"]'
    c.eval(f"document.querySelector({json.dumps(orow + ' .grant-toggle')}).click(); true")
    drow = f'{ed} tr.grant-task-row[data-task-id="{direct["task_id"]}"]'
    c.wait_for(f"!!document.querySelector({json.dumps(drow + ' .grant-wake-select')})", timeout=5)
    self.set_select(c, drow + ' .grant-wake-select', 'listed')
    c.wait_for(f"!!document.querySelector({json.dumps(drow + ' .grant-agents-list input')})", timeout=5)
    c.eval(f"document.querySelector({json.dumps(drow + ' .grant-agents-list input')}).click(); true")
    self.click(c, f'{ed} .guest-access-actions .primary')
    c.wait_for(f"!document.querySelector({json.dumps(ed)})", timeout=8)
    saved = c.eval("window.__sent.filter((x) => x.method === 'PATCH').pop().body")
    self.assertNotIn('project_ids', saved)
    self.assertNotIn('task_ids', saved)
    detail = self.owner.call('GET', f'/api/v1/admin/guests/{gid}')
    self.assertEqual([(g['project_id'], g['wake']) for g in detail['project_grants']], [(pid, 'none')])
    dt = next(t for t in detail['task_grants'] if t['task_id'] == direct['task_id'])
    self.assertEqual((dt['wake'], dt['grant_mode'], dt['agent_ids']), ('listed', 'direct', [first_agent]))
    # iii. A reload shows the stored wake.
    c.navigate(self.proxy.base + '/')
    c.wait_for('!!S.board', timeout=12)
    self.guests_tab(c)
    sel = self.open_alice(c)
    self.click(c, f'{sel} .guest-edit')
    c.wait_for(f"!!document.querySelector({json.dumps(prow + ' .grant-wake-select')})", timeout=8)
    self.assertEqual(c.eval(f"document.querySelector({json.dumps(prow + ' .grant-wake-select')}).value"), 'none')
    c.eval(f"document.querySelector({json.dumps(orow + ' .grant-toggle')}).click(); true")
    c.wait_for(f"!!document.querySelector({json.dumps(drow + ' .grant-wake-select')})", timeout=5)
    self.assertEqual(c.eval(f"[document.querySelector({json.dumps(drow + ' .grant-wake-select')}).value,"
                            f" document.querySelector({json.dumps(drow + ' .grant-agents-sum')}).textContent]"), ['listed', '1 agent'])
    self.click(c, f'{sel} .guest-edit')
    # iv. Live widgets: the token switch explains why it is off until the Guest switch and Read and post allow it.
    tok = f'{sel} .guest-token-live-switch'
    self.assertEqual(c.eval(f"[document.querySelector('{tok}').disabled, document.querySelector('{sel} .guest-live-reason').textContent]"),
                     [True, 'Turn on Live widgets for this guest first.'])
    self.click(c, f'{sel} .guest-live-switch')
    c.wait_for(f"document.querySelector('{sel} .guest-live-switch')?.getAttribute('aria-checked') === 'true'", timeout=8)
    self.assertEqual(c.eval(f"document.querySelector('{sel} .guest-live-reason').textContent"), 'API access must be Read and post.')
    self.set_select(c, f'{sel} .guest-api-select', 'read_post')
    c.wait_for(f"!document.querySelector('{tok}')?.disabled", timeout=8)
    self.click(c, tok)
    c.wait_for(f"document.querySelector('{tok}')?.getAttribute('aria-checked') === 'true'", timeout=8)
    detail = self.owner.call('GET', f'/api/v1/admin/guests/{gid}')
    self.assertEqual((detail['can_create_live_widget'], detail['token_can_create_live_widget'],
                      detail['effective_token_can_create_live_widget']), (True, True, True))
    eff = c.eval(f"[...document.querySelectorAll('{sel} .guest-effective-list li')].map((x) => x.textContent)")
    self.assertEqual(eff[:3], ['Wakes no agents: messages to agents are off.', 'Live widgets: on in the browser and Guest Shell.',
                               'API token live widgets: on.'])   # Task #366 appends the widget-edit lines
    self.clean(c)

  def test_phone_guest_admin_wake_controls_fit_and_reach_44px(self):
    c = self.page(390, 844, 'dark')
    self.guests_tab(c)
    sel = self.open_alice(c)
    self.click(c, f'{sel} .guest-edit')
    ed = f'{sel} .guest-access-editor'
    c.wait_for(f"!!document.querySelector({json.dumps(ed + ' .grant-wake-select')})", timeout=8)
    info = c.eval(f"""(() => {{ const s = document.querySelector({json.dumps(ed + ' .grant-wake-select')}), sw = document.querySelector('{sel} .guest-live-switch');
      return {{ wake: Math.round(s.getBoundingClientRect().height), overflow: document.documentElement.scrollWidth > innerWidth + 1,
               ed: document.querySelector({json.dumps(ed)}).scrollWidth <= document.querySelector({json.dumps(ed)}).clientWidth + 1,
               sw: Math.round(sw.getBoundingClientRect().height) }}; }})()""")
    self.assertGreaterEqual(info['wake'], 44, info)
    self.assertFalse(info['overflow'], info)
    self.assertTrue(info['ed'], info)
    # The agent picker's checkboxes reach 44px on the phone too.
    pid = self.project['id']
    prow = f'{ed} tr.grant-project-row[data-project-id="{pid}"]'
    self.set_select(c, prow + ' .grant-wake-select', 'listed')
    c.wait_for(f"!!document.querySelector({json.dumps(prow + ' details.grant-agents[open] .grant-agents-list .grant-check')})", timeout=5)
    hs = c.eval(f"[...document.querySelectorAll({json.dumps(prow + ' .grant-agents-list .grant-check')})].map((x) => Math.round(x.getBoundingClientRect().height))")
    self.assertTrue(hs and min(hs) >= 44, hs)
    self.clean(c)

  # --- R2: direct tasks under a shared project, and the Effective summary ----------------------------------------------

  def test_direct_task_wake_survives_reopen_and_parent_removal(self):
    gid, agent = self.alice(), self.agents[0]['id']
    detail = self.owner.call('GET', f'/api/v1/admin/guests/{gid}')
    direct = next(t for t in detail['task_grants'] if t['grant_mode'] != 'inherit_restriction')
    other = direct['project_id']
    # Saved: the direct task's parent project is shared too, and the task wakes one listed agent.
    self.owner.call('PATCH', f'/api/v1/admin/guests/{gid}', {
      'project_grants': [{'project_id': self.project['id'], 'wake': 'all'}, {'project_id': other, 'wake': 'all'}],
      'task_grants': [{'task_id': direct['task_id'], 'wake': 'listed', 'agent_ids': [agent], 'grant_mode': 'direct'}]})
    c = self.page()
    self.guests_tab(c)
    sel = self.open_alice(c)
    self.click(c, f'{sel} .guest-edit')
    ed = f'{sel} .guest-access-editor'
    orow = f'{ed} tr.grant-project-row[data-project-id="{other}"]'
    c.wait_for(f"!!document.querySelector({json.dumps(orow + ' .grant-toggle')})", timeout=8)
    c.eval(f"document.querySelector({json.dumps(orow + ' .grant-toggle')}).click(); true")
    drow = f'{ed} tr.grant-task-row[data-task-id="{direct["task_id"]}"]'
    c.wait_for(f"!!document.querySelector({json.dumps(drow + ' .grant-wake-select')})", timeout=5)
    # Reopen shows the saved listed wake, not "As project".
    self.assertEqual(c.eval(f"[document.querySelector({json.dumps(drow + ' .grant-wake-select')}).value,"
                            f" document.querySelector({json.dumps(drow + ' .grant-agents-sum')}).textContent]"), ['listed', '1 agent'])
    # Unsharing the parent in the same edit keeps the direct task and its wake.
    c.eval(f"document.querySelector({json.dumps(orow + ' input[type=checkbox]')}).click(); true")
    c.wait_for(f"!document.querySelector({json.dumps(orow)}).classList.contains('is-selected')", timeout=5)
    self.click(c, f'{ed} .guest-access-actions .primary')
    c.wait_for(f"!document.querySelector({json.dumps(ed)})", timeout=8)
    detail = self.owner.call('GET', f'/api/v1/admin/guests/{gid}')
    self.assertEqual([g['project_id'] for g in detail['project_grants']], [self.project['id']])
    dt = next(t for t in detail['task_grants'] if t['task_id'] == direct['task_id'])
    self.assertEqual((dt['wake'], dt['grant_mode'], dt['agent_ids']), ('listed', 'direct', [agent]))
    # Editing the direct task's agents alone (no other change) is saved.
    sel = self.open_alice(c)
    self.click(c, f'{sel} .guest-edit')
    c.wait_for(f"!!document.querySelector({json.dumps(orow + ' .grant-toggle')})", timeout=8)
    c.eval(f"document.querySelector({json.dumps(orow + ' .grant-toggle')}).click(); true")
    c.wait_for(f"!!document.querySelector({json.dumps(drow + ' .grant-agents-list input')})", timeout=5)
    if not c.eval(f"document.querySelector({json.dumps(drow + ' details.grant-agents')}).open"):
      c.eval(f"document.querySelector({json.dumps(drow + ' .grant-agents-sum')}).click(); true")
    c.eval(f"[...document.querySelectorAll({json.dumps(drow + ' .grant-agents-list input')})].find((x) => x.checked).click(); true")
    self.click(c, f'{ed} .guest-access-actions .primary')
    c.wait_for(f"!document.querySelector({json.dumps(ed)})", timeout=8)
    dt = next(t for t in self.owner.call('GET', f'/api/v1/admin/guests/{gid}')['task_grants'] if t['task_id'] == direct['task_id'])
    self.assertEqual((dt['wake'], dt['agent_ids']), ('listed', []))
    # The summary counts a listed wake with nobody on the list as no agents.
    self.owner.call('PATCH', f'/api/v1/admin/guests/{gid}', {'can_message_agents': True})
    c.navigate(self.proxy.base + '/')
    c.wait_for('!!S.board', timeout=12)
    self.guests_tab(c)
    sel = self.open_alice(c)
    self.assertEqual(c.eval(f"document.querySelector('{sel} .guest-effective-list li').textContent"),
                     'Wakes all agents in 1 project · no agents in 1 shared task.')
    self.clean(c)

  def test_effective_summary_with_messages_on_and_no_grants(self):
    nog = self.people['no-grants'][1]['principal_id']
    self.owner.call('PATCH', f'/api/v1/admin/guests/{nog}', {'can_message_agents': True})
    c = self.page()
    self.guests_tab(c)
    sel = f'#guest-admin-content .guest-card[data-guest-id="{nog}"]'
    c.wait_for(f"!!document.querySelector('{sel} .guest-row-toggle')", timeout=10)
    self.click(c, f'{sel} .guest-row-toggle')
    c.wait_for(f"!!document.querySelector('{sel} .guest-effective-list li')", timeout=10)
    self.assertEqual(c.eval(f"document.querySelector('{sel} .guest-effective-list li').textContent"), 'No shared chats.')
    self.clean(c)

  # --- 2. The Guest's own token panel: read only, through rotation, reset by revocation ------------------------------

  def test_guest_token_panel_shows_the_effective_capability_read_only(self):
    gid = self.alice()
    self.owner.call('PATCH', f'/api/v1/admin/guests/{gid}', {'api_ceiling': 'read_post', 'can_create_live_widget': True})
    guest = self.people['alice'][0]
    guest.call('PATCH', '/api/v1/me/guest-token', {'enabled': True})
    self.owner.call('PATCH', f'/api/v1/admin/guests/{gid}', {'token_can_create_live_widget': True})
    gproxy = board.QAProxy(self.home, browser_auth=True)
    self.addCleanup(gproxy.close)
    c = Chrome().open_page(1440, 900)
    self.addCleanup(c.close)
    c.navigate(gproxy.base + '/guest')
    c.wait_for("!document.querySelector('#login').hidden && document.activeElement.matches('#login-form input')", timeout=8)
    self.board_signin(c, 'alice')

    def panel():
      self.board_click(c, '#guest-identity')
      c.wait_for("document.querySelector('#avatar-dialog').open && !document.querySelector('#av-guest-api').hidden", timeout=6)
      self.board_click(c, '#av-guest-api')
      c.wait_for("!!document.querySelector('#guest-token-dialog')?.open && !!document.querySelector('#guest-token-dialog .guest-token-live')", timeout=8)
      return c.eval("document.querySelector('#guest-token-dialog .guest-token-live').textContent")

    self.assertTrue(panel().startswith('Live widgets: on'))
    # Read only: nothing in the panel can change it.
    self.assertEqual(c.eval("document.querySelectorAll('#guest-token-dialog .guest-token-live button, #guest-token-dialog .guest-token-live input').length"), 0)
    rotate = c.eval("!!document.querySelector('#guest-token-dialog .guest-token-controls button')")
    if rotate:
      c.eval("[...document.querySelectorAll('#guest-token-dialog button')].find((b) => /rotate/i.test(b.textContent))?.click(); true")
      time.sleep(0.6)
      self.assertTrue(c.eval("document.querySelector('#guest-token-dialog .guest-token-live').textContent").startswith('Live widgets: on'))
    c.eval("document.querySelector('#guest-token-dialog').close(); true")
    # The host turns the token's switch off: the next look says why.
    self.owner.call('PATCH', f'/api/v1/admin/guests/{gid}', {'token_can_create_live_widget': False})
    txt = panel()
    self.assertEqual(txt, 'Live widgets: offYour host has not allowed live widgets for this token.')
    c.eval("document.querySelector('#guest-token-dialog').close(); true")
    self.owner.call('POST', f'/api/v1/admin/guests/{gid}/token/revoke', {})
    self.assertTrue(panel().startswith('Live widgets: off'))
    self.clean(c, allow=('401',))

  # --- 3. The Guest author chip --------------------------------------------------------------------------------------

  def guest_widget(self, title='Guest365'):
    gid = self.alice()
    proj = self.owner.call('GET', f"/api/v1/projects/{self.project['id']}")
    proj = proj.get('project', proj)
    members = {m['id'] if isinstance(m, dict) else m for m in (proj.get('members') or proj.get('member_ids') or [])}
    ctrl = next(a for a in self.agents if a['id'] in members)
    handle = ctrl['handle']
    self.home.agents[handle].call('POST', '/api/v1/checkin', {
      'instance_id': f'qa-{handle}', 'modes': ['queue', 'jump'], 'status': {},
      'capabilities': {'images': False, 'files': False, 'guest_widget_actions': True, 'guest_tool_mode': 'none'}})
    self.owner.call('PATCH', f'/api/v1/admin/guests/{gid}', {'can_message_agents': True, 'can_create_live_widget': True})
    guest = self.people['alice'][0]
    msg = guest.call('POST', f"/api/v1/conversations/{self.project['conversation_id']}/widgets", {
      'html': GUEST_HTML.replace('Guest365', title), 'mode': 'live', 'title': title, 'summary': 'From a guest',
      'controller_principal_id': ctrl['id']})['message']
    return msg, handle

  def chip(self, c, mid):
    k = json.dumps(self.card(mid))
    return c.eval(f"""(() => {{ const card = document.querySelector({k}), a = card && card.querySelector('.lw-author'),
      h = card && card.querySelector('.lw-head');
      return {{ text: a && !a.hidden ? a.textContent : null, fits: !!h && h.scrollWidth <= h.clientWidth + 1,
               shown: !!a && !a.hidden && a.getBoundingClientRect().width > 0 }}; }})()""")

  def test_guest_author_chip_inline_full_float_and_swaps(self):
    msg, ctrl = self.guest_widget()
    mid = msg['id']
    c = self.page()
    self.open_conv(c, self.project['conversation_id'])
    k = json.dumps(self.card(mid))
    c.wait_for(f"!!document.querySelector({k} + ' .lw-author:not([hidden])')", timeout=12)
    want = 'by Alice · Guest'
    self.assertEqual(self.chip(c, mid), {'text': want, 'fits': True, 'shown': True})
    # Full view and float keep the chip and fit it.
    self.click(c, self.card(mid) + ' .lw-tool[aria-label="Open full view"]')
    c.wait_for(f"document.querySelector({k}).classList.contains('is-expanded') || !!document.querySelector('.lw-card.is-expanded')", timeout=5)
    self.assertEqual(self.chip(c, mid)['text'], want)
    self.assertTrue(self.chip(c, mid)['fits'])
    self.click(c, self.card(mid) + ' .lw-tool.close')
    time.sleep(0.3)
    self.click(c, self.card(mid) + ' .lw-tool[aria-label="Float widget"]')
    c.wait_for(f"document.querySelector({k}).matches('.is-floating')", timeout=5)
    self.assertEqual(self.chip(c, mid), {'text': want, 'fits': True, 'shown': True})
    self.click(c, self.card(mid) + ' .lw-tool.float')
    c.wait_for(f"!document.querySelector({k}).matches('.is-floating')", timeout=5)
    # An identical-byte swap keeps the Guest author; a different bundle from the controller takes authorship over.
    agent = self.home.agents[ctrl]
    st = agent.call('GET', f'/api/v1/messages/{mid}/widget')
    agent.call('PATCH', f'/api/v1/messages/{mid}/widget', {'expected_rev': st['rev'], 'html': GUEST_HTML})
    time.sleep(1.0)
    self.assertEqual(self.chip(c, mid)['text'], want)
    st = agent.call('GET', f'/api/v1/messages/{mid}/widget')
    agent.call('PATCH', f'/api/v1/messages/{mid}/widget', {'expected_rev': st['rev'], 'html': '<b>Controller bundle</b>'})
    c.wait_for(f"!!document.querySelector({k} + ' .lw-author[hidden]')", timeout=10)
    self.clean(c)

  def test_guest_author_chip_on_the_phone_dock_and_ended_by_revocation(self):
    msg, _ = self.guest_widget('Dock365')
    mid = msg['id']
    c = self.page(390, 844)
    self.open_conv(c, self.project['conversation_id'])
    k = json.dumps(self.card(mid))
    c.wait_for(f"!!document.querySelector({k} + ' .lw-author:not([hidden])')", timeout=12)
    c.eval(f"document.querySelector({k}).scrollIntoView({{block: 'center'}}); true")
    self.click(c, self.card(mid) + ' .lw-tool[aria-label="Dock at the top"]')
    c.wait_for(f"document.querySelector({k}).matches('.is-floating.is-dock')", timeout=5)
    self.assertEqual(self.chip(c, mid), {'text': 'by Alice · Guest', 'fits': True, 'shown': True})
    self.assertLessEqual(c.eval("document.documentElement.scrollWidth"), 390)
    # Disabling the Guest ends their live widgets at once; the card says so and keeps the attribution.
    self.owner.call('DELETE', f'/api/v1/admin/guests/{self.alice()}')
    c.wait_for(f"document.querySelector({k} + ' .lw-badge')?.textContent === 'Ended'", timeout=10)
    self.assertEqual(self.chip(c, mid)['text'], 'by Alice · Guest')
    self.clean(c)


  LONG = 'Quarterly planning board for the guest team!'          # 44 characters

  def kind_visible(self, c, mid):
    k = json.dumps(self.card(mid))
    return c.eval(f"""(() => {{ const card = document.querySelector({k}), h = card.querySelector('.lw-head'),
      a = card.querySelector('.lw-author'), s = card.querySelector('.lw-author-kind'), hr = h.getBoundingClientRect(), sr = s.getBoundingClientRect();
      return {{ authorW: Math.round(a.getBoundingClientRect().width), kindW: Math.round(sr.width),
               inside: sr.left >= hr.left - 1 && sr.right <= hr.right + 1, fits: h.scrollWidth <= h.clientWidth + 1,
               headW: Math.round(hr.width) }}; }})()""")

  def assert_attributed(self, c, mid, where):
    got = self.kind_visible(c, mid)
    self.assertTrue(got['authorW'] > 0 and got['kindW'] > 0 and got['inside'] and got['fits'], (where, got))

  def test_a_long_title_never_hides_the_guest_attribution(self):
    self.assertEqual(len(self.LONG), 44)
    msg, _ = self.guest_widget(self.LONG)
    mid = msg['id']
    c = self.page()
    self.open_conv(c, self.project['conversation_id'])
    k = json.dumps(self.card(mid))
    c.wait_for(f"!!document.querySelector({k} + ' .lw-author:not([hidden])')", timeout=12)
    self.assert_attributed(c, mid, 'desktop inline')
    self.click(c, self.card(mid) + ' .lw-tool[aria-label="Float widget"]')
    c.wait_for(f"document.querySelector({k}).matches('.is-floating')", timeout=5)
    self.assert_attributed(c, mid, 'desktop float')
    self.click(c, self.card(mid) + ' .lw-tool.float')
    p = self.page(390, 844)
    self.open_conv(p, self.project['conversation_id'])
    p.wait_for(f"!!document.querySelector({k} + ' .lw-author:not([hidden])')", timeout=12)
    p.eval(f"document.querySelector({k}).scrollIntoView({{block: 'center'}}); true")
    self.assert_attributed(p, mid, 'phone inline')
    self.click(p, self.card(mid) + ' .lw-tool[aria-label="Dock at the top"]')
    p.wait_for(f"document.querySelector({k}).matches('.is-floating.is-dock')", timeout=5)
    self.assert_attributed(p, mid, 'phone dock')
    self.clean(c)
    self.clean(p)

  # --- R3: the summary intersects project and task; a 300px float keeps the attribution and the Dock pill ------------

  def summary_line(self, c, sel):
    c.wait_for(f"!!document.querySelector('{sel} .guest-effective-list li')", timeout=10)
    return c.eval(f"document.querySelector('{sel} .guest-effective-list li').textContent")

  def test_effective_summary_intersects_the_parent_project_and_the_direct_task(self):
    gid = self.alice()
    a, b = self.agents[0]['id'], self.agents[1]['id']
    direct = next(t for t in self.owner.call('GET', f'/api/v1/admin/guests/{gid}')['task_grants'] if t['grant_mode'] != 'inherit_restriction')
    other, tid = direct['project_id'], direct['task_id']
    cases = [
      ({'project_id': other, 'wake': 'none'}, {'task_id': tid, 'wake': 'all', 'grant_mode': 'direct'},
       'Wakes no agents in 1 project · no agents in 1 shared task.'),
      ({'project_id': other, 'wake': 'listed', 'agent_ids': [a]}, {'task_id': tid, 'wake': 'listed', 'agent_ids': [b], 'grant_mode': 'direct'},
       'Wakes listed agents in 1 project · no agents in 1 shared task.'),
    ]
    c = self.page()
    for proj, task, want in cases:
      with self.subTest(project=proj['wake'], task=task['wake']):
        self.owner.call('PATCH', f'/api/v1/admin/guests/{gid}', {'can_message_agents': True, 'project_grants': [proj], 'task_grants': [task]})
        c.navigate(self.proxy.base + '/')
        c.wait_for('!!S.board', timeout=12)
        self.guests_tab(c)
        sel = self.open_alice(c)
        self.assertEqual(self.summary_line(c, sel), want)
        # The stored direct task is untouched by the summary.
        dt = next(t for t in self.owner.call('GET', f'/api/v1/admin/guests/{gid}')['task_grants'] if t['task_id'] == tid)
        self.assertEqual((dt['wake'], dt['grant_mode'], dt['agent_ids']), (task['wake'], 'direct', task.get('agent_ids', [])))
    self.clean(c)

  def test_a_300px_float_keeps_guest_and_the_dock_pill_for_short_and_long_names(self):
    c = self.page()
    for name in ('Alice', 'Dr. Maximilian Guestington'):
      with self.subTest(name=name):
        with self.home.app.db.tx() as conn:
          conn.execute('UPDATE principals SET display_name=? WHERE id=?', (name, self.alice()))
        msg, _ = self.guest_widget(self.LONG)
        mid = msg['id']
        k = json.dumps(self.card(mid))
        c.eval(f"localStorage.setItem('lyra.widgets.floatRect.v1:local:{mid}', JSON.stringify({{ x: 400, y: 120, w: 300, h: 200 }})); true")
        c.navigate(self.proxy.base + '/')
        c.wait_for('!!S.board', timeout=12)
        self.open_conv(c, self.project['conversation_id'])
        c.wait_for(f"!!document.querySelector({k} + ' .lw-author:not([hidden])')", timeout=12)
        c.eval(f"document.querySelector({k}).scrollIntoView({{block: 'center'}}); true")
        self.click(c, self.card(mid) + ' .lw-tool[aria-label="Float widget"]')
        c.wait_for(f"document.querySelector({k}).matches('.is-floating')", timeout=5)
        got = c.eval(f"""(() => {{ const card = document.querySelector({k}), h = card.querySelector('.lw-head'), hr = h.getBoundingClientRect();
          const a = card.querySelector('.lw-author').getBoundingClientRect(), s = card.querySelector('.lw-author-kind').getBoundingClientRect();
          const d = card.querySelector('.lw-tool.float').getBoundingClientRect();
          return {{ w: Math.round(card.getBoundingClientRect().width), fits: h.scrollWidth <= h.clientWidth,
                   kind: s.width > 0 && s.left >= a.left - 0.5 && s.right <= a.right + 0.5 && s.right <= hr.right,
                   dock: d.width > 0 && d.left >= hr.left && d.right <= hr.right + 0.5,
                   label: card.querySelector('.lw-tool.float').getAttribute('aria-label'),
                   text: card.querySelector('.lw-author').textContent }}; }})()""")
        self.assertEqual(got['w'], 300, got)
        self.assertEqual((got['fits'], got['kind'], got['dock'], got['label']), (True, True, True, 'Dock widget'), got)
        self.assertEqual(got['text'], f'by {name} · Guest')
        self.click(c, self.card(mid) + ' .lw-tool.float')
        c.wait_for(f"!document.querySelector({k}).matches('.is-floating')", timeout=5)
    self.clean(c)

if __name__ == '__main__':
  unittest.main()
