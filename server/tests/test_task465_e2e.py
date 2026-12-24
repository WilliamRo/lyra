"""Chrome E2E tests for Task #465: large files on the board.

1. Cards: what a video, a recording, a PDF, an archive and an unknown file offer, on desktop and phone.
2. The player: it plays and seeks without loading the whole file, one at a time, and keeps its place.
3. Taking a sent file away: the menu, the question, and every other open page.
4. Uploads: in parts, one at a time, through lost connections, cancelled, refused, and across chat switches.
5. The code for all this loads on first use, and nothing attached meanwhile gets lost.
"""

import base64
import json
import math
import os
from pathlib import Path
import socket
import struct
import sys
import threading
import time
import unittest
from unittest import mock

TESTS = Path(__file__).resolve().parent
for _p in (TESTS.parent, TESTS, TESTS / 'js'):
  if str(_p) not in sys.path:
    sys.path.insert(0, str(_p))

import test_board_e2e as board  # noqa: E402
from cdp import Chrome  # noqa: E402
from lyra_server import large_files, web  # noqa: E402
from lyra_server.events import ApiError  # noqa: E402

J = json.dumps
STATIC = TESTS.parent / 'lyra_server' / 'static'
KIB, MIB = 1024, 1024 * 1024
MENU = "!document.getElementById('msg-menu').hidden"
DIALOG = "!!document.querySelector('dialog.alert-dialog[open]')"

# 12 s of 160 x 90 VP9 at two frames a second. The whole picture has one colour, a new one every two seconds:
# red, green, blue, yellow, magenta, cyan.
FRAMES = [base64.b64decode(f) for f in (
  'gkmDQlAJ8AWWBjgkHBg6AADQR9j9Ygzb6Tw5Dr2gAGs7NpQ4i9BSnN9cxzKZCaUf0X5IznbPo/D1YfMLmzzACHrj4e91M4hfxeVtE/h8AdpL8Hmqh0W/ur'
  '6A hgBAkpwoSCAAA3AAAFn5huA= hgBAkpwoSYAAA3AAAFn5huA= hgBAkpwoSGAAA3AAAFn5huA= gkmDQlAJ8AWWBDgkHBgmAACQR9jOsDoOvaAAawFW'
  '3GoIP0RLcV7qL6NLIlPumP/1gwQPV99giQnMPNDJ9rIZOgAvYweBkJqQm6OFfQA= hgBAkpwkR4AAA3AAAFn5huA= hgBAkpwkRsAAA3AAAFn5huA= hgB'
  'AkpwgRkAAA3AAAFn5huA= gkmDQlAJ8AWWBDgkHBgcAADwR9j9Ygzb6T1+1Og69oAAa0AlUw9yO1Kd3Ods/DfQvIn13ZkQm3RAE1rHe/SVTD3I7Up3c52z'
  '8N9C8ifXdmRCbdEATWsdoAvsWDRP/jLZwJx8gA== hgBAkpwgRcAAA3AAAFn5huA= hgDAkpwUQSAAA3AAAFn5huA= hgBAkpwgRUAAA3AAAFn5huA= gk'
  'mDQlAJ8AWWAjgkHBgUAADwR9j9YgZPrSev1J0HXtAAbFPIWid5XEgTFWYj1/Go7wZk6usiiI28+sJ90IeJ3lcSBMVZiPX8ajvBmTq6yKIjbz6wnt10h4cx'
  'y1pn9hFw hgBAkpwgROAAA3AAAFn5huA= hgBAkpwcRGAAA3AAAFn5huA= hgBAkpwcRAAAA3AAAFn5huA= gkmDQlAJ8AWWAjgkHBgQAADwR9j9Ygzb6T'
  '1+pOg69oAAaz9l/XzhmubJEwZekQE8QWTFtGNS1aZhzsqF9H2s+UovDACVyUt8gVXNw3UfuasHOndkDZwD+sPa95QidUIR7uaCAA== hgBAkpwcQ6AAA3A'
  'AAFn5huA= hgBAkpwYQ0AAA3AAAFn5huA= hgBAkpwYQwAAA3AAAFn5huA= gkmDQlAJ8AWWAjgkHBgQAADAR9j9Ye4xSTdX/gAAbEZpSJ8OHf1ykzWgM+'
  '1JOzvurvs9dngvhf1X+uoZuiolhJ5IVIsAJGbJ+5kb4PotdvZvDPnRKAfIPAA= hgBAkpwYQsAAA3AAAFn5huA= hgBAkpwYQoAAA3AAAFn5huA= hgBAk'
  'pwYQkAAA3AAAFn5huA='
).split()]
COLOURS = ['red', 'green', 'blue', 'yellow', 'magenta', 'cyan']


def box(kind, *parts):
  body = b''.join(parts)
  return struct.pack('>I4s', len(body) + 8, kind) + body


def video(gap=0):
  """A plain MP4 with its index at the front. `gap` bytes sit between the halves, so that a jump has to ask again."""
  half = len(FRAMES) // 2
  full = lambda kind, *parts: box(kind, bytes(4), *parts)
  matrix = struct.pack('>9I', 0x10000, 0, 0, 0, 0x10000, 0, 0, 0, 0x40000000)

  def index(first, second):
    vp09 = box(b'vp09', bytes(6), struct.pack('>H', 1), bytes(16), struct.pack('>HHIIIH', 160, 90, 0x480000, 0x480000, 0, 1),
               bytes(32), struct.pack('>Hh', 24, -1), box(b'vpcC', bytes([1, 0, 0, 0]), bytes([0, 10, 0x82, 1, 1, 1, 0, 0])))
    table = box(b'stbl', full(b'stsd', struct.pack('>I', 1), vp09), full(b'stts', struct.pack('>III', 1, len(FRAMES), 500)),
                full(b'stss', struct.pack('>7I', 6, 1, 5, 9, 13, 17, 21)), full(b'stsc', struct.pack('>IIII', 1, 1, half, 1)),
                full(b'stsz', struct.pack('>II', 0, len(FRAMES)), *[struct.pack('>I', len(f)) for f in FRAMES]),
                full(b'stco', struct.pack('>III', 2, first, second)))
    media = box(b'mdia', full(b'mdhd', struct.pack('>IIIIHH', 0, 0, 1000, 12000, 0x55c4, 0)),
                full(b'hdlr', bytes(4), b'vide', bytes(12), b'v\0'),
                box(b'minf', box(b'vmhd', bytes([0, 0, 0, 1]), bytes(8)), box(b'dinf', full(b'dref', struct.pack('>I', 1), box(b'url ', bytes([0, 0, 0, 1])))), table))
    return box(b'moov', full(b'mvhd', struct.pack('>IIIIIH', 0, 0, 1000, 12000, 0x10000, 0x100), bytes(10), matrix, bytes(24), struct.pack('>I', 2)),
               box(b'trak', box(b'tkhd', bytes([0, 0, 0, 3]), struct.pack('>IIIII', 0, 0, 1, 0, 12000), bytes(16), matrix,
                                struct.pack('>II', 160 << 16, 90 << 16)), media))

  ftyp = box(b'ftyp', b'isom', bytes(4), b'isomiso2mp41')
  start = len(ftyp) + len(index(0, 0)) + 8
  a, b = b''.join(FRAMES[:half]), b''.join(FRAMES[half:])
  return ftyp + index(start, start + len(a) + gap) + box(b'mdat', a, bytes(gap), b)


