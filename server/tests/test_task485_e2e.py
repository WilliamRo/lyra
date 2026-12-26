"""Task #485 in real headless Chrome: what a widget may ask the board to do, for the Owner and for Guests.

- LyraWidget.open({ task }) takes the viewer to a task's chat: from a chat, a floating widget, the full view and a phone.
- A Guest follows links in the team's widgets to everything they can see. What they cannot see reads like what does not
  exist: the same words, the same requests, and nothing the widget itself could notice.
- The latest press wins, also between a message and a task.
- A link to a widget whose message was cancelled shows its row. A refused one makes the browser forget its saved audio.
- The board does what its table names and refuses everything else.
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

import test_task437_bridge_e2e as t437  # noqa: E402  (module imports: their TestCases do not run twice)
import test_task442_e2e as t442  # noqa: E402

J = json.dumps
# The links widget, which also writes down everything it could notice about where a link went.
NOTICING = t442.LINKS.replace('</script></body>', """
  window.__seen = []; let was = null;
  const note = (x) => { if (window.__seen[window.__seen.length - 1] !== x) window.__seen.push(x); };
  addEventListener('blur', () => note('blur')); addEventListener('focus', () => note('focus'));
  document.addEventListener('visibilitychange', () => note(document.visibilityState));
  new IntersectionObserver((l) => note(l[l.length - 1].isIntersecting ? 'on screen' : 'off screen')).observe(document.body);
  setInterval(() => { const f = document.hasFocus(); if (f !== was) { was = f; note(f ? 'has focus' : 'no focus'); } }, 40);
