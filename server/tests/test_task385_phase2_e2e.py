"""Headless Chrome E2E tests for Task #385 Phase 2 Track A (Mobile Senate & API Spend).

Verifies (strictly synthetic fixtures, zero real data):
  1. Sticky mobile Senate rail & scroll-spy scoping:
     - --gov-nav-h and scroll-padding-top apply strictly to #pane-senate (no scroll-margin-top),
       and #pane-guests is untouched.
     - Clicking rail links lands section headings cleanly below sticky #pane-senate .gov-nav.
  2. Mobile Agent control (< 640px, 390x844 light/dark, 320x640, and 639<->640px resize seam):
     - Single-row Search ('Search agents') + Filters trigger ('Filters' / 'Filters · N') + muted #control-count.
     - Drawer closed by default, opens on click, Escape closes and returns focus to #ac-filters-toggle.
     - One DOM switching role="list"/"listitem" (aria-labelledby, zero nested role="cell") < 640px
       and table/row/cell + desktop placeholder >= 640px.
     - Wake stays .ghost (never .primary) with 34px ::before face inside transparent >= 44x44px hit box.
     - Config drops .pill, keeps explicit visible 'Config' label and ok/warn/bad/default tones on 28px ::before face
       inside transparent >= 44x44px hit box, and Remote MCP shows passive '—'.
     - Single-line ellipsized muted monospace wake target, zero dangling literal '·' between Activity & Consumer,
       >= 4 complete readable rows in 390x844 view, zero horizontal overflow at 320x640 and 390x844,
       and focus persistence on .wake-btn / .conn-cfg-btn across refresh.
  3. Mobile API spend (< 640px, 390x844 light/dark, 320x640):
     - Non-empty <summary.spend-seats-chip> (28px ::before face / >= 44x44px hit box) and .ghost 'Spend sheet'
       (34px ::before face / >= 44x44px hit box) with zero overlap; details[open] never collides with button.
     - Zero-seat pool displays passive '0 seats' once in bottom slot (height <= 24px, not a 44x44 button).
     - Stacked mixed currencies, '~' estimates, single 'Reconciled to ...' pill, 'Near cap', and unpriced gaps.
  4. Adopter hygiene & desktop (1440x900 light/dark) invariance:
     - Computed position/display on converted .ctl-face/.ctl-seg controls (incl. .cleanup-x position: absolute).
     - Transparent outer box across rest/hover/pressed/expanded states.
     - ::before :focus-visible ring with >= 2px clearance inside clipping ancestors.
     - Zero console/JS/CSP errors across all runs.
"""
import json
import os
from pathlib import Path
import sys
import time
import unittest

TESTS_DIR = Path(__file__).resolve().parent
for _p in (TESTS_DIR.parent, TESTS_DIR, TESTS_DIR / 'js'):
  if str(_p) not in sys.path:
    sys.path.insert(0, str(_p))

