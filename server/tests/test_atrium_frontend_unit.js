// Task #377 Stage 3 unit tests (Node):
// - 12 muted tones (11 pickable + graphite fallback), 24 SVG glyphs (zero HTML strings)
// - fnv1a32 + resolveAutoIcon exact parity with atrium.py
// - computeStripLayout across 1440 / 1280 / 1024 / 390, divider, temp-under-pressure, collapse-all
// - permissions matrix (owner / consul / senator x locked / parentLocked / own / other / guest)
// - classifyDragZone middle-50% folder zone vs outer 25% reorder zones
// - shouldApplyLayout monotonic rev / seq / session fencing
'use strict';

const assert = require('assert');
const { execFileSync } = require('child_process');
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const SRC = path.resolve(__dirname, '../lyra_server/static/atrium.js');
vm.runInThisContext(fs.readFileSync(SRC, 'utf8'), { filename: SRC });
const A = globalThis.LyraAtrium;
assert.ok(A, 'LyraAtrium exported');

let passed = 0;
function check(name, fn) {
  fn();
  passed += 1;
}

check('palette and glyph catalog match frozen spec', () => {
  assert.strictEqual(A.TONES.length, 12);
  assert.strictEqual(A.PICKABLE_TONES.length, 11);
  assert.strictEqual(A.FALLBACK_TONE, 'graphite');
  assert.ok(!A.PICKABLE_TONES.includes('graphite'));
  assert.ok(A.TONES.includes('graphite'));
  assert.strictEqual(A.GLYPH_IDS.length, 24);
  assert.ok(A.GLYPH_IDS.includes('spark'));
  for (const id of A.GLYPH_IDS) {
    const prims = A.GLYPHS[id];
    assert.ok(Array.isArray(prims) && prims.length >= 1, 'glyph ' + id + ' primitives');
    for (const [tag, attrs] of prims) {
      assert.ok(['path', 'rect', 'circle', 'line', 'polyline', 'polygon'].includes(tag), 'valid svg tag ' + tag);
      assert.ok(attrs && typeof attrs === 'object');
    }
  }
});

const REPO_ROOT = path.resolve(__dirname, '../..');
const CSS_SRC = path.resolve(__dirname, '../lyra_server/static/atrium.css');

function resolvePython(script, extraArgs) {
  const envPy = process.env.LYRA_PYTHON || process.env.PYTHON;
  const candidates = [];
  if (envPy) candidates.push([envPy, []]);
  if (process.platform === 'win32') {
    candidates.push(['py', ['-3']], ['python', []], ['python3', []]);
  } else {
    candidates.push(['python3', []], ['python', []], ['/opt/homebrew/bin/python3.11', []]);
  }
  let lastErr = null;
  for (const [cmd, prefix] of candidates) {
    try {
      return execFileSync(cmd, prefix.concat(['-c', script], extraArgs), {
        cwd: REPO_ROOT,
        encoding: 'utf8',
        stdio: ['ignore', 'pipe', 'pipe'],
      });
    } catch (err) {
      lastErr = err;
    }
  }
  throw new Error('No working Python interpreter found for atrium parity test: ' + (lastErr && lastErr.message));
}

check('fnv1a32 and resolveAutoIcon match atrium.py exactly', () => {
  const cases = [
    [1, 'Texas Hold\'em Poker'],
    [2, 'Pomodoro Timer'],
    [42, 'Sleep EEG Monitor'],
    [99, 'Unknown Widget XYZ'],
    [1234, 'Music Player'],
    [5678, 'Lab Experiments'],
    [9012, 'Chart & Stats'],
    [3456, 'Code Diff Viewer'],
    [7890, 'Reading Paper'],
  ];
  const py = resolvePython(
    'import json, sys; sys.path.insert(0, "server"); from lyra_server import atrium as m; ' +
    'cases = json.loads(sys.argv[1]); ' +
    'print(json.dumps([[m.fnv1a_32(mid), m.resolve_auto_icon_ref(mid, t)] for mid, t in cases]))',
    [JSON.stringify(cases)],
  );
  const expected = JSON.parse(py);
  for (let i = 0; i < cases.length; i++) {
    const [mid, title] = cases[i];
    assert.strictEqual(A.fnv1a32(mid), expected[i][0], 'fnv1a32 mismatch for ' + mid);
    assert.strictEqual(A.resolveAutoIcon(mid, title).ref, expected[i][1], 'resolveAutoIcon mismatch for ' + title);
  }
  const fb = A.parseIconRef('sha256:deadbeef', 99, 'Poker');
  assert.strictEqual(fb.glyph, 'cards', 'invalid/unsupported ref falls back to deterministic auto icon');
  assert.strictEqual(A.parseIconRef('glyph:note:teal', 99, 'Poker').ref, 'glyph:note:teal');
});

