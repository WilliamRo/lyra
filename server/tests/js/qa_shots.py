# =============================================================================
# qa_shots.py: Visual QA screenshots of the real wired board (seeded server).
# Drives the UI into each state through DOM clicks (and real hover through the
# DevTools input domain), then captures the viewport.
#   desktop: 1440x900          mobile: 390x844, DPR 2, touch
#   themes: light and dark via prefers-color-scheme (the board follows the system)
# Used by test_board_e2e.py; set LYRA_QA_SHOTS=<dir> to keep the files.
# =============================================================================

import json
import os
import time

# 1. Small JS helpers evaluated in the page (DOM events only, no app internals).
HELPERS = r"""
window.__qa = window.__qa || {
  q: (s) => document.querySelector(s),
  qa: (s) => Array.from(document.querySelectorAll(s)),
  row(title) {
    return this.qa('.conv-row').find((r) => !r.closest('[hidden]') &&
      (() => { const t = r.querySelector('.conv-title span'); return t && t.textContent === title; })());
  },
  open(title) {
    const reveal = () => {
      for (let i = 0; i < 6; i++) {              // task chats sit under their (collapsed) project
        const b = document.querySelector('.conv-expand[aria-expanded="false"]');
        if (!b) break;
        b.click();
      }
      const team = document.querySelector('.conv-group[data-group="team"] .conv-group-toggle[aria-expanded="false"]');
      if (!this.row(title) && team) team.click();
    };
    reveal();
    let r = this.row(title);
    if (!r) {
      const alt = document.querySelector('.conv-seg .seg-btn[aria-checked="false"]');
      if (alt) { alt.click(); reveal(); r = this.row(title); }
    }
    if (r) r.querySelector('.conv-main').click();
    return !!r;
  },
  tab(name) { this.q(`[data-tab="${name}"]`).click(); return true; },
  group(mode) { this.q(`.seg-btn[data-group="${mode}"]`).click(); return true; },
  closeDialogs() { this.qa('dialog[open]').forEach((d) => d.close()); return true; },
  bottom() { const m = document.getElementById('messages'); m.scrollTop = m.scrollHeight; return true; },
  plain() { return this.qa('#messages .msg:not(.live)'); },
  search(text) {
    const i = document.getElementById('ts-input'); i.value = text;
    i.dispatchEvent(new Event('input', { bubbles: true })); return true;
  },
  quick(text) {
    const i = document.getElementById('qs-input'); i.value = text;
    i.dispatchEvent(new Event('input', { bubbles: true })); return true;
  },
};
true;
"""


def _ready(c, expr, timeout=10):
  c.wait_for(expr, timeout=timeout)
  time.sleep(0.35)          # let layout, fonts, images and KaTeX settle before the capture


def _shot(c, outdir, name):
  path = os.path.join(outdir, name + '.png')
  c.screenshot(path)
  return path


def _hover(c, selector):
  r = c.eval(f"(() => {{ const r = document.querySelector({json.dumps(selector)}).getBoundingClientRect();"
             " return [r.left + r.width / 2, r.top + r.height / 2]; })()")
  c.send('Input.dispatchMouseEvent', {'type': 'mouseMoved', 'x': r[0], 'y': r[1]})


def _start(c, base):
  c.navigate(base + '/')
  c.eval(HELPERS)
  _ready(c, "document.querySelectorAll('.conv-row').length >= 5 && document.querySelectorAll('#roster .agent').length >= 6")


