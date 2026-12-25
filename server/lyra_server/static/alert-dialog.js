// Questions and error notices inside the page (Task #453), in place of the browser's own confirm and alert boxes.
// The system draws those: they pull a full-screen window back to normal size, ignore the theme and freeze the page.
//
// app.js opens this file through confirmDialog(key, who) and alertDialog(key, error, who); every wording is below.
// A question resolves true only for its answer button. Cancel, Escape, a press outside, signing out, asking the same
// question twice and a file that did not load all mean no. An error that can't open here shows as a toast.
// Questions open one after another, in the order they were asked. That also holds for those asked while this file was
// still loading; until it is there, Escape and leaving the view cancel them (openPanel in app.js).
(function (root) {
  'use strict';
  const doc = root.document;

  // {} is what the question is about, and `unnamed` is the title when that has no name. A `danger` question is hard to
  // undo: its answer is red and the keyboard starts on the way out, so a stray Enter changes nothing. `no` replaces
  // "Cancel" where that word could mean either button.
  const QUESTIONS = {
    'compact': { yes: 'Compact', title: "Compact {}'s context?",
      text: "After the current turn, the conversation so far is replaced by a summary. This can't be undone." },
    'retry': { yes: 'Retry', title: 'Retry delivery?',
      text: 'The agent may have received it already; it will be marked as a retry.' },
    'missing-files': { yes: 'Remove', title: 'Remove missing files?', text: '{} will be removed from this draft.' },
    'remove-file': { danger: true, yes: 'Remove', title: 'Remove {}?',
      text: "Nobody can open it any more. The message stays. Server backups keep a copy until they expire." },
    'clear-saved': { danger: true, yes: 'Clear saved data', title: "Clear {}'s saved data?", unnamed: "Clear this widget's saved data?",
      text: "Everything the widget saved in this browser is deleted, and it starts again. This can't be undone." },
    'revoke': { danger: true, yes: 'Revoke', title: 'Revoke {}?', text: 'Its waiting messages will fail.' },
    'discard-comment': { danger: true, yes: 'Discard', no: 'Keep writing', title: 'Discard this unsent comment?' },
    'cancel-invite': { danger: true, yes: 'Cancel invite', no: 'Keep invite', title: 'Cancel the invite for {}?',
      unnamed: 'Cancel this invite?', text: 'The code will stop working.' },
    'disable-guest': { danger: true, yes: 'Disable guest', title: 'Disable {}?', text: 'Their guest sessions will end.' },
    'dismiss-consul': { danger: true, yes: 'Dismiss', title: 'Dismiss {} as Consul?', text: 'They keep Senator standing.' },
    'remove-senator': { danger: true, yes: 'Remove', title: 'Remove Senator standing from {}?',
      text: 'They keep their conversations but lose read access to the others.' },
    'delete-server': { danger: true, yes: 'Delete', title: 'Delete {}?', text: 'It leaves the map and the list.' },
    // The Senate's cleanup actions, by their own names. The two that lose nothing never ask.
    'prune_events': { danger: true, yes: 'Prune events', title: 'Delete server events older than 7 days?',
      text: 'Live clients that are far behind will do a full reload.' },
    'prune_backups': { danger: true, yes: 'Prune backups', title: 'Delete all but the 5 newest backups?' },
    'all': { danger: true, yes: 'Run full cleanup', title: 'Run every cleanup step?',
      text: 'It removes orphaned uploads, prunes events older than 7 days, keeps the 5 newest backups and compacts the WAL.' },
  };

  // The title over an error. The text under it is the reason the server or the browser gave.
  const FAILED = {
    'remove-file': "Couldn't remove {}",
    'revoke': "Couldn't revoke {}",
    'readmit': "Couldn't re-admit {}",
    'hold': "Couldn't change delivery for {}",
    'pin': "Couldn't change the pin",
    'retry': "Couldn't retry delivery",
    'host': "Couldn't save the machine name",
    'task': 'Couldn\'t update "{}"',
  };

  const EARLY_MS = 400;
  const queue = [];                                    // one dialog at a time; the others wait their turn
  let showing = null;

  // who: an agent or anything else with an id and a display_name, or just a name. The id tells two targets with the same
  // name apart, so that both are asked about. error: an error notice instead of the question.
  root.LyraAlertDialog = (key, who, error) => {
    const q = error ? { yes: 'OK', title: FAILED[key], text: error.message } : { no: 'Cancel', ...QUESTIONS[key] };
    const name = typeof who === 'object' ? who?.display_name : who;
    const fill = (text) => (text || '').replace('{}', () => name);
    const item = { ...q, id: who?.id ?? who, title: fill(name ? q.title : q.unnamed || q.title), text: error ? q.text : fill(q.text) };
    const same = (other) => other && ['title', 'text', 'id'].every((k) => other[k] === item[k]);
    if (same(showing) || queue.some(same)) return Promise.resolve(false);
    return new Promise((resolve) => {
      item.resolve = resolve;
      queue.push(item);
      next();
    });
  };

  function next() {
    if (showing || !queue.length) return;
    showing = queue.shift();
    if (doc.getElementById('main').hidden) finish(false);                    // signed out meanwhile
    else show(showing);
  }

  function finish(answer) {
    const item = showing;
    showing = null;
    item.resolve(answer);
    next();
  }

  // The page keeps updating behind the dialog, so the control that opened it may have been drawn again meanwhile. Its
  // copy has the same focus key, or else the same name in the same box: the nearest one with an id, such as an agent's
  // details or a message. If two fit, neither gets the focus.
  function copyFinder(el) {
    const name = (b) => b.getAttribute('aria-label') || b.textContent;
    const by = (node, attr) => `[${attr}="${root.CSS.escape(node.getAttribute(attr))}"]`;
    const keyed = el.hasAttribute('data-focus'), was = name(el);
    let where = keyed ? by(el, 'data-focus') : '';
    for (let box = el.parentElement; box && !where; box = box.parentElement) {
      const id = box.getAttributeNames().find((attr) => /(^|-)id$/.test(attr));
      if (id) where = by(box, id) + ' ' + el.localName;
    }
    return () => {
      const found = !where || !keyed && !was ? []
        : [...doc.querySelectorAll(where)].filter((b) => b.getClientRects().length && (keyed || name(b) === was));
      return found.length === 1 ? found[0] : null;
    };
  }

  function show(item) {
    const back = doc.activeElement || doc.body, copy = copyFinder(back);
    const button = (label, cls, answer) => h('button', { type: 'button', class: cls + ' ctl-face',
      onclick: (ev) => { if (!early(ev)) close(answer); } }, label);
    const yes = button(item.yes, item.danger ? 'danger' : 'primary', true);
    const buttons = item.no ? [button(item.no, 'ghost', false), yes] : [yes];
    const first = item.danger ? buttons[0] : yes;
    first.autofocus = true;
    const dlg = h('dialog', { class: 'sheet alert-dialog', role: 'alertdialog', 'aria-labelledby': 'alert-dialog-title',
      'aria-describedby': item.text ? 'alert-dialog-text' : null },
    h('div', { class: 'sheet-form' },
      h('h2', { id: 'alert-dialog-title', class: 'pane-title', text: item.title }),
      item.text ? h('p', { id: 'alert-dialog-text', text: item.text }) : null,
      h('div', { class: 'sheet-actions' }, buttons)));

    // The second half of a double-click arrives where the trigger was a moment ago. It must not answer. A click made
    // with the keyboard or by a script has no detail.
    const opened = root.performance.now();
    const early = (ev) => ev.detail > 0 && ev.timeStamp - opened < EARLY_MS;

    // Captured at the window: while the question is open, no other layer of the page acts on a key. The exception is a
    // panel that was still loading and has opened above the question meanwhile: until it closes, the keys are its own.
    const below = [...doc.querySelectorAll('dialog[open]')];
    const onKey = (ev) => {
      if ([...doc.querySelectorAll('dialog[open]')].some((d) => d !== dlg && !below.includes(d))) return;
      ev.stopPropagation();
      const plain = !ev.altKey && !ev.ctrlKey && !ev.metaKey;
      const step = { ArrowLeft: -1, ArrowUp: -1, ArrowRight: 1, ArrowDown: 1, Tab: ev.shiftKey ? -1 : 1 }[ev.key];
      if (plain && ev.key === 'Escape') {
        ev.preventDefault();
        close(false);
      } else if (plain && step) {
        ev.preventDefault();
        const at = buttons.indexOf(doc.activeElement);
        (at < 0 ? first : buttons[(at + step + buttons.length) % buttons.length]).focus();
      } else if (ev.repeat && (ev.key === 'Enter' || ev.key === ' ')) {
        ev.preventDefault();                           // still held from the press that opened the question
      }
    };

    // A press that starts on the text and slides off the dialog is not a press outside.
    const outside = (ev) => {
      const r = dlg.getBoundingClientRect();
      return ev.target === dlg && (ev.clientX < r.left || ev.clientX > r.right || ev.clientY < r.top || ev.clientY > r.bottom);
    };
    let pressed = false;
    dlg.addEventListener('pointerdown', (ev) => { pressed = outside(ev); });
    dlg.addEventListener('click', (ev) => { if (pressed && outside(ev) && !early(ev)) close(false); });
    dlg.addEventListener('close', () => close(false));       // the page closed it: signing out, or Back on Android

    function close(answer) {
      if (showing !== item) return;
      root.removeEventListener('keydown', onKey, true);
      dlg.close();                                     // the browser gives focus back to the control that opened it
      dlg.remove();
      if (!back.isConnected) copy()?.focus({ preventScroll: true });
      else if (/^(input|textarea)$/.test(back.localName) && root.getSelection().anchorNode !== back.parentNode) {
        // Chrome leaves the text cursor where a press in the question put it, and typing would go nowhere: enter the field again.
        back.blur();
        back.focus({ preventScroll: true });
      }
      finish(answer);
    }

    root.addEventListener('keydown', onKey, true);
    doc.body.append(dlg);
    dlg.showModal();
  }
})(window);
