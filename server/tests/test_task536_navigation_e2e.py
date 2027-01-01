"""Task #536: native Calendar shortcuts and a live header without opening Calendar."""

from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import sys
import unittest

TESTS = Path(__file__).resolve().parent
for path in (TESTS.parent, TESTS, TESTS / 'js'):
  if str(path) not in sys.path:
    sys.path.insert(0, str(path))

import test_task258_e2e as t258  # noqa: E402
import test_task526_mobile_header_bar_e2e as t526  # noqa: E402
from test_task536_navigation import native  # noqa: E402


LINE = "document.querySelector('[data-at-line=calendar]')"
TILE = "document.querySelector('[data-at-native=calendar]')"
SHORTCUTS = "document.querySelector('dialog.atrium-calendar-options[open]')"


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class CalendarShortcutsE2E(unittest.TestCase):
  setUpClass = classmethod(t526.Task526HeaderE2E.setUpClass.__func__)
  setUp = t526.Task526HeaderE2E.setUp
  page, loaded, asked, look, _widget, _ops = (getattr(t526.Task526HeaderE2E, k)
    for k in ('page', 'loaded', 'asked', 'look', '_widget', '_ops'))
  quick = t258.Task258A1E2ETests.quick

  def event(self, title, minutes):
    moment = datetime.now(timezone.utc) + timedelta(minutes=minutes)
    start = moment.hour * 60 + moment.minute
    return self.home.owner.call('POST', '/api/v1/calendar/entries', {
      'kind': 'event', 'title': title, 'day_date': moment.date().isoformat(),
      'start_minute': start, 'end_minute': start + 1, 'timezone': 'UTC',
    })['entry']

  def test_switcher_and_both_shortcuts_open_one_lazy_calendar(self):
    c = self.page('desk')
    self.assertFalse(c.eval('!!window.LyraCalendar'))
    t258._key(c, 'k', 'KeyK', 75, modifiers=2)
    c.wait_for("document.getElementById('qs-dialog')?.open", timeout=6)
    self.quick(c, '/calendar')
    c.wait_for("document.querySelector('#qs-list .qs-kind')?.textContent === '/calendar'", timeout=6)
    t258._key(c, 'Enter', 'Enter', 13)
    panel = "document.querySelector('dialog.calendar[open]')"
    c.wait_for(f'!!{panel}', timeout=8)
    c.eval("document.querySelector('[data-cal=shortcuts]').click(); true")
    c.wait_for(f'!!{SHORTCUTS}', timeout=8)
    self.assertTrue(c.eval("document.querySelector('[data-calendar-setting=mobile]').disabled"))
    for key in ('pinned', 'header'):
      sel = f"document.querySelector('[data-calendar-setting={key}]')"
      c.eval(f"{sel}.click(); true")
      c.wait_for(f"{sel}.getAttribute('aria-checked') === 'true' && !{SHORTCUTS}.hasAttribute('aria-busy')", timeout=6)
    t258._key(c, 'Escape', 'Escape', 27)
    c.wait_for(f"!{SHORTCUTS} && {panel} && document.activeElement.dataset.cal === 'shortcuts'", timeout=6)
    for target in (LINE, TILE):
      c.eval("document.querySelector('[data-cal=close]').click(); true")
      c.wait_for(f"!document.querySelector('dialog.calendar') && !!{target}", timeout=6)
      c.eval(f"{target}.click(); true")
      c.wait_for(f"!!{panel}", timeout=6)
    self.assertEqual(c.eval("document.querySelectorAll('dialog.calendar[open]').length"), 1)
    self.assertEqual(c.eval('__errs'), [])

  def test_move_shows_roster_avatar_and_opens_source_message(self):
    c = self.page('desk')
    day, zone = c.eval("""(() => { const d = new Date();
      return [[d.getFullYear(), String(d.getMonth()+1).padStart(2,'0'), String(d.getDate()).padStart(2,'0')].join('-'),
        Intl.DateTimeFormat().resolvedOptions().timeZone]; })()""")
    gem = self.home.agents['gem']
    source = gem.call('POST', '/api/v1/messages', {'to': 'owner', 'body': 'Move the calendar review to midday.'})['message']
    entry = self.home.owner.call('POST', '/api/v1/calendar/entries', {
      'kind': 'event', 'scope': 'lyra', 'title': 'Review plans', 'day_date': day,
      'start_minute': 600, 'end_minute': 660, 'timezone': zone,
    })['entry']
    gem.call('PATCH', f"/api/v1/calendar/entries/{entry['id']}", {
      'action': 'move', 'expected_version': entry['version'], 'reason': 'The room is free at midday.',
      'start_minute': 720, 'end_minute': 780, 'source_message_id': source['id'],
    })
    # Force a cross-conversation jump, even when the latest DM was open at sign-in.
    c.eval(f"openConvRef({self.home.conv['dario']}); true")
    c.wait_for(f"S.msgsConvId === {self.home.conv['dario']}", timeout=6)
    c.eval("openCalendar(); true")
    block = f"""document.querySelector('.cal-b[data-id="{entry['id']}"]')"""
    c.wait_for(f"!!{block}", timeout=8)
    c.eval(f"{block}.click(); true")
    c.wait_for("document.querySelector('.cal-slip')?.textContent.includes('Gem')", timeout=6)
    self.assertTrue(c.eval(f"""!!document.querySelector('dialog.calendar .avatar[data-agent-avatar-id="{self.home.ids['gem']}"]')"""))
    c.eval("[...document.querySelectorAll('.cal-slip button')].find(b => b.textContent === 'See the message').click(); true")
    c.wait_for(f"!document.querySelector('dialog.calendar[open]') && S.msgsConvId === {source['conversation_id']}"
               f" && S.jump.id === {source['id']} && !!msgNode({source['id']})", timeout=8)
    self.assertEqual(c.eval('__errs'), [])

  def test_header_tracks_writes_and_time_without_opening_calendar(self):
    self._ops([native(pinned=True, header=True)])
    c = self.page('desk')
    c.wait_for(f"!!{LINE} && !!{TILE} && S.conn.up", timeout=10)
    self.assertTrue(c.eval(f"!{TILE}.hasAttribute('data-at-mid')"))
    self.event('Check the proofs', 105)
    c.wait_for(f"{LINE}?.textContent.includes('Check the proofs')", timeout=8)
    near = self.event('Choose the look', 85)
    c.wait_for(f"{LINE}?.textContent.includes('Choose the look')", timeout=8)
    self.assertRegex(c.eval(f"{LINE}.textContent"), r'\d\d:\d\d.*Choose the look.*· in 8[45] min')
    self.assertFalse(c.eval('!!window.LyraCalendar'))
    self.assertEqual(self.look(c)['hits'], [])
    # Move both clocks past the first event without sending a change or notifying the browser.
    read = self.home.app._calendar_next
    self.home.app._calendar_next = lambda conn, now, owner: read(conn, near['start_at'] + 1, owner)
    before = len(self.asked(c, '/api/v1/calendar?next=1'))
    c.eval(f"window.__now = Date.now; Date.now = () => {int(near['start_at'] * 1000 + 1000)}; true")
    c.wait_for(f"{LINE}?.textContent.includes('Check the proofs')", timeout=9)
    self.assertGreater(len(self.asked(c, '/api/v1/calendar?next=1')), before)
    c.eval('Date.now = window.__now; true')
    self.assertFalse(c.eval('!!window.LyraCalendar'))
    self.assertEqual(c.eval('__errs'), [])

  def test_disabling_header_discards_late_reply_and_keeps_widget(self):
    mid = self._widget('Weekly totals', mode='static')
    self.home.owner.call('POST', f'/api/v1/atrium/bar/{mid}', {'doc': t526.words('Totals'), 'mobile': False})
    self._ops([native(header=True)])
    self.event('Private reminder', 60)
    c = self.page('desk', before="window.__stop = /calendar[?]next=1/;")
    c.wait_for(f"!!{LINE} && !!window.__go && S.conn.up", timeout=8)
    c.eval(f"{LINE}.dispatchEvent(new MouseEvent('contextmenu', {{bubbles:true}})); true")
    c.wait_for(f'!!{SHORTCUTS}', timeout=6)
    c.eval("document.querySelector('[data-calendar-setting=header]').click(); true")
    c.wait_for(f"!{LINE} && document.querySelector('[data-calendar-setting=mobile]').disabled", timeout=6)
    c.eval("window.__stop = null; __go(); true")
    t258._key(c, 'Escape', 'Escape', 27)
    c.wait_for(f'!{SHORTCUTS}', timeout=5)
    self.assertEqual(self.look(c)['words'], ['Totals'])
    self.assertFalse(c.eval("document.body.textContent.includes('Private reminder')"))
    self.assertEqual(c.eval('__errs'), [])

  def test_mobile_opt_in_and_switches(self):
    self._ops([native(pinned=True, header=True)])
    near = self.event('On the road', 40)
    c = self.page('phone', theme='dark')
    c.wait_for("!!document.querySelector('[data-at-overflow]') && S.conn.up", timeout=10)
    self.assertFalse(c.eval(f'!!{LINE}'))
    self.assertEqual(self.asked(c, '/api/v1/calendar?'), [])
    c.eval("document.querySelector('[data-at-overflow]').click(); true")
    c.wait_for(f'!!{TILE}', timeout=6)
    c.eval(f"{TILE}.dispatchEvent(new MouseEvent('contextmenu', {{bubbles:true}})); true")
    c.wait_for(f'!!{SHORTCUTS}', timeout=6)
    c.eval("document.querySelector('[data-calendar-setting=mobile]').click(); true")
    c.wait_for(f"{SHORTCUTS} && !{SHORTCUTS}.hasAttribute('aria-busy') && !!{LINE}", timeout=6)
    self.assertTrue(c.eval(f"[...{SHORTCUTS}.querySelectorAll('button')].every(el => el.offsetHeight >= 44 && el.offsetWidth >= 44)"))
    t258._key(c, 'Escape', 'Escape', 27)
    c.wait_for(f'!{SHORTCUTS}', timeout=5)
    # The event 40 minutes ahead can fall on tomorrow's local date.
    c.wait_for(f"""(() => {{
      const at = new Date({int(near['start_at'] * 1000)});
      const day = at.toDateString() === new Date().toDateString()
        ? '' : at.toLocaleDateString('en-GB', {{ weekday: 'short' }}) + ' ';
      return {LINE}?.textContent === day + at.toTimeString().slice(0, 5);
    }})()""", timeout=6)
    self.assertFalse(c.eval('!!window.LyraCalendar'))
    self.assertEqual(self.look(c)['hits'], [])
    self._ops([native()])
    c.wait_for(f'!{LINE} && !{TILE}', timeout=6)
    self.assertEqual(c.eval('__errs'), [])
