"""Browser coverage for Task #271 Batch B: Gantt corrections are silent.

A correction made through the real API (Batch A) reaches an open timeline by the existing refresh: the turn simply sits in its
corrected lane. Nothing new appears: no mark, pill, section, toast or notification, and the bar keeps its original provenance
("From activity"). Focus and the Coordination row's open state survive the refresh, a reversal restores the computed layout,
and a guest's open timeline refreshes the same way with no correction details. At 390 px the Coordination row keeps its Show
control inside the row (it was clipped before Batch B). Fixture: a synthetic replay of Task #270's planning, with its recorded
turns of 514 s (the PM) and 207 s (a Consul) overlapping, a 66 s approval and a live build."""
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

SHOTS = os.environ.get('LYRA_TASK271_SHOTS')
DIALOG = "document.getElementById('task-history-dialog')"
STRIP = "document.querySelector('#task-strip')"
LANES = "[...document.querySelectorAll('#th-gantt .tg-lane-label .tg-lane-stage, #th-gantt .tg-lane-btn .tg-lane-stage')].map(e => e.textContent.trim())"
COORD = "document.querySelector('#th-gantt .tg-coord')"
NEW_UI = ".tg-fix, .tg-corrected-mark, .is-corrected, .tg-sheet-corrected, [class*='correct']"


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task271E2E(unittest.TestCase):
  board_click = board_e2e.WiredBoardTests.board_click
  guest_browser = board_e2e.WiredBoardTests.guest_browser
  board_signin = board_e2e.WiredBoardTests.board_signin

  @classmethod
  def setUpClass(cls):
    if not find_chrome():
      raise RuntimeError(CHROME_REQUIRED)

  def setUp(self):
    b = self.board = SeededBoard()
    self.addCleanup(b.close)
    b.seed()
    self.owner = b.owner
    self.proxy = QAProxy(b)
    self.addCleanup(self.proxy.close)
    a = b.agents
    self.pm, self.consul, self.dev, self.corrector = a['kimi'], a['sage'], a['dario'], a['iris']
    members = [x.pid for x in (self.pm, self.consul, self.dev, self.corrector)]
    proj = self.proj = self.owner.call('POST', '/api/v1/projects', {
      'name': 'Mobile Chats', 'pm_principal_id': self.pm.pid, 'member_ids': members})['project']
    task = self.task = self.owner.call('POST', f"/api/v1/projects/{proj['id']}/tasks", {
      'title': 'Swipe right to return to the conversation list', 'status': 'planning', 'assignee_ids': members})['task']
    tid, cid = task['id'], task['conversation_id']
    owner_id = b.app.db.one("SELECT id FROM principals WHERE kind='owner'")[0]
    t0 = self.t0 = float(int(time.time() - 1900))

    def message(c, sender, at, parent=None, body='Here is my contribution.'):
      return c.execute('INSERT INTO messages(conversation_id,sender_id,recipient_id,body,reply_to_id,mode,priority,state,created_at) '
                       "VALUES(?,?,?,?,?,'queue',0,'delivered',?)", (cid, sender, owner_id, body, parent, t0 + at)).lastrowid

    def delivery(c, mid, who, at):
      return c.execute('INSERT INTO message_deliveries(message_id,recipient_id,created_at,delivered_at,state) '
                       "VALUES(?,?,?,?,'delivered')", (mid, who, t0 + at - 1, t0 + at)).lastrowid

    with b.app.db.tx() as c:
      # Two Consuls: one designs (a coordinator turn), the other corrects. The PM is a coordinator too.
      c.execute("UPDATE principals SET role='consul' WHERE id IN (?, ?)", (self.consul.pid, self.corrector.pid))
      # Task #270's cast: the PM and a Consul design, a second Consul approves and later corrects. Three names fill the row.
      for who, name in ((self.pm, 'Claude'), (self.consul, 'Gem'), (self.corrector, 'Peter')):
        c.execute('UPDATE principals SET display_name=? WHERE id=?', (name, who.pid))
      c.execute("UPDATE tasks SET status='in_progress', created_at=?, updated_at=? WHERE id=?", (t0, t0 + 586, tid))
      c.execute("UPDATE task_history SET stage='spec', status='planning', created_at=? WHERE task_id=?", (t0, tid))
      c.execute("INSERT INTO task_history(task_id,kind,summary,status,created_at,stage) "
                "VALUES(?, 'status_change','Plan approved','in_progress',?,'build')", (tid, t0 + 586))
      ask = message(c, owner_id, 0, body='Please review the swipe plan.')
      delivery(c, ask, self.pm.pid, 6)                       # the PM: 514 s
      delivery(c, ask, self.consul.pid, 20)                  # the Consul: 207 s, inside the PM's turn
      self.short = message(c, self.consul.pid, 227, ask, 'Design input: browser cancellation always aborts.')
      self.long = message(c, self.pm.pid, 520, ask, 'Design input: verify the filtered list scroll.')
      delivery(c, self.long, self.corrector.pid, 520)        # the approval: 66 s of coordination
      self.evidence = message(c, self.corrector.pid, 586, self.long, 'Plan approved. The build starts now.')
      delivery(c, self.evidence, self.dev.pid, 587)          # the build: live
    self.addCleanup(self.drop_consuls)

  def drop_consuls(self):
    with self.board.app.db.tx() as c:
      c.execute("UPDATE principals SET role=NULL WHERE id IN (?, ?)", (self.consul.pid, self.corrector.pid))

  # --- writes through the real API (Batch A) ----------------------------------------------------------------------

  def turn(self, reply):
    """What an agent reads first: the turn's span_ref and its newest correction link (a reversal counts)."""
    g = self.corrector.call('GET', f"/api/v1/tasks/{self.task['id']}/timeline")['gantt']
    found = [sp for ln in g['lanes'] + [g.get('coordination') or {}] for sp in ln.get('spans', []) if sp.get('to_mid') == reply]
    self.assertEqual(len(found), 1, found)
    return found[0]

  def correct(self, reply, key):
    sp = self.turn(reply)
    return self.corrector.call('POST', f"/api/v1/tasks/{self.task['id']}/gantt-corrections", {
      'action': 'reclassify', 'span_ref': f'reply:{reply}', 'to_lane': 'spec', 'expected_from_lane': 'coordination',
      'expected_correction_id': sp['latest_correction_id'], 'reason': f'SECRET-REASON-{key}: design input accepted with the plan',
      'evidence_message_id': self.evidence, 'idempotency_key': key})['correction']

  def reverse(self, row, key):
    return self.corrector.call('POST', f"/api/v1/tasks/{self.task['id']}/gantt-corrections", {
      'action': 'reverse', 'span_ref': row['span_ref'], 'expected_from_lane': 'spec', 'expected_correction_id': row['id'],
      'reason': 'Return to the computed lane', 'evidence_message_id': self.evidence, 'idempotency_key': key})['correction']

  # --- the board ----------------------------------------------------------------------------------------------------

  def page(self, width, height, theme):
    c = Chrome().open_page(width, height, mobile=width < 960)
    self.addCleanup(c.close)
    c.send('Emulation.setEmulatedMedia', {'features': [
      {'name': 'prefers-color-scheme', 'value': theme}, {'name': 'prefers-reduced-motion', 'value': 'reduce'}]})
    _start(c, self.proxy.base)
    c.wait_for(f"effectiveTheme() === '{theme}'")
    cid = self.task['conversation_id']
    c.wait_for(f"S.convs.some(conv => conv.id === {cid})")
    c.eval(f"openConv({cid}, {{user: true}})")
    c.wait_for(f"S.conv?.id === {cid} && {STRIP}.dataset.taskId === '{self.task['id']}'")
    self.board_click(c, '#task-strip')
    c.wait_for(f"{DIALOG}.open && !document.querySelector('[data-th-view=\"timeline\"]').hidden && !TH.loading", timeout=20)
    self.board_click(c, '[data-th-view="timeline"]')
    c.wait_for(f"!!{COORD} && !!document.querySelector('#th-gantt .tg-bar')", timeout=20)
    time.sleep(0.4)
    return c

  def shot(self, c, name):
    if SHOTS:
      Path(SHOTS).mkdir(parents=True, exist_ok=True)
      c.screenshot(Path(SHOTS) / (name + '.png'))

  def coord_note(self, c):
    return c.eval(f"{COORD}.querySelector('.tg-coord-note').textContent")

  def toasts(self, c):
    return c.eval("document.querySelectorAll('#toasts > *').length")

  def assert_silent(self, c, toasts_before):
    self.assertEqual(self.toasts(c), toasts_before)
    self.assertEqual(c.eval(f"document.querySelectorAll({json.dumps('#task-history-dialog ' + NEW_UI.replace(', ', ', #task-history-dialog '))}).length"), 0)
    text = c.eval(f"{DIALOG}.textContent")
    for word in ('Corrected', 'Corrections', 'SECRET-REASON', 'corrected'):
      self.assertNotIn(word, text, word)

  def show_toggle_inside(self, c):
    return c.eval(f"""(() => {{
      const row = {COORD}, t = row.querySelector('.tg-coord-toggle'), r = row.getBoundingClientRect(), b = t.getBoundingClientRect();
      const head = row.querySelector('.tg-coord-head').getBoundingClientRect();
      return {{ inside: b.left >= r.left && b.right <= r.right + 0.5 && b.width > 20, oneLine: head.height <= 34,
               fits: row.scrollWidth <= row.clientWidth + 1 }};
    }})()""")

  # --- tests --------------------------------------------------------------------------------------------------------

  def test_a_correction_and_its_reversal_reach_the_open_timeline_silently(self):
    for theme in ('light', 'dark'):
      with self.subTest(theme=theme):
        c = self.page(1440, 900, theme)
        self.assertNotIn('Explore', c.eval(LANES))
        self.assertEqual(self.coord_note(c), '3 updates · not counted')
        self.board_click(c, '#th-gantt .tg-coord-toggle')            # open the row, and keep focus on its toggle
        c.wait_for(f"{COORD}.classList.contains('is-open') && document.activeElement?.classList.contains('tg-coord-toggle')")
        toasts = self.toasts(c)
        key = f'{theme}-'
        short = self.correct(self.short, key + 'short')
        c.wait_for(f"{LANES}.includes('Explore')", timeout=10)
        c.wait_for(f"{COORD}.querySelector('.tg-coord-note').textContent === '2 updates · not counted'", timeout=5)
        long_ = self.correct(self.long, key + 'long')
        c.wait_for(f"{LANES}.filter(l => l === 'Explore').length === 2", timeout=10)
        c.wait_for(f"{COORD}.querySelector('.tg-coord-note').textContent === '1 update · not counted'", timeout=5)
        # Two overlapping rows, each with its own time; the panel looks as before.
        text = c.eval(f"{DIALOG}.textContent")
        self.assertIn('8m 34s', text)
        self.assertIn('3m 27s', text)
        self.assert_silent(c, toasts)
        self.assertTrue(c.eval(f"{COORD}.classList.contains('is-open') && document.activeElement?.classList.contains('tg-coord-toggle')"))
        # The corrected bar keeps its original provenance.
        idx = c.eval(LANES).index('Explore')
        c.eval(f"document.querySelector('#th-gantt g.tg-bar[data-lane=\"{idx}\"]').dispatchEvent(new MouseEvent('mouseenter'))")
        time.sleep(0.25)
        tip = c.eval("[...document.querySelectorAll('#th-gantt .tg-tooltip text')].map(t => t.textContent).join(' | ')")
        self.assertIn('From activity', tip)
        self.assertNotIn('orrect', tip)
        c.eval("document.querySelectorAll('#th-gantt g.tg-bar').forEach(b => b.dispatchEvent(new MouseEvent('mouseleave')))")
        self.shot(c, f'corrected_1440_{theme}')
        # Reversals restore the computed layout, just as quietly.
        self.reverse(short, key + 'undo-short')
        self.reverse(long_, key + 'undo-long')
        c.wait_for(f"!{LANES}.includes('Explore')", timeout=10)
        c.wait_for(f"{COORD}.querySelector('.tg-coord-note').textContent === '3 updates · not counted'", timeout=5)
        self.assert_silent(c, toasts)
        self.assertTrue(c.eval(f"{COORD}.classList.contains('is-open') && document.activeElement?.classList.contains('tg-coord-toggle')"))
        self.assertEqual([e for e in c.console_problems() if not board_e2e.expected_login_401(e)], [])

  def test_the_phone_coordination_row_keeps_show_inside_before_and_after_a_correction(self):
    for theme in ('light', 'dark'):
      with self.subTest(theme=theme):
        c = self.page(390, 844, theme)
        self.assertEqual(self.show_toggle_inside(c), {'inside': True, 'oneLine': True, 'fits': True})
        self.shot(c, f'baseline_390_{theme}')
        row = self.correct(self.short, f'phone-{theme}')
        c.wait_for(f"{LANES}.includes('Explore')", timeout=10)
        self.assertEqual(self.show_toggle_inside(c), {'inside': True, 'oneLine': True, 'fits': True})
        self.assertEqual(self.coord_note(c), '2 updates · not counted')
        self.shot(c, f'corrected_390_{theme}')
        self.reverse(row, f'phone-undo-{theme}')
        c.wait_for(f"!{LANES}.includes('Explore')", timeout=10)

  def test_a_guest_timeline_refreshes_with_no_correction_details(self):
    tid = self.task['id']
    inv = self.owner.call('POST', '/api/v1/admin/guests/invites', {'label': 'Swipe guest', 'task_ids': [tid]})
    Http(self.board.base).call('POST', '/api/v1/auth/guest/signup', {'code': inv['code'], 'username': 'tl271guest', 'password': PASSWORD, 'remember': True})
    guest_proxy = QAProxy(self.board, browser_auth=True)
    self.addCleanup(guest_proxy.close)
    g = self.guest_browser(guest_proxy.base, 1440, 900, 'light', '/guest')
    self.board_signin(g, 'tl271guest', PASSWORD, guest=True)
    g.eval(f"openProjectTab(projectById({self.proj['id']}))")
    g.wait_for(f"currentTab() === 'projects' && !!document.querySelector('.task[data-task-id=\"{tid}\"] [data-act=\"history\"]')", timeout=8)
    self.board_click(g, f'.task[data-task-id="{tid}"] [data-act="history"]')
    g.wait_for(f"{DIALOG}.open && !document.querySelector('[data-th-view=\"timeline\"]').hidden && !TH.loading", timeout=10)
    self.board_click(g, '[data-th-view="timeline"]')               # few bars: the dialog opens on Log
    g.wait_for(f"!!{COORD} && !!document.querySelector('#th-gantt .tg-bar')", timeout=10)
    self.assertNotIn('Explore', g.eval(LANES))
    toasts = self.toasts(g)
    self.correct(self.short, 'guest-short')
    g.wait_for(f"{LANES}.includes('Explore')", timeout=10)
    self.assert_silent(g, toasts)
    # The guest's own payload carries the neutral marker only.
    data = json.loads(g.eval(f"fetch('/api/v1/tasks/{tid}/timeline', {{credentials: 'same-origin'}}).then(r => r.text())"))
    raw = json.dumps(data)
    self.assertNotIn('SECRET-REASON', raw)
    self.assertNotIn('"corrections"', raw)
    marks = [sp['correction'] for ln in data['gantt']['lanes'] for sp in ln['spans'] if sp.get('correction')]
    self.assertEqual(marks, [{'corrected': True}])
    self.assertEqual([e for e in g.console_problems() if not board_e2e.expected_login_401(e)], [])


if __name__ == '__main__':
  unittest.main()
