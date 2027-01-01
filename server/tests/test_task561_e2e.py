"""Task #561: one grant for one window. Real agent calls, the real server and a real page together."""
import json
import os
import time
import unittest
from concurrent.futures import ThreadPoolExecutor

import test_task548_e2e as drafts
import test_task549_screen as protocol
from lyra_server import screen
from test_task548_drafts import DraftCase

LIVE = 'q("#screen-capsule")?.dataset.state === "live"'
REST = 2.65


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 for Chrome')
class OneGrant(DraftCase):
  tool = protocol.ScreenTests.tool

  def setUp(self):
    super().setUp()
    self.api(self.own, 'POST', 'senate/senators', {'principal_id': self.author.pid})
    with self.app.db.tx() as c:
      c.execute("UPDATE principals SET display_name='Iris' WHERE id=?", (self.author.pid,))
    self.mid = self.api(self.author, 'POST', self.chat + '/messages', {'body': 'The field journal is ready.'})['message']['id']
    clock, self.app.now = self.app.now, time.time                               # a page lives in real time
    self.addCleanup(setattr, self.app, 'now', clock)
    self.switch(True)
    self.addCleanup(self.switch, False)
    self.addCleanup(self.app.logout, next(iter(self.own.jar)).value)

  def switch(self, on):
    self.app.settings.screen_control_v2 = on
    self.restart()

  def restart(self, c=None):
    """What a restarted server knows: only what the database holds. The page's stream breaks and comes back."""
    self.app.screen = screen.Screen(self.app)
    if c:
      c.eval('dropConnection(S.es); true')
      self.wait(c, 'S.es?.readyState === 1', 8)

  def page(self, mobile=False, theme='light', live=True):
    c = drafts.DraftBrowser.page(self, mobile, theme)
    c.send('Page.addScriptToEvaluateOnNewDocument', {'source': 'window.tap = s => q(s).click();'})
    c.eval('window.tap = s => q(s).click(); true')
    self.wait(c, '!!window.LyraScreen?.widgetInput' if live else '!!window.LyraScreen && !LyraScreen.widgetInput')
    return c

  def wait(self, c, expr, timeout=6):
    try:
      c.wait_for(expr, timeout=timeout)
    except Exception:
      self.fail((expr, c.eval('JSON.stringify([errs, typeof LyraScreen, S.conn.up, q("#screen-capsule")?.outerHTML?.slice(0,400)])')))

  def until(self, done, timeout=4):
    deadline = time.time() + timeout
    while not done():
      self.assertLess(time.time(), deadline, 'the server did not get there')
      time.sleep(.05)

  def allow(self, c, who=None, minutes=30):
    self.assertEqual(self.tool('ask', who, reason='Walk through the journal')['status'], 'pending')
    self.wait(c, 'q("#screen-capsule")?.classList.contains("is-asked")')
    time.sleep(.25)
    c.eval('tap(".sc-who")')
    self.wait(c, '!!q("#screen-details blockquote")')
    self.assertIn('Walk through the journal', c.eval('q("#screen-details blockquote").textContent'))
    c.eval(f'tap(".sc-times [data-value=\\"{minutes}\\"]")')
    time.sleep(.7)
    c.eval('tap(".sc-yes")')
    self.wait(c, LIVE)
    self.assertEqual(self.tool('ask', who)['status'], 'allowed')

  def reload(self, c):
    c.navigate(self.base + '/')
    self.wait(c, '!!S.board && S.conn.up && !!window.LyraScreen?.widgetInput', 12)

  def said(self, action, who=None, **args):
    """The reason a call has to wait for, or its result."""
    r = self.tool(action, who, **args)
    return r.get('blocked_reason') or r.get('status') or r.get('at')

  def looks(self):
    page = self.tool('look')
    self.assertIn('at', page, page)

  def show(self, **target):
    return self.said('run', op='go', target=target)

  def calm(self, c):
    self.assertEqual(c.eval('errs'), [])

  def test_01_ask_look_go_and_stop(self):
    before = self.tool('discover')
    self.assertEqual((before['state'], before['operations']['go']['blocked_reason'], before['operations']['go']['fix_step']),
                     ('inactive', 'inactive', 'ask'))
    c = self.page()
    self.allow(c, minutes=60)
    self.assertEqual(c.eval('q("#screen-capsule time").textContent'), '1h')
    time.sleep(REST)
    now = self.tool('discover')
    self.assertEqual(now['state'], 'active')
    closed = {k: v['blocked_reason'] for k, v in now['operations'].items() if not v['usable_now']}
    self.assertEqual(closed, {'composer_edit': 'read_required', 'widget_nav': 'view_not_found'})
    page = self.tool('look')
    self.assertEqual((page['at'], page['conversation_id'], self.mid in page['message_ids']), ('chat', self.cid, True))
    self.assertEqual(self.show(kind='project', project_id=self.project['id']), 'ok')
    self.assertEqual(c.eval('currentTab()'), 'projects')
    c.eval('tap(".sc-stop")')
    self.assertFalse(c.eval('!!q("#screen-capsule")'))
    self.until(lambda: self.app.screen.active is None)
    self.assertEqual(self.said('look'), 'inactive')
    # The agent can give it back as well.
    self.allow(c)
    self.assertEqual(self.said('stop'), 'stopped')
    self.wait(c, '!q("#screen-capsule")')
    self.calm(c)

  def test_02_every_guide_action(self):
    deck = self.api(self.author, 'POST', self.chat + '/widgets', {'html': '<!doctype html><title>Deck</title><p>Page one',
                    'mode': 'static', 'title': 'Deck', 'summary': 'Deck', 'height_hint': 200}, 201)['message']['id']
    task = self.api(self.own, 'POST', f"projects/{self.project['id']}/tasks",
                    {'title': 'Review', 'assignee_ids': [self.author.pid]})['task']['id']
    day = time.strftime('%Y-%m-%d', time.localtime(time.time() + 86400))
    entry = self.api(self.own, 'POST', 'calendar/entries', dict(day_date=day, title='Walk', locked=False, start_minute=600,
                     end_minute=660, timezone='UTC'), 201)['entry']['id']
    dm = self.api(self.own, 'POST', 'messages', {'to': self.author.pid, 'body': 'Hello'})['message']['conversation_id']
    c = self.page()
    self.allow(c)
    time.sleep(REST)
    for name, step, at in [
        ('message', dict(op='go', target=dict(kind='message', message_id=self.mid)), 'chat'),
        ('point', dict(op='point', target=dict(kind='message', message_id=self.mid)), 'chat'),
        ('project', dict(op='go', target=dict(kind='project', project_id=self.project['id'])), 'project'),
        ('task row', dict(op='go', target=dict(kind='task', task_id=task, view='details')), 'project'),
        ('task history', dict(op='go', target=dict(kind='task', task_id=task)), 'task'),
        ('calendar', dict(op='go', target=dict(kind='calendar', day=day, entry_id=entry)), 'calendar'),
        ('widget', dict(op='go', target=dict(kind='widget', message_id=deck)), 'widget'),
        ('other chat', dict(op='go', target=dict(kind='chat', conversation_id=dm)), 'chat'),
        ('switcher', dict(op='find', surface='quick_switcher', query='Field'), 'private'),
        ('first chat', dict(op='go', target=dict(kind='chat', conversation_id=self.cid)), 'chat'),
        ('chat search', dict(op='find', surface='chat_search', query='journal'), 'private')]:
      r = self.tool('run', **step)
      self.assertEqual((name, r['status'], r.get('page', {}).get('at')), (name, 'ok', at), r)
      self.assertTrue(c.eval(LIVE), name)
      time.sleep(1.05)                                                          # the server's own limit: one a second
    self.calm(c)

  def test_03_the_draft(self):
    c = self.page()
    self.allow(c)
    c.eval('box().focus()')
    c.send('Input.insertText', {'text': 'Meet on Tuesday at ten'})
    r = self.tool('composer_read')
    self.assertEqual((r['blocked_reason'], r['clears']), ('owner_active', 'wait'))
    time.sleep(REST)
    self.assertEqual(self.said('run', op='go', target=dict(kind='project', project_id=self.project['id'])), 'owner_writing')
    r = self.tool('composer_read')
    self.assertEqual((r['status'], r['text']), ('ok', 'Meet on Tuesday at ten'), r)
    edit = dict(conversation_id=self.cid, rev=r['rev'], old_text='Tuesday', new_text='Wednesday')
    self.assertEqual(self.said('composer_edit', **edit), 'ok')
    self.assertEqual(c.eval('box().value'), 'Meet on Wednesday at ten')
    self.assertEqual(self.said('composer_edit', **edit), 'read_required')
    self.wait(c, '!!q(".fa-undo")')                                            # the agent can hear of it before the page does
    c.eval('tap(".fa-undo")')
    self.wait(c, 'box().value === "Meet on Tuesday at ten"')
    r = self.tool('composer_read')
    self.assertEqual(r['text'], 'Meet on Tuesday at ten', r)
    # Text that changed after the reading is never overwritten.
    c.send('Input.insertText', {'text': '!'})
    time.sleep(REST)
    self.assertEqual(self.said('composer_edit', **dict(edit, rev=r['rev'])), 'target_changed')
    self.assertEqual(c.eval('box().value'), 'Meet on Tuesday at ten!')
    # Only the chat that is open counts.
    dm = self.api(self.own, 'POST', 'messages', {'to': self.author.pid, 'body': 'Hello'})['message']['conversation_id']
    r = self.tool('composer_read', conversation_id=dm)
    self.assertEqual((r['blocked_reason'], r['clears'], r['fix_step']), ('chat_not_open', 'agent', 'go'))
    self.assertEqual(self.tool('composer_read', conversation_id=self.cid)['status'], 'ok')
    c.eval('typeText(""); true')
    self.calm(c)

  def test_10_an_edited_draft_and_its_credit_outlive_a_reload(self):
    c = self.page()
    self.allow(c)
    c.eval('box().focus()')
    c.send('Input.insertText', {'text': 'Meet on Tuesday at ten'})
    time.sleep(REST)
    r = self.tool('composer_read')
    self.assertEqual(self.said('composer_edit', conversation_id=self.cid, rev=r['rev'], old_text='Tuesday', new_text='Wednesday'), 'ok')
    self.wait(c, '!!q(".fa-undo")')
    c.send('Input.insertText', {'text': ', please'})
    self.reload(c)
    c.eval(f'openConv({self.cid}, {{user: true}}); true')
    self.wait(c, 'box()?.value === "Meet on Wednesday at ten, please"')
    self.wait(c, 'q(".fa-change ins")?.textContent === "Wednesday"')
    self.assertEqual(c.eval('sessionStorage.getItem("lyra.screen.edits")'), None)
    c.eval('q("#compose-send").click(); true')
    self.wait(c, 'box().value === "" && !q(".fa-change ins")')
    sent, = [m for m in self.api(self.own, 'GET', self.chat + '/messages')['messages'] if m['body'].startswith('Meet on')]
    self.assertEqual((sent['body'], sent['draft_attribution']['kind']), ('Meet on Wednesday at ten, please', 'drafted_with'))
    self.calm(c)

  def test_04_reload_and_restart(self):
    c = self.page()
    self.allow(c)
    time.sleep(REST)
    self.assertEqual(self.said('look'), 'chat')
    ref, epoch = self.app.screen.active.id, self.app.screen.active.lease.epoch
    self.reload(c)
    self.wait(c, LIVE)
    r = self.tool('run', op='go', target=dict(kind='project', project_id=self.project['id']))
    self.assertEqual((r['blocked_reason'], r['clears'], r['fix_step']), ('must_reobserve', 'agent', 'look'))
    self.looks()
    time.sleep(REST)
    self.assertEqual(self.show(kind='project', project_id=self.project['id']), 'ok')
    self.assertEqual((self.app.screen.active.id, self.app.screen.active.lease.epoch), (ref, epoch + 1))
    # A step under way when the page goes is over, and nothing of it happens in the next page.
    time.sleep(1.05)
    with ThreadPoolExecutor(1) as pool:
      c.eval('document.addEventListener("visibilitychange", e => e.stopImmediatePropagation(), true); LyraScreen.event = () => {}; true')
      late = pool.submit(self.tool, 'run', op='go', target=dict(kind='chat', conversation_id=self.cid))
      time.sleep(.5)
      self.reload(c)
      self.assertEqual(late.result(20)['status'], 'unknown')
    self.wait(c, LIVE)
    self.looks()
    # The server restarts under the open page.
    self.restart()
    self.assertEqual(self.said('look'), 'reconnecting')
    self.restart(c)
    self.until(lambda: not self.app.screen.active.lease.restarting)
    self.assertTrue(c.eval(LIVE))
    self.assertEqual(self.show(kind='project', project_id=self.project['id']), 'must_reobserve')
    self.looks()
    time.sleep(REST)
    self.assertEqual(self.show(kind='chat', conversation_id=self.cid), 'ok')
    c.eval('tap(".sc-stop")')
    self.until(lambda: self.app.screen.active is None)
    self.restart()
    self.assertIsNone(self.app.screen.active)                                   # what was stopped stays stopped
    self.calm(c)

  def test_11_a_quick_restart_reaches_every_tab(self):
    """Tabs of one browser share a stream. Only the tab that holds it sees it break, and it comes back within seconds."""
    c = self.page()
    first = c.session
    self.wait(c, 'S.share?.isLeader()')
    c.open_page(1200, 800)
    c.send('Page.addScriptToEvaluateOnNewDocument', {'source': """window.errs = []; window.q = s => document.querySelector(s);
      window.box = () => q('#compose-body'); window.tap = s => q(s).click();"""})
    c.navigate(self.base + '/')
    self.wait(c, '!!S.board && S.share?.following && S.conn.up && !!window.LyraScreen?.widgetInput', 12)
    self.allow(c)
    self.looks()
    second = c.session
    c.session = first
    self.restart(c)
    c.session = second
    self.until(lambda: not self.app.screen.active.lease.restarting)
    self.assertTrue(c.eval('S.share.following && ' + LIVE))
    self.looks()
    self.calm(c)

  def test_12_a_hint_from_before_a_restart_places_nothing(self):
    c = self.page()
    self.allow(c)
    self.looks()
    time.sleep(REST)
    # The hint is here and its draft is not. The server restarts, and the draft comes back before the news of the grant.
    c.eval("""window.hints = 0; const event = LyraScreen.event, plain = window.fetch, pause = ms => new Promise(r => setTimeout(r, ms));
      LyraScreen.event = (type, raw) => { hints += /draft_id/.test(raw); return event(type, raw); };
      const gate = new Promise(r => { window.release = r; });
      window.fetch = async (url, o) => {
        const status = window.restarted && /\\/screen\\?/.test(url);
        if (status) release();
        const r = await plain(url, o);
        await (/\\/draft$/.test(url) ? gate : status && pause(400));
        return r;
      }; true""")
    old = self.propose(text=f'@{self.author.handle} Written before the restart.')
    self.wait(c, 'hints > 0')
    c.eval('window.restarted = true')
    self.restart(c)
    self.until(lambda: not self.app.screen.active.lease.restarting)
    time.sleep(1.2)
    self.assertEqual(c.eval('box().value'), '')
    self.assertTrue(c.eval(LIVE))
    c.eval('window.restarted = false; true')
    self.looks()
    time.sleep(REST)
    text = f'@{self.author.handle} Written after a new look.'
    self.propose(text=text, if_version=old['version'])
    self.wait(c, f'box().value === {json.dumps(text)}', 8)
    self.calm(c)

  def test_05_two_tabs(self):
    c = self.page()
    self.allow(c)
    first, tab = c.session, c.eval('sessionStorage.getItem("lyra.screen.tab")')
    c.open_page(1200, 800)
    # A duplicated tab brings a copy of the first one's storage with it.
    c.send('Page.addScriptToEvaluateOnNewDocument', {'source': f"""window.errs = []; window.q = s => document.querySelector(s);
      window.tap = s => q(s).click(); if (!sessionStorage.getItem('copied')) {{ sessionStorage.setItem('copied', 1);
      sessionStorage.setItem('lyra.screen.tab', '{tab}'); }}"""})
    c.navigate(self.base + '/')
    self.wait(c, 'q("#screen-capsule")?.dataset.state === "elsewhere"', 12)
    self.assertNotEqual(c.eval('sessionStorage.getItem("lyra.screen.tab")'), tab)
    self.assertEqual(self.app.screen.active.tab, tab)
    self.assertEqual(self.app.screen.active.lease.epoch, 1)                     # the first tab lost nothing
    c.eval('tap(".sc-stop")')
    self.assertFalse(c.eval('!!q("#screen-capsule")'))
    self.until(lambda: self.app.screen.active is None)
    c.session = first
    self.wait(c, '!q("#screen-capsule")')
    self.calm(c)

  def test_13_a_request_in_two_tabs(self):
    """Both show it. Allow in one ends it in the other, Decline ends it in both, and that agent waits for an hour."""
    c = self.page()
    first = c.session
    c.open_page(1200, 800)
    c.send('Page.addScriptToEvaluateOnNewDocument', {'source': 'window.errs = []; window.q = s => document.querySelector(s); window.tap = s => q(s).click();'})
    c.navigate(self.base + '/')
    self.wait(c, '!!window.LyraScreen?.widgetInput', 12)
    second = c.session
    ask = 'q("#screen-capsule")?.dataset.state === "ask"'
    self.assertEqual(self.tool('ask', reason='Walk through the journal')['status'], 'pending')
    for tab in (first, second):
      c.session = tab
      self.wait(c, ask)
      c.eval('tap(".sc-who")')
      self.wait(c, '!!q("#screen-details blockquote")')
    time.sleep(.7)
    c.eval('tap(".sc-yes")')
    self.wait(c, LIVE)
    c.session = first
    self.wait(c, 'q("#screen-capsule")?.dataset.state === "elsewhere" && q(".sc-yes").disabled && !q(".sc-ended").hidden')
    c.eval('q(".sc-yes").disabled = false; tap(".sc-yes")')                   # a press that was already on its way
    time.sleep(.4)
    self.assertEqual((self.app.screen.active.lease.epoch, self.tool('ask')['status']), (1, 'allowed'))
    c.eval('q("#screen-details").hidePopover(); tap(".sc-stop")')
    self.until(lambda: self.app.screen.active is None)
    self.assertEqual(self.tool('ask')['status'], 'pending')
    for tab in (second, first):
      c.session = tab
      self.wait(c, ask)
    time.sleep(.3)
    c.eval('tap(".sc-who")')
    c.eval('tap(".sc-no")')
    for tab in (first, second):
      c.session = tab
      self.wait(c, '!q("#screen-capsule")')
    self.assertEqual(self.tool('ask')['status'], 'declined')
    self.assertTrue(3590 < self.app.screen.cooldown[self.author.pid][1] - time.time() <= 3600)
    self.app.screen.cooldown[self.author.pid] = ('declined', time.time() - 1)  # an hour later
    self.assertEqual(self.tool('ask')['status'], 'pending')
    self.wait(c, ask)
    self.calm(c)

  def test_06_decline_and_hand_over(self):
    other = self.agent(self.own, f'noor{self.seq}')
    self.api(self.own, 'POST', 'senate/senators', {'principal_id': other.pid})
    c = self.page()
    self.assertEqual(self.said('ask', other), 'pending')
    self.wait(c, 'q("#screen-capsule")?.dataset.state === "ask"')
    c.eval('tap(".sc-who")')
    c.eval('tap(".sc-no")')
    self.until(lambda: self.app.screen.pending is None)
    self.wait(c, '!q("#screen-capsule")')
    r = self.tool('ask', other)
    self.assertEqual((r['status'], r['clears']), ('declined', 'wait'))
    self.app.screen.cooldown.clear()
    self.allow(c)
    self.allow(c, other)
    self.assertEqual(self.said('look'), 'inactive')
    self.assertEqual(self.said('look', other), 'private')                        # no member of this chat: the grant shows no more than usual
    self.calm(c)

  def test_07_a_proposed_draft_lands_in_the_empty_box(self):
    c = self.page()
    self.allow(c)
    self.looks()                                                              # who has not looked places nothing
    time.sleep(REST)
    # A hint meant for an earlier load of this page places nothing. The proposal waits to be accepted by hand.
    c.eval('''window.hints = 0; window.event_ = LyraScreen.event; LyraScreen.event = (type, raw) => event_(type,
      /draft_id/.test(raw) && ++hints ? raw.replace(/("grant_epoch": ?)(\\d+)/, (_, name, n) => name + (n - 1)) : raw); true''')
    old = self.propose(text=f'@{self.author.handle} Written for the page before this one.')
    self.wait(c, 'hints > 0')
    time.sleep(1.5)
    self.assertEqual(c.eval('box().value'), '')
    c.eval('LyraScreen.event = event_; true')
    text = f'@{self.author.handle} Please add the morning observations.'
    self.propose(text=text, if_version=old['version'])
    self.wait(c, f'box().value === {json.dumps(text)}', 8)
    self.assertTrue(c.eval(LIVE))
    c.eval('typeText(""); true')
    self.calm(c)

  def test_08_history_and_the_owners_own_start(self):
    other = self.agent(self.own, f'milo{self.seq}')
    self.api(self.own, 'POST', 'senate/senators', {'principal_id': other.pid})
    c = self.page()
    c.eval(f'openConv({self.cid}); screenEvent("manual"); true')
    two = [other.pid, self.author.pid]                                        # the roster keeps those of earlier tests
    self.wait(c, f'{two}.every(id => q(`.sc-agents [data-value="${{id}}"]`))')
    for pid in two:
      c.eval(f'tap(".sc-agents [data-value=\\"{pid}\\"]")')
      self.assertEqual(c.eval('q(".sc-agents [aria-checked=true]").dataset.value'), str(pid))
    time.sleep(.7)
    c.eval('tap(".sc-yes")')
    self.wait(c, LIVE)
    self.looks()
    time.sleep(REST)
    self.assertEqual(self.show(kind='project', project_id=self.project['id']), 'ok')
    self.reload(c)
    self.wait(c, LIVE)
    c.eval('screenEvent("history"); true')
    self.wait(c, 'document.querySelectorAll("#access-drawer .fa-event, #access-drawer li, #access-drawer .fa-row").length > 2')
    text = c.eval('q("#access-drawer").textContent')
    self.assertNotRegex(text, r'undefined|null|\battach\b|handover|must_reobserve|session_ref')
    self.assertIn('Iris', text)
    c.eval('tap(".sc-stop")')
    self.wait(c, '!q("#screen-capsule")')
    self.calm(c)

  def test_09_a_tab_from_before_the_switch(self):
    self.switch(False)
    c = self.page(live=False)
    self.switch(True)                                                           # a new release under an open tab
    self.restart(c)
    self.assertEqual(self.said('ask'), 'pending')
    self.wait(c, '!!q("[data-screen=allow]")')
    time.sleep(.7)
    c.eval('q("[data-screen=allow]").click(); true')
    self.wait(c, '!!q("[data-screen=stop]")')
    active = self.app.screen.active
    self.assertIsNone(active.lease)                                             # it can only grant what it could show
    self.assertLessEqual(active.until, self.app.now() + 901)
    self.assertEqual(self.said('look'), 'chat')
    self.assertEqual(self.said('composer_read'), 'limited')
    c.eval('q("[data-screen=stop]").click(); true')
    self.wait(c, '!q("#screen-strip")')
    self.reload(c)
    self.allow(c)
    self.calm(c)


if __name__ == '__main__':
  unittest.main()
