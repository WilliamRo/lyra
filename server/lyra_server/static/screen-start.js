// Load the picker and its dropdown helper only for a manual request.
(function () {
  'use strict';
  const agentName = a => a.display_name || 'Agent';
  window.LyraScreenStart = function (options, preferred, start) {
    if (!options.length) return toast('No Senator or Consul is available.');
    const select = h('select', { 'aria-label': 'Guide' },
      options.map(a => h('option', { value: a.id, selected: a.id === preferred?.id, text: agentName(a) })));
    const dialog = h('dialog', { class: 'sheet screen-start', 'aria-label': 'Share this tab' },
      h('h2', { text: 'Share this tab' }), select,
      h('p', { text: 'Your guide can open pages, see page IDs and suggest drafts in this tab. Your typing stays private. Only you can send.' }),
      h('div', {}, h('button', { type: 'button', class: 'ctl-face', text: 'Cancel', onclick: () => dialog.close() }),
        h('button', { type: 'button', class: 'primary solid ctl-face', text: 'Start for 30 min', onclick() {
          dialog.close();
          start(Number(select.value));
        } })));
    document.body.append(dialog);
    dialog.addEventListener('close', () => dialog.remove(), { once: true });
    dialog.showModal();
  };
})();
