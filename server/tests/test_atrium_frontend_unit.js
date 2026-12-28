// Task #377 Stage 3 unit tests (Node):
// - 12 muted tones (11 pickable + graphite fallback), 24 SVG glyphs (zero HTML strings)
// - fnv1a32 + resolveAutoIcon exact parity with atrium.py
// - computeStripLayout by measured room and tile width, fallback caps, 390, divider, temp-under-pressure, collapse-all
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
  assert.strictEqual(A.GLYPH_IDS.length, 26);
  assert.ok(A.GLYPH_IDS.includes('traffic'));
  assert.ok(A.GLYPH_IDS.includes('server'));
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

check('Calendar uses all seven English weekdays and unpadded days 1 through 31', () => {
  // 1 January 2024 was Monday. Both ends of each local day must show the same face.
  const weekdays = ['MON', 'TUE', 'WED', 'THU', 'FRI', 'SAT', 'SUN'];
  for (let d = 1; d <= 31; d++) {
    const midnight = new Date(2024, 0, d + 1).getTime();
    const face = { key: '2024-1-' + d, weekday: weekdays[(d - 1) % 7], day: String(d), midnight };
    assert.deepStrictEqual(A.calendarDate(new Date(2024, 0, d).getTime()), face);
    assert.deepStrictEqual(A.calendarDate(midnight - 1), face);
  }
});

check('Calendar rolls over at local midnight on leap day and New Year', () => {
  for (const [month, day, key, weekday, nextKey, nextWeekday] of [
    [1, 29, '2024-2-29', 'THU', '2024-3-1', 'FRI'],
    [11, 31, '2024-12-31', 'TUE', '2025-1-1', 'WED'],
  ]) {
    const midnight = new Date(2024, month, day + 1).getTime();
    assert.deepStrictEqual(A.calendarDate(midnight - 1), { key, weekday, day: String(day), midnight });
    assert.deepStrictEqual(A.calendarDate(midnight), {
      key: nextKey, weekday: nextWeekday, day: '1', midnight: new Date(2024, month, day + 2).getTime(),
    });
  }
});

check('Calendar keeps English labels in a Chinese locale and follows 23- and 25-hour days', () => {
  // Isolate the process locale and timezone. The last instant of each Sunday is already Monday in UTC.
  const spring = Date.UTC(2026, 2, 9, 4), autumn = Date.UTC(2026, 10, 2, 5);
  const week = Array.from({ length: 7 }, (_, i) => Date.UTC(2024, 0, i + 1, 17));
  const instants = [Date.UTC(2026, 2, 8, 5), spring - 1, Date.UTC(2026, 10, 1, 4), autumn - 1, ...week];
  const probe = 'require(process.argv[1]); const times = JSON.parse(process.argv[2]); ' +
    'console.log(JSON.stringify(times.map(t => globalThis.LyraAtrium.calendarDate(t))));';
  const output = execFileSync(process.execPath, ['-e', probe, SRC, JSON.stringify(instants)], {
    env: { ...process.env, TZ: 'America/New_York', LANG: 'zh_CN.UTF-8', LC_ALL: 'zh_CN.UTF-8' },
    encoding: 'utf8', timeout: 10000,
  });
  const march = { key: '2026-3-8', weekday: 'SUN', day: '8', midnight: spring };
  const november = { key: '2026-11-1', weekday: 'SUN', day: '1', midnight: autumn };
  const faces = JSON.parse(output);
  assert.deepStrictEqual(faces.slice(0, 4), [march, march, november, november]);
  assert.deepStrictEqual(faces.slice(4).map(f => f.weekday), ['MON', 'TUE', 'WED', 'THU', 'FRI', 'SAT', 'SUN']);
});

