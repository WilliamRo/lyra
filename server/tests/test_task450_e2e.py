"""Task #450: the sidebar's buttons still do the right thing after the list was redrawn around them.

reconcile() keeps a live button while its markup is the same, together with the handler it was first drawn with. A handler
that remembered an old page, project, chat or window size then did the old thing.
1. The arrows of agent chats, projects and a project's task chats go one page at a time, both ways, by mouse, by D and A,
   by Enter, by a Guest's tap, and with messages arriving in between. The arrow stays the same button and keeps the focus.
2. Changing from Direct to Projects does not leave the arrows wired to the other list.
3. "All in Projects" opens its own project after a project above it was closed, or after the projects changed places.
4. Cmd+click and middle-click on a chat follow the window's present width.
5. Dismiss on a stalled task and Pin on a chat show at once, also after the data behind their rows was read again.
"""

import itertools
import json
import os
from pathlib import Path
import sys
import time
import unittest

TESTS = Path(__file__).resolve().parent
for _p in (TESTS.parent, TESTS, TESTS / 'js'):
  if str(_p) not in sys.path:
    sys.path.insert(0, str(_p))

import qa_board as board  # noqa: E402
from cdp import CHROME_REQUIRED, Chrome, find_chrome  # noqa: E402

J = json.dumps
AGENTS = ('ada', 'bea', 'cal', 'dov', 'eve', 'fay', 'gus')
# Each paged list: where its arrows are, and its rows.
TEAM = ('.conv-group[data-group="team"] .conv-group-head', '#conv-group-team > .conv-row')
PROJECTS = ('.conv-group[data-group="group"] > .conv-group-head', '#conv-group-group > .conv-row')
OPEN_CHAT = 'S.conv && S.conv.id'


def tasks_of(project):
  return (f'.conv-kids[data-task-project="{project["id"]}"]', f'.conv-kids[data-task-project="{project["id"]}"] > .conv-row')


def arrow(pager, way):
  return f'{pager[0]} .pager-btn[data-pager-dir="{way}"]'


