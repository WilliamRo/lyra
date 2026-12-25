// Lyra attachments.js: files in the message box and on message cards (Task #465), loaded on first use.
//
// app.js keeps what every chat needs: the list of staged files (S.staged), the plain file card and the Send button.
// It calls in here through withFiles(). This file draws the staged files, uploads them, adds what a video, recording,
// PDF or data card has beyond the plain one, plays media, and takes a large file out of a sent message.
//
// A normal upload is one request. A large file goes up in parts, one file at a time, and continues after a lost
// connection or a server restart from what the server already has.
(function (root) {
  'use strict';

  const doc = root.document;
  const UPLOADS = '/api/v1/attachments/uploads';
  const IMAGE_TYPES = ['image/png', 'image/jpeg', 'image/gif', 'image/webp'];
  const TRIES = 7;                                     // 1 + 2 + 4 + 8 + 15 + 15 s apart, then the person decides
  const STALL_MS = 60000;                              // a part that stops moving is sent again
  const REST_MS = 20000;                               // how long a paused player may keep its connection
  let CARD_POLL_MS = 30000;                            // Spec 5: failed cards poll ?metadata=1 every 30 s while on screen

  Object.assign(ICONS, {
    video: 'M3.5 6.5h11.5v11h-11.5zM15 10.8l5.5-3.3v9l-5.5-3.3',
    audio: 'M9.5 17.5V6l9-2v11.5M9.5 17.5a2.5 2.5 0 11-5 0 2.5 2.5 0 015 0zM18.5 15.5a2.5 2.5 0 11-5 0 2.5 2.5 0 015 0z',
    pdf: 'M6.5 3.5h7.5l4 4v13h-11.5zM14 3.5v4h4M9.5 17v-5.5h1.8a1.7 1.7 0 010 3.4H9.5',
    zip: 'M4 4.5h16v4.5H4zM5.5 9v10.5h13V9M10 13h4',
    data: 'M5 6.3c0-1.7 3.1-2.8 7-2.8s7 1.1 7 2.8-3.1 2.8-7 2.8-7-1.1-7-2.8zM5 6.3v11.4c0 1.7 3.1 2.8 7 2.8s7-1.1 7-2.8V6.3M5 12c0 1.7 3.1 2.8 7 2.8s7-1.1 7-2.8',
    play: 'M8.5 5.5v13l10.5-6.5z',
    trash: 'M4.5 7h15M9.5 7V4.5h5V7M6.5 7l1 12.5h9L17.5 7M10.2 10.5v5.5M13.8 10.5v5.5',
  });

  // --- what a file is -----------------------------------------------------------------------------------------------

  const KINDS = Object.create(null);
  for (const [kind, list] of [['video', 'mp4 m4v mov webm mkv avi'], ['audio', 'm4a mp3 wav ogg oga opus flac aac'], ['pdf', 'pdf'],
    ['zip', 'zip gz tgz bz2 xz zst 7z rar tar'],
    ['data', 'h5 hdf5 nc mat npy npz csv tsv json jsonl xlsx parquet db sqlite edf']]) {
    for (const ext of list.split(' ')) KINDS[ext] = kind;
  }
  const extOf = (name) => (name.includes('.') ? name.split('.').pop().toLowerCase() : '');
  const plainExt = (ext) => Object.hasOwn(FILE_MIMES, ext);
  const media = (f) => /^(video|audio)\//.exec(f.mime_type || '')?.[1];
  const isLarge = (f) => isFileAttachment(f) && !Object.values(FILE_MIMES).includes(f.mime_type);

  // The server only calls a file a video, a recording or a PDF after looking at its first bytes. The name decides the
  // icon of everything else, and never what the card can do.
  function kindOf(f) {
    const ext = extOf(f.filename || '');
    return plainExt(ext) ? ext : media(f) || (f.mime_type === 'application/pdf' ? 'pdf' : KINDS[ext] || 'txt');
  }

  // --- Task #465 step 2: failed / offline external file cards (Panel 9) & 30 s visible-card auto-recovery ----------

  const cardFaults = new Map();                        // attachment id -> 'offline' | 'damaged' | 'missing' | 'gone'
  const cardPolls = new Map();                         // attachment id -> { chip, f, visible, timer }
  let cardObserver = null;
  let faultsAbortBound = false;

  function ensureFaultsSessionCleanup() {
    if (faultsAbortBound || !S.session?.signal) return;
    faultsAbortBound = true;
    S.session.signal.addEventListener('abort', () => {
      faultsAbortBound = false;
      for (const p of cardPolls.values()) clearInterval(p.timer);
      cardPolls.clear();
      cardFaults.clear();
      if (cardObserver) { cardObserver.disconnect(); cardObserver = null; }
    }, { once: true });
  }

  function metaUrl(id) {
    const base = attachmentUrl(id);
    return base + (base.includes('?') ? '&' : '?') + 'metadata=1';
  }

  function isOwnerBoard() {
    return S.role === 'owner' && !isGuest();
  }

  function faultLabel(kind) {
    const owner = isOwnerBoard();
    if (kind === 'offline') return owner ? 'External storage offline' : 'Temporarily unavailable';
    if (kind === 'missing') return owner ? 'Missing on the external storage' : "Can't be opened";
    if (kind === 'damaged') return owner ? 'Damaged on the external storage' : "Can't be opened";
    return 'No longer available';
  }

  function stopCardPoll(id) {
    const entry = cardPolls.get(id);
    if (!entry) return;
    clearInterval(entry.timer);
    if (cardObserver && entry.chip) cardObserver.unobserve(entry.chip);
    cardPolls.delete(id);
  }

  function ensureCardObserver() {
    if (cardObserver || typeof IntersectionObserver !== 'function') return cardObserver;
    cardObserver = new IntersectionObserver((entries) => {
      for (const ev of entries) {
        const id = Number(ev.target.dataset.attachmentId);
        const rec = cardPolls.get(id);
        if (rec) rec.visible = ev.isIntersecting;
      }
    }, { threshold: 0.05 });
    return cardObserver;
  }

  function startCardPoll(chip, f) {
    ensureFaultsSessionCleanup();
    const prev = cardPolls.get(f.id);
    if (prev) {
      if (cardObserver && prev.chip !== chip) {
        cardObserver.unobserve(prev.chip);
        cardObserver.observe(chip);
      }
      prev.chip = chip;
      prev.f = f;
      return;
    }
    const rec = { chip, f, visible: true, timer: 0 };
    const obs = ensureCardObserver();
    if (obs) obs.observe(chip);
    rec.timer = setInterval(() => {
      if (!rec.chip.isConnected) { stopCardPoll(f.id); return; }
      if (!rec.visible || doc.hidden) return;
      probeCard(rec.chip, rec.f, { silent: true });
    }, CARD_POLL_MS);
    cardPolls.set(f.id, rec);
  }

  async function probeCard(chip, f, opts) {
    if (chip.dataset.probing === '1') return false;
    chip.dataset.probing = '1';
    const retryBtn = chip.querySelector('.file-retry');
    if (retryBtn && !opts?.silent) retryBtn.disabled = true;
    try {
      const resp = await fetch(metaUrl(f.id), { credentials: 'same-origin' });
      if (!chip.isConnected) return false;
      if (resp.ok) {
        const hadFault = cardFaults.delete(f.id) || !!f.away
          || chip.classList.contains('is-away') || chip.classList.contains('is-bad') || chip.classList.contains('is-gone');
        delete f.away;
        f.available = true;
        stopCardPoll(f.id);
        if (hadFault) paintNormalCard(chip, f);
        return true;
      }
      let data = {};
      try { data = await resp.json(); } catch (_e) {}
      if (resp.status === 410) {
        f.available = false;
        delete f.away;
        cardFaults.set(f.id, 'gone');
        stopCardPoll(f.id);
        paintFaultCard(chip, f, 'gone');
      } else if (resp.status === 502) {
        const kind = data.cause === 'missing' ? 'missing' : 'damaged';
        cardFaults.set(f.id, kind);
        paintFaultCard(chip, f, kind);
      } else {
        cardFaults.set(f.id, 'offline');
        paintFaultCard(chip, f, 'offline');
      }
      return false;
    } catch (_e) {
      if (chip.isConnected) {
        cardFaults.set(f.id, 'offline');
        paintFaultCard(chip, f, 'offline');
      }
      return false;
    } finally {
      chip.dataset.probing = '';
      const rb = chip.querySelector('.file-retry');
      if (rb) rb.disabled = false;
    }
  }

  function paintFaultCard(chip, f, faultKind) {
    closePlayer(players.get(f.id));
    const kind = kindOf(f);
    chip.dataset.kind = kind;
    chip.classList.remove('is-away', 'is-bad', 'is-gone');
    if (faultKind === 'offline') chip.classList.add('is-away');
    else if (faultKind === 'missing' || faultKind === 'damaged') chip.classList.add('is-bad');
    else chip.classList.add('is-gone');
    const ico = chip.querySelector('.file-ico');
    if (ico) {
      const span = h('span', { class: 'file-ico' }, icon(kind, 20));
      ico.replaceWith(span);
    }
    const meta = chip.querySelector('.file-meta');
    if (meta) meta.replaceChildren(h('span', { class: 'file-fault-text', text: faultLabel(faultKind) }));
    const oldDl = chip.querySelector('.file-dl');
    if (faultKind === 'gone') {
      const inert = h('span', { class: 'file-dl', 'aria-disabled': 'true' },
        icon('download', 16), h('span', { class: 'file-dl-text', text: 'Download' }));
      if (oldDl) oldDl.replaceWith(inert);
      else chip.append(inert);
      stopCardPoll(f.id);
      return;
    }
    const retryBtn = h('button', {
      type: 'button', class: 'file-dl file-retry ctl-face',
      'aria-label': 'Retry ' + (f.filename || 'file'),
      onclick: () => probeCard(chip, f),
    }, 'Retry');
    if (oldDl) oldDl.replaceWith(retryBtn);
    else chip.append(retryBtn);
    startCardPoll(chip, f);
  }

  function paintNormalCard(chip, f) {
    const name = f.filename || 'File #' + f.id;
    const kind = kindOf(f);
    chip.dataset.kind = kind;
    chip.classList.remove('is-away', 'is-bad', 'is-gone');
    const ico = chip.querySelector('.file-ico');
    if (ico) {
      if (media(f)) {
        ico.replaceWith(h('button', { type: 'button', class: 'file-ico file-play ctl-face is-icon', onclick: () => togglePlayer(chip, f) }));
        paintPlay(chip, f);
      } else {
        ico.replaceWith(h('span', { class: 'file-ico' }, icon(kind, 20)));
      }
    }
    const meta = chip.querySelector('.file-meta');
    if (meta) {
      meta.replaceChildren(
        h('span', { class: 'file-size', text: fmtBytes(f.size_bytes) }),
        ...(!/^vid|^aud|pdf/.test(f.mime_type) && typeof fileHash === 'function' ? fileHash(f, name) : []),
      );
    }
    const oldDl = chip.querySelector('.file-dl');
    const link = f.mime_type === 'application/pdf'
      ? action('newTab', 'Open', { href: attachmentUrl(f.id), target: '_blank', rel: 'noopener noreferrer',
          'aria-label': 'Open ' + name + ', ' + fmtBytes(f.size_bytes) })
      : action('download', 'Download', { href: attachmentUrl(f.id), download: name,
          'aria-label': 'Download ' + name + ', ' + fmtBytes(f.size_bytes) });
    bindLinkGuard(link, chip, f);
    if (oldDl) oldDl.replaceWith(link);
    else chip.append(link);
  }

  function bindLinkGuard(link, chip, f) {
    if (!link || !isLarge(f)) return;
    link.addEventListener('click', async (ev) => {
      if (ev.metaKey || ev.ctrlKey || ev.shiftKey || ev.altKey || ev.button !== 0) return;
      ev.preventDefault();
      const ok = await probeCard(chip, f, { silent: true });
      if (!ok) return;
      if (f.mime_type === 'application/pdf') {
        root.open(attachmentUrl(f.id), '_blank', 'noopener,noreferrer');
      } else {
        const a = h('a', { href: attachmentUrl(f.id), download: f.filename || 'file' });
        doc.body.append(a);
        a.click();
        a.remove();
      }
    });
  }

  // --- cards in messages --------------------------------------------------------------------------------------------

  // The plain card is already there, with its name, its size and Download. The height of its row never changes here.
  function card(chip, f, ext) {
    const name = f.filename || 'File #' + f.id, kind = kindOf(f), ico = chip.querySelector('.file-ico');
    chip.dataset.kind = kind;
    ico.replaceChildren(icon(kind, 20));
    if (f.available === false) {
      if (!ext) closePlayer(players.get(f.id));
      return;
    }
    const meta = chip.querySelector('.file-meta');
    if (ext) {                                         // a joined chat: this board has no way to fetch or play it
      meta.append(h('span', { class: 'file-where', text: 'Open it on the joined server' }));
      if (/^https?:/.test(ext.serverUrl)) {
        chip.append(action('newTab', 'Open', { href: ext.serverUrl, target: '_blank', rel: 'noopener noreferrer',
          'aria-label': 'Open the joined server to get ' + name }));
      }
      return;
    }
    const fault = cardFaults.get(f.id) || (f.away ? 'offline' : null);
    if (fault) {
      paintFaultCard(chip, f, fault);
      return;
    }
    if (f.mime_type === 'application/pdf') {
      chip.querySelector('.file-dl').replaceWith(action('newTab', 'Open', { href: attachmentUrl(f.id), target: '_blank',
        rel: 'noopener noreferrer', 'aria-label': 'Open ' + name + ', ' + fmtBytes(f.size_bytes) }));
    }
    bindLinkGuard(chip.querySelector('.file-dl'), chip, f);
    if (media(f)) {
      ico.replaceWith(h('button', { type: 'button', class: 'file-ico file-play ctl-face is-icon', onclick: () => togglePlayer(chip, f) }));
      const p = players.get(f.id);
      if (p) attachPlayer(p, chip);
      paintPlay(chip, f);
    }
  }

  function action(glyph, text, attrs) {
    return h('a', { class: 'file-dl ctl-face', ...attrs }, icon(glyph, 16), h('span', { class: 'file-dl-text', text }));
  }

  // --- the player ---------------------------------------------------------------------------------------------------
  // A paused video keeps its connection to the server open, and a browser may only open six. So one player at a time is
  // loaded: another one, or a while after a pause, unloads it. It keeps its place, and a video its last picture.

  const players = new Map();                           // attachment id: the player open in its card
  const places = new Map();                            // attachment id: where a closed player stopped, in seconds
  let loaded = null;

  function paintPlay(chip, f) {
    const b = chip.querySelector('.file-play'), on = players.has(f.id);
    if (!b) return;
    b.replaceChildren(icon(on ? 'close' : 'play', on ? 18 : 20));
    b.setAttribute('aria-label', on ? 'Close the player' : 'Play ' + f.filename);
    b.setAttribute('data-tip', on ? 'Close the player' : 'Play');
  }

  function togglePlayer(chip, f) {
    const open = players.get(f.id);
    if (open) { closePlayer(open); return; }
    openPlayer(chip, f);
  }

  function openPlayer(chip, f) {
    for (const p of [...players.values()]) if (!p.el.isConnected) closePlayer(p);
    const kind = media(f);
    const el = h(kind, { controls: true, playsinline: true, preload: 'metadata', 'aria-label': f.filename });
    const p = { f, el, box: h('div', { class: 'file-stage is-' + kind }, el), at: places.get(f.id) || 0, resting: false, timer: 0 };
    players.set(f.id, p);
    if (players.size === 1) S.session.signal.addEventListener('abort', forgetPlayers, { once: true });
    el.addEventListener('loadedmetadata', () => { if (p.at && p.at < el.duration - 1) el.currentTime = p.at; });
    el.addEventListener('play', () => {
      clearTimeout(p.timer);
      if (loaded !== p) rest(loaded);
      loaded = p;
      wake(p);
    });
    el.addEventListener('seeked', () => restLater(p));
    el.addEventListener('pause', () => restLater(p));
    el.addEventListener('error', () => { if (el.getAttribute('src')) playerFailed(p); });
    // Space and the arrows belong to the player here, not to the list of messages.
    el.addEventListener('keydown', (ev) => {
      if (ev.key !== 'Escape') { ev.stopPropagation(); return; }
      if (doc.fullscreenElement) return;
      ev.preventDefault(); ev.stopPropagation();
      p.box.parentElement?.querySelector('.file-play')?.focus();
    });
    for (const type of ['fullscreenchange', 'leavepictureinpicture', 'webkitendfullscreen']) {
      el.addEventListener(type, () => { if (!outOfRow(el)) renderMessages({ keep: true }); });     // see busy()
    }
    el.src = attachmentUrl(f.id);
    attachPlayer(p, chip);
    paintPlay(chip, f);
    el.focus({ preventScroll: true });
    p.box.scrollIntoView({ block: 'nearest' });
    el.play().catch(() => restLater(p));               // not allowed to start by itself: its own button does
  }

  // An unloaded player shows its last picture, the time it stopped at, and Play. Its own controls would only show a wait.
  function wake(p) {
    if (!p.resting) return;
    const focused = doc.activeElement === p.more;
    p.resting = false;
    p.el.controls = true;
    p.more.remove();
    if (focused) p.el.focus({ preventScroll: true });
  }

  function clock(sec) {
    const two = (n) => String(Math.floor(n) % 60).padStart(2, '0');
    return (sec >= 3600 ? Math.floor(sec / 3600) + ':' + two(sec / 60) : Math.floor(sec / 60)) + ':' + two(sec);
  }

  // A row is drawn again whenever anything in it changes. Its player moves over in one step, so it plays on.
  function attachPlayer(p, chip) {
    const focused = doc.activeElement === p.el;
    chip.classList.add('has-stage');
    chip.prepend(p.box);
    if (focused) queueMicrotask(() => { if (p.el.isConnected) p.el.focus({ preventScroll: true }); });
  }

  function restLater(p) {
    clearTimeout(p.timer);
    if (!p.el.paused || p.resting) return;
    p.timer = setTimeout(() => (outOfRow(p.el) ? restLater(p) : rest(p)), p.el.isConnected ? REST_MS : 0);
  }

  function placeOf(p) {
    return p.resting || !(p.el.readyState || p.el.currentTime) ? p.at : p.el.ended ? 0 : p.el.currentTime;
  }

  function rest(p) {
    if (!p || p.resting || !players.has(p.f.id)) return;
    clearTimeout(p.timer);
    if (loaded === p) loaded = null;
    if (!p.el.isConnected) { closePlayer(p); return; }
    const focused = doc.activeElement === p.el;
    p.at = placeOf(p);
    keepPicture(p);
    p.resting = true;
    p.el.pause();
    p.el.controls = false;
    p.more = h('button', { type: 'button', class: 'file-more ctl-face', 'aria-label': 'Play ' + p.f.filename + ' from ' + clock(p.at),
      onclick: () => p.el.play().catch(() => {}) }, icon('play', 16), h('span', { text: clock(p.at) }));
    p.box.append(p.more);
    if (focused) p.more.focus({ preventScroll: true });
    p.el.preload = 'none';
    p.el.src = attachmentUrl(p.f.id);                  // drops the connection. load() would fetch it all again, whatever preload says
  }

  function keepPicture(p) {
    const el = p.el;
    if (!el.videoWidth || el.readyState < 2) return;
    p.still ||= h('canvas');
    p.still.width = Math.min(960, el.videoWidth);
    p.still.height = Math.round(p.still.width * el.videoHeight / el.videoWidth);
    p.still.getContext('2d').drawImage(el, 0, 0, p.still.width, p.still.height);
    p.box.prepend(p.still);                            // behind the video, which is see-through until it has a picture
  }

  function closePlayer(p) {
    if (!p || players.get(p.f.id) !== p) return;
    clearTimeout(p.timer);
    players.delete(p.f.id);
    if (loaded === p) loaded = null;
    const at = placeOf(p);
    if (at) places.set(p.f.id, at); else places.delete(p.f.id);
    p.el.pause();
    p.el.removeAttribute('src');
    p.el.load();
    const chip = p.box.parentElement;
    p.box.remove();
    chip?.classList.remove('has-stage');
    if (chip) paintPlay(chip, p.f);
  }

  function forgetPlayers() {
    for (const p of [...players.values()]) closePlayer(p);
    places.clear();
  }

  async function playerFailed(p) {
    let status = 0, data = {};
    try {
      const resp = await fetch(metaUrl(p.f.id), { credentials: 'same-origin' });
      status = resp.status;
      if (!resp.ok) { try { data = await resp.json(); } catch (_e) {} }
    } catch (_e) { /* offline */ }
    if (players.get(p.f.id) !== p) return;
    const chip = p.box.parentElement;
    if (chip && (status === 503 || status === 502 || (status === 410 && (data.cause === 'lost' || data.error === 'attachment_removed')))) {
      const fk = status === 410 ? 'gone' : status === 502 ? (data.cause === 'missing' ? 'missing' : 'damaged') : 'offline';
      if (fk === 'gone') p.f.available = false;
      cardFaults.set(p.f.id, fk);
      paintFaultCard(chip, p.f, fk);
      return;
    }
    const there = status === 200;
    const again = h('button', { type: 'button', class: 'ghost ctl-face', onclick: () => {
      closePlayer(p);
      openPlayer(chip, p.f);
    } }, 'Try again');
    p.box.replaceChildren(p.el, h('div', { class: 'file-note', role: 'status' },
      h('span', { text: there ? "This browser can't play this file. Download it instead." : "Couldn't load this file." }), there ? null : again));
    p.el.hidden = true;
  }

  const outOfRow = (el) => doc.fullscreenElement === el || doc.pictureInPictureElement === el || !!el.webkitDisplayingFullscreen;

  // While a video fills the screen or floats above the page, drawing its row again would end that. The row waits.
  function busy(row) {
    return [...players.values()].some((p) => outOfRow(p.el) && row.contains(p.el));
  }

  // --- the message menu ---------------------------------------------------------------------------------------------

  // Opened on a card, it is about that file. Opened anywhere else in the message, about all of them.
  function menu(box, m, target) {
    const chip = target?.closest?.('.file-chip');
    const files = (m.attachments || []).filter((f) => isLarge(f) && f.available !== false && (!chip || Number(chip.dataset.attachmentId) === f.id));
    const named = files.length > 1;
    for (const f of files) {
      if (f.mime_type === 'application/pdf') {
        box.append(h('a', { class: 'ctx-item', role: 'menuitem', 'data-act': 'file-download', href: attachmentUrl(f.id), download: f.filename,
          onclick: () => closeMsgMenu(false) }, ctxIcon('download'), h('span', { class: 'ctx-label', text: named ? 'Download ' + f.filename : 'Download file' })));
      }
      if (isGuest() || m.local) continue;
      box.append(h('button', { type: 'button', role: 'menuitem', class: 'ctx-item is-danger', 'data-act': 'file-remove',
        onclick: () => { closeMsgMenu(true); removeSent(f); } },
      ctxIcon('trash'), h('span', { class: 'ctx-label', text: named ? 'Remove ' + f.filename : 'Remove file' })));
    }
  }

  async function removeSent(f) {
    if (!await confirmDialog('remove-file', { id: f.id, display_name: f.filename })) return;
    try {
      const { attachment } = await api('DELETE', '/api/v1/attachments/' + f.id);
      for (const m of S.msgs) {
        if (m.attachments?.some((a) => a.id === f.id)) m.attachments = m.attachments.map((a) => (a.id === f.id ? attachment || a : a));
      }
      renderMessages({ keep: true });
    } catch (e) {
      if (e.name !== 'AbortError') alertDialog('remove-file', e, f.filename);
    }
  }

  // --- staged files -------------------------------------------------------------------------------------------------

  // Files somebody attached while this file was still loading come in here too: they are staged, but `raw`.
  function adopt(items) {
    const fresh = items.filter((item) => item.raw);
    for (const item of fresh) { item.raw = false; if (!item.removed) sort(item); }        // all first: starting one draws them all
    for (const item of fresh) {
      if (item.removed) continue;
      if (!item.error) { startUpload(item); continue; }
      untrackUpload(item);
      const here = draftKey() === item.draftKey;
      if (item.fileKind && here) continue;             // the error is on its chip
      item.removed = true;
      if (S.staged.includes(item)) S.staged.splice(S.staged.indexOf(item), 1);
      const text = item.fileKind ? item.name + ': ' + item.error : item.error;
      if (here) setComposeError(text); else toast(text, 'bad');
    }
  }

  function take(items) {
    adopt(items);
    renderImages();
  }

  // Which way a file goes up, or why it can't.
  function sort(item) {
    const { file } = item, ext = extOf(file.name), most = largeLimit();
    const limit = B.attachmentLimit(S.board.settings || {});
    const shown = IMAGE_TYPES.includes(file.type) || (!plainExt(ext) && /^(png|jpe?g|webp|gif)$/.test(ext));
    const picture = shown || (!plainExt(ext) && /^image\//.test(file.type));
    // A picture no browser shows, or one over the limit for pictures, goes along as a file to download.
    item.large = !!most && !(picture ? shown && file.size <= limit : plainExt(ext));
    item.fileKind = item.large || !picture;
    item.ext = ext;
    item.path = '/api/v1/attachments' + (isGuest() ? '?conversation_id=' + item.conv : '');
    if (!item.fileKind) {
      if (!file.size) item.error = file.name + ' is empty.';
      else if (file.size > limit) item.error = file.name + ' exceeds the ' + B.mbLabel(limit) + ' attachment limit.';
    } else if (item.large) {
      if (!file.size) item.error = 'This file is empty';
      else if (file.size > most) item.error = tooLarge(item);
    } else if (!plainExt(ext)) item.error = 'Only .bundle, .patch and .txt files';
    else if (file.size > fileLimit()) item.error = tooLarge(item);
    return item;
  }

  function tooLarge(item) {
    if (item.large) return 'Larger than the ' + fmtBytes(largeLimit()) + ' limit';
    return largeLimit() ? 'Over ' + B.mbLabel(fileLimit()) + ': put it in a .zip' : 'Larger than the ' + B.mbLabel(fileLimit()) + ' limit';
  }

  function hint() {
    if (!S.conv || S.conv.read_only || isGuest() || S.conv.kind === 'human_dm' || S.conv.kind === 'agent_guest') return '';
    let images = false, files = false, large = false;
    for (const item of S.staged) {
      if (item.error) continue;
      if (item.large || isLarge(item.image)) large = true;
      else if (item.fileKind || isFileAttachment(item.image)) files = true;
      else images = true;
    }
    if (!images && !files && !large) return '';
    let targets = [];
    if (inGroup()) {
      const g = groupInfo();
      const replyHandle = S.replyTo && !S.replyTo.pending && S.replyTo.sender && S.replyTo.sender.kind === 'agent'
        ? S.replyTo.sender.handle : null;
      const r = B.groupRoute($('compose-body').value, g.members, g.leaderId, replyHandle, groupHumans(S.conv));
      if (r.kind !== 'human_mentions') targets = r.targets.map((t) => agentById(t.id)).filter(Boolean);
    } else {
      const a = recipientAgent();
      if (a) targets = [a];
    }
    const names = [];
    let noImages = false, noFiles = false, noLarge = false;
    for (const a of targets) {
      const p = a.presence, c = p && (p.online || p.connector === 'mcp') && p.capabilities;
      if (!c) continue;
      // Every connector says whether it opens images and small text files. Only a newer one can open the rest.
      const ni = images && c.images === false, nf = (files || large) && c.files === false, nl = large && c.large_files !== true;
      if (!ni && !nf && !nl) continue;
      names.push(a.display_name || a.handle);
      noImages ||= ni; noFiles ||= nf; noLarge ||= nl;
    }
    if (!names.length) return '';
    const what = [noImages && 'images', noFiles ? 'files' : noLarge && (files ? 'some of these files' : 'files of this type')].filter(Boolean);
    const rest = names.length - 2;
    const who = names.length === 1 ? names[0] : names.length === 2 ? names[0] + ' and ' + names[1]
      : names[0] + ', ' + names[1] + ' and ' + rest + (rest === 1 ? ' other' : ' others');
    return who + " can't open " + what.join(' or ') + ' and will only see the file name and size.';
  }

  function controls(box) {
    return Array.from(box.querySelectorAll('button:enabled, [role="button"]:not(button)'))
      .filter((control) => control.getClientRects().length);
  }

  $('compose-attachments').addEventListener('keydown', (ev) => {
    if (ev.isComposing || ev.altKey || ev.ctrlKey || ev.metaKey || ev.shiftKey) return;
    if (ev.key === 'ArrowUp') { enterThread(ev); return; }
    if (ev.key === 'ArrowDown' || ev.key === 'Escape') {
      ev.preventDefault(); ev.stopPropagation(); focusComposer(); return;
    }
    if (ev.key !== 'ArrowLeft' && ev.key !== 'ArrowRight') return;
    const all = controls(ev.currentTarget), index = all.indexOf(ev.target);
    if (index < 0) return;
    ev.preventDefault();
    all[index + (ev.key === 'ArrowLeft' ? -1 : 1)]?.focus();
  });

  // When a control disappears, prefer another action on the same chip, then a neighbour.
  function restoreFocus(strip, oldChip, oldControl, oldIndex) {
    const chips = Array.from(strip.children);
    const sameChip = chips.find((node) => node.dataset.upload === oldChip.dataset.upload);
    if (sameChip) {
      const all = controls(sameChip);
      const target = all.find((node) => node.className === oldControl.className) || all.at(-1);
      if (target) { target.focus(); return; }
    }
    const next = chips.slice(oldIndex).flatMap(controls)[0];
    const target = next || chips.slice(0, oldIndex).flatMap(controls).at(-1);
    if (target) target.focus(); else focusComposer();
  }

  function fileChipFor(item, existing) {
    const f = item.image || { filename: item.name }, name = f.filename, error = item.error;
    const busyNow = !item.image && !error, meta = h('div', { class: 'file-meta' });
    const chip = existing || h('div', { 'data-upload': item.token }, h('span', { class: 'file-ico' }), h('div', { class: 'file-main' }),
      h('button', { type: 'button', class: 'file-remove ctl-face is-icon', onclick: () => remove(item) }, icon('close', 16)));
    chip.className = 'file-chip' + (error ? ' is-error' : '');
    chip.dataset.kind = kindOf(f);
    if (f.id != null) chip.dataset.attachmentId = f.id;
    chip.firstElementChild.replaceChildren(icon(chip.dataset.kind, 20));
    chip.querySelector('.file-main').replaceChildren(fileName(name), meta);
    if (error) {
      meta.append(h('span', { text: error }));
      if (item.retry) meta.append(h('button', { type: 'button', class: 'ghost ctl-face', text: 'Retry', onclick: () => startUpload(item) }));
    } else if (busyNow) {
      const bar = h('span', { class: 'file-progress', role: 'progressbar', 'aria-valuemin': 0, 'aria-valuemax': 100 }, h('span'));
      meta.append(h('span'), bar);
      paintProgress(bar, item);
    } else {
      meta.append(h('span', { class: 'file-size', text: fmtBytes(f.size_bytes) }), ...(isLarge(f) ? [] : fileHash(f, name)));
    }
    chip.lastElementChild.setAttribute('aria-label', (busyNow ? 'Cancel uploading ' : 'Remove ') + name);
    return chip;
  }

  function paintProgress(bar, item) {
    const checking = item.progress === 100;
    bar.previousSibling.textContent = item.waits || (checking ? 'Checking…' : 'Uploading ' + item.progress + '%');
    bar.classList.toggle('is-checking', checking);
    bar.setAttribute('aria-label', (checking ? 'Checking ' : 'Uploading ') + item.name);
    if (checking) {
      bar.removeAttribute('aria-valuenow');
      bar.firstChild.style.removeProperty('width');
    } else {
      bar.setAttribute('aria-valuenow', item.progress);
      bar.firstChild.style.width = item.progress + '%';
    }
  }

  function progress(item, percent, waits) {
    if (item.removed) return;
    item.progress = percent;
    item.waits = waits || '';
    const bar = $('compose-attachments').querySelector('[data-upload="' + item.token + '"] .file-progress');
    if (bar) paintProgress(bar, item);
  }

  function imageChipFor(item, existing) {
    const chip = existing || h('div', { class: 'staged-image', 'data-upload': item.token },
      h('button', { type: 'button', class: 'remove', onclick: () => remove(item) }, '×'));
    let tile;
    if (item.image && item.broken) {
      tile = h('button', { type: 'button', class: 'staged-uploading staged-retry', 'data-tip': `${item.name} could not be loaded`,
        onclick: () => { item.broken = false; renderImages(); } }, 'Could not load. Retry');
    } else {
      if (item.image) {
        tile = thumb(item.image, { onError: item.restored ? (img) => check(item, img) : null });
        tile.dataset.attachmentId = String(item.image.id);
        tile.dataset.tip = 'Click to zoom \u00b7 Right-click for actions \u00b7 Middle-click to insert';
        B.bindMiddleClick(tile, () => insertAttachmentRef(item));
      } else {
        tile = h('span', { class: 'staged-uploading', tabindex: '0', 'data-tip': 'Uploading… \u00b7 Right-click for actions', text: 'Uploading…' });
      }
      const openMenu = (ev) => openAttachMenu(ev, { image: item.image || null, name: item.name, stagedItem: item, anchorEl: tile });
      tile.addEventListener('contextmenu', openMenu);
      tile.addEventListener('keydown', (ev) => {
        if (ev.key === 'ContextMenu' || (ev.shiftKey && ev.key === 'F10')) openMenu(ev);
      });
    }
    if (existing) chip.firstElementChild.replaceWith(tile); else chip.prepend(tile);
    if (item.image) chip.dataset.attachmentId = item.image.id;
    chip.lastElementChild.setAttribute('aria-label', (item.image ? 'Remove ' : 'Cancel uploading ') + item.name);
    return chip;
  }

  // Keep live controls attached while a different upload changes. Both the image viewer and native Space activation
  // refer to the original DOM node.
  const views = new WeakMap();
  function chipFor(item) {
    let view = views.get(item);
    if (view && !view.chip.isConnected) view = null;   // rebuild from current progress when a draft is reopened
    const state = [item.image, item.error, item.broken, item.retry, item.restored];
    if (!view || state.some((v, i) => v !== view.state[i])) {
      const make = item.fileKind || isFileAttachment(item.image) ? fileChipFor : imageChipFor;
      view = { chip: make(item, view?.chip), state };
      views.set(item, view);
    }
    view.chip.lastElementChild.disabled = S.sending;
    return view.chip;
  }

  function draw() {
    adopt(S.staged.filter((item) => item.raw));
    for (const item of S.staged) if (item.checking === 'wait') { item.checking = false; check(item); }
    const note = $('compose-image-note'), text = hint();
    note.hidden = !text;
    note.textContent = text;
    const strip = $('compose-attachments'), oldControl = doc.activeElement;
    const oldChip = strip.contains(oldControl) && oldControl.closest('[data-upload]');
    const oldIndex = oldChip ? Array.from(strip.children).indexOf(oldChip) : -1;
    const chips = S.staged.map(chipFor);
    for (const child of Array.from(strip.children)) if (!chips.includes(child)) child.remove();
    chips.forEach((chip, i) => {
      const here = strip.children.item(i);
      if (chip !== here) strip.insertBefore(chip, here);
    });
    if (oldChip && (!oldControl.isConnected || oldControl.disabled)) restoreFocus(strip, oldChip, oldControl, oldIndex);
  }

  function remove(item) {
    item.removed = true;
    item.upload?.abort();
    const index = S.staged.indexOf(item);
    if (index >= 0) S.staged.splice(index, 1);
    if (S.composeErrorKind === 'missing' || (S.composeErrorKind === 'limit' && S.staged.length < maxAttachments())) setComposeError('');
    saveDraft();
    renderImages();
    // Give the room back now rather than when the server clears what nobody sent. Only the server knows whether this
    // draft is out of date and its file was sent after all, from another tab or before the answer got lost.
    const id = item.image?.id;
    if (item.part) api('DELETE', UPLOADS + '/' + item.part.id).catch(() => {});
    else if (id != null && isLarge(item.image) && !S.optimistic.some((x) => x.attachment_ids.includes(id))) {
      api('DELETE', '/api/v1/attachments/' + id + '?unsent=1').catch(() => {});
    }
  }

  // --- drafts -------------------------------------------------------------------------------------------------------

  // An upload that finishes after the owner switched chats still lands in the draft it started in.
  function addToStoredDraft(key, item) {
    if (!store || !key || item.removed) return;
    const d = store.drafts.load(key) || { text: '', replyToId: null, mode: 'queue', attachments: [] };
    if (!d.attachments.some((a) => a.id === item.image.id)) d.attachments.push(attachmentMeta(item.image, item.name));
    store.drafts.save(key, d);
  }

  function removeFromStoredDraft(key, id) {
    const d = store && key ? store.drafts.load(key) : null;
    if (!d) return;
    d.attachments = d.attachments.filter((a) => a.id !== id);
    store.drafts.save(key, d);
  }

  async function check(item, img) {
    if ((img && !img.isConnected) || item.checking || item.removed) return;
    item.checking = true;
    const missing = await missingAttachment(item.image.id);
    item.checking = false;
    if (item.removed || !S.staged.includes(item)) return;
    if (missing && !S.optimistic.some((x) => x.attachment_ids.includes(item.image.id))) {
      item.removed = true;
      S.staged.splice(S.staged.indexOf(item), 1);
      removeFromStoredDraft(item.draftKey, item.image.id);
      setComposeError(item.name + ' is no longer on the server and was removed from the draft.');
    } else if (img) {
      item.broken = true;
    }
    renderImages();
  }

  // --- uploads ------------------------------------------------------------------------------------------------------

  // One request with a file, or with part of one. fetch() can't report how far a request body has got.
  function send(method, path, headers, body, signal, limits, onProgress) {
    return new Promise((resolve, reject) => {
      signal.throwIfAborted();
      const xhr = new XMLHttpRequest();
      let timer = 0;
      const abort = () => xhr.abort();
      const moving = () => { clearTimeout(timer); if (limits.stallMs) timer = setTimeout(abort, limits.stallMs); };
      xhr.open(method, path);
      xhr.responseType = 'json';
      xhr.timeout = limits.totalMs || 0;
      for (const [k, v] of Object.entries(headers)) xhr.setRequestHeader(k, v);
      xhr.upload.onprogress = (e) => { moving(); if (e.lengthComputable && e.total && !signal.aborted) onProgress(e.loaded, e.total); };
      xhr.upload.onload = () => { moving(); if (!signal.aborted) onProgress(1, 1); };
      xhr.onload = () => (xhr.status >= 200 && xhr.status < 300 && xhr.response ? resolve(xhr.response)
        : reject(Object.assign(new Error('Upload failed'), { status: xhr.status, data: xhr.response })));
      xhr.onerror = xhr.ontimeout = xhr.onabort = () => reject(new Error('Upload failed'));
      signal.addEventListener('abort', abort, { once: true });
      xhr.onloadend = () => { clearTimeout(timer); signal.removeEventListener('abort', abort); };
      moving();
      try {
        xhr.send(body);
      } catch (e) {
        clearTimeout(timer);
        signal.removeEventListener('abort', abort);
        reject(e);
      }
    });
  }

  function uploadFile(item, signal) {
    return send('POST', item.path, { 'X-Filename': encodeURIComponent(item.name), 'Content-Type': FILE_MIMES[item.ext] }, item.file, signal,
      { totalMs: 90000 }, (done, total) => progress(item, Math.floor(100 * done / total)));
  }

  const pause = (ms, signal) => new Promise((resolve) => {
    const timer = setTimeout(resolve, ms);
    signal.addEventListener('abort', () => { clearTimeout(timer); resolve(); }, { once: true });
  });

  // One large file at a time, in the order they were attached: two at once would only take longer each.
  let turn = Promise.resolve();
  async function uploadLarge(item, signal) {
    const before = turn;
    let done;
    turn = new Promise((resolve) => { done = resolve; });
    try {
      progress(item, item.progress, 'Waiting…');
      await before;
      signal.throwIfAborted();
      try { await item.file.slice(0, 1).arrayBuffer(); }                                    // a folder, or a file that is gone
      catch (_e) { throw Object.assign(new Error('unreadable'), { unreadable: true }); }
      progress(item, item.progress);
      return await uploadParts(item, signal);
    } finally {
      done();
    }
  }

  async function uploadParts(item, signal) {
    const size = item.file.size;
    const percent = (n) => Math.min(99, Math.floor(100 * n / size));
    let at = null, most = 0, tries = 0;                // at: how much the server has, or null to ask it
    for (;;) {
      try {
        let r = null;
        if (!item.part) r = await api('POST', UPLOADS, { filename: item.name, size_bytes: size, conversation_id: item.conv }, {}, { signal });
        else if (at === null) r = await api('GET', UPLOADS + '/' + item.part.id, undefined, {}, { signal });
        else {
          const from = at, end = Math.min(size, from + item.part.part_bytes);
          r = await send('PUT', UPLOADS + '/' + item.part.id + '?offset=' + from, { 'Content-Type': 'application/octet-stream' },
            item.file.slice(from, end), signal, { stallMs: STALL_MS },
            (done, total) => progress(item, end === size && done === total ? 100 : percent(from + (end - from) * done / total)));
        }
        if (r.attachment) { item.part = null; return r; }
        item.part = r.upload;
        at = r.upload.received_bytes;
        if (at > most) { most = at; tries = 0; }       // only bytes that arrived count as getting on
        progress(item, percent(at));
      } catch (e) {
        signal.throwIfAborted();
        tries += 1;
        at = e.status === 409 && Number.isInteger(e.data?.received_bytes) ? e.data.received_bytes : null;
        const expired = e.status === 404 && !!item.part;
        const passing = !e.status || [408, 429, 500, 502, 503, 504].includes(e.status);
        if (expired) { item.part = null; most = 0; }   // it was left alone for too long: start over
        if (tries >= TRIES || !(expired || passing || at !== null)) {
          item.progress = percent(most);               // what the server has, not what was on its way
          throw e;
        }
        if (expired || at !== null) continue;
        progress(item, Math.min(99, item.progress), 'Reconnecting…');
        await pause(Math.min(15000, 500 * 2 ** tries), signal);
        signal.throwIfAborted();
      }
    }
  }

  async function uploadStaged(item, signal) {
    const until = signal ? anySignal([S.session.signal, signal]) : S.session.signal;
    const result = item.large ? await uploadLarge(item, until) : item.fileKind ? await uploadFile(item, until)
      : await api('POST', item.path, item.file, { 'X-Filename': encodeURIComponent(item.name) }, { signal });
    if (!result.attachment?.id) throw new Error('Upload failed');
    return result.attachment;
  }

  function whyFailed(item, e) {
    if (e.unreadable) return "Can't read this file";
    if (e.status === 415) return 'Only .bundle, .patch and .txt files';
    if (e.status === 413 && !item.part) return tooLarge(item);
    if (e.status === 507) return 'Not enough space on the server';
    if (e.status === 409 && e.data?.error === 'too_many_uploads') return 'Too many unfinished uploads';
    return item.large && item.part ? 'Stopped at ' + Math.min(99, item.progress) + '%' : 'Upload failed';
  }

  async function startUpload(item) {
    const signal = S.session.signal;
    const upload = item.upload = new AbortController();
    item.progress = item.part ? Math.min(99, item.progress) : 0;      // a stopped large file goes on where it was
    item.waits = '';
    item.error = '';
    item.retry = false;
    trackUpload(item);
    renderImages();
    try {
      const image = await uploadStaged(item, upload.signal);
      if (signal.aborted || item.removed) return;
      item.image = image;
      if (S.composeErrorKind === 'limit') setComposeError('');
      if (draftKey() === item.draftKey) {
        if (!S.staged.includes(item)) S.staged.push(item);
        saveDraft();
      } else addToStoredDraft(item.draftKey, item);
    } catch (e) {
      if (signal.aborted || item.removed) return;
      if (item.fileKind) {
        item.error = whyFailed(item, e);
        item.retry = e.status !== 415 && (e.status !== 413 || !!item.part);
      } else if (S.staged.includes(item)) {
        S.staged.splice(S.staged.indexOf(item), 1);
        setComposeError(e.message);
      }
    } finally {
      item.upload = null;
      if (!signal.aborted) {
        untrackUpload(item);
        if (draftKey() === item.draftKey) renderImages();
      }
    }
  }

  // Leaving the page for good ends its uploads. The file is out of reach then, so the server may forget its part.
  root.addEventListener('pagehide', (ev) => {
    if (ev.persisted) return;
    for (const item of new Set([...S.staged, ...[...S.pendingUploads.values()].flatMap((set) => [...set])])) {
      if (item.part) fetch(UPLOADS + '/' + item.part.id, { method: 'DELETE', keepalive: true }).catch(() => {});
    }
  });

  // --- a message that could not be sent because the server no longer has its files ----------------------------------

  function recover(entry, missing) {
    const staged = S.staged;
    const active = () => S.staged === staged && S.optimistic.includes(entry) && sameChat(entry) && sameUploads(entry) && canAttach();
    const need = missing.filter((i) => !i.file);
    const names = missing.map((i) => i.name).join(', ');
    async function repair(files) {
      if (S.sending || !active()) return;
      if (files && files.length !== need.length) return toast('Choose one file for each missing upload.', 'bad');
      if (!files && (!await confirmDialog('missing-files', names) || S.sending || !active())) return;
      S.sending = true;
      renderImages();
      try {
        // Replace in place only after every upload succeeds. Sending stays explicit.
        const replacements = files ? missing.map((old) => sort(stagedItem(old.file || files[need.indexOf(old)]))) : [];
        const invalid = replacements.find((item) => item.error);
        if (invalid) return toast(invalid.error, 'bad');
        await Promise.all(replacements.map(async (item) => { item.image = await uploadStaged(item); }));
        if (!active()) return;
        S.staged = staged.flatMap((item) => {
          const index = missing.indexOf(item);
          return index < 0 ? item : replacements[index] || [];
        });
        saveDraft();
        discardSend(entry);
        focusComposer();
      } catch (e) {
        if (active()) toast(e.message, 'bad');
      } finally {
        S.sending = false;
        renderImages();
      }
    }
    function reattach() {
      if (S.sending || !active()) return;
      if (!need.length) return repair([]);
      h('input', { type: 'file', multiple: true, accept: $('compose-files').accept || null,
        onchange: (ev) => repair(ev.target.files) }).click();
    }
    setComposeError('Not sent. Missing: ' + names + ' ', { kind: 'missing' });
    $('compose-error').append(
      h('button', { type: 'button', class: 'quiet ctl-face', onclick: reattach }, 'Reattach missing files'),
      h('button', { type: 'button', class: 'quiet ctl-face', onclick: () => repair() }, 'Remove missing files'));
  }

  root.LyraFiles = {
    draw, take, remove, controls, recover, card, menu, busy,
    _setPollMs: (ms) => { CARD_POLL_MS = Math.max(50, Number(ms) || 30000); },
  };
})(window);
