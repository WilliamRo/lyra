"""Task #546. Synthetic appointments only, exercised in Chrome against a disposable board."""
from datetime import date, timedelta
import os
from pathlib import Path
import unittest

import test_task536_calendar_e2e as cal
from test_task440_e2e import Pointer, _center
from test_task536_calendar_e2e import J, PATH, block, node

NOTES = ('## Installation\n- Check the lights\n- Hang the prints\nhttps://example.org/gallery\n\n'
         'Bring the mounting kit and the scale drawing.\n\n## Before opening\n- Match labels to the floor plan\n'
         '- Leave a clear aisle by the entrance\n- Turn on the projector\n\nKeep the spare frames by the side door.')
# Every request that changes something, and a switch that lets chosen requests fail like a lost connection.
NET = """(() => { window.__sent = []; window.__lost = null; const real = window.fetch;
  window.fetch = async (url, o = {}) => { const line = (o.method || 'GET') + ' ' + url;
    if (o.method && o.method !== 'GET') __sent.push([line, typeof o.body === 'string' ? JSON.parse(o.body) : null]);
    if (__lost && __lost(line)) throw new TypeError('Failed to fetch');
    return real(url, o); }; return true; })()"""
# Text of a meeting that is printed over other text, a last line that is cut, or a name below several parts.
TANGLED = """[...document.querySelectorAll('.cal-day.on .nest')].flatMap(b => {
  const box = b.getBoundingClientRect(), name = b.querySelector('.x'), high = name.getBoundingClientRect(),
    line = parseFloat(getComputedStyle(name).lineHeight), out = [], first = b.querySelectorAll('.pt b, .cal-band b')[1];
    text = [...b.querySelectorAll('.t, .x, .pt, .cal-band b')].map(n => n.getBoundingClientRect()).filter(r => r.height);
  text.forEach((r, i) => text.slice(i + 1).forEach(s => {
    if (Math.min(r.bottom, s.bottom) - Math.max(r.top, s.top) > 1.5 && r.right > s.left && s.right > r.left) out.push('over');
  }));
  for (const n of b.querySelectorAll('.cal-band b')) if (n.closest('.cal-band').offsetHeight < 10.5) out.push('low');
  if (first && first.getBoundingClientRect().top < high.bottom - 1) out.push('late');
  if (high.height && (Math.abs(high.height / line - Math.round(high.height / line)) > .06 || high.bottom > box.bottom + .6)) out.push('cut');
  return out; })"""
HOURS = """(() => { const lane = document.querySelector('.cal-day.on .cal-lane'), grid = document.querySelector('.cal-grid');
  return [Math.round(lane.offsetHeight), Math.round(grid.scrollTop)] })()"""
