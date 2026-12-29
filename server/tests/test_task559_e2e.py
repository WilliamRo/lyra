"""Inline sizing in real sandboxed Chrome frames. Count DOM writes, not just final pixels."""
import json
import os
from pathlib import Path
import sys
import time
import unittest

TESTS = Path(__file__).resolve().parent
if str(TESTS) not in sys.path:
  sys.path.insert(0, str(TESTS))

import test_task351_e2e as widgets  # noqa: E402


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome')
class InlineResize(unittest.TestCase):
  setUp = widgets.Task351E2E.setUp
  page = widgets.Task351E2E.page
  open_conv = widgets.Task351E2E.open_conv
  send_widget = widgets.Task351E2E.send_widget
  card = widgets.Task351E2E.card
  ready = widgets.Task351E2E.ready
  frame_eval = widgets.Task351E2E.frame_eval

  def mount(self, body):
    mid = self.send_widget('dario', '<title>Resize</title>' + body, height_hint=600)['id']
    c = self.c = self.page(1440, 1000)  # desktop cap = 640
    self.open_conv(c)
    self.ready(c, mid)
    c.eval(f'window.tile = document.querySelector({json.dumps(self.card(mid))}); true')
    c.eval("""window.frameEl = tile.querySelector('iframe');
      window.changes = [0, 0];
      new MutationObserver(rs => { changes[0] += rs.length; })
        .observe(frameEl, {attributes: true, attributeFilter: ['style']});
      new MutationObserver(rs => {
        for (const r of rs) for (const n of [...r.addedNodes, ...r.removedNodes])
          if (n.classList?.contains('lw-more')) changes[1]++;
      }).observe(tile, {childList: true, subtree: true}); true""")
    return c

  def inside(self, code):
    return self.frame_eval(self.c, 'Resize', code + '; true')

  def stable(self, height, duration, more=False):
    self.c.eval('changes.fill(0)')
    time.sleep(duration)
    actual = self.c.eval("""[...changes, frameEl === tile.querySelector('iframe'),
      frameEl.style.height, tile.querySelector('.lw-body').style.height,
      Math.round(frameEl.getBoundingClientRect().height), !!tile.querySelector('.lw-more')]""")
    self.assertEqual(actual, [0, 0, True, f'{height}px', f'{height}px', height, more])

  def test_explicit_before_bridge_ready(self):
    self.mount('''<style>html,body {height:100%;margin:0}</style>
      <script>LyraWidget.resize(420)</script>''')
    time.sleep(.5)
    self.stable(420, .3)

  def test_explicit_precedence_then_automatic(self):
    c = self.mount("""<style>html,body {height:100%;margin:0}</style><body>
      <script>
      function sync() { LyraWidget.resize(devicePixelRatio > 1 ? 512 : 479.5); }
      LyraWidget.onViewport(sync);
      addEventListener('resize', sync);
      </script>""")
    time.sleep(.5)
    self.stable(480, .4)
    c.send('Emulation.setDeviceMetricsOverride', dict(width=1280, height=960, deviceScaleFactor=2, mobile=False))
    time.sleep(.5)
    self.stable(512, .4)
    self.inside("""removeEventListener('resize', sync);
      document.documentElement.style.height = document.body.style.height = '320px'""")
    time.sleep(.25)
    self.assertEqual(c.eval('frameEl.style.height'), '512px')
    self.inside('LyraWidget.resize()')
    c.wait_for("frameEl.style.height === '320px'")
    self.inside("document.documentElement.style.height = '360px'")
    c.wait_for("frameEl.style.height === '360px'")

  def test_cap_feedback_does_not_toggle_show_all(self):
    c = self.mount("""<style>body {margin:0;height:650px}
      :root[data-capped="1"] body {height:630px}</style><body>Details""")
    time.sleep(.45)
    self.stable(640, 1.8, more=True)
    self.inside("document.body.style.height = '280px'")
    c.wait_for("frameEl.style.height === '280px' && !tile.querySelector('.lw-more')")
    # Cross the threshold from below, then wait past expiry to detect a delayed re-probe.
    self.inside("document.body.style.height = ''")
    time.sleep(.45)
    self.stable(640, 1.8, more=True)

  def test_quick_expand_then_collapse_releases_cap(self):
    c = self.mount('<body style="margin:0;height:280px">Details')
    c.wait_for("frameEl.style.height === '280px'")
    self.inside("""document.body.style.height = '800px';
      setTimeout(() => { document.body.style.height = '280px'; }, 350)""")
    c.wait_for("frameEl.style.height === '640px' && tile._lw.capped && !!tile.querySelector('.lw-more')")
    c.wait_for("frameEl.style.height === '280px' && !tile._lw.capped && !tile.querySelector('.lw-more')",
               timeout=1.2)
    self.stable(280, 1.8)  # stay collapsed past the 1.5 s pin timeout

  def test_rapid_reversals_and_real_resizes(self):
    c = self.mount("""<script>
      let high = false;
      window.churn = setInterval(() => LyraWidget.resize((high = !high) ? 440 : 400), 30);
      </script>""")
    time.sleep(.6)
    self.stable(440, .95)
    self.inside('clearInterval(churn); LyraWidget.resize(400)')
    c.wait_for("frameEl.style.height === '400px'", timeout=2)
    self.inside('LyraWidget.resize(315)')
    c.wait_for("frameEl.style.height === '315px'")
    # Finish on a suppressed low request. A width change alone should release the hold.
    self.inside('for (const h of [400,440,400,440,400,440,400]) LyraWidget.resize(h)')
    time.sleep(.15)
    self.assertEqual(c.eval("frameEl.style.height"), '440px')
    c.eval("tile.style.width = '405px'; true")
    c.wait_for("frameEl.style.height === '400px'", timeout=.35)
