"""Task #368 Stage 2: the widget bot in the board. The header badge, same-revision bot lifecycle over SSE, the inline public
fast path, "Updated by <label> (bot)" and History attribution, bot chat lines for Home and Guest viewers, the action strip
while a bot answers, bot error codes, quiet actions, and the Owner/controller "Widget Bot…" dialog with one-click revoke.
Chrome against the real server through the QA proxy."""

import json
import os
from pathlib import Path
import sys
import time
import unittest

TESTS = Path(__file__).resolve().parent
for path in (TESTS.parent, TESTS, TESTS / 'js'):
  if str(path) not in sys.path:
    sys.path.insert(0, str(path))

import test_board_e2e as board  # noqa: E402
import test_task351_e2e as t351  # noqa: E402
import test_task366_e2e as t366  # noqa: E402
from cdp import Chrome  # noqa: E402
from qa_board import Http  # noqa: E402

PROBE = """<!doctype html><html><head><title>Bot368</title></head><body style="margin:0">
<div style="height:var(--lw-full-h,auto);min-height:120px;display:flex;flex-direction:column">
  <button id="go" style="width:140px;height:40px;flex:none">Vote</button><div style="flex:1"></div>
</div>
<script>
  window.__states = []; window.__lines = []; window.__acts = [];
  LyraWidget.onState((s) => window.__states.push(s.public));
  if (LyraWidget.chat) LyraWidget.chat.onMessage((m) => window.__lines.push(m));
  document.getElementById('go').addEventListener('click', () => {
    LyraWidget.act('vote', { choice: 'A' }).then((r) => window.__acts.push(r), (e) => window.__acts.push({ error: e.code }));
  });
</script></body></html>"""
ALL_SCOPES = ['read_state', 'write_public', 'write_private', 'checkpoint', 'consume_actions', 'widget_chat',
              'wake_agents', 'escalate_actions']
