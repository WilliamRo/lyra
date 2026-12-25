// Profile, project avatar and machine alias editors, with the board updates that follow a saved avatar or name.
'use strict';

// A project's avatar changed here (Task #24): Projects, the Conversations list, an open project chat's header
// and an open Edit project dialog follow at once; the project event's board reload confirms it.
function applyProjectUpdate(id, fields) {
  const p = projectById(id);
  if (p) Object.assign(p, fields);
  window.refreshProjectAvatar?.(id, fields);
  renderProjects();
  renderConvList();
  if (S.conv && B.isGroup(S.conv)) renderThreadHeader();
}

// One person changed (a save here, or a principal event): every place that shows them follows at once:
// the sidebar card, conversation rows, the open thread's header, and messages already on screen.
function applyPersonUpdate(id, fields) {
  if (id === S.me?.principal_id) {
    const profile = isGuest() ? S.board?.viewer : S.board?.owner;
    if (profile) Object.assign(profile, fields);
    Object.assign(S.me, fields);
    renderIdentityChip();
  }
  const guestFace = S.board?.guest_faces?.find(p => p.id === id);
  if (guestFace) Object.assign(guestFace, fields);
  const a = agentById(id);
  if (a) Object.assign(a, fields);
  const hp = TH.people.find((p) => p && p.id === id);
  if (hp) Object.assign(hp, fields);
  const listed = (S.people || []).find((p) => p && p.id === id);
  if (listed) Object.assign(listed, fields);
  applyPrincipals(true);
}

function resetAvatarEditor() {
  editingHost = null;
  AV_PENDING.clear();
  AV_CONFIRMED.clear();
  AV.session++;
  AV.target = AV.draft = null;
}

function refreshAccount(face) {
  if ($('avatar-dialog').open && $('avatar-dialog').dataset.view === 'account') {
    if (!AV.target && S.board) {
      AV.target = face;
      $('av-name-field').hidden = $('av-name').disabled = isGuest();
      syncAvatarLayout();
    } else renderAccountProfile();
  }
}

mqPhone.addEventListener('change', () => {
  if ($('avatar-dialog').open && !$('avatar-dialog').dataset.view) {
    const titleFocused = document.activeElement === $('avatar-dialog-title');
    syncAvatarLayout();
    if (!mqPhone.matches && titleFocused) focusAvatarField(avatarFields()[0]);
  }
});

// Shared agent/project avatar editor draft; AV_PENDING serializes in-flight uploads/saves per target.
const AV = { kind: 'agent', target: null, draft: null, session: 0, mobileView: 'account' };
const AV_PENDING = new Map();
// Server-confirmed avatar baseline per target key (survives board refreshes across uploads).
const AV_CONFIRMED = new Map();

function avatarConfirmed(key, fallback) { return AV_CONFIRMED.get(key) || fallback; }

function confirmAvatar(key, fields) { AV_CONFIRMED.set(key, Object.assign({}, AV_CONFIRMED.get(key), fields)); }
const AV_NOTE = 'PNG, JPEG or WebP, up to 512 KB. Applies right away.';

function avatarKey(kind, id) { return kind + ':' + id; }

// The writes in flight for `key`, or for the target the editor is open for.
function avatarPending(key) {
  return AV_PENDING.get(key || (AV.target ? avatarKey(AV.kind, AV.target.id) : '')) || null;
}

function avatarSaving() { const p = avatarPending(); return !!(p && p.save); }

function setAvatarPending(key, field, value) {
  const p = Object.assign({ upload: false, save: null }, AV_PENDING.get(key), { [field]: value });
  if (p.upload || p.save) AV_PENDING.set(key, p);
  else AV_PENDING.delete(key);
}

function avatarNote(p) { return p && p.save ? 'Saving…' : p && p.upload ? 'Uploading…' : AV_NOTE; }

