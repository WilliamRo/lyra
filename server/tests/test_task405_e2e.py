"""Headless Chromium E2E tests for Task #405:
Move Topbar Favorites Entry into Top-Right Avatar Account Menu (Desktop & Mobile).

Covers (synthetic fixtures only, Owner + Guest, Light & Dark):
  - Zero topbar clipping across 320 / 359 / 360 / 390 / 639 / 640 / 768 / 1280 / 1440px,
    no #fav-open in .topbar, no badge on #guest-identity, 320px Row 1 hit boxes >= 44px.
  - Account menu order (Profile -> Favorites -> API access [Guest only] -> Notifications -> Sign out),
    visual anatomy (full-width .av-card >= 44px, 12px radius, zero backdrop-filter, 16px --warn star
    vs inline --star, semibold label, right-aligned tabular count, chevron), and #fav-open hidden in
    edit, agent-avatar, project-avatar, and pre-board account-only states.
  - Single dialog[open] transition (#avatar-dialog closes before #fav-dialog opens, focus on #fav-close),
    Escape / Close / backdrop click restore focus to #guest-identity (never BODY), message jump retains
    destination focus (#compose-body on desktop, never clobbered back to #guest-identity or BODY),
    project jump never drops focus to BODY, and failed GET /api/v1/favorites clears "Loading…".
  - Counts 0 (hidden), live SSE update while Account menu stays open -> 1 / "Favorites (1)",
    105 -> "99+" / "Favorites (105)", sign-out reset to 0, zero JS/CSP console errors.
"""

import json
import os
from pathlib import Path
import sys
import unittest

TESTS = Path(__file__).resolve().parent
for _p in (TESTS.parent, TESTS, TESTS / 'js'):
  if str(_p) not in sys.path:
    sys.path.insert(0, str(_p))

from cdp import CHROME_REQUIRED, Chrome, find_chrome  # noqa: E402
from qa_board import PASSWORD, QAProxy, SeededBoard  # noqa: E402


def _press(c, key, code, vk, modifiers=0):
  for typ in ('keyDown', 'keyUp'):
    params = {
      'type': typ, 'key': key, 'code': code, 'windowsVirtualKeyCode': vk,
      'nativeVirtualKeyCode': vk, 'modifiers': modifiers,
    }
    if typ == 'keyDown' and key == 'Enter':
      params['text'] = '\r'
      params['unmodifiedText'] = '\r'
    c.send('Input.dispatchKeyEvent', params)


