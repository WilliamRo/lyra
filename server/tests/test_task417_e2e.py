"""Task #417: Guest grant row horizontal compact layout, right-aligned count badge,
explicit `Wake:` option prefix, and responsive narrow/phone stacking with >= 44px touch targets.
"""

import json
import os
from pathlib import Path
import sys
import time
import unittest

TESTS = Path(__file__).resolve().parent
for path in (TESTS.parent, TESTS, TESTS / 'js'):
  if str(path) not in sys.path:
    sys.path.insert(0, str(path))

import test_board_e2e as board  # noqa: E402
from cdp import Chrome  # noqa: E402

SHOT_DIR = os.environ.get('TASK417_SHOT_DIR')


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task417E2E(unittest.TestCase):
  click = board.WiredBoardTests.board_click

  def setUp(self):
    home = self.home = board.SeededBoard()
    self.addCleanup(home.close)
    home.seed()
    self.people = home.seed_guests()['people']
    self.proxy = board.QAProxy(home)
    self.addCleanup(self.proxy.close)
    self.owner = home.owner
    projects = self.owner.call('GET', '/api/v1/projects')['projects']
    self.project = next(p for p in projects if p['id'] == home.project_id)
    # Give the seeded project a second unchecked sibling project so we can compare badge alignment across rows.
    self.other_project = next(p for p in projects if p['id'] != home.project_id)

  def page(self, width=1440, height=900, theme='light', coarse=False, dpr=1):
    c = Chrome().open_page(width, height, mobile=(width < 640 or coarse), dpr=dpr)
    self.addCleanup(c.close)
    c.send('Emulation.setEmulatedMedia', {'features': [{'name': 'prefers-color-scheme', 'value': theme}]})
    board.qa_shots._start(c, self.proxy.base)
    return c

  def gid(self, handle='alice'):
    return self.people[handle][1]['principal_id']

  def guests_tab(self, c):
    c.eval("setTab('guests'); true")
    c.wait_for("!!document.querySelector('#guest-admin-content .guest-invite-toggle')", timeout=10)

  def open_alice_access(self, c):
    sel = f'#guest-admin-content .guest-card[data-guest-id="{self.gid()}"]'
    c.wait_for(f"!!document.querySelector('{sel} .guest-row-toggle')", timeout=10)
    if c.eval(f"document.querySelector('{sel} .guest-row-toggle').getAttribute('aria-expanded')") != 'true':
      self.click(c, f'{sel} .guest-row-toggle')
    c.wait_for(f"!!document.querySelector('{sel} .guest-edit')", timeout=10)
    self.click(c, f'{sel} .guest-edit')
    ed = f'{sel} .guest-access-editor'
    c.wait_for(f"!!document.querySelector({json.dumps(ed + ' .grant-picker')})", timeout=8)
    return sel, ed

  def first_task(self, project_id):
    p = next(x for x in self.owner.call('GET', '/api/v1/projects')['projects'] if x['id'] == project_id)
    tasks = p.get('tasks') or self.owner.call('GET', f'/api/v1/projects/{project_id}/tasks').get('tasks') or []
    return tasks[0]['id']

  def set_select(self, c, sel, value):
    c.eval(f"(() => {{ const s = document.querySelector({json.dumps(sel)}), t = s.closest('.lyra-select')?.querySelector('.select-trigger');"
           f" (t || s).focus(); s.value = {json.dumps(value)}; s.dispatchEvent(new Event('change', {{ bubbles: true }})); return true; }})()")

  def direct_task(self):
    detail = self.owner.call('GET', f'/api/v1/admin/guests/{self.gid()}')
    return next(t for t in detail['task_grants'] if t['grant_mode'] != 'inherit_restriction')

  def seed_three_digit_task(self):
    pid = self.project['id']
    now = time.time()
    with self.home.app.db.tx() as conn:
      cur_max = conn.execute('SELECT COALESCE(MAX(id), 0) FROM tasks').fetchone()[0]
      sentinel_id = max(416, cur_max + 1)
      conn.execute(
        'INSERT INTO tasks (id, project_id, title, status, priority, version, created_at, updated_at) '
        'VALUES (?, ?, ?, ?, ?, 1, ?, ?)',
        (sentinel_id, pid, 'temp-seq-seed', 'open', 0, now, now),
      )
    task = self.owner.call('POST', f'/api/v1/projects/{pid}/tasks', {
      'title': 'Verify guest grant layout readability',
      'status': 'in_progress',
      'priority': 0,
      'assignee_ids': [self.home.ids['gem']],
    })['task']
    with self.home.app.db.tx() as conn:
      conn.execute('DELETE FROM tasks WHERE id = ?', (sentinel_id,))
    self.assertGreaterEqual(task['id'], 100)
    self.assertLessEqual(task['id'], 999)
    return task

  def shot(self, c, name):
    if SHOT_DIR:
      os.makedirs(SHOT_DIR, exist_ok=True)
      c.screenshot(os.path.join(SHOT_DIR, name))

  def clean(self, c):
    self.assertEqual(c.console_problems(), [])

  def test_desktop_horizontal_layout_prefix_alignment_and_listed_agents(self):
    pid = self.project['id']
    oid = self.other_project['id']
    tid = self.first_task(pid)
    direct = self.direct_task()

    for width, height, theme in ((1440, 900, 'light'), (1440, 900, 'dark'), (1280, 800, 'light')):
      with self.subTest(width=width, theme=theme):
        c = self.page(width, height, theme)
        self.guests_tab(c)
        _sel, ed = self.open_alice_access(c)
        prow = f'{ed} tr.grant-project-row[data-project-id="{pid}"]'
        orow = f'{ed} tr.grant-project-row[data-project-id="{oid}"]'
        c.wait_for(f"!!document.querySelector({json.dumps(prow + ' .grant-wake-select')})", timeout=8)
        c.wait_for(f"!!document.querySelector({json.dumps(orow + ' .grant-badge')})", timeout=8)

        # Wake prefix & values on project select.
        p_opts = c.eval(f"[...document.querySelector({json.dumps(prow + ' .grant-wake-select')}).options].map((o) => [o.value, o.textContent])")
        self.assertEqual(p_opts, [
          ['all', 'Wake: All agents'],
          ['listed', 'Wake: Listed agents'],
          ['none', 'Wake: No agents'],
        ])
        # Trigger text reflects the prefix.
        self.assertEqual(
          c.eval(f"document.querySelector({json.dumps(prow + ' .grant-wake .select-label')}).textContent"),
          'Wake: All agents',
        )

        # Horizontal row geometry + compact height + right-edge badge alignment vs unchecked sibling row.
        geom = c.eval(f"""(() => {{
          const pr = document.querySelector({json.dumps(prow)});
          const or = document.querySelector({json.dumps(orow)});
          const wake = pr.querySelector('.grant-wake .select-trigger') || pr.querySelector('.grant-wake-select');
          const edit = pr.querySelector('.grant-edit-check');
          const pBadge = pr.querySelector('.grant-badge');
          const oBadge = or.querySelector('.grant-badge');
          const mid = (el) => {{ const r = el.getBoundingClientRect(); return r.top + r.height / 2; }};
          const wr = wake.getBoundingClientRect(), er = edit.getBoundingClientRect(), pbr = pBadge.getBoundingClientRect(), obr = oBadge.getBoundingClientRect();
          const wrap = document.querySelector({json.dumps(ed + ' .grant-table-wrap')});
          return {{
            pH: Math.round(pr.getBoundingClientRect().height),
            oH: Math.round(or.getBoundingClientRect().height),
            wakeH: Math.round(wr.height),
            editH: Math.round(er.height),
            wakeRight: wr.right, editLeft: er.left, editRight: er.right, badgeLeft: pbr.left,
            midDiffWE: Math.abs(mid(wake) - mid(edit)),
            midDiffEB: Math.abs(mid(edit) - mid(pBadge)),
            badgeRightDelta: Math.abs(pbr.right - obr.right),
            overflow: document.documentElement.scrollWidth > innerWidth + 1,
            wrapOverflow: wrap.scrollWidth > wrap.clientWidth + 1,
          }};
        }})()""")
        self.assertLessEqual(geom['pH'], 52, geom)
        self.assertLessEqual(abs(geom['pH'] - geom['oH']), 8, geom)
        self.assertLessEqual(geom['wakeH'], 32, geom)
        self.assertLessEqual(geom['editH'], 32, geom)
        self.assertLessEqual(geom['wakeRight'], geom['editLeft'] + 0.5, geom)
        self.assertLessEqual(geom['editRight'], geom['badgeLeft'] + 0.5, geom)
        self.assertLessEqual(geom['midDiffWE'], 6, geom)
        self.assertLessEqual(geom['midDiffEB'], 6, geom)
        self.assertLessEqual(geom['badgeRightDelta'], 1.5, geom)
        self.assertFalse(geom['overflow'] or geom['wrapOverflow'], geom)

        # Toggle unchecked sibling project on/off and verify zero badge horizontal shift.
        before_badge_right = c.eval(f"document.querySelector({json.dumps(orow + ' .grant-badge')}).getBoundingClientRect().right")
        c.eval(f"document.querySelector({json.dumps(orow + ' input[type=checkbox]')}).click(); true")
        c.wait_for(f"!!document.querySelector({json.dumps(orow + ' .grant-wake-select')})", timeout=5)
        after_badge_right = c.eval(f"document.querySelector({json.dumps(orow + ' .grant-badge')}).getBoundingClientRect().right")
        self.assertLessEqual(abs(after_badge_right - before_badge_right), 1.5)
        c.eval(f"document.querySelector({json.dumps(orow + ' input[type=checkbox]')}).click(); true")
        c.wait_for(f"!document.querySelector({json.dumps(orow + ' .grant-wake-select')})", timeout=5)

        # Expand covered project task row + check Wake: prefix on covered task and direct task.
        c.eval(f"document.querySelector({json.dumps(prow + ' .grant-toggle')}).click(); true")
        trow = f'{ed} tr.grant-task-row[data-task-id="{tid}"]'
        c.wait_for(f"!!document.querySelector({json.dumps(trow + ' .grant-wake-select')})", timeout=5)
        ct_opts = c.eval(f"[...document.querySelector({json.dumps(trow + ' .grant-wake-select')}).options].map((o) => [o.value, o.textContent])")
        self.assertEqual(ct_opts, [
          ['inherit', 'Wake: As project'],
          ['listed', 'Wake: Listed agents'],
          ['none', 'Wake: No agents'],
        ])
        if direct['project_id'] != pid:
          c.eval(f"document.querySelector({json.dumps(orow + ' .grant-toggle')}).click(); true")
        drow = f'{ed} tr.grant-task-row[data-task-id="{direct["task_id"]}"]'
        c.wait_for(f"!!document.querySelector({json.dumps(drow + ' .grant-wake-select')})", timeout=5)
        dt_opts = c.eval(f"[...document.querySelector({json.dumps(drow + ' .grant-wake-select')}).options].map((o) => [o.value, o.textContent])")
        self.assertEqual(dt_opts, [
          ['all', 'Wake: All agents'],
          ['listed', 'Wake: Listed agents'],
          ['none', 'Wake: No agents'],
        ])
        if width == 1440 and theme == 'light':
          self.shot(c, 'task417_desktop_light.png')
        if width == 1440 and theme == 'dark':
          self.shot(c, 'task417_desktop_dark.png')

        # Expand Listed agents <details> and ensure zero clipping or horizontal overflow.
        self.set_select(c, prow + ' .grant-wake-select', 'listed')
        c.wait_for(f"!!document.querySelector({json.dumps(prow + ' details.grant-agents[open]')})", timeout=5)
        listed_info = c.eval(f"""(() => {{
          const pr = document.querySelector({json.dumps(prow)});
          const det = pr.querySelector('details.grant-agents');
          const wrap = document.querySelector({json.dumps(ed + ' .grant-table-wrap')});
          const mid = (el) => {{ const r = el.getBoundingClientRect(); return r.top + r.height / 2; }};
          const pName = pr.querySelector('.grant-project-name');
          const wake = pr.querySelector('.grant-wake .select-trigger') || pr.querySelector('.grant-wake-select');
          const dr = det.getBoundingClientRect(), wr = wrap.getBoundingClientRect();
          return {{
            detOpen: det.open,
            detInside: dr.right <= wr.right + 1 && dr.left >= wr.left - 1,
            wrapOverflow: wrap.scrollWidth > wrap.clientWidth + 1,
            topAlignDiff: Math.abs(mid(pName) - mid(wake)),
          }};
        }})()""")
        self.assertTrue(listed_info['detOpen'] and listed_info['detInside'], listed_info)
        self.assertFalse(listed_info['wrapOverflow'], listed_info)
        self.assertLessEqual(listed_info['topAlignDiff'], 6, listed_info)
        if width == 1440 and theme == 'light':
          self.shot(c, 'task417_desktop_listed.png')
        self.clean(c)

  def test_narrow_phone_and_tablet_wrap_cleanly_with_44px_targets(self):
    pid = self.project['id']
    tid = self.first_task(pid)

    # Narrow desktop container at 1024x768 (sidebars leave ~326px for .grant-table-wrap) stacks cleanly with zero overflow.
    c1024 = self.page(1024, 768, 'light')
    self.guests_tab(c1024)
    _sel, ed1024 = self.open_alice_access(c1024)
    prow1024 = f'{ed1024} tr.grant-project-row[data-project-id="{pid}"]'
    c1024.wait_for(f"!!document.querySelector({json.dumps(prow1024 + ' .grant-wake-select')})", timeout=8)
    info1024 = c1024.eval(f"""(() => {{
      const pr = document.querySelector({json.dumps(prow1024)});
      const wrap = document.querySelector({json.dumps(ed1024 + ' .grant-table-wrap')});
      const pName = pr.querySelector('.grant-project-check').getBoundingClientRect();
      const pMeta = pr.querySelector('.grant-meta').getBoundingClientRect();
      return {{
        wrapW: wrap.clientWidth,
        stacked: pMeta.top >= pName.bottom - 2,
        pageOverflow: document.documentElement.scrollWidth > innerWidth + 1,
        wrapOverflow: wrap.scrollWidth > wrap.clientWidth + 1,
      }};
    }})()""")
    if info1024['wrapW'] <= 520:
      self.assertTrue(info1024['stacked'], info1024)
    self.assertFalse(info1024['pageOverflow'] or info1024['wrapOverflow'], info1024)
    self.clean(c1024)

    for width, height, theme in ((390, 844, 'dark'), (320, 640, 'light'), (768, 1024, 'light')):
      with self.subTest(width=width, theme=theme):
        c = self.page(width, height, theme)
        self.guests_tab(c)
        _sel, ed = self.open_alice_access(c)
        prow = f'{ed} tr.grant-project-row[data-project-id="{pid}"]'
        c.wait_for(f"!!document.querySelector({json.dumps(prow + ' .grant-wake-select')})", timeout=8)
        c.eval(f"document.querySelector({json.dumps(prow + ' .grant-toggle')}).click(); true")
        trow = f'{ed} tr.grant-task-row[data-task-id="{tid}"]'
        c.wait_for(f"!!document.querySelector({json.dumps(trow + ' .grant-wake-select')})", timeout=5)
        info = c.eval(f"""(() => {{
          const pr = document.querySelector({json.dumps(prow)});
          const tr = document.querySelector({json.dumps(trow)});
          const edEl = document.querySelector({json.dumps(ed)});
          const wrap = edEl.querySelector('.grant-table-wrap');
          const h = (s) => {{ const n = document.querySelector(s); const t = n.closest('.lyra-select')?.querySelector('.select-trigger') || n;
            return Math.round(t.getBoundingClientRect().height); }};
          const pName = pr.querySelector('.grant-project-check').getBoundingClientRect();
          const pMeta = pr.querySelector('.grant-meta').getBoundingClientRect();
          return {{
            stacked: pMeta.top >= pName.bottom - 2,
            wakeH: h({json.dumps(prow + ' .grant-wake-select')}),
            editCheckH: h({json.dumps(prow + ' .grant-edit-check')}),
            projCheckH: h({json.dumps(prow + ' label.grant-check')}),
            taskCheckH: h({json.dumps(trow + ' label.grant-check')}),
            taskWakeH: h({json.dumps(trow + ' .grant-wake-select')}),
            taskEditH: h({json.dumps(trow + ' .grant-edit-select')}),
            pageOverflow: document.documentElement.scrollWidth > innerWidth + 1,
            edOverflow: edEl.scrollWidth > edEl.clientWidth + 1,
            wrapOverflow: wrap.scrollWidth > wrap.clientWidth + 1,
          }};
        }})()""")
        if width < 640:
          self.assertTrue(info['stacked'], info)
        self.assertGreaterEqual(info['wakeH'], 44, info)
        self.assertGreaterEqual(info['editCheckH'], 44, info)
        self.assertGreaterEqual(info['projCheckH'], 44, info)
        self.assertGreaterEqual(info['taskCheckH'], 44, info)
        self.assertGreaterEqual(info['taskWakeH'], 44, info)
        self.assertGreaterEqual(info['taskEditH'], 44, info)
        self.assertFalse(info['pageOverflow'] or info['edOverflow'] or info['wrapOverflow'], info)
        # Expand Listed agents and verify >= 44px summary target, full label visibility, and zero overflow.
        self.set_select(c, prow + ' .grant-wake-select', 'listed')
        c.wait_for(f"!!document.querySelector({json.dumps(prow + ' .grant-agents-sum')})", timeout=5)
        listed_check = c.eval(f"""(() => {{
          const pr = document.querySelector({json.dumps(prow)});
          const edEl = document.querySelector({json.dumps(ed)});
          const wrap = edEl.querySelector('.grant-table-wrap');
          const lbl = pr.querySelector('.grant-wake .select-label');
          const sum = pr.querySelector('.grant-agents-sum');
          return {{
            wrapW: wrap.clientWidth,
            labelText: lbl ? lbl.textContent : '',
            labelScrollW: lbl ? lbl.scrollWidth : 0,
            labelClientW: lbl ? lbl.clientWidth : 0,
            sumH: Math.round(sum.getBoundingClientRect().height),
            pageOverflow: document.documentElement.scrollWidth > innerWidth + 1,
            edOverflow: edEl.scrollWidth > edEl.clientWidth + 1,
            wrapOverflow: wrap.scrollWidth > wrap.clientWidth + 1,
          }};
        }})()""")
        self.assertEqual(listed_check['labelText'], 'Wake: Listed agents', listed_check)
        if width in (320, 390):
          self.assertLessEqual(listed_check['labelScrollW'], listed_check['labelClientW'] + 0.5, listed_check)
        self.assertGreaterEqual(listed_check['sumH'], 44, listed_check)
        self.assertFalse(listed_check['pageOverflow'] or listed_check['edOverflow'] or listed_check['wrapOverflow'], listed_check)
        if width == 390:
          self.shot(c, 'task417_phone_390_dark.png')
        if width == 320:
          self.shot(c, 'task417_r2_320_listed.png')
        self.clean(c)

  def test_covered_3digit_in_progress_task_title_readable_across_breakpoints(self):
    pid = self.project['id']
    task3 = self.seed_three_digit_task()
    tid = task3['id']

    cases = (
      (1230, 800, False, 1, 'task417_r2_1230_desktop.png'),
      (640, 900, True, 2, 'task417_r2_640_touch_task.png'),
      (680, 900, True, 2, None),
      (720, 900, True, 2, None),
    )
    for width, height, coarse, dpr, shot_name in cases:
      with self.subTest(width=width, coarse=coarse, dpr=dpr):
        c = self.page(width, height, 'light', coarse=coarse, dpr=dpr)
        self.guests_tab(c)
        _sel, ed = self.open_alice_access(c)
        prow = f'{ed} tr.grant-project-row[data-project-id="{pid}"]'
        c.wait_for(f"!!document.querySelector({json.dumps(prow + ' .grant-toggle')})", timeout=8)
        c.eval(f"document.querySelector({json.dumps(prow + ' .grant-toggle')}).click(); true")
        trow = f'{ed} tr.grant-task-row[data-task-id="{tid}"]'
        c.wait_for(f"!!document.querySelector({json.dumps(trow + ' .grant-wake-select')})", timeout=8)
        info = c.eval(f"""(() => {{
          const pr = document.querySelector({json.dumps(prow)});
          const tr = document.querySelector({json.dumps(trow)});
          const edEl = document.querySelector({json.dumps(ed)});
          const wrap = edEl.querySelector('.grant-table-wrap');
          const title = tr.querySelector('.grant-task-title');
          const tCheck = tr.querySelector('label.grant-check');
          const pCheck = pr.querySelector('label.grant-check');
          const h = (s) => {{ const n = tr.querySelector(s) || pr.querySelector(s);
            const t = n.closest('.lyra-select')?.querySelector('.select-trigger') || n;
            return Math.round(t.getBoundingClientRect().height); }};
          return {{
            wrapW: wrap.clientWidth,
            titleW: Math.round(title.getBoundingClientRect().width),
            rowH: Math.round(tr.getBoundingClientRect().height),
            statusText: (tr.querySelector('.grant-status') || {{}}).textContent || '',
            idText: (tr.querySelector('.grant-task-id') || {{}}).textContent || '',
            wakeH: h('.grant-wake-select'),
            editH: h('.grant-edit-select'),
            editCheckH: h('.grant-edit-check'),
            projCheckH: Math.round(pCheck.getBoundingClientRect().height),
            taskCheckH: Math.round(tCheck.getBoundingClientRect().height),
            pageOverflow: document.documentElement.scrollWidth > innerWidth + 1,
            edOverflow: edEl.scrollWidth > edEl.clientWidth + 1,
            wrapOverflow: wrap.scrollWidth > wrap.clientWidth + 1,
          }};
        }})()""")
        self.assertGreaterEqual(info['titleW'], 120, info)
        self.assertIn(str(tid), info['idText'], info)
        self.assertEqual(info['statusText'], 'In progress', info)
        self.assertFalse(info['pageOverflow'] or info['edOverflow'] or info['wrapOverflow'], info)
        if coarse:
          self.assertGreaterEqual(info['wakeH'], 44, info)
          self.assertGreaterEqual(info['editH'], 44, info)
          self.assertGreaterEqual(info['editCheckH'], 44, info)
          self.assertGreaterEqual(info['projCheckH'], 44, info)
          self.assertGreaterEqual(info['taskCheckH'], 44, info)
        if shot_name:
          c.eval(f"document.querySelector({json.dumps(trow)}).scrollIntoView({{block: 'center'}}); true")
          self.shot(c, shot_name)
        self.clean(c)

    # Confirm 1280px and 1440px fine desktop stay compact (single-row height) with the 3-digit In progress task.
    for width, height in ((1280, 800), (1440, 900)):
      with self.subTest(width=width, compact=True):
        c = self.page(width, height, 'light', coarse=False, dpr=1)
        self.guests_tab(c)
        _sel, ed = self.open_alice_access(c)
        prow = f'{ed} tr.grant-project-row[data-project-id="{pid}"]'
        c.wait_for(f"!!document.querySelector({json.dumps(prow + ' .grant-toggle')})", timeout=8)
        c.eval(f"document.querySelector({json.dumps(prow + ' .grant-toggle')}).click(); true")
        trow = f'{ed} tr.grant-task-row[data-task-id="{tid}"]'
        c.wait_for(f"!!document.querySelector({json.dumps(trow + ' .grant-wake-select')})", timeout=8)
        info = c.eval(f"""(() => {{
          const pr = document.querySelector({json.dumps(prow)});
          const tr = document.querySelector({json.dumps(trow)});
          const wrap = document.querySelector({json.dumps(ed + ' .grant-table-wrap')});
          return {{
            wrapW: wrap.clientWidth,
            pH: Math.round(pr.getBoundingClientRect().height),
            tH: Math.round(tr.getBoundingClientRect().height),
            titleW: Math.round(tr.querySelector('.grant-task-title').getBoundingClientRect().width),
            wrapOverflow: wrap.scrollWidth > wrap.clientWidth + 1,
          }};
        }})()""")
        self.assertLessEqual(info['pH'], 52, info)
        self.assertLessEqual(info['tH'], 52, info)
        self.assertFalse(info['wrapOverflow'], info)
        self.clean(c)

  def test_touch_tap_near_label_bottom_toggles_grant_without_opening_wake(self):
    pid = self.project['id']
    oid = self.other_project['id']
    direct = self.direct_task()
    dtid = direct['task_id']
    dpid = direct['project_id']

    for width, height in ((390, 844), (640, 900)):
      with self.subTest(width=width, height=height):
        c = self.page(width, height, 'light', coarse=True, dpr=2)
        self.guests_tab(c)
        _sel, ed = self.open_alice_access(c)
        prow = f'{ed} tr.grant-project-row[data-project-id="{pid}"]'
        c.wait_for(f"!!document.querySelector({json.dumps(prow + ' .grant-wake-select')})", timeout=8)
        d_parent = f'{ed} tr.grant-project-row[data-project-id="{dpid}"]'
        if dpid != pid:
          c.wait_for(f"!!document.querySelector({json.dumps(d_parent + ' .grant-toggle')})", timeout=8)
        c.eval(f"document.querySelector({json.dumps(d_parent + ' .grant-toggle')}).click(); true")
        drow = f'{ed} tr.grant-task-row[data-task-id="{dtid}"]'
        c.wait_for(f"!!document.querySelector({json.dumps(drow + ' .grant-wake-select')})", timeout=8)

        if width == 390:
          c.eval(f"document.querySelector({json.dumps(prow)}).scrollIntoView({{block: 'center'}}); true")
          self.shot(c, 'task417_r3_390_touch.png')

        # Test direct task first (while project row stays checked/stacked), then selected project row.
        for label_kind, row_sel in (('direct_task', drow), ('project', prow)):
          with self.subTest(row=label_kind):
            info = c.eval(f"""(() => {{
              const row = document.querySelector({json.dumps(row_sel)});
              row.scrollIntoView({{ block: 'center' }});
              const lab = row.querySelector('label.grant-check');
              const cb = lab.querySelector('input[type=checkbox]');
              const meta = row.querySelector('.grant-meta');
              const sel = row.querySelector('.grant-wake-select');
              const trig = row.querySelector('.grant-wake .select-trigger');
              const lr = lab.getBoundingClientRect(), cr = cb.getBoundingClientRect(), mr = meta.getBoundingClientRect();
              const sr = sel ? sel.getBoundingClientRect() : null;
              window.__wakeHit = [];
              const onEv = (ev) => window.__wakeHit.push(ev.type + ':' + ev.target.tagName);
              for (const ev of ['focus', 'mousedown', 'pointerdown', 'touchstart', 'click']) {{
                if (sel) sel.addEventListener(ev, onEv, true);
                if (trig) trig.addEventListener(ev, onEv, true);
              }}
              return {{
                checked: cb.checked,
                disabled: cb.disabled,
                labelH: lr.height,
                labelBottom: lr.bottom,
                metaTop: mr.top,
                gap: mr.top - lr.bottom,
                wakeTop: sr ? sr.top : null,
                x: cr.left + cr.width / 2,
                y: lr.top + lr.height / 2 + 18,
                vh: innerHeight,
              }};
            }})()""")
            self.assertTrue(info['checked'] and not info['disabled'], info)
            self.assertGreaterEqual(info['labelH'], 44, info)
            self.assertGreaterEqual(info['gap'], 7.5, info)
            self.assertGreater(info['y'], 0, info)
            self.assertLess(info['y'], info['labelBottom'], info)
            self.assertLess(info['y'], info['vh'], info)

            c.tap(info['x'], info['y'])
            c.wait_for(
              f"(() => {{ const r = document.querySelector({json.dumps(row_sel)});"
              f" const cb = r && r.querySelector('label.grant-check input[type=checkbox]');"
              f" return !!cb && cb.checked === false; }})()",
              timeout=5,
            )
            after = c.eval(f"""(() => {{
              const row = document.querySelector({json.dumps(row_sel)});
              const trig = row && row.querySelector('.grant-wake .select-trigger');
              return {{
                wakeHit: window.__wakeHit || [],
                menuOpen: !!document.querySelector('.select-menu'),
                expanded: trig ? trig.getAttribute('aria-expanded') : null,
              }};
            }})()""")
            self.assertEqual(after['wakeHit'], [], (info, after))
            self.assertFalse(after['menuOpen'], (info, after))
            self.assertNotEqual(after['expanded'], 'true', (info, after))
        self.clean(c)


if __name__ == '__main__':
  unittest.main()
