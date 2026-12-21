"""Headless Chromium E2E regression tests for Task #412:
Fix loadBoard vs loadBoardSlice sequence-counter race dropping new tasks.

Strictly synthetic fixtures only:
  - (a) Delayed full loadBoard (seq=N) still commits after a faster activity or
        presence slice (seq=N+1) finishes first, so newly created tasks appear
        immediately in the Projects tab and expanded project chat tree without
        a reload, and the catch-up slice settles with zero loop.
  - (b) Stale activity and presence slices finishing after a newer full board
        are dropped without mutating S.board or counters.
  - (c) Stale full board finishing after a newer full board is dropped without
        dropping the newer task or triggering a catch-up slice.
  - (d) Unknown task_id in data.task_work triggers loadBoard fallback before
        committing the slice seq; a subsequent slice with that task_id now known
        commits directly with no fallback loop.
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

from cdp import CHROME_REQUIRED, Chrome, find_chrome  # noqa: E402
from qa_board import PASSWORD, QAProxy, SeededBoard  # noqa: E402


def _click_xy(c, x, y):
  for typ in ('mousePressed', 'mouseReleased'):
    c.send('Input.dispatchMouseEvent', {'type': typ, 'x': x, 'y': y, 'button': 'left', 'clickCount': 1})


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task412BoardSliceRaceE2E(unittest.TestCase):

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

  def _open_owner(self):
    c = Chrome().open_page(1280, 800, mobile=False)
    self.addCleanup(c.close)
    c.send('Emulation.setDeviceMetricsOverride', {
      'width': 1280, 'height': 800, 'deviceScaleFactor': 1, 'mobile': False,
    })
    c.send('Page.addScriptToEvaluateOnNewDocument', {'source': """
      window.__errs = [];
      window.__csp = [];
      window.addEventListener('error', (e) => window.__errs.push(String(e.message || e.error || e)));
      window.addEventListener('unhandledrejection', (e) => window.__errs.push(String(e.reason || e)));
      document.addEventListener('securitypolicyviolation', (e) => window.__csp.push(e.violatedDirective + ':' + e.blockedURI));
    """})
    c.navigate(self.proxy.base + '/')
    c.wait_for("!document.querySelector('#login').hidden && document.activeElement.matches('#login-form input')", timeout=8)
    c.eval(
      "document.querySelector('#login-user').value='owner'"
      + ";document.querySelector('#login-pass').value=" + json.dumps(PASSWORD)
    )
    self._click(c, '#login-submit')
    c.wait_for(
      "document.body?.dataset?.role === 'owner' && !document.querySelector('#main')?.hidden && "
      "document.querySelector('#live')?.classList.contains('on') && "
      "S.snap.board.fullCommitted > 0 && (S.board?.projects || []).length > 0",
      timeout=12,
    )
    return c

  def _assert_clean(self, c):
    res = c.eval('({ errs: window.__errs || [], csp: window.__csp || [] })')
    self.assertEqual(res['errs'], [], f'JS errors: {res["errs"]}')
    self.assertEqual(res['csp'], [], f'CSP violations: {res["csp"]}')
    bad = [e for e in c.console_problems() if not ('401 (Unauthorized)' in e and '/api/v1/bootstrap' in e)]
    self.assertEqual(bad, [], f'Console problems: {bad}')

  def _pause_sse(self, c):
    # Wait for lazy sse-share leader election to settle so lead() cannot reopen S.es after stopEvents().
    c.wait_for(
      "(!navigator.locks || !window.BroadcastChannel || Boolean(S.share?.isLeader?.())) "
      "&& !S.resync.pending && !S.resync.inflight",
      timeout=8,
    )
    c.eval("""(() => {
      S.share?.stop?.();
      S.share = null;
      stopEvents();
      clearTimeout(S.pending.timer);
      S.pending.timer = null;
      S.pending.dirty = emptyDirty();
      S.pending.since = 0;
    })()""")

  def _create_task(self, pid, title):
    res = self.board.owner.call(
      'POST', f'/api/v1/projects/{pid}/tasks',
      {'title': title, 'assignee_ids': [self.board.ids['gem']]},
    )
    return res['task']

  def test_01_delayed_full_board_commits_after_faster_slices_and_catches_up(self):
    c = self._open_owner()
    pid = c.eval('S.board.projects[0].id')
    gem_id = self.board.ids['gem']
    self._pause_sse(c)
    self._click(c, '.conv-seg .seg-btn[data-conv-tab="group"]')
    c.eval(f'toggleProject({pid}, true)')
    c.wait_for(f"!!document.querySelector('#conv-list .conv-row')", timeout=6)

    # (a1) Faster activity slice (seq=N+1) commits before delayed full board (seq=N).
    title_act = 'Synth Race Activity Task'
    task_act = self._create_task(pid, title_act)
    conv_act = task_act['conversation_id']
    c.eval("""(() => {
      window.__realApi = window.api;
      window.__counts = { full: 0, activity: 0, presence: 0 };
      window.__parkedFull = false;
      let releaseFull;
      const gate = new Promise((r) => { releaseFull = r; });
      window.__releaseFull = () => releaseFull();
      window.api = async (method, path, ...rest) => {
        const u = String(path || '');
        if (method === 'GET' && u.includes('/api/v1/board')) {
          if (u.includes('slice=activity')) {
            window.__counts.activity++;
            return window.__realApi(method, path, ...rest);
          }
          if (u.includes('slice=presence')) {
            window.__counts.presence++;
            return window.__realApi(method, path, ...rest);
          }
          window.__counts.full++;
          const data = await window.__realApi(method, path, ...rest);
          if (window.__counts.full === 1) {
            window.__parkedFull = true;
            await gate;
          }
          return data;
        }
        return window.__realApi(method, path, ...rest);
      };
    })()""")
    try:
      start_seq = c.eval('S.snap.board.started')
      prev_full = c.eval('S.snap.board.fullCommitted')
      c.eval('window.__fullPromise = refreshWanted({ board: true, convs: true }, false); void 0;')
      c.wait_for('window.__parkedFull === true', timeout=6)
      slice_res = c.eval(f"""(async () => {{
        const ok = await loadBoardSlice('activity', true);
        return {{
          ok,
          snap: {{ ...S.snap.board }},
          hasTask: (S.board.projects || []).some((p) => (p.tasks || []).some((t) => t.title === {json.dumps(title_act)})),
        }};
      }})()""")
      self.assertTrue(slice_res['ok'])
      self.assertEqual(slice_res['snap']['committed'], start_seq + 2)
      self.assertEqual(slice_res['snap']['fullCommitted'], prev_full)
      self.assertFalse(slice_res['hasTask'])

      after_full = c.eval("""(async () => {
        window.__releaseFull();
        await window.__fullPromise;
        return {
          snap: { ...S.snap.board },
          hasChatRow: !!document.querySelector('#conv-list .conv-row[data-conv-id="%d"]'),
          hasTaskInBoard: (S.board.projects || []).some((p) => (p.tasks || []).some((t) => t.id === %d)),
        };
      })()""" % (conv_act, task_act['id']))
      self.assertEqual(after_full['snap']['fullCommitted'], start_seq + 1)
      self.assertEqual(after_full['snap']['committed'], start_seq + 2)
      self.assertTrue(after_full['hasTaskInBoard'])
      self.assertTrue(after_full['hasChatRow'])

      self._click(c, '.tab[data-tab="projects"]')
      c.wait_for("!!document.querySelector('#projects .proj-card-main')", timeout=6)
      self._click(c, '#projects .proj-card-main')
      c.wait_for(f"document.querySelector('#projects .proj-detail')?.textContent?.includes({json.dumps(title_act)})", timeout=6)
      c.wait_for(f'S.snap.board.committed > {start_seq + 2}', timeout=6)
      time.sleep(0.6)
      counts_a1 = c.eval('({ ...window.__counts })')
      self.assertEqual(counts_a1, {'full': 1, 'activity': 2, 'presence': 0})
    finally:
      c.eval('if (window.__realApi) { window.api = window.__realApi; delete window.__realApi; }')

    # (a2) Faster presence slice (seq=M+1) commits before delayed full board (seq=M).
    self._click(c, '.tab[data-tab="chats"]')
    self._click(c, '.conv-seg .seg-btn[data-conv-tab="group"]')
    c.eval(f'toggleProject({pid}, true)')
    c.wait_for(f"!!document.querySelector('#conv-list .conv-row[data-conv-id=\"{conv_act}\"]')", timeout=6)

    title_pres = 'Synth Race Presence Task'
    task_pres = self._create_task(pid, title_pres)
    conv_pres = task_pres['conversation_id']
    c.eval(f"""(() => {{
      const gid = String({gem_id});
      window.__realApi = window.api;
      window.__counts = {{ full: 0, activity: 0, presence: 0 }};
      window.__parkedFull = false;
      let releaseFull;
      const gate = new Promise((r) => {{ releaseFull = r; }});
      window.__releaseFull = () => releaseFull();
      window.api = async (method, path, ...rest) => {{
        const u = String(path || '');
        if (method === 'GET' && u.includes('/api/v1/board')) {{
          if (u.includes('slice=activity')) {{
            window.__counts.activity++;
            return window.__realApi(method, path, ...rest);
          }}
          if (u.includes('slice=presence')) {{
            window.__counts.presence++;
            const d = await window.__realApi(method, path, ...rest);
            if (d.agents && d.agents[gid]) {{
              d.agents[gid].legatus = {{ text: 'synth-presence-v2', pill: 'Synth', tone: 'warn', card: false, tip: '' }};
            }}
            return d;
          }}
          window.__counts.full++;
          const data = await window.__realApi(method, path, ...rest);
          if (window.__counts.full === 1) {{
            window.__parkedFull = true;
            await gate;
          }}
          return data;
        }}
        return window.__realApi(method, path, ...rest);
      }};
    }})()""")
    try:
      start_seq = c.eval('S.snap.board.started')
      c.eval('window.__fullPromise = refreshWanted({ board: true, convs: true }, false); void 0;')
      c.wait_for('window.__parkedFull === true', timeout=6)
      pres_res = c.eval(f"""(async () => {{
        const ok = await loadBoardSlice('presence', true);
        return {{
          ok,
          snap: {{ ...S.snap.board }},
          legatus: S.board.agents.find((a) => a.id === {gem_id})?.legatus?.text || null,
        }};
      }})()""")
      self.assertTrue(pres_res['ok'])
      self.assertEqual(pres_res['snap']['presenceCommitted'], start_seq + 2)
      self.assertEqual(pres_res['legatus'], 'synth-presence-v2')

      after_full = c.eval("""(async () => {
        window.__releaseFull();
        await window.__fullPromise;
        return {
          snap: { ...S.snap.board },
          hasChatRow: !!document.querySelector('#conv-list .conv-row[data-conv-id="%d"]'),
          hasTaskInBoard: (S.board.projects || []).some((p) => (p.tasks || []).some((t) => t.id === %d)),
        };
      })()""" % (conv_pres, task_pres['id']))
      self.assertEqual(after_full['snap']['fullCommitted'], start_seq + 1)
      self.assertEqual(after_full['snap']['presenceCommitted'], start_seq + 2)
      self.assertTrue(after_full['hasTaskInBoard'])
      self.assertTrue(after_full['hasChatRow'])

      self._click(c, '.tab[data-tab="projects"]')
      c.wait_for(f"document.querySelector('#projects .proj-detail')?.textContent?.includes({json.dumps(title_pres)})", timeout=6)
      c.wait_for(
        f"S.snap.board.presenceCommitted > {start_seq + 2} && "
        f"S.board.agents.find((a) => a.id === {gem_id})?.legatus?.text === 'synth-presence-v2'",
        timeout=6,
      )
      time.sleep(0.6)
      counts_a2 = c.eval('({ ...window.__counts })')
      self.assertEqual(counts_a2, {'full': 1, 'activity': 0, 'presence': 2})
    finally:
      c.eval('if (window.__realApi) { window.api = window.__realApi; delete window.__realApi; }')

    self._assert_clean(c)

  def test_02_stale_slice_and_stale_full_board_dropped(self):
    c = self._open_owner()
    pid = c.eval('S.board.projects[0].id')
    gem_id = self.board.ids['gem']
    self._pause_sse(c)

    # (b) Stale activity and presence slices finishing after a newer full board are dropped.
    c.eval(f"""(() => {{
      const gid = String({gem_id});
      window.__realApi = window.api;
      window.__parked = {{ activity: false, presence: false }};
      window.__gates = {{}};
      const makeGate = (k) => new Promise((r) => {{ window.__gates[k] = r; }});
      window.__actGate = makeGate('activity');
      window.__presGate = makeGate('presence');
      window.api = async (method, path, ...rest) => {{
        const u = String(path || '');
        if (method === 'GET' && u.includes('slice=activity')) {{
          const d = await window.__realApi(method, path, ...rest);
          if (d.agents && d.agents[gid]) d.agents[gid].waiting = 999;
          window.__parked.activity = true;
          await window.__actGate;
          return d;
        }}
        if (method === 'GET' && u.includes('slice=presence')) {{
          const d = await window.__realApi(method, path, ...rest);
          if (d.agents && d.agents[gid]) {{
            d.agents[gid].legatus = {{ text: 'STALE_PRES', pill: 'Stale', tone: 'warn', card: false, tip: '' }};
          }}
          window.__parked.presence = true;
          await window.__presGate;
          return d;
        }}
        return window.__realApi(method, path, ...rest);
      }};
    }})()""")
    try:
      start_seq = c.eval('S.snap.board.started')
      c.eval("window.__actP = loadBoardSlice('activity', true); window.__presP = loadBoardSlice('presence', true); void 0;")
      c.wait_for('window.__parked.activity && window.__parked.presence', timeout=6)
      newer = c.eval('loadBoard(true).then((ok) => ({ ok, snap: { ...S.snap.board } }))')
      self.assertTrue(newer['ok'])
      expected = start_seq + 3
      self.assertEqual(newer['snap']['fullCommitted'], expected)
      self.assertEqual(newer['snap']['committed'], expected)
      self.assertEqual(newer['snap']['presenceCommitted'], expected)

      dropped = c.eval(f"""(async () => {{
        window.__gates.activity();
        window.__gates.presence();
        const [a, p] = await Promise.all([window.__actP, window.__presP]);
        const agent = S.board.agents.find((x) => x.id === {gem_id});
        return {{
          a, p,
          snap: {{ ...S.snap.board }},
          waiting: agent?.waiting,
          legatus: agent?.legatus?.text || null,
        }};
      }})()""")
      self.assertFalse(dropped['a'])
      self.assertFalse(dropped['p'])
      self.assertEqual(dropped['snap']['fullCommitted'], expected)
      self.assertEqual(dropped['snap']['committed'], expected)
      self.assertEqual(dropped['snap']['presenceCommitted'], expected)
      self.assertNotEqual(dropped['waiting'], 999)
      self.assertNotEqual(dropped['legatus'], 'STALE_PRES')
    finally:
      c.eval('if (window.__realApi) { window.api = window.__realApi; delete window.__realApi; }')

    # (c) Stale full board finishing after a newer full board is dropped with no catch-up.
    newer_title = 'Synth Newer Full Task'
    c.eval("""(() => {
      window.__realApi = window.api;
      window.__counts = { full: 0, activity: 0, presence: 0 };
      window.__parkedStaleFull = false;
      let releaseStale;
      const staleGate = new Promise((r) => { releaseStale = r; });
      window.__releaseStale = () => releaseStale();
      window.api = async (method, path, ...rest) => {
        const u = String(path || '');
        if (method === 'GET' && u.includes('/api/v1/board')) {
          if (u.includes('slice=activity')) { window.__counts.activity++; return window.__realApi(method, path, ...rest); }
          if (u.includes('slice=presence')) { window.__counts.presence++; return window.__realApi(method, path, ...rest); }
          const n = ++window.__counts.full;
          const d = await window.__realApi(method, path, ...rest);
          if (n === 1) {
            window.__parkedStaleFull = true;
            await staleGate;
          }
          return d;
        }
        return window.__realApi(method, path, ...rest);
      };
    })()""")
    try:
      start_seq = c.eval('S.snap.board.started')
      c.eval('window.__staleFullP = loadBoard(true); void 0;')
      c.wait_for('window.__parkedStaleFull === true', timeout=6)
      self._create_task(pid, newer_title)
      fresh = c.eval(f"""loadBoard(true).then((ok) => ({{
        ok,
        snap: {{ ...S.snap.board }},
        hasNewer: (S.board.projects || []).some((p) => (p.tasks || []).some((t) => t.title === {json.dumps(newer_title)})),
      }}))""")
      self.assertTrue(fresh['ok'])
      self.assertEqual(fresh['snap']['fullCommitted'], start_seq + 2)
      self.assertTrue(fresh['hasNewer'])

      stale_res = c.eval(f"""(async () => {{
        window.__releaseStale();
        const ok = await window.__staleFullP;
        return {{
          ok,
          snap: {{ ...S.snap.board }},
          hasNewer: (S.board.projects || []).some((p) => (p.tasks || []).some((t) => t.title === {json.dumps(newer_title)})),
        }};
      }})()""")
      self.assertFalse(stale_res['ok'])
      self.assertEqual(stale_res['snap']['fullCommitted'], start_seq + 2)
      self.assertTrue(stale_res['hasNewer'])
      time.sleep(0.5)
      self.assertEqual(c.eval('({ ...window.__counts })'), {'full': 2, 'activity': 0, 'presence': 0})
    finally:
      c.eval('if (window.__realApi) { window.api = window.__realApi; delete window.__realApi; }')

    self._assert_clean(c)

  def test_03_unknown_task_id_in_task_work_falls_back_to_load_board(self):
    c = self._open_owner()
    pid = c.eval('S.board.projects[0].id')
    gem_id = self.board.ids['gem']
    self._pause_sse(c)
    new_task = self._create_task(pid, 'Synth Unknown Work Task')
    new_tid = new_task['id']

    c.eval(f"""(() => {{
      const tid = String({new_tid});
      const gid = {gem_id};
      window.__realApi = window.api;
      window.__counts = {{ full: 0, activity: 0, presence: 0 }};
      window.api = async (method, path, ...rest) => {{
        const u = String(path || '');
        if (method === 'GET' && u.includes('/api/v1/board')) {{
          if (u.includes('slice=activity')) {{
            window.__counts.activity++;
            const d = await window.__realApi(method, path, ...rest);
            d.task_work = {{ ...(d.task_work || {{}}), [tid]: {{ now: [{{ agent_id: gid, phase: 'working' }}] }} }};
            return d;
          }}
          if (u.includes('slice=presence')) {{
            window.__counts.presence++;
            return window.__realApi(method, path, ...rest);
          }}
          window.__counts.full++;
          return window.__realApi(method, path, ...rest);
        }}
        return window.__realApi(method, path, ...rest);
      }};
    }})()""")
    try:
      before = c.eval('({ ...S.snap.board })')
      first = c.eval(f"""(async () => {{
        const ok = await loadBoardSlice('activity', true);
        return {{
          ok,
          counts: {{ ...window.__counts }},
          snap: {{ ...S.snap.board }},
          hasTask: (S.board.projects || []).some((p) => (p.tasks || []).some((t) => t.id === {new_tid})),
        }};
      }})()""")
      self.assertTrue(first['ok'])
      self.assertEqual(first['counts'], {'full': 1, 'activity': 1, 'presence': 0})
      self.assertEqual(first['snap']['fullCommitted'], before['started'] + 2)
      self.assertEqual(first['snap']['committed'], first['snap']['fullCommitted'])
      self.assertTrue(first['hasTask'])

      second = c.eval("""(async () => {
        const ok = await loadBoardSlice('activity', true);
        return { ok, counts: { ...window.__counts }, snap: { ...S.snap.board } };
      })()""")
      self.assertTrue(second['ok'])
      self.assertEqual(second['counts'], {'full': 1, 'activity': 2, 'presence': 0})
      self.assertEqual(second['snap']['committed'], before['started'] + 3)
      self.assertEqual(second['snap']['fullCommitted'], before['started'] + 2)
    finally:
      c.eval('if (window.__realApi) { window.api = window.__realApi; delete window.__realApi; }')

    self._assert_clean(c)


if __name__ == '__main__':
  unittest.main()