def desktop(c, base, outdir, theme):
  shots = []
  sfx = '-' + theme
  light = theme == 'light'
  _start(c, base)
  # i. Chats: the live agent bubble under Dario's thread, receipts on the owner's messages.
  c.eval("__qa.open('Dario')")
  _ready(c, "!!document.querySelector('#messages .msg.live .work-bullet') && !!document.querySelector('#messages .katex')")
  c.eval("__qa.bottom()")
  shots.append(_shot(c, outdir, 'desktop-chats-live' + sfx))
  # ii. Needs you: Kimi waiting for input.
  c.eval("__qa.q('#needs .needs-item[data-kind=\"input\"]').click()")
  _ready(c, "!!document.querySelector('#messages .msg.live.is-input_required')")
  shots.append(_shot(c, outdir, 'desktop-needs-input' + sfx))
  # iii. Pools by provider with the long duplicated label, and the held Claude queue.
  c.eval("__qa.group('provider')")
  _ready(c, "document.querySelectorAll('.provider-section').length >= 4")
  c.eval("document.getElementById('roster').scrollTop = 0")
  _ready(c, "document.querySelectorAll('.qbar').length >= 4")
  shots.append(_shot(c, outdir, 'desktop-pools-quota' + sfx))
  c.eval("__qa.qa('.rail-card[data-pool-id]').find((x) => x.textContent.includes('Google AI Ultra')).click()")
  _ready(c, "!!document.querySelector('.rail-details .kv')")
  c.eval("""(() => { const g = __qa.qa('.provider-section').find((s) => s.dataset.provider === 'google');
    g.scrollIntoView({ block: 'start' }); return true; })()""")
  c.eval("__qa.open('Claude')")
  _ready(c, "!!document.querySelector('#messages .receipt[data-kind=\"cancelled\"]')")
  shots.append(_shot(c, outdir, 'desktop-pools-queue' + sfx))
  c.eval("__qa.group('machine')")
  # iv. Delivery details for an answered message.
  c.eval("__qa.open('Dario')")
  _ready(c, "!!document.querySelector('#messages .msg.mine .receipt[data-kind=\"replied\"]')")
  c.eval("__qa.qa('#messages .receipt[data-kind=\"replied\"] .rc-btn').find((b) => b.textContent === 'Details').click()")
  _ready(c, "document.querySelectorAll('#lifecycle-body .dur-row').length === 5")
  shots.append(_shot(c, outdir, 'desktop-details' + sfx))
  c.eval("__qa.closeDialogs()")
  # v. Right-click menu on a machine card (agents scrolled to the top).
  c.eval("document.getElementById('roster').scrollTop = 0")
  _ready(c, "true")         # let the scroll event fire first: scrolling the roster closes the menu by design
  c.eval("""(() => { const card = __qa.qa('.rail-card[data-host]').find((x) => x.textContent.includes('Lab Mac mini'));
    const r = card.getBoundingClientRect();
    card.dispatchEvent(new MouseEvent('contextmenu', { bubbles: true, cancelable: true, clientX: r.left + 40, clientY: r.top + 30 }));
    return true; })()""")
  _ready(c, "!document.getElementById('host-menu').hidden")
  shots.append(_shot(c, outdir, 'desktop-host-menu' + sfx))
  c.eval("document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }))")
  # v b. Conversation groups: DM Between Agents expanded with its pager; the Direct Message menu.
  c.eval("__qa.q('.conv-group[data-group=\"team\"] .conv-group-toggle').click()")
  _ready(c, "!!document.querySelector('.conv-group[data-group=\"team\"] .pager')")
  shots.append(_shot(c, outdir, 'desktop-conv-groups' + sfx))
  c.eval("""(() => { const r = __qa.row('Gem').querySelector('.conv-main'); const b = r.getBoundingClientRect();
    r.dispatchEvent(new MouseEvent('contextmenu', { bubbles: true, cancelable: true, clientX: b.left + 120, clientY: b.top + 20 }));
    return true; })()""")
  _ready(c, "!document.getElementById('conv-menu').hidden")
  shots.append(_shot(c, outdir, 'desktop-conv-menu' + sfx))
  c.eval("document.body.dispatchEvent(new PointerEvent('pointerdown', { bubbles: true }));"     # outside press closes it
         " __qa.q('.conv-group[data-group=\"team\"] .conv-group-toggle').click()")
  # vi. Composer: hover the paperclip so its tooltip shows.
  c.eval("__qa.bottom()")
  _hover(c, '#compose-attach')
  _ready(c, "getComputedStyle(document.getElementById('compose-attach-tip'), '::after').opacity === '1'")
  shots.append(_shot(c, outdir, 'desktop-composer-attach' + sfx))
  c.send('Input.dispatchMouseEvent', {'type': 'mouseMoved', 'x': 5, 'y': 880})
  # vii. Projects with every task state.
  c.eval("__qa.tab('projects')")
  _ready(c, "document.querySelectorAll('.proj-card').length === 2")
  c.eval("__qa.qa('.proj-card').find((x) => x.textContent.includes('Route audit')).click()")
  _ready(c, "document.querySelectorAll('.task').length === 6")
  shots.append(_shot(c, outdir, 'desktop-projects' + sfx))
  # viii. Senate: Consul and invites, then pools and server storage.
  c.eval("__qa.tab('senate')")
  _ready(c, "!!document.querySelector('#senate-status.has-consul') && !!document.querySelector('#storage .storage-used')")
  shots.append(_shot(c, outdir, 'desktop-senate' + sfx))
  c.eval("document.getElementById('pools-title').scrollIntoView({ block: 'start' })")
  _ready(c, "true")
  shots.append(_shot(c, outdir, 'desktop-senate-pools' + sfx))
  c.eval("document.getElementById('storage-title').scrollIntoView({ block: 'start' })")
  _ready(c, "true")
  shots.append(_shot(c, outdir, 'desktop-storage' + sfx))
  # ix. Sidebar collapsed (H) on the chats view.
  c.eval("__qa.tab('chats'); __qa.open('Dario'); document.dispatchEvent(new KeyboardEvent('keydown', { key: 'h', bubbles: true }))")
  _ready(c, "document.getElementById('layout').classList.contains('sidebar-collapsed') && !!document.querySelector('#messages .msg.live')")
  c.eval("__qa.bottom()")
  shots.append(_shot(c, outdir, 'desktop-sidebar-collapsed' + sfx))
  c.eval("document.dispatchEvent(new KeyboardEvent('keydown', { key: 'h', bubbles: true }))")
  # x. Wave 2: bubble typography, an open question card, a group chat with the @mention list, agent
  #    control and the Servers map.
  c.eval("__qa.tab('chats'); __qa.open('Codex')")
  _ready(c, "document.querySelectorAll('#messages .md-q').length >= 2 && !!document.querySelector('#messages .md-h1')")
  c.eval("document.querySelector('#messages .md-h1').scrollIntoView({ block: 'start' })")
  shots.append(_shot(c, outdir, 'desktop-typography' + sfx))
  c.eval("""(() => { const card = document.querySelector('#messages .md-q.is-active');
    [...card.querySelectorAll('.md-q-opt')].find((b) => b.textContent === 'release/2.1').click();
    [...card.querySelectorAll('.md-q-opt')].find((b) => b.textContent === 'Lint').click();
    return __qa.bottom(); })()""")
  shots.append(_shot(c, outdir, 'desktop-question-card' + sfx))
  c.eval("__qa.open('CSP style-src-attr')")
  _ready(c, "!!document.querySelector('#conv-header .tag-group') && !!document.querySelector('#messages .dlv')")
  c.eval("""(() => { const b = document.getElementById('compose-body'); b.focus(); b.value = 'Thanks @';
    b.setSelectionRange(8, 8); b.dispatchEvent(new Event('input', { bubbles: true })); return true; })()""")
  _ready(c, "!document.getElementById('mention-list').hidden")
  shots.append(_shot(c, outdir, 'desktop-group-chat' + sfx))
  c.eval("""(() => { const b = document.getElementById('compose-body'); b.value = '';
    b.dispatchEvent(new Event('input', { bubbles: true })); b.blur(); return true; })()""")
  c.eval("__qa.tab('senate')")
  _ready(c, "!document.getElementById('senate-tab-servers').hidden")
  c.eval("document.getElementById('senate-tab-governance').click(); document.getElementById('control-title').scrollIntoView({ block: 'start' })")
  _ready(c, "document.querySelectorAll('#senate-control .control-row').length >= 7")
  shots.append(_shot(c, outdir, 'desktop-agent-control' + sfx))
  c.eval("document.getElementById('senate-tab-servers').click()")
  _ready(c, "document.querySelectorAll('.wmap-pin').length === 5")
  c.eval("document.querySelector('.wmap-pin[aria-label^=\"Aurora edge\"]').click(); document.getElementById('pane-senate').scrollTop = 0")
  _ready(c, "!!document.querySelector('.server-row.is-selected')")
  shots.append(_shot(c, outdir, 'desktop-servers' + sfx))
  c.eval("document.getElementById('senate-tab-governance').click(); __qa.tab('chats')")
  # xi. Stage 4F: Kimi's 40-message thread opens on the newest 25 (#id chips, a reply quote), then the
  #     start of the history, a jump with Back to latest, Search chat, and messages in the switcher.
  shots += stage4f_desktop(c, outdir, sfx)
  shots += stage5a_desktop(c, outdir, sfx)
  shots += stage5e_desktop(c, outdir, sfx)
  shots += stage5f_desktop(c, outdir, sfx)
  if light:
    c.eval("document.dispatchEvent(new KeyboardEvent('keydown', { key: 'k', ctrlKey: true, bubbles: true }))")
    _ready(c, "document.getElementById('qs-dialog').open")
    c.eval("""(() => { const i = document.getElementById('qs-input'); i.value = 'ki';
      i.dispatchEvent(new Event('input', { bubbles: true })); return true; })()""")
    _ready(c, "document.querySelectorAll('#qs-list .qs-item').length > 0")
    shots.append(_shot(c, outdir, 'desktop-quick-switcher' + sfx))
    c.eval("__qa.closeDialogs(); __qa.open('Dario')")
    _ready(c, "!!document.querySelector('#messages .image-strip img')")
    c.eval("document.querySelector('#messages .image-strip img').click()")
    _ready(c, "document.getElementById('imgpop-dialog').open")
    shots.append(_shot(c, outdir, 'desktop-imgpop' + sfx))
    c.eval("__qa.closeDialogs(); fetch('/__qa/drop-sse')")
    _ready(c, "!document.getElementById('conn-banner').hidden && document.getElementById('conn-text').textContent.includes('Reconnecting')")
    shots.append(_shot(c, outdir, 'desktop-reconnect-banner' + sfx))
  return shots


