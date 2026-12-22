"""Task #321 Batch B2 real two-server TLS HTTPS Chrome E2E tests."""

import json
import os
from pathlib import Path
import secrets
import ssl
import sys
import tempfile
import time
import unittest

TESTS = Path(__file__).resolve().parent
SERVER = TESTS.parent
for _p in (str(SERVER), str(TESTS), str(TESTS / 'js')):
  if _p not in sys.path:
    sys.path.insert(0, _p)

from cdp import Chrome, find_chrome  # noqa: E402
from qa_board import PASSWORD, png_bytes  # noqa: E402
import test_board_e2e as board_e2e  # noqa: E402
import test_task310_b2_e2e as _t310  # noqa: E402


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task321Batch2E2E(unittest.TestCase):
  board_click = board_e2e.WiredBoardTests.board_click
  board_key = staticmethod(board_e2e.WiredBoardTests.board_key)
  _click_and_wait_reload = _t310.Task310Batch2TwoServerHttpsE2E._click_and_wait_reload
  _start_tls_server = _t310.Task310Batch2TwoServerHttpsE2E._start_tls_server
  _stop_server = _t310.Task310Batch2TwoServerHttpsE2E._stop_server

  @classmethod
  def setUpClass(cls):
    if not find_chrome():
      raise RuntimeError('Chrome not found')
    cls.openssl = _t310._find_openssl()
    if not cls.openssl:
      raise unittest.SkipTest('openssl binary not available for TLS test certificates')

  def test_batch_b2_unified_chats_projects_and_guest_popover(self):
    tmp = tempfile.mkdtemp(prefix='lyra_t321_b2_')
    cert_dir = Path(tmp) / 'certs'
    cert_dir.mkdir(parents=True, exist_ok=True)
    cert, key = _t310._make_san_cert(self.openssl, cert_dir)
    ssl_ctx = ssl.create_default_context(cafile=str(cert))
    ssl_ctx.check_hostname = False
    ssl_ctx.verify_mode = ssl.CERT_NONE

    home = self._start_tls_server(Path(tmp) / 'home_data', cert, key,
                                  extra_env={'LYRA_COOKIE_SECRET': secrets.token_hex(32)})
    ext = self._start_tls_server(Path(tmp) / 'ext_data', cert, key,
                                 extra_env={'LYRA_COOKIE_SECRET': secrets.token_hex(32)})
    self.addCleanup(self._stop_server, home)
    self.addCleanup(self._stop_server, ext)

    # Seed Home org: Owner + 1 agent + active project (same proj & conv ID = 1/2 as ext) + Home DM + 6 guests.
    h_owner = _t310._HttpsClient(home['base'], ssl_ctx)
    h_owner.call('POST', '/api/v1/auth/login', {'username': 'owner', 'password': PASSWORD, 'remember': True})
    h_owner_pid = home['app'].db.one("SELECT id FROM principals WHERE kind='owner' LIMIT 1")['id']
    _, h_inv1 = h_owner.call('POST', '/api/v1/admin/invites', {'display_name': 'Atlas', 'handle': 'atlas'})
    h_ag1 = _t310._HttpsClient(home['base'], ssl_ctx)
    _, h_j1 = h_ag1.call('POST', '/api/v1/join', {
      'invite_code': h_inv1['code'], 'client_key': 'home-atlas-01234567', 'handle': 'atlas',
      'host': 'home-box', 'provider': 'claude', 'runtime': 'claude-code', 'connector': 'lyra-link',
      'address': 'claude://home-box/atlas', 'modes': ['queue'],
    })
    h_ag1.token = h_j1['token']
    h_pid = h_j1['principal']['id']
    _, h_proj_res = h_owner.call('POST', '/api/v1/projects', {
      'name': 'Orion Platform', 'pm_principal_id': h_pid, 'member_ids': [h_pid],
    })
    h_proj = h_proj_res['project']
    _, h_dm_res = h_owner.call('POST', '/api/v1/messages', {'to': 'atlas', 'body': 'Home DM baseline'})
    h_dm_cid = h_dm_res['message']['conversation_id']
    h_dm_base_mid = h_dm_res['message']['id']
    _, h_task_res = h_owner.call('POST', f"/api/v1/projects/{h_proj['id']}/tasks", {
      'title': 'Home Kickoff', 'assignee_ids': [h_pid],
    })
    h_task = h_task_res['task']

    guest_specs = [
      ('Maya Lin', 'maya', True),
      ('Owen Park', 'owen', True),
      ('Priya Nair', 'priya', True),
      ('Samir Patel', 'samir', True),
      ('Tessa Brooks', 'tessa', False),
      ('Nadia Chen', 'nadia', False),
    ]
    guest_clients = []
    for display_name, username, full_proj in guest_specs:
      payload = {'label': display_name}
      if full_proj:
        payload['project_ids'] = [h_proj['id']]
      else:
        payload['task_ids'] = [h_task['id']]
      _, ginv = h_owner.call('POST', '/api/v1/admin/guests/invites', payload)
      gc = _t310._HttpsClient(home['base'], ssl_ctx)
      _, gsign = gc.call('POST', '/api/v1/auth/guest/signup', {
        'code': ginv['code'], 'username': username, 'password': PASSWORD,
      })
      guest_clients.append((username, display_name, gsign['user']['principal_id'], gc))

    # Seed External partner org: identical IDs to Home project/conv, PNG avatars, restricted md, milestone.
    e_owner = _t310._HttpsClient(ext['base'], ssl_ctx)
    e_owner.call('POST', '/api/v1/auth/login', {'username': 'owner', 'password': PASSWORD, 'remember': True})
    _, e_inv = e_owner.call('POST', '/api/v1/admin/invites', {'display_name': 'NorthBot', 'handle': 'northbot'})
    e_agent = _t310._HttpsClient(ext['base'], ssl_ctx)
    _, e_j = e_agent.call('POST', '/api/v1/join', {
      'invite_code': e_inv['code'], 'client_key': 'ext-north-01234567', 'handle': 'northbot',
      'host': 'north-box', 'provider': 'claude', 'runtime': 'claude-code', 'connector': 'lyra-link',
      'address': 'claude://north-box/northbot', 'modes': ['queue'],
    })
    e_agent.token = e_j['token']
    e_pid = e_j['principal']['id']
    e_owner.call('POST', f'/api/v1/admin/principals/{e_pid}/avatar', raw=png_bytes(48, 48),
                 headers={'Content-Type': 'image/png'})

    _, e_proj_res = e_owner.call('POST', '/api/v1/projects', {
      'name': 'Helios Core',
      'description': 'Partner **Helios** spec with `telemetry`.\n\n<img src="x" onerror="alert(1)">',
      'pm_principal_id': e_pid, 'member_ids': [e_pid],
    })
    e_proj = e_proj_res['project']
    e_owner.call('POST', f"/api/v1/admin/projects/{e_proj['id']}/avatar", raw=png_bytes(48, 48),
                 headers={'Content-Type': 'image/png'})
    _, e_task_res = e_owner.call('POST', f"/api/v1/projects/{e_proj['id']}/tasks", {
      'title': 'Partner Audit Task', 'assignee_ids': [e_pid],
    })
    e_task = e_task_res['task']
    e_agent.call('POST', f"/api/v1/tasks/{e_task['id']}/history", {
      'kind': 'milestone', 'stage': 'build', 'verdict': 'passed', 'summary': 'Remote Milestone Alpha',
    })
    _, e_ginv = e_owner.call('POST', '/api/v1/admin/guests/invites', {
      'label': 'Home Owner Guest', 'project_ids': [e_proj['id']], 'task_ids': [e_task['id']],
    })
    e_guest = _t310._HttpsClient(ext['base'], ssl_ctx)
    _, e_gsign = e_guest.call('POST', '/api/v1/auth/guest/signup', {
      'code': e_ginv['code'], 'username': 'guest_north', 'password': PASSWORD,
    })
    e_owner.call('PATCH', f"/api/v1/admin/guests/{e_gsign['user']['principal_id']}", {'trusted_origin': home['base']})
    _, e_ref_res = e_owner.call('POST', f"/api/v1/conversations/{e_proj['conversation_id']}/messages", {
      'body': '@guest_north Remote baseline ref message',
    })
    e_ref_mid = e_ref_res['message']['id']
    _, e_shell = e_guest.call('POST', '/api/v1/auth/guest/shell-login', {
      'username': 'guest_north', 'password': PASSWORD, 'remember': True,
    }, headers={'Origin': home['base']})
    h_owner.call('POST', '/api/v1/federation/saved-orgs', {
      'memo_name': 'Northstar Lab',
      'server_url': ext['base'],
      'username': 'guest_north',
      'cred_kind': 'shell_token',
      'token': e_shell['token'],
      'cred_expires_at': e_shell['expires_at'],
    })

    # Verify IDs actually collide between Home and Remote project conversations.
    self.assertEqual(h_proj['conversation_id'], e_proj['conversation_id'])

    # Owner Chrome session
    c = Chrome(ignore_cert_errors=True).open_page(1440, 900, mobile=False)
    self.addCleanup(c.close)
    c.navigate(home['base'] + '/')
    c.wait_for("!document.querySelector('#login').hidden && document.activeElement.matches('#login-form input')", timeout=10)
    c.eval("document.querySelector('#login-user').value='owner';document.querySelector('#login-pass').value=" + json.dumps(PASSWORD))
    self._click_and_wait_reload(c, '#login-submit')

    # 1. Item 6: External Chats respects Direct | Projects toggle, empty org text, inactive badge unreads.
    c.wait_for("!!document.querySelector('#ext-orgs-sidebar .conv-empty') && !!document.querySelector('.conv-seg .seg-btn[data-conv-tab=\"group\"] .count-badge')", timeout=15)
    dm_tab_audit = c.eval("""(() => ({
      convTabChecked: document.querySelector('.conv-seg .seg-btn[data-conv-tab="dm"]')?.getAttribute('aria-checked'),
      extGroupRows: document.querySelectorAll('#ext-orgs-sidebar .conv-row.is-group').length,
      extEmptyText: document.querySelector('#ext-orgs-sidebar .conv-empty')?.textContent || '',
      projBadge: document.querySelector('.conv-seg .seg-btn[data-conv-tab="group"] .count-badge')?.textContent || '',
    }))()""")
    self.assertEqual(dm_tab_audit['convTabChecked'], 'true', dm_tab_audit)
    self.assertEqual(dm_tab_audit['extGroupRows'], 0, dm_tab_audit)
    self.assertEqual(dm_tab_audit['extEmptyText'], 'No direct chats', dm_tab_audit)
    self.assertEqual(dm_tab_audit['projBadge'], '1', dm_tab_audit)

    # Item 2: projectBranch guard when project is null renders a clean convRow without throwing.
    null_proj_check = c.eval("""(() => {
      const nodes = projectBranch({
        conv: { id: 8888, kind: 'task', title: 'Orphan Race Task', last: null, members: [] },
        project: null, tasks: [], total: 0, unread: 0, at: 0,
      });
      return nodes.map(n => ({ isRow: n.classList.contains('conv-row'), hasExpand: !!n.querySelector('.conv-expand'), text: n.textContent }));
    })()""")
    self.assertEqual(len(null_proj_check), 1)
    self.assertTrue(null_proj_check[0]['isRow'])
    self.assertFalse(null_proj_check[0]['hasExpand'])

    # Switch Home #conv-list to Projects tab -> Home & Remote project branches render side-by-side + blob avatar.
    self.board_click(c, '.conv-seg [data-conv-tab="group"]')
    c.wait_for(f"!!document.querySelector('#conv-list .conv-row[data-conv-id=\"{h_proj['conversation_id']}\"] .conv-main') && !!document.querySelector('#ext-orgs-sidebar .conv-row[data-ext-conv=\"{e_proj['conversation_id']}\"] .conv-expand')", timeout=8)
    c.wait_for(f"document.querySelector('#ext-orgs-sidebar .conv-row[data-ext-conv=\"{e_proj['conversation_id']}\"] img.avatar-img')?.src.startsWith('blob:')", timeout=10)
    chats_audit = c.eval("""(() => ({
      fedRemoteAv: document.querySelectorAll('.fed-remote-av').length,
      extConvRow: document.querySelectorAll('.ext-conv-row').length,
      oldScopeBar: document.querySelectorAll('#projects-scope-bar, #ext-projects, .ext-proj-org, .ext-proj-card, .ext-proj-task-row').length,
      hasAvatarClass: !!document.querySelector('#ext-orgs-sidebar .conv-row .avatar.has-image'),
      toggleCount: document.querySelectorAll('#ext-orgs-sidebar .ext-org-group-toggle').length,
    }))()""")
    self.assertEqual(chats_audit['fedRemoteAv'], 0)
    self.assertEqual(chats_audit['extConvRow'], 0)
    self.assertEqual(chats_audit['oldScopeBar'], 0)
    self.assertTrue(chats_audit['hasAvatarClass'])
    self.assertEqual(chats_audit['toggleCount'], 1)

    # Remote human_dm unread appears on inactive Direct toggle badge while on Projects tab.
    e_owner.call('POST', '/api/v1/messages', {'to': 'guest_north', 'body': 'Remote DM unread for Direct badge'})
    c.wait_for("document.querySelector('.conv-seg .seg-btn[data-conv-tab=\"dm\"] .count-badge')?.textContent === '1'", timeout=10)

    # Focus remote project row, press ArrowRight -> expands remote project & keeps focus in #ext-orgs-sidebar.
    c.eval(f"document.querySelector('#ext-orgs-sidebar .conv-row[data-ext-conv=\"{e_proj['conversation_id']}\"] .conv-main').focus()")
    self.board_key(c, 'ArrowRight', 39)
    c.wait_for(f"!!document.querySelector('#ext-orgs-sidebar .conv-row[data-ext-conv=\"{e_task['conversation_id']}\"]')", timeout=6)
    focused_in_ext = c.eval("""(() => ({
      inExt: !!document.activeElement?.closest('#ext-orgs-sidebar'),
      inHome: !!document.activeElement?.closest('#conv-list'),
      convId: document.activeElement?.closest('.conv-row')?.dataset.convId || null,
    }))()""")
    self.assertTrue(focused_in_ext['inExt'], focused_in_ext)
    self.assertFalse(focused_in_ext['inHome'], focused_in_ext)
    self.assertEqual(focused_in_ext['convId'], str(e_proj['conversation_id']))

    # Item 5: SSE message in sibling remote task preserves focus on remote project row in #ext-orgs-sidebar.
    e_owner.call('POST', f"/api/v1/conversations/{e_task['conversation_id']}/messages", {'body': '@guest_north SSE focus preservation ping'})
    c.wait_for(f"document.querySelector('#ext-orgs-sidebar .conv-row[data-ext-conv=\"{e_task['conversation_id']}\"] .count-badge')?.textContent === '1'", timeout=10)
    self.assertEqual(
      c.eval("document.activeElement?.closest('#ext-orgs-sidebar .conv-row')?.dataset.extConv || null"),
      str(e_proj['conversation_id']),
    )

    # ArrowUp / ArrowDown reaches .ext-org-group-toggle
    self.board_key(c, 'ArrowUp', 38)
    c.wait_for("document.activeElement?.classList.contains('ext-org-group-toggle')", timeout=4)

    # Verify Direct tab now renders remote human_dm and zero .is-group rows
    self.board_click(c, '.conv-seg [data-conv-tab="dm"]')
    c.wait_for("document.querySelectorAll('#ext-orgs-sidebar .conv-row').length === 1 && document.querySelectorAll('#ext-orgs-sidebar .conv-row.is-group').length === 0", timeout=6)

    # Open Home DM first so we can verify Item 1 unseen Home messages stay unread when opening Joined History / ref.
    def home_dm_cursor():
      row = home['app'].db.one(
        'SELECT last_read_message_id FROM conversation_reads WHERE principal_id=? AND conversation_id=?',
        (h_owner_pid, h_dm_cid),
      )
      return row['last_read_message_id'] if row else 0

    self.board_click(c, f'#conv-list .conv-row[data-conv-id="{h_dm_cid}"] .conv-main')
    c.wait_for(f"S.conv?.id === {h_dm_cid}", timeout=6)
    t_hr = time.time() + 6
    while home_dm_cursor() < h_dm_base_mid and time.time() < t_hr:
      time.sleep(0.05)
    self.assertGreaterEqual(home_dm_cursor(), h_dm_base_mid)

    # Switch back to Projects convTab so reload test verifies persisted remote expanded state.
    self.board_click(c, '.conv-seg [data-conv-tab="group"]')
    c.wait_for(f"!!document.querySelector('#ext-orgs-sidebar .conv-row[data-ext-conv=\"{e_task['conversation_id']}\"]')", timeout=6)

    # Expansion persisted in localStorage across reload
    stored_exp = json.loads(c.eval("localStorage.getItem('lyra.fed.expandedProjects.v1') || '{}'"))
    self.assertTrue(any(e_proj['id'] in v for v in stored_exp.values()), stored_exp)
    c.navigate(home['base'] + '/')
    c.wait_for("!!document.querySelector('#ext-orgs-sidebar .ext-org-group') && !!document.querySelector('.conv-seg [data-conv-tab=\"group\"]')", timeout=15)
    self.board_click(c, '.conv-seg [data-conv-tab="group"]')
    c.wait_for(f"!!document.querySelector('#ext-orgs-sidebar .conv-row[data-ext-conv=\"{e_task['conversation_id']}\"]')", timeout=10)

    # Trigger remote unread so .tab-ext-dot shows inside .proj-seg
    e_owner.call('POST', f"/api/v1/conversations/{e_task['conversation_id']}/messages", {'body': '@guest_north Unread ping for Projects dot'})

    # 2. Unified Projects panel switcher, org groups, read-only detail, restricted markdown, live refresh, History & ref jump.
    self.board_click(c, '[data-tab="projects"]')
    c.wait_for("!!document.querySelector('#projects .proj-list .proj-seg[role=\"radiogroup\"] .tab-ext-dot')", timeout=10)
    seg_info = c.eval("""(() => {
      const seg = document.querySelector('#projects .proj-list .proj-seg');
      const btns = [...seg.querySelectorAll('.seg-btn')];
      return {
        insideProjList: !!seg?.closest('#projects .proj-list'),
        mineChecked: btns[0]?.getAttribute('aria-checked'),
        mineTabIndex: btns[0]?.getAttribute('tabindex'),
        joinedChecked: btns[1]?.getAttribute('aria-checked'),
        joinedTabIndex: btns[1]?.getAttribute('tabindex'),
      };
    })()""")
    self.assertTrue(seg_info['insideProjList'])
    self.assertEqual((seg_info['mineChecked'], seg_info['mineTabIndex'], seg_info['joinedChecked'], seg_info['joinedTabIndex']),
                     ('true', '0', 'false', '-1'))

    # ArrowRight roving tabindex switches to Joined orgs
    c.eval("document.querySelector('#projects .proj-seg [data-projects-scope=\"mine\"]').focus()")
    self.board_key(c, 'ArrowRight', 39)
    c.wait_for("document.querySelector('#projects .proj-seg [data-projects-scope=\"joined\"]')?.getAttribute('aria-checked') === 'true' && !!document.querySelector('#projects .fed-proj-org')", timeout=8)
    joined_detail = c.eval("""(() => {
      const p = document.querySelector('#projects');
      const d = p.querySelector('.proj-detail');
      return {
        orgName: p.querySelector('.fed-proj-org-toggle .conv-group-title')?.textContent,
        cardCount: p.querySelectorAll('.fed-proj-org-body .proj-card').length,
        detailTitle: d.querySelector('.pane-title')?.textContent,
        orgBadge: d.querySelector('.fed-proj-org-pill')?.textContent,
        descText: d.querySelector('.msg-body')?.textContent || '',
        hasImgTag: d.querySelectorAll('.msg-body img').length,
        hasNewProj: !!p.querySelector('.add-btn'),
        hasEditBtn: [...d.querySelectorAll('button')].some(b => ['Edit project', 'Edit'].includes(b.textContent.trim())),
        hasMemory: !!d.querySelector('.proj-memory'),
        hasTaskPill: !!d.querySelector('.task .pill'),
        hasSelectStatus: !!d.querySelector('.task select'),
        hasBlobProjAvatar: d.querySelector('.proj-head img.avatar-img')?.src.startsWith('blob:') || false,
        hasHistBtn: !!d.querySelector('.task .task-history'),
      };
    })()""")
    self.assertEqual(joined_detail['orgName'], 'Northstar Lab')
    self.assertEqual(joined_detail['cardCount'], 1)
    self.assertEqual(joined_detail['detailTitle'], 'Helios Core')
    self.assertIn('Northstar Lab', joined_detail['orgBadge'])
    self.assertIn('Partner Helios spec', joined_detail['descText'])
    self.assertEqual(joined_detail['hasImgTag'], 0)
    self.assertFalse(joined_detail['hasNewProj'])
    self.assertFalse(joined_detail['hasEditBtn'])
    self.assertFalse(joined_detail['hasMemory'])
    self.assertTrue(joined_detail['hasTaskPill'])
    self.assertFalse(joined_detail['hasSelectStatus'])
    self.assertTrue(joined_detail['hasBlobProjAvatar'])
    self.assertTrue(joined_detail['hasHistBtn'])

    # Item 3: Live remote project description refresh via SSE without reload (includes #ref_mid for Item 1).
    e_owner.call('PATCH', f"/api/v1/projects/{e_proj['id']}", {
      'description': f"Live updated **Helios** description referencing #{e_ref_mid}.",
    })
    c.wait_for(
      f"(document.querySelector('#projects .proj-detail .msg-body')?.textContent || '').includes('Live updated Helios description referencing') && !!document.querySelector('#projects .proj-detail .msg-body .md-msg-ref')",
      timeout=10,
    )

    # Ensure Home DM is active & messages are loaded before switching to Projects, then post an unseen Home message.
    c.eval(f"setTab('chats'); openConv({h_dm_cid}, {{ user: true }});")
    c.wait_for(f"S.conv?.id === {h_dm_cid} && S.msgsConvId === {h_dm_cid}", timeout=8)
    self.board_click(c, '[data-tab="projects"]')
    c.wait_for("document.querySelector('#pane-projects').classList.contains('active') && !!document.querySelector('#projects .proj-detail .task .task-history')", timeout=6)
    _, h_unseen1 = h_ag1.call('POST', f'/api/v1/conversations/{h_dm_cid}/messages', {'body': 'Unseen Home DM 1'})
    h_unseen1_id = h_unseen1['message']['id']
    c.wait_for(f"S.convs.some(x => x.id === {h_dm_cid} && x.unread_count >= 1)", timeout=8)
    self.assertLess(home_dm_cursor(), h_unseen1_id)

    # Item 1a: History button opens remote timeline drawer visibly and keeps unseen Home DM unread.
    self.board_click(c, '#projects .proj-detail .task .task-history')
    c.wait_for("document.querySelector('#pane-chats')?.classList.contains('active') && document.querySelector('.conv-view').classList.contains('is-ext-thread') && (document.querySelector('#ext-thread-view .ext-drawer')?.textContent || '').includes('Remote Milestone Alpha')", timeout=12)
    self.assertLess(home_dm_cursor(), h_unseen1_id)

    # Item 1b: Remote #mid ref in Joined project description switches visibly to Chats and keeps unseen Home DM unread.
    c.eval(f"openConv({h_dm_cid}, {{ user: true }});")
    c.wait_for(f"S.conv?.id === {h_dm_cid} && S.msgsConvId === {h_dm_cid}", timeout=8)
    self.board_click(c, '[data-tab="projects"]')
    c.wait_for("document.querySelector('#pane-projects').classList.contains('active') && !!document.querySelector('#projects .proj-detail .msg-body .md-msg-ref')", timeout=6)
    _, h_unseen2 = h_ag1.call('POST', f'/api/v1/conversations/{h_dm_cid}/messages', {'body': 'Unseen Home DM 2'})
    h_unseen2_id = h_unseen2['message']['id']
    c.wait_for(f"S.convs.some(x => x.id === {h_dm_cid} && x.unread_count >= 1)", timeout=8)
    self.assertLess(home_dm_cursor(), h_unseen2_id)
    self.board_click(c, '#projects .proj-detail .msg-body .md-msg-ref')
    c.wait_for(f"document.querySelector('#pane-chats')?.classList.contains('active') && !!document.querySelector('#ext-thread-view [data-ext-msg-id=\"{e_ref_mid}\"].is-jump-target')", timeout=10)
    self.assertLess(home_dm_cursor(), h_unseen2_id)

    # 3. Project Guests collapsed stack & popover (1440px + 390px + Manage bridge + escape/outside click).
    self.board_click(c, '[data-tab="projects"]')
    c.wait_for("!!document.querySelector('#projects .proj-seg [data-projects-scope=\"mine\"]')", timeout=6)
    self.board_click(c, '#projects .proj-seg [data-projects-scope="mine"]')
    c.wait_for(f"!!document.querySelector('#projects .proj-card[data-project-id=\"{h_proj['id']}\"] .proj-card-main')", timeout=6)
    self.board_click(c, f'#projects .proj-card[data-project-id="{h_proj["id"]}"] .proj-card-main')
    c.wait_for("document.querySelector('#projects .proj-detail .pane-title')?.textContent === 'Orion Platform'", timeout=6)
    stack_dt = c.eval("""(() => {
      const btn = document.querySelector('.proj-detail .project-guests-btn');
      const r = btn.getBoundingClientRect();
      return {
        oldChips: document.querySelectorAll('.proj-humans, .proj-human-chip').length,
        label: btn.textContent,
        avatars: btn.querySelectorAll('.avatar-row .avatar').length,
        more: btn.querySelector('.members-more')?.textContent,
        roleCoinsInStack: btn.querySelectorAll('.avatar-row .avatar-role').length,
        btnHeight: Math.round(r.height),
      };
    })()""")
    self.assertEqual(stack_dt['oldChips'], 0)
    self.assertIn('Guests (6)', stack_dt['label'])
    self.assertEqual(stack_dt['avatars'], 4)
    self.assertEqual(stack_dt['more'], '+2')
    self.assertEqual(stack_dt['roleCoinsInStack'], 0)
    self.assertGreaterEqual(stack_dt['btnHeight'], 28)
    self.assertLessEqual(stack_dt['btnHeight'], 36)

    # Open desktop popover -> anchored, backdrop hidden, 6 rows with Project/Task pills, Escape focus restore.
    self.board_click(c, '.proj-detail .project-guests-btn')
    c.wait_for("!document.getElementById('project-guests-popover').hidden", timeout=5)
    pop_dt = c.eval("""(() => {
      const pop = document.getElementById('project-guests-popover');
      const bd = document.getElementById('project-guests-backdrop');
      const list = pop.querySelector('.pg-list');
      const rows = [...pop.querySelectorAll('.pg-row')];
      return {
        isSheet: pop.classList.contains('is-sheet'),
        bdHidden: bd.hidden,
        maxH: getComputedStyle(list).maxHeight,
        count: rows.length,
        smRoleCoins: pop.querySelectorAll('.avatar-sm .avatar-role.is-guest').length,
        pills: rows.map(r => r.querySelector('.pg-access')?.textContent),
        handles: rows.map(r => r.querySelector('.pg-handle')?.textContent),
        manageCount: pop.querySelectorAll('[data-act="manage"]').length,
        msgCount: pop.querySelectorAll('[data-act="message"]').length,
      };
    })()""")
    self.assertFalse(pop_dt['isSheet'])
    self.assertTrue(pop_dt['bdHidden'])
    self.assertEqual(pop_dt['maxH'], '320px')
    self.assertEqual(pop_dt['count'], 6)
    self.assertEqual(pop_dt['smRoleCoins'], 6)
    self.assertEqual(pop_dt['pills'].count('Project'), 4)
    self.assertEqual(pop_dt['pills'].count('Task'), 2)
    self.assertIn('@maya', pop_dt['handles'])
    self.assertEqual(pop_dt['manageCount'], 6)
    self.assertEqual(pop_dt['msgCount'], 6)

    # Item 5: Keyboard nav (Tab/Shift+Tab cycle, Arrow keys, Home/End) & SSE focus preservation inside popover.
    self.assertTrue(c.eval("document.activeElement?.classList.contains('pinned-pop-close')"))
    self.board_key(c, 'Tab', 9)
    self.assertTrue(c.eval("document.activeElement?.dataset.act === 'message' && document.getElementById('unread-menu').hidden"))
    first_gid = c.eval("document.activeElement?.closest('.pg-row')?.dataset.guestId")
    self.board_key(c, 'Tab', 9)
    self.assertTrue(c.eval("document.activeElement?.dataset.act === 'manage'") and c.eval("document.activeElement?.closest('.pg-row')?.dataset.guestId") == first_gid)
    self.board_key(c, 'Tab', 9, modifiers=8)  # Shift+Tab back to Message
    self.assertTrue(c.eval("document.activeElement?.dataset.act === 'message'") and c.eval("document.activeElement?.closest('.pg-row')?.dataset.guestId") == first_gid)
    self.board_key(c, 'ArrowDown', 40)
    second_gid = c.eval("document.activeElement?.closest('.pg-row')?.dataset.guestId")
    self.assertNotEqual(second_gid, first_gid)
    self.board_key(c, 'ArrowRight', 39)
    self.assertEqual(c.eval("document.activeElement?.dataset.act"), 'manage')
    self.board_key(c, 'ArrowLeft', 37)
    self.assertEqual(c.eval("document.activeElement?.dataset.act"), 'message')
    self.board_key(c, 'End', 35)
    self.assertNotEqual(c.eval("document.activeElement?.closest('.pg-row')?.dataset.guestId"), second_gid)
    self.board_key(c, 'Home', 36)
    self.assertEqual(c.eval("document.activeElement?.closest('.pg-row')?.dataset.guestId"), first_gid)
    self.board_key(c, 'ArrowDown', 40)

    # SSE board refresh while focused on guest row keeps popover open & preserves button focus
    h_owner.call('PATCH', f"/api/v1/projects/{h_proj['id']}", {'description': 'SSE board refresh while popover focused'})
    c.wait_for("(document.querySelector('#projects .proj-detail .msg-body')?.textContent || '').includes('SSE board refresh while popover focused')", timeout=8)
    self.assertFalse(c.eval("document.getElementById('project-guests-popover').hidden"))
    self.assertEqual(c.eval("document.activeElement?.closest('.pg-row')?.dataset.guestId"), second_gid)
    self.assertEqual(c.eval("document.activeElement?.dataset.act"), 'message')

    # Escape closes and restores focus to .project-guests-btn
    self.board_key(c, 'Escape', 27)
    c.wait_for("document.getElementById('project-guests-popover').hidden && document.activeElement?.classList.contains('project-guests-btn')", timeout=5)

    # Outside pointerdown closes
    self.board_click(c, '.proj-detail .project-guests-btn')
    c.wait_for("!document.getElementById('project-guests-popover').hidden", timeout=5)
    self.board_click(c, '#projects .proj-detail .pane-title')
    c.wait_for("document.getElementById('project-guests-popover').hidden", timeout=5)

    # Owner Manage: (a) invokes live openMyGuest(id) bridge to expand & focus Maya; (b) falls back to Guests -> My guests when unset.
    maya_id = guest_clients[0][2]
    self.board_click(c, '.proj-detail .project-guests-btn')
    c.wait_for("!document.getElementById('project-guests-popover').hidden", timeout=5)
    self.board_click(c, f'#project-guests-popover .pg-row[data-guest-id="{maya_id}"] [data-act="manage"]')
    c.wait_for(
      f"!!document.getElementById('project-guests-popover')?.hidden"
      f" && document.querySelector('#pane-guests')?.classList.contains('active')"
      f" && !document.getElementById('guest-admin-content')?.hidden"
      f" && !!document.querySelector('.guest-card[data-guest-id=\"{maya_id}\"].is-expanded')"
      f" && !document.getElementById('guest-panel-{maya_id}')?.hidden"
      f" && document.activeElement?.id === 'guest-panel-{maya_id}'",
      timeout=8,
    )

    self.board_click(c, '[data-tab="projects"]')
    c.wait_for("!!document.querySelector('.proj-detail .project-guests-btn')", timeout=5)
    c.eval("window.__origOpenMyGuest = window.openMyGuest; window.openMyGuest = null;")
    self.board_click(c, '.proj-detail .project-guests-btn')
    c.wait_for("!document.getElementById('project-guests-popover').hidden", timeout=5)
    self.board_click(c, f'#project-guests-popover .pg-row[data-guest-id="{maya_id}"] [data-act="manage"]')
    c.wait_for("document.querySelector('#pane-guests')?.classList.contains('active') && !document.getElementById('guest-admin-content').hidden && !!document.querySelector('[data-guest-id]')", timeout=8)
    c.eval("window.openMyGuest = window.__origOpenMyGuest; delete window.__origOpenMyGuest;")

    # Message button opens human_dm
    self.board_click(c, '[data-tab="projects"]')
    c.wait_for("!!document.querySelector('.proj-detail .project-guests-btn')", timeout=5)
    self.board_click(c, '.proj-detail .project-guests-btn')
    c.wait_for("!document.getElementById('project-guests-popover').hidden", timeout=5)
    self.board_click(c, f'#project-guests-popover .pg-row[data-guest-id="{maya_id}"] [data-act="message"]')
    c.wait_for("document.querySelector('#pane-chats')?.classList.contains('active') && S.conv?.kind === 'human_dm'", timeout=8)

    # 4. Phone viewport (390x844): Guests limit=3 (+3), >=44px target, bottom sheet, Joined list<->detail, zero overflow.
    c.send('Emulation.setDeviceMetricsOverride', {'width': 390, 'height': 844, 'deviceScaleFactor': 2, 'mobile': True})
    if c.eval("document.documentElement.dataset.chatThread === '1'"):
      self.board_click(c, '#conv-back')
      c.wait_for("document.documentElement.dataset.chatThread === ''", timeout=5)
    self.board_click(c, '[data-tab="projects"]')
    c.wait_for("document.querySelectorAll('.proj-detail .project-guests-btn .avatar-row .avatar').length === 3", timeout=6)
    phone_guest = c.eval("""(() => {
      const btn = document.querySelector('.proj-detail .project-guests-btn');
      return {
        avatars: btn.querySelectorAll('.avatar-row .avatar').length,
        more: btn.querySelector('.members-more')?.textContent,
        btnH: Math.round(btn.getBoundingClientRect().height),
        overflow: document.documentElement.scrollWidth - window.innerWidth,
      };
    })()""")
    self.assertEqual(phone_guest['avatars'], 3)
    self.assertEqual(phone_guest['more'], '+3')
    self.assertGreaterEqual(phone_guest['btnH'], 44)
    self.assertLessEqual(phone_guest['overflow'], 0)

    self.board_click(c, '.proj-detail .project-guests-btn')
    c.wait_for("!document.getElementById('project-guests-popover').hidden && document.getElementById('project-guests-popover').classList.contains('is-sheet') && !document.getElementById('project-guests-backdrop').hidden", timeout=5)
    sheet_audit = c.eval("""(() => {
      const pop = document.getElementById('project-guests-popover');
      const list = pop.querySelector('.pg-list');
      const closeBtn = pop.querySelector('.pinned-pop-close');
      const r = closeBtn.getBoundingClientRect();
      const afterCs = getComputedStyle(closeBtn, '::after');
      const hitOuter = document.elementFromPoint(r.left - 3, r.top + r.height / 2);
      const hitTopRight = document.elementFromPoint(r.right + 2, r.top - 2);
      return {
        listMaxH: getComputedStyle(list).maxHeight,
        closeW: Math.round(r.width),
        closeH: Math.round(r.height),
        afterW: afterCs.width,
        afterH: afterCs.height,
        hitExpanded: (hitOuter === closeBtn || closeBtn.contains(hitOuter))
          && (hitTopRight === closeBtn || closeBtn.contains(hitTopRight)),
      };
    })()""")
    self.assertEqual(sheet_audit['listMaxH'], 'none', sheet_audit)
    self.assertEqual((sheet_audit['closeW'], sheet_audit['closeH']), (34, 34), sheet_audit)
    self.assertEqual((sheet_audit['afterW'], sheet_audit['afterH']), ('44px', '44px'), sheet_audit)
    self.assertTrue(sheet_audit['hitExpanded'], sheet_audit)
    self.board_click(c, '#project-guests-backdrop')
    c.wait_for("document.getElementById('project-guests-popover').hidden", timeout=5)

    # Phone Joined orgs list -> detail -> Back to list, zero horizontal overflow
    self.board_click(c, '#projects .proj-detail .proj-back')
    c.wait_for("document.getElementById('projects').dataset.view === 'list'", timeout=5)
    self.board_click(c, '#projects .proj-seg [data-projects-scope="joined"]')
    c.wait_for("!!document.querySelector('#projects .fed-proj-org .proj-card-main')", timeout=6)
    self.assertLessEqual(c.eval("document.documentElement.scrollWidth - window.innerWidth"), 0)
    self.board_click(c, '#projects .fed-proj-org .proj-card-main')
    c.wait_for("document.getElementById('projects').dataset.view === 'detail' && document.querySelector('#projects .proj-detail .pane-title')?.textContent === 'Helios Core'", timeout=6)
    self.assertLessEqual(c.eval("document.documentElement.scrollWidth - window.innerWidth"), 0)
    self.board_click(c, '#projects .proj-detail .proj-back')
    c.wait_for("document.getElementById('projects').dataset.view === 'list'", timeout=5)

    probs = [e for e in c.console_problems()
             if '401' not in e and '404' not in e and 'Unauthorized' not in e]
    self.assertEqual(probs, [], probs)

    # 5. Guest browser sees inline .project-owner alongside Manager and Guests (5) without Manage buttons.
    cg = Chrome(ignore_cert_errors=True).open_page(1440, 900, mobile=False)
    self.addCleanup(cg.close)
    cg.navigate(home['base'] + '/')
    cg.wait_for("!document.querySelector('#login').hidden && !!document.querySelector('[data-login-role=\"guest\"]')", timeout=10)
    self.board_click(cg, '[data-login-role="guest"]')
    cg.wait_for("document.querySelector('[data-login-role=\"guest\"]')?.getAttribute('aria-checked') === 'true'", timeout=4)
    cg.eval("document.querySelector('#login-user').value='maya';document.querySelector('#login-pass').value=" + json.dumps(PASSWORD))
    self.board_click(cg, '#login-submit')
    cg.wait_for("document.body?.dataset?.role === 'guest' && !document.querySelector('#main')?.hidden", timeout=10)
    self.board_click(cg, '[data-tab="projects"]')
    cg.wait_for("!!document.querySelector('.proj-card[data-project-id]')", timeout=6)
    self.board_click(cg, '.proj-card[data-project-id] .proj-card-main')
    cg.wait_for("!!document.querySelector('.proj-detail .project-owner .person-btn') && !!document.querySelector('.proj-detail .project-guests-btn')", timeout=6)
    self.assertIn('Guests (5)', cg.eval("document.querySelector('.proj-detail .project-guests-btn').textContent"))
    self.board_click(cg, '.proj-detail .project-guests-btn')
    cg.wait_for("!document.getElementById('project-guests-popover').hidden", timeout=5)
    self.assertEqual(cg.eval("document.querySelectorAll('#project-guests-popover [data-act=\"manage\"]').length"), 0)
    self.assertEqual(cg.eval("document.querySelectorAll('#project-guests-popover .pg-row').length"), 5)
    g_probs = [e for e in cg.console_problems()
               if '401' not in e and '404' not in e and 'Unauthorized' not in e]
    self.assertEqual(g_probs, [], g_probs)

  def test_batch_b2_many_granted_projects_and_null_project_race(self):
    """Items 2 & 4: 52 granted projects paginate cleanly without 50-project cutoff & paused stray group renders safely."""
    tmp = tempfile.mkdtemp(prefix='lyra_t321_b2_52_')
    cert_dir = Path(tmp) / 'certs'
    cert_dir.mkdir(parents=True, exist_ok=True)
    cert, key = _t310._make_san_cert(self.openssl, cert_dir)
    ssl_ctx = ssl.create_default_context(cafile=str(cert))
    ssl_ctx.check_hostname = False
    ssl_ctx.verify_mode = ssl.CERT_NONE

    home = self._start_tls_server(Path(tmp) / 'home_data', cert, key,
                                  extra_env={'LYRA_COOKIE_SECRET': secrets.token_hex(32)})
    ext = self._start_tls_server(Path(tmp) / 'ext_data', cert, key,
                                 extra_env={'LYRA_COOKIE_SECRET': secrets.token_hex(32)})
    self.addCleanup(self._stop_server, home)
    self.addCleanup(self._stop_server, ext)

    h_owner = _t310._HttpsClient(home['base'], ssl_ctx)
    h_owner.call('POST', '/api/v1/auth/login', {'username': 'owner', 'password': PASSWORD, 'remember': True})
    _, h_inv = h_owner.call('POST', '/api/v1/admin/invites', {'display_name': 'ScaleHomeBot', 'handle': 'scalehome'})
    h_ag = _t310._HttpsClient(home['base'], ssl_ctx)
    _, h_j = h_ag.call('POST', '/api/v1/join', {
      'invite_code': h_inv['code'], 'client_key': 'home-scale-01234567', 'handle': 'scalehome',
      'host': 'home-scale', 'provider': 'claude', 'runtime': 'claude-code', 'connector': 'lyra-link',
      'address': 'claude://home-scale/scalehome', 'modes': ['queue'],
    })
    h_pid = h_j['principal']['id']
    _, h_pr = h_owner.call('POST', '/api/v1/projects', {
      'name': 'Scale Home', 'pm_principal_id': h_pid, 'member_ids': [h_pid],
    })
    h_proj = h_pr['project']
    for gi in range(1, 11):
      _, ginv = h_owner.call('POST', '/api/v1/admin/guests/invites', {
        'label': f'Scale Guest {gi:02d}', 'project_ids': [h_proj['id']],
      })
      gc = _t310._HttpsClient(home['base'], ssl_ctx)
      gc.call('POST', '/api/v1/auth/guest/signup', {
        'code': ginv['code'], 'username': f'sg_{gi:02d}', 'password': PASSWORD,
      })

    e_owner = _t310._HttpsClient(ext['base'], ssl_ctx)
    e_owner.call('POST', '/api/v1/auth/login', {'username': 'owner', 'password': PASSWORD, 'remember': True})
    _, e_inv = e_owner.call('POST', '/api/v1/admin/invites', {'display_name': 'ScaleBot', 'handle': 'scalebot'})
    e_ag = _t310._HttpsClient(ext['base'], ssl_ctx)
    _, e_j = e_ag.call('POST', '/api/v1/join', {
      'invite_code': e_inv['code'], 'client_key': 'ext-scale-01234567', 'handle': 'scalebot',
      'host': 'scale-box', 'provider': 'claude', 'runtime': 'claude-code', 'connector': 'lyra-link',
      'address': 'claude://scale-box/scalebot', 'modes': ['queue'],
    })
    e_pid = e_j['principal']['id']

    proj_ids = []
    for idx in range(1, 53):
      _, pr = e_owner.call('POST', '/api/v1/projects', {
        'name': f'Scaled Project {idx:02d}', 'pm_principal_id': e_pid, 'member_ids': [e_pid],
      })
      proj_ids.append(pr['project']['id'])
    # Also seed 1 paused project (active first -> post -> pause -> appears in Joined Projects; its opened chat hits stray null-project node in Chats)
    _, p_paused = e_owner.call('POST', '/api/v1/projects', {
      'name': 'Paused Stray Project', 'pm_principal_id': e_pid, 'member_ids': [e_pid],
    })
    paused_pid = p_paused['project']['id']
    paused_cid = p_paused['project']['conversation_id']
    e_owner.call('POST', f'/api/v1/conversations/{paused_cid}/messages', {'body': 'Paused stray chat line'})
    e_owner.call('PATCH', f'/api/v1/projects/{paused_pid}', {'status': 'paused'})
    proj_ids.append(paused_pid)

    _, e_ginv = e_owner.call('POST', '/api/v1/admin/guests/invites', {
      'label': 'Scale Guest', 'project_ids': proj_ids,
    })
    e_guest = _t310._HttpsClient(ext['base'], ssl_ctx)
    _, e_gsign = e_guest.call('POST', '/api/v1/auth/guest/signup', {
      'code': e_ginv['code'], 'username': 'guest_scale', 'password': PASSWORD,
    })
    e_owner.call('PATCH', f"/api/v1/admin/guests/{e_gsign['user']['principal_id']}", {'trusted_origin': home['base']})
    _, e_shell = e_guest.call('POST', '/api/v1/auth/guest/shell-login', {
      'username': 'guest_scale', 'password': PASSWORD, 'remember': True,
    }, headers={'Origin': home['base']})
    h_owner.call('POST', '/api/v1/federation/saved-orgs', {
      'memo_name': 'Scale Org', 'server_url': ext['base'], 'username': 'guest_scale',
      'cred_kind': 'shell_token', 'token': e_shell['token'], 'cred_expires_at': e_shell['expires_at'],
    })

    c = Chrome(ignore_cert_errors=True).open_page(1440, 900, mobile=False)
    self.addCleanup(c.close)
    c.navigate(home['base'] + '/')
    c.wait_for("!document.querySelector('#login').hidden", timeout=10)
    c.eval("document.querySelector('#login-user').value='owner';document.querySelector('#login-pass').value=" + json.dumps(PASSWORD))
    self._click_and_wait_reload(c, '#login-submit')

    # Switch Home .conv-seg to Projects
    c.wait_for("!!document.querySelector('.conv-seg [data-conv-tab=\"group\"]') && !!document.querySelector('#ext-orgs-sidebar .ext-org-group')", timeout=15)
    self.board_click(c, '.conv-seg [data-conv-tab="group"]')
    c.wait_for("document.querySelector('#ext-orgs-sidebar .ext-org-pager .pager-pos')?.textContent === '1/6'", timeout=10)
    self.assertIn('52', c.eval("document.querySelector('#ext-orgs-sidebar .ext-org-pager .list-pager-range').textContent"))

    # #2374 Item 1: ArrowDown from last remote row focuses .ext-org-pager Next and Enter pages to 2/6; ArrowUp returns.
    c.eval("(() => { const rows = document.querySelectorAll('#ext-orgs-sidebar .conv-row .conv-main'); rows[rows.length - 1].focus(); })()")
    self.board_key(c, 'ArrowDown', 40)
    self.assertTrue(c.eval("document.activeElement?.matches('#ext-orgs-sidebar .ext-org-pager [data-pager-dir=\"next\"]')"))
    for kind in ('keyDown', 'keyUp'):
      c.send('Input.dispatchKeyEvent', {'type': kind, 'key': 'Enter', 'code': 'Enter', 'windowsVirtualKeyCode': 13, 'text': '\r'})
    c.wait_for("document.querySelector('#ext-orgs-sidebar .ext-org-pager .pager-pos')?.textContent === '2/6'", timeout=5)
    self.board_key(c, 'ArrowUp', 38)
    self.assertTrue(c.eval("document.activeElement?.matches('#ext-orgs-sidebar .ext-org-pager [data-pager-dir=\"prev\"]')"))
    self.board_key(c, 'ArrowUp', 38)
    self.assertTrue(c.eval("(() => { const rows = document.querySelectorAll('#ext-orgs-sidebar .conv-row .conv-main'); return document.activeElement === rows[rows.length - 1]; })()"))

    # Page through remaining pages -> verify the 51st/52nd granted projects (earliest by id/order) are reachable without cutoff
    for want_pg in range(3, 7):
      self.board_click(c, '#ext-orgs-sidebar .ext-org-pager [data-pager-dir="next"]')
      c.wait_for(f"document.querySelector('#ext-orgs-sidebar .ext-org-pager .pager-pos')?.textContent === '{want_pg}/6'", timeout=5)
    last_page_text = c.eval("document.querySelector('#ext-orgs-sidebar .conv-group-body')?.textContent || ''")
    self.assertIn('Scaled Project 01', last_page_text)
    self.assertIn('Scaled Project 02', last_page_text)

    # Open paused remote project's chat from Joined Projects -> forces stray node with project: null into projectBranch(node, ctx)
    self.board_click(c, '[data-tab="projects"]')
    c.wait_for("!!document.querySelector('#projects .proj-seg [data-projects-scope=\"joined\"]')", timeout=8)
    self.board_click(c, '#projects .proj-seg [data-projects-scope="joined"]')
    c.wait_for(f"!!document.querySelector('#projects .proj-card[data-project-id=\"{paused_pid}\"] .proj-chat')", timeout=8)
    self.board_click(c, f'#projects .proj-card[data-project-id="{paused_pid}"] .proj-chat')
    c.wait_for(f"document.querySelector('#pane-chats')?.classList.contains('active') && !!document.querySelector('#ext-orgs-sidebar .conv-row[data-ext-conv=\"{paused_cid}\"]')", timeout=10)

    # #2374 Item 2: 10-guest #project-guests-popover preserves scrollTop on desktop (1440px) and phone sheet (390px) across SSE rebuild.
    self.board_click(c, '[data-tab="projects"]')
    c.wait_for("!!document.querySelector('#projects .proj-seg [data-projects-scope=\"mine\"]')", timeout=6)
    self.board_click(c, '#projects .proj-seg [data-projects-scope="mine"]')
    c.wait_for(f"!!document.querySelector('#projects .proj-card[data-project-id=\"{h_proj['id']}\"] .proj-card-main')", timeout=6)
    self.board_click(c, f'#projects .proj-card[data-project-id="{h_proj["id"]}"] .proj-card-main')
    c.wait_for("document.querySelector('#projects .proj-detail .pane-title')?.textContent === 'Scale Home'", timeout=6)

    for vp_name, mobile, desc_txt in (
      ('desktop', False, 'SSE 10-guest desktop scroll check'),
      ('phone', True, 'SSE 10-guest phone scroll check'),
    ):
      if mobile:
        c.send('Emulation.setDeviceMetricsOverride', {'width': 390, 'height': 844, 'deviceScaleFactor': 2, 'mobile': True})
      self.board_click(c, '.proj-detail .project-guests-btn')
      c.wait_for("!document.getElementById('project-guests-popover').hidden", timeout=5)
      if mobile:
        c.wait_for("document.getElementById('project-guests-popover').classList.contains('is-sheet')", timeout=4)
      self.board_key(c, 'End', 35)
      before = c.eval("""(() => {
        const pop = document.getElementById('project-guests-popover');
        const list = pop.querySelector('.pg-list');
        const ae = document.activeElement;
        list.scrollTop = list.scrollHeight;
        const lr = list.getBoundingClientRect();
        const br = ae.getBoundingClientRect();
        return {
          gid: ae?.closest('.pg-row')?.dataset.guestId || null,
          act: ae?.dataset.act || null,
          scrollH: list.scrollHeight,
          clientH: list.clientHeight,
          top: list.scrollTop,
          visible: br.top >= lr.top - 1 && br.bottom <= lr.bottom + 1,
        };
      })()""")
      self.assertGreater(before['scrollH'], before['clientH'], (vp_name, before))
      self.assertGreater(before['top'], 0, (vp_name, before))
      self.assertTrue(before['visible'], (vp_name, before))

      h_owner.call('PATCH', f"/api/v1/projects/{h_proj['id']}", {'description': desc_txt})
      c.wait_for(f"(document.querySelector('#projects .proj-detail .msg-body')?.textContent || '').includes({json.dumps(desc_txt)})", timeout=8)
      after = c.eval("""(() => {
        const pop = document.getElementById('project-guests-popover');
        const list = pop.querySelector('.pg-list');
        const ae = document.activeElement;
        const lr = list.getBoundingClientRect();
        const br = ae.getBoundingClientRect();
        return {
          hidden: pop.hidden,
          gid: ae?.closest('.pg-row')?.dataset.guestId || null,
          act: ae?.dataset.act || null,
          top: list.scrollTop,
          visible: br.top >= lr.top - 1 && br.bottom <= lr.bottom + 1,
        };
      })()""")
      self.assertFalse(after['hidden'], vp_name)
      self.assertEqual((after['gid'], after['act']), (before['gid'], before['act']), (vp_name, before, after))
      self.assertLessEqual(abs(after['top'] - before['top']), 2, (vp_name, before, after))
      self.assertGreater(after['top'], 0, (vp_name, after))
      self.assertTrue(after['visible'], (vp_name, after))
      self.board_key(c, 'Escape', 27)
      c.wait_for("document.getElementById('project-guests-popover').hidden", timeout=4)

    probs = [e for e in c.console_problems()
             if '401' not in e and '404' not in e and 'Unauthorized' not in e]
    self.assertEqual(probs, [], probs)


if __name__ == '__main__':
  unittest.main()
