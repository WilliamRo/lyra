"""Headless Chromium E2E tests for Task #215 Phase 1 (desktop 1280x800, phone 390x844, 360x640):
- Owner DM 3-way Queue / Jump queue / Break in mode selector (R1-R4, arrow clamp, focus-only, Enter/Space, one-shot reset, geometry)
- Universal Now Details across guest-shared task (owner_progress + guest coarse isolation) and external_work fallback
- Next batch preview header + collapsible Break in... composer in #work-drawer on 390x844 mobile.
"""

import json
import os
from pathlib import Path
import re
import sys
import time
import unittest

TESTS_DIR = Path(__file__).resolve().parent
JS = TESTS_DIR / 'js'
for _p in (str(TESTS_DIR), str(JS)):
  if _p not in sys.path:
    sys.path.insert(0, _p)

from cdp import CHROME_REQUIRED, Chrome, find_chrome  # noqa: E402
import qa_shots  # noqa: E402
from qa_board import PASSWORD, QAProxy, SeededBoard  # noqa: E402
from test_board_e2e import expected_login_401  # noqa: E402


def _send_key(chrome, key, code, vk, text=''):
  for typ in ('rawKeyDown', 'keyUp'):
    ev = {'type': typ, 'key': key, 'code': code, 'windowsVirtualKeyCode': vk, 'nativeVirtualKeyCode': vk}
    if text and typ == 'rawKeyDown':
      ev['text'] = text
    chrome.send('Input.dispatchKeyEvent', ev)


def _parse_css_color(spec):
  s = spec.strip().lower()
  if s.startswith('color(srgb '):
    inner = s[len('color(srgb '):-1]
    parts = [p.strip() for p in inner.replace('/', ' ').split() if p.strip()]
    r, g, b = (float(parts[0]) * 255.0, float(parts[1]) * 255.0, float(parts[2]) * 255.0)
    a = float(parts[3]) if len(parts) > 3 else 1.0
    return (r, g, b, a)
  m = re.match(r'rgba?\(\s*([0-9.]+)\s*,\s*([0-9.]+)\s*,\s*([0-9.]+)(?:\s*,\s*([0-9.]+))?\s*\)', s)
  if not m:
    raise AssertionError(f'Unrecognized CSS color: {spec!r}')
  return (float(m.group(1)), float(m.group(2)), float(m.group(3)), float(m.group(4)) if m.group(4) is not None else 1.0)


def _composite_rgba(fg, bg):
  a = fg[3]
  return (fg[0] * a + bg[0] * (1.0 - a), fg[1] * a + bg[1] * (1.0 - a), fg[2] * a + bg[2] * (1.0 - a), 1.0)