// The draft an opening starts from, or starts again from once a Save of the same target settles.
function setAvatarDraft(name, av, mcp) {
  AV.draft = Object.assign({ name }, avatarParts(av));
  AV.custom = { icon: AV.draft.icon, color: AV.draft.color };     // a current value outside the presets
  $('av-name').value = AV.kind === 'project' ? '' : (name || '');
  const fields = clear($('av-mcp'));
  fields.hidden = !mcp;
  if (mcp) {
    const providers = new Set(['mcp', ...POOL_PROVIDER_ORDER, mcp.provider]);
    const select = h('select', { id: 'av-provider' }, ...[...providers].map(key =>
      h('option', { value: key, text: providerName(key) })));
    select.value = mcp.provider;
    fields.append(h('label', {}, 'Provider ', select), h('label', {}, 'Client label ',
      h('input', { id: 'av-client', maxlength: '64', value: mcp.runtime || '' })));
    if (mcp.eligible) {
      const note = h('p', { id: 'av-readall-note', class: 'av-readall-note', hidden: !mcp.read_all },
        'This seat can then read every chat in this org it is not in, including direct messages between people, '
        + 'chats with guests and sent files. What it reads leaves the board for its cloud provider.');
      const sw = h('button', { type: 'button', role: 'switch', id: 'av-readall', class: 'control-switch-row av-readall',
        'aria-checked': String(!!mcp.read_all), 'aria-describedby': 'av-readall-note',
        onclick: () => { const on = sw.getAttribute('aria-checked') !== 'true'; sw.setAttribute('aria-checked', String(on)); note.hidden = !on; renderAvatarDialog(); } },
      h('span', { class: 'control-switch-text' }, h('span', { text: 'Read all chats' }),
        h('small', { text: 'Senator and Consul seats only. Applies on Save.' })),
      h('span', { class: 'notify-switch', 'aria-hidden': 'true' }));
      fields.append(sw, note);
    }
  }
}

function avatarParts(av) {
  const a = typeof av === 'string' ? { icon: av } : av && typeof av === 'object' ? av : {};
  return { icon: a.icon || 'initials', color: a.color || null, image: a.image || null };
}

function draftAvatar(d) {
  const out = {};
  if (d.icon && d.icon !== 'initials') out.icon = d.icon;
  if (d.color) out.color = d.color;
  if (d.image) out.image = d.image;
  return Object.keys(out).length ? out : null;
}

function editAgentAvatar(a) {
  startAvatarDialog('agent', agentById(a.id) || a);
}

function editProjectAvatar(p) {
  startAvatarDialog('project', projectById(p.id) || p);
}

const [accountContent, editHeader] = $('av-phone-layout').content.children;

// Move the existing controls while the phone sheet is mounted. Their listeners and
// the original desktop editor survive the breakpoint, including an unsaved draft.
function mountPhoneAvatar(phone) {
  const form = $('avatar-form'), account = $('av-account');
  if (phone === (account.parentElement === $('avatar-dialog'))) return;
  const desktop = $('av-desktop-notify'), group = $('av-group-mentions'), exit = $('av-signout'), apiBtn = $('av-guest-api'), fav = $('fav-open');
  if (phone) {
    accountContent.querySelector('#av-notify-rows').prepend(group, desktop);
    accountContent.querySelector('#av-profile').after(fav, apiBtn);
    accountContent.querySelector('#av-exit-group').append(exit);
    account.append(accountContent);
    form.before(account, editHeader);
  } else {
    if (accountContent.contains(desktop)) {
      desktop.hidden = group.hidden = false;
      desktop.setAttribute('role', 'switch');
      account.append(desktop, group);
    }
    account.append(exit);
    accountContent.remove();
    editHeader.remove();
    form.querySelector('.av-preview').after(fav, apiBtn, account);
  }
}

function renderAccountProfile() {
  if (!AV.target || !$('av-profile')) return;
  const face = viewer();
  $('av-profile-face').replaceChildren(avatar(face, 'md'));
  $('av-profile-name').textContent = face.display_name;
  $('av-profile-sub').textContent = isGuest() ? 'Guest · Edit avatar' : 'Owner · Edit name & avatar';
}

function focusPhoneAvatar(returning = false) {
  const edit = $('avatar-dialog').dataset.view === 'edit';
  (edit ? $('av-back') : returning && AV.target ? $('av-profile') : $('av-account-title')).focus({preventScroll:true});
}