def _fresh_kimi(c):
  # Leave Kimi at its live tail, scrolled to the end, so the warm reopen shows the newest 25 there.
  if c.eval("document.getElementById('conv-header').textContent.includes('Kimi')"):
    if not c.eval("document.getElementById('latest-pill').hidden"):
      c.eval("document.getElementById('latest-pill').click()")
      _ready(c, "document.getElementById('latest-pill').hidden && __qa.plain().length >= 5")
    c.eval("__qa.bottom()")
    time.sleep(0.15)
  c.eval("__qa.open('Claude')")
  _ready(c, "document.getElementById('conv-header').textContent.includes('Claude')")
  c.eval("__qa.open('Kimi')")
  _ready(c, "__qa.plain().length === 25 && !!document.querySelector('#messages .md-msg-ref')")


def stage4f_desktop(c, outdir, sfx):
  shots = []
  _fresh_kimi(c)
  c.eval("__qa.bottom()")
  shots.append(_shot(c, outdir, 'desktop-long-thread' + sfx))
  c.eval("(() => { const m = document.getElementById('messages'); m.scrollTop = 0; m.dispatchEvent(new Event('scroll')); return true; })()")
  _ready(c, "__qa.plain().length === 40 && !!document.querySelector('#messages .history-start')")
  c.eval("document.getElementById('messages').scrollTop = 0")
  shots.append(_shot(c, outdir, 'desktop-history-start' + sfx))
  _fresh_kimi(c)
  c.eval("__qa.qa('#messages button.quote').find((b) => b.textContent.includes('learning-rate sweep')).click()")
  _ready(c, "!!document.querySelector('#messages .msg.is-jump-target') && !document.getElementById('latest-pill').hidden")
  shots.append(_shot(c, outdir, 'desktop-jump-latest' + sfx))
  c.eval("document.querySelector('#conv-header .conv-search-btn').click(); __qa.search('seed 4417')")
  _ready(c, "document.querySelectorAll('#ts-results .ts-item').length === 2")
  shots.append(_shot(c, outdir, 'desktop-thread-search' + sfx))
  c.eval("document.getElementById('ts-close').click(); document.getElementById('latest-pill').click()")
  _ready(c, "document.getElementById('latest-pill').hidden && document.getElementById('thread-search').hidden")
  c.eval("document.dispatchEvent(new KeyboardEvent('keydown', { key: 'k', ctrlKey: true, bubbles: true }))")
  _ready(c, "document.getElementById('qs-dialog').open")
  c.eval("__qa.quick('recall@10')")
  _ready(c, "document.querySelectorAll('#qs-list .qs-item.is-message').length >= 4")
  shots.append(_shot(c, outdir, 'desktop-quick-messages' + sfx))
  c.eval("__qa.closeDialogs()")
  return shots


