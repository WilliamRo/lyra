// Loaded when an authorized viewer opens Policy hooks in Governance.
(function (root) {
  'use strict';

  const url = '/api/v1/hooks';
  const chats = { owner_agent: 'Owner DM', agent_agent: 'Agent DM', project: 'Project', task: 'Task' };
  const kinds = {
    valid_question_card: 'Valid question card', awaiting_owner_requires_card: 'Waiting for Owner requires a card',
    no_chat_secrets: 'Credentials', no_local_paths: 'Local paths', no_private_ips: 'Private addresses',
    forbid_terms: 'Forbidden terms', handoff_requires_mention: 'Verdicts name who acts next',
  };
  // A rule this version cannot run or show, for example one that a newer version stored before a rollback.
  const known = rule => rule.supported !== false && Object.hasOwn(kinds, rule.kind);
  const actions = { warn: 'Warn', repair_or_mark: 'Repair or mark', hard_block: 'Hard block' };
  const button = (text, onclick) => h('button', { type: 'button', class: 'ghost ctl-face', onclick }, text);
  const label = (text, control) => h('label', {}, text, control);
  const check = (name, checked) => h('input', { type: 'checkbox', name, checked });
  function select(name, entries, value) {
    return h('select', { name }, entries.map(([key, text]) =>
      h('option', { value: key, selected: String(key) === String(value) }, text)));
  }
  function projectSelect(value, emptyLabel) {
    const choices = (S.board?.projects || []).map(p => [p.id, p.name]);
    if (value != null && !choices.some(([id]) => id === value)) choices.push([value, 'Project #' + value]);
    return select('project_id', [['', emptyLabel], ...choices], value ?? '');
  }

  function open() {
    if (!B.canManageHooks(S.me?.role) || document.querySelector('.hooks-dialog[open]')) return;
    const body = h('div', { class: 'hooks-body' });
    const dialog = h('dialog', { class: 'hooks-dialog', 'aria-labelledby': 'hooks-title' },
      h('header', {}, h('h2', { id: 'hooks-title', class: 'pane-title' }, 'Policy hooks'),
        h('button', { type: 'button', class: 'icon-btn hooks-close ctl-face is-icon', 'aria-label': 'Close policy hooks',
          'data-tip': 'Close', onclick: () => dialog.close() }, '×')), body);
    const trigger = document.activeElement;
    const session = S.session;
    const close = () => dialog.close();
    session.signal.addEventListener('abort', close, { once: true });
    dialog.addEventListener('close', () => {
      session.signal.removeEventListener('abort', close);
      dialog.remove();
      if (trigger?.isConnected) trigger.focus();
    }, { once: true });

    function report(target, error) {
      if (error.name === 'AbortError' || !dialog.open) return;
      if (error.status === 409 && error.data?.error === 'version_conflict') {
        target.replaceChildren('This rule changed. Reload it before editing again. ', button('Reload rules', load));
      } else {
        target.textContent = error.message || 'Request failed.';
      }
    }

    async function load() {
      body.replaceChildren(h('p', { role: 'status' }, 'Loading rules…'));
      try {
        const data = await api('GET', url);
        if (!dialog.open) return;
        const rules = h('div', { class: 'hooks-list' });
        for (const rule of data.hooks) {
          const count = data.warning_counts[rule.id] || 0;
          const editButton = button('Edit', () => edit(rule));
          editButton.setAttribute('aria-label', 'Edit ' + rule.name);
          rules.append(h('div', { class: 'hooks-rule' }, h('div', {}, h('strong', {}, rule.name),
            h('small', {}, (known(rule) ? rule.enabled ? actions[rule.action] : 'Disabled'
              : (rule.enabled ? 'Skipped' : 'Disabled') + ' · not supported by this version') + ' · ' +
              (rule.project_id ? 'Project #' + rule.project_id : 'Organization') + ' · ' + count +
              (count === 1 ? ' warning' : ' warnings'))), editButton));
        }
        body.replaceChildren(h('p', { class: 'muted' }, 'Warnings in the last 24 hours, since ' +
          new Date(data.observation_since * 1000).toLocaleString() + '.'),
          rules, button('Add rule', () => edit()), dryRun());
      } catch (error) {
        if (!dialog.open || error.name === 'AbortError') return;
        body.replaceChildren(h('p', { role: 'alert', text: error.message }), button('Retry', load));
      }
    }

    function edit(rule) {
      const r = rule || { name: '', kind: 'valid_question_card', action: 'warn', enabled: true,
        chat_kinds: Object.keys(chats), config_json: {} };
      const name = h('input', { name: 'name', required: true, maxlength: 64, value: r.name });
      const kind = select('kind', Object.entries(kinds), r.kind);
      const action = select('action', Object.entries(actions), r.action);
      const project = projectSelect(r.project_id, 'Organization');
      const enabled = check('enabled', r.enabled);
      const ignoreCode = check('ignore_code_blocks', r.ignore_code_blocks);
      const chatInputs = Object.keys(chats).map(key => check(key, r.chat_kinds.includes(key)));
      let chatChoice = null;         // what was ticked before a type that only works in task chats
      const terms = h('textarea', { name: 'terms', rows: 3 }, (r.config_json.terms || []).join('\n'));
      const mode = select('mode', [['word', 'Whole words'], ['substring', 'Substring']], r.config_json.mode || 'word');
      const hosts = check('hostnames', r.config_json.hostnames);
      const config = h('fieldset', {}, h('legend', {}, 'Term matching'), label('Terms (one per line)', terms),
        label('Match', mode), label('Match hostnames', hosts));
      function updateFields() {
        const custom = kind.value === 'forbid_terms';
        config.hidden = !custom;
        terms.required = custom;
        mode.disabled = custom && hosts.checked;
        if (mode.disabled) mode.value = 'word';
        const privacy = kind.value.startsWith('no_') || (custom && hosts.checked);
        ignoreCode.disabled = privacy;
        for (const option of action.options) {
          option.disabled = privacy ? option.value === 'repair_or_mark' : option.value === 'hard_block';
        }
        if (action.selectedOptions[0]?.disabled) action.value = 'warn';
        const taskOnly = kind.value === 'handoff_requires_mention';
        if (taskOnly && !chatChoice) chatChoice = chatInputs.map(input => input.checked);
        chatInputs.forEach((input, i) => {
          input.disabled = taskOnly;
          if (chatChoice) input.checked = taskOnly ? input.name === 'task' : chatChoice[i];
        });
        if (!taskOnly) chatChoice = null;
      }
      kind.addEventListener('change', updateFields);
      hosts.addEventListener('change', updateFields);
      updateFields();
      const feedback = h('p', { role: 'alert', class: 'error' });
      const save = h('button', { type: 'submit', class: 'primary ctl-face' }, 'Save rule');
      const controls = h('div', { class: 'hooks-actions' }, save, button('Cancel', load));
      const foreign = rule && !known(rule);
      const form = h('form', {}, h('h3', {}, rule ? 'Edit rule' : 'New rule'), foreign ? [h('strong', {}, r.name),
        h('p', {}, 'Lyra skips this rule because its type is not supported by this version. ' +
          'You can switch it off or delete it.')] : [label('Rule name', name),
        label('Rule type', kind), h('div', { class: 'hooks-pair' }, label('Scope', project), label('Action', action)),
        h('fieldset', { class: 'hooks-chats' }, h('legend', {}, 'Apply in'),
          chatInputs.map(input => label(chats[input.name], input))),
        config], h('div', { class: 'hooks-flags' }, !foreign && label('Ignore fenced code', ignoreCode), label('Enabled', enabled)),
        feedback, controls);
      let busy = false;
      async function change(method, endpoint, payload) {
        if (busy) return;
        busy = true;
        form.inert = true;
        try { await api(method, endpoint, payload); if (dialog.open) await load(); }
        catch (error) { report(feedback, error); feedback.scrollIntoView({block:'nearest'}); }
        finally { busy = false; form.inert = false; }
      }
      form.addEventListener('submit', ev => {
        ev.preventDefault();
        if (foreign) {
          change('PATCH', url + '/' + r.id, { enabled: enabled.checked, expected_version: r.version });
          return;
        }
        const selected = chatInputs.filter(input => input.checked).map(input => input.name);
        if (!selected.length) { feedback.textContent = 'Choose at least one chat kind.'; chatInputs[0].focus(); return; }
        const payload = { name: name.value.trim(), kind: kind.value, action: action.value, enabled: enabled.checked,
          scope: project.value ? 'project' : 'org', project_id: project.value ? Number(project.value) : null,
          chat_kinds: selected, ignore_code_blocks: !ignoreCode.disabled && ignoreCode.checked,
          config_json: kind.value === 'forbid_terms' ? { terms: terms.value.split('\n').map(s => s.trim()).filter(Boolean),
            mode: mode.value, hostnames: hosts.checked } : {} };
        if (rule) payload.expected_version = r.version;
        change(rule ? 'PATCH' : 'POST', rule ? url + '/' + r.id : url, payload);
      });
      if (rule) {
        const remove = button('Delete rule', () => {
          feedback.replaceChildren('Delete this rule? ', button('Confirm delete', () =>
            change('DELETE', url + '/' + r.id + '?expected_version=' + r.version)),
            button('Keep rule', () => { feedback.replaceChildren(); remove.focus(); }));
          feedback.querySelector('button').focus();
        });
        controls.append(remove);
      }
      body.replaceChildren(form);
      (foreign ? enabled : name).focus();
    }

    function dryRun() {
      const sample = h('textarea', { name: 'body', rows: 3, required: true });
      const chat = select('chat_kind', Object.entries(chats), 'task');
      const project = projectSelect(null, 'No project');
      const comment = check('comment', false);
      const awaiting = check('awaiting_owner', false);
      const result = h('div', { class: 'hooks-result', role: 'status' });
      const submit = h('button', { type: 'submit', class: 'primary ctl-face' }, 'Test message');
      const form = h('form', {}, label('Sample message', sample), label('Chat kind', chat), label('Project', project),
        label('Comment', comment), label('Awaiting Owner', awaiting), submit, result);
      form.addEventListener('submit', async ev => {
        ev.preventDefault();
        if (submit.disabled) return;
        submit.disabled = true;
        result.textContent = 'Testing…';
        try {
          const data = await api('POST', url + '/test', { body: sample.value, chat_kind: chat.value,
            project_id: project.value ? Number(project.value) : null, comment: comment.checked, awaiting_owner: awaiting.checked });
          result.replaceChildren(...data.matches.map(w => h('p', {}, h('strong', {}, w.rule_name),
            ' · ' + actions[w.action] + ' · ' + w.hint)));
          if (!data.matches.length) result.textContent = 'No rules matched.';
        } catch (error) { report(result, error); }
        finally { submit.disabled = false; }
      });
      return h('details', {}, h('summary', {}, 'Dry run'), form);
    }

    document.body.append(dialog);
    if (typeof ensureDrawerResize === 'function') ensureDrawerResize(dialog);
    dialog.showModal();
    load();
  }

  root.LyraHooksAdmin = { open };
})(window);
