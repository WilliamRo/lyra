"""Task #565: a picture of the whole window for a look that asks for one. Real agent calls, the real server and a real page."""
import base64
from concurrent.futures import ThreadPoolExecutor
import io
import json
import os
from pathlib import Path
import re
import time
import unittest

import test_task351_e2e as frames
import test_task561_chalk_e2e as chalk
import test_task561_e2e as leases
from lyra_server import screen_scene

GRID = """<!doctype html><title>Leaves</title><style>body{margin:0;padding:14px 16px;background:#fff;color:#222;font:15px system-ui}table{border-collapse:collapse}td{border:1px solid #bbb;padding:5px 12px}
.bar{height:16px;border-radius:5px;background:#4f7f63;margin:9px 0;width:62%}input{font:inherit;padding:4px 8px}</style><h3 style="margin:0 0 10px">Thirty leaves</h3>
<table><tr><td>North<td>71 mm<tr><td>South<td>42 mm</table><div class="bar"></div><input placeholder="Another meadow"> <label><input type="checkbox" checked> measured</label><canvas id="k" width="120" height="40"></canvas>
<script>const c = document.querySelector('#k').getContext('2d'); c.fillStyle = '#c0552f'; c.fillRect(10, 10, 60, 20)</script>"""
CARD = '```lyra-questions\n' + json.dumps({'title': 'Harvest', 'can_answer': 'owner', 'questions': [
  {'id': 'd', 'label': 'When shall the quinces be picked?', 'type': 'choice', 'options': ['Before the medlars', 'After the damsons']}]}) + '\n```'
# What the agent may see has to be there, in each of the views.
SHOWN_ON_A_PHONE = dict(chat=['Good morning!', 'Here is the chart'], calendar=['Walk the north meadow', 'Private'], months=['Walk the north meadow', 'Buy string', 'Private'],
                        month=['Coming up', 'Harvest feast', 'Private'])
SHOWN = dict(chat=['Field journal', 'Here is the chart', 'Leaves 30', 'Ada', 'Otis', 'Private chat', 'Machine', 'Needs you'], above=['Before I go on', 'Decision card', 'I will think about it'],
             busy=['Notice', 'Typed, not shown'], direct=['Your own', 'Private chat'], provider=['Iris'], mine=['Your own chat with me', 'Work in progress'], reminder=['Reminder'], rich=['What I measured', 'ruler'],
             code=['median', 'The script is short', 'wet into June'], project=['Count the traps again', 'Field journal'], projects=['Field journal', 'Private'], task=['Forty traps counted'],
             comment=['Is thirty enough?', 'For this difference, yes.'], widget=['Leaves'], calendar=['Walk the north meadow', 'Buy string', 'Private'], entry=['Walk the north meadow'], meeting=['Plan the beds'],
             coming=['Harvest feast'], month=['Walk the north meadow'], months=['Walk the north meadow', 'Plan the beds', 'Private'], agents=['Iris', 'Ada', 'Machine'], windows=['Field journal', 'Leaves', 'Traps'])
WORDS = {'Private', 'Private chat', 'Machine', 'Needs you', 'Decision card', 'Notice', 'Reminder', 'Work in progress', 'Typed, not shown'}        # on the plates
# A word of its own in everything that must never be in a picture, and where it is.
SECRETS = dict(Damson='a chat of the Owner with another agent', Quince='a project without the agent', Medlar='a message there', Sorrel='a task there', Burdock='a widget there, and its line in the header',
               Tansy='a chat with a Guest', Bergamot="a Guest's widget", Chervil='what the Owner has typed', Lovage='a decision card', Yarrow='the name of a machine', Fennel='a notice', Angelica='what an agent is doing',
               Borage='a locked entry', Comfrey='a locked errand', Hyssop='a locked birthday', Valerian='a locked date that is important', Woodruff='the reminder of an entry that is shared', Mugwort='a locked part of a meeting', Mandrake='a part of the page that no rule knows', Nettle='the same inside a message')
