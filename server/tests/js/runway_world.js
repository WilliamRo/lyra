// For test_task514_runway.py: a pretend browser for atrium-runway.js. Its clock moves only when told to, its screen has any
// speed, and its dice always fall the same way, so hours pass in a moment and every run is the same.
globalThis.world = (o = {}) => {
  let t = 1000, id = 0, seed = o.seed || 7;
  const frames = new Map(), timers = new Map(), w = { o, draws: 0, frames: 0 };
  const node = (tag) => {
    const n = { tag, attrs: {}, style: {}, kids: [],
      setAttribute(k, v) { if (k === 'd') w.draws += 1; n.attrs[k] = String(v); }, removeAttribute(k) { delete n.attrs[k]; },
      appendChild(c) { c.in = n; n.kids.push(c); }, insertBefore(c, at) { c.in = n; n.kids.splice(n.kids.indexOf(at), 0, c); }, replaceChildren(...c) { n.kids = c; },
      remove() { n.gone = true; if (n.in) n.in.kids = n.in.kids.filter((k) => k !== n); } };
    return n;
  };
  w.random = () => (seed = seed * 16807 % 2147483647) / 2147483647;
  w.now = () => t;
  w.pending = () => [frames.size, timers.size];
  // Frames come at the pace of the screen, timers when they are due. Without frames it jumps from timer to timer.
  w.run = (ms, each) => {
    const end = t + ms, gap = 1000 / (o.hz || 60);
    while (t < end) {
      const due = Math.min(...[...timers.values()].map((x) => x.at)), frame = frames.size ? (Math.floor(t / gap + 1e-6) + 1) * gap : Infinity;
      t = Math.min(end, due, frame);
      for (const [i, x] of [...timers]) if (x.at <= t && timers.delete(i)) x.fn();
      if (t === frame) { const now = [...frames.values()]; frames.clear(); for (const fn of now) { w.frames += 1; fn(t); } }
      if (each) each(t);
    }
  };
  w.fig = LyraRunway.create({
    document: { createElement: node, createElementNS: (_ns, tag) => node(tag) }, now: () => t,
    frame: (fn) => { frames.set(++id, fn); return id; }, unframe: (i) => { frames.delete(i); },
    later: (fn, ms) => { if (!(ms > 0 && ms <= 600000)) throw Error('an odd wait: ' + ms); timers.set(++id, { fn, at: t + ms }); return id; }, unlater: (i) => { timers.delete(i); },
    random: w.random, hour: () => (o.hour === undefined ? Math.floor(t / 3600000) % 24 : o.hour), calm: () => !!o.calm, typing: () => !!o.typing, told: () => { if (o.told && w.fig) o.told(w.fig.state().text); }, pace: o.pace,
  });
  const svg = w.fig.btn.kids[0];
  w.x = () => +/translateX\((-?[\d.]+)px\)/.exec(w.fig.btn.style.transform)[1] + parseFloat(w.fig.box.style.left);
  w.side = () => +(/scaleX\((-?[\d.]+)\)/.exec(svg.style.transform || '') || [0, 1])[1];
  w.is = () => w.fig.btn.attrs['data-is'];
  w.drawn = () => svg.kids.map((k) => k.attrs.d).join('');
  // The props on the screen as { x, y (px in the header and from the ground up, of the lower left corner), left (mirrored), turned, shade, back, d }.
  w.out = () => w.fig.box.kids.filter((n) => n.attrs.class).map((n) => {
    const m = /^translate\((-?[\d.]+)px, (-?[\d.]+)px\)( scaleX\(-1\))?(?: rotate\((-?[\d.]+)deg\))?$/.exec(n.style.transform);
    return { x: +m[1] + parseFloat(w.fig.box.style.left), y: 0 - m[2], left: !!m[3], turned: +(m[4] || 0), shade: +n.style.opacity, back: w.fig.box.kids.indexOf(n) < w.fig.box.kids.indexOf(w.fig.btn), d: n.kids.map((k) => k.attrs.d).join(' ') };
  });
  w.points = (k) => [...svg.kids[k].attrs.d.matchAll(/Q(-?[\d.]+) (-?[\d.]+) /g)].map((m) => [+m[1], +m[2]]);      // of one shape, as drawn
  return w;
};

