# =============================================================================
# test_js_modules.py: Tests for the zero-dependency board modules in static/.
#   - static hygiene: no HTML-string sinks in the modules or app.js, and the
#     live web.CSP allows only what KaTeX needs (inline style attributes)
#   - engine tests (tests/js/test_engine.js) under JavaScriptCore `jsc` or Node
#   - browser tests in headless Chrome when LYRA_BROWSER_TESTS=1, served with
#     the live Lyra CSP header: the DOM suite (tests/js/test_dom.js) and a CSP
#     probe proving KaTeX renders while unsafe scripts and styles are blocked
#   (the wired board end to end lives in test_board_e2e.py)
# =============================================================================

import html
from http.server import SimpleHTTPRequestHandler
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from urllib.parse import parse_qs, urlsplit

SERVER = Path(__file__).resolve().parents[1]
STATIC = SERVER / 'lyra_server' / 'static'
JS = SERVER / 'tests' / 'js'
MODULES = ['brand.js', 'lazy.js', 'markdown.js', 'imgpop.js', 'store.js', 'avatar.js', 'lifecycle.js', 'work-pop.js', 'board.js', 'board-extra.js', 'reactions.js', 'worldmap.js', 'recent-views.js', 'connect-prompt.js', 'work-inspector.js', 'skills.js', 'memory-notebook.js', 'agent-memory.js', 'float-shell.js', 'comments.js', 'task-timeline.js', 'task-gantt.js', 'pins.js', 'viewport-zoom.js', 'chat-swipe.js', 'compact-runs.js', 'quick-choices.js']
SCANNED = MODULES + ['screen-start.js', 'screen-nav.js', 'screen-control.js', 'screen-live.js', 'screen-capsule.js', 'screen-interact.js', 'screen-view.js', 'shared-drafts.js', 'alert-dialog.js', 'favorites.js', 'select.js', 'tooltip.js', 'members.js', 'task-load.js', 'hash-chips.js', 'longpress.js', 'senate.js', 'roster-reorder.js', 'agent-menu.js', 'app.js', 'guest-admin.js', 'spend.js', 'federation.js', 'scroll-spy.js',
                     'projects-ui.js', 'avatar-editor.js', 'signin-controls.js', 'signin-prompt.js', 'quick-switcher.js', 'widgets.js',
                     'widget-hdf5.js', 'widget-hdf5-worker.js',
                     'chat-menus.js', 'message-details.js', 'agent-details.js', 'editor-shell.js', 'wakeups-modal.js', 'calendar.js',
                     'touch-selection.js', 'ref-tips.js', 'notifications.js', 'thread-search.js', 'chat-tabs-drag.js', 'dm-notice.js',
                     'lazy-hosts.js', 'logo-fullscreen.js', 'thread-nav.js', 'composer-extras.js', 'message-actions.js']
JSC = '/System/Library/Frameworks/JavaScriptCore.framework/Versions/Current/Helpers/jsc'
RESULT_RE = re.compile(r'<pre id="lyra-result">(.*?)</pre>', re.S)

sys.path.insert(0, str(SERVER))
sys.path.insert(0, str(JS))
import cdp  # noqa: E402
from browser_fixtures import BrowserHTTPServer, bind_for_chrome  # noqa: E402
from lyra_server.mcp import MCP_PROVIDERS  # noqa: E402
from lyra_server.web import CSP  # noqa: E402  (read-only: the CSP the server sends)

CHROMES = cdp.CHROME_CANDIDATES


def lazy_bundles(lazy_src):
  """Bundle -> its files from BUNDLES in lazy.js, the shared ones (needs, Task #478) first."""
  out = {}
  for m in re.finditer(r"'([a-z0-9-]+)':\s*\{([^}]*)js:\s*\[([^\]]*)\]", lazy_src, re.S):
    needs = re.search(r"needs:\s*\[([^\]]*)\]", m.group(2))
    out[m.group(1)] = re.findall(r"'([^']+)'", (needs.group(1) + ',' if needs else '') + m.group(3))
  return out


def csp_directives(policy=CSP):
  out = {}
  for part in policy.split(';'):
    bits = part.split()
    if bits:
      out[bits[0]] = bits[1:]
  return out


def engine_command():
  files = [str(JS / 'harness.js')] + [str(STATIC / m) for m in MODULES] + \
    [str(JS / 'fixtures' / name) for name in ('question_specs.js', 'mention_routing.js')] + \
    [str(JS / 'test_engine.js'), str(JS / 'run_engine.js')]
  if os.path.exists(JSC):
    return [JSC] + files
  node = shutil.which('node')
  if node:
    return [node, str(JS / 'run_node.js')] + files
  return None


def find_chrome():
  return cdp.find_chrome(CHROMES)


def dump_dom(cmd):
  # A failed browser's children can keep capture pipes open long after it exits.
  # Wait on the browser itself and read its output from files, even on failure.
  with tempfile.TemporaryFile() as stdout, tempfile.TemporaryFile() as stderr:
    try:
      proc = subprocess.run(cmd, stdout=stdout, stderr=stderr, timeout=30)
    except OSError as exc:
      raise RuntimeError(f'cannot launch headless Chrome ({cmd[0]}): {exc}') from exc
    except subprocess.TimeoutExpired as exc:
      raise RuntimeError('headless Chrome did not complete --dump-dom within 30s') from exc
    stderr.seek(0)
    errors = stderr.read().decode('utf-8', 'replace')[-1500:]
    if proc.returncode:
      raise RuntimeError(f'headless Chrome exited with code {proc.returncode}:\n{errors}')
    stdout.seek(0)
    return stdout.read().decode('utf-8', 'replace'), errors