from cdp import CHROME_REQUIRED, Chrome, find_chrome  # noqa: E402
from lyra_server import billing  # noqa: E402
from qa_board import Http, QAProxy, SeededBoard  # noqa: E402
import test_board_e2e as board_e2e  # noqa: E402
from test_task371_host_summary import _sample_v1_snapshot  # noqa: E402


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task385Phase2MobileSenateE2E(unittest.TestCase):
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
    self.cur_rel = {
      'tag': manifest['target_tag'],
      'legatus_tree': manifest['legatus_tree'],
      'protocol': manifest['min_protocol'],
    }
    self.cur_caps = {cap: True for cap in manifest['recommended_capabilities']}
    self.seats = {}

  def _join_seat(self, handle, display_name, *, host='syn-01', connector='legatus', provider='anthropic'):
    inv = self.board.owner.call('POST', '/api/v1/admin/invites', {'display_name': display_name, 'handle': handle})
    cli = Http(self.board.base)
    joined = cli.call('POST', '/api/v1/join', {
      'invite_code': inv['code'],
      'client_key': f'qa385p2-{handle}-client-key-0123',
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
      'instance_id': f'qa385p2-{cli.handle}',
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

  def _set_wake(self, cli, kind='tmux', target='syn-session:very-long-window-name-for-ellipsis-check'):
    cli.call('PUT', '/api/v1/me/control', {'wake_kind': kind, 'wake_target': target})

  def _open_senate(self, width, height, theme='light', mobile=None):
    use_mobile = (width < 960) if mobile is None else mobile
    c = Chrome().open_page(width, height, mobile=use_mobile)
    self.addCleanup(c.close)
    c.send('Emulation.setEmulatedMedia', {
      'features': [
        {'name': 'prefers-color-scheme', 'value': theme},
        {'name': 'pointer', 'value': 'coarse' if use_mobile else 'fine'},
        {'name': 'hover', 'value': 'none' if use_mobile else 'hover'},
      ],
    })
    c.navigate(self.proxy.base + '/')
    c.wait_for("document.querySelectorAll('#roster .agent').length >= 5", timeout=15)
    self.board_click(c, '.tab[data-tab="senate"]')
    c.wait_for("document.querySelectorAll('#gov-nav-list .gov-nav-group').length === 5"
               " && document.querySelector('#connectors .conn-refresh')?.getAttribute('aria-disabled') === 'false'", timeout=15)
    c.send('DOM.enable')
    c.send('CSS.enable')
    return c

  def _force_pseudo(self, c, selector, states):
    root_id = c.send('DOM.getDocument', {'depth': 0})['root']['nodeId']
    nid = c.send('DOM.querySelector', {'nodeId': root_id, 'selector': selector})['nodeId']
    self.assertGreater(nid, 0, f'selector not found: {selector}')
    c.send('CSS.forcePseudoState', {'nodeId': nid, 'forcedPseudoClasses': list(states)})
    c.eval("void document.body.offsetHeight; document.getAnimations({subtree:true}).forEach(a => { try { a.finish(); } catch (_) {} });")
    return nid

  def _seed_control_agents(self):
    with self.board.app.db.tx() as tx:
      tx.execute("UPDATE presence SET connector='mcp', connector_release=NULL")
    # Leading 4 configured rows with long 2-line display names, 9-char handles + 6-char host chips,
    # including 'Not reported' and a short 'a:1' wake target alongside a long truncated target.
    # Current (ok, long truncated wake target)
    s_cur = self._join_seat('p2-alpha9', 'Synth Alpha Long Display Name One', host='node01')
    snap, fp, hfp, _ = _sample_v1_snapshot(changed_since_load=False)
    self._checkin(s_cur, release=self.cur_rel, caps={**self.cur_caps, 'host_config_v1': True},
                  host_config=snap, fp=fp, hfp=hfp)
    self._set_wake(s_cur, 'tmux', 'syn-alpha-session:window-01-extra-long-worker-pane-label')
    # Stale (warn, short wake target 'a:1')
    s_st = self._join_seat('p2-bravo9', 'Synth Beta Extended Worker Label Two', host='node02')
    snap_st, fp_st, hfp_st, _ = _sample_v1_snapshot(changed_since_load=True)
    self._checkin(s_st, release=self.cur_rel, caps={**self.cur_caps, 'host_config_v1': True},
                  host_config=snap_st, fp=fp_st, hfp=hfp_st)
    self._set_wake(s_st, 'tmux', 'a:1')
    # Invalid (bad)
    s_inv = self._join_seat('p2-charli', 'Synth Delta Secondary Runner Three', host='node03')
    self._checkin(s_inv, release=self.cur_rel, caps={**self.cur_caps, 'host_config_v1': True},
                  host_config={'broken': True})
    self._set_wake(s_inv, 'tmux', 'syn-gamma-session:window-03-runner')
    # Unreported (default)
    s_unrep = self._join_seat('p2-delta9', 'Synth Gamma Auxiliary Node Four', host='node04')
    self._checkin(s_unrep, release=self.cur_rel, caps={**self.cur_caps, 'host_config_v1': True})
    self._set_wake(s_unrep, 'tmux', 'syn-delta-session:window-04-node')
    # Quarantined (guest_quarantined pill alongside Config button)
    s_quar = self._join_seat('p2-quarn9', 'Synth Quarantined Zeta Node', host='node05')
    snap_q, _, hfp_q, _ = _sample_v1_snapshot(changed_since_load=False)
    snap_q['guest_isolation']['guest_quarantined'] = True
    body_q = {k: v for k, v in snap_q.items() if k not in ('fingerprint', 'host_fingerprint')}
    from test_task369_host_config import _short_fp
    fp_q = _short_fp(body_q)
    snap_q['fingerprint'] = fp_q
    self._checkin(s_quar, release=self.cur_rel, caps={**self.cur_caps, 'host_config_v1': True},
                  host_config=snap_q, fp=fp_q, hfp=hfp_q)
    self._set_wake(s_quar, 'tmux', 'syn-quar-session:pane-1')
    # Offline · last known
    s_off = self._join_seat('p2-offln9', 'Synth Offline Eta Node', host='node06')
    snap_off, fp_off, hfp_off, _ = _sample_v1_snapshot(changed_since_load=False)
    self._checkin(s_off, release=self.cur_rel, caps={**self.cur_caps, 'host_config_v1': True},
                  host_config=snap_off, fp=fp_off, hfp=hfp_off)
    self._set_wake(s_off, 'tmux', 'syn-off-session:window-06-stacked-offline-target-lbl')
    with self.board.app.db.tx() as tx:
      tx.execute('UPDATE presence SET online=0 WHERE principal_id=?', (s_off.pid,))
    # Remote MCP (passive '—', sorted after configured agents)
    s_mcp = self._join_seat('p2-mcp', 'Synth Z Remote MCP', host='', connector='mcp')
    self._checkin(s_mcp, host='', connector='mcp')
    return {'cur': s_cur, 'stale': s_st, 'inv': s_inv, 'unrep': s_unrep, 'quar': s_quar, 'off': s_off, 'mcp': s_mcp}

  def _seed_spend_pools(self):
    now = time.time()
    # Pool 1: active multi-seat USD pool with Near cap + unpriced turn + estimate
    s1a = self._join_seat('p2-sp1a', 'Spend Alpha One', host='sp-01', provider='anthropic')
    s1b = self._join_seat('p2-sp1b', 'Spend Alpha Two', host='sp-01', provider='anthropic')
    for s in (s1a, s1b):
      self._checkin(s, release=self.cur_rel, caps={**self.cur_caps, 'usage_ledger': True},
                    billing_mode='api', api_account={'provider': 'anthropic', 'key': 'a' * 32})
    p1 = self.board.app.db.one('SELECT pool_id FROM principals WHERE id=?', (s1a.pid,))['pool_id']
    self.board.owner.call('PATCH', f'/api/v1/admin/pools/{p1}', {'name': 'Synthetic Near Cap Pool'})
    self.board.owner.call('PATCH', f'/api/v1/billing/pools/{p1}', {'monthly_cap_usd': '10.00'})
    s1a.call('POST', '/api/v1/usage/turns', {'rows': [
      {'turn_id': 'p2-t1', 'model': 'claude-opus-4-6', 'provider': 'anthropic',
       'input_tokens': 200000, 'output_tokens': 50000, 'cost_usd': '8.50', 'cost_verified': False, 'finished_at': now - 120},
      {'turn_id': 'p2-t2', 'model': 'unknown-synth-model', 'provider': 'anthropic',
       'input_tokens': 5000, 'output_tokens': 1000, 'cost_verified': False, 'finished_at': now - 60},
    ]})

    # Pool 2: reconciled USD pool
    s2 = self._join_seat('p2-sp2', 'Spend Beta One', host='sp-02', provider='openai')
    self._checkin(s2, release=self.cur_rel, caps={**self.cur_caps, 'usage_ledger': True},
                  billing_mode='api', api_account={'provider': 'openai', 'key': 'b' * 32})
    p2 = self.board.app.db.one('SELECT pool_id FROM principals WHERE id=?', (s2.pid,))['pool_id']
    self.board.owner.call('PATCH', f'/api/v1/admin/pools/{p2}', {'name': 'Synthetic Reconciled Pool'})
    s2.call('POST', '/api/v1/usage/turns', {'rows': [
      {'turn_id': 'p2-t3', 'model': 'gpt-5', 'provider': 'openai',
       'input_tokens': 100000, 'output_tokens': 20000, 'cost_usd': '4.50',
       'cost_verified': True, 'finished_at': now - 30},
    ]})
    self.board.owner.call('POST', '/api/v1/billing/reconciliations', {
      'pool_id': p2,
      'period_start': billing.utc_month_start(now),
      'period_end': now - 10,
      'official_usd': '5.00',
      'note': 'Synthetic statement',
      'idempotency_key': f'p2-rec-{int(now * 1000)}',
    })

    return p1, p2, 9999

  def test_01_sticky_nav_and_scroll_spy_scoped_to_senate(self):
    self._seed_control_agents()
    self._seed_spend_pools()
    c = self._open_senate(390, 844, 'light')
    c.wait_for("document.querySelectorAll('#senate-control .control-row').length >= 1", timeout=10)

    # Senate gets --gov-nav-h and scroll-padding-top only (no scroll-margin-top on sections/headings).
    sen_info = c.eval("""(() => {
      const pane = document.getElementById('pane-senate');
      const nav = document.getElementById('gov-nav');
      const sec = document.getElementById('control-title').closest('section');
      const h2 = document.getElementById('control-title');
      return {
        navVar: pane.style.getPropertyValue('--gov-nav-h'),
        scrollPadTop: getComputedStyle(pane).scrollPaddingTop,
        secScrollMarginTop: getComputedStyle(sec).scrollMarginTop,
        h2ScrollMarginTop: getComputedStyle(h2).scrollMarginTop,
        navBorderBot: getComputedStyle(nav).borderBottomWidth,
      };
    })()""")
    self.assertTrue(sen_info['navVar'].endswith('px'), sen_info)
    self.assertEqual(sen_info['scrollPadTop'], sen_info['navVar'], sen_info)
    self.assertEqual(sen_info['secScrollMarginTop'], '0px', sen_info)
    self.assertEqual(sen_info['h2ScrollMarginTop'], '0px', sen_info)
    self.assertEqual(sen_info['navBorderBot'], '1px', sen_info)

    # Clicking rail links lands section heading cleanly below sticky #pane-senate .gov-nav.
    for sec_id in ('control-title', 'api-spend-title'):
      c.eval(f"document.querySelector('#pane-senate .gov-link[data-section=\"{sec_id}\"]')?.scrollIntoView({{ inline: 'center', block: 'nearest' }})")
      self.board_click(c, f'#pane-senate .gov-link[data-section="{sec_id}"]')
      c.wait_for(f"""(() => {{
        const nav = document.querySelector('#pane-senate .gov-nav').getBoundingClientRect();
        const el = document.getElementById({json.dumps(sec_id)}).getBoundingClientRect();
        return el.top >= nav.bottom - 1 && el.top <= nav.bottom + 40;
      }})()""", timeout=6)

    # Guests pane MUST remain untouched (no --gov-nav-h).
    self.board_click(c, '.tab[data-tab="guests"]')
    c.wait_for("!document.getElementById('pane-guests').hidden", timeout=8)
    guest_var = c.eval("document.getElementById('pane-guests').style.getPropertyValue('--gov-nav-h')")
    self.assertEqual(guest_var, '')
    self.assertEqual([e for e in c.console_problems() if 'favicon' not in e], [])

  def test_02_mobile_agent_control_and_resize_seam(self):
    seats = self._seed_control_agents()
    for width, height, theme in ((390, 844, 'light'), (390, 844, 'dark'), (360, 800, 'light'), (320, 640, 'light')):
      with self.subTest(width=width, theme=theme):
        c = self._open_senate(width, height, theme)
        c.wait_for("document.querySelectorAll('#senate-control .control-row').length >= 1", timeout=12)
        c.eval("""(() => {
          const inp = document.getElementById('ac-search');
          inp.value = 'Synth';
          inp.dispatchEvent(new Event('input', { bubbles: true }));
        })()""")
        c.wait_for("document.querySelectorAll('#senate-control .conn-cfg-btn').length === 6"
                   " && document.querySelectorAll('#senate-control .control-row').length === 7", timeout=12)

        # Toolbar: single-row Search + Filters trigger + compact #control-count; drawer closed.
        tb = c.eval("""(() => {
          const srch = document.getElementById('ac-search');
          const tog = document.getElementById('ac-filters-toggle');
          const cnt = document.getElementById('control-count');
          const drw = document.getElementById('ac-filters-drawer');
          const sr = srch.getBoundingClientRect();
          const tr = tog.getBoundingClientRect();
          const cr = cnt.getBoundingClientRect();
          const scs = getComputedStyle(srch);
          const ctx2d = document.createElement('canvas').getContext('2d');
          ctx2d.font = `${scs.fontWeight} ${scs.fontSize} ${scs.fontFamily}`;
          const phW = ctx2d.measureText(srch.placeholder).width;
          const srchInnerW = srch.clientWidth - parseFloat(scs.paddingLeft) - parseFloat(scs.paddingRight);
          const cntRange = document.createRange();
          cntRange.selectNodeContents(cnt);
          return {
            placeholder: srch.placeholder,
            phW: Math.round(phW * 10) / 10,
            srchInnerW: Math.round(srchInnerW * 10) / 10,
            togText: tog.textContent.trim(),
            togExp: tog.getAttribute('aria-expanded'),
            drawerOpen: drw.classList.contains('is-open'),
            sameRow: Math.abs((sr.top + sr.height / 2) - (tr.top + tr.height / 2)) <= 6
              && Math.abs((sr.top + sr.height / 2) - (cr.top + cr.height / 2)) <= 6,
            countVisible: cr.width > 0 && cr.height > 0,
            countText: cnt.textContent.trim(),
            countAria: cnt.getAttribute('aria-label') || '',
            countLines: cntRange.getClientRects().length,
            filtersOverflow: document.getElementById('control-filters').scrollWidth > document.getElementById('control-filters').clientWidth + 1,
            pageOverflow: document.documentElement.scrollWidth > window.innerWidth + 1,
          };
        })()""")
        self.assertEqual(tb['placeholder'], 'Search agents', tb)
        self.assertEqual(tb['togText'], 'Filters', tb)
        self.assertEqual(tb['togExp'], 'false', tb)
        self.assertFalse(tb['drawerOpen'], tb)
        self.assertTrue(tb['countVisible'], tb)
        self.assertRegex(tb['countText'], r'^\d+/\d+$', tb)
        self.assertIn('agents', tb['countAria'], tb)
        self.assertEqual(tb['countLines'], 1, tb)
        self.assertTrue(tb['sameRow'], tb)
        if width >= 390:
          self.assertLessEqual(tb['phW'], tb['srchInnerW'] + 0.5, tb)
        self.assertFalse(tb['filtersOverflow'], tb)
        self.assertFalse(tb['pageOverflow'], tb)

        # Pressing Escape immediately after opening Filters (focus still on toggle) closes drawer and keeps focus.
        self.board_click(c, '#ac-filters-toggle')
        c.wait_for("document.getElementById('ac-filters-drawer').classList.contains('is-open')", timeout=4)
        self.assertEqual(c.eval("document.activeElement?.id"), 'ac-filters-toggle')
        self.board_key(c, 'Escape', 27)
        c.wait_for("!document.getElementById('ac-filters-drawer').classList.contains('is-open')", timeout=4)
        self.assertEqual(c.eval("document.activeElement?.id"), 'ac-filters-toggle')

        # Open drawer: inspect Host & Config-state .select-trigger.ctl-face (34px painted face inside 44px transparent hit box).
        self.board_click(c, '#ac-filters-toggle')
        c.wait_for("document.getElementById('ac-filters-drawer').classList.contains('is-open')", timeout=4)
        sel_faces = c.eval("""(() => {
          return ['ac-host', 'ac-state'].map((id) => {
            const trig = document.getElementById(id).closest('.lyra-select')?.querySelector('.select-trigger');
            const cs = getComputedStyle(trig);
            const bef = getComputedStyle(trig, '::before');
            return {
              id,
              hasCtlFace: trig.classList.contains('ctl-face'),
              h: Math.round(trig.getBoundingClientRect().height * 10) / 10,
              bg: cs.backgroundColor,
              bdW: cs.borderTopWidth,
              befH: Math.round(parseFloat(bef.height) * 10) / 10,
              befBg: bef.backgroundColor,
            };
          });
        })()""")
        for sf in sel_faces:
          self.assertTrue(sf['hasCtlFace'], sf)
          self.assertGreaterEqual(sf['h'], 44.0, sf)
          self.assertEqual(sf['bg'], 'rgba(0, 0, 0, 0)', sf)
          self.assertEqual(sf['bdW'], '0px', sf)
          self.assertEqual(sf['befH'], 34.0, sf)
          self.assertNotEqual(sf['befBg'], 'rgba(0, 0, 0, 0)', sf)

        # Toggle Attention -> 'Filters · 1', press Escape -> drawer closes & focus returns to toggle.
        self.board_click(c, '#ac-attention')
        c.wait_for("document.getElementById('ac-filters-label').textContent.trim() === 'Filters · 1'", timeout=4)
        c.eval("document.getElementById('ac-attention').focus()")
        self.board_key(c, 'Escape', 27)
        c.wait_for("!document.getElementById('ac-filters-drawer').classList.contains('is-open')", timeout=4)
        self.assertEqual(c.eval("document.activeElement?.id"), 'ac-filters-toggle')
        # Clear Attention so all rows return for inspection.
        self.board_click(c, '#ac-filters-toggle')
        self.board_click(c, '#ac-attention')
        self.board_key(c, 'Escape', 27)
        c.wait_for("document.getElementById('ac-filters-label').textContent.trim() === 'Filters'", timeout=4)

        # Scroll Agent control into view and wait for settled scrollTop before inspecting pane bounds.
        c.eval("window.__landCheck = null;")
        self.board_click(c, '#pane-senate .gov-link[data-section="control-title"]')
        c.wait_for("""(() => {
          const pane = document.getElementById('pane-senate');
          const nav = pane.querySelector('.gov-nav').getBoundingClientRect();
          const el = document.getElementById('control-title').getBoundingClientRect();
          const inBand = el.top >= nav.bottom - 1 && el.top <= nav.bottom + 40;
          if (!inBand) { window.__landCheck = null; return false; }
          const now = performance.now();
          const st = pane.scrollTop;
          if (!window.__landCheck || Math.abs(st - window.__landCheck.st) >= 0.5) {
            window.__landCheck = { st, since: now };
            return false;
          }
          return (now - window.__landCheck.since) >= 160;
        })()""", timeout=6)
        c.wait_for("document.querySelectorAll('#senate-control .control-row').length >= 7", timeout=6)
        rows_info = c.eval("""(() => {
          const pane = document.getElementById('pane-senate').getBoundingClientRect();
          const nav = document.querySelector('#pane-senate .gov-nav').getBoundingClientRect();
          const box = document.getElementById('senate-control');
          const rows = [...box.querySelectorAll('.control-row')];
          const wakeTarget = box.querySelector('.control-row[data-agent-id] .wake-target');
          const cfgBtns = [...box.querySelectorAll('.conn-cfg-btn')];
          const wakeBtns = [...box.querySelectorAll('.wake-btn')];
          const collides = (a, b) => !(a.right <= b.left + 1 || b.right <= a.left + 1 || a.bottom <= b.top + 1 || b.bottom <= a.top + 1);
          const measureFace = (el) => {
            const r = el.getBoundingClientRect();
            const cs = getComputedStyle(el);
            const bef = getComputedStyle(el, '::before');
            return {
              w: Math.round(r.width), h: Math.round(r.height),
              bg: cs.backgroundColor, bd: cs.borderTopColor,
              befH: Math.round(parseFloat(bef.height) * 10) / 10,
              befBg: bef.backgroundColor,
              befBd: bef.borderTopColor,
            };
          };
          const configuredVisible = rows.filter((r) => {
            if (!r.querySelector('.conn-cfg-btn')) return false;
            const rr = r.getBoundingClientRect();
            return rr.top >= nav.bottom - 1 && rr.bottom <= pane.bottom + 1;
          }).length;
          let intraOverlap = false;
          for (const r of rows) {
            const els = [r.querySelector('.wake-btn'), r.querySelector('.wake-target-btn'), r.querySelector('.conn-cfg-btn')].filter(Boolean).map((e) => e.getBoundingClientRect());
            for (let i = 0; i < els.length; i++) {
              for (let j = i + 1; j < els.length; j++) {
                if (collides(els[i], els[j])) intraOverlap = true;
              }
            }
          }
          let adjOverlap = false;
          for (let i = 0; i + 1 < rows.length; i++) {
            const a = rows[i].querySelector('.wake-target-btn, .conn-cfg-btn');
            const b = rows[i + 1].querySelector('.wake-btn');
            if (a && b && collides(a.getBoundingClientRect(), b.getBoundingClientRect())) adjOverlap = true;
          }
          return {
            boxRole: box.getAttribute('role'),
            nestedCells: box.querySelectorAll('[role="cell"]').length,
            allListItem: rows.every((r) => {
              const id = r.getAttribute('aria-labelledby');
              return r.getAttribute('role') === 'listitem' && !!id && !!document.getElementById(id);
            }),
            wakeAllGhostNotPrimary: wakeBtns.every((b) => b.classList.contains('ghost') && !b.classList.contains('primary')),
            wakeAriaOk: wakeBtns.every((b) => (b.getAttribute('aria-label') || '').startsWith('Wake ')),
            wakeSample: measureFace(wakeBtns[0]),
            cfgNoPill: cfgBtns.every((b) => !b.classList.contains('pill')),
            cfgAriaOk: cfgBtns.every((b) => (b.getAttribute('aria-label') || '').startsWith('Configure ')),
            cfgTones: cfgBtns.map((b) => ({
              text: b.textContent.trim(),
              tone: ['ok', 'warn', 'bad'].find((t) => b.classList.contains(t)) || 'default',
              face: measureFace(b),
            })),
            hasConfigLabel: [...box.querySelectorAll('.control-cfg .control-k')].some((el) => el.textContent.trim() === 'Config' && getComputedStyle(el).display !== 'none'),
            hasMcpDash: !!box.querySelector('.control-cfg-dash') && box.querySelector('.control-cfg-dash').textContent.trim() === '—',
            hasStatusDot: rows.some((r) => {
              const st = r.querySelector('.control-status')?.textContent || '';
              const co = r.querySelector('.control-consumer')?.textContent || '';
              return st.trim().endsWith('·') || co.trim().startsWith('·');
            }),
            wakeTargetStyle: wakeTarget ? {
              ws: getComputedStyle(wakeTarget).whiteSpace,
              ov: getComputedStyle(wakeTarget).overflow,
              to: getComputedStyle(wakeTarget).textOverflow,
            } : null,
            wakeTargetBoxes: [...box.querySelectorAll('.wake-target-btn')].map((b) => {
              const r = b.getBoundingClientRect();
              const row = b.closest('.control-row');
              return { id: row?.dataset.agentId, w: Math.round(r.width * 10) / 10, h: Math.round(r.height * 10) / 10 };
            }),
            subHeights: rows.slice(0, 4).map((r) => Math.round(r.querySelector('.control-sub').getBoundingClientRect().height)),
            configuredVisible,
            intraOverlap,
            adjOverlap,
            rowHeights: rows.slice(0, 7).map((r) => Math.round(r.getBoundingClientRect().height)),
            secOverflow: box.scrollWidth > box.clientWidth + 1,
            secW: [box.scrollWidth, box.clientWidth],
            wideKids: [...box.querySelectorAll('*')].filter((el) => el.getBoundingClientRect().right > box.getBoundingClientRect().right + 1).slice(0, 6).map((el) => el.className + ':' + Math.round(el.getBoundingClientRect().width) + '@' + Math.round(el.getBoundingClientRect().right - box.getBoundingClientRect().right)),
          };
        })()""")
        self.assertEqual(rows_info['boxRole'], 'list', rows_info)
        self.assertEqual(rows_info['nestedCells'], 0, rows_info)
        self.assertTrue(rows_info['allListItem'], rows_info)
        self.assertTrue(rows_info['wakeAllGhostNotPrimary'], rows_info)
        self.assertTrue(rows_info['wakeAriaOk'], rows_info)
        self.assertEqual(rows_info['wakeSample']['bg'], 'rgba(0, 0, 0, 0)', rows_info)
        self.assertEqual(rows_info['wakeSample']['bd'], 'rgba(0, 0, 0, 0)', rows_info)
        self.assertGreaterEqual(rows_info['wakeSample']['h'], 44, rows_info)
        self.assertEqual(rows_info['wakeSample']['befH'], 34.0, rows_info)
        self.assertTrue(rows_info['cfgNoPill'], rows_info)
        self.assertTrue(rows_info['cfgAriaOk'], rows_info)
        self.assertTrue(rows_info['hasConfigLabel'], rows_info)
        self.assertTrue(rows_info['hasMcpDash'], rows_info)
        self.assertFalse(rows_info['hasStatusDot'], rows_info)
        self.assertFalse(rows_info['intraOverlap'], rows_info)
        self.assertFalse(rows_info['adjOverlap'], rows_info)
        self.assertFalse(rows_info['secOverflow'], rows_info)
        seen_tones = {x['tone'] for x in rows_info['cfgTones']}
        self.assertEqual(seen_tones, {'ok', 'warn', 'bad', 'default'}, rows_info['cfgTones'])
        for entry in rows_info['cfgTones']:
          f = entry['face']
          self.assertGreaterEqual(f['h'], 44, entry)
          self.assertEqual(f['bg'], 'rgba(0, 0, 0, 0)', entry)
          self.assertEqual(f['bd'], 'rgba(0, 0, 0, 0)', entry)
          self.assertEqual(f['befH'], 28.0, entry)
          self.assertNotEqual(f['befBd'], 'rgba(0, 0, 0, 0)', entry)
          if entry['tone'] == 'default':
            self.assertEqual(f['befBg'], 'rgba(0, 0, 0, 0)', entry)
          else:
            self.assertNotEqual(f['befBg'], 'rgba(0, 0, 0, 0)', entry)
        self.assertIsNotNone(rows_info['wakeTargetStyle'], rows_info)
        self.assertEqual(rows_info['wakeTargetStyle']['ws'], 'nowrap', rows_info)
        self.assertEqual(rows_info['wakeTargetStyle']['ov'], 'hidden', rows_info)
        self.assertEqual(rows_info['wakeTargetStyle']['to'], 'ellipsis', rows_info)
        self.assertEqual(len(rows_info['wakeTargetBoxes']), 6, rows_info)
        for wb in rows_info['wakeTargetBoxes']:
          self.assertGreaterEqual(wb['w'], 44.0, wb)
          self.assertGreaterEqual(wb['h'], 44.0, wb)
        if width == 390:
          # >= 4 complete configured rows (with 2-line names, 9-char handles + 6-char host chips, and Config) fit inside settled pane bounds.
          self.assertTrue(all(h <= 24 for h in rows_info['subHeights']), rows_info['subHeights'])
          self.assertGreaterEqual(rows_info['configuredVisible'], 4, rows_info)
          # Stacked quarantine row at 390px (Light & Dark) keeps >= 4px vertical gap between .wake-target-btn and Config.
          quar_pid = seats['quar'].pid
          quar_gap = c.eval(f"""(() => {{
            const row = document.querySelector('#senate-control .control-row[data-agent-id="{quar_pid}"]');
            const wb = row.querySelector('.wake-target-btn').getBoundingClientRect();
            const cfg = row.querySelector('.control-cfg').getBoundingClientRect();
            const cfgBtn = row.querySelector('.conn-cfg-btn').getBoundingClientRect();
            return {{
              cfgGap: Math.round((cfg.top - wb.bottom) * 100) / 100,
              cfgBtnGap: Math.round((cfgBtn.top - wb.bottom) * 100) / 100,
            }};
          }})()""")
          self.assertGreaterEqual(quar_gap['cfgGap'], 4.0, quar_gap)
          self.assertGreaterEqual(quar_gap['cfgBtnGap'], 4.0, quar_gap)

        # Trusted CDP touch probes at 360px (DPR 1 and DPR 3): unclipped square .wake-target-btn corners and stacked lower-edge gap.
        if width == 360 and theme == 'light':
          stale_pid = seats['stale'].pid
          off_pid = seats['off'].pid
          stale_sel = f'#senate-control .control-row[data-agent-id="{stale_pid}"] .wake-target-btn'
          off_sel = f'#senate-control .control-row[data-agent-id="{off_pid}"] .wake-target-btn'
          def _touch_tap(x, y):
            c.send('Input.dispatchTouchEvent', {'type': 'touchStart', 'touchPoints': [{'x': x, 'y': y}]})
            c.send('Input.dispatchTouchEvent', {'type': 'touchEnd', 'touchPoints': []})
          def _measure_row_btn(sel):
            return c.eval(f"""(() => {{
              const btn = document.querySelector({json.dumps(sel)});
              const row = btn.closest('.control-row');
              const wb = btn.getBoundingClientRect();
              const cfg = row.querySelector('.control-cfg').getBoundingClientRect();
              const cfgBtn = row.querySelector('.conn-cfg-btn').getBoundingClientRect();
              const cs = getComputedStyle(btn);
              const pane = document.getElementById('pane-senate').getBoundingClientRect();
              const nav = document.querySelector('#pane-senate .gov-nav').getBoundingClientRect();
              return {{
                left: wb.left, right: wb.right, top: wb.top, bottom: wb.bottom,
                w: Math.round(wb.width * 100) / 100, h: Math.round(wb.height * 100) / 100,
                radius: cs.borderTopLeftRadius,
                expanded: btn.getAttribute('aria-expanded'),
                cfgGap: Math.round((cfg.top - wb.bottom) * 100) / 100,
                cfgBtnGap: Math.round((cfgBtn.top - wb.bottom) * 100) / 100,
                paneTop: nav.bottom, paneBottom: pane.bottom,
                scrollTop: Math.round(document.getElementById('pane-senate').scrollTop),
              }};
            }})()""")
          def _assert_no_side_effects(ctx):
            side = c.eval("""(() => ({
              wakeCalls: window.__wakeCalls,
              cfgOpens: window.__cfgOpens,
              dlgOpen: !!document.getElementById('connector-config-dialog')?.open,
              cfgExpanded: document.querySelectorAll('#senate-control .conn-cfg-btn[aria-expanded="true"]').length,
            }))()""")
            self.assertEqual(side, {'wakeCalls': 0, 'cfgOpens': 0, 'dlgOpen': False, 'cfgExpanded': 0}, (ctx, side))
          c.eval("""(() => {
            window.__wakeCalls = 0;
            window.__cfgOpens = 0;
            if (!window.__r4Wrapped) {
              window.__r4Wrapped = true;
              const origFetch = window.fetch.bind(window);
              window.fetch = (...args) => {
                const url = typeof args[0] === 'string' ? args[0] : (args[0]?.url || '');
                if (url.includes('/wake')) window.__wakeCalls++;
                return origFetch(...args);
              };
              const origOpenCfg = LyraSpend.openConfigDrawer?.bind(LyraSpend);
              if (origOpenCfg) {
                LyraSpend.openConfigDrawer = (...args) => {
                  window.__cfgOpens++;
                  return origOpenCfg(...args);
                };
              }
            }
          })()""")
          c.send('Emulation.setTouchEmulationEnabled', {'enabled': True, 'maxTouchPoints': 5})
          for dpr in (1, 3):
            with self.subTest(touch_dpr=dpr):
              c.send('Emulation.setDeviceMetricsOverride', {'width': 360, 'height': 800, 'deviceScaleFactor': dpr, 'mobile': True})
              c.eval("window.__wakeCalls = 0; window.__cfgOpens = 0; void document.body.offsetHeight;")
              time.sleep(0.15)
              # 1) Short 'a:1' row: 4/4 corners of 44x44 square .wake-target-btn toggle disclosure.
              c.eval(f"document.querySelector({json.dumps(stale_sel)}).scrollIntoView({{ block: 'center' }})")
              time.sleep(0.15)
              m = _measure_row_btn(stale_sel)
              self.assertGreaterEqual(m['w'], 44.0, (dpr, m))
              self.assertGreaterEqual(m['h'], 44.0, (dpr, m))
              self.assertEqual(m['radius'], '0px', (dpr, m))
              self.assertGreaterEqual(m['cfgGap'], 4.0, (dpr, m))
              self.assertGreaterEqual(m['cfgBtnGap'], 4.0, (dpr, m))
              cx, cy = (m['left'] + m['right']) / 2, (m['top'] + m['bottom']) / 2
              corners = [
                (cx - 21.5, cy - 21.5),
                (cx + 21.5, cy - 21.5),
                (cx - 21.5, cy + 21.5),
                (cx + 21.5, cy + 21.5),
              ]
              for idx, (px, py) in enumerate(corners):
                expected = 'true' if idx % 2 == 0 else 'false'
                hit_ok = c.eval(f"document.querySelector({json.dumps(stale_sel)}).contains(document.elementFromPoint({px}, {py}))")
                self.assertTrue(hit_ok, (dpr, 'stale-corner', idx, px, py))
                _touch_tap(px, py)
                c.wait_for(f"document.querySelector({json.dumps(stale_sel)})?.getAttribute('aria-expanded') === {json.dumps(expected)}", timeout=4)
                _assert_no_side_effects((dpr, 'stale-corner', idx))
              # 2) Long stacked Offline row: 2/2 lower-edge taps before and after scroll.
              c.eval(f"document.querySelector({json.dumps(off_sel)}).scrollIntoView({{ block: 'center' }})")
              time.sleep(0.15)
              for phase in ('before_scroll', 'after_scroll'):
                if phase == 'after_scroll':
                  st_before = c.eval("document.getElementById('pane-senate').scrollTop")
                  c.eval("document.getElementById('pane-senate').scrollTop += 28")
                  time.sleep(0.15)
                  st_after = c.eval("document.getElementById('pane-senate').scrollTop")
                  self.assertGreaterEqual(st_after - st_before, 20, (dpr, st_before, st_after))
                for idx, fx in enumerate((0.25, 0.75)):
                  m = _measure_row_btn(off_sel)
                  self.assertEqual(m['radius'], '0px', (dpr, phase, m))
                  self.assertGreaterEqual(m['cfgGap'], 4.0, (dpr, phase, m))
                  self.assertGreaterEqual(m['cfgBtnGap'], 4.0, (dpr, phase, m))
                  if phase == 'before_scroll' and idx == 0:
                    trunc = c.eval(f"(() => {{ const wt = document.querySelector({json.dumps(off_sel)}).querySelector('.wake-target'); return [wt.scrollWidth, wt.clientWidth]; }})()")
                    self.assertGreater(trunc[0], trunc[1], (dpr, 'off-collapsed-should-truncate', trunc))
                  px = m['left'] + (m['right'] - m['left']) * fx
                  py = m['bottom'] - 1.5
                  self.assertGreater(py, m['paneTop'] + 1, (dpr, phase, idx, py, m))
                  self.assertLess(py, m['paneBottom'] - 1, (dpr, phase, idx, py, m))
                  hit_ok = c.eval(f"document.querySelector({json.dumps(off_sel)}).contains(document.elementFromPoint({px}, {py}))")
                  self.assertTrue(hit_ok, (dpr, phase, idx, px, py))
                  expected = 'true' if m['expanded'] == 'false' else 'false'
                  _touch_tap(px, py)
                  c.wait_for(f"document.querySelector({json.dumps(off_sel)})?.getAttribute('aria-expanded') === {json.dumps(expected)}", timeout=4)
                  _assert_no_side_effects((dpr, phase, idx))
          c.send('Emulation.setTouchEmulationEnabled', {'enabled': False})
          c.send('Emulation.setDeviceMetricsOverride', {'width': 360, 'height': 800, 'deviceScaleFactor': 1, 'mobile': True})

        # Touch-accessible reveal for truncated .wake-target without activating Wake.
        if width == 390 and theme == 'light':
          cur_pid = seats['cur'].pid
          wt_sel = f'#senate-control .control-row[data-agent-id="{cur_pid}"] .wake-target-btn'
          c.eval("""(() => {
            window.__wakeCalls = 0;
            const orig = window.fetch.bind(window);
            window.fetch = (...args) => {
              const url = typeof args[0] === 'string' ? args[0] : (args[0]?.url || '');
              if (url.includes('/wake')) window.__wakeCalls++;
              return orig(...args);
            };
          })()""")
          self.board_click(c, wt_sel)
          c.wait_for(f"document.querySelector({json.dumps(wt_sel)})?.getAttribute('aria-expanded') === 'true'", timeout=4)
          exp_info = c.eval(f"""(() => {{
            const btn = document.querySelector({json.dumps(wt_sel)});
            const wt = btn.querySelector('.wake-target');
            return {{
              ws: getComputedStyle(wt).whiteSpace,
              noClip: wt.scrollWidth <= wt.clientWidth + 1,
              wakeCalls: window.__wakeCalls,
            }};
          }})()""")
          self.assertEqual(exp_info['ws'], 'normal', exp_info)
          self.assertTrue(exp_info['noClip'], exp_info)
          self.assertEqual(exp_info['wakeCalls'], 0, exp_info)
          self.board_click(c, wt_sel)
          c.wait_for(f"document.querySelector({json.dumps(wt_sel)})?.getAttribute('aria-expanded') === 'false'", timeout=4)

        # Focus persistence on .wake-btn, .conn-cfg-btn, and .wake-target-btn across refresh.
        if width == 390 and theme == 'light':
          cur_pid = seats['cur'].pid
          for sel in (
            f'#senate-control .control-row[data-agent-id="{cur_pid}"] .wake-btn',
            f'#senate-control .control-row[data-agent-id="{cur_pid}"] .conn-cfg-btn',
            f'#senate-control .control-row[data-agent-id="{cur_pid}"] .wake-target-btn',
          ):
            c.eval(f"document.querySelector({json.dumps(sel)}).focus()")
            c.eval("LyraSpend.refreshSenate(true)")
            c.wait_for("document.querySelector('#connectors .conn-refresh')?.getAttribute('aria-disabled') === 'false'", timeout=8)
            self.assertTrue(c.eval(f"document.activeElement === document.querySelector({json.dumps(sel)})"), sel)

        self.assertEqual([e for e in c.console_problems() if 'favicon' not in e], [])

    # 639 <-> 640px resize seam: ARIA, placeholder, compact count, and clean focus transfer both ways.
    rc = self._open_senate(639, 844, 'light', mobile=True)
    rc.eval("""(() => {
      const inp = document.getElementById('ac-search');
      inp.value = 'Synth';
      inp.dispatchEvent(new Event('input', { bubbles: true }));
    })()""")
    rc.wait_for("document.querySelectorAll('#senate-control .control-row').length === 7", timeout=12)
    self.assertEqual(rc.eval("document.getElementById('senate-control').getAttribute('role')"), 'list')
    self.assertEqual(rc.eval("document.getElementById('ac-search').placeholder"), 'Search agents')
    self.assertRegex(rc.eval("document.getElementById('control-count').textContent.trim()"), r'^\d+/\d+$')
    rc.eval("document.getElementById('ac-filters-toggle').focus()")
    self.assertEqual(rc.eval("document.activeElement?.id"), 'ac-filters-toggle')
    rc.send('Emulation.setDeviceMetricsOverride', {'width': 640, 'height': 844, 'deviceScaleFactor': 1, 'mobile': False})
    rc.wait_for("document.getElementById('senate-control').getAttribute('role') === 'table'", timeout=4)
    self.assertEqual(rc.eval("document.getElementById('ac-search').placeholder"), 'Search name or @handle…')
    self.assertIn('agents', rc.eval("document.getElementById('control-count').textContent.trim()"))
    self.assertGreater(rc.eval("document.querySelectorAll('#senate-control [role=\"cell\"]').length"), 0)
    self.assertEqual(rc.eval("document.activeElement?.id"), 'ac-search')
    rc.eval("document.getElementById('ac-attention').focus()")
    self.assertEqual(rc.eval("document.activeElement?.id"), 'ac-attention')
    rc.send('Emulation.setDeviceMetricsOverride', {'width': 639, 'height': 844, 'deviceScaleFactor': 2, 'mobile': True})
    rc.wait_for("document.getElementById('senate-control').getAttribute('role') === 'list'", timeout=4)
    self.assertEqual(rc.eval("document.querySelectorAll('#senate-control [role=\"cell\"]').length"), 0)
    self.assertEqual(rc.eval("document.activeElement?.id"), 'ac-filters-toggle')
    self.assertRegex(rc.eval("document.getElementById('control-count').textContent.trim()"), r'^\d+/\d+$')
    # Focused .wake-target-btn on 639 -> 640 falls back cleanly to same row's .wake-btn (never BODY), and stays on 640 -> 639.
    cur_pid = seats['cur'].pid
    wt_sel = f'#senate-control .control-row[data-agent-id="{cur_pid}"] .wake-target-btn'
    wb_sel = f'#senate-control .control-row[data-agent-id="{cur_pid}"] .wake-btn'
    rc.eval(f"document.querySelector({json.dumps(wt_sel)}).focus()")
    self.assertTrue(rc.eval(f"document.activeElement === document.querySelector({json.dumps(wt_sel)})"))
    rc.send('Emulation.setDeviceMetricsOverride', {'width': 640, 'height': 844, 'deviceScaleFactor': 1, 'mobile': False})
    rc.wait_for("document.getElementById('senate-control').getAttribute('role') === 'table'", timeout=4)
    self.assertTrue(rc.eval(f"document.activeElement === document.querySelector({json.dumps(wb_sel)})"))
    rc.send('Emulation.setDeviceMetricsOverride', {'width': 639, 'height': 844, 'deviceScaleFactor': 2, 'mobile': True})
    rc.wait_for("document.getElementById('senate-control').getAttribute('role') === 'list'", timeout=4)
    self.assertTrue(rc.eval(f"document.activeElement === document.querySelector({json.dumps(wb_sel)})"))
    self.assertEqual([e for e in rc.console_problems() if 'favicon' not in e], [])

  def test_03_mobile_api_spend_and_zero_seat_slot(self):
    p1, p2, p3 = self._seed_spend_pools()
    for width, height, theme in ((320, 640, 'light'), (360, 800, 'light'), (390, 844, 'light'), (390, 844, 'dark'), (400, 844, 'light')):
      with self.subTest(width=width, theme=theme):
        c = self._open_senate(width, height, theme)
        c.wait_for("document.querySelectorAll('#api-spend .spend-row').length === 2", timeout=12)
        c.eval(f"""(() => {{
          if (!S.board.pools.some((p) => p.id === {p3})) {{
            S.board.pools.push({{ id: {p3}, provider: 'openai', label: 'Synthetic Empty Pool', name: 'Synthetic Empty Pool', pool_kind: 'api', currency: 'USD', members: [] }});
          }}
          LyraSpend.renderSenate(true);
        }})()""")
        c.wait_for("document.querySelectorAll('#api-spend .spend-row').length === 3", timeout=6)
        c.eval("document.querySelector('#pane-senate .gov-link[data-section=\"api-spend-title\"]')?.scrollIntoView({ inline: 'center', block: 'nearest' })")
        self.board_click(c, '#pane-senate .gov-link[data-section="api-spend-title"]')

        info = c.eval(f"""(() => {{
          const sec = document.getElementById('api-spend');
          const r1 = sec.querySelector('.spend-row[data-pool-id="{p1}"]');
          const r2 = sec.querySelector('.spend-row[data-pool-id="{p2}"]');
          const r3 = sec.querySelector('.spend-row[data-pool-id="{p3}"]');
          const m = (el) => {{
            const r = el.getBoundingClientRect();
            const cs = getComputedStyle(el);
            const bef = getComputedStyle(el, '::before');
            return {{
              left: Math.round(r.left), right: Math.round(r.right),
              top: Math.round(r.top), bottom: Math.round(r.bottom),
              w: Math.round(r.width), h: Math.round(r.height),
              bg: cs.backgroundColor, bd: cs.borderTopColor,
              radius: cs.borderTopLeftRadius,
              befH: Math.round(parseFloat(bef.height) * 10) / 10,
            }};
          }};
          const chip1 = m(r1.querySelector('summary.spend-seats-chip'));
          const btn1 = m(r1.querySelector(':scope > button'));
          const recPill = [...r2.querySelectorAll('.pill')].find((p) => p.textContent.includes('Reconciled'));
          const r2Rect = r2.getBoundingClientRect();
          const recRect = recPill ? recPill.getBoundingClientRect() : null;
          const emptyEl = r3.querySelector('span.spend-seats-chip.is-empty');
          const emptyRect = emptyEl ? emptyEl.getBoundingClientRect() : null;
          const zeroOccurrences = (r3.textContent.match(/0 seats/g) || []).length;
          const r2Pills = [...r2.querySelectorAll('.pill')].map((p) => p.textContent.trim());
          return {{
            chip1, btn1,
            row1Text: r1.textContent,
            r2Pills,
            recNoTrunc: recPill ? recPill.scrollWidth <= recPill.clientWidth + 1 : false,
            recInRow: recRect ? recRect.right <= r2Rect.right + 1 : false,
            r3HasBtn: !!r3.querySelector('summary.spend-seats-chip'),
            emptyText: emptyEl ? emptyEl.textContent.trim() : null,
            emptyH: emptyRect ? Math.round(emptyRect.height) : null,
            emptyHasCtlFace: emptyEl ? emptyEl.classList.contains('ctl-face') : null,
            zeroOccurrences,
            overlapClosed: !(chip1.right <= btn1.left || btn1.right <= chip1.left || chip1.bottom <= btn1.top || btn1.bottom <= chip1.top),
            secOverflow: sec.scrollWidth > sec.clientWidth + 1,
            pageOverflow: document.documentElement.scrollWidth > window.innerWidth + 1,
          }};
        }})()""")
        self.assertGreaterEqual(info['chip1']['h'], 44, info)
        self.assertEqual(info['chip1']['befH'], 28.0, info)
        self.assertEqual(info['chip1']['bg'], 'rgba(0, 0, 0, 0)', info)
        self.assertEqual(info['chip1']['bd'], 'rgba(0, 0, 0, 0)', info)
        self.assertEqual(info['chip1']['radius'], '0px', info)
        self.assertGreaterEqual(info['btn1']['h'], 44, info)
        self.assertEqual(info['btn1']['befH'], 34.0, info)
        self.assertEqual(info['btn1']['bg'], 'rgba(0, 0, 0, 0)', info)
        self.assertEqual(info['btn1']['bd'], 'rgba(0, 0, 0, 0)', info)
        self.assertFalse(info['overlapClosed'], info)
        self.assertIn('~', info['row1Text'], info)
        self.assertIn('US$', info['row1Text'], info)
        self.assertIn('1 unpriced', info['row1Text'], info)
        self.assertIn('Near cap', info['row1Text'], info)
        # Single reconciled pill (zero duplicate, never truncated at 320/360/390/400px).
        reconciled_pills = [p for p in info['r2Pills'] if 'Reconciled' in p]
        self.assertEqual(len(reconciled_pills), 1, info['r2Pills'])
        self.assertTrue(info['recNoTrunc'], info)
        self.assertTrue(info['recInRow'], info)
        # Zero-seat pool shows passive '0 seats' once, NOT a 44x44 button.
        self.assertFalse(info['r3HasBtn'], info)
        self.assertEqual(info['emptyText'], '0 seats', info)
        self.assertFalse(info['emptyHasCtlFace'], info)
        self.assertLessEqual(info['emptyH'], 24, info)
        self.assertEqual(info['zeroOccurrences'], 1, info)
        self.assertFalse(info['secOverflow'], info)
        self.assertFalse(info['pageOverflow'], info)

        # Opposite-corner taps inside the square 44x44px hit box of the one-seat summary register reliably.
        if width == 390 and theme == 'light':
          sum_sel = f'#api-spend .spend-row[data-pool-id="{p2}"] summary.spend-seats-chip'
          det_sel = f'#api-spend .spend-row[data-pool-id="{p2}"] details.spend-seats-pop'
          c.eval(f"document.querySelector({json.dumps(sum_sel)}).scrollIntoView({{ block: 'center' }})")
          corners = c.eval(f"""(() => {{
            const s = document.querySelector({json.dumps(sum_sel)});
            const r = s.getBoundingClientRect();
            const cs = getComputedStyle(s);
            const dx = Math.min(21.5, r.width / 2 - 0.5);
            const dy = Math.min(21.5, r.height / 2 - 0.5);
            const cx = r.left + r.width / 2;
            const cy = r.top + r.height / 2;
            const pts = [
              [cx - dx, cy - dy],
              [cx + dx, cy + dy],
            ];
            return {{
              w: Math.round(r.width * 10) / 10,
              h: Math.round(r.height * 10) / 10,
              radius: cs.borderTopLeftRadius,
              pts,
              hits: pts.map(([x, y]) => document.elementFromPoint(x, y) === s),
            }};
          }})()""")
          self.assertGreaterEqual(corners['w'], 44.0, corners)
          self.assertGreaterEqual(corners['h'], 44.0, corners)
          self.assertEqual(corners['radius'], '0px', corners)
          self.assertEqual(corners['hits'], [True, True], corners)
          for pt, expected_open in zip(corners['pts'], (True, False)):
            for kind in ('mousePressed', 'mouseReleased'):
              c.send('Input.dispatchMouseEvent', {'type': kind, 'x': pt[0], 'y': pt[1], 'button': 'left', 'clickCount': 1})
            c.wait_for(f"document.querySelector({json.dumps(det_sel)})?.open === {'true' if expected_open else 'false'}", timeout=4)

        # Open seats disclosure and verify zero collision between details[open] and Spend sheet button.
        self.board_click(c, f'#api-spend .spend-row[data-pool-id="{p1}"] summary.spend-seats-chip')
        c.wait_for(f"document.querySelector('#api-spend .spend-row[data-pool-id=\"{p1}\"] details.spend-seats-pop')?.open === true", timeout=4)
        open_chk = c.eval(f"""(() => {{
          const r1 = document.querySelector('#api-spend .spend-row[data-pool-id="{p1}"]');
          const det = r1.querySelector('details.spend-seats-pop').getBoundingClientRect();
          const btn = r1.querySelector(':scope > button').getBoundingClientRect();
          const list = r1.querySelector('.spend-seats-list').getBoundingClientRect();
          const collides = (a, b) => !(a.right <= b.left + 1 || b.right <= a.left + 1 || a.bottom <= b.top + 1 || b.bottom <= a.top + 1);
          return {{
            detListCollidesBtn: collides(list, btn),
            detCollidesBtn: collides(det, btn),
            secOverflow: document.getElementById('api-spend').scrollWidth > document.getElementById('api-spend').clientWidth + 1,
          }};
        }})()""")
        self.assertFalse(open_chk['detListCollidesBtn'], open_chk)
        self.assertFalse(open_chk['detCollidesBtn'], open_chk)
        self.assertFalse(open_chk['secOverflow'], open_chk)
        self.assertEqual([e for e in c.console_problems() if 'favicon' not in e], [])

  def test_04_adopter_hygiene_focus_clearance_and_desktop(self):
    self._seed_control_agents()
    p1, _p2, _p3 = self._seed_spend_pools()

    # Phone hygiene: .cleanup-x stays position: absolute, focus rings have >= 2px clearance inside clipping strips,
    # hover/pressed/expanded states keep outer .ctl-face transparent.
    c = self._open_senate(390, 844, 'light')
    c.eval("""(() => {
      const inp = document.getElementById('ac-search');
      inp.value = 'Synth';
      inp.dispatchEvent(new Event('input', { bubbles: true }));
    })()""")
    c.wait_for("document.querySelectorAll('#senate-control .conn-cfg-btn').length === 6", timeout=12)
    hyg = c.eval("""(() => {
      // Inject a synthetic cleanup card into #storage-result matching senate.js structure
      const sr = document.getElementById('storage-result');
      const card = document.createElement('div');
      card.id = 'cleanup-card';
      card.className = 'cleanup-card is-ok';
      const x = document.createElement('button');
      x.type = 'button';
      x.className = 'icon-btn ctl-face is-icon cleanup-x';
      x.setAttribute('aria-label', 'Dismiss cleanup result');
      x.textContent = '×';
      card.append(x);
      sr.append(card);
      const xcs = getComputedStyle(x);
      const xRect = x.getBoundingClientRect();
      // Focus-ring clearance inside clipping ancestors (.gov-nav-list, .chamber-seg, .invite-mode)
      const clearance = (el) => {
        if (!el) return null;
        const p = el.parentElement;
        const er = el.getBoundingClientRect();
        const pr = p.getBoundingClientRect();
        return {
          padL: parseFloat(getComputedStyle(p).paddingLeft),
          padR: parseFloat(getComputedStyle(p).paddingRight),
          leftGap: Math.round((er.left - pr.left) * 10) / 10,
          rightGap: Math.round((pr.right - er.right) * 10) / 10,
        };
      };
      return {
        cleanupPos: xcs.position,
        cleanupW: Math.round(xRect.width),
        cleanupH: Math.round(xRect.height),
        cleanupBefH: Math.round(parseFloat(getComputedStyle(x, '::before').height) * 10) / 10,
        govPadL: parseFloat(getComputedStyle(document.querySelector('#pane-senate .gov-nav-list')).paddingLeft),
        govPadR: parseFloat(getComputedStyle(document.querySelector('#pane-senate .gov-nav-list')).paddingRight),
        chamberSegClear: clearance(document.querySelector('.chamber-seg .seg-btn')),
        inviteSegClear: clearance(document.querySelector('.invite-mode .seg-btn')),
      };
    })()""")
    self.assertEqual(hyg['cleanupPos'], 'absolute', hyg)
    self.assertEqual(hyg['cleanupW'], 44, hyg)
    self.assertEqual(hyg['cleanupH'], 44, hyg)
    self.assertEqual(hyg['cleanupBefH'], 34.0, hyg)
    self.assertGreaterEqual(hyg['govPadL'], 2.0, hyg)
    self.assertGreaterEqual(hyg['govPadR'], 2.0, hyg)
    if hyg['chamberSegClear']:
      self.assertGreaterEqual(hyg['chamberSegClear']['padL'], 2.0, hyg)
      self.assertGreaterEqual(hyg['chamberSegClear']['padR'], 2.0, hyg)
    if hyg['inviteSegClear']:
      self.assertGreaterEqual(hyg['inviteSegClear']['padL'], 2.0, hyg)
      self.assertGreaterEqual(hyg['inviteSegClear']['padR'], 2.0, hyg)

    # Verify outer box remains strictly transparent on :focus-visible / [aria-pressed="true"] / [aria-expanded="true"].
    for sel in ('#ac-filters-toggle', '#senate-control .conn-cfg-btn.ok', '#senate-control .wake-btn'):
      nid = self._force_pseudo(c, sel, ['focus-visible'])
      st = c.eval(f"""(() => {{
        const el = document.querySelector({json.dumps(sel)});
        const cs = getComputedStyle(el);
        const bef = getComputedStyle(el, '::before');
        return {{ bg: cs.backgroundColor, bd: cs.borderTopColor, outStyle: cs.outlineStyle, befOutStyle: bef.outlineStyle, befOutW: bef.outlineWidth }};
      }})()""")
      c.send('CSS.forcePseudoState', {'nodeId': nid, 'forcedPseudoClasses': []})
      self.assertEqual(st['bg'], 'rgba(0, 0, 0, 0)', sel)
      self.assertEqual(st['bd'], 'rgba(0, 0, 0, 0)', sel)
      self.assertEqual(st['outStyle'], 'none', sel)
      self.assertEqual(st['befOutStyle'], 'solid', sel)
      self.assertEqual(st['befOutW'], '2px', sel)

    # Open Spend sheet on 390x844 and check .sp-periods.ctl-seg > .sp-tab.is-active hygiene.
    c.wait_for("document.querySelectorAll('#api-spend .spend-row').length === 2", timeout=12)
    self.board_click(c, '#api-spend .spend-row:first-child > button')
    c.wait_for("document.getElementById('spend-dialog')?.open === true && !!document.querySelector('.sp-periods.ctl-seg > .sp-tab.is-active')", timeout=8)
    sp_tab = c.eval("""(() => {
      const bar = document.querySelector('.sp-periods.ctl-seg');
      const tab = bar.querySelector('.sp-tab.is-active');
      const bcs = getComputedStyle(bar);
      const tcs = getComputedStyle(tab);
      const bef = getComputedStyle(tab, '::before');
      return {
        h: Math.round(tab.getBoundingClientRect().height * 10) / 10,
        bg: tcs.backgroundColor,
        boxShadow: tcs.boxShadow,
        befH: Math.round(parseFloat(bef.height) * 10) / 10,
        padL: parseFloat(bcs.paddingLeft),
        padR: parseFloat(bcs.paddingRight),
      };
    })()""")
    self.assertGreaterEqual(sp_tab['h'], 44.0, sp_tab)
    self.assertEqual(sp_tab['bg'], 'rgba(0, 0, 0, 0)', sp_tab)
    self.assertEqual(sp_tab['boxShadow'], 'none', sp_tab)
    self.assertEqual(sp_tab['befH'], 30.0, sp_tab)
    self.assertGreaterEqual(sp_tab['padL'], 2.0, sp_tab)
    self.assertGreaterEqual(sp_tab['padR'], 2.0, sp_tab)
    self.board_click(c, '#spend-dialog .sp-close')
    c.wait_for("!document.getElementById('spend-dialog')?.open", timeout=4)

    # Create a real synthetic invite so .code-card .invite-mode.ctl-seg is live, and assert unclipped 2px focus ring.
    c.eval("""(() => {
      document.getElementById('inv-name').value = 'Synth Invite Focus';
      document.getElementById('inv-handle').value = 'synth-inv-focus';
    })()""")
    self.board_click(c, '#invite-form button[type="submit"]')
    c.wait_for("document.querySelectorAll('#invite-code .invite-mode.ctl-seg .seg-btn').length >= 2", timeout=10)
    seg_btns = c.eval("document.querySelectorAll('#invite-code .invite-mode.ctl-seg .seg-btn').length")
    for idx in (0, seg_btns - 1):
      sel = f'#invite-code .invite-mode.ctl-seg .seg-btn:nth-of-type({idx + 1})'
      nid = self._force_pseudo(c, sel, ['focus-visible'])
      inv_ring = c.eval(f"""(() => {{
        const btn = document.querySelector({json.dumps(sel)});
        const trk = btn.closest('.invite-mode');
        const br = btn.getBoundingClientRect();
        const tr = trk.getBoundingClientRect();
        const bef = getComputedStyle(btn, '::before');
        const outW = parseFloat(bef.outlineWidth) || 0;
        const befL = br.left + parseFloat(bef.left);
        const befR = befL + parseFloat(bef.width);
        return {{
          outStyle: bef.outlineStyle,
          outW,
          btnL: br.left, btnR: br.right,
          trkL: tr.left, trkR: tr.right,
          befL, befR,
        }};
      }})()""")
      c.send('CSS.forcePseudoState', {'nodeId': nid, 'forcedPseudoClasses': []})
      self.assertEqual(inv_ring['outStyle'], 'solid', inv_ring)
      self.assertEqual(inv_ring['outW'], 2.0, inv_ring)
      self.assertGreaterEqual(inv_ring['befL'] - 2.0, inv_ring['btnL'] - 0.1, inv_ring)
      self.assertLessEqual(inv_ring['befR'] + 2.0, inv_ring['btnR'] + 0.1, inv_ring)
      self.assertGreaterEqual(inv_ring['befL'] - 2.0, inv_ring['trkL'] - 0.1, inv_ring)
      self.assertLessEqual(inv_ring['befR'] + 2.0, inv_ring['trkR'] + 0.1, inv_ring)

    self.assertEqual([e for e in c.console_problems() if 'favicon' not in e], [])

    # Desktop 1440x900 Light & Dark invariance: filter order, unreported Config colors, Spend 0px geometry parity.
    for theme in ('light', 'dark'):
      with self.subTest(desktop_theme=theme):
        d = self._open_senate(1440, 900, theme, mobile=False)
        d.eval("""(() => {
          const inp = document.getElementById('ac-search');
          inp.value = 'Synth';
          inp.dispatchEvent(new Event('input', { bubbles: true }));
        })()""")
        d.wait_for("document.querySelectorAll('#senate-control .conn-cfg-btn').length === 6"
                   " && document.querySelectorAll('#api-spend .spend-row').length === 2", timeout=12)
        ds = d.eval(f"""(() => {{
          const box = document.getElementById('senate-control');
          const cfg = box.querySelector('.conn-cfg-btn.ok');
          const unrep = [...box.querySelectorAll('.conn-cfg-btn')].find((b) => b.textContent.trim() === 'Not reported');
          const ucs = getComputedStyle(unrep);
          const tok = (expr, prop = 'color') => {{
            const e = document.createElement('div');
            e.style[prop] = expr;
            document.body.appendChild(e);
            const v = getComputedStyle(e)[prop];
            e.remove();
            return v;
          }};
          const bar = document.getElementById('control-filters');
          const bRect = bar.getBoundingClientRect();
          const bPadR = parseFloat(getComputedStyle(bar).paddingRight);
          const sr = document.getElementById('ac-search').getBoundingClientRect();
          const hr = document.getElementById('ac-host').closest('.lyra-select').getBoundingClientRect();
          const str = document.getElementById('ac-state').closest('.lyra-select').getBoundingClientRect();
          const ar = document.getElementById('ac-attention').getBoundingClientRect();
          const cr = document.getElementById('control-count').getBoundingClientRect();
          // Desktop Spend row parity against exact 44e96791 direct-child markup clone.
          const liveRow = document.querySelector('#api-spend .spend-row[data-pool-id="{p1}"]');
          const cloneRow = liveRow.cloneNode(true);
          cloneRow.removeAttribute('data-pool-id');
          const cWho = cloneRow.querySelector('.spend-who');
          const cTitle = cWho.querySelector('.spend-title');
          while (cTitle.firstChild) cWho.insertBefore(cTitle.firstChild, cTitle);
          cTitle.remove();
          liveRow.after(cloneRow);
          const snapRow = (row) => {{
            const who = row.querySelector('.spend-who');
            const ico = who.querySelector('svg, .prov');
            const name = who.querySelector('b');
            const chip = who.querySelector('summary.spend-seats-chip');
            const rr = row.getBoundingClientRect();
            return {{
              h: Math.round(rr.height * 10) / 10,
              icoY: Math.round((ico.getBoundingClientRect().top - rr.top) * 10) / 10,
              nameY: Math.round((name.getBoundingClientRect().top - rr.top) * 10) / 10,
              chipY: Math.round((chip.getBoundingClientRect().top - rr.top) * 10) / 10,
            }};
          }};
          const liveClosed = snapRow(liveRow);
          const refClosed = snapRow(cloneRow);
          liveRow.querySelector('details.spend-seats-pop').open = true;
          cloneRow.querySelector('details.spend-seats-pop').open = true;
          const liveOpen = snapRow(liveRow);
          const refOpen = snapRow(cloneRow);
          liveRow.querySelector('details.spend-seats-pop').open = false;
          cloneRow.remove();
          return {{
            role: box.getAttribute('role'),
            placeholder: document.getElementById('ac-search').placeholder,
            togDisplay: getComputedStyle(document.getElementById('ac-filters-toggle')).display,
            filterOrderOk: sr.left < hr.left && hr.left < str.left && str.left < ar.left && ar.left < cr.left,
            countFlushDelta: Math.round(Math.abs((bRect.right - bPadR) - cr.right) * 10) / 10,
            countText: document.getElementById('control-count').textContent.trim(),
            cfgNoPill: !cfg.classList.contains('pill'),
            cfgH: Math.round(cfg.getBoundingClientRect().height),
            cfgBg: getComputedStyle(cfg).backgroundColor,
            cfgBdW: getComputedStyle(cfg).borderTopWidth,
            unrepBg: ucs.backgroundColor,
            unrepBd: ucs.borderTopColor,
            unrepColor: ucs.color,
            lineStrong: tok('var(--line-strong)', 'borderTopColor'),
            muted: tok('var(--muted)', 'color'),
            liveClosed, refClosed, liveOpen, refOpen,
            paneOverflow: document.getElementById('pane-senate').scrollWidth > document.getElementById('pane-senate').clientWidth + 1,
            pageOverflow: document.documentElement.scrollWidth > window.innerWidth + 1,
          }};
        }})()""")
        self.assertEqual(ds['role'], 'table', ds)
        self.assertEqual(ds['placeholder'], 'Search name or @handle…', ds)
        self.assertEqual(ds['togDisplay'], 'none', ds)
        self.assertTrue(ds['filterOrderOk'], ds)
        self.assertLessEqual(ds['countFlushDelta'], 2.0, ds)
        self.assertIn('agents', ds['countText'], ds)
        self.assertTrue(ds['cfgNoPill'], ds)
        self.assertLessEqual(ds['cfgH'], 32, ds)
        self.assertNotEqual(ds['cfgBg'], 'rgba(0, 0, 0, 0)', ds)
        self.assertEqual(ds['cfgBdW'], '1px', ds)
        self.assertEqual(ds['unrepBg'], 'rgba(0, 0, 0, 0)', ds)
        self.assertEqual(ds['unrepBd'], ds['lineStrong'], ds)
        self.assertEqual(ds['unrepColor'], ds['muted'], ds)
        self.assertEqual(ds['liveClosed'], ds['refClosed'], ds)
        self.assertEqual(ds['liveOpen'], ds['refOpen'], ds)
        self.assertFalse(ds['paneOverflow'], ds)
        self.assertFalse(ds['pageOverflow'], ds)
        self.assertEqual([e for e in d.console_problems() if 'favicon' not in e], [])


if __name__ == '__main__':
  unittest.main()