function syncAvatarLayout() {
  const dialog = $('avatar-dialog'), form = $('avatar-form');
  const selfView = AV.kind === 'self';
  mountPhoneAvatar(selfView);
  const title = $('avatar-dialog-title');
  if (mqPhone.matches) title.tabIndex = -1;
  else title.removeAttribute('tabindex');
  title.toggleAttribute('autofocus', mqPhone.matches && !selfView);
  const overview = selfView && AV.mobileView === 'account';
  // Account can cover an active edit. Reuse that draft when Profile opens again.
  if (!overview && AV.target && !AV.draft) {
    if (AV.kind === 'self') AV.target = viewer();
    prepareAvatarDraft();
  }
  form.hidden = overview;
  $('av-account').hidden = !overview;
  $('fav-open').hidden = !(selfView && overview && AV.target);
  $('av-guest-api').hidden = !(AV.kind === 'self' && !!AV.target && isGuest());
  dialog.setAttribute('aria-labelledby', selfView ? (overview ? 'av-account-title' : 'av-edit-title') : title.id);
  if (!selfView) { delete dialog.dataset.view; return; }
  dialog.dataset.view = AV.mobileView;
  editHeader.hidden = overview;
  $('av-edit-title').textContent = isGuest() ? 'Edit avatar' : 'Your avatar';
  $('av-profile').hidden = !AV.target;
  $('av-notifications').hidden = !AV.target;
  renderAccountProfile();
  if (S.view) renderNotifyToggle();
}

function prepareAvatarDraft() {
  const target = AV.target, project = AV.kind === 'project';
  const key = avatarKey(AV.kind, target.id), pending = avatarPending(key);
  const confirmed = { name: project ? target.name : target.display_name, avatar: target.avatar };
  if (AV.kind === 'agent' && target.presence?.connector === 'mcp') {
    confirmed.mcp = { provider: target.presence.provider || 'mcp', runtime: target.presence.runtime || null,
      read_all: !!target.mcp_read_all, eligible: target.role === 'senator' || target.role === 'consul' };
  }
  AV_CONFIRMED.set(key, confirmed);
  const from = pending?.save || confirmed;
  setAvatarDraft(from.name, from.avatar, from.mcp);
  $('av-image-note').textContent = avatarNote(pending);
  $('av-preview-handle').textContent = AV.kind === 'self'
    ? (target.kind === 'guest' ? 'Guest, seen by the owner and people in your shared chats' : 'Owner')
    : project ? 'Project' : '@' + target.handle;
  $('av-error').textContent = '';
  $('av-file').value = '';
  renderAvatarDialog();
}

function switchPhoneAvatar(view) {
  if (!AV.target || !$('avatar-dialog').open || !$('avatar-dialog').dataset.view) return;
  if (view === 'account') {
    AV.session++;
    AV.draft = null;
  }
  AV.mobileView = view;
  syncAvatarLayout();
  $('avatar-dialog').scrollTop = 0;
  focusPhoneAvatar(view === 'account');
}

function finishAvatarEdit() {
  if ($('avatar-dialog').dataset.view) switchPhoneAvatar('account');
  else $('avatar-dialog').close();
}

accountContent.querySelector('#av-profile').addEventListener('click', () => switchPhoneAvatar('edit'));
editHeader.querySelector('#av-back').addEventListener('click', () => switchPhoneAvatar('account'));
for (const close of [accountContent.querySelector('#av-account-close'), editHeader.querySelector('#av-edit-close')])
  close.addEventListener('click', () => $('avatar-dialog').close());
$('avatar-dialog').addEventListener('click', ev => {
  const dialog = ev.currentTarget;
  if (ev.target !== dialog || !dialog.dataset.view) return;
  const r = dialog.getBoundingClientRect();
  if (ev.clientX < r.left || ev.clientX >= r.right || ev.clientY < r.top || ev.clientY >= r.bottom) dialog.close();
});
$('avatar-dialog').addEventListener('close', () => {
  const dialog = $('avatar-dialog');
  if (dialog.open || !dialog.dataset.view) return;
  mountPhoneAvatar(false);
  delete dialog.dataset.view;
  $('avatar-form').hidden = false;
  $('av-account').hidden = true;
  dialog.setAttribute('aria-labelledby', 'avatar-dialog-title');
  AV.draft = null;
});