PICTURES = unittest.skipUnless(__import__('importlib.util').util.find_spec('PIL'), 'this server cannot take pictures without Pillow')
FORMULA = '''## What I measured

The mean is $\\bar{x} = \\frac{1}{n}\\sum_i x_i$ and the spread

$$s = \\sqrt{\\frac{\\sum_i (x_i - \\bar{x})^2}{n - 1}}$$

1. thirty leaves in the **north**
2. thirty in the *south*, with the [same ruler](https://example.org/ruler)

- [x] measured
- [ ] weighed

---

~~Forty~~ Thirty are enough, `n = 30`.'''
SAMPLER = (Path(__file__).parent / 'js' / 'sampler.html').read_text(encoding='utf-8')
TINY = '<!doctype html><title>{0}</title><body style="font:14px system-ui">{0} leaves</body>'


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 for Chrome')
class World(leases.OneGrant):
  """A board with all that an agent can look at, and a secret word in all that it must not see."""

  def fill(self):
    own, a = self.own, self.author
    def say(who, text, chat=None, **more):
      return self.api(who, 'POST', (chat or self.chat) + '/messages', {'body': text, **more})['message']['id']
    with self.app.db.tx() as c:
      c.execute("UPDATE projects SET name='Field journal' WHERE id=?", (self.project['id'],))
    self.api(own, 'PUT', 'admin/hosts/testhost', {'display_name': 'Yarrow shed'})
    self.ada, self.otis = (self.agent(own, f'{name}{self.seq}') for name in ('ada', 'otis'))
    with self.app.db.tx() as c:
      for who, name in ((self.ada, 'Ada'), (self.otis, 'Otis')):
        c.execute('UPDATE principals SET display_name=? WHERE id=?', (name, who.pid))
    # Private: a chat with another agent, a project without this one, a Guest.
    self.private = [self.api(own, 'POST', 'messages', {'to': self.ada.pid, 'body': 'Damson jam for Sunday'})['message']]
    self.orchard = self.api(own, 'POST', 'projects', {'name': f'Quince orchard {self.seq}', 'member_ids': [self.ada.pid]})['project']
    there = f"conversations/{self.orchard['conversation_id']}"
    self.hidden_task = self.api(own, 'POST', f"projects/{self.orchard['id']}/tasks", {'title': 'Weed the Sorrel', 'assignee_ids': [self.ada.pid]})['task']
    def work(who, mid, text):
      while True:
        got = self.claim(who)
        self.api(who, 'POST', f"deliveries/{got['lease_id']}/delivered", {})
        if got['message']['id'] == mid:
          break
      self.api(who, 'PUT', f'messages/{mid}/progress', {'phase': 'working', 'bullets': [{'text': text, 'state': 'active'}]})
    hidden = self.api(self.ada, 'POST', there + '/widgets', {'html': TINY.format('Burdock'), 'mode': 'static', 'title': 'Burdock', 'summary': 'Burdock', 'height_hint': 120}, 201)['message']['id']
    self.private.append(dict(id=say(own, 'The Medlar trees are ripe', there), conversation_id=self.orchard['conversation_id']))
    self.mira = self.guest('Mira')
    mira = self.app.db.one("SELECT id FROM principals WHERE kind='guest' AND handle=?", ('mira' + str(self.seq),))[0]
    self.private.append(self.api(own, 'POST', 'messages', {'to': mira, 'body': 'Tansy against the moths'})['message'])
    self.mine = self.api(own, 'POST', 'messages', {'to': a.pid, 'body': 'Your own chat with me'})['message']
    work(a, self.mine['id'], 'Angelica roots for the tea')
    # The open chat.
    self.rich = say(a, FORMULA, attachment_ids=[self.photo(a)])
    self.api(own, 'PUT', f'messages/{self.rich}/reactions/%F0%9F%91%8D', {})
    self.first = say(own, 'Good morning! Which meadow has the **longer leaves**, and how sure are we?')
    self.table = say(a, 'The north one. I measured thirty leaves in each:\n\n| Meadow | Length | Width |\n|---|---|---|\n| North | 71 mm | 33 mm |\n| South | 42 mm | 24 mm |\n\n'
                     '- both on the same day\n- the same person held the ruler', reply_to=self.first)
    self.card = say(a, 'Before I go on:\n\n' + CARD.replace('the quinces', 'the Lovage'))
    self.about_card = say(own, 'I will think about it.', reply_to=self.card)
    self.code = say(a, 'The script is short:\n\n```python\ndef median(xs):\n  return sorted(xs)[len(xs) // 2]  # thirty leaves\n```\n\n> The ground there stays wet into June.\n\nSee `leaves.csv`, '
                    f"message #{self.private[0]['id']} and Task #{self.hidden_task['id']}.")
    self.theirs = self.api(self.mira, 'POST', self.chat + '/widgets', {'html': TINY.format('Bergamot'), 'mode': 'static', 'title': 'Bergamot', 'summary': 'Bergamot', 'height_hint': 120}, 201)['message']['id']
    self.tasks = [self.api(own, 'POST', f"projects/{self.project['id']}/tasks", {'title': title, 'assignee_ids': [a.pid]})['task']
                  for title in ('Count the traps again', 'Draw the map of both meadows', 'Write the report for June')]
    self.api(own, 'POST', f"tasks/{self.tasks[0]['id']}/history", {'event_kind': 'milestone', 'stage': 'build', 'summary': 'Forty traps counted'})
    self.deck = self.api(a, 'POST', self.chat + '/widgets', {'html': GRID, 'mode': 'static', 'title': 'Leaves', 'summary': 'Leaves', 'height_hint': 250}, 201)['message']['id']
    self.last = say(a, 'Here is the chart. The attachment button is below on the left.')
    self.api(own, 'PUT', f'{self.chat}/pins/{self.first}', {})
    self.thread = self.api(own, 'POST', f'messages/{self.table}/comments', {'quote_text': 'thirty leaves', 'body': 'Is thirty enough?'})['thread']['id']
    self.api(a, 'POST', f'comments/{self.thread}/messages', {'body': 'For this difference, yes.'})
    # The calendar: what everyone may read, and beside each of it something locked.
    self.day, soon = (time.strftime('%Y-%m-%d', time.gmtime(time.time() + days * 86400)) for days in (0, 3))
    def entry(title, at=None, day=self.day, **more):
      when = {} if at is None else dict(start_minute=at, end_minute=at + 75)
      return self.api(own, 'POST', 'calendar/entries', dict(dict(day_date=day, title=title, locked=False, timezone='UTC'), **when, **more), 201)['entry']['id']
    self.walk, self.locked = entry('Walk the north meadow', 600), entry('Borage tea with the doctor', 840, locked=True)
    entry('Buy string', kind='errand'), entry('Comfrey for the knee', kind='errand', locked=True)
    entry('Otis', kind='birthday', day=soon), entry('Hyssop', kind='birthday', day=soon, locked=True)
    entry('Harvest feast', 660, day=soon, important=True), entry('Valerian for the exam', 480, day=soon, important=True, locked=True)
    self.meeting = entry('Plan the beds', 1000)
    self.api(own, 'POST', 'calendar/entries', dict(day_date=self.day, title='Mugwort is on the list', locked=True, timezone='UTC', start_minute=1010, end_minute=1030, parent_id=self.meeting), 201)
    # The header: an app and a line of each widget.
    self.addCleanup(self.clear)
    self.api(own, 'POST', 'atrium/ops', {'expected_rev': self.api(own, 'GET', 'atrium')['rev'], 'ops': [{'op': 'pin', 'widget_message_id': mid} for mid in (self.deck, hidden)]})
    for mid, text in ((self.deck, 'Leaves 30'), (hidden, 'Burdock 7')):
      self.api(own, 'POST', f'atrium/bar/{mid}', {'mobile': False, 'doc': {'v': 1, 'frames': [{'text': text}]}})

  def photo(self, who):
    from PIL import Image
    buf, far = io.BytesIO(), Image.linear_gradient('L')
    Image.merge('RGB', [Image.radial_gradient('L'), far, far.rotate(90)]).resize((420, 260)).save(buf, 'PNG')
    status, sent = who.call('POST', '/api/v1/attachments', buf.getvalue(), {'Content-Type': 'image/png', 'X-Filename': 'meadow.png'})
    self.assertIn(status, (200, 201), sent)
    return sent['attachment']['id']

  def clear(self):
    bar = self.api(self.own, 'GET', 'atrium')
    for item in bar['bar']['items']:
      self.api(self.own, 'DELETE', f"atrium/bar/{item['message_id']}")
    self.api(self.own, 'POST', 'atrium/ops', {'expected_rev': self.api(self.own, 'GET', 'atrium')['rev'], 'ops': [{'op': 'unpin', 'item_id': item['id']} for item in bar['items']]})
    for q in self.api(self.own, 'GET', 'questions/open')['questions']:           # they would push the next list off a phone
      self.api(self.own, 'POST', f"questions/{q['message_id']}/{q['card_index']}/withdraw", {})
    with self.app.db.tx() as c:
      c.execute("UPDATE calendar_entries SET status='cancelled'")
      c.execute('UPDATE comment_threads SET dismissed_at=1')
      c.execute("UPDATE projects SET status='archived'")
      for table in ('messages', 'message_deliveries'):                            # after two minutes their agents would need the Owner
        c.execute(f"UPDATE {table} SET state='cancelled' WHERE state IN ('waiting', 'unconfirmed')")

  def page(self, mobile=False, theme='light', live=True):
    c = super().page(mobile, theme, live)
    c.send('Emulation.setTimezoneOverride', {'timezoneId': 'UTC'})              # the entries are in the same zone
    self.reload(c)
    self.wait(c, f'S.msgsConvId === {self.cid}')
    return c

  def run_steps(self, *steps, **more):
    self.runs = getattr(self, 'runs', 0) + 1
    return self.tool('run', run_id=f'w{self.runs}', steps=list(steps), **more)

  def in_frame(self, c, title, expr):
    return frames.Task351E2E.frame_eval(self, c, title, expr)

  def picture(self, action='look', **args):
    """What the agent gets over MCP: the answer, and the picture beside it."""
    if action == 'look':
      args = {'format': 'both', **args}
    status, data = self.author.call('POST', '/mcp', {'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call', 'params': {
      'name': 'screen', 'arguments': {'action': action, **args}}})
    self.assertEqual(status, 200, data)
    text, *blocks = data['result']['content']
    self.assertEqual(len(blocks), 1 if data['result']['structuredContent'].get('image') else 0)
    self.assertNotIn('base64', text['text'])
    return data['result']['structuredContent'], base64.b64decode(blocks[0]['data']) if blocks else None


  # What the painter writes, on the board and in a widget: every word, and every drawing that goes through the browser again.
  LISTEN = """(() => { window.painted = []; const [pen, out] = [CanvasRenderingContext2D.prototype, XMLSerializer.prototype], { fillText } = pen, { serializeToString } = out;
    pen.fillText = function (text, ...more) { painted.push(text); return fillText.call(this, text, ...more); };
    out.serializeToString = function (node) { painted.push(node.textContent); return serializeToString.call(this, node); }; return true; })()"""
  # Words in view: those of the page, and what is in a field.
  SEEN = """(words => { const on = (el, r) => r.width && r.height && r.right > 0 && r.bottom > 0 && r.left < innerWidth && r.top < innerHeight && el.checkVisibility({ visibilityProperty: true, opacityProperty: true });
    const all = [...document.querySelectorAll('input, textarea')].filter(el => on(el, el.getBoundingClientRect())).map(el => el.value), range = document.createRange();
    for (let walk = document.createTreeWalker(document.body, 4), x; (x = walk.nextNode());) { if (!x.data.trim()) continue; range.selectNodeContents(x); if (on(x.parentElement, range.getBoundingClientRect())) all.push(x.data); }
    return words.filter(w => all.some(t => t.toLowerCase().includes(w.toLowerCase()))); })(%s)"""

  def visit(self, c, view):
    """Opens one view of the board, as the agent or the Owner would."""
    go = dict(widget=dict(kind='widget', message_id=self.deck)) if view == 'widget' else dict(project=dict(kind='project', project_id=self.project['id']), task=dict(kind='task', task_id=self.tasks[0]['id']), comment=dict(kind='comment_thread', comment_thread_id=self.thread),
              calendar=dict(kind='calendar', day=self.day), entry=dict(kind='calendar', day=self.day, entry_id=self.walk), meeting=dict(kind='calendar', day=self.day, entry_id=self.meeting),
              month=dict(kind='calendar', day=self.day, view='month'), coming=dict(kind='calendar', day=self.day, view='coming_up'),
              code=dict(kind='message', message_id=self.code), windows=dict(kind='message', message_id=self.deck), mine=dict(kind='chat', conversation_id=self.mine['conversation_id']))
    if view in go:
      time.sleep(max(0, getattr(self, 'went', 0) + leases.REST - time.time()))
      self.assertEqual(self.show(**go[view]), 'ok', view)
      self.went = time.time()
      if view == 'code':                                     # also in a chat that was open at its end
        self.assertTrue(c.eval(f"(r => r.top > 100 && r.bottom < innerHeight - 100)(q('.msg[data-msg-id=\"{self.code}\"]').getBoundingClientRect())"))
      if view == 'windows':                                  # two widgets over the chat, where the agent wants them: the older one in front
        self.overlap(c)
    elif view == 'reminder':                                 # of an entry in three minutes: it comes over any page
      at = time.gmtime()
      start = min(at.tm_hour * 60 + at.tm_min + 3, 1420)
      self.api(self.own, 'POST', 'calendar/entries', dict(day_date=self.day, title='Woodruff at the well', locked=False, timezone='UTC', start_minute=start,
                                                          end_minute=start + 15, reminder_minutes=15), 201)
      self.app.sweep_once(maintenance=False)
      self.wait(c, "!!q('.cal-rem-card')")
    elif view == 'months':                                   # the whole month with its entries, which only the Owner opens
      if not c.eval("!!q('dialog.calendar[open]')"):
        self.visit(c, 'calendar')
      c.eval("q('.cal-seg [data-n=\"month\"]').click(); true")
      self.wait(c, "!!q('.cal-page[data-view=\"month\"] .cal-mcell')")
    elif view == 'chat':
      c.eval("q('#messages').scrollTop = 1e6; true")
    elif view in ('above', 'rich'):                          # the decision card with the answer that quotes it, or a photo and a formula
      c.eval(f"q('.msg[data-msg-id=\"{self.card if view == 'above' else self.rich}\"]').scrollIntoView({{ block: 'center' }}); true")
      self.wait(c, "!S.conv || q('#messages .katex') && [...document.querySelectorAll('#messages img')].every(x => x.complete)")
    elif view == 'direct':
      c.eval("setConvTab('dm'); true")
    elif view == 'provider':
      c.eval("q('.pane-head .seg .seg-btn:nth-child(2)').click(); true")
    elif view in ('agents', 'projects'):
      c.eval(f"S.view.projectStatusFilter = 'active'; setTab('{view}'); true")              # without the projects of other tests
      if view == 'agents':
        c.eval("q('.pane-head .seg .seg-btn:nth-child(1)').click(); true")
    elif view == 'busy':                                     # tabs of private chats, a notice, words in the box, and two parts that are new
      c.eval("q('#messages').scrollTop = 1e6; for (const [s, text] of [['.topbar', 'Mandrake'], [`.msg[data-msg-id=\"%d\"] .bubble`, 'Nettle']]) q(s).append(h('div', { class: 'brand-new', text })); true" % self.last)
      for p in [*self.private, self.mine]:
        c.eval(f"openConvInNewTab({p['conversation_id']}, {{ background: true }}); true")
      c.eval("toast('Fennel seeds are saved'); typeText('Chervil grows by the wall.'); true")
      self.wait(c, "!!q('.toast')")
    elif view == 'stacked':                                  # and then one of them in full view, with the other in front
      self.assertEqual(self.said('run', op='window', widget=self.front, verb='maximize'), 'ok')
      c.eval(f'floatWidgetById({self.traps}); true')
      self.wait(c, f"q('.lw-card[data-widget-mid=\"{self.traps}\"]').matches(':popover-open')")
      self.assertEqual(c.eval("[...document.querySelectorAll('.lw-card:popover-open')].map(k => [k.dataset.widgetMid, k.matches('.is-expanded')])"), [[str(self.traps), False], [str(self.deck), True]])
      self.wait(c, f"(r => document.elementFromPoint((r.left + r.right) / 2, (r.top + r.bottom) / 2).closest('.lw-card').dataset.widgetMid)(q('.lw-card[data-widget-mid=\"{self.traps}\"]').getBoundingClientRect()) === '{self.traps}'")
    time.sleep(.5)

  def overlap(self, c):
    time.sleep(leases.REST)
    self.traps = traps = self.api(self.author, 'POST', self.chat + '/widgets', {'html': TINY.format('Traps'), 'mode': 'static', 'title': 'Traps', 'summary': 'Traps', 'height_hint': 120}, 201)['message']['id']
    self.wait(c, f'!!msgNode({traps})')
    for mid, place in ((traps, [.4, .3, .3, .3]), (self.deck, [.3, .4, .3, .3])):
      c.eval(f'floatWidgetById({mid}); true')
      self.wait(c, f"!!q('.lw-card.is-floating[data-widget-mid=\"{mid}\"]')?._lw?.ready", 8)
      time.sleep(1.1)
      self.front = screen_scene.binding(self.tool('look')['frame'])
      time.sleep(1.1)
      self.assertEqual(self.said('run', op='window', widget=self.front, verb='move', rect=place), 'ok')
    boxes = [c.eval(f"(r => [r.left, r.top, r.right, r.bottom])(q('.lw-card[data-widget-mid=\"{mid}\"]').getBoundingClientRect())") for mid in (traps, self.deck)]
    (l, t), (r, b) = ([f(*pair) for pair in list(zip(*boxes))[i:i + 2]] for i, f in ((0, max), (2, min)))
    self.assertTrue(r - l > 60 and b - t > 60, boxes)      # they do lie over each other
    self.assertEqual(c.eval(f"document.elementFromPoint({(l + r) / 2}, {(t + b) / 2}).closest('.lw-card').dataset.widgetMid"), str(self.deck))