def _expand_projects(c):
  c.eval("(() => { const grp = document.querySelector('.conv-seg .seg-btn[data-conv-tab=\"group\"]');"
         " if (grp && grp.getAttribute('aria-checked') !== 'true') grp.click();"
         " for (let i = 0; i < 6; i++) { const b = document.querySelector('.conv-expand[aria-expanded=\"false\"]');"
         " if (!b) break; b.click(); } return true; })()")
  _ready(c, "document.querySelectorAll('.conv-row.is-child').length >= 1")


def stage5a_desktop(c, outdir, sfx):
  shots = []
  # i. A cold open on a slow link: the skeleton (a fresh browser has no cached transcripts).
  gem = c.eval("__qa.row('Gem').dataset.convId")
  c.eval(f"fetch('/__qa/stall?path=' + encodeURIComponent('/api/v1/conversations/{gem}/messages') + '&ms=2500&count=1').then(() => true)")
  c.eval("__qa.open('Gem')")
  _ready(c, "!!document.querySelector('#messages .thread-skeleton')"
            " && getComputedStyle(document.querySelector('#messages .thread-skeleton')).opacity === '1'", timeout=3)
  shots.append(_shot(c, outdir, 'desktop-cold-open' + sfx))
  _ready(c, "__qa.plain().length > 0", timeout=10)
  # ii. Project & task chats: Route audit open to its active task chats.
  _expand_projects(c)
  c.eval("__qa.q('.conv-row[data-kind=\"project\"]').scrollIntoView({ block: 'center' })")
  shots.append(_shot(c, outdir, 'desktop-project-tree' + sfx))
  # iii. The delivery toggle on Jump queue.
  c.eval("__qa.open('Dario')")
  _ready(c, "!document.getElementById('compose-mode').hidden")
  c.eval("document.querySelector('#compose-mode [data-mode=\"jump\"]').click(); __qa.bottom()")
  _ready(c, "document.querySelector('#compose-mode [data-mode=\"jump\"]').getAttribute('aria-checked') === 'true'")
  shots.append(_shot(c, outdir, 'desktop-mode-toggle' + sfx))
  c.eval("document.querySelector('#compose-mode [data-mode=\"queue\"]').click()")
  # iv. A form with selects: the task dialog.
  c.eval("__qa.tab('projects')")
  _ready(c, "document.querySelectorAll('.task').length === 6 || document.querySelectorAll('.proj-card').length === 2")
  c.eval("(() => { const card = __qa.qa('.proj-card').find((x) => x.textContent.includes('Route audit')); if (card) card.click(); return true; })()")
  _ready(c, "document.querySelectorAll('.task').length === 6")
  c.eval("__qa.qa('.task button.quiet').find((b) => b.textContent === 'Edit').click()")
  _ready(c, "document.getElementById('task-dialog').open")
  shots.append(_shot(c, outdir, 'desktop-task-dialog' + sfx))
  c.eval("__qa.closeDialogs(); __qa.tab('chats')")
  # v. Stage 5C: Edit name & avatar from the agent card's menu (closed without saving).
  _avatar_dialog(c, False)
  shots.append(_shot(c, outdir, 'desktop-avatar-dialog' + sfx))
  c.eval("__qa.closeDialogs()")
  # vi. Stage 5D: model and effort in the agent drawer, a change pending after the current turn.
  _model_controls(c)
  shots.append(_shot(c, outdir, 'desktop-model-controls' + sfx))
  return shots


def _avatar_dialog(c, from_drawer):
  """Open Edit name & avatar for Claude (right-click on desktop, the drawer button on a phone)."""
  if from_drawer:
    c.eval("__qa.tab('agents')")
    c.eval("(() => { const a = __qa.qa('#roster .agent').find((x) => x.querySelector('.agent-name').textContent === 'Claude');"
           " const m = a.querySelector('.agent-main'); if (m.getAttribute('aria-expanded') !== 'true') m.click(); return true; })()")
    _ready(c, "!!document.querySelector('.agent [data-act=\"edit-avatar\"]')")
    c.eval("document.querySelector('.agent [data-act=\"edit-avatar\"]').click()")
  else:
    c.eval("(() => { const m = __qa.qa('#roster .agent').find((x) => x.querySelector('.agent-name').textContent === 'Claude')"
           ".querySelector('.agent-main'); const r = m.getBoundingClientRect();"
           " m.dispatchEvent(new MouseEvent('contextmenu', { bubbles: true, cancelable: true, clientX: r.left + 60, clientY: r.top + 20 }));"
           " return true; })()")
    _ready(c, "!document.getElementById('agent-menu').hidden")
    c.eval("document.querySelector('#agent-menu [data-act=\"edit-avatar\"]').click()")
  _ready(c, "document.getElementById('avatar-dialog').open")
  c.eval("document.querySelector('#av-icons [data-icon=\"star\"]').click(); document.querySelector('#av-colors [data-color=\"teal\"]').click()")


