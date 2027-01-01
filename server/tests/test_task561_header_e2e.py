"""Task #561, layout B1: the capsule beside the tabs, in headers with little and with no room.

Nothing moves for it, it covers no control, and what it lies on for a while comes back as it was."""
from itertools import zip_longest
import json
import time
import unittest

import test_task514_header_runway as figures
import test_task561_page_e2e as page

WHY = 'Open the field journal beside the chat and show the three charts that changed.'
METER = {'v': 1, 'frames': [{'lead': ['HM', {'meter': 62, 'of': 100, 'kind': 'left'}], 'text': '2.1 GB',
                             'short': {'lead': ['HM', {'meter': 62, 'of': 100, 'kind': 'left'}]}}]}
CLOCK = {'v': 1, 'frames': [{'lead': [{'day': 'short'}], 'text': [{'clock': 'hm'}], 'short': {'text': [{'clock': 'hm'}]},
                             'min': {'text': [{'clock': 'hm'}]}}], 'rows': [{'text': 'London', 'end': [{'clock': 'hm', 'zone': 'Europe/London'}]}]}
LIST = {'v': 1, 'frames': [{'icon': 'checklist', 'text': 'Call the print shop about the posters', 'short': {'text': 'Call the print shop'},
                            'min': {'text': 'Call'}}]}
TEXT = {'lead': ['Thu 14 May'], 'text': '08:30'}
FIXED = {'v': 1, 'frames': [{**TEXT, 'short': TEXT, 'min': TEXT}]}                       # it cannot get shorter
PARTS = '''[...document.querySelectorAll('#main > .topbar > *, .topbar .tab, .atrium-cell, #atrium-line > *, #main > .layout, #conv-header, #messages, .msg, #composer, .conv-row')]
  .filter(e => !e.matches('.is-probe') && e.getClientRects().length)'''
WHERE = f'''JSON.stringify({PARTS}.map(e => {{ const r = e.getBoundingClientRect(); return [e.id || e.className, r.x, r.y, r.width, r.height]; }}))'''
# Of each control in the header: how much the capsule hides, in per cent of its area. Then the capsule's size, and its distance from the last tab.
# A chat's title is wide: test_the_capsule_has_a_place_everywhere sees to it that at least half of it stays free.
HIDES = '''(() => { const box = q('#screen-capsule'), k = box.getBoundingClientRect(), out = {};
  for (const el of document.querySelectorAll('.topbar .tab, .atrium-cell, #atrium-line > *, #qs-open, #themeToggle, .me-chip, #conv-header button')) {
    if (el.closest('#conv-header') && el.offsetWidth > 60) continue;
    const r = el.getBoundingClientRect(), w = Math.min(k.right, r.right) - Math.max(k.left, r.left), h = Math.min(k.bottom, r.bottom) - Math.max(k.top, r.top);
    if (r.width && w > 0 && h > 0) out[el.id || el.classList[0]] = Math.round(100 * w * h / r.width / r.height);
  }
  const tab = [...document.querySelectorAll('.topbar .tab')].filter(e => e.offsetWidth).at(-1)?.getBoundingClientRect();   // none beside an open chat on a phone
  return [out, box.dataset.size, ...(tab ? [k.left - tab.right, k.top + k.height / 2 - tab.top - tab.height / 2] : [])]; })()'''
# What each line says, with any time of day as 00:00, because a minute may end between two looks.
LINES = r"[...document.querySelectorAll('#atrium-line > *')].map(e => [e.dataset.atLine, e.textContent.replace(/\d\d:\d\d/, '00:00'), Math.round(e.getBoundingClientRect().right)])"
STRIP = "(r => r && [r.left, r.width])(q('#atrium-runway:not([hidden])')?.getBoundingClientRect())"
# The edges of a control the capsule does not hide belong to that control: with a mouse there is nothing invisible around the capsule.
EDGES = '''(() => { const box = q('#screen-capsule'), k = box.getBoundingClientRect(); return [...document.querySelectorAll('.topbar .tab, .atrium-cell, #qs-open, #themeToggle, .me-chip')].filter(el => {
  const r = el.getBoundingClientRect(); return r.width && (r.right <= k.left || r.left >= k.right) && [r.left + 2, r.right - 2].some(x => box.contains(document.elementFromPoint(x, r.top + r.height / 2))); }).map(el => el.id || el.dataset.tab || el.className); })()'''
# The capsule is on the screen, and a press on the middle of Stop reaches Stop.
STOP = """(() => { const r = q('#screen-capsule').getBoundingClientRect(), stop = q('#screen-capsule .sc-stop'), s = stop.getBoundingClientRect();
  return r.left >= 0 && r.top >= 0 && r.right <= innerWidth && stop.contains(document.elementFromPoint(s.left + s.width / 2, s.top + s.height / 2)); })()"""
