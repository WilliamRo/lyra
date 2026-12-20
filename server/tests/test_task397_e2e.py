"""Task #397 Part 2 end-to-end tests: Option A compact small-message runs in real Chrome.

Strictly synthetic fixtures only (never touches live Hold'em widgets).
Covers:
  1. Cold-boot lazy isolation (ordinary chats never fetch compact-runs.js/.css), quiet unread dot,
     quiet notice suppression, desktop & 390px M81 inset-face pill layout, and bootstrap reload compaction.
  2. Expanded inline tray, sticky header, 50/page newest-first pager ("Showing X of Y" -> "Start of run"),
     Open table ↗ live float & ended-widget jumpToMessage fallback, and Escape focus return.
  3. O(1) SSE trailing-pill folding (0 GET /messages fetches), live dot, top prepend vs scrolled "N new ↑"
     chip, and read-cursor dot clearing.
  4. #id jump auto-open (loaded run and around= unloaded run) and cross-page split-run merge.
  5. Guest masked compact runs, HTTP 500 error + Retry recovery, and prefers-reduced-motion.
"""

import json
import os
from pathlib import Path, PurePosixPath
import shutil
import subprocess
import sys
import threading
import time
import unittest

TESTS = Path(__file__).resolve().parent
for _p in (TESTS.parent, TESTS, TESTS / 'js'):
  if str(_p) not in sys.path:
    sys.path.insert(0, str(_p))

import test_board_e2e as board  # noqa: E402
from cdp import Chrome  # noqa: E402