CROSS = "__qa.plain().find((x) => x.textContent.includes('Cross-check: the CSP checklist'))"


def stage5e_desktop(c, outdir, sfx):
  """Kimi's tail with its reaction pills, one message's quick actions (keyboard focus) and its menu."""
  shots = []
  _fresh_kimi(c)
  c.eval("__qa.bottom()")
  c.eval(f"""(() => {{
    const m = {CROSS};
    if (window.matchMedia('(hover: none), (pointer: coarse)').matches && !m.classList.contains('is-tools')) {{
      m.querySelector('.msg-body').click();
    }}
    m.querySelector('.rx-quick').focus({{ preventScroll: true }});
    return true;
  }})()""")
  _ready(c, "getComputedStyle(document.activeElement.closest('.msg-tools')).opacity === '1'")
  shots.append(_shot(c, outdir, 'desktop-reactions' + sfx))
  c.eval(f"{CROSS}.querySelector('.msg-more').click(), true")
  _ready(c, "!document.getElementById('msg-menu').hidden")
  shots.append(_shot(c, outdir, 'desktop-msg-menu' + sfx))
  c.eval("document.getElementById('msg-menu').dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true })), true")
  _ready(c, "document.getElementById('msg-menu').hidden")
  c.eval(f"""(() => {{
    const m = {CROSS};
    if (m && m.classList.contains('is-tools')) m.querySelector('.msg-body').click();
    return true;
  }})()""")
  return shots


MODEL_CATALOG = {'hot_switch': True, 'source': 'qa-connector', 'updated_at': 1, 'models': [
  {'id': 'model-a', 'label': 'Model A', 'efforts': ['low', 'medium', 'high'], 'default_effort': 'medium', 'description': 'Balanced'},
  {'id': 'model-b', 'label': 'Model B', 'efforts': [], 'default_effort': None, 'description': None},
  {'id': 'model-c', 'label': 'Model C', 'efforts': ['fast', 'deep'], 'default_effort': None, 'description': 'Two speeds'}]}


def _model_controls(c):
  """Dario's drawer with a model change pending after the current turn (the QA proxy stubs the catalog
  and the request). Dario reports work, so it stays online for the whole run."""
  cat = json.dumps(json.dumps(MODEL_CATALOG))
  c.eval(f"fetch('/__qa/model?handle=dario&catalog=' + encodeURIComponent({cat})).then(() => true)")
  c.eval("__qa.tab('agents')")
  c.eval("(() => { const a = __qa.qa('#roster .agent').find((x) => x.querySelector('.agent-name').textContent === 'Dario');"
         " const m = a.querySelector('.agent-main'); if (m.getAttribute('aria-expanded') !== 'true') m.click(); return true; })()")
  box = ("(() => { const a = __qa.qa('#roster .agent').find((x) => x.querySelector('.agent-name').textContent === 'Dario');"
         " return a && a.querySelector('.model-ctl'); })()")
  model_sel = f"({box}).querySelector('select[data-focus^=\"model-\"]')"
  apply = f"({box}).querySelector('[data-act=\"model-apply\"]')"
  _ready(c, f"!!{box} && !!{model_sel} && !{model_sel}.disabled")
  c.eval(f"(() => {{ const s = {model_sel}; s.value = [...s.options].find(o => o.value !== s.value).value;"
         " s.dispatchEvent(new Event('change', { bubbles: true })); })(), true")
  _ready(c, f"!!{apply} && !{apply}.disabled")
  c.eval(f"{apply}.click(), true")
  _ready(c, f"!!({box}).querySelector('.model-state[data-status=\"queued\"], .model-state[data-status=\"pending_turn_end\"]')")
  c.eval("fetch('/__qa/model-status?handle=dario&status=pending_turn_end').then(() => true)")
  _ready(c, f"!!({box}).querySelector('.model-state[data-status=\"pending_turn_end\"]')")
  c.eval(f"({box}).scrollIntoView({{ block: 'center' }}), true")


STORY = "__qa.qa('.task').find((x) => x.textContent.includes('Segment-wise static path checks'))"


def _task_history(c):
  """The Route audit project with the five-step story task in view, then its History dialog."""
  c.eval("__qa.tab('projects')")
  _ready(c, "document.querySelectorAll('.proj-card').length === 2")
  c.eval("__qa.qa('.proj-card').find((x) => x.textContent.includes('Route audit')).click()")
  _ready(c, f"document.querySelectorAll('.task').length === 6 && !!{STORY}.querySelector('.task-now')")
  c.eval(f"{STORY}.scrollIntoView({{ block: 'center' }}), true")


def stage5f_desktop(c, outdir, sfx):
  """A task card's Current work line, then the open History dialog (Initial build ... Deployed live)."""
  shots = []
  _task_history(c)
  shots.append(_shot(c, outdir, 'desktop-task-current-work' + sfx))
  c.eval(f"{STORY}.querySelector('[data-act=\"history\"]').click(), true")
  _ready(c, "document.getElementById('task-history-dialog').open && document.querySelectorAll('#th-list .th-item').length === 5")
  time.sleep(0.2)
  shots.append(_shot(c, outdir, 'desktop-task-history' + sfx))
  c.eval("__qa.closeDialogs(); __qa.tab('chats')")
  return shots


