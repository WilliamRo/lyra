"""Task #536. Exercise the Owner's Columns calendar against a temporary seeded board."""

from datetime import date, datetime, timedelta, timezone
import json
import os
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_task258_e2e as t258  # noqa: E402
import test_task526_mobile_header_bar_e2e as t526  # noqa: E402


PATH = '/api/v1/calendar/entries'
ROOT = 'dialog.calendar[open] > .cal'
NAME = '.cal-write input.name'
J = json.dumps


def node(selector):
  return f'document.querySelector({J(ROOT + " " + selector)})'


def block(eid):
  return f'.cal-b[data-id="{eid}"]'


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class CalendarChangesE2E(unittest.TestCase):
  setUpClass = classmethod(t526.Task526HeaderE2E.setUpClass.__func__)
  page = t526.Task526HeaderE2E.page
  loaded = t526.Task526HeaderE2E.loaded

  def setUp(self):
    t526.Task526HeaderE2E.setUp(self)
    # Both zones have a fixed offset for these dates. Avoid rolling into a new day mid-test.
    self.zone = 'UTC' if 1 <= datetime.now(timezone.utc).hour < 23 else 'Asia/Shanghai'
    self.window = '/api/v1/calendar?tz=' + self.zone
    self.today = date.fromisoformat(self.home.owner.call('GET', self.window)['today'])
    self.tomorrow = (self.today + timedelta(days=1)).isoformat()

  def day(self, offset):
    number = (self.today - date(1970, 1, 1)).days + offset
    return f'.cal-day[data-d="{number}"]'

  def board(self, phone=False):
    self.phone = phone
    c = self.page('phone' if phone else 'desk', theme='dark' if phone else 'light')
    c.send('Emulation.setTimezoneOverride', {'timezoneId': self.zone})
    c.wait_for('!!S.conn.up', timeout=10)
    c.eval('openCalendar(); true')
    c.wait_dialog_ready('dialog.calendar', '.cal-day.is-today .cal-head')
    self.assertTrue(c.eval(f"!!{node(self.day(0) + '.is-today')}"))
    return c

  def press(self, c, selector):
    # Hit-test the visible face. Hidden rail controls and covered buttons cannot pass.
    point = c.wait_for(f"""(() => {{
      const b = {node(selector)};
      if (!b || b.disabled || b.closest('[inert]')) return false;
      const r = b.getBoundingClientRect(), x = r.left + r.width/2, y = r.top + r.height/2;
      return r.width && r.height && b.contains(document.elementFromPoint(x, y)) && [x,y];
    }})()""", timeout=6, diagnose='[__errs, document.querySelector(".cal-toast")?.textContent]')
    if self.phone:
      c.tap(*point)
    else:
      c.click_in_place(ROOT + ' ' + selector)

  def type_text(self, c, selector, text):
    c.wait_for(f"!!{node(selector)} && !{node(selector)}.disabled", timeout=6)
    c.eval(f"{node(selector)}.focus(); {node(selector)}.select(); true")
    c.send('Input.insertText', {'text': text})
    self.assertEqual(c.eval(f"{node(selector)}.value"), text)

  def exact(self, c, day, start, end):
    self.press(c, '.cal-write .cal-when')
    for label, value in (('Day', day), ('From', start), ('To', end)):
      field = node(f'.cal-exact input[aria-label="{label}"]')
      c.wait_for(f'!!{field}', timeout=5)
      c.eval(f"{field}.value = {J(value)}; {field}.dispatchEvent(new Event('change', {{bubbles:true}})); true")
    self.assertEqual(c.eval(f"{node('.cal-draft .t')}.textContent"), f'{start}–{end}')

  def seed(self, **fields):
    data = dict(day_date=self.tomorrow, timezone=self.zone, title='Team meeting', scope='lyra',
                start_minute=660, end_minute=720)
    return self.home.owner.call('POST', PATH, dict(data, **fields))['entry']['id']

  def entry(self, eid):
    return self.home.owner.call('GET', f'{PATH}/{eid}')['entry']

  def history(self, eid):
    return [r['action'] for r in self.home.owner.call('GET', f'{PATH}/{eid}/history')['history']]

  def saved(self, c, title):
    return c.wait_for(f"""!{node(NAME)} && Array.from(document.querySelectorAll({J(ROOT + ' .cal-b')}))
        .find(b => b.querySelector('.x').textContent === {J(title)})?.dataset.id""", timeout=8,
        diagnose='[__errs, document.querySelector(".cal-toast")?.textContent]')

  def test_personal_default_and_exception_survive_exact_date_and_time_edit(self):
    c = self.board()
    self.press(c, self.day(1) + ' .cal-gap')
    self.assertTrue(c.eval(f"{node('.cal-write .cal-save')}.disabled"))
    self.assertEqual(c.eval(f"""{node('.cal-write [data-k=p]')}.getAttribute('aria-checked')"""), 'true')
    title = 'Review <b>literal</b>'
    self.type_text(c, NAME, title)
    self.exact(c, self.tomorrow, '10:05', '11:35')
    self.press(c, '.cal-write .cal-save')
    eid = self.saved(c, title)
    b = block(eid)
    self.assertFalse(c.eval(f"!!{node(b + ' .lk')} || !!{node(b + ' .x b')}"))
    first = self.entry(eid)
    self.assertEqual((first['scope'], first['locked'], first['start_minute'], first['end_minute']),
                     ('personal', 1, 605, 695))
    self.press(c, b)
    self.assertEqual(c.eval(f"{node('.cal-slip .lock button')}.textContent"), 'Unlock')
    self.press(c, '.cal-slip .lock button')
    c.wait_for(f"!!{node(b + ' .lk')}", timeout=6)
    self.assertEqual(self.entry(eid)['locked'], 0)
    if not c.eval(f"!!{node('.cal-slip')}"):
      self.press(c, b)
    self.press(c, '.cal-slip .edit')
    self.type_text(c, NAME, 'Edited')
    later = (self.today + timedelta(days=2)).isoformat()
    self.exact(c, later, '13:05', '13:55')
    self.press(c, '.cal-write .cal-save')
    self.assertEqual(self.saved(c, 'Edited'), eid)
    final = self.entry(eid)
    self.assertEqual((final['day_date'], final['start_minute'], final['end_minute'], final['timezone'],
                      final['scope'], final['locked']), (later, 785, 835, self.zone, 'personal', 0))
    self.assertTrue(c.eval(f"!!{node(self.day(2) + ' ' + b + ' .lk')}"))
    self.assertEqual(self.history(eid), ['create', 'unlock', 'move'])
    self.assertEqual(c.eval('__errs'), [])

  def test_lyra_lock_delete_and_undo_restore_the_same_entry(self):
    c = self.board()
    self.press(c, '.cal-new')
    self.type_text(c, NAME, 'Design session')
    self.press(c, '.cal-write [data-k=l]')
    self.exact(c, self.tomorrow, '14:10', '15:20')
    self.press(c, '.cal-save')
    eid = self.saved(c, 'Design session')
    b = block(eid)
    entry = self.entry(eid)
    self.assertEqual((entry['scope'], entry['locked']), ('lyra', 0))
    self.assertFalse(c.eval(f"!!{node(b + ' .lk')}"))
    self.press(c, b)
    self.assertEqual(c.eval(f"{node('.cal-slip .lock button')}.textContent"), 'Lock')
    self.press(c, '.cal-slip .lock button')
    c.wait_for(f"!!{node(b + ' .lk')}", timeout=6)
    self.assertEqual(self.entry(eid)['locked'], 1)
    if not c.eval(f"!!{node('.cal-slip')}"):
      self.press(c, b)
    self.press(c, '.cal-slip .edit')
    self.press(c, '.cal-write [aria-label=Delete]')
    c.wait_for(f"!{node(b)} && !!{node('.cal-toast button')}", timeout=6)
    self.assertEqual(self.entry(eid)['status'], 'cancelled')
    self.assertEqual(c.eval(f"{node('.cal-toast button')}.textContent"), 'Undo')
    self.press(c, '.cal-toast button')
    c.wait_for(f"!!{node(b + ' .lk')}", timeout=6)
    restored = self.entry(eid)
    self.assertEqual((restored['status'], restored['version'], restored['locked']), ('open', 4, 1))
    self.assertEqual(self.history(eid), ['create', 'lock', 'cancel', 'reopen'])
    self.assertEqual(c.eval('__errs'), [])

  def test_carried_errand_resolves_original_and_ime_creates_once_on_phone(self):
    prior = (self.today - timedelta(days=7)).isoformat()
    data = dict(kind='errand', day_date=prior, timezone=self.zone, title='Bring prints')
    eid = self.home.owner.call('POST', PATH, data)['entry']['id']
    c = self.board(phone=True)
    self.press(c, '.cal-day.is-today .cal-head')
    carry = f'.cal-panel .er1[data-id="{eid}"]'
    c.wait_for(f"!!{node(carry + ' + .er-open small')}", timeout=6)
    self.assertIn('since', c.eval(f"{node(carry + ' + .er-open small')}.textContent").lower())
    self.assertEqual(c.eval(f"{node(carry)}.getAttribute('aria-checked')"), 'false')
    self.press(c, carry)
    c.wait_for(f"!{node('.cal-day.is-today .cal-head .er')}", timeout=6)
    done = self.entry(eid)
    self.assertEqual((done['day_date'], done['status']), (prior, 'done'))
    self.assertEqual(self.history(eid), ['create', 'complete'])
    self.assertEqual(self.home.owner.call('GET', self.window)['errands_today'], [])
    self.assertEqual(c.eval(f"{node(carry)}.getAttribute('aria-checked')"), 'true')        # it stays for today, ticked
    field = '.cal-panel .add input'
    self.press(c, field)
    self.ime(c, field, '打印')
    t258._key(c, 'Enter', 'Enter', 13)
    row = '.cal-panel li:nth-last-child(2) .er1'
    c.wait_for(f"{node(row)}?.nextElementSibling.textContent.includes('打印')", timeout=6)
    errands = self.home.owner.call('GET', self.window)['errands_today']
    self.assertEqual([(r['title'], r['scope'], r['locked']) for r in errands], [('打印', 'personal', 1)])
    self.assertEqual(c.eval('__errs'), [])

  def ime(self, c, selector, text):
    c.wait_for(f"document.activeElement === {node(selector)}", timeout=5)
    before = c.eval("__net.filter(([p]) => p.startsWith('POST /api/v1/calendar/entries')).length")
    c.send('Input.imeSetComposition', {'text': 'da', 'selectionStart': 2, 'selectionEnd': 2})
    t258._key(c, 'Enter', 'Enter', 229)
    self.assertTrue(c.eval(f"""['ArrowDown', 'Enter', 'Escape'].every(key =>
      {node(selector)}?.dispatchEvent(new KeyboardEvent('keydown', {{
        key, bubbles:true, cancelable:true, isComposing:true
      }})))"""))
    self.assertTrue(c.eval(f"document.activeElement === {node(selector)}"))
    self.assertEqual(c.eval("__net.filter(([p]) => p.startsWith('POST /api/v1/calendar/entries')).length"), before)
    c.send('Input.insertText', {'text': text})
    self.assertEqual(c.eval(f"{node(selector)}.value"), text)

  def test_composing_in_event_writer_keeps_the_draft_and_slot(self):
    c = self.board()
    self.press(c, self.day(1) + ' .cal-gap')
    slot = c.eval(f"{node('.cal-when')}.textContent")
    self.ime(c, NAME, '讨论')
    self.assertEqual(c.eval(f"{node('.cal-when')}.textContent"), slot)
    t258._key(c, 'Enter', 'Enter', 13)
    eid = self.saved(c, '讨论')
    self.assertEqual(self.history(eid), ['create'])
    self.assertEqual(c.eval('__errs'), [])

  def test_stale_draft_survives_remote_change_until_explicit_review(self):
    eid = self.seed()
    c = self.board(phone=True)
    self.press(c, block(eid))
    self.press(c, '.cal-slip .edit')
    self.type_text(c, NAME, 'Unsent draft')
    self.home.agents['gem'].call('PATCH', f'{PATH}/{eid}',
                                 dict(expected_version=1, title='Remote change', reason='Correction'))
    # The active event is hidden while editing. A second remote write that becomes
    # visible proves the list already refreshed before we submit the stale version.
    other = self.seed(title='Follow-up', start_minute=780, end_minute=840)
    c.wait_for(f"!!{node(block(other))}", timeout=8)
    self.assertEqual(c.eval(f"{node(NAME)}.value"), 'Unsent draft')
    self.press(c, '.cal-save')
    latest = '[data-cal=latest]'
    c.wait_for(f"!!{node(latest)}", timeout=6)
    self.assertEqual(c.eval(f"{node(NAME)}.value"), 'Unsent draft')
    self.assertEqual(self.entry(eid)['title'], 'Remote change')
    writes = f"__net.filter(([p]) => p === 'PATCH {PATH}/{eid}').map(([,body]) => JSON.parse(body).expected_version)"
    self.assertEqual(c.eval(writes), [1])
    self.press(c, latest)
    c.wait_for(f"{node(NAME)}?.value === 'Remote change'", timeout=6)
    self.type_text(c, NAME, 'Reviewed')
    self.press(c, '.cal-save')
    self.assertEqual(self.saved(c, 'Reviewed'), str(eid))
    self.assertEqual(c.eval(writes), [1, 2])
    self.assertEqual(self.entry(eid)['version'], 3)
    self.assertEqual(c.eval('__errs'), [])

  def test_senator_move_is_live_and_put_back_restores_previous_slot(self):
    eid = self.seed()
    c = self.board()
    b = block(eid)
    c.wait_for(f"!!{node(b)}", timeout=6)
    self.home.agents['gem'].call('PATCH', f'{PATH}/{eid}', dict(
      action='move', expected_version=1, start_minute=735, end_minute=810, reason='Later train'))
    c.wait_for(f"!!{node(b + ' .by')}", timeout=8)
    self.assertEqual(c.eval(f"{node(b + ' .t')}.textContent"), '12:15–13:30')
    self.press(c, b)
    slip = c.eval(f"{node('.cal-slip')}.textContent")
    self.assertIn('Gem', slip)
    self.assertIn('11:00', slip)
    self.assertIn('Later train', slip)
    self.press(c, '.cal-slip .acts .back')
    c.wait_for(f"{node(b + ' .t')}?.textContent === '11:00–12:00' && !{node(b + ' .by')}", timeout=8)
    restored = self.entry(eid)
    self.assertEqual((restored['start_minute'], restored['end_minute'], restored['last_move_by']), (660, 720, None))
    self.assertEqual(self.history(eid), ['create', 'move', 'put_back'])
    self.assertEqual(c.eval('__errs'), [])

  def test_one_event_crossing_viewer_midnight_renders_on_both_dates(self):
    # Enter one 23:00–01:00 interval using the other zone's date and local hours.
    if self.zone == 'UTC':
      eid = self.seed(start_minute=420, end_minute=540, timezone='Asia/Shanghai')
    else:
      eid = self.seed(day_date=self.today.isoformat(), start_minute=900, end_minute=1020, timezone='UTC')
    c = self.board()
    before = self.entry(eid)
    for offset, label in ((0, '23:00–24:00'), (1, '00:00–01:00')):
      piece = node(self.day(offset) + ' ' + block(eid) + ' .t')
      c.wait_for(f"{piece}?.textContent === {J(label)}", timeout=6)
    self.press(c, self.day(1) + ' ' + block(eid))
    self.press(c, '.cal-slip .edit')
    self.type_text(c, NAME, 'Overnight')
    self.press(c, '.cal-save')
    self.assertEqual(self.saved(c, 'Overnight'), str(eid))
    after = self.entry(eid)
    for field in ('day_date', 'timezone', 'start_minute', 'end_minute', 'start_at', 'end_at'):
      self.assertEqual(after[field], before[field], field)
    self.assertEqual(self.history(eid), ['create', 'update'])
    # Edit from the second drawing. The other end must not be truncated.
    self.press(c, self.day(1) + ' ' + block(eid))
    self.press(c, '.cal-slip .edit')
    self.assertIn(before['timezone'], c.eval(f"{node('.cal-zone')}.textContent"))
    self.press(c, '.cal-when')
    first = node('.cal-exact input[aria-label="From"]')
    last = node('.cal-exact input[aria-label="To"]')
    self.assertEqual(c.eval(f"{first}.value"), f"{before['start_minute']//60:02}:00")
    later = f"{before['end_minute']//60:02}:15"
    c.eval(f"{last}.value = {J(later)}; {last}.dispatchEvent(new Event('change')); true")
    self.press(c, '.cal-save')
    c.wait_for(f"!{node('.cal-write')} && {piece}?.textContent === '00:00–01:15'", timeout=6)
    final = self.entry(eid)
    for field in ('day_date', 'timezone', 'start_minute', 'start_at'):
      self.assertEqual(final[field], before[field], field)
    self.assertEqual(final['end_at'], before['end_at'] + 900)
    self.assertEqual(c.eval('__errs'), [])