function startAvatarDialog(kind, target) {
  const project = kind === 'project';
  const self = kind === 'self';
  // Before the first snapshot, the phone account dialog offers sign-out without creating an avatar draft.
  const accountOnly = self && !target;
  AV.session += 1;
  AV.kind = kind;
  AV.target = target;
  AV.mobileView = 'account';
  const hideName = accountOnly || project || (self && target.kind === 'guest');
  $('avatar-dialog-title').textContent = self ? 'Your avatar' : project ? 'Project avatar' : 'Edit name & avatar';
  $('avatar-dialog').classList.toggle('is-project', project);
  $('av-name-field').hidden = hideName;
  $('av-name').disabled = hideName;
  AV.draft = null;
  syncAvatarLayout();
  $('avatar-dialog').showModal();
  if ($('avatar-dialog').dataset.view) focusPhoneAvatar();
  else if (mqPhone.matches) $('avatar-dialog-title').focus({preventScroll:true});
  else if (hideName) focusAvatarField($('av-icons'));
  else { $('av-name').focus(); $('av-name').select(); }
}

// The face the dialog previews: the agent with the draft name, or the project (its name is edited in
// Edit project), both with the draft avatar.
function avatarDraftFace() {
  const t = AV.target;
  const d = AV.draft;
  return AV.kind === 'project' ? projectFace({ id: t.id, name: t.name, avatar: draftAvatar(d) })
    : { id: t.id, kind: t.kind, handle: t.handle, role: t.role, display_name: d.name || t.display_name, avatar: draftAvatar(d) };
}

// The swatches stay in the page while the draft changes: only their checked state, tab stop and face
// update, so Space, Enter or a click on one keeps the keyboard on it (a rebuild dropped focus to the page,
// Sama's review). They are rebuilt only when the choices themselves change (a custom value of another
// opening), and then the keyboard moves to the checked one. Handlers read AV.draft when they run, so a
// swatch kept from an earlier opening edits the current draft.
function syncSwatches(group, choices, build, update) {
  const had = group.contains(document.activeElement);
  const keys = choices.map((c) => c.key).join('\n');
  const rebuilt = Array.from(group.children).map((el) => el.dataset.key).join('\n') !== keys;
  if (rebuilt) clear(group).append(...choices.map(build));
  Array.from(group.children).forEach((el, i) => {
    const on = update(el, choices[i]);
    el.setAttribute('aria-checked', String(on));
    el.tabIndex = on ? 0 : -1;
  });
  // Whatever the value, each group keeps exactly one swatch in the keyboard route.
  if (!group.querySelector('[tabindex="0"]') && group.firstElementChild) group.firstElementChild.tabIndex = 0;
  if (rebuilt && had) focusAvatarField(group);
}

