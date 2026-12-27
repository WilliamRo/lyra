"""Headless Chromium E2E tests for Task #381 (Widget Messages w-msg UX).

Covers every Stage 2 acceptance requirement:
  1. Unified conversation pins (#pinned-bar + multi-pin popover) replacing BANNER_KEY / .lw-pin / .lw-pinned:
     - Legacy BANNER_KEY scrubbed once on init, never migrated, zero .lw-pin / .lw-pinned / Pin to banner
     - Sibling Float button on .pinned-bar and each floatable w-msg .pinned-row (hidden on ended w-msg)
     - Single Float path openRuntime(): unloaded widget, collapsed card (expands before promotion), minimized widget
     - Responsive 320 / 390 / 420 px multi-pin layouts (36x44 icon-only Float w/ aria-label, zero horizontal overflow)
  2. Guest unified pins + Float + reachable minimized Restore tray (.lw-min-tray) including automatic minimization
  3. Blank-space right-click live widget list (newest-first, limit=5, inline Prev/Next pagination w/ stable focus):
     - Exclusions: .msg bubble, .lw-card, Shift+RightClick, non-collapsed text selection
     - Empty state, Float + Jump actions, in-flight cancellation on conversation switch
     - Keyboard-only entry via W shortcut, #conv-header .conv-widgets-btn, and #conv-menu (preserving message Shift+F10)
  4. Overflow menu (...) teammate-style polish + Rename <dialog> + Claude Lock #4 SSE refetch + History rev=NULL:
     - .ctx-menu / .ctx-item / aligned 15x15 linear .ctx-ico / rounded hover highlight / short-phone viewport clamping
     - can_rename gating (Owner sees Rename..., Guest & read-only spectator do not)
     - expected_name sent (including null on first naming), Clear name (name: null), 409 draft preservation
     - Same-rev renamed:true SSE (IDs + rev only, zero name payload) refetches masked projections w/o iframe reload
     - History dialog handles rev=NULL rename audit entries cleanly
  5. Ctrl+K (#qs-open) named widget search & one-click Float:
     - >=1 trimmed char, 180ms debounce, prominent exact-match ranking, stable widget:<mid> selection
     - Preserves / commands & # IDs, zero nested focusable buttons inside role="option"
     - Enter floats (ended -> jump), Shift+Enter & non-focusable Jump chip jump, Atrium cap chooser respected
     - IME composition Enter ignored, account switch cancels & discards stale in-flight searches

Dual-mode backend detection: probes GET /api/v1/widgets/search on the live server. When Stage 1 backend is merged
(200), runs 100% against the real SQLite v57 endpoints; when running standalone on Stage 2 (404), installs a
spec-exact in-browser fetch shim matching the frozen #22777/#22782 wire contract.
"""

import json
import os
from pathlib import Path
import sys
import time
import unittest

TESTS = Path(__file__).resolve().parent
for path in (TESTS.parent, TESTS, TESTS / 'js'):
  if str(path) not in sys.path:
    sys.path.insert(0, str(path))

import test_board_e2e as board  # noqa: E402
import test_task351_e2e as t351  # noqa: E402
import test_task356_e2e as t356  # noqa: E402

BANNER_KEY = 'lyra.widget.bannerPin.v1'

