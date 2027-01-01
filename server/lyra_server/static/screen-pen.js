// The Owner's own chalk (Task #561): Draw, circle something, "Explain". The page finds what lies in the circle and has a
// picture painted of that alone (screen-paint.js). Nothing leaves before the Owner presses the button. A field, a button
// that sends, a decision card, a private page, a Guest's widget or one with a local file open is never part of it.
'use strict';
window.LyraScreenPen = function ({ nav, scene, chalk, agent, closed, send, changed }) {
  const MARGIN = 8, SHORT = 16, SHOWN = ['widget', 'chat', 'task', 'project', 'calendar'];
  const EDGE = 2000, PIXELS = 1400000, BYTES = 500000, WORDS = 480, SCENE = 980;
  const { layer, marks } = chalk, chip = h('div', { class: 'sc-chip', role: 'group', 'aria-label': 'What you have circled' });
  let on = false, stroke = null, count = 0, groupCount = 0, burst = null, state = '', timer = 0, asked = null;

  const name = () => agent().display_name || agent().handle || 'the agent', phone = () => innerWidth < 640;
  const mine = () => [...marks.values()].filter(m => m.by === 'owner' && !m.sent && !m.live);
  const unsent = () => [...marks.values()].filter(m => m.by === 'owner' && !m.sent && (!m.live || m.pending));
  const burstMarks = (gid = burst) => gid ? unsent().filter(m => m.groupId === gid) : [];
  const usable = () => !closed() && SHOWN.includes(nav.page().at);

  // ---- Drawing ----
  function start() {
    if (!usable()) return toast('Nothing on this page can be shown to ' + name() + '. Open a chat, a task or a widget.');
    on = true;
    burst = null;
    if (phone()) document.activeElement?.blur();                     // the keyboard would cover half of the page
    layer.classList.add('is-pen');
    layer.addEventListener('touchstart', still, { passive: false });
    scene.look();
    chalk.raise();
    redo();
    changed();
  }
  // The page can be used again. What has been circled waits for its answer.
  function stop() {
    on = false;
    if (stroke) chalk.remove(stroke.mark.id);
    stroke = null;
    layer.classList.remove('is-pen');
    layer.removeEventListener('touchstart', still);
    const done = burst;
    burst = null;
    if (done && burstMarks(done).length) chalk.settleGroup(done, 'owner');
    redo();
    changed();
  }
  function drop() {
    clearTimeout(timer);
    timer = 0;
    asked = null;
    for (const m of unsent()) chalk.remove(m.id);
    burst = null;
    if (on) stop(); else show('');
  }
  function undoStroke() {
    if (stroke) { lift(false); return true; }
    if (!on) return false;
    const list = burstMarks();
    if (!list.length) return false;
    chalk.remove(list.at(-1).id);
    if (!burstMarks().length) burst = null;
    redo();
    return true;
  }
  // To the browser a quick stroke is a swipe, too. Chrome on Android, Windows and Linux lets it run on unseen, and the next
  // press, the one on "Explain", would only stop it. So a finger that draws belongs to the page.
  const still = e => { if (!e.target.closest('button, .sc-chip')) e.preventDefault(); };
  const spot = e => { const { left, right, top, bottom } = stroke.page; return [Math.max(left, Math.min(e.clientX, right)), Math.max(top + 2, Math.min(e.clientY, bottom))]; };
  layer.addEventListener('pointerdown', e => {
    if (!on || stroke || state === 'sending' || !e.isPrimary || e.button || e.target.closest('button, .sc-chip')) return;
    layer.setPointerCapture(e.pointerId);
    if (state === 'no') { for (const m of unsent()) chalk.remove(m.id); burst = null; }              // the next one stands alone
    if (!burst) burst = 'own-g-' + ++groupCount;
    stroke = { pointer: e.pointerId, page: scene.stage(), points: [], mark: chalk.pencil('own-' + ++count, burst) };
    stroke.points.push(spot(e));
    show('');
  });
  layer.addEventListener('mousedown', e => { if (on && !e.target.closest('button')) e.preventDefault(); });   // the message box keeps its place
  layer.addEventListener('pointermove', e => {
    if (e.pointerId !== stroke?.pointer) return;
    const all = e.getCoalescedEvents?.() || [];
    for (const x of all.length ? all : [e]) {
      const p = spot(x), q = stroke.points.at(-1);
      if (Math.hypot(p[0] - q[0], p[1] - q[1]) > 2) stroke.points.push(p);
    }
    stroke.drawn ||= requestAnimationFrame(() => { if (stroke) { stroke.drawn = 0; chalk.extend(stroke.mark, stroke.points); } });
  });
  for (const type of ['pointerup', 'pointercancel', 'lostpointercapture']) layer.addEventListener(type, e => {
    if (e.pointerId === stroke?.pointer) lift(type !== 'pointercancel');
  });
  async function lift(done) {
    const { mark, points } = stroke, long = points.reduce((sum, p, i) => sum + (i ? Math.hypot(p[0] - points[i - 1][0], p[1] - points[i - 1][1]) : 0), 0);
    stroke = null;
    if (!done || long < SHORT || !marks.has(mark.id)) { chalk.remove(mark.id); return show(); }        // a press, no line
    mark.pending = true;
    chalk.extend(mark, points);
    await scene.look();
    mark.pending = false;
    if (!marks.has(mark.id)) return show();
    const [x, y] = [0, 1].map(i => { const all = points.map(p => p[i]); return (Math.min(...all) + Math.max(...all)) / 2; });
    const area = ({ whole: r }) => (r.right - r.left) * (r.bottom - r.top);
    const under = scene.list(nav.page()).filter(({ key, part: r }) => key[0] !== 'c' && x > r.left && x < r.right && y > r.top && y < r.bottom);
    chalk.settle(mark, under.sort((a, b) => area(a) - area(b))[0]?.key);
    mark.beyond = beyond(mark);
    if (!on && !chalk.groups.get('owner:' + mark.groupId)?.settled) chalk.settleGroup(mark.groupId, 'owner');
    show();
  }
  window.addEventListener('keydown', e => {
    if (e.key !== 'Escape' || e.isComposing || (!on && (!state || chip.hidden))) return;     // what cannot be seen is not meant
    if (document.querySelector('#screen-details:popover-open')) return;               // it closes first
    e.preventDefault();
    e.stopImmediatePropagation();
    if (stroke) lift(false); else drop();
  }, true);

  // ---- The chip: under the circle, on a phone at the bottom ----
  function show(next = mine().length ? 'ready' : on ? 'hint' : '', words = '') {
    if (state === 'sent' && next === '' && !words && timer) return;                  // it says so for a while
    clearTimeout(timer);
    timer = 0;
    state = next;
    if (!next) { chip.remove(); if (!marks.size && !on) chalk.hide(); return; }
    const a = name(), small = phone();
    const ask = text => h('button', { type: 'button', class: 'sc-ask', 'aria-label': 'Ask ' + a + ' to explain what you have circled', onclick: explain }, text);
    chip.dataset.state = next;
    chip.replaceChildren(...[
      next === 'hint' && h('span', { text: 'Circle or underline what you mean' }),
      next === 'ready' && h('i', { text: small ? 'Circled' : 'You circled' }),
      next === 'ready' && ask(small ? 'Ask ' + a + ' to explain' : 'Explain → ' + a),
      next === 'ready' && h('button', { type: 'button', class: 'sc-undo', disabled: on && !burstMarks().length,
        'aria-label': on ? 'Undo last stroke' : 'Undo last drawing', text: 'Undo', onclick: () => chalk.undo() }),
      words && h('span', { role: 'status', text: words }),
      next === 'again' && ask('Try again'),
      next !== 'sending' && h('button', { type: 'button', class: small && next === 'ready' ? 'sc-wipe' : 'sc-x', 'aria-label': next === 'hint' ? 'Stop drawing' : 'Remove what you have circled',
        text: small && next === 'ready' ? 'Clear' : '×', onclick: drop }),
    ].filter(Boolean));
    if (chip.parentNode !== layer) layer.append(chip);
    chalk.raise();
    settle();
    chalk.stir();
  }
  const redo = () => { if (!asked || state !== 'sending') show(); };                 // what is on its way keeps saying so
  function around(list) {
    return list.length ? list.reduce((a, b) => ({ left: Math.min(a.left, b.left), top: Math.min(a.top, b.top), right: Math.max(a.right, b.right), bottom: Math.max(a.bottom, b.bottom) })) : null;
  }
  function settle() {
    const page = scene.stage(), shut = scene.zones(), { offsetWidth: w, offsetHeight: high } = chip, circled = around(mine().map(chalk.extent).filter(Boolean));
    const holes = [...shut, ...[...marks.values()].filter(m => m.note && m.at).map(m => m.box)];        // an agent's card is to be read as well
    const floor = Math.min(parseFloat(getComputedStyle(layer).getPropertyValue('--sc-floor')) || innerHeight, page.bottom);
    // The lowest place that is free of the message box and all else that is cut out. If need be it lies on a card.
    const last = (x, holes) => { let y = floor - high - 10; for (let i = 0; i < 9; i++) { const z = holes.find(z => z.left < x + w && z.right > x && z.top < y + high && z.bottom > y); if (!z) break; y = z.top - high - 8; } return y; };
    const lowest = x => { const y = last(x, holes); return y < page.top + 4 ? last(x, shut) : y; };
    const free = (x, y) => y >= page.top + 4 && y + high <= floor - 4 && !holes.some(z => z.left < x + w && z.right > x && z.top < y + high && z.bottom > y);
    let [x, y] = [(page.left + page.right - w) / 2, 0];
    if (phone() || !circled) y = !phone() && !circled ? page.top + 12 : lowest(x);
    else {
      x = Math.max(page.left + 8, Math.min((circled.left + circled.right - w) / 2, page.right - w - 8));
      y = [circled.bottom + 16, circled.top - high - 16].find(y => free(x, y)) ?? lowest(x);
    }
    chip.style.transform = `translate(${Math.round(x)}px, ${Math.round(y)}px)`;
  }
  chalk.pen.on = () => on || !!state;
  chalk.pen.active = () => on;
  chalk.pen.undo = undoStroke;
  chalk.pen.step = () => {
    if (on && !usable()) stop();
    const gone = state === 'ready' && !mine().some(m => m.at);          // what is circled is on another page
    if (chip.hidden !== gone) chip.hidden = gone;
    if (state && state !== 'sending' && !stroke) settle();
  };
  chalk.pen.gone = mark => {
    if (mark.by !== 'owner' || (mark.live && !mark.pending)) return;
    if (burst && !burstMarks().length) burst = null;
    if (state === 'sending') { if (asked && !mine().length) { asked = null; show(); } return; }
    if (mark.sent && state === 'sent') { clearTimeout(timer); timer = 0; show(''); }       // wiped: nothing left to say about it
    else if (!mark.sent) show();
  };

  // ---- What lies in the circle ----
  const plain = text => [...text.replace(/</g, '‹').replace(/>/g, '›').replace(/[\p{C}\p{Extended_Pictographic}\u2028\u2029]+/gu, ' ').replace(/\s+/g, ' ').trim()].slice(0, WORDS).join('').trim();
  const refusal = (no, again) => ({ no, again });
  // How far a line reaches out of what its place is seen in, the messages of a chat say. More than when it was drawn: it has been scrolled away.
  function beyond(mark) {
    const r = chalk.extent(mark), w = r && mark.anchor && scene.spot(mark.anchor)?.within;
    return w ? Math.max(0, w.left - r.left, w.top - r.top, r.right - w.right, r.bottom - w.bottom) : 0;
  }
  const PRIVATE = () => 'Nothing here can be shown to ' + name() + '.';
  function measure() {
    const at = closed() ? { at: 'private' } : nav.page(), page = scene.stage(), lines = mine().map(chalk.extent);
    if (!SHOWN.includes(at.at)) return refusal(PRIVATE());
    if (!lines.length || lines.some(x => !x)) return refusal('Go back to what you have circled first.', true);
    // A line under some words means the words.
    let box = around(lines.map(r => r.closed || r.bottom - r.top > 14 ? r : { ...r, top: r.top - 24 }));
    box = { left: box.left - MARGIN, top: box.top - MARGIN, right: box.right + MARGIN, bottom: box.bottom + MARGIN };
    box = scene.meet(box, page);
    if (!box || mine().some(m => beyond(m) > m.beyond + 2 * MARGIN)) return refusal('Scroll until all of it can be seen.', true);
    const zones = scene.zones();
    for (const z of zones) {                                       // the edge may give way a little, not more
      const near = { left: z.left - 1, top: z.top - 1, right: z.right + 1, bottom: z.bottom + 1 };
      if (!scene.meet(box, near)) continue;
      const [[side, to, lost]] = [['top', near.bottom, near.bottom - box.top], ['bottom', near.top, box.bottom - near.top], ['left', near.right, near.right - box.left],
        ['right', near.left, box.right - near.left]].sort((a, b) => a[2] - b[2]);
      if (lost > 2 * MARGIN) return refusal('There is a field or a button in it that agents never see. Circle less.');
      box[side] = to;
    }
    let found = scene.list(at).filter(({ key, part }) => key[0] !== 'c' && scene.meet(part, box, 5));
    if (at.at === 'calendar') box = scene.meet(box, found[0]?.part, SHORT);
    if (!found.length || !box) return refusal(at.at !== 'calendar' ? PRIVATE() : at.entry_id ? 'Circle something in the entry that is open.' : 'Open an entry first, then circle something in it.');
    if (box.right - box.left < SHORT || box.bottom - box.top < SHORT) return refusal('Circle a little more.');
    if ((box.right - box.left) * (box.bottom - box.top) > .78 * innerWidth * innerHeight) return refusal('Circle a smaller part.');
    // Only what is in the picture is named, and as much of it as the server takes.
    const out = { ...at, protected: false }, cards = at.at === 'widget' ? [scene.card()] : found.filter(x => x.key[0] === 'w').map(x => scene.find(x.key)?.closest('.lw-card'));
    delete out.composer;
    if (at.message_ids) out.message_ids = at.message_ids.filter(id => found.some(x => x.key === 'm:' + id || x.key === 'w:' + id));
    if (cards.length > 1) return refusal('Circle one widget at a time.');
    if (cards.length) {
      const f = widgetsUI?.agentFrame(cards[0]);
      if (!f) return refusal(PRIVATE());
      if (f.local_files) return refusal('A file of yours is open in this widget. It stays private.');
      out.frame = { conv_id: f.conv_id, msg_id: f.msg_id, bundle_sha256: f.bundle_sha256, frame_gen: f.frame_gen, local_files: false, views: [] };
    }
    out.elements = [];
    const path = [], bytes = () => new TextEncoder().encode(JSON.stringify(out)).length;
    let titles = 0;                                                // the server adds the title of each, up to 48 letters
    for (const { key, part, state } of found) {
      const view = /^[vSf]/.test(key);
      out.elements.push({ id: key, box: scene.share(part), ...(state && { state }) });
      if (view) out.frame.views.push(key);
      if (bytes() + (titles += view ? key.length + 12 : 160) > SCENE) {
        out.elements.pop();
        if (view) out.frame.views.pop();
        break;
      }
      if (view && path.length < 6) path.push(key);
    }
    if (!out.elements.length) return refusal(PRIVATE());
    // Of a page only its outermost matched parts are painted. What else lies in the box stays out.
    const parts = found.map(x => ({ el: at.at === 'chat' ? msgNode(Number(x.key.slice(2))) : /^[vSf]/.test(x.key) ? null : scene.find(x.key) })).filter(x => x.el);
    const roots = parts.filter((x, i) => !parts.some((y, j) => j !== i && y.el !== x.el && y.el.contains(x.el))).map(({ el }) => {
      const pane = el.closest('#messages, #projects'), part = scene.meet(box, pane ? scene.rect(pane) : box);
      return { el, part };
    });
    return { box, page: out, path, roots, card: cards[0] || null, zones: zones.map(z => scene.meet(z, { left: 0, top: 0, right: innerWidth, bottom: innerHeight })).filter(Boolean), marks: mine() };
  }

  // ---- The picture ----
  async function paint({ box, roots, card, marks: lines }, scale) {
    const paper = window.LyraScreenPaint, [w, high] = [box.right - box.left, box.bottom - box.top], size = [Math.round(w * scale), Math.round(high * scale)];
    const loops = lines.map(m => {
      const r = chalk.extent(m), [x, y] = m.at;
      return r.closed ? m.line.map(p => [p[0] + x, p[1] + y]) : [[r.left - 4, r.top - 26], [r.right + 4, r.top - 26], [r.right + 4, r.bottom + 4], [r.left - 4, r.bottom + 4]];
    });
    const framed = async (el, r) => card?.contains(el) ? scene.framed(card, el, r, { box, scale, loops }) : null;
    const { canvas, quote } = await paper({ roots, crop: box, width: size[0], height: size[1], base: scene.backdrop(roots[0].el), loops, frame: framed, skip: scene.apart, unsaid: 'button, time, .msg-head' });
    const c = canvas.getContext('2d');
    c.setTransform(scale, 0, 0, scale, -box.left * scale, -box.top * scale);
    for (const m of lines) c.drawImage(m.canvas, m.box.left, m.box.top, m.w, m.h);        // the circle belongs to the question
    const png = await new Promise((done, fail) => canvas.toBlob(blob => blob ? done(blob) : fail(new Error('no picture')), 'image/png'));
    return { png, quote, width: canvas.width, height: canvas.height };
  }
  const text64 = blob => new Promise((done, fail) => { const r = new FileReader(); r.onload = () => done(r.result.split(',')[1]); r.onerror = fail; r.readAsDataURL(blob); });

  // One question at a time, the last one pressed. What is taken back while its picture is painted is not sent, and nothing
  // more is said of it.
  function explain() {
    const own = asked = {};
    ask(agent().id, () => asked !== own).finally(() => { if (asked === own) asked = null; });
  }
  async function ask(to, off) {
    await scene.look();
    if (off()) return;
    const what = measure();
    if (what.no) return show(what.again ? 'again' : 'no', what.no);
    show('sending', 'Sending to ' + name() + '…');
    const { box, page, path } = what, [w, high] = [box.right - box.left, box.bottom - box.top], here = JSON.stringify(box);
    try {
      let scale = Math.min(2, EDGE / w, EDGE / high, Math.sqrt(PIXELS / (w * high))), picture;
      for (let i = 0; i < 4 && (!picture || picture.png.size > BYTES); i++) {
        if (picture) scale *= .92 * Math.sqrt(BYTES / picture.png.size);
        picture = await paint(what, scale);
        if (off()) return;
      }
      const viewport = [Math.round(innerWidth * picture.width / w), Math.round(innerHeight * picture.height / high)], quote = plain(picture.quote);
      if (picture.png.size > 1024 * 512) return show('no', 'Circle a smaller part.');
      const image_b64 = await text64(picture.png), now = measure();
      if (off()) return;
      if (now.no || JSON.stringify(now.box) !== here || JSON.stringify(now.page.frame) !== JSON.stringify(page.frame)) return show('again', 'The page has moved meanwhile.');
      await send({ bounds: scene.share(box), viewport, excluded: what.zones.slice(0, 64).map(scene.share).filter(b => b[2] > 0 && b[3] > 0), page, image_b64,
        ...(page.frame && { path }), ...(quote && { quote }) });
      if (agent().id !== to || (off() && (stroke || (state && state !== 'hint')))) return;     // the grant has ended, or the next circle has begun
      const sentGroup = burst;
      for (const m of what.marks) m.sent = true;
      burst = null;
      if (sentGroup) chalk.settleGroup(sentGroup, 'owner');
      if (on && !off()) stop();
      show('sent', 'Sent. ' + name() + ' answers in your chat.');
      timer = setTimeout(() => { timer = 0; show(); }, 6000);
    } catch (e) {
      if (off()) return;
      if (e.status === 429) show('again', name() + ' has not looked at the last ones yet.');
      else if (!e.status || e.status === 409) show('again', e.message === 'no picture' ? 'The picture could not be made.' : 'This did not reach Lyra.');
      else show('no', e.status === 503 ? 'This server cannot take pictures.' : e.status === 422 ? PRIVATE() : 'This could not be sent.');
    }
  }
  return { start, stop, drop, measure, get on() { return on; }, get busy() { return on || state === 'ready' || state === 'sending' || state === 'again'; } };
};
