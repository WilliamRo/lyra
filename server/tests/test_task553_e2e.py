"""Guidance in a real tab. Only the Owner chooses a search result."""
import os
from pathlib import Path
import time
import unittest

import test_task549_e2e as guided
from test_task548_drafts import DraftCase


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 for Chrome')
class ScreenControls(DraftCase):
  page = guided.ScreenBrowser.page
  start = guided.ScreenBrowser.start
  tool = guided.ScreenBrowser.tool
  wait = guided.ScreenBrowser.wait

  def setUp(self):
    super().setUp()
    self.api(self.own, 'POST', 'senate/senators', {'principal_id': self.author.pid})
    with self.app.db.tx() as db:
      db.execute("UPDATE principals SET display_name='Robin' WHERE id=?", (self.author.pid,))
    self.mid = self.api(self.author, 'POST', self.chat + '/messages',
                        {'body': 'Compare the afternoon observations with the morning notes.'})['message']['id']
    self.addCleanup(self.app.logout, next(iter(self.own.jar)).value)

  def share(self, mobile=False, theme='light'):
    self.c = c = self.page(mobile, theme)
    self.start(c)
    time.sleep(2.65)
    return c

  def run_control(self, action, **args):
    self.clock.advance(2)
    result = self.tool(action, **args)
    if result.get('status') != 'ok':
      self.fail((action, args, result, self.c.eval("""[errs, currentTab(), S.conv?.id, document.activeElement.tagName,
        q('dialog[open]')?.className, q('#screen-strip')?.innerText, !!q('.comment-panel')]""")))
    self.assertEqual(self.c.eval('errs'), [])
    return result['page']

  def arrange(self, panel, state):
    return self.run_control('arrange', panel=panel, state=state)

  def go(self, kind, **fields):
    return self.run_control('show', target=dict(kind=kind, **fields))

  def shot(self, name):
    self.assertTrue(self.c.eval('document.documentElement.scrollWidth <= innerWidth'))
    folder = os.environ.get('TASK553_SHOT_DIR')
    if folder:
      time.sleep(.32)
      self.c.screenshot(str(Path(folder) / (name + '.png')))

  def calendar(self, phone, theme):
    day = time.strftime('%Y-%m-%d', time.localtime(time.time() + 86400))
    entry = self.api(self.own, 'POST', 'calendar/entries', dict(day_date=day, title='Field notes',
                     start_minute=600, end_minute=660, locked=False), 201)['entry']
    c = self.share(phone, theme)
    for view, n in [('day', 1), ('7day', 7), ('3day', 3)]:
      self.assertEqual(self.go('calendar', day=day, view=view)['at'], 'calendar')
      self.assertEqual(c.eval("Number(getComputedStyle(q('.cal-page')).getPropertyValue('--n'))"), n)
    for state in ['7day', '7day', '3day']:
      self.arrange('calendar_span', state)
      if phone:
        self.assertEqual(c.eval("q('.cal-page').dataset.view"), state[0])
    for view in ['month', 'coming_up']:
      self.assertEqual(self.go('calendar', day=day, view=view)['at'], 'calendar')
      self.assertTrue(c.eval("!!q('.cal-co')?.offsetWidth && !!q('.cal-mm')?.offsetWidth"))
    for state in ['closed', 'open', 'open', 'closed']:
      self.arrange('calendar_sidebar', state)
      self.assertEqual(c.eval("!!q('.cal-panel .cal-mm')"), phone and state == 'open')
    page = self.run_control('point', target=dict(kind='calendar', day=day, entry_id=entry['id']))
    self.assertEqual(page, dict(at='calendar', day=day, entry_id=entry['id']))
    self.wait(c, '!!q(".screen-point") && !!q(".cal-slip")')
    self.shot(('phone-' if phone else 'desktop-') + theme)
    self.api(self.own, 'PATCH', f"calendar/entries/{entry['id']}", {
      'locked': True, 'expected_version': entry['version']})
    self.assertEqual(self.tool('look'), {'at': 'private'})
    self.clock.advance(2)
    self.assertEqual(self.tool('point', target=dict(kind='calendar', day=day, entry_id=entry['id'])),
                     {'status': 'unavailable'})
    c.eval('action("back")')
    self.wait(c, '!q("dialog[open]") && !q(".screen-point")')

  def test_calendar_phone(self):
    self.calendar(True, 'dark')

  def test_calendar_desktop(self):
    self.calendar(False, 'light')

  def test_desktop_span_restored_by_arrange_and_stop(self):
    c = self.share()
    day = time.strftime('%Y-%m-%d')
    width = "Number(getComputedStyle(q('.cal-page')).getPropertyValue('--n'))"
    self.go('calendar', day=day, view='day')
    self.assertEqual(c.eval(width), 1)
    self.arrange('calendar_span', '3day')
    self.assertEqual(c.eval(width), 3)
    self.arrange('calendar_span', '7day')
    self.assertEqual(c.eval(width), 7)
    self.assertFalse(c.eval('!!q(".cal-page[data-guided]")'))
    self.go('calendar', day=day, view='3day')
    self.assertEqual(c.eval(width), 3)
    c.eval('action("stop")')
    self.wait(c, '!q("#screen-strip") && !!q("dialog.calendar[open]")')
    self.assertEqual(c.eval(width), 7)
    self.assertFalse(c.eval('!!q(".cal-page[data-guided]")'))

  def test_task_row_replaced_before_frame_and_during_point(self):
    task = self.api(self.own, 'POST', f"projects/{self.project['id']}/tasks",
                    dict(title='Check field notes', assignee_ids=[self.author.pid]))['task']
    c = self.share()
    # Force the same replacement as the deferred project details read before the next frame.
    c.eval("""MOD.lazy.load('projects-ui').then(() => {
      const reveal = revealTask;
      revealTask = (...args) => {
        reveal(...args);
        window.oldRow = q('.task[data-task-id]');
        queueMicrotask(() => paintProjects(false));
      };
    })""")
    self.go('task', task_id=task['id'], tab='details')
    self.assertTrue(c.eval('!!oldRow && !oldRow.isConnected && !!q("[data-screen=back]")'))
    self.run_control('point', target=dict(kind='task', task_id=task['id']))
    self.wait(c, '!!q(".task.screen-point") && !oldRow.isConnected')
    c.eval('window.firstRing = q(".task.screen-point"); paintProjects(false); true')
    self.wait(c, '!firstRing.isConnected && !!q(".task.screen-point")')
    self.wait(c, '!q(".screen-point") && !q(".screen-pointer")')
    c.eval('revealTask = () => { throw new Error("View unavailable"); }; true')
    self.clock.advance(2)
    self.assertEqual(self.tool('point', target=dict(kind='task', task_id=task['id'])), {'status': 'unavailable'})
    self.wait(c, '!q("[data-screen=back]") && !!q("[data-screen=stop]")')

  def test_floating_window_cannot_cover_strip(self):
    self.c = c = self.page()
    c.eval("""ensureComments().then(() => {
      const panel = LyraFloatShell.createFloat({title:'Notes',body:document.createElement('div')});
      panel.show({left:innerWidth, right:innerWidth, top:0, bottom:0});
    })""")
    self.wait(c, "q('.float-shell:popover-open')?.getBoundingClientRect().top === 0")
    self.start(c)
    self.wait(c, """q('.float-shell:popover-open').getBoundingClientRect().top >=
      q('#screen-strip').getBoundingClientRect().bottom""")
    x, y = c.eval("""(() => {const r = q('.float-shell header').getBoundingClientRect();
      return [r.left + 35, r.top + 16];})()""")
    for kind, ty in [('mousePressed', y), ('mouseMoved', 1), ('mouseReleased', 1)]:
      c.send('Input.dispatchMouseEvent', dict(type=kind, x=x, y=ty, button='left',
                                             buttons=0 if kind == 'mouseReleased' else 1, clickCount=1))
    self.assertTrue(c.eval("""(() => {
      const b=q('[data-screen=stop]'), r=b.getBoundingClientRect(), f=q('.float-shell').getBoundingClientRect();
      return f.top >= q('#screen-strip').getBoundingClientRect().bottom &&
        b.contains(document.elementFromPoint(r.x+r.width/2,r.y+r.height/2));
    })()"""))

  def navigation(self, phone, theme):
    task = self.api(self.own, 'POST', f"projects/{self.project['id']}/tasks",
                    dict(title='Review the field journal', assignee_ids=[self.author.pid]))['task']
    tid = self.api(self.own, 'POST', f'messages/{self.mid}/comments',
                   dict(quote_text='morning notes', body='Also check the afternoon.'))['thread']['id']
    c = self.share(phone, theme)
    for state in ['open', 'open', 'closed']:
      self.arrange('sidebar', state)
      self.assertEqual(c.eval('threadVisible()'), not phone or state == 'closed')
    self.assertEqual(self.go('comment_thread', comment_thread_id=tid, message_id=self.mid),
                     dict(at='comment_thread', message_id=self.mid, comment_thread_id=tid))
    if phone:
      self.wait(c, "Math.abs(q('dialog.float-shell[data-phone]').getBoundingClientRect().bottom-innerHeight) <= 1")
    for state in ['open', 'closed', 'closed', 'open', 'closed']:
      self.arrange('comment_panel', state)
      self.assertEqual(c.eval("!!q('.comment-panel')"), state == 'open')
    self.assertEqual(self.go('task', task_id=task['id'], tab='chat')['conversation_id'], task['conversation_id'])
    self.assertEqual(self.go('task', task_id=task['id'], tab='timeline')['task_id'], task['id'])
    self.assertEqual(self.go('task', task_id=task['id'], tab='details')['project_id'], self.project['id'])
    self.run_control('point', target=dict(kind='task', task_id=task['id']))
    self.wait(c, '!!q(".task.screen-point")')
    self.assertEqual(self.go('project', project_id=self.project['id'], view='chat')['conversation_id'], self.cid)
    self.run_control('point', target=dict(kind='message', message_id=self.mid))
    self.wait(c, '!!q(".msg .screen-point")')
    self.shot(('phone-' if phone else 'desktop-') + theme)
    for surface, field in [('chat_search', '#ts-input'), ('quick_switcher', '#qs-input')]:
      if surface == 'quick_switcher':
        time.sleep(2.65)
      page = self.run_control('find', surface=surface, query=' morning\n notes ')
      self.assertEqual(page, {'at': 'private'})
      self.assertEqual(c.eval(f'q("{field}").value'), 'morning notes')
      root = '#thread-search' if surface == 'chat_search' else '#qs-dialog'
      self.wait(c, f'!!q("{root} [role=option]")')
      self.assertIsNone(c.eval(f'''q('{root} [aria-selected=true]')'''))
      self.assertFalse(c.eval(f'''q('{field}').getAttribute("aria-activedescendant")'''))
      self.assertEqual(self.tool('look'), {'at': 'private'})
      self.assertEqual(c.eval('S.conv.id'), self.cid)
      c.eval(f"""q('{field}').dispatchEvent(new KeyboardEvent('keydown', {{key:'Enter',bubbles:true}}))""")
      self.assertEqual(self.tool('look'), {'at': 'private'})
      self.assertEqual(c.eval('S.conv.id'), self.cid)
      c.eval('action("back")')
      self.wait(c, '!S.ts.open && !q("#qs-dialog").open && !q("[data-screen=back]")')
      self.assertEqual(c.eval('S.conv.id'), self.cid)

  def test_navigation_desktop(self):
    self.navigation(False, 'dark')

  def test_navigation_phone(self):
    self.navigation(True, 'light')

  def work_and_widget(self, mobile):
    dm = self.api(self.own, 'POST', 'messages', {'to': self.author.pid, 'body': 'Review'})['message']
    mid = self.api(self.author, 'POST', self.chat + '/widgets', {
      'html': '<p>Notes</p>', 'mode': 'static', 'title': 'Notes', 'summary': 'Notes'}, 201)['message']['id']
    c = self.share(mobile)
    self.go('chat', conversation_id=dm['conversation_id'])
    for state in ['open', 'open', 'closed', 'closed']:
      self.arrange('work_drawer', state)
      self.assertEqual(c.eval('q("#work-drawer").open'), state == 'open')
    for state in ['open', 'expand', 'expand', 'open', 'close', 'close']:
      page = self.go('widget', message_id=mid, state=state)
      self.assertEqual(c.eval('!!q(".lw-card.is-staged")'), state != 'close')
      self.assertEqual(c.eval('!!q(".lw-card.is-expanded")'), state == 'expand' or mobile and state == 'open')
      if state != 'close':
        self.assertEqual(page, dict(at='widget', message_id=mid))
        self.assertTrue(c.eval('q(".lw-card.is-staged iframe").hasAttribute("sandbox")'))

  def test_work_and_widget_desktop(self):
    self.work_and_widget(False)

  def test_work_and_widget_phone(self):
    self.work_and_widget(True)

  def test_typing_and_focus(self):
    c = self.share()
    c.eval("""box().focus(); box().dispatchEvent(new CompositionEvent('compositionstart',{bubbles:true})); true""")
    target = dict(kind='message', message_id=self.mid)
    self.assertEqual(self.tool('point', target=target), {'status': 'busy'})
    c.eval("""box().dispatchEvent(new CompositionEvent('compositionend',{bubbles:true})); typeText("Untouched"); true""")
    self.clock.advance(2)
    self.assertEqual(self.tool('find', surface='chat_search', query='test'), {'status': 'busy'})
    time.sleep(2.65)
    self.assertNotIn('composer', self.run_control('point', target=target))
    self.assertTrue(c.eval('!!q(".screen-point") && document.activeElement === box()'))
    self.wait(c, '!q(".screen-point") && !q(".screen-pointer")')
    self.assertTrue(c.eval('box().value==="Untouched" && document.activeElement === box()'))