check('computeStripLayout fits the measured room, keeps the phone launcher, divider, temp priority and collapse', () => {
  const mk = (prefix, n) => Array.from({ length: n }, (_, i) => ({ kind: prefix, id: i + 1 }));
  assert.deepStrictEqual(A.computeStripLayout([], [], 1440, 302).showOverflow, false);
  assert.strictEqual(A.computeStripLayout([], [], 1440, 302).curated.length, 0);

  // Room for 7 cells at 42px each (7*42 + 8 = 302px), exact fit with divider.
  const l1440 = A.computeStripLayout(mk('item', 6), mk('temp', 1), 1440, 302);
  assert.strictEqual(l1440.maxCells, 7);
  assert.strictEqual(l1440.cellW, 42);
  assert.strictEqual(l1440.curated.length, 6);
  assert.strictEqual(l1440.temps.length, 1);
  assert.strictEqual(l1440.showSep, true);
  assert.strictEqual(l1440.showOverflow, false);

  // Overflow: keeps most recent temp[0], fills remaining 5 with curated, 1 overflow cell.
  const l1440ov = A.computeStripLayout(mk('item', 7), mk('temp', 2), 1440, 302);
  assert.strictEqual(l1440ov.showOverflow, true);
  assert.strictEqual(l1440ov.temps.length, 1);
  assert.strictEqual(l1440ov.temps[0].id, 1);
  assert.strictEqual(l1440ov.curated.length, 5);
  assert.strictEqual(l1440ov.showSep, true);
  assert.strictEqual(l1440ov.overflowCurated.length, 2);
  assert.strictEqual(l1440ov.overflowTemps.length, 1);

  // Room for 5 cells at 42px each (5*42 = 210px).
  const l1280 = A.computeStripLayout(mk('item', 6), [], 1280, 210);
  assert.strictEqual(l1280.maxCells, 5);
  assert.strictEqual(l1280.cellW, 42);
  assert.strictEqual(l1280.curated.length, 4);
  assert.strictEqual(l1280.showOverflow, true);
  assert.strictEqual(l1280.showSep, false);

  // Room for 2 cells -> [temp] | [...] (divider separates temp from overflowed curated).
  const l1024 = A.computeStripLayout(mk('item', 3), mk('temp', 1), 1024, 92);
  assert.strictEqual(l1024.maxCells, 2);
  assert.strictEqual(l1024.cellW, 42);
  assert.strictEqual(l1024.temps.length, 1);
  assert.strictEqual(l1024.curated.length, 0);
  assert.strictEqual(l1024.showOverflow, true);
  assert.strictEqual(l1024.showSep, true);

  // 1024px separator clamp: 84px fits 2x42px without sep, collapses to 1 collection button with sep.
  const l1024sep = A.computeStripLayout(mk('item', 1), mk('temp', 1), 1024, 84);
  assert.strictEqual(l1024sep.collapsedAll, true);
  assert.strictEqual(l1024sep.showOverflow, true);
  assert.strictEqual(l1024sep.showSep, false);

  // Strict < 640px compact predicate (never coupled to isPhone / 960px).
  assert.strictEqual(A.isCompactAtriumWidth(320), true);
  assert.strictEqual(A.isCompactAtriumWidth(359), true);
  assert.strictEqual(A.isCompactAtriumWidth(360), true);
  assert.strictEqual(A.isCompactAtriumWidth(390), true);
  assert.strictEqual(A.isCompactAtriumWidth(639), true);
  assert.strictEqual(A.isCompactAtriumWidth(640), false);
  assert.strictEqual(A.isCompactAtriumWidth(768), false);
  assert.strictEqual(A.isCompactAtriumWidth(1280), false);

  // 640px: expands to 2 cells at 44px when measured space permits, else collapses on squeeze/separator.
  const l640 = A.computeStripLayout(mk('item', 2), [], 640, 96);
  assert.strictEqual(l640.maxCells, 2);
  assert.strictEqual(l640.cellW, 44);
  assert.strictEqual(l640.curated.length, 2);
  assert.strictEqual(l640.showOverflow, false);
  const l640sq = A.computeStripLayout(mk('item', 2), [], 640, 80);
  assert.strictEqual(l640sq.collapsedAll, true);
  assert.strictEqual(l640sq.showOverflow, true);
  const l640sep = A.computeStripLayout(mk('item', 1), mk('temp', 1), 640, 90);
  assert.strictEqual(l640sep.collapsedAll, true);
  assert.strictEqual(l640sep.showSep, false);

  // 320..639px: always collapse to 1 compact launcher button (even for 1 item).
  for (const mw of [320, 359, 360, 390, 430, 639]) {
    const one = A.computeStripLayout(mk('item', 1), [], mw, 120);
    assert.strictEqual(one.maxCells, 1, mw + ' single item maxCells');
    assert.strictEqual(one.collapsedAll, true, mw + ' single item collapsedAll');
    assert.strictEqual(one.showOverflow, true, mw + ' single item showOverflow');
    assert.strictEqual(one.overflowCurated.length, 1, mw + ' single item overflowCurated');
    const many = A.computeStripLayout(mk('item', 3), mk('temp', 1), mw, 200);
    assert.strictEqual(many.collapsedAll, true, mw + ' multi item collapsedAll');
    assert.strictEqual(many.showSep, false, mw + ' multi item no sep');
    assert.strictEqual(many.overflowCurated.length, 3, mw + ' multi item curated overflow');
    assert.strictEqual(many.overflowTemps.length, 1, mw + ' multi item temp overflow');
  }

  // Extreme squeeze: collapses everything into 1 overflow button.
  const sq = A.computeStripLayout(mk('item', 4), mk('temp', 1), 1280, 42);
  assert.strictEqual(sq.collapsedAll, true);
  assert.strictEqual(sq.showOverflow, true);
  assert.strictEqual(sq.curated.length, 0);
  assert.strictEqual(sq.temps.length, 0);
  assert.strictEqual(sq.overflowCurated.length, 4);
  assert.strictEqual(sq.overflowTemps.length, 1);

  // forceOverflow (empty-folder management in Arrange mode) reserves More inside the measured room.
  const f1440 = A.computeStripLayout(mk('item', 7), [], 1440, 302, true);
  assert.strictEqual(f1440.showOverflow, true);
  assert.strictEqual(f1440.curated.length + f1440.temps.length + 1, 7, 'forceOverflow must stay within the 7 cells that fit');
  const f1440single = A.computeStripLayout(mk('item', 1), [], 1440, 302, true);
  assert.strictEqual(f1440single.showOverflow, true);
  assert.strictEqual(f1440single.curated.length, 1);
  const f1280 = A.computeStripLayout(mk('item', 5), [], 1280, 220, true);
  assert.strictEqual(f1280.showOverflow, true);
  assert.strictEqual(f1280.curated.length + 1, 5);
  const f1024 = A.computeStripLayout(mk('item', 2), [], 1024, 120, true);
  assert.strictEqual(f1024.showOverflow, true);
  assert.strictEqual(f1024.curated.length + 1, 2);
  const fEmpty = A.computeStripLayout([], [], 1440, 302, true);
  assert.strictEqual(fEmpty.showOverflow, false, 'empty bar never forces More cell');
});

check('computeStripLayout has no fixed cap once the room is measured', () => {
  const mk = (prefix, n) => Array.from({ length: n }, (_, i) => ({ kind: prefix, id: i + 1 }));
  const shown = (l) => l.curated.length + l.temps.length + (l.showOverflow ? 1 : 0);

  const wide = A.computeStripLayout(mk('item', 18), [], 1440, 536);
  assert.deepStrictEqual([wide.maxCells, wide.curated.length, wide.showOverflow, wide.overflowCurated.length], [12, 11, true, 7]);
  const all = A.computeStripLayout(mk('item', 18), [], 1920, 1016);
  assert.deepStrictEqual([all.maxCells, all.curated.length, all.showOverflow], [24, 18, false]);
  assert.strictEqual(shown(A.computeStripLayout(mk('item', 9), [], 1024, 130)), 3, 'a narrow window follows its room too');
  assert.strictEqual(shown(A.computeStripLayout(mk('item', 9), [], 1280, 377.9)), 8, 'never rounds up');
  assert.strictEqual(shown(A.computeStripLayout(mk('item', 18), [], 1440, 536, true)), 12, 'More for empty folders stays inside the room');

  // Touch screens draw 44px tiles at any width, so fewer fit in the same room.
  assert.strictEqual(shown(A.computeStripLayout(mk('item', 18), [], 1366, 462)), 11);
  const touch = A.computeStripLayout(mk('item', 18), [], 1366, 462, false, 44);
  assert.deepStrictEqual([touch.cellW, shown(touch)], [44, 10]);

  // Without a measurement the old widths decide, and a phone keeps its one launcher whatever it measures.
  for (const none of [undefined, null, NaN, Infinity]) {
    assert.deepStrictEqual([1440, 1280, 1024].map((w) => A.computeStripLayout(mk('item', 18), [], w, none).maxCells), [7, 5, 2]);
  }
  assert.strictEqual(shown(A.computeStripLayout(mk('item', 18), [], 639, 4000)), 1);

  // Once every pinned app is shown, the room left goes to the next most recent temps.
  const temps = A.computeStripLayout(mk('item', 2), mk('temp', 9), 1440, 8 * 42 + 8);
  assert.deepStrictEqual(temps.temps.map((t) => t.id), [1, 2, 3, 4, 5]);
  assert.deepStrictEqual([temps.curated.length, temps.overflowTemps.map((t) => t.id), temps.showSep], [2, [6, 7, 8, 9], true]);
  const tight = A.computeStripLayout(mk('item', 2), mk('temp', 9), 1440, 8 * 42);     // the divider does not fit as well
  assert.deepStrictEqual([tight.temps.length, tight.curated.length, tight.overflowTemps.length], [4, 2, 5]);
  assert.strictEqual(A.computeStripLayout([], mk('temp', 9), 1440, 5 * 42).temps.length, 4, 'temps alone fill the room');
});