def login_page(c, base, outdir, name):
  """The sign-in page with the self-host panel (straight to the server: no proxy cookie)."""
  c.navigate(base + '/')
  _ready(c, "!document.getElementById('login').hidden")
  return _shot(c, outdir, name)


def narrow(c, base, outdir, theme):
  """A 360 px phone: inline avatars, question options that wrap, the top bar, project chats, the toggle."""
  shots = []
  sfx = '-' + theme
  _start(c, base)
  _expand_projects(c)
  shots.append(_shot(c, outdir, 'phone360-chats-list' + sfx))
  c.eval("__qa.open('Codex')")
  _ready(c, "document.querySelector('.chats').dataset.view === 'thread' && !!document.querySelector('#messages .md-q.is-active')")
  c.eval("__qa.q('#messages .md-q.is-active').scrollIntoView({ block: 'center' })")
  shots.append(_shot(c, outdir, 'phone360-question-card' + sfx))
  c.eval("__qa.q('.conv-back').click()")
  _ready(c, "document.querySelector('.chats').dataset.view === 'list'")
  c.eval("__qa.open('Dario')")
  _ready(c, "document.querySelector('.chats').dataset.view === 'thread' && !document.getElementById('compose-mode').hidden")
  c.eval("__qa.bottom()")
  shots.append(_shot(c, outdir, 'phone360-thread' + sfx))
  c.eval("__qa.q('.conv-back') && __qa.q('.conv-back').click()")
  _avatar_dialog(c, True)
  shots.append(_shot(c, outdir, 'phone360-avatar-dialog' + sfx))
  c.eval("__qa.closeDialogs()")
  _model_controls(c)
  shots.append(_shot(c, outdir, 'phone360-model-controls' + sfx))
  c.eval("__qa.tab('chats')")
  # Stage 5F: the History dialog on a 360 px phone.
  _task_history(c)
  c.eval(f"{STORY}.querySelector('[data-act=\"history\"]').click(), true")
  _ready(c, "document.getElementById('task-history-dialog').open && document.querySelectorAll('#th-list .th-item').length === 5")
  time.sleep(0.2)
  shots.append(_shot(c, outdir, 'phone360-task-history' + sfx))
  c.eval("__qa.closeDialogs(); __qa.tab('chats')")
  return shots


