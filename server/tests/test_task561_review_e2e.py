"""Task #561, Stage 1 review of the page half: what a grant must not do. Each of these failed on 049279f4."""
import json
import time
import unittest

import test_task548_e2e as drafts
import test_task561_header_e2e as header
import test_task561_page_e2e as page
from unittest import mock

FORM = '<!doctype html><title>Form</title><body style="margin:0"><input style="width:100%;height:60px"><p>Notes</p>'
CARD = '''Which day?

```lyra-questions
{"title": "Trip", "questions": [{"id": "d", "label": "Which day?", "type": "choice", "options": ["Monday", "Tuesday"]}], "can_answer": "owner"}
```'''
FAILS = """{ const send = window.fetch; window.failed = []; window.fetch = async (u, o) => {
  if (failed.length < 2 && /\\/api\\/v1\\/(bootstrap|board)/.test(String(u))) {
    failed.push(String(u));
    return new Response('{}', { status: 503, headers: { 'Content-Type': 'application/json' } });
  }
  return send(u, o); }; }"""
COVERED = """(() => { const box = q('#screen-capsule'), layer = [...document.querySelectorAll('dialog:modal')].at(-1) || document.body, out = [];
  for (const el of layer.querySelectorAll('button, a[href], input, select')) {
    const r = el.getBoundingClientRect(), points = [];
    if (box.contains(el) || r.width < 3 || r.bottom < 0 || r.top > 120) continue;
    for (let x = r.left + 1.5; x < r.right; x += 3) for (let y = r.top + 1.5; y < r.bottom; y += 3) points.push([x, y]);
    const over = points.map(p => box.contains(document.elementFromPoint(...p)));
    box.style.visibility = 'hidden';
    const mine = points.map(p => el.contains(document.elementFromPoint(...p)));
    box.style.visibility = '';
    const all = mine.filter(Boolean).length, lost = mine.filter((m, i) => m && over[i]).length;
    if (lost > all / 2) out.push((el.id || el.getAttribute('aria-label') || el.textContent).trim() + ' ' + Math.round(100 * lost / all) + '%');
  }
  return out; })()"""

# Safari can call the width of something new "auto" until its layout is asked for. With this Chrome answers like that, too.
SAFARI = """{ const known = new WeakSet(), style = window.getComputedStyle, wide = Object.getOwnPropertyDescriptor(HTMLElement.prototype, 'offsetWidth').get;
  Object.defineProperty(HTMLElement.prototype, 'offsetWidth', { configurable: true, get() { known.add(this); return wide.call(this); } });
  window.getComputedStyle = (el, part) => { const all = style.call(window, el, part);
    return known.has(el) ? all : new Proxy(all, { get: (_, k) => k === 'width' ? 'auto' : typeof all[k] === 'function' ? all[k].bind(all) : all[k] }); }; }"""


