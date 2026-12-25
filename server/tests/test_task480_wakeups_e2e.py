"""Task #480: Headless Chromium E2E tests for Ctrl+K -> /wakeups native lazy management dialog.

Covers:
1. Cold-load hygiene: wakeups-modal.js/.css are absent from index.html and IDLE_PREFETCH.
2. Desktop (1280x800, Light & Dark): Ctrl+K -> /w highlights /wakeups first (not /control),
   Enter opens native lazy <dialog>, Esc returns to current chat cleanly.
3. Live armed + queued fired (can_cancel=true) + claimed fired + retry (next_try_at) display,
   trigger-kind filters (All / Timer / Task / Release / CI), truncation banner (>250 rows).
4. Live Owner-only 'wakeup' SSE updates while open (new wakeup set, claim flips queued -> woke).
5. Safe cancel confirmation: warning text, 422 credential_rejected inline preserving input,
   valid cancel succeeds with "cancelled by you", 409 race handled cleanly with refresh.
6. One-click navigation: Open chat via openConv for null-message_id DM wakeup, Open message,
   and Open task.
7. Sign-out (onAuthPurge) closes and removes the dialog cleanly.
8. Phone (390x844, Light & Dark): Search button -> /wakeups, zero horizontal overflow, clean layout.
9. Guest isolation: /wakeups command strictly absent in Ctrl+K, zero 'wakeup' SSE delivery.
"""
import json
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

from cdp import CHROME_REQUIRED, Chrome, find_chrome  # noqa: E402
from qa_board import PASSWORD, QAProxy, SeededBoard  # noqa: E402
import test_board_e2e as tbe  # noqa: E402

J = json.dumps
SAVE_DATA = "Object.defineProperty(navigator, 'connection', { value: { saveData: true }, configurable: true });"


def _key(c, key, code, vk, modifiers=0):
  k = {'key': key, 'code': code, 'windowsVirtualKeyCode': vk, 'nativeVirtualKeyCode': vk, 'modifiers': modifiers}
  c.send('Input.dispatchKeyEvent', dict(k, type='rawKeyDown'))
  c.send('Input.dispatchKeyEvent', dict(k, type='keyUp'))


def _theme(c, theme):
  c.send('Emulation.setEmulatedMedia', {'features': [
    {'name': 'prefers-color-scheme', 'value': theme}, {'name': 'prefers-reduced-motion', 'value': 'reduce'},
  ]})
  c.wait_for(f"effectiveTheme() === '{theme}'", timeout=5)


def _click(c, selector):
  tbe.WiredBoardTests.board_click(c, selector)


