"""Chrome E2E tests for Task #323: continuous scroll-spy N3 icon-row navigation on Senate and Guests, the
Senate Chamber hemicycle (Concept A) with its Chamber | List toggle, and the P2 Neutral stone light palette.
"""

import os
from pathlib import Path
import sys
import time
import unittest

TESTS = Path(__file__).resolve().parent
SERVER = TESTS.parent
for _p in (str(SERVER), str(TESTS), str(TESTS / 'js')):
  if _p not in sys.path:
    sys.path.insert(0, _p)

from cdp import CHROME_REQUIRED, Chrome, find_chrome  # noqa: E402
from qa_board import PASSWORD, QAProxy, SeededBoard  # noqa: E402
import test_board_e2e as board_e2e  # noqa: E402

PROVIDERS = ('anthropic', 'openai', 'google', 'xai', 'moonshot', 'deepseek')
NAMES = ('Aurelia', 'Cassius', 'Atlas', 'Juno', 'Livia', 'Marcus', 'Octavia', 'Titus', 'Cato', 'Felix', 'Nova', 'Quill',
         'Rhea', 'Silas', 'Vera', 'Kira', 'Lux', 'Mira', 'Orion', 'Sol', 'Vega', 'Dax', 'Echo2', 'Ember', 'Faye', 'Iris2')


