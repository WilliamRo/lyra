// What an agent may know of the open page beside its kind and ids (Task #561): a short closed list of what is on it and
// where, never a name, a text or a selector. Chalk finds its places through the same list and stays off what zones() says.
'use strict';
window.LyraScreenScene = function ({ nav, shielded }) {
  const MOST = 15, OWN = '#screen-chalk, .screen-capsule';
  // Agents draw over none of these, and none of these is ever in a picture for them.
  const CONTROLS = 'form, textarea, input, [contenteditable="true"], .md-q, .ctx-menu:not([hidden]), .toasts, ' +
    ':popover-open:not(.lw-card)';
  let views = new Map(), asked = null, silent = false, odd = '', followed = [];

  // ---- Places, in the window's own pixels ----
  const rect = el => {
    const r = el?.getBoundingClientRect();
    return r?.width && r.height ? { left: r.left, top: r.top, right: r.right, bottom: r.bottom } : null;
  };
  const meet = (a, b, least = 0) => {
    const r = a && b && { left: Math.max(a.left, b.left), top: Math.max(a.top, b.top), right: Math.min(a.right, b.right), bottom: Math.min(a.bottom, b.bottom) };
    return r && r.right - r.left > least && r.bottom - r.top > least ? r : null;
  };
  const share = r => [r.left / innerWidth, r.top / innerHeight, (r.right - r.left) / innerWidth, (r.bottom - r.top) / innerHeight]
    .map(x => Math.floor(1e5 * x) / 1e5);
  const all = () => ({ left: 0, top: 0, right: innerWidth, bottom: innerHeight });

  const full = () => !nav.top() && document.querySelector('.lw-card.is-expanded');
  const home = () => nav.top() || full() || document.body;
  // The widget the page is about: in full view, floating, or opened by the agent.
  const card = () => { const at = nav.page(); return at.at === 'widget' ? full() || nav.widgetCard(at.message_id) || nav.previous?.widget || null : null; };

  // Which page this is. Nothing where no agent may look.
  function where() {
    const at = shielded() ? { at: 'private' } : nav.page();
    return at.at === 'private' ? '' : at.at + '/' + (at.message_id ?? at.task_id ?? at.project_id ?? at.conversation_id ?? '');
  }

  // The page below its bar with the capsule. Chalk begins under it.
  function stage() {
    const dialog = nav.top(), wide = full(), bar = document.querySelector('#main > .topbar');
    const head = dialog ? null : wide ? wide.querySelector(':scope > .lw-head') : bar.offsetHeight ? bar : $('conv-header');
    const page = meet(dialog ? rect(dialog) : all(), all()) || all(), pill = rect($('screen-capsule'));
    page.top = Math.ceil(Math.max(page.top, rect(head)?.bottom || 0, pill && pill.top < innerHeight / 3 ? pill.bottom + 5 : 0));
    return page;
  }
  function zones() {
    const chalk = $('screen-chalk'), was = chalk?.style.pointerEvents;
    if (chalk) chalk.style.pointerEvents = 'none';                        // looks through it
    try { return held(); } finally { if (chalk) chalk.style.pointerEvents = was; }
  }
  function held() {
    const { top } = stage(), found = top > 0 ? [{ left: 0, top: 0, right: innerWidth, bottom: top }] : [], base = home(), taken = [];
    for (const el of [...base.querySelectorAll(CONTROLS), ...document.querySelectorAll('.screen-capsule')]) {
      if (el.closest('#screen-chalk') || taken.some(x => x.contains(el))) continue;
      const r = meet(rect(el), all());
      if (!r) continue;
      // Something can lie behind an open window. Then no point of it can be pressed.
      const x = (r.right - r.left) / 8, y = (r.bottom - r.top) / 8;
      const near = [[4, 4], [1, 1], [7, 1], [1, 7], [7, 7]].some(([i, j]) => {
        const hit = document.elementFromPoint(r.left + i * x, r.top + j * y);
        return hit && (el.contains(hit) || hit.closest(OWN) || hit.contains(el));
      });
      if (!near) continue;
      taken.push(el);
      found.push({ left: Math.floor(r.left) - 2, top: Math.floor(r.top) - 2, right: Math.ceil(r.right) + 2, bottom: Math.ceil(r.bottom) + 2, el });
    }
    return found;
  }

  // ---- What is on the page. The ids are the server's own, the views' come from the widget's frame. ----
  const inline = id => msgNode(id)?.querySelector('.lw-card[data-widget-mid="' + id + '"]');
  const finders = {
    c: id => S.conv?.id === id && threadVisible() ? $('messages') : null,
    m: id => { const row = msgNode(id); return row?.querySelector(':scope > .bubble') || row; },
    w: id => (card() || inline(id))?.querySelector('.lw-frame'),
    t: id => nav.top()?.id === 'task-history-dialog' ? nav.top() : $('projects').querySelector('.task[data-task-id="' + id + '"]'),
    p: id => $('projects').querySelector(S.view.projectView === 'detail' ? '.proj-detail' : '.proj-card[data-project-id="' + id + '"]'),
    e: id => nav.top()?.querySelector('.cal-slip') || nav.top()?.querySelector('[data-id="' + id + '"]'),       // its card, if that is open
  };
  const VIEW = /^[vSf]/;
  function find(key) {
    const [kind, id] = key.split(':');
    return finders[kind]?.(Number(id)) || null;
  }
  function keys(at) {
    const rows = sel => [...$('projects').querySelectorAll(sel)];
    return at.at === 'chat' ? [...at.message_ids].reverse().map(id => (inline(id) ? 'w:' : 'm:') + id).concat('c:' + at.conversation_id)
      : at.at === 'widget' ? ['w:' + at.message_id] : at.at === 'comment_thread' ? ['m:' + at.message_id]
      : at.at === 'task' ? ['t:' + at.task_id] : at.at === 'calendar' ? at.entry_id ? ['e:' + at.entry_id] : []
      : at.at === 'project' ? rows('.task[data-task-id]').map(el => 't:' + el.dataset.taskId).concat('p:' + at.project_id)
      : at.at === 'projects' ? rows('.proj-card[data-project-id]:not([data-org-id])').map(el => 'p:' + el.dataset.projectId) : [];
  }
  const outer = (f, [l, t, r, b]) => ({ left: f.left + f.scale * l, top: f.top + f.scale * t, right: f.left + f.scale * r, bottom: f.top + f.scale * b });
  // A chat, a widget and an open window hold what moves or breaks anew inside them: a part of such a place is no fixed place.
  const holds = key => !!key && (/^[cw]/.test(key) || !!find(key)?.matches('dialog'));
  // Where something of the list is now: all of it, the part that can be seen, and what it is seen in.
  function spot(key) {
    let whole, within = stage();
    if (VIEW.test(key)) {
      const f = widgetsUI?.agentFrame(card()), box = views.get(key)?.box;
      whole = f && box && outer(f, box);
      within = meet(within, f?.clip);
    } else {
      const el = find(key), pane = el?.closest('#messages, #projects');
      whole = rect(el);
      if (pane) within = meet(within, rect(pane));
    }
    const part = meet(whole, within, 4);
    return part && { whole, part, within };
  }
  function list(at) {
    const found = [];
    for (const [key, view] of views) if (at.at === 'widget') found.push({ key, state: view.state, ...spot(key) });
    for (const key of keys(at).slice(0, 60)) found.push({ key, ...spot(key) });
    // The server takes only about a kilobyte: first what can be seen as a whole, and the chat itself last.
    const rank = x => x.key[0] === 'c' ? 2 : x.whole.bottom > x.part.bottom + 4 || x.whole.top < x.part.top - 4 ? 1 : 0;
    return found.filter(x => x.part).map((x, i) => ({ ...x, i })).sort((a, b) => (at.at === 'chat' ? rank(a) - rank(b) : 0) || a.i - b.i);
  }

  // Asks the widget's frame what can be opened in it now. Two questions at once are one.
  function look(more = {}) {
    const from = card();
    if (!from || !widgetsUI?.agentFrame(from)) { views = new Map(); return Promise.resolve(null); }
    if (asked && !more.open && !more.follow) return asked;
    // One that has just said nothing may hang. All of a step has to be over within five seconds.
    const question = widgetsUI.agentViews(from, { ...more, wait: !more.open ? 1500 : silent ? 2500 : 4200 }).then(told => {
      silent = !told;
      if (told && card() === from) views = new Map(told.views.map(v => [v.id, v]));
      return told;
    }).finally(() => { if (asked === question) asked = null; });
    return asked = question;
  }
  const FRAME = ['conv_id', 'msg_id', 'bundle_sha256', 'frame_gen'];
  function binding() {
    const f = widgetsUI?.agentFrame(card());
    return f && Object.fromEntries([...FRAME, 'local_files'].map(k => [k, f[k]]));
  }
  const same = frame => { const now = binding(); return !!now && FRAME.every(k => now[k] === frame[k]); };

  // What is just opening or sliding has no place yet, and a frame can still tell those of its old size.
  const SLIDES = /^(?:width|height|top|left|right|bottom|inset|margin|padding|translate|scale|transform|flex|grid)/;
  const sliding = () => document.getAnimations().some(a => a.playState === 'running' &&
    (a.transitionProperty ? SLIDES.test(a.transitionProperty) : a.effect?.getTiming().iterations < 3));
  async function settled() {
    for (const until = performance.now() + 700; ; await new Promise(done => setTimeout(done, 40))) {
      const late = performance.now() > until;
      if (!late && sliding()) continue;
      const told = await look();
      if (!told || told.fits || told.size === odd) return told;
      if (late) { odd = told.size; return told; }            // one with a size of its own is waited for only once
    }
  }
  async function page(composer) {
    const told = await settled(), at = nav.page(composer), out = { ...at, protected: shielded() || !!told?.secret };
    if (out.protected) return { at: 'private', protected: true };
    if (at.at === 'private') return out;
    if (at.at === 'widget') {
      const frame = told && binding();
      if (!frame) return out;
      out.frame = { ...frame, views: [...views.keys()] };
    }
    out.elements = list(at).slice(0, MOST).map(x => ({ id: x.key, box: share(x.part), ...(x.state && { state: x.state }) }));
    return out;
  }

  // One of the views, and nothing else in there. The reason it could not be done, or nothing.
  async function open({ verb, view_id, ...frame }, current) {
    if (!same(frame)) return 'stale';
    const told = await look(verb === 'go' ? { open: view_id } : {});
    if (!current()) return 'unavailable';
    if (!same(frame)) return 'stale';
    if (!told) return 'unavailable';
    if (told.secret) return 'protected';
    if (!told.ok && told.busy) return 'owner_active';
    return told.ok && (verb === 'outline' || spot(view_id)) ? '' : 'view_not_found';
  }
  // Chalk on views of a widget has to hear when they move, and chalk on any of it when something scrolls in there. Each
  // frame has a life of its own: it can be gone. It also says once where its views are to begin with. That alone is no move.
  const elsewhere = (a, b) => !a !== !b || (!!a && a.some((x, i) => Math.abs(x - b[i]) > 1));
  function follow(ids, tell) {
    const at = card(), cards = !ids.length ? [] : at ? [at] : keys(nav.page()).filter(k => k[0] === 'w').map(k => find(k)?.closest('.lw-card')).filter(Boolean);
    for (const x of followed) if (!cards.includes(x)) widgetsUI?.agentViews(x, { follow: [], wait: 1500 });
    followed = cards;
    return Promise.all(cards.map(x => {
      const id = 'w:' + x.dataset.widgetMid, moved = (boxes, slid, inside) => {
        if (!boxes) return tell({ id, gone: true });
        const f = slid && widgetsUI.agentFrame(x);
        if (slid) return f && tell({ id, slid: outer(f, slid), inside });
        let news = false;
        for (const [key, box] of boxes) {
          const view = views.get(key);
          if (view && elsewhere(view.box, box)) { view.box = box; news = true; }
        }
        if (news) tell({ id });
      };
      return x === at ? look({ follow: ids.filter(k => VIEW.test(k)).concat('*'), moved }) : widgetsUI?.agentViews(x, { follow: ['*'], moved, wait: 1500 });
    }));
  }

  // ---- Pictures ----
  // The nearest color behind it. A widget without one of its own lies on the card's.
  const backdrop = el => { for (; el; el = el.parentElement) { const color = getComputedStyle(el).backgroundColor; if (!/(?:, 0|\/ 0)\)$/.test(color)) return color; } return '#fff'; };
  // A widget paints the part of itself that lies in the box, in its own frame. What comes back are plain pixels and words.
  async function framed(from, el, r, { box, scale, loops = [], fields, wait }) {
    const f = widgetsUI?.agentFrame(from), seen = f?.clip && meet(box, r);
    if (!seen) return null;
    // At whole pixels, or its edges and letters would be washed out. There the browser has a frame that is not zoomed, too.
    const whole = (v, side) => box[side] + Math.round((v - box[side]) * scale) / scale, part = { left: whole(seen.left, 'left'), top: whole(seen.top, 'top'), right: whole(seen.right, 'left'), bottom: whole(seen.bottom, 'top') };
    const [X, Y, zoom] = Math.abs(r.width - el.offsetWidth) < 1 ? [whole(f.left, 'left'), whole(f.top, 'top'), 1] : [f.left, f.top, f.scale];
    const inner = v => ({ left: (v.left - X) / zoom, top: (v.top - Y) / zoom, right: (v.right - X) / zoom, bottom: (v.bottom - Y) / zoom });
    const what = { crop: inner(part), width: Math.round((part.right - part.left) * scale), height: Math.round((part.bottom - part.top) * scale), base: backdrop(el), fields,
      loops: loops.map(line => line.map(([x, y]) => [(x - X) / zoom, (y - Y) / zoom])) };
    const got = await widgetsUI.agentPicture(from, String(window.LyraScreenPaint), what, wait);
    if (!got) throw new Error('no picture');
    const canvas = h('canvas', { width: what.width, height: what.height });
    canvas.getContext('2d').putImageData(new ImageData(new Uint8ClampedArray(got.pixels), what.width, what.height), 0, 0);
    return { canvas, quote: got.quote, left: part.left, top: part.top, width: part.right - part.left, height: part.bottom - part.top };
  }
  return { page, open, follow, where, look, spot, find, holds, list, zones, stage, home, card, binding, same, rect, meet, share, backdrop, framed, apart: CONTROLS + ', ' + OWN,
    get views() { return views; } };
};