def parse_result(text, marker='LYRA_JS_RESULT '):
  lines = [ln for ln in text.splitlines() if ln.startswith(marker)]
  if not lines:
    raise AssertionError('no result line in output:\n' + text[-2000:])
  return json.loads(lines[-1][len(marker):])


def failures(result):
  return [f"{r['name']}: {r.get('error')}" for r in result['results'] if not r['ok']]


class StaticHygieneTests(unittest.TestCase):

  SINKS = ('innerHTML', 'outerHTML', 'insertAdjacentHTML', 'document.write', 'eval(', 'new Function',
           "setAttribute('style'", 'setAttribute("style"')

  def test_modules_never_parse_html_strings(self):
    for name in SCANNED:
      src = (STATIC / name).read_text(encoding='utf-8')
      for sink in self.SINKS:
        with self.subTest(module=name, sink=sink):
          self.assertNotIn(sink, src)

  def test_work_pop_overrides_the_browsers_popover_overflow(self):
    # .work-pop is a popover; the browser's own popover style gives it overflow: auto, and its hover bridge (::before, inset -8px)
    # then makes the popover itself scroll around the body's own scroll: two vertical scrollbars (Task #263).
    css = (STATIC / 'work-pop.css').read_text()
    rule = re.search(r'\.work-pop \{[^}]*position: fixed[^}]*\}', css)
    self.assertIsNotNone(rule)
    self.assertIn('overflow: clip', rule.group(0))
    self.assertNotIn('overflow: auto', rule.group(0))
    self.assertRegex(css, r'\.work-pop::before \{ content: ""; position: absolute; inset: -8px;')
    self.assertRegex(css, r'\.work-pop-body \{[^}]*overflow-y: auto')

  def test_rail_grid_items_never_take_a_percentage_min_height(self):
    # A rail card fills its .rail-group row through the grid's default stretch. A percentage min-height on a grid item
    # is cyclic: WebKit latches the expanded row height and never shrinks the group after a collapse (Task #265).
    def grid_item(selector):
      last = re.split(r'\s*[>+~]\s*|\s+', selector.strip())[-1]
      return '.rail-card' in last or '.rail-group' in last or re.search(r'\.rail-group\s*>\s*\*$', selector.strip())
    checked = 0
    for path in sorted(STATIC.glob('*.css')):
      css = re.sub(r'/\*.*?\*/', '', path.read_text(encoding='utf-8'), flags=re.S)
      for selectors, body in re.findall(r'([^{}]+)\{([^{}]*)\}', css):
        for selector in selectors.split(','):
          if not grid_item(selector):
            continue
          checked += 1
          with self.subTest(file=path.name, selector=selector.strip()):
            self.assertIsNone(re.search(r'(?:^|;)\s*min-height:\s*[\d.]+%', body))
    self.assertGreater(checked, 0)
    self.assertRegex((STATIC / 'app.css').read_text(), r'\.rail-group \{ display: grid;')

  def test_modules_never_set_event_handler_attributes(self):
    for name in SCANNED:
      src = (STATIC / name).read_text(encoding='utf-8')
      self.assertIsNone(re.search(r"setAttribute\(\s*['\"]on", src), name)

  # The board makes no request outside its own origin: no CDN, font, map tile or analytics URL in
  # any shipped file (the SVG namespace is an identifier, not a request).
  URL_RE = re.compile(r'(?:https?:|[\'"(\s])//([a-z0-9-]+(?:\.[a-z0-9-]+)+)', re.I)
  ALLOWED_HOSTS = {'www.w3.org'}
  WRITING_SCRIPTS = ('CJK', 'HIRAGANA', 'KATAKANA', 'HANGUL', 'BOPOMOFO', 'CYRILLIC', 'ARABIC', 'HEBREW', 'THAI',
                     'DEVANAGARI', 'FULLWIDTH', 'IDEOGRAPHIC')

  def shipped(self):
    return [p for p in sorted(STATIC.iterdir()) if p.suffix in ('.js', '.css', '.html', '.svg')]

  # The sign-in page names the open-source repository: a link and prompt text, never a request.
  REPO_URL = 'https://github.com/WilliamRo/lyra'
  # The connect prompt builder shows only the documented DeepSeek Anthropic base URL example as plain text.
  DEEPSEEK_ANTHROPIC_URL = 'https://api.deepseek.com/anthropic'
  # Guest origin inline validation shows only a placeholder RFC 2606 origin example in error copy.
  GUEST_ORIGIN_EXAMPLE_URL = 'https://lyra.example'
  # External storage setup form shows only an RFC 2606 WebDAV address placeholder example.
  EXTERNAL_STORE_EXAMPLE_URL = 'https://nas.example/dav'

  def test_static_files_make_no_external_requests(self):
    for p in self.shipped():
      src = p.read_text(encoding='utf-8')
      allowed = set(self.ALLOWED_HOSTS)
      if p.name == 'index.html':
        allowed.update({'github.com', '127.0.0.1'})
        with self.subTest(file=p.name, check='repo link'):
          for m in re.finditer(r'https://github\.com[^\s"<),]*', src):
            self.assertEqual(m.group(0), self.REPO_URL)
          for m in re.finditer(r'<a\b[^>]*href="https?://[^"]*"[^>]*>', src):
            self.assertIn('rel="noopener noreferrer"', m.group(0))
            self.assertIn('target="_blank"', m.group(0))
          self.assertNotRegex(src, r'(?:src|srcset|action|poster|data)="https?://')   # links only
      elif p.name == 'connect-prompt.js':
        allowed.add('api.deepseek.com')
        with self.subTest(file=p.name, check='deepseek example url'):
          found = [m.group(0) for m in re.finditer(r"https?://[^\s'\"`),`]+", src)]
          self.assertTrue(found)
          for u in found:
            self.assertEqual(u, self.DEEPSEEK_ANTHROPIC_URL)
      elif p.name == 'guest-admin.js':
        allowed.add('lyra.example')
        with self.subTest(file=p.name, check='guest origin example url'):
          found = [m.group(0) for m in re.finditer(r"https?://[^\s'\"`),`]+", src)]
          self.assertIn(self.GUEST_ORIGIN_EXAMPLE_URL, found)
          for u in found:
            self.assertIn(u, {self.GUEST_ORIGIN_EXAMPLE_URL, 'http://www.w3.org/2000/svg', 'https://\\u2026'})
      elif p.name == 'senate.js':
        allowed.add('nas.example')
        with self.subTest(file=p.name, check='external store example url'):
          found = [m.group(0) for m in re.finditer(r"https?://[^\s'\"`),`]+", src)]
          self.assertIn(self.EXTERNAL_STORE_EXAMPLE_URL, found)
          for u in found:
            self.assertIn(u, {self.EXTERNAL_STORE_EXAMPLE_URL, 'http://www.w3.org/2000/svg'})
      hosts = {m.group(1).lower() for m in self.URL_RE.finditer(src)} - allowed
      with self.subTest(file=p.name):
        self.assertEqual(hosts, set())
        if p.suffix == '.css':
          self.assertNotIn('url(', src)                 # no remote fonts or images outside vendored KaTeX
          self.assertNotIn('@import', src)
      for call in ('fetch(', 'EventSource(', 'XMLHttpRequest', 'WebSocket(', 'sendBeacon('):
        for m in re.finditer(re.escape(call) + r"\s*['\"`]([^'\"`]*)", src):
          with self.subTest(file=p.name, call=call):
            self.assertTrue(m.group(1).startswith('/'), m.group(0))     # same-origin paths only

  def test_index_has_no_inline_handlers_scripts_or_styles(self):
    src = (STATIC / 'index.html').read_text(encoding='utf-8')
    self.assertIsNone(re.search(r'\son[a-z]+\s*=', src, re.I))
    self.assertIsNone(re.search(r'\sstyle\s*=', src, re.I))
    self.assertNotIn('<style', src)
    for m in re.finditer(r'<script\b([^>]*)>(.*?)</script>', src, re.S):
      self.assertIn('src=', m.group(1))                  # every script is an external same-origin file
      self.assertEqual(m.group(2).strip(), '')
    scripts = re.findall(r'<script[^>]*src="([^"]+)"', src)
    stripped = [urlsplit(u).path for u in scripts]
    self.assertIn('/static/lazy.js', stripped)
    self.assertEqual(stripped[-1:], ['/static/app.js'])
    for deferred in ('/static/worldmap.js', '/static/vendor/katex/katex.min.js', '/static/guest-admin.js',
                     '/static/work-inspector.js', '/static/agent-memory.js', '/static/task-timeline.js',
                     '/static/task-gantt.js', '/static/memory-notebook.js', '/static/connect-prompt.js',
                     '/static/members.js', '/static/imgpop.js', '/static/float-shell.js', '/static/alert-dialog.js', '/static/comments.js',
                     '/static/memory-citations.js', '/static/task-load.js', '/static/pins.js',
                     '/static/longpress.js', '/static/senate.js', '/static/roster-reorder.js',
                     '/static/viewport-zoom.js', '/static/viewport-zoom.css', '/static/work-pop.js', '/static/agent-menu.js',
                     '/static/skills.js', '/static/skills.css',
                     '/static/chat-swipe.js', '/static/chat-swipe.css',
                     '/static/federation.js', '/static/federation.css',
                     '/static/compact-runs.js', '/static/compact-runs.css',
                     '/static/quick-choices.js', '/static/quick-choices.css',
                     '/static/widget-files.js', '/static/widget-hdf5.js', '/static/widget-hdf5-worker.js',
                     '/static/chat-menus.js', '/static/message-details.js', '/static/message-details.css',
                     '/static/agent-details.js', '/static/agent-details.css', '/static/editor-shell.js', '/static/board-extra.js', '/static/select.js',
                     '/static/wakeups-modal.js', '/static/wakeups-modal.css',
                     '/static/calendar.js', '/static/calendar.css',
                     '/static/touch-selection.js', '/static/ref-tips.js', '/static/notifications.js',
                     '/static/thread-search.js', '/static/thread-search.css',
                     '/static/chat-tabs-drag.js', '/static/dm-notice.js', '/static/dm-notice.css',
                     '/static/favorites.js', '/static/favorites.css',
                     '/static/signin-prompt.css', '/static/projects-ui.css', '/static/pins.css',
                     '/static/tooltip.js', '/static/hash-chips.js', '/static/lazy-hosts.js', '/static/logo-fullscreen.js',
                     '/static/thread-nav.js', '/static/composer-extras.js', '/static/composer-extras.css', '/static/message-actions.js',
                     '/static/editor-shell.css', '/static/gov-layout.css', '/static/roster-reorder.css',
                     '/static/provider-roster.js', '/static/provider-roster.css'):
      self.assertNotIn(deferred, stripped, f'{deferred} must be lazy-loaded, not eager in index.html')

  def test_public_share_assets_stay_out_of_the_board(self):
    index = (STATIC / 'index.html').read_text(encoding='utf-8')
    # The shared stamper indexes every .js/.css file. Only the Owner UI is a board bundle.
    lazy = (STATIC / 'lazy.js').read_text(encoding='utf-8').split('/* LYRA_ASSET_VERSIONS_END */', 1)[1]
    self.assertNotIn('widget-share', index)
    for suffix in ('js', 'css'):
      self.assertNotIn('widget-share.' + suffix, lazy)
      self.assertIn('widget-share-ui.' + suffix, lazy)

  def test_static_asset_version_stamps_are_current(self):
    repo_root = SERVER.parent
    sys.path.insert(0, str(repo_root / 'scripts'))
    try:
      import stamp_static_versions
      ok, changed = stamp_static_versions.stamp_static(STATIC, check=True)
      self.assertTrue(ok, f'Stale static version stamps in {changed}; run scripts/stamp_static_versions.py')
    finally:
      if str(repo_root / 'scripts') in sys.path:
        sys.path.remove(str(repo_root / 'scripts'))

  def test_cold_critical_static_byte_budget(self):
    import gzip
    import hashlib
    src = (STATIC / 'index.html').read_text(encoding='utf-8')
    refs = re.findall(r'(?:href|src)="(/static/[^"]+)"', src)
    self.assertGreater(len(refs), 10)
    gz_bytes = 0
    seen = set()
    for ref in refs:
      parsed = urlsplit(ref)
      rel = parsed.path[len('/static/'):]
      qs = parse_qs(parsed.query)
      self.assertIn('v', qs, f'{ref} must carry a ?v=<8hex> content stamp')
      v = qs['v'][0]
      data = (STATIC / rel).read_bytes()
      self.assertEqual(v, hashlib.sha256(data).hexdigest()[:8], f'stale ?v= hash on {ref}')
      if rel not in seen:
        seen.add(rel)
        gz_bytes += len(gzip.compress(data, compresslevel=6))
    # M4 Phase 1A cold critical static budget: <= 350 KB gz (down from 526 KB gz).
    self.assertLessEqual(gz_bytes, 350 * 1024, f'cold critical static {gz_bytes / 1024:.1f} KB gz exceeds 350 KB gz')

  def test_lazy_bundles_have_no_unhandled_cross_bundle_globals(self):
    # Static closure check: any deferred JS file referencing a top-level symbol declared in another
    # deferred JS file must either share the same lazy bundle or have an explicit runtime loader hook.
    lazy_src = (STATIC / 'lazy.js').read_text(encoding='utf-8')
    # Parse bundle -> js list directly from BUNDLES in lazy.js.
    bundles = lazy_bundles(lazy_src)
    self.assertGreaterEqual(len(bundles), 13)
    shared = ['board-extra.js', 'select.js', 'editor-shell.js', 'lazy-hosts.js']
    self.assertEqual(bundles['members'], shared + ['task-load.js', 'members.js'])
    self.assertEqual(bundles['task-load'], shared + ['task-load.js', 'members.js'])

    deferred_files = sorted({f for files in bundles.values() for f in files if not f.startswith('vendor/')})
    decls = {}
    for fn in deferred_files:
      src = (STATIC / fn).read_text(encoding='utf-8')
      top = set(re.findall(r'^(?:async\s+)?(?:function|const|let|var)\s+([A-Za-z_$][A-Za-z0-9_$]*)', src, re.M))
      ns = set(re.findall(r'(?:root|window)\.(Lyra[A-Za-z0-9_]+)\s*=', src))
      decls[fn] = top | ns

    # Explicitly wired runtime cross-bundle dependencies (loaded together via app.js / openOrgMemory).
    allowed_cross = {
      # Screen navigation loads each destination first. Joined threads are an optional privacy guard.
      ('screen-control.js', 'screen-start.js'): {'LyraScreenStart'},  # openPanel loads the picker first
      ('screen-nav.js', 'calendar.js'): {'LyraCalendar'},
      ('screen-nav.js', 'projects-ui.js'): {'showTaskHistory', 'revealTask'},
      ('screen-nav.js', 'quick-switcher.js'): {'LyraQuickSwitcher'},  # find awaits the chosen bundle
      ('screen-nav.js', 'thread-search.js'): {'LyraThreadSearch'},
      ('screen-nav.js', 'federation.js'): {'LyraFederation'},
      ('screen-control.js', 'federation.js'): {'LyraFederation'},
      # Task #561: the server's switch decides which of the two modules a page loads, never both.
      ('screen-control.js', 'screen-live.js'): {'LyraScreen'},
      ('screen-live.js', 'screen-control.js'): {'LyraScreen'},
      ('screen-live.js', 'screen-start.js'): {'LyraScreenStart'},  # openPanel loads the history first
      ('screen-live.js', 'calendar.js'): {'LyraCalendar'},  # only with an open calendar
      ('screen-live.js', 'federation.js'): {'LyraFederation'},
      ('screen-live.js', 'screen-scene.js'): {'LyraScreenScene'},  # board() loads screen-draw first
      ('screen-live.js', 'screen-chalk.js'): {'LyraScreenChalk'},
      ('screen-live.js', 'screen-pen.js'): {'LyraScreenPen'},  # draw() loads screen-pen first
      ('screen-live.js', 'screen-interact.js'): {'LyraScreenInteract'},  # Wave A loads screen-interact lazily
      ('screen-interact.js', 'calendar.js'): {'LyraCalendar'},  # Escape closes open calendar
      ('app.js', 'screen-interact.js'): {'LyraScreenInteract'},  # reload paints persisted staged card bar after lazy load
      # Task #565: the group of each needs screen-paint.js, so it is there first.
      ('screen-live.js', 'screen-view.js'): {'LyraScreenView'},  # shoot() loads screen-view first
      ('screen-scene.js', 'screen-paint.js'): {'LyraScreenPaint'},  # framed() is called by the pen and the view alone
      ('screen-view.js', 'screen-paint.js'): {'LyraScreenPaint'},
      ('screen-view.js', 'calendar.js'): {'LyraCalendar'},  # only with an open calendar
      ('lazy-hosts.js', 'screen-control.js'): {'LyraScreen'},  # widget input, only when either module is there
      ('lazy-hosts.js', 'screen-live.js'): {'LyraScreen'},
      ('senate.js', 'hooks-admin.js'): {'LyraHooksAdmin'},  # accessed after await MOD.lazy.load('hooks-admin')
      ('agent-memory.js', 'memory-notebook.js'): {'LyraMemoryNotebook'},
      ('agent-memory.js', 'skills.js'): {'LyraSkills'},  # ensureAgentMemoryDrawer() awaits ensureMemoryNotebook()
      ('memory-citations.js', 'memory-notebook.js'): {'LyraMemoryNotebook'},
      ('memory-citations.js', 'longpress.js'): {'LyraLongPress'},  # optional EXCLUDED_SELECTOR with inline fallback
      ('roster-reorder.js', 'longpress.js'): {'LyraLongPress'},  # optional EXCLUDED_SELECTOR with inline fallback
      ('chat-swipe.js', 'longpress.js'): {'LyraLongPress'},  # optional cancel on lock, guarded when unloaded
      # Task #341: a joined-org thread exists only once federation.js has loaded; every call is optional-chained.
      ('chat-swipe.js', 'federation.js'): {'LyraFederation'},
      ('members.js', 'memory-citations.js'): {'openOrgMemory'},  # guarded via lazyOpenOrgMemory fallback
      # Task #246: the Senate notebooks moved into the lazy senate bundle; the call is typeof-guarded (no-op unloaded).
      ('memory-citations.js', 'senate-panel.js'): {'invalidateOrgNotebooks'},
      ('senate-panel.js', 'connect-prompt.js'): {'LyraConnectPrompt'},  # awaited via ensureConnectPrompt()
      # typeof-guarded, and ensureMemoryNotebook() loads memory-citations before the notebooks mount
      ('senate-panel.js', 'memory-citations.js'): {'nbSharedAdapters', 'refreshOpenOrgDialog'},
      ('senate-panel.js', 'memory-notebook.js'): {'LyraMemoryNotebook'},
      ('work-pop.js', 'viewport-zoom.js'): {'LyraViewportZoom'},
      ('atrium.js', 'atrium-runway.js'): {'LyraRunway'},  # Task #514: checked first, else load('atrium-runway')
      # Task #440: a widget frame's Space is forwarded only on a zoomed board (viewport-zoom.js loaded); guarded otherwise.
      ('widgets.js', 'viewport-zoom.js'): {'LyraViewportZoom'},
      # Project cards are called via fedHost only inside paintProjects. taskProject is a dataset key.
      ('federation.js', 'projects-ui.js'): {'renderProjectCard', 'taskProject'},
      # Task #352: a joined chat's pinned bar is made only after host.ensurePins() loaded the pins bundle (root.LyraPins checked).
      ('federation.js', 'pins.js'): {'LyraPins'},
      # Task #353: a joined chat's comments controller is made only after host.ensureComments() loaded the bundle.
      ('federation.js', 'comments.js'): {'LyraComments'},
      ('comments.js', 'float-shell.js'): {'LyraFloatShell'},
      ('projects-ui.js', 'guest-admin.js'): {'LyraGuestAdmin'},  # optional, falls back to the Guests tab
      ('projects-ui.js', 'task-watchdog.js'): {'LyraTaskWatchdog'},  # after load('task-watchdog')
      # Task #478: openEditor awaits projects-ui.js before editTask and editProject; the two resets are optional calls.
      ('editor-shell.js', 'projects-ui.js'): {'editProject', 'editTask', 'resetProjectDialog', 'resetTaskDialog'},
      # Task #478: a rule and a row builder of the same name, no dependency.
      ('board-extra.js', 'projects-ui.js'): {'historyButton'},
      # Task #478: applyProjectUpdate repaints an open Projects pane, only when projects-ui.js is there.
      ('avatar-editor.js', 'projects-ui.js'): {'refreshProjectAvatar'},
      # Task #486: /task opens editor-shell.js first (openPanel) and gives the typed title back when it does not load.
      ('quick-refs.js', 'editor-shell.js'): {'openEditor'},
      # Task #478: Convert in the task menu opens projects-ui.js first (openPanel).
      ('chat-menus.js', 'projects-ui.js'): {'runConvertTaskFlow'},
      # ensureMembers loads both files before the editor opens. Reverse reads require an open editor.
      ('projects-ui.js', 'members.js'): {'freshMemberProject', 'memberPickers', 'mountChatNotification', 'setMemberPicker'},
      ('projects-ui.js', 'task-load.js'): {'canRouteTask', 'intakeFilter', 'mountTaskAssignment', 'showIntakeEmpty',
                                          'stopTaskAssignment', 'taskAssignment'},
      ('members.js', 'projects-ui.js'): {'conflictTask'},
      ('task-load.js', 'projects-ui.js'): {'editingTask', 'taskProject'},
      # Guarded until ensureMemoryNotebook has loaded both dependencies.
      ('projects-ui.js', 'memory-citations.js'): {'projectMemory', 'projectMemorySection', 'syncProjectMemory'},
      ('projects-ui.js', 'memory-notebook.js'): {'LyraMemoryNotebook'},
      # Timeline rendering follows ensureTaskTimeline. Gantt is loaded with the timeline read.
      ('projects-ui.js', 'task-timeline.js'): {'LyraTaskTimeline'},
      ('projects-ui.js', 'task-history.js'): {'historyPane', 'prepareHistoryCI', 'renderTaskHistory'},
      ('projects-ui.js', 'task-gantt.js'): {'LyraTaskGantt'},
      ('task-history.js', 'projects-ui.js'): {'historyTask', 'loadTaskHistory'},
      # Task #395: optional Atrium tile lookup for pinned widgets, guarded when atrium.js is unloaded.
      ('members.js', 'atrium.js'): {'LyraAtrium'},
      ('widgets.js', 'atrium.js'): {'LyraAtrium'},
      # Task #413: lazy widget editor loaded on Edit/Reopen click and guarded when unloaded.
      ('widgets.js', 'widget-editor.js'): {'LyraWidgetEditor'},
      ('widgets.js', 'widget-history-modal.js'): {'LyraWidgetHistory'},
      ('widgets.js', 'widget-share-ui.js'): {'LyraWidgetShare'},  # after await LyraLazy.load('widget-share-ui')
      # Task #422 Phase 1: lazy local file bridge loaded on demand from widgets.js.
      ('widgets.js', 'widget-files.js'): {'LyraWidgetFiles'},
      # Task #422 Phase 2: lazy HDF5 worker controller loaded on demand from widgets.js.
      ('widgets.js', 'widget-hdf5.js'): {'LyraWidgetHdf5'},
      # ensureQuickRefs is invoked by the switcher, after its label helper is available.
      ('quick-switcher.js', 'quick-refs.js'): {'LyraQuickRefs'},
      ('quick-refs.js', 'quick-switcher.js'): {'quickConvLabel'},
      # Task #480: /wakeups in quick-refs.js awaits MOD.lazy.load('wakeups-modal') before calling LyraWakeupsModal.open().
      ('quick-refs.js', 'wakeups-modal.js'): {'LyraWakeupsModal'},
      # Task #500: touch-selection.js optionally cancels active longpress and delegates remote-thread touches to federation.js;
      # 'segment' is Intl.Segmenter.prototype.segment / SegmentData.segment property name, no cross-bundle dependency.
      ('touch-selection.js', 'longpress.js'): {'LyraLongPress'},
      ('touch-selection.js', 'federation.js'): {'LyraFederation'},
      ('touch-selection.js', 'task-load.js'): {'segment'},
      # Task #500: ref-tips.js checks optional typeof-guarded projectMemory cache from memory-citations.js.
      ('ref-tips.js', 'memory-citations.js'): {'projectMemory'},
    }
    for bname, bfiles in bundles.items():
      bset = set(bfiles)
      for fn in bfiles:
        if fn.startswith('vendor/'):
          continue
        src = (STATIC / fn).read_text(encoding='utf-8')
        # Strip // line comments before symbol scanning so prose mentions do not false-positive.
        code_only = re.sub(r'//[^\n]*', '', src)
        for other, syms in decls.items():
          if other in bset:
            continue
          allowed = allowed_cross.get((fn, other), set())
          used = {s for s in syms if len(s) >= 4 and re.search(rf'\b{re.escape(s)}\b', code_only)} - allowed
          self.assertEqual(used, set(),
                           f'lazy bundle {bname!r} ({fn}) references deferred symbols from {other}: {sorted(used)}')

  def test_lazy_bundles_have_no_bare_startup_listeners(self):
    # Deferred JS files load after DOMContentLoaded/load have already fired; any startup listener
    # must check document.readyState instead of registering a bare DOMContentLoaded/window load hook.
    lazy_src = (STATIC / 'lazy.js').read_text(encoding='utf-8')
    bundles = lazy_bundles(lazy_src)
    deferred_files = sorted({f for files in bundles.values() for f in files if not f.startswith('vendor/')})
    self.assertGreaterEqual(len(deferred_files), 13)

    dcl_re = re.compile(r"""addEventListener\s*\(\s*['"]DOMContentLoaded['"]""")
    win_load_re = re.compile(
      r"""(?:window|document|self|globalThis)\s*(?:\.\s*addEventListener\s*\(\s*['"]load['"]|\.\s*onload\s*=)""")
    ready_guard_re = re.compile(r"""document\.readyState\s*(?:===|!==|==|!=)\s*['"](?:loading|complete)['"]""")

    for fn in deferred_files:
      src = (STATIC / fn).read_text(encoding='utf-8')
      code = re.sub(r'/\*.*?\*/', '', src, flags=re.S)
      code = re.sub(r'//[^\n]*', '', code)
      if dcl_re.search(code):
        self.assertRegex(
          code, ready_guard_re,
          f'deferred file {fn} registers a bare DOMContentLoaded listener without checking document.readyState')
      if win_load_re.search(code):
        self.assertRegex(
          code, ready_guard_re,
          f'deferred file {fn} registers a bare window/document load listener without checking document.readyState')

    # Verify canonical CSS_ORDER in lazy.js covers every lazy CSS file and preserves original index.html order.
    order_m = re.search(r'var\s+CSS_ORDER\s*=\s*\[([^\]]+)\]', lazy_src, re.S)
    self.assertIsNotNone(order_m, 'lazy.js must define CSS_ORDER')
    css_order = re.findall(r"'([^']+)'", order_m.group(1))
    lazy_css = sorted({f for m in re.finditer(r"css:\s*\[([^\]]*)\]", lazy_src, re.S)
                       for f in re.findall(r"'([^']+)'", m.group(1))})
    for rel in lazy_css:
      self.assertIn(rel, css_order, f'lazy CSS {rel} missing from lazy.js CSS_ORDER')
    app_idx = css_order.index('app.css')
    self.assertLess(css_order.index('vendor/katex/katex.min.css'), app_idx)
    self.assertLess(css_order.index('imgpop.css'), app_idx)
    for after in ('guest.css', 'members.css', 'work-inspector.css', 'agent-memory.css', 'skills.css',
                  'comments.css', 'task-timeline.css', 'task-gantt.css', 'senate.css'):
      self.assertGreater(css_order.index(after), app_idx)

  def test_lazy_bundle_form_submits_have_eager_guards(self):
    # Static form IDs whose submit handlers live in deferred bundles must have an eager
    # capture-phase submit preventDefault() guard in app.js so early submits don't reload the page.
    lazy_src = (STATIC / 'lazy.js').read_text(encoding='utf-8')
    app_src = (STATIC / 'app.js').read_text(encoding='utf-8')
    html_src = (STATIC / 'index.html').read_text(encoding='utf-8')
    app_code = re.sub(r'/\*.*?\*/', '', app_src, flags=re.S)
    app_code = re.sub(r'//[^\n]*', '', app_code)

    guard_sets = {}
    for m in re.finditer(r'(LAZY_[A-Z0-9_]*FORMS)\s*=\s*new\s+Set\(\s*\[([^\]]*)\]\s*\)', app_code, re.S):
      guard_sets[m.group(1)] = set(re.findall(r"'([^']+)'", m.group(2)))
    self.assertTrue(guard_sets, 'app.js must declare eager LAZY_*_FORMS guard sets')
    for set_name in guard_sets:
      matched = re.search(
        rf"document\.addEventListener\(\s*['\"]submit['\"][\s\S]{{0,300}}?{re.escape(set_name)}\.has\([\s\S]{{0,120}}?preventDefault\(\)[\s\S]{{0,120}}?,\s*true\s*\)",
        app_code,
      )
      self.assertIsNotNone(
        matched,
        f'app.js guard set {set_name} must be wired to a capture-phase document submit preventDefault() listener',
      )
    guarded_forms = {fid for ids in guard_sets.values() for fid in ids}

    deferred_files = sorted({
      f for files in lazy_bundles(lazy_src).values() for f in files if not f.startswith('vendor/')
    })
    form_submits = []
    for fn in deferred_files:
      src = (STATIC / fn).read_text(encoding='utf-8')
      code = re.sub(r'/\*.*?\*/', '', src, flags=re.S)
      code = re.sub(r'//[^\n]*', '', code)
      for fm in re.finditer(r"""(?:\$|document\.getElementById)\(\s*['"]([^'"]+)['"]\s*\)\s*(?:\?\.)?\s*\.addEventListener\(\s*['"]submit['"]""", code):
        form_id = fm.group(1)
        form_submits.append((fn, form_id))
        self.assertIn(f'id="{form_id}"', html_src, f'{fn} binds submit on #{form_id} which is not in index.html')
        self.assertIn(form_id, guarded_forms, f'{fn} binds submit on #{form_id} without an eager guard in app.js')
    self.assertTrue(form_submits)

  def test_ui_text_is_english(self):
    import unicodedata
    files = self.shipped() + sorted(JS.glob('*.js')) + sorted((JS / 'qa').glob('*.js'))
    for p in files:
      src = p.read_text(encoding='utf-8')
      if p.name == 'reaction-picker.js':
        # Task #451: the emoji table holds Chinese search words. They are matched, never shown (test_task451_e2e).
        table = src[src.index('  var DATA = ['):src.index('  ].map(')]
        self.assertGreater(len(table), 1000)
        src = src.replace(table, '')
      if p.name == 'quick-choices.js':
        # Task #466: section 1 matches how agents word a choice in Chinese. It has no UI text; the pills are section 2.
        rules = src[src.index('// --- 1.'):src.index('// --- 2.')]
        self.assertNotIn('h(', re.sub(r'\w+h\(', '', rules))
        src = src.replace(rules, '')
      foreign = sorted({ch for ch in src if ord(ch) > 0x2FF
                        and any(s in unicodedata.name(ch, '') for s in self.WRITING_SCRIPTS)})
      with self.subTest(file=p.name):
        self.assertEqual(foreign, [])

  def test_live_csp_allows_katex_style_attributes_only(self):
    d = csp_directives()
    self.assertEqual(d.get('default-src'), ["'none'"])
    self.assertEqual(d.get('script-src'), ["'self'"])            # no inline, eval or remote scripts
    self.assertEqual(d.get('style-src'), ["'self'"])
    self.assertEqual(d.get('style-src-elem'), ["'self'"])        # no <style> elements or remote sheets
    self.assertEqual(d.get('style-src-attr'), ["'unsafe-inline'"])  # KaTeX sizing attributes only
    self.assertEqual(d.get('font-src'), ["'self'"])              # vendored KaTeX fonts
    self.assertNotIn('script-src-attr', d)                        # falls back to script-src 'self'
    for name, values in d.items():
      if name != 'style-src-attr':
        self.assertNotIn("'unsafe-inline'", values, name)
      self.assertNotIn("'unsafe-eval'", values, name)

  def test_vendored_katex_is_present_and_licensed(self):
    k = STATIC / 'vendor' / 'katex'
    for rel in ('katex.min.js', 'katex.min.css', 'LICENSE'):
      self.assertTrue((k / rel).is_file(), rel)
    self.assertTrue(list((k / 'fonts').glob('*.woff2')))

  def test_vendored_h5wasm_is_present_and_licensed(self):
    import gzip
    import hashlib
    h = STATIC / 'vendor' / 'h5wasm'
    for rel in ('h5wasm.js', 'h5wasm.wasm.gz', 'LICENSE'):
      p = h / rel
      self.assertTrue(p.is_file(), rel)
      self.assertLessEqual(p.stat().st_size, 2 * 1024 * 1024, rel)
    gz = (h / 'h5wasm.wasm.gz').read_bytes()
    wasm = gzip.decompress(gz)
    self.assertEqual(wasm[:8], b'\x00asm\x01\x00\x00\x00')
    lic = (h / 'LICENSE').read_text(encoding='utf-8')
    self.assertIn('Lyra modification notice', lic)
    self.assertIn('HDF5', lic)
    self.assertTrue('National Institute of Standards and Technology' in lic or 'NIST' in lic)
    gz_sha8 = hashlib.sha256(gz).hexdigest()[:8]
    ctrl_src = (STATIC / 'widget-hdf5.js').read_text(encoding='utf-8')
    self.assertIn(f"WASM_GZ_HASH = '{gz_sha8}'", ctrl_src)