def seed_chamber(board, senators, consuls=2):
  """Join enough extra agents to seat `senators` Senators and `consuls` Co-Consuls, with mixed presence.

  Returns (consul_ids, senator_ids). Earlier Senators and Consuls are removed first, so a board can be reseated.
  """
  o = board.owner
  need = senators + consuls
  handles = [h for h in board.ids if h not in ('old',)]
  i = 0
  while len(handles) < need:
    name = NAMES[i % len(NAMES)] + ('' if i < len(NAMES) else str(i // len(NAMES) + 1))
    handle = 'ch-' + name.lower()
    i += 1
    if handle in board.ids:
      continue
    provider = PROVIDERS[i % len(PROVIDERS)]
    kind = i % 6
    if kind == 5:
      board.join(handle, name, 'chamber-box', provider, checkin=False)                       # offline
    elif kind in (0, 3):
      board.join(handle, name, 'chamber-box', provider, status={'model': 'm', 'busy': True})   # working
    elif kind == 4:
      board.join(handle, name, 'chamber-box', provider, status={'model': 'm', 'busy': False, 'activity': {
        'state': 'waiting_input', 'since': time.time() - 60}})                                    # needs you
    else:
      board.join(handle, name, 'chamber-box', provider, status={'model': 'm', 'busy': False})  # idle
    handles.append(handle)
  for c in o.call('GET', '/api/v1/senate').get('consuls') or []:
    o.call('DELETE', f"/api/v1/senate/consuls/{c['id']}")
  for s in o.call('GET', '/api/v1/senate').get('senators') or []:
    o.call('DELETE', f"/api/v1/senate/senators/{s['id']}")
  ids = [board.ids[h] for h in handles[:need]]
  for pid in ids[:consuls]:
    o.call('POST', '/api/v1/senate/consuls', {'principal_id': pid})
  for pid in ids[consuls:need]:
    o.call('POST', '/api/v1/senate/senators', {'principal_id': pid})
  return ids[:consuls], ids[consuls:need]


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task323E2E(unittest.TestCase):
  board_click = board_e2e.WiredBoardTests.board_click
  board_key = staticmethod(board_e2e.WiredBoardTests.board_key)
  board_signin = board_e2e.WiredBoardTests.board_signin

  @classmethod
  def setUpClass(cls):
    if not find_chrome():
      raise RuntimeError(CHROME_REQUIRED)
    cls.board = SeededBoard()
    cls.board.seed()
    cls.proxy = QAProxy(cls.board, browser_auth=True)

  @classmethod
  def tearDownClass(cls):
    cls.proxy.close()
    cls.board.close()

  def _browser(self, width, height, theme):
    c = Chrome().open_page(width, height, mobile=width < 960)
    self.addCleanup(c.close)
    c.send('Emulation.setEmulatedMedia', {'features': [{'name': 'prefers-color-scheme', 'value': theme}]})
    c.navigate(self.proxy.base + '/')
    c.wait_for("!document.querySelector('#login').hidden && document.activeElement.matches('#login-form input')", timeout=10)
    self.board_signin(c, 'owner', guest=False)
    return c

  def _clean_console(self, c):
    errs = [e for e in c.console_problems() if not board_e2e.expected_login_401(e)]
    self.assertEqual(errs, [], errs)

  def _open_senate(self, c):
    self.board_click(c, '[data-tab="senate"]')
    c.wait_for("!!window.LyraSenate && document.querySelectorAll('#gov-nav .gov-link').length >= 7"
               " && !!document.querySelector('#chamber-stage svg.hc')", timeout=12)

  def _current(self, c, nav='#gov-nav'):
    return c.eval(f"[...document.querySelectorAll('{nav} .gov-link[aria-current=\"location\"]')].map(a => a.dataset.section || a.dataset.guestsTab)")

  def test_senate_scroll_spy_spacer_captions_and_p2_tokens(self):
    seed_chamber(self.board, 24)
    for theme in ('light', 'dark'):
      with self.subTest(theme=theme):
        c = self._browser(1440, 900, theme)
        self._open_senate(c)
        info = c.eval("""(() => {
          const secs = [...document.querySelectorAll('#senate-governance > .gov-body > section.admin-section')];
          const rgb = (el, prop) => getComputedStyle(el)[prop];
          return {
            tablists: document.querySelectorAll('#gov-nav [role="tablist"], #guests-nav [role="tablist"]').length,
            hidden: secs.filter(s => s.hidden).map(s => s.querySelector('h2')?.id),
            first: secs[0].querySelector(':scope > h2').textContent.trim(),
            captions: [...document.querySelectorAll('#gov-nav .gov-nav-group')].map(g => g.textContent.trim()),
            icons: [...document.querySelectorAll('#gov-nav .gov-link')].every(a => !!a.querySelector('svg path')),
            body: rgb(document.body, 'backgroundColor'),
            card: rgb(secs[0], 'backgroundColor'),
            rowH: Math.round(document.querySelector('#gov-nav .gov-link').getBoundingClientRect().height),
          };
        })()""")
        self.assertEqual(info['tablists'], 0)
        self.assertEqual(info['hidden'], [])
        self.assertEqual(info['first'], 'Senate Chamber')
        self.assertEqual(info['captions'], ['Agent', 'Knowledge', 'Infrastructure', 'Spend', 'Rules'])
        self.assertTrue(info['icons'])
        self.assertEqual(info['rowH'], 32)
        if theme == 'light':
          self.assertEqual((info['body'], info['card']), ('rgb(238, 239, 241)', 'rgb(250, 250, 251)'))
        else:
          self.assertEqual((info['body'], info['card']), ('rgb(18, 19, 22)', 'rgb(32, 33, 36)'))
        self.assertEqual(self._current(c), ['senate-title'])
        self.assertIsNone(c.eval("document.getElementById('senators-title')"))
        # A link scrolls its section to the landing line; scrolling moves the marker; the last section reaches it.
        for sec in ('storage-title', 'policy-hooks-title', 'control-title'):
          self.board_click(c, f'#gov-nav .gov-link[data-section="{sec}"]')
          c.wait_for(f"""(() => {{ const p = document.getElementById('pane-senate'),
              s = document.getElementById('{sec}').closest('section'),
              f = document.querySelector('#senate-governance > .gov-body > section');
            return Math.abs((s.offsetTop - f.offsetTop) - p.scrollTop) < 3
              && document.querySelector('#gov-nav .gov-link[aria-current]')?.dataset.section === '{sec}'; }})()""", timeout=6)
        self.assertTrue(c.eval("!!document.querySelector('#senate-governance .gov-body > .gov-spacer')"))
        c.eval("document.getElementById('pane-senate').scrollTop = 0")
        c.wait_for("document.querySelector('#gov-nav .gov-link[aria-current]')?.dataset.section === 'senate-title'", timeout=4)
        # Ctrl+K style jumps go through goToSection().
        c.eval("window.LyraSenate.goToSection('invite-title')")
        c.wait_for("document.activeElement?.id === 'invite-title'"
                   " && document.querySelector('#gov-nav .gov-link[aria-current]')?.dataset.section === 'invite-title'", timeout=6)
        # Light-mode hovered .rail-card contrast ratio >= 4.5:1; dark-mode muted & rail-hover remain untouched.
        contrast = c.eval("""(() => {
          const lin = (v) => { v /= 255; return v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4; };
          const lum = (s) => { const [r, g, b] = s.match(/\\d+/g).map(Number); return 0.2126 * lin(r) + 0.7152 * lin(g) + 0.0722 * lin(b); };
          const cr = (a, b) => { const x = lum(a), y = lum(b); return (Math.max(x, y) + 0.05) / (Math.min(x, y) + 0.05); };
          const probe = (v) => { const el = document.createElement('span'); el.style.color = `var(${v})`; document.body.append(el);
            const col = getComputedStyle(el).color; el.remove(); return col; };
          const rh = probe('--rail-hover'), mu = probe('--muted'), wa = probe('--warn');
          return { rh, mu, wa, mutedCr: cr(mu, rh), warnCr: cr(wa, rh) };
        })()""")
        if theme == 'light':
          self.assertGreaterEqual(contrast['mutedCr'], 4.5, contrast)
          self.assertGreaterEqual(contrast['warnCr'], 4.5, contrast)
        else:
          self.assertEqual((contrast['mu'], contrast['rh']), ('rgb(154, 160, 166)', 'rgb(52, 55, 60)'), contrast)
        self._clean_console(c)

  def test_hemicycle_seat_counts_list_toggle_badge_and_appoint(self):
    c = self._browser(1440, 900, 'light')
    for n in (0, 5, 24, 60):
      with self.subTest(senators=n):
        seed_chamber(self.board, n)
        self._open_senate(c)
        c.wait_for(f"""(() => {{ const st = document.getElementById('chamber-stage');
            const shown = st.querySelectorAll('.hc-seat:not(.is-consul)').length;
            const more = +(st.querySelector('.chamber-more')?.textContent.match(/\\d+/)?.[0] || 0);
            return shown + more === {n} && st.querySelectorAll('.hc-seat.is-consul').length === 2; }})()""", timeout=15)
        geo = c.eval("""(() => {
          const st = document.getElementById('chamber-stage'), svg = st.querySelector('svg.hc'), r = svg.getBoundingClientRect();
          const seats = [...st.querySelectorAll('.hc-seat .hc-dot')].map(d => d.getBoundingClientRect());
          let overlap = 0;
          for (let i = 0; i < seats.length; i++) for (let j = i + 1; j < seats.length; j++) {
            const a = seats[i], b = seats[j];
            const dx = (a.left + a.right - b.left - b.right) / 2, dy = (a.top + a.bottom - b.top - b.bottom) / 2;
            if (Math.hypot(dx, dy) < (a.width + b.width) / 2 - 1) overlap++;
          }
          return { w: r.width, overlap, quorum: document.getElementById('chamber-quorum').textContent,
                   overflow: document.getElementById('pane-senate').scrollWidth - document.getElementById('pane-senate').clientWidth };
        })()""")
        self.assertEqual(geo['overlap'], 0, geo)
        self.assertLessEqual(geo['overflow'], 1, geo)
        self.assertIn('Senators present' if n > 1 else ('Senator present' if n == 1 else 'No Senators appointed'), geo['quorum'])
    # The seat card follows the keyboard and never covers the hovered seat.
    c.eval("document.querySelector('#chamber-stage .hc-seat[tabindex=\"0\"]').focus()")
    c.wait_for("!document.getElementById('seat-card').hidden", timeout=4)
    card = c.eval("""(() => { const a = document.getElementById('seat-card').getBoundingClientRect(),
        b = document.activeElement.getBoundingClientRect();
      return { hit: !(a.right < b.left || a.left > b.right || a.bottom < b.top || a.top > b.bottom) }; })()""")
    self.assertFalse(card['hit'], card)
    # Chamber | List
    self.board_click(c, '.chamber-seg [data-chamber-view="list"]')
    c.wait_for("document.getElementById('senate-title').closest('section').dataset.view === 'list'"
               " && document.querySelectorAll('#senators .senator-row').length > 0"
               " && !document.getElementById('chamber-stage').offsetParent", timeout=6)
    self.board_click(c, '.chamber-seg [data-chamber-view="chamber"]')
    c.wait_for("document.getElementById('senate-title').closest('section').dataset.view === 'chamber'", timeout=4)
    # Role Badge editor and Appoint Senator stay in the merged section.
    self.board_click(c, '.senate-count.is-consul')
    c.wait_for("!document.getElementById('badge-pop').hidden", timeout=4)
    self.board_key(c, 'Escape', 27)
    c.wait_for("document.getElementById('badge-pop').hidden", timeout=4)
    self.board_click(c, '#senator-add')
    c.wait_for("!document.getElementById('senator-form').hidden"
               " && document.getElementById('senator-add').getAttribute('aria-expanded') === 'true'", timeout=4)
    self.assertEqual(c.eval("document.getElementById('senator-form').closest('section').querySelector(':scope > h2').id"), 'senate-title')
    self._clean_console(c)

  def test_phone_chip_bar_guests_stack_and_orgs_reload(self):
    seed_chamber(self.board, 24)
    for theme in ('light', 'dark'):
      with self.subTest(theme=theme):
        c = self._browser(390, 844, theme)
        self._open_senate(c)
        hit_check = """(sel) => {
          const bar = document.querySelector(sel + ' .gov-nav-list');
          const prev = bar ? bar.scrollLeft : 0;
          const rows = [...document.querySelectorAll(sel + ' .gov-link')].map(a => {
            a.scrollIntoView({ inline: 'center', block: 'nearest', behavior: 'instant' });
            const r = a.getBoundingClientRect();
            const br = bar ? bar.getBoundingClientRect() : { left: 0, right: innerWidth };
            const x = Math.max(br.left + 8, Math.min(br.right - 8, r.left + r.width / 2));
            const ys = [r.top + 1, r.top + 3, r.top + r.height / 2, r.bottom - 3, r.bottom - 1];
            const hits = ys.map(y => document.elementFromPoint(x, y)?.closest('.gov-link') === a);
            const pillH = parseFloat(getComputedStyle(a, '::before').height);
            return { h: Math.round(r.height), pillH, hits };
          });
          if (bar) bar.scrollLeft = prev;
          return rows;
        }"""
        ph = c.eval(f"""(() => {{
          const links = [...document.querySelectorAll('#gov-nav .gov-link')];
          const cur = document.querySelector('#gov-nav .gov-link[aria-current]');
          return {{ rows: ({hit_check})('#gov-nav'),
                   sticky: getComputedStyle(document.getElementById('gov-nav')).position,
                   solid: getComputedStyle(cur, '::before').backgroundColor === getComputedStyle(document.documentElement).getPropertyValue('--btn-solid-bg').trim()
                     || getComputedStyle(cur).color === 'rgb(255, 255, 255)',
                   svgW: document.querySelector('#chamber-stage svg.hc').getBoundingClientRect().width,
                   overflow: document.getElementById('pane-senate').scrollWidth - document.getElementById('pane-senate').clientWidth,
                   docOverflow: document.documentElement.scrollWidth - innerWidth }};
        }})()""")
        self.assertTrue(all(row['h'] == 44 and row['pillH'] == 34 and all(row['hits']) for row in ph['rows']), ph)
        if theme == 'light':
          # Confirm the 44 px / 34 px ::before pill geometry across the < 640 px upper boundary (639 px).
          c.send('Emulation.setDeviceMetricsOverride', {'width': 639, 'height': 844, 'deviceScaleFactor': 1, 'mobile': True})
          time.sleep(0.1)
          rows639 = c.eval(f"({hit_check})('#gov-nav')")
          self.assertTrue(all(row['h'] == 44 and row['pillH'] == 34 and all(row['hits']) for row in rows639), rows639)
          c.send('Emulation.setDeviceMetricsOverride', {'width': 390, 'height': 844, 'deviceScaleFactor': 1, 'mobile': True})
          time.sleep(0.1)
        self.assertEqual(ph['sticky'], 'sticky')
        self.assertTrue(ph['solid'], ph)
        self.assertLessEqual(ph['svgW'], 390)
        self.assertLessEqual(ph['overflow'], 1, ph)
        self.assertLessEqual(ph['docOverflow'], 1, ph)
        # The bar stays pinned while the page scrolls through the sections.
        self.board_click(c, '#gov-nav .gov-link[data-section="storage-title"]')
        c.wait_for("document.querySelector('#gov-nav .gov-link[aria-current]')?.dataset.section === 'storage-title'"
                   " && document.getElementById('gov-nav').getBoundingClientRect().top >= -1", timeout=6)
        # Guests: My guests stacked above Joined orgs, real 44 px hit boxes on #guests-nav too.
        self.board_click(c, '[data-tab="guests"]')
        c.wait_for("!!document.querySelector('#guest-admin-content .guest-card, #guest-admin-content h2, #guest-admin-content form')", timeout=10)
        g = c.eval(f"""(() => {{
          const mine = document.getElementById('guest-admin-content'), orgs = document.getElementById('guest-joined-orgs');
          return {{ hidden: [mine.hidden, orgs.hidden], order: mine.getBoundingClientRect().top < orgs.getBoundingClientRect().top,
                   roles: [mine.getAttribute('role'), orgs.getAttribute('role')],
                   links: [...document.querySelectorAll('#guests-nav .gov-link')].map(a => a.textContent.trim()),
                   rows: ({hit_check})('#guests-nav'),
                   overflow: document.getElementById('pane-guests').scrollWidth - document.getElementById('pane-guests').clientWidth }};
        }})()""")
        self.assertEqual(g['hidden'], [False, False])
        self.assertTrue(g['order'])
        self.assertEqual(g['roles'], [None, None])
        self.assertEqual(g['links'], ['My guests', 'Joined orgs'])
        self.assertTrue(all(row['h'] == 44 and row['pillH'] == 34 and all(row['hits']) for row in g['rows']), g)
        self.assertLessEqual(g['overflow'], 1, g)
        self.assertEqual(self._current(c, '#guests-nav'), ['mine'])
        # After a signed-out boot the Joined orgs link reloads once under the owner CSP, then lands on Joined orgs.
        self.board_click(c, '#guests-tab-orgs')
        c.wait_for("!!document.querySelector('#fed-join-form')"
                   " && document.querySelector('#guests-nav .gov-link[aria-current]')?.dataset.guestsTab === 'orgs'", timeout=15)
        self.board_click(c, '#guests-tab-mine')
        c.wait_for("document.querySelector('#guests-nav .gov-link[aria-current]')?.dataset.guestsTab === 'mine'"
                   " && document.activeElement?.id === 'guests-tab-mine'", timeout=6)
        self._clean_console(c)

  def test_rework_pointer_touch_card_collision_resize_reset_and_short_rail(self):
    seed_chamber(self.board, 24)
    c = self._browser(1440, 900, 'light')
    self._open_senate(c)

    # 1. Parked pointer vs keyboard focus + Enter action on focused seat.
    pts = c.eval("""[...document.querySelectorAll('#chamber-stage .hc-seat:not(.is-consul)')].slice(0, 6).map(s => {
      const r = s.querySelector('.hc-dot').getBoundingClientRect();
      return { id: +s.dataset.seatId, label: s.getAttribute('aria-label').split(',')[0], x: r.left + r.width / 2, y: r.top + r.height / 2 };
    })""")
    c.send('Input.dispatchMouseEvent', {'type': 'mouseMoved', 'x': pts[2]['x'], 'y': pts[2]['y'], 'button': 'none'})
    c.wait_for(f"document.querySelector('#seat-card .seat-card-name')?.textContent === {pts[2]['label']!r}", timeout=4)
    c.eval(f"document.querySelectorAll('#chamber-stage .hc-seat:not(.is-consul)')[2].focus()")
    self.board_key(c, 'ArrowRight', 39)
    c.wait_for(f"document.activeElement?.dataset?.seatId === '{pts[3]['id']}'"
               f" && document.querySelector('#seat-card .seat-card-name')?.textContent === {pts[3]['label']!r}"
               f" && document.querySelector('#chamber-stage .hc-seat.is-hot')?.dataset.seatId === '{pts[3]['id']}'", timeout=4)
    self.board_key(c, 'Enter', 13)
    c.wait_for(f"!document.getElementById('agent-menu').hidden && S.agentMenu?.agent?.id === {pts[3]['id']}", timeout=6)
    self.board_key(c, 'Escape', 27)
    c.wait_for("document.getElementById('agent-menu').hidden", timeout=4)
    self.board_key(c, 'Escape', 27)
    c.wait_for("document.getElementById('seat-card').hidden", timeout=4)
    c.send('Input.dispatchMouseEvent', {'type': 'mouseMoved', 'x': 5, 'y': 5, 'button': 'none'})

    # 2. Collision avoidance against ALL seat circles across 1380/24 and 1440/60, plus 1120 -> 1440 resize clear.
    no_hit = """(() => {
      const card = document.getElementById('seat-card').getBoundingClientRect();
      const dots = [...document.querySelectorAll('#chamber-stage .hc-seat .hc-dot')].map(d => d.getBoundingClientRect());
      return !dots.some(d => !(card.right < d.left || card.left > d.right || card.bottom < d.top || card.top > d.bottom));
    })()"""
    for w, h in ((1380, 900), (1440, 900)):
      if w == 1440:
        seed_chamber(self.board, 60)
        self._open_senate(c)
        c.wait_for("document.querySelectorAll('#chamber-stage .hc-seat:not(.is-consul)').length >= 50", timeout=15)
      c.send('Emulation.setDeviceMetricsOverride', {'width': w, 'height': h, 'deviceScaleFactor': 1, 'mobile': False})
      time.sleep(0.25)
      for idx in (0, 12, -1):
        c.eval(f"(() => {{ const ss = document.querySelectorAll('#chamber-stage .hc-seat'); const s = ss[{idx} < 0 ? ss.length - 1 : {idx}]; s && s.focus(); }})()")
        c.wait_for("!document.getElementById('seat-card').hidden", timeout=4)
        self.assertTrue(c.eval(no_hit), (w, idx))
    # Resize 1120 (focus -> blur leaving docked hint) -> 1440 clears stale idle hint cleanly.
    c.send('Emulation.setDeviceMetricsOverride', {'width': 1120, 'height': 900, 'deviceScaleFactor': 1, 'mobile': False})
    time.sleep(0.25)
    c.eval("const s = document.querySelector('#chamber-stage .hc-seat'); s && (s.focus(), s.blur());")
    c.send('Emulation.setDeviceMetricsOverride', {'width': 1440, 'height': 900, 'deviceScaleFactor': 1, 'mobile': False})
    c.wait_for("document.getElementById('seat-card').hidden && document.getElementById('seat-card').textContent === ''", timeout=4)

    # 3. Bounded scrollable rail on short desktop viewport (1024x450) keeps End focus in view before Enter.
    seed_chamber(self.board, 24)
    self._open_senate(c)
    c.send('Emulation.setDeviceMetricsOverride', {'width': 1024, 'height': 450, 'deviceScaleFactor': 1, 'mobile': False})
    time.sleep(0.25)
    c.eval("document.querySelector('#gov-nav .gov-link[aria-current]').focus()")
    self.board_key(c, 'End', 35)
    c.wait_for("document.activeElement?.dataset?.section === 'policy-hooks-title'", timeout=4)
    rect = c.eval("""(() => {
      const r = document.activeElement.getBoundingClientRect(), pr = document.getElementById('pane-senate').getBoundingClientRect();
      return { top: r.top, bottom: r.bottom, paneTop: pr.top, paneBottom: pr.bottom, ih: innerHeight };
    })()""")
    self.assertGreaterEqual(rect['top'], rect['paneTop'] - 1, rect)
    self.assertLessEqual(rect['bottom'], min(rect['paneBottom'], rect['ih']) + 1, rect)
    c.send('Emulation.setDeviceMetricsOverride', {'width': 1440, 'height': 900, 'deviceScaleFactor': 1, 'mobile': False})
    time.sleep(0.2)

    # 4. Empty chamber (0 ordinary senators) never renders 'nullnull'.
    seed_chamber(self.board, 0)
    c.wait_for("document.querySelectorAll('#chamber-stage .hc-seat:not(.is-consul)').length === 0", timeout=15)
    self.assertEqual(c.eval("document.getElementById('chamber-legend').textContent"), '')

    # 5. Full resetSession() cleanup across sign-out and re-login (counts, seat card, Appoint form, filter).
    seed_chamber(self.board, 24)
    c.wait_for("document.querySelectorAll('#chamber-stage .hc-seat:not(.is-consul)').length === 24", timeout=15)
    self.board_click(c, '.chamber-seg [data-chamber-view="list"]')
    c.wait_for("!!document.querySelector('.senator-filter input')", timeout=4)
    c.eval("(() => { const i = document.querySelector('.senator-filter input'); i.value = 'z'; i.dispatchEvent(new Event('input', { bubbles: true })); })()")
    self.board_click(c, '#senator-add')
    c.wait_for("!document.getElementById('senator-form').hidden", timeout=4)
    self.board_click(c, '#guest-identity')
    c.wait_for("$('avatar-dialog').open && $('av-signout').offsetHeight > 0", timeout=5)
    self.board_click(c, '#av-signout')
    c.wait_for("!document.querySelector('#login').hidden", timeout=10)
    signed_out = c.eval("""(() => ({
      cardHidden: document.getElementById('seat-card').hidden,
      cardText: document.getElementById('seat-card').textContent,
      counts: document.getElementById('senate-counts').textContent,
      filter: !!document.querySelector('.senator-filter'),
      expanded: document.getElementById('senator-add')?.getAttribute('aria-expanded'),
      formHidden: document.getElementById('senator-form')?.hidden,
    }))()""")
    self.assertEqual(signed_out, {'cardHidden': True, 'cardText': '', 'counts': '', 'filter': False, 'expanded': 'false', 'formHidden': True})
    c.eval("document.querySelector('#login-user').value='owner';document.querySelector('#login-pass').value=" + repr(PASSWORD))
    self.board_click(c, '#login-submit')
    c.wait_for("document.body?.dataset?.role === 'owner' && !document.querySelector('#main')?.hidden", timeout=10)
    self._open_senate(c)
    self.board_click(c, '.chamber-seg [data-chamber-view="list"]')
    c.wait_for("!!document.querySelector('.senator-filter input')", timeout=4)
    relogged = c.eval("""(() => ({
      expanded: document.getElementById('senator-add')?.getAttribute('aria-expanded'),
      formHidden: document.getElementById('senator-form')?.hidden,
      filterVal: document.querySelector('.senator-filter input')?.value,
      rows: document.querySelectorAll('#senators .senator-row').length,
    }))()""")
    self.assertEqual(relogged, {'expanded': 'false', 'formHidden': True, 'filterVal': '', 'rows': 10})
    self._clean_console(c)

    # 6. 390 px phone touch tap opens menu while docked seat card retains tapped details until Escape.
    p = self._browser(390, 844, 'light')
    self._open_senate(p)
    pick = p.eval("""(() => { const s = document.querySelectorAll('#chamber-stage .hc-seat:not(.is-consul)')[2];
      return { id: +s.dataset.seatId, name: s.getAttribute('aria-label').split(',')[0] }; })()""")
    self.board_click(p, '#chamber-stage .hc-seat:not(.is-consul):nth-of-type(3)')
    p.wait_for(f"!document.getElementById('agent-menu').hidden && S.agentMenu?.agent?.id === {pick['id']}", timeout=6)
    self.assertFalse(p.eval("document.getElementById('seat-card').hidden"))
    self.assertEqual(p.eval("document.querySelector('#seat-card .seat-card-name')?.textContent"), pick['name'])
    self.board_key(p, 'Escape', 27)
    p.wait_for("document.getElementById('agent-menu').hidden", timeout=4)
    self.assertEqual(p.eval("document.querySelector('#seat-card .seat-card-name')?.textContent"), pick['name'])
    self.board_key(p, 'Escape', 27)
    p.wait_for("!!document.querySelector('#seat-card .seat-card-hint')", timeout=4)
    self._clean_console(p)

  def test_async_section_growth_during_scroll_and_user_cancel(self):
    seed_chamber(self.board, 12)
    for w, h, mob in ((1440, 900, False), (390, 844, True)):
      with self.subTest(width=w):
        c = self._browser(w, h, 'light')
        self._open_senate(c)
        c.eval("""(() => {
          document.getElementById('pane-senate').scrollTop = 0;
          const a = document.getElementById('gov-nav').querySelector('.gov-link[data-section="storage-title"]');
          setTimeout(() => {
            for (const id of ['senate-org-memory-host', 'role-charter-panel']) {
              const box = document.getElementById(id), pad = document.createElement('div');
              pad.className = 't323-async-pad'; pad.style.height = '180px'; box.append(pad);
            }
          }, 60);
          a.click();
        })()""")
        c.wait_for("""(() => {
          const p = document.getElementById('pane-senate');
          const s = document.getElementById('storage-title').closest('section');
          const f = document.querySelector('#senate-governance > .gov-body > section');
          const st = p.scrollTop;
          const settled = p._t323LastTop === st;
          p._t323LastTop = st;
          return settled
            && document.querySelectorAll('.t323-async-pad').length === 2
            && Math.abs((s.offsetTop - f.offsetTop) - st) < 3
            && document.querySelector('#gov-nav .gov-link[aria-current]')?.dataset.section === 'storage-title';
        })()""", timeout=6)
        # Real wheel scroll intent cancels any active scroll-spy landing (and subsequent async growth stays inert).
        c.eval("""(() => {
          document.querySelectorAll('.t323-async-pad').forEach(n => n.remove());
          document.getElementById('pane-senate').scrollTop = 0;
        })()""")
        c.wait_for("document.getElementById('pane-senate').scrollTop === 0"
                   " && document.querySelector('#gov-nav .gov-link[aria-current]')?.dataset.section === 'senate-title'", timeout=4)
        c.eval("document.querySelector('#gov-nav .gov-link[data-section=\"policy-hooks-title\"]').click()")
        c.wait_for("document.getElementById('pane-senate').scrollTop > 10", timeout=2)
        c.send('Input.dispatchMouseEvent', {'type': 'mouseWheel', 'x': w / 2, 'y': h / 2, 'deltaX': 0, 'deltaY': -600})
        c.eval("""(() => {
          const box = document.getElementById('senate-org-memory-host'), pad = document.createElement('div');
          pad.className = 't323-async-pad'; pad.style.height = '180px'; box.append(pad);
        })()""")
        time.sleep(0.45)
        self.assertLess(c.eval("document.getElementById('pane-senate').scrollTop"), 400)
        self.assertEqual(self._current(c), ['senate-title'])
        # P2 (#2464): nav-focused PageDown and PageUp must bubble past nav and cancel active scroll-spy landing.
        c.eval("""(() => {
          document.querySelectorAll('.t323-async-pad').forEach(n => n.remove());
          document.getElementById('pane-senate').scrollTop = 0;
        })()""")
        c.wait_for("document.getElementById('pane-senate').scrollTop === 0"
                   " && document.querySelector('#gov-nav .gov-link[aria-current]')?.dataset.section === 'senate-title'", timeout=4)
        c.eval("document.querySelector('#gov-nav .gov-link[data-section=\"storage-title\"]').focus({ preventScroll: true })")
        self.board_key(c, 'Enter', 13)
        c.wait_for("document.getElementById('pane-senate').scrollTop > 10", timeout=2, interval=0.02)
        self.assertEqual(c.eval("document.activeElement?.dataset?.section"), 'storage-title')
        pgdn = c.eval("""(() => {
          const p = document.getElementById('pane-senate');
          const s = document.getElementById('storage-title').closest('section');
          const f = document.querySelector('#senate-governance > .gov-body > section');
          const target = s.offsetTop - f.offsetTop;
          setTimeout(() => {
            const box = document.getElementById('senate-org-memory-host'), pad = document.createElement('div');
            pad.className = 't323-async-pad'; pad.style.height = '365px'; box.append(pad);
          }, 80);
          return { before: p.scrollTop, target };
        })()""")
        self.board_key(c, 'PageDown', 34)
        time.sleep(0.55)
        dn = c.eval("""(() => ({
          st: document.getElementById('pane-senate').scrollTop,
          pads: document.querySelectorAll('.t323-async-pad').length,
          cur: document.querySelector('#gov-nav .gov-link[aria-current]')?.dataset.section
        }))()""")
        self.assertEqual(dn['pads'], 1)
        self.assertLess(dn['st'], pgdn['target'] - 400)
        self.assertNotEqual(dn['cur'], 'storage-title')
        if mob:
          self.assertGreater(dn['st'], pgdn['before'] + 300)

        c.eval("""(() => {
          document.querySelectorAll('.t323-async-pad').forEach(n => n.remove());
          document.getElementById('pane-senate').scrollTop = 1200;
        })()""")
        c.wait_for("document.getElementById('pane-senate').scrollTop === 1200", timeout=4)
        c.eval("document.querySelector('#gov-nav .gov-link[data-section=\"storage-title\"]').focus({ preventScroll: true })")
        self.board_key(c, 'Enter', 13)
        c.wait_for("document.getElementById('pane-senate').scrollTop > 1210", timeout=2, interval=0.02)
        self.assertEqual(c.eval("document.activeElement?.dataset?.section"), 'storage-title')
        pgup = c.eval("""(() => {
          const p = document.getElementById('pane-senate');
          const s = document.getElementById('storage-title').closest('section');
          const f = document.querySelector('#senate-governance > .gov-body > section');
          const target = s.offsetTop - f.offsetTop;
          setTimeout(() => {
            const box = document.getElementById('senate-org-memory-host'), pad = document.createElement('div');
            pad.className = 't323-async-pad'; pad.style.height = '365px'; box.append(pad);
          }, 80);
          return { before: p.scrollTop, target };
        })()""")
        self.board_key(c, 'PageUp', 33)
        time.sleep(0.55)
        up = c.eval("""(() => ({
          st: document.getElementById('pane-senate').scrollTop,
          pads: document.querySelectorAll('.t323-async-pad').length,
          cur: document.querySelector('#gov-nav .gov-link[aria-current]')?.dataset.section
        }))()""")
        self.assertEqual(up['pads'], 1)
        self.assertLess(up['st'], pgup['target'] - 400)
        self.assertLess(up['st'], 1800)
        self.assertNotEqual(up['cur'], 'storage-title')
        if mob:
          self.assertLess(up['st'], pgup['before'] - 300)
          self.assertLess(up['st'], 1100)
        self._clean_console(c)


if __name__ == '__main__':
  unittest.main()
