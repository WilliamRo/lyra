"""Chrome E2E tests for Task #466: quick-choice pills above the message box in an Owner DM, and the Senate hook editor.

1. The pills stand only under the newest, unanswered agent message in an Owner DM, and leave when anything follows it.
2. A pick fills the message box and focuses it. It never sends, keeps other text, and can be undone.
3. Keyboard, phone targets, and no second copy after repaints.
4. Senate: saving "Hand the baton on" unchanged keeps its type; a rule type from a newer version can be removed.
"""

import json
import os
from pathlib import Path
import sys
import time
import unittest

TESTS = Path(__file__).resolve().parent
for _p in (TESTS.parent, TESTS, TESTS / 'js'):
  if str(_p) not in sys.path:
    sys.path.insert(0, str(_p))

import qa_board as board  # noqa: E402
from cdp import Chrome  # noqa: E402

J = json.dumps
STATIC = TESTS.parent / 'lyra_server' / 'static'
SHOTS = os.environ.get('LYRA_SHOTS')
ASK = 'The import can go two ways:\n\nA. Skip the broken rows\nB. Stop at the first one\n\nWhich one do you want?'
A, B_ = 'A. Skip the broken rows', 'B. Stop at the first one'
PILLS = "[...document.querySelectorAll('#quick-choices:not([hidden]) .qc-pill')].map((b) => b.textContent)"
BOX = "document.getElementById('compose-body')"
SPY = """
  window.__errs = [];
  window.addEventListener('error', (e) => window.__errs.push(String(e.message || e.error || e)));
  window.addEventListener('unhandledrejection', (e) => window.__errs.push(String(e.reason || e)));
"""


