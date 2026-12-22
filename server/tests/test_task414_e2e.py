"""Task #414 / #418 browser contract, synthetic board and optional Playwright only."""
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

      def drag_float_to(target_w, target_h):
        p = panel.bounding_box()
        g = panel.locator('.float-grip').bounding_box()
        sx = g['x'] + g['width'] / 2
        sy = g['y'] + g['height'] / 2
        page.mouse.move(sx, sy)
        page.mouse.down()
        page.mouse.move(sx + (target_w - p['width']), sy + (target_h - p['height']), steps=6)
        page.mouse.up()
        page.wait_for_timeout(60)
        got = panel.bounding_box()
        self.assertAlmostEqual(got['width'], target_w, delta=1.5, msg=got)
        self.assertAlmostEqual(got['height'], target_h, delta=1.5, msg=got)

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

      def check_guards(field, want_placeholder):
        self.assertEqual(field.get_attribute('placeholder'), want_placeholder)
        self.assertEqual(field.get_attribute('aria-keyshortcuts'), 'Control+Enter Meta+Enter')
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

      def hold_enter(field, text, want_placeholder):
        field.fill(text)
        page.keyboard.down('Enter')
        try:
          self.assertEqual(field.input_value(), text + '\n')
          page.keyboard.down('Enter')
        finally:
          page.keyboard.up('Enter')
        self.assertEqual(field.input_value(), text + '\n\n')
        check_guards(field, want_placeholder)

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
            # Task #418: single unified header, no legacy .comment-card-head, quote stripe without box.
            self.assertEqual(panel.locator('.comment-card-head').count(), 0)
            self.assertEqual(panel.locator('.comment-key-hint, .comment-notify, .comment-target-wrap, select.comment-color').count(), 0)
            self.assertEqual(panel.locator('.comment-back').count(), 0)
            self.assertEqual(panel.locator('> header').count(), 1)
            q_style = panel.locator('.comment-quote').evaluate("""q => {
              const cs = getComputedStyle(q);
              return { bg: cs.backgroundColor, blw: cs.borderLeftWidth, blc: cs.borderLeftColor };
            }""")
            self.assertEqual(q_style['bg'], 'rgba(0, 0, 0, 0)')
            self.assertEqual(q_style['blw'], '3px')
            # Send clears grip on desktop; single-line composer <= 76px on desktop.
            if width >= 640:
              prev_draft = reply.input_value()
              if prev_draft:
                reply.fill('')
              c_box = panel.locator('.comment-composer').bounding_box()
              self.assertLessEqual(c_box['height'], 76.5, (theme, width, c_box))
              s_box = panel.locator('.comment-send-btn').bounding_box()
              g_box = panel.locator('.float-grip').bounding_box()
              self.assertLessEqual(s_box['x'] + s_box['width'], g_box['x'] + 0.5, (s_box, g_box))
              # Keycap visible at default 380px float on fine pointer.
              self.assertTrue(panel.locator('kbd.comment-keycap').is_visible())
              if prev_draft:
                reply.fill(prev_draft)
            else:
              self.assertFalse(panel.locator('kbd.comment-keycap').is_visible())
              for sel in ('.float-close', '.comment-swatch', '.comment-dismiss', '.comment-jump', '.comment-send-btn'):
                r = panel.locator(sel).bounding_box()
                self.assertGreaterEqual(r['width'], 43.5, (width, sel, r))
                self.assertGreaterEqual(r['height'], 43.5, (width, sel, r))
            hold_enter(reply, 'draft', 'Reply\u2026')
            reply.press('Shift+Enter')
            self.assertEqual(reply.input_value(), 'draft\n\n\n')
            reply.press('Tab')
            self.assertTrue(panel.evaluate('n=>n.contains(document.activeElement)'))
            page.keyboard.press('Escape')
            panel.wait_for(state='detached')
            badge.click()
            panel.locator('.comment-choice').nth(1).click()
            # Opened from chooser -> header displays Back button.
            self.assertEqual(panel.locator('.comment-back').count(), 1)
            self.assertEqual(reply.input_value(), 'draft\n\n\n')
            self.assertEqual(comment_posts, [])
            panel.locator('.comment-back').click()
            panel.locator('.comment-choice').first.wait_for()
            page.keyboard.press('Escape')
            panel.wait_for(state='detached')

      # Swatch popover unclipped at minimum 240px shell height (resized via .float-grip).
      page.set_viewport_size(dict(width=1440, height=844))
      page.evaluate(f'() => commentsUI.openThreadById({mid}, {threads[1]["id"]})')
      reply.wait_for()
      drag_float_to(300, 240)
      # Narrowed to 300px -> keycap hides cleanly.
      self.assertFalse(panel.locator('kbd.comment-keycap').is_visible())
      panel.locator('.comment-swatch').click()
      sw_menu = panel.locator('.comment-swatch-menu')
      sw_menu.wait_for()
      self.assertTrue(sw_menu.evaluate("""m => {
        const r = m.getBoundingClientRect();
        return m.matches(':popover-open') && r.left >= 0 && r.top >= 0 && r.right <= innerWidth && r.bottom <= innerHeight;
      }"""))
      # Shift+Tab inside swatch menu closes it and restores focus to trigger (not Send).
      page.keyboard.press('Shift+Tab')
      sw_menu.wait_for(state='detached')
      self.assertTrue(panel.locator('.comment-swatch').evaluate('b => b === document.activeElement'))
      page.keyboard.press('Escape')
      panel.wait_for(state='detached')
      page.evaluate("() => sessionStorage.removeItem('lyra.comment.size')")

      # Regression #4834 Fix 1: Shift+Tab then Enter with recipient listbox open never sends (desktop & phone).
      for w in (1440, 390):
        page.set_viewport_size(dict(width=w, height=844))
        page.evaluate(f'() => commentsUI.openThreadById({mid}, {threads[1]["id"]})')
        reply.wait_for()
        reply.fill('Unsent popover draft')
        r_btn = panel.locator('button.comment-recipient')
        r_btn.click()
        r_menu = panel.locator('.comment-recipient-menu')
        r_menu.wait_for()
        self.assertTrue(r_menu.evaluate('m => m.matches(":popover-open")'))
        page.keyboard.press('Shift+Tab')
        r_menu.wait_for(state='detached')
        self.assertTrue(r_btn.evaluate('b => b === document.activeElement'), (w, 'focus returned to recipient'))
        page.keyboard.press('Enter')
        page.wait_for_timeout(120)
        self.assertEqual(comment_posts, [], (w, 'zero POST requests after Shift+Tab + Enter'))
        if r_menu.count():
          page.keyboard.press('Escape')
          r_menu.wait_for(state='detached')
          self.assertTrue(r_btn.evaluate('b => b === document.activeElement'))
        page.keyboard.press('Escape')
        panel.wait_for(state='detached')
      page.set_viewport_size(dict(width=1440, height=844))

      # Overlapping highlight click -> innermost thread directly (with Back) -> Back -> chooser -> Swatch -> Dismiss -> Reopen.
      wait("CSS.highlights.has('lyra-comment-mint') && CSS.highlights.has('lyra-comment-sky-under')")
      x, y = page.evaluate("""() => {
        const r=[...CSS.highlights.get('lyra-comment-mint')][0].getBoundingClientRect();
        return [r.x+r.width/2,r.y+r.height/2];
      }""")
      page.mouse.click(x, y)
      panel.wait_for()
      reply.wait_for()
      self.assertEqual(panel.locator('.comment-back').count(), 1)
      self.assertEqual(panel.locator('.comment-swatch').get_attribute('aria-label'), 'Highlight color: Mint')
      panel.locator('.comment-back').click()
      self.assertEqual(panel.locator('.comment-choice').count(), 2)
      panel.locator('.comment-choice').first.click()
      self.assertEqual(panel.locator('.comment-back').count(), 1)
      panel.locator('.comment-swatch').click()
      sw_menu.locator('[role="menuitemradio"][data-color="rose"]').click()
      wait("CSS.highlights.has('lyra-comment-rose-active')")
      self.assertEqual(panel.locator('.comment-swatch').get_attribute('aria-label'), 'Highlight color: Rose')
      panel.locator('.comment-dismiss').click()
      panel.wait_for(state='detached')
      badge.click()
      panel.locator('summary').click()
      panel.locator('details .comment-choice').click()
      self.assertEqual(panel.locator('.comment-dismiss').get_attribute('aria-label'), 'Reopen thread')
      self.assertEqual(panel.locator('.comment-dismissed-pill').inner_text(), 'Dismissed')
      panel.locator('.comment-dismiss').click()
      reply.wait_for()
      page.keyboard.press('Escape')
      panel.wait_for(state='detached')

      # Create flow on desktop: recipient chip button (no role="status") + polite live span + swatch menu.
      page.evaluate("""el => {
        const text = el.querySelector('.msg-body').querySelector('p').firstChild;
        const range = document.createRange();
        range.setStart(text,22);
        range.setEnd(text,26);
        commentsUI.openCreate({msgEl:el,messageId:Number(el.dataset.msgId),quoteText:'mark',range});
      }""", page.locator(card).element_handle())
      draft = panel.locator('.comment-draft-input')
      recip_btn = panel.locator('button.comment-recipient')
      recip_btn.wait_for()
      self.assertIsNone(recip_btn.get_attribute('role'))
      self.assertEqual(recip_btn.get_attribute('aria-haspopup'), 'listbox')
      hold_enter(draft, 'first line', 'Add comment\u2026')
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
      self.assertEqual(recip_btn.inner_text().replace('\u25be', '').strip(), 'Notify @reader414')
      self.assertEqual(recip_btn.get_attribute('aria-label'), 'Recipients: Notify @reader414')
      self.assertEqual(panel.locator('.comment-recipient-live[aria-live="polite"]').inner_text(), 'Notify @reader414')
      self.assertEqual(comment_posts, [])
      panel.locator('.comment-swatch').click()
      panel.locator('.comment-swatch-menu [role="menuitemradio"][data-color="lilac"]').click()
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

      # Phone #comment-sheet create flow: swatch popover inside modal dialog, recipient chip, 44px targets.
      page.set_viewport_size(dict(width=390, height=844))
      page.evaluate(f'''() => commentsUI.openCreate({{messageId:{mid},quoteText:'first'}})''')
      mobile = page.locator('#comment-sheet-body')
      sheet = page.locator('#comment-sheet')
      sheet.locator('button.comment-recipient').wait_for()
      sheet.locator('.comment-swatch').click()
      sheet_sw = sheet.locator('.comment-swatch-menu')
      sheet_sw.wait_for()
      self.assertTrue(sheet_sw.evaluate("""m => {
        const r = m.getBoundingClientRect();
        return m.matches(':popover-open') && r.left >= 0 && r.top >= 0 && r.right <= innerWidth && r.bottom <= innerHeight;
      }"""))
      page.keyboard.press('Escape')
      sheet_sw.wait_for(state='detached')
      for sel in ('.comment-swatch', '#comment-sheet-cancel', '#comment-sheet-send', 'button.comment-recipient'):
        r = sheet.locator(sel).bounding_box()
        self.assertGreaterEqual(r['width'], 43.5, (sel, r))
        self.assertGreaterEqual(r['height'], 43.5, (sel, r))
      hold_enter(mobile, 'phone', 'Add comment\u2026')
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
        for width in ([320, 390, 768] if touch else [1440, 768]):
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
            # Regression #4834 Fix 4: single-line touch composer <= 76px with 16px text & 44px hit / 34px/30px painted faces.
            comp_box = panel.locator('.comment-composer').bounding_box()
            self.assertLessEqual(comp_box['height'], 76.5, (width, comp_box))
            ta_fs = panel.locator('.comment-reply-input').evaluate('el => parseFloat(getComputedStyle(el).fontSize)')
            self.assertGreaterEqual(ta_fs, 16, (width, ta_fs))
            for control in (panel.locator('.comment-dismiss'), panel.locator('.comment-send-btn')):
              control.wait_for()
              size = control.evaluate("""b => {
                const rect = b.getBoundingClientRect(), s = getComputedStyle(b,'::before');
                return [rect.width, rect.height, rect.height - parseFloat(s.top) - parseFloat(s.bottom)];
              }""")
              self.assertGreaterEqual(size[0], 44)
              self.assertEqual(size[1:], [44, 34], (width, control, size))
            recip_size = panel.locator('button.comment-recipient').evaluate("""b => {
              const rect = b.getBoundingClientRect(), s = getComputedStyle(b,'::before');
              return [rect.width, rect.height, rect.height - parseFloat(s.top) - parseFloat(s.bottom)];
            }""")
            self.assertGreaterEqual(recip_size[0], 44)
            self.assertEqual(recip_size[1:], [44, 30], (width, recip_size))
            if width >= 640:
              overlap = panel.evaluate("""sh => {
                const s = sh.querySelector('.comment-send-btn').getBoundingClientRect();
                const g = sh.querySelector('.float-grip').getBoundingClientRect();
                const ow = Math.max(0, Math.min(s.right, g.right) - Math.max(s.left, g.left));
                const oh = Math.max(0, Math.min(s.bottom, g.bottom) - Math.max(s.top, g.top));
                const corner = document.elementFromPoint(s.right - 1, s.bottom - 1);
                const edge = document.elementFromPoint(s.right - 1, s.top + s.height / 2);
                const innerCorner = document.elementFromPoint(s.right - 2, s.bottom - 2);
                return { area: ow * oh, sRight: s.right, gLeft: g.left,
                         cornerIsGrip: !!(corner && corner.closest('.float-grip')),
                         hitIsSend: !!(edge && edge.closest('.comment-send-btn') && innerCorner && innerCorner.closest('.comment-send-btn')) };
              }""")
              self.assertEqual(overlap['area'], 0, (width, overlap))
              self.assertLessEqual(overlap['sRight'], overlap['gLeft'], (width, overlap))
              self.assertFalse(overlap['cornerIsGrip'], (width, overlap))
              self.assertTrue(overlap['hitIsSend'], (width, overlap))
              self.assertTrue(panel.evaluate("""sh => {
                const s = sh.querySelector('.comment-send-btn').getBoundingClientRect();
                const c1 = document.elementFromPoint(s.right - 1, s.bottom - 1);
                const c2 = document.elementFromPoint(s.right - 2, s.bottom - 2);
                return !!(c1 && c1.closest('.comment-send-btn') && c2 && c2.closest('.comment-send-btn'));
              }"""), (width, 'corners (right-1,bottom-1) and (right-2,bottom-2) hit Send'))
              s_box = panel.locator('.comment-send-btn').bounding_box()
              page.touchscreen.tap(s_box['x'] + s_box['width'] - 2, s_box['y'] + s_box['height'] / 2)
              panel.locator('.comment-form-error').wait_for()
              self.assertIn('Write a reply', panel.locator('.comment-form-error').inner_text())
              panel.locator('.comment-form-error').evaluate('e => { e.hidden = true; e.textContent = ""; }')
              page.touchscreen.tap(s_box['x'] + s_box['width'] - 2, s_box['y'] + s_box['height'] - 2)
              panel.locator('.comment-form-error').wait_for()
              self.assertIn('Write a reply', panel.locator('.comment-form-error').inner_text())
          else:
            r = panel.bounding_box()
            gap = max(r['x'] - pos['right'], pos['left'] - r['x'] - r['width'],
                      r['y'] - pos['bottom'], pos['top'] - r['y'] - r['height'])
            self.assertGreaterEqual(gap, 11.5, (width, pos, r))
            self.assertTrue(panel.locator('header').evaluate('h=>h===document.activeElement'))
            page.keyboard.press('Tab')
            self.assertTrue(panel.locator('.comment-swatch').evaluate('b=>b===document.activeElement'))
            # Recipient listbox opens/selects/escapes cleanly inside float-shell.
            panel.locator('button.comment-recipient').click()
            rm = panel.locator('.comment-recipient-menu')
            rm.wait_for()
            self.assertTrue(rm.evaluate('m => m.matches(":popover-open")'))
            page.keyboard.press('Escape')
            rm.wait_for(state='detached')
            self.assertTrue(panel.locator('button.comment-recipient').evaluate('b=>b===document.activeElement'))
            # Regression #4834 Fix 3: mention popover keeps active row visible even at 300x240 min size.
            if width == 768:
              p = panel.bounding_box()
              g = panel.locator('.float-grip').bounding_box()
              sx, sy = g['x'] + g['width'] / 2, g['y'] + g['height'] / 2
              page.mouse.move(sx, sy)
              page.mouse.down()
              page.mouse.move(sx + (300 - p['width']), sy + (240 - p['height']), steps=6)
              page.mouse.up()
              page.wait_for_timeout(60)
            main_scroll_before = page.locator('#messages').evaluate('n => n.scrollTop')
            reply = panel.locator('.comment-reply-input')
            reply.fill('@')
            m_pop = panel.locator('#comment-mention-list')
            last = panel.locator('[data-handle="reader414"][role=option]')
            last.wait_for()
            self.assertTrue(m_pop.evaluate('m => m.matches(":popover-open")'))
            for key, want_h in (('ArrowUp', 'reader414'), ('ArrowDown', 'author0'), ('ArrowUp', 'reader414')):
              reply.press(key)
              active = m_pop.locator('[aria-selected="true"]')
              self.assertEqual(active.get_attribute('data-handle'), want_h)
              self.assertTrue(active.evaluate('''row => {
                const r = row.getBoundingClientRect();
                const mb = row.parentElement.getBoundingClientRect();
                const cx = r.left + r.width / 2, cy = r.top + r.height / 2;
                const hit = document.elementFromPoint(cx, cy);
                return r.top >= mb.top - 0.5 && r.bottom <= mb.bottom + 0.5
                  && r.top >= 0 && r.bottom <= innerHeight && r.left >= 0 && r.right <= innerWidth
                  && !!(hit && row.contains(hit));
              }'''), (width, key, want_h))
            self.assertEqual(page.locator('#messages').evaluate('n => n.scrollTop'), main_scroll_before)
            reply.press('Escape')
            m_pop.wait_for(state='detached')
            self.assertTrue(panel.is_visible())
            reply.fill('')
            if width == 768:
              page.evaluate("() => sessionStorage.removeItem('lyra.comment.size')")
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
            sw = sheet.locator('.comment-swatch')
            sw.wait_for()
            self.assertEqual(sw.get_attribute('aria-label'), 'Highlight color: Amber')
            for key in ('Tab', 'Shift+Tab'):
              for step in range(10):
                page.keyboard.press(key)
                self.assertTrue(sheet.evaluate("""s => {
                  const a = document.activeElement;
                  return s.contains(a) && a.tabIndex >= 0 && !a.disabled && !!a.getClientRects().length;
                }"""))
                if ta.evaluate('t=>t===document.activeElement'):
                  self.assertGreater(step, 0)
                  break
              else:
                self.fail('Tab did not cycle within the sheet')
            page.keyboard.press('Escape')
            sheet.wait_for(state='hidden')
            self.assertEqual(sheet.locator('.comment-swatch').count(), 0)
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
              const mb = el.parentElement.getBoundingClientRect();
              const hit = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
              return r.top >= mb.top - 0.5 && r.bottom <= mb.bottom + 0.5
                && r.top >= 0 && r.bottom <= innerHeight && r.left >= 0 && r.right <= innerWidth
                && !!(hit && el.contains(hit));
            }"""))
          ta.press('Tab')
          handle, pid = observer.handle, observer.pid
        self.assertEqual(ta.input_value().strip(), '@' + handle)
        self.assertEqual((sheet if touch else panel).locator('.comment-recipient-live').inner_text(), 'Notify @' + handle)
        with page.expect_response(lambda r: r.url.endswith(endpoint) and r.request.method == 'POST') as response:
          ta.press('Control+Enter')
        self.assertEqual([d['recipient_id'] for d in response.value.json()['message']['deliveries']], [pid])
        self.assertEqual(errors + page.evaluate('failures'), [])
        context.close()
      browser.close()

  def test_stream_scroll_to_bottom_and_preserve_history(self):
    """Owner addendum #25031: auto-scroll .comment-messages on load & submit; preserve scrolled-up history on SSE."""
    home = board.SeededBoard()
    self.addCleanup(home.close)
    home.seed()
    cid = home.task_conv
    for i in range(18):
      home.owner.call('POST', f'/api/v1/conversations/{cid}/messages', {'body': f'History message {i}'})
    parent = home.owner.call('POST', f'/api/v1/conversations/{cid}/messages',
                             {'body': 'Parent message with overflowing comment thread'})['message']
    mid = parent['id']
    created = home.owner.call('POST', f'/api/v1/messages/{mid}/comments',
                              {'quote_text': 'overflowing comment thread', 'body': 'Comment 0'})
    tid = created['thread']['id']
    for i in range(1, 14):
      home.owner.call('POST', f'/api/v1/comments/{tid}/messages',
                      {'body': f'Comment line {i} with enough detail to wrap vertically across lines in the stream.'})
    name, _, value = home.owner.cookie.partition('=')
    with sync_playwright() as pw:
      browser = pw.chromium.launch(channel='chrome')
      context = browser.new_context(viewport={'width': 1440, 'height': 900})
      context.add_cookies([dict(name=name, value=value, url=home.base)])
      page = context.new_page()
      errors = []
      page.on('pageerror', lambda e: errors.append(str(e)))
      def wait_js(predicate):
        deadline = time.monotonic() + 8
        while not page.evaluate(predicate):
          self.assertLess(time.monotonic(), deadline, (predicate, errors))
          page.wait_for_timeout(40)

      page.goto(home.base + '/')
      wait_js('!!S.board')
      page.evaluate(f'() => {{setTab("chats");openConv({cid})}}')
      badge = page.locator(f'#messages .msg[data-msg-id="{mid}"] .comment-count')
      badge.wait_for()
      main_scroll_before = page.locator('#messages').evaluate('n => n.scrollTop')

      # 1. Initial thread open/load scrolls .comment-messages to bottom & shows hairline divider.
      badge.click()
      stream = page.locator('.float-shell .comment-messages')
      stream.wait_for()
      wait_js("document.querySelectorAll('.float-shell .comment-msg').length === 14")
      page.wait_for_timeout(120)
      init_state = stream.evaluate("""el => ({
        st: el.scrollTop, ch: el.clientHeight, sh: el.scrollHeight,
        scrollable: el.classList.contains('is-scrollable'),
        mainTop: document.getElementById('messages').scrollTop,
      })""")
      self.assertGreater(init_state['sh'], init_state['ch'] + 40, init_state)
      self.assertTrue(init_state['scrollable'], init_state)
      self.assertGreaterEqual(init_state['st'] + init_state['ch'], init_state['sh'] - 2, init_state)
      self.assertEqual(init_state['mainTop'], main_scroll_before)

      # 2. User scrolls up to read earlier history; passive SSE reply must NOT yank down.
      stream.evaluate('el => { el.scrollTop = 20; }')
      page.wait_for_timeout(60)
      pinned_up = stream.evaluate('el => el.scrollTop')
      self.assertEqual(pinned_up, 20)
      home.agents['dario'].call('POST', f'/api/v1/comments/{tid}/messages', {'body': 'Incoming SSE note while scrolled up'})
      wait_js("document.querySelectorAll('.float-shell .comment-msg').length === 15")
      page.wait_for_timeout(120)
      after_sse = stream.evaluate('el => ({ st: el.scrollTop, mainTop: document.getElementById("messages").scrollTop })')
      self.assertLessEqual(abs(after_sse['st'] - 20), 2, after_sse)
      self.assertEqual(after_sse['mainTop'], main_scroll_before)

      # 3. Submitting own reply ALWAYS scrolls .comment-messages to bottom, keeping #messages untouched.
      reply = page.locator('.float-shell .comment-reply-input')
      reply.fill('Brand new own reply at the bottom')
      with page.expect_response(lambda r: r.url.endswith(f'/api/v1/comments/{tid}/messages') and r.request.method == 'POST'):
        page.locator('.float-shell .comment-send-btn').click()
      wait_js("document.querySelectorAll('.float-shell .comment-msg').length === 16")
      page.wait_for_timeout(120)
      after_send = stream.evaluate("""el => {
        const last = el.lastElementChild.getBoundingClientRect();
        const box = el.getBoundingClientRect();
        return {
          st: el.scrollTop, ch: el.clientHeight, sh: el.scrollHeight,
          lastVisible: last.bottom <= box.bottom + 2 && last.top >= box.top - 2,
          mainTop: document.getElementById('messages').scrollTop,
        };
      }""")
      self.assertGreaterEqual(after_send['st'] + after_send['ch'], after_send['sh'] - 2, after_send)
      self.assertTrue(after_send['lastVisible'], after_send)
      self.assertEqual(after_send['mainTop'], main_scroll_before)
      self.assertEqual(errors, [])
      browser.close()

  def test_compact_float_and_phone_keyboard(self):
    """Regression #4834 Fix 2: Send stays reachable at 300x240 float (reply/draft/resize) & 180px phone keyboard."""
    home = board.SeededBoard()
    self.addCleanup(home.close)
    home.seed()
    cid = home.task_conv
    parent = home.owner.call('POST', f'/api/v1/conversations/{cid}/messages',
                             {'body': 'Parent message for compact float and phone keyboard QA.'})['message']
    mid = parent['id']
    created = home.owner.call('POST', f'/api/v1/messages/{mid}/comments',
                              {'quote_text': 'compact float and phone keyboard QA', 'body': 'First note'})
    tid = created['thread']['id']
    for i in range(1, 10):
      home.owner.call('POST', f'/api/v1/comments/{tid}/messages',
                      {'body': f'Overflow note {i} with enough content to scroll the thread stream.'})
    name, _, value = home.owner.cookie.partition('=')
    with sync_playwright() as pw:
      browser = pw.chromium.launch(channel='chrome')
      errors = []

      # 1. Desktop 300x240: 7-line reply grown at 420px then shrunk via .float-grip -> 240px, plus 7-line draft at 300x240.
      ctx = browser.new_context(viewport={'width': 1440, 'height': 844})
      ctx.add_cookies([dict(name=name, value=value, url=home.base)])
      page = ctx.new_page()
      page.on('pageerror', lambda e: errors.append(str(e)))
      def wait_js(p, pred):
        deadline = time.monotonic() + 8
        while not p.evaluate(pred):
          self.assertLess(time.monotonic(), deadline, (pred, errors))
          p.wait_for_timeout(40)

      page.goto(home.base + '/')
      wait_js(page, '!!S.board')
      page.evaluate(f'() => {{setTab("chats");openConv({cid})}}')
      badge = page.locator(f'#messages .msg[data-msg-id="{mid}"] .comment-count')
      badge.wait_for()
      badge.click()
      panel = page.locator('.float-shell')
      reply = panel.locator('.comment-reply-input')
      reply.wait_for()
      wait_js(page, "document.querySelectorAll('.float-shell .comment-msg').length === 10")
      page.wait_for_timeout(100)
      reply.fill('\n'.join(f'Line {i}' for i in range(1, 8)))
      p0 = panel.bounding_box()
      g0 = panel.locator('.float-grip').bounding_box()
      sx, sy = g0['x'] + g0['width'] / 2, g0['y'] + g0['height'] / 2
      page.mouse.move(sx, sy)
      page.mouse.down()
      page.mouse.move(sx + (300 - p0['width']), sy + (240 - p0['height']), steps=6)
      page.mouse.up()
      page.wait_for_timeout(100)
      r_state = panel.evaluate("""sh => {
        const sr = sh.getBoundingClientRect();
        const ta = sh.querySelector('.comment-reply-input');
        const btn = sh.querySelector('.comment-send-btn');
        const br = btn.getBoundingClientRect();
        const stream = sh.querySelector('.comment-messages');
        const hit = document.elementFromPoint(br.left + br.width / 2, br.top + br.height / 2);
        return {
          sw: sr.width, sh: sr.height,
          oy: ta.style.overflowY, taScroll: ta.scrollHeight, taClient: ta.clientHeight,
          btnInShell: br.top >= sr.top && br.bottom <= sr.bottom + 0.5 && br.right <= sr.right + 0.5,
          btnHit: !!(hit && btn.contains(hit)),
          st: stream.scrollTop, ch: stream.clientHeight, streamH: stream.scrollHeight,
        };
      }""")
      self.assertAlmostEqual(r_state['sw'], 300, delta=1.5, msg=r_state)
      self.assertAlmostEqual(r_state['sh'], 240, delta=1.5, msg=r_state)
      self.assertEqual(r_state['oy'], 'auto', r_state)
      self.assertGreater(r_state['taScroll'], r_state['taClient'], r_state)
      self.assertTrue(r_state['btnInShell'] and r_state['btnHit'], r_state)
      self.assertGreaterEqual(r_state['st'] + r_state['ch'], r_state['streamH'] - 2, r_state)

      # Draft create at persisted 300x240 with 7 lines keeps Send inside shell & clickable.
      page.keyboard.press('Escape')
      panel.wait_for(state='detached')
      page.evaluate(f"() => commentsUI.openCreate({{messageId:{mid},quoteText:'compact float'}})")
      draft = panel.locator('.comment-draft-input')
      draft.wait_for()
      draft.fill('\n'.join(f'Draft {i}' for i in range(1, 8)))
      page.wait_for_timeout(60)
      d_state = panel.evaluate("""sh => {
        const sr = sh.getBoundingClientRect();
        const ta = sh.querySelector('.comment-draft-input');
        const btn = sh.querySelector('.comment-send-btn');
        const br = btn.getBoundingClientRect();
        const hit = document.elementFromPoint(br.left + br.width / 2, br.top + br.height / 2);
        return {
          oy: ta.style.overflowY, taScroll: ta.scrollHeight, taClient: ta.clientHeight,
          btnInShell: br.top >= sr.top && br.bottom <= sr.bottom + 0.5 && br.right <= sr.right + 0.5,
          btnHit: !!(hit && btn.contains(hit)),
        };
      }""")
      self.assertEqual(d_state['oy'], 'auto', d_state)
      self.assertGreater(d_state['taScroll'], d_state['taClient'], d_state)
      self.assertTrue(d_state['btnInShell'] and d_state['btnHit'], d_state)
      ctx.close()

      # 2. Phone existing thread at 180px keyboard viewport (both resized 390x180 and iOS-style data-kb-fit="minimal").
      mctx = browser.new_context(has_touch=True, viewport={'width': 390, 'height': 844})
      mctx.add_cookies([dict(name=name, value=value, url=home.base)])
      mp = mctx.new_page()
      mp.on('pageerror', lambda e: errors.append(str(e)))
      mp.goto(home.base + '/')
      wait_js(mp, '!!S.board')
      mp.evaluate(f'() => {{setTab("chats");openConv({cid})}}')
      mp.locator(f'#messages .msg[data-msg-id="{mid}"] .comment-count').wait_for()
      mp.locator(f'#messages .msg[data-msg-id="{mid}"] .comment-count').tap()
      mp.locator('.float-shell .comment-reply-input').wait_for()
      wait_js(mp, "document.querySelectorAll('.float-shell .comment-msg').length === 10")
      # Simulate iOS Safari minimal keyboard (layout 844px, visual 180px)
      mp.evaluate("""() => {
        const root = document.documentElement;
        root.dataset.kb = '1';
        root.dataset.kbFit = 'minimal';
        root.style.setProperty('--app-h', '180px');
        root.style.setProperty('--app-top', '0px');
        window.dispatchEvent(new Event('lyra:kb'));
      }""")
      mp.wait_for_timeout(80)
      mta = mp.locator('.float-shell .comment-reply-input')
      for text, expect_scroll in (('One line', False), ('\n'.join(f'P{i}' for i in range(1, 6)), True)):
        mta.fill(text)
        mp.wait_for_timeout(60)
        ms = mp.evaluate("""() => {
          const sh = document.querySelector('.float-shell');
          const ta = sh.querySelector('.comment-reply-input');
          const btn = sh.querySelector('.comment-send-btn');
          const br = btn.getBoundingClientRect();
          const hit = document.elementFromPoint(br.left + br.width / 2, br.top + br.height / 2);
          return {
            top: br.top, bottom: br.bottom,
            hit: !!(hit && btn.contains(hit)),
            oy: ta.style.overflowY, sh: ta.scrollHeight, ch: ta.clientHeight,
          };
        }""")
        self.assertGreaterEqual(ms['top'], -0.5, (text, ms))
        self.assertLessEqual(ms['bottom'], 180.5, (text, ms))
        self.assertTrue(ms['hit'], (text, ms))
        if expect_scroll:
          self.assertEqual(ms['oy'], 'auto', ms)
          self.assertGreater(ms['sh'], ms['ch'], ms)
      with mp.expect_response(lambda r: r.url.endswith(f'/api/v1/comments/{tid}/messages') and r.request.method == 'POST'):
        mp.locator('.float-shell .comment-send-btn').tap()
      wait_js(mp, "document.querySelectorAll('.float-shell .comment-msg').length === 11")
      # Also verify actual 390x180 viewport height keeps Send visible and clickable.
      mp.set_viewport_size(dict(width=390, height=180))
      mp.evaluate("""() => {
        const root = document.documentElement;
        delete root.dataset.kb;
        delete root.dataset.kbFit;
        root.style.removeProperty('--app-h');
        root.style.removeProperty('--app-top');
        window.dispatchEvent(new Event('lyra:kb'));
      }""")
      mp.wait_for_timeout(80)
      mta.fill('\n'.join(f'V{i}' for i in range(1, 6)))
      mp.wait_for_timeout(60)
      vs = mp.evaluate("""() => {
        const btn = document.querySelector('.float-shell .comment-send-btn');
        const br = btn.getBoundingClientRect();
        const hit = document.elementFromPoint(br.left + br.width / 2, br.top + br.height / 2);
        return { top: br.top, bottom: br.bottom, hit: !!(hit && btn.contains(hit)) };
      }""")
      self.assertGreaterEqual(vs['top'], -0.5, vs)
      self.assertLessEqual(vs['bottom'], 180.5, vs)
      self.assertTrue(vs['hit'], vs)
      self.assertEqual(errors, [])
      mctx.close()
      browser.close()