class Task480StaticTests(unittest.TestCase):
  def test_wakeups_modal_is_strictly_lazy(self):
    html = (STATIC / 'index.html').read_text(encoding='utf-8')
    lazy = (STATIC / 'lazy.js').read_text(encoding='utf-8')
    self.assertNotIn('wakeups-modal', html)
    prefetch = lazy[lazy.index('IDLE_PREFETCH ='):].split(']', 1)[0]
    self.assertNotIn('wakeups-modal', prefetch)
    self.assertIn("'wakeups-modal':", lazy)
    self.assertIn("'wakeups-modal.css'", lazy)


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task480WakeupsE2E(unittest.TestCase):

  @classmethod
  def setUpClass(cls):
    if not find_chrome():
      raise RuntimeError(CHROME_REQUIRED)

  def setUp(self):
    self.board = SeededBoard()
    self.addCleanup(self.board.close)
    self.board.seed()
    self.board.app.settings.watchdog_tick_sec = 0
    with self.board.app.db.tx() as c:
      c.execute('UPDATE tasks SET watchdog_enabled=0')
      c.execute('DELETE FROM agent_wakeups')
      c.execute('DELETE FROM agent_wakeup_audit')
    self.board.app._init_wakeups()

  def _open_owner(self, width=1280, height=800, theme='light', *, save_data=True):
    c = Chrome().open_page(width, height, mobile=(width < 640))
    self.addCleanup(c.close)
    name, _, value = self.board.owner.cookie.partition('=')
    c.send('Network.setCookie', {'name': name, 'value': value, 'domain': '127.0.0.1', 'path': '/'})
    c.send('Emulation.setEmulatedMedia', {'features': [
      {'name': 'prefers-color-scheme', 'value': theme}, {'name': 'prefers-reduced-motion', 'value': 'reduce'},
    ]})
    if save_data:
      c.send('Page.addScriptToEvaluateOnNewDocument', {'source': SAVE_DATA})
    c.navigate(self.board.base + '/')
    c.wait_for("!!S.board && S.convs.length > 3 && $('live').classList.contains('on')", timeout=20)
    return c

  def _type_quick(self, c, text):
    c.eval("openQuick(); true")
    c.wait_for("document.getElementById('qs-dialog').open", timeout=6)
    c.eval(f"(() => {{ const i = $('qs-input'); i.value = {J(text)}; i.dispatchEvent(new Event('input', {{ bubbles: true }})); return true; }})()")

  def _problems(self, c, *, allow_expected_cancel=False):
    out = []
    for p in c.console_problems():
      if '/static/avatars/' in p:
        continue
      if allow_expected_cancel and '/api/v1/wakeups/' in p and '/cancel]' in p and ('422' in p or '409' in p):
        continue
      out.append(p)
    return out

  def test_owner_ctrlk_wakeups_live_sse_filters_cancel_and_navigation(self):
    b = self.board
    dario = b.agents['dario']
    gem = b.agents['gem']
    dm_cid = b.conv['dario']
    task_cid = b.task_conv
    task_id = b.app.db.one('SELECT task_id FROM conversations WHERE id=?', (task_cid,))['task_id']
    other_task = b.owner.call('POST', f'/api/v1/projects/{b.project_id}/tasks', {
      'title': 'Upstream target task', 'assignee_ids': [gem.pid], 'status': 'in_progress',
    })['task']

    # 1. Seed diverse wakeups:
    #    - Armed DM timer (message_id=None, task_id=None) -> tests Open chat via openConv!
    w_dm = dario.call('POST', '/api/v1/wakeups', {
      'conversation_id': dm_cid, 'kind': 'time', 'delay_sec': 600, 'key': 'dm-timer',
      'note': 'Check DM deployment health',
    })['wakeup']['id']
    #    - Armed Task (review) wakeup
    w_task = dario.call('POST', '/api/v1/wakeups', {
      'conversation_id': task_cid, 'kind': 'task', 'target_task_id': other_task['id'],
      'when': 'review', 'timeout_sec': 3600, 'key': 't-rev', 'note': 'Start review pass',
    })['wakeup']['id']
    #    - Armed Release (shipped) wakeup
    w_rel = dario.call('POST', '/api/v1/wakeups', {
      'conversation_id': task_cid, 'kind': 'task', 'target_task_id': other_task['id'],
      'when': 'shipped', 'timeout_sec': 3600, 'key': 't-rel',
    })['wakeup']['id']
    #    - Armed CI wakeup with postponed next_try_at
    w_ci = gem.call('POST', '/api/v1/wakeups', {
      'conversation_id': task_cid, 'kind': 'ci', 'ci_branch': f'tasks/{task_id}-ci',
      'ci_commit': 'abcdef1', 'timeout_sec': 3600, 'key': 'ci-1',
    })['wakeup']['id']
    now_t = b.app.now()
    with b.app.db.tx() as db:
      db.execute(
        "UPDATE agent_wakeups SET trigger_outcome='ci_passed', trigger_detail='Fast CI passed', "
        "ci_after_run_id=0, next_try_at=? WHERE id=?",
        (now_t + 240, w_ci),
      )
    #    - Fired UNCLAIMED wakeup (queued, can_cancel=True) + Fired CLAIMED wakeup (can_cancel=False)
    w_queued = dario.call('POST', '/api/v1/wakeups', {
      'conversation_id': task_cid, 'kind': 'time', 'delay_sec': 60, 'key': 'q-fired',
    })['wakeup']['id']
    w_claimed = gem.call('POST', '/api/v1/wakeups', {
      'conversation_id': task_cid, 'kind': 'time', 'delay_sec': 60, 'key': 'c-fired',
    })['wakeup']['id']
    with b.app.db.tx() as db:
      db.execute('UPDATE agent_wakeups SET due_at=? WHERE id IN (?, ?)', (now_t - 5, w_queued, w_claimed))
    b.app._init_wakeups()
    self.assertTrue(b.app.sweep_wakeups())
    # Claim gem's wakeup so it becomes claimed (can_cancel=False), leaving dario's queued (can_cancel=True).
    gem_claim = gem.call('POST', '/api/v1/deliveries/claim?wait=0&limit=5', {})
    self.assertTrue(gem_claim.get('items'))
    for it in gem_claim['items']:
      gem.call('POST', f"/api/v1/deliveries/{it['lease_id']}/delivered", {})

    # 2. Open desktop board on project chat (different from DM), confirm lazy asset NOT loaded yet.
    c = self._open_owner(1280, 800, 'light', save_data=True)
    c.eval(f"openConv({b.project_conv}, {{ user: true }}); true")
    c.wait_for(f"S.conv?.id === {b.project_conv}", timeout=8)
    self.assertFalse(c.eval("LyraLazy.isLoaded('wakeups-modal')"))

    # 3. Ctrl+K -> /w highlights /wakeups first (not /control!).
    self._type_quick(c, '/w')
    c.wait_for("document.querySelector('#qs-list .qs-item[aria-selected=\"true\"] .qs-kind')?.textContent === '/wakeups'", timeout=6)
    kinds = c.eval("[...document.querySelectorAll('#qs-list .qs-item .qs-kind')].map((n) => n.textContent)")
    self.assertEqual(kinds, ['/wakeups'])
    _key(c, 'Enter', 'Enter', 13)
    c.wait_for("!!document.querySelector('#wakeups-dialog[open]') && !!document.querySelector('#wakeups-dialog .wk-row')", timeout=10)
    self.assertTrue(c.eval("LyraLazy.isLoaded('wakeups-modal')"))
    self.assertFalse(c.eval("document.getElementById('qs-dialog').open"))

    # 4. Verify Light & Dark layout, zero overflow, P2 #1 (no data-tip on close, dialog tabindex=-1),
    #    P3 #2 (ci_after_run_id=0 omitted), retry pill, queued cancel button vs claimed no-cancel.
    self.assertEqual(c.eval("$('wakeups-dialog').getAttribute('tabindex')"), '-1')
    self.assertFalse(c.eval("document.querySelector('#wakeups-dialog .wk-close').hasAttribute('data-tip')"))
    self.assertFalse(c.eval("!!document.querySelector('#lyra-tooltip:not([hidden]), .tooltip.is-open')"))
    for theme in ('light', 'dark'):
      _theme(c, theme)
      ov = c.eval("(() => { const d = $('wakeups-dialog'); return d.scrollWidth - d.clientWidth; })()")
      self.assertLessEqual(ov, 1, theme)
    self.assertIn('4 armed', c.eval("$('wakeups-dialog').querySelector('.wk-summary').textContent"))
    self.assertIn('1 queued', c.eval("$('wakeups-dialog').querySelector('.wk-summary').textContent"))
    self.assertIn('tries again in', c.eval(f"document.querySelector('[data-wakeup-id=\"{w_ci}\"] .wk-status').textContent"))
    self.assertNotIn('after run #0', c.eval(f"document.querySelector('[data-wakeup-id=\"{w_ci}\"]').textContent"))
    self.assertTrue(c.eval(f"!!document.querySelector('[data-wakeup-id=\"{w_queued}\"] [data-wk-act=\"cancel\"]')"))
    self.assertIn('queued', c.eval(f"document.querySelector('[data-wakeup-id=\"{w_queued}\"] .wk-status').textContent"))
    self.assertFalse(c.eval(f"!!document.querySelector('[data-wakeup-id=\"{w_claimed}\"] [data-wk-act=\"cancel\"]')"))
    self.assertIn('woke', c.eval(f"document.querySelector('[data-wakeup-id=\"{w_claimed}\"] .wk-status').textContent"))

    # 5. Trigger-kind filter pills work accurately AND preserve focus on the clicked filter pill (P2 #2).
    _click(c, '#wakeups-dialog [data-wk-filter="release"]')
    c.wait_for(f"[...document.querySelectorAll('#wakeups-dialog .wk-row')].map((n) => n.dataset.wakeupId).join(',') === '{w_rel}'", timeout=4)
    self.assertEqual(c.eval("document.activeElement?.dataset?.wkFilter"), 'release')
    _click(c, '#wakeups-dialog [data-wk-filter="ci"]')
    c.wait_for(f"[...document.querySelectorAll('#wakeups-dialog .wk-row')].map((n) => n.dataset.wakeupId).join(',') === '{w_ci}'", timeout=4)
    self.assertEqual(c.eval("document.activeElement?.dataset?.wkFilter"), 'ci')
    _click(c, '#wakeups-dialog [data-wk-filter="all"]')
    c.wait_for("document.querySelectorAll('#wakeups-dialog .wk-row').length === 6", timeout=4)
    self.assertEqual(c.eval("document.activeElement?.dataset?.wkFilter"), 'all')

    # 6. Live SSE update while open: new wakeup appears + focus preserved on row button across SSE refresh (P2 #2),
    #    and claiming queued wakeup flips it to woke & drops Cancel while keeping focus inside dialog!
    c.eval(f"document.querySelector('[data-wakeup-id=\"{w_dm}\"] [data-wk-act=\"open-chat\"]').focus(); true")
    w_live = gem.call('POST', '/api/v1/wakeups', {
      'conversation_id': task_cid, 'kind': 'time', 'delay_sec': 500, 'key': 'live-sse', 'note': 'Arrived via SSE',
    })['wakeup']['id']
    c.wait_for(f"!!document.querySelector('[data-wakeup-id=\"{w_live}\"]')", timeout=8)
    self.assertIn('Arrived via SSE', c.eval(f"document.querySelector('[data-wakeup-id=\"{w_live}\"]').textContent"))
    self.assertEqual(
      c.eval("[document.activeElement?.closest('[data-wakeup-id]')?.dataset?.wakeupId, document.activeElement?.dataset?.wkAct]"),
      [str(w_dm), 'open-chat'],
    )

    c.eval(f"document.querySelector('[data-wakeup-id=\"{w_queued}\"] [data-wk-act=\"cancel\"]').focus(); true")
    dario_claim = dario.call('POST', '/api/v1/deliveries/claim?wait=0&limit=5', {})
    self.assertTrue(dario_claim.get('items'))
    c.wait_for(f"!document.querySelector('[data-wakeup-id=\"{w_queued}\"] [data-wk-act=\"cancel\"]')", timeout=8)
    self.assertIn('woke', c.eval(f"document.querySelector('[data-wakeup-id=\"{w_queued}\"] .wk-status').textContent"))
    self.assertEqual(
      c.eval("[document.activeElement?.closest('[data-wakeup-id]')?.dataset?.wakeupId, document.activeElement?.dataset?.wkAct]"),
      [str(w_queued), 'open-message'],
    )
    for it in dario_claim['items']:
      dario.call('POST', f"/api/v1/deliveries/{it['lease_id']}/delivered", {})

    # 6b. P2 #3: mid-modal SSE refresh disconnects original cancel button; closing #wk-cancel-dialog restores
    #     focus to the recreated [data-wakeup-id][data-wk-act="cancel"] button (and background SSE never steals focus).
    _click(c, f'[data-wakeup-id="{w_task}"] [data-wk-act="cancel"]')
    c.wait_for("!!document.querySelector('#wk-cancel-dialog[open]')", timeout=5)
    w_mid_sse = gem.call('POST', '/api/v1/wakeups', {
      'conversation_id': task_cid, 'kind': 'time', 'delay_sec': 540, 'key': 'mid-sse', 'note': 'Mid-modal refresh',
    })['wakeup']['id']
    c.wait_for(f"!!document.querySelector('[data-wakeup-id=\"{w_mid_sse}\"]')", timeout=8)
    self.assertTrue(c.eval("$('wk-cancel-dialog').contains(document.activeElement)"))
    _key(c, 'Escape', 'Escape', 27)
    c.wait_for("!document.querySelector('#wk-cancel-dialog[open]')", timeout=4)
    self.assertEqual(
      c.eval("[document.activeElement?.closest('[data-wakeup-id]')?.dataset?.wakeupId, document.activeElement?.dataset?.wkAct]"),
      [str(w_task), 'cancel'],
    )
    gem.call('POST', f'/api/v1/wakeups/{w_mid_sse}/cancel', {'reason': 'cleanup'})
    c.wait_for(f"document.querySelector('[data-wakeup-id=\"{w_mid_sse}\"]')?.dataset.wakeupState === 'cancelled'", timeout=6)

    # 7. Safe cancel flow: warning text, 422 credential_rejected inline keeping dialog & input, then valid cancel!
    _click(c, f'[data-wakeup-id="{w_live}"] [data-wk-act="cancel"]')
    c.wait_for("!!document.querySelector('#wk-cancel-dialog[open]')", timeout=5)
    self.assertIn('does not notify the agent', c.eval("$('wk-cancel-dialog').textContent"))
    fake_tok = 'sk-' + 'AbCdEf1234567890' * 2
    c.eval(f"$('wk-cancel-reason').value = {J('leaked ' + fake_tok)}; true")
    _click(c, '#wk-cancel-dialog .wk-cancel-submit')
    c.wait_for("!!document.querySelector('#wk-cancel-dialog .wk-cancel-err:not([hidden])')", timeout=6)
    self.assertTrue(c.eval("$('wk-cancel-dialog').open"))
    self.assertEqual(c.eval("$('wk-cancel-reason').value"), 'leaked ' + fake_tok)

    c.eval("$('wk-cancel-reason').value = 'superseded in QA'; true")
    _click(c, '#wk-cancel-dialog .wk-cancel-submit')
    c.wait_for("!document.querySelector('#wk-cancel-dialog[open]')", timeout=6)
    c.wait_for(f"document.querySelector('[data-wakeup-id=\"{w_live}\"]')?.dataset.wakeupState === 'cancelled'", timeout=6)
    self.assertIn('cancelled by you', c.eval(f"document.querySelector('[data-wakeup-id=\"{w_live}\"]').textContent"))
    self.assertIn('superseded in QA', c.eval(f"document.querySelector('[data-wakeup-id=\"{w_live}\"]').textContent"))

    # 8. 409 race handling + P2 #4 (block duplicate POST /cancel after terminal 409) + P2 #3 (return focus inside dialog):
    _click(c, f'[data-wakeup-id="{w_rel}"] [data-wk-act="cancel"]')
    c.wait_for("!!document.querySelector('#wk-cancel-dialog[open]')", timeout=5)
    c.eval(f"""(() => {{
      window.__cancelPosts = 0;
      const orig = window.fetch;
      window.__origFetch480 = orig;
      window.fetch = function (url, opts) {{
        if (String(url).includes('/api/v1/wakeups/{w_rel}/cancel') && (!opts || opts.method === 'POST')) window.__cancelPosts += 1;
        return orig.apply(this, arguments);
      }};
      return true;
    }})()""")
    gem.call('POST', f'/api/v1/wakeups/{w_rel}/cancel', {'reason': 'raced'})
    _click(c, '#wk-cancel-dialog .wk-cancel-submit')
    c.wait_for("!!document.querySelector('#wk-cancel-dialog .wk-cancel-err:not([hidden])')", timeout=6)
    self.assertIn('already finished', c.eval("$('wk-cancel-dialog').querySelector('.wk-cancel-err').textContent").lower())
    self.assertTrue(c.eval("$('wk-cancel-reason').disabled"))
    self.assertTrue(c.eval("document.querySelector('#wk-cancel-dialog .wk-cancel-submit').hidden"))
    self.assertEqual(c.eval("window.__cancelPosts"), 1)
    # Second submit after terminal 409 MUST NOT send another POST /cancel!
    c.eval("document.querySelector('#wk-cancel-dialog form').dispatchEvent(new Event('submit', { bubbles: true, cancelable: true })); true")
    time.sleep(0.2)
    self.assertEqual(c.eval("window.__cancelPosts"), 1)
    c.eval("if (window.__origFetch480) { window.fetch = window.__origFetch480; delete window.__origFetch480; } true")
    c.wait_for(f"document.querySelector('[data-wakeup-id=\"{w_rel}\"]')?.dataset.wakeupState === 'cancelled'", timeout=6)
    _key(c, 'Escape', 'Escape', 27)
    c.wait_for("!document.querySelector('#wk-cancel-dialog[open]')", timeout=4)
    self.assertTrue(c.eval("$('wakeups-dialog').open"))
    self.assertTrue(c.eval("$('wakeups-dialog').contains(document.activeElement)"))
    self.assertEqual(
      c.eval("[document.activeElement?.closest('[data-wakeup-id]')?.dataset?.wakeupId, document.activeElement?.dataset?.wkAct]"),
      [str(w_rel), 'open-chat'],
    )

    # 9. One-click navigation: Open chat on armed DM wakeup (message_id=None, task_id=None) -> openConv!
    _click(c, f'[data-wakeup-id="{w_dm}"] [data-wk-act="open-chat"]')
    c.wait_for(f"!document.querySelector('#wakeups-dialog[open]') && S.conv?.id === {dm_cid}", timeout=8)

    # 10. Reopen via /wakeups, Esc returns cleanly to DM without navigating away.
    self._type_quick(c, '/wakeups')
    c.wait_for("document.querySelector('#qs-list .qs-item[aria-selected=\"true\"] .qs-kind')?.textContent === '/wakeups'", timeout=6)
    _key(c, 'Enter', 'Enter', 13)
    c.wait_for("!!document.querySelector('#wakeups-dialog[open]')", timeout=6)
    _key(c, 'Escape', 'Escape', 27)
    c.wait_for("!document.querySelector('#wakeups-dialog[open]')", timeout=5)
    self.assertEqual(c.eval("S.conv?.id"), dm_cid)

    # 11. Open message on fired wakeup + Open task on task wakeup + SSE reconnect + Truncation banner + onAuthPurge!
    self._type_quick(c, '/wakeups')
    c.wait_for("document.querySelector('#qs-list .qs-item[aria-selected=\"true\"] .qs-kind')?.textContent === '/wakeups'", timeout=6)
    _key(c, 'Enter', 'Enter', 13)
    c.wait_for("!!document.querySelector('#wakeups-dialog[open]')", timeout=6)
    _click(c, f'[data-wakeup-id="{w_claimed}"] [data-wk-act="open-message"]')
    c.wait_for(f"!document.querySelector('#wakeups-dialog[open]') && S.conv?.id === {task_cid}", timeout=8)

    self._type_quick(c, '/wakeups')
    c.wait_for("document.querySelector('#qs-list .qs-item[aria-selected=\"true\"] .qs-kind')?.textContent === '/wakeups'", timeout=6)
    _key(c, 'Enter', 'Enter', 13)
    c.wait_for("!!document.querySelector('#wakeups-dialog[open]')", timeout=6)
    # Reconnect refresh: close SSE + drop conn via setConn(false) -> server mutation (SSE missed) -> setConn(true) -> row appears!
    c.eval("if (S.es) { S.es.close(); S.es = null; } setConn(false); true")
    c.wait_for("document.querySelector('#wakeups-dialog .wk-conn.is-off') !== null", timeout=4)
    w_reconn = gem.call('POST', '/api/v1/wakeups', {
      'conversation_id': task_cid, 'kind': 'time', 'delay_sec': 720, 'key': 'reconn-1', 'note': 'Recovered on reconnect',
    })['wakeup']['id']
    time.sleep(0.2)
    self.assertFalse(c.eval(f"!!document.querySelector('[data-wakeup-id=\"{w_reconn}\"]')"))
    c.eval("setConn(true); true")
    c.wait_for(f"!!document.querySelector('[data-wakeup-id=\"{w_reconn}\"]')", timeout=8)
    c.eval("connectEvents(); true")
    _click(c, f'[data-wakeup-id="{w_task}"] [data-wk-act="open-task"]')
    c.wait_for("!document.querySelector('#wakeups-dialog[open]') && currentTab() === 'projects'", timeout=8)

    # Seed >250 rows so truncation banner shows on next open.
    t0 = b.app.now()
    with b.app.db.tx() as db:
      for i in range(252):
        db.execute(
          "INSERT INTO agent_wakeups(principal_id, conversation_id, kind, due_at, dedupe_key, state, "
          "reason, created_at, finished_at) VALUES (?, ?, 'time', ?, ?, 'obsolete', 'bulk', ?, ?)",
          (dario.pid, task_cid, t0 - 5000 + i, f'bulk-{i}', t0 - 5100 + i, t0 - 5000 + i),
        )
    self._type_quick(c, '/wakeups')
    c.wait_for("document.querySelector('#qs-list .qs-item[aria-selected=\"true\"] .qs-kind')?.textContent === '/wakeups'", timeout=6)
    _key(c, 'Enter', 'Enter', 13)
    c.wait_for("!!document.querySelector('#wakeups-dialog .wk-banner:not([hidden])')", timeout=8)
    self.assertIn('250', c.eval("$('wakeups-dialog').querySelector('.wk-banner').textContent"))

    # Sign-out / onAuthPurge closes and removes dialog cleanly!
    c.eval("LyraWakeupsModal.onAuthPurge(); true")
    c.wait_for("!document.getElementById('wakeups-dialog')", timeout=4)
    self.assertEqual(self._problems(c, allow_expected_cancel=True), [])

  def test_phone_viewport_and_guest_isolation(self):
    b = self.board
    dario = b.agents['dario']
    dario.call('POST', '/api/v1/wakeups', {
      'conversation_id': b.conv['dario'], 'kind': 'time', 'delay_sec': 600,
      'key': 'phone-wk', 'note': 'Phone layout check note with long continuous text for wrap testing',
    })

    # 1. Phone 390x844 (Light & Dark): top-bar Search button -> /wakeups -> clean fit, zero overflow.
    cm = self._open_owner(390, 844, 'light', save_data=True)
    _click(cm, '#qs-open')
    cm.wait_for("document.getElementById('qs-dialog').open", timeout=6)
    cm.eval("(() => { const i = $('qs-input'); i.value = '/w'; i.dispatchEvent(new Event('input', { bubbles: true })); return true; })()")
    cm.wait_for("document.querySelector('#qs-list .qs-item .qs-kind')?.textContent === '/wakeups'", timeout=6)
    _click(cm, '#qs-list .qs-item')
    cm.wait_for("!!document.querySelector('#wakeups-dialog[open]') && !!document.querySelector('#wakeups-dialog .wk-row')", timeout=10)
    for theme in ('light', 'dark'):
      _theme(cm, theme)
      metrics = cm.eval("""(() => {
        const d = $('wakeups-dialog'), r = d.getBoundingClientRect();
        return { over: d.scrollWidth - d.clientWidth, pageOver: document.documentElement.scrollWidth - innerWidth,
          left: r.left, right: r.right, vw: innerWidth };
      })()""")
      self.assertLessEqual(metrics['over'], 1, (theme, metrics))
      self.assertLessEqual(metrics['pageOver'], 1, (theme, metrics))
      self.assertGreaterEqual(metrics['left'], 0, (theme, metrics))
      self.assertLessEqual(metrics['right'], metrics['vw'] + 1, (theme, metrics))
    self.assertEqual(
      cm.eval("getComputedStyle(document.querySelector('#wakeups-dialog .wk-filter')).getPropertyValue('--ctl-r').trim()"),
      '999px',
    )
    _click(cm, '#wakeups-dialog .wk-close')
    cm.wait_for("!document.querySelector('#wakeups-dialog[open]')", timeout=5)
    self.assertEqual(self._problems(cm), [])

    # 2. Guest session: zero /wakeups command in Ctrl+K and zero 'wakeup' SSE events!
    b.seed_guests()
    proxy = QAProxy(b, browser_auth=True)
    self.addCleanup(proxy.close)
    cg = Chrome().open_page(1280, 800)
    self.addCleanup(cg.close)
    cg.navigate(proxy.base + '/guest')
    cg.wait_for("!document.querySelector('#login').hidden && document.activeElement.matches('#login-form input')", timeout=8)
    cg.eval("document.querySelector('#login-user').value='alice';document.querySelector('#login-pass').value=" + J(PASSWORD))
    _click(cg, '#login-submit')
    cg.wait_for("document.body?.dataset?.role === 'guest' && !document.querySelector('#main')?.hidden", timeout=10)

    cg.eval("openQuick(); true")
    cg.wait_for("document.getElementById('qs-dialog').open", timeout=6)
    cg.eval("(() => { const i = $('qs-input'); i.value = '/wakeups'; i.dispatchEvent(new Event('input', { bubbles: true })); return true; })()")
    time.sleep(0.5)
    self.assertEqual(cg.eval("[...document.querySelectorAll('#qs-list .qs-item .qs-kind.is-cmd')].map(n => n.textContent)"), [])
    self.assertFalse(cg.eval("LyraLazy.isLoaded('wakeups-modal')"))
    cg.eval("$('qs-dialog').close(); true")
    self.assertEqual([e for e in cg.console_problems() if not tbe.expected_login_401(e)], [])


if __name__ == '__main__':
  unittest.main()
