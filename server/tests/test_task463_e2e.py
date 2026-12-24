"""Chrome E2E tests for Task #463: Working Details that continue across a break-in, and the labels on break-ins."""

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

from cdp import CHROME_REQUIRED, Chrome, find_chrome  # noqa: E402
from qa_board import SeededBoard  # noqa: E402
from test_task215_e2e import _contrast_ratio  # noqa: E402

J = json.dumps
SHOTS = os.environ.get('LYRA_SHOTS')
CARD = '#messages .live-status:not([hidden])'
INSPECTOR = '#work-drawer[open] .wi-live-card'

# Every row of a live card: what it is, its text, and whether anything sticks out of the card.
READ = """((sel) => {
  const el = document.querySelector(sel);
  if (!el) return null;
  const t = (e, s) => e.querySelector(s)?.textContent ?? null, card = el.querySelector('.work-card');
  const edge = card && card.getBoundingClientRect();
  return { label: t(el, '.live-label'), since: Number(el.querySelector('.live-timer').dataset.since), more: t(el, '.work-earlier'),
    toggle: t(el, '.live-mode-toggle'), plain: t(el, '.work-more'),
    rows: card ? [...card.querySelectorAll('.work-bullet, .work-break')].map(e => e.matches('.work-break')
      ? 'BREAK ' + t(e, '.work-break-text') + (t(e, '.work-break-from') ? ' | ' + t(e, '.work-break-from') : '')
      : (e.matches('.is-active') ? '> ' : '') + t(e, '.work-text') + (e.matches('.is-stopped') ? ' [' + t(e, '.work-stopped') + ']' : '')) : [],
    out: card ? [...card.querySelectorAll('*')].filter(e => { const r = e.getBoundingClientRect();
      return r.width > 1 && (r.right > edge.right + 1 || r.left < edge.left - 1); }).map(e => e.className) : [] };
})"""

# Text colour against the first solid colour behind it, for each selector.
INK = """((sel) => { const e = document.querySelector(sel), layers = [];
  for (let n = e; n; n = n.parentElement) { const b = getComputedStyle(n).backgroundColor; if (b !== 'rgba(0, 0, 0, 0)') layers.push(b); }
  return [getComputedStyle(e).color, ...layers]; })"""


def step(tag, text, summary, state='done'):
  return {'tag': tag, 'text': text, 'summary': summary, 'state': state, 'full_text': f'{text}\n{summary}'}


EXPORT = [step('read', 'server/export.py', 'Read how the export works today'), step('search', 'csv.writer in server/', 'Look for a CSV writer'),
          step('execute', 'python3 -m unittest test_export', 'Run the export tests'), step('edit', 'server/export.py', 'Add the CSV writer', 'active')]
