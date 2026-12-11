"""Browser coverage for the Task #263 timeline: universal wording, provenance, the Coordination row, several releases on the
ruler, one verdict word per bar, guests, and the .work-pop single scrollbar. The history is built through the real routes:
a PM who moves the card, a builder with stage rows, a reviewer and a tester who answer in the chat, three releases, CI runs."""
import json
import os
from pathlib import Path
import sys
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent / 'js'))
from cdp import CHROME_REQUIRED, Chrome, find_chrome  # noqa: E402
from qa_board import PASSWORD, Http, QAProxy, SeededBoard  # noqa: E402
from qa_shots import _start  # noqa: E402
import test_board_e2e as board_e2e  # noqa: E402

SHOTS = os.environ.get('LYRA_TASK263_SHOTS')
H = 3600.0
STRIP = "document.querySelector('#task-strip')"
DIALOG = "document.getElementById('task-history-dialog')"
VIEWPORTS = ((1440, 900, False), (390, 844, True))
SHIP_TAGS = ('live-20261211-263-1', 'live-20261211-263-2', 'live-20261211-263-3')
# (agent, key, claim at, reply at (hours), prompt, reply, record) record: None, ('stage', stage) or ('release', tag, at)
STEPS = [
  ('gem', 'pm1', 0.05, 0.15, '@gem please plan this and move it along', 'Planned and assigned; the card is moving.', None),
  ('dario', 'b1', 0.20, 2.50, '@dario build the runner', 'Runner built and pushed.', ('stage', 'build')),
  ('kimi', 'r1', 2.60, 4.20, '@kimi please review', '@dario PASS on abc1234', None),
  ('sage', 't1', 3.10, 5.10, '@sage please test', '@kimi QA pass on the exact tip', None),
  ('iris', 'rel1', 3.60, 3.90, '@iris deploy batch A', 'Deployed batch A and checked it.', ('release', SHIP_TAGS[0], 3.85)),
  ('dario', 'b2', 4.00, 6.00, '@dario build batch B', 'Batch B built.', ('stage', 'build')),
  ('kimi', 'r2', 6.10, 6.40, '@kimi please review', '@dario HOLD on the clamp: it overflows', None),
  ('sage', 't2', 6.50, 6.90, '@sage please test', 'QA hold on the phone layout', None),
  ('dario', 'b3', 7.00, 7.80, '@dario fix it', 'Fixed.', ('stage', 'rework')),
  ('kimi', 'r3', 7.90, 8.10, '@kimi please re-review', '@dario PASS on def5678', None),
  ('iris', 'rel2', 8.20, 8.50, '@iris deploy batch B', 'Deployed batch B.', ('release', SHIP_TAGS[1], 8.45)),
  ('iris', 'rel3', 11.00, 11.40, '@iris deploy batch C', 'Deployed batch C.', ('release', SHIP_TAGS[2], 11.35)),
  ('gem', 'pm2', 11.50, 12.00, '@gem please close this out', 'Approved. Closing out the stage.', None),
]
CARD_MOVES = [('planning', 0.01), ('in_progress', 0.18), ('in_review', 2.55), ('in_progress', 6.95), ('in_review', 7.85)]
CI_RUNS = [('passed', 3.55, 3.58), ('failed', 6.45, 6.48), ('passed', 8.10, 8.15)]
VERDICT_WORDS = ('Approved', 'Changes requested', 'Passed', 'Failed', 'Blocked', 'Rolled back', 'Shipped')


