"""Task #567 Wave A: full real-server + real-Chrome E2E tests for consent gating,
floating widget window geometry (1440x900, 1024x800, magnified Stop reachability, 390x844 phone),
allowlisted board/widget shortcuts (preserving c6bb8a4a causal isolation), and revision-checked
.md-q question-card staging (CAS, attribution, trusted Undo, Owner focus & Submit/Defer/Withdraw immunity).
"""
import json
import os
import time
import unittest

import test_task351_e2e as frames
import test_task561_e2e as e2e
import test_task561_page_e2e as page
from lyra_server import screen


KEY_DECK = """<!doctype html><meta charset="utf-8"><title>KeyDeck</title><style>
body{margin:0;padding:18px;font:16px system-ui;background:#faf8f4;color:#222}
#pager{font-size:20px;font-weight:700}
</style>
<div id="pager" data-page="1" data-last="" data-act="none">Slide 1</div>
<script>
let pg = 1;
const el = document.getElementById('pager');
document.addEventListener('keydown', (ev) => {
  el.dataset.last = ev.key + '|' + ev.code + '|' + String(ev.shiftKey);
  if (ev.key === 'd' && !ev.shiftKey && !ev.ctrlKey && !ev.metaKey && !ev.altKey) {
    pg = Math.min(5, pg + 1);
    el.dataset.page = String(pg);
    el.textContent = 'Slide ' + pg;
  } else if (ev.key === 'a' && !ev.shiftKey && !ev.ctrlKey && !ev.metaKey && !ev.altKey) {
    pg = Math.max(1, pg - 1);
    el.dataset.page = String(pg);
    el.textContent = 'Slide ' + pg;
  } else if (ev.key === ' ') {
    el.dataset.act = 'tried';
    LyraWidget.act('boom', { x: 1 }).then(
      () => { el.dataset.act = 'ALLOWED'; },
      (err) => { el.dataset.act = 'BLOCKED:' + (err && err.code || err && err.message || 'err'); }
    );
  }
});
</script>"""

STOP_HIT = """(() => {
  const s = document.querySelector('#screen-capsule .sc-stop');
  if (!s) return false;
  const r = s.getBoundingClientRect();
  if (r.width < 10 || r.height < 10) return false;
  if (r.top < 0 || r.left < 0 || r.bottom > innerHeight || r.right > innerWidth) return false;
  const hit = document.elementFromPoint((r.left + r.right) / 2, (r.top + r.bottom) / 2);
  return !!hit && (s.contains(hit) || document.getElementById('screen-capsule').contains(hit));
})()"""


class WaveABase(e2e.OneGrant):
  pass


