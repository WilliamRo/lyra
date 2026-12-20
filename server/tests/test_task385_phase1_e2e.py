"""Headless Chrome E2E tests for Task #385 Phase 1 (CSS Foundation & Phone Inset Primitives).

Verifies (strictly synthetic fixtures, zero real data):
  1. M1-M4 lazy CSS moves (task-timeline.css top, senate.css top), dead .consul-card removal,
     shared cold classes (incl. .storage-actions) kept in app.css, zero-specificity quiet/icon/seg resets
     (restoring quiet danger rest fill/border & exact hover table), resolved token colors on every converted
     base variant, and >= 640px specificity invariance across 390, 639, 640, 800, 1440px x fine/coarse x light/dark.
  2. Opt-in phone (< 640px) primitives (.ctl-face, .ctl-face.is-icon, .ctl-face.is-compact, .ctl-seg):
     - Strictly transparent outer >= 44x44px hit box across rest, :hover, :active, selected, and :disabled.
     - ::before paints 34px (.ctl-face / .is-icon / .ctl-seg track), 30px (.ctl-seg active segment),
       and 28px (.ctl-face.is-compact) faces at z-index: -1 inside isolation: isolate.
     - Face-hugging :focus-visible outline drawn on ::before (outline: 2px solid var(--focus); outline-offset: 0;
       host outline: none) and isolated transition-property: color on host with ::before fill/border transitions
       (suppressed under prefers-reduced-motion: reduce).
     - @property --ctl-host-bg / --ctl-host-bd (inherits: false) keeps nested controls painted.
     - Real touch taps across top/center/bottom edges hit only the targeted adjacent control.
     - Exact >= 640px invariance (0 diff vs plain un-classed controls across rest/:hover/:active/:focus-visible).
"""

import json
import os
from pathlib import Path
import sys
import unittest

TESTS_DIR = Path(__file__).resolve().parent
for _p in (TESTS_DIR.parent, TESTS_DIR, TESTS_DIR / 'js'):
  if str(_p) not in sys.path:
    sys.path.insert(0, str(_p))

from cdp import CHROME_REQUIRED, Chrome, find_chrome  # noqa: E402
from qa_board import QAProxy, SeededBoard  # noqa: E402


MATRIX_PROBE_HTML = r"""
<div id="p1-matrix-probe" style="position:fixed;inset:0;z-index:9999;overflow:auto;background:var(--bg);padding:8px;container-type:inline-size;">
  <div id="p1-cold">
    <button data-p="btn-primary" class="primary" type="button">Primary</button>
    <button data-p="btn-solid" class="primary solid" type="button">Solid</button>
    <button data-p="btn-ghost" class="ghost" type="button">Ghost</button>
    <button data-p="btn-add" class="add-btn" type="button">+</button>
    <button data-p="btn-danger" class="danger" type="button">Danger</button>
    <button data-p="btn-quiet" class="quiet" type="button">Quiet</button>
    <button data-p="btn-quiet-danger" class="quiet danger am-diary-del-btn" type="button">Delete</button>
    <button data-p="btn-icon" class="icon-btn" type="button">I</button>
    <button data-p="btn-filter" class="filter" type="button">Filter</button>
    <button data-p="btn-filter-on" class="filter" type="button" aria-pressed="true">Filter On</button>
    <div class="lyra-select">
      <button data-p="sel-trig" class="select-trigger" type="button"><span class="select-label">Choose</span></button>
    </div>
    <div class="lyra-select">
      <button data-p="sel-trig-exp" class="select-trigger" type="button" aria-expanded="true"><span class="select-label">Opt</span></button>
    </div>
    <div data-p="seg-wrap" class="seg">
      <button data-p="seg-a" class="seg-btn" type="button" aria-pressed="true">A</button>
      <button data-p="seg-b" class="seg-btn" type="button" aria-pressed="false">B</button>
    </div>
    <button data-p="cl-reorder-pressed" class="roster-reorder-btn ghost" type="button" aria-pressed="true">Reorder</button>
    <button data-p="cl-senator-add" class="senator-add ghost" type="button" aria-expanded="true">Add</button>
    <button data-p="cl-seat-add" class="seat-add ghost" type="button" aria-expanded="true">Seat</button>
    <button data-p="cl-ctrl-att" class="control-att-btn quiet" type="button" aria-pressed="true">Att</button>
    <button data-p="cl-conn-att" class="conn-att-toggle ghost" type="button" aria-pressed="true">Conn</button>
    <button data-p="cl-model-refresh" class="model-refresh quiet" type="button">R</button>
    <span data-p="cold-local-badge" class="pill local-badge">Local</span>
    <span data-p="cold-local-meta" class="local-meta-tag">Q4</span>
    <div data-p="cold-local-vram" class="local-vram"><div class="track"><span class="fill local" style="width:50%"></span></div></div>
    <div data-p="cold-code-card" class="code-card"><code>SYNTH-0000</code></div>
    <div data-p="cold-storage-head" class="storage-head"><span>Head</span></div>
    <div data-p="cold-consul-dead" class="consul-card">Dead</div>
    <div data-p="sen-consul-has" class="consul-card has-consul">Has</div>
  </div>
  <div class="history-sheet">
    <ol data-p="m1-th-list" class="th-list">
      <li data-p="m1-th-item" class="th-item is-milestone">
        <div class="th-who"><span data-p="m1-th-dot" class="th-dot"></span></div>
        <div class="th-body"><p class="th-summary">Synthetic milestone</p></div>
      </li>
      <li class="th-item is-current">
        <div class="th-who"><span class="th-dot"></span></div>
        <div data-p="m1-th-body-cur" class="th-body"><p class="th-summary">Current</p></div>
      </li>
    </ol>
  </div>
  <div class="invites-wrap">
    <table data-p="m2-invite-table" class="invite-table">
      <thead><tr><th>Who</th><th>Act</th></tr></thead>
      <tbody><tr><td class="invite-who"><strong>Synth</strong></td><td class="act"><button class="ghost invite-cancel" type="button">Cancel</button></td></tr></tbody>
    </table>
  </div>
  <div data-p="m3-pool-tiles" class="pool-tiles">
    <article data-p="m3-pool-tile" class="pool-tile is-low">
      <div class="pool-head">
        <h3 class="pool-name">Synthetic Pool</h3>
        <button data-p="m3-pool-rename" class="icon-btn pool-rename-btn" type="button">E</button>
      </div>
      <div class="pool-local">
        <dl class="pool-local-specs">
          <div class="local-spec"><dt>Model</dt><dd><span data-p="m3-local-quant" class="local-quant-tag">Q4_K</span></dd></div>
        </dl>
      </div>
    </article>
  </div>
  <div data-p="m3-storage" class="storage">
    <dl class="storage-grid"><div data-p="m3-stat" class="stat"><dt>DB</dt><dd>1 MB</dd></div></dl>
  </div>
  <div id="senate-control">
    <div class="control-list">
      <div data-p="m4-control-row" class="control-row">
        <div class="control-who"><div class="control-name"><strong>Synth</strong></div></div>
        <div class="control-status"><span class="pill ok">Online</span></div>
        <div class="control-consumer">legatus</div>
        <div class="control-wake">tmux</div>
        <div class="control-act"><button data-p="m4-wake-btn" class="ghost wake-btn" type="button">Wake</button></div>
      </div>
    </div>
  </div>
</div>
"""