check('Calendar takes one of four folder slots and stays private in the compact preview', () => {
  const calendar = { kind: 'native', id: 'calendar' };
  const refs = [1, 2, 3, 4].map(id => ({ kind: 'item', id }));
  const peek = entries => A.selectFolderPreviewItems(entries, ref => ref);
  assert.deepStrictEqual(peek([...refs, calendar]), refs);
  const first = [refs[0], calendar, ...refs.slice(1)];
  assert.deepStrictEqual(peek(first), first.slice(0, 4));
  const preview = isOwner => A.selectCompactPreviewEntries([{ kind: 'folder', folder: {} }], {
    isOwner, getFolderEntries: () => first, getItem: ref => ref,
  });
  assert.deepStrictEqual(preview(true)[1], { kind: 'native', id: 'calendar', item: calendar });
  assert.deepStrictEqual(preview(false).map(e => e.item), refs);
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
  const expectedTones = {
    slate: ['#8290B3', '#7987AA', '#6F7EA3', '#67759A', '#5B698E', '#536185'],
    ink: ['#5C8EED', '#5384E2', '#457AE0', '#3C71D5', '#3064CA', '#275BC0'],
    dusk: ['#8C7FE8', '#8376DD', '#7B6ADA', '#7261D0', '#6754C4', '#5F4BBA'],
    plum: ['#B772C2', '#AE69B9', '#A75CB3', '#9E53A9', '#92469E', '#883D94'],
    rose: ['#DB647F', '#D15A76', '#CC4B6C', '#C14163', '#B53258', '#AA274F'],
    clay: ['#D76F45', '#CD663C', '#C85827', '#BE4F1C', '#B14101', '#A73700'],
    ochre: ['#C98723', '#BF7E13', '#B97300', '#AF6A00', '#A35D00', '#9A5400'],
    olive: ['#90A044', '#87973A', '#7E8F22', '#758513', '#6A7900', '#627000'],
    sage: ['#54A56D', '#4B9B64', '#399358', '#2E8A50', '#1A7E43', '#08753B'],
    teal: ['#39A49C', '#2C9A92', '#00928A', '#008981', '#007D76', '#00746D'],
    harbour: ['#1EA0C3', '#0396B9', '#008EB4', '#0085AA', '#00799E', '#007095'],
    graphite: ['#8F9193', '#86888A', '#7D7F81', '#747678', '#696A6D', '#606264'],
  };
  for (const [tone, [l1, d1, l2, d2, l3, d3]] of Object.entries(expectedTones)) {
    const line = css.split('\n').find((l) => l.includes('[data-tone="' + tone + '"]'));
    assert.ok(line, 'missing tone line for ' + tone);
    assert.ok(line.includes('--t1: light-dark(' + l1 + ', ' + d1 + ')'), tone + ' --t1');
    assert.ok(line.includes('--t2: light-dark(' + l2 + ', ' + d2 + ')'), tone + ' --t2');
    assert.ok(line.includes('--t3: light-dark(' + l3 + ', ' + d3 + ')'), tone + ' --t3');
  }
  assert.ok(/\.atrium-cell\s*\{[^}]*width:\s*42px;[^}]*height:\s*40px;/.test(css), 'desktop cell is 42x40px');
  assert.ok(/\.atrium-tile\s*\{[^}]*width:\s*34px;[^}]*height:\s*34px;/.test(css), 'topbar tile is 34px');
  assert.ok(/\.atrium-tile\.is-lg\s*\{[^}]*width:\s*54px;[^}]*height:\s*54px;/.test(css), 'picker tile is 54px');
  assert.ok(!css.includes('backdrop-filter'), 'zero backdrop-filter in atrium.css');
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
  assert.strictEqual(seOther.canEditLabel, false);
  assert.strictEqual(seOther.canEditIcon, true);
  assert.strictEqual(seOther.canUploadIcons, true);
  assert.strictEqual(seOther.showLockBadge, true);
  const seOtherGuest = A.permissions('senator', { kind: 'item', locked: false, pinnedBy: 1, viewerId: 3, guestWritten: true });
  assert.strictEqual(seOtherGuest.canEditIcon, false);
  const coGuest = A.permissions('consul', { kind: 'item', locked: false, pinnedBy: 1, viewerId: 2, guestWritten: true });
  assert.strictEqual(coGuest.canEditIcon, false);
  const seOtherLocked = A.permissions('senator', { kind: 'item', locked: true, pinnedBy: 1, viewerId: 3 });
  assert.strictEqual(seOtherLocked.canEditIcon, false);
  const seParentLocked = A.permissions('senator', { kind: 'item', locked: false, parentLocked: true, pinnedBy: 3, viewerId: 3 });
  assert.strictEqual(seParentLocked.canEdit, false);
  assert.strictEqual(seParentLocked.canEditIcon, false);
  assert.strictEqual(seParentLocked.showLockBadge, true);
  const seFolder = A.permissions('senator', { kind: 'folder', locked: false });
  assert.strictEqual(seFolder.canEdit, false);
  assert.strictEqual(seFolder.canEditIcon, false);
  assert.strictEqual(seFolder.canCreateFolder, false);
  assert.strictEqual(seFolder.canDeleteFolder, false);

  // Task #473: pure Guest personal Atrium allows flat pin/edit/label/glyph-icon/move/remove, forbids folders/custom-icons/locks.
  const gItem = A.permissions('guest', { kind: 'item', locked: false, guestWritten: true, pinnedBy: 42, viewerId: 42 });
  assert.strictEqual(gItem.canPin, true);
  assert.strictEqual(gItem.canEdit, true);
  assert.strictEqual(gItem.canEditLabel, true);
  assert.strictEqual(gItem.canEditIcon, true);
  assert.strictEqual(gItem.canUploadIcons, false);
  assert.strictEqual(gItem.canRemove, true);
  assert.strictEqual(gItem.canMove, true);
  assert.strictEqual(gItem.canCreateFolder, false);
  assert.strictEqual(gItem.canDeleteFolder, false);
  assert.strictEqual(gItem.canLock, false);
  assert.strictEqual(gItem.canManageEmptyFolders, false);
  assert.strictEqual(gItem.showLockBadge, false);
  const gFolder = A.permissions('guest', { kind: 'folder', locked: false });
  assert.strictEqual(gFolder.canPin, false);
  assert.strictEqual(gFolder.canEdit, false);
  assert.strictEqual(gFolder.canCreateFolder, false);
  assert.strictEqual(gFolder.canDeleteFolder, false);

  // Task #473: Guest desktop hotkey storage is isolated per principal and never falls back to Owner's unscoped key.
  assert.strictEqual(A.hotkeyStorageKeyFor('owner', 1), A.HOTKEY_STORAGE_KEY);
  assert.strictEqual(A.hotkeyStorageKeyFor('guest', 42), A.HOTKEY_STORAGE_KEY + ':guest:42');
  assert.strictEqual(A.hotkeyStorageKeyFor('guest', null), null);
  const memStore = (() => {
    const d = Object.create(null);
    return {
      getItem: (k) => (k in d ? d[k] : null),
      setItem: (k, v) => { d[k] = String(v); },
      removeItem: (k) => { delete d[k]; },
    };
  })();
  A.writeHotkeysToStorage({ '1': { kind: 'item', mid: 100 } }, memStore, A.hotkeyStorageKeyFor('owner', 1));
  A.writeHotkeysToStorage({ '1': { kind: 'item', mid: 200 } }, memStore, A.hotkeyStorageKeyFor('guest', 42));
  assert.strictEqual(A.readHotkeysFromStorage(memStore, A.hotkeyStorageKeyFor('owner', 1))['1'].mid, 100);
  assert.strictEqual(A.readHotkeysFromStorage(memStore, A.hotkeyStorageKeyFor('guest', 42))['1'].mid, 200);
  assert.deepStrictEqual(A.readHotkeysFromStorage(memStore, A.hotkeyStorageKeyFor('guest', null)), {});
  assert.strictEqual(A.writeHotkeysToStorage({ '1': { kind: 'item', mid: 300 } }, memStore, null), false);
  const validSha = 'a'.repeat(64);
  const customParsed = A.parseIconRef('sha256:' + validSha, 99, 'Poker', 'contain');
  assert.strictEqual(customParsed.kind, 'custom');
  assert.strictEqual(customParsed.sha256, validSha);
  assert.strictEqual(customParsed.url, '/api/v1/atrium/icons/' + validSha);
  assert.strictEqual(customParsed.fit, 'contain');
  assert.strictEqual(customParsed.fallback.glyph, 'cards');
  const customCover = A.parseIconRef('sha256:' + validSha, 99, 'Poker');
  assert.strictEqual(customCover.fit, 'cover');
  const upperSha = A.parseIconRef('sha256:' + 'A'.repeat(64), 99, 'Poker');
  assert.strictEqual(upperSha.kind, 'glyph');
  const css = fs.readFileSync(CSS_SRC, 'utf8');
  assert.ok(css.includes('.atrium-tile.is-custom'), 'custom tile CSS present');
  assert.ok(css.includes('.atrium-art::after'), 'custom art enamel overlay present');
  assert.ok(css.includes('#f4f5f7'), 'paper backdrop gradient present');
  assert.ok(/\.atrium-custom-cell\s*\{[^}]*min-height:\s*58px;/.test(css), 'phone custom cell >= 58px');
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

