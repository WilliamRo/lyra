// Task #509: lazy message action writes — question card submission/withdrawal/reopen and reaction write/probe/picker orchestration.
(function (root) {
  'use strict';

  function showWithdrawnCard(mid, index) {
    var msg = S.msgs.find(function (item) { return item.id === mid; });
    if (!msg || (msg.question_states && msg.question_states[index] === 'withdrawn')) return;
    msg.question_states = Object.assign({}, msg.question_states, { [index]: 'withdrawn' });
    S.qcards.delete(mid + ':' + index);
    renderMessages({});
  }

  function reopenQuestionCard(mid, index) {
    var key = mid + ':' + index;
    var msg = S.msgs.find(function (item) { return item.id === mid; });
    var hasReply = !!(msg && msg.question_replies && Object.prototype.hasOwnProperty.call(msg.question_replies, index));
    var wasClosed = !!msg && ((msg.question_states && msg.question_states[index]) !== 'open' || hasReply);
    var hadSubmitted = S.qcards.get(key) && S.qcards.get(key).state === 'submitted';
    if (!wasClosed && !hadSubmitted) return;
    S.qcards.delete(key);
    if (!msg) return;
    msg.question_states = Object.assign({}, msg.question_states, { [index]: 'open' });
    if (hasReply) {
      var nextReplies = Object.assign({}, msg.question_replies);
      delete nextReplies[index];
      msg.question_replies = nextReplies;
    }
    renderMessages({});
  }

  async function withdrawCard(mid, index) {
    var draft = S.qcards.get(mid + ':' + index);
    if (draft) draft.busy = 'withdraw';
    try {
      await api('POST', '/api/v1/questions/' + mid + '/' + index + '/withdraw', {});
    } catch (error) {
      if (draft) draft.busy = false;
      if (error.status === 409 && S.msgs.some(function (msg) { return msg.id === mid; })) invalidate({ conv: true });
      throw error;
    }
    showWithdrawnCard(mid, index);
    try { await loadQuestions({ passive: false }); } catch (_e) { scheduleQuestions(); }
    invalidate({ convs: true });
  }

  async function sendQuestionReply(m, spec, q, summary, action, index, fromCardFocus) {
    if (q.busy) return;
    allowDisplayedThreadRead();
    var thread = S.conv;
    var readLimit = thread && thread.mentionReadLimit;
    var historyGen = S.win.hasAfter ? S.win.gen : null;
    var group = B.isGroup(S.conv);
    var asker = m.sender && m.sender.kind === 'agent' && m.sender.handle ? m.sender.handle : null;
    var body = (group || action === 'defer') && asker ? '@' + asker + ' ' + summary : summary;
    var agent = group ? null : recipientAgent();
    var modes = (agent && agent.presence && agent.presence.modes) || ['queue'];
    if (!q.clientMsgId || q.lastBody !== body) q.clientMsgId = clientId();
    q.lastBody = body;
    var cardSel = index != null
      ? '.msg[data-msg-id="' + CSS.escape(String(m.id)) + '"] .md-q[data-q-index="' + CSS.escape(String(index)) + '"]' : null;
    var aeCard = document.activeElement && document.activeElement.closest ? document.activeElement.closest('.md-q') : null;
    var hadCardFocus = !!fromCardFocus || !!(aeCard && cardSel && aeCard.matches(cardSel));
    q.busy = action;
    q.error = '';
    var sent;
    try {
      var payload = {
        body: body,
        mode: modes.includes('queue') ? 'queue' : modes[0],
        client_msg_id: q.clientMsgId,
        client_sent_at: now(),
      };
      if (action === 'answer' && index != null) payload.question_card_index = index;
      sent = await api('POST', '/api/v1/messages/' + m.id + '/reply', payload);
    } catch (e) {
      q.busy = false;
      q.error = 'Not sent: ' + (e.status ? e.message : 'network error') + '. ' + (action === 'defer' ? 'Your note is kept.' : 'Your answers are kept.');
      renderMessages({});
      if (hadCardFocus && cardSel && (!document.activeElement || document.activeElement === document.body)) {
        var btn = document.querySelector(cardSel + ' [data-focus="' + (action === 'defer' ? 'defer:submit' : 'submit') + '"]');
        if (btn && !btn.disabled) btn.focus({ preventScroll: true });
      }
      throw e;
    }
    q.replyId = sent && sent.message && sent.message.id != null ? sent.message.id : null;
    q.clientMsgId = null;
    try {
      if (action === 'answer') {
        q.state = 'submitted';
        q.shown = {};
        spec.questions.forEach(function (x) { q.shown[x.id] = MOD.md.answerText(x, q.answers[x.id]); });
      }
      try { await loadQuestions({ passive: false }); } catch (_e) { scheduleQuestions(); }
      try { if (await loadConvs()) renderConvList(); } catch (_e) { schedule({ convs: true }); }
      if (historyGen == null) await refreshAfterSend(thread, readLimit);
      else if (S.conv === thread && S.win.gen === historyGen) await reloadConv();
    } finally {
      q.busy = false;
      if (action === 'defer' && S.conv === thread && S.questionKeys && S.questionKeys.has(B.questionKey({ message_id: m.id, card_index: index }))) {
        q.error = 'Note sent. The card is still open; check that its title identifies only one card.';
        renderMessages({});
      }
    }
  }

  function openPicker(m, anchor, at) {
    if (!S.conv) return;
    var cid = S.conv.id;
    var row = function () { return document.querySelector('#messages .msg[data-msg-id="' + CSS.escape(String(m.id)) + '"]'); };
    MOD.rx.openPicker({
      anchor: anchor,
      at: at,
      row: row,
      user: viewer().id,
      composer: $('composer'),
      live: function () { return !!(S.conv && S.conv.id === cid); },
      mine: function (e) { return B.hasReacted(shownReactions(currentMsg(m.id) || m), viewer().id, e); },
      onPick: function (e) { return toggleReaction(m, e); },
      back: function () { var r = row(); return (anchor && r && r.querySelector('.rx-add')) || r; },
    });
  }

  function paintReactions(mid) {
    var m = currentMsg(mid);
    var node = m && MOD.rx && document.querySelector('#messages .msg[data-msg-id="' + CSS.escape(String(mid)) + '"]');
    if (!node) return;
    var box = $('messages');
    var stick = B.atBottom(box, 4);
    MOD.rx.paint(node.querySelector(':scope > .bubble'), reactionRow(m));
    if (stick) box.scrollTop = box.scrollHeight;
  }

  function commitReactions(convId, mid, reactions, at) {
    if (B.staleRead(S.rx.shown, mid, at)) return false;
    B.pruneShown(S.rx.shown, S.rx.inflight, performance.now(), S.rx.keepMs);
    S.rx.shown.set(mid, { at: at, reactions: reactions.slice() });
    var per = S.rx.writes.get(mid);
    if (per) {
      per.forEach(function (w, emoji) { if (w.settled) per.delete(emoji); });
      if (!per.size) S.rx.writes.delete(mid);
    }
    if (S.conv && S.conv.id === convId && S.msgsConvId === convId) S.msgs = B.patchReactions(S.msgs, mid, reactions);
    paintReactions(mid);
    var entry = S.cache.get(convId);
    if (entry) entry.msgs = B.patchReactions(entry.msgs, mid, reactions);
    return true;
  }

  async function probeReactions(cid, mid) {
    var seq = (S.rx.probe.get(mid) || 0) + 1;
    S.rx.probe.set(mid, seq);
    try {
      var res = await readMessages('/api/v1/conversations/' + cid + '/messages?' + B.reactionProbeQuery(mid), false, false);
      if (S.rx.probe.get(mid) !== seq) return;
      var m = (res.r.messages || []).find(function (x) { return x && x.id === mid; });
      if (m && !commitReactions(cid, mid, m.reactions || [], res.at)) {
        var per = S.rx.writes.get(mid);
        if (per) { per.forEach(function (w, emoji) { if (w.settled) per.delete(emoji); }); if (!per.size) S.rx.writes.delete(mid); }
        paintReactions(mid);
      }
    } catch (_e) {
      if (S.rx.probe.get(mid) !== seq) return;
      var perErr = S.rx.writes.get(mid);
      if (perErr) { perErr.forEach(function (w, emoji) { if (w.settled) perErr.delete(emoji); }); if (!perErr.size) S.rx.writes.delete(mid); }
      paintReactions(mid);
    }
  }

  async function runReactionWrite(convId, mid, emoji, add) {
    var failed = null;
    try { await api(add ? 'PUT' : 'DELETE', B.reactionPath(mid, emoji)); } catch (e) { failed = e; }
    var per = S.rx.writes.get(mid);
    var w = per && per.get(emoji);
    if (!w) return;
    var next = B.rxDone(w);
    Object.assign(w, next.entry);
    if (next.send !== null) { runReactionWrite(convId, mid, emoji, next.send); return; }
    if (failed) {
      per.delete(emoji);
      if (!per.size) S.rx.writes.delete(mid);
      paintReactions(mid);
      if (failed.name !== 'AbortError') toast('Reaction not saved: ' + (failed.status ? failed.message : 'network error'), 'bad');
    } else {
      w.settled = true;
    }
    probeReactions(convId, mid);
  }

  function toggleReaction(m0, emoji) {
    if (!S.conv || !B.canReact(S.conv, m0)) return;
    var convId = S.conv.id;
    var mid = m0.id;
    var m = currentMsg(mid) || m0;
    var desired = !B.hasReacted(shownReactions(m), viewer().id, emoji);
    var per = S.rx.writes.get(mid);
    if (!per) { per = new Map(); S.rx.writes.set(mid, per); }
    var step = B.rxWant(per.get(emoji), desired);
    per.set(emoji, Object.assign(step.entry, { settled: false }));
    paintReactions(mid);
    if (step.send !== null) runReactionWrite(convId, mid, emoji, step.send);
  }

  root.LyraMessageActions = {
    showWithdrawnCard: showWithdrawnCard,
    reopenQuestionCard: reopenQuestionCard,
    withdrawCard: withdrawCard,
    sendQuestionReply: sendQuestionReply,
    openPicker: openPicker,
    toggleReaction: toggleReaction,
    probeReactions: probeReactions,
    paintReactions: paintReactions,
  };
})(window);
