// Lyra task-timeline.js: Pure Visual Execution Timeline rendering & audit formatting helpers.
// Zero HTML string sinks, zero inline style attributes (CSP style-src-elem 'self' safe).
(function (root) {
  'use strict';

  var SVG_NS = 'http://www.w3.org/2000/svg';
  var STAGES = ['request', 'spec', 'kickoff', 'build', 'review', 'rework', 'qa', 'blocked', 'release', 'note'];
  var STAGE_LABELS = {
    request: 'Request',
    spec: 'Plan',
    kickoff: 'Kickoff',
    build: 'Build',
    review: 'Review',
    rework: 'Rework',
    qa: 'Test',
    blocked: 'Blocked',
    release: 'Release',
    note: 'Note',
  };
  var VERDICT_LABELS = {
    approved: 'Approved',
    changes_requested: 'Changes requested',
    passed: 'Passed',
    failed: 'Failed',
    shipped: 'Shipped',
    rolled_back: 'Rolled back',
    blocked: 'Blocked',
    unblocked: 'Unblocked',
    cancelled: 'Cancelled',
  };
  var VERDICT_TONES = {
    approved: 'ok',
    passed: 'ok',
    shipped: 'ok',
    unblocked: 'ok',
    changes_requested: 'warn',
    rolled_back: 'warn',
    failed: 'bad',
    blocked: 'bad',
    cancelled: 'muted',
  };

  function el(doc, tag, cls, text) {
    var node = doc.createElement(tag);
    if (cls) node.className = cls;
    if (text != null) node.textContent = String(text);
    return node;
  }

  function svgEl(doc, tag, attrs) {
    var node = doc.createElementNS(SVG_NS, tag);
    if (attrs) {
      Object.keys(attrs).forEach(function (k) {
        if (attrs[k] != null) node.setAttribute(k, String(attrs[k]));
      });
    }
    return node;
  }

  function stageLabel(stage) {
    return STAGE_LABELS[stage] || (stage ? String(stage) : 'Note');
  }

  function verdictLabel(verdict) {
    return VERDICT_LABELS[verdict] || (verdict ? String(verdict).replace(/_/g, ' ') : '');
  }

  function verdictTone(verdict) {
    return VERDICT_TONES[verdict] || 'muted';
  }

  function formatDuration(sec) {
    if (sec == null || !isFinite(Number(sec))) return '—';
    var n = Math.max(0, Math.round(Number(sec)));
    if (n < 60) return n + 's';
    var mins = Math.floor(n / 60);
    var remS = n % 60;
    if (mins < 60) return remS ? mins + 'm ' + remS + 's' : mins + 'm';
    var hrs = Math.floor(mins / 60);
    var remM = mins % 60;
    if (hrs < 24) return remM ? hrs + 'h ' + remM + 'm' : hrs + 'h';
    var days = Math.floor(hrs / 24);
    var remH = hrs % 24;
    return remH ? days + 'd ' + remH + 'h' : days + 'd';
  }

  function formatDelta(sec) {
    if (sec == null || !isFinite(Number(sec))) return '';
    return '+' + formatDuration(sec);
  }

  function formatDurationAria(sec) {
    if (sec == null || !isFinite(Number(sec))) return '';
    var n = Math.max(0, Math.round(Number(sec)));
    var d = Math.floor(n / 86400);
    var h = Math.floor((n % 86400) / 3600);
    var m = Math.floor((n % 3600) / 60);
    var s = n % 60;
    var parts = [];
    if (d) parts.push(d + (d === 1 ? ' day' : ' days'));
    if (h) parts.push(h + (h === 1 ? ' hour' : ' hours'));
    if (m) parts.push(m + (m === 1 ? ' minute' : ' minutes'));
    if (s || !parts.length) parts.push(s + (s === 1 ? ' second' : ' seconds'));
    return parts.join(' ');
  }

  function pad2(n) {
    return n < 10 ? '0' + n : String(n);
  }

  function formatClock(ts, useUtc) {
    if (ts == null || !isFinite(Number(ts))) return '';
    var d = new Date(Number(ts) * 1000);
    var hh = useUtc ? d.getUTCHours() : d.getHours();
    var mm = useUtc ? d.getUTCMinutes() : d.getMinutes();
    var ss = useUtc ? d.getUTCSeconds() : d.getSeconds();
    return pad2(hh) + ':' + pad2(mm) + ':' + pad2(ss);
  }

  // Computes horizontal SVG segment layout inside viewBox width [0, totalWidth] with a minimum
  // clickable width for milestone stages (such as release) while keeping proportions accurate.
  function computeSvgSegments(phaseDurations, totalWidth, gap, minSegW) {
    var list = (phaseDurations || []).filter(function (p) { return p && p.stage; });
    if (!list.length) return [];
    var W = totalWidth != null ? totalWidth : 1000;
    var G = list.length > 1 ? (gap != null ? gap : 4) : 0;
    var usable = Math.max(list.length, W - G * (list.length - 1));
    var minW = Math.min(minSegW != null ? minSegW : 24, Math.floor(usable / list.length));
    var totalSec = list.reduce(function (acc, p) { return acc + Math.max(0, Number(p.duration_sec) || 0); }, 0);
    var raw = list.map(function (p) {
      var dur = Math.max(0, Number(p.duration_sec) || 0);
      var share = totalSec > 0 ? dur / totalSec : 1 / list.length;
      return Math.max(minW, share * usable);
    });
    var sumRaw = raw.reduce(function (a, b) { return a + b; }, 0);
    var extra = sumRaw - usable;
    if (extra > 0.01) {
      var flexPool = raw.reduce(function (acc, w) { return acc + Math.max(0, w - minW); }, 0);
      if (flexPool > 0) {
        raw = raw.map(function (w) {
          var flex = Math.max(0, w - minW);
          return w - extra * (flex / flexPool);
        });
      }
    } else if (usable - sumRaw > 0.5) {
      raw[raw.length - 1] += usable - sumRaw;
    }
    var x = 0;
    var out = [];
    for (var i = 0; i < list.length; i++) {
      var w = i === list.length - 1 ? Math.max(minW, W - x) : Math.max(minW, Math.round(raw[i] * 10) / 10);
      if (x + w > W) w = Math.max(1, W - x);
      out.push({
        stage: list[i].stage,
        duration_sec: Number(list[i].duration_sec) || 0,
        share_pct: Number(list[i].share_pct) || 0,
        spans: Number(list[i].spans) || 1,
        x: Math.round(x * 10) / 10,
        width: Math.round(w * 10) / 10,
      });
      x += w + G;
    }
    return out;
  }

  function filterEntries(entries, stageFilter) {
    var list = Array.isArray(entries) ? entries.slice() : [];
    if (!stageFilter || stageFilter === 'all') return list;
    return list.filter(function (e) { return e && e.stage === stageFilter; });
  }

  function formatM21Timeline(payload, opts) {
    if (!payload || !payload.task) return '';
    var o = opts || {};
    var guest = !!o.guest;
    var utc = !!o.utc;
    var t = payload.task;
    var sum = payload.summary || {};
    var origin = payload.origin || null;
    var entries = Array.isArray(payload.entries) ? payload.entries : [];
    var lines = ['### Execution Timeline — Task #' + t.id + ': ' + (t.title || '')];
    var kpis = [];
    if (sum.request_to_live_sec != null) {
      kpis.push((sum.is_active ? 'Request -> Now: ' : 'Request -> Live: ') + formatDuration(sum.request_to_live_sec));
    }
    kpis.push((sum.is_active ? 'Kickoff -> Now: ' : 'Kickoff -> Live: ') + formatDuration(sum.kickoff_to_live_sec));
    var rw = Number(sum.rework_count) || 0;
    kpis.push('Rework: ' + rw + (rw > 0 && sum.rework_sec ? ' (' + formatDuration(sum.rework_sec) + ')' : ''));
    if (sum.bottleneck_stage && !sum.is_active) {
      kpis.push('Bottleneck: ' + stageLabel(sum.bottleneck_stage) + ' (' + formatDuration(sum.bottleneck_sec) + ')');
    } else if (sum.current_stage && sum.is_active) {
      kpis.push('Now: ' + stageLabel(sum.current_stage) + ' (' + formatDuration(sum.current_stage_sec) + ')');
    }
    lines.push(kpis.join(' · '));
    lines.push('');
    if (origin && origin.created_at != null) {
      var who = origin.actor ? (origin.actor.handle ? '@' + origin.actor.handle : origin.actor.display_name) : '';
      var ref = (!guest && origin.message_id != null) ? 'Origin #' + origin.message_id : 'Origin Request';
      lines.push('- ' + formatClock(origin.created_at, utc) + ' — [Request] ' + ref + (who ? ' (' + who + ')' : ''));
    }
    entries.forEach(function (e) {
      var clock = formatClock(e.created_at, utc);
      var parts = ['- ' + clock + ' — [' + stageLabel(e.stage) + ']'];
      if (e.verdict) parts.push('(' + verdictLabel(e.verdict) + ')');
      parts.push(e.summary || '');
      if (e.delta_sec != null && e.delta_sec > 0) parts.push('(' + formatDelta(e.delta_sec) + ')');
      if (!guest) {
        var refs = [];
        if (e.source_message_id != null) refs.push('#' + e.source_message_id);
        var art = e.artifact_refs || {};
        if (art.commit) refs.push('commit ' + String(art.commit).slice(0, 7));
        if (art.tag) refs.push('tag ' + art.tag);
        if (refs.length) parts.push('[' + refs.join(', ') + ']');
      }
      lines.push(parts.join(' '));
    });
    return lines.join('\n');
  }

  function renderKpiStrip(doc, payload) {
    var grid = el(doc, 'div', 'tl-kpis');
    if (!payload || !payload.summary) return grid;
    var sum = payload.summary;
    var hasOrigin = sum.request_to_live_sec != null;
    var active = !!sum.is_active;

    var card1Label = hasOrigin ? (active ? 'Request -> Now' : 'Request -> Live')
      : (active ? 'Created -> Now' : 'Created -> Live');
    var card1Val = hasOrigin ? formatDuration(sum.request_to_live_sec) : formatDuration(sum.kickoff_to_live_sec);
    var card1Sub = hasOrigin ? 'Includes intake wait' : 'No origin message linked';

    var card2Label = active ? 'Kickoff -> Now' : 'Kickoff -> Live';
    var card2Val = formatDuration(sum.kickoff_to_live_sec);
    var card2Sub = sum.blocked_sec > 0 ? 'Blocked: ' + formatDuration(sum.blocked_sec)
      : (sum.handoff_count + (sum.handoff_count === 1 ? ' handoff' : ' handoffs'));

    var rw = Number(sum.rework_count) || 0;
    var card3Val = String(rw);
    var card3Sub = rw > 0 ? formatDuration(sum.rework_sec) + ' in rework' : 'Clean pass';
    var card3Tone = rw > 0 ? ' is-warn' : ' is-muted';

    var card4Label = active ? 'Current stage' : 'Bottleneck';
    var card4Val = active ? stageLabel(sum.current_stage) : (sum.bottleneck_stage ? stageLabel(sum.bottleneck_stage) : 'None');
    var card4Sub = active ? formatDuration(sum.current_stage_sec) + ' in stage'
      : (sum.bottleneck_stage ? formatDuration(sum.bottleneck_sec) : '—');

    var cards = [
      { label: card1Label, value: card1Val, sub: card1Sub, cls: 'tl-kpi' },
      { label: card2Label, value: card2Val, sub: card2Sub, cls: 'tl-kpi' },
      { label: 'Rework loops', value: card3Val, sub: card3Sub, cls: 'tl-kpi' + card3Tone },
      { label: card4Label, value: card4Val, sub: card4Sub, cls: 'tl-kpi' },
    ];
    cards.forEach(function (c) {
      var card = el(doc, 'div', c.cls);
      card.appendChild(el(doc, 'span', 'tl-kpi-label', c.label));
      card.appendChild(el(doc, 'strong', 'tl-kpi-val tnum', c.value));
      card.appendChild(el(doc, 'span', 'tl-kpi-sub', c.sub));
      grid.appendChild(card);
    });
    return grid;
  }

  function renderPhaseBar(doc, payload, activeStage, onSelectStage) {
    var wrap = el(doc, 'div', 'tl-phase-wrap');
    var phases = (payload && payload.phase_durations) || [];
    if (!phases.length) return wrap;
    var stage = activeStage || 'all';
    var segs = computeSvgSegments(phases, 1000, 4, 24);
    var svg = svgEl(doc, 'svg', {
      class: 'tl-bar-svg',
      viewBox: '0 0 1000 28',
      preserveAspectRatio: 'none',
      role: 'img',
      'aria-label': 'Execution time across stages',
    });
    function toggle(targetStage) {
      if (typeof onSelectStage !== 'function') return;
      onSelectStage(stage === targetStage ? 'all' : targetStage);
    }
    segs.forEach(function (seg) {
      var selected = stage === seg.stage;
      var dim = stage !== 'all' && !selected;
      var cls = 'tl-seg is-' + seg.stage + (selected ? ' is-selected' : '') + (dim ? ' is-dim' : '');
      var tip = stageLabel(seg.stage) + ': ' + formatDuration(seg.duration_sec) + ' (' + seg.share_pct + '%)';
      var rect = svgEl(doc, 'rect', {
        x: seg.x,
        y: 2,
        width: seg.width,
        height: 24,
        rx: 4,
        class: cls,
        'data-stage': seg.stage,
        role: 'button',
        tabindex: '0',
        'aria-label': 'Filter by ' + tip,
        'aria-pressed': selected ? 'true' : 'false',
      });
      var title = svgEl(doc, 'title');
      title.textContent = tip;
      rect.appendChild(title);
      rect.addEventListener('click', function () { toggle(seg.stage); });
      rect.addEventListener('keydown', function (ev) {
        if (ev.key === 'Enter' || ev.key === ' ') {
          ev.preventDefault();
          toggle(seg.stage);
        }
      });
      svg.appendChild(rect);
    });
    wrap.appendChild(svg);

    var legend = el(doc, 'div', 'tl-legend');
    phases.forEach(function (p) {
      var selected = stage === p.stage;
      var btn = el(doc, 'button', 'tl-leg-btn ctl-face is-compact' + (selected ? ' is-selected' : ''));
      btn.type = 'button';
      btn.setAttribute('data-stage', p.stage);
      btn.setAttribute('aria-pressed', selected ? 'true' : 'false');
      btn.appendChild(el(doc, 'span', 'tl-swatch is-' + p.stage));
      btn.appendChild(el(doc, 'span', 'tl-leg-name', stageLabel(p.stage)));
      btn.appendChild(el(doc, 'span', 'tl-leg-dur tnum', formatDuration(p.duration_sec) + ' (' + p.share_pct + '%)'));
      btn.addEventListener('click', function () { toggle(p.stage); });
      legend.appendChild(btn);
    });
    if (stage !== 'all') {
      var reset = el(doc, 'button', 'quiet tl-leg-reset ctl-face is-compact', 'All stages');
      reset.type = 'button';
      reset.addEventListener('click', function () {
        if (typeof onSelectStage === 'function') onSelectStage('all');
      });
      legend.appendChild(reset);
    }
    wrap.appendChild(legend);
    return wrap;
  }

  function renderOriginAnchor(doc, payload, callbacks) {
    var origin = payload && payload.origin;
    if (!origin || origin.created_at == null) return null;
    var cb = callbacks || {};
    var box = el(doc, 'div', 'tl-origin');
    box.appendChild(el(doc, 'span', 'pill tl-stage-pill is-request', 'Origin Request'));
    if (origin.message_id != null) {
      var chip = el(doc, 'button', 'tl-chip is-msg ctl-face is-compact', 'Origin #' + origin.message_id);
      chip.type = 'button';
      chip.setAttribute('data-jump-message', String(origin.message_id));
      chip.setAttribute('aria-label', 'Jump to origin message #' + origin.message_id);
      chip.addEventListener('click', function () {
        if (typeof cb.onJumpMessage === 'function') cb.onJumpMessage(origin.message_id, origin.conversation_id);
      });
      box.appendChild(chip);
    }
    if (origin.actor) {
      var who = origin.actor.display_name || (origin.actor.handle ? '@' + origin.actor.handle : '');
      if (who) box.appendChild(el(doc, 'span', 'tl-origin-who', who));
    }
    var timeText = typeof cb.formatTime === 'function' ? cb.formatTime(origin.created_at) : formatClock(origin.created_at);
    var tm = el(doc, 'time', 'tl-origin-time tnum', timeText);
    tm.setAttribute('datetime', new Date(Number(origin.created_at) * 1000).toISOString());
    box.appendChild(tm);
    return box;
  }

  function renderEvidenceChips(doc, entry, callbacks) {
    if (!entry) return null;
    var cb = callbacks || {};
    var guest = !!cb.guest;
    var art = entry.artifact_refs || null;
    var wrap = el(doc, 'div', 'th-evidence');
    var count = 0;

    if (entry.source_message_id != null) {
      var msgBtn = el(doc, 'button', 'tl-chip is-msg ctl-face is-compact', '#' + entry.source_message_id);
      msgBtn.type = 'button';
      msgBtn.setAttribute('data-jump-message', String(entry.source_message_id));
      msgBtn.setAttribute('aria-label', 'Jump to message #' + entry.source_message_id);
      msgBtn.addEventListener('click', function () {
        if (typeof cb.onJumpMessage === 'function') {
          cb.onJumpMessage(entry.source_message_id, entry.source_conversation_id);
        }
      });
      wrap.appendChild(msgBtn);
      count += 1;
    }

    if (!guest && art && art.commit) {
      var shortSha = String(art.commit).slice(0, 7);
      var cBtn = el(doc, 'button', 'tl-chip is-commit ctl-face is-compact', 'commit ' + shortSha);
      cBtn.type = 'button';
      cBtn.setAttribute('data-commit', String(art.commit));
      cBtn.setAttribute('aria-label', 'Copy commit hash ' + art.commit);
      cBtn.addEventListener('click', function () {
        if (typeof cb.onCopyText === 'function') {
          cb.onCopyText(String(art.commit), 'Copied commit ' + shortSha);
        }
      });
      wrap.appendChild(cBtn);
      count += 1;
    }

    if (!guest && art && art.tag) {
      wrap.appendChild(el(doc, 'span', 'tl-chip is-tag', 'tag ' + art.tag));
      count += 1;
    }

    if (!guest && art && art.branch) {
      wrap.appendChild(el(doc, 'span', 'tl-chip is-branch', art.branch));
      count += 1;
    }

    var atts = (art && Array.isArray(art.attachments)) ? art.attachments : [];
    atts.forEach(function (att) {
      if (!att || att.id == null) return;
      var url = '/api/v1/attachments/' + Number(att.id) + (guest ? '?passive=1' : '');
      if (att.kind === 'file') {
        var link = el(doc, 'a', 'tl-chip is-file ctl-face is-compact', att.filename || ('Attachment #' + att.id));
        link.href = url;
        link.target = '_blank';
        link.rel = 'noopener noreferrer';
        wrap.appendChild(link);
        count += 1;
      } else {
        var fig = el(doc, 'span', 'tl-attach-thumb');
        var img = el(doc, 'img');
        img.setAttribute('data-imgpop', '');
        img.dataset.fullSrc = url;
        img.src = url + (guest ? '&thumb=1' : '?thumb=1');
        img.alt = att.filename || 'Timeline attachment';
        img.loading = 'lazy';
        img.width = 48;
        img.height = 36;
        if (typeof cb.enhanceImage === 'function') cb.enhanceImage(img);
        fig.appendChild(img);
        wrap.appendChild(fig);
        count += 1;
      }
    });

    if (!guest && !atts.length && art && Array.isArray(art.attachment_ids)) {
      art.attachment_ids.forEach(function (aid) {
        var aChip = el(doc, 'a', 'tl-chip is-file ctl-face is-compact', 'Attachment #' + aid);
        aChip.href = '/api/v1/attachments/' + Number(aid);
        aChip.target = '_blank';
        aChip.rel = 'noopener noreferrer';
        wrap.appendChild(aChip);
        count += 1;
      });
    }

    return count > 0 ? wrap : null;
  }

  root.LyraTaskTimeline = {
    STAGES: STAGES.slice(),
    STAGE_LABELS: STAGE_LABELS,
    VERDICT_LABELS: VERDICT_LABELS,
    VERDICT_TONES: VERDICT_TONES,
    stageLabel: stageLabel,
    verdictLabel: verdictLabel,
    verdictTone: verdictTone,
    formatDuration: formatDuration,
    formatDelta: formatDelta,
    formatDurationAria: formatDurationAria,
    computeSvgSegments: computeSvgSegments,
    filterEntries: filterEntries,
    formatM21Timeline: formatM21Timeline,
    renderKpiStrip: renderKpiStrip,
    renderPhaseBar: renderPhaseBar,
    renderOriginAnchor: renderOriginAnchor,
    renderEvidenceChips: renderEvidenceChips,
  };
})(typeof window !== 'undefined' ? window : globalThis);
