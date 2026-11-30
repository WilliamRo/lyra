'use strict';
window.LyraGuestAdmin = (() => {
  const root = () => document.getElementById('guest-admin-content');
  const status = () => document.getElementById('guest-admin-status');
  let revision = 0;
  function el(tag, text) {
    const node = document.createElement(tag);
    if (text != null) node.textContent = text;
    return node;
  }
  function label(title, input) {
    const node = el('label', title + ' '); node.append(input); return node;
  }
  function assignments(projects, current) {
    const field = el('fieldset'); field.append(el('legend', 'Project and task access'));
    const boxes = [];
    function choice(key, id, name) {
      const box = el('input'); box.type = 'checkbox';
      box.checked = (current[key] || []).includes(id); boxes.push({ box, key, id });
      const row = el('label'); row.className = 'check';
      row.append(box, el('span', name));
      return row;
    }
    for (const p of projects) {
      const group = el('div'); group.className = 'grant-group';
      group.append(choice('project_ids', p.id, p.name + ' (all tasks)'));
      for (const t of p.tasks) group.append(choice('task_ids', t.id, t.title));
      field.append(group);
    }
    if (!projects.length) field.append(el('p', 'No projects available.'));
    return { field, value() {
      const grants = {project_ids: [], task_ids: []};
      for (const { box, key, id } of boxes) if (box.checked) grants[key].push(id);
      return grants;
    }};
  }
  function clear() { revision++; root().replaceChildren(); status().replaceChildren(); }
  async function open(api, projects) {
    const rev = ++revision;
    const base = '/api/v1/admin/guests';
    let data;
    try { data = await api('GET', base); }
    catch (e) { if (rev === revision) status().textContent = e.message; return; }
    if (rev !== revision) return;
    root().replaceChildren(); status().replaceChildren();
    const create = el('form'); create.className = 'guest-box';
    const name = el('input'); name.maxLength = 160;
    const expires = el('input'); expires.type = 'datetime-local';
    const grant = assignments(projects, {});
    const submit = el('button', 'Create invitation'); submit.className = 'primary';
    create.append(el('h3','New invitation'), label('Label', name), label('Expires (local time, optional)', expires), grant.field, submit);
    async function apply(button, method, path, body, resultText) {
      button.disabled = true;
      try {
        const result = await api(method, base + path, body);
        if (rev !== revision) return;
        const next = revision + 1;
        await open(api, projects);
        if (revision !== next) return;
        status().textContent = resultText;
        if (result.code) {
          const code = el('input'); code.readOnly = true; code.value = result.code;
          code.setAttribute('aria-label', 'One-time code'); status().append(code); code.select();
        }
      } catch (e) { if (rev === revision) status().textContent = e.message; }
      finally { button.disabled = false; }
    }
    create.onsubmit = ev => {
      ev.preventDefault();
      const body = {label: name.value, ...grant.value()};
      if (expires.value) body.expires_at = new Date(expires.value).getTime() / 1000;
      apply(submit, 'POST', '/invites', body, 'Copy this invitation code now. ');
    };
    root().append(create, el('h3', 'Invitations'));
    for (const i of data.invites) {
      const deadline = new Date(i.expires_at * 1000);
      const expired = deadline.getTime() <= Date.now();
      const row = el('p', (i.label || 'Invitation') + (expired ? ' · Expired ' : ' · Expires ') + deadline.toLocaleString());
      if (!expired) {
        const cancel = el('button', 'Cancel invitation'); cancel.type = 'button';
        cancel.onclick = () => apply(cancel, 'DELETE', '/invites/' + i.invite_id, undefined, 'Invitation cancelled.');
        row.append(' ', cancel);
      }
      root().append(row);
    }
    if (!data.invites.length) root().append(el('p', 'No unused invitations.'));
    root().append(el('h3','Guest accounts'));
    if (!data.guests.length) root().append(el('p','No guest accounts yet.'));
    for (const g of data.guests) {
      const section = el('details'); section.className = 'guest-box';
      section.append(el('summary', g.username + ' · ' + g.status));
      if (g.status === 'active') {
        const edit = assignments(projects, g); section.append(edit.field);
        const action = (title, method, suffix, body, note) => {
          const button = el('button', title); button.type = 'button';
          button.onclick = () => apply(button, method, '/' + g.guest_id + suffix, body(), note);
          section.append(button);
        };
        action('Save access', 'PATCH', '', edit.value, 'Access saved.');
        action('Issue reset code', 'POST', '/reset', () => ({}), 'Copy this reset code now. ');
        action('Disable account', 'DELETE', '', () => undefined, 'Account disabled.');
      }
      root().append(section);
    }
  }
  return {open, clear};
})();