// A block on two feet, 40 px wide on a grid of 4. A round of its walk has eight poses, takes 1 s and goes 16 px; each foot
// stands for half of it.
globalThis.block = (more = {}) => {
  const foot = (at, up) => [at - 6, 100 - up, at + 6, 100 - up, at + 6, 112 - up, at - 6, 112 - up];
  const pose = (a, b, ua = 0, ub = 0, dy = 0) => [foot(a, ua), foot(b, ub), [30, 20 + dy, 130, 20 + dy, 130, 96, 30, 96], [104, 30 + dy, 120, 30 + dy, 112, 46 + dy]];
  const poses = { rest: pose(60, 100, 0, 0, 20), stand: pose(60, 100), turn: [foot(60, 0), foot(100, 0), [30, 20, 130, 20, 130, 96, 30, 96], [72, 30, 88, 30, 80, 46]],
    low: pose(60, 100, 0, 0, 40), lower: pose(60, 100, 0, 0, 44), up: pose(60, 100, 0, 0, 4) };
  const way = (i) => { const k = i % 8; return k <= 4 ? [16 - 8 * k, 0] : [8 * k - 48, 10]; };      // on the ground it goes back, in the air forward
  for (let i = 0; i < 8; i++) { const [a, ua] = way(i), [b, ub] = way(i + 4); poses['step' + i] = pose(80 + a, 80 + b, ua, ub); }
  return Object.assign({ size: [40, 28], grid: 4, shapes: [{ fill: 'ink2' }, { fill: 'ink' }, { fill: 'ink', edge: true }, { fill: 'mark' }], poses,
    clips: { walk: { poses: [0, 1, 2, 3, 4, 5, 6, 7].map((i) => 'step' + i), ms: 1000, step: 64 }, sleep: { poses: ['low', 'lower'], ms: 4000 }, nod: { poses: ['up', 'rest'], ms: 300 },
      notice: { poses: ['up', 'rest'], ms: 160, hold: [900, 0] }, look: { poses: ['up'], ms: 380 }, stir: { poses: ['lower', 'low'], ms: 200 } }, idle: ['nod'] }, more);
};
// One in its room, at noon if nothing else is said.
globalThis.placed = (o, more, left = 300, width = 600) => { const w = world(Object.assign({ hour: 12 }, o)); w.fig.show(block(more), 'Block'); w.fig.place(left, width, width >= 120); return w; };

// The same block with things around it: a ball of 4 px, a crate it stands behind, a sum that is written, and some scenes.
globalThis.busy = (more = {}, scenes) => block(Object.assign({
  props: {
    ball: { size: [4, 4], shapes: [{ fill: 'mark' }], poses: { rest: [[0, 0, 16, 0, 16, 16, 0, 16]], flat: [[0, 8, 16, 8, 16, 16, 0, 16]] }, loop: { poses: ['rest', 'flat'], ms: 200 } },
    crate: { size: [12, 6], shapes: [{ fill: 'ink2' }, { fill: 'mark', open: true, width: 2 }], poses: { rest: [[0, 0, 48, 0, 40, 24, 8, 24], [8, 4, 40, 4]], empty: [[0, 0, 48, 0, 40, 24, 8, 24], [8, 20, 40, 20]] }, back: true },
    sum: { size: [40, 12], fill: 'ink2', width: 3, strokes: [[0, 40, 40, 0], [60, 20, 100, 20], [160, 0, 160, 40]], ms: 3000, back: true } },
  scenes: scenes || {
    ball: { text: 'With the ball', room: [0, 60], steps: [{ play: 'nod', times: 2, props: { ball: [[44, 0], [84, 0, 800]] } }, { go: 20 }, { play: 'nod', props: { ball: null } }] },
    crate: { text: 'A crate', room: [0, 20], hours: [11, 14], steps: [{ play: 'nod', props: { crate: [[42, 0]] } }, { wait: 600 }, { play: 'nod', props: { crate: 'empty' } }] },
    sum: { often: 1, room: [40, 50], steps: [{ play: 'nod', times: 5, go: 40, props: { sum: [[0, 28]] } }, { turn: true }, { wait: 500 }] } },
}, more));
// The place of a prop as its scene says it: from the left side of the figure at x, which is 40 px wide and looks to this side.
globalThis.place = (p, x, side, wide = 4) => (side > 0 ? p.x - x : x + 40 - wide - p.x);
// How a scene went: rows of [ms since it began, ...what look says], and what is left of it a while later.
globalThis.played = (w, name, look, ms = 60000, every = 1) => {
  const rows = []; let from = 0, n = 0, text = null;
  w.fig.act({ scene: name });
  w.run(ms, (t) => { const s = w.fig.state(); if (!from && (s.text || w.out().length)) { from = t; text = s.text; } if (from && n++ % every === 0) rows.push([t - from].concat(look(t))); });
  return { rows, text, left: w.out().length };
};
