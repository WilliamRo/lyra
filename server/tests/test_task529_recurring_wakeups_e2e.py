"""Real Chromium coverage for the Owner's recurring wakeups view."""
import os
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_task480_wakeups_e2e as ui  # noqa: E402


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 for Chrome')
class RecurringWakeupsUI(unittest.TestCase):
  setUp = ui.Task480WakeupsE2E.setUp
  _open_owner = ui.Task480WakeupsE2E._open_owner
  _type_quick = ui.Task480WakeupsE2E._type_quick
  _problems = ui.Task480WakeupsE2E._problems

  def test_desktop(self):
    self.exercise(1440, 900)

  def test_phone(self):
    self.exercise(390, 844)

  def test_small_phone(self):
    self.exercise(320, 568)

  def exercise(self, width, height):
    b = self.board
    dev = b.agents['dario']
    data = dict(conversation_id=b.conv['dario'], kind='weekly', time_hhmm='09:30',
                weekdays=[1, 3, 5], timezone='Asia/Shanghai', note='NeverRenderThisNote')
    schedule = dev.call('POST', '/api/v1/wakeup-schedules', data)['schedule']
    sid = schedule['id']
    with b.app.db.tx() as db:
      now = b.app.now()
      def seed_run(offset):
        return db.execute("INSERT INTO agent_wakeups(principal_id,conversation_id,kind,due_at,created_at,dedupe_key,"
                          "state,schedule_id,scheduled_for,note) VALUES (?,?,'time',?,?,?,'armed',?,?,?)",
                          (dev.pid, data['conversation_id'], now + offset, now, f'sample-{offset}',
                           sid, now + offset, data['note'])).lastrowid

      armed, queued, raced = seed_run(3600), seed_run(-60), seed_run(-120)
      db.execute("INSERT INTO agent_wakeup_schedule_audit(schedule_id,target_principal_id,action,scheduled_for,"
                 "created_at) VALUES (?,?,'misfire_skip',?,?)", (sid, dev.pid, now - 86400, now))
    b.app._init_wakeups()
    self.assertTrue(b.app.sweep_wakeups())
    c = self._open_owner(width, height)
    self._type_quick(c, '/wakeups')
    c.wait_for("document.querySelector('#qs-list .qs-item .qs-kind')?.textContent === '/wakeups'")
    ui._click(c, '#qs-list .qs-item')
    c.wait_for("document.querySelector('#wakeups-dialog[open] .wk-plan') !== null")
    self.assertEqual(c.eval("document.querySelectorAll('#wakeups-dialog .wk-row').length"), 1)
    self.assertEqual(c.eval("document.querySelector('.wk-plan .wk-kind-tag').textContent"), 'Weekly · Mon, Wed, Fri 09:30')
    self.assertFalse(c.eval("!!document.querySelector('[data-wk-filter=time] .wk-filter-count')"))
    ui._click(c, '[data-wk-filter="time"]')
    c.wait_for("!!document.querySelector('#wakeups-dialog .wk-empty')")
    self.assertEqual(c.eval("document.querySelectorAll('#wakeups-dialog .wk-row').length"), 0)
    ui._click(c, '[data-wk-filter="recurring"]')

    def click(selector):
      c.eval(f"document.querySelector('{selector}').scrollIntoView({{block:'center',behavior:'instant'}})")
      ui._click(c, selector)

    click('[data-wk-act="history"]')
    c.wait_for("document.querySelectorAll('.wk-run').length === 4")
    for theme in ('light', 'dark'):
      ui._theme(c, theme)
      self.assertNotIn(data['note'], c.eval("$('wakeups-dialog').innerHTML"))
      self.assertIn('Skipped (misfire)', c.eval("document.querySelector('.wk-history').innerText"))
      metrics = c.eval("""(() => {
        const d = $('wakeups-dialog'), nodes = [d,document.documentElement,
          ...d.querySelectorAll('.wk-body,.wk-filters,.wk-row,.wk-history,.wk-row-actions')];
        const buttons = [...d.querySelectorAll('button')].filter(b=>b.offsetWidth);
        return { over: Math.max(...nodes.map(el=>el.scrollWidth-el.clientWidth)),
          small: buttons.filter(b=>b.offsetWidth<44 || b.offsetHeight<44).map(b=>b.className),
          faces: [...new Set(buttons.map(b=>getComputedStyle(b,'::before').height))] };
      })()""")
      self.assertEqual(metrics['over'], 0, (theme, metrics))
      if width < 640:
        self.assertEqual(metrics['small'], [], metrics)
        self.assertEqual(metrics['faces'], ['34px'], metrics)

    click(f'[data-wk-act="cancel-{queued}"]')
    c.wait_for("!!document.querySelector('#wk-cancel-dialog .wk-confirm-queued')")
    click('.wk-cancel-submit')
    c.wait_for(f"!document.querySelector('[data-wk-act=cancel-{queued}]')")
    plan = dev.call('GET', '/api/v1/wakeup-schedules')['schedules'][0]
    self.assertEqual((plan['status'], plan['next_due_at']), ('active', schedule['next_due_at']))
    runs = dev.call('GET', f'/api/v1/wakeup-schedules/{sid}/runs')['runs']
    self.assertEqual(next(r['outcome'] for r in runs if r['wakeup_id'] == queued), 'cancelled')

    # A claim after confirmation opens invalidates only that action and reloads the expanded history.
    click(f'[data-wk-act="cancel-{raced}"]')
    c.wait_for("!!document.querySelector('#wk-cancel-dialog .wk-confirm-queued')")
    claim = dev.call('POST', '/api/v1/deliveries/claim?wait=0&limit=5', {})
    self.assertTrue(claim['items'])
    click('.wk-cancel-submit')
    c.wait_for("document.querySelector('.wk-cancel-err')?.textContent.includes('already claimed')")
    self.assertTrue(c.eval("document.querySelector('.wk-cancel-submit').hidden"))
    ui._key(c, 'Escape', 'Escape', 27)
    c.wait_for("!document.querySelector('#wk-cancel-dialog[open]')")
    c.wait_for(f"!document.querySelector('[data-wk-act=cancel-{raced}]') && "
               "document.querySelector('.wk-history')?.innerText.includes('Woke ')")

    click(f'[data-wk-act="cancel-{armed}"]')
    c.wait_for("document.querySelector('#wk-cancel-title')?.textContent === 'Cancel run?'")
    click('.wk-cancel-submit')
    c.wait_for("document.querySelector('.wk-history')?.innerText.split('Cancelled (single run)').length === 3")
    self.assertTrue(c.eval("!!document.querySelector('[data-schedule-status=active]')"))
    click('[data-wk-act="pause"]')
    c.wait_for("!!document.querySelector('[data-schedule-status=paused]')")
    click('[data-wk-act="resume"]')
    c.wait_for("!!document.querySelector('[data-schedule-status=active]')")
    # Refresh from an independent client while expanded.
    dev.call('POST', '/api/v1/wakeup-schedules', dict(data, time_hhmm='11:00'))
    c.wait_for("document.querySelector('.wk-plan .wk-kind-tag')?.textContent.includes('11:00')")
    c.wait_for("document.querySelectorAll('.wk-run').length === 4")
    click('[data-wk-act="cancel"]')
    c.wait_for("document.querySelector('#wk-cancel-title')?.textContent === 'Cancel schedule?'")
    self.assertNotIn(data['note'], c.eval("$('wk-cancel-dialog').innerHTML"))
    self.assertEqual(c.eval("$('wk-cancel-dialog').scrollWidth - $('wk-cancel-dialog').clientWidth"), 0)
    click('.wk-cancel-submit')
    c.wait_for("!!document.querySelector('[data-schedule-status=cancelled]')")
    click('[data-wk-filter="all"]')
    c.wait_for("document.querySelector('#wakeups-dialog .wk-empty button')?.textContent === 'Show recurring history'")
    self.assertNotIn('No all wakeups', c.eval("$('wakeups-dialog').innerText"))
    self.assertNotIn('Show all wakeups', c.eval("$('wakeups-dialog').innerText"))
    self.assertFalse(c.eval("!!document.querySelector('[data-wk-filter=time] .wk-filter-count')"))
    click('.wk-empty button')
    c.wait_for("!!document.querySelector('[data-wk-filter=recurring].is-active') && "
               "!!document.querySelector('[data-schedule-status=cancelled]')")
    self.assertEqual(self._problems(c, allow_expected_cancel=True), [])