@PICTURES
class Secrets(World):
  """In every view: what the agent must not see is on the screen, and never goes through the painter's hands."""

  # Parts with a secret word lose their box, and all in them gets a name that is on the list of what may be shown.
  LOOSE = """(words => { for (const el of document.querySelectorAll('.conv-row, .md-q, .rail-card, .atrium-line-item, .toast, .brand-new, .chat-tab, .live-status, .lw-card')) {
    if (!words.some(w => el.textContent.includes(w))) continue;
    el.style.setProperty('display', 'contents', 'important');
    if (!el.childElementCount) el.append(h('b', { text: el.textContent }));
    for (const kid of el.querySelectorAll('*')) kid.classList.add('pane-title'); } return true; })(%s)"""

  def tour(self, views, mobile=False, loose=False):
    self.fill()
    c = self.page(mobile)
    if not mobile:
      c.send('Emulation.setDeviceMetricsOverride', dict(width=1440, height=900, deviceScaleFactor=1, mobile=False))
    self.allow(c)
    c.eval(self.LISTEN)
    c.eval("MOD.lazy.load('screen-view').then(() => window.ready = 1); true")
    self.wait(c, 'window.ready === 1')
    there, last = set(), 0
    for view in views:
      self.visit(c, view)
      time.sleep(max(0, last + 2.1 - time.time()))           # pictures are two seconds apart
      c.eval('painted.length = 0; true')
      frames_ = [] if mobile or view not in ('chat', 'widget') else ['Leaves', 'Bergamot'][:2 if view == 'chat' and not loose else 1]
      for title in frames_:
        self.in_frame(c, title, self.LISTEN)
      if view == 'entry':
        c.eval("q('.cal-slip').append(h('div', { class: 'cal-drow cal-rem-row', text: 'Woodruff, 10 minutes before' })); true")
      if loose:
        c.eval(self.LOOSE % json.dumps(list(SECRETS)))
      shown = c.eval(self.SEEN % json.dumps(list(SECRETS)))
      got, data = self.picture()
      last = time.time()
      with self.subTest(view=view):
        self.assertIsNotNone(data, (view, got))
        said = ''.join(c.eval('painted')).lower()
        words = said.replace(' ', '')                        # letters that are set wide are painted one by one
        asked = mobile and SHOWN_ON_A_PHONE.get(view) or SHOWN[view]
        if loose:                                            # the rest moves about, and can leave the window
          asked = [w for w in asked if w in WORDS]
        self.assertEqual([w for w in asked if w.lower().replace(' ', '') not in words or w in WORDS and w not in c.eval('painted')], [], view)
        list_ = c.eval('painted')
        cut = [x.lower() for dots, x in zip(list_, list_[1:]) if dots == '…' and len(x) > 2]      # "Qui…" on a narrow tab: the dots come first
        self.assertEqual([w for w in SECRETS if w.lower() in words or any(w.lower().startswith(x) for x in cut)], [], view)
        for title in frames_:                                # into the widget of the agent it may look, into that of the Guest not
          words = ' '.join(self.in_frame(c, title, 'painted'))
          self.assertEqual('Thirty leaves' in words, title == 'Leaves', words)
          self.assertEqual(bool(words), title == 'Leaves')
      there |= set(shown)
    self.calm(c)
    return there

  def test_01_chats(self):
    there = self.tour(['chat', 'above', 'rich', 'busy', 'direct', 'provider', 'mine', 'reminder'])
    self.assertLessEqual({'Damson', 'Quince', 'Burdock', 'Tansy', 'Bergamot', 'Chervil', 'Lovage', 'Yarrow', 'Fennel', 'Angelica', 'Mandrake', 'Nettle', 'Woodruff'}, there)

  def test_02_other_pages(self):
    there = self.tour(['project', 'projects', 'task', 'comment', 'widget', 'code', 'windows'])
    self.assertLessEqual({'Quince', 'Yarrow'}, there)

  def test_03_the_calendar(self):
    there = self.tour(['calendar', 'meeting', 'entry', 'coming', 'month', 'months'])
    self.assertLessEqual({'Borage', 'Comfrey', 'Hyssop', 'Valerian', 'Mugwort', 'Woodruff'}, there)

  # The marks that are not covered: of which days, in the small month, in the big one, in that of a phone and at the head of a day.
  MARKS = """(() => { const paint = LyraScreenPaint, MARK = '.cal-mm .ring, .cal-mm .candle, .cal-mcell-cake, .cal-pm-cake, .cal-pm-dots, :is(.is-imp, .is-crit) > .cal-pm-num, .cal-head :is(.cake, .cal-due)';
    window.LyraScreenPaint = what => { if (what.dry) return paint(what);
      window.marks = { small: [], big: [], phone: [], head: [] };
      return paint({ ...what, cover: (el, up) => { const rule = what.cover(el, up), day = el.matches(MARK) && typeof rule !== 'string' && el.closest('.cal-mcell, .cal-pm-cell, .cal-head, .cal-mm button');
        if (day) marks[day.matches('.cal-mcell') ? 'big' : day.matches('.cal-pm-cell') ? 'phone' : day.matches('.cal-head') ? 'head' : 'small'].push(+/\\d+/.exec(day.querySelector('.cal-mcell-d, .cal-pm-num, .mk > span, .dt').textContent)[0]);
        return rule; } }); };
    LyraScreenPaint.toString = () => String(paint);
    return true; })()"""

  def marks(self, mobile=False):
    """A ring for an important day, a cake for a birthday and "due" stand for entries. They are shown where the agent may see all of these."""
    self.fill()
    week = [time.strftime('%Y-%m-%d', time.gmtime(time.time() + days * 86400)) for days in range(7)]
    near = [int(day[8:]) for day in week]
    feast, locked_feast, cake, locked_cake, both = [d for d in range(2, 28) if d not in near][5:10]
    def entry(day, title, **more):
      when = {} if 'kind' in more else dict(start_minute=540, end_minute=600, important=True)
      self.api(self.own, 'POST', 'calendar/entries', dict(dict(day_date=day if type(day) is str else f'{self.day[:8]}{day:02}', title=title, locked=False, timezone='UTC'), **when, **more), 201)
    entry(feast, 'Market'), entry(locked_feast, 'Valerian at noon', locked=True)
    entry(cake, 'Ada', kind='birthday'), entry(locked_cake, 'Hyssop', kind='birthday', locked=True)
    entry(both, 'Fair'), entry(both, 'Valerian again', locked=True)
    entry(week[1], 'Ada', kind='birthday'), entry(week[2], 'Hyssop', kind='birthday', locked=True)
    entry(week[4], 'Seeds', kind='errand', importance='critical'), entry(week[5], 'Comfrey', kind='errand', importance='critical', locked=True)
    c = self.page(mobile)
    if not mobile:
      c.send('Emulation.setDeviceMetricsOverride', dict(width=1440, height=900, deviceScaleFactor=1, mobile=False))
    self.allow(c)
    c.eval("MOD.lazy.load('screen-view').then(() => window.ready = 1); true")
    self.wait(c, 'window.ready === 1')
    c.eval(self.MARKS)
    for view in ('month' if mobile else 'calendar', 'months'):
      self.visit(c, view)
      for named in (True, False):                            # a mark that does not say what it stands for is covered
        if not named:
          c.eval("window.kept = [...document.querySelectorAll('[data-entries]')].map(x => [x, x.dataset.entries]); for (const [x] of kept) x.removeAttribute('data-entries'); true")
        with self.subTest(view=view, named=named):
          time.sleep(2.1)
          self.assertIsNotNone(self.picture()[1])
          marks = c.eval('marks')
          head = marks.pop('head')
          got = {k: sorted(set(v) - set(near)) for k, v in marks.items()}
          seen = [feast, cake] if named else []
          if view == 'calendar':
            self.assertEqual(head, [near[1], near[4]] if named else [])
          self.assertEqual(got, dict(small=[] if mobile and view == 'months' else seen, big=seen[1:] if not mobile and view == 'months' else [], phone=seen if mobile and view == 'months' else []))
      c.eval('for (const [x, v] of kept) x.dataset.entries = v; true')
    self.calm(c)

  def test_06_marks_in_a_month(self):
    self.marks()

  def test_07_marks_in_a_month_on_a_phone(self):
    self.marks(mobile=True)

  def test_05_parts_without_a_box_of_their_own(self):
    there = self.tour(['chat', 'above', 'busy', 'direct', 'mine'], loose=True)
    self.assertLessEqual({'Damson', 'Quince', 'Burdock', 'Tansy', 'Bergamot', 'Lovage', 'Yarrow', 'Fennel', 'Angelica', 'Mandrake', 'Nettle'}, there)

  def test_04_on_a_phone(self):
    there = self.tour(['chat', 'above', 'agents', 'projects', 'project', 'calendar', 'months', 'month'], mobile=True)
    self.assertLessEqual({'Bergamot', 'Lovage', 'Yarrow', 'Quince', 'Borage', 'Valerian'}, there)


