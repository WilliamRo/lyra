"""Headless Chromium E2E tests for Task #296 (desktop 1440x900, phone 390x844, light and dark):
- Item 1: Group-chat header Knowledge button (Project & Task chats, hidden for Guests) + lazy resizable
          #project-memory-dialog (curate mode, Memory | Skills session tab persistence, SPQR link swap,
          #members-drawer mutual exclusion, Esc focus restore, phone 390px full width).
- Item 2: Resizable #spend-dialog (persistent .sp-shell across paint()/period switches, 400px desktop floor,
          phone 390px full width).
- Item 3: Chats -> Conversations -> Projects page size raised to 10 (10 on page 1, remainder on page 2).
- Item 4: Desktop non-input hover a/d pagination (innermost-to-outermost walk, 1-page .conv-kids fallthrough,
          2-page .conv-kids inner-boundary no-op, open dialog/popover scoping, input/modifier/menu suppression,
          zero focus stealing + inert Tab, desktop (A)/(D) tips, #help-dialog row).
- Item 5: Compact .member-picker 2-col x 5-row single-line desktop grid + tooltip overflow badges; mobile wrap intact.
- Item 6: Multi-image LyraImgPop gallery + inline citation gallery + instant thumbnail preview, loadSeq race
          guard, full-res (>240x144) dedup, adjacent preload, a/d & ArrowLeft/Right zoom vs pan, Esc focus.
- Item 7: Pool sidebar subscription substring dedup ("SuperGrok Heavy" hides "Grok", distinct "Pro" stays).
- Item 8: Policy hooks Governance relocation (after Storage), compact left-aligned checkboxes, resizable drawer.
- CR regressions: #17925 (async scope isolation, Skills draft A->B->A, sign-out cleanup, <640px, deterministic thumbs)
  and #17929 (sign-out held POST/PATCH draft suppression, late Skill save draftToken identity).
"""

import base64
import json
import os
from pathlib import Path
import sys
import time
import unittest
from unittest import mock

TESTS_DIR = Path(__file__).resolve().parent
SERVER_PKG_DIR = TESTS_DIR.parent
JS = TESTS_DIR / 'js'
for _p in (str(SERVER_PKG_DIR), str(TESTS_DIR), str(JS)):
  if _p not in sys.path:
    sys.path.insert(0, _p)

from cdp import CHROME_REQUIRED, Chrome, find_chrome  # noqa: E402
from lyra_server import attachments as lyra_attachments  # noqa: E402
import qa_shots  # noqa: E402
from qa_board import PASSWORD, Http, QAProxy, SeededBoard, png_bytes  # noqa: E402
import test_board_e2e as tbe  # noqa: E402

SHOTS = os.environ.get('LYRA_QA_SHOTS')


def _key(chrome, key, code, vk, modifiers=0, text=''):
  k = {'key': key, 'code': code, 'windowsVirtualKeyCode': vk, 'nativeVirtualKeyCode': vk, 'modifiers': modifiers}
  if text:
    k['text'] = text
    k['unmodifiedText'] = text
  chrome.send('Input.dispatchKeyEvent', dict(k, type='rawKeyDown'))
  if text:
    chrome.send('Input.dispatchKeyEvent', dict(k, type='char'))
  chrome.send('Input.dispatchKeyEvent', dict(k, type='keyUp'))


def _theme(chrome, theme):
  chrome.send('Emulation.setEmulatedMedia', {'features': [
    {'name': 'prefers-color-scheme', 'value': theme},
    {'name': 'prefers-reduced-motion', 'value': 'reduce'},
  ]})
  chrome.wait_for(f"effectiveTheme() === '{theme}'", timeout=5)


