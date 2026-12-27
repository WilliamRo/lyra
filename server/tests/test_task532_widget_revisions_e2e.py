"""Task #532. Real board, sandbox shell, modal, reload and retained public state."""
import json
import os
from pathlib import Path
import sys
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_task485_e2e as t485  # noqa: E402

J = json.dumps
OLD = """<title>First layout</title>
<style>body{font:16px system-ui;margin:20px}strong{font-size:24px}</style>
<strong>Project overview</strong><p id="count">Weekly progress</p>
<script>LyraWidget.onState(s=>{if(s.public.count)document.querySelector('#count').textContent=s.public.count})</script>"""
NEW = '<title>Updated layout</title><p>Weekly report</p>'


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class VersionsE2E(t485._Links):
  def run_case(self, width, height, theme):
    title = f'First layout {width} {theme}'
    mid = self.widget(OLD.replace('First layout', title), 'Project overview', mode='live', public={'count': 5}, summary='Weekly progress')
    url = f'/api/v1/messages/{mid}/widget'
    self.dario.call('PATCH', url, dict(expected_rev=1, html=NEW, summary='Updated report layout', public={'count': 12}))
    c = self.page(width, height, theme)
    if width < 640:
      self.open_conv(c)
      c.wait_for(f'!!document.querySelector({J(self.card(mid))})', timeout=10)
      c.eval(f'document.querySelector({J(self.card(mid))}).scrollIntoView({{block:"center"}}), true')
      self.board_click(c, self.card(mid) + ' .lw-showall')
      self.ready(c, mid)
      time.sleep(.4)
    else:
      self.show(c, mid)
    c.eval(f"document.documentElement.dataset.theme={J(theme)}")
    def click(selector):
      c.wait_for(f'!!document.querySelector({J(selector)})', timeout=8)
      c.eval(f'document.querySelector({J(selector)}).scrollIntoView({{block:"nearest"}}),true')
      self.board_click(c, selector)
    def geometry():
      result = c.eval("""(() => {
        const d=document.querySelector('.wh-dialog');
        const r=d.getBoundingClientRect();
        return [r.left,r.right,innerWidth,Math.abs(r.bottom-innerHeight),
          [d,...d.querySelectorAll('.lw-dlg-body,.wh-row,.wh-panel,.wh-actions')].every(e=>e.scrollWidth<=e.clientWidth),
          [...d.querySelectorAll('button')].map(b=>[b.offsetWidth,b.offsetHeight,parseFloat(getComputedStyle(b,'::before').height)])];
      })()""")
      x, right, screen, gap, fits, sizes = result
      self.assertTrue(x >= 0 and right <= screen and fits, result)
      if width < 640:
        self.assertLessEqual(gap, 1)
        self.assertTrue(all(w >= 44 and h >= 44 and face == 34 for w, h, face in sizes), sizes)
    click(self.card(mid) + ' [aria-haspopup=menu]')
    click('[data-lw-act="versions"]')
    older = '.wh-row[data-seq="1"] '
    c.wait_for("document.querySelector('.wh-row[aria-current]')?.dataset.seq==='2'", timeout=8)
    geometry()
    click(older + 'button.ghost')
    c.wait_for("!!document.querySelector('.wh-frame')")
    self.assertTrue(c.eval("""document.querySelector('.wh-frame').sandbox.value==='allow-scripts' &&
      document.querySelector('.wh-frame').inert"""))
    self.assertEqual(self.frame(c, title, """(async()=>{
      const w=LyraWidget;
      const action=await w.act('save',{}).then(()=>true,e=>e.code);
      return [action, !!w.storage, !!w.island, !!w.records, w.state.public.count || 0, document.documentElement.dataset.theme];
    })()"""), ['read_only', False, False, False, 0, theme])
    geometry()
    click(older + 'button.primary')
    c.wait_for("!document.querySelector('.wh-frame') && !!document.querySelector('.wh-panel .primary')")
    geometry()
    if os.environ.get('TASK532_SHOTS'):
      time.sleep(.2)
      c.screenshot(str(Path(os.environ['TASK532_SHOTS']) / f'history-{width}-{theme}.png'))
    click('.wh-panel .ghost')
    self.assertEqual(self.owner.call('GET', url)['rev'], 2)
    click(older + 'button.primary')
    click('.wh-panel .primary')
    c.wait_for("!document.querySelector('.wh-dialog[open]')", timeout=8)
    self.ready(c, mid)
    self.assertEqual(self.frame(c, title, "document.querySelector('#count').textContent"), '12')
    self.assertEqual(self.owner.call('GET', url + '/revisions')['revisions'][0]['restored_from_seq'], 1)
    self.clean(c)

  def test_desktop(self):
    for theme in ('light', 'dark'):
      with self.subTest(theme=theme):
        self.run_case(1440, 900, theme)

  def test_phone(self):
    for theme in ('light', 'dark'):
      with self.subTest(theme=theme):
        self.run_case(390, 844, theme)
