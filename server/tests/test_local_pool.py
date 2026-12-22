"""Tests for Qwen provider identity, Local Self-Hosted Pool telemetry, quota exemptions, and UI E2E."""
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent / 'js'))

from lyra_server import config as server_config  # noqa: E402
from lyra_server.core import Lyra  # noqa: E402
from lyra_server.registry import POOL_PROVIDER_ORDER, PROVIDER_DEFAULT_LABELS, clean_local_info  # noqa: E402


class LocalPoolServerTests(unittest.TestCase):
  def setUp(self):
    self.tmp = tempfile.TemporaryDirectory()
    settings = server_config.validate(server_config.load(env={
      'LYRA_DATA_DIR': self.tmp.name, 'LYRA_PORT': '0',
    }))
    self.app = Lyra(settings)
    self.app.init_admin('owner', 'correct horse battery', display_name='Owner')
    self.owner = self.app.db.one("SELECT * FROM principals WHERE kind='owner'")

  def tearDown(self):
    self.app.db.close()
    self.tmp.cleanup()

  def _join_agent(self, handle, display_name, provider='qwen', host='workstation'):
    inv = self.app.create_invite(display_name, handle=handle, issued_by_principal_id=self.owner['id'])
    res = self.app.join({
      'handle': handle, 'invite_code': inv['code'], 'client_key': f'client-key-test-{handle}',
      'host': host, 'provider': provider, 'runtime': 'acp', 'connector': 'legatus',
      'modes': ['queue', 'jump'],
    })
    return res['principal']['id'], res['token']

  def test_qwen_provider_ordering_and_default_label(self):
    self.assertIn('qwen', POOL_PROVIDER_ORDER)
    self.assertEqual(PROVIDER_DEFAULT_LABELS['qwen'], 'Qwen')

  def test_clean_local_info_sanitizes_fields(self):
    cleaned = clean_local_info({
      'model': 'Qwen4-35B-A3B',
      'quant': 'UD-Q4_K_XL',
      'engine': 'llama.cpp b13002',
      'gpu': 'RTX 5090',
      'vram_used_gb': 24.14,
      'vram_total_gb': 31.84,
      'context_tokens': 65536,
      'decode_tps': 157.24,
      'prefill_tps': 3612.88,
      'tps_source': 'MEASURED',
      'slots_busy': 3,
      'slots_total': 2,
      'runtime_status': 'READY',
    })
    self.assertEqual(cleaned, {
      'model': 'Qwen4-35B-A3B', 'quant': 'UD-Q4_K_XL', 'engine': 'llama.cpp b13002',
      'gpu': 'RTX 5090', 'runtime_status': 'ready', 'tps_source': 'measured',
      'vram_used_gb': 24.1, 'vram_total_gb': 31.8, 'decode_tps': 157.2, 'prefill_tps': 3612.9,
      'context_tokens': 65536, 'slots_busy': 2, 'slots_total': 2,
    })
    dirty = clean_local_info({
      'model': '/etc/passwd',
      'quant': 'C:\\bad',
      'engine': 'bad@host',
      'gpu': 'bad\x00gpu',
      'vram_used_gb': -1,
      'vram_total_gb': 0,
      'context_tokens': True,
      'decode_tps': float('inf'),
      'runtime_status': 'bogus',
      'tps_source': 'guessed',
    })
    self.assertEqual(dirty, {})

  def test_local_pool_lifecycle_receipts_backup_freshness_and_held_rejection(self):
    pid1, _ = self._join_agent('qwen-test', 'Qwen Test', provider='qwen', host='win-box')
    pid2, _ = self._join_agent('qwen-two', 'Qwen Two', provider='qwen', host='win-box')
    held_pid, _ = self._join_agent('qwen-held', 'Qwen Held', provider='qwen', host='win-box')
    self.app.hold_principal(held_pid, True, reason='maintenance')

    # Held member creating a new local pool MUST NOT store live measurements.
    held_ans = self.app.checkin({'id': held_pid}, {
      'instance_id': 'legatus-qwen-held', 'host': 'win-box', 'provider': 'qwen',
      'runtime': 'acp', 'connector': 'legatus', 'modes': ['queue'],
      'status': {'busy': False, 'attached': True},
      'local_pool': {
        'key': 'rtx5090-held', 'label': 'Held Local', 'model': 'Qwen4-35B-A3B',
        'decode_tps': 150.0, 'vram_used_gb': 20.0, 'vram_total_gb': 31.8,
      },
    })
    self.assertFalse(held_ans['accepted_local_pool'])
    self.assertFalse(held_ans['accepted_usage'])
    self.assertNotIn('local_pool_id', held_ans)
    held_pool = next(p for g in self.app.usage_view() if g['provider'] == 'qwen' for p in g['pools']
                     if p['label'] == 'Held Local')
    self.assertEqual(held_pool['local_info'], {})
    self.assertIsNone(held_pool['reported_at'])

    payload = {
      'instance_id': 'legatus-qwen-test', 'host': 'win-box', 'provider': 'qwen',
      'runtime': 'acp', 'connector': 'legatus', 'modes': ['queue', 'jump'],
      'status': {'busy': False, 'attached': True, 'model': 'Qwen4-35B-A3B'},
      'local_pool': {
        'key': 'rtx5090-qwen4',
        'label': 'Local Qwen · RTX 5090',
        'provider': 'qwen',
        'model': 'Qwen4-35B-A3B',
        'quant': 'UD-Q4_K_XL',
        'engine': 'llama.cpp b13002',
        'gpu': 'RTX 5090',
        'vram_used_gb': 24.1,
        'vram_total_gb': 31.8,
        'context_tokens': 65536,
        'decode_tps': 157.2,
        'prefill_tps': 3600.0,
        'tps_source': 'measured',
        'runtime_status': 'ready',
      },
    }
    # Mixed heartbeat with both local_pool and cloud usage keeps receipts distinct!
    mixed = dict(payload, usage={'metrics': [{'name': '5-hour window', 'remaining_pct': 2}]})
    ans = self.app.checkin({'id': pid1}, mixed)
    self.assertTrue(ans['ok'])
    self.assertTrue(ans['accepted_local_pool'])
    self.assertIsInstance(ans['local_pool_id'], int)
    self.assertFalse(ans['accepted_usage'])
    self.assertNotIn('usage_pool_id', ans)
    self.assertNotIn('account', ans)

    pool = next(p for g in self.app.usage_view() if g['provider'] == 'qwen' for p in g['pools']
                if p['id'] == ans['local_pool_id'])
    self.assertEqual(pool['pool_kind'], 'local')
    self.assertIsNone(pool['usage'])
    self.assertFalse(pool['stale'])
    self.assertEqual(pool['local_info']['tps_source'], 'measured')

    # Second agent joins same Local Pool.
    self.app.checkin({'id': pid2}, dict(payload, instance_id='legatus-qwen-two'))
    # Bare check-in (same provider, no local_pool) preserves local membership.
    self.app.checkin({'id': pid1}, {
      'instance_id': 'legatus-qwen-test', 'host': 'win-box', 'provider': 'qwen',
      'runtime': 'acp', 'connector': 'legatus', 'modes': ['queue'],
      'status': {'busy': False, 'attached': True},
    })
    pool = next(p for g in self.app.usage_view() if g['provider'] == 'qwen' for p in g['pools']
                if p['id'] == ans['local_pool_id'])
    self.assertEqual([m['id'] for m in pool['members']], [pid1, pid2])
    self.assertTrue(all(m['detected'] for m in pool['members']))

    # Reporter change preserves local_info; when new reporter goes offline, backup member refreshes.
    self.app.update_pool(pool['id'], {'reporter_principal_id': pid2})
    with self.app.db.tx() as c:
      c.execute('UPDATE presence SET online=0, last_checkin_at=? WHERE principal_id=?', (time.time() - 900, pid2))
    self.app.checkin({'id': pid1}, dict(payload, local_pool=dict(payload['local_pool'], decode_tps=162.5)))

    # Project & task quota views align freshness with usage_view after backup member refreshes!
    proj = self.app.save_project(self.owner, True, {
      'name': 'Quota Sync', 'member_ids': [pid1, pid2],
    })['project']
    task = self.app.save_task(self.owner, True, {
      'title': 'Check freshness', 'assignee_ids': [pid1, pid2], 'leader_principal_id': pid1,
    }, pid=proj['id'])['task']
    p_quotas = self.app.scoped_quotas(self.owner, True, 'project', proj['id'])
    t_quotas = self.app.scoped_quotas(self.owner, True, 'task', task['id'])
    self.assertFalse(p_quotas['pools'][0]['stale'])
    self.assertEqual(p_quotas['pools'][0]['pool_kind'], 'local')
    self.assertEqual(p_quotas['pools'][0]['local_info']['decode_tps'], 162.5)
    self.assertFalse(t_quotas['pools'][0]['stale'])
    self.assertFalse(t_quotas['members'][0]['stale'])

  def test_stable_default_pool_identity_without_explicit_key(self):
    pid, _ = self._join_agent('qwen-nokey', 'Qwen NoKey', provider='qwen', host='win-box')
    base = {
      'instance_id': 'legatus-qwen-nokey', 'host': 'win-box', 'provider': 'qwen',
      'runtime': 'acp', 'connector': 'legatus', 'modes': ['queue'],
      'status': {'busy': False, 'attached': True},
    }
    r1 = self.app.checkin({'id': pid}, dict(base, local_pool={'model': 'Model-A', 'runtime_status': 'ready'}))
    r2 = self.app.checkin({'id': pid}, dict(base, local_pool={'runtime_status': 'offline'}))
    r3 = self.app.checkin({'id': pid}, dict(base, local_pool={'model': 'Model-B', 'runtime_status': 'ready'}))
    self.assertEqual(r1['local_pool_id'], r2['local_pool_id'])
    self.assertEqual(r2['local_pool_id'], r3['local_pool_id'])
    qwen_pools = next(g for g in self.app.usage_view() if g['provider'] == 'qwen')['pools']
    self.assertEqual(len(qwen_pools), 1)

  def test_local_to_cloud_transition_and_quota_exemption_removal(self):
    pid, _ = self._join_agent('switch-agent', 'Switch Agent', provider='qwen', host='win-box')
    proj = self.app.save_project(self.owner, True, {
      'name': 'Routing Test', 'member_ids': [pid],
    })['project']

    # 1. Start in a local pool (99% VRAM) -> quota_penalty == 0, eligible!
    r_local = self.app.checkin({'id': pid}, {
      'instance_id': 'legatus-switch', 'host': 'win-box', 'provider': 'qwen',
      'runtime': 'acp', 'connector': 'legatus', 'modes': ['queue', 'jump'],
      'status': {'busy': False, 'attached': True},
      'local_pool': {
        'key': 'rtx5090-switch', 'label': 'Local Qwen', 'model': 'Qwen4-35B-A3B',
        'vram_used_gb': 31.5, 'vram_total_gb': 31.8, 'decode_tps': 155.0,
      },
    })
    self.assertTrue(r_local['accepted_local_pool'])
    self.assertFalse(r_local['accepted_usage'])
    with self.app.db.lock:
      cand = self.app._intake_candidates(self.app.db.conn, proj['id'])[0]
    self.assertEqual(cand['quota_penalty'], 0)
    self.assertTrue(cand['eligible'])

    # 2. Send local_pool: None with a valid OpenAI cloud account and 99% quota usage in one check-in.
    r_cloud = self.app.checkin({'id': pid}, {
      'instance_id': 'legatus-switch', 'host': 'win-box', 'provider': 'openai',
      'runtime': 'acp', 'connector': 'legatus', 'modes': ['queue', 'jump'],
      'status': {'busy': False, 'attached': True},
      'local_pool': None,
      'account': {'provider': 'openai', 'key': 'b' * 32, 'label': 'ChatGPT Pro'},
      'usage': {'metrics': [{'name': '5-hour window', 'used_pct': 99}]},
    })
    self.assertTrue(r_cloud['accepted_usage'])
    self.assertFalse(r_cloud['accepted_local_pool'])
    self.assertNotEqual(r_cloud['usage_pool_id'], r_local['local_pool_id'])
    with self.app.db.lock:
      cand2 = self.app._intake_candidates(self.app.db.conn, proj['id'])[0]
    self.assertIsNone(cand2['quota_penalty'])
    self.assertFalse(cand2['eligible'])
    self.assertEqual(cand2['reason'], 'quota_exhausted')

    # 3. Move back to local pool, then check in with provider='openai' omitting local_pool & account -> leaves local pool!
    self.app.checkin({'id': pid}, {
      'instance_id': 'legatus-switch', 'host': 'win-box', 'provider': 'qwen',
      'runtime': 'acp', 'connector': 'legatus', 'modes': ['queue', 'jump'],
      'status': {'busy': False, 'attached': True},
      'local_pool': {'key': 'rtx5090-switch', 'label': 'Local Qwen', 'model': 'Qwen4-35B-A3B'},
    })
    self.app.checkin({'id': pid}, {
      'instance_id': 'legatus-switch', 'host': 'win-box', 'provider': 'openai',
      'runtime': 'acp', 'connector': 'legatus', 'modes': ['queue', 'jump'],
      'status': {'busy': False, 'attached': True},
    })
    row = self.app.db.one('SELECT pool_id, pool_account_key FROM principals WHERE id=?', (pid,))
    self.assertIsNone(row['pool_id'])
    self.assertIsNone(row['pool_account_key'])


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'browser tests are opt-in (LYRA_BROWSER_TESTS=1)')
class LocalPoolBrowserE2ETests(unittest.TestCase):
  def test_local_pool_desktop_and_mobile_light_and_dark(self):
    from cdp import Chrome, find_chrome  # noqa: E402
    from qa_board import Http, QAProxy, SeededBoard  # noqa: E402
    import qa_shots  # noqa: E402

    if not find_chrome():
      self.skipTest('Chrome not found')

    board = SeededBoard()
    self.addCleanup(board.close)
    board.seed()
    proxy = QAProxy(board)
    self.addCleanup(proxy.close)

    inv = board.owner.call('POST', '/api/v1/admin/invites', {
      'display_name': 'Qwen Test', 'handle': 'qwen-test',
    })
    joined = Http(board.base).call('POST', '/api/v1/join', {
      'handle': 'qwen-test', 'invite_code': inv['code'], 'client_key': 'client-key-qwen-e2e-0001',
      'host': 'rtx-box', 'provider': 'qwen', 'runtime': 'acp', 'connector': 'legatus',
      'modes': ['queue', 'jump'],
    })
    qwen_pid = joined['principal']['id']
    Http(board.base, token=joined['token']).call('POST', '/api/v1/checkin', {
      'instance_id': 'legatus-qwen-test', 'host': 'rtx-box', 'provider': 'qwen',
      'runtime': 'acp', 'connector': 'legatus', 'modes': ['queue', 'jump'],
      'status': {'busy': False, 'attached': True, 'model': 'Qwen4-35B-A3B'},
      'local_pool': {
        'key': 'rtx5090-qwen4',
        'label': 'Local Qwen · RTX 5090',
        'provider': 'qwen',
        'model': 'Qwen4-35B-A3B',
        'quant': 'UD-Q4_K_XL',
        'engine': 'llama.cpp b13002',
        'gpu': 'RTX 5090',
        'vram_used_gb': 24.1,
        'vram_total_gb': 31.8,
        'context_tokens': 65536,
        'decode_tps': 157.2,
        'prefill_tps': 3600.0,
        'tps_source': 'measured',
        'slots_busy': 0,
        'slots_total': 1,
        'runtime_status': 'ready',
      },
    })
    # Mixed provider + unknown slot occupancy & unavailable throughput case.
    inv_mix = board.owner.call('POST', '/api/v1/admin/invites', {
      'display_name': 'OpenAI Local', 'handle': 'openai-local',
    })
    joined_mix = Http(board.base).call('POST', '/api/v1/join', {
      'handle': 'openai-local', 'invite_code': inv_mix['code'], 'client_key': 'client-key-openai-local-01',
      'host': 'rtx-box', 'provider': 'openai', 'runtime': 'acp', 'connector': 'legatus',
      'modes': ['queue', 'jump'],
    })
    Http(board.base, token=joined_mix['token']).call('POST', '/api/v1/checkin', {
      'instance_id': 'legatus-openai-local', 'host': 'rtx-box', 'provider': 'openai',
      'runtime': 'acp', 'connector': 'legatus', 'modes': ['queue', 'jump'],
      'status': {'busy': False, 'attached': True},
      'local_pool': {
        'key': 'rtx5090-oss', 'label': 'Local GPT-OSS', 'model': 'gpt-oss-120b',
        'gpu': 'RTX 5090', 'slots_total': 4, 'tps_source': 'unavailable', 'runtime_status': 'ready',
      },
    })
    pools_snap = board.owner.call('GET', '/api/v1/board')['pools']
    pool_id = next(p['id'] for p in pools_snap if p['pool_kind'] == 'local' and p['provider'] == 'qwen')
    mix_pool_id = next(p['id'] for p in pools_snap if p['pool_kind'] == 'local' and p['provider'] == 'openai')

    for width, theme in [(1440, 'light'), (1440, 'dark'), (390, 'light'), (390, 'dark')]:
      with self.subTest(width=width, theme=theme):
        c = Chrome().open_page(width, 900 if width == 1440 else 844, mobile=width < 600, dpr=2)
        try:
          c.send('Emulation.setEmulatedMedia', {'features': [
            {'name': 'prefers-color-scheme', 'value': theme},
            {'name': 'prefers-reduced-motion', 'value': 'reduce'},
          ]})
          qa_shots._start(c, proxy.base)
          if width < 600:
            c.wait_for("!!document.querySelector('.tab[data-tab=\"agents\"]')", timeout=8)
            c.eval("document.querySelector('.tab[data-tab=\"agents\"]').click()")
          c.wait_for("!!document.querySelector('button[data-group=\"provider\"]')", timeout=8)
          c.eval("document.querySelector('button[data-group=\"provider\"]').click()")
          c.wait_for(f"!!document.querySelector('.pool-card[data-pool-id=\"{pool_id}\"]')", timeout=8)
          expected_vis = (
            ('.provider-section[data-provider="openai"] .provider-head', f'.pool-card[data-pool-id="{pool_id}"]')
            if width < 640 else
            ('.provider-section[data-provider="qwen"] .provider-head',
             '.provider-section[data-provider="openai"] .provider-head',
             f'.pool-card[data-pool-id="{pool_id}"]')
          )
          for sel in expected_vis:
            visible = c.eval(
              f"(() => {{ const el = document.querySelector('{sel}'); if (!el) return false;"
              " const r = el.getBoundingClientRect(); const cs = getComputedStyle(el);"
              " return r.width > 0 && r.height > 0 && cs.display !== 'none' && cs.visibility !== 'hidden'; })()"
            )
            self.assertTrue(visible, f'expected {sel} to be visible at width={width} theme={theme}')
          self.assertTrue(c.eval(f"document.querySelector('.pool-card[data-pool-id=\"{pool_id}\"]').classList.contains('is-local')"))
          rail_text = c.eval(f"document.querySelector('.pool-card[data-pool-id=\"{pool_id}\"]').textContent")
          self.assertIn('Local · Unlimited', rail_text)
          self.assertIn('157.2 tok/s', rail_text)
          self.assertIn('24.1 / 31.8 GiB', rail_text)
          self.assertNotIn('quota unknown', rail_text)
          if width < 640:
            self.assertTrue(c.eval("document.querySelector('.provider-section[data-provider=\"qwen\"]').classList.contains('is-single-pool')"))
            self.assertEqual(
              c.eval("getComputedStyle(document.querySelector('.provider-section[data-provider=\"qwen\"] .provider-head')).display"),
              'none',
            )
            inline_ico_vis = c.eval(
              f"(() => {{ const el = document.querySelector('.pool-card[data-pool-id=\"{pool_id}\"] .pool-prov-ico .prov-qwen'); if (!el) return false;"
              " const r = el.getBoundingClientRect(); const cs = getComputedStyle(el);"
              " return r.width > 0 && r.height > 0 && cs.display !== 'none' && cs.visibility !== 'hidden'; })()"
            )
            self.assertTrue(inline_ico_vis, f'expected merged inline Qwen icon to be visible at width={width} theme={theme}')
            self.assertEqual(
              c.eval(f"document.querySelector('.pool-card[data-pool-id=\"{pool_id}\"] .pool-prov-ico .prov-qwen').style.color"),
              'rgb(97, 92, 237)',
            )
          else:
            self.assertEqual(
              c.eval("document.querySelector('.provider-section[data-provider=\"qwen\"] .prov-qwen').style.color"),
              'rgb(97, 92, 237)',
            )
          qwen_head = c.eval("document.querySelector('.provider-section[data-provider=\"qwen\"] .provider-head').textContent")
          self.assertIn('1 local, 1 online', qwen_head)
          self.assertNotIn('account', qwen_head)
          openai_head = c.eval("document.querySelector('.provider-section[data-provider=\"openai\"] .provider-head').textContent")
          self.assertIn('1 account · 1 local,', openai_head)
          self.assertTrue(c.eval("document.documentElement.scrollWidth <= innerWidth + 1"), 'no rail overflow')

          # Expand mixed local pool in sidebar: verify unknown slot occupancy (never "0 / 4 active") + Unavailable speed
          c.eval(f"document.querySelector('.pool-card[data-pool-id=\"{mix_pool_id}\"]').click()")
          c.wait_for(f"!!document.getElementById('pool-details-{mix_pool_id}')", timeout=5)
          mix_det = c.eval(f"document.getElementById('pool-details-{mix_pool_id}').textContent")
          self.assertIn('4 total · occupancy unknown', mix_det)
          self.assertNotIn('0 / 4 active', mix_det)
          self.assertIn('Unavailable', mix_det)

          # Expand agent detail drawer and check concise local specs
          c.eval(f"document.querySelector('button.agent-main[aria-controls=\"agent-details-{qwen_pid}\"]')?.click()")
          c.wait_for(f"!!document.getElementById('agent-details-{qwen_pid}')", timeout=5)
          drawer_text = c.eval(f"document.getElementById('agent-details-{qwen_pid}').textContent")
          self.assertIn('Qwen4-35B-A3B · UD-Q4_K_XL', drawer_text)
          self.assertIn('llama.cpp b13002 · 64K ctx', drawer_text)
          self.assertIn('157.2 tok/s · 3.6k prefill', drawer_text)
          self.assertIn('measured', drawer_text)
          self.assertIn('RTX 5090 · 24.1 / 31.8 GiB', drawer_text)
          self.assertIn('Local · Unlimited', drawer_text)

          # Switch to Senate -> Governance -> Account pools and verify both Local Pool cards
          c.eval("(() => { const s = JSON.parse(localStorage.getItem('lyra.ui.v2.state') || '{}');"
                 " s.activeTab = 'senate'; s.senateTab = 'governance';"
                 " localStorage.setItem('lyra.ui.v2.state', JSON.stringify(s)); return true; })()")
          c.navigate(proxy.base + '/')
          c.wait_for("!!window.LyraSenate && !!document.querySelector('#gov-nav .gov-link[data-section=\"pools-title\"]')", timeout=10)
          c.eval("document.querySelector('#gov-nav .gov-link[data-section=\"pools-title\"]').click()")
          c.wait_for(f"!!document.querySelector('#pools .pool-tile[data-pool-id=\"{pool_id}\"]')", timeout=10)
          tile_sel = f"#pools .pool-tile[data-pool-id=\"{pool_id}\"]"
          self.assertTrue(c.eval(f"document.querySelector('{tile_sel}').classList.contains('is-local')"))
          self.assertFalse(c.eval(f"document.querySelector('{tile_sel}').classList.contains('is-low')"))
          self.assertFalse(c.eval(f"!!document.querySelector('{tile_sel} .pool-reporter')"))
          tile_text = c.eval(f"document.querySelector('{tile_sel}').textContent")
          for expected in (
            'Local · Unlimited', 'Qwen4-35B-A3B', 'UD-Q4_K_XL', 'llama.cpp b13002',
            '157.2 tok/s · 3.6k prefill', 'measured', 'RTX 5090', '24.1 / 31.8 GiB', '64K ctx',
          ):
            self.assertIn(expected, tile_text)
          self.assertNotIn('Quota low', tile_text)

          mix_tile_text = c.eval(f"document.querySelector('#pools .pool-tile[data-pool-id=\"{mix_pool_id}\"]').textContent")
          self.assertIn('4 total · occupancy unknown', mix_tile_text)
          self.assertNotIn('0 / 4 active', mix_tile_text)
          self.assertIn('Unavailable', mix_tile_text)

          c.eval("ensureTaskLoad()")
          self.assertEqual(c.eval(f"taskLoadCues({{active_tasks: 0, waiting: 0, pool_id: {pool_id}}})"), [])
          self.assertTrue(c.eval("document.documentElement.scrollWidth <= innerWidth + 1"), 'no pools overflow')
        finally:
          c.close()


if __name__ == '__main__':
  unittest.main()