function renderAvatarDialog() {
  const a = AV.target;
  const d = AV.draft;
  if (!a || !d) return;
  const draft = avatarDraftFace();
  const shape = AV.kind === 'project' ? { shape: 'square' } : {};
  const ra = $('av-readall');
  if (ra) shape.bronze = ra.getAttribute('aria-checked') !== 'true';
  clear($('av-preview-face')).append(avatar(draft, 'lg', shape));
  $('av-preview-name').textContent = draft.display_name;
  const L = MOD.av;
  const presetIcons = ['initials'].concat(Object.keys((L && L.ICONS) || {}));
  // A current icon or color outside the presets stays a choice of its own ("Custom"), so it is never
  // lost on Save and each group always has one checked, focusable swatch.
  const customIcon = AV.custom && AV.custom.icon && !presetIcons.includes(AV.custom.icon) ? AV.custom.icon : null;
  const icons = presetIcons.concat(customIcon ? [customIcon] : []).map((k) => ({ key: k, custom: k === customIcon,
    label: k === 'initials' ? 'Initials' : k === customIcon ? 'Custom icon' : k }));
  syncSwatches($('av-icons'), icons,
    (c) => h('button', { type: 'button', role: 'radio', class: 'av-swatch av-icon' + (c.custom ? ' is-custom' : ''),
      'data-key': c.key, 'data-icon': c.key, 'data-tip': c.label, 'aria-label': c.label,
      onclick: () => { if (AV.draft && !avatarSaving()) { AV.draft.icon = c.key; renderAvatarDialog(); } } }, h('span', { 'aria-hidden': 'true' })),
    (el, c) => {
      el.firstElementChild.textContent = c.key === 'initials' ? ((L && L.initials(draft.display_name, draft.handle)) || '?')
        : c.custom ? (L.spec(Object.assign({}, draft, { avatar: { icon: c.key } })).text || '?') : L.ICONS[c.key];
      return d.icon === c.key;
    });
  const palette = (L && L.PALETTE) || [];
  const customColor = AV.custom && AV.custom.color && !palette.some((c) => c.name === AV.custom.color)
    ? { name: AV.custom.color, bg: L.color(AV.custom.color), custom: true } : null;
  const colors = [{ name: 'auto', bg: null }].concat(palette, customColor && customColor.bg ? [customColor] : [])
    .map((c) => Object.assign({ key: (c.custom ? 'custom:' : '') + c.name,
      label: c.custom ? `Custom color ${c.name}` : c.bg ? c.name : 'Automatic' }, c));
  syncSwatches($('av-colors'), colors,
    (c) => {
      const b = h('button', { type: 'button', role: 'radio', class: 'av-swatch av-color' + (c.bg ? '' : ' is-auto') + (c.custom ? ' is-custom' : ''),
        'data-key': c.key, 'data-color': c.custom ? 'custom' : c.name, 'data-tip': c.label, 'aria-label': c.label,
        onclick: () => { if (AV.draft && !avatarSaving()) { AV.draft.color = c.bg ? c.name : null; renderAvatarDialog(); } } });
      if (c.bg) b.style.setProperty('--av-sw', c.bg);    // CSSOM, never a style attribute in markup
      return b;
    },
    (el, c) => (d.color || 'auto') === c.name);
  const pending = !!avatarPending();
  const saving = avatarSaving();                        // read only until the Save settles
  $('av-remove').hidden = !d.image;
  $('av-remove').disabled = pending;
  $('av-icons').classList.toggle('is-muted', !!d.image);
  for (const g of [$('av-icons'), $('av-colors')]) g.setAttribute('aria-disabled', String(saving));
  $('av-name').readOnly = saving;
  if ($('av-provider')) { $('av-provider').disabled = saving; $('av-client').readOnly = saving; }
  if ($('av-readall')) $('av-readall').disabled = saving;
  $('av-upload').disabled = pending;
  $('av-save').disabled = pending;
}

// Keyboard route (Tab never moves focus on this board): Up and Down step through the dialog's fields
// (phone title and account controls, Name, Icon, Color, picture buttons, Cancel and Save). Left and Right step inside a
// swatch group (the choice follows focus) or move between Cancel and Save.
function avatarFields() {
  const view = $('avatar-dialog').dataset.view;
  if (view === 'account') return [$('av-account-title'), ...$('av-account').querySelectorAll('button')]
    .filter(el => !el.closest('[hidden]') && !el.disabled);
  const phone = view === 'edit' ? [$('av-back'), $('av-edit-close')] : mqPhone.matches ? [$('avatar-dialog-title')] : [];
  return [...phone, $('av-guest-api'), $('av-name'), ...$('av-mcp').querySelectorAll('select:not([aria-hidden="true"]),.select-trigger:not([aria-hidden="true"]),input,#av-readall'),
    $('av-icons'), $('av-colors'), $('av-upload'), $('av-remove'),
    $('avatar-form').querySelector('[data-close]'), $('av-save')].filter((el) => !el.closest('[hidden]') && !el.disabled);
}

function focusAvatarField(el) {
  const target = el.getAttribute('role') === 'radiogroup' ? el.querySelector('[tabindex="0"]') : el;
  if (target) target.focus();
}

