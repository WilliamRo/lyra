# =============================================================================
# test_board_e2e.py: The wired v2 board end to end in headless Chrome
# (opt-in: LYRA_BROWSER_TESTS=1). Each test seeds a real Lyra server through
# the public API (tests/js/qa_board.py), serves the board with its live CSP
# through a sign-in proxy, and drives it over the DevTools pipe (tests/js/cdp.py):
#   - desktop 1440x900 and phone 390x844 (touch, DPR 2) feature probes
#     (tests/js/qa/probe.js): Needs you, honest status chips, hold, context
#     rings, host aliases (right-click), pools, collapsible and resizable
#     sidebar, theme switch, live agent bubble, receipts, Cancel, delivery
#     Details, draft images, projects and tasks (cancelled, blocked reason,
#     versions), Senate with Server Storage cleanup, notifications toggle,
#     shortcuts (Ctrl+K, N, X, H, Alt+arrows), SSE reconnect banner
#   - Round 1 fixes: task CAS conflicts with an intervening refresh, board then
#     conversations then events on load, resync after a reset with a failing
#     reload, a stalled /auth/me, Details races, draft images (404, transient,
#     mid-upload navigation), Retry with a new attempt, claim-before-cancel 409,
#     sidebar clamp and Projects split, theme-aware markdown colors, a11y
#   - Round 2: pending uploads across A -> B -> A, one refresh batch with board and
#     conversation events, a failed first snapshot, the reset cursor and transcript
#     retries, a hung reconnect (watchdog), task dialog generations, 401 sign-out
#   - Round 3: a late reconnect snapshot released after a newer message never
#     overwrites the transcript or the conversation list
#   - Stage 4A: pool quota bars (primary and 5 h), no Chat buttons (middle-click
#     to chat), chevron cards, rail contrast in both themes, thumbnail reference
#     insert and the 10 MB cap, Direct Message / DM Between Agents groups (owner-
#     only unread, collapsible, paged), the DM context menu with hide and unhide,
#     and composer height across tab switches, refreshes and reloads
#   - Wave 2: the bubble typography scale and callouts, question cards (validate,
#     keep focus through refreshes, submit as a reply, Answered after a reload,
#     malformed JSON as code), detached presence and the Wake control plane,
#     project and task group chats (badges, routing hint, @mention autocomplete,
#     per-recipient delivery, leader selector), and the Senate Servers tab (offline
#     map, synced list, filters, add/edit/delete, hidden on 403)
#   - Stage 4F: a 40-message thread opens on the newest 25, loads older pages
#     when scrolled to the top (one request, the reader stays in place), "#id"
#     chips and reply quotes jump to a window around the target (or into another
#     chat), "Back to latest", Search chat and messages in the quick switcher, and
#     trusted Tab keys (CDP) that never move focus except to pick an @mention
#   - zero page errors, console errors or CSP violations (except failures the
#     probe injected on purpose), and no element that crosses its container
#   - visual QA screenshots in light and dark (kept when LYRA_QA_SHOTS=<dir>)
# =============================================================================

import hashlib
import json
import os
import re
from pathlib import Path
import shutil
import sys
import tempfile
import time
import unittest

JS = Path(__file__).resolve().parent / 'js'
sys.path.insert(0, str(JS))

from cdp import Chrome, find_chrome  # noqa: E402
import qa_shots  # noqa: E402
from qa_board import PASSWORD, QAProxy, SeededBoard, png_bytes  # noqa: E402


SEED_ANSWERS = {
  'CSP rollout': ('**Answers: CSP rollout**\n- **Where should the new policy apply first?** Staging\n'
                  '- **Which reports do you want?** Violations\n- **Anything else?** _No answer_'),
  'Release branch': ('**Answers: Release branch**\n- **Rebase onto which branch?** main\n'
                     '- **Run which checks first?** Unit tests\n- **Note for the changelog:** _No answer_'),
}


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1' and find_chrome(),
                     'set LYRA_BROWSER_TESTS=1 with Chrome or Chromium installed')
class WiredBoardTests(unittest.TestCase):

  def setUp(self):
    self.board = SeededBoard().seed()
    self.proxy = QAProxy(self.board)
    self.addCleanup(self.board.close)
    self.addCleanup(self.proxy.close)

  def test_desktop_brand_double_click_toggles_fullscreen(self):
    chrome = Chrome().open_page(1440, 900)
    self.addCleanup(chrome.close)
    chrome.send('Page.addScriptToEvaluateOnNewDocument', {
      'source': "Object.defineProperty(navigator, 'maxTouchPoints', {get: () => 0})"})
    qa_shots._start(chrome, self.proxy.base)
    chrome.eval("window.brand = document.querySelector('.topbar .brand')")
    self.assertEqual(chrome.eval("brand.dataset.tip"), 'Double-click for full screen')
    self.assertFalse(chrome.eval("brand.hasAttribute('title') || document.querySelector('.login-brand').hasAttribute('data-tip')"))

    def click(count):
      left, top = chrome.eval("(() => { const rect = brand.querySelector('svg').getBoundingClientRect();"
                              " return [rect.left + rect.width / 2, rect.top + rect.height / 2]; })()")
      for kind in ('mousePressed', 'mouseReleased'):
        chrome.send('Input.dispatchMouseEvent', {'type': kind, 'x': left, 'y': top, 'button': 'left', 'clickCount': count})

    click(1)
    self.assertFalse(chrome.eval("!!document.fullscreenElement"))
    click(2)
    chrome.wait_for("document.fullscreenElement === document.documentElement && brand.dataset.tip === 'Exit full screen'")
    click(1)
    click(2)
    chrome.wait_for("!document.fullscreenElement && brand.dataset.tip === 'Double-click for full screen'")
    click(1)
    click(2)
    chrome.wait_for("!!document.fullscreenElement")
    chrome.eval("document.exitFullscreen()")
    chrome.wait_for("brand.dataset.tip === 'Double-click for full screen'")
    chrome.eval("""document.documentElement.requestFullscreen = () => {
      window.fullscreenDenied = true;
      return Promise.reject(new TypeError('Fullscreen unavailable'));
    }""")
    click(1)
    click(2)
    chrome.wait_for("window.fullscreenDenied && !document.fullscreenElement && brand.dataset.tip === 'Double-click for full screen'")
    self.assertEqual(chrome.console_problems(), [])

  def test_brand_fullscreen_api_and_webkit_fallback(self):
    for legacy, touch_points in ((False, 0), (True, 0), (False, 5)):
      with self.subTest(legacy=legacy, touch_points=touch_points):
        chrome = Chrome().open_page(1440, 900)
        try:
          setup = """
            const legacy = LEGACY, calls = [];
            window.fullscreenCalls = calls;
            Object.defineProperty(navigator, 'maxTouchPoints', {value: TOUCH_POINTS});
            if (legacy) {
              Object.defineProperty(Element.prototype, 'requestFullscreen', {value: undefined});
              Object.defineProperty(document, 'exitFullscreen', {value: undefined});
            }
            let current = null;
            const event = legacy ? 'webkitfullscreenchange' : 'fullscreenchange';
            Object.defineProperty(document, legacy ? 'webkitFullscreenElement' : 'fullscreenElement', {get: () => current});
            Element.prototype[legacy ? 'webkitRequestFullscreen' : 'requestFullscreen'] = function () {
              calls.push(this === document.documentElement ? 'enter' : 'wrong target');
              current = this;
              document.dispatchEvent(new Event(event));
            };
            document[legacy ? 'webkitExitFullscreen' : 'exitFullscreen'] = function () {
              calls.push('exit');
              current = null;
              document.dispatchEvent(new Event(event));
            };
          """
          source = setup.replace('LEGACY', json.dumps(legacy)).replace('TOUCH_POINTS', str(touch_points))
          chrome.send('Page.addScriptToEvaluateOnNewDocument', {'source': source})
          qa_shots._start(chrome, self.proxy.base)
          self.assertTrue(chrome.eval("matchMedia('(hover: hover) and (pointer: fine)').matches"))
          if touch_points:
            self.assertEqual(chrome.eval("navigator.maxTouchPoints"), touch_points)
            self.assertEqual(chrome.eval("""(() => {
              const brand = document.querySelector('.topbar .brand');
              brand.dispatchEvent(new MouseEvent('dblclick', {bubbles: true,
                sourceCapabilities: new InputDeviceCapabilities({firesTouchEvents: true})}));
              return [fullscreenCalls.slice(), brand.dataset.tip];
            })()"""), [[], 'Double-click for full screen'])
          toggle = """(() => { const logo = document.querySelector('.topbar .brand');
            logo.dispatchEvent(new MouseEvent('dblclick', {bubbles: true}));
            return [fullscreenCalls.slice(), logo.dataset.tip]; })()"""
          self.assertEqual(chrome.eval(toggle), [['enter'], 'Exit full screen'])
          self.assertEqual(chrome.eval(toggle), [['enter', 'exit'], 'Double-click for full screen'])
          self.assertEqual(chrome.console_problems(), [])
        finally:
          chrome.close()

  def test_touch_brand_has_no_fullscreen_gesture(self):
    for width in (390, 1200):
      with self.subTest(width=width):
        chrome = Chrome().open_page(width, 844, mobile=True, dpr=2)
        try:
          qa_shots._start(chrome, self.proxy.base)
          self.assertTrue(chrome.eval("navigator.maxTouchPoints > 0 && matchMedia('(pointer: coarse)').matches"))
          self.assertTrue(chrome.eval("""(() => {
            const brand = document.querySelector('.topbar .brand');
            let calls = 0;
            document.documentElement.requestFullscreen = () => { calls++; return Promise.resolve(); };
            brand.dispatchEvent(new MouseEvent('dblclick', {bubbles: true}));
            return calls === 0 && !brand.hasAttribute('data-tip') && !document.fullscreenElement;
          })()"""))
          self.assertEqual(chrome.console_problems(), [])
        finally:
          chrome.close()

  def test_tooltip_migration_after_board_interactions(self):
    c = Chrome().open_page(1440, 900)
    self.addCleanup(c.close)
    qa_shots._start(c, self.proxy.base)
    guard = "Array.from(document.querySelectorAll('[title]:not(iframe, abbr)'), e => e.outerHTML.slice(0,160))"
    self.assertEqual(c.eval(guard), [])
    self.open_chat(c, 'Dario')
    self.assertEqual(c.eval(guard), [])
    c.eval("""const starKey = document.querySelector('#messages .fav-btn').dataset.favKey;
      const star = () => document.querySelector('[data-fav-key="' + starKey + '"]');
      const was = star().dataset.tip; star().click()""")
    c.wait_for("star().dataset.tip !== was && star().dataset.tip === star().getAttribute('aria-label')")
    self.assertEqual(c.eval(guard), [])
    c.eval("document.querySelector('[data-group=provider]').click()")
    c.wait_for("!!document.querySelector('.qbar[data-reset-at]')", timeout=5)
    c.eval("""const bar = document.querySelector('.qbar[data-reset-at]'); bar.dataset.tip = '';
      paintResetCountdowns()""")
    self.assertTrue(c.eval("Boolean(bar.dataset.tip)"))
    self.assertEqual(c.eval(guard), [])
    c.eval("LyraImgPop.open('/static/favicon.svg')")
    c.wait_for("document.querySelector('#imgpop-dialog').open")
    self.assertEqual(c.eval(guard), [])
    c.eval("LyraImgPop.close(); document.querySelector('[data-tab=guests]').click()")
    c.wait_for("!document.querySelector('#pane-guests').hidden")
    self.assertEqual(c.eval(guard), [])
    self.board.seed_guests()
    guest_proxy = QAProxy(self.board, browser_auth=True)
    self.addCleanup(guest_proxy.close)
    g = self.guest_browser(guest_proxy.base, 390, 844, 'light')
    self.board_signin(g, 'alice')
    g.wait_for("!!document.querySelector('.conv-row')", timeout=8)
    self.assertEqual(g.eval(guard), [])

  def test_tooltip_lifecycle_and_native_title_fallback(self):
    c = Chrome().open_page(1440, 900)
    self.addCleanup(c.close)
    qa_shots._start(c, self.proxy.base)
    c.eval("""const tip = document.querySelector('#lyra-tip');
      const one = document.createElement('button'), two = document.createElement('button');
      one.title = 'Details'; two.textContent = 'Second'; two.dataset.tip = 'More about the second';
      two.setAttribute('aria-describedby', 'agents-title');
      const host = document.createElement('div'); host.append(one, two); document.body.prepend(host);
      host.style.position='fixed'; host.style.inset='10px auto auto 10px'; host.style.zIndex='80';
      const point = (el, type, pointerType='mouse') => el.dispatchEvent(new PointerEvent(type,{bubbles:true,pointerType}));
      const sleep = ms => new Promise(resolve => setTimeout(resolve, ms))""")
    self.assertTrue(c.eval("one.dataset.tip === 'Details' && one.getAttribute('aria-label') === 'Details' && !one.hasAttribute('title')"))
    result = c.eval("""(async () => {
      point(one, 'pointerover'); await sleep(230); const cold = tip.hidden;
      await sleep(300); const visible = !tip.hidden && tip.textContent === 'Details';
      point(one, 'pointerout'); await sleep(20); const grace = !tip.hidden;
      await sleep(120); const left = tip.hidden;
      point(two, 'pointerover'); await sleep(50);
      return [cold,visible,grace,left,!tip.hidden,two.getAttribute('aria-describedby')];
    })()""")
    self.assertEqual(result, [True, True, True, True, True, 'agents-title lyra-tip'])
    c.eval("two.title = '<em>Updated</em>'")
    c.wait_for("tip.textContent === '<em>Updated</em>' && !tip.querySelector('em')")
    c.eval("const menu = document.getElementById('notify-menu'); menu.hidden = false")
    c.wait_for("tip.hidden")
    self.assertEqual(c.eval("two.getAttribute('aria-describedby')"), 'agents-title')
    c.eval("point(two,'pointerover')")
    self.assertTrue(c.eval("tip.hidden"))
    c.eval("menu.hidden = true; point(two, 'pointerover')")
    c.wait_for("!tip.hidden")
    c.eval("two.remove()")
    c.wait_for("tip.hidden")
    c.eval("point(one, 'pointerover', 'touch')")
    self.assertTrue(c.eval("(async () => { await sleep(550); return tip.hidden })()"))
    c.send('Emulation.setTouchEmulationEnabled', {'enabled': True, 'maxTouchPoints': 5})
    self.assertTrue(c.eval("matchMedia('(hover: none)').matches"))
    c.eval("point(one, 'pointerover')")
    self.assertTrue(c.eval("(async () => { await sleep(550); return tip.hidden })()"))
    c.send('Emulation.setTouchEmulationEnabled', {'enabled': False})
    c.send('Emulation.setEmulatedMedia', {'features': [{'name': 'prefers-reduced-motion', 'value': 'reduce'}]})
    c.wait_for("!matchMedia('(hover: none)').matches && matchMedia('(prefers-reduced-motion: reduce)').matches", timeout=5)
    # Chrome delivers the media change at a rendering boundary. Let the tooltip handle it before hovering.
    c.eval("new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(() => resolve(true))))")
    c.eval("point(one, 'pointerover')")
    c.wait_for("!tip.hidden")
    self.assertTrue(c.eval("['--tip-dx','--tip-dy'].every(k=>getComputedStyle(tip).getPropertyValue(k).trim()==='0px')"))
    c.eval("point(one, 'pointerdown')")
    self.assertTrue(c.eval("tip.hidden"))

  def test_message_toolbar_clears_text_on_hover_and_keeps_touch_targets(self):
    for width, touch in ((390, False), (600, False), (959, False), (1440, False), (390, True), (1440, True)):
      with self.subTest(width=width, touch=touch):
        c = Chrome().open_page(width, 844, mobile=touch)
        try:
          qa_shots._start(c, self.proxy.base)
          self.open_chat(c, 'Dario')
          c.eval("""const body = () => [...document.querySelectorAll('#messages .msg-body')]
            .find(el => el.textContent.includes('wire the board and post screenshots'));
            const tools = () => body().closest('.bubble').querySelector('.msg-tools')""")
          c.wait_for("!!body()")
          media = '(pointer: coarse)' if touch else '(pointer: fine) and (hover: hover)'
          self.assertTrue(c.eval(f"innerWidth === {width} && matchMedia('{media}').matches"))
          point = c.eval("""(() => {
            body().scrollIntoView({block: 'center', behavior: 'instant'});
            const r = body().getBoundingClientRect();
            return {x: r.left + r.width / 2, y: r.top + r.height / 2};
          })()""")
          if touch:
            c.send('Input.dispatchTouchEvent', {'type': 'touchStart', 'touchPoints': [point]})
            c.send('Input.dispatchTouchEvent', {'type': 'touchEnd', 'touchPoints': []})
          else:
            c.send('Input.dispatchMouseEvent', {'type': 'mouseMoved', **point})
          for theme in ('light', 'dark'):
            with self.subTest(theme=theme):
              c.send('Emulation.setEmulatedMedia', {'features': [{'name': 'prefers-color-scheme', 'value': theme}]})
              c.wait_for(f"matchMedia('(prefers-color-scheme: {theme})').matches && tools().offsetHeight > 0"
                         " && getComputedStyle(tools()).opacity === '1'")
              box = c.eval("""(() => {
                const bar = tools(), rect = bar.getBoundingClientRect();
                const range = document.createRange();
                range.selectNodeContents(document.createTreeWalker(body(), NodeFilter.SHOW_TEXT).nextNode());
                const lines = range.getClientRects();
                return {height: rect.height, top: rect.top, bottom: rect.bottom,
                  firstLine: lines[0].top, lastLine: lines[lines.length - 1].bottom,
                  position: getComputedStyle(bar).position,
                  targets: [...bar.querySelectorAll('.msg-tool')].map(el => [el.offsetWidth, el.offsetHeight]),
                  overflow: document.documentElement.scrollWidth - document.documentElement.clientWidth};
              })()""")
              self.assertEqual(box['overflow'], 0)
              self.assertEqual(c.console_problems(), [])
              if touch:
                self.assertEqual(box['position'], 'static')
                self.assertGreaterEqual(box['top'], box['lastLine'])
                self.assertTrue(box['targets'])
                self.assertEqual(set(map(tuple, box['targets'])), {(44, 44)})
              else:
                self.assertEqual(box['position'], 'absolute')
                self.assertLessEqual(box['bottom'], box['firstLine'], box)
                self.assertLessEqual(box['height'], 34)
        finally:
          c.close()

  def test_tooltip_interaction_and_placement(self):
    # A narrow mouse viewport exercises hover independently of the touch suppression check.
    for width, height, theme in ((1440, 900, 'light'), (1440, 900, 'dark'),
                                 (960, 900, 'light'), (390, 844, 'light'), (390, 844, 'dark')):
      with self.subTest(width=width, theme=theme):
        c = Chrome().open_page(width, height)
        try:
          c.send('Emulation.setEmulatedMedia', {'features': [{'name': 'prefers-color-scheme', 'value': theme}]})
          qa_shots._start(c, self.proxy.base)
          self.open_chat(c, 'Dario')
          c.eval("""const tip = document.getElementById('lyra-tip');
            const search = () => document.querySelector('.conv-search-btn');
            const first = [...document.querySelectorAll('.rx-quick')].reverse().find(el => el.dataset.tip.startsWith('React with'));
            const mid = first.closest('[data-msg-id]').dataset.msgId;
            const findQuick = () => document.querySelector('[data-msg-id="' + mid + '"] .rx-quick');
            let quick;
            const rect = el => el.getBoundingClientRect();
            const center = el => {const r=rect(el); return [r.x+r.width/2, r.y+r.height/2]};
            first.scrollIntoView({block:'center', behavior:'instant'})""")
          def point(element):
            x, y = c.eval('center(' + element + ')')
            c.send('Input.dispatchMouseEvent', {'type': 'mouseMoved', 'x': x, 'y': y})
          def capture(name):
            dest = os.environ.get('LYRA_TOOLTIP_SHOTS')
            if dest and width != 960:
              time.sleep(.15)
              c.screenshot(str(Path(dest) / f'{name}-{width}-{theme}.png'))
          # The initial transcript refresh can replace every message node while the pointer is moving.
          # Reacquire only on actual replacement. A live trigger that fails to show still times out.
          for attempt in range(3):
            c.eval("quick = findQuick()")
            point("quick.closest('.bubble')")
            point("quick")
            c.wait_for("!quick.isConnected || (!tip.hidden && tip.textContent === quick.dataset.tip)", timeout=4)
            snapshot = c.eval("""quick.isConnected && !tip.hidden ? {
              side: tip.dataset.side, top: rect(quick.closest('.msg-tools')).top, bottom: rect(tip).bottom,
              described: quick.hasAttribute('aria-describedby')} : null""")
            if snapshot:
              break
          else:
            self.fail('The reaction toolbar kept being replaced before it could be measured')
          self.assertEqual(snapshot['side'], 'above')
          self.assertLessEqual(snapshot['bottom'], snapshot['top'])
          self.assertFalse(snapshot['described'])
          capture('react')
          point('search()')
          c.wait_for("!tip.hidden && tip.querySelector('kbd').textContent === 'F'")
          self.assertEqual(c.eval("tip.querySelector('span > span').textContent"), 'Search chat')
          self.assertTrue(c.eval("rect(tip).left >= 7.9 && rect(tip).right <= document.documentElement.clientWidth - 7.9"))
          capture('search')
          # Keyboard modality is established by a real key before moving focus.
          c.send('Input.dispatchMouseEvent', {'type': 'mouseMoved', 'x': 1, 'y': 1})
          self.board_key(c, 'Shift', 16)
          c.eval("search().focus()")
          c.wait_for("search().matches(':focus-visible') && !tip.hidden && search().getAttribute('aria-describedby')?.includes(tip.id)")
          capture('focus')
          self.board_key(c, 'Escape', 27)
          self.assertTrue(c.eval("tip.hidden && document.activeElement === search() && !search().hasAttribute('aria-describedby')"))
          self.assertEqual(c.console_problems(), [])
        finally:
          c.close()

  def test_select_groups_typeahead_form_values_and_viewport_edges(self):
    chrome = Chrome().open_page(360, 640)
    try:
      qa_shots._start(chrome, self.proxy.base)
      chrome.eval("""const f=document.createElement('form'); f.style.position='fixed'; f.style.bottom='8px';
        f.style.right='5px'; f.style.width='120px'; f.style.zIndex='100'; document.body.append(f);
        const field=document.createElement('select'); field.name='test-picker'; field.setAttribute('aria-label','Fixture');
        const group=document.createElement('optgroup'); group.label='Agents';
        for(const label of ['Alpha','Amber','Atlas','Beta','Zulu']) group.append(new Option(label,label));
        group.children[1].disabled=true; field.append(group); f.append(field); window.fixture=field;
        window.control=()=>fixture.parentNode.querySelector('.select-trigger');
        window.popupList=()=>document.querySelector('.select-menu'); true""")
      chrome.wait_for("!!control()")
      chrome.eval("control().click()")
      self.assertTrue(chrome.eval("""(()=>{const m=popupList(), b=m.getBoundingClientRect(), t=control().getBoundingClientRect();
        return b.bottom<=t.top && b.right<=innerWidth-8 && getComputedStyle(m.querySelector('.select-group-label')).fontSize==='11.5px' &&
          m.querySelector('[aria-disabled=true]').textContent==='Amber';})()"""))
      self.press(chrome, 'a', 'KeyA', 65, 'a')
      self.press(chrome, 't', 'KeyT', 84, 't')
      self.assertEqual(chrome.eval("document.getElementById(popupList().getAttribute('aria-activedescendant')).textContent"), 'Atlas')
      self.press(chrome, ' ', 'Space', 32, ' ')
      self.assertEqual(chrome.eval("new FormData(fixture.form).get(fixture.name)"), 'Atlas')
      chrome.eval("fixture.value='Zulu'; true")
      self.assertEqual(chrome.eval("control().dataset.tip"), 'Zulu')
      chrome.eval("control().click(); fixture.parentNode.querySelector('.select-trigger').blur(); document.body.dispatchEvent(new PointerEvent('pointerdown',{bubbles:true})); true")
      self.assertTrue(chrome.eval("!popupList()"))
      chrome.eval("""control().click(); document.getElementById('roster').dispatchEvent(new Event('scroll')); true""")
      self.assertTrue(chrome.eval("!popupList()"))
      chrome.eval("fixture.disabled=true; true")
      self.assertTrue(chrome.eval("control().disabled && !new FormData(fixture.form).has(fixture.name) && getComputedStyle(control()).cursor==='not-allowed'"))
      self.assertEqual(chrome.console_problems(), [])
    finally:
      chrome.close()

  def test_reselecting_task_status_preserves_version_and_keeps_dialog_closed(self):
    def saved_tasks():
      projects = self.board.owner.call('GET', '/api/v1/projects')['projects']
      return {t['id']: t for p in projects for t in p['tasks']}

    before = saved_tasks()
    chrome = Chrome().open_page(1440, 900)
    self.addCleanup(chrome.close)
    self.open_route_audit(chrome)
    chrome.eval("""window.statusChanges = [];
      document.addEventListener('change', e => {
        if (e.target.matches('.task select')) statusChanges.push(e.target.value);
      });
      window.statusButton = status => document.querySelector('.task.is-' + status + ' .select-trigger');
      window.menu = () => document.querySelector('.select-menu');
      true""")
    for status in ('open', 'blocked'):
      with self.subTest(status=status):
        task_id = chrome.eval(f"Number(statusButton('{status}').closest('.task').dataset.taskId)")
        chrome.eval(f"statusButton('{status}').click()")
        if status == 'open':
          chrome.eval("menu().querySelector('[aria-selected=true]').click()")
        else:
          self.press(chrome, 'Enter', 'Enter', 13, '')
        self.assertEqual(chrome.eval('statusChanges'), [])
        self.assertTrue(chrome.eval(f"!menu() && !document.querySelector('dialog[open]') && "
                                    f"document.activeElement === statusButton('{status}')"))
        self.assertEqual(saved_tasks()[task_id]['version'], before[task_id]['version'])

    open_id = chrome.eval("Number(statusButton('open').closest('.task').dataset.taskId)")
    chrome.eval("""const button = statusButton('open');
      const next = button.parentNode.querySelector('option[value=in_progress]');
      button.click();
      menu().querySelector('[data-index="' + next.index + '"]').click()""")
    chrome.wait_for(f"!!document.querySelector('.task.is-in_progress[data-task-id=\"{open_id}\"]')", timeout=5)
    self.assertEqual(chrome.eval('statusChanges'), ['in_progress'])
    saved = saved_tasks()[open_id]
    self.assertEqual((saved['status'], saved['version']), ('in_progress', before[open_id]['version'] + 1))
    self.assertEqual(chrome.console_problems(), [])

  def test_model_select_reanchors_across_a_real_board_refresh(self):
    chrome = Chrome().open_page(1440, 900)
    try:
      qa_shots._start(chrome, self.proxy.base)
      def catalog(models, revision=1):
        payload = json.dumps(json.dumps(dict(qa_shots.MODEL_CATALOG, models=models, updated_at=revision)))
        chrome.eval(f"fetch('/__qa/model?handle=dario&catalog=' + encodeURIComponent({payload})).then(r=>r.ok)")
      models = qa_shots.MODEL_CATALOG['models']
      catalog(models)
      chrome.eval("__qa.tab('agents'); __qa.qa('#roster .agent').find(a=>a.querySelector('.agent-name').textContent==='Dario').querySelector('.agent-main').click()")
      chrome.eval("""window.nativeModel=()=>document.querySelector('select[aria-label="Model for Dario"]');
        window.btn=()=>nativeModel()?.parentElement.querySelector('.select-trigger');
        window.list=()=>document.querySelector('.select-menu'); true""")
      chrome.wait_for("btn() && !btn().disabled")
      chrome.eval("btn().scrollIntoView({block:'center'}); true")
      chrome.eval("new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(()=>r(true))))")
      self.assertEqual(chrome.eval("btn().offsetHeight"), 32)
      chrome.eval("btn().focus()")
      self.press(chrome, 'ArrowUp', 'ArrowUp', 38, '')
      self.press(chrome, 'End', 'End', 35, '')
      chrome.eval("window.oldSelect=nativeModel(); window.original=nativeModel().value; true")
      catalog([dict(models[0], description='Updated catalog description'), *models[1:]], revision=2)
      chrome.wait_for("nativeModel() && oldSelect!==nativeModel()", timeout=6)
      self.assertTrue(chrome.eval("""list() && document.activeElement===list() && btn().getAttribute('aria-expanded')==='true' &&
        document.getElementById(list().getAttribute('aria-activedescendant')).textContent==='Model C' &&
        nativeModel().value===original && list().parentNode===document.body"""))
      self.press(chrome, 'Escape', 'Escape', 27, '')
      self.assertTrue(chrome.eval("!list() && document.activeElement===btn()"))
      self.press(chrome, 'Enter', 'Enter', 13, '')
      chrome.eval("window.noted=false; document.addEventListener('lyra-select-option-removed',()=>noted=true)")
      catalog([m for m in models if m['id'] != chrome.eval("original")])
      chrome.wait_for("!list() && noted")
      self.assertTrue(chrome.eval("document.activeElement===btn()"))
      self.assertEqual(chrome.console_problems(), [])
    finally:
      chrome.close()

  def test_select_dialog_keyboard_geometry_and_native_phone(self):
    for width, coarse in ((320, False), (360, False), (390, False), (390, True), (1440, False)):
      with self.subTest(width=width, coarse=coarse):
        chrome = Chrome().open_page(width, 900 if width == 1440 else 844, mobile=coarse)
        try:
          qa_shots._start(chrome, self.proxy.base)
          chrome.eval("openProjectDialog(projectById(" + str(self.board.project_id) + "))")
          chrome.wait_for("document.getElementById('project-dialog').open")
          chrome.eval("""window.sel = document.getElementById('pf-status');
            window.trigger = sel.parentElement.querySelector('.select-trigger');
            window.menu = () => document.querySelector('.select-menu');
            window.changes = 0; sel.addEventListener('change', () => changes++);
            trigger.scrollIntoView({block:'center'}); true""")
          chrome.eval("new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(()=>r(true))))")
          self.assertEqual(chrome.eval("trigger.offsetHeight"), 36 if width == 1440 else 44)
          self.assertTrue(chrome.eval("document.documentElement.scrollWidth <= innerWidth"))
          self.assertTrue(chrome.eval("document.querySelectorAll('select[id]').length === 10 && [...document.querySelectorAll('select')].every(s=>s.closest('.lyra-select'))"))
          if coarse:
            self.assertTrue(chrome.eval("""(() => { const b=trigger.getBoundingClientRect(); return matchMedia('(pointer:coarse)').matches &&
              document.elementFromPoint(b.x+b.width/2,b.y+b.height/2)===sel && sel.tabIndex===0 && trigger.tabIndex===-1; })()"""))
            x, y = chrome.eval("(()=>{const b=sel.getBoundingClientRect();return [b.x+b.width/2,b.y+b.height/2]})()")
            chrome.send('Input.dispatchTouchEvent', {'type': 'touchStart', 'touchPoints': [{'x': x, 'y': y}]})
            chrome.send('Input.dispatchTouchEvent', {'type': 'touchEnd', 'touchPoints': []})
            self.assertTrue(chrome.eval("!menu() && trigger.getAttribute('aria-expanded')==='false'"))
          else:
            self.press(chrome, 'Shift', 'ShiftLeft', 16, '')
            chrome.eval("trigger.focus()")
            self.assertEqual(chrome.eval("(()=>{const s=getComputedStyle(trigger);return [trigger.matches(':focus-visible'),s.outlineWidth,s.outlineOffset,s.boxShadow]})()"),
                             [True, '2px', '2px', 'none'])
            self.press(chrome, 'ArrowDown', 'ArrowDown', 40, '')
            chrome.wait_for("menu() && menu().parentNode===sel.closest('dialog')")
            self.assertTrue(chrome.eval("""(() => { const m=menu(), b=m.getBoundingClientRect(), s=m.querySelector('[aria-selected=true]');
              return b.left>=7.9 && b.right<=innerWidth-7.9 && b.top>=7.9 && b.bottom<=innerHeight-7.9 &&
                b.width>=Math.min(180,innerWidth-16) && b.width<=360 && b.height<=Math.min(320,innerHeight/2) &&
                getComputedStyle(m).overscrollBehaviorY==='contain' && document.elementFromPoint(b.x+b.width/2,b.y+8).closest('[role=listbox]')===m &&
                getComputedStyle(s,'::after').content.includes('✓') && s.offsetHeight>=32 && trigger.getAttribute('aria-controls')===m.id; })()"""))
            self.press(chrome, 'End', 'End', 35, '')
            self.press(chrome, 'Escape', 'Escape', 27, '')
            self.assertTrue(chrome.eval("!menu() && changes===0 && document.activeElement===trigger"))
            self.press(chrome, 'Enter', 'Enter', 13, '')
            self.press(chrome, 'End', 'End', 35, '')
            self.press(chrome, 'Enter', 'Enter', 13, '')
            self.assertTrue(chrome.eval("!menu() && changes===1 && sel.selectedIndex===sel.length-1 && trigger.dataset.tip===sel.selectedOptions[0].label"))
            self.press(chrome, ' ', 'Space', 32, ' ')
            self.press_tab(chrome)
            self.assertTrue(chrome.eval("!menu() && document.activeElement===trigger && sel.closest('dialog').open"))
          self.assertEqual(chrome.console_problems(), [])
        finally:
          chrome.close()

  def guest_browser(self, base, width, height, theme, path='/guest'):
    chrome = Chrome().open_page(width, height, mobile=width < 960)
    self.addCleanup(chrome.close)
    chrome.send('Emulation.setEmulatedMedia', {'features': [{'name': 'prefers-color-scheme', 'value': theme}]})
    chrome.navigate(base + path)
    chrome.wait_for("!document.querySelector('#login').hidden && document.activeElement.matches('#login-form input')", timeout=8)
    return chrome

  @staticmethod
  def board_click(chrome, selector):
    expr = json.dumps(selector)
    chrome.wait_for(f"document.querySelector({expr})?.getClientRects().length > 0", timeout=6)
    x, y = chrome.eval(f"""(() => {{
      const e = document.querySelector({expr}); e.scrollIntoView({{block:'center'}});
      const r = e.getBoundingClientRect(); return [r.x+r.width/2, r.y+r.height/2];
    }})()""")
    for kind in ('mousePressed','mouseReleased'):
      chrome.send('Input.dispatchMouseEvent', {'type':kind, 'x':x, 'y':y, 'button':'left', 'clickCount':1})

  @staticmethod
  def board_key(chrome, key, vk, modifiers=0):
    for kind in ('keyDown','keyUp'):
      chrome.send('Input.dispatchKeyEvent', {'type':kind, 'key':key, 'code':key, 'windowsVirtualKeyCode':vk,
                                             'modifiers':modifiers})

  def board_signin(self, chrome, username, password=PASSWORD, guest=True):
    chrome.eval("document.querySelector('#login-user').value=" + json.dumps(username)
                + ";document.querySelector('#login-pass').value=" + json.dumps(password))
    self.board_click(chrome, '#login-submit')
    role = 'guest' if guest else 'owner'
    chrome.wait_for(f"document.body.dataset.role === '{role}' && !document.querySelector('#main').hidden && "
                    "document.querySelector('#live').classList.contains('on')", timeout=8)

  def test_self_avatar_editor_and_shared_chat(self):
    fixture = self.board.seed_guests()
    owner = self.board.owner
    endpoint = '/api/v1/me/avatar'
    owner.call('PATCH', endpoint, {'display_name': 'William'})
    owner.call('POST', endpoint, raw=png_bytes(64, 64), headers={'Content-Type': 'image/png'})
    cid = fixture['task']['conversation_id']
    mid = owner.call('POST', f'/api/v1/conversations/{cid}/messages', {'body': 'Welcome to the shared task.'})['message']['id']
    proxy = QAProxy(self.board, browser_auth=True)
    self.addCleanup(proxy.close)
    for width, theme in ((1440,'light'), (1440,'dark'), (390,'light'), (390,'dark'), (360,'light'), (320,'dark')):
      for role in ('owner', 'guest'):
        with self.subTest(width=width, theme=theme, role=role):
          guest = role == 'guest'
          c = Chrome().open_page(width, 844 if width < 960 else 900, mobile=width < 960)
          try:
            c.send('Emulation.setEmulatedMedia', {'features': [{'name': 'prefers-color-scheme', 'value': theme}]})
            c.navigate(proxy.base + ('/guest' if guest else '/'))
            c.wait_for("document.activeElement.matches('#login-form input')")
            self.board_signin(c, 'alice' if guest else 'owner', guest=guest)
            chip = '#guest-identity'
            c.wait_for(f"!!document.querySelector('{chip} .is-{role}') && !!document.querySelector('.conv-row')")
            if guest:
              row = f'.conv-row[data-conv-id="{cid}"] .conv-main'
              self.board_click(c, row)
              c.wait_for(f"""!!document.querySelector('.msg[data-msg-id="{mid}"] > .avatar .is-owner')""")
              self.assertTrue(c.eval("document.querySelector('.group-stack .avatar')?.dataset.role === 'owner'"))
            self.assertEqual(c.eval("document.querySelector('#guest-identity').dataset.tip"),
                             ('Alice, guest' if guest else 'William, owner') + '. Change your avatar.')
            self.assertTrue(c.eval("document.documentElement.scrollWidth <= innerWidth + 1 && "
                                   "document.querySelector('.topbar').scrollWidth <= innerWidth + 1"))
            self.assertTrue(c.eval("Math.abs(document.querySelector('#guest-identity').getBoundingClientRect().y - "
                                   "document.querySelector('#logout').getBoundingClientRect().y) <= 8"))
            if width < 960:
              self.assertTrue(c.eval("document.querySelector('#guest-identity').offsetHeight>=44 && "
                                     "!document.querySelector('.me-name').offsetWidth"))
            def capture(view):
              out = os.environ.get('LYRA_AVATAR_SHOTS')
              if out and width in (390, 1440):
                Path(out).mkdir(parents=True, exist_ok=True)
                c.screenshot(Path(out) / f'{role}-{view}-{width}-{theme}.png')
            capture('chat' if guest else 'chip')
            c.eval("document.querySelector('#guest-identity').focus()")
            self.press(c, 'Enter', 'Enter', 13, '\r')
            c.wait_for("document.querySelector('#avatar-dialog').open")
            self.assertEqual(c.eval("document.querySelector('#avatar-dialog-title').textContent"), 'Your avatar')
            self.assertEqual(c.eval("document.querySelector('#av-name').disabled"), guest)
            self.assertEqual(c.eval("document.querySelector('#av-name-field').hidden"), guest)
            capture('dialog')
            self.board_key(c, 'Escape', 27)
            c.wait_for("document.activeElement.id === 'guest-identity'")
            if not guest and width == 1440 and theme == 'light':
              self.press(c, ' ', 'Space', 32, ' ')
              c.wait_for("document.querySelector('#avatar-dialog').open")
              root = c.send('DOM.getDocument', {'depth': 0})['root']['nodeId']
              field = c.send('DOM.querySelector', {'nodeId': root, 'selector': '#av-file'})['nodeId']
              image = JS / 'fixtures' / 'imgpop-1600x800.png'
              c.send('DOM.setFileInputFiles', {'nodeId': field, 'files': [str(image)]})
              c.wait_for("document.querySelector('#av-image-note').textContent === 'Picture updated.'")
              self.board_click(c, '#av-remove')
              self.board_click(c, '#av-colors [data-color="teal"]')
              c.eval("const name=document.querySelector('#av-name'); name.value='William R'; "
                     "name.dispatchEvent(new Event('input', {bubbles:true})); true")
              self.board_click(c, '#av-save')
              c.wait_for("document.querySelector('#guest-identity .me-name').textContent === 'William R' && "
                         "!document.querySelector('#guest-identity img') && !document.querySelector('#avatar-dialog').open")
              self.assertEqual(owner.call('GET', '/api/v1/board')['owner']['avatar'], {'color': 'teal'})
              owner.call('PATCH', endpoint, {'display_name': 'William', 'color': None})
              owner.call('POST', endpoint, raw=png_bytes(64, 64), headers={'Content-Type': 'image/png'})
            if guest and width == 1440 and theme == 'light':
              self.board_click(c, chip)
              self.board_click(c, '#av-icons [data-icon="leaf"]')
              self.board_click(c, '#av-save')
              c.wait_for("!document.querySelector('#avatar-dialog').open && "
                         "document.querySelector('#guest-identity .avatar-text')?.textContent === '❦'")
              owner.call('PATCH', endpoint, {'display_name': 'William updated'})
              c.wait_for("document.querySelector('.group-stack').getAttribute('aria-label').includes('William updated (owner)') && "
                         "document.querySelector('#messages').textContent.includes('William updated')")
              owner.call('PATCH', endpoint, {'display_name': 'William'})
          finally:
            c.close()

  def test_guest_workspace_phone_desktop_both_themes(self):
    fixture = self.board.seed_guests()
    proxy = QAProxy(self.board, browser_auth=True)
    self.addCleanup(proxy.close)
    partial = fixture['partial_project']['id']
    task = fixture['task']
    for width, height, theme in ((1440,900,'light'),(1440,900,'dark'),(390,844,'light'),(360,780,'dark'),(320,700,'dark')):
      with self.subTest(width=width, theme=theme):
        chrome = self.guest_browser(proxy.base, width, height, theme)
        self.board_signin(chrome, 'alice')
        chrome.wait_for("!!document.querySelector('.conv-row') && !!document.querySelector('.proj-card')", timeout=8)
        tabs = chrome.eval("Array.from(document.querySelectorAll('.tabs .tab')).filter(b=>b.getClientRects().length).map(b=>b.dataset.tab)")
        self.assertEqual(tabs, ['chats','projects'])
        self.assertTrue(chrome.eval("""['#pane-agents','#sidebar-toggle','#notifyToggle','#pane-senate','#pane-guests',
                                  '.conv-pin','#conv-menu','#compose-mode'].every(s=>!document.querySelector(s))"""))
        self.assertTrue(chrome.eval("document.querySelector('.shared-project-title').textContent.includes("
                                    + json.dumps(fixture['partial_project']['name']) + ")"))
        self.assertTrue(chrome.eval("getComputedStyle(document.querySelector('.shared-project-title')).fontSize === "
                                    "getComputedStyle(document.querySelector('.conv-row:not(.is-child) .conv-title')).fontSize"))
        self.board_click(chrome, '[data-tab=projects]')
        # A task-only guest has neither project action. The title gets both empty columns back.
        selector = f'.proj-card[data-project-id="{partial}"]'
        chrome.eval("var partialCard = document.querySelector(" + json.dumps(selector) + ")")
        self.assertFalse(chrome.eval("!!partialCard.querySelector('.fav-btn, .proj-chat')"))
        self.assertTrue(chrome.eval("Math.abs(partialCard.querySelector('.proj-card-top').offsetWidth - "
                                    "partialCard.querySelector('.count-bar').offsetWidth) <= 1"))
        self.board_click(chrome, f'.proj-card[data-project-id="{partial}"] .proj-card-main')
        chrome.wait_for("document.querySelector('.proj-detail').textContent.includes('Only the tasks shared with you')", timeout=5)
        self.assertFalse(chrome.eval("!!document.querySelector('.proj-detail select,.proj-detail .task-edit,.proj-detail .proj-chat')"))
        self.board_click(chrome, f'.task[data-task-id="{task["id"]}"] .task-history')
        chrome.wait_for("document.querySelector('#task-history-dialog').open && document.querySelector('#th-list').getAttribute('aria-busy')==='false'", timeout=6)
        self.board_key(chrome, 'Escape', 27)
        self.board_click(chrome, f'.task[data-task-id="{task["id"]}"] .task-chat')
        chrome.wait_for("!document.querySelector('#composer').hidden", timeout=6)
        post = json.dumps(f'Guest board check {width} {theme}')
        chrome.eval(f"const ta=document.querySelector('#compose-body');ta.value={post};ta.dispatchEvent(new Event('input'))")
        self.board_click(chrome, '#compose-send')
        chrome.wait_for(f"document.querySelector('#messages').textContent.includes({post})", timeout=8)
        self.assertFalse(chrome.eval("!!document.querySelector('#messages .dlv-row')"))
        self.assertTrue(chrome.eval("""[document.documentElement,...document.querySelectorAll('#main .pane,.topbar')]
          .every(e=>!e.clientWidth || e.scrollWidth<=e.clientWidth+1)"""))
        self.assertEqual([err for err in chrome.console_problems()
                          if not ('401 (Unauthorized)' in err and err.endswith('/api/v1/auth/me]'))], [])
    paths = [row['path'] for row in proxy.qa.log]
    self.assertFalse(any(p.startswith(('/api/v1/admin/','/api/v1/servers','/api/v1/usage')) for p in paths), paths)

  def test_guest_favorites_follow_live_grants_in_unified_shell(self):
    fixture = self.board.seed_guests()
    owner = self.board.owner
    proxy = QAProxy(self.board, browser_auth=True)
    self.addCleanup(proxy.close)
    chrome = self.guest_browser(proxy.base, 1440, 900, 'light')
    self.board_signin(chrome, 'alice')
    project = fixture['project']['id']
    partial = fixture['partial_project']['id']
    task = fixture['task']
    msg = owner.call('POST', f"/api/v1/conversations/{task['conversation_id']}/messages",
                     {'body': 'Scoped guest favorite'})['message']['id']
    self.board_click(chrome, '[data-tab=projects]')
    chrome.wait_for("!!document.querySelector('.proj-card > .fav-btn')")
    card = f'.proj-card[data-project-id="{partial}"]'
    self.assertFalse(chrome.eval(f"!!document.querySelector('{card} > .fav-btn')"))
    self.board_click(chrome, f'.proj-card[data-project-id="{project}"] > .fav-btn')
    self.board_click(chrome, card + ' .proj-card-main')
    row = f'.task[data-task-id="{task["id"]}"]'
    self.board_click(chrome, row + ' .fav-btn')
    self.board_click(chrome, row + ' .task-chat')
    message = f'.msg[data-msg-id="{msg}"]'
    chrome.wait_for(f"!!document.querySelector('{message} .msg-body')")
    chrome.eval(f"document.querySelector('{message} .msg-body').dispatchEvent(new MouseEvent('contextmenu', "
                "{bubbles:true,cancelable:true})),true")
    self.board_click(chrome, '#msg-menu [data-act=favorite]')
    chrome.wait_for("document.querySelector('.fav-count').textContent==='3'")
    self.board_click(chrome, '#fav-open')
    chrome.wait_for("document.querySelectorAll('#fav-dialog .fav-row').length===3")
    # An unstarred row remains available for Undo until its underlying grant goes away.
    self.board_click(chrome, '#fav-list [data-type=task] .fav-btn')
    chrome.wait_for("document.querySelector('.fav-count').textContent==='2'")
    gid = fixture['people']['alice'][1]['principal_id']
    owner.call('PATCH', f'/api/v1/admin/guests/{gid}', {'project_ids':[project], 'task_ids':[]})
    chrome.wait_for("document.querySelectorAll('#fav-list .fav-row').length===1 && "
                    "document.querySelector('#fav-list .fav-row').dataset.type==='project'")
    self.assertEqual(chrome.eval("document.querySelector('.fav-count').textContent"), '1')

  def test_guest_question_card_permissions_and_first_answer(self):
    fixture = self.board.seed_guests()
    proxy = QAProxy(self.board, browser_auth=True)
    self.addCleanup(proxy.close)
    c1, c2, c3 = [f'[data-msg-id="{fixture["cards"][k]}"] .md-q' for k in ('C1','C2','C3')]
    browsers = {}
    for user in ('owner','alice','bob'):
      chrome = self.guest_browser(proxy.base, 390 if user=='bob' else 1440, 844, 'dark' if user=='bob' else 'light',
                                   '/' if user=='owner' else '/guest')
      browsers[user] = chrome
      self.board_signin(chrome, user, guest=user!='owner')
      self.board_click(chrome, '[data-tab=projects]')
      self.board_click(chrome, f'.proj-card[data-project-id="{self.board.project_id}"] .proj-card-main')
      self.board_click(chrome, f'.proj-detail .task-chat[data-conv-id="{self.board.task_conv}"]')
      chrome.wait_for(f"!!document.querySelector('{c3}')",timeout=6)
      for selector, enabled in ((c1,user=='owner'),(c2,True),(c3,user!='bob')):
        data = chrome.eval(f"""(() => {{
          const c=document.querySelector('{selector}'), disabled=c.querySelector('.md-q-chip');
          const note=c.querySelector('.md-q-permission')?.textContent || '';
          const focus=Array.from(c.querySelectorAll('button,input,textarea,[tabindex]')).filter(e=>e.tabIndex>=0).length;
          if(disabled) disabled.click();
          return [c.classList.contains('is-active'),!!c.querySelector('.md-q-submit'),!!focus,note,
            disabled ? [getComputedStyle(disabled).pointerEvents,getComputedStyle(disabled).cursor,disabled.getAttribute('aria-disabled')] : null];
        }})()""")
        self.assertEqual(data[:3], [enabled]*3, (user,selector,data))
        if not enabled:
          self.assertEqual(data[4], ['none','default','true'])
        notes = {'owner':['','Guests can answer this card too.','Alice can answer this card too.'],
                 'alice':['The owner answers this card.','','You can answer this card.'],
                 'bob':['The owner answers this card.','','Alice answers this card.']}
        self.assertEqual(data[3],notes[user][(c1,c2,c3).index(selector)])
    alice = browsers['alice']
    self.board_click(alice, c3 + ' .md-q-opt')
    self.assertEqual(alice.eval(f"document.querySelector('{c3} .md-q-opt').getAttribute('aria-checked')"),'true')
    self.board_click(alice, c3 + ' .md-q-submit')
    for user, chrome in browsers.items():
      label='Answered by you' if user=='alice' else 'Answered by Alice'
      chrome.wait_for(f"document.querySelector('{c3} .md-q-state')?.textContent === '{label}'",timeout=10)
      self.assertFalse(chrome.eval(f"!!document.querySelector('{c3} .md-q-submit')"))

  def test_guest_composer_and_empty_grants(self):
    fixture = self.board.seed_guests()
    self.board.checkin('gem', images=True)
    proxy = QAProxy(self.board, browser_auth=True)
    self.addCleanup(proxy.close)
    c = self.guest_browser(proxy.base,1440,900,'light')
    self.board_signin(c,'no-grants')
    c.wait_for("document.querySelector('#conv-list').textContent.includes('No chats are shared with you yet.')")
    self.board_key(c,'k',75,modifiers=2)
    c.wait_for("document.querySelector('#qs-dialog').open")
    options=c.eval("document.querySelector('#qs-list').textContent")
    self.assertIn('Projects',options)
    self.assertNotIn('Senate',options)
    self.assertNotIn('Agents',options)
    c.send('Input.insertText',{'text':'Projects'})
    self.board_key(c,'Enter',13)
    c.wait_for("document.querySelector('[data-tab=projects]').getAttribute('aria-current')==='page'")
    self.assertIn('No projects are shared with you yet.',c.eval("document.querySelector('#projects').textContent"))
    self.board_click(c,'#logout')
    c.wait_for("!document.querySelector('#login').hidden")
    self.board_signin(c,'alice')
    self.board_click(c,'[data-tab=projects]')
    self.board_click(c,f'.proj-card[data-project-id="{self.board.project_id}"] .proj-card-main')
    self.board_click(c,f'.proj-detail .task-chat[data-conv-id="{self.board.task_conv}"]')
    target=f'[data-msg-id="{fixture["cards"]["C1"]}"]'
    c.wait_for(f"!!document.querySelector('{target} .msg-more')")
    self.assertIn('Default:',c.eval("document.querySelector('#compose-route').textContent"))
    c.eval(f"document.querySelector('{target} .msg-body').dispatchEvent(new MouseEvent('contextmenu',{{bubbles:true,cancelable:true}}))")
    actions=c.eval("Array.from(document.querySelectorAll('#msg-menu [data-act]')).map(b=>b.dataset.act)")
    self.assertEqual(actions,['react','reply','favorite','copy-id'])
    self.board_click(c,'#msg-menu [data-act=react]')
    c.wait_for(f"document.querySelector('{target} .rx-pill')?.getAttribute('aria-pressed')==='true'")
    c.eval(f"document.querySelector('{target} .msg-body').dispatchEvent(new MouseEvent('contextmenu',{{bubbles:true,cancelable:true}}))")
    self.board_click(c,'#msg-menu [data-act=reply]')
    with tempfile.TemporaryDirectory() as tmp:
      image=Path(tmp)/'chart.png'
      image.write_bytes(png_bytes(32,20))
      doc=c.send('DOM.getDocument',{})['root']['nodeId']
      node=c.send('DOM.querySelector',{'nodeId':doc,'selector':'#compose-files'})['nodeId']
      c.send('DOM.setFileInputFiles',{'nodeId':node,'files':[str(image)]})
      c.wait_for("!!document.querySelector('#compose-attachments img') && !document.querySelector('.staged-uploading')",timeout=8)
      self.board_click(c,'#compose-body')
      c.send('Input.insertText',{'text':'@gem **Chart check**'})
      self.board_click(c,'#compose-send')
    c.wait_for("Array.from(document.querySelectorAll('#messages .msg')).some(m=>Number(m.dataset.msgId)>0 && m.querySelector('.msg-body strong')?.textContent==='Chart check' && m.querySelector('img'))",timeout=8)
    msgs=fixture['people']['alice'][0].call('GET',f'/api/v1/conversations/{self.board.task_conv}/messages')['messages']
    post=next(m for m in msgs if 'Chart check' in m['body'])
    self.assertEqual(post['reply_to']['id'],fixture['cards']['C1'])
    self.assertEqual(len(post['attachments']),1)
    self.board_click(c,'.conv-search-btn')
    self.board_click(c,'#ts-input')
    c.send('Input.insertText',{'text':'Chart check'})
    c.wait_for("!!document.querySelector('#ts-results [role=option]')",timeout=8)
    self.board_click(c,'#ts-results [role=option]')
    c.wait_for("Array.from(document.querySelectorAll('[data-msg-id]')).some(m=>Number(m.dataset.msgId)==="+str(post['id'])+")")
    self.board_key(c,'Escape',27)
    self.board_click(c,'#compose-body')
    c.send('Input.insertText',{'text':'Sent from the search result'})
    self.board_click(c,'#compose-send')
    c.wait_for("document.querySelector('#messages').textContent.includes('Sent from the search result')")

  def test_guest_signin_navigation_and_reset(self):
    fixture = self.board.seed_guests()
    proxy = QAProxy(self.board, browser_auth=True)
    self.addCleanup(proxy.close)
    for width, theme in ((1440,'light'),(390,'dark'),(360,'light'),(320,'dark')):
      c = self.guest_browser(proxy.base, width, 844, theme, '/')
      self.board_click(c,'[data-login-role=owner]')
      c.eval("document.querySelector('#login-user').value='keep-this'; document.querySelector('#login-pass').value='temporary';"
             "document.querySelector('[data-login-role=owner]').focus()")
      self.board_key(c,'ArrowRight',39)
      self.assertEqual(c.eval("[location.pathname,document.querySelector('#login-user').value,document.querySelector('#login-pass').value]"),
                       ['/guest','keep-this',''])
      self.board_click(c,'[data-login-state=invite]')
      self.assertEqual(c.eval("[location.hash,document.activeElement.id]"), ['#invite','login-code'])
      c.eval('history.back()')
      c.wait_for("location.pathname==='/guest' && !location.hash && document.querySelector('#login-code').disabled", timeout=4)
      self.board_click(c,'[data-login-state=reset]')
      self.assertEqual(c.eval("document.querySelector('#login-submit').textContent"), 'Set new password')
      self.assertTrue(c.eval("document.querySelector('#login-user-field').hidden && document.querySelector('#login-remember-field').hidden"))
      self.assertTrue(c.eval("document.documentElement.scrollWidth<=innerWidth+1"))
    code = fixture['invites'][0]['code']
    c = self.guest_browser(proxy.base, 390, 844, 'light', '/guest?invite='+code)
    self.assertEqual(c.eval("[document.querySelector('#login-code').value,document.activeElement.id]"), [code,'login-user'])
    self.board_signin(c,'new-guest')
    self.board_click(c,'#logout')
    c.wait_for("!document.querySelector('#login').hidden && document.querySelector('[data-login-role=guest]').getAttribute('aria-checked')==='true'")
    self.assertTrue(c.eval("document.querySelector('#login-error').hidden"))
    uid=next(x['guest_id'] for x in self.board.owner.call('GET','/api/v1/admin/guests')['guests'] if x['username']=='new-guest')
    reset=self.board.owner.call('POST',f'/api/v1/admin/guests/{uid}/reset',{})['code']
    self.board_click(c,'[data-login-state=reset]')
    c.eval("document.querySelector('#login-code').value="+json.dumps(reset)+";document.querySelector('#login-pass').value='new fixture password'")
    self.board_click(c,'#login-submit')
    c.wait_for("document.querySelector('#login-notice').textContent==='Password changed. Sign in with your new password.'")
    c.eval("document.querySelector('#login-user').value='new-guest';document.querySelector('#login-pass').value='incorrect password'")
    self.board_click(c,'#login-submit')
    c.wait_for("document.querySelector('#login-error').textContent==='Username or password is incorrect.'",timeout=5)
    self.assertEqual(c.eval("[document.querySelector('#login-user').value,document.querySelector('#login-pass').value]"),['new-guest',''])
    self.board_signin(c,'new-guest',password='new fixture password')

  def test_guest_picker_keyboard_and_narrow_widths(self):
    self.board.seed_guests()
    for width, theme in ((320, 'light'),(360, 'dark'),(390, 'light')):
      c = Chrome().open_page(width,844,mobile=True)
      try:
        c.send('Emulation.setEmulatedMedia',{'features':[{'name':'prefers-color-scheme','value':theme}]})
        c.navigate(self.proxy.base)
        c.wait_for("!!document.querySelector('#roster .agent')")
        self.board_click(c,'[data-tab=guests]')
        c.wait_for("!!document.querySelector('.grant-project-row')")
        toggle='.grant-project-row .grant-toggle:not(:disabled)'
        c.eval(f"document.querySelector('{toggle}').focus()")
        self.board_key(c,'ArrowRight',39)
        self.assertEqual(c.eval("document.activeElement.getAttribute('aria-expanded')"),'true')
        ids = c.eval("Array.from(document.querySelectorAll('form .grant-task-row')).map(r=>Number(r.dataset.taskId))")
        self.assertEqual(ids, sorted(ids))
        account_states = c.eval("Array.from(document.querySelectorAll('[data-guest-id] .pill')).map(p=>p.textContent)")
        self.assertEqual(account_states, sorted(account_states))
        self.board_key(c,'ArrowLeft',37)
        self.assertEqual(c.eval("document.activeElement.getAttribute('aria-expanded')"),'false')
        self.assertTrue(c.eval("""[document.documentElement,...document.querySelectorAll(
          '#pane-guests,.grant-table-wrap,.grant-toolbar,.guest-fields,.guest-access-editor')].every(
          e=>!e.clientWidth || e.scrollWidth<=e.clientWidth+1)"""))
        self.assertGreaterEqual(c.eval(f"document.querySelector('{toggle}').getBoundingClientRect().height"),44)
      finally:
        c.close()

  def test_disabled_guest_disclosure_and_actions(self):
    people = self.board.seed_guests()['people']
    api = '/api/v1/admin/guests/'
    owner = self.board.owner
    def account(name):
      return api + str(people[name][1]['principal_id'])
    def row(name):
      return f'[data-guest-id="{people[name][1]["principal_id"]}"]'
    for width, height in ((1440, 900), (390, 844)):
      for theme in ('light', 'dark'):
        with self.subTest(width=width, theme=theme):
          for name in ('alice', 'bob'):
            owner.call('POST', account(name) + '/enable', {})
          for name in ('no-grants', 'disabled-guest'):
            owner.call('DELETE', account(name))
          c = Chrome().open_page(width, height, mobile=width < 960)
          try:
            c.send('Emulation.setEmulatedMedia', {'features':[{'name':'prefers-color-scheme','value':theme}]})
            c.navigate(self.proxy.base)
            c.wait_for("!!document.querySelector('#roster .agent')")
            self.board_click(c, '[data-tab=guests]')
            c.wait_for("document.querySelector('.guest-disclosure')?.getAttribute('aria-label')==='Show disabled accounts, 2'")
            c.eval("window.confirm=()=>true")
            def capture(state):
              c.eval("document.querySelector('.guest-disclosure').closest('section').scrollIntoView({block:'start',behavior:'instant'})")
              self.assertTrue(c.eval('document.documentElement.scrollWidth <= innerWidth+1'))
              output = os.environ.get('LYRA_QA_SHOTS')
              if output:
                Path(output).mkdir(exist_ok=True, parents=True)
                c.screenshot(str(Path(output) / f'dg-{state}-{width}-{theme}.png'))
            c.eval("document.querySelector('.guest-disclosure').scrollIntoView({block:'center'})")
            capture('collapsed')
            self.assertEqual(c.eval("document.querySelector('.guest-disclosure').offsetHeight"), 44 if width < 960 else 38)
            c.eval("document.querySelector('.guest-disclosure').focus()")
            self.press(c, 'Enter', 'Enter', 13, '\r')
            c.wait_for("document.activeElement.getAttribute('aria-expanded')==='true'")
            self.assertEqual(c.eval("document.querySelectorAll('#guest-disabled-list button').length"), 2)
            self.assertIn('Disabled today', c.eval("document.querySelector('#guest-disabled-list').innerText"))
            capture('expanded')
            self.press(c, ' ', 'Space', 32, ' ')
            c.wait_for("document.activeElement.getAttribute('aria-expanded')==='false'")
            self.board_click(c, row('bob') + ' .danger')
            c.wait_for("document.activeElement.classList.contains('guest-disclosure') && document.activeElement.getAttribute('aria-label')==='Show disabled accounts, 3'")
            self.assertEqual(c.eval("document.querySelector('#guest-admin-status').textContent"),
                             'bob disabled. The account is under disabled accounts.')
            capture('disable')
            self.board_click(c, '.guest-disclosure')
            self.board_click(c, '[aria-label="Re-enable bob"]')
            c.wait_for(f"document.activeElement.matches('{row('bob')} .guest-edit')")
            self.assertEqual(c.eval("document.querySelector('#guest-admin-status').textContent"), 'bob re-enabled. They can sign in again.')
            self.assertEqual(c.eval("document.querySelector('.guest-disclosure').getAttribute('aria-label')"), 'Hide disabled accounts, 2')
            for name in ('alice', 'bob'):
              self.board_click(c, row(name) + ' .danger')
              c.wait_for("!!document.querySelector(" + json.dumps(f'[aria-label="Re-enable {name}"]') + ")")
            self.board_click(c, '.guest-disclosure')
            self.assertIn('No active guest accounts.', c.eval("document.querySelector('#guest-admin-content').innerText"))
            capture('empty')
            for name in people:
              owner.call('POST', account(name) + '/enable', {})
            c.wait_for("!document.querySelector('.guest-disclosure')", timeout=10)
            self.assertEqual(c.console_problems(), [])
          finally:
            c.close()

  def test_guest_disclosure_empty_and_handle_taken(self):
    c = Chrome().open_page(390, 844, mobile=True)
    self.addCleanup(c.close)
    c.navigate(self.proxy.base)
    c.wait_for("!!document.querySelector('#roster .agent')")
    self.board_click(c, '[data-tab=guests]')
    c.wait_for("document.querySelector('#guest-admin-content').innerText.includes('No guest accounts yet.')")
    self.assertFalse(c.eval("!!document.querySelector('.guest-disclosure')"))
    self.board.seed_guests()
    self.board.join('disabled-guest', 'Replacement', 'qa-host', 'test')
    c.wait_for("!!document.querySelector('.guest-disclosure')")
    self.board_click(c, '.guest-disclosure')
    self.board_click(c, '[aria-label="Re-enable disabled-guest"]')
    c.wait_for("document.querySelector('#guest-admin-status').textContent.includes('the name disabled-guest is now in use.')")
    self.assertEqual(c.eval("document.querySelector('.guest-disclosure').getAttribute('aria-label')"),
                     'Hide disabled accounts, 1')
    self.assertEqual(c.eval("document.querySelector('#guest-disabled-list .pill').textContent"), 'Disabled')

  def test_passive_guest_scope_keeps_owner_draft_and_focus(self):
    people = self.board.seed_guests()['people']
    tabs = []
    for _ in range(2):
      c = Chrome().open_page(1440, 900)
      self.addCleanup(c.close)
      c.navigate(self.proxy.base)
      c.wait_for("!!document.querySelector('#roster .agent')")
      self.board_click(c, '[data-tab=guests]')
      c.wait_for("!!document.querySelector('.guest-disclosure')")
      tabs.append(c)
    acting, watching = tabs
    watching.eval("const name=document.querySelector('.guest-fields input'); name.focus(); name.value='Unsent invitation'")
    acting.eval('window.confirm=()=>true')
    pid = people['bob'][1]['principal_id']
    self.board_click(acting, f'[data-guest-id="{pid}"] .danger')
    watching.wait_for("document.querySelector('.guest-disclosure')?.getAttribute('aria-label')==='Show disabled accounts, 2'", timeout=10)
    self.assertEqual(watching.eval("document.activeElement.value"), 'Unsent invitation')
    self.assertEqual(watching.eval("document.querySelector('#guest-admin-status').textContent"), '')

  def test_guests_admin_grant_lifecycle(self):
    fixture=self.board.seed_guests()
    proxy=QAProxy(self.board,browser_auth=True)
    self.addCleanup(proxy.close)
    c=self.guest_browser(proxy.base,390,844,'dark','/')
    self.board_signin(c,'owner',guest=False)
    self.board_click(c,'[data-tab=guests]')
    c.wait_for("document.querySelectorAll('#guest-admin-content .admin-section').length===3")
    c.grant(proxy.base,['clipboardReadWrite','clipboardSanitizedWrite'])
    form='#guest-admin-content form '
    c.eval("document.querySelector('.guest-fields input').value='Workshop'")
    self.board_click(c,form+'.grant-search')
    c.send('Input.insertText',{'text':fixture['task']['title']})
    self.board_key(c,'Enter',13)
    target=form+f'.grant-task-row[data-task-id="{fixture["task"]["id"]}"] input'
    self.board_click(c,target)
    self.board_click(c,form+'[aria-pressed]')
    self.assertTrue(c.eval("document.querySelector('form .filter[data-grant-act=selected]').getAttribute('aria-pressed')==='true'"))
    self.board_click(c,form+'button[type=submit]')
    c.wait_for("document.querySelector('.code-card strong')?.textContent==='Invite for Workshop'")
    self.assertEqual(c.eval("document.activeElement.textContent"),'Copy link')
    self.board_click(c,'.code-card button')
    link=c.eval("navigator.clipboard.readText()")
    self.assertTrue(link.startswith(proxy.base+'/guest?invite='))
    invites=self.board.owner.call('GET','/api/v1/admin/guests')['invites']
    invite=next(i for i in invites if i['label']=='Workshop')
    self.assertEqual(invite['task_ids'],[fixture['task']['id']])
    row=f'[data-invite-id="{invite["invite_id"]}"]'
    self.assertIn('1 task',c.eval(f"document.querySelector('{row}').textContent"))
    c.eval("window.confirm=()=>true")
    self.board_click(c,row+' button.danger')
    c.wait_for(f"!document.querySelector('{row}')")
    account=f'[data-guest-id="{fixture["people"]["bob"][1]["principal_id"]}"]'
    self.board_click(c,account+' button.ghost')
    picker=account+' .guest-access-editor'
    c.eval(f"[...document.querySelectorAll('{picker} button')].find(b=>b.textContent==='Expand all').click()")
    self.assertTrue(c.eval(f"document.querySelector('{picker} .is-covered input').disabled && document.querySelector('{picker} .is-covered input').checked"))
    c.eval(f"[...document.querySelectorAll('{picker} button')].find(b=>b.textContent==='Collapse all').click()")
    self.assertFalse(c.eval(f"!!document.querySelector('{picker} .grant-task-row')"))
    g=self.guest_browser(proxy.base,360,780,'light')
    self.board_signin(g,'bob')
    g.wait_for("!!document.querySelector('.shared-project-title')")
    self.board_click(g,f'.conv-row[data-conv-id="{fixture["task"]["conversation_id"]}"] .conv-main')
    g.wait_for("!document.querySelector('#composer').hidden")
    self.board_click(g,'[data-tab=projects]')
    self.board_click(g,f'.proj-card[data-project-id="{fixture["partial_project"]["id"]}"] .proj-card-main')
    self.board_click(g,f'.task[data-task-id="{fixture["task"]["id"]}"] .task-history')
    g.wait_for("document.querySelector('#task-history-dialog').open && document.querySelector('#th-list').getAttribute('aria-busy')==='false'")
    self.board_click(c,picker+' .grant-search')
    c.send('Input.insertText',{'text':fixture['task']['title']})
    self.board_click(c,picker+f' .grant-task-row[data-task-id="{fixture["task"]["id"]}"] input')
    self.board_click(c,picker+' button.primary')
    g.wait_for("document.querySelector('#composer').hidden && !document.querySelector('#messages [data-msg-id]')",timeout=8)
    g.wait_for("!document.querySelector('#task-history-dialog').open && !document.querySelector('#th-list').childElementCount",timeout=6)
    self.assertTrue(g.eval("document.querySelector('.toasts').textContent.includes('This chat is no longer shared with you.')"))
    c.eval(f"[...document.querySelectorAll('{account} button')].find(b=>b.textContent==='Reset code').click()")
    c.wait_for("document.querySelector('.code-card strong')?.textContent==='Reset code for bob'")
    self.board_click(c,'.code-card button')
    self.assertIn('/guest#reset',c.eval('navigator.clipboard.readText()'))
    self.board_click(c,account+' button.danger')
    g.wait_for("!document.querySelector('#login').hidden && document.querySelector('#login-error').textContent.includes('Your guest access ended.')", timeout=8)
    c.wait_for(f"!document.querySelector('{account} button')")
    self.assertTrue(c.eval("document.documentElement.scrollWidth<=innerWidth+1"))

  def run_probe(self, width, height, mobile=False, dpr=1, theme='light'):
    chrome = Chrome().open_page(width, height, mobile=mobile, dpr=dpr)
    try:
      chrome.send('Emulation.setEmulatedMedia', {'features': [{'name': 'prefers-color-scheme', 'value': theme}]})
      chrome.grant(self.proxy.base, ['notifications'])
      chrome.navigate(self.proxy.base + '/?qa=probe')
      chrome.wait_for("!!document.getElementById('lyra-qa')", timeout=150)   # app.js owns the title
      result = json.loads(chrome.eval("document.getElementById('lyra-qa').textContent"))
      # Failures the probe injected on purpose (proxy hooks) are expected; anything else is a defect.
      expected = set(self.proxy.qa.expected)
      result['console'] = [p for p in chrome.console_problems() if not any(e in p for e in expected)]
    finally:
      chrome.close()
    return result

  def check(self, result, layout, min_steps, theme='light'):
    self.assertEqual(result['layout'], layout)
    self.assertEqual(result['theme'], theme)
    failed = [f"{r['name']}: {r.get('error')}" for r in result['results'] if not r['ok']]
    self.maxDiff = None
    self.assertEqual(failed, [])
    self.assertGreaterEqual(len(result['results']), min_steps)
    self.assertEqual(result['errors'], [], 'uncaught page errors')
    self.assertEqual(result['console'], [], 'console errors or CSP violations under the live CSP')
    self.assertEqual(result['overflow'], [], 'elements crossing their containers')

  def test_desktop_board_light(self):
    self.check(self.run_probe(1440, 900), 'desktop', 116)        # +2 Task #51 tonal buttons & Option B drawer

  def test_desktop_board_dark(self):
    self.check(self.run_probe(1440, 900, theme='dark'), 'desktop', 116, theme='dark')

  def test_phone_board_light(self):
    r = self.run_probe(390, 844, mobile=True, dpr=2)
    self.assertEqual(r['viewport'], [390, 844])
    self.check(r, 'mobile', 25)                                   # +2 Task #51 tonal buttons & Option B drawer

  def test_phone_board_dark(self):
    r = self.run_probe(390, 844, mobile=True, dpr=2, theme='dark')
    self.assertEqual(r['viewport'], [390, 844])
    self.check(r, 'mobile', 25, theme='dark')

  def test_favorites_sheet_navigation_and_captures(self):
    shots = os.environ.get('LYRA_FAVORITES_SHOTS')
    for width, height, theme in [(1440,900,'light'), (1440,900,'dark'), (390,844,'light'),
                                  (390,844,'dark'), (360,800,'light')]:
      with self.subTest(width=width, theme=theme):
        browser = Chrome().open_page(width,height,mobile=width < 600)
        def click(selector):
          browser.eval(f"document.querySelector({json.dumps(selector)}).click(),true")
        def capture(name):
          if shots and width != 360:
            path = Path(shots) / f'{width}-{theme}-{name}.png'
            path.parent.mkdir(parents=True,exist_ok=True)
            time.sleep(.18)
            browser.screenshot(path)
        try:
          for f in self.board.owner.call('GET','/api/v1/favorites')['favorites']:
            self.board.owner.call('DELETE',f"/api/v1/favorites/{f['item_type']}/{f['item_id']}")
          browser.send('Emulation.setEmulatedMedia', {'features':[{'name':'prefers-color-scheme','value':theme}]})
          qa_shots._start(browser,self.proxy.base)
          browser.eval("__qa.tab('projects')")
          click('#fav-open')
          browser.wait_for("document.querySelector('#fav-empty').textContent==='Nothing starred yet.'")
          for kind, expected in [('all','Nothing starred yet.'),('project','No starred projects yet. Star one from its card.'),
                                  ('task','No starred tasks yet. Star one from its row.'),('message','No starred messages yet. Star one from its actions row.')]:
            click('[data-filter="'+kind+'"][role=radio]')
            self.assertEqual(browser.eval("document.querySelector('#fav-empty').textContent"),expected)
            capture('empty-'+kind)
          self.assertTrue(browser.eval("document.querySelector('#fav-dialog').scrollWidth<=document.querySelector('#fav-dialog').clientWidth"))
          self.raw(browser,'Escape','Escape',27)
          browser.wait_for("document.activeElement.id==='fav-open'")
          project = browser.eval("S.board.projects.find(p=>p.tasks.length).id")
          card = f'.proj-card[data-project-id="{project}"]'
          click(card+' > .fav-btn')
          browser.wait_for("S.board.favorites.length===1")
          capture('project-cards')
          click(card+' .proj-card-main')
          task = browser.eval("Number(document.querySelector('.task[data-task-id]').dataset.taskId)")
          task_row = f'.task[data-task-id="{task}"]'
          click(task_row+' .task-side > .fav-btn:first-child')
          browser.wait_for("S.board.favorites.length===2")
          capture('task')
          mid = self.board.history['cross']
          self.open_chat(browser,'Kimi',ready=f"!!document.querySelector('.msg[data-msg-id=\\\"{mid}\\\"]')")
          msg = f'.msg[data-msg-id="{mid}"]'
          browser.eval(f"document.querySelector({json.dumps(msg)}).scrollIntoView({{block:'center'}}),true")
          click(msg+' .msg-tools .fav-btn')
          browser.wait_for("S.board.favorites.length===3")
          browser.eval(f"document.querySelector({json.dumps(msg+' .fav-btn')}).focus(),true")
          self.assertTrue(browser.eval(f"!document.querySelector({json.dumps(msg+' .fav-foot')}).hidden"))
          if width < 600:
            click(msg+' .msg-body')
          browser.wait_for(f"document.querySelector({json.dumps(msg+' .msg-tools')}).getBoundingClientRect().height>0")
          capture('message')
          # The old document already shows three favorites. Wait for a new main-frame
          # load before querying the DOM again, so the click cannot race the reload.
          browser.send('Page.setLifecycleEventsEnabled', {'enabled': True})
          frame = browser.send('Page.getFrameTree')['frameTree']['frame']
          event_start = len(browser.events)
          browser.send('Page.reload')
          deadline = time.monotonic() + 60
          while not any(e['method'] == 'Page.lifecycleEvent' and e.get('sessionId') == browser.session
                        and e['params']['name'] == 'load' and e['params']['frameId'] == frame['id']
                        and e['params']['loaderId'] != frame['loaderId'] for e in browser.events[event_start:]):
            self.assertLess(time.monotonic(), deadline, 'the reloaded favorites page did not finish loading')
            time.sleep(0.05)
          # The count comes from /board, but the message subtitle uses /conversations.
          browser.wait_for("document.querySelector('#fav-open .fav-count')?.textContent==='3' && "
                           f"S.convs.some(c => c.id === {self.board.history['conv']})")
          click('#fav-open')
          browser.wait_for("document.querySelectorAll('.fav-row').length===3")
          subtitle = browser.eval("document.querySelector('.fav-row[data-type=message] .fav-sub').textContent")
          self.assertTrue(subtitle.startswith('Kimi, '),subtitle)
          self.assertNotIn('Owner',subtitle)
          capture('all')
          for kind in ('project','task','message'):
            click('[data-filter="'+kind+'"][role=radio]')
            self.assertEqual(browser.eval("[...document.querySelectorAll('.fav-row')].map(n=>n.dataset.type)"),[kind])
            click('.fav-row .fav-main')
            browser.wait_for("!document.querySelector('#fav-dialog').open && document.activeElement.id==='fav-open'")
            if kind=='project':
              self.assertEqual(browser.eval('S.view.activeProjectId'),project)
            else:
              target = task_row if kind=='task' else msg
              browser.wait_for(f"document.querySelector({json.dumps(target)})?.classList.contains('is-jump-target')")
            if kind!='message':
              click('#fav-open')
              browser.wait_for("document.querySelectorAll('.fav-row').length===3")
          self.assertLessEqual(browser.eval('document.documentElement.scrollWidth'),width)
          self.assertEqual(browser.console_problems(),[])
        finally:
          browser.close()

  def test_initial_load_reads_board_then_conversations_then_events(self):
    # The SSE cursor comes from /board; /conversations must be read after it and the stream opened
    # last, so no message can fall between the snapshot and the replay.
    chrome = Chrome().open_page(1440, 900)
    try:
      chrome.navigate(self.proxy.base + '/')
      chrome.wait_for("document.getElementById('live').classList.contains('on')", timeout=20)
    finally:
      chrome.close()
    log = list(self.proxy.qa.log)
    first = lambda path: next(e for e in log if e['method'] == 'GET' and e['path'] == path)
    board, convs, events = first('/api/v1/board'), first('/api/v1/conversations'), first('/api/v1/events')
    self.assertIsNotNone(board['end'])
    self.assertLessEqual(board['end'], convs['start'], 'conversations requested before the board snapshot finished')
    self.assertLessEqual(convs['end'], events['start'], 'event stream opened before conversations loaded')

  def arm(self, kind, path, **rule):
    with self.proxy.qa.lock:
      getattr(self.proxy.qa, kind).append(dict(path=path, **rule))
      self.proxy.qa.expected.add(path)

  def test_initial_board_failure_retries_and_restores_the_thread(self):
    chrome = Chrome().open_page(1440, 900)
    try:
      chrome.navigate(self.proxy.base + '/')
      chrome.wait_for("document.querySelectorAll('.conv-row').length >= 5", timeout=20)
      chrome.eval("[...document.querySelectorAll('.conv-row')].find((r) => r.querySelector('.conv-title span').textContent"
                  " === 'Claude').querySelector('.conv-main').click()")
      chrome.wait_for("document.getElementById('conv-header').textContent.includes('Claude')")
      # The first snapshot after a reload fails once: the banner stays, the label is not "live",
      # and the retry restores the same conversation.
      self.arm('fail', '/api/v1/board', status=503, count=1)
      chrome.navigate(self.proxy.base + '/')
      chrome.wait_for("document.getElementById('conn-text').textContent.includes('Could not load the board')", timeout=10)
      self.assertNotEqual(chrome.eval("document.querySelector('#live .live-text').textContent"), 'live')
      chrome.wait_for("document.getElementById('conn-banner').hidden && document.getElementById('live').classList.contains('on')"
                      " && document.querySelectorAll('#roster .agent').length >= 6", timeout=20)
      self.assertIn('Claude', chrome.eval("document.getElementById('conv-header').textContent"))
      self.assertTrue(chrome.eval("document.querySelectorAll('#messages .msg').length > 0"))
      statuses = [e['status'] for e in self.proxy.qa.log if e['path'] == '/api/v1/board' and e['method'] == 'GET']
      self.assertIn(503, statuses)
      self.assertEqual(statuses[-1], 200)
      expected = set(self.proxy.qa.expected)
      self.assertEqual([p for p in chrome.console_problems() if not any(e in p for e in expected)], [])
    finally:
      chrome.close()

  def test_watchdog_recovers_a_connect_that_never_answers(self):
    # A reconnect whose response headers never arrive stays CONNECTING; the 30 s watchdog must
    # still drop it and connect again.
    chrome = Chrome().open_page(1440, 900)
    try:
      chrome.navigate(self.proxy.base + '/')
      chrome.wait_for("document.getElementById('live').classList.contains('on')", timeout=20)
      self.arm('stall', '/api/v1/events', ms=120000, count=1)      # outlasts the wait: only the watchdog can help
      chrome.eval("fetch('/__qa/drop-sse').then(() => true)")
      chrome.wait_for("!document.getElementById('conn-banner').hidden", timeout=5)
      t0 = time.monotonic()
      chrome.wait_for("document.getElementById('live').classList.contains('on')", timeout=50, interval=0.5)
      waited = time.monotonic() - t0
      self.assertGreater(waited, 25, 'reconnected without waiting out the hung connect')
      connects = [e for e in self.proxy.qa.log if e['path'] == '/api/v1/events']
      self.assertGreaterEqual(len(connects), 3)          # first stream, the hung one, the recovery
    finally:
      chrome.close()

  def test_late_reconnect_snapshot_never_overwrites_newer_state(self):
    # A reconnect reload reads the transcript (then, in a second round, the conversation list)
    # before a new message arrives; its response is held until after that message came over the
    # live stream. Released last, the old snapshot must not erase the new message from either view.
    chrome = Chrome().open_page(1440, 900)
    js = json.dumps
    try:
      chrome.navigate(self.proxy.base + '/')
      chrome.wait_for("document.querySelectorAll('.conv-row').length >= 5", timeout=20)
      row = "[...document.querySelectorAll('.conv-row')].find((r) => r.querySelector('.conv-title span').textContent === 'Dario')"
      chrome.eval(f"{row}.querySelector('.conv-main').click()")
      chrome.wait_for("document.getElementById('conv-header').textContent.includes('Dario')"
                      " && document.querySelectorAll('#messages .msg').length > 0")
      calm = ("document.getElementById('live').classList.contains('on') && document.getElementById('conn-banner').hidden")
      chrome.wait_for(calm, timeout=15)
      conv_id = chrome.eval(f"{row}.dataset.convId")
      for path, text in ((f'/api/v1/conversations/{conv_id}/messages', 'Fresh transcript message'),
                         ('/api/v1/conversations', 'Fresh list message')):
        with self.subTest(held=path):
          release = self.proxy.qa.hold_next(path)
          start = len(self.proxy.qa.log)
          chrome.eval("fetch('/__qa/drop-sse').then(() => true)")
          deadline = time.monotonic() + 15
          while not any(e.get('held') and e['path'] == path for e in self.proxy.qa.log[start:]):
            self.assertLess(time.monotonic(), deadline, 'the reconnect never read ' + path)
            time.sleep(0.05)
          self.board.agents['dario'].call('POST', '/api/v1/messages', {'to': 'owner', 'body': text})
          time.sleep(1.5)                 # the event-driven refresh would render it by now
          release.set()                   # the older reconnect response lands last
          shown = (f"document.getElementById('messages').textContent.includes({js(text)})"
                   f" && {row}.querySelector('.conv-excerpt').textContent.includes({js(text)})")
          chrome.wait_for(f"{calm} && {shown}", timeout=15)
          streams = len([e for e in self.proxy.qa.log if e['path'] == '/api/v1/events'])
          time.sleep(2)                   # quiet: no further event would repair a stale view
          self.assertTrue(chrome.eval(f"{calm} && {shown}"), 'the new message disappeared again')
          self.assertEqual(streams, len([e for e in self.proxy.qa.log if e['path'] == '/api/v1/events']))
      # Without a resync: an event-driven transcript read is held while a second message triggers
      # a newer refresh; the older read, released last, must be dropped by the snapshot version.
      with self.subTest(held='event-driven transcript'):
        path = f'/api/v1/conversations/{conv_id}/messages'
        release = self.proxy.qa.hold_next(path)
        start = len(self.proxy.qa.log)
        self.board.agents['dario'].call('POST', '/api/v1/messages', {'to': 'owner', 'body': 'First of two'})
        deadline = time.monotonic() + 15
        while not any(e.get('held') and e['path'] == path for e in self.proxy.qa.log[start:]):
          self.assertLess(time.monotonic(), deadline, 'no event-driven read of ' + path)
          time.sleep(0.05)
        self.board.agents['dario'].call('POST', '/api/v1/messages', {'to': 'owner', 'body': 'Second of two'})
        newer = (f"document.getElementById('messages').textContent.includes('Second of two')"
                 f" && {row}.querySelector('.conv-excerpt').textContent.includes('Second of two')")
        chrome.wait_for(newer, timeout=10)
        release.set()
        time.sleep(2)
        self.assertTrue(chrome.eval(f"{calm} && {newer}"), 'the older event-driven read overwrote the transcript')
      self.assertEqual(chrome.console_problems(), [])
    finally:
      chrome.close()

  def test_composer_height_survives_reload_and_tab_switches(self):
    chrome = Chrome().open_page(1440, 900)
    try:
      chrome.navigate(self.proxy.base + '/')
      chrome.wait_for("document.querySelectorAll('.conv-row').length >= 5", timeout=20)
      row = "[...document.querySelectorAll('.conv-row')].find((r) => r.querySelector('.conv-title span').textContent === 'Claude')"
      chrome.eval(f"{row}.querySelector('.conv-main').click()")
      chrome.wait_for("document.getElementById('conv-header').textContent.includes('Claude') && !document.getElementById('composer').hidden")
      chrome.eval("(() => { const b = document.getElementById('compose-body'); b.value = 'one\\ntwo\\nthree\\nfour\\nfive\\nsix';"
                  " b.dispatchEvent(new Event('input', { bubbles: true })); return true; })()")
      height = lambda: chrome.eval("document.getElementById('compose-body').getBoundingClientRect().height")
      grown = height()
      self.assertGreater(grown, 100)
      chrome.navigate(self.proxy.base + '/')                  # reload: the draft comes back at its height
      chrome.wait_for("document.getElementById('conv-header').textContent.includes('Claude')"
                      " && document.getElementById('compose-body').value.split('\\n').length === 6", timeout=20)
      chrome.wait_for(f"Math.abs(document.getElementById('compose-body').getBoundingClientRect().height - {grown}) < 1", timeout=5)
      for tab in ('projects', 'senate', 'chats'):
        chrome.eval(f"document.querySelector('[data-tab=\"{tab}\"]').click()")
        time.sleep(0.15)
      self.assertAlmostEqual(height(), grown, delta=1)
      self.assertEqual(chrome.console_problems(), [])
    finally:
      chrome.close()

  def test_task_numbers_fit_below_priority_in_owner_and_guest_project_rows(self):
    owner = self.board.owner
    guest = self.board.seed_guests()['people']['alice'][1]['principal_id']
    pid = owner.call('POST','/api/v1/projects',{'name':'Release checklist','member_ids':[self.board.ids['gem']]})['project']['id']
    # Set up a four-digit ID without creating a thousand tasks in this disposable database.
    with self.board.app.db.tx() as db:
      db.execute("INSERT INTO tasks(id,project_id,title,created_at,updated_at) VALUES(1233,?,'Prior task',0,0)",(pid,))
    path = f'/api/v1/projects/{pid}/tasks'
    high = owner.call('POST',path,{'title':'Review release notes','description':'Check the final copy.',
                      'priority':2,'assignee_ids':[self.board.ids['gem']]})['task']['id']
    normal = owner.call('POST',path,{'title':'Confirm sign-off','description':'Record the review decision.',
                        'priority':1,'assignee_ids':[self.board.ids['gem']]})['task']['id']
    self.assertEqual(high,1234)
    self.post_line('owner',high,'Checking references across all supported versions and collecting final edits '
                   'from the release reviewers before publishing the notes.')
    with self.board.app.db.tx() as db:
      db.execute('DELETE FROM tasks WHERE id=1233')
      db.execute('DELETE FROM task_history WHERE task_id=?',(normal,))  # Legacy task without current work.
    owner.call('PATCH',f'/api/v1/admin/guests/{guest}',{'project_ids':[pid],'task_ids':[]})
    proxy = QAProxy(self.board,browser_auth=True)
    self.addCleanup(proxy.close)
    geometry = """[...document.querySelectorAll('.proj-detail .task')].map(row => {
      const num = row.querySelector(':scope > .task-num.tnum');
      const n = num.getBoundingClientRect();
      const prio = row.querySelector(':scope > .prio').getBoundingClientRect();
      const desc = row.querySelector('.task-desc').getBoundingClientRect();
      const intersects = el => {
        const r = el.getBoundingClientRect();
        return r.left < n.right && n.left < r.right && r.top < n.bottom && n.top < r.bottom;
      };
      return {id:Number(row.dataset.taskId),text:num.textContent,tip:num.dataset.tip,
        below:n.top >= prio.bottom && Math.abs(n.left-prio.left) <= 1,
        collisions:[...row.querySelectorAll('.prio,.task-title,.task-now,.task-desc,.task-side')].filter(intersects).length,
        fits:row.scrollWidth <= row.clientWidth && num.scrollWidth <= num.clientWidth &&
          n.width <= parseFloat(getComputedStyle(document.documentElement).fontSize)*4.2+1,
        descBesideNumber:desc.left >= n.right && desc.top < n.bottom && n.top < desc.bottom,
        hasWork:!!row.querySelector('.task-now'),nowrap:getComputedStyle(num).whiteSpace,
        digits:getComputedStyle(num).fontVariantNumeric};
    })"""
    for role in ('owner','guest'):
      for width in (1440,960,390,360):
        with self.subTest(role=role,width=width):
          c = Chrome().open_page(width,900 if width==1440 else 844,mobile=width<600)
          try:
            if role == 'owner':
              qa_shots._start(c,self.proxy.base)
            else:
              c.navigate(proxy.base+'/guest')
              c.wait_for("!document.querySelector('#login').hidden")
              self.board_signin(c,'alice')
            self.board_click(c,'[data-tab="projects"]')
            self.board_click(c,f'.proj-card[data-project-id="{pid}"] .proj-card-main')
            c.wait_for("document.querySelectorAll('.proj-detail .task > .task-num').length === 2",timeout=4)
            for theme in ('light','dark'):
              c.send('Emulation.setEmulatedMedia',{'features':[{'name':'prefers-color-scheme','value':theme}]})
              c.eval('new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve)))')
              c.eval("Promise.allSettled(document.getAnimations().filter(a=>a instanceof CSSTransition).map(a=>a.finished))")
              rows = {r['id']:r for r in c.eval(geometry)}
              self.assertEqual(set(rows),{high,normal})
              for tid,row in rows.items():
                self.assertEqual((row['text'],row['tip']),(f'#{tid}',f'Task #{tid}'))
                self.assertTrue(row['below'] and row['fits'],row)
                self.assertEqual((row['collisions'],row['hasWork'],row['nowrap']),(0,tid==high,'nowrap'))
                self.assertEqual(row['descBesideNumber'],tid==normal)
                self.assertIn('tabular-nums',row['digits'])
              self.assertTrue(c.eval('document.documentElement.scrollWidth <= document.documentElement.clientWidth'))
              out = os.environ.get('LYRA_TASK_NUM_SHOTS')
              if out and width in (1440,390):
                Path(out).mkdir(exist_ok=True,parents=True)
                c.screenshot(Path(out)/f'{role}-{width}-{theme}.png')
            problems = [issue for issue in c.console_problems() if not (
              role == 'guest' and '401 (Unauthorized)' in issue and issue.endswith('/api/v1/auth/me]'))]
            self.assertEqual(problems,[])
          finally:
            c.close()

  def test_project_card_layout_with_long_names_and_many_members(self):
    owner = self.board.owner
    team = [self.board.join(name.lower().split()[0], name, 'mac-mini.local', 'openai', checkin=False).pid
            for name in ['Bartholomew Montgomery', 'Ada', 'Amelia', 'Evan', 'Jules', 'Marta', 'Nadia',
                         'Nico', 'Robin', 'Sam', 'Theo']]
    team += [self.board.ids[name] for name in ('gem', 'claude', 'dario', 'kimi', 'iris', 'echo')]
    for pid in team[:2]:
      owner.call('POST', '/api/v1/senate/senators', {'principal_id': pid})
    projects = []
    for name, size in [('Observatory commissioning and instrument calibration', 17), ('Field survey', 6),
                       ('Data release', 3), ('Shift handover', 1), ('Archive intake', 0)]:
      ids = team[:size]
      pm = ids[0] if size == 17 else ids[-1] if size else None
      projects.append(owner.call('POST', '/api/v1/projects', {'name': name, 'member_ids': ids,
                           'pm_principal_id': pm, 'status': 'paused'})['project'])
    main = projects[0]
    for i in range(58):
      status = 'done' if i < 53 else 'blocked' if i < 55 else 'open'
      owner.call('POST', f"/api/v1/projects/{main['id']}/tasks", {
          'title': ['Alignment', 'Thermal drift', 'Tracking', 'Focus', 'Readout', 'Timing'][i % 6]
                   + ' verification, series ' + str(1 + i // 6),
          'status': status, 'blocked_reason': 'Awaiting the observing run' if status == 'blocked' else None,
          'assignee_ids': [team[1]]})
    self.board.agents['gem'].call('POST', f"/api/v1/conversations/{main['conversation_id']}/messages",
                                  {'body': '@owner The calibration results are ready for review.'})
    for width, theme in [(1440, 'light'), (1440, 'dark'), (390, 'light'), (390, 'dark'), (360, 'light')]:
      with self.subTest(width=width, theme=theme):
        c = Chrome().open_page(width, 900 if width > 960 else 844, mobile=width < 960)
        try:
          c.send('Emulation.setEmulatedMedia', {'features': [{'name': 'prefers-color-scheme', 'value': theme}]})
          qa_shots._start(c, self.proxy.base)
          c.eval("document.querySelector('[data-tab=projects]').click();"
                 "[...document.querySelectorAll('.proj-list .filter')].find(b=>b.textContent==='Paused').click()")
          card = f'.proj-card[data-project-id="{main["id"]}"]'
          c.wait_for(f"!!document.querySelector('{card} .count-badge')", timeout=6)
          c.eval("var card = document.querySelector(" + json.dumps(card) + ")")
          five = f'.proj-card[data-project-id="{projects[1]["id"]}"] .avatar-row'
          self.assertEqual(c.eval("document.querySelector(" + json.dumps(five) + ").children.length"), 5)
          self.assertFalse(c.eval("!!document.querySelector(" + json.dumps(five + ' .members-more') + ")"))
          self.assertEqual(c.eval("card.querySelector('.members-more').textContent"), '+12')
          self.assertTrue(c.eval("card.querySelector('.person .avatar-role').getClientRects().length > 0"))
          self.assertEqual(c.eval("card.querySelector('.members-more').dataset.tip.split(', ').length"), 12)
          self.assertEqual(c.eval("card.querySelector('.avatar-row .avatar-role').getClientRects().length"), 0)
          self.assertEqual(c.eval("card.querySelector('.project-counts .tnum').textContent"), '53/58 done')
          self.assertEqual(c.eval("card.querySelector('.project-counts .pill').textContent"), '2 blocked')
          self.assertEqual(c.eval("[...document.querySelectorAll('.proj-card')].length"), 5)
          geometry = c.eval("""[...document.querySelectorAll('.proj-card')].every(card => {
            const rect = node => node.getBoundingClientRect();
            const foot = card.querySelector('.proj-card-foot'), parts = [...foot.children].map(rect);
            const bar = rect(card.querySelector('.count-bar')), f = rect(foot);
            const top = rect(card.querySelector('.proj-card-top'));
            return parts.every((r, i) => r.left >= f.left - 1 && r.right <= f.right + 1 &&
              (!i || r.left >= parts[i-1].right - 1)) && Math.abs(f.width - bar.width) < 1 &&
              [...card.querySelectorAll(':scope > button:not(.proj-card-main)')].every(b => rect(b).left >= top.right - 1) &&
              [...card.querySelectorAll('.avatar-row .avatar-role')].every(el=>!el.getClientRects().length);
          })""")
          self.assertTrue(geometry)
          def capture(view):
            folder = os.environ.get('LYRA_PROJECT_SHOTS')
            if folder:
              Path(folder).mkdir(parents=True, exist_ok=True)
              c.screenshot(Path(folder) / f'{width}-{theme}-{view}.png')
          if width < 960:
            capture('list')
          self.board_click(c, card + ' .proj-card-main')
          c.wait_for("!!document.querySelector('.proj-head .members-more')", timeout=5)
          self.assertEqual(c.eval("document.querySelector('.proj-head .members-more').textContent"), '+10')
          self.assertTrue(c.eval("""document.querySelector('.proj-head .people').scrollWidth <=
                                    document.querySelector('.proj-head .people').clientWidth + 1"""))
          capture('detail' if width < 960 else 'projects')
          if width < 960:
            long_name = 'AlexandriaMontgomeryBartholomewConstantinopoulos'
            profile_url = f'/api/v1/admin/principals/{team[0]}'
            owner.call('PATCH', profile_url, {'display_name': long_name})
            try:
              c.wait_for("document.querySelector('.proj-head .person-name')?.textContent === " + json.dumps(long_name))
              scroll, client = c.eval("(() => {const panel = document.querySelector('.proj-detail'); "
                                      "return [panel.scrollWidth, panel.clientWidth]})()")
              self.assertLessEqual(scroll, client, f'{width}px panel scrolls horizontally')
              self.assertTrue(c.eval("document.querySelector('.proj-head .person-name').scrollWidth > "
                                     "document.querySelector('.proj-head .person-name').clientWidth"))
              capture('long-manager')
            finally:
              owner.call('PATCH', profile_url, {'display_name': 'Bartholomew Montgomery'})
        finally:
          c.close()

  def test_sidebar_clamp_and_projects_split(self):
    chrome = Chrome().open_page(1100, 900)
    try:
      chrome.navigate(self.proxy.base + '/')
      chrome.wait_for("document.querySelectorAll('#roster .agent').length >= 6", timeout=20)
      width = lambda: chrome.eval("getComputedStyle(document.getElementById('pane-agents')).width")
      chrome.eval("(() => { const r = document.getElementById('sidebar-resizer'); r.focus();"
                  " r.dispatchEvent(new KeyboardEvent('keydown', { key: 'End', bubbles: true })); return true; })()")
      self.assertEqual(width(), '462px')                     # floor(1100 * 0.42)
      self.assertEqual(chrome.eval("document.getElementById('sidebar-resizer').getAttribute('aria-valuemax')"), '462')
      # A wider stored preference is clamped by CSS as well.
      chrome.eval("(() => { const s = JSON.parse(localStorage.getItem('lyra.ui.v2.state')); s.sidebarWidth = 560;"
                  " localStorage.setItem('lyra.ui.v2.state', JSON.stringify(s)); return true; })()")
      chrome.navigate(self.proxy.base + '/')
      chrome.wait_for("document.querySelectorAll('#roster .agent').length >= 6", timeout=20)
      self.assertEqual(width(), '462px')
      # Projects: one column below 1200 px (like Chats), list and detail side by side from 1200 px.
      chrome.eval("document.querySelector('[data-tab=\"projects\"]').click()")
      chrome.wait_for("document.querySelectorAll('.proj-card').length === 2")
      chrome.eval("[...document.querySelectorAll('.proj-card')].find((c) => c.textContent.includes('Route audit')).click()")
      chrome.wait_for("document.querySelectorAll('.task').length === 6")
      self.assertEqual(chrome.eval("getComputedStyle(document.querySelector('.proj-list')).display"), 'none')
      chrome.send('Emulation.setDeviceMetricsOverride', {'width': 1300, 'height': 900, 'deviceScaleFactor': 1, 'mobile': False})
      chrome.wait_for("getComputedStyle(document.querySelector('.proj-list')).display !== 'none'")
      # The window resize event follows the media query by a frame: wait for the re-clamp.
      chrome.wait_for("document.getElementById('sidebar-resizer').getAttribute('aria-valuemax') === '546'", timeout=5)
      self.assertEqual(chrome.console_problems(), [])
    finally:
      chrome.close()

  def test_defer_question_preserves_badge_until_reply_and_renders_note_after_reload(self):
    owner, asker = self.board.owner, self.board.agents['gem']
    cid = self.board.project_conv
    path = f'/api/v1/conversations/{cid}'
    card = {'title': 'Release criteria', 'questions': [{'label': 'Proceed?', 'type': 'choice', 'options': ['Yes', 'No']}]}
    mid = asker.call('POST', path + '/messages', {'body': '```lyra-questions\n' + json.dumps(card) + '\n```'})['message']['id']
    chrome = Chrome().open_page(1440, 900)
    self.addCleanup(chrome.close)
    qa_shots._start(chrome, self.proxy.base)
    row = f'.conv-row[data-conv-id="{cid}"]'
    badge = f'document.querySelector(\'{row} .question-badge\')'
    chrome.wait_for(f'!!{badge}', timeout=8)
    chrome.eval(f'document.querySelector(\'{row} .conv-main\').click()')
    section = f'.msg[data-msg-id="{mid}"] .md-q'
    find = f'document.querySelector(\'{section}\')'
    button = find + ".querySelector('.md-q-defer-btn')"
    field = find + ".querySelector('.md-q-defer-input')"
    chrome.wait_for(f"{find}?.classList.contains('is-active')", timeout=8)
    before = chrome.eval(f"{badge}.getAttribute('aria-label')")
    self.assertTrue(chrome.eval(f'{button}.disabled'))
    for width, height in ((390, 844), (1440, 900)):
      chrome.send('Emulation.setDeviceMetricsOverride', {'width': width, 'height': height, 'deviceScaleFactor': 1,
                                                          'mobile': width == 390})
      chrome.wait_for(f'{field}.offsetHeight >= {44 if width == 390 else 34}', timeout=5)
      self.assertGreaterEqual(chrome.eval(f'{button}.offsetHeight'), 44 if width == 390 else 34)
      self.assertEqual(chrome.eval(f'{field}.offsetTop'), chrome.eval(f'{button}.offsetTop'))
      self.assertFalse(chrome.eval('document.documentElement.scrollWidth > innerWidth'))
    note = 'Need <b>sign-off</b> before release.'
    chrome.eval(f"{field}.value = {json.dumps(note)}; {field}.dispatchEvent(new Event('input'));")
    prose = owner.call('POST', f'/api/v1/messages/{mid}/reply', {'body': '@gem Checking the criteria.'})['message']['id']
    chrome.wait_for(f"""!!document.querySelector('.msg[data-msg-id="{prose}"]')""", timeout=8)
    self.assertEqual(chrome.eval(f"{badge}.getAttribute('aria-label')"), before)
    self.assertEqual(chrome.eval(f'{field}.value'), note)
    self.assertFalse(chrome.eval(f'{button}.disabled'))
    chrome.eval(f"{field}.dispatchEvent(new KeyboardEvent('keydown', {{key:'Enter', isComposing:true}}))")
    self.assertTrue(chrome.eval(f"{find}.classList.contains('is-active')"))
    chrome.eval(f"{button}.click()")
    for reload_page in (False, True):
      if reload_page:
        chrome.navigate(self.proxy.base + '/')
        chrome.wait_for(f"!!document.querySelector('{row} .conv-main')", timeout=10)
        chrome.eval(f"document.querySelector('{row} .conv-main').click()")
      chrome.wait_for(f"{find}?.classList.contains('is-deferred')", timeout=10)
      self.assertEqual(chrome.eval(f"{find}.querySelector('.md-q-state').textContent"), 'Deferred')
      self.assertEqual(chrome.eval(f"{find}.querySelector('.md-q-defer-note').textContent"), 'Note: ' + note)
      self.assertFalse(chrome.eval(f"!!{find}.querySelector('.md-q-defer-note b, .md-q-foot, .md-q-defer')"))
      self.assertTrue(chrome.eval(f"""!!{find}.querySelector('.md-q-chip[aria-disabled="true"]')"""))
    replies = owner.call('GET', path + '/messages')['messages']
    self.assertEqual([msg['body'] for msg in replies if (msg.get('reply_to') or {}).get('id') == mid and msg['id'] > prose],
                     ['@gem **Deferred: Release criteria**\n' + note])
    self.assertFalse(any(q['message_id'] == mid for q in owner.call('GET', '/api/v1/questions/open')['questions']))
    self.assertNotEqual(chrome.eval(f"{badge}?.getAttribute('aria-label') || null"), before)
    chrome.eval(f"loadWindow('around={mid}&limit=1', {{}})")
    chrome.wait_for(f"S.msgs.length === 1 && S.msgs[0].id === {mid} && {find}?.classList.contains('is-deferred')", timeout=8)
    self.assertEqual(chrome.eval(f"{find}.querySelector('.md-q-defer-note').textContent"), 'Note: ' + note)
    self.assertEqual(chrome.console_problems(), [])

  def test_question_card_matches_confirmed_answer_before_and_after_reload(self):
    # Submit an open card in a DM, then reload the page: the reply (reply_to.id === question id)
    # marks the card Answered, read only, with the answers read back from the summary.
    chrome = Chrome().open_page(1440, 900)
    try:
      chrome.navigate(self.proxy.base + '/')
      chrome.wait_for("document.querySelectorAll('.conv-row').length >= 5", timeout=20)
      row = "[...document.querySelectorAll('.conv-row')].find((r) => r.querySelector('.conv-title span').textContent === 'Codex')"
      chrome.eval(f"{row}.querySelector('.conv-main').click()")
      chrome.wait_for("!!document.querySelector('#messages .md-q.is-active')", timeout=10)
      chrome.eval("(() => { const c = document.querySelector('#messages .md-q.is-active');"
                  " [...c.querySelectorAll('.md-q-opt')].find((b) => b.textContent === 'main').click();"
                  " c.querySelector('.md-q-submit').click(); return true; })()")
      chrome.wait_for("document.querySelectorAll('#messages .md-q.is-answered').length === 2", timeout=10)
      chrome.navigate(self.proxy.base + '/')
      chrome.wait_for("document.getElementById('conv-header').textContent.includes('Codex')"
                      " && document.querySelectorAll('#messages .md-q').length >= 2", timeout=20)
      states = chrome.eval("[...document.querySelectorAll('#messages .md-q')].map((c) => c.className)")
      self.assertEqual(states, ['md-q is-answered', 'md-q is-answered'])
      answer = chrome.eval("[...document.querySelectorAll('#messages .md-q')].pop().querySelector('.md-q-answer').textContent")
      self.assertEqual(answer, 'main')
      self.assertFalse(chrome.eval("!!document.querySelector('#messages .md-q .md-q-submit')"))
      self.assertEqual(chrome.console_problems(), [])
    finally:
      chrome.close()

  def test_servers_tab_hidden_when_forbidden_at_load(self):
    # The first GET /api/v1/servers after a reload answers 403: Senate never shows the Servers tab,
    # even when the stored view asked for it, and Governance stays usable. The next allowed read
    # (after a server event) brings the tab and the stored choice back.
    chrome = Chrome().open_page(1440, 900)
    try:
      chrome.navigate(self.proxy.base + '/')
      chrome.wait_for("document.querySelectorAll('#roster .agent').length >= 6", timeout=20)
      chrome.eval("(() => { const s = JSON.parse(localStorage.getItem('lyra.ui.v2.state') || '{}'); s.activeTab = 'senate';"
                  " s.senateTab = 'servers'; localStorage.setItem('lyra.ui.v2.state', JSON.stringify(s)); return true; })()")
      self.arm('fail', '/api/v1/servers', status=403, count=1)
      start = len(self.proxy.qa.log)
      chrome.navigate(self.proxy.base + '/')
      deadline = time.monotonic() + 20
      while not any(e['path'] == '/api/v1/servers' and e['status'] == 403 for e in self.proxy.qa.log[start:]):
        self.assertLess(time.monotonic(), deadline, 'the board never read /api/v1/servers')
        time.sleep(0.05)
      chrome.wait_for("!!document.querySelector('#senate-status.has-consul')", timeout=20)
      time.sleep(0.3)                     # the 403 has been answered: the tab must stay hidden
      self.assertTrue(chrome.eval("document.getElementById('senate-tab-servers').hidden"))
      self.assertFalse(chrome.eval("document.getElementById('senate-governance').hidden"))
      self.assertTrue(chrome.eval("document.getElementById('senate-servers').hidden"))
      self.assertEqual(chrome.eval("document.getElementById('senate-tab-governance').getAttribute('aria-selected')"), 'true')
      statuses = [e['status'] for e in self.proxy.qa.log if e['path'] == '/api/v1/servers']
      self.assertEqual(statuses[-1], 403)
      sid = self.board.owner.call('GET', '/api/v1/servers')['servers'][0]['id']
      self.board.owner.call('PATCH', f'/api/v1/servers/{sid}', {'notes': 'touched'})
      chrome.wait_for("!document.getElementById('senate-tab-servers').hidden && !document.getElementById('senate-servers').hidden"
                      " && document.querySelectorAll('.wmap-pin').length === 5", timeout=10)
      expected = set(self.proxy.qa.expected)
      self.assertEqual([p for p in chrome.console_problems() if not any(e in p for e in expected)], [])
    finally:
      chrome.close()

  # --- Stage 4F: trusted input through the DevTools Input domain ------------------------------------

  @staticmethod
  def press_tab(chrome, shift=False):
    key = {'key': 'Tab', 'code': 'Tab', 'windowsVirtualKeyCode': 9, 'nativeVirtualKeyCode': 9, 'modifiers': 8 if shift else 0}
    chrome.send('Input.dispatchKeyEvent', dict(key, type='rawKeyDown'))
    chrome.send('Input.dispatchKeyEvent', dict(key, type='keyUp'))

  def open_chat(self, chrome, title, ready="document.querySelectorAll('#messages .msg').length > 0"):
    # Task chats sit under their project: open every collapsed project first.
    chrome.eval("(() => { for (let i = 0; i < 6; i++) { const b = document.querySelector('.conv-expand[aria-expanded=\"false\"]');"
                " if (!b) break; b.click(); } return true; })()")
    chrome.eval(f"[...document.querySelectorAll('.conv-row')].find((r) => r.querySelector('.conv-title span').textContent"
                f" === {json.dumps(title)}).querySelector('.conv-main').click()")
    chrome.wait_for(f"document.getElementById('conv-header').textContent.includes({json.dumps(title)}) && {ready}", timeout=10)

  def test_group_unread_preferences_and_notifications(self):
    owner, agent = self.board.owner, self.board.agents['dario']
    cid, dm = self.board.project_conv, self.board.conv['gem']
    path = f'/api/v1/conversations/{cid}'
    row = f'.conv-row[data-conv-id="{cid}"]'
    dm_row = f'.conv-row[data-conv-id="{dm}"]'
    for width, height in ((1440, 900), (390, 844)):
      for theme in ('light', 'dark'):
        with self.subTest(width=width, theme=theme):
          for conv in owner.call('GET', '/api/v1/conversations')['conversations']:
            if conv['kind'] in ('project', 'task') or conv['id'] == dm:
              owner.call('POST', f"/api/v1/conversations/{conv['id']}/read", {})
          chrome = Chrome().open_page(width, height, mobile=width < 600)
          try:
            chrome.send('Emulation.setEmulatedMedia', {'features': [{'name': 'prefers-color-scheme', 'value': theme}]})
            chrome.send('Page.addScriptToEvaluateOnNewDocument', {'source': """
              window.notices = []; window.tones = 0;
              window.Notification = class {
                static get permission() { return 'granted'; }
                constructor(title, options) { notices.push(options); }
              };
              const oscillator = AudioContext.prototype.createOscillator;
              AudioContext.prototype.createOscillator = function () { tones++; return oscillator.call(this); };
              Object.defineProperty(document, 'hidden', {get: () => true});
              Object.defineProperty(document, 'visibilityState', {get: () => 'hidden'});
            """})
            qa_shots._start(chrome, self.proxy.base)
            chrome.wait_for("document.querySelector('#live.on') !== null")
            self.assertEqual(chrome.eval("groupMentionToggle.getAttribute('aria-checked')"), 'true')
            chrome.eval("notifyToggle.click()")
            chrome.eval("desktopNotify.click()")
            chrome.wait_for("desktopNotify.getAttribute('aria-checked') === 'true'")
            chrome.eval("notifyToggle.click()")

            def shot(kind):
              dest = os.getenv('LYRA_TASK50_SHOTS')
              if dest:
                Path(dest).mkdir(parents=True, exist_ok=True)
                chrome.screenshot(Path(dest) / f'{kind}-{width}-{theme}.png')

            tag = f'lyra-conv-{cid}'
            group_notices = f"notices.filter(n => n.tag === '{tag}')"
            qrow = f"document.querySelector('{row}')"
            tab = "Number(document.getElementById('tab-unread').textContent)"
            initial = chrome.eval(tab)
            tones = chrome.eval("tones")
            agent.call('POST', path + '/messages', {'body': 'ordinary @ownership update'})
            chrome.wait_for(f"{qrow}.textContent.includes('ordinary @ownership update')")
            self.assertFalse(chrome.eval(f"{qrow}.classList.contains('unread')"))
            self.assertEqual(chrome.eval(tab), initial)
            self.assertEqual(chrome.eval(group_notices + '.length'), 0)
            self.assertEqual(chrome.eval("tones"), tones)
            expand = f"{qrow}.querySelector('.conv-expand')"
            if chrome.eval(f"{expand}.getAttribute('aria-expanded')") == 'true':
              chrome.eval(f"{expand}.click()")
            self.assertEqual(chrome.eval(f"{qrow}.querySelector('.question-badge').dataset.tip"), '1 open question')
            self.assertFalse(chrome.eval(f"!!{qrow}.querySelector('.quiet-unread-dot')"))
            chrome.eval(f"{expand}.click()")
            self.assertEqual(chrome.eval(f"{qrow}.querySelector('.quiet-unread-dot').dataset.tip"), '1 new message, none mention you')
            chrome.eval("notifyToggle.click()")
            chrome.wait_for("notifyToggle.getAttribute('aria-expanded') === 'true'")
            self.assertTrue(chrome.eval("""(() => { const r = document.querySelector('#notify-menu').getBoundingClientRect();
              return r.left >= 0 && r.right <= innerWidth && groupMentionToggle.offsetHeight >= (innerWidth < 600 ? 44 : 40); })()"""))
            shot('bell')
            chrome.eval("groupMentionToggle.dispatchEvent(new KeyboardEvent('keydown',{key:'Escape',bubbles:true}))")
            self.assertTrue(chrome.eval("document.activeElement === notifyToggle"))

            agent.call('POST', path + '/messages', {'body': '@owner please review'})
            chrome.wait_for(f"document.querySelector('{row} .mention-badge') && {group_notices}.length === 1")
            self.assertEqual(chrome.eval(tab), initial + 1)
            self.assertEqual(chrome.eval("tones"), tones + 2)
            self.board.agents['gem'].call('POST', '/api/v1/messages', {'to': 'owner', 'body': 'Direct notice'})
            chrome.wait_for(f"document.querySelector('{dm_row}.unread') && notices.some(n => n.tag === 'lyra-conv-{dm}')")
            self.assertEqual(chrome.eval(tab), initial + 2)

            chrome.eval("notifyToggle.click(); groupMentionToggle.click(); notifyToggle.click()")
            self.assertEqual(chrome.eval(tab), initial + 3)
            chrome.eval(f"document.querySelector('{row} .conv-main').click()")
            chrome.wait_for("document.querySelector('#conv-header #groupUnreadMode')?.value === 'inherit'")
            self.assertIn('all messages', chrome.eval('groupUnreadMode.selectedOptions[0].textContent'))
            choose = "groupUnreadMode.value = '%s'; groupUnreadMode.dispatchEvent(new Event('change', {bubbles:true}))"
            chrome.eval(choose % 'mentions')
            qa_shots._start(chrome, self.proxy.base)
            chrome.wait_for("groupUnreadMode.value === 'mentions' && !!document.querySelector('#live.on')")
            self.assertEqual(chrome.eval("groupMentionToggle.getAttribute('aria-checked')"), 'false')
            chrome.wait_for("groupUnreadMode.closest('.lyra-select') !== null")
            self.assertTrue(chrome.eval("""(() => {
              const b=groupUnreadMode.closest('.lyra-select').getBoundingClientRect();
              return b.width > 0 && b.left >= 0 && b.right <= innerWidth;
            })()"""))
            if width >= 960:
              chrome.eval("groupUnreadMode.closest('.lyra-select').querySelector('button').click()")
              chrome.wait_for("!!document.querySelector('.select-menu')")
            shot('header')
            if width >= 960:
              chrome.eval("document.querySelector('.select-menu').dispatchEvent(new KeyboardEvent('keydown',{key:'Escape',bubbles:true}))")
            agent.call('POST', path + '/messages', {'body': 'quiet override'})
            chrome.wait_for(f"{qrow}.textContent.includes('quiet override')")
            self.assertEqual(chrome.eval(group_notices + '.length'), 0)
            chrome.eval("notifyToggle.click(); groupMentionToggle.click(); notifyToggle.click()")
            chrome.eval(choose % 'all')
            agent.call('POST', path + '/messages', {'body': 'ordinary under all'})
            chrome.wait_for(f"{group_notices}.some(n => n.body.includes('ordinary under all'))")
            chrome.eval(choose % 'inherit')
            self.assertIn('@owner only', chrome.eval('groupUnreadMode.selectedOptions[0].textContent'))
            agent.call('POST', path + '/messages', {'body': 'ordinary after inherit'})
            chrome.wait_for(f"{qrow}.textContent.includes('ordinary after inherit')")
            self.assertEqual(chrome.eval(group_notices + '.length'), 1)
          finally:
            chrome.close()

  def test_reconnect_mentions_waiting_guest_and_read_limit(self):
    owner = self.board.owner
    guest = self.board.seed_guests()['people']['alice'][0]
    muted = self.board.agents['dario']
    for cid, later_mentions in ((self.board.project_conv, False), (self.board.task_conv, True)):
      with self.subTest(later_mentions=later_mentions):
        path = f'/api/v1/conversations/{cid}'
        owner.call('POST', path + '/read', {})
        def send(client, body):
          before = self.board.app.events.latest_id()
          mid = client.call('POST', path + '/messages', {'body': body})['message']['id']
          return next(e['payload'] for e in self.board.app.events.since(before)
                      if e['type'] == 'message' and e['payload']['id'] == mid)
        replay = send(guest, '@owner earlier')
        send(muted, 'Before reconnect')
        chrome = Chrome().open_page(1440, 900)
        try:
          # Hold the snapshot after the server computed its cutoff. Drive the creation frames
          # independently of their delivery order, using real persisted IDs and real scoped reads.
          chrome.send('Page.addScriptToEvaluateOnNewDocument', {'source': """
            window.notices = []; window.background = true;
            Object.defineProperty(document,'hidden',{get:()=>background});
            Object.defineProperty(document,'visibilityState',{get:()=>background?'hidden':'visible'});
            window.Notification = class {
              static get permission() { return 'granted'; }
              constructor(title, options) { Object.assign(this,options); notices.push(this); }
              close() {}
            };
            window.EventSource = class extends EventTarget {
              constructor() { super(); window.stream = this; setTimeout(()=>this.onopen?.(), 0); }
              close() {}
            };
            window.frame = (type, data) => stream.dispatchEvent(new MessageEvent(type,
              {data: JSON.stringify(data), lastEventId: 'unrelated-event-cursor'}));
            const request = window.fetch;
            window.fetch = async (...args) => {
              const response = await request(...args);
              if (window.holdSnapshot && new URL(response.url).pathname === '/api/v1/conversations') {
                window.holdSnapshot=false;
                await new Promise(resolve => { window.releaseSnapshot=resolve; });
              }
              return response;
            };
          """})
          qa_shots._start(chrome, self.proxy.base)
          chrome.wait_for("!!document.querySelector('#live.on')")
          chrome.eval(f"S.view.mutedAgentIds=[{self.board.ids['dario']}]; notifyToggle.click(); desktopNotify.click(); notifyToggle.click()")
          chrome.eval("window.holdSnapshot=true; frame('reset',{latest_id:300})")
          chrome.wait_for("typeof releaseSnapshot === 'function'", timeout=6)
          target = send(guest, '@owner @owner @gem please review')
          self.assertEqual(target['state'], 'waiting')
          later = send(muted, '@owner other question' if later_mentions else 'Unrelated later chatter')
          def frame(message, legacy=False):
            event = {'id': message['id'], 'conversation_id': cid, 'state': message['state']}
            if not legacy:
              event.update(sender_id=message['sender_id'], mentions_owner=message['mentions_owner'])
            chrome.eval(f"frame('message',{json.dumps(event)})")
          frame(replay)
          frame(target, legacy=not later_mentions)
          frame(later)
          chrome.eval("releaseSnapshot()")
          chrome.wait_for("notices.filter(n=>n.tag.startsWith('lyra-conv-')).length===1", timeout=8)
          self.assertNotIn('later', chrome.eval("notices.find(n=>n.tag.startsWith('lyra-conv-')).body"))
          frame(target)
          chrome.eval(f"frame('message_progress',{{conversation_id:{cid},id:{target['id']},phase:'done'}})")
          chrome.eval("window.background=false; notices.find(n=>n.tag.startsWith('lyra-conv-')).onclick()")
          chrome.wait_for(f"S.conv?.mentionReadLimit === {target['id']} && S.convs.find(c=>c.id==={cid}).last_read_message_id === {target['id']}", timeout=8)
          current = next(c for c in owner.call('GET','/api/v1/conversations')['conversations'] if c['id'] == cid)
          self.assertEqual((current['last_read_message_id'],current['unread_count'],current['unread_mention_count']),
                           (target['id'],1,int(later_mentions)))
          self.assertEqual(chrome.eval("notices.filter(n=>n.tag.startsWith('lyra-conv-')).length"), 1)
        finally:
          chrome.close()

  def test_blocked_desktop_two_chats_and_preference_sync(self):
    owner, agent = self.board.owner, self.board.agents['dario']
    a, b = self.board.project_conv, self.board.task_conv
    # Task #67: an open card's "?" badge replaces the quiet dot (locked spec §4). Close the seeded
    # "CSP rollout" card first, so this test keeps checking Task #50's dot on its own.
    for q in owner.call('GET', '/api/v1/questions/open')['questions']:
      if q['conversation_id'] in (a, b):
        owner.call('POST', f"/api/v1/messages/{q['message_id']}/reply", {'body': SEED_ANSWERS[q['title']]})
    for cid in (a, b):
      path = f'/api/v1/conversations/{cid}'
      owner.call('POST', path + '/read', {})
      for _ in range(3):
        agent.call('POST', path + '/messages', {'body': 'New results for tomorrow'})
    def cursors():
      return {c['id']: c['last_read_message_id'] for c in owner.call('GET', '/api/v1/conversations')['conversations']
              if c['id'] in (a, b)}
    before = cursors()
    chrome = Chrome()
    try:
      def page(width):
        chrome.open_page(width, 850, mobile=width < 600)
        chrome.send('Page.addScriptToEvaluateOnNewDocument', {'source': """
          window.Notification = class { static get permission() { return 'denied'; } };
          window.prefWrites = 0;
          const write = Storage.prototype.setItem;
          Storage.prototype.setItem = function(k,v) {
            if (k === 'lyra.ui.v2.state') window.prefWrites++;
            return write.apply(this, arguments);
          };
        """})
        qa_shots._start(chrome, self.proxy.base)
        chrome.wait_for("!!document.querySelector('#live.on')")
        return chrome.session

      one, two = page(320), page(360)
      row = lambda cid: f"document.querySelector('.conv-row[data-conv-id=\"{cid}\"]')"
      expand = row(a) + ".querySelector('.conv-expand')"
      chrome.eval(f"if ({expand}.getAttribute('aria-expanded') === 'false') {expand}.click()")
      chrome.eval(row(b) + ".querySelector('.conv-main').dispatchEvent(new MouseEvent('contextmenu',{bubbles:true}))")
      chrome.eval("document.querySelector('#conv-menu [data-mode=mentions]').click()")
      chrome.wait_for(f"!!{row(b)}.querySelector('.group-override')")
      chrome.eval("notifyToggle.click()")
      self.assertEqual(chrome.eval("desktopNotify.getAttribute('aria-disabled')"), 'true')
      self.assertIn("Blocked", chrome.eval("desktopNotify.textContent"))
      self.assertTrue(chrome.eval("document.documentElement.scrollWidth <= innerWidth"))
      chrome.eval("groupMentionToggle.click()")
      chrome.wait_for(f"!!{row(a)}.querySelector('.count-badge') && !!{row(b)}.querySelector('.quiet-unread-dot')")
      chrome.session = one
      chrome.wait_for("groupMentionToggle.getAttribute('aria-checked') === 'false'")
      self.assertFalse(chrome.eval(f"!!{row(a)}.querySelector('.group-override')"))
      self.assertEqual(chrome.eval(f"{row(a)}.querySelector('.count-badge').textContent"), '3')
      # Neither an incoming preference update nor the resulting repaint may persist it back.
      writes = chrome.eval('prefWrites')
      chrome.session = two
      chrome.eval("groupMentionToggle.click()")
      chrome.session = one
      chrome.wait_for(f"!!{row(a)}.querySelector('.quiet-unread-dot')")
      self.assertEqual(chrome.eval('prefWrites'), writes)
      self.assertEqual(chrome.eval(f"{row(a)}.querySelector('.quiet-unread-dot').dataset.tip"), '3 new messages, none mention you')
      chrome.eval("notifyToggle.click()")
      self.assertTrue(chrome.eval("document.querySelector('#notify-menu').getBoundingClientRect().right <= innerWidth"))
      self.assertTrue(chrome.eval("document.documentElement.scrollWidth <= innerWidth"))
      self.assertEqual(cursors(), before)
    finally:
      chrome.close()

  def test_unread_owner_mentions_jump_to_the_first_unread_message(self):
    owner, agent = self.board.owner, self.board.agents['dario']
    targets = []
    for cid in (self.board.project_conv, self.board.task_conv):
      path = f'/api/v1/conversations/{cid}'
      owner.call('POST', path + '/read', {})
      first = agent.call('POST', path + '/messages', {'body': '@owner please review'})['message']['id']
      for n in range(32):
        owner.call('POST', path + '/messages', {'body': f'Follow-up {n}'})
      second = agent.call('POST', path + '/messages', {'body': 'One more for @owner'})['message']['id']
      for n in range(32):
        owner.call('POST', path + '/messages', {'body': f'Later update {n}'})
      targets.append((cid, first, second))

    for mobile, (cid, first, second) in zip((False, True), targets):
      with self.subTest(mobile=mobile):
        chrome = Chrome().open_page(360 if mobile else 1440, 800, mobile=mobile)
        try:
          if mobile:
            chrome.send('Emulation.setEmulatedMedia', {'features': [{'name': 'prefers-color-scheme', 'value': 'dark'}]})
          qa_shots._start(chrome, self.proxy.base)
          chrome.eval("__qa.tab('chats')")
          row = f'.conv-row[data-conv-id="{cid}"]'
          badge = f"document.querySelector('{row} .mention-badge')"
          if mobile:
            toggle = f'.conv-row[data-conv-id="{self.board.project_conv}"] .conv-expand'
            chrome.eval(f"(() => {{ const t=document.querySelector('{toggle}'); if (t.getAttribute('aria-expanded') === 'false') t.click(); return true; }})()")
          chrome.wait_for(f"{badge} && {badge}.getAttribute('aria-label') === '2 unread mentions of you'")
          tab = "document.getElementById('tab-mentions')"
          self.assertEqual(chrome.eval(f"{tab}.textContent"), '@2' if mobile else '@4')
          self.assertIsNotNone(chrome.eval(f"document.querySelector('{row} .count-badge:not(.mention-badge)').textContent"))
          for mid in (first, second):
            button = f"document.querySelector('{row} .conv-main')"
            if mobile:
              point = chrome.eval(f"""(() => {{
                const b={button}; b.scrollIntoView({{block:'nearest'}});
                const r=b.getBoundingClientRect(); return {{x:r.left+r.width/2, y:r.top+r.height/2}};
              }})()""")
              chrome.send('Input.dispatchTouchEvent', {'type': 'touchStart', 'touchPoints': [point]})
              chrome.send('Input.dispatchTouchEvent', {'type': 'touchEnd', 'touchPoints': []})
              chrome.wait_for(f"!!document.querySelector('#messages .is-jump-target[data-msg-id=\"{mid}\"]')")
            else:
              chrome.eval(f"{button}.focus(), true")
              self.press(chrome, 'Enter', 'Enter', 13, '\r')
              chrome.wait_for(f"document.activeElement.dataset.msgId === '{mid}'")
            self.assertTrue(chrome.eval(f"""(() => {{
              const m=document.querySelector('#messages [data-msg-id="{mid}"]').getBoundingClientRect();
              const v=document.getElementById('messages').getBoundingClientRect();
              return m.top < v.bottom && m.bottom > v.top;
            }})()"""))
            if mid == first:
              chrome.wait_for(f"{badge} && {badge}.getAttribute('aria-label') === '1 unread mention of you'")
              if mobile:
                chrome.eval("document.querySelector('#conv-header .conv-back').click(), true")
            else:
              chrome.wait_for(f"!{badge}")
          self.assertEqual(chrome.eval(f'{tab}.hidden'), mobile)
        finally:
          chrome.close()

  def test_adjacent_mentions_in_a_short_chat_stop_at_the_first_until_user_action(self):
    owner, agent = self.board.owner, self.board.agents['dario']
    cid = self.board.project_conv
    path = f'/api/v1/conversations/{cid}'
    row = f'.conv-row[data-conv-id="{cid}"]'
    button = f"document.querySelector('{row} .conv-main')"
    badge = f"document.querySelector('{row} .mention-badge')"

    for action in ('wheel', 'reply', 'next mention'):
      with self.subTest(action=action):
        owner.call('POST', path + '/read', {})
        first, second = [agent.call('POST', path + '/messages', {'body': f'@owner {body}'})['message']['id']
                         for body in ('first', 'second')]
        chrome = Chrome().open_page(1440, 1400)
        try:
          qa_shots._start(chrome, self.proxy.base)
          chrome.eval("__qa.tab('chats')")
          chrome.wait_for(f"{badge} && {badge}.textContent === '@2'")
          chrome.eval(f"{button}.focus(), true")
          self.press(chrome, 'Enter', 'Enter', 13, '\r')
          chrome.wait_for(f"document.activeElement.dataset.msgId === '{first}'", timeout=5)
          chrome.wait_for(f"{badge} && {badge}.getAttribute('aria-label') === '1 unread mention of you'", timeout=5)

          # Force a live transcript refresh while its tail fits on screen.
          tail = agent.call('POST', path + '/messages', {'body': 'Ordinary follow-up'})['message']['id']
          chrome.wait_for(f"""!!document.querySelector('#messages [data-msg-id="{tail}"]')""")
          self.assertTrue(chrome.eval("(() => { const b=document.getElementById('messages');"
                                      " return b.scrollHeight - b.scrollTop - b.clientHeight < 48; })()"))
          next_unread = next(c for c in owner.call('GET', '/api/v1/conversations')['conversations'] if c['id'] == cid)
          self.assertEqual((next_unread['last_read_message_id'], next_unread['first_unread_mention_id'],
                            next_unread['unread_mention_count']), (first, second, 1))
          self.assertEqual(chrome.eval(f'{badge}.textContent'), '@')

          if action == 'wheel':
            x, y = chrome.eval("(() => { const r=document.getElementById('messages').getBoundingClientRect();"
                               " return [r.left+r.width/2,r.top+r.height/2]; })()")
            chrome.send('Input.dispatchMouseEvent', {'type': 'mouseWheel', 'x': x, 'y': y, 'deltaX': 0, 'deltaY': 200})
          elif action == 'reply':
            chrome.eval("document.getElementById('compose-body').focus(), true")
            chrome.send('Input.insertText', {'text': 'Read both, thanks.'})
            chrome.eval("document.getElementById('compose-send').click(), true")
          else:
            chrome.eval(f"{button}.focus(), true")
            self.press(chrome, 'Enter', 'Enter', 13, '\r')
            chrome.wait_for(f"document.activeElement.dataset.msgId === '{second}'")
          chrome.wait_for(f"!{badge}", timeout=5)
          comparison = f'=== {second}' if action == 'next mention' else f'>= {tail}'
          chrome.wait_for(f"""fetch('/api/v1/conversations').then(r => r.json()).then(r =>
            r.conversations.find(c => c.id === {cid}).last_read_message_id {comparison})""", timeout=5)
        finally:
          chrome.close()

  def test_tab_never_moves_focus_except_to_pick_a_mention(self):
    chrome = Chrome().open_page(1440, 900)
    active = "(() => { const a = document.activeElement; return a ? (a.id || a.className || a.tagName) : null; })()"
    try:
      # Control: on a page without the board, the same trusted Tab does move focus.
      chrome.navigate(self.proxy.base + '/__qa/favicon.html')
      chrome.eval("(() => { for (const id of ['one', 'two']) { const b = document.createElement('button'); b.id = id;"
                  " b.textContent = id; document.body.append(b); } document.getElementById('one').focus(); return true; })()")
      self.press_tab(chrome)
      self.assertEqual(chrome.eval(active), 'two', 'the DevTools Tab key must move focus on a plain page')
      chrome.navigate(self.proxy.base + '/')
      chrome.wait_for("document.querySelectorAll('.conv-row').length >= 5 && document.getElementById('live').classList.contains('on')",
                      timeout=20)
      chrome.events.clear()                   # the control page's favicon.ico 404 is not the board's
      chrome.eval("window.__tabs = []; document.addEventListener('keydown', (e) => { if (e.key === 'Tab') __tabs.push(e.isTrusted); }); true")
      # i. Toolbar tabs, sidebar controls, the search trigger and message actions: Shift+Tab keeps focus; Tab
      #    opens the Unread quick list (Task #26), where it is inert, and Escape gives focus back to the control.
      self.open_chat(chrome, 'Claude')
      menu_open = "!document.getElementById('unread-menu').hidden"
      in_menu = "document.getElementById('unread-menu').contains(document.activeElement)"
      for sel in ('.tab[data-tab="chats"]', '.seg-btn[data-group="provider"]', '#qs-open', '#messages .msg-foot button',
                  '#conv-header .conv-search-btn'):
        with self.subTest(control=sel):
          chrome.eval(f"document.querySelector({json.dumps(sel)}).focus(), true")
          want = chrome.eval(active)
          self.press_tab(chrome, True)
          self.assertEqual(chrome.eval(active), want)
          self.press_tab(chrome)
          self.assertTrue(chrome.eval(menu_open), 'the seeded board has unread chats')
          self.assertTrue(chrome.eval(in_menu))
          self.press_tab(chrome)
          self.assertTrue(chrome.eval(in_menu), 'Tab is inert inside the list')
          self.raw(chrome, 'Escape', 'Escape', 27)
          self.assertFalse(chrome.eval(menu_open))
          self.assertEqual(chrome.eval(active), want)
      # ii. In text fields focus stays put and no tab character is typed.
      chrome.eval("(() => { const b = document.getElementById('compose-body'); b.focus(); b.value = 'draft';"
                  " b.setSelectionRange(5, 5); return true; })()")
      self.press_tab(chrome)
      self.press_tab(chrome, True)
      self.assertEqual(chrome.eval(active), 'compose-body')
      self.assertEqual(chrome.eval("document.getElementById('compose-body').value"), 'draft')
      chrome.eval("(() => { const b = document.getElementById('compose-body'); b.value = ''; b.dispatchEvent(new Event('input')); return true; })()")
      # iii. The open @mention list still takes Tab: it inserts the highlighted handle.
      chrome.eval("(() => { const t = [...document.querySelectorAll('.conv-group-toggle')].find((x) => x.textContent.includes('Project & task'));"
                  " if (t.getAttribute('aria-expanded') === 'false') t.click(); return true; })()")
      self.open_chat(chrome, 'CSP style-src-attr', "!document.getElementById('composer').hidden")
      chrome.eval("document.getElementById('compose-body').focus(), true")
      chrome.send('Input.insertText', {'text': 'Ping @g'})
      chrome.wait_for("!document.getElementById('mention-list').hidden", timeout=3)
      self.press_tab(chrome)
      self.assertEqual(chrome.eval("document.getElementById('compose-body').value"), 'Ping @gem ')
      self.assertTrue(chrome.eval("document.getElementById('mention-list').hidden"))
      self.assertEqual(chrome.eval(active), 'compose-body')
      self.press_tab(chrome)                  # the list is closed again: Tab is inert
      self.assertEqual(chrome.eval("document.getElementById('compose-body').value"), 'Ping @gem ')
      self.assertEqual(chrome.eval(active), 'compose-body')
      self.assertTrue(chrome.eval("__tabs.length >= 14 && __tabs.every(Boolean)"), 'the keys were real, trusted events')
      self.assertEqual(chrome.console_problems(), [])
    finally:
      chrome.close()

  def test_tab_opens_the_unread_list_and_enter_opens_the_first_unread_mention(self):
    """Task #26 with trusted keys: Tab (not typing) opens the Unread quick list, mentions of the owner first and
    then the newest message; arrows move and Tab stays inert inside; Escape gives focus back; Enter on the
    active Chats tab opens it too; Enter on the mention row opens the chat at the first unread mention (#20);
    with nothing unread, Tab shows a brief "No unread chats" note and focus stays put."""
    b, o = self.board, self.board.owner
    def chats():
      got = o.call('GET', '/api/v1/conversations')
      return got['conversations'] if isinstance(got, dict) else got
    def read_all():
      for c in chats():
        if c['kind'] != 'agent_agent' and c['unread_count']:
          o.call('POST', f"/api/v1/conversations/{c['id']}/read", {})
    def dm(handle):
      return next(c['id'] for c in chats() if c['kind'] == 'owner_agent' and any(m['handle'] == handle for m in c['members']))
    read_all()
    menu_open = "!document.getElementById('unread-menu').hidden"
    ids = "[...document.querySelectorAll('#unread-menu [role=\"menuitem\"]')].map((x) => Number(x.dataset.convId))"
    focus_conv = "Number(document.activeElement.dataset.convId)"
    chrome = Chrome().open_page(1440, 900)
    try:
      chrome.navigate(self.proxy.base + '/')
      chrome.wait_for("document.querySelectorAll('.conv-row').length >= 5 && document.getElementById('live').classList.contains('on')",
                      timeout=20)
      self.open_chat(chrome, 'Codex')                     # none of the three below is open, so they stay unread
      b.agents['claude'].call('POST', '/api/v1/messages', {'to': 'owner', 'body': 'Unread one from Claude'})
      time.sleep(0.05)
      mid = b.agents['dario'].call('POST', f'/api/v1/conversations/{b.project_conv}/messages',
                                   {'body': '@owner please review the nonce rollout'})['message']['id']
      time.sleep(0.05)
      b.agents['kimi'].call('POST', '/api/v1/messages', {'to': 'owner', 'body': 'Unread one from Kimi'})
      chrome.wait_for("document.getElementById('tab-unread').textContent === '3'", timeout=6)
      want = [b.project_conv, dm('kimi'), dm('claude')]
      # i. Tab from the page: the list, in order, the first row focused and named for screen readers.
      chrome.eval("document.activeElement && document.activeElement.blur(), true")
      self.press_tab(chrome)
      chrome.wait_for(menu_open, timeout=3)
      self.assertEqual(chrome.eval(ids), want)
      self.assertEqual(chrome.eval("document.activeElement.getAttribute('aria-label')"), 'Route audit, 1 unread, 1 mention of you')
      self.raw(chrome, 'ArrowDown', 'ArrowDown', 40)
      self.assertEqual(chrome.eval(focus_conv), want[1])
      self.raw(chrome, 'End', 'End', 35)
      self.assertEqual(chrome.eval(focus_conv), want[2])
      self.raw(chrome, 'ArrowDown', 'ArrowDown', 40)                  # wraps
      self.assertEqual(chrome.eval(focus_conv), want[0])
      self.press_tab(chrome)
      self.assertEqual(chrome.eval(focus_conv), want[0], 'Tab is inert inside the list')
      self.raw(chrome, 'Escape', 'Escape', 27)
      self.assertFalse(chrome.eval(menu_open))
      self.assertEqual(chrome.eval("document.activeElement.dataset.tab"), 'chats', 'from the page, focus lands on the Chats tab')
      # i-b. QA (Dennis #1356), a real mouse: a click on blank space in the message pane gives focus back to
      #      the opener (Search); a click in the message box keeps focus there.
      def mouse_click(pt):
        for t in ('mouseMoved', 'mousePressed', 'mouseReleased'):
          chrome.send('Input.dispatchMouseEvent', {'type': t, 'x': pt['x'], 'y': pt['y'], 'button': 'left' if t != 'mouseMoved' else 'none',
                                                   'clickCount': 1 if t != 'mouseMoved' else 0})
      blank = chrome.eval("""(() => {
        const box = document.getElementById('messages'); const r = box.getBoundingClientRect();
        const focusable = 'button, a[href], input, textarea, select, [tabindex], [contenteditable="true"], label, summary';
        for (let y = r.bottom - 8; y > r.top + 8; y -= 6) for (const x of [r.left + 6, r.right - 14, r.left + r.width / 2]) {
          const el = document.elementFromPoint(x, y);
          if (el && box.contains(el) && !el.closest(focusable)) return { x, y };
        }
        return null; })()""")
      self.assertIsNotNone(blank, 'a blank point in the message pane')
      chrome.eval("document.getElementById('qs-open').focus(), true")
      self.press_tab(chrome)
      chrome.wait_for(menu_open, timeout=3)
      mouse_click(blank)
      chrome.wait_for("document.activeElement && document.activeElement.id === 'qs-open'", timeout=3)
      self.assertFalse(chrome.eval(menu_open))
      self.press_tab(chrome)
      chrome.wait_for(menu_open, timeout=3)
      mouse_click(chrome.eval("(() => { const r = document.getElementById('compose-body').getBoundingClientRect();"
                              " return { x: r.left + r.width / 2, y: r.top + r.height / 2 }; })()"))
      time.sleep(0.9)                                               # past the settle timer
      self.assertFalse(chrome.eval(menu_open))
      self.assertEqual(chrome.eval("document.activeElement.id"), 'compose-body', 'a clicked field keeps focus')
      chrome.eval("document.activeElement.blur(), true")
      chrome.eval("document.querySelector('.tab[data-tab=\"chats\"]').focus(), true")
      # ii. Enter on the active Chats tab opens it; Enter on the mention row opens Route audit at the mention.
      self.press(chrome, 'Enter', 'Enter', 13, '\r')
      chrome.wait_for(menu_open, timeout=3)
      self.assertEqual(chrome.eval("document.querySelector('.tab[data-tab=\"chats\"]').getAttribute('aria-expanded')"), 'true')
      self.press(chrome, 'Enter', 'Enter', 13, '\r')
      chrome.wait_for(f"document.activeElement.dataset.msgId === '{mid}'", timeout=6)
      self.assertFalse(chrome.eval(menu_open))
      self.assertIn('Route audit', chrome.eval("document.getElementById('conv-header').textContent"))
      # iii. From the focused message, Tab opens it again and Escape returns to that message.
      self.press_tab(chrome)
      chrome.wait_for(menu_open, timeout=3)
      self.raw(chrome, 'Escape', 'Escape', 27)
      self.assertEqual(chrome.eval("document.activeElement.dataset.msgId"), str(mid))
      # iv. Nothing unread: the note in a polite status region, gone on its own; the menu stays shut.
      read_all()
      chrome.wait_for("document.getElementById('tab-unread').hidden", timeout=6)
      self.press_tab(chrome)
      chrome.wait_for("document.getElementById('unread-note').textContent === 'No unread chats'", timeout=2)
      self.assertFalse(chrome.eval(menu_open))
      self.assertEqual(chrome.eval("document.activeElement.dataset.msgId"), str(mid), 'focus stays put')
      self.assertEqual(chrome.eval("document.getElementById('unread-note').getAttribute('aria-live')"), 'polite')
      chrome.wait_for("document.getElementById('unread-note').textContent === ''", timeout=5)
      self.assertEqual(chrome.console_problems(), [])
    finally:
      chrome.close()

  def test_a_long_press_outside_the_unread_list_gives_focus_back_after_release(self):
    """Task #26 QA round 2 (Dennis #1401), real touch on a phone: the list opened from the active Chats tab,
    then a press of about a second on blank space in the message pane. Focus must come back to the Chats tab
    after the finger lifts (Chrome sends the touch's mousedown only then), not before it and lost again."""
    chrome = Chrome().open_page(390, 844, mobile=True, dpr=2)
    menu_open = "!document.getElementById('unread-menu').hidden"
    on_tab = "document.activeElement === document.querySelector('.tab[data-tab=\"chats\"]')"
    try:
      chrome.navigate(self.proxy.base + '/')
      chrome.wait_for("!document.getElementById('main').hidden && document.querySelectorAll('.conv-row').length >= 5", timeout=20)
      chrome.eval("(() => { const t = document.querySelector('.tab[data-tab=\"chats\"]');"
                  " if (t.getAttribute('aria-current') !== 'page') t.click(); return true; })()")
      chrome.wait_for("document.querySelector('.tab[data-tab=\"chats\"]').getAttribute('aria-current') === 'page'", timeout=3)
      self.open_chat(chrome, 'Echo')                   # a short chat: the pane has blank space of its own
      time.sleep(0.5)
      def touch(pt, hold, while_down=None):
        chrome.send('Input.dispatchTouchEvent', {'type': 'touchStart', 'touchPoints': [{'x': pt['x'], 'y': pt['y']}]})
        if while_down:
          time.sleep(hold - 0.3)
          while_down()
          time.sleep(0.3)
        else:
          time.sleep(hold)
        chrome.send('Input.dispatchTouchEvent', {'type': 'touchEnd', 'touchPoints': []})
      tab = chrome.eval("(() => { const r = document.querySelector('.tab[data-tab=\"chats\"]').getBoundingClientRect();"
                        " return { x: r.left + r.width / 2, y: r.top + r.height / 2 }; })()")
      # The message pane itself (no message, field or button under the finger), found with the list open.
      blank_js = """(() => {
        const box = document.getElementById('messages'); const r = box.getBoundingClientRect();
        for (let y = r.top + 10; y < r.bottom - 10; y += 8) for (const x of [r.left + r.width / 2, r.left + 6, r.right - 8]) {
          if (document.elementFromPoint(x, y) === box) return { x, y };
        }
        return null; })()"""
      # A short tap, a long press past the old 700 ms timer, and (QA round 3, Dennis #1425) a press past the old
      # 15 s cap: nothing settles while the finger is down, however long.
      def still_down():
        self.assertFalse(chrome.eval(on_tab), 'focus stays off Chats while the finger is down')
      for hold in (0.08, 1.1, 15.6):
        with self.subTest(hold=hold):
          touch(tab, 0.05)                             # the active Chats tab opens the list
          chrome.wait_for(menu_open, timeout=3)
          chrome.wait_for("document.getElementById('unread-menu').contains(document.activeElement)", timeout=2)
          blank = chrome.eval(blank_js)
          self.assertIsNotNone(blank, 'a blank point in the message pane')
          touch(blank, hold, still_down if hold > 1 else None)
          chrome.wait_for(on_tab, timeout=3)
          time.sleep(0.8)                              # whatever the release sends, focus stays on the tab
          self.assertTrue(chrome.eval(on_tab), 'focus is back on Chats after the finger lifts')
          self.assertFalse(chrome.eval(menu_open))
      self.assertEqual(chrome.console_problems(), [])
    finally:
      chrome.close()

  def test_role_badge_preview_save_theme_phone_reload_and_reset(self):
    chrome = Chrome().open_page(1150, 820)
    mark = "document.querySelector('#roster .avatar-role.is-consul')"
    preview = "document.querySelector('#badge-preview .avatar-role')"
    try:
      chrome.navigate(self.proxy.base + '/')
      chrome.wait_for("!!" + mark, timeout=20)
      chrome.eval("document.querySelector('[data-tab=senate]').click(), true")
      chrome.wait_for("document.getElementById('badge-glyph').options.length === 4", timeout=8)
      default = chrome.eval(mark + ".querySelector('path').getAttribute('d')")
      chrome.eval("""(() => {
        for (const [id, value] of [['badge-glyph','shield'],['badge-face','#123456'],['badge-ink','#eeeeee']]) {
          const el = document.getElementById(id); el.value = value; el.dispatchEvent(new Event('input', {bubbles:true}));
        }
        return true;
      })()""")
      self.assertNotEqual(chrome.eval(preview + ".querySelector('path').getAttribute('d')"), default)
      self.assertEqual(chrome.eval(mark + ".querySelector('path').getAttribute('d')"), default)
      chrome.eval("document.getElementById('badge-save').click(), true")
      chrome.wait_for("document.getElementById('badge-feedback').textContent === 'Badge saved.'", timeout=8)
      chrome.navigate(self.proxy.base + '/')
      chrome.wait_for(mark + " && getComputedStyle(" + mark + ").backgroundColor === 'rgb(18, 52, 86)'", timeout=20)
      for width in (1150, 360):
        chrome.send('Emulation.setDeviceMetricsOverride', {'width': width, 'height': 820, 'deviceScaleFactor': 1,
                                                          'mobile': width == 360})
        for theme in ('dark', 'light'):
          toggle = "document.getElementById('themeToggle')"
          if chrome.eval(toggle + ".getAttribute('aria-checked')") != str(theme == 'dark').lower():
            chrome.eval(toggle + ".click(), true")
          chrome.eval("document.querySelector('[data-tab=senate]').click(), true")
          self.assertEqual(chrome.eval("getComputedStyle(" + preview + ").color"), 'rgb(238, 238, 238)')
          self.assertIn('Consul', chrome.eval(preview + ".parentNode.getAttribute('aria-label')"))
          self.assertTrue(chrome.eval("document.getElementById('role-badge-form').scrollWidth <= "
                                      "document.getElementById('role-badge-form').clientWidth + 1"))
      chrome.eval("document.getElementById('badge-reset').click(), true")
      chrome.wait_for("document.getElementById('badge-feedback').textContent === 'Default badge restored.'", timeout=8)
      self.assertEqual(chrome.eval(mark + ".querySelector('path').getAttribute('d')"), default)
      self.assertEqual(chrome.eval(mark + ".style.getPropertyValue('--role-face')"), '')
      self.assertEqual(chrome.console_problems(), [])
    finally:
      chrome.close()

  def test_governance_jump_bar_fits_a_360_px_phone_and_jumps_without_motion_when_reduced(self):
    """Task #31 on a 360 px phone with reduced motion and real taps: the Governance jump bar fits with 44 px
    links and scrolls sideways; a tap jumps at once (no smooth scrolling) to the section, focuses its heading,
    marks the link current and keeps it in view on the bar."""
    chrome = Chrome().open_page(360, 780, mobile=True, dpr=2)
    try:
      chrome.send('Emulation.setEmulatedMedia', {'features': [{'name': 'prefers-reduced-motion', 'value': 'reduce'}]})
      chrome.navigate(self.proxy.base + '/')
      chrome.wait_for("!document.getElementById('main').hidden && document.querySelectorAll('.conv-row').length >= 5", timeout=20)
      chrome.eval("document.querySelector('[data-tab=\"senate\"]').click(), true")
      chrome.wait_for("document.querySelectorAll('#gov-nav .gov-link').length >= 7", timeout=5)
      fit = json.loads(chrome.eval("""JSON.stringify((() => {
        const bar = document.getElementById('gov-nav-list'); const nav = document.getElementById('gov-nav').getBoundingClientRect();
        return { left: nav.left, right: nav.right, scrolls: bar.scrollWidth > bar.clientWidth,
                 heights: [...bar.querySelectorAll('.gov-link')].map((a) => a.getBoundingClientRect().height),
                 page: document.documentElement.scrollWidth <= document.documentElement.clientWidth + 1 }; })())"""))
      self.assertTrue(fit['left'] >= 0 and fit['right'] <= 360, fit)
      self.assertTrue(fit['scrolls'], 'the bar scrolls sideways')
      self.assertTrue(all(hh >= 43.5 for hh in fit['heights']), fit['heights'])
      self.assertTrue(fit['page'], 'no page overflow')
      # Review: the pane itself must not scroll sideways (3 px from the bar at 390, 8 px from Storage at 360).
      for width in (360, 390):
        chrome.send('Emulation.setDeviceMetricsOverride', {'width': width, 'height': 780, 'deviceScaleFactor': 2, 'mobile': True})
        time.sleep(0.3)
        pane = json.loads(chrome.eval("JSON.stringify((() => { const p = document.getElementById('pane-senate');"
                                      " return [p.scrollWidth, p.clientWidth]; })())"))
        self.assertLessEqual(pane[0], pane[1] + 1, f'{width} px: the Senate pane scrolls sideways {pane}')
      chrome.send('Emulation.setDeviceMetricsOverride', {'width': 360, 'height': 780, 'deviceScaleFactor': 2, 'mobile': True})
      time.sleep(0.3)
      # Bring "Lyra Server Storage" into view on the bar, then tap it.
      # The first mark (when the pane shows) brings "The Senate" into view; swipe only after it.
      chrome.wait_for("!!document.querySelector('#gov-nav [aria-current=\"location\"]')", timeout=3)
      time.sleep(0.3)
      chrome.eval("document.getElementById('gov-nav-list').scrollLeft = 1e6, true")
      # A board refresh while the reader swipes must not pull the bar back to the current link.
      chrome.eval("typeof renderSenate === 'function' && renderSenate(), true")   # a classic script: a global function
      time.sleep(0.6)
      self.assertGreater(chrome.eval("document.getElementById('gov-nav-list').scrollLeft"), 0, 'the swiped bar stays put')
      pt = chrome.eval("""(() => { const a = document.querySelector('#gov-nav .gov-link[data-section="storage-title"]');
        const r = a.getBoundingClientRect(); return { x: r.left + r.width / 2, y: r.top + r.height / 2 }; })()""")
      chrome.send('Input.dispatchTouchEvent', {'type': 'touchStart', 'touchPoints': [pt]})
      chrome.send('Input.dispatchTouchEvent', {'type': 'touchEnd', 'touchPoints': []})
      chrome.wait_for("document.activeElement && document.activeElement.id === 'storage-title'", timeout=3)
      # Reduced motion: the jump is immediate, so the heading is already near the top of the pane.
      top = chrome.eval("Math.round(document.getElementById('storage-title').getBoundingClientRect().top"
                        " - document.getElementById('pane-senate').getBoundingClientRect().top)")
      at_bottom = chrome.eval("(() => { const p = document.getElementById('pane-senate'); return p.scrollTop + p.clientHeight >= p.scrollHeight - 2; })()")
      self.assertTrue(top < 140 or at_bottom, f'the heading is at the top (or the pane at its end): {top}')
      self.assertEqual(chrome.eval("document.querySelector('#gov-nav [aria-current=\"location\"]').dataset.section"), 'storage-title')
      self.assertTrue(chrome.eval("""(() => { const bar = document.getElementById('gov-nav-list').getBoundingClientRect();
        const a = document.querySelector('#gov-nav [aria-current]').getBoundingClientRect();
        return a.left >= bar.left - 1 && a.right <= bar.right + 1; })()"""), 'the current link is in view')
      self.assertEqual(chrome.console_problems(), [])
    finally:
      chrome.close()

  def test_wheel_to_the_top_loads_older_history_once_and_keeps_the_reader_in_place(self):
    chrome = Chrome().open_page(1440, 900)
    msgs = "document.querySelectorAll('#messages .msg:not(.live)')"
    try:
      chrome.navigate(self.proxy.base + '/')
      chrome.wait_for("document.querySelectorAll('.conv-row').length >= 5 && document.getElementById('live').classList.contains('on')",
                      timeout=20)
      start = len(self.proxy.qa.log)
      self.open_chat(chrome, 'Kimi', f"{msgs}.length === 25 && !!document.querySelector('#messages .msg.live')")
      cid = self.board.history['conv']
      anchor = chrome.eval(f"{msgs}[0].dataset.msgId")
      box = chrome.eval("(() => { const r = document.getElementById('messages').getBoundingClientRect();"
                        " return [r.left + r.width / 2, r.top + r.height / 2]; })()")
      # One real wheel gesture, far past the top. (Further wheel input would legitimately keep scrolling
      # up through the page that was just prepended.)
      chrome.send('Input.dispatchMouseEvent', {'type': 'mouseWheel', 'x': box[0], 'y': box[1], 'deltaX': 0, 'deltaY': -20000})
      chrome.wait_for(f"{msgs}.length === 40 && !!document.querySelector('#messages .history-start')", timeout=10)
      time.sleep(0.8)
      reads = [e['query'] for e in self.proxy.qa.log[start:] if e['path'] == f'/api/v1/conversations/{cid}/messages']
      self.assertEqual(reads[0], 'limit=25')
      self.assertEqual([q for q in reads if q.startswith('before=')], [f'before={anchor}&limit=30'])
      # The message that was on top before the older page arrived is still near the top, not pushed
      # down by the 15 prepended messages.
      top = chrome.eval(f"(() => {{ const b = document.getElementById('messages'); const m = b.querySelector('.msg[data-msg-id=\"{anchor}\"]');"
                        " return m.getBoundingClientRect().top - b.getBoundingClientRect().top; })()")
      self.assertGreaterEqual(top, -5)
      self.assertLess(top, 260)
      self.assertGreater(chrome.eval("document.getElementById('messages').scrollTop"), 600)
      self.assertEqual(chrome.console_problems(), [])
    finally:
      chrome.close()

  def test_cold_open_shows_a_skeleton_and_a_warm_reopen_paints_from_the_cache(self):
    chrome = Chrome().open_page(1440, 900)
    msgs = "document.querySelectorAll('#messages .msg:not(.live)')"
    try:
      chrome.navigate(self.proxy.base + '/')
      chrome.wait_for("document.querySelectorAll('.conv-row').length >= 5 && document.getElementById('live').classList.contains('on')",
                      timeout=20)
      cid = self.board.history['conv']
      path = f'/api/v1/conversations/{cid}/messages'
      # i. Cold open on a slow link: a skeleton (after its short grace), never "No messages yet.".
      self.proxy.qa.stall.append({'path': path, 'ms': 1500, 'count': 1})
      self.proxy.qa.expected.add(path)
      chrome.eval("(() => { window.__sawEmpty = false; const box = document.getElementById('messages');"
                  " new MutationObserver(() => { if (box.textContent.includes('No messages yet.')) window.__sawEmpty = true; })"
                  ".observe(box, { childList: true, subtree: true, characterData: true }); return true; })()")
      chrome.eval("[...document.querySelectorAll('.conv-row')].find((r) => r.querySelector('.conv-title span').textContent === 'Kimi')"
                  ".querySelector('.conv-main').click(), true")
      chrome.wait_for("!!document.querySelector('#messages .thread-skeleton')"
                      " && getComputedStyle(document.querySelector('#messages .thread-skeleton')).opacity === '1'", timeout=3)
      self.assertEqual(chrome.eval("document.getElementById('messages').getAttribute('aria-busy')"), 'true')
      self.assertEqual(chrome.eval("document.querySelector('#messages .thread-skeleton').getAttribute('role')"), 'status')
      chrome.wait_for(f"{msgs}.length === 25", timeout=10)
      self.assertFalse(chrome.eval("window.__sawEmpty"))
      self.assertIsNone(chrome.eval("document.getElementById('messages').getAttribute('aria-busy')"))
      ids = chrome.eval(f"[...{msgs}].map((m) => m.dataset.msgId).join(',')")
      # ii. Leave and come back: the cached 25 paint before any read returns, then one after= read revalidates.
      self.open_chat(chrome, 'Claude')
      start = len(self.proxy.qa.log)
      self.proxy.qa.stall.append({'path': path, 'ms': 1500, 'count': 1})
      chrome.eval("[...document.querySelectorAll('.conv-row')].find((r) => r.querySelector('.conv-title span').textContent === 'Kimi')"
                  ".querySelector('.conv-main').click(), true")
      painted = chrome.eval(f"[...{msgs}].map((m) => m.dataset.msgId).join(',')")
      self.assertEqual(painted, ids, 'the cached tail paints synchronously')
      self.assertFalse(chrome.eval("!!document.querySelector('#messages .thread-skeleton')"))
      time.sleep(2.2)
      reads = [e['query'] for e in self.proxy.qa.log[start:] if e['path'] == path]
      first = int(ids.split(',')[0])
      self.assertEqual(reads, [f'after={first - 1}&limit=200'], reads)
      self.assertEqual(chrome.eval(f"[...{msgs}].map((m) => m.dataset.msgId).join(',')"), ids)
      self.assertEqual(chrome.console_problems(), [])
    finally:
      chrome.close()

  def test_sign_in_page_offers_the_self_host_prompt_with_a_working_copy_button(self):
    for width, height, mobile in ((1440, 900, False), (360, 780, True)):
      chrome = Chrome().open_page(width, height, mobile=mobile)
      try:
        base = self.board.base                 # straight to the server: no proxy cookie, so the sign-in page
        chrome.grant(base, ['clipboardReadWrite', 'clipboardSanitizedWrite'])
        chrome.navigate(base + '/')
        chrome.wait_for("!document.getElementById('login').hidden", timeout=10)
        prompt = chrome.eval("document.getElementById('selfhost-prompt').textContent")
        for part in ('https://github.com/WilliamRo/lyra', 'LYRA_DATA_DIR', 'subjectAltName=IP:<LAN_IP>', 'LYRA_BIND=0.0.0.0',
                     'LYRA_PORT=8740', 'LYRA_TLS_CERT', 'LYRA_TLS_KEY', 'LYRA_PUBLIC_URL=https://<LAN_IP>:8740',
                     'LYRA_BIND=127.0.0.1', 'LYRA_TRUST_PROXY_HEADERS=1', 'LYRA_PUBLIC_URL=https://<domain>', '/api/v1/events',
                     'deploy/README.md', 'lyra-server init-admin', 'lyra-server check-config', 'lyra-server serve', '--ca-bundle',
                     'lyra-questions'):
          self.assertIn(part, prompt)
        # No instance, host or path of anyone's own: the repository is the only URL, LAN_IP the only address.
        urls = {u.rstrip('.,)') for u in re.findall(r'https?://[^\s"]+', prompt)}
        self.assertEqual(urls, {'https://github.com/WilliamRo/lyra', 'https://<LAN_IP>:8740', 'https://<domain>'})
        ips = set(re.findall(r'\b\d{1,3}(?:\.\d{1,3}){3}\b', prompt))
        self.assertEqual(ips, {'0.0.0.0', '127.0.0.1'}, 'only the bind-all and loopback addresses')
        self.assertNotRegex(prompt, r'/Users/|/home/', 'no home paths')
        # Desktop: the panel on the left of the sign-in card, same top, same height. Phone: stacked under it, one width.
        box = chrome.eval("(() => { const r = (s) => { const b = document.querySelector(s).getBoundingClientRect();"
                          " return [b.left, b.top, b.right, b.bottom, b.width, b.height]; }; return [r('#selfhost'), r('.login-card')]; })()")
        panel, card = box
        if mobile:
          self.assertGreaterEqual(panel[1], card[3])
          self.assertLess(abs(panel[4] - card[4]), 1.5)
        else:
          self.assertLessEqual(panel[2], card[0])
          self.assertLess(abs(panel[1] - card[1]), 1.5)
          self.assertLess(abs(panel[5] - card[5]), 1.5)
          self.assertLess(panel[5], 900)
        self.assertEqual(chrome.eval("document.querySelector('#login .login-layout').firstElementChild.id"), 'login-form',
                         'the sign-in card comes first for keyboards and screen readers')
        self.assertFalse(chrome.eval("!!document.querySelector('#login a')"))
        self.assertTrue(chrome.eval("document.documentElement.scrollWidth <= document.documentElement.clientWidth + 1"))
        btn = chrome.eval("(() => { const b = document.getElementById('selfhost-copy'); b.scrollIntoView({ block: 'center' });"
                          " const r = b.getBoundingClientRect(); return [r.left + r.width / 2, r.top + r.height / 2, r.height]; })()")
        if mobile:
          self.assertGreaterEqual(btn[2], 43.5)
        for t in ('mousePressed', 'mouseReleased'):
          chrome.send('Input.dispatchMouseEvent', {'type': t, 'x': btn[0], 'y': btn[1], 'button': 'left', 'clickCount': 1})
        chrome.wait_for("document.getElementById('selfhost-status').textContent === 'Copied'", timeout=5)
        # The OS clipboard stores line breaks its own way (CRLF on Windows); the copied text is the same.
        copied = chrome.eval("navigator.clipboard.readText()")
        self.assertEqual(copied.replace('\r\n', '\n'), prompt)
        problems = [p for p in chrome.console_problems() if '401' not in p]
        self.assertEqual(problems, [])
      finally:
        chrome.close()

  def test_bare_at_lists_every_group_member_and_a_new_member_joins_the_open_chat_live(self):
    o = self.board.owner
    member_ids = [agent['id'] for agent in o.call('GET', '/api/v1/board')['agents'] if agent['status'] == 'admitted']
    newcomer = self.board.join('birch', 'Zed', 'build-box', 'openai', checkin=False)
    expected = ['echo', 'dario', 'kimi', 'gem', 'birch', 'iris', 'codex', 'claude']
    initial = [handle for handle in expected if handle != newcomer.handle]
    proj = o.call('POST', '/api/v1/projects', {'name': 'Mention crowd', 'pm_principal_id': self.board.ids['claude'],
                                               'member_ids': member_ids})['project']
    chrome = Chrome().open_page(1440, 520)            # a short window: the list must scroll
    at = ("(() => { const b = document.getElementById('compose-body'); b.focus(); b.value = '@'; b.setSelectionRange(1, 1);"
          " b.dispatchEvent(new Event('input', { bubbles: true })); return true; })()")
    items = "[...document.querySelectorAll('#mention-list .mention-item')].map((x) => x.dataset.handle).join(',')"
    try:
      chrome.navigate(self.proxy.base + '/')
      chrome.wait_for("document.querySelectorAll('.conv-row').length >= 5 && document.getElementById('live').classList.contains('on')",
                      timeout=20)
      chrome.wait_for("[...document.querySelectorAll('.conv-row')].some((r) => r.querySelector('.conv-title span').textContent === 'Mention crowd')",
                      timeout=10)
      self.open_chat(chrome, 'Mention crowd', "!document.getElementById('composer').hidden")
      chrome.eval(at)
      chrome.wait_for("!document.getElementById('mention-list').hidden")
      self.assertEqual(chrome.eval(items), ','.join(initial), 'a bare @ lists every member in load order')
      # A member added while the chat is open shows up without reopening it (and the list stays complete).
      # The transcript read is stalled, so only the refreshed conversation list can bring the new member.
      cid = next(p['conversation_id'] for p in o.call('GET', '/api/v1/board')['projects'] if p['id'] == proj['id'])
      path = f'/api/v1/conversations/{cid}/messages'
      self.proxy.qa.stall.append({'path': path, 'ms': 9000, 'count': 3})
      self.proxy.qa.expected.add(path)
      o.call('PATCH', f"/api/v1/projects/{proj['id']}", {'member_ids': member_ids + [newcomer.pid]})
      want = ','.join(expected)
      chrome.wait_for(f"({at}) && {items} === {json.dumps(want)}", timeout=4)
      self.assertTrue(chrome.eval("(() => { const l = document.getElementById('mention-list'); return l.scrollHeight > l.clientHeight + 4; })()"),
                      'the list scrolls instead of growing past the window')
      inside = ("(() => { const l = document.getElementById('mention-list').getBoundingClientRect();"
                " const o = document.querySelector('#mention-list [aria-selected=\"true\"]').getBoundingClientRect();"
                " return o.top >= l.top - 1 && o.bottom <= l.bottom + 1; })()")
      chrome.send('Input.dispatchKeyEvent', {'type': 'rawKeyDown', 'key': 'ArrowUp', 'code': 'ArrowUp', 'windowsVirtualKeyCode': 38})
      chrome.send('Input.dispatchKeyEvent', {'type': 'keyUp', 'key': 'ArrowUp', 'code': 'ArrowUp', 'windowsVirtualKeyCode': 38})
      self.assertEqual(chrome.eval("document.querySelector('#mention-list [aria-selected=\"true\"]').dataset.handle"), expected[-1])
      self.assertTrue(chrome.eval(inside), 'ArrowUp wraps to the last member and scrolls it into view')
      chrome.send('Input.dispatchKeyEvent', {'type': 'rawKeyDown', 'key': 'ArrowDown', 'code': 'ArrowDown', 'windowsVirtualKeyCode': 40})
      chrome.send('Input.dispatchKeyEvent', {'type': 'keyUp', 'key': 'ArrowDown', 'code': 'ArrowDown', 'windowsVirtualKeyCode': 40})
      self.assertEqual(chrome.eval("document.querySelector('#mention-list [aria-selected=\"true\"]').dataset.handle"), expected[0])
      self.assertTrue(chrome.eval(inside), 'ArrowDown wraps to the first member and scrolls back')
      self.assertEqual(chrome.eval("document.scrollingElement.scrollTop"), 0, 'only the list scrolls')
      self.assertEqual(chrome.console_problems(), [])
    finally:
      chrome.close()

  def test_right_click_edit_avatar_uploads_a_real_file_and_updates_open_views_without_reload(self):
    chrome = Chrome().open_page(1440, 900)
    tmp = tempfile.mkdtemp(prefix='lyra-avatar-', dir=os.environ.get('LYRA_TEST_TMP'))
    self.addCleanup(shutil.rmtree, tmp, True)
    small, big = os.path.join(tmp, 'face.png'), os.path.join(tmp, 'huge.png')
    with open(small, 'wb') as f:
      f.write(png_bytes(96, 96))
    with open(big, 'wb') as f:
      f.write(png_bytes(96, 96) + b'\0' * (600 * 1024))
    card = ("[...document.querySelectorAll('#roster .agent')].find((a) => a.querySelector('.agent-name').textContent === 'Claude')")
    def center(expr):
      return chrome.eval(f"(() => {{ const r = ({expr}).getBoundingClientRect(); return [r.left + r.width / 2, r.top + r.height / 2]; }})()")
    def click(x, y, button='left'):
      for t in ('mousePressed', 'mouseReleased'):
        chrome.send('Input.dispatchMouseEvent', {'type': t, 'x': x, 'y': y, 'button': button, 'clickCount': 1})
    def choose(path):
      root = chrome.send('DOM.getDocument', {'depth': 0})['root']['nodeId']
      node = chrome.send('DOM.querySelector', {'nodeId': root, 'selector': '#av-file'})['nodeId']
      chrome.send('DOM.setFileInputFiles', {'files': [path], 'nodeId': node})
    try:
      chrome.navigate(self.proxy.base + '/')
      chrome.wait_for("document.querySelectorAll('.conv-row').length >= 5 && document.getElementById('live').classList.contains('on')",
                      timeout=20)
      self.open_chat(chrome, 'Claude')
      chrome.eval("window.__sameDocument = true")
      # A real right-click on the agent card opens the menu; a real click opens the dialog.
      x, y = center(f"{card}.querySelector('.agent-main')")
      click(x, y, 'right')
      chrome.wait_for("!document.getElementById('agent-menu').hidden", timeout=3)
      x, y = center("document.querySelector('#agent-menu [data-act=\"edit-avatar\"]')")
      click(x, y)
      chrome.wait_for("document.getElementById('avatar-dialog').open", timeout=3)
      uploads = lambda: [e for e in self.proxy.qa.log if e['method'] == 'POST' and e['path'].endswith('/avatar')]
      # Too large: refused in the page, nothing sent.
      sent = len(uploads())
      choose(big)
      chrome.wait_for("document.getElementById('av-error').textContent.indexOf('The limit is 512 KB') !== -1", timeout=3)
      self.assertEqual(len(uploads()), sent)
      # A real PNG: one upload to the real route, stored under its content hash, decoded at its size,
      # and shown on the card and in the messages already on screen.
      choose(small)
      chrome.wait_for("document.getElementById('av-image-note').textContent === 'Picture updated.'", timeout=8)
      done = uploads()
      self.assertEqual(len(done), sent + 1)
      self.assertEqual(done[-1]['status'], 200)
      with open(small, 'rb') as fh:
        url = '/api/v1/avatars/' + hashlib.sha256(fh.read()).hexdigest()[:16] + '.png'
      img = f"{card}.querySelector('img.avatar-img')"
      chrome.wait_for(f"!!{img} && {img}.complete && {img}.naturalWidth > 0"
                      " && [...document.querySelectorAll('#messages .msg:not(.mine):not(.live) > .avatar')]"
                      ".every((a) => !!a.querySelector('img.avatar-img'))", timeout=8)
      self.assertEqual(chrome.eval(f"{img}.getAttribute('src')"), url)
      self.assertEqual(chrome.eval(f"[{img}.naturalWidth, {img}.naturalHeight]"), [96, 96], 'the PNG decodes at its size')
      self.assertTrue(chrome.eval("window.__sameDocument === true"), 'no reload')
      self.assertFalse(chrome.eval("[...document.images].some((i) => (i.getAttribute('src') || '').startsWith('data:'))"))
      # The server really changed: the next board read agrees.
      board = self.board.owner.call('GET', '/api/v1/board')
      self.assertEqual(next(a for a in board['agents'] if a['handle'] == 'claude')['avatar'], {'image': url})
      self.assertEqual(chrome.console_problems(), [])
    finally:
      chrome.close()

  def test_phone_composer_is_one_row_and_docks_above_a_soft_keyboard(self):
    # Stage 5G: paperclip, the delivery toggle and Send share one row down to 360 px; "Draft saved"
    # never wraps (and leaves the phone row); a soft keyboard that shrinks only the visual viewport
    # (iOS Safari) keeps the header on screen and the composer flush on the keyboard.
    for width, height in ((430, 932), (390, 844), (360, 780)):
      with self.subTest(width=width):
        chrome = Chrome().open_page(width, height, mobile=True, dpr=2)
        try:
          chrome.navigate(self.proxy.base + '/')
          chrome.wait_for("document.querySelectorAll('.conv-row').length >= 5 && document.getElementById('live').classList.contains('on')",
                          timeout=20)
          chrome.eval("[...document.querySelectorAll('.conv-row')].find((r) => r.querySelector('.conv-title span').textContent"
                      " === 'Dario').querySelector('.conv-main').click(), true")
          chrome.wait_for("document.querySelector('.chats').dataset.view === 'thread' && !document.getElementById('compose-mode').hidden"
                          " && document.querySelectorAll('#messages .msg').length > 0", timeout=10)
          row = chrome.eval("""(() => {
            const r = (el) => { const b = el.getBoundingClientRect(); return { top: b.top, bottom: b.bottom, left: b.left, right: b.right, h: b.height }; };
            const items = [document.getElementById('compose-attach'), ...document.querySelectorAll('#compose-mode .seg-btn'),
                           document.getElementById('compose-send')].map(r);
            const comp = document.getElementById('composer');
            return { items, labels: [...document.querySelectorAll('#compose-mode .seg-btn')].map((b) => b.textContent).join('|'),
                     compOverflow: comp.scrollWidth - comp.clientWidth, docOverflow: document.documentElement.scrollWidth - innerWidth,
                     compRight: comp.getBoundingClientRect().right };
          })()""")
          self.assertEqual(row['labels'], 'Queue|Jump queue')
          centers = [(i['top'] + i['bottom']) / 2 for i in row['items']]
          self.assertLess(max(centers) - min(centers), 4, f'one row at {width} px: {centers}')
          self.assertTrue(all(i['h'] >= 43.5 for i in row['items']), [i['h'] for i in row['items']])
          self.assertTrue(all(i['right'] <= row['compRight'] + 0.5 for i in row['items']), 'nothing clipped at the right')
          self.assertLessEqual(row['compOverflow'], 1)
          self.assertLessEqual(row['docOverflow'], 1)
          # "Draft saved" is written but stays out of the phone row, and never wraps anywhere.
          chrome.eval("document.getElementById('compose-body').focus(), true")
          chrome.send('Input.insertText', {'text': 'hi'})
          chrome.wait_for("document.getElementById('draft-hint').textContent === 'Draft saved'", timeout=3)
          self.assertEqual(chrome.eval("getComputedStyle(document.getElementById('draft-hint')).display"), 'none')
          self.assertEqual(chrome.eval("getComputedStyle(document.getElementById('draft-hint')).whiteSpace"), 'nowrap')
          # A soft keyboard as iOS Safari reports it: the visual viewport shrinks, the layout does not.
          kb = 360
          chrome.eval(f"""(() => {{ const vv = window.visualViewport;
            Object.defineProperty(vv, 'height', {{ configurable: true, get: () => {kb} }});
            Object.defineProperty(vv, 'offsetTop', {{ configurable: true, get: () => 0 }});
            vv.dispatchEvent(new Event('resize')); return true; }})()""")
          chrome.wait_for("document.documentElement.dataset.kb === '1'", timeout=3)
          time.sleep(0.2)
          geo = chrome.eval("""(() => {
            const r = (el) => el.getBoundingClientRect();
            const box = document.getElementById('messages');
            const ta = document.getElementById('compose-body');
            return { app: r(document.getElementById('app')).height, headTop: r(document.getElementById('conv-header')).top,
                     headBottom: r(document.getElementById('conv-header')).bottom, compBottom: r(document.getElementById('composer')).bottom,
                     msgs: box.clientHeight, scrollable: box.scrollHeight > box.clientHeight,
                     atEnd: box.scrollHeight - box.scrollTop - box.clientHeight < 50,
                     taMax: parseFloat(getComputedStyle(ta).maxHeight), pad: parseFloat(getComputedStyle(document.getElementById('composer')).paddingBottom),
                     scrollY: window.scrollY };
          })()""")
          self.assertAlmostEqual(geo['app'], kb, delta=1)
          self.assertGreaterEqual(geo['headTop'], 0, 'the chat header stays on screen')
          self.assertLessEqual(geo['headBottom'], kb)
          self.assertAlmostEqual(geo['compBottom'], kb, delta=1, msg='the composer sits flush on the keyboard: no gap')
          self.assertGreater(geo['msgs'], 40)
          self.assertTrue(geo['scrollable'] and geo['atEnd'], 'the thread scrolls and stays at its end')
          self.assertLessEqual(geo['taMax'], min(120, kb * 0.28) + 0.5)
          self.assertLessEqual(geo['pad'], 8, 'no safe-area padding while the keyboard is open')
          self.assertEqual(geo['scrollY'], 0)
          # Keyboard closed again: the normal layout returns.
          chrome.eval("""(() => { const vv = window.visualViewport; delete vv.height; delete vv.offsetTop;
            vv.dispatchEvent(new Event('resize')); return true; })()""")
          chrome.wait_for("!document.documentElement.dataset.kb", timeout=3)
          self.assertAlmostEqual(chrome.eval("document.getElementById('app').getBoundingClientRect().height"), height, delta=1)
          self.assertEqual(chrome.console_problems(), [])
        finally:
          chrome.close()

  def test_phone_keyboard_after_a_focus_scroll_on_exit_and_across_sends(self):
    # Review (Task #13): iOS reports a panned visual viewport (offsetTop) after its focus scroll; the app
    # resets the page scroll first, then follows the viewport. Closing clears everything and the page
    # scroll iOS leaves behind. Send keeps the message box focused, so the keyboard stays up.
    chrome = Chrome().open_page(390, 844, mobile=True, dpr=2)
    try:
      chrome.navigate(self.proxy.base + '/')
      chrome.wait_for("document.querySelectorAll('.conv-row').length >= 5 && document.getElementById('live').classList.contains('on')",
                      timeout=20)
      chrome.eval("[...document.querySelectorAll('.conv-row')].find((r) => r.querySelector('.conv-title span').textContent"
                  " === 'Dario').querySelector('.conv-main').click(), true")
      chrome.wait_for("document.querySelector('.chats').dataset.view === 'thread' && !document.getElementById('composer').hidden", timeout=10)
      chrome.eval("document.getElementById('compose-body').focus(), true")
      # Fake the focus scroll: the page is scrolled by 120 px until the app scrolls it back.
      chrome.eval("""(() => {
        window.__scroll = 120; window.__resets = 0;
        const se = document.scrollingElement;
        Object.defineProperty(se, 'scrollTop', { configurable: true, get: () => window.__scroll, set: (v) => { window.__scroll = v; } });
        Object.defineProperty(window, 'scrollY', { configurable: true, get: () => window.__scroll });
        window.__realScrollTo = window.scrollTo;
        window.scrollTo = (x, y) => { window.__resets += 1; window.__scroll = 0; };
        const vv = window.visualViewport;
        Object.defineProperty(vv, 'height', { configurable: true, get: () => 360 });
        Object.defineProperty(vv, 'offsetTop', { configurable: true, get: () => 120 });
        vv.dispatchEvent(new Event('resize')); return true; })()""")
      chrome.wait_for("document.documentElement.dataset.kb === '1'", timeout=3)
      time.sleep(0.2)
      geo = chrome.eval("""(() => { const r = (id) => document.getElementById(id).getBoundingClientRect();
        return { appTop: r('app').top, appH: r('app').height, head: r('conv-header').top, comp: r('composer').bottom,
                 resets: window.__resets, scroll: window.__scroll }; })()""")
      self.assertGreaterEqual(geo['resets'], 1, 'the page scroll was reset')
      self.assertEqual(geo['scroll'], 0)
      self.assertAlmostEqual(geo['appTop'], 120, delta=1, msg='the app follows the visual viewport offset')
      self.assertAlmostEqual(geo['appH'], 360, delta=1)
      self.assertTrue(120 <= geo['head'] <= 480, 'the header is inside the visible area')
      self.assertAlmostEqual(geo['comp'], 480, delta=1, msg='flush on the keyboard')
      # Send keeps the message box focused (the keyboard would stay open).
      chrome.send('Input.insertText', {'text': 'next one'})
      btn = chrome.eval("(() => { const b = document.getElementById('compose-send').getBoundingClientRect(); return [b.left + b.width / 2, b.top + b.height / 2]; })()")
      chrome.send('Input.dispatchTouchEvent', {'type': 'touchStart', 'touchPoints': [{'x': btn[0], 'y': btn[1]}]})
      chrome.send('Input.dispatchTouchEvent', {'type': 'touchEnd', 'touchPoints': []})
      chrome.wait_for("document.getElementById('compose-body').value === ''", timeout=5)
      self.assertEqual(chrome.eval("document.activeElement && document.activeElement.id"), 'compose-body', 'still focused after Send')
      # Closing: everything cleared, and the scroll iOS leaves behind reset once more.
      chrome.eval("""(() => { window.__scroll = 80; const vv = window.visualViewport; delete vv.height; delete vv.offsetTop;
        vv.dispatchEvent(new Event('resize')); return true; })()""")
      chrome.wait_for("!document.documentElement.dataset.kb", timeout=3)
      out = chrome.eval("""(() => { const st = document.documentElement.style;
        return { h: st.getPropertyValue('--app-h'), t: st.getPropertyValue('--app-top'), scroll: window.__scroll,
                 app: document.getElementById('app').getBoundingClientRect().height }; })()""")
      self.assertEqual((out['h'], out['t']), ('', ''), 'both properties cleared')
      self.assertEqual(out['scroll'], 0, 'the leftover scroll is reset on exit')
      self.assertAlmostEqual(out['app'], 844, delta=1)
      chrome.eval("window.scrollTo = window.__realScrollTo; delete window.scrollY; delete document.scrollingElement.scrollTop; true")
      self.assertEqual(chrome.console_problems(), [])
    finally:
      chrome.close()

  def _open_dario_focused(self, chrome):
    chrome.navigate(self.proxy.base + '/')
    chrome.wait_for("document.querySelectorAll('.conv-row').length >= 5 && document.getElementById('live').classList.contains('on')",
                    timeout=20)
    chrome.eval("[...document.querySelectorAll('.conv-row')].find((r) => r.querySelector('.conv-title span').textContent"
                " === 'Dario').querySelector('.conv-main').click(), true")
    chrome.wait_for("!document.getElementById('composer').hidden && document.getElementById('compose-body').offsetParent !== null",
                    timeout=10)
    chrome.eval("document.getElementById('compose-body').focus(), true")
    chrome.send('Input.insertText', {'text': 'draft'})

  def test_phone_landscape_short_keyboard_keeps_send_whole(self):
    # QA on Task #13: rotated to 844 x 390 with the keyboard open, only 230, 175 or 155 px stay visible.
    # The header gives way (compact under 260 px, gone under 190 px); a staged image and a quoted reply
    # shrink to one line; the composer and its Send always fit.
    chrome = Chrome().open_page(844, 390, mobile=True, dpr=2)
    tmp = tempfile.mkdtemp(prefix='lyra-landscape-', dir=os.environ.get('LYRA_TEST_TMP'))
    self.addCleanup(shutil.rmtree, tmp, True)
    png = os.path.join(tmp, 'plot.png')
    with open(png, 'wb') as f:
      f.write(png_bytes(320, 180))

    def keyboard(vh):
      chrome.eval(f"""(() => {{ const vv = window.visualViewport;
        Object.defineProperty(vv, 'height', {{ configurable: true, get: () => {vh} }});
        Object.defineProperty(vv, 'offsetTop', {{ configurable: true, get: () => 0 }});
        vv.dispatchEvent(new Event('resize')); return true; }})()""")

    def closed():
      chrome.eval("""(() => { const vv = window.visualViewport; delete vv.height; delete vv.offsetTop;
        vv.dispatchEvent(new Event('resize')); return true; })()""")
      chrome.wait_for("!document.documentElement.dataset.kb && !document.documentElement.dataset.kbFit", timeout=3)

    try:
      self._open_dario_focused(chrome)
      for state in ('plain', 'image', 'quote+image'):
        if state == 'image':
          closed()
          root = chrome.send('DOM.getDocument', {'depth': 0})['root']['nodeId']
          node = chrome.send('DOM.querySelector', {'nodeId': root, 'selector': '#compose-files'})['nodeId']
          chrome.send('DOM.setFileInputFiles', {'files': [png], 'nodeId': node})
          chrome.wait_for("document.querySelectorAll('#compose-attachments .staged-image img').length === 1"
                          " && !document.getElementById('compose-send').disabled", timeout=10)
        if state == 'quote+image':
          closed()
          chrome.eval("[...document.querySelectorAll('#messages .msg:not(.mine) button')].reverse()"
                      ".find((b) => b.textContent === 'Reply').click(), true")
          chrome.wait_for("!document.getElementById('reply-to').hidden", timeout=3)
          chrome.eval("document.getElementById('compose-body').focus(), true")
        for vh, fit in ((230, 'compact'), (175, 'minimal'), (155, 'minimal')):
          with self.subTest(state=state, visible=vh):
            keyboard(vh)
            chrome.wait_for(f"document.documentElement.dataset.kbFit === '{fit}' && "
                            f"Math.abs(document.getElementById('app').getBoundingClientRect().height - {vh}) < 1", timeout=3)
            time.sleep(0.2)
            geo = chrome.eval("""(() => { const r = (el) => el.getBoundingClientRect();
              const send = document.getElementById('compose-send'), s = r(send), head = document.getElementById('conv-header');
              const hit = document.elementFromPoint(s.left + s.width / 2, s.top + s.height / 2);
              const chip = document.getElementById('compose-fit');
              return { appH: r(document.getElementById('app')).height, comp: r(document.getElementById('composer')).bottom,
                       sTop: s.top, sBottom: s.bottom, sH: s.height, hit: !!hit && (hit === send || send.contains(hit)),
                       headShown: head.offsetParent !== null && r(head).height > 0, headH: r(head).height,
                       ta: r(document.getElementById('compose-body')).height,
                       msgs: r(document.getElementById('messages')).height,
                       chip: chip && chip.offsetParent !== null ? chip.textContent : null, chipH: chip ? r(chip).height : 0,
                       strip: document.getElementById('compose-attachments').offsetParent !== null,
                       quote: document.getElementById('reply-to').offsetParent !== null }; })()""")
            self.assertLessEqual(geo['comp'], geo['appH'] + 1, 'the composer ends inside the visible area')
            self.assertGreaterEqual(geo['sTop'], 0)
            self.assertLessEqual(geo['sBottom'], geo['appH'] + 1, 'Send is wholly visible')
            self.assertGreaterEqual(geo['sH'], 44, 'Send keeps its touch size')
            self.assertTrue(geo['hit'], "a tap at Send's centre reaches Send")
            self.assertLessEqual(geo['ta'], 41, 'one line of text while the keyboard is short')
            self.assertGreaterEqual(geo['msgs'], 0)
            self.assertFalse(geo['strip'] or geo['quote'], 'the strip and the quote give way to the one-line chip')
            if state == 'plain':
              self.assertIsNone(geo['chip'], 'no chip without an image or a quote')
            else:
              self.assertIn('1 image', geo['chip'])
              self.assertLessEqual(geo['chipH'], 24, 'one line')
              if state == 'quote+image':
                self.assertTrue(geo['chip'].startswith('Replying to '), geo['chip'])
            if fit == 'compact':
              self.assertTrue(geo['headShown'], 'the compact header stays (with Back)')
              self.assertLessEqual(geo['headH'], 48, 'one line, no subtitle')
            else:
              self.assertFalse(geo['headShown'], 'under 190 px the chat header gives way')
      closed()
      self.assertTrue(chrome.eval("document.getElementById('compose-attachments').offsetParent !== null"
                                  " && document.getElementById('reply-to').offsetParent !== null"
                                  " && document.getElementById('compose-fit').offsetParent === null"),
                      'with the keyboard closed the strip and the quote are back')
      self.assertEqual(chrome.console_problems(), [])
    finally:
      chrome.close()

  # --- Task #24 review (Sama): the avatar editor's Save and keyboard -----------------------------------

  def avatar_editor_page(self, chrome):
    """The board signed in and live; returns center(expr), click(x, y, button) and choose(path) helpers."""
    def center(expr):
      return chrome.eval(f"""(() => {{ const el = ({expr}); el.scrollIntoView({{block: 'center'}});
        const r = el.getBoundingClientRect(); return [r.left + r.width / 2, r.top + r.height / 2]; }})()""")
    def click(x, y, button='left'):
      for t in ('mousePressed', 'mouseReleased'):
        chrome.send('Input.dispatchMouseEvent', {'type': t, 'x': x, 'y': y, 'button': button, 'clickCount': 1})
    def choose(path):
      root = chrome.send('DOM.getDocument', {'depth': 0})['root']['nodeId']
      node = chrome.send('DOM.querySelector', {'nodeId': root, 'selector': '#av-file'})['nodeId']
      chrome.send('DOM.setFileInputFiles', {'files': [path], 'nodeId': node})
    chrome.navigate(self.proxy.base + '/')
    chrome.wait_for("document.querySelectorAll('.conv-row').length >= 5 && document.getElementById('live').classList.contains('on')",
                    timeout=20)
    return center, click, choose

  @staticmethod
  def open_edit_project(chrome, pid):
    chrome.eval("document.querySelector('[data-tab=\"projects\"]').click(), true")
    chrome.wait_for(f"!!document.querySelector('.proj-card[data-project-id=\"{pid}\"] .proj-card-main')", timeout=5)
    chrome.eval(f"document.querySelector('.proj-card[data-project-id=\"{pid}\"] .proj-card-main').click(), true")
    chrome.wait_for("[...document.querySelectorAll('.proj-head-top button')].some((b) => b.textContent === 'Edit project')", timeout=5)
    chrome.eval("[...document.querySelectorAll('.proj-head-top button')].find((b) => b.textContent === 'Edit project').click(), true")
    chrome.wait_for("document.getElementById('project-dialog').open && !document.getElementById('pf-avatar-row').hidden", timeout=5)

  def server_avatar(self, kind, rid):
    if kind == 'project':
      return next(p for p in self.board.owner.call('GET', '/api/v1/projects')['projects'] if p['id'] == rid)['avatar']
    return next(a for a in self.board.owner.call('GET', '/api/v1/board')['agents'] if a['id'] == rid)['avatar']

  def test_avatar_save_waits_for_an_upload_in_flight_and_keeps_the_picture(self):
    # Sama: Save stayed enabled while a picture uploaded; the server had already stored it, so a Save sent
    # meanwhile (its draft without the picture) dropped it. Save, Enter and the form now wait for it.
    chrome = Chrome().open_page(1440, 900)
    tmp = tempfile.mkdtemp(prefix='lyra-avatar-', dir=os.environ.get('LYRA_TEST_TMP'))
    self.addCleanup(shutil.rmtree, tmp, True)
    first, second = os.path.join(tmp, 'project.png'), os.path.join(tmp, 'agent.png')
    urls = {}
    for path, size in ((first, 96), (second, 64)):
      data = png_bytes(size, size)
      with open(path, 'wb') as f:
        f.write(data)
      urls[path] = '/api/v1/avatars/' + hashlib.sha256(data).hexdigest()[:16] + '.png'
    url_of = urls.get
    saving = "document.getElementById('av-save').disabled"
    try:
      center, click, choose = self.avatar_editor_page(chrome)
      # i. Project editor. The server stores the picture, then its answer is held: Star was picked before.
      pid = self.board.project_id
      patches = lambda: [e for e in self.proxy.qa.log if e['method'] == 'PATCH' and e['path'] == f'/api/v1/projects/{pid}']
      self.open_edit_project(chrome, pid)
      chrome.eval("document.getElementById('pf-avatar').click(), true")
      chrome.wait_for("document.getElementById('avatar-dialog').open", timeout=3)
      chrome.eval("document.querySelector('#av-icons [data-icon=\"star\"]').click(), true")
      release = self.proxy.qa.hold_next(f'/api/v1/admin/projects/{pid}/avatar', method='POST')
      choose(first)
      chrome.wait_for("document.getElementById('av-image-note').textContent === 'Uploading\u2026'", timeout=3)
      deadline = time.time() + 5
      while (self.server_avatar('project', pid) or {}).get('image') != url_of(first) and time.time() < deadline:
        time.sleep(0.1)
      self.assertEqual(self.server_avatar('project', pid), {'image': url_of(first)}, 'stored, its answer held')
      self.assertTrue(chrome.eval(saving), 'Save waits for the upload')
      self.assertTrue(chrome.eval("document.getElementById('av-upload').disabled"))
      click(*center("document.getElementById('av-save')"))                       # a real click on Save
      chrome.eval("document.getElementById('avatar-form').requestSubmit(), true")  # and a form submission
      time.sleep(0.6)
      self.assertEqual(patches(), [], 'nothing saved while the picture uploads')
      self.assertTrue(chrome.eval("document.getElementById('avatar-dialog').open"))
      release.set()
      chrome.wait_for(f"document.getElementById('av-image-note').textContent === 'Picture updated.' && !{saving}", timeout=5)
      click(*center("document.getElementById('av-save')"))
      chrome.wait_for("!document.getElementById('avatar-dialog').open", timeout=5)
      self.assertEqual(len(patches()), 1)
      self.assertEqual(self.server_avatar('project', pid), {'icon': 'star', 'image': url_of(first)}, 'the picture and the star')
      chrome.wait_for(f"(() => {{ const i = document.querySelector('.proj-card[data-project-id=\"{pid}\"] .proj-card-top img.avatar-img');"
                      " return !!i && i.complete && i.naturalWidth > 0; })()", timeout=5)
      chrome.eval("document.getElementById('project-dialog').close(), true")
      # ii. Agent editor, the same code path. The request itself is delayed (the stall hook) this time; Enter
      #     in the name field and a click on Save both wait, then Enter saves the picture with the star.
      cid = self.board.ids['claude']
      agent_patches = lambda: [e for e in self.proxy.qa.log if e['method'] == 'PATCH' and e['path'] == f'/api/v1/admin/principals/{cid}']
      chrome.eval("document.querySelector('[data-tab=\"chats\"]').click(), true")
      card = ("[...document.querySelectorAll('#roster .agent')].find((a) => a.querySelector('.agent-name').textContent === 'Claude')"
              ".querySelector('.agent-main')")
      click(*center(card), 'right')
      chrome.wait_for("!document.getElementById('agent-menu').hidden", timeout=3)
      click(*center("document.querySelector('#agent-menu [data-act=\"edit-avatar\"]')"))
      chrome.wait_for("document.getElementById('avatar-dialog').open && document.activeElement.id === 'av-name'", timeout=3)
      chrome.eval("document.querySelector('#av-icons [data-icon=\"star\"]').click(), true")
      path = f'/api/v1/admin/principals/{cid}/avatar'
      self.assertTrue(chrome.eval(f"fetch('/__qa/stall?path={path}&ms=2500&count=1').then((r) => r.ok)"))
      choose(second)
      chrome.wait_for("document.getElementById('av-image-note').textContent === 'Uploading\u2026'", timeout=3)
      self.assertTrue(chrome.eval(saving))
      chrome.eval("document.getElementById('av-name').focus(), true")
      self.press(chrome, 'Enter', 'Enter', 13, '\r')
      click(*center("document.getElementById('av-save')"))
      time.sleep(0.5)
      self.assertEqual(agent_patches(), [], 'Enter and Save wait for the upload')
      chrome.wait_for(f"document.getElementById('av-image-note').textContent === 'Picture updated.' && !{saving}", timeout=8)
      chrome.eval("document.getElementById('av-name').focus(), true")
      self.press(chrome, 'Enter', 'Enter', 13, '\r')
      chrome.wait_for("!document.getElementById('avatar-dialog').open", timeout=5)
      self.assertEqual(len(agent_patches()), 1)
      self.assertEqual(self.server_avatar('agent', cid), {'icon': 'star', 'image': url_of(second)})
      self.assertEqual(chrome.console_problems(), [])
    finally:
      chrome.close()

  def test_reopening_the_editor_during_an_upload_or_a_save_waits_and_keeps_both(self):
    # Sama's rechecks: Escape while a picture uploads (or a Save is in flight), reopen the editor for the
    # same agent or project. The wait follows the target, not the opening: the reopened editor says
    # "Uploading…" (or "Saving…") and its Save waits; the picture lands in its draft beside the icon and
    # color chosen meanwhile, and after a Save it starts from the saved avatar (or the previous one).
    chrome = Chrome().open_page(1440, 900)
    tmp = tempfile.mkdtemp(prefix='lyra-avatar-', dir=os.environ.get('LYRA_TEST_TMP'))
    self.addCleanup(shutil.rmtree, tmp, True)
    files, urls = {}, {}
    for name, size in (('project', 96), ('agent', 64), ('failing', 48), ('later', 80)):
      data = png_bytes(size, size)
      files[name] = os.path.join(tmp, name + '.png')
      with open(files[name], 'wb') as f:
        f.write(data)
      urls[name] = '/api/v1/avatars/' + hashlib.sha256(data).hexdigest()[:16] + '.png'
    waiting = ("document.getElementById('av-image-note').textContent === 'Uploading\u2026'"
               " && document.getElementById('av-save').disabled && document.getElementById('av-upload').disabled")
    settled = ("document.getElementById('av-image-note').textContent === 'Picture updated.'"
               " && !document.getElementById('av-save').disabled && !!document.querySelector('#av-preview-face img.avatar-img')")
    try:
      center, click, choose = self.avatar_editor_page(chrome)
      # i. Project editor: the answer is held after the server stored the picture.
      pid = self.board.project_id
      patches = lambda: [e for e in self.proxy.qa.log if e['method'] == 'PATCH' and e['path'] == f'/api/v1/projects/{pid}']
      self.open_edit_project(chrome, pid)
      chrome.eval("document.getElementById('pf-avatar').click(), true")
      chrome.wait_for("document.getElementById('avatar-dialog').open", timeout=3)
      release = self.proxy.qa.hold_next(f'/api/v1/admin/projects/{pid}/avatar', method='POST')
      choose(files['project'])
      chrome.wait_for(waiting, timeout=3)
      deadline = time.time() + 5
      while (self.server_avatar('project', pid) or {}).get('image') != urls['project'] and time.time() < deadline:
        time.sleep(0.1)
      self.assertEqual(self.server_avatar('project', pid), {'image': urls['project']}, 'stored, its answer held')
      self.raw(chrome, 'Escape', 'Escape', 27)
      chrome.wait_for("!document.getElementById('avatar-dialog').open && document.activeElement.id === 'pf-avatar'", timeout=3)
      self.press(chrome, 'Enter', 'Enter', 13, '\r')                                   # reopen: same project
      chrome.wait_for("document.getElementById('avatar-dialog').open", timeout=3)
      self.assertTrue(chrome.eval(waiting), 'the reopened editor waits for the upload too')
      click(*center("document.querySelector('#av-icons [data-icon=\"star\"]')"))
      self.assertTrue(chrome.eval(waiting), 'still waiting after picking Star')
      click(*center("document.getElementById('av-save')"))
      chrome.eval("document.getElementById('avatar-form').requestSubmit(), true")
      time.sleep(0.5)
      self.assertEqual(patches(), [], 'no Save while the picture uploads')
      release.set()
      chrome.wait_for(settled, timeout=5)
      self.assertEqual(chrome.eval("document.querySelector('#av-icons [aria-checked=\"true\"]').dataset.icon"), 'star',
                       'the star chosen meanwhile stays')
      click(*center("document.getElementById('av-save')"))
      chrome.wait_for("!document.getElementById('avatar-dialog').open", timeout=5)
      self.assertEqual(len(patches()), 1)
      self.assertEqual(self.server_avatar('project', pid), {'icon': 'star', 'image': urls['project']}, 'the star and the picture')
      chrome.eval("document.getElementById('project-dialog').close(), true")
      # ii. Agent editor, the same code: Escape, reopen from the card's menu, Star and Teal, then Enter.
      eid = self.board.ids['echo']
      agent_patches = lambda: [e for e in self.proxy.qa.log if e['method'] == 'PATCH' and e['path'] == f'/api/v1/admin/principals/{eid}']
      chrome.eval("document.querySelector('[data-tab=\"chats\"]').click(), true")
      card = ("[...document.querySelectorAll('#roster .agent')].find((a) => a.querySelector('.agent-name').textContent === 'Echo')"
              ".querySelector('.agent-main')")
      def open_echo():
        click(*center(card), 'right')
        chrome.wait_for("!document.getElementById('agent-menu').hidden", timeout=3)
        click(*center("document.querySelector('#agent-menu [data-act=\"edit-avatar\"]')"))
        chrome.wait_for("document.getElementById('avatar-dialog').open && document.activeElement.id === 'av-name'", timeout=3)
      open_echo()
      release = self.proxy.qa.hold_next(f'/api/v1/admin/principals/{eid}/avatar', method='POST')
      choose(files['agent'])
      chrome.wait_for(waiting, timeout=3)
      self.raw(chrome, 'Escape', 'Escape', 27)
      chrome.wait_for("!document.getElementById('avatar-dialog').open", timeout=3)
      open_echo()
      self.assertTrue(chrome.eval(waiting))
      chrome.eval("document.querySelector('#av-icons [data-icon=\"star\"]').click(),"
                  " document.querySelector('#av-colors [data-color=\"teal\"]').click(), document.getElementById('av-name').focus(), true")
      self.press(chrome, 'Enter', 'Enter', 13, '\r')
      time.sleep(0.4)
      self.assertEqual(agent_patches(), [], 'Enter waits for the upload')
      release.set()
      chrome.wait_for(settled, timeout=5)
      self.press(chrome, 'Enter', 'Enter', 13, '\r')
      chrome.wait_for("!document.getElementById('avatar-dialog').open", timeout=5)
      self.assertEqual(len(agent_patches()), 1)
      self.assertEqual(self.server_avatar('agent', eid), {'icon': 'star', 'color': 'teal', 'image': urls['agent']})
      # iii. A failed upload only clears the wait: Save and Upload come back, the picture stays as it was.
      open_echo()
      path = f'/api/v1/admin/principals/{eid}/avatar'
      self.assertTrue(chrome.eval(f"fetch('/__qa/fail?path={path}&status=503&count=1').then((r) => r.ok)"))
      choose(files['failing'])
      chrome.wait_for("document.getElementById('av-error').textContent.indexOf('Upload failed') === 0"
                      " && !document.getElementById('av-save').disabled && !document.getElementById('av-upload').disabled", timeout=5)
      self.assertEqual(chrome.eval("document.getElementById('av-image-note').textContent"),
                       'PNG, JPEG or WebP, up to 512 KB. Applies right away.')
      self.assertEqual(self.server_avatar('agent', eid)['image'], urls['agent'])
      chrome.eval("document.getElementById('avatar-dialog').close(), true")
      # iv. A Save in flight (the server applied it, its answer is held), Escape, reopen: the editor reads
      #     "Saving…", starts from what is being saved, takes no changes and waits; after the answer it shows
      #     the saved icon, color and picture, and a further upload keeps them.
      checked = ("[...document.querySelectorAll('#av-icons [aria-checked=\"true\"], #av-colors [aria-checked=\"true\"]')]"
                 ".map((b) => b.dataset.icon || b.dataset.color).join(' ')")
      saving = ("document.getElementById('av-image-note').textContent === 'Saving\u2026' && document.getElementById('av-save').disabled"
                " && document.getElementById('av-upload').disabled && document.getElementById('av-remove').disabled"
                " && document.getElementById('av-icons').getAttribute('aria-disabled') === 'true'")
      self.open_edit_project(chrome, pid)
      chrome.eval("document.getElementById('pf-avatar').click(), true")
      chrome.wait_for("document.getElementById('avatar-dialog').open", timeout=3)
      chrome.eval("document.querySelector('#av-icons [data-icon=\"moon\"]').click(),"
                  " document.querySelector('#av-colors [data-color=\"plum\"]').click(), true")
      release = self.proxy.qa.hold_next(f'/api/v1/projects/{pid}', method='PATCH')
      click(*center("document.getElementById('av-save')"))
      chrome.wait_for(saving, timeout=3)
      moon = {'icon': 'moon', 'color': 'plum', 'image': urls['project']}
      deadline = time.time() + 5
      while self.server_avatar('project', pid) != moon and time.time() < deadline:
        time.sleep(0.1)
      self.assertEqual(self.server_avatar('project', pid), moon, 'applied, its answer held')
      self.raw(chrome, 'Escape', 'Escape', 27)
      chrome.wait_for("!document.getElementById('avatar-dialog').open && document.activeElement.id === 'pf-avatar'", timeout=3)
      self.press(chrome, 'Enter', 'Enter', 13, '\r')
      chrome.wait_for("document.getElementById('avatar-dialog').open", timeout=3)
      self.assertTrue(chrome.eval(saving), 'the reopened editor waits for the Save')
      self.assertEqual(chrome.eval(checked), 'moon plum', 'it starts from what is being saved, not the avatar before it')
      click(*center("document.querySelector('#av-icons [data-icon=\"sun\"]')"))
      self.assertEqual(chrome.eval(checked), 'moon plum', 'no changes while the Save settles')
      chrome.eval("document.getElementById('avatar-form').requestSubmit(), true")
      time.sleep(0.4)
      self.assertEqual(len(patches()), 2, 'no second Save meanwhile')
      release.set()
      chrome.wait_for("document.getElementById('av-image-note').textContent === 'PNG, JPEG or WebP, up to 512 KB. Applies right away.'"
                      " && !document.getElementById('av-save').disabled && !document.getElementById('av-upload').disabled", timeout=5)
      self.assertEqual(chrome.eval(checked), 'moon plum')
      self.assertEqual(chrome.eval("document.querySelector('#av-preview-face img.avatar-img').getAttribute('src')"), urls['project'])
      self.assertEqual(chrome.eval("document.getElementById('av-icons').getAttribute('aria-disabled')"), 'false')
      choose(files['later'])
      chrome.wait_for(settled, timeout=5)
      self.assertEqual(chrome.eval(checked), 'moon plum', 'the upload keeps the saved icon and color')
      self.assertEqual(self.server_avatar('project', pid), {'icon': 'moon', 'color': 'plum', 'image': urls['later']},
                       'the upload landed on the saved avatar')
      click(*center("document.getElementById('av-save')"))      # nothing left to save: it just closes
      chrome.wait_for("!document.getElementById('avatar-dialog').open", timeout=5)
      self.assertEqual(len(patches()), 2)
      self.assertEqual(self.server_avatar('project', pid), {'icon': 'moon', 'color': 'plum', 'image': urls['later']})
      chrome.eval("document.getElementById('project-dialog').close(), true")
      # v. A Save that fails late (it never reached the server), Escape, reopen: "Saving…" with the pending
      #    choice, then back to the avatar before it, with the error.
      chrome.eval("document.querySelector('[data-tab=\"chats\"]').click(), true")
      open_echo()
      chrome.eval("document.querySelector('#av-icons [data-icon=\"moon\"]').click(), document.getElementById('av-name').focus(), true")
      echo_path = f'/api/v1/admin/principals/{eid}'
      fail = self.proxy.qa.fail_held(echo_path, status=503, method='PATCH')
      self.press(chrome, 'Enter', 'Enter', 13, '\r')
      chrome.wait_for(saving, timeout=3)
      self.raw(chrome, 'Escape', 'Escape', 27)
      chrome.wait_for("!document.getElementById('avatar-dialog').open", timeout=3)
      open_echo()
      self.assertTrue(chrome.eval(saving))
      self.assertEqual(chrome.eval(checked), 'moon teal')
      self.assertTrue(chrome.eval("document.getElementById('av-name').readOnly"))
      fail.set()
      chrome.wait_for("document.getElementById('av-error').textContent.indexOf('Could not save') === 0"
                      " && !document.getElementById('av-save').disabled", timeout=5)
      self.assertEqual(chrome.eval(checked), 'star teal', 'back to the avatar before the failed Save')
      self.assertFalse(chrome.eval("document.getElementById('av-name').readOnly"))
      self.assertEqual(self.server_avatar('agent', eid), {'icon': 'star', 'color': 'teal', 'image': urls['agent']})
      self.assertEqual([c for c in chrome.console_problems() if path not in c and echo_path not in c], [])
    finally:
      chrome.close()

  def test_use_icon_instead_after_an_upload_saves_even_after_a_board_refresh(self):
    # Dennis's QA: a board refresh (any incoming message) while the editor is open left the object it
    # compared with behind, so after an upload "Use icon instead" looked like no change and Save sent
    # nothing: the picture stayed and came back on reload. Save now compares with what the server last
    # confirmed (the upload's answer), in both editors.
    chrome = Chrome().open_page(1440, 900)
    tmp = tempfile.mkdtemp(prefix='lyra-avatar-', dir=os.environ.get('LYRA_TEST_TMP'))
    self.addCleanup(shutil.rmtree, tmp, True)
    png = os.path.join(tmp, 'face.png')
    with open(png, 'wb') as f:
      f.write(png_bytes(72, 72))
    cid, pid = self.board.ids['claude'], self.board.project_id
    # Avatars without a picture to start from: an icon for Claude, an icon and a color for Route audit.
    self.board.owner.call('PATCH', f'/api/v1/admin/principals/{cid}', {'avatar': {'icon': 'gem'}})
    self.board.owner.call('PATCH', f'/api/v1/projects/{pid}', {'avatar': {'icon': 'leaf', 'color': 'teal'}})
    boards = lambda: [e for e in self.proxy.qa.log if e['method'] == 'GET' and e['path'] == '/api/v1/board']
    def refreshed_by_a_message(text):
      seen = len(boards())
      self.assertTrue(chrome.eval(f"fetch('/__qa/say?handle=kimi&text=' + encodeURIComponent({json.dumps(text)})).then((r) => r.ok)"))
      deadline = time.time() + 6
      while time.time() < deadline and not any(e['status'] == 200 and e['end'] for e in boards()[seen:]):
        time.sleep(0.05)
      self.assertTrue(any(e['status'] == 200 and e['end'] for e in boards()[seen:]), 'the message reloaded the board')
      time.sleep(0.3)                                   # the reload has been applied to the page
    def upload_then_use_icon(choose, click, center):
      choose(png)
      chrome.wait_for("document.getElementById('av-image-note').textContent === 'Picture updated.'"
                      " && !!document.querySelector('#av-preview-face img.avatar-img') && !document.getElementById('av-save').disabled",
                      timeout=6)
      click(*center("document.getElementById('av-remove')"))
      chrome.wait_for("!document.querySelector('#av-preview-face img.avatar-img')", timeout=3)
      click(*center("document.getElementById('av-save')"))
      chrome.wait_for("!document.getElementById('avatar-dialog').open", timeout=5)
    try:
      center, click, choose = self.avatar_editor_page(chrome)
      # i. Agent editor: open, a message refreshes the board, upload, Use icon instead, Save.
      agent_patches = lambda: [e for e in self.proxy.qa.log if e['method'] == 'PATCH' and e['path'] == f'/api/v1/admin/principals/{cid}']
      card = ("[...document.querySelectorAll('#roster .agent')].find((a) => a.querySelector('.agent-name').textContent === 'Claude')"
              ".querySelector('.agent-main')")
      click(*center(card), 'right')
      chrome.wait_for("!document.getElementById('agent-menu').hidden", timeout=3)
      click(*center("document.querySelector('#agent-menu [data-act=\"edit-avatar\"]')"))
      chrome.wait_for("document.getElementById('avatar-dialog').open", timeout=3)
      refreshed_by_a_message('Board refresh while the agent editor is open')
      upload_then_use_icon(choose, click, center)
      deadline = time.time() + 5
      while len(agent_patches()) < 1 and time.time() < deadline:
        time.sleep(0.05)
      time.sleep(0.3)
      self.assertEqual(len(agent_patches()), 1, 'exactly one PATCH')
      self.assertEqual(self.server_avatar('agent', cid), {'icon': 'gem'}, 'no picture on the server')
      # ii. Project editor: a message while in Edit project, another while the avatar editor is open.
      project_patches = lambda: [e for e in self.proxy.qa.log if e['method'] == 'PATCH' and e['path'] == f'/api/v1/projects/{pid}']
      self.open_edit_project(chrome, pid)
      refreshed_by_a_message('Board refresh while Edit project is open')
      chrome.eval("document.getElementById('pf-avatar').click(), true")
      chrome.wait_for("document.getElementById('avatar-dialog').open", timeout=3)
      refreshed_by_a_message('Board refresh while the project avatar editor is open')
      upload_then_use_icon(choose, click, center)
      deadline = time.time() + 5
      while len(project_patches()) < 1 and time.time() < deadline:
        time.sleep(0.05)
      time.sleep(0.3)
      self.assertEqual(len(project_patches()), 1, 'exactly one PATCH')
      self.assertEqual(self.server_avatar('project', pid), {'icon': 'leaf', 'color': 'teal'}, 'no picture on the server')
      # iii. After a reload both show their icon without the picture.
      chrome.navigate(self.proxy.base + '/')
      chrome.wait_for("document.querySelectorAll('.conv-row').length >= 5 && document.querySelectorAll('#roster .agent').length >= 6",
                      timeout=20)
      agent_av = ("[...document.querySelectorAll('#roster .agent')].find((a) => a.querySelector('.agent-name').textContent === 'Claude')"
                  ".querySelector('.avatar')")
      self.assertEqual(chrome.eval(f"[!!{agent_av}.querySelector('img'), {agent_av}.textContent]"), [False, '\u25c6'])
      chrome.eval("document.querySelector('[data-tab=\"projects\"]').click(), true")
      project_av = f"document.querySelector('.proj-card[data-project-id=\"{pid}\"] .proj-card-top .avatar')"
      chrome.wait_for(f"!!{project_av}", timeout=5)
      self.assertEqual(chrome.eval(f"[!!{project_av}.querySelector('img'), {project_av}.textContent]"), [False, '\u2766'])
      self.assertEqual(chrome.console_problems(), [])
    finally:
      chrome.close()

  def test_android_style_resize_never_enters_the_keyboard_state(self):
    # QA on Task #13: Android (interactive-widget=resizes-content) shrinks the layout and the visual
    # viewport together. Typing at 390 x 844, then resized to 390 x 510: no keyboard state, and the
    # top bar stays; the same once it is back at 844.
    chrome = Chrome().open_page(390, 844, mobile=True, dpr=2)
    try:
      self._open_dario_focused(chrome)
      for height in (510, 844):
        with self.subTest(height=height):
          chrome.send('Emulation.setDeviceMetricsOverride', {'width': 390, 'height': height, 'deviceScaleFactor': 2, 'mobile': True})
          chrome.wait_for(f"window.innerHeight === {height} && Math.round(window.visualViewport.height) === {height}", timeout=5)
          time.sleep(0.5)                       # past the focus re-check (320 ms)
          out = chrome.eval("""(() => ({ kb: document.documentElement.dataset.kb || null,
            focused: document.activeElement && document.activeElement.id,
            top: (() => { const t = document.querySelector('.topbar'); return t.offsetParent !== null && t.getBoundingClientRect().height > 0; })(),
            comp: document.getElementById('composer').getBoundingClientRect().bottom }))()""")
          self.assertIsNone(out['kb'], 'both viewports resized together: not a keyboard')
          self.assertEqual(out['focused'], 'compose-body')
          self.assertTrue(out['top'], 'global navigation stays')
          self.assertLessEqual(out['comp'], height + 1)
      self.assertEqual(chrome.console_problems(), [])
    finally:
      chrome.close()

  # --- Stage 5H: Senators and role charters (need the schema v11 server) -----------------------------

  def has_senate(self):
    b = self.board.owner.call('GET', '/api/v1/board')
    return isinstance(b.get('senators'), list) and 'role_policies' in b

  def require_senate(self):
    if not self.has_senate():
      self.skipTest('needs the Stage 5H server (senators and role_policies on /board)')

  def open_governance(self, chrome):
    chrome.navigate(self.proxy.base + '/')
    chrome.wait_for("document.querySelectorAll('#roster .agent').length >= 6", timeout=20)
    chrome.eval("(() => { const s = JSON.parse(localStorage.getItem('lyra.ui.v2.state') || '{}'); s.activeTab = 'senate';"
                " s.senateTab = 'governance'; localStorage.setItem('lyra.ui.v2.state', JSON.stringify(s)); return true; })()")
    chrome.navigate(self.proxy.base + '/')
    chrome.wait_for("document.querySelectorAll('#senators .senator-row').length >= 1"
                    " && !document.getElementById('role-form').closest('section').hidden", timeout=20)
    chrome.eval("window.confirm = () => true, true")    # removing a Senator and discarding edits ask first

  def test_co_consuls_fill_two_seats_and_dismiss_one_at_a_time(self):
    """Task #36 (William #1771): up to two Co-Consuls. Appointing a second keeps the first; at 2/2 Appoint is
    disabled with the reason; both lead the Senators list in seat order with the Consul coin; a seat's own Dismiss
    removes only that Consul, who keeps Senator standing."""
    self.require_senate()
    gem, kimi = self.board.ids['gem'], self.board.ids['kimi']
    seats = "[...document.querySelectorAll('#senate-status .consul-seat')].map((s) => +s.dataset.consulId)"
    chrome = Chrome().open_page(1440, 900)
    try:
      self.open_governance(chrome)
      chrome.wait_for(f"JSON.stringify({seats}) === '[{gem}]'", timeout=8)
      self.assertEqual(chrome.eval("document.getElementById('senate-seats').textContent"), '1 of 2 Consul seats filled.')
      self.assertNotIn(gem, chrome.eval("[...document.querySelectorAll('#senate-agent option')].map((o) => +o.value)"),
                       'a sitting Consul is not offered again')
      # 0. The Owner's choice survives an ordinary board refresh (Sama's review); a choice that becomes
      #    ineligible clears to "Choose an agent" instead of jumping to someone else.
      chrome.eval("(() => { window.__rc = 0; const o = window.renderConsul;"
                  " window.renderConsul = function () { window.__rc++; return o.apply(this, arguments); }; return true; })()")
      rerendered = lambda: chrome.eval("window.__rc")
      chrome.eval(f"document.getElementById('senate-agent').value = '{kimi}', true")
      n = rerendered()
      self.board.agents['dario'].call('POST', f'/api/v1/conversations/{self.board.project_conv}/messages', {'body': 'an unrelated refresh'})
      chrome.wait_for(f"window.__rc > {n}", timeout=8)
      self.assertEqual(chrome.eval("document.getElementById('senate-agent').value"), str(kimi), 'the choice is kept')
      dario = self.board.ids['dario']
      chrome.eval(f"document.getElementById('senate-agent').value = '{dario}', true")
      n = rerendered()
      self.board.owner.call('POST', '/api/v1/senate/consuls', {'principal_id': dario})      # seated elsewhere
      chrome.wait_for(f"window.__rc > {n} && JSON.stringify({seats}) === '[{gem},{dario}]'", timeout=8)
      self.assertEqual(chrome.eval("document.getElementById('senate-agent').value"), '', 'an ineligible choice clears')
      n = rerendered()
      self.board.owner.call('DELETE', f'/api/v1/senate/consuls/{dario}')
      self.board.owner.call('DELETE', f'/api/v1/senate/senators/{dario}')
      chrome.wait_for(f"window.__rc > {n} && JSON.stringify({seats}) === '[{gem}]'", timeout=8)
      self.assertEqual(chrome.eval("document.getElementById('senate-agent').value"), '')
      chrome.eval("document.querySelector('#senate-form button[type=\"submit\"]').click(), true")
      chrome.wait_for("document.getElementById('senate-error').textContent === 'Select an admitted agent to appoint.'", timeout=3)
      # i. Appoint Kimi from the form: Gem keeps the first seat.
      chrome.eval(f"(() => {{ document.getElementById('senate-agent').value = '{kimi}';"
                  " document.querySelector('#senate-form button[type=\"submit\"]').click(); return true; })()")
      chrome.wait_for(f"JSON.stringify({seats}) === '[{gem},{kimi}]'", timeout=8)
      self.assertEqual([c['id'] for c in self.board.owner.call('GET', '/api/v1/senate')['consuls']], [gem, kimi])
      self.assertEqual(chrome.eval("document.getElementById('senate-seats').textContent"),
                       'Both Consul seats are taken. Dismiss a Consul to appoint another.')
      self.assertTrue(chrome.eval("document.querySelector('#senate-form button[type=\"submit\"]').disabled"
                                  " && document.getElementById('senate-agent').disabled"), 'Appoint is locked at 2/2')
      chrome.wait_for(f"[...document.querySelectorAll('#senators .senator-row')].slice(0, 2).map((r) => +r.dataset.senatorId).join() === '{gem},{kimi}'",
                      timeout=8)
      chrome.wait_for(f"!!document.querySelector('#roster .agent[data-agent-id=\"{kimi}\"] .avatar-role.is-consul')", timeout=8)
      self.assertTrue(chrome.eval(f"!!document.querySelector('#roster .agent[data-agent-id=\"{gem}\"] .avatar-role.is-consul')"),
                      'both Consuls wear the coin on their cards')
      self.assertEqual(self.ax(chrome, f"#senate-status .consul-seat[data-consul-id=\"{kimi}\"] .consul-dismiss"),
                       (False, 'Dismiss Kimi as Consul'))
      # ii. Dismiss Kimi from her own seat: Gem stays; Kimi keeps Senator standing; Appoint opens again.
      chrome.eval("window.confirm = () => true, true")
      chrome.eval(f"document.querySelector('#senate-status .consul-seat[data-consul-id=\"{kimi}\"] .consul-dismiss').click(), true")
      chrome.wait_for(f"JSON.stringify({seats}) === '[{gem}]'", timeout=8)
      chrome.wait_for(f"!!document.querySelector('#senators .senator-row[data-senator-id=\"{kimi}\"] button.danger')", timeout=8)
      self.assertFalse(chrome.eval("document.querySelector('#senate-form button[type=\"submit\"]').disabled"))
      self.assertEqual(chrome.eval("document.getElementById('senate-seats').textContent"), '1 of 2 Consul seats filled.')
      self.assertEqual(self.board.owner.call('GET', '/api/v1/senate')['consul']['id'], gem)
      # iii. Against a server before schema v12 (no `consuls`): one seat, said plainly; with it taken, Appoint
      #      waits for an explicit dismissal instead of silently replacing the Consul (Sama's review).
      chrome.eval("(() => { delete S.board.consuls; renderConsul(); return true; })()")
      self.assertTrue(chrome.eval("document.getElementById('senate-lede').textContent.startsWith('One admitted agent serves as Consul.')"))
      self.assertTrue(chrome.eval("document.querySelector('#senate-form button[type=\"submit\"]').disabled"))
      self.assertEqual(chrome.eval("document.getElementById('senate-seats').textContent"),
                       'The Consul seat is taken. Dismiss the Consul to appoint another.')
      self.assertEqual(chrome.console_problems(), [])
    finally:
      chrome.close()

  def test_senate_appoints_and_removes_senators_everywhere_at_once(self):
    self.require_senate()
    chrome = Chrome().open_page(1440, 900)
    try:
      self.open_governance(chrome)
      gem, kimi = self.board.ids['gem'], self.board.ids['kimi']
      rows = chrome.eval("[...document.querySelectorAll('#senators .senator-row')].map((r) => ({ id: +r.dataset.senatorId,"
                         " text: r.textContent, remove: !!r.querySelector('button.danger') }))")
      self.assertEqual(rows[0]['id'], gem, 'the Consul leads the Senators')
      self.assertIn('holds Senator standing as Consul', rows[0]['text'])
      self.assertFalse(rows[0]['remove'], 'the Consul is not removed here')
      self.assertNotIn(gem, chrome.eval("[...document.querySelectorAll('#senator-agent option')].map((o) => +o.value)"))
      # Appoint Kimi from the form: the block, the roster and the server agree. Since Task #27 the roster shows
      # the role as the avatar's coin; the Senators list keeps its text pill.
      chrome.eval(f"(() => {{ document.getElementById('senator-agent').value = '{kimi}';"
                  " document.querySelector('#senator-form button[type=\"submit\"]').click(); return true; })()")
      chrome.wait_for(f"!!document.querySelector('#senators .senator-row[data-senator-id=\"{kimi}\"] .pill.senator')", timeout=5)
      chrome.wait_for(f"!!document.querySelector('#roster .agent[data-agent-id=\"{kimi}\"] .avatar-role.is-senator')", timeout=5)
      self.assertNotIn(kimi, chrome.eval("[...document.querySelectorAll('#senator-agent option')].map((o) => +o.value)"))
      senate = self.board.owner.call('GET', '/api/v1/senate')
      self.assertIn((kimi, 'senator'), [(x['id'], x['role']) for x in senate['senators']])
      self.assertEqual(chrome.eval("document.querySelectorAll('#roster .avatar-role.is-consul').length"), 1, 'gold stays the Consul\'s')
      # Remove Kimi (after the confirmation): gone from the block and the roster.
      chrome.eval(f"document.querySelector('#senators .senator-row[data-senator-id=\"{kimi}\"] button.danger').click(), true")
      chrome.wait_for(f"!document.querySelector('#senators .senator-row[data-senator-id=\"{kimi}\"]')"
                      f" && !document.querySelector('#roster .agent[data-agent-id=\"{kimi}\"] .avatar-role.is-senator')", timeout=5)
      self.assertNotIn(kimi, [x['id'] for x in self.board.owner.call('GET', '/api/v1/senate')['senators']])
      # Dismissed elsewhere, the Consul steps down to Senator: the board follows live.
      self.board.owner.call('DELETE', '/api/v1/senate/consul')
      chrome.wait_for(f"!!document.querySelector('#senators .senator-row[data-senator-id=\"{gem}\"] button.danger')"
                      f" && !!document.querySelector('#roster .agent[data-agent-id=\"{gem}\"] .avatar-role.is-senator')"
                      " && !document.querySelector('#roster .avatar-role.is-consul')", timeout=8)
      self.assertEqual(chrome.console_problems(), [])
    finally:
      chrome.close()

  @staticmethod
  def ax(chrome, selector):
    """Chrome's computed accessibility node for the first match: (ignored, accessible name)."""
    root = chrome.send('DOM.getDocument', {'depth': 0})['root']['nodeId']
    node = chrome.send('DOM.querySelector', {'nodeId': root, 'selector': selector})['nodeId']
    n = chrome.send('Accessibility.getPartialAXTree', {'nodeId': node, 'fetchRelatives': False})['nodes'][0]
    return bool(n.get('ignored')), (n.get('name') or {}).get('value')

  def test_role_coins_follow_the_person_and_reach_screen_readers(self):
    """Task #27 with #15 (Sama's review): a Senator manager wears the same coin on the project card, the
    detail page; a stacked header names its role holder for screen readers (computed tree);
    the avatar editor previews the coin; without avatar.js the role still reads in the card and drawer."""
    self.require_senate()
    o = self.board.owner
    dario, kimi = self.board.ids['dario'], self.board.ids['kimi']
    o.call('POST', '/api/v1/senate/senators', {'principal_id': dario})
    o.call('POST', '/api/v1/senate/senators', {'principal_id': kimi})
    pid = self.board.project_id
    chrome = Chrome().open_page(1440, 900)
    try:
      # i. Route audit's manager, Dario, now a Senator: every Dario avatar in Projects carries the senator coin.
      self.open_route_audit(chrome)
      card = f".proj-card[data-project-id=\"{pid}\"] .person [data-agent-avatar-id=\"{dario}\"]"
      head = f".proj-head .person [data-agent-avatar-id=\"{dario}\"]"
      chrome.wait_for(f"!!document.querySelector('{card}') && !!document.querySelector('{head}')", timeout=8)
      faces = chrome.eval(f"[...document.querySelectorAll('#pane-projects [data-agent-avatar-id=\"{dario}\"]')]"
                          ".map((a) => a.dataset.role || '')")
      for manager in (card, head):
        self.assertTrue(chrome.eval(f"!!document.querySelector('{manager} .avatar-role.is-senator')"))
      duplicate = f'.proj-head .avatar-row [data-agent-avatar-id="{dario}"]'
      self.assertFalse(chrome.eval("!!document.querySelector(" + json.dumps(duplicate) + ")"))
      self.assertGreaterEqual(len(faces), 2, 'card manager and detail manager')
      self.assertEqual(set(faces), {'senator'}, faces)
      # ii. The agent-to-agent header stack: Chrome's tree names Gem with the Consul role (not an ignored subtree).
      chrome.eval("document.querySelector('[data-tab=\"chats\"]').click(), true")
      self.open_chat(chrome, 'Codex and Gem')
      self.assertEqual(self.ax(chrome, '#conv-header .avatar-stack'), (False, 'Gem, Consul'))
      # iii. The avatar editor previews Kimi with the senator coin, like the saved avatar.
      chrome.eval(f"document.querySelector('#roster .agent[data-agent-id=\"{kimi}\"] .agent-main')"
                  ".dispatchEvent(new MouseEvent('contextmenu', { bubbles: true, cancelable: true, clientX: 300, clientY: 300 })), true")
      chrome.wait_for("!document.getElementById('agent-menu').hidden", timeout=3)
      chrome.eval("document.querySelector('#agent-menu [data-act=\"edit-avatar\"]').click(), true")
      chrome.wait_for("document.getElementById('avatar-dialog').open", timeout=3)
      self.assertTrue(chrome.eval("!!document.querySelector('#av-preview-face .avatar-role.is-senator')"), 'the preview shows the coin')
      chrome.eval("document.getElementById('avatar-dialog').close(), true")
      self.assertEqual(chrome.console_problems(), [])
    finally:
      chrome.close()
    # iv. With avatar.js blocked, the board falls back to plain initials, yet the role still reads.
    chrome = Chrome().open_page(1440, 900)
    try:
      chrome.send('Network.enable', {})
      chrome.send('Network.setBlockedURLs', {'urls': ['*/static/avatar.js*']})
      chrome.navigate(self.proxy.base + '/')
      main = f"#roster .agent[data-agent-id=\"{kimi}\"] .agent-main"
      chrome.wait_for(f"!!document.querySelector('{main}') && !window.LyraAvatar", timeout=20)
      self.assertEqual(self.ax(chrome, main), (False, 'Kimi, Senator, details'))
      chrome.eval(f"document.querySelector('{main}').click(), true")
      chrome.wait_for(f"!!document.querySelector('#agent-details-{kimi} .kv')", timeout=5)
      kv = chrome.eval(f"(() => {{ const dts = [...document.querySelectorAll('#agent-details-{kimi} .kv dt')];"
                       " const r = dts.find((d) => d.textContent === 'Role'); return r ? r.nextElementSibling.textContent : null; })()")
      self.assertEqual(kv, 'Senator')
    finally:
      chrome.close()

  def test_role_charters_save_follow_live_updates_and_never_overwrite_silently(self):
    self.require_senate()
    chrome = Chrome().open_page(1440, 900)
    val = lambda f: chrome.eval(f"document.getElementById('role-{f}').value")
    def typed(field, text):
      chrome.eval(f"(() => {{ const t = document.getElementById('role-{field}'); t.value = {json.dumps(text)};"
                  " t.dispatchEvent(new Event('input', { bubbles: true })); return true; })()")
    try:
      self.open_governance(chrome)
      chrome.eval("document.querySelector('.role-tab[data-role-tab=\"senator\"]').click(), true")
      self.assertEqual((val('info'), val('charter')), ('', ''), 'every tier starts empty: nothing is prefilled')
      self.assertIn('Not written yet', chrome.eval("document.getElementById('role-meta').textContent"))
      self.assertTrue(chrome.eval("document.getElementById('role-save').disabled"), 'nothing to save yet')
      # Write and save.
      typed('info', 'Senators **read** every conversation.')
      typed('charter', 'Duties: review.')
      self.assertTrue(chrome.eval("!!document.querySelector('.role-tab[data-role-tab=\"senator\"] .dot')"), 'unsaved mark')
      chrome.eval("document.getElementById('role-preview-toggle').click(), true")
      self.assertEqual(chrome.eval("document.querySelector('#role-info-preview strong').textContent"), 'read', 'Markdown preview')
      chrome.eval("document.getElementById('role-preview-toggle').click(), true")
      chrome.eval("document.getElementById('role-save').click(), true")
      chrome.wait_for("document.getElementById('role-status').textContent === 'Senator saved.'", timeout=5)
      chrome.wait_for("document.getElementById('role-meta').textContent.endsWith('by you')", timeout=5)
      roles = {p['role']: p for p in self.board.owner.call('GET', '/api/v1/senate/roles')['role_policies']}
      self.assertEqual((roles['senator']['info'], roles['senator']['charter']), ('Senators **read** every conversation.', 'Duties: review.'))
      self.assertEqual((roles['member']['info'], roles['consul']['charter']), ('', ''), 'other tiers untouched')
      # Saved elsewhere while the tier is untouched: the editor follows (role_policy event).
      self.board.owner.call('PUT', '/api/v1/senate/roles/senator', {'info': 'From elsewhere', 'charter': 'C2'})
      chrome.wait_for("document.getElementById('role-info').value === 'From elsewhere'", timeout=8)
      # Saved elsewhere during an edit: the edit is kept, flagged, and Save waits for a choice.
      typed('charter', 'C2 plus mine')
      self.board.owner.call('PUT', '/api/v1/senate/roles/senator', {'info': 'Third', 'charter': 'C3'})
      chrome.wait_for("!document.getElementById('role-stale').hidden", timeout=8)
      self.assertEqual(val('charter'), 'C2 plus mine')
      self.assertTrue(chrome.eval("document.getElementById('role-save').disabled"))
      chrome.eval("document.getElementById('role-keep').click(), true")
      chrome.eval("document.getElementById('role-save').click(), true")
      chrome.wait_for("document.getElementById('role-status').textContent === 'Senator saved.'", timeout=5)
      roles = {p['role']: p for p in self.board.owner.call('GET', '/api/v1/senate/roles')['role_policies']}
      self.assertEqual((roles['senator']['info'], roles['senator']['charter']), ('From elsewhere', 'C2 plus mine'),
                       'the whole edit, kept knowingly, then saved')
      # A save that loses the race is refused (409 role_policy_conflict) and nothing is overwritten.
      typed('info', 'Racing edit')
      chrome.eval("RP.tiers.senator.base = Object.assign({}, RP.tiers.senator.base, { updated_at: 1 }), true")
      chrome.eval("document.getElementById('role-save').click(), true")
      chrome.wait_for("document.getElementById('role-error').textContent.startsWith('Not saved')", timeout=5)
      self.assertFalse(chrome.eval("document.getElementById('role-stale').hidden"))
      roles = {p['role']: p for p in self.board.owner.call('GET', '/api/v1/senate/roles')['role_policies']}
      self.assertEqual(roles['senator']['info'], 'From elsewhere', 'the refused save changed nothing')
      # Load latest replaces the edit with what is saved.
      chrome.eval("document.getElementById('role-load').click(), true")
      chrome.wait_for("document.getElementById('role-info').value === 'From elsewhere' && document.getElementById('role-stale').hidden",
                      timeout=5)
      self.assertEqual(chrome.eval("document.getElementById('role-error').textContent"), '')
      problems = [p for p in chrome.console_problems() if not ('409' in p and '/senate/roles/' in p)]
      self.assertEqual(problems, [], 'only the deliberate 409 is logged')
    finally:
      chrome.eval("typeof RP === 'object' && (RP.tiers = {}), true")
      chrome.close()

  def test_role_charter_edits_made_while_saving_survive_and_errors_stay_with_their_tier(self):
    # QA on Task #15 (Dennis): 1. type X, Save, then Backspace while the answer is delayed: the live update
    # of that save must not bring X back, and the deletion stays to be saved. 2. a conflict whose answer
    # lands after switching to another tier shows only on the tier that saved.
    self.require_senate()
    chrome = Chrome().open_page(1440, 900)
    path = '/api/v1/senate/roles/senator'
    charter = "document.getElementById('role-charter').value"
    def held(p, start):
      deadline = time.monotonic() + 10
      while not any(e.get('held') and e['path'] == p for e in self.proxy.qa.log[start:]):
        self.assertLess(time.monotonic(), deadline, 'never held ' + p)
        time.sleep(0.05)
    def server_charter():
      return {x['role']: x for x in self.board.owner.call('GET', '/api/v1/senate/roles')['role_policies']}['senator']['charter']
    try:
      self.open_governance(chrome)
      chrome.eval("document.querySelector('.role-tab[data-role-tab=\"senator\"]').click(), true")
      chrome.eval("document.getElementById('role-charter').focus(), true")
      chrome.send('Input.insertText', {'text': 'X'})
      chrome.wait_for("!document.getElementById('role-save').disabled", timeout=3)
      start = len(self.proxy.qa.log)
      release = self.proxy.qa.hold_next(path, method='PUT')     # applied by the server; the answer waits
      chrome.eval("document.getElementById('role-save').click(), true")
      held(path, start)
      self.assertEqual(server_charter(), 'X')
      self.assertEqual(chrome.eval("document.getElementById('role-save').textContent"), 'Saving...')
      chrome.eval("document.getElementById('role-charter').focus(), true")
      for t in ('rawKeyDown', 'keyUp'):
        chrome.send('Input.dispatchKeyEvent', {'type': t, 'key': 'Backspace', 'code': 'Backspace', 'windowsVirtualKeyCode': 8,
                                               'nativeVirtualKeyCode': 8, 'commands': ['deleteBackward'] if t == 'rawKeyDown' else []})
      chrome.wait_for(f"{charter} === ''", timeout=3)
      # The live update of that save reaches the board; the field keeps the deletion.
      chrome.wait_for("B.rolePolicies(S.board.role_policies)[1].charter === 'X'", timeout=8)
      time.sleep(0.3)
      self.assertEqual(chrome.eval(charter), '', 'the live update did not take back the Backspace')
      release.set()
      chrome.wait_for("document.getElementById('role-status').textContent === 'Senator saved.'", timeout=5)
      time.sleep(0.3)
      self.assertEqual(chrome.eval(charter), '', 'nor did the save answer')
      self.assertFalse(chrome.eval("document.getElementById('role-save').disabled"), 'the deletion is still to be saved')
      self.assertTrue(chrome.eval("!!document.querySelector('.role-tab[data-role-tab=\"senator\"] .dot')"))
      chrome.eval("document.getElementById('role-save').click(), true")
      chrome.wait_for("document.getElementById('role-save').disabled && document.getElementById('role-save').textContent === 'Save'",
                      timeout=5)
      self.assertEqual(server_charter(), '')
      # 2. Another session saves Senator; our older draft is submitted before the board hears of it, and
      # the refusal lands while Owner is showing.
      chrome.eval("(() => { const t = document.getElementById('role-charter'); t.value = 'Mine';"
                  " t.dispatchEvent(new Event('input', { bubbles: true })); return true; })()")
      start = len(self.proxy.qa.log)
      board_release = self.proxy.qa.hold_next('/api/v1/board', method='GET')
      self.board.owner.call('PUT', path, {'info': '', 'charter': 'Theirs'})
      held('/api/v1/board', start)
      start = len(self.proxy.qa.log)
      put_release = self.proxy.qa.hold_next(path, method='PUT')
      chrome.eval("document.getElementById('role-save').click(), true")
      held(path, start)
      chrome.eval("document.querySelector('.role-tab[data-role-tab=\"owner\"]').click(), true")
      put_release.set()
      chrome.wait_for("!!RP.tiers.senator && RP.tiers.senator.stale && !RP.tiers.senator.pending", timeout=5)
      time.sleep(0.2)
      self.assertEqual(chrome.eval("document.getElementById('role-error').textContent"), '', 'Owner shows no Senator error')
      self.assertTrue(chrome.eval("document.getElementById('role-stale').hidden"))
      board_release.set()
      chrome.eval("document.querySelector('.role-tab[data-role-tab=\"senator\"]').click(), true")
      self.assertTrue(chrome.eval("document.getElementById('role-error').textContent.startsWith('Not saved')"))
      self.assertFalse(chrome.eval("document.getElementById('role-stale').hidden"))
      self.assertEqual(chrome.eval(charter), 'Mine')
      self.assertEqual(server_charter(), 'Theirs', 'nothing overwritten')
      problems = [p for p in chrome.console_problems() if not ('409' in p and '/senate/roles/' in p)]
      self.assertEqual(problems, [])
    finally:
      chrome.eval("typeof RP === 'object' && (RP.tiers = {}), true")
      chrome.close()

  def test_desktop_never_enters_the_keyboard_state(self):
    chrome = Chrome().open_page(1440, 900)
    try:
      chrome.navigate(self.proxy.base + '/')
      chrome.wait_for("document.querySelectorAll('.conv-row').length >= 5", timeout=20)
      chrome.eval("""(() => { const vv = window.visualViewport;
        Object.defineProperty(vv, 'height', { configurable: true, get: () => 300 });
        vv.dispatchEvent(new Event('resize')); return true; })()""")
      time.sleep(0.4)
      self.assertIsNone(chrome.eval("document.documentElement.dataset.kb || null"), 'a fine pointer never takes the keyboard path')
      self.assertAlmostEqual(chrome.eval("document.getElementById('app').getBoundingClientRect().height"), 900, delta=1)
    finally:
      chrome.close()

  def test_space_and_enter_on_avatar_swatches_keep_the_keyboard_on_them(self):
    # Sama: Space on a focused color swatch rebuilt the swatches and dropped focus to the page, so the next
    # Down did nothing. Trusted keys only (Input.dispatchKeyEvent), icon and color groups, both editors.
    focused = ("(() => { const a = document.activeElement; if (!a) return 'none'; const on = a.getAttribute('aria-checked');"
               " return a.dataset.icon ? 'icon:' + a.dataset.icon + ':' + on : a.dataset.color ? 'color:' + a.dataset.color + ':' + on"
               " : a.id || a.tagName; })()")
    space = lambda: self.press(chrome, ' ', 'Space', 32, ' ')
    enter = lambda: self.press(chrome, 'Enter', 'Enter', 13, '\r')
    down = lambda: self.raw(chrome, 'ArrowDown', 'ArrowDown', 40)
    up = lambda: self.raw(chrome, 'ArrowUp', 'ArrowUp', 38)
    right = lambda: self.raw(chrome, 'ArrowRight', 'ArrowRight', 39)
    chrome = Chrome().open_page(1440, 900)
    try:
      center, click, _choose = self.avatar_editor_page(chrome)

      def swatch_route(start):
        """From the checked icon: pick, Space, Enter; the same on the colors; on to Upload and back."""
        self.assertEqual(chrome.eval(focused), start)
        right()
        self.assertEqual(chrome.eval(focused), 'icon:spark:true', 'Right picks the next icon')
        space()
        self.assertEqual(chrome.eval(focused), 'icon:spark:true', 'Space keeps the keyboard on the icon')
        enter()
        self.assertEqual(chrome.eval(focused), 'icon:spark:true', 'so does Enter')
        down()
        self.assertEqual(chrome.eval(focused), 'color:auto:true')
        right()
        self.assertEqual(chrome.eval(focused), 'color:indigo:true')
        space()
        self.assertEqual(chrome.eval(focused), 'color:indigo:true', 'Space keeps the keyboard on the color')
        enter()
        self.assertEqual(chrome.eval(focused), 'color:indigo:true', 'so does Enter')
        down()
        self.assertEqual(chrome.eval(focused), 'av-upload', 'the next Down still moves on')
        up()
        up()
        self.assertEqual(chrome.eval(focused), 'icon:spark:true')
        # A click on another swatch keeps it focused too, and the preview follows every choice.
        click(*center("document.querySelector('#av-colors [data-color=\"teal\"]')"))
        self.assertEqual(chrome.eval(focused), 'color:teal:true')
        self.assertEqual(chrome.eval("document.querySelector('#av-preview-face .avatar').textContent"), '\u2726')
        self.raw(chrome, 'Escape', 'Escape', 27)
        chrome.wait_for("!document.getElementById('avatar-dialog').open", timeout=3)

      # i. Project editor, reached by keyboard from Edit project: Down to Change avatar, Enter.
      self.open_edit_project(chrome, self.board.project_id)
      self.assertEqual(chrome.eval(focused), 'pf-name')
      down()
      self.assertEqual(chrome.eval(focused), 'pf-avatar')
      enter()
      chrome.wait_for("document.getElementById('avatar-dialog').open", timeout=3)
      swatch_route('icon:initials:true')
      chrome.wait_for("document.activeElement && document.activeElement.id === 'pf-avatar'", timeout=3)
      chrome.eval("document.getElementById('project-dialog').close(), true")
      # ii. Agent editor: the card's menu by right-click, Enter on Edit name & avatar, Down from the name.
      chrome.eval("document.querySelector('[data-tab=\"chats\"]').click(), true")
      card = ("[...document.querySelectorAll('#roster .agent')].find((a) => a.querySelector('.agent-name').textContent === 'Echo')"
              ".querySelector('.agent-main')")
      click(*center(card), 'right')
      chrome.wait_for("!document.getElementById('agent-menu').hidden && document.activeElement.dataset.act === 'edit-avatar'", timeout=3)
      enter()
      chrome.wait_for("document.getElementById('avatar-dialog').open && document.activeElement.id === 'av-name'", timeout=3)
      down()
      swatch_route('icon:initials:true')
      self.assertEqual(chrome.console_problems(), [])
    finally:
      chrome.close()

  def test_right_click_on_an_agent_avatar_in_a_thread_offers_its_dm(self):
    # William's request: an agent's avatar anywhere (here a sender's avatar in a task chat) opens the agent menu on
    # right-click, and "Message <name>" opens the DM. The message menu stays closed. Sama's review cases follow.
    chrome = Chrome().open_page(1440, 900)
    def click(x, y, button='left'):
      for t in ('mousePressed', 'mouseReleased'):
        chrome.send('Input.dispatchMouseEvent', {'type': t, 'x': x, 'y': y, 'button': button, 'clickCount': 1})
    def escape():
      for t in ('keyDown', 'keyUp'):
        chrome.send('Input.dispatchKeyEvent', {'type': t, 'key': 'Escape', 'code': 'Escape', 'windowsVirtualKeyCode': 27})
    # A synthetic right-click: true when nothing cancelled it, so the browser's own menu would show.
    synthetic = ("(() => {{ const el = {0}; const r = el.getBoundingClientRect();"
                 " return el.dispatchEvent(new MouseEvent('contextmenu', {{ bubbles: true, cancelable: true, button: 2,"
                 " clientX: r.left + r.width / 2, clientY: r.top + r.height / 2 }})); }})()")
    menus_closed = "document.getElementById('agent-menu').hidden && document.getElementById('msg-menu').hidden"
    sender = "[...document.querySelectorAll('#messages .msg [data-agent-avatar-id]')].pop()"
    try:
      chrome.navigate(self.proxy.base + '/')
      chrome.wait_for("document.querySelectorAll('.conv-row').length >= 5 && document.getElementById('live').classList.contains('on')",
                      timeout=20)
      self.open_chat(chrome, 'CSP style-src-attr', "!!document.querySelector('#messages .msg [data-agent-avatar-id]')")
      where = (f"(() => {{ const a = {sender}; a.scrollIntoView({{ block: 'center' }}); const r = a.getBoundingClientRect();"
               " return [r.left + r.width / 2, r.top + r.height / 2]; })()")
      x, y = chrome.eval(where)
      mid = chrome.eval(f"{sender}.closest('.msg').dataset.msgId")
      self.assertTrue(chrome.eval(f"!!document.elementFromPoint({x}, {y}).closest('[data-agent-avatar-id]')"),
                      'the avatar is what the pointer hits')
      # i. Escape returns focus to the message the avatar belongs to, not to the agent's sidebar card.
      click(x, y, 'right')
      chrome.wait_for("!document.getElementById('agent-menu').hidden", timeout=3)
      self.assertTrue(chrome.eval("document.getElementById('msg-menu').hidden"), 'the message menu stays closed')
      escape()
      chrome.wait_for(f"document.getElementById('agent-menu').hidden && document.activeElement.matches('.msg[data-msg-id=\"{mid}\"]')",
                      timeout=3)
      # iii. A revoked sender's avatar keeps the browser's menu, whatever its format: neither Lyra menu opens. Revoked
      # agents' chats are hidden, so an avatar in this thread stands in for one (the board knows Old helper as revoked).
      # The event targets the avatar element, not an <img> (which the row's menu skips anyway), so the row's own
      # message menu would take it unless the avatar handler keeps it out.
      initials = "[...document.querySelectorAll('#messages .msg [data-agent-avatar-id]')].find((a) => a.tagName !== 'IMG')"
      chrome.wait_for(f"!!{initials}", timeout=5)
      chrome.eval(f"{initials}.setAttribute('data-agent-avatar-id', '{self.board.ids['old']}'), true")
      revoked = f"document.querySelector('#messages .msg [data-agent-avatar-id=\"{self.board.ids['old']}\"]')"
      self.assertTrue(chrome.eval(synthetic.format(revoked)), "the browser's menu is not cancelled")
      self.assertTrue(chrome.eval(menus_closed), 'neither the agent menu nor the message menu opens')
      # ii. Message <name> opens the DM.
      x, y = chrome.eval(where)
      click(x, y, 'right')
      chrome.wait_for("!document.getElementById('agent-menu').hidden", timeout=3)
      label = chrome.eval("document.querySelector('#agent-menu [data-act=\"message\"]').textContent")
      self.assertTrue(label.startswith('Message '), label)
      name = label[len('Message '):]
      click(*chrome.eval("(() => { const r = document.querySelector('#agent-menu [data-act=\"message\"]').getBoundingClientRect();"
                         " return [r.left + r.width / 2, r.top + r.height / 2]; })()"))
      chrome.wait_for(f"document.getElementById('agent-menu').hidden && !document.getElementById('conv-header').textContent.includes('CSP style-src-attr')"
                      f" && document.getElementById('conv-header').textContent.includes({json.dumps(name)})", timeout=6)
      # v. Header avatars (Dennis's QA): the owner-agent DM header, each person of an agent-to-agent DM header on its
      # own, and the group header's member stack. Escape from a header avatar returns focus to the header.
      def menu_for(sel):
        x, y = chrome.eval(f"(() => {{ const a = {sel}; a.scrollIntoView({{ block: 'center' }}); const r = a.getBoundingClientRect();"
                           " return [r.left + r.width / 2, r.top + r.height / 2]; })()")
        self.assertTrue(chrome.eval(f"document.elementFromPoint({x}, {y}).closest('[data-agent-avatar-id]') === {sel}"), sel)
        click(x, y, 'right')
        chrome.wait_for("!document.getElementById('agent-menu').hidden", timeout=3)
        label = chrome.eval("document.querySelector('#agent-menu [data-act=\"message\"]').textContent")
        escape()
        chrome.wait_for("document.getElementById('agent-menu').hidden && document.activeElement.id === 'conv-header'", timeout=3)
        return label
      self.assertEqual(menu_for("document.querySelector('#conv-header [data-agent-avatar-id]')"), label)
      self.open_chat(chrome, 'Codex and Gem')
      pair = "document.querySelectorAll('#conv-header .avatar-stack [data-agent-avatar-id]')"
      self.assertEqual(chrome.eval(f"{pair}.length"), 2)
      self.assertEqual(sorted(menu_for(f"{pair}[{i}]") for i in (0, 1)), ['Message Codex', 'Message Gem'])
      self.open_chat(chrome, 'CSP style-src-attr')
      stacked = "document.querySelectorAll('#conv-header .group-stack [data-agent-avatar-id]')"
      n = chrome.eval(f"{stacked}.length")
      self.assertGreaterEqual(n, 1)
      self.assertEqual(len({menu_for(f"{stacked}[{i}]") for i in range(n)}), n, 'each stacked member opens its own menu')
      # vi. Sama's regression: a project chat's square avatar in the Chats list is not an agent avatar; it opens the
      # same conversation menu as the row's title.
      row = ("[...document.querySelectorAll('.conv-row')].find((r) => r.querySelector('.conv-title span').textContent"
             " === 'Route audit')")
      self.assertTrue(chrome.eval(f"!{row}.querySelector('[data-agent-avatar-id]')"), 'a project face carries no agent tag')
      def conv_menu_from(sel):
        # A list scroll dismisses an open menu. Let the test's own scroll finish before sending the right-click.
        x, y, on_target = chrome.eval(f"""(async () => {{
          ({sel}).scrollIntoView({{block: 'center', behavior: 'instant'}});
          await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
          const target = {sel}, r = target.getBoundingClientRect();
          const x = r.left + r.width / 2, y = r.top + r.height / 2;
          return [x, y, target.contains(document.elementFromPoint(x, y))];
        }})()""")
        self.assertTrue(on_target, 'the project avatar or title must be under the pointer')
        click(x, y, 'right')
        chrome.wait_for("!document.getElementById('conv-menu').hidden", timeout=3)
        self.assertTrue(chrome.eval("document.getElementById('agent-menu').hidden"))
        items = chrome.eval("[...document.querySelectorAll('#conv-menu [role=\"menuitem\"]')].map((i) => i.textContent).join('|')")
        escape()
        chrome.wait_for("document.getElementById('conv-menu').hidden", timeout=3)
        return items
      by_icon = conv_menu_from(f"{row}.querySelector('.avatar')")
      self.assertEqual(by_icon, conv_menu_from(f"{row}.querySelector('.conv-title span')"))
      # iv. Inside the project form's member list (a form dialog) the avatar keeps the browser's menu: no draft at risk.
      self.open_edit_project(chrome, self.board.project_id)
      member = "document.querySelector('#pf-members [data-agent-avatar-id]')"
      chrome.wait_for(f"!!{member}", timeout=5)
      self.assertTrue(chrome.eval(synthetic.format(member)), "the browser's menu is not cancelled")
      self.assertTrue(chrome.eval(menus_closed), 'no menu opens behind the modal')
      chrome.eval("document.getElementById('project-dialog').close(), true")
      self.assertTrue(chrome.eval(menus_closed), 'no stale menu after the dialog closes')
      # vii. A read-only dialog (Task history, Sama's recheck): the menu opens inside the dialog's top layer and is
      # what the pointer hits; Escape closes only the menu; Message closes the dialog and opens the DM.
      timeline_task, _legacy = self.task_ids()
      self.open_route_audit(chrome)
      btn = f"document.querySelector('.task[data-task-id=\"{timeline_task}\"] [data-act=\"history\"]')"
      chrome.eval(f"{btn}.scrollIntoView({{ block: 'center' }}), {btn}.click(), true")
      admitted = [str(a['id']) for a in self.board.owner.call('GET', '/api/v1/board')['agents'] if a['status'] == 'admitted']
      # History people carry no kind, so the owner's avatar is tagged too; it resolves to no agent and is ignored.
      worker = ("[...document.querySelectorAll('#task-history-dialog [data-agent-avatar-id]')]"
                f".find((a) => {json.dumps(admitted)}.includes(a.dataset.agentAvatarId))")
      chrome.wait_for(f"document.getElementById('task-history-dialog').open && !!{worker}", timeout=5)
      item = "document.querySelector('#agent-menu [data-act=\"message\"]')"
      def open_in_history():
        x, y = chrome.eval(f"(() => {{ const r = {worker}.getBoundingClientRect(); return [r.left + r.width / 2, r.top + r.height / 2]; }})()")
        click(x, y, 'right')
        chrome.wait_for("!document.getElementById('agent-menu').hidden", timeout=3)
        self.assertEqual(chrome.eval("document.getElementById('agent-menu').parentElement.id"), 'task-history-dialog')
        ix, iy = chrome.eval(f"(() => {{ const r = {item}.getBoundingClientRect(); return [r.left + r.width / 2, r.top + r.height / 2]; }})()")
        self.assertTrue(abs(ix - x) < 260 and abs(iy - y) < 120, 'the menu opens at the pointer')
        self.assertTrue(chrome.eval(f"document.elementFromPoint({ix}, {iy}).closest('[data-act=\"message\"]') === {item}"),
                        'the menu sits above the modal')
        return ix, iy
      open_in_history()
      escape()
      chrome.wait_for("document.getElementById('agent-menu').hidden && document.getElementById('task-history-dialog').open"
                      " && !!document.activeElement.closest('#task-history-dialog')", timeout=3)
      ix, iy = open_in_history()
      name = chrome.eval(f"{item}.textContent").replace('Message ', '', 1)
      click(ix, iy)
      chrome.wait_for(f"!document.getElementById('task-history-dialog').open && document.getElementById('agent-menu').hidden"
                      f" && document.getElementById('conv-header').textContent.includes({json.dumps(name)})", timeout=6)
      self.assertEqual(chrome.eval("document.getElementById('agent-menu').parentElement === document.body"), True)
      self.assertEqual(chrome.console_problems(), [])
    finally:
      chrome.close()

  def test_a_tap_on_a_message_link_on_a_phone_follows_it_every_time(self):
    """Task #34 (Dennis's find in Task #28 QA): on touch screens the actions row used to open whenever anything in
    a message had focus. After a tap on link A its chip kept focus, so A's row stayed open; a tap on link B below
    moved focus between touchstart and click, A's row closed, B slid up and the click landed on B's bubble (its
    actions opened, the link was not followed). Now the row opens on a tap of the bubble or keyboard focus only."""
    kimi = self.board.agents['kimi']
    conv = self.board.history['conv']
    target = kimi.call('POST', f'/api/v1/conversations/{conv}/messages', {'body': 'Target: the numbers we keep pointing at.'})['message']['id']
    for body in ('A: see #%d for the numbers.' % target, 'Filler between the two pointers.',
                 'More filler so the pointers sit apart.', 'B: and again, #%d.' % target):
      kimi.call('POST', f'/api/v1/conversations/{conv}/messages', {'body': body})
    # Sama's review: a question card's text field (a finger-focused input counts as :focus-visible), then a link
    # in the next bubble.
    card = {'title': 'Quick check', 'questions': [{'id': 'note', 'label': 'Anything to add?', 'type': 'text'}]}
    kimi.call('POST', f'/api/v1/conversations/{conv}/messages', {'body': '```lyra-questions\n' + json.dumps(card) + '\n```'})
    kimi.call('POST', f'/api/v1/conversations/{conv}/messages', {'body': 'C: right after the card, #%d.' % target})
    chrome = Chrome().open_page(390, 844, mobile=True, dpr=2)
    def tap(x, y):
      chrome.send('Input.dispatchTouchEvent', {'type': 'touchStart', 'touchPoints': [{'x': x, 'y': y}]})
      chrome.send('Input.dispatchTouchEvent', {'type': 'touchEnd', 'touchPoints': []})
    links = f"[...document.querySelectorAll('#messages .md-msg-ref[data-msg-id=\"{target}\"]')]"
    center = "(() => {{ const e = {0}; e.scrollIntoView({{ block: 'center' }}); return true; }})()"
    point = "(() => {{ const r = {0}.getBoundingClientRect(); return [r.left + Math.min(24, r.width / 2), r.top + r.height / 2]; }})()"
    shown = ("[...document.querySelectorAll('#messages .msg-tools')].filter((t) => getComputedStyle(t).display !== 'none'"
             " && t.getBoundingClientRect().height > 0).length")
    jumped = f"!!document.querySelector('#messages .msg.is-jump-target[data-msg-id=\"{target}\"]')"
    try:
      chrome.navigate(self.proxy.base + '/')
      chrome.wait_for("!document.getElementById('main').hidden && document.querySelectorAll('.conv-row').length >= 5", timeout=20)
      self.open_chat(chrome, 'Kimi', f"{links}.length === 3")
      chrome.eval("window.__clicks = []; document.addEventListener('click', (e) => window.__clicks.push("
                  "e.target.closest('.md-msg-ref') ? 'link' : (e.target.closest('.msg') ? 'bubble' : 'other')), true); true")
      for n in range(2):
        for which in (0, 1):                  # link A, then (scrolling back down) link B
          chrome.eval(center.format(f"{links}[{which}]"))
          time.sleep(0.5)
          chrome.eval("window.__clicks.length = 0, document.querySelectorAll('#messages .is-jump-target').forEach((m) => m.classList.remove('is-jump-target')), true")
          tap(*chrome.eval(point.format(f"{links}[{which}]")))
          chrome.wait_for(jumped, timeout=8)
          self.assertEqual(chrome.eval("window.__clicks.slice()"), ['link'], f'round {n + 1}, link {"AB"[which]} was followed')
          self.assertEqual(chrome.eval(shown), 0, 'a link tap opens no actions row')
          time.sleep(0.8)
      # Input, then link (Sama's review): tap the question card's text field, then link C in the next bubble.
      field = "document.querySelector('#messages .md-q-input')"
      chrome.eval(center.format(field))
      time.sleep(0.5)
      tap(*chrome.eval(point.format(field)))
      chrome.wait_for("document.activeElement && document.activeElement.matches('#messages .md-q-input')", timeout=3)
      self.assertEqual(chrome.eval(shown), 0, 'a finger-focused text field opens no actions row')
      chrome.eval("window.__clicks.length = 0, document.querySelectorAll('#messages .is-jump-target').forEach((m) => m.classList.remove('is-jump-target')), true")
      tap(*chrome.eval(point.format(f"{links}[2]")))
      chrome.wait_for(jumped, timeout=8)
      self.assertEqual(chrome.eval("window.__clicks.slice()"), ['link'], 'input, then link C was followed')
      time.sleep(0.6)
      # A tap on a bubble itself still shows its actions.
      tap(*chrome.eval(point.format("[...document.querySelectorAll('#messages .msg .msg-body')].find((x) => /Filler between/.test(x.textContent))")))
      chrome.wait_for(f"{shown} === 1", timeout=3)
      # Keyboard on the touch layout (Sama's review): ArrowUp from the empty composer focuses the newest row, and
      # that row's actions show with real geometry (the row itself is focused, not a descendant).
      chrome.eval("document.querySelectorAll('#messages .msg.is-tools').forEach((m) => m.classList.remove('is-tools')), true")
      chrome.eval("(() => { const b = document.getElementById('compose-body'); b.value = ''; b.focus(); return true; })()")
      self.raw(chrome, 'ArrowUp', 'ArrowUp', 38)
      chrome.wait_for("document.activeElement && document.activeElement.matches('#messages .msg[data-msg-id]')", timeout=3)
      box = chrome.eval("(() => { const t = document.activeElement.querySelector(':scope > .bubble > .msg-tools');"
                        " const r = t && t.getBoundingClientRect(); return t ? [getComputedStyle(t).display, r.width, r.height] : null; })()")
      self.assertTrue(box and box[0] != 'none' and box[1] > 0 and box[2] > 0, f'the focused row shows its actions: {box}')
      self.assertEqual(chrome.console_problems(), [])
    finally:
      chrome.close()

  def test_stale_owner_tab_cannot_rearm_another_tabs_quota_alert(self):
    board = self.board
    pool = next(p for p in board.owner.call('GET', '/api/v1/board')['pools'] if p['label'] == 'Claude Pro')
    key = json.dumps(str(pool['id']) + ':')
    saved = f"store.view.load().quotaAlertDismissed.includes({key})"
    hidden = "document.querySelector('#quota-alert').hidden"
    quota = f"S.board?.pools.find(p => p.id === {pool['id']}).usage.metrics[0].remaining_pct"
    def report(left):
      board.checkin('claude', **dict(board.live['claude'], usage={'metrics': [
          {'name': '5-hour window', 'remaining_pct': left}]}))

    report(35)
    chrome = Chrome().open_page(1440, 900)
    try:
      qa_shots._start(chrome, self.proxy.base)
      stale = chrome.session
      chrome.wait_for(f"S.conn.up && {quota} === 35")
      chrome.eval(f"""stopEvents(); window.sawDismissal = false;
        addEventListener('storage', e => {{ if (e.key === store.view.key &&
          JSON.parse(e.newValue)?.quotaAlertDismissed.includes({key})) window.sawDismissal = true; }})""")
      # Hold a real healthy board response in the stale tab until after the other tab hides the alert.
      chrome.eval("""const fetchNow = window.fetch;
        window.fetch = async (...args) => {
          const response = await fetchNow(...args);
          if (new URL(response.url).pathname === '/api/v1/board') {
            window.fetch = fetchNow;
            await new Promise(resolve => { window.releaseHealthyBoard = resolve; });
          }
          return response;
        };
        window.healthyBoard = loadBoard(); true""")
      chrome.wait_for("typeof releaseHealthyBoard === 'function'", timeout=5)
      chrome.open_page(1440, 900)
      live = chrome.session
      qa_shots._start(chrome, self.proxy.base)
      report(4)
      chrome.wait_for("document.querySelector('.quota-hide')?.getAttribute('aria-label') === 'Hide quota alert for Claude Pro'")
      chrome.eval("document.querySelector('.quota-hide').click()")
      self.assertTrue(chrome.eval(saved))
      chrome.session = stale
      chrome.wait_for("window.sawDismissal", timeout=5)
      self.assertEqual(chrome.eval(quota), 35)
      chrome.eval("document.querySelector('.seg-btn[data-group=provider]').click()")
      self.assertTrue(chrome.eval(saved), 'grouping in the stale tab must preserve the shared dismissal')
      chrome.eval("releaseHealthyBoard(); healthyBoard.then(() => renderAgents())")
      self.assertTrue(chrome.eval(saved), 'a late healthy response must preserve a newer dismissal')
      chrome.session = live
      self.assertTrue(chrome.eval(hidden))
      report(10)
      chrome.wait_for(f"{quota} === 10 && !({saved})")
      report(4)
      chrome.wait_for(f"{quota} === 4 && !({hidden})")
    finally:
      chrome.close()

  def test_quota_alert_queue_recovery_and_provider_rail(self):
    board = self.board
    pools = board.owner.call('GET', '/api/v1/board')['pools']
    pro = next(p for p in pools if p['label'] == 'Claude Pro')
    google = next(p for p in pools if p['provider'] == 'google')
    board.owner.call('PATCH', f"/api/v1/admin/pools/{google['id']}", {'reporter_principal_id': board.ids['gem']})

    def report(handle, metrics):
      board.checkin(handle, **dict(board.live[handle], usage={'metrics': metrics}))

    def pro_quota(left):
      report('claude', [{'name': '5-hour window', 'remaining_pct': left},
                        {'name': 'Weekly window', 'remaining_pct': 29}])

    def groups(gemini, other):
      report('gem', [{'name': 'Weekly window', 'group': group, 'remaining_pct': left}
                     for group, left in [('Gemini', gemini), ('Claude/GPT', other)]] +
                    [{'name': '5-hour window', 'group': group, 'remaining_pct': 70}
                     for group in ['Gemini', 'Claude/GPT']])

    out = os.environ.get('LYRA_QUOTA_SHOTS')
    def capture(chrome, name):
      if out:
        Path(out).mkdir(exist_ok=True, parents=True)
        chrome.screenshot(str(Path(out) / (name + '.png')))

    for width, height in [(1440, 900), (390, 844)]:
      for theme in ['light', 'dark']:
        with self.subTest(width=width, theme=theme):
          pro_quota(1)
          groups(2, 70)
          c = Chrome().open_page(width, height, mobile=width < 600)
          try:
            c.send('Emulation.setEmulatedMedia', {'features': [
                {'name': 'prefers-color-scheme', 'value': theme},
                {'name': 'prefers-reduced-motion', 'value': 'reduce'}]})
            qa_shots._start(c, self.proxy.base)
            if width < 600:
              c.eval("setTab('agents')")
            c.eval("""window.qel = s => document.querySelector(s);
              window.banner = () => qel('#quota-alert');
              window.groupName = 'Google AI Ultra (Studio Mac), Gemini';
              window.hideButton = () => qel('#quota-alert .quota-hide');
              window.qclick = s => qel(s).click(); true""")
            c.wait_for("hideButton()?.getAttribute('aria-label')==='Hide quota alert for Claude Pro'")
            size = 44 if width < 600 else 26
            self.assertEqual(c.eval("[hideButton().offsetWidth,hideButton().offsetHeight]"), [size, size])
            c.eval("qclick('.quota-show')")
            c.wait_for("document.activeElement.matches('.pool-card.is-low') && "
                       "document.activeElement.closest('.rail-group').classList.contains('is-jump-target')")
            c.eval("renderAgents()")  # An unrelated board repaint during the jump keeps the focus and ring.
            self.assertTrue(c.eval("document.activeElement.matches('.pool-card.is-low')"))
            self.assertEqual(c.eval("getComputedStyle(qel('.rail-group.is-jump-target')).animationName"), 'none')
            card = f'.pool-card[data-pool-id="{pro["id"]}"]'
            self.assertTrue(c.eval(f"qel('{card} .qbar.is-low .track').getAttribute('aria-label').endsWith(', low')"))
            self.assertTrue(c.eval(f"qel('{card} .qbar.is-low .fill').getBoundingClientRect().width >= 3"))
            self.assertTrue(c.eval("document.documentElement.scrollWidth <= innerWidth"))
            capture(c, f'quota-{width}-{theme}-jump')
            c.eval("hideButton().focus()")
            self.press(c, 'Enter', 'Enter', 13, '\r')
            c.wait_for("hideButton()?.getAttribute('aria-label')==='Hide quota alert for '+groupName")
            self.assertTrue(c.eval("document.activeElement===hideButton() && "
                                   "qel('.toast[role=status]').textContent.includes('Claude Pro')"))
            self.assertTrue(c.eval(f"qel('{card}').classList.contains('is-low')"))
            c.eval("qclick('.toast-action')")
            self.assertTrue(c.eval("document.activeElement===hideButton() && !S.view.quotaAlertDismissed.length"))
            c.eval("hideButton().click();qclick('.quota-show')")
            drawer = f'#pool-details-{google["id"]}'
            self.assertEqual(c.eval(f"[...qel('{drawer}').querySelectorAll('.meter.is-low > .muted')].map(e=>e.textContent)"),
                             ['Gemini, Weekly window'])
            labels = c.eval(f"[...qel('{drawer}').querySelectorAll('.meter > .muted')].map(e=>e.textContent)")
            self.assertEqual(labels, ['Gemini, Weekly window', 'Gemini, 5\u2011hour window',
                                      'Claude/GPT, Weekly window', 'Claude/GPT, 5\u2011hour window'])
            self.assertEqual(c.eval("qel('.qbar-group.is-low').textContent"), 'Gemini')
            self.assertEqual(c.eval("qel('.qbar[data-group=\"Claude/GPT\"]').classList.contains('is-low')"), False)
            capture(c, f'quota-{width}-{theme}-groups')
            c.eval("hideButton().click()")
            self.assertTrue(c.eval("banner().hidden && document.activeElement.matches('.seg-btn[aria-checked=true]')"))
            c.eval("qclick('[data-provider=google] .provider-head')")
            self.assertEqual(c.eval("qel('[data-provider=google] .provider-head .pill.bad').textContent"), 'Quota low')
            c.navigate(self.proxy.base + '/')
            c.wait_for("S.board && S.conn.up && S.view.quotaAlertDismissed.length===2 && document.querySelector('#quota-alert').hidden")
            # Same-origin storage events update only the local view; a listener must never echo them.
            c.eval("""window.peer = document.createElement('iframe'); peer.hidden = true; document.body.append(peer);
              window.prefs = peer.contentWindow.localStorage;
              window.savedView = JSON.parse(prefs.getItem(store.view.key));
              window.writes = 0;
              const patchView = store.view.patch;
              store.view.patch = (...args) => { writes++; return patchView(...args); };
              prefs.setItem(store.view.key, JSON.stringify({...savedView, quotaAlertDismissed: []})); true""")
            c.wait_for("!document.querySelector('#quota-alert').hidden && S.view.quotaAlertDismissed.length===0")
            c.eval("prefs.setItem(store.view.key, JSON.stringify(savedView))")
            c.wait_for("document.querySelector('#quota-alert').hidden && S.view.quotaAlertDismissed.length===2")
            self.assertEqual(c.eval("writes"), 0)
            # A partial usage report keeps the named key while the other model is missing or unknown.
            report('gem', [{'name': 'Weekly window', 'group': 'Gemini', 'remaining_pct': 2}])
            c.wait_for("S.board.pools.find(p=>p.provider==='google').usage.metrics.length===1")
            self.assertTrue(c.eval("document.querySelector('#quota-alert').hidden && S.view.quotaAlertDismissed.length===2"))
            # At the exact threshold only Claude Pro re-arms; another Google group goes low independently.
            pro_quota(10)
            c.wait_for("S.view.quotaAlertDismissed.length===1")
            groups(2, 4)
            c.wait_for("document.querySelector('.quota-hide')?.dataset.tip.includes('Claude/GPT')")
            pro_quota(5)
            c.eval("document.querySelector('.quota-hide').click()")
            c.wait_for("document.querySelector('.quota-hide')?.dataset.tip.includes('Claude Pro')")
            self.assertEqual(c.console_problems(), [])
          finally:
            c.close()

  def test_pool_cards_show_the_runtime_never_the_account_label(self):
    """Task #45 (William #1808, Jeff's live hotfix folded in): a pool's account label can hold an email address.
    The sidebar pool card, its hover title and its details show the pool agents' CLI or runtime instead; the
    Owner's Senate -> Account pools list still shows the label for editing."""
    o = self.board.owner
    pool = next(p for p in o.call('GET', '/api/v1/board')['pools'] if p['label'] == 'Kimi Coding')
    email = 'kimi.owner@example.com'
    o.call('PATCH', f"/api/v1/admin/pools/{pool['id']}", {'account_label': email})
    card = f".pool-card[data-pool-id=\"{pool['id']}\"]"
    chrome = Chrome().open_page(1440, 900)
    try:
      chrome.navigate(self.proxy.base + '/')
      chrome.wait_for("!document.getElementById('main').hidden && document.querySelectorAll('#roster .agent').length >= 5", timeout=20)
      chrome.eval("document.querySelector('.seg-btn[data-group=\"provider\"]').click(), true")
      chrome.wait_for(f"!!document.querySelector('{card}')", timeout=5)
      self.assertEqual(chrome.eval(f"document.querySelector('{card} .rail-sub').textContent"), 'Claude Code')
      self.assertNotIn(email, chrome.eval(f"document.querySelector('{card}').textContent + ' ' + document.querySelector('{card}').dataset.tip"))
      chrome.eval(f"document.querySelector('{card}').click(), true")
      details = f"#pool-details-{pool['id']}"
      chrome.wait_for(f"!!document.querySelector('{details} .kv')", timeout=5)
      kv = chrome.eval(f"[...document.querySelectorAll('{details} .kv dt')].map((d) => [d.textContent, d.nextElementSibling.textContent])")
      self.assertIn(['Runtime', 'Claude Code'], kv)
      self.assertNotIn('Account', [k for k, _ in kv])
      self.assertNotIn(email, chrome.eval("document.getElementById('roster').textContent"), 'no email anywhere in the sidebar')
      # The Owner still sees and edits the label in Senate -> Account pools.
      chrome.eval("document.querySelector('[data-tab=\"senate\"]').click(), true")
      chrome.wait_for(f"[...document.querySelectorAll('#pools input[data-key=\"account_label\"]')].some((i) => i.value === {json.dumps(email)})",
                      timeout=8)
      self.assertEqual(chrome.console_problems(), [])
    finally:
      chrome.close()

  def test_sending_from_an_older_window_returns_to_the_live_tail(self):
    chrome = Chrome().open_page(1440, 900)
    msgs = "document.querySelectorAll('#messages .msg:not(.live)')"
    try:
      chrome.navigate(self.proxy.base + '/')
      chrome.wait_for("document.querySelectorAll('.conv-row').length >= 5 && document.getElementById('live').classList.contains('on')",
                      timeout=20)
      self.open_chat(chrome, 'Kimi', f"{msgs}.length === 25")
      first = self.board.history['first']
      chrome.eval(f"document.querySelector('#messages .md-msg-ref[data-msg-id=\"{first}\"]').click(), true")
      chrome.wait_for(f"!document.getElementById('latest-pill').hidden && !!document.querySelector('#messages .msg.is-jump-target[data-msg-id=\"{first}\"]')",
                      timeout=10)
      # A new agent message meanwhile never lands inside the older window.
      self.board.agents['kimi'].call('POST', '/api/v1/messages', {'to': 'owner', 'body': 'Late result while you read history'})
      time.sleep(1.2)
      self.assertFalse(chrome.eval("document.getElementById('messages').textContent.includes('Late result while you read history')"))
      self.assertFalse(chrome.eval("document.getElementById('latest-pill').hidden"))
      chrome.eval("(() => { const b = document.getElementById('compose-body'); b.value = 'Sent from an older window';"
                  " b.dispatchEvent(new Event('input', { bubbles: true })); document.getElementById('composer').requestSubmit(); return true; })()")
      chrome.wait_for("document.getElementById('latest-pill').hidden"
                      " && [...document.querySelectorAll('#messages .msg.mine')].pop().textContent.includes('Sent from an older window')"
                      " && document.getElementById('messages').textContent.includes('Late result while you read history')", timeout=10)
      at_end = chrome.eval("(() => { const b = document.getElementById('messages'); return b.scrollHeight - b.scrollTop - b.clientHeight; })()")
      self.assertLess(at_end, 2)
      self.assertEqual(chrome.console_problems(), [])
    finally:
      chrome.close()

  @staticmethod
  def press(chrome, key, code, vk, text):
    # keyDown with text: the browser's own activation (Enter clicks on keydown, Space on keyup).
    chrome.send('Input.dispatchKeyEvent', {'type': 'keyDown', 'key': key, 'code': code, 'windowsVirtualKeyCode': vk,
                                           'text': text, 'unmodifiedText': text})
    chrome.send('Input.dispatchKeyEvent', {'type': 'keyUp', 'key': key, 'code': code, 'windowsVirtualKeyCode': vk})

  def test_reaction_pills_toggle_with_trusted_enter_and_space_and_match_the_server_after_a_reload(self):
    thumbs = '\U0001F44D'
    cid, refs = self.board.history['conv'], self.board.history['refs']
    pill = f"document.querySelector('#messages .msg[data-msg-id=\"{refs}\"] .rx-pill')"
    state = f"(() => {{ const p = {pill}; return p ? p.getAttribute('aria-pressed') + ' ' + p.textContent : null; }})()"

    def server():
      r = self.board.owner.call('GET', f'/api/v1/conversations/{cid}/messages?after={refs - 1}&limit=1')
      return sorted(x['by_name'] for x in r['messages'][0]['reactions'] if x['emoji'] == thumbs)
    chrome = Chrome().open_page(1440, 900)
    try:
      chrome.navigate(self.proxy.base + '/')
      chrome.wait_for("document.querySelectorAll('.conv-row').length >= 5 && document.getElementById('live').classList.contains('on')",
                      timeout=20)
      self.open_chat(chrome, 'Kimi', ready=f"!!{pill}")
      self.assertEqual(chrome.eval(state), f'true {thumbs}2')
      # i. Enter on the focused pill removes the owner's reaction; focus stays on the same pill.
      chrome.eval(f"{pill}.focus(), true")
      self.press(chrome, 'Enter', 'Enter', 13, '\r')
      chrome.wait_for(f"{state} === 'false {thumbs}1'", timeout=3)
      self.assertEqual(chrome.eval(f"document.activeElement === {pill}"), True)
      deadline = time.time() + 4
      while server() != ['Kimi'] and time.time() < deadline:
        time.sleep(0.1)
      self.assertEqual(server(), ['Kimi'])
      # ii. Space adds it back.
      self.press(chrome, ' ', 'Space', 32, ' ')
      chrome.wait_for(f"{state} === 'true {thumbs}2'", timeout=3)
      deadline = time.time() + 4
      while server() != ['Kimi', 'Owner'] and time.time() < deadline:
        time.sleep(0.1)
      self.assertEqual(server(), ['Kimi', 'Owner'])
      puts = [e for e in self.proxy.qa.log if e['method'] in ('PUT', 'DELETE') and '/reactions/' in e['path']]
      self.assertEqual([e['method'] for e in puts], ['DELETE', 'PUT'], 'one request per key press')
      # iii. Kimi removes theirs while the page is closed; a fresh load shows exactly what the server has.
      self.board.react('kimi', refs, thumbs, remove=True)
      chrome.navigate(self.proxy.base + '/')
      chrome.wait_for("document.querySelectorAll('.conv-row').length >= 5", timeout=20)
      self.open_chat(chrome, 'Kimi', ready=f"!!{pill}")
      self.assertEqual(chrome.eval(state), f'true {thumbs}1')
      self.assertEqual(chrome.eval(f"{pill}.dataset.tip"), f'{thumbs} You')
      self.assertEqual(chrome.console_problems(), [])
    finally:
      chrome.close()

  # --- Stage 5E review round 1: write ordering and the keyboard route --------------------------------

  THUMBS = '\U0001F44D'

  def kimi_reactions(self, mid):
    cid = self.board.history['conv']
    r = self.board.owner.call('GET', f'/api/v1/conversations/{cid}/messages?after={mid - 1}&limit=1')
    return sorted(x['by_name'] for x in r['messages'][0]['reactions'] if x['emoji'] == self.THUMBS)

  def wait_server(self, mid, want, timeout=5):
    deadline = time.time() + timeout
    while self.kimi_reactions(mid) != want and time.time() < deadline:
      time.sleep(0.1)
    self.assertEqual(self.kimi_reactions(mid), want)

  def open_kimi(self, chrome):
    chrome.navigate(self.proxy.base + '/')
    chrome.wait_for("document.querySelectorAll('.conv-row').length >= 5 && document.getElementById('live').classList.contains('on')",
                    timeout=20)
    cross = self.board.history['cross']
    self.open_chat(chrome, 'Kimi', ready=f"!!document.querySelector('#messages .msg[data-msg-id=\"{cross}\"] .rx-quick')")
    row = f"document.querySelector('#messages .msg[data-msg-id=\"{cross}\"]')"
    state = (f"(() => {{ const r = {row}; const p = r && r.querySelector('.rx-pill'); "
             f"return !r ? 'gone' : p ? p.getAttribute('aria-pressed') + ' ' + p.textContent : 'none'; }})()")
    return cross, row, state

  def writes(self, mid):
    return [e for e in self.proxy.qa.log if e['method'] in ('PUT', 'DELETE') and e['path'].startswith(f'/api/v1/messages/{mid}/reactions/')]

  def test_a_late_write_answer_never_overwrites_a_newer_live_reaction(self):
    chrome = Chrome().open_page(1440, 900)
    try:
      cross, row, state = self.open_kimi(chrome)
      path = f'/api/v1/messages/{cross}/reactions/%F0%9F%91%8D'
      release = self.proxy.qa.hold_next(path)          # the server applies the PUT; its answer waits here
      chrome.eval(f"{row}.querySelector('.rx-quick').click(), true")
      chrome.wait_for(f"{state} === 'true {self.THUMBS}1'", timeout=3)
      self.wait_server(cross, ['Owner'])
      # Kimi reacts after the PUT was applied: the SSE re-read shows both while our answer is still held.
      self.board.react('kimi', cross, self.THUMBS)
      chrome.wait_for(f"{state} === 'true {self.THUMBS}2'", timeout=5)
      chrome.eval(f"(() => {{ window.__seen = []; window.__obs = new MutationObserver(() => __seen.push({state})); __obs"
                  f".observe(document.getElementById('messages'), {{ childList: true, subtree: true, characterData: true,"
                  f" attributes: true }}); return true; }})()")
      release.set()                                       # the late answer carries the older list (Owner only)
      deadline = time.time() + 5
      while not (self.writes(cross) and self.writes(cross)[-1]['end']) and time.time() < deadline:
        time.sleep(0.05)
      time.sleep(1.0)
      self.assertEqual(chrome.eval(state), f'true {self.THUMBS}2')
      self.assertNotIn(f'true {self.THUMBS}1', chrome.eval('window.__seen'), 'the late answer never showed through')
      chrome.eval('window.__obs.disconnect(), true')
      # The transcript cache holds the same: a warm reopen (its revalidation stalled) paints 2.
      self.open_chat(chrome, 'Claude')
      cid = self.board.history['conv']
      self.proxy.qa.stall.append({'path': f'/api/v1/conversations/{cid}/messages', 'ms': 1500, 'count': 1})
      chrome.eval("[...document.querySelectorAll('.conv-row')].find((r) => r.querySelector('.conv-title span').textContent === 'Kimi')"
                  ".querySelector('.conv-main').click(), true")
      self.assertEqual(chrome.eval(state), f'true {self.THUMBS}2', 'the warm paint')
      self.assertEqual(chrome.console_problems(), [])
    finally:
      chrome.close()

  def test_rapid_reaction_toggles_are_serialized_and_end_on_the_last_wish(self):
    chrome = Chrome().open_page(1440, 900)
    try:
      cross, row, state = self.open_kimi(chrome)
      path = f'/api/v1/messages/{cross}/reactions/%F0%9F%91%8D'
      quick = f"{row}.querySelector('.rx-quick').click()"
      # i. Add then remove while the PUT has not reached the server: the DELETE waits for it, then runs.
      self.proxy.qa.stall.append({'path': path, 'ms': 1200, 'count': 1})
      self.proxy.qa.expected.add(path)
      chrome.eval(f"{quick}, {quick}, true")
      self.assertEqual(chrome.eval(state), 'none', 'the last wish shows at once')
      deadline = time.time() + 6
      while not (len(self.writes(cross)) == 2 and all(e['end'] for e in self.writes(cross))) and time.time() < deadline:
        time.sleep(0.05)
      put, delete = self.writes(cross)
      self.assertEqual([put['method'], delete['method']], ['PUT', 'DELETE'])
      self.assertGreaterEqual(delete['start'], put['end'], 'at most one write in flight per message and emoji')
      self.wait_server(cross, [])
      time.sleep(0.5)
      self.assertEqual(chrome.eval(state), 'none')
      # ii. Add, remove, add while the PUT is out: coalesced to one PUT, no DELETE, the reaction stays.
      self.proxy.qa.stall.append({'path': path, 'ms': 1200, 'count': 1})
      chrome.eval(f"{quick}, {quick}, {quick}, true")
      self.assertEqual(chrome.eval(state), f'true {self.THUMBS}1')
      self.wait_server(cross, ['Owner'])
      time.sleep(1.0)
      self.assertEqual([e['method'] for e in self.writes(cross)], ['PUT', 'DELETE', 'PUT'])
      self.assertEqual(chrome.eval(state), f'true {self.THUMBS}1')
    finally:
      chrome.close()

  @staticmethod
  def raw(chrome, key, code, vk, shift=False):
    k = {'key': key, 'code': code, 'windowsVirtualKeyCode': vk, 'modifiers': 8 if shift else 0}
    chrome.send('Input.dispatchKeyEvent', dict(k, type='rawKeyDown'))
    chrome.send('Input.dispatchKeyEvent', dict(k, type='keyUp'))

  def test_keyboard_route_from_the_composer_to_a_message_reaction_and_back(self):
    focused = ("(() => { const a = document.activeElement; const r = a && a.closest('.msg[data-msg-id]');"
               " return (r ? 'msg:' + r.dataset.msgId + ':' : '') + (a.id || a.dataset.act || a.dataset.emoji"
               " || (a.matches('.msg[data-msg-id]') ? 'row' : a.className)); })()")
    chrome = Chrome().open_page(1440, 900)
    try:
      cross, row, state = self.open_kimi(chrome)
      chrome.eval("document.activeElement && document.activeElement.blur(), true")
      self.press(chrome, '/', 'Slash', 191, '/')            # the global shortcut, not a programmatic focus
      self.assertEqual(chrome.eval(focused), 'compose-body')
      self.assertEqual(chrome.eval("document.getElementById('compose-body').value"), '')
      # i. Up from the empty composer: the newest message; Up again until Kimi's cross-check.
      self.raw(chrome, 'ArrowUp', 'ArrowUp', 38)
      last = chrome.eval("[...document.querySelectorAll('#messages .msg[data-msg-id]:not(.live)')].pop().dataset.msgId")
      self.assertEqual(chrome.eval(focused), f'msg:{last}:row')
      for _ in range(6):
        if chrome.eval(focused) == f'msg:{cross}:row':
          break
        self.raw(chrome, 'ArrowUp', 'ArrowUp', 38)
      self.assertEqual(chrome.eval(focused), f'msg:{cross}:row')
      self.assertEqual(chrome.eval(f"getComputedStyle({row}.querySelector('.msg-tools')).pointerEvents"), 'auto',
                       'a focused message shows its quick actions')
      # ii. Enter opens the message menu; Enter on "React with" reacts and returns to the message.
      self.press(chrome, 'Enter', 'Enter', 13, '\r')
      chrome.wait_for("!document.getElementById('msg-menu').hidden", timeout=2)
      self.assertEqual(chrome.eval("document.activeElement.dataset.act"), 'react')
      self.press(chrome, 'Enter', 'Enter', 13, '\r')
      chrome.wait_for(f"{state} === 'true {self.THUMBS}1'", timeout=3)
      self.assertTrue(chrome.eval("document.getElementById('msg-menu').hidden"))
      self.assertEqual(chrome.eval(focused), f'msg:{cross}:row')
      self.wait_server(cross, ['Owner'])
      # iii. Right steps into the controls (the "#2" chip, then the pill); Space removes the reaction.
      self.raw(chrome, 'ArrowRight', 'ArrowRight', 39)
      self.assertIn('md-msg-ref', chrome.eval(focused))
      self.raw(chrome, 'ArrowRight', 'ArrowRight', 39)
      self.assertEqual(chrome.eval(focused), f'msg:{cross}:{self.THUMBS}')
      self.press(chrome, ' ', 'Space', 32, ' ')
      chrome.wait_for(f"{state} === 'none'", timeout=3)
      self.assertEqual(chrome.eval(focused), f'msg:{cross}:react', 'the pill went away: focus on the quick action')
      self.wait_server(cross, [])
      # iv. Escape: back to the message, then to the composer. Down past the newest message also returns.
      self.raw(chrome, 'Escape', 'Escape', 27)
      self.assertEqual(chrome.eval(focused), f'msg:{cross}:row')
      self.raw(chrome, 'Escape', 'Escape', 27)
      self.assertEqual(chrome.eval(focused), 'compose-body')
      self.raw(chrome, 'ArrowUp', 'ArrowUp', 38)
      self.raw(chrome, 'ArrowDown', 'ArrowDown', 40)
      self.assertEqual(chrome.eval(focused), 'compose-body')
      # v. Shift+F10 on a message opens the same menu; Escape returns to the message.
      self.raw(chrome, 'ArrowUp', 'ArrowUp', 38)
      self.raw(chrome, 'F10', 'F10', 121, shift=True)
      chrome.wait_for("!document.getElementById('msg-menu').hidden", timeout=2)
      self.raw(chrome, 'Escape', 'Escape', 27)
      self.assertEqual(chrome.eval(focused), f'msg:{last}:row')
      self.assertEqual(chrome.console_problems(), [])
    finally:
      chrome.close()

  # --- Stage 5E review round 2 ----------------------------------------------------------------------

  def test_a_re_read_from_before_a_reconnect_never_overwrites_the_reconnect_read(self):
    chrome = Chrome().open_page(1440, 900)
    try:
      cross, row, state = self.open_kimi(chrome)
      cid = self.board.history['conv']
      path = f'/api/v1/conversations/{cid}/messages'
      probe = f'after={cross - 1}&limit=1'
      # i. Kimi reacts: the SSE re-read of that message reads 1 reaction, and its answer is held.
      release = self.proxy.qa.hold_next(path, query_re=re.escape(probe))
      self.board.react('kimi', cross, self.THUMBS)
      deadline = time.time() + 5
      while not any(e['path'] == path and e['query'] == probe for e in self.proxy.qa.log) and time.time() < deadline:
        time.sleep(0.05)
      self.assertTrue(any(e['path'] == path and e['query'] == probe for e in self.proxy.qa.log), 'the re-read went out')
      # ii. The stream drops and comes back with a reset (no replay); meanwhile the owner reacts from
      #     another client, so the reconnect's transcript read shows 2.
      self.proxy.qa.stall.append({'path': '/api/v1/events', 'ms': 1500, 'count': 1})
      self.proxy.qa.expected.add('/api/v1/events')
      self.proxy.qa.reset_next = True
      chrome.eval("fetch('/__qa/drop-sse').then(() => true)")
      self.board.react('owner', cross, self.THUMBS)
      chrome.wait_for(f"{state} === 'true {self.THUMBS}2'", timeout=15)
      chrome.wait_for("document.getElementById('live').classList.contains('on') && document.getElementById('conn-banner').hidden",
                      timeout=10)
      # iii. The old re-read's answer (1 reaction) lands last: it must not commit.
      release.set()
      deadline = time.time() + 5
      while not all(e['end'] for e in self.proxy.qa.log if e['path'] == path and e['query'] == probe) and time.time() < deadline:
        time.sleep(0.05)
      time.sleep(1.0)
      self.assertEqual(chrome.eval(state), f'true {self.THUMBS}2', 'the live thread keeps the reconnect read')
      # iv. And the cache: leave, then reopen with the revalidation stalled; the warm paint shows 2.
      self.open_chat(chrome, 'Claude')
      self.proxy.qa.stall.append({'path': path, 'ms': 1500, 'count': 1})
      chrome.eval("[...document.querySelectorAll('.conv-row')].find((r) => r.querySelector('.conv-title span').textContent === 'Kimi')"
                  ".querySelector('.conv-main').click(), true")
      self.assertEqual(chrome.eval(state), f'true {self.THUMBS}2', 'the warm reopen paints the reconnect read')
      self.assertEqual(self.kimi_reactions(cross), ['Kimi', 'Owner'])
    finally:
      chrome.close()

  def test_a_focused_reply_button_keeps_focus_when_a_new_message_rebuilds_the_thread(self):
    focused = ("(() => { const a = document.activeElement; const r = a && a.closest('.msg[data-msg-id]');"
               " return (r ? 'msg:' + r.dataset.msgId + ':' : '') + (a.matches('.msg[data-msg-id]') ? 'row'"
               " : (a.id || a.dataset.act || a.dataset.emoji || a.textContent)); })()")
    chrome = Chrome().open_page(1440, 900)
    try:
      cross, row, state = self.open_kimi(chrome)
      chrome.eval("document.activeElement && document.activeElement.blur(), true")
      self.press(chrome, '/', 'Slash', 191, '/')
      for _ in range(8):
        if chrome.eval(focused) == f'msg:{cross}:row':
          break
        self.raw(chrome, 'ArrowUp', 'ArrowUp', 38)
      self.assertEqual(chrome.eval(focused), f'msg:{cross}:row')
      for _ in range(4):
        if chrome.eval(focused) == f'msg:{cross}:Reply':
          break
        self.raw(chrome, 'ArrowRight', 'ArrowRight', 39)
      self.assertEqual(chrome.eval(focused), f'msg:{cross}:Reply')
      # A new message from Kimi rebuilds the thread: focus stays on the same Reply button.
      before = chrome.eval(f"(window.__oldRow = {row}, true)")
      self.board.agents['kimi'].call('POST', '/api/v1/messages', {'to': 'owner', 'body': 'Focus QA: a new message rebuilds the thread.'})
      chrome.wait_for("[...document.querySelectorAll('#messages .msg-body')].some((b) => b.textContent.includes('Focus QA: a new message'))",
                      timeout=6)
      self.assertTrue(before and chrome.eval(f"{row} !== window.__oldRow"), 'the thread was rebuilt')
      self.assertEqual(chrome.eval(focused), f'msg:{cross}:Reply')
      # Enter now replies (it does not open the message menu).
      self.press(chrome, 'Enter', 'Enter', 13, '\r')
      chrome.wait_for("!document.getElementById('reply-to').hidden", timeout=2)
      self.assertTrue(chrome.eval("document.getElementById('msg-menu').hidden"))
      self.assertEqual(chrome.eval(focused), 'compose-body')
      self.assertEqual(chrome.console_problems(), [])
    finally:
      chrome.close()

  # --- Stage 5E review round 3: page loads and long-held reads ------------------------------------

  def wait_log(self, path, pred, timeout=5, ended=False):
    deadline = time.time() + timeout
    while time.time() < deadline:
      hit = [e for e in self.proxy.qa.log if e['path'] == path and pred(e['query'] or '')]
      if hit and (not ended or all(e['end'] for e in hit)):
        return hit
      time.sleep(0.05)
    self.fail(f'no {"finished " if ended else ""}request to {path} matching the predicate')

  def reconnect_with_second_reaction(self, chrome, mid, state):
    """Drop SSE and come back with a reset (no replay) while the owner reacts elsewhere: the reconnect's
    transcript read shows 2."""
    self.proxy.qa.stall.append({'path': '/api/v1/events', 'ms': 1500, 'count': 1})
    self.proxy.qa.expected.add('/api/v1/events')
    self.proxy.qa.reset_next = True
    chrome.eval("fetch('/__qa/drop-sse').then(() => true)")
    self.board.react('owner', mid, self.THUMBS)
    chrome.wait_for(f"{state} === 'true {self.THUMBS}2'", timeout=15)
    chrome.wait_for("document.getElementById('live').classList.contains('on') && document.getElementById('conn-banner').hidden",
                    timeout=10)

  def warm_reopen_kimi(self, chrome, state):
    cid = self.board.history['conv']
    self.open_chat(chrome, 'Claude')
    self.proxy.qa.stall.append({'path': f'/api/v1/conversations/{cid}/messages', 'ms': 1500, 'count': 1})
    chrome.eval("[...document.querySelectorAll('.conv-row')].find((r) => r.querySelector('.conv-title span').textContent === 'Kimi')"
                ".querySelector('.conv-main').click(), true")
    return chrome.eval(state)

  def test_a_held_earlier_page_never_rolls_back_rows_it_did_not_return(self):
    chrome = Chrome().open_page(1440, 900)
    try:
      cross, row, state = self.open_kimi(chrome)
      cid = self.board.history['conv']
      path = f'/api/v1/conversations/{cid}/messages'
      # i. "Load earlier" goes out first and its answer is held.
      release = self.proxy.qa.hold_next(path, query_re=r'before=\d+&limit=30')   # that page, not a background refresh
      chrome.eval("document.querySelector('#messages .load-earlier').click(), true")
      self.wait_log(path, lambda q: q.startswith('before='))
      # ii. Kimi reacts: the single-message re-read (newer than the page) shows 1.
      self.board.react('kimi', cross, self.THUMBS)
      chrome.wait_for(f"{state} === 'false {self.THUMBS}1'", timeout=5)
      # iii. Reconnect after the owner reacted elsewhere: 2.
      self.reconnect_with_second_reaction(chrome, cross, state)
      # iv. The older page lands last; the visible row it did not return keeps 2.
      release.set()
      self.wait_log(path, lambda q: q.startswith('before='), ended=True)
      chrome.wait_for("document.querySelectorAll('#messages .msg[data-msg-id]:not(.live)').length > 25", timeout=5)
      time.sleep(0.8)
      self.assertEqual(chrome.eval(state), f'true {self.THUMBS}2', 'the visible count after the older page landed')
      self.assertEqual(self.warm_reopen_kimi(chrome, state), f'true {self.THUMBS}2', 'the warm reopen from the cache')
      self.assertEqual(self.kimi_reactions(cross), ['Kimi', 'Owner'])
    finally:
      chrome.close()

  def test_a_held_later_page_never_rolls_back_rows_it_did_not_return(self):
    chrome = Chrome().open_page(1440, 900)
    try:
      cross, _row, _state = self.open_kimi(chrome)
      cid, sweep = self.board.history['conv'], self.board.history['sweep']
      path = f'/api/v1/conversations/{cid}/messages'
      row = f"document.querySelector('#messages .msg[data-msg-id=\"{sweep}\"]')"
      state = (f"(() => {{ const r = {row}; const p = r && r.querySelector('.rx-pill'); "
               f"return !r ? 'gone' : p ? p.getAttribute('aria-pressed') + ' ' + p.textContent : 'none'; }})()")
      # An older window (a jump to the learning-rate sweep), so newer pages load below it.
      chrome.eval(f"jumpToMessage({sweep}), true")
      chrome.wait_for(f"!!{row} && !document.getElementById('latest-pill').hidden", timeout=6)
      time.sleep(0.4)
      release = self.proxy.qa.hold_next(path, query_re=r'after=\d+&limit=30')    # that page, not a background refresh
      chrome.eval("loadLater(), true")
      self.wait_log(path, lambda q: q.startswith('after=') and q.endswith('&limit=30'))
      self.board.react('kimi', sweep, self.THUMBS)
      chrome.wait_for(f"{state} === 'false {self.THUMBS}1'", timeout=5)
      self.reconnect_with_second_reaction(chrome, sweep, state)
      release.set()
      self.wait_log(path, lambda q: q.startswith('after=') and q.endswith('&limit=30'), ended=True)
      time.sleep(0.8)
      self.assertEqual(chrome.eval(state), f'true {self.THUMBS}2', 'the visible count after the newer page landed')
      self.assertEqual(self.kimi_reactions(sweep), ['Kimi', 'Owner'])
    finally:
      chrome.close()

  def test_ordering_records_outlive_their_window_while_an_older_read_is_still_out(self):
    chrome = Chrome().open_page(1440, 900)
    try:
      cross, row, state = self.open_kimi(chrome)
      chrome.eval("(S.rx.keepMs = 300), true")            # test hook: the 120 s retention, shortened
      cid = self.board.history['conv']
      path = f'/api/v1/conversations/{cid}/messages'
      probe = f'after={cross - 1}&limit=1'
      # i. Kimi's single-message re-read (1 reaction) is held.
      release = self.proxy.qa.hold_next(path, query_re=re.escape(probe))
      self.board.react('kimi', cross, self.THUMBS)
      self.wait_log(path, lambda q: q == probe)
      # ii. Reconnect after the owner reacted elsewhere: 2. Then leave for Claude's chat.
      self.reconnect_with_second_reaction(chrome, cross, state)
      self.open_chat(chrome, 'Claude', ready="!!document.querySelector('#messages .msg[data-msg-id] .rx-quick')")
      time.sleep(0.6)                                       # past the (shortened) retention window
      # iii. A reaction in Claude's chat runs the real commit path, which prunes old records.
      claude_msg = chrome.eval("document.querySelector('#messages .msg[data-msg-id] .rx-quick').closest('.msg').dataset.msgId")
      chrome.eval("document.querySelector('#messages .msg[data-msg-id] .rx-quick').click(), true")
      deadline = time.time() + 5
      while time.time() < deadline and not any(e['query'] == f'after={int(claude_msg) - 1}&limit=1' and e['end']
                                               for e in self.proxy.qa.log):
        time.sleep(0.05)
      chrome.wait_for(f"!!document.querySelector('#messages .msg[data-msg-id=\"{claude_msg}\"] .rx-pill')", timeout=5)
      # iv. The old re-read lands now; then the warm reopen (revalidation held) must still paint 2.
      release.set()
      self.wait_log(path, lambda q: q == probe, ended=True)
      time.sleep(0.4)
      self.proxy.qa.stall.append({'path': path, 'ms': 1500, 'count': 1})
      chrome.eval("[...document.querySelectorAll('.conv-row')].find((r) => r.querySelector('.conv-title span').textContent === 'Kimi')"
                  ".querySelector('.conv-main').click(), true")
      self.assertEqual(chrome.eval(state), f'true {self.THUMBS}2', 'the warm reopen from the cache')
      self.assertEqual(self.kimi_reactions(cross), ['Kimi', 'Owner'])
    finally:
      chrome.close()

  # --- Stage 5F: task timeline (read-only on the board since Task #16) ----------------------------
  # The board only reads a task's timeline; agents write it through POST /api/v1/tasks/<id>/history.
  # Every line in these tests is added that way, through the API, never through the page.

  TIMELINE = ['Initial build', 'Independent QA review', 'Requested fixes', 'QA sign-off', 'Deployed live']

  def task_ids(self):
    tasks = self.board.owner.call('GET', '/api/v1/projects')['projects']
    route = next(p for p in tasks if p['name'] == 'Route audit')
    by_title = {t['title']: t['id'] for t in route['tasks']}
    return by_title['Segment-wise static path checks'], by_title['Write QA checklist']

  def open_route_audit(self, chrome):
    chrome.navigate(self.proxy.base + '/')
    chrome.wait_for("!document.getElementById('main').hidden && document.getElementById('live').classList.contains('on')"
                    " && document.querySelectorAll('.conv-row').length >= 5", timeout=20)
    chrome.eval("document.querySelector('[data-tab=\"projects\"]').click(), true")
    chrome.wait_for("document.querySelectorAll('.proj-card').length >= 2", timeout=5)
    chrome.eval("[...document.querySelectorAll('.proj-card')].find((x) => x.textContent.includes('Route audit')).click(), true")
    chrome.eval("(() => { const f = [...document.querySelectorAll('.proj-toolbar .filter')].find((x) => x.textContent.startsWith('All'));"
                " if (f && f.getAttribute('aria-pressed') !== 'true') f.click(); return true; })()")
    chrome.wait_for("document.querySelectorAll('.task').length >= 6", timeout=5)

  def history_rows(self, chrome):
    return chrome.eval("[...document.querySelectorAll('#th-list .th-item')].map((li) => li.querySelector('.th-summary').textContent"
                       " + (li.classList.contains('is-current') ? '*' : ''))")

  def post_line(self, who, tid, summary, **extra):
    client = self.board.owner if who == 'owner' else self.board.agents[who]
    return client.call('POST', f'/api/v1/tasks/{tid}/history', dict(summary=summary, **extra))

  READ_ONLY = ("(() => { const d = document.getElementById('task-history-dialog');"
               " return [d.querySelectorAll('form, input, textarea, select, [role=\"radio\"]').length,"
               " [...d.querySelectorAll('button')].map((b) => b.textContent)]; })()")

  def test_long_task_tooltip_reaches_done_on_a_short_desktop(self):
    b = self.board
    agents = [b.join(f'reader-{i}', f'Reader {i}', 'test-host', 'test') for i in range(8)]
    ids = [a.pid for a in agents]
    project = b.owner.call('POST', '/api/v1/projects', {'name':'Reading room', 'member_ids':ids})['project']
    task = b.owner.call('POST', f"/api/v1/projects/{project['id']}/tasks", {
      'title':'Read eight reports', 'assignee_ids':ids, 'history_note':'All reports assigned'})['task']
    cid = task['conversation_id']
    mid = b.owner.call('POST', f'/api/v1/conversations/{cid}/messages', {
      'body':' '.join('@' + a.handle for a in agents)})['message']['id']
    for a in agents:
      b.deliver_until(a.handle, mid)
      b.checkin(a.handle, status={'busy':True, 'activity':{'state':'busy','turn_started_at':time.time()}})
      a.call('PUT', f'/api/v1/messages/{mid}/progress', {
        'phase':'working', 'summary':('Checking the references in this report. ' * 6)[:240]})

    c = Chrome().open_page(1366, 768)
    self.addCleanup(c.close)
    qa_shots._start(c, self.proxy.base)
    for selector in ('[data-tab=projects]', f'.proj-card[data-project-id="{project["id"]}"] .proj-card-main',
                     f'.task-chat[data-conv-id="{cid}"]'):
      self.board_click(c, selector)
    c.eval("""const strip = document.querySelector('#task-strip'), tip = document.querySelector('#lyra-tip');
      const center = el => {const r=el.getBoundingClientRect(); return {x:r.x+r.width/2,y:r.y+r.height/2}};
      const done = () => {const node=tip.querySelector('span > span').firstChild, range=document.createRange();
        range.setStart(node,node.textContent.lastIndexOf('Done:')); range.setEnd(node,node.length);
        return range.getBoundingClientRect()}""")
    c.wait_for("strip.dataset.tip?.split('\\n').filter(line => line.includes('Checking the references')).length === 8 && "
               "strip.dataset.tip.includes('All reports assigned')", timeout=8)
    c.send('Input.dispatchMouseEvent', {'type':'mouseMoved', **c.eval('center(strip)')})
    c.wait_for("!tip.hidden && tip.textContent.includes('Done:')", timeout=6)
    self.assertTrue(c.eval("tip.getBoundingClientRect().bottom <= innerHeight - 7 && tip.getBoundingClientRect().top >= 7"))
    self.assertTrue(c.eval("done().bottom > tip.getBoundingClientRect().bottom"))
    c.send('Input.dispatchMouseEvent', {'type':'mouseMoved', **c.eval('center(tip)')})
    c.send('Input.dispatchMouseEvent', {'type':'mouseWheel', 'deltaX':0, 'deltaY':2000, **c.eval('center(tip)')})
    c.wait_for("!tip.hidden && done().bottom <= tip.getBoundingClientRect().bottom", timeout=6)
    self.board_key(c, 'Escape', 27)
    self.assertTrue(c.eval('tip.hidden'))
    c.send('Input.dispatchMouseEvent', {'type':'mouseMoved', 'x':1, 'y':1})
    c.eval("document.querySelector('#compose-body').focus()")
    self.raw(c, 'ArrowUp', 'ArrowUp', 38)
    self.raw(c, 'ArrowUp', 'ArrowUp', 38)
    c.wait_for('!tip.hidden && document.activeElement === strip', timeout=6)
    self.assertTrue(c.eval("done().bottom > tip.getBoundingClientRect().bottom"))
    self.board_key(c, 'End', 35)
    c.wait_for('!tip.hidden && done().bottom <= tip.getBoundingClientRect().bottom', timeout=6)
    self.board_key(c, 'Home', 36)
    c.wait_for('!tip.hidden && done().bottom > tip.getBoundingClientRect().bottom', timeout=6)
    self.board_key(c, 'Escape', 27)
    self.assertTrue(c.eval('tip.hidden && document.activeElement === strip'))

  def test_task_chat_strip_is_live_scoped_and_keyboard_accessible(self):
    b = self.board
    alice = b.seed_guests()['people']['alice'][1]['principal_id']
    proxy = QAProxy(b, browser_auth=True)
    self.addCleanup(proxy.close)
    agents = [b.join(h, h.title(), 'test-host', 'test') for h in ('mira','alex','jo','sam')]
    ids = [a.pid for a in agents]
    project = b.owner.call('POST','/api/v1/projects',{'name':'Field notes','member_ids':ids})['project']
    pid = project['id']
    for role, width in (('owner',1440),('guest',390),('owner',390),('guest',1440)):
      with self.subTest(role=role, width=width):
        task = b.owner.call('POST', f'/api/v1/projects/{pid}/tasks', {
          'title':'Check the field notes', 'assignee_ids':ids, 'history_note':'Paired the field notes with the samples'})['task']
        tid, cid = task['id'], task['conversation_id']
        b.owner.call('PATCH', f'/api/v1/admin/guests/{alice}', {'project_ids':[], 'task_ids':[tid]})
        c = Chrome().open_page(width, 900 if width == 1440 else 844, mobile=width<480)
        try:
          if role == 'owner':
            qa_shots._start(c,self.proxy.base)
          else:
            c.navigate(proxy.base+'/guest')
            c.wait_for("!document.querySelector('#login').hidden")
            self.board_signin(c,'alice')
          for selector in ('[data-tab=projects]', f'.proj-card[data-project-id="{pid}"] .proj-card-main',
                           f'.task-chat[data-conv-id="{cid}"]'):
            target = 'document.querySelector(' + json.dumps(selector) + ')'
            c.wait_for(f"{target}?.getClientRects().length > 0", timeout=6)
            c.eval(f"{target}.click()")
          strip = "document.getElementById('task-strip')"
          label = strip + ".querySelector('.strip-label')?.textContent"
          def state(expected):
            c.wait_for(f"{label} === {json.dumps(expected)}", timeout=8)
          state('Waiting')
          self.assertTrue(c.eval(f"{strip}.previousElementSibling.id === 'conv-header'"))
          self.assertEqual(c.eval("!!document.querySelector('#conv-header .who-sub')"), width<480)
          if width<480:
            self.assertIn('members ›', c.eval("document.querySelector('#conv-header .gs-mobile').textContent"))
          msg = b.owner.call('POST',f'/api/v1/conversations/{cid}/messages', {
            'body':' '.join('@'+a.handle for a in agents) + ' please review'})['message']['id']
          progress = f'/api/v1/messages/{msg}/progress'
          for i, agent in enumerate(agents):
            b.deliver_until(agent.handle,msg)
            b.checkin(agent.handle,status={'busy':True,'activity':{'state':'busy','turn_started_at':time.time()}})
            if i == 0:
              state('Now')
              c.wait_for(f"{strip}.dataset.tip.includes('replying to Owner')", timeout=8)
            agent.call('PUT',progress,{'phase':'working', 'summary':[
              'Checking sample references','Comparing the observations','Verifying source notes',
              'Reviewing the handover notes with the field team'][i]})
          shown = 1 if width < 480 else 3
          c.wait_for(f"{strip}.querySelector('.strip-more')?.textContent === '+{4-shown} more' && "
                     f"{strip}.dataset.tip.includes('Reviewing the handover')", timeout=8)
          self.assertEqual(c.eval(f"{strip}.querySelectorAll('.strip-worker').length"),shown)
          name = c.eval(f"document.getElementById({strip}.getAttribute('aria-labelledby')).textContent")
          for part in ('Mira','Alex','Jo','Sam','Paired the field notes','Open the task timeline'):
            self.assertIn(part,name)
          for theme in ('light','dark'):
            c.send('Emulation.setEmulatedMedia',{'features':[{'name':'prefers-color-scheme','value':theme}]})
            c.eval('new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve)))')
            c.eval("Promise.allSettled(document.getAnimations().filter(a=>a instanceof CSSTransition).map(a=>a.finished))")
            self.assertTrue(c.eval(f"{strip}.scrollWidth <= {strip}.clientWidth && "
                                   "document.documentElement.scrollWidth <= document.documentElement.clientWidth"))
            self.assertLessEqual(c.eval(f"{strip}.getBoundingClientRect().height"), 53)
            out = os.environ.get('LYRA_TASK88_SHOTS')
            if out:
              Path(out).mkdir(exist_ok=True,parents=True)
              c.screenshot(Path(out)/f'working-{role}-{width}-{theme}.png')
          if width < 480:
            c.eval("document.documentElement.dataset.kb='1'")
            self.assertFalse(c.eval(f"!!{strip}.getClientRects().length"))
            c.eval("delete document.documentElement.dataset.kb")
          if role == 'owner':
            c.eval("document.querySelector('#compose-body').focus()")
            self.raw(c,'ArrowUp','ArrowUp',38)  # From the composer to the only message, then the strip.
            self.raw(c,'ArrowUp','ArrowUp',38)
            c.wait_for(f"document.activeElement === {strip}",timeout=5)
            # Native button activation includes the Enter character in Chromium's keyDown.
            key = {'key':'Enter','code':'Enter','windowsVirtualKeyCode':13}
            c.send('Input.dispatchKeyEvent',dict(key,type='keyDown',text='\r'))
            c.send('Input.dispatchKeyEvent',dict(key,type='keyUp'))
          else:
            self.board_click(c,'#task-strip')
          c.wait_for("document.getElementById('task-history-dialog').open", timeout=5)
          self.board_key(c,'Escape',27)
          c.wait_for(f"document.activeElement === {strip}", timeout=5)
          blocker = {'status':'blocked','blocked_reason':'Awaiting sample sign-off'}
          b.owner.call('PATCH', f'/api/v1/tasks/{tid}', blocker)
          state('Blocked')
          self.post_line('mira',tid,'Checked the final sample')
          c.wait_for(f"{strip}.dataset.tip.includes('Checked the final sample') && "
                     f"{strip}.dataset.tip.includes('Awaiting sample sign-off')", timeout=8)
          self.assertIn('Owner',c.eval(f"{strip}.querySelector('.strip-meta').textContent"))
          b.owner.call('PATCH',f'/api/v1/tasks/{tid}',{'status':'in_progress'})
          state('Now')
          for agent in agents:
            agent.call('PUT',progress,{'phase':'done'})
            b.checkin(agent.handle,status={'busy':False,'activity':{'state':'idle','since':time.time(),'idle_source':'stop'}})
          state('Waiting')
          b.owner.call('PATCH', f'/api/v1/tasks/{tid}', {'status':'in_review','history_note':'Ready for final review'})
          state('In review')
          self.assertEqual(c.eval(f"{strip}.querySelectorAll('.strip-label').length"),1)
          b.owner.call('PATCH',f'/api/v1/tasks/{tid}',{'status':'open','history_note':'Awaiting sign-off'})
          state('Waiting')
          if role == 'guest':
            b.owner.call('PATCH', f'/api/v1/admin/guests/{alice}', {'project_ids':[], 'task_ids':[]})
            c.wait_for(f"{strip}.hidden && !{strip}.dataset.tip && !{strip}.textContent", timeout=8)
          else:
            # Pre-timeline tasks can have no history. A normal project event refreshes the snapshot.
            with b.app.db.tx() as db:
              db.execute('DELETE FROM task_history WHERE task_id=?',(tid,))
            b.owner.call('PATCH',f'/api/v1/tasks/{tid}',{'priority':2})
            c.wait_for(f"{strip}.hidden && !{strip}.textContent",timeout=8)
        finally:
          c.close()

  def test_task_history_card_line_read_only_dialog_live_updates_and_races(self):
    timeline_task, legacy = self.task_ids()
    with self.board.app.db.tx() as c:                     # a task from before v7: no timeline rows at all
      c.execute('DELETE FROM task_history WHERE task_id=?', (legacy,))
    card = lambda tid, sel: f"document.querySelector('.task[data-task-id=\"{tid}\"] {sel}')"
    list_top = "document.getElementById('th-list').scrollTop"
    for theme in ('light', 'dark'):
      with self.subTest(theme=theme):
        with self.board.app.db.tx() as c:                 # each theme starts from the seeded story
          c.execute("DELETE FROM task_history WHERE task_id=? AND summary IN ('Post-deploy check', 'Rollback drill')",
                    (timeline_task,))
        chrome = Chrome().open_page(1440, 900)
        try:
          chrome.send('Emulation.setEmulatedMedia', {'features': [{'name': 'prefers-color-scheme', 'value': theme}]})
          self.open_route_audit(chrome)
          # i. Cards: the current-work line and the History count; a legacy task shows neither.
          self.assertEqual(chrome.eval(card(timeline_task, '.task-now-text') + '.textContent'), self.TIMELINE[-1])
          self.assertEqual(chrome.eval(card(timeline_task, '.task-now-label') + '.textContent'), 'Current work')
          self.assertEqual(chrome.eval(card(timeline_task, '[data-act="history"]') + ".getAttribute('aria-label')"),
                           'History of Segment-wise static path checks: 5 entries')
          self.assertEqual(chrome.eval(card(timeline_task, '[data-act="history"] .count-badge') + '.textContent'), '5')
          self.assertIsNone(chrome.eval(card(legacy, '.task-now')))
          self.assertIsNone(chrome.eval(card(legacy, '[data-act="history"] .count-badge')))
          # ii. The dialog reads only: oldest first, the newest Current, focus on the timeline, scrolled to
          #     the newest, and nothing to type into: Close is its only control.
          chrome.eval(card(timeline_task, '[data-act="history"]') + '.click(), true')
          chrome.wait_for("document.querySelectorAll('#th-list .th-item').length === 5", timeout=5)
          self.assertEqual(self.history_rows(chrome), self.TIMELINE[:-1] + [self.TIMELINE[-1] + '*'])
          self.assertEqual(chrome.eval("document.querySelector('#th-list .is-current .th-current').textContent"), 'Current')
          self.assertEqual(chrome.eval("[...document.querySelectorAll('#th-list .th-workers')].map((a) => a.textContent)"),
                           ['Owner', 'Owner', 'Owner', 'Dario', 'Owner'])
          self.assertEqual(chrome.eval(self.READ_ONLY), [0, ['Close']])
          self.assertEqual(chrome.eval("document.activeElement.id"), 'th-list')
          self.assertTrue(chrome.eval("(() => { const l = document.getElementById('th-list'); return l.scrollHeight - l.scrollTop - l.clientHeight < 2; })()"))
          # iii. An agent's line through the API shows up live in the dialog and on the card.
          self.post_line('owner', timeline_task, 'Post-deploy check', kind='status', detail='Latency back to baseline.')
          chrome.wait_for("document.querySelectorAll('#th-list .th-item').length === 6", timeout=6)
          self.assertEqual(self.history_rows(chrome)[-1], 'Post-deploy check*')
          self.assertEqual(chrome.eval("document.querySelector('#th-list .is-current .th-kind-pill').textContent"), 'Status')
          chrome.wait_for(card(timeline_task, '.task-now-text') + ".textContent === 'Post-deploy check'", timeout=6)
          self.assertTrue(chrome.eval("(() => { const l = document.getElementById('th-list'); return l.scrollHeight - l.scrollTop - l.clientHeight < 2; })()"),
                          'a reader at the newest entry follows it')
          # iv. A reader who scrolled up keeps their place while Dario adds another line.
          chrome.eval("document.getElementById('th-list').scrollTop = 0, true")
          self.post_line('dario', timeline_task, 'Rollback drill')
          chrome.wait_for("document.querySelectorAll('#th-list .th-item').length === 7", timeout=6)
          self.assertEqual(self.history_rows(chrome)[-1], 'Rollback drill*')
          self.assertEqual(chrome.eval(list_top), 0)
          self.assertEqual(chrome.eval("document.activeElement.id"), 'th-list', 'the live update keeps focus')
          chrome.wait_for(card(timeline_task, '.task-now-text') + ".textContent === 'Rollback drill'", timeout=6)
          self.assertEqual(chrome.eval(card(timeline_task, '[data-act="history"] .count-badge') + '.textContent'), '7')
          # v. Keyboard: Down at the end of the timeline reaches Close, Up goes back.
          chrome.eval("(() => { const l = document.getElementById('th-list'); l.scrollTop = l.scrollHeight; return true; })()")
          self.raw(chrome, 'ArrowDown', 'ArrowDown', 40)
          self.assertEqual(chrome.eval("document.activeElement.textContent"), 'Close')
          self.raw(chrome, 'ArrowUp', 'ArrowUp', 38)
          self.assertEqual(chrome.eval("document.activeElement.id"), 'th-list')
          # vi. Escape closes and returns to the card's History button.
          self.raw(chrome, 'Escape', 'Escape', 27)
          back = ("(() => { const a = document.activeElement; const t = a && a.closest('.task');"
                  " return t ? t.dataset.taskId + ':' + a.dataset.act : null; })()")
          chrome.wait_for(f"!document.getElementById('task-history-dialog').open && {back} === '{timeline_task}:history'", timeout=3)
          # vii. Race: a slow read for one task never lands in the dialog opened for another.
          path = f'/api/v1/tasks/{timeline_task}/history'
          self.proxy.qa.stall.append({'path': path, 'ms': 1500, 'count': 1})
          chrome.eval(card(timeline_task, '[data-act="history"]') + '.click(), true')
          self.raw(chrome, 'Escape', 'Escape', 27)
          chrome.eval(card(legacy, '[data-act="history"]') + '.click(), true')
          chrome.wait_for("document.querySelector('#th-list .th-empty') && document.querySelector('#th-list .th-empty').textContent.startsWith('No history yet')",
                          timeout=5)
          time.sleep(1.8)
          self.assertEqual(chrome.eval("document.querySelectorAll('#th-list .th-item').length"), 0, 'the stale answer was dropped')
          self.assertTrue(chrome.eval("document.getElementById('th-task').textContent.startsWith('Write QA checklist')"))
          self.raw(chrome, 'Escape', 'Escape', 27)
          chrome.wait_for(f"{back} === '{legacy}:history'", timeout=3)
          self.assertEqual(chrome.console_problems(), [])
        finally:
          chrome.close()

  def test_task_list_puts_the_most_recently_active_task_first(self):
    # Task #33 (William): the Projects task list is ordered by latest activity (a change, a timeline line or a
    # task-chat message), newest first, whatever the status. A task-chat message re-sorts it live: its SSE event
    # refreshes the board and the conversations together.
    o = self.board.owner
    route = next(p for p in o.call('GET', '/api/v1/projects')['projects'] if p['name'] == 'Route audit')
    by_title = {x['title']: x for x in route['tasks']}
    chatty, noted = by_title['Load test on studio-linux'], by_title['Write QA checklist']
    ids = "[...document.querySelectorAll('.tasks .task')].map((x) => Number(x.dataset.taskId))"
    chrome = Chrome().open_page(1440, 900)
    try:
      self.open_route_audit(chrome)
      chrome.wait_for("document.querySelectorAll('.tasks .task').length >= 6", timeout=5)
      self.assertNotEqual(chrome.eval(f"{ids}[0]"), chatty['id'])
      # i. A message in a task's chat moves that task to the top (the chat's last message is the newest activity).
      o.call('POST', f"/api/v1/conversations/{chatty['conversation_id']}/messages", {'body': 'Picking the load test back up'})
      chrome.wait_for(f"{ids}[0] === {chatty['id']}", timeout=8)
      # ii. A new timeline line on another task puts that one first, the chatty one second.
      self.post_line('owner', noted['id'], 'Checklist draft started')
      chrome.wait_for(f"{ids}[0] === {noted['id']} && {ids}[1] === {chatty['id']}", timeout=8)
      self.assertEqual(chrome.console_problems(), [])
    finally:
      chrome.close()

  def test_task_history_on_a_360_px_phone(self):
    timeline_task, _legacy = self.task_ids()
    chrome = Chrome().open_page(360, 780, mobile=True, dpr=2)
    try:
      chrome.send('Emulation.setEmulatedMedia', {'features': [{'name': 'prefers-color-scheme', 'value': 'dark'}]})
      self.open_route_audit(chrome)
      btn = f"document.querySelector('.task[data-task-id=\"{timeline_task}\"] [data-act=\"history\"]')"
      self.assertGreaterEqual(chrome.eval(f"{btn}.getBoundingClientRect().height"), 43.5)
      self.assertTrue(chrome.eval("document.documentElement.scrollWidth <= document.documentElement.clientWidth + 1"))
      chrome.eval(f"{btn}.scrollIntoView({{ block: 'center' }}), {btn}.click(), true")
      chrome.wait_for("document.querySelectorAll('#th-list .th-item').length === 5", timeout=5)
      box = chrome.eval("(() => { const r = document.getElementById('task-history-dialog').getBoundingClientRect();"
                        " return [r.left, r.right, r.top, r.bottom, innerWidth, innerHeight]; })()")
      self.assertTrue(box[0] >= 0 and box[1] <= box[4] and box[2] >= 0 and box[3] <= box[5], box)
      self.assertEqual(chrome.eval(self.READ_ONLY), [0, ['Close']])
      self.assertGreaterEqual(chrome.eval("document.querySelector('#task-history-dialog [data-close]').getBoundingClientRect().height"), 43.5)
      self.assertTrue(chrome.eval("[...document.querySelectorAll('#task-history-dialog *')].every((el) => {"
                                  " const r = el.getBoundingClientRect(), d = document.getElementById('task-history-dialog').getBoundingClientRect();"
                                  " return r.width === 0 || (r.left >= d.left - 1 && r.right <= d.right + 1); })"), 'nothing crosses the dialog')
      self.post_line('dario', timeline_task, 'Phone check', kind='note')
      chrome.wait_for("document.querySelectorAll('#th-list .th-item').length === 6", timeout=6)
      self.assertEqual(self.history_rows(chrome)[-1], 'Phone check*')
      self.assertEqual(chrome.eval("document.querySelector('#th-list .is-current .th-kind-pill').textContent"), 'Note')
      chrome.eval("document.querySelector('#task-history-dialog [data-close]').click(), true")
      chrome.wait_for(f"!document.getElementById('task-history-dialog').open && document.activeElement === {btn}", timeout=3)
      self.assertEqual(chrome.console_problems(), [])
    finally:
      chrome.close()

  def open_story_history(self, chrome):
    """The Route audit project, then the History dialog of the seeded five-step task."""
    story, _legacy = self.task_ids()
    self.open_route_audit(chrome)
    chrome.eval(f"document.querySelector('.task[data-task-id=\"{story}\"] [data-act=\"history\"]').click(), true")
    chrome.wait_for("document.querySelectorAll('#th-list .th-item').length === 5", timeout=5)
    card = f"document.querySelector('.task[data-task-id=\"{story}\"] .task-now-text').textContent"
    return story, card

  def test_task_history_closes_and_clears_when_the_session_ends(self):
    chrome = Chrome().open_page(1440, 900)
    try:
      story, _card = self.open_story_history(chrome)
      # The session ends; the next re-read (an agent's line arrives) answers 401.
      self.arm('fail', f'/api/v1/tasks/{story}/history', status=401, count=1)
      self.post_line('dario', story, 'Line after the session ended')
      chrome.wait_for("!document.getElementById('login').hidden && document.activeElement && document.activeElement.id === 'login-user'",
                      timeout=6)
      self.assertFalse(chrome.eval("document.getElementById('task-history-dialog').open"))
      self.assertEqual(chrome.eval("[document.querySelectorAll('#th-list li').length, document.getElementById('th-task').textContent,"
                                   " document.getElementById('th-status').textContent]"), [0, '', ''])
      self.assertEqual(chrome.eval("document.querySelectorAll('dialog[open]').length"), 0)
      self.assertEqual([x for x in chrome.console_problems() if '401' not in x], [])
    finally:
      chrome.close()

  def test_a_reconnect_refreshes_an_open_timeline(self):
    chrome = Chrome().open_page(1440, 900)
    try:
      story, card = self.open_story_history(chrome)
      # The stream drops and comes back with a reset (no replay); Dario adds a line meanwhile.
      self.proxy.qa.stall.append({'path': '/api/v1/events', 'ms': 1500, 'count': 1})
      self.proxy.qa.expected.add('/api/v1/events')
      self.proxy.qa.reset_next = True
      chrome.eval("fetch('/__qa/drop-sse').then(() => true)")
      self.post_line('dario', story, 'Missed while offline')
      chrome.wait_for(f"{card} === 'Missed while offline'", timeout=15)
      chrome.wait_for("document.querySelector('#th-list .is-current .th-summary').textContent === 'Missed while offline'", timeout=6)
      self.assertEqual(chrome.eval("document.querySelectorAll('#th-list .th-item').length"), 6)
      self.assertEqual(chrome.eval("document.activeElement.id"), 'th-list', 'focus stays on the timeline')
    finally:
      chrome.close()

  # --- Stage 5F review round 2: roster changes while the History dialog is open ----------------------

  def roster_setup(self, chrome):
    """A fresh project (Dario PM; Claude and Kimi on one task, Kimi leading), open in the board, with that
    task's History dialog open."""
    o, ids = self.board.owner, self.board.ids
    proj = o.call('POST', '/api/v1/projects', {'name': 'Roster QA', 'pm_principal_id': ids['dario'],
                                               'member_ids': [ids['dario'], ids['claude'], ids['kimi']]})['project']
    task = o.call('POST', f"/api/v1/projects/{proj['id']}/tasks", {'title': 'Roster task', 'leader_principal_id': ids['kimi'],
                                                                  'assignee_ids': [ids['claude'], ids['kimi']]})['task']
    chrome.navigate(self.proxy.base + '/')
    chrome.wait_for("!document.getElementById('main').hidden && document.getElementById('live').classList.contains('on')"
                    " && document.querySelectorAll('.conv-row').length >= 5", timeout=20)
    chrome.eval("document.querySelector('[data-tab=\"projects\"]').click(), true")
    chrome.wait_for("[...document.querySelectorAll('.proj-card')].some((x) => x.textContent.includes('Roster QA'))", timeout=5)
    chrome.eval("[...document.querySelectorAll('.proj-card')].find((x) => x.textContent.includes('Roster QA')).click(), true")
    tid = task['id']
    row = f"document.querySelector('.task[data-task-id=\"{tid}\"]')"
    chrome.wait_for(f"!!{row}", timeout=5)
    chrome.eval(f"{row}.querySelector('[data-act=\"history\"]').click(), true")
    chrome.wait_for("document.querySelectorAll('#th-list .th-item').length === 1", timeout=5)
    lead = f"(() => {{ const b = {row} && {row}.querySelector('.task-person.is-lead button'); return b ? b.getAttribute('aria-label') : null; }})()"
    remove_kimi = lambda: o.call('PATCH', f"/api/v1/projects/{proj['id']}", {'member_ids': [ids['dario'], ids['claude']]})
    return tid, row, lead, remove_kimi

  def test_a_roster_change_refreshes_an_open_history_dialog(self):
    chrome = Chrome().open_page(1440, 900)
    try:
      tid, _row, lead, remove_kimi = self.roster_setup(chrome)
      self.assertTrue(chrome.eval(lead).startswith('Kimi leads'))
      remove_kimi()                                        # another client edits the project roster
      chrome.wait_for("document.querySelector('#th-list .is-current .th-summary').textContent === 'Assignees: Claude (lead)'",
                      timeout=6)
      self.assertEqual(chrome.eval("document.querySelectorAll('#th-list .th-item').length"), 2)
      self.assertEqual(chrome.eval("document.querySelector('#th-list .is-current .th-detail').textContent"),
                       'After a project membership change.')
      self.assertEqual(chrome.eval("document.activeElement.id"), 'th-list', 'focus stays on the timeline')
      chrome.wait_for(f"({lead} || '').startsWith('Claude leads')", timeout=6)
      self.assertEqual(chrome.console_problems(), [])
    finally:
      chrome.close()

  # --- Task #17: the message's ID in the message menu ---------------------------------------------

  def test_message_menu_shows_and_copies_the_message_id(self):
    h = self.board.history
    chrome = Chrome().open_page(1440, 900)
    try:
      chrome.grant(self.proxy.base, ['clipboardReadWrite', 'clipboardSanitizedWrite'])
      chrome.navigate(self.proxy.base + '/')
      chrome.wait_for("document.querySelectorAll('.conv-row').length >= 5 && document.getElementById('live').classList.contains('on')",
                      timeout=20)
      acts = "[...document.querySelectorAll('#msg-menu [role=\"menuitem\"]')].map((i) => i.dataset.act).join()"
      ref = "document.querySelector('#msg-menu .ctx-id').textContent"
      label = "document.querySelector('#msg-menu [data-act=\"copy-id\"] .ctx-label').textContent"

      def open_menu(mid):
        # Scroll first (scrolling the thread closes the menu, as a reader's scroll would), then right-click.
        bubble = f"document.querySelector('#messages .msg[data-msg-id=\"{mid}\"] .bubble')"
        chrome.eval(f"{bubble}.scrollIntoView({{ block: 'center' }}), true")
        time.sleep(0.25)
        chrome.eval(f"(() => {{ const b = {bubble}; const r = b.getBoundingClientRect();"
                    " b.dispatchEvent(new MouseEvent('contextmenu', { bubbles: true, cancelable: true,"
                    " clientX: r.left + 20, clientY: r.top + 20 })); return true; })()")
        chrome.wait_for("!document.getElementById('msg-menu').hidden", timeout=2)

      def clipboard():
        # The OS clipboard stores line breaks its own way (CRLF on Windows), as in the self-host test.
        return chrome.eval("navigator.clipboard.readText()").replace('\r\n', '\n')

      # i. Kimi's DM. Kimi's message: React, Reply, then the ID. The owner's own message: no Reply, the ID still.
      self.open_chat(chrome, 'Kimi', ready=f"!!document.querySelector('#messages .msg[data-msg-id=\"{h['cross']}\"]')")
      open_menu(h['cross'])
      self.assertEqual(chrome.eval(acts), 'react,reply,favorite,copy-id')
      self.assertEqual(chrome.eval(ref), f"#{h['cross']}")
      self.assertEqual(chrome.eval("getComputedStyle(document.querySelector('#msg-menu .ctx-id')).fontVariantNumeric"), 'tabular-nums')
      self.assertTrue(chrome.eval("!!document.querySelector('#msg-menu [data-act=\"favorite\"] + .ctx-sep + [data-act=\"copy-id\"]')"),
                      'one quiet separator, then the ID')
      # Keyboard only: arrows reach Copy ID, Tab never moves focus, Enter copies.
      for _ in range(3):
        self.raw(chrome, 'ArrowDown', 'ArrowDown', 40)
      self.assertEqual(chrome.eval("document.activeElement.dataset.act"), 'copy-id')
      self.press_tab(chrome)
      self.assertEqual(chrome.eval("document.activeElement.dataset.act"), 'copy-id', 'Tab stays put')
      self.press(chrome, 'Enter', 'Enter', 13, '\r')
      chrome.wait_for(f"{label} === 'Copied'", timeout=3)
      self.assertEqual(clipboard(), f"#{h['cross']}")
      self.assertEqual(chrome.eval("document.getElementById('msg-menu-status').textContent"), f"Copied #{h['cross']}")
      self.assertFalse(chrome.eval("document.getElementById('msg-menu').hidden"), 'the menu stays for the confirmation')
      chrome.wait_for(f"{label} === 'Copy ID'", timeout=3)
      self.raw(chrome, 'Escape', 'Escape', 27)
      self.assertTrue(chrome.eval("document.getElementById('msg-menu').hidden"))
      open_menu(h['reply'])                                   # the owner's own message
      self.assertEqual(chrome.eval(acts), 'react,favorite,copy-id')
      self.assertEqual(chrome.eval(ref), f"#{h['reply']}")
      chrome.eval("document.querySelector('#msg-menu [data-act=\"copy-id\"]').click(), true")
      chrome.wait_for(f"{label} === 'Copied'", timeout=3)
      self.assertEqual(clipboard(), f"#{h['reply']}")
      self.raw(chrome, 'Escape', 'Escape', 27)
      # ii. A read-only agent-to-agent DM: no reacting or replying, but the ID, also from "Message actions".
      team = self.board.team_reaction
      chrome.eval(f"openConv({team['conv']}, {{ user: true }}), true")
      chrome.wait_for(f"S.msgsConvId === {team['conv']} && !!document.querySelector('#messages .msg[data-msg-id=\"{team['message']}\"]')",
                      timeout=6)
      row = f"document.querySelector('#messages .msg[data-msg-id=\"{team['message']}\"]')"
      self.assertEqual(chrome.eval(f"[...{row}.querySelectorAll('.msg-tool')].map((b) => b.dataset.act).join()"), 'more')
      open_menu(team['message'])
      self.assertEqual(chrome.eval(acts), 'favorite,copy-id')
      self.assertEqual(chrome.eval(ref), f"#{team['message']}")
      self.raw(chrome, 'Escape', 'Escape', 27)
      chrome.eval(f"{row}.querySelector('.msg-more').click(), true")
      chrome.wait_for("!document.getElementById('msg-menu').hidden", timeout=2)
      chrome.eval("document.querySelector('#msg-menu [data-act=\"copy-id\"]').click(), true")
      chrome.wait_for(f"{label} === 'Copied'", timeout=3)
      self.assertEqual(clipboard(), f"#{team['message']}")
      self.raw(chrome, 'Escape', 'Escape', 27)
      # iii. A group (task) chat: every message has its ID last.
      chrome.eval(f"openConv({self.board.task_conv}, {{ user: true }}), true")
      chrome.wait_for(f"S.msgsConvId === {self.board.task_conv} && document.querySelectorAll('#messages .msg[data-msg-id]:not(.live)').length >= 2",
                      timeout=6)
      ids = chrome.eval("[...document.querySelectorAll('#messages .msg[data-msg-id]:not(.live)')].map((m) => m.dataset.msgId).filter(Boolean)")
      for mid in (ids[0], ids[-1]):
        open_menu(mid)
        self.assertEqual(chrome.eval(acts).split(',')[-1], 'copy-id')
        self.assertEqual(chrome.eval(ref), f'#{mid}')
        self.raw(chrome, 'Escape', 'Escape', 27)
      # iv. A message that is still sending has no ID and no menu.
      self.open_chat(chrome, 'Kimi', ready="!document.getElementById('composer').hidden")
      self.proxy.qa.stall.append({'path': '/api/v1/messages', 'ms': 2500, 'count': 1})
      chrome.eval("document.getElementById('compose-body').focus(), true")
      chrome.send('Input.insertText', {'text': 'Still sending'})
      chrome.eval("document.getElementById('composer').requestSubmit(), true")
      chrome.wait_for("!!document.querySelector('#messages .msg.local')", timeout=3)
      pending = chrome.eval("(() => { const b = document.querySelector('#messages .msg.local .bubble'); const r = b.getBoundingClientRect();"
                            " const ev = new MouseEvent('contextmenu', { bubbles: true, cancelable: true, clientX: r.left + 10, clientY: r.top + 10 });"
                            " b.dispatchEvent(ev); return [ev.defaultPrevented, document.getElementById('msg-menu').hidden,"
                            " !!document.querySelector('#messages .msg.local .msg-tools')]; })()")
      self.assertEqual(pending, [False, True, False], 'the browser keeps its own menu; no tools, no ID')
      self.assertEqual(chrome.console_problems(), [])
    finally:
      chrome.close()

  def test_copy_id_without_the_clipboard_api_keeps_the_keyboard_in_the_menu(self):
    """Task #17 QA: on a plain-HTTP board copyText falls back to a textarea, which takes focus to be
    selected; focus must come back so arrows and Escape still drive the open menu."""
    h = self.board.history
    chrome = Chrome().open_page(1440, 900)
    try:
      chrome.grant(self.proxy.base, ['clipboardReadWrite', 'clipboardSanitizedWrite'])
      chrome.navigate(self.proxy.base + '/')
      chrome.wait_for("document.querySelectorAll('.conv-row').length >= 5 && document.getElementById('live').classList.contains('on')",
                      timeout=20)
      self.open_chat(chrome, 'Kimi', ready=f"!!document.querySelector('#messages .msg[data-msg-id=\"{h['cross']}\"]')")
      # As on plain HTTP: no async Clipboard API, so the textarea fallback runs.
      chrome.eval("Object.defineProperty(navigator, 'clipboard', { value: undefined, configurable: true }), true")
      chrome.eval(f"document.querySelector('#messages .msg[data-msg-id=\"{h['cross']}\"] .bubble').scrollIntoView({{ block: 'center' }}), true")
      time.sleep(0.25)
      # From the keyboard: the message row, Enter for the menu, arrows to Copy ID, Enter to copy.
      chrome.eval(f"document.querySelector('#messages .msg[data-msg-id=\"{h['cross']}\"]').focus(), true")
      self.press(chrome, 'Enter', 'Enter', 13, '\r')
      chrome.wait_for("!document.getElementById('msg-menu').hidden", timeout=2)
      self.raw(chrome, 'ArrowUp', 'ArrowUp', 38)                    # wraps from the first item to the last
      self.assertEqual(chrome.eval("document.activeElement.dataset.act"), 'copy-id')
      self.press(chrome, 'Enter', 'Enter', 13, '\r')
      chrome.wait_for("document.querySelector('#msg-menu [data-act=\"copy-id\"] .ctx-label').textContent === 'Copied'", timeout=3)
      self.assertFalse(chrome.eval("!!document.querySelector('textarea.copy-buffer')"), 'the fallback textarea is gone')
      self.assertEqual(chrome.eval("document.activeElement.dataset.act"), 'copy-id', 'focus is back on Copy ID')
      self.assertEqual(chrome.eval("navigator.clipboard === undefined"), True)
      # Arrows still move through the open menu, and Escape still closes it (back to the message).
      self.raw(chrome, 'ArrowUp', 'ArrowUp', 38)
      self.assertEqual(chrome.eval("document.activeElement.dataset.act"), 'favorite')
      self.raw(chrome, 'ArrowUp', 'ArrowUp', 38)
      self.assertEqual(chrome.eval("document.activeElement.dataset.act"), 'reply')
      self.raw(chrome, 'Escape', 'Escape', 27)
      self.assertTrue(chrome.eval("document.getElementById('msg-menu').hidden"))
      self.assertEqual(chrome.eval("document.activeElement.dataset.msgId"), str(h['cross']), 'back to the message')
      self.assertEqual(chrome.console_problems(), [])
    finally:
      chrome.close()

  # --- Task #21: workers on the timeline, the active worker on the card --------------------------------

  def test_handoffs_move_the_card_avatar_live_and_the_timeline_names_workers_and_poster(self):
    o, ids = self.board.owner, self.board.ids
    csp = self.board.csp_task
    chrome = Chrome().open_page(1440, 900)
    try:
      self.open_route_audit(chrome)
      row = f"document.querySelector('.task[data-task-id=\"{csp}\"]')"
      who = f"(() => {{ const a = {row}.querySelector('.task-now-who .avatar'); return a ? a.getAttribute('aria-label') : null; }})()"
      self.assertEqual(chrome.eval(who), 'Working now: Gem, Consul')     # the avatar's name carries the role (Task #27)
      # A handoff (PATCH from another client) moves the avatar without a reload; clearing removes it.
      task = next(t for p2 in o.call('GET', '/api/v1/projects')['projects'] for t in p2['tasks'] if t['id'] == csp)
      self.board.agents['dario'].call('PATCH', f'/api/v1/tasks/{csp}', {'active_worker_id': ids['dario'],
                                                                         'expected_version': task['version']})
      chrome.wait_for(f"{who} === 'Working now: Dario'", timeout=6)
      o.call('PATCH', f'/api/v1/tasks/{csp}', {'active_worker_id': None})
      chrome.wait_for(f"{who} === null", timeout=6)
      self.assertTrue(chrome.eval(f"!!{row}.querySelector('.task-now-text')"), 'the current-work line stays')
      # The owner chose a timeline row for every handoff: the card's current work says so.
      chrome.wait_for(f"{row}.querySelector('.task-now-text').textContent === 'Handoff: Dario \u2192 nobody'", timeout=6)
      # The timeline: a line Dario did, posted by Gem; an older line (no worker_ids) reads as its poster's.
      self.board.agents['gem'].call('POST', f'/api/v1/tasks/{csp}/history', {'summary': 'Nonce rotation fixed',
                                                                            'worker_ids': [ids['dario']]})
      with self.board.app.db.tx() as c:
        c.execute("UPDATE task_history SET worker_ids=NULL WHERE task_id=? AND kind='created'", (csp,))
      chrome.eval(f"{row}.querySelector('[data-act=\"history\"]').click(), true")
      chrome.wait_for("[...document.querySelectorAll('#th-list .th-summary')].some((x) => x.textContent === 'Nonce rotation fixed')",
                      timeout=6)
      line = ("(() => { const li = [...document.querySelectorAll('#th-list .th-item')].find((x) =>"
              " x.querySelector('.th-summary').textContent.startsWith(%s)); return li ? [li.querySelectorAll('.th-who .avatar').length,"
              " li.querySelector('.th-workers') && li.querySelector('.th-workers').textContent,"
              " li.querySelector('.th-poster-name') ? li.querySelector('.th-poster-name').textContent : null] : null; })()")
      self.assertEqual(chrome.eval(line % "'Nonce rotation fixed'"), [1, 'Dario', 'Gem'])
      self.assertEqual(chrome.eval(line % "'Pair review of the nonce rollout'"), [2, 'Dario and Gem', 'Owner'])
      self.assertEqual(chrome.eval(line % "'Task created'"), [1, 'Owner', None], 'older line: the poster, once')
      self.assertEqual(chrome.eval(line % "'Handoff: Gem'"), [1, 'Dario', None], 'the handoff row: Dario made it')
      self.assertEqual(chrome.eval("[...document.querySelectorAll('#th-list .th-item')].filter((li) =>"
                                   " li.querySelector('.th-kind-pill').textContent === 'Handoff').length"), 2)
      # A handoff saved with a status change and a note: the note stays the summary, the handoff its own line.
      chrome.eval("document.getElementById('task-history-dialog').close(), true")
      task = next(t for p2 in o.call('GET', '/api/v1/projects')['projects'] for t in p2['tasks'] if t['id'] == csp)
      o.call('PATCH', f'/api/v1/tasks/{csp}', {'active_worker_id': ids['gem'], 'status': 'in_review',
                                             'history_note': 'Ready for QA', 'expected_version': task['version']})
      chrome.wait_for(f"{who} === 'Working now: Gem, Consul'", timeout=6)
      chrome.eval(f"{row}.querySelector('[data-act=\"history\"]').click(), true")
      chrome.wait_for("[...document.querySelectorAll('#th-list .th-summary')].some((x) => x.textContent === 'Ready for QA')", timeout=6)
      ready = ("(() => { const li = [...document.querySelectorAll('#th-list .th-item')].find((x) =>"
               " x.querySelector('.th-summary').textContent === 'Ready for QA'); const hl = li.querySelector('.th-handoff');"
               " return [li.querySelector('.th-kind-pill').textContent, hl ? hl.textContent : null]; })()")
      self.assertEqual(chrome.eval(ready), ['Status', 'Handoff: nobody \u2192 Gem'])
      self.assertFalse(chrome.eval("[...document.querySelectorAll('#th-list .th-item')].some((li) =>"
                                   " li.querySelector('.th-summary').textContent.startsWith('Handoff:') && li.querySelector('.th-handoff'))"),
                       'a handoff alone is not said twice')
      self.assertEqual(chrome.console_problems(), [])
    finally:
      chrome.close()

  def test_visual_qa_screenshots(self):
    keep = os.environ.get('LYRA_QA_SHOTS')
    out = keep or tempfile.mkdtemp(prefix='lyra-shots-', dir=os.environ.get('LYRA_TEST_TMP'))
    if not keep:
      self.addCleanup(shutil.rmtree, out, True)
    v11 = self.has_senate()
    paths, problems = qa_shots.capture_all(Chrome, self.proxy.base, out, server_base=self.board.base)
    self.assertEqual(problems, [])
    names = {Path(p).name for p in paths}
    for theme in ('light', 'dark'):
      for view in ('desktop-chats-live', 'desktop-needs-input', 'desktop-pools-queue', 'desktop-details', 'desktop-host-menu',
                   'desktop-conv-groups', 'desktop-conv-menu', 'desktop-pools-quota',
                   'desktop-composer-attach', 'desktop-projects', 'desktop-senate', 'desktop-senate-pools', 'desktop-storage',
                   'desktop-sidebar-collapsed', 'mobile-chats-list', 'mobile-thread-live', 'mobile-agents', 'mobile-machines',
                   'mobile-pools', 'mobile-project-detail', 'mobile-senate', 'mobile-senate-pools', 'mobile-storage',
                   # Wave 2
                   'desktop-typography', 'desktop-question-card', 'desktop-group-chat', 'desktop-agent-control',
                   'desktop-servers', 'mobile-question-card', 'mobile-servers',
                   # Stage 4F
                   'desktop-long-thread', 'desktop-history-start', 'desktop-jump-latest', 'desktop-thread-search',
                   'desktop-quick-messages', 'mobile-jump-latest', 'mobile-thread-search',
                   # Stage 5A
                   'desktop-cold-open', 'desktop-project-tree', 'desktop-mode-toggle', 'desktop-task-dialog',
                   'desktop-sign-in', 'phone360-chats-list', 'phone360-question-card', 'phone360-thread', 'phone360-sign-in',
                   # Stage 5C
                   'desktop-avatar-dialog', 'phone360-avatar-dialog',
                   # Stage 5E
                   'desktop-reactions', 'desktop-msg-menu', 'mobile-reactions',
                   # Stage 5D
                   'desktop-model-controls', 'phone360-model-controls',
                   # Stage 5F
                   'desktop-task-current-work', 'desktop-task-history', 'phone360-task-history',
                   # Stage 5G
                   'mobile-composer', 'mobile-composer-keyboard', 'phone430-composer', 'phone430-composer-keyboard',
                   'landscape-composer-keyboard'):
        self.assertIn(f'{view}-{theme}.png', names)
      if v11:                                           # Stage 5H, with the schema v11 server only
        for view in ('desktop-senate-senators', 'desktop-senate-roles', 'mobile-senate-senators', 'mobile-senate-roles'):
          self.assertIn(f'{view}-{theme}.png', names)
    self.assertIn('favicon-sizes.png', names)
    self.assertEqual(len(paths), 127 + (8 if v11 else 0))
    for p in paths:
      data = Path(p).read_bytes()
      self.assertTrue(data.startswith(b'\x89PNG') and len(data) > 10_000, p)
      size = (int.from_bytes(data[16:20], 'big'), int.from_bytes(data[20:24], 'big'))
      if 'mobile' in Path(p).name:   # 390x844 CSS px at DPR 2
        self.assertEqual(size, (780, 1688), p)
      if 'phone360' in Path(p).name:  # 360x780 CSS px at DPR 2
        self.assertEqual(size, (720, 1560), p)
      if 'phone430' in Path(p).name:  # 430x932 CSS px at DPR 2
        self.assertEqual(size, (860, 1864), p)
      if 'landscape' in Path(p).name:  # 844x390 CSS px at DPR 2
        self.assertEqual(size, (1688, 780), p)

  def test_z_task46_inline_avatars_live_update_and_retired_gray(self):
    o = self.board.owner
    retiree = self.board.join('retiree', 'Retiree', 'mac-mini.local', 'anthropic', checkin=False)
    dev_id = self.board.ids['dario']
    o.call('PATCH', f'/api/v1/admin/principals/{dev_id}', {'avatar': {'icon': 'star', 'color': 'indigo'}})
    o.call('PATCH', f'/api/v1/admin/principals/{retiree.pid}', {'avatar': {'icon': 'leaf', 'color': 'emerald'}})
    proj = o.call('POST', '/api/v1/projects', {'name': 'Task46 Live', 'pm_principal_id': dev_id,
                                               'member_ids': [dev_id, retiree.pid]})['project']
    task = o.call('POST', f"/api/v1/projects/{proj['id']}/tasks", {
      'title': 'Live avatar check',
      'assignee_ids': [dev_id, retiree.pid],
      'active_worker_id': retiree.pid,
      'history_note': 'Task created',
    })['task']
    retiree.call('POST', f"/api/v1/tasks/{task['id']}/history", {
      'summary': 'Review @retiree, @owner and Dario',
      'detail': 'Check server/lyra_server/projects.py and Dario/Retiree handoff',
      'worker_ids': [retiree.pid],
    })
    chrome = Chrome().open_page(1440, 900)
    try:
      chrome.navigate(self.proxy.base + '/')
      chrome.wait_for("!document.getElementById('main').hidden && document.getElementById('live').classList.contains('on')"
                      " && document.querySelectorAll('.conv-row').length >= 5", timeout=20)
      chrome.eval("document.querySelector('[data-tab=\"projects\"]').click(), true")
      chrome.wait_for("[...document.querySelectorAll('.proj-card-name')].some((x) => x.textContent === 'Task46 Live')", timeout=5)
      chrome.eval("[...document.querySelectorAll('.proj-card')].find((c) =>"
                  " c.querySelector('.proj-card-name').textContent === 'Task46 Live').click(), true")
      chrome.wait_for(f"!!document.querySelector('.task[data-task-id=\"{task['id']}\"]')", timeout=5)
      chrome.eval(f"document.querySelector('.task[data-task-id=\"{task['id']}\"] [data-act=\"history\"]').click(), true")
      chrome.wait_for("document.querySelectorAll('#th-list .th-item').length === 2", timeout=5)

      # Initial inline chips match @retiree, @owner, Dario in .is-current, plus Retiree in first row's .th-handoff; @owner stays untagged as owner.
      self.assertEqual(chrome.eval("[...document.querySelectorAll('#th-list .th-item.is-current .th-inline-person .th-inline-name')]"
                                   ".map((el) => el.textContent)"),
                       ['@retiree', '@owner', 'Dario', 'Dario', 'Retiree'])
      self.assertFalse(chrome.eval("document.querySelectorAll('#th-list .th-item.is-current .th-inline-person .avatar')[1].hasAttribute('data-agent-avatar-id')"))
      self.assertEqual(chrome.eval("document.querySelector('#th-list .th-item:first-child .th-handoff .th-inline-person .th-inline-name').textContent"),
                       'Retiree')

      # Live avatar update reflects immediately inside the open History dialog without reopening.
      o.call('PATCH', f'/api/v1/admin/principals/{dev_id}', {'avatar': {'icon': 'bolt', 'color': 'teal'}})
      chrome.wait_for("[...document.querySelectorAll('#th-list .th-item.is-current .th-inline-person')].some((el) =>"
                      " el.querySelector('.th-inline-name').textContent === 'Dario'"
                      " && el.querySelector('.avatar-text').getAttribute('data-glyph') === '\\u03df')", timeout=6)

      # Retiring retiree grays both rail and inline avatars, strips active dot, and exposes Retired metadata.
      o.call('POST', f'/api/v1/admin/principals/{retiree.pid}/revoke', {})
      chrome.wait_for("[...document.querySelectorAll('#th-list .th-item.is-current .th-inline-person')].some((el) =>"
                      " el.querySelector('.th-inline-name').textContent === '@retiree'"
                      " && el.classList.contains('is-retired')"
                      " && el.querySelector('.avatar').getAttribute('data-retired') === 'true')", timeout=6)
      rail_retired = chrome.eval("(() => { const av = document.querySelector('#th-list .th-item.is-current .th-who .avatar');"
                                 " return [av.classList.contains('is-retired'), av.getAttribute('data-retired'),"
                                 " getComputedStyle(av).filter.indexOf('grayscale') !== -1,"
                                 " !!av.querySelector('.avatar-status'), av.dataset.tip]; })()")
      self.assertEqual(rail_retired, [True, 'true', True, False, 'Retiree (Retired)'])
      inline_retired = chrome.eval("(() => { const av = document.querySelector('#th-list .th-item.is-current .th-inline-person.is-retired .avatar');"
                                   " return [getComputedStyle(av).filter.indexOf('grayscale') !== -1,"
                                   " !!av.querySelector('.avatar-status'), av.dataset.tip,"
                                   " document.querySelector('#th-list .th-item.is-current .th-workers .is-retired').textContent,"
                                   " document.querySelector('#th-list .th-item:first-child .th-handoff .th-inline-person').classList.contains('is-retired')]; })()")
      self.assertEqual(inline_retired, [True, False, 'Retiree (Retired)', 'Retiree', True])
      self.assertEqual(chrome.console_problems(), [])
    finally:
      chrome.close()

  def test_late_board_updates_other_fields_without_restoring_an_answered_card(self):
    chrome = Chrome().open_page(1440, 900)
    self.addCleanup(chrome.close)
    qa_shots._start(chrome, self.proxy.base)
    chrome.wait_for("S.es?.readyState === 1 && S.questions.length === 2")
    # Deliver the two real HTTP responses in reverse order, without background SSE reads.
    mid = chrome.eval("S.es.close(); S.questions.find(q => q.title === 'Release branch').message_id")
    chrome.eval("""window.heldBoard = S.board; window.holdPath = '/api/v1/board';
      const request = window.fetch;
      window.fetch = async (...args) => {
        const response = await request(...args);
        if (new URL(response.url).pathname === holdPath) {
          window.holdPath = null;
          await response.clone().json();
          await new Promise(resolve => { window.releaseRead = resolve; });
        }
        return response;
      };
      window.boardDone = refreshWanted({board:true}, false); true""")
    chrome.wait_for("typeof window.releaseRead === 'function'")
    self.board.owner.call('POST', f'/api/v1/messages/{mid}/reply', {'body': SEED_ANSWERS['Release branch']})
    chrome.eval("loadQuestions({passive:true})")
    chrome.eval("releaseRead(); boardDone")
    self.assertTrue(chrome.eval("S.board !== heldBoard && S.board.agents.length > 0"))
    self.assertEqual(chrome.eval("S.board.questions_open.map(q => q.title)"), ['CSP rollout'])
    self.assertEqual(chrome.eval("S.questions.map(q => q.title)"), ['CSP rollout'])
    self.assertEqual(chrome.eval("document.getElementById('tab-questions').textContent"), '?')
    self.assertFalse(chrome.eval(f"!!document.querySelector('#needs [data-message-id=\"{mid}\"]')"))
    # Reverse the endpoints. The fresh board must also win against an older standalone list.
    mid = chrome.eval("S.questions[0].message_id")
    chrome.eval("""window.releaseRead = null; window.holdPath = '/api/v1/questions/open';
      window.listDone = loadQuestions({passive:true}); true""")
    chrome.wait_for("typeof window.releaseRead === 'function'")
    self.board.owner.call('POST', f'/api/v1/messages/{mid}/reply', {'body': SEED_ANSWERS['CSP rollout']})
    chrome.eval("refreshWanted({board:true}, false)")
    self.assertFalse(chrome.eval("releaseRead(); listDone"))
    self.assertEqual(chrome.eval("S.questions"), [])
    self.assertEqual(chrome.eval("S.board.questions_open"), [])
    self.assertTrue(chrome.eval("document.getElementById('tab-questions').hidden"))

  def test_workspace_grant_and_live_open_in_one_batch_only_notify_the_live_card(self):
    fixture = self.board.seed_guests()
    proxy = QAProxy(self.board, browser_auth=True)
    self.addCleanup(proxy.close)
    chrome = self.guest_browser(proxy.base, 1440, 900, 'light')
    # Control the delivery order at the EventSource boundary. Grants, cards and both reads use the real API.
    chrome.eval("""window.EventSource = class extends EventTarget {
        constructor() { super(); setTimeout(() => this.onopen?.(), 0); }
        close() {}
      };
      window.frame = (type, data) => S.es.dispatchEvent(new MessageEvent(type, {data:JSON.stringify(data)})); true""")
    self.board_signin(chrome, 'no-grants')
    chrome.wait_for("document.querySelector('#live.on') && S.questionKeys?.size === 0")
    chrome.eval("""window.tags = []; Object.defineProperty(document, 'hidden', {get: () => true});
      window.Notification = class {
        static get permission() { return 'granted'; }
        constructor(title, opts) { tags.push(opts.tag); }
      };
      S.view.notify = true; true""")
    guest_id = fixture['people']['no-grants'][1]['principal_id']
    self.board.owner.call('PATCH', f'/api/v1/admin/guests/{guest_id}', {'project_ids': [self.board.project_id]})
    spec = {'title': 'New shared card', 'can_answer': 'guests', 'questions': [{'id': 'q', 'label': 'Ready?'}]}
    cards = [dict(spec, title=title) for title in ['First sibling', 'New shared card']]
    msg = self.board.agents['gem'].call('POST', f'/api/v1/conversations/{self.board.task_conv}/messages',
             {'body': '\n\n'.join('```lyra-questions\n' + json.dumps(card) + '\n```' for card in cards)})['message']
    # C2 predates the grant. Card 0 shares the live card's message ID. Neither has an open event in this batch.
    event = {'op': 'open', 'conversation_id': self.board.task_conv, 'message_id': msg['id'], 'card_index': 1}
    chrome.eval(f"frame('workspace', {{}}); frame('question', {json.dumps(event)})")
    chrome.wait_for(f"tags.includes('lyra-q-{msg['id']}-1')")
    self.assertEqual(chrome.eval("tags"), [f"lyra-q-{msg['id']}-1"])
    self.assertEqual(chrome.eval("S.questions.map(q => q.title)"), ['C2', 'First sibling', 'New shared card'])

  def test_pending_questions_ui_and_notifications(self):
    owner = self.board.owner
    gem = self.board.agents['gem']
    dario = self.board.agents['dario']
    task_cid = self.board.task_conv
    proj_cid = self.board.project_conv
    gem_dm = self.board.conv['gem']
    codex_dm = self.board.conv['codex']
    # Make c.last overwrite the seeded card and end inside a partial fence opener.
    gem.call('POST', f'/api/v1/conversations/{task_cid}/messages', {'body': 'Check this before merge\n\n```lyra-q'})
    # Mark task and Codex DM read so we also test '?' badge with 0 unread messages and Unread quick-list exclusion.
    owner.call('POST', f'/api/v1/conversations/{task_cid}/read', {})
    owner.call('POST', f'/api/v1/conversations/{proj_cid}/read', {})
    owner.call('POST', f'/api/v1/conversations/{gem_dm}/read', {})
    owner.call('POST', f'/api/v1/conversations/{codex_dm}/read', {})

    for width, height, theme in ((1440, 900, 'light'), (390, 844, 'dark')):
      with self.subTest(width=width, theme=theme):
        chrome = Chrome().open_page(width, height, mobile=width < 600)
        try:
          chrome.send('Emulation.setEmulatedMedia', {'features': [{'name': 'prefers-color-scheme', 'value': theme}]})
          qa_shots._start(chrome, self.proxy.base)
          chrome.wait_for("document.querySelectorAll('#needs .needs-question').length >= 2", timeout=8)
          if width < 600:
            chrome.eval("document.querySelector('.tab[data-tab=\"agents\"]').click()")
            chrome.wait_for("document.querySelector('#needs .needs-question').offsetHeight >= 44", timeout=5)
          # Oldest first, above agent rows; partial fence trimmed in conversation excerpt.
          snap = chrome.eval("""(() => {
            const rows = [...document.querySelectorAll('#needs .needs-item')];
            const qRows = [...document.querySelectorAll('#needs .needs-question')];
            const qTab = document.getElementById('tab-questions');
            const nTab = document.getElementById('tab-needs');
            return {
              firstIsQuestion: rows[0].classList.contains('needs-question'),
              qCount: qRows.length,
              qTitles: qRows.map(r => r.querySelector('.needs-name').textContent),
              qWhys: qRows.map(r => r.querySelector('.needs-why').textContent),
              qLabel0: qRows[0].getAttribute('aria-label'),
              disc0: qRows[0].querySelector('.needs-q-disc').textContent,
              tabQText: qTab.textContent,
              tabQLabel: qTab.getAttribute('aria-label'),
              tabNeeds: Number(nTab.textContent),
              titleHasTotal: /^\\(\\d+\\) Lyra$/.test(document.title),
              needsHeight: rows[0].getBoundingClientRect().height,
              overflow: document.documentElement.scrollWidth > innerWidth,
            };
          })()""")
          self.assertTrue(snap['firstIsQuestion'])
          self.assertEqual(snap['qCount'], 2)
          self.assertEqual(snap['disc0'], '?')
          self.assertEqual(snap['tabQText'], '?2')
          self.assertEqual(snap['tabQLabel'], '2 open questions')
          self.assertIn('CSP rollout', snap['qTitles'])
          self.assertIn('Release branch', snap['qTitles'])
          self.assertTrue(any('Gem in CSP style-src-attr, 3 questions' == w for w in snap['qWhys']), snap['qWhys'])
          self.assertTrue(any('Codex, direct message, 3 questions' == w for w in snap['qWhys']), snap['qWhys'])
          self.assertTrue(snap['qLabel0'].startswith('Question from '), snap['qLabel0'])
          self.assertTrue(snap['titleHasTotal'])
          self.assertGreaterEqual(snap['needsHeight'], 44)
          self.assertFalse(snap['overflow'])

          if width < 600:
            chrome.eval("document.querySelector('.tab[data-tab=\"chats\"]').click()")
          # Collapsed project rollup shows '?' on Route audit; excerpt strips trailing ```lyra-q.
          chrome.eval(f"(() => {{ const t = document.querySelector('.conv-row[data-conv-id=\"{proj_cid}\"] .conv-expand'); if (t && t.getAttribute('aria-expanded') === 'true') t.click(); return true; }})()")
          proj_badge = chrome.eval(f"""(() => {{
            const r = document.querySelector('.conv-row[data-conv-id="{proj_cid}"]');
            const b = r.querySelector('.conv-counts .question-badge');
            return b ? [b.textContent, b.getAttribute('aria-label'), !!r.querySelector('.conv-members')] : null;
          }})()""")
          self.assertEqual(proj_badge, ['?', '1 open question', False])
          # Expand project: task row gets '?', partial fence stripped from its excerpt, project row loses '?'.
          chrome.eval(f"document.querySelector('.conv-row[data-conv-id=\"{proj_cid}\"] .conv-expand').click()")
          chrome.wait_for(f"!!document.querySelector('.conv-row[data-conv-id=\"{task_cid}\"] .question-badge')", timeout=5)
          self.assertFalse(chrome.eval(f"document.querySelector('.conv-row[data-conv-id=\"{task_cid}\"] .conv-excerpt').textContent.includes('```')"))
          self.assertFalse(chrome.eval(f"!!document.querySelector('.conv-row[data-conv-id=\"{proj_cid}\"] .question-badge')"))

          # Click Needs you question row: opens chat, marks current, focuses .md-q card (not an input).
          if width < 600:
            chrome.eval("document.querySelector('.tab[data-tab=\"agents\"]').click()")
          chrome.eval("""[...document.querySelectorAll('#needs .needs-question')]
            .find(r => r.querySelector('.needs-name').textContent === 'CSP rollout').click()""")
          chrome.wait_for("document.activeElement && document.activeElement.classList.contains('md-q')", timeout=6)
          self.assertEqual(chrome.eval("document.activeElement.getAttribute('data-q-index')"), '0')
          if width < 600:
            chrome.eval("document.querySelector('.tab[data-tab=\"agents\"]').click()")
          self.assertEqual(chrome.eval("""[...document.querySelectorAll('#needs .needs-question')]
            .find(r => r.querySelector('.needs-name').textContent === 'CSP rollout').getAttribute('aria-current')"""), 'true')
          self.assertEqual(chrome.console_problems(), [])
        finally:
          chrome.close()

    # Desktop behavioral check: N step-through (multi-card + wrap), >3 overflow, Unread quick list,
    # notifications (baseline silence, live op:open chime, muted-agent suppression, click jump), submit auto-clear + focus.
    chrome = Chrome().open_page(1440, 900)
    try:
      chrome.send('Page.addScriptToEvaluateOnNewDocument', {'source': """
        window.notices = []; window.tones = 0; window.bg = true;
        Object.defineProperty(document, 'hidden', {get: () => window.bg});
        Object.defineProperty(document, 'visibilityState', {get: () => window.bg ? 'hidden' : 'visible'});
        window.Notification = class {
          static get permission() { return 'granted'; }
          constructor(title, opts) { this.title = title; Object.assign(this, opts); notices.push(this); }
          close() { this.closed = true; }
        };
        const osc = AudioContext.prototype.createOscillator;
        AudioContext.prototype.createOscillator = function () { tones++; return osc.call(this); };
      """})
      qa_shots._start(chrome, self.proxy.base)
      chrome.wait_for("document.querySelectorAll('#needs .needs-question').length >= 2 && !!document.querySelector('#live.on')", timeout=8)
      # Mute Dario and enable desktop notifications while still baseline-clean.
      chrome.eval(f"S.view.mutedAgentIds = [{self.board.ids['dario']}]; S.view.notify = true; saveView(); renderAgents(); renderNotifyToggle();")
      self.assertEqual(chrome.eval("notices.filter(n => (n.tag || '').startsWith('lyra-q-')).length"), 0)

      # Live question card from non-muted Gem -> desktop notification + chime.
      live_q = gem.call('POST', '/api/v1/messages', {'to': 'owner', 'body':
        '```lyra-questions\n' + json.dumps({'title': 'Live check', 'questions': [{'id': 'ok', 'label': 'Proceed?', 'type': 'choice', 'options': ['Yes', 'No']}]}) + '\n```'})['message']
      expected_tag = f"lyra-q-{live_q['id']}-0"
      chrome.wait_for(f"notices.some(n => n.tag === '{expected_tag}')", timeout=8)
      notice = chrome.eval(f"(() => {{ const n = notices.find(x => x.tag === '{expected_tag}'); return {{title: n.title, body: n.body, tag: n.tag}}; }})()")
      self.assertEqual(notice, {'title': 'Question for you: Live check', 'body': 'Gem, direct message, 1 question', 'tag': expected_tag})
      # Wait for the normal message notice path as well as the independently debounced card notice.
      chrome.wait_for(f"S.convs.find(c => c.id === {gem_dm})?.last?.id === {live_q['id']}")
      chrome.eval("S.noticeDrain")
      self.assertEqual(chrome.eval("notices.map(n => n.tag)"), [expected_tag])
      self.assertEqual(chrome.eval("tones"), 2, 'one two-note chime')
      gem.call('POST', '/api/v1/messages', {'to': 'owner', 'body': 'Ordinary follow-up'})
      chrome.wait_for(f"notices.some(n => n.tag === 'lyra-conv-{gem_dm}')")
      self.assertEqual(chrome.eval("notices.map(n => n.tag)"), [expected_tag, f'lyra-conv-{gem_dm}'])
      tones_after_gem = chrome.eval("tones")
      self.assertEqual(tones_after_gem, 4)

      # Live question card from muted Dario -> shows in Needs you and badge, sends NO desktop notice.
      dario_msg = dario.call('POST', f'/api/v1/conversations/{task_cid}/messages', {'body':
        '```lyra-questions\n' + json.dumps({'title': 'Muted ask 1', 'questions': [{'id': 'm1', 'label': 'A?'}]}) + '\n```\n\n'
        '```lyra-questions\n' + json.dumps({'title': 'Muted ask 2', 'questions': [{'id': 'm2', 'label': 'B?'}]}) + '\n```'})['message']
      chrome.wait_for("document.querySelector('#tab-questions')?.textContent === '?5'", timeout=8)
      self.assertEqual(chrome.eval("document.querySelectorAll('#needs .needs-question').length"), 3)
      self.assertEqual(chrome.eval("document.querySelector('#needs .needs-more').textContent"), 'Show 2 more questions')
      self.assertEqual(chrome.eval("notices.filter(n => (n.tag || '').startsWith('lyra-q-')).length"), 1)
      self.assertEqual(chrome.eval("tones"), tones_after_gem)

      # Clicking "Show 2 more questions" expands inline and focuses the 4th card row.
      chrome.eval("document.querySelector('#needs .needs-more').click()")
      chrome.wait_for("document.querySelectorAll('#needs .needs-question').length === 5", timeout=5)
      self.assertEqual(chrome.eval("document.activeElement?.querySelector('.needs-name')?.textContent"), 'Muted ask 1')

      # N steps through multi-card message cleanly (0 -> 1) and Shift+N ('N') steps back; focus lands on .md-q card.
      chrome.eval(f"document.querySelector('#needs [data-message-id=\"{dario_msg['id']}\"][data-card-index=\"0\"]').click()")
      chrome.wait_for("document.activeElement?.classList.contains('md-q') && document.activeElement.getAttribute('data-q-index') === '0'", timeout=5)
      self.press(chrome, 'n', 'KeyN', 78, 'n')
      chrome.wait_for("document.activeElement?.classList.contains('md-q') && document.activeElement.getAttribute('data-q-index') === '1'", timeout=5)
      self.press(chrome, 'N', 'KeyN', 78, 'N')
      chrome.wait_for("document.activeElement?.classList.contains('md-q') && document.activeElement.getAttribute('data-q-index') === '0'", timeout=5)

      # Unread quick list includes '?' on an unread chat with an open question, without adding read question chats.
      self.press_tab(chrome)
      chrome.wait_for("!document.getElementById('unread-menu').hidden", timeout=5)
      um_has_gem_dm = chrome.eval(f"!!document.querySelector('#unread-menu [data-conv-id=\"{gem_dm}\"] .question-badge')")
      um_excludes_read_codex = chrome.eval(f"!document.querySelector('#unread-menu [data-conv-id=\"{codex_dm}\"]')")
      self.assertTrue(um_has_gem_dm)
      self.assertTrue(um_excludes_read_codex)
      self.board_key(chrome, 'Escape', 27)

      # Clicking notification jumps to the live card; submitting clears it; focused Needs you row shifts focus safely on close.
      chrome.eval(f"window.bg = false; notices.find(x => x.tag === '{expected_tag}').onclick()")
      chrome.wait_for(f"document.querySelector('.msg[data-msg-id=\"{live_q['id']}\"] .md-q[data-q-index=\"0\"]')?.classList.contains('is-jump-target')", timeout=6)
      notice_closed = f"!!notices.find(x => x.tag === '{expected_tag}').closed"
      prose = owner.call('POST', f"/api/v1/messages/{live_q['id']}/reply", {'body': 'Checking.'})['message']['id']
      chrome.wait_for(f"""!!document.querySelector('.msg[data-msg-id="{prose}"]')""", timeout=8)
      self.assertFalse(chrome.eval(notice_closed))
      chrome.eval(f"""document.querySelector('.msg[data-msg-id="{live_q['id']}"] .md-q-opt').click();
        document.querySelector('.msg[data-msg-id="{live_q['id']}"] .md-q-submit').click();""")
      chrome.wait_for(f"!document.querySelector('#needs [data-message-id=\"{live_q['id']}\"]') && document.querySelector('#tab-questions')?.textContent === '?4'", timeout=8)
      chrome.wait_for(notice_closed, timeout=5)
      chrome.eval(f"document.querySelector('#needs [data-message-id=\"{dario_msg['id']}\"][data-card-index=\"0\"]').focus()")
      owner.call('POST', f"/api/v1/messages/{dario_msg['id']}/reply", {'body': '**Answers: Muted ask 1**\n- **A?** ok'})
      chrome.wait_for(f"!document.querySelector('#needs [data-message-id=\"{dario_msg['id']}\"][data-card-index=\"0\"]') && document.querySelector('#tab-questions')?.textContent === '?3'", timeout=8)
      self.assertEqual(chrome.eval("document.activeElement?.querySelector('.needs-name')?.textContent"), 'Muted ask 2')
      # The last visited card was submitted. Backward traversal starts again at the oldest open card.
      self.press(chrome, 'N', 'KeyN', 78, 'N')
      chrome.wait_for("document.activeElement?.classList.contains('md-q') && "
                      "document.activeElement.querySelector('.md-q-title')?.textContent === 'CSP rollout'", timeout=5)
      self.assertEqual(chrome.console_problems(), [])
    finally:
      chrome.close()

    # Guest isolation: guest sees '?' only on cards permitted for that guest, never owner-only cards, and no Needs you.
    fixture = self.board.seed_guests()
    shared_cid = fixture['task']['conversation_id']
    proxy = QAProxy(self.board, browser_auth=True)
    self.addCleanup(proxy.close)
    chrome = Chrome().open_page(1440, 900)
    self.addCleanup(chrome.close)
    chrome.send('Page.addScriptToEvaluateOnNewDocument', {'source': """
      window.gNotices = []; window.bg = true;
      Object.defineProperty(document, 'hidden', {get: () => window.bg});
      Object.defineProperty(document, 'visibilityState', {get: () => window.bg ? 'hidden' : 'visible'});
      window.Notification = class {
        static get permission() { return 'granted'; }
        constructor(title, opts) { this.title = title; Object.assign(this, opts); gNotices.push(this); }
        close() {}
      };
    """})
    chrome.navigate(proxy.base + '/guest')
    chrome.wait_for("!document.querySelector('#login').hidden && document.activeElement.matches('#login-form input')", timeout=8)
    self.board_signin(chrome, 'alice')
    chrome.wait_for("!!document.querySelector('#live.on')", timeout=8)
    chrome.eval("S.view.notify = true; saveView();")
    # Post both an owner-only card and a guest-permitted card in Alice's shared task chat.
    owner_only = gem.call('POST', f'/api/v1/conversations/{shared_cid}/messages', {'body':
      '```lyra-questions\n' + json.dumps({'title': 'Secret owner card', 'questions': [{'id': 's1', 'label': 'Owner?'}]}) + '\n```'})['message']
    guest_open = gem.call('POST', f'/api/v1/conversations/{shared_cid}/messages', {'body':
      '```lyra-questions\n' + json.dumps({'title': 'Guest card', 'can_answer': 'guests', 'questions': [{'id': 'g1', 'label': 'Guest?'}]}) + '\n```'})['message']
    chrome.wait_for(f"!!document.querySelector('.conv-row[data-conv-id=\"{shared_cid}\"] .question-badge') && gNotices.some(n => n.tag === 'lyra-q-{guest_open['id']}-0')", timeout=8)
    self.assertEqual(chrome.eval(f"document.querySelector('.conv-row[data-conv-id=\"{shared_cid}\"] .question-badge').getAttribute('aria-label')"), '1 open question')
    self.assertFalse(chrome.eval("!!document.getElementById('tab-questions') || !!document.getElementById('needs')"))
    self.assertFalse(chrome.eval(f"gNotices.some(n => n.tag === 'lyra-q-{owner_only['id']}-0')"))

  def test_project_memory_layout_attribution_and_live_updates(self):
    board = self.board
    owner = board.owner
    pid = board.project_id
    endpoint = '/api/v1/memory'
    projects = owner.call('GET','/api/v1/projects')['projects']
    other = next(p['id'] for p in projects if p['id'] != pid)
    pm = board.agents['dario']
    def add(client, body):
      return client.call('POST',endpoint,{'scope':'project','project_id':pid,'body':body})['entry']
    def change(client, entry, body):
      return client.call('PATCH',endpoint + '/' + str(entry['id']),
                         {'expected_version':entry['version'],'body':body})['entry']
    revised = change(pm, add(owner, 'Draft review procedure.'), 'Review board changes at desktop and phone widths.')
    created = add(pm, 'Keep <b>plain text</b> readable in both themes.')
    self_edit = change(owner, add(owner, 'Read the notes.'), 'Read the project notes before starting a new task.')
    # Ordinary project writes become active. Seed a proposal and a multiline legacy note in this fixture.
    proposal = add(pm, 'Include the PM when revising the release checklist.')
    with board.app.db.tx() as conn:
      conn.execute("UPDATE memories SET status='proposed' WHERE id=?", (proposal['id'],))
      conn.execute("UPDATE memories SET body=replace(body,'readable','readable' || char(10)) WHERE body LIKE '%<b>%'")
      conn.execute('UPDATE memories SET created_at=created_at-86400 WHERE id IN (?,?)',(self_edit['id'],revised['id']))
    book = owner.call('GET',f'{endpoint}?scope=project&id={pid}')
    usage = str(book['used']) + ' / 3,000 chars'
    shotdir = os.environ.get('LYRA_PROJECT_MEMORY_SHOTS')
    def capture(browser, name):
      if shotdir:
        Path(shotdir).mkdir(parents=True, exist_ok=True)
        browser.screenshot(Path(shotdir) / name)
    for width, height in ((1440,900),(390,844)):
      for theme in ('light','dark'):
        with self.subTest(width=width, theme=theme):
          c = Chrome().open_page(width,height,mobile=width<960)
          try:
            c.send('Emulation.setEmulatedMedia',{'features':[{'name':'prefers-color-scheme','value':theme}]})
            qa_shots._start(c,self.proxy.base)
            self.board_click(c,'[data-tab=projects]')
            def select(project_id):
              self.board_click(c,f'.proj-card[data-project-id="{project_id}"] .proj-card-main')
              c.wait_for("!!document.querySelector('.proj-memory .meter')")
            def back():
              if width<960:
                self.board_click(c,'.proj-back')
            # Opening an empty notebook must not move tasks underneath a pointer while its GET completes.
            pending = self.proxy.qa.hold_next(endpoint,query_re=f'scope=project&id={other}')
            self.addCleanup(pending.set)
            self.board_click(c,f'.proj-card[data-project-id="{other}"] .proj-card-main')
            c.wait_for("!!document.querySelector('.proj-mem-loading')")
            toolbar_y = "document.querySelector('.proj-detail .proj-toolbar').getBoundingClientRect().top"
            before = c.eval(toolbar_y)
            pending.set()
            c.wait_for("!!document.querySelector('.proj-memory .meter')")
            self.assertAlmostEqual(before,c.eval(toolbar_y),delta=1)
            self.assertEqual(c.eval("document.querySelector('.proj-mem-toggle').getAttribute('aria-expanded')"),'false')
            self.assertIsNone(c.eval("document.querySelector('.proj-mem-badge')"))
            self.assertEqual(c.eval("document.querySelector('.proj-mem-usage').innerText"),'0 / 3,000 chars')
            capture(c,f'{width}-{theme}-empty.png')
            self.board_click(c,'.proj-mem-toggle')
            self.assertTrue(c.eval("document.querySelector('.proj-mem-empty').innerText === 'No notes yet.'"))
            back()
            select(pid)
            c.eval("""window.mem = document.querySelector('.proj-memory'); window.toggle = mem.querySelector('button');
              window.rows = () => [...mem.querySelectorAll('.proj-mem-row')];""")
            self.assertEqual(c.eval("toggle.getAttribute('aria-expanded')"),'true' if width==1440 else 'false')
            if width<960:
              self.assertGreaterEqual(c.eval("toggle.getBoundingClientRect().height"),44)
              capture(c,f'{width}-{theme}-collapsed.png')
              self.board_click(c,'.proj-mem-toggle')
            self.assertEqual(c.eval("mem.querySelector('.proj-mem-badge').dataset.tip"),'3 active, 1 proposed')
            self.assertEqual(c.eval("mem.querySelector('.proj-mem-proposals').innerText"),'· 1 proposed')
            self.assertEqual(c.eval("mem.querySelector('.proj-mem-usage').innerText"),usage)
            self.assertTrue(c.eval("""mem.previousElementSibling.matches('.proj-head') && mem.nextElementSibling.matches('.proj-toolbar')
              && rows().length===4 && rows()[3].classList.contains('proposed')
              && !mem.querySelector('a,input,textarea,select,.proj-mem-text b') && mem.querySelectorAll('button').length===1
              && rows()[1].querySelector('.proj-mem-text').textContent.includes('<b>plain text</b> readable\\n')
              && mem.querySelector('.proj-mem-hint').textContent.includes('ask the PM (Dario)')
              && mem.scrollWidth<=mem.clientWidth+1 && document.documentElement.scrollWidth<=innerWidth
              && mem.parentElement.scrollWidth<=mem.parentElement.clientWidth+1"""))
            self.assertEqual(c.eval("rows()[0].querySelector('.avatar').dataset.agentAvatarId"), str(pm.pid))
            for index, label, date, suffix in ((0,'Revised by Dario',revised['updated_at'],' (added by Owner)'),
                                               (1,'Added by Dario',created['created_at'],''),
                                               (2,'Revised by Owner',self_edit['updated_at'],'')):
              expected = label + ', ' + c.eval(f'fullTime({date})') + suffix
              for selector in ('.avatar','.proj-mem-meta'):
                self.assertEqual(c.eval(f"rows()[{index}].querySelector('{selector}').dataset.tip"), expected)
            capture(c,f'{width}-{theme}-expanded.png')
            c.eval("toggle.focus(); renderProjects()")
            self.assertTrue(c.eval("document.activeElement===toggle && document.querySelector('.proj-memory')===mem"))
            self.board_click(c,'.proj-mem-toggle')
            # A real edit triggers SSE. The user's collapsed choice survives this and a project switch.
            body = f'Review board changes at desktop and phone widths. ({width}, {theme})'
            revised = change(pm, revised, body)
            c.wait_for("rows()[0].querySelector('.proj-mem-text').textContent === " + json.dumps(body))
            self.assertEqual(c.eval("toggle.getAttribute('aria-expanded')"),'false')
            back()
            select(other)
            back()
            select(pid)
            self.assertEqual(c.eval("document.querySelector('.proj-mem-toggle').getAttribute('aria-expanded')"),'false')
          finally:
            c.close()
            # Restore the original length before the next layout's meter assertion.
            revised = change(pm, revised, 'Review board changes at desktop and phone widths.')

  def test_project_memory_long_notebook_keeps_scroll_and_focus(self):
    owner = self.board.owner
    project = owner.call('POST','/api/v1/projects',{'name':'Operations notebook'})['project']
    pid = project['id']
    def add(index, length):
      line = 'Review item ' + str(index) + '. '
      text = (line + 'Keep the decision and rationale together. ' * 8)[:length-1] + '.'
      self.assertEqual(len(text),length)
      return owner.call('POST','/api/v1/memory',{'scope':'project','project_id':pid,'body':text})['entry']
    for index in range(10):
      add(index,240)
    c = Chrome().open_page(1440,900)
    self.addCleanup(c.close)
    qa_shots._start(c,self.proxy.base)
    self.board_click(c,'[data-tab=projects]')
    self.board_click(c,f'.proj-card[data-project-id="{pid}"] .proj-card-main')
    c.wait_for("document.querySelector('.proj-mem-usage .fill.warn')?.style.width === '80%'")
    self.assertEqual(c.eval("document.querySelector('.proj-mem-hint').textContent"),
                     'Read-only. To change a note, ask in the project chat.')
    c.eval("""window.list = document.querySelector('.proj-mem-list'); list.scrollTop=48;
      window.toggle = document.querySelector('.proj-mem-toggle'); toggle.focus();""")
    self.assertEqual(c.eval("list.scrollTop"),48)
    add(10,225)
    add(11,225)
    c.wait_for("document.querySelector('.proj-mem-usage .fill.bad')?.style.width === '95%'")
    self.assertEqual(c.eval("list.scrollTop"),48)
    c.eval("renderProjects()")
    self.assertTrue(c.eval("document.activeElement === toggle && list.scrollTop === 48 && list.isConnected"))
    # Real project writes are auto-approved. Exercise the viewer-specific proposal view separately.
    result = c.eval("""(() => {
      const panel = projectMemory.panel;
      const item = projectMemory.cache.get(panel.id);
      const original = item.data;
      const mine = {...original.entries[0],status:'proposed',body:'My proposal.'};
      const theirs = {...original.entries[0],status:'proposed',body:'Another proposal.',author:{...mine.author,id:-1}};
      item.data = {...original,can_curate:false,entries:[theirs,mine,original.entries[1]]};
      paintMemory(panel);
      const result = [panel.count.textContent,panel.list.lastElementChild.querySelector('.proj-mem-text').textContent,
                      panel.list.querySelectorAll('li').length,panel.list.firstElementChild.classList.contains('proposed')];
      item.data = original; paintMemory(panel);
      return result;
    })()""")
    self.assertEqual(result,['1· 1 proposed','My proposal.',2,False])
    self.assertEqual(c.console_problems(),[])

  def test_project_memory_task_click_across_empty_response(self):
    pid, conv = self.board.project_id, self.board.task_conv
    for width in (1440,390):
      for expand in (False,True):
        with self.subTest(width=width,expand=expand):
          c = Chrome().open_page(width,900 if width==1440 else 844,mobile=width==390)
          pending = self.proxy.qa.hold_next('/api/v1/memory',query_re=f'scope=project&id={pid}')
          try:
            qa_shots._start(c,self.proxy.base)
            self.board_click(c,'[data-tab=projects]')
            self.board_click(c,f'.proj-card[data-project-id="{pid}"] .proj-card-main')
            c.wait_for("!!document.querySelector('.proj-mem-loading')")
            if expand:
              self.board_click(c,'.proj-mem-toggle')
              self.assertEqual(c.eval("document.querySelector('.proj-mem-empty').innerText"),'Loading project memory…')
            selector = f'.proj-detail .task-chat[data-conv-id="{conv}"]'
            qa_shots._ready(c, "!!document.querySelector(" + json.dumps(selector) + ") && S.conn.up")
            c.eval("window.chatButtonUnderTest = document.querySelector(" + json.dumps(selector) + ");"
                   "chatButtonUnderTest.scrollIntoView({block:'center'});"
                   "window.chatPoint=()=>{const r=chatButtonUnderTest.getBoundingClientRect();return [r.x+r.width/2,r.y+r.height/2]}")
            x,y = c.eval('chatPoint()')
            if width==390:
              c.send('Input.dispatchTouchEvent',{'type':'touchStart','touchPoints':[{'x':x,'y':y}]})
            else:
              c.send('Input.dispatchMouseEvent',{'type':'mousePressed','x':x,'y':y,'button':'left','clickCount':1})
            pending.set()
            c.wait_for("!!document.querySelector('.proj-memory .meter')")
            self.assertAlmostEqual(c.eval('chatPoint()[1]'),y,delta=1)
            if width==390:
              c.send('Input.dispatchTouchEvent',{'type':'touchEnd','touchPoints':[]})
            else:
              c.send('Input.dispatchMouseEvent',{'type':'mouseReleased','x':x,'y':y,'button':'left','clickCount':1})
            c.wait_for(f"currentTab()==='chats' && S.msgsConvId==={conv}")
          finally:
            pending.set()
            c.close()

  def test_project_memory_keyboard_retry_focus(self):
    c = Chrome().open_page(1440,900)
    self.addCleanup(c.close)
    qa_shots._start(c,self.proxy.base)
    self.board_click(c,'[data-tab=projects]')
    first = self.proxy.qa.fail_held('/api/v1/memory')
    self.addCleanup(first.set)
    first.set()
    self.board_click(c,f'.proj-card[data-project-id="{self.board.project_id}"] .proj-card-main')
    c.wait_for("!!document.querySelector('.proj-mem-retry')")
    second = self.proxy.qa.fail_held('/api/v1/memory')
    self.addCleanup(second.set)
    c.eval("window.retry = document.querySelector('.proj-mem-retry'); retry.focus()")
    self.press(c,'Enter','Enter',13,'\r')
    c.wait_for("retry.getAttribute('aria-disabled') === 'true' && document.activeElement===retry")
    second.set()
    c.wait_for("retry.getAttribute('aria-disabled') === 'false' && document.activeElement===retry")
    self.press(c,'Enter','Enter',13,'\r')
    c.wait_for("!!document.querySelector('.proj-memory .meter') && document.activeElement.matches('.proj-mem-toggle')")

  def test_project_memory_error_retry_navigation_and_guest(self):
    board = self.board
    path = '/api/v1/memory'
    project = board.project_id
    people = board.seed_guests()
    other = people['partial_project']['id']
    owner = board.owner
    for pid, body in ((project,'First project only.'),(other,'Second project only.')):
      owner.call('POST',path,{'scope':'project','project_id':pid,'body':body})
    c = Chrome().open_page(1440,900)
    self.addCleanup(c.close)
    qa_shots._start(c,self.proxy.base)
    def requests(proxy):
      return [row for row in proxy.qa.log if row['path']==path]
    self.assertEqual(requests(self.proxy),[])
    self.board_click(c,'[data-tab=projects]')
    failing = self.proxy.qa.fail_held(path)
    self.addCleanup(failing.set)
    def choose(pid):
      self.board_click(c,f'.proj-card[data-project-id="{pid}"] .proj-card-main')
    choose(project)
    c.wait_for("document.querySelector('.proj-mem-loading')?.textContent === 'Loading project memory…'")
    failing.set()
    c.wait_for("!!document.querySelector('.proj-mem-retry')")
    old = self.proxy.qa.hold_next(path,query_re=f'scope=project&id={project}')
    self.addCleanup(old.set)
    self.board_click(c,'.proj-mem-retry')
    c.wait_for("document.querySelector('.proj-mem-retry')?.getAttribute('aria-disabled') === 'true'")
    choose(other)
    c.wait_for("document.querySelector('.proj-mem-text')?.textContent === 'Second project only.'")
    old.set()
    self.assertFalse(c.eval("document.querySelector('.proj-memory').innerText.includes('First project only.')"))
    choose(project)
    c.wait_for("document.querySelector('.proj-mem-text')?.textContent === 'First project only.'")
    c.eval("document.querySelector('.proj-mem-toggle').click(); showLogin()")
    self.assertTrue(c.eval("S.memoryCollapsed.size===0 && !document.querySelector('.proj-memory')"))
    proxy = QAProxy(board,browser_auth=True)
    self.addCleanup(proxy.close)
    g = self.guest_browser(proxy.base,390,844,'dark')
    self.board_signin(g,'alice')
    self.board_click(g,'[data-tab=projects]')
    self.board_click(g,f'.proj-card[data-project-id="{project}"] .proj-card-main')
    g.wait_for("!!document.querySelector('.proj-detail .proj-head')")
    self.assertFalse(g.eval("!!document.querySelector('.proj-memory')"))
    self.assertEqual(requests(proxy),[])

  def test_members_drawer_and_picker_layout(self):
    self.board.seed_guests()
    project = next(p for p in self.board.owner.call('GET', '/api/v1/projects')['projects'] if p['id'] == self.board.project_id)
    task = next(t for t in project['tasks'] if t['title'] == 'CSP style-src-attr')
    pid, tid = project['id'], task['id']
    for width in (1440, 960, 390, 320):
      for theme in (('light', 'dark') if width != 320 else ('dark',)):
        with self.subTest(width=width, theme=theme):
          c = Chrome().open_page(width, 900 if width == 1440 else 844, mobile=width < 600)
          try:
            c.send('Emulation.setEmulatedMedia', {'features':[{'name':'prefers-color-scheme','value':theme}]})
            qa_shots._start(c, self.proxy.base)
            def capture(name):
              out = os.environ.get('LYRA_MEMBER_SHOTS')
              if out and width != 320:
                Path(out).mkdir(parents=True,exist_ok=True)
                c.screenshot(Path(out) / f'{width}-{theme}-{name}.png')
            def drawer(conv, header=False):
              c.eval(f"openConv({conv}, {{user:true}})")
              c.wait_for(f"S.msgsConvId === {conv}")
              if header:
                if width >= 480:
                  self.assertTrue(c.eval('''(() => {
                    const badge = document.querySelector('.gs-btn .avatar[data-role="consul"] .avatar-role');
                    return badge && getComputedStyle(badge).display === 'none' &&
                      badge.closest('.avatar').dataset.tip.includes('Consul');
                  })()'''))
                capture('project-header')
              self.board_click(c, '.gs-mobile' if width < 480 else '.gs-btn')
              c.wait_for("document.querySelector('#members-drawer').open && !!document.querySelector('.drawer-row-top')")
              c.eval("new Promise(resolve=>setTimeout(resolve,220))")
            def fits(sel):
              self.assertTrue(c.eval("(()=>{const e=document.querySelector(" + json.dumps(sel) +
                   ");return e.scrollWidth<=e.clientWidth+1})()"), sel)
            drawer(project['conversation_id'], header=True)
            c.wait_for("document.querySelector('#members-body').textContent.includes('Guests with access')")
            self.assertEqual(c.eval("document.querySelectorAll('#members-body [role=radio][aria-checked=true]').length"),1)
            self.assertEqual(c.eval("Math.round(document.querySelector('#members-drawer').getBoundingClientRect().width)"),
                             384 if width >= 1280 else 360 if width >= 600 else width)
            fits('#members-body')
            capture('project-drawer')
            self.board_click(c,'#members-close')
            c.wait_for("!document.querySelector('#members-drawer').open")
            drawer(task['conversation_id'])
            self.assertTrue(c.eval("document.querySelector('#members-body').textContent.includes('Also in this chat')"))
            self.board_click(c,'#members-add')
            tray = f'#members-body [data-member-id="{self.board.ids["gem"]}"] [data-control="tray"]'
            self.board_click(c,tray)
            fits('#members-body')
            capture('task-drawer')
            self.board_click(c,tray)
            self.board_click(c,'#members-add')
            self.board_click(c,'#members-body .is-lead [data-control=remove]')
            self.assertTrue(c.eval("document.querySelector('.drawer-prompt').textContent.includes('Pick a new leader')"))
            if width < 600:
              self.assertGreaterEqual(c.eval("document.querySelector('.prompt-cancel').offsetHeight"),44)
              capture('leader-handoff')
            self.board_key(c,'Escape',27)
            c.wait_for("!document.querySelector('.drawer-prompt') && document.querySelector('#members-drawer').open",timeout=4)
            self.board_key(c,'Escape',27)
            c.wait_for("!document.querySelector('#members-drawer').open",timeout=4)
            c.eval(f"window.pickProject=projectById({pid});window.pickTask=pickProject.tasks.find(t=>t.id==={tid})")
            for kind, editing in [('task',False),('task',True),('project',False),('project',True)]:
              if kind == 'task':
                c.eval("openTaskDialog(pickProject,"+('pickTask' if editing else 'null')+")")
              else:
                c.eval("openProjectDialog("+('pickProject' if editing else 'null')+")")
              root = '#tf-assignees' if kind == 'task' else '#pf-members'
              if not editing:
                c.eval("document.getElementById(" + ("'tf-title'" if kind == 'task' else "'pf-name'") +
                       ").value = " + json.dumps('Review release notes' if kind == 'task' else 'Release planning'))
                for handle in ('gem','dario'):
                  self.board_click(c, root + f' .pick[data-agent-id="{self.board.ids[handle]}"]')
                if kind == 'task':
                  self.assertEqual(c.eval("document.querySelector('#tf-assignees .is-lead .pick-name').textContent"),'Gem')
                else:
                  self.board_click(c, root + f' .member-chip[data-agent-id="{self.board.ids["dario"]}"] .lead-radio')
              fits(root)
              self.assertFalse(c.eval("!!document.querySelector(" + json.dumps(root+' input[type=checkbox]') + ")"))
              capture(('edit-' if editing else 'new-') + kind)
              c.eval("document.querySelector('dialog[open]').close()")
            self.assertEqual(c.console_problems(),[])
          finally:
            c.close()

  def test_mobile_candidate_rows_contain_wrapped_badges_and_scroll_to_last_tile(self):
    measure = """(() => {
      const grid = document.querySelector('#pf-members .member-grid');
      const tiles = Array.from(grid.querySelectorAll('.pick'));
      const boxes = tiles.map(el => el.getBoundingClientRect());
      const outside = [], overlaps = [], wrapped = [];
      tiles.forEach((tile,i) => {
        const rect = boxes[i];
        const pills = Array.from(tile.querySelectorAll('.load-pill'));
        const tops = new Set();
        for (const pill of pills) {
          const b = pill.getBoundingClientRect();
          tops.add(Math.round(b.top));
          if (b.top < rect.top-1 || b.bottom > rect.bottom+1 || b.left < rect.left-1 || b.right > rect.right+1)
            outside.push([tile.dataset.agentId,pill.textContent,Math.round(b.bottom-rect.bottom)]);
        }
        if (tops.size > 1) wrapped.push(tile.dataset.agentId);
        for (let j=0; j<i; j++) {
          const other=boxes[j];
          if (rect.left < other.right-1 && other.left < rect.right-1 &&
              rect.top < other.bottom-1 && other.top < rect.bottom-1) overlaps.push([j,i]);
        }
      });
      return {outside,overlaps,wrapped,count:tiles.length,height:grid.clientHeight,
              content:grid.scrollHeight,offset:grid.scrollTop,
              lastVisible:boxes[boxes.length-1].bottom <= grid.getBoundingClientRect().bottom+1};
    })()"""
    for width in (390,320):
      with self.subTest(width=width):
        c = Chrome().open_page(width,844,mobile=True)
        try:
          qa_shots._start(c,self.proxy.base)
          c.eval('openProjectDialog(null)')
          for handle in ('gem','dario'):
            self.board_click(c,f'#pf-members .pick[data-agent-id="{self.board.ids[handle]}"]')
          before = c.eval(measure)
          self.assertGreaterEqual(before['count'],5)
          self.assertEqual(before['outside'],[])
          self.assertEqual(before['overlaps'],[])
          self.assertLessEqual(before['height'],152)
          self.assertGreater(before['content'],before['height'])
          if width == 390:
            self.assertTrue(before['wrapped'])
          c.eval("const grid=document.querySelector('#pf-members .member-grid'); grid.scrollTop=grid.scrollHeight")
          after = c.eval(measure)
          self.assertGreater(after['offset'],0)
          self.assertTrue(after['lastVisible'])
          self.assertEqual(after['outside'],[])
          self.assertEqual(after['overlaps'],[])
        finally:
          c.close()

  def test_members_drawer_live_org_read_receipts(self):
    owner = self.board.owner
    agent = self.board.agents['gem']
    pid = self.board.ids['gem']
    project = owner.call('POST', '/api/v1/projects', {'name':'Reading', 'member_ids':[pid]})['project']
    cid = project['conversation_id']
    screens = []
    for width, height, theme in ((390, 844, 'dark'), (1440, 900, 'light')):
      c = Chrome().open_page(width, height, mobile=width < 480)
      self.addCleanup(c.close)
      c.send('Emulation.setEmulatedMedia', {'features':[{'name':'prefers-color-scheme','value':theme}]})
      qa_shots._start(c, self.proxy.base)
      c.eval(f"openConv({cid},{{user:true}})")
      c.wait_for(f"S.msgsConvId === {cid}")
      self.board_click(c, '.gs-mobile' if width < 480 else '.gs-btn')
      c.wait_for("document.querySelector('#members-drawer').open", timeout=5)
      screens.append(c)

    field = f"document.querySelector('#members-body [data-member-id=\"{pid}\"] .member-memory')"
    def check(label, tip, warn):
      for screen in screens:
        screen.wait_for(f"{field}?.textContent === " + json.dumps('Org memory · ' + label), timeout=10)
        self.assertTrue(screen.eval(f"{field}.dataset.tip.startsWith(" + json.dumps(tip) + ")"))
        self.assertEqual(screen.eval(f"{field}.classList.contains('behind')"), warn)
        self.assertTrue(screen.eval("document.querySelector('#members-body').scrollWidth <= document.querySelector('#members-body').clientWidth"))

    current = agent.call('GET','/api/v1/memory/snapshot')['revision']
    check(f'Unread (r{current})', 'No org memory confirmation yet', True)
    agent.call('POST','/api/v1/memory/read',{'scope':'org','revision':current})
    check(f'Read r{current}', f'Confirmed r{current} ', False)
    owner.call('POST','/api/v1/memory',{'scope':'org','body':'Updated notebook for drawer check.'})
    check(f'Behind (read r{current} of r{current+1})', f'Confirmed r{current} ', True)
    agent.call('POST','/api/v1/memory/read',{'scope':'org','revision':current+1})
    check(f'Read r{current+1}', f'Confirmed r{current+1} ', False)

  def test_reopened_project_and_task_drawers_keep_handoff_and_status_actions(self):
    owner, ids = self.board.owner, self.board.ids
    team = [ids['dario'],ids['gem']]
    project = owner.call('POST','/api/v1/projects',{'name':'Reopen QA','member_ids':team,
                                                    'pm_principal_id':ids['dario']})['project']
    task = owner.call('POST',f"/api/v1/projects/{project['id']}/tasks",{
      'title':'Reopen task','assignee_ids':team,'leader_principal_id':ids['dario']})['task']
    for group, prompt in ((project,'Pick a new PM'),(task,'Pick a new leader')):
      with self.subTest(group=group['conversation_id']):
        c = Chrome().open_page(1440,900)
        self.addCleanup(c.close)
        qa_shots._start(c,self.proxy.base)
        cid = group['conversation_id']
        c.eval(f"openConv({cid},{{user:true}})")
        c.wait_for(f"S.msgsConvId === {cid}")
        for opening in (1,2):
          self.board_click(c,'.gs-btn')
          c.wait_for("document.querySelector('#members-drawer').open",timeout=3)
          c.eval("Promise.all(document.querySelector('#members-drawer').getAnimations().map(a=>a.finished))")
          self.board_click(c,'#members-body .is-lead [data-control=remove]')
          self.assertIn(prompt,c.eval("document.querySelector('.drawer-prompt')?.textContent || ''"),opening)
          self.board_click(c,'.prompt-cancel')
          tray = f'#members-body [data-member-id="{ids["gem"]}"] [data-control=tray]'
          self.board_click(c,tray)
          self.assertTrue(c.eval("document.querySelector('.drawer-actions button')?.getAttribute('aria-label') === 'Message Gem'"),opening)
          self.board_click(c,tray)
          self.assertFalse(c.eval("!!document.querySelector('.drawer-actions')"),opening)
          self.board_click(c,'#members-close')
          c.wait_for("!document.querySelector('#members-drawer').open && document.activeElement.matches('.gs-btn')",timeout=3)
        self.assertEqual(c.console_problems(),[])

  def test_member_drawer_atomic_handoffs_and_guest_scope(self):
    owner = self.board.owner
    fixture = self.board.seed_guests()
    project = next(p for p in owner.call('GET','/api/v1/projects')['projects'] if p['id']==self.board.project_id)
    task = next(t for t in project['tasks'] if t['title']=='CSP style-src-attr')
    c = Chrome().open_page(1440,900)
    self.addCleanup(c.close)
    qa_shots._start(c,self.proxy.base)
    c.eval(f"openConv({task['conversation_id']},{{user:true}})")
    c.wait_for(f"S.msgsConvId === {task['conversation_id']}")
    c.eval("document.querySelector('.gs-btn').focus()")
    self.board_key(c,'m',77)
    c.wait_for("document.querySelector('#members-drawer').open")
    c.eval("Promise.all(document.querySelector('#members-drawer').getAnimations().map(a=>a.finished))")
    self.board_key(c,'Tab',9)
    self.assertTrue(c.eval("document.querySelector('#members-drawer').contains(document.activeElement)"))
    self.board_key(c,'ArrowDown',40)
    self.assertTrue(c.eval("document.activeElement.matches('.is-lead .lead-radio')"))
    self.board_click(c,'#members-body .is-lead [data-control=remove]')
    self.board_click(c,'.drawer-prompt .handoff-choice')
    c.wait_for("document.querySelector('#members-live').textContent.includes('removed')")
    updated = next(t for p in owner.call('GET','/api/v1/projects')['projects'] for t in p['tasks'] if t['id'] == task['id'])
    self.assertEqual(([a['id'] for a in updated['assignees']],updated['leader_principal_id']),
                     ([self.board.ids['gem']],self.board.ids['gem']))
    self.assertTrue(c.eval("document.querySelector('#members-body .is-lead [data-control=remove]').disabled"))
    self.board_click(c,'#members-close')
    c.wait_for("document.activeElement.matches('.gs-btn')")
    # The task-only guest sees the shared roster and no controls or private agent state.
    proxy = QAProxy(self.board,browser_auth=True)
    self.addCleanup(proxy.close)
    guest = self.guest_browser(proxy.base,390,844,'dark')
    self.board_signin(guest,'alice')
    cid = fixture['task']['conversation_id']
    guest.eval(f"openConv({cid},{{user:true}})")
    guest.wait_for(f"S.msgsConvId === {cid}")
    self.board_click(guest,'.gs-mobile')
    guest.wait_for("document.querySelector('#members-drawer').open")
    self.assertTrue(guest.eval("document.querySelector('#members-add').hidden"))
    self.assertFalse(guest.eval("!!document.querySelector('#members-body [data-control],#members-body .avatar-status,#members-body .member-work')"))
    self.board.agents['gem'].call('POST',f'/api/v1/conversations/{cid}/messages',{'body':'A shared update'})
    guest.wait_for("document.querySelector('#messages').textContent.includes('A shared update')")
    self.assertTrue(guest.eval("document.querySelector('#members-drawer').open"))
    gid = fixture['people']['alice'][1]['principal_id']
    owner.call('PATCH',f'/api/v1/admin/guests/{gid}',{'project_ids':[],'task_ids':[]})
    guest.wait_for("!document.querySelector('#members-drawer').open",timeout=8)

  def test_project_pm_removal_previews_server_promotion_and_preserves_new_members(self):
    owner = self.board.owner
    ids = self.board.ids
    team = [ids[handle] for handle in ('dario','claude','gem')]
    project = owner.call('POST','/api/v1/projects',{'name':'Promotion QA','member_ids':team,
                                                   'pm_principal_id':ids['dario']})['project']
    path = f"/api/v1/projects/{project['id']}"
    task = owner.call('POST',path+'/tasks',{'title':'Coordinate review','assignee_ids':team,
                                            'leader_principal_id':ids['dario']})['task']
    c = Chrome().open_page(1440,900)
    self.addCleanup(c.close)
    qa_shots._start(c,self.proxy.base)
    c.eval(f"openConv({project['conversation_id']},{{user:true}})")
    c.wait_for(f"S.msgsConvId === {project['conversation_id']}")
    self.board_click(c,'.gs-btn')
    c.eval("Promise.all(document.querySelector('#members-drawer').getAnimations().map(a=>a.finished))")
    remove = '#members-body .is-lead [data-control=remove]'
    self.board_click(c,remove)
    successor = min((p for p in project['members'] if p['id'] != ids['dario']), key=lambda p:p['id'])
    preview = c.eval("document.querySelector('.drawer-prompt').textContent")
    self.assertIn(f"#{task['id']}", preview)
    self.assertIn(successor['display_name']+' will become its leader.',preview)
    self.assertIn('Choose a new leader first',preview)
    # A second editor adds an unrelated member between the preview and confirmation.
    owner.call('PATCH',path,{'member_ids':team+[ids['kimi']]})
    self.board_click(c,'.drawer-prompt [aria-label="Choose Gem"]')
    c.wait_for("document.querySelector('#members-live').textContent.includes('removed')")
    def snapshot():
      return next(p for p in owner.call('GET','/api/v1/projects')['projects'] if p['id']==project['id'])
    result = snapshot()
    self.assertEqual(result['pm_principal_id'],ids['gem'])
    self.assertEqual({p['id'] for p in result['members']},{ids['gem'],ids['claude'],ids['kimi']})
    self.assertEqual(result['tasks'][0]['leader_principal_id'],successor['id'])
    # Select the other PM removal path and explicitly keep the project without a manager.
    self.board_click(c,remove)
    self.board_click(c,'.drawer-prompt [aria-label="Remove with no PM"]')
    c.wait_for("document.querySelector('#members-subtitle').textContent.includes('no manager')")
    result = snapshot()
    self.assertIsNone(result['pm_principal_id'])
    self.assertEqual({p['id'] for p in result['members']},{ids['claude'],ids['kimi']})

  def test_live_removal_preview_refreshes_when_only_a_non_successor_changes(self):
    owner, ids = self.board.owner, self.board.ids
    next_id, extra_id = sorted([ids['claude'],ids['gem']])
    team = [ids['dario'],next_id,extra_id]
    p = owner.call('POST','/api/v1/projects',{'name':'Live removal QA','member_ids':team,
                                                'pm_principal_id':ids['dario']})['project']
    task = owner.call('POST',f"/api/v1/projects/{p['id']}/tasks",{
      'title':'Live task','assignee_ids':team[:2],'leader_principal_id':ids['dario']})['task']
    c = Chrome().open_page(1440,900)
    self.addCleanup(c.close)
    qa_shots._start(c,self.proxy.base)
    c.eval(f"openConv({p['conversation_id']},{{user:true}})")
    c.wait_for(f"S.msgsConvId === {p['conversation_id']}")
    self.board_click(c,'.gs-btn')
    c.eval("Promise.all(document.querySelector('#members-drawer').getAnimations().map(a=>a.finished))")
    self.board_click(c,'#members-body .is-lead [data-control=remove]')
    preview = c.eval("document.querySelector('.drawer-prompt').textContent")
    owner.call('PATCH',f"/api/v1/tasks/{task['id']}",{'assignee_ids':team,
               'leader_principal_id':ids['dario'],'expected_version':task['version']})
    c.wait_for(f"projectById({p['id']}).tasks[0].assignees.length === 3")
    self.assertEqual(c.eval("document.querySelector('.drawer-prompt').textContent"),preview)
    self.board_click(c,'.drawer-prompt [aria-label="Choose Gem"]')
    c.wait_for("document.querySelector('#members-live').textContent.includes('removed') || "
               "document.querySelector('#members-notice').textContent")
    self.assertEqual(c.eval("document.querySelector('#members-notice').textContent"),'')
    project = next(x for x in owner.call('GET','/api/v1/projects')['projects'] if x['id']==p['id'])
    self.assertEqual(project['pm_principal_id'],ids['gem'])
    self.assertEqual(project['tasks'][0]['leader_principal_id'],next_id)
    self.assertEqual({m['id'] for m in project['tasks'][0]['assignees']},{next_id,extra_id})

  def test_project_removal_can_handoff_first_and_links_sole_tasks(self):
    owner, ids = self.board.owner, self.board.ids
    team = [ids[h] for h in ('dario','gem','claude')]
    p = owner.call('POST','/api/v1/projects',{'name':'Handoff QA','member_ids':team})['project']
    endpoint = f"/api/v1/projects/{p['id']}/tasks"
    shared = owner.call('POST',endpoint,{'title':'Shared work','assignee_ids':team,
                                          'leader_principal_id':ids['dario']})['task']
    sole = owner.call('POST',endpoint,{'title':'Sole work','assignee_ids':[ids['dario']]})['task']
    c = Chrome().open_page(1440,900)
    self.addCleanup(c.close)
    qa_shots._start(c,self.proxy.base)
    c.eval(f"openConv({p['conversation_id']},{{user:true}})")
    c.wait_for(f"S.msgsConvId === {p['conversation_id']}")
    self.board_click(c,'.gs-btn')
    c.eval("Promise.all(document.querySelector('#members-drawer').getAnimations().map(a=>a.finished))")
    self.board_click(c,f'[data-member-id="{ids["dario"]}"] [data-control=remove]')
    edit_sole = f'.drawer-prompt [aria-label="Edit task #{sole["id"]}"]'
    self.assertTrue(c.eval("!!document.querySelector("+json.dumps(edit_sole)+")"))
    self.assertFalse(c.eval("!!document.querySelector(" + json.dumps('.drawer-prompt [aria-label="Confirm removal"]') + ")"))
    self.board_click(c,f'.drawer-prompt [aria-label="Choose a new leader first for #{shared["id"]}"]')
    # Pick the other successor, rather than the server's default for project-member removal.
    alternative = max((p for p in shared['assignees'] if p['id']!=ids['dario']),key=lambda p:p['id'])
    self.board_click(c,f'.drawer-prompt [aria-label="Choose {alternative["display_name"]}"]')
    c.wait_for("document.querySelector('#members-heading').textContent.includes('Project members') && "
               "document.querySelector('#members-live').textContent.includes('task leader')")
    result = next(item for item in owner.call('GET','/api/v1/projects')['projects'] if item['id']==p['id'])
    self.assertEqual({m['id'] for m in result['members']},set(team))
    saved = next(t for t in result['tasks'] if t['id']==shared['id'])
    self.assertEqual((saved['leader_principal_id'],{m['id'] for m in saved['assignees']}),(alternative['id'],set(team)))
    self.board_click(c,edit_sole)
    c.wait_for("document.querySelector('#task-dialog').open && !document.querySelector('#members-drawer').open")
    self.assertEqual(c.eval("document.querySelector('#tf-title').value"),'Sole work')
    self.assertTrue(c.eval("document.querySelector('#task-dialog').contains(document.activeElement)"))

  def test_task_drawer_conflict_and_edit_picker_require_a_new_choice(self):
    owner, ids = self.board.owner, self.board.ids
    project = next(p for p in owner.call('GET','/api/v1/projects')['projects'] if p['id']==self.board.project_id)
    task = next(t for t in project['tasks'] if t['title']=='CSP style-src-attr')
    c = Chrome().open_page(1440,900)
    self.addCleanup(c.close)
    qa_shots._start(c,self.proxy.base)
    c.eval(f"openConv({task['conversation_id']},{{user:true}})")
    c.wait_for(f"S.msgsConvId === {task['conversation_id']}")
    self.board_click(c,'.gs-btn')
    c.eval("Promise.all(document.querySelector('#members-drawer').getAnimations().map(a=>a.finished))")
    self.board_click(c,'#members-body .is-lead [data-control=remove]')
    path = f"/api/v1/tasks/{task['id']}"
    concurrent = owner.call('PATCH',path,{'expected_version':task['version'],'description':'Concurrent change'})['task']
    self.board_click(c,'.drawer-prompt [aria-label="Choose Gem"]')
    c.wait_for("!!document.querySelector('#members-notice button')")
    self.assertIn('Assignees changed elsewhere',c.eval("document.querySelector('#members-notice').textContent"))
    self.board_click(c,'#members-notice button')
    c.wait_for("!document.querySelector('#members-notice button') && !document.querySelector('.drawer-prompt')")
    self.assertEqual(c.eval("Number(document.querySelector('#members-body .is-lead').dataset.memberId)"), ids['dario'])
    self.board_click(c,'#members-close')
    c.wait_for("!document.querySelector('#members-drawer').open")
    c.eval(f"openTaskDialog(projectById({project['id']}), projectById({project['id']}).tasks.find(t=>t.id==={task['id']}))")
    self.board_click(c,'#tf-assignees .is-lead .chip-remove')
    self.assertTrue(c.eval("document.querySelector('#tf-submit').disabled"))
    self.assertIn('Choose a new leader',c.eval("document.querySelector('#tf-assignees .picker-hint').textContent"))
    self.board_click(c,'#tf-assignees .member-chip .lead-radio')
    self.assertFalse(c.eval("document.querySelector('#tf-submit').disabled"))
    owner.call('PATCH',path,{'expected_version':concurrent['version'],'leader_principal_id':ids['gem']})
    self.board_click(c,'#tf-submit')
    c.wait_for("!document.querySelector('#tf-conflict').hidden")
    self.board_click(c,'#tf-use-latest')
    self.assertEqual(c.eval("document.querySelectorAll('#tf-assignees .member-chip').length"),2)
    self.assertEqual(c.eval("document.querySelector('#tf-assignees .is-lead .pick-name').textContent"),'Gem')
    problems = c.console_problems()
    self.assertEqual(len(problems),2,problems)
    self.assertTrue(all('409 (Conflict)' in issue and (path + ']') in issue for issue in problems),problems)

  def test_task_picker_and_mentions_sort_by_load_with_hot_warning(self):
    owner = self.board.owner
    gem_id = self.board.ids['gem']
    luna = self.board.join('luna', 'Luna', 'mac-mini.local', 'openai',
                           status={'model': 'GPT-6.2', 'busy': False})
    luna_id = luna.pid
    # Make gem clearly hot (busy + >=3 waiting messages) while luna is idle with 0 tasks/waiting.
    for i in range(4):
      owner.call('POST', '/api/v1/messages', {'to': 'gem', 'body': f'backlog item {i}'})
    proj = owner.call('POST', '/api/v1/projects', {
      'name': 'Load Balance UI QA',
      'member_ids': [gem_id, luna_id],
      'pm_principal_id': luna_id,
    })['project']
    proj_cid = proj['conversation_id']

    chrome = Chrome().open_page(1440, 900)
    self.addCleanup(chrome.close)
    qa_shots._start(chrome, self.proxy.base)
    chrome.wait_for("!!document.querySelector('#live.on')", timeout=8)
    chrome.eval(f"openConv({proj_cid})")
    chrome.wait_for(f"S.msgsConvId === {proj_cid}", timeout=8)

    # Opening New Task dialog sorts idle least-loaded assignee ahead of hot gem and shows Hot queue badge.
    chrome.eval(f"openTaskDialog(projectById({proj['id']}), null)")
    chrome.wait_for("document.querySelectorAll('#tf-assignees .pick').length === 2", timeout=8)
    picks = chrome.eval("""[...document.querySelectorAll('#tf-assignees .pick')].map((el) => ({
      id: Number(el.dataset.agentId),
      hot: el.dataset.loadHot,
      text: el.textContent,
    }))""")
    self.assertEqual([p['id'] for p in picks], [luna_id, gem_id])
    self.assertEqual((picks[0]['hot'], picks[1]['hot']), ('0', '1'))
    self.assertIn('idle', picks[0]['text'])
    self.assertIn('Hot queue', picks[1]['text'])
    chrome.eval("document.getElementById('task-dialog').close()")

    # Typing '@' in group composer sorts idle luna ahead of hot gem and renders live load pills.
    chrome.eval("""(() => {
      const ta = document.getElementById('compose-body');
      ta.focus();
      ta.value = '@';
      ta.setSelectionRange(1, 1);
      ta.dispatchEvent(new Event('input', { bubbles: true }));
    })()""")
    chrome.wait_for("!document.getElementById('mention-list').hidden && document.querySelectorAll('#mention-list .mention-item').length >= 2", timeout=8)
    mentions = chrome.eval("""[...document.querySelectorAll('#mention-list .mention-item')].map((el) => ({
      handle: el.dataset.handle,
      text: el.textContent,
    }))""")
    self.assertEqual([m['handle'] for m in mentions], ['luna', 'gem'])
    self.assertIn('idle', mentions[0]['text'])
    self.assertIn('Hot queue', mentions[1]['text'])
    self.assertEqual(chrome.console_problems(), [])


if __name__ == '__main__':
  unittest.main()
