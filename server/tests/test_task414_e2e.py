"""Task #414 browser contract, synthetic board and optional Playwright only."""
import os
from pathlib import Path
import sys
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent / 'js'))
import qa_board as board  # noqa: E402

try:
  from playwright.sync_api import sync_playwright
except ImportError:
  sync_playwright = None


@unittest.skipUnless(sync_playwright and os.environ.get('LYRA_BROWSER_TESTS') == '1', 'requires Playwright and Chrome')
class FloatingCommentTests(unittest.TestCase):
  def test_window(self):
    home = board.SeededBoard()
    self.addCleanup(home.close)
    home.seed()
    observer = home.join('reader414', 'Reader', 'qa', 'claude')
    with home.app.db.tx() as c:
      c.execute("UPDATE principals SET role='senator' WHERE id=?", (observer.pid,))
    cid = home.task_conv
    parent = home.owner.call('POST', f'/api/v1/conversations/{cid}/messages',
                             {'body': 'first mark and second mark here'})['message']
    mid = parent['id']
    card = f'#messages .msg[data-msg-id="{mid}"]'
    endpoint = f'/api/v1/messages/{mid}/comments'
    threads = [home.owner.call('POST', endpoint, dict(quote_text=q, body='A note', **extra))['thread']
               for q, extra in [('mark', {}), ('mark', {'quote_occurrence': 1, 'highlight_color': 'mint'}),
                                ('second mark', {'highlight_color': 'sky'})]]
    name, _, value = home.owner.cookie.partition('=')
    with sync_playwright() as pw:
      browser = pw.chromium.launch(channel='chrome')
      context = browser.new_context()
      context.add_cookies([dict(name=name, value=value, url=home.base)])
      page = context.new_page()
      errors = []
      page.on('pageerror', lambda e: errors.append(str(e)))
      page.add_init_script("window.failures=[];document.addEventListener('securitypolicyviolation',"
                           "e=>failures.push(e.violatedDirective))")
      page.set_default_timeout(6000)
      def wait(predicate):
        deadline = time.monotonic() + 8
        while not page.evaluate(predicate):
          self.assertLess(time.monotonic(), deadline, (predicate, errors))
          page.wait_for_timeout(40)

      page.goto(home.base + '/')
      wait('!!S.board')
      page.evaluate(f'() => {{setTab("chats");openConv({cid})}}')
      badge = page.locator(card + ' .comment-count')
      badge.wait_for()
      self.assertEqual(page.locator('.comment-stack').count(), 0)
      wait("CSS.highlights.has('lyra-comment-mint')")
      self.assertTrue(page.evaluate("""() => {
        const items = [...CSS.highlights.get('lyra-comment-mint')];
        return items.length === 1 && items[0].startOffset === 22 &&
          !CSS.highlights.has('lyra-comment-amber');
      }"""))
      panel = page.locator('.float-shell')
      reply = panel.locator('textarea')
      comment_posts = []
      page.on('request', lambda r: comment_posts.append(r.url)
              if r.method == 'POST' and (r.url.endswith(endpoint) or
                                         ('/comments/' in r.url and r.url.endswith('/messages'))) else None)
      hint = 'Ctrl/Cmd+Enter send · Enter newline'

      def check_guards(field):
        self.assertIn('Ctrl/Cmd+Enter to send', field.get_attribute('placeholder'))
        value = field.input_value()
        field.evaluate('''el => {
          for (const modifier of [{ctrlKey:true}, {metaKey:true}]) {
            for (const extra of [{repeat:true}, {isComposing:true}, {keyCode:229}]) {
              el.dispatchEvent(new KeyboardEvent('keydown', {
                key:'Enter', bubbles:true, cancelable:true, ...modifier, ...extra
              }));
            }
          }
        }''')
        self.assertEqual(field.input_value(), value)

      def hold_enter(field, text):
        field.fill(text)
        page.keyboard.down('Enter')
        try:
          self.assertEqual(field.input_value(), text + '\n')
          page.keyboard.down('Enter')  # Chromium marks the second keydown as repeat.
        finally:
          page.keyboard.up('Enter')
        self.assertEqual(field.input_value(), text + '\n\n')
        check_guards(field)

      for theme in ['light', 'dark']:
        page.evaluate('t => document.documentElement.dataset.theme=t', theme)
        for width in (320, 390, 639, 640, 768, 1440):
          with self.subTest(theme=theme, width=width):
            page.set_viewport_size(dict(width=width, height=844))
            page.evaluate(f'() => openConv({cid}, {{user:true}})')
            badge.scroll_into_view_if_needed()
            scroll = page.locator('#messages').evaluate('n => n.scrollTop')
            page.evaluate(f'() => commentsUI.openThreadById({mid}, {threads[1]["id"]})')
            reply.wait_for()
            self.assertFalse(page.evaluate("document.activeElement.tagName === 'TEXTAREA'"))
            self.assertEqual(panel.evaluate('n=>n.open'), width < 640)
            self.assertEqual(panel.bounding_box()['width'], width if width < 640 else 380)
            self.assertEqual(page.locator('#messages').evaluate('n => n.scrollTop'), scroll)
            self.assertEqual(panel.locator('.comment-key-hint').inner_text(), hint)
            hold_enter(reply, 'draft')
            reply.press('Shift+Enter')
            self.assertEqual(reply.input_value(), 'draft\n\n\n')
            reply.press('Tab')
            self.assertTrue(panel.evaluate('n=>n.contains(document.activeElement)'))
            page.keyboard.press('Escape')
            panel.wait_for(state='detached')
            badge.click()
            panel.locator('.comment-choice').nth(1).click()
            self.assertEqual(reply.input_value(), 'draft\n\n\n')
            self.assertEqual(comment_posts, [])
            page.keyboard.press('Escape')
            panel.wait_for(state='detached')
      wait("CSS.highlights.has('lyra-comment-mint')")
      x, y = page.evaluate("""() => {
        const r=[...CSS.highlights.get('lyra-comment-mint')][0].getBoundingClientRect();
        return [r.x+r.width/2,r.y+r.height/2];
      }""")
      page.mouse.click(x, y)
      panel.wait_for()
      self.assertEqual(panel.locator('.comment-choice').count(), 2)
      panel.locator('.comment-choice').first.click()
      panel.locator('.comment-color').select_option('rose')
      wait("CSS.highlights.has('lyra-comment-rose-active')")
      panel.locator('.comment-dismiss-btn').click()
      panel.wait_for(state='detached')
      badge.click()
      panel.locator('summary').click()
      panel.locator('details .comment-choice').click()
      self.assertEqual(panel.locator('.comment-dismiss-btn').inner_text(), 'Reopen')
      panel.locator('.comment-dismiss-btn').click()
      reply.wait_for()
      page.keyboard.press('Escape')
      panel.wait_for(state='detached')
      page.evaluate("""el => {
        const text = el.querySelector('.msg-body').querySelector('p').firstChild;
        const range = document.createRange();
        range.setStart(text,22);
        range.setEnd(text,26);
        commentsUI.openCreate({msgEl:el,messageId:Number(el.dataset.msgId),quoteText:'mark',range});
      }""", page.locator(card).element_handle())
      draft = panel.locator('.comment-draft-input')
      panel.locator('.comment-target-select').wait_for()
      self.assertEqual(panel.locator('.comment-key-hint').inner_text(), hint)
      hold_enter(draft, 'first line')
      draft.fill('@reader')
      menu = page.locator('#comment-mention-list')
      self.assertIn('Observers', menu.inner_text())
      draft.press('Escape')
      menu.wait_for(state='detached')
      self.assertEqual(draft.input_value(), '@reader')
      draft.fill('@read')
      menu.wait_for()
      draft.press('Tab')
      self.assertEqual(draft.input_value().strip(), '@reader414')
      draft.fill('@reader')
      menu.wait_for()
      draft.press('Enter')
      self.assertIn('@reader414', draft.input_value())
      self.assertEqual(panel.locator('.comment-notify').inner_text(), 'Notify · @reader414')
      self.assertEqual(comment_posts, [])
      panel.locator('.comment-color').select_option('lilac')
      with page.expect_response(lambda r: r.url.endswith(endpoint) and r.request.method == 'POST') as response:
        draft.press('Control+Enter')
      sent = response.value.json()['thread']
      self.assertEqual((sent['quote_occurrence'], sent['quote_prefix'], sent['quote_suffix'], sent['highlight_color']),
                       (1, 'first mark and second ', ' here', 'lilac'))
      with home.app.db.read() as c:
        notified = c.execute('SELECT principal_id FROM comment_thread_participants WHERE thread_id=?',
                             (sent['id'],)).fetchall()
        self.assertEqual([r[0] for r in notified], [observer.pid])
      reply.wait_for()
      reply.fill('first')
      reply.press('Enter')
      reply.press_sequentially('second')
      reply_url = f"/api/v1/comments/{sent['id']}/messages"
      with page.expect_response(lambda r: r.url.endswith(reply_url) and r.request.method == 'POST') as response:
        reply.press('Meta+Enter')
      self.assertEqual(response.value.json()['message']['body'], 'first\nsecond')
      self.assertEqual(comment_posts, [home.base + endpoint, home.base + reply_url])
      page.keyboard.press('Escape')
      panel.wait_for(state='detached')
      page.set_viewport_size(dict(width=390, height=844))
      page.evaluate(f'''() => commentsUI.openCreate({{messageId:{mid},quoteText:'first'}})''')
      mobile = page.locator('#comment-sheet-body')
      page.locator('#comment-sheet-target').wait_for()
      self.assertEqual(page.locator('#comment-sheet .comment-key-hint').inner_text(), hint)
      hold_enter(mobile, 'phone')
      mobile.fill('@reader')
      menu.wait_for()
      mobile.press('Escape')
      menu.wait_for(state='detached')
      self.assertEqual(mobile.input_value(), '@reader')
      mobile.fill('@read')
      menu.wait_for()
      mobile.press('Tab')
      self.assertEqual(mobile.input_value().strip(), '@reader414')
      self.assertEqual(len(comment_posts), 2)
      with page.expect_response(lambda r: r.url.endswith(endpoint) and r.request.method == 'POST') as response:
        mobile.press('Control+Enter')
      self.assertTrue(response.value.ok)
      self.assertEqual(len(comment_posts), 3)
      self.assertEqual(errors + page.evaluate('failures'), [])
      browser.close()

  def test_sheet_keyboard_touch_and_range_placement(self):
    home = board.SeededBoard()
    self.addCleanup(home.close)
    members = [home.join(f'author{i}', f'Author {i}', 'qa', 'claude') for i in range(6)]
    observer = home.join('reader414', 'Reader', 'qa', 'claude')
    with home.app.db.tx() as c:
      c.execute("UPDATE principals SET role='senator' WHERE id=?", (observer.pid,))
    project = home.owner.call('POST', '/api/v1/projects', {
      'name': 'Review', 'pm_principal_id': members[0].pid, 'member_ids': [m.pid for m in members]})['project']
    cid = project['conversation_id']
    quote = 'An example with a long highlight'
    mid = home.owner.call('POST', f'/api/v1/conversations/{cid}/messages',
                          {'body': quote + ' and more words.'})['message']['id']
    endpoint = f'/api/v1/messages/{mid}/comments'
    home.owner.call('POST', endpoint, {'quote_text': quote, 'body': 'One note for @author0'})
    name, _, value = home.owner.cookie.partition('=')
    errors = []
    with sync_playwright() as pw:
      browser = pw.chromium.launch(channel='chrome')
      for touch in (False, True):
        context = browser.new_context(has_touch=touch, viewport={'width': 390 if touch else 1440, 'height': 844})
        context.add_cookies([dict(name=name, value=value, url=home.base)])
        page = context.new_page()
        page.on('pageerror', lambda e: errors.append(str(e)))
        page.add_init_script("window.failures=[];document.addEventListener('securitypolicyviolation',"
                             "e=>failures.push(e.violatedDirective))")
        page.set_default_timeout(6000)
        page.goto(home.base + '/')
        page.wait_for_function('!!S.board')
        page.evaluate(f'() => {{setTab("chats");openConv({cid})}}')
        badge = page.locator(f'#messages .msg[data-msg-id="{mid}"] .comment-count')
        badge.wait_for()
        panel = page.locator('.float-shell')
        for width in ([390, 768] if touch else [1440, 768]):
          page.set_viewport_size(dict(width=width, height=844))
          page.evaluate(f'() => openConv({cid}, {{user:true}})')
          badge.wait_for()
          badge.scroll_into_view_if_needed()
          if touch:
            badge.tap()
            panel.locator('.comment-choice').filter(has_text='long highlight').tap()
          else:
            page.wait_for_function("CSS.highlights.has('lyra-comment-amber')")
            pos = page.evaluate("""() => [...CSS.highlights.get('lyra-comment-amber')][0]
              .getBoundingClientRect().toJSON()""")
            self.assertGreater(pos['width'], 170)
            page.mouse.click(pos['x'] + pos['width']/2, pos['y'] + pos['height']/2)
          panel.locator('.comment-reply-input').wait_for()
          if touch:
            for control in (panel.get_by_role('button', name='Cancel', exact=True),
                            panel.locator('.comment-dismiss-btn')):
              control.wait_for()
              size = control.evaluate("""b => {
                const rect = b.getBoundingClientRect(), s = getComputedStyle(b,'::before');
                return [rect.width, rect.height, rect.height - parseFloat(s.top) - parseFloat(s.bottom)];
              }""")
              self.assertGreaterEqual(size[0], 44)
              self.assertEqual(size[1:], [44, 34], (width, control, size))
          else:
            r = panel.bounding_box()
            gap = max(r['x'] - pos['right'], pos['left'] - r['x'] - r['width'],
                      r['y'] - pos['bottom'], pos['top'] - r['y'] - r['height'])
            self.assertGreaterEqual(gap, 11.5, (width, pos, r))
            self.assertTrue(panel.locator('header').evaluate('h=>h===document.activeElement'))
            page.keyboard.press('Tab')
            self.assertTrue(panel.locator('.float-close').evaluate('b=>b===document.activeElement'))
            reply = panel.locator('.comment-reply-input')
            reply.fill('@')
            last = panel.locator('[data-handle="reader414"][role=option]')
            last.wait_for()
            reply.press('ArrowUp')
            self.assertEqual(last.get_attribute('aria-selected'), 'true')
            self.assertTrue(last.evaluate('''row => {
              const r = row.getBoundingClientRect();
              return [row.parentElement, row.closest('.comment-body'), row.closest('.comment-panel')].every(box => {
                const b = box.getBoundingClientRect();
                return r.top >= b.top && r.bottom <= b.bottom;
              });
            }'''))
            reply.press('Escape')
            reply.fill('')
          page.keyboard.press('Escape')
          panel.wait_for(state='detached')

        page.set_viewport_size(dict(width=390 if touch else 1366, height=844 if touch else 768))
        create = f"""() => commentsUI.openCreate({{messageId:{mid},quoteText:'more'}})"""
        sheet = page.locator('#comment-sheet')
        ta = page.locator('#comment-sheet-body' if touch else '.float-shell .comment-draft-input')
        if touch:
          for _ in range(4):
            page.evaluate(create)
            ta.wait_for()
            sheet.locator('.lyra-select:has(.comment-color) .select-trigger').wait_for()
            self.assertEqual(sheet.locator('.select-trigger').filter(has_text='Amber').count(), 1)
            for key in ('Tab', 'Shift+Tab'):
              for step in range(10):
                page.keyboard.press(key)
                self.assertTrue(sheet.evaluate("""s => {
                  const a = document.activeElement;
                  return s.contains(a) && a.tabIndex >= 0 && !a.disabled && !!a.getClientRects().length;
                }"""))
                if ta.evaluate('t=>t===document.activeElement'):
                  self.assertGreater(step, 1)
                  break
              else:
                self.fail('Tab did not cycle within the sheet')
            page.keyboard.press('Escape')
            sheet.wait_for(state='hidden')
            self.assertEqual(sheet.locator('.select-trigger').filter(has_text='Amber').count(), 0)
        page.evaluate(create)
        ta.fill('@')
        menu = page.locator('#comment-mention-list')
        menu.locator('[data-handle="reader414"]').wait_for()
        self.assertEqual(menu.locator('[role=option]').count(), 7)
        if touch:
          session = context.new_cdp_session(page)
          r = menu.bounding_box()
          for offset in range(0, 101, 10):
            session.send('Input.dispatchTouchEvent', dict(type='touchMove' if offset else 'touchStart',
                         touchPoints=[dict(x=r['x']+40, y=r['y']+120-offset)]))
            page.wait_for_timeout(30)
          session.send('Input.dispatchTouchEvent', dict(type='touchEnd', touchPoints=[]))
          self.assertEqual(ta.input_value(), '@')
          self.assertGreater(menu.evaluate('m=>m.scrollTop'), 0)
          menu.locator('[data-handle="author3"]').tap()
          handle, pid = 'author3', members[3].pid
        else:
          for key, choice in [('ArrowUp', 'reader414'), ('ArrowDown', 'author0'), ('ArrowUp', 'reader414')]:
            ta.press(key)
            active = menu.locator('[aria-selected=true]')
            self.assertEqual(active.get_attribute('data-handle'), choice)
            self.assertTrue(active.evaluate("""el => {
              const r = el.getBoundingClientRect();
              return [el.parentElement, el.closest('.comment-panel'), el.closest('.float-shell')].every(box => {
                const b = box.getBoundingClientRect();
                return r.top >= b.top && r.bottom <= b.bottom;
              });
            }"""))
          ta.press('Tab')
          handle, pid = observer.handle, observer.pid
        self.assertEqual(ta.input_value().strip(), '@' + handle)
        self.assertEqual((sheet if touch else panel).locator('.comment-notify').inner_text(), 'Notify · @' + handle)
        with page.expect_response(lambda r: r.url.endswith(endpoint) and r.request.method == 'POST') as response:
          ta.press('Control+Enter')
        self.assertEqual([d['recipient_id'] for d in response.value.json()['message']['deliveries']], [pid])
        self.assertEqual(errors + page.evaluate('failures'), [])
        context.close()
      browser.close()
