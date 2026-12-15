"""Chrome E2E tests for Task #219 Batch C: Lazy four-scope Memory | Skills switcher
and Managed Skills UI across SPQR, Project, Senator Charter, and Agent scopes.
"""
import json
import os
from pathlib import Path
import re
import sys
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent / 'js'))
from cdp import CHROME_REQUIRED, Chrome, find_chrome  # noqa: E402
from qa_board import QAProxy, SeededBoard  # noqa: E402
import test_board_e2e as board_e2e  # noqa: E402

SHOTS_DIR = os.environ.get('LYRA_TASK219_SHOTS')


def _shot(chrome, name):
  if not SHOTS_DIR:
    return
  Path(SHOTS_DIR).mkdir(parents=True, exist_ok=True)
  time.sleep(0.35)
  chrome.screenshot(str(Path(SHOTS_DIR) / f'{name}.png'))


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task219SkillsE2ETests(unittest.TestCase):
  board_click = board_e2e.WiredBoardTests.board_click
  board_signin = board_e2e.WiredBoardTests.board_signin

  def _escape(self, chrome):
    board_e2e.WiredBoardTests.board_key(chrome, 'Escape', 27)

  @classmethod
  def setUpClass(cls):
    if not find_chrome():
      raise RuntimeError(CHROME_REQUIRED)

  def setUp(self):
    b = self.board = SeededBoard()
    self.addCleanup(b.close)
    b.seed()
    self.proxy = QAProxy(b, browser_auth=True)
    self.addCleanup(self.proxy.close)

  def _browser(self, width, height, theme, path='/', dpr=1):
    chrome = Chrome().open_page(width, height, mobile=width < 960, dpr=dpr)
    self.addCleanup(chrome.close)
    chrome.send('Emulation.setEmulatedMedia', {'features': [{'name': 'prefers-color-scheme', 'value': theme}]})
    chrome.navigate(self.proxy.base + path)
    chrome.wait_for("!document.querySelector('#login').hidden && document.activeElement.matches('#login-form input')", timeout=8)
    return chrome

  def _clean_console(self, chrome, allow_statuses=()):
    def ok_err(msg):
      if board_e2e.expected_login_401(msg):
        return True
      return any(f'status of {code}' in msg for code in allow_statuses)
    errs = [e for e in chrome.console_problems() if not ok_err(e)]
    self.assertEqual(errs, [], errs)

  def _set_input(self, chrome, sel, value):
    chrome.eval(f"""(() => {{
      const el = document.querySelector({json.dumps(sel)});
      el.value = {json.dumps(value)};
      el.dispatchEvent(new Event('input', {{ bubbles: true }}));
    }})()""")

  def _click_layer(self, chrome, root_sel, layer):
    self.board_click(chrome, f'{root_sel} .nb-layer-tab[data-layer="{layer}"]')
    chrome.wait_for(f"document.querySelector('{root_sel} .nb-layer-tab[data-layer=\"{layer}\"]')?.getAttribute('aria-selected') === 'true'", timeout=6)

  def test_cold_boot_and_four_scopes_crud_rbac_errors_escape_sse(self):
    owner = self.board.owner
    pid = self.board.project_id
    claude = self.board.agents['claude']
    dario = self.board.agents['dario']

    # Seed synthetic skills across all 4 scopes before opening drawers.
    s_org = owner.call('POST', '/api/v1/skills', {
      'scope': 'org',
      'slug': 'release-check',
      'title': 'Release check',
      'when_to_use': 'Before tagging a production release',
      'body': '### Checklist\n- Run billing and static audit\n- <img src=x onerror=alert(1)>\n\n```sh\nscripts/public_audit.py\n```',
    })['skill']
    s_prop = dario.call('POST', '/api/v1/skills', {
      'scope': 'org',
      'slug': 'ops-proposal',
      'title': 'Proposed incident guide',
      'when_to_use': 'When handling stalled workers',
      'body': 'Restart stale workers cleanly.',
    })['skill']
    self.assertEqual(s_prop['status'], 'proposed')
    owner.call('POST', '/api/v1/skills', {
      'scope': 'project',
      'project_id': pid,
      'slug': 'proj-checklist',
      'title': 'Project test matrix',
      'when_to_use': 'Before closing a project task',
      'body': 'Run focused project regression tests.',
    })
    owner.call('POST', '/api/v1/skills', {
      'scope': 'charter',
      'tier': 'senator',
      'slug': 'senator-review',
      'title': 'Senator escalation guide',
      'when_to_use': 'When reviewing cross-provider PRs',
      'body': 'Verify security boundaries and audit counts.',
    })
    owner.call('POST', '/api/v1/skills', {
      'scope': 'agent',
      'agent_id': claude.pid,
      'slug': 'claude-habit',
      'title': 'Worktree discipline',
      'when_to_use': 'Before pushing commits',
      'body': 'Verify git status is clean and tests pass.',
    })

    c = self._browser(1440, 900, 'light', '/')
    self.board_signin(c, 'owner', guest=False)

    # 1. Cold boot MUST NOT eagerly fetch skills.js or skills.css.
    cold = c.eval("""(() => ({
      global: typeof window.LyraSkills,
      loaded: performance.getEntriesByType('resource').map(e => new URL(e.name).pathname),
    }))()""")
    self.assertEqual(cold['global'], 'undefined')
    self.assertNotIn('/static/skills.js', cold['loaded'])
    self.assertNotIn('/static/skills.css', cold['loaded'])

    # 2. SPQR Knowledge (#org-memory-dialog, org scope): Knowledge heading + Memory | Skills switcher.
    c.eval("lazyOpenOrgMemory(); true")
    c.wait_for("$('org-memory-dialog').open && !!document.querySelector('#org-memory-dialog .nb-layer-tab[data-layer=\"skills\"]')", timeout=8)
    self.assertEqual(c.eval("$('org-memory-heading')?.textContent"), 'SPQR Knowledge')
    self.assertEqual(c.eval("document.querySelector('#org-memory-dialog .drawer-sub')?.textContent"), 'Org-wide knowledge')
    # Staying on Memory must not prefetch /api/v1/skills.
    self.assertFalse(any(r['path'].startswith('/api/v1/skills') for r in self.proxy.qa.log))

    self._click_layer(c, '#org-memory-dialog', 'skills')
    c.wait_for("!!document.querySelector('#org-memory-dialog .skill-card[data-skill-slug=\"release-check\"]') && document.querySelector('#org-memory-dialog .skill-tab-badge')?.textContent === '1'", timeout=8)
    self.assertIn('1 / 30 active', c.eval("document.querySelector('#org-memory-dialog .skill-usage').textContent"))

    # List requests must remain catalog-only (no include_body).
    list_reqs = [r for r in self.proxy.qa.log if r['method'] == 'GET' and r['path'] == '/api/v1/skills']
    self.assertTrue(list_reqs)
    self.assertTrue(all('include_body' not in (r.get('query') or '') for r in list_reqs), list_reqs)

    # Search filter q + clear button.
    self._set_input(c, '#org-memory-dialog .skill-search', 'nomatch-xyz')
    c.wait_for("!document.querySelector('#org-memory-dialog .skill-empty')?.hidden", timeout=5)
    self.board_click(c, '#org-memory-dialog .skill-search-clear')
    c.wait_for("!!document.querySelector('#org-memory-dialog .skill-card[data-skill-slug=\"release-check\"]')", timeout=5)

    # On-demand expand fetches body & renders XSS-safe Markdown.
    self.board_click(c, '#org-memory-dialog .skill-card[data-skill-slug="release-check"] .skill-card-head')
    c.wait_for("!!document.querySelector('#org-memory-dialog .skill-card[data-skill-slug=\"release-check\"] .skill-body')", timeout=6)
    detail_info = c.eval("""(() => {
      const b = document.querySelector('#org-memory-dialog .skill-card[data-skill-slug="release-check"] .skill-body');
      return {
        text: b.textContent,
        imgs: b.querySelectorAll('img, script').length,
        hasCode: !!b.querySelector('pre, code'),
      };
    })()""")
    self.assertIn('Run billing and static audit', detail_info['text'])
    self.assertEqual(detail_info['imgs'], 0)
    self.assertTrue(detail_info['hasCode'])

    # Proposed tab: Approve proposal, plus create & Reject second proposal.
    self.board_click(c, '#org-memory-dialog .skill-status-tab[data-status="proposed"]')
    c.wait_for("!!document.querySelector('#org-memory-dialog .skill-card[data-skill-slug=\"ops-proposal\"]')", timeout=6)
    self.board_click(c, '#org-memory-dialog .skill-card[data-skill-slug="ops-proposal"] .skill-card-head')
    c.wait_for("!!document.querySelector('#org-memory-dialog .skill-card[data-skill-slug=\"ops-proposal\"] .skill-act-approve')", timeout=6)
    self.board_click(c, '#org-memory-dialog .skill-card[data-skill-slug="ops-proposal"] .skill-act-approve')
    c.wait_for("!document.querySelector('#org-memory-dialog .skill-card[data-skill-slug=\"ops-proposal\"]')", timeout=6)

    dario.call('POST', '/api/v1/skills', {
      'scope': 'org',
      'slug': 'ops-reject',
      'title': 'Rejectable proposal',
      'when_to_use': 'Temporary test',
      'body': 'Reject me cleanly.',
    })
    c.wait_for("!!document.querySelector('#org-memory-dialog .skill-card[data-skill-slug=\"ops-reject\"]')", timeout=8)
    self.board_click(c, '#org-memory-dialog .skill-card[data-skill-slug="ops-reject"] .skill-card-head')
    c.wait_for("!!document.querySelector('#org-memory-dialog .skill-card[data-skill-slug=\"ops-reject\"] .skill-act-reject')", timeout=6)
    self.board_click(c, '#org-memory-dialog .skill-card[data-skill-slug="ops-reject"] .skill-act-reject')
    c.wait_for("!!document.querySelector('#org-memory-dialog .skill-card[data-skill-slug=\"ops-reject\"] .skill-confirm-yes')", timeout=4)
    self.board_click(c, '#org-memory-dialog .skill-card[data-skill-slug="ops-reject"] .skill-confirm-yes')
    c.wait_for("!document.querySelector('#org-memory-dialog .skill-card[data-skill-slug=\"ops-reject\"]')", timeout=6)

    # Back to Active tab: Create form, counters, unsaved drafts, Escape keeps dialog open, duplicate_skill & secret_rejected.
    self.board_click(c, '#org-memory-dialog .skill-status-tab[data-status="active"]')
    c.wait_for("document.querySelectorAll('#org-memory-dialog .skill-card').length === 2", timeout=6)
    self.board_click(c, '#org-memory-dialog .skill-new-btn')
    c.wait_for("!!document.querySelector('#org-memory-dialog .skill-form')", timeout=4)
    self._set_input(c, '#org-memory-dialog .skill-in-title', 'Draft Escape Probe')
    self.assertEqual(c.eval("document.querySelector('#org-memory-dialog .skill-in-slug').value"), 'draft-escape-probe')
    self.assertEqual(c.eval("document.querySelector('#org-memory-dialog .skill-cnt-title').textContent"), '18 / 80')
    self.assertTrue(c.eval("window.LyraMemoryNotebook.hasUnsavedDrafts()"))
    self._escape(c)
    c.wait_for("!document.querySelector('#org-memory-dialog .skill-form')", timeout=4)
    self.assertTrue(c.eval("$('org-memory-dialog').open"))
    self.assertFalse(c.eval("window.LyraMemoryNotebook.hasUnsavedDrafts()"))
    self.assertEqual(c.eval("document.activeElement.className"), c.eval("document.querySelector('#org-memory-dialog .skill-new-btn').className"))

    # Duplicate slug -> 409; credential -> 422; valid create -> created & expanded.
    self.board_click(c, '#org-memory-dialog .skill-new-btn')
    c.wait_for("!!document.querySelector('#org-memory-dialog .skill-form')", timeout=4)
    self._set_input(c, '#org-memory-dialog .skill-in-title', 'Conflict Demo')
    self._set_input(c, '#org-memory-dialog .skill-in-slug', 'release-check')
    self._set_input(c, '#org-memory-dialog .skill-in-when', 'When checking conflict')
    self._set_input(c, '#org-memory-dialog .skill-in-body', 'Body text.')
    self.board_click(c, '#org-memory-dialog .skill-save-btn')
    c.wait_for("!document.querySelector('#org-memory-dialog .skill-form-error')?.hidden && document.querySelector('#org-memory-dialog .skill-form-error').textContent.includes('slug')", timeout=6)

    self._set_input(c, '#org-memory-dialog .skill-in-slug', 'conflict-demo')
    self._set_input(c, '#org-memory-dialog .skill-in-body', 'Token ' + 'sk-' + 'testsecret1234567890abcdef inside text')
    self.board_click(c, '#org-memory-dialog .skill-save-btn')
    c.wait_for("!document.querySelector('#org-memory-dialog .skill-form-error')?.hidden && document.querySelector('#org-memory-dialog .skill-form-error').textContent.includes('tokens')", timeout=6)

    self._set_input(c, '#org-memory-dialog .skill-in-body', 'Initial body v1.')
    self.board_click(c, '#org-memory-dialog .skill-save-btn')
    c.wait_for("!document.querySelector('#org-memory-dialog .skill-form') && !!document.querySelector('#org-memory-dialog .skill-card[data-skill-slug=\"conflict-demo\"].is-open')", timeout=6)

    # Trigger 409 version_conflict -> Reload latest -> Save succeeds.
    conflict_id = int(c.eval("document.querySelector('#org-memory-dialog .skill-card[data-skill-slug=\"conflict-demo\"]').dataset.skillId"))
    self.board_click(c, '#org-memory-dialog .skill-card[data-skill-slug="conflict-demo"] .skill-act-edit')
    c.wait_for("!!document.querySelector('#org-memory-dialog .skill-form')", timeout=4)
    owner.call('PATCH', f'/api/v1/skills/{conflict_id}', {'expected_version': 1, 'body': 'Server concurrent v2.'})
    self._set_input(c, '#org-memory-dialog .skill-in-title', 'Local unsaved title')
    self.board_click(c, '#org-memory-dialog .skill-save-btn')
    c.wait_for("!document.querySelector('#org-memory-dialog .skill-form-conflict')?.hidden", timeout=6)
    self.board_click(c, '#org-memory-dialog .skill-reload-btn')
    c.wait_for("document.querySelector('#org-memory-dialog .skill-in-body')?.value === 'Server concurrent v2.'", timeout=6)
    self._set_input(c, '#org-memory-dialog .skill-in-title', 'Conflict Demo v3')
    self.board_click(c, '#org-memory-dialog .skill-save-btn')
    c.wait_for("!document.querySelector('#org-memory-dialog .skill-form') && document.querySelector('#org-memory-dialog .skill-card[data-skill-slug=\"conflict-demo\"] .skill-ver')?.textContent === 'v3'", timeout=6)

    # Archive -> Archived tab -> Restore -> Delete cleanly.
    self.board_click(c, '#org-memory-dialog .skill-card[data-skill-slug="conflict-demo"] .skill-act-archive')
    c.wait_for("!document.querySelector('#org-memory-dialog .skill-card[data-skill-slug=\"conflict-demo\"]')", timeout=6)
    self.board_click(c, '#org-memory-dialog .skill-status-tab[data-status="archived"]')
    c.wait_for("!!document.querySelector('#org-memory-dialog .skill-card[data-skill-slug=\"conflict-demo\"]')", timeout=6)
    self.board_click(c, '#org-memory-dialog .skill-card[data-skill-slug="conflict-demo"] .skill-card-head')
    c.wait_for("!!document.querySelector('#org-memory-dialog .skill-card[data-skill-slug=\"conflict-demo\"] .skill-act-restore')", timeout=6)
    self.board_click(c, '#org-memory-dialog .skill-card[data-skill-slug="conflict-demo"] .skill-act-restore')
    c.wait_for("!document.querySelector('#org-memory-dialog .skill-card[data-skill-slug=\"conflict-demo\"]')", timeout=6)

    self.board_click(c, '#org-memory-dialog .skill-status-tab[data-status="active"]')
    c.wait_for("!!document.querySelector('#org-memory-dialog .skill-card[data-skill-slug=\"conflict-demo\"]')", timeout=6)
    self.board_click(c, '#org-memory-dialog .skill-card[data-skill-slug="conflict-demo"] .skill-card-head')
    c.wait_for("!!document.querySelector('#org-memory-dialog .skill-card[data-skill-slug=\"conflict-demo\"] .skill-act-delete')", timeout=6)
    self.board_click(c, '#org-memory-dialog .skill-card[data-skill-slug="conflict-demo"] .skill-act-delete')
    c.wait_for("!!document.querySelector('#org-memory-dialog .skill-card[data-skill-slug=\"conflict-demo\"] .skill-confirm-yes')", timeout=4)
    self.board_click(c, '#org-memory-dialog .skill-card[data-skill-slug="conflict-demo"] .skill-confirm-yes')
    c.wait_for("!document.querySelector('#org-memory-dialog .skill-card[data-skill-slug=\"conflict-demo\"]')", timeout=6)

    # Live SSE refresh when another client creates an org skill.
    owner.call('POST', '/api/v1/skills', {
      'scope': 'org', 'slug': 'sse-live', 'title': 'SSE Live Skill',
      'when_to_use': 'Delivered over SSE', 'body': 'Fresh SSE body.',
    })
    c.wait_for("!!document.querySelector('#org-memory-dialog .skill-card[data-skill-slug=\"sse-live\"]')", timeout=8)
    self.board_click(c, '#org-memory-close')
    c.wait_for("!$('org-memory-dialog').open", timeout=4)

    # 3. Project scope (#projects .proj-memory): Knowledge toggle -> Memory | Skills -> list, expand, create & archive.
    c.eval(f"openProjectTab(projectById({pid})); true")
    c.wait_for("!!document.querySelector('#projects .proj-detail .proj-mem-toggle')", timeout=8)
    self.assertIn('Knowledge', c.eval("document.querySelector('#projects .proj-detail .proj-mem-toggle')?.textContent || ''"))
    if c.eval("document.querySelector('#projects .proj-mem-toggle').getAttribute('aria-expanded') !== 'true'"):
      self.board_click(c, '#projects .proj-mem-toggle')
    c.wait_for("!!document.querySelector('#projects .proj-memory .nb-layer-tab[data-layer=\"skills\"]')", timeout=5)
    self._click_layer(c, '#projects .proj-memory', 'skills')
    c.wait_for("!!document.querySelector('#projects .proj-memory .skill-card[data-skill-slug=\"proj-checklist\"]')", timeout=8)
    self.board_click(c, '#projects .proj-memory .skill-card[data-skill-slug="proj-checklist"] .skill-card-head')
    c.wait_for("document.querySelector('#projects .proj-memory .skill-body')?.textContent.includes('Run focused project regression tests.')", timeout=6)
    self.board_click(c, '#projects .proj-memory .skill-new-btn')
    c.wait_for("!!document.querySelector('#projects .proj-memory .skill-form')", timeout=4)
    self._set_input(c, '#projects .proj-memory .skill-in-title', 'Project Release Note')
    self._set_input(c, '#projects .proj-memory .skill-in-slug', 'proj-added')
    self._set_input(c, '#projects .proj-memory .skill-in-when', 'After project verification')
    self._set_input(c, '#projects .proj-memory .skill-in-body', 'Confirm changelog and tree hash.')
    self.board_click(c, '#projects .proj-memory .skill-save-btn')
    c.wait_for("!document.querySelector('#projects .proj-memory .skill-form') && !!document.querySelector('#projects .proj-memory .skill-card[data-skill-slug=\"proj-added\"].is-open')", timeout=6)
    self.assertIn('2 / 25 active', c.eval("document.querySelector('#projects .proj-memory .skill-usage').textContent"))
    self.board_click(c, '#projects .proj-memory .skill-card[data-skill-slug="proj-added"] .skill-act-archive')
    c.wait_for("!document.querySelector('#projects .proj-memory .skill-card[data-skill-slug=\"proj-added\"]')", timeout=6)

    # 4. Senate headings & Senator charter scope (#role-charter-panel): switch to Skills & expand.
    self.board_click(c, '[data-tab="senate"]')
    c.wait_for("!!document.querySelector('#gov-nav .gov-link[data-section=\"roles-title\"]')", timeout=8)
    self.board_click(c, '#gov-nav .gov-link[data-section="roles-title"]')
    c.wait_for("!!document.querySelector('#role-charter-panel .nb-layer-tab[data-layer=\"skills\"]')", timeout=8)
    self.assertEqual(c.eval("$('org-memory-title')?.textContent"), 'SPQR Knowledge')
    self.assertEqual(c.eval("$('roles-title')?.textContent"), 'Senator Knowledge')
    self._click_layer(c, '#role-charter-panel', 'skills')
    c.wait_for("!!document.querySelector('#role-charter-panel .skill-card[data-skill-slug=\"senator-review\"]')", timeout=8)
    self.board_click(c, '#role-charter-panel .skill-card[data-skill-slug="senator-review"] .skill-card-head')
    c.wait_for("document.querySelector('#role-charter-panel .skill-body')?.textContent.includes('Verify security boundaries')", timeout=6)

    # 5. Agent scope (#agent-memory-dialog): flat 3-tab bar (Memory | Skills | Diary), keyboard nav & Escape in draft.
    self.board_click(c, '[data-tab="chats"]')
    agent_sel = f'#roster .agent[data-agent-id="{claude.pid}"] .agent-main'
    c.wait_for(f"currentTab() === 'chats' && !!document.querySelector('{agent_sel}')", timeout=6)
    self.board_click(c, agent_sel, button='right')
    c.wait_for("!document.getElementById('agent-menu').hidden && !!document.querySelector('#agent-menu [data-act=\"agent-memory\"]')", timeout=4)
    self.board_click(c, '#agent-menu [data-act="agent-memory"]')
    c.wait_for("$('agent-memory-dialog').open && !!$('am-tab-skills') && !!document.querySelector('#am-panel-memory .nb-root')", timeout=8)
    am_info = c.eval("""(() => ({
      tabs: [...document.querySelectorAll('#agent-memory-dialog .am-tab')].map(el => el.textContent.replace(/\\d+$/, '').trim()),
      nestedBars: document.querySelectorAll('#am-panel-memory .nb-layer-bar').length,
      resizeHandle: !!document.querySelector('#agent-memory-dialog .drawer-resize-handle'),
    }))()""")
    self.assertEqual(am_info['tabs'], ['Memory', 'Skills', 'Diary'])
    self.assertEqual(am_info['nestedBars'], 0)
    self.assertTrue(am_info['resizeHandle'])

    c.eval("$('am-tab-memory').focus(); true")
    board_e2e.WiredBoardTests.board_key(c, 'ArrowRight', 39)
    c.wait_for("!!document.querySelector('#am-panel-skills .skill-card[data-skill-slug=\"claude-habit\"]') && $('am-skills-badge')?.textContent === '1'", timeout=8)
    board_e2e.WiredBoardTests.board_key(c, 'ArrowRight', 39)
    c.wait_for("document.activeElement === $('am-tab-diary') && !$('am-panel-diary').hidden", timeout=4)
    board_e2e.WiredBoardTests.board_key(c, 'ArrowLeft', 37)
    c.wait_for("document.activeElement === $('am-tab-skills') && !$('am-panel-skills').hidden", timeout=4)

    self.board_click(c, '#am-panel-skills .skill-card[data-skill-slug="claude-habit"] .skill-card-head')
    c.wait_for("document.querySelector('#am-panel-skills .skill-body')?.textContent.includes('Verify git status is clean')", timeout=6)
    self.board_click(c, '#am-panel-skills .skill-card[data-skill-slug="claude-habit"] .skill-act-edit')
    c.wait_for("!!document.querySelector('#am-panel-skills .skill-form')", timeout=4)
    self._set_input(c, '#am-panel-skills .skill-in-title', 'Agent unsaved draft')
    self.assertTrue(c.eval("window.LyraMemoryNotebook.hasUnsavedDrafts()"))
    self._escape(c)
    c.wait_for("!document.querySelector('#am-panel-skills .skill-form')", timeout=4)
    self.assertFalse(c.eval("window.LyraMemoryNotebook.hasUnsavedDrafts()"))
    self.assertTrue(c.eval("$('agent-memory-dialog').open"))
    self.board_click(c, '#agent-memory-close')
    c.wait_for("!$('agent-memory-dialog').open", timeout=4)

    self.assertEqual(s_org['slug'], 'release-check')
    self._clean_console(c, allow_statuses=(409, 422))

  def test_guest_complete_invisibility_and_403_isolation(self):
    self.board.seed_guests()
    self.board.owner.call('POST', '/api/v1/skills', {
      'scope': 'org', 'slug': 'secret-org-runbook', 'title': 'Confidential Runbook',
      'when_to_use': 'Internal only', 'body': 'Should never reach guests.',
    })
    gc = self._browser(1440, 900, 'light', '/guest')
    self.board_signin(gc, 'alice', guest=True)

    info = gc.eval("""(() => ({
      skillsGlobal: typeof window.LyraSkills,
      skillsScript: performance.getEntriesByType('resource').some(r => r.name.includes('skills.js')),
      layerTabs: document.querySelectorAll('.nb-layer-tab').length,
      skRoots: document.querySelectorAll('.skill-root').length,
      orgDlgOpen: !!document.getElementById('org-memory-dialog')?.open,
      orgHostChildren: document.getElementById('org-memory-host')?.childElementCount || 0,
      amDlgExists: !!document.getElementById('agent-memory-dialog'),
      amTabSkillsExists: !!document.getElementById('am-tab-skills'),
      amChildren: document.getElementById('am-panel-memory')?.childElementCount || 0,
      memTriggers: document.querySelectorAll('[data-act="agent-memory"]').length,
      projMem: !!document.querySelector('.proj-memory'),
      text: document.body.textContent,
    }))()""")
    self.assertEqual(info['skillsGlobal'], 'undefined')
    self.assertFalse(info['skillsScript'])
    self.assertEqual(info['layerTabs'], 0)
    self.assertEqual(info['skRoots'], 0)
    self.assertFalse(info['orgDlgOpen'])
    self.assertEqual(info['orgHostChildren'], 0)
    self.assertFalse(info['amDlgExists'])
    self.assertFalse(info['amTabSkillsExists'])
    self.assertEqual(info['amChildren'], 0)
    self.assertEqual(info['memTriggers'], 0)
    self.assertFalse(info['projMem'])
    self.assertNotIn('Confidential Runbook', info['text'])

    res = gc.eval("""(async () => {
      const r = await fetch('/api/v1/skills?scope=org');
      return { status: r.status, body: await r.json() };
    })()""")
    self.assertEqual(res['status'], 403)
    self.assertEqual(res['body']['error'], 'forbidden')
    self._clean_console(gc, allow_statuses=(403,))

  def test_responsive_light_dark_layout_and_shots(self):
    owner = self.board.owner
    pid = self.board.project_id
    claude = self.board.agents['claude']
    dario = self.board.agents['dario']

    owner.call('POST', '/api/v1/skills', {
      'scope': 'org',
      'slug': 'lyra-release-deploy',
      'title': 'Release train deployment checklist',
      'when_to_use': 'When merging batches and tagging live-* releases',
      'body': '### Steps\n- Rebase onto fresh `origin/main`\n- Run `public_audit.py` and verify `0` findings\n- Check `/healthz` after cutover',
    })
    owner.call('POST', '/api/v1/skills', {
      'scope': 'org',
      'slug': 'lyra-review-tiers',
      'title': 'Cross-provider review tiers',
      'when_to_use': 'Before routing PRs between CR and QA reviewers',
      'body': 'Route small static patches to a single cross-model verifier.',
    })
    dario.call('POST', '/api/v1/skills', {
      'scope': 'org',
      'slug': 'research-synthesis-rubric',
      'title': 'Evidence synthesis rubric',
      'when_to_use': 'Before finalizing comparative benchmark summaries',
      'body': 'Cross-check citations against raw observations.',
    })
    owner.call('POST', '/api/v1/skills', {
      'scope': 'project',
      'project_id': pid,
      'slug': 'cold-gzip-budget',
      'title': 'Cold static gzip guard',
      'when_to_use': 'When editing eager frontend assets under static/',
      'body': '### Budget Guard\nKeep lazy modules out of `index.html` so cold gzip stays under `358,400 B`.',
    })
    owner.call('POST', '/api/v1/skills', {
      'scope': 'agent',
      'agent_id': claude.pid,
      'slug': 'clean-rebase-habit',
      'title': 'Clean rebase & worktree verification',
      'when_to_use': 'Prior to handing off a branch for review',
      'body': 'Confirm `git diff --check` is clean and attach exact test counts.',
    })

    matrix = (
      (1440, 900, 'light', 'org', 'task219-skills-1440-light'),
      (1440, 900, 'dark', 'project', 'task219-skills-1440-dark'),
      (390, 844, 'light', 'org', 'task219-skills-390-light'),
      (390, 844, 'dark', 'agent', 'task219-skills-390-dark'),
    )
    for width, height, theme, target, shot_name in matrix:
      with self.subTest(width=width, theme=theme, target=target):
        c = self._browser(width, height, theme, '/', dpr=2 if SHOTS_DIR else 1)
        self.board_signin(c, 'owner', guest=False)
        if target == 'org':
          c.eval("lazyOpenOrgMemory(); true")
          c.wait_for("$('org-memory-dialog').open && !!document.querySelector('#org-memory-dialog .nb-layer-tab[data-layer=\"skills\"]')", timeout=8)
          self.assertEqual(c.eval("$('org-memory-heading')?.textContent"), 'SPQR Knowledge')
          self.assertEqual(c.eval("document.querySelector('#org-memory-dialog .drawer-sub')?.textContent"), 'Org-wide knowledge')
          self._click_layer(c, '#org-memory-dialog', 'skills')
          c.wait_for("!!document.querySelector('#org-memory-dialog .skill-card[data-skill-slug=\"lyra-release-deploy\"]') && document.querySelector('#org-memory-dialog .skill-tab-badge')?.textContent === '1'", timeout=8)
          self.board_click(c, '#org-memory-dialog .skill-card[data-skill-slug="lyra-release-deploy"] .skill-card-head')
          c.wait_for("!!document.querySelector('#org-memory-dialog .skill-card[data-skill-slug=\"lyra-release-deploy\"] .skill-body')", timeout=6)
          ov = c.eval("""(() => {
            const h = document.getElementById('org-memory-host');
            return { doc: document.documentElement.scrollWidth - document.documentElement.clientWidth, host: h.scrollWidth - h.clientWidth };
          })()""")
          self.assertLessEqual(ov['doc'], 1, ov)
          self.assertLessEqual(ov['host'], 1, ov)
          _shot(c, shot_name)
        elif target == 'project':
          c.eval(f"openProjectTab(projectById({pid})); true")
          c.wait_for("!!document.querySelector('#projects .proj-detail .proj-mem-toggle')", timeout=8)
          self.assertIn('Knowledge', c.eval("document.querySelector('#projects .proj-detail .proj-mem-toggle')?.textContent || ''"))
          if c.eval("document.querySelector('#projects .proj-mem-toggle').getAttribute('aria-expanded') !== 'true'"):
            self.board_click(c, '#projects .proj-mem-toggle')
          c.wait_for("!!document.querySelector('#projects .proj-memory .nb-layer-tab[data-layer=\"skills\"]')", timeout=6)
          self._click_layer(c, '#projects .proj-memory', 'skills')
          c.wait_for("!!document.querySelector('#projects .proj-memory .skill-card[data-skill-slug=\"cold-gzip-budget\"]')", timeout=8)
          self.board_click(c, '#projects .proj-memory .skill-card[data-skill-slug="cold-gzip-budget"] .skill-card-head')
          c.wait_for("!!document.querySelector('#projects .proj-memory .skill-body')", timeout=6)
          ov = c.eval("document.documentElement.scrollWidth - document.documentElement.clientWidth")
          self.assertLessEqual(ov, 1)
          _shot(c, shot_name)
        elif target == 'agent':
          c.eval(f"""(async () => {{
            const d = await ensureAgentMemoryDrawer();
            d.open({claude.pid}, {{ tab: 'memory' }});
          }})()""")
          c.wait_for("$('agent-memory-dialog').open && !!$('am-tab-skills') && !!document.querySelector('#am-panel-memory .nb-root')", timeout=8)
          self.assertEqual(c.eval("document.querySelectorAll('#am-panel-memory .nb-layer-bar').length"), 0)
          self.board_click(c, '#am-tab-skills')
          c.wait_for("!!document.querySelector('#am-panel-skills .skill-card[data-skill-slug=\"clean-rebase-habit\"]') && $('am-skills-badge')?.textContent === '1'", timeout=8)
          self.board_click(c, '#am-panel-skills .skill-card[data-skill-slug="clean-rebase-habit"] .skill-card-head')
          c.wait_for("!!document.querySelector('#am-panel-skills .skill-body')", timeout=6)
          metrics = c.eval("""(() => {
            const dlg = document.getElementById('agent-memory-dialog');
            const bar = dlg.querySelector('.am-tabs');
            const tabs = [...dlg.querySelectorAll('.am-tab')];
            return {
              bodyOv: document.getElementById('agent-memory-body').scrollWidth - document.getElementById('agent-memory-body').clientWidth,
              tabOv: bar.scrollWidth - bar.clientWidth,
              minTabH: Math.min(...tabs.map(t => t.getBoundingClientRect().height)),
              tabCount: tabs.length,
            };
          })()""")
          self.assertLessEqual(metrics['bodyOv'], 1, metrics)
          self.assertLessEqual(metrics['tabOv'], 1, metrics)
          self.assertEqual(metrics['tabCount'], 3, metrics)
          self.assertGreaterEqual(metrics['minTabH'], 44, metrics)
          _shot(c, shot_name)
        self._clean_console(c)
        c.close()

  def test_cr_regressions_stale_confirm_drafts_interrupted_reopen_and_escape_focus(self):
    owner = self.board.owner
    created = owner.call('POST', '/api/v1/skills', {
      'scope': 'org',
      'slug': 'cr-active-skill',
      'title': 'CR Active Skill',
      'when_to_use': 'Before shipping changes',
      'body': 'Initial active body v1.',
    })['skill']
    sid = created['id']
    arch = owner.call('POST', '/api/v1/skills', {
      'scope': 'org',
      'slug': 'cr-archived-skill',
      'title': 'CR Archived Skill',
      'when_to_use': 'Historical playbook',
      'body': 'Archived body text.',
    })['skill']
    owner.call('POST', f'/api/v1/skills/{arch["id"]}/archive', {'expected_version': arch['version']})

    c = self._browser(1440, 900, 'light', '/')
    self.board_signin(c, 'owner', guest=False)
    c.eval("lazyOpenOrgMemory(); true")
    c.wait_for("$('org-memory-dialog').open && !!document.querySelector('#org-memory-dialog .nb-layer-tab[data-layer=\"skills\"]')", timeout=8)
    self._click_layer(c, '#org-memory-dialog', 'skills')
    c.wait_for(f"!!document.querySelector('#org-memory-dialog .skill-card[data-skill-id=\"{sid}\"]')", timeout=6)

    # 4. Escape focus restoration from Delete confirm and card collapse (not BODY).
    self.board_click(c, f'#org-memory-dialog .skill-card[data-skill-id="{sid}"] .skill-card-head')
    c.wait_for(f"!!document.querySelector('#org-memory-dialog .skill-card[data-skill-id=\"{sid}\"] .skill-act-delete')", timeout=6)
    self.board_click(c, f'#org-memory-dialog .skill-card[data-skill-id="{sid}"] .skill-act-delete')
    c.wait_for(f"!!document.querySelector('#org-memory-dialog .skill-card[data-skill-id=\"{sid}\"] .skill-confirm-yes')", timeout=4)
    self._escape(c)
    c.wait_for(f"!document.querySelector('#org-memory-dialog .skill-card[data-skill-id=\"{sid}\"] .skill-confirm-yes')", timeout=4)
    self.assertTrue(c.eval(f"$('org-memory-dialog').open && document.activeElement.isConnected && document.activeElement.classList.contains('skill-act-delete') && document.activeElement.closest('.skill-card')?.dataset.skillId === '{sid}'"))
    self._escape(c)
    c.wait_for(f"!document.querySelector('#org-memory-dialog .skill-card[data-skill-id=\"{sid}\"].is-open')", timeout=4)
    self.assertTrue(c.eval(f"$('org-memory-dialog').open && document.activeElement.isConnected && document.activeElement.classList.contains('skill-card-head') && document.activeElement.closest('.skill-card')?.dataset.skillId === '{sid}'"))

    # 1. P1 Stale Delete confirmation invalidated when skill updates to v2 externally.
    self.board_click(c, f'#org-memory-dialog .skill-card[data-skill-id="{sid}"] .skill-card-head')
    c.wait_for(f"!!document.querySelector('#org-memory-dialog .skill-card[data-skill-id=\"{sid}\"] .skill-act-delete')", timeout=6)
    self.board_click(c, f'#org-memory-dialog .skill-card[data-skill-id="{sid}"] .skill-act-delete')
    c.wait_for(f"!!document.querySelector('#org-memory-dialog .skill-card[data-skill-id=\"{sid}\"] .skill-confirm-yes')", timeout=4)
    owner.call('PATCH', f'/api/v1/skills/{sid}', {'expected_version': 1, 'body': 'External v2 body.'})
    c.wait_for(f"!document.querySelector('#org-memory-dialog .skill-card[data-skill-id=\"{sid}\"] .skill-confirm-yes') && document.querySelector('#org-memory-dialog .skill-card[data-skill-id=\"{sid}\"] .skill-ver')?.textContent === 'v2'", timeout=8)
    self.assertEqual(owner.call('GET', f'/api/v1/skills/{sid}')['skill']['version'], 2)

    # 2. P2 Unsaved draft loss: double + New skill & Edit during dirty draft preserve draft; + New skill blocked during in-flight PATCH.
    self.board_click(c, '#org-memory-dialog .skill-new-btn')
    c.wait_for("!!document.querySelector('#org-memory-dialog .skill-form')", timeout=4)
    self._set_input(c, '#org-memory-dialog .skill-in-title', 'First Draft')
    self.board_click(c, '#org-memory-dialog .skill-new-btn')
    self.assertEqual(c.eval("document.querySelector('#org-memory-dialog .skill-in-title')?.value"), 'First Draft')
    self.board_click(c, f'#org-memory-dialog .skill-card[data-skill-id="{sid}"] .skill-act-edit')
    self.assertEqual(c.eval("document.querySelector('#org-memory-dialog .skill-in-title')?.value"), 'First Draft')
    self.assertFalse(c.eval("document.querySelector('#org-memory-dialog .skill-form-notice')?.hidden"))
    self.assertTrue(c.eval("window.LyraMemoryNotebook.hasUnsavedDrafts()"))
    self._escape(c)
    c.wait_for("!document.querySelector('#org-memory-dialog .skill-form')", timeout=4)

    c.eval(f"""(() => {{
      window.__origFetch = window.fetch.bind(window);
      window.__holdPatch = true;
      window.fetch = (input, init) => {{
        const url = typeof input === 'string' ? input : (input && input.url) || '';
        const method = ((init && init.method) || 'GET').toUpperCase();
        if (window.__holdPatch && method === 'PATCH' && url.includes('/api/v1/skills/{sid}')) {{
          window.__holdPatch = false;
          return new Promise((resolve, reject) => {{
            window.__releasePatch = () => window.__origFetch(input, init).then(resolve, reject);
          }});
        }}
        return window.__origFetch(input, init);
      }};
    }})()""")
    self.board_click(c, f'#org-memory-dialog .skill-card[data-skill-id="{sid}"] .skill-act-edit')
    c.wait_for("!!document.querySelector('#org-memory-dialog .skill-form')", timeout=4)
    self._set_input(c, '#org-memory-dialog .skill-in-title', 'Edit Before Delayed Save')
    self.board_click(c, '#org-memory-dialog .skill-save-btn')
    c.wait_for("typeof window.__releasePatch === 'function'", timeout=6)
    self.board_click(c, '#org-memory-dialog .skill-new-btn')
    self.assertEqual(c.eval("document.querySelector('#org-memory-dialog .skill-in-title')?.value"), 'Edit Before Delayed Save')
    self.assertFalse(c.eval("document.querySelector('#org-memory-dialog .skill-form-notice')?.hidden"))
    self.assertTrue(c.eval("window.LyraMemoryNotebook.hasUnsavedDrafts()"))
    c.eval("window.__releasePatch(); delete window.__releasePatch; true")
    c.wait_for("!document.querySelector('#org-memory-dialog .skill-form') && document.querySelector('#org-memory-dialog .skill-card[data-skill-id=\"" + str(sid) + "\"] .skill-ver')?.textContent === 'v3'", timeout=8)
    self.assertFalse(c.eval("window.LyraMemoryNotebook.hasUnsavedDrafts()"))

    # 3. P2 Interrupted detail fetch, interrupted Archived fetch, & dialog close/reopen refresh.
    c.eval(f"""(() => {{
      window.__holdDetail = true;
      window.__holdArchived = true;
      window.__abortedDetail = false;
      window.__abortedArchived = false;
      function abortableFetch(init, onAbort) {{
        return new Promise((_resolve, reject) => {{
          const sig = init && init.signal;
          const fail = () => {{
            onAbort();
            reject(new DOMException('Aborted', 'AbortError'));
          }};
          if (sig && sig.aborted) {{ fail(); return; }}
          if (sig) sig.addEventListener('abort', fail, {{ once: true }});
        }});
      }}
      window.fetch = (input, init) => {{
        const url = typeof input === 'string' ? input : (input && input.url) || '';
        const method = ((init && init.method) || 'GET').toUpperCase();
        if (window.__holdDetail && method === 'GET' && /\\/api\\/v1\\/skills\\/{sid}$/.test(url.split('?')[0])) {{
          window.__holdDetail = false;
          return abortableFetch(init, () => {{ window.__abortedDetail = true; }});
        }}
        if (window.__holdArchived && method === 'GET' && url.includes('/api/v1/skills?') && url.includes('status=archived')) {{
          window.__holdArchived = false;
          return abortableFetch(init, () => {{ window.__abortedArchived = true; }});
        }}
        return window.__origFetch(input, init);
      }};
    }})()""")
    # Force an uncached expanded card detail fetch via external PATCH + SSE collapse/reopen or collapse then bump.
    self.board_click(c, f'#org-memory-dialog .skill-card[data-skill-id="{sid}"] .skill-card-head')
    c.wait_for(f"!document.querySelector('#org-memory-dialog .skill-card[data-skill-id=\"{sid}\"].is-open')", timeout=4)
    owner.call('PATCH', f'/api/v1/skills/{sid}', {'expected_version': 3, 'body': 'Body v4 for interrupted detail.'})
    c.wait_for(f"document.querySelector('#org-memory-dialog .skill-card[data-skill-id=\"{sid}\"] .skill-ver')?.textContent === 'v4'", timeout=8)
    self.board_click(c, f'#org-memory-dialog .skill-card[data-skill-id="{sid}"] .skill-card-head')
    c.wait_for(f"!!document.querySelector('#org-memory-dialog .skill-card[data-skill-id=\"{sid}\"] .skill-detail-loading')", timeout=4)
    self._click_layer(c, '#org-memory-dialog', 'memory')
    c.wait_for("window.__abortedDetail === true", timeout=4)
    self._click_layer(c, '#org-memory-dialog', 'skills')
    c.wait_for(f"(document.querySelector('#org-memory-dialog .skill-card[data-skill-id=\"{sid}\"] .skill-body')?.textContent || '').includes('Body v4 for interrupted detail.')", timeout=8)

    self.board_click(c, '#org-memory-dialog .skill-status-tab[data-status="archived"]')
    self.assertEqual(c.eval("document.querySelectorAll('#org-memory-dialog .skill-card').length"), 0)
    self._click_layer(c, '#org-memory-dialog', 'memory')
    c.wait_for("window.__abortedArchived === true", timeout=4)
    self._click_layer(c, '#org-memory-dialog', 'skills')
    c.wait_for("!!document.querySelector('#org-memory-dialog .skill-card[data-skill-slug=\"cr-archived-skill\"]')", timeout=8)
    self.assertIsNone(c.eval(f"document.querySelector('#org-memory-dialog .skill-card[data-skill-id=\"{sid}\"]')"))

    c.eval("window.fetch = window.__origFetch; true")
    self.board_click(c, '#org-memory-dialog .skill-status-tab[data-status="active"]')
    c.wait_for(f"!!document.querySelector('#org-memory-dialog .skill-card[data-skill-id=\"{sid}\"]')", timeout=8)
    self.board_click(c, f'#org-memory-dialog .skill-card[data-skill-id="{sid}"] .skill-card-head')
    c.wait_for(f"!!document.querySelector('#org-memory-dialog .skill-card[data-skill-id=\"{sid}\"] .skill-body')", timeout=8)

    self.board_click(c, '#org-memory-close')
    c.wait_for("!$('org-memory-dialog').open", timeout=4)
    owner.call('PATCH', f'/api/v1/skills/{sid}', {'expected_version': 4, 'body': 'Reopened fresh body'})
    c.eval("lazyOpenOrgMemory(); true")
    c.wait_for(f"$('org-memory-dialog').open && document.querySelector('#org-memory-dialog .skill-card[data-skill-id=\"{sid}\"] .skill-ver')?.textContent === 'v5' && (document.querySelector('#org-memory-dialog .skill-card[data-skill-id=\"{sid}\"] .skill-body')?.textContent || '').includes('Reopened fresh body')", timeout=8)

    self._clean_console(c)
    c.close()