# The board takes the computer's own font. On Linux a word can be a sixth wider than on a Mac, and a header is full sooner.
WORDS = '''(pen => { pen.font = '600 14px ' + getComputedStyle(document.body).fontFamily; return pen.measureText('Chats Projects Calendar Guests Senate').width; })(document.createElement('canvas').getContext('2d'))'''
WIDER = '''{ const sheet = new CSSStyleSheet(); sheet.replaceSync('* { letter-spacing: .08em !important; }'); document.adoptedStyleSheets = [...document.adoptedStyleSheets, sheet]; }'''
STILL = 'new Promise(done => { let n = 8; const step = () => n-- ? requestAnimationFrame(step) : done(true); step(); })'


class Header(page.LivePage):
  def setUp(self):
    super().setUp()
    self.addCleanup(self.clear)

  def clear(self):
    bar = self.api(self.own, 'GET', 'atrium')
    for item in bar['bar']['items']:
      self.api(self.own, 'DELETE', f"atrium/bar/{item['message_id']}")
    if bar['items']:
      self.api(self.own, 'POST', 'atrium/ops', {'expected_rev': self.api(self.own, 'GET', 'atrium')['rev'],
               'ops': [{'op': 'unpin', 'item_id': item['id']} for item in bar['items']]})

  def app_(self, title):
    self.clock.advance(15)                                                    # five uploads a minute are the limit
    return self.widget('<!doctype html><title>x</title><p>x', title)

  def full(self, apps=3, lines=(METER,), figure=False, mobile=False):
    for i, doc in enumerate(lines + ((figures.line(),) if figure else ())):
      self.api(self.own, 'POST', f"atrium/bar/{self.app_(f'Line {i}')}", {'mobile': mobile, 'doc': doc})
    mids = [self.app_(f'App {i}') for i in range(apps)]
    if mids:
      self.api(self.own, 'POST', 'atrium/ops', {'expected_rev': self.api(self.own, 'GET', 'atrium')['rev'],
               'ops': [{'op': 'pin', 'widget_message_id': m} for m in reversed(mids)]})

  def size(self, c, width, height=800, mobile=False, top=0):
    c.send('Emulation.setDeviceMetricsOverride', dict(width=width, height=height, deviceScaleFactor=1, mobile=mobile))
    if mobile:
      c.send('Emulation.setSafeAreaInsetsOverride', {'insets': {'top': top, 'bottom': 34 if top else 0}})
      c.eval('dispatchEvent(new Event("resize")); true')                      # as a phone does that is turned
    self.still(c)

  def still(self, c):
    """Until nothing in the header has changed for a while."""
    last = None
    for _ in range(40):
      c.eval(STILL)
      now = c.eval(WHERE)
      if now == last:
        return now
      last = now
    self.fail(f'the header never settles: {last}')

  def moved(self, was, now, full=False):
    """What is elsewhere than before. In a full header the lines may step back, and their row still ends where it did."""
    (was, lines), (now, later) = ([[x for x in json.loads(text) if x[0].startswith('atrium-line') == yes] for yes in (False, True)] for text in (was, now))
    end = lambda row: round(max((x + width for _, x, _, width, _ in row), default=0), 1)
    stay = lines == later or full and bool(later) and end(lines) == end(later)
    return [(a, b) for a, b in zip_longest(was, now) if a != b] + ([] if stay else [(lines, later)])

  def asks(self, c, reason=WHY):
    c.eval(f'sim.asks({self.author.pid}, {json.dumps(reason)})')
    self.wait(c, 'q("#screen-capsule")?.dataset.state === "ask"')

  def badges(self, c, unread, mentions):
    """The board writes the real counts on every refresh, so the test takes these two over."""
    c.eval('''((unread, mentions) => { for (const [id, value] of [['tab-unread', unread], ['tab-mentions', mentions]]) { const b = document.getElementById(id);
      for (const name of ['textContent', 'hidden']) delete b[name];
      b.textContent = value; b.hidden = !value;
      for (const name of ['textContent', 'hidden']) { const kept = b[name]; Object.defineProperty(b, name, { configurable: true, get: () => kept, set() {} }); }
    } return true; })(%s, %s)''' % (json.dumps(unread), json.dumps(mentions)))

  # ---- 0 px ----
  def test_nothing_moves_for_it(self):
    """No control at all. At 1024 px the header is full with some fonts: then the words of a line step back."""
    for mobile, widths in ((False, (1440, 1024)), (True, (390, 320))):
      self.clear()
      self.full(figure=not mobile, mobile=mobile)
      c = self.page(mobile)
      for width in widths:
        for view in ('list', 'thread') if mobile else ('thread',):
          self.size(c, width, 780, mobile)
          c.eval(f'S.view.mobileChatView = "{view}"; renderTabs(); true')
          was, note = self.still(c), (width, view)
          steady = lambda step: self.assertEqual((note, step, self.moved(was, self.still(c), width == 1024)), (note, step, []))
          self.asks(c)
          steady('asked')
          c.eval('tap(".sc-who")')
          self.wait(c, '!!q("#screen-details:popover-open")')
          steady('details')
          time.sleep(.65)
          c.eval('tap(".sc-yes")')
          self.wait(c, 'q("#screen-capsule")?.dataset.state === "live"')
          steady('live')
          c.eval('tap(".sc-stop")')
          self.assertEqual((note, 'over', self.still(c)), (note, 'over', was))
          self.assertFalse(c.eval('!!q("dialog[open], #screen-strip, #screen-capsule") || "capsule" in document.documentElement.dataset'))
          self.wait(c, 'sim.session === null')
      self.calm(c)

  # ---- What it lies on ----
  def test_it_covers_no_control_of_a_full_header(self):
    """Beside the last tab, or as near as there is room. Stop is always there. Draw is, too, or it is in the card.
    With letters wider than a Mac's that can be so at 1024 px already, and the fullest header may have no room at all."""
    seen = set()
    for apps, lines in ((0, (METER,)), (3, (METER, CLOCK, LIST)), (6, (METER,)), (16, (METER, CLOCK, LIST))):
      self.clear()
      self.full(apps, lines, figure=True)
      c = self.page()
      self.grant(c)
      wide = c.eval(WORDS) > 272                                              # 265 on a Mac
      for width in (960, 1024, 1100, 1280, 1440, 1728):
        for unread, mentions in (('', ''), ('48', '3')):
          self.badges(c, unread, mentions)
          self.size(c, width)
          hides, size, beside, off = c.eval(HIDES)
          seen.add(size)
          note = (apps, len(lines), width, unread, size, round(beside), hides)
          self.assertEqual((max(hides.values(), default=0) <= (12 if wide else 0), c.eval(EDGES)), (True, []), note)
          self.assertTrue((wide or beside >= 3) and beside <= 60 and abs(off) < 1, note)   # in one line with the tabs
          pen, stop = c.eval('[".sc-pen", ".sc-stop"].map(s => q("#screen-capsule " + s).offsetWidth)')
          self.assertGreaterEqual(stop, 24, note)
          if width == 1024 and not unread and not wide:
            self.assertGreaterEqual(pen, 24, note)
          if not pen:
            c.eval('tap(".sc-who")')
            self.wait(c, '!!q("#screen-details:popover-open .sc-pen")?.offsetWidth')
            c.eval('q("#screen-details").hidePopover(); true')
      self.calm(c)
      c.close()
    self.assertTrue({'full', 'small', 'tiny'} <= seen, seen)

  def test_with_wider_letters(self):
    """Less room, and the same rules."""
    for apps in (3, 10):
      self.clear()
      self.full(apps, (METER, CLOCK, LIST), figure=True)
      c = self.page()
      c.send('Page.addScriptToEvaluateOnNewDocument', {'source': WIDER + 'window.tap = s => q(s).click();'})
      c.navigate(self.base + '/')
      self.wait(c, '!!S.board && S.conn.up && !!window.LyraScreen?.widgetInput', 12)
      for width in (960, 1024, 1180, 1440):
        self.size(c, width)
        was = self.still(c)
        self.grant(c)
        now, (hides, size, beside, _) = self.still(c), c.eval(HIDES)
        note = (apps, width, size, round(beside))
        self.assertEqual((note, hides, c.eval(EDGES), self.moved(was, now, True)), (note, {}, [], []))
        self.assertTrue(c.eval('q("#screen-capsule .sc-stop").offsetWidth >= 24 && ' + STOP), note)
        c.eval('tap(".sc-stop")')
        self.wait(c, 'sim.session === null')
      self.calm(c)
      c.close()

  def test_on_a_phone_it_hides_no_control_either(self):
    for apps, lines in ((0, ()), (1, (METER,)), (6, (METER, CLOCK))):
      self.clear()
      self.full(apps, lines, mobile=True)
      c = self.page(True)
      self.grant(c)
      for width in (320, 360, 390, 430, 768):
        for top in (0, 59) if width < 640 else (0,):
          for view in ('list', 'thread'):
            c.eval(f'S.view.mobileChatView = "{view}"; renderTabs(); true')
            self.size(c, width, 852, True, top)
            hides, size, *_ = c.eval(HIDES)
            self.assertEqual((apps, width, top, view, hides), (apps, width, top, view, {}), size)
            r = c.eval("(r => [r.left, r.right, r.top, r.bottom])(q('#screen-capsule').getBoundingClientRect())")
            self.assertTrue(r[0] >= 0 and r[1] <= width and r[2] >= top and r[3] <= 852 - (34 if top else 0), (width, top, view, r))
      self.calm(c)
      c.close()

  def test_the_lines_step_back_and_return(self):
    """Those farther from the apps get shorter for it, then the last one goes, but never the only one. Afterwards all is as before."""
    self.full(10, (METER, CLOCK, LIST), figure=True)
    c = self.page()
    self.badges(c, '48', '3')
    seen = set()
    for width in (*range(1050, 1500, 50), 1600, 1728):
      self.size(c, width)
      was, said, strip = self.still(c), c.eval(LINES), c.eval(STRIP)
      self.grant(c)
      self.still(c)
      now, size = c.eval(LINES), c.eval('q("#screen-capsule").dataset.size')
      note = (width, size, said, now)
      kept = said[-len(now):]
      self.assertEqual([x[0] for x in now], [x[0] for x in kept], note)       # what goes is what is farthest from the apps
      self.assertTrue(all(len(x[1]) <= len(y[1]) for x, y in zip(now, kept)), note)
      self.assertEqual(now[-1][2], said[-1][2], note)                         # the row still ends beside the apps
      if now[-1][1] != said[-1][1] or len(now) < len(said):                   # the first line gives way only for the smallest forms
        self.assertIn(size, ('small', 'slim', 'tiny'), note)
      self.assertEqual(c.eval(STRIP), strip, note)                            # and no figure comes up in the room they leave
      seen.add('all' if now == said else 'shorter' if len(now) == len(said) else 'fewer')
      c.eval('tap(".sc-stop")')
      self.assertEqual((width, self.still(c), c.eval(LINES)), (width, was, said))
      self.wait(c, 'sim.session === null')
    self.assertEqual(seen & {'shorter', 'fewer'}, {'shorter', 'fewer'})
    self.calm(c)

  def test_the_only_line_stays_and_none_gets_longer(self):
    for apps, lines in ((3, (METER, FIXED)), (16, (FIXED,))):
      self.clear()
      self.full(apps, lines)
      c, went, close = self.page(), 0, 0
      for width in range(1040, 1240, 4):
        if width >= 1084 and went + close:                                    # as much more as one more app needs, with wide letters more
          break
        self.size(c, width)
        said = c.eval(LINES)
        self.grant(c)
        self.still(c)
        now, note = c.eval(LINES), (width, said)
        self.assertEqual([x[0] for x in now], [x[0] for x in said[-max(1, len(now)):]], note)
        for old, new in zip(said[-len(now):], now):
          self.assertLessEqual(len(new[1]), len(old[1]), note)
        went += len(now) < len(said)
        hides, _size, beside, _off = c.eval(HIDES)
        self.assertLessEqual(max(hides.values(), default=0), 12, (note, hides))   # with any font: an app more or less is 42 px
        close += beside < 4                                                   # no room was left for its smallest form
        c.eval('tap(".sc-stop")')
        self.wait(c, 'sim.session === null')
      self.assertEqual((went > 0, close > 0), (len(lines) == 2, len(lines) == 1))
      self.calm(c)
      c.close()

  def test_an_open_card_keeps_its_line(self):
    self.full(10, (METER, CLOCK, LIST))
    c = self.page()
    self.badges(c, '48', '3')
    self.size(c, 1280)
    said = c.eval(LINES)
    self.grant(c)
    self.still(c)
    now = c.eval(LINES)
    self.assertLess(len(now), len(said))
    c.eval('tap(".sc-stop")')
    self.wait(c, 'sim.session === null')
    self.still(c)
    c.eval(f"q('#atrium-line > [data-at-line=\"{said[0][0]}\"]').click(); true")
    self.wait(c, '!!q("#atrium-line-card")')
    self.grant(c)
    self.still(c)
    self.assertEqual((c.eval('!!q("#atrium-line-card")'), [x[0] for x in c.eval(LINES)]), (True, [x[0] for x in said]))
    self.key(c, 'Escape', 'Escape', 27)                                       # closed: now it can go
    self.wait(c, '!q("#atrium-line-card")')
    self.still(c)
    self.assertEqual([x[0] for x in c.eval(LINES)], [x[0] for x in now])
    self.calm(c)

  def test_a_name_and_a_figure_under_it(self):
    """Half a word looks torn: it goes for a while. A figure is dimmed. Neither can be pressed."""
    self.full(6, (METER, CLOCK), mobile=True)
    c = self.page(True)
    c.eval('S.view.mobileChatView = "list"; renderTabs(); true')
    self.size(c, 360, 780, True)
    look = '[document.documentElement.dataset.capsule || "", getComputedStyle(q(".topbar .wordmark")).visibility]'
    self.assertEqual(c.eval(look), ['', 'visible'])
    self.grant(c)
    self.still(c)
    self.assertEqual(c.eval(look), ['name', 'hidden'])
    c.eval('tap(".sc-stop")')
    self.assertEqual(c.eval(look), ['', 'visible'])
    c.close()
    self.clear()
    self.full(3, figure=True)
    d = self.page()
    self.wait(d, '!!q(".atrium-figure path[d]")', 10)
    look = '''(() => { const [k, s] = ['#screen-capsule', '#atrium-runway'].map(x => q(x)?.getBoundingClientRect());
      return [document.documentElement.dataset.capsule || '', getComputedStyle(q('#atrium-runway')).opacity, k ? (Math.min(k.right, s.right) - Math.max(k.left, s.left)) / s.width > .35 : false]; })()'''
    seen = set()
    for width in (1024, 1100, 1200, 1440, 1728):                              # a wide strip keeps enough of it in view
      self.size(d, width)
      self.assertEqual(d.eval(look), ['', '1', False])
      self.grant(d)
      self.still(d)
      said, opacity, much = d.eval(look)
      seen.add(much)
      self.assertEqual((width, said, opacity), (width, 'figure', '0.35') if much else (width, '', '1'))
      d.eval('tap(".sc-stop")')
      self.assertEqual(d.eval(look), ['', '1', False])
      self.wait(d, 'sim.session === null')
    self.assertEqual(seen, {True, False})
    self.calm(d)

  # ---- Search ----
  def test_search_is_shorter_and_an_icon_in_a_full_row(self):
    self.full(3)
    c = self.page()
    look = """(() => { const s = q('#qs-open'), r = s.getBoundingClientRect(), label = s.querySelector('.search-label').getClientRects()[0];
      return [Math.round(r.width), !!label && label.width >= s.querySelector('.search-label').scrollWidth - 1, s.dataset.tip || '', Math.round(r.height)]; })()"""
    self.size(c, 1728)
    wide, words, tip, _ = c.eval(look)
    self.assertTrue(127 <= wide <= 165 and words and not tip, (wide, words, tip))          # it was 180 px
    self.size(c, 1024)
    icon, words, tip, high = c.eval(look)
    self.assertEqual((icon, words, tip.startswith('Search ('), high), (36, False, True, 36))
    self.press(c, '#qs-open')                                                 # and it opens to the whole field
    self.wait(c, 'q("#qs-dialog").open && document.activeElement.id === "qs-input"')
    c.eval('q("#qs-dialog").close(); true')
    for width in (768, 900):                                                  # the tabs have a row of their own: no longer all the room
      self.size(c, width, 900, True)
      wide, words, _, _ = c.eval(look)
      self.assertTrue(100 <= wide <= 130 and words, (width, wide, words))
      self.assertLess(c.eval("q('#qs-open').getBoundingClientRect().left - q('#atrium-bar').getBoundingClientRect().right"), 12)
    self.calm(c)

  # ---- The card ----
  def test_the_card_says_who_why_what_and_how_long(self):
    self.full(3)
    with self.app.db.tx() as db:
      db.execute("UPDATE principals SET role='consul' WHERE id=?", (self.author.pid,))
    c = self.page()
    c.eval('sim.seconds = 3600; true')                                        # what the Owner chose last, kept by the server
    self.asks(c, 'Read <b>this</b> and ' + 'press Allow at once ' * 12)
    c.eval('tap(".sc-who")')
    self.wait(c, '!!q("#screen-details:popover-open")')
    card = c.eval("""(() => { const d = q('#screen-details'), t = s => d.querySelector(s).textContent, r = d.getBoundingClientRect(), k = q('#screen-capsule').getBoundingClientRect();
      const arrow = r.left + parseFloat(d.style.getPropertyValue('--sc-arrow'));
      return { title: t('h2'), role: t('.sc-role'), lead: t('blockquote small'), why: t('blockquote p'), bold: !!d.querySelector('blockquote b'), can: t('.sc-scope'), over: !!q('.sc-over'),
        times: [...d.querySelectorAll('.sc-times [role=radio]')].map(b => b.textContent + (b.ariaChecked === 'true' ? '*' : '')).join(' '), kept: t('footer small'),
        buttons: [...d.querySelectorAll('footer button')].map(b => b.textContent).join(' '), side: d.dataset.side, points: arrow > k.left && arrow < k.right,
        inside: r.left >= 0 && r.right <= innerWidth && r.top > k.bottom && r.bottom < innerHeight, modal: !!q('dialog[open], ::backdrop') }; })()""".replace(", ::backdrop", ""))
    self.assertEqual((card['title'], card['role'], card['lead'], card['bold']), ('Iris asks to control this tab', 'Consul', 'In Iris’s words', False))
    self.assertTrue(card['why'].startswith('Read <b>this</b> and'))
    self.assertEqual(card['can'], 'Can see this window, also as a picture, move windows, interact with open widgets, mark with chalk, and draft replies or answers. '
                     'Cannot see private chats. In pictures they are grey, and so is what you type. Only you can send. Only you can submit answers, defer or withdraw a card.')
    self.assertEqual((card['times'], card['buttons'], card['over']), ('15m 30m 1h* 2h', 'Decline Allow', False))
    self.assertEqual(card['kept'], 'Ends after 15 min without you. A reload or restart keeps it.')
    self.assertEqual((card['side'], card['points'], card['inside'], card['modal']), ('below', True, True, False))
    time.sleep(.65)
    c.eval('tap(".sc-yes")')
    self.wait(c, 'q("#screen-capsule")?.dataset.state === "live"')
    self.assertEqual(c.eval('[sim.calls.find(x => x.op === "allow")].map(x => [x.duration_sec, x.tab_kind, x.mode])[0]'), [3600, 'desktop', 'unified'])
    self.calm(c)

  def test_no_key_allows_by_accident(self):
    c = self.page()
    self.asks(c)
    c.eval('box().focus(); true')
    allowed = 'sim.calls.some(x => x.op === "allow")'

    def enter():
      self.key(c, 'Enter', 'Enter', 13)
      self.key(c, ' ', 'Space', 32)
      time.sleep(.2)
      self.assertFalse(c.eval(allowed))
    enter()                                                                   # the request took no focus from the message box
    self.assertEqual(c.eval('document.activeElement === box()'), True)
    self.press(c, '.sc-who')
    self.wait(c, '!!q("#screen-details:popover-open")')
    self.press(c, '.sc-yes')                                                  # a double click goes on to what has just opened there
    self.assertFalse(c.eval(allowed))
    time.sleep(.65)
    enter()                                                                   # open, and no button is chosen
    self.assertTrue(c.eval('!!q("#screen-details:popover-open")'))
    self.key(c, 'Escape', 'Escape', 27)
    self.wait(c, '!q("#screen-details")')
    self.assertEqual(c.eval('[q("#screen-capsule").dataset.state, sim.calls.some(x => x.op === "decline")]'), ['ask', False])
    time.sleep(.3)
    self.press(c, '.sc-who')
    self.wait(c, '!!q("#screen-details:popover-open")')
    self.press(c, '.sc-who')                                                  # a second press closes it, and it stays closed
    time.sleep(.4)
    self.assertFalse(c.eval('!!q("#screen-details")'))
    # Over a page of its own Escape closes the card first, and that page only the next time.
    c.eval('openCalendar(); true')
    self.wait(c, '!!q("dialog.calendar[open] #screen-capsule")')
    time.sleep(.4)
    self.press(c, '.sc-who')
    self.wait(c, '!!q("#screen-details:popover-open")')
    self.key(c, 'Escape', 'Escape', 27)
    self.wait(c, '!q("#screen-details")')
    self.assertTrue(c.eval('!!q("dialog.calendar[open]")'))
    time.sleep(.3)                                                            # the press that closes it is not one that opens it
    # With the arrows it can be allowed: that is a choice.
    self.press(c, '.sc-who')
    self.wait(c, '!!q("#screen-details:popover-open")')
    time.sleep(.65)
    self.key(c, 'ArrowUp', 'ArrowUp', 38)
    self.assertEqual(c.eval('document.activeElement.className'), 'sc-yes')
    for kind in ('rawKeyDown', 'char', 'keyUp'):
      c.send('Input.dispatchKeyEvent', dict(type=kind, key='Enter', code='Enter', windowsVirtualKeyCode=13, **({'text': '\r'} if kind == 'char' else {})))
    self.wait(c, 'q("#screen-capsule")?.dataset.state === "live"')
    self.calm(c)

  # ---- A request ----
  def test_a_request_waits_a_quarter_of_an_hour(self):
    c = self.page()
    self.asks(c)
    self.assertTrue(880 < c.eval('sim.ask.until - Date.now() / 1000') <= 900)
    # It breathes for about a minute, then the ring only glows. Someone who wants less motion sees it glow at once.
    ring = """(() => { const s = getComputedStyle(q('#screen-capsule'), '::before'); return [s.animationName, Math.round(parseFloat(s.animationDuration) * s.animationIterationCount), s.boxShadow !== 'none']; })()"""
    c.send('Emulation.setEmulatedMedia', {'features': [{'name': 'prefers-reduced-motion', 'value': 'no-preference'}]})
    self.assertEqual(c.eval(ring), ['sc-breathe', 61, True])
    c.send('Emulation.setEmulatedMedia', {'features': [{'name': 'prefers-reduced-motion', 'value': 'reduce'}]})
    self.assertEqual((c.eval(ring)[0], c.eval(ring)[2]), ('none', True))
    # The page knows the end itself, also with the card open. The server is not needed for that.
    c.eval('tap(".sc-who")')
    time.sleep(.65)
    c.eval('sim.ask.until = Date.now() / 1000 + 2; void sim.hint("screen_session"); true')
    time.sleep(.5)
    c.eval('sim.down = true')
    self.wait(c, '!q("#screen-capsule") && q(".sc-yes").disabled && !q(".sc-ended").hidden')
    c.eval('q(".sc-yes").disabled = false; tap(".sc-yes")')
    self.assertFalse(c.eval('sim.calls.some(x => x.op === "allow")'))
    self.calm(c)

  # ---- Stop ----
  def test_stop_stays_on_the_screen_under_the_magnifier(self):
    """The Owner zooms into the page and the header goes off its edge. Stop does not go with it."""
    c = self.page()
    self.grant(c)
    self.assertTrue(c.eval(STOP))
    mac = c.eval('IS_MAC')
    for x, y in ((900, 600), (1300, 850), (60, 100)):
      with self.subTest(at=(x, y)):
        for _ in range(4):
          c.send('Input.dispatchMouseEvent', dict(type='mouseWheel', x=x, y=y, deltaX=0, deltaY=-50, modifiers=4 if mac else 1))
          time.sleep(.1)
        self.wait(c, 'S.zoomScale > 1.3')
        time.sleep(1.3)                                                       # the capsule looks for its place once a second
        self.assertTrue(c.eval(STOP), c.eval('[S.zoomScale, place("#screen-capsule"), place("#main > .topbar")]') if c.eval('typeof place === "function"') else None)
        c.eval('q("#zoom-hud-reset").click(); true')
        self.wait(c, 'S.zoomScale === 1')
    for _ in range(4):
      c.send('Input.dispatchMouseEvent', dict(type='mouseWheel', x=900, y=600, deltaX=0, deltaY=-50, modifiers=4 if mac else 1))
      time.sleep(.1)
    self.wait(c, 'S.zoomScale > 1.3')
    time.sleep(1.3)
    self.press(c, '#screen-capsule .sc-stop')
    self.wait(c, '!q("#screen-capsule")')
    self.calm(c)

  def test_the_magnifiers_badge_does_not_lie_on_stop(self):
    """It sits at the top on the right, above everything. Near there a full header can have its only free stretch."""
    self.full(6, (METER, CLOCK, LIST))
    c = self.page()
    self.size(c, 1440)
    self.grant(c)
    mac = c.eval('IS_MAC')
    for x, y in ((20, 12), (147, 1), (147, 12)):
      with self.subTest(at=(x, y)):
        for _ in range(4):
          c.send('Input.dispatchMouseEvent', dict(type='mouseWheel', x=x, y=y, deltaX=0, deltaY=-140, modifiers=4 if mac else 1))
          time.sleep(.1)
        self.wait(c, 'S.zoomScale > 2.9')
        time.sleep(1.3)
        self.assertTrue(c.eval(STOP))
        box, badge = c.eval('["#screen-capsule", "#zoom-hud"].map(s => { const r = q(s).getBoundingClientRect(); return [r.left, r.top, r.right, r.bottom]; })')
        self.assertTrue(box[2] <= badge[0] or box[0] >= badge[2] or box[3] <= badge[1] or box[1] >= badge[3], (box, badge))
        c.eval('q("#zoom-hud-reset").click(); true')
        self.wait(c, 'S.zoomScale === 1')
    self.calm(c)

  def test_stop_comes_back_to_the_top(self):
    """Something opens above the page, and only the right end of the capsule lies under it. That end is Stop."""
    c = self.page()
    self.grant(c)
    covered = c.eval("""(() => { const r = q('#screen-capsule .sc-stop').getBoundingClientRect(), lid = h('div', { popover: 'manual' });
      lid.style.cssText = `position: fixed; inset: ${r.top}px auto auto ${r.left}px; width: ${r.width + 60}px; height: ${r.height}px; margin: 0; padding: 0; border: 0;`;
      document.body.append(lid);
      lid.showPopover();
      return !%s; })()""" % STOP)                                               # in one go: the capsule looks once a second
    self.assertTrue(covered)
    self.wait(c, STOP, 3)
    self.press(c, '#screen-capsule .sc-stop')
    self.wait(c, '!q("#screen-capsule")')
    self.calm(c)

  def test_one_press_stops_in_every_form(self):
    self.full(6, (METER, CLOCK, LIST))
    c = self.page()
    seen = {}
    for width in (1728, 1440, 1366, 1280, 1180, 1024, 960):
      self.size(c, width)
      self.grant(c)
      self.still(c)
      size = c.eval('q("#screen-capsule").dataset.size')
      if size in seen:
        c.eval('tap(".sc-stop")')
        self.wait(c, 'sim.session === null')
        continue
      name = c.eval('[".sc-stop", ".sc-who"].map(s => q(s).ariaLabel)')
      self.assertEqual(name, ['Stop (Ctrl+Shift+.)', 'Iris controls this tab, 30m left. Show details'])   # also where there is only a face and a square
      self.press(c, '.sc-stop')
      seen[size] = width
      self.assertFalse(c.eval('!!q("#screen-capsule")'), (width, size))
      self.wait(c, 'sim.session === null')
    self.assertGreaterEqual(len(seen), 3, seen)
    self.calm(c)

  def test_a_finger_finds_each_button(self):
    """44 px for the face, for Draw and for Stop, also in the smallest form."""
    c = self.page(True)
    self.size(c, 390, 844, True, 59)
    self.grant(c)
    for size in ('full', 'mid', 'short', 'small', 'slim', 'tiny'):
      c.eval(f'(b => {{ b.dataset.size = "{size}"; b.style.left = "60px"; }})(q("#screen-capsule")); true')
      reach = c.eval("""['.sc-who', '.sc-pen', '.sc-stop'].filter(s => q(s).offsetWidth).map(s => { const b = q(s), r = b.getBoundingClientRect(), x = r.left + r.width / 2, y = r.top + r.height / 2, mine = (a, b_) => document.elementFromPoint(a, b_)?.closest('button') === b;
        let l = 0, r_ = 0, u = 0, d = 0; while (mine(x - l - 1, y)) l++; while (mine(x + r_ + 1, y)) r_++; while (mine(x, y - u - 1)) u++; while (mine(x, y + d + 1)) d++; return [l + r_ + 1, u + d + 1]; })""")
      self.assertTrue(all(w >= 43 and h >= 43 for w, h in reach), (size, reach))
    self.calm(c)

  def test_forced_colours_keep_the_dot_stop_and_the_chosen_time(self):
    c = self.page()
    self.size(c, 1440)
    c.send('Emulation.setEmulatedMedia', {'features': [{'name': 'forced-colors', 'value': 'active'}]})
    differs = '(s => { const e = getComputedStyle(q(s)), box = getComputedStyle(q(s).closest(".screen-capsule")); return e.backgroundColor !== box.backgroundColor; })'
    self.asks(c)
    self.assertTrue(c.eval(differs + '(".sc-dot")'))
    c.eval('tap(".sc-who")')
    self.wait(c, '!!q("#screen-details:popover-open")')
    times = c.eval('[...document.querySelectorAll(".sc-times button")].map(b => (s => [s.backgroundColor, s.forcedColorAdjust])(getComputedStyle(b)))')
    self.assertTrue(times[0] == times[2] == times[3] and times[1][0] != times[0][0] and times[1][1] == 'none', times)      # else Chrome lays a white plate under the white words
    time.sleep(.65)
    c.eval('tap(".sc-yes")')
    self.wait(c, 'q("#screen-capsule")?.dataset.state === "live"')
    self.assertTrue(c.eval('q("#screen-capsule").dataset.size = "tiny", ' + differs + '(".sc-stop i")'))
    self.calm(c)

  def test_half_of_a_long_title_stays_free_for_a_finger(self):
    with self.app.db.tx() as db:
      db.execute('UPDATE projects SET name=? WHERE id=?', ('A long title of a project about night sleep', self.project['id']))
    c = self.page(True)
    self.grant(c)
    seen = {}
    for width in (320, 340, 360, 390, 430):
      self.size(c, width, 780, True)
      seen[width] = c.eval('''(() => { const box = q('#screen-capsule'), hit = [];
        for (const el of document.querySelectorAll('#conv-header button')) { const r = el.getBoundingClientRect(); let all = 0, lost = 0;
          for (let x = r.left + 1; x < r.right; x += 2) for (let y = r.top + 1; y < r.bottom; y += 2) { all++; lost += box.contains(document.elementFromPoint(x, y)); }
          if (lost) hit.push([el.offsetWidth > 60, Math.round(100 * lost / all)]); }
        return [box.dataset.size, hit]; })()''')
    self.assertEqual([v for v in seen.values() if len(v[1]) != 1 or not v[1][0][0] or v[1][0][1] > 50], [], seen)      # the title alone, and half of it
    self.assertEqual([v[0] for v in seen.values()], ['tiny', 'tiny', 'tiny', 'small', 'small'])      # on an iPhone with Draw, on a narrower one Draw is in the card
    self.calm(c)

  def test_stop_while_a_claim_is_on_its_way(self):
    c = self.page()
    self.grant(c)
    time.sleep(2.6)
    c.eval('sim.late.claim = {ms: 900, early: true}; true')                   # the server has said yes, and the page has not heard it yet
    c.eval(f"window.ran = sim.runs([['show', {{kind: 'project', project_id: {self.project['id']}}}]]); true")
    self.wait(c, 'sim.calls.some(x => x.op === "claim")')
    c.eval('tap(".sc-stop")')
    time.sleep(1.4)
    self.assertEqual(c.eval('[currentTab(), !!q("#screen-capsule"), sim.calls.some(x => x.op === "ack")]'), ['chats', False, False])
    self.assertEqual(c.eval('ran.then(r => r.status)'), 'unknown')
    self.calm(c)


for name in [n for n in dir(page.LivePage) if n.startswith('test_')]:         # the inherited ones run in their own file
  setattr(Header, name, None)

if __name__ == '__main__':
  unittest.main()
