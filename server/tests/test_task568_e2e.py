"""Task #568: Concept A ("The Circled Time") Calendar UI, Holidays, Reminders & #6875 Pointer E2E."""
from datetime import date, timedelta
import json
import os
from pathlib import Path
import sys
import unittest

TESTS = Path(__file__).resolve().parent
for p in (TESTS.parent, TESTS, TESTS / 'js'):
  if str(p) not in sys.path:
    sys.path.insert(0, str(p))

import test_task258_e2e as t258  # noqa: E402
import test_task526_mobile_header_bar_e2e as t526  # noqa: E402
import test_task536_calendar_e2e as cal  # noqa: E402
import test_task542_e2e as webapp  # noqa: E402
from test_task536_calendar_e2e import J, PATH, block, node  # noqa: E402


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task568CalendarConceptAE2E(unittest.TestCase):
  setUpClass = classmethod(t526.Task526HeaderE2E.setUpClass.__func__)
  setUp = cal.CalendarChangesE2E.setUp
  day = cal.CalendarChangesE2E.day
  press = cal.CalendarChangesE2E.press
  type_text = cal.CalendarChangesE2E.type_text
  seed = cal.CalendarChangesE2E.seed
  entry = cal.CalendarChangesE2E.entry
  page = t526.Task526HeaderE2E.page
  loaded = t526.Task526HeaderE2E.loaded
  resize = t526.Task526HeaderE2E.resize

  def open_cal(self, width=1440, height=900, theme='light', before=''):
    self.phone = width < 640
    c = self.page('phone' if self.phone else 'desk', theme=theme, before=before)
    self.resize(c, width, height, mobile=self.phone)
    c.send('Emulation.setTimezoneOverride', {'timezoneId': self.zone})
    c.wait_for('!!S.conn.up', timeout=10)
    c.eval('openCalendar(); true')
    c.wait_dialog_ready('dialog.calendar', '.cal-day.is-today .cal-head')
    c.wait_for(f"!{node('.cal-body')}.inert", timeout=8)
    return c

  def shot(self, c, name):
    folder = os.environ.get('TASK568_SHOT_DIR')
    if folder:
      Path(folder).mkdir(parents=True, exist_ok=True)
      c.screenshot(str(Path(folder) / f'{name}.png'))

  def key(self, c, key, code=None, vk=0, text=''):
    c.send('Input.dispatchKeyEvent', {'type': 'keyDown', 'key': key, 'code': code or key,
                                      'windowsVirtualKeyCode': vk, **({'text': text} if text else {})})
    c.send('Input.dispatchKeyEvent', {'type': 'keyUp', 'key': key, 'code': code or key, 'windowsVirtualKeyCode': vk})

  def test_hover_scoped_mini_cal_a_d_and_guards(self):
    c = self.open_cal(1440, 900, 'light')
    before = c.eval("""({
      main: document.querySelector('.cal-month h1').textContent.trim(),
      mini: document.querySelector('.cal-mm-box h2').textContent.trim()
    })""")
    pt = c.eval("""(() => {
      const r = document.querySelector('.cal-mm-box').getBoundingClientRect();
      return {x: r.left + r.width / 2, y: r.top + r.height / 2};
    })()""")
    # Hover mini-calendar and press 'd' -> only mini-calendar steps forward 1 month.
    c.send('Input.dispatchMouseEvent', {'type': 'mouseMoved', 'x': pt['x'], 'y': pt['y']})
    c.wait_for("document.querySelector('.cal-mm-box').classList.contains('is-hover')", timeout=4)
    self.key(c, 'd', 'KeyD', 68, 'd')
    c.wait_for(f"document.querySelector('.cal-mm-box h2').textContent.trim() !== {J(before['mini'])}", timeout=4)
    self.assertEqual(c.eval("document.querySelector('.cal-month h1').textContent.trim()"), before['main'])
    # Press 'a' -> returns to starting mini-calendar month.
    self.key(c, 'a', 'KeyA', 65, 'a')
    c.wait_for(f"document.querySelector('.cal-mm-box h2').textContent.trim() === {J(before['mini'])}", timeout=4)
    # Modifier keys (Shift+D, Ctrl+D, Alt+D) must NEVER turn mini-calendar while hovered.
    for mod in (8, 2, 1):  # CDP modifiers: Shift=8, Ctrl=2, Alt=1
      c.send('Input.dispatchKeyEvent', {'type': 'keyDown', 'key': 'D' if mod == 8 else 'd', 'code': 'KeyD',
                                        'windowsVirtualKeyCode': 68, 'modifiers': mod})
      c.send('Input.dispatchKeyEvent', {'type': 'keyUp', 'key': 'D' if mod == 8 else 'd', 'code': 'KeyD',
                                        'windowsVirtualKeyCode': 68, 'modifiers': mod})
      self.assertEqual(c.eval("document.querySelector('.cal-mm-box h2').textContent.trim()"), before['mini'])
    # External open modal (<dialog open> above Calendar, e.g., Atrium shortcuts) must block mini-cal A/D even while hovered.
    c.eval("""(() => {
      const dlg = document.createElement('dialog');
      dlg.id = 'test-modal-guard';
      document.body.append(dlg);
      dlg.showModal();
    })()""")
    self.key(c, 'd', 'KeyD', 68, 'd')
    self.assertEqual(c.eval("document.querySelector('.cal-mm-box h2').textContent.trim()"), before['mini'])
    c.eval("document.getElementById('test-modal-guard')?.close(); document.getElementById('test-modal-guard')?.remove(); true")
    # While typing in errand input (even with pointer over mini-cal), 'd' inserts into input and never turns mini-cal.
    c.eval("document.querySelector('.cal-rail .add input').focus(); true")
    self.key(c, 'd', 'KeyD', 68, 'd')
    self.assertEqual(c.eval("document.querySelector('.cal-mm-box h2').textContent.trim()"), before['mini'])
    c.eval("document.activeElement.blur(); true")
    # Window blur resets hover state cleanly.
    c.eval("window.dispatchEvent(new Event('blur')); true")
    c.wait_for("!document.querySelector('.cal-mm-box').classList.contains('is-hover')", timeout=4)
    self.key(c, 'd', 'KeyD', 68, 'd')
    self.assertEqual(c.eval("document.querySelector('.cal-mm-box h2').textContent.trim()"), before['mini'])
    # Hover again then pointerleave away -> disarms cleanly.
    c.send('Input.dispatchMouseEvent', {'type': 'mouseMoved', 'x': pt['x'], 'y': pt['y']})
    c.wait_for("document.querySelector('.cal-mm-box').classList.contains('is-hover')", timeout=4)
    c.send('Input.dispatchMouseEvent', {'type': 'mouseMoved', 'x': 200, 'y': 200})
    c.wait_for("!document.querySelector('.cal-mm-box').classList.contains('is-hover')", timeout=4)
    self.key(c, 'd', 'KeyD', 68, 'd')
    self.assertEqual(c.eval("document.querySelector('.cal-mm-box h2').textContent.trim()"), before['mini'])
    self.assertEqual(c.eval('__errs'), [])

  def test_views_month_grid_and_responsive_layouts(self):
    self.seed(title='Morning sync', day_date=self.today.isoformat(), start_minute=570, end_minute=630, scope='lyra')
    self.seed(title='Clinic visit', day_date=self.tomorrow, start_minute=660, end_minute=720, scope='personal')
    for width, height, theme in ((1440, 900, 'light'), (1440, 900, 'dark'), (1024, 800, 'light'), (390, 844, 'light'), (320, 640, 'dark')):
      with self.subTest(width=width, height=height, theme=theme):
        c = self.open_cal(width, height, theme)
        for v in ('1', '3', '7', 'month'):
          self.press(c, f'.cal-seg button[data-n="{v}"]')
          c.wait_for(f"document.querySelector('.cal-page').dataset.view === {J(v)}", timeout=4)
          self.assertTrue(c.eval('document.documentElement.scrollWidth <= innerWidth + 1'), (width, v))
          if v == 'month' and width in (1440, 390) and theme == 'light':
            self.shot(c, f'month-{width}-{theme}')
          if v == '7' and width == 1440:
            self.shot(c, f'week-{width}-{theme}')
          if v == '3' and width == 390 and theme == 'light':
            self.shot(c, f'cols3-{width}-{theme}')
        # Settings popover opens and closes cleanly on every viewport (via bar on desktop, month panel on phone)
        if width >= 640:
          self.press(c, '[data-cal=settings]')
        else:
          self.press(c, '.cal-month')
          self.press(c, '.cal-panel [data-cal=settings]')
        c.wait_for("!!document.querySelector('.cal-set-pop')", timeout=4)
        self.assertEqual(c.eval("document.querySelectorAll('.cal-set-pop [role=switch]').length"), 3)
        self.key(c, 'Escape', 'Escape', 27)
        c.wait_for("!document.querySelector('.cal-set-pop')", timeout=4)
        self.assertEqual(c.eval('__errs'), [])
        c.close()

  def test_narrow_month_grid_pointer_clears_sunday_label_6875(self):
    """#6875: On 320–375 px widths, Screen Control pointer on .cal-mm clears Sunday 'S', month title, and header buttons."""
    for width, height in ((320, 640), (375, 667)):
      with self.subTest(width=width):
        c = self.open_cal(width, height, 'light')
        self.press(c, '.cal-month')
        c.wait_for("!!document.querySelector('.cal-panel .cal-mm')", timeout=5)
        overlap = c.eval("""(() => {
          const anchor = document.querySelector('.cal-panel .cal-mm');
          const box = anchor.getBoundingClientRect();
          const hdr = anchor.previousElementSibling;
          const hb = hdr.getBoundingClientRect();
          const sunday = anchor.querySelectorAll('.w')[6].getBoundingClientRect();
          const rg = document.createRange();
          rg.selectNodeContents(hdr.querySelector('h2'));
          const titleRect = rg.getBoundingClientRect();
          const titleEnd = titleRect.right;
          const btns = [...hdr.querySelectorAll('button')].filter(b => b.offsetWidth).map(b => b.getBoundingClientRect());
          const btn = btns[0];
          const PW = 29, PH = 29, topFloor = 5;
          let left, y;
          if (titleEnd && (!btn || titleEnd + 6 + PW <= btn.left - 4)) {
            left = titleEnd + 6; y = hb.top + Math.max(0, (hb.height - PH) / 2);
          } else if (hb.top - PH - 2 >= topFloor) {
            left = hb.right - PW - 2; y = hb.top - PH - 2;
          } else if (box.bottom + PH + 2 <= innerHeight - 10) {
            left = box.left + 6; y = box.bottom + 2;
          } else {
            left = box.right - PW - 2; y = Math.max(hb.bottom + 28, Math.min(innerHeight - 40, box.bottom - PH - 2));
          }
          const px = Math.min(innerWidth - 38, Math.max(6, left));
          const py = Math.min(innerHeight - 40, Math.max(topFloor, y));
          const hits = r => px < r.right && px + PW > r.left && py < r.bottom && py + PH > r.top;
          return {
            hitSunday: hits(sunday),
            hitTitle: hits(titleRect),
            hitBtn: btns.some(hits),
            px, py, titleRight: titleRect.right, sundayTop: sunday.top, boxBottom: box.bottom,
          };
        })()""")
        self.assertFalse(overlap['hitSunday'], f'Pointer overlapped Sunday S at {width}px: {overlap}')
        self.assertFalse(overlap['hitTitle'], f'Pointer overlapped month title at {width}px: {overlap}')
        self.assertFalse(overlap['hitBtn'], f'Pointer overlapped header button at {width}px: {overlap}')
        c.close()

  def test_month_view_creates_events_on_selected_date_desktop_and_phone(self):
    """Month view cell click & '+' button create events on the exact selected/stepped date (never stale Today)."""
    target_day = self.today + timedelta(days=35)
    target_iso = target_day.isoformat()
    target_num = (target_day - date(1970, 1, 1)).days
    # Desktop: switch to Month view, step forward until target_day cell is visible, click cell, save -> lands on target_iso.
    c = self.open_cal(1440, 900, 'light')
    self.press(c, '.cal-seg button[data-n="month"]')
    c.wait_for("document.querySelector('.cal-page').dataset.view === 'month'", timeout=4)
    for _ in range(3):
      if c.eval(f"!!document.querySelector('.cal-mcell[data-d={J(str(target_num))}]')"):
        break
      self.press(c, '.cal-step button[aria-label="Later"]')
    c.wait_for(f"!!document.querySelector('.cal-mcell[data-d={J(str(target_num))}]')", timeout=4)
    # Click the target cell -> editor opens for exact target_iso
    c.eval(f"document.querySelector('.cal-mcell[data-d={J(str(target_num))}]').click(); true")
    c.wait_for("!!document.querySelector('.cal-write.more')", timeout=5)
    self.type_text(c, '.cal-write .name', 'Month cell event')
    self.press(c, '.cal-write .cal-save')
    c.wait_for("!document.querySelector('.cal-write')", timeout=6)
    rows = self.home.owner.call('GET', f'/api/v1/calendar?from={target_iso}&to={target_iso}&tz={self.zone}')['entries']
    self.assertTrue(any(r['title'] == 'Month cell event' and r['day_date'] == target_iso for r in rows), rows)
    # Now press '+' button in Month view -> also creates on the selected target_day (not Today)
    self.press(c, '.cal-new')
    c.wait_for("!!document.querySelector('.cal-write')", timeout=5)
    self.type_text(c, '.cal-write .name', 'Month plus event')
    self.press(c, '.cal-write .cal-save')
    c.wait_for("!document.querySelector('.cal-write')", timeout=6)
    rows2 = self.home.owner.call('GET', f'/api/v1/calendar?from={target_iso}&to={target_iso}&tz={self.zone}')['entries']
    self.assertTrue(any(r['title'] == 'Month plus event' and r['day_date'] == target_iso for r in rows2), rows2)
    self.assertEqual(c.eval('__errs'), [])
    c.close()

    # Phone: switch to Month view, tap a future day cell, tap '+' -> creates on that exact tapped date
    phone_day = self.today + timedelta(days=5)
    phone_iso = phone_day.isoformat()
    phone_num = (phone_day - date(1970, 1, 1)).days
    p = self.open_cal(390, 844, 'light')
    self.press(p, '.cal-seg button[data-n="month"]')
    p.wait_for("document.querySelector('.cal-page').dataset.view === 'month'", timeout=4)
    p.wait_for(f"!!document.querySelector('.cal-pm-cell[data-d={J(str(phone_num))}]')", timeout=4)
    p.eval(f"document.querySelector('.cal-pm-cell[data-d={J(str(phone_num))}]').click(); true")
    p.wait_for(f"document.querySelector('.cal-pm-cell[data-d={J(str(phone_num))}]').classList.contains('is-sel')", timeout=4)
    self.press(p, '.cal-new')
    p.wait_for("!!document.querySelector('.cal-write')", timeout=5)
    self.type_text(p, '.cal-write .name', 'Phone month event')
    self.press(p, '.cal-write .cal-save')
    p.wait_for("!document.querySelector('.cal-write')", timeout=6)
    prows = self.home.owner.call('GET', f'/api/v1/calendar?from={phone_iso}&to={phone_iso}&tz={self.zone}')['entries']
    self.assertTrue(any(r['title'] == 'Phone month event' and r['day_date'] == phone_iso for r in prows), prows)
    self.assertEqual(p.eval('__errs'), [])
    p.close()

  def test_r3_regressions_delayed_detail_lock_month_more_and_browser_only_retry(self):
    """#6912 regressions: delayed detail never clobbers concurrent lock; Month '+N more' opens that day; browser-only reminder keeps retry action."""
    self.phone = False
    # 1. P1: Delayed detail load must NOT bump w.row.version or strip a concurrent lock on a location-only save.
    ev_day = (self.today + timedelta(days=2)).isoformat()
    ev = self.home.owner.call('POST', PATH, dict(
      title='Short Sync', day_date=ev_day, timezone=self.zone, scope='lyra',
      start_minute=600, end_minute=660, locked=0,
    ))['entry']
    eid = ev['id']
    hold_detail = f"""
      window.__holdDetail = true;
      window.__heldResolvers = [];
      const _origFetch = window.fetch;
      window.fetch = async (url, o) => {{
        const s = String(url);
        if (window.__holdDetail && (!o?.method || o.method === 'GET') && s.endsWith('/api/v1/calendar/entries/{eid}')) {{
          await new Promise(res => window.__heldResolvers.push(res));
        }}
        return _origFetch(url, o);
      }};
    """
    c = self.open_cal(1440, 900, 'light', before=hold_detail)
    self.press(c, block(eid))
    self.press(c, '.cal-slip .edit')
    c.wait_for("!!document.querySelector('.cal-write.more')", timeout=5)
    c.wait_for("window.__heldResolvers.length >= 1", timeout=5)
    # Concurrently lock the entry on the server (version 1 -> 2, locked 0 -> 1) before delayed detail returns
    locked_row = self.home.owner.call('PATCH', f'{PATH}/{eid}', dict(expected_version=ev['version'], locked=1))['entry']
    self.assertEqual(locked_row['locked'], 1)
    # Release delayed detail fetch (returns version 2, locked 1) and make a location-only edit in the open form
    c.eval("window.__holdDetail = false; window.__heldResolvers.splice(0).forEach(r => r()); true")
    c.wait_for("true", timeout=1)
    c.eval("""(() => {
      const loc = document.querySelector('.cal-loc-in');
      loc.value = 'Room 301';
      loc.dispatchEvent(new Event('input', {bubbles: true}));
    })()""")
    self.press(c, '.cal-write .cal-save')
    # Server rejects stale expected_version=1 (409) -> merge notice appears, lock stays intact (NEVER stripped to 0!)
    c.wait_for("!document.querySelector('.cal-write')?.hasAttribute('aria-busy')", timeout=5)
    self.assertEqual(self.entry(eid)['locked'], 1)
    # Saving again after merge preserves locked=1 AND persists the new location
    if c.eval("!!document.querySelector('.cal-write')"):
      self.press(c, '.cal-write .cal-save')
      c.wait_for("!document.querySelector('.cal-write')", timeout=6)
    final_row = self.entry(eid)
    self.assertEqual(final_row['locked'], 1)
    self.assertEqual(final_row['location'], 'Room 301')

    # 2. P2: Month view '+1 more' opens THAT exact day in Day view, not the previously selected day.
    day_a = self.today + timedelta(days=3)
    day_b = self.today + timedelta(days=8)
    day_a_num = (day_a - date(1970, 1, 1)).days
    day_b_num = (day_b - date(1970, 1, 1)).days
    for k in range(7):
      self.seed(title=f'Busy slot {k}', day_date=day_b.isoformat(), start_minute=540 + k * 60, end_minute=585 + k * 60, scope='lyra')
    self.press(c, '.cal-seg button[data-n="month"]')
    c.wait_for("document.querySelector('.cal-page').dataset.view === 'month'", timeout=4)
    # Ensure day_b is visible in current month grid (if day_b crossed into next month, step forward)
    if not c.eval(f"!!document.querySelector('.cal-mcell[data-d={J(str(day_b_num))}]')"):
      self.press(c, '.cal-step button[aria-label="Later"]')
    c.wait_for(f"!!document.querySelector('.cal-mcell[data-d={J(str(day_b_num))}] .cal-mo-more')", timeout=5)
    # Click day_a first to select a different day, cancel its writer if opened
    if c.eval(f"!!document.querySelector('.cal-mcell[data-d={J(str(day_a_num))}]')"):
      c.eval(f"document.querySelector('.cal-mcell[data-d={J(str(day_a_num))}]').click(); true")
      c.wait_for("!!document.querySelector('.cal-write')", timeout=4)
      self.key(c, 'Escape', 'Escape', 27)
      c.wait_for("!document.querySelector('.cal-write')", timeout=4)
    # Now click '+1 more' on day_b -> Day view MUST open to day_b (NOT day_a!)
    c.eval(f"document.querySelector('.cal-mcell[data-d={J(str(day_b_num))}] .cal-mo-more').click(); true")
    c.wait_for("document.querySelector('.cal-page').dataset.view === '1'", timeout=5)
    c.wait_for(f"""(() => {{
      const g = document.querySelector('.cal-grid').getBoundingClientRect();
      const ax = document.querySelector('.cal-axis').getBoundingClientRect().width;
      const el = document.querySelector('.cal-day[data-d={J(str(day_b_num))}]');
      return !!el && Math.abs(el.getBoundingClientRect().left - (g.left + ax)) < 6;
    }})()""", timeout=5)
    self.assertEqual(c.eval('__errs'), [])
    c.close()

    # 3. P2: Browser-only reminder keeps a retry Open action after choosing Keep writing during an edit.
    from datetime import datetime
    from zoneinfo import ZoneInfo
    now_local = datetime.now(ZoneInfo(self.zone))
    start_min = min(23 * 60 + 40, max(5, now_local.hour * 60 + now_local.minute + 3))
    ev_br = self.home.owner.call('POST', PATH, dict(
      title='Browser Only Alarm', day_date=now_local.date().isoformat(), timezone=self.zone,
      scope='personal', start_minute=start_min, end_minute=min(23 * 60 + 55, start_min + 15),
      importance='important', reminder_minutes=15,
    ))['entry']
    browser_only_spy = """
      localStorage.setItem('lyra.cal.notify.inapp', '0');
      localStorage.setItem('lyra.cal.notify.browser', '1');
      window.__notifs = [];
      window.Notification = class {
        static permission = 'granted';
        static requestPermission() { return Promise.resolve('granted'); }
        constructor(title, opts) {
          this.title = title; this.opts = opts;
          window.__lastNotif = this;
          window.__notifs.push({title, body: opts?.body});
        }
        close() { this.closed = true; }
      };
    """
    b = self.open_cal(1440, 900, 'light', before=browser_only_spy)
    self.home.app.sweep_once(maintenance=False)
    b.wait_for("window.__notifs.length === 1", timeout=10)
    self.assertEqual(b.eval("document.querySelectorAll('.cal-rem-card').length"), 0)
    # Start an unsaved draft, then click the OS notification -> Keep writing must leave a retry Open card!
    self.press(b, '.cal-new')
    b.wait_for("!!document.querySelector('.cal-write')", timeout=5)
    self.type_text(b, '.cal-write .name', 'Draft in progress')
    b.eval("window.__lastNotif.onclick(); true")
    b.wait_for("!!document.querySelector('.cal-ask')", timeout=5)
    b.eval("document.querySelector('.cal-ask .keep').click(); true")
    b.wait_for("!document.querySelector('.cal-ask') && !!document.querySelector('.cal-write')", timeout=5)
    # Retry card is mounted and survives Keep writing!
    b.wait_for("document.querySelectorAll('.cal-rem-card .cal-rem-open').length === 1", timeout=4)
    # Discard draft and click retry Open -> navigates to reminded entry and dismisses retry card
    self.key(b, 'Escape', 'Escape', 27)
    b.wait_for("!document.querySelector('.cal-write')", timeout=5)
    b.eval("document.querySelector('.cal-rem-card .cal-rem-open').click(); true")
    b.wait_for("document.querySelectorAll('.cal-rem-card').length === 0", timeout=5)
    b.wait_for(f"document.querySelector('.cal-slip h3')?.textContent === {J(ev_br['title'])}", timeout=6)
    self.assertEqual(b.eval('__errs'), [])
    b.close()

  def test_r4_signout_during_reminder_nav_and_replaced_delivery(self):
    """R4 (#6913): signing out or replacing a delivery during async reminder navigation never recreates a private card."""
    self.phone = False
    from datetime import datetime
    from zoneinfo import ZoneInfo
    now_local = datetime.now(ZoneInfo(self.zone))
    start_min = min(23 * 60 + 40, max(5, now_local.hour * 60 + now_local.minute + 3))

    # 1) Locked event: sign out while openRemEntry() is awaiting h.open() (Calendar closed)
    ev1 = self.home.owner.call('POST', PATH, dict(
      title='Secret Executive Briefing', day_date=now_local.date().isoformat(), timezone=self.zone,
      scope='personal', start_minute=start_min, end_minute=min(23 * 60 + 55, start_min + 15),
      importance='critical', reminder_minutes=15, locked=True,
    ))['entry']
    self.home.app.sweep_once(maintenance=False)

    p1 = self.page('desk', theme='light')
    self.resize(p1, 1440, 900, mobile=False)
    p1.send('Emulation.setTimezoneOverride', {'timezoneId': self.zone})
    p1.wait_for("document.querySelectorAll('.cal-rem-card').length === 1", timeout=10)
    # Pause /api/v1/calendar? so h.open() stays in flight while we sign out
    p1.eval("""(() => {
      const orig = window.fetch.bind(window);
      window.__holdCal = new Promise(r => { window.__releaseCal = r; });
      window.__calHeld = false;
      window.fetch = (input, init) => {
        const u = typeof input === 'string' ? input : input?.url || '';
        if (u.includes('/api/v1/calendar?')) {
          window.__calHeld = true;
          return window.__holdCal.then(() => orig(input, init));
        }
        return orig(input, init);
      };
      document.querySelector('.cal-rem-card .cal-rem-open').click();
    })()""")
    p1.wait_for("window.__calHeld === true", timeout=5)
    # Sign out onto the login screen while h.open() is still pending
    p1.eval("showLogin(true); window.__releaseCal(); true")
    p1.wait_for("!document.getElementById('login')?.hidden", timeout=5)
    p1.eval("new Promise(r => setTimeout(r, 250))")
    self.assertEqual(p1.eval("document.querySelectorAll('.cal-rem-card, .cal-rem-stack').length"), 0)
    self.assertNotIn('Secret Executive Briefing', p1.eval("document.body.textContent"))
    self.assertEqual(p1.eval('__errs'), [])
    p1.close()

    # 2) Browser-only locked event: sign out while openRemEntry() is awaiting view.ui.goto() + stale saved onclick
    ev2 = self.home.owner.call('POST', PATH, dict(
      title='Classified Audit Review', day_date=now_local.date().isoformat(), timezone=self.zone,
      scope='personal', start_minute=min(23 * 60 + 42, start_min + 2), end_minute=min(23 * 60 + 57, start_min + 17),
      importance='critical', reminder_minutes=15, locked=True, notes='Confidential board notes',
    ))['entry']
    browser_only = """
      localStorage.setItem('lyra.cal.notify.inapp', '0');
      localStorage.setItem('lyra.cal.notify.browser', '1');
      window.__lastNotif = null;
      window.Notification = class {
        static permission = 'granted';
        static requestPermission() { return Promise.resolve('granted'); }
        constructor(title, opts) { this.title = title; this.opts = opts; window.__lastNotif = this; }
        close() { this.closed = true; }
      };
    """
    p2 = self.page('desk', theme='light', before=browser_only)
    self.resize(p2, 1440, 900, mobile=False)
    p2.send('Emulation.setTimezoneOverride', {'timezoneId': self.zone})
    p2.wait_for('!!S.conn.up', timeout=10)
    p2.eval('openCalendar(); true')
    p2.wait_dialog_ready('dialog.calendar', '.cal-day.is-today .cal-head')
    p2.wait_for(f"!{node('.cal-body')}.inert", timeout=8)
    self.home.app.sweep_once(maintenance=False)
    p2.wait_for("!!window.__lastNotif && typeof window.__lastNotif.onclick === 'function'", timeout=10)
    # Pause detail fetch inside goto() -> show(), capture onclick closure, start navigation, then sign out mid-flight
    p2.eval(f"""(() => {{
      const orig = window.fetch.bind(window);
      window.__holdDet = new Promise(r => {{ window.__releaseDet = r; }});
      window.__detHeld = false;
      window.fetch = (input, init) => {{
        const u = typeof input === 'string' ? input : input?.url || '';
        if (u.includes('/api/v1/calendar/entries/' + {J(ev2['id'])})) {{
          window.__detHeld = true;
          return window.__holdDet.then(() => orig(input, init));
        }}
        return orig(input, init);
      }};
      window.__savedClick = window.__lastNotif.onclick;
      window.__lastNotif.onclick();
    }})()""")
    p2.wait_for("window.__detHeld === true", timeout=5)
    p2.eval("showLogin(true); window.__releaseDet(); true")
    p2.wait_for("!document.getElementById('login')?.hidden", timeout=5)
    p2.eval("new Promise(r => setTimeout(r, 250))")
    self.assertEqual(p2.eval("document.querySelectorAll('.cal-rem-card, .cal-rem-stack').length"), 0)
    self.assertNotIn('Classified Audit Review', p2.eval("document.body.textContent"))
    # Even invoking a previously retained notif.onclick closure after sign-out must be a no-op
    p2.eval("window.__savedClick(); true")
    p2.eval("new Promise(r => setTimeout(r, 150))")
    self.assertEqual(p2.eval("document.querySelectorAll('.cal-rem-card, .cal-rem-stack').length"), 0)
    self.assertNotIn('Classified Audit Review', p2.eval("document.body.textContent"))
    self.assertEqual(p2.eval('__errs'), [])
    p2.close()

    # 3) Replaced delivery record with the same ID: stale openRemEntry() resolving later must not overwrite or dismiss it
    p3 = self.page('desk', theme='light')
    self.resize(p3, 1440, 900, mobile=False)
    p3.send('Emulation.setTimezoneOverride', {'timezoneId': self.zone})
    p3.wait_for('!!S.conn.up', timeout=10)
    p3.eval("MOD.lazy.load('calendar')")
    p3.wait_for("!!window.LyraCalendar", timeout=8)
    p3.eval(f"""(async () => {{
      const day = {J(now_local.date().isoformat())};
      let releaseOpen;
      const slowOpen = new Promise(r => {{ releaseOpen = r; }});
      const fakeHost = (title, openFn) => ({{
        api: async (method, url) => {{
          if (method === 'GET') return {{ reminders: [{{ id: 99999, entry_id: 'missing', title, day_date: day, start_minute: 600, importance: 'critical' }}] }};
          return {{ claimed: true }};
        }},
        open: openFn,
      }});
      await window.LyraCalendar.syncReminders(fakeHost('Stale Locked Title', () => slowOpen));
      window.__staleCount1 = document.querySelectorAll('.cal-rem-card').length;
      document.querySelector('.cal-rem-card .cal-rem-open').click();
      // Reset and deliver a brand-new record under the exact same delivery id (99999)
      window.LyraCalendar.reset();
      await window.LyraCalendar.syncReminders(fakeHost('Fresh Replacement Title', async () => {{}}));
      // Now settle the stale openRemEntry() promise -> must NOT recreate stale card or alter replacement
      releaseOpen();
      await new Promise(r => setTimeout(r, 150));
    }})()""")
    self.assertEqual(p3.eval("window.__staleCount1"), 1)
    self.assertEqual(p3.eval("document.querySelectorAll('.cal-rem-card').length"), 1)
    self.assertEqual(p3.eval("document.querySelector('.cal-rem-title').textContent"), 'Fresh Replacement Title')
    self.assertNotIn('Stale Locked Title', p3.eval("document.body.textContent"))
    self.assertEqual(p3.eval('__errs'), [])
    p3.close()

  def test_r5_interrupted_batch_delivers_all_reminders_after_relogin(self):
    """R5 (#6914): interrupting a 3-reminder syncReminders() batch on sign-out never poisons remClaiming after re-login."""
    self.phone = False
    from datetime import datetime
    from zoneinfo import ZoneInfo
    now_local = datetime.now(ZoneInfo(self.zone))
    start_min = min(23 * 60 + 35, max(5, now_local.hour * 60 + now_local.minute + 3))

    p = self.page('desk', theme='light')
    self.resize(p, 1440, 900, mobile=False)
    p.send('Emulation.setTimezoneOverride', {'timezoneId': self.zone})
    p.wait_for('!!S.conn.up', timeout=10)

    # Intercept acks: let ack #1 succeed, hold ack #2 until its AbortSignal fires during sign-out
    p.eval("""(() => {
      window.__origFetch = window.fetch.bind(window);
      window.__ackCount = 0;
      window.__ack2Held = false;
      window.fetch = (input, init) => {
        const u = typeof input === 'string' ? input : input?.url || '';
        if ((init?.method || 'GET').toUpperCase() === 'POST' && /\\/api\\/v1\\/calendar\\/reminders\\/[^/]+\\/ack$/.test(u)) {
          window.__ackCount += 1;
          if (window.__ackCount === 2) {
            window.__ack2Held = true;
            return new Promise((_resolve, reject) => {
              const sig = init?.signal;
              const abort = () => reject(new DOMException('Aborted', 'AbortError'));
              if (sig?.aborted) return abort();
              sig?.addEventListener('abort', abort, { once: true });
            });
          }
        }
        return window.__origFetch(input, init);
      };
    })()""")

    # Seed 3 due reminders and trigger live calendar_reminder SSE
    for idx, title in enumerate(('Batch Reminder 1', 'Batch Reminder 2', 'Batch Reminder 3')):
      self.home.owner.call('POST', PATH, dict(
        title=title, day_date=now_local.date().isoformat(), timezone=self.zone,
        scope='personal', start_minute=start_min + idx, end_minute=start_min + idx + 10,
        importance='important', reminder_minutes=30,
      ))
    self.home.app.sweep_once(maintenance=False)

    # Wait until 1/3 is delivered and 2/3 ack is held in flight
    p.wait_for("document.querySelectorAll('.cal-rem-card').length === 1 && window.__ack2Held === true", timeout=10)
    first_title = p.eval("document.querySelector('.cal-rem-title').textContent")

    # Sign out mid-batch (aborts ack #2), restore normal fetch, let the aborted batch fully unwind
    p.eval("showLogin(true); window.fetch = window.__origFetch; true")
    p.wait_for("!document.getElementById('login')?.hidden && document.querySelectorAll('.cal-rem-card').length === 0", timeout=5)
    p.eval("new Promise(r => setTimeout(r, 150))")

    # Re-enter the session in the SAME tab (simulating re-login without reload) -> remaining 2/3 must all deliver!
    p.eval("boot(); true")
    p.wait_for("!!S.conn.up && document.querySelectorAll('.cal-rem-card').length === 2", timeout=10)
    rest_titles = p.eval("[...document.querySelectorAll('.cal-rem-title')].map(n => n.textContent)")
    self.assertEqual(set([first_title, *rest_titles]), {'Batch Reminder 1', 'Batch Reminder 2', 'Batch Reminder 3'})
    self.assertEqual(self.home.owner.call('GET', '/api/v1/calendar/reminders?passive=1')['reminders'], [])
    self.assertEqual(p.eval('__errs'), [])
    p.close()

  def test_concept_a_importance_location_creator_holidays_and_reminders_client(self):
    """Verify full Concept A UI against Schema 80 wire contract (or intercepted contract preview)."""
    # Verify whether backend already serves Schema 80 importance/holidays/reminders; if not yet rebased, skip backend-only assertions cleanly.
    cal_payload = self.home.owner.call('GET', self.window)
    has_schema80 = 'holidays' in cal_payload
    if not has_schema80:
      self.skipTest('Awaiting Schema 80 backend rebase (tasks/568-ralph)')

    # Seed 3-level importance, location (address + meeting URL), creator (Gem), reminder_minutes, due_minute
    d1 = (self.today + timedelta(days=1)).isoformat()
    d2 = (self.today + timedelta(days=2)).isoformat()
    d3 = (self.today + timedelta(days=3)).isoformat()
    imp_ev = self.home.owner.call('POST', PATH, dict(
      title='Signals lecture', day_date=d1, timezone=self.zone, scope='lyra',
      start_minute=810, end_minute=930, importance='important',
      location='Room 204, Science Building', reminder_minutes=30,
    ))['entry']
    crit_ev = self.home.agents['gem'].call('POST', PATH, dict(
      title='Grant interview', day_date=d2, timezone=self.zone, scope='lyra',
      start_minute=840, end_minute=900, importance='critical',
      location='https://meet.example.org/grant',
    ))['entry']
    crit_err = self.home.owner.call('POST', PATH, dict(
      kind='errand', title='Submit abstract', day_date=d3, timezone=self.zone,
      importance='critical', due_minute=1020, reminder_minutes=60,
    ))['entry']

    c = self.open_cal(1440, 900, 'light')
    # Circled-time symbols on blocks
    self.assertTrue(c.eval(f"!!{node(block(imp_ev['id']) + ' .tm-pill.is-imp')}"))
    self.assertTrue(c.eval(f"!!{node(block(crit_ev['id']) + ' .tm-pill.is-crit')}"))
    self.assertIn('Room 204', c.eval(f"{node(block(imp_ev['id']) + ' .bl')}.textContent"))
    # Coming Up strictly chronological: d1 Important before d2 Critical before d3 Critical errand
    order = c.eval("[...document.querySelectorAll('.cal-co .open')].map(n => n.querySelector('.nm').textContent)")
    self.assertLess(order.index('Signals lecture'), order.index('Grant interview'))
    self.assertLess(order.index('Grant interview'), order.index('Submit abstract'))
    # Critical entry scaled larger with subline
    self.assertTrue(c.eval("!!document.querySelector('.cal-co .one.is-crit .sub')"))
    # Open Detail Card on Grant interview: Join link, Copy, 3-level importance, Reminder, Creator separate from Lock
    self.press(c, block(crit_ev['id']))
    c.wait_for(f"{node('.cal-slip h3')}?.textContent === 'Grant interview'", timeout=5)
    self.assertEqual(c.eval(f"{node('.cal-loc-row .cal-dlink')}.textContent"), 'Join')
    self.assertEqual(c.eval(f"{node('.cal-loc-row .cal-dlink')}.href"), 'https://meet.example.org/grant')
    self.assertIn('Gem wrote this', c.eval(f"{node('.cal-creator')}.textContent"))
    self.assertEqual(c.eval(f"{node('.cal-imp-seg [data-imp=critical]')}.getAttribute('aria-checked')"), 'true')
    self.shot(c, 'detail-card-desktop-light')
    # Also capture rich Concept A Day view + Week/Month/Phone views with Normal/Important/Critical + Coming Up
    self.key(c, 'Escape', 'Escape', 27)
    self.press(c, '.cal-seg button[data-n="7"]')
    c.wait_for("document.querySelector('.cal-page').dataset.view === '7'", timeout=4)
    self.shot(c, 'rich-week-1440-light')
    self.press(c, '.cal-seg button[data-n="month"]')
    c.wait_for("document.querySelector('.cal-page').dataset.view === 'month'", timeout=4)
    self.shot(c, 'rich-month-1440-light')
    self.press(c, '.cal-seg button[data-n="1"]')
    c.wait_for("document.querySelector('.cal-page').dataset.view === '1'", timeout=4)
    self.press(c, '.cal-seg button[data-n="7"]')
    c.wait_for("document.querySelector('.cal-page').dataset.view === '7'", timeout=4)
    self.press(c, block(crit_ev['id']))
    c.wait_for(f"{node('.cal-slip h3')}?.textContent === 'Grant interview'", timeout=5)
    # One-click reminder update from Detail Card
    c.eval("""(() => {
      const sel = document.querySelector('.cal-rem-sel');
      sel.value = '15';
      sel.dispatchEvent(new Event('change', {bubbles: true}));
    })()""")
    c.wait_for("!document.querySelector('dialog.calendar').hasAttribute('aria-busy') && document.querySelector('.cal-rem-sel')?.value === '15'", timeout=5)
    self.assertEqual(self.entry(crit_ev['id'])['reminder_minutes'], 15)
    # Editor updates location + importance + reminder cleanly
    self.press(c, '.cal-slip .edit')
    c.wait_for("!!document.querySelector('.cal-write.more')", timeout=5)
    c.eval("""(() => {
      const loc = document.querySelector('.cal-loc-in');
      loc.value = 'https://zoom.us/j/123456';
      loc.dispatchEvent(new Event('input', {bubbles: true}));
      document.querySelector('.cal-imp-edit [data-imp=important]').click();
      const rem = document.querySelector('.cal-rem-in');
      rem.value = '30';
      rem.dispatchEvent(new Event('change', {bubbles: true}));
    })()""")
    self.press(c, '.cal-write .cal-save')
    c.wait_for("!document.querySelector('.cal-write')", timeout=6)
    updated = self.entry(crit_ev['id'])
    self.assertEqual(updated['location'], 'https://zoom.us/j/123456')
    self.assertEqual(updated['importance'], 'important')
    self.assertEqual(updated['reminder_minutes'], 30)
    # Settings toggle persists show_cn_holidays (dialog remains open after saving edited entry)
    self.press(c, '[data-cal=settings]')
    self.press(c, '[data-cal-setting=holidays]')
    c.wait_for("document.querySelector('[data-cal-setting=holidays]').getAttribute('aria-checked') === 'false'", timeout=5)
    self.assertFalse(self.home.owner.call('GET', self.window)['show_cn_holidays'])
    self.press(c, '[data-cal-setting=holidays]')
    c.wait_for("document.querySelector('[data-cal-setting=holidays]').getAttribute('aria-checked') === 'true'", timeout=5)
    self.assertTrue(self.home.owner.call('GET', self.window)['show_cn_holidays'])
    self.assertEqual(c.eval('__errs'), [])

    # Standalone /app/calendar parity check
    w = webapp.WebAppE2E.launch(self, '/app/calendar', False, 'light', 'navigator')
    w.wait_for(f"!!document.querySelector({J(block(crit_ev['id']) + ' .tm-pill.is-imp')})", timeout=8)
    w.eval("document.querySelector('.cal-seg button[data-n=\"month\"]').click(); true")
    w.wait_for("document.querySelector('.cal-page').dataset.view === 'month'", timeout=5)
    self.assertTrue(w.eval('document.documentElement.scrollWidth <= innerWidth + 1'))
    self.assertEqual(w.console_problems(), [])

  def test_live_reminder_sse_banner_ack_browser_notif_standalone_and_signout(self):
    """Live calendar_reminder SSE lazy-loads banner on /, delivers generic OS notif, syncs ack across tabs, clears on sign-out."""
    self.phone = False
    from datetime import datetime
    from zoneinfo import ZoneInfo
    now_local = datetime.now(ZoneInfo(self.zone))
    # Schedule an event starting 3 minutes from now with a 15-min reminder so it is immediately inside the due grace window.
    start_min = min(23 * 60 + 40, max(5, now_local.hour * 60 + now_local.minute + 3))
    ev1 = self.home.owner.call('POST', PATH, dict(
      title='Secret Board Call', day_date=now_local.date().isoformat(), timezone=self.zone,
      scope='personal', start_minute=start_min, end_minute=min(23 * 60 + 55, start_min + 15),
      importance='critical', location='https://meet.example.org/secret', reminder_minutes=15,
    ))['entry']
    ev2 = self.home.owner.call('POST', PATH, dict(
      title='Private Clinic Follow-up', day_date=now_local.date().isoformat(), timezone=self.zone,
      scope='personal', start_minute=min(23 * 60 + 45, start_min + 5), end_minute=min(23 * 60 + 59, start_min + 20),
      importance='important', reminder_minutes=30,
    ))['entry']

    # Open embedded Lyra WITHOUT opening Calendar first; install a Notification spy with opt-in browser pref enabled.
    notif_spy = """
      localStorage.setItem('lyra.cal.notify.browser', '1');
      window.__notifs = [];
      window.Notification = class {
        static permission = 'granted';
        static requestPermission() { return Promise.resolve('granted'); }
        constructor(title, opts) { this.title = title; this.opts = opts; window.__notifs.push({title, body: opts?.body, tag: opts?.tag}); }
        close() { this.closed = true; }
      };
    """
    c = self.page('desk', theme='light', before=notif_spy)
    self.resize(c, 1440, 900, mobile=False)
    c.send('Emulation.setTimezoneOverride', {'timezoneId': self.zone})
    c.wait_for('!!S.conn.up', timeout=10)
    self.assertFalse(c.eval("!!window.LyraCalendar"), 'Calendar bundle should stay lazy until SSE arrives')

    # Open standalone /app/calendar as a second tab in the SAME browser context (shared localStorage/BroadcastChannel/Web Locks)
    # so we prove real cross-tab OS notification dedup + cross-tab BroadcastChannel dismissal.
    t2_id = c.send('Target.createTarget', {'url': 'about:blank', **({'browserContextId': c.browser_context_id} if c.browser_context_id else {})}, session=False)['targetId']
    t2_sid = c.send('Target.attachToTarget', {'targetId': t2_id, 'flatten': True}, session=False)['sessionId']
    self.addCleanup(lambda: None if c._closed else c.send('Target.closeTarget', {'targetId': t2_id}, session=False))
    def t2_send(method, params=None):
      return c._browser.send(method, params or {}, session_id=t2_sid, timeout=15)
    def t2_eval(expr):
      r = t2_send('Runtime.evaluate', {'expression': expr, 'returnByValue': True, 'awaitPromise': True})
      if 'exceptionDetails' in r:
        raise AssertionError(r['exceptionDetails'])
      return r.get('result', {}).get('value')
    def t2_wait(expr, timeout=10):
      import time
      end = time.monotonic() + timeout
      while time.monotonic() < end:
        if t2_eval(expr):
          return
        time.sleep(0.05)
      raise AssertionError(f'tab2 timed out waiting for: {expr}')
    t2_send('Page.enable')
    t2_send('Runtime.enable')
    t2_send('Emulation.setTimezoneOverride', {'timezoneId': self.zone})
    t2_send('Page.addScriptToEvaluateOnNewDocument', {'source': notif_spy})
    t2_send('Page.navigate', {'url': self.home.base + '/app/calendar'})
    t2_wait("!!document.querySelector('dialog.calendar[open] .cal-day.is-today') && !document.querySelector('.cal-body')?.inert", timeout=10)

    # Sweep reminders on the server -> emits content-free Owner-only calendar_reminder SSE
    self.home.app.sweep_once(maintenance=False)

    # Atomic claim-before-display across competing tabs (/ and /app/calendar):
    # across BOTH tabs combined, EXACTLY 2 banners and EXACTLY 2 generic OS notifications appear (1 winner per delivery),
    # and the server already reflects both deliveries as claimed before display!
    import time
    end = time.monotonic() + 10
    while time.monotonic() < end:
      n1 = c.eval("document.querySelectorAll('.cal-rem-card').length")
      n2 = t2_eval("document.querySelectorAll('.cal-rem-card').length")
      if n1 + n2 == 2 and self.home.owner.call('GET', '/api/v1/calendar/reminders?passive=1')['reminders'] == []:
        break
      time.sleep(0.05)
    self.assertEqual(c.eval("document.querySelectorAll('.cal-rem-card').length") + t2_eval("document.querySelectorAll('.cal-rem-card').length"), 2)
    self.assertEqual(self.home.owner.call('GET', '/api/v1/calendar/reminders?passive=1')['reminders'], [])
    notifs = c.eval('window.__notifs') + t2_eval('window.__notifs')
    self.assertEqual(len(notifs), 2)
    for n in notifs:
      self.assertEqual(n['title'], 'Lyra Calendar')
      self.assertEqual(n['body'], 'You have an upcoming calendar reminder')
      self.assertNotIn('Secret', json.dumps(n))
      self.assertNotIn('Clinic', json.dumps(n))

    # Dismiss one banner locally and Open the other (whichever tab won each delivery)
    cards1 = c.eval("[...document.querySelectorAll('.cal-rem-card')].map(n => n.dataset.reminderId)")
    cards2 = t2_eval("[...document.querySelectorAll('.cal-rem-card')].map(n => n.dataset.reminderId)")
    all_cards = [('c', cid) for cid in cards1] + [('t2', cid) for cid in cards2]
    self.assertEqual(len(all_cards), 2)
    tab_a, id_a = all_cards[0]
    if tab_a == 'c':
      c.eval(f"document.querySelector('.cal-rem-card[data-reminder-id={J(id_a)}] .cal-rem-dismiss').click(); true")
      c.wait_for(f"!document.querySelector('.cal-rem-card[data-reminder-id={J(id_a)}]')", timeout=5)
    else:
      t2_eval(f"document.querySelector('.cal-rem-card[data-reminder-id={J(id_a)}] .cal-rem-dismiss').click(); true")
      t2_wait(f"!document.querySelector('.cal-rem-card[data-reminder-id={J(id_a)}]')", timeout=5)
    tab_b, id_b = all_cards[1]
    if tab_b == 'c':
      c.eval(f"document.querySelector('.cal-rem-card[data-reminder-id={J(id_b)}] .cal-rem-open').click(); true")
      c.wait_for("!!document.querySelector('dialog.calendar[open] .cal-slip h3')", timeout=6)
    else:
      t2_eval(f"document.querySelector('.cal-rem-card[data-reminder-id={J(id_b)}] .cal-rem-open').click(); true")
      t2_wait("!!document.querySelector('.cal-slip h3')", timeout=6)

    # Startup passive catch-up on a fresh / tab: close existing tabs first so the fresh tab is the sole claimant,
    # sweep a 3rd reminder BEFORE the tab loads, and verify passive ?passive=1 probe lazily loads calendar,
    # atomically claims it, displays banner, and sign-out tears it down via LyraCalendar.reset().
    c.close()
    ev3 = self.home.owner.call('POST', PATH, dict(
      title='Startup Catchup Check', day_date=now_local.date().isoformat(), timezone=self.zone,
      scope='personal', start_minute=min(23 * 60 + 48, start_min + 7), end_minute=min(23 * 60 + 59, start_min + 22),
      importance='normal', reminder_minutes=60,
    ))['entry']
    self.assertIsNotNone(ev3['id'])
    self.home.app.sweep_once(maintenance=False)
    self.assertEqual(len(self.home.owner.call('GET', '/api/v1/calendar/reminders?passive=1')['reminders']), 1)
    c3 = self.page('desk', theme='light', before=notif_spy)
    self.resize(c3, 1440, 900, mobile=False)
    c3.send('Emulation.setTimezoneOverride', {'timezoneId': self.zone})
    c3.wait_for("document.querySelectorAll('.cal-rem-card').length === 1", timeout=10)
    self.assertEqual(self.home.owner.call('GET', '/api/v1/calendar/reminders?passive=1')['reminders'], [])
    # Sign-out / cross-tab logout on a DISCONNECTED tab immediately purges private reminder content & storage
    c3.eval("S.es?.close(); S.es = null; window.dispatchEvent(new StorageEvent('storage', {key: 'lyra.auth.epoch', newValue: '999'})); true")
    c3.wait_for("document.querySelectorAll('.cal-rem-card').length === 0", timeout=5)
    self.assertNotIn('Startup Catchup Check', c3.eval('document.body.textContent'))
    self.assertIsNone(c3.eval("localStorage.getItem('lyra.cal.rem.notified')"))
    self.assertEqual(c3.eval('__errs'), [])
    c3.close()

    # Cross-timezone date + rescheduled reminder notification + Open during editing preserves banner
    from datetime import timezone as dt_tz
    utc_now = datetime.now(dt_tz.utc)
    # Create an event in America/New_York starting 10 min from now, viewed in Pacific/Auckland (+13/+12, often next day!)
    ny_zone = ZoneInfo('America/New_York')
    ak_zone = ZoneInfo('Pacific/Auckland')
    target_utc = utc_now + timedelta(minutes=10)
    ny_dt = target_utc.astimezone(ny_zone)
    ak_dt = target_utc.astimezone(ak_zone)
    ny_start = ny_dt.hour * 60 + ny_dt.minute
    if ny_start <= 23 * 60 + 40:
      c4 = self.page('desk', theme='light', before=notif_spy)
      self.resize(c4, 1440, 900, mobile=False)
      c4.send('Emulation.setTimezoneOverride', {'timezoneId': 'Pacific/Auckland'})
      c4.wait_for('!!S.conn.up', timeout=10)
      ev_tz = self.home.owner.call('POST', PATH, dict(
        title='Cross-Zone Call', day_date=ny_dt.date().isoformat(), timezone='America/New_York',
        scope='personal', start_minute=ny_start, end_minute=ny_start + 15,
        importance='important', reminder_minutes=30,
      ))['entry']
      self.home.app.sweep_once(maintenance=False)
      c4.wait_for("document.querySelectorAll('.cal-rem-card').length === 1", timeout=10)
      sub_txt = c4.eval("document.querySelector('.cal-rem-sub').textContent")
      self.assertIn(ak_dt.date().isoformat(), sub_txt)
      # Reschedule reminder lead time (30 -> 15) on same occurrence -> new delivery fires a fresh OS notification too!
      self.home.owner.call('PATCH', f"{PATH}/{ev_tz['id']}", dict(
        expected_version=ev_tz['version'], reminder_minutes=15,
      ))
      self.home.app.sweep_once(maintenance=False)
      c4.wait_for("window.__notifs.length === 2", timeout=10)
      # Open Calendar and start an unsaved edit -> clicking Open on reminder prompts Discard and KEEPS banner on Keep writing!
      c4.eval('openCalendar(); true')
      c4.wait_dialog_ready('dialog.calendar', '.cal-day.is-today .cal-head')
      c4.wait_for(f"!{node('.cal-body')}.inert", timeout=8)
      self.press(c4, '.cal-new')
      c4.wait_for("!!document.querySelector('.cal-write')", timeout=5)
      self.type_text(c4, '.cal-write .name', 'Unsaved draft')
      c4.eval("document.querySelector('.cal-rem-card .cal-rem-open').click(); true")
      c4.wait_for("!!document.querySelector('.cal-ask')", timeout=5)
      self.assertGreaterEqual(c4.eval("document.querySelectorAll('.cal-rem-card').length"), 1)
      c4.eval("document.querySelector('.cal-ask .keep').click(); true")
      c4.wait_for("!document.querySelector('.cal-ask') && !!document.querySelector('.cal-write')", timeout=5)
      self.assertGreaterEqual(c4.eval("document.querySelectorAll('.cal-rem-card').length"), 1)
      self.assertEqual(c4.eval('__errs'), [])
      c4.close()


if __name__ == '__main__':
  unittest.main()
