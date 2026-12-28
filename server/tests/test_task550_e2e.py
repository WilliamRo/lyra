"""Guest visibility on the live composer, with real owner and guest sessions."""
import os
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_task548_e2e as drafts


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 for Chrome')
class GuestReaders(drafts.DraftCase):
  page = drafts.DraftBrowser.page

  def test_action_row_and_balloon(self):
    lead = self.agent(self.own, 'agent-alpha')
    self.project = self.api(self.own, 'POST', 'projects', {
      'name': 'Design review', 'pm_principal_id': lead.pid, 'member_ids': [lead.pid]})['project']
    self.cid = self.project['conversation_id']
    self.guest('Alex')
    self.guest('Sam')
    for mobile in (False, True):
      for theme in ('light', 'dark'):
        with self.subTest(mobile=mobile, theme=theme):
          c = self.page(mobile, theme)
          c.eval("""window.pill=q('#draft-guests'); window.panel=q('#guest-readers');
            box().focus(); typeText('A local draft'); box().setSelectionRange(2,7,'backward')""")
          c.wait_for('!pill.hidden && q("#draft-hint").textContent==="Draft saved"', timeout=5)
          self.assertEqual(c.eval('pill.textContent'), '2 guests')
          self.assertTrue(c.eval("pill.getAttribute('aria-controls')===panel.id && panel.hidden"))
          for width in ([390] if mobile else [742, 420]):
            if not mobile:
              c.eval(f"q('.chats').style.gridTemplateColumns='1fr {width}px'")
            self.assertEqual(c.eval("q('.conv-view').offsetWidth"), width)
            self.assertTrue(c.eval("""(() => {
              const r=q('#compose-route'), row=q('.composer-row'), send=q('#compose-send');
              const [a,b,g,s]=[q('#compose-attach'),r,pill,send].map(el=>el.getBoundingClientRect());
              return r.textContent==='Default:@agent-alpha' && r.scrollWidth<=r.clientWidth &&
                a.right<=b.left && b.right<=g.left && g.right<=s.left && s.right<=row.getBoundingClientRect().right+1 &&
                [a,b,g].every(t=>Math.abs(t.top+t.height/2-s.top-s.height/2)<1);
            })()"""))
            self.assertEqual(c.eval("q('.composer-row').offsetHeight"), 44 if mobile else 36)
            if mobile:
              self.assertEqual(c.eval("[pill.offsetHeight, pill.offsetHeight-2*parseFloat(getComputedStyle(pill,'::before').top)]"),
                               [44, 34])
            c.eval("box().dispatchEvent(new CompositionEvent('compositionstart'))")
            if mobile:
              c.tap(*c.eval("(()=>{const r=pill.getBoundingClientRect();return [r.left+3,r.top+2]})()"))
            else:
              c.click_in_place('#draft-guests')
            c.wait_for('!panel.hidden', timeout=3)
            self.assertEqual(c.eval("""[TY.ime,document.activeElement===box(),box().value,
              box().selectionStart,box().selectionEnd,box().selectionDirection]"""),
              [True, True, 'A local draft', 2, 7, 'backward'])
            self.assertTrue(c.eval("""panel.querySelector('h3').textContent==='2 guests can read this chat' &&
              panel.querySelectorAll('.avatar').length===2 && pill.getAttribute('aria-expanded')==='true' &&
              S.conv.guests.every((g,i)=>panel.querySelectorAll('strong')[i].textContent===g.display_name &&
                panel.querySelectorAll('li .muted')[i].textContent==='@'+g.handle) &&
              panel.getBoundingClientRect().bottom<box().getBoundingClientRect().top &&
              panel.getBoundingClientRect().left>=q('#composer').getBoundingClientRect().left &&
              panel.getBoundingClientRect().right<=q('#composer').getBoundingClientRect().right"""))
            c.eval("box().dispatchEvent(new CompositionEvent('compositionend'))")
            c.wait_for('!TY.ime', timeout=3)
            c.send('Input.dispatchKeyEvent', {'type': 'keyDown', 'key': 'Escape', 'windowsVirtualKeyCode': 27})
            self.assertTrue(c.eval("panel.hidden && document.activeElement===box() && box().selectionStart===2"))
          self.assertEqual(c.eval('errs'), [])
          c.close()

  def test_roster_refresh_and_navigation(self):
    guest = self.guest('Alex')
    other = self.api(self.own, 'POST', 'projects', {'name': 'Private'})['project']['conversation_id']
    c = self.page(user=guest)
    self.assertTrue(c.eval("q('#draft-guests').hidden && q('#guest-readers').hidden"))
    c.close()
    c = self.page()
    c.eval("""window.pill=q('#draft-guests'); window.panel=q('#guest-readers');
      S.conv.members.push(S.conv.guests[0]); sharedDrafts.sync(); pill.focus()""")
    c.send('Input.dispatchKeyEvent', {'type': 'keyDown', 'key': 'Enter', 'windowsVirtualKeyCode': 13, 'text': '\r'})
    c.wait_for('!panel.hidden', timeout=3, diagnose='[document.activeElement.id,pill.outerHTML,errs]')
    self.assertEqual(c.eval("[pill.textContent,panel.querySelector('h3').textContent,panel.querySelectorAll('li').length]"),
                     ['1 guest', '1 guest can read this chat', 1])
    self.assertTrue(c.eval("sharedDrafts.sync(); !panel.hidden"))
    c.click_in_place('#compose-body')
    self.assertTrue(c.eval("panel.hidden && pill.getAttribute('aria-expanded')==='false'"))
    c.send('Input.dispatchKeyEvent', {'type': 'keyDown', 'key': 'G', 'modifiers': 9, 'windowsVirtualKeyCode': 71})
    self.assertTrue(c.eval("!panel.hidden && document.activeElement===box()"))
    # Option+Shift may produce a symbol even on the physical G key.
    for hidden in (True, False):
      c.send('Input.dispatchKeyEvent', {'type': 'keyDown', 'code': 'KeyG', 'key': '˝', 'modifiers': 9})
      self.assertEqual(c.eval('[panel.hidden,document.activeElement===box()]'), [hidden, True])
    self.assertTrue(c.eval("""S.conv.guests[0].display_name='New name'; sharedDrafts.sync();
      panel.hidden && !panel.querySelector('li') && !pill.hidden"""))
    self.assertTrue(c.eval("""pill.click(); S.conv.read_only=true; sharedDrafts.sync();
      pill.hidden && panel.hidden && !panel.querySelector('li')"""))
    c.eval("S.conv.read_only=false; sharedDrafts.sync(); pill.click()")
    self.assertFalse(c.eval('panel.hidden'))
    c.eval(f'openConv({other}, {{user:true}}); true')
    c.wait_for(f'S.msgsConvId==={other} && !q("#composer").hidden', timeout=5)
    self.assertTrue(c.eval("pill.hidden && panel.hidden && !panel.textContent.trim()"))
    self.assertEqual(c.eval('errs'), [])