class Review(header.Header):
  def test_a_failed_start_still_takes_the_new_mode(self):
    """The page picks its mode before the board has arrived, and then keeps the old one: no capsule, no Stop."""
    plain = drafts.Chrome.navigate

    def navigate(chrome, url, **k):
      chrome.send('Page.addScriptToEvaluateOnNewDocument', {'source': page.STAND_IN + FAILS})
      return plain(chrome, url, **k)
    with mock.patch.object(drafts.Chrome, 'navigate', navigate):
      c = drafts.DraftBrowser.page(self, False, 'light')
    self.wait(c, 'failed.length === 2 && S.board?.settings.screen_live && !!window.LyraScreen')
    self.assertTrue(c.eval('!!LyraScreen.widgetInput'), 'the old mode is loaded')

  def test_a_decision_card_keeps_the_agent_out(self):
    """Plan v3, 2.3: decision cards suspend reading, marking and the draft, and the grant goes on."""
    card = self.api(self.author, 'POST', self.chat + '/messages', {'body': CARD})['message']['id']
    c = self.page()
    self.grant(c)
    self.wait(c, '!!q(".md-q [role=radio]")')
    c.eval('box().focus()')
    c.send('Input.insertText', {'text': 'Half a thought'})
    time.sleep(2.7)
    read = ['composer_read', dict(conversation_id=self.cid)]
    self.assertEqual(self.said(c, read), 'ok')
    self.press(c, '.md-q [role=radio]')
    time.sleep(2.7)
    self.assertTrue(c.eval('!!document.activeElement.closest(".md-q")'))
    here = dict(kind='message', conversation_id=self.cid, message_id=card)
    self.assertEqual({k: self.said(c, step) == 'ok' for k, step in (('draft', read), ('point', ['point', here]))},
                     {'draft': False, 'point': False})
    self.assertEqual(c.eval('q("#screen-capsule").dataset.state'), 'live')

  def test_text_typed_in_a_widget_is_not_lost(self):
    """Leading away from a chat removes the frames in it, with everything the Owner typed there."""
    form = self.widget(FORM, 'Form')
    dm = self.api(self.own, 'POST', 'messages', {'to': self.author.pid, 'body': 'Hello'})['message']['conversation_id']
    frame = f'.lw-card[data-widget-mid="{form}"] iframe'
    c = self.page()
    self.grant(c)
    self.wait(c, f"!!q('{frame}')")
    c.eval(f"q('{frame}').scrollIntoView({{block: 'center'}}); true")
    time.sleep(.6)
    self.press(c, frame, 100, 30)
    time.sleep(.3)
    c.send('Input.insertText', {'text': 'An hour of notes'})
    c.eval(f"window.typedIn = q('{frame}'); true")
    time.sleep(5.6)
    said = self.said(c, ['show', dict(kind='chat', conversation_id=dm)])
    self.assertTrue(said != 'ok' or c.eval('typedIn.isConnected'), 'the agent opened another chat and the text is gone')

  def test_stop_covers_no_control_on_a_phone(self):
    c = self.page(True)
    self.grant(c)
    task = 'MOD.lazy.load("projects-ui").then(() => showTaskHistory(() => true, ...Object.values(findTaskWithProject(%d))))' % self.task
    found = {}
    for name, go, there, back in (
        ('calendar', 'openCalendar()', '!!q("dialog.calendar[open] .cal-seg")', 'LyraCalendar.reset()'),
        ('task', task, 'q("#task-history-dialog").open', 'q("#task-history-dialog").close()')):
      c.eval(f'void (() => {{ {go} }})()')
      self.wait(c, there)
      for width in (360, 390, 430):
        c.send('Emulation.setDeviceMetricsOverride', dict(width=width, height=780, deviceScaleFactor=1, mobile=True))
        time.sleep(1.2)
        covered = c.eval(COVERED)
        if covered:
          found[f'{name} {width}'] = covered
      c.eval(f'void (() => {{ {back} }})()')
    self.assertEqual(found, {})

  def test_stop_leaves_the_buttons_of_a_form_free(self):
    """Its buttons stick to the bottom of what scrolls, so they never move out from under the capsule."""
    c = self.page(True)
    self.grant(c)
    found = {}
    for name, height in (('server', 740), ('server', 420), ('project', 420), ('task', 420)):      # 420: above a keyboard
      c.send('Emulation.setDeviceMetricsOverride', dict(width=390, height=height, deviceScaleFactor=1, mobile=True))
      c.eval(f'q("#{name}-dialog").showModal(); true')
      time.sleep(1.2)
      covered = c.eval(COVERED.replace('r.top > 120', 'false'))
      if covered:
        found[f'{name} {height}'] = covered
      c.eval(f'q("#{name}-dialog").close(); true')
    self.assertEqual(found, {})

  def test_no_credit_for_text_without_the_agents_edit(self):
    """The credit outlives a reload, and the draft it belongs to may be gone by then: sent or changed in another tab."""
    c = self.page()
    self.grant(c)
    c.eval('box().focus()')
    c.send('Input.insertText', {'text': 'Meet on Tuesday at ten'})
    time.sleep(2.7)
    rev = self.run_(c, ['composer_read', dict(conversation_id=self.cid)])['pages'][0]['rev']
    self.assertEqual(self.said(c, ['composer_edit', dict(conversation_id=self.cid, rev=rev, old_text='Tuesday', new_text='Wednesday')]), 'ok')
    time.sleep(.8)
    c.send('Page.addScriptToEvaluateOnNewDocument', {'source':
      'for (const k of Object.keys(localStorage)) if (k.includes("draft.conv:")) localStorage.removeItem(k);'})
    c.navigate(self.base + '/')
    self.wait(c, '!!S.board && S.conn.up && !!window.LyraScreen?.widgetInput && threadVisible()', 12)
    time.sleep(1)
    self.assertEqual(c.eval('box().value'), '')
    c.eval('box().focus()')
    c.send('Input.insertText', {'text': 'My own words only'})
    time.sleep(.3)
    self.assertIsNone(c.eval('sharedDrafts.live.credit()'))

  def test_the_header_lines_are_measured_in_safari_too(self):
    """Lines that counted as 0 px were drawn over the logo and out of the screen, and the capsule had to go over an app."""
    self.full(4, (header.METER, header.CLOCK), mobile=True)
    c = self.page(True)
    c.send('Page.addScriptToEvaluateOnNewDocument', {'source': SAFARI})
    c.navigate(self.base + '/')
    self.wait(c, '!!S.board && S.conn.up && !!window.LyraScreen?.widgetInput', 12)
    c.eval('S.view.mobileChatView = "list"; renderTabs(); true')
    self.wait(c, "!!q('#atrium-line > *')")
    time.sleep(.5)
    left, logo = c.eval("[Math.min(...[...document.querySelectorAll('#atrium-line > *')].map(e => e.getBoundingClientRect().left)), q('.topbar .brand').getBoundingClientRect().right]")
    self.assertGreaterEqual(left, logo)
    self.calm(c)

  def test_the_first_unread_number_moves_no_app_in_safari_either(self):
    """The bar keeps room beside Chats for two digits. Counted as 0 px, that room was missing as long as the page was open."""
    self.full(6, ())
    c = self.page()
    c.send('Page.addScriptToEvaluateOnNewDocument', {'source': SAFARI})
    c.navigate(self.base + '/')
    self.wait(c, '!!S.board && S.conn.up && !!window.LyraScreen?.widgetInput', 12)
    for width in range(960, 1002, 7):                                         # an app takes 42 px
      self.badges(c, '', '')
      self.size(c, width)
      apps = c.eval('document.querySelectorAll(".atrium-cell").length')
      self.badges(c, '48', '')
      self.still(c)
      self.assertEqual((width, c.eval('document.querySelectorAll(".atrium-cell").length')), (width, apps))
    self.assertGreater(apps, 0)
    self.calm(c)

  def test_the_times_end_where_the_buttons_below_end(self):
    """Also with wider letters, as some fonts on Linux have them."""
    c = self.page(True)
    for letters, style in (('own', 'true'), ('wider', header.WIDER)):
      c.eval(style)
      for width in (320, 360, 390):
        c.send('Emulation.setDeviceMetricsOverride', dict(width=width, height=640, deviceScaleFactor=1, mobile=True))
        c.eval(f'sim.asks({self.author.pid}, "Look"); true')
        self.wait(c, '!!q("#screen-capsule")')
        time.sleep(.3)
        c.eval('tap(".sc-who")')
        time.sleep(.3)
        times, below, wide = c.eval("""[...['.sc-times button:last-child', '.sc-yes'].map(s => q(s).getBoundingClientRect().right), q('.sc-body').scrollWidth - q('.sc-body').clientWidth]""")
        narrow = c.eval("Math.min(...[...document.querySelectorAll('.sc-times button')].map(b => Math.round(b.getBoundingClientRect().width)))")
        self.assertEqual((letters, width, round(times - below), wide, narrow >= 44), (letters, width, 0, 0, True))
        c.eval('q("#screen-details").hidePopover(); true')
        time.sleep(.3)


# Only those above: the inherited ones run in their own file.
for name in [n for n in dir(header.Header) if n.startswith('test_')]:
  setattr(Review, name, None)

if __name__ == '__main__':
  unittest.main()
