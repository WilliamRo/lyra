"""Accepted draft Undo edits only the original proposal range. Run against a disposable board."""
import json
import os
import time
import unittest

import test_task548_e2e as drafts
import test_task549_e2e as screen


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'requires Chrome')
class DraftUndo(drafts.DraftCase):
  page, slip = drafts.DraftBrowser.page, drafts.DraftBrowser.slip

  def setUp(self):
    super().setUp()
    self.text = f'@{self.author.handle} Review the notes.'

  def accept(self, mobile=False, action='Use this'):
    c = self.page(mobile)
    self.propose(text=self.text)
    self.slip(c)
    if action != 'Use this':
      c.eval("typeText('My notes')")
      time.sleep(2.55)  # composer quiet period
    c.eval(f"hit({json.dumps(action)})")
    self.assertEqual(c.eval('box().value'), ('My notes\n\n' if action == 'Add below mine' else '') + self.text)
    return c

  def type_at(self, c, pos, text):
    c.eval(f"box().focus(); box().setSelectionRange({pos},{pos})")
    c.send('Input.insertText', {'text': text})

  def reload(self, c):
    c.navigate(self.base + '/')
    c.wait_for('!!S.board && S.conn.up', timeout=10)
    c.eval(f'openConv({self.cid}, {{user:true}}); true')
    c.wait_for('!!q(".draft-used")', timeout=6)

  def undo(self, c, expected):
    c.click_in_place('.draft-used button')
    self.assertEqual(c.eval('box().value'), expected)
    self.assertEqual(c.eval('store.drafts.load(draftKey())?.text'), expected)
    self.assertTrue(c.eval("""!sharedDrafts.mark() && !q('.draft-used') &&
      !store.drafts.load(draftKey())?.proposal"""))
    self.assertEqual(c.eval('errs'), [])

  def test_prefix_suffix_and_native_undo(self):
    c = self.accept()
    self.type_at(c, 'box().value.length', ' after')
    self.type_at(c, 0, 'Before ')
    time.sleep(2.55)
    self.undo(c, 'Before  after')
    self.assertTrue(c.eval("document.execCommand('undo')"))
    self.assertEqual(c.eval('box().value'), 'Before ' + self.text + ' after')
    self.assertTrue(c.eval("document.execCommand('redo')"))
    c.wait_for('!q("#compose-send").disabled', timeout=4)
    c.click_in_place('#compose-send')
    c.wait_for('!S.sending && !box().value', timeout=6)
    self.assertFalse(c.eval('!!q(".draft-credit")'))
    self.assertIsNotNone(self.current())

  def test_phone_append_edits_survive_reload_and_new_proposal(self):
    c = self.accept(True, 'Add below mine')
    self.type_at(c, 0, 'First. ')
    self.type_at(c, 'box().value.length', ' Last.')
    c.eval('flushDraft()')
    self.propose(text='Different suggestion', if_version=1)
    self.reload(c)
    c.wait_for('q(".draft-copy")?.textContent==="Different suggestion"', timeout=5)
    self.undo(c, 'First. My notes Last.')

  def test_inside_edit_keeps_everything_and_removes_credit(self):
    c = self.accept(True)
    self.type_at(c, 8, 'new words ')
    time.sleep(2.55)
    self.undo(c, self.text[:8] + 'new words ' + self.text[8:])

  def test_deleting_last_suggestion_character_does_not_consume_matching_suffix(self):
    c = self.accept()
    self.type_at(c, 'box().value.length', '. More')
    c.eval(f"box().setSelectionRange({len(self.text)}, {len(self.text)})")
    for event in ('keyDown', 'keyUp'):
      c.send('Input.dispatchKeyEvent', {'type': event, 'key': 'Backspace', 'windowsVirtualKeyCode': 8})
    self.assertEqual(c.eval('box().value'), self.text + ' More')
    c.eval('flushDraft()')
    self.reload(c)
    self.undo(c, self.text + ' More')

  def save_legacy(self, c):
    c.eval("""flushDraft(); const d = store.drafts.load(draftKey());
      d.proposal.before = {text:'My notes', start:2, end:3, direction:'forward'};
      store.drafts.save(draftKey(), d);""")

  def test_legacy_before_uses_only_matching_proposal(self):
    c = self.accept(action='Replace mine')
    self.type_at(c, 0, 'Intro. ')
    self.save_legacy(c)
    self.reload(c)
    self.undo(c, 'Intro. My notes')

  def test_legacy_changed_version_keeps_all_text(self):
    c = self.accept(action='Add below mine')
    self.type_at(c, 'box().value.length', ' Keep this')
    self.save_legacy(c)
    self.propose(text='Keep this', if_version=1)
    self.reload(c)
    self.undo(c, 'My notes\n\n' + self.text + ' Keep this')

  def test_duplicate_owner_text_after_separator_is_preserved(self):
    c = self.accept(action='Add below mine')
    self.type_at(c, len('My notes\n\n'), self.text + ' More. ')
    time.sleep(2.55)
    self.undo(c, 'My notes' + self.text + ' More. ')

  def test_auto_placement_preserves_followup(self):
    self.api(self.own, 'POST', 'senate/senators', {'principal_id': self.author.pid})
    self.addCleanup(self.app.logout, next(iter(self.own.jar)).value)
    c = self.page()
    screen.ScreenBrowser.start(self, c)
    self.propose(text=self.text)
    c.wait_for('box().value===' + json.dumps(self.text), timeout=6)
    self.assertFalse(c.eval('document.activeElement===box()'))
    self.type_at(c, 'box().value.length', 'My follow-up')
    time.sleep(2.55)
    self.undo(c, 'My follow-up')

  tool, wait = screen.ScreenBrowser.tool, screen.ScreenBrowser.wait
