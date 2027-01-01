// Two lazy parts: the quick switcher's "#N" exact IDs and "/" Senate commands (Task #258 R3), needed when Ctrl+K opens,
// and the message box's own "/" commands (Task #460), below.
// A classic script: it reads the board through app.js's globals (S, B, convTitle, findTaskWithProject, ...).
(function (root) {
  'use strict';

  const isOwner = () => !isGuest() && S.role === 'owner' && S.me?.role !== 'guest' && viewer()?.kind === 'owner';

  let wakeupsOpenSeq = 0;
  async function openWakeupsDialog() {
    if (!isOwner()) return;
    const seq = ++wakeupsOpenSeq;
    const session = S.session;
    try {
      await MOD.lazy.load('wakeups-modal');
    } catch (err) {
      if (seq === wakeupsOpenSeq && session === S.session) toast(err?.message || 'Could not load Wakeups.', 'bad');
      return;
    }
    if (seq !== wakeupsOpenSeq || session !== S.session || !isOwner()) return;
    window.LyraWakeupsModal?.open();
  }

  const COMMANDS = [
    { cmd: 'control', alias: ['agents'], label: 'Agent control', sub: 'Wake methods and message consumers',
      to: 'control-title' },
    { cmd: 'invites', alias: ['access', 'invite'], label: 'Invites and access', sub: 'Invite codes and who can sign in',
      to: 'invite-title' },
    { cmd: 'pools', alias: ['accounts', 'quota'], label: 'Account pools', sub: 'Shared subscriptions and usage reporters',
      to: 'pools-title' },
    { cmd: 'storage', alias: ['disk', 'cleanup', 'backups'], label: 'Lyra Server Storage', sub: 'Disk use, backups and cleanup',
      to: 'storage-title' },
    { cmd: 'show', alias: [], label: 'Share this tab', ownerOnly: true,
      sub: 'Let a Senator show you pages for 30 minutes', run: () => screenEvent('manual'),
      live: { label: 'Agent control', sub: 'Let an agent control this tab, for as long as you choose' } },
    { cmd: 'access', alias: ['full-access'], label: 'Full access', ownerOnly: true,
      sub: 'Manage senators and start a session in this tab', run: () => screenEvent('access'), live: false },
    { cmd: 'access-history', alias: [], label: 'Access history', ownerOnly: true,
      sub: 'Review the last 30 days or stop access', run: () => screenEvent('history'),
      live: { label: 'Control history', sub: 'What agents did in your tabs in the last 30 days' } },
    { cmd: 'wakeups', alias: ['timers', 'alarms'], label: 'Wakeups',
      sub: 'Scheduled timers and task, release or CI wakeups', ownerOnly: true, run: openWakeupsDialog },
    { cmd: 'calendar', alias: ['schedule'], label: 'Calendar',
      sub: 'Events, free time and errands', ownerOnly: true, run: openCalendar },
  ];

  // Opens the Senate's Governance tab and jumps to one section (its heading id).
  async function runCommand(sectionId) {
    if (isGuest()) return;
    openSenateSubtab('governance');
    try { await ensureSenate(); } catch (err) { toast(err.message, 'bad'); return; }
    if (isGuest() || currentTab() !== 'senate' || !MOD.senate) return;
    renderSenate(false);
    requestAnimationFrame(() => { if (currentTab() === 'senate') MOD.senate.goToSection(sectionId); });
  }

  // "/" lists every command; more letters filter by command name, alias or label.
  function commands(q) {
    if (isGuest()) return [];
    const typed = q.slice(1).trim().toLowerCase();
    const live = !!S.board?.settings?.screen_live;  // Task #561: one grant, so there is no list of who may ask for one
    return COMMANDS.map((c) => (live && c.live ? { ...c, ...c.live } : c)).filter((c) => (!c.ownerOnly || isOwner())
      && !(live && c.live === false)
      && (!typed || [c.cmd, ...c.alias].some((n) => n.startsWith(typed))
        || c.label.toLowerCase().includes(typed)))
      .map((c) => ({ key: 'cmd:' + c.cmd, sec: 'commands', glyph: '/', kind: '/' + c.cmd, code: true, label: c.label,
        sub: c.sub, run: c.run || (() => runCommand(c.to)) }));
  }

  const plural = (n, one) => `${n} ${n === 1 ? one : one + 's'}`;
  const hint = { id: 'Exact IDs first. Enter to open, arrows to move, Esc to close',
    cmd: 'Commands open a Senate section or tool. Type to filter, Enter to open' };

  // "#N": the exact Message, Task, Conv and Project #N the viewer can see, in that order, then the messages that
  // mention #N. The message search returns Message #N itself when it matches; it is lifted into the exact rows.
  function ids(q) {
    const n = Number(q.slice(1));
    if (q.length < 2 || !Number.isSafeInteger(n) || n <= 0) return { exact: [], mentions: [] };
    const exact = [];
    const results = S.qs.msgQ === q ? (S.qs.msgs || []) : [];
    const msg = results.find((r) => r.id === n);
    if (msg) {
      exact.push({ key: 'id-msg:' + n, sec: 'exact', glyph: '#', kind: 'Message', label: `Message #${n}`,
        sub: `${senderLabel(msg.sender)} in ${quickConvLabel(msg)}: ${B.plainExcerpt(msg.excerpt || msg.snippet || '')}`,
        run: () => jumpToMessage(n, { convId: msg.conversation_id }) });
    }
    const ft = findTaskWithProject(n);
    if (ft) {
      const thread = isThread(ft.task);
      exact.push({ key: 'id-task:' + n, sec: 'exact', glyph: thread ? '∞' : 'T',
        kind: thread ? 'Thread' : 'Task',
        label: `${thread ? 'Thread' : 'Task'} #${n}: ${ft.task.title}`,
        sub: `${ft.project.name}, ${taskStatusLabel(ft.task).toLowerCase()}`,
        run: () => openRecentTask(ft.project.id, n) });
    }
    const c = knownConv(n);
    if (!c && !isGuest()) {
      // The Owner's Conv #N may be older or archived: resolveConv caches the answer, so this asks once.
      resolveConv(n).then((row) => { if (row && $('qs-dialog').open && $('qs-input').value.trim() === q) renderQuick(); });
    }
    if (c && !c.denied) {
      exact.push({ key: 'id-conv:' + n, sec: 'exact', glyph: 'C', kind: 'Chat', label: `Conv #${n}: ${convTitle(c)}`,
        sub: `${convKindText(c)}, ${convMembersText(c)}`, run: () => openConvRef(n) });
    }
    const p = findProjectById(n);
    if (p) {
      const taskTotal = Array.isArray(p.tasks) && (p.tasks.length || !p.task_counts?.total)
        ? p.tasks.filter((t) => !isThread(t)).length
        : (p.task_counts?.total || 0);
      exact.push({ key: 'id-project:' + n, sec: 'exact', glyph: 'P', kind: 'Project', label: `Project #${n}: ${p.name}`,
        sub: `${plural(taskTotal, 'task')}, ${plural((p.members || []).length, 'member')}`,
        run: () => openProjectTab(p) });
    }
    const mentions = results.filter((r) => r.id !== n).map((r) => ({ key: 'msg:' + r.id, sec: 'mentions', glyph: '#',
      kind: 'Message', message: r, query: q, label: `#${r.id} in ${quickConvLabel(r)}`,
      sub: `${senderLabel(r.sender)}: ${B.plainExcerpt(r.snippet || r.excerpt || '')}`,
      run: () => jumpToMessage(r.id, { convId: r.conversation_id }) }));
    return { exact, mentions };
  }

  root.LyraQuickRefs = { commands, ids, hint };
})(window);