check('resolvePopoverNavIndex handles header, grid rows, empty actions, and wrapping', () => {
  // Layout: 2 header btns [0, 1], 4 grid items [2, 3, 4, 5], 2 empty-folder btns [6, 7]
  assert.strictEqual(A.resolvePopoverNavIndex('ArrowDown', 0, 2, 4, 2, false), 2, 'header[0] -> grid[0]');
  assert.strictEqual(A.resolvePopoverNavIndex('ArrowDown', 1, 2, 4, 2, false), 2, 'header[1] -> grid[0]');
  assert.strictEqual(A.resolvePopoverNavIndex('ArrowDown', 0, 2, 0, 2, false), 1, 'empty grid falls through to next control');
  assert.strictEqual(A.resolvePopoverNavIndex('ArrowUp', 2, 2, 4, 2, true), 0, 'grid row1[0] -> header[0]');
  assert.strictEqual(A.resolvePopoverNavIndex('ArrowUp', 3, 2, 4, 2, true), 0, 'grid row1[1] -> header[0]');
  assert.strictEqual(A.resolvePopoverNavIndex('ArrowUp', 4, 2, 4, 2, false), 3, 'grid row2 -> previous control');
  assert.strictEqual(A.resolvePopoverNavIndex('ArrowRight', 1, 2, 4, 2, false), 2, 'right steps header -> grid');
  assert.strictEqual(A.resolvePopoverNavIndex('ArrowRight', 5, 2, 4, 2, false), 6, 'right steps grid -> empty action');
  assert.strictEqual(A.resolvePopoverNavIndex('ArrowRight', 7, 2, 4, 2, false), 0, 'right wraps last -> first');
  assert.strictEqual(A.resolvePopoverNavIndex('ArrowLeft', 0, 2, 4, 2, false), 7, 'left wraps first -> last');
  assert.strictEqual(A.resolvePopoverNavIndex('ArrowLeft', 2, 2, 4, 2, true), 1, 'left steps grid[0] -> last header');
  assert.strictEqual(A.resolvePopoverNavIndex('Home', 5, 2, 4, 2, false), 0, 'Home -> first');
  assert.strictEqual(A.resolvePopoverNavIndex('End', 0, 2, 4, 2, false), 7, 'End -> last');
  assert.strictEqual(A.resolvePopoverNavIndex('ArrowDown', -1, 2, 4, 2, false), 2, 'unfocused down -> grid[0]');
  assert.strictEqual(A.resolvePopoverNavIndex('ArrowUp', -1, 2, 4, 2, false), 7, 'unfocused up -> last');
  assert.strictEqual(A.resolvePopoverNavIndex('Enter', 0, 2, 4, 2, false), -1, 'non-nav key ignored');
  assert.strictEqual(A.resolvePopoverNavIndex('ArrowDown', 0, 0, 0, 0, false), -1, 'empty set -> -1');
});

