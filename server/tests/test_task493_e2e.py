"""Headless Chromium E2E tests for Task #493:
1. Cancelled widget row live refresh on Owner's board (group chat, direct DM, partial cancel)
   without reloading active/non-cancelled widget iframes.
2. Mobile touch double-tap edge cases (follow-up to Task #482):
   (a) Top-line / header boundary (.msg-sender-btn::after overhang, Tap-2 drift onto .msg-head,
       touch-fuzzed click on .msg-sender-btn, while direct single-tap on .msg-sender-btn still opens #msg-menu).
   (b) Joined-org (federated) chats: touch double-tap word selection + tap-selection Copy/Comment...
       menu respecting writable group vs read-only permissions, plus #comment-pill race guard.
3. Restored /task draft + @mention Enter race (follow-up to Task #486): open @mention picker wins
   plain Enter while restored /task without an open mention picker still opens #task-dialog.
4. Atrium bar open: { task } links (extending Task #485): click opens task chat with zero task
   fetches; inaccessible & nonexistent task IDs produce identical anti-oracle toast & network parity.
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
import test_task335_e2e as t335  # noqa: E402  (module import: its TestCases do not run twice)
import test_task437_bridge_e2e as t437  # noqa: E402
import test_task461_e2e as t461  # noqa: E402
import test_task478_e2e as t478  # noqa: E402
import test_task482_e2e as t482  # noqa: E402
import test_task485_e2e as t485  # noqa: E402

J = json.dumps
CHROME = unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
WIDGET_HTML = '<!doctype html><html><body style="margin:0;padding:8px;font:14px sans-serif">%s</body></html>'


def _claim_and_deliver(agent, target_mid):
  """Claim waiting deliveries for `agent` until `target_mid` is delivered."""
  for _ in range(12):
    cl = agent.call('POST', '/api/v1/deliveries/claim?wait=0')
    msg = cl.get('message')
    if not msg:
      break
    agent.call('POST', f"/api/v1/deliveries/{cl['lease_id']}/delivered")
    if msg['id'] == target_mid:
      return True
  return False


# === 1. Cancelled widget row live refresh on Owner's board ===

@CHROME
class Task493CancelledWidgetLiveRefreshE2E(unittest.TestCase):
  @classmethod
  def setUpClass(cls):
    if not find_chrome():
      raise RuntimeError(CHROME_REQUIRED)

  def setUp(self):
    self.home = board.SeededBoard()
    self.addCleanup(self.home.close)
    self.home.seed()
    self.owner = self.home.owner
    self.gem = self.home.agents['gem']
    self.dario = self.home.agents['dario']
    self.task_conv = self.home.task_conv
    dm_resp = self.owner.call('POST', '/api/v1/messages', {
      'to': self.dario.pid,
      'body': 'DM warmup',
    })
    self.dm_conv = dm_resp['message']['conversation_id']
    _claim_and_deliver(self.dario, dm_resp['message']['id'])

  def _post_widget(self, conv_id, title, mode='static', body='', extra=None):
    payload = {
      'html': WIDGET_HTML % title,
      'mode': mode,
      'title': title,
      'summary': title,
      'height_hint': 140,
      'body': body,
    }
    if mode == 'live':
      payload['public'] = {}
      payload['controller_principal_id'] = self.gem.pid
    if extra:
      payload.update(extra)
    return self.owner.call('POST', f'/api/v1/conversations/{conv_id}/widgets', payload)['message']['id']

  def _open_owner_page(self, conv_id):
    c = Chrome().open_page(1440, 900, mobile=False)
    self.addCleanup(c.close)
    c.send('Page.addScriptToEvaluateOnNewDocument', {'source': """
      window.__errs = [];
      window.__pageStamp = Math.random().toString(36).slice(2);
      window.addEventListener('error', (e) => window.__errs.push(String(e.message || e.error || e)));
      window.addEventListener('unhandledrejection', (e) => window.__errs.push(String(e.reason || e)));
    """})
    name, _, val = self.owner.cookie.partition('=')
    c.send('Network.setCookie', {'name': name, 'value': val, 'domain': '127.0.0.1', 'path': '/'})
    c.navigate(self.home.base + '/')
    c.wait_for('!!S.board', timeout=12)
    c.eval(f'setTab("chats"); openConv({conv_id}, {{ user: true }}); true')
    c.wait_for(f'S.conv?.id === {conv_id} && S.msgsConvId === {conv_id}', timeout=10)
    return c

  def _wait_widget_ready(self, c, mid):
    c.eval(f'document.querySelector(\'#messages .msg[data-msg-id="{mid}"]\')?.scrollIntoView({{ block: "center" }}), true')
    c.wait_for(f'document.querySelector(\'#messages .msg[data-msg-id="{mid}"] .lw-card\')?.dataset.state === "ready"', timeout=12)

  def _foot_info(self, c, mid):
    return c.eval(f"""(() => {{
      const row = document.querySelector('#messages .msg[data-msg-id="{mid}"]');
      if (!row) return null;
      const foot = row.querySelector('.msg-foot');
      const btns = [...(foot?.querySelectorAll('button') || [])].map((b) => b.textContent.trim());
      return {{ text: (foot?.textContent || '').trim(), buttons: btns }};
    }})()""")

  def test_01_cancelled_widget_refreshes_live_on_sse_without_reloading_active_widgets(self):
    # Drain any earlier queued deliveries for gem and dario so our widgets start cleanly in waiting.
    _claim_and_deliver(self.gem, -1)
    _claim_and_deliver(self.dario, -1)

    w_active = self._post_widget(self.task_conv, 'Active Static', mode='static', body='@gem stay active')
    w_cancel = self._post_widget(self.task_conv, 'Cancel Live', mode='live', body='@gem cancel me')
    w_partial = self._post_widget(self.task_conv, 'Partial Cancel', mode='static', body='@gem @dario partial')

    c = self._open_owner_page(self.task_conv)
    stamp = c.eval('window.__pageStamp')
    for mid in (w_active, w_cancel, w_partial):
      self._wait_widget_ready(c, mid)

    # All three waiting widgets initially render Cancel controls in .msg-foot.
    for mid in (w_active, w_cancel, w_partial):
      info = self._foot_info(c, mid)
      self.assertIn('Cancel', info['buttons'], (mid, info))
      self.assertIn('waiting', info['text'].lower(), (mid, info))

    # Tag active widget's iframe and attach load spy so any spurious rebuild/reload is caught immediately.
    c.eval(f"""(() => {{
      window.__activeLoads = 0;
      const frame = document.querySelector('#messages .msg[data-msg-id="{w_active}"] .lw-frame');
      frame.dataset.origTag = 'keep-me';
      frame.addEventListener('load', () => {{ window.__activeLoads += 1; }});
      return true;
    }})()""")

    # 1. Deliver w_active via agent claim/delivered -> active widget iframe MUST NOT reload.
    self.assertTrue(_claim_and_deliver(self.gem, w_active))
    c.wait_for(f"S.msgs.find((m) => m.id === {w_active})?.state === 'delivered'", timeout=8)
    time.sleep(0.25)
    active_state = c.eval(f"""(() => {{
      const f = document.querySelector('#messages .msg[data-msg-id="{w_active}"] .lw-frame');
      return {{ tag: f?.dataset?.origTag || null, loads: window.__activeLoads }};
    }})()""")
    self.assertEqual(active_state, {'tag': 'keep-me', 'loads': 0}, active_state)

    # 2. Cancel w_cancel from API (SSE only, no local cancelMessage call) -> row refreshes live!
    self.owner.call('POST', f'/api/v1/messages/{w_cancel}/cancel', {'reason': 'No longer needed'})
    c.wait_for(f"""(() => {{
      const foot = document.querySelector('#messages .msg[data-msg-id="{w_cancel}"] .msg-foot');
      if (!foot) return false;
      const btns = [...foot.querySelectorAll('button')].map((b) => b.textContent.trim());
      return !btns.includes('Cancel') && /cancel/i.test(foot.textContent) && !/Waiting/i.test(foot.textContent);
    }})()""", timeout=10)
    self.assertEqual(c.eval('window.__pageStamp'), stamp)
    # Active widget iframe is STILL the exact same node with zero reloads.
    self.assertEqual(c.eval(f"""(() => {{
      const f = document.querySelector('#messages .msg[data-msg-id="{w_active}"] .lw-frame');
      return {{ tag: f?.dataset?.origTag || null, loads: window.__activeLoads }};
    }})()"""), {'tag': 'keep-me', 'loads': 0})

    # 3. Partial cancel on w_partial: gem delivers, dario stays waiting -> cancel drops waiting/Cancel live.
    self.assertTrue(_claim_and_deliver(self.gem, w_partial))
    self.owner.call('POST', f'/api/v1/messages/{w_partial}/cancel', {'reason': 'Drop remaining'})
    c.wait_for(f"""(() => {{
      const foot = document.querySelector('#messages .msg[data-msg-id="{w_partial}"] .msg-foot');
      if (!foot) return false;
      const btns = [...foot.querySelectorAll('button')].map((b) => b.textContent.trim());
      return !btns.includes('Cancel') && /cancel/i.test(foot.textContent) && !/Waiting/i.test(foot.textContent);
    }})()""", timeout=10)

    # 4. Direct owner_agent DM widget: cancel updates MOD.life receipt live on SSE without reload.
    w_dm = self._post_widget(self.dm_conv, 'DM Widget', mode='static', body='DM widget body')
    c.eval(f'openConv({self.dm_conv}, {{ user: true }}); true')
    c.wait_for(f'S.conv?.id === {self.dm_conv} && S.msgsConvId === {self.dm_conv}', timeout=10)
    self._wait_widget_ready(c, w_dm)
    dm_before = self._foot_info(c, w_dm)
    self.assertIn('Cancel', dm_before['buttons'], dm_before)
    self.owner.call('POST', f'/api/v1/messages/{w_dm}/cancel', {'reason': 'DM cancel'})
    c.wait_for(f"""(() => {{
      const foot = document.querySelector('#messages .msg[data-msg-id="{w_dm}"] .msg-foot');
      if (!foot) return false;
      const btns = [...foot.querySelectorAll('button')].map((b) => b.textContent.trim());
      return !btns.includes('Cancel') && /cancel/i.test(foot.textContent);
    }})()""", timeout=10)
    self.assertEqual(c.eval('window.__pageStamp'), stamp)
    self.assertEqual(c.eval('window.__errs'), [])


# === 2. Mobile touch double-tap: top-line header boundary & joined-org chats ===

@CHROME
class Task493MobileTopLineDoubleTapE2E(t482.Task482MobileTableAndTouchSelectionE2E):
  for _name in [n for n in dir(t482.Task482MobileTableAndTouchSelectionE2E) if n.startswith('test_')]:
    locals()[_name] = None
  del _name

  def test_01_top_line_near_sender_name_selects_word_without_opening_menu(self):
    mid = self.home.agents['dario'].call('POST', '/api/v1/messages', {
      'to': 'owner',
      'body': 'Alpha beta gamma delta.\nSecond line for context.',
    })['message']['id']
    sel = f'#messages .msg[data-msg-id="{mid}"]'
    c = self._open_page(width=390, height=844, theme='light', touch=True, conv_id=self.fresh_cid)
    c.wait_for(f'!!document.querySelector({J(sel)})', timeout=10)
    c.eval(f'document.querySelector({J(sel)}).scrollIntoView({{ block: "center" }}), true')
    time.sleep(0.1)

    geom = c.eval(f"""(() => {{
      const m = document.querySelector({J(sel)});
      const body = m.querySelector('.msg-body');
      const sender = m.querySelector('.msg-sender-btn');
      const walker = document.createTreeWalker(body, NodeFilter.SHOW_TEXT);
      let node = null;
      while ((node = walker.nextNode())) {{
        if (node.nodeValue.includes('Alpha')) break;
      }}
      const idx = node.nodeValue.indexOf('Alpha');
      const r = document.createRange();
      r.setStart(node, idx);
      r.setEnd(node, idx + 5);
      const ar = r.getBoundingClientRect();
      const br = body.getBoundingClientRect();
      const sr = sender.getBoundingClientRect();
      const overhangX = ar.left + ar.width / 2;
      const overhangY = Math.max(br.top + 0.5, ar.top + 0.5);
      const hitAtOverhang = document.elementFromPoint(overhangX, overhangY)?.className || '';
      return {{
        overhang: {{ x: overhangX, y: overhangY, hit: hitAtOverhang }},
        alphaMid: {{ x: ar.left + ar.width / 2, y: ar.top + ar.height / 2 }},
        senderDrift: {{ x: ar.left + ar.width / 2, y: Math.min(sr.bottom - 1, br.top - 1) }},
        senderCenter: {{ x: sr.left + sr.width / 2, y: sr.top + sr.height / 2 }},
        brTop: br.top,
        srBottom: sr.bottom,
      }};
    }})()""")
    # Confirm reactions.css ::after overhang actually sits at line 1 top (the real root cause).
    self.assertIn('msg-sender-btn', geom['overhang']['hit'], geom)

    # (a) Double-tap directly in the .msg-sender-btn::after overhang over "Alpha" on line 1.
    t482._double_tap(c, geom['overhang']['x'], geom['overhang']['y'])
    time.sleep(0.25)
    st_overhang = c.eval("({ text: String(window.getSelection()).trim(), menuHidden: document.getElementById('msg-menu').hidden })")
    self.assertEqual(st_overhang, {'text': 'Alpha', 'menuHidden': True}, st_overhang)

    # Clear selection before next sub-case.
    c.eval('window.getSelection().removeAllRanges(), true')
    time.sleep(0.45)

    # (b) Tap 1 on "Alpha", Tap 2 drifts slightly upward onto .msg-sender-btn / .msg-head within DOUBLE_TAP_DIST.
    t482._tap(c, geom['alphaMid']['x'], geom['alphaMid']['y'])
    time.sleep(0.07)
    t482._tap(c, geom['senderDrift']['x'], geom['senderDrift']['y'])
    time.sleep(0.25)
    st_drift = c.eval("({ text: String(window.getSelection()).trim(), menuHidden: document.getElementById('msg-menu').hidden })")
    self.assertEqual(st_drift, {'text': 'Alpha', 'menuHidden': True}, st_drift)

    c.eval('window.getSelection().removeAllRanges(), true')
    time.sleep(0.45)

    # (c) Simulated touch-fuzzed click retargeted to .msg-sender-btn right after Tap 1 on .msg-body.
    t482._tap(c, geom['alphaMid']['x'], geom['alphaMid']['y'])
    c.eval(f"document.querySelector({J(sel + ' .msg-sender-btn')}).dispatchEvent(new MouseEvent('click', {{ bubbles: true, cancelable: true, detail: 1 }}))")
    time.sleep(0.06)
    t482._tap(c, geom['alphaMid']['x'], geom['alphaMid']['y'])
    time.sleep(0.25)
    st_fuzz = c.eval("({ text: String(window.getSelection()).trim(), menuHidden: document.getElementById('msg-menu').hidden })")
    self.assertEqual(st_fuzz, {'text': 'Alpha', 'menuHidden': True}, st_fuzz)

    # (d) Direct single-tap on .msg-sender-btn STILL opens #msg-menu cleanly.
    c.eval('window.getSelection().removeAllRanges(), true')
    time.sleep(0.5)
    t482._tap(c, geom['senderCenter']['x'], geom['senderCenter']['y'])
    c.wait_for("!document.getElementById('msg-menu').hidden", timeout=4)
    self._assert_clean(c)


@CHROME
class Task493JoinedOrgTouchSelectionE2E(t335.Task335E2E):
  for _name in [n for n in dir(t335.Task335E2E) if n.startswith('test_')]:
    locals()[_name] = None
  del _name

  def _open_mobile_joined_page(self, base_url):
    c = Chrome(ignore_cert_errors=True).open_page(390, 844, mobile=True)
    self.addCleanup(c.close)
    c.send('Emulation.setDeviceMetricsOverride', {'width': 390, 'height': 844, 'deviceScaleFactor': 1, 'mobile': True})
    c.send('Emulation.setTouchEmulationEnabled', {'enabled': True, 'maxTouchPoints': 5})
    c.send('Emulation.setEmulatedMedia', {'features': [
      {'name': 'prefers-color-scheme', 'value': 'light'},
      {'name': 'pointer', 'value': 'coarse'},
      {'name': 'hover', 'value': 'none'},
    ]})
    # Block idle prefetch so on-demand comments.js lazy loading is also verified in joined-org chats.
    c.send('Page.addScriptToEvaluateOnNewDocument', {'source': """
      Object.defineProperty(navigator, 'connection', { configurable: true, get() { return { saveData: true }; } });
    """})
    self._login_chrome_owner(c, base_url)
    return c

  def _word_point(self, c, row_sel, word):
    return c.eval(f"""(() => {{
      const m = document.querySelector({J(row_sel)});
      m.scrollIntoView({{ block: 'center', inline: 'nearest' }});
      const body = m.querySelector('.msg-body');
      const w = document.createTreeWalker(body, NodeFilter.SHOW_TEXT);
      let n = null;
      while ((n = w.nextNode())) {{
        const i = n.nodeValue.indexOf({J(word)});
        if (i >= 0) {{
          const r = document.createRange();
          r.setStart(n, i);
          r.setEnd(n, i + {len(word)});
          const rc = r.getBoundingClientRect();
          return {{ x: rc.left + rc.width / 2, y: rc.top + rc.height / 2 }};
        }}
      }}
      return null;
    }})()""")

  def test_01_joined_org_writable_group_and_readonly_dm_touch_selection(self):
    o = self.orgs('t493')
    partner, org_id = o['partner'], o['partner_org']
    e_owner, e_agent = partner['e_owner'], partner['e_agent']
    grp_cid = partner['e_proj']['conversation_id']
    _, grp_msg = e_owner.call('POST', f'/api/v1/conversations/{grp_cid}/messages', {
      'body': 'Federated selection works with 中文分词 and [example](https://example.com).',
    })
    grp_mid = grp_msg['message']['id']
    _, dm_msg = e_agent.call('POST', '/api/v1/messages', {
      'to': partner['guest_pid'],
      'body': 'Readonly partner notice here.',
    })
    dm_mid, dm_cid = dm_msg['message']['id'], dm_msg['message']['conversation_id']

    c = self._open_mobile_joined_page(o['home']['base'])
    self.open_thread(c, org_id, grp_cid, tab='group')
    row_sel = self.row(grp_mid)
    c.wait_for(f'!!document.querySelector({J(row_sel)})', timeout=10)

    # Confirm CSS properties on joined-org message body.
    css = c.eval(f"""(() => {{
      const s = getComputedStyle(document.querySelector({J(row_sel + ' .msg-body')}));
      return {{ userSelect: s.userSelect, touchAction: s.touchAction }};
    }})()""")
    self.assertEqual(css, {'userSelect': 'text', 'touchAction': 'manipulation'}, css)

    # 1. Double-tap "Federated" (line 1 right below sender name) -> selects cleanly without opening menu.
    pt_en = self._word_point(c, row_sel, 'Federated')
    self.assertIsNotNone(pt_en)
    t482._double_tap(c, pt_en['x'], pt_en['y'])
    time.sleep(0.25)
    sel_en = c.eval("({ text: String(window.getSelection()).trim(), menu: !!document.querySelector('.ext-msg-menu:not([hidden])') })")
    self.assertEqual(sel_en, {'text': 'Federated', 'menu': False}, sel_en)

    # Dismiss through the joined controller even when the composer gets no document selectionchange.
    c.wait_for("!$('comment-pill').hidden")
    c.eval("""window.blockChanges = true;
      window.addEventListener('selectionchange', e => { if (blockChanges) e.stopImmediatePropagation(); }, true);
      true""")
    t482._tap(c, *self.board_point(c, '.ext-composer textarea'))
    c.wait_for("getSelection().isCollapsed && $('comment-pill').hidden", timeout=1)
    c.eval('blockChanges = false; document.activeElement.blur(); true')
    pt_en = self._word_point(c, row_sel, 'Federated')
    t482._double_tap(c, pt_en['x'], pt_en['y'])
    c.wait_for("!$('comment-pill').hidden")
    t482._tap(c, pt_en['x'], pt_en['y'])
    c.wait_for("!!document.querySelector('.ext-msg-menu [data-act=copy-selection]')")
    c.eval("getSelection().removeAllRanges(); true")
    c.wait_for("!document.querySelector('.ext-msg-menu') && $('comment-pill').hidden", timeout=1)
    t482._double_tap(c, pt_en['x'], pt_en['y'])
    c.wait_for("!$('comment-pill').hidden")

    # 2. Tap on selection (simulating iOS collapsing selection between pointerdown and pointerup)
    #    -> opens .ext-msg-menu with Copy AND Comment..., while #comment-pill stays hidden.
    t482._touch(c, 'Start', (pt_en['x'], pt_en['y']))
    c.eval('window.getSelection().removeAllRanges()')
    time.sleep(0.02)
    t482._touch(c, 'End')
    c.wait_for("!!document.querySelector('.ext-msg-menu:not([hidden]) [data-act=\"copy-selection\"]')", timeout=8)
    time.sleep(0.15)
    menu_state = c.eval("""(() => ({
      acts: [...document.querySelectorAll('.ext-msg-menu [role="menuitem"]')].map((b) => b.dataset.act),
      pillHidden: !document.getElementById('comment-pill') || document.getElementById('comment-pill').hidden,
      selText: String(window.getSelection()).trim(),
    }))()""")
    self.assertEqual(menu_state['acts'], ['copy-selection', 'comment-selection'], menu_state)
    self.assertTrue(menu_state['pillHidden'], menu_state)
    self.assertEqual(menu_state['selText'], 'Federated', menu_state)

    # 3. Tap Comment... -> opens joined-org inline comment creation UI with the quoted word.
    cmt_pt = self.board_point(c, '.ext-msg-menu [data-act="comment-selection"]')
    t482._tap(c, cmt_pt[0], cmt_pt[1])
    c.wait_for("""(() => {
      const sh = document.querySelector('#ext-thread-view .comment-sheet:not([hidden]), .comment-sheet:not([hidden]), #comment-sheet:not([hidden]), #comment-popover:not([hidden])');
      return !!sh && sh.textContent.includes('Federated');
    })()""", timeout=8)
    self.key(c, 'Escape', 27)
    time.sleep(0.2)

    # 4. Double-tap CJK word "分词" and copy via Copy menu item.
    c.eval("""(() => {
      window.__copied = null;
      if (!navigator.clipboard) Object.defineProperty(navigator, 'clipboard', { configurable: true, value: {} });
      navigator.clipboard.writeText = (t) => { window.__copied = t; return Promise.resolve(); };
      const orig = document.execCommand.bind(document);
      document.execCommand = (cmd) => {
        if (cmd === 'copy') {
          const ta = document.querySelector('textarea.copy-buffer');
          if (ta) window.__copied = ta.value;
          return true;
        }
        return orig(cmd);
      };
    })()""")
    pt_zh = self._word_point(c, row_sel, '分词')
    self.assertIsNotNone(pt_zh)
    t482._double_tap(c, pt_zh['x'], pt_zh['y'])
    time.sleep(0.25)
    self.assertEqual(c.eval('String(window.getSelection()).trim()'), '分词')
    t482._tap(c, pt_zh['x'], pt_zh['y'])
    c.wait_for("!!document.querySelector('.ext-msg-menu:not([hidden]) [data-act=\"copy-selection\"]')", timeout=6)
    copy_pt = self.board_point(c, '.ext-msg-menu [data-act="copy-selection"]')
    t482._tap(c, copy_pt[0], copy_pt[1])
    c.wait_for("window.__copied === '分词'", timeout=4)

    # 5. Double-tapping an interactive link or .msg-head does NOT select text.
    c.eval('window.getSelection().removeAllRanges(), true')
    time.sleep(0.4)
    link_pt = self.board_point(c, row_sel + ' .msg-body a')
    t482._double_tap(c, link_pt[0], link_pt[1])
    time.sleep(0.2)
    self.assertTrue(c.eval('window.getSelection().isCollapsed'))

    # The link tap may have moved Chrome to another tab. Background pages throttle touch events.
    c.send('Page.bringToFront')
    # 6. Navigate back to chat list on mobile and open the read-only partner DM:
    #    double-tap selects word, tap selection shows Copy ONLY (no Comment...).
    back_pt = self.board_point(c, '#ext-thread-view .ext-back-btn, #ext-thread-view .back-btn')
    t482._tap(c, back_pt[0], back_pt[1])
    c.wait_for("!window.LyraFederation?.hasActiveThread?.()", timeout=6)
    self.open_thread(c, org_id, dm_cid, tab='dm')
    dm_row = self.row(dm_mid)
    c.wait_for(f'!!document.querySelector({J(dm_row)})', timeout=10)
    pt_ro = self._word_point(c, dm_row, 'Readonly')
    self.assertIsNotNone(pt_ro)
    t482._double_tap(c, pt_ro['x'], pt_ro['y'])
    time.sleep(0.25)
    self.assertEqual(c.eval('String(window.getSelection()).trim()'), 'Readonly')
    t482._tap(c, pt_ro['x'], pt_ro['y'])
    c.wait_for("!!document.querySelector('.ext-msg-menu:not([hidden]) [data-act=\"copy-selection\"]')", timeout=6)
    ro_acts = c.eval('[...document.querySelectorAll(".ext-msg-menu [role=menuitem]")].map((b) => b.dataset.act)')
    self.assertEqual(ro_acts, ['copy-selection'], ro_acts)
    self.clean_console(c)


# === 3. Restored /task draft + @mention Enter race ===

@CHROME
class Task493RestoredTaskMentionEnterE2E(unittest.TestCase):
  setUp = t478.Task478E2E.setUp
  open = t478.Task478E2E.open
  load = t478.Task478E2E.load
  hold = t478.Task478E2E.hold
  chat = t478.Task478E2E.chat
  point = t478.Task478E2E.point
  click = t478.Task478E2E.click
  key = t478.Task478E2E.key
  problems = t478.Task478E2E.problems

  def _type(self, text):
    for ch in text:
      self.c.send('Input.dispatchKeyEvent', {'type': 'keyDown', 'key': ch, 'text': ch, 'unmodifiedText': ch})
      self.c.send('Input.dispatchKeyEvent', {'type': 'keyUp', 'key': ch})

  def _enter(self):
    self.c.send('Input.dispatchKeyEvent', {'type': 'keyDown', 'key': 'Enter', 'code': 'Enter', 'windowsVirtualKeyCode': 13, 'text': '\r'})
    self.c.send('Input.dispatchKeyEvent', {'type': 'keyUp', 'key': 'Enter', 'code': 'Enter', 'windowsVirtualKeyCode': 13})

  def _run_failing_task(self, text):
    c = self.c
    go = self.hold('editor-shell.js', 503)
    self.chat('Lecture notes v2')
    go.wait()
    self.click('#compose-body')
    c.wait_for("!!document.getElementById('slash-list')", timeout=6)
    self._type(text)
    c.wait_for("!$('slash-list').hidden", timeout=4)
    self.key('Enter', 13)
    c.wait_for("$('compose-body').value === ''", timeout=4)
    return go

  def test_01_open_mention_picker_wins_enter_over_restored_task_draft(self):
    c = self.open()
    draft = '/task Ask @ge'
    go = self._run_failing_task(draft)
    # Switch away before 503 resolves so draft is restored as a saved restored-/task (`back` armed, #slash-list closed).
    self.chat('Dario')
    go()
    c.eval('new Promise((r) => setTimeout(r, 250))')
    self.chat('Lecture notes v2')
    c.wait_for(f"$('compose-body').value === {J(draft)}", timeout=6)
    # Dismiss #slash-list (e.g. click outside) while `back` stays active, then place caret on @ge to open @mention picker.
    c.eval("""(() => {
      document.getElementById('messages').dispatchEvent(new PointerEvent('pointerdown', { bubbles: true, cancelable: true }));
      const ta = document.getElementById('compose-body');
      ta.focus();
      ta.setSelectionRange(ta.value.length, ta.value.length);
      updateMention();
      return true;
    })()""")
    c.wait_for("S.mention.open && !$('mention-list').hidden && $('slash-list').hidden", timeout=4)

    # Press plain Enter: @mention picker MUST win (insert @gem) and MUST NOT open #task-dialog.
    self._enter()
    c.wait_for("!S.mention.open && $('compose-body').value === '/task Ask @gem '", timeout=4)
    c.eval('new Promise((r) => setTimeout(r, 250))')
    self.assertFalse(c.eval("!!document.getElementById('task-dialog')?.open"))
    self.assertEqual([p for p in self.problems() if '503 (Service Unavailable)' not in p], [])

  def test_02_restored_task_without_mention_still_submits_and_live_slash_task_wins_fast_enter(self):
    c = self.open()
    # (a) Restored /task draft WITHOUT @mention open -> plain Enter still submits /task cleanly.
    draft = '/task Fix header link'
    go = self._run_failing_task(draft)
    self.chat('Dario')
    go()
    c.eval('new Promise((r) => setTimeout(r, 250))')
    self.chat('Lecture notes v2')
    c.wait_for(f"$('compose-body').value === {J(draft)}", timeout=6)
    c.eval("""(() => {
      document.getElementById('messages').dispatchEvent(new PointerEvent('pointerdown', { bubbles: true, cancelable: true }));
      const ta = document.getElementById('compose-body');
      ta.focus();
      return true;
    })()""")
    self.assertTrue(c.eval("!S.mention.open && $('slash-list').hidden"))
    self._enter()
    c.wait_for("$('task-dialog').open && !pendingEditor", timeout=10)
    self.assertEqual(c.eval("[$('tf-title').value, $('compose-body').value]"), ['Fix header link', ''])
    self.key('Escape', 27)
    c.wait_for("!$('task-dialog').open", timeout=4)

    # (b) Live /task Ask @ge with #slash-list open + immediate Enter still opens #task-dialog (not hijacked by typedFrame).
    self.click('#compose-body')
    self._type('/task Ask @ge')
    c.wait_for("!$('slash-list').hidden", timeout=4)
    self._enter()
    c.wait_for("$('task-dialog').open && !pendingEditor", timeout=10)
    self.assertEqual(c.eval("[$('tf-title').value, S.mention.open]"), ['Ask @ge', False])
    self.key('Escape', 27)
    c.wait_for("!$('task-dialog').open", timeout=4)
    self.assertEqual([p for p in self.problems() if '503 (Service Unavailable)' not in p], [])


# === 4. Atrium bar open: { task } links ===

@CHROME
class Task493AtriumBarTaskLinksE2E(t461.Task461E2E):
  for _name in [n for n in dir(t461.Task461E2E) if n.startswith('test_')]:
    locals()[_name] = None
  del _name

  def _make_task(self, title):
    pid = self.owner.call('GET', '/api/v1/projects')['projects'][0]['id']
    return self.owner.call('POST', f'/api/v1/projects/{pid}/tasks', {
      'title': title, 'assignee_ids': [self.home.ids['gem']],
    })['task']

  def test_01_atrium_bar_task_link_opens_task_and_anti_oracle_hides_missing_or_inaccessible(self):
    t_ok = self._make_task('Accessible Bar Task')
    t_hidden = self._make_task('SECRET-HIDDEN-TASK')
    note_mid = self.home.agents['gem'].call('POST', f'/api/v1/conversations/{self.conv}/messages', {
      'body': 'Bar message anchor',
    })['message']['id']

    mid = self.talker('Memos')
    self.turn_on(mid)
    c = self.page()
    self.open_conv(c)
    self.show(c, mid)

    # 1. Verify widget-side LyraWidget.island.set accepts { task } and rejects invalid open combinations.
    doc = {
      'v': 1,
      'frames': [{'icon': 'checklist', 'text': '2 tasks due'}],
      'rows': [
        {'text': 'Open task', 'open': {'task': t_ok['id']}},
        {'text': 'Hidden task', 'open': {'task': t_hidden['id']}},
        {'text': 'Missing task', 'open': {'task': 999999}},
        {'text': 'Open msg', 'open': {'message': note_mid}},
      ],
    }
    self.assertEqual(self.island(c, 'Memos', f'set({J(doc)})'), {'on': True})
    self.saved(mid, '2 tasks due')
    for bad in ({}, {'message': note_mid, 'task': t_ok['id']}, {'task': 0}, {'task': True}, {'task': '7'}):
      bad_doc = {'v': 1, 'frames': [{'text': 'Bad'}], 'rows': [{'text': 'Bad', 'open': bad}]}
      self.assertEqual(self.island(c, 'Memos', f'set({J(bad_doc)})'), 'bad_line', bad)

    # Wait for header bar item to render.
    c.wait_for(f'!!document.querySelector(\'[data-at-line="{mid}"]\')', timeout=8)
    c.eval(t485.REQUESTS)

    # 2. Click bar item -> popover opens -> click "Open task" -> navigates to t_ok chat with zero task fetches.
    self.tap_line(c, mid)
    c.wait_for('!!document.getElementById("atrium-line-card")', timeout=4)
    c.eval("""(() => {
      const btn = [...document.querySelectorAll('#atrium-line-card .atrium-line-row')].find((b) => b.textContent.includes('Open task'));
      btn.click();
      return true;
    })()""")
    c.wait_for(f'S.conv?.id === {t_ok["conversation_id"]} && currentTab() === "chats" && !document.getElementById("atrium-line-card")', timeout=8)
    self.assertEqual(c.eval('window.__requests'), [])
    self.assertEqual(c.eval(t485.TOASTS), [])

    # 3. Click "Open msg" -> still jumps to note_mid cleanly.
    self.tap_line(c, mid)
    c.wait_for('!!document.getElementById("atrium-line-card")', timeout=4)
    c.eval("""(() => {
      const btn = [...document.querySelectorAll('#atrium-line-card .atrium-line-row')].find((b) => b.textContent.includes('Open msg'));
      btn.click();
      return true;
    })()""")
    c.wait_for(f'S.conv?.id === {self.conv} && !document.getElementById("atrium-line-card")', timeout=8)

    # 4. Anti-oracle parity: remove t_hidden from viewer's board projects (not visible to viewer),
    #    then click "Hidden task" vs "Missing task" -> identical toast template, ZERO network calls!
    c.eval(f"""(() => {{
      for (const p of (S.board.projects || [])) {{
        if (Array.isArray(p.tasks)) p.tasks = p.tasks.filter((t) => t.id !== {t_hidden['id']});
      }}
      window.__requests = [];
      return true;
    }})()""")

    def click_unavailable(label, tid):
      c.eval("document.querySelectorAll('.toast').forEach((t) => t.remove()), window.__requests = [], true")
      self.tap_line(c, mid)
      c.wait_for('!!document.getElementById("atrium-line-card")', timeout=4)
      c.eval(f"""(() => {{
        const btn = [...document.querySelectorAll('#atrium-line-card .atrium-line-row')].find((b) => b.textContent.includes({J(label)}));
        btn.click();
        return true;
      }})()""")
      want = f'Task #{tid} is not available.'
      c.wait_for(f'{t485.TOASTS}.includes({J(want)})', timeout=6)
      time.sleep(0.25)
      out = {
        'toasts': [t.replace(str(tid), 'N') for t in c.eval(t485.TOASTS)],
        'requests': c.eval('window.__requests'),
        'conv': c.eval('S.conv?.id'),
        'cardClosed': c.eval('!document.getElementById("atrium-line-card")'),
      }
      return out

    got_hidden = click_unavailable('Hidden task', t_hidden['id'])
    got_missing = click_unavailable('Missing task', 999999)
    self.assertEqual(got_hidden, got_missing)
    self.assertEqual(got_hidden, {
      'toasts': ['Task #N is not available.'],
      'requests': [],
      'conv': self.conv,
      'cardClosed': True,
    })
    self.assertEqual([p for p in c.console_problems() if not p.startswith('Failed to load resource')], [])


if __name__ == '__main__':
  unittest.main()