$('avatar-dialog').addEventListener('keydown', (ev) => {
  if (ev.altKey || ev.ctrlKey || ev.metaKey || ev.isComposing) return;
  const fields = avatarFields();
  const group = ev.target.closest('[role="radiogroup"]');
  const here = group || ev.target;
  const at = fields.indexOf(here);
  if (at === -1) return;
  if (ev.key === 'ArrowDown' || ev.key === 'ArrowUp') {
    const next = fields[at + (ev.key === 'ArrowDown' ? 1 : -1)];
    ev.preventDefault();
    if (next) focusAvatarField(next);
  } else if (group && (ev.key === 'ArrowRight' || ev.key === 'ArrowLeft')) {
    ev.preventDefault();
    const items = Array.from(group.querySelectorAll('[role="radio"]'));
    const i = Math.max(0, items.indexOf(ev.target));
    items[(i + (ev.key === 'ArrowRight' ? 1 : -1) + items.length) % items.length].click();
    const now = group.querySelector('[aria-checked="true"]');
    if (now) now.focus();
  } else if (!group && ev.target.tagName === 'BUTTON' && (ev.key === 'ArrowRight' || ev.key === 'ArrowLeft')) {
    const next = fields[at + (ev.key === 'ArrowRight' ? 1 : -1)];
    if (next && next.tagName === 'BUTTON') { ev.preventDefault(); next.focus(); }
  }
});

$('av-name').addEventListener('input', () => { if (AV.draft) { AV.draft.name = $('av-name').value; renderAvatarDialog(); } });
$('av-upload').addEventListener('click', () => $('av-file').click());
$('av-remove').addEventListener('click', () => { if (AV.draft) { AV.draft.image = null; renderAvatarDialog(); } });

$('av-file').addEventListener('change', async () => {
  const file = $('av-file').files && $('av-file').files[0];
  $('av-file').value = '';
  if (!file || !AV.target || avatarPending()) return;
  const problem = B.avatarFileProblem(file);
  $('av-error').textContent = problem;
  if (problem) return;                                  // nothing is sent
  const a = AV.target;
  const project = AV.kind === 'project';
  const key = avatarKey(AV.kind, a.id);
  const session = AV.session;
  const mine = () => session === AV.session;            // still the opening this upload started from
  const here = () => !!AV.target && avatarKey(AV.kind, AV.target.id) === key;   // this opening or a later one for the same target
  // The keyboard came from Upload image (the file chooser hands focus back to it); it is disabled until
  // the upload settles, which drops focus to the page, so it gets it back then.
  const back = document.activeElement === $('av-upload');
  setAvatarPending(key, 'upload', true);                // Save waits for it (see AV_PENDING)
  $('av-image-note').textContent = 'Uploading…';
  renderAvatarDialog();
  try {
    const url = AV.kind === 'self' ? '/api/v1/me/avatar' : `/api/v1/admin/${project ? 'projects' : 'principals'}/${a.id}/avatar`;
    const r = await api('POST', url, file,
      { 'Content-Type': file.type });
    const av = r.avatar && typeof r.avatar === 'object' ? r.avatar
      : Object.assign({}, draftAvatar(avatarParts(avatarConfirmed(key, a).avatar)) || {}, { image: r.url });
    setAvatarPending(key, 'upload', false);
    confirmAvatar(key, { avatar: av });                 // the server set the picture: the new baseline
    // Live now; the principal or project event confirms it.
    if (project) applyProjectUpdate(a.id, { avatar: av });
    else applyPersonUpdate(a.id, { avatar: av });
    if (here() && AV.draft) {                           // only the picture: the icon and color stay the draft's
      AV.draft.image = avatarParts(av).image;
      $('av-image-note').textContent = 'Picture updated.';
    }
  } catch (e) {
    setAvatarPending(key, 'upload', false);
    const why = e.status === 413 ? 'That image is too large for the server.' : `Upload failed: ${e.message}`;
    if (here() && $('avatar-dialog').open && $('avatar-dialog').dataset.view !== 'account') {
      $('av-error').textContent = why;
      $('av-image-note').textContent = AV_NOTE;
    } else toast(why, 'bad');                            // closed meanwhile: still said
  } finally {
    setAvatarPending(key, 'upload', false);
    if (here()) renderAvatarDialog();
    const ae = document.activeElement;
    if (mine() && back && (!ae || ae === document.body || ae === $('avatar-dialog'))) $('av-upload').focus();
  }
});