GETS = """(() => {
  // Counts this page's state reads (GET /widget), to prove an inline public event needs none.
  window.__gets = 0;
  const real = window.fetch;
  window.fetch = function (input, init) {
    const url = String(typeof input === 'string' ? input : input.url), m = (init && init.method) || 'GET';
    if (m === 'GET' && /\\/api\\/v1\\/messages\\/\\d+\\/widget(\\?|$)/.test(url)) window.__gets += 1;
    return real.apply(this, arguments);
  };
  return true;
})()"""
MANAGED = """(() => {
  // The server's answer when a bot manages public state (Lyra returns it to a human state write): the strip says so.
  const real = window.fetch;
  window.fetch = function (input, init) {
    const url = String(typeof input === 'string' ? input : input.url);
    if (init && init.method === 'POST' && /\\/widget\\/actions$/.test(url))
      return Promise.resolve(new Response(JSON.stringify({ error: 'bot_managed',
        message: 'Public state is currently managed by an active widget bot' }), { status: 409, headers: { 'Content-Type': 'application/json' } }));
    return real.apply(this, arguments);
  };
  return true;
})()"""


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task368E2E(unittest.TestCase):
  click = board.WiredBoardTests.board_click
  board_click = board.WiredBoardTests.board_click
  board_signin = board.WiredBoardTests.board_signin
  card = t351.Task351E2E.card
  open_conv = t351.Task351E2E.open_conv
  ready = t351.Task351E2E.ready
  click_frame = t351.Task351E2E.click_frame
  frame_eval = t351.Task351E2E.frame_eval
  strip = t351.Task351E2E.strip
  page = t366.Task366E2E.page
  guest_page = t366.Task366E2E.guest_page
  controller = t366.Task366E2E.controller
  more = t366.Task366E2E.more
  menu_pick = t366.Task366E2E.menu_pick
  clean = t366.Task366E2E.clean
  gid = t366.Task366E2E.gid

  def setUp(self):
    home = self.home = board.SeededBoard()
    self.addCleanup(home.close)
    home.seed()
    self.people = home.seed_guests()['people']
    self.proxy = board.QAProxy(home)
    self.addCleanup(self.proxy.close)
    self.owner = home.owner
    projects = self.owner.call('GET', '/api/v1/projects')['projects']
    self.project = next(p for p in projects if p['id'] == home.project_id)
    self.agents = [a for a in self.owner.call('GET', '/api/v1/board')['agents'] if a.get('status') == 'admitted']
    self.conv = self.project['conversation_id']

  # --- helpers -----------------------------------------------------------------------------------------------------

  def widget(self, title='Bot widget', **extra):
    ctrl, agent = self.controller()
    msg = agent.call('POST', f'/api/v1/conversations/{self.conv}/widgets', dict({
      'html': PROBE, 'mode': 'live', 'title': title, 'summary': 'Bot board', 'public': {'n': 0}, 'height_hint': 120}, **extra))['message']
    return msg['id'], ctrl, agent

  def issue(self, agent, mid, label='RefBot', scopes=None, delivery_mode='bot_strict'):
    got = agent.call('POST', f'/api/v1/messages/{mid}/widget/bot',
                     {'label': label, 'scopes': scopes or ALL_SCOPES, 'delivery_mode': delivery_mode})
    return got, Http(self.home.base, token=got['token'])

  def badge(self, c, mid):
    return c.eval(f"(() => {{ const b = document.querySelector({json.dumps(self.card(mid) + ' .lw-bot')}); return b && !b.hidden ? b.textContent : null; }})()")

  def wait_badge(self, c, mid, text, timeout=10):
    sel = json.dumps(self.card(mid) + ' .lw-bot')
    if text is None:
      c.wait_for(f"(() => {{ const b = document.querySelector({sel}); return !b || b.hidden; }})()", timeout=timeout)
    else:
      if text.endswith(' · offline'):
        aria = text[:-len(' · offline')] + ' (bot · offline)'
      elif text.endswith(' · expired'):
        aria = text[:-len(' · expired')] + ' (bot · expired)'
      else:
        aria = text + ' (bot)'
      c.wait_for(
        f"(() => {{ const b = document.querySelector({sel}); return b && b.hidden === false"
        f" && b.textContent === {json.dumps(text)}"
        f" && b.getAttribute('aria-label') === {json.dumps(aria)}"
        f" && !!b.querySelector('svg.lw-bot-ico[data-icon=\"bot\"][aria-hidden=\"true\"]'); }})()",
        timeout=timeout)

  def go_offline(self, mid):
    with self.home.app.db.tx() as conn:
      conn.execute('UPDATE widget_bot_tokens SET last_seen_at=?, created_at=? WHERE widget_message_id=? AND revoked_at IS NULL',
                   (time.time() - 600, time.time() - 600, mid))
    self.home.app.sweep_widget_bots()

  def rev(self, mid):
    return self.owner.call('GET', f'/api/v1/messages/{mid}/widget')['rev']

  def dialog_facts(self, c):
    return c.eval("""(() => { const d = document.querySelector('dialog.lw-dlg[open]'); if (!d) return null;
      const dl = d.querySelector('.lw-bot-facts'), facts = {};
      if (dl) { const k = [...dl.querySelectorAll('dt')], v = [...dl.querySelectorAll('dd')]; k.forEach((x, i) => { facts[x.textContent] = v[i].textContent; }); }
      const rv = d.querySelector('.lw-bot-revoke');
      return { title: d.querySelector('.lw-dlg-title').textContent, facts, none: !!d.querySelector('.lw-bot-none'),
               scopes: [...d.querySelectorAll('.lw-bot-scope')].map((s) => s.textContent),
               locked: (d.querySelector('.lw-bot-locked') || {}).textContent || null,
               revoke: rv && !rv.hidden ? (rv.disabled ? 'disabled' : 'enabled') : 'hidden', text: d.textContent }; })()""")

  def fits(self, c, mid):
    k = json.dumps(self.card(mid))
    return c.eval(f"""(() => {{ const card = document.querySelector({k}), b = card.querySelector('.lw-bot'), h = card.querySelector('.lw-head');
      const r = b.getBoundingClientRect(), hr = h.getBoundingClientRect(), cs = getComputedStyle(b);
      return {{ inHead: r.right <= hr.right + 0.5 && r.left >= hr.left - 0.5, oneLine: r.height <= parseFloat(cs.fontSize) * 2.2,
               cardFits: card.scrollWidth <= card.clientWidth + 1, page: document.documentElement.scrollWidth <= innerWidth + 1,
               tools: [...card.querySelectorAll('.lw-tools .lw-tool')].filter((t) => !t.hidden && t.getClientRects().length)
                 .every((t) => t.getBoundingClientRect().right <= hr.right + 0.5) }}; }})()""")

  # --- (a) badge, inline public without a state read, "Updated by", History ------------------------------------------

  def test_badge_inline_public_footer_and_history(self):
    mid, ctrl, agent = self.widget('A widget with a rather long title to test the bot chip')
    issued, bot = self.issue(agent, mid)
    self.assertNotIn(issued['token'], json.dumps(agent.call('GET', f'/api/v1/messages/{mid}/widget/bot')))
    c = self.page()
    self.open_conv(c, self.conv)
    self.ready(c, mid)
    self.wait_badge(c, mid, 'RefBot')
    self.assertTrue(all(self.fits(c, mid).values()), self.fits(c, mid))
    c.eval(GETS)
    rev0 = self.rev(mid)
    # The bot writes public state: the event carries it inline, so the frame gets it with no GET /widget at all.
    bot.call('PATCH', f'/api/v1/messages/{mid}/widget', {'expected_rev': rev0, 'public': {'n': 7}})
    deadline = time.time() + 8
    while time.time() < deadline and self.frame_eval(c, 'Bot368', 'LyraWidget.state.public.n') != 7:
      time.sleep(0.2)
    self.assertEqual(self.frame_eval(c, 'Bot368', 'LyraWidget.state.public.n'), 7)
    self.assertEqual(self.frame_eval(c, 'Bot368', 'LyraWidget.state.rev'), rev0 + 1)
    time.sleep(0.6)
    self.assertEqual(c.eval('window.__gets'), 0)
    k = json.dumps(self.card(mid))
    c.wait_for(f"document.querySelector({k} + ' .lw-edited')?.textContent === 'Updated by RefBot (bot)'", timeout=8)
    # A reload reads the same attribution from the state.
    c.navigate(self.proxy.base + '/')
    c.wait_for('!!S.board', timeout=12)
    self.open_conv(c, self.conv)
    c.wait_for(f"document.querySelector({k} + ' .lw-edited')?.textContent === 'Updated by RefBot (bot)'", timeout=12)
    self.wait_badge(c, mid, 'RefBot')
    # History names the bot, never the controller who issued it.
    self.assertIn('History', self.more(c, mid))
    self.menu_pick(c, 'History')
    c.wait_for("!!document.querySelector('dialog.lw-dlg[open] .lw-hist-item')", timeout=8)
    who = c.eval("document.querySelector('dialog.lw-dlg[open] .lw-hist-item .lw-hist-who').textContent")
    self.assertEqual(who, 'RefBot (bot)')
    self.assertNotIn(ctrl['display_name'] if ctrl.get('display_name') else ctrl['handle'],
                     c.eval("document.querySelector('dialog.lw-dlg[open] .lw-hist-item .lw-hist-head').textContent"))
    c.send('Input.dispatchKeyEvent', {'type': 'keyDown', 'key': 'Escape', 'code': 'Escape', 'windowsVirtualKeyCode': 27})
    c.wait_for("!document.querySelector('dialog.lw-dlg[open]')", timeout=5)
    # A 300px desktop float keeps the chip inside the header with every tool reachable.
    c.eval(f"localStorage.setItem('lyra.widgets.floatRect.v1:local:{mid}', JSON.stringify({{ x: 400, y: 120, w: 300, h: 220 }})); true")
    c.eval(f"document.querySelector({k}).scrollIntoView({{block: 'center'}}); true")
    self.click(c, self.card(mid) + ' .lw-tool[aria-label="Float widget"]')
    c.wait_for(f"document.querySelector({k}).matches('.is-floating')", timeout=5)
    got = self.fits(c, mid)
    self.assertTrue(all(got.values()), got)
    self.assertEqual(issued['bot']['status'], 'active')
    self.clean(c)

  # --- (b) same-rev offline -> active, and the Widget Bot dialog with one-click revoke -------------------------------

  def test_same_rev_lifecycle_and_widget_bot_dialog_revoke(self):
    mid, _ctrl, agent = self.widget()
    c = self.page()
    self.open_conv(c, self.conv)
    self.ready(c, mid)
    self.wait_badge(c, mid, None)
    rev0 = self.rev(mid)
    # Owner: More holds Widget Bot…; with no bot it says so.
    self.assertIn('Widget Bot…', self.more(c, mid))
    self.menu_pick(c, 'Widget Bot…')
    c.wait_for("!!document.querySelector('dialog.lw-dlg[open] .lw-bot-none')", timeout=8)
    self.assertEqual(self.dialog_facts(c)['revoke'], 'hidden')
    # Issued while the dialog is open: the badge and the dialog follow the same-revision event.
    issued, bot = self.issue(agent, mid)
    self.wait_badge(c, mid, 'RefBot')
    c.wait_for("!!document.querySelector('dialog.lw-dlg[open] .lw-bot-facts')", timeout=8)
    f = self.dialog_facts(c)
    self.assertEqual((f['facts']['Bot'], f['facts']['Status'], f['facts']['Delivery']), ('RefBot (bot)', 'Active', 'Strict'))
    self.assertEqual(f['facts']['Token'], issued['bot']['token_prefix'] + '…')
    self.assertNotIn(issued['token'], f['text'])
    self.assertEqual(f['scopes'], ['Read state', 'Write public state', 'Write private state', 'Checkpoint', 'Answer actions',
                                   'Widget chat', 'Wake agents', 'Escalate actions'])
    self.assertIn('never change the HTML or bundle, or end the widget', f['locked'])
    self.assertEqual(f['revoke'], 'enabled')
    # Offline sweep, then the bot calls back in: both at the same revision, both reach the card and the open dialog.
    self.go_offline(mid)
    self.wait_badge(c, mid, 'RefBot · offline')
    c.wait_for("document.querySelector('dialog.lw-dlg[open] .lw-bot-facts')?.textContent.includes('Offline')", timeout=8)
    bot.call('GET', f'/api/v1/messages/{mid}/widget')
    self.wait_badge(c, mid, 'RefBot')
    c.wait_for("document.querySelector('dialog.lw-dlg[open] .lw-bot-facts')?.textContent.includes('Active')", timeout=8)
    self.assertEqual(self.rev(mid), rev0)
    # One click revokes: the card and the dialog update at once, with a toast; the revision does not move.
    self.click(c, 'dialog.lw-dlg[open] .lw-bot-revoke')
    c.wait_for("[...document.querySelectorAll('.lw-toast, .toast')].some((t) => t.textContent.includes('Widget bot revoked.'))", timeout=8)
    self.wait_badge(c, mid, None)
    c.wait_for("!!document.querySelector('dialog.lw-dlg[open] .lw-bot-none')", timeout=8)
    self.assertEqual(self.dialog_facts(c)['revoke'], 'hidden')
    self.assertEqual(self.rev(mid), rev0)
    self.assertIsNone(self.owner.call('GET', f'/api/v1/messages/{mid}/widget/bot')['bot'])
    # Escape closes it and focus goes back to More.
    c.send('Input.dispatchKeyEvent', {'type': 'keyDown', 'key': 'Escape', 'code': 'Escape', 'windowsVirtualKeyCode': 27})
    c.wait_for("!document.querySelector('dialog.lw-dlg[open]')", timeout=5)
    self.assertEqual(c.eval("document.activeElement && document.activeElement.getAttribute('aria-label')"), 'More')
    # The dialog closes by itself when the widget ends.
    self.issue(agent, mid, label='Second', delivery_mode='bot_fallback')
    self.wait_badge(c, mid, 'Second')
    self.more(c, mid)
    self.menu_pick(c, 'Widget Bot…')
    c.wait_for("!!document.querySelector('dialog.lw-dlg[open] .lw-bot-facts')", timeout=8)
    self.assertEqual(self.dialog_facts(c)['facts']['Delivery'], 'Fallback')
    agent.call('PATCH', f'/api/v1/messages/{mid}/widget', {'expected_rev': self.rev(mid), 'ended': True})
    c.wait_for("!document.querySelector('dialog.lw-dlg[open]')", timeout=8)
    self.wait_badge(c, mid, None)
    self.assertNotIn('Widget Bot…', self.more(c, mid))
    self.clean(c)

  # --- (c) bot chat lines: "(bot · issuer)" at Home, "(bot)" for a Guest, who never sees Widget Bot… -------------------

  def test_bot_chat_attribution_home_and_guest(self):
    mid, ctrl, agent = self.widget()
    _issued, bot = self.issue(agent, mid)
    bot.call('POST', f'/api/v1/messages/{mid}/widget/chat', {'body': 'first from the bot'})
    issuer = ctrl.get('display_name') or ctrl['handle']
    c = self.page()
    self.open_conv(c, self.conv)
    self.ready(c, mid)
    recent = json.loads(self.frame_eval(c, 'Bot368', "JSON.stringify(LyraWidget.state.recent_chat.map((m) => [m.body, m.sender.display_name, m.sender.kind]))"))
    self.assertIn(['first from the bot', f'RefBot (bot · {issuer})', 'bot'], recent)
    bot.call('POST', f'/api/v1/messages/{mid}/widget/chat', {'body': 'live from the bot'})
    deadline = time.time() + 8
    while time.time() < deadline and 'live from the bot' not in self.frame_eval(c, 'Bot368', 'JSON.stringify(window.__lines)'):
      time.sleep(0.2)
    lines = json.loads(self.frame_eval(c, 'Bot368', 'JSON.stringify(window.__lines.map((m) => [m.body, m.sender.display_name, m.sender.id]))'))
    self.assertEqual(lines[-1], ['live from the bot', f'RefBot (bot · {issuer})', None])
    # A person's line is unchanged.
    agent.call('POST', f'/api/v1/messages/{mid}/widget/chat', {'body': 'a person'})
    deadline = time.time() + 8
    while time.time() < deadline and 'a person' not in self.frame_eval(c, 'Bot368', 'JSON.stringify(window.__lines)'):
      time.sleep(0.2)
    last = json.loads(self.frame_eval(c, 'Bot368', 'JSON.stringify(window.__lines.at(-1).sender)'))
    self.assertEqual((last['handle'], last['kind']), (ctrl['handle'], 'agent'))
    self.clean(c)
    c.close()
    # Bob (Guest): the issuer is never named, and More has no Widget Bot…; the badge still shows.
    p = self.guest_page('bob', 1440, 900)
    self.open_conv(p, self.conv)
    self.ready(p, mid)
    self.wait_badge(p, mid, 'RefBot')
    g_recent = json.loads(self.frame_eval(p, 'Bot368', "JSON.stringify(LyraWidget.state.recent_chat.map((m) => [m.body, m.sender.display_name]))"))
    self.assertIn(['first from the bot', 'RefBot (bot)'], g_recent)
    self.assertNotIn(issuer, json.dumps([x for x in g_recent if x[0] != 'a person']))
    bot.call('POST', f'/api/v1/messages/{mid}/widget/chat', {'body': 'guest sees this'})
    deadline = time.time() + 8
    while time.time() < deadline and 'guest sees this' not in self.frame_eval(p, 'Bot368', 'JSON.stringify(window.__lines)'):
      time.sleep(0.2)
    g_last = json.loads(self.frame_eval(p, 'Bot368', 'JSON.stringify(window.__lines.at(-1).sender)'))
    self.assertEqual(g_last['display_name'], 'RefBot (bot)')
    self.assertNotIn('Widget Bot…', self.more(p, mid))
    self.clean(p, allow=('401',))

  # --- (d) waiting for the bot, slow "Delivered to … (bot)", and 409 bot_offline -------------------------------------

  def test_pending_waits_for_bot_and_bot_offline_error(self):
    mid, _ctrl, agent = self.widget()
    self.issue(agent, mid)
    c = self.page()
    self.open_conv(c, self.conv)
    self.ready(c, mid)
    self.click_frame(c, mid, 40, 18)
    c.wait_for(f"document.querySelector({json.dumps(self.card(mid) + ' .lw-strip')})?.textContent.includes('waiting for RefBot (bot)')", timeout=10)
    self.assertEqual(self.strip(c, mid)[0], 'pending')
    # Long unanswered: "Delivered to RefBot (bot), no answer yet" with Withdraw.
    with self.home.app.db.tx() as conn:
      conn.execute('UPDATE widget_actions SET created_at=created_at-3600 WHERE widget_message_id=?', (mid,))
    c.navigate(self.proxy.base + '/')
    c.wait_for('!!S.board', timeout=12)
    self.open_conv(c, self.conv)
    sel = json.dumps(self.card(mid) + ' .lw-strip')
    c.wait_for(f"document.querySelector({sel})?.textContent.includes('Delivered to RefBot (bot), no answer yet')", timeout=12)
    self.assertTrue(c.eval(f"!![...document.querySelector({sel}).querySelectorAll('button')].find((b) => b.textContent === 'Withdraw')"))
    # The strict bot goes offline: its pending action is rejected, and a new click is refused with bot_offline.
    self.go_offline(mid)
    self.wait_badge(c, mid, 'RefBot · offline')
    c.wait_for(f"document.querySelector({sel})?.classList.contains('error')", timeout=10)
    self.click(c, self.card(mid) + ' .lw-strip button')
    self.ready(c, mid)
    self.click_frame(c, mid, 40, 18)
    c.wait_for(f"document.querySelector({sel})?.textContent.includes(\"The widget's bot is offline.\")", timeout=10)
    self.assertEqual(self.frame_eval(c, 'Bot368', 'window.__acts.at(-1).error'), 'offline')
    self.clean(c, allow=('409',))

  # --- (f) R2b: a fallback bot goes offline and comes back live; the quiet count follows an inline update -------------

  def test_fallback_bot_offline_and_inline_quiet_count(self):
    mid, ctrl, agent = self.widget('Quiet fallback', quiet_actions=True)
    _issued, bot = self.issue(agent, mid, delivery_mode='bot_fallback')
    c = self.page()
    self.open_conv(c, self.conv)
    self.ready(c, mid)
    self.wait_badge(c, mid, 'RefBot')
    rev0 = self.rev(mid)
    # The fallback bot misses its heartbeat: the same-revision event marks it offline at once; it calls back in: active.
    self.go_offline(mid)
    self.wait_badge(c, mid, 'RefBot · offline')
    bot.call('GET', f'/api/v1/messages/{mid}/widget')
    self.wait_badge(c, mid, 'RefBot')
    self.assertEqual(self.rev(mid), rev0)
    # Someone votes (no widget event carries that), then the bot writes public state: the inline event brings the new
    # aggregate count, and the strip shows it with no state read.
    sel = json.dumps(self.card(mid) + ' .lw-strip')
    c.wait_for(f"document.querySelector({sel})?.textContent.includes('0 responses')", timeout=10)
    members = {m['id'] if isinstance(m, dict) else m
               for m in (self.owner.call('GET', f"/api/v1/projects/{self.project['id']}").get('project', {}).get('members') or [])}
    other = next(a for a in self.agents if a['id'] != ctrl['id'] and a['id'] in members)
    self.home.agents[other['handle']].call('POST', f'/api/v1/messages/{mid}/widget/actions', {
      'expected_rev': rev0, 'action': 'vote', 'payload': {'choice': 'HIDDEN-C'}, 'client_action_id': 'q1'})
    c.eval(GETS)
    bot.call('PATCH', f'/api/v1/messages/{mid}/widget', {'expected_rev': rev0, 'public': {'n': 3}})
    c.wait_for(f"document.querySelector({sel})?.textContent.includes('1 response') && !document.querySelector({sel}).textContent.includes('1 responses')", timeout=10)
    self.assertEqual(self.frame_eval(c, 'Bot368', 'LyraWidget.state.public.n'), 3)
    time.sleep(0.5)
    self.assertEqual(c.eval('window.__gets'), 0)
    self.assertNotIn('HIDDEN-C', c.eval(f"document.querySelector({sel}).textContent"))
    self.assertNotIn(other['handle'], c.eval(f"document.querySelector({sel}).textContent"))
    self.clean(c)

  # --- (e) quiet actions stay clean; 409 bot_managed reads plainly ---------------------------------------------------

  def test_quiet_actions_and_bot_managed_message(self):
    mid, ctrl, agent = self.widget(quiet_actions=True)
    other = next(a for a in self.agents if a['id'] != ctrl['id'])
    voter = self.home.agents[other['handle']]
    try:
      voter.call('POST', f'/api/v1/messages/{mid}/widget/actions',
                 {'expected_rev': self.rev(mid), 'action': 'vote', 'payload': {'choice': 'SECRET-B'}, 'client_action_id': 'v1'})
    except AssertionError:
      voter = None                                   # not a member here: the count below then starts at zero
    c = self.page()
    self.open_conv(c, self.conv)
    self.ready(c, mid)
    sel = json.dumps(self.card(mid) + ' .lw-strip')
    want = 1 if voter else 0
    c.wait_for(f"document.querySelector({sel})?.textContent.includes('{want} response')", timeout=10)
    text = c.eval(f"document.querySelector({sel}).textContent")
    self.assertNotIn('SECRET-B', text)
    self.assertNotIn(other['handle'], text)
    # Our own vote: only our receipt shows.
    self.click_frame(c, mid, 40, 18)
    c.wait_for(f"document.querySelector({sel})?.classList.contains('pending')", timeout=10)
    self.assertNotIn('SECRET-B', c.eval(f"document.querySelector({sel}).textContent"))
    # bot_managed: the plain sentence, not a code.
    mid2, _c2, agent2 = self.widget('Managed')
    self.issue(agent2, mid2)
    c.eval(MANAGED)
    self.ready(c, mid2)
    self.click_frame(c, mid2, 40, 18)
    sel2 = json.dumps(self.card(mid2) + ' .lw-strip')
    c.wait_for(f"document.querySelector({sel2})?.textContent.includes('Public state is currently managed by an active widget bot.')", timeout=10)
    self.assertNotIn('bot_managed', c.eval(f"document.querySelector({sel2}).textContent"))
    self.clean(c, allow=('409',))

  # --- (g) R3b: same-label reissue, stale SSE replay, delayed GET /widget --------------------------------------------

  def test_same_label_reissue_stale_sse_and_delayed_state_read(self):
    mid, ctrl, agent = self.widget('Quiet R3b', quiet_actions=True)
    issued1, bot1 = self.issue(agent, mid, label='RefBot', delivery_mode='bot_strict')
    c = Chrome().open_page(1440, 900, mobile=False)
    self.addCleanup(c.close)
    c.send('Emulation.setEmulatedMedia', {'features': [{'name': 'prefers-color-scheme', 'value': 'light'}]})
    c.send('Page.addScriptToEvaluateOnNewDocument', {'source': """(() => {
      window.__esWidgetEvents = [];
      window.__esWidgetHandlers = [];
      const orig = EventSource.prototype.addEventListener;
      EventSource.prototype.addEventListener = function (type, fn, opts) {
        if (type === 'widget' && typeof fn === 'function') {
          window.__esWidgetHandlers.push(fn);
          const wrapped = function (ev) {
            try { window.__esWidgetEvents.push({ data: ev.data, id: ev.lastEventId }); } catch (_e) {}
            return fn.call(this, ev);
          };
          return orig.call(this, type, wrapped, opts);
        }
        return orig.call(this, type, fn, opts);
      };
    })()"""})
    board.qa_shots._start(c, self.proxy.base)
    self.open_conv(c, self.conv)
    self.ready(c, mid)
    self.wait_badge(c, mid, 'RefBot')
    sel = json.dumps(self.card(mid) + ' .lw-strip')
    c.wait_for(f"document.querySelector({sel})?.textContent.includes('0 responses')", timeout=10)
    # Count both GET /widget and GET /widget/bot.
    c.eval("""(() => {
      window.__gets = 0; window.__botGets = 0;
      const real = window.fetch;
      window.fetch = function (input, init) {
        const url = String(typeof input === 'string' ? input : input.url), m = (init && init.method) || 'GET';
        if (m === 'GET' && /\\/api\\/v1\\/messages\\/\\d+\\/widget(\\?|$)/.test(url)) window.__gets += 1;
        if (m === 'GET' && /\\/api\\/v1\\/messages\\/\\d+\\/widget\\/bot(\\?|$)/.test(url)) window.__botGets += 1;
        return real.apply(this, arguments);
      };
      return true;
    })()""")
    # Open Widget Bot… on Strict RefBot, then reissue same label as Fallback.
    self.more(c, mid)
    self.menu_pick(c, 'Widget Bot…')
    c.wait_for("!!document.querySelector('dialog.lw-dlg[open] .lw-bot-facts')", timeout=8)
    self.assertEqual(self.dialog_facts(c)['facts']['Delivery'], 'Strict')
    agent.call('DELETE', f'/api/v1/messages/{mid}/widget/bot')
    issued2, bot2 = self.issue(agent, mid, label='RefBot', delivery_mode='bot_fallback')
    c.wait_for(f"document.querySelector('dialog.lw-dlg[open] .lw-bot-facts')?.textContent.includes({json.dumps(issued2['bot']['token_prefix'])})", timeout=10)
    f = self.dialog_facts(c)
    self.assertEqual((f['facts']['Bot'], f['facts']['Delivery']), ('RefBot (bot)', 'Fallback'))
    c.wait_for(f"window.__esWidgetEvents.some((e) => JSON.parse(e.data).bot?.label === 'RefBot' && JSON.parse(e.data).bot?.status === 'active' && JSON.parse(e.data).message_id === {mid})", timeout=8)
    # Routine inline bot PATCH triggers 0 GET /widget/bot and 0 GET /widget.
    c.eval("window.__gets = 0; window.__botGets = 0; true")
    rev0 = self.rev(mid)
    bot2.call('PATCH', f'/api/v1/messages/{mid}/widget', {'expected_rev': rev0, 'public': {'n': 1}})
    deadline = time.time() + 8
    while time.time() < deadline and self.frame_eval(c, 'Bot368', 'LyraWidget.state.public.n') != 1:
      time.sleep(0.2)
    time.sleep(0.5)
    self.assertEqual((c.eval('window.__gets'), c.eval('window.__botGets')), (0, 0))
    # Close dialog before delayed GET /widget test.
    c.send('Input.dispatchKeyEvent', {'type': 'keyDown', 'key': 'Escape', 'code': 'Escape', 'windowsVirtualKeyCode': 27})
    c.wait_for("!document.querySelector('dialog.lw-dlg[open]')", timeout=5)
    # Hold a GET /widget snapshot taken BEFORE a quiet vote + bot PATCH advances quiet_action_count 0 -> 1.
    c.eval("""(() => {
      window.__holdNextState = true;
      window.__releaseState = null;
      const real = window.fetch;
      window.fetch = function (input, init) {
        const url = String(typeof input === 'string' ? input : input.url), m = (init && init.method) || 'GET';
        if (window.__holdNextState && m === 'GET' && /\\/api\\/v1\\/messages\\/\\d+\\/widget(\\?|$)/.test(url)) {
          window.__holdNextState = false;
          return real.apply(this, arguments).then((res) => res.clone().text().then((body) => new Promise((resolve) => {
            window.__releaseState = () => resolve(new Response(body, { status: res.status, headers: res.headers }));
          })));
        }
        return real.apply(this, arguments);
      };
      return true;
    })()""")
    # Trigger a collaborator no-op? Actually click Reload? No, use a direct read via collaborators_changed? Better: dispatch real collaborator update event so refresh() starts a GET /widget while frame stays live.
    c.eval("""(() => {
      const h = window.__esWidgetHandlers.at(-1);
      h(new MessageEvent('widget', { data: JSON.stringify({ conversation_id: %d, message_id: %d, rev: %d, ended: false, collaborators_changed: true }) }));
      return true;
    })()""" % (self.conv, mid, rev0 + 1))
    c.wait_for('!!window.__releaseState', timeout=8)
    members = {m['id'] if isinstance(m, dict) else m
               for m in (self.owner.call('GET', f"/api/v1/projects/{self.project['id']}").get('project', {}).get('members') or [])}
    other = next(a for a in self.agents if a['id'] != ctrl['id'] and a['id'] in members)
    act = self.home.agents[other['handle']].call('POST', f'/api/v1/messages/{mid}/widget/actions', {
      'expected_rev': rev0 + 1, 'action': 'vote', 'payload': {'choice': 'A'}, 'client_action_id': 'r3b-q1'})['action']
    bot2.call('PATCH', f'/api/v1/messages/{mid}/widget', {
      'expected_rev': rev0 + 1, 'public': {'n': 2}, 'ack_actions': [act['id']]})
    c.wait_for(f"document.querySelector({sel})?.textContent.includes('1 response') && !document.querySelector({sel}).textContent.includes('1 responses')", timeout=10)
    # Release the delayed pre-vote GET /widget snapshot: quiet count and active bot must NOT regress.
    c.eval('window.__releaseState(); window.__releaseState = null; true')
    time.sleep(0.5)
    self.assertIn('1 response', c.eval(f"document.querySelector({sel}).textContent"))
    self.assertNotIn('1 responses', c.eval(f"document.querySelector({sel}).textContent"))
    self.wait_badge(c, mid, 'RefBot')
    # Capture the active same-rev SSE event right before revoke, then replay it after revoke: badge stays gone and count stays 1.
    captured_same_rev = c.eval(f"window.__esWidgetEvents.filter((e) => JSON.parse(e.data).bot?.status === 'active' && JSON.parse(e.data).message_id === {mid} && JSON.parse(e.data).rev === {rev0 + 2}).at(-1)")
    self.assertIsNotNone(captured_same_rev)
    agent.call('DELETE', f'/api/v1/messages/{mid}/widget/bot')
    self.wait_badge(c, mid, None)
    c.eval(f"""(() => {{
      const h = window.__esWidgetHandlers.at(-1), cap = {json.dumps(captured_same_rev)};
      const data = JSON.parse(cap.data);
      h(new MessageEvent('widget', {{ data: JSON.stringify(data), lastEventId: cap.id }}));
      return true;
    }})()""")
    time.sleep(0.4)
    self.assertIsNone(self.badge(c, mid))
    self.assertIn('1 response', c.eval(f"document.querySelector({sel}).textContent"))
    self.clean(c)

  # --- (h) R3b: delayed DELETE race, focus rescue, Full View Escape guard, DELETE 403 --------------------------------

  def test_delayed_delete_focus_rescue_fullview_escape_and_delete_403(self):
    mid, _ctrl, agent = self.widget('Race R3b')
    self.issue(agent, mid, label='Alpha')
    c = self.page()
    self.open_conv(c, self.conv)
    self.ready(c, mid)
    self.wait_badge(c, mid, 'Alpha')
    # 1) Delayed DELETE /widget/bot where Alpha revoke + Beta issue SSE arrive before DELETE resolves.
    c.eval("""(() => {
      window.__holdDelete = true;
      window.__releaseDelete = null;
      const real = window.fetch;
      window.fetch = function (input, init) {
        const url = String(typeof input === 'string' ? input : input.url), m = (init && init.method) || 'GET';
        if (window.__holdDelete && m === 'DELETE' && /\\/widget\\/bot(\\?|$)/.test(url)) {
          window.__holdDelete = false;
          return real.apply(this, arguments).then((res) => res.clone().text().then((body) => new Promise((resolve) => {
            window.__releaseDelete = () => resolve(new Response(body, { status: res.status, headers: res.headers }));
          })));
        }
        return real.apply(this, arguments);
      };
      return true;
    })()""")
    self.more(c, mid)
    self.menu_pick(c, 'Widget Bot…')
    c.wait_for("!!document.querySelector('dialog.lw-dlg[open] .lw-bot-facts')", timeout=8)
    self.click(c, 'dialog.lw-dlg[open] .lw-bot-revoke')
    # Focus must leave the disabled Revoke button and land on Close inside the open dialog.
    self.assertEqual(c.eval("document.activeElement && document.activeElement.textContent"), 'Close')
    self.assertTrue(c.eval("document.querySelector('dialog.lw-dlg[open]').contains(document.activeElement)"))
    c.wait_for('!!window.__releaseDelete', timeout=8)
    # Issue Beta while Alpha's DELETE response is still held.
    self.issue(agent, mid, label='Beta', delivery_mode='bot_fallback')
    self.wait_badge(c, mid, 'Beta')
    c.wait_for("document.querySelector('dialog.lw-dlg[open] .lw-bot-facts')?.textContent.includes('Beta (bot)')", timeout=10)
    # Release delayed DELETE 200: Beta must stay active on both badge and dialog.
    c.eval('window.__releaseDelete(); window.__releaseDelete = null; true')
    time.sleep(0.5)
    self.wait_badge(c, mid, 'Beta')
    self.assertEqual(self.dialog_facts(c)['facts']['Bot'], 'Beta (bot)')
    self.assertEqual(self.dialog_facts(c)['revoke'], 'enabled')
    c.send('Input.dispatchKeyEvent', {'type': 'keyDown', 'key': 'Escape', 'code': 'Escape', 'windowsVirtualKeyCode': 27})
    c.wait_for("!document.querySelector('dialog.lw-dlg[open]')", timeout=5)
    # 2) In Full View, Escape while Widget Bot… dialog is open closes only the dialog (even if focus is on body).
    k = json.dumps(self.card(mid))
    self.click(c, self.card(mid) + ' .lw-tool[aria-label="Open full view"]')
    c.wait_for(f"document.querySelector({k}).matches('.is-expanded')", timeout=5)
    self.more(c, mid)
    self.menu_pick(c, 'Widget Bot…')
    c.wait_for("!!document.querySelector('dialog.lw-dlg[open] .lw-bot-facts')", timeout=8)
    c.eval("document.body.focus(); true")
    c.send('Input.dispatchKeyEvent', {'type': 'keyDown', 'key': 'Escape', 'code': 'Escape', 'windowsVirtualKeyCode': 27})
    c.wait_for("!document.querySelector('dialog.lw-dlg[open]')", timeout=5)
    self.assertTrue(c.eval(f"document.querySelector({k}).matches('.is-expanded')"))
    # 3) Simulated 403 not_controller on DELETE closes dialog and restores focus to More (no stale facts).
    c.eval("""(() => {
      const real = window.fetch;
      window.fetch = function (input, init) {
        const url = String(typeof input === 'string' ? input : input.url), m = (init && init.method) || 'GET';
        if (m === 'DELETE' && /\\/widget\\/bot(\\?|$)/.test(url)) {
          return Promise.resolve(new Response(JSON.stringify({ error: 'not_controller', message: 'Forbidden' }),
            { status: 403, headers: { 'Content-Type': 'application/json' } }));
        }
        return real.apply(this, arguments);
      };
      return true;
    })()""")
    self.more(c, mid)
    self.menu_pick(c, 'Widget Bot…')
    c.wait_for("!!document.querySelector('dialog.lw-dlg[open] .lw-bot-facts')", timeout=8)
    self.click(c, 'dialog.lw-dlg[open] .lw-bot-revoke')
    c.wait_for("!document.querySelector('dialog.lw-dlg[open]')", timeout=8)
    self.assertEqual(c.eval("document.activeElement && document.activeElement.getAttribute('aria-label')"), 'More')
    self.assertTrue(c.eval(f"document.querySelector({k}).matches('.is-expanded')"))
    self.clean(c, allow=('403',))

  # --- (i) R3b: 300x200 Float header fit (.lw-bot, unified pin) and .lw-strip wrap (quiet + private) ----------------

  def test_float_300x200_header_and_quiet_private_strip_layout(self):
    owner_id = self.home.app.db.one("SELECT id FROM principals WHERE kind='owner'")[0]
    mid, _ctrl, agent = self.widget('Long widget title for float and strip layout check',
                                    quiet_actions=True, private_states={str(owner_id): {'note': 'secret'}})
    _issued, bot = self.issue(agent, mid, label='VeryLongBotName')
    c = self.page(1440, 900)
    self.open_conv(c, self.conv)
    self.ready(c, mid)
    self.wait_badge(c, mid, 'VeryLongBotName')
    self.more(c, mid)
    c.eval("[...document.querySelectorAll('.lw-menu button')].find((b) => b.textContent.trim() === 'Pin message').click(); true")
    k = json.dumps(self.card(mid))
    c.wait_for("!!document.querySelector('#pinned-bar:not([hidden])')", timeout=8)
    c.eval(f"localStorage.setItem('lyra.widgets.floatRect.v1:local:{mid}', JSON.stringify({{ x: 400, y: 120, w: 300, h: 200 }})); true")
    c.eval(f"document.querySelector({k}).scrollIntoView({{block: 'center'}}); true")
    self.click(c, self.card(mid) + ' .lw-tool[aria-label="Float widget"]')
    c.wait_for(f"document.querySelector({k}).matches('.is-floating')", timeout=5)
    c.wait_for(f"document.querySelector({k} + ' .lw-body').offsetHeight === parseInt(document.querySelector({k} + ' .lw-body').style.height, 10)", timeout=3)
    measure = f"""(() => {{
      const card = document.querySelector({k}), h = card.querySelector('.lw-head'), s = card.querySelector('.lw-strip');
      const b = card.querySelector('.lw-bot'), route = card.querySelector('.lw-route');
      const hr = h.getBoundingClientRect(), br = b.getBoundingClientRect();
      const tools = [...card.querySelectorAll('.lw-tools .lw-tool')].filter((t) => !t.hidden && t.getClientRects().length);
      return {{
        headOverflowX: Math.max(0, Math.round(h.scrollWidth - h.clientWidth)),
        botInHead: br.right <= hr.right + 0.5 && br.left >= hr.left - 0.5,
        noLegacyPinnedChip: !card.querySelector('.lw-pinned'),
        toolsInHead: tools.every((t) => t.getBoundingClientRect().right <= hr.right + 0.5),
        hasDock: tools.some((t) => t.getAttribute('aria-label') === 'Dock widget'),
        stripOverflowX: Math.max(0, Math.round(s.scrollWidth - s.clientWidth)),
        cardOverflowY: Math.max(0, Math.round(card.scrollHeight - card.clientHeight)),
        routeWidth: route ? Math.round(route.getBoundingClientRect().width) : 0,
        stripText: s.textContent,
      }};
    }})()"""
    m = c.eval(measure)
    self.assertEqual(m['headOverflowX'], 0, m)
    self.assertTrue(m['botInHead'] and m['noLegacyPinnedChip'] and m['toolsInHead'] and m['hasDock'], m)
    self.assertEqual(m['stripOverflowX'], 0, m)
    self.assertEqual(m['cardOverflowY'], 0, m)
    self.assertGreaterEqual(m['routeWidth'], 100, m)
    self.assertIn('Private to you', m['stripText'])
    self.assertIn('0 responses', m['stripText'])
    # Advance quiet count over SSE and confirm strip reflows without overflowing card height.
    rev0 = self.rev(mid)
    members = {m['id'] if isinstance(m, dict) else m
               for m in (self.owner.call('GET', f"/api/v1/projects/{self.project['id']}").get('project', {}).get('members') or [])}
    other = next(a for a in self.agents if a['id'] != _ctrl['id'] and a['id'] in members)
    self.home.agents[other['handle']].call('POST', f'/api/v1/messages/{mid}/widget/actions', {
      'expected_rev': rev0, 'action': 'vote', 'payload': {'choice': 'A'}, 'client_action_id': 'layout-q1'})
    bot.call('PATCH', f'/api/v1/messages/{mid}/widget', {'expected_rev': rev0, 'public': {'n': 1}})
    c.wait_for(f"document.querySelector({k})?.querySelector('.lw-strip')?.textContent.includes('1 response')", timeout=10)
    c.wait_for(f"document.querySelector({k} + ' .lw-body').offsetHeight === parseInt(document.querySelector({k} + ' .lw-body').style.height, 10)", timeout=3)
    m2 = c.eval(measure)
    self.assertEqual(m2['cardOverflowY'], 0, m2)
    self.assertEqual(m2['stripOverflowX'], 0, m2)
    self.clean(c)
    c.close()
    # Phone 390x844 inline view: Private to you + Actions go to + quiet count wrap cleanly without crushing.
    p = self.page(390, 844)
    self.open_conv(p, self.conv)
    self.ready(p, mid)
    self.wait_badge(p, mid, 'VeryLongBotName')
    pm = p.eval(f"""(() => {{
      const card = document.querySelector({k}), s = card.querySelector('.lw-strip'), route = card.querySelector('.lw-route');
      return {{
        stripOverflowX: Math.max(0, Math.round(s.scrollWidth - s.clientWidth)),
        cardFits: card.scrollWidth <= card.clientWidth + 1,
        page: document.documentElement.scrollWidth <= innerWidth + 1,
        routeWidth: route ? Math.round(route.getBoundingClientRect().width) : 0,
        stripText: s.textContent,
      }};
    }})()""")
    self.assertEqual(pm['stripOverflowX'], 0, pm)
    self.assertTrue(pm['cardFits'] and pm['page'], pm)
    self.assertGreaterEqual(pm['routeWidth'], 100, pm)
    self.assertIn('Private to you', pm['stripText'])
    self.assertIn('Actions go to', pm['stripText'])
    self.assertIn('1 response', pm['stripText'])
    self.clean(p)

  # --- (j) R4: cold mount + refresh first ordinary public PATCH needs 0 GET /widget/bot and 0 GET /widget ------------

  def test_cold_mount_and_refresh_first_public_patch_zero_bot_reads(self):
    mid, _ctrl, agent = self.widget('Cold patch R4')
    _issued, bot = self.issue(agent, mid, label='RefBot', delivery_mode='bot_strict')
    c = self.page()
    self.open_conv(c, self.conv)
    self.ready(c, mid)
    self.wait_badge(c, mid, 'RefBot')
    self.more(c, mid)
    self.menu_pick(c, 'Widget Bot…')
    c.wait_for("!!document.querySelector('dialog.lw-dlg[open] .lw-bot-facts')", timeout=8)
    f = self.dialog_facts(c)
    self.assertEqual((f['facts']['Bot'], f['facts']['Delivery'], f['revoke']), ('RefBot (bot)', 'Strict', 'enabled'))
    # Install counters BEFORE the first ordinary public PATCH (no reissue beforehand).
    c.eval("""(() => {
      window.__gets = 0; window.__getsDone = 0; window.__botGets = 0;
      const real = window.fetch;
      window.fetch = function (input, init) {
        const url = String(typeof input === 'string' ? input : input.url), m = (init && init.method) || 'GET';
        if (m === 'GET' && /\\/api\\/v1\\/messages\\/\\d+\\/widget(\\?|$)/.test(url)) {
          window.__gets += 1;
          return real.apply(this, arguments).then((res) => { window.__getsDone += 1; return res; });
        }
        if (m === 'GET' && /\\/api\\/v1\\/messages\\/\\d+\\/widget\\/bot(\\?|$)/.test(url)) window.__botGets += 1;
        return real.apply(this, arguments);
      };
      return true;
    })()""")
    rev0 = self.rev(mid)
    bot.call('PATCH', f'/api/v1/messages/{mid}/widget', {'expected_rev': rev0, 'public': {'n': 1}})
    deadline = time.time() + 8
    while time.time() < deadline and self.frame_eval(c, 'Bot368', 'LyraWidget.state.public.n') != 1:
      time.sleep(0.2)
    self.assertEqual(self.frame_eval(c, 'Bot368', 'LyraWidget.state.public.n'), 1)
    time.sleep(0.5)
    self.assertEqual((c.eval('window.__gets'), c.eval('window.__botGets')), (0, 0))
    # Force a real refresh(W) that re-reads full admin st.bot via GET /widget, then verify next PATCH still triggers 0 reads.
    self.owner.call('PUT', f'/api/v1/messages/{mid}/widget/collaborators', {'everyone': True})
    c.wait_for('window.__getsDone >= 1', timeout=8)
    time.sleep(0.4)
    self.assertEqual(c.eval('window.__botGets'), 0)
    c.eval('window.__gets = 0; window.__getsDone = 0; window.__botGets = 0; true')
    bot.call('PATCH', f'/api/v1/messages/{mid}/widget', {'expected_rev': rev0 + 1, 'public': {'n': 2}})
    deadline = time.time() + 8
    while time.time() < deadline and self.frame_eval(c, 'Bot368', 'LyraWidget.state.public.n') != 2:
      time.sleep(0.2)
    self.assertEqual(self.frame_eval(c, 'Bot368', 'LyraWidget.state.public.n'), 2)
    time.sleep(0.5)
    self.assertEqual((c.eval('window.__gets'), c.eval('window.__botGets')), (0, 0))
    self.clean(c)

  # --- (k) R4: read-first reconnect reconciles Widget Bot dialog and disables stale Revoke ---------------------------

  def test_read_first_reconnect_reconciles_bot_dialog_and_disables_stale_revoke(self):
    mid, _ctrl, agent = self.widget('Reconnect R4')
    self.issue(agent, mid, label='Alpha', delivery_mode='bot_strict')
    c = Chrome().open_page(1440, 900, mobile=False)
    self.addCleanup(c.close)
    c.send('Emulation.setEmulatedMedia', {'features': [{'name': 'prefers-color-scheme', 'value': 'light'}]})
    c.send('Page.addScriptToEvaluateOnNewDocument', {'source': """(() => {
      window.__holdWidgetSse = false;
      window.__heldWidgetSse = [];
      window.__flushWidgetSse = () => {
        const items = window.__heldWidgetSse.splice(0);
        for (const it of items) it.fn.call(it.ctx, it.ev);
        return items.length;
      };
      const orig = EventSource.prototype.addEventListener;
      EventSource.prototype.addEventListener = function (type, fn, opts) {
        if (type === 'widget' && typeof fn === 'function') {
          const wrapped = function (ev) {
            if (window.__holdWidgetSse) {
              window.__heldWidgetSse.push({ ctx: this, fn, ev });
              return;
            }
            return fn.call(this, ev);
          };
          return orig.call(this, type, wrapped, opts);
        }
        return orig.call(this, type, fn, opts);
      };
    })()"""})
    board.qa_shots._start(c, self.proxy.base)
    self.open_conv(c, self.conv)
    self.ready(c, mid)
    self.wait_badge(c, mid, 'Alpha')
    self.more(c, mid)
    self.menu_pick(c, 'Widget Bot…')
    c.wait_for("!!document.querySelector('dialog.lw-dlg[open] .lw-bot-facts')", timeout=8)
    f0 = self.dialog_facts(c)
    self.assertEqual((f0['facts']['Bot'], f0['facts']['Delivery'], f0['facts']['Status'], f0['revoke']),
                     ('Alpha (bot)', 'Strict', 'Active', 'enabled'))
    # Fetch interceptor: track completed GET /widget reads, hold GET /widget/bot, and optionally fail GET /widget/bot.
    c.eval("""(() => {
      window.__stateGetCount = 0;
      window.__holdBotGet = false;
      window.__heldBotGets = [];
      window.__failBotGet = false;
      window.__botGetFailures = 0;
      window.__flushBotGets = () => {
        const items = window.__heldBotGets.splice(0);
        for (const fn of items) fn();
        return items.length;
      };
      const real = window.fetch;
      window.fetch = function (input, init) {
        const url = String(typeof input === 'string' ? input : input.url), m = (init && init.method) || 'GET';
        if (m === 'GET' && /\\/api\\/v1\\/messages\\/\\d+\\/widget(\\?|$)/.test(url)) {
          return real.apply(this, arguments).then((res) => { window.__stateGetCount += 1; return res; });
        }
        if (m === 'GET' && /\\/api\\/v1\\/messages\\/\\d+\\/widget\\/bot(\\?|$)/.test(url)) {
          if (window.__failBotGet) {
            window.__botGetFailures += 1;
            return Promise.resolve(new Response(JSON.stringify({ error: 'temp_down', message: 'Temporary error' }),
              { status: 500, headers: { 'Content-Type': 'application/json' } }));
          }
          if (window.__holdBotGet) {
            return real.apply(this, arguments).then((res) => res.clone().text().then((body) => {
              const finish = () => new Response(body, { status: res.status, headers: res.headers });
              if (!window.__holdBotGet) return finish();
              return new Promise((resolve) => { window.__heldBotGets.push(() => resolve(finish())); });
            }));
          }
        }
        return real.apply(this, arguments);
      };
      return true;
    })()""")
    # Transition 1: Alpha Strict -> same-label Alpha Fallback (GET /widget finishes before held lifecycle SSE).
    c.eval("document.querySelector('dialog.lw-dlg[open] .lw-bot-revoke').focus(); true")
    c.eval("dropConnection(S.es); clearTimeout(S.conn.timer); clearInterval(S.conn.tick); true")
    agent.call('DELETE', f'/api/v1/messages/{mid}/widget/bot')
    issued_fb, _bot_fb = self.issue(agent, mid, label='Alpha', delivery_mode='bot_fallback')
    c.eval("window.__holdWidgetSse = true; window.__heldWidgetSse = []; window.__holdBotGet = true; window.__heldBotGets = []; window.__stateGetCount = 0; connectEvents(); true")
    c.wait_for("window.__stateGetCount >= 1 && window.__heldBotGets.length >= 1 && window.__heldWidgetSse.some((e) => JSON.parse(e.ev.data).bot_lifecycle === true)", timeout=10)
    self.assertEqual(self.dialog_facts(c)['revoke'], 'disabled')
    self.assertEqual(c.eval("document.activeElement && document.activeElement.textContent"), 'Close')
    self.assertTrue(c.eval("document.querySelector('dialog.lw-dlg[open]').contains(document.activeElement)"))
    # Replay lifecycle SSE AFTER GET /widget completed while GET /widget/bot is still held.
    c.eval("window.__flushWidgetSse(); window.__holdWidgetSse = false; true")
    self.assertEqual(self.dialog_facts(c)['revoke'], 'disabled')
    c.eval("window.__holdBotGet = false; window.__flushBotGets(); true")
    c.wait_for(f"document.querySelector('dialog.lw-dlg[open] .lw-bot-facts')?.textContent.includes({json.dumps(issued_fb['bot']['token_prefix'])})", timeout=10)
    f1 = self.dialog_facts(c)
    self.assertEqual((f1['facts']['Bot'], f1['facts']['Delivery'], f1['facts']['Status'], f1['revoke']),
                     ('Alpha (bot)', 'Fallback', 'Active', 'enabled'))
    # Transition 2: Alpha Fallback -> Beta Strict, with transient 500 keeping Revoke disabled until duplicate-seq SSE triggers retry.
    c.eval("dropConnection(S.es); clearTimeout(S.conn.timer); clearInterval(S.conn.tick); true")
    agent.call('DELETE', f'/api/v1/messages/{mid}/widget/bot')
    issued_beta, _bot_beta = self.issue(agent, mid, label='Beta', delivery_mode='bot_strict')
    c.eval("window.__holdWidgetSse = true; window.__heldWidgetSse = []; window.__failBotGet = true; window.__botGetFailures = 0; window.__stateGetCount = 0; connectEvents(); true")
    c.wait_for("window.__stateGetCount >= 1 && window.__botGetFailures >= 1 && window.__heldWidgetSse.some((e) => JSON.parse(e.ev.data).bot_lifecycle === true) && !document.querySelector('dialog.lw-dlg[open] .lw-dlg-err').hidden", timeout=10)
    self.wait_badge(c, mid, 'Beta')
    self.assertEqual(self.dialog_facts(c)['revoke'], 'disabled')
    # Clear transient failure and replay the already-adopted lifecycle SSE seq: onEvent must reload via loadedSeq() check.
    c.eval("window.__failBotGet = false; window.__holdBotGet = true; window.__heldBotGets = []; window.__flushWidgetSse(); window.__holdWidgetSse = false; true")
    c.wait_for("window.__heldBotGets.length >= 1", timeout=10)
    self.assertEqual(self.dialog_facts(c)['revoke'], 'disabled')
    c.eval("window.__holdBotGet = false; window.__flushBotGets(); true")
    c.wait_for(f"document.querySelector('dialog.lw-dlg[open] .lw-bot-facts')?.textContent.includes({json.dumps(issued_beta['bot']['token_prefix'])})", timeout=10)
    f2 = self.dialog_facts(c)
    self.assertEqual((f2['facts']['Bot'], f2['facts']['Delivery'], f2['facts']['Status'], f2['revoke']),
                     ('Beta (bot)', 'Strict', 'Active', 'enabled'))
    self.assertTrue(c.eval("document.querySelector('dialog.lw-dlg[open] .lw-dlg-err').hidden"))
    # Transition 3: Beta Strict -> revoked (read-first GET /widget clears badge before held lifecycle SSE).
    c.eval("dropConnection(S.es); clearTimeout(S.conn.timer); clearInterval(S.conn.tick); true")
    agent.call('DELETE', f'/api/v1/messages/{mid}/widget/bot')
    c.eval("window.__holdWidgetSse = true; window.__heldWidgetSse = []; window.__holdBotGet = true; window.__heldBotGets = []; window.__stateGetCount = 0; connectEvents(); true")
    c.wait_for("window.__stateGetCount >= 1 && window.__heldBotGets.length >= 1 && window.__heldWidgetSse.some((e) => JSON.parse(e.ev.data).bot_lifecycle === true)", timeout=10)
    self.wait_badge(c, mid, None)
    self.assertEqual(self.dialog_facts(c)['revoke'], 'disabled')
    c.eval("window.__flushWidgetSse(); window.__holdWidgetSse = false; window.__holdBotGet = false; window.__flushBotGets(); true")
    c.wait_for("!!document.querySelector('dialog.lw-dlg[open] .lw-bot-none')", timeout=10)
    f3 = self.dialog_facts(c)
    self.assertTrue(f3['none'])
    self.assertEqual(f3['revoke'], 'hidden')
    self.clean(c, allow=('500',))

  # --- (l) R5: overlapping held GET /widget/bot ignores public-only ticks on cold open and reconnect -----------------

  def test_held_bot_read_ignores_public_ticks_on_cold_open_and_reconnect(self):
    mid, _ctrl, agent = self.widget('Held read R5')
    _issued, bot = self.issue(agent, mid, label='RefBot', delivery_mode='bot_strict')
    c = self.page()
    self.open_conv(c, self.conv)
    self.ready(c, mid)
    self.wait_badge(c, mid, 'RefBot')
    rev0 = self.rev(mid)
    c.eval("""(() => {
      window.__gets = 0; window.__getsDone = 0; window.__botGets = 0;
      window.__holdBotGet = false; window.__heldBotGets = [];
      window.__flushBotGets = () => {
        const items = window.__heldBotGets.splice(0);
        for (const fn of items) fn();
        return items.length;
      };
      const real = window.fetch;
      window.fetch = function (input, init) {
        const url = String(typeof input === 'string' ? input : input.url), m = (init && init.method) || 'GET';
        if (m === 'GET' && /\\/api\\/v1\\/messages\\/\\d+\\/widget(\\?|$)/.test(url)) {
          window.__gets += 1;
          return real.apply(this, arguments).then((res) => { window.__getsDone += 1; return res; });
        }
        if (m === 'GET' && /\\/api\\/v1\\/messages\\/\\d+\\/widget\\/bot(\\?|$)/.test(url)) {
          window.__botGets += 1;
          if (window.__holdBotGet) {
            return real.apply(this, arguments).then((res) => res.clone().text().then((body) => {
              const finish = () => new Response(body, { status: res.status, headers: res.headers });
              if (!window.__holdBotGet) return finish();
              return new Promise((resolve) => { window.__heldBotGets.push(() => resolve(finish())); });
            }));
          }
        }
        return real.apply(this, arguments);
      };
      return true;
    })()""")
    # Part 1: Cold-open with held GET /widget/bot + 3 ordinary public PATCH ticks.
    c.eval("window.__holdBotGet = true; window.__heldBotGets = []; window.__botGets = 0; window.__gets = 0; window.__getsDone = 0; true")
    self.more(c, mid)
    self.menu_pick(c, 'Widget Bot…')
    c.wait_for("window.__heldBotGets.length === 1", timeout=8)
    for i, n in enumerate((1, 2, 3)):
      bot.call('PATCH', f'/api/v1/messages/{mid}/widget', {'expected_rev': rev0 + i, 'public': {'n': n}})
    deadline = time.time() + 8
    while time.time() < deadline and self.frame_eval(c, 'Bot368', 'LyraWidget.state.public.n') != 3:
      time.sleep(0.2)
    self.assertEqual(self.frame_eval(c, 'Bot368', 'LyraWidget.state.public.n'), 3)
    c.eval("window.__holdBotGet = false; window.__flushBotGets(); true")
    c.wait_for("!!document.querySelector('dialog.lw-dlg[open] .lw-bot-facts')", timeout=8)
    f1 = self.dialog_facts(c)
    self.assertEqual((f1['facts']['Bot'], f1['facts']['Delivery'], f1['revoke']), ('RefBot (bot)', 'Strict', 'enabled'))
    time.sleep(0.5)
    self.assertEqual((c.eval('window.__botGets'), c.eval('window.__gets')), (1, 0))
    # Part 2: Reconnect with held GET /widget/bot + reconnect GET /widget finishing with public-only rev advance + 3 public ticks.
    c.eval("dropConnection(S.es); clearTimeout(S.conn.timer); clearInterval(S.conn.tick); true")
    bot.call('PATCH', f'/api/v1/messages/{mid}/widget', {'expected_rev': rev0 + 3, 'public': {'n': 11}})
    c.eval("window.__holdBotGet = true; window.__heldBotGets = []; window.__botGets = 0; window.__gets = 0; window.__getsDone = 0; connectEvents(); true")
    c.wait_for("window.__heldBotGets.length === 1 && window.__getsDone >= 1 && S.resync.pending === false", timeout=10)
    deadline = time.time() + 8
    while time.time() < deadline and self.frame_eval(c, 'Bot368', 'LyraWidget.state.public.n') != 11:
      time.sleep(0.2)
    self.assertEqual(self.frame_eval(c, 'Bot368', 'LyraWidget.state.public.n'), 11)
    self.assertEqual(self.dialog_facts(c)['revoke'], 'disabled')
    self.assertEqual(c.eval('window.__botGets'), 1)
    c.eval("window.__gets = 0; true")
    # Reset the per-widget burst limiter (5 writes, 1/s) so Part 2 delivers 3 back-to-back public ticks deterministically.
    with self.home.app._widget_bot_lock:
      self.home.app._widget_bot_write_buckets.pop(mid, None)
    for i, n in enumerate((12, 13, 14)):
      bot.call('PATCH', f'/api/v1/messages/{mid}/widget', {'expected_rev': rev0 + 4 + i, 'public': {'n': n}})
    deadline = time.time() + 8
    while time.time() < deadline and self.frame_eval(c, 'Bot368', 'LyraWidget.state.public.n') != 14:
      time.sleep(0.2)
    self.assertEqual(self.frame_eval(c, 'Bot368', 'LyraWidget.state.public.n'), 14)
    c.eval("window.__holdBotGet = false; window.__flushBotGets(); true")
    c.wait_for("document.querySelector('dialog.lw-dlg[open] .lw-bot-revoke')?.disabled === false", timeout=8)
    time.sleep(0.5)
    self.assertEqual((c.eval('window.__botGets'), c.eval('window.__gets')), (1, 0))
    # Part 3: Genuine lifecycle change during held GET /widget/bot still triggers a fresh reload.
    c.send('Input.dispatchKeyEvent', {'type': 'keyDown', 'key': 'Escape', 'code': 'Escape', 'windowsVirtualKeyCode': 27})
    c.wait_for("!document.querySelector('dialog.lw-dlg[open]')", timeout=5)
    c.eval("window.__holdBotGet = true; window.__heldBotGets = []; window.__botGets = 0; true")
    self.more(c, mid)
    self.menu_pick(c, 'Widget Bot…')
    c.wait_for("window.__heldBotGets.length === 1", timeout=8)
    agent.call('DELETE', f'/api/v1/messages/{mid}/widget/bot')
    issued_beta, _bot_beta = self.issue(agent, mid, label='Beta', delivery_mode='bot_fallback')
    c.wait_for("window.__heldBotGets.length >= 2", timeout=10)
    c.eval("window.__holdBotGet = false; window.__flushBotGets(); true")
    c.wait_for(f"document.querySelector('dialog.lw-dlg[open] .lw-bot-facts')?.textContent.includes({json.dumps(issued_beta['bot']['token_prefix'])})", timeout=10)
    f3 = self.dialog_facts(c)
    self.assertEqual((f3['facts']['Bot'], f3['facts']['Delivery'], f3['revoke']), ('Beta (bot)', 'Fallback', 'enabled'))
    self.assertGreaterEqual(c.eval('window.__botGets'), 2)
    self.clean(c)


if __name__ == '__main__':
  unittest.main()
