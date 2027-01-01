// A picture of what is on the page: of what the Owner has circled (Task #561), or of the whole window for an agent's look
// (Task #565). It is painted anew from what the browser has laid out, out of the given elements alone: no screen is captured,
// and what else lies there cannot get in. What someone typed into a field stays out as well. The same function paints inside
// a widget's frame, which gets it as text, so it uses nothing from outside.
// Everything is measured in one go, so nothing can move meanwhile. Out of that comes a list of steps, which is painted last.
'use strict';
window.LyraScreenPaint = async function ({ roots, crop, width, height, base, skip, unsaid, loops = [], frame, cover, fields, dry }) {
  // While they are written on, the canvases hang in the page, unseen: only there do letters get as thin as the page has them.
  const shelf = document.createElement('div'), blank = () => shelf.appendChild(document.createElement('canvas'));
  shelf.style.display = 'none';
  const canvas = blank(), ruler = document.createElement('canvas').getContext('2d', { willReadFrequently: true });
  const scale = width / (crop.right - crop.left), styles = new Map(), waits = [], heard = [], RIGHT = Math.PI / 180;
  let c = canvas.getContext('2d'), letters = 0, left = 20000, spread = null;

  const style = el => styles.get(el) || styles.set(el, getComputedStyle(el)).get(el);
  const meet = (a, b) => {
    const r = a && b && { left: Math.max(a.left, b.left), top: Math.max(a.top, b.top), right: Math.min(a.right, b.right), bottom: Math.min(a.bottom, b.bottom) };
    return r && r.right > r.left && r.bottom > r.top ? r : null;
  };
  const join = (a, b) => !a ? b : !b ? a : { left: Math.min(a.left, b.left), top: Math.min(a.top, b.top), right: Math.max(a.right, b.right), bottom: Math.max(a.bottom, b.bottom) };
  const grown = (r, by, x = 0, y = 0) => ({ left: r.left - by + x, top: r.top - by + y, right: r.right + by + x, bottom: r.bottom + by + y });
  const inside = (x, y) => loops.some(line => line.reduce((odd, [ax, ay], i) => {
    const [bx, by] = line[(i || line.length) - 1];
    return ay > y !== by > y && x < (bx - ax) * (y - ay) / (by - ay) + ax ? !odd : odd;
  }, false));
  const commas = text => {
    const out = [''];
    let deep = 0;
    for (const x of text) {
      deep += x === '(' ? 1 : x === ')' ? -1 : 0;
      if (x === ',' && !deep) out.push(''); else out[out.length - 1] += x;
    }
    return out.map(x => x.trim());
  };
  const px = (s, ...names) => names.reduce((sum, name) => sum + (parseFloat(s[name]) || 0), 0);
  const night = s => /dark/.test(s.colorScheme) && (!/light/.test(s.colorScheme) || matchMedia('(prefers-color-scheme: dark)').matches);
  ruler.fillStyle = base;
  ruler.fillRect(0, 0, 1, 1);
  const dark = ruler.getImageData(0, 0, 1, 1).data.slice(0, 3).reduce((a, b) => a + b) < 380;
  const GREY = dark ? '#3a3d44' : '#d3d6dc', WORD = dark ? '#a9afba' : '#5d636e';

  // ---- The list. A layer is what the browser paints as one: its own box, then the layers below its content, the content, and
  // the layers above, each at its level. A step knows the clips it lies in. ----
  const layer = (z, alpha = 1) => ({ z, alpha, ops: [], own: 0, kids: [], area: null, mask: null, filter: '', casts: [], blend: '' });
  function put(up, r, run) {
    if (dry) return;
    up.layer.ops.push({ run, clips: up.clips });
    up.layer.area = join(up.layer.area, r);
  }
  function play(ops) {
    let at = null;
    for (const { run, clips } of ops) {
      if (clips !== at) {
        if (at) c.restore();
        c.save();
        for (const path of at = clips) c.clip(path);
      }
      run();
    }
    if (at) c.restore();
  }
  function show(what) {
    const kids = what.kids.map((kid, i) => ({ kid, i })).sort((a, b) => a.kid.z - b.kid.z || a.i - b.i).map(x => x.kid), steps = () => {
      play(what.ops.slice(0, what.own));
      for (const kid of kids) if (kid.z < 0) show(kid);
      play(what.ops.slice(what.own));
      for (const kid of kids) if (kid.z >= 0) show(kid);
    };
    if (what.alpha === 1 && !what.mask && !what.filter && !what.casts.length && !what.blend && !kids.some(kid => kid.blend)) return steps();
    // What fades does so as a whole: what lies behind a part of it does not shine through.
    const all = x => x.kids.reduce((r, kid) => join(r, all(kid)), x.area), area = all(what), r = area && meet(grown(area, what.casts.reduce((sum, [, x, y, blur]) => sum + Math.abs(x) + Math.abs(y) + 2 * blur, 0)), crop);
    if (!r) return;
    let one = sheet(r, steps);
    for (const how of [() => { c.filter = what.filter; }, ...what.casts.map(shadow => () => cast(...shadow))].slice(what.filter ? 0 : 1)) {
      const from = one;
      one = sheet(r, () => { how(); from.lay(); });
    }
    if (what.mask) {
      const cut = sheet(r, () => { for (const lay of what.mask) lay(); }), to = one.canvas.getContext('2d');
      to.resetTransform();
      to.globalCompositeOperation = 'destination-in';
      to.drawImage(cut.canvas, 0, 0);
    }
    c.save();
    c.globalAlpha *= what.alpha;
    if (what.blend) c.globalCompositeOperation = what.blend;
    one.lay();
    c.restore();
  }
  // What is painted next casts a shadow. The canvas counts its place in its own pixels.
  function cast(color, x, y, blur) {
    const m = c.getTransform();
    Object.assign(c, { shadowColor: color, shadowBlur: blur * scale, shadowOffsetX: m.a * x + m.c * y, shadowOffsetY: m.b * x + m.d * y });
  }
  // Around the middle of its box: turned, mirrored or slanted.
  const mid = r => [(r.left + r.right) / 2, (r.top + r.bottom) / 2];
  function spun(r, turn, run) {
    const [x, y] = mid(r);
    c.save();
    c.translate(x, y);
    c.transform(...turn, 0, 0);
    c.translate(-x, -y);
    run();
    c.restore();
  }
  // A part of the picture on a sheet of its own, pixel for pixel.
  function sheet(r, run) {
    const out = c, canvas = blank(), [x, y] = [Math.floor((r.left - crop.left) * scale), Math.floor((r.top - crop.top) * scale)];
    canvas.width = Math.ceil((r.right - crop.left) * scale) - x;
    canvas.height = Math.ceil((r.bottom - crop.top) * scale) - y;
    c = canvas.getContext('2d');
    c.setTransform(scale, 0, 0, scale, -crop.left * scale - x, -crop.top * scale - y);
    try { run(c); } finally { c = out; canvas.remove(); }
    return { canvas, lay: () => c.drawImage(canvas, crop.left + x / scale, crop.top + y / scale, canvas.width / scale, canvas.height / scale) };
  }

  // ---- Boxes ----
  function shape({ left, top, right, bottom }, radii, less = 0) {
    const path = new Path2D(), [w, h] = [right - left - 2 * less, bottom - top - 2 * less];
    if (w <= 0 || h <= 0) return path;
    const round = radii.map(({ x, y }) => ({ x: x && Math.max(0, x - less), y: y && Math.max(0, y - less) }));
    if (path.roundRect && round.some(r => r.x)) path.roundRect(left + less, top + less, w, h, round); else path.rect(left + less, top + less, w, h);
    return path;
  }
  const even = (x, n = 4) => Array(n).fill({ x, y: x });
  // What is left of a box inside its border and its padding.
  function core(r, s, k) {
    const [top, right, bottom, left] = ['Top', 'Right', 'Bottom', 'Left'].map(n => px(s, 'border' + n + 'Width', 'padding' + n) * k);
    return { left: r.left + left, top: r.top + top, right: r.right - right, bottom: r.bottom - bottom, width: r.right - r.left - left - right, height: r.bottom - r.top - top - bottom };
  }
  // A broken line, as the browser breaks it: in whole dashes, with one at each end (or all around). Large dots are round.
  const broken = kind => kind === 'dashed' || kind === 'dotted', dots = (kind, w) => kind === 'dotted' && w > 3;
  function dash(kind, w, long, ring) {
    const [on, off] = kind === 'dotted' ? [w, w] : w < 3 ? [3 * w, 2 * w] : [2 * w, w], n = Math.max(2, Math.round((long + (ring ? 0 : off)) / (on + off))), round = dots(kind, w), gap = kind === 'dotted' && !round ? off : Math.max(0, (long - n * on) / (ring ? n : n - 1));
    c.lineCap = round ? 'round' : 'butt';
    c.lineDashOffset = round ? -w / 2 : 0;
    c.setLineDash(!broken(kind) ? [] : round ? [.01, on + gap] : [on, gap]);
  }
  // The clips of a style sheet.
  function cutting(text, r, k) {
    const [, kind, rest] = /^(path|inset|circle|ellipse|polygon)\((.*)\)$/s.exec(text) || [], path = new Path2D(), [w, h] = [r.right - r.left, r.bottom - r.top], at = (x, y) => [r.left + measure(x, w, k), r.top + measure(y, h, k)];
    if (!kind) return [];
    if (kind === 'inset') {
      const [edge, round = '0'] = rest.split(/\s*round /), [a, b = a, d = a, e = b] = two(edge);
      return [shape({ left: r.left + measure(e, w, k), top: r.top + measure(a, h, k), right: r.right - measure(b, w, k), bottom: r.bottom - measure(d, h, k) }, even(measure(two(round)[0], w, k)))];
    }
    if (kind === 'path') path.addPath(new Path2D(/"(.+)"/s.exec(rest)?.[1] || ''), new DOMMatrix([k, 0, 0, k, r.left, r.top]));
    else if (kind === 'polygon') { for (const spot of commas(rest)) if (/\s/.test(spot)) path.lineTo(...at(...two(spot))); }
    else {
      const [size, spot = '50% 50%'] = rest.split(/\s*\bat /), [x, y] = at(...two(spot)), pick = Math[size.includes('farthest') ? 'max' : 'min'], [nx, ny] = [pick(x - r.left, r.right - x), pick(y - r.top, r.bottom - y)], [a, b] = two(size).filter(v => /\d/.test(v));
      const [rx, ry] = kind === 'ellipse' ? [a ? measure(a, w, k) : nx, b ? measure(b, h, k) : ny] : Array(2).fill(a ? measure(a, Math.hypot(w, h) / Math.SQRT2, k) : pick(nx, ny));
      path.ellipse(x, y, Math.max(0, rx), Math.max(0, ry), 0, 0, 7);
    }
    return [path];
  }
  // All but the shape: what lies outside of it.
  function around(path, far) {
    const out = new Path2D();
    out.rect(far.left, far.top, far.right - far.left, far.bottom - far.top);
    out.addPath(path);
    return out;
  }
  const through = color => /^rgba\(.*, 0\)$|\/ 0\)$/.test(color);
  const tint = color => {
    ruler.clearRect(0, 0, 1, 1);
    ruler.fillStyle = color;
    ruler.fillRect(0, 0, 1, 1);
    return ruler.getImageData(0, 0, 1, 1).data;
  };
  // "calc(40% - 3px)" of a length, or an angle in degrees.
  const measure = (text, all, k = 1) => [...text.matchAll(/(-?) ?([\d.]+)(%|px|turn)?/g)].reduce((sum, [, less, n, unit]) => sum + (less ? -n : +n) * (unit === '%' ? all / 100 : unit === 'turn' ? 360 : unit ? k : 1), 0);
  const two = text => text.match(/calc\([^)]*\)|\S+/g) || [];
  const AT = /\s(?:calc\([^)]*\)|-?[\d.]+(?:%|px|deg|turn))(?=\s|$)/g;
  // The colors of a gradient in their places. One at a place before the last is a hard edge, and next to a clear one a color
  // fades without turning grey.
  function ramp(fill, list, long, k, again) {
    const stops = [];
    for (const one of list) for (const at of one.match(AT) || [null]) stops.push({ color: one.replace(AT, '').trim(), at: at && measure(at, long, k) / long });
    stops.forEach((x, i) => {
      const next = stops.findIndex((y, j) => j >= i && y.at !== null), from = i ? stops[i - 1].at : 0;
      x.at = Math.max(from, x.at ?? (!i ? 0 : from + ((next < 0 ? 1 : stops[next].at) - from) / ((next < 0 ? stops.length - 1 : next) - i + 1)));
      x.rgba = tint(x.color);
    });
    const first = stops[0].at, round = again ? stops.at(-1).at - first : 0, [from, to] = round > .002 ? [-Math.ceil(first / round), Math.ceil((1 - first) / round)] : [0, 1];
    for (let n = from; n < to; n++) stops.forEach(({ color, at, rgba }, i) => {
      const beside = rgba[3] ? [] : [stops[i - 1], stops[i + 1]].filter(x => x?.rgba[3]).map(x => `rgba(${[...x.rgba].slice(0, 3)}, 0)`);
      for (const ink of beside.length ? beside : [color]) fill.addColorStop(Math.min(1, Math.max(0, at + n * round)), ink);
    });
    return fill;
  }
  // A picture of the style sheet: a gradient, or a file.
  function art(text) {
    const [, again, kind, rest] = /^(repeating-)?(linear|radial|conic)-gradient\((.*)\)$/s.exec(text) || [], img = !kind && new Image();
    if (!kind) {
      let ok = false;
      waits.push(new Promise(done => {
        img.onload = () => { try { const x = document.createElement('canvas').getContext('2d'); x.drawImage(img, 0, 0, 1, 1); x.getImageData(0, 0, 1, 1); ok = true; } catch (_) { /* it would spoil all of it */ } done(); };
        img.onerror = done;
        img.src = /^url\("(.*)"\)$/s.exec(text)?.[1] || 'data:,';
      }));
      return { img, draw: r => ok && c.drawImage(img, r.left, r.top, r.right - r.left, r.bottom - r.top) };
    }
    const list = commas(rest), head = /^(?:to|from|at|circle|ellipse|closest|farthest|-?[\d.]+)/.test(list[0]) ? list.shift() : '', [u = '50%', v = '50%'] = two(/at (.+)$/.exec(head)?.[1] || '');
    const fill = ({ left, top, right, bottom }, k) => {
      const [w, h] = [right - left, bottom - top], [x, y] = [left + measure(u, w, k), top + measure(v, h, k)];
      if (kind === 'conic') return ramp(c.createConicGradient((measure(/from (\S+)/.exec(head)?.[1] || '', 0) - 90) * RIGHT, x, y), list, 360, 1, again);
      if (kind === 'radial') {
        const pick = head.includes('closest') ? Math.min : Math.max, far = [pick(x - left, right - x), pick(y - top, bottom - y)], size = two(head.replace(/at .*|circle|ellipse|[a-z]+-(?:side|corner)/g, '')), side = head.includes('side');
        const [a, b] = size[0] ? [measure(size[0], w, k), measure(size[1] || size[0], h, k)] : head.includes('circle') ? Array(2).fill(side ? pick(...far) : Math.hypot(...far)) : far.map(z => side ? z : z * Math.SQRT2);
        return { x, y, a, b, unit: ramp(c.createRadialGradient(0, 0, 0, 0, 0, 1), list, a || 1, k, again) };
      }
      const to = head.startsWith('to ') && (name => head.includes(name) ? 1 : 0), angle = to ? Math.atan2((to('right') - to('left')) * h, (to('top') - to('bottom')) * w) : head ? measure(head, 0) * RIGHT : Math.PI;
      const [X, Y] = [(left + right) / 2, (top + bottom) / 2], half = (Math.abs(w * Math.sin(angle)) + Math.abs(h * Math.cos(angle))) / 2, [dx, dy] = [half * Math.sin(angle), half * Math.cos(angle)];
      return ramp(c.createLinearGradient(X - dx, Y + dy, X + dx, Y - dy), list, 2 * half || 1, k, again);
    };
    return { fill, tone: list[0].replace(AT, '').trim(), draw(r, k) {
      const ink = fill(r, k);
      c.save();
      c.fillStyle = ink.unit || ink;
      if (ink.unit) { c.translate(ink.x, ink.y); c.scale(ink.a || .01, ink.b || .01); c.fillRect((r.left - ink.x) / ink.a, (r.top - ink.y) / ink.b, (r.right - r.left) / ink.a, (r.bottom - r.top) / ink.b); }
      else c.fillRect(r.left, r.top, r.right - r.left, r.bottom - r.top);
      c.restore();
    } };
  }
  // The pictures behind a box (or in its mask), the lowest first. Each is laid as tiles, from the corner of the box on.
  function tiles(s, r, k, name = 'background', on = false) {
    const all = s[name + 'Image'] || 'none', [sizes, places, ways] = ['Size', 'Position', 'Repeat'].map(x => commas(s[name + x] || '')), one = (from, i) => from[i % from.length];
    return all === 'none' ? [] : commas(all).map((text, i) => {
      const it = art(text), [a, b = 'auto'] = two(one(sizes, i)), [x, y] = two(one(places, i)), way = one(ways, i), set = v => /\d/.test(v);
      return () => {
        const [W, H] = [r.right - r.left, r.bottom - r.top], [nw, nh] = it.img ? [it.img.naturalWidth * k, it.img.naturalHeight * k] : [W, H], f = a === 'cover' ? Math.max(W / nw, H / nh) : a === 'contain' ? Math.min(W / nw, H / nh) : 1;
        const w = set(a) ? measure(a, W, k) : nw * f, h = set(b) ? measure(b, H, k) : it.img && set(a) ? w * nh / nw : nh * f;
        if (!(w > 0 && h > 0)) return;
        const left = r.left + measure(x, W - w, k), top = r.top + measure(y, H - h, k);
        if (way === 'no-repeat' || (w >= W && h >= H && !on)) return it.draw({ left, top, right: left + w, bottom: top + h }, k);
        const tile = document.createElement('canvas'), out = c;
        tile.width = Math.min(4000, Math.max(1, Math.round(w * scale)));
        tile.height = Math.min(4000, Math.max(1, Math.round(h * scale)));
        c = tile.getContext('2d');
        c.scale(tile.width / w, tile.height / h);
        it.draw({ left: 0, top: 0, right: w, bottom: h }, k);
        c = out;
        const many = c.createPattern(tile, /^repeat-[xy]$/.test(way) ? way : 'repeat');
        many.setTransform(new DOMMatrix([w / tile.width, 0, 0, h / tile.height, left, top]));
        c.fillStyle = many;
        c.fillRect(crop.left, crop.top, crop.right - crop.left, crop.bottom - crop.top);
      };
    }).reverse();
  }
  function rounding(s, r, k) {
    const size = (text, all) => text.endsWith('%') ? parseFloat(text) / 100 * all : parseFloat(text) * k, [w, h] = [r.right - r.left, r.bottom - r.top];
    const all = ['TopLeft', 'TopRight', 'BottomRight', 'BottomLeft'].map(n => {
      const [x, y = x] = s['border' + n + 'Radius'].split(' ');
      return { x: size(x, w), y: size(y, h) };
    }), [a, b, d, e] = all, fit = Math.min(1, w / (Math.max(a.x + b.x, e.x + d.x) || 1e-9), h / (Math.max(a.y + e.y, b.y + d.y) || 1e-9));
    return all.map(({ x, y }) => ({ x: x * fit, y: y * fit }));       // on a small box they are smaller than asked
  }
  // As in the browser the edges of boxes and pictures are at whole pixels, so that they are sharp.
  const whole = (v, from) => from + Math.round((v - from) * scale + .001) / scale;
  function sharp(up, r) {
    const [left, right, top, bottom] = up.turn ? [r.left, r.right, r.top, r.bottom] : [whole(r.left, crop.left), whole(r.right, crop.left), whole(r.top, crop.top), whole(r.bottom, crop.top)];
    return { left, top, right, bottom, width: right - left, height: bottom - top };
  }
  // Notes down the box, and gives back the shape of what is inside its border. Lines that the next cell of a table has as well
  // are left to it (but).
  function plate(up, s, r, k, bare, but = '') {
    r = sharp(up, r);
    const [w, h] = [r.right - r.left, r.bottom - r.top], own = /^(?:in|out)set$/.test(s.borderTopStyle) && s.appearance !== 'none', steps = [], inner = [];       // own: the browser's own button or field
    let radii = rounding(s, r, k);
    const round = radii.some(q => q.x);
    if (own && !round) radii = even(2 * k);
    const full = shape(r, radii);
    if (dry) return full;
    let reach = 1;
    for (const shadow of s.boxShadow === 'none' ? [] : commas(s.boxShadow).reverse()) {
      const [, color, ...sizes] = /^(.*?) (-?[\d.]+)px (-?[\d.]+)px ([\d.]+)px (-?[\d.]+)px/.exec(shadow) || [], [x, y, blur, wide] = sizes.map(v => v * k), within = shadow.endsWith('inset');
      if (!color || through(color)) continue;
      const far = 2 * blur + Math.abs(x) + Math.abs(y) + Math.abs(wide) + 4, at = blur ? [-9999, 0] : [x, y];
      if (!within) reach = Math.max(reach, far);
      (within ? inner : steps).push(() => {
        c.save();
        c.fillStyle = blur ? '#000' : color;
        if (within) c.clip(hole); else c.clip(around(full, grown(r, far)), 'evenodd');      // one that is half transparent does not show through the box
        if (blur) cast(color, x + 9999, y, blur);            // thrown by a shape far outside
        c.fill(within ? around(shape(grown(bed, 0, ...at), rounds, wide), grown(r, far, ...at)) : shape(grown(r, 0, ...at), radii, -wide), 'evenodd');
        c.restore();
      });
    }
    const line = name => but.includes(name) ? 0 : px(s, 'border' + name + 'Width') * k;
    if (!bare && s.webkitBackgroundClip !== 'text') {
      const color = s.backgroundColor, area = s.backgroundClip === 'content-box' ? shape(core(r, s, k), even(0)) : full, above = tiles(s, { left: r.left + line('Left'), top: r.top + line('Top'), right: r.right - line('Right'), bottom: r.bottom - line('Bottom') }, k);
      if (!through(color)) steps.push(() => { c.fillStyle = color; c.fill(area); });
      if (above.length) steps.push(() => { c.save(); c.clip(area); for (const lay of above) lay(); c.restore(); });
    }
    steps.push(...inner);
    const sides = ['Top', 'Right', 'Bottom', 'Left'].map(n => {
      const kind = s['border' + n + 'Style'];
      const lit = { inset: 'Bottom Right', outset: 'Top Left' }[kind]?.includes(n), dim = own && night(s);
      return { w: kind === 'none' || kind === 'hidden' ? 0 : own ? k : line(n), color: own ? dim ? kind === 'outset' ? '#6b6b6b' : '#858585' : '#767676' : lit ? '#eee' : s['border' + n + 'Color'], kind };
    }), [t, e, b, l] = sides, bed = { left: r.left + l.w, top: r.top + t.w, right: r.right - e.w, bottom: r.bottom - b.w }, rounds = radii.map(({ x, y }, i) => ({ x: Math.max(0, x - (i % 3 ? e : l).w), y: Math.max(0, y - (i < 2 ? t : b).w) })), hole = shape(bed, rounds);
    if (t.w && [e, b, l].every(x => x.w === t.w && x.color === t.color && x.kind === t.kind) && (round || !broken(t.kind))) {
      if (!through(t.color)) steps.push(() => {
        const edge = broken(t.kind) && !dots(t.kind, t.w), deep = edge ? 0 : t.w / 2, ring = new Path2D(full);        // dashes are counted along the outer edge
        ring.addPath(hole);
        c.save();
        c.strokeStyle = t.color;
        dash(t.kind, t.w, radii.reduce((n, q) => n - (1 - Math.PI / 4) * (Math.max(0, q.x - deep) + Math.max(0, q.y - deep)), 2 * (w + h) - 8 * deep), true);
        if (edge) c.clip(ring, 'evenodd');
        for (const [at, part] of edge ? [[0, 2.2]] : t.kind === 'double' && t.w > 2 ? [[1 / 6, 1 / 3], [5 / 6, 1 / 3]] : [[.5, 1]]) {
          c.lineWidth = t.w * part;
          c.stroke(shape(r, radii, t.w * at));
        }
        c.restore();
      });
    } else if (sides.some(x => x.w && !through(x.color))) steps.push(() => {
      // A side goes as far as the lines between its corners outside and inside. Those of one color are painted as one.
      const ring = new Path2D(full), inks = new Map();
      ring.addPath(hole);
      sides.forEach(({ w: wide, color, kind }, i) => {
        if (!wide || through(color)) return;
        const [long, all] = i % 2 ? [h, w] : [w, h], [p, across, n] = [3, 2, 1].map(x => sides[(i + x) % 4].w), deep = Math.max(wide, Math.min(all / 2, all - across)), d = Math.min(deep, p + n ? long * wide / (p + n) : deep);
        const spot = (u, v) => [[r.left + u, r.top + v], [r.right - v, r.top + u], [r.right - u, r.bottom - v], [r.left + v, r.bottom - u]][i];
        if (broken(kind)) {
          c.save();
          c.clip(full);
          c.strokeStyle = color;
          c.lineWidth = wide;
          dash(kind, wide, long);
          c.beginPath();
          c.moveTo(...spot(0, wide / 2));
          c.lineTo(...spot(long, wide / 2));
          c.stroke();
          c.restore();
          return;
        }
        const part = inks.get(color) || inks.set(color, new Path2D()).get(color);
        part.moveTo(...spot(0, 0));
        for (const at of [[p / wide * d, d], [long - n / wide * d, d], [long, 0]]) part.lineTo(...spot(...at));
        part.closePath();
      });
      for (const [color, part] of inks) { c.save(); c.clip(part); c.fillStyle = color; c.fill(ring, 'evenodd'); c.restore(); }
    });
    if (steps.length) put(up, grown(r, reach), () => { for (const step of steps) step(); });
    return hole;
  }
  // What may not be seen is a grey plate with a word on it.
  function plain(up, word, r) {
    const at = meet(r, up.seen), f = font({ fontSize: '11.5px', fontWeight: 600, fontFamily: 'system-ui, sans-serif', color: WORD, webkitFontSmoothing: 'antialiased' }, up.k), w = wide(word);
    if (!at) return;
    put(up, at, () => { c.fillStyle = GREY; c.fill(shape(at, even(Math.min(7 * up.k, (at.bottom - at.top) / 3, (at.right - at.left) / 3)))); });
    if (word && w < at.right - at.left - 8 && at.bottom - at.top > 12) letter(up, word, at.left + Math.min(12 * up.k, (at.right - at.left - w) / 2), (at.top + at.bottom + f.up - f.down) / 2, f);
  }

  // ---- Words. Each is put where the browser has it, so no line breaks anew. Those in the circle are the quote, but not
  // those of the board's own buttons and times (unsaid). ----
  const mute = up => cover && !up.rule?.words;
  function hear(node, text, { left: a, right: b, top, bottom }, px, more) {
    const y = (top + bottom) / 2;
    if (letters < 9000 && inside((a + b) / 2, y)) letters += heard.push({ node, text, a, b, y, px, more }) && text.length;
  }
  function words() {
    let out = '', last = null;
    for (const x of heard.sort((m, n) => m.node === n.node ? 0 : m.node.compareDocumentPosition(n.node) & 4 ? -1 : 1)) {
      const close = last && (x.more || (Math.abs(last.y - x.y) < x.px / 2 && Math.abs(x.a - last.b) < .14 * x.px));
      out += (out && !close ? ' ' : '') + x.text;
      last = x;
    }
    return out.slice(0, 600);
  }
  function font(s, k, ink) {
    const px = parseFloat(s.fontSize) * k, color = s.webkitTextFillColor || s.color;
    const face = [s.fontStyle, s.fontVariantCaps === 'small-caps' ? 'small-caps' : '', s.fontWeight, px + 'px', s.fontFamily].join(' ');
    ruler.font = face;
    const { fontBoundingBoxAscent: up = .8 * px, fontBoundingBoxDescent: down = .2 * px } = ruler.measureText('Hg'), glow = /^(.+?) (-?[\d.]+)px (-?[\d.]+)px ([\d.]+)px/.exec(commas(s.textShadow || '')[0]);
    return { px, up, down, face, thin: s.webkitFontSmoothing || '', fill: ink && through(color) ? ink : color,        // a title can let the color behind it shine through its letters
      glow: glow && [glow[1], ...glow.slice(2).map(v => v * k)], edge: parseFloat(s.webkitTextStrokeWidth) * k, rim: s.webkitTextStrokeColor };
  }
  function print(text, x, y, f) {
    c.save();
    if (c.canvas.style.webkitFontSmoothing !== f.thin) c.canvas.style.webkitFontSmoothing = f.thin;
    c.font = f.face;
    c.fillStyle = f.fill;
    c.globalAlpha *= f.alpha ?? 1;
    if (f.glow) cast(...f.glow);
    c.fillText(text, x, y);
    if (f.edge) { c.shadowColor = 'transparent'; c.lineWidth = f.edge; c.strokeStyle = f.rim; c.strokeText(text, x, y); }
    c.restore();
  }
  const wide = text => ruler.measureText(text).width;
  // Words that the page marks by itself, as those with a comment: for each text which part, and by what name.
  const marked = new Map();
  if (!dry) for (const [name, all] of window.CSS?.highlights || []) for (const at of all) {
    const range = document.createRange();
    range.setStart(at.startContainer, at.startOffset);
    range.setEnd(at.endContainer, at.endOffset);
    for (let walk = document.createNodeIterator(range.commonAncestorContainer, 4), x; (x = walk.nextNode());) {
      if (range.intersectsNode(x)) marked.set(x, [...marked.get(x) || [], [name, x === at.startContainer ? at.startOffset : 0, x === at.endContainer ? at.endOffset : x.length]]);
    }
  }
  const cased = (text, s) => s.textTransform === 'uppercase' ? text.toUpperCase() : s.textTransform === 'lowercase' ? text.toLowerCase()
    : s.textTransform === 'capitalize' ? text.replace(/(^|\s)(\S)/g, (_, a, b) => a + b.toUpperCase()) : text;
  // Words that are no text of the page, at a place of their own.
  function letter(up, text, x, y, f, center) {
    ruler.font = f.face;
    const w = wide(text), from = center ? x - w / 2 : x;
    put(up, grown({ left: from, top: y - f.up, right: from + w, bottom: y + f.down }, 1), () => print(text, from, y, f));
  }
  // A line under words or through them: as in the browser at whole pixels, and at least one of them thick.
  const lined = s => /underline|line-through/.test(s.textDecorationLine) && { through: s.textDecorationLine.includes('through'), color: s.textDecorationColor, kind: s.textDecorationStyle, off: parseFloat(s.textUnderlineOffset), thick: parseFloat(s.textDecorationThickness) };
  function streak(line, r, right, f, k) {
    const foot = r.height * f.up / (f.up + f.down), safari = !('filter' in c), usual = Math.max(1, f.px / (safari ? 16 : 10)), thick = line.thick * k || usual, high = Math.max(1, Math.floor(thick * scale + .001)) / scale;
    const y = whole(line.through ? whole(r.top, crop.top) + 2 / 3 * f.up - (thick - (safari && usual)) / 2 : whole(r.top + foot, crop.top) + (line.off * k || Math.max(1, Math.ceil(thick / 2))), crop.top) + high / 2;
    c.save();
    c.strokeStyle = line.color;
    c.lineWidth = high;
    dash(line.kind, high, right - r.left);
    c.beginPath();
    c.moveTo(r.left, y);
    c.lineTo(right, y);
    c.stroke();
    c.restore();
  }
  // In an upright line these stand as they are, and the others lie on their side.
  const UPRIGHT = /[\p{Script=Han}\p{Script=Hiragana}\p{Script=Katakana}\p{Script=Hangul}\p{Extended_Pictographic}\u3001\u3002\uff01\uff0c\uff1a\uff1b\uff1f]/u;
  function write(node, up) {
    const { s, k, turn, seen, line, ink, quiet } = up, { data } = node, range = document.createRange();
    if (dry || mute(up) || !data.trim() || s.visibility !== 'visible') return;
    range.selectNodeContents(node);
    if (![...range.getClientRects()].some(r => r.width && meet(r, seen))) return;
    const f = font(s, k, ink), { px } = f, high = parseFloat(s.lineHeight) * k || 1.2 * px, down = /^(?:vertical|sideways)/.test(s.writingMode), free = turn || down;
    const level = /tabular/.test(s.fontVariantNumeric) && /\d/.test(data), loose = level || down || Math.abs(parseFloat(s.letterSpacing)) > .05;
    const cut = free ? null : up.cut, one = !!cut && !cut.rows;            // it ends in "…", and is a single line
    const say = (text, r, end = r.right, more = false) => {
      let from = r.left;
      const y = (r.top + r.bottom) / 2, foot = r.top + (r.bottom - r.top) * f.up / (f.up + f.down), last = !!cut?.rows && y < cut.rows && y + high > cut.rows;
      if (cut?.past > r.top + 1) return;                     // behind the dots
      const lost = one && from + wide(cased(text, s)) > end + .15 * px;      // Safari gives words behind the dots no width, and the last one before them too little
      if (lost || (cut && (last || one) && end > cut.dots + .5)) {       // the line is too long for its box, or the last one of a text that goes on
        const most = lost ? Math.min(cut.dots, r.right + .05 * px) : cut.dots;
        while (text && from + wide(cased(text, s)) > most) text = text.slice(0, -1);
        from = Math.min(from, cut.dots);
        text = text.trimEnd();
        end = cut.end = from + wide(cased(text, s));
        cut.past = r.bottom;
        letter(up, '…', end, foot, cut.f);
        ruler.font = f.face;
      }
      const box = { left: from, top: r.top, right: end, bottom: r.bottom }, shown = cased(text, s);
      if (!meet(box, seen)) return;
      const x = (from + end) / 2;
      if (last && !cut.past) cut.last = [end, foot];
      put(up, grown(box, free ? end - from : 3), () => {
        if (!free) return print(shown, from, foot, f);
        const lies = down && s.textOrientation !== 'upright' && !UPRIGHT.test(shown), off = down && /[\u3001\u3002\uff0c]/.test(shown) ? .6 * px : 0;      // a full stop hangs at the upper right
        c.save();
        c.translate(x + off, y - off);
        if (turn) c.transform(...turn, 0, 0);
        if (lies) c.rotate(Math.PI / 2);
        c.textAlign = 'center';
        print(shown, 0, (f.up - f.down) / 2, f);
        c.restore();
      });
      if (!quiet && x > seen.left && x < seen.right && y > seen.top && y < seen.bottom) hear(node, text, box, px, more);
    };
    const rects = (from, to, all) => { range.setStart(node, from); range.setEnd(node, to); return [...range.getClientRects()].filter(r => r.width || all); };
    const streaks = () => { for (const r of free ? [] : rects(0, data.length)) put(up, grown(r, 1), () => streak(line, r, Math.min(r.right, (one && cut.end) || (cut?.right ?? r.right)), f, k)); };
    if (line && !line.through) streaks();
    for (const [name, from, to] of free ? [] : marked.get(node) || []) {
      const p = getComputedStyle(node.parentNode, `::highlight(${name})`), under = lined(p);
      for (const r of rects(from, to)) put(up, grown(r, 1), () => {
        if (!through(p.backgroundColor)) { c.fillStyle = p.backgroundColor; c.fillRect(r.left, r.top, r.width, r.height); }
        if (under) streak(under, r, r.right, f, k);
      });
    }
    for (const { 0: run, index } of data.matchAll(/\S+/g)) {
      const at = rects(index, index + run.length, one);
      if (!at.some(r => meet(r.width ? r : grown(r, 1), seen))) continue;
      if (at.length === 1 && !loose) { say(run, at[0]); continue; }
      let row = null, from = index, more = false;            // a word on two lines, a text without spaces, or letters set wide
      for (const sign of run.match(/\P{M}\p{M}*(?:\u200d\P{M}\p{M}*)*/gu) || []) {
        const [r] = rects(from, from += sign.length, one);
        if (!r) continue;
        if (row && !loose && !turn && Math.abs(r.top - row.r.top) < r.height / 2) { row.text += sign; row.end = r.right; continue; }
        if (row) { say(row.text, row.r, row.end, more); more = true; }
        const air = level && r.width ? (r.width - wide(cased(sign, s))) / 2 : 0;       // digits that are all as wide as each other
        row = { text: sign, r: air ? { left: r.left + air, top: r.top, right: r.right, bottom: r.bottom } : r, end: r.right - air };
      }
      if (row) say(row.text, row.r, row.end, more);
    }
    if (line?.through) streaks();
  }
  // What was typed into a field is the Owner's alone. A picture of the whole window (fields) says that there is something.
  function field(up, node, s, r, k) {
    const x = r.left + px(s, 'borderLeftWidth', 'paddingLeft') * k, most = r.right - px(s, 'borderRightWidth', 'paddingRight') * k, middle = (r.top + r.bottom) / 2, kind = node.type;
    const [w, h] = [r.right - r.left, r.bottom - r.top], { own, tint, rim, paper } = native(s);
    if (kind === 'checkbox' || kind === 'radio') {
      if (s.appearance === 'none') return;
      const ring = kind === 'radio', on = node.checked, box = shape(r, even(ring ? w / 2 : 3 * k), .5 * k);
      return put(up, r, () => {
        c.fillStyle = on && !ring ? tint : paper;
        c.fill(box);
        c.strokeStyle = on ? tint : rim;
        c.lineWidth = k;
        c.stroke(box);
        if (!on) return;
        c.beginPath();
        if (ring) { c.arc(r.left + w / 2, r.top + h / 2, .27 * w, 0, 7); c.fillStyle = tint; c.fill(); return; }
        for (const [i, [a, b]] of [[.2, .52], [.42, .74], [.81, .28]].entries()) c[i ? 'lineTo' : 'moveTo'](r.left + a * w, r.top + b * h);
        c.strokeStyle = own ? '#fff' : paper;
        c.lineWidth = .17 * w;
        c.stroke();
      });
    }
    if (kind === 'range') {                                  // one with a look of its own does not tell how its knob looks
      const min = Number(node.min) || 0, knob = 8 * k, at = r.left + knob + (node.value - min) / ((Number(node.max || 100)) - min || 1) * (w - 2 * knob);
      if (s.appearance !== 'none') bar(up, { left: r.left, top: middle - 4 * k, right: r.right, bottom: middle + 4 * k }, at, tint, s, k);
      return put(up, grown(r, knob), () => {
        c.beginPath();
        c.arc(at, middle, knob, 0, 7);
        c.fillStyle = s.appearance === 'none' && !own ? s.color : tint;
        c.fill();
      });
    }
    if (/^(?:color|file|hidden|image)$/.test(kind) || mute(up)) return;
    const f = font(s, k), high = (parseFloat(s.lineHeight) || 1.25 * parseFloat(s.fontSize)) * k, top = node.localName === 'input' ? middle - high / 2 : r.top + px(s, 'borderTopWidth', 'paddingTop') * k, foot = top + (high + f.up - f.down) / 2;
    const inner = { ...up, clips: [...up.clips, shape(r, rounding(s, r, k))] };
    if (/^(?:submit|button|reset)$/.test(kind)) return letter(inner, node.value, (x + most) / 2, foot, f, true);
    if (!fields) return;
    if (node.value) return typed(inner, x, top, Math.min(most, x + wide(TYPED) + 16 * k), high, f);
    const p = getComputedStyle(node, '::placeholder');
    if (node.placeholder) letter(inner, node.placeholder, x, foot, { ...f, fill: p.color, alpha: parseFloat(p.opacity) });
  }
  // The colors of the browser's own parts, and its bar: a slider, or how far something has come.
  function native(s) {
    const dim = night(s), own = !!s.accentColor && s.accentColor !== 'auto';
    return { own, tint: own ? s.accentColor : dim ? '#99c8ff' : '#0075ff', rim: dim ? '#858585' : '#767676', paper: dim ? '#3b3b3b' : '#fff', groove: dim ? ['#3b3b3b', '#858585'] : ['#efefef', '#b2b2b2'], zones: dim ? ['#74b374', '#f2c812', '#e98375'] : ['#107c10', '#ffb900', '#d83b01'] };
  }
  function bar(up, r, to, tint, s, k) {
    const { groove: [ground, rim] } = native(s), round = even(4 * k);
    put(up, r, () => {
      c.save();
      c.clip(shape(r, round));
      for (const [fill, right] of [[ground, r.right], [tint, to]]) { c.fillStyle = fill; c.fillRect(r.left, r.top, right - r.left, r.bottom - r.top); }
      c.restore();
      c.strokeStyle = rim;
      c.lineWidth = k;
      c.save();
      c.beginPath();
      c.rect(to, r.top, r.right - to, r.bottom - r.top);
      c.clip();
      c.stroke(shape(r, round, .5 * k));
      c.restore();
    });
  }
  function gauge(up, node, s, r, k) {
    const [min, max] = [node.min || 0, node.max || 1], middle = (r.top + r.bottom) / 2, high = (r.bottom - r.top) / 2, { value, low, high: top, optimum } = node;
    const zone = v => v < low ? 0 : v > top ? 2 : 1, off = node.localName === 'meter' ? Math.abs(zone(value) - zone(optimum)) : -1;
    if (s.appearance !== 'none') bar(up, { left: r.left, top: whole(middle - high / 2, crop.top), right: r.right, bottom: whole(middle + high / 2, crop.top) }, r.left + Math.max(0, (value - min) / (max - min || 1)) * (r.right - r.left), off < 0 ? native(s).tint : native(s).zones[off], s, k);
  }
  const TYPED = 'Typed, not shown';
  function typed(up, left, top, right, high, f) {
    const { k } = up, bar = { left: left - 2 * k, top: top + k, right, bottom: top + high - k };
    put(up, bar, () => { c.fillStyle = GREY; c.fill(shape(bar, even(5 * k))); });
    letter(up, TYPED, left + 6 * k, top + (high + f.up - f.down) / 2, { ...f, fill: WORD });
  }
  function label(up, text, s, r, k) {                       // a menu that is closed shows the one that is chosen
    const f = font(s, k), x = r.right - 6.8 * k, y = (r.top + r.bottom) / 2;
    if (!mute(up)) letter(up, text, r.left + px(s, 'borderLeftWidth', 'paddingLeft') * k + .2 * f.px, y + (f.up - f.down) / 2, f);
    if (s.appearance !== 'none') put(up, { left: x - 5 * k, top: y - 4 * k, right: r.right, bottom: y + 4 * k }, () => {
      c.beginPath();
      for (const [u, v] of [[-3.7, -2.2], [0, 1.5], [3.7, -2.2]]) c.lineTo(x + u * k, y + v * k);
      c.strokeStyle = s.color;
      c.lineWidth = 2 * k;
      c.stroke();
    });
  }
  const ROMAN = Object.entries({ m: 1000, cm: 900, d: 500, cd: 400, c: 100, xc: 90, l: 50, xl: 40, x: 10, ix: 9, v: 5, iv: 4, i: 1 });
  function figure(n, kind = '') {
    const text = /roman/.test(kind) ? ROMAN.reduce((out, [sign, v]) => { const many = Math.floor(n / v); n -= many * v; return out + sign.repeat(many); }, '') : /alpha|latin/.test(kind) ? String.fromCharCode(96 + n) : (/zero/.test(kind) && n < 10 ? '0' : '') + n;
    return /upper/.test(kind) ? text.toUpperCase() : text;
  }
  function rank(el) {
    let n = Number(el.value) || 0, x = el;
    if (!n) for (n = el.parentNode.start ?? 1; (x = x.previousElementSibling);) n += x.localName === 'li';
    return n;
  }
  // The numbers that a style sheet counts. The browser does not tell them, so they are counted here, once, when one is needed.
  let counted = null;
  function tally(el, which, name) {
    if (!counted) {
      const all = {}, pairs = text => [...(text || '').matchAll(/([\w-]+) (-?\d+)/g)];
      const step = (s, home) => {
        for (const [, n, v] of pairs(s.counterReset)) { const some = all[n] ||= []; if (some.at(-1)?.home === home) some.pop(); some.push({ home, v: +v }); }
        for (const [, n, v] of pairs(s.counterIncrement)) { const some = all[n] ||= []; if (!some.length) some.push({ home, v: 0 }); some.at(-1).v += +v; }
      };
      const walk = x => {
        const s = style(x);
        if (s.display === 'none') return;
        step(s, x.parentNode);
        for (const part of ['::before', '', '::after']) {
          if (!part) { for (const kid of x.children) walk(kid); continue; }
          const p = getComputedStyle(x, part);
          if (/^(?:none|normal|)$/.test(p.content)) continue;
          step(p, x);
          if (p.content.includes('counter')) counted.set(x, { ...counted.get(x), [part]: Object.fromEntries(Object.entries(all).map(([n, some]) => [n, some.map(y => y.v)])) });
        }
        for (const some of Object.values(all)) while (some.at(-1)?.home === x) some.pop();
      };
      counted = new Map();
      walk(document.documentElement);
    }
    return counted.get(el)?.[which]?.[name] || [0];
  }
  // What it puts before or after: words, an attribute, a number. Nothing at all if it puts nothing there.
  function spoken(content, el, which) {
    if (/^(?:none|normal|)$/.test(content)) return;
    return [...content.split(' / ')[0].matchAll(/"((?:\\.|[^"\\])*)"|(attr|counters?)\(([\w-]+)(?:, "([^"]*)")?(?:, ([\w-]+))?\)|(open|close)-quote/g)].map(([, words, call, name, between, kind, quote]) => {
      if (call === 'attr') return el.getAttribute(name) || '';
      if (call) return name === 'list-item' ? figure(rank(el), kind) : tally(el, which, name).slice(call === 'counter' ? -1 : 0).map(n => figure(n, kind)).join(between);
      return quote ? quote === 'open' ? '\u201c' : '\u201d' : words.replace(/\\(.)/g, '$1');
    }).join('');
  }
  // The mark of an entry in a list, drawn as the browser draws it.
  function bullet(up, el, s, r, k) {
    const p = getComputedStyle(el, '::marker'), kind = s.listStyleType, words = spoken(p.content || '', el) ?? /^"(.*)"$/s.exec(kind)?.[1];
    if (s.listStyleImage !== 'none' || p.content === 'none' || (kind === 'none' && !words)) return;
    const f = font(p.fontSize ? p : s, k), high = parseFloat(s.lineHeight) * k || f.up + f.down, left = s.listStylePosition === 'inside' && r.left + px(s, 'borderLeftWidth', 'paddingLeft') * k;
    const arrow = kind.startsWith('disclosure'), tall = Math.round(f.up / k), part = Math.floor(tall * 2 / 3), range = document.createRange(), from = core(r, s, k).top;
    let top = from + (high - f.up - f.down) / 2, first;      // on the line of the first words
    for (const walk = document.createNodeIterator(el, 4); (first = walk.nextNode()) && !first.data.trim(););
    if (first && !up.turn) {
      range.selectNodeContents(first);
      const at = [...range.getClientRects()].find(x => x.width);
      if (at && Math.abs(at.top - from) < high) top = at.top + at.height * f.up / (f.up + f.down) - f.up;
    }
    if (words || !(arrow || /^(?:disc|circle|square)$/.test(kind))) {
      const text = words ?? figure(rank(el), kind) + '. ';
      return letter(up, text, left === false ? r.left - wide(text) : left, top + f.up, f);
    }
    const size = arrow ? .66 * f.px : Math.floor((part + 1) / 2) * k, x = left === false ? r.left - (arrow ? size + 8 * k : (part + 7) * k) : left, y = arrow ? top + f.up - size : top + Math.floor(3 * (tall - part) / 2) * k;
    put(up, grown({ left: x, top: y, right: x + size, bottom: y + size }, 1), () => {
      c.beginPath();
      if (arrow) for (const [u, v] of kind.endsWith('open') ? [[0, .07], [.5, .93], [1, .07]] : [[0, 0], [.86, .5], [0, 1]]) c.lineTo(x + u * size, y + v * size);
      else if (kind === 'square') c.rect(x, y, size, size); else c.arc(x + size / 2, y + size / 2, size / 2, 0, 7);
      c.fillStyle = c.strokeStyle = f.fill;
      c.lineWidth = k;
      if (kind === 'circle') c.stroke(); else c.fill();
    });
  }

  // The lines, bars and dots that a style sheet adds. The browser does not tell where they are. Some have a place of their
  // own in the box, the others stand right before or after what is in it.
  function extra(up, node, which, s, r) {
    const p = getComputedStyle(node, which), text = spoken(p.content, node, which), { k } = up, at = name => parseFloat(p[name]) * k, edge = name => px(s, 'border' + name + 'Width') * k;
    if (dry || text === undefined || p.display === 'none' || p.visibility !== 'visible' || !Number(p.opacity)) return;
    const say = !mute(up) && text.trim(), f = say && font(p, k), held = p.position === 'absolute', rim = p.boxSizing === 'border-box' ? 0 : 1, sum = (...names) => px(p, ...names) * k;
    const size = (name, other, ...more) => p.display !== 'inline' && at(name) >= 0 ? at(name) + rim * sum(...more) : other;
    const w = size('width', f ? wide(text) : 0, 'paddingLeft', 'paddingRight', 'borderLeftWidth', 'borderRightWidth'), h = size('height', f ? f.up + f.down : 0, 'paddingTop', 'paddingBottom', 'borderTopWidth', 'borderBottomWidth');
    if (up.turn && !held) return;                            // only in an upright box it can be seen where it stands
    let x, y;
    const area = x => x.gridRowStart + x.gridColumnStart, one = s.display.endsWith('grid') && !/auto/.test(area(p)) && [...node.children].every(x => area(style(x)) === area(p));
    const lay = (from, to, size, [a, b], own, all) => { const how = own === 'auto' ? all : own; return from + a + (to - from - a - b - size) * (how.includes('center') ? .5 : /end|right/.test(how) ? 1 : 0); };
    if (held) {
      [x, y] = [up.holder.x + at('left') + sum('marginLeft'), up.holder.y + at('top') + sum('marginTop')];
    } else if (one) {                                        // on top of each other, in the only cell there is
      x = lay(r.left + edge('Left') + px(s, 'paddingLeft') * k, r.right - edge('Right') - px(s, 'paddingRight') * k, w, [sum('marginLeft'), sum('marginRight')], p.justifySelf, s.justifyItems);
      y = lay(r.top + edge('Top') + px(s, 'paddingTop') * k, r.bottom - edge('Bottom') - px(s, 'paddingBottom') * k, h, [sum('marginTop'), sum('marginBottom')], p.alignSelf, s.alignItems);
    } else if (/^(?:static|relative)$/.test(p.position) && p.float === 'none' && !(up.grid && s.flexDirection === 'column')) {
      const range = document.createRange(), before = which === '::before';
      range.selectNodeContents(node);
      const all = [...range.getClientRects()].filter(x => x.width && x.height), near = before ? all[0] : all.at(-1), gap = up.grid ? px(s, 'columnGap') * k : 0, apart = up.grid && s.justifyContent === 'space-between';
      if (!near || up.grid) y = (!near || s.alignItems === 'center' ? (r.top + r.bottom) / 2 : (near.top + near.bottom) / 2) - h / 2 + (up.grid ? (sum('marginTop') - sum('marginBottom')) / 2 : 0);
      else {                                                 // on the line of the words beside it
        const g = font(s, k), foot = near.top + near.height * g.up / (g.up + g.down);
        y = p.verticalAlign === 'middle' ? foot - .26 * g.px - h / 2 : foot - (parseFloat(p.verticalAlign) * k || 0) - (say ? (h + f.up - f.down) / 2 : h + sum('marginBottom'));
      }
      x = !near || (before && apart) ? r.left + edge('Left') + px(s, 'paddingLeft') * k + sum('marginLeft') : before ? near.left - gap - sum('marginRight') - w
        : apart ? r.right - edge('Right') - px(s, 'paddingRight') * k - sum('marginRight') - w : near.right + gap + sum('marginLeft');
    }
    if (!(w + h && x + y)) return;
    two(p.translate === 'none' ? '' : p.translate).forEach((v, i) => { if (i) y += measure(v, h, k); else x += measure(v, w, k); });
    const box = { left: x, top: y, right: x + w, bottom: y + h }, m = p.transform !== 'none' && new DOMMatrix(p.transform), [ox, oy] = two(p.transformOrigin).map(v => parseFloat(v) * k);
    if (!meet(grown(box, m ? w + h : 1), up.seen)) return;
    const own = layer(parseInt(p.zIndex) || 0, Number(p.opacity)), to = { ...up, layer: own, clips: [...up.clips, ...cutting(p.clipPath, box, k)] }, flat = m ? { ...up, layer: layer(0), clips: [], turn: true } : to;
    plate(flat, p, box, k);
    if (say) letter(flat, text, x + w / 2, y + (h + f.up - f.down) / 2, f, true);
    if (m && flat.layer.area) put(to, grown(flat.layer.area, w + h), () => {
      c.save();
      c.translate(x + ox, y + oy);
      c.transform(m.a, m.b, m.c, m.d, m.e * k, m.f * k);
      c.translate(-x - ox, -y - oy);
      for (const { run } of flat.layer.ops) run();
      c.restore();
    });
    if (held) up.stack.kids.push(own); else if (own.area) put(up, own.area, () => show(own));
  }

  // ---- Pictures ----
  function said(r, text) {
    c.fillStyle = GREY;
    c.fillRect(r.left, r.top, r.right - r.left, r.bottom - r.top);
    c.fillStyle = WORD;
    c.font = '12px sans-serif';
    c.fillText(text, r.left + 8, r.top + 18);
  }
  // It is copied at once, pixel for pixel as it is needed: a drawing surface can lose its picture once it has been shown.
  function image(up, el, r, s, w, h) {
    r = sharp(up, r);
    const grow = { contain: Math.min, 'scale-down': (a, b) => Math.min(a, b, up.k), cover: Math.max }[s.objectFit]?.(r.width / w, r.height / h);
    const [W, H] = grow ? [w * grow, h * grow] : [r.width, r.height], x = r.left + (r.width - W) / 2, y = r.top + (r.height - H) / 2;
    const part = meet({ left: x, top: y, right: x + W, bottom: y + H }, meet(up.seen, r)), bad = text => put(up, part, () => said(r, text));
    if (!part || dry) return;
    let copy;
    try {
      copy = sheet(part, to => {
        to.imageSmoothingQuality = 'high';
        to.drawImage(el, x, y, W, H);
        to.getImageData(0, 0, 1, 1);                         // one from elsewhere would spoil all of it
      });
    } catch (_) {
      return bad('This picture cannot be shown');
    }
    if (el.localName === 'canvas') {
      ruler.clearRect(0, 0, 24, 24);
      ruler.imageSmoothingQuality = 'high';
      ruler.drawImage(el, 0, 0, 24, 24);
      if (!ruler.getImageData(0, 0, 24, 24).data.some(Boolean)) return bad('This drawing cannot be pictured');
    }
    put(up, part, copy.lay);
  }
  const HANDED = ('fill fill-opacity fill-rule stroke stroke-width stroke-opacity stroke-dasharray stroke-dashoffset stroke-linecap stroke-linejoin ' +
    'color visibility font-family font-size font-weight font-style letter-spacing text-anchor marker-start marker-mid marker-end paint-order').split(' ');
  const OWN = 'opacity display dominant-baseline stop-color stop-opacity clip-path mask mix-blend-mode vector-effect'.split(' ');
  // A drawing goes through the browser once more as a picture, with the look the page gives it, and only the part that is needed.
  function drawing(up, el, r, s) {
    const from = [el, ...el.querySelectorAll('*')], { turn } = up;
    if ((left -= from.length) < 0 || dry) return;
    const seen = turn ? r : up.seen;
    for (const x of el.querySelectorAll('text')) if (x.textContent.trim() && meet(x.getBoundingClientRect(), seen)) hear(x, x.textContent.trim(), x.getBoundingClientRect(), 0);
    const copy = el.cloneNode(true), to = [copy, ...copy.querySelectorAll('*')];
    let all = r;
    from.forEach((x, i) => {
      const t = style(x), over = i && style(x.parentNode);   // what it is only handed down stays open: a marker in a plot gets its color where it is used
      const names = HANDED.filter(name => !over || x.hasAttribute(name) || t.getPropertyValue(name) !== over.getPropertyValue(name)).concat(OWN);
      let css = names.map(name => name + ':' + t.getPropertyValue(name)).join(';');
      if (i && t.transform !== 'none') css += ';transform:' + t.transform + ';transform-origin:' + t.transformOrigin + ';transform-box:' + t.transformBox;
      to[i].setAttribute('style', css);
      const at = i && !turn && s.overflowX === 'visible' && x.getBoundingClientRect();
      if (at && at.width + at.height) all = join(all, grown(at, 12));
    });
    to[0].style.opacity = 1;                                 // it fades with its box
    copy.querySelectorAll('foreignObject, script, style' + (mute(up) ? ', text' : '')).forEach(x => x.remove());
    const part = meet(all, seen), box = el.viewBox.baseVal, fit = el.preserveAspectRatio.baseVal;
    const v = box?.width ? box : { x: 0, y: 0, width: el.clientWidth || r.width, height: el.clientHeight || r.height };
    let [sx, sy] = [r.width / v.width, r.height / v.height];
    if (!part || !(sx && sy)) return;
    if (fit.align > 1 && box?.width) sx = sy = Math[fit.meetOrSlice === 2 ? 'max' : 'min'](sx, sy);
    const x = r.left + (r.width - v.width * sx) * ((fit.align - 2) % 3) / 2, y = r.top + (r.height - v.height * sy) * Math.floor((fit.align - 2) / 3) / 2;
    const [w, h] = [part.right - part.left, part.bottom - part.top];
    for (const [name, value] of Object.entries({ xmlns: 'http://www.w3.org/2000/svg', width: w * scale, height: h * scale, preserveAspectRatio: 'none',
      viewBox: [v.x + (part.left - x) / sx, v.y + (part.top - y) / sy, w / sx, h / sy].join(' ') })) copy.setAttribute(name, value);
    const url = URL.createObjectURL(new Blob([new XMLSerializer().serializeToString(copy)], { type: 'image/svg+xml' })), img = new Image();
    let ok = false;
    waits.push(new Promise(done => { img.onload = () => done(ok = true); img.onerror = done; img.src = url; }).finally(() => URL.revokeObjectURL(url)));
    put(up, part, () => ok ? c.drawImage(img, part.left, part.top, w, h) : said(part, 'This drawing cannot be pictured'));
  }

  // ---- From the outside in ----
  const APART = /(?:^|, )(?:transform|opacity|translate|scale|rotate|filter|perspective)/;
  // The lines of a cell in a table that shows each line once, on the edge: those that the next one, or the one below, has as well.
  function shared(cell, s) {
    const below = cell.closest('table').rows[cell.parentNode.rowIndex + cell.rowSpan]?.cells[cell.cellIndex], has = (x, side) => x && style(x)['border' + side + 'Style'] !== 'none' && px(style(x), 'border' + side + 'Width');
    return (has(cell.nextElementSibling, 'Left') ? 'Right ' : '') + (has(below, 'Top') ? 'Bottom' : '');
  }
  // What lies behind an open window or behind glass is out of focus. Where a canvas has no filters it is made small and large again.
  function soften(r, blur, path) {
    if ('filter' in c) {
      c.save();
      c.clip(path);
      c.filter = `blur(${blur * scale}px)`;
      c.drawImage(canvas, crop.left, crop.top, crop.right - crop.left, crop.bottom - crop.top);
      c.restore();
      return;
    }
    const far = Math.max(1, 2 * blur * scale), small = document.createElement('canvas'), to = small.getContext('2d'), [w, h] = [(r.right - r.left) * scale, (r.bottom - r.top) * scale];
    small.width = Math.max(1, Math.ceil(w / far));
    small.height = Math.max(1, Math.ceil(h / far));
    to.imageSmoothingQuality = 'high';
    to.drawImage(canvas, (r.left - crop.left) * scale, (r.top - crop.top) * scale, w, h, 0, 0, small.width, small.height);
    c.save();
    c.clip(path);
    c.drawImage(small, r.left, r.top, r.right - r.left, r.bottom - r.top);
    c.restore();
  }
  // How a box lies: its size against the page, and how it is turned, mirrored or slanted besides. What turns in space, as a card
  // with two sides, does so together with the box around it, up to one that is flat.
  function lie(up, s, space) {
    const own = new DOMMatrix(), [, axis, angle] = /(?:([xy]) )?(-?[\d.]+)deg/.exec(s.rotate) || [], [x, y = x] = (s.scale || '').match(/[\d.]+/g) || [];
    if (angle) own.rotateAxisAngleSelf(+(axis === 'x'), +(axis === 'y'), +!axis, +angle);
    if (x) own.scaleSelf(+x, +y);
    if (s.transform !== 'none') own.multiplySelf(new DOMMatrix(s.transform));
    const above = up.base.multiply(up.deep), base = space ? up.base : new DOMMatrix([above.a, above.b, above.c, above.d, 0, 0]), deep = space ? up.deep.multiply(own) : own;
    const m = base.multiply(deep), k = Math.sqrt(Math.abs(m.a * m.d - m.b * m.c)), turn = [m.a, m.b, m.c, m.d].map(v => v / k);
    return { base, deep, k, turn: turn.reduce((sum, v, i) => sum + Math.abs(v - (i % 3 ? 0 : 1)), 0) < .004 ? null : turn };
  }
  const inner = node => [...(node.shadowRoot ? node.shadowRoot.childNodes : node.localName === 'slot' ? node.assignedNodes({ flatten: true })
    : node.localName === 'details' && !node.open ? node.querySelectorAll(':scope > summary') : node.childNodes)];
  function read(node, up) {
    if (node.nodeType === 3) return write(node, up);
    if (node.nodeType !== 1 || (skip && node.matches(skip)) || --left < 0) return;
    const s = style(node), name = node.localName;
    if (s.display === 'none' || !Number(s.opacity) || (s.position === 'absolute' && s.clip !== 'auto') || /^inset\((?:50|100)%/.test(s.clipPath)) return;
    const r = node.getBoundingClientRect(), above = up.rooted && node.matches(':modal, :popover-open');
    // It lies in the clips of the box it is placed in.
    const from = above ? up.top : s.position === 'absolute' ? up.holder : s.position === 'fixed' ? up.screen : up;
    if (s.position === 'static' && !/^(?:inline|contents)$/.test(s.display) && r.width && r.height && !meet(r, grown(from.seen, 300))) return;       // far away in a long list
    const rule = cover ? cover(node, up.rule) : null;
    if (rule === false) return;
    const t = { ...up, s, rule, seen: from.seen, clips: from.clips, rooted: true, quiet: up.quiet || !!unsaid && node.matches(unsaid) };
    if (s.display === 'contents') {                          // it has no box of its own: one that is covered is a plate around what is in it, and that is not read
      if (typeof rule !== 'string') return inner(node).forEach(kid => read(kid, t));
      const all = document.createRange();
      all.selectNodeContents(node);
      return s.visibility === 'visible' ? plain(t, rule, all.getBoundingClientRect()) : undefined;
    }
    const lifted = s.position !== 'static' || (up.grid && s.zIndex !== 'auto'), veiled = (s.maskImage || 'none') !== 'none', glass = s.backdropFilter || s.webkitBackdropFilter || 'none', space = up.s.transformStyle === 'preserve-3d';
    const moves = [s.transform, s.scale, s.rotate, s.translate].some(x => x && x !== 'none') && (s.display !== 'inline' || /^(?:img|svg|canvas|video|input|button|select|textarea)$/.test(name));
    const apart = above || s.opacity < 1 || moves || veiled || glass !== 'none' || s.filter !== 'none' || s.mixBlendMode !== 'normal' || (lifted && s.zIndex !== 'auto') || /fixed|sticky/.test(s.position) ||
      s.isolation === 'isolate' || /paint|layout|strict|content/.test(s.contain) || APART.test(s.willChange);
    if (moves) Object.assign(t, lie(up, s, space));
    if (s.zoom > 0 && Number(s.zoom) !== 1) { t.k *= s.zoom; t.base = t.base.scale(s.zoom); }
    if (!t.k || (s.backfaceVisibility === 'hidden' && (moves || space) && t.deep.m33 < 0)) return;      // on its edge, or only its back is to be seen
    t.grid = /flex|grid/.test(s.display);
    if (lifted || apart) {
      t.layer = layer(parseInt(s.zIndex) || 0, Number(s.opacity));
      (above ? up.top : up.stack).kids.push(t.layer);
      if (above) t.layer.node = node;
      if (apart) t.stack = t.layer;
      if (veiled && !dry) t.layer.mask = tiles(s, r, up.k, 'mask');
      if (s.mixBlendMode !== 'normal') t.layer.blend = s.mixBlendMode;
    }
    const filters = 'filter' in c, hazy = s.filter.includes('blur(');      // Safari knows none on a canvas: there only the shadows are painted
    if (typeof rule === 'string' || (hazy && (cover || !filters))) return s.visibility === 'visible' ? plain(t, rule || '', r) : undefined;
    if (s.webkitBackgroundClip === 'text' && !dry) {
      const it = art(commas(s.backgroundImage)[0]), ink = it.fill?.(r, t.k);
      t.ink = ink?.unit ? it.tone : ink || s.backgroundColor;
    }
    t.line = lined(s) || t.line;
    const { k } = t, clips = !/^visible/.test(s.overflowX) && s.display !== 'inline' && name !== 'svg', shown = s.visibility === 'visible' && !!meet(r, t.seen), fence = cutting(s.clipPath, r, k);
    if (fence.length) t.clips = [...t.clips, ...fence];
    if (s.filter !== 'none') {
      const SHADOW = /drop-shadow\(([a-z-]+\([^)]*\)|\S+) (-?[\d.]+)px (-?[\d.]+)px (?:([\d.]+)px)?\)/g;      // its blur counts twice that of a box
      if (!fence.length) t.layer.casts = [...s.filter.matchAll(SHADOW)].map(([, color, x, y, blur = 0]) => [color, x * k, y * k, 2 * blur * k]);
      if (filters) t.layer.filter = s.filter.replace(SHADOW, '').replace(/([\d.]+)px/g, (_, n) => n * k * scale + 'px').trim();
    }
    const corner = b => ({ x: b.left + px(s, 'borderLeftWidth') * k, y: b.top + px(s, 'borderTopWidth') * k });
    // The box itself. One that is turned is painted upright, and turned as a whole.
    const paint = run => {
      if (!t.turn) return run(t, r);
      const [x, y] = mid(r), [w, h] = [[node.offsetWidth, s.width, r.width], [node.offsetHeight, s.height, r.height]].map(([a, b, c]) => a ? a * k : parseFloat(b) * k || c), box = { left: x - w / 2, top: y - h / 2, right: x + w / 2, bottom: y + h / 2, width: w, height: h };
      const own = { ...t, layer: layer(0), clips: [], seen: grown(crop, 2000), holder: lifted || moves ? corner(box) : t.holder };
      own.stack = own.layer;
      const got = run(own, box);
      if (own.layer.area || own.layer.kids.length) put(t, grown(r, 60 * k), () => spun(box, t.turn, () => show(own.layer)));
      if (!got) return null;
      const [a, b, d, e] = t.turn, path = new Path2D();
      path.addPath(got, new DOMMatrix([a, b, d, e, x - a * x - d * y, y - b * x - e * y]));
      return path;
    };
    let within = null, hole = null;
    if (shown) {
      const dim = above && node.matches(':modal') && getComputedStyle(node, '::backdrop'), { seen } = up.top, blur = dim && /blur\(([\d.]+)px/.exec(dim.backdropFilter || '')?.[1];
      if (dim && dim.display !== 'none') put({ ...t, clips: up.top.clips }, seen, () => {
        if (blur) soften(seen, blur, shape(seen, even(0)));
        c.fillStyle = dim.backgroundColor;
        c.fillRect(seen.left, seen.top, seen.right - seen.left, seen.bottom - seen.top);
      });
      const mist = /blur\(([\d.]+)px/.exec(glass)?.[1], bare = node === spread || (s.appearance !== 'none' && (node.type === 'range' || /^(?:progress|meter)$/.test(name)));
      if (mist && !t.turn && !dry) put(t, r, () => soften(r, mist * k, shape(r, rounding(s, r, k))));
      if (s.borderCollapse === 'collapse' && node.cellIndex >= 0 && !t.turn) {
        const half = name => px(s, 'border' + name + 'Width') * k / 2;
        within = plate(t, s, { left: r.left - half('Left'), top: r.top - half('Top'), right: r.right + half('Right'), bottom: r.bottom + half('Bottom') }, k, false, shared(node, s));
      } else if (s.display === 'inline' && !t.turn) for (const one of node.getClientRects()) within = plate(t, s, one, k, bare);
      else within = paint((to, box) => hole = plate(to, s, box, k, bare));
    }
    if (lifted || apart) t.layer.own = t.layer.ops.length;
    if (shown && s.display === 'list-item') paint((to, box) => bullet(to, node, s, box, k));
    const room = clips ? { seen: meet(t.seen, r), clips: within ? [...t.clips, within] : t.clips } : { seen: t.seen, clips: t.clips };
    if (!room.seen) return;
    Object.assign(t, room);
    Object.assign(room, corner(r));
    if (lifted || moves) t.holder = room;
    if (moves || s.filter !== 'none') t.screen = room;
    if (clips) {
      const right = r.right - px(s, 'borderRightWidth', 'paddingRight') * k, all = document.createRange(), rows = !/^none|^$/.test(s.webkitLineClamp || '') && node.scrollHeight > node.clientHeight + 1;
      if (!rows && s.textOverflow === 'ellipsis' && !t.grid) all.selectNodeContents(node);
      const f = !dry && (rows || all.getBoundingClientRect().right > right + .02) && font(s, k);
      t.cut = f ? { right, f, dots: right - wide('…'), rows: rows && r.bottom - px(s, 'borderBottomWidth', 'paddingBottom') * k } : null;
    }
    const pane = within && !clips ? { ...t, clips: [...t.clips, within] } : t, [nw, nh] = name === 'canvas' ? [node.width, node.height] : [node.naturalWidth, node.naturalHeight];
    if (within) paint((to, box) => extra(to, node, '::before', s, box));
    if (name === 'svg') {                                    // a drawing begins at a whole pixel, and keeps its size
      if (shown) paint((to, box) => { const at = sharp(to, box); drawing(to, node, core(grown(box, 0, at.left - box.left, at.top - box.top), s, k), s); });
    } else if (name === 'canvas' || name === 'img') { if (shown && nw && nh) paint((to, box) => image(t.turn ? { ...to, clips: [hole] } : pane, node, core(box, s, k), s, nw, nh)); }
    else if (name === 'video') put(t, r, () => said(r, 'A video cannot be pictured'));
    else if (name === 'select') { if (shown && !(node.size > 1)) paint((to, box) => label(to, node.selectedOptions[0]?.label || '', s, box, k)); }
    else if (name === 'input' || name === 'textarea') { if (shown) paint((to, box) => field(to, node, s, box, k)); }
    else if (name === 'progress' || name === 'meter') { if (shown) paint((to, box) => gauge(to, node, s, box, k)); }
    else if (name === 'iframe') {
      if (shown && !dry) {
        let got = null;
        if (frame) waits.push(Promise.resolve(frame(node, r)).then(x => {
          got = x;
          if (x?.quote) heard.push({ node, text: x.quote, a: 0, b: 0, y: 0, px: 0 });
        }));
        put(pane, r, () => got ? c.drawImage(got.canvas, got.left, got.top, got.width, got.height) : said(r, 'This widget cannot be pictured'));
      }
    } else if (node.isContentEditable) {                     // a field as well
      const f = font(s, k), x = r.left + px(s, 'borderLeftWidth', 'paddingLeft') * k;
      if (fields && shown && !mute(t) && node.textContent.trim()) typed(t, x, r.top + px(s, 'borderTopWidth', 'paddingTop') * k, x + wide(TYPED) + 16 * k, (parseFloat(s.lineHeight) || 1.25 * parseFloat(s.fontSize)) * k, f);
    } else if (!/^(?:script|style|noscript|template)$/.test(name)) for (const kid of inner(node)) read(kid, t);
    if (t.cut?.last && !t.cut.past && t.cut !== up.cut) letter(t, '…', ...t.cut.last, t.cut.f);
    if (within) paint((to, box) => extra(to, node, '::after', s, box));
    const rim = shown && s.outlineStyle !== 'none' && !through(s.outlineColor) && Math.max(s.outlineStyle === 'auto' ? 2 : 0, parseFloat(s.outlineWidth)) * k, off = rim && parseFloat(s.outlineOffset) * k + rim / 2;
    if (rim && !t.turn) put({ ...t, clips: from.clips }, grown(r, off + rim), () => {
      c.strokeStyle = s.outlineColor;
      c.lineWidth = rim;
      c.stroke(shape(grown(r, off), rounding(s, r, k).map(({ x, y }) => ({ x: x && Math.max(0, x + off), y: y && Math.max(0, y + off) }))));
    });
    if (name === 'svg') for (const kid of node.querySelectorAll('foreignObject > *')) read(kid, { ...t, k: r.width / (node.viewBox.baseVal?.width || r.width) });
  }

  // Windows above the page lie as they were opened, and only the browser knows that order. It is asked where two of them meet.
  function piled(kids) {
    const box = new Map(kids.map(({ node }) => [node, node.getBoundingClientRect()])), rest = [...kids], out = [];
    const over = ({ node: a }, { node: b }) => {
      const both = meet(box.get(a), box.get(b)), r = both && meet(both, crop);
      if (!r) return false;
      const hits = document.elementsFromPoint(...mid(r)), [i, j] = [a, b].map(x => hits.findIndex(hit => x.contains(hit)));
      return i >= 0 && i < j;
    };
    while (rest.length) out.push(...rest.splice(Math.max(0, rest.findIndex(x => !rest.some(y => over(x, y)))), 1));
    return out;
  }

  // A drawing surface is read right after its page has drawn it.
  const drawn = !dry && roots.some(({ el }) => [...el.querySelectorAll('canvas')].some(x => x.width && x.height && meet(x.getBoundingClientRect(), crop)));
  if (drawn) await new Promise(done => { const late = setTimeout(done, 200); requestAnimationFrame(() => { clearTimeout(late); done(); }); });
  const list = [];
  for (const { el, part = crop } of roots) {
    const seen = meet(part, crop);
    if (!seen) continue;
    const out = el.parentElement, k = out?.offsetWidth ? out.getBoundingClientRect().width / out.offsetWidth : 1, near = Math.abs(k - 1) < .02 ? 1 : k;      // the board's magnifier
    const stack = layer(0), room = { seen, clips: [shape(seen, even(0))], x: 0, y: 0 }, top = { ...room, kids: [] };
    const up = { ...room, s: style(out || el), k: near, turn: null, base: new DOMMatrix([near, 0, 0, near, 0, 0]), deep: new DOMMatrix(), line: null, ink: null, cut: null, layer: stack, stack, top, holder: room, screen: room, grid: !!out && /flex|grid/.test(style(out).display) };
    if (el === document.documentElement) {                  // the ground of a whole page can come from its body, and starts anew below it
      const r = el.getBoundingClientRect();
      spread = [el, document.body].find(x => x && (!through(style(x).backgroundColor) || style(x).backgroundImage !== 'none'));
      if (spread && !dry) {
        const { backgroundColor: fill } = style(spread), above = tiles(style(spread), r, 1, 'background', true);
        put(up, seen, () => {
          c.fillStyle = fill;
          c.fillRect(seen.left, seen.top, seen.right - seen.left, seen.bottom - seen.top);
          for (const lay of above) lay();
        });
        stack.own = stack.ops.length;
      }
    }
    read(el, up);
    list.push(stack, ...piled(top.kids));
  }
  if (left < 0) throw new Error('too large');
  if (dry) return null;
  await Promise.race([Promise.all(waits), new Promise(done => setTimeout(done, 3000))]);       // a file that never comes is left out

  canvas.width = width;
  canvas.height = height;
  c.scale(scale, scale);
  c.translate(-crop.left, -crop.top);
  c.fillStyle = base;
  c.fillRect(crop.left, crop.top, crop.right - crop.left, crop.bottom - crop.top);
  document.documentElement.append(shelf);
  try { for (const stack of list) show(stack); } finally { canvas.remove(); shelf.remove(); }
  return { canvas, quote: words() };
};