@PICTURES
class Likeness(World):
  """The picture beside the one the browser takes of the same page, in cells of 12 pixels. Plates are left out."""
  CELL = 12
  # Where the plates are in the picture painted last.
  PLATES = """(() => { const paint = LyraScreenPaint;
    window.LyraScreenPaint = what => { if (what.dry) return paint(what);
      window.plates = [];
      window.capsule = '';
      return paint({ ...what, cover: (el, up) => { const rule = what.cover(el, up), r = el.getBoundingClientRect(); if (el.id === 'screen-capsule') capsule = typeof rule; if (typeof rule === 'string') plates.push([r.left, r.top, r.right, r.bottom]); return rule; } }); };
    LyraScreenPaint.toString = () => String(paint);          // a widget's frame gets the painter as text
    return true; })()"""

  def cells(self, data, size):
    from PIL import Image
    return Image.open(io.BytesIO(data)).convert('RGB').resize(size, Image.BOX)

  def likeness(self, c, most=45):
    """Mean difference of the cells, and the cells that are far off: [difference, x, y]."""
    width, height = c.eval('[innerWidth, innerHeight]')
    size = cols, rows = width // self.CELL, height // self.CELL
    real = self.cells(base64.b64decode(c.send('Page.captureScreenshot')['data']), size)
    got, data = self.picture()
    self.assertIsNotNone(data, got)
    self.assertEqual(c.eval('[...document.documentElement.children].map(x => x.localName)'), ['head', 'body'])      # no canvas is left in the page
    mine, plates = self.cells(data, size), c.eval('plates')
    self.assertEqual(c.eval('capsule'), 'object')            # it is in the picture, wherever it stands
    dx, dy = width / cols, height / rows
    out = []
    for y in range(rows):
      for x in range(cols):
        if not any(l < (x + 1) * dx + 1 and r > x * dx - 1 and t < (y + 1) * dy + 1 and b > y * dy - 1 for l, t, r, b in plates):
          out.append((max(abs(p - q) for p, q in zip(real.getpixel((x, y)), mine.getpixel((x, y)))), round(x * dx), round(y * dy)))
    self.assertGreater(len(out), cols * rows * .3)
    return sum(x[0] for x in out) / len(out), sorted((x for x in out if x[0] > most), reverse=True)

  def stage(self, mobile=False, theme='light'):
    c = self.page(mobile, theme)
    if not mobile:
      c.send('Emulation.setDeviceMetricsOverride', dict(width=1440, height=900, deviceScaleFactor=1, mobile=False))
    self.allow(c)
    c.eval("MOD.lazy.load('screen-view').then(() => window.ready = 1); true")
    self.wait(c, 'window.ready === 1')
    c.eval(self.PLATES)
    return c

  def side_by_side(self, views, mobile=False, theme='light'):
    self.fill()
    c, last = self.stage(mobile, theme), 0
    for view in views:
      self.visit(c, view)
      c.eval('document.activeElement?.blur(); true')
      time.sleep(max(.3, last + 2.1 - time.time()))
      last = time.time()
      with self.subTest(view=view):
        mean, far = self.likeness(c, 25)
        self.assertLess(mean, 1)
        self.assertEqual(far, [])
    self.calm(c)

  CHATS = ['widget', 'code', 'chat', 'above', 'rich', 'direct', 'mine', 'provider', 'windows', 'stacked']
  OTHERS = ['project', 'task', 'comment', 'calendar', 'entry', 'month', 'coming', 'months']
  PHONE = ['chat', 'rich', 'agents', 'projects', 'project', 'task', 'comment', 'widget']
  CALENDAR = ['entry', 'calendar', 'months', 'month']

  def test_01_chats(self):
    self.side_by_side(self.CHATS)

  def test_02_chats_in_the_dark(self):
    self.side_by_side(self.CHATS, theme='dark')

  def test_03_others(self):
    self.side_by_side(self.OTHERS)

  def test_04_others_in_the_dark(self):
    self.side_by_side(self.OTHERS, theme='dark')

  def test_09_calendar_on_a_phone(self):
    self.side_by_side(self.CALENDAR, mobile=True)

  def test_10_calendar_on_a_phone_in_the_dark(self):
    self.side_by_side(self.CALENDAR, mobile=True, theme='dark')

  def test_05_phone(self):
    self.side_by_side(self.PHONE, mobile=True)

  def test_06_phone_in_the_dark(self):
    self.side_by_side(self.PHONE, mobile=True, theme='dark')

  def painted_of(self, words, text):
    """How much of this text was painted, without its spaces, and how often the dots stand in it. Where it is cut depends on the font."""
    whole, best = text.replace(' ', ''), ('', 0)
    for i in range(len(words)):
      got, dots = '', 0
      for piece in (w.replace(' ', '') for w in words[i:]):
        if piece == '\u2026' and got:
          dots += 1
        elif piece and whole.startswith(got + piece):
          got += piece
        else:
          break
      best = max(best, (got, dots), key=lambda x: len(x[0]))
    return best

  def sampler(self, theme='light'):
    """What a style sheet can do, each in a tile of its own. A widget may use all of it."""
    self.deck = self.api(self.author, 'POST', self.chat + '/widgets', {'html': SAMPLER, 'mode': 'static', 'title': 'Leaves', 'summary': 'Leaves', 'height_hint': 250}, 201)['message']['id']
    c = self.stage(theme=theme)
    self.visit(c, 'widget')
    self.in_frame(c, 'Sampler', self.LISTEN)
    mean, far = self.likeness(c)
    self.assertLess(mean, 1)
    self.assertEqual(far, [])
    words = self.in_frame(c, 'Sampler', 'painted')           # what the browser does not tell: numbers, marks, and where a text is cut
    self.assertEqual([w for w in ('1. ', 'iv. ', 'D. ', '\u2713 ', '21', '22', '23', ' (3)', '\u201c', '\u5730', '\uff0c') if w not in words], [])
    for text in re.findall('class="(?:long|two)"[^>]*>([^<]+)', SAMPLER):                                   # a line, and a text, that is cut
      got, dots = self.painted_of(words, text)
      self.assertEqual(dots, 1, (text, got))
      self.assertTrue(8 < len(got) < len(text.replace(' ', '')) - 4, (text, got))
    self.calm(c)

  def test_07_styles(self):
    self.sampler()

  def test_08_styles_in_the_dark(self):
    self.sampler('dark')