def _shot(chrome, name):
  if SHOTS:
    os.makedirs(SHOTS, exist_ok=True)
    time.sleep(0.25)
    chrome.screenshot(os.path.join(SHOTS, name + '.png'))


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task296E2ETests(unittest.TestCase):
  board_click = tbe.WiredBoardTests.board_click
  board_point = staticmethod(tbe.WiredBoardTests.board_point)
  board_key = staticmethod(tbe.WiredBoardTests.board_key)
  guest_browser = tbe.WiredBoardTests.guest_browser

  @classmethod
  def setUpClass(cls):
    if not find_chrome():
      raise RuntimeError(CHROME_REQUIRED)

  def setUp(self):
    self.board = SeededBoard()
    self.addCleanup(self.board.close)
    self.board.seed()
    self.proxy = QAProxy(self.board)
    self.addCleanup(self.proxy.close)

  def _page(self, width, height, theme='light'):
    c = Chrome().open_page(width, height, mobile=width < 960)
    self.addCleanup(c.close)
    qa_shots._start(c, self.proxy.base)
    _theme(c, theme)
    c.wait_for("document.querySelector('.topbar .brand')?.dataset.live === 'on'", timeout=10)
    return c

  def _move(self, chrome, x, y):
    chrome.send('Input.dispatchMouseEvent', {'type': 'mouseMoved', 'x': x, 'y': y})

  def _hover_el(self, chrome, sel):
    x, y = self.board_point(chrome, sel)
    self._move(chrome, x, y)
    return x, y

  def _drag_handle(self, chrome, sel, dx):
    x0, y0 = self.board_point(chrome, sel)
    chrome.send('Input.dispatchMouseEvent', {'type': 'mousePressed', 'x': x0, 'y': y0, 'button': 'left', 'buttons': 1, 'clickCount': 1})
    for step in range(1, 7):
      nx = x0 + dx * step / 6
      chrome.send('Input.dispatchMouseEvent', {'type': 'mouseMoved', 'x': nx, 'y': y0, 'button': 'left', 'buttons': 1})
    chrome.send('Input.dispatchMouseEvent', {'type': 'mouseReleased', 'x': x0 + dx - 3, 'y': y0, 'button': 'left', 'buttons': 0, 'clickCount': 1})

  # --- Item 1: Group-chat Knowledge drawer -----------------------------------------------------------------------

  def test_item1_group_knowledge_drawer_lifecycle_and_guest_isolation(self):
    owner = self.board.owner
    p1 = owner.call('POST', '/api/v1/projects', {
      'name': 'Atlas Release', 'description': 'Batch verification board',
      'member_ids': [self.board.ids['dario'], self.board.ids['claude']],
    })['project']
    p2 = owner.call('POST', '/api/v1/projects', {
      'name': 'Core Runtime', 'description': 'Secondary workspace',
      'member_ids': [self.board.ids['dario']],
    })['project']
    t1 = owner.call('POST', f"/api/v1/projects/{p1['id']}/tasks", {
      'title': 'Check drawer transitions', 'assignee_ids': [self.board.ids['claude']],
    })['task']
    owner.call('POST', '/api/v1/memory', {
      'scope': 'project', 'project_id': p1['id'], 'body': 'Keep static bundle gzip under 358400 B.',
    })
    owner.call('POST', '/api/v1/memory', {
      'scope': 'project', 'project_id': p2['id'], 'body': 'Keep schema immutable in Tier 0.',
    })
    owner.call('POST', '/api/v1/skills', {
      'scope': 'project', 'project_id': p1['id'], 'slug': 'verify-bundle',
      'title': 'Bundle verification checklist', 'when_to_use': 'Before gating static release',
      'body': 'Verify stamp_static_versions and cold gzip budget.',
    })
    owner.call('POST', '/api/v1/skills', {
      'scope': 'project', 'project_id': p2['id'], 'slug': 'runtime-smoke',
      'title': 'Runtime smoke suite', 'when_to_use': 'After config changes',
      'body': 'Run server unit checks.',
    })
    owner.call('POST', '/api/v1/memory', {
      'scope': 'org', 'body': 'SPQR rule: never ship unreviewed static deltas.',
    })

    c = self._page(1440, 900, 'light')
    c.eval("localStorage.removeItem('lyra_drawer_width_px'); document.documentElement.style.removeProperty('--drawer-width');")

    # Lazy host must not exist in DOM before first click.
    self.assertFalse(c.eval("!!document.getElementById('project-memory-dialog')"))

    # Open Task chat first (must resolve parent Project "Atlas Release") and inspect header order.
    c.eval(f"openConv({t1['conversation_id']}, {{ user: true }})")
    c.wait_for(f"S.conv?.id === {t1['conversation_id']} && !!document.querySelector('#conv-header [data-act=\"project-knowledge\"]')", timeout=8)
    hdr = c.eval("""(() => {
      const head = document.getElementById('conv-header');
      const btns = [...head.querySelectorAll('button')].filter(b => b.getClientRects().length).map(b => b.dataset.act || b.className);
      const book = head.querySelector('[data-act="project-knowledge"]');
      return {
        order: btns,
        label: book.getAttribute('aria-label'),
        tip: book.dataset.tip,
        popup: book.getAttribute('aria-haspopup'),
        expanded: book.getAttribute('aria-expanded'),
        disabled: book.disabled,
        hasSvg: !!book.querySelector('svg'),
        overflow: head.scrollWidth - head.clientWidth,
      };
    })()""")
    self.assertEqual(hdr['label'], 'Project knowledge')
    self.assertEqual(hdr['tip'], 'Project knowledge')
    self.assertEqual(hdr['popup'], 'dialog')
    self.assertEqual(hdr['expanded'], 'false')
    self.assertFalse(hdr['disabled'])
    self.assertTrue(hdr['hasSvg'])
    self.assertLessEqual(hdr['overflow'], 1)
    # Book icon sits directly left of Search and to the right of the members pill.
    book_i = hdr['order'].index('project-knowledge')
    self.assertEqual(hdr['order'][book_i + 1], 'icon-btn conv-search-btn')

    # Click Knowledge book -> opens lazy #project-memory-dialog in curate mode.
    self.board_click(c, '#conv-header [data-act="project-knowledge"]')
    c.wait_for("document.getElementById('project-memory-dialog')?.open && !!document.querySelector('#project-memory-drawer-list li')", timeout=8)
    info = c.eval("""(() => {
      const d = document.getElementById('project-memory-dialog');
      const bk = document.querySelector('#conv-header [data-act="project-knowledge"]');
      const bar = d.querySelector('.nb-layer-bar');
      const head = d.querySelector('.nb-head');
      const right = d.querySelector('.nb-head-right');
      const usage = d.querySelector('.proj-mem-usage');
      const track = usage.querySelector('.track');
      const add = d.querySelector('.nb-add-btn');
      const foot = d.querySelector('.pk-spqr-foot');
      const link = d.querySelector('.pk-spqr-link');
      const barCs = getComputedStyle(bar), headCs = getComputedStyle(head), addCs = getComputedStyle(add);
      const addR = add.getBoundingClientRect(), usageR = usage.getBoundingClientRect(), trackR = track.getBoundingClientRect();
      return {
        heading: document.getElementById('project-memory-heading').textContent,
        curateAdd: !!add,
        footer: link?.textContent,
        expanded: bk.getAttribute('aria-expanded'),
        handle: !!d.querySelector('.drawer-resize-handle'),
        tabs: [...d.querySelectorAll('.nb-layer-tab')].map(b => b.textContent.trim()),
        rows: [...d.querySelectorAll('#project-memory-drawer-list li')].map(el => el.textContent),
        barBg: barCs.backgroundColor,
        barBorder: barCs.borderBottomWidth,
        headBg: headCs.backgroundColor,
        headBorder: headCs.borderBottomWidth,
        addBg: addCs.backgroundColor,
        addBorder: addCs.borderTopColor,
        addH: Math.round(addR.height),
        trackW: Math.round(trackR.width),
        trackH: Math.round(trackR.height),
        usageOverflow: usage.scrollWidth - usage.clientWidth,
        singleRow: Math.abs(addR.top - usageR.top) <= 10 && right.scrollWidth <= right.clientWidth + 1,
        footBg: getComputedStyle(foot).backgroundColor,
        linkDeco: getComputedStyle(link).textDecorationLine,
        linkAfter: getComputedStyle(link, '::after').content,
      };
    })()""")
    self.assertEqual(info['heading'], 'Knowledge \u00b7 Atlas Release')
    self.assertTrue(info['curateAdd'])
    self.assertEqual(info['footer'], 'Org-wide rules live in SPQR memory')
    self.assertEqual(info['expanded'], 'true')
    self.assertTrue(info['handle'])
    self.assertIn('Keep static bundle gzip under 358400 B.', ''.join(info['rows']))
    self.assertEqual(info['barBg'], 'rgba(0, 0, 0, 0)')
    self.assertEqual(info['barBorder'], '0px')
    self.assertEqual(info['headBg'], 'rgba(0, 0, 0, 0)')
    self.assertEqual(info['headBorder'], '1px')
    self.assertEqual(info['addBg'], 'rgba(0, 0, 0, 0)')
    self.assertEqual(info['addBorder'], 'rgba(0, 0, 0, 0)')
    self.assertLessEqual(info['addH'], 32)
    self.assertGreaterEqual(info['trackW'], 48)
    self.assertEqual(info['trackH'], 4)
    self.assertLessEqual(info['usageOverflow'], 1)
    self.assertTrue(info['singleRow'])
    self.assertEqual(info['footBg'], 'rgba(0, 0, 0, 0)')
    self.assertIn('underline', info['linkDeco'])
    self.assertIn('\u203a', info['linkAfter'])
    _shot(c, '01-proj-knowledge-1440-light')

    # Curate in-drawer: add a note directly from the drawer.
    self.board_click(c, '#project-memory-dialog .nb-add-btn')
    c.wait_for("!!document.querySelector('#project-memory-dialog .nb-add-form .nb-textarea')", timeout=5)
    c.eval("""(() => {
      const inp = document.querySelector('#project-memory-dialog .nb-add-form .nb-textarea');
      inp.value = 'Added from project knowledge drawer.';
      inp.dispatchEvent(new Event('input', { bubbles: true }));
    })()""")
    self.board_click(c, '#project-memory-dialog .nb-add-form .nb-save')
    c.wait_for("document.getElementById('project-memory-dialog').textContent.includes('Added from project knowledge drawer.')", timeout=8)

    # Switch to Skills tab and confirm session tab persistence across close/reopen AND project switch.
    self.board_click(c, '#project-memory-dialog .nb-layer-tab[data-layer="skills"]')
    c.wait_for("document.getElementById('project-memory-dialog').textContent.includes('Bundle verification checklist')", timeout=8)
    self.board_key(c, 'Escape', 27)
    c.wait_for("!document.getElementById('project-memory-dialog').open"
               " && document.querySelector('#conv-header [data-act=\"project-knowledge\"]')?.getAttribute('aria-expanded') === 'false'", timeout=5)
    self.assertTrue(c.eval("document.activeElement?.matches('#conv-header [data-act=\"project-knowledge\"]')"))

    # Switch to second Project chat -> reopen -> remembers Skills tab and shows p2's skills.
    c.eval(f"openConv({p2['conversation_id']}, {{ user: true }})")
    c.wait_for(f"S.conv?.id === {p2['conversation_id']}", timeout=6)
    self.board_click(c, '#conv-header [data-act="project-knowledge"]')
    c.wait_for("document.getElementById('project-memory-dialog').open && document.getElementById('project-memory-dialog').textContent.includes('Runtime smoke suite')", timeout=8)
    self.assertEqual(c.eval("document.getElementById('project-memory-heading').textContent"), 'Knowledge \u00b7 Core Runtime')

    # Switch back to Memory tab, then verify mutual exclusion with #members-drawer.
    self.board_click(c, '#project-memory-dialog .nb-layer-tab[data-layer="memory"]')
    c.wait_for("document.getElementById('project-memory-dialog').textContent.includes('Keep schema immutable in Tier 0.')", timeout=6)
    c.eval("[...document.querySelectorAll('#conv-header [aria-controls=\"members-drawer\"]')].find(el => el.getClientRects().length).click()")
    c.wait_for("document.getElementById('members-drawer').open && !document.getElementById('project-memory-dialog').open", timeout=6)
    c.eval("document.querySelector('#conv-header [data-act=\"project-knowledge\"]').click()")
    c.wait_for("document.getElementById('project-memory-dialog').open && !document.getElementById('members-drawer').open", timeout=6)

    # Dark desktop shot + footer link swaps cleanly to #org-memory-dialog.
    self.assertTrue(c.eval("!!document.querySelector('#project-memory-dialog .nb-hint')?.hidden"))
    _theme(c, 'dark')
    _shot(c, '02-proj-knowledge-1440-dark')
    self.board_click(c, '#project-memory-dialog .pk-spqr-link')
    c.wait_for("document.getElementById('org-memory-dialog').open && !document.getElementById('project-memory-dialog').open"
               " && document.getElementById('org-memory-dialog').textContent.includes('SPQR rule')", timeout=8)
    self.assertEqual(c.console_problems(), [])

    # Phone 390x844 (Light & Dark): full width drawer & no header overflow.
    cm = self._page(390, 844, 'light')
    cm.eval(f"openConv({p1['conversation_id']}, {{ user: true }})")
    cm.wait_for(f"S.conv?.id === {p1['conversation_id']} && !!document.querySelector('#conv-header [data-act=\"project-knowledge\"]')", timeout=8)
    self.assertLessEqual(cm.eval("document.getElementById('conv-header').scrollWidth - document.getElementById('conv-header').clientWidth"), 1)
    self.board_click(cm, '#conv-header [data-act="project-knowledge"]')
    cm.wait_for("document.getElementById('project-memory-dialog')?.open && !!document.querySelector('#project-memory-drawer-list li')", timeout=8)
    self.assertAlmostEqual(cm.eval("Math.round(document.getElementById('project-memory-dialog').getBoundingClientRect().width)"), 390, delta=2)
    self.assertEqual(cm.eval("getComputedStyle(document.querySelector('#project-memory-dialog .drawer-resize-handle')).display"), 'none')
    self._move(cm, 10, 10)
    mob_pk = cm.eval("""(() => {
      const d = document.getElementById('project-memory-dialog');
      const add = d.querySelector('.nb-add-btn'), right = d.querySelector('.nb-head-right'), usage = d.querySelector('.proj-mem-usage');
      const track = usage.querySelector('.track');
      const foot = d.querySelector('#project-memory-drawer-list .nb-row-foot');
      const meta = foot.querySelector('.nb-meta').getBoundingClientRect();
      const acts = foot.querySelector('.nb-actions').getBoundingClientRect();
      const addR = add.getBoundingClientRect(), usageR = usage.getBoundingClientRect(), trackR = track.getBoundingClientRect();
      const addCs = getComputedStyle(add);
      return {
        addH: Math.round(addR.height),
        addBg: addCs.backgroundColor,
        addBorder: addCs.borderTopColor,
        trackW: Math.round(trackR.width),
        trackH: Math.round(trackR.height),
        usageOverflow: usage.scrollWidth - usage.clientWidth,
        singleRow: addR.left > usageR.left && right.scrollWidth <= right.clientWidth + 1,
        inlineActions: acts.left > meta.left && Math.abs(acts.top - meta.top) <= 8,
      };
    })()""")
    self.assertGreaterEqual(mob_pk['addH'], 44)
    self.assertEqual(mob_pk['addBg'], 'rgba(0, 0, 0, 0)')
    self.assertEqual(mob_pk['addBorder'], 'rgba(0, 0, 0, 0)')
    self.assertGreaterEqual(mob_pk['trackW'], 48)
    self.assertEqual(mob_pk['trackH'], 4)
    self.assertLessEqual(mob_pk['usageOverflow'], 1)
    self.assertTrue(mob_pk['singleRow'])
    self.assertTrue(mob_pk['inlineActions'])
    _shot(cm, '03-proj-knowledge-390-light')
    _theme(cm, 'dark')
    _shot(cm, '04-proj-knowledge-390-dark')
    self.assertEqual(cm.console_problems(), [])

    # Guest isolation: guest sees no Project knowledge trigger and never mounts #project-memory-dialog.
    self.board.seed_guests()
    g_proxy = QAProxy(self.board, browser_auth=True)
    self.addCleanup(g_proxy.close)
    cg = self.guest_browser(g_proxy.base, 1440, 900, 'light')
    cg.eval("document.querySelector('#login-user').value='alice';document.querySelector('#login-pass').value=" + json.dumps(PASSWORD))
    self.board_click(cg, '#login-submit')
    cg.wait_for("document.body?.dataset?.role === 'guest' && !document.querySelector('#main')?.hidden", timeout=8)
    cg.wait_for(f"!!document.querySelector('.conv-row[data-conv-id=\"{self.board.project_conv}\"]')", timeout=10)
    cg.eval(f"openConv({self.board.project_conv}, {{ user: true }})")
    cg.wait_for(f"S.conv?.id === {self.board.project_conv}", timeout=8)
    self.assertFalse(cg.eval("!!document.querySelector('#conv-header [data-act=\"project-knowledge\"]')"))
    self.assertFalse(cg.eval("!!document.getElementById('project-memory-dialog')"))
    self.assertEqual([e for e in cg.console_problems() if not tbe.expected_login_401(e)], [])

  # --- Item 2: Resizable #spend-dialog ---------------------------------------------------------------------------

  def test_item2_spend_dialog_resize_floor_and_period_survival(self):
    b = self.board
    inv = b.owner.call('POST', '/api/v1/admin/invites', {'display_name': 'Atlas', 'handle': 'atlas'})
    a = Http(b.base)
    j = a.call('POST', '/api/v1/join', {
      'invite_code': inv['code'], 'client_key': 'qa-atlas-key-296', 'handle': 'atlas', 'host': 'studio',
      'provider': 'anthropic', 'runtime': 'claude', 'connector': 'legatus', 'address': 'anthropic://studio/atlas',
      'modes': ['queue', 'jump'], 'capabilities': {'images': True},
    })
    a.token, a.pid = j['token'], j['principal']['id']
    a.call('POST', '/api/v1/checkin', {
      'instance_id': 'qa-atlas', 'modes': ['queue', 'jump'], 'connector': 'legatus', 'runtime': 'claude',
      'billing_mode': 'api', 'api_account': {'provider': 'anthropic', 'key': 'a' * 32},
      'capabilities': {'images': True, 'usage_ledger': True}, 'status': {'model': 'Sonnet 5.5', 'busy': False},
      'host_metrics': {},
    })
    a.call('POST', '/api/v1/usage/turns', {'rows': [{
      'turn_id': 't296-1', 'line_no': 0, 'model': 'claude-sonnet-5-5',
      'finished_at': time.time() - 60, 'input_tokens': 1_000_000, 'output_tokens': 50_000,
    }]})
    pools = [p for p in b.owner.call('GET', '/api/v1/board')['pools'] if p.get('pool_kind') == 'api']
    pa = pools[0]['id']

    c = self._page(1440, 900, 'dark')
    c.eval("localStorage.setItem('lyra_drawer_width_px', '320'); document.documentElement.style.setProperty('--drawer-width', '320px');")
    c.eval("document.querySelector('.seg-btn[data-group=\"provider\"]').click()")
    c.wait_for(f"!!document.querySelector('.pool-card[data-pool-id=\"{pa}\"] .spend')", timeout=8)
    self.board_click(c, f'.pool-card[data-pool-id="{pa}"]')
    c.wait_for("document.getElementById('spend-dialog')?.open && !!document.querySelector('#spend-dialog .sp-tiles')", timeout=8)

    # 320px shared width obeys 400px floor on desktop; handle lives outside .sp-shell.
    floor_w = c.eval("Math.round(document.getElementById('spend-dialog').getBoundingClientRect().width)")
    self.assertGreaterEqual(floor_w, 400)
    self.assertEqual(c.eval("document.querySelectorAll('#spend-dialog > .drawer-resize-handle').length"), 1)
    self.assertTrue(c.eval("!!document.querySelector('#spend-dialog > .sp-shell')"))

    # Drag wider -> persists across period switches (paint())!
    self._drag_handle(c, '#spend-dialog .drawer-resize-handle', -180)
    c.wait_for("Math.round(document.getElementById('spend-dialog').getBoundingClientRect().width) >= 540", timeout=5)
    wide_w = c.eval("Math.round(document.getElementById('spend-dialog').getBoundingClientRect().width)")
    _shot(c, '05-spend-resize-1440-dark')

    self.board_click(c, '#spend-dialog .sp-tab[data-period="7d"]')
    c.wait_for("document.querySelector('#spend-dialog .sp-tab.is-active')?.dataset.period === '7d' && !!document.querySelector('#spend-dialog .sp-tiles')", timeout=6)
    self.assertEqual(c.eval("document.querySelectorAll('#spend-dialog > .drawer-resize-handle').length"), 1)
    self.assertAlmostEqual(c.eval("Math.round(document.getElementById('spend-dialog').getBoundingClientRect().width)"), wide_w, delta=2)
    self.assertEqual(c.console_problems(), [])

    # Phone 390x844: stays full width (390px) even with wide persisted drawer width.
    cm = self._page(390, 844, 'light')
    cm.eval("localStorage.setItem('lyra_drawer_width_px', '580'); document.documentElement.style.setProperty('--drawer-width', '580px');")
    self.board_click(cm, '.tab[data-tab="agents"]')
    cm.wait_for("currentTab() === 'agents'", timeout=5)
    cm.eval("document.querySelector('.seg-btn[data-group=\"provider\"]').click()")
    cm.wait_for(f"!!document.querySelector('.pool-card[data-pool-id=\"{pa}\"] .spend')", timeout=8)
    self.board_click(cm, f'.pool-card[data-pool-id="{pa}"]')
    cm.wait_for("document.getElementById('spend-dialog')?.open && !!document.querySelector('#spend-dialog .sp-tiles')", timeout=8)
    self.assertAlmostEqual(cm.eval("Math.round(document.getElementById('spend-dialog').getBoundingClientRect().width)"), 390, delta=2)
    self.assertEqual(cm.eval("getComputedStyle(document.querySelector('#spend-dialog .drawer-resize-handle')).display"), 'none')
    _shot(cm, '06-spend-resize-390-light')
    self.assertEqual(cm.console_problems(), [])

  # --- Items 3 & 4: 10-per-page Projects + Desktop Hover a/d Pagination + Help Row ------------------------------

  def test_item3_and_4_projects_ten_per_page_and_hover_ad_pagination(self):
    owner = self.board.owner
    existing = len(owner.call('GET', '/api/v1/projects')['projects'])
    need = max(2, 12 - existing)
    projs = []
    for i in range(1, need + 1):
      p = owner.call('POST', '/api/v1/projects', {
        'name': f'Batch Proj {i:02d}', 'member_ids': [self.board.ids['dario']],
      })['project']
      projs.append(p)
    # Give the newest project 7 tasks (2 task pages at TASKS_SHOWN=4 -> triggers nested .conv-kids 2-page check)
    # and the second-newest project 2 tasks (1 task page -> triggers .conv-kids 1-page fallthrough!).
    p_nested = projs[-1]
    p_flat = projs[-2]
    for k in range(1, 8):
      owner.call('POST', f"/api/v1/projects/{p_nested['id']}/tasks", {
        'title': f'Nested Task {k}', 'assignee_ids': [self.board.ids['dario']],
      })
    for k in range(1, 3):
      owner.call('POST', f"/api/v1/projects/{p_flat['id']}/tasks", {
        'title': f'Single Task {k}', 'assignee_ids': [self.board.ids['dario']],
      })

    c = self._page(1440, 900, 'light')
    # Switch to Chats -> Conversations -> Projects tab and expand our two projects.
    c.eval(f"""(() => {{
      setConvTab('group');
      S.view.expandedProjectIds = [...new Set([...(S.view.expandedProjectIds || []), {p_nested['id']}, {p_flat['id']}])];
      renderConvList();
    }})()""")
    c.wait_for("document.querySelectorAll('#conv-group-group > .conv-row').length === 10", timeout=8)
    grp_meta = c.eval("""(() => {
      const grp = document.querySelector('.conv-group[data-group="group"]');
      const [prev, next] = grp.querySelectorAll('.conv-group-head .pager-btn');
      return {
        rows: grp.querySelectorAll('#conv-group-group > .conv-row').length,
        pos: grp.querySelector('.conv-group-head .pager-pos').textContent,
        prevTip: prev.dataset.tip, nextTip: next.dataset.tip,
        kidsRows: grp.querySelectorAll('.conv-kids .conv-row').length,
      };
    })()""")
    self.assertEqual(grp_meta['rows'], 10)
    self.assertEqual(grp_meta['pos'], '1/2')
    self.assertEqual(grp_meta['prevTip'], 'Previous page (A)')
    self.assertEqual(grp_meta['nextTip'], 'Next page (D)')

    # Hover a task inside 1-page .conv-kids (p_flat): pressing 'd' falls through to outer Projects pager (1/2 -> 2/2).
    # Leave focus on composer/body or an unrelated button to prove zero focus shift.
    c.eval("document.querySelector('.tab[data-tab=\"chats\"]').focus()")
    self._hover_el(c, f'.conv-kids[data-task-project="{p_flat["id"]}"] .conv-row')
    _key(c, 'd', 'KeyD', 68, text='d')
    c.wait_for("document.querySelector('.conv-group[data-group=\"group\"] > .conv-group-head .pager-pos')?.textContent === '2/2'", timeout=5)
    self.assertEqual(c.eval("document.querySelectorAll('#conv-group-group > .conv-row').length"), 2)
    self.assertTrue(c.eval("document.activeElement?.matches('.tab[data-tab=\"chats\"]')"))

    # Hover outer Projects row -> 'a' returns to 1/2. Show tooltip screenshot on Next page (D).
    self._hover_el(c, '#conv-group-group > .conv-row')
    _key(c, 'a', 'KeyA', 65, text='a')
    c.wait_for("document.querySelector('.conv-group[data-group=\"group\"] > .conv-group-head .pager-pos')?.textContent === '1/2'", timeout=5)

    # Hover inside 2-page .conv-kids (p_nested): 'a' at page 1/2 is a SILENT NO-OP (never leaks to outer!),
    # then 'd' turns ONLY the inner .conv-kids pager to 2/2 while outer remains 1/2.
    nested_sel = f'.conv-kids[data-task-project="{p_nested["id"]}"] .conv-row'
    self._hover_el(c, nested_sel)
    _key(c, 'a', 'KeyA', 65, text='a')
    time.sleep(0.15)
    self.assertEqual(c.eval(f"document.querySelector('.conv-kids[data-task-project=\"{p_nested['id']}\"] .pager-pos').textContent"), '1/2')
    self.assertEqual(c.eval("document.querySelector('.conv-group[data-group=\"group\"] > .conv-group-head .pager-pos').textContent"), '1/2')
    _key(c, 'd', 'KeyD', 68, text='d')
    c.wait_for(f"document.querySelector('.conv-kids[data-task-project=\"{p_nested['id']}\"] .pager-pos')?.textContent === '2/2'", timeout=5)
    self.assertEqual(c.eval("document.querySelector('.conv-group[data-group=\"group\"] > .conv-group-head .pager-pos').textContent"), '1/2')

    # Capture Projects 10-per-page with Next button tip visible.
    self._hover_el(c, '.conv-group[data-group="group"] > .conv-group-head .pager-btn[data-pager-dir="next"]')
    c.wait_for("!document.getElementById('lyra-tip')?.hidden && document.getElementById('lyra-tip')?.textContent === 'Next page (D)'", timeout=4)
    _shot(c, '07-projects-pager-1440-light')

    # Suppression checks: open a writable chat first so #compose-body is visible & focusable.
    c.eval(f"openConv({p_nested['conversation_id']}, {{ user: true }})")
    c.wait_for(f"S.conv?.id === {p_nested['conversation_id']} && !!document.getElementById('compose-body')?.getClientRects().length", timeout=6)
    c.eval("document.getElementById('compose-body').focus()")
    self._hover_el(c, '#conv-group-group > .conv-row')
    _key(c, 'd', 'KeyD', 68, text='d')
    time.sleep(0.15)
    self.assertEqual(c.eval("document.querySelector('.conv-group[data-group=\"group\"] > .conv-group-head .pager-pos').textContent"), '1/2')
    self.assertEqual(c.eval("document.getElementById('compose-body').value"), 'd')
    c.eval("document.getElementById('compose-body').value = ''; document.activeElement.blur();")

    # Ctrl+D modifier must not trigger hover paging.
    _key(c, 'd', 'KeyD', 68, modifiers=2)
    time.sleep(0.1)
    self.assertEqual(c.eval("document.querySelector('.conv-group[data-group=\"group\"] > .conv-group-head .pager-pos').textContent"), '1/2')

    # Open #conv-menu -> background hover 'd' must be blocked.
    self.board_click(c, '#conv-group-group > .conv-row', button='right')
    c.wait_for("!document.getElementById('conv-menu').hidden", timeout=4)
    pt = c.eval("(() => { const r = document.querySelector('#conv-group-group > .conv-row:last-of-type').getBoundingClientRect(); return [r.left + r.width / 2, r.top + r.height / 2]; })()")
    self._move(c, pt[0], pt[1])
    _key(c, 'd', 'KeyD', 68, text='d')
    time.sleep(0.1)
    self.assertEqual(c.eval("document.querySelector('.conv-group[data-group=\"group\"] > .conv-group-head .pager-pos').textContent"), '1/2')
    self.board_key(c, 'Escape', 27)
    c.wait_for("document.getElementById('conv-menu').hidden", timeout=4)

    # ListPager (Projects tab list) + open dialog (#members-drawer) also page under hover a/d without moving focus.
    self.board_click(c, '.tab[data-tab="projects"]')
    c.wait_for("currentTab() === 'projects' && document.querySelectorAll('.proj-list .proj-card').length === 10", timeout=8)
    self.assertEqual(c.eval("document.querySelector('[data-pager-scope=\"projects-list\"] .list-pager-range').textContent"), '1\u201310 of 12')
    c.eval("document.querySelector('.tab[data-tab=\"projects\"]').focus()")
    self._hover_el(c, '.proj-list .proj-card')
    _key(c, 'd', 'KeyD', 68, text='d')
    c.wait_for("document.querySelectorAll('.proj-list .proj-card').length === 2", timeout=5)
    self.assertTrue(c.eval("document.activeElement?.matches('.tab[data-tab=\"projects\"]')"))

    # #help-dialog lists A / D shortcut clearly (dark desktop screenshot).
    _theme(c, 'dark')
    _key(c, '?', 'Slash', 191, modifiers=8, text='?')
    c.wait_for("document.getElementById('help-dialog').open", timeout=5)
    self.assertIn('Previous or next page of the list under the pointer', c.eval("document.getElementById('help-dialog').textContent"))
    _shot(c, '08-help-shortcuts-1440-dark')
    self.assertEqual(c.console_problems(), [])

  # --- Item 5: Compact .member-picker ----------------------------------------------------------------------------

  def test_item5_compact_member_picker_desktop_and_mobile(self):
    # Ensure >= 10 candidate agents exist (add 4 more to SeededBoard's 8 agents -> 12 total).
    for idx in range(1, 5):
      self.board.join(f'extra{idx}', f'Worker {idx} Long Display Name', 'studio-linux', 'openai',
                      status={'model': 'GPT-5', 'busy': False})
      if idx <= 2:
        self.board.agents[f'extra{idx}'].call('POST', '/api/v1/messages', {
          'to': 'owner', 'body': 'queued load',
        })

    c = self._page(1440, 900, 'light')
    self.board_click(c, '.tab[data-tab="projects"]')
    c.wait_for("currentTab() === 'projects' && !!document.querySelector('.proj-toolbar .add-btn')", timeout=6)
    self.board_click(c, '.proj-toolbar .add-btn')
    c.wait_for("document.getElementById('project-dialog').open && document.querySelectorAll('#pf-members .member-grid .pick').length === 10", timeout=8)
    stats = c.eval("""(() => {
      const strip = document.querySelector('#pf-members .member-strip');
      const grid = document.querySelector('#pf-members .member-grid');
      const picks = [...grid.querySelectorAll('.pick')];
      const xs = new Set(picks.map(p => Math.round(p.getBoundingClientRect().left)));
      const heights = picks.map(p => Math.round(p.getBoundingClientRect().height));
      const visPills = picks.map(p => [...p.querySelectorAll('.load-pill')].filter(el => getComputedStyle(el).display !== 'none').length);
      const pillTexts = picks.flatMap(p => [...p.querySelectorAll('.load-pill')].map(el => el.textContent.trim()));
      return {
        count: picks.length,
        cols: xs.size,
        maxH: getComputedStyle(grid).maxHeight,
        clipped: grid.scrollHeight > grid.clientHeight + 2,
        maxPickH: Math.max(...heights),
        visPills,
        pillTexts,
        stripCount: strip.children.length,
        stripBefore: getComputedStyle(strip, '::before').content,
        tips: picks.map(p => p.dataset.tip || ''),
      };
    })()""")
    self.assertEqual(stats['count'], 10)
    self.assertEqual(stats['cols'], 2)
    self.assertEqual(stats['maxH'], 'none')
    self.assertFalse(stats['clipped'])
    self.assertLessEqual(stats['maxPickH'], 44)
    self.assertTrue(all(v <= 1 for v in stats['visPills']))
    self.assertNotIn('needs_input', stats['pillTexts'])
    self.assertIn('needs input', stats['pillTexts'])
    self.assertEqual(stats['stripCount'], 0)
    self.assertEqual(stats['stripBefore'], '"No one selected"')
    self.assertTrue(any('(@' in t for t in stats['tips']))
    _shot(c, '09-member-picker-1440-light')
    self.assertEqual(c.console_problems(), [])

    # Mobile 390x844 (dark): preserves wrappable badges, visible secondary pills, >=34px targets and zero overflow.
    cm = self._page(390, 844, 'dark')
    self.board_click(cm, '.tab[data-tab="projects"]')
    cm.wait_for("currentTab() === 'projects' && !!document.querySelector('.proj-toolbar .add-btn')", timeout=6)
    self.board_click(cm, '.proj-toolbar .add-btn')
    cm.wait_for("document.getElementById('project-dialog').open && document.querySelectorAll('#pf-members .member-grid .pick').length === 10", timeout=8)
    mob = cm.eval("""(() => {
      const grid = document.querySelector('#pf-members .member-grid');
      const picks = [...grid.querySelectorAll('.pick')];
      const maxPills = Math.max(...picks.map(p => [...p.querySelectorAll('.load-pill')].filter(el => getComputedStyle(el).display !== 'none').length));
      const minH = Math.min(...picks.map(p => Math.round(p.getBoundingClientRect().height)));
      return {
        maxPills, minH,
        overflow: document.getElementById('project-dialog').scrollWidth - document.getElementById('project-dialog').clientWidth,
      };
    })()""")
    self.assertGreaterEqual(mob['maxPills'], 2)
    self.assertGreaterEqual(mob['minH'], 34)
    self.assertLessEqual(mob['overflow'], 1)
    _shot(cm, '10-member-picker-390-dark')
    self.assertEqual(cm.console_problems(), [])

  # --- Item 6: Multi-image gallery + instant preview, loadSeq, dedup & preload ----------------------------------

  def test_item6_imgpop_gallery_preview_loadseq_and_dedup(self):
    dario = self.board.agents['dario']
    small_ids = []
    for i in range(1, 4):
      att = dario.call('POST', '/api/v1/attachments', raw=png_bytes(48, 32),
                       headers={'Content-Type': 'image/png', 'X-Filename': f'chart-{i}.png'})['attachment']
      small_ids.append(att['id'])
    m_small = dario.call('POST', '/api/v1/messages', {
      'to': 'owner',
      'body': f'Gallery set with inline [Attachment #{small_ids[0]}: chart-1.png] citation.',
      'attachment_ids': small_ids,
    })['message']
    dm_cid = m_small['conversation_id']

    c = self._page(1440, 900, 'dark')
    c.eval(f"openConv({dm_cid}, {{ user: true }})")
    sel_small = f'.msg[data-msg-id="{m_small["id"]}"] .image-strip img'
    c.wait_for(f"document.querySelectorAll({json.dumps(sel_small)}).length === 3", timeout=8)
    c.wait_for("!!window.LyraImgPop", timeout=8)

    # Hold the 2nd image viewer fetch to verify immediate thumbnail placeholder + spinner + loadSeq guard!
    release_att2 = self.proxy.qa.hold_next(f'/api/v1/attachments/{small_ids[1]}', query_re=r'^view=1$')

    # Click inline [Attachment #id] citation -> opens gallery at slide 1/3, Esc restores focus to citation chip!
    cite_sel = f'.msg[data-msg-id="{m_small["id"]}"] .md-att-ref[data-att-id="{small_ids[0]}"]'
    self.board_click(c, cite_sel)
    c.wait_for("!!document.querySelector('#imgpop-dialog[open]') && !!document.querySelector('.lyra-imgpop-img').naturalWidth", timeout=8)
    st1 = c.eval("""(() => ({
      pos: document.querySelector('#imgpop-dialog .lyra-imgpop-pos').textContent,
      prevDis: document.querySelector('#imgpop-dialog .is-prev').disabled,
      nextDis: document.querySelector('#imgpop-dialog .is-next').disabled,
      href: document.querySelector('#imgpop-dialog a.lyra-imgpop-btn').getAttribute('href'),
    }))()""")
    self.assertEqual(st1['pos'], '1 / 3')
    self.assertTrue(st1['prevDis'])
    self.assertFalse(st1['nextDis'])
    self.assertEqual(st1['href'], f'/api/v1/attachments/{small_ids[0]}')
    _key(c, 'Escape', 'Escape', 27)
    c.wait_for("!document.getElementById('imgpop-dialog').open", timeout=5)
    self.assertEqual(int(c.eval("document.activeElement?.dataset?.attId || 0")), small_ids[0])

    # Open slide 1 from strip -> step to held slide 2 -> preview shows immediately -> release late OR step to 3!
    self.board_click(c, f'{sel_small}[data-attachment-id="{small_ids[0]}"]')
    c.wait_for("!!document.querySelector('#imgpop-dialog[open]') && !document.querySelector('.lyra-imgpop-viewport').classList.contains('is-loading')", timeout=8)

    # Step 1 -> 2 (held!).
    self.board_click(c, '#imgpop-dialog .lyra-imgpop-nav.is-next')
    c.wait_for("document.querySelector('#imgpop-dialog .lyra-imgpop-pos')?.textContent === '2 / 3'", timeout=4)
    held_view = c.eval("""(() => ({
      loading: document.querySelector('.lyra-imgpop-viewport').classList.contains('is-loading'),
      prevSrc: document.querySelector('.lyra-imgpop-preview').getAttribute('src'),
      prevHidden: document.querySelector('.lyra-imgpop-preview').hidden,
      spinHidden: document.querySelector('.lyra-imgpop-spin').hidden,
    }))()""")
    self.assertTrue(held_view['loading'])
    self.assertIn('thumb=1', held_view['prevSrc'])
    self.assertFalse(held_view['prevHidden'])
    self.assertFalse(held_view['spinHidden'])

    # Step past held slide 2 -> slide 3, then release held slide 2 late: stale load must NOT overwrite slide 3!
    _key(c, 'd', 'KeyD', 68, text='d')
    c.wait_for("document.querySelector('#imgpop-dialog .lyra-imgpop-pos')?.textContent === '3 / 3' && !document.querySelector('.lyra-imgpop-viewport').classList.contains('is-loading')", timeout=8)
    release_att2.set()
    time.sleep(0.15)
    self.assertEqual(c.eval("document.querySelector('#imgpop-dialog .lyra-imgpop-pos').textContent"), '3 / 3')
    self.assertEqual(c.eval("document.querySelector('#imgpop-dialog .lyra-imgpop-img').getAttribute('src')"), f'/api/v1/attachments/{small_ids[2]}?view=1')
    self.assertEqual(c.eval("document.querySelector('#imgpop-dialog a.lyra-imgpop-btn').getAttribute('href')"), f'/api/v1/attachments/{small_ids[2]}')

    # Step back to 2 / 3 with ArrowLeft at 100% fit for screenshot, then close -> focuses slide 2 thumb.
    self._move(c, 720, 450)
    c.wait_for("document.getElementById('lyra-tip')?.hidden !== false", timeout=4)
    _key(c, 'ArrowLeft', 'ArrowLeft', 37)
    c.wait_for("document.querySelector('#imgpop-dialog .lyra-imgpop-pos')?.textContent === '2 / 3' && !document.querySelector('.lyra-imgpop-viewport').classList.contains('is-loading')", timeout=8)
    _shot(c, '11-imgpop-gallery-1440-dark')
    _key(c, 'Escape', 'Escape', 27)
    c.wait_for("!document.getElementById('imgpop-dialog').open", timeout=5)
    self.assertEqual(int(c.eval("document.activeElement?.dataset?.attachmentId || 0")), small_ids[1])

    # 1. Deterministic fallback path (no Pillow / >240x144 thumb): clicking m_big thumb sends 0 redundant full-URL GETs!
    with mock.patch.object(lyra_attachments, '_render_webp_thumbnail', return_value=None):
      big_ids = []
      for i in range(1, 3):
        att = dario.call('POST', '/api/v1/attachments', raw=png_bytes(640, 400),
                         headers={'Content-Type': 'image/png', 'X-Filename': f'hires-{i}.png'})['attachment']
        big_ids.append(att['id'])
      m_big = dario.call('POST', '/api/v1/messages', {
        'to': 'owner', 'body': 'Full-res thumb dedup set.', 'attachment_ids': big_ids,
      })['message']
      sel_big = f'.msg[data-msg-id="{m_big["id"]}"] .image-strip img'
      c.wait_for(f"document.querySelectorAll({json.dumps(sel_big)}).length === 2"
                 f" && [...document.querySelectorAll({json.dumps(sel_big)})].every(im => im.complete && im.naturalWidth === 640)", timeout=8)
      before_big = len(self.proxy.qa.log)
      self.board_click(c, f'{sel_big}[data-attachment-id="{big_ids[0]}"]')
      c.wait_for("!!document.querySelector('#imgpop-dialog[open]') && document.querySelector('#imgpop-dialog .lyra-imgpop-img').naturalWidth === 640", timeout=8)
      full_gets = [
        e for e in self.proxy.qa.log[before_big:]
        if e['method'] == 'GET' and e['path'] == f'/api/v1/attachments/{big_ids[0]}' and e.get('query') != 'thumb=1'
      ]
      self.assertEqual(full_gets, [], 'full-res thumb must not fire a redundant full or viewer GET')
      self.assertEqual(c.eval("document.querySelector('#imgpop-dialog a.lyra-imgpop-btn').getAttribute('href')"), f'/api/v1/attachments/{big_ids[0]}')
      _key(c, 'Escape', 'Escape', 27)
      c.wait_for("!document.getElementById('imgpop-dialog').open", timeout=5)

    # 2. Deterministic Pillow-like 240x144 WebP thumbnail path: preview shows immediately, then loads full 640x402 & preloads next!
    webp_b64 = c.eval("""(() => {
      const cv = document.createElement('canvas');
      cv.width = 240; cv.height = 144;
      const x = cv.getContext('2d');
      x.fillStyle = '#3b82f6';
      x.fillRect(0, 0, 240, 144);
      return cv.toDataURL('image/webp').split(',')[1];
    })()""")
    webp_240x144 = base64.b64decode(webp_b64)
    self.assertTrue(webp_240x144.startswith(b'RIFF') and webp_240x144[8:12] == b'WEBP')
    with mock.patch.object(lyra_attachments, '_render_webp_thumbnail', return_value=webp_240x144):
      webp_ids = []
      for i in range(1, 3):
        att = dario.call('POST', '/api/v1/attachments', raw=png_bytes(640, 402),
                         headers={'Content-Type': 'image/png', 'X-Filename': f'webp-{i}.png'})['attachment']
        webp_ids.append(att['id'])
      m_webp = dario.call('POST', '/api/v1/messages', {
        'to': 'owner', 'body': '240x144 WebP thumbnail path.', 'attachment_ids': webp_ids,
      })['message']
      sel_webp = f'.msg[data-msg-id="{m_webp["id"]}"] .image-strip img'
      c.wait_for(f"document.querySelectorAll({json.dumps(sel_webp)}).length === 2"
                 f" && [...document.querySelectorAll({json.dumps(sel_webp)})].every(im => im.complete && im.naturalWidth === 240 && im.naturalHeight === 144)", timeout=8)
      before_webp = len(self.proxy.qa.log)
      release_webp = self.proxy.qa.hold_next(f'/api/v1/attachments/{webp_ids[0]}', query_re=r'^view=1$')
      self.board_click(c, f'{sel_webp}[data-attachment-id="{webp_ids[0]}"]')
      c.wait_for("!!document.querySelector('#imgpop-dialog[open]') && !document.querySelector('.lyra-imgpop-preview').hidden", timeout=6)
      prev_state = c.eval("""(() => ({
        loading: document.querySelector('.lyra-imgpop-viewport').classList.contains('is-loading'),
        prevSrc: document.querySelector('.lyra-imgpop-preview').getAttribute('src'),
        prevHidden: document.querySelector('.lyra-imgpop-preview').hidden,
      }))()""")
      self.assertTrue(prev_state['loading'])
      self.assertFalse(prev_state['prevHidden'])
      self.assertIn('thumb=1', prev_state['prevSrc'])
      release_webp.set()
      c.wait_for("document.querySelector('#imgpop-dialog .lyra-imgpop-img').naturalWidth === 640"
                 " && document.querySelector('#imgpop-dialog .lyra-imgpop-img').naturalHeight === 402"
                 " && !document.querySelector('.lyra-imgpop-viewport').classList.contains('is-loading')", timeout=8)
      c.wait_for(f"performance.getEntriesByType('resource').some(e => e.name.includes('/api/v1/attachments/{webp_ids[1]}?view=1'))", timeout=6)
      webp_full_gets = [
        e for e in self.proxy.qa.log[before_webp:]
        if e['method'] == 'GET' and e['path'] == f'/api/v1/attachments/{webp_ids[0]}' and e.get('query') == 'view=1'
      ]
      self.assertEqual(len(webp_full_gets), 1)
      self.assertEqual(c.eval("document.querySelector('#imgpop-dialog a.lyra-imgpop-btn').getAttribute('href')"), f'/api/v1/attachments/{webp_ids[0]}')
      _key(c, 'Escape', 'Escape', 27)
      c.wait_for("!document.getElementById('imgpop-dialog').open", timeout=5)
    self.assertEqual(c.console_problems(), [])

    # Phone 390x844 Light gallery shot & 44px nav targets.
    cm = self._page(390, 844, 'light')
    cm.eval(f"openConv({dm_cid}, {{ user: true }})")
    cm.wait_for(f"document.querySelectorAll({json.dumps(sel_small)}).length === 3", timeout=8)
    self.board_click(cm, f'{sel_small}[data-attachment-id="{small_ids[1]}"]')
    cm.wait_for("!!document.querySelector('#imgpop-dialog[open]') && !document.querySelector('.lyra-imgpop-viewport').classList.contains('is-loading')", timeout=8)
    nav_box = cm.eval("(() => { const r = document.querySelector('#imgpop-dialog .lyra-imgpop-nav.is-prev').getBoundingClientRect(); return { w: r.width, h: r.height }; })()")
    self.assertGreaterEqual(nav_box['w'], 44)
    self.assertGreaterEqual(nav_box['h'], 44)
    _shot(cm, '12-imgpop-gallery-390-light')
    self.assertEqual(cm.console_problems(), [])

  # --- Items 7 & 8: Pool subscription substring dedup + Policy hooks cleanup ----------------------------------

  def test_item7_and_8_pool_subscription_dedup_and_policy_hooks_cleanup(self):
    b = self.board
    for handle, name, key, label, sub in (
      ('xai-sg', 'Grok One', '1' * 32, 'SuperGrok Heavy', 'Grok'),
      ('xai-pro', 'Grok Two', '2' * 32, 'Team Account', 'Pro'),
    ):
      inv = b.owner.call('POST', '/api/v1/admin/invites', {'display_name': name, 'handle': handle})
      ag = Http(b.base)
      j = ag.call('POST', '/api/v1/join', {
        'invite_code': inv['code'], 'client_key': f'qa-{handle}-key-296', 'handle': handle, 'host': 'box-x',
        'provider': 'xai', 'runtime': 'grok', 'connector': 'legatus', 'address': f'xai://box-x/{handle}',
        'modes': ['queue', 'jump'], 'capabilities': {'images': True},
      })
      ag.token = j['token']
      ag.call('POST', '/api/v1/checkin', {
        'instance_id': f'qa-{handle}', 'host': 'box-x', 'provider': 'xai', 'runtime': 'grok',
        'connector': 'legatus', 'modes': ['queue', 'jump'], 'capabilities': {'images': True},
        'status': {'busy': False}, 'host_metrics': {},
        'account': {'provider': 'xai', 'key': key, 'label': label, 'subscription': sub},
      })

    c = self._page(1440, 900, 'light')
    c.eval("localStorage.removeItem('lyra_drawer_width_px'); document.documentElement.style.removeProperty('--drawer-width');")

    # Item 7: "SuperGrok Heavy" hides redundant "Grok" pill while "Team Account" keeps "Pro".
    self.board_click(c, '.seg-btn[data-group="provider"]')
    c.wait_for("[...document.querySelectorAll('.pool-card .rail-name')].some(el => el.textContent === 'SuperGrok Heavy')", timeout=8)
    pills = c.eval("""(() => {
      const byName = {};
      for (const card of document.querySelectorAll('.pool-card')) {
        const nm = card.querySelector('.rail-name')?.textContent;
        const p = card.querySelector('.pill.info');
        if (nm) byName[nm] = p ? p.textContent : null;
      }
      return byName;
    })()""")
    self.assertEqual(pills.get('SuperGrok Heavy'), None, pills)
    self.assertEqual(pills.get('Team Account'), 'Pro', pills)

    # Item 8: Policy hooks sits at the bottom of Governance immediately after Storage.
    c.eval("setTab('senate'); setSenateTab('governance')")
    c.wait_for("!!document.querySelector('#gov-nav .gov-link[data-section=\"policy-hooks-title\"]')", timeout=8)
    self.board_click(c, '#gov-nav .gov-link[data-section="policy-hooks-title"]')
    c.wait_for("document.querySelector('#manage-hooks')?.getClientRects().length > 0", timeout=8)
    sec_order = c.eval("""[...document.querySelectorAll('#senate-governance > .gov-body > section.admin-section')]
      .map(s => s.getAttribute('aria-labelledby'))""")
    self.assertGreaterEqual(len(sec_order), 2)
    self.assertEqual(sec_order[-2:], ['storage-title', 'policy-hooks-title'], sec_order)

    # Open Policy hooks -> attaches .drawer-resize-handle cleanly with zero horizontal overflow.
    self.board_click(c, '#manage-hooks')
    c.wait_for("[...document.querySelectorAll('.hooks-dialog[open] button')].some(b => b.textContent === 'Add rule')", timeout=8)
    dlg_init = c.eval("""(() => {
      const d = document.querySelector('.hooks-dialog[open]');
      const title = d.querySelector('#hooks-title');
      const closeBtn = d.querySelector('.hooks-close');
      return {
        handle: !!d.querySelector('.drawer-resize-handle'),
        overflow: d.scrollWidth - d.clientWidth,
        startW: Math.round(d.getBoundingClientRect().width),
        titlePane: title?.classList.contains('pane-title'),
        titleWeight: title ? getComputedStyle(title).fontWeight : '',
        closeText: closeBtn?.textContent,
        closeAria: closeBtn?.getAttribute('aria-label'),
        closeW: closeBtn ? Math.round(closeBtn.getBoundingClientRect().width) : 0,
        closeH: closeBtn ? Math.round(closeBtn.getBoundingClientRect().height) : 0,
      };
    })()""")
    self.assertTrue(dlg_init['handle'])
    self.assertLessEqual(dlg_init['overflow'], 1)
    self.assertTrue(dlg_init['titlePane'])
    self.assertEqual(dlg_init['titleWeight'], '400')
    self.assertEqual(dlg_init['closeText'], '\u00d7')
    self.assertEqual(dlg_init['closeAria'], 'Close policy hooks')
    self.assertGreaterEqual(dlg_init['closeW'], 36)
    self.assertGreaterEqual(dlg_init['closeH'], 36)
    self.assertLessEqual(dlg_init['closeH'], 40)

    # Open New rule form -> compact controls, paired Scope+Action, 2x2 Apply in grid, paired flags.
    c.eval("[...document.querySelectorAll('.hooks-dialog button')].find(b => b.textContent === 'Add rule').click()")
    c.wait_for("document.querySelector('.hooks-dialog h3')?.textContent === 'New rule'", timeout=6)
    form_layout = c.eval("""(() => {
      const f = document.querySelector('.hooks-dialog form');
      const cbs = [...f.querySelectorAll('input[type="checkbox"]')].filter(cb => cb.getClientRects().length).map(cb => {
        const cr = cb.getBoundingClientRect(), lr = cb.closest('label').getBoundingClientRect();
        return { name: cb.name, cw: Math.round(cr.width), ch: Math.round(cr.height), lh: Math.round(lr.height), dx: Math.round(cr.left - lr.left) };
      });
      const nameIn = f.querySelector('input[name="name"]');
      const scope = f.querySelector('select[name="project_id"]');
      const action = f.querySelector('select[name="action"]');
      const sr = scope.closest('label').getBoundingClientRect(), ar = action.closest('label').getBoundingClientRect();
      const chats = [...f.querySelectorAll('fieldset.hooks-chats input[type="checkbox"]')].map(cb => {
        const r = cb.closest('label').getBoundingClientRect();
        return [Math.round(r.left), Math.round(r.top)];
      });
      const ign = f.querySelector('input[name="ignore_code_blocks"]').closest('label').getBoundingClientRect();
      const en = f.querySelector('input[name="enabled"]').closest('label').getBoundingClientRect();
      return {
        cbs,
        inputH: Math.round(nameIn.getBoundingClientRect().height),
        selectH: Math.round(scope.getBoundingClientRect().height),
        pairAligned: Math.abs(sr.top - ar.top) <= 4 && ar.left > sr.left,
        chatCols: new Set(chats.map(([x]) => x)).size,
        chatRows: new Set(chats.map(([, y]) => y)).size,
        flagsAligned: Math.abs(ign.top - en.top) <= 4 && en.left > ign.left,
      };
    })()""")
    self.assertGreaterEqual(len(form_layout['cbs']), 6)
    for item in form_layout['cbs']:
      self.assertGreaterEqual(item['cw'], 12, item)
      self.assertLessEqual(item['cw'], 24, item)
      self.assertGreaterEqual(item['ch'], 12, item)
      self.assertLessEqual(item['ch'], 24, item)
      self.assertLessEqual(item['lh'], 44, item)
      self.assertLess(item['dx'], 16, item)
    self.assertGreaterEqual(form_layout['inputH'], 36)
    self.assertGreaterEqual(form_layout['selectH'], 36)
    self.assertLessEqual(form_layout['selectH'], 40)
    self.assertTrue(form_layout['pairAligned'])
    self.assertEqual(form_layout['chatCols'], 2)
    self.assertEqual(form_layout['chatRows'], 2)
    self.assertTrue(form_layout['flagsAligned'])

    # Capture clean default 1440 Light & Dark screenshots (mask temp Data directory path in background), then test resizing drag.
    if SHOTS:
      c.eval("document.querySelectorAll('#storage .note').forEach(el => { el.textContent = 'Data directory: /data/lyra'; el.setAttribute('data-tip', '/data/lyra'); })")
    _shot(c, '13-policy-hooks-1440-light')
    _theme(c, 'dark')
    if SHOTS:
      c.eval("document.querySelectorAll('#storage .note').forEach(el => { el.textContent = 'Data directory: /data/lyra'; el.setAttribute('data-tip', '/data/lyra'); })")
    _shot(c, '14-policy-hooks-1440-dark')

    self._drag_handle(c, '.hooks-dialog .drawer-resize-handle', -120)
    c.wait_for(f"Math.round(document.querySelector('.hooks-dialog').getBoundingClientRect().width) > {dlg_init['startW'] + 60}", timeout=5)
    self.assertLessEqual(c.eval("(() => { const d = document.querySelector('.hooks-dialog'); return d.scrollWidth - d.clientWidth; })()"), 1)
    self.assertEqual(c.console_problems(), [])

    # Phone 390x844 stays full width (390px) and hides resize handle even if desktop width was saved.
    cm = self._page(390, 844, 'light')
    cm.eval("localStorage.setItem('lyra_drawer_width_px', '560'); document.documentElement.style.setProperty('--drawer-width', '560px');")
    cm.eval("setTab('senate'); setSenateTab('governance')")
    cm.wait_for("!!document.querySelector('#gov-nav .gov-link[data-section=\"policy-hooks-title\"]')", timeout=8)
    cm.eval("document.querySelector('#gov-nav .gov-link[data-section=\"policy-hooks-title\"]')?.click()")
    cm.wait_for("document.querySelector('#manage-hooks')?.getClientRects().length > 0", timeout=8)
    self.board_click(cm, '#manage-hooks')
    cm.wait_for("!!document.querySelector('.hooks-dialog[open]') && [...document.querySelectorAll('.hooks-dialog button')].some(b => b.textContent === 'Add rule')", timeout=8)
    mob = cm.eval("""(() => {
      const d = document.querySelector('.hooks-dialog');
      const h = d.querySelector('.drawer-resize-handle');
      return { w: Math.round(d.getBoundingClientRect().width), overflow: d.scrollWidth - d.clientWidth, handleRects: h ? h.getClientRects().length : -1 };
    })()""")
    self.assertLessEqual(mob['w'], 391, mob)
    self.assertLessEqual(mob['overflow'], 1, mob)
    self.assertEqual(mob['handleRects'], 0, mob)
    self.assertEqual(cm.console_problems(), [])

  # --- CR #17925 Regressions: async scope pin, Skills drafts A->B->A, sign-out cleanup, <640px drawer -----------

  def test_cr_17925_cross_project_writes_skills_draft_signout_and_620px_drawer(self):
    owner = self.board.owner
    p1 = owner.call('POST', '/api/v1/projects', {
      'name': 'Atlas Release', 'member_ids': [self.board.ids['dario']],
    })['project']
    p2 = owner.call('POST', '/api/v1/projects', {
      'name': 'Core Runtime', 'member_ids': [self.board.ids['dario']],
    })['project']

    c = self._page(1440, 900, 'light')
    c.eval("localStorage.removeItem('lyra_drawer_width_px'); document.documentElement.style.removeProperty('--drawer-width');")

    # 1. P1 Cross-project 2-paragraph split save: hold first POST in A, switch drawer to B, release -> both land in A only.
    c.eval(f"openConv({p1['conversation_id']}, {{ user: true }})")
    c.wait_for(f"S.conv?.id === {p1['conversation_id']} && !!document.querySelector('#conv-header [data-act=\"project-knowledge\"]')", timeout=8)
    self.board_click(c, '#conv-header [data-act="project-knowledge"]')
    c.wait_for("document.getElementById('project-memory-dialog')?.open && !!document.querySelector('#project-memory-dialog .nb-add-btn')", timeout=8)

    self.board_click(c, '#project-memory-dialog .nb-add-btn')
    c.wait_for("!!document.querySelector('#project-memory-dialog .nb-add-form .nb-textarea')", timeout=5)
    c.eval("""(() => {
      const inp = document.querySelector('#project-memory-dialog .nb-add-form .nb-textarea');
      inp.value = 'Para one for Atlas.\\n\\nPara two for Atlas.';
      inp.dispatchEvent(new Event('input', { bubbles: true }));
    })()""")
    c.wait_for("document.querySelector('#project-memory-dialog .nb-split-toggle')?.textContent.includes('Split into 2 entries')", timeout=5)
    self.board_click(c, '#project-memory-dialog .nb-split-toggle')
    c.wait_for("document.querySelector('#project-memory-dialog .nb-add-form .nb-save')?.textContent === 'Save 2 entries'", timeout=5)

    release_p1 = self.proxy.qa.hold_next('/api/v1/memory', method='POST')
    self.board_click(c, '#project-memory-dialog .nb-add-form .nb-save')
    c.wait_for("document.querySelector('#project-memory-dialog .nb-add-form .nb-save')?.textContent === 'Saving...'", timeout=5)

    self.board_click(c, '#project-memory-close')
    c.wait_for("!document.getElementById('project-memory-dialog').open", timeout=5)
    c.eval(f"openConv({p2['conversation_id']}, {{ user: true }})")
    c.wait_for(f"S.conv?.id === {p2['conversation_id']}", timeout=6)
    self.board_click(c, '#conv-header [data-act="project-knowledge"]')
    c.wait_for("document.getElementById('project-memory-dialog')?.open"
               " && document.getElementById('project-memory-heading')?.textContent === 'Knowledge \\u00b7 Core Runtime'", timeout=8)
    self.assertFalse(c.eval("document.querySelector('#project-memory-dialog .nb-add-btn').disabled"))

    release_p1.set()
    deadline = time.time() + 8
    a_bodies = []
    while time.time() < deadline:
      a_entries = owner.call('GET', f"/api/v1/memory?scope=project&id={p1['id']}")['entries']
      a_bodies = [e['body'] for e in a_entries]
      if 'Para one for Atlas.' in a_bodies and 'Para two for Atlas.' in a_bodies:
        break
      time.sleep(0.05)
    self.assertIn('Para one for Atlas.', a_bodies)
    self.assertIn('Para two for Atlas.', a_bodies)
    b_entries = owner.call('GET', f"/api/v1/memory?scope=project&id={p2['id']}")['entries']
    b_bodies = [e['body'] for e in b_entries]
    self.assertNotIn('Para one for Atlas.', b_bodies)
    self.assertNotIn('Para two for Atlas.', b_bodies)

    # 2. P2a Skills draft preserved across A -> B -> A + cleared on sign-out resetMemoryCitations().
    self.board_click(c, '#project-memory-close')
    c.wait_for("!document.getElementById('project-memory-dialog').open", timeout=5)
    c.eval(f"openConv({p1['conversation_id']}, {{ user: true }})")
    c.wait_for(f"S.conv?.id === {p1['conversation_id']}", timeout=6)
    self.board_click(c, '#conv-header [data-act="project-knowledge"]')
    c.wait_for("document.getElementById('project-memory-dialog')?.open", timeout=6)
    self.board_click(c, '#project-memory-dialog .nb-layer-tab[data-layer="skills"]')
    c.wait_for("!!document.querySelector('#project-memory-dialog .skill-new-btn') && !document.querySelector('#project-memory-dialog .skill-new-btn').hidden", timeout=8)
    self.board_click(c, '#project-memory-dialog .skill-new-btn')
    c.wait_for("!!document.querySelector('#project-memory-dialog .skill-in-title')", timeout=5)
    c.eval("""(() => {
      const d = document.getElementById('project-memory-dialog');
      for (const [sel, val] of [['.skill-in-title', 'Deploy check'], ['.skill-in-when', 'Before release'], ['.skill-in-body', 'Verify stamps.']]) {
        const el = d.querySelector(sel);
        el.value = val;
        el.dispatchEvent(new Event('input', { bubbles: true }));
      }
    })()""")
    self.board_click(c, '#project-memory-close')
    c.wait_for("!document.getElementById('project-memory-dialog').open", timeout=5)

    # Visit B: no leaked draft form from A.
    c.eval(f"openConv({p2['conversation_id']}, {{ user: true }})")
    c.wait_for(f"S.conv?.id === {p2['conversation_id']}", timeout=6)
    self.board_click(c, '#conv-header [data-act="project-knowledge"]')
    c.wait_for("document.getElementById('project-memory-dialog')?.open"
               " && document.getElementById('project-memory-heading')?.textContent === 'Knowledge \\u00b7 Core Runtime'", timeout=8)
    self.assertFalse(c.eval("!!document.querySelector('#project-memory-dialog .skill-form')"))
    self.board_click(c, '#project-memory-close')
    c.wait_for("!document.getElementById('project-memory-dialog').open", timeout=5)

    # Return to A: unsaved Skills draft is restored intact.
    c.eval(f"openConv({p1['conversation_id']}, {{ user: true }})")
    c.wait_for(f"S.conv?.id === {p1['conversation_id']}", timeout=6)
    self.board_click(c, '#conv-header [data-act="project-knowledge"]')
    c.wait_for("document.getElementById('project-memory-dialog')?.open"
               " && document.getElementById('project-memory-heading')?.textContent === 'Knowledge \\u00b7 Atlas Release'"
               " && !!document.querySelector('#project-memory-dialog .skill-in-title')", timeout=8)
    restored = c.eval("""(() => {
      const d = document.getElementById('project-memory-dialog');
      return {
        title: d.querySelector('.skill-in-title')?.value,
        when: d.querySelector('.skill-in-when')?.value,
        body: d.querySelector('.skill-in-body')?.value,
      };
    })()""")
    self.assertEqual(restored, {'title': 'Deploy check', 'when': 'Before release', 'body': 'Verify stamps.'})

    # Sign-out resetMemoryCitations() clears project ID, heading, and drafts cleanly.
    c.eval("resetMemoryCitations(); window.LyraMemoryNotebook?.clearAllDrafts(); true")
    after_reset = c.eval("""(() => ({
      open: !!document.getElementById('project-memory-dialog')?.open,
      projectId: document.getElementById('project-memory-dialog')?.dataset.projectId ?? null,
      heading: document.getElementById('project-memory-heading')?.textContent,
      skillDrafts: !!window.LyraSkills?.hasUnsavedDrafts(),
    }))()""")
    self.assertEqual(after_reset, {
      'open': False,
      'projectId': None,
      'heading': 'Project knowledge',
      'skillDrafts': False,
    })
    self.assertEqual(c.console_problems(), [])

    # 3. P2b 600-639px viewport: #project-memory-dialog is full width with hidden resize handle.
    cm = self._page(620, 900, 'light')
    cm.eval("localStorage.setItem('lyra_drawer_width_px', '360'); document.documentElement.style.setProperty('--drawer-width', '360px');")
    cm.eval(f"openConv({p1['conversation_id']}, {{ user: true }})")
    cm.wait_for(f"S.conv?.id === {p1['conversation_id']} && !!document.querySelector('#conv-header [data-act=\"project-knowledge\"]')", timeout=8)
    self.board_click(cm, '#conv-header [data-act="project-knowledge"]')
    cm.wait_for("document.getElementById('project-memory-dialog')?.open", timeout=8)
    box620 = cm.eval("""(() => {
      const d = document.getElementById('project-memory-dialog');
      const h = d.querySelector('.drawer-resize-handle');
      return { w: Math.round(d.getBoundingClientRect().width), handleRects: h ? h.getClientRects().length : -1 };
    })()""")
    self.assertAlmostEqual(box620['w'], 620, delta=2)
    self.assertEqual(box620['handleRects'], 0)
    self.assertEqual(cm.console_problems(), [])

  # --- Delta CR #17929 Regressions: sign-out held POST/PATCH + late Skill save draftToken -----------------------

  def test_cr_17929_signout_held_memory_and_late_skill_save(self):
    owner = self.board.owner
    p1 = owner.call('POST', '/api/v1/projects', {
      'name': 'Atlas Release', 'member_ids': [self.board.ids['dario']],
    })['project']
    p2 = owner.call('POST', '/api/v1/projects', {
      'name': 'Core Runtime', 'member_ids': [self.board.ids['dario']],
    })['project']
    e1 = owner.call('POST', '/api/v1/memory', {
      'scope': 'project', 'project_id': p1['id'], 'body': 'Seed entry to edit before signout.',
    })['entry']

    # 1. P1: Held Memory POST and held Memory PATCH closed then signed out via account sheet -> drafts stay empty.
    auth_proxy = QAProxy(self.board, browser_auth=True)
    self.addCleanup(auth_proxy.close)
    gc = self.guest_browser(auth_proxy.base, 1440, 900, 'light', '/')
    gc.eval("document.querySelector('#login-user').value='owner';document.querySelector('#login-pass').value=" + json.dumps(PASSWORD))
    self.board_click(gc, '#login-submit')
    gc.wait_for("document.body?.dataset?.role === 'owner' && !document.querySelector('#main')?.hidden && !!S.board?.projects", timeout=8)

    # 1a. Held POST -> close drawer -> sign out -> release -> draft remains cleared.
    gc.eval(f"openConv({p1['conversation_id']}, {{ user: true }})")
    gc.wait_for(f"S.conv?.id === {p1['conversation_id']} && !!document.querySelector('#conv-header [data-act=\"project-knowledge\"]')", timeout=8)
    self.board_click(gc, '#conv-header [data-act="project-knowledge"]')
    gc.wait_for("document.getElementById('project-memory-dialog')?.open && !!document.querySelector('#project-memory-dialog .nb-add-btn')", timeout=8)
    self.board_click(gc, '#project-memory-dialog .nb-add-btn')
    gc.wait_for("!!document.querySelector('#project-memory-dialog .nb-add-form .nb-textarea')", timeout=5)
    gc.eval("""(() => {
      const ta = document.querySelector('#project-memory-dialog .nb-add-form .nb-textarea');
      ta.value = 'Held add before signout.';
      ta.dispatchEvent(new Event('input', { bubbles: true }));
    })()""")
    release_post = auth_proxy.qa.hold_next('/api/v1/memory', method='POST')
    self.board_click(gc, '#project-memory-dialog .nb-add-form .nb-save')
    gc.wait_for("document.querySelector('#project-memory-dialog .nb-add-form .nb-save')?.textContent === 'Saving...'", timeout=5)
    self.board_click(gc, '#project-memory-close')
    gc.wait_for("!document.getElementById('project-memory-dialog').open", timeout=5)
    self.board_click(gc, '#guest-identity')
    gc.wait_for("document.getElementById('avatar-dialog')?.open && !document.getElementById('av-signout')?.hidden", timeout=5)
    self.board_click(gc, '#av-signout')
    gc.wait_for("!document.getElementById('avatar-dialog').open && !document.getElementById('login').hidden", timeout=8)
    release_post.set()
    time.sleep(0.2)
    self.assertFalse(gc.eval("!!window.LyraMemoryNotebook?.hasUnsavedDrafts()"))
    self.assertIsNone(gc.eval(f"window.LyraMemoryNotebook?.getDraft('project:{p1['id']}')"))

    # 1b. Sign back in -> held PATCH -> close drawer -> sign out -> release -> draft remains cleared.
    gc.eval("document.querySelector('#login-user').value='owner';document.querySelector('#login-pass').value=" + json.dumps(PASSWORD))
    self.board_click(gc, '#login-submit')
    gc.wait_for("document.body?.dataset?.role === 'owner' && !document.querySelector('#main')?.hidden && !!S.board?.projects", timeout=8)
    gc.eval(f"openConv({p1['conversation_id']}, {{ user: true }})")
    gc.wait_for(f"S.conv?.id === {p1['conversation_id']} && !!document.querySelector('#conv-header [data-act=\"project-knowledge\"]')", timeout=8)
    self.board_click(gc, '#conv-header [data-act="project-knowledge"]')
    gc.wait_for(f"document.getElementById('project-memory-dialog')?.open && !!document.querySelector('#project-memory-dialog [data-memory-id=\"{e1['id']}\"] .nb-edit-btn')", timeout=8)
    self.board_click(gc, f'#project-memory-dialog [data-memory-id="{e1["id"]}"] .nb-edit-btn')
    gc.wait_for("!!document.querySelector('#project-memory-dialog .nb-edit-form .nb-textarea')", timeout=5)
    gc.eval("""(() => {
      const ta = document.querySelector('#project-memory-dialog .nb-edit-form .nb-textarea');
      ta.value = 'Held edit before signout.';
      ta.dispatchEvent(new Event('input', { bubbles: true }));
    })()""")
    release_patch = auth_proxy.qa.hold_next(f"/api/v1/memory/{e1['id']}", method='PATCH')
    self.board_click(gc, '#project-memory-dialog .nb-edit-form .nb-save')
    gc.wait_for("document.querySelector('#project-memory-dialog .nb-edit-form .nb-save')?.textContent === 'Saving...'", timeout=5)
    self.board_click(gc, '#project-memory-close')
    gc.wait_for("!document.getElementById('project-memory-dialog').open", timeout=5)
    self.board_click(gc, '#guest-identity')
    gc.wait_for("document.getElementById('avatar-dialog')?.open && !document.getElementById('av-signout')?.hidden", timeout=5)
    self.board_click(gc, '#av-signout')
    gc.wait_for("!document.getElementById('avatar-dialog').open && !document.getElementById('login').hidden", timeout=8)
    release_patch.set()
    time.sleep(0.2)
    self.assertFalse(gc.eval("!!window.LyraMemoryNotebook?.hasUnsavedDrafts()"))
    self.assertIsNone(gc.eval(f"window.LyraMemoryNotebook?.getDraft('project:{p1['id']}')"))
    self.assertEqual([e for e in gc.console_problems() if not tbe.expected_login_401(e)], [])

    # 2. P2: Late Skill save clears only its original draftToken; newer edits after A->B->A survive!
    c = self._page(1440, 900, 'light')
    c.eval(f"openConv({p1['conversation_id']}, {{ user: true }})")
    c.wait_for(f"S.conv?.id === {p1['conversation_id']} && !!document.querySelector('#conv-header [data-act=\"project-knowledge\"]')", timeout=8)
    self.board_click(c, '#conv-header [data-act="project-knowledge"]')
    c.wait_for("document.getElementById('project-memory-dialog')?.open", timeout=8)
    self.board_click(c, '#project-memory-dialog .nb-layer-tab[data-layer="skills"]')
    c.wait_for("!!document.querySelector('#project-memory-dialog .skill-new-btn') && !document.querySelector('#project-memory-dialog .skill-new-btn').hidden", timeout=8)
    self.board_click(c, '#project-memory-dialog .skill-new-btn')
    c.wait_for("!!document.querySelector('#project-memory-dialog .skill-in-title')", timeout=5)
    c.eval("""(() => {
      const d = document.getElementById('project-memory-dialog');
      for (const [sel, val] of [['.skill-in-title', 'Draft V1'], ['.skill-in-when', 'When V1'], ['.skill-in-body', 'Body V1']]) {
        const el = d.querySelector(sel);
        el.value = val;
        el.dispatchEvent(new Event('input', { bubbles: true }));
      }
    })()""")
    release_sk1 = self.proxy.qa.hold_next('/api/v1/skills', method='POST')
    self.board_click(c, '#project-memory-dialog .skill-save-btn')
    c.wait_for("document.querySelector('#project-memory-dialog .skill-save-btn')?.disabled === true", timeout=5)

    # A -> B -> A -> edit restored form -> B -> release -> A keeps newer edits.
    self.board_click(c, '#project-memory-close')
    c.wait_for("!document.getElementById('project-memory-dialog').open", timeout=5)
    c.eval(f"openConv({p2['conversation_id']}, {{ user: true }})")
    c.wait_for(f"S.conv?.id === {p2['conversation_id']}", timeout=6)
    self.board_click(c, '#conv-header [data-act="project-knowledge"]')
    c.wait_for("document.getElementById('project-memory-dialog')?.open && document.getElementById('project-memory-heading')?.textContent === 'Knowledge \\u00b7 Core Runtime'", timeout=8)
    self.board_click(c, '#project-memory-close')
    c.wait_for("!document.getElementById('project-memory-dialog').open", timeout=5)

    c.eval(f"openConv({p1['conversation_id']}, {{ user: true }})")
    c.wait_for(f"S.conv?.id === {p1['conversation_id']}", timeout=6)
    self.board_click(c, '#conv-header [data-act="project-knowledge"]')
    c.wait_for("document.getElementById('project-memory-dialog')?.open && document.querySelector('#project-memory-dialog .skill-in-title')?.value === 'Draft V1'", timeout=8)
    c.eval("""(() => {
      const d = document.getElementById('project-memory-dialog');
      for (const [sel, val] of [['.skill-in-title', 'Draft V2'], ['.skill-in-body', 'Body V2 edited']]) {
        const el = d.querySelector(sel);
        el.value = val;
        el.dispatchEvent(new Event('input', { bubbles: true }));
      }
    })()""")
    self.board_click(c, '#project-memory-close')
    c.wait_for("!document.getElementById('project-memory-dialog').open", timeout=5)

    c.eval(f"openConv({p2['conversation_id']}, {{ user: true }})")
    c.wait_for(f"S.conv?.id === {p2['conversation_id']}", timeout=6)
    self.board_click(c, '#conv-header [data-act="project-knowledge"]')
    c.wait_for("document.getElementById('project-memory-dialog')?.open && document.getElementById('project-memory-heading')?.textContent === 'Knowledge \\u00b7 Core Runtime'", timeout=8)

    release_sk1.set()
    deadline = time.time() + 8
    while time.time() < deadline:
      slugs = [s['slug'] for s in owner.call('GET', f"/api/v1/skills?scope=project&id={p1['id']}")['skills']]
      if 'draft-v1' in slugs:
        break
      time.sleep(0.05)
    self.assertIn('draft-v1', slugs)
    time.sleep(0.15)

    self.board_click(c, '#project-memory-close')
    c.wait_for("!document.getElementById('project-memory-dialog').open", timeout=5)
    c.eval(f"openConv({p1['conversation_id']}, {{ user: true }})")
    c.wait_for(f"S.conv?.id === {p1['conversation_id']}", timeout=6)
    self.board_click(c, '#conv-header [data-act="project-knowledge"]')
    c.wait_for("document.getElementById('project-memory-dialog')?.open && !!document.querySelector('#project-memory-dialog .skill-in-title')", timeout=8)
    self.assertEqual(c.eval("document.querySelector('#project-memory-dialog .skill-in-title').value"), 'Draft V2')
    self.assertEqual(c.eval("document.querySelector('#project-memory-dialog .skill-in-body').value"), 'Body V2 edited')

    # Unmodified late Skill save still clears its original draft cleanly when returning to A.
    self.board_click(c, '#project-memory-dialog .skill-cancel-btn')
    c.wait_for("!document.querySelector('#project-memory-dialog .skill-form')", timeout=5)
    self.board_click(c, '#project-memory-dialog .skill-new-btn')
    c.wait_for("!!document.querySelector('#project-memory-dialog .skill-in-title')", timeout=5)
    c.eval("""(() => {
      const d = document.getElementById('project-memory-dialog');
      for (const [sel, val] of [['.skill-in-title', 'Draft Clean'], ['.skill-in-when', 'When Clean'], ['.skill-in-body', 'Body Clean']]) {
        const el = d.querySelector(sel);
        el.value = val;
        el.dispatchEvent(new Event('input', { bubbles: true }));
      }
    })()""")
    release_sk2 = self.proxy.qa.hold_next('/api/v1/skills', method='POST')
    self.board_click(c, '#project-memory-dialog .skill-save-btn')
    c.wait_for("document.querySelector('#project-memory-dialog .skill-save-btn')?.disabled === true", timeout=5)
    self.board_click(c, '#project-memory-close')
    c.wait_for("!document.getElementById('project-memory-dialog').open", timeout=5)
    c.eval(f"openConv({p2['conversation_id']}, {{ user: true }})")
    c.wait_for(f"S.conv?.id === {p2['conversation_id']}", timeout=6)
    self.board_click(c, '#conv-header [data-act="project-knowledge"]')
    c.wait_for("document.getElementById('project-memory-dialog')?.open && document.getElementById('project-memory-heading')?.textContent === 'Knowledge \\u00b7 Core Runtime'", timeout=8)
    release_sk2.set()
    deadline = time.time() + 8
    while time.time() < deadline:
      slugs = [s['slug'] for s in owner.call('GET', f"/api/v1/skills?scope=project&id={p1['id']}")['skills']]
      if 'draft-clean' in slugs:
        break
      time.sleep(0.05)
    self.assertIn('draft-clean', slugs)
    time.sleep(0.15)
    self.board_click(c, '#project-memory-close')
    c.wait_for("!document.getElementById('project-memory-dialog').open", timeout=5)
    c.eval(f"openConv({p1['conversation_id']}, {{ user: true }})")
    c.wait_for(f"S.conv?.id === {p1['conversation_id']}", timeout=6)
    self.board_click(c, '#conv-header [data-act="project-knowledge"]')
    c.wait_for("document.getElementById('project-memory-dialog')?.open && document.getElementById('project-memory-dialog').textContent.includes('Draft Clean')", timeout=8)
    self.assertFalse(c.eval("!!document.querySelector('#project-memory-dialog .skill-form')"))
    self.assertEqual(c.console_problems(), [])

  def test_cr_17953_four_digit_knowledge_meter_and_policy_control_floors(self):
    owner = self.board.owner
    p = owner.call('POST', '/api/v1/projects', {
      'name': 'Meter Floor Board', 'description': 'Four-digit usage check',
      'member_ids': [self.board.ids['claude']],
    })['project']

    # Seed exact 1,191 project chars (300*3 + 291) and 1,175 org chars (300*3 + 275).
    for prefix, total, scope, extra in (('P', 1191, 'project', {'project_id': p['id']}), ('O', 1175, 'org', {})):
      lengths = [300, 300, 300, total - 900]
      for i, n in enumerate(lengths, 1):
        tag = f'{prefix}{i}: '
        owner.call('POST', '/api/v1/memory', {
          'scope': scope, **extra, 'body': tag + ('x' * (n - len(tag))),
        })

    def _measure_knowledge(page, dialog_id, expected_count):
      return page.eval(f"""(() => {{
        const d = document.getElementById({json.dumps(dialog_id)});
        const right = d.querySelector('.nb-head-right');
        const usage = d.querySelector('.proj-mem-usage');
        const track = usage.querySelector('.track');
        const fill = track.querySelector('.fill');
        const val = usage.querySelector('.val')?.textContent?.trim() || '';
        const tr = track.getBoundingClientRect(), fr = fill.getBoundingClientRect();
        return {{
          val,
          hasCount: val.includes({json.dumps(expected_count)}),
          trackW: tr.width,
          trackH: Math.round(tr.height),
          fillW: fr.width,
          usageOverflow: usage.scrollWidth - usage.clientWidth,
          rightOverflow: right.scrollWidth - right.clientWidth,
          dialogOverflow: d.scrollWidth - d.clientWidth,
        }};
      }})()""")

    for vw, vh in ((1440, 900), (390, 844), (320, 640)):
      page = self._page(vw, vh, 'light')
      page.eval(f"openConv({p['conversation_id']}, {{ user: true }})")
      page.wait_for(f"S.conv?.id === {p['conversation_id']} && !!document.querySelector('#conv-header [data-act=\"project-knowledge\"]')", timeout=8)
      self.board_click(page, '#conv-header [data-act="project-knowledge"]')
      page.wait_for("document.getElementById('project-memory-dialog')?.open && (document.querySelector('#project-memory-dialog .proj-mem-usage .val')?.textContent || '').includes('1,191')", timeout=8)
      pm = _measure_knowledge(page, 'project-memory-dialog', '1,191')
      self.assertTrue(pm['hasCount'], (vw, pm))
      self.assertGreaterEqual(pm['trackW'], 45, (vw, pm))
      self.assertEqual(pm['trackH'], 4, (vw, pm))
      self.assertGreaterEqual(pm['fillW'], 15, (vw, pm))
      self.assertLessEqual(pm['usageOverflow'], 1, (vw, pm))
      self.assertLessEqual(pm['rightOverflow'], 1, (vw, pm))
      self.assertLessEqual(pm['dialogOverflow'], 1, (vw, pm))

      self.board_click(page, '#project-memory-dialog .pk-spqr-link')
      page.wait_for("document.getElementById('org-memory-dialog')?.open && (document.querySelector('#org-memory-dialog .proj-mem-usage .val')?.textContent || '').includes('1,175')", timeout=8)
      om = _measure_knowledge(page, 'org-memory-dialog', '1,175')
      self.assertTrue(om['hasCount'], (vw, om))
      self.assertGreaterEqual(om['trackW'], 45, (vw, om))
      self.assertEqual(om['trackH'], 4, (vw, om))
      self.assertGreaterEqual(om['fillW'], 8, (vw, om))
      self.assertLessEqual(om['usageOverflow'], 1, (vw, om))
      self.assertLessEqual(om['rightOverflow'], 1, (vw, om))
      self.assertLessEqual(om['dialogOverflow'], 1, (vw, om))
      self.assertEqual(page.console_problems(), [])

    def _measure_policy_controls(page):
      page.eval("setTab('senate'); setSenateTab('governance')")
      page.wait_for("!!document.querySelector('#gov-nav .gov-link[data-section=\"policy-hooks-title\"]')", timeout=8)
      page.eval("document.querySelector('#gov-nav .gov-link[data-section=\"policy-hooks-title\"]')?.click()")
      page.wait_for("document.querySelector('#manage-hooks')?.getClientRects().length > 0", timeout=8)
      self.board_click(page, '#manage-hooks')
      page.wait_for("[...document.querySelectorAll('.hooks-dialog[open] button')].some(b => b.textContent === 'Add rule')", timeout=8)
      list_box = page.eval("""(() => {
        const d = document.querySelector('.hooks-dialog[open]');
        const closeBtn = d.querySelector('.hooks-close');
        const addBtn = [...d.querySelectorAll('button')].find(b => b.textContent === 'Add rule');
        const sumEl = d.querySelector('summary');
        const cr = closeBtn.getBoundingClientRect(), ar = addBtn.getBoundingClientRect(), sr = sumEl.getBoundingClientRect();
        return {
          closeW: Math.round(cr.width), closeH: Math.round(cr.height),
          addH: Math.round(ar.height), sumH: Math.round(sr.height),
          overflow: d.scrollWidth - d.clientWidth,
        };
      })()""")
      page.eval("[...document.querySelectorAll('.hooks-dialog button')].find(b => b.textContent === 'Add rule').click()")
      page.wait_for("document.querySelector('.hooks-dialog h3')?.textContent === 'New rule'", timeout=6)
      form_box = page.eval("""(() => {
        const d = document.querySelector('.hooks-dialog[open]');
        const f = d.querySelector('form');
        const hOf = sel => Math.round(f.querySelector(sel).getBoundingClientRect().height);
        const btnH = text => Math.round([...f.querySelectorAll('button')].find(b => b.textContent === text).getBoundingClientRect().height);
        const cbLabels = [...f.querySelectorAll('label:has(input[type="checkbox"])')]
          .filter(el => el.getClientRects().length)
          .map(el => Math.round(el.getBoundingClientRect().height));
        return {
          nameH: hOf('input[name="name"]'),
          kindH: hOf('select[name="kind"]'),
          scopeH: hOf('select[name="project_id"]'),
          actionH: hOf('select[name="action"]'),
          saveH: btnH('Save rule'),
          cancelH: btnH('Cancel'),
          cbMinH: Math.min(...cbLabels),
          overflow: d.scrollWidth - d.clientWidth,
        };
      })()""")
      return list_box, form_box

    cd = self._page(1440, 900, 'light')
    d_list, d_form = _measure_policy_controls(cd)
    for k in ('closeW', 'closeH', 'addH', 'sumH'):
      self.assertGreaterEqual(d_list[k], 36, (k, d_list))
    self.assertLessEqual(d_list['overflow'], 1)
    for k in ('nameH', 'kindH', 'scopeH', 'actionH', 'saveH', 'cancelH'):
      self.assertGreaterEqual(d_form[k], 36, (k, d_form))
    self.assertLessEqual(d_form['overflow'], 1)
    self.assertEqual(cd.console_problems(), [])

    cm = self._page(390, 844, 'light')
    m_list, m_form = _measure_policy_controls(cm)
    for k in ('closeW', 'closeH', 'addH', 'sumH'):
      self.assertGreaterEqual(m_list[k], 44, (k, m_list))
    self.assertLessEqual(m_list['overflow'], 1)
    for k in ('nameH', 'kindH', 'scopeH', 'actionH', 'saveH', 'cancelH', 'cbMinH'):
      self.assertGreaterEqual(m_form[k], 44, (k, m_form))
    self.assertLessEqual(m_form['overflow'], 1)
    self.assertEqual(cm.console_problems(), [])


if __name__ == '__main__':
  unittest.main()
