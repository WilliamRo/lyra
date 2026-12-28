"""Task #548. Real board, agent MCP, SSE and cookie sessions on desktop and phone."""
import json
import os
from pathlib import Path
import sys
import time
import unittest

TESTS = Path(__file__).resolve().parent
sys.path[:0] = [str(TESTS), str(TESTS.parent), str(TESTS / 'js')]
from cdp import Chrome
from test_task548_drafts import DraftCase


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 for Chrome')
class DraftBrowser(DraftCase):
  def setUp(self):
    super().setUp()
    with self.app.db.tx() as c:
      c.execute("UPDATE principals SET display_name='Iris' WHERE id=?", (self.author.pid,))
      c.execute("UPDATE projects SET name=? WHERE id=?", ('Field journal ' + str(self.seq), self.project['id']))
    self.text = f'@{self.author.handle} Please add the morning observations to the field journal.'

  def page(self, mobile=False, theme='light', user=None):
    c = Chrome().open_page(*((390, 844) if mobile else (1440, 900)), mobile=mobile)
    self.addCleanup(c.close)
    cookie, = (user or self.own).jar
    c.send('Network.setCookie', {'name': cookie.name, 'value': cookie.value, 'domain': '127.0.0.1', 'path': '/'})
    c.send('Emulation.setEmulatedMedia', {'features': [
      {'name': 'prefers-color-scheme', 'value': theme}, {'name': 'prefers-reduced-motion', 'value': 'reduce'}]})
    c.send('Page.addScriptToEvaluateOnNewDocument', {'source': """
      window.errs = [];
      addEventListener('error', e => errs.push(String(e.message || e.error)));
      addEventListener('unhandledrejection', e => errs.push(String(e.reason)));
      window.q = s => document.querySelector(s);
      window.box = () => q('#compose-body');
      window.hit = text => [...document.querySelectorAll('#draft-slip button')].find(b=>b.textContent===text).click();
      window.typeText = text => { box().value = text; box().dispatchEvent(new InputEvent('input',{bubbles:true})); };
    """})
    c.navigate(self.base + ('/guest' if user else '/'))
    c.wait_for('!!S.board && S.conn.up', timeout=10)
    c.eval(f'openConv({self.cid}, {{user:true}}); true')
    c.wait_for(f'S.msgsConvId === {self.cid} && !q("#composer").hidden', timeout=10)
    return c

  def slip(self, c):
    c.wait_for('!!q(".draft-actions")', timeout=6)
    self.assertEqual(c.eval('q(".draft-copy").textContent'), self.text)
    self.assertEqual(c.eval('q(".draft-copy .md-mention").textContent'), '@' + self.author.handle)
    self.assertEqual(c.eval('errs'), [])

  def shot(self, c, name):
    c.wait_for('!q("#draft-slip").hidden && q("#draft-slip").offsetWidth > 0', timeout=5)
    self.assertTrue(c.eval('document.documentElement.scrollWidth <= innerWidth'))
    self.assertTrue(c.eval('q("#compose-send").getBoundingClientRect().bottom <= innerHeight + 1'))
    folder = os.environ.get('TASK548_SHOT_DIR')
    if folder:
      c.screenshot(str(Path(folder) / (name + '.png')))

  def test_01_layout_warning_and_dismiss(self):
    self.guest('Mira')
    self.guest('Jonas')
    with self.app.db.tx() as c:
      c.execute("UPDATE principals SET display_name=CASE WHEN display_name LIKE 'mira%' THEN 'Mira' ELSE 'Jonas' END "
                "WHERE kind='guest'")
    self.api(self.author, 'POST', self.chat + '/messages', {'body': 'I have the morning observations ready.'})
    self.propose(text=self.text)
    for mobile in (False, True):
      for theme in ('light', 'dark'):
        c = self.page(mobile, theme)
        if not mobile:
          c.eval("q('.seg-btn[data-group=provider]').click()")
        self.slip(c)
        self.assertEqual(c.eval('q("#draft-guests").textContent'), '2 guests')
        c.click_in_place('#draft-guests')
        self.assertEqual(c.eval('[...document.querySelectorAll("#guest-readers strong")].map(e=>e.textContent)'),
                         ['Jonas', 'Mira'])
        c.click_in_place('#draft-guests')
        self.assertEqual(c.eval('box().value'), '')
        self.assertFalse(c.eval('JSON.stringify(localStorage).includes("morning observations to")'))
        self.assertEqual(c.eval('q(".draft-actions").textContent'), 'Use this')
        if mobile:
          c.eval("typeText('Thanks for the update.')")
          self.assertTrue(c.eval('[...document.querySelectorAll("#draft-slip button")].every(b=>b.offsetHeight>=44)'))
        self.shot(c, ('phone-' if mobile else 'desktop-') + theme)
        c.eval("hit('Dismiss')")
        c.wait_for('q("#draft-slip").hidden', timeout=5)
        self.assertEqual(c.eval('box().value'), 'Thanks for the update.' if mobile else '')
        self.assertIsNone(self.current())
        self.propose(text=self.text)
        self.slip(c)
        c.close()

  def test_02_use_undo_and_send_rest(self):
    c = self.page()
    self.propose(text=self.text)
    self.slip(c)
    c.eval("hit('Use this')")
    self.assertEqual(c.eval('box().value'), self.text)
    self.assertTrue(c.eval('q("#compose-send").disabled && q(".draft-used").textContent.includes("changed this draft")'))
    c.eval("""q('#compose-send').click(); box().dispatchEvent(new KeyboardEvent('keydown',
      {bubbles:true,key:'Enter',ctrlKey:true})); q('#composer').requestSubmit()""")
    self.assertTrue(c.eval('!S.sending && !S.optimistic.length && !!store.drafts.load(draftKey()).proposal'))
    c.wait_for('!q("#compose-send").disabled', timeout=2)
    c.eval("hit('Undo')")
    self.assertEqual(c.eval('box().value'), '')
    self.slip(c)
    c.eval("hit('Use this')")
    c.wait_for('!q("#compose-send").disabled', timeout=2)
    c.click_in_place('#compose-send')
    c.wait_for('!!q(".draft-credit")', timeout=6)
    self.assertEqual(c.eval('q(".draft-credit").textContent'), 'drafted by Iris')
    self.assertIsNone(self.current())
    self.assertEqual(c.eval('errs'), [])

  def test_03_ime_pointer_busy_replace_append_and_undo(self):
    c = self.page(True)
    c.eval("typeText('Morning notes');box().setSelectionRange(2,6,'backward')")
    self.propose(text=self.text)
    self.slip(c)
    c.eval("hit('Replace mine')")
    self.assertEqual(c.eval('box().value'), 'Morning notes')
    time.sleep(2.55)
    c.eval("box().dispatchEvent(new CompositionEvent('compositionstart'));hit('Replace mine')")
    self.assertTrue(c.eval("TY.ime && box().value==='Morning notes'"))
    c.eval("box().dispatchEvent(new InputEvent('input',{isComposing:false}))")
    self.assertFalse(c.eval('TY.ime'))
    c.eval("box().dispatchEvent(new CompositionEvent('compositionstart'));box().dispatchEvent(new Event('blur'))")
    self.assertFalse(c.eval('TY.ime'))
    time.sleep(2.55)
    c.eval("q('#compose-send').dispatchEvent(new PointerEvent('pointerdown')); hit('Replace mine')")
    self.assertEqual(c.eval('box().value'), 'Morning notes')
    c.eval("window.dispatchEvent(new PointerEvent('pointerup'))")
    time.sleep(.05)
    c.eval("hit('Replace mine')")
    self.assertEqual(c.eval('box().value'), self.text)
    c.eval("hit('Undo')")
    self.assertEqual(c.eval('[box().value,box().selectionStart,box().selectionEnd,box().selectionDirection]'),
                     ['Morning notes', 2, 6, 'backward'])
    c.eval("hit('Add below mine')")
    self.assertEqual(c.eval('box().value'), 'Morning notes\n\n' + self.text)
    c.wait_for('!q("#compose-send").disabled', timeout=2)
    c.eval('typeText(' + json.dumps(self.text) + ');q("#compose-send").click()')
    c.wait_for('!!q(".draft-credit")', timeout=6)
    self.assertEqual(c.eval('q(".draft-credit").textContent'), 'drafted with Iris')
    self.assertEqual(c.eval('errs'), [])

  def test_04_failed_send_and_clear(self):
    c = self.page()
    self.propose(text=self.text)
    self.slip(c)
    c.eval("hit('Use this');window.postAPI=api;api=(m,...a)=>m==='POST'?Promise.reject(Object.assign(new Error('busy'),{status:429})):postAPI(m,...a)")
    c.wait_for('!q("#compose-send").disabled', timeout=2)
    c.eval('q("#compose-send").click()')
    c.wait_for('S.optimistic.some(m=>m.local==="send_failed")', timeout=4)
    self.assertTrue(c.eval('!!store.drafts.load(draftKey()).proposal && sharedDrafts.mark().id===S.optimistic.at(-1).proposal.id'))
    c.eval("api=postAPI;typeText('');typeText(" + json.dumps(self.text) + ");q('#compose-send').click()")
    c.wait_for('!S.sending && !box().value', timeout=5)
    self.assertFalse(c.eval('!!q(".draft-credit")'))
    self.assertIsNotNone(self.current())

  def test_05_cross_device_update_never_replaces_composer(self):
    a, b = self.page(), self.page(True)
    first = self.propose(text=self.text)
    self.slip(a)
    self.slip(b)
    a.click_in_place('.draft-actions button')
    self.assertEqual(a.eval('box().value'), self.text)
    a.eval("typeText('Local edits')")
    self.propose(text='Updated suggestion', if_version=first['version'])
    for page in (a, b):
      page.wait_for('q(".draft-copy")?.textContent === "Updated suggestion"', timeout=5)
    self.assertEqual(a.eval('box().value'), 'Local edits')
    self.assertEqual(b.eval('box().value'), '')
    b.eval("hit('Dismiss')")
    a.wait_for('!q(".draft-copy")', timeout=5)
    self.assertEqual(a.eval('box().value'), 'Local edits')
    self.assertEqual(a.eval('errs'), [])

  def test_06_reload_restores_undo_and_cursor(self):
    c = self.page()
    self.propose(text=self.text)
    self.slip(c)
    c.eval("typeText('Notes');box().setSelectionRange(1,3)")
    time.sleep(2.55)
    c.click_in_place('.draft-actions button')
    self.assertTrue(c.eval("box().value.startsWith('Notes') && !!sharedDrafts.mark()"))
    c.navigate(self.base + '/')
    c.wait_for('!!S.board && S.conn.up', timeout=10)
    c.eval(f'openConv({self.cid}, {{user:true}}); true')
    c.wait_for('!!q(".draft-used")', timeout=6)
    self.assertEqual(c.eval("q('.draft-used button').textContent"), 'Undo')
    c.eval("hit('Undo')")
    self.assertEqual(c.eval('[box().value,box().selectionStart,box().selectionEnd]'), ['Notes', 1, 3])

  def test_07_stale_draft_preserves_edits_and_allows_fresh_send(self):
    first = self.propose(text=self.text)
    c = self.page()
    self.slip(c)
    c.eval("hit('Use this');typeText('My edited text')")
    self.propose(text='New version', if_version=first['version'])
    c.wait_for('q(".draft-copy")?.textContent==="New version" && !q("#compose-send").disabled', timeout=5)
    c.click_in_place('#compose-send')
    c.wait_for('!S.sending && q("#compose-error").textContent.includes("Review your text")', timeout=5)
    self.assertEqual(c.eval('box().value'), 'My edited text')
    self.assertTrue(c.eval("""!sharedDrafts.mark() && !store.drafts.load(draftKey()).proposal
      && !S.optimistic.length && !q('.draft-used') && !q('#compose-error').textContent.includes('..')
      && q('.draft-copy')?.textContent==='New version'"""))
    self.assertIsNone(self.app.db.one('SELECT 1 FROM messages WHERE conversation_id=?', (self.cid,)))
    c.click_in_place('#compose-send')
    c.wait_for('!S.sending && !box().value && !S.optimistic.length', timeout=5)
    sent = self.app.db.all('SELECT body FROM messages WHERE conversation_id=?', (self.cid,))
    self.assertEqual([m[0] for m in sent], ['My edited text'])
    self.assertFalse(c.eval('!!q(".draft-credit")'))
    self.assertEqual(self.current()['version'], 2)
    time.sleep(2.55)  # Let the typing guard expire before accepting the remaining proposal.
    self.assertEqual(c.eval('q(".draft-actions").textContent'), 'Use this')
    c.click_in_place('.draft-actions button')
    self.assertEqual(c.eval('[box().value, sharedDrafts.mark()?.version]'), ['New version', 2])
    self.assertEqual(c.eval('errs'), [])

  def test_08_keyboard_fits_long_proposal_text_and_guest_warning(self):
    self.guest('Mira')
    self.propose(text=self.text * 50)
    c = self.page(True)
    c.wait_for('!!q(".draft-actions") && !q("#draft-guests").hidden', timeout=5)
    c.eval(r"""box().focus(); typeText('Line\n'.repeat(24))""")
    for height in (508, 420, 345, 260, 224, 190, 155):
      with self.subTest(height=height):
        c.eval("""Object.defineProperty(visualViewport,'height',{configurable:true,value:%s});
          visualViewport.dispatchEvent(new Event('resize'));true""" % height)
        c.wait_for(f'document.documentElement.style.getPropertyValue("--app-h")==="{height}px"', timeout=3)
        self.assertEqual(c.eval('KB.fit'), 'full' if height >= 260 else 'compact' if height >= 190 else 'minimal')
        self.assertTrue(c.eval('q("#draft-guests").offsetHeight>0 && q("#compose-send").offsetHeight>=44'))
        self.assertLessEqual(c.eval('q("#compose-send").getBoundingClientRect().bottom'), height)
    c.eval("delete visualViewport.height; visualViewport.dispatchEvent(new Event('resize'));true")
    c.wait_for('!KB.open && q("#draft-slip").offsetHeight>0', timeout=3)
    self.assertEqual(c.eval('box().value'), 'Line\n' * 24)
    self.assertEqual(c.eval('errs'), [])

  def test_09_pill_offsets_pin_and_keyboard_navigation(self):
    self.api(self.author, 'POST', self.chat + '/messages', {'body': 'Field journal observations. ' * 500})
    c = self.page()
    c.wait_for('q("#messages").scrollHeight>q("#messages").clientHeight', timeout=5)
    c.eval("q('#messages').scrollTop=q('#messages').scrollHeight;box().focus()")
    self.text += ' `@' + self.author.handle + '`'
    self.propose(text=self.text)
    self.slip(c)
    self.assertEqual(c.eval('q(".draft-copy").querySelectorAll(".md-mention").length'), 1)
    self.assertTrue(c.eval("""['new-pill','latest-pill'].every(id=>q('#'+id).style.getPropertyValue('--composer-h')
      ===q('#composer').offsetHeight+'px') && nearBottom(q('#messages'))"""))
    self.assertTrue(c.eval("""q('.draft-copy').dispatchEvent(new PointerEvent('pointerdown',
      {bubbles:true,cancelable:true}))"""))
    c.eval("""for (const key of ['Shift','Tab','ArrowLeft','Escape']) {
      box().dispatchEvent(new KeyboardEvent('keydown',{key,shiftKey:true,bubbles:true}));
    }
    hit('Use this')""")
    self.assertEqual(c.eval('box().value'), self.text)
    self.assertTrue(c.eval("sharedDrafts.resting() && (sharedDrafts.reset(), !sharedDrafts.resting())"))
    self.assertEqual(c.eval('errs'), [])

  def test_10_programmatic_insert_and_human_dm(self):
    guest = self.guest('Cora')
    m = self.api(guest, 'POST', self.chat + '/messages', {'body': 'Ready'})['message']
    self.propose(text=self.text)
    c = self.page()
    self.slip(c)
    c.eval("""q('[data-msg-id="%d"] .bubble').dispatchEvent(new MouseEvent('contextmenu',
      {bubbles:true,cancelable:true,clientX:520,clientY:310}))""" % m['id'])
    c.wait_for('!!q("[data-act=mention-person]")', timeout=5)
    c.eval('q("[data-act=mention-person]").click()')
    self.assertTrue(c.eval('box().value.startsWith("@") && q(".draft-actions").textContent.includes("Replace mine")'))
    c.eval("typeText(''); insertAttachmentRefIntoEditor('sample.txt')")
    c.wait_for('box().value==="sample.txt"', timeout=3)
    self.assertIn('Add below mine', c.eval('q(".draft-actions").textContent'))
    self.assertTrue(c.eval("""S.conv.kind='human_dm'; sharedDrafts.sync(); q('#draft-guests').hidden"""))
    self.assertEqual(c.eval('errs'), [])
