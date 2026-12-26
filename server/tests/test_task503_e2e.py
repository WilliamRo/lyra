"""Headless Chromium E2E tests for Task #503: Mobile Full-Site Interaction & iPad Touch Deep Audit.

Covers:
1. iPad Pro landscape coarse-pointer (1200x900, 1366x1024) 290px sidebar wrapping cleanly onto 2 rows
   under simultaneous ?12 + 99+ badges and 10/12 pager (zero overlap, >= 44px targets), snapping back to
   1 row at >= 360px, while preserving 360px/390px phone single-row and 1440px fine-desktop single-row.
2. Task timeline / history drawer (Timeline Gantt + Log + CI): >= 44px touch targets on close, SVG download,
   view tabs, stage legend filters, evidence chips, and collapsible Details summary across phone and iPad
   (Light & Dark), zero horizontal overflow, real open/switch/expand/filter/close interactions.
3. Image lightbox (#imgpop-dialog): multi-image gallery (prev/next/reset/open/close >= 44x44px), toolbar
   fit inside dialog on 360px phone, safe-area inset CSS protection, zero overflow, real next/prev and
   Escape/close dismissal across phone & iPad (Light & Dark).
4. Narrow-phone (360x780, 390x844) wide markdown tables and long code blocks (standalone, blockquote,
   callout, nested list, task-list item) inside incoming chat bubbles and comment threads: scroll within
   their container without expanding bubble or document scrollWidth, copy button >= 44x44px, touch
   overscroll-behavior-x: contain.
5. Mobile & iPad dialogs, menus, and panes (thread header task-badge-btn & conv-face-btn, group actions
   menu, pinned bar & popover, members drawer lead-radio & memory link, account/avatar dialog, favorites
   dialog, projects pane filters/edit/guests popover, task & project dialog watchdog switches, agents pane
   quiet disclosure): >= 44px touch targets, zero overflow, Light & Dark parity, zero JS/CSP errors.
"""

import os
from pathlib import Path
import sys
import time
import unittest

TESTS = Path(__file__).resolve().parent
STATIC = TESTS.parent / 'lyra_server' / 'static'
for _p in (TESTS.parent, TESTS, TESTS / 'js'):
  if str(_p) not in sys.path:
    sys.path.insert(0, str(_p))

import qa_board as board  # noqa: E402
from cdp import CHROME_REQUIRED, Chrome, find_chrome  # noqa: E402

CHROME = unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')


def _key(c, key, code, vk):
  c.send('Input.dispatchKeyEvent', {'type': 'keyDown', 'key': key, 'code': code, 'windowsVirtualKeyCode': vk})
  c.send('Input.dispatchKeyEvent', {'type': 'keyUp', 'key': key, 'code': code, 'windowsVirtualKeyCode': vk})