check('computeStripLayout enforces 1440/1280/1024/390 caps, divider, temp priority and collapse', () => {
  const mk = (prefix, n) => Array.from({ length: n }, (_, i) => ({ kind: prefix, id: i + 1 }));
  assert.deepStrictEqual(A.computeStripLayout([], [], 1440, 260).showOverflow, false);
  assert.strictEqual(A.computeStripLayout([], [], 1440, 260).curated.length, 0);

  // 1440px: 7 max cells, exact fit with divider.
  const l1440 = A.computeStripLayout(mk('item', 6), mk('temp', 1), 1440, 260);
  assert.strictEqual(l1440.maxCells, 7);
  assert.strictEqual(l1440.curated.length, 6);
  assert.strictEqual(l1440.temps.length, 1);
  assert.strictEqual(l1440.showSep, true);
  assert.strictEqual(l1440.showOverflow, false);

  // 1440px overflow: keeps most recent temp[0], fills remaining 5 with curated, 1 overflow cell.
  const l1440ov = A.computeStripLayout(mk('item', 7), mk('temp', 2), 1440, 260);
  assert.strictEqual(l1440ov.showOverflow, true);
  assert.strictEqual(l1440ov.temps.length, 1);
  assert.strictEqual(l1440ov.temps[0].id, 1);
  assert.strictEqual(l1440ov.curated.length, 5);
  assert.strictEqual(l1440ov.showSep, true);
  assert.strictEqual(l1440ov.overflowCurated.length, 2);
  assert.strictEqual(l1440ov.overflowTemps.length, 1);

  // 1280px: 5 max cells.
  const l1280 = A.computeStripLayout(mk('item', 6), [], 1280, 188);
  assert.strictEqual(l1280.maxCells, 5);
  assert.strictEqual(l1280.curated.length, 4);
  assert.strictEqual(l1280.showOverflow, true);
  assert.strictEqual(l1280.showSep, false);

  // 1024px: 2 max cells -> [...] | [temp] (divider separates overflowed curated from temp).
  const l1024 = A.computeStripLayout(mk('item', 3), mk('temp', 1), 1024, 80);
  assert.strictEqual(l1024.maxCells, 2);
  assert.strictEqual(l1024.temps.length, 1);
  assert.strictEqual(l1024.curated.length, 0);
  assert.strictEqual(l1024.showOverflow, true);
  assert.strictEqual(l1024.showSep, true);

  // 390px: 2 max cells at 44px.
  const l390 = A.computeStripLayout(mk('item', 2), [], 390, 96);
  assert.strictEqual(l390.maxCells, 2);
  assert.strictEqual(l390.cellW, 44);
  assert.strictEqual(l390.curated.length, 2);
  assert.strictEqual(l390.showOverflow, false);

  // Extreme squeeze: collapses everything into 1 overflow button.
  const sq = A.computeStripLayout(mk('item', 4), mk('temp', 1), 1280, 40);
  assert.strictEqual(sq.collapsedAll, true);
  assert.strictEqual(sq.showOverflow, true);
  assert.strictEqual(sq.curated.length, 0);
  assert.strictEqual(sq.temps.length, 0);
  assert.strictEqual(sq.overflowCurated.length, 4);
  assert.strictEqual(sq.overflowTemps.length, 1);

  // forceOverflow (empty-folder management in Arrange mode) reserves More inside 7/5/2/2 cap.
  const f1440 = A.computeStripLayout(mk('item', 7), [], 1440, 260, true);
  assert.strictEqual(f1440.showOverflow, true);
  assert.strictEqual(f1440.curated.length + f1440.temps.length + 1, 7, '1440px with forceOverflow must stay <= 7 cells');
  const f1440single = A.computeStripLayout(mk('item', 1), [], 1440, 260, true);
  assert.strictEqual(f1440single.showOverflow, true);
  assert.strictEqual(f1440single.curated.length, 1);
  const f1280 = A.computeStripLayout(mk('item', 5), [], 1280, 220, true);
  assert.strictEqual(f1280.showOverflow, true);
  assert.strictEqual(f1280.curated.length + 1, 5);
  const f1024 = A.computeStripLayout(mk('item', 2), [], 1024, 120, true);
  assert.strictEqual(f1024.showOverflow, true);
  assert.strictEqual(f1024.curated.length + 1, 2);
  const fEmpty = A.computeStripLayout([], [], 1440, 260, true);
  assert.strictEqual(fEmpty.showOverflow, false, 'empty bar never forces More cell');
});