$('avatar-form').addEventListener('submit', async (ev) => {
  ev.preventDefault();
  const a = AV.target;
  const d = AV.draft;
  const project = AV.kind === 'project';
  // Enter in the name field submits too: never while a picture uploads (its draft lacks it) or a Save of
  // the same target is still in flight (see AV_PENDING).
  if (!a || !d || avatarPending()) return;
  const name = project ? a.name : (d.name || '').trim();
  if (!name) { $('av-error').textContent = 'Give the agent a name.'; $('av-name').focus(); return; }
  const key = avatarKey(AV.kind, a.id);
  // Compared with what the server last confirmed (AV_CONFIRMED), not with the object captured at open time.
  const base = avatarConfirmed(key, { name: project ? a.name : a.display_name, avatar: a.avatar });
  const body = {};
  if (!project && !(AV.kind === 'self' && a.kind === 'guest') && name !== base.name) body.display_name = name;
  const next = draftAvatar(d);
  if (JSON.stringify(next) !== JSON.stringify(draftAvatar(avatarParts(base.avatar)))) body.avatar = next;
  const ra = $('av-readall');
  const mcp = base.mcp && { provider: $('av-provider').value, runtime: $('av-client').value.trim() || null,
    read_all: ra ? ra.getAttribute('aria-checked') === 'true' : !!base.mcp.read_all, eligible: !!base.mcp.eligible };
  if (mcp) {
    for (const key of ['provider', 'runtime']) if (mcp[key] !== base.mcp[key]) body[key] = mcp[key];
    if (mcp.read_all !== !!base.mcp.read_all) body.mcp_read_all = mcp.read_all;
  }
  if (!Object.keys(body).length) { finishAvatarEdit(); return; }
  const session = AV.session;
  const mine = () => session === AV.session;            // a later opening (another agent) is left alone
  const later = () => !mine() && !!AV.target && avatarKey(AV.kind, AV.target.id) === key;   // reopened meanwhile
  const saving = { name, avatar: 'avatar' in body ? next : base.avatar, mcp };
  setAvatarPending(key, 'save', saving);
  $('av-image-note').textContent = 'Saving…';
  renderAvatarDialog();
  try {
    let saved = saving.avatar;
    if (project) {
      const r = await api('PATCH', `/api/v1/projects/${a.id}`, body);    // the avatar only: owner-only on the server
      if (r && r.project) saved = r.project.avatar;
      setAvatarPending(key, 'save', null);
      confirmAvatar(key, { avatar: saved });
      applyProjectUpdate(a.id, { avatar: saved });
      toast(`Saved the ${name} avatar.`);
    } else {
      if (AV.kind === 'self') {
        const patch = {};
        if ('display_name' in body) patch.display_name = name;
        const before = avatarParts(base.avatar);
        for (const field of ['icon', 'color']) {
          if (before[field] !== d[field]) patch[field] = next?.[field] ?? null;
        }
        if (before.image && !d.image) patch.image = null;
        const result = await api('PATCH', '/api/v1/me/avatar', patch);
        saved = result.avatar;
      } else await api('PATCH', `/api/v1/admin/principals/${a.id}`, body);
      setAvatarPending(key, 'save', null);
      confirmAvatar(key, { name, avatar: saved, mcp });
      if (mcp) {
        const presence = agentById(a.id)?.presence;
        if (presence) for (const key of ['provider', 'runtime']) if (key in body) presence[key] = body[key];
        if ('mcp_read_all' in body && agentById(a.id)) {
          agentById(a.id).mcp_read_all = body.mcp_read_all;
          const own = new Set(S.board?.read_own_ids || []);
          if (body.mcp_read_all) own.delete(a.id); else own.add(a.id);
          if (S.board) S.board.read_own_ids = [...own];
        }
        schedule({ board: true });
      }
      applyPersonUpdate(a.id, Object.assign({}, body.display_name ? { display_name: name } : {}, 'avatar' in body ? { avatar: saved } : {}));
      toast(`Saved ${name}.`);
    }
    if (mine()) finishAvatarEdit();
    else if (later() && AV.draft) {                     // the reopened editor starts from what was saved
      setAvatarDraft(name, saved, mcp);
      $('av-image-note').textContent = AV_NOTE;
    }
  } catch (e) {
    setAvatarPending(key, 'save', null);
    if (later() && AV.draft) {                          // it never saved: back to the avatar before it
      const was = avatarConfirmed(key, base);
      setAvatarDraft(was.name, was.avatar, was.mcp);
    }
    if ((mine() || later()) && $('avatar-dialog').open && $('avatar-dialog').dataset.view !== 'account') {
      $('av-error').textContent = `Could not save: ${e.message}`;
      $('av-image-note').textContent = AV_NOTE;
    } else toast(`Could not save ${name}: ${e.message}`, 'bad');      // closed meanwhile: still said
  } finally {
    setAvatarPending(key, 'save', null);
    if (mine() || later()) renderAvatarDialog();
  }
});

