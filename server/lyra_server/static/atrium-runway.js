// =============================================================================
// atrium-runway.js: the figure that moves in the free part of the Owner's desktop header (Task #514).
//
// A widget describes a figure as data: shapes, poses made of points, and clips made of poses (checkRunway in atrium.js). This
// file moves it. One pose turns into the next point by point, and a walk goes exactly as far as its steps, so a foot on the
// ground never slides. How often it moves is decided here, not by the widget: most of the time it rests, and then there is
// one timer and not a single frame.
//
// atrium.js loads this file for the first widget with a figure, gives the figure its room, passes on the pointer and opens
// the card. The clock, the frames and the dice come from outside (env), so a test can run a whole day in a moment.
// =============================================================================
(function (root) {
  'use strict';

  var NS = 'http://www.w3.org/2000/svg';
  var FRAME_MS = 15;                             // at most 60 drawings a second, on fast screens too
  var BREATH_MS = 240;                           // asleep: about four a second
  var SPEED_UP = 40, SLOW_DOWN = 60;             // px/s in one second
  var NEAR = 44;                                 // px from the figure's side to a pointer that counts as near
  var EDGE = 40;                                 // px beside the tabs where it does not stop by itself: badges come and go there
  var PACE = {
    first: [20000, 60000],                       // to the first walk
    walk: [120000, 300000],                      // from one walk to the next
    stroll: 40000,                               // the longest walk by itself
    small: [12000, 40000],                       // from one small movement to the next
    dozes: [3, 5], doze: [180000, 480000],       // by day it dozes off after so many walks, for so long
    quiet: 8000,                                 // no walk so soon after the pointer has left or the card has closed
    typing: 15000,                               // while someone types, a walk waits this long before it asks again
    near: 45000,                                 // a pointer that has not moved for so long no longer counts
    notice: 60000                                // at most one notice in this time
  };

  function ease(t) { return t <= 0 ? 0 : t >= 1 ? 1 : t * t * (3 - 2 * t); }

  // A soft closed outline: through the middle of each side, drawn towards the points.
  function outline(p, a, b, fine) {
    var r = function (v) { return Math.round(v * fine) / fine; };
    var d = 'M' + r((p[b - 2] + p[a]) / 2) + ' ' + r((p[b - 1] + p[a + 1]) / 2);
    for (var i = a; i < b; i += 2) {
      var j = i + 2 < b ? i + 2 : a;
      d += 'Q' + r(p[i]) + ' ' + r(p[i + 1]) + ' ' + r((p[i] + p[j]) / 2) + ' ' + r((p[i + 1] + p[j + 1]) / 2);
    }
    return d + 'Z';
  }

  // env: { document, now(), frame(fn), unframe(id), later(fn, ms), unlater(id), random(), hour(), calm(), typing(), pace? }
  function create(env) {
    var doc = env.document, pace = Object.assign({}, PACE, env.pace);
    var box = doc.createElement('div'), btn = doc.createElement('button'), svg = doc.createElementNS(NS, 'svg');
    var data = null, shape = '', clips = {}, flat = {}, cuts = [0], paths = [], fine = 10, w = 0, top = 0;
    var now = [], from = [], goal = [], dirty = false, side = '';            // the points as drawn, where a movement began, where it leads
    var x = null, lo = 0, hi = 0, push = 0, roam = false, dir = 1, flip = 1; // px in the header; hi is the last place for its left side
    var is = '', step = null, began = 0, plan = [];                          // 'rest', 'up' (on its feet) or 'asleep'
    var raf = 0, timer = 0, last = 0, paused = false;
    var walkAt = 0, smallAt = 0, dozeTill = 0, dozeIn = 0, noticeAt = 0;
    var seen = null, seenAt = 0, near = false, looked = false, held = false; // where the pointer was last; whether it is with the figure
    var name = '';

    box.id = 'atrium-runway';
    box.className = 'atrium-runway';
    btn.type = 'button';
    btn.className = 'atrium-figure';
    svg.setAttribute('aria-hidden', 'true');
    svg.setAttribute('focusable', 'false');
    btn.appendChild(svg);
    box.appendChild(btn);

    // === 1. Drawing ===

    function mix(a, b, t, out) {
      for (var i = 0; i < a.length; i++) out[i] = t === 1 ? b[i] : a[i] + (b[i] - a[i]) * t;      // it arrives exactly
      if (out === now) dirty = true;
    }

    // The points at a moment of a clip that goes round: t = 1 is once round.
    function cycle(names, t) {
      var n = names.length, f = (t - Math.floor(t)) * n, i = Math.min(n - 1, Math.floor(f));
      mix(flat[names[i]], flat[names[(i + 1) % n]], f - i, goal);
    }

    function paint() {
      if (dirty) paths.forEach(function (path, k) { path.setAttribute('d', outline(now, cuts[k], cuts[k + 1], fine)); });
      dirty = false;
      btn.style.transform = 'translateX(' + (x - lo).toFixed(2) + 'px)';
      var turned = flip === 1 ? '' : 'scaleX(' + flip.toFixed(3) + ')';
      if (turned !== side) svg.style.transform = side = turned;
    }

    function be(what) {
      is = what;
      btn.setAttribute('data-is', what);
      if (what === 'up') btn.removeAttribute('data-tip');                    // no tip for a figure that walks past the pointer
      else btn.setAttribute('data-tip', name);
    }

    // Which of these poses it is in already, more or less: a walk that begins there hardly moves a foot on the ground.
    function closest(names) {
      var away = names.map(function (n) { return flat[n].reduce(function (sum, v, i) { return sum + (v - now[i]) * (v - now[i]); }, 0); });
      return away.indexOf(Math.min.apply(null, away));
    }

    function atRest() { return now.every(function (v, i) { return v === flat.rest[i]; }); }

    // === 2. Movements: a plan is a list of steps, and of functions that return more steps when their turn comes ===

    function between(range) { return range[0] + env.random() * (range[1] - range[0]); }
    function wait(ms) { return { wait: ms }; }

    function morph(name, ms) {
      return { run: function (t) { mix(from, flat[name], ease(t / ms), now); return t >= ms; } };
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
      return clips.start ? play('start') : [morph(standing(), 460)];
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
        cycle(clips.sleep.poses, t / clips.sleep.ms);
        mix(from, goal, ease(t / 500), now);
        return !sleepy(env.now());
      } };
    }

    // The pose "turn" looks the same from both sides: there the figure changes sides and nobody sees it. Without that pose
    // it turns like a sheet of paper (see drift).
    function turnTo(d) {
      return function () {
        if (d === dir) return [];
        if (!flat.turn) { dir = d; return [{ run: function () { return flip === dir; } }]; }
        return [morph('turn', 230), function () { dir = flip = d; return []; }, morph(standing(), 270)];
      };
    }

    // The way comes from the steps: the body goes forward exactly as fast as the feet on the ground go back.
    function walk(to, asked) {
      var speed = 0, round = 0, way = top * clips.walk.ms / 1000;
      var me = {
        enter: function () { round = closest(clips.walk.poses) / clips.walk.poses.length; },
        run: function (t, dt) {
          if (!asked && !near && close(env.now())) { near = true; plan = [settle, react]; me.halt(); }      // it does not walk under a pointer
          var rest = Math.max(0, (Math.min(hi, Math.max(lo, to)) - x) * dir);
          speed += Math.max(-SLOW_DOWN * dt, Math.min(SPEED_UP * dt, Math.min(top, Math.sqrt(52 * rest)) - speed));
          var go = Math.min(rest, speed * dt), done = rest - go < .1;
          x += dir * (done ? rest : go);
          round += go / way;
          cycle(clips.walk.poses, round);
          mix(from, goal, ease(t / 260), now);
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

    function ends() { return [hi - lo >= 240 ? lo + EDGE : lo, hi]; }

    // The other half of the room, but not further than it walks at one go.
    function somewhere() {
      var e = ends(), mid = (e[0] + e[1]) / 2, reach = top * pace.stroll / 1000;
      var to = x < mid ? between([Math.max(mid, x + 40), e[1]]) : between([e[0], Math.min(mid, x - 40)]);
      return Math.round(Math.min(e[1], x + reach, Math.max(e[0], x - reach, to)));
    }

    function far() { var e = ends(); return x - e[0] > e[1] - x ? e[0] : e[1]; }

    // === 3. What it does by itself ===

    function sleepy(t) {
      if (!clips.sleep) return false;
      if (data.mode) return data.mode === 'sleep';
      var h = data.night && env.hour(), a = data.night && data.night[0], b = data.night && data.night[1];
      return t < dozeTill || (!!data.night && (a < b ? h >= a && h < b : h >= a || h < b));
    }

    function next(t) {
      var small = data.idle || [], strolls = roam && top > 0 && !data.mode;
      if (sleepy(t)) return [lieDown];
      if (near && !close(t)) near = looked = false;
      if (is !== 'rest' || !(near || held || atRest())) return [settle];
      if (near || held) return [wait(near ? seenAt + pace.near - t : 60000)];
      if (strolls && t >= walkAt) {
        if (env.typing()) walkAt = t + pace.typing;
        else {
          walkAt = t + between(pace.walk);
          dozeIn -= 1;
          return stroll(somewhere()).concat(function (then) {
            if (clips.sleep && dozeIn <= 0) { dozeTill = then + between(pace.doze); dozeIn = Math.round(between(pace.dozes)); }
            return [];
          });
        }
      }
      if (small.length && t >= smallAt) {
        smallAt = t + between(pace.small);
        return play(small[Math.min(small.length - 1, Math.floor(env.random() * small.length))]).concat(settle);
      }
      return [wait(Math.max(50, Math.min(strolls ? walkAt - t : 60000, small.length ? smallAt - t : 60000)))];
    }

    // Do what is planned up to this moment. Returns the ms until it has to look again, 0 for the next frame.
    function advance(t, dt) {
      for (var guard = 0; guard < 60; guard++) {
        if (!step) {
          if (!plan.length) plan = next(t);
          step = plan.shift() || wait(50);
          if (typeof step === 'function') { plan = step(t).concat(plan); step = null; continue; }
          began = t;
          from = now.slice();
          if (step.enter) step.enter();
        }
        if (step.wait) {
          if (began + step.wait > t) return began + step.wait - t;
        } else if (!step.run(t - began, dt)) return step.every || 0;
        step = null;
      }
      return 1000;
    }

    // What moves beside the plan: back into its room when that gets smaller, in about a third of a second with a soft start and
    // stop (a damped spring), and the turn of a figure without a pose for it.
    function drift(dt) {
      var end = Math.min(hi, Math.max(lo, x)), off = x - end;
      if (off) {
        var fade = Math.exp(-18 * dt), k = (push + 18 * off) * dt;
        push = (push - 18 * k) * fade;
        x = Math.abs(off) < .3 ? end : end + (off + k) * fade;
      }
      if (x === end || !dt) push = 0;
      if (flip !== dir) flip = dir > 0 ? Math.min(1, flip + 8 * dt) : Math.max(-1, flip - 8 * dt);
      return flip !== dir || x < lo || x > hi;
    }

    function tick(t) {
      raf = 0;
      if (last && t - last < FRAME_MS) { raf = env.frame(tick); return; }
      var dt = last ? Math.min(.05, (t - last) / 1000) : 0, rest = advance(t, dt), off = drift(dt);
      last = t;
      paint();
      if (off || !rest) raf = env.frame(tick);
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

    // Reduced motion: one pose, no frames. Once a minute it looks whether the night has begun.
    function still() {
      stop();
      plan = [];
      step = null;
      be(sleepy(env.now()) ? 'asleep' : 'rest');
      now = flat[is === 'asleep' ? clips.sleep.poses[0] : 'rest'].slice();
      dirty = true;
      flip = dir;
      x = Math.min(hi, Math.max(lo, x));
      paint();
      if (data.night && !paused) timer = env.later(function () { timer = 0; wake(); }, 60000);
    }

    // === 4. The pointer ===

    function close(t) { return seen !== null && t - seenAt < pace.near && Math.abs(seen - x - w / 2) <= w / 2 + NEAR; }
    function behind() { return (seen - x - w / 2) * dir < -w / 4; }

    function react() {
      if (!near) return [settle];
      if (behind()) return [rise, turnTo(-dir), settle, react];
      looked = true;
      return clips.look ? play('look') : [];                                 // it keeps looking until the pointer has left
    }

    // px: the pointer in the strip, or null when it is somewhere else. A walk stops before the pointer is there.
    function point(px) {
      if (x === null) return;
      var t = env.now();
      seen = px === null ? null : px + lo;
      seenAt = t;
      if (!close(t)) {
        if (!near) return;
        near = looked = false;
        walkAt = Math.max(walkAt, t + pace.quiet);
        if (is !== 'asleep') cut(is === 'up' ? [settle] : [wait(900), settle]);
        return;
      }
      if (near && (is === 'asleep' || !looked || !behind())) return;
      near = true;
      looked = false;
      if (is !== 'asleep') cut(is === 'up' ? [settle, react] : [wait(260), react]);
    }

    // === 5. What the board says ===

    // The figure, or the same one with another mode, other hours or other small movements. title: what it is called.
    function show(value, title) {
      var t = env.now(), was = data, same = JSON.stringify([value.size, value.grid, value.shapes, value.poses, value.clips]);
      if (title !== name) {
        name = title;
        btn.setAttribute('aria-label', title);
        if (is) be(is);
      }
      data = value;
      clips = data.clips || {};
      top = clips.walk ? clips.walk.step / (data.grid || 1) / clips.walk.ms * 1000 : 0;
      if (same === shape && data.mode === was.mode && String(data.night) === String(was.night)) return;
      dozeTill = 0;                                                            // a nap belongs to the figure and the hours it began with
      if (same === shape) {
        if (is === 'up') cut([settle]);
        else again();
        return;
      }
      shape = same;
      hi += w - data.size[0];
      w = data.size[0];
      fine = data.grid > 3 ? 10 : 100;
      flat = {};
      cuts = [0];
      Object.keys(data.poses).forEach(function (name) { flat[name] = [].concat.apply([], data.poses[name]); });
      data.poses.rest.forEach(function (points, i) { cuts.push(cuts[i] + points.length); });
      svg.setAttribute('viewBox', '0 0 ' + data.size[0] * (data.grid || 1) + ' ' + data.size[1] * (data.grid || 1));
      btn.style.width = data.size[0] + 'px';
      btn.style.height = data.size[1] + 'px';
      paths = data.shapes.map(function (s) {
        var path = doc.createElementNS(NS, 'path');
        path.setAttribute('data-fill', s.fill);
        if (s.edge) { path.setAttribute('data-edge', ''); path.setAttribute('stroke-width', String(.7 * (data.grid || 1))); }
        return path;
      });
      svg.replaceChildren.apply(svg, paths);
      if (!was) {
        walkAt = t + between(pace.first);
        smallAt = t + between(pace.small);
        dozeIn = Math.round(between(pace.dozes));
      }
      plan = [];
      step = null;
      be(sleepy(t) ? 'asleep' : 'rest');
      now = flat[is === 'asleep' ? clips.sleep.poses[0] : 'rest'].slice();
      dirty = true;
      if (x !== null) { paint(); wake(); }
    }

    // Its room in the header, and whether it is wide enough to walk in.
    function place(left, width, walks) {
      lo = left;
      hi = left + width - w;
      box.style.left = left + 'px';
      box.style.width = width + 'px';
      if (x === null) x = Math.round(ends()[0] + (hi - ends()[0]) * (.25 + env.random() / 2));
      if (paused || env.calm()) x = Math.min(hi, Math.max(lo, x));
      paint();
      if (walks !== roam) {
        roam = walks;
        if (!walks && is === 'up') cut([settle]);
        else again();
      }
      if (x < lo || x > hi || !(raf || timer)) wake();
    }

    // The card is open, the keyboard is on it, or the apps are being arranged: it stays where it is.
    function hold(on) {
      if (held === on) return;
      held = on;
      if (on) { if (is === 'up') cut([settle]); return; }
      walkAt = Math.max(walkAt, env.now() + pace.quiet);
      again();
    }

    function notice() {
      var t = env.now();
      if (x === null || paused || env.calm() || t < noticeAt) return;
      noticeAt = t + pace.notice;
      if (is === 'asleep') { if (clips.stir) cut(play('stir').concat(breathe())); }
      else if (clips.notice) cut([settle].concat(play('notice'), settle));
    }

    // A button of the card. Asleep, it wakes for this and lies down again after it.
    function act(what) {
      if (x === null || (what.go && !(roam && top > 0))) return;
      near = looked = false;
      if (env.calm()) {
        if (what.go) { dir = far() > x ? 1 : -1; x = far(); }
        still();
      } else cut(what.go ? [function () { return stroll(far(), true); }] : [settle].concat(play(what.play), settle));
    }

    // A hidden page: nothing runs, and nothing starts the moment it is seen again.
    function pause(on) {
      if (paused === on) return;
      paused = on;
      if (on) { stop(); return; }
      walkAt = Math.max(walkAt, env.now() + pace.quiet);
      wake();
    }

    return {
      box: box, btn: btn, show: show, place: place, point: point, hold: hold, notice: notice, act: act, pause: pause, refresh: wake,
      destroy: function () { stop(); x = null; box.remove(); },
    };
  }

  root.LyraRunway = { create: create };
})(typeof window !== 'undefined' ? window : globalThis);
