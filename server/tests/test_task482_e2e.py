"""Headless Chromium E2E tests for Task #482:
1. Mobile markdown table readability (5-column CJK + inline code + #msg chip + numeric ± cells,
   horizontal touch scrolling inside .md-table-wrap without triggering chat swipe-back, compact
   2-column tables, Light & Dark at 390x844, 375x812, and 1280x800).
2. Touch-only double-tap word selection (English & CJK via Intl.Segmenter) + single-tap on
   selected text opening Lyra's Copy / Comment... selection menu (including when comments.js
   has not loaded yet), outside tap clearing selection, interactive/comment targets ignored,
   and desktop mouse behavior 100% unchanged.
"""

import json
import os
from pathlib import Path
import sys
import time
import unittest

TESTS = Path(__file__).resolve().parent
for _p in (TESTS.parent, TESTS, TESTS / 'js'):
  if str(_p) not in sys.path:
    sys.path.insert(0, str(_p))

import qa_board as board  # noqa: E402
from cdp import CHROME_REQUIRED, Chrome, find_chrome  # noqa: E402


def _touch(c, kind, *points):
  c.send('Input.dispatchTouchEvent', {
    'type': 'touch' + kind,
    'touchPoints': [{'x': x, 'y': y, 'id': i + 1} for i, (x, y) in enumerate(points)],
  })


def _tap(c, x, y, hold=0.02):
  _touch(c, 'Start', (x, y))
  if hold:
    time.sleep(hold)
  _touch(c, 'End')


def _double_tap(c, x, y, gap=0.07):
  _tap(c, x, y)
  time.sleep(gap)
  _tap(c, x, y)


