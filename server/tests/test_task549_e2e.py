"""Task #549: a real browser receives MCP requests and unnumbered stream frames."""
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import time
import unittest

import test_task548_e2e as drafts
from test_task548_drafts import DraftCase
import test_task549_screen as protocol


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 for Chrome')
class ScreenBrowser(DraftCase):
  page = drafts.DraftBrowser.page
  tool = protocol.ScreenTests.tool

  def setUp(self):
    super().setUp()
    self.api(self.own, 'POST', 'senate/senators', {'principal_id': self.author.pid})
    with self.app.db.tx() as c:
      name = ('River', 'Sage', 'Robin', 'Elio', 'Brook', 'Ash', 'Taylor')[(self.seq - 1) % 7]
      c.execute("UPDATE principals SET display_name=? WHERE id=?", (name, self.author.pid))
    self.api(self.author, 'POST', self.chat + '/messages', {'body': 'The field journal is ready to review.'})
    self.addCleanup(self.app.logout, next(iter(self.own.jar)).value)

  def wait(self, c, expr, timeout=6):
    try:
      c.wait_for(expr, timeout=timeout)
    except Exception:
      self.fail((expr, c.eval('[errs,typeof LyraScreen, S.role, S.conn.up, q("#screen-strip")?.outerHTML?.slice(0,450)]')))

  def start(self, c):
    self.wait(c, '!!window.LyraScreen')
    c.eval("""window.action = op => q('[data-screen="'+op+'"]')?.click(); true""")
    self.assertEqual(self.tool('ask'), {'status': 'pending'})
    self.wait(c, '!!q("[data-screen=allow]")')
    c.eval('action("allow")')
    self.assertIsNone(self.app.screen.active)
    time.sleep(.67)
    c.eval('action("allow")')
    self.wait(c, '!!q("[data-screen=stop]")')
    self.assertEqual(self.tool('ask'), {'status': 'allowed'})

  def show(self, **target):
    return self.tool('show', target=target)

  def shot(self, c, name):
    self.assertEqual(c.eval('errs'), [])
    self.assertTrue(c.eval('document.documentElement.scrollWidth <= innerWidth'))
    self.assertTrue(c.eval('q("#compose-send").getBoundingClientRect().bottom <= innerHeight + 1'))
    folder = os.environ.get('TASK549_SHOT_DIR')
    if folder:
      c.screenshot(str(Path(folder) / (name + '.png')))

  def test_01_look_and_end(self):
    c = self.page()
    self.start(c)
    report = self.tool('look')
    self.assertEqual(report['at'], 'chat', report)
    self.assertEqual(report['conversation_id'], self.cid)
    self.assertTrue(report['message_ids'])
    self.assertEqual(report['composer'], 'empty')
    c.eval('typeText("My personal edits")')
    self.assertEqual(self.tool('look'), dict(report, composer='in_use'))
    self.assertEqual(self.show(kind='chat', conversation_id=self.cid), {'status': 'busy'})
    c.eval('action("stop")')
    self.wait(c, '!q("#screen-strip")')
    self.assertEqual(self.tool('look')['status'], 'inactive')
    self.assertEqual(c.eval('errs'), [])

  def test_02_calendar_stop_and_stacked_shortcut(self):
    c = self.page()
    self.start(c)
    time.sleep(2.65)
    day = c.eval("new Date(Date.now()+86400000).toISOString().slice(0,10)")
    result = self.show(kind='calendar', day=day)
    self.assertEqual(result['status'], 'ok', (result, c.eval('errs')))
    self.wait(c, '!!q("dialog.calendar > #screen-strip:first-child")')
    self.assertEqual(self.tool('look')['at'], 'calendar')
    c.eval("""window.extra=h('dialog',{},h('input',{value:'private'}));document.body.append(extra);extra.showModal();true""")
    self.assertEqual(self.tool('look'), {'at': 'private'})
    self.assertTrue(c.eval("extra.firstElementChild===q('#screen-strip')"))
    c.eval('extra.close();true')
    self.wait(c, '!!q("dialog.calendar > #screen-strip")')
    self.assertTrue(c.eval("""(() => { const b=q('[data-screen=stop]'), r=b.getBoundingClientRect();
        return b.contains(document.elementFromPoint(r.x+r.width/2,r.y+r.height/2)); })()"""))
    c.eval('action("stop")')
    self.wait(c, '!q("#screen-strip")')
    self.assertTrue(c.eval('q("dialog.calendar").open'))
    c.eval('LyraCalendar.reset()')
    self.start(c)
    c.eval("""extra.showModal();document.dispatchEvent(new KeyboardEvent('keydown',{key:'Escape',bubbles:true}));true""")
    self.assertEqual(self.tool('ask'), {'status': 'allowed'})
    c.eval("""extra.dispatchEvent(new KeyboardEvent('keydown',{key:'>',code:'Period',ctrlKey:true,shiftKey:true,bubbles:true}));true""")
    self.wait(c, '!q("#screen-strip")')
    self.assertEqual(self.tool('look')['status'], 'inactive')
    self.assertEqual(c.eval('errs'), [])

  def test_03_draft_guard(self):
    c = self.page()
    self.start(c)
    self.propose(text='Morning observations')
    self.wait(c, 'box().value==="Morning observations"')
    self.assertTrue(c.eval("q('#compose-send').disabled && document.activeElement!==box()"))
    self.assertEqual(self.tool('look')['composer'], 'agent_draft')
    self.propose(text='Morning observations and notes', if_version=1)
    self.wait(c, 'box().value.endsWith("notes")')
    c.eval('hit("Undo")')
    self.assertEqual(c.eval('box().value'), 'Morning observations')
    self.assertIsNone(c.eval('sharedDrafts.mark()'))
    c.eval("""typeText("");box().dispatchEvent(new CompositionEvent("compositionstart",{bubbles:true}));true""")
    time.sleep(2.6)
    self.propose(text='Unplaced', if_version=2)
    self.wait(c, 'q(".draft-copy")?.textContent==="Unplaced"')
    self.assertEqual(c.eval('box().value'), '')
    c.eval('typeText("Keep this")')
    self.propose(text='Another offer', if_version=3)
    self.wait(c, 'q(".draft-copy")?.textContent==="Another offer"')
    self.assertEqual(c.eval('box().value'), 'Keep this')
    self.assertEqual(c.eval('errs'), [])

  def test_04_message_unread_filters_back(self):
    target = self.api(self.author, 'POST', 'messages', {'to': 'owner', 'body': 'Review the report.'})['message']
    cid = target['conversation_id']
    c = self.page()
    self.start(c)
    c.eval(f"""S.view.hiddenConvIds.push({cid}); S.view.convTab='group'; true""")
    time.sleep(2.7)
    result = self.show(kind='message', message_id=target['id'])
    self.assertEqual(result['status'], 'ok', (result, c.eval('errs')))
    self.assertEqual(result['page']['conversation_id'], cid)
    self.assertEqual(c.eval(f'[S.view.hiddenConvIds.includes({cid}), S.view.convTab,document.activeElement===box()]'),
                     [True, 'group', False])
    self.wait(c, '!!q("[data-screen=back]")')
    time.sleep(.3)
    self.assertFalse(self.app.db.one('SELECT 1 FROM conversation_reads WHERE principal_id IN '
                                    "(SELECT id FROM principals WHERE kind='owner') AND conversation_id=? "
                                    "AND last_read_message_id>=?", (cid, target['id'])))
    c.eval('action("back")')
    self.wait(c, f'S.msgsConvId==={self.cid} && !q("[data-screen=back]")')
    self.assertEqual(c.eval('errs'), [])

  def test_05_offline_and_slow_stop(self):
    c = self.page()
    self.start(c)
    c.eval("""window.fetch0=window.fetch;
      window.fetch=(url,...args)=>String(url).includes('/messages?') ?
        new Promise(resolve=>{window.unblock=()=>resolve(fetch0(url,...args))}) : fetch0(url,...args);true""")
    time.sleep(2.7)
    with ThreadPoolExecutor(1) as pool:
      future = pool.submit(self.show, kind='chat', conversation_id=self.cid)
      self.wait(c, 'typeof unblock==="function"', 3)
      c.eval('action("stop");unblock();window.fetch=fetch0;true')
      self.assertEqual(future.result(timeout=2), {'status': 'unknown'})
    self.assertFalse(c.eval('!!q("#screen-strip,.screen-pointer")'))
    self.start(c)
    c.eval("""window.fetch=(url,...args)=>String(url).includes('/screen') ?
        Promise.reject(new TypeError('offline')) : fetch0(url,...args);
        action("stop");true""")
    self.assertFalse(c.eval('!!q("#screen-strip")'))
    self.assertIsNotNone(self.app.screen.active)
    c.eval('window.fetch=fetch0;window.dispatchEvent(new Event("online"));true')
    time.sleep(.35)
    self.assertIsNone(self.app.screen.active)
    self.assertEqual(c.eval('errs'), [])

  def test_06_duplicate_lock_asleep_and_restart(self):
    c = self.page()
    self.start(c)
    first = c.session
    old = c.eval('sessionStorage.getItem("lyra.screen.tab")')
    c.open_page(1200, 800)
    c.send('Page.addScriptToEvaluateOnNewDocument', {'source': f"""
      sessionStorage.setItem("lyra.screen.tab","{old}");"""})
    c.navigate(self.base + '/')
    c.wait_for(f'!!window.LyraScreen && sessionStorage.getItem("lyra.screen.tab")!=="{old}"', timeout=10)
    self.assertFalse(c.eval('!!document.getElementById("screen-strip")'))
    c.session = first
    c.eval('Object.defineProperty(document,"hidden",{value:true,configurable:true}); true')
    self.assertEqual(self.tool('look'), {'status': 'asleep'})
    c.eval('delete document.hidden; true')
    self.assertEqual(self.tool('look')['at'], 'chat')
    self.app.screen = protocol.screen.Screen(self.app)
    c.eval('LyraScreen.event("connect")')
    self.wait(c, 'q("#screen-strip")?.textContent.includes("Ended, Lyra restarted")')
    c.eval('action("again")')
    self.wait(c, '!!q("[data-screen=stop]")')
    self.assertEqual(c.eval('errs'), [])

  def test_07_manual_header_and_no_locks(self):
    self.api(self.own, 'POST', 'messages', {'to': self.author.pid, 'body': 'Review together?'})
    cid = self.app.db.one("SELECT id FROM conversations WHERE kind='owner_agent' AND id IN "
                          "(SELECT conversation_id FROM conversation_members WHERE principal_id=?)",
                          (self.author.pid,))[0]
    c = self.page()
    c.eval(f'openConv({cid}, {{user:true}});true')
    self.wait(c, '!!q(".screen-trigger")')
    c.eval('q(".screen-trigger").click()')
    self.wait(c, '!!q(".screen-start[open] .lyra-select .select-trigger")')
    c.eval('q(".screen-start .primary").click()')
    self.wait(c, '!!q("[data-screen=stop]")')
    self.assertEqual(self.tool('ask'), {'status': 'allowed'})
    self.assertEqual(c.eval('errs'), [])
    c.send('Page.addScriptToEvaluateOnNewDocument', {'source': "Object.defineProperty(navigator,'locks',{value:undefined})"})
    c.navigate(self.base + '/')
    self.wait(c, '!!S.board && S.conn.up && !!window.LyraScreen')
    c.eval(f'openConv({self.cid}, {{user:true}});true')
    self.wait(c, f'S.msgsConvId==={self.cid}')
    self.propose(text='Plain proposal')
    self.wait(c, '!!q(".draft-copy")')
    self.assertEqual(c.eval('[box().value,!!q("#screen-strip"),errs]'), ['', False, []])

  def test_08_layout_and_viewports(self):
    import test_task547_standalone_safe_area_e2e as area
    with self.app.db.tx() as db:
      db.execute("UPDATE principals SET display_name='Iris' WHERE id=?", (self.author.pid,))
      db.execute("UPDATE projects SET name='Field journal' WHERE id=?", (self.project['id'],))
    for mobile in (False, True):
      for theme in ('light', 'dark'):
        c = self.page(mobile, theme)
        if not mobile:
          c.eval("q('.seg-btn[data-group=provider]').click()")
        self.start(c)
        self.assertEqual(c.eval('q("#screen-strip").offsetHeight'), 44 if mobile else 40)
        if mobile:
          self.assertEqual(c.eval('q("[data-screen=stop]").offsetHeight'), 44)
          self.assertEqual(c.eval('q("[data-screen=stop] span").offsetHeight'), 34)
          c.eval(area.STANDALONE)
          self.assertTrue(c.eval('q("#conv-header").getBoundingClientRect().top>=44'))
        self.propose(text=f'@{self.author.handle} Let’s compare the morning and evening readings.', **(
          {'if_version': self.current()['version']} if self.current() else {}))
        self.wait(c, 'box().value.includes("Let")')
        time.sleep(.85)
        self.shot(c, ('phone-' if mobile else 'desktop-') + theme)
        c.eval('action("stop")')
        self.wait(c, '!q("#screen-strip")')
        time.sleep(.18)
        c.close()

  def test_09_chained_navigation_and_locked_entry(self):
    day = time.strftime('%Y-%m-%d', time.localtime(time.time() + 86400))
    event = self.api(self.own, 'POST', 'calendar/entries', dict(day_date=day, title='Observations', locked=False,
                     start_minute=600, end_minute=660, timezone='UTC'), 201)['entry']
    task = self.api(self.own, 'POST', f"projects/{self.project['id']}/tasks",
                    {'title': 'Review', 'assignee_ids': [self.author.pid]})['task']
    c = self.page()
    self.start(c)
    time.sleep(2.65)
    self.assertEqual(self.show(kind='project', project_id=self.project['id'])['page'],
                     {'at': 'project', 'project_id': self.project['id']})
    self.clock.advance(2)
    time.sleep(2.65)
    self.assertEqual(self.show(kind='task', task_id=task['id'])['page'], {'at': 'task', 'task_id': task['id']})
    self.clock.advance(2)
    time.sleep(2.65)
    self.assertEqual(self.show(kind='calendar', day=day, entry_id=event['id']),
                     {'status': 'ok', 'page': {'at': 'calendar', 'day': day, 'entry_id': event['id']}})
    self.wait(c, '!!q(".cal-slip")')
    self.api(self.own, 'PATCH', 'calendar/entries/' + str(event['id']), {
      'locked': True, 'expected_version': event['version']})
    self.assertEqual(self.tool('look'), {'at': 'private'})
    c.eval('action("back")')
    self.wait(c, 'currentTab()==="chats" && !q("dialog[open]") && !q("[data-screen=back]")')
    self.assertEqual(c.eval('errs'), [])

  def test_10_widget_focus_and_back(self):
    mid = self.api(self.author, 'POST', self.chat + '/widgets', {
      'html': '<!doctype html><p>Notes</p>', 'mode': 'static', 'title': 'Notes',
      'summary': 'Notes', 'height_hint': 200}, 201)['message']['id']
    c = self.page()
    self.start(c)
    time.sleep(2.65)
    self.assertEqual(self.show(kind='widget', message_id=mid),
                     {'status': 'ok', 'page': {'at': 'widget', 'message_id': mid}})
    self.wait(c, '!!q(".lw-card.is-expanded iframe")')
    c.eval('q(".lw-card.is-expanded iframe").focus()')
    self.clock.advance(2)
    self.assertEqual(self.show(kind='project', project_id=self.project['id']), {'status': 'busy'})
    self.assertTrue(c.eval("""(() => { const b=q('[data-screen=back]'), r=b.getBoundingClientRect();
        return b.contains(document.elementFromPoint(r.x+r.width/2,r.y+r.height/2)); })()"""))
    c.eval('action("back")')
    self.wait(c, '!q(".lw-card.is-expanded")')
    self.assertEqual(c.eval('errs'), [])

  def test_11_last_two_minutes_and_confirmation_timeout(self):
    c = self.page()
    self.start(c)
    self.clock.advance(1710)
    c.eval('LyraScreen.event("connect")')
    self.wait(c, '!!q("[data-screen=extend]")')
    c.eval('action("extend")')
    self.wait(c, '!q("[data-screen=extend]") && !!q("[data-screen=stop]")')
    c.eval("""window.realNow=Date.now; Date.now=()=>realNow()+21000;true""")
    self.wait(c, '!!q("[data-screen=again]")')
    self.assertEqual(self.tool('look'), {'status': 'inactive'})
    self.assertEqual(c.eval('errs'), [])

  def test_12_numbered_stream_then_screen_pokes_reach_follower(self):
    c = self.page()
    self.wait(c, 'S.share?.isLeader() && S.es?.readyState===1')
    leader = c.session
    c.open_page(1200, 800)
    c.send('Page.addScriptToEvaluateOnNewDocument', {'source': """
      window.errs=[]; window.q=s=>document.querySelector(s);
      addEventListener('error', e=>errs.push(String(e.message)));
    """})
    c.navigate(self.base + '/')
    self.wait(c, '!!S.board && S.conn.up && S.share?.following && !!window.LyraScreen', 10)
    c.eval(f'openConv({self.cid}, {{user:true}}); true')
    self.wait(c, f'S.msgsConvId==={self.cid}')
    # Prime the leader's EventSource.lastEventId and the follower's matching cursor.
    c.eval("""window.pokes=[]; window.receive=LyraScreen.event;
      LyraScreen.event=(type,raw)=>{ pokes.push(type); return receive(type,raw); }; true""")
    self.api(self.author, 'POST', self.chat + '/messages', {'body': 'Numbered frame'})
    self.wait(c, 'q("#messages").textContent.includes("Numbered frame")')
    self.start(c)
    self.assertEqual(self.app.screen.active.tab, c.eval('sessionStorage.getItem("lyra.screen.tab")'))
    self.assertEqual(self.tool('look')['conversation_id'], self.cid)
    self.wait(c, '["screen_ask","screen_session","screen_cmd"].every(t=>pokes.includes(t))')
    self.assertTrue(c.eval('S.share.following && !S.es && !errs.length'))
    c.session = leader
    self.wait(c, '!q("#screen-strip") && S.share.isLeader()')
    self.assertEqual(c.eval('errs'), [])

  def test_13_session_changes_during_button_press(self):
    c = self.page()
    self.start(c)
    self.clock.advance(1710)
    c.eval('LyraScreen.event("connect")')
    self.wait(c, '!!q("[data-screen=extend]")')
    c.eval("""window.press = op => {
      window.held = q('[data-screen="'+op+'"]');
      held.dispatchEvent(new PointerEvent('pointerdown',{bubbles:true,pointerId:7}));
    };
    window.release = () => {
      held.dispatchEvent(new PointerEvent('pointerup',{bubbles:true,pointerId:7}));
      held.click();
    };
    press("extend")""")
    self.app.screen = protocol.screen.Screen(self.app)
    c.eval('LyraScreen.event("connect")')
    self.assertTrue(c.eval('held.isConnected'))
    c.eval('release()')
    self.wait(c, '!!q("[data-screen=again]")')
    c.eval('press("again")')
    self.assertEqual(self.tool('ask'), {'status': 'pending'})
    c.eval('LyraScreen.event("connect")')
    self.assertTrue(c.eval('held.isConnected'))
    c.eval('release()')
    self.wait(c, '!!q("[data-screen=decline]")')
    self.assertEqual(c.eval('errs'), [])
    time.sleep(.68)
    c.eval('action("decline")')
    self.wait(c, '!q("#screen-strip")')

  def test_14_narrow_strip(self):
    with self.app.db.tx() as db:
      db.execute("UPDATE principals SET display_name=? WHERE id=?", ('Field research team ' * 3, self.author.pid))
    c = self.page()
    c.send('Emulation.setDeviceMetricsOverride', dict(width=700, height=800, deviceScaleFactor=1, mobile=False))
    self.assertEqual(self.tool('ask'), {'status': 'pending'})
    self.wait(c, '!!q("[data-screen=allow]")')
    self.assertTrue(c.eval("""q('#screen-strip strong').getBoundingClientRect().right <=
      q('#screen-strip .screen-actions').getBoundingClientRect().left"""))
    time.sleep(.68)
    c.eval('q("[data-screen=allow]").click()')
    self.wait(c, '!!q("[data-screen=stop]")')
    self.assertEqual(c.eval("""['#screen-strip','[data-screen=stop]'].map(s=>{
      const r=q(s).getBoundingClientRect(); return [r.top,r.height];
    })"""), [[0, 40], [0, 40]])

  def test_15_single_safe_area_widget_and_history(self):
    import test_task547_standalone_safe_area_e2e as area
    task = self.api(self.own, 'POST', f"projects/{self.project['id']}/tasks",
                    dict(title='Review', assignee_ids=[self.author.pid]))['task']
    mid = self.api(self.author, 'POST', self.chat + '/widgets', {
      'html': '<p>Journal</p>', 'mode': 'static', 'title': 'Journal', 'summary': 'Notes'}, 201)['message']['id']
    c = self.page(True)
    c.send('Emulation.setSafeAreaInsetsOverride', {'insets': {'top': 59, 'bottom': 34}})
    c.eval(area.STANDALONE)
    self.start(c)
    time.sleep(2.65)
    self.assertEqual(self.show(kind='task', task_id=task['id'])['status'], 'ok')
    self.wait(c, '!!q("#task-history-dialog > #screen-strip")')
    self.assertTrue(c.eval("""parseFloat(getComputedStyle(q('#task-history-dialog .sheet-form')).paddingTop)
      ===.75*parseFloat(getComputedStyle(document.documentElement).fontSize)"""))
    self.clock.advance(2)
    time.sleep(2.65)
    self.assertEqual(self.show(kind='widget', message_id=mid)['status'], 'ok')
    self.wait(c, '!!q(".lw-card.is-expanded .lw-head.has-phone-menu")')
    self.assertEqual(c.eval("""(() => {
      const w=q('.lw-card.is-expanded'), h=getComputedStyle(w.querySelector('.lw-head'));
      return [w.getBoundingClientRect().top, q('#screen-strip').getBoundingClientRect().bottom,
              getComputedStyle(w,'::backdrop').backgroundColor,h.paddingTop,h.minHeight];
    })()"""), [103, 103, 'rgba(0, 0, 0, 0)', '1px', '46px'])
    self.assertEqual(c.eval("""(() => {
      const root=document.documentElement;
      root.dataset.kb='1'; root.style.setProperty('--app-top','17px');
      return q('.lw-card.is-expanded').getBoundingClientRect().top;
    })()"""), 61)
    self.assertEqual(c.eval('errs'), [])

  def test_16_phone_errand_and_lock(self):
    day = time.strftime('%Y-%m-%d', time.localtime(time.time() + 86400))
    item = self.api(self.own, 'POST', 'calendar/entries', dict(kind='errand', day_date=day,
                    title='Bring notes', locked=False, timezone='UTC'), 201)['entry']
    c = self.page(True)
    self.start(c)
    time.sleep(2.65)
    page = dict(at='calendar', day=day, entry_id=item['id'])
    self.assertEqual(self.show(kind='calendar', day=day, entry_id=item['id']), {'status': 'ok', 'page': page})
    self.wait(c, '!!q(".cal-panel .er1")')
    self.assertEqual(self.tool('look'), page)
    self.api(self.own, 'PATCH', 'calendar/entries/' + str(item['id']),
             dict(locked=True, expected_version=item['version']))
    self.assertEqual(self.tool('look'), {'at': 'private'})
    self.assertEqual(c.eval('errs'), [])

  def test_17_nested_part_opens_own_slip_and_inherits_lock(self):
    day = time.strftime('%Y-%m-%d', time.gmtime(time.time() + 86400))
    create = lambda **kw: self.api(self.own, 'POST', 'calendar/entries', dict(
      day_date=day, timezone='UTC', locked=False, **kw), 201)['entry']
    parent = create(title='Session', start_minute=600, end_minute=720)
    child = create(title='Reading', start_minute=610, end_minute=630, parent_id=parent['id'])
    c = self.page()
    c.send('Emulation.setTimezoneOverride', {'timezoneId': 'UTC'})
    self.start(c)
    time.sleep(2.65)
    page = dict(at='calendar', day=day, entry_id=child['id'])
    self.assertEqual(self.show(kind='calendar', day=day, entry_id=child['id']), {'status': 'ok', 'page': page})
    self.wait(c, 'q(".cal-slip")?.getAttribute("aria-label")==="Reading"')
    self.assertEqual(c.eval('q(".cal-b.sel")?.dataset.id'), str(parent['id']))
    self.assertEqual(self.tool('look'), page)
    self.api(self.own, 'PATCH', f"calendar/entries/{parent['id']}",
             dict(action='lock', expected_version=parent['version']))
    self.assertEqual(self.tool('look'), {'at': 'private'})
    self.wait(c, 'LyraCalendar.page()?.at==="private"')
    self.clock.advance(2)
    self.assertEqual(self.show(kind='calendar', day=day, entry_id=child['id']), {'status': 'unavailable'})
    self.assertEqual(c.eval('errs'), [])

  def test_18_phone_birthday_opens_occurrence_then_turns_private(self):
    day = time.strftime('%Y-%m-%d', time.localtime(time.time() + 86400))
    item = self.api(self.own, 'POST', 'calendar/entries', dict(kind='birthday', title='Birthday',
                    day_date='2000' + day[4:], locked=False), 201)['entry']
    c = self.page(True)
    self.start(c)
    time.sleep(2.65)
    page = dict(at='calendar', day=day, entry_id=item['id'])
    self.assertEqual(self.show(kind='calendar', day=day, entry_id=item['id']), {'status': 'ok', 'page': page})
    self.wait(c, '!!q(".cal-panel .cake") && q(".cal-slip")?.getAttribute("aria-label")==="Birthday"')
    self.assertEqual(self.tool('look'), page)
    self.api(self.own, 'PATCH', f"calendar/entries/{item['id']}",
             dict(action='lock', expected_version=item['version']))
    self.assertEqual(self.tool('look'), {'at': 'private'})
    self.wait(c, 'LyraCalendar.page()?.at==="private"')
    self.assertEqual(c.eval('errs'), [])