@unittest.skipUnless(engine_command(), 'no JavaScript engine (jsc or node) available')
class EngineTests(unittest.TestCase):

  def test_engine_suite(self):
    cases = json.loads((JS / 'fixtures' / 'memory_citations.json').read_text(encoding='utf-8'))
    with tempfile.TemporaryDirectory() as tmp:
      probe = Path(tmp) / 'citation_tokens.js'
      probe.write_text('test("memory citation tokens", function () {\n'
                       + json.dumps(cases) + '.forEach(function (row) {\n'
                       '  var ids = [];\n'
                       '  function visit(tokens) { tokens.forEach(function (t) {\n'
                       '    if (t.t === "memoryref") ids.push(t.id);\n'
                       '    if (t.children) visit(t.children);\n'
                       '  }); }\n'
                       '  visit(LyraMarkdown.parseInline(row[0]));\n'
                       '  assert.deep(ids, row[1]);\n});\n});', encoding='utf-8')
      command = engine_command()
      command.insert(-1, str(probe))
      brands = Path(tmp) / 'oauth_providers.js'
      brands.write_text('test("OAuth providers have board marks", function () {\n'
                        + json.dumps([key for key in MCP_PROVIDERS if key != 'mcp'])
                        + '.forEach(key => assert.ok(LyraBrand.PROVIDERS.includes(key), key));\n'
                        'assert.eq(LyraBrand.providerName("mcp"), "Remote MCP");\n});', encoding='utf-8')
      command.insert(-1, str(brands))
      out = subprocess.run(command, capture_output=True, text=True, timeout=120)
    result = parse_result(out.stdout + out.stderr)
    self.assertGreater(result['total'], 20)
    self.assertEqual(failures(result), [])