check('computePopoverScrollTop reveals controls within sheet bounds without overshoot', () => {
  // Non-scrollable popover is a no-op.
  assert.strictEqual(A.computePopoverScrollTop(0, 1, 100, 500, 480, 560, null, false, 8), 0);
  // Already visible control is a no-op.
  assert.strictEqual(A.computePopoverScrollTop(40, 300, 100, 500, 140, 230, null, false, 8), 40);
  // Below bottom edge scrolls down with 8px breathing pad.
  assert.strictEqual(A.computePopoverScrollTop(0, 300, 100, 500, 470, 560, null, false, 8), 68);
  // Below bottom edge clamps at maxScroll.
  assert.strictEqual(A.computePopoverScrollTop(260, 300, 100, 500, 480, 570, null, false, 8), 300);
  // Above top edge scrolls up with 8px breathing pad.
  assert.strictEqual(A.computePopoverScrollTop(120, 300, 100, 500, 80, 170, null, false, 8), 92);
  // Above top edge clamps at 0.
  assert.strictEqual(A.computePopoverScrollTop(15, 300, 100, 500, 60, 150, null, false, 8), 0);
  // Header control clipped above scrolls cleanly to 0.
  assert.strictEqual(A.computePopoverScrollTop(220, 300, 100, 500, 40, 84, 150, true, 8), 0);
  // Non-header control behind sticky header clears stickyBottom + 8px pad.
  assert.strictEqual(A.computePopoverScrollTop(120, 300, 100, 500, 140, 230, 160, false, 8), 92);
});

check('remoteAutoIconSeed matches atrium.py and filterCreateFolderPeers isolates local vs remote IDs and roles', () => {
  const cases = [
    [1, 42, 'Partner Poll'],
    [7, 42, 'Lab Report'],
    [12, 999, 'Unknown Remote App'],
  ];
  const py = resolvePython(
    'import json, sys; sys.path.insert(0, "server"); from lyra_server import atrium as m; ' +
    'cases = json.loads(sys.argv[1]); ' +
    'print(json.dumps([[m._remote_auto_icon_seed(oid, mid), m.resolve_auto_icon_ref(m._remote_auto_icon_seed(oid, mid), t)] for oid, mid, t in cases]))',
    [JSON.stringify(cases)],
  );
  const expected = JSON.parse(py);
  for (let i = 0; i < cases.length; i++) {
    const [oid, mid, title] = cases[i];
    const seed = A.remoteAutoIconSeed(oid, mid);
    assert.strictEqual(seed, expected[i][0], 'seed mismatch for ' + oid + ':' + mid);
    assert.strictEqual(A.resolveAutoIcon(seed, title).ref, expected[i][1], 'remote auto icon mismatch for ' + title);
  }

  const localItem1 = { id: 1, folder_id: null, locked: false, pinned_by: 1, widget: {} };
  const remoteItem1 = { id: 1, remote: true, saved_guest_org_id: 7, remote_message_id: 42, folder_id: null, locked: false, pinned_by: 1 };
  const remoteItem2 = { id: 2, remote: true, saved_guest_org_id: 8, remote_message_id: 42, folder_id: null, locked: true, pinned_by: 1 };
  const all = [localItem1, remoteItem1, remoteItem2];
  const ownerPeersFromLocal = A.filterCreateFolderPeers(all, localItem1, 'owner', 1, () => null);
  assert.strictEqual(ownerPeersFromLocal.length, 2, 'Owner sees remote items even when numeric id collides with local #1');
  const ownerPeersFromRemote = A.filterCreateFolderPeers(all, remoteItem1, 'owner', 1, () => null);
  assert.ok(ownerPeersFromRemote.includes(localItem1), 'Owner remote peer list retains local #1');
  assert.ok(!ownerPeersFromRemote.includes(remoteItem1), 'source remote item excluded');
  const consulPeers = A.filterCreateFolderPeers(all, localItem1, 'consul', 2, () => null);
  assert.strictEqual(consulPeers.length, 0, 'Consul sees zero remote peers');
  const consulFromRemote = A.filterCreateFolderPeers(all, remoteItem1, 'consul', 2, () => null);
  assert.strictEqual(consulFromRemote.length, 0, 'Consul cannot create folder from remote item');
});

