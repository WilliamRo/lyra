"""Task #561: the page half of one screen grant, against a stand-in that answers by the contract."""
import json
import os
from pathlib import Path
import time
import unittest
from unittest import mock

import test_task548_e2e as drafts
from test_task548_drafts import DraftCase

STAND_IN = (Path(__file__).parent / 'js' / 'screen_stand_in.js').read_text(encoding='utf-8')
DECK = """<!doctype html><title>Deck</title><body style="margin:0"><button id="b" style="width:100%;height:120px">Press</button>
<input id="i" style="width:100%;height:60px"><div style="height:900px"></div>"""
NOTES = """<!doctype html><title>Notes</title><body style="margin:0"><textarea id="t" style="width:100%;height:60px"></textarea>
<input id="i" style="width:100%;height:50px"><button style="width:100%;height:50px;display:block"
onclick="LyraWidget.saveLocal({ notes: t.value, rich: r.innerHTML })">Keep</button>
<div id="r" contenteditable style="height:50px;overflow:hidden"></div><button style="width:100%;height:50px;display:block" onclick="r.remove()">Cancel</button>"""
FORM = """<!doctype html><title>Form</title><style>body { margin: 0; } body > *, input { display: block; width: 100%; height: 40px; margin: 0; }</style>
<input type="checkbox"><input type="checkbox"><input type="checkbox" checked>
<form style="display:flex"><input type="radio" name="q"><input type="radio" name="q"></form><form><input type="radio" name="q"></form>
<input type="number"><button onclick="drawn = false; LyraWidget.saveLocal({ all: 1 })">Keep</button><canvas onpointerdown="drawn = true"></canvas>
<button onclick="setTimeout(() => { const t = Date.now(); while (Date.now() < t + 4000); }, 2500)">Busy</button>
<script>let drawn = false; addEventListener('beforeunload', (e) => { if (drawn) e.preventDefault(); });</script>"""
FULL_TOP = """document.body.append(window.full = h('dialog', { style: 'position: fixed; inset: 0; margin: 0; padding: 65px 0 0;' +
  'width: 100%%; height: 100%%; max-width: none; max-height: none; border: 0; box-sizing: border-box' }, h('div', { style: 'display: flex' },
  ...%s.map(w => h('button', { style: 'height: 44px; text-align: left; flex: 0 0 ' + w + 'px', text: 'M' }))))); full.showModal()"""
