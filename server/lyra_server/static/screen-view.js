// The picture of the whole window that an agent's look can ask for (Task #565). The page paints itself anew
// (screen-paint.js), and this file says what may be in it: the parts listed below. All that is not on the list is a grey
// plate. So is whatever has an id, unless the server clears that id for this agent. It is asked before anything is painted,
// and checks the same ids again when it gets the picture.
'use strict';
window.LyraScreenView = function ({ scene, chalk }) {
  const EDGE = 2000, PIXELS = 1.48e6, BYTES = 512 * 1024, IDS = 600;
  const layer = chalk.layer, BOX = {}, WORDS = { words: true };

  // Never seen, wherever it stands, and the word on its plate.
  const PLATES = [
    ['Account', '.provider-section :is(.rail-card, .rail-details), .pool-card, .pool-details'], ['Provider', '.provider-head'], ['Machine', '.rail-card, .rail-details'], ['Decision card', '.md-q'], ['Menu', '.ctx-menu'], ['Notice', '.toast, .cal-toast'], ['Needs you', '#needs, #guest-needs'],
    ['Not sent', '.msg.local, #reply-to, #compose-attachments, #draft-slip'], ['Widget actions', '.lw-audit, .is-compact-run'], ['Work in progress', '.live-status'], ['CI log', '.ci-excerpt'],
    ['Reminder', '[class*="cal-rem"]'],                      // the Owner's alone, also inside an entry that is shared (Task #568)
    ['', `#quota-alert, .agent-details, .agent-wait, .agent-work, :is(.tabs, .conv-seg) .count-badge, .conv-back-badge, .atrium-cell:not([data-at-mid], [data-at-native]),
      .cal-write, .cal-note, .cal-slip :is(.up1, .his, .left), .cal-pm-dots, .cal-mm button:not([data-entries]) :is(.ring, .candle),
      :is(.is-imp, .is-crit) > .cal-pm-num:not([data-entries]), :is(.cal-head :is(.cake, .cal-due), .cal-mcell-cake, .cal-pm-cake):not([data-entries]), .screen-details, .screen-capsule.is-asked, .screen-capsule:not([data-state="live"])`],
  ];
  const PLATED = PLATES.map(x => x[1]).join();
  // A box shows itself and holds other parts. Words of its own are left out.
  const PARTS = [[BOX, `html, body, #app, #main, #widget-stage, .topbar, .tabs, #layout, .pane, #atrium-bar, #atrium-line, .toasts,
      .pane-head, .pane-title-row, .pane-head-actions, #roster, #roster-groups, .rail-group, .rail-agents, .provider-section, .pool-tile, .pool-loose, .agent, .agent-row, .agent-face, .agent-text, .agent-line1, .agent-line2,
      .chats, .conv-list-wrap, .conv-list-scroll, #conv-list, .conv-group, .conv-group-head, .conv-group-body, .conv-kids, .conv-view, #chat-tabs, #chat-tabs-list, #pinned-bar,
      #messages, .msg, .bubble, .lw-slot, .thread-skeleton, #composer, .composer-row, .composer-left, .composer-right, #compose-attach-tip, #compose-error-wrap,
      .float-shell, .comment-panel, #projects, .proj-list-wrap, .proj-list, .proj-toolbar, .proj-detail, .proj-memory, .tasks, #task-history-dialog, #task-history-dialog > .sheet-form,
      dialog.calendar, .cal, .cal-page, .cal-body, .cal-grid, .cal-axis, .cal-day, .cal-lane, .cal-rail, .cal-panel, .cal-list, .cal-co, .cal-holbar, .cal-mm-box,
      .cal-mview, .cal-mgrid, .cal-mcell, .cal-mcell-hd, .cal-pm-grid, .cal-pm-cell, .cal-pm-agenda`],
    [WORDS, `.topbar > :is(.brand, #sidebar-toggle, #qs-open, #live, #guest-identity, #notifyToggle, #themeToggle, #logout), .tab, .conn-banner, .pane-title, .pane-head .seg, #agents-count, #roster-reorder-toggle, .roster-grip, .agent-main,
      .agent-face > .avatar, .agent-name, .agent-model, .agent-extra, .prov, .ctx-ring, .pill, .model-pending, .conv-seg, .conv-group-toggle, .conv-kids-foot, .conv-empty, .pager, .pager-spacer, .conv-row, .chat-tab, .ct-nav,
      .conv-header, #task-strip, .pinned-bar-jump, .pinned-bar-float, .pinned-bar-count, .conv-empty-state, .history-edge, .day-sep, .new-pill, #read-only,
      .msg > .avatar, .msg-avatar-btn, .msg-head, .msg-body, .msg-foot, .rx-row, .quote, .file-list, .image-strip, .lw-card, .lw-held, .comment-count, #compose-body, #compose-attach, #compose-mode, #compose-mode-static, #compose-route, #draft-hint,
      #draft-guests, #compose-send, #compose-fit, #compose-image-note, #compose-error, #compose-error-dismiss, .float-shell > header, .float-grip, .comment-card, .screen-capsule, .screen-pointer, .atrium-cell, .atrium-line-item,
      .add-btn, .filters, .proj-card, .proj-head, .task, .proj-mem-toggle, .th-head, .tg-view-bar, #th-gantt, #th-summary, #th-list, #th-pager, #th-status, .sheet-actions,
      .cal-bar, .cal-hours, .cal-corner, .cal-head, .cal-ph, .cal-mm, [data-id], .cal-list > li, .cal-co > :is(.mo, .row, .none), .cal-slip, .cal-foot, .cal-holpill, .cal-hint,
      .cal-mdows, .cal-mcell-d, .cal-mcell-mo, .cal-mcell-hol, .cal-mcell-tag, .cal-mcell-cake, .cal-mo-more, .cal-pm-dow, .cal-pm-num, .cal-pm-hol, .cal-pm-tag, .cal-pm-cake,
      .cal-pm-agenda > h2, .cal-pm-row[data-up], .cal-pm-empty, .cal-panel > :is(.cal-settings-row, .cal-prefs)`]];

  // What an id on an element stands for: a chat's name (c), a message in its own place (b) or words of it elsewhere (m), a
  // widget, a task, a project, a thread of comments or an entry of the calendar. Any other id is unknown, and so private.
  const KINDS = { convId: 'c', liveFor: 'b', msgId: 'm', replyTo: 'm', pinJump: 'm', pinFloat: 'm', parentMsgId: 'm', widgetMid: 'w', widgetHeld: 'w', atMid: 'w', atLine: 'w', taskId: 't', projectId: 'p', threadId: 'h', up: 'e' };
  const IDS_ = /(?:Id|Mid|Org|Conv|Host|For|To|Jump|Float|Remote|Held|Line)$|^(?:id|mid|host|part|up)$/;
  // People everyone here knows, and what belongs to the part around it.
  const KNOWN = new Set(['agentId', 'agentAvatarId', 'memberId', 'poolId', 'attachmentId', 'historyId', 'commentMsgId', 'targetId']);
  const number = id => /^[1-9]\d{0,15}$/.test(id);
  function ids(el, own) {
    const { dataset: d } = el, out = [];
    for (const name in d) {
      if (!IDS_.test(name) || KNOWN.has(name) || d[name] === own) continue;
      const kind = el.matches('.msg') && name === 'msgId' ? 'b' : (name === 'id' || name === 'part') && el.closest('dialog.calendar') ? 'e' : KINDS[name];
      out.push(kind && number(d[name]) ? kind + ':' + d[name] : '');
    }
    if (d.entries) out.push(...d.entries.split(',').map(id => 'e:' + id));                 // a ring, a cake or a sign that something is due
    if (el.matches('.conv-header')) out.push('c:' + S.conv?.id);
    if (el.matches('.conv-excerpt')) out.push('m:' + S.convs.find(c => c.id === Number(el.closest('.conv-row').dataset.convId))?.last?.id);
    if (el.matches('.chat-tab')) out.push(/^conv:\d+$/.test(d.tabKey) ? 'c' + d.tabKey.slice(4) : '');
    if (el.matches('#task-history-dialog')) out.push('t:' + TH.taskId);
    if (el.matches('.proj-detail') && S.view.projectView === 'detail') out.push('p:' + S.view.activeProjectId);
    if (el.matches('.cal-slip')) out.push('e:' + window.LyraCalendar?.page()?.entry_id);
    if (el.matches('.cal-foot:not([hidden])')) out.push('e:' + d.key?.split(',')[0]);
    if (el.matches('.cal-list > li, .cal-co .one')) out.push(...[...el.querySelectorAll('[data-id], [data-up]')].map(x => 'e:' + (x.dataset.id || x.dataset.up)));
    return out;
  }
  // A chip with a number alone, or a tool with nothing but a sign.
  const mute = el => el.matches('.md-msg-ref') || (el.matches('button:not(.atrium-cell)') && !el.textContent.trim() && !el.querySelector('img, canvas'));
  const MEDIA = 'img, svg, canvas, video, iframe, input, textarea, select';
  const empty = el => !el.textContent.trim() && !el.matches(MEDIA) && !el.querySelector(MEDIA);

  // One reading of the page. ok() says what is cleared, and seen gets every part that has an id which matters here, with its
  // place at that moment.
  function rules(ok, seen) {
    return (el, up) => {
      if (el === layer) return up ? false : WORDS;            // last, above all else
      if (el.matches('.sc-chip, .sc-x')) return false;
      if (el.matches('.sc-mark')) { const mark = chalk.marks.get(el.dataset.mark); return mark && (mark.by === 'agent' || mark.sent) ? up : false; }
      if (el.matches(PLATED)) return PLATES.find(x => el.matches(x[1]))[0];
      const own = up?.own, keys = ids(el, own);
      if (el.matches('.agent')) seen.push([el, [], place(el)]);          // nothing to ask, but it has to stand still
      if (keys.length && !mute(el)) {
        seen.push([el, keys, place(el)]);
        if (!keys.every(key => number(key.slice(2)) && ok(key))) return el.matches('.conv-row, .chat-tab') ? 'Private chat' : el.matches('.lw-card, .lw-held') ? 'Private widget' : el.querySelector('.lw-slot') ? '' : 'Private';
      }
      if (el.matches('iframe')) { const f = frame(el); return f && !f.local_files ? up : 'Private widget'; }
      if (el.matches('.agent-extra') && /unread|muted/.test(el.textContent)) return '';
      const rule = up?.words ? WORDS : PARTS.find(x => el.matches(x[1]))?.[0] || (empty(el) ? BOX : null), mine = el.matches('.msg') ? el.dataset.msgId : own;
      return !rule ? '' : mine ? { ...rule, own: mine } : rule;
    };
  }
  const card = el => el.closest('.lw-card'), frame = el => card(el) && widgetsUI?.agentFrame(card(el));

  const roots = marks => [document.documentElement, ...(marks && layer.matches(':popover-open') ? [layer] : [])].map(el => ({ el }));
  const all = () => ({ left: 0, top: 0, right: innerWidth, bottom: innerHeight });
  const place = el => { const r = el.getBoundingClientRect(); return [r.left, r.top, r.width, r.height]; };
  const still = parts => parts.every(([el, , was]) => el.isConnected && place(el).every((x, i) => Math.abs(x - was[i]) < 1));
  // What the agent is told about the page, without the draft: the Owner may be typing.
  const told = ({ composer, ...rest }) => JSON.stringify(rest);

  async function encode(canvas) {
    for (const [type, quality] of [['image/png'], ['image/jpeg', .9], ['image/jpeg', .75], ['image/jpeg', .6]]) {
      const blob = await new Promise(done => canvas.toBlob(done, type, quality));
      if (blob && blob.size <= BYTES) return new Promise((done, fail) => { const r = new FileReader(); r.onload = () => done(r.result.split(',')[1]); r.onerror = fail; r.readAsDataURL(blob); });
    }
    return null;
  }

  // The page as the agent is told of it, and the picture of the same moment. Or why there is none.
  // ask() brings back those of the ids that may be seen, or null where no agent may look.
  async function take({ page, include_chalk, ask, current }) {
    const paper = window.LyraScreenPaint, size = { width: innerWidth, height: innerHeight }, asked = new Set(), no = image_error => ({ page, image_error });
    const scale = Math.min(Math.max(1, devicePixelRatio), EDGE / Math.max(size.width, size.height), Math.sqrt(PIXELS / (size.width * size.height)));
    const what = { crop: all(), width: Math.round(size.width * scale), height: Math.round(size.height * scale), base: scene.backdrop(document.body), fields: true };
    let cleared = new Set();
    const learn = async keys => {
      for (const key of keys) if (asked.size < IDS) asked.add(key);
      const found = await ask(page, [...asked]);
      cleared = new Set(found);
      return !!found;
    };
    const first = [];
    await paper({ ...what, roots: roots(include_chalk), cover: rules(() => true, first), dry: true });
    if (!await learn(first.flatMap(x => x[1]).filter(key => number(key.slice(2))))) return no('protected');
    for (let turn = 0; turn < 2 && current(); turn++) {
      const where = scene.where(), frames = new Map(), seen = [], used = new Set(), fresh = new Set();
      const ok = key => { if (cleared.has(key)) { used.add(key); return true; } if (!asked.has(key)) fresh.add(key); return false; };
      const { canvas } = await paper({ ...what, roots: roots(include_chalk), cover: rules(ok, seen), frame: (el, r) => {
        const f = frame(el);
        frames.set(el, f.frame_gen);
        return scene.framed(card(el), el, r, { box: what.crop, scale, fields: true, wait: 2000 }).catch(() => null);
      } });
      const now = await scene.page();
      if (!current()) break;
      if (now.at === 'private' || !scene.where()) return { page: now, image_error: 'protected' };
      const same = told(now) === told(page) && scene.where() === where && innerWidth === size.width && innerHeight === size.height && [...frames].every(([el, gen]) => frame(el)?.frame_gen === gen);
      page = now;
      if (same && still(seen.filter(([, keys]) => keys.every(key => used.has(key)))) && !(turn === 0 && fresh.size)) {
        const image_b64 = await encode(canvas);
        return image_b64 ? { page, ids: [...used], viewport: [size.width, size.height], image_b64 } : no('unavailable');
      }
      if (turn === 0 && !await learn(fresh)) return no('protected');         // all of them again: what moved may also be locked by now
    }
    return no('stale');
  }
  return { take };
};
