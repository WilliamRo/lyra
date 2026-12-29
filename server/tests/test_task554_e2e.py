"""Task #554: the Owner's single writer tab exchanges real MCP commands."""
import os
from pathlib import Path
import time
import unittest

import test_task549_e2e as limited
from qa_board import png_bytes
from test_task548_drafts import DraftCase


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 for Chrome')
class FullAccessBrowser(DraftCase):
  page = limited.ScreenBrowser.page
  wait = limited.ScreenBrowser.wait
  tool = limited.ScreenBrowser.tool

  def setUp(self):
    super().setUp()
    self.api(self.own, 'POST', 'senate/senators', {'principal_id': self.author.pid})
    with self.app.db.tx() as c:
      c.execute("UPDATE principals SET display_name='Alpha' WHERE id=?", (self.author.pid,))
    self.api(self.author, 'POST', self.chat + '/messages', {'body': 'Can we review this week?'})
    self.addCleanup(self.app.logout, next(iter(self.own.jar)).value)
    self.addCleanup(self.api, self.own, 'POST', 'screen/eligibility',
                    {'agent_id': self.author.pid, 'full_access_allowed': False})

  def shot(self, c, name):
    self.assertEqual(c.eval('errs'), [])
    self.assertTrue(c.eval('document.documentElement.scrollWidth <= innerWidth'))
    if os.environ.get('TASK554_SHOT_DIR'):
      c.screenshot(str(Path(os.environ['TASK554_SHOT_DIR']) / (name + '.png')))

  def start(self, c, shot=None):
    self.wait(c, '!!window.LyraScreen')
    c.eval("""window.tap = s => q(s).click(); screenEvent('access'); true""")
    self.wait(c, '!!q("#access-drawer[open] [role=switch]")')
    self.assertTrue(c.eval('q("#access-drawer .primary").disabled'))
    c.eval(f'tap("#access-drawer [role=switch][data-id=\\"{self.author.pid}\\"]")')
    self.wait(c, '!!q("#access-drawer .primary:enabled")')
    if shot:
      self.shot(c, shot)
    c.eval('tap("#access-drawer .primary")')
    self.wait(c, '!!q("#screen-strip.full-strip") && !q(".fa-share").hidden')
    self.assertEqual(self.tool('composer_read')['status'], 'unarmed')
    self.assertEqual(c.eval('q(".fa-share button").getAttribute("aria-checked")'), 'false')
    c.eval('tap(".fa-share button")')
    self.wait(c, '!!q(".fa-armed") && !q(".fa-share button").disabled')

  def read(self, c, text='Can we meet on Friday?'):
    c.eval(f'typeText({text!r}); box().setSelectionRange(2, 4)')
    self.assertEqual(self.tool('composer_read')['status'], 'typing')
    time.sleep(2.65)
    r = self.tool('composer_read')
    self.assertEqual(r.get('status'), 'ok', r)
    self.assertEqual(r['text'], text)
    self.assertEqual(r['selection'], [2, 4])
    return r['rev']

  def edit(self, rev, old='Friday', new='Thursday'):
    return self.tool('composer_edit', conversation_id=self.cid, rev=rev, old_text=old, new_text=new)

  def test_access_roster_avatars(self):
    other = self.agent(self.own, f'comet{self.seq}')
    self.api(self.own, 'POST', 'senate/senators', {'principal_id': other.pid})
    url = self.api(self.own, 'POST', f'admin/principals/{self.author.pid}/avatar', png_bytes(64, 48))['url']
    self.api(self.own, 'PATCH', f'admin/principals/{other.pid}', {'avatar': {'icon': 'star', 'color': '#aa00ff'}})
    for pid, allow in [(other.pid, True), (other.pid, False), (self.author.pid, True)]:
      self.api(self.own, 'POST', 'screen/eligibility', {'agent_id': pid, 'full_access_allowed': allow})
    for mobile in (False, True):
      for theme in ('light', 'dark'):
        c = self.page(mobile, theme)
        self.wait(c, '!!window.LyraScreen')
        c.eval("""window.profile = id => q('#access-drawer .fa-person-row [data-agent-avatar-id="'+id+'"]');
          window.fitsRow = el => {
            const row = el.closest('.fa-person-row'), r = row.getBoundingClientRect();
            const mark = el.querySelector('.avatar-role.is-senator')?.getBoundingClientRect();
            return mark?.width > 0 && mark.top >= r.top && mark.bottom <= r.bottom &&
              mark.left >= el.closest('.fa-scroll').getBoundingClientRect().left && mark.right <= r.right &&
              el.offsetWidth === el.offsetHeight && row.scrollWidth <= row.clientWidth;
          };
          screenEvent('access'); true""")
        self.wait(c, '!!q("#access-drawer[open] .fa-senators .fa-person-row")')
        for view in ('settings', 'history'):
          if view == 'history':
            c.eval('q("#access-drawer .access-link").click()')
            self.wait(c, 'q("#access-title").textContent === "Access history" && !q(".fa-senators")')
          else:
            for pid, state in [(self.author.pid, 'true'), (other.pid, 'false')]:
              self.assertEqual(c.eval(f'profile({pid}).parentNode.querySelector("[role=switch]").ariaChecked'), state)
          self.wait(c, f"profile({self.author.pid})?.querySelector('img.avatar-img')?.naturalWidth > 0")
          self.assertTrue(c.eval(f"""(() => {{
            const photo = profile({self.author.pid}), icon = profile({other.pid}), img = photo.querySelector('img');
            return img.getAttribute('src') === {url!r} && getComputedStyle(img).objectFit === 'cover' &&
              icon.querySelector('.avatar-text').textContent === '★' && icon.style.backgroundColor === 'rgb(170, 0, 255)' &&
              fitsRow(photo) && fitsRow(icon);
          }})()"""))
          self.shot(c, f'{view}-{"phone" if mobile else "desktop"}-{theme}')
          if mobile:
            for width in (320, 390):
              c.send('Emulation.setDeviceMetricsOverride', dict(width=width, height=844, mobile=True, deviceScaleFactor=1))
              self.wait(c, f'innerWidth === {width}')
              self.assertTrue(c.eval(f'fitsRow(profile({self.author.pid})) && fitsRow(profile({other.pid}))'))
        c.close()

  def test_access_former_senator(self):
    former = self.agent(self.own, f'river{self.seq}')
    self.api(self.own, 'POST', 'senate/senators', {'principal_id': former.pid})
    self.api(self.own, 'PATCH', f'admin/principals/{former.pid}', {'avatar': 'moon'})
    self.api(self.own, 'POST', 'screen/eligibility', {'agent_id': former.pid, 'full_access_allowed': True})
    self.api(self.own, 'POST', f'admin/principals/{former.pid}/revoke', {})
    c = self.page()
    self.wait(c, '!!window.LyraScreen')
    c.eval("screenEvent('access'); true")
    self.wait(c, '!!q("#access-drawer .access-link")')
    face = f"""q('#access-drawer [data-agent-avatar-id="{former.pid}"]')"""
    self.assertFalse(c.eval(f'!!{face}'))
    c.eval('q("#access-drawer .access-link").click()')
    self.wait(c, f"{face}?.classList.contains('is-retired')")
    self.assertEqual(c.eval(f"{face}.querySelector('.avatar-text').textContent"), '☾')
    # A history entry can outlive even the roster record.
    c.eval(f'S.board.agents = S.board.agents.filter(a => a.id !== {former.pid}); true')
    c.eval('q("#access-drawer").dispatchEvent(new Event("accesschange"))')
    self.wait(c, f"{face}?.parentNode.querySelector('.fa-person b').textContent === 'Former senator'")
    self.assertEqual(c.eval('errs'), [])

  def test_access_pointer_uses_roster(self):
    c = self.page()
    self.start(c)
    mid = self.tool('look')['message_ids'][-1]
    # A profile change after activation must win over the session snapshot.
    self.api(self.own, 'PATCH', f'admin/principals/{self.author.pid}', {'avatar': 'star'})
    self.wait(c, f"agentById({self.author.pid}).avatar === 'star'")
    time.sleep(2.65)
    self.assertEqual(self.tool('point', target={'kind': 'message', 'message_id': mid})['status'], 'ok')
    self.wait(c, '!!q(".screen-pointer .avatar-role.is-senator")')
    self.assertEqual(c.eval('q(".screen-pointer .avatar-text").textContent'), '★')
    c.eval('tap(".fa-stop")')
    self.wait(c, '!q("#screen-strip")')

  def test_desktop_float_clears_full_strip(self):
    c = self.page()
    c.eval("""ensureComments().then(() => {
      window.panel = LyraFloatShell.createFloat({title:'Notes', body:document.createElement('div')});
      panel.show({left:innerWidth, right:innerWidth, top:0, bottom:0});
    })""")
    self.wait(c, "q('.float-shell:popover-open')?.getBoundingClientRect().top === 0")
    self.start(c)
    clear = """q('.float-shell:popover-open').getBoundingClientRect().top >=
      q('#screen-strip').getBoundingClientRect().bottom &&
      ['.fa-history','.fa-pause','.fa-stop'].every(s => {
        const b=q(s), r=b.getBoundingClientRect();
        return b.contains(document.elementFromPoint(r.x+r.width/2, r.y+r.height/2));
      })"""
    self.assertGreater(c.eval("q('#screen-strip').getBoundingClientRect().top"), 0)
    self.wait(c, clear)
    # Only the top bar changes height. The strip itself is still 49px tall.
    c.eval("q('.topbar').style.minHeight='90px'")
    self.wait(c, clear)
    x, y = c.eval("""(() => {const r=q('.float-shell header').getBoundingClientRect();
      return [r.left+35, r.top+16];})()""")
    for kind, ty in [('mousePressed', y), ('mouseMoved', 1), ('mouseReleased', 1)]:
      c.send('Input.dispatchMouseEvent', dict(type=kind, x=x, y=ty, button='left',
                                             buttons=0 if kind == 'mouseReleased' else 1, clickCount=1))
    self.assertTrue(c.eval(clear))
    c.click_in_place('.fa-stop')
    self.wait(c, """!q('#screen-strip') &&
      parseFloat(getComputedStyle(q('.float-shell')).getPropertyValue('--float-top')) === 0""")
    self.assertEqual(c.eval('errs'), [])

  def test_resume_blocked_in_protected_views(self):
    guest = self.guest('River')
    sender = self.api(guest, 'POST', self.chat + '/messages', {'body': 'Hi'})['message']['sender']
    dm = self.api(self.own, 'POST', 'messages', {'to': sender['id'], 'body': 'Hello'})['message']
    c = self.page(mobile=True, theme='dark')
    self.start(c)
    c.eval('tap(".fa-history")')
    self.wait(c, '!!q("#access-drawer .fa-resume") && !!q(".fa-session")')
    self.assertEqual(self.tool('composer_read')['status'], 'paused')
    c.eval("""window.request = window.fetch; window.resumes = 0;
      window.fetch = (url, opts) => {
        if (String(url).endsWith('/screen/resume')) resumes++;
        return request(url, opts);
      }; true""")
    c.click_in_place('.fa-resume')
    self.wait(c, """q('#access-drawer .toast-text')?.textContent.includes('resume')""")
    self.assertTrue(c.eval("""(() => {
      const t=q('#access-drawer .toast'), r=t.getBoundingClientRect();
      return t.contains(document.elementFromPoint(r.x+r.width/2, r.y+r.height/2));
    })()"""))
    self.assertEqual(c.eval('resumes'), 0)
    self.assertEqual(self.tool('composer_read')['status'], 'paused')
    c.eval('q("#access-drawer").close()')
    self.wait(c, '!!q("#main > #screen-strip .fa-resume")')
    c.eval("setTab('senate'); true")
    self.wait(c, "currentTab()==='senate'")
    c.click_in_place('.fa-resume')
    self.wait(c, """q('#toasts .toast-text')?.textContent.includes('private view')""")
    self.assertEqual(c.eval('resumes'), 0)
    c.eval("setTab('chats'); true")
    c.eval(f"openConv({dm['conversation_id']}, {{user:true}});true")
    self.wait(c, "threadVisible() && S.conv.kind==='human_dm'")
    c.click_in_place('.fa-resume')
    self.assertEqual(c.eval('resumes'), 0)
    c.eval(f"openConv({self.cid}, {{user:true}});true")
    self.wait(c, f"S.msgsConvId==={self.cid} && !!q('.fa-resume')")
    c.click_in_place('.fa-resume')
    self.wait(c, '!!q(".fa-pause")')
    self.assertEqual(c.eval('resumes'), 1)
    ref = self.app.screen.active.full.ref
    kinds = [r['event_kind'] for r in self.api(self.own, 'GET', 'screen/history')['events']
             if r['session_ref'] == ref]
    self.assertEqual((kinds.count('pause'), kinds.count('resume')), (1, 1))
    self.assertEqual(c.eval('errs'), [])

  def test_edit_stop_and_undo(self):
    c = self.page()
    self.start(c)
    rev = self.read(c)
    self.assertEqual(self.edit(rev)['status'], 'ok')
    self.wait(c, '!!q(".fa-undo")')
    self.assertTrue(c.eval('q("#compose-send").disabled'))
    self.assertEqual(c.eval('[box().value,box().selectionStart,box().selectionEnd]'), ['Can we meet on Thursday?', 2, 4])
    self.shot(c, 'desktop')
    c.eval('tap("[data-screen=stop]")')
    self.wait(c, '!q("#screen-strip") && !q(".fa-armed")')
    c.eval('typeText("Hello! " + box().value + " Thanks.");tap(".fa-undo")')
    self.assertEqual(c.eval('box().value'), 'Hello! Can we meet on Friday? Thanks.')
    c.eval(f'typeText("@{self.author.handle} " + box().value)')
    self.wait(c, '!q("#compose-send").disabled')
    c.eval('tap("#compose-send")')
    self.wait(c, 'box().value==="" && !S.sending')
    self.assertFalse(c.eval('!!q(".draft-credit")'))
    self.assertEqual(c.eval('errs'), [])

  def test_guest_edit_and_credit(self):
    self.guest('Guest')
    c = self.page(mobile=True, theme='dark')
    self.start(c, 'setup-dark')
    self.assertTrue(c.eval("""getComputedStyle(document.head).backgroundColor ===
      getComputedStyle(q('#screen-strip')).backgroundColor"""))
    self.assertTrue(c.eval('!!q(".fa-caution") && !q("#draft-guests").hidden'))
    rev = self.read(c)
    session_id = self.app.screen.active.id
    self.assertNotIn(session_id, c.eval('JSON.stringify([sessionStorage, localStorage])'))
    self.assertEqual(self.edit(rev, 'Friday', 'Thursday, @' + self.author.handle)['status'], 'ok')
    self.wait(c, '!!q(".fa-wakes")')
    self.assertIn('@' + self.author.handle, c.eval('q(".fa-wakes").textContent'))
    self.assertNotIn('Thursday', c.eval('JSON.stringify([sessionStorage, localStorage])'))
    c.eval("""box().dispatchEvent(new KeyboardEvent('keydown', {bubbles:true,key:'Enter',ctrlKey:true}));
      q('#composer').requestSubmit();true""")
    self.assertTrue(c.eval('!S.sending && !S.optimistic.length'))
    self.wait(c, '!q("#compose-send").disabled')
    self.shot(c, 'mobile-dark')
    c.eval('tap(".fa-history")')
    self.wait(c, '!!q("#access-drawer .fa-event")')
    self.assertNotIn('Thursday', c.eval('q("#access-drawer").textContent'))
    self.assertIn('1 edit', c.eval('q(".fa-counts").textContent'))
    self.shot(c, 'history-dark')
    self.wait(c, 'q(".fa-session").textContent.includes("Paused") && !q("#access-drawer[aria-busy]")')
    c.eval('tap("#access-drawer .fa-stop-session")')
    self.wait(c, '!q("#screen-strip") && !q("#access-drawer .fa-stop-session")')
    self.assertTrue(any(a['id'] == self.author.pid and a['full_access_allowed']
                        for a in self.api(self.own, 'GET', 'screen/access')['senators']))
    c.eval('q("#access-drawer").close();tap("#compose-send")')
    self.wait(c, '!!q(".draft-credit")')
    self.assertIn('drafted with', c.eval('q(".draft-credit").textContent'))
    self.assertFalse(c.eval('!!q(".fa-undo")'))
    self.assertEqual(c.eval('errs'), [])

  def test_ime_changed_and_leave(self):
    other = self.api(self.own, 'POST', 'projects', {'name':'Another project','member_ids':[self.author.pid]})['project']
    c = self.page()
    self.start(c)
    rev = self.read(c)
    c.eval("""box().dispatchEvent(new CompositionEvent('compositionstart'));true""")
    self.assertEqual(self.edit(rev)['status'], 'typing')
    c.eval("""box().dispatchEvent(new CompositionEvent('compositionend'));true""")
    rev = self.tool('composer_read')['rev']
    c.eval('box().value="Owner update";true')
    self.assertEqual(self.edit(rev)['status'], 'changed')
    self.assertEqual(c.eval('box().value'), 'Owner update')
    c.eval(f"openConv({other['conversation_id']}, {{user:true}});true")
    self.wait(c, f"S.msgsConvId==={other['conversation_id']} && !q('.fa-share').hidden")
    self.assertFalse(c.eval('!!q(".fa-armed")'))
    self.assertEqual(self.tool('composer_read')['status'], 'unarmed')
    c.eval('tap(".fa-share button")')
    self.wait(c, '!!q(".fa-armed")')
    c.eval("""window.privateView=h('dialog',{},h('input',{type:'password'})); document.body.append(privateView);
      privateView.showModal(); true""")
    self.wait(c, '!!q(".fa-resume") && !q(".fa-armed")')
    self.assertEqual(self.tool('composer_read')['status'], 'paused')
    c.eval('privateView.close();tap(".fa-resume")')
    self.wait(c, '!!q(".fa-pause")')
    self.assertEqual(self.tool('composer_read')['status'], 'unarmed')
    self.assertEqual(c.eval('errs'), [])

  def test_phone_review_and_private_pause(self):
    self.guest('Sky')
    c = self.page(mobile=True)
    self.start(c)
    c.eval("""box().focus();Object.defineProperty(visualViewport,'height',{configurable:true,value:380});
      visualViewport.dispatchEvent(new Event('resize'));true""")
    self.wait(c, 'KB.open')
    self.assertTrue(c.eval('q("#conv-header").offsetHeight===0 && q(".fa-return").offsetWidth>=44'))
    text = '@' + self.author.handle + '\n' + ('Morning notes\n' * 18) + 'Friday'
    rev = self.read(c, text)
    c.eval('box().scrollTop=0')
    self.assertEqual(self.edit(rev)['status'], 'ok')
    self.wait(c, 'q(".fa-hold").textContent.includes("Scroll")')
    self.assertTrue(c.eval('q("#compose-send").disabled && q("#compose-send").getBoundingClientRect().bottom<=380'))
    self.shot(c, 'keyboard')
    c.eval('q("#composer").requestSubmit();true')
    self.assertFalse(c.eval('S.sending||!!S.optimistic.length'))
    c.eval('box().scrollTop=box().scrollHeight')
    self.wait(c, '!q("#compose-send").disabled')
    c.eval("""Object.defineProperty(document,'hidden',{configurable:true,value:true});
      document.dispatchEvent(new Event('visibilitychange'));true""")
    self.wait(c, '!!q(".fa-resume") && !q(".fa-armed")')
    self.assertEqual(self.tool('composer_read')['status'], 'paused')
    c.eval("""delete document.hidden;document.dispatchEvent(new Event('visibilitychange'));true""")
    self.assertTrue(c.eval('!!q(".fa-resume") && !q(".fa-armed")'))
    c.eval("""document.dispatchEvent(new KeyboardEvent('keydown',{code:'Period',ctrlKey:true,shiftKey:true}))""")
    self.wait(c, '!q("#screen-strip") && !!q(".fa-undo")')
    self.assertEqual(c.eval('errs'), [])

  def test_tab_isolation_and_revoke(self):
    c = self.page()
    self.start(c)
    writer = c.session
    tab = c.eval('sessionStorage.getItem("lyra.screen.tab")')
    c.open_page(1200, 800)
    c.send('Page.addScriptToEvaluateOnNewDocument', {'source': f"""
      window.errs=[];window.q=s=>document.querySelector(s);
      sessionStorage.setItem('lyra.screen.tab', '{tab}');"""})
    c.navigate(self.base + '/')
    self.wait(c, '!!S.board && S.conn.up && !!window.LyraScreen', 12)
    c.eval('screenEvent("access");true')
    self.wait(c, '!!q("#access-drawer footer button")')
    self.assertNotEqual(c.eval('sessionStorage.getItem("lyra.screen.tab")'), tab)
    self.assertTrue(c.eval('!q("#screen-strip") && !q("#access-drawer .primary") && !q(".fa-armed")'))
    self.assertEqual(self.app.screen.active.tab, tab)
    c.eval('q("#access-drawer footer button").click()')
    self.wait(c, '!!q("#access-drawer [aria-label=\'Revoke access\']")')
    self.shot(c, 'history-other-tab')
    c.eval('q("#access-drawer footer button:last-child").click()')
    self.wait(c, '!q("#access-drawer footer button")')
    self.assertIsNone(self.app.screen.active)
    c.session = writer
    self.wait(c, '!q("#screen-strip") && !q(".fa-armed")')
    self.assertEqual(self.tool('composer_read')['status'], 'inactive')

  def test_reload_ends_session(self):
    c = self.page()
    self.start(c)
    c.eval('typeText("This tab only, no receipt");flushDraft()')
    self.assertNotIn('no receipt', c.eval('JSON.stringify([sessionStorage, localStorage])'))
    c.navigate(self.base + '/')
    self.wait(c, '!!S.board && S.conn.up && !!window.LyraScreen', 12)
    self.assertEqual(self.tool('composer_read')['status'], 'inactive')
    self.assertTrue(c.eval('!q(".fa-armed") && !q("#screen-strip")'))

  def test_multiple_edits_and_stale_receipt(self):
    c = self.page(theme='dark')
    self.start(c)
    rev = self.read(c, '@' + self.author.handle + ' Friday at noon')
    self.assertEqual(self.edit(rev)['status'], 'ok')
    self.wait(c, '!!q(".fa-undo")')
    self.assertEqual(self.edit(rev, 'noon', 'dawn')['status'], 'changed')
    rev = self.tool('composer_read')['rev']
    self.assertEqual(self.edit(rev, 'noon', 'dawn')['status'], 'ok')
    self.wait(c, 'q(".fa-diff ins").textContent==="dawn"')
    c.eval('tap(".fa-undo")')
    self.assertTrue(c.eval('box().value.endsWith("Thursday at noon") && q(".fa-diff ins").textContent==="Thursday"'))
    self.wait(c, '!q("#compose-send").disabled')
    self.shot(c, 'desktop-dark')
    self.app.screen.contributions.clear()
    c.eval('tap("#compose-send")')
    self.wait(c, '!S.sending && !S.optimistic.length && !q(".fa-undo")')
    self.assertTrue(c.eval('box().value.endsWith("Thursday at noon") && !q(".draft-credit")'))
    self.assertEqual(c.eval('errs'), [])

  def test_rejected_ack_rolls_back_and_never_submits(self):
    c = self.page()
    self.start(c)
    rev = self.read(c)
    # The browser has applied the tentative range, but the server rejects its ack.
    c.eval("""window.request = window.fetch; window.fetch = (url, opts) => {
      if (String(url).endsWith('/screen/ack') && opts?.body) {
        const data=JSON.parse(opts.body);
        if (data.composer?.text.includes('Thursday')) {
          box().dispatchEvent(new KeyboardEvent('keydown', {bubbles:true,key:'Enter',ctrlKey:true}));
          q('#composer').requestSubmit();
          data.composer.rev++;
          opts={...opts,body:JSON.stringify(data)};
        }
      }
      return request(url,opts);
    }; true""")
    self.assertEqual(self.edit(rev)['status'], 'changed')
    self.wait(c, 'box().value.includes("Friday")')
    self.assertTrue(c.eval('!q(".fa-undo") && !S.sending && !S.optimistic.length && !sharedDrafts.mark()'))
    self.assertNotIn('Thursday', c.eval('JSON.stringify([sessionStorage,localStorage])'))
    self.assertEqual(c.eval('errs'), [])

  def test_stale_edit_after_chat_switch(self):
    other = self.api(self.own, 'POST', 'projects', {'name': 'Draft switch', 'member_ids': []})['project']
    c = self.page()
    self.start(c)
    self.assertEqual(self.edit(self.read(c, '@' + self.author.handle + ' Friday'))['status'], 'ok')
    self.wait(c, '!!q(".fa-undo") && !q("#compose-send").disabled')
    self.app.screen.contributions.clear()
    c.eval("""const request = window.fetch; window.fetch = async (url, opts) => {
      if (String(url).endsWith('/messages') && opts?.method === 'POST')
        await new Promise(resolve => window.releaseSend = resolve);
      return request(url, opts);
    }; tap('#compose-send'); true""")
    self.wait(c, 'S.sending && !!window.releaseSend')
    c.eval(f"openConv({other['conversation_id']}, {{user:true}});true")
    self.wait(c, f"S.msgsConvId==={other['conversation_id']}")
    c.eval("typeText('Another draft'); releaseSend(); true")
    self.wait(c, '!S.sending && !S.optimistic.length')
    self.assertEqual(c.eval('box().value'), 'Another draft')
    c.eval(f"openConv({self.cid}, {{user:true}});true")
    self.wait(c, f"S.msgsConvId==={self.cid} && box().value.endsWith('Thursday')")
    self.assertTrue(c.eval('!q(".fa-undo") && !sharedDrafts.mark()'))
    self.assertEqual(c.eval('errs'), [])

  def test_off_chat_undo_after_stop(self):
    other = self.api(self.own, 'POST', 'projects', {'name': 'Second', 'member_ids': []})['project']
    c = self.page()
    self.start(c)
    self.assertEqual(self.edit(self.read(c))['status'], 'ok')
    self.wait(c, '!!q(".fa-undo")')
    c.eval('tap("[data-screen=stop]")')
    self.wait(c, '!q("#screen-strip")')
    c.eval(f"openConv({other['conversation_id']}, {{user:true}});true")
    self.wait(c, f"S.msgsConvId==={other['conversation_id']}")
    self.assertTrue(c.eval('!q(".fa-undo") && !box().value && q(".fa-share").hidden'))
    c.eval(f"openConv({self.cid}, {{user:true}});true")
    self.wait(c, f"S.msgsConvId==={self.cid} && !!q('.fa-undo')")
    c.eval('tap(".fa-undo")')
    self.assertEqual(c.eval('box().value'), 'Can we meet on Friday?')
    self.assertEqual(c.eval('errs'), [])

  def test_dm_reply_and_pointer_guard(self):
    message = self.api(self.own, 'POST', 'messages', {'to': self.author.pid, 'body': 'First draft'})['message']
    self.cid = message['conversation_id']
    c = self.page()
    self.start(c)
    c.eval('S.replyTo=S.msgs.at(-1);renderComposer();true')
    self.read(c)
    c.eval('box().dispatchEvent(new PointerEvent("pointerdown",{bubbles:true,pointerId:17}));true')
    time.sleep(2.6)
    self.assertEqual(self.tool('composer_read'), {'status': 'typing'})
    c.eval('box().dispatchEvent(new PointerEvent("pointerup",{bubbles:true,pointerId:17}));true')
    read = self.tool('composer_read')
    self.assertEqual(read['reply_target_id'], message['id'])
    mode = c.eval('composeMode()')
    self.assertEqual(self.edit(read['rev'])['status'], 'ok')
    self.wait(c, '!!q(".fa-undo") && !q("#compose-send").disabled')
    self.assertEqual(c.eval('[S.replyTo.id,composeMode()]'), [message['id'], mode])
    c.eval('tap("#compose-send")')
    self.wait(c, '!!q(".draft-credit")')
    self.assertIn('drafted with', c.eval('q(".draft-credit").textContent'))
    self.assertEqual(c.eval('errs'), [])
