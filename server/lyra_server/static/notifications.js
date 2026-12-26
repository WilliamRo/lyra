// Lyra notifications.js: notification settings menu positioning, soft Web Audio chime, and hidden-tab desktop
// notifications for messages, open questions and Needs you items. Lazy since Task #500.
(function (root) {
  'use strict';

  function positionNotifyMenu() {
    const menu = $('notify-menu');
    if (!menu || menu.hidden) return;
    const r = $('notifyToggle').getBoundingClientRect();
    menu.style.left = Math.max(8, Math.min(r.right, innerWidth - 8) - menu.offsetWidth) + 'px';
    menu.style.top = Math.max(8, Math.min(r.bottom + 5, innerHeight - menu.offsetHeight - 8)) + 'px';
  }

  function openMenu() {
    closeConvMenu(false); closeMsgMenu(false); closeUnreadMenu(false); closeAgentMenu(false); closeHostMenu(false); closeRefChoiceMenu(false); closeTaskPriorityMenu(false);
    renderNotifyToggle();
    $('notify-menu').hidden = false;
    $('notifyToggle').setAttribute('aria-expanded', 'true');
    positionNotifyMenu();
    $('desktopNotify').focus();
  }

  window.addEventListener('resize', positionNotifyMenu);

  // Two short sine tones, quiet and soft-edged.
  function chime() {
    const ctx = primeAudio();
    if (!ctx) return;
    const t0 = ctx.currentTime + 0.01;
    [[880, 0], [1318.5, 0.11]].forEach(([freq, at]) => {
      const osc = ctx.createOscillator();
      const gain = ctx.createGain();
      osc.type = 'sine';
      osc.frequency.value = freq;
      gain.gain.setValueAtTime(0.0001, t0 + at);
      gain.gain.exponentialRampToValueAtTime(0.06, t0 + at + 0.015);
      gain.gain.exponentialRampToValueAtTime(0.0001, t0 + at + 0.22);
      osc.connect(gain).connect(ctx.destination);
      osc.start(t0 + at);
      osc.stop(t0 + at + 0.25);
    });
  }

  function notify(title, body, tag, onOpen, opts) {
    if (!S.view.notify || !document.hidden || !notifySupported() || Notification.permission !== 'granted') return false;
    try {
      const n = new Notification(title, { body, tag, icon: '/static/favicon.svg', silent: true });
      const key = opts?.questionKey;
      if (key != null) {
        S.questionNotices.set(key, n);
        n.onclose = () => { if (S.questionNotices.get(key) === n) S.questionNotices.delete(key); };
      }
      n.onclick = () => { window.focus(); if (key == null) n.close(); if (onOpen) onOpen(); };
    } catch (_e) { return false; }
    if (!opts || opts.chime !== false) (typeof root.chime === 'function' ? root.chime : chime)();
    return true;
  }

  function notifyOpenQuestions(items) {
    if (!S.view || !S.view.notify || !document.hidden || !notifySupported() || Notification.permission !== 'granted') return;
    let chimed = false;
    for (const q of (items || [])) {
      if (!isGuest() && q.asker && isMuted(q.asker.id)) continue;
      if (isGuest() && (q.asker?.id === viewer().id || (!q.mentions_me &&
          B.groupMentionsOnly({ id: q.conversation_id, kind: q.conversation_kind }, S.view)))) continue;
      const msg = B.questionNotifyContent(q);
      if (notify(msg.title, msg.body, msg.tag, () => jumpToQuestion(q), { chime: !chimed, questionKey: B.questionKey(q) })) chimed = true;
    }
  }

  async function noticeMessage(c, event) {
    const last = c.last?.id === event.id ? c.last : null;
    const group = B.isGroup(c);
    let sender = event.sender_id ?? last?.sender_id;
    let mention = isGuest() ? (event.mentions_me ?? last?.mentions_me) : (event.mentions_owner ?? last?.mentions_owner);
    let preview = last?.excerpt;
    if (sender == null || (group && typeof mention !== 'boolean')) {
      try {
        const res = await api('GET', passiveRead('/api/v1/conversations/' + c.id + '/messages?' + B.aroundQuery(event.id)));
        const exact = res.messages.find(m => m.id === event.id && m.conversation_id === c.id);
        if (!exact) return null;
        sender = exact.sender?.id;
        const myHandle = isGuest() ? (viewer().handle || '').toLowerCase() : 'owner';
        mention = myHandle ? (exact.mentions || []).includes(myHandle) : false;
        preview = exact.body;
      } catch (_error) { return null; }
    }
    if (sender == null || sender === viewer().id || isMuted(sender)) return null;
    if (!group) {
      if (c.kind === 'human_dm' || (c.kind === 'agent_guest' && !B.isTeam(c))) return { id: event.id, sender, mention: false, preview: preview && B.plainExcerpt(preview) };
      if (c.kind !== 'owner_agent' || event.state !== 'delivered') return null;
    }
    return { id: event.id, sender, mention, preview: preview && B.plainExcerpt(preview) };
  }

  async function notifyBurst(c, events, epoch) {
    const floor = S.noticeWatermarks.get(c.id) || 0;
    let high = floor;
    const candidates = [];
    for (const event of events.values()) {
      if (event.id <= Math.max(floor, c.last_read_message_id || 0)) continue;
      high = Math.max(high, event.id);
      const candidate = await noticeMessage(c, event);
      if (epoch !== S.noticeEpoch) return;
      if (candidate) candidates.push(candidate);
    }
    S.noticeWatermarks.set(c.id, high);
    const current = S.convs.find(x => x.id === c.id);
    if (!current) return;
    const only = B.groupMentionsOnly(current, S.view);
    const target = candidates.filter(x => x.id > (current.last_read_message_id || 0) &&
      !isMuted(x.sender) && (!only || x.mention)).sort((a, b) => b.id - a.id)[0];
    if (!target) return;
    const sender = current.members?.find(m => m.id === target.sender) || current.guests?.find(m => m.id === target.sender);
    const text = target.preview || (target.mention ? 'You were mentioned' : 'New message');
    const body = B.isGroup(current) && sender && target.preview ? sender.display_name + ': ' + text : text;
    const open = { user: true };
    const threadId = events.get(target.id)?.thread_id;
    if (threadId != null) Object.assign(open, { around: target.id, commentThreadId: threadId, commentMessageId: target.id });
    else if (target.mention) Object.assign(open, { around: target.id, mentionId: target.id });
    notify(convTitle(current), body, 'lyra-conv-' + c.id, () => openConv(c.id, open));
  }

  async function runMessageDrain(burst, epoch) {
    if (epoch !== S.noticeEpoch) return;
    const cards = [];
    for (const events of burst.values()) {
      for (const id of events.keys()) {
        const card = S.questionMessages.get(id);
        if (card) cards.push({ events, id, card });
      }
    }
    // Usually the message-triggered /board read has already classified these. An older, in-flight
    // conversation read can reach the drain first. Give those cards a post-event snapshot as well.
    if (cards.some(({ card }) => card.after >= S.questionFetch.committed)) {
      try { await loadQuestions({ passive: true }); } catch (_e) { /* the queued question read can still notify */ }
      if (epoch !== S.noticeEpoch) return;
    }
    for (const { events, id, card } of cards) {
      if (card.visible || card.after >= S.questionFetch.committed) events.delete(id);
      S.questionMessages.delete(id);
    }
    await Promise.all(Array.from(burst, ([id, events]) => {
      const c = S.convs.find(x => x.id === id);
      if (c && (B.isGroup(c) || c.kind === 'owner_agent' || c.kind === 'human_dm' || (c.kind === 'agent_guest' && !B.isTeam(c)))) return notifyBurst(c, events, epoch);
    }));
  }

  function drainMessageNotices(burst, epoch) {
    const drain = () => runMessageDrain(burst, epoch);
    S.noticeDrain = S.noticeDrain.then(drain, drain);
    return S.noticeDrain;
  }

  function fireNeeds(pending) {
    for (const n of pending) {
      const k = `${n.agent.id}:${n.kind}`;
      notify(`${n.agent.display_name} needs you`, n.why, `lyra-needs-${k}`, () => openWith(n.agent));
    }
  }

  root.LyraNotifications = {
    openMenu,
    positionNotifyMenu,
    primeAudio,
    chime,
    notify,
    notifyOpenQuestions,
    runMessageDrain,
    drainMessageNotices,
    fireNeeds,
  };
})(window);
