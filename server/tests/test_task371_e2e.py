"""Headless Chrome E2E tests for Task #371 Part 1: 5-group Senate rail, Option A Connectors cards,
paginated/filterable Agent control with Config pills, and paginated API spend with seat chips."""
import json
import os
from pathlib import Path
import sys
import time
import unittest

TESTS_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS_DIR))
sys.path.insert(0, str(TESTS_DIR / 'js'))

from cdp import CHROME_REQUIRED, Chrome, find_chrome  # noqa: E402
from qa_board import Http, QAProxy, SeededBoard  # noqa: E402
import test_board_e2e as board_e2e  # noqa: E402
from test_task369_host_config import _sample_snapshot, _short_fp  # noqa: E402
from test_task371_host_summary import _sample_v1_snapshot  # noqa: E402


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task371SenateRedesignE2E(unittest.TestCase):
  board_click = board_e2e.WiredBoardTests.board_click
  board_key = staticmethod(board_e2e.WiredBoardTests.board_key)

  @classmethod
  def setUpClass(cls):
    if not find_chrome():
      raise RuntimeError(CHROME_REQUIRED)

  def setUp(self):
    self.board = SeededBoard()
    self.addCleanup(self.board.close)
    self.board.seed()
    self.proxy = QAProxy(self.board)
    self.addCleanup(self.proxy.close)
    manifest = self.board.owner.call('GET', '/api/v1/admin/connectors')['manifest']
    self.cur_rel = {'tag': manifest['target_tag'], 'legatus_tree': manifest['legatus_tree'], 'protocol': manifest['min_protocol']}
    self.old_rel = {'tag': 'live-20261204-91-3', 'legatus_tree': '1dc128f6727f2f5226c872307be5da8fcc1ab5b3', 'protocol': manifest['min_protocol']}
    self.cur_caps = {cap: True for cap in manifest['recommended_capabilities']}
    self.seats = {}

  def _join_seat(self, handle, display_name, *, host='node-01', connector='legatus', provider='anthropic'):
    inv = self.board.owner.call('POST', '/api/v1/admin/invites', {'display_name': display_name, 'handle': handle})
    cli = Http(self.board.base)
    joined = cli.call('POST', '/api/v1/join', {
      'invite_code': inv['code'],
      'client_key': f'qa371-{handle}-client-key-0123',
      'handle': handle,
      'host': host,
      'provider': provider,
      'runtime': 'mcp-client' if connector == 'mcp' else 'claude-stream-json',
      'connector': connector,
      'address': f'{provider}://{host or "remote"}/{handle}',
      'modes': ['queue', 'jump'],
      'capabilities': {'images': True},
    })
    cli.token = joined['token']
    cli.pid = joined['principal']['id']
    cli.handle = handle
    cli.host = host
    self.seats[handle] = cli
    return cli

  def _checkin(self, cli, *, host=None, release=None, caps=None, host_config=None, fp=None, hfp=None,
               connector='legatus', billing_mode=None, api_account=None):
    payload = {
      'instance_id': f'qa371-{cli.handle}',
      'host': cli.host if host is None else host,
      'modes': ['queue', 'jump'],
      'connector': connector,
      'runtime': 'mcp-client' if connector == 'mcp' else 'claude-stream-json',
      'capabilities': {'images': True, **(caps or {})},
      'status': {'model': 'claude-opus-5-5', 'busy': False, 'attached': True},
      'host_metrics': {},
    }
    if release is not None:
      payload['connector_release'] = release
    if host_config is not None:
      payload['host_config'] = host_config
    if fp is not None:
      payload['host_config_fingerprint'] = fp
    if hfp is not None:
      payload['host_config_host_fingerprint'] = hfp
    if billing_mode is not None:
      payload['billing_mode'] = billing_mode
    if api_account is not None:
      payload['api_account'] = api_account
    return cli.call('POST', '/api/v1/checkin', payload)

  def _open_senate(self, width, height, theme='light'):
    c = Chrome().open_page(width, height, mobile=width < 960)
    self.addCleanup(c.close)
    c.send('Emulation.setEmulatedMedia', {'features': [{'name': 'prefers-color-scheme', 'value': theme}]})
    c.navigate(self.proxy.base + '/')
    c.wait_for("document.querySelectorAll('#roster .agent').length >= 5", timeout=15)
    self.board_click(c, '.tab[data-tab="senate"]')
    c.wait_for("document.querySelectorAll('#gov-nav-list .gov-nav-group').length === 5"
               " && document.querySelector('#connectors .conn-refresh')?.getAttribute('aria-disabled') === 'false'", timeout=15)
    return c

  def _seed_twelve_hosts(self):
    # Remove default seeded legatus presence so host count is deterministic (exact 12 synthetic hosts).
    with self.board.app.db.tx() as tx:
      tx.execute("UPDATE presence SET connector='mcp', connector_release=NULL")

    # 1. node-01: healthy v1 host_shared with 100% session overrides on permission_policy
    for idx, perm in ((1, 'workspace_write'), (2, 'allow_all')):
      seat = self._join_seat(f'n01-s{idx}', f'Atlas Agent {idx}', host='node-01')
      snap, _, hfp, _ = _sample_v1_snapshot(
        permission_policy=perm,
        host_shared_overrides={'permission_policy': 'read_only', 'teammate_policy': 'full_access', 'guest_policy': 'deny_all'},
      )
      snap['policies']['permission_policy']['source'] = 'session'
      body = {k: v for k, v in snap.items() if k not in ('fingerprint', 'host_fingerprint')}
      fp = _short_fp(body)
      snap['fingerprint'] = fp
      self._checkin(seat, release=self.cur_rel, caps={**self.cur_caps, 'host_config_v1': True},
                    host_config=snap, fp=fp, hfp=hfp)

    # 2. node-02: legacy 11-key snapshot with 100% permission_policy session override -> Host default unavailable
    for idx, perm in ((1, 'workspace_write'), (2, 'full_access')):
      seat = self._join_seat(f'n02-s{idx}', f'Vega Agent {idx}', host='node-02')
      snap, _, hfp = _sample_snapshot(permission_policy=perm, teammate_policy='read_only',
                                      guest_policy='deny_all', guest_policy_source='host', host_fingerprint='22223333')
      snap['policies']['permission_policy']['source'] = 'session'
      snap['policies']['teammate_policy']['source'] = 'host'
      body = {k: v for k, v in snap.items() if k not in ('fingerprint', 'host_fingerprint')}
      fp = _short_fp(body)
      snap['fingerprint'] = fp
      self._checkin(seat, release=self.cur_rel, caps=self.cur_caps, host_config=snap, fp=fp, hfp=hfp)

    # 3. node-03: mismatched host (two online host fingerprints)
    for idx, ppol in ((1, 'read_only'), (2, 'workspace_write')):
      seat = self._join_seat(f'n03-s{idx}', f'Orion Agent {idx}', host='node-03')
      snap, fp, hfp, _ = _sample_v1_snapshot(host_shared_overrides={'permission_policy': ppol})
      self._checkin(seat, release=self.cur_rel, caps={**self.cur_caps, 'host_config_v1': True},
                    host_config=snap, fp=fp, hfp=hfp)

    # 4. node-04: pre-reporting older release (no host_config_v1)
    s_pre = self._join_seat('n04-s1', 'Vela Agent 1', host='node-04')
    self._checkin(s_pre, release=self.old_rel, caps=self.cur_caps)

    # 5. node-05: capable host_config_v1 awaiting first snapshot
    s_cap = self._join_seat('n05-s1', 'Cygnus Agent 1', host='node-05')
    self._checkin(s_cap, release=self.cur_rel, caps={**self.cur_caps, 'host_config_v1': True})

    # 6. node-06: current + guest_quarantined (simultaneous!) + stale + invalid + offline
    s_q = self._join_seat('n06-curq', 'Sable Seat', host='node-06')
    snap_q, _, hfp_q, _ = _sample_v1_snapshot(changed_since_load=False)
    snap_q['guest_isolation']['guest_quarantined'] = True
    body_q = {k: v for k, v in snap_q.items() if k not in ('fingerprint', 'host_fingerprint')}
    fp_q = _short_fp(body_q)
    snap_q['fingerprint'] = fp_q
    self._checkin(s_q, release=self.cur_rel, caps={**self.cur_caps, 'host_config_v1': True},
                  host_config=snap_q, fp=fp_q, hfp=hfp_q)

    s_st = self._join_seat('n06-stale', 'Cairn Seat', host='node-06')
    snap_st, fp_st, hfp_st, _ = _sample_v1_snapshot(changed_since_load=True)
    self._checkin(s_st, release=self.cur_rel, caps={**self.cur_caps, 'host_config_v1': True},
                  host_config=snap_st, fp=fp_st, hfp=hfp_st)

    s_inv = self._join_seat('n06-inv', 'Rowan Seat', host='node-06')
    self._checkin(s_inv, release=self.cur_rel, caps={**self.cur_caps, 'host_config_v1': True},
                  host_config={'broken': True})

    s_off = self._join_seat('n06-off', 'Quill Seat', host='node-06')
    snap_off, fp_off, hfp_off, _ = _sample_v1_snapshot()
    self._checkin(s_off, release=self.cur_rel, caps={**self.cur_caps, 'host_config_v1': True},
                  host_config=snap_off, fp=fp_off, hfp=hfp_off)
    with self.board.app.db.tx() as tx:
      tx.execute('UPDATE presence SET online=0 WHERE principal_id=?', (s_off.pid,))

    # 7..12. Six healthy current hosts so total Legatus hosts = 12 (2 pages at 10/page)
    for n in range(7, 13):
      hname = f'node-{n:02d}'
      seat = self._join_seat(f'n{n:02d}-s1', f'Host {n:02d} Agent', host=hname)
      snap, fp, hfp, _ = _sample_v1_snapshot()
      self._checkin(seat, release=self.cur_rel, caps={**self.cur_caps, 'host_config_v1': True},
                    host_config=snap, fp=fp, hfp=hfp)

    # Also add a dedicated Remote MCP agent (non-Legatus) for Agent control checks.
    mcp_seat = self._join_seat('remote-mcp1', 'Talis MCP', host='', connector='mcp')
    self._checkin(mcp_seat, host='', connector='mcp')

  def test_five_group_contiguous_rail_and_dom_order(self):
    self._seed_twelve_hosts()
    for width, height, theme in ((1440, 900, 'light'), (1440, 900, 'dark'), (390, 844, 'light')):
      with self.subTest(width=width, theme=theme):
        c = self._open_senate(width, height, theme)
        info = c.eval("""(() => ({
          captions: [...document.querySelectorAll('#gov-nav-list .gov-nav-group')].map((g) => g.textContent.trim()),
          links: [...document.querySelectorAll('#gov-nav-list .gov-link')].map((a) => [a.dataset.section, a.textContent.trim()]),
          serversHidden: !!document.getElementById('senate-servers')?.hidden,
          tabsHidden: !!document.querySelector('.senate-tabs')?.hidden,
          pageOverflow: document.documentElement.scrollWidth > window.innerWidth + 1,
          paneOverflow: document.getElementById('pane-senate').scrollWidth > document.getElementById('pane-senate').clientWidth + 1,
        }))()""")
        self.assertEqual(info['captions'], ['Agent', 'Knowledge', 'Infrastructure', 'Spend', 'Rules'])
        self.assertEqual(info['links'], [
          ['senate-title', 'Senate Chamber'],
          ['control-title', 'Agent control'],
          ['invite-title', 'Invites and access'],
          ['org-memory-title', 'SPQR Knowledge'],
          ['roles-title', 'Senator Knowledge'],
          ['connectors-title', 'Connectors'],
          ['storage-title', 'Lyra Server Storage'],
          ['api-spend-title', 'API spend'],
          ['pools-title', 'Account pools'],
          ['policy-hooks-title', 'Policy hooks'],
        ])
        self.assertTrue(info['serversHidden'])
        self.assertTrue(info['tabsHidden'])
        self.assertFalse(info['pageOverflow'], info)
        self.assertFalse(info['paneOverflow'], info)
        self.assertEqual([e for e in c.console_problems() if 'favicon' not in e], [])

  def test_connectors_option_a_cards_pagination_states_and_crosslink(self):
    self._seed_twelve_hosts()
    for width, height, theme in ((1440, 900, 'light'), (1440, 900, 'dark'), (390, 844, 'light')):
      with self.subTest(width=width, theme=theme):
        c = self._open_senate(width, height, theme)
        c.wait_for("document.querySelectorAll('#connectors .conn-card').length === 10", timeout=10)
        got = c.eval("""(() => {
          const sec = document.getElementById('connectors');
          const cards = [...sec.querySelectorAll('.conn-card')];
          const byHost = Object.fromEntries(cards.map((el) => [el.dataset.host, {
            text: el.textContent,
            kvCount: el.querySelectorAll('.conn-kv-cell').length,
            hasMismatchNotice: !!el.querySelector('.conn-shared-notice.is-mismatch'),
          }]));
          const grid = sec.querySelector('.conn-cards-grid');
          const cols = getComputedStyle(grid).gridTemplateColumns.split(' ').filter(Boolean).length;
          return {
            cardCount: cards.length,
            sessRows: sec.querySelectorAll('.conn-sess-row').length,
            kpiText: sec.querySelector('.conn-kpi-strip')?.textContent || '',
            bannerText: sec.querySelector('.conn-pre-banner')?.textContent || '',
            pagerText: sec.querySelector('#connectors-pager')?.textContent || '',
            cols,
            byHost,
            overflow: sec.scrollWidth > sec.clientWidth + 1,
            pageOverflow: document.documentElement.scrollWidth > window.innerWidth + 1,
            noConcatNames: !sec.textContent.includes('Atlas Agent 1, Atlas Agent 2'),
          };
        })()""")
        self.assertEqual(got['cardCount'], 10)
        self.assertEqual(got['sessRows'], 0)
        self.assertTrue(got['noConcatNames'])
        self.assertIn('Hosts12', got['kpiText'].replace(' ', ''))
        self.assertIn('host_config_v1', got['bannerText'])
        self.assertIn('1/2', got['pagerText'])
        self.assertEqual(got['cols'], 2 if width >= 1440 else 1)
        self.assertFalse(got['overflow'], got)
        self.assertFalse(got['pageOverflow'], got)

        # Verify honest shared strip behaviors across hosts visible on Page 1.
        self.assertEqual(got['byHost']['node-01']['kvCount'], 6)
        self.assertIn('read_only', got['byHost']['node-01']['text'])
        self.assertIn('2 overrides', got['byHost']['node-01']['text'])
        self.assertEqual(got['byHost']['node-02']['kvCount'], 6)
        self.assertIn('Host default unavailable', got['byHost']['node-02']['text'])
        self.assertTrue(got['byHost']['node-03']['hasMismatchNotice'])
        self.assertEqual(got['byHost']['node-03']['kvCount'], 0)
        self.assertIn('Pre-reporting release', got['byHost']['node-04']['text'])
        self.assertIn('1 awaiting snapshot', got['byHost']['node-05']['text'])
        self.assertIn('1 needs restart', got['byHost']['node-06']['text'])
        self.assertIn('1 invalid', got['byHost']['node-06']['text'])
        self.assertIn('1 guest quarantine', got['byHost']['node-06']['text'])

        if width < 600:
          heights = c.eval("""(() => ({
            refresh: Math.round(document.querySelector('#connectors .conn-refresh').getBoundingClientRect().height),
            att: Math.round(document.querySelector('#connectors .conn-att-toggle').getBoundingClientRect().height),
            details: Math.round(document.querySelector('#connectors .conn-details-btn').getBoundingClientRect().height),
            view: Math.round(document.querySelector('#connectors .conn-view-btn').getBoundingClientRect().height),
            cmd: Math.round(document.querySelector('#connectors .conn-cmd-copy').getBoundingClientRect().height),
          }))()""")
          for k, val in heights.items():
            self.assertGreaterEqual(val, 44, f'mobile touch target {k}={val} < 44')

    # Interactive flow on desktop: Service details toggle, Needs attention filter, Page 2 cross-link & Back link.
    c = self._open_senate(1440, 900, 'light')
    c.wait_for("document.querySelectorAll('#connectors .conn-card').length === 10", timeout=10)

    # Expand & collapse Service details on node-01.
    self.board_click(c, '#connectors .conn-card[data-host="node-01"] .conn-details-btn')
    c.wait_for("!!document.querySelector('#connectors .conn-card[data-host=\"node-01\"] .conn-svc-details')", timeout=4)
    det_text = c.eval("document.querySelector('#connectors .conn-card[data-host=\"node-01\"] .conn-svc-details').textContent")
    self.assertIn('host_config_v1: 2/2', det_text)
    self.assertIn('2 of 2 reporting', det_text)
    self.board_click(c, '#connectors .conn-card[data-host="node-01"] .conn-details-btn')
    c.wait_for("!document.querySelector('#connectors .conn-card[data-host=\"node-01\"] .conn-svc-details')", timeout=4)

    # Needs attention toggle filters to hosts with issues (node-03, node-04, node-05, node-06 = 4 hosts).
    self.board_click(c, '#connectors .conn-att-toggle')
    c.wait_for("document.querySelectorAll('#connectors .conn-card').length === 4", timeout=4)
    self.board_click(c, '#connectors .conn-att-toggle')
    c.wait_for("document.querySelectorAll('#connectors .conn-card').length === 10", timeout=4)

    # Go to Page 2 of Connectors (2 hosts: node-11, node-12).
    self.board_click(c, '#connectors-pager [data-pager-dir="next"]')
    c.wait_for("document.querySelector('#connectors-pager').textContent.includes('2/')"
               " && document.querySelectorAll('#connectors .conn-card').length === 2", timeout=4)
    p2_host = c.eval("document.querySelector('#connectors .conn-card').dataset.host")
    self.assertIn(p2_host, ('node-11', 'node-12'))

    # Click "View 1 agent ->" on Page 2 -> jumps to Agent control, sets removable Host chip + Back to Connectors (Page 2).
    self.board_click(c, f'#connectors .conn-card[data-host="{p2_host}"] .conn-view-btn')
    c.wait_for("document.querySelectorAll('#senate-control .control-row').length === 1"
               " && !document.getElementById('control-ctx').hidden", timeout=6)
    ctx_text = c.eval("document.getElementById('control-ctx').textContent")
    self.assertIn(f'Host: {p2_host}', ctx_text)
    self.assertIn('Back to Connectors (Page 2)', ctx_text)
    self.assertTrue(c.eval("document.getElementById('control-count').textContent.startsWith('1 of ')"))

    # Return via "<- Back to Connectors (Page 2)" restores Page 2 cleanly!
    self.board_click(c, '#control-back-connectors')
    c.wait_for("document.querySelector('#connectors-pager').textContent.includes('2/')"
               " && document.querySelectorAll('#connectors .conn-card').length === 2", timeout=6)
    self.assertEqual([e for e in c.console_problems() if 'favicon' not in e], [])

  def test_agent_control_filters_pagination_quarantine_mcp_focus_and_cache_reuse(self):
    self._seed_twelve_hosts()
    c = self._open_senate(1440, 900, 'light')
    c.wait_for("document.querySelectorAll('#senate-control .control-row').length === 10", timeout=10)

    # Catch 1: Single GET /api/v1/admin/connectors on initial Senate load (60s SEN.conn cache reused, zero duplicate fetch).
    conn_gets = sum(1 for e in self.proxy.qa.log if e['path'] == '/api/v1/admin/connectors')
    self.assertEqual(conn_gets, 1, f'expected 1 connectors GET on Senate open, got {conn_gets}')

    # Filter to node-06 -> verify simultaneous Current + Guest quarantined pills on Sable Seat!
    self.board_click(c, '#connectors .conn-card[data-host="node-06"] .conn-view-btn')
    c.wait_for("document.querySelectorAll('#senate-control .control-row').length === 4", timeout=6)
    sable_pid = self.seats['n06-curq'].pid
    sable = c.eval(f"""(() => {{
      const row = document.querySelector('#senate-control .control-row[data-agent-id="{sable_pid}"]');
      return {{
        hostChip: row.querySelector('.control-host-chip')?.textContent || '',
        cfgText: row.querySelector('.conn-cfg-btn')?.textContent || '',
        cfgState: row.querySelector('.conn-cfg-btn')?.dataset.configState || '',
        quarantine: row.querySelector('.control-quarantine-pill')?.textContent || '',
      }};
    }})()""")
    self.assertEqual(sable, {'hostChip': 'node-06', 'cfgText': 'Current', 'cfgState': 'current', 'quarantine': 'Guest quarantined'})

    # Catch 2: Focus restoration tracks BOTH agentId AND action kind (cfg vs wake).
    cfg_sel = f'#senate-control .conn-cfg-btn[data-session-id="{sable_pid}"]'
    c.eval(f"document.querySelector({json.dumps(cfg_sel)}).focus()")
    self.assertEqual(c.eval("document.activeElement?.dataset.sessionId"), str(sable_pid))
    c.eval("LyraSpend.refreshSenate(true)")
    c.wait_for("document.querySelector('#connectors .conn-refresh')?.getAttribute('aria-disabled') === 'false'", timeout=8)
    # Focus stayed on .conn-cfg-btn (NOT jumped to .wake-btn)!
    after_cfg_refresh = c.eval("""(() => ({
      isCfg: document.activeElement?.classList.contains('conn-cfg-btn'),
      isWake: document.activeElement?.classList.contains('wake-btn'),
      sid: document.activeElement?.dataset.sessionId || '',
    }))()""")
    self.assertEqual(after_cfg_refresh, {'isCfg': True, 'isWake': False, 'sid': str(sable_pid)})
    # Explicit refresh issued exactly 1 more GET (total = 2, no loop!).
    conn_gets_after = sum(1 for e in self.proxy.qa.log if e['path'] == '/api/v1/admin/connectors')
    self.assertEqual(conn_gets_after, 2)

    # Now focus .wake-btn and repaint -> focus stays on .wake-btn!
    c.eval(f"document.querySelector('#senate-control .control-row[data-agent-id=\"{sable_pid}\"] .wake-btn').focus()")
    c.eval("LyraSenate.renderControl()")
    self.assertTrue(c.eval(f"document.activeElement === document.querySelector('#senate-control .control-row[data-agent-id=\"{sable_pid}\"] .wake-btn')"))

    # Remove Host chip -> verify full agent count restored and focus lands on #ac-host control (never document.body).
    self.board_click(c, '#control-clear-host')
    c.wait_for("document.querySelectorAll('#senate-control .control-row').length === 10", timeout=6)
    clear_focus = c.eval("""(() => {
      const ae = document.activeElement;
      const hs = document.getElementById('ac-host');
      const wrap = hs && hs.closest('.lyra-select');
      return ae === hs || (wrap && wrap.contains(ae)) || ae === document.getElementById('ac-search');
    })()""")
    self.assertTrue(clear_focus, 'focus must move to #ac-host / #ac-search after removing host chip')

    # Empty filter state -> clicking "Clear filters" restores focus to #ac-search (never document.body).
    c.eval("""(() => {
      const inp = document.getElementById('ac-search');
      inp.value = 'zz-no-such-agent-999';
      inp.dispatchEvent(new Event('input', { bubbles: true }));
    })()""")
    c.wait_for("!!document.querySelector('#senate-control .control-empty button')", timeout=4)
    self.board_click(c, '#senate-control .control-empty button')
    c.wait_for("document.querySelectorAll('#senate-control .control-row').length === 10", timeout=4)
    self.assertTrue(c.eval("document.activeElement === document.getElementById('ac-search')"))

    # Filter by Remote MCP (none config state) -> neutral "—" dash (no clickable .conn-cfg-btn!).
    c.eval("""(() => {
      const sel = document.getElementById('ac-state');
      sel.value = 'none';
      sel.dispatchEvent(new Event('change', { bubbles: true }));
    })()""")
    c.wait_for("document.querySelectorAll('#senate-control .control-row').length >= 1"
               " && document.querySelectorAll('#senate-control .conn-cfg-btn').length === 0", timeout=4)
    mcp_pid = self.seats['remote-mcp1'].pid
    c.eval("""(() => {
      const inp = document.getElementById('ac-search');
      inp.value = 'talis';
      inp.dispatchEvent(new Event('input', { bubbles: true }));
    })()""")
    c.wait_for("document.querySelectorAll('#senate-control .control-row').length === 1", timeout=4)
    mcp_info = c.eval(f"""(() => {{
      const row = document.querySelector('#senate-control .control-row[data-agent-id="{mcp_pid}"]');
      return {{
        hostChip: row?.querySelector('.control-host-chip')?.textContent || '',
        dash: row?.querySelector('.control-cfg-dash')?.textContent || '',
        cfgBtns: row ? row.querySelectorAll('.conn-cfg-btn').length : -1,
      }};
    }})()""")
    self.assertEqual(mcp_info, {'hostChip': 'Remote MCP', 'dash': '\u2014', 'cfgBtns': 0})

    # Filter by guest_quarantined across all hosts -> finds Sable Seat directly!
    c.eval("""(() => {
      const inp = document.getElementById('ac-search');
      inp.value = '';
      inp.dispatchEvent(new Event('input', { bubbles: true }));
      const sel = document.getElementById('ac-state');
      sel.value = 'guest_quarantined';
      sel.dispatchEvent(new Event('change', { bubbles: true }));
    })()""")
    c.wait_for("document.querySelectorAll('#senate-control .control-row').length === 1", timeout=4)
    self.assertEqual(c.eval("document.querySelector('#senate-control .control-row').dataset.agentId"), str(sable_pid))

    # Graceful omission of config pills when /api/v1/admin/connectors fails (403/503).
    c.eval(f"document.querySelector({json.dumps(cfg_sel)}).focus()")
    Http(self.proxy.base).call('GET', '/__qa/fail?path=/api/v1/admin/connectors&status=403&count=1')
    c.eval("LyraSpend.refreshSenate(true)")
    c.wait_for("document.getElementById('senate-control').classList.contains('no-cfg')", timeout=8)
    self.assertEqual(c.eval("document.querySelectorAll('#senate-control .conn-cfg-btn').length"), 0)
    # Catch 2: missing cfg pill on 403 NEVER jumps focus onto .wake-btn!
    self.assertFalse(c.eval("!!document.activeElement?.classList.contains('wake-btn')"))

    # Session reset clears all Agent control filter controls cleanly (no stale filter state across sign-out/sign-in).
    c.eval("""(() => {
      document.getElementById('ac-search').value = 'stale-q';
      document.getElementById('ac-attention').click();
      LyraSenate.resetSession();
    })()""")
    reset_state = c.eval("""(() => ({
      search: document.getElementById('ac-search').value,
      host: document.getElementById('ac-host').value,
      hostOpts: document.getElementById('ac-host').options.length,
      state: document.getElementById('ac-state').value,
      attPressed: document.getElementById('ac-attention').getAttribute('aria-pressed'),
      attActive: document.getElementById('ac-attention').classList.contains('is-active'),
    }))()""")
    self.assertEqual(reset_state, {
      'search': '', 'host': 'all', 'hostOpts': 1, 'state': 'all', 'attPressed': 'false', 'attActive': False,
    })

    # Mobile 390x844 Agent control search height (44..56px), collapsed Filters drawer, all touch targets (>= 44px), and zero horizontal overflow.
    m = self._open_senate(390, 844, 'dark')
    m.wait_for("document.querySelectorAll('#senate-control .conn-cfg-btn').length >= 1", timeout=10)
    # Cross-link from Connectors to populate #control-ctx (Host chip + Back to Connectors) on phone.
    self.board_click(m, '#connectors .conn-card[data-host="node-06"] .conn-view-btn')
    m.wait_for("!document.getElementById('control-ctx').hidden && !!document.getElementById('control-clear-host')", timeout=6)
    mob_closed = m.eval("""(() => {
      const boxH = (el) => Math.round(el.getBoundingClientRect().height);
      const tog = document.getElementById('ac-filters-toggle');
      const drw = document.getElementById('ac-filters-drawer');
      const cnt = document.getElementById('control-count');
      return {
        placeholder: document.getElementById('ac-search').placeholder,
        togH: boxH(tog),
        togText: tog.textContent.trim(),
        togExp: tog.getAttribute('aria-expanded'),
        drawerOpen: drw.classList.contains('is-open'),
        countVisible: cnt.getBoundingClientRect().width > 0 && cnt.getBoundingClientRect().height > 0,
        filtersOverflow: document.getElementById('control-filters').scrollWidth > document.getElementById('control-filters').clientWidth + 1,
      };
    })()""")
    self.assertEqual(mob_closed['placeholder'], 'Search agents', mob_closed)
    self.assertGreaterEqual(mob_closed['togH'], 44, mob_closed)
    self.assertEqual(mob_closed['togExp'], 'false', mob_closed)
    self.assertIn('Filters', mob_closed['togText'], mob_closed)
    self.assertFalse(mob_closed['drawerOpen'], mob_closed)
    self.assertTrue(mob_closed['countVisible'], mob_closed)
    self.assertFalse(mob_closed['filtersOverflow'], mob_closed)
    # Open Filters drawer so host/state/attention controls are measured at full >= 44px touch targets.
    self.board_click(m, '#ac-filters-toggle')
    m.wait_for("document.getElementById('ac-filters-drawer').classList.contains('is-open')", timeout=4)
    mob = m.eval("""(() => {
      const boxH = (el) => Math.round(el.getBoundingClientRect().height);
      const boxW = (el) => Math.round(el.getBoundingClientRect().width);
      const selTarget = (id) => {
        const s = document.getElementById(id);
        const trig = s.closest('.lyra-select')?.querySelector('.select-trigger');
        return trig && trig.getBoundingClientRect().height > 0 ? trig : s;
      };
      return {
        cfgH: boxH(document.querySelector('#senate-control .conn-cfg-btn')),
        wakeH: boxH(document.querySelector('#senate-control .wake-btn')),
        searchH: boxH(document.getElementById('ac-search')),
        hostSelH: boxH(selTarget('ac-host')),
        stateSelH: boxH(selTarget('ac-state')),
        attH: boxH(document.getElementById('ac-attention')),
        chipX_w: boxW(document.getElementById('control-clear-host')),
        chipX_h: boxH(document.getElementById('control-clear-host')),
        backH: boxH(document.getElementById('control-back-connectors')),
        overflow: document.getElementById('senate-control').scrollWidth > document.getElementById('senate-control').clientWidth + 1,
        filtersOverflow: document.getElementById('control-filters').scrollWidth > document.getElementById('control-filters').clientWidth + 1,
        pageOverflow: document.documentElement.scrollWidth > window.innerWidth + 1,
      };
    })()""")
    self.assertGreaterEqual(mob['cfgH'], 44, mob)
    self.assertGreaterEqual(mob['wakeH'], 44, mob)
    self.assertGreaterEqual(mob['searchH'], 44, mob)
    self.assertLessEqual(mob['searchH'], 56, mob)
    self.assertGreaterEqual(mob['hostSelH'], 44, mob)
    self.assertGreaterEqual(mob['stateSelH'], 44, mob)
    self.assertGreaterEqual(mob['attH'], 44, mob)
    self.assertGreaterEqual(mob['chipX_w'], 44, mob)
    self.assertGreaterEqual(mob['chipX_h'], 44, mob)
    self.assertGreaterEqual(mob['backH'], 44, mob)
    self.assertFalse(mob['overflow'], mob)
    self.assertFalse(mob['filtersOverflow'], mob)
    self.assertFalse(mob['pageOverflow'], mob)

    # Empty-state "Clear filters" button on phone is also >= 44px.
    m.eval("""(() => {
      const inp = document.getElementById('ac-search');
      inp.value = 'zz-no-match-phone-371';
      inp.dispatchEvent(new Event('input', { bubbles: true }));
    })()""")
    m.wait_for("!!document.querySelector('#senate-control .control-empty button')", timeout=4)
    empty_h = m.eval("Math.round(document.querySelector('#senate-control .control-empty button').getBoundingClientRect().height)")
    self.assertGreaterEqual(empty_h, 44)
    self.assertEqual([e for e in m.console_problems() if 'favicon' not in e], [])

  def test_r2_typed_host_keys_and_control_focus_persistence(self):
    # Remove default seeded legatus presence so only our explicit hosts appear.
    with self.board.app.db.tx() as tx:
      tx.execute("UPDATE presence SET connector='mcp', connector_release=NULL")

    # Seed Legatus hosts literally named "mcp" and "all" alongside a Remote MCP seat.
    s_mcp_host = self._join_seat('leg-mcp-1', 'Legatus MCP Host Agent', host='mcp')
    snap_m, fp_m, hfp_m, _ = _sample_v1_snapshot()
    self._checkin(s_mcp_host, release=self.cur_rel, caps={**self.cur_caps, 'host_config_v1': True},
                  host_config=snap_m, fp=fp_m, hfp=hfp_m)

    s_all_host = self._join_seat('leg-all-1', 'Legatus All Host Agent', host='all')
    snap_a, fp_a, hfp_a, _ = _sample_v1_snapshot(changed_since_load=True)
    self._checkin(s_all_host, release=self.cur_rel, caps={**self.cur_caps, 'host_config_v1': True},
                  host_config=snap_a, fp=fp_a, hfp=hfp_a)

    s_remote = self._join_seat('rmcp-solo', 'Remote MCP Solo', host='', connector='mcp')
    self._checkin(s_remote, host='', connector='mcp')

    c = self._open_senate(1440, 900, 'light')
    c.wait_for("document.querySelectorAll('#connectors .conn-card').length === 2", timeout=10)

    # 1. Verify typed #ac-host option values separate sentinels from Legatus hosts literally named 'mcp' and 'all'.
    opts = c.eval("[...document.getElementById('ac-host').options].map(o => [o.value, o.textContent])")
    opt_vals = [v for v, _ in opts]
    self.assertIn('all', opt_vals)
    self.assertIn('host:mcp', opt_vals)
    self.assertIn('host:all', opt_vals)
    self.assertIn('type:mcp', opt_vals)

    # Cross-link from Legatus host "mcp" card -> strictly matches ONLY the Legatus "mcp" seat (not Remote MCP!).
    self.board_click(c, '#connectors .conn-card[data-host="mcp"] .conn-view-btn')
    c.wait_for("document.querySelectorAll('#senate-control .control-row').length === 1", timeout=6)
    mcp_host_row = c.eval("""(() => {
      const r = document.querySelector('#senate-control .control-row');
      return { id: r.dataset.agentId, host: r.dataset.host, sel: document.getElementById('ac-host').value,
               ctx: document.getElementById('control-ctx').textContent };
    })()""")
    self.assertEqual(mcp_host_row['id'], str(s_mcp_host.pid))
    self.assertEqual(mcp_host_row['host'], 'host:mcp')
    self.assertEqual(mcp_host_row['sel'], 'host:mcp')
    self.assertIn('Host: mcp', mcp_host_row['ctx'])

    # 2. Focus persistence across held live refresh for #control-clear-host and #control-back-connectors.
    for btn_id in ('control-clear-host', 'control-back-connectors'):
      c.eval(f"document.getElementById({json.dumps(btn_id)}).focus()")
      self.assertEqual(c.eval("document.activeElement?.id"), btn_id)
      c.eval("LyraSpend.refreshSenate(true)")
      c.wait_for("document.querySelector('#connectors .conn-refresh')?.getAttribute('aria-disabled') === 'false'", timeout=8)
      self.assertEqual(c.eval("document.activeElement?.id"), btn_id, f'focus lost from #{btn_id} on refresh')

    # Cross-link from Legatus host "all" card -> strictly matches ONLY the Legatus "all" seat (not all agents!).
    self.board_click(c, '#connectors .conn-card[data-host="all"] .conn-view-btn')
    c.wait_for(f"document.querySelector('#senate-control .control-row')?.dataset.agentId === '{s_all_host.pid}'"
               " && document.querySelectorAll('#senate-control .control-row').length === 1", timeout=6)
    self.assertEqual(c.eval("document.getElementById('ac-host').value"), 'host:all')
    self.assertEqual(c.eval("document.querySelector('#senate-control .control-row').dataset.host"), 'host:all')

    # Select 'type:mcp' -> matches ONLY Remote MCP seats, excluding Legatus host 'mcp' and 'all'.
    c.eval("""(() => {
      const sel = document.getElementById('ac-host');
      sel.value = 'type:mcp';
      sel.dispatchEvent(new Event('change', { bubbles: true }));
    })()""")
    c.wait_for("document.querySelectorAll('#senate-control .control-row').length >= 1"
               " && [...document.querySelectorAll('#senate-control .control-row')].every(r => r.dataset.host === 'type:mcp')", timeout=6)
    shown_ids = c.eval("[...document.querySelectorAll('#senate-control .control-row')].map(r => r.dataset.agentId)")
    self.assertIn(str(s_remote.pid), shown_ids)
    self.assertNotIn(str(s_mcp_host.pid), shown_ids)
    self.assertNotIn(str(s_all_host.pid), shown_ids)

    # 3. Focus persistence on empty-state "Clear filters" button across held live refresh.
    c.eval("""(() => {
      const inp = document.getElementById('ac-search');
      inp.value = 'zz-no-match-371-r2';
      inp.dispatchEvent(new Event('input', { bubbles: true }));
    })()""")
    c.wait_for("!!document.querySelector('#senate-control .control-empty button')", timeout=4)
    c.eval("document.querySelector('#senate-control .control-empty button').focus()")
    c.eval("LyraSpend.refreshSenate(true)")
    c.wait_for("document.querySelector('#connectors .conn-refresh')?.getAttribute('aria-disabled') === 'false'", timeout=8)
    self.assertTrue(c.eval("document.activeElement === document.querySelector('#senate-control .control-empty button')"),
                    'focus must stay on empty-state Clear filters button across refresh')

    # 4. Disappearing row (1 -> 0 matches on refresh) falls back to #ac-search for BOTH .conn-cfg-btn and .wake-btn.
    # Legatus host "all" agent currently has cfgState='stale'. Filter to host:all + state='stale' (1 match).
    self.board_click(c, '#senate-control .control-empty button')
    c.eval("""(() => {
      const hs = document.getElementById('ac-host'); hs.value = 'host:all'; hs.dispatchEvent(new Event('change', { bubbles: true }));
      const ss = document.getElementById('ac-state'); ss.value = 'stale'; ss.dispatchEvent(new Event('change', { bubbles: true }));
    })()""")
    c.wait_for(f"document.querySelectorAll('#senate-control .control-row').length === 1"
               f" && document.querySelector('#senate-control .control-row')?.dataset.agentId === '{s_all_host.pid}'", timeout=6)
    # First: focus .conn-cfg-btn, transition server snapshot stale -> current so refresh drops 1 -> 0!
    c.eval(f"document.querySelector('#senate-control .control-row[data-agent-id=\"{s_all_host.pid}\"] .conn-cfg-btn').focus()")
    snap_cur, fp_cur, hfp_cur, _ = _sample_v1_snapshot(changed_since_load=False)
    self._checkin(s_all_host, release=self.cur_rel, caps={**self.cur_caps, 'host_config_v1': True},
                  host_config=snap_cur, fp=fp_cur, hfp=hfp_cur)
    c.eval("LyraSpend.refreshSenate(true)")
    c.wait_for("!!document.querySelector('#senate-control .control-empty button')", timeout=8)
    self.assertEqual(c.eval("document.activeElement?.id"), 'ac-search', 'cfg-btn 1->0 disappearance must fall back to #ac-search')

    # Second: filter to host:all + state='current' (1 match), focus .wake-btn, transition current -> stale so refresh drops 1 -> 0!
    c.eval("""(() => {
      const ss = document.getElementById('ac-state'); ss.value = 'current'; ss.dispatchEvent(new Event('change', { bubbles: true }));
    })()""")
    c.wait_for(f"document.querySelectorAll('#senate-control .control-row').length === 1"
               f" && document.querySelector('#senate-control .control-row')?.dataset.agentId === '{s_all_host.pid}'", timeout=6)
    c.eval(f"document.querySelector('#senate-control .control-row[data-agent-id=\"{s_all_host.pid}\"] .wake-btn').focus()")
    self._checkin(s_all_host, release=self.cur_rel, caps={**self.cur_caps, 'host_config_v1': True},
                  host_config=snap_a, fp=fp_a, hfp=hfp_a)
    c.eval("LyraSpend.refreshSenate(true)")
    c.wait_for("!!document.querySelector('#senate-control .control-empty button')", timeout=8)
    self.assertEqual(c.eval("document.activeElement?.id"), 'ac-search', 'wake-btn 1->0 disappearance must fall back to #ac-search')

    # 5. Connectors empty-state ("Show all hosts") phone 44px touch target check when 0 hosts need attention.
    # Make both hosts healthy/current so Needs attention yields empty state.
    self._checkin(s_all_host, release=self.cur_rel, caps={**self.cur_caps, 'host_config_v1': True},
                  host_config=snap_cur, fp=fp_cur, hfp=hfp_cur)
    mp = self._open_senate(390, 844, 'light')
    mp.wait_for("document.querySelectorAll('#connectors .conn-card').length === 2", timeout=10)
    self.board_click(mp, '#connectors .conn-att-toggle')
    mp.wait_for("!!document.querySelector('#connectors .conn-empty button')", timeout=4)
    conn_empty_h = mp.eval("Math.round(document.querySelector('#connectors .conn-empty button').getBoundingClientRect().height)")
    self.assertGreaterEqual(conn_empty_h, 44)
    self.assertEqual([e for e in c.console_problems() if 'favicon' not in e], [])
    self.assertEqual([e for e in mp.console_problems() if 'favicon' not in e], [])

  def test_api_spend_pagination_and_seat_chips(self):
    # Seed 12 API pools (10 USD + 2 CNY) with multiple seats per pool and usage on both Page 1 and Page 2.
    now = time.time()
    pool_ids = []
    for i in range(1, 13):
      is_cny = i > 10
      provider = 'deepseek' if is_cny else 'anthropic'
      key = f'{i:032x}'
      s1 = self._join_seat(f'sp{i:02d}a', f'Pool{i:02d} Alpha', host=f'sp-host-{i:02d}', provider=provider)
      s2 = self._join_seat(f'sp{i:02d}b', f'Pool{i:02d} Beta', host=f'sp-host-{i:02d}', provider=provider)
      for seat in (s1, s2):
        self._checkin(seat, release=self.cur_rel, caps={**self.cur_caps, 'usage_ledger': True},
                      billing_mode='api', api_account={'provider': provider, 'key': key})
      pid = self.board.app.db.one('SELECT pool_id FROM principals WHERE id=?', (s1.pid,))['pool_id']
      pool_ids.append(pid)
      self.board.owner.call('PATCH', f'/api/v1/admin/pools/{pid}', {'name': f'API Pool {i:02d}'})
      if is_cny:
        self.board.owner.call('POST', f'/api/v1/billing/pools/{pid}/currency', {'currency': 'CNY'})
      # Ingest one priced turn on Pool 01 (USD) and Pool 12 (CNY, Page 2) to verify fleet-wide multi-currency totals!
      if i == 1:
        s1.call('POST', '/api/v1/usage/turns', {'rows': [{
          'turn_id': 't371-usd-1', 'model': 'claude-opus-4-6', 'provider': 'anthropic',
          'input_tokens': 100000, 'output_tokens': 20000, 'cost_usd': '1.25', 'cost_verified': True, 'finished_at': now - 60,
        }]})
      elif i == 12:
        s1.call('POST', '/api/v1/usage/turns', {'rows': [{
          'turn_id': 't371-cny-1', 'model': 'deepseek-chat', 'provider': 'deepseek',
          'input_tokens': 100000, 'output_tokens': 20000, 'cost_amount': '12.50', 'cost_currency': 'CNY',
          'cost_verified': True, 'finished_at': time.time() + 1,
        }]})
    # Task #435: a subscription seat has its own cost and a turn without usage; neither is API spend, on either page.
    sub = self._join_seat('submax', 'Sub Max', host='sub-host')
    self._checkin(sub, release=self.cur_rel, caps={**self.cur_caps, 'usage_ledger': True})
    sub.call('POST', '/api/v1/usage/turns', {'rows': [
      {'turn_id': 't435-sub-1', 'model': 'claude-opus-4-6', 'input_tokens': 9000, 'output_tokens': 900, 'cost_usd': '4321.00',
       'cost_verified': True, 'finished_at': now - 60},
      {'turn_id': 't435-sub-2', 'model': 'claude-opus-4-6', 'usage_missing': True, 'finished_at': now - 50}]})
    api_foot = 'This month, all API usage: CN¥12.50 · US$1.25. Each currency is kept apart; nothing is converted.'

    c = self._open_senate(1440, 900, 'light')
    c.wait_for("document.querySelectorAll('#api-spend .spend-row').length === 10"
               " && !!document.querySelector('#api-spend .spend-foot')", timeout=12)

    p1 = c.eval("""(() => {
      const sec = document.getElementById('api-spend');
      const rows = [...sec.querySelectorAll('.spend-row')];
      return {
        rowCount: rows.length,
        pagerText: sec.querySelector('#api-spend-pager')?.textContent || '',
        foot: sec.querySelector('.spend-foot')?.textContent || '',
        chips: rows.map((r) => r.querySelector('.spend-seats-chip')?.textContent.trim() || ''),
        hasDump: rows.some((r) => {
          const pop = r.querySelector('.spend-seats-pop');
          const list = r.querySelector('.spend-seats-list');
          return !pop || pop.open || (list && list.getBoundingClientRect().height > 0);
        }),
      };
    })()""")
    self.assertEqual(p1['rowCount'], 10)
    self.assertIn('1/2', p1['pagerText'])
    self.assertTrue(all(ch == '2 seats' for ch in p1['chips']), p1['chips'])
    self.assertFalse(p1['hasDump'])
    # Fleet-wide totals include BOTH Page 1 USD and Page 2 CNY!
    self.assertEqual(p1['foot'], api_foot)

    # Clicking the seat chip discloses seat names cleanly without opening Spend sheet, and survives BOTH live refresh & cached repaint with focus preserved.
    first_pool_id = c.eval("document.querySelector('#api-spend .spend-row:first-child').dataset.poolId")
    self.board_click(c, '#api-spend .spend-row:first-child .spend-seats-chip')
    c.wait_for("document.querySelector('#api-spend .spend-row:first-child .spend-seats-pop')?.open === true", timeout=4)
    self.assertFalse(c.eval("!!document.getElementById('spend-dialog')?.open"))
    c.eval("document.querySelector('#api-spend .spend-row:first-child summary.spend-seats-chip').focus()")
    # Live refresh preserves open disclosure + exact summary focus.
    c.eval("LyraSpend.refreshSenate(true)")
    c.wait_for("document.querySelector('#connectors .conn-refresh')?.getAttribute('aria-disabled') === 'false'", timeout=8)
    after_live_seats = c.eval(f"""(() => {{
      const row = document.querySelector('#api-spend .spend-row[data-pool-id="{first_pool_id}"]');
      const pop = row?.querySelector('.spend-seats-pop');
      const sum = row?.querySelector('summary.spend-seats-chip');
      return {{ open: !!pop?.open, focused: document.activeElement === sum }};
    }})()""")
    self.assertEqual(after_live_seats, {'open': True, 'focused': True})
    # Cached repaint also preserves open disclosure + exact summary focus.
    c.eval("LyraSpend.renderSenate(true)")
    after_cached_seats = c.eval(f"""(() => {{
      const row = document.querySelector('#api-spend .spend-row[data-pool-id="{first_pool_id}"]');
      const pop = row?.querySelector('.spend-seats-pop');
      const sum = row?.querySelector('summary.spend-seats-chip');
      return {{ open: !!pop?.open, focused: document.activeElement === sum }};
    }})()""")
    self.assertEqual(after_cached_seats, {'open': True, 'focused': True})
    # Focus on Spend sheet button survives BOTH live refresh & cached repaint while disclosure stays open.
    c.eval(f"document.querySelector('#api-spend .spend-row[data-pool-id=\"{first_pool_id}\"] > button').focus()")
    c.eval("LyraSpend.refreshSenate(true)")
    c.wait_for("document.querySelector('#connectors .conn-refresh')?.getAttribute('aria-disabled') === 'false'", timeout=8)
    after_live_btn = c.eval(f"""(() => {{
      const row = document.querySelector('#api-spend .spend-row[data-pool-id="{first_pool_id}"]');
      return {{ open: !!row?.querySelector('.spend-seats-pop')?.open, focused: document.activeElement === row?.querySelector(':scope > button') }};
    }})()""")
    self.assertEqual(after_live_btn, {'open': True, 'focused': True})
    c.eval("LyraSpend.renderSenate(true)")
    after_cached_btn = c.eval(f"""(() => {{
      const row = document.querySelector('#api-spend .spend-row[data-pool-id="{first_pool_id}"]');
      return {{ open: !!row?.querySelector('.spend-seats-pop')?.open, focused: document.activeElement === row?.querySelector(':scope > button') }};
    }})()""")
    self.assertEqual(after_cached_btn, {'open': True, 'focused': True})

    # Paginate to Page 2 -> 2 pools shown, fleet-wide totals still show BOTH currencies, Spend sheet opens!
    self.board_click(c, '#api-spend-pager [data-pager-dir="next"]')
    c.wait_for("document.querySelector('#api-spend-pager').textContent.includes('2/')"
               " && document.querySelectorAll('#api-spend .spend-row').length === 2", timeout=4)
    p2_foot = c.eval("document.querySelector('#api-spend .spend-foot').textContent")
    self.assertEqual(p2_foot, api_foot)
    self.board_click(c, '#api-spend .spend-row:last-child button')
    c.wait_for("document.getElementById('spend-dialog')?.open === true", timeout=8)
    self.assertEqual([e for e in c.console_problems() if 'favicon' not in e], [])

    # Phone 390x844 API spend touch targets (>= 44px on seat chip & Spend sheet button) and zero horizontal overflow.
    mp = self._open_senate(390, 844, 'dark')
    mp.wait_for("document.querySelectorAll('#api-spend .spend-row').length === 10", timeout=12)
    self.board_click(mp, '#api-spend .spend-row:first-child .spend-seats-chip')
    mp.wait_for("document.querySelector('#api-spend .spend-row:first-child .spend-seats-pop')?.open === true", timeout=4)
    mob_sp = mp.eval("""(() => {
      const chip = document.querySelector('#api-spend .spend-row:first-child .spend-seats-chip').getBoundingClientRect();
      const btn = document.querySelector('#api-spend .spend-row:first-child > button').getBoundingClientRect();
      const sec = document.getElementById('api-spend');
      return {
        chipW: Math.round(chip.width), chipH: Math.round(chip.height),
        btnW: Math.round(btn.width), btnH: Math.round(btn.height),
        secOverflow: sec.scrollWidth > sec.clientWidth + 1,
        pageOverflow: document.documentElement.scrollWidth > window.innerWidth + 1,
      };
    })()""")
    self.assertGreaterEqual(mob_sp['chipW'], 44, mob_sp)
    self.assertGreaterEqual(mob_sp['chipH'], 44, mob_sp)
    self.assertGreaterEqual(mob_sp['btnW'], 44, mob_sp)
    self.assertGreaterEqual(mob_sp['btnH'], 44, mob_sp)
    self.assertFalse(mob_sp['secOverflow'], mob_sp)
    self.assertFalse(mob_sp['pageOverflow'], mob_sp)
    self.assertEqual([e for e in mp.console_problems() if 'favicon' not in e], [])

  def test_api_spend_disclosure_survives_pre_toggle_repaints(self):
    # Seed 12 API pools (10 on Page 1, 2 on Page 2) to test pre-toggle repaint persistence
    # on Page 1 without disturbing expanded disclosures on Page 2.
    for i in range(1, 13):
      provider = 'deepseek' if i > 10 else 'anthropic'
      key = f'{100 + i:032x}'
      s1 = self._join_seat(f'sr{i:02d}a', f'Race{i:02d} Alpha', host=f'sr-host-{i:02d}', provider=provider)
      s2 = self._join_seat(f'sr{i:02d}b', f'Race{i:02d} Beta', host=f'sr-host-{i:02d}', provider=provider)
      for seat in (s1, s2):
        self._checkin(seat, release=self.cur_rel, caps={**self.cur_caps, 'usage_ledger': True},
                      billing_mode='api', api_account={'provider': provider, 'key': key})
      pid = self.board.app.db.one('SELECT pool_id FROM principals WHERE id=?', (s1.pid,))['pool_id']
      self.board.owner.call('PATCH', f'/api/v1/admin/pools/{pid}', {'name': f'Race Pool {i:02d}'})

    c = self._open_senate(1440, 900, 'light')
    c.wait_for("document.querySelectorAll('#api-spend .spend-row').length === 10", timeout=12)

    # Expand a pool on Page 2 first so we can assert Page 1 snapshots never clear other pages' entries.
    self.board_click(c, '#api-spend-pager [data-pager-dir="next"]')
    c.wait_for("document.querySelector('#api-spend-pager').textContent.includes('2/')"
               " && document.querySelectorAll('#api-spend .spend-row').length === 2", timeout=4)
    p2_pool_id = c.eval("document.querySelector('#api-spend .spend-row:first-child').dataset.poolId")
    self.board_click(c, '#api-spend .spend-row:first-child .spend-seats-chip')
    c.wait_for("document.querySelector('#api-spend .spend-row:first-child .spend-seats-pop')?.open === true", timeout=4)

    # Return to Page 1.
    self.board_click(c, '#api-spend-pager [data-pager-dir="prev"]')
    c.wait_for("document.querySelector('#api-spend-pager').textContent.includes('1/')"
               " && document.querySelectorAll('#api-spend .spend-row').length === 10", timeout=4)
    pid = c.eval("document.querySelector('#api-spend .spend-row:first-child').dataset.poolId")

    # Install a controllable fetch hold on /api/v1/billing/usage?period=month so live refreshSenate(true)
    # completes all real server HTTP reads and pauses right at res.json() resolution before renderSenate(true).
    c.eval("""(() => {
      const origFetch = window.fetch.bind(window);
      window.__spendHold = { arm: false, held: false, otherPending: 0, release: null };
      window.fetch = (...args) => {
        const url = typeof args[0] === 'string' ? args[0] : (args[0] && args[0].url) || '';
        const isMonth = url.includes('/api/v1/billing/usage?period=month');
        const isSibling = url.includes('/api/v1/admin/connectors') ||
          (url.includes('/api/v1/billing/usage?period=') && !isMonth);
        if (window.__spendHold.arm && isSibling) {
          window.__spendHold.otherPending++;
          return origFetch(...args).then(async (resp) => {
            const data = await resp.json();
            window.__spendHold.otherPending--;
            return { ok: resp.ok, status: resp.status, headers: resp.headers, json: () => Promise.resolve(data) };
          });
        }
        if (window.__spendHold.arm && isMonth) {
          return origFetch(...args).then(async (resp) => {
            const data = await resp.json();
            let rel;
            const heldJson = new Promise((resolve) => { rel = () => resolve(data); });
            window.__spendHold.held = true;
            window.__spendHold.release = () => {
              window.__spendHold.arm = false;
              window.__spendHold.held = false;
              window.__spendHold.release = null;
              rel();
            };
            return { ok: resp.ok, status: resp.status, headers: resp.headers, json: () => heldJson };
          });
        }
        return origFetch(...args);
      };
    })()""")

    def assert_state_and_subsequent_repaint(expected_open, label):
      # Wait two frames + macrotask turn so any queued detached <details> toggle events have fired.
      settled = c.eval(f"""new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(() => setTimeout(() => {{
        const row = document.querySelector('#api-spend .spend-row[data-pool-id="{pid}"]');
        const det = row?.querySelector('details.spend-seats-pop');
        const sum = row?.querySelector('summary.spend-seats-chip');
        resolve({{
          open: !!det?.open,
          tag: document.activeElement?.tagName || '',
          focused: document.activeElement === sum,
        }});
      }}, 30))))""")
      self.assertEqual(settled, {'open': expected_open, 'tag': 'SUMMARY', 'focused': True}, f'{label} after first repaint')

      # Subsequent repaint proves detached toggle events did not corrupt SEN.expandedSpendPools.
      c.eval("LyraSpend.renderSenate(true)")
      after_second = c.eval(f"""(() => {{
        const row = document.querySelector('#api-spend .spend-row[data-pool-id="{pid}"]');
        const det = row?.querySelector('details.spend-seats-pop');
        const sum = row?.querySelector('summary.spend-seats-chip');
        return {{
          open: !!det?.open,
          tag: document.activeElement?.tagName || '',
          focused: document.activeElement === sum,
        }};
      }})()""")
      self.assertEqual(after_second, {'open': expected_open, 'tag': 'SUMMARY', 'focused': True}, f'{label} after subsequent repaint')

    # 1. Live held-read release race BEFORE async toggle fires: test BOTH open (False->True) and close (True->False).
    for expected_open, phase_label in ((True, 'live-held-open'), (False, 'live-held-close')):
      c.eval("window.__spendHold.arm = true; window.__spendHold.held = false; window.__spendHold.otherPending = 0; void LyraSpend.refreshSenate(true); true;")
      c.wait_for("window.__spendHold.held === true && window.__spendHold.otherPending === 0", timeout=8)
      race = c.eval(f"""new Promise((resolve) => {{
        const row = document.querySelector('#api-spend .spend-row[data-pool-id="{pid}"]');
        const oldDet = row.querySelector('details.spend-seats-pop');
        const oldSum = row.querySelector('summary.spend-seats-chip');
        let toggleBeforeRepaint = false;
        let detachedToggleFired = false;
        oldDet.addEventListener('toggle', () => {{
          if (oldDet.isConnected) toggleBeforeRepaint = true;
          else detachedToggleFired = true;
        }});
        oldSum.focus();
        oldSum.click();
        // Release the held live refresh synchronously right after click (resolving in microtask before Chromium's async toggle task).
        const openSync = oldDet.open;
        window.__spendHold.release();
        // Wait for refreshSenate's microtask repaint and subsequent macrotask drain.
        setTimeout(() => {{
          const newDet = document.querySelector('#api-spend .spend-row[data-pool-id="{pid}"] details.spend-seats-pop');
          resolve({{
            openSync,
            replaced: newDet !== oldDet,
            toggleBeforeRepaint,
            detachedToggleFired,
            openNow: !!newDet?.open,
          }});
        }}, 60);
      }})""")
      c.wait_for("document.querySelector('#connectors .conn-refresh')?.getAttribute('aria-disabled') === 'false'", timeout=8)
      self.assertEqual(race['openSync'], expected_open, f'{phase_label}: {race}')
      self.assertTrue(race['replaced'], f'{phase_label}: {race}')
      self.assertFalse(race['toggleBeforeRepaint'], f'{phase_label} must repaint before toggle fires: {race}')
      self.assertTrue(race['detachedToggleFired'], f'{phase_label} must exercise detached toggle guard: {race}')
      self.assertEqual(race['openNow'], expected_open, f'{phase_label}: {race}')
      assert_state_and_subsequent_repaint(expected_open, phase_label)

    # 2. Cached repaint triggered on the click's requestAnimationFrame: test BOTH open and close.
    for expected_open, phase_label in ((True, 'cached-raf-open'), (False, 'cached-raf-close')):
      c.eval(f"""(() => {{
        const row = document.querySelector('#api-spend .spend-row[data-pool-id="{pid}"]');
        const oldDet = row.querySelector('details.spend-seats-pop');
        const sum = row.querySelector('summary.spend-seats-chip');
        window.__rafRace = {{ oldDet, done: false }};
        sum.addEventListener('click', () => {{
          requestAnimationFrame(() => {{
            LyraSpend.renderSenate(true);
            window.__rafRace.done = true;
          }});
        }}, {{ once: true }});
        sum.focus();
      }})()""")
      self.board_click(c, f'#api-spend .spend-row[data-pool-id="{pid}"] summary.spend-seats-chip')
      c.wait_for("window.__rafRace && window.__rafRace.done === true", timeout=4)
      self.assertTrue(c.eval(f"document.querySelector('#api-spend .spend-row[data-pool-id=\"{pid}\"] details.spend-seats-pop') !== window.__rafRace.oldDet"))
      assert_state_and_subsequent_repaint(expected_open, phase_label)

    # 3. Cached repaint strictly before toggle fires (microtask right after click) for BOTH open and close.
    for expected_open, phase_label in ((True, 'cached-pretoggle-open'), (False, 'cached-pretoggle-close')):
      pre = c.eval(f"""new Promise((resolve) => {{
        const row = document.querySelector('#api-spend .spend-row[data-pool-id="{pid}"]');
        const oldDet = row.querySelector('details.spend-seats-pop');
        const sum = row.querySelector('summary.spend-seats-chip');
        let toggleBeforeRepaint = false;
        oldDet.addEventListener('toggle', () => {{
          if (oldDet.isConnected) toggleBeforeRepaint = true;
        }});
        sum.focus();
        sum.click();
        Promise.resolve().then(() => {{
          LyraSpend.renderSenate(true);
          const newDet = document.querySelector('#api-spend .spend-row[data-pool-id="{pid}"] details.spend-seats-pop');
          resolve({{
            replaced: newDet !== oldDet,
            toggleBeforeRepaint,
            openNow: !!newDet?.open,
          }});
        }});
      }})""")
      self.assertTrue(pre['replaced'], f'{phase_label}: {pre}')
      self.assertFalse(pre['toggleBeforeRepaint'], f'{phase_label} must repaint before toggle fires: {pre}')
      self.assertEqual(pre['openNow'], expected_open, f'{phase_label}: {pre}')
      assert_state_and_subsequent_repaint(expected_open, phase_label)

    # 3b. Verify detached <details> toggle cannot corrupt SEN.expandedSpendPools even when the replacement
    # disclosure is flipped to the opposite state before the detached node's queued toggle fires.
    anti_corrupt = c.eval(f"""new Promise((resolve) => {{
      const row = document.querySelector('#api-spend .spend-row[data-pool-id="{pid}"]');
      const oldDet = row.querySelector('details.spend-seats-pop');
      const oldSum = row.querySelector('summary.spend-seats-chip');
      let detachedFired = false;
      oldDet.addEventListener('toggle', () => {{
        if (!oldDet.isConnected) detachedFired = true;
      }});
      oldSum.focus();
      oldSum.click(); // oldDet.open: false -> true, queues detached toggle with oldDet.open === true
      Promise.resolve().then(() => {{
        LyraSpend.renderSenate(true); // replaces oldDet with newDet (open=true)
        const newSum = document.querySelector('#api-spend .spend-row[data-pool-id="{pid}"] summary.spend-seats-chip');
        newSum.focus();
        newSum.click(); // newDet.open: true -> false before oldDet's toggle fires
        setTimeout(() => {{
          LyraSpend.renderSenate(true);
          const finalRow = document.querySelector('#api-spend .spend-row[data-pool-id="{pid}"]');
          const finalDet = finalRow?.querySelector('details.spend-seats-pop');
          const finalSum = finalRow?.querySelector('summary.spend-seats-chip');
          resolve({{
            detachedFired,
            open: !!finalDet?.open,
            tag: document.activeElement?.tagName || '',
            focused: document.activeElement === finalSum,
          }});
        }}, 60);
      }});
    }})""")
    self.assertEqual(anti_corrupt, {'detachedFired': True, 'open': False, 'tag': 'SUMMARY', 'focused': True}, anti_corrupt)

    # 4. Page 2's previously expanded disclosure survived all Page 1 snapshots and repaints intact.
    self.board_click(c, '#api-spend-pager [data-pager-dir="next"]')
    c.wait_for("document.querySelector('#api-spend-pager').textContent.includes('2/')"
               " && document.querySelectorAll('#api-spend .spend-row').length === 2", timeout=4)
    self.assertTrue(c.eval(f"document.querySelector('#api-spend .spend-row[data-pool-id=\"{p2_pool_id}\"] details.spend-seats-pop')?.open === true"))
    self.assertEqual([e for e in c.console_problems() if 'favicon' not in e], [])


if __name__ == '__main__':
  unittest.main()