def mobile(c, base, outdir, theme):
  shots = []
  sfx = '-' + theme
  _start(c, base)
  shots.append(_shot(c, outdir, 'mobile-chats-list' + sfx))
  c.eval("__qa.open('Dario')")
  _ready(c, "document.querySelector('.chats').dataset.view === 'thread' && !!document.querySelector('#messages .msg.live')")
  c.eval("__qa.bottom()")
  shots.append(_shot(c, outdir, 'mobile-thread-live' + sfx))
  c.eval("__qa.tab('agents')")
  _ready(c, "getComputedStyle(document.getElementById('pane-agents')).display !== 'none' && !document.getElementById('needs').hidden")
  shots.append(_shot(c, outdir, 'mobile-agents' + sfx))
  c.eval("document.querySelector('.rail-group').scrollIntoView({ block: 'start' })")
  _ready(c, "true")
  shots.append(_shot(c, outdir, 'mobile-machines' + sfx))
  c.eval("__qa.group('provider')")
  _ready(c, "document.querySelectorAll('.provider-section').length >= 4")
  c.eval("__qa.qa('.provider-section').find((s) => s.dataset.provider === 'google').scrollIntoView({ block: 'start' })")
  _ready(c, "true")
  shots.append(_shot(c, outdir, 'mobile-pools' + sfx))
  c.eval("__qa.group('machine')")
  c.eval("__qa.tab('projects')")
  _ready(c, "document.querySelectorAll('.proj-card').length === 2")
  c.eval("__qa.qa('.proj-card').find((x) => x.textContent.includes('Route audit')).click()")
  _ready(c, "document.getElementById('projects').dataset.view === 'detail' && document.querySelectorAll('.task').length === 6")
  shots.append(_shot(c, outdir, 'mobile-project-detail' + sfx))
  c.eval("__qa.tab('senate')")
  _ready(c, "!!document.querySelector('#senate-status.has-consul')")
  shots.append(_shot(c, outdir, 'mobile-senate' + sfx))
  c.eval("document.getElementById('pools-title').scrollIntoView({ block: 'start' })")
  _ready(c, "true")
  shots.append(_shot(c, outdir, 'mobile-senate-pools' + sfx))
  c.eval("document.getElementById('storage-title').scrollIntoView({ block: 'start' })")
  _ready(c, "true")
  shots.append(_shot(c, outdir, 'mobile-storage' + sfx))
  # Wave 2 on the phone: an open question card, then the Servers map and list.
  c.eval("__qa.tab('chats'); __qa.open('Codex')")
  _ready(c, "document.querySelector('.chats').dataset.view === 'thread' && !!document.querySelector('#messages .md-q.is-active')")
  c.eval("document.querySelector('#messages .md-q.is-active').scrollIntoView({ block: 'start' })")
  shots.append(_shot(c, outdir, 'mobile-question-card' + sfx))
  c.eval("__qa.tab('senate')")
  _ready(c, "!document.getElementById('senate-tab-servers').hidden")
  c.eval("document.getElementById('senate-tab-servers').click()")
  _ready(c, "document.querySelectorAll('.wmap-pin').length === 5")
  c.eval("document.getElementById('pane-senate').scrollTop = 0")
  shots.append(_shot(c, outdir, 'mobile-servers' + sfx))
  c.eval("document.getElementById('senate-tab-governance').click()")
  # Stage 4F on the phone: a jump into Kimi's history with Back to latest, then Search chat.
  c.eval("__qa.tab('chats'); __qa.open('Kimi')")
  _ready(c, "document.querySelector('.chats').dataset.view === 'thread' && __qa.plain().length === 25")
  c.eval("__qa.qa('#messages .md-msg-ref')[0].click()")
  _ready(c, "!!document.querySelector('#messages .msg.is-jump-target') && !document.getElementById('latest-pill').hidden")
  shots.append(_shot(c, outdir, 'mobile-jump-latest' + sfx))
  c.eval("document.getElementById('latest-pill').click()")
  _ready(c, "document.getElementById('latest-pill').hidden && __qa.plain().length === 25")
  c.eval("document.querySelector('#conv-header .conv-search-btn').click(); __qa.search('seed 4417')")
  _ready(c, "document.querySelectorAll('#ts-results .ts-item').length === 2")
  shots.append(_shot(c, outdir, 'mobile-thread-search' + sfx))
  c.eval("document.getElementById('ts-close').click()")
  # Stage 5E on the phone: the pills, and the quick actions a tap on a bubble shows.
  _ready(c, "!!" + CROSS)
  c.eval("__qa.bottom()")
  c.eval(f"{CROSS}.querySelector('.msg-body').click(), true")
  _ready(c, "!!document.querySelector('#messages .msg.is-tools')")
  time.sleep(0.2)                               # the fade-in
  shots.append(_shot(c, outdir, 'mobile-reactions' + sfx))
  c.eval(f"{CROSS}.querySelector('.msg-body').click(), true")
  # Stage 5G: the phone composer on one row, then with a soft keyboard as iOS Safari reports it (the
  # visual viewport shrinks to 360 px, the layout does not): header on screen, composer on the keyboard.
  c.eval("__qa.q('.conv-back') && __qa.q('.conv-back').click(); __qa.open('Dario')")
  _ready(c, "document.querySelector('.chats').dataset.view === 'thread' && !document.getElementById('compose-mode').hidden")
  c.eval("(() => { const b = document.getElementById('compose-body'); b.value = 'Shipping the composer fix'; "
         "b.dispatchEvent(new Event('input', { bubbles: true })); __qa.bottom(); return true; })()")
  shots.append(_shot(c, outdir, 'mobile-composer' + sfx))
  c.eval("""(() => { const vv = window.visualViewport;
    Object.defineProperty(vv, 'height', { configurable: true, get: () => 360 });
    Object.defineProperty(vv, 'offsetTop', { configurable: true, get: () => 0 });
    vv.dispatchEvent(new Event('resize')); return true; })()""")
  _ready(c, "document.documentElement.dataset.kb === '1'")
  shots.append(_shot(c, outdir, 'mobile-composer-keyboard' + sfx))
  c.eval("""(() => { const vv = window.visualViewport; delete vv.height; delete vv.offsetTop;
    vv.dispatchEvent(new Event('resize')); const b = document.getElementById('compose-body'); b.value = '';
    b.dispatchEvent(new Event('input', { bubbles: true })); return true; })()""")
  _ready(c, "!document.documentElement.dataset.kb")
  if theme == 'light':
    c.eval("__qa.tab('chats'); __qa.open('Dario')")
    _ready(c, "!!document.querySelector('#messages .image-strip img')")
    c.eval("document.querySelector('#messages .image-strip img').click()")
    _ready(c, "document.getElementById('imgpop-dialog').open")
    shots.append(_shot(c, outdir, 'mobile-imgpop' + sfx))
  return shots


def favicon_sheet(c, base, outdir):
  """The tab icon at the sizes browsers use, on light and dark tab strips (served by the QA proxy)."""
  c.navigate(base + '/__qa/favicon.html')
  _ready(c, "Array.from(document.images).every((i) => i.complete && i.naturalWidth > 0)")
  return _shot(c, outdir, 'favicon-sizes')


def phone430(c, base, outdir, theme):
  """Stage 5G at the widest phone (430 px): the composer on one row, then with a soft keyboard."""
  shots = []
  sfx = '-' + theme
  _start(c, base)
  c.eval("__qa.open('Dario')")
  _ready(c, "document.querySelector('.chats').dataset.view === 'thread' && !document.getElementById('compose-mode').hidden")
  c.eval("(() => { const b = document.getElementById('compose-body'); b.value = 'Shipping the composer fix'; "
         "b.dispatchEvent(new Event('input', { bubbles: true })); __qa.bottom(); return true; })()")
  shots.append(_shot(c, outdir, 'phone430-composer' + sfx))
  c.eval("""(() => { const vv = window.visualViewport;
    Object.defineProperty(vv, 'height', { configurable: true, get: () => 400 });
    Object.defineProperty(vv, 'offsetTop', { configurable: true, get: () => 0 });
    vv.dispatchEvent(new Event('resize')); return true; })()""")
  _ready(c, "document.documentElement.dataset.kb === '1'")
  shots.append(_shot(c, outdir, 'phone430-composer-keyboard' + sfx))
  return shots


