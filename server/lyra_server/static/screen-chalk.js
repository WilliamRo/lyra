// Chalk over the open page (Task #561): an agent's coral marks and the Owner's teal ones. The board draws all of it, from
// numbers and plain text. The layer is cut out around the bar, Stop, Send, forms and decision cards: no ink gets there.
'use strict';
window.LyraScreenChalk = function ({ scene, home, agent, face, changed }) {
  const COLORS = { agent: '#E05A2B', owner: '#0D9488' }, MOST = 40, WIDTH = 4.4, TAU = 2 * Math.PI;
  const layer = h('div', { id: 'screen-chalk', popover: 'manual', role: 'group', 'aria-label': 'Chalk' });
  const marks = new Map(), groups = new Map(), history = [], still = matchMedia('(prefers-reduced-motion: reduce)');
  // The Owner's pen (screen-pen.js) uses the layer as well: it can need it with no mark on it, and hears of each step.
  const pen = { on: () => false, active: () => false, undo: () => false, step() {}, gone() {} };
  const BTN = 22, GAP = 6;
  let loop = 0, calm = 0, cut = '', shown = '', followed = '', count = 0, tap = null;

  // ---- What a hand makes of a shape: lines in the window's pixels, the same each time for one mark ----
  const random = seed => () => {
    seed = seed + 0x6D2B79F5 | 0;
    let t = Math.imul(seed ^ seed >>> 15, 1 | seed);
    t = t + Math.imul(t ^ t >>> 7, 61 | t) ^ t;
    return ((t ^ t >>> 14) >>> 0) / 4294967296;
  };
  const far = (a, b) => Math.hypot(a[0] - b[0], a[1] - b[1]);
  const length = line => line.reduce((sum, p, i) => sum + (i ? far(p, line[i - 1]) : 0), 0);
  const within = (ref, [x, y]) => [ref.left + x * (ref.right - ref.left), ref.top + y * (ref.bottom - ref.top)];
  const curve = ([a, c, b], t) => [0, 1].map(k => (1 - t) ** 2 * a[k] + 2 * t * (1 - t) * c[k] + t * t * b[k]);
  // Points about every eight pixels, a little beside the line.
  function shake(line, r, by) {
    const out = [], a = r() * TAU, b = r() * TAU;
    let gone = 0;
    line.forEach((p, i) => {
      const q = line[i + 1];
      if (!q) return out.push(p);
      const d = far(p, q) || 1, steps = Math.max(1, Math.round(d / 8));
      for (let k = 0; k < steps; k++) {
        const s = gone + d * k / steps, off = by * (Math.sin(s / 31 + a) + .6 * Math.sin(s / 13 + b));
        out.push([p[0] + (q[0] - p[0]) * k / steps - (q[1] - p[1]) / d * off, p[1] + (q[1] - p[1]) * k / steps + (q[0] - p[0]) / d * off]);
      }
      gone += d;
    });
    return out;
  }
  const HALO = Math.ceil((WIDTH + 5) / 2) + 2, MIN = 14;
  function segHit(x0, y0, x1, y1, l, t, r, b) {
    let lo = 0, hi = 1;
    for (const [p, q] of [[x0 - x1, x0 - l], [x1 - x0, r - x0], [y0 - y1, y0 - t], [y1 - y0, b - y0]]) {
      if (!p) { if (q < 0) return false; }
      else { const u = q / p; if (p < 0) lo = Math.max(lo, u); else hi = Math.min(hi, u); if (lo > hi) return false; }
    }
    return true;
  }
  const hits = (line, z) => {
    const a = z.left - HALO, b = z.top - HALO, c = z.right + HALO, d = z.bottom + HALO;
    return line.some(([x, y], i) => (x >= a && x <= c && y >= b && y <= d) || (line[i + 1] && segHit(x, y, line[i + 1][0], line[i + 1][1], a, b, c, d)));
  };
  // Keeps circle/box strokes (wobble + outer halo) clear of scene.zones() cutouts so curves stay intact instead of flat-chopped.
  function fit(rect, build, boxKind) {
    const shut = scene.zones();
    let cur = rect, lines = build(cur);
    for (let step = 0; step < 8; step++) {
      const z = shut.find(z => hits(lines[0], z));
      if (!z) return { lines, closed: true };
      const [l, t, e, b] = cur, cx = (l + e) / 2, cy = (t + b) / 2, tries = [];
      const add = (nl, nt, ne, nb, shift = 0) => {
        if (ne - nl >= MIN && nb - nt >= MIN) tries.push({ to: [nl, nt, ne, nb], score: (ne - nl) * (nb - nt) - 400 * shift });
      };
      const [oL, oT, oR, oB] = boxKind ? [4.2 + HALO, 6.2 + HALO, 3.2 + HALO, 2.2 + HALO] : [HALO + .018 * MIN, HALO + .018 * MIN, HALO + .018 * MIN, HALO + .018 * MIN];
      const bUp = boxKind ? z.top - oB : (z.top - HALO + .018 * t) / 1.018;
      if (bUp - t >= MIN) add(l, t, e, bUp);
      else if (cy < z.top && z.top - oB - t >= 4) { const nb = z.top - oB; add(l, nb - MIN, e, nb, MIN - (nb - t)); }
      const tDn = boxKind ? z.bottom + oT : (z.bottom + HALO + .018 * b) / 1.018;
      if (b - tDn >= MIN) add(l, tDn, e, b);
      else if (cy > z.bottom && b - (z.bottom + oT) >= 4) { const nt = z.bottom + oT; add(l, nt, e, nt + MIN, MIN - (b - nt)); }
      const eLt = boxKind ? z.left - oR : (z.left - HALO + .018 * l) / 1.018;
      if (eLt - l >= MIN) add(l, t, eLt, b);
      else if (cx < z.left && z.left - oR - l >= 4) { const ne = z.left - oR; add(ne - MIN, t, ne, b, MIN - (ne - l)); }
      const lRt = boxKind ? z.right + oL : (z.right + HALO + .018 * e) / 1.018;
      if (e - lRt >= MIN) add(lRt, t, e, b);
      else if (cx > z.right && e - (z.right + oL) >= 4) { const nl = z.right + oL; add(nl, t, nl + MIN, b, MIN - (e - nl)); }
      const pick = tries.map(c => { const ls = build(c.to); return { ...c, lines: ls, bad: shut.filter(u => hits(ls[0], u)).length }; })
        .filter(c => !hits(c.lines[0], z))
        .sort((a, b) => a.bad - b.bad || b.score - a.score)[0];
      if (!pick) return { lines, closed: true, blocked: true };
      cur = pick.to;
      lines = pick.lines;
    }
    return { lines, closed: true, blocked: shut.some(z => hits(lines[0], z)) };
  }
  function shape({ spec, seed, live, bend, turned = 0 }, ref) {
    const r = random(seed), W = ref.right - ref.left, H = ref.bottom - ref.top, at = p => within(ref, p);
    if (spec.kind === 'freehand') {
      const line = spec.points.map(at), ends = far(line[0], line.at(-1));
      const closed = !live && line.length > 8 && ends < .3 * length(line);
      return { lines: [line], closed, wash: closed };
    }
    if (spec.kind === 'arrow') {
      const own = spec.points.map(at), path = own.map((p, i) => i && bend ? [p[0] + (ref.left + bend[i - 1][0] - p[0]) * turned, p[1] + (ref.top + bend[i - 1][1] - p[1]) * turned] : p);
      const line = Array.from({ length: 25 }, (_, i) => curve(path, i / 24)), b = path[2], back = line[20];
      const turn = Math.atan2(b[1] - back[1], b[0] - back[0]), size = Math.min(17, .4 * length(line), bend ? .7 * far(path[1], b) : 17);
      const wing = by => [b[0] - size * Math.cos(turn + by), b[1] - size * Math.sin(turn + by)];
      return { lines: [shake(line, r, .5), [wing(.5), b], [b, wing(-.56)]], own };
    }
    const box = spec.box || [0, 0, 1, 1], [x, y] = at(box), w = box[2] * W, h = box[3] * H, more = spec.box ? 2 : Math.min(9, .1 * Math.min(w, h));
    if (spec.kind === 'highlight') {
      const rows = Math.max(1, Math.round(h / 24)), step = h / rows;
      return { lines: Array.from({ length: rows }, (_, i) => shake([[x, y + step * (i + .5)], [x + w, y + step * (i + .5)]], r, .8)), width: 1.02 * step };
    }
    if (spec.kind === 'box') {
      return fit([x - more, y - more, x + w + more, y + h + more], ([l, t, e, b]) =>
        [shake([[l - 3, t + 1], [e + 2, t - 1], [e, b + 1], [l + 1, b], [l, t - 5]], random(seed), .7)], true);
    }
    const rx = Math.max(9, w / 2 + more), ry = Math.max(9, h / 2 + more);
    return fit([x + w / 2 - rx, y + h / 2 - ry, x + w / 2 + rx, y + h / 2 + ry], ([l, t, e, b]) => {
      const r = random(seed), start = -2.5 + .5 * r(), p = r() * TAU, q = r() * TAU, cx = (l + e) / 2, cy = (t + b) / 2, xr = (e - l) / 2, yr = (b - t) / 2;
      return [Array.from({ length: 81 }, (_, i) => {
        const a = i / 80 * 1.09 * TAU, k = 1.015 - .03 * i / 80 + .012 * Math.sin(2 * a + p) + .008 * Math.sin(3 * a + q);
        return [cx + xr * k * Math.cos(start + a), cy + yr * k * Math.sin(start + a)];
      })];
    }, false);
  }

  // ---- Grain: the board's paper takes chalk in some places and not in others ----
  const tiles = new Map();
  function paper(holes, dpr) {
    const key = holes + '/' + dpr;
    if (tiles.has(key)) return tiles.get(key);
    const size = 200, cell = Math.max(1, Math.round(.8 * dpr)), r = random(11), tile = sheet(size * cell, size * cell), c = tile.getContext('2d');
    const patch = Array.from({ length: 41 * 41 }, r), wide = (i, j) => patch[(i % 40) * 41 + j % 40];
    for (let i = 0; i < size; i++) for (let j = 0; j < size; j++) {
      const a = Math.floor(i / 5), b = Math.floor(j / 5), u = i / 5 - a, v = j / 5 - b;
      const low = (1 - u) * ((1 - v) * wide(a, b) + v * wide(a, b + 1)) + u * ((1 - v) * wide(a + 1, b) + v * wide(a + 1, b + 1));
      if (.58 * r() + .42 * low > holes) continue;
      c.globalAlpha = .65 + .35 * r();
      c.fillRect(i * cell, j * cell, cell, cell);
    }
    tiles.set(key, tile);
    return tile;
  }
  function sheet(w, h) {
    const cv = document.createElement('canvas');
    cv.width = Math.max(1, Math.round(w));
    cv.height = Math.max(1, Math.round(h));
    return cv;
  }
  function trace(line) {
    const path = new Path2D(), mid = (a, b) => [(a[0] + b[0]) / 2, (a[1] + b[1]) / 2];
    path.moveTo(...line[0]);
    for (let i = 1; i < line.length - 1; i++) path.quadraticCurveTo(...line[i], ...mid(line[i], line[i + 1]));
    path.lineTo(...line.at(-1));
    return path;
  }
  const sticks = new Map();
  function stick(color, holes, dpr) {
    const key = color + holes + '/' + dpr;
    if (!sticks.has(key)) {
      const gaps = paper(holes, dpr), tile = sheet(gaps.width, gaps.height), c = tile.getContext('2d');
      c.fillStyle = color;
      c.fillRect(0, 0, tile.width, tile.height);
      c.globalCompositeOperation = 'destination-out';
      c.drawImage(gaps, 0, 0);
      sticks.set(key, tile);
    }
    return sticks.get(key);
  }
  function ink(cv, scale, dx, dy, { lines, wash, width }, color) {
    const c = cv.getContext('2d'), path = new Path2D();
    for (const line of lines) path.addPath(trace(line));
    const coat = (wide, alpha, holes, fill) => {
      const paint = c.createPattern(stick(color, holes, scale), 'repeat');
      paint.setTransform(new DOMMatrix([1 / scale, 0, 0, 1 / scale, dx, dy]));
      c.globalAlpha = alpha;
      c.lineWidth = wide;
      c.strokeStyle = c.fillStyle = paint;
      fill ? c.fill(path) : c.stroke(path);
    };
    c.setTransform(1, 0, 0, 1, 0, 0);
    c.clearRect(0, 0, cv.width, cv.height);
    c.setTransform(scale, 0, 0, scale, -dx * scale, -dy * scale);
    c.lineCap = width ? 'butt' : 'round';
    c.lineJoin = 'round';
    if (width) return coat(width, .42, .46);
    if (wash) coat(0, .13, .4, true);
    coat(WIDTH + 5, .3, .6);
    coat(WIDTH, .96, .37);
  }

  // ---- Marks ----
  const pixels = () => Math.min(3, devicePixelRatio || 1);
  function reference(mark, here = scene.where()) {
    if (!here || mark.where !== here) return null;
    return mark.anchor ? scene.spot(mark.anchor)?.whole : { left: 0, top: 0, right: innerWidth, bottom: innerHeight };
  }
  function cross(mark) {
    return h('button', { type: 'button', class: 'sc-x', tabindex: '-1', 'aria-label': 'Remove this drawing', title: 'Remove', text: '×',
      onclick() {
        const arrowId = mark.arrow;
        removeGroup(mark.groupKey);
        if (arrowId && marks.has(arrowId)) remove(arrowId);
      } });
  }
  const bounds = points => points.reduce((b, [x, y]) => ({ left: Math.min(b.left, x), top: Math.min(b.top, y), right: Math.max(b.right, x), bottom: Math.max(b.bottom, y) }),
    { left: Infinity, top: Infinity, right: -Infinity, bottom: -Infinity });
  // Draws a mark for the size its place has now. It moves with its place without being drawn anew.
  function render(mark, ref) {
    const form = mark.form = shape(mark, ref), size = bounds(form.lines.flat()), pad = (form.width || WIDTH) / 2 + 8, scale = pixels();
    // A line that is being drawn gets its sheet in larger steps: a new one for each of its points would be slow.
    const even = mark.live ? 96 : 1, left = even * Math.floor((size.left - pad) / even), top = even * Math.floor((size.top - pad) / even);
    const w = even * Math.ceil((size.right + pad - left) / even), h = even * Math.ceil((size.bottom + pad - top) / even), cv = mark.canvas;
    Object.assign(mark, { left: left - ref.left, top: top - ref.top, w, h, width: ref.right - ref.left, height: ref.bottom - ref.top,
      size: [size.left - ref.left, size.top - ref.top, size.right - ref.left, size.bottom - ref.top], line: form.lines[0].map(([x, y]) => [x - ref.left, y - ref.top]) });
    if (cv.width !== Math.round(w * scale) || cv.height !== Math.round(h * scale)) {
      cv.width = Math.round(w * scale);
      cv.height = Math.round(h * scale);
      cv.style.width = w + 'px';
      cv.style.height = h + 'px';
    }
    if (form.blocked) cv.getContext('2d').clearRect(0, 0, cv.width, cv.height);
    else ink(cv, scale, left, top, form, COLORS[mark.by]);
    mark.box = { left, top, right: left + w, bottom: top + h };
    if (form.own) {                                          // as its agent wanted it, also while it is turned to its card
      const tip = form.own[2], back = curve(form.own, .85);
      mark.tip = [tip[0] - left, tip[1] - top];
      mark.turn = Math.atan2(tip[1] - back[1], tip[0] - back[0]);
    }
  }
  function redraw(mark) {
    const ref = reference(mark);
    if (!ref) return;
    render(mark, ref);
    mark.el.style.transform = `translate(${mark.box.left}px, ${mark.box.top}px)`;
  }
  // True while it is on the move. Then it fades, and comes back once its place has been still for a refresh.
  function place(mark, here) {
    const ref = reference(mark, here), was = mark.at;
    if (!ref) {
      const left = !mark.el.hidden;
      if (left) mark.el.hidden = true;                     // said again it would wake the page, which hears of each "hidden"
      mark.at = null;
      return left;
    }
    if (Math.abs(ref.right - ref.left - mark.width) > 1 || Math.abs(ref.bottom - ref.top - mark.height) > 1) {
      if (!mark.whole && scene.holds(mark.anchor)) { remove(mark.id); return false; }
      mark.note ? mark.left = null : render(mark, ref);
    }
    mark.at = [ref.left, ref.top, ref.right, ref.bottom];
    const moved = !was || mark.at.some((x, i) => Math.abs(x - was[i]) > .5);
    if (mark.note) pin(mark, ref);
    const x = ref.left + mark.left, y = ref.top + mark.top;
    mark.box = { left: x, top: y, right: x + mark.w, bottom: y + mark.h };
    mark.el.style.transform = `translate(${x}px, ${y}px)`;
    if (mark.el.hidden) mark.el.hidden = false;
    mark.el.classList.toggle('is-moving', !!was && moved);
    return moved;
  }

  // ---- A note is a card. Where an arrow of the same agent ends, the card begins, on the side where it covers least. ----
  const inside = (v, low, high) => Math.max(low, Math.min(v, high)), area = r => r ? (r.right - r.left) * (r.bottom - r.top) : 0;
  function pin(mark, ref) {
    if (mark.left == null) {
      const [x, y] = within(ref, mark.spec.at), { offsetWidth: w, offsetHeight: h } = mark.el, page = scene.stage(), shut = scene.zones();
      const others = [...marks.values()].filter(m => m !== mark && m.box && m.at), tipOf = m => [m.box.left + m.tip[0], m.box.top + m.tip[1]];
      const arrow = others.find(m => m.tip && m.by === mark.by && far(tipOf(m), [x, y]) < 40), [a, b] = arrow ? tipOf(arrow) : [x, y];
      const sides = arrow ? [[1, 0], [-1, 0], [0, 1], [0, -1]] : [[1, 1], [-1, 1], [1, -1], [-1, -1]], lines = others.filter(m => m !== arrow);
      const card = (left, top) => ({ left, top, right: left + w, bottom: top + h }), covers = at => lines.flatMap(m => scene.meet(m.box, at) || []);
      const across = x => inside(x, page.left + 6, page.right - w - 6), down = y => inside(y, page.top + 6, page.bottom - h - 6);
      const least = list => list.map(p => ({ ...p, cost: p.cost + covers(p.at).reduce((sum, r) => sum + area(r), 0) })).reduce((a, b) => b.cost < a.cost ? b : a);
      const places = [];
      // Where there is no room beside the marks, on a phone say, it slides down, up or aside until it is past them.
      for (const [i, [dx, dy, slides]] of [...sides, ...sides.map(s => [...s, true])].entries()) {
        const ahead = arrow ? dx * Math.cos(arrow.turn) + dy * Math.sin(arrow.turn) : 0, gap = !arrow ? 0 : ahead > .5 ? 5 : 34;     // room to turn
        let l = a + gap * dx + (dx - 1) / 2 * w, t = b + gap * dy + (dy - 1) / 2 * h, off = 0;
        while (slides && off < 300) {
          const [r] = covers(card(dy ? across(l) : l, t));
          if (!r) break;
          const by = dy > 0 ? r.bottom - t : dy ? t + h - r.top : dx > 0 ? r.right - l : l + w - r.left;
          dy ? t += dy * by : l += dx * by;
          off += by;
        }
        const at = card(across(l), down(t));
        places.push({ at, cost: 60 * (Math.abs(at.left - l) + Math.abs(at.top - t)) + 20 * off + (arrow ? 1500 * (1 - ahead) : 300 * (i % 4)) });
      }
      let { at: best } = least(places);
      // Over the message box, or where else the layer is cut out, it could not be read. Then it gets out of there the shortest
      // way, or lies beside what it is about: to the right, above it, below it or to the left.
      if (shut.some(z => scene.meet(z, best))) {
        const about = mark.anchor && !scene.holds(mark.anchor) ? ref : { left: x, top: y, right: x, bottom: y };        // on the page, a chat or a widget it is about that place in it
        const out = ({ at, cost, price }) => {
          for (let n = 0; n < 9; n++) {
            const z = shut.find(z => scene.meet(z, at));
            if (!z) return [{ at, cost: cost + .12 * area(scene.meet(about, at)) }];
            const ways = [[0, z.top - at.bottom - 6], [z.right - at.left + 6, 0], [z.left - at.right - 6, 0], [0, z.bottom - at.top + 6]];
            const [way] = ways.map(([dx, dy]) => ({ to: card(at.left + dx, at.top + dy), far: Math.abs(dx + dy) })).filter(({ to }) => to.left === across(to.left) && to.top === down(to.top)).sort((a, b) => a.far - b.far);
            if (!way) break;
            [at, cost] = [way.to, cost + price * way.far];
          }
          return [];
        };
        const beside = [[about.right + 12, y - h / 2, 900], [x - w / 2, about.top - h - 12, 1100], [x - w / 2, about.bottom + 12, 1100], [about.left - w - 12, y - h / 2, 1300]].map(([l, t, cost]) => {
          const at = card(across(l), down(t));
          return { at, price: 1, cost: cost + .25 * far([x, y], [inside(x, at.left, at.right), inside(y, at.top, at.bottom)]) };
        });
        best = least([...places.map(p => ({ ...p, price: 20 })), ...beside].flatMap(out).concat({ at: best, cost: Infinity })).at;
      }
      mark.arrow = arrow?.id;
      if (arrow) {
        arrow.heldBy = mark.id;
        arrow.el.classList.add('is-held');
        aim(arrow, best);
      }
      Object.assign(mark, { left: Math.round(best.left - ref.left), top: Math.round(best.top - ref.top), w, h, width: ref.right - ref.left, height: ref.bottom - ref.top });
    }
  }
  // A card that could not begin at the tip lies elsewhere. Then the arrow turns to it, straight into the side it comes to.
  function aim(arrow, { left, top, right, bottom }) {
    const ref = reference(arrow), [a, , b] = arrow.spec.points.map(p => within(ref, p)), [dx, dy] = [inside(b[0], left, right) - b[0], inside(b[1], top, bottom) - b[1]];
    const off = Math.hypot(dx, dy), there = off > 0 && off < 12 && dx * Math.cos(arrow.turn) + dy * Math.sin(arrow.turn) > .5 * off;
    const beside = Math.max(left - a[0], a[0] - right), over = Math.max(top - a[1], a[1] - bottom), was = arrow.bend;
    arrow.bend = null;
    if (!there && Math.max(beside, over) > 12) {
      const end = beside > over ? [a[0] < left ? left - 4 : right + 4, inside(b[1], top + 14, bottom - 14)] : [inside(b[0], left + 18, right - 18), a[1] < top ? top - 4 : bottom + 4];
      const by = beside > over ? [a[0] + .25 * (end[0] - a[0]), end[1]] : [end[0], a[1] + .25 * (end[1] - a[1])];
      arrow.bend = [by, end].map(([x, y]) => [x - ref.left, y - ref.top]);
    }
    if (arrow.bend || was) redraw(arrow);
  }

  // ---- Logical drawing groups: one quiet corner × per settled group, hidden until hover or tap ----
  const inRect = (r, x, y, pad = 0) => !!r && x >= r.left - pad && x <= r.right + pad && y >= r.top - pad && y <= r.bottom + pad;
  function nearGroup(g, x, y, pad = 12) {
    if (!g.box || !g.btnBox || !g.el || g.el.hidden) return false;
    if (inRect(g.box, x, y, pad) || inRect(g.btnBox, x, y, 8)) return true;
    const bx = inside(g.btnBox.left, g.box.left, g.box.right), by = inside(g.btnBox.top, g.box.top, g.box.bottom);
    const bridge = {
      left: Math.min(g.btnBox.left, bx) - 8, right: Math.max(g.btnBox.right, bx) + 8,
      top: Math.min(g.btnBox.top, by) - 8, bottom: Math.max(g.btnBox.bottom, by) + 8,
    };
    return inRect(bridge, x, y, 0);
  }
  function hideGroupX(g) {
    if (!g) return;
    clearTimeout(g.timer);
    g.timer = 0;
    g.shown = g.pinned = g.hoverBtn = false;
    g.el?.classList.remove('is-shown');
  }
  function showGroupX(g, pinned) {
    if (!g?.el || g.el.hidden || !g.box) return;
    clearTimeout(g.timer);
    g.timer = 0;
    g.shown = true;
    g.pinned = !!pinned;
    g.el.classList.add('is-shown');
    if (pinned) g.timer = setTimeout(() => hideGroupX(g), 6000);
  }
  function scheduleHide(g) {
    if (!g?.shown || g.pinned || g.hoverBtn || g.timer) return;
    g.timer = setTimeout(() => { g.timer = 0; if (!g.hoverBtn) hideGroupX(g); }, 180);
  }
  function ensureGroup(gid, by) {
    const key = by + ':' + gid;
    let g = groups.get(key);
    if (!g) {
      g = { key, id: gid, by, members: new Set(), settled: false, box: null, btnBox: null, shown: false, pinned: false, hoverBtn: false, timer: 0, el: null };
      groups.set(key, g);
    }
    return g;
  }
  function dropGroup(gkey) {
    const g = groups.get(gkey);
    if (!g) return;
    hideGroupX(g);
    g.el?.remove();
    groups.delete(gkey);
    const idx = history.indexOf(gkey);
    if (idx >= 0) history.splice(idx, 1);
  }
  function pushHistory(gkey) {
    const idx = history.indexOf(gkey);
    if (idx >= 0) history.splice(idx, 1);
    history.push(gkey);
  }
  function settleGroup(gid, by = 'owner') {
    const g = groups.get(by + ':' + gid);
    if (!g || !g.members.size) return;
    g.settled = true;
    pushHistory(g.key);
    placeGroups();
    stir();
  }
  function removeGroup(gkey) {
    const g = groups.get(gkey);
    if (!g) return false;
    const ids = [...g.members];
    const arrows = ids.map(id => marks.get(id)?.arrow).filter(Boolean);
    for (const id of ids) remove(id);
    for (const aid of arrows) if (marks.has(aid)) remove(aid);
    return true;
  }
  function placeGroups() {
    if (!groups.size) return;
    const page = scene.stage(), holes = scene.zones();
    const notes = [...marks.values()].filter(m => m.note && m.at && !m.el.hidden).map(m => m.box);
    const block = [...holes, ...notes];
    const rectOf = (x, y) => ({ left: x, top: y, right: x + BTN, bottom: y + BTN });
    const fits = r => r.left >= page.left + 4 && r.right <= page.right - 4 && r.top >= page.top + 4 && r.bottom <= page.bottom - 4;
    const free = r => fits(r) && !block.some(z => scene.meet(z, r));
    const clampX = x => inside(x, page.left + 4, Math.max(page.left + 4, page.right - BTN - 4));
    const clampY = y => inside(y, page.top + 4, Math.max(page.top + 4, page.bottom - BTN - 4));
    for (const g of [...groups.values()]) {
      const live = [...g.members].map(id => marks.get(id)).filter(Boolean);
      if (!live.length) { dropGroup(g.key); continue; }
      const drawing = live.some(m => m.live || m.drawing) || pen.active();
      const hasNote = live.some(m => m.note && m.at && !m.el.hidden);
      const allHeld = live.every(m => m.heldBy && marks.has(m.heldBy));
      const vis = live.filter(m => m.at && !m.el.hidden && !m.form?.blocked);
      if (!g.settled || drawing || hasNote || allHeld || !vis.length) {
        g.box = g.btnBox = null;
        if (g.el) {
          hideGroupX(g);
          if (hasNote || allHeld) { g.el.remove(); g.el = null; }
          else if (!g.el.hidden) g.el.hidden = true;
        }
        continue;
      }
      let left = Infinity, top = Infinity, right = -Infinity, bottom = -Infinity;
      for (const m of vis) {
        const r = m.note ? m.box : extent(m);
        if (!r) continue;
        const hw = m.note ? 0 : (m.form?.width || WIDTH) / 2;
        left = Math.min(left, r.left - hw);
        top = Math.min(top, r.top - hw);
        right = Math.max(right, r.right + hw);
        bottom = Math.max(bottom, r.bottom + hw);
      }
      if (!Number.isFinite(left)) {
        g.box = g.btnBox = null;
        if (g.el) { hideGroupX(g); if (!g.el.hidden) g.el.hidden = true; }
        continue;
      }
      g.box = { left, top, right, bottom };
      const outer = [
        [right + GAP, clampY(top - 4)],
        [clampX(right - BTN + 4), top - BTN - GAP],
        [left - BTN - GAP, clampY(top - 4)],
        [right + GAP, clampY(bottom - BTN + 4)],
        [clampX(right - BTN + 4), bottom + GAP],
        [clampX(left - 4), top - BTN - GAP],
        [left - BTN - GAP, clampY(bottom - BTN + 4)],
        [clampX(left - 4), bottom + GAP],
      ].map(([x, y]) => rectOf(x, y));
      const inner = [
        [clampX(right - BTN - 6), clampY(top + 6)],
        [clampX(left + 6), clampY(top + 6)],
        [clampX(right - BTN - 6), clampY(bottom - BTN - 6)],
        [clampX(left + 6), clampY(bottom - BTN - 6)],
      ].map(([x, y]) => rectOf(x, y));
      const best = outer.find(r => free(r) && !scene.meet(r, g.box))
        || outer.find(r => fits(r) && !scene.meet(r, g.box) && !holes.some(z => scene.meet(z, r)))
        || inner.find(free)
        || rectOf(clampX(right + GAP), clampY(top - 4));
      if (!g.el) {
        g.el = h('button', {
          type: 'button', class: 'sc-x sc-group-x', tabindex: '-1',
          'data-group': g.id, 'data-by': g.by,
          'aria-label': 'Remove this drawing', title: 'Remove drawing', text: '×',
          onclick(e) { e.stopPropagation(); removeGroup(g.key); },
        });
        g.el.addEventListener('pointerenter', () => { g.hoverBtn = true; clearTimeout(g.timer); g.timer = 0; });
        g.el.addEventListener('pointerleave', e => {
          g.hoverBtn = false;
          if (e.pointerType !== 'touch' && !g.pinned && !nearGroup(g, e.clientX, e.clientY)) scheduleHide(g);
        });
        layer.append(g.el);
      }
      const x = Math.round(best.left), y = Math.round(best.top);
      g.btnBox = { left: x, top: y, right: x + BTN, bottom: y + BTN };
      g.el.style.transform = `translate(${x}px, ${y}px)`;
      if (g.el.hidden) g.el.hidden = false;
      g.el.classList.toggle('is-moving', vis.some(m => m.el.classList.contains('is-moving')));
    }
  }
  function hoverAt(x, y) {
    if (!groups.size || pen.active()) return;
    let hit = null, bestArea = Infinity;
    for (const g of groups.values()) {
      if (!g.el || g.el.hidden || !g.box) continue;
      if (g.shown && inRect(g.btnBox, x, y, 6)) { hit = g; break; }
      if (g.shown ? nearGroup(g, x, y) : inRect(g.box, x, y, 10)) {
        const a = area(g.box);
        if (a < bestArea) { bestArea = a; hit = g; }
      }
    }
    for (const g of groups.values()) {
      if (g.hoverBtn && !inRect(g.btnBox, x, y, 4)) g.hoverBtn = false;
      if (g === hit || g.hoverBtn) showGroupX(g, false);
      else if (g.shown && !g.pinned) scheduleHide(g);
    }
  }
  function tapAt(x, y) {
    if (!groups.size || pen.active()) return;
    let hit = null, bestArea = Infinity;
    for (const g of groups.values()) {
      if (!g.el || g.el.hidden || !g.box) continue;
      if (inRect(g.box, x, y, 16)) {
        const a = area(g.box);
        if (a < bestArea) { bestArea = a; hit = g; }
      }
    }
    for (const g of groups.values()) {
      if (g === hit) showGroupX(g, true);
      else if (g.shown) hideGroupX(g);
    }
  }
  function leaveAll() {
    for (const g of groups.values()) if (g.shown && !g.pinned) scheduleHide(g);
  }
  function pointer(kind, info) {
    if (kind === 'hover' && info) hoverAt(info.x, info.y);
    else if (kind === 'tap' && info) tapAt(info.x, info.y);
    else if (kind === 'leave') leaveAll();
  }
  function undoGroup() {
    const here = scene.where();
    for (let i = history.length - 1; i >= 0; i--) {
      const g = groups.get(history[i]);
      if (!g || !g.settled || !g.members.size) { history.splice(i, 1); continue; }
      const visible = [...g.members].some(id => { const m = marks.get(id); return m && m.where === here && !m.el.hidden && !m.form?.blocked; });
      if (visible) return removeGroup(g.key);
    }
    return false;
  }
  function undo() {
    if (pen.active()) return pen.undo();
    return undoGroup();
  }

  // ---- The layer: over everything, and cut out where ink must not be ----
  function raise(again) {
    const base = home();
    if (layer.parentNode !== base || !layer.matches(':popover-open') || again) {
      if (layer.matches(':popover-open')) layer.hidePopover();
      if (layer.parentNode !== base) base.append(layer);
      layer.showPopover();
    }
  }
  // Rectangles that do not overlap, row by row: what is left of the page without its zones.
  function fence() {
    const page = scene.stage(), holes = scene.zones();
    const rows = [...new Set([page.top, page.bottom, ...holes.flatMap(z => [z.top, z.bottom])])].filter(y => y >= page.top && y <= page.bottom).sort((a, b) => a - b);
    let path = '';
    for (let i = 0; i + 1 < rows.length; i++) {
      let x = page.left;
      const inside = holes.filter(z => z.top < rows[i + 1] && z.bottom > rows[i]).sort((a, b) => a.left - b.left);
      for (const z of [...inside, { left: page.right, right: page.right }]) {
        if (z.left > x) path += `M${x} ${rows[i]}H${Math.min(z.left, page.right)}V${rows[i + 1]}H${x}Z`;
        x = Math.max(x, z.right);
      }
    }
    if (cut !== path) layer.style.clipPath = (cut = path) ? `path("${path}")` : 'inset(50%)';
  }
  function step() {
    loop = 0;
    if (!marks.size && !pen.on()) return;
    raise();
    fence();
    const here = scene.where();
    let busy = false;
    if (shown !== here) { shown = here; told(); }           // a widget that is open again says anew where its views are
    for (const mark of [...marks.values()]) {
      if (!mark.anchor && mark.where !== here) remove(mark.id);
      else busy = place(mark, here) || busy;
    }
    placeGroups();
    pen.step();
    calm = busy ? 0 : calm + 1;
    if (calm < 4) loop = requestAnimationFrame(step);
  }
  function stir() {
    calm = 0;
    if (marks.size || pen.on()) loop ||= requestAnimationFrame(step);
  }
  const wait = () => new Promise(done => { const t = setTimeout(done, 80); requestAnimationFrame(() => { clearTimeout(t); done(); }); });

  function told() {
    // Views of a widget say themselves when they move. Free marks lie on whatever is open.
    const here = scene.where(), ids = [...new Set([...marks.values()].filter(m => m.where === here).map(m => m.anchor || 'free'))].sort();
    if (ids.includes('free')) for (const [id, v] of scene.views) if (v.box && !ids.includes(id)) { ids.push(id); break; }
    if (followed !== here + ids) {
      followed = here + ids;
      scene.follow(ids, ({ id, gone, slid, inside }) => {
        if (slid) return clear(m => m.at && !m.whole && (!m.anchor || m.anchor === id || inside.includes(m.anchor)) && scene.meet(m.box, slid));
        if (!gone) return moved();
        followed = '';
        clear(m => m.anchor === id || (m.where === 'widget/' + id.slice(2) && /^[vSf]/.test(m.anchor || 'v')));
      }).then(stir);
    }
    if (count !== marks.size) changed(count = marks.size);
  }
  // Without a place of its own a mark means what lay under it. Once that has moved it means nothing. So does one somewhere
  // on a place that has scrolled inside itself, the messages of a chat say.
  function moved(scroller) {
    clear(m => scroller ? (!m.anchor || (!m.whole && !!scene.find(m.anchor)?.contains(scroller))) && scene.meet(m.box, scene.rect(scroller)) : !m.anchor);
    stir();
  }
  function remove(id) {
    const mark = marks.get(id);
    if (!mark) return false;
    marks.delete(id);
    mark.el.remove();
    const g = groups.get(mark.groupKey);
    if (g) {
      g.members.delete(id);
      if (!g.members.size) dropGroup(g.key);
    }
    const arrow = marks.get(mark.arrow);
    if (arrow) {
      if (arrow.heldBy === mark.id) arrow.heldBy = null;
      arrow.el.classList.remove('is-held');
      if (arrow.bend) {                                       // without its card it is as it was drawn
        arrow.bend = arrow.turned = undefined;
        redraw(arrow);
      }
    }
    placeGroups();
    told();
    pen.gone(mark);
    if (!marks.size && !pen.on()) hide();
    return true;
  }
  function clear(which = () => true) {
    for (const mark of [...marks.values()]) if (which(mark)) remove(mark.id);
  }
  function hide() {
    cancelAnimationFrame(loop);
    loop = 0;
    for (const g of groups.values()) hideGroupX(g);
    if (layer.matches(':popover-open')) layer.hidePopover();
    layer.remove();
  }

  // Follows the line with a wide brush, and what it uncovers is the finished mark.
  async function reveal(mark, current) {
    if (mark.form.blocked) return true;
    const cv = mark.canvas, whole = sheet(cv.width, cv.height), c = cv.getContext('2d'), scale = pixels(), { lines, width } = mark.form;
    whole.getContext('2d').drawImage(cv, 0, 0);
    mark.el.classList.add('is-drawn');                      // its × comes when the line is there
    const long = lines.reduce((sum, line) => sum + length(line), 0), time = Math.min(620, 220 + .7 * long), from = performance.now();
    for (;;) {
      const t = still.matches ? 1 : Math.min(1, (performance.now() - from) / time), done = long * (t < .5 ? 2 * t * t : 1 - 2 * (1 - t) ** 2);
      c.setTransform(1, 0, 0, 1, 0, 0);
      c.globalAlpha = 1;
      c.globalCompositeOperation = 'copy';
      if (t < 1) {
        c.setTransform(scale, 0, 0, scale, -(mark.box0.left) * scale, -(mark.box0.top) * scale);
        c.globalCompositeOperation = 'source-over';
        c.clearRect(mark.box0.left, mark.box0.top, mark.w, mark.h);
        c.lineCap = 'round';
        c.lineWidth = (width || WIDTH) + 9;
        let left = done;
        for (const line of lines) {
          if (left <= 0) break;
          c.beginPath();
          c.moveTo(...line[0]);
          for (let i = 1; i < line.length && left > 0; i++) { c.lineTo(...line[i]); left -= far(line[i], line[i - 1]); }
          c.stroke();
        }
        c.setTransform(1, 0, 0, 1, 0, 0);
        c.globalCompositeOperation = 'source-in';
      }
      c.drawImage(whole, 0, 0);
      if (t === 1) break;
      await wait();
      if (!current() || !marks.has(mark.id)) return false;
    }
    c.globalCompositeOperation = 'source-over';
    mark.el.classList.remove('is-drawn');
    return true;
  }

  function add(id, spec, by, anchor, groupId) {
    const old = [...marks.values()].filter(m => m.by === by);
    if (old.length >= MOST) remove(old[0].id);
    const gid = groupId || id, g = ensureGroup(gid, by);
    const seed = [...id].reduce((n, x) => Math.imul(n ^ x.charCodeAt(0), 16777619), 2166136261);
    const mark = { id, spec, by, anchor, groupId: gid, groupKey: g.key, seed, where: scene.where() };
    mark.canvas = h('canvas', { 'aria-hidden': 'true' });
    mark.el = h('div', { class: 'sc-mark', 'data-mark': id, 'data-by': by, 'data-group': gid }, mark.canvas);
    g.members.add(id);
    marks.set(id, mark);
    return mark;
  }
  // The agent sees the part of a place that can be seen, and draws on that. The mark belongs to all of it.
  function onto(spec, { whole, part }) {
    const W = whole.right - whole.left, H = whole.bottom - whole.top, w = part.right - part.left, h = part.bottom - part.top;
    const point = ([x, y]) => [(part.left - whole.left + x * w) / W, (part.top - whole.top + y * h) / H];
    const out = { ...spec };
    if (spec.points) out.points = spec.points.map(point);
    else if (spec.at) out.at = point(spec.at);
    else { const [x, y, bw, bh] = spec.box || [0, 0, 1, 1]; out.box = [...point([x, y]), bw * w / W, bh * h / H]; }
    if (!spec.box && !spec.points && !spec.at && w === W && h === H) delete out.box;
    return out;
  }
  // One mark of the agent's. The reason it could not be made, or nothing.
  async function draw({ mark: { anchor, group, ...spec }, mark_id, group_id }, current) {
    const spot = anchor ? scene.spot(anchor) : null;
    if (anchor && !spot) return 'view_not_found';
    const gid = group_id || group || mark_id;
    const mark = add(mark_id, spot ? onto(spec, spot) : spec, 'agent', anchor, gid);
    mark.whole = !spec.box && !spec.points && !spec.at;
    mark.drawing = true;
    raise();
    fence();
    const ref = reference(mark);
    if (!ref) { remove(mark_id); return 'view_not_found'; }
    if (spec.kind === 'callout') {
      const a = agent();
      mark.note = true;
      mark.cross = cross(mark);
      mark.el.className = 'sc-note';
      mark.el.replaceChildren(h('header', {}, face(a, 'xs'), h('b', { text: a.display_name || a.handle || 'Agent' }), mark.cross), h('p', { text: spec.text }));
    } else {
      render(mark, ref);
      mark.box0 = { ...mark.box };
    }
    layer.append(mark.el);
    place(mark);
    placeGroups();
    told();
    stir();
    if (mark.note ? await arrive(mark, current) : await reveal(mark, current)) {
      mark.drawing = false;
      settleGroup(gid, 'agent');
      return '';
    }
    remove(mark_id);
    return current() ? 'target_changed' : 'interrupted';             // the page has moved under it, or the Owner took over
  }
  async function arrive(mark, current) {
    const arrow = marks.get(mark.arrow), from = performance.now();
    mark.el.classList.add('is-new');
    void mark.el.offsetWidth;                               // that is where it starts from
    mark.el.classList.remove('is-new');
    for (let t = 0; t < 1;) {
      if (!still.matches) await wait();
      if (!current() || !marks.has(mark.id)) return false;
      t = still.matches ? 1 : Math.min(1, (performance.now() - from) / 180);
      if (arrow) arrow.turned = t * (2 - t);
      if (arrow?.bend) redraw(arrow);
    }
    return true;
  }

  // ---- The Owner's lines ----
  function pencil(id, groupId) {
    const mark = add(id, { kind: 'freehand', points: [] }, 'owner', undefined, groupId);
    mark.live = true;
    raise();
    fence();
    layer.append(mark.el);
    return mark;
  }
  function extend(mark, points) {
    if (points.length < 2) return;
    const ref = { left: 0, top: 0, right: innerWidth, bottom: innerHeight };
    mark.spec.points = points.map(([x, y]) => [x / innerWidth, y / innerHeight]);
    render(mark, ref);
    place(mark, mark.where);
  }
  // Lifted: from now on it belongs to what it lies on, if that is something.
  function settle(mark, anchor) {
    const whole = anchor && scene.spot(anchor)?.whole, [w, h] = whole ? [whole.right - whole.left, whole.bottom - whole.top] : [];
    if (whole) {
      mark.spec.points = mark.spec.points.map(([x, y]) => [(x * innerWidth - whole.left) / w, (y * innerHeight - whole.top) / h]);
      mark.anchor = anchor;
    }
    mark.live = false;
    const ref = reference(mark);
    if (!ref) return remove(mark.id);
    render(mark, ref);
    place(mark);
    placeGroups();
    told();
    stir();
  }
  // Where the line of a mark is now, without the paper around it. Nothing while its place cannot be seen.
  const extent = ({ at, size, form }) => at && { left: at[0] + size[0], top: at[1] + size[1], right: at[0] + size[2], bottom: at[1] + size[3], closed: form.closed };

  document.addEventListener('pointermove', e => {
    if (!groups.size || pen.active() || e.pointerType === 'touch') return;
    hoverAt(e.clientX, e.clientY);
  }, { passive: true });
  document.addEventListener('pointerdown', e => {
    if (!groups.size || pen.active() || e.target.closest?.('.sc-group-x')) return;
    if (e.pointerType === 'touch') tap = { id: e.pointerId, x: e.clientX, y: e.clientY };
  }, { passive: true });
  document.addEventListener('pointerup', e => {
    if (!tap || e.pointerId !== tap.id) return;
    const d = Math.hypot(e.clientX - tap.x, e.clientY - tap.y);
    tap = null;
    if (d > 12 || !groups.size || pen.active()) return;
    if (e.target.closest?.('.sc-group-x, .sc-note, .sc-chip, .screen-capsule')) return;
    tapAt(e.clientX, e.clientY);
  }, { passive: true });
  document.addEventListener('pointercancel', e => { if (tap && e.pointerId === tap.id) tap = null; }, { passive: true });
  document.addEventListener('mouseleave', leaveAll);
  addEventListener('blur', leaveAll);
  window.addEventListener('keydown', e => {
    if (!(e.metaKey || e.ctrlKey) || e.shiftKey || e.altKey || e.isComposing) return;
    if (e.key.toLowerCase() !== 'z' && e.code !== 'KeyZ') return;
    if (!marks.size && !pen.on()) return;
    const el = document.activeElement;
    if (!pen.active() && el && el !== document.body && el !== document.documentElement) {
      const isText = el.isContentEditable || ((el.tagName === 'INPUT' || el.tagName === 'TEXTAREA') && !el.readOnly && !el.disabled);
      if (isText && !(el.id === 'compose-body' && !el.value)) return;
    }
    if (undo()) {
      e.preventDefault();
      e.stopImmediatePropagation();
    }
  }, true);

  for (const name of ['scroll', 'load', 'transitionend', 'toggle']) document.addEventListener(name, e => {
    if (!marks.size && !pen.on() || layer.contains(e.target)) return;
    if (name === 'scroll') return moved(e.target === document ? null : e.target);
    if (name === 'toggle' && e.newState === 'open' && !e.target.matches('.screen-capsule')) raise(true);
    stir();
  }, true);
  for (const name of ['resize', 'lyra:kb']) addEventListener(name, () => moved());
  for (const name of ['resize', 'scroll']) window.visualViewport?.addEventListener(name, () => moved());

  return { draw, stir, moved, remove, clear, marks, groups, layer, raise, hide, pen, pencil, extend, settle, extent,
    settleGroup, removeGroup, undoGroup, undo, pointer };
};