class _StaticHandler(SimpleHTTPRequestHandler):
  extensions_map = {**SimpleHTTPRequestHandler.extensions_map, '.js': 'text/javascript',
                    '.woff2': 'font/woff2', '.css': 'text/css'}

  def __init__(self, *args, **kwargs):
    super().__init__(*args, directory=str(SERVER), **kwargs)

  def end_headers(self):
    u = urlsplit(self.path)
    if u.path.endswith('.html'):
      mode = parse_qs(u.query).get('csp', ['live'])[0]
      if mode != 'off':                       # 'off' only for phone.html visual QA framing
        self.send_header('Content-Security-Policy', CSP)
    self.send_header('X-Content-Type-Options', 'nosniff')
    self.send_header('Cache-Control', 'no-store')
    super().end_headers()

  def log_message(self, *_args):
    pass


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run browser tests')
class BrowserTests(unittest.TestCase):

  @classmethod
  def setUpClass(cls):
    cls.chrome = find_chrome()
    if not cls.chrome:
      raise RuntimeError(cdp.CHROME_REQUIRED)
    cls.httpd = bind_for_chrome(BrowserHTTPServer, ('127.0.0.1', 0), _StaticHandler)
    cls.base = f'http://127.0.0.1:{cls.httpd.server_address[1]}'
    cls.thread = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
    cls.thread.start()
    cls.profile = tempfile.mkdtemp(prefix='lyra-chrome-')

  @classmethod
  def tearDownClass(cls):
    cls.httpd.shutdown()
    cls.httpd.server_close()
    cdp.remove_profile(cls.profile)

  def run_page(self, page='browser.html', size='1280,800'):
    cmd = [self.chrome, '--headless=new', '--disable-gpu', '--no-first-run', '--no-default-browser-check',
           '--disable-extensions',
           '--blink-settings=primaryPointerType=4,availablePointerTypes=4,primaryHoverType=2,availableHoverTypes=2',
           f'--user-data-dir={self.profile}', f'--window-size={size}',
           '--virtual-time-budget=15000', '--dump-dom', f'{self.base}/tests/js/{page}?csp=live']
    if sys.platform.startswith('linux'):
      cmd.insert(1, '--no-sandbox')
    dom, errors = dump_dom(cmd)
    m = RESULT_RE.search(dom)
    self.assertIsNotNone(m, 'browser produced no result:\n' + dom[-1500:] + errors)
    return json.loads(html.unescape(m.group(1)))

  def test_browser_suite_under_live_csp(self):
    r = self.run_page()
    self.assertEqual(failures(r), [])
    self.assertGreater(r['total'], 30)
    self.assertEqual(r['csp'], [], 'KaTeX and the modules must render without CSP violations')

  def test_live_csp_allows_katex_and_blocks_unsafe_scripts_and_styles(self):
    r = self.run_page('csp_probe.html')
    f = r['flags']
    # i. Allowed: KaTeX output and inline style attributes (style-src-attr 'unsafe-inline').
    self.assertTrue(f['katexRendered'], r)
    self.assertTrue(f['katexStyleApplied'], r)
    self.assertTrue(f['styleAttrApplied'], r)
    # ii. Blocked: inline <script>, inline handlers, eval, data: scripts and <style> elements.
    for flag in ('inlineScript', 'handler', 'evalRan', 'dataScript', 'styleElemApplied'):
      self.assertFalse(f[flag], flag)
    directives = [v['directive'] for v in r['csp']]
    self.assertFalse(any(d.startswith('style-src-attr') for d in directives), r['csp'])
    self.assertTrue(any(d.startswith('style-src') for d in directives), r['csp'])        # the <style> element
    self.assertGreaterEqual(sum(d.startswith('script-src') for d in directives), 3, r['csp'])

  def test_mobile_viewport(self):
    r = self.run_page(size='390,844')
    self.assertEqual(failures(r), [])


if __name__ == '__main__':
  unittest.main()