def _contrast_ratio(fg_spec, bg_spec, underlay_spec=None):
  fg = _parse_css_color(fg_spec)
  bg = _parse_css_color(bg_spec)
  if underlay_spec is not None and bg[3] < 1.0:
    bg = _composite_rgba(bg, _parse_css_color(underlay_spec))
  if fg[3] < 1.0:
    fg = _composite_rgba(fg, bg)
  def lum(rgb):
    def ch(v):
      x = max(0.0, min(1.0, v / 255.0))
      return x / 12.92 if x <= 0.04045 else ((x + 0.055) / 1.055) ** 2.4
    return 0.2126 * ch(rgb[0]) + 0.7152 * ch(rgb[1]) + 0.0722 * ch(rgb[2])
  l1, l2 = lum(fg), lum(bg)
  return (max(l1, l2) + 0.05) / (min(l1, l2) + 0.05)


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run browser tests')
class Task215E2ETests(unittest.TestCase):

  @classmethod
  def setUpClass(cls):
    if not find_chrome():
      raise RuntimeError(CHROME_REQUIRED)

  def setUp(self):
    self.board = SeededBoard()
    self.addCleanup(self.board.close)
    self.board.seed()
    self.proxy = QAProxy(self.board)
    self.addCleanup(self.proxy.close)

  def test_dm_3way_mode_selector_keyboard_oneshot_and_phone_geometry(self):
    for h in ('dario', 'gem'):
      self.board.agents[h].call('POST', '/api/v1/checkin', {
        'instance_id': f'qa-{h}',
        'modes': ['queue', 'jump', 'steer'],
        'capabilities': {'images': True, 'files': True, 'compact': True, 'steer': True},
        'status': {'busy': True, 'activity': {'state': 'busy', 'turn_started_at': time.time() - 5}},
      })

    # 1. Desktop (1280x800): R1-R4 keyboard clamp, focus-only onto Break in, Enter arm, Break in & send, one-shot reset.
    c = Chrome().open_page(1280, 800)
    self.addCleanup(c.close)
    qa_shots._start(c, self.proxy.base)
    c.eval("__qa.open('Dario')")
    c.wait_for("document.querySelectorAll('#compose-mode .seg-btn').length === 3", timeout=8)

    labels = c.eval("[...document.querySelectorAll('#compose-mode .seg-btn')].map(b => b.textContent.trim()).join('|')")
    self.assertEqual(labels, 'Queue|Jump queue|Break in')
    self.assertIn('queue, jump queue, and break in',
                  c.eval("document.querySelector('#conv-header .who-sub').textContent"))
    # R3: lightning SVG present inside Break in button & gap >= 4px from Jump queue.
    has_svg = c.eval("!!document.querySelector('#compose-mode [data-mode=\"steer\"] svg')")
    self.assertTrue(has_svg)
    gap = c.eval("""(() => {
      const j = document.querySelector('#compose-mode [data-mode="jump"]').getBoundingClientRect();
      const s = document.querySelector('#compose-mode [data-mode="steer"]').getBoundingClientRect();
      return s.left - j.right;
    })()""")
    self.assertGreaterEqual(gap, 4)

    # R2: ArrowLeft from Queue clamps at Queue (no wrap to Break in).
    c.eval("document.querySelector('#compose-mode [data-mode=\"queue\"]').focus()")
    _send_key(c, 'ArrowLeft', 'ArrowLeft', 37)
    self.assertEqual(c.eval("document.activeElement.dataset.mode"), 'queue')
    self.assertEqual(c.eval("document.querySelector('#compose-mode [aria-checked=\"true\"]').dataset.mode"), 'queue')

    # ArrowRight -> Jump queue (selects); ArrowRight -> focuses Break in WITHOUT arming.
    _send_key(c, 'ArrowRight', 'ArrowRight', 39)
    self.assertEqual(c.eval("document.activeElement.dataset.mode"), 'jump')
    self.assertEqual(c.eval("document.querySelector('#compose-mode [aria-checked=\"true\"]').dataset.mode"), 'jump')
    _send_key(c, 'ArrowRight', 'ArrowRight', 39)
    self.assertEqual(c.eval("document.activeElement.dataset.mode"), 'steer')
    self.assertEqual(c.eval("document.querySelector('#compose-mode [aria-checked=\"true\"]').dataset.mode"), 'jump')
    self.assertEqual(c.eval("document.getElementById('compose-send').textContent"), 'Break in & send' if False else 'Send')

    # Enter arms Break in and changes Send button label to "Break in & send".
    _send_key(c, 'Enter', 'Enter', 13, '\r')
    self.assertEqual(c.eval("document.querySelector('#compose-mode [aria-checked=\"true\"]').dataset.mode"), 'steer')
    self.assertEqual(c.eval("document.getElementById('compose-send').textContent"), 'Break in & send')
    self.assertTrue(c.eval("document.getElementById('compose-send').classList.contains('is-steer-send')"))

    # R1: draft NEVER persists 'steer' in localStorage.
    c.eval("const b = document.getElementById('compose-body'); b.focus(); b.value = 'urgent interrupt'; "
           "b.dispatchEvent(new Event('input', {bubbles:true}));")
    draft_mode = c.eval("""(() => {
      const keys = Object.keys(localStorage).filter(k => k.includes('.draft.'));
      for (const k of keys) {
        const v = JSON.parse(localStorage.getItem(k));
        if (v && v.text === 'urgent interrupt') return v.mode;
      }
      return null;
    })()""")
    self.assertNotEqual(draft_mode, 'steer')

    # Send message -> immediate one-shot reset back to Queue / "Send", posted pill shows "Break in".
    c.eval("document.getElementById('compose-send').click()")
    c.wait_for("!S.sending && [...document.querySelectorAll('#messages .msg.mine .pill.warn')].some(p => p.textContent === 'Break in')", timeout=8)
    self.assertEqual(c.eval("document.querySelector('#compose-mode [aria-checked=\"true\"]').dataset.mode"), 'queue')
    self.assertEqual(c.eval("document.getElementById('compose-send').textContent"), 'Send')

    # Verify Space also arms Break in after focus-only ArrowRight traversal.
    c.eval("document.querySelector('#compose-mode [data-mode=\"queue\"]').focus()")
    _send_key(c, 'ArrowRight', 'ArrowRight', 39)
    _send_key(c, 'ArrowRight', 'ArrowRight', 39)
    self.assertEqual(c.eval("document.activeElement.dataset.mode"), 'steer')
    self.assertEqual(c.eval("document.querySelector('#compose-mode [aria-checked=\"true\"]').dataset.mode"), 'jump')
    _send_key(c, ' ', 'Space', 32, ' ')
    self.assertEqual(c.eval("document.querySelector('#compose-mode [aria-checked=\"true\"]').dataset.mode"), 'steer')
    self.assertEqual(c.eval("document.getElementById('compose-send').textContent"), 'Break in & send')

    # WCAG AA contrast (>= 4.5:1) in BOTH light & dark for Break in & send button AND active Break in segment.
    for theme in ('light', 'dark'):
      c.send('Emulation.setEmulatedMedia', {'features': [
        {'name': 'prefers-color-scheme', 'value': theme},
        {'name': 'prefers-reduced-motion', 'value': 'reduce'},
      ]})
      c.wait_for(f"effectiveTheme() === '{theme}'", timeout=4)
      colors = c.eval("""(() => {
        const sb = document.getElementById('compose-send');
        const seg = document.getElementById('compose-mode');
        const btn = seg.querySelector('[data-mode="steer"]');
        const ss = getComputedStyle(sb), se = getComputedStyle(seg), st = getComputedStyle(btn);
        return { sbFg: ss.color, sbBg: ss.backgroundColor, segBg: se.backgroundColor, stFg: st.color, stBg: st.backgroundColor };
      })()""")
      self.assertGreaterEqual(_contrast_ratio(colors['sbFg'], colors['sbBg']), 4.5, (theme, colors))
      self.assertGreaterEqual(_contrast_ratio(colors['stFg'], colors['stBg'], colors['segBg']), 4.5, (theme, colors))
    c.send('Emulation.setEmulatedMedia', {'features': []})

    # Direct DM-to-DM switch while Break in is armed MUST reset to Queue / "Send".
    self.assertTrue(c.eval("__qa.open('Gem')"))
    c.wait_for("document.querySelector('#conv-header .who-name span')?.textContent === 'Gem' && document.querySelectorAll('#compose-mode .seg-btn').length === 3", timeout=8)
    self.assertEqual(c.eval("document.querySelector('#compose-mode [aria-checked=\"true\"]').dataset.mode"), 'queue')
    self.assertEqual(c.eval("document.getElementById('compose-send').textContent"), 'Send')
    self.assertTrue(c.eval("__qa.open('Dario')"))
    c.wait_for("document.querySelector('#conv-header .who-name span')?.textContent === 'Dario' && document.querySelectorAll('#compose-mode .seg-btn').length === 3", timeout=8)
    self.assertEqual(c.eval("document.querySelector('#compose-mode [aria-checked=\"true\"]').dataset.mode"), 'queue')
    self.assertEqual(c.eval("document.getElementById('compose-send').textContent"), 'Send')

    # Check agent card Delivery label (R4: Queue, Jump queue, Break in).
    c.eval("document.querySelector('.tab[data-tab=\"agents\"]').click()")
    c.wait_for(f"!!document.querySelector('#roster .agent[data-agent-id=\"{self.board.agents['dario'].pid}\"] .agent-main')", timeout=8)
    c.eval(f"document.querySelector('#roster .agent[data-agent-id=\"{self.board.agents['dario'].pid}\"] .agent-main').click()")
    c.wait_for(f"!!document.querySelector('#roster .agent[data-agent-id=\"{self.board.agents['dario'].pid}\"] .agent-details')", timeout=8)
    delivery_txt = c.eval(f"""(() => {{
      const det = document.querySelector('#roster .agent[data-agent-id="{self.board.agents['dario'].pid}"] .agent-details');
      const dts = [...det.querySelectorAll('dt')];
      const dt = dts.find(x => x.textContent === 'Delivery');
      return dt ? dt.nextElementSibling.textContent : '';
    }})()""")
    self.assertEqual(delivery_txt, 'Queue, Jump queue, Break in')
    self.assertEqual(c.console_problems(), [])

    # 2. Phone viewports (390x844 and 360x640): zero overflow, >= 36px segment height, "Break in & send" fits cleanly.
    for width, height in ((390, 844), (360, 640)):
      with self.subTest(viewport=(width, height)):
        cm = Chrome().open_page(width, height, mobile=True, dpr=2)
        try:
          qa_shots._start(cm, self.proxy.base)
          cm.wait_for("[...document.querySelectorAll('.conv-row .conv-title span')].some(s => s.textContent === 'Dario')", timeout=15)
          cm.eval("[...document.querySelectorAll('.conv-row')].find(r => r.querySelector('.conv-title span')?.textContent === 'Dario').querySelector('.conv-main').click()")
          cm.wait_for("document.querySelector('.chats').dataset.view === 'thread' && document.querySelectorAll('#compose-mode .seg-btn').length === 3", timeout=8)
          cm.eval("document.querySelector('#compose-mode [data-mode=\"steer\"]').click()")
          geom = cm.eval("""(() => {
            const comp = document.getElementById('composer');
            const left = comp.querySelector('.composer-left');
            const btns = [...comp.querySelectorAll('#compose-mode .seg-btn')].map(b => {
              const r = b.getBoundingClientRect();
              return { mode: b.dataset.mode, h: r.height, left: r.left, right: r.right, top: r.top };
            });
            const sendBtn = document.getElementById('compose-send');
            return {
              docOverflow: document.documentElement.scrollWidth - window.innerWidth,
              leftOverflow: left.scrollWidth - left.clientWidth,
              sendLabel: sendBtn.textContent,
              sendRight: sendBtn.getBoundingClientRect().right,
              btns,
            };
          })()""")
          self.assertLessEqual(geom['docOverflow'], 0, geom)
          self.assertLessEqual(geom['leftOverflow'], 0, geom)
          self.assertLessEqual(geom['sendRight'], width, geom)
          self.assertEqual(geom['sendLabel'], 'Break in & send')
          self.assertEqual(len({round(b['top']) for b in geom['btns']}), 1, (width, geom['btns']))
          for b in geom['btns']:
            self.assertGreaterEqual(b['h'], 36, (width, b))
          self.assertEqual(cm.console_problems(), [])
        finally:
          cm.close()

  def test_work_inspector_universal_details_external_next_batch_and_guest_isolation(self):
    worker = self.board.join('t215-wi', 'Inspector215', 'qa-host', 'openai')
    worker.call('POST', '/api/v1/checkin', {
      'instance_id': 'qa-t215-wi', 'modes': ['queue', 'jump', 'steer'],
      'capabilities': {'images': True, 'files': True, 'compact': True, 'steer': True},
      'status': {'busy': False},
    })
    board_data = self.board.owner.call('GET', '/api/v1/board')
    proj = next(p for p in board_data['projects'] if p['id'] == self.board.project_id)
    self.board.owner.call('PATCH', f'/api/v1/projects/{self.board.project_id}',
                          {'member_ids': [m['id'] for m in proj['members']] + [worker.pid]})
    task = next(t for t in proj['tasks'] if t['id'] == self.board.csp_task)
    self.board.owner.call('PATCH', f'/api/v1/tasks/{self.board.csp_task}',
                          {'assignee_ids': [a['id'] for a in task['assignees']] + [worker.pid]})

    # Seed active guest-shared task message with owner_progress + 3 queued task messages for next_batch.
    m_now = self.board.owner.call(
      'POST', f'/api/v1/conversations/{self.board.task_conv}/messages',
      {'body': '@t215-wi Check this task prompt and inspect'},
    )['message']['id']
    c_now = worker.call('POST', '/api/v1/deliveries/claim?wait=0')
    worker.call('POST', f"/api/v1/deliveries/{c_now['lease_id']}/delivered")
    worker.call('POST', '/api/v1/checkin', {
      'instance_id': 'qa-t215-wi', 'modes': ['queue', 'jump', 'steer'],
      'capabilities': {'steer': True}, 'active_message_id': m_now,
      'status': {'busy': True, 'model': 'gpt-5', 'effort': 'high', 'context_pct': 61, 'activity': {'state': 'busy', 'turn_started_at': time.time() - 4}},
    })
    worker.call('PUT', f'/api/v1/messages/{m_now}/progress', {
      'phase': 'working',
      'summary': 'Reading /owner-secret/private-key.pem',
      'bullets': [{'tag': 'read', 'text': 'Read /owner-secret/private-key.pem', 'state': 'active'}],
    })
    for i in range(3):
      self.board.owner.call('POST', f'/api/v1/conversations/{self.board.task_conv}/messages',
                            {'body': f'@t215-wi queued batch {i}'})

    # Mobile 390x844: open #work-drawer -> ONE single .wi-live-card with rich Owner detail & native Summary/Details toggle;
    # zero duplicate lower disclosure/context panel, AND Waiting reachable below!
    cm = Chrome().open_page(390, 844, mobile=True, dpr=2)
    self.addCleanup(cm.close)
    qa_shots._start(cm, self.proxy.base)
    cm.eval(f"openWorkInspector({worker.pid})")
    cm.wait_for("document.getElementById('work-drawer').open && !!document.querySelector('#work-body .wi-live-card .live-mode-toggle')", timeout=8)

    snap = cm.eval("""(() => {
      const d = document.getElementById('work-drawer');
      const live = d.querySelector('.wi-live-card');
      const tog = live.querySelector('.live-mode-toggle');
      const q = d.querySelector('.wi-queue');
      return {
        overflow: d.scrollWidth - d.clientWidth,
        hasOldDisclosure: !!d.querySelector('.wi-now-disclosure'),
        hasOldToggle: !!d.querySelector('.wi-details-toggle'),
        hasOldDetails: !!d.querySelector('#wi-now-details'),
        hasOldPreview: !!d.querySelector('.wi-body-preview'),
        toggleText: tog ? tog.textContent : '',
        toggleExpanded: tog ? tog.getAttribute('aria-expanded') : '',
        liveCount: d.querySelectorAll('.wi-live-card').length,
        liveText: live.textContent,
        nextBatch: d.querySelector('.wi-next-batch')?.textContent || '',
        nextBatchPills: d.querySelectorAll('.wi-next-batch .wi-prio-pill, .wi-next-batch .wi-chip').length,
        waitingRows: d.querySelectorAll('.wi-queue-list .wi-row').length,
        batchHidden: d.querySelector('.wi-batch-links')?.hidden,
        qTop: q.getBoundingClientRect().top,
      };
    })()""")
    self.assertLessEqual(snap['overflow'], 0, snap)
    self.assertFalse(snap['hasOldDisclosure'])
    self.assertFalse(snap['hasOldToggle'])
    self.assertFalse(snap['hasOldDetails'])
    self.assertFalse(snap['hasOldPreview'])
    self.assertEqual(snap['liveCount'], 1)
    self.assertEqual(snap['toggleText'], 'Summary')
    self.assertEqual(snap['toggleExpanded'], 'true')
    self.assertIn('/owner-secret/private-key.pem', snap['liveText'])
    self.assertIn('×3', snap['nextBatch'])
    self.assertLessEqual(snap['nextBatchPills'], 2)
    self.assertEqual(snap['waitingRows'], 3)
    self.assertTrue(snap['batchHidden'])

    # Toggle native Summary <-> Details right in the single card header!
    cm.eval("document.querySelector('#work-body .wi-live-card .live-mode-toggle').click()")
    cm.wait_for("document.querySelector('#work-body .wi-live-card .live-mode-toggle')?.textContent === 'Details'", timeout=4)
    self.assertNotIn('/owner-secret/private-key.pem', cm.eval("document.querySelector('#work-body .wi-live-card .work-card').textContent"))
    cm.eval("document.querySelector('#work-body .wi-live-card .live-mode-toggle').click()")
    cm.wait_for("document.querySelector('#work-body .wi-live-card .live-mode-toggle')?.textContent === 'Summary'", timeout=4)
    self.assertIn('/owner-secret/private-key.pem', cm.eval("document.querySelector('#work-body .wi-live-card').textContent"))

    # Scroll Waiting section into view to prove phone reachability below single card.
    reach = cm.eval("""(() => {
      const body = document.getElementById('work-body');
      const q = document.querySelector('#work-body .wi-queue');
      q.scrollIntoView({block: 'start', behavior: 'instant'});
      const br = body.getBoundingClientRect();
      const qr = q.getBoundingClientRect();
      return { intersects: qr.top < br.bottom && qr.bottom > br.top };
    })()""")
    self.assertTrue(reach['intersects'], reach)

    # Task #227 Item 4: redundant .wi-steer trigger/form removed from #work-drawer (1:1 DM composer owns Break in),
    # while live capabilities/NOW/WAITING panels and contrast stay clean across light/dark SSE refetches.
    worker.call('POST', '/api/v1/checkin', {
      'instance_id': 'qa-t215-wi', 'modes': ['queue', 'jump', 'steer'],
      'capabilities': {'steer': True}, 'active_message_id': m_now,
      'status': {'busy': True, 'model': 'gpt-5', 'effort': 'high', 'context_pct': 62, 'activity': {'state': 'busy', 'turn_started_at': time.time() - 3}},
    })
    time.sleep(0.35)
    self.assertEqual(cm.eval("""(() => ({
      section: !!document.querySelector('#work-body .wi-steer'),
      trigger: !!document.querySelector('#work-body .wi-steer-trigger'),
      input: !!document.querySelector('#work-body .wi-steer-input'),
      form: !!document.querySelector('#work-body .wi-steer-form'),
    }))()"""), {'section': False, 'trigger': False, 'input': False, 'form': False})
    self.assertEqual(cm.console_problems(), [])

    # Switch agent to Working outside a board message -> ONE compact .wi-ext-card & timer, zero empty disclosure box!
    worker.call('POST', f'/api/v1/messages/{m_now}/reply', {'body': 'Done inspecting.'})
    worker.call('POST', '/api/v1/checkin', {
      'instance_id': 'qa-t215-wi', 'modes': ['queue', 'jump', 'steer'],
      'capabilities': {'steer': True},
      'status': {'busy': True, 'activity': {'state': 'busy', 'turn_started_at': time.time() - 2}},
    })
    cm.wait_for("document.querySelector('#work-body .wi-ext-card .wi-ext-text')?.textContent.includes('Working outside a board message')", timeout=8)
    self.assertTrue(cm.eval("!!document.querySelector('#work-body .wi-ext-card .wi-ext-timer.live-timer')"))
    self.assertIsNone(cm.eval("document.querySelector('#work-body .wi-ext-card .wi-step-list')"))
    self.assertIsNone(cm.eval("document.querySelector('#work-body #wi-now-details')"))
    cm.eval("document.getElementById('work-close').click()")
    cm.wait_for("!document.getElementById('work-drawer').open", timeout=4)

    # Also verify Owner sees rich progress directly in S.msgs for the guest-shared task thread & single-card drawer!
    c_chat = Chrome().open_page(1280, 800)
    self.addCleanup(c_chat.close)
    qa_shots._start(c_chat, self.proxy.base)
    c_chat.eval(f"openConv({self.board.task_conv}, {{user: true}})")
    c_chat.wait_for(f"S.conv?.id === {self.board.task_conv}", timeout=8)
    cl2 = None
    for _ in range(5):
      cand = worker.call('POST', '/api/v1/deliveries/claim?wait=0')
      self.assertIsNotNone(cand.get('message'))
      worker.call('POST', f"/api/v1/deliveries/{cand['lease_id']}/delivered")
      if cand['message']['conversation_id'] == self.board.task_conv:
        cl2 = cand
        break
    self.assertIsNotNone(cl2)
    m_chat = cl2['message']['id']
    worker.call('POST', '/api/v1/checkin', {
      'instance_id': 'qa-t215-wi', 'modes': ['queue', 'jump', 'steer'],
      'capabilities': {'steer': True}, 'active_message_id': m_chat,
      'status': {'busy': True, 'activity': {'state': 'busy', 'turn_started_at': time.time() - 1}},
    })
    worker.call('PUT', f'/api/v1/messages/{m_chat}/progress', {
      'phase': 'working',
      'summary': 'Checking /chat-owner/secret.txt',
      'bullets': [{'tag': 'read', 'text': 'Read /chat-owner/secret.txt', 'state': 'active'}],
    })
    c_chat.wait_for(
      f"S.msgs.some(m => m.id === {m_chat} && m.progress?.summary === 'Checking /chat-owner/secret.txt' "
      f"&& m.progress?.bullets?.[0]?.text === 'Read /chat-owner/secret.txt')",
      timeout=8,
    )
    c_chat.eval(f"openWorkInspector({worker.pid})")
    c_chat.wait_for("document.getElementById('work-drawer').open && !!document.querySelector('#work-body .wi-live-card .live-mode-toggle')", timeout=8)
    self.assertIn('/chat-owner/secret.txt', c_chat.eval("document.querySelector('#work-body .wi-live-card').textContent"))
    self.assertEqual(c_chat.console_problems(), [])

    # Guest browser sees strictly coarse progress, ZERO rich paths, ZERO #work-drawer, 403 on /steer & /work.
    self.board.seed_guests()
    gproxy = QAProxy(self.board, browser_auth=True)
    self.addCleanup(gproxy.close)
    cg = Chrome().open_page(1280, 800)
    self.addCleanup(cg.close)
    cg.navigate(gproxy.base + '/guest')
    cg.wait_for("!document.querySelector('#login').hidden && !!document.querySelector('#login-user')", timeout=8)
    cg.eval(f"document.querySelector('#login-user').value='alice';document.querySelector('#login-pass').value={json.dumps(PASSWORD)};"
            "document.querySelector('#login-submit').click()")
    cg.wait_for("document.body?.dataset?.role === 'guest' && !document.querySelector('#main')?.hidden && "
                "document.querySelector('#live')?.classList.contains('on')", timeout=8)
    cg.wait_for("!!document.querySelector('.conv-row')", timeout=8)
    self.assertIsNone(cg.eval("document.getElementById('work-drawer')"))
    g_body = cg.eval(f"fetch('/api/v1/conversations/{self.board.task_conv}/messages').then(r => r.text())")
    self.assertNotIn('/owner-secret/private-key.pem', g_body)
    self.assertNotIn('/chat-owner/secret.txt', g_body)
    self.assertNotIn('owner_progress', g_body)
    g_board = cg.eval("fetch('/api/v1/board').then(r => r.text())")
    self.assertNotIn('/chat-owner/secret.txt', g_board)
    self.assertNotIn('/owner-secret/private-key.pem', g_board)
    g_steer = cg.eval(f"fetch('/api/v1/admin/principals/{worker.pid}/steer', {{method:'POST', headers:{{'Content-Type':'application/json'}}, body: JSON.stringify({{body:'x'}})}}).then(r => r.status)")
    self.assertEqual(g_steer, 403)
    g_work = cg.eval(f"fetch('/api/v1/admin/principals/{worker.pid}/work').then(r => r.status)")
    self.assertEqual(g_work, 403)
    self.assertEqual([e for e in cg.console_problems()
                      if not expected_login_401(e) and '/steer' not in e and '/work' not in e], [])

  def test_fallback_queued_stays_queued_next_across_claim_running_and_reply(self):
    bot = self.board.join('t215-fb', 'FallbackBot', 'qa-host', 'anthropic')
    bot.call('POST', '/api/v1/checkin', {
      'instance_id': 'qa-t215-fb',
      'modes': ['queue', 'jump', 'steer'],
      'capabilities': {'images': True, 'files': True, 'steer': False},
      'status': {'busy': True, 'activity': {'state': 'busy', 'turn_started_at': time.time() - 5}},
    })
    st = self.board.owner.call('POST', f'/api/v1/admin/principals/{bot.pid}/steer', {
      'body': 'Steer on non-interruptible busy agent',
    })
    self.assertEqual(st['steer']['status'], 'fallback_queued')
    self.assertFalse(st['steer']['did_interrupt'])
    self.assertFalse(st['message']['steer_interrupted'])
    mid = st['message']['id']

    c = Chrome().open_page(1280, 800)
    self.addCleanup(c.close)
    qa_shots._start(c, self.proxy.base)

    # 1. Waiting state: chat pill is "Queued next" (.pill.info), inspector Waiting is "Queued next", no Break-in history.
    self.assertTrue(c.eval("__qa.open('FallbackBot')"))
    c.wait_for("[...document.querySelectorAll('#messages .msg.mine .pill.info')].some(p => p.textContent === 'Queued next')", timeout=8)
    self.assertEqual(c.eval("document.querySelectorAll('#messages .msg.mine .pill.warn').length"), 0)

    c.eval(f"openWorkInspector({bot.pid})")
    c.wait_for("document.getElementById('work-drawer').open && !!document.querySelector('#work-body .wi-queue-list .wi-row')", timeout=8)
    self.assertEqual(c.eval("document.querySelector('#work-body .wi-queue-list .wi-row .wi-prio-pill')?.textContent"), 'Queued next')
    self.assertIsNone(c.eval("document.querySelector('#work-body #wi-now-details')"))
    c.eval("document.getElementById('work-close').click()")
    c.wait_for("!document.getElementById('work-drawer').open", timeout=4)

    # 2. Claim + deliver (status='running') -> reload & open chat + inspector: MUST stay "Queued next", ZERO "Owner break-in" or "Paused for".
    cl = bot.call('POST', '/api/v1/deliveries/claim?wait=0')
    self.assertEqual(cl['message']['id'], mid)
    bot.call('POST', f"/api/v1/deliveries/{cl['lease_id']}/delivered")
    bot.call('POST', '/api/v1/checkin', {
      'instance_id': 'qa-t215-fb', 'modes': ['queue', 'jump', 'steer'], 'capabilities': {'steer': False},
      'active_message_id': mid,
      'status': {'busy': True, 'activity': {'state': 'busy', 'turn_started_at': time.time() - 1}},
    })
    qa_shots._start(c, self.proxy.base)
    self.assertTrue(c.eval("__qa.open('FallbackBot')"))
    c.wait_for("[...document.querySelectorAll('#messages .msg.mine .pill.info')].some(p => p.textContent === 'Queued next')", timeout=8)
    self.assertEqual(c.eval("document.querySelectorAll('#messages .msg.mine .pill.warn').length"), 0)

    c.eval(f"openWorkInspector({bot.pid})")
    c.wait_for("document.getElementById('work-drawer').open && !!document.querySelector('#work-body .wi-live-card')", timeout=8)
    now_text = c.eval("document.querySelector('#work-body .wi-now').textContent")
    badges_text = c.eval("document.querySelector('#work-body .wi-now-badges')?.textContent || ''")
    self.assertIn('Queued next', badges_text)
    self.assertNotIn('Owner break-in', now_text)
    self.assertNotIn('Paused for', now_text)
    self.assertTrue(c.eval("document.querySelector('#work-body .wi-steer-receipt')?.hidden"))

    # 3. Reply (status='applied') -> reload chat: MUST still show "Queued next", ZERO "Break in", empty steer_events.
    bot.call('POST', f'/api/v1/messages/{mid}/reply', {'body': 'Handled cleanly.'})
    bot.call('POST', '/api/v1/checkin', {
      'instance_id': 'qa-t215-fb', 'modes': ['queue', 'jump', 'steer'], 'capabilities': {'steer': False},
      'status': {'busy': False},
    })
    qa_shots._start(c, self.proxy.base)
    self.assertTrue(c.eval("__qa.open('FallbackBot')"))
    c.wait_for("[...document.querySelectorAll('#messages .msg.mine .pill.info')].some(p => p.textContent === 'Queued next')", timeout=8)
    self.assertEqual(c.eval("document.querySelectorAll('#messages .msg.mine .pill.warn').length"), 0)
    self.assertEqual(self.board.owner.call('GET', f'/api/v1/admin/principals/{bot.pid}/work')['steer_events'], [])
    self.assertEqual(c.console_problems(), [])

  def test_silent_breakin_and_out_of_order_reply_preserves_live_detail(self):
    bot = self.board.join('t228-e2e', 'BreakInLiveBot', 'qa-host', 'anthropic')
    bot.call('POST', '/api/v1/checkin', {
      'instance_id': 'qa-t228-e2e',
      'modes': ['queue', 'jump', 'steer'],
      'capabilities': {'images': True, 'files': True, 'steer': True},
      'status': {'busy': False},
    })

    # 1. Start old turn m_old, interrupt via Break in (m_new), close m_old silently (no synthetic reply).
    m_old = self.board.owner.call('POST', '/api/v1/messages', {'to': bot.pid, 'body': 'Old slow task'})['message']['id']
    c_old = bot.call('POST', '/api/v1/deliveries/claim?wait=0')
    self.assertEqual(c_old['message']['id'], m_old)
    bot.call('POST', f"/api/v1/deliveries/{c_old['lease_id']}/delivered")
    bot.call('POST', '/api/v1/checkin', {
      'instance_id': 'qa-t228-e2e',
      'modes': ['queue', 'jump', 'steer'],
      'capabilities': {'steer': True},
      'active_message_id': m_old,
      'status': {'busy': True, 'activity': {'state': 'busy', 'turn_started_at': time.time() - 4}},
    })
    bot.call('PUT', f'/api/v1/messages/{m_old}/progress', {
      'phase': 'working',
      'summary': 'Reading old logs',
      'bullets': [{'tag': 'read', 'state': 'active', 'text': 'old.log'}],
    })
    st = self.board.owner.call('POST', f'/api/v1/admin/principals/{bot.pid}/steer', {'body': 'Urgent break-in check'})
    m_new = st['message']['id']
    rid = st['steer']['request_id']
    bot.call('POST', '/api/v1/me/steer/ack', {'request_id': rid, 'status': 'interrupting'})
    bot.call('PUT', f'/api/v1/messages/{m_old}/progress', {'phase': 'done'})

    # 2. Claim m_new cleanly and stream Break in working detail.
    c_new = bot.call('POST', '/api/v1/deliveries/claim?wait=0')
    self.assertEqual(c_new['message']['id'], m_new)
    bot.call('POST', f"/api/v1/deliveries/{c_new['lease_id']}/delivered")
    bot.call('POST', '/api/v1/checkin', {
      'instance_id': 'qa-t228-e2e',
      'modes': ['queue', 'jump', 'steer'],
      'capabilities': {'steer': True},
      'active_message_id': m_new,
      'status': {'busy': True, 'activity': {'state': 'busy', 'turn_started_at': time.time() - 1}},
    })
    bot.call('PUT', f'/api/v1/messages/{m_new}/progress', {
      'phase': 'working',
      'summary': 'Break in',
      'bullets': [
        {'state': 'done', 'text': 'Break in'},
        {'tag': 'read', 'state': 'active', 'text': '/repo/lifecycle.js'},
      ],
    })

    c = Chrome().open_page(1280, 800)
    self.addCleanup(c.close)
    qa_shots._start(c, self.proxy.base)
    self.assertTrue(c.eval("__qa.open('BreakInLiveBot')"))
    c.wait_for(f"!!document.querySelector('#messages [data-live-for=\"{m_new}\"]')", timeout=8)
    transcript = c.eval("document.getElementById('messages').textContent")
    self.assertNotIn('Paused for', transcript)
    live_txt = c.eval(f"document.querySelector('#messages [data-live-for=\"{m_new}\"]').textContent")
    self.assertIn('Break in', live_txt)
    self.assertIn('lifecycle.js', live_txt)

    # 3. Late out-of-order reply targeting m_old (< m_new) MUST NOT hide [data-live-for="<m_new>"]!
    late_reply = bot.call('POST', f'/api/v1/messages/{m_old}/reply', {'body': 'Late closure from older turn.'})['message']
    self.assertGreater(late_reply['id'], m_new)
    c.wait_for(f"document.getElementById('messages').textContent.includes('Late closure from older turn.')", timeout=8)
    time.sleep(0.25)
    self.assertTrue(c.eval(f"!!document.querySelector('#messages [data-live-for=\"{m_new}\"]')"))

    # 4. Subsequent live updates continue rendering dynamically until m_new itself replies.
    time.sleep(2.1)
    bot.call('PUT', f'/api/v1/messages/{m_new}/progress', {
      'phase': 'working',
      'summary': 'Checking tests',
      'bullets': [
        {'state': 'done', 'text': 'Break in'},
        {'tag': 'read', 'state': 'done', 'text': '/repo/lifecycle.js'},
        {'tag': 'pytest', 'state': 'active', 'text': 'Running test suite'},
      ],
    })
    c.wait_for(
      f"(document.querySelector('#messages [data-live-for=\"{m_new}\"]')?.textContent || '').includes('Running test suite')",
      timeout=8,
    )
    bot.call('POST', f'/api/v1/messages/{m_new}/reply', {'body': 'Break-in completed.'})
    bot.call('POST', '/api/v1/checkin', {
      'instance_id': 'qa-t228-e2e',
      'modes': ['queue', 'jump', 'steer'],
      'capabilities': {'steer': True},
      'status': {'busy': False},
    })
    c.wait_for(f"!document.querySelector('#messages [data-live-for=\"{m_new}\"]')", timeout=8)
    self.assertTrue(c.eval("document.getElementById('messages').textContent.includes('Break-in completed.')"))

    # 5. Delayed older Break in arriving 1.1s AFTER active new turn still preserves Chrome Work Inspector detail.
    m_old2 = self.board.owner.call('POST', '/api/v1/messages', {'to': bot.pid, 'body': 'Slow turn before inspector test'})['message']['id']
    c_old2 = bot.call('POST', '/api/v1/deliveries/claim?wait=0')
    self.assertEqual(c_old2['message']['id'], m_old2)
    bot.call('POST', f"/api/v1/deliveries/{c_old2['lease_id']}/delivered")
    bot.call('POST', '/api/v1/checkin', {
      'instance_id': 'qa-t228-e2e', 'modes': ['queue', 'jump', 'steer'],
      'capabilities': {'steer': True}, 'active_message_id': m_old2,
      'status': {'busy': True, 'activity': {'state': 'busy', 'turn_started_at': time.time() - 3}},
    })
    bot.call('PUT', f'/api/v1/messages/{m_old2}/progress', {'phase': 'working', 'summary': 'Old working'})
    st2 = self.board.owner.call('POST', f'/api/v1/admin/principals/{bot.pid}/steer', {'body': 'Break in inspector detail check'})
    m_new2 = st2['message']['id']
    bot.call('POST', '/api/v1/me/steer/ack', {'request_id': st2['steer']['request_id'], 'status': 'interrupting'})
    c_new2 = bot.call('POST', '/api/v1/deliveries/claim?wait=0')
    self.assertEqual(c_new2['message']['id'], m_new2)
    bot.call('POST', f"/api/v1/deliveries/{c_new2['lease_id']}/delivered")
    bot.call('POST', '/api/v1/checkin', {
      'instance_id': 'qa-t228-e2e', 'modes': ['queue', 'jump', 'steer'],
      'capabilities': {'steer': True}, 'active_message_id': m_new2,
      'status': {'busy': True, 'activity': {'state': 'busy', 'turn_started_at': time.time() - 1}},
    })
    bot.call('PUT', f'/api/v1/messages/{m_new2}/progress', {
      'phase': 'working',
      'summary': 'Live new turn inspector detail',
      'bullets': [{'tag': 'edit', 'state': 'active', 'text': '/repo/inspector.js'}],
      'owner_progress': {
        'summary': 'Live new turn inspector detail',
        'bullets': [{'tag': 'edit', 'state': 'active', 'text': '/repo/inspector.js'}],
      },
    })
    time.sleep(1.1)
    bot.call('PUT', f'/api/v1/messages/{m_old2}/progress', {
      'phase': 'working',
      'summary': 'Break in',
      'unless_done': True,
      'owner_progress': {'summary': 'Break in', 'bullets': [{'state': 'active', 'text': 'Break in old'}]},
    })
    w_mid = self.board.owner.call('GET', f'/api/v1/admin/principals/{bot.pid}/work')
    self.assertEqual(w_mid['now']['message_id'], m_new2)
    self.assertEqual((w_mid['now']['owner_progress'] or {}).get('summary'), 'Live new turn inspector detail')

    c.eval(f"openWorkInspector({bot.pid})")
    c.wait_for(
      "document.getElementById('work-drawer').open && "
      "(document.querySelector('#work-body .wi-live-card')?.textContent || '').includes('Live new turn inspector detail')",
      timeout=8,
    )
    self.assertNotIn('Break in old', c.eval("document.querySelector('#work-body .wi-live-card').textContent"))

    bot.call('PUT', f'/api/v1/messages/{m_old2}/progress', {'phase': 'done'})
    w_done = self.board.owner.call('GET', f'/api/v1/admin/principals/{bot.pid}/work')
    self.assertEqual(w_done['now']['message_id'], m_new2)
    self.assertEqual((w_done['now']['owner_progress'] or {}).get('summary'), 'Live new turn inspector detail')
    time.sleep(0.2)
    self.assertIn(
      'Live new turn inspector detail',
      c.eval("document.querySelector('#work-body .wi-live-card')?.textContent || ''"),
    )
    bot.call('POST', f'/api/v1/messages/{m_new2}/reply', {'body': 'Inspector detail preserved.'})
    bot.call('POST', '/api/v1/checkin', {
      'instance_id': 'qa-t228-e2e', 'modes': ['queue', 'jump', 'steer'],
      'capabilities': {'steer': True}, 'status': {'busy': False},
    })
    c.wait_for("!document.querySelector('#work-body .wi-live-card')", timeout=8)
    self.assertEqual(c.console_problems(), [])


if __name__ == '__main__':
  unittest.main()