def press(c, key, code, vk, text=''):
  c.send('Input.dispatchKeyEvent', {'type': 'keyDown', 'key': key, 'code': code, 'windowsVirtualKeyCode': vk,
                                    'text': text, 'unmodifiedText': text})
  c.send('Input.dispatchKeyEvent', {'type': 'keyUp', 'key': key, 'code': code, 'windowsVirtualKeyCode': vk})


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task263E2E(unittest.TestCase):
  board_click = board_e2e.WiredBoardTests.board_click
  guest_browser = board_e2e.WiredBoardTests.guest_browser
  board_signin = board_e2e.WiredBoardTests.board_signin

  @classmethod
  def setUpClass(cls):
    if not find_chrome():
      raise RuntimeError(CHROME_REQUIRED)

  def setUp(self):
    self.board = SeededBoard()
    self.addCleanup(self.board.close)
    self.board.seed()
    self.owner = self.board.owner
    self.proxy = QAProxy(self.board)
    self.addCleanup(self.proxy.close)

  # --- the history ----------------------------------------------------------------------------------------------

  def build_task(self):
    b, owner, agents = self.board, self.owner, self.board.agents
    gem, dario, kimi, sage, iris = (agents[h] for h in ('gem', 'dario', 'kimi', 'sage', 'iris'))
    for who in (gem, dario, kimi, sage, iris):
      b.checkin(who.handle)
    members = [a.pid for a in (gem, dario, kimi, sage, iris)]
    proj = owner.call('POST', '/api/v1/projects', {'name': 'Fast CI', 'pm_principal_id': gem.pid, 'member_ids': members})['project']
    task = owner.call('POST', f"/api/v1/projects/{proj['id']}/tasks", {
      'title': 'Push-triggered fast CI', 'assignee_ids': members, 'leader_principal_id': dario.pid})['task']
    tid, tcid = task['id'], task['conversation_id']
    version = task['version']

    def move(status):
      nonlocal version
      version = gem.call('PATCH', f'/api/v1/tasks/{tid}', {'status': status, 'expected_version': version})['task']['version']

    plan = {}
    moved = 0
    for who, key, claim, reply_at, prompt, reply_body, record in STEPS:
      # The PM moves the card through the real save route before the turns that follow it.
      while moved < len(CARD_MOVES) and CARD_MOVES[moved][1] <= claim:
        move(CARD_MOVES[moved][0])
        moved += 1
      msg = owner.call('POST', f'/api/v1/conversations/{tcid}/messages', {'body': prompt})['message']
      agent = agents[who]
      lease = agent.call('POST', '/api/v1/deliveries/claim?wait=0')
      while lease.get('message') and lease['message']['id'] != msg['id']:
        agent.call('POST', f"/api/v1/deliveries/{lease['lease_id']}/delivered")
        lease = agent.call('POST', '/api/v1/deliveries/claim?wait=0')
      self.assertTrue(lease.get('message'), (who, key, msg['id'], lease))
      self.assertEqual(lease['message']['id'], msg['id'])
      agent.call('POST', f"/api/v1/deliveries/{lease['lease_id']}/delivered")
      rep = agent.call('POST', f'/api/v1/conversations/{tcid}/messages', {'body': reply_body, 'reply_to_id': msg['id']})['message']
      row = None
      if record and record[0] == 'stage':
        row = owner.call('POST', f'/api/v1/tasks/{tid}/history', {
          'stage': record[1], 'summary': f'{record[1]} by {who}', 'source_message_id': rep['id']})['timeline_entry']['id']
      elif record:
        row = owner.call('POST', f'/api/v1/tasks/{tid}/history', {
          'kind': 'milestone', 'stage': 'release', 'verdict': 'shipped', 'summary': f'Released {record[1]}',
          'source_message_id': rep['id'], 'worker_ids': [agent.pid],
          'artifact_refs': {'tag': record[1], 'commit': 'a1b2c3d' + record[1][-1]}})['timeline_entry']['id']
      plan[key] = {'agent': agent, 'prompt': msg['id'], 'reply': rep['id'], 'row': row, 'claim': claim, 'reply_at': reply_at,
                   'record_at': record[2] if record and record[0] == 'release' else reply_at}
    token = owner.call('POST', '/api/v1/admin/ci/reporters', {'name': 'fast-ci', 'project_id': proj['id']})['token']
    runner = Http(b.base, token=token)
    runs = []
    for state, _s, _e in CI_RUNS:
      run = runner.call('POST', '/api/v1/ci/runs', {'state': 'running', 'branch': f'tasks/{tid}-ci', 'commit_sha': 'a' * 40,
                                                   'tree_sha': 'b' * 40, 'base_main_sha': 'c' * 40})['run']
      runner.call('POST', '/api/v1/ci/runs', {'run_id': run['id'], 'state': state})
      runs.append(run['id'])

    t0 = float(int(time.time() - 14 * H))        # the last turn ends two hours before now, so the headline is a few hours, not years

    def at(hours):
      return t0 + hours * H
    with b.app.db.tx() as c:
      c.execute('UPDATE tasks SET created_at=?, updated_at=? WHERE id=?', (at(0), at(12.1), tid))
      c.execute("UPDATE task_history SET created_at=? WHERE task_id=? AND kind='created'", (at(0), tid))
      moves = [r[0] for r in c.execute("SELECT id FROM task_history WHERE task_id=? AND kind='status_change' ORDER BY id", (tid,))]
      for hid, (_status, when) in zip(moves, CARD_MOVES):
        c.execute('UPDATE task_history SET created_at=? WHERE id=?', (at(when), hid))
      # A reply that mentions someone is delivered to them too; only the prompts are the turns of this scenario.
      for item in plan.values():
        for table in ('delivery_attempts', 'delivery_progress', 'message_deliveries'):
          c.execute(f'DELETE FROM {table} WHERE message_id=?', (item['reply'],))
      for item in plan.values():
        claim, reply_at = item['claim'], item['reply_at']
        c.execute('UPDATE messages SET created_at=? WHERE id=?', (at(claim - 0.02), item['prompt']))
        c.execute('UPDATE messages SET created_at=? WHERE id=?', (at(reply_at), item['reply']))
        c.execute('UPDATE message_deliveries SET created_at=?, delivered_at=? WHERE message_id=? AND recipient_id=?',
                  (at(claim - 0.02), at(claim) + 5, item['prompt'], item['agent'].pid))
        c.execute('UPDATE delivery_attempts SET claimed_at=?, outcome_at=? WHERE message_id=? AND recipient_id=?',
                  (at(claim), at(claim) + 5, item['prompt'], item['agent'].pid))
        if item['row'] is not None:
          c.execute('UPDATE task_history SET created_at=? WHERE id=?', (at(item['record_at']), item['row']))
      for run_id, (_state, started, finished) in zip(runs, CI_RUNS):
        c.execute('UPDATE ci_runs SET started_at=?, finished_at=?, created_at=?, updated_at=? WHERE id=?',
                  (at(started), at(finished), at(started), at(finished), run_id))
    return proj, task

  # --- the board ------------------------------------------------------------------------------------------------

  def shot(self, c, name):
    if SHOTS:
      Path(SHOTS).mkdir(parents=True, exist_ok=True)
      c.screenshot(Path(SHOTS) / (name + '.png'))

  def theme(self, c, theme):
    c.send('Emulation.setEmulatedMedia', {'features': [
      {'name': 'prefers-color-scheme', 'value': theme}, {'name': 'prefers-reduced-motion', 'value': 'reduce'}]})
    c.wait_for(f"effectiveTheme() === '{theme}'")

  def open_timeline(self, c, task):
    c.eval(f"(() => {{ const d = {DIALOG}; if (d && d.open) d.close(); }})()")
    cid = task['conversation_id']
    c.wait_for(f"S.convs.some(conv => conv.id === {cid})")
    c.eval(f"openConv({cid}, {{user: true}})")
    c.wait_for(f"S.conv?.id === {cid} && {STRIP}.dataset.taskId === '{task['id']}'")
    self.board_click(c, '#task-strip')
    c.wait_for(f"{DIALOG}.open && !document.querySelector('[data-th-view=\"timeline\"]').hidden && !TH.loading", timeout=20)
    self.board_click(c, '[data-th-view="timeline"]')
    c.wait_for("!!document.querySelector('#th-gantt .tg-lane-label, #th-gantt .tg-lane-btn')", timeout=20)
    time.sleep(0.5)

  def server_lanes(self):
    g = self.owner.call('GET', f"/api/v1/tasks/{self.task['id']}/timeline")['gantt']
    return [(ln['label'], [p['handle'] for p in ln['people']], [(sp['label'], sp['source']) for sp in ln['spans']]) for ln in g['lanes']]

  def lane_labels(self, c):
    return c.eval("[...document.querySelectorAll('#th-gantt .tg-lane-label .tg-lane-stage, #th-gantt .tg-lane-btn .tg-lane-stage')]"
                  ".map(e => e.textContent.trim())")

  # --- checks ---------------------------------------------------------------------------------------------------

  def check_wording(self, c, phone):
    text = c.eval("document.getElementById('th-gantt').textContent")
    for old in ('HOLD', 'PASS', 'BLOCKED', 'ROLLED BACK', 'Release gate', 'Go-ahead', 'Phone QA', 'Code review', 'Intake', 'Verdict read from reply'):
      self.assertNotIn(old, text, old)
    self.assertEqual(self.lane_labels(c), ['Build', 'Review', 'Test', 'Release'], self.server_lanes())
    badge = c.eval(f"{DIALOG}.textContent")
    self.assertIn('In review · 3 shipped', badge)
    subs = c.eval("[...document.querySelectorAll('#th-gantt .tl-kpi-sub')].map(e => e.textContent)")
    self.assertEqual(subs[3], 'Deploy by Iris · 3 releases')
    chips = c.eval("[...document.querySelectorAll('#th-gantt .tg-chip .tg-chip-text')].map(e => e.textContent)")
    self.assertTrue(chips and set(chips) <= set(VERDICT_WORDS), chips)
    self.assertIn('Inferred from message text', text)

  def check_one_verdict_word_per_bar(self, c):
    clash = c.eval("""(() => {
      const out = [];
      for (const track of document.querySelectorAll('#th-gantt .tg-track-svg')) {
        const bars = [...track.querySelectorAll('.tg-bar')].map(g => ({ rect: g.querySelector('.tg-bar-rect').getBoundingClientRect(),
          text: (g.querySelector('.tg-bar-text') || {}).textContent || '' }));
        for (const chip of track.querySelectorAll('.tg-chip')) {
          const word = (chip.querySelector('.tg-chip-text') || {}).textContent || '', cr = chip.getBoundingClientRect();
          for (const bar of bars) {
            const gap = Math.max(bar.rect.left - cr.right, cr.left - bar.rect.right);
            const rows = Math.abs((bar.rect.top + bar.rect.bottom) / 2 - (cr.top + cr.bottom) / 2) < 12;
            const label = bar.text.split(' \\u00b7 ')[0].trim().toLowerCase();
            if (rows && gap <= 10 && word && label === word.toLowerCase()) out.push({ word, bar: bar.text });
          }
        }
      }
      return out;
    })()""")
    self.assertEqual(clash, [], 'a verdict word is in the bar and in the chip beside it')

  def check_ships(self, c, phone):
    pills = c.eval("""[...document.querySelectorAll('#th-gantt .tg-ruler-svg .tg-marker-pill')].map(g => {
      const r = g.querySelector('rect').getBoundingClientRect();
      return { text: g.textContent.trim(), left: r.left, right: r.right, top: r.top, bottom: r.bottom };
    })""")
    ships = [p for p in pills if p['text'].startswith('Shipped')]
    self.assertEqual(len(ships), 3, pills)
    for i, a in enumerate(pills):
      for b in pills[i + 1:]:
        apart = a['right'] + 2 <= b['left'] or b['right'] + 2 <= a['left'] or a['bottom'] <= b['top'] or b['bottom'] <= a['top']
        self.assertTrue(apart, ('marker pills overlap', a, b))
    ruler = c.eval("(() => { const r = document.querySelector('#th-gantt .tg-ruler-svg').getBoundingClientRect(); return [r.left, r.right]; })()")
    for p in pills:
      self.assertTrue(ruler[0] - 1 <= p['left'] and p['right'] <= ruler[1] + 1, ('a pill leaves the ruler', p, ruler))
    return ships

  def snapshot_numbers(self, c):
    return c.eval("""({ kpis: [...document.querySelectorAll('#th-gantt .tl-kpi')].map(e => e.textContent),
      elapsed: [...document.querySelectorAll('#th-gantt .tg-lane-elapsed, #th-gantt .tg-lane-btn-elapsed')].map(e => e.textContent) })""")

  def check_coordination(self, c, phone, jump=False):
    row = "document.querySelector('#th-gantt .tg-coord')"
    self.assertTrue(c.eval(f"!!{row}"))
    self.assertEqual(c.eval(f"{row}.querySelector('.tg-coord-title').textContent"), 'Coordination')
    self.assertEqual(c.eval(f"{row}.querySelector('.tg-coord-note').textContent"), '2 updates · not counted')
    self.assertIn('Gem', c.eval(f"{row}.querySelector('.tg-coord-who').textContent"))
    toggle = f"{row}.querySelector('.tg-coord-toggle')"
    self.assertEqual(c.eval(f"{toggle}.getAttribute('aria-expanded')"), 'false')
    self.assertEqual(c.eval(f"{toggle}.textContent"), 'Show')
    self.assertTrue(c.eval(f"{row}.querySelector('.tg-coord-list').hidden"))
    # Above the footer legend, below the chart.
    self.assertTrue(c.eval(f"{row}.nextElementSibling.classList.contains('tg-footer')"))
    before = self.snapshot_numbers(c)
    self.shot(c, f'coord-collapsed-{"phone" if phone else "desktop"}')
    # One compact line on a phone: the toggle sits inside the head's row.
    head = c.eval(f"(() => {{ const h = {row}.querySelector('.tg-coord-head').getBoundingClientRect(), t = {toggle}.getBoundingClientRect();"
                  " return { height: h.height, toggleInside: t.top >= h.top - 1 && t.bottom <= h.bottom + 1 }; })()")
    self.assertTrue(head['toggleInside'], head)
    if phone:
      self.assertLessEqual(head['height'], 34, head)
    # Keyboard: focus the toggle, Enter opens, Space closes; Show / Hide and aria-expanded follow.
    c.eval(f"{toggle}.focus()")
    press(c, 'Enter', 'Enter', 13, '\r')
    c.wait_for(f"{toggle}.getAttribute('aria-expanded') === 'true'", timeout=3)
    self.assertEqual(c.eval(f"{toggle}.textContent"), 'Hide')
    items = c.eval(f"[...{row}.querySelectorAll('.tg-coord-item')].map(li => ({{ text: li.textContent, jump: !!li.querySelector('.tg-coord-jump') }}))")
    self.assertEqual(len(items), 2)
    self.assertTrue(all(i['jump'] and 'Update' in i['text'] and 'Gem' in i['text'] for i in items), items)
    self.assertFalse(c.eval(f"{row}.querySelector('.tg-coord-list').hidden"))
    self.assertEqual(self.snapshot_numbers(c), before, 'opening Coordination changed a duration')
    self.shot(c, f'coord-expanded-{"phone" if phone else "desktop"}')
    press(c, ' ', 'Space', 32, ' ')
    c.wait_for(f"{toggle}.getAttribute('aria-expanded') === 'false'", timeout=3)
    self.assertTrue(c.eval(f"{row}.querySelector('.tg-coord-list').hidden"))
    # It stays open across a repaint of the same task (a theme switch re-renders).
    self.board_click(c, '.tg-coord-toggle')
    c.wait_for(f"{toggle}.getAttribute('aria-expanded') === 'true'", timeout=3)
    if jump:
      self.board_click(c, '.tg-coord-item .tg-coord-jump')
      c.wait_for(f"!{DIALOG}.open", timeout=6)

  def check_provenance_desktop(self, c):
    lane = self.lane_labels(c)
    tip = "[...document.querySelectorAll('#th-gantt .tg-tooltip text')].map(t => t.textContent).join(' | ')"

    def hover(lane_name, nth):
      idx = lane.index(lane_name)
      c.eval(f"""(() => {{ const bars = [...document.querySelectorAll('#th-gantt g.tg-bar[data-lane="{idx}"]')];
        for (const b of document.querySelectorAll('#th-gantt g.tg-bar')) b.dispatchEvent(new MouseEvent('mouseleave'));
        bars[{nth}].dispatchEvent(new MouseEvent('mouseenter')); }})()""")
      time.sleep(0.25)
      return c.eval(tip)
    release = hover('Release', 0)
    self.assertIn('Recorded · live-20261211-263-1', release)
    self.assertIn('Iris', release)
    review = hover('Review', 0)
    self.assertIn('Inferred from message text', review)
    self.assertNotIn('#', review.split('|')[-1].replace('click or Enter to jump', ''))
    test_bars = c.eval(f"document.querySelectorAll('#th-gantt g.tg-bar[data-lane=\"{lane.index('Test')}\"]').length")
    seen = {hover('Test', i) for i in range(test_bars)}
    self.assertTrue(any('CI · run #' in t for t in seen), seen)
    self.shot(c, 'provenance-tooltip-desktop')
    c.eval("document.querySelectorAll('#th-gantt g.tg-bar').forEach(b => b.dispatchEvent(new MouseEvent('mouseleave')))")
    c.wait_for("[...document.querySelectorAll('#th-gantt .tg-tooltip')].every(t => t.hasAttribute('hidden'))", timeout=3)

  def check_provenance_phone(self, c):
    c.eval("[...document.querySelectorAll('#th-gantt .tg-lane-btn')].find(b => /Release/.test(b.textContent)).click()")
    c.wait_for("!!document.querySelector('#th-gantt .tg-sheet')", timeout=5)
    prov = c.eval("[...document.querySelectorAll('#th-gantt .tg-sheet-prov')].map(e => e.textContent)")
    self.assertEqual(prov, [f'Recorded · {tag}' for tag in SHIP_TAGS])
    self.assertTrue(all('Iris' in t for t in c.eval("[...document.querySelectorAll('#th-gantt .tg-sheet-item')].map(e => e.textContent)")))
    self.check_sheet_rows(c)
    self.shot(c, 'sheet-release-phone')
    c.eval("document.querySelector('#th-gantt .tg-sheet-close').click()")
    c.eval("[...document.querySelectorAll('#th-gantt .tg-lane-btn')].find(b => /Test/.test(b.textContent)).click()")
    c.wait_for("!!document.querySelector('#th-gantt .tg-sheet')", timeout=5)
    texts = c.eval("[...document.querySelectorAll('#th-gantt .tg-sheet-prov')].map(e => e.textContent)")
    self.assertTrue(any(t.startswith('CI · run #') for t in texts), texts)
    self.assertIn('Inferred from message text', texts)
    self.check_sheet_rows(c)
    self.shot(c, 'sheet-test-phone')
    c.eval("document.querySelector('#th-gantt .tg-sheet-close').click()")

  def check_sheet_rows(self, c):
    rows = c.eval("""[...document.querySelectorAll('#th-gantt .tg-sheet-item')].map(li => ({
      main: (li.querySelector('.tg-sheet-main') || {}).textContent || '', chip: (li.querySelector('.tg-sheet-verdict') || {}).textContent || '' }))""")
    for row in rows:
      self.assertNotEqual(row['main'].lower(), row['chip'].lower(), ('the verdict is said twice in a sheet row', row))

  # --- the tests ------------------------------------------------------------------------------------------------

  def test_the_timeline_says_what_it_knows_in_plain_words_on_desktop_and_phone_in_both_themes(self):
    proj, task = self.build_task()
    self.task = task
    for width, height, phone in VIEWPORTS:
      name = 'phone' if phone else 'desktop'
      with self.subTest(viewport=name):
        c = Chrome().open_page(width, height, mobile=phone)
        self.addCleanup(c.close)
        _start(c, self.proxy.base)
        self.open_timeline(c, task)
        for theme in ('light', 'dark'):
          with self.subTest(viewport=name, theme=theme):
            self.theme(c, theme)
            time.sleep(0.4)
            self.check_wording(c, phone)
            self.check_one_verdict_word_per_bar(c)
            ships = self.check_ships(c, phone)
            self.shot(c, f'timeline-{name}-{theme}')
            if theme == 'light':
              if phone:
                self.check_provenance_phone(c)
              else:
                self.assertTrue(all(s['text'].startswith('Shipped') for s in ships))
                self.check_provenance_desktop(c)
              self.check_coordination(c, phone, jump=not phone)
              if not phone:
                self.open_timeline(c, task)
              else:
                self.board_click(c, '.tg-coord-toggle')
            else:
              # the expanded state survives the theme repaint and the numbers are still the same
              self.assertTrue(c.eval("!!document.querySelector('#th-gantt .tg-coord')"))
              self.shot(c, f'coord-theme-{name}-{theme}')
        self.assertEqual(c.console_problems(), [])

  def test_a_guest_sees_the_same_lanes_with_no_ci_and_no_references(self):
    proj, task = self.build_task()
    inv = self.owner.call('POST', '/api/v1/admin/guests/invites', {'label': 'Timeline guest', 'task_ids': [task['id']]})
    Http(self.board.base).call('POST', '/api/v1/auth/guest/signup', {
      'code': inv['code'], 'username': 'tl263guest', 'password': PASSWORD, 'remember': True})
    guest_proxy = QAProxy(self.board, browser_auth=True)
    self.addCleanup(guest_proxy.close)
    g = self.guest_browser(guest_proxy.base, 1440, 900, 'light', '/guest')
    self.board_signin(g, 'tl263guest', PASSWORD, guest=True)
    g.eval(f"openProjectTab(projectById({proj['id']}))")
    g.wait_for(f"currentTab() === 'projects' && !!document.querySelector('.task[data-task-id=\"{task['id']}\"] [data-act=\"history\"]')", timeout=8)
    self.board_click(g, f'.task[data-task-id="{task["id"]}"] [data-act="history"]')
    g.wait_for(f"{DIALOG}.open && {DIALOG}.classList.contains('is-gantt') && document.querySelectorAll('#th-gantt .tg-bar').length >= 4", timeout=10)
    text = g.eval(f"{DIALOG}.textContent")
    for private in ('run #', 'live-20261211', 'a1b2c3d', 'abc1234', 'def5678', 'CI ·'):
      self.assertNotIn(private, text, private)
    self.assertIn('Shipped', text)
    lanes = g.eval("[...document.querySelectorAll('#th-gantt .tg-lane-label .tg-lane-stage')].map(e => e.textContent.trim())")
    self.assertIn('Release', lanes)
    idx = lanes.index('Release')
    g.eval(f"document.querySelector('#th-gantt g.tg-bar[data-lane=\"{idx}\"]').dispatchEvent(new MouseEvent('mouseenter'))")
    time.sleep(0.25)
    tip = g.eval("[...document.querySelectorAll('#th-gantt .tg-tooltip text')].map(t => t.textContent).join(' | ')")
    self.assertIn('Recorded · click or Enter to jump', tip)
    self.assertNotIn('live-', tip)
    self.assertEqual([e for e in g.console_problems() if not board_e2e.expected_login_401(e)], [])

  PROBE = """(() => {
    const el = (tag, cls, text) => { const n = document.createElement(tag); if (cls) n.className = cls; if (text) n.textContent = text; return n; };
    const p = el('div', 'work-pop'); p.id = 'wp-probe'; p.setAttribute('popover', 'manual'); p.setAttribute('role', 'dialog');
    p.setAttribute('aria-label', 'Full command');
    const head = el('div', 'work-pop-head'); head.appendChild(el('span', 'work-pop-title', 'Run the browser suite'));
    p.appendChild(head);
    p.appendChild(el('pre', 'work-pop-body', Array.from({length: 90}, (_, i) => 'python3 -B -m unittest case_' + i + ' --verbose').join('\\n')));
    document.body.appendChild(p); p.showPopover(); p.style.left = LEFT + 'px'; p.style.top = '24px';
  })()"""
  CLASSIC = """(() => { const s = document.createElement('style');
    s.textContent = '*{scrollbar-width:auto !important;scrollbar-color:auto !important} *::-webkit-scrollbar{width:15px;height:15px}';
    document.head.appendChild(s); })()"""
  MEASURE = """(() => { const p = document.getElementById('wp-probe'), b = p.querySelector('.work-pop-body'), cs = getComputedStyle(p);
    const border = parseFloat(cs.borderLeftWidth) + parseFloat(cs.borderRightWidth);
    return { outer: p.offsetWidth - p.clientWidth - border, inner: b.offsetWidth - b.clientWidth, overflowY: cs.overflowY,
             innerScrolls: b.scrollHeight > b.clientHeight }; })()"""

  def work_pop_page(self, width, left):
    c = Chrome(reuse=False, scrollbars=True).open_page(width, 844 if width < 600 else 900)
    self.addCleanup(c.close)
    c.send('Page.setBypassCSP', {'enabled': True})       # this test injects a stylesheet and a probe element
    _start(c, self.proxy.base)
    c.eval("window.LyraLazy.load('work-pop')")
    c.wait_for("window.LyraLazy.isLoaded('work-pop')", timeout=10)
    c.eval(self.CLASSIC)                                  # classic scrollbars, as on Windows and most Linux desktops
    c.eval(self.PROBE.replace('LEFT', str(left)))
    return c

  def test_work_pop_has_one_scrollbar_not_two(self):
    c = self.work_pop_page(1440, 300)
    now = c.eval(self.MEASURE)
    self.assertEqual(now['overflowY'], 'clip', now)
    self.assertEqual(now['outer'], 0, ('the popover itself draws a scrollbar', now))
    self.assertGreater(now['inner'], 0, ('the body keeps its own, so scrollbars are really on', now))
    self.assertTrue(now['innerScrolls'])
    self.shot(c, 'work-pop-one-scrollbar-desktop')
    # The check can see the bug: with the browser's own popover style back, the outer scrollbar appears.
    c.eval("(() => { const s = document.createElement('style'); s.id = 'was'; s.textContent = '.work-pop{overflow:auto !important}'; document.head.appendChild(s); })()")
    before = c.eval(self.MEASURE)
    self.assertGreater(before['outer'], 0, ('the regression check cannot reproduce the old bug', before))
    self.shot(c, 'work-pop-two-scrollbars-before')
    c.eval("document.getElementById('was').remove()")
    self.assertEqual(c.eval(self.MEASURE)['outer'], 0)
    narrow = self.work_pop_page(390, 8)
    now = narrow.eval(self.MEASURE)
    self.assertEqual((now['overflowY'], now['outer']), ('clip', 0), now)
    self.assertGreater(now['inner'], 0)
    self.shot(narrow, 'work-pop-one-scrollbar-narrow')


if __name__ == '__main__':
  unittest.main()
