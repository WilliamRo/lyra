"""Task #437 in real headless Chrome: LyraWidget.records and LyraWidget.react, driven by generic sample widgets.

- A suggestion box: two people write, vote and reply; every open copy follows over the event stream.
- One real press buys one change. Scripts, forged events, held keys and bursts buy none.
- The board checks every argument, and tells the widget apart: offline, locked, ended, rate limited, not allowed.
- A widget that read local files asks before it shares. Guests get no records at all.
- "Download entries" writes a file the sandboxed frame cannot.
"""

import json
import os
from pathlib import Path
import re
import sys
import tempfile
import time
import unittest

TESTS = Path(__file__).resolve().parent
STATIC = TESTS.parent / 'lyra_server' / 'static'
for path in (TESTS.parent, TESTS, TESTS / 'js'):
  if str(path) not in sys.path:
    sys.path.insert(0, str(path))

import test_board_e2e as board  # noqa: E402  (module import: its TestCases do not run twice)
import test_task351_e2e as t351  # noqa: E402
import test_task366_e2e as t366  # noqa: E402
import test_task422_phase1_e2e as t422  # noqa: E402

J = json.dumps
BOX = """<!doctype html><html><head><title>Suggestions</title></head><body style="margin:0;padding:8px">
<input id="t" class="lw-input" aria-label="Suggestion" style="width:260px"><button type="button" class="lw-btn primary" id="send">Send</button>
<ul id="list" style="min-height:220px;margin:8px 0 0;padding:0;list-style:none"></ul>
<script>
  const box = LyraWidget.records, list = document.getElementById('list');
  window.__log = []; window.__changes = [];
  const note = (p) => p.then((r) => { window.__log.push({ ok: r }); return r; }, (e) => { window.__log.push({ err: e }); });
  async function draw() {
    const page = await box.list({ sort: 'top', limit: 20 });
    window.__records = page.records;
    list.replaceChildren(...page.records.map((r) => {
      const li = document.createElement('li'), up = document.createElement('button');
      up.className = 'lw-btn up'; up.textContent = 'Up'; up.setAttribute('aria-pressed', String(r.my_reaction === 1));
      up.onclick = () => note(LyraWidget.react(r.id, r.my_reaction === 1 ? 0 : 1)).then(draw);
      li.append(up, ` ${r.title} | ${r.author_name} | people ${r.human_score} agents ${r.agent_score} | replies ${r.reply_count}`);
      return li;
    }));
  }
  // A sandboxed frame has no allow-forms: a <form> never submits, so the button does the work.
  document.getElementById('send').addEventListener('click', () => { const t = document.getElementById('t');
    note(box.create({ topic: 'ideas', title: t.value, meta: { colour: 'blue' } })).then(() => { t.value = ''; draw(); }); });
  if (box) { box.onChange((c) => { window.__changes.push(c.rev); draw(); }); draw(); }
</script></body></html>"""
# Author code that tries to get more out of a click than one change.
PUSHY = """<!doctype html><html><head><title>Pushy</title></head><body style="margin:0">
<button id="many" style="position:absolute;left:0;top:0;width:120px;height:40px">Many</button>
<button id="run" style="position:absolute;left:130px;top:0;width:120px;height:40px">Run</button><input id="k" style="position:absolute;left:0;top:60px;width:200px;height:32px"><div style="height:140px"></div>
<script>
  const R = LyraWidget.records, res = (p) => p.then((r) => ({ ok: r }), (e) => ({ err: e }));
  window.__idle = res(R.create({ title: 'no click at all' }));
  const forge = () => { for (const [C, t] of [[PointerEvent, 'pointerdown'], [KeyboardEvent, 'keydown'], [MouseEvent, 'click']]) window.dispatchEvent(new C(t, { bubbles: true, key: 'a' })); };
  many.onclick = () => { forge(); window.__many = Promise.all([1, 2, 3].map((n) => { forge(); return res(LyraWidget.records.create({ title: 'burst ' + n })); })); };
  window.__next = null; run.onclick = () => { window.__run = res(Promise.resolve().then(() => window.__next())); };
  window.__keys = []; k.addEventListener('keydown', () => { window.__keys.push(res(R.create({ title: 'key' }))); });
</script></body></html>"""
RECORDS = "(() => LyraWidget.records.list({ sort: 'new' }).then((p) => p.records.map((r) => r.title)))()"