for _name in [k for k in dir(e2e.OneGrant) if k.startswith('test_')]:
  setattr(WaveABase, _name, None)


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 for Chrome')
class WaveAE2E(WaveABase):
  press = page.LivePage.press

  def post_widget(self, html=KEY_DECK, title='KeyDeck'):
    return self.api(self.author, 'POST', self.chat + '/widgets',
                    {'html': html, 'mode': 'live', 'title': title, 'summary': title, 'height_hint': 280}, 201)['message']['id']

  def post_question_card(self):
    spec = {
      'title': 'Choose a meeting plan',
      'can_answer': 'owner',
      'questions': [
        {'id': 'day', 'label': 'Preferred day', 'type': 'choice', 'options': ['Tuesday', 'Thursday', 'Friday']},
        {'id': 'topics', 'label': 'Topics to cover', 'type': 'multi', 'options': ['Roadmap', 'Budget', 'Design']},
        {'id': 'detail', 'label': 'Extra detail', 'type': 'text'},
      ],
    }
    body = 'Please review:\n\n```lyra-questions\n' + json.dumps(spec) + '\n```'
    return self.api(self.author, 'POST', self.chat + '/messages', {'body': body})['message']['id']

  def in_frame(self, c, title, expr):
    return frames.Task351E2E.frame_eval(self, c, title, expr)

  def resize_viewport(self, c, w, h):
    c.send('Emulation.setDeviceMetricsOverride', {'width': w, 'height': h, 'deviceScaleFactor': 1, 'mobile': False})
    c.wait_for(f'innerWidth === {w} && innerHeight === {h}', timeout=5)

  def call_tool(self, action, **args):
    # Respect the real 1-second server spacing between control operations.
    time.sleep(1.05)
    return self.tool(action, **args)

  def open_floating_frame(self, c, mid):
    r = self.call_tool('run', run_id=f'open_{mid}_{int(time.time()*1000)}', steps=[
      {'op': 'go', 'target': {'kind': 'widget', 'message_id': mid, 'state': 'open'}},
      {'op': 'look'},
    ])
    self.assertEqual(r['status'], 'ok', r)
    self.wait(c, f'!!q(\'.lw-card.is-floating[data-widget-mid="{mid}"]\')?._lw?.ready', 8)
    frame = r['scene'].get('frame')
    self.assertIsInstance(frame, dict, r)
    return screen.scene.binding(frame)

  def test_01_consent_gate_and_window_geometry_desktop_and_magnified(self):
    mid = self.post_widget()
    c = self.page()
    # 1. Pre-upgrade grant (without interaction_version) must fail closed with consent_required.
    self.wait(c, '!!sessionStorage.getItem("lyra.screen.tab")')
    tab_id = c.eval('sessionStorage.getItem("lyra.screen.tab")')
    self.api(self.own, 'POST', 'screen/start', {'tab_id': tab_id, 'agent_id': self.author.pid, 'mode': 'unified', 'duration_sec': 1800})
    self.wait(c, e2e.LIVE)
    time.sleep(e2e.REST)
    pre_disc = self.tool('discover')
    self.assertEqual(pre_disc['window']['interaction_version'], 0)
    for op in ('window', 'key', 'question_draft'):
      self.assertEqual(pre_disc['operations'][op]['blocked_reason'], 'consent_required')
    self.assertEqual(self.tool('key', target='board', key='H')['status'], 'consent_required')
    # Stop pre-upgrade grant, then grant fresh consent through the updated Allow card.
    c.eval('tap("#screen-capsule .sc-stop")')
    self.until(lambda: self.app.screen.active is None)
    self.assertEqual(self.tool('ask', reason='Arrange the live deck')['status'], 'pending')
    self.wait(c, 'q("#screen-capsule")?.classList.contains("is-asked")')
    time.sleep(.25)
    c.eval('tap(".sc-who")')
    self.wait(c, '!!q("#screen-details .sc-scope")')
    scope_text = c.eval('q("#screen-details .sc-scope").textContent')
    for phrase in ('see this window, also as a picture', 'move windows', 'interact with open widgets',
                   'Cannot see private chats', 'Only you can send.', 'Only you can submit answers, defer or withdraw a card.'):
      self.assertIn(phrase, scope_text)
    time.sleep(.7)
    c.eval('tap(".sc-yes")')
    self.wait(c, e2e.LIVE)
    time.sleep(e2e.REST)
    disc = self.tool('discover')
    self.assertEqual(disc['window']['interaction_version'], 1)
    for op in ('window', 'key', 'question_draft'):
      self.assertTrue(disc['operations'][op]['usable_now'], (op, disc['operations'][op]))

    # 2. Floating window move/resize/center/maximize/restore at 1440x900 and 1024x800.
    frame = self.open_floating_frame(c, mid)
    for vw, vh in ((1440, 900), (1024, 800)):
      with self.subTest(viewport=(vw, vh)):
        self.resize_viewport(c, vw, vh)
        time.sleep(.2)
        run = self.call_tool('run', run_id=f'geom_{vw}', steps=[
          {'op': 'window', 'widget': frame, 'verb': 'move', 'rect': [0.05, 0.0, 0.4, 0.4]},
          {'op': 'window', 'widget': frame, 'verb': 'resize', 'rect': [0.1, 0.02, 0.45, 0.42]},
          {'op': 'window', 'widget': frame, 'verb': 'center'},
          {'op': 'window', 'widget': frame, 'verb': 'maximize'},
          {'op': 'window', 'widget': frame, 'verb': 'restore'},
        ])
        self.assertEqual(run['status'], 'ok', run)
        states = [s['state'] for s in run['results']]
        self.assertEqual(states, ['floating', 'floating', 'floating', 'maximized', 'floating'], run['results'])
        for step in run['results']:
          r = step['rect']
          self.assertEqual(len(r), 4)
          self.assertTrue(0 <= r[0] <= 1 and 0 <= r[1] <= 1 and r[2] > 0 and r[3] > 0)
        # Top edge must stay strictly below topbar/capsule and Stop must stay clickable.
        self.assertTrue(c.eval(STOP_HIT))
        card_top = c.eval(f'q(\'.lw-card.is-floating[data-widget-mid="{mid}"]\').getBoundingClientRect().top')
        bar_bot = c.eval('q("#main > .topbar").getBoundingClientRect().bottom')
        self.assertGreaterEqual(card_top, bar_bot - 1)

    # 3. Magnified board (>1.25x): Stop must remain reachable after move/resize, and Stop ends the lease.
    self.resize_viewport(c, 1440, 900)
    mac = c.eval('IS_MAC')
    for _ in range(5):
      c.send('Input.dispatchMouseEvent', {
        'type': 'mouseWheel', 'x': 60, 'y': 140, 'deltaX': 0, 'deltaY': -50, 'modifiers': 4 if mac else 1,
      })
      time.sleep(.1)
    c.wait_for('(S.zoomScale || 1) > 1.25', timeout=5)
    time.sleep(e2e.REST)
    mag_run = self.call_tool('run', run_id='mag_geom', steps=[
      {'op': 'window', 'widget': frame, 'verb': 'move', 'rect': [0.2, 0.0, 0.4, 0.4]},
      {'op': 'window', 'widget': frame, 'verb': 'resize', 'rect': [0.1, 0.0, 0.5, 0.5]},
    ])
    self.assertEqual(mag_run['status'], 'ok', mag_run)
    self.assertTrue(c.eval(STOP_HIT), c.eval('[S.zoomScale, q("#screen-capsule")?.getBoundingClientRect().toJSON(), q(".lw-card.is-floating")?.getBoundingClientRect().toJSON()]'))
    self.press(c, '#screen-capsule .sc-stop')
    self.until(lambda: self.app.screen.active is None)
    self.wait(c, '!q("#screen-capsule")')
    self.calm(c)

  def test_02_allowlisted_board_and_widget_shortcuts_and_c6bb8a4a(self):
    mid = self.post_widget()
    c = self.page()
    self.allow(c)
    time.sleep(e2e.REST)

    # 1. Board shortcuts H, W+Escape, C+Escape, and F (private search fails closed to subsequent agent keys).
    before_collapsed = c.eval('!!S.view.sidebarCollapsed')
    r = self.call_tool('run', run_id='board_keys', steps=[
      {'op': 'key', 'target': 'board', 'key': 'H'},
      {'op': 'key', 'target': 'board', 'key': 'H'},
      {'op': 'key', 'target': 'board', 'key': 'W'},
      {'op': 'key', 'target': 'board', 'key': 'Escape'},
      {'op': 'key', 'target': 'board', 'key': 'C'},
      {'op': 'key', 'target': 'board', 'key': 'Escape'},
    ])
    self.assertEqual(r['status'], 'ok', r)
    self.assertEqual(c.eval('!!S.view.sidebarCollapsed'), before_collapsed)
    self.assertFalse(c.eval('!!q("dialog.calendar[open]")'))
    # Verify H individually flips state, C opens Calendar, Escape closes it, and F opens private thread search.
    self.assertEqual(self.call_tool('key', target='board', key='H')['status'], 'ok')
    self.assertEqual(c.eval('!!S.view.sidebarCollapsed'), not before_collapsed)
    self.assertEqual(self.call_tool('key', target='board', key='H')['status'], 'ok')
    self.assertEqual(self.call_tool('key', target='board', key='C')['status'], 'ok')
    self.wait(c, '!!q("dialog.calendar[open]")')
    self.assertEqual(self.call_tool('key', target='board', key='Escape')['status'], 'ok')
    self.wait(c, '!q("dialog.calendar[open]")')
    self.assertEqual(self.call_tool('key', target='board', key='F')['status'], 'ok')
    self.wait(c, '!!S.ts.open && !q("#thread-search").hidden')
    # Private search fails closed to subsequent agent keys; Owner closes it cleanly.
    self.assertEqual(self.call_tool('key', target='board', key='Escape')['blocked_reason'], 'unavailable')
    c.eval('closeThreadSearch(false, true); true')
    self.wait(c, '!S.ts.open')

    # 2. Owner-floated widget is seen by look() and accepts allowlisted widget keys D, A, Space (c6bb8a4a intact).
    c.eval(f'floatWidgetById({mid}); true')
    self.wait(c, f'!!q(\'.lw-card.is-floating[data-widget-mid="{mid}"]\')?._lw?.ready', 8)
    time.sleep(e2e.REST)
    looked = self.tool('look')
    self.assertEqual(looked['at'], 'widget', looked)
    frame = screen.scene.binding(looked['frame'])
    before_msgs = self.app.db.one('SELECT count(*) FROM messages')[0]
    wrun = self.call_tool('run', run_id='widget_keys', steps=[
      {'op': 'key', 'target': 'widget', 'widget': frame, 'key': 'D'},
      {'op': 'key', 'target': 'widget', 'widget': frame, 'key': 'D'},
      {'op': 'key', 'target': 'widget', 'widget': frame, 'key': 'A'},
      {'op': 'key', 'target': 'widget', 'widget': frame, 'key': 'Space'},
    ])
    self.assertEqual(wrun['status'], 'ok', wrun)
    self.assertEqual(self.in_frame(c, 'KeyDeck', 'document.getElementById("pager").dataset.page'), '2')
    act_state = self.in_frame(c, 'KeyDeck', 'document.getElementById("pager").dataset.act')
    self.assertEqual(act_state, 'BLOCKED:no_gesture', act_state)
    self.assertEqual(self.app.db.one('SELECT count(*) FROM messages')[0], before_msgs)
    self.calm(c)

  def test_03_question_draft_cas_undo_privacy_and_submit_immunity(self):
    mid = self.post_question_card()
    c = self.page()
    self.allow(c)
    self.wait(c, f'!!msgNode({mid})?.querySelector(".md-q.is-active")', 8)
    c.eval(f'msgNode({mid}).scrollIntoView({{block: "center"}}); true')
    time.sleep(e2e.REST)

    total_before = self.app.db.one('SELECT count(*) FROM messages')[0]
    # 1. Untrusted synthetic clicks/keys on Submit, Defer, and Withdraw must do nothing (isTrusted guard).
    c.eval(f"""(() => {{
      const card = msgNode({mid}).querySelector('.md-q.is-active');
      card.querySelector('.md-q-submit')?.click();
      card.querySelector('.md-q-defer-btn')?.click();
      card.querySelector('.md-q-withdraw')?.click();
      const di = card.querySelector('.md-q-defer-input');
      if (di) {{ di.value = 'nope'; di.dispatchEvent(new KeyboardEvent('keydown', {{ key: 'Enter', bubbles: true }})); }}
    }})(); true""")
    time.sleep(.2)
    self.assertEqual(self.app.db.one('SELECT count(*) FROM messages')[0], total_before)
    self.assertIn((mid, 0), self.app._questions)
    self.assertTrue(c.eval(f'!!msgNode({mid}).querySelector(".md-q.is-active")'))

    # 2. Read card revision and shape (zero answer content on wire).
    read = self.call_tool('question_draft', verb='read', message_id=mid, card_index=0)
    self.assertEqual(read['status'], 'ok', read)
    step = read['results'][0]
    rev1 = step['rev']
    self.assertGreaterEqual(rev1, 1)
    self.assertEqual(step['questions'], [
      {'type': 'choice', 'option_count': 3},
      {'type': 'multi', 'option_count': 3},
      {'type': 'text', 'option_count': 0},
    ])

    # 3. Focus composer before patching; patch must not steal focus, must show attribution & Undo, and must not leak content.
    c.eval('q("#compose-body").focus(); true')
    patch = self.call_tool('question_draft', verb='patch', message_id=mid, card_index=0, expected_rev=rev1,
                           selections=[{'question_index': 0, 'picks': [1]}, {'question_index': 1, 'picks': [0, 2]}],
                           note='Check Thursday timing')
    self.assertEqual(patch['status'], 'ok', patch)
    rev2 = patch['results'][0]['rev']
    self.assertGreater(rev2, rev1)
    self.assertNotIn('Check Thursday timing', json.dumps(patch))
    self.assertEqual(c.eval('document.activeElement?.id'), 'compose-body')
    dom_state = c.eval(f"""(() => {{
      const card = msgNode({mid}).querySelector('.md-q.is-active');
      const day = [...card.querySelectorAll('.md-q-row[data-qid="day"] .md-q-opt[aria-checked="true"]')].map(b => b.dataset.value);
      const topics = [...card.querySelectorAll('.md-q-row[data-qid="topics"] .md-q-opt[aria-checked="true"]')].map(b => b.dataset.value);
      const note = card.querySelector('.md-q-notes-input')?.value || '';
      const bar = card.querySelector('.md-q-staged-bar')?.textContent || '';
      return {{ staged: card.getAttribute('data-agent-staged'), day, topics, note, bar }};
    }})()""")
    self.assertEqual(dom_state['staged'], '1')
    self.assertEqual(dom_state['day'], ['Thursday'])
    self.assertEqual(dom_state['topics'], ['Roadmap', 'Design'])
    self.assertEqual(dom_state['note'], 'Check Thursday timing')
    self.assertIn('Drafted by Iris', dom_state['bar'])
    self.assertEqual(self.app.db.one('SELECT count(*) FROM messages')[0], total_before)
    # Audit rows must never contain note text or choices.
    audit_rows = self.api(self.own, 'GET', 'screen/history')['events']
    self.assertNotIn('Check Thursday timing', json.dumps(audit_rows))

    # 4. Stale expected_rev must be rejected with fix_step='question_draft'.
    stale = self.call_tool('question_draft', verb='patch', message_id=mid, card_index=0, expected_rev=rev1, note='Stale')
    self.assertEqual(stale['status'], 'blocked', stale)
    self.assertEqual(stale['blocked_reason'], 'stale')
    self.assertEqual(stale.get('fix_step'), 'question_draft')

    # 5. Synthetic untrusted click on Undo must do nothing; genuine trusted press reverts & bumps rev.
    c.eval(f'msgNode({mid}).querySelector(".md-q-staged-undo").click(); true')
    self.assertEqual(c.eval(f'msgNode({mid}).querySelector(".md-q-notes-input").value'), 'Check Thursday timing')
    self.press(c, f'.msg[data-msg-id="{mid}"] .md-q-staged-undo')
    self.wait(c, f'!msgNode({mid}).querySelector(".md-q-staged-bar")')
    after_undo = c.eval(f"""(() => {{
      const card = msgNode({mid}).querySelector('.md-q.is-active');
      const checked = [...card.querySelectorAll('.md-q-opt[aria-checked="true"]')].length;
      const note = card.querySelector('.md-q-notes-input')?.value || '';
      return {{ staged: card.getAttribute('data-agent-staged'), checked, note }};
    }})()""")
    self.assertEqual(after_undo, {'staged': None, 'checked': 0, 'note': ''})
    # Clicking outside .md-q clears answering() so we can verify rev2 is now stale after Undo.
    self.press(c, '#conv-header')
    time.sleep(e2e.REST)
    after_undo_patch = self.call_tool('question_draft', verb='patch', message_id=mid, card_index=0, expected_rev=rev2, note='After undo')
    self.assertEqual(after_undo_patch['blocked_reason'], 'stale', after_undo_patch)
    read2 = self.call_tool('question_draft', verb='read', message_id=mid, card_index=0)
    self.assertGreater(read2['results'][0]['rev'], rev2)

    # 6. Genuine Owner press inside .md-q shields the card (protected).
    self.press(c, f'.msg[data-msg-id="{mid}"] .md-q-opt')
    time.sleep(e2e.REST)
    blocked = self.call_tool('question_draft', verb='read', message_id=mid, card_index=0)
    self.assertEqual(blocked['status'], 'blocked', blocked)
    self.assertEqual(blocked['blocked_reason'], 'protected')
    self.calm(c)

  def test_04_mobile_390x844_unsupported_and_undo_touch_target(self):
    wmid = self.post_widget()
    qmid = self.post_question_card()
    c = self.page(mobile=True)
    self.allow(c)
    time.sleep(e2e.REST)

    # 1. Phone window free-float verbs cleanly return unsupported.
    r = self.call_tool('run', run_id='phone_open', steps=[
      {'op': 'go', 'target': {'kind': 'widget', 'message_id': wmid}},
      {'op': 'look'},
    ])
    self.assertEqual(r['status'], 'ok', r)
    frame = screen.scene.binding(r['scene']['frame'])
    for verb, extra in (('move', {'rect': [0.1, 0.1, 0.5, 0.4]}), ('resize', {'rect': [0.1, 0.1, 0.5, 0.4]}),
                        ('center', {}), ('restore', {})):
      out = self.call_tool('window', widget=frame, verb=verb, **extra)
      self.assertEqual(out['status'], 'blocked', (verb, out))
      self.assertEqual(out['blocked_reason'], 'unsupported', (verb, out))
    # Close expanded widget via Escape to return to chat.
    self.assertEqual(self.call_tool('key', target='board', key='Escape')['status'], 'ok')
    self.wait(c, '!q(".lw-card.is-expanded")')

    # 2. Stage answers on 390x844 mobile: >= 44px Undo touch target & zero horizontal overflow.
    self.wait(c, f'!!msgNode({qmid})?.querySelector(".md-q.is-active")', 8)
    c.eval(f'msgNode({qmid}).scrollIntoView({{block: "center"}}); true')
    read = self.call_tool('question_draft', verb='read', message_id=qmid, card_index=0)
    self.assertEqual(read['status'], 'ok', read)
    patch = self.call_tool('question_draft', verb='patch', message_id=qmid, card_index=0,
                           expected_rev=read['results'][0]['rev'],
                           selections=[{'question_index': 0, 'picks': [0]}], note='Phone staging')
    self.assertEqual(patch['status'], 'ok', patch)
    metrics = c.eval(f"""(() => {{
      const card = msgNode({qmid}).querySelector('.md-q.is-active');
      const undo = card.querySelector('.md-q-staged-undo');
      const r = undo.getBoundingClientRect();
      return {{
        h: r.height, left: r.left, right: r.right, iw: innerWidth,
        overflow: document.documentElement.scrollWidth > innerWidth + 1,
      }};
    }})()""")
    self.assertGreaterEqual(metrics['h'], 44, metrics)
    self.assertGreaterEqual(metrics['left'], 0, metrics)
    self.assertLessEqual(metrics['right'], metrics['iw'], metrics)
    self.assertFalse(metrics['overflow'], metrics)
    self.press(c, f'.msg[data-msg-id="{qmid}"] .md-q-staged-undo')
    self.wait(c, f'!msgNode({qmid}).querySelector(".md-q-staged-bar")')
    self.calm(c)

  def type_in(self, c, selector, text):
    self.press(c, selector)
    c.send('Input.insertText', {'text': text})

  def submitted_reply_body(self, card_mid):
    row = self.app.db.one('SELECT body FROM messages WHERE reply_to_id=? ORDER BY id DESC LIMIT 1', (card_mid,))
    return row['body'] if row else None

  def test_05_owner_edits_after_staging_restaging_and_reload_submit_exact_answers(self):
    # Part A (Defect 1): After staging Thursday, Owner selects Friday, Budget, and types a text detail;
    # trusted Submit must send all three Owner answers (never the detached staged object).
    mid1 = self.post_question_card()
    c = self.page()
    self.allow(c)
    self.wait(c, f'!!msgNode({mid1})?.querySelector(".md-q.is-active")', 8)
    c.eval(f'msgNode({mid1}).scrollIntoView({{block: "center"}}); true')
    time.sleep(e2e.REST)

    read1 = self.call_tool('question_draft', verb='read', message_id=mid1, card_index=0)
    self.assertEqual(read1['status'], 'ok', read1)
    patch1 = self.call_tool('question_draft', verb='patch', message_id=mid1, card_index=0,
                            expected_rev=read1['results'][0]['rev'],
                            selections=[{'question_index': 0, 'picks': [1]}])
    self.assertEqual(patch1['status'], 'ok', patch1)
    self.wait(c, f'!!msgNode({mid1}).querySelector(".md-q-staged-bar")')

    self.press(c, f'.msg[data-msg-id="{mid1}"] .md-q-row[data-qid="day"] .md-q-opt[data-value="Friday"]')
    self.wait(c, f'!msgNode({mid1}).querySelector(".md-q-staged-bar")')
    self.press(c, f'.msg[data-msg-id="{mid1}"] .md-q-row[data-qid="topics"] .md-q-opt[data-value="Budget"]')
    self.type_in(c, f'.msg[data-msg-id="{mid1}"] .md-q-row[data-qid="detail"] .md-q-input', 'Confirm venue')
    self.press(c, f'.msg[data-msg-id="{mid1}"] .md-q-submit')
    self.until(lambda: self.submitted_reply_body(mid1) is not None, timeout=6)
    body1 = self.submitted_reply_body(mid1)
    self.assertIn('Friday', body1)
    self.assertNotIn('Thursday', body1)
    self.assertIn('Budget', body1)
    self.assertIn('Confirm venue', body1)
    self.calm(c)
    c.eval('tap("#screen-capsule .sc-stop")')
    self.until(lambda: self.app.screen.active is None)
    c.close()

    # Part B (Defect 2): Restaging after an Owner edit must capture the latest Owner baseline,
    # mobile reload (390x844) must preserve attribution + Undo, Undo must restore the Owner edit
    # without erasing it, and subsequent edits + trusted Submit must submit the exact answers.
    mid2 = self.post_question_card()
    m = self.page(mobile=True)
    self.allow(m)
    self.wait(m, f'!!msgNode({mid2})?.querySelector(".md-q.is-active")', 8)
    m.eval(f'msgNode({mid2}).scrollIntoView({{block: "center"}}); true')
    time.sleep(e2e.REST)

    r_init = self.call_tool('question_draft', verb='read', message_id=mid2, card_index=0)
    self.assertEqual(r_init['status'], 'ok', r_init)
    p_init = self.call_tool('question_draft', verb='patch', message_id=mid2, card_index=0,
                            expected_rev=r_init['results'][0]['rev'],
                            selections=[{'question_index': 0, 'picks': [1]}], note='Initial draft')
    self.assertEqual(p_init['status'], 'ok', p_init)
    self.wait(m, f'!!msgNode({mid2}).querySelector(".md-q-staged-bar")')

    # Owner overrides choice to Friday and adds Budget -> clears attribution & old undoPrev.
    self.press(m, f'.msg[data-msg-id="{mid2}"] .md-q-row[data-qid="day"] .md-q-opt[data-value="Friday"]')
    self.wait(m, f'!msgNode({mid2}).querySelector(".md-q-staged-bar")')
    self.press(m, f'.msg[data-msg-id="{mid2}"] .md-q-row[data-qid="topics"] .md-q-opt[data-value="Budget"]')
    self.press(m, '#compose-body')
    time.sleep(e2e.REST)

    # Agent restages Tuesday + note on top of the Owner's Friday + Budget baseline.
    r_re = self.call_tool('question_draft', verb='read', message_id=mid2, card_index=0)
    self.assertEqual(r_re['status'], 'ok', r_re)
    p_re = self.call_tool('question_draft', verb='patch', message_id=mid2, card_index=0,
                          expected_rev=r_re['results'][0]['rev'],
                          selections=[{'question_index': 0, 'picks': [0]}], note='Agent restaged note')
    self.assertEqual(p_re['status'], 'ok', p_re)
    self.wait(m, f'!!msgNode({mid2}).querySelector(".md-q-staged-bar")')

    # Mobile reload: staged answers, attribution, and >=44px Undo must all survive reload.
    self.reload(m)
    m.eval(f'if (!threadVisible() || S.conv?.id !== {self.cid}) openConv({self.cid}); true')
    self.wait(m, f'!!msgNode({mid2})?.querySelector(".md-q.is-active .md-q-staged-bar")', 10)
    m.eval(f'msgNode({mid2}).scrollIntoView({{block: "center"}}); true')
    reloaded = m.eval(f"""(() => {{
      const card = msgNode({mid2}).querySelector('.md-q.is-active');
      const day = [...card.querySelectorAll('.md-q-row[data-qid="day"] .md-q-opt[aria-checked="true"]')].map(b => b.dataset.value);
      const topics = [...card.querySelectorAll('.md-q-row[data-qid="topics"] .md-q-opt[aria-checked="true"]')].map(b => b.dataset.value);
      const note = card.querySelector('.md-q-notes-input')?.value || '';
      const bar = card.querySelector('.md-q-staged-bar')?.textContent || '';
      const undo = card.querySelector('.md-q-staged-undo');
      return {{ staged: card.getAttribute('data-agent-staged'), day, topics, note, bar, undoH: undo ? undo.getBoundingClientRect().height : 0 }};
    }})()""")
    self.assertEqual(reloaded['staged'], '1', reloaded)
    self.assertEqual(reloaded['day'], ['Tuesday'], reloaded)
    self.assertEqual(reloaded['topics'], ['Budget'], reloaded)
    self.assertEqual(reloaded['note'], 'Agent restaged note', reloaded)
    self.assertIn('Drafted by Iris', reloaded['bar'])
    self.assertGreaterEqual(reloaded['undoH'], 44, reloaded)

    # Trusted Undo after mobile reload must restore Friday + Budget (Owner baseline), NOT empty, and clear note.
    self.press(m, f'.msg[data-msg-id="{mid2}"] .md-q-staged-undo')
    self.wait(m, f'!msgNode({mid2}).querySelector(".md-q-staged-bar")')
    after_undo = m.eval(f"""(() => {{
      const card = msgNode({mid2}).querySelector('.md-q.is-active');
      const day = [...card.querySelectorAll('.md-q-row[data-qid="day"] .md-q-opt[aria-checked="true"]')].map(b => b.dataset.value);
      const topics = [...card.querySelectorAll('.md-q-row[data-qid="topics"] .md-q-opt[aria-checked="true"]')].map(b => b.dataset.value);
      const note = card.querySelector('.md-q-notes-input')?.value || '';
      return {{ staged: card.getAttribute('data-agent-staged'), day, topics, note }};
    }})()""")
    self.assertEqual(after_undo, {'staged': None, 'day': ['Friday'], 'topics': ['Budget'], 'note': 'Initial draft'}, after_undo)

    # Owner replaces the old note, types a post-undo detail, and submits: server must receive exact final answers.
    m.eval(f'msgNode({mid2}).querySelector(".md-q-notes-input").scrollIntoView({{block: "center"}}); true')
    self.press(m, f'.msg[data-msg-id="{mid2}"] .md-q-notes-input')
    m.eval(f'msgNode({mid2}).querySelector(".md-q-notes-input").select(); true')
    m.send('Input.dispatchKeyEvent', {'type': 'keyDown', 'key': 'Backspace', 'code': 'Backspace', 'windowsVirtualKeyCode': 8})
    m.send('Input.dispatchKeyEvent', {'type': 'keyUp', 'key': 'Backspace', 'code': 'Backspace', 'windowsVirtualKeyCode': 8})
    m.send('Input.insertText', {'text': 'Owner final note'})
    self.type_in(m, f'.msg[data-msg-id="{mid2}"] .md-q-row[data-qid="detail"] .md-q-input', 'Mobile post-undo detail')
    self.press(m, f'.msg[data-msg-id="{mid2}"] .md-q-submit')
    self.until(lambda: self.submitted_reply_body(mid2) is not None, timeout=6)
    body2 = self.submitted_reply_body(mid2)
    self.assertIn('Friday', body2)
    self.assertIn('Budget', body2)
    self.assertIn('Mobile post-undo detail', body2)
    self.assertIn('Owner final note', body2)
    self.assertNotIn('Tuesday', body2)
    self.assertNotIn('Thursday', body2)
    self.assertNotIn('Agent restaged note', body2)
    self.assertNotIn('Initial draft', body2)
    self.calm(m)


if __name__ == '__main__':
  unittest.main()