class Task466StaticTests(unittest.TestCase):
  def test_the_pills_are_never_part_of_the_first_load(self):
    self.assertNotIn('quick-choices', (STATIC / 'index.html').read_text(encoding='utf-8'))
    lazy = (STATIC / 'lazy.js').read_text(encoding='utf-8')
    self.assertNotIn('quick-choices', lazy[lazy.index('IDLE_PREFETCH ='):].split(']', 1)[0])

  def test_nothing_in_the_file_can_send_or_store(self):
    src = (STATIC / 'quick-choices.js').read_text(encoding='utf-8')
    for word in ('requestSubmit', '.submit(', 'sendEntry', 'api(', 'fetch(', 'localStorage', 'compose-send'):
      self.assertNotIn(word, src)


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task466E2E(unittest.TestCase):
  def setUp(self):
    home = self.home = board.SeededBoard()
    self.addCleanup(home.close)
    home.seed()
    convs = home.owner.call('GET', '/api/v1/conversations')['conversations']
    self.dm, self.other = (next(cv['id'] for cv in convs if cv['kind'] == 'owner_agent' and
                                any(m['handle'] == who for m in cv['members'])) for who in ('dario', 'claude'))

  # --- helpers ---------------------------------------------------------------------------------------------------

  def say(self, body, who='dario', conv=None):
    by = self.home.owner if who == 'owner' else self.home.agents[who]
    return by.call('POST', f'/api/v1/conversations/{conv or self.dm}/messages', {'body': body})['message']['id']

  def page(self, width=1440, height=900, theme='light', touch=False, conv=None):
    c = Chrome().open_page(width, height, mobile=touch)
    self.addCleanup(c.close)
    c.send('Emulation.setEmulatedMedia', {'features': [{'name': 'prefers-color-scheme', 'value': theme}]})
    c.send('Page.addScriptToEvaluateOnNewDocument', {'source': SPY})
    name, _, value = self.home.owner.cookie.partition('=')
    c.send('Network.setCookie', {'name': name, 'value': value, 'domain': '127.0.0.1', 'path': '/'})
    c.navigate(self.home.base + '/')
    c.wait_for("!!S.board && document.readyState === 'complete'", timeout=20)
    self.open(c, conv or self.dm)
    return c

  def open(self, c, conv):
    c.eval(f"setTab('chats'); openConv({conv}, {{ user: true }}); true")
    c.wait_for(f"S.conv?.id === {conv} && S.msgsConvId === {conv}", timeout=12)
    c.wait_scroll_settled('#messages')

  def shown(self, c, want, timeout=6):
    c.wait_for(f'JSON.stringify({PILLS}) === {J(json.dumps(want, separators=(",", ":"), ensure_ascii=False))}', timeout=timeout,
               diagnose=PILLS)

  def click(self, c, text, touch=False):
    # The box may still be growing from the last pick, and the pills stand on it.
    c.eval('new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(() => r(true))))')
    x, y = c.eval(f"(() => {{ const b = [...document.querySelectorAll('.qc-pill')].find((p) => p.textContent === {J(text)}).getBoundingClientRect();"
                  " return [b.left + b.width / 2, b.top + b.height / 2]; })()")
    if touch:
      c.tap(x, y)
      return
    for kind in ('mousePressed', 'mouseReleased'):
      c.send('Input.dispatchMouseEvent', {'type': kind, 'x': x, 'y': y, 'button': 'left', 'clickCount': 1})

  @staticmethod
  def key(c, name, vk=0, text=None, modifiers=0, repeat=0, commands=None):
    k = {'key': name, 'code': name, 'windowsVirtualKeyCode': vk, 'modifiers': modifiers}
    for n in range(repeat + 1):
      c.send('Input.dispatchKeyEvent', dict(k, type='keyDown' if text else 'rawKeyDown', autoRepeat=n > 0,
                                            **({'text': text, 'unmodifiedText': text} if text else {}),
                                            **({'commands': commands} if commands else {})))
    c.send('Input.dispatchKeyEvent', dict(k, type='keyUp'))

  def value(self, c):
    return c.eval(BOX + '.value')

  def focused(self, c):
    return c.eval("document.activeElement.id || document.activeElement.textContent")

  def clean(self, c):
    self.assertEqual(c.eval('window.__errs'), [])
    self.assertEqual([p for p in c.console_problems() if '/static/avatars/qa-' not in p], [])   # the fixture has no pictures

  def shot(self, c, name):
    if SHOTS:
      c.screenshot(os.path.join(SHOTS, name + '.png'))

  # --- 1. where the pills stand ----------------------------------------------------------------------------------

  def test_pills_belong_to_the_newest_unanswered_agent_message(self):
    self.say(ASK)
    c = self.page()
    self.shown(c, [A, B_])
    self.assertTrue(c.eval("nearBottom($('messages'))"), 'the newest message stays in view above the pills')
    self.assertEqual(self.value(c), '')
    self.assertNotEqual(self.focused(c), 'compose-body', 'nothing takes the focus by itself')

    # A later message without a choice: gone. A new choice: the new options. A reaction or a repaint: unchanged.
    self.say('The backup finished.')
    self.shown(c, [])
    mid = self.say('Pick a colour:\n\n1. Green\n2. Blue\n3. Grey')
    self.shown(c, ['1. Green', '2. Blue', '3. Grey'])
    c.eval("window.__pill = document.querySelector('.qc-pill'); renderMessages({ keep: true }); renderComposer(); true")
    self.home.agents['dario'].call('PUT', f'/api/v1/messages/{mid}/reactions/%F0%9F%91%8D')
    c.wait_for(f"S.msgs.at(-1).id === {mid} && S.msgs.at(-1).reactions?.length > 0", timeout=6)
    self.shown(c, ['1. Green', '2. Blue', '3. Grey'])
    self.assertTrue(c.eval("window.__pill === document.querySelector('.qc-pill')"), 'a repaint keeps the same buttons')

    # The Owner answers from another device: gone here too.
    self.say('2', 'owner')
    self.shown(c, [])
    self.assertTrue(c.eval("document.getElementById('quick-choices').hidden"))
    self.assertEqual(c.eval("parseFloat($('new-pill').style.getPropertyValue('--composer-h')) - $('composer').offsetHeight"), 0)
    self.clean(c)

  def test_other_chats_and_messages_never_show_pills(self):
    self.say(ASK)
    group = self.home.task_conv
    self.say(ASK, conv=group)
    c = self.page()
    self.shown(c, [A, B_])
    self.open(c, group)
    c.wait_for(f"S.msgs.at(-1).body === {J(ASK)}", timeout=6)
    self.shown(c, [])
    self.open(c, self.other)
    self.shown(c, [])
    self.open(c, self.dm)
    self.shown(c, [A, B_])

    card = '```lyra-questions\n' + J({'title': 'Import', 'questions': [{'id': 'q', 'prompt': 'Which one?', 'type': 'single',
                                                                       'options': ['A', 'B']}]}) + '\n```'
    for body in ('Pick one, or use the card:\n\nA. Skip\nB. Stop\n\n' + card,
                 'No decision needed. I compared:\n\nA. Skip\nB. Stop\n\nWhich one is faster? The first.',
                 '```\nA. Skip\nB. Stop\nWhich one do you want?\n```',
                 '> A. Skip\n> B. Stop\n>\n> Which one do you want?\n\nThat was the old question.'):
      mid = self.say(body)
      c.wait_for(f"S.msgs.at(-1).id === {mid}", timeout=6)
      c.eval('new Promise((r) => requestAnimationFrame(() => setTimeout(r, 60)))')
      self.assertEqual(c.eval(PILLS), [], body)
    self.clean(c)

  def test_sign_out_leaves_no_option_behind(self):
    self.say(ASK)
    c = self.page()
    self.shown(c, [A, B_])
    c.eval('signOut(); true')
    c.wait_for("!document.getElementById('login').hidden", timeout=8)
    self.assertNotIn(A, c.eval('document.documentElement.outerHTML'))

  # --- 2. a pick -------------------------------------------------------------------------------------------------

  def test_a_pick_fills_the_box_and_never_sends(self):
    self.say(ASK)
    c = self.page()
    self.shown(c, [A, B_])
    before = c.eval('S.msgs.length')
    self.click(c, A)
    self.assertEqual((self.value(c), self.focused(c)), (A, 'compose-body'))
    self.assertEqual(c.eval("[...document.querySelectorAll('.qc-pill')].map((b) => b.getAttribute('aria-pressed'))"), ['true', 'false'])
    self.assertFalse(c.eval("$('compose-send').disabled"))

    # Another pick replaces the first; words added by hand stay.
    c.send('Input.insertText', {'text': ', but keep a log'})
    self.click(c, B_)
    self.assertEqual(self.value(c), B_ + ', but keep a log')
    self.click(c, B_)
    self.assertEqual(self.value(c), B_ + ', but keep a log')

    # Text without a pick: the option goes on a line of its own, and undo takes only the option back.
    c.eval(f"{BOX}.value = ''; {BOX}.focus(); true")
    c.send('Input.insertText', {'text': 'Thanks.'})
    self.click(c, A)
    self.assertEqual(self.value(c), 'Thanks.\n' + A)
    self.click(c, B_)
    self.assertEqual(self.value(c), 'Thanks.\n' + B_)
    c.eval("document.execCommand('undo'); true")
    self.assertEqual(self.value(c), 'Thanks.\n' + A)

    # Nothing was sent. The draft is kept, and Send is still the Owner's own press.
    c.eval('new Promise((r) => setTimeout(r, 500))')
    self.assertEqual(c.eval('[S.msgs.length, S.optimistic.length]'), [before, 0])
    self.open(c, self.other)
    self.shown(c, [])
    self.open(c, self.dm)
    self.shown(c, [A, B_])
    self.assertEqual(self.value(c), 'Thanks.\n' + A)
    self.assertEqual(c.eval("document.querySelector('.qc-pill').getAttribute('aria-pressed')"), 'true', 'a restored draft shows its pick')
    c.eval("$('composer').requestSubmit(); true")
    self.shown(c, [])
    c.wait_for(f"S.msgs.at(-1).sender.kind === 'owner' && S.msgs.at(-1).body === {J('Thanks.' + chr(10) + A)}", timeout=6)
    self.clean(c)

  # --- 3. keyboard and phone -------------------------------------------------------------------------------------

  def test_keyboard(self):
    self.say(ASK)
    c = self.page()
    self.shown(c, [A, B_])
    c.eval(BOX + '.focus(); true')
    self.key(c, 'ArrowUp', 38)
    self.assertEqual(self.focused(c), A)
    self.key(c, 'ArrowRight', 39)
    self.key(c, 'ArrowRight', 39)
    self.assertEqual(self.focused(c), B_)
    self.key(c, 'Escape', 27)
    self.assertEqual(self.focused(c), 'compose-body')
    self.key(c, 'ArrowUp', 38)
    self.key(c, 'ArrowUp', 38)
    self.assertTrue(c.eval("document.activeElement.matches('#messages .msg')"), 'Up again reaches the messages')
    self.key(c, 'ArrowDown', 40)
    self.assertEqual(self.focused(c), 'compose-body')

    # Enter held down picks once and types nothing into the box.
    self.key(c, 'ArrowUp', 38)
    self.key(c, 'ArrowRight', 39)
    self.key(c, 'Enter', 13, text='\r', repeat=4)
    self.assertEqual((self.value(c), self.focused(c)), (B_, 'compose-body'))
    self.key(c, 'Enter', 13, text='\r')
    self.assertEqual(self.value(c), B_ + '\n', 'a new press of Enter is a line break again')

    # Ctrl+Enter held down on a pill picks too, and its repeats do not send.
    c.eval(f"{BOX}.value = ''; document.querySelector('.qc-pill').focus(); true")
    self.key(c, 'Enter', 13, text='\r', modifiers=2, repeat=4)
    c.eval('new Promise((r) => setTimeout(r, 200))')
    self.assertEqual(c.eval('S.optimistic.length'), 0)
    self.assertEqual(c.eval('S.msgs.at(-1).sender.kind'), 'agent')
    c.eval(f"{BOX}.focus(); {BOX}.value = {J(B_)}; {BOX}.dispatchEvent(new Event('input', {{ bubbles: true }})); true")

    # Inside the text Up moves the caret; an input method's own keys are left alone.
    c.eval(f"{BOX}.setSelectionRange(3, 3); true")
    self.key(c, 'ArrowUp', 38)
    self.assertEqual(self.focused(c), 'compose-body')
    c.eval(f"{BOX}.setSelectionRange(0, 0); true")
    self.key(c, 'ArrowUp', 229)
    self.assertEqual(self.focused(c), 'compose-body')
    self.key(c, 'ArrowUp', 38)
    self.assertEqual(self.focused(c), B_, 'Up lands on the current pick')

    # The pills leave while one has the focus: the text box takes it.
    self.say('Never mind.')
    self.shown(c, [])
    self.assertEqual(self.focused(c), 'compose-body')
    self.clean(c)

  def test_keys_with_a_staged_file(self):
    """Up goes from the text to the staged file, then to the pills, then to the messages (its code came with Task #465)."""
    self.say(ASK)
    c = self.page()
    self.shown(c, [A, B_])
    c.eval("""(() => { const dt = new DataTransfer(), input = $('compose-files');
      dt.items.add(new File(['one'], 'notes.txt', { type: 'text/plain' }));
      input.files = dt.files; input.dispatchEvent(new Event('change', { bubbles: true })); return true; })()""")
    c.wait_for("document.querySelector('#compose-attachments button')?.getClientRects().length > 0", timeout=6)
    c.eval(BOX + '.focus(); true')
    self.key(c, 'ArrowUp', 38)
    self.assertTrue(c.eval("$('compose-attachments').contains(document.activeElement)"), 'the staged file comes first')
    self.key(c, 'ArrowUp', 38)
    self.assertEqual(self.focused(c), A)
    self.key(c, 'ArrowUp', 38)
    self.assertTrue(c.eval("document.activeElement.matches('#messages .msg')"))
    self.clean(c)

  def test_phone_row_has_44_px_targets_and_scrolls_inside_itself(self):
    long = ['A. Move the weekly report to Monday morning, before the team call',
            'B. Keep it on Friday and send a short reminder one day earlier', 'C. Stop the report']
    self.say('\n'.join(long) + '\n\nWhich one do you want?')
    for width in (320, 390, 639, 640, 1440):
      with self.subTest(width=width):
        c = self.page(width, 844 if width < 700 else 900, touch=width < 700)
        c.wait_for("document.querySelectorAll('.qc-pill').length === 3", timeout=8)
        m = c.eval("""(() => { const r = (e) => e.getBoundingClientRect(), row = document.querySelector('#quick-choices'),
          all = [...document.querySelectorAll('.qc-pill')];
          return { heights: all.map((b) => r(b).height), widths: all.map((b) => r(b).width), tops: new Set(all.map((b) => r(b).top)).size, side: document.documentElement.scrollWidth - innerWidth,
            inside: r(row).left >= 0 && r(row).right <= innerWidth + .5, over: row.scrollWidth > row.clientWidth + 1,
            face: parseFloat(getComputedStyle(all[0], '::before').height) || 0, gap: r(document.getElementById('compose-body')).top - r(row).bottom,
            clip: all[0].scrollWidth > all[0].clientWidth, near: nearBottom($('messages')) }; })()""")
        self.assertLessEqual(m['side'], 0)
        self.assertTrue(m['inside'] and m['near'], m)
        self.assertGreaterEqual(m['gap'], 0)
        if width < 640:
          self.assertTrue(all(h >= 44 for h in m['heights']) and all(w >= 44 for w in m['widths']), m)
          self.assertAlmostEqual(m['face'], 34, delta=.6)
          self.assertEqual((m['tops'], m['over']), (1, True))
        else:
          self.assertFalse(m['over'])
        if width == 390:
          self.click(c, c.eval(PILLS)[0], touch=True)
          self.assertEqual(self.focused(c), 'compose-body')
          self.assertTrue(long[0].startswith(self.value(c).rstrip('…')), self.value(c))
          c.eval("document.documentElement.dataset.kbFit = 'compact'; true")
          self.assertEqual(c.eval("document.getElementById('quick-choices').getClientRects().length"), 0, 'a short keyboard needs the room')
        self.clean(c)

  # --- 4. Senate -------------------------------------------------------------------------------------------------

  def hooks(self):
    return self.home.owner.call('GET', '/api/v1/hooks')['hooks']

  def edit_rule(self, c, name):
    c.eval("MOD.lazy.load('hooks-admin').then(() => window.LyraHooksAdmin.open()); true")
    c.wait_for("!!document.querySelector('.hooks-dialog[open] .hooks-rule button')", timeout=8)
    self.shot(c, 'senate-list-' + c.eval("matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light'"))
    c.eval(f"[...document.querySelectorAll('.hooks-rule button')].find((b) => b.getAttribute('aria-label') === {J('Edit ' + name)}).click(); true")
    c.wait_for("!!document.querySelector('.hooks-dialog input[name=enabled]')", timeout=6)

  @staticmethod
  def save_rule(c):
    c.eval("document.querySelector('.hooks-dialog input[name=enabled]').form.querySelector('button[type=submit]').click(); true")
    c.wait_for("!!document.querySelector('.hooks-dialog .hooks-list')", timeout=6)

  def test_saving_the_baton_rule_unchanged_keeps_it(self):
    rule = next(h for h in self.hooks() if h['kind'] == 'handoff_requires_mention')
    c = self.page()
    self.edit_rule(c, rule['name'])
    self.assertEqual(c.eval("((s) => s.selectedOptions[0].textContent)(document.querySelector('.hooks-dialog select[name=kind]'))"),
                     'Verdicts name who acts next')
    self.save_rule(c)
    after = next(h for h in self.hooks() if h['id'] == rule['id'])
    keep = set(rule) - {'version', 'updated_at', 'updated_by'}
    self.assertEqual({k: after.get(k) for k in keep}, {k: rule.get(k) for k in keep})
    self.clean(c)

  def test_a_rule_type_from_a_newer_version_can_be_switched_off_and_deleted(self):
    rule = next(h for h in self.hooks() if h['kind'] == 'handoff_requires_mention')
    with self.home.app.db.tx() as db:
      db.execute("UPDATE policy_hooks SET kind='from_the_future', enabled=1 WHERE id=?", (rule['id'],))
    c = self.page(theme='dark')
    self.edit_rule(c, rule['name'])
    text = c.eval("document.querySelector('.hooks-dialog').textContent")
    self.assertIn('not supported by this version', text)
    self.assertFalse(c.eval("!!document.querySelector('.hooks-dialog select[name=kind]')"), 'its type cannot be changed by accident')
    self.shot(c, 'senate-unknown-dark')
    c.eval("document.querySelector('.hooks-dialog input[name=enabled]').click(); true")
    self.save_rule(c)
    after = next(h for h in self.hooks() if h['id'] == rule['id'])
    self.assertEqual((after['kind'], after['enabled'], after['supported']), ('from_the_future', False, False))
    self.home.owner.call('DELETE', f"/api/v1/hooks/{rule['id']}?expected_version={after['version']}")
    self.assertNotIn(rule['id'], [h['id'] for h in self.hooks()])
    self.clean(c)


if __name__ == '__main__':
  unittest.main()
