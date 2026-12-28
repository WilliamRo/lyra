"""Native Calendar placement, input and date previews in real Chrome."""

import os
from pathlib import Path
import sys
import time
import unittest

TESTS = Path(__file__).resolve().parent
if str(TESTS) not in sys.path:
  sys.path.insert(0, str(TESTS))

import test_task539_e2e as dates  # noqa: E402
from test_task440_e2e import Pointer, _center, _press  # noqa: E402
from test_task540_atrium import CAL, move  # noqa: E402


NATIVE = '[data-at-native=calendar]'
ROOT = '#atrium-bar '
FOLDER = '[data-at-folder]'
PREVIEW = FOLDER + ' .atrium-calendar-preview'
CHILD = '.atrium-pop.is-folder ' + NATIVE


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'requires Chrome')
class CalendarMoveE2E(unittest.TestCase):
  setUpClass = classmethod(dates.CalendarDateE2E.setUpClass.__func__)
  setUp, board, page, loaded, look, resize, _ops, drawer = (
    getattr(dates.CalendarDateE2E, k) for k in ('setUp', 'board', 'page', 'loaded', 'look', 'resize', '_ops', 'drawer'))

  def layout(self):
    return self.home.owner.call('GET', '/api/v1/atrium')

  def drag(self, c, source, target, edge=0, touch=False):
    x, y, _, _ = _center(c, source)
    tx, ty, w, _ = _center(c, target)
    tx += edge * w
    if touch:
      def dispatch(kind, pts):
        c.send('Input.dispatchTouchEvent', dict(type=kind, touchPoints=pts))
      dispatch('touchStart', [dict(x=x, y=y)])
      for i in range(1, 9):
        dispatch('touchMove', [dict(x=x+(tx-x)*i/8, y=y+(ty-y)*i/8)])
        time.sleep(.02)
    else:
      hand = Pointer(c, x, y)
      hand.to(tx, ty)
    if not edge:
      c.wait_for(f"document.querySelector('{target}').classList.contains('is-drop-folder')", timeout=4)
    if touch:
      dispatch('touchEnd', [])
    else:
      hand.up()
    c.wait_for("!document.querySelector('.atrium-drag-ghost, .is-live-shift')", timeout=6)

  def shot(self, c, theme, state):
    if directory := os.environ.get('TASK540_SHOT_DIR'):
      self.assertEqual(self.look(c)['hits'], [])
      Path(directory).mkdir(exist_ok=True, parents=True)
      c.screenshot(Path(directory) / f"calendar-{c.eval('innerWidth')}-{theme}-{state}.png")

  def test_reorder_reload_folder_midnight_drag_out_and_remove(self):
    for theme in ('light', 'dark'):
      with self.subTest(theme=theme):
        c = self.board(False, theme, before=dates.WATCH)
        initial = self.layout()
        first = ROOT + '.atrium-cell[data-at-item]'
        c.eval('atriumUI.openArrange(true); true')
        self.drag(c, ROOT + NATIVE, first, -.36)
        c.wait_for(f"document.querySelector('{ROOT}.atrium-cell').matches('{NATIVE}')", timeout=6)
        self.assertEqual(self.layout()['order'], [CAL, *initial['order'][:-1]])
        c.navigate(self.home.base + '/')
        self.loaded(c)
        c.wait_for(f"!!document.querySelector('{ROOT}{NATIVE}') && S.conn.up", timeout=8)
        self.assertTrue(c.eval(f"document.querySelector('{ROOT}.atrium-cell').matches('{NATIVE}')"))
        c.close()
        c = self.board(False, theme, before=dates.WATCH)
        self.shot(c, theme, 'top')
        a = self._ops([dict(op='folder_create', name='Planning', temp_id='plans', before=CAL),
                       move(initial['order'][0], 'plans'), move(initial['order'][1], 'plans')])
        c.wait_for(f"!!document.querySelector('{ROOT}{FOLDER}')", timeout=6)
        c.eval('atriumUI.openArrange(true); true')
        self.drag(c, ROOT + NATIVE, ROOT + FOLDER)
        c.wait_for(f"!!document.querySelector('{ROOT}{PREVIEW}') && !document.querySelector('{ROOT}{NATIVE}')", timeout=7)
        self.assertEqual(self.layout()['folders'][0]['entries'], [*initial['order'][:2], CAL])
        c.eval('atriumUI.openArrange(false); true')
        self.shot(c, theme, 'folder')
        c.click_in_place(ROOT + FOLDER)
        c.wait_for(f"!!document.querySelector('{CHILD}')", timeout=6)
        self.shot(c, theme, 'open')
        state = c.eval(f"""(() => {{
          const mini = document.querySelector('{ROOT}{PREVIEW}');
          const badge = document.querySelector('{dates.MINI}');
          const child = document.querySelector('{CHILD}');
          const digits = () => [mini.dataset.day, badge.dataset.day, child.querySelector('.atrium-calendar-day').textContent];
          setHidden(true);
          let clock = new Date(2026, 0, 31, 23, 59, 59, 950).getTime();
          Date.now = () => clock;
          setHidden(false);
          child.focus();
          const before = digits(), n = __net.length;
          clock += 50;
          [...dateTimers.values()][0].fire();
          return [before, digits(), getComputedStyle(mini,'::after').content, mini.offsetWidth, dateTimers.size,
                  child === document.activeElement, mini === document.querySelector('{ROOT}{PREVIEW}'), __net.length-n];
        }})()""")
        self.assertEqual(state, [['31']*3, ['1']*3, '"1"', 12, 1, True, True, 0])
        c.eval('atriumUI.openArrange(true); true')
        self.drag(c, CHILD, first, .36)
        c.wait_for(f"!!document.querySelector('{ROOT}{NATIVE}') && !document.querySelector('{PREVIEW}')", timeout=7)
        self.assertEqual(self.layout()['order'][-1], CAL)
        c.click_in_place(ROOT + NATIVE + ' .atrium-rm')
        c.wait_for(f"!document.querySelector('{NATIVE}')", timeout=6)
        self.assertTrue(c.eval(f"!!document.querySelector('{dates.MINI}')"))
        self.assertEqual(self.layout()['native_items'][0],
                         dict(CAL, pinned=False, folder_id=None, sort_key=None, header=True, mobile=True))
        self.assertEqual(c.eval('__errs'), [])
        c.close()
        self._ops([dict(op='folder_delete', folder_id=a['folders'][0]['id'], items='move_to_top'),
                   dates.native(True, True, True)])

  def test_keyboard_cancel_drop_and_dwell_both_directions(self):
    c = self.board(False, 'dark')
    first = ROOT + '.atrium-cell[data-at-item]'
    c.eval(f"atriumUI.openArrange(true);document.querySelector('{ROOT}{NATIVE}').focus();true")
    rev = self.layout()['rev']
    for key, code, vk in [('Enter', 'Enter', 13), (' ', 'Space', 32)]:
      _press(c, key, code, vk)
      self.assertTrue(c.eval("document.activeElement.classList.contains('is-kb-grabbed')"))
      _press(c, 'ArrowLeft', 'ArrowLeft', 37)
      if key == 'Enter':
        _press(c, 'Escape', 'Escape', 27)
        self.assertEqual(self.layout()['rev'], rev)
      else:
        _press(c, 'Enter', 'Enter', 13)
    c.wait_for(f"document.querySelectorAll('{ROOT}.atrium-cell')[2].matches('{NATIVE}')", timeout=6)
    self.assertEqual(self.layout()['order'][2], CAL)
    for reverse in (True, False):
      before = self.layout()
      source, target = (first, ROOT + NATIVE) if reverse else (ROOT + NATIVE, first)
      self.drag(c, source, target)
      c.wait_for(f"!!document.querySelector('{PREVIEW}')", timeout=7)
      new = self.layout()
      self.assertEqual(new['rev'], before['rev'] + 1)
      self.assertEqual(new['folders'][0]['entries'][0 if reverse else 1], CAL)
      _press(c, 'Escape', 'Escape', 27)
      self._ops([dict(op='folder_delete', folder_id=new['folders'][0]['id'], items='promote')])
      c.wait_for(f"!!document.querySelector('{ROOT}{NATIVE}')", timeout=6)
      c.eval('atriumUI.openArrange(true);true')
    self.assertEqual(c.eval('__errs'), [])

  def test_touch_reorder_and_large_folder_preview(self):
    c = self.board(True, 'light', before=dates.WATCH)
    self.drawer(c)
    c.eval('atriumUI.openArrange(true); true')
    self.drag(c, NATIVE, '.atrium-grid-cell[data-at-item]', -.36, touch=True)
    c.wait_for(f"document.querySelector('.atrium-grid-cell').matches('{NATIVE}')", timeout=7)
    self.assertEqual(self.layout()['order'][0], CAL)
    self.drag(c, NATIVE, '.atrium-grid-cell[data-at-item]', touch=True)
    c.wait_for(f"!!document.querySelector('.atrium-pop {PREVIEW}')", timeout=7)
    self.assertEqual(self.layout()['folders'][0]['entries'][1], CAL)
    _press(c, 'Escape', 'Escape', 27)
    c.eval('atriumUI.openArrange(false);true')
    c.close()
    for theme in ('light', 'dark'):
      c = self.board(True, theme, before=dates.WATCH)
      c.click_in_place(dates.MORE)
      c.wait_for(f"!!document.querySelector('.atrium-pop {PREVIEW}')", timeout=6)
      self.assertEqual(c.eval(f"""(() => {{
        const m = document.querySelector('.atrium-pop {PREVIEW}');
        return [m.offsetWidth,m.offsetHeight,m.dataset.day === document.querySelector('{dates.MINI}').dataset.day,
          m.closest('.atrium-tile').offsetWidth,document.querySelectorAll('{NATIVE}').length];
      }})()"""), [18, 18, True, 54, 0])
      self.shot(c, theme, 'drawer')
      self.assertEqual(c.eval(f"""(() => {{
        const mini = document.querySelector('.atrium-pop {PREVIEW}');
        const original = Date.now;
        const wake = day => {{
          setHidden(true);
          Date.now = () => new Date(2026, 0, day, 12).getTime();
          setHidden(false);
          return [mini.dataset.day, document.querySelector('{dates.MINI}').dataset.day];
        }};
        const result = [wake(9), wake(10), mini.isConnected, dateTimers.size];
        Date.now = original;
        window.dispatchEvent(new Event('focus'));
        return result;
      }})()"""), [['9', '9'], ['10', '10'], True, 1])
      c.click_in_place('.atrium-pop ' + FOLDER)
      c.wait_for(f"!!document.querySelector('{CHILD}')", timeout=6)
      c.eval(f"atriumUI.openArrange(true);document.querySelector('{CHILD}').focus();true")
      _press(c, 'Enter', 'Enter', 13)
      _press(c, 'ArrowLeft', 'ArrowLeft', 37)
      _press(c, 'Enter', 'Enter', 13)
      c.wait_for(f"document.querySelector('.atrium-pop.is-folder .atrium-grid-cell').matches('{NATIVE}')", timeout=6)
      self.assertEqual(self.layout()['folders'][0]['entries'][0], CAL)
      _press(c, 'ContextMenu', 'ContextMenu', 93)
      c.wait_for("!!document.querySelector('.atrium-calendar-options[open]')", timeout=5)
      c.click_in_place('[data-calendar-setting=mobile]')
      c.wait_for("!document.querySelector('.atrium-calendar-options[aria-busy]')", timeout=6)
      self.assertEqual(self.layout()['folders'][0]['entries'][0], CAL)
      self.assertEqual(c.eval('__errs'), [])
      c.close()
      self._ops([move(folder=self.layout()['folders'][0]['id']), dates.native(True, True, True)])