check('atrium.css defines persistent bottom-left external-org corner badge and isolated dimming', () => {
  const css = fs.readFileSync(CSS_SRC, 'utf8');
  assert.ok(!css.includes('backdrop-filter'), 'zero backdrop-filter in atrium.css');
  assert.ok(/\.atrium-org-pip\s*\{[^}]*bottom:\s*-2px;[^}]*left:\s*-2px;[^}]*width:\s*11px;[^}]*height:\s*11px;/.test(css), 'desktop 11px bottom-left badge');
  assert.ok(/\.atrium-org-pip\s*\{[^}]*background:\s*var\(--at-badge-bg\);[^}]*color:\s*var\(--at-badge-ink\);/.test(css), 'reuses --at-badge-* tokens');
  assert.ok(/\.atrium-org-pip\s*\{[^}]*box-shadow:\s*0 0 0 2px var\(--bg-2\);/.test(css), '2px --bg-2 halo on desktop');
  assert.ok(/\.atrium-tile\.is-lg \.atrium-org-pip\s*\{[^}]*bottom:\s*-4px;[^}]*left:\s*-4px;[^}]*width:\s*16px;[^}]*height:\s*16px;[^}]*box-shadow:\s*0 0 0 2px var\(--raised\);/.test(css), 'drawer 16px badge with --raised halo');
  assert.ok(/\.atrium-tile\.is-dimmed > \.atrium-art\s*\{[^}]*opacity:\s*\.55;[^}]*filter:\s*saturate\(\.35\);/.test(css), 'dimming isolates .atrium-art only');
  assert.ok(/\.atrium-modal-scrim\s*\{[^}]*z-index:\s*68;[^}]*touch-action:\s*none;/.test(css), 'modal fallback scrim sits above drawer');
  assert.ok(/\.atrium-pop\.is-remote-fallback\s*\{[^}]*z-index:\s*69;/.test(css), 'fallback alertdialog sits above modal scrim');
  assert.ok(/prefers-reduced-motion:\s*reduce[\s\S]*\.atrium-org-ring\s*\{[^}]*animation:\s*none;/.test(css), 'reduced motion stops spinner ring');
});

check('selectCompactPreviewEntries flattens folders, skips hidden/remote for non-owners, deduplicates, and caps at 4', () => {
  assert.deepStrictEqual(A.selectCompactPreviewEntries([]), []);
  assert.deepStrictEqual(A.selectCompactPreviewEntries([
    { kind: 'item', item: { id: 1, hidden: true, widget_message_id: null } },
  ]), []);

  const emptyFolder = { id: 10, item_ids: [], entries: [] };
  const hiddenOnlyFolder = { id: 11, item_ids: [2], entries: [{ kind: 'item', id: 2 }] };
  const itemsById = {
    1: { id: 1, hidden: true },
    2: { id: 2, hidden: true },
    3: { id: 3, widget_message_id: 103 },
    4: { id: 4, widget_message_id: 104 },
    5: { id: 5, widget_message_id: 105 },
    6: { id: 6, widget_message_id: 106 },
    7: { id: 7, widget_message_id: 107 },
    8: { id: 8, widget_message_id: 108 },
  };
  const remoteById = {
    1: { id: 1, remote: true, saved_guest_org_id: 7, remote_message_id: 501 },
    2: { id: 2, remote: true, saved_guest_org_id: 7, remote_message_id: 502 },
  };
  const getItem = (ref) => {
    if (ref && typeof ref === 'object') {
      return ref.kind === 'remote_item' ? remoteById[ref.id] || null : itemsById[ref.id] || null;
    }
    return itemsById[ref] || null;
  };
  const getFolderEntries = (f) => (f && Array.isArray(f.entries) ? f.entries : []);

  assert.deepStrictEqual(
    A.selectCompactPreviewEntries([
      { kind: 'folder', folder: emptyFolder },
      { kind: 'folder', folder: hiddenOnlyFolder },
    ], { getFolderEntries, getItem, isOwner: true }),
    [],
    'empty and hidden-only folders produce empty preview',
  );

  // 1, 2, 3, 4, and 6 root items preserve order and cap at 4.
  for (const n of [1, 2, 3, 4, 6]) {
    const entries = [3, 4, 5, 6, 7, 8].slice(0, n).map((id) => ({ kind: 'item', item: itemsById[id] }));
    const res = A.selectCompactPreviewEntries(entries, { getFolderEntries, getItem, isOwner: true });
    assert.deepStrictEqual(res.map((x) => x.item.id), [3, 4, 5, 6, 7, 8].slice(0, Math.min(n, 4)));
  }

  // Folder flattening in drawer display order (skips hidden child, stops at 4).
  const mixedFolder = {
    id: 12,
    entries: [{ kind: 'item', id: 4 }, { kind: 'item', id: 2 }, { kind: 'item', id: 5 }],
  };
  const flatRes = A.selectCompactPreviewEntries([
    { kind: 'item', item: itemsById[3] },
    { kind: 'folder', folder: mixedFolder },
    { kind: 'item', item: itemsById[6] },
    { kind: 'item', item: itemsById[7] },
  ], { getFolderEntries, getItem, isOwner: true });
  assert.deepStrictEqual(flatRes.map((x) => x.item.id), [3, 4, 5, 6]);

  // Non-Owner excludes remote root, folder-nested remote (without wasting a 4-item folder slot), and remote temp.
  const remoteFrontFolder = {
    id: 13,
    entries: [
      { kind: 'remote_item', id: 1 },
      { kind: 'remote_item', id: 2 },
      { kind: 'item', id: 3 },
      { kind: 'item', id: 4 },
      { kind: 'item', id: 5 },
      { kind: 'item', id: 6 },
    ],
  };
  const nonOwnerRes = A.selectCompactPreviewEntries([
    { kind: 'remote_item', item: remoteById[1] },
    { kind: 'folder', folder: remoteFrontFolder },
    { kind: 'temp', rt: { key: 'org:7:900', remote: true, orgId: 7, mid: 900, title: 'Rem Temp' } },
  ], { getFolderEntries, getItem, isOwner: false });
  assert.deepStrictEqual(nonOwnerRes.map((x) => x.kind + ':' + x.item.id), ['item:3', 'item:4', 'item:5', 'item:6']);

  // Owner retains remote items and remote temps in order.
  const ownerRemoteRes = A.selectCompactPreviewEntries([
    { kind: 'remote_item', item: remoteById[1] },
    { kind: 'item', item: itemsById[3] },
    { kind: 'temp', rt: { key: 'org:7:900', remote: true, orgId: 7, mid: 900, title: 'Rem Temp' } },
    { kind: 'temp', rt: { key: 'local:200', remote: false, mid: 200, title: 'Loc Temp' } },
  ], { getFolderEntries, getItem, isOwner: true });
  assert.deepStrictEqual(
    ownerRemoteRes.map((x) => (x.kind === 'temp' ? 'temp:' + x.rt.key : x.kind + ':' + x.item.id)),
    ['remote_item:1', 'item:3', 'temp:org:7:900', 'temp:local:200'],
  );

  // Deduplication across folder child, root item, and temp runtime (local + remote).
  const dupFolder = {
    id: 14,
    entries: [{ kind: 'remote_item', id: 1 }, { kind: 'item', id: 3 }],
  };
  const dedupRes = A.selectCompactPreviewEntries([
    { kind: 'folder', folder: dupFolder },
    { kind: 'remote_item', item: remoteById[1] },
    { kind: 'item', item: itemsById[3] },
    { kind: 'item', item: { id: 99, widget_message_id: 103 } },
    { kind: 'temp', rt: { key: 'local:103', remote: false, mid: 103, title: 'Dup Local' } },
    { kind: 'temp', rt: { key: 'org:7:501', remote: true, orgId: 7, mid: 501, title: 'Dup Remote' } },
    { kind: 'temp', rt: { key: 'local:300', remote: false, mid: 300, title: 'Fresh Temp' } },
  ], { getFolderEntries, getItem, isOwner: true });
  assert.deepStrictEqual(
    dedupRes.map((x) => (x.kind === 'temp' ? 'temp:' + x.rt.key : x.kind + ':' + x.item.id)),
    ['remote_item:1', 'item:3', 'temp:local:300'],
  );
});