def tone(seconds=8, rate=8000):
  data = b''.join(struct.pack('<h', int(9000 * math.sin(i / 6))) for i in range(seconds * rate))
  return b'RIFF' + struct.pack('<I', 36 + len(data)) + b'WAVEfmt ' + struct.pack('<IHHIIHH', 16, 1, 1, rate, rate * 2, 2, 16) \
    + b'data' + struct.pack('<I', len(data)) + data


PDF = (b'%PDF-1.4\n1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj\n2 0 obj<</Type/Pages/Kids[3 0 R]/Count 1>>endobj\n'
       b'3 0 obj<</Type/Page/Parent 2 0 R/MediaBox[0 0 200 200]>>endobj\ntrailer<</Root 1 0 R>>\n%%EOF\n')

SPY = """
  window.__errs = [];
  window.addEventListener('error', (e) => { if (e.message) window.__errs.push(String(e.message)); });
  window.addEventListener('unhandledrejection', (e) => window.__errs.push(String(e.reason || e)));
"""
# The waits between two tries, and the pause after which a player lets go, take a twentieth of their time.
QUICK = """(() => { const real = window.setTimeout, waits = new Set([1000, 2000, 4000, 8000, 15000, 20000]);
  window.setTimeout = (f, ms, ...a) => real(f, waits.has(ms) ? ms / 20 : ms, ...a); })();"""
# attachments.js arrives only when window.__go() is called; window.__stop() makes it fail. Every other file loads as usual.
HOLD = """(() => { const real = LyraLazy.load; window.__asked = 0;
  const gate = new Promise((go, stop) => { window.__go = go; window.__stop = () => stop(new Error('offline')); });
  LyraLazy.load = (n, ...a) => n === 'attachments' ? (window.__asked++, gate.then(() => real(n, ...a))) : real(n, ...a);
  window.__back = () => { LyraLazy.load = real; }; })()"""


CUT = {}


def cut():
  """The connection breaks: this request gets no answer at all."""
  CUT[threading.get_ident()] = True
  return ConnectionResetError()


class Task465StaticTests(unittest.TestCase):
  def test_the_first_load_has_no_upload_code(self):
    self.assertNotIn('attachments.', (STATIC / 'index.html').read_text(encoding='utf-8'))
    lazy = (STATIC / 'lazy.js').read_text(encoding='utf-8')
    self.assertNotIn('attachments', lazy[lazy.index('IDLE_PREFETCH ='):].split(']', 1)[0])
    app = (STATIC / 'app.js').read_text(encoding='utf-8')
    for name in ('XMLHttpRequest', 'startUpload', 'attachHint', 'recoverUploads', 'uploadFile'):
      self.assertNotIn(name, app)

  def test_the_test_video_is_what_the_server_calls_a_video(self):
    self.assertEqual(large_files.stored_type('a.mp4', video()[:64]), 'video/mp4')
    self.assertEqual(len(video(1000)) - len(video()), 1000)


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class LargeFileBoard(unittest.TestCase):
  click = board_click = board.WiredBoardTests.board_click
  board_point = staticmethod(board.WiredBoardTests.board_point)
  board_signin = board.WiredBoardTests.board_signin
  board_signout = board.WiredBoardTests.board_signout

  def setUp(self):
    self.home = board.SeededBoard()
    self.addCleanup(self.home.close)
    self.home.settings.storage_reserve_gb = 0
    self.home.seed()
    self.cid = self.home.task_conv
    self.dm = next(cv['id'] for cv in self.home.owner.call('GET', '/api/v1/conversations')['conversations']
                   if cv['kind'] == 'owner_agent' and any(m['handle'] == 'dario' for m in cv['members']))
    self.before = self.home.app.db.one('SELECT max(id) FROM attachments')[0]
    for module in (large_files, web):                 # small parts: many requests, little data
      patch = mock.patch.object(module, 'PART_BYTES', 256 * KIB)
      patch.start()
      self.addCleanup(patch.stop)

  # --- helpers ---------------------------------------------------------------------------------------------------

  def by(self, who):
    return self.home.owner if who == 'owner' else self.home.agents[who]

  def upload(self, name, data, who='dario'):
    person = self.home.app.db.one("SELECT * FROM principals WHERE kind='owner'") if who == 'owner' else \
      self.home.app.db.one('SELECT * FROM principals WHERE id=?', (self.home.ids[who],))
    if name.endswith('.txt'):
      return self.by(who).call('POST', '/api/v1/attachments', raw=data, headers={'X-Filename': name, 'Content-Type': 'text/plain'})['attachment']
    up = self.home.app.start_upload(dict(person), name, len(data))['upload']
    return self.home.app.upload_part(dict(person), up['id'], 0, data)['attachment']

  def post(self, *files, body='Here you are.', who='dario', conv=None):
    ids = [self.upload(name, data, who)['id'] for name, data in files]
    return self.by(who).call('POST', f'/api/v1/conversations/{conv or self.cid}/messages', {'body': body, 'attachment_ids': ids})['message']

  def page(self, width=1440, height=900, theme='light', touch=False, script='', conv=None, wait=True):
    c = Chrome().open_page(width, height, mobile=touch)
    self.addCleanup(c.close)
    c.send('Emulation.setEmulatedMedia', {'features': [{'name': 'prefers-color-scheme', 'value': theme}]})
    c.send('Page.addScriptToEvaluateOnNewDocument', {'source': SPY + script})
    name, _, value = self.home.owner.cookie.partition('=')
    c.send('Network.setCookie', {'name': name, 'value': value, 'domain': '127.0.0.1', 'path': '/'})
    c.navigate(self.home.base + '/')
    c.wait_for("!!S.board && document.readyState === 'complete'", timeout=20)
    self.open(c, conv or self.cid)
    return c

  def open(self, c, conv):
    c.eval(f"setTab('chats'); openConv({conv}, {{ user: true }}); true")
    c.wait_for(f"S.conv?.id === {conv} && S.msgsConvId === {conv} && !!document.querySelector('#messages .msg[data-msg-id]')", timeout=12)
    c.wait_scroll_settled('#messages')

  @staticmethod
  def key(c, name, vk=0, text=None):
    k = {'key': name, 'code': 'Space' if name == ' ' else name, 'windowsVirtualKeyCode': vk}
    c.send('Input.dispatchKeyEvent', dict(k, type='keyDown' if text else 'rawKeyDown', **({'text': text, 'unmodifiedText': text} if text else {})))
    c.send('Input.dispatchKeyEvent', dict(k, type='keyUp'))

  @staticmethod
  def card(att):
    return f'#messages .file-chip[data-attachment-id="{att["id"]}"]'

  def ready(self, c, att, kind):
    c.wait_for(f"document.querySelector({J(self.card(att))})?.dataset.kind === '{kind}'", timeout=6)

  def play(self, c, att):
    self.click(c, self.card(att) + ' .file-play')
    c.wait_for(f"document.querySelector({J(self.card(att) + ' .file-stage')})?.lastElementChild.currentTime > 0.2", timeout=8)

  def media(self, c, att, expr):
    return c.eval(f"((el) => {expr})(document.querySelector({J(self.card(att) + ' .file-stage :is(video, audio)')}))")

  def colour(self, c, att, part='video'):
    r, g, b = c.eval(f"""(() => {{ const el = document.querySelector({J(self.card(att))} + ' .file-stage {part}'), t = document.createElement('canvas');
      t.width = t.height = 1; const x = t.getContext('2d'); x.drawImage(el, 0, 0, 1, 1); return [...x.getImageData(0, 0, 1, 1).data].slice(0, 3); }})()""")
    on = (r > 110, g > 90, b > 110)
    return {(1, 0, 0): 'red', (0, 1, 0): 'green', (0, 0, 1): 'blue', (1, 1, 0): 'yellow', (1, 0, 1): 'magenta', (0, 1, 1): 'cyan'}.get(tuple(map(int, on)), str((r, g, b)))

  def seek(self, c, att, to):
    self.media(c, att, f"new Promise((done) => {{ el.addEventListener('seeked', () => done(true), {{ once: true }}); el.currentTime = {to}; }})")

  def pick(self, c, *files, via='pick'):
    """files: (name, size or bytes, type). Bytes repeat a pattern, so that a swapped part would show."""
    made = [[n, base64.b64encode(d).decode() if isinstance(d, bytes) else d, t] for n, d, t in files]
    c.eval(f"""(() => {{
      const dt = new DataTransfer();
      for (const [name, data, type] of {J(made)}) {{
        const bytes = typeof data === 'string' ? Uint8Array.from(atob(data), (x) => x.charCodeAt(0))
          : Uint8Array.from({{ length: data }}, (_, i) => (i ^ (i >> 8) ^ (i >> 16)) & 255);
        dt.items.add(new File([bytes], name, {{ type }}));
      }}
      const via = {J(via)}, composer = document.getElementById('composer');
      if (via === 'pick') {{ const input = document.getElementById('compose-files'); input.files = dt.files; input.dispatchEvent(new Event('change', {{ bubbles: true }})); }}
      else if (via === 'paste') composer.dispatchEvent(new ClipboardEvent('paste', {{ clipboardData: dt, bubbles: true, cancelable: true }}));
      else for (const type of ['dragenter', 'dragover', 'drop']) composer.dispatchEvent(new DragEvent(type, {{ dataTransfer: dt, bubbles: true, cancelable: true }}));
      return true; }})()""")

  @staticmethod
  def pattern(n):
    return bytes((i ^ (i >> 8) ^ (i >> 16)) & 255 for i in range(n))

  @staticmethod
  def chips(c):
    return c.eval("""[...document.querySelectorAll('#compose-attachments > *')].map((x) => [x.querySelector('.file-name')?.textContent || 'image',
      x.querySelector('.file-meta')?.firstElementChild.textContent])""")

  def rows(self, table='attachments'):
    return self.home.app.db.one(f'SELECT count(*) FROM {table}' + (f' WHERE id > {self.before}' if table == 'attachments' else ''))[0]

  def until(self, check, seconds=6):
    deadline = time.monotonic() + seconds
    while not check() and time.monotonic() < deadline:
      time.sleep(0.03)
    self.assertTrue(check())

  def answer(self, c, yes):
    c.wait_for(DIALOG, timeout=5)
    time.sleep(0.45)                                   # a click right after it opens is taken for a double click
    text = "(document.querySelector('dialog.alert-dialog[open]') || {}).textContent"
    asked = c.eval(text)
    self.click(c, 'dialog.alert-dialog[open] .sheet-actions button:' + ('last' if yes else 'first') + '-child')
    c.wait_for(f'{text} !== {J(asked)}', timeout=4)    # closed, or an error message has already taken its place

  def clean(self, c, *allowed):
    self.assertEqual(c.eval('window.__errs'), [])
    self.assertEqual([p for p in c.console_problems() if not any(a in p for a in ('/static/avatars/qa-', *allowed))], [])