CARD = """Which day?

```lyra-questions
{"title": "Trip", "questions": [{"id": "d", "label": "Which day?", "type": "choice", "options": ["Monday", "Tuesday"]}], "can_answer": "owner"}
```"""


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 for Chrome')
class LivePage(DraftCase):
  def setUp(self):
    super().setUp()
    self.api(self.own, 'POST', 'senate/senators', {'principal_id': self.author.pid})
    with self.app.db.tx() as c:
      c.execute("UPDATE principals SET display_name='Iris' WHERE id=?", (self.author.pid,))
    self.mid = self.api(self.author, 'POST', self.chat + '/messages', {'body': 'The field journal is ready.'})['message']['id']
    self.task = self.api(self.own, 'POST', f"projects/{self.project['id']}/tasks",
                         {'title': 'Review', 'assignee_ids': [self.author.pid]})['task']['id']
    real = self.app.board
    self.app.board = lambda *a, **k: (lambda b: {**b, 'settings': {**b['settings'], 'screen_live': True}})(real(*a, **k))
    self.addCleanup(self.app.__dict__.pop, 'board')
    self.addCleanup(self.app.logout, next(iter(self.own.jar)).value)

  def page(self, mobile=False, theme='light'):
    plain = drafts.Chrome.navigate

    def navigate(chrome, url, **k):
      chrome.send('Page.addScriptToEvaluateOnNewDocument', {'source': STAND_IN})
      return plain(chrome, url, **k)
    with mock.patch.object(drafts.Chrome, 'navigate', navigate):
      c = drafts.DraftBrowser.page(self, mobile, theme)
    self.wait(c, '!!window.LyraScreen?.widgetInput && sim.calls.some(x => x.op === "status")')
    c.eval('window.tap = s => q(s).click(); window.rest = () => new Promise(r => setTimeout(r, 2600)); true')
    return c

  def wait(self, c, expr, timeout=6):
    try:
      c.wait_for(expr, timeout=timeout)
    except Exception:
      self.fail((expr, c.eval('JSON.stringify([errs, window.heard, sim.calls.slice(-4), q("#screen-capsule")?.outerHTML?.slice(0,300)])')))

  def widget(self, html=DECK, title='Deck'):
    return self.api(self.author, 'POST', self.chat + '/widgets', {'html': html, 'mode': 'static', 'title': title,
                    'summary': title, 'height_hint': 300}, 201)['message']['id']

  def grant(self, c, minutes=30):
    c.eval(f'sim.grants({self.author.pid}, {minutes})')
    self.wait(c, 'q("#screen-capsule")?.dataset.state === "live"')

  def run_(self, c, *steps, **fields):
    return c.eval(f'sim.runs({json.dumps(steps)}, {json.dumps(fields)})')

  def show(self, c, **target):
    return self.run_(c, ['show', target])

  def calm(self, c):
    self.assertEqual(c.eval('errs'), [])

  def said(self, c, step):
    r = self.run_(c, step)
    return r.get('reason') or r['status']

  def key(self, c, key, code, number, modifiers=0):
    for kind in ('rawKeyDown', 'keyUp'):
      c.send('Input.dispatchKeyEvent', dict(type=kind, key=key, code=code, modifiers=modifiers, windowsVirtualKeyCode=number))

  def press(self, c, selector, dx=None, dy=None):
    x, y = c.eval(f'''(() => {{ const r = q({json.dumps(selector)}).getBoundingClientRect();
      return [r.left + {json.dumps(dx)} || r.left + r.width / 2, r.top + {json.dumps(dy)} || r.top + r.height / 2]; }})()'''.replace(
        'r.left + null ||', '').replace('r.top + null ||', ''))
    for kind in ('mouseMoved', 'mousePressed', 'mouseReleased'):
      c.send('Input.dispatchMouseEvent', dict(type=kind, x=x, y=y, button='none' if kind == 'mouseMoved' else 'left',
                                              buttons=int(kind == 'mousePressed'), clickCount=int(kind != 'mouseMoved')))

  # ---- asking, allowing, stopping ----
  def test_ask_allow_stop(self):
    c = self.page()
    before = c.eval('JSON.stringify(q("#main > .layout, #main > div:not([hidden]), #messages").getBoundingClientRect())')
    c.eval(f'sim.asks({self.author.pid}, "Open the journal and show the <b>new</b> page.")')
    self.wait(c, 'q("#screen-capsule")?.dataset.state === "ask"')
    self.assertFalse(c.eval('!!q("#screen-details")'))                       # nothing opens by itself
    self.assertEqual(c.eval('JSON.stringify(q("#main > .layout, #main > div:not([hidden]), #messages").getBoundingClientRect())'), before)
    c.eval('tap("#screen-capsule .sc-who")')
    self.assertEqual(c.eval('q("#screen-details blockquote p").textContent'), 'Open the journal and show the <b>new</b> page.')
    self.assertEqual(c.eval('q("#screen-details [aria-checked=true]").textContent'), '30m')
    self.assertNotEqual(c.eval('document.activeElement.className'), 'sc-yes')
    c.eval('tap(".sc-yes")')                                                 # too early: a press meant for something else
    self.assertFalse(c.eval('sim.calls.some(x => x.op === "allow")'))
    c.eval('tap(".sc-times [data-value=\\"60\\"]")')
    time.sleep(.7)
    c.eval('tap(".sc-yes")')
    self.wait(c, 'q("#screen-capsule")?.dataset.state === "live"')
    self.assertEqual(c.eval('[sim.calls.find(x => x.op === "allow")].map(x => [x.mode, x.duration_sec])[0]'), ['unified', 3600])
    self.assertEqual(c.eval('q("#screen-capsule time").textContent'), '1h')
    self.assertEqual(c.eval('JSON.stringify(q("#main > .layout, #main > div:not([hidden]), #messages").getBoundingClientRect())'), before)
    c.eval('tap(".sc-stop")')
    self.assertFalse(c.eval('!!q("#screen-capsule")'))                       # over here at once
    self.wait(c, 'sim.session === null')
    self.calm(c)

  def test_the_owner_picks_who_may_start(self):
    others = [self.agent(self.own, f'{name}{self.seq}') for name in ('juno', 'milo')]
    with self.app.db.tx() as db:
      for a, name in zip(others, ('Juno', 'Milo')):
        db.execute('UPDATE principals SET display_name=? WHERE id=?', (name, a.pid))
    for a in others:
      self.api(self.own, 'POST', 'senate/senators', {'principal_id': a.pid})
    juno, milo = (a.pid for a in others)
    for mobile in (False, True):
      with self.subTest(mobile=mobile):
        c = self.page(mobile)
        self.assertIsNone(c.eval('MOD.lazy.load("agent-details").then(() => null)'))  # the board's own dropdowns are loaded by now
        chosen = '[...document.querySelectorAll("#screen-details [aria-checked=true]")].map(b => b.textContent.slice(-4))'
        c.eval('screenEvent("manual"); true')
        self.wait(c, f'{[juno, milo]}.every(id => q(`#screen-details .sc-agents [data-value="${{id}}"]`))')   # others may be there from earlier tests
        self.assertEqual(c.eval(chosen)[1], '30m')
        self.press(c, f'.sc-agents [data-value="{juno}"]')                    # one press, and the card stays open
        self.assertEqual(c.eval(chosen), ['Juno', '30m'])
        self.assertIn('Juno', c.eval('q("#screen-details header").textContent'))
        self.assertTrue(c.eval(f'document.activeElement.dataset.value === "{juno}" && !!q("#screen-details:popover-open")'))
        while c.eval('document.activeElement.dataset.value') != str(milo):     # and with the arrows
          self.key(c, 'ArrowRight', 'ArrowRight', 39)
          self.assertTrue(c.eval('q(".sc-agents").contains(document.activeElement)'))
        c.eval('document.activeElement.click(); true')
        self.assertEqual(c.eval(chosen), ['Milo', '30m'])
        self.press(c, '.sc-times [data-value="15"]')
        self.assertEqual(c.eval(chosen), ['Milo', '15m'])
        self.assertTrue(c.eval("""[...document.querySelectorAll('#screen-details button')].every(b => {
          const r = b.getBoundingClientRect(), box = q('#screen-details').getBoundingClientRect();
          return r.height >= 34 && r.left >= box.left && r.right <= box.right; })"""))
        time.sleep(.7)
        self.press(c, '.sc-yes')
        self.wait(c, 'q("#screen-capsule")?.dataset.state === "live"')
        self.assertEqual(c.eval('[sim.calls.find(x => x.op === "start")].map(x => [x.agent_id, x.duration_sec])[0]'), [milo, 900])
        self.calm(c)

  def test_the_request_shown_is_the_request_allowed(self):
    c = self.page()
    c.eval(f'sim.asks({self.author.pid}, "First")')
    self.wait(c, '!!q("#screen-capsule")')
    c.eval('tap("#screen-capsule .sc-who")')
    time.sleep(.7)
    c.eval(f'sim.asks({self.author.pid}, "Second")')
    self.wait(c, 'q(".sc-yes")?.disabled && !q(".sc-ended").hidden')
    self.assertEqual(c.eval('q("#screen-details blockquote p").textContent'), 'First')
    c.eval('tap(".sc-yes")')
    self.assertFalse(c.eval('sim.calls.some(x => x.op === "allow")'))
    self.calm(c)

  # ---- every guide action, again and again, with nothing in between ----
  def test_all_guide_actions(self):
    deck = self.widget()
    day = time.strftime('%Y-%m-%d', time.localtime(time.time() + 86400))
    entry = self.api(self.own, 'POST', 'calendar/entries', dict(day_date=day, title='Walk', locked=False, start_minute=600,
                     end_minute=660, timezone='UTC'), 201)['entry']['id']
    dm = self.api(self.own, 'POST', 'messages', {'to': self.author.pid, 'body': 'Hello'})['message']['conversation_id']
    c = self.page()
    self.grant(c)
    time.sleep(2.6)
    steps = [
      ('message', ['show', dict(kind='message', conversation_id=self.cid, message_id=self.mid)], 'chat'),
      ('point', ['point', dict(kind='message', conversation_id=self.cid, message_id=self.mid)], 'chat'),
      ('project', ['show', dict(kind='project', project_id=self.project['id'])], 'project'),
      ('row', ['show', dict(kind='task', task_id=self.task, view='details')], 'project'),
      ('history', ['show', dict(kind='task', task_id=self.task)], 'task'),
      ('calendar', ['show', dict(kind='calendar', day=day, entry_id=entry)], 'calendar'),
      ('widget', ['show', dict(kind='widget', conversation_id=self.cid, message_id=deck)], 'widget'),
      ('chat', ['show', dict(kind='chat', conversation_id=dm)], 'chat'),
      ('switcher', ['find', dict(surface='quick_switcher', query='Field')], 'private'),
      ('back to the chat', ['show', dict(kind='chat', conversation_id=self.cid)], 'chat'),
      ('search', ['find', dict(surface='chat_search', conversation_id=self.cid, query='journal')], 'private'),
      ('widget again', ['show', dict(kind='widget', conversation_id=self.cid, message_id=deck)], 'widget'),
      ('look', ['look'], 'widget'),
    ]
    for name, step, at in steps:
      r = self.run_(c, step)
      self.assertEqual((name, r['status'], (r['pages'] or [{}])[0].get('at')), (name, 'ok', at), r)
      self.assertEqual(c.eval('q("#screen-capsule").dataset.state'), 'live', name)
    # The same in one run: a step waits for nothing but the one before it.
    r = self.run_(c, *[s for _, s, _ in steps])
    self.assertEqual((r['status'], r['n'], len(r['pages'])), ('ok', len(steps), len(steps)), r)
    self.assertEqual(c.eval('sim.calls.filter(x => ["pause", "resume", "share", "unshare"].includes(x.op)).length'), 0)
    self.calm(c)

  # ---- widgets: input in there counts, and never locks the agent out for good ----
  def test_input_inside_a_widget(self):
    deck = self.widget()
    here = dict(kind='widget', conversation_id=self.cid, message_id=deck)
    card = f'.lw-card[data-widget-mid="{deck}"] iframe'
    c = self.page()
    c.eval("""window.heard = []; const tell = LyraScreen.widgetInput;
      LyraScreen.widgetInput = (...a) => { heard.push([a[0], a[1]?.className.includes('lw-card'), a.length]); return tell(...a); }; true""")
    self.assertEqual(self.said(c, ['look']), 'unknown')                       # no grant, nobody answers
    self.press(c, '#messages')
    self.grant(c)
    time.sleep(2.6)
    self.assertEqual(self.said(c, ['show', here]), 'ok')
    self.press(c, card, 80, 60)                                               # the button. For a moment after the frame has
    self.assertEqual(self.said(c, ['show', here]), 'owner_active')            # moved, the board can get this press: it counts
    if not c.eval('heard.length'):
      self.press(c, card, 80, 60)
    self.wait(c, 'heard.length === 1')
    self.assertEqual(c.eval('document.activeElement.tagName'), 'IFRAME')      # the focus stays in there
    time.sleep(2.6)
    self.assertEqual(self.said(c, ['show', here]), 'ok')
    self.press(c, card, 80, 150)                                              # the field
    c.eval('heard.length = 0')
    for letter in 'secret':
      c.send('Input.insertText', {'text': letter})
    self.wait(c, 'heard.length > 0')
    self.assertEqual(c.eval('[heard[0], heard.length < 3]'), [['key', True, 2], True])   # that, never what
    time.sleep(2.8)
    self.assertEqual(self.said(c, ['show', here]), 'owner_active')            # typing in there needs a longer rest
    time.sleep(2.4)
    self.assertEqual(self.said(c, ['show', here]), 'ok')
    self.assertEqual(self.said(c, ['show', dict(kind='chat', conversation_id=self.cid)]), 'ok')
    self.assertTrue(c.eval(f"""!!q('.lw-card.is-staged[data-widget-mid="{deck}"]')"""))   # used by the Owner: it stays open
    self.assertEqual(self.said(c, ['show', here]), 'ok')
    self.press(c, card, 80, 60)
    self.key(c, '>', 'Period', 190, 2 | 8)                                    # Ctrl+Shift+. from inside
    self.wait(c, '!q("#screen-capsule") && sim.session === null')
    c.eval('heard.length = 0')
    self.press(c, card, 80, 60)
    time.sleep(.4)
    self.assertEqual(c.eval('heard'), [])                                     # without a grant widgets report nothing
    self.calm(c)

  def test_a_widget_the_owner_uses_stays_open(self):
    c, notes, away = self.notes()
    card = f'.lw-card[data-widget-mid="{notes}"]'
    here = ['show', dict(kind='widget', conversation_id=self.cid, message_id=notes)]
    self.grant(c)
    time.sleep(.5)
    self.press(c, card + ' iframe', 100, 235)                                 # while it is still small in its chat
    time.sleep(2.7)
    self.assertEqual(self.said(c, here), 'ok')
    self.assertTrue(c.eval(f"!!q('{card}.is-staged')"))
    self.assertEqual(self.said(c, away), 'ok')
    self.assertFalse(c.eval(f"!!q('{card}.is-staged')"))                      # the agent takes along what it has opened
    self.assertEqual(self.said(c, here), 'ok')
    self.press(c, card + ' .lw-title')                                        # its title bar
    time.sleep(2.7)
    self.assertEqual(self.said(c, away), 'ok')
    self.assertTrue(c.eval(f"!!q('{card}.is-staged')"))
    self.calm(c)

  def typed_in(self, c, mid, text, dy=30):
    """Types into a widget's field: at 30 px its text area, at 85 px its one-line field."""
    frame = f'.lw-card[data-widget-mid="{mid}"] iframe'
    c.eval(f"q('{frame}').scrollIntoView({{block: 'center'}}); true")
    time.sleep(.4)
    self.press(c, frame, 100, dy)
    time.sleep(.25)
    c.send('Input.insertText', {'text': text})
    return frame

  def notes(self, html=NOTES):
    notes = self.widget(html, 'Notes')
    dm = self.api(self.own, 'POST', 'messages', {'to': self.author.pid, 'body': 'Hello'})['message']['conversation_id']
    c = self.page()
    self.wait(c, f"!!q('.lw-card[data-widget-mid=\"{notes}\"] iframe')")
    return c, notes, ['show', dict(kind='chat', conversation_id=dm)]

  def test_text_in_a_widget_stays(self):
    """A frame goes with its chat, and the text in it as well. So nobody leads away from there while it holds some."""
    c, notes, away = self.notes()
    frame = self.typed_in(c, notes, 'An hour of notes')                       # before anyone was allowed anything
    c.eval(f"window.mine = q('{frame}'); window.loads = 0; mine.addEventListener('load', () => loads++); true")
    here = dict(kind='widget', conversation_id=self.cid, message_id=notes)
    self.press(c, '#conv-header')
    self.grant(c)
    time.sleep(2.7)
    self.assertEqual(self.said(c, ['look']), 'ok')
    self.assertEqual(self.said(c, away), 'owner_writing')
    for target in (dict(kind='project', project_id=self.project['id']), dict(kind='calendar', day=time.strftime('%Y-%m-%d')),
                   dict(kind='task', task_id=self.task), dict(kind='widget', conversation_id=self.cid, message_id=self.widget())):
      self.assertEqual((target['kind'], self.said(c, ['show', target])), (target['kind'], 'ok'))
      time.sleep(.4)                                                          # the board takes down frames that are far away
      self.assertEqual((target['kind'], c.eval('[mine.isConnected, loads]')), (target['kind'], [True, 0]))
    self.assertEqual(self.said(c, away), 'owner_writing')
    self.assertEqual(self.said(c, ['show', here]), 'ok')
    self.assertEqual(self.said(c, ['show', {**here, 'state': 'close'}]), 'owner_writing')
    self.assertEqual(self.said(c, away), 'ok')                                # opened by the agent, and it stays open
    time.sleep(.4)
    self.assertEqual(c.eval('[mine.isConnected, loads]'), [True, 0])
    self.press(c, frame, 100, 135)                                            # now the widget keeps the text itself
    time.sleep(2.7)
    self.assertEqual(self.said(c, ['show', {**here, 'state': 'close'}]), 'ok')
    self.assertFalse(c.eval('mine.isConnected'))
    self.calm(c)

  def test_what_counts_as_text_in_a_widget(self):
    c, notes, away = self.notes()
    self.grant(c)
    frame = f'.lw-card[data-widget-mid="{notes}"]'
    self.typed_in(c, notes, 'Paris', 85)                                      # a few characters are soon typed again
    self.wait(c, 'LyraScreen.watching()')
    time.sleep(.3)
    held = "widgetsUI.holdsText($('messages'))"
    self.assertFalse(c.eval(held))
    c.send('Input.insertText', {'text': ' in the spring'})
    self.wait(c, held)
    for _ in range(30):
      self.key(c, 'Backspace', 'Backspace', 8)
    self.wait(c, '!' + held)                                                  # emptied by the Owner
    self.typed_in(c, notes, 'Yes', 30)                                        # a text area is for more: any text counts
    self.wait(c, held)
    self.press(c, frame + ' iframe', 100, 135)                                # kept by the widget
    self.wait(c, '!' + held)
    self.typed_in(c, notes, 'Bread & "milk"', 185)                            # formatted text, saved as HTML inside JSON
    self.wait(c, held)
    self.press(c, frame + ' iframe', 100, 135)
    self.wait(c, '!' + held)
    self.typed_in(c, notes, ' for two', 185)
    self.wait(c, held)
    self.press(c, frame + ' iframe', 100, 235)                                # taken away by the widget
    self.wait(c, '!' + held)
    self.typed_in(c, notes, ', and more', 30)
    self.wait(c, held)
    c.eval('tap(".sc-stop")')                                                 # without an agent nothing is held back
    self.wait(c, '!' + held)
    self.calm(c)

  def test_ticks_in_a_widget(self):
    """Three choices are work that would be missed; what the widget chose itself and a second thought are not."""
    c, form, away = self.notes(FORM)
    self.grant(c)
    frame, held = f'.lw-card[data-widget-mid="{form}"] iframe', "widgetsUI.holdsText($('messages'))"
    c.eval(f"q('{frame}').scrollIntoView({{block: 'center'}}); true")
    time.sleep(.5)
    middle = c.eval(f"q('{frame}').getBoundingClientRect().width / 2")
    for name, x, y, want in (('a box', middle, 20, False), ('two', middle, 60, False), ('one the widget had ticked', middle, 100, True),
                             ('ticked again', middle, 100, False), ('a choice', middle / 2, 140, True), ('the other one', middle * 1.5, 140, True),
                             ('the first box again', middle, 20, False), ('a choice in another group', middle, 180, True), ('kept', middle, 260, False)):
      self.press(c, frame, x, y)
      time.sleep(.25)
      self.assertEqual((name, c.eval(held)), (name, want))
    self.press(c, frame, middle, 20)
    self.press(c, frame, middle, 100)
    self.press(c, frame, middle, 220)
    time.sleep(.25)
    self.assertFalse(c.eval(held))
    c.send('Input.insertText', {'text': '12'})                                # a number is one more
    self.wait(c, held)
    time.sleep(2.7)
    self.assertEqual(self.said(c, away), 'owner_writing')
    self.calm(c)

  def test_a_drawing_in_a_widget(self):
    """Only the widget knows of it, and says so as any web page does. It is asked, and it can neither forget nor hold for ever."""
    c, form, away = self.notes(FORM)
    back, here = ['show', dict(kind='chat', conversation_id=self.cid)], dict(kind='widget', conversation_id=self.cid, message_id=form)
    frame = f'.lw-card[data-widget-mid="{form}"] iframe'
    ready = f"!!q('.lw-card[data-widget-mid=\"{form}\"][data-state=ready] iframe')"
    self.grant(c)

    def press(y, rest=2.7):
      self.wait(c, ready)
      c.eval(f"q('{frame}').scrollIntoView({{block: 'center'}}); true")
      time.sleep(.5)
      self.press(c, frame, 100, y)
      time.sleep(rest)
    press(20)                                                                 # used, but nothing drawn
    self.assertEqual([self.said(c, away), self.said(c, back)], ['ok', 'ok'])
    press(300)
    c.eval(f"window.mine = q('{frame}'); true")
    self.assertEqual(self.said(c, away), 'owner_writing')
    self.assertEqual(self.said(c, ['show', dict(kind='project', project_id=self.project['id'])]), 'ok')
    self.assertEqual(self.said(c, ['show', here]), 'ok')                      # opened by the agent
    self.assertEqual(self.said(c, ['show', {**here, 'state': 'close'}]), 'owner_writing')
    self.assertTrue(c.eval('mine.isConnected'))
    press(260)                                                                # kept by the widget
    self.assertEqual([self.said(c, ['show', {**here, 'state': 'close'}]), self.said(c, away), self.said(c, back)], ['ok'] * 3)
    press(300, .3)
    press(340)                                                                # a widget that does not answer is not waited for
    self.assertEqual(self.said(c, away), 'ok')
    self.calm(c)

  def test_a_widget_nobody_has_used_holds_nobody(self):
    c, _form, away = self.notes(FORM.replace('drawn = false', 'drawn = true'))                           # it would always say that work is lost
    self.grant(c)
    self.assertEqual(self.said(c, away), 'ok')
    self.calm(c)

  def test_text_in_a_widget_outlasts_the_limit_of_frames(self):
    mids = []
    for i in range(8):
      if i == 4:
        self.clock.advance(70)                                                # five uploads a minute are the limit
      mids.append(self.widget(NOTES, f'Notes {i}'))
    c = self.page()
    self.grant(c)
    seen = "document.querySelectorAll('#messages .lw-card iframe').length"
    frame = f'.lw-card[data-widget-mid="{mids[0]}"] iframe'
    c.eval(f"""q('.lw-card[data-widget-mid="{mids[0]}"]').scrollIntoView({{block: 'center'}}); true""")
    self.wait(c, f"!!q('{frame}')")
    time.sleep(.6)
    self.typed_in(c, mids[0], 'An hour of notes')
    time.sleep(.4)
    self.press(c, '#conv-header')                                             # a frame with the focus stays anyway
    c.eval(f"window.mine = q('{frame}'); true")
    for mid in mids[1:]:
      c.eval(f"""q('.lw-card[data-widget-mid="{mid}"]').scrollIntoView({{block: 'center'}}); true""")
      self.wait(c, f"!!q('.lw-card[data-widget-mid=\"{mid}\"] iframe')")
      time.sleep(.25)
    self.assertEqual(c.eval(f'[mine.isConnected, {seen} <= 7]'), [True, True])
    self.calm(c)

  # ---- views no agent may see: a reason, and the grant goes on ----
  def test_protected_views(self):
    self.guest('Mira')
    mira = self.app.db.one("SELECT id FROM principals WHERE display_name LIKE 'mira%'")[0]
    human = self.api(self.own, 'POST', 'messages', {'to': mira, 'body': 'Between us'})['message']['conversation_id']
    guest = self.api(self.author, 'POST', 'messages', {'to': mira, 'body': 'Hello'})['message']['conversation_id']
    day = time.strftime('%Y-%m-%d', time.localtime(time.time() + 86400))
    locked = self.api(self.own, 'POST', 'calendar/entries', dict(day_date=day, title='Doctor', locked=True, start_minute=600,
                      end_minute=660, timezone='UTC'), 201)['entry']['id']
    c = self.page()
    self.grant(c)
    time.sleep(2.6)
    back = f'document.querySelectorAll("dialog[open]").forEach(d => d.close()); setTab("chats"); openConv({self.cid}, {{passive: true}})'
    views = [
      ('human chat', f'openConv({human}, {{passive: true}})', f'S.msgsConvId === {human}', 'protected'),
      ('agent and Guest', f'openConv({guest}, {{passive: true}})', f'S.msgsConvId === {guest}', 'protected'),
      ('Senate', 'setTab("senate")', 'currentTab() === "senate"', 'protected'),
      ('Guests', 'setTab("guests")', 'currentTab() === "guests"', 'protected'),
      ('locked entry', f'''openCalendar().then(() => {{ const open = setInterval(() => {{
          const el = q('dialog.calendar .cal-b[data-id="{locked}"]'); if (el) {{ el.click(); clearInterval(open); }} }}, 50); }})''',
       '!!q("dialog.calendar[open]") && LyraCalendar.page()?.at === "private" && !!q("dialog.calendar .cal-slip, dialog.calendar .cal-pop")',
       'protected'),
      ('password', """document.body.append(window.pw = h('dialog', {}, h('input', {type: 'password'}))); pw.showModal()""",
       'pw.open', 'protected'),
      ('host settings', 'q("#host-dialog").showModal()', 'q("#host-dialog").open', 'owner_dialog'),
      ('new project', 'q("#project-dialog").showModal()', 'q("#project-dialog").open', 'owner_dialog'),
    ]
    say = ['show', dict(kind='chat', conversation_id=self.cid)]
    for name, go, there, reason in views:
      c.eval(f'void (() => {{ {go} }})()')
      self.wait(c, there)
      self.assertEqual((name, self.said(c, ['look']), self.said(c, say), c.eval('q("#screen-capsule")?.dataset.state')),
                       (name, reason, reason, 'live'))
      c.eval(f'void (() => {{ {back} }})()')
      self.wait(c, f'S.msgsConvId === {self.cid} && threadVisible() && !q("dialog[open]")')
      self.assertEqual((name, self.said(c, ['look']), self.said(c, say)), (name, 'ok', 'ok'))
    self.assertEqual(c.eval('sim.session.grant_epoch'), 1)
    self.calm(c)

  def test_a_decision_card(self):
    """While the Owner answers one, the agent stays out. Safari gives a pressed option no focus, so the press counts."""
    card = self.api(self.author, 'POST', self.chat + '/messages', {'body': CARD})['message']['id']
    here = dict(kind='message', conversation_id=self.cid, message_id=card)
    c = self.page()
    self.grant(c)
    self.wait(c, '!!q(".md-q [role=radio]")')
    c.eval("document.addEventListener('mousedown', e => { if (e.target.closest('.md-q')) e.preventDefault(); }, true); true")
    time.sleep(2.7)
    self.assertEqual(self.said(c, ['point', here]), 'ok')                     # nobody is answering yet
    self.press(c, '.md-q [role=radio]')
    self.assertEqual(c.eval('document.activeElement.closest(".md-q")'), None)
    time.sleep(2.7)
    for step in (['look'], ['point', here], ['composer_read', dict(conversation_id=self.cid)], ['show', dict(kind='project', project_id=self.project['id'])]):
      self.assertEqual((step[0], self.said(c, step)), (step[0], 'protected'))
    self.assertEqual(c.eval('q("#screen-capsule").dataset.state'), 'live')
    c.send('Input.dispatchMouseEvent', dict(type='mouseWheel', x=700, y=400, deltaX=0, deltaY=-10))
    time.sleep(2.7)
    self.assertEqual(self.said(c, ['look']), 'protected')                     # looking around in the chat is no answer
    self.press(c, '#conv-header')
    time.sleep(2.7)
    self.assertEqual(self.said(c, ['look']), 'ok')
    self.press(c, '.md-q [role=radio]')
    self.assertEqual(self.said(c, ['look']), 'protected')
    c.eval('q(".md-q.is-active .md-q-submit").click(); true')
    self.wait(c, '!q(".md-q.is-active")')
    time.sleep(2.7)
    self.assertEqual(self.said(c, ['point', here]), 'ok')
    self.calm(c)

  # ---- the Owner at work ----
  def test_the_owner_at_work(self):
    dm = self.api(self.own, 'POST', 'messages', {'to': self.author.pid, 'body': 'Hello'})['message']['conversation_id']
    there, here = dict(kind='chat', conversation_id=dm), dict(kind='message', conversation_id=self.cid, message_id=self.mid)
    c = self.page()
    self.grant(c)
    self.press(c, '#messages')
    self.assertEqual(self.said(c, ['show', there]), 'owner_active')
    self.assertEqual(self.said(c, ['look']), 'ok')
    c.eval('box().focus()')
    c.send('Input.insertText', {'text': 'Half a sentence'})
    time.sleep(2.6)
    self.assertEqual(self.said(c, ['show', there]), 'owner_writing')
    self.assertEqual(self.said(c, ['point', here]), 'ok')                     # nothing moves for that
    self.assertEqual(c.eval('box().value'), 'Half a sentence')
    c.eval('box().value = ""; box().dispatchEvent(new InputEvent("input", {bubbles: true})); true')
    self.assertEqual(self.said(c, ['show', there]), 'ok')
    self.assertEqual(self.said(c, ['show', here]), 'ok')
    # Scrolling delays the start of a run and does not stop one. A key stops it after the step it met.
    wheel = lambda: c.send('Input.dispatchMouseEvent', dict(type='mouseWheel', x=700, y=400, deltaX=0, deltaY=-40))
    wheel()
    time.sleep(.2)
    self.assertEqual(self.said(c, ['show', there]), 'owner_active')
    time.sleep(2.6)
    slow = """{ const send = window.fetch; window.fetch = async (u, o) => {
      if (String(u).includes('/messages?')) await new Promise(r => setTimeout(r, 500)); return send(u, o); }; }"""
    c.eval(slow + ' true')
    chats = json.dumps([['show', there], ['show', dict(kind='chat', conversation_id=self.cid)], ['show', there]])
    for act, expected in ((wheel, ['ok', 3]), (lambda: self.key(c, 'Shift', 'ShiftLeft', 16), ['interrupted', 1])):
      c.eval(f'window.done = null; sim.runs({chats}).then(r => done = r); true')
      time.sleep(.75)                                                         # in the middle of the second step
      act()
      self.wait(c, '!!done')
      self.assertEqual(c.eval('[done.reason || done.status, done.pages.length]'), expected)
      time.sleep(2.7)
    self.assertEqual(self.said(c, ['show', dict(kind='chat', conversation_id=self.cid)]), 'ok')
    self.calm(c)

  def test_stop_in_the_middle_of_a_step(self):
    dm = self.api(self.own, 'POST', 'messages', {'to': self.author.pid, 'body': 'Hello'})['message']['conversation_id']
    c = self.page()
    self.grant(c)
    time.sleep(2.6)
    c.eval("""{ const send = window.fetch; window.fetch = async (u, o) => {
      if (String(u).includes('/messages?')) await new Promise(r => setTimeout(r, 700)); return send(u, o); }; } true""")
    c.eval(f'window.done = null; sim.runs([["show", {json.dumps(dict(kind="chat", conversation_id=dm))}]]).then(r => done = r); true')
    time.sleep(.3)
    self.press(c, '#screen-capsule .sc-stop')
    self.assertFalse(c.eval('!!q("#screen-capsule")'))
    time.sleep(1.2)
    self.assertEqual(c.eval('[S.conv.id, done.status, sim.session, sim.calls.filter(x => x.op === "ack").length]'),
                     [self.cid, 'unknown', None, 0])
    self.calm(c)

  # ---- drafts: one grant covers them too ----
  def test_a_hint_waits_for_news_of_the_grant(self):
    """After a restart the server wants the agent to look again. The draft can be back before the page has heard that."""
    c = self.page()
    c.eval("""window.gate = null; const plain = window.fetch;
      window.fetch = async (url, o) => { const r = await plain(url, o); if (/\\/draft$/.test(url)) await gate; return r; }; true""")
    self.grant(c)
    p, n = None, 0
    for news, placed in (('sim.session.grant_epoch = 2', False), ('sim.down = true', False), ('0', True)):
      time.sleep(2.6)
      c.eval('window.gate = new Promise(done => { window.release = done; }); sim.late.status = { ms: 700 }; true')
      p = self.propose(text=f'@{self.author.handle} Version {(n := n + 1)}', **({'if_version': p['version']} if p else {}))
      c.eval(f"""void sim.hint('screen_session', {{ tab_id: sim.tab, session_id: sim.session.id, grant_epoch: sim.session.grant_epoch,
        conversation_id: {self.cid}, draft_id: {json.dumps(p['id'])}, version: {p['version']} }});
        {news}; void sim.hint('connect'); true""")
      time.sleep(.2)
      c.eval('release(); true')
      time.sleep(.25)
      self.assertEqual((news, c.eval('box().value')), (news, ''))             # the draft is here, the news is not
      time.sleep(.9)
      self.assertEqual((news, bool(c.eval('box().value'))), (news, placed))
      c.eval('sim.down = false; sim.late = {}; void sim.hint("connect"); true')
    self.calm(c)

  def test_draft(self):
    c = self.page()
    self.grant(c)
    self.assertFalse(c.eval('!!q(".fa-share")?.getClientRects().length'))     # no second switch
    c.eval('box().focus()')
    c.send('Input.insertText', {'text': 'Meet on Tuesday at ten'})
    read = ['composer_read', dict(conversation_id=self.cid)]
    self.assertEqual(self.said(c, read), 'owner_active')
    time.sleep(2.6)
    r = self.run_(c, read)
    self.assertEqual((r['status'], r['pages'][0]['text']), ('ok', 'Meet on Tuesday at ten'))
    edit = dict(conversation_id=self.cid, rev=r['pages'][0]['rev'], old_text='Tuesday', new_text='Wednesday')
    self.assertEqual(self.said(c, ['composer_edit', edit]), 'ok')
    self.assertEqual(c.eval('box().value'), 'Meet on Wednesday at ten')
    self.wait(c, '!!q(".fa-undo")')
    self.assertIn('Iris', c.eval('q(".fa-change").textContent'))
    self.assertEqual(self.said(c, ['composer_edit', edit]), 'target_changed')   # read first
    c.eval('tap(".fa-undo")')
    self.assertEqual(c.eval('box().value'), 'Meet on Tuesday at ten')
    # Another tab may have added to the saved draft, or replaced it. The credit goes with its text.
    dm = self.api(self.own, 'POST', 'messages', {'to': self.author.pid, 'body': 'Hello'})['message']['conversation_id']
    for text, credited in (('Hello. Meet on Wednesday at ten, please', True), ('All of it is mine', False)):
      time.sleep(2.6)
      r = self.run_(c, read)
      self.assertEqual(self.said(c, ['composer_edit', {**edit, 'rev': r['pages'][0]['rev']}]), 'ok')
      time.sleep(.6)
      c.eval(f'openConv({dm}); true')
      self.wait(c, f'S.msgsConvId === {dm}')
      c.eval(f"""{{ const key = Object.keys(localStorage).find(k => k.endsWith('draft.conv:{self.cid}'));
        localStorage.setItem(key, localStorage.getItem(key).replace('Meet on Wednesday at ten', {json.dumps(text)})); }}
        openConv({self.cid}); true""")
      self.wait(c, f'S.msgsConvId === {self.cid} && box().value === {json.dumps(text)}')
      self.assertEqual(c.eval('!!sharedDrafts.live.credit()'), credited)
      if credited:                                                            # and Undo still finds the place
        c.eval('tap(".fa-undo")')
        self.assertEqual(c.eval('box().value'), text.replace('Wednesday', 'Tuesday'))
      c.eval('box().value = "Meet on Tuesday at ten"; box().dispatchEvent(new InputEvent("input", {bubbles: true})); true')
    # Composing a word suspends the agent for as long as it takes, and does not end anything.
    c.send('Input.imeSetComposition', dict(text='ni', selectionStart=2, selectionEnd=2))
    time.sleep(3)
    self.assertEqual(self.said(c, read), 'owner_active')
    c.send('Input.insertText', {'text': '你'})
    time.sleep(2.7)
    self.assertEqual(self.said(c, read), 'ok')
    c.eval('setTab("projects")')
    self.assertEqual(self.said(c, read), 'chat_not_open')
    c.eval('setTab("chats")')
    self.assertEqual(self.said(c, read), 'ok')
    c.eval('box().value = ""; box().dispatchEvent(new InputEvent("input", {bubbles: true})); true')
    self.calm(c)

  def test_words_typed_while_an_edit_is_on_its_way_are_kept(self):
    """The server has the agent's edit, and the page is left before it hears so. That edit goes, the Owner's words stay."""
    c = self.page()
    self.grant(c)
    c.eval('box().focus()')
    c.send('Input.insertText', {'text': 'Meet on Tuesday at ten'})
    time.sleep(2.6)
    r = self.run_(c, ['composer_read', dict(conversation_id=self.cid)])
    c.eval('sim.late.ack = {ms: 9000, early: true}; true')
    self.assertEqual(self.said(c, ['composer_edit', dict(conversation_id=self.cid, rev=r['pages'][0]['rev'], old_text='Tuesday', new_text='Wednesday')]), 'ok')
    self.assertEqual(c.eval('[box().value, !!q(".fa-undo")]'), ['Meet on Wednesday at ten', False])
    c.send('Input.insertText', {'text': ', please'})
    c.eval('window.old = true; location.reload(); true')
    self.wait(c, '!window.old && !!S.board && S.conn.up && !!window.LyraScreen?.widgetInput', 12)
    c.eval(f'openConv({self.cid}, {{user: true}}); true')
    self.wait(c, 'box()?.value === "Meet on Tuesday at ten, please"')
    self.assertFalse(c.eval('!!sharedDrafts.live.credit() || !!q(".fa-undo")'))
    self.calm(c)

  # ---- discovery and execution ask the same gate ----
  def test_discovery_tells_what_happens(self):
    chat, msg = dict(kind='chat', conversation_id=self.cid), dict(kind='message', conversation_id=self.cid, message_id=self.mid)
    ops = dict(look={}, show=chat, point=msg, find=dict(surface='quick_switcher', query='journal'),
               arrange=dict(panel='sidebar', state='closed', conversation_id=self.cid),
               composer_read=dict(conversation_id=self.cid), draw=dict(mark=dict(kind='circle', box=[.6, .3, .1, .1]), mark_id='m-1'), clear_all={},
               widget_nav=dict(widget=dict(conv_id=self.cid, msg_id=1, bundle_sha256='0' * 64, frame_gen=1, verb='outline')))
    c = self.page()
    self.grant(c)
    time.sleep(2.6)
    views = [
      ('at rest', 'true', '0'),
      ('private', 'setTab("senate")', 'setTab("chats")'),
      ('projects', 'setTab("projects")', 'setTab("chats")'),
      ('dialog', 'q("#host-dialog").showModal()', 'q("#host-dialog").close()'),
      ('writing', 'box().focus()', 'box().value = ""; box().dispatchEvent(new InputEvent("input", {bubbles: true}))'),
      ('hidden', 'Object.defineProperty(document, "hidden", {value: true, configurable: true})', 'delete document.hidden'),
    ]
    for name, go, back in views:
      for op, args in ops.items():
        c.eval(f'void ({go})')
        if name == 'writing':
          c.send('Input.insertText', {'text': 'x'})
          time.sleep(2.6)
        told = c.eval(f'sim.discover({json.dumps(op)})')[op]
        self.assertEqual((name, op, self.said(c, [op, args])), (name, op, told or 'ok'))
        c.eval(f'void (() => {{ {back} }})(); if (q("#qs-dialog").open) q("#qs-dialog").close(); true')
    c.eval('setTab("projects")')
    self.assertEqual(self.said(c, ['find', dict(surface='chat_search', conversation_id=self.cid, query='x')]), 'chat_not_open')
    context = 'sim.calls.findLast(x => x.op === "claim").conversation_id'
    self.assertIsNone(c.eval(context))
    c.eval('setTab("chats")')
    self.assertEqual(self.said(c, ['look']), 'ok')
    self.assertEqual(c.eval(context), self.cid)                               # what "here" means is told with the claim
    self.calm(c)

  # ---- lost, late and overtaken answers ----
  def test_lost_and_late_answers(self):
    c = self.page()
    self.grant(c)
    c.eval('sim.late.status = {ms: 900, early: true}; void sim.hint("screen_session"); true')     # answered before Stop, heard after
    time.sleep(.2)
    c.eval('sim.down = true; tap(".sc-stop")')
    self.assertFalse(c.eval('!!q("#screen-capsule")'))
    time.sleep(1.3)
    self.assertFalse(c.eval('!!q("#screen-capsule")'))
    self.assertTrue(c.eval('!!sim.session'))                                  # the server has not heard it yet
    c.eval('sim.down = false; delete sim.late.status; dispatchEvent(new Event("online")); true')
    self.wait(c, 'sim.session === null')
    self.wait(c, '!sessionStorage.getItem("lyra.screen.tab.stop")')
    # A newer answer is not undone by an older one.
    c.eval('sim.late.status = {ms: 700, early: true}; void sim.hint("screen_session"); true')
    time.sleep(.1)
    c.eval(f'delete sim.late.status; sim.ask = {{id: "a".repeat(32), agent: sim.agent({self.author.pid}), until: Date.now() / 1000 + 60}}; true')
    c.eval('sim.late.decline = {ms: 0}; void sim.hint("screen_session"); true')
    time.sleep(1)
    self.wait(c, 'q("#screen-capsule")?.dataset.state === "ask"')
    c.eval('sim.ask = null; void sim.hint("screen_session"); true')
    # The next step's hint beats the answer to the last one.
    self.grant(c)
    time.sleep(2.6)
    c.eval('sim.late.ack = {ms: 400, early: true}; true')
    for _ in range(3):
      self.assertEqual(self.said(c, ['look']), 'ok')
    c.eval('delete sim.late.ack')
    # A restarted server counts from its own clock and knows this tab again.
    c.eval('sim.boot = "boot-2"; sim.skew = -3600; const s = sim.session; s.until -= 3600; s.idle_until -= 3600; s.grant_epoch++; true')
    c.eval('void sim.hint("connect"); true')
    time.sleep(.3)
    self.assertEqual(self.said(c, ['look']), 'ok')
    self.assertEqual(c.eval('q("#screen-capsule time").textContent'), '30m')
    self.calm(c)

  def test_clock_other_tab_and_hand_over(self):
    other = self.agent(self.own, f'noor{self.seq}')
    self.api(self.own, 'POST', 'senate/senators', {'principal_id': other.pid})
    with self.app.db.tx() as db:
      db.execute("UPDATE principals SET display_name='Noor' WHERE id=?", (other.pid,))
    deck = self.widget()
    c = self.page()
    self.grant(c)
    for idle, shown in ((400, '30m'), (230, '4m'), (2, '1m')):                   # the idle end shows once it is near
      c.eval(f'sim.session.idle_until = Date.now() / 1000 + {idle}; void sim.hint("screen_session"); true')
      self.wait(c, f'q("#screen-capsule time").textContent === "{shown}"')
    c.eval('sim.down = true')
    self.wait(c, '!q("#screen-capsule")', 4)                                  # the clock ends it, without the server
    c.eval('sim.down = false; sim.session = null; true')
    # Held by another tab: this one shows it, and can stop it.
    c.eval(f'sim.elsewhere = {{session_id: "s1", agent: sim.agent({self.author.pid}), until: Date.now() / 1000 + 600}}; void sim.hint("screen_session"); true')
    self.wait(c, 'q("#screen-capsule")?.dataset.state === "elsewhere"')
    self.assertEqual(self.said(c, ['look']), 'unknown')
    c.eval('tap(".sc-stop")')
    self.assertEqual(c.eval('[!!q("#screen-capsule"), sim.calls.findLast(x => x.op === "stop").session_id]'), [False, 's1'])
    self.wait(c, 'sim.elsewhere === null')
    c.eval(f'sim.elsewhere = {{session_id: "s2", agent: sim.agent({self.author.pid}), until: Date.now() / 1000 + 600}}; void sim.hint("screen_session"); true')
    self.wait(c, 'q("#screen-capsule")?.dataset.state === "elsewhere"')
    self.press(c, f'.lw-card[data-widget-mid="{deck}"] iframe', 80, 60)
    self.wait(c, 'document.activeElement.tagName === "IFRAME"')
    self.key(c, '>', 'Period', 190, 2 | 8)                                    # Ctrl+Shift+. from inside a widget works there too
    self.wait(c, '!q("#screen-capsule") && sim.elsewhere === null')
    self.assertEqual(c.eval('sim.calls.findLast(x => x.op === "stop").session_id'), 's2')
    # Another agent asks while one has control: only Allow replaces it.
    self.grant(c)
    c.eval(f'sim.asks({other.pid}, "May I take over?")')
    self.wait(c, 'q("#screen-capsule").classList.contains("is-asked")')
    self.assertEqual(c.eval('[q(".sc-who b").textContent, !!q(".sc-stop")]'), ['Noor', True])
    c.eval('tap(".sc-who")')
    self.assertIn('This ends the control of Iris.', c.eval('q("#screen-details").textContent'))
    time.sleep(.7)
    c.eval('tap(".sc-yes")')
    self.wait(c, 'q("#screen-capsule")?.dataset.state === "live" && q(".sc-who b").textContent === "Noor"')
    self.calm(c)

  def test_reload_and_duplicated_tab(self):
    c = self.page()
    first = c.session
    tab, load = c.eval('[sim.calls[0].tab_id, sim.calls[0].load_id]')
    c.eval('window.old = true; location.reload(); true')
    self.wait(c, '!window.old && !!window.sim?.calls.length', 10)
    again = c.eval('[sim.calls[0].tab_id, sim.calls[0].load_id]')
    self.assertEqual(again[0], tab)
    self.assertNotEqual(again[1], load)
    c.open_page(1200, 800)
    c.send('Page.addScriptToEvaluateOnNewDocument', {'source': STAND_IN + f'sessionStorage.setItem("lyra.screen.tab", "{tab}");'})
    c.navigate(self.base + '/')
    self.wait(c, '!!window.sim?.calls.length', 10)
    self.assertNotEqual(c.eval('sim.calls[0].tab_id'), tab)
    c.session = first
    self.assertEqual(c.eval('sessionStorage.getItem("lyra.screen.tab")'), tab)

  def test_commands_and_history(self):
    c = self.page()
    row = "[...document.querySelectorAll('#qs-dialog [role=option]')].map(e => e.textContent)"
    c.eval("openQuick?.() ?? q('#qs-open').click(); true")
    self.wait(c, 'q("#qs-dialog").open')
    c.eval("q('#qs-input').value = '/'; q('#qs-input').dispatchEvent(new InputEvent('input', {bubbles: true})); true")
    self.wait(c, row + '.some(t => t.includes("Control history"))')
    listed = ' '.join(c.eval(row))
    self.assertIn('Agent control', listed)
    self.assertNotIn('Full access', listed)
    c.eval("q('#qs-dialog').close(); true")
    now = time.time()
    rows = [('stop', 'ok', 'idle'), ('composer_edit', 'ok', ''), ('show', 'owner_writing', ''), ('point', 'ok', ''), ('look', 'ok', ''),
            ('attach', 'ok', ''), ('start', 'ok', '')]
    c.eval('sim.history = ' + json.dumps([dict(id=99 - i, session_ref='r1', principal_id=self.author.pid, event_kind=k, outcome=o, reason=r,
           conversation_id=None, created_at=now - 60 * i) for i, (k, o, r) in enumerate(rows)] + [dict(id=9, session_ref=None,
           principal_id=self.author.pid, event_kind='decline', outcome='ok', reason='', conversation_id=None, created_at=now - 900)]))
    c.eval('screenEvent("history")')
    self.wait(c, '!!q("#access-drawer .fa-session")')
    text = c.eval('q("#access-drawer").textContent')
    for part in ('Control history', 'You were away', '2 steps', '1 edit', 'Pointed at something', 'Tab loaded again', 'You were writing', 'Declined'):
      self.assertIn(part, text)
    self.assertNotIn('Full access settings', text)
    self.calm(c)

  # ---- Stop can be pressed in every view, and the capsule hides nothing else that can be ----
  def test_the_capsule_has_a_place_everywhere(self):
    deck = self.widget(title='Overlap of night one and night two across the whole cohort')
    # Small controls stay clear of it. Of a large one, such as a chat's title, at least half does.
    look = """(() => { const box = q('#screen-capsule'), r = box.getBoundingClientRect(), stop = q('.sc-stop').getBoundingClientRect();
      const hit = (x, y) => document.elementFromPoint(x, y), over = new Map(), [roof, floor] = innerWidth < 640 ? [59, innerHeight - 34] : [0, innerHeight];
      const seen = !!hit(stop.x + stop.width / 2, stop.y + stop.height / 2)?.closest('.sc-stop');
      box.style.visibility = 'hidden';
      for (let x = r.left + 1; x < r.right; x += 2) for (let y = r.top + 2; y < r.bottom - 1; y += 2) {
        const el = hit(x, y)?.closest('button, a, input, select');
        if (el) over.set(el, (over.get(el) || 0) + 4);
      }
      box.style.visibility = '';
      const under = [...over].filter(([el, hidden]) => { const b = el.getBoundingClientRect(), all = b.width * b.height;
        return hidden > all / 2 || (all < 2 * r.width * 36 && hidden > all / 20); }).map(([el]) => el.className || el.id || el.tagName);
      return [seen, r.left >= 0 && r.right <= innerWidth && r.top >= roof && r.bottom <= floor, under, box.dataset.size]; })()"""
    task = 'MOD.lazy.load("projects-ui").then(() => showTaskHistory(() => true, ...Object.values(findTaskWithProject(%d))))' % self.task
    views = [
      ('list', 'S.view.mobileChatView = "list"; renderTabs()', 'true', 'true'),
      ('chat', 'S.view.mobileChatView = "thread"; renderTabs()', 'true', 'true'),
      ('projects', 'setTab("projects")', 'currentTab() === "projects"', 'setTab("chats")'),
      ('calendar', 'openCalendar()', '!!q("dialog.calendar[open] .cal-seg")', 'LyraCalendar.reset()'),
      ('task', task, 'q("#task-history-dialog").open', 'q("#task-history-dialog").close()'),
      ('quick switcher', 'q("#qs-open").click()', 'q("#qs-dialog").open', 'q("#qs-dialog").close()'),
      ('settings', 'q("#host-dialog").showModal()', 'q("#host-dialog").open', 'q("#host-dialog").close()'),
      ('widget', f'ensureWidgets().then(ui => ui.openRuntime({deck}, {{convId: {self.cid}, expand: true, skipAnim: true}}))',
       '!!q(".lw-card.is-expanded")', 'widgetsUI.leaveFullView()'),
      ('chat again', 'setTab("chats")', 'threadVisible()', 'true'),
      # The empty half of a button is not free: the capsule would hide most of it.
      ('a full header', FULL_TOP % [150, 100, 100], 'full.open', 'full.remove()'),
    ]
    for mobile in (False, True):
      c = self.page(mobile)
      if mobile:                                                              # a phone with an island and a bar at the bottom
        c.send('Emulation.setDeviceMetricsOverride', dict(width=393, height=852, deviceScaleFactor=1, mobile=True))
        c.send('Emulation.setSafeAreaInsetsOverride', {'insets': {'top': 59, 'bottom': 34}})
      self.grant(c)
      for name, go, there, back in views:
        c.eval(f'void (() => {{ {go} }})()')
        self.wait(c, there)
        time.sleep(1.2)
        seen, inside, under, size = c.eval(look)
        self.assertEqual((mobile, name, seen, inside, under), (mobile, name, True, True, []), size)
        c.eval(f'void (() => {{ {back} }})()')
      self.calm(c)

  def test_the_details_on_a_phone(self):
    """They open on the side with room, and each button gives a finger 44 px."""
    c = self.page(True)
    c.send('Emulation.setDeviceMetricsOverride', dict(width=393, height=852, deviceScaleFactor=1, mobile=True))
    c.send('Emulation.setSafeAreaInsetsOverride', {'insets': {'top': 59, 'bottom': 34}})
    c.eval(f'sim.asks({self.author.pid}, "Walk through the journal")')
    boxes = '[q("#screen-details"), q("#screen-capsule")].map(e => { const r = e.getBoundingClientRect(); return [r.top, r.bottom]; })'
    for name, go, there, below in (
        ('chat', 'true', 'true', True),
        ('a row of icons', FULL_TOP % ([44] * 8), 'full.open', False)):         # the capsule goes to the bottom there
      c.eval(f'void (() => {{ {go} }})()')
      self.wait(c, there)
      time.sleep(1.2)
      c.eval('tap(".sc-who")')
      self.wait(c, '!!q("#screen-details .sc-yes")')
      (top, bottom), (roof, floor) = c.eval(boxes)
      self.assertEqual((name, top >= floor if below else bottom <= roof, top >= 59, bottom <= 852 - 34), (name, True, True, True))
      short = c.eval("""[...document.querySelectorAll('#screen-details button')].filter(b => { const r = b.getBoundingClientRect();
        const mine = (dx, dy) => document.elementFromPoint(r.left + r.width / 2 + dx, r.top + r.height / 2 + dy)?.closest('button') === b;
        return !(mine(0, -21) && mine(0, 21) && mine(-21, 0) && mine(21, 0)); }).map(b => b.textContent)""")
      self.assertEqual((name, short), (name, []))
      c.eval('q("#screen-details").hidePopover(); true')
      time.sleep(.3)
    # The keyboard takes the bottom of the screen: the capsule moves above it, and back.
    for shown, floor in (('style.setProperty("--app-h", "500px"); r.dataset.kb = "1"', 500), ('style.removeProperty("--app-h"); delete r.dataset.kb', 818)):
      c.eval('{ const r = document.documentElement; r.' + shown + '; dispatchEvent(new Event("lyra:kb")); } true')
      _, (top, bottom) = c.eval(boxes.replace('q("#screen-details")', 'q("#screen-capsule")'))
      self.assertEqual((floor - 10 < bottom <= floor, bottom - top), (True, 36))
    self.calm(c)

  def test_phone_chat_header_docking(self):
    """On a phone chat view (390x844 and 320x568), the capsule docks inline left of trailing controls with zero overlap or shift."""
    long_task = self.api(self.own, 'POST', f"projects/{self.project['id']}/tasks",
                         {'title': 'Refactor Lyra Control & Authorization', 'assignee_ids': [self.author.pid]})['task']
    task_cid = long_task['conversation_id']
    dm_cid = self.api(self.own, 'POST', 'messages', {'to': self.author.pid, 'body': 'Hello from DM'})['message']['conversation_id']
    deck = self.widget(title='Full view widget')
    measure = """(() => {
      const head = q('#conv-header'), box = q('#screen-capsule'), details = q('#screen-details');
      const titleEl = head.querySelector('.gs-mobile, .conv-who');
      const nameEl = head.querySelector('.who-name');
      const subEl = head.querySelector('.who-sub');
      const trails = [...head.querySelectorAll(':scope > :is(.conv-work-btn, .conv-mem-btn, .conv-widgets-btn, .conv-overflow-btn, .conv-search-btn)')]
        .filter(el => el.offsetWidth > 0);
      const hr = head.getBoundingClientRect(), tr = titleEl.getBoundingClientRect();
      const nr = nameEl?.getBoundingClientRect(), sr = subEl?.getBoundingClientRect();
      const br = box?.getBoundingClientRect(), fr = trails[0]?.getBoundingClientRect();
      const stop = box?.querySelector('.sc-stop'), stopR = stop?.getBoundingClientRect();
      const who = box?.querySelector('.sc-who'), whoR = who?.getBoundingClientRect();
      const dr = details?.matches(':popover-open') ? details.getBoundingClientRect() : null;
      const hit = r => r && document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
      return {
        headH: hr.height, headOverflow: head.scrollWidth > head.clientWidth + 1,
        pageOverflow: document.documentElement.scrollWidth > innerWidth,
        docked: !!box?.classList.contains('is-docked') && head.contains(box),
        state: box?.dataset.state || '', size: box?.dataset.size || '',
        titleRight: tr.right, nameRight: nr?.right ?? 0, subRight: sr?.right ?? 0,
        capLeft: br?.left ?? 0, capRight: br?.right ?? 0, capTop: br?.top ?? 0, capBottom: br?.bottom ?? 0,
        trailLeft: fr?.left ?? innerWidth,
        stopW: stopR?.width ?? 0, stopH: stopR?.height ?? 0,
        stopHit: !!hit(stopR)?.closest('.sc-stop'), whoHit: !!hit(whoR)?.closest('.sc-who'),
        details: dr ? { left: dr.left, right: dr.right, top: dr.top, bottom: dr.bottom } : null,
      };
    })()"""
    for width, height in ((390, 844), (320, 568)):
      c = self.page(True)
      c.send('Emulation.setDeviceMetricsOverride', dict(width=width, height=height, deviceScaleFactor=1, mobile=True))
      for conv_kind, cid in (('task', task_cid), ('dm', dm_cid)):
        c.eval(f'openConv({cid}, {{user: true}}); true')
        self.wait(c, f'S.conv?.id === {cid} && threadVisible() && q("#conv-header").offsetHeight > 0')
        before_h = c.eval('q("#conv-header").getBoundingClientRect().height')
        for state, trigger in (
            ('ask', f'sim.asks({self.author.pid}, "Walk through the chat")'),
            ('live', f'sim.grants({self.author.pid}, 30)')):
          c.eval(trigger)
          self.wait(c, f'q("#screen-capsule")?.dataset.state === "{state}" && q("#screen-capsule").classList.contains("is-docked")')
          # Re-rendering the thread header must keep the capsule seamlessly docked in place.
          c.eval('renderThreadHeader(); true')
          m = c.eval(measure)
          ctx = (width, height, conv_kind, state, m)
          self.assertTrue(m['docked'], ctx)
          self.assertLessEqual(abs(m['headH'] - before_h), 0.5, ctx)
          self.assertFalse(m['headOverflow'], ctx)
          self.assertFalse(m['pageOverflow'], ctx)
          self.assertLessEqual(m['titleRight'], m['capLeft'] + 0.5, ctx)
          self.assertLessEqual(m['nameRight'], m['capLeft'] + 0.5, ctx)
          self.assertLessEqual(m['subRight'], m['capLeft'] + 0.5, ctx)
          self.assertLessEqual(m['capRight'], m['trailLeft'] + 0.5, ctx)
          self.assertGreaterEqual(m['capLeft'], 0, ctx)
          self.assertLessEqual(m['capRight'], width, ctx)
          self.assertTrue(m['whoHit'], ctx)
          if state == 'live':
            self.assertGreaterEqual(m['stopW'], 24, ctx)
            self.assertGreaterEqual(m['stopH'], 24, ctx)
            self.assertTrue(m['stopHit'], ctx)
          # Tapped details card stays cleanly inside viewport with zero horizontal clipping.
          c.eval('tap("#screen-capsule .sc-who")')
          self.wait(c, '!!q("#screen-details")?.matches(":popover-open")')
          md = c.eval(measure)['details']
          self.assertIsNotNone(md, ctx)
          self.assertGreaterEqual(md['left'], 0, (ctx, md))
          self.assertLessEqual(md['right'], width, (ctx, md))
          self.assertGreaterEqual(md['top'], m['capBottom'], (ctx, md))
          self.assertLessEqual(md['bottom'], height, (ctx, md))
          c.eval('q("#screen-details").hidePopover(); true')
          time.sleep(.25)
        # Clear grant before checking the next conversation's baseline header height.
        c.eval('tap("#screen-capsule .sc-stop")')
        self.wait(c, '!q("#screen-capsule")')
      # Undocking regressions: chat list, modal dialog, expanded widget, and desktop (>= 641px) all float cleanly.
      c.eval(f'openConv({task_cid}, {{user: true}}); true')
      self.wait(c, f'S.conv?.id === {task_cid} && threadVisible()')
      self.grant(c)
      self.wait(c, 'q("#screen-capsule")?.classList.contains("is-docked")')
      for name, go, back in (
          ('list', 'S.view.mobileChatView = "list"; renderTabs()', 'S.view.mobileChatView = "thread"; renderTabs()'),
          ('dialog', 'q("#host-dialog").showModal()', 'q("#host-dialog").close()'),
          ('widget', f'ensureWidgets().then(ui => ui.openRuntime({deck}, {{convId: {self.cid}, expand: true, skipAnim: true}}))',
           'widgetsUI.leaveFullView()')):
        c.eval(f'void (() => {{ {go} }})()')
        self.wait(c, '!q("#screen-capsule").classList.contains("is-docked") && q("#screen-capsule").matches(":popover-open")')
        c.eval(f'void (() => {{ {back} }})()')
        self.wait(c, 'q("#screen-capsule").classList.contains("is-docked")')
      c.send('Emulation.setDeviceMetricsOverride', dict(width=1440, height=900, deviceScaleFactor=1, mobile=False))
      c.eval('dispatchEvent(new Event("resize")); true')
      self.wait(c, '!q("#screen-capsule").classList.contains("is-docked") && q("#screen-capsule").matches(":popover-open")')
      self.calm(c)

  def test_phone_chat_header_docking_edges(self):
    """Covers compact-keyboard safe-inset stability, More sheet Stop reachability, 44px disjoint touch targets, and 320px DM name/menu."""
    long_task = self.api(self.own, 'POST', f"projects/{self.project['id']}/tasks",
                         {'title': 'Refactor Lyra Control & Authorization', 'assignee_ids': [self.author.pid]})['task']
    task_cid = long_task['conversation_id']
    dm_cid = self.api(self.own, 'POST', 'messages', {'to': self.author.pid, 'body': 'Queued work item'})['message']['conversation_id']

    def touch_tap(c, x, y):
      c.send('Input.dispatchTouchEvent', dict(type='touchStart', touchPoints=[dict(x=x, y=y)]))
      time.sleep(.04)
      c.send('Input.dispatchTouchEvent', dict(type='touchEnd', touchPoints=[]))

    c = self.page(True)
    c.send('Emulation.setDeviceMetricsOverride', dict(width=390, height=844, deviceScaleFactor=1, mobile=True))
    c.send('Emulation.setSafeAreaInsetsOverride', {'insets': {'top': 59, 'bottom': 34}})
    c.eval(f'openConv({task_cid}, {{user: true}}); true')
    self.wait(c, f'S.conv?.id === {task_cid} && threadVisible()')
    self.grant(c)
    self.wait(c, 'q("#screen-capsule").classList.contains("is-docked")')

    # 1. P1: Compact keyboard + 59 px top safe inset must float stably with zero reparent loop and live rAF heartbeat.
    c.eval("""window._capInserts = 0;
      window._capObs = new MutationObserver(ms => {
        for (const m of ms) for (const n of m.addedNodes) if (n.id === 'screen-capsule') window._capInserts++;
      });
      _capObs.observe(document.documentElement, { childList: true, subtree: true });
      box().focus();
      Object.defineProperty(window.visualViewport, 'height', { value: 240, configurable: true });
      window.visualViewport.dispatchEvent(new Event('resize')); true""")
    self.wait(c, 'document.documentElement.dataset.kbFit === "compact" && !q("#screen-capsule").classList.contains("is-docked") && q("#screen-capsule").matches(":popover-open")')
    c.eval('window._capInserts = 0; true')
    heartbeat = c.eval('new Promise(res => requestAnimationFrame(() => requestAnimationFrame(() => setTimeout(() => res([window._capInserts, q("#screen-capsule").parentNode === document.body, q("#screen-capsule").getBoundingClientRect().top, q("#screen-capsule").getBoundingClientRect().bottom]), 250))))')
    self.assertEqual(heartbeat[:2], [0, True], heartbeat)
    self.assertGreaterEqual(heartbeat[2], 59, heartbeat)
    self.assertLessEqual(heartbeat[3], 240, heartbeat)
    c.eval("""_capObs.disconnect(); delete window.visualViewport.height;
      box().blur(); window.visualViewport.dispatchEvent(new Event('resize')); true""")
    self.wait(c, '!document.documentElement.dataset.kb && q("#screen-capsule").classList.contains("is-docked")')

    # 2. P2: Opening Task More sheet floats capsule above #conv-ov-scrim, re-docks on close/cancel, and settled More -> Stop taps always stop.
    mx, my = c.eval('(() => { const r = q("#conv-header .conv-overflow-btn").getBoundingClientRect(); return [r.left + r.width / 2, r.top + r.height / 2]; })()')
    touch_tap(c, mx, my)
    self.wait(c, '!!q("#conv-ov-scrim") && !q("#screen-capsule").classList.contains("is-docked") && q("#screen-capsule").matches(":popover-open")')
    stop_pt = c.eval("""(() => { const r = q('#screen-capsule .sc-stop').getBoundingClientRect();
      const hit = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
      return [r.left + r.width / 2, r.top + r.height / 2, !!hit?.closest('.sc-stop')]; })()""")
    self.assertTrue(stop_pt[2], stop_pt)
    c.eval('q("#conv-ov-scrim").click(); true')
    self.wait(c, '!q("#conv-ov-scrim") && q("#screen-capsule").classList.contains("is-docked")')
    # Cancelled touch on floating Stop (no click synthesized) still releases hold and re-docks cleanly.
    touch_tap(c, mx, my)
    self.wait(c, '!!q("#conv-ov-scrim") && !q("#screen-capsule").classList.contains("is-docked")')
    time.sleep(.19)
    sx, sy = c.eval('(() => { const r = q("#screen-capsule .sc-stop").getBoundingClientRect(); return [r.left + r.width / 2, r.top + r.height / 2]; })()')
    c.send('Input.dispatchTouchEvent', dict(type='touchStart', touchPoints=[dict(x=sx, y=sy)]))
    time.sleep(.04)
    c.send('Input.dispatchTouchEvent', dict(type='touchCancel', touchPoints=[]))
    self.wait(c, '!q("#conv-ov-scrim") && q("#screen-capsule").classList.contains("is-docked") && sim.session !== null')
    # Repeated settled More -> Stop touch taps (59px inset after keyboard restoration + 0px inset) must stop every time and never open details.
    for inset_top in (59, 0):
      c.send('Emulation.setSafeAreaInsetsOverride', {'insets': {'top': inset_top, 'bottom': 34 if inset_top else 0}})
      for _ in range(3):
        if c.eval('sim.session === null'):
          self.grant(c)
          self.wait(c, 'q("#screen-capsule").classList.contains("is-docked")')
        mx, my = c.eval('(() => { const r = q("#conv-header .conv-overflow-btn").getBoundingClientRect(); return [r.left + r.width / 2, r.top + r.height / 2]; })()')
        touch_tap(c, mx, my)
        self.wait(c, '!!q("#conv-ov-scrim") && !q("#screen-capsule").classList.contains("is-docked") && q("#screen-capsule").matches(":popover-open")')
        time.sleep(.19)
        before_stops = c.eval('sim.calls.filter(x => x.op === "stop").length')
        sx, sy = c.eval('(() => { const r = q("#screen-capsule .sc-stop").getBoundingClientRect(); return [r.left + r.width / 2, r.top + r.height / 2]; })()')
        touch_tap(c, sx, sy)
        self.wait(c, '!q("#screen-capsule") && sim.session === null')
        self.assertEqual(c.eval('sim.calls.filter(x => x.op === "stop").length'), before_stops + 1)
        self.assertFalse(c.eval('!!q("#screen-details")?.matches(":popover-open")'))
        c.eval('if (q("#conv-ov-scrim")) q("#conv-ov-scrim").click(); true')
        self.wait(c, '!q("#conv-ov-scrim")')
    c.send('Emulation.setSafeAreaInsetsOverride', {'insets': {'top': 59, 'bottom': 34}})

    # 3. P2: Disjoint 44x44 touch targets (>= 44px center spacing) — real touch taps at +/-19px never cross controls.
    # 3a. Live Task chat: avatar +19px opens details (keeps lease), Stop -19px stops lease.
    self.grant(c)
    self.wait(c, 'q("#screen-capsule").classList.contains("is-docked")')
    who_c, stop_c = c.eval("""['.sc-who', '.sc-stop'].map(s => { const r = q('#screen-capsule ' + s).getBoundingClientRect();
      return [r.left + r.width / 2, r.top + r.height / 2]; })""")
    self.assertGreaterEqual(stop_c[0] - who_c[0], 43.5, (who_c, stop_c))
    touch_tap(c, who_c[0] + 19, who_c[1])
    self.wait(c, '!!q("#screen-details")?.matches(":popover-open")')
    self.assertTrue(c.eval('sim.session !== null'))
    c.eval('q("#screen-details").hidePopover(); true')
    self.wait(c, '!q("#screen-details")?.matches(":popover-open")')
    time.sleep(.25)
    touch_tap(c, stop_c[0] - 19, stop_c[1])
    self.wait(c, '!q("#screen-capsule") && sim.session === null')

    # 3b. Ask capsule next to More (...): Ask +19px opens details, More -19px opens More sheet.
    c.eval(f'sim.asks({self.author.pid}, "Check spacing")')
    self.wait(c, 'q("#screen-capsule")?.dataset.state === "ask" && q("#screen-capsule").classList.contains("is-docked")')
    ask_c, more_c = c.eval("""['#screen-capsule .sc-who', '#conv-header .conv-overflow-btn'].map(s => {
      const r = q(s).getBoundingClientRect(); return [r.left + r.width / 2, r.top + r.height / 2]; })""")
    self.assertGreaterEqual(more_c[0] - ask_c[0], 43.5, (ask_c, more_c))
    touch_tap(c, ask_c[0] + 19, ask_c[1])
    self.wait(c, '!!q("#screen-details")?.matches(":popover-open") && !q("#conv-ov-scrim")')
    c.eval('q("#screen-details").hidePopover(); true')
    self.wait(c, '!q("#screen-details")?.matches(":popover-open")')
    time.sleep(.25)
    touch_tap(c, more_c[0] - 19, more_c[1])
    self.wait(c, '!!q("#conv-ov-scrim") && !q("#screen-details")?.matches(":popover-open")')
    c.eval('q("#conv-ov-scrim").click(); true')
    self.wait(c, '!q("#conv-ov-scrim")')

    # 4. P2: 320px DM with work badge + compact keyboard (230px) preserves visible name & working More -> Work path.
    c.send('Emulation.setDeviceMetricsOverride', dict(width=320, height=568, deviceScaleFactor=1, mobile=True))
    c.send('Emulation.setSafeAreaInsetsOverride', {'insets': {'top': 0, 'bottom': 0}})
    c.eval(f'openConv({dm_cid}, {{user: true}}); true')
    self.wait(c, f'S.conv?.id === {dm_cid} && threadVisible()')
    # Ensure agent shows a realistic multi-word display name and a waiting badge on .conv-work-btn.
    c.eval(f'const a = agentById({self.author.pid}); if (a) {{ a.display_name = "Iris Meridian"; a.waiting = 2; }} renderThreadHeader(); true')
    self.grant(c)
    self.wait(c, 'q("#screen-capsule").classList.contains("is-docked")')
    dm_normal = c.eval("""(() => {
      const head = q('#conv-header'), wn = head.querySelector('.who-name'), span = wn?.querySelector('span:first-child');
      const work = head.querySelector('.conv-work-btn'), pill = head.querySelector('.who-name .pill');
      return {
        whoNameW: wn ? wn.getBoundingClientRect().width : 0,
        nameW: span ? span.getBoundingClientRect().width : 0,
        workVisible: !!work?.offsetWidth, pillVisible: !!pill?.offsetWidth,
        headOv: head.scrollWidth > head.clientWidth + 1,
      };
    })()""")
    self.assertGreaterEqual(dm_normal['whoNameW'], 50, dm_normal)
    self.assertGreaterEqual(dm_normal['nameW'], 50, dm_normal)
    self.assertFalse(dm_normal['workVisible'], dm_normal)
    self.assertFalse(dm_normal['pillVisible'], dm_normal)
    self.assertFalse(dm_normal['headOv'], dm_normal)
    # Compact keyboard at 230px height (no safe inset): capsule stays docked and DM name stays readable.
    c.eval("""box().focus(); Object.defineProperty(window.visualViewport, 'height', { value: 230, configurable: true });
      window.visualViewport.dispatchEvent(new Event('resize')); true""")
    self.wait(c, 'document.documentElement.dataset.kbFit === "compact"')
    dm_kb = c.eval("""(() => {
      const head = q('#conv-header'), wn = head.querySelector('.who-name'), span = wn?.querySelector('span:first-child');
      return { docked: q('#screen-capsule').classList.contains('is-docked'),
        whoNameW: wn ? wn.getBoundingClientRect().width : 0,
        nameW: span ? span.getBoundingClientRect().width : 0,
        headOv: head.scrollWidth > head.clientWidth + 1 };
    })()""")
    self.assertTrue(dm_kb['docked'], dm_kb)
    self.assertGreaterEqual(dm_kb['whoNameW'], 50, dm_kb)
    self.assertGreaterEqual(dm_kb['nameW'], 50, dm_kb)
    self.assertFalse(dm_kb['headOv'], dm_kb)
    c.eval("""delete window.visualViewport.height; box().blur();
      window.visualViewport.dispatchEvent(new Event('resize')); true""")
    self.wait(c, '!document.documentElement.dataset.kb')
    # Open DM More (...) and verify Work & queue, Knowledge & diary, and Widgets are present and Work drawer opens.
    c.eval('tap("#conv-header .conv-overflow-btn")')
    self.wait(c, '!q("#conv-overflow-menu").hidden && !!q("#conv-overflow-menu [data-act=work-inspector]")')
    acts = c.eval('[...document.querySelectorAll("#conv-overflow-menu [role=menuitem]")].map(b => b.dataset.act)')
    self.assertEqual(acts, ['work-inspector', 'agent-memory', 'widgets'])
    c.eval('tap("#conv-overflow-menu [data-act=work-inspector]")')
    self.wait(c, '!!q("#work-drawer")?.open')
    c.eval('q("#work-drawer").close(); true')
    self.calm(c)

  def test_calendar_pointer_clears_header_and_auto_dismisses(self):
    """Opening Calendar via show keeps .screen-pointer off Today/date/errand-count text and auto-clears after 4 s."""
    today = time.strftime('%Y-%m-%d')
    for title in ('Bring prints', 'Mail samples'):
      self.api(self.own, 'POST', 'calendar/entries', dict(kind='errand', day_date=today, title=title, locked=False), 201)
    for mobile, theme, views in ((True, 'dark', ('3day', '7day', 'month', 'coming_up')), (False, 'light', ('3day', '7day', 'month', 'coming_up'))):
      with self.subTest(mobile=mobile, theme=theme):
        c = self.page(mobile, theme)
        self.grant(c)
        for view in views:
          res = self.run_(c, ['show', dict(kind='calendar', day=today, view=view)])
          self.assertEqual(res['status'], 'ok', res)
          self.wait(c, '!!q(".screen-pointer")')
          check = c.eval("""(view => {
            const p = q('.screen-pointer').getBoundingClientRect();
            const hits = r => !!r && r.width > 0 && r.height > 0 && p.left < r.right - .5 && p.right > r.left + .5 && p.top < r.bottom - .5 && p.bottom > r.top + .5;
            const textRect = el => { if (!el || !el.offsetWidth) return null; const rg = document.createRange(); rg.selectNodeContents(el); return rg.getBoundingClientRect(); };
            if (view === 'coming_up' || view === 'month') {
              const ph = view === 'coming_up' ? q('dialog.calendar .cal-co .cal-ph') : q('dialog.calendar .cal-mm')?.previousElementSibling;
              const btnHit = [...(ph?.querySelectorAll('button') || [])].some(b => b.offsetWidth && hits(b.getBoundingClientRect()));
              return { titleHit: hits(textRect(ph?.querySelector('h2'))), btnHit };
            }
            const head = q('dialog.calendar .cal-day.is-today > .cal-head');
            const er = head?.querySelector('.er');
            return {
              titleHit: hits(textRect(head?.querySelector('b'))),
              dtHit: hits(textRect(head?.querySelector('.dt'))),
              erHit: er?.offsetWidth ? hits(er.getBoundingClientRect()) : false,
              p: [p.left, p.top, p.right, p.bottom],
            };
          })""" + f"({json.dumps(view)})")
          self.assertFalse(check['titleHit'], (view, check))
          self.assertFalse(check.get('dtHit', False), (view, check))
          self.assertFalse(check.get('erHit', False), (view, check))
          self.assertFalse(check.get('btnHit', False), (view, check))
        # On the last show (point=false), .screen-pointer must auto-clear after the 4 s timeout while session stays live.
        self.wait(c, '!q(".screen-pointer")', timeout=7)
        self.assertTrue(c.eval('sim.session !== null && !!q("dialog.calendar[open]")'))
        self.calm(c)