def row(conv):
  return f'.conv-row[data-conv-id="{conv}"]'


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task450E2E(unittest.TestCase):

  @classmethod
  def setUpClass(cls):
    if not find_chrome():
      raise RuntimeError(CHROME_REQUIRED)

  def setUp(self):
    self.home = board.SeededBoard()
    self.addCleanup(self.home.close)
    for name in AGENTS:
      self.home.join(name, name.title(), 'box', 'anthropic')
    self.c = None
    self.addCleanup(lambda: self.c and self.c.close())

  # --- helpers ---------------------------------------------------------------------------------------------------

  def say(self, a, b, text='hello'):
    return self.home.agents[a].call('POST', '/api/v1/messages', {'to': b, 'body': text})['message']['conversation_id']

  def agent_chats(self):
    for a, b in itertools.combinations(AGENTS, 2):
      self.say(a, b)

  def projects(self, count, *tasks):
    """`count` projects; the last ones get so many tasks each. The newest project is listed first."""
    made = [self.home.owner.call('POST', '/api/v1/projects', {'name': f'Project {i:02d}', 'member_ids': [self.home.ids['ada']]})['project']
            for i in range(count)]
    for project, n in zip(made[count - len(tasks):], tasks):
      for k in range(n):
        self.home.owner.call('POST', f'/api/v1/projects/{project["id"]}/tasks',
                             {'title': f'{project["name"]} task {k:02d}', 'assignee_ids': [self.home.ids['ada']]})
    return made

  def open(self, width=1440, height=900, mobile=False, http=None):
    self.c = c = Chrome().open_page(width, height, mobile=mobile)
    name, _, value = (http or self.home.owner).cookie.partition('=')
    c.send('Network.setCookie', {'name': name, 'value': value, 'domain': '127.0.0.1', 'path': '/'})
    c.navigate(self.home.base + '/')
    c.wait_for("!!S.board && S.convs.length > 0 && !!document.querySelector('#conv-list .conv-seg, #conv-list .conv-row')", timeout=20)
    return c

  def center(self, selector):
    x, y, hit = self.c.eval(f"""(() => {{ const el = document.querySelector({J(selector)}); if (!el) return [0, 0, 'missing'];
      el.scrollIntoView({{ block: 'nearest' }}); const r = el.getBoundingClientRect(), x = r.x + r.width / 2, y = r.y + r.height / 2;
      const top = document.elementFromPoint(x, y); return [x, y, el.contains(top) ? '' : 'covered by ' + top?.outerHTML.slice(0, 120)]; }})()""")
    self.assertEqual(hit, '', selector)
    return x, y

  def move(self, selector):
    x, y = self.center(selector)
    self.c.send('Input.dispatchMouseEvent', {'type': 'mouseMoved', 'x': x, 'y': y})
    return x, y

  def click(self, selector, button='left', modifiers=0):
    x, y = self.move(selector)
    for kind in ('mousePressed', 'mouseReleased'):
      self.c.send('Input.dispatchMouseEvent', {'type': kind, 'x': x, 'y': y, 'button': button, 'clickCount': 1, 'modifiers': modifiers})

  def key(self, key, code, vk, text=None):
    for kind in ('keyDown', 'keyUp'):
      self.c.send('Input.dispatchKeyEvent', {'type': kind, 'key': key, 'code': code, 'windowsVirtualKeyCode': vk,
                                             **({'text': text} if text and kind == 'keyDown' else {})})

  def tab(self, name):
    self.click(f'.conv-seg .seg-btn[data-conv-tab="{name}"]')
    self.c.wait_for(f"""document.querySelector('.conv-seg .seg-btn[data-conv-tab="{name}"]').getAttribute('aria-checked') === 'true'""", timeout=4)

  def expand(self, *projects):
    for project in projects:
      self.click(f'{row(project["conversation_id"])} .conv-expand')
      self.c.wait_for(f'!!document.querySelector({J(tasks_of(project)[0])})', timeout=4)

  def page(self, pager):
    """['2/5', previous can be pressed, next can be pressed, the chats shown]"""
    return self.c.eval(f"""(() => {{ const p = document.querySelector({J(pager[0] + ' .pager')}); if (!p) return null;
      const can = (way) => !p.querySelector(`[data-pager-dir=${{way}}]`).disabled;
      return [p.querySelector('.pager-pos').textContent, can('prev'), can('next'), [...document.querySelectorAll({J(pager[1])})].map((r) => r.dataset.convId)]; }})()""")

  def walk(self, pager, pages, turn, after=lambda way, last: None):
    """Through every page and back by turn('next') and turn('prev'): one page at a time, each chat on one page only."""
    shown = []
    for n in range(1, pages + 1):
      at = self.page(pager)
      self.assertEqual(at[:3], [f'{n}/{pages}', n > 1, n < pages])
      shown.append(at[3])
      if n < pages:
        turn('next')
        after('next', n + 1 == pages)
    chats = sum(shown, [])
    self.assertEqual(len(chats), len(set(chats)), 'no chat is listed twice')
    for n in range(pages - 1, 0, -1):
      turn('prev')
      after('prev', n == 1)
      self.assertEqual(self.page(pager), [f'{n}/{pages}', n > 1, n < pages, shown[n - 1]])
    return chats

  # --- tests -----------------------------------------------------------------------------------------------------

  def test_1_each_click_on_an_arrow_turns_one_page(self):
    self.agent_chats()
    busy = self.projects(32, 17)[-1]
    c = self.open()
    self.click('.conv-group-toggle[data-group="team"]')
    for pager, pages, total, ready in ((TEAM, 5, 21, lambda: None), (PROJECTS, 4, 32, lambda: self.tab('group')),
                                       (tasks_of(busy), 4, 17, lambda: self.expand(busy))):
      with self.subTest(pager=pager[0]):
        ready()

        def turn(way):
          c.eval(f'window.__pressed = document.querySelector({J(arrow(pager, way))}); void 0')
          self.click(arrow(pager, way))

        def after(way, last):
          # The arrow is still the same button and has the focus. On the last page that way it is off, and the other arrow has it.
          focus = {'next': 'prev', 'prev': 'next'}[way] if last else way
          self.assertEqual(c.eval(f"""[document.querySelector({J(arrow(pager, way))}) === __pressed,
            document.activeElement === document.querySelector({J(arrow(pager, focus))})]"""), [not last, True], way)

        self.assertEqual(len(self.walk(pager, pages, turn, after)), total)

  def test_2_d_and_a_turn_one_page_and_leave_the_focus_alone(self):
    self.agent_chats()
    busy = self.projects(32, 17)[-1]
    c = self.open()
    self.click('.conv-group-toggle[data-group="team"]')
    for pager, pages, ready in ((TEAM, 5, lambda: None), (PROJECTS, 4, lambda: self.tab('group')), (tasks_of(busy), 4, lambda: self.expand(busy))):
      with self.subTest(pager=pager[0]):
        ready()
        c.eval("document.activeElement.blur(); document.querySelector('#messages').setAttribute('tabindex', '-1'); document.querySelector('#messages').focus(); void 0")

        def turn(way):
          self.move(pager[1])                              # over the first chat of the list
          self.key(*{'next': ('d', 'KeyD', 68, 'd'), 'prev': ('a', 'KeyA', 65, 'a')}[way])

        self.walk(pager, pages, turn, lambda way, last: self.assertEqual(c.eval('document.activeElement.id'), 'messages'))

  def test_3_enter_keeps_turning_while_messages_arrive(self):
    self.agent_chats()
    c = self.open()
    self.click('.conv-group-toggle[data-group="team"]')
    c.eval(f'document.querySelector({J(arrow(TEAM, "next"))}).focus()')
    turns = [('next', n) for n in (2, 3, 4, 5)] + [('prev', n) for n in (4, 3, 2, 1)]
    for (way, expected), (a, b) in zip(turns, itertools.combinations(AGENTS, 2)):
      chat = self.say(a, b, 'news')                        # the oldest chat becomes the first, and the others move down
      c.wait_for(f"S.convs.find((x) => x.id === {chat})?.last?.excerpt === 'news'", timeout=8)
      if expected == 4 and way == 'prev':
        self.assertTrue(c.eval(f'document.activeElement === document.querySelector({J(arrow(TEAM, "prev"))})'), 'on the last page the other arrow has the focus')
      self.key('Enter', 'Enter', 13, '\r')
      self.assertEqual(self.page(TEAM)[0], f'{expected}/5')

  def test_4_a_guest_on_a_phone_taps_through_the_projects(self):
    projects = self.projects(32)
    code = self.home.owner.call('POST', '/api/v1/admin/guests/invites', {'label': 'alice', 'project_ids': [p['id'] for p in projects]})['code']
    guest = board.Http(self.home.base)
    guest.call('POST', '/api/v1/auth/guest/signup', {'code': code, 'username': 'alice', 'password': board.PASSWORD})
    c = self.open(390, 844, mobile=True, http=guest)
    self.assertTrue(c.eval('isGuest()'))

    def tap(way):
      before = self.page(PROJECTS)[0]
      c.tap(*self.center(arrow(PROJECTS, way)))
      c.wait_for(f"document.querySelector({J(PROJECTS[0] + ' .pager-pos')}).textContent !== {J(before)}", timeout=4)

    self.assertEqual(len(self.walk(PROJECTS, 4, tap)), 32)

  def test_5_arrows_after_changing_from_direct_to_projects(self):
    self.agent_chats()                                     # and no direct chat, so both lists are the first section
    self.projects(32)
    self.open()
    self.click('.conv-group-toggle[data-group="team"]')
    self.click(arrow(TEAM, 'next'))
    self.tab('group')
    self.walk(PROJECTS, 4, lambda way: self.click(arrow(PROJECTS, way)))
    self.tab('dm')
    self.assertEqual(self.page(TEAM)[0], '2/5')
    self.click(arrow(TEAM, 'next'))
    self.assertEqual(self.page(TEAM)[0], '3/5')

  def test_6_all_in_projects_opens_its_own_project(self):
    first, second = self.projects(4, 7, 7)[:1:-1]
    c = self.open()
    self.tab('group')
    self.expand(first, second)
    above = "[...document.querySelectorAll('#conv-group-group > .conv-kids')].map((k) => +k.dataset.taskProject)"

    def opens(project):
      self.click(f'{tasks_of(project)[0]} .conv-more')
      c.wait_for("currentTab() === 'projects'", timeout=4)
      shown = c.eval('S.view.activeProjectId')
      c.eval("setTab('chats')")
      self.assertEqual(shown, project['id'])

    with self.subTest('the project above was closed'):
      self.assertEqual(c.eval(above), [first['id'], second['id']])
      self.click(f'{row(first["conversation_id"])} .conv-expand')
      c.wait_for(f'{above}.length === 1', timeout=4)
      opens(second)
    with self.subTest('a message moved the project up'):
      self.expand(first)
      self.home.agents['ada'].call('POST', f'/api/v1/conversations/{second["conversation_id"]}/messages', {'body': 'news'})
      c.wait_for(f'{above}[0] === {second["id"]}', timeout=8)
      opens(second)
      opens(first)
      self.click(arrow(tasks_of(first), 'next'))
      self.assertEqual([self.page(tasks_of(p))[0] for p in (first, second)], ['2/2', '1/2'])

  def test_7_cmd_click_and_middle_click_follow_the_window_width(self):
    first, one, two = [self.say(name, 'owner') for name in AGENTS[:3]]
    tabs = "[...document.querySelectorAll('#chat-tabs-list .chat-tab')].map((t) => t.dataset.tabKey)"
    c = self.open()

    def width(px, has_tabs):
      c.send('Emulation.setDeviceMetricsOverride', {'width': px, 'height': 900, 'deviceScaleFactor': 1, 'mobile': False})
      c.wait_for(f'canUseChatTabs() === {J(has_tabs)}', timeout=4)

    def show_list():
      if not c.eval(f"document.querySelector({J(row(first))}).getClientRects().length"):
        self.click('#conv-back')                           # a narrow window shows the list or the chat

    with self.subTest('drawn in a narrow window, then widened'):
      width(900, False)
      c.navigate(self.home.base + '/')
      c.wait_for(f"!!S.board && !!document.querySelector({J(row(two))})", timeout=20)
      show_list()
      self.click(f'{row(first)} .conv-main')
      c.wait_for(f'{OPEN_CHAT} === {first}', timeout=4)
      width(1440, True)
      self.click(f'{row(one)} .conv-main', modifiers=4)    # Cmd
      c.wait_for(f"{tabs}.join() === 'conv:{first},conv:{one}'", timeout=4)
      self.click(f'{row(two)} .conv-main', button='middle')
      c.wait_for(f"{tabs}.includes('conv:{two}')", timeout=4)
      self.assertEqual(c.eval(OPEN_CHAT), first, 'both opened in the background')
    with self.subTest('drawn in a wide window, then narrowed'):
      c.navigate(self.home.base + '/')
      c.wait_for(f"!!S.board && !!document.querySelector({J(row(two))}) && canUseChatTabs()", timeout=20)
      width(900, False)
      show_list()
      self.click(f'{row(two)} .conv-main', modifiers=4)
      c.wait_for(f'{OPEN_CHAT} === {two}', timeout=4)      # no tabs in this window, so it opens in place

  def test_8_dismiss_and_pin_show_at_once_after_a_new_read(self):
    chats = [self.say(name, 'owner') for name in AGENTS]
    project = self.projects(1, 1)[0]
    task = next(t for p in self.home.owner.call('GET', '/api/v1/projects')['projects'] if p['id'] == project['id'] for t in p['tasks'])['id']
    with self.home.app.db.tx() as conn:
      conn.execute("UPDATE tasks SET status='in_progress', watchdog_enabled=1, watchdog_nudges=2, watchdog_last_nudge_at=?, watchdog_tripped_at=? WHERE id=?", (time.time() + 3600, time.time() - 300, task))
    c = self.open()
    stalled = f'[data-needs-key="s:{task}"]'
    c.wait_for(f"!!document.querySelector('#needs {stalled}')", timeout=8)
    self.home.owner.call('PATCH', f'/api/v1/tasks/{task}', {'title': 'A new title'})     # redraws the row, but not its Dismiss
    c.wait_for(f"document.querySelector('#needs {stalled} .needs-name').textContent.endsWith('A new title')", timeout=8)
    c.eval('window.__old = S.convs; loadConvs().then(() => renderConvList()); void 0')
    c.wait_for('S.convs !== __old', timeout=8)
    # From here on the server's news stay away: only the click itself can change the page.
    c.eval("""(() => { const real = window.fetch;
      window.fetch = (url, opts) => (opts?.method || 'GET') === 'GET' && /\\/api\\/v1\\/(board|conversations)\\?/.test(url) ? new Promise(() => {}) : real(url, opts); })()""")
    pinned = "[...document.querySelectorAll('.conv-group[data-group=pinned] .conv-row')].map((r) => +r.dataset.convId)"
    self.click(f'{row(chats[2])} .conv-pin')
    c.wait_for(f'{pinned}.includes({chats[2]})', timeout=2)
    c.eval("setTab('agents')")
    self.click(f'.hook-wait:has({stalled}) button.quiet')
    c.wait_for(f"!document.querySelector('#needs {stalled}')", timeout=4)


if __name__ == '__main__':
  unittest.main()