class CardTests(LargeFileBoard):
  def test_what_each_kind_offers(self):
    msg = self.post(('talk.mp4', video()), ('tone.wav', tone(1)), ('paper.pdf', PDF), ('set.h5', b'\x89HDF' + bytes(50)), ('figures.zip', b'PK' + bytes(50)),
                    ('odd.mp4', b'<!doctype html>'), ('notes', b'plain'))
    c = self.page()
    want = {'talk.mp4': ('video', 'Play talk.mp4', 'Download', False), 'tone.wav': ('audio', 'Play tone.wav', 'Download', False),
            'paper.pdf': ('pdf', None, 'Open', False), 'set.h5': ('data', None, 'Download', True), 'figures.zip': ('zip', None, 'Download', True),
            'odd.mp4': ('video', None, 'Download', True), 'notes': ('txt', None, 'Download', True)}
    self.ready(c, msg['attachments'][0], 'video')
    got = c.eval("""Object.fromEntries([...document.querySelectorAll('#messages .file-chip')].map((x) => [x.querySelector('.file-name').textContent,
      [x.dataset.kind, x.querySelector('.file-play')?.getAttribute('aria-label') || null, x.querySelector('.file-dl').textContent, !!x.querySelector('.file-hash')]]))""")
    self.assertEqual({k: tuple(got[k]) for k in want}, want)
    pdf = c.eval(f"(() => {{ const a = document.querySelector({J(self.card(msg['attachments'][2]) + ' a.file-dl')}); return [a.target, a.rel, a.hasAttribute('download'), a.pathname]; }})()")
    self.assertEqual(pdf, ['_blank', 'noopener noreferrer', False, f"/api/v1/attachments/{msg['attachments'][2]['id']}"])
    self.assertEqual(c.eval("document.querySelectorAll('video, audio').length"), 0, 'nothing is fetched before somebody presses Play')
    self.clean(c)

  def test_sizes_on_desktop_tablet_and_phone_in_both_themes(self):
    msg = self.post(('a-recording-with-a-rather-long-name-from-the-reader-test.mp4', video()), ('tone.wav', tone(1)), ('paper.pdf', PDF), ('sensor-run.h5', bytes(900)))
    for width, height, touch, theme in ((1440, 900, False, 'light'), (1440, 900, False, 'dark'), (820, 1180, True, 'light'), (390, 844, True, 'dark'), (320, 568, True, 'light')):
      with self.subTest(width=width, theme=theme):
        c = self.page(width, height, theme, touch)
        self.ready(c, msg['attachments'][0], 'video')
        g = c.eval("""(() => { const r = (e) => e.getBoundingClientRect(), chips = [...document.querySelectorAll('#messages .file-chip')].slice(-4);
          const hit = (e) => { const b = r(e), a = getComputedStyle(e, '::after'), out = a.content === 'none' || a.position !== 'absolute' ? 0 : -parseFloat(a.top); return [b.width + 2 * out, b.height + 2 * out]; };
          return { rows: chips.map((x) => Math.round(r(x).height)), plays: [...document.querySelectorAll('.file-play')].map(hit), tiles: chips.map((x) => { const i = r(x.querySelector('.file-ico')); return [Math.round(i.left + i.width / 2 - r(x).left), Math.round(i.top + i.height / 2 - r(x).top)]; }),
            dls: chips.map((x) => hit(x.querySelector('.file-dl'))), side: document.documentElement.scrollWidth - innerWidth,
            out: chips.some((x) => [...x.querySelectorAll('*')].some((e) => e.getClientRects().length && r(e).right > r(x).right + 1)) }; })()""")
        self.assertLessEqual(max(g['rows'][:3]) - min(g['rows'][:3]), 1, g)
        self.assertEqual(len({t[0] for t in g['tiles']}), 1, g)       # Play sits exactly where the other icons are
        self.assertLessEqual(g['side'], 0)
        self.assertFalse(g['out'], g)
        if touch:
          self.assertTrue(all(w >= 44 and h >= 44 for w, h in g['plays'] + g['dls']), g)
        self.play(c, msg['attachments'][0])
        s = c.eval(f"""(() => {{ const chip = document.querySelector({J(self.card(msg['attachments'][0]))}), r = (e) => e.getBoundingClientRect(), v = r(chip.querySelector('video')), b = r(chip);
          return {{ ratio: v.width / v.height, edges: [v.left - b.left, b.right - v.right, v.top - b.top], side: document.documentElement.scrollWidth - innerWidth }}; }})()""")
        self.assertAlmostEqual(s['ratio'], 16 / 9, delta=0.05)
        self.assertTrue(all(0 <= e <= 2 for e in s['edges']) and s['side'] <= 0, s)
        self.clean(c)

  def test_what_is_gone_says_so(self):
    msg = self.post(('talk.mp4', video()), ('set.h5', bytes(40)))
    a, b = msg['attachments']
    self.home.app.remove_attachment(dict(self.home.app.db.one("SELECT * FROM principals WHERE kind='owner'")), a['id'])
    row = self.home.app.db.one('SELECT storage_relpath FROM attachments WHERE id=?', (b['id'],))
    (self.home.settings.attachments_path / row[0]).unlink()
    c = self.page()
    self.ready(c, a, 'video')
    texts = c.eval("[...document.querySelectorAll('#messages .file-chip.is-gone')].map((x) => [x.querySelector('.file-meta').textContent, x.querySelectorAll('button, a').length, !!x.querySelector('.file-dl')])")
    self.assertEqual(texts[-2:], [['Removed', 0, False], ['No longer available', 0, True]])
    self.assertEqual(c.eval("new Set([...document.querySelectorAll('#messages .file-chip.is-gone .file-ico')].map((x) => getComputedStyle(x).color + getComputedStyle(x).backgroundColor)).size"), 1)
    self.clean(c)

  def test_a_joined_chat_points_to_its_own_server(self):
    c = self.page()
    got = c.eval("""(async () => { const out = [];
      for (const [name, mime] of [['talk.mp4', 'video/mp4'], ['set.h5', 'application/octet-stream'], ['a.bundle', 'application/x-git-bundle'], ['a.txt', 'text/plain']]) {
        const chip = fileChip({ id: 1, filename: name, mime_type: mime, kind: 'file', size_bytes: 5000, sha256: 'ab'.repeat(32), available: true },
          { serverUrl: 'https://lyra.example', canDownloadFile: (f) => f.filename.endsWith('.txt'), onDownloadFile() {} });
        await LyraLazy.load('attachments'); await new Promise((r) => setTimeout(r, 0));
        const b = chip.querySelector('.file-dl');
        out.push([chip.querySelector('.file-meta').textContent.replace(/^[^ ]+ KB/, ''), b.textContent, b.href || '', b.getAttribute('aria-disabled'), !!chip.querySelector('.file-play')]);
      } return out; })()""")
    self.assertEqual(got[0], ['Open it on the joined server', 'Open', 'https://lyra.example/', None, False])
    self.assertEqual(got[1], got[0])
    self.assertEqual([got[2][1:4], got[3][1:4]], [['Download', '', 'true'], ['Download', '', None]])
    self.clean(c)


