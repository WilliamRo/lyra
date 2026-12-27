// =============================================================================
// atrium-runway.js: the figure that moves in the free part of the Owner's header (Tasks #514 and #517).
//
// A widget describes a figure as data: shapes, poses made of points, clips made of poses, and scenes made of clips and props.
// This file checks it (section 1, the same rules as atrium_bar.py), gives it a fingerprint and moves it. One pose turns into
// the next point by point, and a walk goes exactly as far as its steps, so a foot on the ground never slides. How often it
// moves is decided here, not by the widget: most of the time it rests, and then there is one timer and not a single frame.
//
// atrium.js loads this file for the first widget with a figure, gives the figure its room, passes on the pointer and opens
// the card. The clock, the frames and the dice come from outside (env), so a test can run a whole day in a moment.
// =============================================================================
(function (root) {
  'use strict';

  var NS = 'http://www.w3.org/2000/svg';

  // === 1. What a figure may hold ===

  var MAX = { bytes: 131072, clipMs: 20000, sceneMs: 60000, slow: 4, fast: 40, props: 4 };      // a walk, in px a second
  var FILLS = ['ink', 'ink2', 'mark', 'accent', 'ok', 'warn', 'muted', 'under'];
  var MODES = ['auto', 'rest', 'sleep'];
  var LOOPS = ['walk', 'sleep'];                                             // clips that go round; every other clip is played once
  var NAME_RE = /^[a-z][A-Za-z0-9_-]{0,23}$/;                                // never like a number: a browser would put such keys first
  var STEPS = ['play', 'play,times', 'play,go', 'play,times,go', 'go', 'wait', 'turn'];

  function hasOwn(value, key) { return Object.prototype.hasOwnProperty.call(value, key); }

  // How long a clip takes that is played once.
  function clipMs(clip) {
    return [clip.ms, clip.hold || 0].reduce(function (sum, v) {
      return sum + (Array.isArray(v) ? v.reduce(function (n, m) { return n + m; }, 0) : v * clip.poses.length);
    }, 0);
  }

  // say: what atrium.js has for this already: { bad(message, code), only(value, keys, where), clean(text), seen(text), bytes(text) }.
  // Returns the figure in its one stored form (defaults left out, fixed field order, mode and label last) or throws.
  function check(value, where, say) {
    var bad = say.bad, only = say.only;

    function whole(v, low, high, at) {
      if (!Number.isInteger(v) || v < low || v > high) bad(at + ': a whole number from ' + low + ' to ' + high);
      return v;
    }

    function list(v, low, high, at) {
      if (!Array.isArray(v) || v.length < low || v.length > high) bad(at + ': a list of ' + low + ' to ' + high);
      return Array.from(v);
    }

    // Each entry of an object with names, in its own order.
    function named(v, high, at, one) {
      var names = v && typeof v === 'object' && !Array.isArray(v) ? Object.keys(v) : [], out = {};
      if (!names.length || names.length > high) bad(at + ': 1 to ' + high + ', by name');
      names.forEach(function (name) {
        if (!NAME_RE.test(name)) bad(at + ': a name is 1 to 24 letters, digits, - or _, and starts with a small letter');
      });
      names.forEach(function (name) { out[name] = one(v[name], at + '.' + name, name); });
      return out;
    }

    function flag(v, at) {
      if (v != null && [true, false, 0, 1].indexOf(v) === -1) bad(at + ': true or false');
      return !!v;
    }

    function label(v, at, empty) {
      var text = typeof v === 'string' ? say.clean(v) : '', seen = say.seen(text);
      if (Array.from(text).length > 40 || !(seen || (empty && typeof v === 'string'))) bad(at + ': ' + (empty ? 'up' : '1') + ' to 40 characters of text');
      return seen ? text : '';
    }

    function size(v, width, height, at) {
      if (!Array.isArray(v) || v.length !== 2) bad(at + ': width and height in px');
      return [whole(v[0], width[0], width[1], at), whole(v[1], height[0], height[1], at)];
    }

    function hours(v, at) {
      var out = list(v, 2, 2, at).map(function (h) { return whole(h, 0, 23, at); });
      if (out[0] === out[1]) bad(at + ': ends at another hour than it starts');
      return out;
    }

    // Filled outlines, and lines with a width that stay open. No colours but the board's own.
    function shapes(v, high, at) {
      return list(v, 1, high, at).map(function (shape, i) {
        var here = at + '[' + i + ']';
        only(shape, ['fill', 'edge', 'open', 'width'], here);
        if (FILLS.indexOf(shape.fill) === -1) bad(here + '.fill: ' + FILLS.join(', '));
        var edge = flag(shape.edge, here + '.edge'), line = flag(shape.open, here + '.open'), out = { fill: shape.fill };
        if ((edge && line) || (shape.width != null && !line)) bad(here + ': a width goes with open, an edge does not');
        if (edge) out.edge = true;
        if (line) out.open = true;
        if (shape.width != null) out.width = whole(shape.width, 1, 16, here + '.width');      // in steps of the grid; 1 px if left out
        return out;
      });
    }

    // x0, y0, x1, y1, ... in whole steps of the grid, closed or a line from end to end. No point lies outside the box.
    function outline(v, box, points, at, line) {
      var least = line ? 2 : 3;
      if (!Array.isArray(v) || v.length % 2 || v.length < 2 * least || v.length > 80) bad(at + ': ' + least + ' to 40 points as x0, y0, x1, y1');
      if (points && v.length !== points) bad(at + ': as many points as in the first pose');
      return Array.from(v, function (n, i) {
        if (!Number.isInteger(n) || n < 0 || n > box[i % 2]) bad(at + ': whole numbers from 0 to ' + box[0] + ' across and 0 to ' + box[1] + ' down');
        return n;
      });
    }

    // Every pose has the same shapes with the same number of points, so one can turn into the next point by point.
    function poses(v, high, drawn, box, at) {
      var first = null, out = named(v, high, at, function (pose, here) {
        if (!Array.isArray(pose) || pose.length !== drawn.length) bad(here + ': one outline for each shape');
        var kept = Array.from(pose, function (o, i) { return outline(o, box, first && first[i].length, here + '[' + i + ']', drawn[i].open); });
        first = first || kept;
        return kept;
      });
      if (!hasOwn(out, 'rest')) bad(at + ': needs a pose with the name rest');
      return out;
    }

    // Names of poses in the order in which they are shown.
    function posed(v, known, at) {
      var names = list(v, 1, 12, at);
      if (!names.every(function (pose) { return typeof pose === 'string' && hasOwn(known, pose); })) bad(at + ': names of poses');
      return names;
    }

    // One number for all poses of a clip, or a list with one for each.
    function each(v, low, high, count, at) {
      if (!Array.isArray(v)) return whole(v, low, high, at);
      if (v.length !== count) bad(at + ': one number, or one for each pose');
      return Array.from(v, function (n) { return whole(n, low, high, at); });
    }

    function clip(v, at, name) {
      var loop = LOOPS.indexOf(name) !== -1;
      only(v, name === 'walk' ? ['poses', 'ms', 'step'] : loop ? ['poses', 'ms'] : ['poses', 'ms', 'hold'], at);
      var out = { poses: posed(v.poses, fig.poses, at + '.poses') }, count = out.poses.length;
      if (loop) out.ms = whole(v.ms, 300, MAX.clipMs, at + '.ms');           // once round
      else {                                                                 // ms leads to each pose, hold keeps it
        out.ms = each(v.ms, 60, 5000, count, at + '.ms');
        var hold = v.hold == null ? 0 : each(v.hold, 0, 10000, count, at + '.hold');
        if (Array.isArray(hold) ? hold.some(Boolean) : hold) out.hold = hold;
        if (clipMs(out) > MAX.clipMs) bad(at + ': up to ' + MAX.clipMs / 1000 + ' seconds');
      }
      if (name === 'walk') {                                                 // the way of one round, so that a foot on the ground stays where it is
        out.step = whole(v.step, 1, 10000, at + '.step');
        if (out.step * 1000 < MAX.slow * grid * out.ms || out.step * 1000 > MAX.fast * grid * out.ms) {
          bad(at + ': goes ' + MAX.slow + ' to ' + MAX.fast + ' px a second');
        }
      }
      return out;
    }

    function played(name, at) {
      if (typeof name !== 'string' || LOOPS.indexOf(name) !== -1 || !hasOwn(clips, name)) bad(at + ': the name of a clip that is played once');
      return name;
    }

    function mode(v, at) {
      if (MODES.indexOf(v) === -1) bad(at + ': auto, rest or sleep');
      if (v === 'sleep' && !hasOwn(clips, 'sleep')) bad(at + ': needs a clip with the name sleep');
      return v;
    }

    // --- Props, and the scenes they come up in (Task #517) ---

    function brushCurve(v, at) {
      return list(v, 2, 2, at).map(function (n) { return whole(n, -100, 100, at); });
    }

    function brush(v, pen, at) {
      only(v, ['shape', 'reach', 'curve', 'aim', 'pressure', 'timing'], at);
      var last = fig.shapes.length - 1, i = whole(v.shape, 0, last, at + '.shape'), count = pen.strokes.length;
      if (fig.shapes[i].open || !pen.ms) bad(at + ': needs a closed shape and timed strokes');
      var out = { shape: i, reach: whole(v.reach, 1, 48, at + '.reach') };
      if (hasOwn(v, 'curve')) out.curve = brushCurve(v.curve, at + '.curve');
      if (v.aim != null) {
        var aim = list(v.aim, 2, 2, at + '.aim').map(function (k) { return whole(k, 0, last, at + '.aim'); });
        if (aim[0] > aim[1] || (aim[0] <= i && i <= aim[1])) bad(at + '.aim: an ordered range excluding the brush');
        out.aim = aim;
      }
      function rows(key, high, limit) {
        var here = at + '.' + key;
        if (v[key] != null) out[key] = list(v[key], count, count, here).map(function (row) {
          return list(row, 2, high, here).map(function (n) { return whole(n, 1, limit, here); });
        });
      }
      rows('pressure', 24, 16);
      rows('timing', 2, 20000);
      return out;
    }

    // A thing beside the figure: drawn like the figure itself, or written stroke by stroke.
    function prop(v, at) {
      var written = !!v && typeof v === 'object' && !Array.isArray(v) && v.strokes != null;
      only(v, written ? ['size', 'fill', 'width', 'strokes', 'ms', 'brush', 'back'] : ['size', 'shapes', 'poses', 'loop', 'back'], at);
      var out = { size: size(v.size, [1, 200], [1, 48], at + '.size') }, box = out.size.map(function (n) { return n * grid; });
      if (written) {
        var pen = { open: true };
        ['fill', 'width'].forEach(function (k) { if (v[k] != null) pen[k] = v[k]; });
        pen = shapes([pen], 1, at + '.pen')[0];
        out.fill = pen.fill;
        if (pen.width) out.width = pen.width;
        out.strokes = list(v.strokes, 1, 80, at + '.strokes').map(function (s, i) { return outline(s, box, 0, at + '.strokes[' + i + ']', true); });
        if (v.ms != null) out.ms = whole(v.ms, 200, MAX.clipMs, at + '.ms');       // all at once if left out
        if (v.brush != null) out.brush = brush(v.brush, out, at + '.brush');
      } else {
        out.shapes = shapes(v.shapes, 8, at + '.shapes');
        out.poses = poses(v.poses, 12, out.shapes, box, at + '.poses');
        if (v.loop != null) {
          only(v.loop, ['poses', 'ms'], at + '.loop');
          out.loop = { poses: posed(v.loop.poses, out.poses, at + '.loop.poses'), ms: whole(v.loop.ms, 100, MAX.clipMs, at + '.loop.ms') };
        }
      }
      if (flag(v.back, at + '.back')) out.back = true;                       // behind the figure
      return out;
    }

    // What becomes of a prop in a step: a way with places in it, one of its poses, or null when it leaves.
    function way(v, thing, there, at) {
      if (v == null || typeof v === 'string') {
        if (!there) bad(at + ': is not out yet, so it needs a place');
        if (v != null && !hasOwn(thing.poses || {}, v)) bad(at + ': the name of one of its poses');
        return v == null ? null : v;
      }
      return list(v, 1, 16, at).map(function (to, i) {
        var here = at + '[' + i + ']', fresh = !there && !i;
        if (!Array.isArray(to) || !(fresh ? to.length === 2 : to.length === 3 || to.length === 4)) {
          bad(here + (fresh ? ': x and y where it comes up' : ': x, y, ms and perhaps degrees'));
        }
        return Array.from(to, function (n, k) { return whole(n, [-400, -48, 50, -3600][k], [800, 60, 10000, 3600][k], here); });
      });
    }

    // One step of a scene. took: the ms so far; a walk counts as none.
    function step(v, at, out, took) {
      only(v, ['play', 'times', 'go', 'wait', 'turn', 'props'], at);
      var has = ['play', 'times', 'go', 'wait', 'turn'].filter(function (k) { return v[k] != null; }), kept = {};
      if (STEPS.indexOf(has.join()) === -1) bad(at + ': play (perhaps with times and go), go, wait or turn');
      if (has[0] === 'play') {
        kept.play = played(v.play, at + '.play');
        var times = v.times == null ? 1 : whole(v.times, 1, 20, at + '.times');
        if (times > 1) kept.times = times;
        if (v.go != null && whole(v.go, -200, 400, at + '.go')) kept.go = v.go;    // it gets so far meanwhile, at an even pace
        took.ms += times * clipMs(clips[kept.play]);
      } else if (has[0] === 'go') {
        if (!hasOwn(clips, 'walk')) bad(at + '.go: needs a clip with the name walk');
        kept.go = whole(v.go, 1, 400, at + '.go');
      } else if (has[0] === 'wait') took.ms += kept.wait = whole(v.wait, 50, 10000, at + '.wait');
      else kept.turn = flag(v.turn, at + '.turn') || bad(at + '.turn: true');
      if (v.props != null) {
        kept.props = named(v.props, MAX.props, at + '.props', function (to, here, name) {
          if (!hasOwn(things, name)) bad(here + ': the name of a prop');
          var where = way(to, things[name], out.has(name), here);
          if (where === null) out.delete(name);
          else out.add(name);
          return where;
        });
        if (out.size > MAX.props) bad(at + '.props: up to ' + MAX.props + ' at a time');
      }
      return kept;
    }

    // Something that happens now and then instead of a walk.
    function scene(v, at) {
      only(v, ['text', 'often', 'hours', 'room', 'steps'], at);
      var out = {}, there = new Set(), took = { ms: 0 };
      if (v.text != null) out.text = label(v.text, at + '.text');
      if (v.often != null && whole(v.often, 1, 5, at + '.often') !== 3) out.often = v.often;
      if (v.hours != null) out.hours = hours(v.hours, at + '.hours');
      if (v.room != null) out.room = list(v.room, 2, 2, at + '.room').map(function (n) { return whole(n, 0, 400, at + '.room'); });   // px that have to be free behind the figure and in front of it
      out.steps = list(v.steps, 1, 12, at + '.steps').map(function (s, i) { return step(s, at + '.steps[' + i + ']', there, took); });
      if (took.ms > MAX.sceneMs) bad(at + ': up to ' + MAX.sceneMs / 1000 + ' seconds');
      return out;
    }

    // A button of the figure's card: play a clip once, walk to the far end, play one of some scenes, or turn a mode on and off
    // again. pose, and prop with at, say what is drawn on it.
    function action(v, at) {
      only(v, ['text', 'play', 'go', 'mode', 'off', 'scene', 'pose', 'prop', 'at'], at);
      var kind = ['play', 'go', 'mode', 'scene'].filter(function (k) { return v[k] != null; });
      if (kind.length !== 1) bad(at + ': one of play, go, mode and scene');
      var out = { text: label(v.text, at + '.text') };
      if (kind[0] === 'play') out.play = played(v.play, at + '.play');
      else if (kind[0] === 'go') {
        if (v.go !== 'far' || !hasOwn(clips, 'walk')) bad(at + '.go: far, with a clip with the name walk');
        out.go = 'far';
      } else if (kind[0] === 'scene') {
        var names = Array.isArray(v.scene) ? list(v.scene, 1, 48, at + '.scene') : [v.scene];
        if (!names.every(function (name) { return typeof name === 'string' && hasOwn(scenes, name); })) bad(at + '.scene: the name of a scene, or a list of them');
        out.scene = Array.isArray(v.scene) ? names : v.scene;
      } else {
        out.mode = mode(v.mode, at + '.mode');
        if (out.mode === 'auto') bad(at + '.mode: rest or sleep');
        out.off = label(v.off, at + '.off');
      }
      if (kind[0] !== 'mode' && v.off != null) bad(at + ': off goes with mode');
      if (v.pose != null) out.pose = posed([v.pose], fig.poses, at + '.pose')[0];
      if ((v.prop == null) !== (v.at == null)) bad(at + ': prop goes with at');
      if (v.prop != null) {
        if (typeof v.prop !== 'string' || !hasOwn(things, v.prop)) bad(at + '.prop: the name of a prop');
        out.prop = v.prop;
        var spot = list(v.at, 2, 2, at + '.at');
        out.at = [whole(spot[0], -64, 64, at + '.at'), whole(spot[1], -48, 48, at + '.at')];
      }
      return out;
    }

    // --- The figure ---

    only(value, ['size', 'grid', 'shapes', 'poses', 'clips', 'idle', 'night', 'props', 'curve', 'scenes', 'actions', 'mode', 'label'], where);
    var fig = { size: size(value.size, [8, 64], [8, 36], where + '.size') }, clips = {}, things = {}, scenes = {};
    var grid = value.grid == null ? 1 : whole(value.grid, 1, 8, where + '.grid');
    if (grid > 1) fig.grid = grid;                                           // so many steps in one px
    fig.shapes = shapes(value.shapes, 24, where + '.shapes');
    fig.poses = poses(value.poses, 160, fig.shapes, fig.size.map(function (n) { return n * grid; }), where + '.poses');
    if (value.clips != null) clips = fig.clips = named(value.clips, 96, where + '.clips', clip);
    if (value.idle != null) {                                                // a name that is there twice comes up twice as often
      fig.idle = list(value.idle, 1, 12, where + '.idle').map(function (name) { return played(name, where + '.idle'); });
    }
    if (value.night != null) {
      if (!hasOwn(clips, 'sleep')) bad(where + '.night: needs a clip with the name sleep');
      fig.night = hours(value.night, where + '.night');
    }
    if (value.props != null) things = fig.props = named(value.props, 96, where + '.props', prop);
    if (hasOwn(value, 'curve')) {
      if (!Object.keys(things).some(function (name) { return things[name].brush; })) bad(where + '.curve: needs a brush');
      fig.curve = brushCurve(value.curve, where + '.curve');
    }
    if (value.scenes != null) scenes = fig.scenes = named(value.scenes, 96, where + '.scenes', scene);
    if (value.actions != null) {
      fig.actions = list(value.actions, 1, 4, where + '.actions').map(function (a, i) { return action(a, where + '.actions[' + i + ']'); });
    }
    if (say.bytes(JSON.stringify(fig)).length > MAX.bytes) bad('A runway holds up to 128 KB.', 'too_large');
    if (value.mode != null && mode(value.mode, where + '.mode') !== 'auto') fig.mode = value.mode;
    if (value.label != null && label(value.label, where + '.label', true)) fig.label = label(value.label, where + '.label', true);
    return fig;
  }

  // The SHA-256 of some bytes as hex. The browser has one of its own, but only on https pages and only as a promise.
  function sha256(bytes) {
    if (!sha256.k) {                                                         // from the roots of the first 64 primes
      sha256.k = [];
      sha256.h = [];
      for (var n = 2; sha256.k.length < 64; n++) {
        for (var f = 2; f * f <= n && n % f; f++) { /* is it a prime? */ }
        if (f * f <= n) continue;
        if (sha256.h.length < 8) sha256.h.push(Math.sqrt(n) % 1 * 4294967296 | 0);
        sha256.k.push(Math.cbrt(n) % 1 * 4294967296 | 0);
      }
    }
    var k = sha256.k, h = sha256.h.slice(), w = new Int32Array(64), size = bytes.length, all = new Uint8Array((size + 72 >> 6) << 6);
    all.set(bytes);
    all[size] = 128;
    new DataView(all.buffer).setUint32(all.length - 4, size * 8);
    var turn = function (v, by) { return v >>> by | v << 32 - by; };
    for (var at = 0; at < all.length; at += 64) {
      var s = h.slice();
      for (var i = 0; i < 64; i++) {
        var j = at + i * 4, p = w[i - 15], q = w[i - 2];
        w[i] = i < 16 ? all[j] << 24 | all[j + 1] << 16 | all[j + 2] << 8 | all[j + 3]
          : w[i - 16] + (turn(p, 7) ^ turn(p, 18) ^ p >>> 3) + w[i - 7] + (turn(q, 17) ^ turn(q, 19) ^ q >>> 10);
        var a = s[7] + (turn(s[4], 6) ^ turn(s[4], 11) ^ turn(s[4], 25)) + (s[4] & s[5] ^ ~s[4] & s[6]) + k[i] + w[i];
        var b = (turn(s[0], 2) ^ turn(s[0], 13) ^ turn(s[0], 22)) + (s[0] & s[1] ^ s[0] & s[2] ^ s[1] & s[2]);
        s = [a + b | 0, s[0], s[1], s[2], s[3] + a | 0, s[4], s[5], s[6]];
      }
      h = h.map(function (v, n) { return v + s[n] | 0; });
    }
    return h.map(function (v) { return (v >>> 0).toString(16).padStart(8, '0'); }).join('');
  }

  // === 2. Drawing: the figure, a prop, and what is on a button of the card ===

  // Through the middle of each side, drawn towards the points: a soft closed outline, or a line from its first point to its last.
  function curve(p, a, b, fine, open) {
    var r = function (v) { return Math.round(v * fine) / fine; };
    var d = open ? 'M' + r(p[a]) + ' ' + r(p[a + 1]) : 'M' + r((p[b - 2] + p[a]) / 2) + ' ' + r((p[b - 1] + p[a + 1]) / 2);
    for (var i = open ? a + 2 : a; i < (open ? b - 2 : b); i += 2) {
      var j = i + 2 < b ? i + 2 : a;
      d += 'Q' + r(p[i]) + ' ' + r(p[i + 1]) + ' ' + r((p[i] + p[j]) / 2) + ' ' + r((p[i + 1] + p[j + 1]) / 2);
    }
    return d + (open ? 'L' + r(p[b - 2]) + ' ' + r(p[b - 1]) : 'Z');
  }

  // A sheet for a drawing with a path for each shape, still without points.
  function sheet(doc, box, grid, shapes) {
    var svg = doc.createElementNS(NS, 'svg');
    svg.setAttribute('class', 'atrium-drawn');
    svg.setAttribute('aria-hidden', 'true');
    svg.setAttribute('focusable', 'false');
    svg.setAttribute('viewBox', box.map(function (n) { return n * grid; }).join(' '));
    return { svg: svg, paths: lay(doc, svg, grid, shapes) };
  }

  function lay(doc, svg, grid, shapes) {
    var paths = shapes.map(function (s) {
      var path = doc.createElementNS(NS, 'path');
      path.setAttribute('data-fill', s.fill);
      if (s.open || s.edge) path.setAttribute('stroke-width', String(s.open ? s.width || grid : .7 * grid));
      if (s.open) path.setAttribute('data-open', '');
      if (s.edge) path.setAttribute('data-edge', '');
      return path;
    });
    svg.replaceChildren.apply(svg, paths);
    return paths;
  }

  // The shapes of a drawn prop, or the one pen a written one needs.
  function inks(prop) { return prop.shapes || [{ fill: prop.fill, open: true, width: prop.width }]; }

  function script(strokes, fine) {
    return strokes.map(function (s) { return curve(s, 0, s.length, fine, true); }).join('');
  }

  // The pose a clip is remembered by: the one it keeps longest, and if it keeps none the first that is not simply its rest.
  function telling(clip) {
    var kept = function (i) { return Array.isArray(clip.hold) ? clip.hold[i] : clip.hold || 0; };
    return clip.poses.map(function (pose, i) { return { pose: pose, for: kept(i), rest: pose === 'rest' }; })
      .sort(function (a, b) { return b.for - a.for || a.rest - b.rest; })[0].pose;
  }

  function poseOf(fig, act, on) {
    var clips = fig.clips || {}, first = act.scene && fig.scenes[[].concat(act.scene)[0]].steps.find(function (s) { return s.play; });
    if (on) return clips.wake ? telling(clips.wake) : 'rest';
    if (act.pose) return act.pose;
    if (act.mode) return act.mode === 'sleep' ? clips.sleep.poses[0] : 'rest';
    return act.go ? clips.walk.poses[0] : act.play || first ? telling(clips[act.play || first.play]) : 'rest';
  }

  // What is drawn on a button: the figure in one of its poses, as large as in the header, and a prop if the button names one.
  // The drawing stands on its lower edge and is in the middle by what can be seen of it. on: the button ends its mode.
  function picture(doc, fig, act, on) {
    var grid = fig.grid || 1, tall = 46, prop = !on && act.prop ? fig.props[act.prop] : null, pose = fig.poses[poseOf(fig, act, on)];
    var shift = prop ? [act.at[0] * grid, (fig.size[1] - act.at[1] - prop.size[1]) * grid] : null;
    var lines = prop ? prop.strokes || prop.poses.rest : [], fine = grid > 3 ? 10 : 100;
    var across = [].concat.apply([], pose).filter(function (_n, i) { return i % 2 === 0; });
    lines.forEach(function (o) { o.forEach(function (n, i) { if (i % 2 === 0) across.push(n + shift[0]); }); });
    var left = Math.min.apply(null, across) / grid - 1, wide = Math.ceil(Math.max.apply(null, across) / grid + 1 - left);
    var out = sheet(doc, [left, fig.size[1] - tall, wide, tall], grid, fig.shapes), svg = out.svg;
    out.paths.forEach(function (path, i) { path.setAttribute('d', curve(pose[i], 0, pose[i].length, fine, fig.shapes[i].open)); });
    if (prop) {
      var g = doc.createElementNS(NS, 'g');
      g.setAttribute('transform', 'translate(' + shift.join(' ') + ')');
      lay(doc, g, grid, inks(prop)).forEach(function (path, i) {
        path.setAttribute('d', prop.strokes ? script(prop.strokes, fine) : curve(lines[i], 0, lines[i].length, fine, prop.shapes[i].open));
      });
      if (prop.back) svg.insertBefore(g, svg.firstChild);
      else svg.appendChild(g);
    }
    svg.setAttribute('width', String(wide));
    svg.setAttribute('height', String(tall));
    svg.setAttribute('preserveAspectRatio', 'xMidYMax meet');
    return svg;
  }

  // Two edges of a brush mark, in grid units. A nearly stationary nib has no direction yet.
  function ribbon(line) {
    var left = [], right = [];
    function pair(x, y) { return x.toFixed(2) + ' ' + y.toFixed(2); }
    line.forEach(function (p, i) {
      var a = line[i - 1] || p, b = line[i + 1] || p, dx = b[0] - a[0], dy = b[1] - a[1];
      var r = p[2] / (2 * (Math.hypot(dx, dy) || 1));
      left.push(pair(p[0] - dy * r, p[1] + dx * r));
      right.push(pair(p[0] + dy * r, p[1] - dx * r));
    });
    return left.length < 2 ? '' : 'M' + left.concat(right.reverse()).join('L') + 'Z';
  }

  // Trace each polyline and its pressure samples on the same distance axis. Cache the finished
  // strokes once. On every frame only the unfinished one needs a new outline.
  function brushTrack(prop, grid, fine) {
    var brush = prop.brush, total = 0, completed = '', next = 0;
    function ink(line) {
      if (brush.pressure) return ribbon(line);
      if (line.length < 2) return '';
      var points = [];
      line.forEach(function (v) { points.push(v[0], v[1]); });
      return curve(points, 0, points.length, fine, true);
    }
    var strokes = prop.strokes.map(function (s, i) {
      var length = 0, distances = [0], widths = brush.pressure ? brush.pressure[i] : [prop.width || grid, prop.width || grid];
      for (var j = 2; j < s.length; j += 2) {
        length += Math.hypot(s[j] - s[j - 2], s[j + 1] - s[j - 1]);
        distances.push(length);
      }
      function sample(u) {
        var at = u * length, k = 1, v = u * (widths.length - 1), n = Math.min(widths.length - 2, Math.floor(v));
        while (k + 1 < distances.length && distances[k] < at) k++;
        var t = (at - distances[k - 1]) / (distances[k] - distances[k - 1] || 1);
        function xy(a) { return s[a - 2] + (s[a] - s[a - 2]) * t; }
        return [xy(2 * k), xy(2 * k + 1), widths[n] + (widths[n + 1] - widths[n]) * (v - n)];
      }
      var fractions = distances.map(function (d) { return d / (length || 1); });
      if (brush.pressure) {
        widths.forEach(function (_, k) { fractions.push(k / (widths.length - 1)); });
        fractions = Array.from(new Set(fractions)).sort(function (a, b) { return a - b; });
      }
      var points = fractions.map(sample), time = brush.timing ? brush.timing[i] : [length || 1, 12 * grid], start = total;
      total += time[0] + time[1];
      return { from: start, end: start + time[0], till: total, points: points, full: ink(points),
        trace: function (u) {
          var p = sample(u), line = points.filter(function (_, k) { return fractions[k] < u; });
          return { tip: p, path: ink(line.concat([p])) };
        } };
    });
    return function (share) {
      // Approach the first stroke from the authored pose without a snap.
      var lead = Math.min(.05, 180 / prop.ms);
      if (share < lead) return { tip: strokes[0].points[0], path: '', weight: ease(share / lead) };
      var t = Math.min(1, (share - lead) / (1 - lead)) * total;
      if (next && t < strokes[next - 1].end) { completed = ''; next = 0; }
      while (next < strokes.length && t >= strokes[next].end) completed += strokes[next++].full;
      var here = strokes[next], last = strokes[next - 1];
      if (here && t >= here.from) {
        var fraction = (t - here.from) / (here.end - here.from);
        var part = here.trace(brush.timing ? ease(fraction) : fraction);
        return { tip: part.tip, path: completed + part.path };
      }
      // Between two strokes lift the nib without depositing any ink.
      var a = last.points[last.points.length - 1], b = here ? here.points[0] : a;
      var u = ease((t - last.end) / (last.till - last.end));
      var lift = here ? 3 * grid * Math.sin(Math.PI * u) : 0;
      return { path: completed, tip: [a[0] + u * (b[0] - a[0]), a[1] + u * (b[1] - a[1]) - lift], weight: here ? 1 : 1 - u };
    };
  }

  // === 3. The way of a prop ===

  // How fast a value changes at each of its points, coming in and going out. The way is smooth, never swings past a point where
  // it turns round, and ends softly. What comes down to the ground bounces off it: there a fall ends and a leap begins.
  function speeds(v, when, falls) {
    return v.map(function (at, i) {
      var into = i ? (at - v[i - 1]) / (when[i] - when[i - 1]) : 0, out = i + 1 < v.length ? (v[i + 1] - at) / (when[i + 1] - when[i]) : 0;
      if (falls && at === 0 && into <= 0 && out >= 0) return [2 * into, 2 * out];
      if (!i) return [0, 1.5 * out];
      if (into * out <= 0) return [0, 0];
      var even = (v[i + 1] - v[i - 1]) / (when[i + 1] - when[i - 1]), most = 3 * Math.min(Math.abs(into), Math.abs(out));
      even = Math.max(-most, Math.min(most, even));
      return [even, even];
    });
  }

  // from: [x, y, degrees] at the time t. path: more of them, each with the ms it takes to get there.
  function trip(from, path, t) {
    var at = [from], when = [t];
    path.forEach(function (to) {
      when.push(when[when.length - 1] + to[2]);
      at.push([to[0], to[1], to.length > 3 ? to[3] : at[at.length - 1][2]]);
    });
    var pace = [0, 1, 2].map(function (k) { return speeds(at.map(function (p) { return p[k]; }), when, k === 1); });
    return {
      till: when[when.length - 1],
      at: function (now) {
        var i = 0;
        while (i + 2 < when.length && when[i + 1] <= now) i += 1;
        var ms = when[i + 1] - when[i], s = Math.min(1, Math.max(0, (now - when[i]) / ms)), s2 = s * s, s3 = s2 * s;
        return at[i].map(function (a, k) {
          return a + (at[i + 1][k] - a) * (3 * s2 - 2 * s3) + pace[k][i][1] * ms * (s3 - 2 * s2 + s) + pace[k][i + 1][0] * ms * (s3 - s2);
        });
      },
    };
  }

  // === 4. The figure in the header ===

  var FRAME_MS = 15;                             // at most 60 drawings a second, on fast screens too
  var BREATH_MS = 240;                           // asleep: about four a second
  var SPEED_UP = 40, SLOW_DOWN = 60;             // px/s in one second
  var NEAR = 44;                                 // px from the figure's side to a pointer that counts as near
  var EDGE = 40;                                 // px beside the tabs where it does not stop by itself: badges come and go there
  var FADE = 300, FADE_WRITTEN = 1200, POSE_MS = 400;      // props: to come and to go, and from one pose to another
  var PACE = {
    first: [20000, 60000],                       // to the first walk
    walk: [120000, 300000],                      // from one walk to the next
    scene: .75,                                  // how often a scene takes the place of a walk
    stroll: 40000,                               // the longest walk by itself
    small: [12000, 40000],                       // from one small movement to the next
    dozes: [3, 5], doze: [180000, 480000],       // by day it dozes off after so many walks, for so long
    quiet: 8000,                                 // no walk so soon after the pointer has left or the card has closed
    typing: 15000,                               // while someone types, a walk waits this long before it asks again
    near: 45000,                                 // a pointer that has not moved for so long no longer counts
    touch: 1500,                                 // so long it keeps looking at a finger that has touched it
    notice: 60000                                // at most one notice in this time
  };

  function ease(t) { return t <= 0 ? 0 : t >= 1 ? 1 : t * t * (3 - 2 * t); }

  // The points of a pose in one list, and where each shape begins in it.
  function flatten(poses) {
    var out = { poses: {}, cuts: [0] };
    Object.keys(poses).forEach(function (name) { out.poses[name] = [].concat.apply([], poses[name]); });
    poses.rest.forEach(function (points, i) { out.cuts.push(out.cuts[i] + points.length); });
    return out;
  }

  function mix(a, b, t, out) {
    for (var i = 0; i < a.length; i++) out[i] = t === 1 ? b[i] : a[i] + (b[i] - a[i]) * t;        // it arrives exactly
  }

  // The points at a moment of a clip that goes round: t = 1 is once round.
  function cycle(flat, names, t, out) {
    var n = names.length, f = (t - Math.floor(t)) * n, i = Math.min(n - 1, Math.floor(f));
    mix(flat[names[i]], flat[names[(i + 1) % n]], f - i, out);
  }

  // env: { document, now(), frame(fn), unframe(id), later(fn, ms), unlater(id), random(), hour(), calm(), typing(), told?(), pace? }
  // told() is called when what state() says has changed.
  function create(env) {
    var doc = env.document, pace = Object.assign({}, PACE, env.pace);
    var box = doc.createElement('div'), btn = doc.createElement('button'), svg = sheet(doc, [0, 0, 1, 1], 1, []).svg;
    var data = null, shape = '', clips = {}, flat = {}, cuts = [0], paths = [], fine = 10, w = 0, top = 0;
    var now = [], from = [], goal = [], dirty = false, side = '';            // the points as drawn, where a movement began, where it leads
    var x = null, lo = 0, hi = 0, push = 0, roam = false, dir = 1, flip = 1; // px in the header; hi is the last place for its left side
    var is = '', step = null, began = 0, due = 0, plan = [];                 // 'rest', 'up' (on its feet) or 'asleep'
    var raf = 0, timer = 0, last = 0, paused = false;
    var walkAt = 0, smallAt = 0, dozeTill = 0, dozeIn = 0, noticeAt = 0;
    var seen = null, seenAt = 0, near = false, looked = false, held = false; // where the pointer was last; whether it is with the figure
    var name = '';
    var scene = null, glide = null, props = [];                              // what is being played, and what is out for it
    var turns = new Map(), round = 0, lately = '';

    box.id = 'atrium-runway';
    box.className = 'atrium-runway';
    btn.type = 'button';
    btn.className = 'atrium-figure';
    btn.appendChild(svg);
    box.appendChild(btn);

    // === 4.1 On the screen ===

    var aimed = [], guided = [];

    // Deform a closed outline from its root (the seam between its first and last points)
    // to the current nib. Only the rendered paths change, never the pose used for the next clip.
    function guide(brush, tx, ty, weight, grid) {
      var i = brush.shape, a = cuts[i], b = cuts[i + 1] - 2;
      var ox = (now[a] + now[b]) / 2, oy = (now[a + 1] + now[b + 1]) / 2;
      var dx = tx - ox, dy = ty - oy, span = Math.hypot(dx, dy), limit = brush.reach * grid;
      if (!weight || span > limit || span < .01) return;
      var width = Math.min(4 * grid, Math.hypot(now[b] - now[a], now[b + 1] - now[a + 1])) || grid;
      var controls = brush.curve || data.curve, line = [];
      if (!controls) {  // Version 4: a short reach bends more.
        var bow = Math.min(16 * grid, Math.sqrt(Math.max(0, limit * limit - span * span)) * .61) * Math.min(1, span / (8 * grid));
        var nx = -dy / span, ny = dx / span;
        var near = Math.min(7.6 * grid, nx * bow * .74), far = Math.min(10.65 * grid, nx * bow * .97);
      }
      // Blend to the authored spine at either end of the track.
      function spine(f, axis) {
        var p = f * (b - a) / 4, k = Math.floor(p), l = a + 2 * k + axis, r = b - 2 * k + axis;
        return ((now[l] + now[r]) * (1 - p + k) + (now[l + 2] + now[r - 2]) * (p - k)) / 2;
      }
      for (var j = 0; j <= 24; j++) {
        var u = j / 24, v = 1 - u, px = ox + dx * u, py = oy + dy * u;
        if (controls) {
          // Cubic handles at 1/3 and 2/3 along the chord, offset along its normal in percent of span.
          var offset = 3 * u * v * (v * controls[0] + u * controls[1]) / 100;
          px -= dy * offset;
          py += dx * offset;
        } else {
          px += 3 * u * v * (near * v + far * u);
          py = py + ny * (3 * u * v * bow) - 7 * u * u * v * grid;
        }
        line.push([px * weight + (1 - weight) * spine(u, 0),
                   py * weight + (1 - weight) * spine(u, 1),
                   width * (1 - .19 * u) * Math.min(1, 6 * v)]);
      }
      paths[i].setAttribute('d', ribbon(line));
      guided.push(i);
      if (!brush.aim) return;
      var first = brush.aim[0], end = brush.aim[1], cx = 0, cy = 0, count = 0;
      for (var k = cuts[first]; k < cuts[first + 1]; k += 2) { cx += now[k]; cy += now[k + 1]; count++; }
      cx /= count;
      cy /= count;
      var angle = Math.max(-19, Math.min(19, (ty - cy) / grid * (tx < cx ? -1.2 : 1.2))) * weight;
      var follow = 'rotate(' + angle.toFixed(2) + ' ' + cx + ' ' + cy + ')';
      for (var m = first; m <= end; m++) {
        paths[m].setAttribute('transform', follow);
        aimed.push(paths[m]);
      }
    }

    function paint(t) {
      while (aimed.length) aimed.pop().removeAttribute('transform');
      function draw(path, k) { path.setAttribute('d', curve(now, cuts[k], cuts[k + 1], fine, data.shapes[k].open)); }
      if (dirty) paths.forEach(draw);
      else guided.forEach(function (k) { draw(paths[k], k); });
      guided.length = 0;
      dirty = false;
      btn.style.transform = 'translateX(' + (x - lo).toFixed(2) + 'px)';
      var turned = flip === 1 ? '' : 'scaleX(' + flip.toFixed(3) + ')';
      if (turned !== side) svg.style.transform = side = turned;
      props.forEach(function (p) { p.paint(t); });
    }

    function tell() { if (env.told) env.told(); }

    function be(what) {
      var was = is;
      is = what;
      btn.setAttribute('data-is', what);
      if (what === 'up') btn.removeAttribute('data-tip');                    // no tip for a figure that walks past the pointer
      else btn.setAttribute('data-tip', name);
      if (was !== what) tell();
    }

    // Which of these poses it is in already, more or less: a walk that begins there hardly moves a foot on the ground.
    function closest(names) {
      var away = names.map(function (n) { return flat[n].reduce(function (sum, v, i) { return sum + (v - now[i]) * (v - now[i]); }, 0); });
      return away.indexOf(Math.min.apply(null, away));
    }

    function atRest() { return now.every(function (v, i) { return v === flat.rest[i]; }); }

    // === 4.2 Movements: a plan is a list of steps, and of functions that return more steps when their turn comes ===

    function between(range) { return range[0] + env.random() * (range[1] - range[0]); }
    function wait(ms) { return { wait: ms }; }

    function morph(name, ms) {
      return { ms: ms, run: function (t) { mix(from, flat[name], ease(t / ms), now); dirty = true; return t >= ms; } };
    }

    // The steps of a clip that is played once.
    function play(name) {
      var clip = clips[name], one = function (v, i) { return Array.isArray(v) ? v[i] : v || 0; };
      return clip.poses.reduce(function (all, pose, i) {
        return all.concat(morph(pose, one(clip.ms, i)), one(clip.hold, i) ? wait(one(clip.hold, i)) : []);
      }, []);
    }

    function standing() { return flat.stand ? 'stand' : clips.walk ? clips.walk.poses[0] : 'rest'; }

    function rise() {
      if (is === 'up') return [];
      if (is === 'asleep') return [settle, rise];
      be('up');
      return atRest() && clips.start ? play('start') : [morph(standing(), atRest() ? 460 : 260)];
    }

    // To its resting pose, from wherever it is.
    function settle() {
      var was = is;
      be('rest');
      if (was === 'asleep') return clips.wake ? play('wake') : [morph('rest', 900)];
      if (was === 'up') return clips.stop ? play('stop') : [morph(standing(), 260), morph('rest', 640)];
      return atRest() ? [] : [morph('rest', 400)];
    }

    function lieDown() {
      if (is === 'asleep') return [breathe()];
      if (is === 'up') return [settle, lieDown];
      be('asleep');
      return (clips.doze ? play('doze') : [morph(clips.sleep.poses[0], 1200)]).concat(breathe());
    }

    function breathe() {
      return { every: BREATH_MS, run: function (t) {
        cycle(flat, clips.sleep.poses, t / clips.sleep.ms, goal);
        mix(from, goal, ease(t / 500), now);
        dirty = true;
        return !sleepy(env.now());
      } };
    }

    // The pose "turn" looks the same from both sides: there the figure changes sides and nobody sees it. Without that pose
    // it turns like a sheet of paper (see drift).
    function turnTo(d) {
      return function () {
        if (d === dir) return [];
        if (!flat.turn) { dir = d; return [{ run: function () { return flip === dir; } }]; }
        return [morph('turn', 230), function () { dir = flip = d; due = 0; return []; }, morph(standing(), 270)];
      };
    }

    // The way comes from the steps: the body goes forward exactly as fast as the feet on the ground go back.
    function walk(to, asked) {
      var speed = 0, round = 0, way = top * clips.walk.ms / 1000;
      var me = {
        enter: function () { round = closest(clips.walk.poses) / clips.walk.poses.length; },
        run: function (t, dt) {
          if (!asked && !near && close(env.now())) { near = true; plan = [settle, react]; me.halt(); }      // it does not walk under a pointer
          var rest = Math.max(0, (inside(to) - x) * dir);
          speed += Math.max(-SLOW_DOWN * dt, Math.min(SPEED_UP * dt, Math.min(top, Math.sqrt(52 * rest)) - speed));
          var go = Math.min(rest, speed * dt), done = rest - go < .1;
          x += dir * (done ? rest : go);
          round += go / way;
          cycle(flat, clips.walk.poses, round, goal);
          mix(from, goal, ease(t / 260), now);
          dirty = true;
          return done;
        },
        halt: function () { to = x + dir * speed * speed / 100; }            // within 3 px or so
      };
      return me;
    }

    function stroll(to, asked) {
      if (Math.abs(to - x) < 2) return [];
      return [rise, turnTo(to > x ? 1 : -1), walk(to, asked), settle];
    }

    function inside(at) { return Math.min(hi, Math.max(lo, at)); }

    function ends() { return [hi - lo >= 240 ? lo + EDGE : lo, hi]; }

    // As far as it walks at one go.
    function within(to) {
      var e = ends(), reach = top * pace.stroll / 1000;
      return Math.round(Math.min(e[1], x + reach, Math.max(e[0], x - reach, to)));
    }

    // The other half of the room.
    function somewhere() {
      var e = ends(), mid = (e[0] + e[1]) / 2;
      return within(x < mid ? between([Math.max(mid, x + 40), e[1]]) : between([e[0], Math.min(mid, x - 40)]));
    }

    function far() { var e = ends(); return x - e[0] > e[1] - x ? e[0] : e[1]; }

    // === 4.3 Props ===

    // A prop comes up in the scene that is on. Its places count from the left side the figure had when the scene began, and from
    // the ground up. In a scene that looks to the left all of it is mirrored.
    function bring(name, spot, t) {
      var prop = data.props[name], grid = data.grid || 1, drawn = prop.poses && flatten(prop.poses), size = prop.size;
      var out = sheet(doc, [0, 0].concat(size), grid, inks(prop)), node = out.svg, origin = scene.x, d = scene.d, fade = prop.strokes ? FADE_WRITTEN : FADE;
      var at = spot.concat(0), on = null, left = 0, look = '', points = drawn && drawn.poses.rest.slice(), was = [], aim = [], to = null, since = 0;
      var long = !prop.brush && prop.strokes && prop.strokes.map(length), all = long && long.reduce(function (a, b) { return a + b; }, 0), said = '';

      var track = prop.brush && brushTrack(prop, grid, fine), mark = null;
      if (track && prop.brush.pressure) out.paths[0].removeAttribute('data-open');

      function length(s) { for (var sum = 12 * grid, i = 2; i < s.length; i += 2) sum += Math.hypot(s[i] - s[i - 2], s[i + 1] - s[i - 1]); return sum; }   // 12 px for lifting the pen

      // Each path is set only when it changes.
      function draw() { out.paths.forEach(function (path, k) { path.setAttribute('d', curve(points, drawn.cuts[k], drawn.cuts[k + 1], fine, prop.shapes[k].open)); }); }

      // What has been written up to a share of the whole, the last stroke as far as the pen has got.
      function write(share) {
        if (track) {
          mark = track(share);
          mark.finished = share >= 1;
          if (mark.path !== said) out.paths[0].setAttribute('d', said = mark.path);
          return;
        }
        var rest = share * all, done = [];
        for (var i = 0; i < long.length && rest > 0; i++) {
          var s = prop.strokes[i];
          if (rest < long[i]) {
            for (var k = 2, some = s.slice(0, 2), ink = rest; k < s.length && ink > 0; k += 2) {
              var way = Math.hypot(s[k] - s[k - 2], s[k + 1] - s[k - 1]), part = way > ink ? ink / way : 1;
              some.push(s[k - 2] + (s[k] - s[k - 2]) * part, s[k - 1] + (s[k + 1] - s[k - 1]) * part);
              ink -= way;
            }
            s = some;
          }
          if (s.length > 2) done.push(s);
          rest -= long[i];
        }
        var d = script(done, fine);
        if (d !== said) out.paths[0].setAttribute('d', said = d);
      }

      node.setAttribute('class', 'atrium-drawn atrium-prop');
      node.style.width = size[0] + 'px';
      node.style.height = size[1] + 'px';
      if (prop.back) box.insertBefore(node, btn);
      else box.appendChild(node);
      if (drawn) draw();
      else if (!prop.ms) write(1);

      var me = {
        name: name,
        // Off on a way. One that moves by itself does so on every way, and until it is given a pose.
        send: function (path, t) {
          on = path.length ? trip(at, path, t) : null;
          if (prop.loop && to !== prop.loop) { to = prop.loop; was = points.slice(); since = t; }
        },
        pose: function (name, t) { to = name; was = points.slice(); since = t; },
        leave: function (t) { left = left || t; me.name = ''; },              // the same one may come up again somewhere else
        gone: function (t) { return left && t - left >= fade; },
        remove: function () { node.remove(); },
        // Returns whether it has to be drawn again for the next frame.
        step: function (t) {
          if (on) { at = on.at(t); if (t >= on.till) on = null; }
          if (to && to === prop.loop) { cycle(drawn.poses, to.poses, (t - since) / to.ms, aim); mix(was, aim, ease((t - since) / 200), points); }
          else if (to) mix(was, drawn.poses[to], ease((t - since) / POSE_MS), points);
          if (to) draw();
          if (typeof to === 'string' && t - since >= POSE_MS) to = null;
          if (prop.ms && !(track && mark && mark.finished)) write((t - me.born) / prop.ms);
          return !!on || !!to || !!left || t - me.born < Math.max(prop.ms || 0, FADE);
        },
        paint: function (t) {
          var px = origin + (d > 0 ? at[0] : w - at[0] - size[0]) - lo;
          var shade = (prop.ms ? 1 : ease((t - me.born) / FADE)) * (left ? 1 - ease((t - left) / fade) : 1);
          var next = 'translate(' + px.toFixed(2) + 'px, ' + (-at[1]).toFixed(2) + 'px)' + (d > 0 ? '' : ' scaleX(-1)') + (at[2] ? ' rotate(' + at[2].toFixed(1) + 'deg)' : '');
          if (next !== look) node.style.transform = look = next;
          node.style.opacity = shade.toFixed(3);
          if (mark && !left && d === 1 && flip === 1 && !at[2] && t - me.born < prop.ms) {
            guide(prop.brush, (origin + at[0] - x) * grid + mark.tip[0],
              (data.size[1] - size[1] - at[1]) * grid + mark.tip[1], mark.weight == null ? 1 : mark.weight, grid);
          }
        },
        born: t,
      };
      me.send([], t);
      return me;
    }

    // What a step says about props.
    function set(wanted, t) {
      Object.keys(wanted || {}).forEach(function (name) {
        var to = wanted[name], p = props.find(function (q) { return q.name === name; });
        if (to === null) { if (p) p.leave(t); return; }
        if (!p) { props.push(p = bring(name, to[0], t)); to = to.slice(1); }
        if (typeof to === 'string') p.pose(to, t);
        else if (to.length) p.send(to, t);
      });
    }

    function propsMove(t) {
      props = props.filter(function (p) { if (p.gone(t)) p.remove(); return !p.gone(t); });
      return props.map(function (p) { return p.step(t); }).some(Boolean);
    }

    // === 4.4 Scenes ===

    function clock(range) {
      var h = range && env.hour();
      return !range || (range[0] < range[1] ? h >= range[0] && h < range[1] : h >= range[0] || h < range[1]);
    }

    // Where its left side can be for a scene that looks this way: [from, to], or null without enough room.
    function stretch(it, d) {
      var room = it.room || [0, 0], e = ends(), a = e[0] + room[d > 0 ? 0 : 1], b = e[1] - room[d > 0 ? 1 : 0];
      return a <= b ? [a, b] : null;
    }

    // The ways to play a scene now, as [direction, from, to]. Writing is never mirrored, so such a scene looks to the right.
    function ways(name) {
      var it = data.scenes[name], write = it.steps.some(function (s) { return Object.keys(s.props || {}).some(function (p) { return data.props[p].strokes; }); });
      if (!clock(it.hours) || (!roam && it.steps.some(function (s) { return s.go && !s.play; }))) return [];
      return (write ? [1] : [dir, -dir]).map(function (d) { return [d].concat(stretch(it, d) || []); })
        .filter(function (v) { return v.length > 1 && (roam || (x >= v[1] && x <= v[2])); });
    }

    function fitting(names) { return names.filter(function (name) { return ways(name).length; }); }

    // Whose turn it is. As with a deck of cards each scene comes up once before any comes up again, in an order that is never
    // the same. One with "often: 5" is five times in the deck and one with "often: 1" once.
    function deal(names) {
      var often = function (n) { return data.scenes[n].often || 3; }, best = null;
      var card = function (n, k) { return (Math.floor(round * often(n) + 1e-9) + k + env.random()) / often(n); };
      names.forEach(function (n) {
        if (!turns.has(n)) turns.set(n, card(n, 0));
        if ((n !== lately || names.length === 1) && (best === null || turns.get(n) < turns.get(best))) best = n;
      });
      round = Math.max(round, turns.get(best));
      turns.set(best, card(best, 1));
      return lately = best;
    }

    // To a place where a scene fits, then the scene. By itself it goes somewhere for it; when asked it takes the shortest way.
    // Better without another turn at the end.
    function outing(name, asked) {
      var way = ways(name).map(function (v) {
        var to = Math.min(v[2], Math.max(v[1], !roam || asked ? x : within(between([v[1], v[2]])))), far = Math.abs(to - x);
        var after = far < 2 ? dir : to > x ? 1 : -1;
        return { d: v[0], to: to, near: far < 2, first: after, cost: (asked ? far : 60 * env.random()) + (after === v[0] ? 0 : 60) };
      }).sort(function (a, b) { return a.cost - b.cost; })[0];
      return (way.near ? [] : [rise, turnTo(way.first), walk(way.to, asked)])
        .concat(function () { return dir === way.d ? [] : [rise, turnTo(way.d)]; }, settle, perform(name));
    }

    function perform(name) {
      return function (t) {
        var it = data.scenes[name], fits = stretch(it, dir), room = it.room || [0, 0];
        if (!fits || x < fits[0] - 2 || x > fits[1] + 2) return [];          // the header has changed on the way there
        scene = { x: x, d: dir, text: it.text || '', lo: x - room[dir > 0 ? 0 : 1], hi: x + room[dir > 0 ? 1 : 0], walks: it.steps.some(function (s) { return s.go && !s.play; }) };
        tell();
        return it.steps.map(function (s) { return function (then) { set(s.props, then); return deed(s, then); }; })
          .concat(function (then) { over(then); return [settle]; });
      };
    }

    function deed(s, t) {
      if (glide) { x = inside(glide.from + glide.way); glide = null; }       // less than a frame is missing
      if (s.wait) return [wait(s.wait)];
      if (s.turn) return [rise, function () { return [turnTo(-dir)]; }];
      if (!s.play) return [rise, function () { return [walk(x + s.go * dir, true)]; }];
      if (is === 'up') be('rest');                                           // from here on its clips say how it stands
      if (s.go) glide = { from: x, way: s.go * dir, at: t, ms: clipMs(clips[s.play]) * (s.times || 1) };
      for (var all = [], n = s.times || 1; n > 0; n--) all = all.concat(play(s.play));
      return all;
    }

    // The end of a scene, its own or a sudden one. What is out fades away by itself.
    function over(t) {
      if (!scene) return;
      scene = glide = null;
      props.forEach(function (p) { p.leave(t); });
      tell();
    }

    // Gone at once: nothing may move any more.
    function clear() {
      props.forEach(function (p) { p.remove(); });
      props = [];
      if (scene) { scene = glide = null; tell(); }
    }

    // === 4.5 What it does by itself ===

    function sleepy(t) {
      if (!clips.sleep) return false;
      if (data.mode) return data.mode === 'sleep';
      return t < dozeTill || (!!data.night && clock(data.night));
    }

    function next(t) {
      var small = data.idle || [], walks = roam && top > 0 && !data.mode, scenes = data.scenes && !data.mode ? Object.keys(data.scenes) : [];
      var leaves = walks || scenes.length > 0, way;
      if (sleepy(t)) return [lieDown];
      if (near && !close(t)) near = looked = false;
      if (is !== 'rest' || !(near || held || atRest())) return [settle];
      if (near || held) return [wait(near ? seenAt + pace.near - t : 60000)];
      if (leaves && t >= walkAt) {
        if (env.typing()) walkAt = t + pace.typing;
        else {
          walkAt = t + between(pace.walk);
          scenes = fitting(scenes);
          if (scenes.length && (!walks || env.random() < pace.scene)) way = outing(deal(scenes), false);
          else if (walks) way = stroll(somewhere());
          else return [wait(50)];
          dozeIn -= 1;
          return way.concat(function (then) {
            if (clips.sleep && dozeIn <= 0) { dozeTill = then + between(pace.doze); dozeIn = Math.round(between(pace.dozes)); }
            return [];
          });
        }
      }
      if (small.length && t >= smallAt) {
        smallAt = t + between(pace.small);
        return play(small[Math.min(small.length - 1, Math.floor(env.random() * small.length))]).concat(settle);
      }
      return [wait(Math.max(50, Math.min(leaves ? walkAt - t : 60000, small.length ? smallAt - t : 60000)))];
    }

    // Do what is planned up to this moment. Returns the ms until it has to look again, 0 for the next frame.
    function advance(t, dt) {
      for (var guard = 0; guard < 60; guard++) {
        if (!step) {
          if (!plan.length) { plan = next(t); due = 0; }
          step = plan.shift() || wait(50);
          if (typeof step === 'function') { plan = step(t).concat(plan); step = null; continue; }
          began = t - due < 40 ? due : t;                                    // in one plan a step starts when the last one was over, not a frame later
          from = now.slice();
          if (step.enter) step.enter();
        }
        if (step.wait) {
          if (began + step.wait > t) return began + step.wait - t;
          due = began + step.wait;
        } else if (!step.run(t - began, dt)) return step.every || 0;
        else due = step.ms ? began + step.ms : t;
        step = null;
      }
      return 1000;
    }

    // What moves beside the plan: the way it gets on while it plays a clip, then back into its room when that gets smaller, in
    // about a third of a second with a soft start and stop (a damped spring), and the turn of a figure without a pose for it.
    function drift(t, dt) {
      if (glide) {
        x = inside(glide.from + glide.way * Math.min(1, (t - glide.at) / glide.ms));
        if (t - glide.at >= glide.ms) glide = null;
      }
      var end = inside(x), off = x - end;
      if (off) {
        var fade = Math.exp(-18 * dt), k = (push + 18 * off) * dt;
        push = (push - 18 * k) * fade;
        x = Math.abs(off) < .3 ? end : end + (off + k) * fade;
      }
      if (x === end || !dt) push = 0;
      if (flip !== dir) flip = dir > 0 ? Math.min(1, flip + 8 * dt) : Math.max(-1, flip - 8 * dt);
      return !!glide || flip !== dir || x < lo || x > hi;
    }

    function tick(t) {
      raf = 0;
      if (last && t - last < FRAME_MS) { raf = env.frame(tick); return; }
      var dt = last ? Math.min(.05, (t - last) / 1000) : 0, rest = advance(t, dt), off = drift(t, dt), busy = propsMove(t);
      last = t;
      paint(t);
      if (off || busy || !rest) raf = env.frame(tick);
      else timer = env.later(function () { timer = 0; wake(); }, rest);
    }

    function stop() {
      if (raf) env.unframe(raf);
      if (timer) env.unlater(timer);
      raf = timer = 0;
    }

    function wake() {
      if (x === null || paused) return;
      if (env.calm()) { still(); return; }
      if (timer) { env.unlater(timer); timer = 0; }
      if (!raf) { last = 0; raf = env.frame(tick); }
    }

    // Do this instead of what was planned. A walk comes to a stop first.
    function cut(list) {
      over(env.now());
      plan = list;
      if (step && step.halt) step.halt();
      else step = null;
      wake();
    }

    // The reason to wait may be gone.
    function again() {
      if (step && (!step.wait || plan.length)) return;
      step = null;
      wake();
    }

    // Reduced motion: one pose, no frames, no scenes. Once a minute it looks whether the night has begun.
    function still() {
      stop();
      clear();
      plan = [];
      step = null;
      be(sleepy(env.now()) ? 'asleep' : 'rest');
      now = flat[is === 'asleep' ? clips.sleep.poses[0] : 'rest'].slice();
      dirty = true;
      flip = dir;
      x = inside(x);
      paint(env.now());
      if (data.night && !paused) timer = env.later(function () { timer = 0; wake(); }, 60000);
    }

    // === 4.6 The pointer ===

    function close(t) { return seen !== null && t - seenAt < pace.near && Math.abs(seen - x - w / 2) <= w / 2 + NEAR; }
    function behind(at) { return (at - x - w / 2) * dir < -w / 4; }

    function react() {
      if (!near) return [settle];
      if (behind(seen)) return [rise, turnTo(-dir), settle, react];
      looked = true;
      return clips.look ? play('look') : [];                                 // it keeps looking until the pointer has left
    }

    // px: the pointer in the strip, or null when it is somewhere else. A walk stops before the pointer is there. A scene goes
    // on: it is over soon, and whoever comes closer wants to see it.
    function point(px) {
      if (x === null) return;
      var t = env.now();
      seen = px === null ? null : px + lo;
      seenAt = t;
      if (scene) return;
      if (!close(t)) {
        if (!near) return;
        near = looked = false;
        walkAt = Math.max(walkAt, t + pace.quiet);
        if (is !== 'asleep') cut(is === 'up' ? [settle] : [wait(900), settle]);
        return;
      }
      if (near && (is === 'asleep' || !looked || !behind(seen))) return;
      near = true;
      looked = false;
      if (is !== 'asleep') cut(is === 'up' ? [settle, react] : [wait(260), react]);
    }

    // A finger cannot come closer first, it is there and gone again. So it never counts as near: what it has touched looks round
    // at it once. px: where in the strip.
    function touch(px) {
      if (x === null || paused || scene || env.calm()) return;
      if (is === 'asleep') { if (clips.stir) cut(play('stir').concat(breathe())); return; }
      cut([settle, function () { return behind(px + lo) ? [rise, turnTo(-dir), settle] : []; }]
        .concat(clips.look ? play('look').concat(wait(pace.touch)) : [], settle));
    }

    // === 4.7 What the board says ===

    // The figure, or the same one with another mode, other hours or other small movements. title: what it is called. With a
    // sha the board says itself whether it is the same.
    function show(value, title) {
      var t = env.now(), was = data;
      var same = was && value.sha && value.sha === was.sha ? shape : JSON.stringify([value.size, value.grid, value.shapes, value.poses, value.clips]);
      if (title !== name) {
        name = title;
        btn.setAttribute('aria-label', title);
        if (is) be(is);
      }
      data = value;
      clips = data.clips || {};
      top = clips.walk ? clips.walk.step / (data.grid || 1) / clips.walk.ms * 1000 : 0;
      if (scene && (same !== shape || !value.sha || value.sha !== was.sha)) cut([settle]);       // what it plays may be gone
      if (same === shape && data.mode === was.mode && String(data.night) === String(was.night)) return;
      dozeTill = 0;                                                            // a nap belongs to the figure and the hours it began with
      if (same === shape) {
        if (is === 'up' || scene) cut([settle]);
        else again();
        return;
      }
      shape = same;
      hi += w - data.size[0];
      w = data.size[0];
      fine = data.grid > 3 ? 10 : 100;
      var points = flatten(data.poses);
      flat = points.poses;
      cuts = points.cuts;
      svg.setAttribute('viewBox', '0 0 ' + data.size[0] * (data.grid || 1) + ' ' + data.size[1] * (data.grid || 1));
      btn.style.width = data.size[0] + 'px';
      btn.style.height = data.size[1] + 'px';
      paths = lay(doc, svg, data.grid || 1, data.shapes);
      guided.length = aimed.length = 0;
      turns.clear();
      round = 0;
      if (!was) {
        walkAt = t + between(pace.first);
        smallAt = t + between(pace.small);
        dozeIn = Math.round(between(pace.dozes));
      }
      clear();
      plan = [];
      step = null;
      be(sleepy(t) ? 'asleep' : 'rest');
      now = flat[is === 'asleep' ? clips.sleep.poses[0] : 'rest'].slice();
      dirty = true;
      if (x !== null) { paint(t); wake(); }
    }

    // Its room in the header, and whether it is wide enough to walk in.
    function place(left, width, walks) {
      lo = left;
      hi = left + width - w;
      box.style.left = left + 'px';
      box.style.width = width + 'px';
      if (x === null) x = Math.round(ends()[0] + (hi - ends()[0]) * (.25 + env.random() / 2));
      if (paused || env.calm()) x = inside(x);
      paint(env.now());
      if (scene && (scene.lo < lo - 2 || scene.hi > hi + 2 || (scene.walks && !walks))) cut([settle]);
      if (walks !== roam) {
        roam = walks;
        if (!walks && is === 'up' && !scene) cut([settle]);
        else again();
      }
      if (x < lo || x > hi || !(raf || timer)) wake();
    }

    // The card is open, the keyboard is on it, or the apps are being arranged: it stays where it is. What it plays goes on.
    function hold(on) {
      if (held === on) return;
      held = on;
      if (on) { if (is === 'up' && !scene) cut([settle]); return; }
      walkAt = Math.max(walkAt, env.now() + pace.quiet);
      again();
    }

    function notice() {
      var t = env.now();
      if (x === null || paused || scene || env.calm() || t < noticeAt) return;
      noticeAt = t + pace.notice;
      if (is === 'asleep') { if (clips.stir) cut(play('stir').concat(breathe())); }
      else if (clips.notice) cut([settle].concat(play('notice'), settle));
    }

    // Whether a button of the card can do something here and now.
    function can(what) {
      if (x === null) return false;
      return what.go ? roam && top > 0 : !what.scene || fitting([].concat(what.scene)).length > 0;
    }

    // A button of the card. Asleep, it wakes for this and lies down again after it.
    function act(what) {
      if (!can(what)) return;
      near = looked = false;
      if (env.calm()) {
        if (what.go) { dir = far() > x ? 1 : -1; x = far(); }
        still();
      } else if (what.go) cut([function () { return stroll(far(), true); }]);
      else if (what.play) cut([settle].concat(play(what.play), settle));
      else cut([settle, function () { var names = fitting([].concat(what.scene)); return names.length ? outing(deal(names), true) : []; }]);
    }

    // A hidden page: nothing runs, and nothing starts the moment it is seen again.
    function pause(on) {
      if (paused === on) return;
      paused = on;
      if (on) {
        stop();
        if (scene || props.length) { clear(); plan = [settle]; step = null; }
        return;
      }
      walkAt = Math.max(walkAt, env.now() + pace.quiet);
      wake();
    }

    return {
      box: box, btn: btn, show: show, place: place, point: point, touch: touch, hold: hold, notice: notice, can: can, act: act, pause: pause, refresh: wake,
      state: function () { return { is: is, text: scene ? scene.text : '' }; },
      destroy: function () { stop(); x = null; box.remove(); },
    };
  }

  root.LyraRunway = { check: check, sha256: sha256, picture: picture, create: create };
})(typeof window !== 'undefined' ? window : globalThis);