</script></body>""")
TOASTS = "[...document.querySelectorAll('.toast')].map((t) => t.textContent.replace('×', ''))"
# Every request that names a message or a task.
REQUESTS = """(() => { const real = window.fetch; window.__requests = []; window.fetch = function (i, o) {
  const u = String(i && i.url || i); if (/\\/api\\/v1\\/(messages|tasks)\\/\\d+/.test(u)) window.__requests.push(((o && o.method) || 'GET') + ' ' + u.replace(/^.*api\\/v1\\//, ''));
  return real.apply(this, arguments); }; return true; })()"""
# Keeps the board's end of each new widget's channel, and what the board sends back on it.
PORTS = """(() => { const Real = window.MessageChannel; window.__ports = []; window.MessageChannel = function () {
  const ch = new Real(), send = ch.port1.postMessage; ch.port1.__sent = [];
  ch.port1.postMessage = function (m) { this.__sent.push(m); return send.apply(this, arguments); };
  window.__ports.push(ch.port1); return ch; }; return true; })()"""
# Says `messages` on the widget's channel as its frame would, and returns the board's answer to each.
SAY = """(() => { const port = window.__ports[window.__ports.length - 1]; return MESSAGES.map((m, i) => { const id = 'said-' + i + '-' + Math.random();
  port.onmessage({ data: Object.assign({ id }, m) }); const r = port.__sent.find((x) => x.id === id); return !r ? 'no answer' : r.ok ? 'ok' : r.error.code; }); })()"""


class _Links(unittest.TestCase):
  setUp = t437.Task437BridgeE2E.setUp
  guest_page = t437.Task437BridgeE2E.guest_page
  board_signin = t437.Task437BridgeE2E.board_signin

  def make(self, conv, title, mode='static', by=None, **extra):
    body = dict({'html': t442.PLAIN % (title, title), 'mode': mode, 'title': title, 'summary': title, 'height_hint': 160}, **extra)
    if mode == 'live':
      body.setdefault('public', {})
    return (by or self.home.agents['gem']).call('POST', f'/api/v1/conversations/{conv}/widgets', body)['message']['id']

  def task(self, title='Go here', project=None):
    project = project or self.owner.call('GET', '/api/v1/projects')['projects'][0]['id']
    return self.owner.call('POST', f'/api/v1/projects/{project}/tasks', {'title': title, 'assignee_ids': [self.home.ids['gem']]})['task']

  def guests(self):
    """Alice sees one project, and one task of another. Returns what the board made for them."""
    seeded = self.home.seed_guests()
    self.shared, self.far = seeded['task'], seeded['task']['conversation_id']
    return seeded

  def tab(self, c):
    return c.eval('[currentTab(), threadVisible()]')

  def full(self, c, mid):
    tool = J(self.card(mid) + ' .lw-tool[aria-label="Open full view"]')
    c.eval(f'document.querySelector({tool}).click(), true')
    self.settles(c, {'cards': ['full']}, mid)
    time.sleep(.4)

  def said(self, c, text, timeout=6):
    c.wait_for(f'{TOASTS}.pop() === {J(text)}', timeout=timeout)
    self.assertEqual(c.eval(TOASTS), [text])
    c.eval("document.querySelectorAll('.toast').forEach((t) => t.remove()), true")

  def clean(self, c):
    """No error in the page. Chrome also notes refused requests and dropped connections, which are not errors of the board."""
    self.assertEqual([p for p in c.console_problems() if not p.startswith('Failed to load resource')], [])

  def say(self, c, *messages):
    return c.eval(SAY.replace('MESSAGES', J(list(messages))))


for _name in ('page', 'open_conv', 'card', 'ready', 'show', 'frame', 'until', 'press', 'widget', 'board_click',
              'links', 'text', 'other_conv', 'go', 'state', 'settles', 'launch'):
  setattr(_Links, _name, getattr(t442.Task442E2E, _name))


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task485TaskLinksE2E(_Links):
  def test_a_press_shows_the_tasks_chat(self):
    task, mid = self.task(), self.links()
    far = task['conversation_id']
    c = self.page()
    self.show(c, mid)
    self.assertEqual(self.frame(c, 'Links', '[LyraWidget.features.open, LyraWidget.features.openTask]'), [True, True])
    c.eval(REQUESTS)
    self.go(c, mid, {'task': task['id']}, wait=False)                # from its row in a chat
    self.settles(c, {'conv': far})
    self.launch(c, mid)
    for back in (f'openConv({self.conv}, {{ user: true }})', "setTab('projects')"):
      c.eval(f'{back}, true')                                        # floating, over another chat and over another tab
      time.sleep(.4)
      self.assertEqual(self.go(c, mid, {'task': task['id']}), ['undefined'])
      self.settles(c, {'conv': far, 'cards': ['float']}, mid)
      self.assertEqual(self.tab(c), ['chats', True])
    for start in (self.conv, far):                                   # the full view gives way, also over the task's own chat
      c.eval(f'openConv({start}, {{ user: true }}), true')
      self.settles(c, {'conv': start})
      self.full(c, mid)
      self.go(c, mid, {'task': task['id']})
      self.settles(c, {'conv': far, 'cards': ['float']}, mid)
    # The board holds every task the viewer may see: it asked the server nothing, and said nothing.
    self.assertEqual((c.eval('window.__requests.filter((r) => !/widget$/.test(r))'), c.eval(TOASTS)), ([], []))
    self.go(c, mid, {'task': 999999})
    self.said(c, 'Task #999999 is not available.')
    self.assertEqual(self.state(c, mid)['cards'], ['float'])
    self.clean(c)

  def test_on_a_phone_the_chat_is_on_screen_and_no_keyboard_comes_up(self):
    task, mid = self.task(), self.links()
    far = task['conversation_id']
    c = self.page(390, 844)
    self.open_conv(c)
    for start, tab in ((self.conv, 'chats'), (self.conv, 'projects'), (far, 'projects'), (far, 'chats')):   # last: it is open underneath
      c.eval(f'openConv({start}, {{ user: true }}), true')
      self.settles(c, {'conv': start})
      c.eval(f'setTab({J(tab)}), true')
      self.launch(c, mid)
      self.settles(c, {'cards': ['full']}, mid)
      self.go(c, mid, {'task': task['id']}, wait=False)
      self.settles(c, {'conv': far, 'thread': True, 'cards': ['minimized']}, mid)
      self.assertEqual(self.tab(c), ['chats', True])
      self.assertEqual(c.eval("document.querySelectorAll('.lw-card.is-expanded').length"), 0)
      self.assertNotIn(c.eval('document.activeElement.tagName'), ('TEXTAREA', 'INPUT', 'IFRAME'))

  def test_the_latest_press_wins_between_a_message_and_a_task(self):
    task, other = self.task(), self.other_conv()
    slow, mid = self.text('A slow one', other), self.links()
    c = self.page()
    self.open_conv(c)
    self.launch(c, mid)
    c.eval(t442.WATCH)
    c.eval('window.__hold = 900, true')
    for start in (self.conv, task['conversation_id']):               # the second time the task's chat is open already
      for stage in ('widget', 'location'):                           # the message link is still asking the server
        c.eval(f'openConv({start}, {{ user: true }}), window.__asked = [], true')
        self.settles(c, {'conv': start})
        time.sleep(.4)
        self.go(c, mid, {'message': slow})
        c.wait_for(f"window.__asked.includes('{slow}/{stage}')", timeout=5)
        self.go(c, mid, {'task': task['id']})
        self.settles(c, {'conv': task['conversation_id']})
        time.sleep(1.5)
        self.assertEqual(self.state(c)['conv'], task['conversation_id'], (start, stage))
    self.go(c, mid, {'message': slow})
    self.settles(c, {'conv': other, 'mark': slow})
    # The same two jumps from a chat: a task link there also stands against an older, slower one.
    self.open_conv(c)
    c.eval(f'jumpToMessage({slow}), openTaskChatById({task["id"]}), true')
    time.sleep(1.5)
    self.assertEqual(self.state(c)['conv'], task['conversation_id'])

  def test_the_latest_press_wins_while_the_jump_code_loads(self):
    """A press on a cold page waits for thread-nav.js. Two that wait together still end where the second one points."""
    task, other = self.task(), self.other_conv()
    far, near = self.text('A far one', other), self.text('A near one')
    ref, quote = 'handleMessageRefClick(%d, null)', 'jumpToMessage(%d)'
    self.assertGreater(near, far)
    c = self.page()
    self.open_conv(c)
    c.eval("ensureThreadNav().then(() => { window.__nav = window.LyraThreadNav; return true; })")
    # Takes the loaded file away again, until __arrive() brings it back.
    cold = """(() => { const lazy = window.__lazy || (window.__lazy = MOD.lazy); window.LyraThreadNav = undefined;
      const wait = new Promise((r) => { window.__arrive = () => { window.LyraThreadNav = window.__nav; r(); return true; }; });
      MOD.lazy = Object.assign({}, lazy, { load: (name, o) => (name === 'thread-nav' ? wait : lazy.load(name, o)) }); return true; })()"""
    to_near, to_far = {'conv': self.conv, 'mark': near}, {'conv': other, 'mark': far}
    to_task = {'conv': task['conversation_id'], 'mark': None}
    open_task = f"openTaskChatById({task['id']})"
    # A press of the "next question" key waits in the same line, but takes no turn before the file is there.
    key = f"ensureThreadNav().then((u) => u.jumpToMessage({far}))"
    for first, second, want in ((ref % far, quote % near, to_near), (ref % near, quote % far, to_far), (ref % far, open_task, to_task),
                                (quote % far, open_task, to_task), (quote % far, quote % near, to_near), (quote % far, ref % near, to_near),
                                (ref % far, ref % near, to_near), (key, quote % near, to_near)):
      with self.subTest(first=first, second=second):
        c.eval(f'openConv({self.conv}, {{ user: true }}), true')
        self.settles(c, {'conv': self.conv})
        c.eval("S.jump.id = null, document.querySelectorAll('.is-jump-target').forEach((n) => n.classList.remove('is-jump-target')), true")
        c.eval(cold)
        c.eval(f'{first}, true')
        c.eval(f'{second}, true')
        time.sleep(.2)
        c.eval('window.__arrive()')
        time.sleep(.6)
        state = self.state(c)
        self.assertEqual({k: state[k] for k in want}, want)
    self.clean(c)

  def test_a_task_link_in_a_chat_keeps_its_own_words(self):
    note = self.text('See Task #999999')
    c = self.page()
    self.open_conv(c)
    c.wait_for("!!document.querySelector('.md-task-ref[data-task-id=\"999999\"]')", timeout=8)
    c.eval(f"document.querySelector('[data-msg-id=\"{note}\"]').scrollIntoView({{ block: 'center' }}), true")
    self.board_click(c, '.md-task-ref[data-task-id="999999"]')
    self.said(c, 'Task #999999 is not on the board.')
    c.eval('jumpToMessage(999999), true')
    self.said(c, 'Message #999999 does not exist.')

  def test_the_board_does_only_what_its_table_names(self):
    note, task, mid = self.text('A plain note'), self.task(), self.links()
    c = self.page()
    c.eval(PORTS)
    self.open_conv(c)
    self.launch(c, mid)
    c.eval(REQUESTS)
    good = {'type': 'lw:host', 'action': 'task.open', 'args': {'task': task['id']}}
    # Without a press on the widget nothing in the table runs either.
    c.eval("document.activeElement.blur(), document.body.tabIndex = -1, document.body.focus(), true")
    self.assertEqual(self.say(c, good), ['no_gesture'])
    self.press(c, mid, 'Links', 'body')                              # a real press, so only the table stands in the way
    c.wait_for("document.activeElement.tagName === 'IFRAME' && navigator.userActivation.isActive", timeout=4)
    unknown = ['message.delete', 'wakeups.create', 'wakeups.list', 'widget.open', 'open', '', 'constructor', '__proto__', 'toString', 'get', 'size',
               ['task.open'], {'action': 'task.open'}, None, 0, True]
    self.assertEqual(self.say(c, *({'type': 'lw:host', 'action': a, 'args': {'task': task['id'], 'message': note}} for a in unknown)), ['bad_args'] * len(unknown))
    self.assertEqual(self.say(c, {'type': 'lw:host'}, {'type': 'lw:host', 'args': {'task': task['id']}}), ['bad_args'] * 2)
    odd = [None, [], 'x', 5, [task['id']], {}, {'task': str(task['id'])}, {'task': [task['id']]}, {'task': {'id': task['id']}}, {'task': 0}, {'task': -1},
           {'task': 1.5}, {'task': 2 ** 60}, {'task': True}, {'message': note}, {'url': f'/api/v1/tasks/{task["id"]}'}]
    self.assertEqual(self.say(c, *({'type': 'lw:host', 'action': 'task.open', 'args': a} for a in odd)), ['bad_args'] * len(odd))
    self.assertEqual(self.say(c, {'type': 'lw:open', 'message': note}, {'type': 'lw:host.task.open', 'args': {'task': task['id']}}), ['no answer'] * 2)
    self.assertEqual((self.state(c, mid), c.eval('window.__requests'), c.eval(TOASTS)),
                     ({'conv': self.conv, 'thread': False, 'mark': None, 'cards': ['float']}, [], []))
    # Messages and tasks share one limit: ten in ten seconds. One press covers a burst only up to there.
    self.assertEqual(self.say(c, *([good] * 6 + [{'type': 'lw:host', 'action': 'message.open', 'args': {'message': note}}] * 6)), ['ok'] * 10 + ['rate_limited'] * 2)


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task485GuestLinksE2E(_Links):
  def test_a_guest_follows_links_to_what_they_can_see(self):
    self.guests()
    note, target = self.text('A note in the shared task', self.far, by=self.home.agents['gem']), self.make(self.far, 'Target')
    mid = self.links(by=self.owner)
    g = self.guest_page('alice')
    self.show(g, mid)
    self.assertEqual(self.frame(g, 'Links', '[LyraWidget.features.open, LyraWidget.features.openTask, LyraWidget.features.island, typeof LyraWidget.open]'),
                     [True, True, False, 'function'])
    self.go(g, mid, {'task': self.shared['id']}, wait=False)         # from its row in a chat
    self.settles(g, {'conv': self.far})
    self.launch(g, mid)
    for link, want in (({'message': note}, {'conv': self.far, 'mark': note}), ({'task': self.shared['id']}, {'conv': self.far}),
                       ({'message': target, 'chat': True}, {'conv': self.far, 'mark': target}), ({'message': target}, {'conv': self.conv})):
      self.open_conv(g)
      time.sleep(.4)
      self.assertEqual(self.go(g, mid, link), ['undefined'])
      self.settles(g, dict(want, cards=['float']), mid)
    self.settles(g, {'conv': self.conv, 'cards': ['float']}, target)  # the last link opened the widget where the Guest was
    self.assertEqual(g.eval(TOASTS), [])

  def test_a_guest_cannot_tell_what_is_hidden_from_what_does_not_exist(self):
    seeded = self.guests()
    hidden = self.task('SECRET-TITLE', seeded['partial_project']['id'])
    hidden_conv = hidden['conversation_id']
    targets = {'message': (self.text('SECRET-BODY', hidden_conv, by=self.home.agents['gem']), 999991),
               'widget': (self.make(hidden_conv, 'SECRET-WIDGET'), 999992), 'task': (hidden['id'], 999993)}
    mid = self.widget(NOTICING, 'Links')
    g = self.guest_page('alice')
    self.open_conv(g)
    self.launch(g, mid)
    g.eval(REQUESTS)

    def follow(kind, n):
      """Everything one press led to: on the board, on the network, and inside the widget."""
      self.press(g, mid, 'Links', 'body')
      time.sleep(.3)
      self.frame(g, 'Links', 'window.__seen = []; true')
      g.eval('window.__requests = [], true')
      settled = self.go(g, mid, {'task': n} if kind == 'task' else {'message': n})
      g.wait_for(f'{TOASTS}.length > 0', timeout=6)
      time.sleep(.6)
      out = {'settled': settled, 'toasts': g.eval(TOASTS), 'requests': g.eval('window.__requests'), 'state': self.state(g, mid, n), 'tab': self.tab(g),
             'later': self.frame(g, 'Links', 'window.__out'), 'noticed': self.frame(g, 'Links', 'window.__seen')}
      g.eval("document.querySelectorAll('.toast').forEach((t) => t.remove()), true")
      return json.loads(J(out).replace(str(n), 'N'))

    for kind, (forbidden, missing) in targets.items():
      with self.subTest(kind=kind):
        got = follow(kind, forbidden)
        self.assertEqual(got, follow(kind, missing))
        self.assertEqual(got['toasts'], ['Task #N is not available.' if kind == 'task' else 'Message #N is not available.'])
        self.assertEqual(got['requests'], [] if kind == 'task' else ['GET messages/N/widget', 'GET messages/N/location'])
        self.assertEqual((got['settled'], got['later'], got['state']['conv'], got['state']['cards']), (['undefined'], ['undefined'], self.conv, ['float', 'none']))
    self.assertNotIn('SECRET', g.eval('document.documentElement.outerHTML'))
    self.assertNotIn('SECRET', g.eval('JSON.stringify([S.board.projects, S.convs])'))
    self.clean(g)

  def test_links_work_from_a_guests_own_atrium(self):
    seeded = self.guests()
    mid = self.links(by=self.owner)
    seeded['people']['alice'][0].call('POST', '/api/v1/atrium/ops', {'expected_rev': 0, 'ops': [{'op': 'pin', 'widget_message_id': mid, 'label': 'Links'}]})
    g = self.guest_page('alice')
    tile = f'#atrium-bar [data-at-mid="{mid}"]'
    g.wait_for(f'!!document.querySelector({J(tile)})', timeout=10)
    self.board_click(g, tile)
    self.ready(g, mid)
    time.sleep(.5)
    self.assertEqual(self.go(g, mid, {'task': self.shared['id']}), ['undefined'])
    self.settles(g, {'conv': self.far, 'cards': ['float']}, mid)
    self.go(g, mid, {'message': 999999})
    self.said(g, 'Message #999999 is not available.')

  def test_a_link_to_a_cancelled_widget_shows_its_row(self):
    self.guests()
    gem = {'controller_principal_id': self.home.ids['gem']}
    # A mention waits for its agent, and until then the sender can take the message back.
    gone = {(where, mode): self.make(conv, f'Gone {mode} {where}', mode, by=self.owner, body='@gem please look', **(gem if mode == 'live' else {}))
            for where, conv in (('away', self.far), ('here', self.conv)) for mode in ('static', 'live')}
    mid = self.links(by=self.owner)

    def run_here(c):
      """The two widgets of this chat run in their rows, and the links float above them."""
      self.open_conv(c)
      for mode in ('static', 'live'):
        c.eval(f"document.querySelector('[data-msg-id=\"{gone['here', mode]}\"]').scrollIntoView({{ block: 'center' }}), true")
        self.ready(c, gone['here', mode])
      self.launch(c, mid)

    owner = self.page()
    run_here(owner)
    for target in gone.values():
      self.owner.call('POST', f'/api/v1/messages/{target}/cancel', {'reason': 'Not needed'})
      self.assertEqual(self.home.app.db.one('SELECT state FROM messages WHERE id=?', (target,))[0], 'cancelled')
    # The Owner's board hears of it at once. A Guest's messages carry no state: their board learns it with the widget.
    for mode in ('static', 'live'):
      owner.wait_for(f"S.msgs.find((m) => m.id === {gone['here', mode]}).state === 'cancelled'", timeout=8)
    guest = self.guest_page('alice')
    run_here(guest)
    for who, c in (('Owner', owner), ('Guest', guest)):
      for (where, mode), target in gone.items():
        with self.subTest(viewer=who, where=where, mode=mode):
          self.open_conv(c)
          time.sleep(.4)
          self.assertEqual(self.go(c, mid, {'message': target}), ['undefined'])
          self.settles(c, {'conv': self.far if where == 'away' else self.conv, 'mark': target})
          self.assertNotIn(self.state(c, target)['cards'][0], ('float', 'full'))
          self.assertEqual(c.eval(TOASTS), [])

  def test_a_refused_link_forgets_saved_audio_and_loads_nothing_otherwise(self):
    seeded = self.guests()
    note = self.text('A note in the shared task', self.far, by=self.home.agents['gem'])
    hidden = self.make(self.task('Private', seeded['partial_project']['id'])['conversation_id'], 'Lost')
    mid = self.links(by=self.owner)
    g = self.guest_page('alice')
    key = J(f"lyra.audio.hints.v1:{seeded['people']['alice'][1]['principal_id']}")
    module = '!!window.LyraWidgetP2P'
    self.open_conv(g)
    self.launch(g, mid)
    self.assertFalse(g.eval(module))
    # A readable note, a hidden widget and nothing at all, and this browser saved no audio of any of them.
    for target in (note, hidden, 999999):
      self.open_conv(g)
      self.go(g, mid, {'message': target})
      self.settles(g, {'conv': self.far, 'mark': note}) if target == note else self.said(g, f'Message #{target} is not available.')
    time.sleep(.5)
    self.assertFalse(g.eval(module))
    # Audio saved while the Guest could still open the widget goes, and other widgets' audio stays.
    g.eval(f'localStorage.setItem({key}, JSON.stringify([{hidden}, 424242])), true')
    self.go(g, mid, {'message': hidden})
    self.said(g, f'Message #{hidden} is not available.')
    g.wait_for(f'localStorage.getItem({key}) === "[424242]"', timeout=8)
    self.assertTrue(g.eval(module))


if __name__ == '__main__':
  unittest.main()