// --- Task #460: "/" commands for the open chat -----------------------------------------------------------------------
// app.js loads this file when the message box first gets the focus, so it is normally here before the first "/".
//
// The list opens for a "/" typed in an otherwise empty box, and stays while the whole message is one slash word ("/co")
// or a command with its text ("/search budget"). Anything else is ordinary text, and so are a paste, a drop and an undo:
// paths and links are never touched. Enter, Tab, a click, a tap or Send runs the highlighted command and clears the box.
// Escape closes the list and leaves the text, which Send then posts. Joined organizations' chats have their own box.
(function (root) {
  'use strict';
  const doc = root.document, ta = $('compose-body');
  // A Chinese keyboard types U+3001 or U+FF0F where a Latin one types "/". The space a phone adds after a word is no text yet.
  const BARE = /^\s*[/\uFF0F\u3001]$/, WORD = /^\s*[/\uFF0F\u3001]([a-z]*)(\s*)$/i, MORE = /^\s*[/\uFF0F\u3001]([a-z]+)\s+(\S.*)$/i;
  const TYPED = /^(insertText|insertCompositionText|insertFromComposition|delete)/;

  const agent = () => (isGuest() ? null : recipientAgent());
  const project = () => (!isGuest() && inGroup() ? groupInfo().project || findProjectById(S.conv.project_id) : null);

  // At most three in any chat, and first letters differ, so "/" plus one letter is enough. The one that changes something
  // comes last: a bare "/" and Enter never lands on it. takes: text after the name belongs to the command.
  ICONS.shrink = 'M4 14h6v6M20 10h-6V4M14 10l6-6M10 14l-6 6';
  const COMMANDS = [
    { name: 'search', icon: 'search', takes: true, when: () => S.conv.id != null, run: search,
      text: (more) => (more ? `Search this chat for “${more}”` : 'Search this chat') },
    { name: 'widgets', icon: 'widget', when: () => S.conv.id != null, text: () => "Open this chat's widgets",
      run: () => openLiveWidgets(visHdrBtn('.conv-widgets-btn, .conv-face-btn, .task-badge-btn, .conv-overflow-btn') || { x: 24, y: 96 },
        S.conv.id, { triggerEl: ta }) },
    { name: 'task', icon: 'task', takes: true, when: () => !!project(),
      text: (more) => (more ? `New task: ${more}` : `New task in ${project().name}`),
      run: newTask },
    { name: 'compact', icon: 'shrink', when: () => agent()?.status === 'admitted' && agent().presence?.capabilities?.compact === true,
      text: () => `Compact ${agent().display_name}'s context`, note: () => PENDING[agent().compact?.status] || used(agent()),
      run: () => compact(agent()) },
  ];

  function fill(id, text) {
    if (!text) return;
    $(id).value = text;
    $(id).dispatchEvent(new Event('input', { bubbles: true }));
  }

  // The search gives the focus to its header button when it closes. From here it goes back to the message box.
  let watch = null;
  function search(more) {
    const box = $('thread-search'), key = draftKey();
    openThreadSearch();
    fill('ts-input', more);
    watch?.disconnect();
    watch = new MutationObserver(() => {
      if (!box.hidden) return;
      watch.disconnect();
      if (draftKey() === key && doc.activeElement?.matches('.conv-search-btn')) ta.focus({ preventScroll: true });
    });
    watch.observe(box, { attributes: true, attributeFilter: ['hidden'] });
  }

  // The box is emptied before the editor is there. If the editor never comes (its file did not load, or something newer was
  // opened first), the text goes back to the chat it was typed in, and the command with it.
  function newTask(more, typed) {
    const p = project(), key = draftKey(), session = S.session;
    let opened = false;
    Promise.resolve(openPanel('editor-shell', () => { opened = true; openEditor('task', p, null, { title: more }); })).then(() => {
      if (opened || !more || session !== S.session || session === signingOut) return;
      const say = () => toast(`The task editor did not open. Your title was: ${more}`);     // never over newer text
      if (draftKey() !== key) {
        const d = store?.drafts.load(key);
        if (d?.text) { say(); return; }
        store?.drafts.save(key, { ...d, text: typed });
        back = { key, text: typed };
      } else if (ta.value) say();
      else {
        ta.value = typed;
        ta.dispatchEvent(new Event('input', { bubbles: true }));
        back = { key, text: typed };
        if (doc.activeElement === ta) again();
      }
    });
  }

  // The same request as "Compact now" in the agent's details, which asks first. A waiting one is never asked for twice.
  const PENDING = { queued: 'queued', pending_turn_end: 'queued', applying: 'compacting' };
  const used = (a) => (typeof a.presence.status?.context_pct === 'number' ? Math.round(a.presence.status.context_pct) + '% used' : '');
  async function compact(a) {
    const now = () => agentById(a.id)?.compact, was = now()?.request_id;
    if (PENDING[now()?.status]) {
      toast(now().status === 'applying' ? `${a.display_name} is compacting now` : `A compaction is already queued for ${a.display_name}`);
      return;
    }
    delete S.compactError[a.id];
    await changeCompact(a);
    if (S.compactError[a.id]) toast(S.compactError[a.id], 'bad');
    else if (now()?.request_id !== was) toast(`${a.display_name} will compact after the current turn`);     // not after Cancel
  }

  // --- the list: it is drawn like the @mention list and takes its place ---
  const pop = h('ul', { id: 'slash-list', class: 'mention-pop', role: 'listbox', 'aria-label': 'Commands for this chat', hidden: true });
  $('mention-list').after(pop);
  // back: a command that came back because its editor did not open. While the box holds just that, Enter and Send try again and
  // never send it to the chat, also after the error was closed (it covers Send) or another chat was open. Escape ends it.
  let back = null;
  function again() {
    if (!st && back?.key === draftKey() && ta.value === back.text) { armed = true; update(); }
    return live();
  }

  let armed = false, st = null;             // armed: a typed "/" started this text; st: { items, sel, more, key } while open

  // While a keyboard is composing the list filters too: many Android ones compose every word, and Chinese ones put a
  // space or a mark between syllables.
  function update(ev) {
    const text = ta.value;
    if (BARE.test(text) && TYPED.test(ev?.inputType || '')) armed = true;
    if (!armed) return;
    const word = WORD.exec(ev?.isComposing ? text.replace(/(\S)[\s'’]+(?=\S)/g, '$1') : text), more = MORE.exec(text);
    const name = (word || more || [])[1]?.toLowerCase(), can = S.conv ? COMMANDS.filter((c) => c.when()) : [];
    let items = more ? can.filter((c) => c.takes && c.name === more[1].toLowerCase()) : [];
    const taken = items.length > 0;
    if (!taken && word) items = can.filter((c) => (word[2] ? c.name === name : c.name.startsWith(name)));
    if (!items.length) { armed = !!word; close(); return; }          // still armed: a deleted letter brings the list back
    const old = st?.items[st.sel];
    st = { items, sel: st?.name === name ? Math.max(0, items.indexOf(old)) : 0, name, more: taken ? more[2].trim() : '', key: draftKey() };
    paint();
    requestAnimationFrame(alone);
  }

  function paint() {
    pop.replaceChildren(...st.items.map((c, i) => {
      const note = c.note?.();
      return h('li', { id: 'slash-opt-' + i, role: 'option', class: 'mention-item slash-item', 'data-cmd': c.name,
        onpointerdown: (ev) => ev.preventDefault(),                  // the message box keeps the focus and the phone keyboard
        onclick: () => run(i), onmousemove: () => { if (st && st.sel !== i) select(i); } },
      icon(c.icon, 17), h('span', { class: 'slash-name', text: '/' + c.name }), h('span', { class: 'slash-text', text: c.text(st.more) }),
      note ? h('span', { class: 'slash-note', text: note }) : null);
    }));
    pop.hidden = false;
    fit();
    select(st.sel);
  }

  function select(i) {
    st.sel = i;
    [...pop.children].forEach((row, j) => row.setAttribute('aria-selected', String(i === j)));
    pop.children[i].scrollIntoView({ block: 'nearest' });
    ta.setAttribute('aria-controls', 'slash-list');
    ta.setAttribute('aria-activedescendant', 'slash-opt-' + i);
    const n = st.items.length, c = st.items[i], text = `${n} command${n === 1 ? '' : 's'}, ${c.name}, ${c.text(st.more)}, selected`;
    if ($('mention-status').textContent !== text) $('mention-status').textContent = text;
  }

  // Above a phone keyboard the list never grows past the messages it covers.
  function fit() { if (st) pop.style.maxHeight = Math.max(52, Math.min(280, $('messages').offsetHeight - 4)) + 'px'; }

  // "/task Ask @sage": the text is the command's, so the @mention list, which app.js opens a frame later, stays away.
  function alone() {
    if (!st || !S.mention.open) return;
    closeMention();
    select(st.sel);
  }

  function close() {
    if (!st) return;
    st = null;
    pop.hidden = true;
    pop.replaceChildren();
    ta.removeAttribute('aria-controls');
    ta.removeAttribute('aria-activedescendant');
    $('mention-status').textContent = '';
  }

  function dismiss() { armed = false; close(); }

  // Open, and still for the chat it was opened in.
  function live() {
    if (st && st.key !== draftKey()) dismiss();
    return !!st;
  }

  function run(i) {
    if (!live()) return;
    const c = st.items[i], more = st.more, typed = ta.value;
    back = null;
    dismiss();
    closeMention();
    ta.value = '';
    ta.dispatchEvent(new Event('input', { bubbles: true }));
    c.run(more, typed);
  }

  ta.addEventListener('input', update);
  ta.addEventListener('focus', again);
  ta.addEventListener('compositionend', () => update());
  for (const type of ['keyup', 'click']) ta.addEventListener(type, alone);
  ta.addEventListener('blur', () => setTimeout(() => { if (doc.activeElement !== ta) dismiss(); }, 120));
  root.addEventListener('resize', fit);
  root.addEventListener('lyra:kb', fit);
  // Another chat, also one opened by a notice, draws its own header and brings its own draft.
  new MutationObserver(live).observe($('conv-header'), { childList: true, subtree: true });
  doc.addEventListener('pointerdown', (ev) => {
    if (st && !pop.contains(ev.target) && ev.target !== ta && !ev.target.closest('#compose-send')) dismiss();
  }, true);
  // Send and Ctrl+Enter act on an open list.
  root.addEventListener('submit', (ev) => {
    if (ev.target !== $('composer') || !again()) return;
    ev.preventDefault();
    ev.stopImmediatePropagation();
    run(st.sel);
  }, true);
  // Captured at the window, before the board's own Tab, Escape and arrow keys.
  root.addEventListener('keydown', (ev) => {
    if (ev.target !== ta || ev.isComposing || ev.keyCode === 229) return;
    const plainEnter = ev.key === 'Enter' && !ev.ctrlKey && !ev.metaKey && !ev.altKey && !ev.shiftKey;
    if (!(plainEnter && !S.mention?.open ? again() : live())) return; // back in its chat, the box may have kept the focus
    if (ev.altKey) { dismiss(); return; }                            // Alt+Up and Alt+Down switch chats
    if (ev.ctrlKey || ev.metaKey || ev.shiftKey) return;
    const n = st.items.length, step = { ArrowDown: 1, ArrowUp: n - 1 }[ev.key];
    if (step != null) select((st.sel + step) % n);
    else if (ev.key === 'Enter' || ev.key === 'Tab') run(st.sel);
    else if (ev.key === 'Escape') { back = null; dismiss(); }
    else return;
    ev.preventDefault();
    ev.stopImmediatePropagation();
  }, true);

  // When /task's form or the quick switcher closes, Chrome gives the box its focus back, but not the text cursor: that one stays
  // where the last press or word was, and typing would go nowhere. Entering the box again brings it back. alert-dialog.js does
  // the same for its questions, which are gone before their close event.
  doc.addEventListener('close', () => {
    if (doc.activeElement !== ta || root.getSelection().anchorNode === ta.parentNode) return;
    ta.blur();
    ta.focus({ preventScroll: true });
  }, true);

  // Typed while this file was loading: only for someone still in the box, and not for a text already on its way to the chat.
  // app.js clears TY.at on Escape and with the chat.
  if (doc.activeElement === ta && !S.sending && Date.now() - TY.at < 5000) { armed = true; update(); }
})(window);
