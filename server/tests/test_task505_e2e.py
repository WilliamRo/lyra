"""Task #505 in real headless Chrome: read-only cross-widget public watch bridge & live Atrium header bar widget fields.

1. Static consumer widget calls LyraWidget.readPublic() and LyraWidget.watch() on a cross-chat live widget; SSE updates
   push live without reload (including while minimized), deduplicate across open widgets, enforce MAX_WATCH_TARGETS=8
   and rate limit, and transition cleanly to opaque 'unavailable' on cancellation.
2. Pure Guest viewing an org-authored widget gets live updates for a granted cross-chat widget, identical opaque
   'unavailable' across hidden/missing/plain-text targets (anti-oracle parity), immediate transition to 'unavailable'
   when its grant is revoked, and zero watch access inside Guest-authored widgets (even via forged port messages).
3. Owner's desktop Atrium header bar displays { widget, field, max, fallback } in both pill and popover row, updates
   live via SSE when the publishing widget changes even while the header-bar widget is closed, and falls back cleanly
   when the target widget is cancelled.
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

import test_task437_bridge_e2e as t437  # noqa: E402
import test_task442_e2e as t442  # noqa: E402
import test_task461_e2e as t461  # noqa: E402
import test_task485_e2e as t485  # noqa: E402

J = json.dumps

WATCHER_HTML = """<!doctype html><html><head><title>%s</title></head>
<body style="margin:0;padding:8px;height:160px;font:13px sans-serif">
<div id="out">ready</div>
<script>
  window.__events = {};
  window.__unsubs = {};
  window.startWatch = (mid) => {
    window.__events[mid] = [];
    window.__unsubs[mid] = LyraWidget.watch(mid, (snap, err) => {
      window.__events[mid].push({ snap, err });
      document.getElementById('out').textContent = snap ? JSON.stringify(snap.public) : ('ERR:' + (err && err.code));
    });
    return true;
  };
  window.stopWatch = (mid) => {
    if (window.__unsubs[mid]) { window.__unsubs[mid](); delete window.__unsubs[mid]; }
    return true;
  };
  window.readOne = (mid) => LyraWidget.readPublic(mid).then(
    (snap) => ({ ok: true, snap }),
    (err) => ({ ok: false, err: { code: err && err.code, message: err && err.message } }),
  );
  window.lastEvent = (mid) => {
    const list = window.__events[mid] || [];
    return list.length ? list[list.length - 1] : null;
  };
  window.eventCount = (mid) => (window.__events[mid] || []).length;