PRIMITIVE_PROBE_HTML = r"""
<div id="p1-prim-probe" style="position:fixed;inset:0;z-index:9999;overflow:auto;background:var(--bg);padding:12px;display:grid;gap:10px;align-content:start;">
  <div style="display:flex;flex-wrap:wrap;gap:8px;align-items:center;">
    <button data-k="primary" class="primary ctl-face" type="button">Primary</button>
    <button data-k="solid" class="primary solid ctl-face" type="button">Solid</button>
    <button data-k="ghost" class="ghost ctl-face" type="button">Ghost</button>
    <button data-k="danger" class="danger ctl-face" type="button">Danger</button>
    <button data-k="quiet" class="quiet ctl-face" type="button">Quiet</button>
    <button data-k="quiet-danger" class="quiet danger am-diary-del-btn ctl-face" type="button">Delete</button>
    <button data-k="disabled" class="primary ctl-face" type="button" disabled>Disabled</button>
    <button data-k="filter" class="filter ctl-face" type="button">Filter</button>
    <button data-k="filter-on" class="filter ctl-face" type="button" aria-pressed="true">Filter On</button>
    <button data-k="icon-plain" class="icon-btn ctl-face is-icon" type="button" aria-label="Icon">I</button>
    <button data-k="icon-ghost" class="ghost ctl-face is-icon" type="button" aria-label="Ghost icon">G</button>
    <button data-k="icon-add" class="add-btn ctl-face is-icon" type="button" aria-label="Add">+</button>
    <button data-k="compact" class="ghost ctl-face is-compact" type="button">Float</button>
    <details><summary data-k="summary" class="ctl-face" style="--ctl-bg:var(--card);--ctl-bd:var(--line-strong);--ctl-r:var(--r-pill);padding-inline:.65rem;">4 seats</summary></details>
    <a data-k="link" class="ctl-face" href="#synth" style="--ctl-bg:var(--info-wash);--ctl-bd:var(--accent);--ctl-r:var(--r-pill);padding-inline:.65rem;text-decoration:none;">Link</a>
    <div class="lyra-select" style="width:160px;">
      <button data-k="select" class="select-trigger ctl-face" type="button"><span class="select-label">Choose</span></button>
    </div>
    <div class="lyra-select" style="width:160px;">
      <button data-k="select-exp" class="select-trigger ctl-face" type="button" aria-expanded="true"><span class="select-label">Expanded</span></button>
    </div>
    <button data-k="wrap" class="ghost ctl-face" type="button" style="width:110px;white-space:normal;">Two line wrapped label</button>
  </div>

  <!-- Segmented primitive + plain tab button + nested non-segment control (verifies @property inherits: false) -->
  <div data-k="seg" class="seg ctl-seg" style="width:260px;">
    <button data-k="seg-a" class="seg-btn" type="button" aria-pressed="true">Alpha</button>
    <button data-k="seg-b" class="seg-btn" type="button" aria-pressed="false">Beta</button>
  </div>
  <div data-k="seg-tabs" class="ctl-seg" role="tablist" style="display:inline-grid;grid-auto-flow:column;width:220px;">
    <button data-k="tab-a" role="tab" type="button" aria-selected="true">Gov</button>
    <button data-k="tab-b" role="tab" type="button" aria-selected="false">Servers</button>
  </div>

  <div id="nested-host" style="display:flex;gap:12px;align-items:center;">
    <div data-k="nest-face" class="ctl-face" style="--ctl-bg:var(--info-wash);--ctl-bd:var(--accent);padding-inline:.5rem;">
      <button data-k="nest-inner-face" class="primary" type="button">Inner</button>
    </div>
    <div data-k="nest-seg" class="ctl-seg" style="display:inline-flex;align-items:center;gap:6px;">
      <button data-k="nest-seg-btn" class="seg-btn" type="button" aria-pressed="true">Seg</button>
      <div><button data-k="nest-inner-seg" class="primary" type="button">Child</button></div>
    </div>
  </div>

  <!-- Adjacent touch target pair (zero gap, no neighbor bleed) -->
  <div id="adj-pair" style="display:inline-flex;gap:0;align-items:center;">
    <button id="adj-a" class="ghost ctl-face is-icon" type="button" aria-label="Adjacent A">A</button>
    <button id="adj-b" class="ghost ctl-face is-icon" type="button" aria-label="Adjacent B">B</button>
  </div>

  <!-- Plain vs .ctl-face desktop invariance pairs -->
  <div id="desk-pairs" style="display:flex;flex-wrap:wrap;gap:8px;align-items:center;">
    <button data-pair="primary-plain" class="primary" type="button">Primary</button>
    <button data-pair="primary-ctl" class="primary ctl-face" type="button">Primary</button>
    <button data-pair="ghost-plain" class="ghost" type="button">Ghost</button>
    <button data-pair="ghost-ctl" class="ghost ctl-face" type="button">Ghost</button>
    <button data-pair="quiet-plain" class="quiet" type="button">Quiet</button>
    <button data-pair="quiet-ctl" class="quiet ctl-face" type="button">Quiet</button>
    <button data-pair="icon-plain" class="icon-btn" type="button">I</button>
    <button data-pair="icon-ctl" class="icon-btn ctl-face is-icon" type="button">I</button>
    <button data-pair="filter-plain" class="filter" type="button" aria-pressed="true">Filter</button>
    <button data-pair="filter-ctl" class="filter ctl-face" type="button" aria-pressed="true">Filter</button>
    <div class="lyra-select" style="width:150px;"><button data-pair="sel-plain" class="select-trigger" type="button"><span class="select-label">Opt</span></button></div>
    <div class="lyra-select" style="width:150px;"><button data-pair="sel-ctl" class="select-trigger ctl-face" type="button"><span class="select-label">Opt</span></button></div>
    <div data-pair="seg-plain" class="seg" style="width:200px;"><button data-pair="segb-plain" class="seg-btn" type="button" aria-pressed="true">One</button><button class="seg-btn" type="button">Two</button></div>
    <div data-pair="seg-ctl" class="seg ctl-seg" style="width:200px;"><button data-pair="segb-ctl" class="seg-btn" type="button" aria-pressed="true">One</button><button class="seg-btn" type="button">Two</button></div>
  </div>
</div>
"""


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task385Phase1PrimitivesE2E(unittest.TestCase):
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

  def _open_loaded(self, width=1440, height=900, check_cold_storage=False):
    c = Chrome().open_page(width, height, mobile=False)
    self.addCleanup(c.close)
    c.navigate(self.proxy.base + '/')
    c.wait_for("document.querySelectorAll('#roster .agent').length >= 5 && typeof LyraLazy !== 'undefined'", timeout=15)
    if check_cold_storage:
      cold_sa = c.eval("""(() => {
        const hrefs = [...document.styleSheets].map(s => s.href || '');
        const el = document.querySelector('.storage-actions');
        const cs = el ? getComputedStyle(el) : null;
        return {
          senateLoaded: hrefs.some(h => h.includes('senate.css')),
          display: cs ? cs.display : null,
          wrap: cs ? cs.flexWrap : null,
        };
      })()""")
      self.assertFalse(cold_sa['senateLoaded'])
      self.assertEqual(cold_sa['display'], 'flex')
      self.assertEqual(cold_sa['wrap'], 'wrap')
    c.eval("window.__p1Done = false; Promise.all([LyraLazy.load('senate'), LyraLazy.load('task-timeline')]).then(() => { window.__p1Done = true; });")
    c.wait_for("""(() => {
      if (!window.__p1Done) return false;
      const hrefs = [...document.styleSheets].map(s => s.href || '');
      return hrefs.some(h => h.includes('senate.css')) && hrefs.some(h => h.includes('task-timeline.css'));
    })()""", timeout=10)
    c.send('DOM.enable')
    c.send('CSS.enable')
    return c

  def _set_env(self, c, width, height, ptr, theme, reduced_motion=False):
    mobile = (ptr == 'coarse')
    c.send('Emulation.setDeviceMetricsOverride', {
      'width': width, 'height': height, 'deviceScaleFactor': 2 if mobile else 1, 'mobile': mobile,
    })
    c.send('Emulation.setTouchEmulationEnabled', (
      {'enabled': True, 'maxTouchPoints': 5} if mobile else {'enabled': False}
    ))
    c.send('Emulation.setEmulatedMedia', {
      'features': [
        {'name': 'prefers-color-scheme', 'value': theme},
        {'name': 'pointer', 'value': ptr},
        {'name': 'hover', 'value': 'none' if mobile else 'hover'},
        {'name': 'prefers-reduced-motion', 'value': 'reduce' if reduced_motion else 'no-preference'},
      ],
    })
    c.eval(
      f"document.documentElement.dataset.theme = {json.dumps(theme)};"
      " void document.body.offsetHeight;"
      " document.getAnimations({subtree:true}).forEach(a => { try { a.finish(); } catch (_) {} });"
    )

  def _force_pseudo(self, c, selector, states):
    root_id = c.send('DOM.getDocument', {'depth': 0})['root']['nodeId']
    nid = c.send('DOM.querySelector', {'nodeId': root_id, 'selector': selector})['nodeId']
    self.assertGreater(nid, 0, f'selector not found: {selector}')
    c.send('CSS.forcePseudoState', {'nodeId': nid, 'forcedPseudoClasses': list(states)})
    c.eval("void document.body.offsetHeight; document.getAnimations({subtree:true}).forEach(a => { try { a.finish(); } catch (_) {} });")
    return nid

  def test_01_moved_blocks_and_specificity_invariance_matrix(self):
    c = self._open_loaded(1440, 900, check_cold_storage=True)
    c.eval(f"""(() => {{
      const orig = document.getElementById('senate-control');
      if (orig) orig.id = 'senate-control-orig';
      const w = document.createElement('div');
      w.innerHTML = {json.dumps(MATRIX_PROBE_HTML)};
      document.body.appendChild(w.firstElementChild);
    }})()""")

    for w, h in ((390, 844), (639, 844), (640, 844), (800, 900), (1440, 900)):
      for ptr in ('fine', 'coarse'):
        for theme in ('light', 'dark'):
          self._set_env(c, w, h, ptr, theme)
          snap = c.eval("""(() => {
            const g = (p) => getComputedStyle(document.querySelector('#p1-matrix-probe [data-p="' + p + '"]'));
            const tok = (expr) => {
              const d = document.createElement('div');
              d.style.color = expr;
              document.body.appendChild(d);
              const val = getComputedStyle(d).color;
              d.remove();
              return val;
            };
            return {
              tokens: {
                card: tok('var(--card)'),
                lineStrong: tok('var(--line-strong)'),
                line: tok('var(--line)'),
                muted: tok('var(--muted)'),
                text: tok('var(--text)'),
                hover: tok('var(--hover)'),
                badWash: tok('var(--bad-wash)'),
                infoWash: tok('var(--info-wash)'),
                selected: tok('var(--selected)'),
                raised: tok('var(--raised)'),
                bg2: tok('var(--bg-2)'),
                accent: tok('var(--accent)'),
                priBg: tok('var(--btn-primary-bg)'),
                priBgHover: tok('var(--btn-primary-bg-hover)'),
                priBgActive: tok('var(--btn-primary-bg-active)'),
                priBd: tok('var(--btn-primary-border)'),
                solBg: tok('var(--btn-solid-bg)'),
                solBgHover: tok('var(--btn-solid-bg-hover)'),
                solBgActive: tok('var(--btn-solid-bg-active)'),
                dangerHoverBd: tok('color-mix(in srgb, var(--bad) 45%, var(--line-strong))'),
              },
              thListDisplay: g('m1-th-list').display,
              thItemCols: g('m1-th-item').gridTemplateColumns,
              thCurBg: g('m1-th-body-cur').backgroundColor,
              invDisplay: g('m2-invite-table').display,
              poolTilesDisplay: g('m3-pool-tiles').display,
              poolTileShadow: g('m3-pool-tile').boxShadow,
              poolRenameW: Math.round(document.querySelector('[data-p="m3-pool-rename"]').getBoundingClientRect().width),
              quantFont: g('m3-local-quant').fontFamily,
              metaTransform: g('cold-local-meta').textTransform,
              metaBorderW: g('cold-local-meta').borderTopWidth,
              storageDisplay: g('m3-storage').display,
              storageHeadDisplay: g('cold-storage-head').display,
              statDisplay: g('m3-stat').display,
              ctrlRowDisplay: g('m4-control-row').display,
              deadConsulDisplay: g('cold-consul-dead').display,
              hasConsulShadow: g('sen-consul-has').boxShadow,
              // Rest colors on converted base variants + quiet danger
              priBg: g('btn-primary').backgroundColor,
              priBd: g('btn-primary').borderTopColor,
              solBg: g('btn-solid').backgroundColor,
              solBd: g('btn-solid').borderTopColor,
              ghostBg: g('btn-ghost').backgroundColor,
              ghostBd: g('btn-ghost').borderTopColor,
              addBg: g('btn-add').backgroundColor,
              dangerBg: g('btn-danger').backgroundColor,
              dangerBd: g('btn-danger').borderTopColor,
              quietBg: g('btn-quiet').backgroundColor,
              quietColor: g('btn-quiet').color,
              qdBg: g('btn-quiet-danger').backgroundColor,
              qdBd: g('btn-quiet-danger').borderTopColor,
              qdColor: g('btn-quiet-danger').color,
              iconBg: g('btn-icon').backgroundColor,
              fltBg: g('btn-filter').backgroundColor,
              fltBd: g('btn-filter').borderTopColor,
              fltOnBg: g('btn-filter-on').backgroundColor,
              fltOnBd: g('btn-filter-on').borderTopColor,
              selBg: g('sel-trig').backgroundColor,
              selBd: g('sel-trig').borderTopColor,
              selExpBd: g('sel-trig-exp').borderTopColor,
              segBg: g('seg-wrap').backgroundColor,
              segBd: g('seg-wrap').borderTopColor,
              segABg: g('seg-a').backgroundColor,
              segBBg: g('seg-b').backgroundColor,
            };
          })()""")
          ctx = f'{w}x{h}|{ptr}|{theme}'
          tk = snap['tokens']
          # M1 task-timeline.css top
          self.assertEqual(snap['thListDisplay'], 'grid', ctx)
          self.assertIn('28px', snap['thItemCols'], ctx)
          self.assertNotEqual(snap['thCurBg'], 'rgba(0, 0, 0, 0)', ctx)
          # M2 senate.css invites table container query (<640 container stacks to block; >=640 stays table)
          expected_inv = 'block' if (w - 16) <= 639 else 'table'
          self.assertEqual(snap['invDisplay'], expected_inv, ctx)
          # M3 senate.css pools/storage + cold shared classes kept in app.css
          self.assertEqual(snap['poolTilesDisplay'], 'grid', ctx)
          self.assertIn('inset', snap['poolTileShadow'], ctx)
          expected_rename_w = 28 if (w >= 960 and ptr == 'fine') else 44
          self.assertEqual(snap['poolRenameW'], expected_rename_w, ctx)
          self.assertEqual(snap['metaTransform'], 'lowercase', ctx)
          self.assertEqual(snap['metaBorderW'], '1px', ctx)
          self.assertEqual(snap['storageDisplay'], 'grid', ctx)
          self.assertEqual(snap['storageHeadDisplay'], 'flex', ctx)
          self.assertEqual(snap['statDisplay'], 'grid', ctx)
          # M4 senate.css control-row
          self.assertEqual(snap['ctrlRowDisplay'], 'grid', ctx)
          # Dead .consul-card removed from app.css; .consul-card.has-consul kept in senate.css
          self.assertEqual(snap['deadConsulDisplay'], 'block', ctx)
          self.assertIn('inset', snap['hasConsulShadow'], ctx)

          # Converted base variants must match expected resolved design tokens at rest across all widths
          self.assertEqual(snap['priBg'], tk['priBg'], ctx)
          self.assertEqual(snap['priBd'], tk['priBd'], ctx)
          self.assertEqual(snap['solBg'], tk['solBg'], ctx)
          self.assertEqual(snap['solBd'], 'rgba(0, 0, 0, 0)', ctx)
          self.assertEqual(snap['ghostBg'], tk['card'], ctx)
          self.assertEqual(snap['ghostBd'], tk['lineStrong'], ctx)
          self.assertEqual(snap['addBg'], tk['infoWash'], ctx)
          self.assertEqual(snap['dangerBg'], tk['card'], ctx)
          self.assertEqual(snap['dangerBd'], tk['lineStrong'], ctx)
          self.assertEqual(snap['quietBg'], 'rgba(0, 0, 0, 0)', ctx)
          self.assertEqual(snap['iconBg'], 'rgba(0, 0, 0, 0)', ctx)
          self.assertEqual(snap['fltBg'], 'rgba(0, 0, 0, 0)', ctx)
          self.assertEqual(snap['fltBd'], tk['line'], ctx)
          self.assertEqual(snap['fltOnBg'], tk['selected'], ctx)
          self.assertEqual(snap['fltOnBd'], tk['lineStrong'], ctx)
          self.assertEqual(snap['selBg'], tk['card'], ctx)
          self.assertEqual(snap['selBd'], tk['lineStrong'], ctx)
          self.assertEqual(snap['selExpBd'], tk['accent'], ctx)
          self.assertEqual(snap['segBg'], tk['bg2'], ctx)
          self.assertEqual(snap['segBd'], tk['line'], ctx)
          self.assertEqual(snap['segABg'], tk['raised'], ctx)
          self.assertEqual(snap['segBBg'], 'rgba(0, 0, 0, 0)', ctx)

          # R2 #3947 regression: quiet danger (agent-memory.js:1225) keeps button.danger rest fill & border
          self.assertEqual(snap['qdBg'], snap['dangerBg'], ctx)
          self.assertEqual(snap['qdBd'], snap['dangerBd'], ctx)
          self.assertEqual(snap['qdColor'], snap['quietColor'], ctx)
          self.assertEqual(snap['qdBg'], tk['card'], ctx)
          self.assertEqual(snap['qdBd'], tk['lineStrong'], ctx)

          # Forced :hover / :active verification against resolved tokens + quiet danger exact hover table
          if ptr == 'fine':
            nid_qd = self._force_pseudo(c, '#p1-matrix-probe [data-p="btn-quiet-danger"]', ['hover'])
            qd_hov = c.eval("""(() => {
              const cs = getComputedStyle(document.querySelector('#p1-matrix-probe [data-p="btn-quiet-danger"]'));
              return { bg: cs.backgroundColor, bd: cs.borderTopColor, color: cs.color };
            })()""")
            c.send('CSS.forcePseudoState', {'nodeId': nid_qd, 'forcedPseudoClasses': []})
            self.assertEqual(qd_hov['bg'], tk['hover'], f'{ctx} quiet-danger:hover bg')
            self.assertEqual(qd_hov['bd'], tk['dangerHoverBd'], f'{ctx} quiet-danger:hover bd')
            self.assertEqual(qd_hov['color'], tk['text'], f'{ctx} quiet-danger:hover color')

            for target, pstate, exp_bg in (
              ('btn-primary', ['hover'], tk['priBgHover']),
              ('btn-primary', ['active'], tk['priBgActive']),
              ('btn-solid', ['hover'], tk['solBgHover']),
              ('btn-solid', ['active'], tk['solBgActive']),
              ('btn-ghost', ['hover'], tk['hover']),
              ('btn-danger', ['hover'], tk['badWash']),
              ('btn-quiet', ['hover'], tk['hover']),
              ('btn-icon', ['hover'], tk['hover']),
            ):
              nid = self._force_pseudo(c, f'#p1-matrix-probe [data-p="{target}"]', pstate)
              got = c.eval(f"getComputedStyle(document.querySelector('[data-p={json.dumps(target)}]')).backgroundColor")
              c.send('CSS.forcePseudoState', {'nodeId': nid, 'forcedPseudoClasses': []})
              self.assertEqual(got, exp_bg, f'{ctx} {target}:{pstate}')

          # Desktop >= 640px specificity check: variant :hover rules (0,3,1) MUST still beat (0,2,0) pressed/expanded rules
          if w >= 640 and ptr == 'fine':
            for target, ref_bg in (
              ('cl-reorder-pressed', tk['hover']),
              ('cl-senator-add', tk['hover']),
              ('cl-seat-add', tk['hover']),
              ('cl-conn-att', tk['hover']),
              ('cl-ctrl-att', tk['hover']),
            ):
              nid = self._force_pseudo(c, f'#p1-matrix-probe [data-p="{target}"]', ['hover'])
              got = c.eval(f"getComputedStyle(document.querySelector('[data-p={json.dumps(target)}]')).backgroundColor")
              c.send('CSS.forcePseudoState', {'nodeId': nid, 'forcedPseudoClasses': []})
              self.assertEqual(got, ref_bg, f'{ctx} {target}:hover lost specificity to class rule')

    self.assertEqual(c.console_problems(), [])

  def test_02_phone_inset_primitives_transparent_hit_box_and_faces(self):
    c = self._open_loaded(390, 844)
    c.eval(f"""(() => {{
      const w = document.createElement('div');
      w.innerHTML = {json.dumps(PRIMITIVE_PROBE_HTML)};
      document.body.appendChild(w.firstElementChild);
      window.__adjHits = [];
      document.getElementById('adj-a').addEventListener('click', () => window.__adjHits.push('A'));
      document.getElementById('adj-b').addEventListener('click', () => window.__adjHits.push('B'));
    }})()""")

    # 1. Phone (< 640px): 390x844 and 639x844 across light & dark
    for w, h in ((390, 844), (639, 844)):
      for theme in ('light', 'dark'):
        self._set_env(c, w, h, 'coarse', theme)
        ctx = f'{w}x{h}|{theme}'

        # Verify every .ctl-face control at rest, :hover, :active, :focus-visible
        focus_color = c.eval("""(() => {
          const d = document.createElement('div');
          d.style.color = 'var(--focus)';
          document.body.appendChild(d);
          const v = getComputedStyle(d).color;
          d.remove();
          return v;
        })()""")
        ctl_keys = [
          ('primary', 34, None),
          ('solid', 34, None),
          ('ghost', 34, None),
          ('danger', 34, None),
          ('quiet', 34, None),
          ('quiet-danger', 34, None),
          ('disabled', 34, None),
          ('filter', 34, None),
          ('filter-on', 34, None),
          ('icon-plain', 34, 34),
          ('icon-ghost', 34, 34),
          ('icon-add', 34, 34),
          ('compact', 28, None),
          ('summary', 34, None),
          ('link', 34, None),
          ('select', 34, None),
          ('select-exp', 34, None),
        ]
        for key, exp_bh, exp_bw in ctl_keys:
          sel = f'#p1-prim-probe [data-k="{key}"]'
          for pstate in ([], ['hover'], ['active'], ['focus-visible']):
            nid = self._force_pseudo(c, sel, pstate)
            st = c.eval(f"""(() => {{
              const el = document.querySelector({json.dumps(sel)});
              const r = el.getBoundingClientRect();
              const cs = getComputedStyle(el);
              const bef = getComputedStyle(el, '::before');
              return {{
                w: Math.round(r.width * 10) / 10,
                h: Math.round(r.height * 10) / 10,
                pos: cs.position,
                iso: cs.isolation,
                bg: cs.backgroundColor,
                bd: cs.borderTopColor,
                bw: cs.borderTopWidth,
                shadow: cs.boxShadow,
                outStyle: cs.outlineStyle,
                transProp: cs.transitionProperty,
                opacity: parseFloat(cs.opacity),
                befContent: bef.content,
                befH: Math.round(parseFloat(bef.height) * 10) / 10,
                befW: Math.round(parseFloat(bef.width) * 10) / 10,
                befZ: bef.zIndex,
                befPe: bef.pointerEvents,
                befBg: bef.backgroundColor,
                befBd: bef.borderTopColor,
                befOutStyle: bef.outlineStyle,
                befOutW: bef.outlineWidth,
                befOutOff: bef.outlineOffset,
                befOutColor: bef.outlineColor,
                befTransProp: bef.transitionProperty,
              }};
            }})()""")
            c.send('CSS.forcePseudoState', {'nodeId': nid, 'forcedPseudoClasses': []})
            tag = f'{ctx} {key} state={pstate}'
            self.assertGreaterEqual(st['w'], 44.0, tag)
            self.assertGreaterEqual(st['h'], 44.0, tag)
            self.assertEqual(st['h'], 44.0, tag)
            self.assertEqual(st['pos'], 'relative', tag)
            self.assertEqual(st['iso'], 'isolate', tag)
            # Outer box MUST stay strictly transparent across every state + transition isolated to color
            self.assertEqual(st['bg'], 'rgba(0, 0, 0, 0)', tag)
            self.assertEqual(st['bd'], 'rgba(0, 0, 0, 0)', tag)
            self.assertEqual(st['bw'], '0px', tag)
            self.assertEqual(st['shadow'], 'none', tag)
            self.assertEqual(st['transProp'], 'color', tag)
            # ::before paints the exact 34px / 28px visual face at z-index -1 with isolated fill/border transition
            self.assertNotEqual(st['befContent'], 'none', tag)
            self.assertEqual(st['befH'], float(exp_bh), tag)
            if exp_bw is not None:
              self.assertEqual(st['befW'], float(exp_bw), tag)
              self.assertEqual(st['w'], 44.0, tag)
            self.assertEqual(st['befZ'], '-1', tag)
            self.assertEqual(st['befPe'], 'none', tag)
            self.assertEqual(st['befTransProp'], 'background-color, border-color', tag)
            if key == 'disabled':
              self.assertAlmostEqual(st['opacity'], 0.45, places=2, msg=tag)
            if pstate == ['focus-visible'] and key != 'disabled':
              self.assertEqual(st['outStyle'], 'none', tag)
              self.assertEqual(st['befOutStyle'], 'solid', tag)
              self.assertEqual(st['befOutW'], '2px', tag)
              self.assertEqual(st['befOutOff'], '0px', tag)
              self.assertEqual(st['befOutColor'], focus_color, tag)
            # Paint check on ::before for painted variants (incl. quiet-danger rest fill & border)
            if key in ('primary', 'solid', 'ghost', 'danger', 'quiet-danger', 'filter-on', 'icon-ghost', 'icon-add', 'compact', 'summary', 'link', 'select', 'select-exp'):
              self.assertNotEqual(st['befBg'], 'rgba(0, 0, 0, 0)', tag)
            if key == 'quiet-danger':
              self.assertNotEqual(st['befBd'], 'rgba(0, 0, 0, 0)', tag)
            if key in ('quiet', 'icon-plain', 'filter') and pstate == ['hover']:
              self.assertNotEqual(st['befBg'], 'rgba(0, 0, 0, 0)', tag)

        # Wrapped 2-line label grows cleanly without clipping text
        wrap_st = c.eval("""(() => {
          const el = document.querySelector('#p1-prim-probe [data-k="wrap"]');
          const r = el.getBoundingClientRect();
          const bef = getComputedStyle(el, '::before');
          return {
            h: Math.round(r.height * 10) / 10,
            befH: Math.round(parseFloat(bef.height) * 10) / 10,
            clipped: el.scrollHeight > el.clientHeight + 1,
          };
        })()""")
        self.assertGreater(wrap_st['h'], 44.0, ctx)
        self.assertAlmostEqual(wrap_st['befH'], wrap_st['h'] - 10.0, delta=0.6, msg=ctx)
        self.assertFalse(wrap_st['clipped'], ctx)

        # Segmented control (.ctl-seg): 44px outer, 34px track ::before, 30px active segment ::before
        seg_st = c.eval("""(() => {
          const track = document.querySelector('#p1-prim-probe [data-k="seg"]');
          const a = document.querySelector('#p1-prim-probe [data-k="seg-a"]');
          const b = document.querySelector('#p1-prim-probe [data-k="seg-b"]');
          const tabA = document.querySelector('#p1-prim-probe [data-k="tab-a"]');
          const probe = document.createElement('div');
          probe.style.backgroundColor = 'var(--raised)';
          document.body.appendChild(probe);
          const raisedBg = getComputedStyle(probe).backgroundColor;
          probe.remove();
          const tcs = getComputedStyle(track), tbef = getComputedStyle(track, '::before');
          const acs = getComputedStyle(a), abef = getComputedStyle(a, '::before');
          const bcs = getComputedStyle(b), bbef = getComputedStyle(b, '::before');
          const tabCs = getComputedStyle(tabA), tabBef = getComputedStyle(tabA, '::before');
          return {
            raisedBg,
            trackH: Math.round(track.getBoundingClientRect().height * 10) / 10,
            trackBg: tcs.backgroundColor, trackBd: tcs.borderTopColor,
            trackBefH: Math.round(parseFloat(tbef.height) * 10) / 10,
            trackBefBg: tbef.backgroundColor,
            aH: Math.round(a.getBoundingClientRect().height * 10) / 10,
            aW: Math.round(a.getBoundingClientRect().width * 10) / 10,
            aBg: acs.backgroundColor, aBd: acs.borderTopColor, aShadow: acs.boxShadow,
            aBefH: Math.round(parseFloat(abef.height) * 10) / 10,
            aBefBg: abef.backgroundColor,
            bH: Math.round(b.getBoundingClientRect().height * 10) / 10,
            bBg: bcs.backgroundColor, bBefH: Math.round(parseFloat(bbef.height) * 10) / 10,
            bBefBg: bbef.backgroundColor, bBefBd: bbef.borderTopColor,
            tabABg: tabCs.backgroundColor,
            tabABefBg: tabBef.backgroundColor,
            tabABefH: Math.round(parseFloat(tabBef.height) * 10) / 10,
          };
        })()""")
        self.assertEqual(seg_st['trackH'], 44.0, ctx)
        self.assertEqual(seg_st['trackBg'], 'rgba(0, 0, 0, 0)', ctx)
        self.assertEqual(seg_st['trackBd'], 'rgba(0, 0, 0, 0)', ctx)
        self.assertEqual(seg_st['trackBefH'], 34.0, ctx)
        self.assertNotEqual(seg_st['trackBefBg'], 'rgba(0, 0, 0, 0)', ctx)
        self.assertEqual(seg_st['aH'], 44.0, ctx)
        self.assertGreaterEqual(seg_st['aW'], 44.0, ctx)
        self.assertEqual(seg_st['aBg'], 'rgba(0, 0, 0, 0)', ctx)
        self.assertEqual(seg_st['aBd'], 'rgba(0, 0, 0, 0)', ctx)
        self.assertEqual(seg_st['aShadow'], 'none', ctx)
        self.assertEqual(seg_st['aBefH'], 30.0, ctx)
        self.assertEqual(seg_st['aBefBg'], seg_st['raisedBg'], ctx)
        self.assertEqual(seg_st['bH'], 44.0, ctx)
        self.assertEqual(seg_st['bBg'], 'rgba(0, 0, 0, 0)', ctx)
        self.assertEqual(seg_st['bBefH'], 30.0, ctx)
        self.assertEqual(seg_st['bBefBg'], 'rgba(0, 0, 0, 0)', ctx)
        self.assertEqual(seg_st['bBefBd'], 'rgba(0, 0, 0, 0)', ctx)
        self.assertEqual(seg_st['tabABg'], 'rgba(0, 0, 0, 0)', ctx)
        self.assertEqual(seg_st['tabABefBg'], seg_st['raisedBg'], ctx)
        self.assertEqual(seg_st['tabABefH'], 30.0, ctx)
        for seg_sel in ('#p1-prim-probe [data-k="seg-a"]', '#p1-prim-probe [data-k="seg-b"]'):
          for pstate in (['hover'], ['active'], ['focus-visible']):
            nid = self._force_pseudo(c, seg_sel, pstate)
            sst = c.eval(f"""(() => {{
              const el = document.querySelector({json.dumps(seg_sel)});
              const cs = getComputedStyle(el);
              const bef = getComputedStyle(el, '::before');
              return {{
                bg: cs.backgroundColor, bd: cs.borderTopColor,
                outStyle: cs.outlineStyle, transProp: cs.transitionProperty,
                befOutStyle: bef.outlineStyle, befOutW: bef.outlineWidth,
                befOutOff: bef.outlineOffset, befOutColor: bef.outlineColor,
                befTransProp: bef.transitionProperty,
              }};
            }})()""")
            c.send('CSS.forcePseudoState', {'nodeId': nid, 'forcedPseudoClasses': []})
            self.assertEqual(sst['bg'], 'rgba(0, 0, 0, 0)', f'{ctx} {seg_sel} {pstate}')
            self.assertEqual(sst['bd'], 'rgba(0, 0, 0, 0)', f'{ctx} {seg_sel} {pstate}')
            self.assertEqual(sst['transProp'], 'color', f'{ctx} {seg_sel} {pstate}')
            self.assertEqual(sst['befTransProp'], 'background-color, border-color', f'{ctx} {seg_sel} {pstate}')
            if pstate == ['focus-visible']:
              self.assertEqual(sst['outStyle'], 'none', f'{ctx} {seg_sel} {pstate}')
              self.assertEqual(sst['befOutStyle'], 'solid', f'{ctx} {seg_sel} {pstate}')
              self.assertEqual(sst['befOutW'], '2px', f'{ctx} {seg_sel} {pstate}')
              self.assertEqual(sst['befOutOff'], '0px', f'{ctx} {seg_sel} {pstate}')
              self.assertEqual(sst['befOutColor'], focus_color, f'{ctx} {seg_sel} {pstate}')

        # Reduced-motion disables ::before transitions cleanly
        if w == 390 and theme == 'light':
          self._set_env(c, w, h, 'coarse', theme, reduced_motion=True)
          rm = c.eval("""(() => {
            const fb = getComputedStyle(document.querySelector('#p1-prim-probe [data-k="primary"]'), '::before');
            const sb = getComputedStyle(document.querySelector('#p1-prim-probe [data-k="seg-a"]'), '::before');
            return { fDur: fb.transitionDuration, sDur: sb.transitionDuration };
          })()""")
          self.assertEqual(rm['fDur'], '0s', ctx)
          self.assertEqual(rm['sDur'], '0s', ctx)
          self._set_env(c, w, h, 'coarse', theme, reduced_motion=False)

        # Nested control non-inheritance (@property --ctl-host-bg / --ctl-host-bd inherits: false)
        nest = c.eval("""(() => {
          const f = getComputedStyle(document.querySelector('[data-k="nest-inner-face"]'));
          const s = getComputedStyle(document.querySelector('[data-k="nest-inner-seg"]'));
          return { fBg: f.backgroundColor, fBd: f.borderTopColor, sBg: s.backgroundColor, sBd: s.borderTopColor };
        })()""")
        self.assertNotEqual(nest['fBg'], 'rgba(0, 0, 0, 0)', ctx)
        self.assertNotEqual(nest['fBd'], 'rgba(0, 0, 0, 0)', ctx)
        self.assertNotEqual(nest['sBg'], 'rgba(0, 0, 0, 0)', ctx)
        self.assertNotEqual(nest['sBd'], 'rgba(0, 0, 0, 0)', ctx)

        # Adjacent 44x44px touch targets: edge + center taps hit exact element with zero neighbor bleed
        if theme == 'light':
          pts = c.eval("""(() => {
            const a = document.getElementById('adj-a').getBoundingClientRect();
            const b = document.getElementById('adj-b').getBoundingClientRect();
            const probe = (x, y) => {
              const hit = document.elementFromPoint(x, y);
              return hit ? hit.id : null;
            };
            return {
              aRect: {w: Math.round(a.width), h: Math.round(a.height), r: Math.round(a.right)},
              bRect: {w: Math.round(b.width), h: Math.round(b.height), l: Math.round(b.left)},
              aTop: probe(a.left + a.width / 2, a.top + 2),
              aMid: probe(a.left + a.width / 2, a.top + a.height / 2),
              aBot: probe(a.left + a.width / 2, a.bottom - 2),
              aRightEdge: probe(a.right - 2, a.top + a.height / 2),
              bLeftEdge: probe(b.left + 2, b.top + b.height / 2),
              bMid: probe(b.left + b.width / 2, b.top + b.height / 2),
              tapA: [Math.round(a.left + a.width / 2), Math.round(a.top + 2)],
              tapB: [Math.round(b.left + 2), Math.round(b.bottom - 2)],
            };
          })()""")
          self.assertEqual(pts['aRect']['w'], 44, ctx)
          self.assertEqual(pts['aRect']['h'], 44, ctx)
          self.assertEqual(pts['bRect']['w'], 44, ctx)
          self.assertEqual(pts['bRect']['h'], 44, ctx)
          self.assertEqual(pts['aRect']['r'], pts['bRect']['l'], ctx)
          self.assertEqual(pts['aTop'], 'adj-a', ctx)
          self.assertEqual(pts['aMid'], 'adj-a', ctx)
          self.assertEqual(pts['aBot'], 'adj-a', ctx)
          self.assertEqual(pts['aRightEdge'], 'adj-a', ctx)
          self.assertEqual(pts['bLeftEdge'], 'adj-b', ctx)
          self.assertEqual(pts['bMid'], 'adj-b', ctx)
          c.eval("window.__adjHits = [];")
          for tx, ty in (pts['tapA'], pts['tapB']):
            c.send('Input.dispatchTouchEvent', {'type': 'touchStart', 'touchPoints': [{'x': tx, 'y': ty}]})
            c.send('Input.dispatchTouchEvent', {'type': 'touchEnd', 'touchPoints': []})
          self.assertEqual(c.eval("window.__adjHits"), ['A', 'B'], ctx)

    # 2. Desktop/tablet (>= 640px): 640x844 and 1440x900 across light & dark — exact 0 diff vs plain controls
    for w, h in ((640, 844), (1440, 900)):
      for theme in ('light', 'dark'):
        self._set_env(c, w, h, 'fine', theme)
        ctx = f'{w}x{h}|fine|{theme}'
        for pair in ('primary', 'ghost', 'quiet', 'icon', 'filter', 'sel', 'seg', 'segb'):
          sel_plain = f'#desk-pairs [data-pair="{pair}-plain"]'
          sel_ctl = f'#desk-pairs [data-pair="{pair}-ctl"]'
          for pstate in ([], ['hover'], ['active'], ['focus-visible']):
            nid_p = self._force_pseudo(c, sel_plain, pstate)
            st_p = c.eval(f"""(() => {{
              const el = document.querySelector({json.dumps(sel_plain)});
              const r = el.getBoundingClientRect();
              const cs = getComputedStyle(el);
              const bef = getComputedStyle(el, '::before');
              return {{
                w: Math.round(r.width * 10) / 10, h: Math.round(r.height * 10) / 10,
                bg: cs.backgroundColor, bd: cs.borderTopColor, bw: cs.borderTopWidth,
                color: cs.color, shadow: cs.boxShadow, off: cs.outlineOffset,
                pad: cs.paddingTop + '/' + cs.paddingRight + '/' + cs.paddingBottom + '/' + cs.paddingLeft,
                bef: bef.content,
              }};
            }})()""")
            c.send('CSS.forcePseudoState', {'nodeId': nid_p, 'forcedPseudoClasses': []})

            nid_c = self._force_pseudo(c, sel_ctl, pstate)
            st_c = c.eval(f"""(() => {{
              const el = document.querySelector({json.dumps(sel_ctl)});
              const r = el.getBoundingClientRect();
              const cs = getComputedStyle(el);
              const bef = getComputedStyle(el, '::before');
              return {{
                w: Math.round(r.width * 10) / 10, h: Math.round(r.height * 10) / 10,
                bg: cs.backgroundColor, bd: cs.borderTopColor, bw: cs.borderTopWidth,
                color: cs.color, shadow: cs.boxShadow, off: cs.outlineOffset,
                pad: cs.paddingTop + '/' + cs.paddingRight + '/' + cs.paddingBottom + '/' + cs.paddingLeft,
                bef: bef.content,
              }};
            }})()""")
            c.send('CSS.forcePseudoState', {'nodeId': nid_c, 'forcedPseudoClasses': []})
            self.assertEqual(st_c, st_p, f'{ctx} pair={pair} state={pstate}')

    self.assertEqual(c.console_problems(), [])


if __name__ == '__main__':
  unittest.main()