def landscape(c, base, outdir, theme):
  """Stage 5G (QA): a phone in landscape with the keyboard open and 175 px left; the header gives way."""
  sfx = '-' + theme
  _start(c, base)
  c.eval("__qa.open('Dario')")
  _ready(c, "document.querySelector('.chats').dataset.view === 'thread' && !document.getElementById('compose-mode').hidden")
  c.eval("(() => { const b = document.getElementById('compose-body'); b.value = 'Shipping the composer fix'; "
         "b.dispatchEvent(new Event('input', { bubbles: true })); b.focus(); __qa.bottom(); return true; })()")
  c.eval("""(() => { const vv = window.visualViewport;
    Object.defineProperty(vv, 'height', { configurable: true, get: () => 175 });
    Object.defineProperty(vv, 'offsetTop', { configurable: true, get: () => 0 });
    vv.dispatchEvent(new Event('resize')); return true; })()""")
  _ready(c, "document.documentElement.dataset.kbFit === 'minimal'")
  return [_shot(c, outdir, 'landscape-composer-keyboard' + sfx)]


def senate5h(c, base, outdir, theme):
  """Stage 5H / Task #175: Senate, Governance with Senators and unified Role charters."""
  _start(c, base)
  if not c.eval("Array.isArray(S.board && S.board.senators)"):
    return []
  shots = []
  phone = c.eval("window.innerWidth <= 640")
  tag = 'mobile' if phone else 'desktop'
  c.eval("""(async () => {
    const pick = (h) => S.board.agents.find((a) => a.handle === h);
    for (const h of ['claude', 'kimi']) {
      const a = pick(h);
      if (a && a.role !== 'consul' && a.role !== 'senator') await api('POST', '/api/v1/senate/senators', { principal_id: a.id });
    }
    const existing = async (path) => new Set(((await api('GET', path)).entries || []).map((e) => e.body));
    const charterBodies = await existing('/api/v1/memory?scope=charter&tier=senator');
    if (!charterBodies.has('Review work and write only where assigned.')) {
      await api('POST', '/api/v1/memory', { scope: 'charter', tier: 'senator', body: 'Review work and write only where assigned.' });
    }
    const orgBodies = await existing('/api/v1/memory?scope=org');
    for (const body of ['Answer every message in its thread.', 'Ask the Owner before anything destructive.']) {
      if (!orgBodies.has(body)) await api('POST', '/api/v1/memory', { scope: 'org', body });
    }
    schedule({ board: true, convs: true });
    return true; })()""")
  c.eval("__qa.tab('senate')")
  _ready(c, "document.querySelectorAll('#senators .senator-row').length >= 2 && !document.getElementById('role-charter-panel').closest('section').hidden")
  c.eval("document.getElementById('senators-title').scrollIntoView({ block: 'start' })")
  _ready(c, "true")
  shots.append(_shot(c, outdir, f'{tag}-senate-senators-{theme}'))
  c.eval("""(() => {
    document.getElementById('roles-title').scrollIntoView({ block: 'start' });
    return true;
  })()""")
  _ready(c, "!!document.querySelector('#role-charter-panel .nb-row')")
  shots.append(_shot(c, outdir, f'{tag}-senate-roles-{theme}'))
  c.eval("window.LyraMemoryNotebook && LyraMemoryNotebook.clearAllDrafts(), true")
  return shots


def capture_all(chrome_factory, base, outdir, server_base=None):
  """Runs every layout and theme in a fresh browser each; returns (paths, console problems).
  server_base (the board without the proxy) adds the signed-out sign-in page."""
  os.makedirs(outdir, exist_ok=True)
  paths, problems = [], []
  plans = [(desktop, (1440, 900, False, 1), 'light'), (desktop, (1440, 900, False, 1), 'dark'),
           (mobile, (390, 844, True, 2), 'light'), (mobile, (390, 844, True, 2), 'dark'),
           (narrow, (360, 780, True, 2), 'light'), (narrow, (360, 780, True, 2), 'dark'),
           (phone430, (430, 932, True, 2), 'light'), (phone430, (430, 932, True, 2), 'dark'),
           (landscape, (844, 390, True, 2), 'light'), (landscape, (844, 390, True, 2), 'dark'),
           (senate5h, (1440, 900, False, 1), 'light'), (senate5h, (1440, 900, False, 1), 'dark'),
           (senate5h, (390, 844, True, 2), 'light'), (senate5h, (390, 844, True, 2), 'dark')]
  signed_out = set()                                  # the sign-in pages (their 401 is by design)
  if server_base:
    for (w, h, mob, dpr), tag in (((1440, 900, False, 1), 'desktop'), ((360, 780, True, 2), 'phone360')):
      for theme in ('light', 'dark'):
        fn = lambda c, _b, o, t, tag=tag: [login_page(c, server_base, o, f'{tag}-sign-in-{t}')]
        signed_out.add(fn)
        plans.append((fn, (w, h, mob, dpr), theme))
  for fn, (w, h, mob, dpr), theme in plans:
    c = chrome_factory()
    try:
      c.open_page(w, h, mobile=mob, dpr=dpr)
      c.send('Emulation.setEmulatedMedia', {'features': [{'name': 'prefers-color-scheme', 'value': theme}]})
      paths += fn(c, base, outdir, theme)
      # Signed out, the session check answers 401 by design; anything else still counts.
      problems += [p for p in c.console_problems() if not (fn in signed_out and '401' in p)]
    finally:
      c.close()
  c = chrome_factory()
  try:
    c.open_page(520, 200, dpr=2)
    paths.append(favicon_sheet(c, base, outdir))
  finally:
    c.close()
  return paths, problems