</script></body></html>"""

FETCH_SPY = """(() => {
  const real = window.fetch;
  window.__pubFetches = [];
  window.fetch = function (i, o) {
    const u = String(i && i.url || i);
    if (/\\/widget\\/public(\\?|$)/.test(u)) window.__pubFetches.push(u.replace(/^.*api\\/v1\\//, ''));
    return real.apply(this, arguments);
  };
  return true;
})()"""


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task505WidgetWatchE2E(t461._Line, t485._Links):
  def reload(self, c):
    c.eval('window.__old = true')
    c.send('Page.reload')
    c.wait_for('!window.__old && typeof S !== "undefined" && !!S.board', timeout=20)

  def _wait_frame(self, c, title, expr, want, timeout=8):
    end, got = time.time() + timeout, None
    while time.time() < end:
      got = self.frame(c, title, expr)
      if got == want:
        return got
      time.sleep(0.1)
    self.assertEqual(got, want)

  def _cancel_widget(self, mid, reason='done'):
    with self.home.app.db.tx() as c:
      c.execute("UPDATE messages SET state='waiting' WHERE id=?", (mid,))
      c.execute('DELETE FROM message_deliveries WHERE message_id=?', (mid,))
    self.owner.call('POST', f'/api/v1/messages/{mid}/cancel', {'reason': reason})

  def test_static_consumer_watches_cross_chat_live_widget_bounds_and_cancel(self):
    other = self.task('PublisherTask')['conversation_id']
    pub_mid = self.make(other, 'Publisher', mode='live', by=self.home.agents['gem'],
                        public={'status': 'ready', 'metrics': {'online': 3}})
    self.home.agents['gem'].call('PATCH', f'/api/v1/messages/{pub_mid}/widget', {
      'expected_rev': 1,
      'private_states': {str(self.owner_id): {'secret': 'TOP-SECRET'}},
    })
    mon_mid = self.widget(WATCHER_HTML % 'MonitorA', 'MonitorA', mode='static')
    mon2_mid = self.widget(WATCHER_HTML % 'MonitorB', 'MonitorB', mode='static')

    c = self.page()
    c.eval(FETCH_SPY)
    self.show(c, mon_mid)
    self.show(c, mon2_mid)

    # Feature flag + one-shot readPublic strict 8-field contract (zero private leak).
    self.assertEqual(self.frame(c, 'MonitorA', '[LyraWidget.features.watch, typeof LyraWidget.readPublic, typeof LyraWidget.watch]'),
                     [True, 'function', 'function'])
    read_res = self.frame(c, 'MonitorA', f'readOne({pub_mid})')
    self.assertTrue(read_res['ok'], read_res)
    self.assertEqual(sorted(read_res['snap'].keys()),
                     ['display_name', 'ended', 'message_id', 'mode', 'public', 'rev', 'title', 'updated_at'])
    self.assertEqual(read_res['snap']['public'], {'status': 'ready', 'metrics': {'online': 3}})
    self.assertNotIn('TOP-SECRET', json.dumps(read_res))

    # Subscribe from MonitorA, verify live initial snapshot and ?by= parameter.
    c.eval('window.__pubFetches = [], true')
    self.frame(c, 'MonitorA', f'startWatch({pub_mid})')
    self._wait_frame(c, 'MonitorA', f'lastEvent({pub_mid})?.snap?.public?.status || null', 'ready')
    self.assertEqual(self.frame(c, 'MonitorA', f'lastEvent({pub_mid}).snap.public.metrics.online'), 3)
    fetches_a = c.eval('window.__pubFetches')
    self.assertTrue(any(f'messages/{pub_mid}/widget/public?by={mon_mid}' in u for u in fetches_a), fetches_a)

    # Second callback in the SAME widget deduplicates (zero extra GET), while a second widget fetches with its own ?by=.
    fetches_before_dup = len(fetches_a)
    dup_val = self.frame(c, 'MonitorA', f"""new Promise((resolve) => {{
      const off = LyraWidget.watch({pub_mid}, (snap) => {{ off(); resolve(snap && snap.public && snap.public.status); }});
    }})""")
    self.assertEqual(dup_val, 'ready')
    self.assertEqual(len(c.eval('window.__pubFetches')), fetches_before_dup)

    self.frame(c, 'MonitorB', f'startWatch({pub_mid})')
    self._wait_frame(c, 'MonitorB', f'lastEvent({pub_mid})?.snap?.public?.status || null', 'ready')
    fetches_after_b = c.eval('window.__pubFetches')
    self.assertTrue(any(f'messages/{pub_mid}/widget/public?by={mon2_mid}' in u for u in fetches_after_b), fetches_after_b)

    # Float & minimize MonitorA, then patch Publisher in the other chat -> live SSE push arrives while minimized!
    self.launch(c, mon_mid)
    min_btn = J(self.card(mon_mid) + ' .lw-tool[aria-label="Minimize widget"]')
    c.eval(f'document.querySelector({min_btn}).click(), true')
    self.settles(c, {'cards': ['minimized']}, mon_mid)

    self.home.agents['gem'].call('PATCH', f'/api/v1/messages/{pub_mid}/widget', {
      'expected_rev': 2,
      'public': {'status': 'busy', 'metrics': {'online': 5}},
    })
    self._wait_frame(c, 'MonitorA', f'lastEvent({pub_mid})?.snap?.public?.status || null', 'busy')
    self.assertEqual(self.frame(c, 'MonitorA', f'lastEvent({pub_mid}).snap.public.metrics.online'), 5)
    self._wait_frame(c, 'MonitorB', f'lastEvent({pub_mid})?.snap?.public?.status || null', 'busy')

    # Unsubscribe MonitorB -> stops receiving further pushes.
    self.frame(c, 'MonitorB', f'stopWatch({pub_mid})')
    count_b_after_unsub = self.frame(c, 'MonitorB', f'eventCount({pub_mid})')

    # Cancel Publisher -> MonitorA immediately transitions via SSE to opaque 'unavailable'; MonitorB untouched.
    self._cancel_widget(pub_mid, 'done')
    self._wait_frame(c, 'MonitorA', f'lastEvent({pub_mid})',
                     {'snap': None, 'err': {'code': 'unavailable', 'message': 'Widget state is not available.'}})
    self.assertEqual(self.frame(c, 'MonitorB', f'eventCount({pub_mid})'), count_b_after_unsub)

    # Validation, MAX_WATCH_TARGETS=8 cap, and rate limit (>10 lookups / 10s).
    bad_reads = self.frame(c, 'MonitorB', 'Promise.all([0, -1, 1.5, "42"].map((x) => readOne(x).then((r) => r.err.code)))')
    self.assertEqual(bad_reads, ['bad_args'] * 4)

    # Subscribe to 8 distinct IDs -> 9th hits limit_reached (using MonitorB which has 0 active watches).
    cap_codes = self.frame(c, 'MonitorB', """(async () => {
      const ids = [910001, 910002, 910003, 910004, 910005, 910006, 910007, 910008];
      for (const id of ids) startWatch(id);
      await new Promise((r) => setTimeout(r, 250));
      let ninth = null;
      LyraWidget.watch(910009, (_s, err) => { ninth = err && err.code; });
      await new Promise((r) => setTimeout(r, 250));
      for (const id of ids) stopWatch(id);
      return ninth;
    })()""")
    self.assertEqual(cap_codes, 'limit_reached')

    # Rate limit: 3 more lookups right after 8 above push MonitorB over 10 per 10s -> rate_limited.
    rl_codes = self.frame(c, 'MonitorB', 'Promise.all([920001, 920002, 920003, 920004].map((x) => readOne(x).then((r) => r.err.code)))')
    self.assertIn('rate_limited', rl_codes)
    self.clean(c)

  def test_guest_watch_granted_revoked_anti_oracle_and_guest_authored_denied(self):
    seeded = self.guests()
    alice_http, alice_user = seeded['people']['alice']
    alice_pid = alice_user['principal_id']

    granted_live = self.make(self.far, 'GrantedLive', mode='live', by=self.home.agents['gem'],
                             public={'phase': 'open', 'count': 1})
    hidden_task = self.task('SecretTask', seeded['partial_project']['id'])
    hidden_conv = hidden_task['conversation_id']
    hidden_live = self.make(hidden_conv, 'HiddenLive', mode='live', by=self.home.agents['gem'],
                            public={'secret': 'classified'})
    hidden_plain = self.text('Hidden plain', hidden_conv, by=self.home.agents['gem'])
    shared_plain = self.text('Shared plain', self.far, by=self.home.agents['gem'])

    # Guest-authored static widget in self.conv -> watch MUST be disabled + forged port refused.
    guest_widget_mid = alice_http.call('POST', f'/api/v1/conversations/{self.conv}/widgets', {
      'html': WATCHER_HTML % 'GuestOwn', 'mode': 'static', 'title': 'GuestOwn', 'summary': 'GuestOwn', 'height_hint': 160,
    })['message']['id']

    g = self.guest_page('alice')
    g.eval(t485.PORTS)
    self.show(g, guest_widget_mid)                    # alone at first: say() speaks on the channel opened last

    # Guest-authored widget has watch disabled, API omitted, and raw port message refused with not_allowed.
    self.assertEqual(self.frame(g, 'GuestOwn', '[LyraWidget.features.watch, typeof LyraWidget.watch, typeof LyraWidget.readPublic]'),
                     [False, 'undefined', 'undefined'])
    self.assertEqual(self.say(g, {'type': 'lw:watch-read', 'messageId': granted_live},
                              {'type': 'lw:watch-sub', 'messageId': granted_live}),
                     ['not_allowed', 'not_allowed'])

    # Owner-authored static consumer widget in self.conv (granted project).
    mon_mid = self.widget(WATCHER_HTML % 'GuestMonitor', 'GuestMonitor', mode='static', by=self.owner)
    self.show(g, mon_mid)

    # Owner-authored widget watched by Guest gets live updates on granted_live.
    self.assertTrue(self.frame(g, 'GuestMonitor', 'LyraWidget.features.watch'))
    self.frame(g, 'GuestMonitor', f'startWatch({granted_live})')
    self._wait_frame(g, 'GuestMonitor', f'lastEvent({granted_live})?.snap?.public?.phase || null', 'open')

    # Anti-oracle: hidden widget, hidden plain msg, shared plain msg, and nonexistent ID all collapse identically.
    oracle_results = self.frame(
      g, 'GuestMonitor',
      f'Promise.all([{hidden_live}, {hidden_plain}, {shared_plain}, 999991].map((id) => readOne(id)))',
    )
    want_unavail = {'ok': False, 'err': {'code': 'unavailable', 'message': 'Widget state is not available.'}}
    self.assertEqual(oracle_results, [want_unavail] * 4)

    # Patch granted_live -> Guest receives live update via SSE without reload.
    self.home.agents['gem'].call('PATCH', f'/api/v1/messages/{granted_live}/widget', {
      'expected_rev': 1, 'public': {'phase': 'active', 'count': 2},
    })
    self._wait_frame(g, 'GuestMonitor', f'lastEvent({granted_live})?.snap?.public?.phase || null', 'active')

    # Revoke Alice's grant to self.shared (keeping project grant on self.conv) -> guest_scope SSE drops granted_live to unavailable!
    self.owner.call('PATCH', f'/api/v1/admin/guests/{alice_pid}', {
      'project_ids': [self.home.project_id], 'task_ids': [],
    })
    self._wait_frame(g, 'GuestMonitor', f'lastEvent({granted_live})',
                     {'snap': None, 'err': {'code': 'unavailable', 'message': 'Widget state is not available.'}})
    self.clean(g)

  def test_atrium_header_bar_live_widget_field_updates_while_widget_closed(self):
    other = self.task('MetricsTask')['conversation_id']
    pub_mid = self.make(other, 'MetricsBoard', mode='live', by=self.home.agents['gem'],
                        public={'summary': '4/4 online', 'detail': {'region': 'SG-1'}})
    bar_doc = {
      'v': 1,
      'frames': [{
        'icon': 'spark',
        'text': [{'widget': pub_mid, 'field': 'summary', 'max': 24, 'fallback': 'offline'}],
        'min': {'text': [{'widget': pub_mid, 'field': 'summary', 'max': 12, 'fallback': 'off'}]},
      }],
      'rows': [{
        'lead': 'Region',
        'text': [{'widget': pub_mid, 'field': 'detail.region', 'max': 16, 'fallback': 'n/a'}],
        'open': {'message': pub_mid},
      }],
    }
    host_mid = self.widget(t461.HTML % ('HeaderHost', J(bar_doc)), 'HeaderHost', mode='static')
    self.turn_on(host_mid, bar_doc)

    # Open a fresh page directly on a text-only chat so HeaderHost is completely closed (widgets.js never mounted).
    plain_conv = self.other_conv()
    self.text('Plain chat note', plain_conv)
    c = self.page(1360, 820)
    c.eval(f'openConv({plain_conv}, {{ user: true }}), true')
    self.settles(c, {'conv': plain_conv})

    # Desktop header bar pill fetches /widget/public and displays live summary while HeaderHost is closed.
    self.seen(c, ['(icon) 4/4 online'])
    self.assertEqual(c.eval("document.querySelectorAll('.lw-card iframe').length"), 0)

    # Open popover card and confirm live nested field in row.
    self.tap_line(c, host_mid)
    c.wait_for('!!document.getElementById("atrium-line-card")', timeout=5)
    self.assertEqual(c.eval(t461.CARD)['rows'], ['BUTTON|Region|SG-1'])

    # Patch Publisher in the other chat -> BOTH pill and open popover row update live via SSE!
    self.home.agents['gem'].call('PATCH', f'/api/v1/messages/{pub_mid}/widget', {
      'expected_rev': 1,
      'public': {'summary': '3/4 online', 'detail': {'region': 'JP-2'}},
    })
    self.seen(c, ['(icon) 3/4 online'])
    c.wait_for(f"{t461.CARD}?.rows?.[0] === 'BUTTON|Region|JP-2'", timeout=8)

    # Cancel Publisher -> BOTH pill and popover row transition cleanly via SSE to fallback even with widgets.js closed!
    self._cancel_widget(pub_mid, 'retired')
    self.seen(c, ['(icon) offline'])
    c.wait_for(f"{t461.CARD}?.rows?.[0] === 'BUTTON|Region|n/a'", timeout=8)

    # Rows-only widget ref: pill is plain static text, only popover row references target -> still fetches & updates live!
    pub2_mid = self.make(other, 'RowsOnlyPub', mode='live', by=self.home.agents['gem'],
                         public={'note': 'row-v1'})
    rows_only_doc = {
      'v': 1,
      'frames': [{'icon': 'spark', 'text': 'Plain Pill'}],
      'rows': [{'lead': 'Note', 'text': [{'widget': pub2_mid, 'field': 'note', 'fallback': 'empty'}]}],
    }
    self.owner.call('PUT', f'/api/v1/atrium/bar/{host_mid}', {'doc': rows_only_doc})
    self.seen(c, ['(icon) Plain Pill'])
    c.wait_for(f"{t461.CARD}?.rows?.[0] === 'DIV|Note|row-v1'", timeout=8)
    self.home.agents['gem'].call('PATCH', f'/api/v1/messages/{pub2_mid}/widget', {
      'expected_rev': 1, 'public': {'note': 'row-v2'},
    })
    c.wait_for(f"{t461.CARD}?.rows?.[0] === 'DIV|Note|row-v2'", timeout=8)
    self.clean(c)

    # On a phone, where the Owner has not turned it on: nothing shows, and there are ZERO /widget/public fetches.
    mob = self.page(390, 844)
    mob.eval(FETCH_SPY)
    mob.eval(f'openConv({plain_conv}, {{ user: true }}), true')
    self.settles(mob, {'conv': plain_conv})
    time.sleep(0.4)
    self.assertEqual(mob.eval('window.__pubFetches'), [])
    self.clean(mob)

  def test_confused_deputy_non_member_agent_widget_blocked_in_chrome(self):
    # `self.dario` is an ordinary agent (role=None) who is a member of self.conv, NOT of secret_proj.
    scout_http = self.dario
    dario_row = self.home.app.db.one('SELECT role FROM principals WHERE id=?', (self.home.ids['dario'],))
    self.assertIsNone(dario_row['role'])

    secret_proj = self.owner.call('POST', '/api/v1/projects', {
      'name': 'Hidden Vault Project', 'member_ids': [self.home.ids['gem']],
    })['project']
    secret_conv = secret_proj['conversation_id']
    secret_mid = self.make(secret_conv, 'SecretVault', mode='live', by=self.home.agents['gem'],
                           public={'vault': 'TOP-SECRET-505'})

    # Open Owner-authored Monitor alongside Dario-authored static & live widgets in self.conv.
    owner_mon = self.widget(WATCHER_HTML % 'OwnerMonitor', 'OwnerMonitor', mode='static', by=self.owner)
    scout_static = scout_http.call('POST', f'/api/v1/conversations/{self.conv}/widgets', {
      'html': WATCHER_HTML % 'ScoutStatic', 'mode': 'static', 'title': 'ScoutStatic', 'summary': 'ScoutStatic', 'height_hint': 160,
    })['message']['id']
    scout_live = scout_http.call('POST', f'/api/v1/conversations/{self.conv}/widgets', {
      'html': WATCHER_HTML % 'ScoutLive', 'mode': 'live', 'title': 'ScoutLive', 'summary': 'ScoutLive',
      'height_hint': 160, 'public': {},
    })['message']['id']

    # Also test header bar isolation: Owner bar widget vs Scout bar widget both referencing SecretVault.
    bar_doc = {'v': 1, 'frames': [{'icon': 'spark', 'text': [{'widget': secret_mid, 'field': 'vault', 'fallback': 'blocked'}]}]}
    self.turn_on(owner_mon, bar_doc)
    self.turn_on(scout_static, bar_doc)

    c = self.page(1360, 820)
    self.show(c, owner_mon)
    self.show(c, scout_static)
    self.show(c, scout_live)

    # Owner's own widget reads & watches SecretVault cleanly.
    owner_read = self.frame(c, 'OwnerMonitor', f'readOne({secret_mid})')
    self.assertTrue(owner_read['ok'], owner_read)
    self.assertEqual(owner_read['snap']['public']['vault'], 'TOP-SECRET-505')
    self.frame(c, 'OwnerMonitor', f'startWatch({secret_mid})')
    self._wait_frame(c, 'OwnerMonitor', f'lastEvent({secret_mid})?.snap?.public?.vault || null', 'TOP-SECRET-505')

    # Simultaneously-open Scout-authored static AND live widgets MUST get opaque 'unavailable' (zero cache sharing!).
    want_unavail = {'ok': False, 'err': {'code': 'unavailable', 'message': 'Widget state is not available.'}}
    want_watch_err = {'snap': None, 'err': {'code': 'unavailable', 'message': 'Widget state is not available.'}}
    for title in ('ScoutStatic', 'ScoutLive'):
      self.assertEqual(self.frame(c, title, f'readOne({secret_mid})'), want_unavail, title)
      self.frame(c, title, f'startWatch({secret_mid})')
      self._wait_frame(c, title, f'lastEvent({secret_mid})', want_watch_err)

    # Header bar isolation: Owner pill shows 'TOP-SECRET-505' while Scout pill shows 'blocked' (zero cross-bar cache leak!).
    self.seen(c, ['(icon) blocked', '(icon) TOP-SECRET-505'])
    self.clean(c)


if __name__ == '__main__':
  unittest.main()
