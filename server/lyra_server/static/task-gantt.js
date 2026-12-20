// Lyra task-gantt.js: Interactive Visual Execution Gantt Timeline v2 & standalone SVG export.
// Lazy-loaded on first Task History dialog open. Zero HTML sinks, zero inline style attributes.
(function (root) {
  'use strict';

  var SVG_NS = 'http://www.w3.org/2000/svg';
  var MAX_ZOOM = 24;
  var VALID_STAGES = {
    intake: 1, spec: 1, build: 1, review: 1, qa: 1, release: 1, blocked: 1, other: 1,
  };
  var STAGE_LABELS = {
    intake: 'Intake',
    spec: 'Plan',
    build: 'Build',
    review: 'Review',
    qa: 'Test',
    release: 'Release',
    blocked: 'Blocked',
    other: 'Other',
  };
  var VERDICT_CHIPS = {
    changes_requested: { text: 'Changes requested', tone: 'hold', priority: 2 },
    failed: { text: 'Failed', tone: 'hold', priority: 2 },
    blocked: { text: 'Blocked', tone: 'blocked', priority: 3 },
    rolled_back: { text: 'Rolled back', tone: 'hold', priority: 2 },
    approved: { text: 'Approved', tone: 'pass', priority: 1 },
    passed: { text: 'Passed', tone: 'pass', priority: 1 },
    shipped: { text: 'Shipped', tone: 'pass', priority: 1 },
  };
  // Where a bar's facts come from (server `source`), in words. Anything else, or no source (a version 2 payload), says nothing.
  var PROVENANCE_TEXT = { record: 'Recorded', ci: 'CI', activity: 'From activity', text: 'Inferred from message text' };
  var TICK_STEPS = [10, 30, 60, 120, 300, 600, 900, 1800, 3600, 7200, 14400, 21600, 43200, 86400, 172800, 604800];
  var AVATAR_PALETTE = [
    '#3f37c9', '#0f6e66', '#b4233c', '#08704f', '#1d4fd8',
    '#7b2cbf', '#8a4b08', '#475569', '#be185d', '#0b6584',
  ];

  // Canonical M4 editorial palette tokens synced 1:1 with task-gantt.css (--tg-*).
  var PALETTE_TOKENS = {
    light: {
      bg: '#ffffff',
      card: '#ffffff',
      surface: '#f6f7f9',
      rulerBg: '#eef0f3',
      text: '#1f2328',
      muted: '#5f6368',
      line: '#e3e5e8',
      lineStrong: '#cdd1d6',
      grid: '#eef0f3',
      barText: '#ffffff',
      foldBg: '#e9ebef',
      foldStripe: '#cbd5e1',
      wait: '#64748b',
      scrubber: '#5b636e',
      scrubberBg: '#1f2328',
      scrubberFg: '#ffffff',
      stages: {
        intake: '#6b7078',
        spec: '#6d5a8c',
        build: '#3d5f8a',
        review: '#2f6f7e',
        qa: '#4a6f4f',
        release: '#85562e',
        blocked: '#9b3d3a',
        other: '#6b7078',
      },
      edges: null,
      chips: {
        pass: { bg: '#eef5f0', stroke: '#9ec2aa', text: '#235c38' },
        hold: { bg: '#faf3e6', stroke: '#d4b078', text: '#8a5410' },
        blocked: { bg: '#faeeed', stroke: '#d69b96', text: '#8f2e28' },
      },
      markers: {
        open: '#5b636e',
        gate: '#9a6522',
        live: '#2c6b64',
        done: '#2c6b64',
        now: '#335c85',
      },
    },
    dark: {
      bg: '#202124',
      card: '#202124',
      surface: '#121316',
      rulerBg: '#18191c',
      text: '#e8eaed',
      muted: '#9aa0a6',
      line: '#2f3136',
      lineStrong: '#3c4043',
      grid: '#26282c',
      barText: '#f1f3f5',
      foldBg: '#1b1c1f',
      foldStripe: '#2e3239',
      wait: '#9aa0a6',
      scrubber: '#9aa1ab',
      scrubberBg: '#e8eaed',
      scrubberFg: '#121316',
      stages: {
        intake: '#4b5563',
        spec: '#5e5082',
        build: '#38618c',
        review: '#2c6a78',
        qa: '#38664f',
        release: '#7a4e2d',
        blocked: '#8f3b35',
        other: '#575551',
      },
      edges: {
        intake: '#a0a6af',
        spec: '#b9a8d6',
        build: '#8fb0d9',
        review: '#7fb8c4',
        qa: '#9bc09f',
        release: '#d4a97c',
        blocked: '#dc8f8a',
        other: '#a0a6af',
      },
      chips: {
        pass: { bg: '#1f2e25', stroke: '#436b52', text: '#9ad0ad' },
        hold: { bg: '#30281b', stroke: '#785c32', text: '#e2bc7d' },
        blocked: { bg: '#331f1e', stroke: '#7d403b', text: '#e89c96' },
      },
      markers: {
        open: '#9aa1ab',
        gate: '#c99a54',
        live: '#64aba2',
        done: '#64aba2',
        now: '#7da6cf',
      },
    },
  };

  function pad2(n) {
    return n < 10 ? '0' + n : String(n);
  }

  function normStage(stage) {
    return VALID_STAGES[stage] ? stage : 'other';
  }

  function stageLabel(stage, gantt) {
    var s = normStage(stage);
    var map = gantt && gantt.view && gantt.view.stage_labels;
    if (map && map[s]) return String(map[s]);
    return STAGE_LABELS[s] || STAGE_LABELS.other;
  }

  function providerLabel(key) {
    if (!key) return '';
    if (root.LyraBrand && typeof root.LyraBrand.providerName === 'function') {
      return root.LyraBrand.providerName(key);
    }
    var s = String(key);
    return s.charAt(0).toUpperCase() + s.slice(1);
  }

  // Task #279: a model the agent's catalog knows shows by its Model-menu label, as on the Agents row.
  function modelName(person) {
    var B = root.LyraBoard;
    var agent = person.id != null && typeof root.agentById === 'function' ? root.agentById(person.id) : null;
    var m = agent && B && B.findModel ? B.findModel(B.modelCatalog(agent), person.model) : null;
    return m ? m.label : String(person.model);
  }

  function formatWorkerTooltip(person, opts) {
    if (!person) return '';
    var parts = [];
    var name = person.display_name || person.handle || '';
    if (name) parts.push(name);
    if (person.kind === 'human' || person.kind === 'owner' || person.kind === 'guest') {
      return parts.join(' · ');
    }
    var pName = person.provider
      ? ((opts && opts.providerName) ? opts.providerName(person.provider) : providerLabel(person.provider))
      : '';
    if (pName) parts.push(pName);
    if (person.model) parts.push(modelName(person));
    if (person.effort) parts.push('effort ' + String(person.effort));
    return parts.join(' · ');
  }

  function verdictChipMeta(verdict) {
    return (verdict && Object.prototype.hasOwnProperty.call(VERDICT_CHIPS, verdict) && VERDICT_CHIPS[verdict]) || null;
  }

  // "Recorded · live-20261211-262-1", "CI · run #118", "Inferred from message text". The reference is data the server chose
  // (a tag, a run, a row number), never message text; it is clipped and stripped of control characters all the same.
  function provenanceText(sp) {
    if (!sp || typeof sp.source !== 'string' || !Object.prototype.hasOwnProperty.call(PROVENANCE_TEXT, sp.source)) return '';
    var ref = typeof sp.ref === 'string' ? sp.ref.replace(/[\u0000-\u001f\u007f]/g, '').slice(0, 40) : '';
    return PROVENANCE_TEXT[sp.source] + (ref ? ' \u00b7 ' + ref : '');
  }

  // A bar named after its verdict ("Passed") next to a chip with the same word says it twice: name the bar by its stage then.
  function repeatsVerdict(label, meta) {
    return !!(meta && label && String(label).toLowerCase() === meta.text.toLowerCase());
  }

  function formatDuration(sec) {
    if (sec == null || !isFinite(Number(sec))) return '--';
    var n = Math.max(0, Math.round(Number(sec)));
    if (n < 60) return n + 's';
    var mins = Math.floor(n / 60);
    var remS = n % 60;
    if (mins < 60) return remS ? mins + 'm ' + pad2(remS) + 's' : mins + 'm';
    var hrs = Math.floor(mins / 60);
    var remM = mins % 60;
    if (hrs < 24) return remM ? hrs + 'h ' + remM + 'm' : hrs + 'h';
    var days = Math.floor(hrs / 24);
    var remH = hrs % 24;
    return remH ? days + 'd ' + remH + 'h' : days + 'd';
  }

  function formatElapsed(sec) {
    if (sec == null || !isFinite(Number(sec))) return '';
    return '+' + formatDuration(sec);
  }

  function dayIndex(ts, useUtc) {
    var d = new Date(Number(ts) * 1000);
    if (useUtc) {
      return Math.floor(Date.UTC(d.getUTCFullYear(), d.getUTCMonth(), d.getUTCDate()) / 86400000);
    }
    return Math.floor(Date.UTC(d.getFullYear(), d.getMonth(), d.getDate()) / 86400000);
  }

  function formatShortTime(ts, useUtc) {
    if (ts == null || !isFinite(Number(ts))) return '';
    var d = new Date(Number(ts) * 1000);
    var hh = useUtc ? d.getUTCHours() : d.getHours();
    var mm = useUtc ? d.getUTCMinutes() : d.getMinutes();
    return pad2(hh) + ':' + pad2(mm);
  }

  function formatTickLabel(ts, stepSec, useUtc, multiDay) {
    var d = new Date(Number(ts) * 1000);
    var monNames = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
    var mon = useUtc ? d.getUTCMonth() : d.getMonth();
    var day = useUtc ? d.getUTCDate() : d.getDate();
    var hh = useUtc ? d.getUTCHours() : d.getHours();
    var mm = useUtc ? d.getUTCMinutes() : d.getMinutes();
    var ss = useUtc ? d.getUTCSeconds() : d.getSeconds();
    if (stepSec >= 86400) {
      return day + ' ' + monNames[mon];
    }
    if (stepSec < 60) {
      return pad2(hh) + ':' + pad2(mm) + ':' + pad2(ss);
    }
    if (multiDay && hh === 0 && mm === 0) {
      return day + ' ' + monNames[mon] + ' · 00:00';
    }
    return pad2(hh) + ':' + pad2(mm);
  }

  function formatUtcOffset(ts, useUtc) {
    if (useUtc) return 'UTC';
    var ref = ts != null && isFinite(Number(ts)) ? new Date(Number(ts) * 1000) : new Date();
    var offMin = -ref.getTimezoneOffset();
    if (!offMin) return 'UTC';
    var sign = offMin > 0 ? '+' : '-';
    var absM = Math.abs(offMin);
    var hh = Math.floor(absM / 60);
    var mm = absM % 60;
    return 'UTC' + sign + hh + (mm ? ':' + pad2(mm) : '');
  }

  function formatDateRange(start, end, useUtc) {
    if (start == null || !isFinite(Number(start))) return '';
    var eTs = end != null ? Number(end) : Number(start);
    var ds = new Date(Number(start) * 1000);
    var de = new Date(eTs * 1000);
    var monNames = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
    var y1 = useUtc ? ds.getUTCFullYear() : ds.getFullYear();
    var m1 = useUtc ? ds.getUTCMonth() : ds.getMonth();
    var d1 = useUtc ? ds.getUTCDate() : ds.getDate();
    var y2 = useUtc ? de.getUTCFullYear() : de.getFullYear();
    var m2 = useUtc ? de.getUTCMonth() : de.getMonth();
    var d2 = useUtc ? de.getUTCDate() : de.getDate();
    var tz = formatUtcOffset(eTs, useUtc);
    var spanStr;
    if (y1 === y2 && m1 === m2 && d1 === d2) {
      spanStr = d1 + ' ' + monNames[m1] + ' ' + y1;
    } else if (y1 === y2 && m1 === m2) {
      spanStr = d1 + '–' + d2 + ' ' + monNames[m1] + ' ' + y1;
    } else if (y1 === y2) {
      spanStr = d1 + ' ' + monNames[m1] + ' – ' + d2 + ' ' + monNames[m2] + ' ' + y1;
    } else {
      spanStr = d1 + ' ' + monNames[m1] + ' ' + y1 + ' – ' + d2 + ' ' + monNames[m2] + ' ' + y2;
    }
    return spanStr + ' · ' + tz;
  }

  function defaultViewMode(gantt, sessionPref) {
    if (sessionPref === 'timeline' || sessionPref === 'log') return sessionPref;
    if (!gantt || gantt.data_source !== 'hybrid') return 'log';
    var totalSpans = 0;
    (gantt.lanes || []).forEach(function (ln) {
      totalSpans += (ln.spans || []).length;
    });
    return totalSpans >= 3 ? 'timeline' : 'log';
  }

  function computeMaxZoom(windowObj, viewportTrackW) {
    var baseW = Math.max(240, Number(viewportTrackW) || 760);
    var byCanvas = Math.max(1, Math.floor(32000 / baseW));
    var wStart = windowObj && windowObj.start != null ? Number(windowObj.start) : 0;
    var wEnd = windowObj && windowObj.end != null ? Number(windowObj.end) : wStart + 1;
    var folds = (windowObj && Array.isArray(windowObj.folds)) ? windowObj.folds : [];
    var foldSum = folds.reduce(function (acc, f) {
      var s = Math.max(wStart, Number(f.start) || 0);
      var e = Math.min(wEnd, Number(f.end) || 0);
      return acc + Math.max(0, e - s);
    }, 0);
    var activeSec = Math.max(60, (wEnd - wStart) - foldSum);
    // Target ~60px per 10s tick at top zoom when the task span warrants it.
    var byTenSec = Math.max(4, Math.ceil((activeSec / 10) * 60 / baseW));
    return Math.max(2, Math.min(MAX_ZOOM, byCanvas, byTenSec));
  }

  // Maps window timestamps [start, end] onto pixel range [padL, trackW - padR],
  // keeping fixed compact fold breaks at 1x while gently uncompressing when zoomed,
  // and exposes axis.fromX(px) for exact cursor-anchored zoom & hover scrubbing.
  function buildFoldAxis(windowObj, trackW, opts) {
    var cfg = opts || {};
    var width = Math.max(120, Number(trackW) || 760);
    var phone = !!cfg.phone;
    var zoom = Math.max(1, Number(cfg.zoom) || 1);
    var padL = cfg.padL != null ? Number(cfg.padL) : (phone ? 8 : 12);
    var padR = cfg.padR != null ? Number(cfg.padR) : (phone ? 8 : 12);
    var wStart = windowObj && windowObj.start != null ? Number(windowObj.start) : 0;
    var wEnd = windowObj && windowObj.end != null ? Number(windowObj.end) : wStart + 1;
    if (wEnd <= wStart) wEnd = wStart + 1;
    var usableW = Math.max(40, width - padL - padR);
    var useUtc = !!cfg.utc;

    var rawFolds = (windowObj && Array.isArray(windowObj.folds) ? windowObj.folds : [])
      .map(function (f) {
        var s = Math.max(wStart, Number(f.start));
        var e = Math.min(wEnd, Number(f.end));
        return e > s ? { start: s, end: e } : null;
      })
      .filter(Boolean)
      .sort(function (a, b) { return a.start - b.start; });

    var folds = [];
    rawFolds.forEach(function (f) {
      if (folds.length && f.start <= folds[folds.length - 1].end) {
        folds[folds.length - 1].end = Math.max(folds[folds.length - 1].end, f.end);
      } else {
        folds.push({ start: f.start, end: f.end });
      }
    });

    var baseFoldPx = cfg.foldPx != null ? Number(cfg.foldPx) : (phone ? 16 : 26);
    var foldPx = zoom > 1
      ? Math.min(72, Math.round(baseFoldPx * (1 + (zoom - 1) * 0.15)))
      : baseFoldPx;
    if (folds.length > 0 && folds.length * foldPx > usableW * 0.55) {
      foldPx = Math.max(8, (usableW * 0.55) / folds.length);
    }

    var activeSegs = [];
    var cursor = wStart;
    var totalActiveSec = 0;
    folds.forEach(function (f) {
      if (f.start > cursor) {
        activeSegs.push({ start: cursor, end: f.start });
        totalActiveSec += (f.start - cursor);
      }
      cursor = Math.max(cursor, f.end);
    });
    if (wEnd > cursor) {
      activeSegs.push({ start: cursor, end: wEnd });
      totalActiveSec += (wEnd - cursor);
    }

    var activePxTotal = Math.max(10, usableW - folds.length * foldPx);
    var pxPerSec = totalActiveSec > 0 ? activePxTotal / totalActiveSec : 0;

    var pieces = [];
    var pxCur = padL;
    var tCur = wStart;
    folds.forEach(function (f) {
      if (f.start > tCur) {
        var sw = (f.start - tCur) * pxPerSec;
        pieces.push({ kind: 'active', start: tCur, end: f.start, x: pxCur, w: sw });
        pxCur += sw;
      }
      var dDiff = dayIndex(f.end, useUtc) - dayIndex(f.start, useUtc);
      pieces.push({
        kind: 'fold',
        start: f.start,
        end: f.end,
        x: pxCur,
        w: foldPx,
        label: formatDuration(f.end - f.start) + ' idle',
        compactLabel: formatDuration(f.end - f.start),
        dayLabel: dDiff >= 1 ? (dDiff === 1 ? '+1 day' : '+' + dDiff + ' days') : null,
      });
      pxCur += foldPx;
      tCur = f.end;
    });
    if (wEnd > tCur) {
      var tailW = (wEnd - tCur) * pxPerSec;
      pieces.push({ kind: 'active', start: tCur, end: wEnd, x: pxCur, w: tailW });
    }
    if (!pieces.length) {
      pieces.push({ kind: 'active', start: wStart, end: wEnd, x: padL, w: activePxTotal });
    }

    var foldBoxes = pieces.filter(function (p) { return p.kind === 'fold'; }).map(function (p) {
      return {
        start: p.start,
        end: p.end,
        x: p.x,
        width: p.w,
        label: p.label,
        compactLabel: p.compactLabel,
        dayLabel: p.dayLabel,
      };
    });

    function toX(ts) {
      var t = Number(ts);
      if (!isFinite(t) || t <= wStart) return padL;
      if (t >= wEnd) return padL + usableW;
      for (var i = 0; i < pieces.length; i += 1) {
        var p = pieces[i];
        if (t < p.start) return p.x;
        if (t <= p.end) {
          if (p.kind === 'fold') {
            if (t === p.start) return p.x;
            if (t === p.end) return p.x + p.w;
            var fSpan = p.end - p.start;
            return fSpan > 0 ? p.x + ((t - p.start) / fSpan) * p.w : p.x;
          }
          var aSpan = p.end - p.start;
          return aSpan > 0 ? p.x + ((t - p.start) / aSpan) * p.w : p.x;
        }
      }
      return padL + usableW;
    }

    function fromX(px) {
      var x = Number(px);
      if (!isFinite(x) || x <= padL) return wStart;
      if (x >= padL + usableW) return wEnd;
      for (var i = 0; i < pieces.length; i += 1) {
        var p = pieces[i];
        var pEnd = p.x + p.w;
        if (x <= pEnd || i === pieces.length - 1) {
          if (p.w <= 0) return p.start;
          var frac = Math.max(0, Math.min(1, (x - p.x) / p.w));
          return p.start + frac * (p.end - p.start);
        }
      }
      return wEnd;
    }

    function foldAtX(px) {
      var x = Number(px);
      for (var i = 0; i < foldBoxes.length; i += 1) {
        var fb = foldBoxes[i];
        if (x >= fb.x && x <= fb.x + fb.width) return fb;
      }
      return null;
    }

    return {
      toX: toX,
      fromX: fromX,
      foldAtX: foldAtX,
      foldBoxes: foldBoxes,
      pieces: pieces,
      totalActiveSec: totalActiveSec,
      trackW: width,
      padL: padL,
      padR: padR,
      usableW: usableW,
      start: wStart,
      end: wEnd,
      zoom: zoom,
    };
  }

  function estimatePillWidth(text) {
    return Math.round(String(text || '').length * 6.2 + 16);
  }

  function intervalsOverlap(a0, a1, b0, b1) {
    return a0 < b1 && a1 > b0;
  }

  function isSlotFree(occupied, a0, a1, minX, maxX) {
    if (a0 < minX || a1 > maxX) return false;
    for (var i = 0; i < occupied.length; i += 1) {
      if (intervalsOverlap(a0, a1, occupied[i][0], occupied[i][1])) return false;
    }
    return true;
  }

  function alignFirstTick(segStart, stepSec, useUtc) {
    if (stepSec < 86400) {
      return Math.ceil(segStart / stepSec) * stepSec;
    }
    // Calendar-midnight alignment for daily+ steps.
    var d = new Date(Number(segStart) * 1000);
    var dayStep = Math.max(1, Math.round(stepSec / 86400));
    var mid = useUtc
      ? Date.UTC(d.getUTCFullYear(), d.getUTCMonth(), d.getUTCDate()) / 1000
      : Math.floor(new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime() / 1000);
    while (mid < segStart) {
      mid += 86400 * dayStep;
    }
    return mid;
  }

  // Computes per-segment ruler ticks at 10s..1w cadence, guaranteed >= minGapPx apart,
  // clearing folds & markers cleanly (never exhausting a fixed iteration cap across large folds).
  function computeTicks(axis, windowObj, markers, opts) {
    var cfg = opts || {};
    var minGapPx = cfg.minGapPx != null ? Number(cfg.minGapPx) : (cfg.phone ? 52 : 56);
    var foldPad = cfg.foldClearancePx != null ? Number(cfg.foldClearancePx) : 20;
    var markerPad = cfg.markerClearancePx != null ? Number(cfg.markerClearancePx) : 20;
    var useUtc = !!cfg.utc;

    var wStart = windowObj && windowObj.start != null ? Number(windowObj.start) : axis.start;
    var wEnd = windowObj && windowObj.end != null ? Number(windowObj.end) : axis.end;
    if (wEnd <= wStart) return [];

    var activePieces = (axis.pieces || []).filter(function (p) { return p.kind === 'active' && p.w > 1; });
    var secPerPx = 60;
    if (axis.totalActiveSec > 0 && activePieces.length) {
      var totPx = activePieces.reduce(function (s, p) { return s + p.w; }, 0);
      if (totPx > 0) secPerPx = axis.totalActiveSec / totPx;
    }

    var minStepSec = minGapPx * secPerPx;
    var step = TICK_STEPS[TICK_STEPS.length - 1];
    for (var i = 0; i < TICK_STEPS.length; i += 1) {
      if (TICK_STEPS[i] >= minStepSec) {
        step = TICK_STEPS[i];
        break;
      }
    }

    var markerAnchors = cfg.skipMarkerClearance ? [] : (markers || []).map(function (m) {
      return axis.toX(m.at);
    });
    var multiDay = dayIndex(wEnd, useUtc) > dayIndex(wStart, useUtc);
    var folds = axis.foldBoxes || [];
    var extraClear = cfg.occupied || [];
    var ticks = [];
    var lastX = -Infinity;

    activePieces.forEach(function (seg) {
      var s0 = Math.max(wStart, seg.start);
      var s1 = Math.min(wEnd, seg.end);
      if (s1 <= s0) return;
      var t = alignFirstTick(s0, step, useUtc);
      for (var iter = 0; t <= s1 && iter < 600; t += step, iter += 1) {
        var x = axis.toX(t);
        if (x < axis.padL + 10 || x > axis.trackW - axis.padR - 10) continue;
        if (x - lastX < minGapPx) continue;

        var nearFold = false;
        for (var fj = 0; fj < folds.length; fj += 1) {
          if (x >= folds[fj].x - foldPad && x <= folds[fj].x + folds[fj].width + foldPad) {
            nearFold = true;
            break;
          }
        }
        if (nearFold) continue;

        var nearMarker = false;
        for (var mi = 0; mi < markerAnchors.length; mi += 1) {
          if (Math.abs(x - markerAnchors[mi]) < markerPad) {
            nearMarker = true;
            break;
          }
        }
        if (nearMarker) continue;

        var lbl = formatTickLabel(t, step, useUtc, multiDay);
        var halfW = Math.round(lbl.length * 3.2 + 4);
        if (!isSlotFree(extraClear, x - halfW, x + halfW, axis.padL + 4, axis.trackW - axis.padR - 4)) {
          continue;
        }

        ticks.push({ at: t, x: x, label: lbl, stepSec: step });
        lastX = x;
      }
    });

    return ticks;
  }

  function computeBarLabel(span, barX, barW, trackW, opts) {
    var cfg = opts || {};
    var dur = formatDuration(Math.max(0, Number(span.end) - Number(span.start)));
    var shortLbl = String(span.label || '');
    var fullLbl = shortLbl ? shortLbl + ' · ' + dur : dur;
    var charW = cfg.charW != null ? Number(cfg.charW) : 6.4;
    var leadPad = cfg.leadPad != null ? Number(cfg.leadPad) : 0;
    var rightLimit = cfg.rightLimit != null ? Number(cfg.rightLimit) : trackW - 4;
    var availW = Math.max(0, barW - leadPad);
    var fullW = fullLbl.length * charW + 10;
    var shortW = shortLbl.length * charW + 10;
    var durW = dur.length * charW + 6;
    var centerX = barX + leadPad + availW / 2;

    if (availW >= fullW) {
      return { mode: 'inside', text: fullLbl, x: centerX, anchor: 'middle' };
    }
    if (shortLbl && availW >= shortW) {
      return { mode: 'inside', text: shortLbl, x: centerX, anchor: 'middle' };
    }
    if (availW >= durW + 6) {
      return { mode: 'inside', text: dur, x: centerX, anchor: 'middle' };
    }
    if (barX + barW + 5 + durW <= rightLimit) {
      return { mode: 'outside-right', text: dur, x: barX + barW + 5, anchor: 'start', w: durW };
    }
    return { mode: 'none', text: '', x: barX, anchor: 'start', suppressed: true };
  }

  function computeChipPlacement(barX, barW, chipW, trackW, opts) {
    var cfg = opts || {};
    var pad = cfg.pad != null ? Number(cfg.pad) : 4;
    var prevRight = cfg.prevRight != null ? Number(cfg.prevRight) : pad;
    var maxX = Math.max(pad, trackW - pad - chipW);
    var rightX = barX + barW + 4;
    if (rightX <= maxX) {
      return { x: rightX, side: 'right', clipped: false };
    }
    var leftX = barX - 4 - chipW;
    if (leftX >= Math.max(pad, prevRight + 2)) {
      return { x: leftX, side: 'left', clipped: false };
    }
    return { x: Math.max(pad, maxX), side: 'clamped', clipped: true };
  }

  // Deterministic two-pass per-lane solver: assigns subtracks only when bars overlap horizontally,
  // seeds fixed occupancy (bars + folds + dots), places priority verdict chips (falling back to a
  // 5px docked pip if tightly bounded), and suppresses colliding outside duration labels cleanly.
  function stageNameForLane(lane) {
    return (lane && lane.label) || STAGE_LABELS[normStage(lane && lane.stage)];
  }

  function computeLaneLayout(lane, axis, opts) {
    var cfg = opts || {};
    var trackW = axis.trackW;
    var baseH = cfg.trackH != null ? Number(cfg.trackH) : 36;
    var subtrackH = cfg.subtrackH != null ? Number(cfg.subtrackH) : 28;
    var barH = cfg.barH != null ? Number(cfg.barH) : 22;
    var people = (lane && Array.isArray(lane.people)) ? lane.people : [];
    var personById = {};
    people.forEach(function (p) {
      if (p && p.id != null) personById[p.id] = p;
    });
    var showBarActor = people.length > 1;

    var dots = (lane && Array.isArray(lane.dots) ? lane.dots : []).map(function (d) {
      return { dot: d, x: axis.toX(d.at) };
    });

    var indexed = (lane && Array.isArray(lane.spans) ? lane.spans : []).map(function (sp, idx) {
      var x0 = axis.toX(sp.start);
      var x1 = axis.toX(sp.end);
      var barW = Math.max(6, x1 - x0);
      if (x0 + barW > trackW - axis.padR) {
        x0 = Math.max(axis.padL, trackW - axis.padR - barW);
      }
      var dur = Math.max(0, Number(sp.end) - Number(sp.start));
      var durTxt = formatDuration(dur);
      var waitX = (sp.wait_start != null && Number(sp.wait_start) < Number(sp.start))
        ? axis.toX(sp.wait_start) : null;
      var actor = sp.actor_id != null ? personById[sp.actor_id] || null : null;
      return {
        span: sp,
        spanIdx: idx,
        actor: actor,
        barX: x0,
        barW: barW,
        waitX: waitX,
        dur: dur,
        durTxt: durTxt,
        row: 0,
        lbl: null,
        chip: null,
      };
    }).sort(function (a, b) {
      return (a.barX - b.barX) || ((a.barX + a.barW) - (b.barX + b.barW)) || (a.spanIdx - b.spanIdx);
    });

    // Greedy subtrack packing for overlapping bars.
    var rowEnds = [];
    indexed.forEach(function (it) {
      var chosen = -1;
      for (var r = 0; r < rowEnds.length; r += 1) {
        if (it.barX >= rowEnds[r] + 2) {
          chosen = r;
          break;
        }
      }
      if (chosen < 0) {
        chosen = rowEnds.length;
        rowEnds.push(-Infinity);
      }
      it.row = chosen;
      rowEnds[chosen] = it.barX + it.barW;
    });

    var rowCount = Math.max(1, rowEnds.length);
    var laneH = rowCount > 1 ? Math.max(baseH, rowCount * subtrackH + 8) : baseH;
    var rowTopPad = rowCount > 1 ? Math.round((laneH - rowCount * subtrackH) / 2) : 0;
    var dotCy = Math.round(laneH / 2);

    // Pass 1 & 2 per subtrack row.
    for (var rowIdx = 0; rowIdx < rowCount; rowIdx += 1) {
      var slotH = rowCount > 1 ? subtrackH : baseH;
      var slotY = rowCount > 1 ? (rowTopPad + rowIdx * subtrackH) : 0;
      var slotCenterY = Math.round(slotY + slotH / 2);
      var rowItems = indexed.filter(function (it) { return it.row === rowIdx; });
      var occ = [];
      (axis.foldBoxes || []).forEach(function (fb) {
        occ.push([fb.x - 2, fb.x + fb.width + 2]);
      });
      if (Math.abs(slotCenterY - dotCy) <= 14) {
        dots.forEach(function (d) {
          occ.push([d.x - 5, d.x + 5]);
        });
      }
      rowItems.forEach(function (it) {
        occ.push([it.barX - 2, it.barX + it.barW + 2]);
        // The queue-wait lead-in is drawn from waitX to the bar: chips and labels must not sit across it.
        if (it.waitX != null && it.barX - it.waitX >= 2) occ.push([it.waitX - 2, it.barX]);
      });

      // Compute inside-bar labels first (zero external footprint).
      rowItems.forEach(function (it) {
        var lead = (showBarActor && it.actor && it.barW >= 46) ? 15 : 0;
        var trial = computeBarLabel(it.span, it.barX, it.barW, trackW, {
          leadPad: lead,
          rightLimit: -1, // defer outside-right placement until chips are placed
        });
        it._leadPad = lead;
        it.lbl = trial;
      });

      // Priority verdict chips: HOLD / BLOCKED / ROLLED BACK before PASS.
      var chipCands = rowItems.filter(function (it) { return !!verdictChipMeta(it.span.verdict); });
      chipCands.sort(function (a, b) {
        var pa = verdictChipMeta(a.span.verdict).priority;
        var pb = verdictChipMeta(b.span.verdict).priority;
        if (pa !== pb) return pb - pa;
        return a.barX - b.barX;
      });

      chipCands.forEach(function (it) {
        var meta = verdictChipMeta(it.span.verdict);
        var chipW = Math.round(meta.text.length * 6.2 + 12);
        var rx = it.barX + it.barW + 4;
        var lx = it.barX - 4 - chipW;
        var waitClearLeft = it.waitX == null || it.waitX <= lx - 4 || (it.barX - it.waitX) < 3;
        var placed = false;

        if (isSlotFree(occ, rx, rx + chipW + 2, 4, trackW - 4)) {
          it.chip = { mode: 'chip', meta: meta, x: rx, w: chipW, side: 'right' };
          occ.push([rx - 2, rx + chipW + 2]);
          placed = true;
        } else if (waitClearLeft && isSlotFree(occ, lx - 2, lx + chipW, 4, trackW - 4)) {
          it.chip = { mode: 'chip', meta: meta, x: lx, w: chipW, side: 'left' };
          occ.push([lx - 2, lx + chipW + 2]);
          placed = true;
        }

        if (!placed) {
          // Crowded (<24px clear edge space): dock a quiet 5px pip cleanly inside/flush on bar end.
          it.chip = {
            mode: 'pip',
            meta: meta,
            x: Math.max(it.barX + 1, it.barX + it.barW - 5.5),
            yOffset: 2.5,
            w: 5,
            suppressed: true,
          };
        }
      });

      // A chip that spells the verdict makes the same word inside the bar a repeat: the bar shows its stage instead.
      rowItems.forEach(function (it) {
        if (!it.chip || it.chip.mode !== 'chip' || !repeatsVerdict(it.span.label, it.chip.meta)) return;
        it.lbl = computeBarLabel({ start: it.span.start, end: it.span.end, label: stageNameForLane(lane) },
          it.barX, it.barW, trackW, { leadPad: it._leadPad || 0, rightLimit: -1 });
      });

      // Outside-right duration labels for remaining narrow bars (zero overlap against occ).
      rowItems.forEach(function (it) {
        if (it.lbl && it.lbl.mode === 'inside') return;
        var ox = (it.chip && it.chip.mode === 'chip' && it.chip.side === 'right')
          ? (it.chip.x + it.chip.w + 4)
          : (it.barX + it.barW + 5);
        var durW = Math.ceil(it.durTxt.length * 6.3 + 4);
        if (isSlotFree(occ, ox, ox + durW, 4, trackW - 4)) {
          it.lbl = { mode: 'outside-right', text: it.durTxt, x: ox, anchor: 'start', w: durW };
          occ.push([ox - 2, ox + durW + 2]);
        } else {
          it.lbl = { mode: 'none', text: '', x: it.barX, anchor: 'start', suppressed: true };
        }
      });

      // Compute Y coordinates for each item in this subtrack.
      rowItems.forEach(function (it) {
        it.barY = Math.round(slotY + (slotH - barH) / 2);
        it.slotCenterY = slotCenterY;
      });
    }

    return {
      rowCount: rowCount,
      laneH: laneH,
      barH: barH,
      showBarActor: showBarActor,
      items: indexed,
      dots: dots,
    };
  }

  function formatPersonList(people) {
    return (people || []).map(function (p) {
      return (p && (p.display_name || p.handle)) || '';
    }).filter(Boolean).join(' / ');
  }

  function decorateMarkers(markers, useUtc) {
    return (markers || []).map(function (m) {
      var text = m.text;
      if ((m.kind === 'open' && text === 'Open')
          || (m.kind === 'live' && (text === 'Live' || text === 'Shipped'))
          || (m.kind === 'done' && text === 'Done')) {
        text = text + ' ' + formatShortTime(m.at, useUtc);
      }
      return { kind: m.kind, at: m.at, text: text };
    });
  }

  function laneSheetKey(lane) {
    var ids = (lane && lane.people ? lane.people : []).map(function (p) {
      return p && (p.id != null ? String(p.id) : (p.handle || ''));
    }).join(',');
    return normStage(lane && lane.stage) + ':' + ids;
  }

  function kpiDisplaySub(k, gantt, opts) {
    var cfg = opts || {};
    var useUtc = !!cfg.utc;
    var phone = !!cfg.phone;
    if ((k.key === 'open_to_live' || k.key === 'open_to_done' || k.key === 'open_to_now')
        && k.idle_sec != null && k.idle_sec > 0) {
      if (phone) return formatDuration(k.idle_sec) + ' idle';
      var overnight = (gantt && gantt.window && Array.isArray(gantt.window.folds) ? gantt.window.folds : []).some(function (f) {
        return dayIndex(f.end, useUtc) > dayIndex(f.start, useUtc);
      });
      return formatDuration(k.idle_sec) + ' idle' + (overnight ? ' overnight' : '');
    }
    if (k.key === 'gate_to_live' && phone && k.rel_ref) {
      return String(k.rel_ref);
    }
    return k.sub || '';
  }

  function resolveFootnote(gantt) {
    var folds = gantt && gantt.window && Array.isArray(gantt.window.folds) ? gantt.window.folds : [];
    var foldMin = (gantt && gantt.window && gantt.window.fold_min_sec != null)
      ? Number(gantt.window.fold_min_sec)
      : 3600;
    var foldDesc = foldMin >= 3600
      ? (Math.round(foldMin / 3600) + ' h')
      : (Math.round(foldMin / 60) + ' min');
    if (foldMin === 3600) foldDesc = '60 min';
    var base = gantt && gantt.data_source === 'history_only'
      ? ''
      : ('Bars run from handoff to reply in the task chat.' +
         (folds.length ? (' Gaps over ' + foldDesc + ' are folded.') : ''));
    if (gantt && gantt.footnote) {
      return base ? base + ' ' + gantt.footnote : String(gantt.footnote);
    }
    return base;
  }

  function svgEl(doc, tag, attrs, text) {
    var node = doc.createElementNS(SVG_NS, tag);
    if (attrs) {
      Object.keys(attrs).forEach(function (k) {
        if (attrs[k] != null) node.setAttribute(k, String(attrs[k]));
      });
    }
    if (text != null) node.textContent = String(text);
    return node;
  }

  function htmlEl(doc, tag, cls, text) {
    var node = doc.createElement(tag);
    if (cls) node.className = cls;
    if (text != null) node.textContent = String(text);
    return node;
  }

  function kpiDisplayValue(k) {
    if (k.text != null) return String(k.text);
    return formatDuration(k.value_sec);
  }

  function kpiToneClass(key) {
    if (key === 'open_to_live' || key === 'open_to_done' || key === 'open_to_now') return 'is-headline';
    if (key === 'creation_work' || key === 'active_work') return 'is-work';
    if (key === 'review_time' || key === 'hold_to_pass') return 'is-review';
    return 'is-deploy';
  }

  function hashStr(str) {
    var h = 0x811c9dc5;
    for (var i = 0; i < str.length; i += 1) {
      h ^= str.charCodeAt(i);
      h = Math.imul(h, 0x01000193) >>> 0;
    }
    return h >>> 0;
  }

  function personInitials(person) {
    var src = String((person && (person.display_name || person.handle)) || '?').trim();
    if (!src) return '?';
    var parts = src.split(/[\s._-]+/).filter(Boolean);
    if (parts.length === 1) return parts[0].slice(0, 1).toUpperCase();
    return (parts[0].slice(0, 1) + parts[parts.length - 1].slice(0, 1)).toUpperCase();
  }

  function avatarColors(person) {
    if (root.LyraAvatar && typeof root.LyraAvatar.spec === 'function') {
      try {
        var sp = root.LyraAvatar.spec(person);
        return { bg: sp.bg, fg: sp.fg, text: sp.text };
      } catch (_e) { /* fall through */ }
    }
    var key = String((person && (person.handle || person.id)) || '?');
    return {
      bg: AVATAR_PALETTE[hashStr(key) % AVATAR_PALETTE.length],
      fg: '#ffffff',
      text: personInitials(person),
    };
  }

  // Draws diagonal hatch lines strictly inside box [x, y, w, h] (zero <pattern>/url(#) refs).
  function drawFoldHatch(doc, parent, x, y, w, h, lineCls, strokeColor) {
    var step = 6;
    for (var dx = -h; dx < w + h; dx += step) {
      var x1 = x + dx;
      var y1 = y + h;
      var x2 = x + dx + h;
      var y2 = y;
      if (x2 < x || x1 > x + w) continue;
      if (x1 < x) {
        y1 -= (x - x1);
        x1 = x;
      }
      if (x2 > x + w) {
        y2 += (x2 - (x + w));
        x2 = x + w;
      }
      if (y1 <= y2) continue;
      var attrs = {
        x1: Math.round(x1 * 10) / 10,
        y1: Math.round(y1 * 10) / 10,
        x2: Math.round(x2 * 10) / 10,
        y2: Math.round(y2 * 10) / 10,
      };
      if (lineCls) attrs.class = lineCls;
      if (strokeColor) {
        attrs.stroke = strokeColor;
        attrs['stroke-width'] = '1';
      }
      parent.appendChild(svgEl(doc, 'line', attrs));
    }
  }

  // Flush milestone capsule alignment: Open left-flush with its dashed stem,
  // right-side markers (Release gate / Live / Done / Now) right-flush with their dashed stem;
  // stacks onto Row 1 automatically when close.
  // Phone ruler: where an overnight "+1 day" label can sit without touching a milestone pill or a tick label.
  // Returns {x, y} or null when no clear spot exists (the fold width is still in the lane sheet).
  function placePhoneFoldDay(fb, pills, hasStacked, ticks, trackW, prH) {
    if (!fb || !fb.dayLabel) return null;
    var tw = String(fb.dayLabel).length * 6 + 6;
    var cx = Math.max(tw / 2 + 2, Math.min(trackW - tw / 2 - 2, fb.x + fb.width / 2));
    var x0 = cx - tw / 2;
    var x1 = cx + tw / 2;
    function hits(list, band) {
      return list.some(function (b) { return x0 < b.x1 + 2 && x1 > b.x0 - 2 && band[0] < b.y1 && band[1] > b.y0; });
    }
    var boxes = (pills || []).map(function (m) {
      var top = m.row === 0 ? 3 : 23;
      return { x0: m.pillX, x1: m.pillX + m.pillW, y0: top, y1: top + 18 };
    });
    (ticks || []).forEach(function (tk) {
      var w = String(tk.label || '').length * 5.6 + 4;
      boxes.push({ x0: tk.x - w / 2, x1: tk.x + w / 2, y0: prH - 18, y1: prH - 4 });
    });
    if (!hits(boxes, [4, 16])) return { x: cx, y: 14 };
    if (!hasStacked && !hits(boxes, [22, 33])) return { x: cx, y: 32 };
    return null;
  }

  function layoutMarkers(markers, axis, trackW) {
    var source = markers || [];
    var liveTotal = source.filter(function (m) { return m.kind === 'live'; }).length;
    var ordinals = [];
    var seen = 0;
    source.forEach(function (m) { ordinals.push(m.kind === 'live' ? ++seen : 0); });

    function place(compact) {
      var list = source.map(function (m, idx) {
        var text = m.text;
        // Several releases in one window: the tag moves to the Release bars, the pill keeps "Shipped 2".
        if (compact && m.kind === 'live') text = liveTotal > 1 ? 'Shipped ' + ordinals[idx] : 'Shipped';
        var ax = axis.toX(m.at);
        var pw = Math.min(trackW - 12, Math.max(40, estimatePillWidth(text)));
        var px;
        if (m.kind === 'open') {
          px = Math.max(4, Math.min(trackW - pw - 4, ax));
        } else {
          var rightAlignX = ax - pw;
          px = rightAlignX >= 4 ? rightAlignX : Math.max(4, Math.min(trackW - pw - 4, ax));
        }
        return { kind: m.kind, at: m.at, text: text, anchorX: ax, pillX: px, pillW: pw, row: 0, idx: idx };
      });
      // Open, ships and the terminal marker first, then gates; each takes the first of the two ruler rows where it clears
      // every pill already there. Only when neither row is free is the layout not clean.
      var rows = [[], []];
      var clean = true;
      function put(item) {
        var gap = item.kind === 'gate' ? 6 : 4;
        var chosen = -1;
        for (var r = 0; r < rows.length && chosen < 0; r++) {
          var free = !rows[r].some(function (other) {
            return intervalsOverlap(item.pillX - gap, item.pillX + item.pillW + gap, other.pillX, other.pillX + other.pillW);
          });
          if (free) chosen = r;
        }
        if (chosen < 0) { clean = false; chosen = 1; }
        item.row = chosen;
        rows[chosen].push(item);
      }
      list.filter(function (item) { return item.kind !== 'gate'; }).forEach(put);
      list.filter(function (item) { return item.kind === 'gate'; }).forEach(put);
      return { list: list, clean: clean };
    }

    var full = place(false);
    if (full.clean || liveTotal < 2) return full.list;
    return place(true).list;
  }

  // Computes Band 2 fold labels cleanly inside the bottom band of the ruler, sharing one
  // horizontal occupancy list with time ticks so zero overlaps can ever occur.
  function computeRulerBand2Layout(axis, windowObj, markers, opts) {
    var trackW = axis.trackW;
    var foldOcc = [];
    var foldLabels = [];
    (axis.foldBoxes || []).forEach(function (fb) {
      var text = fb.compactLabel || fb.label;
      var estW = Math.round(text.length * 6.0 + 10);
      var fcx = Math.max(estW / 2 + 4, Math.min(trackW - estW / 2 - 4, fb.x + fb.width / 2));
      var a0 = fcx - estW / 2;
      var a1 = fcx + estW / 2;
      if (isSlotFree(foldOcc, a0 - 3, a1 + 3, 2, trackW - 2)) {
        foldOcc.push([a0 - 3, a1 + 3]);
        foldLabels.push({ x: fcx, text: text, fb: fb });
      }
    });
    var tickOpts = {};
    if (opts) {
      Object.keys(opts).forEach(function (k) { tickOpts[k] = opts[k]; });
    }
    tickOpts.occupied = foldOcc;
    // Two-band desktop ruler separates capsules (Band 1) cleanly from ticks (Band 2).
    if (!tickOpts.phone) tickOpts.skipMarkerClearance = true;
    var ticks = computeTicks(axis, windowObj, markers, tickOpts);
    return { foldLabels: foldLabels, ticks: ticks };
  }

  // Renders track primitives for one lane (reused between live interactive chart & SVG export).
  function renderLaneTrack(doc, group, lane, laneIdx, axis, opts) {
    var trackW = axis.trackW;
    var layout = opts.layout || computeLaneLayout(lane, axis, opts);
    var trackH = layout.laneH;
    var barH = layout.barH;
    var stage = normStage(lane.stage);
    var stageName = lane.label || stageLabel(stage, opts.gantt);
    var peopleStr = formatPersonList(lane.people);
    var barNodes = [];
    var staticSvg = !!opts.staticSvg;
    var palette = opts.palette || null;

    if (opts.dividerTop) {
      var divAttrs = { x1: 0, y1: 0.5, x2: trackW, y2: 0.5, class: 'tg-lane-divider' };
      if (staticSvg && palette) divAttrs.stroke = palette.line;
      group.appendChild(svgEl(doc, 'line', divAttrs));
    }

    (opts.ticks || []).forEach(function (tk) {
      var gAttrs = { x1: tk.x, y1: 0, x2: tk.x, y2: trackH, class: 'tg-grid-line' };
      if (staticSvg && palette) gAttrs.stroke = palette.grid;
      group.appendChild(svgEl(doc, 'line', gAttrs));
    });

    if (!opts.skipFolds) {
      (axis.foldBoxes || []).forEach(function (fb) {
        var fAttrs = { x: fb.x, y: 0, width: fb.width, height: trackH, class: 'tg-fold-rect' };
        if (staticSvg && palette) fAttrs.fill = palette.foldBg;
        group.appendChild(svgEl(doc, 'rect', fAttrs));
        drawFoldHatch(
          doc, group, fb.x, 0, fb.width, trackH,
          staticSvg ? null : 'tg-fold-hatch',
          staticSvg && palette ? palette.foldStripe : null
        );
        var e1 = { x1: fb.x, y1: 0, x2: fb.x, y2: trackH, class: 'tg-fold-edge' };
        var e2 = { x1: fb.x + fb.width, y1: 0, x2: fb.x + fb.width, y2: trackH, class: 'tg-fold-edge' };
        if (staticSvg && palette) { e1.stroke = palette.lineStrong; e2.stroke = palette.lineStrong; }
        group.appendChild(svgEl(doc, 'line', e1));
        group.appendChild(svgEl(doc, 'line', e2));
      });
    }

    layout.items.forEach(function (it) {
      var sp = it.span;
      var x0 = it.barX;
      var barW = it.barW;
      var barY = it.barY;
      var cy = it.slotCenterY;

      if (it.waitX != null && x0 - it.waitX >= 2) {
        var wLine = { x1: it.waitX, y1: cy, x2: x0, y2: cy, class: 'tg-wait-line' };
        var wDot = { cx: it.waitX, cy: cy, r: 2, class: 'tg-wait-dot' };
        if (staticSvg && palette) {
          wLine.stroke = palette.wait;
          wLine['stroke-width'] = '1.5';
          wLine['stroke-dasharray'] = '3 2';
          wDot.fill = palette.wait;
        }
        group.appendChild(svgEl(doc, 'line', wLine));
        group.appendChild(svgEl(doc, 'circle', wDot));
      }

      var chipMeta = it.chip ? it.chip.meta : null;
      var lbl = it.lbl || { mode: 'none', text: '', x: x0 };
      var tStart = formatShortTime(sp.start, opts.utc);
      var tEnd = formatShortTime(sp.end, opts.utc);
      var actorName = it.actor ? (it.actor.display_name || it.actor.handle || '') : '';
      var aria = (sp.label || stageName) + (actorName ? ', ' + actorName : '') + ', ' + tStart + ' to ' + tEnd + ', ' + it.durTxt +
        (chipMeta && !repeatsVerdict(sp.label, chipMeta) ? ', ' + chipMeta.text : '') + (sp.live ? ', live' : '');

      var barAttrs = { class: 'tg-bar is-' + stage + (sp.live ? ' is-live' : '') };
      if (opts.interactive) {
        barAttrs.role = 'button';
        barAttrs.tabindex = '-1';
        barAttrs['aria-label'] = aria;
        barAttrs['data-lane'] = laneIdx;
        barAttrs['data-span'] = it.spanIdx;
      }
      var barG = svgEl(doc, 'g', barAttrs);

      var rectAttrs = {
        x: Math.round(x0 * 10) / 10,
        y: barY,
        width: Math.round(barW * 10) / 10,
        height: barH,
        rx: 5,
        class: 'tg-bar-rect is-' + stage,
      };
      if (staticSvg && palette) {
        rectAttrs.fill = palette.stages[stage] || palette.stages.other;
        if (palette.edges && palette.edges[stage]) {
          rectAttrs.stroke = palette.edges[stage];
          rectAttrs['stroke-width'] = '1';
        }
      }
      barG.appendChild(svgEl(doc, 'rect', rectAttrs));

      if (layout.showBarActor && it.actor && barW >= 46) {
        var ac = avatarColors(it.actor);
        var bCx = Math.round((x0 + 9) * 10) / 10;
        barG.appendChild(svgEl(doc, 'circle', {
          cx: bCx,
          cy: cy,
          r: 6.5,
          fill: ac.bg,
          class: 'tg-bar-actor-dot',
        }));
        barG.appendChild(svgEl(doc, 'text', {
          x: bCx,
          y: cy + 3,
          'text-anchor': 'middle',
          fill: ac.fg,
          'font-size': '7.5',
          'font-weight': '700',
          'font-family': 'system-ui, -apple-system, sans-serif',
          class: 'tg-bar-actor-txt',
        }, ac.text));
      }

      if (lbl.mode === 'inside') {
        var tInAttrs = {
          x: Math.round(lbl.x * 10) / 10,
          y: Math.round(barY + barH / 2 + 4),
          'text-anchor': 'middle',
          class: 'tg-bar-text',
        };
        if (staticSvg && palette) {
          tInAttrs.fill = palette.barText;
          tInAttrs['font-size'] = '11';
          tInAttrs['font-weight'] = '600';
          tInAttrs['font-family'] = 'system-ui, -apple-system, sans-serif';
        }
        barG.appendChild(svgEl(doc, 'text', tInAttrs, lbl.text));
      } else if (lbl.mode === 'outside-right') {
        var tOutAttrs = {
          x: Math.round(lbl.x * 10) / 10,
          y: Math.round(barY + barH / 2 + 4),
          'text-anchor': 'start',
          class: 'tg-bar-dur',
        };
        if (staticSvg && palette) {
          tOutAttrs.fill = palette.muted;
          tOutAttrs['font-size'] = '11';
          tOutAttrs['font-family'] = 'system-ui, -apple-system, sans-serif';
        }
        barG.appendChild(svgEl(doc, 'text', tOutAttrs, lbl.text));
      }

      if (sp.live && barW >= 8) {
        var pulseAttrs = {
          cx: Math.round((x0 + barW - 5) * 10) / 10,
          cy: cy,
          r: 2.5,
          class: 'tg-live-dot',
        };
        if (staticSvg && palette) pulseAttrs.fill = palette.barText;
        barG.appendChild(svgEl(doc, 'circle', pulseAttrs));
      }

      if (opts.interactive) {
        // A CI run has no actor: it is the CI's, not the lane's people.
        var whoForTip = it.actor
          ? formatWorkerTooltip(it.actor, { providerName: opts.providerName })
          : (sp.source === 'ci' ? 'CI' : peopleStr);
        if (opts.onInspectSpan) {
          barG.addEventListener('mouseenter', function () {
            opts.onInspectSpan(sp, stageName, whoForTip, x0 + barW / 2, laneIdx, it.slotCenterY);
          });
          barG.addEventListener('focus', function () {
            if (typeof barG.matches === 'function' && !barG.matches(':focus-visible')) return;
            opts.onInspectSpan(sp, stageName, whoForTip, x0 + barW / 2, laneIdx, it.slotCenterY);
          });
        }
        if (opts.onLeave) {
          barG.addEventListener('mouseleave', opts.onLeave);
          barG.addEventListener('blur', opts.onLeave);
        }
        if (opts.onJump) {
          barG.addEventListener('click', function (ev) {
            ev.stopPropagation();
            var mid = sp.to_mid != null ? sp.to_mid : sp.from_mid;
            if (mid != null) opts.onJump(mid);
          });
        }
      }

      group.appendChild(barG);
      barNodes.push({ node: barG, center: (sp.start + sp.end) / 2, span: sp, item: it });

      if (it.chip) {
        if (it.chip.mode === 'pip') {
          var pipAttrs = {
            x: Math.round(it.chip.x * 10) / 10,
            y: Math.round((barY + 2) * 10) / 10,
            width: 5,
            height: 5,
            rx: 2,
            class: 'tg-verdict-pip is-' + it.chip.meta.tone,
          };
          if (staticSvg && palette) {
            var pTone = palette.chips[it.chip.meta.tone] || palette.chips.hold;
            pipAttrs.fill = pTone.stroke;
          }
          group.appendChild(svgEl(doc, 'rect', pipAttrs));
        } else {
          var chH = 16;
          var chY = Math.round(cy - chH / 2);
          var chipG = svgEl(doc, 'g', {
            class: 'tg-chip is-' + it.chip.meta.tone + (sp.inferred ? ' is-inferred' : ''),
          });
          var chRectAttrs = {
            x: Math.round(it.chip.x * 10) / 10,
            y: chY,
            width: it.chip.w,
            height: chH,
            rx: 5,
            class: 'tg-chip-rect',
          };
          if (sp.inferred && staticSvg) chRectAttrs['stroke-dasharray'] = '3 2';
          if (staticSvg && palette) {
            var tone = palette.chips[it.chip.meta.tone] || palette.chips.hold;
            chRectAttrs.fill = tone.bg;
            chRectAttrs.stroke = tone.stroke;
            chRectAttrs['stroke-width'] = '1';
          }
          chipG.appendChild(svgEl(doc, 'rect', chRectAttrs));
          var chTextAttrs = {
            x: Math.round((it.chip.x + it.chip.w / 2) * 10) / 10,
            y: chY + 11.5,
            'text-anchor': 'middle',
            class: 'tg-chip-text',
          };
          if (staticSvg && palette) {
            var tTone = palette.chips[it.chip.meta.tone] || palette.chips.hold;
            chTextAttrs.fill = tTone.text;
            chTextAttrs['font-size'] = '9.5';
            chTextAttrs['font-weight'] = '700';
            chTextAttrs['font-family'] = 'system-ui, -apple-system, sans-serif';
          }
          chipG.appendChild(svgEl(doc, 'text', chTextAttrs, it.chip.meta.text));
          group.appendChild(chipG);
        }
      }
    });

    // Paint owner dots after lane items so they sit above overlapping stacked subtracks.
    layout.dots.forEach(function (dObj) {
      var dot = dObj.dot;
      var dx = dObj.x;
      var cy = Math.round(trackH / 2);
      var dotG = svgEl(doc, 'g', {
        class: 'tg-owner-dot',
        'data-mid': dot.mid != null ? dot.mid : '',
      });
      var cAttrs = { cx: dx, cy: cy, r: 4, class: 'tg-owner-circle' };
      if (staticSvg && palette) {
        cAttrs.fill = palette.bg;
        cAttrs.stroke = palette.muted;
        cAttrs['stroke-width'] = '1.8';
      }
      dotG.appendChild(svgEl(doc, 'circle', cAttrs));
      if (!staticSvg && opts.onInspectDot) {
        dotG.addEventListener('mouseenter', function () {
          opts.onInspectDot(dot, dx, laneIdx);
        });
        dotG.addEventListener('mouseleave', opts.onLeave);
        dotG.addEventListener('click', function (ev) {
          ev.stopPropagation();
          if (opts.onJump && dot.mid != null) opts.onJump(dot.mid);
        });
      }
      group.appendChild(dotG);
    });

    return barNodes;
  }

  function updateDialogHeader(doc, timeline, viewMode) {
    var kicker = doc.getElementById('th-kicker');
    var titleEl = doc.getElementById('th-title');
    var taskEl = doc.getElementById('th-task');
    var metaEl = doc.getElementById('th-meta');
    var zoomCtl = doc.getElementById('th-zoom-ctl');
    if (zoomCtl && viewMode !== 'timeline') zoomCtl.hidden = true;
    if (!titleEl || !taskEl) return;

    var t = timeline && timeline.task;
    var g = timeline && timeline.gantt;
    if (viewMode === 'timeline' && t && g) {
      if (kicker) {
        kicker.textContent = 'Project ' + t.project_id + ' · Task #' + t.id;
        kicker.hidden = false;
      }
      titleEl.textContent = t.title || 'Execution timeline';
      taskEl.textContent = '';
      taskEl.hidden = true;
      if (metaEl) {
        while (metaEl.firstChild) metaEl.removeChild(metaEl.firstChild);
        var dr = formatDateRange(g.window && g.window.start, g.window && g.window.end);
        if (dr) metaEl.appendChild(htmlEl(doc, 'span', 'tg-date-range muted tnum', dr));
        if (g.status_badge && g.status_badge.text) {
          metaEl.appendChild(htmlEl(doc, 'span', 'pill tg-status-pill is-' + (g.status_badge.tone || 'muted'), g.status_badge.text));
        }
        metaEl.hidden = !metaEl.childNodes.length;
      }
    } else {
      if (kicker) { kicker.textContent = ''; kicker.hidden = true; }
      taskEl.hidden = false;
      if (metaEl) {
        while (metaEl.firstChild) metaEl.removeChild(metaEl.firstChild);
        metaEl.hidden = true;
      }
    }
  }

  function renderKpis(doc, gantt, opts) {
    var list = (gantt && Array.isArray(gantt.kpis)) ? gantt.kpis.slice(0, 4) : [];
    var cols = Math.max(2, Math.min(4, list.length || 3));
    var wrap = htmlEl(doc, 'div', 'tg-kpis cols-' + cols);
    list.forEach(function (k) {
      var card = htmlEl(doc, 'div', 'tl-kpi tg-kpi ' + kpiToneClass(k.key));
      card.appendChild(htmlEl(doc, 'div', 'tl-kpi-label', k.label));
      card.appendChild(htmlEl(doc, 'div', 'tl-kpi-val tnum', kpiDisplayValue(k)));
      var subText = kpiDisplaySub(k, gantt, opts);
      if (subText) card.appendChild(htmlEl(doc, 'div', 'tl-kpi-sub tnum', subText));
      wrap.appendChild(card);
    });
    return wrap;
  }

  function buildFallbackAvatar(doc, person) {
    var span = htmlEl(doc, 'span', 'tg-worker-av-fb');
    var info = avatarColors(person);
    span.setAttribute('data-initials', info.text);
    span.setAttribute('aria-hidden', 'true');
    var s = svgEl(doc, 'svg', { viewBox: '0 0 18 18', width: '18', height: '18', 'aria-hidden': 'true' });
    s.appendChild(svgEl(doc, 'circle', { cx: '9', cy: '9', r: '9', fill: info.bg }));
    s.appendChild(svgEl(doc, 'text', {
      x: '9', y: '12', 'text-anchor': 'middle', fill: info.fg,
      'font-size': '8.5', 'font-weight': '700', 'font-family': 'system-ui, -apple-system, sans-serif',
    }, info.text));
    span.appendChild(s);
    return span;
  }

  function renderPeopleNodes(doc, people, cb) {
    var wrap = htmlEl(doc, 'span', 'tg-lane-people muted');
    (people || []).forEach(function (p, idx) {
      if (idx > 0) {
        wrap.appendChild(htmlEl(doc, 'span', 'tg-worker-sep', ' · '));
      }
      var chip = htmlEl(doc, 'span', 'tg-worker-chip');
      var tip = formatWorkerTooltip(p, { providerName: providerLabel });
      if (tip) chip.dataset.tip = tip;

      var avBox = htmlEl(doc, 'span', 'tg-worker-av');
      avBox.setAttribute('aria-hidden', 'true');
      var avNode = (cb && cb.renderAvatar) ? cb.renderAvatar(p) : buildFallbackAvatar(doc, p);
      if (avNode) {
        if (avNode.dataset && avNode.dataset.tip) delete avNode.dataset.tip;
        avBox.appendChild(avNode);
      }
      chip.appendChild(avBox);

      if (p && p.kind === 'agent' && p.provider && cb && cb.renderProviderIcon) {
        var pvBox = htmlEl(doc, 'span', 'tg-worker-prov');
        pvBox.setAttribute('aria-hidden', 'true');
        var pvNode = cb.renderProviderIcon(p.provider, 11);
        if (pvNode) {
          if (pvNode.dataset && pvNode.dataset.tip) delete pvNode.dataset.tip;
          pvBox.appendChild(pvNode);
          chip.appendChild(pvBox);
        }
      }

      chip.appendChild(htmlEl(doc, 'span', 'tg-worker-name', (p && (p.display_name || p.handle)) || ''));
      wrap.appendChild(chip);
    });
    return wrap;
  }

  function openLaneSheet(doc, container, lane, convId, opts) {
    var existing = container.querySelector('.tg-sheet');
    if (existing) existing.remove();
    container.dataset.openSheetLane = opts.laneKey || laneSheetKey(lane);
    var stageName = (lane && lane.label) || stageLabel(normStage(lane.stage), opts.gantt);
    var peopleStr = formatPersonList(lane.people);
    var sheetTitle = stageName + (peopleStr ? ' · ' + peopleStr : '');

    var sheet = htmlEl(doc, 'div', 'tg-sheet');
    sheet.setAttribute('role', 'dialog');
    sheet.setAttribute('aria-modal', 'false');
    sheet.setAttribute('aria-labelledby', 'tg-sheet-title');

    var scrim = htmlEl(doc, 'div', 'tg-sheet-scrim');
    var card = htmlEl(doc, 'div', 'tg-sheet-card');
    var hd = htmlEl(doc, 'div', 'tg-sheet-head');
    var hLeft = htmlEl(doc, 'div', 'tg-sheet-title-wrap');
    var titleEl = htmlEl(doc, 'h3', 'tg-sheet-title', sheetTitle);
    titleEl.id = 'tg-sheet-title';
    hLeft.appendChild(titleEl);
    hLeft.appendChild(htmlEl(doc, 'span', 'tg-sheet-elapsed muted tnum', 'Elapsed ' + formatDuration(lane.elapsed_sec)));

    var closeBtn = htmlEl(doc, 'button', 'quiet tg-sheet-close ctl-face is-icon', '×');
    closeBtn.type = 'button';
    closeBtn.setAttribute('aria-label', 'Close lane details');
    hd.appendChild(hLeft);
    hd.appendChild(closeBtn);
    card.appendChild(hd);

    var peopleById = {};
    (lane.people || []).forEach(function (p) {
      if (p && p.id != null) peopleById[p.id] = p;
    });

    var list = htmlEl(doc, 'ul', 'tg-sheet-list');
    var spans = lane.spans || [];
    if (!spans.length && (lane.dots || []).length) {
      (lane.dots || []).forEach(function (d) {
        var row = htmlEl(doc, 'li', 'tg-sheet-item');
        var info = htmlEl(doc, 'div', 'tg-sheet-info');
        info.appendChild(htmlEl(doc, 'div', 'tg-sheet-main', 'Owner message'));
        info.appendChild(htmlEl(doc, 'div', 'tg-sheet-sub muted tnum', formatShortTime(d.at, opts.utc) + ' · #' + d.mid));
        row.appendChild(info);
        if (d.mid != null) {
          var jBtn = htmlEl(doc, 'button', 'primary tg-sheet-jump ctl-face', 'Jump');
          jBtn.type = 'button';
          jBtn.addEventListener('click', function () {
            if (opts.onJump) opts.onJump(d.mid, convId);
          });
          row.appendChild(jBtn);
        }
        list.appendChild(row);
      });
    } else {
      spans.forEach(function (sp) {
        var row = htmlEl(doc, 'li', 'tg-sheet-item');
        var info = htmlEl(doc, 'div', 'tg-sheet-info');
        var topLine = htmlEl(doc, 'div', 'tg-sheet-top');
        var cm = verdictChipMeta(sp.verdict);
        topLine.appendChild(htmlEl(doc, 'span', 'tg-sheet-main', repeatsVerdict(sp.label, cm) ? stageName : (sp.label || stageName)));
        var actor = sp.actor_id != null ? peopleById[sp.actor_id] : null;
        if (actor) {
          topLine.appendChild(htmlEl(doc, 'span', 'muted tg-sheet-actor', actor.display_name || actor.handle || ''));
        }
        if (cm) {
          topLine.appendChild(htmlEl(doc, 'span', 'pill tg-sheet-verdict is-' + cm.tone + (sp.inferred ? ' is-inferred' : ''), cm.text));
        }
        info.appendChild(topLine);
        var prov = provenanceText(sp);
        if (prov) info.appendChild(htmlEl(doc, 'div', 'tg-sheet-prov is-' + sp.source, prov));
        var waitPart = sp.wait_start != null && sp.wait_start < sp.start
          ? ' · waited ' + formatDuration(sp.start - sp.wait_start) : '';
        var durTxt = formatDuration(Math.max(0, sp.end - sp.start));
        info.appendChild(htmlEl(
          doc, 'div', 'tg-sheet-sub muted tnum',
          formatShortTime(sp.start, opts.utc) + '–' + formatShortTime(sp.end, opts.utc) + ' · ' + durTxt + waitPart
        ));
        row.appendChild(info);
        var jumpMid = sp.to_mid != null ? sp.to_mid : sp.from_mid;
        if (jumpMid != null) {
          var jBtn = htmlEl(doc, 'button', 'primary tg-sheet-jump ctl-face', 'Jump');
          jBtn.type = 'button';
          jBtn.addEventListener('click', function () {
            if (opts.onJump) opts.onJump(jumpMid, convId);
          });
          row.appendChild(jBtn);
        }
        list.appendChild(row);
      });
    }
    card.appendChild(list);
    sheet.appendChild(scrim);
    sheet.appendChild(card);

    function dismiss() {
      delete container.dataset.openSheetLane;
      sheet.remove();
      if (opts.onDismissFocus) opts.onDismissFocus();
    }
    scrim.addEventListener('click', dismiss);
    closeBtn.addEventListener('click', dismiss);
    container.appendChild(sheet);
    if (!opts.quiet) closeBtn.focus();
    return dismiss;
  }

  // The turns that are not work on any lane (the PM's and Consuls' updates, handoffs, turns nothing identifies): one dashed row
  // that stays collapsed until asked. It never feeds a duration. The state survives a repaint of the same task.
  function renderCoordination(doc, container, timeline, cb, opts) {
    var g = timeline && timeline.gantt;
    var co = g && g.coordination;
    if (!co || !(Number(co.count) > 0) || !Array.isArray(co.spans) || !co.spans.length) return null;
    var tid = timeline.task ? timeline.task.id : null;
    var convId = timeline.task ? timeline.task.conversation_id : null;
    if (container._tgCoordTask !== tid) {
      container._tgCoordTask = tid;
      container._tgCoordOpen = false;
    }
    var open = !!container._tgCoordOpen;
    var names = (co.people || []).map(function (p) { return p && (p.display_name || p.handle); }).filter(Boolean);
    var peopleById = {};
    (co.people || []).forEach(function (p) { if (p && p.id != null) peopleById[p.id] = p; });
    var count = Number(co.count);
    var row = htmlEl(doc, 'section', 'tg-coord' + (open ? ' is-open' : ''));
    row.setAttribute('aria-label', 'Coordination');
    var head = htmlEl(doc, 'div', 'tg-coord-head');
    head.appendChild(htmlEl(doc, 'span', 'tg-coord-title', 'Coordination'));
    if (names.length) head.appendChild(htmlEl(doc, 'span', 'tg-coord-who', names.slice(0, 3).join(', ') + (names.length > 3 ? ' +' + (names.length - 3) : '')));
    head.appendChild(htmlEl(doc, 'span', 'tg-coord-note muted', count + (count === 1 ? ' update' : ' updates') + ' \u00b7 not counted'));
    var toggle = htmlEl(doc, 'button', 'quiet tg-coord-toggle', open ? 'Hide' : 'Show');
    toggle.type = 'button';
    toggle.setAttribute('aria-expanded', open ? 'true' : 'false');
    var listId = 'tg-coord-list-' + (tid != null ? tid : '0');
    toggle.setAttribute('aria-controls', listId);
    head.appendChild(toggle);
    row.appendChild(head);

    var list = htmlEl(doc, 'ul', 'tg-coord-list');
    list.id = listId;
    list.hidden = !open;
    co.spans.forEach(function (sp) {
      var li = htmlEl(doc, 'li', 'tg-coord-item');
      var info = htmlEl(doc, 'div', 'tg-coord-info');
      var top = htmlEl(doc, 'div', 'tg-sheet-top');
      top.appendChild(htmlEl(doc, 'span', 'tg-sheet-main', sp.label || 'Update'));
      var who = sp.actor_id != null ? peopleById[sp.actor_id] : null;
      if (who) top.appendChild(htmlEl(doc, 'span', 'muted tg-sheet-actor', who.display_name || who.handle || ''));
      info.appendChild(top);
      info.appendChild(htmlEl(doc, 'div', 'tg-sheet-sub muted tnum',
        formatShortTime(sp.start, opts.utc) + '\u2013' + formatShortTime(sp.end, opts.utc) + ' \u00b7 ' + formatDuration(Math.max(0, sp.end - sp.start))));
      li.appendChild(info);
      var jumpMid = sp.to_mid != null ? sp.to_mid : sp.from_mid;
      if (jumpMid != null) {
        var jump = htmlEl(doc, 'button', 'primary tg-coord-jump ctl-face is-compact', 'Jump');
        jump.type = 'button';
        jump.addEventListener('click', function () { if (cb.onJump) cb.onJump(jumpMid, convId); });
        li.appendChild(jump);
      }
      list.appendChild(li);
    });
    row.appendChild(list);
    toggle.addEventListener('click', function () {
      var now = list.hidden;                         // hidden means it is about to open
      container._tgCoordOpen = now;
      list.hidden = !now;
      row.classList.toggle('is-open', now);
      toggle.textContent = now ? 'Hide' : 'Show';
      toggle.setAttribute('aria-expanded', now ? 'true' : 'false');
    });
    return row;
  }

  function isCompactWidth(container, doc) {
    var w = container && container.clientWidth ? container.clientWidth : 0;
    if (w > 0) return w < 640;
    return !!(doc && doc.defaultView && doc.defaultView.innerWidth < 640);
  }

  function ensureZoomResetControl(doc, onReset) {
    var viewBar = doc.getElementById('th-view-bar');
    if (!viewBar) return null;
    var existing = doc.getElementById('th-zoom-ctl');
    if (existing) {
      existing._onReset = onReset;
      return existing;
    }
    var btn = htmlEl(doc, 'button', 'quiet tg-zoom-ctl tnum ctl-face is-compact', 'Reset zoom');
    btn.id = 'th-zoom-ctl';
    btn.type = 'button';
    btn.hidden = true;
    btn.setAttribute('aria-label', 'Reset timeline zoom to fit');
    btn.dataset.tip = 'Reset timeline zoom (0 or double-click ruler)';
    btn._onReset = onReset;
    btn.addEventListener('click', function () {
      if (btn._onReset) btn._onReset();
    });
    viewBar.appendChild(btn);
    return btn;
  }

  // A refresh re-renders in place within one task: keep the lanes' vertical scroll (the horizontal view is
  // restored from container._tgZoom inside the render) so a quiet refresh never jumps the chart.
  // A refresh of the same task (new turns, a quiet Gantt correction) rebuilds the nodes. Keyboard focus follows its control:
  // the same tg- classes, data-lane and position among its likes; else the first of its kind (Task #271).
  function focusKey(container, el) {
    if (!el || el === container || !container.contains(el)) return null;
    var cls = String(el.getAttribute('class') || '').split(/\s+/).filter(function (c) { return /^tg-/.test(c); }).sort();
    if (!cls.length) return null;
    var lane = el.getAttribute('data-lane');
    var sel = el.tagName.toLowerCase() + '.' + cls.join('.') + (lane != null ? '[data-lane="' + lane + '"]' : '');
    return { sel: sel, idx: Array.prototype.indexOf.call(container.querySelectorAll(sel), el) };
  }

  function restoreFocus(doc, container, key) {
    if (!key || (doc.activeElement && doc.activeElement !== doc.body && container.contains(doc.activeElement))) return;
    var all = container.querySelectorAll(key.sel);
    var next = all[key.idx] || all[0];
    if (next && typeof next.focus === 'function') next.focus({ preventScroll: true });
  }

  function renderGantt(doc, container, timeline, callbacks) {
    var tid = timeline && timeline.task ? timeline.task.id : null;
    var sameTask = tid != null && container._tgScrollTask === tid;
    var keepTop = sameTask ? container.scrollTop : 0;
    var keepFocus = sameTask ? focusKey(container, doc.activeElement) : null;
    if (sameTask && typeof container._tgSnapshot === 'function') container._tgSnapshot();
    renderGanttInner(doc, container, timeline, callbacks);
    container._tgScrollTask = tid;
    if (sameTask && keepTop > 0) container.scrollTop = keepTop;
    restoreFocus(doc, container, keepFocus);
  }

  function renderGanttInner(doc, container, timeline, callbacks) {
    var cb = callbacks || {};
    while (container.firstChild) container.removeChild(container.firstChild);
    container._tgSnapshot = null;
    if (!timeline || !timeline.gantt) return;
    var g = timeline.gantt;
    var taskId = timeline.task ? timeline.task.id : null;
    var convId = timeline.task ? timeline.task.conversation_id : null;
    var useUtc = !!cb.utc;
    var phone = cb.isPhone ? !!cb.isPhone() : isCompactWidth(container, doc);

    container.appendChild(renderKpis(doc, g, { utc: useUtc, phone: phone }));

    var lanes = g.lanes || [];
    var totalSpans = lanes.reduce(function (n, ln) { return n + (ln.spans || []).length; }, 0);
    if (!lanes.length || (g.data_source === 'empty' && totalSpans === 0)) {
      delete container.dataset.openSheetLane;
      var zc0 = doc.getElementById('th-zoom-ctl');
      if (zc0) zc0.hidden = true;
      container.appendChild(htmlEl(doc, 'p', 'tg-empty muted', 'No agent turns in this task chat yet.'));
      var coordOnly = renderCoordination(doc, container, timeline, cb, { utc: useUtc });
      if (coordOnly) container.appendChild(coordOnly);
      return;
    }

    var displayMarkers = decorateMarkers(g.markers, useUtc);
    var measW = container.clientWidth || (phone ? 358 : 1040);
    // A refresh at the same container width reuses the settled track width: no provisional render, no second pass.
    var settled = container._tgMeasured;
    var settledW = settled && settled.cw === (container.clientWidth || 0) && settled.phone === phone ? settled.trackW : 0;
    var trackWOverride = cb.measuredTrackW ? Number(cb.measuredTrackW) : settledW;
    var measureEl = null;
    var measureTrack = null;
    var trackW = trackWOverride;

    if (phone) {
      delete container.dataset.openSheetLane;
      var zcP = doc.getElementById('th-zoom-ctl');
      if (zcP) zcP.hidden = true;
      var pWrap = htmlEl(doc, 'div', 'tg-phone-chart');
      container.appendChild(pWrap);
      var rectPhone = pWrap.getBoundingClientRect ? Math.round(pWrap.getBoundingClientRect().width) : 0;
      trackW = trackWOverride || (rectPhone >= 120 ? rectPhone : Math.max(240, measW - 2));
      measureEl = pWrap;
      measureTrack = function () { return Math.round(pWrap.getBoundingClientRect().width); };

      var axisP = buildFoldAxis(g.window, trackW, { phone: true, foldPx: 16, utc: useUtc });
      var markersP = layoutMarkers(displayMarkers, axisP, trackW);
      var hasStackedP = markersP.some(function (m) { return m.row > 0; });
      var band2P = computeRulerBand2Layout(axisP, g.window, displayMarkers, {
        utc: useUtc, phone: true, minGapPx: 44, foldClearancePx: 14, markerClearancePx: 18,
      });
      var prH = hasStackedP ? 64 : 50;

      var bgSvg = svgEl(doc, 'svg', {
        class: 'tg-phone-bg-svg',
        'aria-hidden': 'true',
      });
      pWrap.appendChild(bgSvg);

      var prSvg = svgEl(doc, 'svg', {
        class: 'tg-ruler-svg is-phone' + (hasStackedP ? ' is-stacked' : ''),
        viewBox: '0 0 ' + trackW + ' ' + prH,
        'aria-hidden': 'true',
      });
      (axisP.foldBoxes || []).forEach(function (fb) {
        prSvg.appendChild(svgEl(doc, 'rect', { x: fb.x, y: 0, width: fb.width, height: prH, class: 'tg-fold-rect' }));
        drawFoldHatch(doc, prSvg, fb.x, 0, fb.width, prH, 'tg-fold-hatch', null);
        prSvg.appendChild(svgEl(doc, 'line', { x1: fb.x, y1: 0, x2: fb.x, y2: prH, class: 'tg-fold-edge' }));
        prSvg.appendChild(svgEl(doc, 'line', { x1: fb.x + fb.width, y1: 0, x2: fb.x + fb.width, y2: prH, class: 'tg-fold-edge' }));
        var dayPos = placePhoneFoldDay(fb, markersP, hasStackedP, band2P.ticks, trackW, prH);
        if (dayPos) {
          prSvg.appendChild(svgEl(doc, 'text', { x: dayPos.x, y: dayPos.y, 'text-anchor': 'middle', class: 'tg-fold-day' }, fb.dayLabel));
        }
      });
      markersP.forEach(function (m) {
        var my = m.row === 0 ? 3 : 23;
        prSvg.appendChild(svgEl(doc, 'line', { x1: m.anchorX, y1: my + 18, x2: m.anchorX, y2: prH, class: 'tg-marker-stem is-' + m.kind }));
      });
      markersP.forEach(function (m) {
        var my = m.row === 0 ? 3 : 23;
        var mg = svgEl(doc, 'g', { class: 'tg-marker-pill is-' + m.kind });
        mg.appendChild(svgEl(doc, 'rect', { x: m.pillX, y: my, width: m.pillW, height: 18, rx: 9, class: 'tg-marker-rect' }));
        mg.appendChild(svgEl(doc, 'text', { x: m.pillX + m.pillW / 2, y: my + 12.5, 'text-anchor': 'middle', class: 'tg-marker-text' }, m.text));
        prSvg.appendChild(mg);
      });
      band2P.ticks.forEach(function (tk) {
        prSvg.appendChild(svgEl(doc, 'line', { x1: tk.x, y1: prH - 4, x2: tk.x, y2: prH, class: 'tg-tick-line' }));
        prSvg.appendChild(svgEl(doc, 'text', { x: tk.x, y: prH - 8, 'text-anchor': 'middle', class: 'tg-tick-text' }, tk.label));
      });
      prSvg.appendChild(svgEl(doc, 'line', { x1: 0, y1: prH - 0.5, x2: trackW, y2: prH - 0.5, class: 'tg-ruler-border' }));
      pWrap.appendChild(prSvg);

      var matchedRestore = null;
      lanes.forEach(function (lane, laneIdx) {
        var stage = normStage(lane.stage);
        var stLbl = lane.label || stageLabel(stage, g);
        var pplStr = formatPersonList(lane.people);
        var lKey = laneSheetKey(lane);
        var btn = htmlEl(doc, 'button', 'tg-lane-btn');
        btn.type = 'button';
        btn.dataset.laneKey = lKey;
        btn.setAttribute('aria-label', stLbl + (pplStr ? ', ' + pplStr : '') + ', elapsed ' + formatDuration(lane.elapsed_sec));

        var top = htmlEl(doc, 'div', 'tg-lane-btn-head');
        var left = htmlEl(doc, 'span', 'tg-lane-btn-title');
        left.appendChild(htmlEl(doc, 'span', 'tg-dot is-' + stage));
        left.appendChild(htmlEl(doc, 'span', 'tg-lane-stage', stLbl));
        if ((lane.people || []).length) {
          left.appendChild(doc.createTextNode(' '));
          left.appendChild(renderPeopleNodes(doc, lane.people, cb));
        }
        top.appendChild(left);
        top.appendChild(htmlEl(doc, 'span', 'tg-lane-elapsed tnum', formatDuration(lane.elapsed_sec)));
        btn.appendChild(top);

        var layP = computeLaneLayout(lane, axisP, { trackH: 26, subtrackH: 22, barH: 18 });
        var tSvg = svgEl(doc, 'svg', {
          class: 'tg-track-svg is-phone',
          viewBox: '0 0 ' + trackW + ' ' + layP.laneH,
          'aria-hidden': 'true',
        });
        renderLaneTrack(doc, tSvg, lane, laneIdx, axisP, {
          gantt: g,
          layout: layP,
          trackH: layP.laneH,
          barH: 18,
          utc: useUtc,
          skipFolds: true,
        });
        btn.appendChild(tSvg);
        btn.addEventListener('click', function () {
          openLaneSheet(doc, container, lane, convId, {
            laneKey: lKey,
            utc: useUtc,
            gantt: g,
            onJump: cb.onJump,
            onDismissFocus: function () { btn.focus(); },
          });
        });
        pWrap.appendChild(btn);
        if (cb.openSheetLane && cb.openSheetLane === lKey) {
          matchedRestore = { lane: lane, btn: btn, key: lKey };
        }
      });

      var bgH = pWrap.getBoundingClientRect ? Math.round(pWrap.getBoundingClientRect().height) : 0;
      if (bgH < prH + 20) bgH = prH + lanes.length * 60;
      bgSvg.setAttribute('viewBox', '0 0 ' + trackW + ' ' + bgH);
      band2P.ticks.forEach(function (tk) {
        bgSvg.appendChild(svgEl(doc, 'line', { x1: tk.x, y1: prH, x2: tk.x, y2: bgH, class: 'tg-grid-line' }));
      });
      (axisP.foldBoxes || []).forEach(function (fb) {
        bgSvg.appendChild(svgEl(doc, 'rect', { x: fb.x, y: prH, width: fb.width, height: bgH - prH, class: 'tg-fold-rect' }));
        drawFoldHatch(doc, bgSvg, fb.x, prH, fb.width, bgH - prH, 'tg-fold-hatch', null);
        bgSvg.appendChild(svgEl(doc, 'line', { x1: fb.x, y1: prH, x2: fb.x, y2: bgH, class: 'tg-fold-edge' }));
        bgSvg.appendChild(svgEl(doc, 'line', { x1: fb.x + fb.width, y1: prH, x2: fb.x + fb.width, y2: bgH, class: 'tg-fold-edge' }));
      });
      markersP.forEach(function (m) {
        bgSvg.appendChild(svgEl(doc, 'line', { x1: m.anchorX, y1: prH, x2: m.anchorX, y2: bgH, class: 'tg-marker-guide is-' + m.kind }));
      });
      if (matchedRestore) {
        openLaneSheet(doc, container, matchedRestore.lane, convId, {
          laneKey: matchedRestore.key,
          utc: useUtc,
          gantt: g,
          quiet: true,
          onJump: cb.onJump,
          onDismissFocus: function () { matchedRestore.btn.focus(); },
        });
      }
    } else {
      delete container.dataset.openSheetLane;
      var savedZoom = (container._tgZoom && container._tgZoom.taskId === taskId) ? container._tgZoom : null;
      var curZoom = cb.zoom != null ? Math.max(1, Number(cb.zoom)) : (savedZoom ? savedZoom.zoom : 1);

      var chart = htmlEl(doc, 'div', 'tg-chart');
      var viewport = htmlEl(doc, 'div', 'tg-viewport');
      viewport.setAttribute('role', 'region');
      viewport.setAttribute('aria-label', 'Execution lanes');
      var grid = htmlEl(doc, 'div', 'tg-grid');
      viewport.appendChild(grid);
      chart.appendChild(viewport);

      var hdrLeft = htmlEl(doc, 'div', 'tg-grid-head tg-col-label', 'Stage · Owner');
      var rulerCell = htmlEl(doc, 'div', 'tg-ruler-cell');
      var rulerSvg = svgEl(doc, 'svg', {
        class: 'tg-ruler-svg',
        'aria-hidden': 'true',
      });
      rulerCell.appendChild(rulerSvg);
      var hdrRight = htmlEl(doc, 'div', 'tg-grid-head tg-col-elapsed', 'Elapsed');
      grid.appendChild(hdrLeft);
      grid.appendChild(rulerCell);
      grid.appendChild(hdrRight);
      container.appendChild(chart);

      var leftColW = (hdrLeft.getBoundingClientRect && Math.round(hdrLeft.getBoundingClientRect().width)) || 224;
      var rightColW = (hdrRight.getBoundingClientRect && Math.round(hdrRight.getBoundingClientRect().width)) || 78;
      var chartW = (viewport.clientWidth && viewport.clientWidth > 120) ? viewport.clientWidth : Math.max(620, measW - 2);
      var viewportTrackW = trackWOverride || Math.max(300, chartW - leftColW - rightColW);
      var maxZoom = computeMaxZoom(g.window, viewportTrackW);
      if (curZoom > maxZoom) curZoom = maxZoom;
      trackW = viewportTrackW;
      measureEl = rulerCell;
      // The ruler cell grows with the zoomed canvas, so the settled track width is the viewport minus the sticky columns.
      measureTrack = function () {
        return Math.round(viewport.clientWidth - hdrLeft.getBoundingClientRect().width - hdrRight.getBoundingClientRect().width);
      };

      var laneRows = [];
      lanes.forEach(function (lane) {
        var stage = normStage(lane.stage);
        var stLbl = lane.label || stageLabel(stage, g);

        var lblCell = htmlEl(doc, 'div', 'tg-lane-label');
        lblCell.appendChild(htmlEl(doc, 'span', 'tg-dot is-' + stage));
        var textWrap = htmlEl(doc, 'span', 'tg-lane-copy');
        textWrap.appendChild(htmlEl(doc, 'span', 'tg-lane-stage', stLbl));
        if ((lane.people || []).length) {
          textWrap.appendChild(doc.createTextNode(' '));
          textWrap.appendChild(renderPeopleNodes(doc, lane.people, cb));
        }
        lblCell.appendChild(textWrap);
        grid.appendChild(lblCell);

        var trackCell = htmlEl(doc, 'div', 'tg-track-cell');
        var trackSvg = svgEl(doc, 'svg', { class: 'tg-track-svg' });
        trackCell.appendChild(trackSvg);
        grid.appendChild(trackCell);

        var elpCell = htmlEl(doc, 'div', 'tg-lane-elapsed tnum', formatDuration(lane.elapsed_sec));
        grid.appendChild(elpCell);
        laneRows.push({ lane: lane, trackSvg: trackSvg });
      });

      var overlaySvg = svgEl(doc, 'svg', {
        class: 'tg-overlay-svg',
        'aria-hidden': 'true',
      });
      grid.appendChild(overlaySvg);

      var state = {
        zoom: curZoom,
        maxZoom: maxZoom,
        viewportTrackW: viewportTrackW,
        canvasW: viewportTrackW,
        axis: null,
        rulerH: 60,
        totalH: 0,
        barGrid: [],
      };
      var zoomCtl = ensureZoomResetControl(doc, function () { applyZoom(1, null); });

      var tipG = null;
      var tipBg = null;
      var tipT1 = null;
      var tipT2 = null;
      var tipT3 = null;
      var scrubLine = null;
      var scrubPillG = null;
      var scrubPillBg = null;
      var scrubPillText = null;

      function hideTooltip() {
        if (tipG) tipG.setAttribute('hidden', '');
      }

      function hideScrubber() {
        if (scrubLine) scrubLine.setAttribute('hidden', '');
        if (scrubPillG) scrubPillG.setAttribute('hidden', '');
      }

      function showTooltip(l1, l2, l3, anchorX, rowCenterY) {
        if (!tipG) return;
        tipT1.textContent = l1;
        tipT2.textContent = l2;
        tipT3.textContent = l3;
        var maxLen = Math.max(l1.length, l2.length, l3.length);
        var tipW = Math.min(viewportTrackW - 8, Math.max(176, Math.round(maxLen * 6.5 + 24)));
        var tipH = 54;
        tipBg.setAttribute('width', String(tipW));
        var visL = viewport.scrollLeft || 0;
        var visR = visL + viewportTrackW;
        var tx = Math.max(visL + 4, Math.min(visR - tipW - 4, anchorX - tipW / 2));
        var rowTop = state.rulerH + rowCenterY - 18;
        var ty = rowTop >= tipH + 6 ? rowTop - tipH - 2 : Math.min(state.totalH - tipH - 2, rowTop + 36);
        tipG.setAttribute('transform', 'translate(' + Math.round(tx) + ',' + Math.round(ty) + ')');
        tipG.removeAttribute('hidden');
      }

      function showScrubber(xCanvas) {
        if (!state.axis || !scrubLine || !scrubPillG) return;
        var clampedX = Math.max(state.axis.padL, Math.min(state.canvasW - state.axis.padR, xCanvas));
        var rx = Math.round(clampedX * 10) / 10;
        scrubLine.setAttribute('x1', String(rx));
        scrubLine.setAttribute('x2', String(rx));
        scrubLine.removeAttribute('hidden');

        var fold = state.axis.foldAtX(clampedX);
        var readout = fold
          ? fold.label
          : (formatElapsed(Math.max(0, state.axis.fromX(clampedX) - Number(g.window.start))) +
             ' · ' + formatShortTime(state.axis.fromX(clampedX), useUtc));
        var pillW = Math.round(readout.length * 6.1 + 14);
        scrubPillBg.setAttribute('width', String(pillW));
        scrubPillText.setAttribute('x', String(Math.round(pillW * 5) / 10));
        scrubPillText.textContent = readout;

        var visL = viewport.scrollLeft || 0;
        var visR = visL + viewportTrackW;
        var px = Math.max(visL + 4, Math.min(visR - pillW - 4, clampedX - pillW / 2));
        scrubPillG.setAttribute('transform', 'translate(' + Math.round(px) + ',4)');
        scrubPillG.removeAttribute('hidden');
      }

      function syncStickyShadows() {
        var sl = viewport.scrollLeft || 0;
        var maxSl = Math.max(0, state.canvasW - state.viewportTrackW);
        viewport.classList.toggle('is-zoomed', state.zoom > 1.001);
        viewport.classList.toggle('is-scrolled-l', sl > 2);
        viewport.classList.toggle('is-scrolled-r', state.zoom > 1.001 && sl < maxSl - 2);
      }

      function updateZoomButton() {
        if (!zoomCtl) return;
        if (state.zoom > 1.001) {
          zoomCtl.textContent = (Math.round(state.zoom * 10) / 10).toFixed(1) + '× · Reset';
          zoomCtl.hidden = false;
        } else {
          zoomCtl.hidden = true;
        }
      }

      function rebuildTrackPass() {
        var canvasW = Math.max(viewportTrackW, Math.round(viewportTrackW * state.zoom));
        state.canvasW = canvasW;
        var axis = buildFoldAxis(g.window, canvasW, { phone: false, utc: useUtc, zoom: state.zoom });
        state.axis = axis;
        var markers = layoutMarkers(displayMarkers, axis, canvasW);
        var hasStackedMarkers = markers.some(function (m) { return m.row > 0; });
        var rulerH = hasStackedMarkers ? 80 : 60;
        var axisY = rulerH;
        state.rulerH = rulerH;

        hdrLeft.classList.toggle('is-stacked', hasStackedMarkers);
        rulerSvg.classList.toggle('is-stacked', hasStackedMarkers);
        hdrRight.classList.toggle('is-stacked', hasStackedMarkers);

        var band2 = computeRulerBand2Layout(axis, g.window, displayMarkers, { utc: useUtc });
        var ticks = band2.ticks;

        while (rulerSvg.firstChild) rulerSvg.removeChild(rulerSvg.firstChild);
        rulerSvg.setAttribute('width', String(canvasW));
        rulerSvg.setAttribute('height', String(rulerH));
        rulerSvg.setAttribute('viewBox', '0 0 ' + canvasW + ' ' + rulerH);

        (axis.foldBoxes || []).forEach(function (fb) {
          rulerSvg.appendChild(svgEl(doc, 'rect', { x: fb.x, y: 0, width: fb.width, height: rulerH, class: 'tg-fold-rect' }));
          drawFoldHatch(doc, rulerSvg, fb.x, 0, fb.width, rulerH, 'tg-fold-hatch', null);
          rulerSvg.appendChild(svgEl(doc, 'line', { x1: fb.x, y1: 0, x2: fb.x, y2: rulerH, class: 'tg-fold-edge' }));
          rulerSvg.appendChild(svgEl(doc, 'line', { x1: fb.x + fb.width, y1: 0, x2: fb.x + fb.width, y2: rulerH, class: 'tg-fold-edge' }));
        });
        band2.foldLabels.forEach(function (fl) {
          rulerSvg.appendChild(svgEl(doc, 'text', { x: fl.x, y: axisY - 9, 'text-anchor': 'middle', class: 'tg-fold-label' }, fl.text));
        });
        markers.forEach(function (m) {
          var my = m.row === 0 ? 4 : 26;
          rulerSvg.appendChild(svgEl(doc, 'line', { x1: m.anchorX, y1: my + 20, x2: m.anchorX, y2: rulerH, class: 'tg-marker-stem is-' + m.kind }));
        });
        markers.forEach(function (m) {
          var my = m.row === 0 ? 4 : 26;
          var mg = svgEl(doc, 'g', { class: 'tg-marker-pill is-' + m.kind });
          mg.appendChild(svgEl(doc, 'rect', { x: m.pillX, y: my, width: m.pillW, height: 20, rx: 10, class: 'tg-marker-rect' }));
          mg.appendChild(svgEl(doc, 'text', { x: m.pillX + m.pillW / 2, y: my + 13.5, 'text-anchor': 'middle', class: 'tg-marker-text' }, m.text));
          rulerSvg.appendChild(mg);
        });
        ticks.forEach(function (tk) {
          rulerSvg.appendChild(svgEl(doc, 'line', { x1: tk.x, y1: axisY - 5, x2: tk.x, y2: axisY, class: 'tg-tick-line' }));
          rulerSvg.appendChild(svgEl(doc, 'text', { x: tk.x, y: axisY - 9, 'text-anchor': 'middle', class: 'tg-tick-text' }, tk.label));
        });
        rulerSvg.appendChild(svgEl(doc, 'line', { x1: 0, y1: rulerH - 0.5, x2: canvasW, y2: rulerH - 0.5, class: 'tg-ruler-border' }));

        var barGrid = [];
        var lanesOffsetY = 0;
        laneRows.forEach(function (entry, laneIdx) {
          var lay = computeLaneLayout(entry.lane, axis, { trackH: 36, subtrackH: 28, barH: 22 });
          var rowOffsetY = lanesOffsetY;
          lanesOffsetY += lay.laneH;
          while (entry.trackSvg.firstChild) entry.trackSvg.removeChild(entry.trackSvg.firstChild);
          entry.trackSvg.setAttribute('width', String(canvasW));
          entry.trackSvg.setAttribute('height', String(lay.laneH));
          entry.trackSvg.setAttribute('viewBox', '0 0 ' + canvasW + ' ' + lay.laneH);
          var laneBars = renderLaneTrack(doc, entry.trackSvg, entry.lane, laneIdx, axis, {
            gantt: g,
            layout: lay,
            trackH: lay.laneH,
            barH: 22,
            dividerTop: true,
            interactive: true,
            utc: useUtc,
            ticks: ticks,
            providerName: providerLabel,
            onInspectSpan: function (sp, sName, who, cx, lIdx, slotCenterY) {
              var line1 = sName + (who ? ' · ' + who : '') + (sp.label ? ' (' + sp.label + ')' : '');
              var waitStr = (sp.wait_start != null && sp.wait_start < sp.start)
                ? ' · waited ' + formatDuration(sp.start - sp.wait_start) : '';
              var line2 = formatShortTime(sp.start, useUtc) + '–' + formatShortTime(sp.end, useUtc) +
                ' · ' + formatDuration(sp.end - sp.start) + waitStr;
              var midPart = sp.from_mid != null && sp.to_mid != null && sp.from_mid !== sp.to_mid
                ? '#' + sp.from_mid + ' → #' + sp.to_mid
                : (sp.to_mid != null ? '#' + sp.to_mid : '');
              var prov = provenanceText(sp);
              var line3 = (prov || midPart ? (prov || midPart) + ' · ' : '') + 'click or Enter to jump';
              showTooltip(line1, line2, line3, cx, rowOffsetY + slotCenterY);
            },
            onInspectDot: function (dot, dx) {
              showTooltip(stageNameForLane(entry.lane) + ' · Owner message', formatShortTime(dot.at, useUtc), '#' + dot.mid + ' · click to jump', dx, rowOffsetY + Math.round(lay.laneH / 2));
            },
            onLeave: hideTooltip,
            onJump: function (mid) {
              if (cb.onJump) cb.onJump(mid, convId);
            },
          });
          barGrid.push(laneBars);
        });
        state.barGrid = barGrid;
        var totalH = rulerH + lanesOffsetY;
        state.totalH = totalH;

        while (overlaySvg.firstChild) overlaySvg.removeChild(overlaySvg.firstChild);
        overlaySvg.setAttribute('width', String(canvasW));
        overlaySvg.setAttribute('height', String(totalH));
        overlaySvg.setAttribute('viewBox', '0 0 ' + canvasW + ' ' + totalH);
        markers.forEach(function (m) {
          overlaySvg.appendChild(svgEl(doc, 'line', {
            x1: m.anchorX, y1: rulerH, x2: m.anchorX, y2: totalH,
            class: 'tg-marker-guide is-' + m.kind,
          }));
        });

        scrubLine = svgEl(doc, 'line', {
          x1: 0, y1: 0, x2: 0, y2: totalH,
          class: 'tg-scrubber-line', hidden: '',
        });
        overlaySvg.appendChild(scrubLine);

        scrubPillG = svgEl(doc, 'g', { class: 'tg-scrubber-pill', hidden: '' });
        scrubPillBg = svgEl(doc, 'rect', { x: 0, y: 0, width: 84, height: 18, rx: 9, class: 'tg-scrubber-rect' });
        scrubPillText = svgEl(doc, 'text', { x: 42, y: 12.5, 'text-anchor': 'middle', class: 'tg-scrubber-text tnum' });
        scrubPillG.appendChild(scrubPillBg);
        scrubPillG.appendChild(scrubPillText);
        overlaySvg.appendChild(scrubPillG);

        tipG = svgEl(doc, 'g', { class: 'tg-tooltip', hidden: '' });
        tipBg = svgEl(doc, 'rect', { x: 0, y: 0, width: 240, height: 54, rx: 8, class: 'tg-tip-bg' });
        tipT1 = svgEl(doc, 'text', { x: 10, y: 16, class: 'tg-tip-title' });
        tipT2 = svgEl(doc, 'text', { x: 10, y: 32, class: 'tg-tip-line tnum' });
        tipT3 = svgEl(doc, 'text', { x: 10, y: 47, class: 'tg-tip-meta tnum' });
        tipG.appendChild(tipBg);
        tipG.appendChild(tipT1);
        tipG.appendChild(tipT2);
        tipG.appendChild(tipT3);
        overlaySvg.appendChild(tipG);

        updateZoomButton();
        syncStickyShadows();
      }

      function applyZoom(targetZoom, clientX) {
        // A wheel callback can outlive its chart: a refresh replaced this viewport, so it must not save stale zoom.
        if (!viewport.isConnected) return;
        var nextZoom = Math.max(1, Math.min(state.maxZoom, Number(targetZoom) || 1));
        if (Math.abs(nextZoom - 1) < 0.02) nextZoom = 1;
        if (Math.abs(nextZoom - state.zoom) < 0.001) return;

        var oldAxis = state.axis;
        var rulerRect = rulerSvg.getBoundingClientRect ? rulerSvg.getBoundingClientRect() : null;
        var vpOffset = viewportTrackW / 2;
        if (clientX != null && rulerRect) {
          vpOffset = Math.max(0, Math.min(viewportTrackW, clientX - (rulerRect.left + (viewport.scrollLeft || 0))));
        }
        var anchorTs = oldAxis ? oldAxis.fromX((viewport.scrollLeft || 0) + vpOffset) : null;

        state.zoom = nextZoom;
        hideTooltip();
        rebuildTrackPass();

        if (nextZoom <= 1) {
          viewport.scrollLeft = 0;
        } else if (anchorTs != null && state.axis) {
          var newX = state.axis.toX(anchorTs);
          var maxSl = Math.max(0, state.canvasW - viewportTrackW);
          viewport.scrollLeft = Math.max(0, Math.min(maxSl, Math.round(newX - vpOffset)));
        }
        syncStickyShadows();
        container._tgZoom = { taskId: taskId, zoom: state.zoom, scrollLeft: viewport.scrollLeft || 0, leftTs: leftEdgeTs() };
      }

      // Time at the visible left edge: lets a quiet refresh keep the same view even when the axis end moves.
      function leftEdgeTs() {
        if (!state.axis || state.zoom <= 1) return null;
        var ts = state.axis.fromX(viewport.scrollLeft || 0);
        // Inside the left padding fromX clamps to the window start; keep the raw offset there instead.
        return ts > Number(g.window.start) ? ts : null;
      }
      // A refresh reads the live scroll position right before it rebuilds, never a stale scroll event.
      container._tgSnapshot = function () {
        if (container._tgZoom && container._tgZoom.taskId === taskId) {
          container._tgZoom.scrollLeft = viewport.scrollLeft || 0;
          container._tgZoom.leftTs = leftEdgeTs();
        }
      };

      rebuildTrackPass();
      if (savedZoom && savedZoom.zoom > 1 && (savedZoom.scrollLeft || savedZoom.leftTs != null)) {
        var restoreX = savedZoom.leftTs != null && state.axis ? state.axis.toX(savedZoom.leftTs) : savedZoom.scrollLeft;
        viewport.scrollLeft = Math.min(Math.max(0, state.canvasW - viewportTrackW), Math.max(0, Math.round(restoreX)));
        syncStickyShadows();
      }

      // Cursor-anchored wheel zoom & pan respecting vertical lane scrolling on overflowing charts.
      var pendingWheel = null;
      var wheelRaf = 0;
      function scheduleWheelZoom(factor, clientX) {
        if (!pendingWheel) pendingWheel = { factor: 1, clientX: clientX };
        pendingWheel.factor *= factor;
        pendingWheel.clientX = clientX;
        if (!wheelRaf) {
          var raf = doc.defaultView && doc.defaultView.requestAnimationFrame;
          if (raf) {
            wheelRaf = raf(function () {
              wheelRaf = 0;
              if (!pendingWheel) return;
              var job = pendingWheel;
              pendingWheel = null;
              applyZoom(state.zoom * job.factor, job.clientX);
            });
          } else {
            var jobSync = pendingWheel;
            pendingWheel = null;
            applyZoom(state.zoom * jobSync.factor, jobSync.clientX);
          }
        }
      }
      viewport.addEventListener('wheel', function (ev) {
        var dx = Number(ev.deltaX) || 0;
        var dy = Number(ev.deltaY) || 0;
        var inRuler = !!(ev.target && ev.target.closest && ev.target.closest('.tg-ruler-svg, .tg-ruler-cell'));
        var inSide = !!(ev.target && ev.target.closest && ev.target.closest('.tg-lane-label, .tg-lane-elapsed, .tg-grid-head'));
        var inTracks = !!(ev.target && ev.target.closest && ev.target.closest('.tg-track-svg, .tg-track-cell'));

        if (ev.ctrlKey || ev.metaKey || inRuler) {
          ev.preventDefault();
          scheduleWheelZoom(Math.pow(1.0025, -(dy || dx)), ev.clientX);
          return;
        }

        if (ev.shiftKey || (Math.abs(dx) > Math.abs(dy) && Math.abs(dx) > 0)) {
          if (state.zoom > 1.001) {
            ev.preventDefault();
            var panDelta = (ev.shiftKey && Math.abs(dy) >= Math.abs(dx)) ? dy : dx;
            viewport.scrollLeft += panDelta;
            syncStickyShadows();
          }
          return;
        }

        if (inSide) return;
        if (inTracks) {
          // Owner #12544: vertical wheel scrolls overflowing long charts vertically; otherwise zooms cursor-anchored.
          var hasVertOverflow = container.scrollHeight > container.clientHeight + 2;
          if (hasVertOverflow) return;
          ev.preventDefault();
          scheduleWheelZoom(Math.pow(1.0022, -dy), ev.clientX);
        }
      }, { passive: false });

      viewport.addEventListener('scroll', function () {
        syncStickyShadows();
        if (container._tgZoom && container._tgZoom.taskId === taskId) {
          container._tgZoom.scrollLeft = viewport.scrollLeft || 0;
          container._tgZoom.leftTs = leftEdgeTs();
        }
      });

      // Ruler hover elapsed readout + double-click reset.
      rulerSvg.addEventListener('pointermove', function (ev) {
        if (!state.axis || !rulerSvg.getBoundingClientRect) return;
        var rr = rulerSvg.getBoundingClientRect();
        showScrubber(ev.clientX - rr.left);
      });
      rulerSvg.addEventListener('pointerleave', hideScrubber);
      rulerSvg.addEventListener('dblclick', function (ev) {
        ev.preventDefault();
        applyZoom(1, null);
      });

      // Drag-pan with 5px dead-zone + one-shot click guard so click-to-jump always works.
      var drag = null;
      var suppressNextClick = false;
      viewport.addEventListener('pointerdown', function (ev) {
        if (ev.button !== 0 || state.zoom <= 1.001) return;
        if (ev.target && ev.target.closest && ev.target.closest('.tg-lane-label, .tg-lane-elapsed, .tg-grid-head')) return;
        drag = {
          active: false,
          pointerId: ev.pointerId,
          startX: ev.clientX,
          startY: ev.clientY,
          startScroll: viewport.scrollLeft || 0,
        };
      });
      viewport.addEventListener('pointermove', function (ev) {
        if (!drag || ev.pointerId !== drag.pointerId) return;
        var dx = ev.clientX - drag.startX;
        var dy = ev.clientY - drag.startY;
        if (!drag.active && Math.abs(dx) >= 5 && Math.abs(dx) >= Math.abs(dy)) {
          drag.active = true;
          viewport.classList.add('is-panning');
          hideTooltip();
          hideScrubber();
          if (viewport.setPointerCapture) {
            try { viewport.setPointerCapture(ev.pointerId); } catch (_e) { /* ok */ }
          }
        }
        if (drag.active) {
          viewport.scrollLeft = drag.startScroll - dx;
          syncStickyShadows();
        }
      });
      function endDrag(ev) {
        if (!drag || ev.pointerId !== drag.pointerId) return;
        if (drag.active) {
          suppressNextClick = true;
          viewport.classList.remove('is-panning');
          setTimeout(function () { suppressNextClick = false; }, 0);
        }
        drag = null;
      }
      viewport.addEventListener('pointerup', endDrag);
      viewport.addEventListener('pointercancel', endDrag);
      viewport.addEventListener('click', function (ev) {
        if (suppressNextClick) {
          ev.preventDefault();
          ev.stopPropagation();
          suppressNextClick = false;
        }
      }, true);

      // Keyboard nav (arrows between bars/lanes + +/-/0 zoom).
      chart.addEventListener('keydown', function (ev) {
        if (ev.key === 'Tab') {
          ev.preventDefault();
          return;
        }
        if (ev.key === '+' || ev.key === '=') {
          ev.preventDefault();
          applyZoom(state.zoom * 1.4, null);
          return;
        }
        if (ev.key === '-' || ev.key === '_') {
          ev.preventDefault();
          applyZoom(state.zoom / 1.4, null);
          return;
        }
        if (ev.key === '0') {
          ev.preventDefault();
          applyZoom(1, null);
          return;
        }
        var targetBar = ev.target && ev.target.closest ? ev.target.closest('.tg-bar') : null;
        if (!targetBar) return;
        var lIdx = Number(targetBar.getAttribute('data-lane'));
        var sIdx = Number(targetBar.getAttribute('data-span'));
        var rowBars = state.barGrid[lIdx] || [];
        var curPosIdx = -1;
        for (var bi = 0; bi < rowBars.length; bi += 1) {
          if (Number(rowBars[bi].node.getAttribute('data-span')) === sIdx) {
            curPosIdx = bi;
            break;
          }
        }
        if (ev.key === 'Enter' || ev.key === ' ') {
          ev.preventDefault();
          var cur = curPosIdx >= 0 ? rowBars[curPosIdx] : null;
          if (cur && cb.onJump) {
            var mid = cur.span.to_mid != null ? cur.span.to_mid : cur.span.from_mid;
            if (mid != null) cb.onJump(mid, convId);
          }
          return;
        }
        if (ev.key === 'ArrowRight') {
          ev.preventDefault();
          var next = curPosIdx >= 0 ? rowBars[curPosIdx + 1] : null;
          if (next) next.node.focus();
        } else if (ev.key === 'ArrowLeft') {
          ev.preventDefault();
          var prev = curPosIdx > 0 ? rowBars[curPosIdx - 1] : null;
          if (prev) prev.node.focus();
        } else if (ev.key === 'ArrowDown' || ev.key === 'ArrowUp') {
          ev.preventDefault();
          var nonEmptyRows = state.barGrid.map(function (arr, idx) { return arr.length ? idx : -1; }).filter(function (x) { return x >= 0; });
          var curObj = curPosIdx >= 0 ? rowBars[curPosIdx] : null;
          var curRowPos = nonEmptyRows.indexOf(lIdx);
          if (curRowPos < 0) return;
          var targetPos = curRowPos + (ev.key === 'ArrowDown' ? 1 : -1);
          if (targetPos >= nonEmptyRows.length) {
            if (cb.onFocusClose) cb.onFocusClose();
            return;
          }
          if (targetPos < 0) {
            if (cb.onFocusTabs) cb.onFocusTabs();
            return;
          }
          var targetLane = state.barGrid[nonEmptyRows[targetPos]];
          var best = targetLane[0];
          if (curObj) {
            var bestDist = Math.abs(best.center - curObj.center);
            targetLane.forEach(function (cand) {
              var d = Math.abs(cand.center - curObj.center);
              if (d < bestDist) { bestDist = d; best = cand; }
            });
          }
          if (best) best.node.focus();
        }
      });
    }

    if (!trackWOverride && measureEl && doc.defaultView && doc.defaultView.requestAnimationFrame) {
      doc.defaultView.requestAnimationFrame(function () {
        if (!measureEl.isConnected || !measureEl.getBoundingClientRect || !measureTrack) return;
        var actualW = measureTrack();
        if (actualW >= 120) container._tgMeasured = { cw: container.clientWidth || 0, phone: phone, trackW: actualW };
        if (actualW >= 120 && Math.abs(actualW - trackW) > 1) {
          var nextCb = {};
          Object.keys(cb).forEach(function (k) { nextCb[k] = cb[k]; });
          nextCb.measuredTrackW = actualW;
          nextCb.openSheetLane = container.dataset.openSheetLane || cb.openSheetLane;
          renderGantt(doc, container, timeline, nextCb);
        }
      });
    }

    var coordRow = renderCoordination(doc, container, timeline, cb, { utc: useUtc });
    if (coordRow) container.appendChild(coordRow);

    // Dynamic footer legend: show only stages present in lanes, plus owner dot / inferred verdict iff present.
    var foot = htmlEl(doc, 'div', 'tg-footer');
    var footRow = htmlEl(doc, 'div', 'tg-foot-row');
    var leg = htmlEl(doc, 'div', 'tg-legend');
    var seenStages = {};
    var hasOwnerDot = false;
    var hasInferredChip = false;
    lanes.forEach(function (ln) {
      seenStages[normStage(ln.stage)] = 1;
      if ((ln.dots || []).length) hasOwnerDot = true;
      (ln.spans || []).forEach(function (sp) {
        if (sp.verdict && sp.inferred) hasInferredChip = true;
      });
    });
    ['intake', 'spec', 'build', 'review', 'qa', 'release', 'blocked'].forEach(function (stKey) {
      if (!seenStages[stKey]) return;
      var item = htmlEl(doc, 'span', 'tg-leg-item');
      item.appendChild(htmlEl(doc, 'span', 'tg-dot is-' + stKey));
      item.appendChild(htmlEl(doc, 'span', '', stageLabel(stKey, g)));
      leg.appendChild(item);
    });
    if (hasOwnerDot) {
      var ownerItem = htmlEl(doc, 'span', 'tg-leg-item muted');
      ownerItem.appendChild(htmlEl(doc, 'span', 'tg-leg-owner'));
      ownerItem.appendChild(htmlEl(doc, 'span', '', 'Owner message'));
      leg.appendChild(ownerItem);
    }
    if (hasInferredChip) {
      var infItem = htmlEl(doc, 'span', 'tg-leg-item muted');
      infItem.appendChild(htmlEl(doc, 'span', 'tg-leg-chip'));
      infItem.appendChild(htmlEl(doc, 'span', '', 'Inferred from message text'));
      leg.appendChild(infItem);
    }
    footRow.appendChild(leg);

    var lastMid = null;
    lanes.forEach(function (ln) {
      (ln.spans || []).forEach(function (sp) {
        var m = sp.to_mid != null ? sp.to_mid : sp.from_mid;
        if (m != null && (lastMid == null || m > lastMid)) lastMid = m;
      });
      (ln.dots || []).forEach(function (d) {
        if (d.mid != null && (lastMid == null || d.mid > lastMid)) lastMid = d.mid;
      });
    });
    if (g.window && g.window.end != null) {
      var snapStr = 'Snapshot ' + formatShortTime(g.window.end, useUtc) + ' ' + formatUtcOffset(g.window.end, useUtc) +
        ' · ' + totalSpans + (totalSpans === 1 ? ' turn' : ' turns') +
        (lastMid != null ? ' · #' + lastMid : '');
      footRow.appendChild(htmlEl(doc, 'span', 'tg-snap-meta muted tnum', snapStr));
    }
    foot.appendChild(footRow);
    var footStr = resolveFootnote(g);
    if (footStr) foot.appendChild(htmlEl(doc, 'p', 'tg-footnote muted', footStr));
    container.appendChild(foot);
  }

  function resolvePalette(doc) {
    var html = doc && doc.documentElement;
    var attrTheme = html && html.getAttribute ? html.getAttribute('data-theme') : '';
    var dark = attrTheme === 'dark';
    if (!attrTheme && root.matchMedia) {
      try { dark = !!root.matchMedia('(prefers-color-scheme: dark)').matches; } catch (_e) { dark = false; }
    }
    var base = PALETTE_TOKENS[dark ? 'dark' : 'light'];
    return {
      dark: dark,
      bg: base.bg,
      card: base.card,
      surface: base.surface,
      rulerBg: base.rulerBg,
      text: base.text,
      muted: base.muted,
      line: base.line,
      lineStrong: base.lineStrong,
      grid: base.grid,
      barText: base.barText,
      foldBg: base.foldBg,
      foldStripe: base.foldStripe,
      wait: base.wait,
      stages: Object.assign({}, base.stages),
      edges: base.edges ? Object.assign({}, base.edges) : null,
      chips: {
        pass: Object.assign({}, base.chips.pass),
        hold: Object.assign({}, base.chips.hold),
        blocked: Object.assign({}, base.chips.blocked),
      },
      markers: Object.assign({}, base.markers),
    };
  }

  function escapeXml(str) {
    return String(str == null ? '' : str)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  function serializeNode(node) {
    var tag = node.nodeName;
    var parts = ['<' + tag];
    if (node.attributes) {
      for (var i = 0; i < node.attributes.length; i += 1) {
        var a = node.attributes[i];
        parts.push(' ' + a.name + '="' + escapeXml(a.value) + '"');
      }
    }
    var children = node.childNodes || [];
    if (!children.length) {
      parts.push('/>');
      return parts.join('');
    }
    parts.push('>');
    for (var j = 0; j < children.length; j += 1) {
      var ch = children[j];
      if (ch.nodeType === 3) {
        parts.push(escapeXml(ch.nodeValue));
      } else {
        parts.push(serializeNode(ch));
      }
    }
    parts.push('</' + tag + '>');
    return parts.join('');
  }

  // Standalone SVG builder (1x reproducible overview, resolved concrete hexes, zero href/url()).
  function buildStandaloneSvgString(timeline, docOrOpts, maybeOpts) {
    var doc = docOrOpts && docOrOpts.createElementNS ? docOrOpts : null;
    var opts = (doc ? maybeOpts : docOrOpts) || {};
    var g = timeline && timeline.gantt;
    var t = timeline && timeline.task;
    if (!g || !t) return '';

    var palette = opts.palette || resolvePalette(doc);

    function mk(tag, attrs, text) {
      if (doc) return svgEl(doc, tag, attrs, text);
      var obj = {
        nodeName: tag,
        nodeType: 1,
        attributes: [],
        childNodes: [],
        setAttribute: function (k, v) {
          obj.attributes.push({ name: k, value: String(v) });
        },
        appendChild: function (c) {
          obj.childNodes.push(c);
          return c;
        },
      };
      if (attrs) {
        Object.keys(attrs).forEach(function (k) {
          if (attrs[k] != null) obj.setAttribute(k, attrs[k]);
        });
      }
      if (text != null) obj.childNodes.push({ nodeType: 3, nodeValue: String(text) });
      return obj;
    }

    var W = 1100;
    var padX = 24;
    var labelW = 216;
    var elapsedW = 76;
    var trackX = padX + labelW;
    var trackW = W - trackX - elapsedW - padX;
    var hdrH = 68;
    var kpis = (g.kpis || []).slice(0, 4);
    var kpiH = kpis.length ? 56 : 8;

    var useUtc = !!opts.utc;
    var displayMarkers = decorateMarkers(g.markers, useUtc);
    var axis = buildFoldAxis(g.window, trackW, { phone: false, utc: useUtc, zoom: 1 });
    var markers = layoutMarkers(displayMarkers, axis, trackW);
    var hasStacked = markers.some(function (m) { return m.row > 0; });
    var rulerH = hasStacked ? 60 : 44;
    var band2 = computeRulerBand2Layout(axis, g.window, displayMarkers, { utc: useUtc });
    var ticks = band2.ticks;

    var lanes = g.lanes || [];
    var layouts = lanes.map(function (ln) {
      return computeLaneLayout(ln, axis, { trackH: 36, subtrackH: 28, barH: 22 });
    });
    var totalLanesH = layouts.reduce(function (s, l) { return s + l.laneH; }, 0) || 36;
    var footText = resolveFootnote(g);
    var footH = footText ? 46 : 28;
    var H = hdrH + kpiH + rulerH + totalLanesH + footH + 18;
    var font = 'system-ui, -apple-system, sans-serif';

    var svg = mk('svg', {
      xmlns: SVG_NS,
      width: W,
      height: H,
      viewBox: '0 0 ' + W + ' ' + H,
    });
    svg.appendChild(mk('rect', { x: 0, y: 0, width: W, height: H, rx: 12, fill: palette.bg, stroke: palette.line }));

    svg.appendChild(mk('text', { x: padX, y: 24, fill: palette.muted, 'font-size': '12', 'font-family': font },
      'Project ' + t.project_id + ' · Task #' + t.id));
    svg.appendChild(mk('text', { x: padX, y: 46, fill: palette.text, 'font-size': '17', 'font-weight': '700', 'font-family': font }, t.title || 'Execution timeline'));
    svg.appendChild(mk('text', { x: padX, y: 63, fill: palette.muted, 'font-size': '11.5', 'font-family': font },
      formatDateRange(g.window && g.window.start, g.window && g.window.end, useUtc) +
      (g.status_badge && g.status_badge.text ? ' · ' + g.status_badge.text : '')));

    // Quiet hairline KPI strip (no loud accent stripes).
    if (kpis.length) {
      var kpiY = hdrH + 4;
      var stripW = W - 2 * padX;
      var cellW = stripW / kpis.length;
      svg.appendChild(mk('rect', { x: padX, y: kpiY, width: stripW, height: 46, rx: 8, fill: palette.surface, stroke: palette.line }));
      kpis.forEach(function (k, idx) {
        var kx = padX + idx * cellW;
        if (idx > 0) {
          svg.appendChild(mk('line', { x1: kx, y1: kpiY + 8, x2: kx, y2: kpiY + 38, stroke: palette.line }));
        }
        svg.appendChild(mk('text', { x: kx + 12, y: kpiY + 15, fill: palette.muted, 'font-size': '10.5', 'font-family': font }, k.label));
        svg.appendChild(mk('text', { x: kx + 12, y: kpiY + 32, fill: palette.text, 'font-size': '14', 'font-weight': '700', 'font-family': font }, kpiDisplayValue(k)));
        var subText = kpiDisplaySub(k, g, { utc: useUtc, phone: false });
        if (subText) {
          svg.appendChild(mk('text', { x: kx + 12, y: kpiY + 42, fill: palette.muted, 'font-size': '10', 'font-family': font }, subText));
        }
      });
    }

    var chartY = hdrH + kpiH + 6;
    svg.appendChild(mk('text', { x: padX, y: chartY + rulerH - 8, fill: palette.muted, 'font-size': '11.5', 'font-weight': '600', 'font-family': font }, 'Stage · Owner'));
    svg.appendChild(mk('text', { x: trackX + trackW + elapsedW, y: chartY + rulerH - 8, 'text-anchor': 'end', fill: palette.muted, 'font-size': '11.5', 'font-weight': '600', 'font-family': font }, 'Elapsed'));

    var axisY = chartY + rulerH;
    svg.appendChild(mk('line', { x1: trackX + axis.padL, y1: axisY, x2: trackX + trackW - axis.padR, y2: axisY, stroke: palette.line }));
    var lanesTop = axisY;
    var lanesBot = lanesTop + totalLanesH;

    markers.forEach(function (m) {
      var my = chartY + (m.row === 0 ? 2 : 20);
      var mCol = palette.markers[m.kind] || palette.muted;
      svg.appendChild(mk('line', { x1: trackX + m.anchorX, y1: my + 16, x2: trackX + m.anchorX, y2: lanesBot, stroke: mCol, 'stroke-opacity': '0.4', 'stroke-dasharray': '3 3' }));
      svg.appendChild(mk('rect', { x: trackX + m.pillX, y: my, width: m.pillW, height: 16, rx: 8, fill: palette.card, stroke: mCol }));
      svg.appendChild(mk('text', { x: trackX + m.pillX + m.pillW / 2, y: my + 11.5, 'text-anchor': 'middle', fill: mCol, 'font-size': '10', 'font-weight': '600', 'font-family': font }, m.text));
    });
    band2.foldLabels.forEach(function (fl) {
      svg.appendChild(mk('text', { x: trackX + fl.x, y: axisY - 8, 'text-anchor': 'middle', fill: palette.muted, 'font-size': '9.5', 'font-family': font }, fl.text));
    });
    ticks.forEach(function (tk) {
      svg.appendChild(mk('line', { x1: trackX + tk.x, y1: axisY - 5, x2: trackX + tk.x, y2: lanesBot, stroke: palette.grid }));
      svg.appendChild(mk('text', { x: trackX + tk.x, y: axisY - 8, 'text-anchor': 'middle', fill: palette.muted, 'font-size': '10', 'font-family': font }, tk.label));
    });

    var fakeDoc = { createElementNS: function (_ns, tag) { return mk(tag); } };
    var yCur = lanesTop;
    lanes.forEach(function (lane, idx) {
      var lay = layouts[idx];
      var ly = yCur;
      yCur += lay.laneH;
      var stage = normStage(lane.stage);
      var stCol = palette.stages[stage] || palette.stages.other;
      var stLbl = lane.label || stageLabel(stage, g);
      var pplStr = formatPersonList(lane.people);
      svg.appendChild(mk('line', { x1: padX, y1: ly, x2: W - padX, y2: ly, stroke: palette.line, 'stroke-opacity': '0.6' }));
      svg.appendChild(mk('circle', { cx: padX + 5, cy: ly + lay.laneH / 2, r: 4, fill: stCol }));

      var txtStartX = padX + 14;
      svg.appendChild(mk('text', { x: txtStartX, y: ly + lay.laneH / 2 + 4, fill: palette.text, 'font-size': '11.5', 'font-weight': '600', 'font-family': font }, stLbl));
      var leadP = (lane.people || [])[0];
      if (leadP) {
        var avX = txtStartX + Math.round(stLbl.length * 6.5 + 14);
        if (avX + 26 < trackX) {
          var ac = avatarColors(leadP);
          svg.appendChild(mk('circle', { cx: avX, cy: ly + lay.laneH / 2, r: 7, fill: ac.bg }));
          svg.appendChild(mk('text', { x: avX, y: ly + lay.laneH / 2 + 3, 'text-anchor': 'middle', fill: ac.fg, 'font-size': '7.5', 'font-weight': '700', 'font-family': font }, ac.text));
          var nmX = avX + 11;
          if (leadP.kind === 'agent' && leadP.provider) {
            var pGlyph = String(leadP.provider).slice(0, 1).toUpperCase();
            svg.appendChild(mk('rect', { x: avX + 10, y: ly + lay.laneH / 2 - 5, width: 10, height: 10, rx: 2.5, fill: palette.surface, stroke: palette.lineStrong, 'stroke-width': '0.8' }));
            svg.appendChild(mk('text', { x: avX + 15, y: ly + lay.laneH / 2 + 3, 'text-anchor': 'middle', fill: palette.muted, 'font-size': '7', 'font-weight': '700', 'font-family': font }, pGlyph));
            nmX = avX + 24;
          }
          var maxChars = Math.max(4, Math.floor((trackX - 8 - nmX) / 5.8));
          var shownWho = pplStr.length > maxChars ? pplStr.slice(0, Math.max(1, maxChars - 1)) + '…' : pplStr;
          svg.appendChild(mk('text', { x: nmX, y: ly + lay.laneH / 2 + 4, fill: palette.muted, 'font-size': '11', 'font-family': font }, shownWho));
        }
      }

      var trackGroup = mk('g', { transform: 'translate(' + trackX + ',' + ly + ')' });
      renderLaneTrack(fakeDoc, trackGroup, lane, idx, axis, {
        gantt: g,
        layout: lay,
        trackH: lay.laneH,
        barH: 22,
        staticSvg: true,
        palette: palette,
        utc: useUtc,
        ticks: ticks,
      });
      svg.appendChild(trackGroup);

      svg.appendChild(mk('text', { x: trackX + trackW + elapsedW, y: ly + lay.laneH / 2 + 4, 'text-anchor': 'end', fill: palette.muted, 'font-size': '11.5', 'font-family': font },
        formatDuration(lane.elapsed_sec)));
    });

    var fy = lanesBot + 18;
    var lx = padX;
    var legSeen = {};
    lanes.forEach(function (ln) { legSeen[normStage(ln.stage)] = 1; });
    ['intake', 'spec', 'build', 'review', 'qa', 'release', 'blocked'].forEach(function (stKey) {
      if (!legSeen[stKey]) return;
      var lbl = stageLabel(stKey, g);
      svg.appendChild(mk('circle', { cx: lx + 4, cy: fy - 4, r: 4, fill: palette.stages[stKey] || palette.stages.other }));
      svg.appendChild(mk('text', { x: lx + 12, y: fy, fill: palette.muted, 'font-size': '11', 'font-family': font }, lbl));
      lx += Math.round(lbl.length * 6.4 + 26);
    });
    if (footText) {
      svg.appendChild(mk('text', { x: padX, y: fy + 16, fill: palette.muted, 'font-size': '11', 'font-family': font }, footText));
    }

    return serializeNode(svg);
  }

  function downloadSvg(doc, timeline, opts) {
    if (!timeline || !timeline.gantt || !timeline.task) return '';
    var svgStr = buildStandaloneSvgString(timeline, doc, opts);
    if (!svgStr || !doc.body || typeof Blob === 'undefined' || !doc.defaultView || !doc.defaultView.URL) {
      return svgStr;
    }
    var blob = new Blob([svgStr], { type: 'image/svg+xml;charset=utf-8' });
    var url = doc.defaultView.URL.createObjectURL(blob);
    var a = doc.createElement('a');
    a.href = url;
    a.download = 'task-' + timeline.task.id + '-timeline.svg';
    doc.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(function () {
      doc.defaultView.URL.revokeObjectURL(url);
    }, 1000);
    return svgStr;
  }

  root.LyraTaskGantt = {
    MAX_ZOOM: MAX_ZOOM,
    PALETTE_TOKENS: PALETTE_TOKENS,
    formatDuration: formatDuration,
    formatElapsed: formatElapsed,
    formatShortTime: formatShortTime,
    formatDateRange: formatDateRange,
    formatPersonList: formatPersonList,
    formatWorkerTooltip: formatWorkerTooltip,
    verdictChipMeta: verdictChipMeta,
    provenanceText: provenanceText,
    repeatsVerdict: repeatsVerdict,
    stageLabel: stageLabel,
    defaultViewMode: defaultViewMode,
    computeMaxZoom: computeMaxZoom,
    buildFoldAxis: buildFoldAxis,
    computeTicks: computeTicks,
    computeRulerBand2Layout: computeRulerBand2Layout,
    computeBarLabel: computeBarLabel,
    computeChipPlacement: computeChipPlacement,
    computeLaneLayout: computeLaneLayout,
    layoutMarkers: layoutMarkers,
    placePhoneFoldDay: placePhoneFoldDay,
    resolvePalette: resolvePalette,
    updateDialogHeader: updateDialogHeader,
    renderGantt: renderGantt,
    buildStandaloneSvgString: buildStandaloneSvgString,
    downloadSvg: downloadSvg,
  };
})(typeof window !== 'undefined' ? window : globalThis);
