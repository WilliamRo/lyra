"""Exercise the on-demand board panels through Chrome and the real lazy loader."""

import json
import os
from pathlib import Path
import sys
import unittest

TESTS = Path(__file__).resolve().parent
for path in (TESTS.parent, TESTS, TESTS / 'js'):
  if str(path) not in sys.path:
    sys.path.insert(0, str(path))

import test_board_e2e as board
import test_task310_b2_e2e as tls
import test_task335_e2e as federation
from cdp import Chrome

PANELS = ('projects-ui', 'avatar-editor', 'signin-prompt')


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task337E2E(unittest.TestCase):
  click = board.WiredBoardTests.board_click
  key = staticmethod(board.WiredBoardTests.board_key)

  def start(self, signed_in=True, *, save_data=False, skew=False):
    self.board = board.SeededBoard()
    self.addCleanup(self.board.close)
    self.board.seed()
    self.proxy = board.QAProxy(self.board, browser_auth=not signed_in)
    self.addCleanup(self.proxy.close)
    c = Chrome().open_page(1440, 900)
    self.addCleanup(c.close)
    if save_data:
      self.disable_prefetch(c)
    if skew:
      # Hold the first 401 so both panes are still hidden when the loader detects the skew.
      resume = self.proxy.qa.hold_next('/api/v1/bootstrap', method='GET')
      self.addCleanup(resume.set)
    if signed_in:
      board.qa_shots._start(c, self.proxy.base)
      c.wait_for("currentTab() === 'chats' && $('live').classList.contains('on')", timeout=10)
    else:
      c.navigate(self.proxy.base + '/')
      if skew:
        c.wait_for("typeof window.LyraLazy !== 'undefined' && !!LyraLazy.getBuild().bootBuild", timeout=8)
        c.eval("LyraLazy.observeBuild('new-build')")
        resume.set()
    return c

  @staticmethod
  def disable_prefetch(c):
    c.send('Page.addScriptToEvaluateOnNewDocument', {
      'source': "Object.defineProperty(navigator, 'connection', { value: { saveData: true }, configurable: true });",
    })

  def loads(self):
    # Count the proxy's requests, including any still in flight or served as errors.
    names = {f'/static/{name}.js': name for name in PANELS}
    with self.proxy.qa.lock:
      return [names[r['path']] for r in self.proxy.qa.log if r['path'] in names]

  def test_cold_chats_and_strip_timeline(self):
    c = self.start()
    c.eval('renderProjects(true)')
    c.eval(f'openConv({self.board.task_conv}, {{user:true}})')
    c.wait_for("$('task-strip').dataset.taskId && !$('task-strip').hidden", timeout=10)
    self.assertFalse(c.eval("!!document.querySelector('#projects .proj-card')"))
    self.assertFalse(c.eval(f"{list(PANELS)}.some(n => LyraLazy.IDLE_PREFETCH.includes(n) || LyraLazy.isLoaded(n))"))
    self.assertEqual(self.loads(), [])
    self.click(c, '#task-strip')
    c.wait_for("$('task-history-dialog').open && TH.timeline && !TH.loading", timeout=10)
    self.assertTrue(c.eval("TH.fromChat && LyraLazy.isLoaded('task-timeline')"))
    c.eval('renderProjects(true)')
    self.assertTrue(c.eval("currentTab() === 'chats' && !$('projects').firstElementChild"))
    with self.proxy.qa.lock:
      self.assertNotIn('/static/memory-notebook.js', [r['path'] for r in self.proxy.qa.log])
    self.assertEqual(self.loads(), ['projects-ui'])
    self.assertEqual(c.console_problems(), [])

  def test_projects_editors_and_timeline(self):
    c = self.start()
    self.click(c, '.tab[data-tab="projects"]')
    pid = self.board.project_id
    c.wait_for(f"!!document.querySelector('.proj-card[data-project-id=\"{pid}\"]')")
    self.click(c, f'.proj-card[data-project-id="{pid}"] .proj-card-main')
    c.wait_for("!!document.querySelector('#projects .proj-detail .task')", timeout=10)
    self.assertEqual(self.loads(), ['projects-ui'])
    for selector, kind, title in (
        ('[aria-label="New project"]', 'project', 'New project'),
        (f'[data-focus="edit-project-{pid}"]', 'project', 'Edit project'),
        ('[aria-label="New task"]', 'task', 'New task'),
        ('[data-focus^="edit-task-"]', 'task', 'Edit task')):
      with self.subTest(title=title):
        self.click(c, '#projects ' + selector)
        c.wait_for(f"$('{kind}-dialog').open && $('{kind}-dialog-title').textContent === '{title}'",
                   diagnose=f"$('{kind}-dialog-title')?.textContent")
        if title == 'Edit project':
          c.wait_dialog_ready('#project-dialog', '#pf-avatar')
          self.click(c, '#pf-avatar')
          c.wait_for("$('avatar-dialog').open && AV.kind === 'project'", timeout=10)
          self.click(c, '#avatar-form [data-close]')
          c.wait_for("!$('avatar-dialog').open && $('project-dialog').open", timeout=10)
        c.eval(f"$('{kind}-dialog').close()")
    self.click(c, '.proj-detail .task .task-history')
    c.wait_for("$('task-history-dialog').open && TH.timeline && !TH.loading", timeout=10)
    self.assertEqual(self.loads(), ['projects-ui', 'avatar-editor'])
    self.assertEqual(c.console_problems(), [])

  def joined_board(self, *, scroll=False):
    fixture = federation.Task335E2E()
    self.addCleanup(fixture.doCleanups)
    fixture.openssl = tls._find_openssl()
    if not fixture.openssl:
      self.skipTest('openssl required for the two test orgs')
    orgs = fixture.orgs('lazy')
    owner = orgs['h_owner']
    _, invite = owner.call('POST', '/api/v1/admin/invites', {'display_name': 'Atlas', 'handle': 'atlas'})
    _, agent = owner.call('POST', '/api/v1/join', {
      'invite_code': invite['code'], 'client_key': 'home-atlas-01234567', 'handle': 'atlas',
      'host': 'home-box', 'provider': 'codex', 'runtime': 'codex', 'connector': 'lyra-link',
      'address': 'codex://home-box/atlas', 'modes': ['queue'],
    })
    pid = agent['principal']['id']
    if scroll:
      self.seed_home_pages(lambda path, body: owner.call('POST', path, body)[1], pid)
    else:
      owner.call('POST', '/api/v1/projects', {'name': 'Local project', 'pm_principal_id': pid, 'member_ids': [pid]})
    c = Chrome(ignore_cert_errors=True).open_page(1440, 900)
    self.addCleanup(c.close)
    self.disable_prefetch(c)
    fixture._login_chrome_owner(c, orgs['home']['base'])
    self.assertFalse(c.eval("LyraLazy.isLoaded('projects-ui')"))
    return c, orgs

  def test_joined_projects_use_shared_cards(self):
    c, _ = self.joined_board()
    self.click(c, '.tab[data-tab="projects"]')
    c.wait_for("!!document.querySelector('#projects [data-projects-scope=joined]')", timeout=10)
    self.click(c, '#projects [data-projects-scope=joined]')
    c.wait_for("document.querySelector('#projects .fed-proj-org-body .proj-card') && "
               "document.querySelector('.proj-detail .task')?.textContent.includes('Cross-Org Renderer Task')", timeout=10)
    self.assertIn('Federation Suite', c.eval("document.querySelector('.proj-detail').textContent"))
    self.assertFalse(c.eval("!!document.querySelector('.proj-detail [data-focus^=edit-project-]')"))
    self.click(c, '#projects [data-projects-scope=mine]')
    c.wait_for("""!!document.querySelector('#projects [aria-label="New project"]') &&
                  !document.querySelector('#projects .fed-proj-org')""", timeout=10)

  def check_remote_cleanup(self, revoke):
    c, orgs = self.joined_board()
    self.click(c, '.tab[data-tab=projects]')
    c.wait_for("!!document.querySelector('#projects .proj-seg [data-projects-scope=joined]')", timeout=10)
    self.click(c, '#projects [data-projects-scope=joined]')
    c.wait_for("""$('projects').textContent.includes('Federation Suite') &&
                  $('projects').textContent.includes('Cross-Org Renderer Task') &&
                  !!document.querySelector('#projects img[src^="blob:"]')""", timeout=10)
    self.click(c, '.tab[data-tab=guests]')
    c.wait_for("""LyraLazy.isLoaded('guest-admin') &&
                  document.querySelector('.fed-org-card .fed-org-status')?.textContent === 'Connected'""", timeout=10)
    scripts = """Array.from(document.scripts, s => s.src).filter(src => src.includes('/static/'))"""
    before = c.eval(scripts)
    if revoke:
      partner = orgs['partner']
      partner['e_owner'].call('DELETE', f"/api/v1/admin/guests/{partner['guest_pid']}")
      status = 'Access revoked'
    else:
      self.click(c, '.fed-org-card .fed-signout-org-btn')
      status = 'Signed out'
    c.wait_for(f"document.querySelector('.fed-org-card .fed-org-status')?.textContent === '{status}'", timeout=10)
    self.assertTrue(c.eval("""currentTab() === 'guests' && !$('projects').firstElementChild &&
        !paneRenderKeys.has($('projects')) && !document.querySelector('#projects .proj-seg, #projects img[src^="blob:"]') &&
        !$('projects').textContent.includes('Federation Suite') && !$('projects').textContent.includes('Cross-Org Renderer Task')"""))
    self.assertEqual(c.eval(scripts), before)
    self.click(c, '.tab[data-tab=projects]')
    c.wait_for("document.querySelector('#projects .proj-card')?.textContent.includes('Local project')", timeout=8)
    self.assertFalse(c.eval("!!document.querySelector('#projects .proj-seg, #projects .fed-proj-org')"))

  def test_off_tab_remote_signout_discards_joined_projects(self):
    self.check_remote_cleanup(revoke=False)

  def test_off_tab_remote_revocation_discards_joined_projects(self):
    self.check_remote_cleanup(revoke=True)

  @staticmethod
  def seed_home_pages(post, member):
    # Fill both panes with real cards and tasks so the browser can scroll them independently.
    local = post('/api/v1/projects', {'name': 'Local project', 'pm_principal_id': member, 'member_ids': [member]})
    for index in range(9):
      post('/api/v1/projects', {'name': f'Other project {index}', 'member_ids': [member]})
    for index in range(10):
      post(f"/api/v1/projects/{local['project']['id']}/tasks",
           {'title': f'Local task {index}', 'assignee_ids': [member]})

  def scroll_home(self, c, *, mobile=False):
    self.click(c, '.tab[data-tab=projects]')
    pid = c.wait_for("S.board.projects.find(p => p.name === 'Local project')?.id")
    self.click(c, f'#projects .proj-card[data-project-id="{pid}"] .proj-card-main')
    c.wait_for("document.querySelectorAll('#projects .proj-detail .tasks > .task').length === 10")
    offsets = c.eval("""(async () => {
      const list = document.querySelector('#projects .proj-list[data-scope=mine]');
      const detail = document.querySelector('#projects .proj-detail');
      if (list.clientHeight) list.scrollTop = 250;
      detail.scrollTop = 400;
      await new Promise(requestAnimationFrame);
      return [list.scrollTop, detail.scrollTop];
    })()""")
    if not mobile:
      self.assertGreater(offsets[0], 0)
    self.assertGreater(offsets[1], 0)
    return offsets

  def assert_home_scroll(self, c, before):
    self.click(c, '.tab[data-tab=projects]')
    c.wait_for("currentTab() === 'projects' && !!document.querySelector('#projects .proj-detail .task')")
    self.assertEqual(c.eval("""[document.querySelector('#projects .proj-list[data-scope=mine]').scrollTop,
                               document.querySelector('#projects .proj-detail').scrollTop]"""), before)

  def test_home_scroll_survives_off_tab_project_sse(self):
    home = board.SeededBoard()
    self.addCleanup(home.close)
    home.seed()
    self.seed_home_pages(lambda path, body: home.owner.call('POST', path, body), home.ids['gem'])
    proxy = board.QAProxy(home)
    self.addCleanup(proxy.close)
    for width, height in ((1440, 900), (390, 844)):
      with self.subTest(width=width):
        mobile = width == 390
        c = Chrome().open_page(width, height, mobile=mobile)
        try:
          board.qa_shots._start(c, proxy.base)
          c.wait_for("$('live').classList.contains('on')")
          before = self.scroll_home(c, mobile=mobile)
          other = c.eval("S.board.projects.find(p => p.name.startsWith('Other project')).id")
          self.click(c, '.tab[data-tab=chats]')
          name = f'Updated while in Chats {width}'
          home.owner.call('PATCH', f'/api/v1/projects/{other}', {'name': name})
          c.wait_for(f"currentTab() === 'chats' && S.board.projects.some(p => p.name === {json.dumps(name)})")
          self.assert_home_scroll(c, before)
          self.assertIn(name, c.eval("document.querySelector('#projects .proj-list').textContent"))
        finally:
          c.close()

  def test_home_scroll_survives_off_tab_remote_signout(self):
    c, _ = self.joined_board(scroll=True)
    before = self.scroll_home(c)
    c.wait_for("!!document.querySelector('#projects .proj-seg')")
    self.click(c, '.tab[data-tab=guests]')
    self.click(c, '.fed-org-card .fed-signout-org-btn')
    c.wait_for("document.querySelector('.fed-org-card .fed-org-status')?.textContent === 'Signed out'", timeout=10)
    self.assertTrue(c.eval("""currentTab() === 'guests' && !document.querySelector('#projects .proj-seg') &&
                              !paneRenderKeys.has($('projects'))"""))
    self.assert_home_scroll(c, before)
    self.assertFalse(c.eval("!!document.querySelector('#projects .proj-seg')"))

  def delay_dialog(self, c, kind):
    # Save-Data keeps members and timeline cold. Gate the actual dependency until after navigation,
    # then await the original opener, so a stale modal cannot pass by opening just after the assertion.
    self.assertTrue(c.eval("""(() => {
      const kind = %s, p = activeProject();
      const name = kind === 'history' ? 'ensureTaskTimeline' : 'ensureMembers';
      const load = window[name];
      window[name] = () => new Promise(resolve => {
        window.releasePanel = () => resolve(load());
      });
      try {
        window.pendingPanel = kind === 'history' ? openTaskHistory(p, p.tasks[0])
          : kind === 'task' ? openTaskDialog(p, null) : openProjectDialog(p);
      } finally {
        window[name] = load;
      }
      return typeof window.releasePanel === 'function' && (kind === 'history' ||
        ($(kind + '-dialog').open && $(kind === 'task' ? 'tf-submit' : 'pf-submit').disabled));
    })()""" % json.dumps(kind)))

  def assert_cancelled(self, c):
    c.eval("window.releasePanel(); window.pendingPanel")
    self.assertFalse(c.eval("$('project-dialog').open || $('task-dialog').open || $('task-history-dialog').open"))

  def test_round_trip_cancels_delayed_project_task_and_history(self):
    c = self.start(save_data=True)
    pid = self.board.project_id
    card = f'.proj-card[data-project-id="{pid}"] .proj-card-main'
    for kind in ('project', 'task', 'history'):
      for via in ('other project', 'list'):
        with self.subTest(kind=kind, via=via):
          c.navigate(self.proxy.base + '/')
          c.wait_for("!!S.board && !!document.querySelector('.conv-row')", timeout=8)
          self.click(c, '.tab[data-tab=projects]')
          self.click(c, card)
          c.wait_for("!!document.querySelector('.proj-detail .task')", timeout=8)
          original = c.eval('panelOrigin()')
          self.delay_dialog(c, kind)
          if via == 'other project':
            # The open editor makes the background inert. Simulate navigation while its picker loads.
            c.eval(f"document.querySelector('.proj-card:not([data-project-id=\"{pid}\"]) .proj-card-main').click()")
          else:
            c.eval("document.querySelector('.proj-back').click()")
          self.assertNotEqual(c.eval('panelOrigin()'), original)
          self.click(c, card)
          self.assertEqual(c.eval('panelOrigin()'), original)
          self.assert_cancelled(c)
    self.assertEqual(c.console_problems(), [])

  def test_joined_scope_cancels_delayed_local_editors(self):
    c, orgs = self.joined_board()
    for kind in ('project', 'task'):
      for return_home in (False, True):
        with self.subTest(kind=kind, return_home=return_home):
          c.navigate(orgs['home']['base'] + '/')
          c.wait_for("!!S.board && $('live').classList.contains('on')", timeout=10)
          self.click(c, '.tab[data-tab=projects]')
          c.wait_for("!!document.querySelector('#projects [data-projects-scope=joined]')", timeout=10)
          self.click(c, '#projects [data-projects-scope=mine]')
          self.click(c, '#projects .proj-card-main')
          self.delay_dialog(c, kind)
          c.eval("document.querySelector('#projects [data-projects-scope=joined]').click()")
          c.wait_for("!!document.querySelector('#projects .fed-proj-org')", timeout=8)
          if return_home:
            self.click(c, '#projects [data-projects-scope=mine]')
          self.assert_cancelled(c)
          self.assertEqual(c.eval('fedProjectsState().scope'), 'mine' if return_home else 'joined')

  def test_host_menu_then_agent_and_account(self):
    c = self.start()
    self.click(c, '.seg-btn[data-group="machine"]')
    c.wait_for("!!document.querySelector('.rail-card[data-host=build-box]')", timeout=10)
    self.assertEqual(self.loads(), [])
    c.eval("document.querySelector('.rail-card[data-host=build-box]').focus()")
    self.key(c, 'F10', 121, modifiers=8)
    c.wait_for("!$('host-menu').hidden", timeout=10)
    self.click(c, '#host-menu [data-act=rename]')
    c.wait_for("$('host-dialog').open", timeout=10)
    c.eval("$('host-alias').value = 'Test workstation'; $('host-form').requestSubmit()")
    c.wait_for("!$('host-dialog').open && [...document.querySelectorAll('.rail-name')].some(n => n.textContent === 'Test workstation')", timeout=10)
    c.eval(f"openAvatarDialog(agentById({self.board.ids['gem']}))")
    c.wait_for("$('avatar-dialog').open && AV.kind === 'agent'", timeout=10)
    self.click(c, '#avatar-form [data-close]')
    self.click(c, '#guest-identity')
    c.wait_for("$('avatar-dialog').open && AV.kind === 'self'", timeout=10)
    self.click(c, '#av-profile')
    c.eval("$('av-name').value = 'Test owner'; $('av-name').dispatchEvent(new Event('input', {bubbles:true}))")
    self.click(c, '#av-save')
    c.wait_for("$('guest-identity').textContent.includes('Test owner')", timeout=10)
    self.click(c, '#av-account-close')
    self.assertEqual(self.loads(), ['avatar-editor'])
    self.assertEqual(c.console_problems(), [])

  def test_ctrl_k_opens_agent(self):
    c = self.start()
    self.key(c, 'k', 75, modifiers=2)
    c.wait_for("$('qs-dialog').open && document.activeElement === $('qs-input')", timeout=10)
    c.send('Input.insertText', {'text': 'Gem'})
    self.click(c, f"""#qs-list [data-qs-key="agent:{self.board.ids['gem']}"]""")
    c.wait_for("!$('qs-dialog').open && $('conv-header').textContent.includes('Gem')", timeout=10)
    self.assertTrue(c.eval("LyraLazy.isLoaded('quick-switcher')"))
    self.assertEqual(self.loads(), [])
    self.assertEqual(c.console_problems(), [])

  def test_signed_out_self_host_prompt(self):
    c = self.start(signed_in=False)
    c.wait_for("!$('login').hidden && document.activeElement === $('login-user')", timeout=10)
    self.assertIn('github.com/WilliamRo/lyra', c.eval("$('selfhost-prompt').textContent"))
    self.click(c, '#selfhost-copy')
    c.wait_for("!!$('selfhost-status').textContent", timeout=10)
    self.assertEqual(self.loads(), ['signin-prompt'])

  def test_signin_skew_banner_is_visible_without_failure_toast(self):
    c = self.start(signed_in=False, skew=True)
    c.wait_for("!!document.querySelector('#login-error .lazy-error')", timeout=8)
    self.assertTrue(c.eval("""$('main').hidden && !$('login').hidden &&
        $('login').firstChild === $('build-skew-banner') && $('build-skew-reload').getClientRects().length > 0"""))
    self.assertFalse(c.eval("!!document.querySelector('#toasts .toast.is-bad')"))
    self.assertEqual(self.loads(), [])

  def test_quick_switcher_retries_projects(self):
    c = self.start()
    self.proxy.qa.fail_held('/static/projects-ui.js', method='GET').set()
    c.eval("openSectionFromQuick('projects')")
    c.wait_for("!!document.querySelector('#projects .lazy-error')", timeout=8)
    c.eval("openSectionFromQuick('projects')")
    c.wait_for("!!document.querySelector('#projects .proj-card')", timeout=8)
    self.assertFalse(c.eval("!!document.querySelector('#projects .lazy-error')"))
    self.assertEqual(self.loads(), ['projects-ui', 'projects-ui'])

  def test_offline_retry(self):
    c = self.start()
    self.proxy.qa.fail_held('/static/projects-ui.js', method='GET').set()
    self.click(c, '.tab[data-tab="projects"]')
    c.wait_for("document.querySelector('#projects .lazy-error button') && !!document.querySelector('#toasts .toast.is-bad')", timeout=10)
    c.eval("renderProjects(true)")  # A passive SSE refresh must leave Retry in place.
    self.assertEqual(self.loads(), ['projects-ui'])
    self.click(c, '#projects .lazy-error button')
    c.wait_for("document.querySelector('#projects .proj-card') && !document.querySelector('#projects .lazy-error')", timeout=10)
    self.assertEqual(self.loads(), ['projects-ui', 'projects-ui'])

  def test_partial_timeline_failure_can_retry(self):
    c = self.start()
    c.eval(f'openConv({self.board.task_conv}, {{user:true}})')
    c.wait_for("$('task-strip').dataset.taskId && !$('task-strip').hidden", timeout=10)
    self.proxy.qa.fail_held('/static/task-history.js', method='GET').set()
    self.click(c, '#task-strip')
    c.wait_for("!!window.LyraTaskTimeline && !!document.querySelector('#toasts .toast.is-bad')", timeout=10)
    self.assertFalse(c.eval("LyraLazy.isLoaded('task-timeline') || $('task-history-dialog').open"))
    self.click(c, '#task-strip')
    c.wait_for("$('task-history-dialog').open && TH.timeline && !TH.loading", timeout=10)

  def test_delayed_switcher_and_nested_timeline(self):
    c = self.start(save_data=True)
    switcher = self.proxy.qa.hold_next('/static/quick-switcher.js', method='GET')
    self.addCleanup(switcher.set)
    self.key(c, 'k', 75, modifiers=2)
    c.wait_for("""$('qs-dialog').open && $('qs-dialog').dataset.qsLoading === '1' && !!document.querySelector('script[src*="quick-switcher.js"]')""", timeout=10)
    # Closing the loading quick switcher cancels the pending handoff when quick-switcher.js arrives.
    self.key(c, 'Escape', 27)
    c.wait_for("!$('qs-dialog').open", timeout=4)
    switcher.set()
    c.wait_for("LyraLazy.isLoaded('quick-switcher')", timeout=10)
    self.assertFalse(c.eval("$('qs-dialog').open"))
    c.eval(f'openConv({self.board.task_conv}, {{user:true}})')
    c.wait_for("$('task-strip').dataset.taskId && !$('task-strip').hidden", timeout=10)
    timeline = self.proxy.qa.hold_next('/static/task-history.js', method='GET')
    self.addCleanup(timeline.set)
    self.click(c, '#task-strip')
    c.wait_for("""!!document.querySelector('script[src*="task-history.js"]')""", timeout=10)
    self.click(c, '.tab[data-tab="projects"]')
    timeline.set()
    c.wait_for("LyraLazy.isLoaded('task-timeline') && !!document.querySelector('.proj-card')", timeout=10)
    self.assertFalse(c.eval("$('task-history-dialog').open"))
    self.assertEqual(c.console_problems(), [])

  def test_delayed_projects_and_sign_out(self):
    c = self.start()
    projects = self.proxy.qa.hold_next('/static/projects-ui.js', method='GET')
    self.addCleanup(projects.set)
    self.click(c, '.tab[data-tab="projects"]')
    c.wait_for("""!!document.querySelector('script[src*="projects-ui.js"]')""", timeout=10)
    self.click(c, '.tab[data-tab="chats"]')
    projects.set()
    c.wait_for("LyraLazy.isLoaded('projects-ui')", timeout=10)
    self.assertTrue(c.eval("currentTab() === 'chats' && !!document.querySelector('.conv-row') && !document.querySelector('.proj-card')"))
    self.click(c, '.tab[data-tab="projects"]')
    c.wait_for("!!document.querySelector('.proj-card')", timeout=10)
    self.click(c, '.tab[data-tab="chats"]')
    avatar = self.proxy.qa.hold_next('/static/avatar-editor.js', method='GET')
    self.addCleanup(avatar.set)
    self.click(c, '#guest-identity')
    c.wait_for("""!!document.querySelector('script[src*="avatar-editor.js"]')""", timeout=10)
    c.eval("$('logout').click()")
    # The login screen must be interactive even while the old request is stuck.
    c.wait_for("!S.me && $('main').hidden && !$('login').hidden && document.activeElement === $('login-user')", timeout=10)
    self.assertFalse(c.eval("LyraLazy.isLoaded('avatar-editor')"))
    avatar.set()
    c.wait_for("LyraLazy.isLoaded('avatar-editor') && !$('login').hidden", timeout=10)
    self.assertFalse(c.eval("!!document.querySelector('dialog[open], .proj-card, .conv-row')"))
    self.assertEqual(c.console_problems(), [])