SAID = "[__errs, document.querySelector('.cal-toast')?.textContent]"


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'requires Chrome')
class UpgradesE2E(unittest.TestCase):
  setUpClass = classmethod(cal.t526.Task526HeaderE2E.setUpClass.__func__)
  setUp, day, press, type_text, seed, entry = (getattr(cal.CalendarChangesE2E, k) for k in (
    'setUp', 'day', 'press', 'type_text', 'seed', 'entry'))
  page, loaded, resize = (getattr(cal.t526.Task526HeaderE2E, k) for k in ('page', 'loaded', 'resize'))

  # === Helpers ===
  def add(self, title, offset=0, kind='errand', **extra):
    data = dict(title=title, day_date=(self.today+timedelta(days=offset)).isoformat(), kind=kind,
                timezone=self.zone, **extra)
    return self.home.owner.call('POST', PATH, data)['entry']['id']

  def show(self, width, height, theme='light'):
    self.phone = width < 640
    c = self.page('phone' if self.phone else 'desk', theme=theme)
    self.resize(c, width, height, mobile=self.phone)
    c.send('Emulation.setTimezoneOverride', {'timezoneId': self.zone})
    self.open(c)
    c.eval(NET)
    return c

  def open(self, c):
    c.wait_for('!!S.conn.up', timeout=10)
    c.eval('openCalendar(); true')
    c.wait_dialog_ready('dialog.calendar', '.cal-day.is-today .cal-head')
    c.wait_for(f"!{node('.cal-body')}.inert", timeout=7)

  def text(self, c, selector):
    return c.eval(f"{node(selector)}?.textContent ?? null")

  def shown(self, c, selector, timeout=6):
    c.wait_for(f"!!{node(selector)}", timeout=timeout, diagnose=SAID)

  def gone(self, c, selector, timeout=6):
    c.wait_for(f"!{node(selector)}", timeout=timeout, diagnose=SAID)

  def says(self, c, selector, words):
    c.wait_for(f"!!{node(selector)}?.textContent.includes({J(words)})", timeout=6, diagnose=f"[{SAID}, {node(selector)}?.textContent]")

  def title(self, c, words):
    c.wait_for(f"{node('.cal-slip h3')}?.textContent === {J(words)}", timeout=6, diagnose=SAID)

  def read(self, c, eid, title):
    """Press a meeting beside its parts. On a computer a press on a part opens the part."""
    x, y = c.eval(f"(() => {{ const r = {node(block(eid))}.getBoundingClientRect(); return [r.left+r.width/2, r.top+5] }})()")
    if self.phone:
      c.tap(x, y)
    else:
      for kind in ('mouseMoved', 'mousePressed', 'mouseReleased'):
        c.send('Input.dispatchMouseEvent', dict(type=kind, x=x, y=y, button='left', clickCount=1))
    self.title(c, title)

  def pick(self, c, label, value):
    field = node(f'.cal-exact input[aria-label="{label}"]')
    c.eval(f"{field}.value = {J(value)}; {field}.dispatchEvent(new Event('change', {{bubbles:true}})); true")

  def give(self, c, *files):
    """Choose files in the sheet: (name, type, bytes)."""
    c.eval("""(files => { const input = document.querySelector('.cal-write input[type=file]'), dt = new DataTransfer();
      for (const [name, type, size] of files) dt.items.add(new File([new Uint8Array(size).fill(65)], name, {type}));
      input.files = dt.files; input.dispatchEvent(new Event('change')); return true; })(%s)""" % J(files))

  def arrived(self, c, count):
    c.wait_for(f"document.querySelectorAll('.cal-chip').length === {count} && !{node('.cal-chip.wait')}", timeout=9,
               diagnose=SAID)

  def save(self, c):
    self.press(c, '.cal-write .cal-save')
    self.gone(c, '.cal-write')

  def key(self, c, name):
    code = {'Escape': 27, 'Enter': 13, 'ArrowLeft': 37, 'ArrowUp': 38, 'ArrowRight': 39, 'ArrowDown': 40}[name]
    for kind in ('keyDown', 'keyUp'):
      typed = {'text': '\r'} if (kind, name) == ('keyDown', 'Enter') else {}   # without it a button does not react
      c.send('Input.dispatchKeyEvent', dict(type=kind, key=name, code=name, windowsVirtualKeyCode=code, **typed))

  def send(self, c, words):
    """Type where the cursor is, without choosing the field again."""
    c.send('Input.insertText', {'text': words})

  def number(self, offset):
    """The day as the page counts it."""
    return (self.today - date(1970, 1, 1)).days + offset

  def clock(self, c, hour, minute):
    """Set the clock of the page to a time of today, or with 24 hours and more of tomorrow."""
    c.eval("""((h, m) => { const D = window.__date ||= window.Date, to = new D(); to.setHours(h, m, 0, 0); const by = to - new D();
      window.Date = class extends D { constructor(...a) { a.length ? super(...a) : super(D.now() + by); } static now() { return D.now() + by; } };
      document.dispatchEvent(new Event('visibilitychange')); return true; })(%d, %d)""" % (hour, minute))

  def pull(self, c, handle, hours):
    x, y, hour = c.eval(f"""(() => {{ const r = {node(handle)}.getBoundingClientRect();
      return [r.left + r.width/2, r.top + r.height*.8, {node('.cal-day.on .cal-lane')}.offsetHeight / 15] }})()""")
    hand = Pointer(c, x, y)
    hand.to(x, y + hours*hour)
    hand.up()

  def change(self, eid, who=None, **body):
    actor = self.home.agents[who] if who else self.home.owner
    return actor.call('PATCH', f'{PATH}/{eid}', dict(expected_version=self.entry(eid)['version'], **body))['entry']

  def meeting(self, **extra):
    """15:00 to 19:00 tomorrow, with a private part from 16:40 to 17:35."""
    main = self.seed(title='Exhibition', start_minute=900, end_minute=1140, notes=NOTES, **extra)
    return main, self.seed(title='Lighting', start_minute=1000, end_minute=1055, parent_id=main, locked=1)

  # === Looking and reading ===
  def example(self):
    for name in ('Collect proofs', 'Return projector', 'Check supplies', 'Pack tools',
                 'Print labels', 'Post invitations', 'Charge camera'):
      self.add(name, important=name == 'Print labels')
    self.add('Ana\u2019s birthday', 0, 'birthday', important=True)
    self.add('Ben\u2019s birthday', 8, 'birthday')
    self.add('Submit artwork', 9, important=True)
    self.seed(title='Restock', day_date=(self.today + timedelta(days=-1 if self.today.day > 1 else 3)).isoformat())
    studio = self.seed(day_date=self.today.isoformat(), title='Studio', start_minute=550, end_minute=660)
    self.seed(day_date=self.today.isoformat(), title='Setup', start_minute=580, end_minute=595, parent_id=studio)
    self.seed(day_date=self.today.isoformat(), title='Reading', scope='personal', start_minute=830, end_minute=905)
    self.seed(title='Archive', scope='personal', start_minute=580, end_minute=670)
    main, _ = self.meeting(important=True)
    other = self.seed(title='Workshop', day_date=(self.today+timedelta(days=2)).isoformat(),
                      start_minute=705, end_minute=870)
    for m, name in ((720, 'Intro'), (750, 'Sketch'), (780, 'Review')):
      self.seed(title=name, day_date=(self.today+timedelta(days=2)).isoformat(), parent_id=other,
                start_minute=m, end_minute=m+15)
    return main, other, studio

  def test_parts_marks_and_reading_at_every_size(self):
    main, other, studio = self.example()
    for w, h in [(1440, 900), (1280, 720), (390, 844), (390, 664)]:
      for theme in ('light', 'dark'):
        with self.subTest(width=w, height=h, theme=theme):
          c = self.show(w, h, theme)
          band = block(main) + ' .cal-band'
          self.shown(c, band)
          self.assertAlmostEqual(c.eval(f"parseFloat({node(band)}.style.top)"), 100*100/240, places=3)
          self.assertEqual(self.text(c, band), '16:40Lighting')
          self.assertEqual(self.text(c, block(main) + ' .x'), 'Exhibition')
          self.shown(c, block(other) + ' :is(.pt, .cal-band) b')
          self.assertIn('09:40Setup', self.text(c, block(studio)))   # a quarter of an hour, also where it is too low for words
          c.wait_for(f"{TANGLED}.length === 0", timeout=4, diagnose=TANGLED)
          self.assertEqual(c.eval("document.querySelectorAll('.cal-head .ring').length"), 0)
          self.assertEqual(self.text(c, self.day(0) + ' .cake'), 'Ana')
          # a name in a day head is there as a whole, or only its candle is: never "A..."
          self.assertEqual(c.eval(f"""(() => {{ const n = {node(self.day(0) + ' .cake .nm')}, r = n.getBoundingClientRect();
            return [r.top < n.parentNode.getBoundingClientRect().bottom - 1, n.scrollWidth <= n.clientWidth + 1] }})()"""),
            [not self.phone, True])
          if self.phone:
            self.assertIn('Submit artwork', self.text(c, '.cal-foot'))   # not the birthday one day earlier
          else:
            self.assertTrue(c.eval(f"!!{node('.cal-mm .ring .candle')} && !!{node('.cal-mm .busy')} && !{node('.cal-mm .busy .ring')}"))
            self.assertEqual(c.eval("document.querySelectorAll('.cal-rail .er1').length"), 5)
            self.assertEqual(self.text(c, '.cal-rail .more5'), '2 more')
            self.assertIn('Ben\u2019s birthday', self.text(c, '.cal-co'))
            if theme == 'light':   # a ticked errand keeps its place, and the next open one comes into sight
              tick = '.cal-rail .er1[aria-label="Return projector"]'
              for done, seen, rest in ((True, 6, '1 more'), (False, 5, '2 more')):
                self.press(c, tick)
                c.wait_for(f"document.querySelectorAll('.cal-rail .er1').length === {seen}", timeout=5)
                self.assertEqual((self.text(c, '.cal-rail .more5'), c.eval(f"{node(tick)}.ariaChecked")), (rest, str(done).lower()))
              c.wait_for("!document.querySelector('dialog.calendar').hasAttribute('aria-busy')", timeout=5)
          before = c.eval(HOURS)
          self.read(c, main, 'Exhibition')
          self.assertEqual(c.eval(f"{node('.cal-read .cal-text a')}.protocol"), 'https:')
          self.assertEqual(c.eval("document.querySelectorAll('.cal-read .cal-text li').length"), 5)
          self.assertEqual(c.eval(HOURS)[0], before[0])
          top, bottom, high, low = c.eval(f"""(() => {{ const s = {node('.cal-read')}.getBoundingClientRect();
            return [s.top, s.bottom, s.height, {node(block(main))}.getBoundingClientRect().bottom] }})()""")
          self.assertLessEqual(bottom, h + 1)
          if self.phone:
            self.assertLessEqual(high, .6*h + 1)
            self.assertLessEqual(low, top)   # the block stays in sight above the sheet
          if directory := os.environ.get('TASK546_SHOT_DIR'):
            c.screenshot(Path(directory) / f'calendar-{w}-{h}-{theme}.png')
          self.press(c, '.cal-read .part')
          self.title(c, 'Lighting')
          self.press(c, '.cal-read .up1')
          self.title(c, 'Exhibition')
          self.key(c, 'Escape')
          self.gone(c, '.cal-slip')
          c.wait_for(f"{HOURS}.join() === '{before[0]},{before[1]}'", timeout=4, diagnose=HOURS)
          self.press(c, band)
          self.title(c, 'Exhibition' if self.phone else 'Lighting')
          self.assertEqual(c.eval('__errs'), [])
          c.close()

  def test_overlapping_parts_open_from_separate_ordered_rows(self):
    main = self.seed(title='Workshop', start_minute=600, end_minute=1020)
    parts = [(self.seed(parent_id=main, title=label, start_minute=a, end_minute=z), label)
             for label, a, z in [('Lighting', 780, 870), ('Audio', 780, 820), ('Prints', 805, 860)]]
    c = self.show(1440, 900)
    self.shown(c, block(main) + ' .cal-band')
    expected = [parts[1], parts[0], parts[2]]
    self.assertEqual(c.eval(f"[...{node(block(main))}.querySelectorAll('.pt')].map(n => +n.dataset.part)"),
                     [pid for pid, _ in expected])
    self.assertEqual(c.eval(TANGLED), [])
    for pid, title in expected:
      self.press(c, block(main) + f' .pt[data-part="{pid}"]')
      self.title(c, title)
      self.key(c, 'Escape')
      self.gone(c, '.cal-slip')
    self.assertEqual(c.eval('__errs'), [])

  def test_phone_editor_with_keyboard_keeps_files_text_and_actions_reachable(self):
    main = self.seed(title='Workshop', notes=NOTES)
    c = self.show(390, 664)
    self.read(c, main, 'Workshop')
    self.press(c, '.cal-read .edit')
    self.give(c, *((f'Gallery installation checklist {n}.txt', 'text/plain', n) for n in range(1, 4)))
    self.arrived(c, 3)
    self.press(c, '.cal-when')
    # Emulate the visual viewport values supplied by the phone keyboard handler.
    for height in (360, 260):
      with self.subTest(height=height):
        c.eval(f"""document.documentElement.dataset.kb = '1';
          document.querySelector('dialog.calendar').style.setProperty('--app-h', '{height}px'); true""")
        self.assertLessEqual(c.eval("document.querySelector('dialog.calendar').getBoundingClientRect().bottom"), height)
        for field in ('.cal-when', 'textarea', '.cal-chip:last-child button'):
          visible = c.eval("""(selector => {
            const form = document.querySelector('.cal-write.more'), n = form.querySelector(selector);
            n.scrollIntoView({block:'center', behavior:'instant'});
            return [n, form.querySelector('.cal-save'), ...form.querySelectorAll('.cal-tools button')].map(b => {
              const r = b.getBoundingClientRect();
              return r.height > 0 && b.contains(document.elementFromPoint(r.left+r.width/2, r.top+r.height/2));
            });
          })(%s)""" % J(field))
          self.assertEqual(visible, [True] * 4, field)
    self.save(c)
    self.assertEqual(len(self.entry(main)['attachments']), 3)
    self.assertEqual(c.eval('__errs'), [])

  def test_a_short_entry_keeps_the_small_slip(self):
    eid = self.seed(title='Archive', scope='personal')
    c = self.show(390, 844)
    self.press(c, block(eid))
    self.shown(c, '.cal-slip:not(.cal-read)')
    self.assertEqual(self.text(c, '.cal-slip .lock span'), 'Senators see only \u201cBusy\u201d')
    self.press(c, '.cal-slip .wr')
    c.wait_for("document.activeElement.tagName === 'TEXTAREA'", timeout=5)
    c.send('Input.insertText', {'text': 'Third shelf'})
    self.save(c)
    c.wait_for(f"{node('.cal-read .cal-text')}?.textContent === 'Third shelf'", timeout=6)
    self.assertEqual(self.entry(eid)['notes'], 'Third shelf')
    self.assertEqual(c.eval('__errs'), [])

  # === Writing ===
  def test_unsaved_words_are_never_dropped_without_a_question(self):
    main, _ = self.meeting(important=True)
    other = self.seed(title='Archive', start_minute=580, end_minute=670)
    c = self.show(1440, 900)
    self.read(c, main, 'Exhibition')
    self.press(c, '.cal-read .edit')
    self.press(c, '.cal-write [aria-label=Close]')   # nothing has changed, so nothing is asked
    self.gone(c, '.cal-write')
    self.press(c, '.cal-read .edit')
    words = NOTES + ' Count them.'
    self.type_text(c, '.cal-write textarea', words)
    ways = {'cross': '.cal-write [aria-label=Close]', 'Escape': None, 'day': self.day(0) + ' .cal-head', 'entry': block(other),
            'coming up': '.cal-co .open', 'new': '.cal-new', 'birthday': '.cal-plus', 'calendar': '.cal-exit'}
    for name, selector in ways.items():
      with self.subTest(way=name):
        if selector:
          self.press(c, selector)
        else:
          self.key(c, 'Escape')
        self.shown(c, '.cal-ask')
        self.press(c, '.cal-ask .keep')
        self.gone(c, '.cal-ask')
        self.assertEqual(c.eval(f"{node('.cal-write textarea')}.value"), words)
    self.assertTrue(c.eval("(() => { const e = new Event('beforeunload', {cancelable:true}); dispatchEvent(e); return e.defaultPrevented })()"))
    self.assertEqual(c.eval('__sent'), [])
    c.eval("__lost = line => line.startsWith('PATCH'); true")
    self.press(c, '.cal-save')
    self.says(c, '.cal-toast', 'no connection')
    self.assertEqual(c.eval(f"{node('.cal-write textarea')}.value"), words)
    c.eval('__lost = null; __sent.length = 0; true')
    self.save(c)
    self.assertEqual([sorted(body) for _, body in c.eval('__sent')], [['expected_version', 'notes']])   # only what has changed
    self.assertEqual(self.entry(main)['notes'], words)
    self.assertEqual(c.eval('__errs'), [])

  def test_a_change_by_someone_else_is_merged_or_offered(self):
    main, _ = self.meeting(important=True)
    c = self.show(390, 844)
    value = f"{node('.cal-write textarea')}.value"
    self.read(c, main, 'Exhibition')
    self.press(c, '.cal-read .edit')
    self.type_text(c, '.cal-write textarea', 'Mine')
    self.change(main, 'gem', title='Vernissage', reason='Better word')
    self.press(c, '.cal-save')
    self.says(c, '.cal-note', 'changed the name')
    self.assertEqual(c.eval(f"[{value}, {node('.cal-write .name')}.value]"), ['Mine', 'Vernissage'])
    self.save(c)
    saved = self.entry(main)
    self.assertEqual((saved['title'], saved['notes']), ('Vernissage', 'Mine'))
    self.press(c, '.cal-read .edit')
    self.type_text(c, '.cal-write textarea', 'Mine again')
    self.change(main, 'gem', notes='Theirs', reason='Shorter')
    self.press(c, '.cal-save')
    self.shown(c, '.cal-write [data-cal=latest]')
    self.assertEqual(c.eval(value), 'Mine again')
    self.press(c, '.cal-write [data-cal=latest]')
    c.wait_for(f"{value} === 'Theirs'", timeout=5)
    self.type_text(c, '.cal-write textarea', 'Mine at last')
    self.change(main, 'gem', action='cancel', reason='No longer needed')
    self.press(c, '.cal-save')
    self.says(c, '.cal-note', 'deleted this entry')
    self.press(c, '.cal-note button')
    c.wait_for(f"{node('.cal-note')}?.hidden", timeout=6, diagnose=SAID)
    self.save(c)
    saved = self.entry(main)
    self.assertEqual((saved['status'], saved['notes']), ('open', 'Mine at last'))
    self.assertEqual(c.eval('__errs'), [])

  def test_first_pending_file_alone_prompts_before_discard(self):
    main, _ = self.meeting()
    c = self.show(1280, 720)
    self.read(c, main, 'Exhibition')
    self.press(c, '.cal-read .edit')
    c.eval("""(() => { const send = window.fetch;
      window.fetch = async (...args) => {
        if (String(args[0]).includes('/attachments')) await new Promise(go => window.__release = go);
        return send(...args);
      };
      window.__resume = () => { window.fetch = send; __release(); };
    })(); true""")
    self.give(c, ('checklist.txt', 'text/plain', 10))
    c.wait_for("!!window.__release", timeout=5)
    self.key(c, 'Escape')
    self.press(c, '.cal-ask .keep')
    c.eval('__resume(); true')
    self.arrived(c, 1)
    self.save(c)
    self.assertEqual(self.entry(main)['attachments'][0]['filename'], 'checklist.txt')

  def test_every_kind_of_file_and_a_lost_connection(self):
    main, _ = self.meeting()
    c = self.show(1280, 720)
    self.read(c, main, 'Exhibition')
    self.press(c, '.cal-read .edit')
    c.eval("window.__puts = 0; __lost = line => line.startsWith('PUT') && ++__puts === 2; true")   # once, between two parts
    self.give(c, ('plan.pdf', 'application/pdf', 1500000), ('list.txt', 'text/plain', 9), ('photo.heic', 'image/heic', 40))
    self.assertTrue(c.eval(f"{node('.cal-save')}.disabled"))
    self.arrived(c, 3)
    self.assertGreater(c.eval('__puts'), 2)
    self.give(c, ('empty.pdf', 'application/pdf', 0))
    self.says(c, '.cal-toast', 'is empty')
    c.eval("__lost = line => line.includes('/attachments'); true")
    self.give(c, ('late.txt', 'text/plain', 5))
    self.says(c, '.cal-toast', 'was not sent')
    c.eval('__lost = null; true')
    self.press(c, '.cal-toast button')
    self.arrived(c, 4)
    self.give(c, *((f'{n}.txt', 'text/plain', 3) for n in range(6)))
    self.says(c, '.cal-toast', 'up to 8 files')
    self.arrived(c, 8)
    self.press(c, '.cal-chip button')   # takes the first one out again
    self.arrived(c, 7)
    self.save(c)
    files = self.entry(main)['attachments']
    self.assertEqual([f['filename'] for f in files[:3]], ['list.txt', 'photo.heic', 'late.txt'])
    self.assertEqual(len(files), 7)
    self.shown(c, '.cal-read .cal-file')
    self.press(c, '.cal-read .edit')
    c.eval("__sent.length = 0; __lost = line => line.startsWith('PUT'); true")
    self.give(c, ('wrong.zip', 'application/zip', 1200000))
    c.wait_for("__sent.some(s => s[0].startsWith('PUT'))", timeout=5)
    c.eval(f"{node('.cal-chip.wait button')}.click(); true")
    c.wait_for("__sent.some(s => s[0].startsWith('DELETE') && s[0].includes('/attachments/uploads/'))", timeout=6)
    self.assertEqual(c.eval('__errs'), [])

  def test_errand_history_file_and_carried_day(self):
    eid = self.add('Return kit', -2, scope='lyra', notes='Collect cables')
    gem = self.home.agents['gem']
    files = [gem.call('POST', '/api/v1/attachments', raw=b'list', headers={'X-Filename': n, 'Content-Type': 'text/plain'})[
      'attachment']['id'] for n in ('draft.txt', 'cables.txt')]
    self.change(eid, 'gem', reason='Inventory', notes='Include spare leads', attachment_ids=files)
    self.change(eid, 'gem', reason='Inventory', attachment_ids=files[1:])   # one is taken away again at once
    c = self.show(390, 664)
    self.press(c, '.cal-day.is-today .cal-head')
    self.press(c, '.cal-panel .er-open')
    self.press(c, '.cal-read .news')
    self.says(c, '.his', 'changed the text, added cables.txt')
    self.assertEqual(self.text(c, '.his .why'), 'Inventory')
    self.press(c, '.his .c2')
    self.assertEqual(self.text(c, '.his .old .cal-text'), 'Collect cables')
    self.press(c, '.cal-read .edit')
    self.type_text(c, '.cal-write .name', 'Return full kit')
    self.give(c, ('inventory.txt', 'text/plain', 9))
    self.arrived(c, 2)
    self.press(c, '.cal-write [data-k=p]')
    self.press(c, '.cal-mark')
    self.save(c)
    entry = self.entry(eid)
    self.assertEqual((entry['title'], entry['scope'], entry['locked'], entry['important']), ('Return full kit', 'personal', 1, 1))
    self.assertEqual(entry['day_date'], (self.today-timedelta(days=2)).isoformat())
    self.assertEqual([f['filename'] for f in entry['attachments']], ['cables.txt', 'inventory.txt'])
    self.shown(c, '.cal-panel .er-open small')   # still in the list of today, with the day it comes from
    self.assertEqual(c.eval('__errs'), [])

  def test_the_list_waits_for_an_unfinished_word(self):
    eid = self.add('Return kit', scope='lyra')
    c = self.show(390, 844)
    self.press(c, '.cal-day.is-today .cal-head')
    field = '.cal-panel .add input'
    self.press(c, field)
    c.wait_for(f"document.activeElement === {node(field)}", timeout=5)
    lists = "performance.getEntriesByType('resource').filter(r => r.name.includes('/api/v1/calendar?')).length"
    before = c.eval(lists)
    c.send('Input.imeSetComposition', {'text': 'da', 'selectionStart': 2, 'selectionEnd': 2})
    self.change(eid, 'gem', title='Return full kit', reason='All of it')
    c.wait_for(f"{lists} > {before}", timeout=8)
    self.clock(c, 24, 5)   # not even a new day disturbs it
    self.send(c, '\u6253\u5370')
    self.assertEqual(c.eval(f"{node(field)}.value"), '\u6253\u5370')   # and not "da" before it
    self.says(c, '.cal-panel .er-open', 'Return full kit')
    self.assertEqual(c.eval(f"[{node(field)}.value, document.activeElement === {node(field)}]"), ['\u6253\u5370', True])
    self.clock(c, 24, 6)
    c.wait_for(f"!{node('.cal-day.is-today .cal-head')}.textContent.includes({J(' ' + str(self.today.day))})", timeout=5)
    self.assertEqual(c.eval(f"{node(field)}.value"), '\u6253\u5370')
    self.assertEqual(c.eval('__errs'), [])

  def test_final_input_without_compositionend_resumes_errand_updates(self):
    eid = self.add('Return kit', scope='lyra')
    c = self.show(390, 844)
    self.press(c, '.cal-day.is-today .cal-head')
    field = node('.cal-panel .add input')
    c.eval(f"""{field}.focus();
      {field}.dispatchEvent(new CompositionEvent('compositionstart', {{bubbles:true}}));
      {field}.dispatchEvent(new InputEvent('input', {{bubbles:true, isComposing:false}})); true""")
    self.change(eid, 'gem', title='Return full kit', reason='All of it')
    self.says(c, '.cal-panel .er-open', 'Return full kit')

  # === Parts and birthdays ===
  def test_a_part_moves_with_its_meeting_and_holds_its_edges(self):
    main, part = self.meeting()
    c = self.show(1440, 900)
    self.read(c, main, 'Exhibition')
    self.press(c, '.cal-read .edit')
    self.shown(c, '.cal-draft [data-part]')
    self.pull(c, '.cal-draft', 1)
    self.says(c, '.cal-when', '16:00\u201320:00')
    self.assertEqual(self.text(c, '.cal-draft [data-part] b'), '17:40')
    self.pull(c, '.cal-draft .dn', -4)
    self.says(c, '.cal-when', '16:00\u201318:35')   # not above the end of the part
    self.save(c)
    self.assertEqual([(e['start_minute'], e['end_minute']) for e in (self.entry(main), self.entry(part))], [(960, 1115), (1060, 1115)])
    # a new part is offered in the first free time, and stays inside its meeting
    self.press(c, '.cal-read .edit')
    self.press(c, '.cal-tools button:nth-of-type(2)')
    self.says(c, '.cal-when', '16:00\u201316:30')
    self.type_text(c, '.cal-write .name', 'Opening')
    self.press(c, '.cal-when')
    self.pick(c, 'To', '21:00')
    self.assertEqual(c.eval(f"{node('.cal-exact input[aria-label=To]')}.value"), '18:35')
    self.pick(c, 'To', '16:20')
    self.save(c)
    c.wait_for("[...document.querySelectorAll('.cal-read .part')].map(p => p.textContent).join() === '16:00Opening,17:40Lighting'", timeout=6)
    self.assertEqual(c.eval('__errs'), [])

  def test_parts_keep_their_times_when_only_the_start_changes_in_any_zone(self):
    away = {'UTC': 'Africa/Lagos', 'Asia/Shanghai': 'Asia/Tokyo'}[self.zone]   # one hour ahead, without summer time
    c = self.show(1440, 900)
    for zone, ahead in ((self.zone, 0), (away, 60)):
      with self.subTest(zone=zone):
        main = self.seed(title='Exhibition', timezone=zone, start_minute=900+ahead, end_minute=1140+ahead, notes=NOTES)
        part = self.seed(title='Lighting', timezone=zone, start_minute=1000+ahead, end_minute=1055+ahead, parent_id=main)
        before = self.entry(part)
        self.shown(c, block(main) + ' [data-part]')
        self.read(c, main, 'Exhibition')
        self.press(c, '.cal-read .edit')
        self.pull(c, '.cal-draft .up', -1)
        self.says(c, '.cal-when', '14:00\u201319:00')
        self.assertEqual(self.text(c, '.cal-draft [data-part] b'), '16:40')
        self.save(c)
        saved = self.entry(main)
        self.assertEqual((saved['timezone'], saved['start_minute'], saved['end_minute']), (zone, 840+ahead, 1140+ahead))
        self.assertEqual(self.entry(part), before)
        # the same with exact times; a start behind the part is refused in the sheet already
        self.press(c, '.cal-read .edit')
        self.press(c, '.cal-when')
        self.pick(c, 'From', '17:00')
        self.assertEqual(self.text(c, '.cal-draft [data-part] b'), '19:40')   # the end goes along, and the part
        self.pick(c, 'To', '19:00')
        self.says(c, '.cal-toast', '\u201cLighting\u201d does not fit')
        c.eval('__sent.length = 0; true')
        self.press(c, '.cal-save')
        self.shown(c, '.cal-write')
        self.assertEqual(c.eval('__sent'), [])
        self.pick(c, 'From', '16:30')
        self.pick(c, 'To', '19:00')
        self.says(c, '.cal-when', '16:30\u201319:00')
        self.assertEqual(self.text(c, '.cal-draft [data-part] b'), '16:40')
        self.save(c)
        self.assertEqual((self.entry(main)['start_minute'], self.entry(main)['end_minute']), (990+ahead, 1140+ahead))
        self.assertEqual(self.entry(part), before)
        self.change(main, 'gem', title='Vernissage', reason='Better word')   # the list comes again
        c.wait_for(f"{node(block(main) + ' .x')}?.textContent === 'Vernissage'", timeout=8)
        self.assertEqual(self.text(c, block(main) + ' [data-part] b'), '16:40')
        self.change(main, action='cancel')
        self.gone(c, block(main), 8)
    self.assertEqual(c.eval('__errs'), [])

  def test_a_private_part_that_stayed_behind_is_named_and_has_two_ways_out(self):
    main, part = self.meeting()
    before = self.entry(part)
    c = self.show(390, 844)
    self.shown(c, block(main) + ' [data-part]')
    for back in (True, False):
      self.change(main, 'gem', action='move', start_minute=780, end_minute=1020, reason='Another room')
      self.shown(c, '.cal-review button', 8)
      self.shown(c, block(part))   # in the day by itself, not lost
      if back:   # the Owner moves the meeting back by hand, and the part is in it again as it was
        self.press(c, block(main))
        self.press(c, '.cal-slip .edit')
        self.press(c, '.cal-when')
        self.pick(c, 'From', '15:00')
        self.save(c)
        self.gone(c, '.cal-review button', 8)
        self.shown(c, block(main) + ' [data-part]')
        self.gone(c, f'.cal-lane > {block(part)}')
        self.assertEqual(self.entry(part), before)
        self.key(c, 'Escape')
        self.gone(c, '.cal-slip')
    self.press(c, '.cal-review button')
    self.says(c, '.cal-read .left', 'The meeting is now at 13:00.')
    self.assertEqual(self.text(c, '.cal-read .left button'), 'Move it to 14:40')
    self.press(c, '.cal-read .left button')
    self.gone(c, '.cal-review button')
    self.shown(c, block(main) + ' [data-part]')
    moved = self.entry(part)
    self.assertEqual((moved['start_minute'], moved['parent_review']), (880, 0))
    self.change(main, 'gem', action='move', start_minute=600, end_minute=700, reason='A shorter one')
    self.shown(c, '.cal-review button', 8)
    self.press(c, '.cal-review button')
    self.shown(c, '.cal-read .left')
    self.press(c, '.cal-read .left button')   # it does not fit any more, so there is only one way
    self.gone(c, '.cal-review button')
    self.assertIsNone(self.entry(part)['parent_id'])
    self.shown(c, block(part))
    # a time by hand outside of the meeting makes it an entry of its own as well, and the sheet says who will see it
    other = self.seed(title='Catering', start_minute=610, end_minute=640, parent_id=main, locked=1)
    self.change(main, 'gem', action='move', start_minute=720, end_minute=820, reason='Later')
    self.shown(c, '.cal-review button', 8)
    self.press(c, '.cal-review button')
    self.press(c, '.cal-read .edit')
    self.says(c, '.cal-said', 'Senators do not see this part')
    self.press(c, '.cal-when')
    self.pick(c, 'From', '08:30')
    self.says(c, '.cal-said', 'Senators see only \u201cBusy\u201d')
    self.save(c)
    self.says(c, '.cal-toast', 'an entry of its own now')
    saved = self.entry(other)
    self.assertEqual((saved['parent_id'], saved['parent_review'], saved['start_minute'], saved['end_minute']), (None, 0, 510, 540))
    self.gone(c, '.cal-review button')
    self.assertEqual(c.eval('__errs'), [])

  def test_a_concurrent_birthday_date_change_merges_with_local_text(self):
    old, new = [(self.today + timedelta(days=n)).replace(year=1992).isoformat() for n in (2, 4)]
    eid = self.home.owner.call('POST', PATH, dict(title='Birthday', kind='birthday', day_date=old,
                                                timezone=self.zone))['entry']['id']
    c = self.show(1280, 720)
    self.press(c, f'.cal-co .open[data-up="{eid}"]')
    self.press(c, '.cal-slip .edit')
    self.type_text(c, '.cal-write textarea', 'Bring a card')
    self.change(eid, day_date=new)
    self.press(c, '.cal-save')
    self.says(c, '.cal-note', 'changed the time')
    self.press(c, '.cal-when')
    self.assertEqual(c.eval(f"{node('.cal-exact input')}.value"), (self.today + timedelta(days=4)).isoformat())
    self.save(c)
    saved = self.entry(eid)
    self.assertEqual((saved['day_date'], saved['notes']), (new, 'Bring a card'))

  def test_a_birthday_is_written_in_the_list_and_keeps_its_year(self):
    born = [(self.today + timedelta(days=n)).replace(year=1992).isoformat() for n in (5, 6)]
    ben = self.home.owner.call('POST', PATH, dict(title='Ben\u2019s birthday', kind='birthday', day_date=born[0],
                                                  timezone=self.zone))['entry']['id']
    self.add('\u674e\u96f7\u7684\u751f\u65e5', 3, 'birthday')
    self.add('Birthday of Dr. Ana Example', 3, 'birthday')
    c = self.show(1280, 720)
    self.assertEqual(self.text(c, self.day(3) + ' .cake'), '\u674e\u96f7, Dr. Ana')   # one name for each
    self.press(c, f'.cal-co .open[data-up="{ben}"]')
    self.press(c, '.cal-slip .edit')
    self.press(c, '.cal-when')
    self.pick(c, 'Day', (self.today + timedelta(days=6)).isoformat())
    self.save(c)
    self.assertEqual(self.entry(ben)['day_date'], born[1])
    self.press(c, '.cal-plus')
    self.type_text(c, '.cal-write .name', 'Ana\u2019s birthday')
    self.assertTrue(c.eval(f"{node('.cal-save')}.disabled"))   # it needs a day
    day, after = (self.today + timedelta(days=n) for n in (1, 2))
    self.pick(c, 'Day', day.isoformat())
    self.save(c)
    self.shown(c, self.day(1) + ' .cake')
    self.assertEqual(self.text(c, self.day(1) + ' .cake'), 'Ana')
    eid = c.eval(f"+{node('.cal-co .open')}.dataset.up")
    self.assertEqual((self.entry(eid)['kind'], self.entry(eid)['locked'], self.entry(eid)['day_date']), ('birthday', 1, day.isoformat()))
    self.press(c, '.cal-co .open')
    self.press(c, '.cal-slip .edit')
    self.press(c, '.cal-when')
    self.pick(c, 'Day', after.isoformat())
    self.press(c, '.cal-mark')
    self.save(c)
    self.shown(c, self.day(2) + ' .cake')
    self.assertEqual((self.entry(eid)['day_date'], self.entry(eid)['important']), (after.replace(year=day.year).isoformat(), 1))
    self.assertEqual(c.eval('__errs'), [])

  # === Phone, own page, side column, keys ===
  def test_phone_foot_month_completion_and_errand_editing(self):
    task = self.add('Check labels', -2, important=True)
    self.add('Post samples', 8, important=True)
    c = self.show(390, 844)
    self.press(c, '.cal-foot button')
    self.title(c, 'Post samples')
    self.press(c, '.cal-slip .edit')
    self.type_text(c, '.cal-write .name', 'Post prints')
    self.type_text(c, '.cal-write textarea', 'Double check')
    self.press(c, '.cal-mark')
    self.save(c)
    self.key(c, 'Escape')
    self.gone(c, '.cal-slip')
    self.press(c, '.cal-month')
    self.shown(c, '.cal-panel .cal-co .open')
    self.assertGreaterEqual(c.eval(f"{node('.cal-panel .cal-co .open')}.offsetHeight"), 44)
    self.press(c, '.cal-panel .cal-co .tk')
    c.wait_for(f"!{node('.cal-panel .cal-co .tk')} && {node('.cal-foot')}.hidden", timeout=7, diagnose=SAID)
    c.wait_for(f"{node('.cal-toast')}?.textContent.includes('Check labels')", timeout=5)
    self.assertEqual(self.entry(task)['status'], 'done')
    self.press(c, '.cal-toast button')
    self.shown(c, '.cal-panel .cal-co .tk')
    c.wait_for("!document.querySelector('dialog.calendar').hasAttribute('aria-busy')", timeout=5)
    self.assertEqual(self.entry(task)['status'], 'open')
    tasks = self.home.owner.call('GET', self.window + '&from=' + (self.today+timedelta(days=8)).isoformat())['entries']
    self.assertEqual([(e['title'], e['notes_preview'], e['important']) for e in tasks], [('Post prints', 'Double check', 0)])
    self.assertEqual(c.eval('__errs'), [])

  def test_standalone_calendar_private_file(self):
    import test_task542_e2e as webapp
    self.phone = True
    eid = self.seed(title='Checklist', notes='Review supplies', scope='personal',
                    source_conversation_id=self.senders[0][1])
    c = webapp.WebAppE2E.launch(self, '/app/calendar', True, 'light', 'navigator')
    self.press(c, block(eid))
    c.wait_for(f"{node('.cal-read .go')}?.textContent === 'Return to Lyra'", timeout=6)
    self.press(c, '.cal-read .edit')
    self.give(c, ('inventory.pdf', 'application/pdf', 9))
    self.arrived(c, 1)
    self.save(c)
    saved = self.entry(eid)
    self.assertEqual((saved['locked'], saved['attachments'][0]['filename'], saved['attachments'][0]['size_bytes']), (1, 'inventory.pdf', 9))
    for _ in range(3):
      self.key(c, 'Escape')
    self.assertTrue(c.eval("!!document.querySelector('dialog.calendar[open]')"))

  def test_resize_reload_keys_and_reset(self):
    c = self.show(1280, 720)
    width = f"{node('.cal-rail')}.offsetWidth"
    x, y, _, _ = _center(c, '.cal-divider')
    hand = Pointer(c, x, y)
    hand.to(x-120, y)
    hand.up()
    c.wait_for(f'{width} === 382', timeout=5)
    c.navigate(self.home.base + '/')
    self.loaded(c)
    self.open(c)
    self.assertEqual(c.eval(width), 382)
    c.eval(f"{node('.cal-divider')}.focus(); true")
    self.key(c, 'ArrowRight')
    self.assertEqual(c.eval(width), 366)
    c.eval(f"{node('.cal-divider')}.dispatchEvent(new MouseEvent('dblclick'))")
    self.assertEqual(c.eval(width), 262)
    self.assertEqual(c.eval('__errs'), [])

  def test_keys_reach_everything_and_escape_goes_one_step_back(self):
    main, _ = self.meeting()
    c = self.show(1440, 900)
    held = "(document.activeElement.dataset.part || document.activeElement.className || document.activeElement.tagName)"

    def walk(name, want, limit=9):
      for _ in range(limit):
        if want in c.eval(held):
          return
        self.key(c, name)
      self.assertIn(want, c.eval(held))

    c.eval(f"{node(block(main))}.focus(); true")
    self.key(c, 'Enter')
    self.shown(c, '.cal-read .part')
    c.wait_for(f"{held} === 'edit'", timeout=5, diagnose=held)
    walk('ArrowDown', c.eval(f"{node('.cal-read .part')}.dataset.part"))
    self.key(c, 'Enter')
    self.title(c, 'Lighting')
    walk('ArrowLeft', 'up1')
    self.key(c, 'Enter')
    self.title(c, 'Exhibition')
    walk('ArrowUp', 'edit')
    self.key(c, 'Enter')
    self.shown(c, '.cal-write')
    self.key(c, 'Escape')
    self.gone(c, '.cal-write')
    self.shown(c, '.cal-read')
    self.key(c, 'Escape')
    self.gone(c, '.cal-slip')
    self.assertIn('cal-b', c.eval(held))
    self.read(c, main, 'Exhibition')
    c.eval('document.activeElement.blur(); true')   # the same when nothing has the focus
    self.key(c, 'Escape')
    self.gone(c, '.cal-slip')
    self.assertTrue(c.eval("document.querySelector('dialog.calendar').open"))
    self.key(c, 'Escape')
    c.wait_for("!document.querySelector('dialog.calendar[open]')", timeout=5)
    self.assertEqual(c.eval('__errs'), [])

  def test_the_day_changes_without_losing_an_errand_that_is_half_written(self):
    line, today = ' .add input', "document.querySelector('.cal-day.is-today .cal-head').textContent"
    for size, root in (((1280, 720), '.cal-rail'), ((390, 844), '.cal-panel')):
      for ahead in (0, 3):   # the list of today goes on in the one of tomorrow, the list of a later day stays
        with self.subTest(size=size, ahead=ahead):
          c = self.show(*size)
          if ahead or root == '.cal-panel':
            c.eval(f"document.querySelector('.cal-day[data-d=\"{self.number(ahead)}\"] .cal-head').click(); true")
          self.press(c, root + line)
          self.send(c, 'Order new fra')
          self.clock(c, 24, 5)
          c.wait_for(f"{today}.includes({J(' ' + str((self.today+timedelta(days=1)).day))})", timeout=5, diagnose=today)
          self.assertEqual(c.eval(f"{node(root + line)}.value"), 'Order new fra')
          self.send(c, 'mes')
          self.key(c, 'Enter')
          self.says(c, root + ' .er-open', 'Order new frames')
          with self.home.app.db.tx() as t:
            found = [r[0] for r in t.execute("SELECT day_date FROM calendar_entries WHERE title='Order new frames'")]
            t.execute("DELETE FROM calendar_entries WHERE title='Order new frames'")
          self.assertEqual(found, [(self.today+timedelta(days=ahead or 1)).isoformat()])
          self.assertEqual(c.eval('__errs'), [])

  def test_small_controls_have_room_for_a_finger_and_a_ring_of_their_own(self):
    main, _ = self.meeting(important=True)
    self.add('Collect proofs')
    c = self.show(390, 844)
    # the height and width of the area around the middle of a control in which a finger hits it
    room = """(selector => { const n = document.querySelector(selector); if (!n) throw new Error('missing ' + selector); n.scrollIntoView({block: 'center'});
      const r = n.getBoundingClientRect(), x = (r.left + r.right) / 2, y = (r.top + r.bottom) / 2, size = [1, 1];
      const mine = (a, b) => { const e = document.elementFromPoint(a, b); return !!e && (e === n || n.contains(e)); };
      for (const way of [-1, 1]) { let i = 1; while (i < 60 && mine(x + way*i, y)) i++; size[0] += i - 1;
        let j = 1; while (j < 60 && mine(x, y + way*j)) j++; size[1] += j - 1; }
      return size; })(%s)"""
    self.read(c, main, 'Exhibition')
    self.press(c, '.cal-read .edit')
    self.give(c, ('Plan.pdf', 'application/pdf', 900), ('Bill.pdf', 'application/pdf', 900))
    self.arrived(c, 2)
    self.assertGreaterEqual(c.eval(room % J('.cal-chip button'))[0], 44)
    self.save(c)
    self.shown(c, '.cal-read .cal-file')
    self.change(main, 'gem', notes=NOTES + '\n\nSweep the floor.', reason='One more thing')
    self.shown(c, '.cal-read .news')
    for selector in ('.cal-read .news', '.cal-read .cal-file', '.cal-read .part', '.cal-read .edit', '.cal-read .lock button'):
      self.assertGreaterEqual(min(c.eval(room % J(selector))), 43, selector)
    self.press(c, '.cal-read .news')
    self.shown(c, '.cal-read .c2')
    for selector in ('.cal-read .news', '.cal-read .c2'):
      self.assertGreaterEqual(min(c.eval(room % J(selector))), 43, selector)
    self.key(c, 'Escape')
    self.gone(c, '.cal-slip')
    # the ring of a check box lies around the box, not across the words beside it
    self.press(c, '.cal-day.is-today .cal-head')
    self.shown(c, '.cal-panel .er1')
    ring = c.eval("""(() => { const n = document.querySelector('.cal-panel .er1'); n.focus({focusVisible: true});
      const bx = getComputedStyle(n.querySelector('.bx')); return [getComputedStyle(n).outlineStyle, bx.outlineStyle, bx.outlineWidth]; })()""")
    self.assertEqual(ring, ['none', 'solid', '2px'])
    self.assertEqual(c.eval('__errs'), [])

  def test_the_mark_for_now_is_whole_at_the_first_hour(self):
    c = self.show(1440, 900)
    for minute in (0, 3, 40):
      self.clock(c, 8, minute)
      gap = c.eval("(() => { const n = document.querySelector('.cal-hours .is-now'), r = n.getBoundingClientRect(); return n.hidden ? null"
                   " : [n.textContent, r.top - n.parentNode.getBoundingClientRect().top] })()")
      self.assertEqual(gap[0], f'08:{minute:02d}')
      self.assertGreater(gap[1], -.5)

  def test_arrows_reach_the_month_and_its_list_in_a_narrow_window(self):
    """A narrow window of a computer has the layout of a phone, with keys and a mouse."""
    self.example()
    c = self.show(1280, 720)
    self.resize(c, 600, 820, mobile=False)
    self.gone(c, '.cal-rail > *')
    inside = "!!document.activeElement.closest('.cal-panel')"
    label = "(document.activeElement.getAttribute('aria-label') || document.activeElement.textContent)"

    def walk(name, want, limit=30):
      for _ in range(limit):
        if want in c.eval(label):
          return
        self.key(c, name)
        self.assertTrue(c.eval(inside), c.eval(label))
      self.assertIn(want, c.eval(label))

    c.eval(f"{node('.cal-month')}.focus(); true")
    self.key(c, 'Enter')
    self.shown(c, '.cal-panel')
    self.assertEqual(c.eval("document.activeElement.className.split(' ')[0]"), 'td')
    walk('ArrowDown', 'Submit artwork')
    self.key(c, 'Enter')
    self.title(c, 'Submit artwork')
    self.key(c, 'Escape')
    self.gone(c, '.cal-slip')
    self.assertIn('Submit artwork', c.eval(label))
    walk('ArrowUp', 'New birthday')
    self.key(c, 'Enter')
    self.shown(c, '.cal-write')
    self.key(c, 'Escape')
    self.gone(c, '.cal-write')
    self.assertEqual(c.eval(label), 'New birthday')
    self.key(c, 'Escape')
    self.gone(c, '.cal-panel')
    self.assertIn('cal-month', c.eval('document.activeElement.className'))
    # opened with the mouse, or with the focus nowhere: the arrows still go into the panel and not behind it
    for start in ("document.querySelector('.cal-month')", "document.querySelector('.cal-day.on .cal-head')", 'null'):
      self.press(c, '.cal-month')
      self.shown(c, '.cal-panel')
      c.eval(f"(n => n ? n.focus() : document.activeElement.blur())({start}); true")
      self.key(c, 'ArrowDown')
      self.assertTrue(c.eval(inside), start)
      self.key(c, 'Escape')
      self.gone(c, '.cal-panel')
    self.assertEqual(c.eval('__errs'), [])


if __name__ == '__main__':
  unittest.main()