@CHROME
class Task503MobileIpadTouchAuditE2E(unittest.TestCase):
  @classmethod
  def setUpClass(cls):
    if not find_chrome():
      raise RuntimeError(CHROME_REQUIRED)
    cls.home = board.SeededBoard()
    try:
      cls.home.seed()
      cls.home.seed_guests()
      # Pad DMs & Projects so both Direct and Projects tabs are multi-page.
      for i in range(11):
        h = f'pad{i:02d}'
        cls.home.join(h, f'Pad {i:02d}', 'box', 'anthropic')
        cls.home.agents[h].call('POST', '/api/v1/messages', {'to': 'owner', 'body': f'ping {h}'})
      for i in range(11):
        cls.home.owner.call('POST', '/api/v1/projects', {'name': f'PadProj {i:02d}', 'member_ids': [cls.home.ids['gem']]})

      # Upload two PNG images for multi-image lightbox gallery in task_conv.
      att_ids = []
      png = board.png_bytes(800, 500)
      for idx in (1, 2):
        fin = cls.home.agents['gem'].call(
          'POST',
          f'/api/v1/attachments?conversation_id={cls.home.task_conv}',
          raw=png,
          headers={'Content-Type': 'image/png', 'X-Filename': f'audit{idx}.png'},
        )
        att_ids.append(fin['attachment']['id'])

      short_msg = cls.home.owner.call('POST', f'/api/v1/conversations/{cls.home.task_conv}/messages', {
        'body': 'Short pinned anchor',
      })
      cls.short_mid = short_msg['message']['id']

      wide_md = (
        'Audit incoming target quoteable-phrase-503 with '
        '`unbroken_inline_code_identifier_0123456789_abcdefghijklmnopqrstuvwxyz_0123456789` '
        'and https://example.com/very/long/unbroken/path/segment/abcdefghijklmnopqrstuvwxyz0123456789/end\n\n'
        '| Col1 | Col2 | Col3 | Col4 | Col5 | Col6 | Col7 | Col8 |\n'
        '|---|---|---|---|---|---|---|---|\n'
        '| a11111 | b22222 | c33333 | d44444 | e55555 | f66666 | g77777 | h88888 |\n\n'
        '```python\n'
        'wide_code_line = "0123456789_abcdefghijklmnopqrstuvwxyz_0123456789_abcdefghijklmnopqrstuvwxyz_end"\n'
        '```\n\n'
        '> | BQ1 | BQ2 | BQ3 | BQ4 | BQ5 | BQ6 |\n'
        '> |---|---|---|---|---|---|\n'
        '> | bq_1111 | bq_2222 | bq_3333 | bq_4444 | bq_5555 | bq_6666 |\n\n'
        '> [!NOTE]\n'
        '> ```bash\n'
        '> echo "callout_long_code_line_0123456789_0123456789_0123456789_0123456789_end"\n'
        '> ```\n\n'
        '- [ ] `task_list_unbroken_token_0123456789_abcdefghijklmnopqrstuvwxyz_0123456789_end`\n\n'
        '- Nested list block:\n\n'
        '  | L1 | L2 | L3 | L4 | L5 | L6 |\n'
        '  |---|---|---|---|---|---|\n'
        '  | list_1111 | list_2222 | list_3333 | list_4444 | list_5555 | list_6666 |\n\n'
        '  ```txt\n'
        '  nested_list_long_code_line_0123456789_0123456789_0123456789_0123456789_end\n'
        '  ```\n'
      )
      mres = cls.home.agents['gem'].call('POST', f'/api/v1/conversations/{cls.home.task_conv}/messages', {
        'body': wide_md,
        'attachment_ids': att_ids,
      })
      cls.wide_mid = mres['message']['id']

      # Pin 2 messages so .pinned-bar-count and #pinned-popover are active.
      cls.home.owner.call('POST', f'/api/v1/conversations/{cls.home.task_conv}/pins', {'message_id': cls.short_mid})
      cls.home.owner.call('POST', f'/api/v1/conversations/{cls.home.task_conv}/pins', {'message_id': cls.wide_mid})

      # Add a comment thread containing a wide table and a long code block.
      cls.home.owner.call('POST', f'/api/v1/messages/{cls.wide_mid}/comments', {
        'quote_text': 'quoteable-phrase-503',
        'body': (
          '| C1 | C2 | C3 | C4 | C5 | C6 |\n'
          '|---|---|---|---|---|---|\n'
          '| ccell_1111 | ccell_2222 | ccell_3333 | ccell_4444 | ccell_5555 | ccell_6666 |\n\n'
          '```txt\n'
          'comment_long_code_line_0123456789_0123456789_0123456789_0123456789_0123456789_end\n'
          '```'
        ),
        'color': 'amber',
      })

      # Seed structured task milestones with multi-line detail (triggers .th-detail-fold) and source_message_id chip.
      cls.timeline_tid = cls.home.timeline_task
      cls.home.agents['gem'].call('POST', f'/api/v1/tasks/{cls.timeline_tid}/history', {
        'stage': 'build',
        'summary': 'Built responsive touch polish',
        'detail': 'Line 1\nLine 2\nLine 3\nLine 4\nLine 5\nLine 6 detail body',
        'commit_sha': '81ab696e5fd1e6d9aeebf0f1904045cc7d6e8c8a',
        'branch': 'tasks/503-test',
        'source_message_id': cls.wide_mid,
      })
      cls.home.agents['dario'].call('POST', f'/api/v1/tasks/{cls.timeline_tid}/history', {
        'stage': 'review',
        'verdict': 'approved',
        'summary': 'Verified touch geometry',
        'detail': 'All controls checked.',
      })
    except Exception:
      cls.home.close()
      raise

  @classmethod
  def tearDownClass(cls):
    cls.home.close()

  def _open_page(self, width, height, *, theme='light', mobile=False, coarse=True):
    c = Chrome().open_page(width, height, mobile=mobile, dpr=1)
    self.addCleanup(c.close)
    c.send('Emulation.setDeviceMetricsOverride', {
      'width': width, 'height': height, 'deviceScaleFactor': 1, 'mobile': mobile,
    })
    c.send('Emulation.setTouchEmulationEnabled', {'enabled': True, 'maxTouchPoints': 5} if coarse else {'enabled': False})
    c.send('Emulation.setEmulatedMedia', {'features': [
      {'name': 'prefers-color-scheme', 'value': theme},
      {'name': 'pointer', 'value': 'coarse' if coarse else 'fine'},
      {'name': 'hover', 'value': 'none' if coarse else 'hover'},
    ]})
    name, _, val = self.home.owner.cookie.partition('=')
    c.send('Network.setCookie', {'name': name, 'value': val, 'domain': '127.0.0.1', 'path': '/'})
    c.navigate(self.home.base + '/')
    c.wait_for("!!S.board && S.convs.length > 0 && $('live').classList.contains('on')", timeout=20)
    c.eval(f"""(() => {{
      document.documentElement.dataset.theme = {theme!r};
      window.__errs = [];
      window.__csp = [];
      window.addEventListener('error', (e) => window.__errs.push(String(e.message || e)));
      window.addEventListener('unhandledrejection', (e) => window.__errs.push(String(e.reason || e)));
      document.addEventListener('securitypolicyviolation', (e) => window.__csp.push(e.violatedDirective + ':' + e.blockedURI));
    }})()""")
    return c

  def _assert_clean(self, c):
    res = c.eval('({ errs: window.__errs || [], csp: window.__csp || [] })')
    self.assertEqual(res['errs'], [], res)
    self.assertEqual(res['csp'], [], res)

  def _inject_worst_badges(self, c):
    c.eval("""(() => {
      const btn = document.querySelector('.conv-seg .seg-btn[aria-checked="false"]');
      if (!btn) return false;
      btn.querySelectorAll('.count-badge, .quiet-unread-dot').forEach((n) => n.remove());
      const q = document.createElement('span'); q.className = 'count-badge is-needs question-badge'; q.textContent = '?12';
      const u = document.createElement('span'); u.className = 'count-badge tnum'; u.textContent = '99+';
      btn.append(q, u);
      const pos = document.querySelector('#conv-list .conv-group-head.is-tab-head .pager-pos');
      if (pos) pos.textContent = '10/12';
      return true;
    })()""")

  def _sidebar_metrics(self, c):
    return c.eval("""(() => {
      const wrap = document.querySelector('.conv-list-wrap');
      const head = document.querySelector('#conv-list .conv-group-head.is-tab-head');
      const seg = head.querySelector('.conv-seg');
      const pg = head.querySelector('.pager');
      const btns = [...seg.querySelectorAll('.seg-btn')];
      const pBtns = pg ? [...pg.querySelectorAll('.pager-btn')] : [];
      const sr = seg.getBoundingClientRect();
      const pr = pg.getBoundingClientRect();
      const b1 = btns[btns.length - 1].getBoundingClientRect();
      return {
        pageOverflow: Math.round(document.documentElement.scrollWidth - innerWidth),
        headOverflow: Math.round(head.scrollWidth - head.clientWidth),
        wrapW: Math.round(wrap.getBoundingClientRect().width),
        wrapped: pr.top >= sr.bottom - 1,
        sameRow: Math.abs((sr.top + sr.height / 2) - (pr.top + pr.height / 2)) <= 4,
        actualOverlap: Math.abs(b1.top - pr.top) < 12 ? +(b1.right - pr.left).toFixed(1) : 0,
        segBtns: btns.map((b) => ({ w: Math.round(b.getBoundingClientRect().width), h: Math.round(b.getBoundingClientRect().height), ov: b.scrollWidth - b.clientWidth })),
        pBtns: pBtns.map((b) => ({ w: Math.round(b.getBoundingClientRect().width), h: Math.round(b.getBoundingClientRect().height) })),
      };
    })()""")

  def test_01_ipad_pro_coarse_sidebar_wrap_and_desktop_phone_parity_light_dark(self):
    for theme in ('light', 'dark'):
      with self.subTest(vp='ipad-pro-1200-coarse', theme=theme):
        c = self._open_page(1200, 900, theme=theme, mobile=False, coarse=True)
        c.eval("setTab('chats'), setConvWidth(290, false), true")
        c.wait_for("!!document.querySelector('#conv-list .conv-group-head.is-tab-head .pager')", timeout=8)
        self._inject_worst_badges(c)
        m = self._sidebar_metrics(c)
        self.assertLessEqual(m['pageOverflow'], 0, m)
        self.assertLessEqual(m['headOverflow'], 1, m)
        self.assertTrue(m['wrapped'], m)
        self.assertLessEqual(m['actualOverlap'], 0.5, m)
        for b in m['segBtns'] + m['pBtns']:
          self.assertGreaterEqual(b['h'], 44, b)
          self.assertGreaterEqual(b['w'], 44, b)
        self._assert_clean(c)

      with self.subTest(vp='ipad-pro-1366-coarse-resize', theme=theme):
        c = self._open_page(1366, 1024, theme=theme, mobile=False, coarse=True)
        c.eval("setTab('chats'), true")
        c.wait_for("!!document.querySelector('#conv-list .conv-group-head.is-tab-head .pager')", timeout=8)
        self._inject_worst_badges(c)
        for narrow in (290, 340):
          c.eval(f'setConvWidth({narrow}, false), true')
          m = self._sidebar_metrics(c)
          self.assertTrue(m['wrapped'], (narrow, m))
          self.assertLessEqual(m['actualOverlap'], 0.5, (narrow, m))
        # Widened past coarse wrap threshold: returns to clean 1-row with zero overlap.
        c.eval('setConvWidth(368, false), true')
        m_wide = self._sidebar_metrics(c)
        self.assertFalse(m_wide['wrapped'], m_wide)
        self.assertLessEqual(m_wide['actualOverlap'], 0.5, m_wide)
        self._assert_clean(c)

      with self.subTest(vp='phone-390-single-row', theme=theme):
        c = self._open_page(390, 844, theme=theme, mobile=True, coarse=True)
        c.eval("setTab('chats'), true")
        c.wait_for("!!document.querySelector('#conv-list .conv-group-head.is-tab-head .pager')", timeout=8)
        self._inject_worst_badges(c)
        m = self._sidebar_metrics(c)
        self.assertFalse(m['wrapped'], m)
        self.assertTrue(m['sameRow'], m)
        self.assertLessEqual(m['actualOverlap'], 0.5, m)
        self.assertLessEqual(m['pageOverflow'], 0, m)
        self._assert_clean(c)

      with self.subTest(vp='desktop-1440-fine-parity', theme=theme):
        c = self._open_page(1440, 900, theme=theme, mobile=False, coarse=False)
        c.eval("setTab('chats'), setConvWidth(290, false), true")
        c.wait_for("!!document.querySelector('#conv-list .conv-group-head.is-tab-head .pager')", timeout=8)
        self._inject_worst_badges(c)
        m = self._sidebar_metrics(c)
        self.assertFalse(m['wrapped'], m)
        self.assertTrue(m['sameRow'], m)
        self.assertLessEqual(m['actualOverlap'], 0.5, m)
        self._assert_clean(c)

  def test_02_task_timeline_drawer_touch_targets_and_interactions_light_dark(self):
    cases = [
      ('phone-360', 360, 780, True, True, 'light'),
      ('phone-390-dark', 390, 844, True, True, 'dark'),
      ('ipad-768-coarse', 768, 1024, False, True, 'light'),
      ('ipad-768-fine-dark', 768, 1024, False, False, 'dark'),
      ('ipad-1200-coarse', 1200, 900, False, True, 'light'),
    ]
    for label, w, h, mob, coarse, theme in cases:
      with self.subTest(case=label):
        c = self._open_page(w, h, theme=theme, mobile=mob, coarse=coarse)
        c.eval(f"""(() => {{
          const p = S.board.projects.find((x) => x.id === {self.home.project_id});
          const t = p.tasks.find((x) => x.id === {self.timeline_tid});
          openTaskHistory(p, t, true);
        }})()""")
        c.wait_for("!!document.querySelector('#task-history-dialog[open]') && LyraLazy.isLoaded('task-timeline')", timeout=10)
        c.wait_for("document.querySelectorAll('#th-list .th-item').length >= 1 || !$('th-gantt').hidden", timeout=10)

        # 1. Timeline (Gantt) tab geometry & touch targets.
        c.eval("document.querySelector('#th-view-bar [data-th-view=\"timeline\"]').click(), true")
        c.wait_for("!!document.querySelector('#th-gantt:not([hidden])')", timeout=6)
        tg = c.eval("""(() => {
          const dlg = $('task-history-dialog');
          const targets = [
            ...dlg.querySelectorAll('#th-download-svg, .th-close-x, #th-view-bar .tg-tab, .tg-zoom-ctl, .tg-coord-toggle'),
          ].filter((el) => !el.hidden && !el.closest('[hidden]') && getComputedStyle(el).display !== 'none');
          return {
            pageOverflow: Math.round(document.documentElement.scrollWidth - innerWidth),
            dlgOverflow: Math.round(dlg.scrollWidth - dlg.clientWidth),
            small: targets.map((el) => {
              const r = el.getBoundingClientRect();
              return { cls: el.className, w: +r.width.toFixed(1), h: +r.height.toFixed(1) };
            }).filter((x) => x.w < 43.5 || x.h < 43.5),
            count: targets.length,
          };
        })()""")
        self.assertLessEqual(tg['pageOverflow'], 0, tg)
        self.assertLessEqual(tg['dlgOverflow'], 1, tg)
        self.assertGreaterEqual(tg['count'], 3, tg)
        self.assertEqual(tg['small'], [], tg)

        # 2. Switch to Log tab -> verify legend buttons, evidence chips, Details summary >= 44px, and real interactions.
        c.eval("document.querySelector('#th-view-bar [data-th-view=\"log\"]').click(), true")
        c.wait_for("!!document.querySelector('#th-list:not([hidden]) .th-detail-fold summary')", timeout=6)
        log = c.eval("""(() => {
          const dlg = $('task-history-dialog');
          const targets = [
            ...dlg.querySelectorAll('.th-close-x, #th-view-bar .tg-tab, .tl-leg-btn, .tl-leg-reset, button.tl-chip, a.tl-chip, .th-detail-fold summary'),
          ].filter((el) => !el.hidden && !el.closest('[hidden]') && getComputedStyle(el).display !== 'none');
          return {
            pageOverflow: Math.round(document.documentElement.scrollWidth - innerWidth),
            dlgOverflow: Math.round(dlg.scrollWidth - dlg.clientWidth),
            small: targets.map((el) => {
              const r = el.getBoundingClientRect();
              return { tag: el.tagName, cls: el.className, w: +r.width.toFixed(1), h: +r.height.toFixed(1) };
            }).filter((x) => x.w < 43.5 || x.h < 43.5),
            count: targets.length,
          };
        })()""")
        self.assertLessEqual(log['pageOverflow'], 0, log)
        self.assertLessEqual(log['dlgOverflow'], 1, log)
        self.assertGreaterEqual(log['count'], 5, log)
        self.assertEqual(log['small'], [], log)

        # Expand Details disclosure, toggle a stage legend filter, and close the drawer cleanly.
        c.eval("document.querySelector('#th-list .th-detail-fold summary').click(), true")
        self.assertTrue(c.eval("document.querySelector('#th-list .th-detail-fold').open"))
        c.eval("document.querySelector('#task-history-dialog .tl-leg-btn').click(), true")
        self.assertTrue(c.eval("!!document.querySelector('#task-history-dialog .tl-leg-btn.is-selected')"))
        c.eval("document.querySelector('#task-history-dialog .th-close-x').click(), true")
        self.assertFalse(c.eval("$('task-history-dialog').open"))
        self._assert_clean(c)

  def test_03_image_lightbox_gallery_safe_area_and_dismiss_light_dark(self):
    # Static check: base .lyra-imgpop-dialog protects safe-area insets on landscape/notched >= 960px viewports too.
    css_src = (STATIC / 'imgpop.css').read_text(encoding='utf-8')
    self.assertIn('env(safe-area-inset-left, 0px)', css_src)
    self.assertIn('env(safe-area-inset-top, 0px)', css_src)
    self.assertIn('max-width: calc(100% - 16px)', css_src)

    cases = [
      ('phone-360-light', 360, 780, True, True, 'light'),
      ('phone-390-dark', 390, 844, True, True, 'dark'),
      ('ipad-768-coarse', 768, 1024, False, True, 'light'),
      ('ipad-1200-coarse-dark', 1200, 900, False, True, 'dark'),
    ]
    for label, w, h, mob, coarse, theme in cases:
      with self.subTest(case=label):
        c = self._open_page(w, h, theme=theme, mobile=mob, coarse=coarse)
        c.eval(f"openConv({self.home.task_conv}, {{ user: true }}), true")
        c.wait_for(f'S.conv && S.conv.id === {self.home.task_conv} && !!document.querySelector(\'.msg[data-msg-id="{self.wide_mid}"] .image-strip img\')', timeout=12)
        c.eval(f'document.querySelector(\'.msg[data-msg-id="{self.wide_mid}"] .image-strip img\').click(), true')
        c.wait_for("!!document.querySelector('#imgpop-dialog[open]') && document.querySelector('#imgpop-dialog .lyra-imgpop-img')?.complete", timeout=10)

        m = c.eval("""(() => {
          const d = $('imgpop-dialog');
          const dr = d.getBoundingClientRect();
          const bar = d.querySelector('.lyra-imgpop-bar');
          const br = bar.getBoundingClientRect();
          const btns = [...d.querySelectorAll('button, a')].filter((el) => !el.hidden && getComputedStyle(el).display !== 'none');
          return {
            pageOverflow: Math.round(document.documentElement.scrollWidth - innerWidth),
            dlgOverflow: Math.round(d.scrollWidth - d.clientWidth),
            inViewport: dr.left >= -0.5 && dr.top >= -0.5 && dr.right <= innerWidth + 0.5 && dr.bottom <= innerHeight + 0.5,
            barFits: br.left >= dr.left - 0.5 && br.right <= dr.right + 0.5,
            posText: d.querySelector('.lyra-imgpop-pos')?.textContent || '',
            btns: btns.map((el) => {
              const r = el.getBoundingClientRect();
              return { label: el.getAttribute('aria-label') || el.textContent.trim(), w: +r.width.toFixed(1), h: +r.height.toFixed(1) };
            }),
          };
        })()""")
        self.assertLessEqual(m['pageOverflow'], 0, m)
        self.assertLessEqual(m['dlgOverflow'], 1, m)
        self.assertTrue(m['inViewport'], m)
        self.assertTrue(m['barFits'], m)
        self.assertEqual(m['posText'], '1 / 2', m)
        self.assertGreaterEqual(len(m['btns']), 5, m)
        for b in m['btns']:
          self.assertGreaterEqual(b['w'], 43.5, b)
          self.assertGreaterEqual(b['h'], 43.5, b)

        # Navigate next -> 2 / 2, prev -> 1 / 2, then dismiss with Escape.
        c.eval("document.querySelector('#imgpop-dialog .lyra-imgpop-nav.is-next').click(), true")
        c.wait_for("document.querySelector('#imgpop-dialog .lyra-imgpop-pos')?.textContent === '2 / 2'", timeout=4)
        c.eval("document.querySelector('#imgpop-dialog .lyra-imgpop-nav.is-prev').click(), true")
        c.wait_for("document.querySelector('#imgpop-dialog .lyra-imgpop-pos')?.textContent === '1 / 2'", timeout=4)
        _key(c, 'Escape', 'Escape', 27)
        c.wait_for("!$('imgpop-dialog').open", timeout=4)

        # Reopen and dismiss via close button.
        c.eval(f'document.querySelector(\'.msg[data-msg-id="{self.wide_mid}"] .image-strip img\').click(), true')
        c.wait_for("$('imgpop-dialog').open", timeout=4)
        c.eval("document.querySelector('#imgpop-dialog .lyra-imgpop-close').click(), true")
        c.wait_for("!$('imgpop-dialog').open", timeout=4)
        self._assert_clean(c)

  def test_04_wide_markdown_tables_and_code_blocks_bubble_and_comments_phone(self):
    for w, h, theme in ((360, 780, 'light'), (390, 844, 'dark')):
      with self.subTest(w=w, theme=theme):
        c = self._open_page(w, h, theme=theme, mobile=True, coarse=True)
        c.eval(f"openConv({self.home.task_conv}, {{ user: true }}), true")
        c.wait_for(f'S.conv && S.conv.id === {self.home.task_conv} && !!document.querySelector(\'.msg[data-msg-id="{self.wide_mid}"] .md-table-wrap\')', timeout=12)

        md = c.eval(f"""(() => {{
          const msg = document.querySelector('.msg[data-msg-id="{self.wide_mid}"]');
          const bub = msg.querySelector('.bubble');
          const tables = [...msg.querySelectorAll('.md-table-wrap')].map((el) => {{
            el.scrollLeft = 80;
            const sl = el.scrollLeft;
            el.scrollLeft = 0;
            return {{ sw: el.scrollWidth, cw: el.clientWidth, scrolled: sl, ovx: getComputedStyle(el).overscrollBehaviorX, r: +el.getBoundingClientRect().right.toFixed(1) }};
          }});
          const pres = [...msg.querySelectorAll('.md-pre')].map((el) => {{
            el.scrollLeft = 80;
            const sl = el.scrollLeft;
            el.scrollLeft = 0;
            return {{ sw: el.scrollWidth, cw: el.clientWidth, scrolled: sl, ovx: getComputedStyle(el).overscrollBehaviorX, r: +el.getBoundingClientRect().right.toFixed(1) }};
          }});
          const copies = [...msg.querySelectorAll('.md-code-copy')].map((el) => {{
            const r = el.getBoundingClientRect();
            return {{ w: +r.width.toFixed(1), h: +r.height.toFixed(1) }};
          }});
          return {{
            pageOverflow: Math.round(document.documentElement.scrollWidth - innerWidth),
            bubR: +bub.getBoundingClientRect().right.toFixed(1),
            bubOverflow: Math.round(bub.scrollWidth - bub.clientWidth),
            tables, pres, copies,
          }};
        }})()""")
        self.assertLessEqual(md['pageOverflow'], 0, md)
        self.assertLessEqual(md['bubR'], w + 0.5, md)
        self.assertLessEqual(md['bubOverflow'], 1, md)
        self.assertGreaterEqual(len(md['tables']), 3, md)
        self.assertGreaterEqual(len(md['pres']), 3, md)
        for t in md['tables']:
          self.assertGreater(t['sw'], t['cw'], t)
          self.assertGreater(t['scrolled'], 0, t)
          self.assertEqual(t['ovx'], 'contain', t)
          self.assertLessEqual(t['r'], w + 0.5, t)
        for p in md['pres']:
          self.assertGreater(p['sw'], p['cw'], p)
          self.assertGreater(p['scrolled'], 0, p)
          self.assertEqual(p['ovx'], 'contain', p)
          self.assertLessEqual(p['r'], w + 0.5, p)
        for cp in md['copies']:
          self.assertGreaterEqual(cp['w'], 43.5, cp)
          self.assertGreaterEqual(cp['h'], 43.5, cp)

        # Open comment thread sheet and verify wide table & code block scroll inside without expanding sheet.
        c.wait_for(f'!!document.querySelector(\'.msg[data-msg-id="{self.wide_mid}"] .comment-count\')', timeout=8)
        c.eval(f'document.querySelector(\'.msg[data-msg-id="{self.wide_mid}"] .comment-count\').click(), true')
        c.wait_for("!!document.querySelector('.comment-msg-body .md-table-wrap')", timeout=10)
        cm = c.eval("""(() => {
          const host = document.querySelector('.float-shell:not([hidden]), dialog.comment-sheet[open]');
          const tw = host.querySelector('.comment-msg-body .md-table-wrap');
          const pre = host.querySelector('.comment-msg-body .md-pre');
          tw.scrollLeft = 60; const twSl = tw.scrollLeft; tw.scrollLeft = 0;
          pre.scrollLeft = 60; const preSl = pre.scrollLeft; pre.scrollLeft = 0;
          return {
            pageOverflow: Math.round(document.documentElement.scrollWidth - innerWidth),
            hostOverflow: Math.round(host.scrollWidth - host.clientWidth),
            twSw: tw.scrollWidth, twCw: tw.clientWidth, twSl,
            preSw: pre.scrollWidth, preCw: pre.clientWidth, preSl,
          };
        })()""")
        self.assertLessEqual(cm['pageOverflow'], 0, cm)
        self.assertLessEqual(cm['hostOverflow'], 1, cm)
        self.assertGreater(cm['twSw'], cm['twCw'], cm)
        self.assertGreater(cm['twSl'], 0, cm)
        self.assertGreater(cm['preSw'], cm['preCw'], cm)
        self.assertGreater(cm['preSl'], 0, cm)
        c.eval("document.querySelector('.float-shell:not([hidden]) .float-close, dialog.comment-sheet[open] .float-close').click(), true")
        self._assert_clean(c)

  def test_05_mobile_and_ipad_dialogs_members_pins_projects_settings_light_dark(self):
    cases = [
      ('phone-360-light', 360, 780, True, True, 'light'),
      ('ipad-768-coarse-dark', 768, 1024, False, True, 'dark'),
      ('ipad-768-fine-light', 768, 1024, False, False, 'light'),
      ('ipad-1200-coarse-dark', 1200, 900, False, True, 'dark'),
    ]
    for label, w, h, mob, coarse, theme in cases:
      with self.subTest(case=label):
        c = self._open_page(w, h, theme=theme, mobile=mob, coarse=coarse)

        # 1. Task chat header (.task-badge-btn), pinned bar & popover, and members drawer.
        c.eval(f"openConv({self.home.task_conv}, {{ user: true }}), true")
        c.wait_for(f"S.conv && S.conv.id === {self.home.task_conv} && !!document.querySelector('#pinned-bar:not([hidden]) .pinned-bar-count')", timeout=12)

        hdr = c.eval("""(() => {
          const b = document.querySelector('#conv-header .task-badge-btn');
          const r = b.getBoundingClientRect();
          const pb = $('pinned-bar');
          const pBtns = [...pb.querySelectorAll('button')].filter((el) => !el.hidden && getComputedStyle(el).display !== 'none').map((el) => {
            const x = el.getBoundingClientRect();
            return { cls: el.className, w: +x.width.toFixed(1), h: +x.height.toFixed(1) };
          });
          return { pageOverflow: Math.round(document.documentElement.scrollWidth - innerWidth), badgeW: +r.width.toFixed(1), badgeH: +r.height.toFixed(1), pBtns };
        })()""")
        self.assertLessEqual(hdr['pageOverflow'], 0, hdr)
        self.assertGreaterEqual(hdr['badgeW'], 43.5, hdr)
        self.assertGreaterEqual(hdr['badgeH'], 43.5, hdr)
        for pb in hdr['pBtns']:
          self.assertGreaterEqual(pb['h'], 43.5, pb)

        # Open pinned popover & check row + close + unpin targets.
        c.eval("document.querySelector('#pinned-bar .pinned-bar-count').click(), true")
        c.wait_for("!!document.querySelector('#pinned-popover:not([hidden]) .pinned-row-main')", timeout=6)
        pp = c.eval("""(() => {
          const pop = $('pinned-popover');
          const small = [...pop.querySelectorAll('button')].filter((el) => !el.hidden && getComputedStyle(el).display !== 'none').map((el) => {
            const r = el.getBoundingClientRect();
            return { cls: el.className, w: +r.width.toFixed(1), h: +r.height.toFixed(1) };
          }).filter((x) => x.w < 43.5 || x.h < 43.5);
          return { ov: Math.round(pop.scrollWidth - pop.clientWidth), small };
        })()""")
        self.assertLessEqual(pp['ov'], 1, pp)
        self.assertEqual(pp['small'], [], pp)
        c.eval("document.querySelector('#pinned-popover .pinned-pop-close').click(), true")

        # Open members drawer & check lead-radio, member-memory, close, add, msg-btn >= 44px.
        c.eval("openMembers(S.conv.id), true")
        c.wait_for("!!document.querySelector('#members-drawer[open] .drawer-row')", timeout=8)
        time.sleep(0.35)
        mem = c.eval("""(() => {
          const d = $('members-drawer');
          const small = [...d.querySelectorAll('button')].filter((el) => !el.hidden && !el.closest('[hidden]') && getComputedStyle(el).display !== 'none').map((el) => {
            const r = el.getBoundingClientRect();
            return { cls: el.className, w: +r.width.toFixed(1), h: +r.height.toFixed(1) };
          }).filter((x) => x.w < 43.5 || x.h < 43.5);
          return { ov: Math.round(d.scrollWidth - d.clientWidth), small };
        })()""")
        self.assertLessEqual(mem['ov'], 1, mem)
        self.assertEqual(mem['small'], [], mem)
        c.eval("$('members-close').click(), true")

        # On tablet/iPad (>= 640px), also verify project chat .conv-face-btn and .conv-actions-menu .ctx-item >= 44px.
        if not mob:
          c.eval(f"openConv({self.home.project_conv}, {{ user: true }}), true")
          c.wait_for(f"S.conv && S.conv.id === {self.home.project_conv} && !!document.querySelector('#conv-header .conv-face-btn')", timeout=8)
          fb = c.eval("(() => { const r = document.querySelector('#conv-header .conv-face-btn').getBoundingClientRect(); return { w: +r.width.toFixed(1), h: +r.height.toFixed(1) }; })()")
          self.assertGreaterEqual(fb['w'], 43.5, fb)
          self.assertGreaterEqual(fb['h'], 43.5, fb)
          c.eval("document.querySelector('#conv-header .conv-face-btn').click(), true")
          c.wait_for("!!document.querySelector('.conv-actions-menu:not([hidden]) .ctx-item')", timeout=6)
          gm = c.eval("(() => [...document.querySelectorAll('.conv-actions-menu:not([hidden]) .ctx-item')].map((b) => ({ txt: b.textContent.trim(), h: +b.getBoundingClientRect().height.toFixed(1) })))()")
          self.assertGreaterEqual(len(gm), 2, gm)
          for item in gm:
            self.assertGreaterEqual(item['h'], 43.5, item)
          c.eval("closeConvOverflowMenu(), true")

        # 2. Settings/Account (#avatar-dialog overview + edit) & Favorites (#fav-dialog).
        c.eval("$('guest-identity').click(), true")
        c.wait_for("!!document.querySelector('#avatar-dialog[open]')", timeout=8)
        c.eval("document.querySelector('#av-profile').click(), true")
        av = c.eval("""(() => {
          const d = $('avatar-dialog');
          const small = [...d.querySelectorAll('button')].filter((el) => !el.hidden && !el.closest('[hidden]') && getComputedStyle(el).display !== 'none').map((el) => {
            const r = el.getBoundingClientRect();
            return { id: el.id, cls: el.className, w: +r.width.toFixed(1), h: +r.height.toFixed(1) };
          }).filter((x) => x.w < 43.5 || x.h < 43.5);
          return { ov: Math.round(d.scrollWidth - d.clientWidth), small };
        })()""")
        self.assertLessEqual(av['ov'], 1, av)
        self.assertEqual(av['small'], [], av)
        c.eval("document.querySelector('#av-back').click(), true")
        c.eval("$('fav-open').click(), true")
        c.wait_for("!!document.querySelector('#fav-dialog[open]')", timeout=8)
        fav = c.eval("""(() => {
          const d = $('fav-dialog');
          const small = [...d.querySelectorAll('button')].filter((el) => !el.hidden && !el.closest('[hidden]') && getComputedStyle(el).display !== 'none').map((el) => {
            const r = el.getBoundingClientRect();
            return { cls: el.className, w: +r.width.toFixed(1), h: +r.height.toFixed(1) };
          }).filter((x) => x.w < 43.5 || x.h < 43.5);
          return { ov: Math.round(d.scrollWidth - d.clientWidth), small };
        })()""")
        self.assertLessEqual(fav['ov'], 1, fav)
        self.assertEqual(fav['small'], [], fav)
        c.eval("$('fav-close').click(), true")
        c.eval("if ($('avatar-dialog').open) $('avatar-dialog').close(), true")

        # 3. Projects pane (filters, edit, fav-btn, project-guests popover), Task dialog & Project dialog (.wd-switch).
        c.eval("setTab('projects'), true")
        c.wait_for(f'LyraLazy.isLoaded("projects-ui") && !!document.querySelector(\'#projects .proj-card[data-project-id="{self.home.project_id}"] .proj-card-main\')', timeout=10)
        c.eval(f'document.querySelector(\'#projects .proj-card[data-project-id="{self.home.project_id}"] .proj-card-main\').click(), true')
        c.wait_for("!!document.querySelector('#pane-projects .project-guests-btn')", timeout=8)
        proj = c.eval("""(() => {
          const pane = $('pane-projects');
          const visible = [...pane.querySelectorAll('.filter, .task-side button, .fav-btn, .project-guests-btn')].filter((el) => {
            if (el.hidden || el.closest('[hidden]') || getComputedStyle(el).display === 'none') return false;
            const r = el.getBoundingClientRect();
            return r.width > 0 && r.height > 0;
          });
          const small = visible.map((el) => {
            const r = el.getBoundingClientRect();
            return { cls: el.className, txt: el.textContent.trim().slice(0, 14), w: +r.width.toFixed(1), h: +r.height.toFixed(1) };
          }).filter((x) => x.w < 43.5 || x.h < 43.5);
          return { pageOverflow: Math.round(document.documentElement.scrollWidth - innerWidth), checked: visible.length, small };
        })()""")
        self.assertLessEqual(proj['pageOverflow'], 0, proj)
        self.assertGreaterEqual(proj['checked'], 6, proj)
        self.assertEqual(proj['small'], [], proj)

        c.eval("document.querySelector('#pane-projects .project-guests-btn').click(), true")
        c.wait_for("!!document.querySelector('#project-guests-popover:not([hidden]) .pg-actions button')", timeout=6)
        pg = c.eval("""(() => {
          const pop = $('project-guests-popover');
          const small = [...pop.querySelectorAll('button')].filter((el) => !el.hidden && getComputedStyle(el).display !== 'none').map((el) => {
            const r = el.getBoundingClientRect();
            return { cls: el.className, w: +r.width.toFixed(1), h: +r.height.toFixed(1) };
          }).filter((x) => x.w < 43.5 || x.h < 43.5);
          return { ov: Math.round(pop.scrollWidth - pop.clientWidth), small };
        })()""")
        self.assertLessEqual(pg['ov'], 1, pg)
        self.assertEqual(pg['small'], [], pg)
        c.eval("document.querySelector('#project-guests-popover .pinned-pop-close').click(), true")

        # Task dialog & Project dialog watchdog switch >= 44px.
        c.eval(f"openTaskDialog(S.board.projects.find((x) => x.id === {self.home.project_id})), true")
        c.wait_for("!!document.querySelector('#task-dialog[open] .wd-switch')", timeout=6)
        wd_t = c.eval("document.querySelector('#task-dialog .wd-switch').getBoundingClientRect().height")
        self.assertGreaterEqual(wd_t, 43.5)
        c.eval("document.querySelector('#task-dialog [data-close]').click(), true")

        c.eval("openProjectDialog(), true")
        c.wait_for("!!document.querySelector('#project-dialog[open] .wd-switch')", timeout=6)
        wd_p = c.eval("document.querySelector('#project-dialog .wd-switch').getBoundingClientRect().height")
        self.assertGreaterEqual(wd_p, 43.5)
        c.eval("document.querySelector('#project-dialog [data-close]').click(), true")

        # 4. Agents pane quiet-disclosure >= 44px.
        if w < 1200:
          c.eval("setTab('agents'), true")
        c.wait_for("!!document.querySelector('#pane-agents .quiet-disclosure')", timeout=6)
        qd = c.eval("document.querySelector('#pane-agents .quiet-disclosure').getBoundingClientRect().height")
        self.assertGreaterEqual(qd, 43.5)
        self._assert_clean(c)


if __name__ == '__main__':
  unittest.main()
