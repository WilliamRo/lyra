"""Chrome E2E tests for Task #326: the Senate Chamber seats wear each agent's own Lyra avatar.

Covers picture avatars (clipped to the seat circle, loaded), a broken picture falling back to the avatar's colour and
glyph, colour and icon avatars matching LyraAvatar.spec(), the offline treatment (grey, dimmed face in a dashed muted
ring), the Co-Consul's picture with the gold ring and crown, and a live avatar edit refreshing the seat.
"""

import json
import os
from pathlib import Path
import sys
import unittest
import zlib

TESTS = Path(__file__).resolve().parent
SERVER = TESTS.parent
for _p in (str(SERVER), str(TESTS), str(TESTS / 'js')):
  if _p not in sys.path:
    sys.path.insert(0, _p)

from cdp import CHROME_REQUIRED, Chrome, find_chrome  # noqa: E402
from qa_board import QAProxy, SeededBoard  # noqa: E402
import test_board_e2e as board_e2e  # noqa: E402
from test_task323_e2e import seed_chamber  # noqa: E402

MISSING = '/static/avatars/qa-missing-326.png'


def portrait_png(seed, size=96):
  """A small head-and-shoulders picture (zlib only), so a seat shows something photo-like."""
  bgs = ((86, 132, 190), (168, 112, 84), (92, 150, 118), (140, 104, 168), (190, 160, 92), (80, 140, 160))
  skins = ((241, 204, 170), (198, 146, 108), (142, 96, 66), (224, 180, 140))
  cloths = ((40, 52, 82), (120, 40, 52), (36, 90, 70), (70, 70, 76))
  bg, skin, cloth = bgs[seed % len(bgs)], skins[seed % len(skins)], cloths[(seed // 2) % len(cloths)]
  rows = []
  for y in range(size):
    row = bytearray([0])
    for x in range(size):
      u, v = x / size, y / size
      px = tuple(int(c * (1.08 - .3 * v)) for c in bg)
      if ((u - .5) / .42) ** 2 + ((v - 1.02) / .3) ** 2 <= 1:
        px = cloth
      elif ((u - .5) / .19) ** 2 + ((v - .43) / .23) ** 2 <= 1:
        px = skin
      row += bytes(min(255, c) for c in px)
    rows.append(bytes(row))

  def chunk(tag, data):
    c = tag + data
    return len(data).to_bytes(4, 'big') + c + zlib.crc32(c).to_bytes(4, 'big')
  ihdr = size.to_bytes(4, 'big') + size.to_bytes(4, 'big') + bytes([8, 2, 0, 0, 0])
  return b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', ihdr) + chunk(b'IDAT', zlib.compress(b''.join(rows), 9)) + chunk(b'IEND', b'')


# Reads one seat: its classes, face colours, picture, ring and the avatar spec it should match.
SEAT_JS = """((id) => {
  const g = document.querySelector(`#chamber-stage .hc-seat[data-seat-id="${id}"]`);
  if (!g) return null;
  const a = (S.board.agents || []).find((x) => x.id === id) || {};
  const sp = LyraAvatar.spec(a);
  const dot = g.querySelector('.hc-dot'), ini = g.querySelector('.hc-ini'), img = g.querySelector('image.hc-img');
  const edge = g.querySelector('.hc-edge'), face = g.querySelector('.hc-face');
  const rgb = (hex) => { const s = document.createElement('span'); s.style.color = hex; document.body.append(s);
    const c = getComputedStyle(s).color; s.remove(); return c; };
  const clip = img && document.querySelector(img.getAttribute('clip-path').replace(/^url\\(|\\)$/g, '') + ' circle');
  const dr = dot.getBoundingClientRect(), ir = img ? img.getBoundingClientRect() : null;
  return {
    cls: g.getAttribute('class'), img: g.dataset.img || '', hasImage: g.classList.contains('has-image'),
    href: img ? img.getAttribute('href') : null, par: img ? img.getAttribute('preserveAspectRatio') : null,
    imgVisibility: img ? getComputedStyle(img).visibility : null,
    clipR: clip ? +clip.getAttribute('r') : null, clipC: clip ? [+clip.getAttribute('cx'), +clip.getAttribute('cy')] : null,
    clipUnits: clip ? clip.parentNode.getAttribute('clipPathUnits') : null,
    dotR: +dot.getAttribute('r'), dotBox: [dr.left, dr.top, dr.width, dr.height], imgBox: ir && [ir.left, ir.top, ir.width, ir.height],
    dotFill: getComputedStyle(dot).fill, iniText: ini ? ini.textContent : null, iniFill: ini ? getComputedStyle(ini).fill : null,
    iniVisible: ini ? getComputedStyle(ini).visibility : null,
    specBg: rgb(sp.bg), specFg: rgb(sp.fg), specText: sp.text, specImage: sp.image,
    edgeStroke: getComputedStyle(edge).stroke, edgeDash: getComputedStyle(edge).strokeDasharray,
    seatColor: getComputedStyle(g).getPropertyValue('--seat').trim(),
    faceFilter: getComputedStyle(face).filter, faceOpacity: +getComputedStyle(face).opacity,
    crown: !!g.querySelector('.hc-crown'), halo: !!g.querySelector('.hc-halo'), flag: !!g.querySelector('.hc-flag'),
    styleAttr: g.getAttribute('style') || '',
  };
})"""


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task326E2E(unittest.TestCase):
  board_click = board_e2e.WiredBoardTests.board_click
  board_signin = board_e2e.WiredBoardTests.board_signin

  @classmethod
  def setUpClass(cls):
    if not find_chrome():
      raise RuntimeError(CHROME_REQUIRED)
    cls.board = SeededBoard()
    cls.board.seed()
    cls.proxy = QAProxy(cls.board, browser_auth=True)
    for i in range(6):
      cls.board.avatar_files[f'qa-p{i}.png'] = portrait_png(i)
    cls.consuls, cls.senators = seed_chamber(cls.board, 14)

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
    self.board_click(c, '[data-tab="senate"]')
    c.wait_for("!!window.LyraSenate && !!document.querySelector('#chamber-stage svg.hc .hc-seat')", timeout=12)
    return c

  def _avatar(self, pid, avatar):
    self.board.owner.call('PATCH', f'/api/v1/admin/principals/{pid}', {'avatar': avatar})

  def _seat(self, c, pid):
    return c.eval(f'{SEAT_JS}({int(pid)})')

  def _clean_console(self, c):
    errs = [e for e in c.console_problems()
            if not board_e2e.expected_login_401(e) and not ('404' in e and '/static/avatars/qa-missing' in e)]
    self.assertEqual(errs, [], errs)

  def test_avatar_seats_fallback_offline_consul_and_live_update(self):
    c = self._browser(1440, 900, 'light')
    states = c.eval("""Object.fromEntries([...document.querySelectorAll('#chamber-stage .hc-seat')].map((g) =>
      [g.dataset.seatId, (g.getAttribute('class').match(/is-(work|idle|need|off)/) || [])[1] + (g.classList.contains('is-consul') ? ':c' : '')]))""")
    by = {}
    for sid, st in states.items():
      by.setdefault(st, []).append(int(sid))
    self.assertTrue(by.get('work') and by.get('off') and len(by.get('idle', [])) >= 2, states)
    work, off, idle_a, idle_b = by['work'][0], by['off'][0], by['idle'][0], by['idle'][1]
    consul = self.consuls[0]

    # 1. Live update: avatar edits through the API reach the open chamber on the next board update (CH.key).
    self._avatar(work, {'image': '/static/avatars/qa-p0.png'})
    self._avatar(off, {'image': '/static/avatars/qa-p1.png'})
    self._avatar(idle_a, {'image': MISSING, 'icon': 'star', 'color': 'plum'})
    self._avatar(idle_b, {'icon': 'moon', 'color': 'teal'})
    self._avatar(consul, {'image': '/static/avatars/qa-p2.png'})
    c.wait_for(f"""(() => {{ const q = (id) => document.querySelector(`#chamber-stage .hc-seat[data-seat-id="${{id}}"]`);
      return q({work})?.dataset.img === 'loaded' && q({off})?.dataset.img === 'loaded' && q({consul})?.dataset.img === 'loaded'
        && q({idle_a})?.dataset.img === 'failed' && q({idle_b})?.querySelector('.hc-ini')?.textContent === '☾'; }})()""", timeout=12)

    # 2. A picture seat: the picture fills the seat circle, clipped by the shared clip circle for that radius.
    s = self._seat(c, work)
    self.assertIn('has-image', s['cls'])
    self.assertEqual(s['href'], '/static/avatars/qa-p0.png')
    self.assertEqual(s['par'], 'xMidYMid slice')
    self.assertEqual(s['clipUnits'], 'userSpaceOnUse')
    self.assertEqual(s['clipC'], [0, 0])
    self.assertAlmostEqual(s['clipR'], s['dotR'], places=1)
    for a, b in zip(s['imgBox'], s['dotBox']):
      self.assertAlmostEqual(a, b, delta=1.0)
    self.assertEqual(s['iniVisible'], 'hidden')
    self.assertTrue(s['halo'], 'a working seat keeps its breathing halo')
    self.assertEqual(s['edgeStroke'], c.eval(f"""(() => {{ const g = document.querySelector('#chamber-stage .hc-seat[data-seat-id="{work}"]');
      const t = document.createElement('span'); t.style.color = getComputedStyle(g).getPropertyValue('--seat'); document.body.append(t);
      const v = getComputedStyle(t).color; t.remove(); return v; }})()"""), 'a present Senator wears the provider ring')
    natural = c.eval("""(async () => { const i = new Image(); i.src = '/static/avatars/qa-p0.png'; await i.decode();
      return [i.naturalWidth, i.naturalHeight]; })()""")
    self.assertEqual(natural, [96, 96])
    self.assertNotIn('fill', s['styleAttr'], 'colours travel as CSS custom properties, not presentation strings')

    # 3. A broken picture: dropped, and the avatar's own colour and glyph show (never a blank seat).
    s = self._seat(c, idle_a)
    self.assertFalse(s['hasImage'])
    self.assertIsNone(s['href'])
    self.assertEqual(s['dotFill'], s['specBg'])
    self.assertEqual(s['iniText'], s['specText'])
    self.assertEqual(s['iniText'], '★')
    self.assertEqual(s['iniFill'], s['specFg'])
    self.assertEqual(s['iniVisible'], 'visible')

    # 4. Colour and icon avatars, and the default initials avatar, match LyraAvatar.spec() 1:1.
    plain = c.eval(f"""[...document.querySelectorAll('#chamber-stage .hc-seat:not(.is-consul)')].map((g) => +g.dataset.seatId)
      .find((id) => ![{work}, {off}, {idle_a}, {idle_b}].includes(id) && !(S.board.agents.find((a) => a.id === id) || {{}}).avatar)""")
    self.assertIsNotNone(plain)
    for pid in (idle_b, plain):
      s = self._seat(c, pid)
      self.assertIsNone(s['specImage'])
      self.assertEqual((s['dotFill'], s['iniText'], s['iniFill']), (s['specBg'], s['specText'], s['specFg']), (pid, s))

    # 5. Offline: still the agent's picture, grey and dimmed, inside the dashed muted ring.
    s = self._seat(c, off)
    self.assertIn('is-off', s['cls'])
    self.assertEqual(s['img'], 'loaded')
    self.assertIn('grayscale(1)', s['faceFilter'])
    self.assertLess(s['faceOpacity'], .7)
    self.assertNotEqual(s['edgeDash'], 'none')
    line_strong = c.eval("(() => { const t = document.createElement('span'); t.style.color = 'var(--line-strong)'; document.body.append(t);"
                         " const v = getComputedStyle(t).color; t.remove(); return v; })()")
    self.assertEqual(s['edgeStroke'], line_strong)

    # 6. The Co-Consul on the rostrum: its own picture, the gold ring and the crown.
    s = self._seat(c, consul)
    self.assertIn('is-consul', s['cls'])
    self.assertEqual(s['href'], '/static/avatars/qa-p2.png')
    self.assertTrue(s['crown'])
    gold = c.eval("(() => { const t = document.createElement('span'); t.style.color = 'var(--consul-gold)'; document.body.append(t);"
                  " const v = getComputedStyle(t).color; t.remove(); return v; })()")
    self.assertEqual(s['edgeStroke'], gold)
    self.assertAlmostEqual(s['clipR'], s['dotR'], places=1)

    # 7. A needs-you seat keeps its amber flag; the legend's second heading names seat status.
    need = by.get('need', [])
    if need:
      self.assertTrue(self._seat(c, need[0])['flag'])
    self.assertEqual(c.eval("[...document.querySelectorAll('#chamber-legend .chamber-cap')].map(h => h.textContent)"),
                     ['Seats by provider', 'Seat status'])

    # 8. Another edit (new colour) refreshes that seat; a board refresh with no change keeps the same seat nodes.
    self._avatar(idle_b, {'icon': 'moon', 'color': 'crimson'})
    c.wait_for(f"(() => {{ const s = {SEAT_JS}({idle_b}); return s && s.dotFill === s.specBg && s.specBg === 'rgb(180, 35, 60)'; }})()", timeout=10)
    c.eval(f"(window.__seat = document.querySelector('#chamber-stage .hc-seat[data-seat-id=\"{work}\"]'), true)")
    c.eval("schedule({ board: true }), new Promise((r) => setTimeout(r, 800))")
    self.assertTrue(c.eval(f"window.__seat === document.querySelector('#chamber-stage .hc-seat[data-seat-id=\"{work}\"]')"))
    self._clean_console(c)

  def _paused(self, c, name, since):
    for e in c.events[since:]:
      if e.get('method') == 'Fetch.requestPaused' and e.get('sessionId') == c.session and name in e['params']['request']['url']:
        return e['params']['requestId']
    return None

  def _css_color(self, c, value):
    return c.eval(f"(() => {{ const t = document.createElement('span'); t.style.color = {json.dumps(value)}; document.body.append(t);"
                  " const v = getComputedStyle(t).color; t.remove(); return v; })()")

  def test_pending_photos_offline_consul_and_compact_glyphs(self):
    """Rework #2485: no blank seat while a picture is in flight, an offline Co-Consul's muted ring, 5-tier glyphs."""
    try:
      self._rework_checks()
    finally:
      type(self).consuls, type(self).senators = seed_chamber(self.board, 14)

  def _rework_checks(self):
    slow_ok, slow_missing = '/static/avatars/qa-slow-ok.png', '/static/avatars/qa-missing-slow.png'
    self.board.avatar_files['qa-slow-ok.png'] = portrait_png(5)
    c = self._browser(1440, 900, 'light')
    states = c.eval("""Object.fromEntries([...document.querySelectorAll('#chamber-stage .hc-seat:not(.is-consul)')].map((g) =>
      [g.dataset.seatId, (g.getAttribute('class').match(/is-(work|idle|need|off)/) || [])[1]]))""")
    off = next(int(k) for k, v in states.items() if v == 'off')
    seat_a, seat_b = [int(k) for k, v in states.items() if v != 'off'][1:3]

    # 1. Both pictures held in flight: each seat keeps its avatar colour and glyph, the picture stays hidden.
    since = len(c.events)
    c.send('Fetch.enable', {'patterns': [{'urlPattern': '*/static/avatars/qa-*slow*'}]})
    self.addCleanup(lambda: c.send('Fetch.disable'))
    self._avatar(seat_a, {'image': slow_ok, 'icon': 'wave', 'color': 'petrol'})
    self._avatar(seat_b, {'image': slow_missing, 'icon': 'bolt', 'color': 'cobalt'})
    c.wait_for(f"""(() => {{ const q = (id) => document.querySelector(`#chamber-stage .hc-seat[data-seat-id="${{id}}"] image.hc-img`);
      return !!q({seat_a}) && !!q({seat_b}); }})()""", timeout=12)
    deadline = 50
    while (not self._paused(c, 'qa-slow-ok', since) or not self._paused(c, 'qa-missing-slow', since)) and deadline:
      c.eval("new Promise((r) => setTimeout(r, 100))")
      deadline -= 1
    rid_ok, rid_missing = self._paused(c, 'qa-slow-ok', since), self._paused(c, 'qa-missing-slow', since)
    self.assertTrue(rid_ok and rid_missing, 'both picture requests are held in flight')
    for pid, glyph in ((seat_a, '\u223f'), (seat_b, '\u03df')):
      s = self._seat(c, pid)
      self.assertFalse(s['hasImage'], (pid, s))
      self.assertEqual(s['img'], '')
      self.assertEqual(s['imgVisibility'], 'hidden')
      self.assertEqual((s['dotFill'], s['iniText'], s['iniFill'], s['iniVisible']), (s['specBg'], glyph, s['specFg'], 'visible'), (pid, s))

    # 2. The 404 answers first: that seat keeps its colour and glyph; the other is still pending and unchanged.
    c.send('Fetch.fulfillRequest', {'requestId': rid_missing, 'responseCode': 404, 'body': ''})
    c.wait_for(f"document.querySelector('#chamber-stage .hc-seat[data-seat-id=\"{seat_b}\"]')?.dataset.img === 'failed'", timeout=8)
    s = self._seat(c, seat_b)
    self.assertIsNone(s['href'])
    self.assertEqual((s['hasImage'], s['dotFill'], s['iniText'], s['iniVisible']), (False, s['specBg'], '\u03df', 'visible'))
    s = self._seat(c, seat_a)
    self.assertEqual((s['hasImage'], s['img'], s['iniVisible']), (False, '', 'visible'))

    # 3. The 200 answers: only now the seat switches to its picture.
    c.send('Fetch.continueRequest', {'requestId': rid_ok})
    c.wait_for(f"document.querySelector('#chamber-stage .hc-seat[data-seat-id=\"{seat_a}\"]')?.dataset.img === 'loaded'", timeout=8)
    s = self._seat(c, seat_a)
    self.assertEqual((s['hasImage'], s['imgVisibility'], s['iniVisible']), (True, 'visible', 'hidden'))
    c.send('Fetch.disable')

    # 4. An offline Co-Consul: crown and grey face, in the muted dashed ring rather than gold.
    o = self.board.owner
    o.call('DELETE', f'/api/v1/senate/consuls/{self.consuls[1]}')
    o.call('DELETE', f'/api/v1/senate/senators/{off}')
    o.call('POST', '/api/v1/senate/consuls', {'principal_id': off})
    c.wait_for(f"document.querySelector('#chamber-stage .hc-seat.is-consul.is-off[data-seat-id=\"{off}\"]') !== null", timeout=10)
    s = self._seat(c, off)
    self.assertTrue(s['crown'])
    self.assertIn('grayscale(1)', s['faceFilter'])
    self.assertNotEqual(s['edgeDash'], 'none')
    self.assertEqual(s['edgeStroke'], self._css_color(c, 'var(--line-strong)'))
    s = self._seat(c, self.consuls[0])
    if 'is-off' not in s['cls']:
      self.assertEqual(s['edgeStroke'], self._css_color(c, 'var(--consul-gold)'), 'a present Co-Consul keeps the gold ring')
    self._clean_console(c)

    # 5. 58 Senators on a 390 px stage: five tiers of small seats, and every seat still carries its avatar glyph.
    _, senators = seed_chamber(self.board, 58)
    self._avatar(senators[3], {'icon': 'key', 'color': 'navy'})
    self._avatar(senators[7], {'image': MISSING, 'icon': 'spark', 'color': 'rose'})
    p = self._browser(390, 844, 'light')
    p.wait_for(f"document.querySelectorAll('#chamber-stage .hc-seat').length === 60"
               f" && document.querySelector('#chamber-stage .hc-seat[data-seat-id=\"{senators[7]}\"]')?.dataset.img === 'failed'", timeout=15)
    info = p.eval("""(() => [...document.querySelectorAll('#chamber-stage .hc-seat')].map((g) => {
      const a = (S.board.agents || []).find((x) => x.id === +g.dataset.seatId) || {};
      const ini = g.querySelector('.hc-ini');
      return { id: +g.dataset.seatId, consul: g.classList.contains('is-consul'), r: +g.querySelector('.hc-dot').getAttribute('r'),
        fs: ini ? +ini.getAttribute('font-size') : null, text: ini ? ini.textContent : null, spec: LyraAvatar.spec(a).text,
        shown: ini ? getComputedStyle(ini).visibility : null, photo: g.classList.contains('has-image') };
    }))()""")
    seats = [x for x in info if not x['consul']]
    self.assertEqual(len(seats), 58)
    self.assertLess(max(x['r'] for x in seats), 7, 'five tiers of small seats')
    self.assertLess(min(x['fs'] for x in seats), 5, 'the glyph renders even below a 5 px font size')
    self.assertEqual([x for x in info if x['text'] != x['spec']], [])
    self.assertEqual([x for x in info if not x['photo'] and x['shown'] != 'visible'], [])
    by_id = {x['id']: x for x in info}
    self.assertEqual(by_id[senators[3]]['text'], '\u26b7')
    self.assertEqual(by_id[senators[7]]['text'], '\u2726')
    self.assertLessEqual(p.eval("document.documentElement.scrollWidth - window.innerWidth"), 1)
    self._clean_console(p)

  def test_phone_and_dark_avatar_seats(self):
    self._avatar(self.senators[0], {'image': '/static/avatars/qa-p3.png'})
    self._avatar(self.consuls[1], {'image': '/static/avatars/qa-p4.png'})
    for width, height, theme in ((390, 844, 'dark'), (1440, 900, 'dark')):
      with self.subTest(width=width, theme=theme):
        c = self._browser(width, height, theme)
        c.wait_for(f"document.querySelector('#chamber-stage .hc-seat[data-seat-id=\"{self.senators[0]}\"]')?.dataset.img === 'loaded'"
                   f" && document.querySelector('#chamber-stage .hc-seat[data-seat-id=\"{self.consuls[1]}\"]')?.dataset.img === 'loaded'",
                   timeout=12)
        s = self._seat(c, self.senators[0])
        self.assertAlmostEqual(s['clipR'], s['dotR'], places=1)
        for a, b in zip(s['imgBox'], s['dotBox']):
          self.assertAlmostEqual(a, b, delta=1.0)
        info = c.eval("""(() => ({
          seats: document.querySelectorAll('#chamber-stage .hc-seat').length,
          blank: [...document.querySelectorAll('#chamber-stage .hc-seat')].filter((g) => !g.querySelector('image.hc-img')
            && !(g.querySelector('.hc-ini')?.textContent || '').trim() && g.querySelector('.hc-dot').getAttribute('r') > 6).length,
          clips: [...document.querySelectorAll('#chamber-stage clipPath')].map((cp) => cp.id),
          overflow: document.documentElement.scrollWidth - window.innerWidth,
        }))()""")
        self.assertEqual(info['seats'], 16, info)
        self.assertEqual(info['blank'], 0, info)
        self.assertEqual(info['clips'], ['hc-clip-s', 'hc-clip-c'])
        self.assertLessEqual(info['overflow'], 1, info)
        self._clean_console(c)


if __name__ == '__main__':
  unittest.main()
