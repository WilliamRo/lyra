"""Task #539. Calendar alone uses the local date in the Atrium and header."""

import os
from pathlib import Path
import sys
import time
import unittest
from unittest.mock import patch

TESTS = Path(__file__).resolve().parent
for path in (TESTS.parent, TESTS, TESTS / 'js'):
  if str(path) not in sys.path:
    sys.path.insert(0, str(path))

import qa_board  # noqa: E402
import test_task526_mobile_header_bar_e2e as t526  # noqa: E402
from test_task536_navigation import native  # noqa: E402


TILE = '[data-at-native=calendar] .atrium-tile.atrium-calendar-date'
MINI = '[data-at-line=calendar] .atrium-line-ico .atrium-calendar-mini'
MORE = '#atrium-bar [data-at-overflow]'
APPS = (
  ('Planner', 'calendar:teal'), ('Music', 'note:plum'), ('Gallery', 'camera:ochre'),
  ('Palette', 'palette:rose'), ('Notes', 'doc:slate'), ('Reading', 'book:olive'),
  ('Travel', 'map:teal'), ('Studio', 'spark:plum'), ('Focus', 'timer:harbour'),
  ('Sketches', 'board:sage'), ('Awards', 'trophy:ochre'), ('Reading list', 'checklist:harbour'),
  ('Cards', 'cards:rose'), ('Rhythm', 'pulse:plum'), ('Polls', 'poll:teal'),
  ('Audio', 'radio:slate'), ('Research', 'flask:olive'), ('Forecast', 'trend:clay'),
  ('World', 'globe:harbour'), ('Games', 'dice:plum'), ('Letters', 'chat:teal'),
)

