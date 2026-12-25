"""Task #470 Train 1 ("Fast"): scoped comment highlights, idle quick-switcher prefetch, instant Ctrl+K, calmer search."""

import json
import os
from pathlib import Path
import re
import statistics
import sys
import time
import unittest

TESTS = Path(__file__).resolve().parent
STATIC = TESTS.parent / 'lyra_server' / 'static'
for _p in (TESTS.parent, TESTS, TESTS / 'js'):
  if str(_p) not in sys.path:
    sys.path.insert(0, str(_p))

import qa_board as board  # noqa: E402
import qa_shots  # noqa: E402
import test_board_e2e as board_e2e  # noqa: E402
from cdp import Chrome  # noqa: E402

COLORS = ('amber', 'peach', 'rose', 'lilac', 'sky', 'mint')
STATES = ('deep', 'hover', 'active', 'draft', 'under')


def _strip_css_comments(src: str) -> str:
  return re.sub(r'/\*[\s\S]*?\*/', '', src)


class Task470Train1StaticTests(unittest.TestCase):

  def test_no_bare_highlight_rules_in_static_css(self):
    # Every ::highlight(...) rule in any static CSS file must be scoped (never bare ::highlight(...)).
    bare = []
    for path in sorted(STATIC.glob('*.css')):
      css = _strip_css_comments(path.read_text(encoding='utf-8'))
      for m in re.finditer(r'([^{}]+)\{', css):
        prelude = m.group(1)
        if '::highlight(' not in prelude:
          continue
        for sel in prelude.split(','):
          s = sel.strip()
          if s.startswith('::highlight('):
            bare.append(f'{path.name}: {s}')
    self.assertEqual(bare, [], f'Bare ::highlight() rules trigger full-page restyle on dialog/chat switches: {bare}')

    # Verify comments.css defines every resting, state, and link rule under .has-hl.
    comments_css = _strip_css_comments((STATIC / 'comments.css').read_text(encoding='utf-8'))
    for color in COLORS:
      self.assertIn(f'.has-hl::highlight(lyra-comment-{color})', comments_css)
      self.assertIn(f'.has-hl ::highlight(lyra-comment-{color})', comments_css)
      self.assertIn(f'.has-hl a::highlight(lyra-comment-{color})', comments_css)
      for state in STATES:
        self.assertIn(f'.has-hl::highlight(lyra-comment-{color}-{state})', comments_css)
        self.assertIn(f'.has-hl ::highlight(lyra-comment-{color}-{state})', comments_css)

  def test_quick_switcher_prefetch_first_load_css_and_debounce(self):
    lazy_src = (STATIC / 'lazy.js').read_text(encoding='utf-8')
    m = re.search(r'var\s+IDLE_PREFETCH\s*=\s*\[([^\]]+)\]', lazy_src)
    self.assertIsNotNone(m)
    prefetch = re.findall(r"'([^']+)'", m.group(1))
    self.assertIn('quick-switcher', prefetch)
    self.assertNotIn('quick-refs', prefetch)

    html = (STATIC / 'index.html').read_text(encoding='utf-8')
    self.assertIn('/static/quick-switcher.css?v=', html)
    self.assertLess(html.index('/static/app.css?v='), html.index('/static/quick-switcher.css?v='))
    self.assertNotIn('quick-refs.js', html)

    qs_src = (STATIC / 'quick-switcher.js').read_text(encoding='utf-8')
    self.assertIn('REMOTE_DEBOUNCE_MS = 90', qs_src)


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task470Train1ChromeE2E(unittest.TestCase):
  click = board_e2e.WiredBoardTests.board_click
  key = staticmethod(board_e2e.WiredBoardTests.board_key)

  def setUp(self):
    self.board = board.SeededBoard()
    self.addCleanup(self.board.close)
    self.board.seed()
    self.proxy = board.QAProxy(self.board)
    self.addCleanup(self.proxy.close)

  def _open(self, *, save_data=False, hold=()):
    c = Chrome().open_page(1440, 900)
    self.addCleanup(c.close)
    if save_data:
      c.send('Page.addScriptToEvaluateOnNewDocument', {
        'source': "Object.defineProperty(navigator, 'connection', { value: { saveData: true }, configurable: true });",
      })
    gates = {}
    for path in hold:
      ev = self.proxy.qa.hold_next(path, method='GET')
      self.addCleanup(ev.set)
      gates[path] = ev
    qa_shots._start(c, self.proxy.base)
    c.wait_for("currentTab() === 'chats' && $('live').classList.contains('on')", timeout=10)
    return c, gates

  def _post(self, body, conv=None):
    cid = conv or self.board.conv['gem']
    return self.board.owner.call('POST', f'/api/v1/conversations/{cid}/messages', {'body': body})['message']

  def _comment(self, mid, quote, body='Note', color='amber'):
    return self.board.owner.call('POST', f'/api/v1/messages/{mid}/comments', {
      'anchor_kind': 'body',
      'quote_text': quote,
      'body': body,
      'highlight_color': color,
    })['thread']

  def test_01_comments_css_speed_ratio_and_has_hl_toggle(self):
    m_hl = self._post('Scoped highlight parity sentence with a [link](https://example.com) inside.')
    m_plain = self._post('Plain message without any inline comment threads.')
    tid = self._comment(m_hl['id'], 'highlight parity', 'Check highlight', 'amber')['id']

    c, _ = self._open()
    cid = self.board.conv['gem']
    c.eval(f'openConv({cid}, {{user: true}})')
    c.wait_for(f"!!document.querySelector('#messages .msg[data-msg-id=\"{m_hl['id']}\"] .msg-body.has-hl')", timeout=10)
    c.wait_for("LyraLazy.isLoaded('comments')", timeout=10)

    # Only the commented message's .msg-body has .has-hl, and CSS.highlights holds the resting highlight.
    state = c.eval(f"""(() => {{
      const hl = document.querySelector('#messages .msg[data-msg-id="{m_hl["id"]}"] .msg-body');
      const plain = document.querySelector('#messages .msg[data-msg-id="{m_plain["id"]}"] .msg-body');
      return {{
        hlClass: hl.classList.contains('has-hl'),
        plainClass: plain.classList.contains('has-hl'),
        highlights: [...CSS.highlights.keys()],
      }};
    }})()""")
    self.assertTrue(state['hlClass'])
    self.assertFalse(state['plainClass'])
    self.assertIn('lyra-comment-amber', state['highlights'])

    # Verify .has-hl actually paints visible highlight pixels over the quoted range.
    rect = c.eval("""(() => {
      const h = CSS.highlights.get('lyra-comment-amber');
      const r = [...h][0].getBoundingClientRect();
      return { x: r.x, y: r.y, width: r.width, height: r.height };
    })()""")
    shot_on = c.send('Page.captureScreenshot', {'format': 'png', 'clip': {**rect, 'scale': 1}})['data']
    c.eval(f"document.querySelector('#messages .msg[data-msg-id=\"{m_hl['id']}\"] .msg-body').classList.remove('has-hl'); true")
    shot_off = c.send('Page.captureScreenshot', {'format': 'png', 'clip': {**rect, 'scale': 1}})['data']
    c.eval(f"document.querySelector('#messages .msg[data-msg-id=\"{m_hl['id']}\"] .msg-body').classList.add('has-hl'); true")
    self.assertNotEqual(shot_on, shot_off, '.has-hl must paint visible comment highlight pixels')

    # Opening the thread switches the highlight to active while preserving .has-hl.
    c.eval(f'commentsUI.openThreadById({m_hl["id"]}, {tid})')
    c.wait_for("CSS.highlights.has('lyra-comment-amber-active')", timeout=6)
    self.assertTrue(c.eval(f"document.querySelector('#messages .msg[data-msg-id=\"{m_hl['id']}\"] .msg-body').classList.contains('has-hl')"))

    # Speed ratio: opening and closing an empty dialog with comments.css enabled must be <= 2.5x vs disabled,
    # even on a large DOM (~3,000 elements) that previously triggered full-page restyle under bare ::highlight().
    timing = c.eval("""(() => {
      const host = document.createElement('div');
      host.id = 't470-dom-load';
      host.style.display = 'block';
      const frag = document.createDocumentFragment();
      for (let i = 0; i < 600; i++) {
        const row = document.createElement('div');
        row.className = 'conv-item';
        row.innerHTML = '<span><em>item</em><b>' + i + '</b><u>meta</u><i>tag</i></span>';
        frag.appendChild(row);
      }
      host.appendChild(frag);
      document.body.appendChild(host);

      const dlg = document.createElement('dialog');
      document.body.appendChild(dlg);
      const sheet = [...document.styleSheets].find(s => s.href && s.href.includes('comments.css'));
      if (!sheet) return { error: 'no comments.css' };

      const measure = (disabled) => {
        sheet.disabled = disabled;
        document.body.offsetHeight;
        const samples = [];
        for (let i = 0; i < 9; i++) {
          const t0 = performance.now();
          dlg.showModal();
          dlg.getBoundingClientRect();
          dlg.close();
          dlg.getBoundingClientRect();
          samples.push(performance.now() - t0);
        }
        return samples.slice(2); // drop 2 warm-up runs
      };

      const withCss = measure(false);
      const withoutCss = measure(true);
      sheet.disabled = false;
      dlg.remove();
      host.remove();
      return { withCss, withoutCss };
    })()""")
    self.assertNotIn('error', timing)
    med_with = statistics.median(timing['withCss'])
    med_without = max(statistics.median(timing['withoutCss']), 0.5)
    ratio = med_with / med_without
    self.assertLessEqual(
      ratio, 2.5,
      f'comments.css dialog restyle ratio {ratio:.2f}x exceeds 2.5x '
      f'(with={med_with:.2f} ms, without={med_without:.2f} ms)',
    )

    # Dismissing the comment removes .has-hl and clears the highlight.
    self.board.owner.call('PATCH', f'/api/v1/comments/{tid}', {'dismissed': True})
    c.wait_for(
      f"!document.querySelector('#messages .msg[data-msg-id=\"{m_hl['id']}\"] .msg-body').classList.contains('has-hl')"
      " && !CSS.highlights.has('lyra-comment-amber') && !CSS.highlights.has('lyra-comment-amber-active')",
      timeout=8,
    )

    # Switching to another chat leaves zero stale .has-hl elements.
    c.eval(f'openConv({self.board.task_conv}, {{user: true}})')
    c.wait_for(f'S.conv?.id === {self.board.task_conv}', timeout=8)
    self.assertEqual(c.eval("document.querySelectorAll('.has-hl').length"), 0)
    self.assertEqual(c.console_problems(), [])

  def test_02_idle_prefetch_and_ctrl_k_latency(self):
    c, _ = self._open()
    # 1b: quick-switcher preloads on idle without pressing Ctrl+K; quick-refs stays on demand.
    c.wait_for("LyraLazy.isLoaded('quick-switcher')", timeout=10)
    self.assertFalse(c.eval("LyraLazy.isLoaded('quick-refs')"))

    # Measure Ctrl+K open-to-next-frame across 5 clean closed-to-open cycles (capture keydown -> rAF).
    c.eval("""(() => {
      window.__qsOpenMs = [];
      document.addEventListener('keydown', (ev) => {
        if ((ev.ctrlKey || ev.metaKey) && ev.key.toLowerCase() === 'k') {
          const t0 = performance.now();
          requestAnimationFrame(() => {
            if ($('qs-dialog').open) window.__qsOpenMs.push(performance.now() - t0);
          });
        }
      }, true);
      return true;
    })()""")
    for i in range(5):
      self.assertFalse(c.eval("$('qs-dialog').open"))
      self.key(c, 'k', 75, modifiers=2)
      c.wait_for(f"$('qs-dialog').open && document.activeElement === $('qs-input') && window.__qsOpenMs.length === {i + 1}", timeout=4)
      self.key(c, 'Escape', 27)
      c.wait_for("!$('qs-dialog').open", timeout=4)
    open_ms = c.eval("window.__qsOpenMs")
    med_open = statistics.median(open_ms)
    self.assertLessEqual(med_open, 50.0, f'Ctrl+K median open-to-frame {med_open:.1f} ms > 50 ms ({open_ms})')

    # Measure list draw cost per keystroke (<= 8 ms median), then verify double-Escape closes when non-empty.
    self.key(c, 'k', 75, modifiers=2)
    c.wait_for("$('qs-dialog').open && document.activeElement === $('qs-input')", timeout=4)
    draw_ms = c.eval("""(() => {
      const inp = $('qs-input');
      const samples = [];
      for (const q of ['g', 'ge', 'gem', 'p', 'pr', 'pro', 'proj']) {
        inp.value = q;
        const t0 = performance.now();
        LyraQuickSwitcher.renderQuick();
        samples.push(performance.now() - t0);
      }
      return samples;
    })()""")
    med_draw = statistics.median(draw_ms)
    self.assertLessEqual(med_draw, 8.0, f'Quick switcher list draw median {med_draw:.2f} ms > 8 ms ({draw_ms})')

    # First Escape on non-empty <input type="search"> clears text; second Escape closes the dialog.
    self.key(c, 'Escape', 27)
    c.wait_for("$('qs-input').value === ''", timeout=3)
    if c.eval("$('qs-dialog').open"):
      self.key(c, 'Escape', 27)
    c.wait_for("!$('qs-dialog').open", timeout=4)
    self.assertEqual(c.console_problems(), [])

  def test_03_slow_network_first_ctrl_k_preserves_typing_and_blocks_composer_leak(self):
    c, gates = self._open(save_data=True, hold=('/static/quick-switcher.js',))
    cid = self.board.conv['gem']
    c.eval(f'openConv({cid}, {{user: true}})')
    c.wait_for(f"S.conv?.id === {cid} && !$('compose-body').disabled", timeout=8)
    self.assertFalse(c.eval("LyraLazy.isLoaded('quick-switcher')"))

    # Focus the message composer first (worst case: stray typing/Enter would send a chat message).
    c.eval("$('compose-body').focus(); $('compose-body').value = ''; true")
    self.assertEqual(c.eval("document.activeElement.id"), 'compose-body')
    with self.proxy.qa.lock:
      sent_before = sum(1 for r in self.proxy.qa.log if r['method'] == 'POST' and '/messages' in r['path'])

    # Press Ctrl+K while quick-switcher.js is held: dialog opens immediately with skeleton rows & focus.
    self.key(c, 'k', 75, modifiers=2)
    c.wait_for(
      "$('qs-dialog').open && $('qs-dialog').dataset.qsLoading === '1' && document.activeElement === $('qs-input')",
      timeout=4,
    )
    snap = c.eval("""(() => ({
      skels: document.querySelectorAll('#qs-list .qs-skel').length,
      display: getComputedStyle($('qs-dialog')).display,
      hint: document.querySelector('#qs-dialog .qs-hint').textContent,
    }))()""")
    self.assertGreaterEqual(snap['skels'], 3, snap)
    self.assertEqual(snap['display'], 'flex', snap)

    # Type "gem" and press Enter BEFORE quick-switcher.js arrives.
    c.send('Input.insertText', {'text': 'gem'})
    self.key(c, 'Enter', 13)
    time.sleep(0.15)
    still_loading = c.eval("""(() => ({
      open: $('qs-dialog').open,
      loading: $('qs-dialog').dataset.qsLoading,
      qsVal: $('qs-input').value,
      composeVal: $('compose-body').value,
    }))()""")
    self.assertTrue(still_loading['open'], 'Enter while loading must not close #qs-dialog')
    self.assertEqual(still_loading['loading'], '1')
    self.assertEqual(still_loading['qsVal'], 'gem')
    self.assertEqual(still_loading['composeVal'], '', 'typing after Ctrl+K must never leak into composer')
    with self.proxy.qa.lock:
      sent_during = sum(1 for r in self.proxy.qa.log if r['method'] == 'POST' and '/messages' in r['path'])
    self.assertEqual(sent_during, sent_before, 'Enter while loading must not send any message')

    # Release quick-switcher.js: input "gem" is preserved, placeholders replaced with matching results.
    gates['/static/quick-switcher.js'].set()
    c.wait_for("LyraLazy.isLoaded('quick-switcher') && !$('qs-dialog').dataset.qsLoading", timeout=8)
    c.wait_for(f"!!document.querySelector('#qs-list [data-qs-key=\"agent:{self.board.ids['gem']}\"]')", timeout=5)
    self.assertEqual(c.eval("$('qs-input').value"), 'gem')
    self.assertEqual(c.eval("document.querySelectorAll('#qs-list .qs-skel').length"), 0)

    # Now Enter opens Gem cleanly.
    self.key(c, 'Enter', 13)
    c.wait_for("!$('qs-dialog').open && $('conv-header').textContent.includes('Gem')", timeout=8)
    self.assertEqual(c.eval("$('compose-body').value"), '')
    self.assertEqual(c.console_problems(), [])

  def test_04_calmer_search_filters_previous_rows_at_90ms_and_renders_once(self):
    m_alpha = self._post('zephyr alpha telemetry check')
    m_omega = self._post('zephyr omega telemetry check')

    c, _ = self._open()
    cid = self.board.conv['gem']
    c.wait_for("LyraLazy.isLoaded('quick-switcher')", timeout=10)

    # Install a controllable stub for /api/v1/messages/search and /api/v1/widgets/search.
    c.eval(f"""(() => {{
      const realFetch = window.fetch;
      window.__qsCalls = [];
      window.__qsHold = false;
      window.__qsGates = {{ msg: null, widget: null }};
      const allWidgets = [
        {{ message_id: 9901, conversation_id: {cid}, display_name: 'Zephyr Alpha', custom_name: 'Zephyr Alpha', title: 'Zephyr Alpha', mode: 'static', ended: false, floatable: true }},
        {{ message_id: 9902, conversation_id: {cid}, display_name: 'Zephyr Omega', custom_name: 'Zephyr Omega', title: 'Zephyr Omega', mode: 'static', ended: false, floatable: true }},
      ];
      window.fetch = function (url, init) {{
        const s = String(url?.url || url);
        if (s.includes('/api/v1/widgets/search')) {{
          const q = new URL(s, location.origin).searchParams.get('q') || '';
          window.__qsCalls.push({{ kind: 'widget', q, t: performance.now() }});
          const resBody = {{ results: allWidgets.filter(w => w.display_name.toLowerCase().includes(q.toLowerCase())) }};
          const reply = () => new Response(JSON.stringify(resBody), {{ status: 200, headers: {{ 'Content-Type': 'application/json' }} }});
          if (!window.__qsHold) return Promise.resolve(reply());
          return new Promise((resolve) => {{ window.__qsGates.widget = () => resolve(reply()); }});
        }}
        if (s.includes('/api/v1/messages/search')) {{
          const q = new URL(s, location.origin).searchParams.get('q') || '';
          window.__qsCalls.push({{ kind: 'msg', q, t: performance.now() }});
          if (!window.__qsHold) return realFetch.call(this, url, init);
          const p = realFetch.call(this, url, init);
          return new Promise((resolve) => {{ window.__qsGates.msg = () => p.then(resolve); }});
        }}
        return realFetch.call(this, url, init);
      }};
      return true;
    }})()""")

    # First query: "zephyr" populates both message and widget rows (alpha + omega).
    self.key(c, 'k', 75, modifiers=2)
    c.wait_for("$('qs-dialog').open && !$('qs-dialog').dataset.qsLoading", timeout=4)
    c.send('Input.insertText', {'text': 'zephyr'})
    c.wait_for(
      f"!!document.querySelector('#qs-list [data-qs-key=\"msg:{m_alpha['id']}\"]') && "
      f"!!document.querySelector('#qs-list [data-qs-key=\"msg:{m_omega['id']}\"]') && "
      "!!document.querySelector('#qs-list [data-qs-key=\"widget:9901\"]') && "
      "!!document.querySelector('#qs-list [data-qs-key=\"widget:9902\"]')",
      timeout=5,
    )

    # Hold the next pair of responses and observe #qs-list mutations.
    c.eval("""(() => {
      window.__qsHold = true;
      window.__qsCalls = [];
      window.__qsGates = { msg: null, widget: null };
      window.__qsInputAt = performance.now();
      const inp = $('qs-input');
      inp.value = 'zephyr alpha';
      inp.dispatchEvent(new Event('input', { bubbles: true }));
      return true;
    })()""")

    # Immediately (while remote responses are still pending): alpha stays calmly in place, omega is filtered out.
    kept = c.eval(f"""(() => ({{
      msgAlpha: !!document.querySelector('#qs-list [data-qs-key="msg:{m_alpha["id"]}"]'),
      msgOmega: !!document.querySelector('#qs-list [data-qs-key="msg:{m_omega["id"]}"]'),
      wAlpha: !!document.querySelector('#qs-list [data-qs-key="widget:9901"]'),
      wOmega: !!document.querySelector('#qs-list [data-qs-key="widget:9902"]'),
    }}))()""")
    self.assertEqual(kept, {'msgAlpha': True, 'msgOmega': False, 'wAlpha': True, 'wOmega': False}, kept)

    # Both requests fire together around the 90 ms debounce (well below the old 180 ms).
    c.wait_for("!!window.__qsGates.msg && !!window.__qsGates.widget", timeout=3)
    delays = c.eval("window.__qsCalls.map(x => ({ kind: x.kind, dt: x.t - window.__qsInputAt }))")
    self.assertEqual(len(delays), 2, delays)
    for d in delays:
      self.assertGreaterEqual(d['dt'], 70.0, delays)
      self.assertLess(d['dt'], 170.0, delays)

    # Count #qs-list rebuilds while releasing message answer first, then widget answer 40 ms later:
    # must redraw ONCE when both settle, not twice!
    c.eval("""(() => {
      window.__qsDraws = 0;
      const list = $('qs-list');
      window.__qsObs = new MutationObserver((records) => {
        if (records.some(r => r.addedNodes.length || r.removedNodes.length)) window.__qsDraws += 1;
      });
      window.__qsObs.observe(list, { childList: true });
      window.__qsGates.msg();
      return true;
    })()""")
    time.sleep(0.06)
    self.assertEqual(c.eval("window.__qsDraws"), 0, 'first-arriving answer must wait for paired answer before redrawing')
    c.eval("window.__qsGates.widget(); true")
    c.wait_for("window.__qsDraws >= 1", timeout=3)
    time.sleep(0.05)
    self.assertEqual(c.eval("window.__qsDraws"), 1, 'paired message + widget answers must trigger a single render')

    # Backspacing to 1 character clears stale message rows immediately.
    c.eval("""(() => {
      window.__qsObs.disconnect();
      window.__qsHold = false;
      const inp = $('qs-input');
      inp.value = 'z';
      inp.dispatchEvent(new Event('input', { bubbles: true }));
      return true;
    })()""")
    self.assertEqual(c.eval("document.querySelectorAll('#qs-list .qs-item.is-message').length"), 0)
    self.assertEqual(c.console_problems(), [])


if __name__ == '__main__':
  unittest.main()
