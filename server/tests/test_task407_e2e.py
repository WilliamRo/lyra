"""Isolated headless Chromium E2E tests for Task #407:
Auto-rendered optional card-level Additional notes box on every lyra-questions card.

Covers:
  - Desktop (1440x900) and mobile (320x700, 390x844) in Light and Dark themes:
    34px desktop / 44px mobile input height, 16px mobile input font-size,
    zero horizontal overflow, zero backdrop-filter, zero autofocus, placement
    after .md-q-list and before .md-q-foot, unnumbered outside .md-q-row.
  - Keyboard navigation inside active cards: Tab and Shift+Tab traverse options,
    inputs, Additional notes, and Submit without opening #unread-menu; Enter
    advances from last text input -> Additional notes -> Submit without auto-submitting.
  - Draft + caret survival across SSE message arrival and page reload (sessionStorage),
    independent of defer reason, plus failed-submit retention.
  - Optimistic submitted -> answered display of Additional notes as plain text
    (HTML escaped, zero inputs), and cancel reply -> clean reopen without stale note.
  - Legacy dedup ("5. 补充说明（选填）" and "Additional notes or preferences (optional)")
    vs false-positive guard ("Note for the changelog.").
  - Q_MAX=12 card submission with Additional notes closes server pending card
    (GET /api/v1/questions).
  - readonly, deferred, withdrawn, non-answerable guest, and blank-note answered
    cards render zero .md-q-notes.

Strictly synthetic fixtures only.
"""

import json
import os
from pathlib import Path
import sys
import unittest

TESTS = Path(__file__).resolve().parent
for _p in (TESTS.parent, TESTS, TESTS / 'js'):
  if str(_p) not in sys.path:
    sys.path.insert(0, str(_p))

import qa_board as board  # noqa: E402
from cdp import Chrome  # noqa: E402