# Observe only the date timer. Keep real browser timers everywhere else.
WATCH = """
  window.dateTimers = new Map();
  (() => {
    const later = window.setTimeout, cancel = window.clearTimeout;
    window.setTimeout = function(fn, ms, ...args) {
      if (fn?.name !== 'syncCalendarDate') return later(fn, ms, ...args);
      const fire = () => { clearTimeout(id); fn(...args); };
      const id = later(fire, ms);
      dateTimers.set(id, {ms, fire});
      return id;
    };
    window.clearTimeout = id => { dateTimers.delete(id); cancel(id); };
    window.setHidden = hidden => {
      Object.defineProperty(document, 'hidden', {configurable:true, value:hidden});
      Object.defineProperty(document, 'visibilityState', {configurable:true, value:hidden ? 'hidden' : 'visible'});
      document.dispatchEvent(new Event('visibilitychange'));
    };
  })();
"""


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class CalendarDateE2E(unittest.TestCase):
  setUpClass = classmethod(t526.Task526HeaderE2E.setUpClass.__func__)
  page, loaded, look, resize, _ops = (getattr(t526.Task526HeaderE2E, k)
    for k in ('page', 'loaded', 'look', 'resize', '_ops'))

  def setUp(self):
    # Fresh synthetic project. No personal workspace, machine or address data in the captures.
    self.home = qa_board.SeededBoard()
    self.addCleanup(self.home.close)
    owner = self.home.owner.call
    artist = self.home.join('lark', 'Lark', 'fixture-only', 'openai')
    project = owner('POST', '/api/v1/projects', {
      'name': 'Field notes', 'description': 'A print journal of walks along the coast.',
      'pm_principal_id': artist.pid, 'member_ids': [artist.pid],
    })['project']
    for title, status in (('Choose photographs', 'done'), ('Review page layouts', 'in_progress'),
                          ('Send proofs to the printer', 'open')):
      owner('POST', f"/api/v1/projects/{project['id']}/tasks",
            dict(title=title, status=status, assignee_ids=[artist.pid]))
    self.pins = []
    for i, (name, glyph) in enumerate(APPS):
      # Space older fixture uploads over several minutes, five per minute.
      with patch.object(self.home.app, 'now', return_value=time.time() - (4 - i // 5) * 65):
        msg = owner('POST', f"/api/v1/conversations/{project['conversation_id']}/widgets",
                    dict(title=name, summary=name, body=name, html=f'<b>{name}</b>', mode='static'))['message']
      self.pins.append(dict(op='pin', widget_message_id=msg['id'], icon_ref='glyph:' + glyph))
    self.generic = self.pins[0]['widget_message_id']
    owner('POST', f'/api/v1/atrium/bar/{self.generic}', {
      'doc': {'v': 1, 'frames': [{'icon': 'calendar', 'text': 'Planner'}]}, 'mobile': False,
    })
    self._ops([native(True, True, True), *self.pins[:3]])

  def board(self, phone, theme, before=''):
    c = self.page('phone' if phone else 'desk', theme, before=before)
    if not phone:
      self.resize(c, 1440, 900, mobile=False)
    c.wait_for(f"!!document.querySelector('{MINI}') && S.conn.up", timeout=8)
    c.eval("""document.querySelector('[data-group=provider]').click();
              document.querySelector('[data-tab=projects]').click(); true""")
    c.wait_for("!!document.querySelector('.proj-card')", timeout=8)
    if not phone:
      c.eval("document.querySelector('.proj-card').click(); true")
      c.wait_for("document.body.innerText.includes('Review page layouts')", timeout=8)
    self.assertEqual(c.eval('[innerWidth, innerHeight]'), [390, 844] if phone else [1440, 900])
    self.assertEqual(self.look(c)['hits'], [])
    return c

  def drawer(self, c):
    c.wait_for(f"!!document.querySelector('{MORE}')", timeout=6)
    c.click_in_place(MORE)
    c.wait_for(f"!!document.querySelector('.atrium-pop.is-overflow {TILE}')", timeout=6)
    self.look(c)

  def faces(self, c, size, mini=True):
    if size:
      c.wait_for(f"!!document.querySelector('{TILE}')", timeout=6)
      face = c.eval(f"""(() => {{
        const t = document.querySelector('{TILE}'), now = new Date(Date.now());
        return [t.offsetWidth, t.offsetHeight, t.getAttribute('aria-hidden'),
          t.querySelector('.atrium-calendar-weekday').textContent === now.toLocaleDateString('en-US', {{weekday:'short'}}).toUpperCase(),
          t.querySelector('.atrium-calendar-day').textContent === String(now.getDate()),
          t.closest('button').getAttribute('aria-label')];
      }})()""")
      self.assertEqual(face, [size, size, 'true', True, True, 'Calendar'])
    if mini:
      badge = c.eval(f"""(() => {{
        const m = document.querySelector('{MINI}'), day = String(new Date(Date.now()).getDate());
        return [m.offsetWidth, m.offsetHeight, m.parentElement.getAttribute('aria-hidden'),
          m.dataset.day === day, getComputedStyle(m,'::after').content === JSON.stringify(day), m.textContent];
      }})()""")
      self.assertEqual(badge, [16, 16, 'true', True, True, ''])
    self.assertFalse(c.eval('!!window.LyraCalendar'))
    self.assertEqual(c.eval('__errs'), [])

  def shot(self, c, theme, state):
    self.assertNotIn('fixture-only', c.eval('document.body.innerText'))
    if directory := os.environ.get('TASK539_SHOT_DIR'):
      Path(directory).mkdir(parents=True, exist_ok=True)
      c.screenshot(Path(directory) / f"calendar-{c.eval('innerWidth')}-{theme}-{state}.png")

  def test_native_faces_and_ordinary_widget_glyphs(self):
    for phone in (False, True):
      for theme in ('light', 'dark'):
        with self.subTest(phone=phone, theme=theme):
          c = self.board(phone, theme)
          self.faces(c, None if phone else 34)
          self.shot(c, theme, 'top')
          if not phone:
            self.assertTrue(c.eval(f"""!!document.querySelector('[data-at-line="{self.generic}"] .atrium-line-ico svg rect')"""))
            # A full desktop strip moves the built-in tile to the overflow grid.
            layout = self._ops(self.pins[3:])
          self.drawer(c)
          self.faces(c, 54, mini=phone)
          self.assertTrue(c.eval(f"""!!document.querySelector('[data-at-mid="{self.generic}"] svg.atrium-glyph rect')"""))
          self.assertEqual(c.eval("document.querySelectorAll('.atrium-calendar-date').length"), 1)
          self.shot(c, theme, 'drawer')
          c.close()
          if not phone:
            extra = {p['widget_message_id'] for p in self.pins[3:]}
            self._ops([dict(op='unpin', item_id=it['id']) for it in layout['items'] if it['widget_message_id'] in extra])

  def test_local_midnight_resume_and_sign_out(self):
    for phone in (False, True):
      with self.subTest(phone=phone):
        c = self.board(phone, 'light', before=WATCH)
        c.send('Emulation.setTimezoneOverride', {'timezoneId': 'America/New_York'})
        if phone:
          self.drawer(c)
        # March 9 in New York lasts 23 hours. Advance the real scheduled callback
        # synchronously so a slow runner cannot skip the pre-midnight assertion.
        state = c.eval(f"""(() => {{
          const face = document.querySelector('{TILE}'), badge = document.querySelector('{MINI}');
          const button = face.closest('button');
          const read = () => [face.querySelector('.atrium-calendar-weekday').textContent,
            face.querySelector('.atrium-calendar-day').textContent, badge.dataset.day];
          const timers = () => [...dateTimers.values()].map(t => t.ms);
          setHidden(true);
          let clock = new Date(2025, 2, 8, 23, 59, 59, 750).getTime();
          Date.now = () => clock;
          setHidden(false);
          button.focus({{preventScroll:true}});
          const before = [read(), timers()];
          const requests = __net.length;
          clock += 250;
          [...dateTimers.values()][0].fire();
          const after = [read(), timers(), __net.length - requests];
          setHidden(true);
          const paused = timers();
          clock += 23 * 3600000;
          setHidden(false);
          const resumed = [read(), timers()];
          clock += 24 * 3600000;
          window.dispatchEvent(new Event('focus'));
          return [before, after, paused, resumed, read(), timers(), document.activeElement === button,
                  face === document.querySelector('{TILE}'), badge === document.querySelector('{MINI}')];
        }})()""")
        self.assertEqual(state, [[['SAT', '8', '8'], [250]], [['SUN', '9', '9'], [23 * 3600000], 0], [],
                                 [['MON', '10', '10'], [24 * 3600000]],
                                 ['TUE', '11', '11'], [24 * 3600000], True, True, True])
        c.send('Emulation.setEmulatedMedia', {'features': [{'name': 'forced-colors', 'value': 'active'}]})
        self.faces(c, 54 if phone else 34)
        self.assertTrue(c.eval(f"""['{TILE}', '{MINI}'].every(s => {{
          const css = getComputedStyle(document.querySelector(s));
          return css.backgroundImage === 'none' && css.borderTopWidth === '1px' && css.color !== css.backgroundColor;
        }})"""))
        if phone:
          c.eval('signOut(); true')
          c.wait_for('!S.me', timeout=8)
        else:
          c.eval("atriumUI.destroy(); window.dispatchEvent(new Event('focus')); true")
        c.wait_for("!dateTimers.size && !document.querySelector('.atrium-calendar-date,.atrium-calendar-mini')", timeout=6)
        c.close()