class Task437StaticTests(unittest.TestCase):
  def test_no_app_names_in_the_platform(self):
    """The board offers records to any widget: no single app's name belongs in it."""
    word = 'lyd' + 'dit'
    for path in STATIC.rglob('*'):
      if path.is_file() and path.suffix in ('.js', '.css', '.html'):
        self.assertNotIn(word, path.read_text(encoding='utf-8').lower(), path.name)

  def test_the_frame_shell_is_unchanged_and_records_are_offered_by_the_host(self):
    src = (STATIC / 'widgets.js').read_text(encoding='utf-8')
    self.assertNotIn('records', (STATIC / 'widget-frame.html').read_text(encoding='utf-8'))
    bridge = re.search(r'  function bridge\(NONCE, FEAT\) \{.*?\n  \}\n', src, re.S).group(0)
    self.assertIn('records: !!(FEAT && FEAT.records)', bridge)
    self.assertNotIn('/api/v1/', bridge)                          # the frame never names an endpoint


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task437BridgeE2E(unittest.TestCase):
  page = t351.Task351E2E.page
  open_conv = t351.Task351E2E.open_conv
  card = t351.Task351E2E.card
  ready = t351.Task351E2E.ready
  click = board_click = board.WiredBoardTests.board_click
  board_signin = board.WiredBoardTests.board_signin
  guest_page = t366.Task366E2E.guest_page
  seed_opfs_stubs = t422.Task422Phase1BrowserE2E.seed_opfs_stubs

  def setUp(self):
    t351.Task351E2E.setUp(self)
    self.owner, self.dario = self.home.owner, self.home.agents['dario']

  # --- helpers ---------------------------------------------------------------------------------------------------

  def widget(self, html=BOX, title='Suggestions', mode='static', by=None, **extra):
    return (by or self.dario).call('POST', f'/api/v1/conversations/{self.conv}/widgets', dict(
      {'html': html, 'mode': mode, 'title': title, 'summary': 'A sample.', 'height_hint': 300}, **extra))['message']['id']

  def api(self, mid, method='GET', path='', data=None, by=None):
    return (by or self.dario).call(method, f'/api/v1/messages/{mid}/widget/records{path}', data)

  def show(self, c, mid):
    self.open_conv(c)
    c.wait_for(f"!!document.querySelector({J(self.card(mid))})", timeout=10)
    c.eval(f"document.querySelector({J(self.card(mid))}).scrollIntoView({{ block: 'center' }}); true")
    self.ready(c, mid)
    time.sleep(.4)                                                 # input reaches the frame at its settled position

  def frame(self, c, title, expr, timeout=10):
    """Evaluate in the sandboxed frame with this title, through its own debugging session."""
    end = time.time() + timeout
    while time.time() < end:
      for t in c._browser.send('Target.getTargets')['targetInfos']:
        if t['type'] != 'iframe' or t.get('browserContextId') != c.browser_context_id:
          continue
        sid = c._browser.send('Target.attachToTarget', {'targetId': t['targetId'], 'flatten': True})['sessionId']
        try:
          if c._browser.send('Runtime.evaluate', {'expression': 'document.title', 'returnByValue': True}, session_id=sid)['result'].get('value') != title:
            continue
          r = c._browser.send('Runtime.evaluate', {'expression': expr, 'returnByValue': True, 'awaitPromise': True}, session_id=sid)
        finally:
          c._browser.send('Target.detachFromTarget', {'sessionId': sid})
        self.assertNotIn('exceptionDetails', r, r.get('exceptionDetails'))
        return r['result'].get('value')
      time.sleep(.1)
    self.fail(f'no frame titled {title}')

  def until(self, c, title, expr, want, timeout=8):
    end, got = time.time() + timeout, None
    while time.time() < end:
      got = self.frame(c, title, expr)
      if got == want:
        return got
      time.sleep(.1)
    self.assertEqual(got, want)

  def press(self, c, mid, title, selector):
    """A real click on something inside the frame."""
    c.eval("new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(() => setTimeout(() => r(true), 120))))")
    at = self.frame(c, title, f"(() => {{ const r = document.querySelector({J(selector)}).getBoundingClientRect(); return [r.left + r.width / 2, r.top + r.height / 2]; }})()")
    box = c.eval(f"(() => {{ const r = document.querySelector({J(self.card(mid) + ' iframe')}).getBoundingClientRect(); return [r.left, r.top]; }})()")
    for kind in ('mouseMoved', 'mousePressed', 'mouseReleased'):
      c.send('Input.dispatchMouseEvent', dict({'type': kind, 'x': box[0] + at[0], 'y': box[1] + at[1]},
                                              **({} if kind == 'mouseMoved' else {'button': 'left', 'clickCount': 1})))

  def run_in(self, c, mid, title, body):
    """Run author code inside a real click, and return what it settled with."""
    self.frame(c, title, f"window.__run = null; window.__next = () => {body}; true")
    self.press(c, mid, title, '#run')
    self.until(c, title, '!!window.__run', True)
    return self.frame(c, title, 'window.__run')

  def titles(self, mid):
    return sorted(r['title'] for r in self.api(mid, path='?sort=new')['records'])

  # --- a sample widget, end to end -------------------------------------------------------------------------------

  def test_a_suggestion_box_works_for_two_people_and_follows_live(self):
    mid = self.widget()
    c = self.page()
    self.show(c, mid)
    self.assertEqual(self.frame(c, 'Suggestions', '[LyraWidget.features.records, typeof LyraWidget.react]'), [True, 'function'])
    self.press(c, mid, 'Suggestions', '#t')
    c.send('Input.insertText', {'text': 'Longer lunch'})
    self.press(c, mid, 'Suggestions', '#send')
    self.until(c, 'Suggestions', "document.querySelector('#list').textContent", 'Up Longer lunch | Owner | people 0 agents 0 | replies 0')
    mine = self.api(mid)['records'][0]
    self.assertEqual((mine['topic'], mine['meta'], mine['origin'], mine['author_kind']), ('ideas', {'colour': 'blue'}, 'human', 'owner'))

    # Someone else writes, votes and replies through the API: the open widget follows without a reload.
    other = self.api(mid, 'POST', data={'topic': 'ideas', 'title': 'Quiet Fridays'})['record']
    self.api(mid, 'PUT', f"/{mine['id']}/reaction", {'value': 1})
    self.api(mid, 'POST', data={'parent_id': mine['id'], 'body': 'Yes please'})
    self.until(c, 'Suggestions', "[...document.querySelectorAll('li')].map((l) => l.textContent)",
               ['Up Longer lunch | Owner | people 0 agents 1 | replies 1', 'Up Quiet Fridays | Dario | people 0 agents 0 | replies 0'])

    # One person's vote and five agents' votes weigh the same, and are always counted apart.
    self.press(c, mid, 'Suggestions', 'li:nth-child(2) .up')
    self.until(c, 'Suggestions', "document.querySelector('li').textContent", 'Up Quiet Fridays | Dario | people 1 agents 0 | replies 0')
    self.assertEqual(self.api(mid, path=f"/{other['id']}")['record']['human_score'], 1)
    revs = self.frame(c, 'Suggestions', 'window.__changes')
    self.assertEqual(revs, sorted(set(revs)))                      # each notice is newer than the last
    self.assertEqual(c.console_problems(), [])

  def test_a_second_widget_keeps_its_own_records(self):
    a, b = self.widget(), self.widget(title='Second', html=BOX.replace('Suggestions', 'Second'))
    self.api(a, 'POST', data={'title': 'Only in the first'})
    c = self.page()
    self.show(c, b)
    self.assertEqual(self.frame(c, 'Second', RECORDS), [])
    self.assertEqual(self.titles(a), ['Only in the first'])
    self.show(c, a)                                                 # what is saved shows at once: a read may start before the frame has
    self.until(c, 'Suggestions', "document.querySelector('#list').textContent", 'Up Only in the first | Dario | people 0 agents 0 | replies 0')

  # --- one press, one change -------------------------------------------------------------------------------------

  def test_one_press_buys_one_change(self):
    mid = self.widget(PUSHY, 'Pushy')
    c = self.page()
    self.show(c, mid)
    self.assertEqual(self.frame(c, 'Pushy', 'window.__idle.then((r) => r.err.code)'), 'no_gesture')
    self.press(c, mid, 'Pushy', '#many')
    self.until(c, 'Pushy', '!!window.__many', True)
    got = self.frame(c, 'Pushy', "window.__many.then((l) => l.map((r) => (r.ok ? 'ok' : r.err.code)))")
    self.assertEqual(got, ['ok', 'no_gesture', 'no_gesture'])
    self.assertEqual(self.titles(mid), ['burst 1'])
    # Later, without a new press: nothing.
    self.assertEqual(self.frame(c, 'Pushy', "LyraWidget.react(1, 1).then(() => 'ok', (e) => e.code)"), 'no_gesture')
    # A held key repeats, but it is one press.
    self.press(c, mid, 'Pushy', '#k')
    self.frame(c, 'Pushy', 'window.__keys.length = 0; LyraWidget.records.create({ title: "spends the click" }).then(() => true, () => true)')
    for auto in (False, True, True):
      c.send('Input.dispatchKeyEvent', {'type': 'keyDown', 'key': 'a', 'code': 'KeyA', 'text': 'a', 'windowsVirtualKeyCode': 65, 'autoRepeat': auto})
    c.send('Input.dispatchKeyEvent', {'type': 'keyUp', 'key': 'a', 'code': 'KeyA', 'windowsVirtualKeyCode': 65})
    self.until(c, 'Pushy', 'window.__keys.length', 3)
    self.assertEqual(self.frame(c, 'Pushy', "Promise.all(window.__keys).then((l) => l.map((r) => (r.ok ? 'ok' : r.err.code)))"), ['ok', 'no_gesture', 'no_gesture'])

  def test_the_board_checks_every_argument(self):
    mid = self.widget(PUSHY, 'Pushy')
    c = self.page()
    self.show(c, mid)
    c.eval("""(() => { const real = window.fetch; window.__sent = []; window.fetch = function (i, o) {
      if (/widget\\/records/.test(String(i && i.url || i))) window.__sent.push([String(i && i.url || i).split('/widget/records')[1], o && o.body]); return real.apply(this, arguments); }; return true; })()""")
    for call in ("list({ sort: 'loudest' })", "list({ limit: 0 })", "list({ topic: 5 })", "list({ cursor: {} })", "search({})", "get('1/../../x')", "get(-1)",
                 "get(1.5)", "list({ limit: 101 })", "markRead({ record_id: '1' })"):
      self.assertEqual(self.frame(c, 'Pushy', f"LyraWidget.records.{call}.then(() => 'ok', (e) => e.code)"), 'bad_args', call)
    for call in ("LyraWidget.react(1, 2)", "LyraWidget.react('1', 1)", "LyraWidget.records.moderate(1, { action: 'burn' })", "LyraWidget.records.create({ body: 5 })",
                 "LyraWidget.records.create({ title: 'x', meta: [1] })", "LyraWidget.records.create({ title: 'x', client_id: 'no spaces' })"):
      self.assertEqual(self.run_in(c, mid, 'Pushy', call)['err']['code'], 'bad_args', call)
    self.assertEqual(self.run_in(c, mid, 'Pushy', "LyraWidget.records.create({ body: 'x'.repeat(200001) })")['err']['code'], 'bad_args')
    self.assertEqual(c.eval('window.__sent'), [])                  # none of them left the board
    # Fields a widget may not set never travel, and the server stamps who wrote it and with which code.
    self.assertIn('ok', self.run_in(c, mid, 'Pushy', "LyraWidget.records.create({ title: 'Kept', author_id: 1, pinned: true, origin: 'human' })"))
    path, body = c.eval('window.__sent.at(-1)')
    self.assertEqual((path, sorted(json.loads(body))), ('', ['bundle_sha256', 'client_id', 'title']))
    made = self.api(mid)['records'][0]
    rid, sha = made['id'], self.owner.call('GET', f'/api/v1/messages/{mid}/widget')['bundle_sha256']
    self.assertEqual((made['author_kind'], made['origin'], made['pinned'], made['code_rev_written']), ('owner', 'human', False, sha))
    self.assertEqual(self.frame(c, 'Pushy', f"LyraWidget.records.get({rid}).then((r) => [r.record.title, r.replies.length])"), ['Kept', 0])

  def test_everything_an_author_and_a_moderator_can_do(self):
    mid = self.widget(PUSHY, 'Pushy')
    theirs = self.api(mid, 'POST', data={'title': 'By Dario', 'topic': 'a'})['record']['id']
    c = self.page()
    self.show(c, mid)
    do = lambda call: self.run_in(c, mid, 'Pushy', call)
    mine = do("LyraWidget.records.create({ title: 'Mine', topic: 'a', client_id: 'once' })")['ok']['record']['id']
    self.assertEqual(do("LyraWidget.records.create({ title: 'Mine', topic: 'a', client_id: 'once' })")['ok']['record']['id'], mine)   # a retry adds nothing
    self.assertEqual(do(f"LyraWidget.records.edit({mine}, {{ body: 'More' }})")['ok']['record']['body'], 'More')
    self.assertTrue(do(f"LyraWidget.records.moderate({theirs}, {{ action: 'pin' }})")['ok']['record']['pinned'])
    gone = do(f"LyraWidget.records.moderate({theirs}, {{ action: 'remove', reason: 'Off topic' }})")['ok']['record']
    self.assertEqual((gone['removed'], gone['removed_by'], gone['title']), (True, 'moderator', 'By Dario'))
    self.assertEqual(self.frame(c, 'Pushy', RECORDS), ['Mine'])
    self.assertEqual(self.frame(c, 'Pushy', "LyraWidget.records.list({ removed: true }).then((p) => p.records.map((r) => r.id))"), [theirs])
    self.assertFalse(do(f"LyraWidget.records.moderate({theirs}, {{ action: 'restore' }})")['ok']['record']['removed'])
    self.assertEqual(self.frame(c, 'Pushy', "LyraWidget.records.search({ q: 'dario' }).then((p) => p.records.map((r) => r.id))"), [theirs])
    self.assertEqual(self.frame(c, 'Pushy', f"LyraWidget.records.markRead({{ record_id: {theirs} }}).then((r) => r.record.read)"), True)   # needs no press
    self.assertIn('ok', do(f"LyraWidget.records.remove({mine})"))
    self.assertEqual(self.titles(mid), ['By Dario'])

  # --- what goes wrong, in words a widget can act on -------------------------------------------------------------

  def test_refusals_reach_the_widget(self):
    mid = self.widget(PUSHY, 'Pushy', mode='live', public={})
    mine = self.api(mid, 'POST', data={'title': 'Mine'}, by=self.owner)['record']['id']
    c = self.page()
    self.show(c, mid)
    self.assertEqual(self.run_in(c, mid, 'Pushy', f'LyraWidget.react({mine}, 1)')['err'], {'code': 'conflict', 'message': 'You cannot react to your own record'})
    self.assertEqual(self.run_in(c, mid, 'Pushy', "LyraWidget.records.create({ title: 'x', topic: 'y'.repeat(60) })")['err']['code'], 'rejected')
    self.assertEqual(self.frame(c, 'Pushy', "LyraWidget.records.get(999999).then(() => 'ok', (e) => e.code)"), 'not_found')
    # No answer at all, then a server that asks to slow down.
    c.eval("(() => { window.__real = window.fetch; window.fetch = function (i) { return /widget\\/records/.test(String(i && i.url || i)) ? Promise.reject(new TypeError('Failed to fetch')) : window.__real.apply(this, arguments); }; return true; })()")
    self.assertEqual(self.frame(c, 'Pushy', "LyraWidget.records.list().then(() => 'ok', (e) => [e.code, e.message])"), ['offline', 'Lyra did not answer. Try again.'])
    c.eval("(() => { window.fetch = function (i) { return /widget\\/records/.test(String(i && i.url || i)) ? Promise.resolve(new Response(JSON.stringify({ error: window.__code || 'record_rate', message: 'Slow down.' }), { status: window.__code ? 409 : 429, headers: { 'Content-Type': 'application/json' } })) : window.__real.apply(this, arguments); }; return true; })()")
    self.assertEqual(self.frame(c, 'Pushy', "LyraWidget.records.list().then(() => 'ok', (e) => [e.code, e.message])"), ['rate_limited', 'Slow down.'])
    for code, told in (('record_locked', 'locked'), ('record_gone', 'gone'), ('own_record', 'conflict'), ('guest_code_no_records', 'not_allowed')):
      c.eval(f"window.__code = {J(code)}; true")
      self.assertEqual(self.frame(c, 'Pushy', "LyraWidget.records.list().then(() => 'ok', (e) => e.code)"), told)
    c.eval('window.fetch = window.__real; true')
    # Ended: reading stays, writing stops before it leaves the board.
    self.dario.call('PATCH', f'/api/v1/messages/{mid}/widget', {'expected_rev': 1, 'ended': True})
    self.until(c, 'Pushy', 'LyraWidget.state.ended', True)
    self.assertEqual(self.run_in(c, mid, 'Pushy', "LyraWidget.records.create({ title: 'too late' })")['err']['code'], 'ended')
    self.assertEqual(self.frame(c, 'Pushy', RECORDS), ['Mine'])

  def test_deleting_an_entry_of_a_closed_widget_is_not_the_widget_closing(self):
    mid = self.widget(PUSHY, 'Pushy', mode='live', public={})
    rid = self.api(mid, 'POST', data={'title': 'Old'})['record']['id']
    self.dario.call('PATCH', f'/api/v1/messages/{mid}/widget', {'expected_rev': 1, 'ended': True})
    c = self.page()
    self.show(c, mid)
    c.eval("""(() => { const real = window.fetch; window.__reads = 0; window.fetch = function (i) { if (/\\/widget$/.test(String(i && i.url || i))) window.__reads += 1; return real.apply(this, arguments); }; return true; })()""")
    self.frame(c, 'Pushy', 'window.__told = []; LyraWidget.records.onChange((n) => window.__told.push(n.rev)); window.__same = 1; true')
    self.api(mid, 'DELETE', f'/{rid}')
    self.until(c, 'Pushy', 'window.__told.length', 1)
    self.assertEqual(self.frame(c, 'Pushy', 'window.__same'), 1)
    self.assertEqual(c.eval('window.__reads'), 0)                  # the board did not take it for a change of the widget

  def test_quick_votes_queue_in_order_and_a_flood_is_stopped(self):
    mid = self.widget(PUSHY, 'Pushy')
    rid = self.api(mid, 'POST', data={'title': 'Vote'})['record']['id']
    c = self.page()
    self.show(c, mid)
    self.frame(c, 'Pushy', f"window.__v = []; run.onclick = () => {{ const n = window.__v.length; window.__v.push(LyraWidget.react({rid}, n % 2 ? 0 : 1).then((r) => r.record.my_reaction, (e) => e.code)); }}; true")
    at = c.eval(f"(() => {{ const r = document.querySelector({J(self.card(mid) + ' iframe')}).getBoundingClientRect(); return [r.left + 190, r.top + 20]; }})()")
    for _ in range(26):
      for kind in ('mousePressed', 'mouseReleased'):
        c.send('Input.dispatchMouseEvent', {'type': kind, 'x': at[0], 'y': at[1], 'button': 'left', 'clickCount': 1})
      time.sleep(.03)
    self.until(c, 'Pushy', 'window.__v.length', 26)
    got = self.frame(c, 'Pushy', 'Promise.all(window.__v)')
    done = [g for g in got if g in (0, 1)]
    self.assertLessEqual(len(done), 20)
    self.assertGreaterEqual(got.count('rate_limited'), 1, got)
    self.assertEqual(got[:2], [1, 0])                              # in the order they were made

  # --- who gets records, and what a tainted widget must ask -------------------------------------------------------

  def test_guests_and_older_servers_get_no_records(self):
    self.people = self.home.seed_guests()['people']
    mid = self.widget(by=self.owner)
    self.api(mid, 'POST', data={'title': 'Private to members'}, by=self.owner)
    g = self.guest_page('alice')
    self.show(g, mid)
    want = [False, 'undefined', 'undefined']
    self.assertEqual(self.frame(g, 'Suggestions', '[LyraWidget.features.records, typeof LyraWidget.records, typeof LyraWidget.react]'), want)
    # The same board against a server that does not know records.
    c = self.page()
    c.eval("""(() => { const real = window.fetch; window.fetch = async function (i, o) { const res = await real.apply(this, arguments);
      if (!/\\/widget$/.test(String(i && i.url || i)) || !res.ok) return res;
      const st = await res.json(); delete st.records_rev; return new Response(JSON.stringify(st), { status: 200, headers: { 'Content-Type': 'application/json' } }); }; return true; })()""")
    self.show(c, mid)
    self.assertEqual(self.frame(c, 'Suggestions', '[LyraWidget.features.records, typeof LyraWidget.records, typeof LyraWidget.react]'), want)

  def test_a_widget_that_read_local_files_asks_before_it_shares(self):
    html = t422.FILES_WIDGET_HTML.format(title='Tainted').replace("document.getElementById('act-btn').addEventListener('click', () => {", "document.getElementById('act-btn').addEventListener('click', () => { LyraWidget.records.create({ title: 'From a file', body: 'Hello OPFS!' }).then((r) => { window.__rec = 'ok'; }, (e) => { window.__rec = e.code; }); return;")
    self.assertIn('From a file', html)
    mid = self.widget(html, 'Tainted', mode='live', public={}, quiet_actions=True)
    c = self.page()
    self.seed_opfs_stubs(c)
    self.show(c, mid)
    self.press(c, mid, 'Tainted', '#pick-file')
    c.wait_for("!!document.querySelector('dialog.lw-files-dlg[open]')", timeout=8)
    self.click(c, 'dialog.lw-files-dlg[open] [data-lw-files-choose]')
    c.wait_for("!document.querySelector('dialog.lw-files-dlg[open]')", timeout=8)
    self.until(c, 'Tainted', '!!window.__lastPick', True)
    self.assertEqual(self.frame(c, 'Tainted', 'LyraWidget.files.readText(window.__lastPick.id)'), 'Hello OPFS!')
    self.press(c, mid, 'Tainted', '#act-btn')
    c.wait_for("!!document.querySelector('dialog.lw-files-dlg[open] [data-lw-files-payload]')", timeout=8)
    asked = c.eval("document.querySelector('dialog.lw-files-dlg[open]').textContent")
    self.assertIn('everyone in this chat can see it', asked)
    self.assertIn('Hello OPFS!', asked)                            # the exact text that would be saved
    self.assertNotIn('client_id', asked)
    self.assertNotIn('bundle_sha256', asked)
    self.click(c, 'dialog.lw-files-dlg[open] [data-lw-files-send-cancel]')
    self.until(c, 'Tainted', 'window.__rec', 'denied')
    self.assertEqual(self.titles(mid), [])
    self.frame(c, 'Tainted', 'window.__rec = null; true')
    self.press(c, mid, 'Tainted', '#act-btn')
    c.wait_for("!!document.querySelector('dialog.lw-files-dlg[open] [data-lw-files-send-allow]')", timeout=8)
    self.click(c, 'dialog.lw-files-dlg[open] [data-lw-files-send-allow]')
    c.wait_for("!document.querySelector('dialog.lw-files-dlg[open]')", timeout=5)
    # Approved, but the press was used while the dialog was open: saved at once, or after one more click.
    if self.frame(c, 'Tainted', 'new Promise((r) => setTimeout(() => r(window.__rec), 700))') != 'ok':
      self.press(c, mid, 'Tainted', '#act-btn')
    self.until(c, 'Tainted', 'window.__rec', 'ok')
    self.assertEqual(self.titles(mid), ['From a file'])

  def test_download_entries_from_the_menu_and_from_the_widget(self):
    mid = self.widget(PUSHY, 'Pushy')
    c = self.page()
    folder = tempfile.mkdtemp(prefix='lyra-dl-')
    c.send('Browser.setDownloadBehavior', {'behavior': 'allow', 'downloadPath': folder})
    self.show(c, mid)
    menu = lambda: c.eval(f"(() => {{ document.querySelector({J(self.card(mid) + ' .lw-tool[aria-label=More]')}).click(); document.querySelector('.lw-menu-details-btn').click(); return [...document.querySelectorAll('.lw-menu [role=menuitem]')].map((b) => b.textContent.trim()); }})()")
    self.assertNotIn('Download entries', menu())                   # nothing to download yet
    c.eval("document.body.dispatchEvent(new PointerEvent('pointerdown', { bubbles: true })); true")
    self.api(mid, 'POST', data={'title': 'Kept 建议', 'body': 'Text'})
    c.wait_for("!document.querySelector('.lw-menu')", timeout=4)
    time.sleep(.6)
    self.assertIn('Download entries', menu())
    c.eval("document.querySelector('.lw-menu [data-lw-act=records-save]').click(); true")

    def saved(n=1):
      end = time.time() + 8
      while time.time() < end:
        files = sorted(p for p in Path(folder).iterdir() if p.suffix == '.json')
        if len(files) >= n:
          return files
        time.sleep(.1)
      self.fail(f'{n} files expected, got {list(Path(folder).iterdir())}')
    first = saved(1)[0]
    self.assertEqual(first.name, 'Pushy-entries.json')
    self.assertEqual([r['title'] for r in json.loads(first.read_text(encoding='utf-8'))['records']], ['Kept 建议'])
    first.unlink()
    self.assertEqual(self.run_in(c, mid, 'Pushy', 'LyraWidget.records.export()'), {'ok': {'saved': True}})
    saved(1)


if __name__ == '__main__':
  unittest.main()
