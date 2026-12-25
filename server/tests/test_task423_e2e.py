"""Headless Chromium E2E tests for Task #423:
Inline comment polish (no inner textarea focus box-shadow, 6-state ::highlight()
rules with zero double underlines, resting-only link override, nested cross-color
fill + -under line, innermost-first hover/click with Back chooser, same-color -deep
overlap, and live draft highlight lifecycle on desktop and phone).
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
from cdp import CHROME_REQUIRED, Chrome, find_chrome  # noqa: E402


COLORS = ('amber', 'peach', 'rose', 'lilac', 'sky', 'mint')


def _press(c, key, code, vk, modifiers=0):
  for typ in ('keyDown', 'keyUp'):
    c.send('Input.dispatchKeyEvent', {
      'type': typ,
      'key': key,
      'code': code,
      'windowsVirtualKeyCode': vk,
      'nativeVirtualKeyCode': vk,
      'modifiers': modifiers,
    })


def _move_to(c, x, y):
  c.send('Input.dispatchMouseEvent', {'type': 'mouseMoved', 'x': x, 'y': y})


def _click_at(c, x, y):
  _move_to(c, x, y)
  c.send('Input.dispatchMouseEvent', {'type': 'mousePressed', 'x': x, 'y': y, 'button': 'left', 'clickCount': 1})
  c.send('Input.dispatchMouseEvent', {'type': 'mouseReleased', 'x': x, 'y': y, 'button': 'left', 'clickCount': 1})


def _click_el(c, selector):
  pt = c.eval(f"""(() => {{
    const el = document.querySelector({json.dumps(selector)});
    if (!el) return null;
    el.scrollIntoView({{ block: 'center', inline: 'nearest' }});
    const r = el.getBoundingClientRect();
    return {{ x: r.left + r.width / 2, y: r.top + r.height / 2 }};
  }})()""")
  assert pt is not None, f'element not found: {selector}'
  _click_at(c, pt['x'], pt['y'])
  return pt


def _set_value(c, selector, value):
  ok = c.eval(f"""(() => {{
    const el = document.querySelector({json.dumps(selector)});
    if (!el) return false;
    el.focus();
    const desc = Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value');
    desc.set.call(el, {json.dumps(value)});
    el.dispatchEvent(new Event('input', {{ bubbles: true }}));
    return true;
  }})()""")
  assert ok, f'textarea not found: {selector}'


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task423InlineCommentPolishE2E(unittest.TestCase):
  """Real headless Chromium E2E tests for Task #423."""

  @classmethod
  def setUpClass(cls):
    if not find_chrome():
      raise RuntimeError(CHROME_REQUIRED)

  def setUp(self):
    self.home = board.SeededBoard()
    self.addCleanup(self.home.close)
    self.home.seed()
    self.cid = self.home.task_conv
    self.other_cid = self.home.owner.call('POST', '/api/v1/conversations/direct', {
      'to': self.home.agents['dario'].pid,
    })['conversation']['id'] if False else self.home.owner.call(
      'POST', '/api/v1/messages', {'to': self.home.agents['dario'].pid, 'body': 'Second chat message'}
    )['message']['conversation_id']

  def _open_page(self, width=1440, height=900, theme='light', touch=False):
    c = Chrome().open_page(width, height, mobile=width < 640 or touch)
    self.addCleanup(c.close)
    c.send('Emulation.setDeviceMetricsOverride', {
      'width': width, 'height': height, 'deviceScaleFactor': 1, 'mobile': width < 640 or touch,
    })
    feats = [{'name': 'prefers-color-scheme', 'value': theme}]
    if touch:
      feats.append({'name': 'pointer', 'value': 'coarse'})
    c.send('Emulation.setEmulatedMedia', {'features': feats})
    c.send('Page.addScriptToEvaluateOnNewDocument', {'source': """
      window.__errs = [];
      window.__csp = [];
      window.addEventListener('error', (e) => window.__errs.push(String(e.message || e.error || e)));
      window.addEventListener('unhandledrejection', (e) => window.__errs.push(String(e.reason || e)));
      document.addEventListener('securitypolicyviolation', (e) => window.__csp.push(e.violatedDirective + ':' + e.blockedURI));
    """})
    name, _, val = self.home.owner.cookie.partition('=')
    c.send('Network.setCookie', {'name': name, 'value': val, 'domain': '127.0.0.1', 'path': '/'})
    c.navigate(self.home.base + '/')
    c.wait_for('!!S.board', timeout=12)
    c.eval(f'document.documentElement.dataset.theme = {json.dumps(theme)}')
    c.eval(f'{{ setTab("chats"); openConv({self.cid}); }}')
    c.wait_for('typeof commentsUI !== "undefined" && !!document.getElementById("messages")', timeout=10)
    return c

  def _assert_clean(self, c):
    res = c.eval('({ errs: window.__errs || [], csp: window.__csp || [] })')
    self.assertEqual(res['errs'], [], f'console/page errors: {res["errs"]}')
    self.assertEqual(res['csp'], [], f'CSP violations: {res["csp"]}')

  def _post_msg(self, body, cid=None):
    return self.home.owner.call(
      'POST', f'/api/v1/conversations/{cid or self.cid}/messages', {'body': body}
    )['message']

  def _post_comment(self, mid, quote_text, body, color='amber'):
    return self.home.owner.call(
      'POST', f'/api/v1/messages/{mid}/comments',
      {'quote_text': quote_text, 'body': body, 'highlight_color': color},
    )['thread']

  def _highlights_snapshot(self, c):
    return c.eval("""(() => {
      const out = {};
      for (const [name, h] of CSS.highlights) {
        if (!name.startsWith('lyra-comment-')) continue;
        out[name] = {
          priority: h.priority,
          texts: [...h].map(r => r.toString()),
          rects: [...h].map(r => {
            const b = r.getBoundingClientRect();
            return { left: b.left, top: b.top, right: b.right, bottom: b.bottom, width: b.width, height: b.height };
          }),
        };
      }
      return out;
    })()""")

  def test_css_highlight_states_and_focused_composer_no_box_shadow(self):
    msg = self._post_msg('Focus box shadow check for inline comment composers.')
    mid = msg['id']
    tid = self._post_comment(mid, 'Focus box shadow', 'First note', 'amber')['id']

    for theme in ('light', 'dark'):
      with self.subTest(theme=theme):
        c = self._open_page(1440, 900, theme=theme)
        c.wait_for(f'!!document.querySelector(\'#messages .msg[data-msg-id="{mid}"] .comment-count\')', timeout=10)

        # Inspect loaded comments.css stylesheet rules.
        css_check = c.eval("""(() => {
          let sheet = null;
          for (const s of document.styleSheets) {
            if (s.href && s.href.includes('comments.css')) { sheet = s; break; }
          }
          if (!sheet) return { found: false };
          const rules = [...sheet.cssRules].map(r => ({ sel: r.selectorText || '', css: r.cssText }));
          const hlRules = rules.filter(r => r.sel.includes('::highlight('));
          const linkRules = rules.filter(r => r.sel.includes('a::highlight('));
          const doubles = hlRules.filter(r => /\\bdouble\\b/i.test(r.css)).map(r => r.css);
          return { found: true, hlRules, linkRules, doubles };
        })()""")
        self.assertTrue(css_check['found'], 'comments.css stylesheet must be loaded')
        self.assertEqual(css_check['doubles'], [], f'unexpected double underline: {css_check["doubles"]}')

        by_sel = {}
        for r in css_check['hlRules']:
          by_sel[r['sel']] = r['css']
          # Task #470 1a: no bare ::highlight(...) selectors may exist in comments.css.
          for part in r['sel'].split(','):
            self.assertFalse(part.strip().startswith('::highlight('), f'bare highlight selector: {r["sel"]}')
        for color in COLORS:
          rest_key = f'.has-hl::highlight(lyra-comment-{color}), .has-hl ::highlight(lyra-comment-{color})'
          self.assertIn(rest_key, by_sel, f'missing {rest_key}')
          rest_css = by_sel[rest_key]
          self.assertIn('1.5px', rest_css)
          self.assertIn('solid', rest_css)
          self.assertIn('text-underline-offset: 2px', rest_css)

          for state, mix, width, style, needs_bg in (
            ('deep', '16%', '1.5px', 'solid', True),
            ('hover', '16%', '2px', 'solid', True),
            ('active', '26%', '2px', 'solid', True),
            ('draft', '26%', '2px', 'dashed', True),
            ('under', None, '1.5px', 'solid', False),
          ):
            key = f'.has-hl::highlight(lyra-comment-{color}-{state}), .has-hl ::highlight(lyra-comment-{color}-{state})'
            self.assertIn(key, by_sel, f'missing {key}')
            css = by_sel[key]
            self.assertIn(width, css, (key, css))
            self.assertIn(style, css, (key, css))
            self.assertIn('text-underline-offset: 2px', css, (key, css))
            if mix:
              self.assertIn(mix, css, (key, css))
            if needs_bg:
              self.assertIn('background-color', css, (key, css))
            else:
              self.assertNotIn('background-color', css, (key, css))

        # Link color override must apply ONLY to the 6 resting highlight names, scoped to .has-hl.
        link_sels = ' '.join(r['sel'] for r in css_check['linkRules'])
        for color in COLORS:
          self.assertIn(f'.has-hl a::highlight(lyra-comment-{color})', link_sels)
          for state in ('deep', 'hover', 'active', 'draft', 'under'):
            self.assertNotIn(f'lyra-comment-{color}-{state}', link_sels)

        # Desktop reply input: box-shadow none + outer .comment-composer:focus-within border changes.
        c.eval(f'commentsUI.openThreadById({mid}, {tid})')
        c.wait_for('!!document.querySelector(".float-shell .comment-reply-input")', timeout=8)
        reply_unfocused = c.eval("""(() => {
          const comp = document.querySelector('.float-shell .comment-composer');
          const ta = comp.querySelector('.comment-reply-input');
          ta.blur();
          return getComputedStyle(comp).borderColor;
        })()""")
        reply_focused = c.eval("""(() => {
          const comp = document.querySelector('.float-shell .comment-composer');
          const ta = comp.querySelector('.comment-reply-input');
          ta.focus();
          return {
            active: document.activeElement === ta,
            boxShadow: getComputedStyle(ta).boxShadow,
            borderColor: getComputedStyle(comp).borderColor,
          };
        })()""")
        self.assertTrue(reply_focused['active'])
        self.assertEqual(reply_focused['boxShadow'], 'none')
        self.assertNotEqual(reply_focused['borderColor'], reply_unfocused)
        _press(c, 'Escape', 'Escape', 27)
        c.wait_for('!document.querySelector(".float-shell")', timeout=6)

        # Desktop draft input: box-shadow none.
        c.eval(f'commentsUI.openCreate({{ messageId: {mid}, quoteText: "inline comment" }})')
        c.wait_for('!!document.querySelector(".float-shell .comment-draft-input")', timeout=6)
        draft_focused = c.eval("""(() => {
          const ta = document.querySelector('.float-shell .comment-draft-input');
          ta.focus();
          return { active: document.activeElement === ta, boxShadow: getComputedStyle(ta).boxShadow };
        })()""")
        self.assertTrue(draft_focused['active'])
        self.assertEqual(draft_focused['boxShadow'], 'none')
        self._assert_clean(c)
        c.close()

        # Phone #comment-sheet-body: box-shadow none.
        mc = self._open_page(390, 844, theme=theme, touch=True)
        mc.wait_for(f'!!document.querySelector(\'#messages .msg[data-msg-id="{mid}"]\')', timeout=10)
        mc.eval(f'commentsUI.openCreate({{ messageId: {mid}, quoteText: "inline comment" }})')
        mc.wait_for('!!document.querySelector("#comment-sheet[open] #comment-sheet-body")', timeout=6)
        sheet_focused = mc.eval("""(() => {
          const ta = document.getElementById('comment-sheet-body');
          ta.focus();
          return { active: document.activeElement === ta, boxShadow: getComputedStyle(ta).boxShadow };
        })()""")
        self.assertTrue(sheet_focused['active'])
        self.assertEqual(sheet_focused['boxShadow'], 'none')
        self._assert_clean(mc)
        mc.close()

  def test_nested_cross_color_overlap_hover_click_back_and_badge_chooser(self):
    msg = self._post_msg('Outer amber quote has inner sky words inside it.')
    mid = msg['id']
    self._post_comment(mid, 'Outer amber quote has inner sky words', 'Outer note', 'amber')
    self._post_comment(mid, 'inner sky', 'Inner note', 'sky')

    c = self._open_page(1440, 900, theme='light')
    card = f'#messages .msg[data-msg-id="{mid}"]'
    c.wait_for(f'!!document.querySelector(\'{card} .comment-count\')', timeout=10)
    c.wait_for('CSS.highlights.has("lyra-comment-amber") && CSS.highlights.has("lyra-comment-sky") && CSS.highlights.has("lyra-comment-amber-under")', timeout=8)

    snap = self._highlights_snapshot(c)
    self.assertEqual(snap['lyra-comment-amber']['priority'], 0)
    self.assertEqual(sorted(snap['lyra-comment-amber']['texts']), sorted(['Outer amber quote has ', ' words']))
    self.assertEqual(snap['lyra-comment-sky']['priority'], 0)
    self.assertEqual(snap['lyra-comment-sky']['texts'], ['inner sky'])
    self.assertEqual(snap['lyra-comment-amber-under']['priority'], 1)
    self.assertEqual(snap['lyra-comment-amber-under']['texts'], ['inner sky'])

    # Scroll message into view and locate center of inner Sky highlight.
    pt = c.eval(f"""(() => {{
      document.querySelector({json.dumps(card)}).scrollIntoView({{ block: 'center' }});
      const r = [...CSS.highlights.get('lyra-comment-sky')][0].getBoundingClientRect();
      return {{ x: r.left + r.width / 2, y: r.top + r.height / 2 }};
    }})()""")

    # Hover inner sky -> sky-hover appears and amber-under disappears.
    _move_to(c, pt['x'], pt['y'])
    c.wait_for('CSS.highlights.has("lyra-comment-sky-hover") && !CSS.highlights.has("lyra-comment-amber-under")', timeout=6)

    # Click inner sky -> opens inner Sky thread directly with Back button.
    _click_at(c, pt['x'], pt['y'])
    c.wait_for('!!document.querySelector(".float-shell .comment-reply-input")', timeout=6)
    c.wait_for('CSS.highlights.has("lyra-comment-sky-active")', timeout=6)
    opened = c.eval("""(() => ({
      swatch: document.querySelector('.float-shell .comment-swatch')?.getAttribute('aria-label'),
      backCount: document.querySelectorAll('.float-shell .comment-back').length,
    }))()""")
    self.assertEqual(opened['swatch'], 'Highlight color: Sky')
    self.assertEqual(opened['backCount'], 1)

    # Back opens 2-item chooser; choosing outer Amber shows full amber-active with no sky cutting through.
    _click_el(c, '.float-shell .comment-back')
    c.wait_for('document.querySelectorAll(".float-shell .comment-choice").length === 2', timeout=6)
    _click_el(c, '.float-shell .comment-choice:first-child')
    c.wait_for('CSS.highlights.has("lyra-comment-amber-active")', timeout=6)
    amber_active = self._highlights_snapshot(c)
    self.assertEqual(''.join(amber_active['lyra-comment-amber-active']['texts']), 'Outer amber quote has inner sky words')
    self.assertEqual(amber_active['lyra-comment-amber-active']['texts'], ['Outer amber quote has ', 'inner sky', ' words'])
    self.assertNotIn('lyra-comment-sky', amber_active)
    self.assertNotIn('lyra-comment-amber-under', amber_active)

    # Close float, click message badge -> still opens chooser directly.
    _press(c, 'Escape', 'Escape', 27)
    c.wait_for('!document.querySelector(".float-shell")', timeout=6)
    _click_el(c, f'{card} .comment-count')
    c.wait_for('document.querySelectorAll(".float-shell .comment-choice").length === 2', timeout=6)
    self.assertEqual(c.eval('document.querySelectorAll(".float-shell .comment-reply-input").length'), 0)
    self._assert_clean(c)

  def test_same_color_overlap_deep_shared_words_only(self):
    msg = self._post_msg('Alpha beta gamma delta epsilon.')
    mid = msg['id']
    self._post_comment(mid, 'Alpha beta gamma delta', 'Outer amber', 'amber')
    self._post_comment(mid, 'beta gamma', 'Inner amber', 'amber')

    c = self._open_page(1440, 900, theme='light')
    c.wait_for(f'!!document.querySelector(\'#messages .msg[data-msg-id="{mid}"] .comment-count\')', timeout=10)
    c.wait_for('CSS.highlights.has("lyra-comment-amber") && CSS.highlights.has("lyra-comment-amber-deep")', timeout=8)
    snap = self._highlights_snapshot(c)
    self.assertEqual(sorted(snap['lyra-comment-amber']['texts']), sorted(['Alpha ', ' delta']))
    self.assertEqual(snap['lyra-comment-amber-deep']['texts'], ['beta gamma'])
    under_keys = [k for k in snap if k.endswith('-under')]
    self.assertEqual(under_keys, [], snap)
    self._assert_clean(c)

  def test_live_draft_highlight_lifecycle_desktop_and_phone(self):
    msg = self._post_msg('Draft highlight spans first phrase and second phrase cleanly.')
    mid = msg['id']
    comment_endpoint = f'/api/v1/messages/{mid}/comments'

    c = self._open_page(1440, 900, theme='light')
    card = f'#messages .msg[data-msg-id="{mid}"]'
    c.wait_for(f'!!document.querySelector({json.dumps(card)})', timeout=10)

    # 1. Open draft -> amber-draft appears immediately.
    c.eval(f'commentsUI.openCreate({{ messageId: {mid}, quoteText: "first phrase" }})')
    c.wait_for('CSS.highlights.has("lyra-comment-amber-draft")', timeout=6)
    self.assertEqual(self._highlights_snapshot(c)['lyra-comment-amber-draft']['texts'], ['first phrase'])

    # 2. Live swatch recolor -> mint-draft replaces amber-draft (no POST).
    _click_el(c, '.float-shell .comment-swatch')
    c.wait_for('!!document.querySelector(".float-shell .comment-swatch-menu [data-color=\\"mint\\"]")', timeout=6)
    _click_el(c, '.float-shell .comment-swatch-menu [data-color="mint"]')
    c.wait_for('CSS.highlights.has("lyra-comment-mint-draft") && !CSS.highlights.has("lyra-comment-amber-draft")', timeout=6)
    self.assertEqual(self._highlights_snapshot(c)['lyra-comment-mint-draft']['texts'], ['first phrase'])

    # 3. Survives message DOM redraw.
    c.eval(f"""(() => {{
      const old = document.querySelector({json.dumps(card)});
      const fresh = old.cloneNode(true);
      old.replaceWith(fresh);
      commentsUI.syncMessageEl(fresh, {{ id: {mid}, comment_threads: [] }});
    }})()""")
    time.sleep(0.1)
    c.wait_for('CSS.highlights.has("lyra-comment-mint-draft") && [...CSS.highlights.get("lyra-comment-mint-draft")][0].startContainer.isConnected', timeout=6)
    self.assertEqual(self._highlights_snapshot(c)['lyra-comment-mint-draft']['texts'], ['first phrase'])

    # 4. Quote switch replaces previous draft highlight.
    c.eval(f'commentsUI.openCreate({{ messageId: {mid}, quoteText: "second phrase" }})')
    c.wait_for('CSS.highlights.has("lyra-comment-amber-draft") && !CSS.highlights.has("lyra-comment-mint-draft")', timeout=6)
    self.assertEqual(self._highlights_snapshot(c)['lyra-comment-amber-draft']['texts'], ['second phrase'])

    # 5. Cancel/close clears draft highlight.
    _press(c, 'Escape', 'Escape', 27)
    c.wait_for('!document.querySelector(".float-shell")', timeout=6)
    c.wait_for('![...CSS.highlights.keys()].some(k => k.endsWith("-draft"))', timeout=6)

    # 6. Chat switch clears all comment highlights including draft (reopening "first phrase" restores its saved mint color).
    c.eval(f'commentsUI.openCreate({{ messageId: {mid}, quoteText: "first phrase" }})')
    c.wait_for('CSS.highlights.has("lyra-comment-mint-draft")', timeout=6)
    c.eval(f'openConv({self.other_cid}, {{ user: true }})')
    c.wait_for(f'S.conv && S.conv.id === {self.other_cid}', timeout=8)
    c.wait_for('![...CSS.highlights.keys()].some(k => k.startsWith("lyra-comment-"))', timeout=6)

    # 7. Switch back, open draft (mint -> sky), type body, Send -> smooth dashed -> solid transition with zero blank frames.
    c.eval(f'openConv({self.cid}, {{ user: true }})')
    c.wait_for(f'!!document.querySelector({json.dumps(card)})', timeout=10)
    c.eval(f'commentsUI.openCreate({{ messageId: {mid}, quoteText: "first phrase" }})')
    c.wait_for('CSS.highlights.has("lyra-comment-mint-draft")', timeout=6)
    _click_el(c, '.float-shell .comment-swatch')
    c.wait_for('!!document.querySelector(".float-shell .comment-swatch-menu [data-color=\\"sky\\"]")', timeout=6)
    _click_el(c, '.float-shell .comment-swatch-menu [data-color="sky"]')
    c.wait_for('CSS.highlights.has("lyra-comment-sky-draft")', timeout=6)
    _set_value(c, '.float-shell .comment-draft-input', 'Saved sky note')
    c.eval("""(() => {
      window.__hlTrace = { running: true, frames: [] };
      const tick = () => {
        if (!window.__hlTrace.running) return;
        const keys = [...CSS.highlights.keys()].filter(k => k.startsWith('lyra-comment-'));
        window.__hlTrace.frames.push(keys);
        requestAnimationFrame(tick);
      };
      requestAnimationFrame(tick);
    })()""")
    _click_el(c, '.float-shell .comment-send-btn')
    c.wait_for('CSS.highlights.has("lyra-comment-sky-active") && !CSS.highlights.has("lyra-comment-sky-draft")', timeout=8)
    trace = c.eval('(() => { window.__hlTrace.running = false; return window.__hlTrace.frames; })()')
    self.assertTrue(any('lyra-comment-sky-draft' in f for f in trace), trace[:10])
    self.assertTrue(any('lyra-comment-sky-active' in f for f in trace), trace[-10:])
    blank_frames = [f for f in trace if not any(k.startswith('lyra-comment-sky') for k in f)]
    self.assertEqual(blank_frames, [], f'unexpected blank frames during send: {trace}')
    # Verify thread actually persisted once.
    threads = self.home.owner.call('GET', f'/api/v1/conversations/{self.cid}/messages?limit=20')['messages']
    saved = [m for m in threads if m['id'] == mid][0].get('comment_threads', [])
    self.assertEqual(len(saved), 1, comment_endpoint)
    self.assertEqual(saved[0]['highlight_color'], 'sky')
    self._assert_clean(c)
    c.close()

    # Phone (390x844): openCreate paints draft highlight immediately, recolors live, clears on cancel.
    mc = self._open_page(390, 844, theme='light', touch=True)
    mc.wait_for(f'!!document.querySelector({json.dumps(card)})', timeout=10)
    mc.eval(f'commentsUI.openCreate({{ messageId: {mid}, quoteText: "second phrase" }})')
    mc.wait_for('!!document.querySelector("#comment-sheet[open]")', timeout=6)
    mc.wait_for('CSS.highlights.has("lyra-comment-amber-draft")', timeout=6)
    self.assertEqual(self._highlights_snapshot(mc)['lyra-comment-amber-draft']['texts'], ['second phrase'])
    _click_el(mc, '#comment-sheet .comment-swatch')
    mc.wait_for('!!document.querySelector("#comment-sheet .comment-swatch-menu [data-color=\\"rose\\"]")', timeout=6)
    _click_el(mc, '#comment-sheet .comment-swatch-menu [data-color="rose"]')
    mc.wait_for('CSS.highlights.has("lyra-comment-rose-draft") && !CSS.highlights.has("lyra-comment-amber-draft")', timeout=6)
    _click_el(mc, '#comment-sheet-cancel')
    mc.wait_for('!document.querySelector("#comment-sheet[open]")', timeout=6)
    mc.wait_for('![...CSS.highlights.keys()].some(k => k.endsWith("-draft"))', timeout=6)
    self._assert_clean(mc)