def _click_xy(c, x, y):
  for typ in ('mousePressed', 'mouseReleased'):
    c.send('Input.dispatchMouseEvent', {'type': typ, 'x': x, 'y': y, 'button': 'left', 'clickCount': 1})


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task405FavoritesAccountMenuE2E(unittest.TestCase):

  @classmethod
  def setUpClass(cls):
    if not find_chrome():
      raise RuntimeError(CHROME_REQUIRED)

  def setUp(self):
    self.board = SeededBoard()
    self.addCleanup(self.board.close)
    self.board.seed()
    self.proxy = QAProxy(self.board, browser_auth=True)
    self.addCleanup(self.proxy.close)

  def _click(self, c, selector):
    x, y = c.eval(f"""(() => {{
      const el = document.querySelector({json.dumps(selector)});
      if (!el) throw new Error('missing ' + {json.dumps(selector)});
      el.scrollIntoView({{ block: 'center', inline: 'nearest' }});
      const r = el.getBoundingClientRect();
      return [r.left + r.width / 2, r.top + r.height / 2];
    }})()""")
    _click_xy(c, x, y)

  def _open_signed_in(self, width, height, theme='light', guest=False, path=None):
    mobile = width < 640
    c = Chrome().open_page(width, height, mobile=mobile)
    self.addCleanup(c.close)
    c.send('Emulation.setDeviceMetricsOverride', {
      'width': width, 'height': height, 'deviceScaleFactor': 1, 'mobile': mobile,
    })
    feats = [{'name': 'prefers-color-scheme', 'value': theme}]
    if mobile:
      feats.extend([{'name': 'pointer', 'value': 'coarse'}, {'name': 'hover', 'value': 'none'}])
    c.send('Emulation.setEmulatedMedia', {'features': feats})
    c.send('Page.addScriptToEvaluateOnNewDocument', {'source': """
      window.__errs = [];
      window.__csp = [];
      window.addEventListener('error', (e) => window.__errs.push(String(e.message || e.error || e)));
      window.addEventListener('unhandledrejection', (e) => window.__errs.push(String(e.reason || e)));
      document.addEventListener('securitypolicyviolation', (e) => window.__csp.push(e.violatedDirective + ':' + e.blockedURI));
    """})
    if path is None:
      path = '/guest' if guest else '/'
    c.navigate(self.proxy.base + path)
    c.wait_for("!document.querySelector('#login').hidden && document.activeElement.matches('#login-form input')", timeout=8)
    user = 'alice' if guest else 'owner'
    c.eval(
      "document.querySelector('#login-user').value=" + json.dumps(user)
      + ";document.querySelector('#login-pass').value=" + json.dumps(PASSWORD)
    )
    self._click(c, '#login-submit')
    role = 'guest' if guest else 'owner'
    c.wait_for(
      f"document.body?.dataset?.role === '{role}' && !document.querySelector('#main')?.hidden && "
      "document.querySelector('#live')?.classList.contains('on')",
      timeout=10,
    )
    return c

  def _assert_clean(self, c):
    res = c.eval('({ errs: window.__errs || [], csp: window.__csp || [] })')
    self.assertEqual(res['errs'], [], f'JS errors: {res["errs"]}')
    self.assertEqual(res['csp'], [], f'CSP violations: {res["csp"]}')

  def _open_account(self, c):
    self._click(c, '#guest-identity')
    c.wait_for("$('avatar-dialog').open && $('avatar-dialog').dataset.view === 'account' && !$('fav-open').hidden", timeout=6)

  def _open_favorites(self, c):
    self._open_account(c)
    self._click(c, '#fav-open')
    c.wait_for("$('fav-dialog').open", timeout=6)

  def test_01_topbar_zero_clipping_and_no_fav_or_chip_badge(self):
    c = self._open_signed_in(1440, 900, theme='light', guest=False)
    for width, height in (
      (320, 640), (359, 740), (360, 740), (390, 844), (639, 844),
      (640, 844), (768, 1024), (1280, 800), (1440, 900),
    ):
      mobile = width < 640
      c.send('Emulation.setDeviceMetricsOverride', {
        'width': width, 'height': height, 'deviceScaleFactor': 1, 'mobile': mobile,
      })
      for theme in ('light', 'dark'):
        c.send('Emulation.setEmulatedMedia', {'features': [
          {'name': 'prefers-color-scheme', 'value': theme},
        ]})
        c.wait_for(f"effectiveTheme() === '{theme}'", timeout=4)
        info = c.eval("""(() => {
          const tb = document.querySelector('.topbar');
          const chip = document.getElementById('guest-identity');
          const row1 = ['#qs-open', '#themeToggle', '#guest-identity']
            .map((s) => document.querySelector(s))
            .filter((el) => el && el.offsetHeight > 0)
            .map((el) => {
              const r = el.getBoundingClientRect();
              return { id: el.id, left: r.left, right: r.right, top: r.top, bottom: r.bottom, h: r.height };
            });
          return {
            favInTopbar: !!tb.querySelector('#fav-open'),
            badgeOnChip: !!chip.querySelector('.fav-count, .count-badge'),
            docOverflow: document.documentElement.scrollWidth - innerWidth,
            tbOverflow: tb.scrollWidth - tb.clientWidth,
            row1,
          };
        })()""")
        self.assertFalse(info['favInTopbar'], f'{width} {theme}: {info}')
        self.assertFalse(info['badgeOnChip'], f'{width} {theme}: {info}')
        self.assertLessEqual(info['docOverflow'], 1, f'{width} {theme}: {info}')
        self.assertLessEqual(info['tbOverflow'], 1, f'{width} {theme}: {info}')
        if width == 320:
          self.assertEqual([r['id'] for r in info['row1']], ['qs-open', 'themeToggle', 'guest-identity'], info)
          for r in info['row1']:
            self.assertGreaterEqual(r['h'], 43.5, f'320 {theme}: {r}')
          for i in range(len(info['row1']) - 1):
            self.assertLessEqual(info['row1'][i]['right'], info['row1'][i + 1]['left'] + 0.5, info['row1'])
    self._assert_clean(c)

  def test_02_account_menu_order_anatomy_and_visibility_owner_and_guest(self):
    self.board.seed_guests()
    for role in ('owner', 'guest'):
      guest = role == 'guest'
      exp_order = (
        ['av-profile', 'fav-open', 'av-guest-api', 'av-notifications', 'av-exit-group']
        if guest else
        ['av-profile', 'fav-open', 'av-notifications', 'av-exit-group']
      )
      for width, height in ((1440, 900), (390, 844), (320, 640)):
        c = self._open_signed_in(width, height, theme='light', guest=guest)
        try:
          # Verify inline star keeps --star while #fav-open star uses --warn in Light & Dark.
          for theme, exp_warn, exp_star in (
            ('light', 'rgb(149, 82, 0)', 'rgb(183, 121, 31)'),
            ('dark', 'rgb(253, 214, 99)', 'rgb(245, 196, 81)'),
          ):
            c.send('Emulation.setEmulatedMedia', {'features': [{'name': 'prefers-color-scheme', 'value': theme}]})
            c.wait_for(f"effectiveTheme() === '{theme}'", timeout=4)
            self._open_account(c)
            probe = c.eval("""(() => {
              const ids = ['av-profile', 'fav-open', 'av-guest-api', 'av-notifications', 'av-exit-group'];
              const order = Array.from(document.querySelectorAll('#av-account .av-overview > *'))
                .filter((el) => el.offsetHeight > 0 && ids.includes(el.id))
                .map((el) => el.id);
              const fav = document.getElementById('fav-open');
              const fr = fav.getBoundingClientRect();
              const fcs = getComputedStyle(fav);
              const svg = fav.querySelector('svg');
              const sr = svg.getBoundingClientRect();
              const scs = getComputedStyle(svg);
              const strong = fav.querySelector('strong');
              const cnt = fav.querySelector('.fav-count');
              const chev = fav.querySelector('.av-chevron');
              const cr = chev.getBoundingClientRect();
              const tmp = document.createElement('button');
              tmp.className = 'icon-btn fav-btn on';
              tmp.style.display = 'none';
              document.body.appendChild(tmp);
              const starColor = getComputedStyle(tmp).color;
              tmp.remove();
              return {
                order,
                favCountInDom: document.querySelectorAll('#fav-open').length,
                isAvCard: fav.classList.contains('av-card'),
                h: fr.height,
                radius: fcs.borderRadius,
                backdrop: fcs.backdropFilter || 'none',
                svgW: Math.round(sr.width), svgH: Math.round(sr.height),
                svgColor: scs.color, svgFill: scs.fill,
                starColor,
                label: strong.textContent,
                labelWeight: Number(getComputedStyle(strong).fontWeight),
                tnum: getComputedStyle(cnt).fontVariantNumeric,
                chevText: chev.textContent.trim(),
                chevRightGap: fr.right - cr.right,
                parentW: fav.parentElement.getBoundingClientRect().width,
                favW: fr.width,
                docOverflow: document.documentElement.scrollWidth - innerWidth,
              };
            })()""")
            self.assertEqual(probe['order'], exp_order, f'{role} {width} {theme}: {probe}')
            self.assertEqual(probe['favCountInDom'], 1, probe)
            self.assertTrue(probe['isAvCard'], probe)
            self.assertGreaterEqual(probe['h'], 43.5, probe)
            self.assertEqual(probe['radius'], '12px', probe)
            self.assertEqual(probe['backdrop'], 'none', probe)
            self.assertEqual((probe['svgW'], probe['svgH']), (16, 16), probe)
            self.assertEqual(probe['svgColor'], exp_warn, f'{role} {width} {theme}: {probe}')
            self.assertEqual(probe['svgFill'], exp_warn, f'{role} {width} {theme}: {probe}')
            self.assertEqual(probe['starColor'], exp_star, f'{role} {width} {theme}: {probe}')
            self.assertEqual(probe['label'], 'Favorites', probe)
            self.assertGreaterEqual(probe['labelWeight'], 600, probe)
            self.assertIn('tabular-nums', probe['tnum'], probe)
            self.assertEqual(probe['chevText'], '›', probe)
            self.assertGreaterEqual(probe['chevRightGap'], 0, probe)
            self.assertLessEqual(probe['docOverflow'], 1, probe)
            # #fav-open hidden in edit view.
            self._click(c, '#av-profile')
            c.wait_for("$('avatar-dialog').dataset.view === 'edit'", timeout=4)
            self.assertTrue(c.eval("$('fav-open').hidden && $('fav-open').offsetHeight === 0"))
            _press(c, 'Escape', 'Escape', 27)
            c.wait_for("!$('avatar-dialog').open", timeout=4)
          self._assert_clean(c)
        finally:
          c.close()

    # #fav-open hidden in agent-avatar and project-avatar dialogs.
    co = self._open_signed_in(1440, 900, theme='light', guest=False)
    try:
      co.eval(f"openAvatarDialog(agentById({self.board.ids['dario']}))")
      co.wait_for("$('avatar-dialog').open && !$('avatar-dialog').dataset.view", timeout=6)
      self.assertTrue(co.eval("$('fav-open').hidden && $('fav-open').offsetHeight === 0"))
      _press(co, 'Escape', 'Escape', 27)
      co.wait_for("!$('avatar-dialog').open", timeout=4)
      co.eval(f"openProjectAvatarDialog(projectById({self.board.project_id}))")
      co.wait_for("$('avatar-dialog').open && !$('avatar-dialog').dataset.view", timeout=6)
      self.assertTrue(co.eval("$('fav-open').hidden && $('fav-open').offsetHeight === 0"))
      _press(co, 'Escape', 'Escape', 27)
      co.wait_for("!$('avatar-dialog').open", timeout=4)
      self._assert_clean(co)
    finally:
      co.close()

    # #fav-open hidden in pre-board account-only state (both Owner and Guest).
    for guest in (False, True):
      cp = Chrome().open_page(390, 844, mobile=True)
      self.addCleanup(cp.close)
      try:
        cp.send('Page.addScriptToEvaluateOnNewDocument', {'source': """
          window.__realFetch = window.fetch.bind(window);
          window.__releaseBoard = null;
          window.fetch = async (url, opts) => {
            const p = String(url).split('?')[0];
            if (p === '/api/v1/bootstrap') return new Response('{}', { status: 503 });
            if (p === '/api/v1/board') await new Promise((r) => { window.__releaseBoard = r; });
            return window.__realFetch(url, opts);
          };
        """})
        cp.navigate(self.proxy.base + ('/guest' if guest else '/'))
        cp.wait_for("!$('login').hidden && document.activeElement.matches('#login-form input')", timeout=8)
        user = 'alice' if guest else 'owner'
        cp.eval(f"$('login-user').value={json.dumps(user)}; $('login-pass').value={json.dumps(PASSWORD)}")
        self._click(cp, '#login-submit')
        cp.wait_for("!!window.__releaseBoard && !$('main').hidden", timeout=8)
        self._click(cp, '#guest-identity')
        cp.wait_for("$('avatar-dialog').open && $('av-signout').offsetHeight > 0", timeout=5)
        self.assertTrue(cp.eval("$('fav-open').hidden && $('fav-open').offsetHeight === 0"))
        self.assertEqual(
          cp.eval("[...$('avatar-dialog').querySelectorAll('button')].filter(b=>b.offsetHeight).map(b=>b.id)"),
          ['av-account-close', 'av-signout'],
        )
        cp.eval("window.fetch = window.__realFetch; window.__releaseBoard(); true")
        cp.wait_for("!$('fav-open').hidden && $('fav-open').offsetHeight >= 44", timeout=8)
      finally:
        cp.close()

  def test_03_dialog_transition_focus_jump_retention_and_error_loading_clear(self):
    self.board.seed_guests()
    mid = self.board.history['cross']
    for role in ('owner', 'guest'):
      guest = role == 'guest'
      for width, height in ((1440, 900), (390, 844)):
        c = self._open_signed_in(width, height, theme='light', guest=guest)
        try:
          # Single dialog[open] and initial focus on #fav-close.
          self._open_favorites(c)
          st = c.eval("""({
            openIds: [...document.querySelectorAll('dialog[open]')].map((d) => d.id),
            activeId: document.activeElement?.id || '',
          })""")
          self.assertEqual(st['openIds'], ['fav-dialog'], f'{role} {width}: {st}')
          self.assertEqual(st['activeId'], 'fav-close', f'{role} {width}: {st}')

          # Escape restores focus to #guest-identity (never BODY).
          _press(c, 'Escape', 'Escape', 27)
          c.wait_for("!$('fav-dialog').open && document.activeElement?.id === 'guest-identity'", timeout=5)

          # Close button restores focus to #guest-identity.
          self._open_favorites(c)
          self._click(c, '#fav-close')
          c.wait_for("!$('fav-dialog').open && document.activeElement?.id === 'guest-identity'", timeout=5)

          # Backdrop click restores focus to #guest-identity.
          self._open_favorites(c)
          xy = c.eval("""(() => {
            const r = $('fav-dialog').getBoundingClientRect();
            if (r.top > 12) return [r.left + r.width / 2, Math.max(2, r.top - 8)];
            if (r.left > 12) return [Math.max(2, r.left - 8), r.top + r.height / 2];
            return [r.left + r.width / 2, Math.min(innerHeight - 2, r.bottom + 8)];
          })()""")
          _click_xy(c, xy[0], xy[1])
          c.wait_for("!$('fav-dialog').open && document.activeElement?.id === 'guest-identity'", timeout=5)

          # Failed GET /api/v1/favorites clears "Loading…" to "Favorites unavailable.".
          c.eval("""(() => {
            window.__origFetch = window.fetch.bind(window);
            window.fetch = async (url, opts) => {
              if (String(url).split('?')[0] === '/api/v1/favorites' && (!opts || (opts.method || 'GET').toUpperCase() === 'GET')) {
                return new Response(JSON.stringify({ error: 'down', message: 'Temporarily down.' }), {
                  status: 503, headers: { 'Content-Type': 'application/json' },
                });
              }
              return window.__origFetch(url, opts);
            };
          })(), true""")
          self._open_favorites(c)
          c.wait_for("!$('fav-empty').hidden && $('fav-empty').textContent === 'Favorites unavailable.'", timeout=6)
          self.assertNotIn('Loading', c.eval("$('fav-empty').textContent"))
          c.eval("window.fetch = window.__origFetch; delete window.__origFetch; true")
          _press(c, 'Escape', 'Escape', 27)
          c.wait_for("!$('fav-dialog').open && document.activeElement?.id === 'guest-identity'", timeout=5)
          self._assert_clean(c)
        finally:
          c.close()

    # Jump behavior (Owner, 1440px desktop): real message & project jumps never drop focus to BODY
    # or #fav-open; and when jump() explicitly focuses a destination (#compose-body), the jumping
    # flag skips #guest-identity restore on dialog close so destination focus is retained.
    self.board.owner.call('POST', '/api/v1/favorites', {'item_type': 'message', 'item_id': mid})
    self.board.owner.call('POST', '/api/v1/favorites', {'item_type': 'project', 'item_id': self.board.project_id})
    cj = self._open_signed_in(1440, 900, theme='light', guest=False)
    try:
      cj.eval('setTab("projects"); true')
      cj.wait_for("currentTab() === 'projects'", timeout=5)
      self._open_favorites(cj)
      cj.wait_for("!!document.querySelector('.fav-row[data-type=\"message\"]')", timeout=6)
      self._click(cj, '.fav-row[data-type="message"] .fav-main')
      cj.wait_for(f"!$('fav-dialog').open && !!document.querySelector('.msg[data-msg-id=\"{mid}\"].is-jump-target')", timeout=8)
      cj.eval('new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)))')
      foc_msg = cj.eval('({ id: document.activeElement?.id || "", tag: document.activeElement?.tagName })')
      self.assertNotEqual(foc_msg['tag'], 'BODY', foc_msg)
      self.assertNotEqual(foc_msg['id'], 'fav-open', foc_msg)

      self._open_favorites(cj)
      cj.wait_for("!!document.querySelector('.fav-row[data-type=\"project\"]')", timeout=6)
      self._click(cj, '.fav-row[data-type="project"] .fav-main')
      cj.wait_for(f"!$('fav-dialog').open && S.view.activeProjectId === {self.board.project_id}", timeout=8)
      cj.eval('new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)))')
      foc_proj = cj.eval('({ id: document.activeElement?.id || "", tag: document.activeElement?.tagName })')
      self.assertNotEqual(foc_proj['tag'], 'BODY', foc_proj)
      self.assertNotEqual(foc_proj['id'], 'fav-open', foc_proj)

      # Explicit jumping flag proof: destination focus set synchronously inside jump() survives
      # #fav-dialog's queued close macrotask without being clobbered back to #guest-identity.
      cj.eval("""(() => {
        window.__jumpTarget = null;
        const orig = openProjectTab;
        openProjectTab = (p) => {
          orig(p);
          const dst = document.querySelector('#projects .proj-head-top .fav-btn') || document.querySelector('#projects button');
          if (dst) { dst.focus({ preventScroll: true }); window.__jumpTarget = dst; }
        };
      })(), true""")
      self._open_favorites(cj)
      cj.wait_for("!!document.querySelector('.fav-row[data-type=\"project\"]')", timeout=6)
      self._click(cj, '.fav-row[data-type="project"] .fav-main')
      cj.wait_for("!$('fav-dialog').open && !!window.__jumpTarget", timeout=8)
      cj.eval('new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(() => setTimeout(r, 50))))')
      self.assertTrue(cj.eval('document.activeElement === window.__jumpTarget'), cj.eval('({ id: document.activeElement?.id, cls: document.activeElement?.className })'))
      self._assert_clean(cj)
    finally:
      cj.close()

  def test_04_counts_0_1_99plus_sse_while_open_and_signout_reset(self):
    for f in self.board.owner.call('GET', '/api/v1/favorites')['favorites']:
      self.board.owner.call('DELETE', f"/api/v1/favorites/{f['item_type']}/{f['item_id']}")
    c = self._open_signed_in(1440, 900, theme='light', guest=False)

    # Count 0: hidden, aria-label="Favorites".
    z = c.eval("""(() => {
      const b = $('fav-count');
      return { hidden: b.hidden, text: b.textContent, label: $('fav-open').getAttribute('aria-label') };
    })()""")
    self.assertEqual(z, {'hidden': True, 'text': '', 'label': 'Favorites'})

    # Open Account menu and keep it open while SSE delivers favorite add -> live "1" / "Favorites (1)".
    self._open_account(c)
    self.board.owner.call('POST', '/api/v1/favorites', {'item_type': 'project', 'item_id': self.board.project_id})
    c.wait_for("$('avatar-dialog').open && !$('fav-count').hidden && $('fav-count').textContent === '1'", timeout=8)
    self.assertEqual(c.eval("$('fav-open').getAttribute('aria-label')"), 'Favorites (1)')

    # 105 synthetic favorites -> "99+" displayed, exact count in aria-label.
    c.eval("""(() => {
      const rows = Array.from({ length: 105 }, (_, i) => ({ item_type: 'message', item_id: i + 1 }));
      favorites.snapshot(rows);
    })(), true""")
    hi = c.eval("""(() => ({
      hidden: $('fav-count').hidden,
      text: $('fav-count').textContent,
      label: $('fav-open').getAttribute('aria-label'),
    }))()""")
    self.assertEqual(hi, {'hidden': False, 'text': '99+', 'label': 'Favorites (105)'})

    # Sign out via #av-signout resets count cleanly to 0.
    self._click(c, '#av-signout')
    c.wait_for("!$('login').hidden && !$('avatar-dialog').open", timeout=8)
    rst = c.eval("""(() => ({
      hidden: $('fav-count').hidden,
      text: $('fav-count').textContent,
      label: $('fav-open').getAttribute('aria-label'),
    }))()""")
    self.assertEqual(rst, {'hidden': True, 'text': '', 'label': 'Favorites'})
    self._assert_clean(c)


if __name__ == '__main__':
  unittest.main()