# Spec-exact Stage 1 contract shim (used ONLY when running standalone Stage 2 before Stage 1 backend merges).
STAGE1_SHIM_JS = r"""
(() => {
  if (window.__t381Shim) return;
  const store = window.__t381Store || (window.__t381Store = {
    names: {},       // mid -> { custom_name, renamed_at, renamed_by }
    widgets: {},     // mid -> { message_id, conversation_id, conversation_title, mode, title, ended, author, rev, created_at }
    audit: {},       // mid -> [entries]
    forceConflict: null,
  });
  const norm = (s) => String(s || '').normalize('NFKC').trim().replace(/\s+/g, ' ').toLowerCase();
  const displayOf = (mid, fallbackTitle) => {
    const rec = store.names[mid];
    return (rec && rec.custom_name) || fallbackTitle || ('Widget #' + mid);
  };
  const enrichWidgetObj = (mid, w, isGuestViewer) => {
    if (!w || typeof w !== 'object') return w;
    const rec = store.names[mid];
    const custom = rec ? rec.custom_name : null;
    const disp = custom || w.title || ('Widget #' + mid);
    const ended = !!w.ended;
    const mode = w.mode || 'live';
    return Object.assign({}, w, {
      custom_name: custom,
      display_name: disp,
      floatable: !(mode === 'live' && ended),
      can_rename: !isGuestViewer && !window.__t381ReadOnly,
    });
  };
  const registerMsg = (m, convTitle) => {
    if (!m || m.message_kind !== 'widget' || !m.widget) return;
    store.widgets[m.id] = {
      message_id: m.id,
      conversation_id: m.conversation_id,
      conversation_title: convTitle || m.conversation_title || 'Chat',
      mode: m.widget.mode || 'live',
      title: m.widget.title || ('Widget #' + m.id),
      summary: m.widget.summary || '',
      ended: !!m.widget.ended,
      rev: m.widget.rev || 1,
      created_at: m.created_at || (Date.now() / 1000),
      author: m.widget.author || m.sender || null,
    };
  };
  const origFetch = window.fetch.bind(window);
  const jsonResp = (status, body) => new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json', 'Cache-Control': 'private, no-store' },
  });

  window.fetch = async function (input, init) {
    const urlStr = typeof input === 'string' ? input : (input && input.url) || '';
    const u = new URL(urlStr, location.origin);
    const method = ((init && init.method) || (input && input.method) || 'GET').toUpperCase();
    const isGuestViewer = document.body?.dataset?.role === 'guest';

    // 1. PUT /api/v1/messages/{mid}/widget/name
    const mRen = u.pathname.match(/^\/api\/v1\/messages\/(\d+)\/widget\/name$/);
    if (mRen && method === 'PUT') {
      const mid = Number(mRen[1]);
      if (isGuestViewer) return jsonResp(403, { error: 'rename_forbidden', message: 'Guests cannot rename widgets.' });
      const body = JSON.parse((init && init.body) || '{}');
      const curRec = store.names[mid] || null;
      const curCustom = curRec ? curRec.custom_name : null;
      if ('expected_name' in body && (body.expected_name ?? null) !== (curCustom ?? null)) {
        return jsonResp(409, { error: 'widget_name_conflict', message: 'This widget was renamed elsewhere.' });
      }
      if (store.forceConflict === 'conflict') {
        store.forceConflict = null;
        return jsonResp(409, { error: 'widget_name_conflict', message: 'This widget was renamed elsewhere.' });
      }
      const nextRaw = body.name;
      const meta = store.widgets[mid] || { message_id: mid, conversation_id: (window.S && S.conv && S.conv.id) || 1, title: 'Widget #' + mid };
      if (nextRaw === null) {
        delete store.names[mid];
      } else {
        const cleaned = String(nextRaw || '').normalize('NFKC').trim().replace(/\s+/g, ' ');
        if (!cleaned || cleaned.length > 80) return jsonResp(422, { error: 'bad_widget_name', message: 'Invalid widget name.' });
        const nk = norm(cleaned);
        for (const [otherMid, rec] of Object.entries(store.names)) {
          if (Number(otherMid) !== mid && rec && norm(rec.custom_name) === nk) {
            return jsonResp(409, { error: 'widget_name_taken', message: 'That widget name is already in use.' });
          }
        }
        store.names[mid] = { custom_name: cleaned, renamed_at: Date.now() / 1000, renamed_by: 1 };
      }
      const nextCustom = store.names[mid] ? store.names[mid].custom_name : null;
      const hist = store.audit[mid] || (store.audit[mid] = []);
      hist.unshift({
        id: 9000 + hist.length,
        event_kind: 'state_edit',
        rev: null,
        actor_kind: 'principal',
        actor: { id: 1, display_name: 'Owner', handle: 'owner', kind: 'owner' },
        fields: ['name'],
        before: { name: curCustom },
        after: { name: nextCustom },
        created_at: Date.now() / 1000,
      });
      return jsonResp(200, {
        message_id: mid,
        conversation_id: meta.conversation_id,
        title: meta.title,
        custom_name: nextCustom,
        display_name: nextCustom || meta.title,
        renamed_by: 1,
        renamed_at: Date.now() / 1000,
      });
    }

    // 2. GET /api/v1/conversations/{cid}/widgets
    const mList = u.pathname.match(/^\/api\/v1\/conversations\/(\d+)\/widgets$/);
    if (mList && method === 'GET') {
      const cid = Number(mList[1]);
      const page = Math.max(1, Number(u.searchParams.get('page')) || 1);
      const limit = Math.min(20, Math.max(1, Number(u.searchParams.get('limit')) || 5));
      const mode = u.searchParams.get('mode') || 'live';
      const active = (u.searchParams.get('active') || '1') !== '0';
      const all = Object.values(store.widgets)
        .filter((w) => w.conversation_id === cid && w.mode === mode && (!active || !w.ended))
        .sort((a, b) => b.message_id - a.message_id);
      const total = all.length;
      const totalPages = Math.max(1, Math.ceil(total / limit));
      const p = Math.min(page, totalPages);
      const slice = all.slice((p - 1) * limit, p * limit).map((w) => ({
        message_id: w.message_id,
        conversation_id: w.conversation_id,
        mode: w.mode,
        title: w.title,
        custom_name: (store.names[w.message_id] && store.names[w.message_id].custom_name) || null,
        display_name: displayOf(w.message_id, w.title),
        summary: w.summary,
        ended: w.ended,
        rev: w.rev,
        created_at: w.created_at,
        updated_at: w.created_at,
        can_rename: !isGuestViewer && !window.__t381ReadOnly,
        is_pinned: false,
        author: w.author,
      }));
      return jsonResp(200, {
        conversation_id: cid, page: p, limit,
        total_count: total, total_pages: totalPages, has_more: p < totalPages,
        widgets: slice,
      });
    }

    // 3. GET /api/v1/widgets/search
    if (u.pathname === '/api/v1/widgets/search' && method === 'GET') {
      const q = (u.searchParams.get('q') || '').trim();
      const nq = norm(q);
      const limit = Math.min(25, Math.max(1, Number(u.searchParams.get('limit')) || 8));
      const floatOnly = u.searchParams.get('floatable_only') === '1';
      const hits = [];
      for (const [midStr, rec] of Object.entries(store.names)) {
        if (!rec || !rec.custom_name) continue;
        const mid = Number(midStr);
        const w = store.widgets[mid];
        if (!w) continue;
        const floatable = !(w.mode === 'live' && w.ended);
        if (floatOnly && !floatable) continue;
        const nn = norm(rec.custom_name);
        if (nq && !nn.includes(nq)) continue;
        const rank = !nq ? 3 : nn === nq ? 0 : nn.startsWith(nq) ? 1 : 2;
        hits.push({
          rank,
          renamed_at: rec.renamed_at || 0,
          item: {
            message_id: mid,
            conversation_id: w.conversation_id,
            conversation_kind: 'task',
            conversation_title: w.conversation_title || 'Chat',
            mode: w.mode,
            ended: w.ended,
            floatable,
            title: w.title,
            custom_name: rec.custom_name,
            display_name: rec.custom_name,
            summary: w.summary,
            renamed_at: rec.renamed_at || 0,
          },
        });
      }
      hits.sort((a, b) => a.rank - b.rank || b.renamed_at - a.renamed_at || b.item.message_id - a.item.message_id);
      return jsonResp(200, { query: isGuestViewer ? '' : q, results: hits.slice(0, limit).map((x) => x.item) });
    }

    const resp = await origFetch(input, init);
    if (!resp.ok) return resp;
    const ct = resp.headers.get('content-type') || '';
    if (!ct.includes('application/json')) return resp;

    // Enrich existing endpoints with Stage 1 widget_names / pin.message.widget / audit fields.
    const isConvMsgs = /^\/api\/v1\/conversations\/\d+\/messages$/.test(u.pathname) && method === 'GET';
    const isPins = /^\/api\/v1\/conversations\/\d+\/pins(\/\d+)?$/.test(u.pathname);
    const mWidget = u.pathname.match(/^\/api\/v1\/messages\/(\d+)\/widget$/);
    const mAudit = u.pathname.match(/^\/api\/v1\/messages\/(\d+)\/widget\/audit$/);
    const isAtrium = u.pathname === '/api/v1/atrium' && method === 'GET';

    if (!isConvMsgs && !isPins && !(mWidget && method === 'GET') && !(mAudit && method === 'GET') && !isAtrium) return resp;
    const data = await resp.clone().json();

    if (isConvMsgs && Array.isArray(data.messages)) {
      for (const m of data.messages) {
        registerMsg(m, data.title);
        if (m.message_kind === 'widget' && m.widget) m.widget = enrichWidgetObj(m.id, m.widget, isGuestViewer);
      }
      if (Array.isArray(data.pins)) {
        for (const p of data.pins) {
          const wm = store.widgets[p.message_id];
          if (wm && p.message) {
            p.message.message_kind = 'widget';
            p.message.widget = enrichWidgetObj(p.message_id, { mode: wm.mode, title: wm.title, ended: wm.ended }, isGuestViewer);
            p.message.excerpt = p.message.widget.display_name;
          }
        }
      }
      return jsonResp(resp.status, data);
    }

    if (isPins) {
      const enrichPin = (p) => {
        if (!p || !p.message) return;
        const wm = store.widgets[p.message_id];
        if (wm) {
          p.message.message_kind = 'widget';
          p.message.widget = enrichWidgetObj(p.message_id, { mode: wm.mode, title: wm.title, ended: wm.ended }, isGuestViewer);
          p.message.excerpt = p.message.widget.display_name;
        }
      };
      if (Array.isArray(data.pins)) data.pins.forEach(enrichPin);
      if (data.pin) enrichPin(data.pin);
      return jsonResp(resp.status, data);
    }

    if (mWidget && method === 'GET') {
      const mid = Number(mWidget[1]);
      if (store.widgets[mid]) {
        store.widgets[mid].ended = !!data.ended;
        store.widgets[mid].rev = data.rev || store.widgets[mid].rev;
      }
      const enriched = enrichWidgetObj(mid, data, isGuestViewer);
      enriched.can_view_audit = true;
      return jsonResp(resp.status, enriched);
    }

    if (mAudit && method === 'GET') {
      const mid = Number(mAudit[1]);
      const extra = store.audit[mid] || [];
      data.entries = extra.concat(Array.isArray(data.entries) ? data.entries : []);
      return jsonResp(resp.status, data);
    }

    if (isAtrium && Array.isArray(data.items)) {
      for (const it of data.items) {
        if (!it.hidden && it.widget && store.names[it.widget_message_id]) {
          const custom = store.names[it.widget_message_id].custom_name;
          if (custom && !it.label) it.effective_label = custom;
        }
      }
      return jsonResp(resp.status, data);
    }
    return resp;
  };
  window.__t381Shim = true;
})();
"""


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task381WidgetUXE2E(unittest.TestCase):
  click = board.WiredBoardTests.board_click
  key = staticmethod(board.WiredBoardTests.board_key)
  setUp = t351.Task351E2E.setUp
  page = t351.Task351E2E.page
  open_conv = t351.Task351E2E.open_conv
  send_widget = t351.Task351E2E.send_widget
  card = t351.Task351E2E.card
  ready = t351.Task351E2E.ready
  clean = t351.Task351E2E.clean
  show = t356.Task356E2E.show

  def has_stage1_backend(self):
    try:
      self.home.owner.call('GET', '/api/v1/widgets/search?q=probe')
      return True
    except Exception:  # noqa: BLE001
      return False

  def page381(self, width=1440, height=900, cookie=None, base=None, theme='light', seed_widgets=None, seed_names=None):
    c = self.page(width, height, base=base, cookie=cookie)
    c.send('Emulation.setEmulatedMedia', {'features': [{'name': 'prefers-color-scheme', 'value': theme}]})
    if not self.has_stage1_backend():
      c.eval(STAGE1_SHIM_JS + '; true')
      if seed_widgets:
        c.eval(f"Object.assign(window.__t381Store.widgets, {json.dumps(seed_widgets)}); true")
      if seed_names:
        c.eval(f"Object.assign(window.__t381Store.names, {json.dumps(seed_names)}); true")
    return c

  def live(self, title, sender='dario', height_hint=140):
    return self.send_widget(sender, t356.PROBE, 'live', title=title, summary=title + ' summary', height_hint=height_hint, public={})

  def static_widget(self, title, sender='dario', height_hint=140):
    return self.send_widget(sender, t356.PROBE, 'static', title=title, summary=title + ' summary', height_hint=height_hint)

  def widget_record(self, w, ended=False):
    return {
      'message_id': w['id'],
      'conversation_id': w['conversation_id'],
      'conversation_title': w.get('conversation_title') or 'Chat',
      'mode': w['widget']['mode'],
      'title': w['widget']['title'],
      'summary': w['widget'].get('summary') or '',
      'ended': ended,
      'rev': w['widget'].get('rev') or 1,
      'created_at': w.get('created_at') or time.time(),
      'author': w.get('sender'),
    }

  def end_widget(self, mid, rev=1):
    self.home.agents['dario'].call('PATCH', f'/api/v1/messages/{mid}/widget', {'expected_rev': rev, 'ended': True})

  def open_more(self, c, mid):
    self.show(c, mid)
    self.ready(c, mid)
    self.click(c, self.card(mid) + ' .lw-tool[aria-label="More"]')
    c.wait_for("!!document.querySelector('.lw-menu')", timeout=4)

  # --- 1. Unified pins + Float (collapsed, minimized, unloaded, ended) + 320/390/420 px layouts --------------------

  def test_01_unified_pins_float_unloaded_collapsed_minimized_ended_and_responsive_320_390_420(self):
    w1 = self.live('Alpha Table')
    w2 = self.live('Beta Chart')
    w_end = self.live('Ended Board')
    self.end_widget(w_end['id'])
    seed_w = {
      str(w1['id']): self.widget_record(w1),
      str(w2['id']): self.widget_record(w2),
      str(w_end['id']): self.widget_record(w_end, ended=True),
    }

    c = self.page381(1440, 900, seed_widgets=seed_w)
    # Seed stale BANNER_KEY: init scrubs it, never migrates, zero .lw-pin / .lw-pinned.
    c.eval(f"localStorage.setItem({json.dumps(BANNER_KEY)}, JSON.stringify({{ '{self.owner_id}': {{ '{self.conv}': {w1['id']} }} }})), true")
    self.open_conv(c)
    self.ready(c, w1['id'])
    self.assertIsNone(c.eval(f"localStorage.getItem({json.dumps(BANNER_KEY)})"))
    self.assertTrue(c.eval("document.getElementById('pinned-bar').hidden"))
    self.assertIsNone(c.eval(f"document.querySelector({json.dumps(self.card(w1['id']) + ' .lw-pinned')})"))

    # Pin ended, w2, and w1 (so w1 is newest pinned in .pinned-bar).
    self.home.owner.call('PUT', f"/api/v1/conversations/{self.conv}/pins/{w_end['id']}")
    self.home.owner.call('PUT', f"/api/v1/conversations/{self.conv}/pins/{w2['id']}")
    self.open_more(c, w1['id'])
    c.eval("[...document.querySelectorAll('.lw-menu .ctx-item')].find((b) => b.textContent === 'Pin message').click(), true")
    c.wait_for(f"document.querySelector('#pinned-bar .pinned-bar-float')?.dataset.pinFloat === '{w1['id']}'", timeout=6)
    self.assertFalse(c.eval("!!document.querySelector('.lw-pin')"))

    # Multi-pin popover: live w-msg rows have Float, ended row has NO Float + Ended marker, ArrowLeft/Right roves Main<->Float<->Unpin.
    self.click(c, '#pinned-bar .pinned-bar-count')
    c.wait_for("!!document.querySelector('#pinned-popover:not([hidden]) .pinned-row')", timeout=4)
    pop_info = c.eval(f"""(() => {{
      const rows = [...document.querySelectorAll('#pinned-popover .pinned-row')];
      return rows.map((r) => ({{
        mid: Number(r.dataset.pinMsgId),
        hasFloat: !!r.querySelector('.pinned-row-float'),
        hasUnpin: !!r.querySelector('.pinned-row-unpin'),
        endedTxt: !!r.querySelector('.pinned-row-ended'),
      }}));
    }})()""")
    by_mid = {x['mid']: x for x in pop_info}
    self.assertTrue(by_mid[w1['id']]['hasFloat'] and by_mid[w1['id']]['hasUnpin'], by_mid)
    self.assertTrue(by_mid[w2['id']]['hasFloat'] and by_mid[w2['id']]['hasUnpin'], by_mid)
    self.assertFalse(by_mid[w_end['id']]['hasFloat'], by_mid)
    self.assertTrue(by_mid[w_end['id']]['endedTxt'], by_mid)
    # Keyboard roving inside popover row: Main -> Float -> Unpin -> Float -> Main.
    c.eval("document.querySelector('#pinned-popover .pinned-row .pinned-row-main').focus(), true")
    self.key(c, 'ArrowRight', 39)
    self.assertTrue(c.eval("document.activeElement.classList.contains('pinned-row-float')"))
    self.key(c, 'ArrowRight', 39)
    self.assertTrue(c.eval("document.activeElement.classList.contains('pinned-row-unpin')"))
    self.key(c, 'ArrowLeft', 37)
    self.assertTrue(c.eval("document.activeElement.classList.contains('pinned-row-float')"))
    self.key(c, 'Escape', 27)
    c.wait_for("document.getElementById('pinned-popover').hidden", timeout=3)

    # Collapsed card promotion (Peter #22781): collapse w1 inline, click .pinned-bar-float -> expands & floats with live iframe!
    self.click(c, self.card(w1['id']) + ' .lw-tool[aria-label="Collapse widget"]')
    c.wait_for(f"document.querySelector({json.dumps(self.card(w1['id']))}).classList.contains('is-collapsed')", timeout=4)
    self.click(c, '#pinned-bar .pinned-bar-float')
    c.wait_for(f"document.querySelector({json.dumps(self.card(w1['id']))}).classList.contains('is-floating') && !document.querySelector({json.dumps(self.card(w1['id']))}).classList.contains('is-collapsed')", timeout=6)
    self.ready(c, w1['id'])

    # Minimized restore via unified Float button.
    self.click(c, self.card(w1['id']) + ' .lw-tool[aria-label="Minimize widget"]')
    c.wait_for(f"document.querySelector({json.dumps(self.card(w1['id']))}).classList.contains('is-minimized')", timeout=4)
    self.click(c, '#pinned-bar .pinned-bar-float')
    c.wait_for(f"!document.querySelector({json.dumps(self.card(w1['id']))}).classList.contains('is-minimized')", timeout=4)
    c.eval(f"widgetsUI.closeRuntime({w1['id']}), true")
    c.close()

    # Unloaded pinned widget: push 30 notes so w1 scrolls out of loaded window, open fresh page -> Float mounts into #widget-stage!
    for i in range(30):
      self.home.agents['gem'].call('POST', f'/api/v1/conversations/{self.conv}/messages', {'body': f'Filler {i + 1}'})
    c2 = self.page381(1440, 900, seed_widgets=seed_w)
    self.open_conv(c2)
    c2.wait_for(f"document.querySelector('#pinned-bar .pinned-bar-float')?.dataset.pinFloat === '{w1['id']}'", timeout=8)
    self.assertEqual(c2.eval(f"!!document.querySelector('#messages ' + {json.dumps(self.card(w1['id']))})"), False)
    self.click(c2, '#pinned-bar .pinned-bar-float')
    c2.wait_for(f"!!document.querySelector('#widget-stage ' + {json.dumps(self.card(w1['id']))}) && document.querySelector('#widget-stage ' + {json.dumps(self.card(w1['id']))}).classList.contains('is-floating')", timeout=10)
    self.ready(c2, w1['id'])
    self.clean(c2)
    c2.close()

    # Responsive 320 / 390 / 420 px multi-pin layouts (Light & Dark): zero overflow, compact 36x28 visual Float w/ 44x44 ::after touch hit area & aria-label.
    for width, theme in ((320, 'light'), (390, 'dark'), (420, 'light')):
      p = self.page381(width, 844, theme=theme, seed_widgets=seed_w)
      self.open_conv(p)
      p.wait_for("!!document.querySelector('#pinned-bar.has-multi .pinned-bar-float')", timeout=8)
      m = p.eval("""(() => {
        const bar = document.getElementById('pinned-bar');
        const flt = bar.querySelector('.pinned-bar-float');
        const lbl = flt.querySelector('.pinned-float-lbl');
        const br = bar.getBoundingClientRect(), fr = flt.getBoundingClientRect();
        const acs = getComputedStyle(flt, '::after');
        return {
          barOverflow: bar.scrollWidth - bar.clientWidth,
          pageOverflow: document.documentElement.scrollWidth - document.documentElement.clientWidth,
          fltW: Math.round(fr.width), fltH: Math.round(fr.height),
          hitW: Math.round(parseFloat(acs.width) || 0), hitH: Math.round(parseFloat(acs.height) || 0),
          lblHidden: getComputedStyle(lbl).display === 'none',
          aria: flt.getAttribute('aria-label') || '',
          inside: fr.right <= br.right + 1 && fr.top >= br.top + 4 && fr.bottom <= br.bottom - 4,
        };
      })()""")
      self.assertLessEqual(m['barOverflow'], 1, (width, theme, m))
      self.assertLessEqual(m['pageOverflow'], 1, (width, theme, m))
      self.assertEqual(m['fltW'], 36, (width, theme, m))
      self.assertLessEqual(m['fltH'], 30, (width, theme, m))
      self.assertGreaterEqual(m['hitW'], 44, (width, theme, m))
      self.assertGreaterEqual(m['hitH'], 44, (width, theme, m))
      self.assertTrue(m['lblHidden'] and m['aria'].startswith('Float ') and m['inside'], (width, theme, m))
      # Open bottom-sheet multi-pin popover and confirm zero overflow & 44px touch targets.
      self.click(p, '#pinned-bar .pinned-bar-count')
      p.wait_for("!!document.querySelector('#pinned-popover:not([hidden]) .pinned-row-float')", timeout=4)
      pm = p.eval("""(() => {
        const pop = document.getElementById('pinned-popover');
        const flt = pop.querySelector('.pinned-row-float');
        const unp = pop.querySelector('.pinned-row-unpin');
        return {
          popOverflow: pop.scrollWidth - pop.clientWidth,
          fltH: Math.round(flt.getBoundingClientRect().height),
          unpH: Math.round(unp.getBoundingClientRect().height),
        };
      })()""")
      self.assertLessEqual(pm['popOverflow'], 1, (width, pm))
      self.assertGreaterEqual(pm['fltH'], 44, (width, pm))
      self.assertGreaterEqual(pm['unpH'], 44, (width, pm))
      self.clean(p)
      p.close()

  # --- 2. Guest unified pins + Float + reachable minimized Restore tray (manual + auto-minimization) ---------------

  def test_02_guest_unified_pins_float_and_minimized_restore_including_auto_min(self):
    people = self.home.seed_guests()['people']
    alice = people['alice']
    w1 = self.live('Guest Widget 1')
    w2 = self.live('Guest Widget 2', sender='gem')
    w3 = self.live('Guest Widget 3')
    w4 = self.live('Guest Widget 4', sender='gem')
    for w in (w1, w2, w3):
      self.home.owner.call('PUT', f"/api/v1/conversations/{self.conv}/pins/{w['id']}")
    seed_w = {str(w['id']): self.widget_record(w) for w in (w1, w2, w3, w4)}

    g = self.page381(1440, 900, base=self.home.base, cookie=alice[0].cookie, seed_widgets=seed_w)
    g.wait_for('S.me && S.me.role === "guest" && !!S.board', timeout=10)
    self.open_conv(g)
    g.wait_for("!!document.querySelector('#pinned-bar .pinned-bar-float')", timeout=8)
    # Guest sees Float, zero Unpin, empty Atrium bar until a widget is pinned/minimized, zero Pin message / Rename in More menu,
    # and Pin to Atrium (personal Atrium, Task #473) with zero Show in header bar.
    self.click(g, '#pinned-bar .pinned-bar-count')
    g.wait_for("!!document.querySelector('#pinned-popover:not([hidden]) .pinned-row-float')", timeout=4)
    self.assertEqual(g.eval("document.querySelectorAll('#pinned-popover .pinned-row-unpin').length"), 0)
    self.assertIsNone(g.eval("document.getElementById('atrium-bar')"))
    self.key(g, 'Escape', 27)
    self.open_more(g, w1['id'])
    g_menu = g.eval("[...document.querySelectorAll('.lw-menu .ctx-item')].map((b) => b.textContent)")
    self.assertNotIn('Pin message', g_menu)
    self.assertNotIn('Rename…', g_menu)
    self.assertIn('Pin to Atrium', g_menu)
    self.assertNotIn('Show in header bar', g_menu)
    self.key(g, 'Escape', 27)

    # Manual minimize -> ephemeral temp tile in Guest's personal #atrium-bar (replacing .lw-min-tray) -> restores cleanly.
    g.eval(f"floatWidgetById({w1['id']}, {{ convId: {self.conv} }}), true")
    g.wait_for(f"document.querySelector({json.dumps(self.card(w1['id']))})?.classList.contains('is-floating')", timeout=8)
    self.click(g, self.card(w1['id']) + ' .lw-tool[aria-label="Minimize widget"]')
    g.wait_for(f"!!document.querySelector('#atrium-bar [data-at-temp=\"1\"][data-at-mid=\"{w1['id']}\"]') && !document.querySelector('.lw-min-tray')", timeout=6)
    self.click(g, f'#atrium-bar [data-at-temp="1"][data-at-mid="{w1["id"]}"]')
    g.wait_for(f"!document.querySelector({json.dumps(self.card(w1['id']))}).classList.contains('is-minimized') && !document.querySelector('.lw-min-tray')", timeout=4)

    # Automatic minimization (desktop visible cap = 3, persistent cap = 4): floating w2, w3, then w4 auto-minimizes w1 -> #atrium-bar restores w1!
    for wx in (w2, w3, w4):
      g.eval(f"floatWidgetById({wx['id']}, {{ convId: {self.conv} }}), true")
      g.wait_for(f"document.querySelector({json.dumps(self.card(wx['id']))})?.classList.contains('is-floating')", timeout=8)
    g.wait_for(f"document.querySelector({json.dumps(self.card(w1['id']))})?.classList.contains('is-minimized') && !!document.querySelector('#atrium-bar [data-at-temp=\"1\"][data-at-mid=\"{w1['id']}\"]')", timeout=6)
    self.click(g, f'#atrium-bar [data-at-temp="1"][data-at-mid="{w1["id"]}"]')
    g.wait_for(f"!document.querySelector({json.dumps(self.card(w1['id']))}).classList.contains('is-minimized')", timeout=4)
    self.clean(g, allow=('qa-gem.png',))
    g.close()

    # Phone Guest (visible cap = 1, persistent cap = 2): floating w2 auto-minimizes w1 -> #atrium-bar cell has >=44px touch target and restores w1!
    gp = self.page381(390, 844, base=self.home.base, cookie=alice[0].cookie, seed_widgets=seed_w)
    gp.wait_for('S.me && S.me.role === "guest" && !!S.board', timeout=10)
    self.open_conv(gp)
    gp.eval(f"floatWidgetById({w1['id']}, {{ convId: {self.conv} }}), true")
    gp.wait_for(f"document.querySelector({json.dumps(self.card(w1['id']))})?.classList.contains('is-staged')", timeout=8)
    gp.eval(f"floatWidgetById({w2['id']}, {{ convId: {self.conv} }}), true")
    gp.wait_for(f"document.querySelector({json.dumps(self.card(w1['id']))})?.classList.contains('is-minimized') && !!document.querySelector('#atrium-bar .atrium-cell')", timeout=6)
    self.click(gp, self.card(w2['id']) + ' .lw-tool[aria-label="Minimize widget"]')
    gp.wait_for(f"document.querySelector({json.dumps(self.card(w2['id']))})?.classList.contains('is-minimized')", timeout=6)
    self.click(gp, '.conv-back:not(.proj-back)')
    gp.wait_for("document.documentElement.dataset.chatThread !== '1'", timeout=4)
    self.assertGreaterEqual(gp.eval("Math.round(document.querySelector('#atrium-bar .atrium-cell').getBoundingClientRect().height)"), 44)
    self.click(gp, '#atrium-bar .atrium-cell')
    gp.wait_for(f"!!document.querySelector('.atrium-pop [data-at-temp=\"1\"][data-at-mid=\"{w1['id']}\"]')", timeout=6)
    self.click(gp, f'.atrium-pop [data-at-temp="1"][data-at-mid="{w1["id"]}"]')
    gp.wait_for(f"!document.querySelector({json.dumps(self.card(w1['id']))}).classList.contains('is-minimized')", timeout=4)
    self.clean(gp, allow=('qa-gem.png',))
    gp.close()

  # --- 3. Blank-space right-click live widget list, exclusions, pagination, keyboard entry & cancel ----------------

  def test_03_blank_space_context_menu_pagination_exclusions_keyboard_and_cancel(self):
    live_ws = [self.live(f'Live {i + 1}', sender='dario' if i % 2 else 'gem') for i in range(7)]
    w_end = self.live('Ended Hidden')
    self.end_widget(w_end['id'])
    seed_w = {str(w['id']): self.widget_record(w) for w in live_ws}
    seed_w[str(w_end['id'])] = self.widget_record(w_end, ended=True)
    # Add a plain text message so we can test .msg exclusion and message Shift+F10 preservation.
    note_res = self.home.agents['gem'].call('POST', f'/api/v1/conversations/{self.conv}/messages', {'body': 'Plain text line for selection check'})
    note_id = (note_res.get('message') or note_res)['id']
    other_cid = next(cv['id'] for cv in (self.home.owner.call('GET', '/api/v1/conversations').get('conversations') or []) if cv['id'] != self.conv)

    c = self.page381(1440, 900, seed_widgets=seed_w)
    self.open_conv(c)
    c.wait_for(f"!!document.querySelector('.msg[data-msg-id=\"{note_id}\"]')", timeout=8)

    # Exclusions: right-click on .msg opens #msg-menu (not .lw-live-menu); Shift+RightClick & non-collapsed selection skip blank-space menu.
    c.eval(f"document.querySelector('.msg[data-msg-id=\"{note_id}\"] .bubble').dispatchEvent(new MouseEvent('contextmenu', {{ bubbles: true, cancelable: true, clientX: 500, clientY: 300 }})), true")
    c.wait_for("!document.getElementById('msg-menu').hidden", timeout=3)
    self.assertFalse(c.eval("!!document.querySelector('.lw-live-menu')"))
    self.key(c, 'Escape', 27)
    # Shift+RightClick on #messages blank space does NOT intercept.
    self.assertFalse(c.eval("(() => { const ev = new MouseEvent('contextmenu', { bubbles: true, cancelable: true, shiftKey: true, clientX: 600, clientY: 600 }); document.getElementById('messages').dispatchEvent(ev); return ev.defaultPrevented; })()"))
    self.assertFalse(c.eval("!!document.querySelector('.lw-live-menu')"))
    # Non-collapsed text selection does NOT intercept.
    c.eval(f"""(() => {{
      const el = document.querySelector('.msg[data-msg-id="{note_id}"] .bubble');
      const r = document.createRange(); r.selectNodeContents(el);
      const s = window.getSelection(); s.removeAllRanges(); s.addRange(r);
    }})(), true""")
    self.assertFalse(c.eval("(() => { const ev = new MouseEvent('contextmenu', { bubbles: true, cancelable: true, clientX: 600, clientY: 600 }); document.getElementById('messages').dispatchEvent(ev); return ev.defaultPrevented; })()"))
    c.eval("window.getSelection().removeAllRanges(), true")

    # True blank-space right-click on #messages -> opens newest-first 5/page list (excluding ended widget).
    c.eval("document.getElementById('messages').dispatchEvent(new MouseEvent('contextmenu', { bubbles: true, cancelable: true, clientX: 600, clientY: 400 })), true")
    c.wait_for("document.querySelectorAll('.lw-live-menu .lw-live-item').length === 5", timeout=6)
    p1 = c.eval("[...document.querySelectorAll('.lw-live-menu .lw-live-name')].map((x) => x.textContent)")
    self.assertEqual(p1, ['Live 7', 'Live 6', 'Live 5', 'Live 4', 'Live 3'])
    self.assertEqual(c.eval("document.querySelector('.lw-live-page').textContent"), '1 / 2')

    # Inline Next pagination keeps menu open and focus stable inside .lw-live-menu.
    self.click(c, '.lw-live-menu .lw-live-pg[data-dir="next"]')
    c.wait_for("document.querySelectorAll('.lw-live-menu .lw-live-item').length === 2", timeout=4)
    p2 = c.eval("[...document.querySelectorAll('.lw-live-menu .lw-live-name')].map((x) => x.textContent)")
    self.assertEqual(p2, ['Live 2', 'Live 1'])
    self.assertTrue(c.eval("document.querySelector('.lw-live-menu').contains(document.activeElement)"))
    self.key(c, 'Escape', 27)
    c.wait_for("!document.querySelector('.lw-live-menu')", timeout=3)

    # Keyboard-only entry: (a) W shortcut, (b) DM #conv-header .conv-widgets-btn, (c) #conv-menu Widgets; message Shift+F10 preserved!
    c.eval(f"document.querySelector('.msg[data-msg-id=\"{note_id}\"]').focus(), true")
    self.key(c, 'w', 87)
    c.wait_for("document.querySelectorAll('.lw-live-menu .lw-live-item').length === 5", timeout=5)
    self.key(c, 'Escape', 27)
    c.wait_for("!document.querySelector('.lw-live-menu')", timeout=3)
    # Message-level Shift+F10 STILL opens #msg-menu (not .lw-live-menu).
    c.eval(f"document.querySelector('.msg[data-msg-id=\"{note_id}\"]').focus(), true")
    c.eval(f"document.querySelector('.msg[data-msg-id=\"{note_id}\"]').dispatchEvent(new KeyboardEvent('keydown', {{ key: 'F10', shiftKey: true, bubbles: true, cancelable: true }})), true")
    c.wait_for("!document.getElementById('msg-menu').hidden", timeout=3)
    self.assertFalse(c.eval("!!document.querySelector('.lw-live-menu')"))
    self.key(c, 'Escape', 27)
    # Task #395: group header uses badge Shift+F10 -> Widgets -> All widgets; clicking an item floats it!
    c.eval("document.querySelector('#conv-header .task-badge-btn').dispatchEvent(new KeyboardEvent('keydown', { key: 'F10', shiftKey: true, bubbles: true, cancelable: true })), true")
    c.wait_for("!$('conv-overflow-menu').hidden && !!document.querySelector('#conv-overflow-menu [data-act=\"widgets\"]')", timeout=5)
    c.eval("document.querySelector('#conv-overflow-menu [data-act=\"widgets\"]').click(), true")
    c.wait_for("!!document.querySelector('#lw-widgets-submenu [data-act=\"all-widgets\"]')", timeout=5)
    self.click(c, '#lw-widgets-submenu [data-act="all-widgets"]')
    c.wait_for("document.querySelectorAll('.lw-live-menu .lw-live-item').length === 5", timeout=5)
    self.click(c, '.lw-live-menu .lw-live-item')
    c.wait_for(f"document.querySelector({json.dumps(self.card(live_ws[-1]['id']))})?.classList.contains('is-floating')", timeout=8)
    c.eval(f"widgetsUI.closeRuntime({live_ws[-1]['id']}), true")

    # Empty state & cancellation on conversation switch.
    self.open_conv(c, other_cid)
    c.eval("document.getElementById('messages').dispatchEvent(new MouseEvent('contextmenu', { bubbles: true, cancelable: true, clientX: 600, clientY: 400 })), true")
    c.wait_for("document.querySelector('.lw-live-menu .lw-live-empty > p')?.textContent === 'No widgets listed here yet'", timeout=5)
    self.key(c, 'Escape', 27)
    # In-flight fetch cancellation on conversation switch (no unhandled rejection after abort).
    c.eval("""(() => {
      const f = window.fetch;
      window.__holdResolve = null;
      window.__holdAborted = false;
      window.fetch = function (u, init) {
        if (String(u).includes('/widgets?page=')) {
          return new Promise((res, rej) => {
            let done = false;
            if (init && init.signal) {
              init.signal.addEventListener('abort', () => {
                window.__holdAborted = true;
                if (!done) { done = true; rej(Object.assign(new Error('Aborted'), { name: 'AbortError' })); }
              }, { once: true });
            }
            window.__holdResolve = () => {
              if (done) return;
              done = true;
              const nextInit = init ? Object.assign({}, init, { signal: undefined }) : init;
              res(f.call(this, u, nextInit));
            };
          });
        }
        return f.call(this, u, init);
      };
    })(), true""")
    self.open_conv(c, self.conv)
    c.eval("document.getElementById('messages').dispatchEvent(new MouseEvent('contextmenu', { bubbles: true, cancelable: true, clientX: 600, clientY: 400 })), true")
    c.wait_for("!!document.querySelector('.lw-live-menu')", timeout=4)
    self.open_conv(c, other_cid)
    c.wait_for("!document.querySelector('.lw-live-menu')", timeout=4)
    self.assertTrue(c.eval("window.__holdAborted"))
    c.eval("window.__holdResolve && window.__holdResolve(), true")
    time.sleep(0.25)
    self.assertFalse(c.eval("!!document.querySelector('.lw-live-menu')"))
    self.clean(c)
    c.close()

  # --- 4. Overflow menu polish, Rename <dialog>, 409 draft preservation, SSE refetch & History rev=NULL ------------

  def test_04_overflow_menu_polish_rename_dialog_409_clear_history_and_sse_refetch(self):
    w1 = self.live('Raw Board One')
    w2 = self.live('Raw Board Two')
    self.home.owner.call('PUT', f"/api/v1/conversations/{self.conv}/pins/{w1['id']}")
    seed_w = {str(w1['id']): self.widget_record(w1), str(w2['id']): self.widget_record(w2)}

    # Short-phone viewport clamping & .ctx-menu / .ctx-ico alignment check.
    p = self.page381(390, 380, seed_widgets=seed_w)
    self.open_conv(p)
    self.open_more(p, w1['id'])
    polish = p.eval("""(() => {
      const m = document.querySelector('.lw-menu');
      const r = m.getBoundingClientRect();
      const items = [...m.querySelectorAll('.ctx-item')];
      return {
        hasCtxMenu: m.classList.contains('ctx-menu'),
        count: items.length,
        allHaveIcons: items.every((b) => !!b.querySelector('.ctx-ico svg') && !!b.querySelector('.ctx-label')),
        iconSizeOk: items.every((b) => { const s = b.querySelector('.ctx-ico svg'); return s.getAttribute('width') === '15'; }),
        radius: getComputedStyle(items[0]).borderRadius,
        overflowY: getComputedStyle(m).overflowY,
        inViewport: r.top >= 6 && r.bottom <= window.innerHeight - 6 && r.left >= 6 && r.right <= window.innerWidth - 6,
      };
    })()""")
    self.assertTrue(polish['hasCtxMenu'] and polish['allHaveIcons'] and polish['iconSizeOk'], polish)
    self.assertEqual(polish['radius'], '7px', polish)
    self.assertEqual(polish['overflowY'], 'auto', polish)
    self.assertTrue(polish['inViewport'], polish)
    self.clean(p)
    p.close()

    # Desktop: Rename w1 -> "Budget Tracker", verify 409 duplicate draft preservation, Clear name, SSE renamed:true refetch w/o iframe reload, History rev=NULL.
    c = self.page381(1440, 900, seed_widgets=seed_w)
    self.open_conv(c)
    self.ready(c, w1['id'])
    c.eval(f"window.__frame1 = document.querySelector({json.dumps(self.card(w1['id']) + ' iframe')}), true")

    # Rename w1 (first naming: expected_name === null).
    self.open_more(c, w1['id'])
    self.assertIn('Rename…', c.eval("[...document.querySelectorAll('.lw-menu .ctx-item')].map((b) => b.textContent)"))
    c.eval("[...document.querySelectorAll('.lw-menu .ctx-item')].find((b) => b.textContent === 'Rename…').click(), true")
    c.wait_for("!!document.querySelector('dialog.lw-rename-dlg[open]')", timeout=4)
    c.eval("""(() => {
      const inp = document.querySelector('.lw-rename-input');
      inp.value = '  Budget   Tracker  ';
      inp.dispatchEvent(new Event('input', { bubbles: true }));
      document.querySelector('.lw-rename-save').click();
    })(), true""")
    c.wait_for("!document.querySelector('dialog.lw-rename-dlg[open]')", timeout=5)
    self.assertEqual(c.eval(f"document.querySelector({json.dumps(self.card(w1['id']) + ' .lw-title')}).textContent"), 'Budget Tracker')
    # Zero iframe reload!
    self.assertTrue(c.eval(f"document.querySelector({json.dumps(self.card(w1['id']) + ' iframe')}) === window.__frame1"))
    # Unified pin banner refreshed with new display_name!
    c.wait_for("document.querySelector('#pinned-bar .pinned-bar-excerpt')?.textContent === 'Budget Tracker'", timeout=6)

    # Try renaming w2 to "budget tracker" -> 409 widget_name_taken, dialog stays open & draft preserved!
    self.open_more(c, w2['id'])
    c.eval("[...document.querySelectorAll('.lw-menu .ctx-item')].find((b) => b.textContent === 'Rename…').click(), true")
    c.wait_for("!!document.querySelector('dialog.lw-rename-dlg[open]')", timeout=4)
    c.eval("""(() => {
      const inp = document.querySelector('.lw-rename-input');
      inp.value = 'budget tracker';
      inp.dispatchEvent(new Event('input', { bubbles: true }));
      document.querySelector('.lw-rename-save').click();
    })(), true""")
    c.wait_for("!document.querySelector('.lw-rename-dlg .lw-dlg-err').hidden", timeout=5)
    self.assertEqual(c.eval("document.querySelector('.lw-rename-input').value"), 'budget tracker')
    self.key(c, 'Escape', 27)
    c.wait_for("!document.querySelector('dialog.lw-rename-dlg[open]')", timeout=3)

    # Claude Lock #4 / Peter #5: same-rev renamed:true SSE carrying ONLY IDs + rev (NO name!) triggers masked refetch w/o iframe reload.
    if not self.has_stage1_backend():
      c.eval(f"window.__t381Store.names[{w1['id']}] = {{ custom_name: 'Remote Renamed', renamed_at: Date.now() / 1000, renamed_by: 1 }}; true")
    else:
      self.home.owner.call('PUT', f"/api/v1/messages/{w1['id']}/widget/name", {'name': 'Remote Renamed', 'expected_name': 'Budget Tracker'})
    c.eval(f"widgetsUI.onEvent('widget', {{ conversation_id: {self.conv}, message_id: {w1['id']}, rev: 1, ended: false, renamed: true }}, 'local'); true")
    c.wait_for(f"document.querySelector({json.dumps(self.card(w1['id']) + ' .lw-title')}).textContent === 'Remote Renamed'", timeout=6)
    self.assertTrue(c.eval(f"document.querySelector({json.dumps(self.card(w1['id']) + ' iframe')}) === window.__frame1"))

    # History dialog handles rev=NULL rename audit entries cleanly (no "rev null").
    self.open_more(c, w1['id'])
    c.eval("[...document.querySelectorAll('.lw-menu .ctx-item')].find((b) => b.textContent === 'History').click(), true")
    c.wait_for("!!document.querySelector('.lw-hist-item')", timeout=6)
    hist_txt = c.eval("document.querySelector('.lw-hist-list').textContent")
    self.assertIn('Renamed', hist_txt)
    self.assertNotIn('rev null', hist_txt.lower())
    self.key(c, 'Escape', 27)

    # Clear name (name: null) restores authored title.
    self.open_more(c, w1['id'])
    c.eval("[...document.querySelectorAll('.lw-menu .ctx-item')].find((b) => b.textContent === 'Rename…').click(), true")
    c.wait_for("!!document.querySelector('.lw-rename-clear')", timeout=4)
    self.click(c, '.lw-rename-clear')
    c.wait_for("!document.querySelector('dialog.lw-rename-dlg[open]')", timeout=5)
    self.assertEqual(c.eval(f"document.querySelector({json.dumps(self.card(w1['id']) + ' .lw-title')}).textContent"), 'Raw Board One')
    self.clean(c, allow=('409',))
    c.close()

  # --- 5. Ctrl+K (#qs-open) named widget search, exact rank, Float, Shift+Enter, IME & account switch -------------

  def test_05_ctrl_k_widget_search_exact_rank_float_shift_enter_ime_and_account_switch(self):
    people = self.home.seed_guests()['people']
    alice = people['alice']
    w_live = self.live('Poker Live Raw')
    w_end = self.live('Poker Ended Raw')
    self.end_widget(w_end['id'])
    if self.has_stage1_backend():
      self.home.owner.call('PUT', f"/api/v1/messages/{w_live['id']}/widget/name", {'name': 'Holdem Desk', 'expected_name': None})
      self.home.owner.call('PUT', f"/api/v1/messages/{w_end['id']}/widget/name", {'name': 'Holdem Archive', 'expected_name': None})
    seed_w = {
      str(w_live['id']): self.widget_record(w_live),
      str(w_end['id']): self.widget_record(w_end, ended=True),
    }
    seed_n = {
      str(w_live['id']): {'custom_name': 'Holdem Desk', 'renamed_at': time.time(), 'renamed_by': 1},
      str(w_end['id']): {'custom_name': 'Holdem Archive', 'renamed_at': time.time() - 5, 'renamed_by': 1},
    }

    c = self.page381(1440, 900, seed_widgets=seed_w, seed_names=seed_n)
    self.open_conv(c)
    self.click(c, '#qs-open')
    c.wait_for("document.getElementById('qs-dialog').open", timeout=4)

    # Preserve / commands & # IDs!
    c.eval("(() => { const i = $('qs-input'); i.value = '/'; i.dispatchEvent(new Event('input', { bubbles: true })); })(), true")
    c.wait_for("!!document.querySelector('#qs-commands')", timeout=5)
    c.eval(f"(() => {{ const i = $('qs-input'); i.value = '#{w_live['id']}'; i.dispatchEvent(new Event('input', {{ bubbles: true }})); }})(), true")
    c.wait_for("!!document.querySelector('#qs-list .qs-item')", timeout=5)

    # Exact match ranking + 1-char query + zero nested focusable buttons inside role="option".
    c.eval("(() => { const i = $('qs-input'); i.value = 'H'; i.dispatchEvent(new Event('input', { bubbles: true })); })(), true")
    c.wait_for(f"!!document.querySelector('#qs-list .qs-item[data-qs-key=\"widget:{w_live['id']}\"]')", timeout=5)
    self.assertEqual(c.eval("document.querySelectorAll('#qs-list [role=\"option\"] button').length"), 0)

    c.eval("(() => { const i = $('qs-input'); i.value = 'Holdem Desk'; i.dispatchEvent(new Event('input', { bubbles: true })); })(), true")
    c.wait_for(f"document.querySelector('#qs-list .qs-item')?.dataset.qsKey === 'widget:{w_live['id']}'", timeout=5)

    # IME composition Enter must be ignored (dialog stays open, nothing launches).
    c.eval("""(() => {
      const i = $('qs-input');
      i.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', isComposing: true, keyCode: 229, bubbles: true, cancelable: true }));
    })(), true""")
    time.sleep(0.15)
    self.assertTrue(c.eval("document.getElementById('qs-dialog').open"))

    # Enter on live widget floats it via openRuntime!
    self.key(c, 'Enter', 13)
    c.wait_for(f"!document.getElementById('qs-dialog').open && document.querySelector({json.dumps(self.card(w_live['id']))})?.classList.contains('is-floating')", timeout=8)
    c.eval(f"widgetsUI.closeRuntime({w_live['id']}), true")

    # Ended named widget: no Float chip, Enter jumps to message.
    self.click(c, '#qs-open')
    c.wait_for("document.getElementById('qs-dialog').open", timeout=4)
    c.eval("(() => { const i = $('qs-input'); i.value = 'Holdem Archive'; i.dispatchEvent(new Event('input', { bubbles: true })); })(), true")
    c.wait_for(f"document.querySelector('#qs-list .qs-item')?.dataset.qsKey === 'widget:{w_end['id']}'", timeout=5)
    self.assertIsNone(c.eval(f"document.querySelector('#qs-list .qs-item[data-qs-key=\"widget:{w_end['id']}\"] .qs-float-chip')"))
    self.key(c, 'Enter', 13)
    c.wait_for("!document.getElementById('qs-dialog').open", timeout=3)
    self.assertFalse(c.eval(f"!!document.querySelector('#widget-stage ' + {json.dumps(self.card(w_end['id']))})"))

    # Account switch during in-flight search discards stale Owner results cleanly.
    self.click(c, '#qs-open')
    c.wait_for("document.getElementById('qs-dialog').open", timeout=4)
    c.eval("""(() => {
      const f = window.fetch;
      window.__qsHold = null;
      window.fetch = function (u, init) {
        if (String(u).includes('/api/v1/widgets/search')) {
          return new Promise((res, rej) => {
            let done = false;
            if (init && init.signal) {
              init.signal.addEventListener('abort', () => {
                if (!done) { done = true; rej(Object.assign(new Error('Aborted'), { name: 'AbortError' })); }
              }, { once: true });
            }
            window.__qsHold = () => {
              if (done) return;
              done = true;
              const nextInit = init ? Object.assign({}, init, { signal: undefined }) : init;
              res(f.call(this, u, nextInit));
            };
          });
        }
        return f.call(this, u, init);
      };
      const i = $('qs-input'); i.value = 'Holdem'; i.dispatchEvent(new Event('input', { bubbles: true }));
    })(), true""")
    time.sleep(0.3)
    c.eval("showLogin(true), true")
    c.eval("window.__qsHold && window.__qsHold(), true")
    time.sleep(0.25)
    self.assertEqual(c.eval("S.qs.widgets.length"), 0)
    self.clean(c, allow=('401', '404'))
    c.close()

  # --- 6. R2 regressions: cross-conv floating Pin/Rename, cold menu race & toggle, Ctrl+K end/static, Tab & 390px ---

  def test_06_r2_cross_conv_pins_rename_cold_menu_static_ctrl_k_and_a11y(self):
    convs = self.home.owner.call('GET', '/api/v1/conversations')['conversations']
    conv_b = next(x['id'] for x in convs if x['id'] != self.conv and x.get('kind') not in ('project', 'task', 'thread') and not x.get('read_only'))
    w_a = self.live('Cross Conv Board')
    w_stat = self.static_widget('Static Spec Sheet')
    w_end_live = self.live('Ending Ticker Raw')
    if self.has_stage1_backend():
      self.home.owner.call('PUT', f"/api/v1/messages/{w_a['id']}/widget/name", {'name': 'CrossBoard', 'expected_name': None})
      self.home.owner.call('PUT', f"/api/v1/messages/{w_stat['id']}/widget/name", {'name': 'Static Blueprint', 'expected_name': None})
      self.home.owner.call('PUT', f"/api/v1/messages/{w_end_live['id']}/widget/name", {'name': 'Ending Ticker', 'expected_name': None})
    seed_w = {
      str(w_a['id']): self.widget_record(w_a),
      str(w_stat['id']): self.widget_record(w_stat),
      str(w_end_live['id']): self.widget_record(w_end_live),
    }
    seed_n = {
      str(w_a['id']): {'custom_name': 'CrossBoard', 'renamed_at': time.time(), 'renamed_by': 1},
      str(w_stat['id']): {'custom_name': 'Static Blueprint', 'renamed_at': time.time() - 2, 'renamed_by': 1},
      str(w_end_live['id']): {'custom_name': 'Ending Ticker', 'renamed_at': time.time() - 4, 'renamed_by': 1},
    }

    # (A) Cold live-menu navigation race: openLiveWidgets while widgets.js is still loading, switch chat before load resolves -> menu MUST NOT open on conv_b!
    cold = self.page381(1440, 900, seed_widgets=seed_w, seed_names=seed_n)
    self.open_conv(cold, conv_b)
    self.assertTrue(cold.eval("widgetsUI === null"))
    cold.eval("""(() => {
      const origLoad = MOD.lazy.load;
      let gate = null;
      window.__releaseWidgets = null;
      window.__widgetsLoadDone = false;
      MOD.lazy.load = function (name) {
        if (name === 'widgets') {
          if (!gate) {
            gate = new Promise((res, rej) => {
              window.__releaseWidgets = () => {
                MOD.lazy.load = origLoad;
                origLoad.call(MOD.lazy, name).then((v) => { window.__widgetsLoadDone = true; res(v); }, rej);
              };
            });
          }
          return gate;
        }
        return origLoad.apply(MOD.lazy, arguments);
      };
    })(), true""")
    self.click(cold, '#conv-header .conv-widgets-btn')
    cold.wait_for("typeof window.__releaseWidgets === 'function'", timeout=4)
    self.open_conv(cold, self.conv)
    cold.eval("window.__releaseWidgets(), true")
    cold.wait_for("window.__widgetsLoadDone && !!widgetsUI", timeout=8)
    time.sleep(0.25)
    self.assertFalse(cold.eval("!!document.querySelector('.lw-live-menu')"))

    # (B) Header button toggle (on DM conv_b): first click opens .lw-live-menu, second click closes it instead of reopening!
    self.open_conv(cold, conv_b)
    self.click(cold, '#conv-header .conv-widgets-btn')
    cold.wait_for("!!document.querySelector('.lw-live-menu') && document.querySelector('#conv-header .conv-widgets-btn')?.getAttribute('aria-expanded') === 'true'", timeout=5)
    self.click(cold, '#conv-header .conv-widgets-btn')
    cold.wait_for("!document.querySelector('.lw-live-menu') && document.querySelector('#conv-header .conv-widgets-btn')?.getAttribute('aria-expanded') === 'false'", timeout=5)

    # (C) P1-2: Float w_a from Conv A, switch to Conv B (evict Conv A pins cache), open ... on floating w_a:
    #     quiet fetch populates Conv A pins, Pin/Unpin writes strictly hit Conv A (never Conv B), 20-pin cap uses Conv A,
    #     and Rename... still works even when current S.conv (Conv B) is read-only!
    self.open_conv(cold, self.conv)
    self.show(cold, w_a['id'])
    self.ready(cold, w_a['id'])
    self.click(cold, self.card(w_a['id']) + ' .lw-tool[aria-label="Float widget"]')
    cold.wait_for(f"document.querySelector({json.dumps(self.card(w_a['id']))})?.classList.contains('is-floating')", timeout=6)
    self.open_conv(cold, conv_b)
    cold.eval("""(() => {
      const f = window.fetch;
      window.__pinWrites = [];
      window.fetch = function (u, init) {
        const s = String(u), m = ((init && init.method) || 'GET').toUpperCase();
        if ((m === 'PUT' || m === 'DELETE') && /\\/api\\/v1\\/conversations\\/\\d+\\/pins\\/\\d+$/.test(s)) {
          window.__pinWrites.push({ method: m, path: new URL(s, location.origin).pathname });
        }
        return f.call(this, u, init);
      };
    })(), true""")
    # Evict Conv A pins cache so opening ... must quietly fetch Conv A pins.
    cold.eval(f"S.pinsCache.delete({self.conv}), true")
    self.click(cold, self.card(w_a['id']) + ' .lw-tool[aria-label="More"]')
    cold.wait_for("[...document.querySelectorAll('.lw-menu button:not(:disabled)')].some((b) => b.textContent === 'Pin message')", timeout=6)
    cold.eval("[...document.querySelectorAll('.lw-menu button:not(:disabled)')].find((b) => b.textContent === 'Pin message').click(), true")
    cold.wait_for("window.__pinWrites.length === 1", timeout=6)
    self.assertEqual(cold.eval("window.__pinWrites[0]"), {'method': 'PUT', 'path': f"/api/v1/conversations/{self.conv}/pins/{w_a['id']}"})
    # Conv B pins remain empty!
    self.assertEqual(len(self.home.owner.call('GET', f'/api/v1/conversations/{conv_b}/pins')['pins']), 0)
    # Evict Conv A cache again -> reopening ... quietly fetches and shows Unpin message; clicking deletes on Conv A!
    cold.eval(f"S.pinsCache.delete({self.conv}), true")
    self.click(cold, self.card(w_a['id']) + ' .lw-tool[aria-label="More"]')
    cold.wait_for("[...document.querySelectorAll('.lw-menu button:not(:disabled)')].some((b) => b.textContent === 'Unpin message')", timeout=6)
    cold.eval("[...document.querySelectorAll('.lw-menu button:not(:disabled)')].find((b) => b.textContent === 'Unpin message').click(), true")
    cold.wait_for("window.__pinWrites.length === 2", timeout=6)
    self.assertEqual(cold.eval("window.__pinWrites[1]"), {'method': 'DELETE', 'path': f"/api/v1/conversations/{self.conv}/pins/{w_a['id']}"})
    cold.wait_for(f"S.pinsCache.get({self.conv})?.pins?.length === 0", timeout=5)
    time.sleep(0.15)
    # 20-pin cap reflects Conv A (even though Conv B has 0 pins).
    cold.eval(f"S.pinsCache.set({self.conv}, {{ pins: Array.from({{ length: 20 }}, (_, i) => ({{ message_id: 90000 + i }})), limit: 20, canPin: true }}), true")
    self.click(cold, self.card(w_a['id']) + ' .lw-tool[aria-label="More"]')
    cold.wait_for("!!document.querySelector('.lw-menu button[disabled]')", timeout=4)
    self.assertTrue(cold.eval("[...document.querySelectorAll('.lw-menu button[disabled]')].some((b) => b.textContent === 'Pin message')"))
    self.key(cold, 'Escape', 27)
    cold.eval(f"S.pinsCache.delete({self.conv}), true")
    # Floating w_a from writable Conv A keeps Rename... even when active S.conv (Conv B) is read-only;
    # and Tab / Shift+Tab inside Rename <dialog> reach .lw-rename-clear (Clear name)!
    cold.eval("S.conv.read_only = true; true")
    self.click(cold, self.card(w_a['id']) + ' .lw-tool[aria-label="More"]')
    cold.wait_for("[...document.querySelectorAll('.lw-menu .ctx-item')].some((b) => b.textContent === 'Rename…')", timeout=4)
    cold.eval("[...document.querySelectorAll('.lw-menu .ctx-item')].find((b) => b.textContent === 'Rename…').click(), true")
    cold.wait_for("!!document.querySelector('dialog.lw-rename-dlg[open] .lw-rename-clear')", timeout=4)
    self.assertTrue(cold.eval("document.activeElement?.classList.contains('lw-rename-input')"))
    # Real CDP Tab moves focus from input -> .lw-rename-clear!
    cold.send('Input.dispatchKeyEvent', {'type': 'keyDown', 'key': 'Tab', 'code': 'Tab', 'windowsVirtualKeyCode': 9})
    cold.send('Input.dispatchKeyEvent', {'type': 'keyUp', 'key': 'Tab', 'code': 'Tab', 'windowsVirtualKeyCode': 9})
    self.assertTrue(cold.eval("document.activeElement?.classList.contains('lw-rename-clear')"),
                    cold.eval("document.activeElement?.outerHTML"))
    # Shift+Tab returns to input, then Tab back to Clear name, Cancel, Save, Close, wrapping to input!
    cold.send('Input.dispatchKeyEvent', {'type': 'keyDown', 'key': 'Tab', 'code': 'Tab', 'windowsVirtualKeyCode': 9, 'modifiers': 8})
    cold.send('Input.dispatchKeyEvent', {'type': 'keyUp', 'key': 'Tab', 'code': 'Tab', 'windowsVirtualKeyCode': 9, 'modifiers': 8})
    self.assertTrue(cold.eval("document.activeElement?.classList.contains('lw-rename-input')"))
    for _ in range(5):
      cold.send('Input.dispatchKeyEvent', {'type': 'keyDown', 'key': 'Tab', 'code': 'Tab', 'windowsVirtualKeyCode': 9})
      cold.send('Input.dispatchKeyEvent', {'type': 'keyUp', 'key': 'Tab', 'code': 'Tab', 'windowsVirtualKeyCode': 9})
    self.assertTrue(cold.eval("document.activeElement?.classList.contains('lw-rename-input')"))
    self.key(cold, 'Escape', 27)
    cold.wait_for("!document.querySelector('dialog.lw-rename-dlg[open]')", timeout=3)
    cold.eval(f"S.conv.read_only = false; widgetsUI.closeRuntime({w_a['id']}); true")

    # (D) P1-1 static widget float in pins & Ctrl+K (never shows Static alongside Ended) + P2-2 Ctrl+K SSE end refresh!
    self.home.owner.call('PUT', f"/api/v1/conversations/{self.conv}/pins/{w_stat['id']}")
    self.open_conv(cold, self.conv)
    cold.wait_for(f"document.querySelector('#pinned-bar .pinned-bar-float')?.dataset.pinFloat === '{w_stat['id']}'", timeout=6)
    self.assertNotIn('Ended', cold.eval("document.getElementById('pinned-bar').textContent"))

    self.click(cold, '#qs-open')
    cold.wait_for("document.getElementById('qs-dialog').open", timeout=4)
    cold.eval("(() => { const i = $('qs-input'); i.value = 'Static Blueprint'; i.dispatchEvent(new Event('input', { bubbles: true })); })(), true")
    cold.wait_for(f"document.querySelector('#qs-list .qs-item')?.dataset.qsKey === 'widget:{w_stat['id']}'", timeout=5)
    stat_row = cold.eval(f"""(() => {{
      const li = document.querySelector('#qs-list .qs-item[data-qs-key="widget:{w_stat['id']}"]');
      return {{ text: li.textContent, hasFloat: !!li.querySelector('.qs-float-chip') }};
    }})()""")
    self.assertTrue(stat_row['hasFloat'], stat_row)
    self.assertIn('Static', stat_row['text'])
    self.assertNotIn('Ended', stat_row['text'])
    self.key(cold, 'Enter', 13)
    cold.wait_for(f"!document.getElementById('qs-dialog').open && document.querySelector({json.dumps(self.card(w_stat['id']))})?.classList.contains('is-floating')", timeout=8)
    cold.eval(f"widgetsUI.closeRuntime({w_stat['id']}), true")

    # P2-2: Keep Ctrl+K open on live widget -> end event arrives -> flips to Ended & Enter jumps (no float).
    self.click(cold, '#qs-open')
    cold.wait_for("document.getElementById('qs-dialog').open", timeout=4)
    cold.eval("(() => { const i = $('qs-input'); i.value = 'Ending Ticker'; i.dispatchEvent(new Event('input', { bubbles: true })); })(), true")
    cold.wait_for(f"!!document.querySelector('#qs-list .qs-item[data-qs-key=\"widget:{w_end_live['id']}\"] .qs-float-chip')", timeout=5)
    self.end_widget(w_end_live['id'])
    if not self.has_stage1_backend():
      cold.eval(f"window.__t381Store.widgets[{w_end_live['id']}].ended = true; true")
    # Trigger SSE widget end event (on live Stage 1 the real SSE also fires; explicit call ensures determinism in shim mode too).
    cold.eval(f"onEvent('widget', {{ data: JSON.stringify({{ conversation_id: {self.conv}, message_id: {w_end_live['id']}, rev: 2, ended: true }}) }}); true")
    cold.wait_for(
      f"(() => {{ const li = document.querySelector('#qs-list .qs-item[data-qs-key=\"widget:{w_end_live['id']}\"]'); return !!li && !li.querySelector('.qs-float-chip') && li.textContent.includes('Ended'); }})()",
      timeout=6,
    )
    self.key(cold, 'Enter', 13)
    cold.wait_for("!document.getElementById('qs-dialog').open", timeout=3)
    self.assertFalse(cold.eval(f"!!document.querySelector('#widget-stage ' + {json.dumps(self.card(w_end_live['id']))})"))
    self.clean(cold)
    cold.close()

    # (E) P2-3: 390px phone pin-list refresh keeps focused lower-row control inside visible sheet & viewport bounds!
    for idx in range(9):
      m = self.home.owner.call('POST', f'/api/v1/conversations/{self.conv}/messages', {'body': f'Pinned item {idx} with extra words to fill height'})['message']
      self.home.owner.call('PUT', f"/api/v1/conversations/{self.conv}/pins/{m['id']}")
    ph = self.page381(390, 844, seed_widgets=seed_w, seed_names=seed_n)
    self.open_conv(ph, self.conv)
    ph.wait_for("!!document.querySelector('#pinned-bar .pinned-bar-count')", timeout=6)
    self.click(ph, '#pinned-bar .pinned-bar-count')
    ph.wait_for("document.querySelectorAll('#pinned-popover:not([hidden]) .pinned-row').length >= 10", timeout=5)
    bounds = ph.eval("""(() => {
      const list = document.querySelector('#pinned-popover .pinned-pop-list');
      const rows = [...list.querySelectorAll('.pinned-row')];
      const last = rows[rows.length - 1];
      const mid = last.dataset.pinMsgId;
      const btn = last.querySelector('.pinned-row-unpin') || last.querySelector('.pinned-row-main');
      btn.scrollIntoView({ block: 'end' });
      btn.focus({ preventScroll: true });
      const beforeScroll = list.scrollTop;
      pinsUI.setPins(pinsUI.getPins(), { limit: 20, canPin: true });
      const ae = document.activeElement;
      const newList = document.querySelector('#pinned-popover .pinned-pop-list');
      const lr = newList.getBoundingClientRect();
      const br = ae.getBoundingClientRect();
      const r2 = (n) => Math.round(n * 100) / 100;
      return {
        overflowed: newList.scrollHeight > newList.clientHeight,
        beforeScroll,
        afterScroll: newList.scrollTop,
        sameMid: ae.closest('.pinned-row')?.dataset.pinMsgId === mid,
        inList: br.top >= lr.top - 1 && br.bottom <= lr.bottom + 1,
        inViewport: br.top >= -1 && br.bottom <= window.innerHeight + 1 && br.left >= -1 && br.right <= window.innerWidth + 1,
        br: { top: r2(br.top), bottom: r2(br.bottom), left: r2(br.left), right: r2(br.right) },
        lr: { top: r2(lr.top), bottom: r2(lr.bottom), left: r2(lr.left), right: r2(lr.right) },
        vp: { w: window.innerWidth, h: window.innerHeight },
      };
    })()""")
    self.assertTrue(bounds['overflowed'], bounds)
    self.assertGreater(bounds['afterScroll'], 0, bounds)
    self.assertTrue(bounds['sameMid'], bounds)
    self.assertTrue(bounds['inList'], bounds)
    self.assertTrue(bounds['inViewport'], bounds)
    self.clean(ph)
    ph.close()

  # --- 7. R3 regressions: cold pin Float race (convId captured sync) & 390x844 mobile Back during cold Live load ---

  def test_07_r3_cold_pin_float_race_and_mobile_back_cold_live_menu(self):
    convs = self.home.owner.call('GET', '/api/v1/conversations')['conversations']
    conv_b = next(x['id'] for x in convs if x['id'] != self.conv and x.get('kind') not in ('project', 'task', 'thread') and not x.get('read_only'))
    w_old = self.live('Cold Pin Board')
    # Push 30 plain messages so w_old sits outside the initial 25-message tail and opening conv A keeps widgetsUI === null.
    for i in range(30):
      self.home.owner.call('POST', f'/api/v1/conversations/{self.conv}/messages', {'body': f'Tail filler {i}'})
    self.home.owner.call('PUT', f"/api/v1/conversations/{self.conv}/pins/{w_old['id']}")
    seed_w = {str(w_old['id']): self.widget_record(w_old)}

    # (P1) Cold pin Float in conv A -> switch to conv B before widgets.js finishes loading ->
    #      floating runtime binds to conv A, and both Pin/Unpin and Jump target conv A (zero 404).
    c = self.page381(1440, 900, seed_widgets=seed_w)
    self.open_conv(c, self.conv)
    c.wait_for(f"document.querySelector('#pinned-bar .pinned-bar-float')?.dataset.pinFloat === '{w_old['id']}'", timeout=6)
    self.assertTrue(c.eval("widgetsUI === null"))
    c.eval("""(() => {
      const origLoad = MOD.lazy.load;
      let gate = null;
      window.__releaseWidgetsP1 = null;
      MOD.lazy.load = function (name) {
        if (name === 'widgets') {
          if (!gate) {
            gate = new Promise((res, rej) => {
              window.__releaseWidgetsP1 = () => {
                MOD.lazy.load = origLoad;
                origLoad.call(MOD.lazy, name).then(res, rej);
              };
            });
          }
          return gate;
        }
        return origLoad.apply(MOD.lazy, arguments);
      };
      const origFetch = window.fetch;
      window.__r3PinWrites = [];
      window.fetch = function (u, init) {
        const s = String(u), m = ((init && init.method) || 'GET').toUpperCase();
        const p = origFetch.call(this, u, init);
        if ((m === 'PUT' || m === 'DELETE') && /\\/api\\/v1\\/conversations\\/\\d+\\/pins\\/\\d+$/.test(s)) {
          const path = new URL(s, location.origin).pathname;
          p.then((r) => window.__r3PinWrites.push({ method: m, path, status: r.status }));
        }
        return p;
      };
    })(), true""")
    self.click(c, '#pinned-bar .pinned-bar-float')
    c.wait_for("typeof window.__releaseWidgetsP1 === 'function'", timeout=4)
    # Switch to conv B while widgets.js is still in flight.
    self.open_conv(c, conv_b)
    self.assertEqual(c.eval("S.conv?.id"), conv_b)
    c.eval("window.__releaseWidgetsP1(), true")
    c.wait_for(f"document.querySelector({json.dumps(self.card(w_old['id']))})?.classList.contains('is-floating')", timeout=8)
    self.assertEqual(c.eval(f"widgetsUI.getRuntime({w_old['id']})?.convId"), self.conv)

    # Unpin & re-Pin on floating card while still viewing conv B -> must hit conv A with 200 (zero 404, conv B untouched).
    self.click(c, self.card(w_old['id']) + ' .lw-tool[aria-label="More"]')
    c.wait_for("[...document.querySelectorAll('.lw-menu button:not(:disabled)')].some((b) => b.textContent === 'Unpin message')", timeout=6)
    c.eval("[...document.querySelectorAll('.lw-menu button:not(:disabled)')].find((b) => b.textContent === 'Unpin message').click(), true")
    c.wait_for("window.__r3PinWrites.length === 1", timeout=6)
    self.assertEqual(c.eval("window.__r3PinWrites[0]"), {'method': 'DELETE', 'path': f"/api/v1/conversations/{self.conv}/pins/{w_old['id']}", 'status': 200})

    self.click(c, self.card(w_old['id']) + ' .lw-tool[aria-label="More"]')
    c.wait_for("[...document.querySelectorAll('.lw-menu button:not(:disabled)')].some((b) => b.textContent === 'Pin message')", timeout=6)
    c.eval("[...document.querySelectorAll('.lw-menu button:not(:disabled)')].find((b) => b.textContent === 'Pin message').click(), true")
    c.wait_for("window.__r3PinWrites.length === 2", timeout=6)
    self.assertEqual(c.eval("window.__r3PinWrites[1]"), {'method': 'PUT', 'path': f"/api/v1/conversations/{self.conv}/pins/{w_old['id']}", 'status': 200})
    self.assertEqual(len(self.home.owner.call('GET', f'/api/v1/conversations/{conv_b}/pins')['pins']), 0)

    # Jump to chat from floating card while viewing conv B -> navigates back to conv A (not conv B).
    self.click(c, self.card(w_old['id']) + ' .lw-tool[aria-label="More"]')
    c.wait_for("[...document.querySelectorAll('.lw-menu button:not(:disabled)')].some((b) => b.textContent === 'Jump to chat')", timeout=4)
    c.eval("[...document.querySelectorAll('.lw-menu button:not(:disabled)')].find((b) => b.textContent === 'Jump to chat').click(), true")
    c.wait_for(f"S.conv?.id === {self.conv} && S.msgsConvId === {self.conv} && S.msgs.some((m) => m.id === {w_old['id']})", timeout=8)
    self.clean(c)
    c.close()

    # (P2) 390x844 mobile Back during cold Widgets load cancels stale menu -> no overlay over list, no focus steal.
    m = self.page381(390, 844, seed_widgets=seed_w)
    self.open_conv(m, conv_b)
    m.wait_for("!!document.querySelector('#conv-header .conv-widgets-btn') && S.view.mobileChatView === 'thread'", timeout=6)
    self.assertTrue(m.eval("widgetsUI === null"))
    m.eval("""(() => {
      const origLoad = MOD.lazy.load;
      let gate = null;
      window.__releaseWidgetsP2 = null;
      window.__widgetsDoneP2 = false;
      MOD.lazy.load = function (name) {
        if (name === 'widgets') {
          if (!gate) {
            gate = new Promise((res, rej) => {
              window.__releaseWidgetsP2 = () => {
                MOD.lazy.load = origLoad;
                origLoad.call(MOD.lazy, name).then((v) => { window.__widgetsDoneP2 = true; res(v); }, rej);
              };
            });
          }
          return gate;
        }
        return origLoad.apply(MOD.lazy, arguments);
      };
    })(), true""")
    self.click(m, '#conv-header .conv-widgets-btn')
    m.wait_for("typeof window.__releaseWidgetsP2 === 'function'", timeout=4)
    # Press Back before widgets.js finishes loading.
    self.click(m, '#conv-header .conv-back')
    m.wait_for("S.view.mobileChatView === 'list'", timeout=5)
    m.eval("window.__beforeFocusP2 = document.activeElement; window.__releaseWidgetsP2(); true")
    m.wait_for("window.__widgetsDoneP2 && !!widgetsUI", timeout=8)
    time.sleep(0.25)
    state_p2 = m.eval("""(() => ({
      view: S.view.mobileChatView,
      hasLiveMenu: !!document.querySelector('.lw-live-menu'),
      focusSame: document.activeElement === window.__beforeFocusP2,
      focusInMenu: !!document.activeElement?.closest?.('.lw-live-menu'),
      focusInConvView: !!document.activeElement?.closest?.('.conv-view'),
    }))()""")
    self.assertEqual(state_p2['view'], 'list', state_p2)
    self.assertFalse(state_p2['hasLiveMenu'], state_p2)
    self.assertTrue(state_p2['focusSame'], state_p2)
    self.assertFalse(state_p2['focusInMenu'], state_p2)
    self.assertFalse(state_p2['focusInConvView'], state_p2)
    self.clean(m)
    m.close()

  def test_ctrl_k_compact_title_and_guest_filter_during_debounce(self):
    alice = self.home.seed_guests()['people']['alice'][0]
    named = self.live('North Star')['id']
    title = self.live('Orbital Desk')['id']
    masked = self.live('Orbital privatecode Desk')['id']
    self.home.owner.call('PUT', '/api/v1/guest-redaction', {'terms': ['privatecode']})
    self.home.owner.call('PUT', f'/api/v1/messages/{named}/widget/name', {'name': 'My Orbital-Desk'})
    c = self.page(base=self.home.base, cookie=alice.cookie)
    self.open_conv(c)
    self.key(c, 'k', 75, modifiers=2)
    c.wait_for("$('qs-dialog').open && !$('qs-dialog').dataset.qsLoading", timeout=5)
    c.send('Input.insertText', {'text': 'orbital'})
    c.wait_for("S.qs.widgetQ === 'orbital' && S.qs.widgets.length === 3", timeout=5)
    # Each snapshot runs in the input event's turn, before any remote response.
    rows = c.eval("""(() => {
      const input = $('qs-input');
      return ['myorbitaldesk', 'north_star', 'desk north', 'redacted', '___',
              'orbi.tal/de_sk', 'Orbital Desk'].map(query => {
        input.value = query;
        input.dispatchEvent(new Event('input', {bubbles: true}));
        return S.qs.items.filter(i => i.widget).map(i => [i.widget.message_id, i.exact]);
      });
    })()""")
    both = [[named, False], [title, True]]
    self.assertEqual(rows, [[[named, True]], [[named, True]], [], [], [], both, both])
    c.wait_for("S.qs.widgetQ === 'Orbital Desk'", timeout=5)
    self.assertEqual(c.eval("S.qs.items.filter(i => i.widget).map(i => i.widget.message_id)"),
                     [named, title])
    self.assertNotIn(masked, c.eval("S.qs.widgets.map(w => w.message_id)"))
    self.clean(c, allow=('/static/avatars/qa-gem.png',))  # Guest uses the server without the QA avatar proxy.

  def test_ctrl_k_exact_title_does_not_lift_partial_names_above_the_chat(self):
    self.home.owner.call('POST', '/api/v1/projects', {'name': 'Harbor'})
    part = self.static_widget('Tide tables')['id']
    title = self.static_widget('Harbor')['id']
    self.home.owner.call('PUT', f'/api/v1/messages/{part}/widget/name', {'name': 'Harbor tides'})
    c = self.page()
    self.open_conv(c)
    self.key(c, 'k', 75, modifiers=2)
    c.wait_for("$('qs-dialog').open && !$('qs-dialog').dataset.qsLoading", timeout=5)
    c.send('Input.insertText', {'text': 'harbor'})
    c.wait_for("S.qs.widgetQ === 'harbor'", timeout=5)
    keys = c.eval("S.qs.items.map(i => i.widget ? i.widget.message_id : i.kind)")
    self.assertEqual(keys[:4], ['Project chat', 'Project', part, title])
    # The title alone, even on a renamed widget, must not displace the chat.
    self.home.owner.call('PUT', f'/api/v1/messages/{part}/widget/name', {'name': None})
    for name in (None, 'Tide chart', 'Har-bor', 'Harbor'):
      if name:
        self.home.owner.call('PUT', f'/api/v1/messages/{title}/widget/name', {'name': name})
      for q in ('harbo', 'harbor'):
        c.eval(f"$('qs-input').value = '{q}'; $('qs-input').dispatchEvent(new Event('input', {{bubbles: true}})); true")
        c.wait_for(f"S.qs.widgetQ === '{q}'", timeout=5)
      keys = c.eval("S.qs.items.map(i => i.widget ? i.widget.message_id : i.kind)")
      expected = [title, 'Project chat', 'Project'] if name == 'Harbor' else ['Project chat', 'Project', title]
      self.assertEqual(keys[:3], expected, name)
    # While typing goes on, the answer to 'harbo' is still there, with a newer partial name in front. The exact one leads at once.
    self.home.owner.call('PUT', f'/api/v1/messages/{part}/widget/name', {'name': 'Harbor tides'})
    first = c.eval("""(async () => { const set = (q) => { $('qs-input').value = q; $('qs-input').dispatchEvent(new Event('input', {bubbles: true})); };
      set('harbo'); while (S.qs.widgetQ !== 'harbo') await new Promise((go) => setTimeout(go, 20)); set('harbor');
      return [S.qs.widgetQ, S.qs.widgets[0].message_id, ...S.qs.items.slice(0, 4).map((i) => i.widget ? i.widget.message_id : i.kind)]; })()""")
    self.assertEqual(first, ['harbo', part, title, 'Project chat', 'Project', part])
    self.clean(c)


if __name__ == '__main__':
  unittest.main()