function showHostMenu(ev, host) {
  const menu = $('host-menu');
  S.menuHost = host;
  menu.querySelector('[data-act="clear"]').hidden = !(host.display_name && host.display_name !== host.host);
  menu.hidden = false;
  const r = ev.rect;
  const fromKeys = ev.type === 'keydown' || !ev.clientX;     // keyboard: anchor to the card, not the pointer
  const x = fromKeys ? r.left + 12 : ev.clientX;
  const y = fromKeys ? r.top + 24 : ev.clientY;
  const w = menu.offsetWidth; const hgt = menu.offsetHeight;
  menu.style.left = Math.max(8, Math.min(x, window.innerWidth - w - 8)) + 'px';
  menu.style.top = Math.max(8, Math.min(y, window.innerHeight - hgt - 8)) + 'px';
  menu.querySelector('button:not([hidden])').focus();
}

function hideHostMenu(restoreFocus) {
  const menu = $('host-menu');
  if (menu.hidden) return;
  menu.hidden = true;
  if (restoreFocus && S.menuHost) {
    const card = document.querySelector(`.rail-card[data-host="${CSS.escape(S.menuHost.host)}"]`);
    if (card) card.focus();
  }
}

$('host-menu').addEventListener('click', (ev) => {
  const b = ev.target.closest('button[data-act]');
  if (!b || !S.menuHost) return;
  const host = S.menuHost;
  closeHostMenu(false);
  if (b.dataset.act === 'rename') openHostDialog(host);
  else if (b.dataset.act === 'clear') saveHostAlias(host.host, null);
  else if (b.dataset.act === 'details') {
    if (!S.view.expandedMachineIds.includes(host.host)) toggleIn(S.view.expandedMachineIds, host.host);
    renderAgents();
  }
});
$('host-menu').addEventListener('keydown', (ev) => {
  const items = Array.from($('host-menu').querySelectorAll('button:not([hidden])'));
  const i = items.indexOf(document.activeElement);
  if (ev.key === 'Escape') { ev.preventDefault(); closeHostMenu(true); }
  else if (ev.key === 'ArrowDown') { ev.preventDefault(); items[(i + 1) % items.length].focus(); }
  else if (ev.key === 'ArrowUp') { ev.preventDefault(); items[(i - 1 + items.length) % items.length].focus(); }
  else if (ev.key === 'Tab') closeHostMenu(false);
});

let editingHost = null;
function editHost(host) {
  editingHost = host;
  $('host-dialog-host').textContent = `Host name: ${host.host}`;
  $('host-alias').value = host.display_name && host.display_name !== host.host ? host.display_name : '';
  $('host-error').textContent = '';
  $('host-dialog').showModal();
  $('host-alias').focus();
}

async function submitHostAlias(host, name) {
  try {
    await api('PUT', `/api/v1/admin/hosts/${encodeURIComponent(host)}`, { display_name: name && name.trim() ? name.trim() : null });
    schedule({ board: true });
    return true;
  } catch (e) {
    if ($('host-dialog').open) $('host-error').textContent = e.message; else alertDialog('host', e);
    return false;
  }
}

$('host-form').addEventListener('submit', async (ev) => {
  ev.preventDefault();
  if (!editingHost) return;
  if (await saveHostAlias(editingHost.host, $('host-alias').value)) $('host-dialog').close();
});