def _mouse_click(c, x, y, button='left', click_count=1):
  c.send('Input.dispatchMouseEvent', {'type': 'mouseMoved', 'x': x, 'y': y})
  c.send('Input.dispatchMouseEvent', {
    'type': 'mousePressed', 'x': x, 'y': y, 'button': button, 'clickCount': click_count,
  })
  c.send('Input.dispatchMouseEvent', {
    'type': 'mouseReleased', 'x': x, 'y': y, 'button': button, 'clickCount': click_count,
  })


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task482MobileTableAndTouchSelectionE2E(unittest.TestCase):
  """Real headless Chromium E2E tests for Task #482."""

  @classmethod
  def setUpClass(cls):
    if not find_chrome():
      raise RuntimeError(CHROME_REQUIRED)

  def setUp(self):
    self.home = board.SeededBoard()
    self.addCleanup(self.home.close)
    self.home.seed()
    self.cid = self.home.task_conv
    # Fresh direct conversation with zero existing comments for lazy-load testing.
    resp = self.home.owner.call('POST', '/api/v1/messages', {
      'to': self.home.agents['dario'].pid,
      'body': 'Warmup message for fresh chat.',
    })
    self.fresh_cid = resp['message']['conversation_id']

  def _open_page(self, width=390, height=844, theme='light', touch=True, conv_id=None, block_idle_prefetch=False):
    is_mobile = width < 640 or touch
    c = Chrome().open_page(width, height, mobile=is_mobile)
    self.addCleanup(c.close)
    c.send('Emulation.setDeviceMetricsOverride', {
      'width': width, 'height': height, 'deviceScaleFactor': 1, 'mobile': is_mobile,
    })
    if touch:
      c.send('Emulation.setTouchEmulationEnabled', {'enabled': True, 'maxTouchPoints': 5})
    feats = [{'name': 'prefers-color-scheme', 'value': theme}]
    feats.append({'name': 'pointer', 'value': 'coarse' if touch else 'fine'})
    if touch:
      feats.append({'name': 'hover', 'value': 'none'})
    c.send('Emulation.setEmulatedMedia', {'features': feats})
    preload = """
      window.__errs = [];
      window.__csp = [];
      window.addEventListener('error', (e) => window.__errs.push(String(e.message || e.error || e)));
      window.addEventListener('unhandledrejection', (e) => window.__errs.push(String(e.reason || e)));
      document.addEventListener('securitypolicyviolation', (e) => window.__csp.push(e.violatedDirective + ':' + e.blockedURI));
    """
    if block_idle_prefetch:
      # Prevent background idle prefetch so we strictly verify on-demand ensureComments() loading.
      preload += """
        Object.defineProperty(navigator, 'connection', {
          configurable: true,
          get() { return { saveData: true }; }
        });
      """
    c.send('Page.addScriptToEvaluateOnNewDocument', {'source': preload})
    name, _, val = self.home.owner.cookie.partition('=')
    c.send('Network.setCookie', {'name': name, 'value': val, 'domain': '127.0.0.1', 'path': '/'})
    c.navigate(self.home.base + '/')
    c.wait_for('!!S.board', timeout=12)
    c.eval(f'document.documentElement.dataset.theme = {json.dumps(theme)}')
    target_cid = conv_id if conv_id is not None else self.cid
    c.eval(f'{{ setTab("chats"); openConv({target_cid}); }}')
    c.wait_for('!!document.querySelector("#messages .msg[data-msg-id]")', timeout=10)
    return c

  def _assert_clean(self, c):
    errs = c.eval('window.__errs || []')
    csp = c.eval('window.__csp || []')
    self.assertEqual(errs, [], f'unexpected console/page errors: {errs}')
    self.assertEqual(csp, [], f'unexpected CSP violations: {csp}')

  def test_mobile_markdown_table_readability_light_and_dark_and_scroll(self):
    ref_msg = self.home.owner.call('POST', '/api/v1/messages', {
      'to': self.home.agents['dario'].pid,
      'body': 'Referenced anchor message.',
    })['message']['id']
    table_body = '\n'.join((
      f'| 来源 | 描述 | 样本 | AUROC | AUPRC |',
      f'| --- | --- | ---: | ---: | ---: |',
      f'| Table I | 论文（标称 75 人 / 50 次; Notion `1106v1`, `ucp-400-t0.7`, #{ref_msg}） | 标称 50 | 0.914 ± 0.021 | 0.994 ± 0.007 |',
      '',
      '| 来源 | 描述 | 样本 | AUROC | AUPRC |',
      '| --- | --- | --- | --- | --- |',
      f'| Table II | 论文（标称 75 人 / 50 次; Notion `1106v1`, `ucp-400-t0.7`, #{ref_msg}） | 标称 50 | 0.914 ± 0.021 | 0.994 ± 0.007 |',
      '',
      '| 参数 | 值 |',
      '| --- | --- |',
      '| 状态 | 正常 |',
    ))
    mid = self.home.agents['dario'].call('POST', '/api/v1/messages', {
      'to': 'owner', 'body': table_body,
    })['message']['id']
    sel = f'#messages .msg[data-msg-id="{mid}"]'

    viewports = (
      (390, 844, True, 'light'),
      (390, 844, True, 'dark'),
      (375, 812, True, 'light'),
      (1280, 800, False, 'light'),
      (1280, 800, False, 'dark'),
    )
    for width, height, touch, theme in viewports:
      with self.subTest(width=width, height=height, theme=theme):
        c = self._open_page(width=width, height=height, theme=theme, touch=touch, conv_id=self.fresh_cid)
        c.wait_for(f"document.querySelectorAll('{sel} .md-table-wrap').length === 3", timeout=10)
        if touch and width < 640:
          c.wait_for('!!window.LyraChatSwipe && document.querySelector(".chats")?.classList.contains("swipe-ready")', timeout=10)

        info = c.eval(f"""(() => {{
          const msg = document.querySelector({json.dumps(sel)});
          const bubble = msg.querySelector('.bubble');
          const [tRight, tLeft, tCompact] = msg.querySelectorAll('.md-table-wrap');
          const inspect = (wrap) => {{
            const tds = Array.from(wrap.querySelectorAll('tbody tr:first-child td'));
            const lineCount = (el) => {{
              const r = document.createRange();
              r.selectNodeContents(el);
              const ys = [];
              for (const rc of r.getClientRects()) {{
                if (rc.width < 0.5 || rc.height < 0.5) continue;
                if (!ys.some((y) => Math.abs(y - rc.top) < 3)) ys.push(rc.top);
              }}
              return ys.length;
            }};
            const codes = Array.from(tds[1].querySelectorAll('code')).map((co) => ({{
              text: co.textContent,
              lines: lineCount(co),
              overflowWrap: getComputedStyle(co).overflowWrap,
            }}));
            const chip = tds[1].querySelector('.md-msg-ref');
            const chipStyle = chip ? getComputedStyle(chip) : null;
            const descFont = parseFloat(getComputedStyle(tds[1]).fontSize);
            wrap.scrollLeft = wrap.scrollWidth;
            const maxScroll = wrap.scrollLeft;
            const lastRightAfterScroll = tds[4].getBoundingClientRect().right;
            const wrapRect = wrap.getBoundingClientRect();
            wrap.scrollLeft = 0;
            return {{
              scrollWidth: wrap.scrollWidth,
              clientWidth: wrap.clientWidth,
              maxScroll,
              lastReachable: lastRightAfterScroll <= wrapRect.right + 1.5,
              wrapperFitsBubble: wrapRect.right <= bubble.getBoundingClientRect().right + 1.5,
              descWidthPx: tds[1].getBoundingClientRect().width,
              descWidthEm: tds[1].getBoundingClientRect().width / descFont,
              codes,
              chipSingleLine: !!chip && chipStyle.whiteSpace === 'nowrap' && chipStyle.overflowWrap === 'normal'
                && chip.getBoundingClientRect().height < 2 * parseFloat(chipStyle.lineHeight),
              col0Lines: lineCount(tds[0]),
              col2Lines: lineCount(tds[2]),
              col3Lines: lineCount(tds[3]),
              col4Lines: lineCount(tds[4]),
              touchAction: getComputedStyle(wrap).touchAction,
            }};
          }};
          return {{
            right: inspect(tRight),
            left: inspect(tLeft),
            compactFits: tCompact.scrollWidth <= tCompact.clientWidth + 1,
            compactMin: parseFloat(getComputedStyle(tCompact.querySelector('td')).minWidth) || 0,
            compactClasses: Array.from(tCompact.querySelectorAll('td')).map((d) => d.className),
            pageFits: document.documentElement.scrollWidth <= {width} + 1,
          }};
        }})()""")

        for key in ('right', 'left'):
          t = info[key]
          self.assertTrue(t['wrapperFitsBubble'], (key, t))
          self.assertTrue(t['lastReachable'], (key, t))
          self.assertGreaterEqual(t['descWidthEm'], 13.5, (key, t))
          self.assertTrue(t['chipSingleLine'], (key, t))
          self.assertEqual([co['lines'] for co in t['codes']], [1, 1], (key, t))
          self.assertEqual([co['overflowWrap'] for co in t['codes']], ['normal', 'normal'], (key, t))
          self.assertEqual(t['col0Lines'], 1, (key, t))
          self.assertEqual(t['col2Lines'], 1, (key, t))
          self.assertEqual(t['col3Lines'], 1, (key, t))
          self.assertEqual(t['col4Lines'], 1, (key, t))
          if width < 640:
            self.assertGreater(t['scrollWidth'], t['clientWidth'], (key, t))
            self.assertGreater(t['maxScroll'], 0, (key, t))

        self.assertTrue(info['compactFits'], info)
        self.assertEqual(info['compactMin'], 0, info)
        self.assertEqual(info['compactClasses'], ['', ''], info)
        self.assertTrue(info['pageFits'], info)

        # On phone touch, verify horizontal swipe inside the wide table scrolls the table without chat swipe-back.
        if touch and width < 640:
          pt = c.eval(f"""(() => {{
            const wrap = document.querySelector({json.dumps(sel)} + ' .md-table-wrap');
            wrap.scrollIntoView({{ block: 'center', inline: 'nearest' }});
            wrap.scrollLeft = 0;
            const r = wrap.getBoundingClientRect();
            return {{ x: r.left + r.width * 0.8, y: r.top + r.height * 0.5 }};
          }})()""")
          time.sleep(0.05)
          # Smooth horizontal swipe left to scroll right inside table — chat must stay in thread view.
          _touch(c, 'Start', (pt['x'], pt['y']))
          for dx in (20, 50, 85, 120):
            time.sleep(0.025)
            _touch(c, 'Move', (pt['x'] - dx, pt['y']))
          time.sleep(0.04)
          _touch(c, 'End')
          time.sleep(0.25)
          after_left = c.eval(f"""(() => ({{
            scrollLeft: document.querySelector({json.dumps(sel)} + ' .md-table-wrap').scrollLeft,
            view: document.querySelector('.chats').dataset.view,
            swiping: document.querySelector('.chats').classList.contains('is-swiping'),
          }}) )()""")
          self.assertEqual(after_left['view'], 'thread', after_left)
          self.assertFalse(after_left['swiping'], after_left)
          self.assertGreater(after_left['scrollLeft'], 10, after_left)

          # Swipe right inside scrolled table — must scroll table back, NEVER trigger chat swipe-back.
          c.eval(f"document.querySelector({json.dumps(sel)} + ' .md-table-wrap').scrollLeft = 140")
          time.sleep(0.05)
          start_x = pt['x'] - 160
          _touch(c, 'Start', (start_x, pt['y']))
          for dx in (20, 55, 95, 130):
            time.sleep(0.025)
            _touch(c, 'Move', (start_x + dx, pt['y']))
          time.sleep(0.04)
          _touch(c, 'End')
          time.sleep(0.25)
          after_right = c.eval(f"""(() => ({{
            scrollLeft: document.querySelector({json.dumps(sel)} + ' .md-table-wrap').scrollLeft,
            view: document.querySelector('.chats').dataset.view,
            swiping: document.querySelector('.chats').classList.contains('is-swiping'),
          }}) )()""")
          self.assertEqual(after_right['view'], 'thread', after_right)
          self.assertFalse(after_right['swiping'], after_right)
          self.assertLess(after_right['scrollLeft'], 135, after_right)

        self._assert_clean(c)
        c.close()

  def test_mobile_double_tap_select_and_tap_selection_menu_lazy_comments(self):
    ref_msg = self.home.owner.call('POST', '/api/v1/messages', {
      'to': self.home.agents['dario'].pid,
      'body': 'Target reference message.',
    })['message']['id']
    body = (
      'Mobile comparison benchmark paragraph with interactive [docs](https://example.com) '
      f'and ref #{ref_msg}.\n\n'
      '中文段落测试用于验证双语分词选择效果。\n\n'
      '```python\nprint("hello")\n```'
    )
    mid = self.home.agents['dario'].call('POST', '/api/v1/messages', {
      'to': 'owner', 'body': body,
    })['message']['id']
    msg_sel = f'#messages .msg[data-msg-id="{mid}"]'

    for theme in ('light', 'dark'):
      with self.subTest(theme=theme):
        c = self._open_page(
          width=390, height=844, theme=theme, touch=True,
          conv_id=self.fresh_cid, block_idle_prefetch=True,
        )
        c.wait_for(f"!!document.querySelector({json.dumps(msg_sel)})", timeout=10)

        # 1. Confirm comments.js is genuinely NOT loaded yet in this zero-comment chat.
        pre = c.eval("""(() => ({
          hasCommentsMod: !!window.LyraComments,
          hasCommentsUI: typeof commentsUI !== 'undefined' && !!commentsUI,
          touchAction: getComputedStyle(document.querySelector('#messages .msg-body')).touchAction,
        }))()""")
        self.assertFalse(pre['hasCommentsMod'], pre)
        self.assertFalse(pre['hasCommentsUI'], pre)
        self.assertNotEqual(pre['touchAction'], 'auto', pre)

        # Helper to find the viewport center of a specific substring inside msg_sel .msg-body.
        def word_point(needle):
          pt = c.eval(f"""(() => {{
            const body = document.querySelector({json.dumps(msg_sel)} + ' .msg-body');
            const br = body.getBoundingClientRect();
            if (br.top < 70 || br.bottom > window.innerHeight - 90) {{
              body.scrollIntoView({{ block: 'center', inline: 'nearest' }});
            }}
            const w = document.createTreeWalker(body, NodeFilter.SHOW_TEXT);
            let n;
            while ((n = w.nextNode())) {{
              const idx = n.nodeValue.indexOf({json.dumps(needle)});
              if (idx !== -1) {{
                const r = document.createRange();
                r.setStart(n, idx);
                r.setEnd(n, idx + {len(needle)});
                const rc = r.getBoundingClientRect();
                return {{ x: rc.left + rc.width / 2, y: rc.top + rc.height / 2, left: rc.left, right: rc.right, top: rc.top, bottom: rc.bottom }};
              }}
            }}
            return null;
          }})()""")
          self.assertIsNotNone(pt, f'substring not found: {needle}')
          return pt

        # 2. First test single-tap on an ALREADY-active selection while comments.js is STILL UNLOADED
        #    (simulating native long-press selection before any comments have loaded).
        c.eval(f"""(() => {{
          const body = document.querySelector({json.dumps(msg_sel)} + ' .msg-body');
          const w = document.createTreeWalker(body, NodeFilter.SHOW_TEXT);
          let n;
          while ((n = w.nextNode())) {{
            const idx = n.nodeValue.indexOf('benchmark');
            if (idx !== -1) {{
              const r = document.createRange();
              r.setStart(n, idx);
              r.setEnd(n, idx + 'benchmark'.length);
              const sel = window.getSelection();
              sel.removeAllRanges();
              sel.addRange(r);
              return true;
            }}
          }}
          return false;
        }})()""")
        # Even if selectionchange kicked off ensureComments, immediately tap ON "benchmark".
        pt_bench = word_point('benchmark')
        _tap(c, pt_bench['x'], pt_bench['y'])
        c.wait_for("!$ ('msg-menu').hidden && !!document.querySelector('#msg-menu [data-act=\"comment-selection\"]')", timeout=8)
        menu_info = c.eval("""(() => {
          const m = document.getElementById('msg-menu');
          const r = m.getBoundingClientRect();
          const items = Array.from(m.querySelectorAll('[role="menuitem"]')).map((b) => ({
            act: b.dataset.act, text: b.textContent.trim(),
          }));
          return {
            left: r.left, right: r.right, top: r.top, bottom: r.bottom,
            items,
            commentsLoaded: !!window.LyraComments && !!commentsUI,
            pillHidden: !!document.getElementById('comment-pill')?.hidden,
          };
        })()""")
        self.assertTrue(menu_info['commentsLoaded'], menu_info)
        self.assertTrue(menu_info['pillHidden'], menu_info)
        self.assertEqual([i['act'] for i in menu_info['items']], ['copy-selection', 'comment-selection'], menu_info)
        self.assertGreaterEqual(menu_info['left'], 7.5, menu_info)
        self.assertLessEqual(menu_info['right'], 390 - 7.5, menu_info)
        self.assertGreaterEqual(menu_info['top'], 7.5, menu_info)
        self.assertLessEqual(menu_info['bottom'], 844 - 7.5, menu_info)

        # 3. Tap "Comment..." -> opens mobile #comment-sheet with exact quoted text.
        comment_btn = c.eval("""(() => {
          const r = document.querySelector('#msg-menu [data-act="comment-selection"]').getBoundingClientRect();
          return { x: r.left + r.width / 2, y: r.top + r.height / 2 };
        })()""")
        _tap(c, comment_btn['x'], comment_btn['y'])
        c.wait_for("document.getElementById('comment-sheet')?.open === true", timeout=6)
        sheet_info = c.eval("""(() => ({
          menuHidden: document.getElementById('msg-menu').hidden,
          quote: document.getElementById('comment-sheet-quote').textContent.trim(),
        }))()""")
        self.assertTrue(sheet_info['menuHidden'], sheet_info)
        self.assertEqual(sheet_info['quote'], 'benchmark', sheet_info)

        # Close comment sheet and clear selection.
        c.eval("document.getElementById('comment-sheet-cancel').click(); window.getSelection().removeAllRanges();")
        c.wait_for("!document.getElementById('comment-sheet')?.open", timeout=4)

        # 4. Touch double-tap on English word ("comparison") -> selects exact word, survives release.
        pt_en = word_point('comparison')
        _double_tap(c, pt_en['x'], pt_en['y'])
        time.sleep(0.25)
        en_sel = c.eval("({ text: String(window.getSelection()).trim(), collapsed: window.getSelection().isCollapsed })")
        self.assertFalse(en_sel['collapsed'], en_sel)
        self.assertEqual(en_sel['text'], 'comparison', en_sel)

        # 5. Drag/scroll starting inside selected text must NOT open #msg-menu.
        _touch(c, 'Start', (pt_en['x'], pt_en['y']))
        for dy in (12, 24, 36):
          time.sleep(0.02)
          _touch(c, 'Move', (pt_en['x'], pt_en['y'] - dy))
        time.sleep(0.03)
        _touch(c, 'End')
        time.sleep(0.2)
        self.assertTrue(c.eval("document.getElementById('msg-menu').hidden"))

        # 6. Tapping OUTSIDE the selected text (both empty bubble area & another word) clears selection normally
        #    and does NOT open #msg-menu.
        outside_pt = c.eval(f"""(() => {{
          const m = document.querySelector({json.dumps(msg_sel)});
          const head = m.querySelector('.msg-head');
          const r = head.getBoundingClientRect();
          return {{ x: r.right - 12, y: r.top + r.height / 2 }};
        }})()""")
        _tap(c, outside_pt['x'], outside_pt['y'])
        time.sleep(0.2)
        after_out = c.eval("({ collapsed: window.getSelection().isCollapsed, menuHidden: document.getElementById('msg-menu').hidden })")
        self.assertTrue(after_out['menuHidden'], after_out)
        self.assertTrue(after_out['collapsed'], after_out)

        # 7. Touch double-tap on Chinese (CJK) word ("分词") -> Intl.Segmenter selects clean CJK word segment.
        pt_zh = word_point('分词')
        time.sleep(0.05)
        _double_tap(c, pt_zh['x'], pt_zh['y'])
        time.sleep(0.25)
        zh_sel = c.eval("({ text: String(window.getSelection()).trim(), collapsed: window.getSelection().isCollapsed })")
        self.assertFalse(zh_sel['collapsed'], zh_sel)
        self.assertEqual(zh_sel['text'], '分词', zh_sel)

        # Single-tap ON the selected CJK word, simulating iOS Safari collapsing selection between
        # pointerdown and pointerup -> openTouchSelectionMenu restores selection and opens #msg-menu,
        # and #comment-pill MUST stay hidden even after the async selectionchange event settles (#5853).
        c.eval("""(() => {
          window.__copied = null;
          window.__selChangesAfterMenu = 0;
          if (!navigator.clipboard) Object.defineProperty(navigator, 'clipboard', { configurable: true, value: {} });
          navigator.clipboard.writeText = (t) => { window.__copied = t; return Promise.resolve(); };
          const origExec = document.execCommand.bind(document);
          document.execCommand = (cmd) => {
            if (cmd === 'copy') {
              const ta = document.querySelector('textarea.copy-buffer');
              if (ta) window.__copied = ta.value;
              return true;
            }
            return origExec(cmd);
          };
          document.addEventListener('selectionchange', () => {
            if (!document.getElementById('msg-menu').hidden) window.__selChangesAfterMenu++;
          });
        })()""")
        _touch(c, 'Start', (pt_zh['x'], pt_zh['y']))
        c.eval("window.getSelection().removeAllRanges()")
        time.sleep(0.02)
        _touch(c, 'End')
        c.wait_for("!document.getElementById('msg-menu').hidden", timeout=6)
        time.sleep(0.15)
        after_restore = c.eval("""(() => ({
          menuHidden: document.getElementById('msg-menu').hidden,
          pillHidden: !!document.getElementById('comment-pill')?.hidden,
          selText: String(window.getSelection()).trim(),
          selChanges: window.__selChangesAfterMenu,
        }))()""")
        self.assertFalse(after_restore['menuHidden'], after_restore)
        self.assertEqual(after_restore['selText'], zh_sel['text'], after_restore)
        self.assertGreaterEqual(after_restore['selChanges'], 1, after_restore)
        self.assertTrue(after_restore['pillHidden'], after_restore)
        copy_btn = c.eval("""(() => {
          const r = document.querySelector('#msg-menu [data-act="copy-selection"]').getBoundingClientRect();
          return { x: r.left + r.width / 2, y: r.top + r.height / 2 };
        })()""")
        _tap(c, copy_btn['x'], copy_btn['y'])
        c.wait_for("document.getElementById('msg-menu').hidden && window.__copied !== null", timeout=6)
        self.assertEqual(c.eval('window.__copied'), zh_sel['text'])

        # Tapping another word outside the active selection also clears selection cleanly.
        pt_other = word_point('paragraph')
        _tap(c, pt_other['x'], pt_other['y'])
        time.sleep(0.15)
        self.assertTrue(c.eval("window.getSelection().isCollapsed && document.getElementById('msg-menu').hidden"))

        # 8. Interactive elements (.md-msg-ref, .md-code-copy, a.md-link) are ignored by double-tap selection.
        c.eval("window.getSelection().removeAllRanges()")
        for ign_sel in (f'{msg_sel} .md-msg-ref', f'{msg_sel} .md-code-copy', f'{msg_sel} a.md-link'):
          ipt = c.eval(f"""(() => {{
            const el = document.querySelector({json.dumps(ign_sel)});
            if (el.tagName === 'A') el.addEventListener('click', (e) => e.preventDefault(), {{ once: true }});
            el.scrollIntoView({{ block: 'center', inline: 'nearest' }});
            const r = el.getBoundingClientRect();
            return {{ x: r.left + r.width / 2, y: r.top + r.height / 2 }};
          }})()""")
          time.sleep(0.05)
          _double_tap(c, ipt['x'], ipt['y'])
          time.sleep(0.15)
          self.assertTrue(c.eval("window.getSelection().isCollapsed"), f'double-tap should ignore {ign_sel}')

        # 9. Existing comment highlight click targets are NOT hijacked by double-tap selection.
        #    Run on the final theme ('dark') so both 'light' and 'dark' verify the zero-comment lazy-load path first.
        if theme == 'dark':
          self.home.owner.call('POST', f'/api/v1/messages/{mid}/comments', {
            'quote_text': 'Mobile',
            'anchor_kind': 'body',
            'highlight_color': 'amber',
            'body': 'Existing comment note',
          })
          c.eval('invalidate({ conv: true })')
          c.wait_for(f"!!document.querySelector({json.dumps(msg_sel)} + ' .comment-count')", timeout=8)
          pt_hl = word_point('Mobile')
          time.sleep(0.05)
          _double_tap(c, pt_hl['x'], pt_hl['y'])
          time.sleep(0.2)
          hl_state = c.eval("""(() => ({
            collapsed: window.getSelection().isCollapsed,
            sheetOpen: !!document.getElementById('comment-sheet')?.open || !!document.querySelector('.comment-win:not([hidden])'),
          }))()""")
          self.assertTrue(hl_state['collapsed'], hl_state)

        self._assert_clean(c)
        c.close()

  def test_cold_touch_cannot_reopen_selection_after_a_tap_into_the_composer(self):
    c = self._open_page(conv_id=self.fresh_cid, block_idle_prefetch=True)
    c.wait_for("[...document.querySelectorAll('#messages .msg-body p')].some(p => p.textContent.startsWith('Warmup'))")
    c.wait_scroll_settled('#messages', frames=4, timeout=3)
    self.assertFalse(c.eval("!!window.LyraTouchSelection"))
    point = c.eval("""(() => {
      const load = LyraLazy.load;
      const gate = new Promise(resolve => { window.releaseTouch = resolve; });
      LyraLazy.load = (name) => name === 'touch-selection' ? gate.then(() => load(name)) : load(name);
      const n = [...document.querySelectorAll('#messages .msg-body p')].find(p => p.textContent.startsWith('Warmup'));
      const r = new Range();
      r.setStart(n.firstChild, 0); r.setEnd(n.firstChild, 6);
      getSelection().removeAllRanges(); getSelection().addRange(r);
      const b = r.getBoundingClientRect();
      return [b.x + b.width / 2, b.y + b.height / 2];
    })()""")
    c.wait_for("!$('comment-pill').hidden")
    _tap(c, *point)
    _tap(c, *c.eval("""(() => { const b = $('compose-body').getBoundingClientRect();
      return [b.x + b.width / 2, b.y + b.height / 2]; })()"""))
    c.wait_for("document.activeElement === $('compose-body') && $('comment-pill').hidden")
    c.eval("releaseTouch(); true")
    c.wait_for("!!window.LyraTouchSelection")
    c.eval("new Promise(r => requestAnimationFrame(() => requestAnimationFrame(() => r(true))))")
    self.assertTrue(c.eval("getSelection().isCollapsed && $('comment-pill').hidden && $('msg-menu').hidden && "
                           "document.activeElement === $('compose-body')"))
    self._assert_clean(c)

  def test_mobile_selection_actions_follow_deselection_even_without_selectionchange(self):
    mid = self.home.agents['dario'].call('POST', '/api/v1/messages', {
      'to': 'owner', 'body': 'Amber meadow lavender plum',
    })['message']['id']
    c = self._open_page(conv_id=self.fresh_cid, block_idle_prefetch=True)
    c.wait_for(f"!!document.querySelector('#messages [data-msg-id={json.dumps(str(mid))}] .msg-body')")
    c.eval(f"""window.testBody = document.querySelector('#messages [data-msg-id="{mid}"] .msg-body');
      window.blockChanges = false;
      window.addEventListener('selectionchange', e => {{
        if (blockChanges) e.stopImmediatePropagation();
      }}, true); true""")

    c.wait_scroll_settled('#messages', frames=4, timeout=3)

    def word(start):
      return c.eval(f"""(() => {{
        const n = document.createTreeWalker(testBody, NodeFilter.SHOW_TEXT).nextNode();
        const r = new Range();
        r.setStart(n, {start}); r.setEnd(n, {start + 6});
        const b = r.getBoundingClientRect();
        return [b.x + b.width / 2, b.y + b.height / 2];
      }})()""")

    def select():
      c.eval('blockChanges = false; document.activeElement.blur(); true')
      _double_tap(c, *word(6))
      c.wait_for("String(getSelection()) === 'meadow' && !$('comment-pill').hidden", timeout=4)

    cleared = "getSelection().isCollapsed && $('comment-pill').hidden && $('msg-menu').hidden"
    for where in ('message', 'composer', 'header', 'late'):
      with self.subTest(where=where):
        select()
        c.eval('blockChanges = true; true')
        if where == 'message':
          _tap(c, *word(13))
        elif where == 'composer':
          _tap(c, *c.eval("""(() => { const r = $('compose-body').getBoundingClientRect();
            return [r.x + r.width / 2, r.y + r.height / 2]; })()"""))
          c.wait_for("document.activeElement === $('compose-body')")
        elif where == 'header':
          _tap(c, *c.eval("""(() => { const r = document.querySelector('#conv-header .conv-who').getBoundingClientRect();
            return [r.x + r.width / 2, r.y + r.height / 2]; })()"""))
        else:
          # Model WebKit finishing a handle gesture after the last touch event.
          c.eval("""document.dispatchEvent(new Event('touchend'));
            queueMicrotask(() => getSelection().collapseToEnd()); true""")
        c.wait_for(cleared, timeout=1)

    for collapse in ('collapseToStart', 'removeAllRanges'):
      select()
      _tap(c, *word(6))
      c.wait_for("!$('msg-menu').hidden && $('comment-pill').hidden")
      self.assertEqual(c.eval("[...$('msg-menu').querySelectorAll('[data-act]')].map(b => b.dataset.act)"),
                       ['copy-selection', 'comment-selection'])
      c.eval(f'getSelection().{collapse}(); true')
      c.wait_for(cleared, timeout=1)
    # Ordinary message actions have no selection dependency.
    c.eval("""testBody.dispatchEvent(new MouseEvent('contextmenu', {bubbles:true, cancelable:true,
      clientX:100, clientY:150})); true""")
    c.wait_for("!$('msg-menu').hidden && !$('msg-menu').querySelector('[data-act=copy-selection]')")
    c.eval("document.dispatchEvent(new Event('selectionchange')); true")
    self.assertTrue(c.eval("!$('msg-menu').hidden"))
    self._assert_clean(c)

  def test_desktop_mouse_selection_and_contextmenu_unchanged(self):
    body = 'Desktop selection regression message with AlphaWord and BetaWord.'
    mid = self.home.agents['dario'].call('POST', '/api/v1/messages', {
      'to': 'owner', 'body': body,
    })['message']['id']
    msg_sel = f'#messages .msg[data-msg-id="{mid}"]'

    c = self._open_page(width=1280, height=800, theme='light', touch=False, conv_id=self.fresh_cid)
    c.wait_for(f"!!document.querySelector({json.dumps(msg_sel)})", timeout=10)
    c.eval("ensureComments()")
    c.wait_for("!!window.LyraComments && !!commentsUI", timeout=8)

    pt = c.eval(f"""(() => {{
      const body = document.querySelector({json.dumps(msg_sel)} + ' .msg-body');
      const w = document.createTreeWalker(body, NodeFilter.SHOW_TEXT);
      let n;
      while ((n = w.nextNode())) {{
        const idx = n.nodeValue.indexOf('AlphaWord');
        if (idx !== -1) {{
          const r = document.createRange();
          r.setStart(n, idx);
          r.setEnd(n, idx + 'AlphaWord'.length);
          const sel = window.getSelection();
          sel.removeAllRanges();
          sel.addRange(r);
          const rc = r.getBoundingClientRect();
          return {{ x: rc.left + rc.width / 2, y: rc.top + rc.height / 2 }};
        }}
      }}
      return null;
    }})()""")
    self.assertIsNotNone(pt)

    # Desktop left-click ON selected text MUST NOT trigger mobile tap-selection menu.
    _mouse_click(c, pt['x'], pt['y'], button='left')
    time.sleep(0.15)
    self.assertTrue(c.eval("document.getElementById('msg-menu').hidden"))

    # Re-select AlphaWord and right-click -> desktop contextmenu MUST still open Copy + Comment...
    c.eval(f"""(() => {{
      const body = document.querySelector({json.dumps(msg_sel)} + ' .msg-body');
      const w = document.createTreeWalker(body, NodeFilter.SHOW_TEXT);
      let n;
      while ((n = w.nextNode())) {{
        const idx = n.nodeValue.indexOf('AlphaWord');
        if (idx !== -1) {{
          const r = document.createRange();
          r.setStart(n, idx);
          r.setEnd(n, idx + 'AlphaWord'.length);
          const sel = window.getSelection();
          sel.removeAllRanges();
          sel.addRange(r);
          return true;
        }}
      }}
      return false;
    }})()""")
    _mouse_click(c, pt['x'], pt['y'], button='right')
    c.wait_for("!document.getElementById('msg-menu').hidden", timeout=6)
    acts = c.eval("Array.from(document.querySelectorAll('#msg-menu [role=\"menuitem\"]')).map(b => b.dataset.act)")
    self.assertEqual(acts, ['copy-selection', 'comment-selection'])
    self._assert_clean(c)


if __name__ == '__main__':
  unittest.main()