class PlayerTests(LargeFileBoard):
  def test_plays_and_jumps_without_loading_the_whole_file(self):
    att = self.post(('talk.mp4', video(24 * MIB)))['attachments'][0]
    sent = []
    real = web.Handler._headers
    def spy(handler, status, ctype, length, *a, **k):
      if ctype == 'video/mp4':
        sent.append((status, handler.headers.get('Range')))
      return real(handler, status, ctype, length, *a, **k)
    with mock.patch.object(web.Handler, '_headers', spy):
      c = self.page()
      self.ready(c, att, 'video')
      self.assertEqual(sent, [])
      self.play(c, att)
      self.assertEqual(self.colour(c, att), 'red')
      self.assertEqual(self.media(c, att, '[el.duration, el.videoWidth, el.controls, document.activeElement === el]'), [12, 160, True, True])
      for at, want in ((11, 'cyan'), (2.6, 'green'), (8.6, 'magenta')):
        self.seek(c, att, at)
        self.assertEqual(self.colour(c, att), want, at)
    self.assertGreaterEqual(len(sent), 2, sent)
    self.assertEqual({s for s, _ in sent}, {206})
    self.assertTrue(any(r and r.startswith('bytes=') and int(r[6:].split('-')[0]) > 20 * MIB for _, r in sent), sent)
    self.clean(c)

  def test_one_player_at_a_time_and_each_keeps_its_place(self):
    film, song = self.post(('talk.mp4', video()), ('tone.wav', tone()))['attachments']
    c = self.page()
    self.ready(c, film, 'video')
    self.play(c, film)
    self.seek(c, film, 6.6)
    self.play(c, song)
    c.wait_for(f"((el) => el.paused && el.preload === 'none' && el.readyState === 0)(document.querySelector({J(self.card(film) + ' video')}))", timeout=4)
    self.assertEqual(self.colour(c, film, 'canvas'), 'yellow', 'its last picture stays')
    more = f"document.querySelector({J(self.card(film) + ' .file-more')})"
    self.assertRegex(c.eval(f"{more}.getAttribute('aria-label')"), r'^Play talk\.mp4 from 0:0[67]$')
    self.assertFalse(self.media(c, film, 'el.controls'), "Chrome's own controls would cover the picture with a wait")
    self.assertFalse(self.media(c, song, 'el.paused'))
    self.click(c, self.card(film) + ' .file-more')
    c.wait_for(f"document.querySelector({J(self.card(film) + ' video')}).currentTime >= 6.5", timeout=5)
    c.wait_for(f"((el) => el.paused && el.readyState === 0)(document.querySelector({J(self.card(song) + ' audio')}))", timeout=4)
    self.assertEqual([self.media(c, film, 'el.controls'), c.eval(f'!!{more}'), c.eval(f"document.querySelector({J(self.card(song) + ' .file-more')}).textContent")], [True, False, '0:00'])
    # Closing it, or leaving the chat, keeps the place as well.
    self.media(c, film, '(el.pause(), true)')
    self.click(c, self.card(film) + ' .file-play')
    self.assertEqual(c.eval(f"[document.querySelectorAll({J(self.card(film) + ' .file-stage')}).length, document.activeElement.getAttribute('aria-label')]"), [0, 'Play talk.mp4'])
    self.play(c, film)
    self.assertGreaterEqual(self.media(c, film, 'el.currentTime'), 6.5)
    self.open(c, self.dm)
    c.wait_for("!document.querySelector('video')", timeout=3)
    self.open(c, self.cid)
    self.ready(c, film, 'video')
    self.assertEqual(c.eval("document.querySelectorAll('#messages .file-stage').length"), 1, 'only the paused song is still open')
    self.play(c, film)
    self.assertGreaterEqual(self.media(c, film, 'el.currentTime'), 6.5)
    self.clean(c)

  def test_a_paused_player_lets_its_connection_go(self):
    att = self.post(('talk.mp4', video(24 * MIB)))['attachments'][0]
    c = self.page(script=QUICK)
    self.ready(c, att, 'video')
    self.play(c, att)
    self.seek(c, att, 4.6)
    time.sleep(1.3)
    self.assertNotEqual(self.media(c, att, 'el.preload'), 'none', 'not while it plays')
    self.media(c, att, '(el.pause(), true)')
    at = self.media(c, att, 'el.currentTime')
    c.wait_for(f"document.querySelector({J(self.card(att) + ' video')}).preload === 'none'", timeout=4)
    self.until(lambda: not self.home.app._open_downloads)
    self.assertEqual(self.colour(c, att, 'canvas'), COLOURS[int(at // 2)])
    time.sleep(0.5)
    self.assertEqual([self.media(c, att, 'el.readyState'), dict(self.home.app._open_downloads)], [0, {}], 'and it stays that way')
    self.key(c, 'Enter', 13, '\r')                      # the Play button took the focus over
    c.wait_for(f"document.querySelector({J(self.card(att) + ' video')}).currentTime > {at}", timeout=5)
    self.assertEqual(self.media(c, att, '[el.controls, document.activeElement === el]'), [True, True])
    self.clean(c)

  def test_a_redrawn_message_plays_on(self):
    att, second, third = self.post(('talk.mp4', video()), ('two.h5', b'2'), ('three.h5', b'3'))['attachments']
    remove = lambda f: self.home.owner.call('DELETE', f"/api/v1/attachments/{f['id']}")
    c = self.page()
    self.ready(c, att, 'video')
    self.play(c, att)
    c.eval(f"window.was = document.querySelector({J(self.card(att))}); window.film = was.querySelector('video'); window.stops = 0; film.addEventListener('pause', () => stops++); true")
    remove(second)
    c.wait_for(f"document.querySelector({J(self.card(att))}) !== was", timeout=6)
    at = c.eval('film.currentTime')
    c.wait_for(f'film.currentTime > {at}', timeout=4)
    self.assertEqual(c.eval(f"[film.isConnected, film.paused, stops, document.activeElement === film, document.querySelector({J(self.card(att) + ' .file-play')}).getAttribute('aria-label')]"),
                     [True, False, 0, True, 'Close the player'])
    # A film on the whole screen, or floating above the page, would lose that place: its message waits.
    c.eval("film.requestFullscreen().then(() => true)")
    c.eval(f"window.was = document.querySelector({J(self.card(att))}); true")
    remove(third)
    c.wait_for(f"findLoadedAttachment({third['id']}).removed", timeout=6)
    time.sleep(0.2)
    self.assertTrue(c.eval(f"document.fullscreenElement === film && document.querySelector({J(self.card(att))}) === was"))
    c.eval('document.exitFullscreen().then(() => true)')
    c.wait_for(f"document.querySelector({J(self.card(att))}) !== was && !film.paused && film.isConnected", timeout=4)
    self.clean(c)

  def test_keys_belong_to_the_player_and_signing_out_ends_it(self):
    att = self.post(('talk.mp4', video()))['attachments'][0]
    c = self.page()
    self.ready(c, att, 'video')
    self.play(c, att)
    tab = c.eval('currentTab()')
    self.key(c, ' ', 32, ' ')
    c.wait_for(f"document.querySelector({J(self.card(att) + ' video')}).paused", timeout=3)
    for name, vk in (('ArrowRight', 39), ('ArrowDown', 40), ('n', 78)):
      self.key(c, name, vk)
    self.assertEqual(c.eval("[document.activeElement.localName, currentTab()]"), ['video', tab])
    self.key(c, 'Escape', 27)
    self.assertEqual(c.eval("document.activeElement.getAttribute('aria-label')"), 'Close the player')
    self.assertEqual(c.eval(f"window.film = document.querySelector({J(self.card(att) + ' video')}); showLogin(); [film.getAttribute('src'), film.paused]"), [None, True])
    self.assertEqual(c.eval('window.__errs'), [])

  def test_a_film_that_cannot_play_or_load(self):
    broken, gone = self.post(('broken.mp4', video()[:40] + os.urandom(3000)), ('talk.mp4', video()))['attachments']
    c = self.page()
    self.ready(c, broken, 'video')
    note = lambda att: f"document.querySelector({J(self.card(att) + ' .file-note')})?.textContent"
    self.click(c, self.card(broken) + ' .file-play')
    c.wait_for(note(broken) + " === \"This browser can't play this file. Download it instead.\"", timeout=6)
    path = self.home.settings.attachments_path / self.home.app.db.one('SELECT storage_relpath FROM attachments WHERE id=?', (gone['id'],))[0]
    path.rename(path.with_suffix('.away'))
    self.click(c, self.card(gone) + ' .file-play')
    c.wait_for(note(gone) + " === \"Couldn't load this file.Try again\"", timeout=6)
    path.with_suffix('.away').rename(path)
    self.click(c, self.card(gone) + ' .file-note button')
    c.wait_for(f"document.querySelector({J(self.card(gone) + ' video')})?.currentTime > 0.2 && !document.querySelector({J(self.card(gone) + ' .file-note')})", timeout=6)
    self.clean(c, '/api/v1/attachments/')


class LoadingTests(LargeFileBoard):
  def test_the_cards_do_not_move_when_their_code_arrives(self):
    for n in range(4):
      self.post((f'set-{n}.h5', bytes(60)), (f'talk-{n}.mp4', video()), (f'paper-{n}.pdf', PDF), body=f'Run {n}')
    for width, touch in ((1440, False), (390, True)):
      with self.subTest(width=width):
        c = self.page(width, 844, touch=touch, conv=self.dm)
        c.eval(HOLD)
        self.open(c, self.cid)
        measure = "[...document.querySelectorAll('#messages .file-chip')].map((x) => Math.round(x.getBoundingClientRect().top * 10))"
        before = c.eval(measure)
        self.assertGreaterEqual(c.eval('__asked'), 1)
        c.eval('__go()')
        c.wait_for("document.querySelectorAll('#messages .file-play').length === 4", timeout=5)
        time.sleep(0.1)
        self.assertEqual(c.eval(measure), before)
        self.clean(c)

  def test_files_attached_while_the_code_loads_are_kept(self):
    for via in ('pick', 'paste', 'drop'):
      with self.subTest(via=via):
        c = self.page(conv=self.dm)
        c.eval(HOLD)
        self.open(c, self.cid)
        c.eval("{ const t = document.getElementById('compose-body'); t.value = 'Two files'; t.dispatchEvent(new Event('input', { bubbles: true })); } true")
        self.pick(c, ('run.h5', 700 * KIB, ''), ('notes.txt', b'plain text', 'text/plain'), via=via)
        c.wait_for("document.getElementById('compose-image-note').textContent === 'Loading attachments…'", timeout=3)
        self.assertTrue(c.eval('__asked >= 1 && S.staged.length === 2'))
        self.open(c, self.dm)                          # nothing may leak into another chat meanwhile
        self.assertEqual(self.chips(c), [])
        c.eval('__go()')
        c.wait_for('!!window.LyraFiles', timeout=5)
        self.open(c, self.cid)
        c.wait_for('S.staged.length === 2 && S.staged.every((x) => x.image)', timeout=8)
        self.assertEqual(sorted(n for n, _ in self.chips(c)), ['notes.txt', 'run.h5'])
        self.click(c, '#compose-send')
        c.wait_for("!S.staged.length && document.querySelector('#messages .msg:last-of-type .file-chip') && !document.querySelector('.is-sending')", timeout=6)
        names = [a['filename'] for a in self.home.owner.call('GET', f'/api/v1/conversations/{self.cid}/messages')['messages'][-1]['attachments']]
        self.assertEqual(sorted(names), ['notes.txt', 'run.h5'])
        self.clean(c)

  def test_a_failed_load_says_so_and_the_next_try_works(self):
    c = self.page()
    c.eval(HOLD)
    self.pick(c, ('run.h5', 5000, ''))
    c.eval('__stop()')
    c.wait_for("document.getElementById('toasts').textContent.includes(\"Couldn't attach run.h5. Try again.\")", timeout=4)
    self.assertEqual([c.eval('S.staged.length'), self.chips(c), c.eval("document.getElementById('compose-send').disabled")], [0, [], True])
    c.eval('__back()')
    self.pick(c, ('run.h5', 5000, ''))
    c.wait_for('S.staged.length === 1 && !!S.staged[0].image', timeout=6)
    self.assertEqual(self.chips(c)[0][0], 'run.h5')
    self.clean(c)


class RemovalTests(LargeFileBoard):
  def menu_on(self, c, sel):
    c.eval(f"""(() => {{ const el = document.querySelector({J(sel)}), r = el.getBoundingClientRect();
      el.dispatchEvent(new MouseEvent('contextmenu', {{ bubbles: true, cancelable: true, clientX: r.left + 60, clientY: r.top + 10 }})); }})()""")
    c.wait_for(MENU, timeout=4)
    return c.eval("[...document.querySelectorAll('#msg-menu [data-act^=\"file-\"]')].map((x) => x.textContent)")

  def test_the_owner_takes_a_sent_file_away_everywhere(self):
    msg = self.post(('talk.mp4', video()), ('paper.pdf', PDF), ('notes.txt', b'plain'))
    film, paper, notes = msg['attachments']
    c, other = self.page(), self.page()
    for page in (c, other):
      self.ready(page, film, 'video')
    self.play(other, film)
    self.assertEqual(self.menu_on(c, self.card(film)), ['Remove file'])
    self.key(c, 'Escape', 27)
    self.assertEqual(self.menu_on(c, self.card(paper)), ['Download file', 'Remove file'])
    self.key(c, 'Escape', 27)
    self.assertEqual(self.menu_on(c, self.card(notes)), [])
    self.key(c, 'Escape', 27)
    self.assertEqual(self.menu_on(c, f'#messages .msg[data-msg-id="{msg["id"]}"] .msg-body'),
                     ['Remove talk.mp4', 'Download paper.pdf', 'Remove paper.pdf'])
    self.click(c, '#msg-menu [data-act="file-remove"]')
    self.answer(c, False)
    self.assertIsNone(self.home.app.db.one('SELECT removed_at FROM attachments WHERE id=?', (film['id'],))[0])
    self.menu_on(c, self.card(film))
    self.click(c, '#msg-menu [data-act="file-remove"]')
    c.wait_for(DIALOG, timeout=4)
    self.assertIn('talk.mp4', c.eval("document.querySelector('dialog.alert-dialog[open]').textContent"))
    self.answer(c, True)
    for page in (c, other):
      page.wait_for(f"document.querySelector({J(self.card(film) + ' .file-meta')})?.textContent === 'Removed'", timeout=6)
      self.assertEqual(page.eval(f"document.querySelectorAll({J(self.card(film))} + ' :is(button, a, video)').length"), 0)
    other.wait_for("!document.querySelector('video')", timeout=3)
    self.assertEqual(list(self.home.settings.attachments_path.rglob('*.mp4')), [])
    self.assertEqual(self.menu_on(c, self.card(film)), [])
    self.clean(c)
    self.clean(other)

  def test_an_old_draft_never_takes_a_sent_file_away(self):
    # A draft can outlive its message: another tab sent it, or the answer to the send got lost and the page was reloaded.
    c = self.page()
    self.pick(c, ('results.h5', 300 * KIB, ''))
    c.wait_for('S.staged[0]?.image', timeout=10)
    aid = c.eval('S.staged[0].image.id')
    c.eval('saveDraft(); true')
    kept = c.eval('JSON.stringify(localStorage)')
    self.click(c, '#compose-send')
    c.wait_for(f'!S.staged.length && S.msgs.at(-1).attachments?.[0]?.id === {aid}', timeout=8)
    c.wait_for('!S.sending', timeout=5)
    self.open(c, self.dm)
    c.eval(f"Object.entries(JSON.parse({J(kept)})).forEach(([k, v]) => localStorage.setItem(k, v)); true")
    self.open(c, self.cid)
    c.wait_for('S.staged.length === 1 && !S.staged[0].checking', timeout=5)
    self.click(c, '#compose-attachments .file-remove')
    c.wait_for("!S.staged.length && performance.getEntriesByType('resource').some((r) => r.name.includes('unsent=1'))", timeout=5)
    path, gone = self.home.app.db.one('SELECT storage_relpath, removed_at FROM attachments WHERE id=?', (aid,))
    self.assertIsNone(gone)
    self.assertTrue((self.home.settings.attachments_path / path).is_file())
    self.clean(c, f'/api/v1/attachments/{aid}')

  def test_a_refused_removal_says_so_and_changes_nothing(self):
    film = self.post(('talk.mp4', video()))['attachments'][0]
    c = self.page()
    self.ready(c, film, 'video')
    def refuse(*_a, **_k):
      raise ApiError(503, 'busy', 'busy')
    with mock.patch.object(self.home.app, 'remove_attachment', refuse):
      self.menu_on(c, self.card(film))
      self.click(c, '#msg-menu [data-act="file-remove"]')
      self.answer(c, True)
      c.wait_for(DIALOG, timeout=5)
      self.assertIn('talk.mp4', c.eval("document.querySelector('dialog.alert-dialog[open]').textContent"))
    self.assertTrue(c.eval(f"!!document.querySelector({J(self.card(film) + ' .file-play')})"))
    self.clean(c, '/api/v1/attachments/')


class UploadTests(LargeFileBoard):
  @staticmethod
  def staged(c):
    return c.eval('S.staged.map((x) => [x.name, x.state || null, x.error || null, !!x.image])')

  def calls(self, change=None):
    """Every part the server is sent. `change(n, real)` may stand in for the nth one, and raise cut()."""
    seen, real, put = [], self.home.app.upload_part, web.Handler.do_PUT
    def part(actor, uid, offset, data, *a, **k):
      seen.append((offset, len(data)))
      run = lambda: real(actor, uid, offset, data, *a, **k)
      return change(len(seen), run) if change else run()
    def do_put(handler):
      try:
        put(handler)
      finally:
        if CUT.pop(threading.get_ident(), False):
          handler.close_connection = True
          handler.connection.shutdown(socket.SHUT_RDWR)
    for patch in (mock.patch.object(self.home.app, 'upload_part', part), mock.patch.object(web.Handler, 'do_PUT', do_put)):
      patch.start()
      self.addCleanup(patch.stop)
    return seen

  def stored(self, name):
    row = self.home.app.db.one('SELECT storage_relpath, mime_type FROM attachments WHERE filename=?', (name,))
    return (self.home.settings.attachments_path / row[0]).read_bytes(), row[1]

  def done(self, c, n=1, seconds=10):
    c.wait_for(f'S.staged.length === {n} && S.staged.every((x) => x.image)', timeout=seconds)

  def test_a_file_goes_up_in_parts_and_arrives_whole(self):
    seen = self.calls(lambda n, run: (time.sleep(0.12), run())[1])
    c = self.page()
    c.eval("window.steps = []; new MutationObserver(() => { const t = document.querySelector('#compose-attachments .file-meta')?.firstElementChild.textContent; if (t && t !== steps.at(-1)) steps.push(t); })"
           ".observe(document.getElementById('compose-attachments'), { childList: true, subtree: true, characterData: true }); true")
    size = 5 * 256 * KIB + 77
    self.pick(c, ('run.h5', size, ''))
    self.done(c)
    self.assertEqual(seen, [(256 * KIB * i, 256 * KIB) for i in range(5)] + [(5 * 256 * KIB, 77)])
    data, mime = self.stored('run.h5')
    self.assertEqual([data == self.pattern(size), mime], [True, 'application/octet-stream'])
    steps = c.eval('steps')
    percents = [int(s[10:-1]) for s in steps if s.startswith('Uploading ')]
    self.assertGreaterEqual(len(set(percents)), 4, steps)
    self.assertEqual(percents, sorted(percents))
    self.click(c, '#compose-send')
    c.wait_for("[...document.querySelectorAll('#messages .file-chip[data-kind=\"data\"] .file-name')].some((x) => x.textContent === 'run.h5')", timeout=6)
    self.assertEqual(self.rows('attachment_uploads'), 0)
    self.clean(c)

  def test_a_lost_connection_goes_on_where_it_stopped(self):
    def change(n, run):
      if n == 2:
        run()                                          # it arrived, but the answer got lost
        raise cut()
      if n in (4, 5):
        raise cut()                     # it never arrived, twice in a row
      return run()
    seen = self.calls(change)
    c = self.page(script=QUICK)
    size = 4 * 256 * KIB
    self.pick(c, ('run.h5', size, ''))
    self.done(c)
    part = 256 * KIB
    order = [o // part for o, _ in seen]             # Chrome repeats some lost requests by itself
    self.assertEqual([sorted(order), sorted(set(order))], [order, [0, 1, 2, 3]])
    self.assertEqual(self.stored('run.h5')[0], self.pattern(size))
    self.assertEqual(c.eval('window.__errs'), [])

  def test_a_long_outage_stops_and_retry_resumes_the_same_upload(self):
    down = [False]
    def change(n, run):
      if n >= 3 and down[0]:
        raise cut()
      return run()
    seen = self.calls(change)
    down[0] = True
    c = self.page(script=QUICK)
    size = 4 * 256 * KIB
    self.pick(c, ('run.h5', size, ''))
    c.wait_for("document.querySelector('#compose-attachments .file-meta')?.textContent.includes('Stopped at 50%')", timeout=12)
    self.assertEqual(c.eval("document.querySelector('#compose-attachments .is-error button').textContent.trim()"), 'Retry')
    self.assertTrue(c.eval("document.getElementById('compose-send').disabled"))
    self.assertEqual(self.rows('attachment_uploads'), 1)
    down[0], tried = False, len(seen)
    self.click(c, '#compose-attachments .is-error button')
    self.done(c)
    self.assertEqual(sorted({o // (256 * KIB) for o, _ in seen[tried:]}), [2, 3])
    self.assertEqual([self.stored('run.h5')[0] == self.pattern(size), self.rows('attachment_uploads')], [True, 0])
    self.assertEqual(c.eval('window.__errs'), [])

  def test_no_room_says_so_at_once(self):
    c = self.page()
    with mock.patch.object(self.home.settings, 'storage_reserve_gb', 10 ** 6):
      self.pick(c, ('run.h5', 700 * KIB, ''))
      c.wait_for("document.querySelector('#compose-attachments .file-meta')?.textContent.includes('Not enough space on the server')", timeout=6)
    self.assertEqual([self.rows(), self.rows('attachment_uploads')], [0, 0])
    self.clean(c, '/api/v1/attachments/uploads')

  def test_one_at_a_time_cancel_and_remove(self):
    hold = [True]
    def change(_n, run):
      deadline = time.monotonic() + 8
      while hold[0] and time.monotonic() < deadline:
        time.sleep(0.02)
      return run()
    self.calls(change)
    c = self.page()
    self.pick(c, ('one.h5', 600 * KIB, ''), ('two.h5', 300 * KIB, ''), ('three.h5', 300 * KIB, ''))
    c.wait_for("document.querySelectorAll('#compose-attachments .file-chip').length === 3", timeout=5)
    self.until(lambda: self.rows('attachment_uploads') == 1)
    self.assertRegex(' '.join(m for _, m in self.chips(c)), r'^Uploading \d+% Waiting… Waiting…$')
    self.click(c, '#compose-attachments .file-chip:nth-child(1) .file-remove')
    c.wait_for("document.querySelectorAll('#compose-attachments .file-chip').length === 2", timeout=3)
    hold[0] = False
    self.done(c, 2)
    self.until(lambda: self.rows('attachment_uploads') == 0)
    self.assertEqual([r[0] for r in self.home.app.db.all('SELECT filename FROM attachments WHERE id > ? ORDER BY id', (self.before,))], ['two.h5', 'three.h5'])
    # A file that is up but not sent goes away again, on the server too.
    self.click(c, '#compose-attachments .file-chip:nth-child(1) .file-remove')
    self.until(lambda: self.rows() == 1)
    self.assertEqual([n for n, _ in self.chips(c)], ['three.h5'])
    self.assertEqual(list((self.home.settings.db_path.parent / 'incoming').glob('*')), [])
    self.clean(c)

  def test_an_upload_carries_on_while_another_chat_is_open(self):
    seen = self.calls(lambda n, run: (time.sleep(0.15), run())[1])
    c = self.page()
    self.pick(c, ('run.h5', 6 * 256 * KIB, ''))
    self.until(lambda: len(seen) >= 2)
    self.open(c, self.dm)
    self.assertEqual(self.chips(c), [])
    self.until(lambda: self.rows() == 1)
    self.open(c, self.cid)
    self.done(c)
    self.assertEqual(self.chips(c)[0][0], 'run.h5')
    # The draft survives a reload with its file.
    c.navigate(self.home.base + '/')
    c.wait_for("!!S.board && document.readyState === 'complete'", timeout=20)
    self.open(c, self.cid)
    self.done(c)
    self.assertEqual(self.chips(c)[0][0], 'run.h5')
    self.clean(c)

  def test_which_files_are_refused(self):
    self.home.settings.max_large_file_bytes = 3 * MIB
    c = self.page()
    self.pick(c, ('empty.h5', b'', ''), ('photo.heic', b'\x00\x00\x00\x18ftypheic' + bytes(40), 'image/heic'),
              ('big.h5', 3 * MIB + 1, ''), ('big.txt', 3 * MIB - 1, 'text/plain'))
    c.wait_for("document.querySelectorAll('#compose-attachments .file-chip').length === 4 && S.staged[1].image", timeout=6)
    got = self.staged(c)
    self.assertEqual([got[0][2], got[1][3], self.rows('attachment_uploads'), self.rows()], ['This file is empty', True, 0, 1])
    self.assertEqual([got[2][2], got[3][2]], ['Larger than the 3 MB limit', 'Over 2 MB: put it in a .zip'])
    self.clean(c)

  def test_a_real_guest_plays_and_downloads_with_the_old_limits(self):
    seeded = self.home.seed_guests()
    cid = seeded['task']['conversation_id']
    film, data = [self.upload(n, d, 'owner') for n, d in (('talk.mp4', video(24 * MIB)), ('set.h5', bytes(900)))]
    self.home.owner.call('POST', f'/api/v1/conversations/{cid}/messages', {'body': 'For you', 'attachment_ids': [film['id'], data['id']]})
    before, proxy = self.rows(), board.QAProxy(self.home, browser_auth=True)
    self.addCleanup(proxy.close)
    c = board.WiredBoardTests.guest_browser(self, proxy.base, 1440, 900, 'light')
    self.board_signin(c, 'alice')
    self.open(c, cid)
    self.ready(c, film, 'video')
    self.play(c, film)
    self.seek(c, film, 8.6)
    self.assertEqual(self.colour(c, film), 'magenta')
    got = c.eval(f"fetch(document.querySelector({J(self.card(data) + ' .file-dl')}).href).then(async (r) => [r.status, r.headers.get('Content-Type'), (await r.arrayBuffer()).byteLength])")
    self.assertEqual(got, [200, 'application/octet-stream', 900])
    self.assertEqual(RemovalTests.menu_on(self, c, self.card(film)), [])
    self.key(c, 'Escape', 27)
    self.assertIn('.bundle, .patch, .txt', c.eval("document.getElementById('compose-attach-tip').dataset.tip"))
    self.pick(c, ('run.h5', 5000, ''))
    c.wait_for("document.querySelector('#compose-attachments .file-meta')?.textContent.includes('Only .bundle, .patch and .txt files')", timeout=5)
    self.assertEqual([self.rows('attachment_uploads'), self.rows()], [0, before])
    self.assertEqual(c.eval("[...performance.getEntriesByType('resource')].filter((r) => r.name.includes('/uploads')).length"), 0)


class LookTests(LargeFileBoard):
  """Pictures for whoever reviews the look: LYRA_SHOTS=folder saves them."""

  @unittest.skipUnless(os.environ.get('LYRA_SHOTS'), 'set LYRA_SHOTS=folder to save pictures')
  def test_pictures(self):
    out = Path(os.environ['LYRA_SHOTS'])
    films = self.post(('reader-test-session-2.mp4', video()), ('interview-04.wav', tone(3)), body='Both recordings from Tuesday, cut to the parts that matter.')
    self.post(('camera-ready.pdf', PDF), ('sensor-run-12.h5', bytes(9000)), ('figures.zip', bytes(8000)), ('notes.txt', b'plain'), body='And the paper, with the data behind figure 3.')
    gone = self.post(('old-cut.mp4', video()), body='An older cut.')['attachments'][0]
    self.home.owner.call('DELETE', f"/api/v1/attachments/{gone['id']}")
    hold = threading.Event()
    real = self.home.app.upload_part
    def slow(actor, uid, offset, data, *a, **k):
      if offset:
        hold.wait(20)
      return real(actor, uid, offset, data, *a, **k)
    with mock.patch.object(self.home.app, 'upload_part', slow):
      for name, width, height, touch, theme in (('wide-light', 1440, 1000, False, 'light'), ('wide-dark', 1440, 1000, False, 'dark'),
                                                ('phone-light', 390, 844, True, 'light'), ('phone-dark', 390, 844, True, 'dark'), ('tablet', 820, 1100, True, 'light')):
        hold.clear()
        c = self.page(width, height, theme, touch)
        self.ready(c, gone, 'video')
        c.screenshot(str(out / f'{name}-cards.png'))
        self.play(c, films['attachments'][0])
        self.media(c, films['attachments'][0], '(el.pause(), true)')
        self.click(c, self.card(films['attachments'][1]) + ' .file-play')
        c.eval(f"document.querySelector({J(self.card(films['attachments'][0]))}).scrollIntoView({{ block: 'center' }}); true")
        time.sleep(0.4)
        c.screenshot(str(out / f'{name}-player.png'))
        self.pick(c, ('long-session.mp4', 700 * KIB, 'video/mp4'), ('more.h5', 5000, ''), ('empty.zip', b'', ''))
        c.wait_for("document.querySelectorAll('#compose-attachments .file-chip').length === 3", timeout=5)
        time.sleep(0.5)
        c.screenshot(str(out / f'{name}-staged.png'))
        hold.set()
        c.close()


if __name__ == '__main__':
  unittest.main()
