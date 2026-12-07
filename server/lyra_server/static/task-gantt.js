// Lyra task-gantt.js: Interactive Visual Execution Gantt Timeline & standalone SVG export.
// Lazy-loaded on first Task History dialog open. Zero HTML sinks, zero inline style attributes.
(function (root) {
  'use strict';

  var SVG_NS = 'http://www.w3.org/2000/svg';
  var VALID_STAGES = {
    intake: 1, spec: 1, build: 1, review: 1, qa: 1, release: 1, blocked: 1, other: 1,
  };
  var STAGE_LABELS = {
    intake: 'Intake',
    spec: 'Spec',
    build: 'Build',
    review: 'Code review',
    qa: 'QA',
    release: 'Release',
    blocked: 'Blocked',
    other: 'Other',
  };
  var VERDICT_CHIPS = {
    changes_requested: { text: 'HOLD', tone: 'hold' },
    failed: { text: 'HOLD', tone: 'hold' },
    approved: { text: 'PASS', tone: 'pass' },
    passed: { text: 'PASS', tone: 'pass' },
    blocked: { text: 'BLOCKED', tone: 'blocked' },
    rolled_back: { text: 'ROLLED BACK', tone: 'hold' },
  };
  var TICK_STEPS = [300, 600, 900, 1800, 3600, 7200, 10800, 21600, 43200, 86400];
  var DEFAULT_FOOTNOTE = "Bars run from handoff to the agent's reply in the task chat. Stages can overlap. Gaps over 60 min are folded.";

  function pad2(n) {
    return n < 10 ? '0' + n : String(n);
  }

  function normStage(stage) {
    return VALID_STAGES[stage] ? stage : 'other';
  }

  function stageLabel(stage) {
    return STAGE_LABELS[stage] || STAGE_LABELS.other;
  }

  function verdictChipMeta(verdict) {
    return (verdict && VERDICT_CHIPS[verdict]) || null;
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

  function formatTickLabel(ts, stepSec, useUtc) {
    var d = new Date(Number(ts) * 1000);
    if (stepSec >= 86400) {
      var mon = (useUtc ? d.getUTCMonth() : d.getMonth()) + 1;
      var day = useUtc ? d.getUTCDate() : d.getDate();
      return pad2(mon) + '/' + pad2(day);
    }
    return formatShortTime(ts, useUtc);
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

  // Maps window timestamps [start, end] onto pixel range [padL, trackW - padR],
  // collapsing each idle fold into a fixed break width (26px desktop, 16px phone).
  function buildFoldAxis(windowObj, trackW, opts) {
    var cfg = opts || {};
    var width = Math.max(120, Number(trackW) || 760);
    var phone = !!cfg.phone;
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

    // Merge overlapping folds if any.
    var folds = [];
    rawFolds.forEach(function (f) {
      if (folds.length && f.start <= folds[folds.length - 1].end) {
        folds[folds.length - 1].end = Math.max(folds[folds.length - 1].end, f.end);
      } else {
        folds.push({ start: f.start, end: f.end });
      }
    });

    var foldPx = cfg.foldPx != null ? Number(cfg.foldPx) : (phone ? 16 : 26);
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

    // Build piecewise layout blocks in chronological order.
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
      return { start: p.start, end: p.end, x: p.x, width: p.w, label: p.label, dayLabel: p.dayLabel };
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

    return {
      toX: toX,
      foldBoxes: foldBoxes,
      pieces: pieces,
      totalActiveSec: totalActiveSec,
      trackW: width,
      padL: padL,
      padR: padR,
      usableW: usableW,
      start: wStart,
      end: wEnd,
    };
  }

  function estimatePillWidth(text) {
    return Math.round(String(text || '').length * 6.2 + 16);
  }

  // Computes ruler ticks at 15/30/60m or multi-hour/daily cadence, guaranteed >= 56px apart,
  // skipping within 20px of any fold break and within 24px of Open/Gate/Live/Now marker pills.
  function computeTicks(axis, windowObj, markers, opts) {
    var cfg = opts || {};
    var minGapPx = cfg.minGapPx != null ? Number(cfg.minGapPx) : (cfg.phone ? 52 : 56);
    var foldPad = cfg.foldClearancePx != null ? Number(cfg.foldClearancePx) : 20;
    var markerPad = cfg.markerClearancePx != null ? Number(cfg.markerClearancePx) : 24;
    var useUtc = !!cfg.utc;

    var wStart = windowObj && windowObj.start != null ? Number(windowObj.start) : axis.start;
    var wEnd = windowObj && windowObj.end != null ? Number(windowObj.end) : axis.end;
    if (wEnd <= wStart) return [];

    // Estimate active seconds per pixel across un-folded segments so ticks appear richly in each segment.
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

    var markerAnchors = (markers || []).map(function (m) {
      return axis.toX(m.at);
    });

    var folds = axis.foldBoxes || [];
    var firstTick = Math.ceil(wStart / step) * step;
    var ticks = [];
    var maxIter = 500;
    var lastX = -Infinity;

    for (var t = firstTick, iter = 0; t <= wEnd && iter < maxIter; t += step, iter += 1) {
      // Skip timestamps that sit strictly inside a fold interval.
      var inFold = false;
      for (var fi = 0; fi < folds.length; fi += 1) {
        if (t > folds[fi].start && t < folds[fi].end) {
          inFold = true;
          break;
        }
      }
      if (inFold) continue;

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

      ticks.push({ at: t, x: x, label: formatTickLabel(t, step, useUtc) });
      lastX = x;
    }
    return ticks;
  }

  function computeBarLabel(span, barX, barW, trackW, opts) {
    var cfg = opts || {};
    var dur = formatDuration(Math.max(0, Number(span.end) - Number(span.start)));
    var shortLbl = String(span.label || '');
    var fullLbl = shortLbl ? shortLbl + ' · ' + dur : dur;
    var charW = cfg.charW != null ? Number(cfg.charW) : 6.4;
    var rightLimit = cfg.rightLimit != null ? Number(cfg.rightLimit) : trackW - 4;
    var fullW = fullLbl.length * charW + 10;
    var shortW = shortLbl.length * charW + 10;
    var durW = dur.length * charW + 6;

    if (barW >= fullW) {
      return { mode: 'inside', text: fullLbl, x: barX + barW / 2, anchor: 'middle' };
    }
    if (shortLbl && barW >= shortW) {
      return { mode: 'inside', text: shortLbl, x: barX + barW / 2, anchor: 'middle' };
    }
    if (barX + barW + 5 + durW <= rightLimit) {
      return { mode: 'outside-right', text: dur, x: barX + barW + 5, anchor: 'start' };
    }
    return { mode: 'none', text: '', x: barX, anchor: 'start' };
  }

  // Places verdict chips right of the bar on desktop, flipping left or clamping inside
  // [pad, trackW - pad - chipW] on narrow (e.g. 390px) viewports so chips never clip.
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

  function formatPersonList(people) {
    return (people || []).map(function (p) {
      return (p && (p.display_name || p.handle)) || '';
    }).filter(Boolean).join(' / ');
  }

  function decorateMarkers(markers, useUtc) {
    return (markers || []).map(function (m) {
      var text = m.text;
      if ((m.kind === 'open' && text === 'Open') || (m.kind === 'live' && text === 'Live')) {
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
    if (k.key === 'open_to_gate' && k.from_ts != null && k.to_ts != null) {
      var s = formatShortTime(k.from_ts, useUtc) + ' \u2192 ' + formatShortTime(k.to_ts, useUtc);
      var diff = dayIndex(k.to_ts, useUtc) - dayIndex(k.from_ts, useUtc);
      if (!phone && diff >= 1) {
        s += diff === 1 ? ' +1 day' : ' +' + diff + ' days';
      }
      return s;
    }
    if (k.key === 'open_to_live' && k.idle_sec != null && k.idle_sec > 0) {
      if (phone) return formatDuration(k.idle_sec) + ' idle';
      var overnight = (gantt && gantt.window && Array.isArray(gantt.window.folds) ? gantt.window.folds : []).some(function (f) {
        return dayIndex(f.end, useUtc) > dayIndex(f.start, useUtc);
      });
      return formatDuration(k.idle_sec) + ' of it idle' + (overnight ? ' overnight' : '');
    }
    if (k.key === 'gate_to_live' && phone && k.rel_ref) {
      return String(k.rel_ref);
    }
    return k.sub || '';
  }

  function resolveFootnote(gantt) {
    if (gantt && gantt.data_source === 'history_only' && gantt.footnote) {
      return gantt.footnote;
    }
    if (gantt && gantt.footnote) {
      return DEFAULT_FOOTNOTE + ' ' + gantt.footnote;
    }
    return DEFAULT_FOOTNOTE;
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

  function kpiAccentClass(key) {
    if (key === 'open_to_live' || key === 'active_work') return 'is-build';
    if (key === 'open_to_gate' || key === 'open_to_now') return 'is-spec';
    if (key === 'gate_to_live' || key === 'current_stage') return 'is-release';
    return 'is-hold';
  }

  // Draws diagonal hatch lines strictly inside box [x, y, w, h] (zero <pattern>/url(#) refs).
  function drawFoldHatch(doc, parent, x, y, w, h, lineCls, strokeColor) {
    var step = 6;
    for (var dx = -h; dx < w + h; dx += step) {
      var x1 = x + dx;
      var y1 = y + h;
      var x2 = x + dx + h;
      var y2 = y;
      // Clip segment (x1, y1)->(x2, y2) cleanly to [x, x+w] horizontally along slope -1.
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

  function layoutMarkers(markers, axis, trackW) {
    var laid = [];
    var row0Right = -Infinity;
    (markers || []).forEach(function (m) {
      var ax = axis.toX(m.at);
      var pw = Math.min(trackW - 12, Math.max(40, estimatePillWidth(m.text)));
      var x = Math.max(4, Math.min(trackW - pw - 4, ax - pw / 2));
      var row = 0;
      if (x < row0Right + 4) row = 1;
      if (row === 0) row0Right = x + pw;
      laid.push({
        kind: m.kind,
        at: m.at,
        text: m.text,
        anchorX: ax,
        pillX: x,
        pillW: pw,
        row: row,
      });
    });
    return laid;
  }

  // Renders track primitives for one lane (reused between live interactive chart & SVG export).
  function renderLaneTrack(doc, group, lane, laneIdx, axis, opts) {
    var trackW = axis.trackW;
    var trackH = opts.trackH;
    var barH = opts.barH;
    var barY = Math.round((trackH - barH) / 2);
    var stage = normStage(lane.stage);
    var stageName = stageLabel(stage);
    var peopleStr = formatPersonList(lane.people);
    var barNodes = [];
    var staticSvg = !!opts.staticSvg;
    var palette = opts.palette || null;

    // Lane divider inside SVG so CSS row height matches viewBox height 1:1 (zero border pixel drift).
    if (opts.dividerTop) {
      var divAttrs = { x1: 0, y1: 0.5, x2: trackW, y2: 0.5, class: 'tg-lane-divider' };
      if (staticSvg && palette) divAttrs.stroke = palette.line;
      group.appendChild(svgEl(doc, 'line', divAttrs));
    }

    // 0. Vertical tick gridlines (desktop tracks).
    (opts.ticks || []).forEach(function (tk) {
      var gAttrs = { x1: tk.x, y1: 0, x2: tk.x, y2: trackH, class: 'tg-grid-line' };
      if (staticSvg && palette) gAttrs.stroke = palette.grid;
      group.appendChild(svgEl(doc, 'line', gAttrs));
    });

    // 1. Fold columns.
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
        if (staticSvg && palette) { e1.stroke = palette.line; e2.stroke = palette.line; }
        group.appendChild(svgEl(doc, 'line', e1));
        group.appendChild(svgEl(doc, 'line', e2));
      });
    }

    // 2. Owner circle dots on Intake.
    (lane.dots || []).forEach(function (dot) {
      var dx = axis.toX(dot.at);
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

    // 3. Spans + queue wait lead-ins + clamped verdict chips.
    var prevChipRight = axis.padL;
    var spans = lane.spans || [];
    spans.forEach(function (sp, sIdx) {
      var x0 = axis.toX(sp.start);
      var x1 = axis.toX(sp.end);
      var barW = Math.max(6, x1 - x0);
      if (x0 + barW > trackW - axis.padR) {
        x0 = Math.max(axis.padL, trackW - axis.padR - barW);
      }
      var dur = Math.max(0, Number(sp.end) - Number(sp.start));
      var durTxt = formatDuration(dur);

      // Queue wait lead-in line.
      if (sp.wait_start != null && Number(sp.wait_start) < Number(sp.start)) {
        var wx = axis.toX(sp.wait_start);
        if (x0 - wx >= 2) {
          var cy = Math.round(trackH / 2);
          var wLine = { x1: wx, y1: cy, x2: x0, y2: cy, class: 'tg-wait-line' };
          var wDot = { cx: wx, cy: cy, r: 2, class: 'tg-wait-dot' };
          if (staticSvg && palette) {
            wLine.stroke = palette.wait;
            wLine['stroke-width'] = '1.5';
            wLine['stroke-dasharray'] = '3 2';
            wDot.fill = palette.wait;
          }
          group.appendChild(svgEl(doc, 'line', wLine));
          group.appendChild(svgEl(doc, 'circle', wDot));
        }
      }

      // Compute verdict chip before bar label so right-side label won't collide with chip.
      var chipMeta = verdictChipMeta(sp.verdict);
      var chipInfo = null;
      if (chipMeta) {
        var chipW = Math.round(chipMeta.text.length * 6.3 + 12);
        var placed = computeChipPlacement(x0, barW, chipW, trackW, {
          pad: 4,
          prevRight: prevChipRight,
        });
        chipInfo = { meta: chipMeta, w: chipW, x: placed.x, side: placed.side };
        if (placed.side === 'right') prevChipRight = placed.x + chipW;
      }

      var rightLabelLimit = chipInfo && chipInfo.side === 'right' ? chipInfo.x - 4 : trackW - 4;
      var lbl = computeBarLabel(sp, x0, barW, trackW, { rightLimit: rightLabelLimit });

      var tStart = formatShortTime(sp.start, opts.utc);
      var tEnd = formatShortTime(sp.end, opts.utc);
      var aria = (sp.label || stageName) + ', ' + tStart + ' to ' + tEnd + ', ' + durTxt +
        (chipMeta ? ', ' + chipMeta.text : '') + (sp.live ? ', live' : '');

      var barAttrs = {
        class: 'tg-bar is-' + stage + (sp.live ? ' is-live' : ''),
      };
      if (opts.interactive) {
        barAttrs.role = 'button';
        barAttrs.tabindex = '-1';
        barAttrs['aria-label'] = aria;
        barAttrs['data-lane'] = laneIdx;
        barAttrs['data-span'] = sIdx;
      }
      var barG = svgEl(doc, 'g', barAttrs);

      var rectAttrs = {
        x: Math.round(x0 * 10) / 10,
        y: barY,
        width: Math.round(barW * 10) / 10,
        height: barH,
        rx: 6,
        class: 'tg-bar-rect is-' + stage,
      };
      if (staticSvg && palette) {
        rectAttrs.fill = palette.stages[stage] || palette.stages.other;
      }
      barG.appendChild(svgEl(doc, 'rect', rectAttrs));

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
          cy: Math.round(barY + barH / 2),
          r: 2.5,
          class: 'tg-live-dot',
        };
        if (staticSvg && palette) pulseAttrs.fill = palette.barText;
        barG.appendChild(svgEl(doc, 'circle', pulseAttrs));
      }

      if (opts.interactive) {
        if (opts.onInspectSpan) {
          barG.addEventListener('mouseenter', function () {
            opts.onInspectSpan(sp, stageName, peopleStr, x0 + barW / 2, laneIdx);
          });
          barG.addEventListener('focus', function () {
            if (typeof barG.matches === 'function' && !barG.matches(':focus-visible')) return;
            opts.onInspectSpan(sp, stageName, peopleStr, x0 + barW / 2, laneIdx);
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
      barNodes.push({ node: barG, center: (sp.start + sp.end) / 2, span: sp });

      // Render verdict chip after bar so chip borders always remain readable.
      if (chipInfo) {
        var chH = 16;
        var chY = Math.round((trackH - chH) / 2);
        var chipG = svgEl(doc, 'g', {
          class: 'tg-chip is-' + chipInfo.meta.tone + (sp.inferred ? ' is-inferred' : ''),
        });
        var chRectAttrs = {
          x: Math.round(chipInfo.x * 10) / 10,
          y: chY,
          width: chipInfo.w,
          height: chH,
          rx: 5,
          class: 'tg-chip-rect',
        };
        if (sp.inferred && staticSvg) chRectAttrs['stroke-dasharray'] = '3 2';
        if (staticSvg && palette) {
          var tone = palette.chips[chipInfo.meta.tone] || palette.chips.hold;
          chRectAttrs.fill = tone.bg;
          chRectAttrs.stroke = tone.stroke;
          chRectAttrs['stroke-width'] = '1';
        }
        chipG.appendChild(svgEl(doc, 'rect', chRectAttrs));
        var chTextAttrs = {
          x: Math.round((chipInfo.x + chipInfo.w / 2) * 10) / 10,
          y: chY + 11.5,
          'text-anchor': 'middle',
          class: 'tg-chip-text',
        };
        if (staticSvg && palette) {
          var tTone = palette.chips[chipInfo.meta.tone] || palette.chips.hold;
          chTextAttrs.fill = tTone.text;
          chTextAttrs['font-size'] = '9.5';
          chTextAttrs['font-weight'] = '700';
          chTextAttrs['font-family'] = 'system-ui, -apple-system, sans-serif';
        }
        chipG.appendChild(svgEl(doc, 'text', chTextAttrs, chipInfo.meta.text));
        group.appendChild(chipG);
      }
    });

    return barNodes;
  }

  function updateDialogHeader(doc, timeline, viewMode) {
    var kicker = doc.getElementById('th-kicker');
    var titleEl = doc.getElementById('th-title');
    var taskEl = doc.getElementById('th-task');
    var metaEl = doc.getElementById('th-meta');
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
    var wrap = htmlEl(doc, 'div', 'tg-kpis');
    (gantt.kpis || []).forEach(function (k) {
      var card = htmlEl(doc, 'div', 'tl-kpi tg-kpi ' + kpiAccentClass(k.key));
      card.appendChild(htmlEl(doc, 'div', 'tl-kpi-label', k.label));
      card.appendChild(htmlEl(doc, 'div', 'tl-kpi-val tnum', kpiDisplayValue(k)));
      var subText = kpiDisplaySub(k, gantt, opts);
      if (subText) card.appendChild(htmlEl(doc, 'div', 'tl-kpi-sub tnum', subText));
      wrap.appendChild(card);
    });
    return wrap;
  }

  function openLaneSheet(doc, container, lane, convId, opts) {
    var existing = container.querySelector('.tg-sheet');
    if (existing) existing.remove();
    container.dataset.openSheetLane = opts.laneKey || laneSheetKey(lane);
    var stageName = stageLabel(normStage(lane.stage));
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

    var closeBtn = htmlEl(doc, 'button', 'quiet tg-sheet-close', '×');
    closeBtn.type = 'button';
    closeBtn.setAttribute('aria-label', 'Close lane details');
    hd.appendChild(hLeft);
    hd.appendChild(closeBtn);
    card.appendChild(hd);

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
          var jBtn = htmlEl(doc, 'button', 'primary tg-sheet-jump', 'Jump');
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
        topLine.appendChild(htmlEl(doc, 'span', 'tg-sheet-main', sp.label || stageName));
        var cm = verdictChipMeta(sp.verdict);
        if (cm) {
          topLine.appendChild(htmlEl(doc, 'span', 'pill tg-sheet-verdict is-' + cm.tone + (sp.inferred ? ' is-inferred' : ''), cm.text));
        }
        info.appendChild(topLine);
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
          var jBtn = htmlEl(doc, 'button', 'primary tg-sheet-jump', 'Jump');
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

  function isCompactWidth(container, doc) {
    var w = container && container.clientWidth ? container.clientWidth : 0;
    if (w > 0) return w < 640;
    return !!(doc && doc.defaultView && doc.defaultView.innerWidth < 640);
  }

  function renderGantt(doc, container, timeline, callbacks) {
    var cb = callbacks || {};
    while (container.firstChild) container.removeChild(container.firstChild);
    if (!timeline || !timeline.gantt) return;
    var g = timeline.gantt;
    var convId = timeline.task ? timeline.task.conversation_id : null;
    var useUtc = !!cb.utc;
    var phone = cb.isPhone ? !!cb.isPhone() : isCompactWidth(container, doc);

    container.appendChild(renderKpis(doc, g, { utc: useUtc, phone: phone }));

    var lanes = g.lanes || [];
    var totalSpans = lanes.reduce(function (n, ln) { return n + (ln.spans || []).length; }, 0);
    if (!lanes.length || (g.data_source === 'empty' && totalSpans === 0)) {
      delete container.dataset.openSheetLane;
      container.appendChild(htmlEl(doc, 'p', 'tg-empty muted', 'No agent turns in this task chat yet.'));
      return;
    }

    var displayMarkers = decorateMarkers(g.markers, useUtc);
    var measW = container.clientWidth || (phone ? 358 : 1040);
    var trackWOverride = cb.measuredTrackW ? Number(cb.measuredTrackW) : 0;
    var measureEl = null;
    var trackW = trackWOverride;

    if (phone) {
      delete container.dataset.openSheetLane;
      var pWrap = htmlEl(doc, 'div', 'tg-phone-chart');
      container.appendChild(pWrap);
      var rectPhone = pWrap.getBoundingClientRect ? Math.round(pWrap.getBoundingClientRect().width) : 0;
      trackW = trackWOverride || (rectPhone >= 120 ? rectPhone : Math.max(240, measW - 2));
      measureEl = pWrap;

      var axis = buildFoldAxis(g.window, trackW, { phone: true, foldPx: 16, utc: useUtc });
      var markers = layoutMarkers(displayMarkers, axis, trackW);
      var hasStackedMarkers = markers.some(function (m) { return m.row > 0; });
      var ticks = computeTicks(axis, g.window, displayMarkers, { utc: useUtc, phone: true, minGapPx: 44, foldClearancePx: 14, markerClearancePx: 18 });
      var prH = hasStackedMarkers ? 64 : 50;
      var axisY = hasStackedMarkers ? 48 : 34;

      var bgSvg = svgEl(doc, 'svg', {
        class: 'tg-phone-bg-svg',
        'aria-hidden': 'true',
      });
      pWrap.appendChild(bgSvg);

      var prSvg = svgEl(doc, 'svg', {
        class: 'tg-ruler-svg is-phone' + (hasStackedMarkers ? ' is-stacked' : ''),
        viewBox: '0 0 ' + trackW + ' ' + prH,
        'aria-hidden': 'true',
      });
      (axis.foldBoxes || []).forEach(function (fb) {
        var fcx = Math.max(24, Math.min(trackW - 24, fb.x + fb.width / 2));
        prSvg.appendChild(svgEl(doc, 'rect', { x: fb.x, y: 0, width: fb.width, height: prH, class: 'tg-fold-rect' }));
        drawFoldHatch(doc, prSvg, fb.x, 0, fb.width, prH, 'tg-fold-hatch', null);
        prSvg.appendChild(svgEl(doc, 'line', { x1: fb.x, y1: 0, x2: fb.x, y2: prH, class: 'tg-fold-edge' }));
        prSvg.appendChild(svgEl(doc, 'line', { x1: fb.x + fb.width, y1: 0, x2: fb.x + fb.width, y2: prH, class: 'tg-fold-edge' }));
        if (fb.dayLabel) {
          prSvg.appendChild(svgEl(doc, 'text', { x: fcx, y: 14, 'text-anchor': 'middle', class: 'tg-fold-day' }, fb.dayLabel));
        }
      });
      markers.forEach(function (m) {
        var my = m.row === 0 ? 3 : 23;
        prSvg.appendChild(svgEl(doc, 'line', { x1: m.anchorX, y1: my + 18, x2: m.anchorX, y2: prH, class: 'tg-marker-stem is-' + m.kind }));
      });
      markers.forEach(function (m) {
        var my = m.row === 0 ? 3 : 23;
        var mg = svgEl(doc, 'g', { class: 'tg-marker-pill is-' + m.kind });
        mg.appendChild(svgEl(doc, 'rect', { x: m.pillX, y: my, width: m.pillW, height: 18, rx: 9, class: 'tg-marker-rect' }));
        mg.appendChild(svgEl(doc, 'text', { x: m.pillX + m.pillW / 2, y: my + 12.5, 'text-anchor': 'middle', class: 'tg-marker-text' }, m.text));
        prSvg.appendChild(mg);
      });
      ticks.forEach(function (tk) {
        prSvg.appendChild(svgEl(doc, 'line', { x1: tk.x, y1: prH - 4, x2: tk.x, y2: prH, class: 'tg-tick-line' }));
        prSvg.appendChild(svgEl(doc, 'text', { x: tk.x, y: prH - 8, 'text-anchor': 'middle', class: 'tg-tick-text' }, tk.label));
      });
      prSvg.appendChild(svgEl(doc, 'line', { x1: 0, y1: prH - 0.5, x2: trackW, y2: prH - 0.5, class: 'tg-ruler-border' }));
      pWrap.appendChild(prSvg);

      var matchedRestore = null;
      lanes.forEach(function (lane, laneIdx) {
        var stage = normStage(lane.stage);
        var pplStr = formatPersonList(lane.people);
        var lKey = laneSheetKey(lane);
        var btn = htmlEl(doc, 'button', 'tg-lane-btn');
        btn.type = 'button';
        btn.dataset.laneKey = lKey;
        btn.setAttribute('aria-label', stageLabel(stage) + (pplStr ? ', ' + pplStr : '') + ', elapsed ' + formatDuration(lane.elapsed_sec));

        var top = htmlEl(doc, 'div', 'tg-lane-btn-head');
        var left = htmlEl(doc, 'span', 'tg-lane-btn-title');
        left.appendChild(htmlEl(doc, 'span', 'tg-dot is-' + stage));
        left.appendChild(htmlEl(doc, 'span', 'tg-lane-stage', stageLabel(stage)));
        if (pplStr) {
          left.appendChild(doc.createTextNode(' '));
          left.appendChild(htmlEl(doc, 'span', 'tg-lane-people muted', pplStr));
        }
        top.appendChild(left);
        top.appendChild(htmlEl(doc, 'span', 'tg-lane-elapsed tnum', formatDuration(lane.elapsed_sec)));
        btn.appendChild(top);

        var tSvg = svgEl(doc, 'svg', {
          class: 'tg-track-svg is-phone',
          viewBox: '0 0 ' + trackW + ' 26',
          'aria-hidden': 'true',
        });
        renderLaneTrack(doc, tSvg, lane, laneIdx, axis, {
          trackH: 26, barH: 18, utc: useUtc, skipFolds: true,
        });
        btn.appendChild(tSvg);
        btn.addEventListener('click', function () {
          openLaneSheet(doc, container, lane, convId, {
            laneKey: lKey,
            utc: useUtc,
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
      ticks.forEach(function (tk) {
        bgSvg.appendChild(svgEl(doc, 'line', { x1: tk.x, y1: prH, x2: tk.x, y2: bgH, class: 'tg-grid-line' }));
      });
      (axis.foldBoxes || []).forEach(function (fb) {
        bgSvg.appendChild(svgEl(doc, 'rect', { x: fb.x, y: prH, width: fb.width, height: bgH - prH, class: 'tg-fold-rect' }));
        drawFoldHatch(doc, bgSvg, fb.x, prH, fb.width, bgH - prH, 'tg-fold-hatch', null);
        bgSvg.appendChild(svgEl(doc, 'line', { x1: fb.x, y1: prH, x2: fb.x, y2: bgH, class: 'tg-fold-edge' }));
        bgSvg.appendChild(svgEl(doc, 'line', { x1: fb.x + fb.width, y1: prH, x2: fb.x + fb.width, y2: bgH, class: 'tg-fold-edge' }));
      });
      markers.forEach(function (m) {
        bgSvg.appendChild(svgEl(doc, 'line', { x1: m.anchorX, y1: prH, x2: m.anchorX, y2: bgH, class: 'tg-marker-guide is-' + m.kind }));
      });
      if (matchedRestore) {
        openLaneSheet(doc, container, matchedRestore.lane, convId, {
          laneKey: matchedRestore.key,
          utc: useUtc,
          quiet: true,
          onJump: cb.onJump,
          onDismissFocus: function () { matchedRestore.btn.focus(); },
        });
      }
    } else {
      delete container.dataset.openSheetLane;
      // Desktop multi-lane grid [Stage · Owner | SVG track | Elapsed] + abspos overlay guides & tooltip.
      var chart = htmlEl(doc, 'div', 'tg-chart');
      chart.setAttribute('role', 'region');
      chart.setAttribute('aria-label', 'Execution lanes');

      var hdrLeft = htmlEl(doc, 'div', 'tg-grid-head tg-col-label', 'Stage · Owner');
      var rulerSvg = svgEl(doc, 'svg', {
        class: 'tg-ruler-svg',
        'aria-hidden': 'true',
      });
      var hdrRight = htmlEl(doc, 'div', 'tg-grid-head tg-col-elapsed', 'Elapsed');
      chart.appendChild(hdrLeft);
      chart.appendChild(rulerSvg);
      chart.appendChild(hdrRight);
      container.appendChild(chart);

      var rectDesk = rulerSvg.getBoundingClientRect ? Math.round(rulerSvg.getBoundingClientRect().width) : 0;
      trackW = trackWOverride || (rectDesk >= 120 ? rectDesk : Math.max(320, measW - 282));
      measureEl = rulerSvg;

      var axis = buildFoldAxis(g.window, trackW, { phone: false, utc: useUtc });
      var markers = layoutMarkers(displayMarkers, axis, trackW);
      var hasStackedMarkers = markers.some(function (m) { return m.row > 0; });
      var ticks = computeTicks(axis, g.window, displayMarkers, { utc: useUtc });
      var rulerH = hasStackedMarkers ? 74 : 58;
      var laneH = 36;
      var axisY = rulerH;
      if (hasStackedMarkers) {
        hdrLeft.classList.add('is-stacked');
        rulerSvg.classList.add('is-stacked');
        hdrRight.classList.add('is-stacked');
      }
      rulerSvg.setAttribute('viewBox', '0 0 ' + trackW + ' ' + rulerH);

      (axis.foldBoxes || []).forEach(function (fb) {
        var fcx = Math.max(32, Math.min(trackW - 32, fb.x + fb.width / 2));
        rulerSvg.appendChild(svgEl(doc, 'rect', { x: fb.x, y: 0, width: fb.width, height: rulerH, class: 'tg-fold-rect' }));
        drawFoldHatch(doc, rulerSvg, fb.x, 0, fb.width, rulerH, 'tg-fold-hatch', null);
        rulerSvg.appendChild(svgEl(doc, 'line', { x1: fb.x, y1: 0, x2: fb.x, y2: rulerH, class: 'tg-fold-edge' }));
        rulerSvg.appendChild(svgEl(doc, 'line', { x1: fb.x + fb.width, y1: 0, x2: fb.x + fb.width, y2: rulerH, class: 'tg-fold-edge' }));
        rulerSvg.appendChild(svgEl(doc, 'text', { x: fcx, y: 18, 'text-anchor': 'middle', class: 'tg-fold-label' }, fb.label));
        if (fb.dayLabel) {
          rulerSvg.appendChild(svgEl(doc, 'text', { x: fcx, y: 33, 'text-anchor': 'middle', class: 'tg-fold-day' }, fb.dayLabel));
        }
      });
      markers.forEach(function (m) {
        var my = m.row === 0 ? 5 : 27;
        rulerSvg.appendChild(svgEl(doc, 'line', { x1: m.anchorX, y1: my + 20, x2: m.anchorX, y2: rulerH, class: 'tg-marker-stem is-' + m.kind }));
      });
      markers.forEach(function (m) {
        var my = m.row === 0 ? 5 : 27;
        var mg = svgEl(doc, 'g', { class: 'tg-marker-pill is-' + m.kind });
        mg.appendChild(svgEl(doc, 'rect', { x: m.pillX, y: my, width: m.pillW, height: 20, rx: 10, class: 'tg-marker-rect' }));
        mg.appendChild(svgEl(doc, 'text', { x: m.pillX + m.pillW / 2, y: my + 13.5, 'text-anchor': 'middle', class: 'tg-marker-text' }, m.text));
        rulerSvg.appendChild(mg);
      });
      ticks.forEach(function (tk) {
        rulerSvg.appendChild(svgEl(doc, 'line', { x1: tk.x, y1: axisY - 5, x2: tk.x, y2: axisY, class: 'tg-grid-line' }));
        rulerSvg.appendChild(svgEl(doc, 'text', { x: tk.x, y: axisY - 8, 'text-anchor': 'middle', class: 'tg-tick-text' }, tk.label));
      });
      rulerSvg.appendChild(svgEl(doc, 'line', { x1: 0, y1: rulerH - 0.5, x2: trackW, y2: rulerH - 0.5, class: 'tg-ruler-border' }));

      // Shared abspos overlay SVG for marker guide lines and clamped tooltip (zero grid shift).
      var totalH = rulerH + lanes.length * laneH;
      var overlaySvg = svgEl(doc, 'svg', {
        class: 'tg-overlay-svg',
        viewBox: '0 0 ' + trackW + ' ' + totalH,
        'aria-hidden': 'true',
      });
      markers.forEach(function (m) {
        overlaySvg.appendChild(svgEl(doc, 'line', {
          x1: m.anchorX, y1: rulerH, x2: m.anchorX, y2: totalH,
          class: 'tg-marker-guide is-' + m.kind,
        }));
      });

      var tipG = svgEl(doc, 'g', { class: 'tg-tooltip', hidden: '' });
      var tipBg = svgEl(doc, 'rect', { x: 0, y: 0, width: 240, height: 54, rx: 8, class: 'tg-tip-bg' });
      var tipT1 = svgEl(doc, 'text', { x: 10, y: 16, class: 'tg-tip-title' });
      var tipT2 = svgEl(doc, 'text', { x: 10, y: 32, class: 'tg-tip-line tnum' });
      var tipT3 = svgEl(doc, 'text', { x: 10, y: 47, class: 'tg-tip-meta tnum' });
      tipG.appendChild(tipBg);
      tipG.appendChild(tipT1);
      tipG.appendChild(tipT2);
      tipG.appendChild(tipT3);
      overlaySvg.appendChild(tipG);

      function showTooltip(l1, l2, l3, anchorX, laneIdx) {
        tipT1.textContent = l1;
        tipT2.textContent = l2;
        tipT3.textContent = l3;
        var maxLen = Math.max(l1.length, l2.length, l3.length);
        var tipW = Math.min(trackW - 8, Math.max(170, Math.round(maxLen * 6.5 + 24)));
        var tipH = 54;
        tipBg.setAttribute('width', String(tipW));
        var tx = Math.max(4, Math.min(trackW - tipW - 4, anchorX - tipW / 2));
        var rowTop = rulerH + laneIdx * laneH;
        var ty = rowTop >= tipH + 4 ? rowTop - tipH - 2 : Math.min(totalH - tipH - 2, rowTop + laneH + 2);
        tipG.setAttribute('transform', 'translate(' + Math.round(tx) + ',' + Math.round(ty) + ')');
        tipG.removeAttribute('hidden');
      }

      function hideTooltip() {
        tipG.setAttribute('hidden', '');
      }

      var barGrid = [];
      lanes.forEach(function (lane, laneIdx) {
        var stage = normStage(lane.stage);
        var pplStr = formatPersonList(lane.people);

        var lblCell = htmlEl(doc, 'div', 'tg-lane-label');
        lblCell.appendChild(htmlEl(doc, 'span', 'tg-dot is-' + stage));
        var textWrap = htmlEl(doc, 'span', 'tg-lane-copy');
        textWrap.appendChild(htmlEl(doc, 'span', 'tg-lane-stage', stageLabel(stage)));
        if (pplStr) {
          textWrap.appendChild(doc.createTextNode(' '));
          textWrap.appendChild(htmlEl(doc, 'span', 'tg-lane-people muted', pplStr));
        }
        lblCell.appendChild(textWrap);
        chart.appendChild(lblCell);

        var trackSvg = svgEl(doc, 'svg', {
          class: 'tg-track-svg',
          viewBox: '0 0 ' + trackW + ' ' + laneH,
        });
        var laneBars = renderLaneTrack(doc, trackSvg, lane, laneIdx, axis, {
          trackH: laneH,
          barH: 22,
          dividerTop: true,
          interactive: true,
          utc: useUtc,
          ticks: ticks,
          onInspectSpan: function (sp, sName, who, cx, lIdx) {
            var line1 = sName + (who ? ' · ' + who : '') + (sp.label ? ' (' + sp.label + ')' : '');
            var waitStr = (sp.wait_start != null && sp.wait_start < sp.start)
              ? ' · waited ' + formatDuration(sp.start - sp.wait_start) : '';
            var line2 = formatShortTime(sp.start, useUtc) + '–' + formatShortTime(sp.end, useUtc) +
              ' · ' + formatDuration(sp.end - sp.start) + waitStr;
            var midPart = sp.from_mid != null && sp.to_mid != null && sp.from_mid !== sp.to_mid
              ? '#' + sp.from_mid + ' → #' + sp.to_mid
              : (sp.to_mid != null ? '#' + sp.to_mid : '');
            var line3 = (midPart ? midPart + ' · ' : '') + 'click or Enter to jump';
            showTooltip(line1, line2, line3, cx, lIdx);
          },
          onInspectDot: function (dot, dx, lIdx) {
            showTooltip('Intake · Owner message', formatShortTime(dot.at, useUtc), '#' + dot.mid + ' · click to jump', dx, lIdx);
          },
          onLeave: hideTooltip,
          onJump: function (mid) {
            if (cb.onJump) cb.onJump(mid, convId);
          },
        });
        barGrid.push(laneBars);
        chart.appendChild(trackSvg);

        chart.appendChild(htmlEl(doc, 'div', 'tg-lane-elapsed tnum', formatDuration(lane.elapsed_sec)));
      });

      chart.appendChild(overlaySvg);

      // Keyboard navigation: arrows move between bars/lanes, Enter jumps, Tab never moves focus.
      var nonEmptyRows = barGrid.map(function (arr, idx) { return arr.length ? idx : -1; }).filter(function (x) { return x >= 0; });
      chart.addEventListener('keydown', function (ev) {
        if (ev.key === 'Tab') {
          ev.preventDefault();
          return;
        }
        var targetBar = ev.target && ev.target.closest ? ev.target.closest('.tg-bar') : null;
        if (!targetBar) return;
        var lIdx = Number(targetBar.getAttribute('data-lane'));
        var sIdx = Number(targetBar.getAttribute('data-span'));
        if (ev.key === 'Enter' || ev.key === ' ') {
          ev.preventDefault();
          var cur = barGrid[lIdx] && barGrid[lIdx][sIdx];
          if (cur && cb.onJump) {
            var mid = cur.span.to_mid != null ? cur.span.to_mid : cur.span.from_mid;
            if (mid != null) cb.onJump(mid, convId);
          }
          return;
        }
        if (ev.key === 'ArrowRight') {
          ev.preventDefault();
          var next = barGrid[lIdx] && barGrid[lIdx][sIdx + 1];
          if (next) next.node.focus();
        } else if (ev.key === 'ArrowLeft') {
          ev.preventDefault();
          var prev = barGrid[lIdx] && barGrid[lIdx][sIdx - 1];
          if (prev) prev.node.focus();
        } else if (ev.key === 'ArrowDown' || ev.key === 'ArrowUp') {
          ev.preventDefault();
          var curObj = barGrid[lIdx] && barGrid[lIdx][sIdx];
          var curPos = nonEmptyRows.indexOf(lIdx);
          if (curPos < 0) return;
          var targetPos = curPos + (ev.key === 'ArrowDown' ? 1 : -1);
          if (targetPos >= nonEmptyRows.length) {
            if (cb.onFocusClose) cb.onFocusClose();
            return;
          }
          if (targetPos < 0) {
            if (cb.onFocusTabs) cb.onFocusTabs();
            return;
          }
          var targetLane = barGrid[nonEmptyRows[targetPos]];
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
        if (!measureEl.isConnected || !measureEl.getBoundingClientRect) return;
        var actualW = Math.round(measureEl.getBoundingClientRect().width);
        if (actualW >= 120 && Math.abs(actualW - trackW) > 1) {
          var nextCb = {};
          Object.keys(cb).forEach(function (k) { nextCb[k] = cb[k]; });
          nextCb.measuredTrackW = actualW;
          nextCb.openSheetLane = container.dataset.openSheetLane || cb.openSheetLane;
          renderGantt(doc, container, timeline, nextCb);
        }
      });
    }

    // Bottom legend + snapshot meta + footnote.
    var foot = htmlEl(doc, 'div', 'tg-footer');
    var footRow = htmlEl(doc, 'div', 'tg-foot-row');
    var leg = htmlEl(doc, 'div', 'tg-legend');
    [['intake', 'Intake'], ['spec', 'Spec'], ['build', 'Build'], ['review', 'Review'],
     ['qa', 'QA'], ['release', 'Release']].forEach(function (pair) {
      var item = htmlEl(doc, 'span', 'tg-leg-item');
      item.appendChild(htmlEl(doc, 'span', 'tg-dot is-' + pair[0]));
      item.appendChild(htmlEl(doc, 'span', '', pair[1]));
      leg.appendChild(item);
    });
    var ownerItem = htmlEl(doc, 'span', 'tg-leg-item muted');
    ownerItem.appendChild(htmlEl(doc, 'span', 'tg-leg-owner'));
    ownerItem.appendChild(htmlEl(doc, 'span', '', 'Owner message'));
    leg.appendChild(ownerItem);
    var infItem = htmlEl(doc, 'span', 'tg-leg-item muted');
    infItem.appendChild(htmlEl(doc, 'span', 'tg-leg-chip'));
    infItem.appendChild(htmlEl(doc, 'span', '', 'Verdict read from reply'));
    leg.appendChild(infItem);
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
    foot.appendChild(htmlEl(doc, 'p', 'tg-footnote muted', resolveFootnote(g)));
    container.appendChild(foot);
  }

  function resolvePalette(doc) {
    var dark = doc.documentElement && doc.documentElement.dataset && doc.documentElement.dataset.theme === 'dark';
    var cs = doc.defaultView && doc.defaultView.getComputedStyle ? doc.defaultView.getComputedStyle(doc.documentElement) : null;
    function tok(name, lightFallback, darkFallback) {
      var v = cs ? cs.getPropertyValue(name).trim() : '';
      return v || (dark ? darkFallback : lightFallback);
    }
    return {
      bg: tok('--raised', '#ffffff', '#1b1d22'),
      card: tok('--card', '#f8fafc', '#23262d'),
      text: tok('--text', '#181a1f', '#eef1f6'),
      muted: tok('--muted', '#5f6368', '#9aa0a6'),
      line: tok('--line', '#e2e5ea', '#313640'),
      grid: tok('--tg-grid', '#eef0f3', '#26282c'),
      barText: dark ? '#121316' : '#ffffff',
      foldBg: dark ? '#1b1c1f' : '#e9ebef',
      foldStripe: dark ? '#26282c' : '#cbd5e1',
      wait: tok('--muted', '#64748b', '#94a3b8'),
      stages: {
        intake: tok('--tl-request', '#64748b', '#94a3b8'),
        spec: tok('--tl-spec', '#7c3aed', '#c084fc'),
        build: tok('--tl-build', '#155ec4', '#8ab4f8'),
        review: tok('--tl-review', '#0284c7', '#38bdf8'),
        qa: tok('--tl-qa', '#15803d', '#4ade80'),
        release: tok('--tg-release', '#0f766e', '#2dd4bf'),
        blocked: tok('--tl-blocked', '#c5221f', '#f28b82'),
        other: tok('--tl-note', '#5f6368', '#9aa0a6'),
      },
      chips: {
        hold: {
          bg: dark ? '#3b372c' : '#f4ebe0',
          stroke: dark ? '#fdd663' : '#a35a00',
          text: dark ? '#fdd663' : '#a35a00',
        },
        pass: {
          bg: dark ? '#2c3532' : '#e3eee6',
          stroke: dark ? '#81c995' : '#147231',
          text: dark ? '#81c995' : '#147231',
        },
        blocked: {
          bg: dark ? '#3b1f1b' : '#fef2f2',
          stroke: dark ? '#f87171' : '#dc2626',
          text: dark ? '#fca5a5' : '#991b1b',
        },
      },
      markers: {
        open: dark ? '#94a3b8' : '#475569',
        gate: dark ? '#fbbf24' : '#b45309',
        live: dark ? '#2dd4bf' : '#0f766e',
        now: dark ? '#60a5fa' : '#1d4ed8',
      },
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

  // Serializes DOM SVG cleanly via DOM attributes and child nodes.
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

  // Standalone SVG builder (zero external href/url() refs, resolved colors in presentation attrs).
  function buildStandaloneSvgString(timeline, docOrOpts, maybeOpts) {
    var doc = docOrOpts && docOrOpts.createElementNS ? docOrOpts : null;
    var opts = (doc ? maybeOpts : docOrOpts) || {};
    var g = timeline && timeline.gantt;
    var t = timeline && timeline.task;
    if (!g || !t) return '';

    var palette = opts.palette || (doc ? resolvePalette(doc) : {
      bg: '#ffffff', card: '#f8fafc', text: '#181a1f', muted: '#5f6368', line: '#e2e5ea', grid: '#eef0f3',
      barText: '#ffffff', foldBg: '#e9ebef', foldStripe: '#cbd5e1', wait: '#64748b',
      stages: { intake: '#64748b', spec: '#7c3aed', build: '#155ec4', review: '#0284c7', qa: '#15803d', release: '#0f766e', blocked: '#c5221f', other: '#5f6368' },
      chips: {
        hold: { bg: '#f4ebe0', stroke: '#a35a00', text: '#a35a00' },
        pass: { bg: '#e3eee6', stroke: '#147231', text: '#147231' },
        blocked: { bg: '#fef2f2', stroke: '#dc2626', text: '#991b1b' },
      },
      markers: { open: '#475569', gate: '#b45309', live: '#0f766e', now: '#1d4ed8' },
    });

    // Lightweight virtual node helper when run outside DOM (e.g. Node/jsc unit tests).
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

    var W = 1080;
    var padX = 24;
    var labelW = 190;
    var elapsedW = 76;
    var trackX = padX + labelW;
    var trackW = W - trackX - elapsedW - padX;
    var hdrH = 68;
    var kpiH = 62;
    var rulerH = 44;
    var laneH = 36;
    var lanes = g.lanes || [];
    var footText = resolveFootnote(g);
    var footH = footText ? 46 : 30;
    var H = hdrH + kpiH + rulerH + Math.max(1, lanes.length) * laneH + footH + 18;
    var font = 'system-ui, -apple-system, sans-serif';
    var useUtc = !!opts.utc;

    var svg = mk('svg', {
      xmlns: SVG_NS,
      width: W,
      height: H,
      viewBox: '0 0 ' + W + ' ' + H,
    });
    svg.appendChild(mk('rect', { x: 0, y: 0, width: W, height: H, rx: 12, fill: palette.bg, stroke: palette.line }));

    // Header text + status pill.
    svg.appendChild(mk('text', { x: padX, y: 24, fill: palette.muted, 'font-size': '12', 'font-family': font },
      'Project ' + t.project_id + ' · Task #' + t.id));
    svg.appendChild(mk('text', { x: padX, y: 46, fill: palette.text, 'font-size': '17', 'font-weight': '700', 'font-family': font }, t.title || 'Execution timeline'));
    svg.appendChild(mk('text', { x: padX, y: 63, fill: palette.muted, 'font-size': '11.5', 'font-family': font },
      formatDateRange(g.window && g.window.start, g.window && g.window.end, useUtc) +
      (g.status_badge && g.status_badge.text ? ' · ' + g.status_badge.text : '')));

    // 4 KPI cards as text.
    var kpis = g.kpis || [];
    var cardGap = 10;
    var cardW = Math.floor((W - 2 * padX - 3 * cardGap) / 4);
    var kpiY = hdrH + 4;
    kpis.forEach(function (k, idx) {
      var kx = padX + idx * (cardW + cardGap);
      svg.appendChild(mk('rect', { x: kx, y: kpiY, width: cardW, height: 52, rx: 8, fill: palette.card, stroke: palette.line }));
      var accColor = k.key === 'open_to_live' || k.key === 'active_work' ? palette.stages.build
        : (k.key === 'open_to_gate' || k.key === 'open_to_now' ? palette.stages.spec
          : (k.key === 'gate_to_live' || k.key === 'current_stage' ? palette.stages.release : palette.chips.hold.stroke));
      svg.appendChild(mk('rect', { x: kx, y: kpiY + 4, width: 3, height: 44, rx: 1.5, fill: accColor }));
      svg.appendChild(mk('text', { x: kx + 12, y: kpiY + 17, fill: palette.muted, 'font-size': '11', 'font-family': font }, k.label));
      svg.appendChild(mk('text', { x: kx + 12, y: kpiY + 35, fill: palette.text, 'font-size': '15', 'font-weight': '700', 'font-family': font }, kpiDisplayValue(k)));
      var subText = kpiDisplaySub(k, g, { utc: useUtc, phone: false });
      if (subText) {
        svg.appendChild(mk('text', { x: kx + 12, y: kpiY + 47, fill: palette.muted, 'font-size': '10.5', 'font-family': font }, subText));
      }
    });

    // Ruler + markers.
    var chartY = hdrH + kpiH + 6;
    var displayMarkers = decorateMarkers(g.markers, useUtc);
    var axis = buildFoldAxis(g.window, trackW, { phone: false, utc: useUtc });
    var markers = layoutMarkers(displayMarkers, axis, trackW);
    var ticks = computeTicks(axis, g.window, displayMarkers, { utc: useUtc });

    svg.appendChild(mk('text', { x: padX, y: chartY + 30, fill: palette.muted, 'font-size': '11.5', 'font-weight': '600', 'font-family': font }, 'Stage · Owner'));
    svg.appendChild(mk('text', { x: trackX + trackW + elapsedW, y: chartY + 30, 'text-anchor': 'end', fill: palette.muted, 'font-size': '11.5', 'font-weight': '600', 'font-family': font }, 'Elapsed'));

    var axisY = chartY + 24;
    svg.appendChild(mk('line', { x1: trackX + axis.padL, y1: axisY, x2: trackX + trackW - axis.padR, y2: axisY, stroke: palette.line }));
    var lanesTop = chartY + rulerH;
    var lanesBot = lanesTop + Math.max(1, lanes.length) * laneH;

    markers.forEach(function (m) {
      var my = chartY + (m.row === 0 ? 2 : 16);
      var mCol = palette.markers[m.kind] || palette.muted;
      svg.appendChild(mk('line', { x1: trackX + m.anchorX, y1: my + 15, x2: trackX + m.anchorX, y2: lanesBot, stroke: mCol, 'stroke-opacity': '0.35', 'stroke-dasharray': '3 3' }));
      svg.appendChild(mk('rect', { x: trackX + m.pillX, y: my, width: m.pillW, height: 15, rx: 7.5, fill: palette.card, stroke: mCol }));
      svg.appendChild(mk('text', { x: trackX + m.pillX + m.pillW / 2, y: my + 11, 'text-anchor': 'middle', fill: mCol, 'font-size': '10', 'font-weight': '600', 'font-family': font }, m.text));
    });
    ticks.forEach(function (tk) {
      svg.appendChild(mk('line', { x1: trackX + tk.x, y1: axisY, x2: trackX + tk.x, y2: lanesBot, stroke: palette.grid || palette.line }));
      svg.appendChild(mk('text', { x: trackX + tk.x, y: axisY + 15, 'text-anchor': 'middle', fill: palette.muted, 'font-size': '10', 'font-family': font }, tk.label));
    });
    (axis.foldBoxes || []).forEach(function (fb) {
      var fx = trackX + fb.x + fb.width / 2;
      svg.appendChild(mk('text', { x: fx, y: axisY + 15, 'text-anchor': 'middle', fill: palette.muted, 'font-size': '9.5', 'font-family': font }, fb.label));
      if (fb.dayLabel) {
        svg.appendChild(mk('text', { x: fx, y: axisY - 5, 'text-anchor': 'middle', fill: palette.muted, 'font-size': '9', 'font-family': font }, fb.dayLabel));
      }
    });

    // Lanes.
    var fakeDoc = { createElementNS: function (_ns, tag) { return mk(tag); } };
    lanes.forEach(function (lane, idx) {
      var ly = lanesTop + idx * laneH;
      var stage = normStage(lane.stage);
      var stCol = palette.stages[stage] || palette.stages.other;
      var pplStr = formatPersonList(lane.people);
      svg.appendChild(mk('line', { x1: padX, y1: ly, x2: W - padX, y2: ly, stroke: palette.line, 'stroke-opacity': '0.6' }));
      svg.appendChild(mk('circle', { cx: padX + 5, cy: ly + laneH / 2, r: 4, fill: stCol }));
      svg.appendChild(mk('text', { x: padX + 15, y: ly + laneH / 2 + 4, fill: palette.text, 'font-size': '12', 'font-weight': '600', 'font-family': font },
        stageLabel(stage) + (pplStr ? '  ' + pplStr : '')));

      var trackGroup = mk('g', { transform: 'translate(' + trackX + ',' + ly + ')' });
      renderLaneTrack(fakeDoc, trackGroup, lane, idx, axis, {
        trackH: laneH, barH: 22, staticSvg: true, palette: palette, utc: useUtc, ticks: ticks,
      });
      svg.appendChild(trackGroup);

      svg.appendChild(mk('text', { x: trackX + trackW + elapsedW, y: ly + laneH / 2 + 4, 'text-anchor': 'end', fill: palette.muted, 'font-size': '12', 'font-family': font },
        formatDuration(lane.elapsed_sec)));
    });

    // Footer legend + footnote.
    var fy = lanesBot + 18;
    var lx = padX;
    [['intake', 'Intake'], ['spec', 'Spec'], ['build', 'Build'], ['review', 'Review'],
     ['qa', 'QA'], ['release', 'Release']].forEach(function (pair) {
      svg.appendChild(mk('circle', { cx: lx + 4, cy: fy - 4, r: 4, fill: palette.stages[pair[0]] }));
      svg.appendChild(mk('text', { x: lx + 12, y: fy, fill: palette.muted, 'font-size': '11', 'font-family': font }, pair[1]));
      lx += 74;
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
    formatDuration: formatDuration,
    formatShortTime: formatShortTime,
    formatDateRange: formatDateRange,
    formatPersonList: formatPersonList,
    verdictChipMeta: verdictChipMeta,
    stageLabel: stageLabel,
    defaultViewMode: defaultViewMode,
    buildFoldAxis: buildFoldAxis,
    computeTicks: computeTicks,
    computeBarLabel: computeBarLabel,
    computeChipPlacement: computeChipPlacement,
    updateDialogHeader: updateDialogHeader,
    renderGantt: renderGantt,
    buildStandaloneSvgString: buildStandaloneSvgString,
    downloadSvg: downloadSvg,
  };
})(typeof window !== 'undefined' ? window : globalThis);
