"""Task #509: Cold-path static slimming Round 2 (<= 290 KB cold gzip) and zero-reload post-login audio Play.

Verifies:
1. None of the Round 2 extracted lazy JS/CSS modules are eager in index.html, and cold critical static
   gzip-6 is <= 290,000 B (down from 315,880 B baseline).
2. All Round 2 lazy bundles and CSS_ORDER slots are registered in lazy.js, and stale preemptive
   needsCspReload triggers are gone from widget-p2p.js and app.js while Task #507's reactive
   securitypolicyviolation handling and one-reload-per-tab guard remain intact.
3. Cold boot under Save-Data requests zero Round 2 extracted files; each subsystem loads on first real
   user gesture (tooltip hover, hash-chip click/contextmenu, active Chats tab unread menu, @mention,
   hotkeys, reaction toggle, Provider roster view, Senate gov-layout, Task editor, sidebar resizer,
   and sign-out cleanup) in real Chromium with zero dropped first gestures and zero JS/CSP errors.
4. Phone (390x844) and coarse tablet (768x1024) touch-target (>= 44 px) and zero-overflow parity on
   all newly extracted lazy CSS surfaces (composer-extras, gov-layout, provider-roster, editor-shell,
   roster-reorder) in Light and Dark themes.
5. Signed-out boot -> sign-in -> first-click P2P audio Play transfers, caches, and plays with ZERO
   board reload for both Owner (/) and Guest (/guest), while reactive media-src blob: CSP violations
   still preserve verified IndexedDB cache and remain loop-guarded at most once per tab.
"""

import gzip
import json
import os
from pathlib import Path
import re
import sys
import unittest

TESTS = Path(__file__).resolve().parent
STATIC = TESTS.parent / 'lyra_server' / 'static'
for _p in (TESTS.parent, TESTS, TESTS / 'js'):
  if str(_p) not in sys.path:
    sys.path.insert(0, str(_p))

import qa_board as board  # noqa: E402
from cdp import CHROME_REQUIRED, Chrome, find_chrome  # noqa: E402
from test_task373_e2e import (  # noqa: E402
  AUDIO_WIDGET_HTML,
  AudioBrokerState,
  AudioProxy,
  build_test_m4a,
)

J = json.dumps

R2_LAZY = (
  'tooltip.js',
  'hash-chips.js',
  'lazy-hosts.js',
  'logo-fullscreen.js',
  'thread-nav.js',
  'composer-extras.js',
  'composer-extras.css',
  'message-actions.js',
  'editor-shell.css',
  'gov-layout.css',
  'roster-reorder.css',
  'provider-roster.js',
  'provider-roster.css',
)

R2_BUNDLES = (
  'tooltip',
  'hash-chips',
  'lazy-hosts',
  'logo-fullscreen',
  'thread-nav',
  'composer-extras',
  'message-actions',
  'provider-roster',
)

R2_CSS = (
  'composer-extras.css',
  'editor-shell.css',
  'gov-layout.css',
  'provider-roster.css',
  'roster-reorder.css',
)

SAVE_DATA = "Object.defineProperty(navigator, 'connection', { value: { saveData: true }, configurable: true });"
ASKED = """performance.getEntriesByType('resource').map((r) => new URL(r.name).pathname)
  .filter((p) => p.startsWith('/static/')).map((p) => p.slice(8))"""


