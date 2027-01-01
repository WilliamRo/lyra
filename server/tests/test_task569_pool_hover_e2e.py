"""Task #569: Provider Pool and Machine rail cards stay rock-steady under hover, live ticks, and tooltip glides."""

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

import qa_board as board  # noqa: E402
from cdp import CHROME_REQUIRED, Chrome, find_chrome  # noqa: E402

J = json.dumps


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task569PoolHoverE2E(unittest.TestCase):

  @classmethod
  def setUpClass(cls):
    if not find_chrome():
      raise RuntimeError(CHROME_REQUIRED)

  def setUp(self):
    self.home = board.SeededBoard()
    self.addCleanup(self.home.close)
    self.max_pool = self.home.seed_pool('anthropic', 'Claude Max', subscription='Max 20x')
    self.ultra_pool = self.home.seed_pool('google', 'Google AI Ultra')
    self.now = time.time()
    self.home.join(
      'juno', 'Juno', 'mac-studio', 'anthropic', pool=self.max_pool,
      metrics={
        'os': 'macOS 15', 'arch': 'arm64',
        'mem_total_gb': 128, 'mem_used_gb': 52, 'mem_used_pct': 40.6,
        'disk_total_gb': 2000, 'disk_free_gb': 900, 'disk_used_pct': 55.0,
        'gpus': [{'name': 'Apple M3 Ultra', 'util_pct': 22, 'vram_total_gb': 96, 'vram_used_gb': 30, 'vram_used_pct': 31.3}],
      },
      status={'model': 'Opus 5.5', 'busy': False, 'context_pct': 25},
      usage={'metrics': [
        {'name': 'Weekly window', 'used_pct': 92, 'resets_at': self.now + 72 * 3600},
        {'name': '5-hour window', 'used_pct': 45, 'resets_at': self.now + 2 * 3600},
      ]},
    )
    self.home.join(
      'nova', 'Nova', 'mac-studio', 'google', pool=self.ultra_pool,
      status={'model': 'Gemini 3.1 Pro', 'busy': False, 'context_pct': 18},
      usage={'metrics': [
        {'name': 'Gemini Weekly', 'group': 'Gemini', 'remaining_pct': 40, 'used_pct': 60, 'resets_at': self.now + 48 * 3600},
        {'name': 'Gemini 5-hour', 'group': 'Gemini', 'remaining_pct': 65, 'used_pct': 35, 'resets_at': self.now + 3 * 3600},
        {'name': 'Claude/GPT Weekly', 'group': 'Claude/GPT', 'remaining_pct': 8, 'used_pct': 92, 'resets_at': self.now + 60 * 3600},
      ]},
    )
    self.home.owner.call('PATCH', f'/api/v1/admin/pools/{self.max_pool}', {'reporter_principal_id': self.home.ids['juno']})
    self.home.owner.call('PATCH', f'/api/v1/admin/pools/{self.ultra_pool}', {'reporter_principal_id': self.home.ids['nova']})
    self.home.checkin('juno', **self.home.live['juno'])
    self.home.checkin('nova', **self.home.live['nova'])
    self.c = None
    self.addCleanup(lambda: self.c and self.c.close())

  def open_agents(self, mode='provider'):
    self.c = c = Chrome().open_page(1440, 900)
    name, _, value = self.home.owner.cookie.partition('=')
    c.send('Network.setCookie', {'name': name, 'value': value, 'domain': '127.0.0.1', 'path': '/'})
    c.navigate(self.home.base + '/')
    c.wait_for("!!S.board && document.querySelectorAll('#roster .agent').length >= 2", timeout=15)
    c.eval(f"document.querySelector('.seg-btn[data-group={J(mode)}]').click()")
    if mode == 'provider':
      c.wait_for("!!window.LyraProviderRoster && document.querySelectorAll('.pool-card .qbar').length >= 5", timeout=15)
    else:
      c.wait_for("!!document.querySelector('.rail-card[data-host=\"mac-studio\"]')", timeout=15)
    return c

  def move(self, x, y):
    self.c.send('Input.dispatchMouseEvent', {'type': 'mouseMoved', 'x': x, 'y': y})

  def click_at(self, x, y):
    self.move(x, y)
    for kind in ('mousePressed', 'mouseReleased'):
      self.c.send('Input.dispatchMouseEvent', {'type': kind, 'x': x, 'y': y, 'button': 'left', 'clickCount': 1})

  def key(self, key, code, vk, modifiers=0, text=None):
    for kind in ('keyDown', 'keyUp'):
      self.c.send('Input.dispatchKeyEvent', {
        'type': kind, 'key': key, 'code': code, 'windowsVirtualKeyCode': vk, 'modifiers': modifiers,
        **({'text': text} if text and kind == 'keyDown' else {}),
      })

  def install_tip_probe(self):
    self.c.eval("""(() => {
      const tip = document.getElementById('lyra-tip');
      window.__tipProbe = { hiddenFlips: 0, animStarts: 0 };
      if (window.__tipObs) window.__tipObs.disconnect();
      window.__tipObs = new MutationObserver((recs) => {
        for (const r of recs) if (r.attributeName === 'hidden') window.__tipProbe.hiddenFlips++;
      });
      window.__tipObs.observe(tip, { attributes: true, attributeFilter: ['hidden'] });
      if (!window.__tipAnimBound) {
        window.__tipAnimBound = true;
        tip.addEventListener('animationstart', (e) => {
          if (e.animationName === 'lyra-tip-in' && window.__tipProbe) window.__tipProbe.animStarts++;
        });
      }
    })()""")

  def test_pool_card_hover_survives_live_updates_bar_glides_and_expand(self):
    c = self.open_agents('provider')
    max_sel = f'.pool-card[data-pool-id="{self.max_pool}"]'
    ultra_sel = f'.pool-card[data-pool-id="{self.ultra_pool}"]'
    rects = c.eval(f"""(() => {{
      const card = document.querySelector({J(max_sel)});
      const q0 = card.querySelector('.qbar[data-window="Week"]');
      const q1 = card.querySelector('.qbar[data-window="5h"]');
      const uCard = document.querySelector({J(ultra_sel)});
      const u0 = uCard.querySelector('.qbar[data-group="Gemini"][data-window="Week"]');
      const u1 = uCard.querySelector('.qbar[data-group="Gemini"][data-window="5h"]');
      window.__poolCard0 = card;
      window.__q0 = q0;
      window.__q1 = q1;
      return {{
        card: card.getBoundingClientRect().toJSON(),
        q0: q0.getBoundingClientRect().toJSON(),
        q1: q1.getBoundingClientRect().toJSON(),
        uCard: uCard.getBoundingClientRect().toJSON(),
        u0: u0.getBoundingClientRect().toJSON(),
        u1: u1.getBoundingClientRect().toJSON(),
      }};
    }})()""")
    # Adjacent desktop bars share a contiguous hitbox (no dead gap between Week and 5h).
    self.assertAlmostEqual(rects['q0']['bottom'], rects['q1']['top'], delta=0.5, msg=rects)
    self.assertAlmostEqual(rects['u0']['bottom'], rects['u1']['top'], delta=0.5, msg=rects)

    mx = rects['q0']['x'] + rects['q0']['width'] / 2
    my = rects['q0']['y'] + rects['q0']['height'] / 2
    self.move(mx, my)
    c.wait_for("!!window.LyraTooltip && !document.getElementById('lyra-tip').hidden", timeout=8)
    # Wait for the initial 120ms cold entrance animation to settle before counting restarts.
    time.sleep(0.2)
    self.install_tip_probe()

    # 1) Live tickAges() + renderAgents() + real SSE usage update must keep DOM identity, :hover, and #lyra-tip steady.
    c.eval('tickAges(); renderAgents();')
    updated_usage = {'metrics': [
      {'name': 'Weekly window', 'used_pct': 93, 'resets_at': self.now + 72 * 3600 - 180},
      {'name': '5-hour window', 'used_pct': 47, 'resets_at': self.now + 2 * 3600 - 180},
    ]}
    self.home.checkin('juno', **{**self.home.live['juno'], 'usage': updated_usage})
    week_val_sel = max_sel + ' .qbar[data-window="Week"] .qbar-val'
    c.wait_for(f"document.querySelector({J(week_val_sel)})?.textContent === '7%'", timeout=8)
    c.wait_for("document.getElementById('lyra-tip').textContent.includes('7% left')", timeout=4)

    after_live = c.eval(f"""(() => {{
      const card = document.querySelector({J(max_sel)});
      const tip = document.getElementById('lyra-tip');
      return {{
        sameCard: card === window.__poolCard0,
        sameQ0: card.querySelector('.qbar[data-window="Week"]') === window.__q0,
        sameQ1: card.querySelector('.qbar[data-window="5h"]') === window.__q1,
        hover: card.matches(':hover'),
        tipHidden: tip.hidden,
        tipText: tip.textContent,
        probe: window.__tipProbe,
      }};
    }})()""")
    self.assertTrue(after_live['sameCard'], after_live)
    self.assertTrue(after_live['sameQ0'], after_live)
    self.assertTrue(after_live['sameQ1'], after_live)
    self.assertTrue(after_live['hover'], after_live)
    self.assertFalse(after_live['tipHidden'], after_live)
    self.assertIn('Weekly window: 7% left', after_live['tipText'])
    self.assertEqual(after_live['probe'], {'hiddenFlips': 0, 'animStarts': 0}, after_live)

    # 2) Glide pointer across card header -> Week -> 5h -> right edge and back: no flicker, no x-jump, no gap card flash.
    y_header = int(rects['card']['y'] + 10)
    y_q0_mid = int(rects['q0']['y'] + rects['q0']['height'] / 2)
    y_q1_mid = int(rects['q1']['y'] + rects['q1']['height'] / 2)
    points = [(mx, y) for y in range(y_header, y_q1_mid + 1, 2)]
    points += [(x, y_q1_mid) for x in range(int(mx), int(rects['card']['right'] - 1), 6)]
    points += [(mx, y) for y in range(y_q1_mid, y_q0_mid - 1, -2)]
    lefts, bar_glide_texts = set(), []
    for px, py in points:
      self.move(px, py)
      st = c.eval("""(() => {
        const tip = document.getElementById('lyra-tip');
        return { hidden: tip.hidden, left: Math.round(parseFloat(tip.style.left) * 10) / 10, side: tip.dataset.side, text: tip.textContent };
      })()""")
      self.assertFalse(st['hidden'], (px, py, st))
      self.assertEqual(st['side'], 'right', (px, py, st))
      lefts.add(st['left'])
      if px == mx and y_q0_mid <= py <= y_q1_mid:
        bar_glide_texts.append(st['text'])
    self.assertEqual(len(lefts), 1, f'tooltip jumped horizontally across card/bars: {sorted(lefts)}')
    self.assertGreaterEqual(next(iter(lefts)), rects['card']['right'] + 7.0)
    # Moving strictly between Week and 5h never flashes the parent Claude Max card tooltip.
    self.assertTrue(all(not t.startswith('Claude Max') for t in bar_glide_texts), bar_glide_texts)
    self.assertTrue(any(t.startswith('Weekly window:') for t in bar_glide_texts), bar_glide_texts)
    self.assertTrue(any(t.startswith('5-hour window:') for t in bar_glide_texts), bar_glide_texts)
    self.assertEqual(c.eval('window.__tipProbe'), {'hiddenFlips': 0, 'animStarts': 0})

    # 3) Grouped pool card (Google AI Ultra): Week -> 5h inside Gemini stays steady with 0 flips and fixed left.
    umx = rects['u0']['x'] + rects['u0']['width'] / 2
    u_lefts = set()
    for py in range(int(rects['u0']['y'] + rects['u0']['height'] / 2), int(rects['u1']['y'] + rects['u1']['height'] / 2) + 1, 2):
      self.move(umx, py)
      st = c.eval("(() => { const t = document.getElementById('lyra-tip'); return { hidden: t.hidden, left: Math.round(parseFloat(t.style.left) * 10) / 10, text: t.textContent }; })()")
      self.assertFalse(st['hidden'], (py, st))
      self.assertFalse(st['text'].startswith('Google AI Ultra'), st)
      u_lefts.add(st['left'])
    self.assertEqual(len(u_lefts), 1, u_lefts)
    self.assertEqual(c.eval('window.__tipProbe'), {'hiddenFlips': 0, 'animStarts': 0})

    # 4) Leaving the card hides #lyra-tip cleanly.
    self.move(900, 500)
    c.wait_for("document.getElementById('lyra-tip').hidden", timeout=4)

    # 5) Click-to-expand and keyboard focus preserve exact DOM identity across expand, live renderAgents(), and Enter collapse.
    self.click_at(rects['card']['x'] + 24, y_header)
    c.wait_for(f"document.querySelector({J(max_sel)}).getAttribute('aria-expanded') === 'true' && !!document.getElementById('pool-details-{self.max_pool}')", timeout=8)
    c.eval('renderAgents();')
    expanded_state = c.eval(f"""(() => {{
      const card = document.querySelector({J(max_sel)});
      return {{ sameCard: card === window.__poolCard0, focused: document.activeElement === card, expanded: card.getAttribute('aria-expanded') }};
    }})()""")
    self.assertEqual(expanded_state, {'sameCard': True, 'focused': True, 'expanded': 'true'})
    self.key('Enter', 'Enter', 13, text='\r')
    c.wait_for(f"document.querySelector({J(max_sel)}).getAttribute('aria-expanded') === 'false'", timeout=6)
    self.assertTrue(c.eval(f"document.querySelector({J(max_sel)}) === window.__poolCard0 && document.activeElement === window.__poolCard0"))

  def test_host_rail_card_hover_and_context_menu_survive_live_updates(self):
    c = self.open_agents('machine')
    host_sel = '.rail-card[data-host="mac-studio"]'
    rects = c.eval(f"""(() => {{
      const card = document.querySelector({J(host_sel)});
      const gpu = card.querySelector('.mini-meter.is-gpu');
      window.__hostCard0 = card;
      return {{ card: card.getBoundingClientRect().toJSON(), gpu: gpu.getBoundingClientRect().toJSON() }};
    }})()""")
    hx, hy = rects['card']['x'] + 24, rects['card']['y'] + 14
    self.move(hx, hy)
    c.wait_for("!!window.LyraTooltip && !document.getElementById('lyra-tip').hidden", timeout=8)
    time.sleep(0.2)
    self.install_tip_probe()

    # Live telemetry update + host alias rename via server SSE must patch host card in place.
    new_metrics = {**self.home.live['juno']['metrics'], 'mem_used_gb': 76, 'mem_used_pct': 59.4}
    self.home.checkin('juno', **{**self.home.live['juno'], 'metrics': new_metrics})
    self.home.owner.call('PUT', '/api/v1/admin/hosts/mac-studio', {'display_name': 'Lab Studio'})
    c.wait_for(f"document.querySelector({J(host_sel + ' .rail-name')})?.textContent === 'Lab Studio'", timeout=8)
    c.wait_for("document.getElementById('lyra-tip').textContent.includes('Lab Studio')", timeout=4)

    state = c.eval(f"""(() => {{
      const card = document.querySelector({J(host_sel)});
      const tip = document.getElementById('lyra-tip');
      return {{
        sameCard: card === window.__hostCard0,
        hover: card.matches(':hover'),
        tipHidden: tip.hidden,
        tipLeft: Math.round(parseFloat(tip.style.left) * 10) / 10,
        probe: window.__tipProbe,
      }};
    }})()""")
    self.assertTrue(state['sameCard'], state)
    self.assertTrue(state['hover'], state)
    self.assertFalse(state['tipHidden'], state)
    self.assertEqual(state['probe'], {'hiddenFlips': 0, 'animStarts': 0}, state)

    # Moving to the GPU mini-meter inside the host card keeps the exact same left anchor and zero hidden flips.
    self.move(rects['gpu']['x'] + rects['gpu']['width'] / 2, rects['gpu']['y'] + rects['gpu']['height'] / 2)
    gpu_state = c.eval("""(() => {
      const tip = document.getElementById('lyra-tip');
      return { hidden: tip.hidden, left: Math.round(parseFloat(tip.style.left) * 10) / 10, text: tip.textContent, probe: window.__tipProbe };
    })()""")
    self.assertFalse(gpu_state['hidden'], gpu_state)
    self.assertEqual(gpu_state['left'], state['tipLeft'], gpu_state)
    self.assertIn('Apple M3 Ultra', gpu_state['text'])
    self.assertEqual(gpu_state['probe'], {'hiddenFlips': 0, 'animStarts': 0}, gpu_state)

    # Click-to-expand and keyboard Shift+F10 context menu still work on the patched card with refreshed host datum.
    self.click_at(hx, hy)
    c.wait_for(f"document.querySelector({J(host_sel)}).getAttribute('aria-expanded') === 'true'", timeout=6)
    self.assertTrue(c.eval(f"document.querySelector({J(host_sel)}) === window.__hostCard0 && document.activeElement === window.__hostCard0"))
    self.key('F10', 'F10', 121, modifiers=8)  # Shift+F10 opens host context menu
    c.wait_for("!!document.querySelector('[role=\"menu\"]:not([hidden])')", timeout=8)
    self.key('Escape', 'Escape', 27)
    c.wait_for("!document.querySelector('[role=\"menu\"]:not([hidden])')", timeout=6)


if __name__ == '__main__':
  unittest.main()