check('Task #416: app.js bridges copyText, atrium.js guards Copy reference and exposes single-app Put in new folder', () => {
  const appSrc = fs.readFileSync(path.resolve(__dirname, '../lyra_server/static/app.js'), 'utf8');
  const createMatch = appSrc.match(/window\.LyraAtrium\.create\(\{([\s\S]*?)\}\)/);
  assert.ok(createMatch, 'LyraAtrium.create call present in app.js');
  assert.ok(/\bcopyText\b/.test(createMatch[1]), 'app.js passes copyText into LyraAtrium.create');

  const atriumSrc = fs.readFileSync(SRC, 'utf8');
  assert.ok(atriumSrc.includes('function copyWidgetRef(mid)'), 'copyWidgetRef helper defined');
  assert.ok(atriumSrc.includes("typeof host.copyText === 'function'"), 'prefers host.copyText');
  assert.ok(atriumSrc.includes('root.navigator.clipboard.writeText(ref)'), 'clipboard writeText fallback present');
  assert.ok(atriumSrc.includes("'Copied ' + ref"), 'success toast/announcement text');
  assert.ok(atriumSrc.includes("'Could not copy reference'"), 'failure toast/announcement text');

  const fnStart = atriumSrc.indexOf('function openEntryMenu(');
  const tempStart = atriumSrc.indexOf("if (entry.kind === 'temp') {", fnStart);
  const folderStart = atriumSrc.indexOf("if (entry.kind === 'folder') {", tempStart);
  const remoteStart = atriumSrc.indexOf("if (entry.kind === 'remote_item') {", folderStart);
  const itemStart = atriumSrc.indexOf('var it = entry.item;', remoteStart);
  const menuEnd = atriumSrc.indexOf('function openActionMenu(', itemStart);
  assert.ok(fnStart > 0 && tempStart > fnStart && folderStart > tempStart && remoteStart > folderStart && itemStart > remoteStart && menuEnd > itemStart);

  const tempBlock = atriumSrc.slice(tempStart, folderStart);
  assert.ok(tempBlock.includes("!entry.rt.remote && entry.rt.mid != null"), 'temp Copy reference guarded to non-remote items');
  assert.ok(tempBlock.indexOf("label: 'Go to original'") < tempBlock.indexOf("label: 'Copy reference'"), 'temp Copy reference follows Go to original');

  const remoteBlock = atriumSrc.slice(remoteStart, itemStart);
  assert.ok(!remoteBlock.includes("label: 'Copy reference'"), 'remote_item omits Copy reference');
  const remPut = remoteBlock.indexOf("label: 'Put in new folder'");
  const remPeers = remoteBlock.indexOf('if (rPeers.length)');
  const remWith = remoteBlock.indexOf("label: 'Create folder with\\u2026'");
  assert.ok(remPut > 0 && remPut < remPeers && remPeers < remWith, 'remote_item puts Put in new folder unconditionally before Create folder with…');

  const itemBlock = atriumSrc.slice(itemStart, menuEnd);
  const hiddenGuard = itemBlock.indexOf('if (!it.hidden) {');
  const copyIdx = itemBlock.indexOf("label: 'Copy reference'");
  const editGuard = itemBlock.indexOf('if (!it.hidden && (perms.canEditLabel || perms.canEditIcon))');
  assert.ok(hiddenGuard >= 0 && copyIdx > hiddenGuard && copyIdx < editGuard, 'item Copy reference strictly inside !it.hidden guard');
  assert.ok(itemBlock.indexOf("label: 'Go to original'") < copyIdx, 'item Copy reference follows Go to original');
  const itemPut = itemBlock.indexOf("label: 'Put in new folder'");
  const itemPeers = itemBlock.indexOf('if (peers.length)');
  const itemWith = itemBlock.indexOf("label: 'Create folder with\\u2026'");
  assert.ok(itemPut > 0 && itemPut < itemPeers && itemPeers < itemWith, 'item puts Put in new folder unconditionally before Create folder with…');

  assert.ok(atriumSrc.includes('function createFolderForSingleItem(kindOpt, itemOrId, anchor)'), 'single-app folder helper defined');
  const singleFn = atriumSrc.slice(
    atriumSrc.indexOf('function createFolderForSingleItem('),
    atriumSrc.indexOf('function openCreateFolderWithMenu('),
  );
  assert.ok(singleFn.includes("op: 'folder_create'"), 'single-app helper creates folder');
  assert.ok(singleFn.includes("op: 'move'"), 'single-app helper moves item into temp folder');
  assert.ok(singleFn.includes('openRenameDialog(fd.id,'), 'single-app helper opens rename dialog');
});