check('folder preview skips hidden items and Consul peers filter out locked items', () => {
  const byId = new Map([
    [1, { id: 1, hidden: true, icon_ref: 'glyph:spark:rose' }],
    [2, { id: 2, hidden: false, icon_ref: 'glyph:doc:teal' }],
    [3, { id: 3, hidden: true, icon_ref: 'glyph:code:clay' }],
    [4, { id: 4, hidden: false, icon_ref: 'glyph:note:ink' }],
    [5, { id: 5, hidden: false, icon_ref: 'glyph:map:sage' }],
  ]);
  const prev = A.selectFolderPreviewItems([1, 2, 3, 4, 5], (id) => byId.get(id));
  assert.deepStrictEqual(prev.map((x) => x.id), [2, 4, 5]);

  const items = [
    { id: 10, folder_id: null, locked: false, pinned_by: 2, widget: {} },
    { id: 11, folder_id: null, locked: true, pinned_by: 1, widget: {} },
    { id: 12, folder_id: null, locked: false, pinned_by: 1, widget: {} },
    { id: 13, folder_id: 99, locked: false, pinned_by: 2, widget: {} },
  ];
  assert.deepStrictEqual(
    A.filterCreateFolderPeers(items, items[0], 'consul', 2, () => null).map((x) => x.id),
    [12],
    'Consul omits locked peer #11 and folder child #13',
  );
  assert.deepStrictEqual(
    A.filterCreateFolderPeers(items, items[0], 'owner', 1, () => null).map((x) => x.id),
    [11, 12],
    'Owner keeps locked peer #11',
  );

  const css = fs.readFileSync(CSS_SRC, 'utf8');
  assert.ok(css.includes('light-dark(#965466, #895261)'), 'dark rose matches frozen spec #895261');
  assert.ok(/\.atrium-tile\.is-folder\s*\{[^}]*place-items:\s*stretch;/.test(css), 'folder tile sets place-items: stretch');
  assert.ok(/\.atrium-pop\.is-arranging \.atrium-grid-cell\.is-editable[^{]*\{[^}]*touch-action:\s*none;/.test(css), 'editable arrange tiles set touch-action: none');
});

check('permissions matrix enforces Owner, Consul, Senator and lock rules', () => {
  // Owner can edit/remove/lock even locked Guest items and folders.
  const ow = A.permissions('owner', { kind: 'item', locked: true, parentLocked: true, guestWritten: true, pinnedBy: 99, viewerId: 1 });
  assert.strictEqual(ow.canPin, true);
  assert.strictEqual(ow.canEdit, true);
  assert.strictEqual(ow.canRemove, true);
  assert.strictEqual(ow.canLock, true);
  assert.strictEqual(ow.canCreateFolder, true);

  // Consul edits unlocked items (including Owner's), cannot pin Guest widgets, cannot lock, blocked by locks.
  const co = A.permissions('consul', { kind: 'item', locked: false, pinnedBy: 1, viewerId: 2, guestWritten: true });
  assert.strictEqual(co.canEdit, true);
  assert.strictEqual(co.canRemove, true);
  assert.strictEqual(co.canPin, false);
  assert.strictEqual(co.canLock, false);
  assert.strictEqual(co.canCreateFolder, true);
  const coLocked = A.permissions('consul', { kind: 'item', locked: true, pinnedBy: 2, viewerId: 2 });
  assert.strictEqual(coLocked.canEdit, false);
  assert.strictEqual(coLocked.showLockBadge, true);
  const coFolderChildLocked = A.permissions('consul', { kind: 'folder', locked: false, hasLockedChild: true });
  assert.strictEqual(coFolderChildLocked.canDeleteFolder, false);

  // Senator edits only own unlocked items; cannot create/delete folders or edit others.
  const seOwn = A.permissions('senator', { kind: 'item', locked: false, pinnedBy: 3, viewerId: 3 });
  assert.strictEqual(seOwn.canEdit, true);
  assert.strictEqual(seOwn.canRemove, true);
  assert.strictEqual(seOwn.canCreateFolder, false);
  assert.strictEqual(seOwn.canDeleteFolder, false);
  const seOther = A.permissions('senator', { kind: 'item', locked: false, pinnedBy: 1, viewerId: 3 });
  assert.strictEqual(seOther.canEdit, false);
  assert.strictEqual(seOther.showLockBadge, true);
  const seParentLocked = A.permissions('senator', { kind: 'item', locked: false, parentLocked: true, pinnedBy: 3, viewerId: 3 });
  assert.strictEqual(seParentLocked.canEdit, false);
  assert.strictEqual(seParentLocked.showLockBadge, true);
  const seFolder = A.permissions('senator', { kind: 'folder', locked: false });
  assert.strictEqual(seFolder.canEdit, false);
  assert.strictEqual(seFolder.canCreateFolder, false);
  assert.strictEqual(seFolder.canDeleteFolder, false);
});

check('classifyDragZone uses middle 50% for folder creation/drop', () => {
  assert.strictEqual(A.classifyDragZone(0, 40), 'before');
  assert.strictEqual(A.classifyDragZone(9.9, 40), 'before');
  assert.strictEqual(A.classifyDragZone(10, 40), 'center');
  assert.strictEqual(A.classifyDragZone(20, 40), 'center');
  assert.strictEqual(A.classifyDragZone(30, 40), 'center');
  assert.strictEqual(A.classifyDragZone(30.1, 40), 'after');
  assert.strictEqual(A.classifyDragZone(40, 40), 'after');
});

check('shouldApplyLayout fences stale revisions, sequences and sessions', () => {
  const st = { gen: 2, sessGen: 5, appliedSeq: 4, layout: { rev: 10 }, rev: 10 };
  assert.strictEqual(A.shouldApplyLayout(st, 11, 5, 2, 5), true);
  assert.strictEqual(A.shouldApplyLayout(st, 10, 4, 2, 5), true);
  assert.strictEqual(A.shouldApplyLayout(st, 9, 5, 2, 5), false, 'older rev rejected');
  assert.strictEqual(A.shouldApplyLayout(st, 12, 3, 2, 5), false, 'older seq rejected');
  assert.strictEqual(A.shouldApplyLayout(st, 12, 5, 1, 5), false, 'stale gen rejected');
  assert.strictEqual(A.shouldApplyLayout(st, 12, 5, 2, 4), false, 'stale session rejected');
  assert.strictEqual(A.shouldApplyLayout({ gen: 1, sessGen: 1, appliedSeq: 0, layout: null, rev: -1 }, 0, 1, 1, 1), true);
});

console.log('test_atrium_frontend_unit.js: ' + passed + '/' + passed + ' passed');
