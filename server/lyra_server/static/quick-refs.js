// Task #258 R3: the quick switcher's "#N" exact IDs and "/" Senate commands, loaded when Ctrl+K opens.
// A classic script: it reads the board through app.js's globals (S, B, convTitle, findTaskWithProject, ...).
(function (root) {
  'use strict';

  const COMMANDS = [
    { cmd: 'control', alias: ['agents', 'wake'], label: 'Agent control', sub: 'Wake methods and message consumers',
      to: 'control-title' },
    { cmd: 'invites', alias: ['access', 'invite'], label: 'Invites and access', sub: 'Invite codes and who can sign in',
      to: 'invite-title' },
    { cmd: 'pools', alias: ['accounts', 'quota'], label: 'Account pools', sub: 'Shared subscriptions and usage reporters',
      to: 'pools-title' },
    { cmd: 'storage', alias: ['disk', 'cleanup', 'backups'], label: 'Lyra Server Storage', sub: 'Disk use, backups and cleanup',
      to: 'storage-title' },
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
    return COMMANDS.filter((c) => !typed || [c.cmd, ...c.alias].some((n) => n.startsWith(typed))
      || c.label.toLowerCase().includes(typed))
      .map((c) => ({ key: 'cmd:' + c.cmd, sec: 'commands', glyph: '/', kind: '/' + c.cmd, code: true, label: c.label,
        sub: c.sub, run: () => runCommand(c.to) }));
  }

  const plural = (n, one) => `${n} ${n === 1 ? one : one + 's'}`;
  const hint = { id: 'Exact IDs first. Enter to open, arrows to move, Esc to close',
    cmd: 'Commands open a Senate section. Type to filter, Enter to open' };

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