check('Task #419: canonical hotkey identity, legacy migration, dedupe & storage errors', () => {
  assert.strictEqual(A.HOTKEY_STORAGE_KEY, 'lyra.atrium.hotkeys.v1');
  const localItem = { kind: 'item', id: 10, item: { id: 10, widget_message_id: 501, hidden: false } };
  const hiddenItem = { kind: 'item', id: 11, item: { id: 11, widget_message_id: 502, hidden: true } };
  const remoteItem = { kind: 'remote_item', id: 20, item: { id: 20, saved_guest_org_id: 3, remote_conv_id: 9, remote_message_id: 77 } };
  const localTempMid = { kind: 'temp', id: 'local:501', rt: { key: 'local:501', mid: 501 } };
  const localTempKeyOnly = { kind: 'temp', id: 'local:612', rt: { key: 'local:612' } };
  const remoteTemp = { kind: 'temp', id: 'org:3:77', rt: { key: 'org:3:77', remote: true, orgId: 3, mid: 77 } };
  const remoteTempKeyOnly = { kind: 'temp', id: 'org:4:88', rt: { key: 'org:4:88', remote: true } };
  const folder = { kind: 'folder', id: 5, folder: { id: 5, name: 'Work' } };

  // Local pinned and local temp canonicalize to { kind: 'item', mid }.
  assert.deepStrictEqual(A.hotkeyTargetOfEntry(localItem), { kind: 'item', mid: 501 });
  assert.deepStrictEqual(A.hotkeyTargetOfEntry(localTempMid), { kind: 'item', mid: 501 });
  assert.deepStrictEqual(A.hotkeyTargetOfEntry(localTempKeyOnly), { kind: 'item', mid: 612 });
  assert.strictEqual(A.hotkeyTargetOfEntry(hiddenItem), null);

  // Remote pinned and remote temp canonicalize to { kind: 'remote_item', orgId, mid } (convId non-identifying).
  assert.deepStrictEqual(A.hotkeyTargetOfEntry(remoteItem), { kind: 'remote_item', orgId: 3, mid: 77 });
  assert.deepStrictEqual(A.hotkeyTargetOfEntry(remoteTemp), { kind: 'remote_item', orgId: 3, mid: 77 });
  assert.deepStrictEqual(A.hotkeyTargetOfEntry(remoteTempKeyOnly), { kind: 'remote_item', orgId: 4, mid: 88 });
  assert.strictEqual(A.hotkeyTargetOfEntry(folder), null);

  assert.strictEqual(A.hotkeyTargetSig(A.hotkeyTargetOfEntry(localItem)), 'item:501');
  assert.strictEqual(A.hotkeyTargetSig(A.hotkeyTargetOfEntry(localTempMid)), 'item:501');
  assert.strictEqual(A.hotkeyTargetSig(A.hotkeyTargetOfEntry(remoteItem)), 'remote_item:3:77');
  assert.strictEqual(A.hotkeyTargetSig(A.hotkeyTargetOfEntry(remoteTemp)), 'remote_item:3:77');

  // Bind temp -> rebind pinned version moves slot without duplicate.
  let m = {};
  const b1 = A.bindHotkeyInMap(m, '1', localTempMid);
  assert.strictEqual(b1.changed, true);
  assert.deepStrictEqual(b1.map['1'], { kind: 'item', mid: 501 });

  const b2 = A.bindHotkeyInMap(b1.map, '4', localItem);
  assert.strictEqual(b2.prevDigit, '1');
  assert.strictEqual(b2.map['1'], undefined);
  assert.deepStrictEqual(b2.map['4'], { kind: 'item', mid: 501 });

  // Overwriting slot 4 with remote temp replaces cleanly; unbinding pinned remoteItem clears it.
  const b3 = A.bindHotkeyInMap(b2.map, '4', remoteTemp);
  assert.deepStrictEqual(b3.overwritten, { kind: 'item', mid: 501 });
  assert.deepStrictEqual(b3.map['4'], { kind: 'remote_item', orgId: 3, mid: 77 });

  assert.strictEqual(A.bindHotkeyInMap(b3.map, '0', localItem).changed, false);
  assert.strictEqual(A.bindHotkeyInMap(b3.map, 'x', localItem).changed, false);

  const u1 = A.unbindHotkeyInMap(b3.map, remoteItem);
  assert.strictEqual(u1.prevDigit, '4');
  assert.strictEqual(u1.changed, true);
  assert.deepStrictEqual(u1.map, {});
  assert.strictEqual(A.unbindHotkeyInMap(u1.map, remoteItem).changed, false);

  // Legacy migration & deduplication in normalizeHotkeyMap.
  assert.deepStrictEqual(
    A.normalizeHotkeyMap({
      0: { kind: 'item', mid: 999 },
      1: { kind: 'temp', rtKey: 'local:501' },
      2: { kind: 'item', mid: 501 },
      3: { kind: 'temp', rtKey: 'org:3:77' },
      4: { kind: 'remote_item', orgId: 3, convId: 9, mid: 77 },
      5: { kind: 'temp', rtKey: 'invalid:key' },
    }),
    {
      1: { kind: 'item', mid: 501 },
      3: { kind: 'remote_item', orgId: 3, mid: 77 },
    },
  );

  // Storage resilience (throwing storage and malformed JSON).
  const badStore = {
    getItem() { throw new Error('denied'); },
    setItem() { throw new Error('quota'); },
    removeItem() { throw new Error('denied'); },
  };
  assert.deepStrictEqual(A.readHotkeysFromStorage(badStore), {});
  assert.strictEqual(A.writeHotkeysToStorage(b3.map, badStore), false);
  const corruptStore = { getItem() { return '{not-json'; } };
  assert.deepStrictEqual(A.readHotkeysFromStorage(corruptStore), {});

  // Valid storage round-trip + dedupe.
  const data = new Map();
  const memStore = {
    getItem: (k) => (data.has(k) ? data.get(k) : null),
    setItem: (k, v) => { data.set(k, v); },
    removeItem: (k) => { data.delete(k); },
  };
  assert.strictEqual(A.writeHotkeysToStorage({ 1: { kind: 'temp', rtKey: 'local:501' }, 2: { kind: 'item', mid: 501 }, 0: { kind: 'item', mid: 999 } }, memStore), true);
  assert.deepStrictEqual(A.readHotkeysFromStorage(memStore), { 1: { kind: 'item', mid: 501 } });
  assert.strictEqual(A.writeHotkeysToStorage({}, memStore), true);
  assert.strictEqual(data.has(A.HOTKEY_STORAGE_KEY), false);
});

console.log('test_atrium_frontend_unit.js: ' + passed + '/' + passed + ' passed');