SAMPLE_SECRET_PATH = str(PurePosixPath('/', 'home', 'maskfixture', 'secret.txt'))
WIDGET_HTML = (
  '<!doctype html><html><body style="margin:0;padding:8px;font-family:sans-serif">'
  '<p>Synthetic Task 397 probe</p>'
  '</body></html>'
)


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task397CompactRunsE2E(unittest.TestCase):
  click = board.WiredBoardTests.board_click

  def setUp(self):
    self.home = board.SeededBoard()
    self.addCleanup(self.home.close)
    self.home.seed()
    self.proxy = board.QAProxy(self.home)
    self.addCleanup(self.proxy.close)
    self.qa = self.proxy.qa
    self.agent = self.home.agents['dario']
    self.other_conv = self.home.conv['dario']

  def _new_conv(self, title='Compact Runs Probe'):
    proj = self.home.owner.call('POST', '/api/v1/projects', {
      'name': title,
      'member_ids': [self.home.ids['dario']],
    })['project']
    return proj['conversation_id']

  def _send_widget(self, cid, title='Synthetic Table'):
    return self.agent.call('POST', f'/api/v1/conversations/{cid}/widgets', {
      'html': WIDGET_HTML,
      'mode': 'live',
      'title': title,
      'summary': f'Summary for {title}.',
      'height_hint': 140,
      'public': {'n': 1},
    })['message']

  def _end_widget(self, mid, title='Synthetic Table'):
    st = self.agent.call('GET', f'/api/v1/messages/{mid}/widget')
    self.agent.call('PATCH', f'/api/v1/messages/{mid}/widget', {
      'expected_rev': st['rev'],
      'ended': True,
      'summary': f'{title} ended.',
    })

  def _send_compact(self, cid, body, key='probe:updates', kind='hand', title='SyntheticTable',
                    quiet=True, summary=None, widget_message_id=None, widget_rev=None):
    compact = {'key': key, 'kind': kind, 'title': title, 'quiet': quiet}
    if summary is not None:
      compact['summary'] = summary
    if widget_message_id is not None:
      compact['widget_message_id'] = widget_message_id
    if widget_rev is not None:
      compact['widget_rev'] = widget_rev
    return self.agent.call('POST', f'/api/v1/conversations/{cid}/messages', {
      'body': body,
      'compact': compact,
    })['message']

  def _page(self, w=1280, h=800, mobile=False, theme='light', cookie=None, reduced_motion=False, base=None):
    c = Chrome().open_page(w, h, mobile=mobile)
    self.addCleanup(c.close)
    c.send('Emulation.setDeviceMetricsOverride', {
      'width': w, 'height': h, 'deviceScaleFactor': 2 if mobile else 1, 'mobile': mobile,
    })
    features = [{'name': 'prefers-color-scheme', 'value': theme}]
    if reduced_motion:
      features.append({'name': 'prefers-reduced-motion', 'value': 'reduce'})
    c.send('Emulation.setEmulatedMedia', {'features': features})
    c.send('Page.addScriptToEvaluateOnNewDocument', {'source': """
      window.__errs = [];
      window.__csp = [];
      window.__notices = [];
      window.addEventListener('error', (e) => window.__errs.push(String(e.message || e.error || e)));
      window.addEventListener('unhandledrejection', (e) => window.__errs.push(String(e.reason || e)));
      document.addEventListener('securitypolicyviolation', (e) => window.__csp.push(e.violatedDirective + ':' + e.blockedURI));
      try {
        window.Notification = function (title, opts) { window.__notices.push({ title, opts }); };
        window.Notification.permission = 'granted';
        window.Notification.requestPermission = () => Promise.resolve('granted');
      } catch (_e) {}
    """})
    raw_cookie = cookie or self.home.owner.cookie
    name, _, val = raw_cookie.partition('=')
    c.send('Network.setCookie', {'name': name, 'value': val, 'domain': '127.0.0.1', 'path': '/'})
    c.navigate((base or self.proxy.base) + '/')
    c.wait_for('!!S.board', timeout=12)
    return c

  def _open_conv(self, c, cid, wait_compact=False):
    c.eval(f'setTab("chats"); openConv({int(cid)}); true')
    c.wait_for(f'S.conv && S.conv.id === {int(cid)} && S.msgsConvId === {int(cid)}', timeout=10)
    if wait_compact:
      c.wait_for(
        '!!window.LyraCompactRuns && !!document.querySelector(".msg.is-compact-run:not([data-lw-audit=\\"stub\\"])")',
        timeout=10,
      )

  def _assert_clean(self, c, allow_paths=()):
    self.assertEqual(c.eval('window.__errs'), [])
    self.assertEqual(c.eval('window.__csp'), [])
    problems = []
    for p in c.console_problems():
      if 'status of 401 (Unauthorized)' in p and '/api/v1/bootstrap?compact=1]' in p:
        continue
      if any(ap in p for ap in allow_paths):
        continue
      problems.append(p)
    self.assertEqual(problems, [], problems)

  def test_01_cold_boot_lazy_isolation_and_pill_desktop_and_phone(self):
    cr_conv = self._new_conv('CR Isolation')
    w = self._send_widget(cr_conv, 'LongSyntheticTableName')
    # Mark the non-quiet widget message read before posting quiet updates so unread_count stays 0.
    self.home.owner.call('POST', f'/api/v1/conversations/{cr_conv}/read', {'last_read_message_id': w['id']})
    c = self._page(1280, 800, mobile=False)
    self._open_conv(c, self.other_conv)
    loaded = c.eval("""performance.getEntriesByType('resource')
      .map(e => e.name).filter(n => n.includes('compact-runs.'))""")
    self.assertEqual(loaded, [], loaded)

    # Post 6 quiet coalescable updates while owner is viewing another chat.
    for i in range(1, 7):
      self._send_compact(
        cr_conv,
        f'Hand {i} complete',
        title='LongSyntheticTableName',
        summary=f'Hand {i} summary',
        widget_message_id=w['id'],
        widget_rev=1,
      )
    c.wait_for(
      f"""(() => {{
        const cv = (S.convs || []).find(x => x.id === {cr_conv});
        return !!(cv && cv.unread_quiet === true && (cv.unread_count || 0) === 0);
      }})()""",
      timeout=10,
    )
    self.assertEqual(c.eval('window.__notices.length'), 0)
    # Switch to Projects tab in sidebar and check quiet-unread-dot on cr_conv row.
    c.eval("setConvTab('group'); true")
    has_quiet_dot = c.eval(
      f"""!!document.querySelector('[data-conv-id="{cr_conv}"] .quiet-unread-dot')"""
    )
    self.assertTrue(has_quiet_dot, 'Expected .quiet-unread-dot on quiet unread conversation row')

    # Open compact-runs chat at desktop 1280x800.
    self._open_conv(c, cr_conv, wait_compact=True)
    info = c.eval("""(() => {
      const row = document.querySelector('.msg.lw-audit.is-compact-run');
      const btn = row.querySelector('.lw-audit-btn');
      const b = btn.getBoundingClientRect();
      return {
        audit: row.dataset.lwAudit,
        count: btn.querySelector('b')?.textContent || '',
        chip: btn.querySelector('.lw-audit-chip')?.textContent || '',
        latest: btn.querySelector('.lw-audit-latest')?.textContent || '',
        time: btn.querySelector('.lw-audit-time')?.textContent || '',
        hasChev: !!btn.querySelector('.lw-audit-chev svg'),
        hasDot: !!btn.querySelector('.lw-audit-dot.is-quiet'),
        btnH: Math.round(b.height),
      };
    })()""")
    self.assertNotEqual(info['audit'], 'stub')
    self.assertEqual(info['count'], '6 updates')
    self.assertEqual(info['chip'], 'LongSyntheticTableName')
    self.assertIn('Hand 6 summary', info['latest'])
    self.assertTrue(info['time'])
    self.assertTrue(info['hasChev'])
    self.assertTrue(info['hasDot'])
    self.assertGreaterEqual(info['btnH'], 28)
    self._assert_clean(c)

    # Check reload restores compacted active_messages via bootstrap?compact=1&conv_id=...&compact_runs=1.
    c.navigate(self.proxy.base + '/')
    c.wait_for(f'!!S.board && S.conv && S.conv.id === {cr_conv} && S.msgsConvId === {cr_conv}', timeout=12)
    c.wait_for('!!window.LyraCompactRuns && !!document.querySelector(".msg.is-compact-run:not([data-lw-audit=\\"stub\\"])")', timeout=10)
    boot_urls = c.eval("""performance.getEntriesByType('resource')
      .map(e => e.name).filter(n => n.includes('/api/v1/bootstrap'))""")
    self.assertTrue(any(f'conv_id={cr_conv}&compact_runs=1' in u for u in boot_urls), boot_urls)
    self.assertTrue(c.eval('S.msgs.some(m => m.message_kind === "compact_run")'))

    # Check 390px phone M81 inset-face pill layout & chip truncation.
    p = self._page(390, 844, mobile=True)
    self._open_conv(p, cr_conv, wait_compact=True)
    phone = p.eval("""(() => {
      const btn = document.querySelector('.msg.lw-audit.is-compact-run .lw-audit-btn');
      const chip = btn.querySelector('.lw-audit-chip');
      const r = btn.getBoundingClientRect();
      const bf = getComputedStyle(btn, '::before');
      const cs = getComputedStyle(chip);
      return {
        btnH: Math.round(r.height),
        beforeTop: parseFloat(bf.top),
        beforeBottom: parseFloat(bf.bottom),
        beforeStyle: bf.borderTopStyle,
        chipMaxW: cs.maxWidth,
        chipOverflow: cs.overflow,
        hScroll: document.documentElement.scrollWidth - document.documentElement.clientWidth,
      };
    })()""")
    self.assertGreaterEqual(phone['btnH'], 44, phone)
    self.assertEqual(phone['beforeStyle'], 'dashed', phone)
    self.assertAlmostEqual(phone['beforeTop'], 5.0, delta=0.5)
    self.assertAlmostEqual(phone['beforeBottom'], 5.0, delta=0.5)
    self.assertEqual(phone['chipOverflow'], 'hidden', phone)
    self.assertLessEqual(phone['hScroll'], 0, phone)
    self._assert_clean(p)

  def test_02_inline_tray_pager_open_table_and_keyboard(self):
    cr_conv = self._new_conv('CR Pager')
    w = self._send_widget(cr_conv, 'PokerTable')
    for i in range(1, 66):
      self._send_compact(
        cr_conv,
        f'Action {i}',
        title='PokerTable',
        summary=f'Move #{i}',
        widget_message_id=w['id'],
        widget_rev=i,
      )
    c = self._page(1280, 800, mobile=False)
    self._open_conv(c, cr_conv, wait_compact=True)

    self.click(c, '.msg.lw-audit.is-compact-run .lw-audit-btn')
    c.wait_for('document.querySelectorAll(".lw-tray-row").length === 50', timeout=10)
    tray_info = c.eval("""(() => {
      const btn = document.querySelector('.msg.lw-audit.is-compact-run .lw-audit-btn');
      const tray = document.querySelector('.lw-audit-tray');
      const head = tray.querySelector('.lw-tray-head');
      const rows = Array.from(tray.querySelectorAll('.lw-tray-row'));
      return {
        expanded: btn.getAttribute('aria-expanded'),
        controlsMatch: btn.getAttribute('aria-controls') === tray.id,
        sticky: getComputedStyle(head).position,
        firstText: rows[0].querySelector('.lw-tray-text').textContent,
        lastText: rows[49].querySelector('.lw-tray-text').textContent,
        hasLatestPill: !!rows[0].querySelector('.lw-tray-pill.is-latest'),
        status: tray.querySelector('.lw-tray-status').textContent,
        moreBtn: !!tray.querySelector('.lw-tray-more'),
      };
    })()""")
    self.assertEqual(tray_info['expanded'], 'true')
    self.assertTrue(tray_info['controlsMatch'])
    self.assertEqual(tray_info['sticky'], 'sticky')
    self.assertEqual(tray_info['firstText'], 'Move #65')
    self.assertEqual(tray_info['lastText'], 'Move #16')
    self.assertTrue(tray_info['hasLatestPill'])
    self.assertEqual(tray_info['status'], 'Showing 50 of 65')
    self.assertTrue(tray_info['moreBtn'])

    # Load older page while scrolled to the footer button preserves scrollTop.
    c.eval('document.querySelector(".lw-tray-more").scrollIntoView({block:"center", behavior:"instant"}); true')
    saved_scroll = c.eval('document.querySelector(".lw-audit-tray").scrollTop')
    self.assertGreater(saved_scroll, 0)
    self.click(c, '.lw-tray-more')
    c.wait_for('document.querySelectorAll(".lw-tray-row").length === 65', timeout=10)
    after_more = c.eval("""(() => ({
      scrollTop: document.querySelector('.lw-audit-tray').scrollTop,
      status: document.querySelector('.lw-tray-status').textContent,
      moreBtn: !!document.querySelector('.lw-tray-more'),
      lastText: document.querySelectorAll('.lw-tray-row')[64].querySelector('.lw-tray-text').textContent,
    }))()""")
    self.assertEqual(after_more['status'], 'Start of run')
    self.assertFalse(after_more['moreBtn'])
    self.assertEqual(after_more['lastText'], 'Move #1')
    self.assertEqual(after_more['scrollTop'], saved_scroll)

    # Open table ↗ floats live widget.
    self.click(c, '.lw-tray-open')
    c.wait_for(f'!!document.querySelector(".lw-card.is-floating[data-widget-mid=\\"{w["id"]}\\"]")', timeout=10)
    # Close float, end widget, click Open table ↗ -> fallback jumps to widget message row.
    c.eval(f'widgetsUI && widgetsUI.closeRuntime({w["id"]}); true')
    self._end_widget(w['id'], 'PokerTable')
    c.wait_for(f'!document.querySelector(".lw-card.is-floating[data-widget-mid=\\"{w["id"]}\\"]")', timeout=8)
    self.click(c, '.lw-tray-open')
    c.wait_for(f'!!document.querySelector(".msg[data-msg-id=\\"{w["id"]}\\"]")', timeout=8)
    c.wait_for(
      f'S.jump.id === {w["id"]} || !!document.querySelector(".msg[data-msg-id=\\"{w["id"]}\\"].is-jump")',
      timeout=8,
    )

    # Escape inside tray collapses and restores focus to pill button.
    c.eval('document.querySelector(".lw-tray-open").focus(); true')
    c.send('Input.dispatchKeyEvent', {'type': 'keyDown', 'key': 'Escape', 'code': 'Escape', 'windowsVirtualKeyCode': 27})
    c.send('Input.dispatchKeyEvent', {'type': 'keyUp', 'key': 'Escape', 'code': 'Escape', 'windowsVirtualKeyCode': 27})
    c.wait_for('!document.querySelector(".lw-audit-tray")', timeout=5)
    restored = c.eval("""(() => {
      const btn = document.querySelector('.msg.lw-audit.is-compact-run .lw-audit-btn');
      return { expanded: btn.getAttribute('aria-expanded'), focused: document.activeElement === btn };
    })()""")
    self.assertEqual(restored['expanded'], 'false')
    self.assertTrue(restored['focused'])
    self._assert_clean(c)

  def test_03_o1_sse_trailing_fold_and_scrolled_new_chip(self):
    cr_conv = self._new_conv('CR SSE')
    for i in range(1, 16):
      self._send_compact(cr_conv, f'Tick {i}', summary=f'Tick {i}')
    c = self._page(1280, 800, mobile=False)
    self._open_conv(c, cr_conv, wait_compact=True)
    # Wait briefly for any initial trailing reload to settle before snapshotting /messages GET count.
    time.sleep(0.4)
    before_fetches = c.eval(
      f"""performance.getEntriesByType('resource')
        .filter(e => e.name.includes('/api/v1/conversations/{cr_conv}/messages')).length"""
    )

    # Two SSE coalescable updates fold in O(1) with ZERO /messages fetches.
    self._send_compact(cr_conv, 'Tick 16', summary='Tick 16')
    self._send_compact(cr_conv, 'Tick 17', summary='Tick 17')
    c.wait_for(
      'document.querySelector(".msg.lw-audit.is-compact-run b")?.textContent === "17 updates"',
      timeout=10,
    )
    time.sleep(0.4)
    after_fetches = c.eval(
      f"""performance.getEntriesByType('resource')
        .filter(e => e.name.includes('/api/v1/conversations/{cr_conv}/messages')).length"""
    )
    self.assertEqual(after_fetches, before_fetches, f'Expected 0 /messages fetches during SSE fold: {before_fetches} -> {after_fetches}')
    self.assertTrue(c.eval('!!document.querySelector(".msg.lw-audit.is-compact-run .lw-audit-dot.is-live")'))

    # Open tray at top -> live prepend with .is-new and moved .is-latest.
    self.click(c, '.msg.lw-audit.is-compact-run .lw-audit-btn')
    c.wait_for('document.querySelectorAll(".lw-tray-row").length === 17', timeout=10)
    self._send_compact(cr_conv, 'Tick 18', summary='Tick 18')
    c.wait_for('document.querySelectorAll(".lw-tray-row").length === 18', timeout=10)
    top_state = c.eval("""(() => {
      const rows = document.querySelectorAll('.lw-tray-row');
      return {
        first: rows[0].querySelector('.lw-tray-text').textContent,
        isNew: rows[0].classList.contains('is-new'),
        firstLatest: !!rows[0].querySelector('.lw-tray-pill.is-latest'),
        secondLatest: !!rows[1].querySelector('.lw-tray-pill.is-latest'),
        headCount: document.querySelector('.lw-tray-count').textContent,
      };
    })()""")
    self.assertEqual(top_state['first'], 'Tick 18')
    self.assertTrue(top_state['isNew'])
    self.assertTrue(top_state['firstLatest'])
    self.assertFalse(top_state['secondLatest'])
    self.assertEqual(top_state['headCount'], '18 updates')

    # Scroll down inside tray -> new SSE row shows "1 new ↑" chip without jumping scrollTop.
    c.eval('document.querySelector(".lw-audit-tray").scrollTop = 200; true')
    scrolled_pos = c.eval('document.querySelector(".lw-audit-tray").scrollTop')
    self.assertGreater(scrolled_pos, 100)
    self._send_compact(cr_conv, 'Tick 19', summary='Tick 19')
    c.wait_for('!document.querySelector(".lw-tray-new").hidden', timeout=10)
    chip_state = c.eval("""(() => ({
      text: document.querySelector('.lw-tray-new').textContent,
      scrollTop: document.querySelector('.lw-audit-tray').scrollTop,
      rows: document.querySelectorAll('.lw-tray-row').length,
    }))()""")
    self.assertEqual(chip_state['text'], '1 new \u2191')
    self.assertEqual(chip_state['scrollTop'], scrolled_pos)
    self.assertEqual(chip_state['rows'], 18)

    # Clicking the chip flushes pending new row and scrolls to top.
    self.click(c, '.lw-tray-new')
    c.wait_for('document.querySelectorAll(".lw-tray-row").length === 19', timeout=5)
    flushed = c.eval("""(() => ({
      hidden: document.querySelector('.lw-tray-new').hidden,
      scrollTop: document.querySelector('.lw-audit-tray').scrollTop,
      first: document.querySelectorAll('.lw-tray-row')[0].querySelector('.lw-tray-text').textContent,
    }))()""")
    self.assertTrue(flushed['hidden'])
    self.assertEqual(flushed['scrollTop'], 0)
    self.assertEqual(flushed['first'], 'Tick 19')

    # Explicit user read clears unread_quiet and pill unread_count.
    c.eval('allowDisplayedThreadRead(); maybeMarkRead(); true')
    c.wait_for(
      f"""(() => {{
        const cv = (S.convs || []).find(x => x.id === {cr_conv});
        const m = S.msgs.find(x => x.message_kind === 'compact_run');
        return !!(cv && !cv.unread_quiet && m && m.compact_run.unread_count === 0);
      }})()""",
      timeout=10,
    )
    self._assert_clean(c)

  def test_04_jump_to_member_id_cross_page_merge_and_reload(self):
    cr_conv = self._new_conv('CR Jump')
    old_ids = [self._send_compact(cr_conv, f'Old {i}', key='probe:old', summary=f'Old {i}')['id'] for i in range(1, 11)]
    for i in range(1, 32):
      self.agent.call('POST', f'/api/v1/conversations/{cr_conv}/messages', {'body': f'Filler message {i}'})
    new_ids = [self._send_compact(cr_conv, f'New {i}', key='probe:new', summary=f'New {i}')['id'] for i in range(1, 11)]

    c = self._page(1280, 800, mobile=False)
    self._open_conv(c, cr_conv, wait_compact=True)

    # Jump to a member inside the loaded trailing run.
    target_new = new_ids[3]
    c.eval(f'jumpToMessage({target_new}); true')
    c.wait_for(
      f'!!document.querySelector(".lw-tray-row.is-jump-target[data-item-id=\\"{target_new}\\"]")',
      timeout=10,
    )

    # Jump to a member inside the older unloaded run (exercises around= + focus_compact_run_id).
    target_old = old_ids[4]
    c.eval(f'jumpToMessage({target_old}); true')
    c.wait_for(
      f'!!document.querySelector(".lw-tray-row.is-jump-target[data-item-id=\\"{target_old}\\"]")',
      timeout=10,
    )

    # Verify cross-page split-run merge reconciliation via loadEarlier on a simulated split boundary.
    merged_ok = c.eval("""(() => {
      const a = {
        id: 500, message_kind: 'compact_run', created_at: 504,
        sender: { id: 7, display_name: 'Bot' },
        compact_run: { run_id: 500, first_id: 500, last_id: 504, key: 'split:k', kind: 'hand', count: 5, quiet: true, has_non_quiet: false, unread_count: 0, latest_summary: 's504', latest_items: [{ id: 504, summary: 's504' }] },
      };
      const b = {
        id: 505, message_kind: 'compact_run', created_at: 509,
        sender: { id: 7, display_name: 'Bot' },
        compact_run: { run_id: 505, first_id: 505, last_id: 509, key: 'split:k', kind: 'hand', count: 5, quiet: true, has_non_quiet: false, unread_count: 0, latest_summary: 's509', latest_items: [{ id: 509, summary: 's509' }] },
      };
      const res = LyraBoard.mergeMessages([b], [a]);
      return res.length === 1 && res[0].id === 500 && res[0].compact_run.last_id === 509 && res[0].compact_run.count === 10;
    })()""")
    self.assertTrue(merged_ok)
    self._assert_clean(c)

  def test_05_guest_masked_runs_error_retry_and_reduced_motion(self):
    guests = self.home.seed_guests()
    alice_http, _alice_user = guests['people']['alice']
    cid = self.home.task_conv
    for i in range(1, 4):
      self._send_compact(
        cid,
        f'Log {i} at {SAMPLE_SECRET_PATH}',
        key='guest:probe',
        title=f'Path {SAMPLE_SECRET_PATH}',
        summary=f'Saw {SAMPLE_SECRET_PATH} #{i}',
      )

    # Guest sees masked compact run pill and masked tray rows (browser_auth=True proxy serves avatars
    # without injecting owner credentials over Alice's guest session).
    guest_proxy = board.QAProxy(self.home, browser_auth=True)
    self.addCleanup(guest_proxy.close)
    gc = self._page(1280, 800, mobile=False, cookie=alice_http.cookie, base=guest_proxy.base)
    self.assertEqual(gc.eval('S.me.role'), 'guest')
    self._open_conv(gc, cid, wait_compact=True)
    pill_text = gc.eval('document.querySelector(".msg.lw-audit.is-compact-run").textContent')
    self.assertIn('3 updates', pill_text)
    self.assertNotIn('maskfixture', pill_text)
    self.click(gc, '.msg.lw-audit.is-compact-run .lw-audit-btn')
    gc.wait_for('document.querySelectorAll(".lw-tray-row").length === 3', timeout=10)
    tray_text = gc.eval('document.querySelector(".lw-audit-tray").textContent')
    self.assertNotIn('maskfixture', tray_text)
    self._assert_clean(gc)

    # Error state + Retry recovery on HTTP 500.
    err_conv = self._new_conv('CR Error')
    first_msg = self._send_compact(err_conv, 'Err 1', key='err:probe', summary='Err 1')
    self._send_compact(err_conv, 'Err 2', key='err:probe', summary='Err 2')
    fail_path = f'/api/v1/conversations/{err_conv}/compact-runs/{first_msg["id"]}'
    with self.qa.lock:
      self.qa.fail.append({'path': fail_path, 'status': 500, 'count': 1, 'method': 'GET'})
      self.qa.expected.add(fail_path)

    c = self._page(1280, 800, mobile=False, reduced_motion=True)
    self._open_conv(c, err_conv, wait_compact=True)
    # Trigger live dot via SSE to verify reduced motion on .lw-audit-dot.is-live and .lw-audit-chev.
    self._send_compact(err_conv, 'Err 3', key='err:probe', summary='Err 3')
    c.wait_for('!!document.querySelector(".lw-audit-dot.is-live")', timeout=10)
    rm = c.eval("""(() => ({
      dotAnim: getComputedStyle(document.querySelector('.lw-audit-dot.is-live')).animationName,
      chevDur: getComputedStyle(document.querySelector('.lw-audit-chev')).transitionDuration,
    }))()""")
    self.assertEqual(rm['dotAnim'], 'none')
    self.assertEqual(rm['chevDur'], '0s')

    self.click(c, '.msg.lw-audit.is-compact-run .lw-audit-btn')
    c.wait_for('!!document.querySelector(".lw-tray-error")', timeout=10)
    err_text = c.eval('document.querySelector(".lw-tray-error").textContent')
    self.assertIn("Couldn't load updates.", err_text)
    self.assertIn('Retry', err_text)
    self.click(c, '.lw-tray-retry')
    c.wait_for('document.querySelectorAll(".lw-tray-row").length === 3', timeout=10)
    # Verify reduced motion disables animation on newly prepended tray row as well.
    self._send_compact(err_conv, 'Err 4', key='err:probe', summary='Err 4')
    c.wait_for('!!document.querySelector(".lw-tray-row.is-new")', timeout=10)
    self.assertEqual(c.eval('getComputedStyle(document.querySelector(".lw-tray-row.is-new")).animationName'), 'none')
    self._assert_clean(c, allow_paths=(fail_path, 'status of 500'))

  def _assert_jump_row_visible(self, c, item_id, label):
    vis = c.eval(f"""(() => {{
      const row = document.querySelector('.lw-tray-row.is-jump-target[data-item-id="{int(item_id)}"]');
      const tray = document.querySelector('.lw-audit-tray');
      const head = tray && tray.querySelector('.lw-tray-head');
      const msgs = document.getElementById('messages');
      const comp = document.getElementById('composer');
      if (!row || !tray || !head || !msgs) return {{ ok: false, missing: true }};
      const rr = row.getBoundingClientRect();
      const tr = tray.getBoundingClientRect();
      const hr = head.getBoundingClientRect();
      const mr = msgs.getBoundingClientRect();
      const cr = comp ? comp.getBoundingClientRect() : null;
      const bottomLimit = cr && cr.height > 0 && cr.top > mr.top ? Math.min(mr.bottom, cr.top) : mr.bottom;
      return {{
        ok: rr.height > 0 && rr.top >= hr.bottom - 1 && rr.bottom <= tr.bottom + 1
            && rr.top >= mr.top - 1 && rr.bottom <= bottomLimit + 1,
        rr: rr.toJSON(), hrBottom: hr.bottom, trBottom: tr.bottom, mrTop: mr.top, bottomLimit,
      }};
    }})()""")
    self.assertTrue(vis['ok'], f'{label} target row {item_id} not visibly framed: {vis}')

  def test_06_r2_races_focus_contrast_chips_and_jumps(self):
    # --- Fixes 1 & 2: rapid ordinary + compact arrival + stale passive reload vs live SSE ---
    race_conv = self._new_conv('CR Race')
    for i in range(1, 5):
      self._send_compact(race_conv, f'Base {i}', key='race:k', summary=f'Base {i}')
    c = self._page(1280, 800, mobile=False)
    self._open_conv(c, race_conv, wait_compact=True)
    time.sleep(0.3)

    # Fix 1: ordinary message immediately followed by compact message (same key/sender) must NOT skip ordinary.
    ord_msg = self.agent.call('POST', f'/api/v1/conversations/{race_conv}/messages', {'body': 'Ordinary separator'})['message']
    after_ord = self._send_compact(race_conv, 'Post ord 1', key='race:k', summary='Post ord 1')
    c.wait_for(
      f"""(() => {{
        const ids = S.msgs.map(m => m.id);
        return ids.includes({ord_msg['id']}) && S.msgs.some(m => m.id === {after_ord['id']} || (m.compact_run && m.compact_run.first_id <= {after_ord['id']} && m.compact_run.last_id >= {after_ord['id']}));
      }})()""",
      timeout=10,
    )

    # Fix 2: hold a passive reload, fold a live SSE compact message during hold, release stale reload -> no rollback!
    hold_rel = self.qa.hold_next(f'/api/v1/conversations/{race_conv}/messages', query_re=r'.*compact_runs=1.*')
    c.eval('reloadConv({ passive: true }); true')
    time.sleep(0.15)
    sse_seen = self._send_compact(race_conv, 'Live during hold', key='race:k', summary='Live during hold')
    # Because reloadInFlight > 0 blocks immediate fold (Fix 1), wait for follow-up refresh after release.
    hold_rel.set()
    c.wait_for(
      f'S.msgs.some(m => m.compact_run && m.compact_run.last_id >= {sse_seen["id"]})',
      timeout=10,
    )
    self._assert_clean(c)

    # --- Fix 3: SSE arrives during initial tray fetch -> buffered, deduped, synced header/footer/aria-label ---
    tray_conv = self._new_conv('CR Inflight')
    first_t = self._send_compact(tray_conv, 'Init 1', key='infl:k', summary='Init 1')
    for i in range(2, 5):
      self._send_compact(tray_conv, f'Init {i}', key='infl:k', summary=f'Init {i}')
    tc = self._page(1280, 800, mobile=False)
    self._open_conv(tc, tray_conv, wait_compact=True)
    hold_tray = self.qa.hold_next(f'/api/v1/conversations/{tray_conv}/compact-runs/{first_t["id"]}')
    self.click(tc, '.msg.lw-audit.is-compact-run .lw-audit-btn')
    tc.wait_for('!!document.querySelector(".lw-audit-tray[aria-busy=\\"true\\"]")', timeout=5)
    live_during_tray = self._send_compact(tray_conv, 'Init 5 live', key='infl:k', summary='Init 5 live')
    tc.wait_for('document.querySelector(".msg.lw-audit.is-compact-run b")?.textContent === "5 updates"', timeout=10)
    hold_tray.set()
    tc.wait_for(
      f'document.querySelectorAll(".lw-tray-row").length === 5 && !!document.querySelector(".lw-tray-row[data-item-id=\\"{live_during_tray["id"]}\\"]")',
      timeout=10,
    )
    infl_meta = tc.eval("""(() => {
      const tray = document.querySelector('.lw-audit-tray');
      return {
        head: tray.querySelector('.lw-tray-count')?.textContent || '',
        aria: tray.getAttribute('aria-label') || '',
        rows: tray.querySelectorAll('.lw-tray-row').length,
      };
    })()""")
    self.assertEqual(infl_meta['head'], '5 updates')
    self.assertIn('5 updates', infl_meta['aria'])
    self.assertEqual(infl_meta['rows'], 5)
    self._assert_clean(tc)

    # --- Fixes 4, 6, 7, 8, 9: jumps (desktop & phone), before= order, Enter->Escape focus, Dark contrast, chips & 38px header ---
    j_conv = self._new_conv('CR Full')
    w = self._send_widget(j_conv, "Hold'em")
    run_ids = [
      self._send_compact(
        j_conv, f'Move {i}', key='full:k', title="Hold'em",
        summary=f'Very long update summary text number {i} for narrow phone truncation check',
        widget_message_id=w['id'], widget_rev=i,
      )['id']
      for i in range(1, 66)
    ]
    unlinked_conv = self._new_conv('CR Unlinked')
    for i in range(1, 4):
      self._send_compact(unlinked_conv, f'Plain {i}', key='plain:k', title='Plain', summary=f'Plain {i}')

    # Desktop 1280x800 dark mode: Fix 4 (visible rect row 36/65 + page-2 row 10/65), Fix 6 (before=...&limit=50),
    # Fix 7 (Enter -> Escape focus retention on N new ↑ and Load older), Fix 8 (Dark contrast >= 4.5:1), Fix 9 (38px linked == unlinked).
    dc = self._page(1280, 800, mobile=False, theme='dark')
    self._open_conv(dc, unlinked_conv, wait_compact=True)
    self.click(dc, '.msg.lw-audit.is-compact-run .lw-audit-btn')
    dc.wait_for('document.querySelectorAll(".lw-tray-row").length === 3', timeout=10)
    unlinked_head_h = dc.eval('Math.round(document.querySelector(".lw-tray-head").getBoundingClientRect().height)')

    self._open_conv(dc, j_conv, wait_compact=True)
    target_mid = run_ids[35]  # row 36 of 65 (page 1)
    dc.eval(f'jumpToMessage({target_mid}); true')
    dc.wait_for(f'!!document.querySelector(".lw-tray-row.is-jump-target[data-item-id=\\"{target_mid}\\"]")', timeout=10)
    time.sleep(0.15)
    self._assert_jump_row_visible(dc, target_mid, 'desktop page-1 row 36/65')

    linked_head_h = dc.eval('Math.round(document.querySelector(".lw-tray-head").getBoundingClientRect().height)')
    self.assertEqual(linked_head_h, 38, f'Linked header height {linked_head_h} != 38')
    self.assertEqual(linked_head_h, unlinked_head_h, f'Linked {linked_head_h} != unlinked {unlinked_head_h}')

    # Fix 8: Dark mode contrast on .lw-tray-new >= 4.5:1.
    dc.eval('document.querySelector(".lw-audit-tray").scrollTop = 240; true')
    self._send_compact(j_conv, 'Move 66', key='full:k', title="Hold'em", summary='Move 66', widget_message_id=w['id'], widget_rev=66)
    dc.wait_for('!document.querySelector(".lw-tray-new").hidden', timeout=10)
    dark_colors = dc.eval("""(() => {
      const s = getComputedStyle(document.querySelector('.lw-tray-new'));
      return { fg: s.color, bg: s.backgroundColor };
    })()""")
    def _parse_rgb(s):
      parts = [float(x.strip()) for x in s[s.index('(') + 1:s.rindex(')')].split(',')[:3]]
      return parts
    def _lum(rgb):
      ch = [v / 255.0 for v in rgb]
      lin = [v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4 for v in ch]
      return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]
    l1, l2 = _lum(_parse_rgb(dark_colors['fg'])), _lum(_parse_rgb(dark_colors['bg']))
    ratio = (max(l1, l2) + 0.05) / (min(l1, l2) + 0.05)
    self.assertGreaterEqual(ratio, 4.5, f'Dark N new ↑ contrast {ratio:.2f}:1 < 4.5:1 ({dark_colors})')

    # Fix 7: Enter on N new ↑ keeps focus inside tray -> Escape closes tray and restores focus to .lw-audit-btn.
    dc.eval('document.querySelector(".lw-tray-new").focus(); true')
    dc.send('Input.dispatchKeyEvent', {'type': 'keyDown', 'key': 'Enter', 'code': 'Enter', 'text': '\r', 'windowsVirtualKeyCode': 13})
    dc.send('Input.dispatchKeyEvent', {'type': 'keyUp', 'key': 'Enter', 'code': 'Enter', 'windowsVirtualKeyCode': 13})
    dc.wait_for('document.querySelector(".lw-tray-new").hidden', timeout=5)
    self.assertTrue(dc.eval('document.querySelector(".lw-audit-tray").contains(document.activeElement)'))

    # Fix 6 & Fix 7: Enter on Load older emits before=<id>&limit=50 and keeps focus inside tray through "Start of run" -> Escape closes tray.
    dc.eval('document.querySelector(".lw-tray-more").focus(); true')
    dc.send('Input.dispatchKeyEvent', {'type': 'keyDown', 'key': 'Enter', 'code': 'Enter', 'text': '\r', 'windowsVirtualKeyCode': 13})
    dc.send('Input.dispatchKeyEvent', {'type': 'keyUp', 'key': 'Enter', 'code': 'Enter', 'windowsVirtualKeyCode': 13})
    dc.wait_for('document.querySelectorAll(".lw-tray-row").length === 66', timeout=10)
    self.assertTrue(dc.eval('document.querySelector(".lw-audit-tray").contains(document.activeElement)'))
    page2_urls = dc.eval("""performance.getEntriesByType('resource')
      .map(e => e.name).filter(u => u.includes('/compact-runs/') && u.includes('before='))""")
    self.assertTrue(any('?before=' in u and '&limit=50' in u for u in page2_urls), page2_urls)
    dc.send('Input.dispatchKeyEvent', {'type': 'keyDown', 'key': 'Escape', 'code': 'Escape', 'windowsVirtualKeyCode': 27})
    dc.send('Input.dispatchKeyEvent', {'type': 'keyUp', 'key': 'Escape', 'code': 'Escape', 'windowsVirtualKeyCode': 27})
    dc.wait_for('!document.querySelector(".lw-audit-tray")', timeout=5)
    self.assertTrue(dc.eval('document.activeElement === document.querySelector(".msg.lw-audit.is-compact-run .lw-audit-btn")'))

    # Fix 6: verify federation.js allowlist regex accepts ?before=<id>&limit=50.
    self.assertTrue(dc.eval(r"""/^\/api\/v1\/conversations\/\d{1,19}\/compact-runs\/\d{1,19}(?:\?(?:before=\d{1,19}(?:&limit=\d{1,3})?|limit=\d{1,3}))?$/.test('/api/v1/conversations/12/compact-runs/34?before=56&limit=50')"""))
    self._assert_clean(dc)

    # Phone 390x844 & 320x640: Fix 4 (oldest row visible above composer), Fix 8 (N new ↑ >= 44x44), Fix 9 (short chip unclipped).
    for pw, ph in ((320, 640), (390, 844)):
      pc = self._page(pw, ph, mobile=True, theme='dark')
      self._open_conv(pc, j_conv, wait_compact=True)
      chip_check = pc.eval("""(() => {
        const chip = document.querySelector('.msg.lw-audit.is-compact-run .lw-audit-chip');
        const latest = document.querySelector('.msg.lw-audit.is-compact-run .lw-audit-latest');
        return {
          chipText: chip?.textContent || '',
          chipUnclipped: chip ? chip.scrollWidth <= chip.clientWidth + 0.5 : false,
          latestTruncates: latest ? latest.scrollWidth >= latest.clientWidth : false,
        };
      })()""")
      self.assertEqual(chip_check['chipText'], "Hold'em")
      self.assertTrue(chip_check['chipUnclipped'], f'{pw}x{ph} chip clipped: {chip_check}')
      if pw == 390:
        oldest = run_ids[0]
        pc.eval(f'jumpToMessage({oldest}); true')
        pc.wait_for(f'!!document.querySelector(".lw-tray-row.is-jump-target[data-item-id=\\"{oldest}\\"]")', timeout=10)
        time.sleep(0.2)
        self._assert_jump_row_visible(pc, oldest, 'phone 390 oldest row')
        # Check N new ↑ coarse touch target >= 44x44.
        pc.eval('document.querySelector(".lw-audit-tray").scrollTop = 260; true')
        self._send_compact(j_conv, 'Move 67', key='full:k', title="Hold'em", summary='Move 67', widget_message_id=w['id'], widget_rev=67)
        pc.wait_for('!document.querySelector(".lw-tray-new").hidden', timeout=10)
        new_box = pc.eval('document.querySelector(".lw-tray-new").getBoundingClientRect().toJSON()')
        self.assertGreaterEqual(new_box['width'], 44, new_box)
        self.assertGreaterEqual(new_box['height'], 44, new_box)
      self._assert_clean(pc)

    # --- Fix 5: cross-chat interleaved #id jump NEVER hijacks into active chat's compact run ---
    chat_a = self._new_conv('CR Chat A')
    chat_b = self._new_conv('CR Chat B')
    a_first = self._send_compact(chat_a, 'A 1', key='a:k', summary='A 1')
    b_mid = self.agent.call('POST', f'/api/v1/conversations/{chat_b}/messages', {'body': 'Unique message in Chat B'})['message']
    a_last = self._send_compact(chat_a, 'A 2', key='a:k', summary='A 2')
    self.assertLess(a_first['id'], b_mid['id'])
    self.assertLess(b_mid['id'], a_last['id'])

    xc = self._page(1280, 800, mobile=False)
    self._open_conv(xc, chat_a, wait_compact=True)
    # Bare jumpToMessage(b_mid) without convId must locate Chat B and switch, NOT open Chat A's tray.
    xc.eval(f'jumpToMessage({b_mid["id"]}); true')
    xc.wait_for(f'S.conv && S.conv.id === {chat_b} && S.msgsConvId === {chat_b}', timeout=10)
    self.assertIsNone(xc.eval('document.querySelector(".lw-audit-tray")'))
    # Repeat with explicit convId while viewing Chat A.
    self._open_conv(xc, chat_a, wait_compact=True)
    xc.eval(f'jumpToMessage({b_mid["id"]}, {{ convId: {chat_b} }}); true')
    xc.wait_for(f'S.conv && S.conv.id === {chat_b} && S.msgsConvId === {chat_b}', timeout=10)
    self.assertIsNone(xc.eval('document.querySelector(".lw-audit-tray")'))
    self._assert_clean(xc)

  def test_07_r3_append_floor_overlap_phone320_tablet_corners_and_pager_focus(self):
    # --- Fix 1a & 1b: block compact folding while appendFloor != null (held /conversations & failed 503 append) ---
    af_conv = self._new_conv('CR AppendFloor')
    self._send_compact(af_conv, 'Base 69', key='af:k', summary='Base 69')
    c70 = self._send_compact(af_conv, 'Base 70', key='af:k', summary='Base 70')
    ac = self._page(1280, 800, mobile=False)
    self._open_conv(ac, af_conv, wait_compact=True)
    time.sleep(0.35)

    # 1a: hold GET /api/v1/conversations (for both ord71 and c72 refreshes) after ordinary message 71 drains dirty flags.
    seen_convs = threading.Event()
    hold_convs = threading.Event()
    with self.qa.lock:
      self.qa.hold.append({'path': '/api/v1/conversations', 'count': 2, 'event': hold_convs,
                           'timeout': 30, 'seen': seen_convs, 'query_re': None, 'method': 'GET'})
    self.addCleanup(hold_convs.set)
    ord71 = self.agent.call('POST', f'/api/v1/conversations/{af_conv}/messages', {'body': 'Ordinary 71'})['message']
    self.assertTrue(seen_convs.wait(5), 'Expected held GET /api/v1/conversations after ordinary 71')
    ac.wait_for('S.win.appendFloor != null && S.win.reloadInFlight === 0', timeout=5)
    c72 = self._send_compact(af_conv, 'Compact 72', key='af:k', summary='Compact 72')
    time.sleep(0.35)
    # 72 must NOT fold into run 69-70 while appendFloor != null.
    last_before = ac.eval('S.msgs.at(-1)?.compact_run?.last_id || S.msgs.at(-1)?.id')
    self.assertEqual(last_before, c70['id'], f'Compact 72 folded past missing ordinary 71: last={last_before}')
    hold_convs.set()
    ac.wait_for(
      f'S.win.appendFloor === null && S.msgs.some(m => m.id === {ord71["id"]}) && S.msgs.some(m => m.compact_run && m.compact_run.last_id === {c72["id"]})',
      timeout=10,
    )
    tail3 = ac.eval("""S.msgs.slice(-3).map(m => m.compact_run
      ? { kind: 'run', first: m.compact_run.first_id, last: m.compact_run.last_id, count: m.compact_run.count }
      : { kind: 'msg', id: m.id })""")
    self.assertEqual(tail3[0]['last'], c70['id'], tail3)
    self.assertEqual(tail3[0]['count'], 2, tail3)
    self.assertEqual(tail3[1], {'kind': 'msg', 'id': ord71['id']}, tail3)
    self.assertEqual(tail3[2], {'kind': 'run', 'first': c72['id'], 'last': c72['id'], 'count': 1}, tail3)

    # 1b: fail append GET /messages once with 503; floor survives and next compact event retries without folding.
    msgs_path = f'/api/v1/conversations/{af_conv}/messages'
    with self.qa.lock:
      self.qa.fail.append({'path': msgs_path, 'status': 503, 'count': 1, 'method': 'GET'})
      self.qa.expected.add(msgs_path)
    ord73 = self.agent.call('POST', f'/api/v1/conversations/{af_conv}/messages', {'body': 'Ordinary 73'})['message']
    ac.wait_for('S.win.appendFloor != null && S.win.reloadInFlight === 0', timeout=5)
    # Wait until the 503 actually fired.
    deadline = time.time() + 5
    saw_503 = False
    while time.time() < deadline:
      with self.qa.lock:
        if any(e.get('path') == msgs_path and e.get('status') == 503 for e in self.qa.log):
          saw_503 = True
          break
      time.sleep(0.05)
    self.assertTrue(saw_503, 'Expected injected 503 on append GET /messages')
    self.assertIsNotNone(ac.eval('S.win.appendFloor'))
    c74 = self._send_compact(af_conv, 'Compact 74', key='af:k', summary='Compact 74')
    ac.wait_for(
      f'S.win.appendFloor === null && S.msgs.some(m => m.id === {ord73["id"]}) && S.msgs.some(m => m.compact_run && m.compact_run.last_id === {c74["id"]})',
      timeout=10,
    )
    tail5 = ac.eval("""S.msgs.slice(-3).map(m => m.compact_run
      ? { kind: 'run', first: m.compact_run.first_id, last: m.compact_run.last_id, count: m.compact_run.count }
      : { kind: 'msg', id: m.id })""")
    self.assertEqual(tail5[0], {'kind': 'run', 'first': c72['id'], 'last': c72['id'], 'count': 1}, tail5)
    self.assertEqual(tail5[1], {'kind': 'msg', 'id': ord73['id']}, tail5)
    self.assertEqual(tail5[2], {'kind': 'run', 'first': c74['id'], 'last': c74['id'], 'count': 1}, tail5)
    self._assert_clean(ac, allow_paths=(msgs_path, 'status of 503'))

    # --- Fix 2: real Chrome sparse interleaved-ID overlap + authoritative refetch in both merge orders + 7/7 contiguous ---
    sp_conv = self._new_conv('CR Sparse')
    sp_ids = []
    for i in range(1, 9):
      sp_ids.append(self._send_compact(sp_conv, f'Sp {i}', key='sp:k', summary=f'Sp {i}')['id'])
      self.agent.call('POST', f'/api/v1/conversations/{self.other_conv}/messages', {'body': f'Interleave {i}'})
    w1 = self.home.owner.call('GET', f'/api/v1/conversations/{sp_conv}/messages?before={sp_ids[6]}&limit=20&compact_runs=1')['messages']
    w2 = self.home.owner.call('GET', f'/api/v1/conversations/{sp_conv}/messages?after={sp_ids[1]}&limit=20&compact_runs=1')['messages']
    self.assertEqual(w1[0]['compact_run']['count'], 6)
    self.assertEqual(w2[0]['compact_run']['count'], 6)
    self.assertEqual(w1[0]['compact_run']['unread_count'], 6)
    self.assertEqual(w2[0]['compact_run']['unread_count'], 6)

    sc = self._page(1280, 800, mobile=False)
    hold_read = self.qa.hold_next(f'/api/v1/conversations/{sp_conv}/read', method='POST')
    self.addCleanup(hold_read.set)
    self._open_conv(sc, sp_conv, wait_compact=True)
    # Contiguous all-unread [1..5] + [4..7] -> 7/7 in both orders.
    contig = sc.eval("""(() => {
      const mk = (a, b, c, u) => ({ id: a, message_kind: 'compact_run', created_at: b, sender: { id: 7 },
        compact_run: { run_id: a, first_id: a, last_id: b, key: 'k', count: c, unread_count: u, quiet: true, latest_items: [] } });
      const ab = LyraBoard.mergeMessages([mk(1, 5, 5, 5)], [mk(4, 7, 4, 4)])[0].compact_run;
      const ba = LyraBoard.mergeMessages([mk(4, 7, 4, 4)], [mk(1, 5, 5, 5)])[0].compact_run;
      return { ab: [ab.count, ab.unread_count, !!ab._needsAuthoritative], ba: [ba.count, ba.unread_count, !!ba._needsAuthoritative] };
    })()""")
    self.assertEqual(contig['ab'], [7, 7, False], contig)
    self.assertEqual(contig['ba'], [7, 7, False], contig)
    # Sparse interleaved overlap -> flags _needsAuthoritative and refetches authoritative 8/8 in both orders.
    for order_name, first_w, second_w in (('w1+w2', w1, w2), ('w2+w1', w2, w1)):
      flagged = sc.eval(f"""(() => {{
        const merged = LyraBoard.mergeMessages({json.dumps(first_w)}, {json.dumps(second_w)});
        S.msgs = merged;
        const r = merged[0].compact_run;
        const need = LyraCompactRuns.ambiguousRunIds(merged);
        refetchAmbiguousRuns(S.conv.id, S.win.gen, S.navigation);
        return {{ need, flagged: !!r._needsAuthoritative }};
      }})()""")
      self.assertTrue(flagged['flagged'], f'{order_name}: {flagged}')
      self.assertEqual(flagged['need'], [sp_ids[0]], f'{order_name}: {flagged}')
      sc.wait_for(
        'S.msgs[0]?.compact_run && !S.msgs[0].compact_run._needsAuthoritative && S.msgs[0].compact_run.count === 8 && S.msgs[0].compact_run.unread_count === 8',
        timeout=10,
      )
    hold_read.set()
    self._assert_clean(sc)

    # --- Fixes 4, 5, 6: shared 105-update linked Hold'em run + unlinked run ---
    big_conv = self._new_conv('CR Big105')
    w = self._send_widget(big_conv, "Hold'em")
    for i in range(1, 106):
      self._send_compact(
        big_conv, f'Move {i}', key='big:k', title="Hold'em",
        summary=f'Long move summary #{i} for tray header width checks',
        widget_message_id=w['id'], widget_rev=i,
      )
    unlinked_conv = self._new_conv('CR Plain3')
    for i in range(1, 4):
      self._send_compact(unlinked_conv, f'Plain {i}', key='plain:k', title='Plain', summary=f'Plain {i}')

    # Fix 4: Phone 320x640 & 390x844 uniform 45px sticky header & zero overlap with 1 new ↑ and 10 new ↑.
    for pw, ph in ((320, 640), (390, 844)):
      pc = self._page(pw, ph, mobile=True, theme='dark')
      self._open_conv(pc, unlinked_conv, wait_compact=True)
      self.click(pc, '.msg.lw-audit.is-compact-run .lw-audit-btn')
      pc.wait_for('document.querySelectorAll(".lw-tray-row").length === 3', timeout=10)
      h_unlinked = pc.eval('document.querySelector(".lw-tray-head").getBoundingClientRect().height')

      self._open_conv(pc, big_conv, wait_compact=True)
      self.click(pc, '.msg.lw-audit.is-compact-run .lw-audit-btn')
      pc.wait_for('document.querySelectorAll(".lw-tray-row").length === 50', timeout=10)
      h_linked = pc.eval('document.querySelector(".lw-tray-head").getBoundingClientRect().height')
      pc.eval('document.querySelector(".lw-audit-tray").scrollTop = 260; true')

      def _send_and_check_header(label, expected_n):
        pc.wait_for(f'document.querySelector(".lw-tray-new")?.textContent === "{expected_n} new \u2191" && !document.querySelector(".lw-tray-new").hidden', timeout=10)
        m = pc.eval("""(() => {
          const head = document.querySelector('.lw-tray-head');
          const cnt = head.querySelector('.lw-tray-count');
          const chip = head.querySelector('.lw-audit-chip');
          const nw = head.querySelector('.lw-tray-new');
          const op = head.querySelector('.lw-tray-open');
          const hr = head.getBoundingClientRect(), cr = cnt.getBoundingClientRect(),
                chr = chip.getBoundingClientRect(), nr = nw.getBoundingClientRect(), or = op.getBoundingClientRect();
          return {
            h: hr.height,
            noOverlap: cr.right <= chr.left + 0.5 && chr.right <= nr.left + 0.5 && nr.right <= or.left + 0.5 && or.right <= hr.right + 0.5,
            chipText: chip.textContent,
            chipUnclipped: chip.scrollWidth <= chip.clientWidth + 0.5,
            newBox: [nr.width, nr.height],
            openBox: [or.width, or.height],
            rects: { head: hr.toJSON(), cnt: cr.toJSON(), chip: chr.toJSON(), nw: nr.toJSON(), op: or.toJSON() },
          };
        })()""")
        self.assertAlmostEqual(m['h'], h_unlinked, delta=0.5, msg=f'{pw} {label}: {m}')
        self.assertAlmostEqual(m['h'], h_linked, delta=0.5, msg=f'{pw} {label}: {m}')
        self.assertTrue(m['noOverlap'], f'{pw} {label} overlap: {m}')
        self.assertEqual(m['chipText'], "Hold'em")
        self.assertTrue(m['chipUnclipped'], f'{pw} {label} chip clipped: {m}')
        self.assertGreaterEqual(m['newBox'][0], 44, m)
        self.assertGreaterEqual(m['newBox'][1], 44, m)
        self.assertGreaterEqual(m['openBox'][0], 44, m)
        self.assertGreaterEqual(m['openBox'][1], 44, m)

      self._send_compact(big_conv, 'Phone 1', key='big:k', title="Hold'em", summary='Phone 1', widget_message_id=w['id'], widget_rev=200)
      _send_and_check_header('1 new', 1)
      if pw == 320:
        for k in range(2, 11):
          self._send_compact(big_conv, f'Phone {k}', key='big:k', title="Hold'em", summary=f'Phone {k}', widget_message_id=w['id'], widget_rev=200 + k)
        _send_and_check_header('10 new', 10)
      self._assert_clean(pc)

    # Fix 5: Coarse tablet 640/768/959px DPR 3 square N new ↑ hit box & 12/12 trusted corner taps.
    # Use a dedicated conversation so group agent rate limits (120/hr/conv) are never hit across Fixes 4–6.
    tab_conv = self._new_conv('CR Tablet20')
    tw_msg = self._send_widget(tab_conv, "Hold'em")
    for i in range(1, 21):
      self._send_compact(
        tab_conv, f'TabBase {i}', key='tab:k', title="Hold'em",
        summary=f'TabBase summary {i}', widget_message_id=tw_msg['id'], widget_rev=i,
      )
    corner_hits = 0
    rev_seq = 300
    for tw in (640, 768, 959):
      tc = Chrome().open_page(tw, 844, mobile=True)
      self.addCleanup(tc.close)
      tc.send('Emulation.setDeviceMetricsOverride', {'width': tw, 'height': 844, 'deviceScaleFactor': 3, 'mobile': True})
      tc.send('Emulation.setEmulatedMedia', {'features': [{'name': 'prefers-color-scheme', 'value': 'dark'}]})
      tc.send('Page.addScriptToEvaluateOnNewDocument', {'source': """
        window.__errs = []; window.__csp = [];
        window.addEventListener('error', (e) => window.__errs.push(String(e.message || e.error || e)));
        window.addEventListener('unhandledrejection', (e) => window.__errs.push(String(e.reason || e)));
        document.addEventListener('securitypolicyviolation', (e) => window.__csp.push(e.violatedDirective + ':' + e.blockedURI));
      """})
      raw_cookie = self.home.owner.cookie
      nm, _, vl = raw_cookie.partition('=')
      tc.send('Network.setCookie', {'name': nm, 'value': vl, 'domain': '127.0.0.1', 'path': '/'})
      tc.navigate(self.proxy.base + '/')
      tc.wait_for('!!S.board', timeout=12)
      self._open_conv(tc, tab_conv, wait_compact=True)
      self.assertTrue(tc.eval('matchMedia("(pointer: coarse)").matches'), f'{tw}px not pointer:coarse')
      self.click(tc, '.msg.lw-audit.is-compact-run .lw-audit-btn')
      tc.wait_for('document.querySelectorAll(".lw-tray-row").length >= 20', timeout=10)
      for dx, dy in ((-21.5, -21.5), (21.5, -21.5), (-21.5, 21.5), (21.5, 21.5)):
        tc.eval('document.querySelector(".lw-audit-tray").scrollTop = 260; true')
        rev_seq += 1
        self._send_compact(tab_conv, f'Tab {rev_seq}', key='tab:k', title="Hold'em", summary=f'Tab {rev_seq}', widget_message_id=tw_msg['id'], widget_rev=rev_seq)
        tc.wait_for('!document.querySelector(".lw-tray-new").hidden', timeout=10)
        tc.eval('document.querySelector(".lw-tray-new").scrollIntoView({block:"center", behavior:"instant"}); true')
        info = tc.eval(f"""(() => {{
          const btn = document.querySelector('.lw-tray-new');
          const r = btn.getBoundingClientRect();
          const x = r.left + r.width / 2 + ({dx});
          const y = r.top + r.height / 2 + ({dy});
          const hit = document.elementFromPoint(x, y);
          return {{
            outerRadius: getComputedStyle(btn).borderRadius,
            beforeRadius: getComputedStyle(btn, '::before').borderRadius,
            w: r.width, h: r.height, x, y,
            hitMatches: hit === btn,
            hitClass: hit ? (hit.className || hit.tagName) : 'null',
          }};
        }})()""")
        self.assertEqual(info['outerRadius'], '0px', f'{tw}px: {info}')
        self.assertEqual(info['beforeRadius'], '999px', f'{tw}px: {info}')
        self.assertGreaterEqual(info['w'], 44, info)
        self.assertGreaterEqual(info['h'], 44, info)
        self.assertTrue(info['hitMatches'], f'{tw}px corner ({dx},{dy}) missed: {info}')
        tc.send('Input.dispatchMouseEvent', {'type': 'mousePressed', 'x': info['x'], 'y': info['y'], 'button': 'left', 'clickCount': 1})
        tc.send('Input.dispatchMouseEvent', {'type': 'mouseReleased', 'x': info['x'], 'y': info['y'], 'button': 'left', 'clickCount': 1})
        tc.wait_for('document.querySelector(".lw-tray-new").hidden', timeout=5)
        corner_hits += 1
      self._assert_clean(tc)
    self.assertEqual(corner_hits, 12)

    # Fix 6: Load older focus retention through SSE + 105+ update Enter focuses first newly added visible row.
    fc = self._page(1280, 800, mobile=False)
    self._open_conv(fc, big_conv, wait_compact=True)
    self.click(fc, '.msg.lw-audit.is-compact-run .lw-audit-btn')
    fc.wait_for('document.querySelectorAll(".lw-tray-row").length === 50', timeout=10)
    base_total = fc.eval('S.msgs.at(-1).compact_run.count')
    fc.eval('document.querySelector(".lw-tray-open").focus(); true')
    fc.send('Input.dispatchKeyEvent', {'type': 'keyDown', 'key': 'ArrowRight', 'code': 'ArrowRight', 'windowsVirtualKeyCode': 39})
    fc.send('Input.dispatchKeyEvent', {'type': 'keyUp', 'key': 'ArrowRight', 'code': 'ArrowRight', 'windowsVirtualKeyCode': 39})
    self.assertTrue(fc.eval('document.activeElement === document.querySelector(".lw-tray-more")'))
    # Incoming SSE while Load older is focused must keep focus on the exact Load older button (not BODY).
    self._send_compact(big_conv, 'SSE during focus', key='big:k', title="Hold'em", summary='SSE during focus', widget_message_id=w['id'], widget_rev=400)
    fc.wait_for(f'document.querySelector(".lw-tray-status")?.textContent.includes("of {base_total + 1}")', timeout=10)
    self.assertTrue(fc.eval('document.activeElement === document.querySelector(".lw-tray-more")'))
    fc.send('Input.dispatchKeyEvent', {'type': 'keyDown', 'key': 'Escape', 'code': 'Escape', 'windowsVirtualKeyCode': 27})
    fc.send('Input.dispatchKeyEvent', {'type': 'keyUp', 'key': 'Escape', 'code': 'Escape', 'windowsVirtualKeyCode': 27})
    fc.wait_for('!document.querySelector(".lw-audit-tray")', timeout=5)
    self.assertTrue(fc.eval('document.activeElement === document.querySelector(".msg.lw-audit.is-compact-run .lw-audit-btn")'))

    # Re-open, focus Load older, press Enter -> with 105+ updates (Load older still present), focus lands on first newly added visible row.
    self.click(fc, '.msg.lw-audit.is-compact-run .lw-audit-btn')
    fc.wait_for('document.querySelectorAll(".lw-tray-row").length === 50', timeout=10)
    fc.eval('document.querySelector(".lw-tray-more").focus(); true')
    fc.send('Input.dispatchKeyEvent', {'type': 'keyDown', 'key': 'Enter', 'code': 'Enter', 'text': '\r', 'windowsVirtualKeyCode': 13})
    fc.send('Input.dispatchKeyEvent', {'type': 'keyUp', 'key': 'Enter', 'code': 'Enter', 'windowsVirtualKeyCode': 13})
    fc.wait_for('document.querySelectorAll(".lw-tray-row").length === 100 && !!document.querySelector(".lw-tray-more")', timeout=10)
    foc_check = fc.eval("""(() => {
      const tray = document.querySelector('.lw-audit-tray');
      const head = tray.querySelector('.lw-tray-head');
      const msgs = document.getElementById('messages');
      const rows = tray.querySelectorAll('.lw-tray-row');
      const active = document.activeElement;
      const rr = active.getBoundingClientRect();
      const tr = tray.getBoundingClientRect();
      const hr = head.getBoundingClientRect();
      const mr = msgs.getBoundingClientRect();
      return {
        isRow50: active === rows[50],
        activeTag: active.tagName,
        activeClass: active.className,
        visibleInTray: rr.height > 0 && rr.top >= hr.bottom - 1 && rr.bottom <= tr.bottom + 1,
        visibleInMsgs: rr.top >= mr.top - 1 && rr.bottom <= mr.bottom + 1,
        rr: rr.toJSON(), hrBottom: hr.bottom, trBottom: tr.bottom, mrBottom: mr.bottom,
      };
    })()""")
    self.assertTrue(foc_check['isRow50'], foc_check)
    self.assertTrue(foc_check['visibleInTray'], foc_check)
    self.assertTrue(foc_check['visibleInMsgs'], foc_check)
    fc.send('Input.dispatchKeyEvent', {'type': 'keyDown', 'key': 'Escape', 'code': 'Escape', 'windowsVirtualKeyCode': 27})
    fc.send('Input.dispatchKeyEvent', {'type': 'keyUp', 'key': 'Escape', 'code': 'Escape', 'windowsVirtualKeyCode': 27})
    fc.wait_for('!document.querySelector(".lw-audit-tray")', timeout=5)
    self.assertTrue(fc.eval('document.activeElement === document.querySelector(".msg.lw-audit.is-compact-run .lw-audit-btn")'))
    self._assert_clean(fc)

  def test_08_r4_delayed_around_refetch_guard(self):
    # --- Part A: Home real Chrome + real server delayed around= refetch guard (#4434) ---
    sp_conv = self._new_conv('CR R4 Sparse')
    sp_ids = []
    for i in range(1, 9):
      sp_ids.append(self._send_compact(sp_conv, f'R4 Sp {i}', key='r4:k', summary=f'R4 Sp {i}')['id'])
      self.agent.call('POST', f'/api/v1/conversations/{self.other_conv}/messages', {'body': f'R4 Interleave {i}'})
    w1 = self.home.owner.call('GET', f'/api/v1/conversations/{sp_conv}/messages?before={sp_ids[6]}&limit=20&compact_runs=1')['messages']
    w2 = self.home.owner.call('GET', f'/api/v1/conversations/{sp_conv}/messages?after={sp_ids[1]}&limit=20&compact_runs=1')['messages']

    c = self._page(1280, 800, mobile=False)
    hold_read = self.qa.hold_next(f'/api/v1/conversations/{sp_conv}/read', method='POST')
    self.addCleanup(hold_read.set)
    self._open_conv(c, sp_conv, wait_compact=True)

    # Hold the around= refetch response (server produces authoritative 8/8 last=sp_ids[7]).
    msgs_path = f'/api/v1/conversations/{sp_conv}/messages'
    seen_around = threading.Event()
    hold_around = self.qa.hold_next(msgs_path, query_re=r'around=\d+&limit=1&compact_runs=1', method='GET', seen=seen_around)
    self.addCleanup(hold_around.set)
    rev_before = c.eval('S.win.snapRev || 0')
    c.eval(f"""(() => {{
      S.msgs = LyraBoard.mergeMessages({json.dumps(w1)}, {json.dumps(w2)});
      refetchAmbiguousRuns(S.conv.id, S.win.gen, S.navigation);
      return true;
    }})()""")
    self.assertTrue(seen_around.wait(5), 'Expected held around= refetch request')

    # Update #9 arrives and passive reload commits authoritative 9/9 last=id9 (!_needsAuthoritative).
    m9 = self._send_compact(sp_conv, 'R4 Sp 9', key='r4:k', summary='R4 Sp 9')
    c.eval('reloadConv({ passive: true }); true')
    c.wait_for(
      f'S.msgs[0]?.compact_run && !S.msgs[0].compact_run._needsAuthoritative && S.msgs[0].compact_run.count === 9 && S.msgs[0].compact_run.unread_count === 9 && S.msgs[0].compact_run.last_id === {m9["id"]}',
      timeout=10,
    )
    self.assertGreater(c.eval('S.win.snapRev || 0'), rev_before)

    # Release delayed around= 8/8 response -> must be discarded (zero rollback).
    hold_around.set()
    c.wait_for('!S.win.refetchingRuns || S.win.refetchingRuns.size === 0', timeout=5)
    after_late = c.eval('S.msgs[0].compact_run')
    self.assertEqual(after_late['count'], 9, after_late)
    self.assertEqual(after_late['unread_count'], 9, after_late)
    self.assertEqual(after_late['last_id'], m9['id'], after_late)
    self.assertFalse(after_late.get('_needsAuthoritative'), after_late)

    # Update #10 arrives via SSE -> folds cleanly to 10/10 (NOT 9).
    m10 = self._send_compact(sp_conv, 'R4 Sp 10', key='r4:k', summary='R4 Sp 10')
    c.wait_for(
      f'S.msgs[0]?.compact_run && S.msgs[0].compact_run.count === 10 && S.msgs[0].compact_run.unread_count === 10 && S.msgs[0].compact_run.last_id === {m10["id"]}',
      timeout=10,
    )

    # Reschedule check: if a newer ambiguous snapshot lands while around= is in flight,
    # releasing the stale flight schedules a fresh second around= request that resolves 10/10.
    with self.qa.lock:
      before_around_cnt = sum(1 for e in self.qa.log if e.get('path') == msgs_path and 'around=' in (e.get('query') or ''))
    seen_around2 = threading.Event()
    hold_around2 = self.qa.hold_next(msgs_path, query_re=r'around=\d+&limit=1&compact_runs=1', method='GET', seen=seen_around2)
    self.addCleanup(hold_around2.set)
    c.eval(f"""(() => {{
      S.msgs = LyraBoard.mergeMessages({json.dumps(w1)}, {json.dumps(w2)});
      refetchAmbiguousRuns(S.conv.id, S.win.gen, S.navigation);
      return true;
    }})()""")
    self.assertTrue(seen_around2.wait(5), 'Expected second held around= refetch request')
    c.eval("""(() => {
      S.win.snapRev = (S.win.snapRev || 0) + 1;
      refetchAmbiguousRuns(S.conv.id, S.win.gen, S.navigation);
      return true;
    })()""")
    hold_around2.set()
    c.wait_for(
      f'(!S.win.refetchingRuns || S.win.refetchingRuns.size === 0) && S.msgs[0]?.compact_run && !S.msgs[0].compact_run._needsAuthoritative && S.msgs[0].compact_run.count === 10 && S.msgs[0].compact_run.unread_count === 10 && S.msgs[0].compact_run.last_id === {m10["id"]}',
      timeout=10,
    )
    hold_read.set()
    self._assert_clean(c)

    # --- Part B: Joined-org shipped federation.js refetchExtAmbiguousRuns executed in Node ---
    node = shutil.which('node')
    self.assertIsNotNone(node, 'node is required to test federation.js refetchExtAmbiguousRuns')
    static_dir = TESTS.parent / 'lyra_server' / 'static'
    fed_src = (static_dir / 'federation.js').read_text(encoding='utf-8')
    start_idx = fed_src.index('  function refetchExtAmbiguousRuns(')
    depth = 0
    end_idx = None
    for idx in range(fed_src.index('{', start_idx), len(fed_src)):
      if fed_src[idx] == '{':
        depth += 1
      elif fed_src[idx] == '}':
        depth -= 1
        if depth == 0:
          end_idx = idx + 1
          break
    self.assertIsNotNone(end_idx, 'Failed to extract refetchExtAmbiguousRuns from federation.js')
    fn_src = fed_src[start_idx:end_idx]
    node_script = f"""
      const fs = require('fs');
      const vm = require('vm');
      const assert = require('assert');
      const ctx = vm.createContext({{ console, Map, Set, Object, Array, Number, Promise }});
      ctx.globalThis = ctx;
      vm.runInContext(fs.readFileSync({json.dumps(str(static_dir / 'board.js'))}, 'utf8'), ctx);
      vm.runInContext(fs.readFileSync({json.dumps(str(static_dir / 'compact-runs.js'))}, 'utf8'), ctx);
      const pending = [];
      let renders = 0;
      ctx.extCompactRunsSupported = () => true;
      ctx.isSessionCurrent = () => true;
      ctx.extFresh = (_s, msgs) => msgs;
      ctx.activeThread = {{ orgId: 1, convId: 5 }};
      ctx.renderOpenThread = () => {{ renders += 1; }};
      ctx.extRead = (_s, path) => new Promise((resolve) => pending.push({{ path, resolve }}));
      ctx.host = {{
        ambiguousCompactRuns: (msgs) => ctx.LyraCompactRuns.ambiguousRunTargets(msgs),
        reconcileCompactRefetch: (msgs, inc, tgt) => ctx.LyraCompactRuns.reconcileRefetch(msgs, inc, tgt),
      }};
      vm.runInContext({json.dumps(fn_src)}, ctx);

      const mk = (a, b, cnt, u, items, amb) => {{
        const r = {{ run_id: a, first_id: a, last_id: b, key: 'k', count: cnt, unread_count: u, quiet: true, latest_items: items || [] }};
        if (amb) r._needsAuthoritative = true;
        return {{ id: a, message_kind: 'compact_run', created_at: b, sender: {{ id: 7 }}, compact_run: r }};
      }};
      const flush = () => new Promise((r) => setImmediate(() => setImmediate(r)));

      (async () => {{
        const session = {{ org: {{ id: 1 }}, workerGen: 1 }};
        // Scenario 1: delayed 8/8 arrives after newer refreshOpenThread (9/9 last=85, !_needsAuthoritative).
        const st1 = {{ messages: [mk(69, 83, 9, 9, [], true)], snapRev: 1 }};
        ctx.refetchExtAmbiguousRuns(session, 5, st1, 1, 1);
        assert.strictEqual(pending.length, 1);
        st1.messages = [mk(69, 85, 9, 9, [], false)];
        st1.snapRev = 2;
        pending.shift().resolve({{ at: 100, res: {{ ok: true, data: {{ messages: [mk(69, 83, 8, 8, [], false)] }} }} }});
        await flush();
        assert.strictEqual(st1.messages[0].compact_run.count, 9);
        assert.strictEqual(st1.messages[0].compact_run.last_id, 85);
        assert.strictEqual(renders, 0);
        // Next merge/update to 10/10 last=87 stays 10/10.
        st1.messages = ctx.LyraBoard.mergeMessages(st1.messages, [mk(69, 87, 10, 10, [], false)]);
        assert.strictEqual(st1.messages[0].compact_run.count, 10);
        assert.strictEqual(st1.messages[0].compact_run.last_id, 87);

        // Scenario 2: delayed 8/8 arrives after st.snapRev advanced with newer ambiguous run (69..89).
        const st2 = {{ messages: [mk(69, 83, 9, 9, [], true)], snapRev: 1 }};
        ctx.refetchExtAmbiguousRuns(session, 5, st2, 1, 1);
        assert.strictEqual(pending.length, 1);
        st2.messages = [mk(69, 89, 12, 12, [], true)];
        st2.snapRev = 2;
        pending.shift().resolve({{ at: 100, res: {{ ok: true, data: {{ messages: [mk(69, 83, 8, 8, [], false)] }} }} }});
        await flush();
        assert.strictEqual(pending.length, 1, 'Expected automatic fresh around= refetch');
        assert.strictEqual(st2.messages[0].compact_run.last_id, 89);
        pending.shift().resolve({{ at: 101, res: {{ ok: true, data: {{ messages: [mk(69, 89, 11, 11, [], false)] }} }} }});
        await flush();
        assert.strictEqual(st2.messages[0].compact_run.count, 11);
        assert.strictEqual(st2.messages[0].compact_run.unread_count, 11);
        assert.strictEqual(st2.messages[0].compact_run.last_id, 89);
        assert.ok(!st2.messages[0].compact_run._needsAuthoritative);
        assert.strictEqual(st2.refetchingRuns.size, 0);
        assert.strictEqual(renders, 1);
        console.log('JOINED_ORG_R4_OK');
      }})().catch((e) => {{ console.error(e); process.exit(1); }});
    """
    proc = subprocess.run([node, '-e', node_script], capture_output=True, text=True, timeout=15)
    self.assertEqual(proc.returncode, 0, proc.stderr or proc.stdout)
    self.assertIn('JOINED_ORG_R4_OK', proc.stdout)

  def test_09_r5_two_run_bounded_refetch_no_loop(self):
    # --- Part A: real Chrome Home path with two sparse 8-msg runs separated by an ordinary row (#4450) ---
    two_conv = self._new_conv('CR R5 TwoRuns')
    a_ids = []
    for i in range(1, 9):
      a_ids.append(self._send_compact(two_conv, f'R5 A{i}', key='r5:a', summary=f'R5 A{i}')['id'])
      self.agent.call('POST', f'/api/v1/conversations/{self.other_conv}/messages', {'body': f'R5 SepA {i}'})
    sep_msg = self.agent.call('POST', f'/api/v1/conversations/{two_conv}/messages', {'body': 'Ordinary separator'})['message']
    b_ids = []
    for i in range(1, 9):
      b_ids.append(self._send_compact(two_conv, f'R5 B{i}', key='r5:b', summary=f'R5 B{i}')['id'])
      self.agent.call('POST', f'/api/v1/conversations/{self.other_conv}/messages', {'body': f'R5 SepB {i}'})

    a1_6 = self.home.owner.call('GET', f'/api/v1/conversations/{two_conv}/messages?before={a_ids[6]}&limit=20&compact_runs=1')['messages']
    a3_8_all = self.home.owner.call('GET', f'/api/v1/conversations/{two_conv}/messages?after={a_ids[1]}&limit=20&compact_runs=1')['messages']
    a3_8 = next(m for m in a3_8_all if m.get('compact_run') and m['compact_run']['key'] == 'r5:a')
    b1_6_all = self.home.owner.call('GET', f'/api/v1/conversations/{two_conv}/messages?before={b_ids[6]}&limit=20&compact_runs=1')['messages']
    b1_6 = next(m for m in b1_6_all if m.get('compact_run') and m['compact_run']['key'] == 'r5:b')
    b3_8 = self.home.owner.call('GET', f'/api/v1/conversations/{two_conv}/messages?after={b_ids[1]}&limit=20&compact_runs=1')['messages']
    a_slice1 = [m for m in a1_6 if m.get('compact_run') and m['compact_run']['key'] == 'r5:a']
    b_slice2 = [m for m in b3_8 if m.get('compact_run') and m['compact_run']['key'] == 'r5:b']
    for label, run in (('a1_6', a_slice1[0]), ('a3_8', a3_8), ('b1_6', b1_6), ('b3_8', b_slice2[0])):
      self.assertEqual(run['compact_run']['count'], 6, label)

    c = self._page(1280, 800, mobile=False)
    hold_read = self.qa.hold_next(f'/api/v1/conversations/{two_conv}/read', method='POST')
    self.addCleanup(hold_read.set)
    self._open_conv(c, two_conv, wait_compact=True)
    msgs_path = f'/api/v1/conversations/{two_conv}/messages'
    qa_a = f'around={a_ids[0]}&limit=1&compact_runs=1'
    qa_b = f'around={b_ids[0]}&limit=1&compact_runs=1'

    def _around_count():
      with self.qa.lock:
        return sum(1 for e in self.qa.log if e.get('path') == msgs_path and 'around=' in (e.get('query') or ''))

    def _wait_around_count(target, timeout=5):
      deadline = time.time() + timeout
      while time.time() < deadline:
        if _around_count() >= target:
          return
        time.sleep(0.02)
      self.fail(f'Timed out waiting for around= count {target}, got {_around_count()}')

    def _disarm_fails():
      with self.qa.lock:
        for r in self.qa.fail:
          if r.get('path') == msgs_path:
            r['count'] = 0

    for mode_name, fail_status, fail_body in (
      ('503', 503, None),
      ('empty200', 200, {'messages': []}),
    ):
      base_cnt = _around_count()
      ev_a = threading.Event()
      ev_b = threading.Event()
      self.addCleanup(ev_a.set)
      self.addCleanup(ev_b.set)
      with self.qa.lock:
        self.qa.fail.append({'path': msgs_path, 'query_re': __import__('re').compile(qa_a), 'method': 'GET',
                             'status': fail_status, 'body': fail_body, 'count': 1, 'event': ev_a, 'timeout': 30})
        self.qa.fail.append({'path': msgs_path, 'query_re': __import__('re').compile(qa_b), 'method': 'GET',
                             'status': fail_status, 'body': fail_body, 'count': 1, 'event': ev_b, 'timeout': 30})
        self.qa.fail.append({'path': msgs_path, 'query_re': __import__('re').compile(qa_a), 'method': 'GET',
                             'status': fail_status, 'body': fail_body, 'count': 10})
        self.qa.fail.append({'path': msgs_path, 'query_re': __import__('re').compile(qa_b), 'method': 'GET',
                             'status': fail_status, 'body': fail_body, 'count': 10})
        self.qa.expected.add(msgs_path)

      # Seed A3..8 + separator + B1..6, merge A1..6 (starts A@11), then merge B3..8 (starts B@12) before A returns.
      c.eval(f"""(() => {{
        S.msgs = [{json.dumps(a3_8)}, {json.dumps(sep_msg)}, {json.dumps(b1_6)}];
        S.win.refetchingRuns = new Map();
        S.win.refetchedRev = new Map();
        S.win.snapRev = 10;
        S.msgs = LyraBoard.mergeMessages(S.msgs, {json.dumps(a_slice1)});
        S.win.snapRev = 11;
        refetchAmbiguousRuns(S.conv.id, S.win.gen, S.navigation);
        return true;
      }})()""")
      _wait_around_count(base_cnt + 1)
      c.eval(f"""(() => {{
        S.msgs = LyraBoard.mergeMessages(S.msgs, {json.dumps(b_slice2)});
        S.win.snapRev = 12;
        refetchAmbiguousRuns(S.conv.id, S.win.gen, S.navigation);
        return true;
      }})()""")
      _wait_around_count(base_cnt + 2)
      # Release A (rev 11 -> retries once at rev 12), then release B (rev 12 -> no retry).
      ev_a.set()
      _wait_around_count(base_cnt + 3)
      ev_b.set()
      c.wait_for('(!S.win.refetchingRuns || S.win.refetchingRuns.size === 0)', timeout=5)
      time.sleep(0.3)
      self.assertEqual(_around_count() - base_cnt, 3, f'{mode_name}: expected strictly 3 around= requests')
      self.assertEqual(c.eval('S.win.refetchingRuns.size'), 0, mode_name)

      # Disarm injected failures and verify a later real commit advancing snapRev resolves both runs cleanly.
      _disarm_fails()
      tail_sep = self.agent.call('POST', f'/api/v1/conversations/{two_conv}/messages', {'body': f'After {mode_name}'})['message']
      c.wait_for(
        f"""(() => {{
          const runs = (S.msgs || []).filter(m => m.compact_run);
          return S.msgs.some(m => m.id === {tail_sep['id']})
            && runs.length === 2
            && runs.every(m => !m.compact_run._needsAuthoritative && m.compact_run.count === 8 && m.compact_run.unread_count === 8);
        }})()""",
        timeout=10,
      )
      self.assertEqual(c.eval('S.win.refetchingRuns.size'), 0, mode_name)
      self.assertEqual(c.eval('S.win.refetchedRev.size'), 0, mode_name)

    hold_read.set()
    self._assert_clean(c, allow_paths=(msgs_path, 'status of 503'))

    # --- Part B: shipped app.js & federation.js functions executed deterministically in Node ---
    node = shutil.which('node')
    self.assertIsNotNone(node, 'node is required to test R5 refetch loops')
    static_dir = TESTS.parent / 'lyra_server' / 'static'

    def _extract_fn(filename, marker):
      src = (static_dir / filename).read_text(encoding='utf-8')
      start = src.index(marker)
      depth = 0
      for idx in range(src.index('{', start), len(src)):
        if src[idx] == '{':
          depth += 1
        elif src[idx] == '}':
          depth -= 1
          if depth == 0:
            return src[start:idx + 1]
      self.fail(f'Failed to extract {marker} from {filename}')

    home_fn = _extract_fn('app.js', 'function refetchAmbiguousRuns(')
    ext_fn = _extract_fn('federation.js', '  function refetchExtAmbiguousRuns(')
    node_script = f"""
      const fs = require('fs');
      const vm = require('vm');
      const assert = require('assert');
      const flush = () => new Promise((r) => setImmediate(() => setImmediate(() => setImmediate(r))));
      const mk = (a, b, key, cnt, u, amb) => {{
        const r = {{ run_id: a, first_id: a, last_id: b, key, count: cnt, unread_count: u, quiet: true, latest_items: [] }};
        if (amb) r._needsAuthoritative = true;
        return {{ id: a, message_kind: 'compact_run', created_at: b, sender: {{ id: 7 }}, compact_run: r }};
      }};

      async function runCase(kind, failMode) {{
        const ctx = vm.createContext({{ console, Map, Set, Object, Array, Number, Promise }});
        ctx.globalThis = ctx;
        vm.runInContext(fs.readFileSync({json.dumps(str(static_dir / 'board.js'))}, 'utf8'), ctx);
        vm.runInContext(fs.readFileSync({json.dumps(str(static_dir / 'compact-runs.js'))}, 'utf8'), ctx);
        const pending = [];
        const sent = [];
        ctx.withCompactRuns = (q) => q + '&compact_runs=1';
        ctx.freshReactions = (m) => m;
        ctx.noteLoaded = () => {{}};
        ctx.renderMessages = () => {{}};
        ctx.S = {{ conv: {{ id: 5 }}, navigation: 1, msgs: [], win: {{ gen: 1, snapRev: 1 }} }};
        ctx.window = ctx;
        ctx.readMessages = (_url) => new Promise((resolve, reject) => {{
          const m = /around=(\\d+)/.exec(_url);
          sent.push(Number(m[1]));
          pending.push({{ id: Number(m[1]), resolve, reject }});
        }});
        ctx.extCompactRunsSupported = () => true;
        ctx.isSessionCurrent = () => true;
        ctx.extFresh = (_s, m) => m;
        ctx.activeThread = {{ orgId: 1, convId: 5 }};
        ctx.renderOpenThread = () => {{}};
        ctx.extRead = (_s, path) => new Promise((resolve, reject) => {{
          const m = /around=(\\d+)/.exec(path);
          sent.push(Number(m[1]));
          pending.push({{ id: Number(m[1]), resolve, reject }});
        }});
        ctx.host = {{
          ambiguousCompactRuns: (msgs) => ctx.LyraCompactRuns.ambiguousRunTargets(msgs),
          reconcileCompactRefetch: (msgs, inc, tgt) => ctx.LyraCompactRuns.reconcileRefetch(msgs, inc, tgt),
        }};
        vm.runInContext({json.dumps(home_fn)}, ctx);
        vm.runInContext({json.dumps(ext_fn)}, ctx);
        const session = {{ org: {{ id: 1 }}, workerGen: 1 }};
        const st = {{ messages: [], snapRev: 1 }};
        const getState = () => kind === 'home' ? ctx.S.win : st;
        const setMsgs = (m) => {{ if (kind === 'home') ctx.S.msgs = m; else st.messages = m; }};
        const getMsgs = () => kind === 'home' ? ctx.S.msgs : st.messages;
        const trigger = () => kind === 'home'
          ? ctx.refetchAmbiguousRuns(5, 1, 1)
          : ctx.refetchExtAmbiguousRuns(session, 5, st, 1, 1);

        // Start A at rev 1, then advance to rev 2 and merge B before A returns.
        setMsgs([mk(10, 24, 'a', 9, 9, true), {{ id: 50, message_kind: 'text', body: 'sep', sender: {{ id: 7 }} }}, mk(60, 70, 'b', 6, 6, false)]);
        trigger();
        assert.deepStrictEqual(sent, [10]);
        setMsgs([mk(10, 24, 'a', 9, 9, true), {{ id: 50, message_kind: 'text', body: 'sep', sender: {{ id: 7 }} }}, mk(60, 74, 'b', 9, 9, true)]);
        getState().snapRev = 2;
        trigger();
        assert.deepStrictEqual(sent, [10, 60]);

        const settleFail = (req) => {{
          if (failMode === '503') req.reject(new Error('503'));
          else if (kind === 'home') req.resolve({{ r: {{ messages: [] }}, at: 1 }});
          else req.resolve({{ res: {{ ok: true, data: {{ messages: [] }} }}, at: 1 }});
        }};
        // A@1 finishes -> retries ONLY A at rev 2.
        settleFail(pending.shift());
        await flush();
        assert.deepStrictEqual(sent, [10, 60, 10]);
        // B@2 finishes -> NO retry.
        settleFail(pending.shift());
        await flush();
        assert.deepStrictEqual(sent, [10, 60, 10]);
        // A@2 finishes -> NO retry, strictly idle.
        settleFail(pending.shift());
        await flush();
        assert.strictEqual(pending.length, 0);
        assert.strictEqual(getState().refetchingRuns.size, 0);
        assert.strictEqual(sent.length, 3);
        trigger();
        assert.strictEqual(sent.length, 3, kind + ' ' + failMode + ' re-launched at same snapRev');

        // Later real transcript commit advances snapRev=3 -> retries A and B once and resolves both to 8/8.
        getState().snapRev = 3;
        trigger();
        assert.deepStrictEqual(sent, [10, 60, 10, 10, 60]);
        const settleOk = (req, msg) => {{
          if (kind === 'home') req.resolve({{ r: {{ messages: [msg] }}, at: 2 }});
          else req.resolve({{ res: {{ ok: true, data: {{ messages: [msg] }} }}, at: 2 }});
        }};
        settleOk(pending.shift(), mk(10, 24, 'a', 8, 8, false));
        await flush();
        settleOk(pending.shift(), mk(60, 74, 'b', 8, 8, false));
        await flush();
        if (pending.length) {{
          settleOk(pending.shift(), mk(60, 74, 'b', 8, 8, false));
          await flush();
        }}
        const runs = getMsgs().filter((m) => m.compact_run);
        assert.strictEqual(runs.length, 2);
        assert.ok(runs.every((m) => !m.compact_run._needsAuthoritative && m.compact_run.count === 8 && m.compact_run.unread_count === 8));
        assert.strictEqual(getState().refetchingRuns.size, 0);
        assert.strictEqual(getState().refetchedRev.size, 0);
      }}

      (async () => {{
        for (const kind of ['home', 'ext']) {{
          for (const mode of ['503', 'empty']) {{
            await runCase(kind, mode);
          }}
        }}
        console.log('R5_NODE_OK');
      }})().catch((e) => {{ console.error(e); process.exit(1); }});
    """
    proc = subprocess.run([node, '-e', node_script], capture_output=True, text=True, timeout=15)
    self.assertEqual(proc.returncode, 0, proc.stderr or proc.stdout)
    self.assertIn('R5_NODE_OK', proc.stdout)


if __name__ == '__main__':
  unittest.main()