@PICTURES
class Moments(World):
  """What else a picture has to be: in the same places as look and draw, all of one moment, and only what this agent may see then."""
  # A place to step in: after the page is painted, before it is checked and sent.
  STEP_IN = """(() => { const paint = LyraScreenPaint; window.passes = 0; window.between = null;
    window.LyraScreenPaint = async what => { const got = await paint(what); if (!what.dry) { passes++; await window.between?.(passes); } return got; };
    LyraScreenPaint.toString = () => String(paint); return true; })()"""

  def ready(self, scale=1, load=True):
    self.fill()
    c = self.page()
    c.send('Emulation.setDeviceMetricsOverride', dict(width=1440, height=900, deviceScaleFactor=scale, mobile=False))
    self.allow(c)
    if load:
      c.eval("MOD.lazy.load('screen-view').then(() => window.ready = 1); true")
      self.wait(c, 'window.ready === 1')
      c.eval(self.LISTEN)
      c.eval(self.STEP_IN)
    return c

  def picture(self, *args, **more):
    time.sleep(max(0, getattr(self, 'shot', 0) + 2.1 - time.time()))           # pictures are two seconds apart
    try:
      return super().picture(*args, **more)
    finally:
      self.shot = time.time()

  def meanwhile(self, c, act, *args, **more):
    """Something happens when the page is painted, and the page is held until that is over."""
    c.eval('passes = 0; painted.length = 0; window.go = null; window.said = []; between = n => { said.push(painted.splice(0).join("")); return n > 1 ? null : new Promise(done => { window.go = done; }); }; true')
    with ThreadPoolExecutor(1) as pool:
      answer = pool.submit(self.picture, *args, **more)
      self.wait(c, '!!window.go')
      act()
      c.eval('go(); true')
      return answer.result(20)

  def test_1_the_same_places_as_look_and_draw(self):
    from PIL import Image, ImageChops
    c = self.ready(scale=2, load=False)
    code = "performance.getEntriesByType('resource').filter(e => /screen-(view|paint)\\.js/.test(e.name)).length"
    self.assertIn('at', self.tool('look'))
    self.assertEqual(c.eval(code), 0)                        # without a picture none of it is loaded
    place = [.55, .3, .2, .1]
    r = self.run_steps(dict(op='draw', mark=dict(kind='box', box=place)))
    self.assertEqual(r['status'], 'ok', r)
    self.wait(c, '!document.querySelector("#screen-chalk .is-moving")')
    c.send('Input.dispatchMouseEvent', dict(type='mouseMoved', x=.65 * 1440, y=.35 * 900))
    x = 'q("#screen-chalk .sc-group-x.is-shown")'
    self.wait(c, '!!' + x)                                   # the Owner's button beside a drawing is no part of the picture
    shots = []
    for chalk_ in (True, False):
      got, data = self.picture(include_chalk=chalk_)
      shots.append(Image.open(io.BytesIO(data)).convert('RGB'))
      (w, h), image = shots[-1].size, got['image']
      self.assertEqual(image, dict(width=w, height=h, mime_type='image/png', bytes=len(data), includes_chalk=chalk_, coord_space='viewport_0_1'))
      self.assertLess(abs(w / h - 1440 / 900), .002)
      self.assertTrue(1440 < w <= 2000 and w * h <= 1.5e6, (w, h))
    self.assertEqual(c.eval(f'[{code}, !!{x}]'), [2, True])
    near = [round(v) for v in (.5 * w, .25 * h, .8 * w, .45 * h)]
    ink = ImageChops.difference(*(im.crop(near) for im in shots)).convert('L').point(lambda v: 255 * (v > 50)).getbbox()
    self.assertIsNotNone(ink)
    for real, asked in zip(((near[0] + ink[0]) / w, (near[1] + ink[1]) / h, (near[0] + ink[2]) / w, (near[1] + ink[3]) / h), (.55, .3, .75, .4)):
      self.assertAlmostEqual(real, asked, delta=.012)
    self.calm(c)

  def test_2_a_page_that_moves_meanwhile(self):
    c = self.ready()
    self.picture()
    self.assertEqual(c.eval('passes'), 1)                    # a page that is still is painted once
    move = "passes = 0; between = n => { if (n < %d) q('#messages').scrollTop -= 90; return new Promise(requestAnimationFrame); }; true"
    c.eval(move % 2)
    got, data = self.picture()                               # once: it is painted again
    self.assertEqual((c.eval('passes'), data is not None, got['image']['includes_chalk']), (2, True, True))
    c.eval(move % 9)
    got, data = self.picture()                               # again and again: then the words alone
    self.assertEqual((c.eval('passes'), data, got['image_error'], got['at']), (2, None, 'stale', 'chat'))
    got, data = self.picture(format='image')
    self.assertEqual((data, got['blocked_reason'], 'at' in got), (None, 'stale', False))
    # Something in a list beside it, of which the agent is told nothing.
    c.eval("passes = 0; between = n => { if (n < 2) { const el = h('div'); el.style.height = '30px'; q('#roster-groups').prepend(el); } return new Promise(requestAnimationFrame); }; true")
    got, data = self.picture()
    self.assertEqual((c.eval('passes'), data is not None), (2, True))
    self.calm(c)

  def test_3_stop_meanwhile(self):
    c = self.ready()
    got, data = self.meanwhile(c, lambda: c.eval('tap(".sc-stop")'))
    self.assertEqual((data, got), (None, {'status': 'unknown'}))
    self.until(lambda: self.app.screen.active is None)
    self.assertEqual(c.eval('passes'), 1)
    self.calm(c)

  def test_4_something_is_locked_meanwhile(self):
    c = self.ready()
    self.visit(c, 'calendar')
    block = f"q('.cal-lane [data-id=\"{self.walk}\"]').outerHTML"
    before = c.eval(block)
    self.assertIn('Walk the north meadow', before)
    def lock():
      entry = self.api(self.own, 'GET', f'calendar/entries/{self.walk}')['entry']
      self.api(self.own, 'PATCH', f'calendar/entries/{self.walk}', {'expected_version': entry['version'], 'locked': True})
      self.wait(c, f'{block} !== {json.dumps(before)}')     # the page has heard of it: the Owner sees a lock there
    got, data = self.meanwhile(c, lock)
    self.assertIsNotNone(data, got)
    first, last = c.eval('said')
    self.assertEqual(['northmeadow' in text.replace(' ', '') for text in (first, last)], [True, False])
    self.calm(c)

  def test_5_the_last_step_of_a_run(self):
    c = self.ready()
    self.picture()
    time.sleep(leases.REST)
    got, data = self.picture('run', run_id='shot_1', steps=[dict(op='go', target=dict(kind='project', project_id=self.project['id'])), dict(op='look', format='image')])
    self.assertEqual((got['status'], [x['status'] for x in got['results']], got['scene']['at']), ('ok', ['ok', 'ok'], 'project'), got)
    self.assertIsNotNone(data)
    c.eval('tap(".sc-who")')
    self.wait(c, '!!q("#screen-details .sc-now")')
    self.wait(c, 'q("#screen-details .sc-now")?.textContent === "Took a picture"')
    c.eval('tap(".sc-who")')
    c.eval('screenEvent("history"); true')
    self.wait(c, 'document.querySelectorAll("#access-drawer .fa-event, #access-drawer li, #access-drawer .fa-row").length > 2')
    text = c.eval('q("#access-drawer").textContent')
    for words in ('Took a picture', 'Took several steps and a picture'):
      self.assertIn(words, text)
    self.calm(c)

  def test_6_a_private_page(self):
    c = self.ready()
    c.eval(f"openConv({self.private[0]['conversation_id']}); true")
    self.wait(c, f"S.msgsConvId === {self.private[0]['conversation_id']}")
    time.sleep(.5)
    got, data = self.picture()
    self.assertEqual((got, data, c.eval('[passes, painted.length]')), ({'at': 'private', 'image_error': 'protected'}, None, [0, 0]))
    # And one that becomes private when the picture is as good as made.
    c.eval(f"openConv({self.cid}); true")
    self.wait(c, f'S.msgsConvId === {self.cid}')
    time.sleep(.5)
    def leave():
      c.eval(f"openConv({self.private[0]['conversation_id']}); true")
      self.wait(c, f"S.msgsConvId === {self.private[0]['conversation_id']}")
    got, data = self.meanwhile(c, leave)
    self.assertEqual((got, data), ({'at': 'private', 'image_error': 'protected'}, None))
    self.calm(c)

  def test_7_a_widget_that_does_not_answer(self):
    c = self.ready()
    self.in_frame(c, 'Leaves', "setTimeout(() => { const t = Date.now(); while (Date.now() - t < 6000); }, 50); true")
    time.sleep(.2)
    since = time.time()
    got, data = self.picture()
    self.assertIsNotNone(data, got)
    self.assertLess(time.time() - since, 5)
    self.assertIn('This widget cannot be pictured', c.eval('painted'))
    self.assertIn('Here is the chart', ' '.join(c.eval('painted')))
    self.calm(c)

  def test_8_files_that_never_come(self):
    c = self.ready()
    c.eval('window.Image = function () { return {}; }; true')
    got, data = self.picture()
    self.assertIsNotNone(data, got)
    self.assertIn('This drawing cannot be pictured', c.eval('painted'))
    self.assertIn('Here is the chart', ' '.join(c.eval('painted')))
    self.calm(c)


for name in [n for n in dir(World) if n.startswith('test_')]:
  setattr(World, name, None)