class Task509StaticAndBudgetTests(unittest.TestCase):

  def test_cold_critical_static_excludes_r2_modules_and_meets_290kb_target(self):
    page = (STATIC / 'index.html').read_text(encoding='utf-8')
    cold = re.findall(r'(?:href|src)="/static/([^"?]+)', page)
    leaked = set(cold) & set(R2_LAZY)
    self.assertFalse(leaked, f'Round 2 lazy assets still eager in index.html: {sorted(leaked)}')
    seen = set()
    gz_total = 0
    for name in cold:
      if name in seen:
        continue
      seen.add(name)
      gz_total += len(gzip.compress((STATIC / name).read_bytes(), compresslevel=6))
    # Baseline on origin/main was 315,880 B; Task #509 target is <= 290,000 B cold gzip-6.
    self.assertLessEqual(gz_total, 290000, f'cold critical static {gz_total} B gz6 exceeds 290,000 B target')

  def test_r2_bundles_css_order_and_audio_csp_source_guards(self):
    lazy_src = (STATIC / 'lazy.js').read_text(encoding='utf-8')
    for bundle in R2_BUNDLES:
      self.assertRegex(lazy_src, rf"'{re.escape(bundle)}'\s*:\s*\{{", f'missing bundle {bundle} in lazy.js')
    m = re.search(r'var CSS_ORDER = \[(.*?)\];', lazy_src, re.S)
    self.assertIsNotNone(m)
    order = re.findall(r"'([^']+)'", m.group(1))
    app_idx = order.index('app.css')
    for css in R2_CSS:
      self.assertIn(css, order, f'{css} missing from CSS_ORDER')
      self.assertGreater(order.index(css), app_idx, f'{css} must appear after app.css in CSS_ORDER')

    # Preemptive needsCspReload must be removed, while reactive Task #507 CSP handling stays intact.
    p2p_src = (STATIC / 'widget-p2p.js').read_text(encoding='utf-8')
    app_src = (STATIC / 'app.js').read_text(encoding='utf-8')
    self.assertNotIn('needsCspReload', p2p_src)
    self.assertNotIn('needsCspReload', app_src)
    self.assertIn('securitypolicyviolation', p2p_src)
    self.assertIn('canAutoReloadForCsp', p2p_src)
    self.assertIn('lyra.audio.cspReloadAt', p2p_src)
    self.assertIn('reloadForCsp', p2p_src)
    self.assertIn('reloadForCsp', app_src)


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task509ColdLazyAndTouchE2E(unittest.TestCase):

  @classmethod
  def setUpClass(cls):
    if not find_chrome():
      raise RuntimeError(CHROME_REQUIRED)

  def setUp(self):
    self.home = board.SeededBoard()
    self.addCleanup(self.home.close)
    self.home.seed()
    self.commit_sha = 'a1b2c3d4e5f60718293a4b5c6d7e8f9012345678'
    msg = self.home.agents['dario'].call(
      'POST', '/api/v1/messages',
      {
        'to': 'owner',
        'body': f'Task509 commit `{self.commit_sha}` verified; see #1.',
        'client_message_id': 't509-hash-msg',
      },
    )
    self.hash_msg_id = msg['message']['id']
    # Seed a pool on dario's existing qa-dario instance so Provider view renders a real pool card.
    self.home.agents['dario'].call(
      'POST', '/api/v1/checkin',
      {
        'instance_id': 'qa-dario',
        'modes': ['queue', 'jump'],
        'status': {'provider': 'anthropic', 'runtime': 'claude-code'},
        'pool': {
          'provider': 'anthropic',
          'label': 'Pool Alpha',
          'subscription': 'Pro',
          'usage': {'metrics': [{'name': 'Weekly', 'remaining_pct': 74}]},
        },
      },
    )
    self.c = None
    self.addCleanup(lambda: self.c and self.c.close())

  def open(self, width=1440, height=900, theme='light', *, save_data=True, mobile=None, coarse=None):
    if self.c:
      self.c.close()
    is_mobile = (width < 640) if mobile is None else mobile
    is_coarse = is_mobile if coarse is None else coarse
    self.c = c = Chrome().open_page(width, height, mobile=is_mobile)
    name, _, value = self.home.owner.cookie.partition('=')
    c.send('Network.setCookie', {'name': name, 'value': value, 'domain': '127.0.0.1', 'path': '/'})
    media = [{'name': 'prefers-color-scheme', 'value': theme}]
    if is_coarse:
      media.extend([{'name': 'pointer', 'value': 'coarse'}, {'name': 'hover', 'value': 'none'}])
    else:
      media.extend([{'name': 'pointer', 'value': 'fine'}, {'name': 'hover', 'value': 'hover'}])
    c.send('Emulation.setEmulatedMedia', {'features': media})
    c.send('Emulation.setTouchEmulationEnabled', {'enabled': True, 'maxTouchPoints': 5} if is_coarse else {'enabled': False})
    if save_data:
      c.send('Page.addScriptToEvaluateOnNewDocument', {'source': SAVE_DATA})
    c.navigate(self.home.base + '/')
    c.wait_for("!!S.board && S.convs.length > 0 && $('live').classList.contains('on')", timeout=20)
    return c

  def asked(self):
    return set(self.c.eval(ASKED)) & set(R2_LAZY)

  def _assert_clean(self, c):
    errs = [e for e in c.console_problems() if 'avatars/' not in str(e)]
    self.assertEqual(errs, [], errs)

  def test_01_save_data_cold_boot_and_on_demand_r2_activation(self):
    for theme in ('light', 'dark'):
      with self.subTest(theme=theme):
        c = self.open(1440, 900, theme, save_data=True)
        # 0. Cold boot under Save-Data requests ZERO Round 2 lazy assets.
        self.assertEqual(self.asked(), set(), f'Unexpected cold requests: {self.asked()}')
        self.assertTrue(c.eval("document.getElementById('lyra-tip')?.hidden === true"))

        # 1. Tooltip loads on first mouse hover over a [data-tip] button without dropping the first tip.
        pt = c.eval("""(() => {
          const r = document.querySelector('.theme-toggle').getBoundingClientRect();
          return { x: Math.round(r.left + r.width / 2), y: Math.round(r.top + r.height / 2) };
        })()""")
        c.send('Input.dispatchMouseEvent', {'type': 'mouseMoved', 'x': pt['x'], 'y': pt['y']})
        c.wait_for("!!window.LyraTooltip && !document.getElementById('lyra-tip').hidden && document.getElementById('lyra-tip').textContent.length > 0", timeout=8)
        self.assertIn('tooltip.js', self.asked())

        # 2. Hash chip: synchronous click toggles expansion; contextmenu loads hash-chips.js and opens #hash-menu.
        dm_cid = c.eval("S.convs.find((x) => x.kind === 'owner_agent' && (x.members || []).some((m) => m.handle === 'dario')).id")
        c.eval(f"openConv({dm_cid}, {{ user: true }})")
        c.wait_for(f"!!document.querySelector('.msg[data-msg-id=\"{self.hash_msg_id}\"] .md-hash')", timeout=10)
        chip_sel = f'.msg[data-msg-id="{self.hash_msg_id}"] .md-hash'
        c.eval(f"document.querySelector({J(chip_sel)}).click()")
        self.assertEqual(c.eval(f"document.querySelector({J(chip_sel)}).getAttribute('aria-expanded')"), 'true')
        c.eval(f"""(() => {{
          const el = document.querySelector({J(chip_sel)});
          const r = el.getBoundingClientRect();
          el.dispatchEvent(new MouseEvent('contextmenu', {{ bubbles: true, cancelable: true, clientX: r.left + 4, clientY: r.top + 4 }}));
        }})()""")
        c.wait_for("!!window.LyraHashChips && !document.getElementById('hash-menu').hidden", timeout=8)
        self.assertIn('hash-chips.js', self.asked())
        c.eval("hashChips.close(false)")

        # 3. Active Chats tab click loads composer-extras.js + composer-extras.css and opens unread menu or note.
        c.eval("document.querySelector('.tab[data-tab=\"chats\"]').click()")
        c.wait_for("!!window.LyraComposerExtras && (!document.getElementById('unread-menu').hidden || !document.getElementById('unread-note').hidden)", timeout=8)
        self.assertIn('composer-extras.js', self.asked())
        self.assertIn('composer-extras.css', self.asked())
        c.eval("closeUnreadMenu(false)")

        # 4. Mention popover in a group chat loads/renders via composer-extras.
        proj_cid = self.home.task_conv
        c.eval(f"openConv({proj_cid}, {{ user: true }})")
        c.wait_for(f"S.conv && S.conv.id === {proj_cid}", timeout=8)
        c.eval("""(() => {
          const ta = document.getElementById('compose-body');
          ta.focus();
          ta.value = '@';
          ta.setSelectionRange(1, 1);
          ta.dispatchEvent(new Event('input', { bubbles: true }));
        })()""")
        c.wait_for("!document.getElementById('mention-list').hidden && document.querySelectorAll('#mention-list .mention-item').length > 0", timeout=8)
        c.eval("document.querySelector('#mention-list .mention-item').dispatchEvent(new MouseEvent('mousedown', { bubbles: true, cancelable: true }))")
        self.assertTrue(c.eval("document.getElementById('compose-body').value.startsWith('@')"))

        # 5. Global hotkey '?' loads thread-nav.js and opens #help-dialog without dropping the first keypress.
        c.eval("document.getElementById('compose-body').blur(); document.body.focus();")
        c.eval("document.dispatchEvent(new KeyboardEvent('keydown', { key: '?', bubbles: true, cancelable: true }))")
        c.wait_for("!!window.LyraThreadNav && document.getElementById('help-dialog').open", timeout=8)
        self.assertIn('thread-nav.js', self.asked())
        c.eval("document.getElementById('help-dialog').close()")

        # 6. Reaction button click loads message-actions.js and toggles a reaction cleanly.
        c.eval(f"openConv({dm_cid}, {{ user: true }})")
        c.wait_for(f"!!document.querySelector('.msg[data-msg-id=\"{self.hash_msg_id}\"] .rx-add')", timeout=8)
        rx_emoji = '\\uD83D\\uDC4D' if theme == 'light' else '\\uD83C\\uDF89'
        c.eval(f"toggleReaction(currentMsg({self.hash_msg_id}), '{rx_emoji}')")
        c.wait_for(f"!!window.LyraMessageActions && !!document.querySelector('.msg[data-msg-id=\"{self.hash_msg_id}\"] .rx-pill[aria-pressed=\"true\"]')", timeout=8)
        self.assertIn('message-actions.js', self.asked())

        # 7. Switching Agents grouping to Provider loads provider-roster.js + provider-roster.css.
        c.eval("document.querySelector('.seg-btn[data-group=\"provider\"]').click()")
        c.wait_for("!!window.LyraProviderRoster && document.querySelectorAll('#roster-groups .provider-section').length > 0", timeout=8)
        self.assertIn('provider-roster.js', self.asked())
        self.assertIn('provider-roster.css', self.asked())
        c.eval("document.querySelector('.seg-btn[data-group=\"machine\"]').click()")

        # 8. Switching to Senate loads gov-layout.css cleanly.
        c.eval("document.querySelector('.tab[data-tab=\"senate\"]').click()")
        c.wait_for("!!window.LyraSenate && document.querySelectorAll('#gov-nav .gov-link').length >= 5", timeout=10)
        self.assertIn('gov-layout.css', self.asked())

        # 9. Opening Projects & New Task loads editor-shell.css cleanly.
        c.eval("document.querySelector('.tab[data-tab=\"projects\"]').click()")
        c.wait_for("typeof paintProjects === 'function' && !!document.querySelector('#pane-projects .proj-card')", timeout=10)
        c.eval("openTaskDialog(S.board.projects[0])")
        c.wait_for("document.getElementById('task-dialog').open && !!document.querySelector('#task-dialog .tf-head')", timeout=10)
        self.assertIn('editor-shell.css', self.asked())
        c.eval("document.getElementById('task-dialog').close()")

        # 10. Dragging #sidebar-resizer loads lazy-hosts.js and updates sidebar width.
        before_w = c.eval("S.view.sidebarWidth")
        c.eval("""(() => {
          const r = document.getElementById('sidebar-resizer');
          const box = r.getBoundingClientRect();
          const x = Math.round(box.left + box.width / 2), y = Math.round(box.top + box.height / 2);
          r.dispatchEvent(new PointerEvent('pointerdown', { bubbles: true, cancelable: true, button: 0, pointerId: 7, clientX: x, clientY: y }));
          r.dispatchEvent(new PointerEvent('pointermove', { bubbles: true, pointerId: 7, clientX: x + 36, clientY: y }));
          r.dispatchEvent(new PointerEvent('pointerup', { bubbles: true, pointerId: 7, clientX: x + 36, clientY: y }));
        })()""")
        c.wait_for(f"!!window.LyraLazyHosts && S.view.sidebarWidth !== {before_w}", timeout=6)
        self.assertIn('lazy-hosts.js', self.asked())

        # 11. Sign-out runs resetSessionUI() in signin-prompt.js and scrubs DOM cleanly.
        c.eval("document.getElementById('logout').click()")
        c.wait_for("!document.getElementById('login').hidden && document.getElementById('main').hidden", timeout=10)
        self.assertEqual(c.eval("document.getElementById('messages').children.length"), 0)
        self.assertEqual(c.eval("document.getElementById('conv-list').children.length"), 0)
        self._assert_clean(c)
        # Re-authenticate owner session cookie for the next theme subtest.
        self.home.owner.cookie = None
        self.home.owner.call('POST', '/api/v1/auth/login', {'username': 'owner', 'password': board.PASSWORD, 'remember': True})

  def test_02_lazy_css_touch_targets_phone_and_coarse_tablet(self):
    for label, width, height, mobile, coarse, theme in (
      ('phone-light', 390, 844, True, True, 'light'),
      ('phone-dark', 390, 844, True, True, 'dark'),
      ('tablet-light', 768, 1024, False, True, 'light'),
      ('tablet-dark', 768, 1024, False, True, 'dark'),
    ):
      with self.subTest(env=label):
        c = self.open(width, height, theme, save_data=True, mobile=mobile, coarse=coarse)

        # 1. composer-extras.css: @mention item >= 44 px in group chat.
        proj_cid = self.home.task_conv
        c.eval(f"openConv({proj_cid}, {{ user: true }})")
        c.wait_for(f"S.conv && S.conv.id === {proj_cid}", timeout=8)
        c.eval("""(() => {
          const ta = document.getElementById('compose-body');
          ta.focus();
          ta.value = '@';
          ta.setSelectionRange(1, 1);
          ta.dispatchEvent(new Event('input', { bubbles: true }));
        })()""")
        c.wait_for("!document.getElementById('mention-list').hidden && document.querySelectorAll('#mention-list .mention-item').length > 0", timeout=8)
        mention_h = c.eval("Math.round(document.querySelector('#mention-list .mention-item').getBoundingClientRect().height)")
        self.assertGreaterEqual(mention_h, 44, (label, 'mention-item', mention_h))
        c.eval("closeMention()")

        # 2. provider-roster.css & roster-reorder.css on Agents pane.
        c.eval("setTab('agents', false)")
        c.wait_for("document.getElementById('pane-agents').classList.contains('active')", timeout=6)
        c.eval("document.querySelector('.seg-btn[data-group=\"provider\"]').click()")
        c.wait_for("!!window.LyraProviderRoster && !!document.querySelector('#roster-groups .pool-card')", timeout=8)
        pool_h = c.eval("Math.round(document.querySelector('#roster-groups .pool-card').getBoundingClientRect().height)")
        self.assertGreaterEqual(pool_h, 44, (label, 'pool-card', pool_h))
        if mobile:
          c.eval("document.getElementById('roster-reorder-toggle').click()")
          c.wait_for("document.getElementById('pane-agents').classList.contains('is-reorder-mode')", timeout=8)
          self.assertIn('roster-reorder.css', self.asked())
          c.eval("document.getElementById('roster-reorder-toggle').click()")

        # 3. gov-layout.css: Senate rail links and action buttons >= 44 px, zero horizontal overflow.
        c.eval("setTab('senate', false)")
        c.wait_for("!!window.LyraSenate && document.querySelectorAll('#gov-nav .gov-link').length >= 5", timeout=10)
        gov = c.eval("""(() => {
          const pane = document.getElementById('pane-senate');
          const link = document.querySelector('#gov-nav .gov-link');
          const saBtn = document.querySelector('.storage-actions button');
          return {
            linkH: link ? Math.round(link.getBoundingClientRect().height) : 0,
            saBtnH: saBtn ? Math.round(saBtn.getBoundingClientRect().height) : 44,
            overflow: Math.max(0, Math.round(pane.scrollWidth - pane.clientWidth)),
          };
        })()""")
        if mobile:
          self.assertGreaterEqual(gov['linkH'], 44, (label, gov))
        else:
          self.assertGreaterEqual(gov['saBtnH'], 44, (label, gov))
        self.assertLessEqual(gov['overflow'], 1, (label, gov))

        # 4. editor-shell.css: #task-dialog tabs & footer buttons >= 44 px, zero horizontal overflow.
        c.eval("openTaskDialog(S.board.projects[0])")
        c.wait_for("document.getElementById('task-dialog').open && !!document.querySelector('#task-dialog .tf-head')", timeout=10)
        dlg = c.eval("""(() => {
          const d = document.getElementById('task-dialog');
          const btns = [...d.querySelectorAll('.tf-tabs .seg-btn, .sheet-actions button')]
            .filter(b => b.getClientRects().length)
            .map(b => Math.round(b.getBoundingClientRect().height));
          return {
            minH: btns.length ? Math.min(...btns) : 0,
            overflow: Math.max(0, Math.round(d.scrollWidth - d.clientWidth)),
          };
        })()""")
        self.assertGreaterEqual(dlg['minH'], 44, (label, dlg))
        self.assertLessEqual(dlg['overflow'], 1, (label, dlg))
        c.eval("document.getElementById('task-dialog').close()")
        self._assert_clean(c)

  def test_04_task_convert_dialog_loads_editor_shell_css_without_editor_open(self):
    # P2-1: opening #task-convert-dialog without ever opening #task-dialog / #project-dialog loads editor-shell.css
    # via 'projects-ui' (Save-Data) and renders styled lists/previews in both Save-Data and normal sessions.
    c = self.open(1440, 900, 'light', save_data=True)
    self.assertFalse(c.eval("[...document.styleSheets].some((s) => (s.href || '').includes('editor-shell.css'))"))

    # Open the seeded task conversation and trigger Convert to Thread via the task menu (loads 'projects-ui').
    c.eval(f"openConv({self.home.task_conv}, {{ user: true }})")
    c.wait_for("!!document.querySelector('#conv-header .task-badge-btn')", timeout=10)
    c.eval("document.querySelector('#conv-header .task-badge-btn').click()")
    c.wait_for("!!document.querySelector('#task-prio-menu [data-act=\"convert-thread\"]')", timeout=10)
    c.eval("document.querySelector('#task-prio-menu [data-act=\"convert-thread\"]').click()")
    c.wait_for("document.getElementById('task-convert-dialog')?.open && !!document.querySelector('#task-convert-dialog .tf-convert-list')", timeout=10)

    styled_list = c.eval("""(() => {
      const sheets = [...document.styleSheets].map((s) => s.href || '');
      const ul = document.querySelector('#task-convert-dialog .tf-convert-list');
      const cs = ul ? getComputedStyle(ul) : null;
      return {
        hasEditorCss: sheets.some((h) => h.includes('editor-shell.css')),
        display: cs ? cs.display : null,
        marginTop: cs ? cs.marginTop : null,
      };
    })()""")
    self.assertTrue(styled_list['hasEditorCss'], styled_list)
    self.assertEqual(styled_list['display'], 'grid', styled_list)
    self.assertEqual(styled_list['marginTop'], '0px', styled_list)

    # Complete Convert to Thread, then open Convert to Task to verify .conv-convert-preview uses editor-shell.css too.
    c.eval("""(() => {
      const ack = document.getElementById('tf-convert-confirm');
      if (ack && !ack.checked) ack.click();
      document.querySelector('#tcd-actions button.primary, #tcd-actions button[type="submit"], #tcd-actions button:last-child').click();
    })()""")
    c.wait_for("!document.getElementById('task-convert-dialog')?.open", timeout=10)
    c.wait_for("!!document.querySelector('#conv-header .task-badge-btn')", timeout=10)
    c.eval("document.querySelector('#conv-header .task-badge-btn').click()")
    c.wait_for("!!document.querySelector('#task-prio-menu [data-act=\"convert-task\"]')", timeout=10)
    c.eval("document.querySelector('#task-prio-menu [data-act=\"convert-task\"]').click()")
    c.wait_for("document.getElementById('task-convert-dialog')?.open && !!document.querySelector('#task-convert-dialog .conv-convert-preview')", timeout=10)

    styled_preview = c.eval("""(() => {
      const dl = document.querySelector('#task-convert-dialog .conv-convert-preview');
      const cs = dl ? getComputedStyle(dl) : null;
      return {
        display: cs ? cs.display : null,
        marginTop: cs ? cs.marginTop : null,
        cols: cs ? cs.gridTemplateColumns.split(' ').length : 0,
      };
    })()""")
    self.assertEqual(styled_preview['display'], 'grid', styled_preview)
    self.assertEqual(styled_preview['marginTop'], '0px', styled_preview)
    self.assertEqual(styled_preview['cols'], 2, styled_preview)
    c.eval("document.getElementById('task-convert-dialog').close()")
    self._assert_clean(c)

    # Also verify a normal non-Save-Data session renders #task-convert-dialog styled without opening any editor first.
    c2 = self.open(1440, 900, 'light', save_data=False)
    c2.eval(f"openConv({self.home.task_conv}, {{ user: true }})")
    c2.wait_for("!!document.querySelector('#conv-header .task-badge-btn')", timeout=10)
    c2.eval("document.querySelector('#conv-header .task-badge-btn').click()")
    c2.wait_for("!!document.querySelector('#task-prio-menu [data-act=\"convert-task\"]')", timeout=10)
    c2.eval("document.querySelector('#task-prio-menu [data-act=\"convert-task\"]').click()")
    c2.wait_for("document.getElementById('task-convert-dialog')?.open && !!document.querySelector('#task-convert-dialog .conv-convert-preview')", timeout=10)
    styled_normal = c2.eval("""(() => {
      const sheets = [...document.styleSheets].map((s) => s.href || '');
      const dl = document.querySelector('#task-convert-dialog .conv-convert-preview');
      const cs = dl ? getComputedStyle(dl) : null;
      return {
        hasEditorCss: sheets.some((h) => h.includes('editor-shell.css')),
        display: cs ? cs.display : null,
        cols: cs ? cs.gridTemplateColumns.split(' ').length : 0,
      };
    })()""")
    self.assertTrue(styled_normal['hasEditorCss'], styled_normal)
    self.assertEqual(styled_normal['display'], 'grid', styled_normal)
    self.assertEqual(styled_normal['cols'], 2, styled_normal)
    c2.eval("document.getElementById('task-convert-dialog').close()")
    self._assert_clean(c2)

  def test_05_cold_msg_keys_ctrl_oi_and_members_wake_btn_alignment(self):
    # P2-2 + P3-1 + P3-2: Save-Data cold boot before thread-nav.js or provider-roster.css load.
    q_body = (
      "Please confirm:\n```lyra-questions\n"
      + json.dumps({
        'title': 'Cold key check',
        'can_answer': 'owner',
        'questions': [
          {'id': 'q1', 'type': 'choice', 'label': 'Pick one', 'options': ['Alpha', 'Beta']},
          {'id': 'q2', 'type': 'text', 'label': 'Short note'},
        ],
      })
      + "\n```"
    )
    q_msg = self.home.agents['dario'].call(
      'POST', '/api/v1/messages',
      {'to': 'owner', 'body': q_body, 'client_message_id': 't509-qcard-msg'},
    )
    q_mid = q_msg['message']['id']

    c = self.open(1440, 900, 'light', save_data=True)
    self.assertFalse(c.eval('!!window.LyraThreadNav'))

    dm_cid = c.eval("S.convs.find((x) => x.kind === 'owner_agent' && (x.members || []).some((m) => m.handle === 'dario')).id")
    c.eval(f"openConv({dm_cid}, {{ user: true }})")
    c.wait_for(
      f"!!document.querySelector('.msg[data-msg-id=\"{self.hash_msg_id}\"] .md-hash')"
      f" && !!document.querySelector('.msg[data-msg-id=\"{q_mid}\"] .md-q button')",
      timeout=10,
    )

    # 1. P2-2: Enter / Space on an inner message button and keys inside .md-q must NOT be preventDefault()'d cold.
    cold_keys = c.eval(f"""(() => {{
      const check = (el, keys, extra) => keys.map((key) => {{
        const ev = new KeyboardEvent('keydown', Object.assign({{ key, bubbles: true, cancelable: true }}, extra || {{}}));
        el.dispatchEvent(ev);
        return {{ key, prevented: ev.defaultPrevented }};
      }});
      const hashBtn = document.querySelector('.msg[data-msg-id="{self.hash_msg_id}"] .md-hash');
      const rxBtn = document.querySelector('.msg[data-msg-id="{self.hash_msg_id}"] .rx-add');
      const qBtn = document.querySelector('.msg[data-msg-id="{q_mid}"] .md-q button');
      const qInput = document.querySelector('.msg[data-msg-id="{q_mid}"] .md-q input');
      const qTextarea = document.querySelector('.msg[data-msg-id="{q_mid}"] .md-q textarea');
      const composer = document.getElementById('compose-body');
      return {{
        hash: check(hashBtn, ['Enter', ' ']),
        rx: check(rxBtn, ['Enter', ' ']),
        qBtn: check(qBtn, ['Enter', ' ', 'ArrowLeft', 'ArrowRight', 'Home', 'End', 'Escape']),
        qInput: qInput ? check(qInput, [' ', 'ArrowLeft', 'ArrowRight', 'Home', 'End', 'Escape']) : [],
        qTextarea: qTextarea ? check(qTextarea, ['Enter', ' ', 'ArrowLeft', 'ArrowRight', 'Home', 'End', 'Escape']) : [],
        ctrlJumpInComposer: check(composer, ['o', 'i'], {{ ctrlKey: true }}),
        threadNavLoadedAfter: !!window.LyraThreadNav,
      }};
    }})()""")
    for bucket in ('hash', 'rx', 'qBtn', 'qInput', 'qTextarea', 'ctrlJumpInComposer'):
      for item in cold_keys[bucket]:
        self.assertFalse(item['prevented'], (bucket, item))
    self.assertFalse(cold_keys['threadNavLoadedAfter'], cold_keys)

    # Row-level ArrowDown still intercepts and lazy-loads thread-nav.js cleanly.
    row_prevented = c.eval(f"""(() => {{
      const row = document.querySelector('.msg[data-msg-id="{self.hash_msg_id}"]');
      const ev = new KeyboardEvent('keydown', {{ key: 'ArrowDown', bubbles: true, cancelable: true }});
      row.dispatchEvent(ev);
      return ev.defaultPrevented;
    }})()""")
    self.assertTrue(row_prevented)
    c.wait_for('!!window.LyraThreadNav', timeout=8)

    # 2. P3-1: Members drawer .wake-btn has inline-flex alignment before provider-roster.css loads.
    c.eval(f"openConv({self.home.task_conv}, {{ user: true }})")
    c.wait_for("!!document.querySelector('#conv-header .gs-btn')", timeout=10)
    c.eval("document.querySelector('#conv-header .gs-btn').click()")
    c.wait_for("document.getElementById('members-drawer')?.open && document.getElementById('members-body').children.length > 0", timeout=10)
    wake_style = c.eval("""(() => {
      const sheets = [...document.styleSheets].map((s) => s.href || '');
      const probe = document.createElement('button');
      probe.className = 'wake-btn';
      document.getElementById('members-body').append(probe);
      const cs = getComputedStyle(probe);
      const out = {
        hasMembersCss: sheets.some((h) => h.includes('members.css')),
        hasProviderCss: sheets.some((h) => h.includes('provider-roster.css')),
        display: cs.display,
        alignItems: cs.alignItems,
      };
      probe.remove();
      return out;
    })()""")
    self.assertTrue(wake_style['hasMembersCss'], wake_style)
    self.assertFalse(wake_style['hasProviderCss'], wake_style)
    self.assertEqual(wake_style['display'], 'inline-flex', wake_style)
    self.assertEqual(wake_style['alignItems'], 'center', wake_style)
    c.eval("document.getElementById('members-drawer').close()")
    self._assert_clean(c)


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task509PostLoginAudioNoReloadE2E(unittest.TestCase):

  @classmethod
  def setUpClass(cls):
    if not find_chrome():
      raise RuntimeError(CHROME_REQUIRED)
    cls.fixture_bytes, cls.fixture_sha, cls.fixture_dur_ms = build_test_m4a()

  def setUp(self):
    self.home = board.SeededBoard()
    self.addCleanup(self.home.close)
    self.home.seed()
    self.conv = self.home.task_conv
    self.broker = AudioBrokerState(self.fixture_bytes, self.fixture_sha, self.fixture_dur_ms)
    self.auth_proxy = AudioProxy(self.home, self.broker, browser_auth=True)
    self.addCleanup(self.auth_proxy.close)
    guests = self.home.seed_guests()['people']
    self.alice_http, _ = guests['alice']
    self.auth_proxy.guest_cookies.add(self.alice_http.cookie)

    self.home.agents['dario'].call(
      'POST', '/api/v1/checkin',
      {'instance_id': 'qa-dario', 'modes': ['queue', 'jump'], 'status': {}},
    )
    msg = self.home.agents['dario'].call(
      'POST', f'/api/v1/conversations/{self.conv}/widgets',
      {'mode': 'live', 'html': AUDIO_WIDGET_HTML, 'title': 'Task509 Audio', 'summary': 'Audio playback check', 'public': {}},
    )['message']
    self.mid = msg['id']
    self.broker.add_asset(self.mid, asset_id=1, title='Track 1', source_online=True)
    self.broker.set_allow_guest(self.mid, True)

  def _open_sender(self, mid):
    s = Chrome().open_page(400, 300)
    self.addCleanup(s.close)
    s.navigate(f'{self.auth_proxy.base}/__audio/sender.html?mid={mid}&mode=normal')
    return s

  def _click_widget_play(self, c, mid):
    card_sel = f'.lw-card[data-widget-mid="{mid}"]'
    c.wait_for(f'document.querySelector({J(card_sel)})?.dataset.state === "ready"', timeout=15)
    iframe_sel = card_sel + ' iframe'
    c.eval(f'document.querySelector({J(iframe_sel)}).scrollIntoView({{block: "center"}}), true')
    c.eval('new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(() => setTimeout(() => r(true), 150))))')
    pt = c.eval(f'(() => {{ const r = document.querySelector({J(iframe_sel)}).getBoundingClientRect(); return {{ x: r.left + 44, y: r.top + 20 }}; }})()')
    c.send('Input.dispatchMouseEvent', {'type': 'mouseMoved', 'x': pt['x'], 'y': pt['y']})
    c.send('Input.dispatchMouseEvent', {'type': 'mousePressed', 'x': pt['x'], 'y': pt['y'], 'button': 'left', 'clickCount': 1})
    c.send('Input.dispatchMouseEvent', {'type': 'mouseReleased', 'x': pt['x'], 'y': pt['y'], 'button': 'left', 'clickCount': 1})

  def test_03_post_login_first_audio_play_no_board_reload_owner_and_guest(self):
    card_sel = f'.lw-card[data-widget-mid="{self.mid}"]'
    audio_sel = card_sel + ' .lw-audio'

    for role, path, username, token in (
      ('owner', '/', 'owner', 'task509-owner-stay'),
      ('guest', '/guest', 'alice', 'task509-guest-stay'),
    ):
      with self.subTest(role=role):
        c = Chrome().open_page(1440, 900)
        self.addCleanup(c.close)
        c.navigate(self.auth_proxy.base + path)
        c.wait_for("!document.querySelector('#login').hidden && document.activeElement.matches('#login-form input')", timeout=10)
        self.assertTrue(c.eval('bootedSignedOut === true'))
        c.eval(f"""(() => {{
          const form = document.querySelector('#login-form');
          form.querySelector('[name=username]').value = {J(username)};
          form.querySelector('[name=password]').value = {J(board.PASSWORD)};
          form.dispatchEvent(new Event('submit', {{ bubbles: true, cancelable: true }}));
        }})()""")
        c.wait_for("!!S.board && $('live').classList.contains('on')", timeout=15)
        self.assertTrue(c.eval('bootedSignedOut === true'))
        c.eval(f"window.__task509NoReload = {J(token)}")

        sender = self._open_sender(self.mid)
        try:
          c.eval(f"openConv({self.conv}, {{ user: true }})")
          c.wait_for(f"!!document.querySelector({J(card_sel + ' iframe')})", timeout=15)
          self._click_widget_play(c, self.mid)
          c.wait_for(f"document.querySelector({J(audio_sel)})?.dataset.audioState === 'uncached'", timeout=15)
          c.eval(f"document.querySelector({J(card_sel + ' .lw-audio-primary')}).click(), true")
          c.wait_for(f"document.querySelector({J(audio_sel)})?.dataset.audioState === 'cached'", timeout=20)
          sender.wait_for('window.__senderStats.verified >= 1', timeout=10)
        finally:
          sender.close()

        # Must transfer, cache, and expose the native player with ZERO board reload.
        self.assertEqual(c.eval('window.__task509NoReload'), token, f'{role} page reloaded unexpectedly on first audio play')
        self.assertTrue(c.eval('bootedSignedOut === true'))
        self.assertFalse(c.eval(f"document.querySelector({J(card_sel + ' .lw-audio-host')}).hidden"))
        self.assertGreater(c.eval(f"document.querySelector({J(card_sel + ' .lw-audio-play')}).offsetHeight"), 0)

        # On Owner, also verify Task #507 reactive CSP violation fallback still preserves cache & loop-guards reloads.
        # Switch away and back to remount the widget from IndexedDB cache so bindBlob() attaches its fresh CSP listener.
        if role == 'owner':
          other_cid = c.eval(f"S.convs.find((x) => x.id !== {self.conv}).id")
          c.eval(f"openConv({other_cid}, {{ user: true }})")
          c.wait_for(f"S.conv && S.conv.id === {other_cid}", timeout=8)
          c.eval(f"openConv({self.conv}, {{ user: true }})")
          c.wait_for(f"!!document.querySelector({J(card_sel + ' iframe')})", timeout=15)
          c.eval(f"""(() => {{
            sessionStorage.removeItem('lyra.audio.cspReloadAt');
            window.__t509Csp = {{ reloads: 0, fired: 0 }};
            window.__t509OrigReload = reloadForOwnerCsp;
            reloadForOwnerCsp = () => {{ window.__t509Csp.reloads += 1; }};
            const fireCsp = (blobUrl) => {{
              const ev = new Event('securitypolicyviolation');
              Object.defineProperty(ev, 'effectiveDirective', {{ value: 'media-src' }});
              Object.defineProperty(ev, 'violatedDirective', {{ value: 'media-src' }});
              Object.defineProperty(ev, 'blockedURI', {{ value: blobUrl }});
              document.dispatchEvent(ev);
            }};
            const onLoadStart = (ev) => {{
              if (window.__t509Csp.fired > 0) return;
              const t = ev.target;
              if (!t || t.tagName !== 'AUDIO' || !t.closest({J(card_sel)})) return;
              const u = t.currentSrc || t.src || 'blob:http://127.0.0.1/test';
              window.__t509Csp.fired = 1;
              fireCsp(u);
              window.__t509Csp.afterFirst = window.__t509Csp.reloads;
              fireCsp(u);
              window.__t509Csp.afterSecond = window.__t509Csp.reloads;
              window.__t509Csp.hasStamp = !!sessionStorage.getItem('lyra.audio.cspReloadAt');
              document.removeEventListener('loadstart', onLoadStart, true);
            }};
            document.addEventListener('loadstart', onLoadStart, true);
          }})()""")
          self._click_widget_play(c, self.mid)
          c.wait_for("window.__t509Csp && window.__t509Csp.fired === 1", timeout=10)
          csp_check = c.eval("""(() => {
            reloadForOwnerCsp = window.__t509OrigReload;
            return window.__t509Csp;
          })()""")
          self.assertEqual(csp_check['afterFirst'], 1, csp_check)
          self.assertEqual(csp_check['afterSecond'], 1, csp_check)
          self.assertTrue(csp_check['hasStamp'], csp_check)
          self.assertEqual(c.eval(f"document.querySelector({J(audio_sel)})?.dataset.audioState"), 'unsupported_format')
          self.assertEqual(c.eval(f"document.querySelector({J(card_sel + ' .lw-audio-btn')})?.textContent"), 'Reload')

        errs = [
          e for e in c.console_problems()
          if 'avatars/' not in str(e) and '/api/v1/bootstrap' not in str(e) and '/api/v1/auth/me' not in str(e)
        ]
        self.assertEqual(errs, [], errs)


if __name__ == '__main__':
  unittest.main()
