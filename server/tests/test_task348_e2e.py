"""Task #348: the desktop roster row keeps its hover highlight through live ticks and across its sub-controls.

Chrome against the real server through the QA proxy. The pointer rests on an agent row while renderAgents()
runs with changed presence data (context, last check-in, current work), as SSE ticks do."""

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

import test_board_e2e as board
from cdp import Chrome

ROW = "document.querySelector('.agent[data-agent-id=\"{id}\"]')"
STATE = """(() => {{
  const row = {row}, main = row && row.querySelector(':scope > .agent-row > .agent-main');
  return {{same: main === window.__qaMain, hover: !!main && main.matches(':hover'),
          rowHover: !!row && row.querySelector(':scope > .agent-row').matches(':hover'),
          bg: main ? getComputedStyle(main).backgroundColor : null, tip: main ? main.dataset.tip : null}};
}})()"""


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task348RosterHover(unittest.TestCase):

  def setUp(self):
    home = self.home = board.SeededBoard()
    self.addCleanup(home.close)
    home.seed()
    proxy = board.QAProxy(home)
    self.addCleanup(proxy.close)
    c = self.c = Chrome().open_page(1440, 900)
    self.addCleanup(c.close)
    c.navigate(proxy.base + '/')
    c.wait_for("typeof S !== 'undefined' && !!S.board && document.querySelectorAll('#roster .agent .agent-main').length >= 3",
               timeout=15)
    # An admitted agent with a visible row; the pointer rests on its right edge (the button, not the face text).
    self.aid = c.eval("(() => { const r = [...document.querySelectorAll('#roster .agent[data-reorder-key]')]"
                      ".find((el) => el.getBoundingClientRect().height > 0); return r && Number(r.dataset.agentId); })()")
    self.assertTrue(self.aid)
    self.row = ROW.format(id=self.aid)
    c.eval(f"{self.row}.scrollIntoView({{block: 'center'}}); true")
    self.hover_bg = None

  def move(self, x, y):
    self.c.send('Input.dispatchMouseEvent', {'type': 'mouseMoved', 'x': x, 'y': y})
    self.c.eval("new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(() => r(1))))")
    time.sleep(.3)                          # past the .12s background transition: measure the settled highlight

  def point(self, selector, right=False):
    r = self.c.eval(f"(() => {{ const e = {self.row}.querySelector({json.dumps(selector)}); if (!e) return null;"
                    " const b = e.getBoundingClientRect(); return [b.left, b.top, b.width, b.height]; })()")
    self.assertIsNotNone(r, selector)
    x, y, w, hgt = r
    return (x + w - 12 if right else x + w / 2), y + hgt / 2

  def state(self):
    return self.c.eval(STATE.format(row=self.row))

  def tick(self, n):
    """One live update: the agent's context, check-in time and work change, then the roster re-renders."""
    self.c.eval(f"""(() => {{
      const a = S.board.agents.find((x) => x.id === {self.aid});
      a.presence = Object.assign({{}}, a.presence, {{last_checkin_at: Date.now() / 1000 - {n} * 7,
        status: Object.assign({{}}, (a.presence || {{}}).status, {{context_pct: 10 + {n} * 3}})}});
      a.current_work = {{kind: 'project', conversation_id: 1, project: {{name: 'Tick ' + {n}}}}};
      renderAgents();
    }})()""")
    self.c.eval("new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(() => r(1))))")

  def test_live_ticks_keep_the_hovered_row_button_and_its_highlight(self):
    c = self.c
    self.tick(0)
    self.move(*self.point(':scope > .agent-row > .agent-main', right=True))
    c.eval(f"window.__qaMain = {self.row}.querySelector(':scope > .agent-row > .agent-main'); true")
    first = self.state()
    self.assertTrue(first['hover'], first)
    hover_bg = first['bg']
    self.assertNotIn(hover_bg, ('rgba(0, 0, 0, 0)', 'transparent'))
    for n in range(1, 11):
      self.tick(n)
      st = self.state()
      self.assertTrue(st['same'], f'tick {n}: the row button under the pointer was replaced')
      self.assertTrue(st['hover'], f'tick {n}: hover dropped')
      self.assertEqual(st['bg'], hover_bg, f'tick {n}: highlight changed')
      self.assertIn(f'ctx {10 + n * 3}%', st['tip'])             # the kept button's tip is current
    # The kept button's handlers read the current datum: the work label opens tick 10's work.
    self.assertEqual(c.eval(f"{self.row}.querySelector('.agent-work').textContent"), 'in Tick 10 chat')

  def test_grip_and_work_label_keep_the_row_highlight(self):
    c = self.c
    self.tick(1)
    self.move(*self.point(':scope > .agent-row > .agent-main', right=True))
    hover_bg = self.state()['bg']
    self.assertNotIn(hover_bg, ('rgba(0, 0, 0, 0)', 'transparent'))
    for sel in ('.roster-grip', '.agent-work'):
      self.move(*self.point(sel))
      st = self.state()
      self.assertTrue(st['rowHover'], sel)
      self.assertEqual(st['bg'], hover_bg, f'{sel}: the row highlight dropped')
      self.tick(2)
      self.assertEqual(self.state()['bg'], hover_bg, f'{sel}: highlight dropped on a tick')
    self.assertEqual(c.console_problems(), [])


  # --- CR #2887: kept drawer actions and the avatar fallback -----------------------------------------------

  def patch_agent(self, js):
    """Mutate this agent's board entry (js runs with `a` bound) and re-render the roster."""
    self.c.eval(f"(() => {{ const a = S.board.agents.find((x) => x.id === {self.aid}); {js}; renderAgents(); }})()")

  def test_kept_drawer_actions_use_the_current_targets(self):
    c = self.c
    self.patch_agent("a.presence = Object.assign({}, a.presence, {capabilities: Object.assign({}, (a.presence || {}).capabilities, {compact: true})});"
                     " a.compact = {status: 'queued', request_id: 'req-A'};"
                     " a.current_work = {kind: 'project', conversation_id: 501, project: {name: 'Same label'}};"
                     " if (!S.view.expandedAgentIds.includes(a.id)) S.view.expandedAgentIds.push(a.id)")
    drawer = f"{self.row}.querySelector('.agent-details')"
    c.wait_for(f"!!{drawer}?.querySelector('[data-act=\"compact-cancel\"]') && !!{drawer}?.querySelector('.work-link')", timeout=5)
    c.eval(f"window.__qaDrawer = {drawer}; true")
    # Same markup, new targets: the drawer is kept, so its handlers must read them at click time.
    self.patch_agent("a.compact = {status: 'queued', request_id: 'req-B'};"
                     " a.current_work = {kind: 'project', conversation_id: 502, project: {name: 'Same label'}}")
    self.assertTrue(c.eval(f"{drawer} === window.__qaDrawer"), 'the drawer markup did not change, so it is kept')
    got = c.eval(f"""(() => {{
      const realCompact = changeCompact, realWork = goToWork, got = {{}};
      changeCompact = (a, id) => {{ got.cancel = id; }};
      goToWork = (w) => {{ got.work = w && w.conversation_id; }};
      try {{
        {drawer}.querySelector('[data-act="compact-cancel"]').click();
        {drawer}.querySelector('.work-link').click();
      }} finally {{ changeCompact = realCompact; goToWork = realWork; }}
      return got;
    }})()""")
    self.assertEqual(got, {'cancel': 'req-B', 'work': 502})

  def test_missing_avatar_image_falls_back_to_initials(self):
    c = self.c
    av = f"{self.row}.querySelector('.agent-face .avatar')"
    self.assertFalse(c.eval(f"{av}.classList.contains('has-image')"))
    self.patch_agent("a.avatar = Object.assign({}, a.avatar, {image: '/api/v1/avatars/missing-348.png'})")
    # The image 404s: the live wrapper drops has-image and shows its initials again.
    c.wait_for(f"!{av}.querySelector('img') && !{av}.classList.contains('has-image')", timeout=8)
    self.assertTrue(c.eval(f"{av}.querySelector('.avatar-text').getBoundingClientRect().width > 0"))

  def test_live_agent_data_follows_the_whole_board(self):
    c = self.c
    self.assertTrue(c.eval(f"liveAgents.has({self.aid})"))
    # A hidden entry is still refreshed, and an agent that left the board is dropped.
    got = c.eval(f"""(() => {{
      const ghost = liveAgents.get({self.aid});
      S.board.agents = S.board.agents.map((x) => x.id === {self.aid} ? Object.assign({{}}, x, {{display_name: 'Renamed 348'}}) : x);
      renderAgents();
      const refreshed = ghost.display_name;
      S.board.agents = S.board.agents.filter((x) => x.id !== {self.aid});
      renderAgents();
      return {{refreshed, kept: liveAgents.has({self.aid})}};
    }})()""")
    self.assertEqual(got, {'refreshed': 'Renamed 348', 'kept': False})

  def test_drag_deferred_repaint_never_acts_on_ended_work_or_requests(self):
    c = self.c
    self.patch_agent("a.presence = Object.assign({}, a.presence, {capabilities: Object.assign({}, (a.presence || {}).capabilities, {compact: true})});"
                     " a.compact = {status: 'queued', request_id: 'req-A'};"
                     " a.current_work = {kind: 'project', conversation_id: 501, project: {name: 'Drag work'}};"
                     " if (!S.view.expandedAgentIds.includes(a.id)) S.view.expandedAgentIds.push(a.id)")
    c.wait_for(f"!!{self.row}.querySelector('.agent-work') && !!{self.row}.querySelector('.agent-details .work-link')"
               f" && !!{self.row}.querySelector('[data-act=\"compact-cancel\"]')", timeout=5)
    got = c.eval(f"""(() => {{
      const row = {self.row}, realCompact = changeCompact, realOpen = openGroupChat, realJump = jumpToMessage, calls = [];
      S.rosterDrag = Object.assign({{}}, S.rosterDrag, {{active: true}});     // a reorder drag defers the repaint
      const a = S.board.agents.find((x) => x.id === {self.aid});
      a.current_work = null; a.compact = null;
      renderAgents();                                                       // data refreshed, DOM not repainted
      const pending = S.rosterRenderPending;
      changeCompact = (x, id) => {{ calls.push(id); }};
      openGroupChat = (cid) => {{ calls.push('open ' + cid); }};
      jumpToMessage = (mid) => {{ calls.push('jump ' + mid); }};
      try {{
        row.querySelector('.agent-work').click();
        row.querySelector('.agent-details .work-link').click();         // the drawer's own work link
        row.querySelector('[data-act="compact-cancel"]').click();
      }} finally {{
        changeCompact = realCompact; openGroupChat = realOpen; jumpToMessage = realJump;
        S.rosterDrag = Object.assign({{}}, S.rosterDrag, {{active: false}});
        renderAgents();
      }}
      return {{pending, calls}};
    }})()""")
    self.assertEqual(got, {'pending': True, 'calls': []})
    self.assertEqual(c.console_problems(), [])

if __name__ == '__main__':
  unittest.main()
