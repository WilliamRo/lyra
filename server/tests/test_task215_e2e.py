"""Headless Chromium E2E tests for Task #215 Phase 1 (desktop 1280x800, phone 390x844, 360x640):
- Owner DM 3-way Queue / Jump queue / Break in mode selector (R1-R4, arrow clamp, focus-only, Enter/Space, one-shot reset, geometry)
- Universal Now Details across guest-shared task (owner_progress + guest coarse isolation) and external_work fallback
- Next batch preview header + collapsible Break in... composer in #work-drawer on 390x844 mobile.
"""

from contextlib import closing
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

  def assert_composer_row(self, chrome, width, controls):
    geom = chrome.eval("""(() => {
      const left = document.querySelector('.composer-left');
      const boxes = [...document.querySelectorAll('#compose-attach, #compose-mode button, #compose-send')]
        .map(b => b.getBoundingClientRect().toJSON());
      return {boxes, docOverflow:document.documentElement.scrollWidth-innerWidth, leftOverflow:left.scrollWidth-left.clientWidth};
    })()""")
    self.assertLessEqual(geom['docOverflow'], 0, geom)
    self.assertLessEqual(geom['leftOverflow'], 0, geom)
    boxes = geom['boxes']
    self.assertEqual(len(boxes), controls)
    self.assertGreaterEqual(boxes[0]['left'], 0)
    self.assertLessEqual(boxes[-1]['right'], width)
    for box in boxes:
      self.assertGreaterEqual(box['height'], 36, boxes)
      self.assertAlmostEqual(box['top'], boxes[0]['top'], delta=4, msg=boxes)
    for a, b in zip(boxes, boxes[1:]):
      self.assertLessEqual(a['right'], b['left'], boxes)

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

    # Resize the same armed composer across the inclusive breakpoint in both directions.
    for width, expected, send in ((640, 'Queue|Jump|Break', '⚡ Send'), (641, labels, 'Break in & send')):
      c.send('Emulation.setDeviceMetricsOverride', {'width': width, 'height': 844, 'deviceScaleFactor': 1, 'mobile': False})
      c.wait_for(f"[...document.querySelectorAll('#compose-mode button')].map(b => b.textContent).join('|') === '{expected}'"
                 f" && document.getElementById('compose-send').textContent === '{send}'")
      self.assertEqual(c.eval("document.querySelector('#compose-mode [aria-checked=true]').dataset.mode"), 'steer')
    c.send('Emulation.clearDeviceMetricsOverride')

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

    # Portrait toolbar geometry with the keyboard closed, open and in short-viewport mode.
    for width, height in ((390, 844), (360, 640)):
      with self.subTest(viewport=(width, height)):
        cm = Chrome().open_page(width, height, mobile=True, dpr=2)
        try:
          qa_shots._start(cm, self.proxy.base)
          cm.wait_for("[...document.querySelectorAll('.conv-row .conv-title span')].some(s => s.textContent === 'Dario')", timeout=15)
          cm.eval("[...document.querySelectorAll('.conv-row')].find(r => r.querySelector('.conv-title span')?.textContent === 'Dario').querySelector('.conv-main').click()")
          cm.wait_for("document.querySelector('.chats').dataset.view === 'thread' && document.querySelectorAll('#compose-mode .seg-btn').length === 3", timeout=8)
          cm.eval("document.querySelector('#compose-mode [data-mode=\"steer\"]').click()")
          self.assertEqual(cm.eval("[...document.querySelectorAll('#compose-mode button')].map(b => b.textContent)"),
                           ['Queue', 'Jump', 'Break'])
          self.assertEqual(cm.eval("[...document.querySelectorAll('#compose-mode button')].map(b => b.ariaLabel)"),
                           ['Queue', 'Jump queue', 'Break in'])
          self.assertEqual(cm.eval("document.querySelector('#compose-send.is-steer-send').textContent"), '⚡ Send')
          self.assertEqual(cm.eval("document.querySelector('#compose-send').dataset.tip"), 'Break in & send (Ctrl+Enter)')
          cm.eval("document.getElementById('compose-body').focus()")
          for visible, fit in ((height, ''), (height - 280, ''), (230, 'compact')):
            if visible < height:
              cm.eval(f"Object.defineProperty(visualViewport, 'height', {{configurable:true, get:()=>{visible}}});"
                      "visualViewport.dispatchEvent(new Event('resize'))")
              cm.wait_for(f"document.documentElement.dataset.kb === '1' && (document.documentElement.dataset.kbFit || '') === '{fit}'")
            self.assert_composer_row(cm, width, controls=5)
          self.assertEqual(cm.console_problems(), [])
        finally:
          cm.close()

  def test_queue_and_steer_composer_keeps_full_labels(self):
    self.board.agents['dario'].call('POST', '/api/v1/checkin', {
      'instance_id': 'qa-dario', 'modes': ['queue', 'steer'], 'capabilities': {'steer': True},
    })
    for width, height in ((360, 640), (390, 844), (1280, 800)):
      with self.subTest(width=width), closing(Chrome().open_page(width, height, mobile=width <= 640)) as c:
        qa_shots._start(c, self.proxy.base)
        c.eval("__qa.open('Dario')")
        c.wait_for("!!document.querySelector('#compose-mode [data-mode=steer]')")
        c.eval("document.querySelector('#compose-mode [data-mode=steer]').click()")
        self.assertEqual(c.eval("[...document.querySelectorAll('#compose-mode button')].map(b => b.textContent)"),
                         ['Queue', 'Break in'])
        self.assertEqual(c.eval("document.querySelector('#compose-send.is-steer-send').textContent"),
                         '⚡ Send' if width <= 640 else 'Break in & send')
        self.assert_composer_row(c, width, controls=4)

  def test_wait_row_avatar_aligns_with_text_only_in_direct_messages(self):
    agent = self.board.agents['dario']
    task = self.board.owner.call('POST', f'/api/v1/projects/{self.board.project_id}/tasks',
                                 {'title': 'Review window', 'assignee_ids': [agent.pid], 'status': 'planning'})['task']
    task_mid = agent.call('POST', f"/api/v1/conversations/{task['conversation_id']}/messages",
                          {'body': '@owner Ready to proceed?'})['message']['id']
    dm_mid = agent.call('POST', '/api/v1/messages', {'to': 'owner', 'body': 'Which window?'})['message']['id']
    for width, height in ((360, 640), (390, 844), (1280, 800)):
      with self.subTest(width=width), closing(Chrome().open_page(width, height, mobile=width <= 640)) as c:
        qa_shots._start(c, self.proxy.base)
        if width <= 640:
          c.eval("__qa.tab('agents')")
        for mid, columns in ((dm_mid, 2), (task_mid, 1)):
          selector = f'.hook-wait [data-needs-key="w:{mid}"]'
          c.wait_for(f"document.querySelector('{selector}')?.offsetWidth > 0")
          layout = c.eval(f"""(() => {{
            const row = document.querySelector('{selector}');
            return {{columns:getComputedStyle(row).gridTemplateColumns.split(' ').length,
              avatar:row.querySelector('.avatar')?.getBoundingClientRect().toJSON() || null,
              text:row.querySelector('.needs-text').getBoundingClientRect().toJSON()}};
          }})()""")
          self.assertEqual(layout['columns'], columns, layout)
          if mid == task_mid:
            self.assertIsNone(layout['avatar'])
          else:
            av, txt = layout['avatar'], layout['text']
            self.assertIsNotNone(av)
            self.assertLessEqual(av['right'], txt['left'] + 1, layout)
            self.assertAlmostEqual(av['y'] + av['height'] / 2, txt['y'] + txt['height'] / 2, delta=4, msg=layout)

  def test_mobile_agents_header_with_custom_order_and_on_demand_seat(self):
    shots = os.environ.get('LYRA_QA_SHOTS')
    seat = self.board.join('pull-seat', 'Pull seat', '', 'example', checkin=False)
    with self.board.app.db.tx() as db:
      db.execute("UPDATE presence SET connector='mcp' WHERE principal_id=?", (seat.pid,))
    self.board.owner.call('PUT', '/api/v1/admin/roster-order',
                          {'version': 1, 'agents': [seat.pid], 'hosts': [], 'providers': [], 'pools': {}})
    mid = seat.call('POST', '/api/v1/messages', {'to': 'owner', 'body': 'Ready to proceed?'})['message']['id']
    for width, height in ((390, 844), (360, 640)):
      with self.subTest(width=width):
        cm = Chrome().open_page(width, height, mobile=True, dpr=2)
        try:
          qa_shots._start(cm, self.proxy.base)
          cm.eval("document.querySelector('.tab[data-tab=agents]').click()")
          cm.wait_for("(S.board?.roster_order?.agents || []).length === 1 && "
                      "document.getElementById('agents-count').textContent.includes('1 on-demand')")
          cm.wait_for(f"!!document.querySelector('.hook-wait [data-needs-key=\"w:{mid}\"] .avatar')")
          self.assertIsNone(cm.eval("document.getElementById('roster-reset-order')"))
          self.assertFalse(cm.eval("document.getElementById('roster-reorder-toggle').hidden"))
          # The seeded count, then a realistic busy board's (M23): one line, nothing wrapped or clipped.
          for count in (None, '30/30 online \u00b7 1 on-demand'):
            header = cm.eval(f"""(() => {{
              const text = {json.dumps(count)};
              if (text) document.getElementById('agents-count').textContent = text;
              const row = document.querySelector('#pane-agents .pane-title-row');
              const rect = row.getBoundingClientRect();
              const title = document.getElementById('agents-title');
              const items = [...row.querySelectorAll('button,#agents-count')];
              return {{left:rect.left, right:rect.right, height:rect.height, overflow:row.scrollWidth-row.clientWidth,
                titleW: Math.round(title.getBoundingClientRect().width),
                items:items.map(e => ({{...e.getBoundingClientRect().toJSON(), overflow:e.scrollWidth-e.clientWidth}}))}};
            }})()""")
            self.assertLessEqual(header['right'], width)
            self.assertLessEqual(header['overflow'], 0)
            self.assertLess(header['height'], 48, (width, count, header))
            self.assertLessEqual(header['titleW'], 2, (width, count, header))
            self.assertEqual(len(header['items']), 2)
            middle = header['items'][0]['top'] + header['items'][0]['height'] / 2
            for prev, item in zip([None] + header['items'], header['items']):
              self.assertGreater(item['height'], 0)
              self.assertGreaterEqual(item['left'], header['left'] - 1)
              self.assertLessEqual(item['right'], header['right'] + 1)
              self.assertLessEqual(item['overflow'], 0, (width, count, item))
              self.assertAlmostEqual(item['top'] + item['height'] / 2, middle, delta=4, msg=(width, count, header))
              if prev:
                self.assertGreaterEqual(item['left'], prev['right'] - 1, (width, count, header))
          if shots and width == 390:
            cm.screenshot(str(Path(shots) / 'm23-agents-header-390.png'))
        finally:
          cm.close()

  def test_expanded_provider_agent_keeps_controls_inside_narrow_rail(self):
    agent = self.board.agents['dario']
    model = dict(qa_shots.MODEL_CATALOG['models'][0], description='Balanced for longer planning sessions. ' * 4)
    catalog = dict(qa_shots.MODEL_CATALOG, models=[model])
    agent.call('PUT', '/api/v1/me/model-catalog', {'model_catalog': catalog})
    self.board.checkin('dario', status={'model': model['id'], 'effort': 'high', 'context_pct': 41}, compact=True)
    self.board.owner.call('POST', f'/api/v1/admin/principals/{agent.pid}/compact', {})
    for width, height in ((390, 844), (360, 640), (1280, 800)):
      with self.subTest(width=width):
        cm = Chrome().open_page(width, height, mobile=width <= 640, dpr=2)
        try:
          qa_shots._start(cm, self.proxy.base)
          if width <= 640:
            cm.eval("__qa.tab('agents')")
          else:
            cm.eval("setSidebarWidth(360, false)")
          cm.eval("document.querySelector('[data-group=provider]').click()")
          card = f"#roster .rail-group:not(.single) .agent[data-agent-id='{agent.pid}']"
          cm.wait_for(f'!!document.querySelector("{card} .agent-main")')
          cm.eval(f'document.querySelector("{card} .agent-main").click()')
          cm.wait_for(f'!!document.querySelector("{card} .model-ctl-desc.is-clamped")')
          geom = cm.eval(f"""(() => {{
            const details = document.querySelector("{card} .agent-details");
            const rail = details.closest('.rail-agents'), bounds = rail.getBoundingClientRect();
            const desc = details.querySelector('.model-ctl-desc.is-clamped');
            const controls = [...details.querySelectorAll('.model-ctl-actions button,.model-ctl-desc,.control-switch-row,.notify-switch,.control-danger button')];
            return {{railWidth:rail.clientWidth, width:details.scrollWidth, left:bounds.left, right:bounds.right,
              clamped:desc.scrollWidth > desc.clientWidth && getComputedStyle(desc).textOverflow === 'ellipsis',
              controls:controls.map(e => ({{text:e.textContent.trim(), left:e.getBoundingClientRect().left,
                right:e.getBoundingClientRect().right, width:e.getBoundingClientRect().width}})),
              actionTops:[...details.querySelectorAll('.control-actions button')].map(e => Math.round(e.getBoundingClientRect().top)),
              switches:details.querySelectorAll('.control-switch-row .notify-switch').length}};
          }})()""")
          self.assertLessEqual(geom['width'], geom['railWidth'], geom)
          if width >= 640:
            self.assertLessEqual(geom['railWidth'], 240)
          else:
            self.assertLessEqual(geom['railWidth'], width)
          self.assertTrue(geom['clamped'])
          if width >= 640:
            self.assertGreater(len(set(geom['actionTops'])), 1)
          self.assertEqual(geom['switches'], 2)
          labels = {el['text'] for el in geom['controls']}
          self.assertTrue({'Compact now', 'Cancel', 'Message', 'Edit profile', 'Wake', 'Hold delivery',
                           'Mute notifications', 'Revoke'} <= labels, labels)
          for el in geom['controls']:
            self.assertGreater(el['width'], 0, el)
            self.assertGreaterEqual(el['left'], geom['left'] - 1, el)
            self.assertLessEqual(el['right'], geom['right'] + 1, el)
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

  def test_intent_groups_step_bar_detail_header_and_image_reads_e2e(self):
    """Task #257 at 1440 and 390, light and dark: one Summary row per shared intent with a step chip, a step bar
    in the Full popover, a balloon only for a clipped intent, intent headers in Detail, and named image reads."""
    bot = self.board.join('t257-e2e', 'GroupBot', 'qa-host', 'openai')
    bot.call('POST', '/api/v1/checkin', {'instance_id': 'qa-t257-e2e', 'modes': ['queue', 'jump', 'steer'],
                                         'capabilities': {'steer': True}, 'status': {'busy': False}})
    intent1 = ("I'll check the screenshot helper first, then run the Windows smoke test and confirm the exit codes "
               "before I report back.")
    intent2 = "Now I'll rerun the board check with the fixed shots folder and compare the phone captures."
    ps = ("$cli = Join-Path $PSScriptRoot 'tools\\board_check.py'\n"
          "$py = (Get-Command python -ErrorAction SilentlyContinue).Source\n"
          "if ($LASTEXITCODE -ne 0) {\n  Write-Host \"Board check failed: exit $LASTEXITCODE\"\n  exit 2\n}")
    bullets = [
      {'tag': 'pwsh', 'state': 'done', 'text': 'Get-Content .\\tools\\board_check.py -TotalCount 40', 'summary': intent1,
       'full_text': 'Get-Content .\\tools\\board_check.py -TotalCount 40\n'},
      {'tag': 'pwsh', 'state': 'done', 'text': 'Test-Path .\\shots\\phone-dark.png (failed)', 'summary': intent1},
      {'tag': 'python', 'state': 'done', 'text': 'python tools\\board_check.py --phone --dark', 'summary': intent1,
       'full_text': 'python tools\\board_check.py --phone --dark\n'},
      {'tag': 'pwsh', 'state': 'done', 'text': ' '.join(ps.split())[:150] + '… (failed)', 'summary': intent1, 'full_text': ps},
      {'tag': 'pwsh', 'state': 'done', 'text': 'Get-Content .\\shots\\run.log -Tail 20', 'summary': intent1,
       'full_text': 'Get-Content .\\shots\\run.log -Tail 20\n'},
      {'tag': 'read', 'state': 'done', 'text': 'File ...', 'full_text': '/srv/attachments/1288.png'},
      {'tag': 'pwsh', 'state': 'done', 'text': 'Remove-Item .\\shots\\*.png', 'summary': intent2,
       'full_text': 'Remove-Item .\\shots\\*.png -ErrorAction SilentlyContinue\n'},
      {'tag': 'python', 'state': 'active', 'text': 'python tools\\board_check.py --baseline .\\baseline', 'summary': intent2,
       'full_text': 'python tools\\board_check.py --phone --dark --baseline .\\baseline\n'},
    ]
    mid = self.board.owner.call('POST', '/api/v1/messages', {'to': bot.pid, 'body': 'Check the smoke test'})['message']['id']
    claim = bot.call('POST', '/api/v1/deliveries/claim?wait=0')
    bot.call('POST', f"/api/v1/deliveries/{claim['lease_id']}/delivered")
    bot.call('POST', '/api/v1/checkin', {
      'instance_id': 'qa-t257-e2e', 'modes': ['queue', 'jump', 'steer'], 'capabilities': {'steer': True},
      'active_message_id': mid, 'status': {'busy': True, 'activity': {'state': 'busy', 'turn_started_at': time.time() - 2}},
    })
    bot.call('PUT', f'/api/v1/messages/{mid}/progress', {'phase': 'working', 'summary': 'Working', 'bullets': bullets})
    shots = os.environ.get('LYRA_QA_SHOTS')
    live = f'[data-live-for="{mid}"]'

    def shot(c, name):
      if shots:
        c.screenshot(str(Path(shots) / f't257-{name}.png'))

    for width, height, mobile in ((1440, 900, False), (390, 844, True)):
      for theme in ('light', 'dark'):
        c = Chrome().open_page(width, height, mobile=mobile, dpr=2 if mobile else 1)
        try:
          qa_shots._start(c, self.proxy.base)
          c.send('Emulation.setEmulatedMedia', {'features': [{'name': 'prefers-color-scheme', 'value': theme}]})
          self.assertTrue(c.eval("__qa.open('GroupBot')"))
          c.wait_for(f"!!document.querySelector('{live} .live-mode-toggle') && !!window.LyraWorkPop", timeout=8)
          c.eval(f"""(() => {{ const s = document.querySelector('{live} .live-status');
            if (s.dataset.liveMode !== 'summary') s.querySelector('.live-mode-toggle').click(); return true; }})()""")
          c.wait_for(f"!!document.querySelector('{live} .live-status.is-summary')", timeout=5)
          rows = c.eval(f"""(() => {{
            const card = document.querySelector('{live} .work-card'), cr = card.getBoundingClientRect();
            return [...card.querySelectorAll('.work-bullet')].map(r => {{
              const t = r.querySelector('.work-text'), tr = t.getBoundingClientRect(), cs = getComputedStyle(t);
              const lh = parseFloat(cs.lineHeight) || parseFloat(cs.fontSize) * 1.5;
              const side = [r.querySelector('.work-steps'), r.querySelector('.work-full-hint')].filter(Boolean);
              return {{ text: t.textContent, chip: r.querySelector('.work-steps')?.textContent ?? null, twoLines: t.clientHeight <= lh * 2 + 1,
                inline: side.every(n => n.getBoundingClientRect().left >= tr.right - 0.5 && n.getBoundingClientRect().right <= cr.right + 0.5),
                clipped: t.scrollHeight > t.clientHeight + 1 }};
            }});
          }})()""")
          self.assertEqual([r['text'] for r in rows], [intent1, 'Inspected image 1288.png', intent2], (width, theme))
          self.assertEqual([r['chip'] for r in rows], ['5 steps · 2 failed', None, '2 steps'])
          for r in rows:
            self.assertTrue(r['twoLines'] and r['inline'], (width, theme, r))
          self.assertTrue(rows[0]['clipped'], 'the step chip and Full leave the long intent two lines')
          self.assertLessEqual(c.eval(f"(() => {{ const c = document.querySelector('{live} .work-card'); return c.scrollWidth - c.clientWidth; }})()"), 1)
          shot(c, f'{width}-{theme}-summary')
          if not mobile:
            # A balloon carries the clipped intent; the unclipped image row has none.
            pt = c.eval(f"""(() => {{ const r = document.querySelectorAll('{live} .work-text')[0].getBoundingClientRect();
              return [r.left + 30, r.top + r.height / 2]; }})()""")
            c.send('Input.dispatchMouseEvent', {'type': 'mouseMoved', 'x': pt[0], 'y': pt[1], 'button': 'none'})
            c.wait_for(f"!document.getElementById('lyra-tip').hidden && document.getElementById('lyra-tip').textContent === {json.dumps(intent1)}", timeout=5)
            self.assertTrue(c.eval("document.getElementById('lyra-tip').classList.contains('clip-hint')"))
            shot(c, f'{width}-{theme}-balloon')
            pt = c.eval(f"""(() => {{ const r = document.querySelectorAll('{live} .work-text')[1].getBoundingClientRect();
              return [r.left + 10, r.top + r.height / 2]; }})()""")
            c.send('Input.dispatchMouseEvent', {'type': 'mouseMoved', 'x': pt[0], 'y': pt[1], 'button': 'none'})
            time.sleep(0.7)
            self.assertTrue(c.eval("document.getElementById('lyra-tip').hidden"))
          # The Full popover pages through the group, one step at a time.
          pt = c.eval(f"""(() => {{ const r = document.querySelector('{live} .has-full').getBoundingClientRect();
            return [r.left + 20, r.top + r.height / 2]; }})()""")
          if mobile:
            c.tap(*pt)
          else:
            c.send('Input.dispatchMouseEvent', {'type': 'mousePressed', 'x': pt[0], 'y': pt[1], 'button': 'left', 'clickCount': 1})
            c.send('Input.dispatchMouseEvent', {'type': 'mouseReleased', 'x': pt[0], 'y': pt[1], 'button': 'left', 'clickCount': 1})
          c.wait_for("LyraWorkPop.isOpen(document)", timeout=5)
          self.assertEqual(c.eval("document.querySelector('.work-pop-title').textContent"), intent1)
          self.assertEqual(c.eval("document.querySelector('.work-pop-count').textContent"), '5 / 5')
          self.assertTrue(c.eval("document.getElementById('lyra-tip').hidden"), 'no balloon while the popover is open')
          if mobile:
            prev = c.eval("""(() => { const r = document.querySelector('.work-pop-prev').getBoundingClientRect();
              return [r.left + r.width / 2, r.top + r.height / 2]; })()""")
            c.tap(*prev)
          else:
            c.eval("document.querySelector('.work-pop-prev').focus()")
            _send_key(c, 'ArrowLeft', 'ArrowLeft', 37)
          c.wait_for("document.querySelector('.work-pop-count').textContent === '4 / 5'", timeout=3)
          self.assertEqual(c.eval("document.querySelector('.work-pop-body').textContent"), ps)
          self.assertEqual(c.eval("document.querySelector('.work-pop-state').textContent"), 'failed')
          self.assertTrue(c.eval("""[...document.querySelectorAll('.work-pop-body .wh-name')].some(n => n.textContent === 'Join-Path')
            && [...document.querySelectorAll('.work-pop-body .wh-kw')].some(n => n.textContent === '-ne')"""))
          geom = c.eval("""(() => { const r = document.querySelector('.work-pop').getBoundingClientRect();
            return [r.left, r.right, innerWidth]; })()""")
          self.assertGreaterEqual(geom[0], 7)
          self.assertLessEqual(geom[1], geom[2] - 7)
          shot(c, f'{width}-{theme}-popover')
          _send_key(c, 'Escape', 'Escape', 27)
          c.wait_for("!LyraWorkPop.isOpen(document)", timeout=3)
          # Detail: the shared intents once, each step under its own row, failures marked.
          c.eval(f"document.querySelector('{live} .live-mode-toggle').click()")
          c.wait_for(f"!document.querySelector('{live} .live-status.is-summary')", timeout=5)
          detail = c.eval(f"""(() => {{ const card = document.querySelector('{live} .work-card');
            return {{ intents: [...card.querySelectorAll('.work-intent')].map(n => n.textContent),
              failed: card.querySelectorAll('.work-bullet.is-failed').length,
              more: card.querySelector('.work-more')?.textContent ?? null,
              image: [...card.querySelectorAll('.work-text')].map(n => n.textContent).includes('Inspected image 1288.png'),
              overflow: card.scrollWidth - card.clientWidth }}; }})()""")
          self.assertEqual(detail['intents'], [intent1, intent2])
          # Detail keeps its six-step window: the first failure sits in the two earlier steps.
          self.assertEqual(detail['more'], '2 earlier steps done')
          self.assertEqual(detail['failed'], 1)
          self.assertTrue(detail['image'])
          self.assertLessEqual(detail['overflow'], 1)
          shot(c, f'{width}-{theme}-detail')
          self.assertEqual([e for e in c.console_problems() if not expected_login_401(e)], [])
        finally:
          c.close()

  def test_stall_watchdog_strip_nudges_needs_you_and_forms_e2e(self):
    """Task #260 Batch B at 1440 and 390, light and dark: the strip row, the two nudge notices, the stalled task in
    Needs you with Dismiss, the task and project form controls, and nothing of it for a guest."""
    board, app = self.board, self.board.app
    owner, pid = board.owner, board.project_id
    agent, consul = board.agents['claude'], board.agents['gem']
    # Nudge 2 can only reach a Consul in the task chat; an idle one, so its queued nudge counts as a stall.
    board.checkin('gem', status={'busy': False})
    task = owner.call('POST', f'/api/v1/projects/{pid}/tasks', {
      'title': 'Watched migration', 'status': 'in_progress', 'assignee_ids': [agent.pid, consul.pid],
      'leader_principal_id': agent.pid, 'watchdog_enabled': True, 'watchdog_idle_sec': 600})['task']
    tid, chat = task['id'], task['conversation_id']
    owner.call('POST', f'/api/v1/conversations/{chat}/messages', {'body': 'Kick-off: migrate the legacy rows.'})
    shots = os.environ.get('LYRA_QA_SHOTS')
    board.settings.watchdog_tick_sec = 0
    real_now = app.now
    self.addCleanup(setattr, app, 'now', real_now)

    def advance(seconds):
      app.now = lambda: real_now() + seconds
      app.sweep_watchdog()
      app.events.notify()

    def watchdog():
      return next(t for p in owner.call('GET', '/api/v1/projects')['projects'] for t in p['tasks'] if t['id'] == tid)['watchdog']

    def strip(c):
      return c.eval("""[...document.querySelectorAll('#task-strip .strip-label')].map(n => [n.textContent, n.className,
        n.nextElementSibling ? n.nextElementSibling.textContent : ''])""")

    def shot(c, name):
      if shots:
        c.screenshot(str(Path(shots) / f't260-{name}.png'))

    # 1. Desktop dark: on, then nudge 1, nudge 2 and the fuse, live through SSE.
    c = Chrome().open_page(1440, 900)
    self.addCleanup(c.close)
    qa_shots._start(c, self.proxy.base)
    c.send('Emulation.setEmulatedMedia', {'features': [{'name': 'prefers-color-scheme', 'value': 'dark'}]})
    c.eval(f"openConv({chat}, {{user: true}})")
    c.wait_for("[...document.querySelectorAll('#task-strip .strip-label')].some(n => n.textContent === 'Watchdog')", timeout=8)
    self.assertIn(['Watchdog', 'strip-label', 'On, nudges after 10 min of quiet'], strip(c))
    advance(610)
    self.assertEqual(watchdog()['state'], 'nudged')
    c.wait_for("!!document.querySelector('#messages .msg.sys-note') && "
               "[...document.querySelectorAll('#task-strip .strip-label')].some(n => n.textContent === 'Nudged')", timeout=8)
    first = c.eval("""(() => { const n = document.querySelector('#messages .msg.sys-note'), b = getComputedStyle(n);
      return { last: n.classList.contains('is-last'), border: b.borderTopStyle, icon: !!n.querySelector(':scope > svg'),
        text: n.querySelector('.msg-body').textContent, mention: !!n.querySelector('.md-mention'), ref: !!n.querySelector('.md-msg-ref'),
        name: n.querySelector('.msg-head strong').textContent, reply: [...n.querySelectorAll('button')].some(b => b.textContent === 'Reply'),
        avatar: !!n.querySelector('.avatar') }; })()""")
    self.assertEqual(first, {'last': False, 'border': 'dashed', 'icon': True, 'mention': True, 'ref': True, 'name': 'Lyra watchdog',
                             'reply': False, 'avatar': False, 'text': first['text']})
    self.assertTrue(first['text'].startswith('Nothing has happened on this task'), first['text'])
    self.assertIn(['Nudged', 'strip-label is-warn', 'Nudge 1 of 2 sent, next after 10 min of quiet'], strip(c))
    advance(1220)
    c.wait_for("!!document.querySelector('#messages .msg.sys-note.is-last')", timeout=8)
    second = c.eval("""(() => { const n = document.querySelector('#messages .msg.sys-note.is-last');
      return [getComputedStyle(n).borderTopStyle, n.querySelector('.msg-body').textContent]; })()""")
    self.assertEqual(second[0], 'solid')
    self.assertTrue(second[1].startswith('Last automatic nudge: still nothing'), second[1])
    advance(1830)
    self.assertEqual(watchdog()['state'], 'tripped')
    c.wait_for(f"!!document.querySelector('#needs [data-needs-key=\"s:{tid}\"]') && "
               "[...document.querySelectorAll('#task-strip .strip-label')].some(n => n.textContent === 'Stalled')", timeout=8)
    self.assertIn(['Stalled', 'strip-label is-blocked', 'Lyra stopped nudging'], strip(c))
    row = c.eval(f"""(() => {{ const b = document.querySelector('#needs [data-needs-key="s:{tid}"]');
      return [b.querySelector('.needs-name').textContent, b.querySelector('.needs-why').textContent,
        b.closest('.hook-wait').querySelector('button.quiet').textContent]; }})()""")
    self.assertEqual(row, [f'Task #{tid}: Watched migration', 'Lyra stopped nudging', 'Dismiss'])
    c.eval("document.querySelector('#messages .msg.sys-note').scrollIntoView({block: 'center'})")
    shot(c, '1440-dark-chat')
    self.assertEqual([e for e in c.console_problems() if not expected_login_401(e)], [])

    # 2. The same final state at 1440 light and 390 dark and light; the task form stays reachable on a phone.
    for width, height, mobile, theme in ((1440, 900, False, 'light'), (390, 844, True, 'dark'), (390, 844, True, 'light')):
      cv = Chrome().open_page(width, height, mobile=mobile, dpr=2 if mobile else 1)
      try:
        qa_shots._start(cv, self.proxy.base)
        cv.send('Emulation.setEmulatedMedia', {'features': [{'name': 'prefers-color-scheme', 'value': theme}]})
        cv.eval(f"openConv({chat}, {{user: true}})")
        cv.wait_for("document.querySelectorAll('#messages .msg.sys-note').length === 2 && "
                    "[...document.querySelectorAll('#task-strip .strip-label')].some(n => n.textContent === 'Stalled')", timeout=8)
        overflow = cv.eval("""(() => { const m = document.getElementById('messages');
          return Math.max(...[...m.querySelectorAll('.msg.sys-note')].map(n => n.getBoundingClientRect().right)) - m.getBoundingClientRect().right; })()""")
        self.assertLessEqual(overflow, 1, (width, theme))
        cv.eval("document.querySelector('#messages .msg.sys-note').scrollIntoView({block: 'center'})")
        shot(cv, f'{width}-{theme}-chat')
        if mobile:
          cv.eval("__qa.tab('agents')")
        cv.wait_for(f"!!document.querySelector('#needs [data-needs-key=\"s:{tid}\"]')", timeout=8)
        cv.eval("document.getElementById('needs').scrollIntoView({block: 'start'})")
        shot(cv, f'{width}-{theme}-needs')
        cv.eval(f"openTaskDialog(projectById({pid}), projectById({pid}).tasks.find(t => t.id === {tid}))")
        cv.wait_for("!!document.querySelector('#tf-watchdog:not([hidden]) .wd-switch')", timeout=8)
        form = cv.eval("""(() => { const s = document.querySelector('#tf-watchdog .wd-switch');
          return [s.getAttribute('aria-checked'), document.getElementById('tf-wd-idle').value,
            document.querySelector('#tf-watchdog .wd-chip').textContent]; })()""")
        self.assertEqual(form, ['true', '600', 'Stalled'])
        cv.eval("document.getElementById('tf-watchdog').scrollIntoView({block: 'center'})")
        shot(cv, f'{width}-{theme}-form')
        reach = cv.eval("""(() => { const b = document.getElementById('tf-submit'); b.scrollIntoView({block: 'nearest'});
          const r = b.getBoundingClientRect(); return r.top >= 0 && r.bottom <= innerHeight && r.left >= 0 && r.right <= innerWidth; })()""")
        self.assertTrue(reach, (width, theme))
        cv.eval("document.getElementById('task-dialog').close()")
        self.assertEqual([e for e in cv.console_problems() if not expected_login_401(e)], [])
      finally:
        cv.close()

    # 3. Dismiss hides the card; the fuse stays and the strip keeps the Stalled row without the Needs you hint.
    c.eval(f"document.querySelector('#needs [data-needs-key=\"s:{tid}\"]').closest('.hook-wait').querySelector('button.quiet').click()")
    c.wait_for(f"!document.querySelector('#needs [data-needs-key=\"s:{tid}\"]')", timeout=8)
    wd = watchdog()
    self.assertEqual((wd['state'], wd['needs_you']), ('tripped', False))
    self.assertIsNotNone(wd['dismissed_at'])

    # 4. A guest of the project reads the notices but sees no watchdog row, card or key.
    board.seed_guests()
    gproxy = QAProxy(board, browser_auth=True)
    self.addCleanup(gproxy.close)
    cg = Chrome().open_page(1280, 800)
    self.addCleanup(cg.close)
    cg.navigate(gproxy.base + '/guest')
    cg.wait_for("!document.querySelector('#login').hidden && !!document.querySelector('#login-user')", timeout=8)
    cg.eval(f"document.querySelector('#login-user').value='alice';document.querySelector('#login-pass').value={json.dumps(PASSWORD)};"
            "document.querySelector('#login-submit').click()")
    cg.wait_for("document.body?.dataset?.role === 'guest' && !document.querySelector('#main')?.hidden", timeout=8)
    cg.eval(f"openConv({chat}, {{user: true}})")
    cg.wait_for("document.querySelectorAll('#messages .msg.sys-note').length === 2", timeout=8)
    self.assertFalse(cg.eval("""[...document.querySelectorAll('#task-strip .strip-label')]
      .some(n => ['Watchdog', 'Nudged', 'Stalled'].includes(n.textContent))"""))
    self.assertFalse(cg.eval("!!document.querySelector('[data-needs-key^=\"s:\"]')"))
    keys = cg.eval("""fetch('/api/v1/board?compact=1').then(r => r.json()).then(b => {
      const out = [], walk = (v) => { if (v && typeof v === 'object') for (const [k, x] of Object.entries(v)) {
        if (k.startsWith('watchdog')) out.push(k); walk(x); } }; walk(b); return out; })""")
    self.assertEqual(keys, [])                       # the nudge text may say "Lyra watchdog"; no watchdog field travels

    # 5. Forms: switching it off ends the row and the card; the project default and a new task's quiet period save.
    c.eval(f"openTaskDialog(projectById({pid}), projectById({pid}).tasks.find(t => t.id === {tid}))")
    c.wait_for("!!document.querySelector('#tf-watchdog:not([hidden]) .wd-switch')", timeout=8)
    c.eval("document.querySelector('#tf-watchdog .wd-switch').click(); document.getElementById('tf-submit').click()")
    c.wait_for("!document.getElementById('task-dialog').open", timeout=8)
    self.assertFalse(watchdog()['enabled'])
    c.wait_for("![...document.querySelectorAll('#task-strip .strip-label')].some(n => ['Watchdog', 'Nudged', 'Stalled'].includes(n.textContent))", timeout=8)
    c.eval(f"openProjectDialog(projectById({pid}))")
    c.wait_for("!!document.querySelector('#pf-watchdog:not([hidden]) .wd-switch')", timeout=8)
    self.assertEqual(c.eval("document.querySelector('#pf-watchdog .wd-switch').getAttribute('aria-checked')"), 'false')
    c.eval("document.querySelector('#pf-watchdog .wd-switch').click(); document.getElementById('pf-submit').click()")
    c.wait_for("!document.getElementById('project-dialog').open", timeout=8)
    self.assertTrue(next(p for p in owner.call('GET', '/api/v1/projects')['projects'] if p['id'] == pid)['watchdog_default'])
    c.wait_for(f"projectById({pid}).watchdog_default === true", timeout=8)
    c.eval(f"openTaskDialog(projectById({pid}), null)")
    c.wait_for("!!document.querySelector('#tf-watchdog:not([hidden]) .wd-switch')", timeout=8)
    self.assertEqual(c.eval("document.querySelector('#tf-watchdog .wd-switch').getAttribute('aria-checked')"), 'true')
    c.eval("document.getElementById('task-dialog').close()")

  def test_full_text_popover_pin_copy_sse_and_work_inspector_e2e(self):
    fixture = self.board.seed_guests()
    guest_client = fixture['people']['alice'][0]
    task_conv = fixture['task']['conversation_id']
    gem = self.board.agents['gem']
    bot = self.board.join('t235-e2e', 'FullPopBot', 'qa-host', 'anthropic')
    bot.call('POST', '/api/v1/checkin', {
      'instance_id': 'qa-t235-e2e',
      'modes': ['queue', 'jump', 'steer'],
      'capabilities': {'images': True, 'files': True, 'steer': True},
      'status': {'busy': False},
    })

    multiline_cmd = 'export TEST_FLAG=on\n' + '\n'.join(f'echo step_line_{i}_payload' for i in range(36))
    inline_cmd = multiline_cmd.replace('\n', ' ')[:199] + '…'

    mid = self.board.owner.call('POST', '/api/v1/messages', {'to': bot.pid, 'body': 'Run full_text script'})['message']['id']
    claim = bot.call('POST', '/api/v1/deliveries/claim?wait=0')
    self.assertEqual(claim['message']['id'], mid)
    bot.call('POST', f"/api/v1/deliveries/{claim['lease_id']}/delivered")
    bot.call('POST', '/api/v1/checkin', {
      'instance_id': 'qa-t235-e2e',
      'modes': ['queue', 'jump', 'steer'],
      'capabilities': {'steer': True},
      'active_message_id': mid,
      'status': {'busy': True, 'activity': {'state': 'busy', 'turn_started_at': time.time() - 2}},
    })
    bot.call('PUT', f'/api/v1/messages/{mid}/progress', {
      'phase': 'working',
      'summary': 'Executing script',
      'bullets': [
        {'tag': 'git', 'state': 'done', 'text': 'git status', 'summary': 'git status'},
        {'tag': 'bash', 'state': 'active', 'text': inline_cmd, 'summary': 'Deploy build script', 'full_text': multiline_cmd},
      ],
    })

    # 1. Desktop (1440x900): modifier preview, hover bridge into popover, pin, scroll + SSE + 1s timer stability,
    #    one-click Copy, Esc close, click-outside close, and Work Inspector <dialog> top-layer.
    c = Chrome().open_page(1440, 900)
    self.addCleanup(c.close)
    qa_shots._start(c, self.proxy.base)
    c.send('Browser.grantPermissions', {
      'origin': self.proxy.base,
      'permissions': ['clipboardReadWrite', 'clipboardSanitizedWrite'],
    })
    self.assertTrue(c.eval("__qa.open('FullPopBot')"))
    c.wait_for(f"!!document.querySelector('[data-live-for=\"{mid}\"] .has-full')", timeout=8)
    c.wait_for("!!window.LyraWorkPop", timeout=8)

    pt = c.eval(f"""(() => {{
      const r = document.querySelector('[data-live-for="{mid}"] .has-full').getBoundingClientRect();
      return {{ x: Math.round(r.left + r.width / 2), y: Math.round(r.top + r.height / 2) }};
    }})()""")
    c.send('Input.dispatchMouseEvent', {'type': 'mouseMoved', 'x': pt['x'], 'y': pt['y'], 'button': 'none'})
    mac = c.eval("/Mac|iP(hone|ad|od)/i.test(navigator.userAgentData?.platform || navigator.platform)")
    modifier = {'key': 'Meta' if mac else 'Alt', 'code': 'MetaLeft' if mac else 'AltLeft',
                'windowsVirtualKeyCode': 91 if mac else 18}
    # Task #257: hover and a held Alt/Cmd never open the popover; a click does, with no Pin control.
    c.send('Input.dispatchKeyEvent', dict(modifier, type='rawKeyDown', modifiers=4 if mac else 1))
    time.sleep(0.3)
    self.assertFalse(c.eval("LyraWorkPop.isOpen(document)"))
    c.send('Input.dispatchKeyEvent', dict(modifier, type='keyUp', modifiers=0))
    c.send('Input.dispatchMouseEvent', {'type': 'mousePressed', 'x': pt['x'], 'y': pt['y'], 'button': 'left', 'clickCount': 1})
    c.send('Input.dispatchMouseEvent', {'type': 'mouseReleased', 'x': pt['x'], 'y': pt['y'], 'button': 'left', 'clickCount': 1})
    c.wait_for("LyraWorkPop.isOpen(document)", timeout=5)
    self.assertEqual(c.eval("document.querySelector('.work-pop-body').textContent"), multiline_cmd)
    self.assertFalse(c.eval("!!document.querySelector('.work-pop-pin, .work-pop[data-pinned]')"))
    desktop_head = c.eval("document.querySelector('.work-pop-head').getBoundingClientRect().height")

    # Measure with Chrome's real clock. The JS harness also runs fixtures under virtual time.
    timings = c.eval("""(() => {
      const pre = document.createElement('pre'), samples = [], worst = [];
      const source = 'git status --short # check\\n'.repeat(80).slice(0, 2000);
      function measure(text) {
        const start = performance.now(); LyraWorkPop.paint(pre, text, 'execute');
        return performance.now() - start;
      }
      for (let i = 0; i < 11; i++) samples.push(measure(source));
      for (const text of ['"'.padEnd(2000, 'x'), String.fromCharCode(92).repeat(2000), '<<'.repeat(1000)]) {
        worst.push(measure(text));
      }
      return [samples.sort((a,b) => a-b)[5], Math.max(...worst)];
    })()""")
    self.assertLess(timings[0], 5)
    self.assertLess(timings[1], 50)

    # Resolve the token colours against the actual board theme and diff washes.
    contrast = c.eval("""(() => {
      const p = document.querySelector('.work-pop'), sample = document.createElement('span');
      const canvas = document.createElement('canvas').getContext('2d', {willReadFrequently: true});
      function luminance(css) {
        canvas.fillStyle = css;
        canvas.fillRect(0, 0, 1, 1);
        const rgb = Array.from(canvas.getImageData(0, 0, 1, 1).data).slice(0, 3).map(v => {
          const s = v / 255;
          return s <= .04045 ? s / 12.92 : ((s + .055) / 1.055) ** 2.4;
        });
        return rgb[0] * .2126 + rgb[1] * .7152 + rgb[2] * .0722;
      }
      const ratios = [];
      p.appendChild(sample);
      try {
        for (const theme of ['light', 'dark']) {
          p.style.colorScheme = theme;
          for (const kind of ['kw','name','str','var','flag','comment','redacted','add','del','hunk']) {
            sample.className = 'wh-' + kind;
            const style = getComputedStyle(sample);
            const a = luminance(style.color);
            const b = luminance(style.backgroundColor === 'rgba(0, 0, 0, 0)' ?
              getComputedStyle(p).backgroundColor : style.backgroundColor);
            ratios.push((Math.max(a,b) + .05) / (Math.min(a,b) + .05));
          }
        }
      } finally { sample.remove(); p.style.removeProperty('color-scheme'); }
      return Math.min(...ratios);
    })()""")
    self.assertGreaterEqual(contrast, 4.88)

    # Moving the pointer away never closes an open popover.
    c.send('Input.dispatchMouseEvent', {'type': 'mouseMoved', 'x': 12, 'y': 12, 'button': 'none'})
    time.sleep(0.28)
    self.assertFalse(c.eval("document.querySelector('.work-pop').hidden"))

    # Scroll the body, wait >1.2s for the 1s timer and push a live SSE update: it stays open and keeps scrollTop.
    def activate_button(selector, key, code, vk, text):
      c.eval(f"document.querySelector('{selector}').focus()")
      self.assertTrue(c.eval(f"document.activeElement.matches('{selector}')"))
      event = {'key': key, 'code': code, 'windowsVirtualKeyCode': vk}
      c.send('Input.dispatchKeyEvent', dict(event, type='keyDown', text=text))
      c.send('Input.dispatchKeyEvent', dict(event, type='keyUp'))

    saved_scroll = c.eval("(() => { const b = document.querySelector('.work-pop-body'); b.scrollTop = 72; return b.scrollTop; })()")
    self.assertGreater(saved_scroll, 0)
    c.send('Input.dispatchMouseEvent', {'type': 'mouseMoved', 'x': 12, 'y': 12, 'button': 'none'})
    time.sleep(2.1)
    bot.call('PUT', f'/api/v1/messages/{mid}/progress', {
      'phase': 'working',
      'summary': 'Checking results',
      'bullets': [
        {'tag': 'bash', 'state': 'done', 'text': inline_cmd, 'full_text': multiline_cmd},
        {'tag': 'git', 'state': 'active', 'text': 'git diff --check'},
      ],
    })
    c.wait_for(f"(document.querySelector('[data-live-for=\"{mid}\"]')?.textContent || '').includes('git diff --check')", timeout=8)
    self.assertFalse(c.eval("document.querySelector('.work-pop').hidden"))
    self.assertEqual(c.eval("document.querySelector('.work-pop-body').scrollTop"), saved_scroll)

    # The same focused button changes glyph and accessible name during copy feedback.
    def copy_state(button, path):
      selector = f'.work-pop-copy{button} svg[aria-hidden="true"] path[d="{path}"]'
      return f'!!document.querySelector({json.dumps(selector)})'

    copied_icon = copy_state('.is-copied[aria-label="Copied"][data-tip="Copied"]', 'M5 12.5l4.5 4.5L19 7.5')
    copy_icon = copy_state(':not(.is-copied)[aria-label="Copy"][data-tip="Copy"]', 'M9 9h10.5v10.5H9zM5 15V4.5h10.5')
    self.assertTrue(c.eval(copy_icon))
    activate_button('.work-pop-copy', 'Enter', 'Enter', 13, '\r')
    c.wait_for(copied_icon, timeout=5)
    c.wait_for(f"navigator.clipboard.readText().then(t => t.replace(/\\r\\n/g, '\\n') === {json.dumps(multiline_cmd)})", timeout=5)

    c.wait_for(copy_icon, timeout=3)
    self.assertTrue(c.eval("document.activeElement.matches('.work-pop-copy')"))
    # Escape on a toolbar control still closes the popover when its tooltip is visible.
    copy_pt = c.eval("""(() => {
      const r = document.querySelector('.work-pop-copy').getBoundingClientRect();
      return {x: r.x + r.width / 2, y: r.y + r.height / 2};
    })()""")
    c.send('Input.dispatchMouseEvent', dict(type='mouseMoved', button='none', **copy_pt))
    c.wait_for("!document.getElementById('lyra-tip').hidden", timeout=3)
    _send_key(c, 'Escape', 'Escape', 27)
    c.wait_for("document.querySelector('.work-pop').hidden", timeout=5)
    row_pt = c.eval(f"""(() => {{
      const r = document.querySelector('[data-live-for="{mid}"] .has-full').getBoundingClientRect();
      return {{ x: Math.round(r.left + 20), y: Math.round(r.top + r.height / 2) }};
    }})()""")
    c.send('Input.dispatchMouseEvent', {'type': 'mousePressed', 'x': row_pt['x'], 'y': row_pt['y'], 'button': 'left', 'clickCount': 1})
    c.send('Input.dispatchMouseEvent', {'type': 'mouseReleased', 'x': row_pt['x'], 'y': row_pt['y'], 'button': 'left', 'clickCount': 1})
    c.wait_for("!document.querySelector('.work-pop').hidden", timeout=5)
    c.send('Input.dispatchMouseEvent', {'type': 'mousePressed', 'x': 12, 'y': 12, 'button': 'left', 'clickCount': 1})
    c.send('Input.dispatchMouseEvent', {'type': 'mouseReleased', 'x': 12, 'y': 12, 'button': 'left', 'clickCount': 1})
    c.wait_for("document.querySelector('.work-pop').hidden", timeout=5)

    # 1b. Toggle to Summary mode: displays intent summaries with x2 collapse AND preserves full_text hover/click/copy!
    time.sleep(2.1)
    bot.call('PUT', f'/api/v1/messages/{mid}/progress', {
      'phase': 'working',
      'summary': 'Checking results',
      'bullets': [
        {'tag': 'bash', 'state': 'done', 'text': inline_cmd + ' 1', 'summary': 'Deploy build script', 'full_text': multiline_cmd},
        {'tag': 'bash', 'state': 'done', 'text': inline_cmd + ' 2', 'summary': 'Deploy build script', 'full_text': multiline_cmd},
        {'tag': 'git', 'state': 'active', 'text': 'git diff --stat', 'summary': 'git diff'},
      ],
    })
    c.wait_for(f"document.querySelectorAll('[data-live-for=\"{mid}\"] .work-bullet').length === 3 && "
               f"(document.querySelector('[data-live-for=\"{mid}\"]')?.textContent || '').includes('git diff --stat')", timeout=8)
    c.eval(f"document.querySelector('[data-live-for=\"{mid}\"] .live-mode-toggle').click()")
    c.wait_for(f"document.querySelector('[data-live-for=\"{mid}\"] .live-status.is-summary') && !!document.querySelector('[data-live-for=\"{mid}\"] .has-full')", timeout=8)
    sum_texts = c.eval(f"Array.from(document.querySelectorAll('[data-live-for=\"{mid}\"] .work-text')).map(n => n.textContent)")
    self.assertEqual(sum_texts, ['Deploy build script', 'git diff'])
    self.assertEqual(c.eval(f"document.querySelector('[data-live-for=\"{mid}\"] .work-steps')?.textContent"), '2 steps')
    c.eval(f"document.querySelector('[data-live-for=\"{mid}\"] .has-full').click()")
    c.wait_for("!document.querySelector('.work-pop').hidden", timeout=5)
    self.assertEqual(c.eval("document.querySelector('.work-pop-body').textContent"), multiline_cmd)
    c.eval("document.querySelector('.work-pop-copy').click()")
    c.wait_for(copied_icon, timeout=5)
    _send_key(c, 'Escape', 'Escape', 27)
    c.wait_for("document.querySelector('.work-pop').hidden", timeout=5)
    c.eval(f"document.querySelector('[data-live-for=\"{mid}\"] .live-mode-toggle').click()")
    c.wait_for(f"!document.querySelector('[data-live-for=\"{mid}\"] .live-status.is-summary')", timeout=5)

    # 1c. Enter pin keeps keyboard focus across adjacent SSE update; in-place redaction updates preview & copy;
    #     withdrawing full_text closes the pinned popover and clears stale text.
    time.sleep(2.1)
    bot.call('PUT', f'/api/v1/messages/{mid}/progress', {
      'phase': 'working',
      'summary': 'Focus check',
      'bullets': [
        {'tag': 'bash', 'state': 'active', 'text': inline_cmd, 'full_text': multiline_cmd},
        {'tag': 'read', 'state': 'pending', 'text': 'pending.txt'},
      ],
    })
    c.wait_for(f"(document.querySelector('[data-live-for=\"{mid}\"]')?.textContent || '').includes('pending.txt')", timeout=8)
    c.eval(f"document.querySelector('[data-live-for=\"{mid}\"] .has-full').focus()")
    _send_key(c, 'Enter', 'Enter', 13)
    c.wait_for("!document.querySelector('.work-pop').hidden", timeout=5)
    time.sleep(2.1)
    bot.call('PUT', f'/api/v1/messages/{mid}/progress', {
      'phase': 'working',
      'summary': 'Focus check',
      'bullets': [
        {'tag': 'bash', 'state': 'active', 'text': inline_cmd, 'full_text': multiline_cmd},
        {'tag': 'read', 'state': 'pending', 'text': 'adjacent_step_ok.txt'},
      ],
    })
    c.wait_for(f"(document.querySelector('[data-live-for=\"{mid}\"]')?.textContent || '').includes('adjacent_step_ok.txt')", timeout=8)
    self.assertTrue(
      c.eval(f"document.activeElement === document.querySelector('[data-live-for=\"{mid}\"] .has-full')"),
      'Keyboard focus must remain on rebuilt .has-full row across adjacent step SSE updates',
    )
    redacted_cmd = multiline_cmd.replace('TEST_FLAG=on', 'TEST_FLAG=[redacted]')
    time.sleep(2.1)
    bot.call('PUT', f'/api/v1/messages/{mid}/progress', {
      'phase': 'working',
      'summary': 'Redacted step',
      'bullets': [
        {'tag': 'bash', 'state': 'active', 'text': 'export TEST_FLAG=[redacted]...', 'full_text': redacted_cmd},
        {'tag': 'read', 'state': 'pending', 'text': 'adjacent_step_ok.txt'},
      ],
    })
    c.wait_for(f"document.querySelector('.work-pop-body')?.textContent === {json.dumps(redacted_cmd)}", timeout=8)
    c.eval("document.querySelector('.work-pop-copy').click()")
    c.wait_for(f"navigator.clipboard.readText().then(t => t.replace(/\\r\\n/g, '\\n') === {json.dumps(redacted_cmd)})", timeout=5)
    time.sleep(2.1)
    bot.call('PUT', f'/api/v1/messages/{mid}/progress', {
      'phase': 'working',
      'summary': 'Withdrawn step',
      'bullets': [
        {'tag': 'bash', 'state': 'done', 'text': 'bash step redacted'},
        {'tag': 'read', 'state': 'active', 'text': 'adjacent_step_ok.txt'},
      ],
    })
    c.wait_for("document.querySelector('.work-pop').hidden && document.querySelector('.work-pop-body').textContent === ''", timeout=8)
    time.sleep(2.1)
    bot.call('PUT', f'/api/v1/messages/{mid}/progress', {
      'phase': 'working',
      'summary': 'Pre-redacted async copy',
      'bullets': [
        {'tag': 'bash', 'state': 'active', 'text': inline_cmd, 'full_text': multiline_cmd},
        {'tag': 'read', 'state': 'pending', 'text': 'adjacent_step_ok.txt'},
      ],
    })
    c.wait_for(f"!!document.querySelector('[data-live-for=\"{mid}\"] .has-full')", timeout=8)
    c.eval(f"document.querySelector('[data-live-for=\"{mid}\"] .has-full').click()")
    c.wait_for("!document.querySelector('.work-pop').hidden", timeout=5)
    # P1 (Jobs #14283): if Copy is clicked BEFORE redaction and async clipboard writeText rejects AFTER
    # SSE replaces full_text with [redacted], fallback must NOT write pre-redacted text to clipboard!
    c.eval("""navigator.clipboard.writeText('sentinel_before')""")
    c.eval("""(() => {
      window.__origWriteText = navigator.clipboard.writeText.bind(navigator.clipboard);
      navigator.clipboard.writeText = () => new Promise((_, reject) => { window.__rejectStaleCopy = reject; });
    })()""")
    c.eval("document.querySelector('.work-pop-copy').click()")
    c.wait_for("typeof window.__rejectStaleCopy === 'function'", timeout=5)
    time.sleep(2.1)
    bot.call('PUT', f'/api/v1/messages/{mid}/progress', {
      'phase': 'working',
      'summary': 'Redacted step',
      'bullets': [
        {'tag': 'bash', 'state': 'active', 'text': 'export TEST_FLAG=[redacted]...', 'full_text': redacted_cmd},
        {'tag': 'read', 'state': 'pending', 'text': 'adjacent_step_ok.txt'},
      ],
    })
    c.wait_for(f"document.querySelector('.work-pop-body')?.textContent === {json.dumps(redacted_cmd)}", timeout=8)
    try:
      c.eval("window.__rejectStaleCopy(new Error('denied'))")
      time.sleep(0.15)
    finally:
      c.eval("if (window.__origWriteText) { navigator.clipboard.writeText = window.__origWriteText; delete window.__origWriteText; } delete window.__rejectStaleCopy;")
    c.wait_for("navigator.clipboard.readText().then(t => t.replace(/\\r\\n/g, '\\n') === 'sentinel_before')", timeout=5)
    self.assertTrue(c.eval(copy_icon))
    c.eval("document.querySelector('.work-pop-copy').click()")
    c.wait_for(f"navigator.clipboard.readText().then(t => t.replace(/\\r\\n/g, '\\n') === {json.dumps(redacted_cmd)})", timeout=5)
    _send_key(c, 'Escape', 'Escape', 27)
    c.wait_for("document.querySelector('.work-pop').hidden", timeout=5)

    # P2 (Jobs #14283 / John #14284 / Bojack #14285): when pinned bash step disappears and another bash step
    # shifts into its slot (both Detail and Summary modes), popover MUST close & clear without transferring focus.
    build_ft = 'echo Build_package_step\necho build_arg_2'
    checks_ft = 'echo Run_checks_step\necho check_arg_2'
    charlie_ft = 'echo Charlie_step\necho charlie_arg_2'
    time.sleep(2.1)
    bot.call('PUT', f'/api/v1/messages/{mid}/progress', {
      'phase': 'working',
      'summary': 'Two bash steps',
      'bullets': [
        {'tag': 'bash', 'state': 'done', 'text': 'echo Build_package_step', 'summary': 'Build package', 'full_text': build_ft},
        {'tag': 'bash', 'state': 'active', 'text': 'echo Run_checks_step', 'summary': 'Run checks', 'full_text': checks_ft},
      ],
    })
    c.wait_for(f"document.querySelectorAll('[data-live-for=\"{mid}\"] .has-full').length === 2", timeout=8)
    c.eval(f"document.querySelectorAll('[data-live-for=\"{mid}\"] .has-full')[0].focus()")
    _send_key(c, 'Enter', 'Enter', 13)
    c.wait_for(f"document.querySelector('.work-pop-body')?.textContent === {json.dumps(build_ft)}", timeout=5)
    time.sleep(2.1)
    bot.call('PUT', f'/api/v1/messages/{mid}/progress', {
      'phase': 'working',
      'summary': 'First bash step removed',
      'bullets': [
        {'tag': 'bash', 'state': 'active', 'text': 'echo Run_checks_step', 'summary': 'Run checks', 'full_text': checks_ft},
        {'tag': 'read', 'state': 'pending', 'text': 'Verify outputs'},
      ],
    })
    c.wait_for(f"(document.querySelector('[data-live-for=\"{mid}\"]')?.textContent || '').includes('Verify outputs')", timeout=8)
    c.wait_for("document.querySelector('.work-pop').hidden && document.querySelector('.work-pop-body').textContent === ''", timeout=5)
    self.assertFalse(
      c.eval(f"document.activeElement === document.querySelector('[data-live-for=\"{mid}\"] .has-full')"),
      'Focus must NOT jump to shifting Run checks step after pinned Build package disappeared (Detail mode)',
    )

    time.sleep(2.1)
    bot.call('PUT', f'/api/v1/messages/{mid}/progress', {
      'phase': 'working',
      'summary': 'Summary two bash steps',
      'bullets': [
        {'tag': 'bash', 'state': 'done', 'text': 'echo Build_package_step', 'summary': 'Alpha step', 'full_text': build_ft},
        {'tag': 'bash', 'state': 'done', 'text': 'echo Run_checks_step', 'summary': 'Bravo step', 'full_text': checks_ft},
      ],
    })
    c.wait_for(f"(document.querySelector('[data-live-for=\"{mid}\"]')?.textContent || '').includes('echo Build_package_step')", timeout=8)
    c.eval(f"document.querySelector('[data-live-for=\"{mid}\"] .live-mode-toggle').click()")
    c.wait_for(f"document.querySelector('[data-live-for=\"{mid}\"] .live-status.is-summary') && document.querySelectorAll('[data-live-for=\"{mid}\"] .has-full').length === 2", timeout=8)
    c.eval(f"document.querySelectorAll('[data-live-for=\"{mid}\"] .has-full')[0].focus()")
    _send_key(c, 'Enter', 'Enter', 13)
    c.wait_for(f"document.querySelector('.work-pop-body')?.textContent === {json.dumps(build_ft)}", timeout=5)
    time.sleep(2.1)
    bot.call('PUT', f'/api/v1/messages/{mid}/progress', {
      'phase': 'working',
      'summary': 'Summary alpha removed',
      'bullets': [
        {'tag': 'bash', 'state': 'done', 'text': 'echo Run_checks_step', 'summary': 'Bravo step', 'full_text': checks_ft},
        {'tag': 'bash', 'state': 'active', 'text': 'echo Charlie_step', 'summary': 'Charlie step', 'full_text': charlie_ft},
      ],
    })
    c.wait_for(f"(document.querySelector('[data-live-for=\"{mid}\"]')?.textContent || '').includes('Charlie step')", timeout=8)
    c.wait_for("document.querySelector('.work-pop').hidden && document.querySelector('.work-pop-body').textContent === ''", timeout=5)
    self.assertFalse(
      c.eval(f"document.activeElement === document.querySelectorAll('[data-live-for=\"{mid}\"] .has-full')[0]"),
      'Focus must NOT jump to Bravo step after pinned Alpha disappeared (Summary mode)',
    )
    c.eval(f"document.querySelector('[data-live-for=\"{mid}\"] .live-mode-toggle').click()")
    c.wait_for(f"!document.querySelector('[data-live-for=\"{mid}\"] .live-status.is-summary')", timeout=5)

    # P2 (Jobs #14296): removing build step while neighboring check step redacts on shared prefix -> closes & does not move focus.
    wheel_ft = 'python3 build.py --target wheel\necho build_step_tail'
    lint_ft = 'python3 check.py --target lint\necho check_step_tail'
    lint_redacted = 'python3 [redacted] --target lint\necho check_step_tail'
    time.sleep(2.1)
    bot.call('PUT', f'/api/v1/messages/{mid}/progress', {
      'phase': 'working',
      'summary': 'Python build and lint',
      'bullets': [
        {'tag': 'python3', 'state': 'done', 'text': 'python3 build.py --target wheel', 'summary': 'Run python3', 'full_text': wheel_ft},
        {'tag': 'python3', 'state': 'active', 'text': 'python3 check.py --target lint', 'summary': 'Run python3', 'full_text': lint_ft},
      ],
    })
    c.wait_for(f"document.querySelectorAll('[data-live-for=\"{mid}\"] .has-full').length === 2 && "
               f"(document.querySelector('[data-live-for=\"{mid}\"]')?.textContent || '').includes('python3 build.py')", timeout=8)
    c.eval(f"document.querySelectorAll('[data-live-for=\"{mid}\"] .has-full')[0].focus()")
    _send_key(c, 'Enter', 'Enter', 13)
    c.wait_for(f"document.querySelector('.work-pop-body')?.textContent === {json.dumps(wheel_ft)}", timeout=5)
    time.sleep(2.1)
    bot.call('PUT', f'/api/v1/messages/{mid}/progress', {
      'phase': 'working',
      'summary': 'Python lint redacted',
      'bullets': [
        {'tag': 'python3', 'state': 'active', 'text': 'python3 [redacted] --target lint', 'summary': 'Run python3', 'full_text': lint_redacted},
      ],
    })
    c.wait_for(f"(document.querySelector('[data-live-for=\"{mid}\"]')?.textContent || '').includes('python3 [redacted]')", timeout=8)
    c.wait_for("document.querySelector('.work-pop').hidden && document.querySelector('.work-pop-body').textContent === ''", timeout=5)
    self.assertFalse(
      c.eval(f"document.activeElement === document.querySelector('[data-live-for=\"{mid}\"] .has-full')"),
      'Focus must NOT move to redacted sibling after pinned wheel build step disappeared (Jobs #14296)',
    )

    # P2 (Bojack #14297 #1 & #2, John #14298):
    #  - Marking active step (failed) with truncated "… (failed)" preserves open popover, scrollTop, and focus;
    #  - Replacing >200-char step with same 199-char prefix & different tail (--report alpha -> bravo) MUST close!
    long_prefix = 'python3 run_audit.py ' + ' '.join(['--flag-arg'] * 30)
    long_preview = long_prefix[:199] + '…'
    long_failed_preview = long_prefix[:190] + '… (failed)'
    alpha_full = long_prefix + ' --report alpha\n' + '\n'.join(f'echo alpha_line_{i}' for i in range(18))
    bravo_full = long_prefix + ' --report bravo\n' + '\n'.join(f'echo bravo_line_{i}' for i in range(18))
    time.sleep(2.1)
    bot.call('PUT', f'/api/v1/messages/{mid}/progress', {
      'phase': 'working',
      'summary': 'Long report alpha',
      'bullets': [{'tag': 'bash', 'state': 'active', 'text': long_preview, 'summary': 'Generate report', 'full_text': alpha_full}],
    })
    c.wait_for(f"(document.querySelector('[data-live-for=\"{mid}\"]')?.textContent || '').includes('--flag-arg')", timeout=8)
    c.eval(f"document.querySelector('[data-live-for=\"{mid}\"] .has-full').focus()")
    _send_key(c, 'Enter', 'Enter', 13)
    c.wait_for(f"document.querySelector('.work-pop-body')?.textContent === {json.dumps(alpha_full)}", timeout=5)
    fail_scroll = c.eval("(() => { const b = document.querySelector('.work-pop-body'); b.scrollTop = 48; return b.scrollTop; })()")
    self.assertGreater(fail_scroll, 0)
    time.sleep(2.1)
    bot.call('PUT', f'/api/v1/messages/{mid}/progress', {
      'phase': 'working',
      'summary': 'Report step failed',
      'bullets': [{'tag': 'bash', 'state': 'done', 'text': long_failed_preview, 'summary': 'Generate report', 'full_text': alpha_full}],
    })
    c.wait_for(f"(document.querySelector('[data-live-for=\"{mid}\"]')?.textContent || '').includes('(failed)')", timeout=8)
    self.assertFalse(c.eval("document.querySelector('.work-pop').hidden"))
    self.assertEqual(c.eval("document.querySelector('.work-pop-body').scrollTop"), fail_scroll)
    self.assertTrue(
      c.eval(f"document.activeElement === document.querySelector('[data-live-for=\"{mid}\"] .has-full')"),
      'Keyboard focus & pinned popover must survive (failed) suffix & re-truncation (Bojack #14297 #2)',
    )
    time.sleep(2.1)
    bot.call('PUT', f'/api/v1/messages/{mid}/progress', {
      'phase': 'working',
      'summary': 'Long report bravo',
      'bullets': [{'tag': 'bash', 'state': 'active', 'text': long_preview, 'summary': 'Generate report', 'full_text': bravo_full}],
    })
    c.wait_for(f"(document.querySelector('[data-live-for=\"{mid}\"] .live-label')?.textContent || '').includes('Long report bravo')", timeout=8)
    c.wait_for("document.querySelector('.work-pop').hidden && document.querySelector('.work-pop-body').textContent === ''", timeout=5)
    self.assertFalse(
      c.eval(f"document.activeElement === document.querySelector('[data-live-for=\"{mid}\"] .has-full')"),
      'Identical 199-char preview with different full_text tail MUST close & not transfer focus (Bojack #14297 #1 / John #14298)',
    )

    # P2 (Jobs #14307): duplicate identical command with distinct intent summaries (both Detail & Summary modes)
    # MUST close popover and NOT transfer focus when the pinned first step is removed!
    dup_pytest = 'pytest -q tests/integration/test_widget.py\necho pytest_done'
    time.sleep(2.1)
    bot.call('PUT', f'/api/v1/messages/{mid}/progress', {
      'phase': 'working',
      'summary': 'Duplicate Detail intents',
      'bullets': [
        {'tag': 'pytest', 'state': 'done', 'text': 'pytest -q tests/integration/test_widget.py', 'summary': 'Measure baseline', 'full_text': dup_pytest},
        {'tag': 'pytest', 'state': 'active', 'text': 'pytest -q tests/integration/test_widget.py', 'summary': 'Verify repaired widget', 'full_text': dup_pytest},
      ],
    })
    c.wait_for(f"document.querySelectorAll('[data-live-for=\"{mid}\"] .has-full').length === 2 && "
               f"(document.querySelector('[data-live-for=\"{mid}\"] .live-label')?.textContent || '').includes('Duplicate Detail intents')", timeout=8)
    c.eval(f"document.querySelectorAll('[data-live-for=\"{mid}\"] .has-full')[0].focus()")
    _send_key(c, 'Enter', 'Enter', 13)
    c.wait_for(f"document.querySelector('.work-pop-body')?.textContent === {json.dumps(dup_pytest)}", timeout=5)
    time.sleep(2.1)
    bot.call('PUT', f'/api/v1/messages/{mid}/progress', {
      'phase': 'working',
      'summary': 'Duplicate Detail first removed',
      'bullets': [
        {'tag': 'pytest', 'state': 'active', 'text': 'pytest -q tests/integration/test_widget.py', 'summary': 'Verify repaired widget', 'full_text': dup_pytest},
      ],
    })
    c.wait_for(f"(document.querySelector('[data-live-for=\"{mid}\"] .live-label')?.textContent || '').includes('Duplicate Detail first removed')", timeout=8)
    c.wait_for("document.querySelector('.work-pop').hidden && document.querySelector('.work-pop-body').textContent === ''", timeout=5)
    self.assertFalse(
      c.eval(f"document.activeElement === document.querySelector('[data-live-for=\"{mid}\"] .has-full')"),
      'Focus must NOT jump to Verify repaired widget when pinned Measure baseline disappears (Jobs #14307 Detail)',
    )

    time.sleep(2.1)
    bot.call('PUT', f'/api/v1/messages/{mid}/progress', {
      'phase': 'working',
      'summary': 'Duplicate Summary intents',
      'bullets': [
        {'tag': 'pytest', 'state': 'done', 'text': 'pytest -q tests/integration/test_widget.py', 'summary': 'Run integration tests', 'full_text': dup_pytest},
        {'tag': 'pytest', 'state': 'done', 'text': 'pytest -q tests/integration/test_widget.py', 'summary': 'Run integration tests after migration', 'full_text': dup_pytest},
      ],
    })
    c.wait_for(f"(document.querySelector('[data-live-for=\"{mid}\"] .live-label')?.textContent || '').includes('Duplicate Summary intents')", timeout=8)
    c.eval(f"document.querySelector('[data-live-for=\"{mid}\"] .live-mode-toggle').click()")
    c.wait_for(f"document.querySelector('[data-live-for=\"{mid}\"] .live-status.is-summary') && document.querySelectorAll('[data-live-for=\"{mid}\"] .has-full').length === 2", timeout=8)
    c.eval(f"document.querySelectorAll('[data-live-for=\"{mid}\"] .has-full')[0].focus()")
    _send_key(c, 'Enter', 'Enter', 13)
    c.wait_for(f"document.querySelector('.work-pop-body')?.textContent === {json.dumps(dup_pytest)}", timeout=5)
    time.sleep(2.1)
    bot.call('PUT', f'/api/v1/messages/{mid}/progress', {
      'phase': 'working',
      'summary': 'Duplicate Summary first removed',
      'bullets': [
        {'tag': 'pytest', 'state': 'done', 'text': 'pytest -q tests/integration/test_widget.py', 'summary': 'Run integration tests after migration', 'full_text': dup_pytest},
      ],
    })
    c.wait_for(f"(document.querySelector('[data-live-for=\"{mid}\"] .live-label')?.textContent || '').includes('Duplicate Summary first removed')", timeout=8)
    c.wait_for("document.querySelector('.work-pop').hidden && document.querySelector('.work-pop-body').textContent === ''", timeout=5)
    self.assertFalse(
      c.eval(f"document.activeElement === document.querySelector('[data-live-for=\"{mid}\"] .has-full')"),
      'Focus must NOT jump to migration step when pinned integration tests disappears (Jobs #14307 Summary)',
    )
    c.eval(f"document.querySelector('[data-live-for=\"{mid}\"] .live-mode-toggle').click()")
    c.wait_for(f"!document.querySelector('[data-live-for=\"{mid}\"] .live-status.is-summary')", timeout=5)

    # P2 (Bojack #14312 & Jobs #14321): 3-line command redacted on line 1 while dropping line 3 OR dropping middle line 2
    # MUST close & clear in BOTH Detail and Summary modes, while keeping all 3 lines stays anchored and copyable!
    three_line_ft = 'python check.py --label alpha\necho checked\necho package'
    three_line_red = 'python check.py --label [redacted]\necho checked\necho package'
    two_line_trunc = 'python check.py --label [redacted]\necho checked'
    two_line_mid_drop = 'python check.py --label [redacted]\necho package'
    for mode_name in ('Detail', 'Summary'):
      if mode_name == 'Summary':
        c.eval(f"document.querySelector('[data-live-for=\"{mid}\"] .live-mode-toggle').click()")
        c.wait_for(f"!!document.querySelector('[data-live-for=\"{mid}\"] .live-status.is-summary')", timeout=5)
      time.sleep(2.1)
      bot.call('PUT', f'/api/v1/messages/{mid}/progress', {
        'phase': 'working',
        'summary': f'Bojack {mode_name} 3-line',
        'bullets': [{'tag': 'bash', 'state': 'active', 'text': 'python check.py --label alpha...', 'summary': 'Check package', 'full_text': three_line_ft}],
      })
      c.wait_for(f"(document.querySelector('[data-live-for=\"{mid}\"] .live-label')?.textContent || '').includes('Bojack {mode_name} 3-line')", timeout=8)
      c.eval(f"document.querySelector('[data-live-for=\"{mid}\"] .has-full').focus()")
      _send_key(c, 'Enter', 'Enter', 13)
      c.wait_for(f"document.querySelector('.work-pop-body')?.textContent === {json.dumps(three_line_ft)}", timeout=5)
      time.sleep(2.1)
      bot.call('PUT', f'/api/v1/messages/{mid}/progress', {
        'phase': 'working',
        'summary': f'Bojack {mode_name} full red',
        'bullets': [{'tag': 'bash', 'state': 'active', 'text': 'python check.py --label [redacted]...', 'summary': 'Check package', 'full_text': three_line_red}],
      })
      c.wait_for(f"document.querySelector('.work-pop-body')?.textContent === {json.dumps(three_line_red)}", timeout=8)
      self.assertTrue(
        c.eval(f"document.activeElement === document.querySelector('[data-live-for=\"{mid}\"] .has-full')"),
        f'Control full 3-line redaction must preserve focus ({mode_name})',
      )
      for label_tag, next_ft in (
        ('2-line', two_line_trunc),
        ('mid-drop', two_line_mid_drop),
      ):
        time.sleep(2.1)
        bot.call('PUT', f'/api/v1/messages/{mid}/progress', {
          'phase': 'working',
          'summary': f'Bojack {mode_name} reset {label_tag}',
          'bullets': [{'tag': 'bash', 'state': 'active', 'text': 'python check.py --label alpha...', 'summary': 'Check package', 'full_text': three_line_ft}],
        })
        c.wait_for(f"(document.querySelector('[data-live-for=\"{mid}\"] .live-label')?.textContent || '').includes('Bojack {mode_name} reset {label_tag}')", timeout=8)
        # Re-pin 3-line command before testing line drop/truncation (un-redacting closes popover intentionally).
        c.eval(f"document.querySelector('[data-live-for=\"{mid}\"] .has-full').focus()")
        _send_key(c, 'Enter', 'Enter', 13)
        c.wait_for(f"document.querySelector('.work-pop-body')?.textContent === {json.dumps(three_line_ft)}", timeout=5)
        time.sleep(2.1)
        bot.call('PUT', f'/api/v1/messages/{mid}/progress', {
          'phase': 'working',
          'summary': f'Case {mode_name} {label_tag}',
          'bullets': [{'tag': 'bash', 'state': 'active', 'text': 'python check.py --label [redacted]...', 'summary': 'Check package', 'full_text': next_ft}],
        })
        c.wait_for(f"(document.querySelector('[data-live-for=\"{mid}\"] .live-label')?.textContent || '').includes('Case {mode_name} {label_tag}')", timeout=8)
        c.wait_for("document.querySelector('.work-pop').hidden && document.querySelector('.work-pop-body').textContent === ''", timeout=5)
        self.assertFalse(
          c.eval(f"document.activeElement === document.querySelector('[data-live-for=\"{mid}\"] .has-full')"),
          f'{label_tag} MUST close popover and NOT move focus ({mode_name}, Bojack #14312 / Jobs #14321)',
        )
    c.eval(f"document.querySelector('[data-live-for=\"{mid}\"] .live-mode-toggle').click()")
    c.wait_for(f"!document.querySelector('[data-live-for=\"{mid}\"] .live-status.is-summary')", timeout=5)

    time.sleep(2.1)
    bot.call('PUT', f'/api/v1/messages/{mid}/progress', {
      'phase': 'working',
      'summary': 'Executing script',
      'bullets': [
        {'tag': 'git', 'state': 'done', 'text': 'git status'},
        {'tag': 'bash', 'state': 'active', 'text': inline_cmd, 'full_text': multiline_cmd},
      ],
    })
    c.wait_for(f"!!document.querySelector('[data-live-for=\"{mid}\"] .has-full')", timeout=8)

    # 2. Work Inspector <dialog>: top-layer hit-testable, SSE scrollTop stability, 1st Esc closes pop only, 2nd Esc closes drawer,
    #    and switching cards (nowWork <-> extWork in BOTH directions) closes & wipes pinned popover (Bojack #14285 #2).
    c.eval(f"openWorkInspector({bot.pid})")
    c.wait_for("document.getElementById('work-drawer').open && !!document.querySelector('#work-body .wi-live-card .has-full')", timeout=8)
    c.eval("document.querySelector('#work-body .wi-live-card .has-full').click()")
    c.wait_for("!document.querySelector('.work-pop').hidden", timeout=5)
    hit_ok = c.eval("""(() => {
      const btn = document.querySelector('.work-pop-copy');
      const r = btn.getBoundingClientRect();
      const hit = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
      return !!hit && (hit === btn || btn.contains(hit)) && r.width > 0 && r.height > 0;
    })()""")
    self.assertTrue(hit_ok, 'work-pop must be top-layer hit-testable inside modal #work-drawer')
    wi_scroll = c.eval("(() => { const b = document.querySelector('.work-pop-body'); b.scrollTop = 64; return b.scrollTop; })()")
    time.sleep(2.1)
    bot.call('PUT', f'/api/v1/messages/{mid}/progress', {
      'phase': 'working',
      'summary': 'Inspecting step 3',
      'bullets': [
        {'tag': 'bash', 'state': 'done', 'text': inline_cmd, 'full_text': multiline_cmd},
        {'tag': 'read', 'state': 'active', 'text': 'README.md'},
      ],
    })
    c.wait_for("(document.querySelector('#work-body .wi-live-card')?.textContent || '').includes('README.md')", timeout=8)
    self.assertFalse(c.eval("document.querySelector('.work-pop').hidden"))
    self.assertEqual(c.eval("document.querySelector('.work-pop-body').scrollTop"), wi_scroll)
    _send_key(c, 'Escape', 'Escape', 27)
    c.wait_for("document.querySelector('.work-pop').hidden", timeout=5)
    self.assertTrue(c.eval("document.getElementById('work-drawer').open"), 'First Esc closes popover only, leaving #work-drawer open')
    _send_key(c, 'Escape', 'Escape', 27)
    c.wait_for("!document.getElementById('work-drawer').open", timeout=5)

    # 3. Card switch nowWork -> extWork -> nowWork inside open #work-drawer MUST close & wipe pinned .work-pop.
    c.eval(f"openWorkInspector({bot.pid})")
    c.wait_for("document.getElementById('work-drawer').open && !!document.querySelector('#work-body .wi-live-card .has-full')", timeout=8)
    c.eval("document.querySelector('#work-body .wi-live-card .has-full').click()")
    c.wait_for("!document.querySelector('.work-pop').hidden", timeout=5)
    bot.call('POST', f'/api/v1/messages/{mid}/reply', {'body': 'Done board message.'})
    bot.call('POST', '/api/v1/checkin', {
      'instance_id': 'qa-t235-e2e',
      'modes': ['queue', 'jump', 'steer'],
      'capabilities': {'steer': True},
      'active_message_id': None,
      'status': {
        'busy': True,
        'activity': {'state': 'busy', 'turn_started_at': time.time() - 1},
      },
      'owner_activity': {
        'kind': 'local_turn', 'summary': 'Local shell turn',
        'bullets': [{'tag': 'bash', 'status': 'active', 'text': inline_cmd, 'summary': 'Local script', 'full_text': multiline_cmd}],
        'since': time.time() - 1,
      },
    })
    c.wait_for("!!document.querySelector('#work-body .wi-ext-card .has-full') && !document.querySelector('#work-body .wi-live-card')", timeout=8)
    c.wait_for("document.querySelector('.work-pop').hidden && document.querySelector('.work-pop-body').textContent === ''", timeout=5)

    c.eval("document.querySelector('#work-body .wi-ext-card .has-full').click()")
    c.wait_for("!document.querySelector('.work-pop').hidden", timeout=5)
    self.assertEqual(c.eval("document.querySelector('.work-pop-body').textContent"), multiline_cmd)
    m_sw = self.board.owner.call('POST', '/api/v1/messages', {'to': bot.pid, 'body': 'Resume board work'})['message']['id']
    c_sw = bot.call('POST', '/api/v1/deliveries/claim?wait=0')
    bot.call('POST', f"/api/v1/deliveries/{c_sw['lease_id']}/delivered")
    bot.call('POST', '/api/v1/checkin', {
      'instance_id': 'qa-t235-e2e',
      'modes': ['queue', 'jump', 'steer'],
      'capabilities': {'steer': True},
      'active_message_id': m_sw,
      'owner_activity': None,
      'status': {'busy': True, 'activity': {'state': 'busy', 'turn_started_at': time.time() - 1}},
    })
    bot.call('PUT', f'/api/v1/messages/{m_sw}/progress', {
      'phase': 'working',
      'summary': 'Resumed message step',
      'bullets': [{'tag': 'git', 'state': 'active', 'text': 'git status'}],
    })
    c.wait_for("!!document.querySelector('#work-body .wi-live-card') && !document.querySelector('#work-body .wi-ext-card')", timeout=8)
    c.wait_for("document.querySelector('.work-pop').hidden && document.querySelector('.work-pop-body').textContent === ''", timeout=5)
    bot.call('POST', f'/api/v1/messages/{m_sw}/reply', {'body': 'Done resumed message.'})
    c.eval("document.getElementById('work-close').click()")

    # 4. Guest isolation on shared task: zero full_text and zero bullet summary in DOM/API.
    while True:
      drain = gem.call('POST', '/api/v1/deliveries/claim?wait=0')
      if not drain.get('lease_id'):
        break
      gem.call('POST', f"/api/v1/deliveries/{drain['lease_id']}/delivered")
    m_shared = self.board.owner.call('POST', f'/api/v1/conversations/{task_conv}/messages', {
      'body': '@gem inspect guest task',
    })['message']['id']
    c_sh = gem.call('POST', '/api/v1/deliveries/claim?wait=0')
    self.assertEqual(c_sh['message']['id'], m_shared)
    gem.call('POST', f"/api/v1/deliveries/{c_sh['lease_id']}/delivered")
    gem.call('PUT', f'/api/v1/messages/{m_shared}/progress', {
      'phase': 'working',
      'summary': 'Shared secret script',
      'bullets': [{'tag': 'bash', 'state': 'active', 'text': 'secret cmd',
                   'summary': 'Secret intent phrase', 'full_text': 'secret line1\nsecret line2'}],
    })
    guest_msgs = guest_client.call('GET', f'/api/v1/conversations/{task_conv}/messages')['messages']
    self.assertNotIn('secret line1', json.dumps(guest_msgs))
    self.assertNotIn('Secret intent phrase', json.dumps(guest_msgs))
    self.assertNotIn('full_text', json.dumps(guest_msgs))
    guest_board = guest_client.call('GET', '/api/v1/board')
    self.assertNotIn('Secret intent phrase', json.dumps(guest_board))
    self.assertNotIn('secret line1', json.dumps(guest_board))
    self.assertNotIn('full_text', json.dumps(guest_board))
    gem.call('POST', f'/api/v1/messages/{m_shared}/reply', {'body': 'Shared done.'})

    # 4b. Delayed lazy-load window (Bojack #14324 & John #14327): hold /static/work-pop.js in fresh browser contexts
    #     while updating a focused/Enter-pinned step to (failed); focus + deferred Enter MUST carry over.
    bot.call('POST', '/api/v1/checkin', {
      'instance_id': 'qa-t235-e2e',
      'modes': ['queue', 'jump', 'steer'],
      'capabilities': {'steer': True},
      'active_message_id': None,
      'owner_activity': None,
      'status': {'busy': True, 'activity': {'state': 'busy', 'turn_started_at': time.time() - 1}},
    })
    rel1 = self.proxy.qa.hold_next('/static/work-pop.js', timeout=20)
    self.addCleanup(rel1.set)
    cc1 = Chrome().open_page(1280, 800)
    self.addCleanup(cc1.close)
    qa_shots._start(cc1, self.proxy.base)
    self.assertTrue(cc1.eval("__qa.open('FullPopBot')"))
    self.assertFalse(cc1.eval("!!window.LyraWorkPop"))
    cold_ft = long_prefix + ' --cold alpha\necho cold_line_2'
    test_cold_ft = 'pytest -q tests/cold_suite.py\necho cold_test_done'
    m_cold1 = self.board.owner.call('POST', '/api/v1/messages', {'to': bot.pid, 'body': 'Cold pin test'})['message']['id']
    c_cold1 = bot.call('POST', '/api/v1/deliveries/claim?wait=0')
    self.assertEqual(c_cold1['message']['id'], m_cold1)
    bot.call('POST', f"/api/v1/deliveries/{c_cold1['lease_id']}/delivered")
    bot.call('POST', '/api/v1/checkin', {
      'instance_id': 'qa-t235-e2e',
      'modes': ['queue', 'jump', 'steer'],
      'capabilities': {'steer': True},
      'active_message_id': m_cold1,
      'owner_activity': None,
      'status': {'busy': True, 'activity': {'state': 'busy', 'turn_started_at': time.time() - 1}},
    })
    bot.call('PUT', f'/api/v1/messages/{m_cold1}/progress', {
      'phase': 'working',
      'summary': 'Cold active step',
      'bullets': [
        {'tag': 'bash', 'state': 'active', 'text': long_prefix[:199] + '…', 'summary': 'Run cold check', 'full_text': cold_ft},
        {'tag': 'pytest', 'state': 'pending', 'text': 'pytest -q tests/cold_suite.py', 'summary': 'Run cold test', 'full_text': test_cold_ft},
      ],
    })
    cc1.wait_for(f"document.querySelectorAll('[data-live-for=\"{m_cold1}\"] .has-full').length === 2", timeout=8)
    self.assertFalse(cc1.eval("!!window.LyraWorkPop"))
    cc1.eval(f"document.querySelectorAll('[data-live-for=\"{m_cold1}\"] .has-full')[0].focus()")
    _send_key(cc1, 'Enter', 'Enter', 13)
    # Jobs #14373 #1 / Bojack #14374 #2: hovering onto Test without clicking must NOT overwrite pinned Build target!
    xy1 = cc1.eval(f"(() => {{ const r = document.querySelectorAll('[data-live-for=\"{m_cold1}\"] .has-full')[1].getBoundingClientRect(); return [r.left + r.width / 2, r.top + r.height / 2]; }})()")
    cc1.send('Input.dispatchMouseEvent', {'type': 'mouseMoved', 'x': xy1[0], 'y': xy1[1]})
    time.sleep(2.1)
    bot.call('PUT', f'/api/v1/messages/{m_cold1}/progress', {
      'phase': 'working',
      'summary': 'Cold failed step',
      'bullets': [
        {'tag': 'bash', 'state': 'done', 'text': long_prefix[:190] + '… (failed)', 'summary': 'Run cold check', 'full_text': cold_ft},
        {'tag': 'pytest', 'state': 'pending', 'text': 'pytest -q tests/cold_suite.py', 'summary': 'Run cold test', 'full_text': test_cold_ft},
      ],
    })
    cc1.wait_for(f"(document.querySelector('[data-live-for=\"{m_cold1}\"] .live-label')?.textContent || '').includes('Cold failed step')", timeout=8)
    self.assertFalse(cc1.eval("!!window.LyraWorkPop"))
    self.assertTrue(
      cc1.eval(f"document.activeElement === document.querySelectorAll('[data-live-for=\"{m_cold1}\"] .has-full')[0]"),
      'Bojack #14324: focus must stay on rebuilt failed row while work-pop.js is still loading',
    )
    rel1.set()
    cc1.wait_for(f"!!window.LyraWorkPop && !document.querySelector('.work-pop')?.hidden && document.querySelector('.work-pop-body')?.textContent === {json.dumps(cold_ft)}", timeout=8)
    self.assertFalse(cc1.eval("!!document.querySelector('.work-pop-pin')"))
    self.assertTrue(cc1.eval(f"document.activeElement === document.querySelectorAll('[data-live-for=\"{m_cold1}\"] .has-full')[0]"))
    self.assertEqual([e for e in cc1.console_problems() if not expected_login_401(e)], [])
    bot.call('POST', f'/api/v1/messages/{m_cold1}/reply', {'body': 'Done cold1.'})

    # John #14327: focus-only (no Enter) during held work-pop.js load + (failed) suffix preserves focus without opening.
    rel2 = self.proxy.qa.hold_next('/static/work-pop.js', timeout=20)
    self.addCleanup(rel2.set)
    cc2 = Chrome().open_page(1280, 800)
    self.addCleanup(cc2.close)
    qa_shots._start(cc2, self.proxy.base)
    self.assertTrue(cc2.eval("__qa.open('FullPopBot')"))
    self.assertFalse(cc2.eval("!!window.LyraWorkPop"))
    short_cold_ft = 'echo cold_focus_cmd\necho line_two'
    m_cold2 = self.board.owner.call('POST', '/api/v1/messages', {'to': bot.pid, 'body': 'Cold focus test'})['message']['id']
    c_cold2 = bot.call('POST', '/api/v1/deliveries/claim?wait=0')
    self.assertEqual(c_cold2['message']['id'], m_cold2)
    bot.call('POST', f"/api/v1/deliveries/{c_cold2['lease_id']}/delivered")
    bot.call('POST', '/api/v1/checkin', {
      'instance_id': 'qa-t235-e2e',
      'modes': ['queue', 'jump', 'steer'],
      'capabilities': {'steer': True},
      'active_message_id': m_cold2,
      'owner_activity': None,
      'status': {'busy': True, 'activity': {'state': 'busy', 'turn_started_at': time.time() - 1}},
    })
    bot.call('PUT', f'/api/v1/messages/{m_cold2}/progress', {
      'phase': 'working',
      'summary': 'Cold focus active',
      'bullets': [{'tag': 'bash', 'state': 'active', 'text': 'echo cold_focus_cmd', 'summary': 'Run cold focus', 'full_text': short_cold_ft}],
    })
    cc2.wait_for(f"!!document.querySelector('[data-live-for=\"{m_cold2}\"] .has-full')", timeout=8)
    self.assertFalse(cc2.eval("!!window.LyraWorkPop"))
    cc2.eval(f"document.querySelector('[data-live-for=\"{m_cold2}\"] .has-full').focus()")
    time.sleep(2.1)
    bot.call('PUT', f'/api/v1/messages/{m_cold2}/progress', {
      'phase': 'working',
      'summary': 'Cold focus failed',
      'bullets': [{'tag': 'bash', 'state': 'done', 'text': 'echo cold_focus_cmd (failed)', 'summary': 'Run cold focus', 'full_text': short_cold_ft}],
    })
    cc2.wait_for(f"(document.querySelector('[data-live-for=\"{m_cold2}\"] .live-label')?.textContent || '').includes('Cold focus failed')", timeout=8)
    self.assertFalse(cc2.eval("!!window.LyraWorkPop"))
    self.assertTrue(
      cc2.eval(f"document.activeElement === document.querySelector('[data-live-for=\"{m_cold2}\"] .has-full')"),
      'John #14327: focus must stay on rebuilt failed row while work-pop.js is still loading',
    )
    rel2.set()
    cc2.wait_for("!!window.LyraWorkPop && !LyraWorkPop.isOpen(document)", timeout=8)
    self.assertTrue(cc2.eval(f"document.activeElement === document.querySelector('[data-live-for=\"{m_cold2}\"] .has-full')"))
    self.assertEqual([e for e in cc2.console_problems() if not expected_login_401(e)], [])
    bot.call('POST', f'/api/v1/messages/{m_cold2}/reply', {'body': 'Done cold2.'})

    # Bojack #14374 #1 & #2: work-pop.js already loaded while work-pop.css is held pending!
    # First Enter on Build MUST NOT be dropped, and hovering onto Test must NOT overwrite Build.
    rel3 = self.proxy.qa.hold_next('/static/work-pop.css', timeout=20)
    self.addCleanup(rel3.set)
    cc3 = Chrome().open_page(1280, 800)
    self.addCleanup(cc3.close)
    qa_shots._start(cc3, self.proxy.base)
    self.assertTrue(cc3.eval("__qa.open('FullPopBot')"))
    build_css_ft = 'make build TARGET=release\necho build_css_done'
    m_cold3 = self.board.owner.call('POST', '/api/v1/messages', {'to': bot.pid, 'body': 'Cold css test'})['message']['id']
    c_cold3 = bot.call('POST', '/api/v1/deliveries/claim?wait=0')
    self.assertEqual(c_cold3['message']['id'], m_cold3)
    bot.call('POST', f"/api/v1/deliveries/{c_cold3['lease_id']}/delivered")
    bot.call('POST', '/api/v1/checkin', {
      'instance_id': 'qa-t235-e2e',
      'modes': ['queue', 'jump', 'steer'],
      'capabilities': {'steer': True},
      'active_message_id': m_cold3,
      'owner_activity': None,
      'status': {'busy': True, 'activity': {'state': 'busy', 'turn_started_at': time.time() - 1}},
    })
    bot.call('PUT', f'/api/v1/messages/{m_cold3}/progress', {
      'phase': 'working',
      'summary': 'Cold css split',
      'bullets': [
        {'tag': 'bash', 'state': 'done', 'text': 'make build TARGET=release', 'summary': 'Build app', 'full_text': build_css_ft},
        {'tag': 'pytest', 'state': 'active', 'text': 'pytest -q tests/cold_suite.py', 'summary': 'Run cold test', 'full_text': test_cold_ft},
      ],
    })
    cc3.wait_for(
      f"document.querySelectorAll('[data-live-for=\"{m_cold3}\"] .has-full').length === 2 && "
      f"!!window.LyraWorkPop && !!document.querySelector('link[data-lyra-lazy-pending][href*=\"work-pop\"]')",
      timeout=8,
    )
    self.assertFalse(cc3.eval("!!document.querySelector('.work-pop')"))
    cc3.eval(f"document.querySelectorAll('[data-live-for=\"{m_cold3}\"] .has-full')[0].focus()")
    _send_key(cc3, 'Enter', 'Enter', 13)
    xy3 = cc3.eval(f"(() => {{ const r = document.querySelectorAll('[data-live-for=\"{m_cold3}\"] .has-full')[1].getBoundingClientRect(); return [r.left + r.width / 2, r.top + r.height / 2]; }})()")
    cc3.send('Input.dispatchMouseEvent', {'type': 'mouseMoved', 'x': xy3[0], 'y': xy3[1]})
    rel3.set()
    cc3.wait_for(f"!document.querySelector('.work-pop')?.hidden && document.querySelector('.work-pop-body')?.textContent === {json.dumps(build_css_ft)}", timeout=8)
    self.assertFalse(cc3.eval("!!document.querySelector('.work-pop-pin')"))
    self.assertTrue(cc3.eval(f"document.activeElement === document.querySelectorAll('[data-live-for=\"{m_cold3}\"] .has-full')[0]"))
    self.assertEqual([e for e in cc3.console_problems() if not expected_login_401(e)], [])
    bot.call('POST', f'/api/v1/messages/{m_cold3}/reply', {'body': 'Done cold3.'})

    # Jobs #14373 #2: Enter -> Escape -> adjacent SSE update while /static/work-pop.js is held MUST NOT reopen unpinned!
    rel4 = self.proxy.qa.hold_next('/static/work-pop.js', timeout=20)
    self.addCleanup(rel4.set)
    cc4 = Chrome().open_page(1280, 800)
    self.addCleanup(cc4.close)
    qa_shots._start(cc4, self.proxy.base)
    self.assertTrue(cc4.eval("__qa.open('FullPopBot')"))
    self.assertFalse(cc4.eval("!!window.LyraWorkPop"))
    build_esc_ft = 'make build TARGET=escape\necho build_esc_done'
    m_cold4 = self.board.owner.call('POST', '/api/v1/messages', {'to': bot.pid, 'body': 'Cold esc test'})['message']['id']
    c_cold4 = bot.call('POST', '/api/v1/deliveries/claim?wait=0')
    self.assertEqual(c_cold4['message']['id'], m_cold4)
    bot.call('POST', f"/api/v1/deliveries/{c_cold4['lease_id']}/delivered")
    bot.call('POST', '/api/v1/checkin', {
      'instance_id': 'qa-t235-e2e',
      'modes': ['queue', 'jump', 'steer'],
      'capabilities': {'steer': True},
      'active_message_id': m_cold4,
      'owner_activity': None,
      'status': {'busy': True, 'activity': {'state': 'busy', 'turn_started_at': time.time() - 1}},
    })
    bot.call('PUT', f'/api/v1/messages/{m_cold4}/progress', {
      'phase': 'working',
      'summary': 'Cold esc step1',
      'bullets': [
        {'tag': 'bash', 'state': 'done', 'text': 'make build TARGET=escape', 'summary': 'Build escape', 'full_text': build_esc_ft},
        {'tag': 'pytest', 'state': 'active', 'text': 'pytest -q tests/cold_suite.py', 'summary': 'Run cold test', 'full_text': test_cold_ft},
      ],
    })
    cc4.wait_for(f"document.querySelectorAll('[data-live-for=\"{m_cold4}\"] .has-full').length === 2", timeout=8)
    self.assertFalse(cc4.eval("!!window.LyraWorkPop"))
    cc4.eval(f"document.querySelectorAll('[data-live-for=\"{m_cold4}\"] .has-full')[0].focus()")
    _send_key(cc4, 'Enter', 'Enter', 13)
    _send_key(cc4, 'Escape', 'Escape', 27)
    time.sleep(2.1)
    bot.call('PUT', f'/api/v1/messages/{m_cold4}/progress', {
      'phase': 'working',
      'summary': 'Cold esc adjacent',
      'bullets': [
        {'tag': 'bash', 'state': 'done', 'text': 'make build TARGET=escape', 'summary': 'Build escape', 'full_text': build_esc_ft},
        {'tag': 'pytest', 'state': 'done', 'text': 'pytest -q tests/cold_suite.py --passed', 'summary': 'Run cold test', 'full_text': test_cold_ft},
      ],
    })
    cc4.wait_for(f"(document.querySelector('[data-live-for=\"{m_cold4}\"] .live-label')?.textContent || '').includes('Cold esc adjacent')", timeout=8)
    self.assertFalse(cc4.eval("!!window.LyraWorkPop"))
    self.assertTrue(cc4.eval(f"document.activeElement === document.querySelectorAll('[data-live-for=\"{m_cold4}\"] .has-full')[0]"))
    # John #14375 P3: marking Build (failed) after Escape must also keep focus without re-arming popover.
    time.sleep(2.1)
    bot.call('PUT', f'/api/v1/messages/{m_cold4}/progress', {
      'phase': 'working',
      'summary': 'Cold esc failed',
      'bullets': [
        {'tag': 'bash', 'state': 'done', 'text': 'make build TARGET=escape (failed)', 'summary': 'Build escape', 'full_text': build_esc_ft},
        {'tag': 'pytest', 'state': 'done', 'text': 'pytest -q tests/cold_suite.py --passed', 'summary': 'Run cold test', 'full_text': test_cold_ft},
      ],
    })
    cc4.wait_for(f"(document.querySelector('[data-live-for=\"{m_cold4}\"] .live-label')?.textContent || '').includes('Cold esc failed')", timeout=8)
    self.assertFalse(cc4.eval("!!window.LyraWorkPop"))
    self.assertTrue(cc4.eval(f"document.activeElement === document.querySelectorAll('[data-live-for=\"{m_cold4}\"] .has-full')[0]"))
    rel4.set()
    cc4.wait_for("!!window.LyraWorkPop", timeout=8)
    time.sleep(0.3)
    self.assertTrue(cc4.eval("!document.querySelector('.work-pop') || document.querySelector('.work-pop').hidden"),
                    'Jobs #14373 #2 / John #14375: cancelled popover must NOT reopen after Escape + adjacent/(failed) SSE updates')
    self.assertTrue(cc4.eval(f"document.activeElement === document.querySelectorAll('[data-live-for=\"{m_cold4}\"] .has-full')[0]"))
    self.assertEqual([e for e in cc4.console_problems() if not expected_login_401(e)], [])
    bot.call('POST', f'/api/v1/messages/{m_cold4}/reply', {'body': 'Done cold4.'})

    # Bojack #14401 P3: Work Inspector <dialog> open while work-pop.js is held -> Enter -> first Escape cancels
    # pending popover ONLY (keeping #work-drawer open), second Escape closes #work-drawer, delayed JS stays closed!
    rel5 = self.proxy.qa.hold_next('/static/work-pop.js', timeout=20)
    self.addCleanup(rel5.set)
    cc5 = Chrome().open_page(1280, 800)
    self.addCleanup(cc5.close)
    qa_shots._start(cc5, self.proxy.base)
    drawer_cold_ft = 'make package TARGET=drawer\necho drawer_cold_done'
    m_cold5 = self.board.owner.call('POST', '/api/v1/messages', {'to': bot.pid, 'body': 'Cold drawer Esc test'})['message']['id']
    c_cold5 = bot.call('POST', '/api/v1/deliveries/claim?wait=0')
    self.assertEqual(c_cold5['message']['id'], m_cold5)
    bot.call('POST', f"/api/v1/deliveries/{c_cold5['lease_id']}/delivered")
    bot.call('POST', '/api/v1/checkin', {
      'instance_id': 'qa-t235-e2e',
      'modes': ['queue', 'jump', 'steer'],
      'capabilities': {'steer': True},
      'active_message_id': m_cold5,
      'owner_activity': None,
      'status': {'busy': True, 'activity': {'state': 'busy', 'turn_started_at': time.time() - 1}},
    })
    bot.call('PUT', f'/api/v1/messages/{m_cold5}/progress', {
      'phase': 'working',
      'summary': 'Cold drawer step',
      'bullets': [
        {'tag': 'bash', 'state': 'active', 'text': 'make package TARGET=drawer', 'summary': 'Package drawer', 'full_text': drawer_cold_ft},
      ],
    })
    cc5.eval(f"openWorkInspector({bot.pid})")
    cc5.wait_for("document.getElementById('work-drawer').open && !!document.querySelector('#work-body .wi-live-card .has-full')", timeout=8)
    self.assertFalse(cc5.eval("!!window.LyraWorkPop"))
    cc5.eval("document.querySelector('#work-body .wi-live-card .has-full').focus()")
    _send_key(cc5, 'Enter', 'Enter', 13)
    _send_key(cc5, 'Escape', 'Escape', 27)
    time.sleep(0.15)
    self.assertTrue(cc5.eval("document.getElementById('work-drawer').open"),
                    'Bojack #14401 P3: first Escape MUST cancel pending cold popover only, leaving #work-drawer open')
    _send_key(cc5, 'Escape', 'Escape', 27)
    cc5.wait_for("!document.getElementById('work-drawer').open", timeout=5)
    rel5.set()
    cc5.wait_for("!!window.LyraWorkPop", timeout=8)
    time.sleep(0.3)
    self.assertTrue(cc5.eval("!document.querySelector('.work-pop') || document.querySelector('.work-pop').hidden"),
                    'Bojack #14401 P3: cancelled cold popover MUST stay closed after delayed load')
    self.assertEqual([e for e in cc5.console_problems() if not expected_login_401(e)], [])
    bot.call('POST', f'/api/v1/messages/{m_cold5}/reply', {'body': 'Done cold5.'})

    # 5. Phone (390x844): no horizontal overflow on bullet cue & popover fits viewport cleanly.
    bot.call('POST', '/api/v1/checkin', {
      'instance_id': 'qa-t235-e2e',
      'modes': ['queue', 'jump', 'steer'],
      'capabilities': {'steer': True},
      'active_message_id': None,
      'owner_activity': None,
      'status': {'busy': True, 'activity': {'state': 'busy', 'turn_started_at': time.time() - 1}},
    })
    m_mob = self.board.owner.call('POST', '/api/v1/messages', {'to': bot.pid, 'body': 'Mobile popover check'})['message']['id']
    cm = bot.call('POST', '/api/v1/deliveries/claim?wait=0')
    bot.call('POST', f"/api/v1/deliveries/{cm['lease_id']}/delivered")
    bot.call('PUT', f'/api/v1/messages/{m_mob}/progress', {
      'phase': 'working',
      'summary': 'Mobile step',
      'bullets': [{'tag': 'bash', 'state': 'active', 'text': inline_cmd, 'full_text': multiline_cmd}],
    })
    cmob = Chrome().open_page(390, 844, mobile=True)
    self.addCleanup(cmob.close)
    qa_shots._start(cmob, self.proxy.base)
    self.assertTrue(cmob.eval("__qa.open('FullPopBot')"))
    cmob.wait_for(f"!!document.querySelector('[data-live-for=\"{m_mob}\"] .has-full') && !!window.LyraWorkPop", timeout=8)
    overflow = cmob.eval("""(() => {
      const c = document.querySelector('#messages .work-card');
      return c.scrollWidth - c.clientWidth;
    })()""")
    self.assertLessEqual(overflow, 1)
    cmob.eval(f"document.querySelector('[data-live-for=\"{m_mob}\"] .has-full').click()")
    cmob.wait_for("!document.querySelector('.work-pop').hidden", timeout=5)
    geom = cmob.eval("""(() => {
      const r = document.querySelector('.work-pop').getBoundingClientRect();
      return { left: r.left, right: r.right, vw: window.innerWidth };
    })()""")
    self.assertGreaterEqual(geom['left'], 7)
    self.assertLessEqual(geom['right'], geom['vw'] - 7)
    self.assertTrue(cmob.eval("matchMedia('(pointer: coarse)').matches"))
    controls = cmob.eval("""Array.from(document.querySelectorAll('.work-pop-actions button'), button => {
      const tile = button.getBoundingClientRect();
      const icon = button.querySelector('svg').getBoundingClientRect();
      const ext = getComputedStyle(button, '::before');
      const left = tile.left + parseFloat(ext.left), right = tile.right - parseFloat(ext.right);
      const top = tile.top + parseFloat(ext.top), bottom = tile.bottom - parseFloat(ext.bottom);
      const head = document.querySelector('.work-pop-head').getBoundingClientRect();
      const pop = document.querySelector('.work-pop').getBoundingClientRect();
      return {tile: [tile.width, tile.height], icon: [icon.width, icon.height], left, right, top, bottom,
        target: [right - left, bottom - top], headTop: head.top, popTop: pop.top, popBottom: pop.bottom,
        points: [[left + 1, top + 1], [right - 1, top + 1], [left + 1, bottom - 1], [right - 1, bottom - 1]]};
    })""")
    # The phone header row stays about as tall as on desktop; the 44 px hit area is not layout padding.
    phone_head = cmob.eval("document.querySelector('.work-pop-head').getBoundingClientRect().height")
    self.assertLessEqual(abs(phone_head - desktop_head), 4, (phone_head, desktop_head))
    self.assertEqual(len(controls), 2)
    for control in controls:
      self.assertEqual(control['tile'], [30, 30])
      self.assertEqual(control['icon'], [15, 15])
      self.assertGreaterEqual(min(control['target']), 44)
      # The whole 44 px target starts inside the header (not on the popover border) and stays inside the popover.
      self.assertGreaterEqual(control['top'], control['headTop'], control)
      self.assertGreaterEqual(control['top'], control['popTop'], control)
      self.assertLessEqual(control['bottom'], control['popBottom'], control)
    for a, b in zip(controls, controls[1:]):
      self.assertLessEqual(a['right'], b['left'])
    # Touch may synthesize :hover. A tapped control keeps no background.
    cmob.grant(self.proxy.base, ['clipboardReadWrite', 'clipboardSanitizedWrite'])
    for action, state in [('copy', '.is-copied')]:
      button = f'.work-pop-{action}'
      point = cmob.eval(f"""(() => {{ const r = document.querySelector('{button}').getBoundingClientRect();
        return [r.left - 5, r.top + r.height / 2]; }})()""")
      cmob.tap(*point)
      cmob.wait_for(f"""(() => {{ const b = document.querySelector('{button}{state}');
        return b && getComputedStyle(b).backgroundColor === 'rgba(0, 0, 0, 0)' &&
          !b.matches(':focus-visible'); }})()""", timeout=3)
    # Real touch taps 1 px inside all four corners of each 44 px target must act (Chrome hands a tap on the
    # popover border to .work-pop, so geometry alone is not enough).
    reopen = f"""(() => {{ const r = document.querySelector('[data-live-for="{m_mob}"] .has-full').getBoundingClientRect();
      return [r.left + r.width / 2, r.top + r.height / 2]; }})()"""
    names = ['copy', 'close']
    for name, control in zip(names, controls):
      for x, y in control['points']:
        label = f'{name} corner ({x:.1f}, {y:.1f})'
        if name == 'copy':
          cmob.tap(x, y)
          cmob.wait_for("document.querySelector('.work-pop-copy').classList.contains('is-copied')", timeout=3)
          cmob.wait_for("!document.querySelector('.work-pop-copy').classList.contains('is-copied')", timeout=4)
        else:
          cmob.tap(x, y)
          cmob.wait_for("document.querySelector('.work-pop').hidden", timeout=3)
          cmob.tap(*cmob.eval(reopen))
          cmob.wait_for("!document.querySelector('.work-pop').hidden", timeout=3)
      self.assertTrue(cmob.eval("!document.querySelector('.work-pop').hidden"), name)
    # Going back to conversation list on mobile closes pinned popover and clears command text.
    cmob.eval("document.querySelector('#conv-header .conv-back').click()")
    cmob.wait_for("document.querySelector('.work-pop').hidden && document.querySelector('.work-pop-body').textContent === ''", timeout=5)
    self.assertEqual([e for e in cmob.console_problems() if not expected_login_401(e)], [])

    # 6. Tab switch, conversation switch, and in-app sign-out (401 / showLogin) must close & wipe pinned .work-pop.
    c.wait_for(f"!!document.querySelector('[data-live-for=\"{m_mob}\"] .has-full')", timeout=8)
    c.eval(f"document.querySelector('[data-live-for=\"{m_mob}\"] .has-full').click()")
    c.wait_for("!document.querySelector('.work-pop').hidden", timeout=5)
    self.assertEqual(c.eval("document.querySelector('.work-pop-body').textContent"), multiline_cmd)
    c.eval('document.querySelector(\'.tab[data-tab="projects"]\').click()')
    c.wait_for("document.querySelector('.work-pop').hidden && document.querySelector('.work-pop-body').textContent === ''", timeout=5)
    c.eval('document.querySelector(\'.tab[data-tab="chats"]\').click()')

    c.wait_for(f"!!document.querySelector('[data-live-for=\"{m_mob}\"] .has-full')", timeout=8)
    c.eval(f"document.querySelector('[data-live-for=\"{m_mob}\"] .has-full').click()")
    c.wait_for("!document.querySelector('.work-pop').hidden", timeout=5)
    self.assertTrue(c.eval("__qa.open('Gem')"))
    c.wait_for("document.querySelector('.work-pop').hidden && document.querySelector('.work-pop-body').textContent === ''", timeout=5)

    self.assertTrue(c.eval("__qa.open('FullPopBot')"))
    c.wait_for(f"!!document.querySelector('[data-live-for=\"{m_mob}\"] .has-full')", timeout=8)
    c.eval(f"document.querySelector('[data-live-for=\"{m_mob}\"] .has-full').click()")
    c.wait_for("!document.querySelector('.work-pop').hidden", timeout=5)
    self.assertEqual(c.eval("document.querySelector('.work-pop-body').textContent"), multiline_cmd)
    c.eval("document.getElementById('guest-identity').click()")
    c.wait_for("document.getElementById('avatar-dialog').open && document.getElementById('av-signout').offsetHeight > 0", timeout=5)
    c.eval("document.getElementById('av-signout').click()")
    c.wait_for("!document.getElementById('login').hidden && document.getElementById('main').hidden", timeout=8)
    c.wait_for("document.querySelector('.work-pop').hidden && document.querySelector('.work-pop-body').textContent === ''", timeout=5)
    self.assertEqual(c.eval("fetch('/api/v1/auth/me').then(r => r.status)"), 401)
    self.assertTrue(c.eval("document.querySelector('.work-pop').hidden"))
    self.assertEqual(c.eval("document.querySelector('.work-pop-body').textContent"), '')
    self.assertEqual([e for e in c.console_problems() if not expected_login_401(e)], [])


if __name__ == '__main__':
  unittest.main()