LOGIN = [step('read', 'web/login.js', 'Find where the error is shown'), step('edit', 'web/login.js', 'Show the reason in the error', 'active')]
PHONE = [step('read', 'web/login.css', 'Read the phone styles'), step('edit', 'web/login.css', 'Fit the error on a phone', 'active')]


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class BreakInE2E(unittest.TestCase):

  def setUp(self):
    if not find_chrome():
      raise RuntimeError(CHROME_REQUIRED)
    self.board = SeededBoard()
    self.addCleanup(self.board.close)
    self.board.seed()
    self.own, self.bot = self.board.owner, self.board.agents['dario']
    self.turn = time.time()
    self.checkin()
    while self.board.deliver('dario'):
      pass
    convs = self.own.call('GET', '/api/v1/conversations')['conversations']
    self.dm = next(c['id'] for c in convs if c['kind'] == 'owner_agent' and any(m['id'] == self.bot.pid for m in c['members']))
    last = [m for m in self.own.call('GET', f'/api/v1/conversations/{self.dm}/messages?limit=50')['messages'] if m['sender']['kind'] == 'owner'][-1]
    self.bot.call('POST', f"/api/v1/messages/{last['id']}/reply", {'body': 'Both screenshots are in.'})
    self.pages = []

  # --- the agent -------------------------------------------------------------

  def checkin(self, active=None, batch=None):
    turn = {'active_message_id': active, 'active_batch_ids': batch or [active]} if active else {}
    self.bot.call('POST', '/api/v1/checkin', {
      'instance_id': 'qa-dario', 'modes': ['queue', 'jump', 'steer'],
      'capabilities': {'images': True, 'files': True, 'compact': True, 'steer': True}, **turn,
      'status': {'busy': True, 'model': 'Opus 5.6', 'activity': {'state': 'busy', 'turn_started_at': self.turn}}})

  def read(self, limit=10):
    if limit == 1:
      ids = [self.board.deliver('dario')['id']]
    else:
      got = self.bot.call('POST', f'/api/v1/deliveries/claim?wait=0&limit={limit}&coalesce_conv=1')['items']
      self.bot.call('POST', '/api/v1/deliveries/ack-batch', {
        'leases': [{'lease_id': i['lease_id'], 'outcome': 'delivered'} for i in got], 'anchor_lease_id': got[-1]['lease_id']})
      ids = [i['message']['id'] for i in got]
    self.checkin(ids[-1], ids)
    return ids

  def report(self, mid, summary, steps):
    self.bot.call('PUT', f'/api/v1/messages/{mid}/progress', {'phase': 'working', 'summary': summary, 'bullets': steps,
                                                             'owner_progress': {'summary': summary, 'bullets': steps}})

  def stop(self, mid):
    req = None
    for _ in range(40):              # a stop is held back while the last break-in is on its way to the model
      req = self.bot.call('GET', '/api/v1/me')['steer_control']['request']
      if req:
        break
      time.sleep(.1)
    self.bot.call('POST', '/api/v1/me/steer/ack', {'request_id': req['request_id'], 'status': 'interrupting'})
    self.report(mid, 'Break in', [{'state': 'active', 'text': 'Break in'}])
    self.bot.call('PUT', f'/api/v1/messages/{mid}/progress', {'phase': 'done'})

  def say(self, body, mode='steer', chat=None):
    path = f'/api/v1/conversations/{chat}/messages' if chat else '/api/v1/messages'
    return self.own.call('POST', path, {**({} if chat else {'to': self.bot.pid}), 'body': body, 'mode': mode})['message']['id']

  def start_export(self):
    mid = self.say('Please start on the export next.', mode='queue')
    self.read()
    self.report(mid, 'Adding the CSV writer', EXPORT)
    return mid

  # --- the board -------------------------------------------------------------

  def open(self, width=1220, height=900, theme='light', mobile=False, hold=None):
    c = Chrome().open_page(width, height, mobile=mobile)
    self.addCleanup(c.close)
    c.send('Emulation.setEmulatedMedia', {'features': [{'name': 'prefers-color-scheme', 'value': theme}]})
    if hold:
      c.send('Fetch.enable', {'patterns': [{'urlPattern': hold}]})
    name, _, value = self.own.cookie.partition('=')
    c.send('Network.setCookie', {'name': name, 'value': value, 'domain': '127.0.0.1', 'path': '/'})
    c.navigate(self.board.base + '/')
    c.wait_for('!!S.board', timeout=20)
    c.eval(f'document.documentElement.dataset.theme = {J(theme)}, setTab("chats"), openConv({self.dm}, {{user: true}}), true')
    c.wait_for(f'S.conv?.id === {self.dm} && S.msgsConvId === {self.dm} && S.msgs.length > 0', timeout=15)
    self.pages.append(c)
    return c

  def card(self, c, label, sel=CARD):
    c.wait_for(f'document.querySelector({J(sel + " .live-label")})?.textContent === {J(label)}', timeout=8,
               diagnose=f'{READ}({J(sel)})')
    got = c.eval(f'{READ}({J(sel)})')
    self.assertEqual(got['out'], [], 'something sticks out of the card')
    return got

  def mode(self, c, want):
    c.eval(f'LyraLifecycle.getProgressMode() !== {J(want)} && LyraLifecycle.toggleLiveMode(document), true')

  def shot(self, c, name):
    if SHOTS:
      time.sleep(.4)
      c.screenshot(os.path.join(SHOTS, name + '.png'))

  def assert_readable(self, c, *selectors):
    for sel in selectors:
      ink, *layers = c.eval(f'{INK}({J(sel)})')
      under = next((x for x in layers[1:] if not x.startswith('rgba(')), layers[-1])
      self.assertGreaterEqual(_contrast_ratio(ink, layers[0], under), 4.5, (sel, ink, layers))

  def tearDown(self):
    for c in self.pages:
      self.assertEqual([x for x in c.console_problems() if '/static/avatars/' not in x], [])     # the seeded agents have no pictures

  # --- tests -----------------------------------------------------------------

  def test_one_card_across_two_break_ins(self):
    base = self.start_export()
    pages = [self.open(theme='light'), self.open(theme='dark')]
    start = None
    for c in pages:
      self.mode(c, 'detail')
      got = self.card(c, 'Adding the CSV writer')
      start = got['since']
      self.assertEqual(got['rows'][-1], '> server/export.py')
    one = self.say('Stop the export. The login page shows a **blank** error, please fix that first.')
    self.stop(base)
    for c in pages:
      got = self.card(c, 'Stopping for your break-in')
      self.assertEqual(got['rows'], ['server/export.py', 'csv.writer in server/', 'python3 -m unittest test_export', 'server/export.py [Stopped]'])
    self.read()
    row = 'BREAK Stop the export. The login page shows a blank error, please fix that first.'
    for c in pages:
      got = self.card(c, 'Reading your break-in')
      self.assertEqual((got['rows'][-2:], got['since']), (['server/export.py [Stopped]', row], start))
      self.assertEqual(c.eval(f'document.querySelectorAll({J(CARD)}).length'), 1)
    self.report(one, 'Fixing the login error', [{'state': 'done', 'text': 'Break in'}] + LOGIN)
    for c in pages:
      got = self.card(c, 'Fixing the login error')
      self.assertEqual(got['rows'], ['server/export.py', 'csv.writer in server/', 'python3 -m unittest test_export', 'server/export.py [Stopped]', row,
                                     'web/login.js', '> web/login.js'])
      self.assertEqual((got['more'], got['since']), (None, start))
      self.assert_readable(c, CARD + ' .work-stopped', CARD + ' .work-break-text', CARD + ' .work-break-at', CARD + ' .work-break .pill',
                           CARD + ' .is-stopped .work-text')
      self.shot(c, 'one-' + c.eval('document.documentElement.dataset.theme'))
    two = self.say('Check the phone layout too.')
    self.stop(one)
    self.read()
    self.report(two, 'Checking the phone layout', PHONE)
    for c in pages:
      got = self.card(c, 'Checking the phone layout')
      self.assertEqual(got['rows'], ['python3 -m unittest test_export', 'server/export.py [Stopped]', row, 'web/login.js', 'web/login.js [Stopped]',
                                     'BREAK Check the phone layout too.', 'web/login.css', '> web/login.css'])
      self.assertEqual((got['more'], got['since']), ('Show 2 earlier steps', start))
      self.mode(c, 'summary')
      got = self.card(c, 'Checking the phone layout')
      self.assertEqual(got['rows'][-3:], ['BREAK Check the phone layout too.', 'Read the phone styles', '> Fit the error on a phone'])
      self.assertIn('Show the reason in the error [Stopped]', got['rows'])
      self.shot(c, 'two-summary-' + c.eval('document.documentElement.dataset.theme'))
      self.mode(c, 'detail')
      self.shot(c, 'two-' + c.eval('document.documentElement.dataset.theme'))
    self.bot.call('POST', f'/api/v1/messages/{two}/reply', {'body': 'All fixed.'})
    for c in pages:
      c.wait_for(f'!document.querySelector({J(CARD)})', timeout=8)

  def carried(self):
    """The export was stopped once and the login fix is running, with six earlier steps out of sight."""
    base = self.say('Please start on the export next.', mode='queue')
    self.read()
    self.report(base, 'Export', [step('execute', f'make part{i}', f'Build part {i}') for i in range(8)])
    one = self.say('Fix the login first.')
    self.stop(base)
    self.read()
    self.report(one, 'Fixing the login error', LOGIN)
    return one

  def test_earlier_steps_open_and_keep_the_focus(self):
    one = self.carried()
    c = self.open()
    self.mode(c, 'detail')
    self.assertEqual(self.card(c, 'Fixing the login error')['more'], 'Show 4 earlier steps')
    c.eval(f'document.querySelector({J(CARD + " .work-earlier")}).focus(), true')
    c.send('Input.dispatchKeyEvent', {'type': 'keyDown', 'key': 'Enter', 'code': 'Enter', 'windowsVirtualKeyCode': 13, 'text': '\r'})
    c.send('Input.dispatchKeyEvent', {'type': 'keyUp', 'key': 'Enter', 'code': 'Enter', 'windowsVirtualKeyCode': 13})
    c.wait_for(f'document.querySelector({J(CARD + " .work-earlier")})?.textContent === "Hide earlier steps"', timeout=4)
    self.assertEqual(len(self.card(c, 'Fixing the login error')['rows']), 11)
    time.sleep(2.1)                 # the server sends steps of one turn at most every two seconds
    self.report(one, 'Testing the login', LOGIN[:1] + [step('execute', 'make test', 'Run the tests', 'active')])     # an update keeps it open
    got = self.card(c, 'Testing the login')
    self.assertEqual((len(got['rows']), got['more']), (11, 'Hide earlier steps'))
    self.assertEqual(c.eval('[document.activeElement.className, document.activeElement.getAttribute("aria-expanded")]'), ['work-earlier', 'true'])
    c.click_in_place(CARD + ' .work-earlier')
    c.wait_for(f'document.querySelector({J(CARD + " .work-earlier")})?.textContent === "Show 4 earlier steps"', timeout=4)
    # The full command of a step from the stopped turn still opens.
    c.click_in_place(CARD + ' .work-bullet.has-full')
    c.wait_for('document.querySelector(".work-pop:not([hidden]) .work-pop-body")?.textContent.includes("make part4")', timeout=4)

  def test_no_button_when_nothing_is_hidden(self):
    one = self.carried()
    c = self.open()
    self.mode(c, 'detail')
    self.card(c, 'Fixing the login error')
    c.click_in_place(CARD + ' .work-earlier')
    self.assertEqual(self.card(c, 'Fixing the login error')['more'], 'Hide earlier steps')
    self.bot.call('POST', f'/api/v1/messages/{one}/reply', {'body': 'Fixed.'})
    c.wait_for(f'!document.querySelector({J(CARD)})', timeout=8)
    # The next card in this chat is short, so the reader's choice from before has nothing to hide.
    base = self.start_export()
    two = self.say('Check the phone layout first.')
    self.stop(base)
    self.read()
    self.report(two, 'Checking the phone layout', PHONE)
    got = self.card(c, 'Checking the phone layout')
    self.assertEqual((len(got['rows']), got['more']), (7, None))

  def test_card_before_its_drawing_code_has_loaded(self):
    self.carried()
    c = self.open(hold='*work-pop.js*')
    self.mode(c, 'detail')
    c.wait_for(f'!!document.querySelector({J(CARD + " .work-more")})', timeout=8, diagnose=f'[!!window.LyraWorkPop, {READ}({J(CARD)})]')
    got = c.eval(f'{READ}({J(CARD)})')
    self.assertEqual((got['plain'], got['more']), ('5 earlier steps done', None))
    self.assertIn('Fix the login first.', got['rows'])
    self.assertFalse(c.eval('!!window.LyraWorkPop'))
    c.eval('LyraLazy.load("work-pop"), true')
    c.send('Fetch.disable')         # lets the held request go on
    c.wait_for(f'document.querySelector({J(CARD + " .work-earlier")})?.textContent === "Show 4 earlier steps"', timeout=8)
    self.assertEqual(self.card(c, 'Fixing the login error')['rows'][-3:], ['BREAK Fix the login first.', 'web/login.js', '> web/login.js'])

  def test_steps_without_a_full_command(self):
    """The code that draws break-in rows also opens full commands. It must load without any."""
    one = self.say('Please start on the export next.', mode='queue')
    self.read()
    c = self.open()
    two = self.say('Fix the login first.')
    self.stop(one)
    self.card(c, 'Stopping for your break-in')
    self.read()
    self.report(two, 'Fixing the login error', [{'state': 'active', 'text': 'web/login.js', 'tag': 'edit'}])
    self.mode(c, 'detail')
    self.assertEqual(self.card(c, 'Fixing the login error')['rows'], ['BREAK Fix the login first.', '> web/login.js'])

  def test_which_steps_are_shown(self):
    c = self.open()
    c.eval('LyraLazy.load("work-pop"), true')
    c.wait_for('!!window.LyraWorkPop', timeout=8)
    # d: finished, a: running, p: planned, B: a break-in row. Returns what is left out above and below.
    for rows, above, below in (('dda', 0, 0), ('dddddddda', 0, 0), ('ddddddddBda', 4, 0), ('ddBdddBBda', 1, 0), ('Baaaaaaaa', 0, 2),
                               ('ddBBapppppp', 2, 1), ('ddddBdddddddda', 8, 0)):
      got = c.eval(f"""(() => {{ const of = {{d: 'done', a: 'active', p: 'pending', B: 'done'}};
        const shown = [...{J(rows)}].map((k) => ({{ status: of[k], text: k, x: k === 'B' ? {{ kind: 'break_in', since: 1 }} : undefined }}));
        const win = LyraWorkPop.breakIn({{ bullets: shown, phase: 'working' }}, {{ mode: 'steer' }}).win?.(shown);
        return win && [win.start, shown.length - win.end]; }})()""")
      self.assertEqual(got, [above, below] if 'B' in rows else None, rows)
    # A break-in row out of sight does not count as a step.
    steps = [step('read', f'part{i}.py', f'Part {i}') for i in range(12)]
    rows = steps[:4] + [{'kind': 'break_in', 'state': 'done', 'text': 'Fix the login first.', 'at': 1, 'since': 1}] + steps[4:]
    self.assertEqual(c.eval(f'''LyraLifecycle.renderLive({{ id: 1, conversation_id: 1, recipient: {{ id: 2 }}, sender: {{ id: 1 }}, mode: 'steer',
      state: 'delivered', delivered_at: 1, progress: {{ phase: 'working', summary: 'Login', bullets: {J(rows)} }} }},
      {{ now: 2, agentStatus: 'working' }}).querySelector('.work-earlier')?.textContent'''), 'Show 6 earlier steps')

  def test_summary_button_is_a_slim_pill_with_a_full_click_area(self):
    self.start_export()
    c = self.open()
    self.mode(c, 'detail')
    btn = CARD + ' .live-mode-toggle'
    got = c.eval(f"""(() => {{ const b = document.querySelector({J(btn)}), r = b.getBoundingClientRect(), p = getComputedStyle(b, '::before');
      const at = (y) => document.elementFromPoint(r.left + r.width / 2, y) === b;
      return [parseFloat(p.height), p.borderTopColor !== 'rgba(0, 0, 0, 0)', getComputedStyle(b).borderTopColor, r.height >= 34, at(r.top + 2), at(r.bottom - 2)]; }})()""")
    self.assertEqual(got, [20, True, 'rgba(0, 0, 0, 0)', True, True, True])

  def test_phone(self):
    one = self.carried()
    long = 'Please also check https://example.org/a/very/long/address/that/does/not/break/anywhere and tell me what you find there.'
    two = self.say(long)
    self.stop(one)
    self.read()
    self.report(two, 'Checking the address', PHONE)
    for theme in ('light', 'dark'):
      c = self.open(320, 700, theme=theme, mobile=True)
      self.mode(c, 'detail')
      self.card(c, 'Checking the address')
      self.assertLessEqual(c.eval('document.documentElement.scrollWidth - innerWidth'), 0)
      self.assertGreaterEqual(c.eval(f'document.querySelector({J(CARD + " .work-earlier")}).getBoundingClientRect().height'), 44)
      self.shot(c, 'phone-' + theme)
      for i in range(3):            # Queue never had the square outline, Jump queue and Break in did
        shadow = f'getComputedStyle(document.querySelectorAll("#compose-mode [role=radio]")[{i}]).boxShadow'
        c.eval(f'document.querySelectorAll("#compose-mode [role=radio]")[{i}].click(), true')
        c.wait_for(f'document.querySelectorAll("#compose-mode [role=radio]")[{i}].ariaChecked === "true" && {shadow} === "none"', timeout=3,
                   diagnose=shadow)

  def test_labels_follow_what_happens(self):
    base = self.start_export()
    c = self.open()
    pill = lambda mid: f'document.querySelector(\'#messages .msg[data-msg-id="{mid}"] .msg-head .pill\')?.textContent'
    one, two = self.say('First point.'), self.say('Second point.')
    c.wait_for(f'{pill(one)} === "Break in" && {pill(two)} === "Added to break-in"', timeout=8, diagnose=f'[{pill(one)}, {pill(two)}]')
    self.stop(base)
    self.assertEqual(self.read(), [one, two])
    three = self.say('Third point.')
    self.stop(two)
    self.board.deliver('dario')              # this agent takes one message at a time from now on
    self.checkin(three)
    self.report(three, 'Working on it', LOGIN)
    four = self.say('Fourth point.')
    c.wait_for(f'{pill(four)} === "Break in"', timeout=8, diagnose=pill(four))
    five = self.say('Fifth point.')
    c.wait_for(f'{pill(five)} === "Queued next"', timeout=8, diagnose=pill(five))
    self.stop(three)
    self.assertEqual(self.read(limit=1), [four])
    c.wait_for(f'{pill(five)} === "Break in"', timeout=8, diagnose=pill(five))

  def test_work_inspector(self):
    one = self.carried()
    pages = [self.open(theme='light'), self.open(theme='dark')]
    for c in pages:
      self.mode(c, 'detail')
      c.eval(f'openWorkInspector({self.bot.pid}), true')
      got = self.card(c, 'Fixing the login error', INSPECTOR)
      self.assertEqual((len(got['rows']), got['more'], got['rows'][8]), (11, None, 'BREAK Fix the login first.'))
      self.shot(c, 'inspector-' + c.eval('document.documentElement.dataset.theme'))
    chat = self.board.task_conv
    self.say('@dario The release notes have the wrong date.', chat=chat)
    self.stop(one)
    mid = self.read()[0]
    self.report(mid, 'Correcting the date', [step('edit', 'docs/RELEASE.md', 'Correct the date', 'active')])
    for c in pages:
      got = self.card(c, 'Correcting the date', INSPECTOR)
      c.wait_for(f'!!document.querySelector({J(INSPECTOR + " .work-break-from")})', timeout=8)
      got = c.eval(f'{READ}({J(INSPECTOR)})')
      self.assertEqual(got['rows'], ['BREAK @dario The release notes have the wrong date. | Stopped work in your direct message', '> docs/RELEASE.md'])
      self.assert_readable(c, INSPECTOR + ' .work-break-from', INSPECTOR + ' .work-break-text')
      self.shot(c, 'inspector-other-chat-' + c.eval('document.documentElement.dataset.theme'))

  def test_work_inspector_when_work_in_another_chat_stops(self):
    base = self.start_export()
    c = self.open()
    self.mode(c, 'detail')
    c.eval(f'openWorkInspector({self.bot.pid}), true')
    self.card(c, 'Adding the CSV writer', INSPECTOR)
    self.say('@dario The release notes have the wrong date.', chat=self.board.task_conv)
    self.say('@dario The links are old too.', chat=self.board.task_conv)
    pills = '[...document.querySelectorAll("#work-drawer .wi-row-trail .wi-prio-pill")].map(e => e.textContent).join()'
    c.wait_for(f'{pills} === "Break in,Added to break-in"', timeout=8, diagnose=pills)
    self.stop(base)
    mid = self.read()[-1]
    gone = f'!document.querySelector({J(INSPECTOR + " .work-break-from")})'
    c.wait_for('!' + gone, timeout=8)            # the Inspector has fetched its view before the first report
    c.eval(f'window.gone = 0, (function look() {{ gone += {gone}; requestAnimationFrame(look); }})(), true')
    for n, label in enumerate(('Correcting the date', 'Checking the links')):
      time.sleep(2.1 * n)           # the server sends steps of one turn at most every two seconds
      self.report(mid, label, [step('edit', 'docs/RELEASE.md', label, 'active')])
      self.assertEqual(self.card(c, label, INSPECTOR)['rows'], [
        'BREAK @dario The release notes have the wrong date. | Stopped work in your direct message',
        'BREAK @dario The links are old too.', '> docs/RELEASE.md'])
    self.assertEqual(c.eval('gone'), 0, 'the row was missing for a moment')


if __name__ == '__main__':
  unittest.main()