def _qcard(spec):
  return '```lyra-questions\n' + json.dumps(spec, ensure_ascii=False) + '\n```'


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task407AutoNotesE2E(unittest.TestCase):
  def setUp(self):
    self.home = board.SeededBoard()
    self.addCleanup(self.home.close)
    self.home.seed()
    self.conv = self.home.task_conv
    self.agent = self.home.agents['dario']

  def _post_card(self, spec, prose='Review please.', conv=None):
    cid = self.conv if conv is None else conv
    return self.agent.call('POST', f'/api/v1/conversations/{cid}/messages', {
      'body': prose + '\n\n' + _qcard(spec),
    })['message']

  def _open_page(self, *, client=None, width=1440, height=900, mobile=False, theme='light', conv=None):
    c = Chrome().open_page(width, height, mobile=mobile)
    self.addCleanup(c.close)
    if mobile:
      c.send('Emulation.setDeviceMetricsOverride', {'width': width, 'height': height, 'deviceScaleFactor': 2, 'mobile': True})
      c.send('Emulation.setTouchEmulationEnabled', {'enabled': True, 'maxTouchPoints': 5})
    features = [{'name': 'prefers-color-scheme', 'value': theme}]
    if mobile:
      features.extend([{'name': 'hover', 'value': 'none'}, {'name': 'pointer', 'value': 'coarse'}])
    c.send('Emulation.setEmulatedMedia', {'features': features})
    init_js = """
      window.__errs = []; window.__csp = [];
      window.addEventListener('error', (e) => window.__errs.push(String(e.message || e)));
      window.addEventListener('unhandledrejection', (e) => window.__errs.push(String(e.reason || e)));
      document.addEventListener('securitypolicyviolation', (e) => window.__csp.push(e.violatedDirective + ':' + e.blockedURI));
    """
    c.send('Page.addScriptToEvaluateOnNewDocument', {'source': init_js})
    who = self.home.owner if client is None else client
    name, _, val = who.cookie.partition('=')
    c.send('Network.setCookie', {'name': name, 'value': val, 'domain': '127.0.0.1', 'path': '/'})
    cid = self.conv if conv is None else conv
    c.navigate(self.home.base + '/')
    c.wait_for('!!S.board', timeout=12)
    c.eval(f'setTab("chats"); openConv({int(cid)}); true')
    c.wait_for(f'S.msgsConvId === {int(cid)}', timeout=10)
    return c

  def _press(self, c, key, vk, shift=False):
    ev = {'key': key, 'code': key, 'windowsVirtualKeyCode': vk, 'nativeVirtualKeyCode': vk, 'modifiers': 8 if shift else 0}
    c.send('Input.dispatchKeyEvent', dict(ev, type='rawKeyDown'))
    c.send('Input.dispatchKeyEvent', dict(ev, type='keyUp'))

  def _assert_clean(self, c):
    res = c.eval('({ errs: window.__errs || [], csp: window.__csp || [] })')
    self.assertEqual(res['errs'], [], res)
    self.assertEqual(res['csp'], [], res)
    bad = [m for m in c.console_problems() if '/static/avatars/qa-' not in m]
    self.assertEqual(bad, [], bad)

  def test_01_geometry_themes_and_mobile_viewports(self):
    msg = self._post_card({
      'title': 'Rollout',
      'questions': [
        {'id': 'env', 'label': 'Which environment?', 'type': 'choice', 'options': ['Staging', 'Prod']},
        {'id': 'owner_note', 'label': 'Note for the changelog.', 'type': 'text'},
      ],
    })
    sel = f'.msg[data-msg-id="{msg["id"]}"] .md-q'
    cases = [
      (1440, 900, False, 'light', 34),
      (1440, 900, False, 'dark', 34),
      (390, 844, True, 'light', 44),
      (390, 844, True, 'dark', 44),
      (320, 700, True, 'light', 44),
      (320, 700, True, 'dark', 44),
    ]
    for w, h, mobile, theme, min_h in cases:
      with self.subTest(width=w, height=h, theme=theme):
        c = self._open_page(width=w, height=h, mobile=mobile, theme=theme)
        c.wait_for(f'!!document.querySelector({json.dumps(sel + " .md-q-notes-input")})', timeout=8)
        info = c.eval(f"""(() => {{
          const card = document.querySelector({json.dumps(sel)});
          const list = card.querySelector('.md-q-list');
          const box = card.querySelector('.md-q-notes');
          const foot = card.querySelector('.md-q-foot');
          const lab = box.querySelector('label.md-q-notes-label');
          const inp = box.querySelector('input.md-q-notes-input');
          const r = inp.getBoundingClientRect();
          const opt = lab.querySelector('.md-q-notes-opt');
          const labR = lab.getBoundingClientRect();
          const optR = opt.getBoundingClientRect();
          const cs = getComputedStyle(inp);
          const lcs = getComputedStyle(lab);
          const bcs = getComputedStyle(box);
          return {{
            orderOk: list.nextElementSibling === box && box.nextElementSibling === foot,
            rowCount: card.querySelectorAll('.md-q-row').length,
            labelForOk: !!lab && lab.getAttribute('for') === inp.id,
            labelText: lab.textContent,
            labelDisplay: lcs.display,
            labelHeight: labR.height,
            optSingleLine: optR.left > labR.left + 40 && Math.abs(optR.bottom - labR.bottom) <= 4 && labR.height <= 26,
            optWhiteSpace: getComputedStyle(opt).whiteSpace,
            placeholder: inp.placeholder,
            dataFocus: inp.dataset.focus,
            autofocused: inp.hasAttribute('autofocus') || document.activeElement === inp,
            height: r.height,
            fontSize: parseFloat(cs.fontSize),
            backdrop: bcs.backdropFilter || 'none',
            inpBackdrop: cs.backdropFilter || 'none',
            overflow: document.documentElement.scrollWidth > window.innerWidth + 1,
          }};
        }})()""")
        self.assertTrue(info['orderOk'], info)
        self.assertEqual(info['rowCount'], 2, info)
        self.assertTrue(info['labelForOk'], info)
        self.assertEqual(info['labelText'], 'Additional notes (optional)')
        self.assertEqual(info['labelDisplay'], 'block', info)
        self.assertTrue(info['optSingleLine'], info)
        self.assertEqual(info['optWhiteSpace'], 'nowrap', info)
        self.assertEqual(info['placeholder'], 'Anything else?')
        self.assertEqual(info['dataFocus'], '$note:text')
        self.assertFalse(info['autofocused'], info)
        self.assertGreaterEqual(info['height'], min_h, info)
        if mobile:
          self.assertGreaterEqual(info['fontSize'], 16, info)
        self.assertEqual(info['backdrop'], 'none', info)
        self.assertEqual(info['inpBackdrop'], 'none', info)
        self.assertFalse(info['overflow'], info)
        self._assert_clean(c)

  def test_02_keyboard_tab_shift_tab_enter_and_draft_survival(self):
    msg = self._post_card({
      'title': 'Check',
      'questions': [
        {'id': 'pick', 'label': 'Pick one', 'type': 'choice', 'options': ['Alpha', 'Beta']},
        {'id': 'env', 'label': 'Environment', 'type': 'text'},
      ],
    })
    sel = f'.msg[data-msg-id="{msg["id"]}"] .md-q'
    c = self._open_page(width=1440, height=900, mobile=False, theme='light')
    c.wait_for(f'!!document.querySelector({json.dumps(sel + " .md-q-notes-input")})', timeout=8)

    # Focus option -> Tab -> env input -> Tab -> notes input -> Tab -> submit -> Shift+Tab -> notes input
    c.eval(f'document.querySelector({json.dumps(sel + " .md-q-opt")}).focus()')
    self._press(c, 'Tab', 9)
    self.assertEqual(c.eval('document.activeElement?.dataset.focus'), 'env:text')
    self.assertTrue(c.eval("document.getElementById('unread-menu').hidden"))

    self._press(c, 'Tab', 9)
    self.assertEqual(c.eval('document.activeElement?.dataset.focus'), '$note:text')
    self.assertTrue(c.eval("document.getElementById('unread-menu').hidden"))

    self._press(c, 'Tab', 9)
    self.assertEqual(c.eval('document.activeElement?.dataset.focus'), 'submit')
    self.assertTrue(c.eval("document.getElementById('unread-menu').hidden"))

    self._press(c, 'Tab', 9, shift=True)
    self.assertEqual(c.eval('document.activeElement?.dataset.focus'), '$note:text')
    self.assertTrue(c.eval("document.getElementById('unread-menu').hidden"))

    # Enter flow: env input -> notes input -> submit (never auto-submitting)
    env_sel = json.dumps(sel + ' [data-focus="env:text"]')
    c.eval(f'(() => {{ const el = document.querySelector({env_sel}); el.focus(); el.value = "staging"; el.dispatchEvent(new Event("input", {{ bubbles: true }})); }})()')
    self._press(c, 'Enter', 13)
    self.assertEqual(c.eval('document.activeElement?.dataset.focus'), '$note:text')
    c.eval(f"""(() => {{
      const n = document.querySelector({json.dumps(sel + " .md-q-notes-input")});
      n.value = 'Keep caret here';
      n.dispatchEvent(new Event('input', {{ bubbles: true }}));
      n.setSelectionRange(5, 5);
      const d = document.querySelector({json.dumps(sel + " .md-q-defer-input")});
      d.value = 'Independent defer draft';
      d.dispatchEvent(new Event('input', {{ bubbles: true }}));
    }})()""")
    self._press(c, 'Enter', 13)
    self.assertEqual(c.eval('document.activeElement?.dataset.focus'), 'submit')
    self.assertTrue(c.eval(f'document.querySelector({json.dumps(sel)}).classList.contains("is-active")'))

    # Restore focus/caret inside notes input, trigger SSE arrival, verify draft + caret + defer independence
    c.eval(f"""(() => {{
      const n = document.querySelector({json.dumps(sel + " .md-q-notes-input")});
      n.focus();
      n.setSelectionRange(5, 5);
    }})()""")
    sse_msg = self.agent.call('POST', f'/api/v1/conversations/{self.conv}/messages', {
      'body': 'Background SSE ping.',
    })['message']
    c.wait_for(f'!!document.querySelector(\'.msg[data-msg-id="{sse_msg["id"]}"]\')', timeout=8)
    state = c.eval(f"""(() => {{
      const n = document.querySelector({json.dumps(sel + " .md-q-notes-input")});
      const d = document.querySelector({json.dumps(sel + " .md-q-defer-input")});
      return {{ note: n.value, caret: n.selectionStart, focused: document.activeElement === n, defer: d.value }};
    }})()""")
    self.assertEqual(state, {'note': 'Keep caret here', 'caret': 5, 'focused': True, 'defer': 'Independent defer draft'})

    # Reload page: sessionStorage restores both $note and defer draft
    c.navigate(self.home.base + '/')
    c.wait_for('!!S.board', timeout=12)
    c.eval(f'setTab("chats"); openConv({int(self.conv)}); true')
    c.wait_for(f'!!document.querySelector({json.dumps(sel + " .md-q-notes-input")})', timeout=10)
    after_reload = c.eval(f"""(() => ({{
      note: document.querySelector({json.dumps(sel + " .md-q-notes-input")}).value,
      defer: document.querySelector({json.dumps(sel + " .md-q-defer-input")}).value,
    }}))()""")
    self.assertEqual(after_reload, {'note': 'Keep caret here', 'defer': 'Independent defer draft'})

    # Failed submit keeps notes draft intact
    c.eval("""(() => {
      const orig = window.fetch.bind(window);
      window.__origFetch = orig;
      window.fetch = (url, opts) => String(url).includes('/reply')
        ? Promise.resolve(new Response(JSON.stringify({ error: 'temp_fail', message: 'offline' }), { status: 500, headers: { 'Content-Type': 'application/json' } }))
        : orig(url, opts);
    })()""")
    c.eval(f'document.querySelector({json.dumps(sel + " .md-q-submit")}).click()')
    c.wait_for(f'document.querySelector({json.dumps(sel + " .md-q-error")})?.textContent.includes("Your answers are kept")', timeout=6)
    self.assertEqual(c.eval(f'document.querySelector({json.dumps(sel + " .md-q-notes-input")}).value'), 'Keep caret here')
    c.eval('window.fetch = window.__origFetch; delete window.__origFetch;')

    # Real submit -> submitted/answered shows note as plain text (zero inputs)
    c.eval(f'document.querySelector({json.dumps(sel + " .md-q-submit")}).click()')
    c.wait_for(f'document.querySelector({json.dumps(sel)})?.classList.contains("is-answered") || document.querySelector({json.dumps(sel)})?.classList.contains("is-submitted")', timeout=8)
    c.wait_for(f'document.querySelector({json.dumps(sel)})?.classList.contains("is-answered")', timeout=8)
    ans = c.eval(f"""(() => {{
      const card = document.querySelector({json.dumps(sel)});
      return {{
        inputs: card.querySelectorAll('input').length,
        noteText: card.querySelector('.md-q-notes .md-q-answer')?.textContent || '',
      }};
    }})()""")
    self.assertEqual(ans, {'inputs': 0, 'noteText': 'Keep caret here'})

    # Cancel reply -> card reopens clean without stale note
    reply_id = self.home.owner.call('GET', f'/api/v1/conversations/{self.conv}/messages?around={msg["id"]}&limit=1')['messages'][0]['question_replies']['0']['id']
    self.home.owner.call('POST', f'/api/v1/messages/{reply_id}/cancel', {'reason': 'reset'})
    c.wait_for(f'document.querySelector({json.dumps(sel)})?.classList.contains("is-active")', timeout=8)
    self.assertEqual(c.eval(f'document.querySelector({json.dumps(sel + " .md-q-notes-input")}).value'), '')
    self._assert_clean(c)

  def test_03_dedup_and_qmax12_submit(self):
    zh_dedup = self._post_card({
      'title': 'ZH Dedup',
      'questions': [{'id': 'a', 'label': 'Choice?'}, {'id': 'r', 'label': '5. 补充说明（选填）'}],
    })
    en_dedup = self._post_card({
      'title': 'EN Dedup',
      'questions': [{'id': 'a', 'label': 'Choice?'}, {'id': 'r', 'label': 'Additional notes or preferences (optional)'}],
    })
    false_pos = self._post_card({
      'title': 'Not Dedup',
      'questions': [{'id': 'a', 'label': 'Note for the changelog.'}],
    })
    qmax = self._post_card({
      'title': 'Twelve Items',
      'questions': [{'id': f'q{i}', 'label': f'Q{i}?'} for i in range(1, 13)],
    })
    c = self._open_page(width=1440, height=900, mobile=False, theme='light')
    c.wait_for(f'!!document.querySelector(\'.msg[data-msg-id="{qmax["id"]}"] .md-q-notes-input\')', timeout=8)
    self.assertIsNone(c.eval(f'document.querySelector(\'.msg[data-msg-id="{zh_dedup["id"]}"] .md-q-notes\')'))
    self.assertIsNone(c.eval(f'document.querySelector(\'.msg[data-msg-id="{en_dedup["id"]}"] .md-q-notes\')'))
    self.assertIsNotNone(c.eval(f'document.querySelector(\'.msg[data-msg-id="{false_pos["id"]}"] .md-q-notes-input\')'))

    # Submit Q_MAX=12 card with Additional notes and verify server pending list closes it
    self.assertIn((qmax['id'], 0), [(q['message_id'], q['card_index']) for q in self.home.owner.call('GET', '/api/v1/questions/open')['questions']])
    qsel = f'.msg[data-msg-id="{qmax["id"]}"] .md-q'
    c.eval(f"""(() => {{
      const n = document.querySelector({json.dumps(qsel + " .md-q-notes-input")});
      n.value = 'All twelve checked';
      n.dispatchEvent(new Event('input', {{ bubbles: true }}));
      document.querySelector({json.dumps(qsel + " .md-q-submit")}).click();
    }})()""")
    c.wait_for(f'document.querySelector({json.dumps(qsel)})?.classList.contains("is-answered")', timeout=8)
    pending = [(q['message_id'], q['card_index']) for q in self.home.owner.call('GET', '/api/v1/questions/open')['questions']]
    self.assertNotIn((qmax['id'], 0), pending)
    self.assertEqual(c.eval(f'document.querySelector({json.dumps(qsel + " .md-q-notes .md-q-answer")}).textContent'), 'All twelve checked')
    self._assert_clean(c)

  def test_04_states_and_non_answerable_guest(self):
    blank_ans = self._post_card({'title': 'BlankNote', 'questions': [{'id': 'a', 'label': 'Ok?'}]})
    self.home.owner.call('POST', f'/api/v1/messages/{blank_ans["id"]}/reply', {
      'body': '**Answers: BlankNote**\n- **Ok?** yes',
    })
    deferred = self._post_card({'title': 'DeferMe', 'questions': [{'id': 'a', 'label': 'Ok?'}]})
    self.home.owner.call('POST', f'/api/v1/messages/{deferred["id"]}/reply', {
      'body': '**Deferred: DeferMe**\nNeed more info.',
    })
    withdrawn = self._post_card({'title': 'WithdrawMe', 'questions': [{'id': 'a', 'label': 'Ok?'}]})
    self.home.owner.call('POST', f'/api/v1/questions/{withdrawn["id"]}/0/withdraw', {})
    owner_only = self._post_card({'title': 'OwnerOnly', 'can_answer': 'owner', 'questions': [{'id': 'a', 'label': 'Ok?'}]})

    c = self._open_page(width=1440, height=900, mobile=False, theme='light')
    c.wait_for(f'!!document.querySelector(\'.msg[data-msg-id="{withdrawn["id"]}"] .md-q.is-withdrawn\')', timeout=8)
    for mid in (blank_ans['id'], deferred['id'], withdrawn['id']):
      self.assertIsNone(c.eval(f'document.querySelector(\'.msg[data-msg-id="{mid}"] .md-q-notes\')'), f'mid={mid}')
    self._assert_clean(c)

    # Guest viewer sees owner-only card as readonly with zero .md-q-notes
    invite = self.home.owner.call('POST', '/api/v1/admin/guests/invites', {
      'label': 'guest-notes', 'project_ids': [self.home.project_id],
    })
    guest = board.Http(self.home.base)
    guest.call('POST', '/api/v1/auth/guest/signup', {
      'code': invite['code'], 'username': 'guestnotes', 'password': board.PASSWORD,
    })
    cg = self._open_page(client=guest, width=390, height=844, mobile=True, theme='dark')
    cg.wait_for(f'!!document.querySelector(\'.msg[data-msg-id="{owner_only["id"]}"] .md-q.is-readonly\')', timeout=8)
    self.assertIsNone(cg.eval(f'document.querySelector(\'.msg[data-msg-id="{owner_only["id"]}"] .md-q-notes\')'))
    self._assert_clean(cg)

  def test_05_r2_sibling_409_held_enter_ime_and_delayed_500_focus(self):
    # (1) Untitled sibling cards [Question] (0) vs [Question, Additional notes] (1): 409 rejects wrong-card closure
    pair_body = _qcard({'questions': [{'id': 'q', 'label': 'Question', 'type': 'text'}]}) + '\n\n' + _qcard({
      'questions': [{'id': 'q', 'label': 'Question', 'type': 'text'}, {'id': 'n', 'label': 'Additional notes', 'type': 'text'}],
    })
    pair1 = self.agent.call('POST', f'/api/v1/conversations/{self.conv}/messages', {'body': pair_body})['message']
    c = self._open_page(width=1440, height=900, mobile=False, theme='light')
    c0 = f'.msg[data-msg-id="{pair1["id"]}"] .md-q[data-q-index="0"]'
    c1 = f'.msg[data-msg-id="{pair1["id"]}"] .md-q[data-q-index="1"]'
    c.wait_for(f'!!document.querySelector({json.dumps(c0 + " .md-q-notes-input")})', timeout=8)
    before_count = len(self.home.owner.call('GET', f'/api/v1/conversations/{self.conv}/messages')['messages'])
    c0_q = json.dumps(c0 + ' [data-focus="q:text"]')
    c0_n = json.dumps(c0 + ' .md-q-notes-input')
    c0_sub = json.dumps(c0 + ' .md-q-submit')
    c.eval(f"""(() => {{
      const q0 = document.querySelector({c0_q});
      const n0 = document.querySelector({c0_n});
      q0.value = 'Answer 0'; q0.dispatchEvent(new Event('input', {{ bubbles: true }}));
      n0.value = 'Extra note'; n0.dispatchEvent(new Event('input', {{ bubbles: true }}));
      document.querySelector({c0_sub}).click();
    }})()""")
    c.wait_for(f'document.querySelector({json.dumps(c0 + " .md-q-error")})?.textContent.includes("Another card")', timeout=6)
    after_count = len(self.home.owner.call('GET', f'/api/v1/conversations/{self.conv}/messages')['messages'])
    self.assertEqual(after_count, before_count, '409 must not insert a reply message')
    self.assertEqual(c.eval(f'document.querySelector({c0_q}).value'), 'Answer 0')
    self.assertEqual(c.eval(f'document.querySelector({c0_n}).value'), 'Extra note')
    self.assertTrue(c.eval(f'document.querySelector({json.dumps(c0)}).classList.contains("is-active")'))
    self.assertTrue(c.eval(f'document.querySelector({json.dumps(c1)}).classList.contains("is-active")'))

    # Clear notes on Card 0 and submit -> closes Card 0 only, Card 1 remains active
    c.eval(f"""(() => {{
      const n0 = document.querySelector({json.dumps(c0 + " .md-q-notes-input")});
      n0.value = ''; n0.dispatchEvent(new Event('input', {{ bubbles: true }}));
      document.querySelector({json.dumps(c0 + " .md-q-submit")}).click();
    }})()""")
    c.wait_for(f'document.querySelector({json.dumps(c0)})?.classList.contains("is-answered")', timeout=8)
    self.assertTrue(c.eval(f'document.querySelector({json.dumps(c1)}).classList.contains("is-active")'))

    # Second pair (Peter #4640 exact flow): answer Card 1 Reject -> Card 0 with note "Approve" gets 409 (draft kept)
    # -> clear notes and submit Card 0 -> 200 -> cancel Card 1 reply reopens ONLY Card 1 (no phantom Approve).
    p2_body = _qcard({'questions': [{'id': 'q', 'label': 'Question', 'type': 'text'}]}) + '\n\n' + _qcard({
      'questions': [
        {'id': 'q', 'label': 'Question', 'type': 'text'},
        {'id': 'n', 'label': 'Additional notes', 'type': 'choice', 'options': ['Approve', 'Reject'], 'required': True},
      ],
    })
    pair2 = self.agent.call('POST', f'/api/v1/conversations/{self.conv}/messages', {'body': p2_body})['message']
    p0 = f'.msg[data-msg-id="{pair2["id"]}"] .md-q[data-q-index="0"]'
    p1 = f'.msg[data-msg-id="{pair2["id"]}"] .md-q[data-q-index="1"]'
    p1_rej = json.dumps(p1 + ' [data-value="Reject"]')
    p1_sub = json.dumps(p1 + ' .md-q-submit')
    p0_q = json.dumps(p0 + ' [data-focus="q:text"]')
    p0_n = json.dumps(p0 + ' .md-q-notes-input')
    p0_sub = json.dumps(p0 + ' .md-q-submit')
    p0_err = json.dumps(p0 + ' .md-q-error')
    c.wait_for(f'!!document.querySelector({p1_rej})', timeout=8)
    c.eval(f'document.querySelector({p1_rej}).click(); document.querySelector({p1_sub}).click();')
    c.wait_for(f'document.querySelector({json.dumps(p1)})?.classList.contains("is-answered")', timeout=8)
    p2_before = len(self.home.owner.call('GET', f'/api/v1/conversations/{self.conv}/messages')['messages'])
    c.eval(f"""(() => {{
      const q0 = document.querySelector({p0_q});
      const n0 = document.querySelector({p0_n});
      q0.value = 'Q0'; q0.dispatchEvent(new Event('input', {{ bubbles: true }}));
      n0.value = 'Approve'; n0.dispatchEvent(new Event('input', {{ bubbles: true }}));
      document.querySelector({p0_sub}).click();
    }})()""")
    c.wait_for(f'document.querySelector({p0_err})?.textContent.includes("Another card")', timeout=6)
    self.assertEqual(len(self.home.owner.call('GET', f'/api/v1/conversations/{self.conv}/messages')['messages']), p2_before)
    self.assertEqual(c.eval(f'document.querySelector({p0_n}).value'), 'Approve')
    c.eval(f"""(() => {{
      const n0 = document.querySelector({p0_n});
      n0.value = ''; n0.dispatchEvent(new Event('input', {{ bubbles: true }}));
      document.querySelector({p0_sub}).click();
    }})()""")
    c.wait_for(f'document.querySelector({json.dumps(p0)})?.classList.contains("is-answered")', timeout=8)
    p1_reply_id = self.home.owner.call('GET', f'/api/v1/conversations/{self.conv}/messages?around={pair2["id"]}&limit=1')['messages'][0]['question_replies']['1']['id']
    self.home.owner.call('POST', f'/api/v1/messages/{p1_reply_id}/cancel', {'reason': 'reopen'})
    c.wait_for(f'document.querySelector({json.dumps(p1)})?.classList.contains("is-active")', timeout=8)
    self.assertTrue(c.eval(f'document.querySelector({json.dumps(p0)})?.classList.contains("is-answered")'))
    p1_app = json.dumps(p1 + ' [data-value="Approve"]')
    self.assertEqual(c.eval(f'document.querySelector({p1_app})?.getAttribute("aria-checked") || "false"'), 'false')

    # (2) Held Enter auto-repeat guard (notes -> submit, and deduped last text -> submit)
    hold_card = self._post_card({'title': 'HoldEnter', 'questions': [{'id': 't', 'label': 'Say', 'type': 'text'}]})
    hsel = f'.msg[data-msg-id="{hold_card["id"]}"] .md-q'
    c.wait_for(f'!!document.querySelector({json.dumps(hsel + " .md-q-notes-input")})', timeout=8)
    c.eval(f'document.querySelector({json.dumps(hsel + " .md-q-notes-input")}).focus()')
    ev_enter = {'key': 'Enter', 'code': 'Enter', 'windowsVirtualKeyCode': 13, 'nativeVirtualKeyCode': 13}
    ev_enter_down = dict(ev_enter, type='keyDown', text='\r', unmodifiedText='\r')
    c.send('Input.dispatchKeyEvent', ev_enter_down)
    self.assertEqual(c.eval('document.activeElement?.dataset.focus'), 'submit')
    c.send('Input.dispatchKeyEvent', dict(ev_enter_down, autoRepeat=True))
    c.send('Input.dispatchKeyEvent', ev_enter_down)
    self.assertTrue(c.eval(f'document.querySelector({json.dumps(hsel)}).classList.contains("is-active")'))
    c.send('Input.dispatchKeyEvent', dict(ev_enter, type='keyUp'))

    dedup_hold = self._post_card({'title': 'HoldDedup', 'questions': [{'id': 'n', 'label': 'Notes', 'type': 'text'}]})
    dhsel = f'.msg[data-msg-id="{dedup_hold["id"]}"] .md-q'
    dh_inp = json.dumps(dhsel + ' [data-focus="n:text"]')
    c.wait_for(f'!!document.querySelector({dh_inp})', timeout=8)
    c.eval(f'document.querySelector({dh_inp}).focus()')
    c.send('Input.dispatchKeyEvent', ev_enter_down)
    self.assertEqual(c.eval('document.activeElement?.dataset.focus'), 'submit')
    c.send('Input.dispatchKeyEvent', dict(ev_enter_down, autoRepeat=True))
    self.assertTrue(c.eval(f'document.querySelector({json.dumps(dhsel)}).classList.contains("is-active")'))
    c.send('Input.dispatchKeyEvent', dict(ev_enter, type='keyUp'))

    # (3) IME keyCode=229 in last text & Other inputs does not advance focus
    ime_card = self._post_card({'title': 'ImeCheck', 'questions': [
      {'id': 'ch', 'label': 'Pick', 'type': 'choice', 'options': ['X'], 'allow_other': True},
      {'id': 'last', 'label': 'Last', 'type': 'text'},
    ]})
    isel = f'.msg[data-msg-id="{ime_card["id"]}"] .md-q'
    i_last = json.dumps(isel + ' [data-focus="last:text"]')
    i_other = json.dumps(isel + ' [data-focus="ch:other"]')
    c.wait_for(f'!!document.querySelector({json.dumps(isel + " .md-q-notes-input")})', timeout=8)
    c.eval(f'document.querySelector({i_last}).focus()')
    c.eval("document.activeElement.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', keyCode: 229, bubbles: true, cancelable: true }))")
    self.assertEqual(c.eval('document.activeElement?.dataset.focus'), 'last:text')
    c.eval(f'document.querySelector({i_other}).click()')
    self.assertEqual(c.eval('document.activeElement?.dataset.focus'), 'ch:other-text')
    c.eval("document.activeElement.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', keyCode: 229, bubbles: true, cancelable: true }))")
    self.assertEqual(c.eval('document.activeElement?.dataset.focus'), 'ch:other-text')

    # (4) Delayed HTTP 500 after keyboard submit retains drafts and restores focus to Submit (next Tab stays in card)
    c.eval(f"""(() => {{
      const n = document.querySelector({json.dumps(hsel + " .md-q-notes-input")});
      n.value = 'Keep after 500'; n.dispatchEvent(new Event('input', {{ bubbles: true }}));
      const orig = window.fetch.bind(window);
      window.__origFetch = orig;
      window.fetch = (url, opts) => String(url).includes('/reply')
        ? new Promise((resolve) => setTimeout(() => resolve(new Response(JSON.stringify({{ error: 'temp_fail', message: 'boom' }}), {{ status: 500, headers: {{ 'Content-Type': 'application/json' }} }})), 150))
        : orig(url, opts);
      document.querySelector({json.dumps(hsel + " .md-q-submit")}).focus();
    }})()""")
    c.send('Input.dispatchKeyEvent', ev_enter_down)
    c.send('Input.dispatchKeyEvent', dict(ev_enter, type='keyUp'))
    c.wait_for(f'document.querySelector({json.dumps(hsel + " .md-q-error")})?.textContent.includes("boom")', timeout=6)
    c.eval('window.fetch = window.__origFetch; delete window.__origFetch;')
    self.assertEqual(c.eval(f'document.querySelector({json.dumps(hsel + " .md-q-notes-input")}).value'), 'Keep after 500')
    self.assertEqual(c.eval('document.activeElement?.dataset.focus'), 'submit')
    self._press(c, 'Tab', 9)
    self.assertTrue(c.eval("document.getElementById('unread-menu').hidden"))
    self.assertTrue(c.eval(f'document.querySelector({json.dumps(hsel)}).contains(document.activeElement)'))

    # Release guard -> fresh Enter submits hold_card cleanly
    c.eval(f'document.querySelector({json.dumps(hsel + " .md-q-submit")}).focus()')
    c.send('Input.dispatchKeyEvent', ev_enter_down)
    c.send('Input.dispatchKeyEvent', dict(ev_enter, type='keyUp'))
    c.wait_for(f'document.querySelector({json.dumps(hsel)})?.classList.contains("is-answered")', timeout=8)
    # Ignore console 409 error logged by the intentional ambiguous-sibling rejection check.
    res = c.eval('({ errs: window.__errs || [], csp: window.__csp || [] })')
    self.assertEqual(res['errs'], [], res)
    self.assertEqual(res['csp'], [], res)
    bad = [m for m in c.console_problems() if '/static/avatars/qa-' not in m and '409 (Conflict)' not in m]
    self.assertEqual(bad, [], bad)


if __name__ == '__main__':
  unittest.main()
