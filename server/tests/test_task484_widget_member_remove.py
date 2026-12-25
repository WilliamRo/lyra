"""Task #484: Removing a sole-mentioned agent from a group chat must never mark a posted widget cancelled."""

from pathlib import Path
import unittest

TESTS = Path(__file__).resolve().parent
for path in (TESTS.parent, TESTS):
  if str(path) not in __import__('sys').path:
    __import__('sys').path.insert(0, str(path))

from test_atrium import _AtriumBase  # noqa: E402
from test_task365_guest_matrix import _signup_grants  # noqa: E402


class Task484WidgetMemberRemovalTests(_AtriumBase):
  def setUp(self):
    super().setUp()
    self.o = self.owner()
    self.clock.advance(610)

  def _post_widget(self, actor, cid, title, *, mode='static', body='', controller=None, quick_listed=False):
    payload = {
      'html': f'<section><h1>{title}</h1></section>',
      'title': title,
      'mode': mode,
      'summary': f'Summary for {title}',
      'body': body,
    }
    if mode == 'live':
      payload['public'] = {'ok': True}
    if controller is not None:
      payload['controller_principal_id'] = controller
    if quick_listed and mode == 'static':
      payload['quick_listed'] = True
    return self.api(actor, 'POST', f'conversations/{cid}/widgets', payload, 201)['message']

  def _owner_pin(self, mid, label):
    rev = self.api(self.o, 'GET', 'atrium')['rev']
    self.api(self.o, 'POST', 'atrium/ops', {
      'expected_rev': rev,
      'ops': [{'op': 'pin', 'widget_message_id': mid, 'label': label, 'icon_ref': 'glyph:timer:teal'}],
    })

  def _guest_pin(self, guest, mid, label):
    rev = self.api(guest, 'GET', 'atrium')['rev']
    self.api(guest, 'POST', 'atrium/ops', {
      'expected_rev': rev,
      'ops': [{'op': 'pin', 'widget_message_id': mid, 'label': label, 'icon_ref': 'glyph:timer:teal'}],
    })

  def _bar_on(self, mid):
    doc = {'v': 1, 'frames': [{'text': ['Live']}]}
    st, body = self.o.call('POST', f'/api/v1/atrium/bar/{mid}', {'doc': doc})
    self.assertEqual(st, 200, body)

  def test_sole_mentioned_agent_removal_preserves_widget_pins_bar_and_widgets_list(self):
    o = self.o
    solo = self.agent(o, 'w484_solo')
    keeper = self.agent(o, 'w484_keep')
    proj = self.api(o, 'POST', 'projects', {'name': 'W484 Proj', 'member_ids': [solo.pid, keeper.pid]})['project']
    cid = proj['conversation_id']
    guest = _signup_grants(self, o, 'w484_guest', project_ids=[proj['id']])

    w_static = self._post_widget(
      o, cid, 'Static Solo Mention', mode='static', body=f'@{solo.handle} please review', quick_listed=True,
    )
    w_live = self._post_widget(
      o, cid, 'Live Solo Mention', mode='live', body=f'@{solo.handle} live card', controller=solo.pid,
    )
    for msg in (w_static, w_live):
      self.assertEqual(msg['state'], 'waiting')
      self.assertEqual([(d['handle'], d['state']) for d in msg['deliveries']], [(solo.handle, 'waiting')])

    # Pin both widgets in Owner Atrium, Guest Atrium, Dynamic Island, message pins, and custom names.
    for mid, label in ((w_static['id'], 'Static Pin'), (w_live['id'], 'Live Pin')):
      self._owner_pin(mid, label)
      self._guest_pin(guest, mid, label)
      self._bar_on(mid)
      self.api(o, 'PUT', f'conversations/{cid}/pins/{mid}')
      self.api(o, 'PUT', f'messages/{mid}/widget/name', {'name': f'Custom {label}'})

    before = self.app.events.latest_id()
    self.api(o, 'PATCH', f"projects/{proj['id']}", {'member_ids': [keeper.pid]})
    evs = [e for e in self.app.events.since(before) if e['type'] == 'message_state']

    for mid, expected_name in ((w_static['id'], 'Custom Static Pin'), (w_live['id'], 'Custom Live Pin')):
      view = self.app.message_view(mid)
      self.assertEqual(view['state'], 'delivered')
      self.assertIsNone(view['state_reason'])
      self.assertIsNotNone(view['delivered_at'])
      self.assertIsNone(view['cancelled_at'])
      self.assertEqual(len(view['deliveries']), 1)
      self.assertEqual(view['deliveries'][0]['state'], 'cancelled')
      self.assertEqual(view['deliveries'][0]['state_reason'], 'removed from chat')
      # SSE emitted delivered (never cancelled).
      msg_evs = [e['payload'] for e in evs if e['payload'].get('id') == mid]
      self.assertEqual([p['state'] for p in msg_evs], ['delivered'])
      # Custom name survived (tr_widget_names_msg_cancelled did not fire).
      st = self.api(o, 'GET', f'messages/{mid}/widget')
      self.assertEqual(st['custom_name'], expected_name)

    # Removed agent cannot claim any cancelled delivery.
    self.assertIsNone(self.api(solo, 'POST', 'deliveries/claim?wait=0.05')['message'])
    # Explicit cancel after removal behaves like a no-mention delivered widget (409 message_claimed).
    self.assertEqual(self.api(o, 'POST', f"messages/{w_static['id']}/cancel", {}, 409)['error'], 'message_claimed')

    # Both widgets remain visible in chat, Widgets list, search, Owner Atrium, Dynamic Island, Guest Atrium & pins.
    listed = {w['message_id'] for w in self.api(o, 'GET', f'conversations/{cid}/widgets?mode=all&listed=1')['widgets']}
    self.assertTrue({w_static['id'], w_live['id']}.issubset(listed))
    found = {w['message_id'] for w in self.api(o, 'GET', 'widgets/search?q=Custom')['results']}
    self.assertTrue({w_static['id'], w_live['id']}.issubset(found))
    owner_atrium = self.api(o, 'GET', 'atrium')
    self.assertTrue({w_static['id'], w_live['id']}.issubset({it['widget_message_id'] for it in owner_atrium['items']}))
    self.assertTrue({w_static['id'], w_live['id']}.issubset({it['message_id'] for it in owner_atrium['bar']['items']}))
    guest_atrium = self.api(guest, 'GET', 'atrium')
    self.assertEqual({it['widget_message_id'] for it in guest_atrium['items']}, {w_static['id'], w_live['id']})
    pinned = {p['message_id'] for p in self.api(o, 'GET', f'conversations/{cid}/pins')['pins']}
    self.assertEqual(pinned, {w_static['id'], w_live['id']})

    # Freshly pinning a widget whose sole-mentioned agent was removed also succeeds (not rejected as cancelled).
    self.api(o, 'PATCH', f"projects/{proj['id']}", {'member_ids': [solo.pid, keeper.pid]})
    w_after = self._post_widget(o, cid, 'Pin After Removal', mode='static', body=f'@{solo.handle} later pin')
    self.api(o, 'PATCH', f"projects/{proj['id']}", {'member_ids': [keeper.pid]})
    self.assertEqual(self.app.message_view(w_after['id'])['state'], 'delivered')
    self._owner_pin(w_after['id'], 'Pinned Later')
    self._guest_pin(guest, w_after['id'], 'Guest Pinned Later')
    self._bar_on(w_after['id'])

  def test_multi_mention_staged_and_simultaneous_removal_and_task_chat(self):
    o = self.o
    a = self.agent(o, 'w484_a')
    b = self.agent(o, 'w484_b')
    c_keep = self.agent(o, 'w484_c')
    proj = self.api(o, 'POST', 'projects', {'name': 'W484 Multi', 'member_ids': [a.pid, b.pid, c_keep.pid]})['project']
    task = self.api(o, 'POST', f"projects/{proj['id']}/tasks", {
      'title': 'Task Multi', 'assignee_ids': [a.pid, b.pid, c_keep.pid],
    })['task']
    tcid = task['conversation_id']

    # Widget 1: remove a first, then b -> stays waiting after a, settles to delivered after b.
    w_staged = self._post_widget(o, tcid, 'Staged Multi', body=f'@{a.handle} @{b.handle} check')
    self._owner_pin(w_staged['id'], 'Staged')
    self.api(o, 'PATCH', f"tasks/{task['id']}", {'assignee_ids': [b.pid, c_keep.pid]})
    v1 = self.app.message_view(w_staged['id'])
    self.assertEqual(v1['state'], 'waiting')
    self.assertEqual({d['handle']: d['state'] for d in v1['deliveries']}, {a.handle: 'cancelled', b.handle: 'waiting'})

    self.api(o, 'PATCH', f"tasks/{task['id']}", {'assignee_ids': [c_keep.pid]})
    v2 = self.app.message_view(w_staged['id'])
    self.assertEqual(v2['state'], 'delivered')
    self.assertEqual({d['handle']: d['state'] for d in v2['deliveries']}, {a.handle: 'cancelled', b.handle: 'cancelled'})

    # Re-add a and b; post Widget 2 mentioning both; remove both in one PATCH -> single message_state event, delivered.
    self.api(o, 'PATCH', f"tasks/{task['id']}", {'assignee_ids': [a.pid, b.pid, c_keep.pid]})
    w_both = self._post_widget(o, tcid, 'Simultaneous Multi', body=f'@{a.handle} @{b.handle} both')
    self._owner_pin(w_both['id'], 'Both')
    before = self.app.events.latest_id()
    self.api(o, 'PATCH', f"tasks/{task['id']}", {'assignee_ids': [c_keep.pid]})
    evs = [e['payload'] for e in self.app.events.since(before)
           if e['type'] == 'message_state' and e['payload'].get('id') == w_both['id']]
    self.assertEqual([p['state'] for p in evs], ['delivered'])
    self.assertEqual(self.app.message_view(w_both['id'])['state'], 'delivered')
    self.assertTrue({w_staged['id'], w_both['id']}.issubset(
      {it['widget_message_id'] for it in self.api(o, 'GET', 'atrium')['items']}))

  def test_guest_live_widget_controller_removal_and_wakeup_revoke_paths(self):
    o = self.o
    ctrl = self.agent(o, 'w484_ctrl')
    peer = self.agent(o, 'w484_peer')
    keep = self.agent(o, 'w484_keep2')
    proj = self.api(o, 'POST', 'projects', {'name': 'W484 Guest', 'member_ids': [ctrl.pid, peer.pid, keep.pid]})['project']
    cid = proj['conversation_id']
    # Register ctrl capability for guest live widgets.
    self.checkin(ctrl, capabilities={'guest_widget_actions': True, 'guest_tool_mode': 'none'})
    guest = _signup_grants(
      self, o, 'w484_g2', project_ids=[proj['id']], can_create_live_widget=True, can_message_agents=True,
    )

    # 1. Guest live widget auto-targets ctrl via explicit_targets=[ctrl_member] (no @mention needed).
    w_glive = self._post_widget(guest, cid, 'Guest Live', mode='live', controller=ctrl.pid)
    glive_view = self.app.message_view(w_glive['id'])
    self.assertEqual(glive_view['state'], 'waiting')
    self.assertEqual([(d['handle'], d['state']) for d in glive_view['deliveries']], [(ctrl.handle, 'waiting')])
    self._owner_pin(w_glive['id'], 'GLive')
    self._guest_pin(guest, w_glive['id'], 'GLive')

    # 2. Guest static widget mentioning both ctrl and peer -> remove ctrl first, then revoke guest agent wakeup.
    w_gstatic = self._post_widget(guest, cid, 'Guest Static', mode='static', body=f'@{ctrl.handle} @{peer.handle}')
    self._owner_pin(w_gstatic['id'], 'GStatic')
    self._guest_pin(guest, w_gstatic['id'], 'GStatic')

    # Removing ctrl settles w_glive to delivered (not cancelled) while w_gstatic remains waiting for peer.
    self.api(o, 'PATCH', f"projects/{proj['id']}", {'member_ids': [peer.pid, keep.pid]})
    self.assertEqual(self.app.message_view(w_glive['id'])['state'], 'delivered')
    self.assertEqual(self.app.message_view(w_gstatic['id'])['state'], 'waiting')

    # Revoking Guest can_message_agents deletes peer's waiting delivery; only ctrl's cancelled delivery remains.
    # guests.py:1335 calls _sync_group_message_state -> must settle w_gstatic to delivered, never cancelled.
    self.api(o, 'PATCH', f'admin/guests/{guest.pid}', {'can_message_agents': False})
    self.assertEqual(self.app.message_view(w_gstatic['id'])['state'], 'delivered')
    self.assertTrue({w_glive['id'], w_gstatic['id']}.issubset(
      {it['widget_message_id'] for it in self.api(o, 'GET', 'atrium')['items']}))
    self.assertEqual({it['widget_message_id'] for it in self.api(guest, 'GET', 'atrium')['items']},
                     {w_glive['id'], w_gstatic['id']})

  def test_explicit_cancel_message_still_cancels_widgets_and_runs_cleanup(self):
    o = self.o
    a = self.agent(o, 'w484_ca')
    b = self.agent(o, 'w484_cb')
    keep = self.agent(o, 'w484_ckeep')
    proj = self.api(o, 'POST', 'projects', {'name': 'W484 Cancel', 'member_ids': [a.pid, b.pid, keep.pid]})['project']
    cid = proj['conversation_id']
    guest = _signup_grants(self, o, 'w484_cg', project_ids=[proj['id']])

    # Case A: sole waiting mention -> explicit cancel_message cancels widget and cleans up Atrium/Bar/Guest Atrium/name/pin.
    w1 = self._post_widget(o, cid, 'Cancel Sole', mode='static', body=f'@{a.handle} cancel me', quick_listed=True)
    # Case B: two mentions -> remove a first, then explicit cancel_message while b is still waiting.
    w2 = self._post_widget(o, cid, 'Cancel Mixed', mode='static', body=f'@{a.handle} @{b.handle} cancel me', quick_listed=True)
    for mid, label in ((w1['id'], 'C1'), (w2['id'], 'C2')):
      self._owner_pin(mid, label)
      self._guest_pin(guest, mid, label)
      self._bar_on(mid)
      self.api(o, 'PUT', f'conversations/{cid}/pins/{mid}')
      self.api(o, 'PUT', f'messages/{mid}/widget/name', {'name': f'Name {label}'})

    self.api(o, 'POST', f"messages/{w1['id']}/cancel", {'reason': 'owner cancelled w1'})
    self.assertEqual(self.app.message_view(w1['id'])['state'], 'cancelled')

    self.api(o, 'PATCH', f"projects/{proj['id']}", {'member_ids': [b.pid, keep.pid]})
    self.assertEqual(self.app.message_view(w2['id'])['state'], 'waiting')
    self.api(o, 'POST', f"messages/{w2['id']}/cancel", {'reason': 'owner cancelled w2'})
    self.assertEqual(self.app.message_view(w2['id'])['state'], 'cancelled')

    # All cancel side effects ran for both widgets (bar, Guest Atrium, pins, Widgets list, widget_names).
    owner_atrium = self.api(o, 'GET', 'atrium')
    self.assertFalse({w1['id'], w2['id']} & {it['message_id'] for it in owner_atrium['bar']['items']})
    self.assertEqual(self.api(guest, 'GET', 'atrium')['items'], [])
    self.assertEqual(self.api(o, 'GET', f'conversations/{cid}/pins')['pins'], [])
    listed = {w['message_id'] for w in self.api(o, 'GET', f'conversations/{cid}/widgets?mode=all')['widgets']}
    self.assertFalse({w1['id'], w2['id']} & listed)
    with self.app.db.tx() as c:
      self.assertEqual(
        c.execute('SELECT COUNT(*) FROM widget_names WHERE message_id IN (?, ?)', (w1['id'], w2['id'])).fetchone()[0],
        0,
      )
      # Already-cancelled widget must never be resurrected by a subsequent _sync_group_message_state call.
      self.app._sync_group_message_state(c, w1['id'], self.clock())
      self.assertEqual(c.execute('SELECT state FROM messages WHERE id=?', (w1['id'],)).fetchone()[0], 'cancelled')

  def test_explicit_cancel_message_still_syncs_fired_group_wakeup(self):
    o = self.o
    ag = self.agent(o, 'w484_wk')
    proj = self.api(o, 'POST', 'projects', {'name': 'W484 Wakeup', 'member_ids': [ag.pid]})['project']
    cid = proj['conversation_id']
    wk = self.api(ag, 'POST', 'wakeups', {'conversation_id': cid, 'delay_sec': 120, 'note': 'check back'}, 201)['wakeup']
    self.clock.advance(130)
    self.assertTrue(self.app.sweep_wakeups())
    with self.app.db.read() as c:
      wrow = c.execute('SELECT state, message_id FROM agent_wakeups WHERE id=?', (wk['id'],)).fetchone()
    self.assertEqual(wrow['state'], 'fired')
    self.assertIsNotNone(wrow['message_id'])
    self.api(o, 'POST', f"messages/{wrow['message_id']}/cancel", {'reason': 'cancelled by owner'})
    self.assertEqual(self.app.message_view(wrow['message_id'])['state'], 'cancelled')
    with self.app.db.read() as c:
      self.assertEqual(c.execute('SELECT state FROM agent_wakeups WHERE id=?', (wk['id'],)).fetchone()[0], 'cancelled')

  def test_non_widget_text_message_still_cancels_on_sole_member_removal(self):
    o = self.o
    solo = self.agent(o, 'w484_txt')
    keep = self.agent(o, 'w484_tkeep')
    proj = self.api(o, 'POST', 'projects', {'name': 'W484 Text', 'member_ids': [solo.pid, keep.pid]})['project']
    cid = proj['conversation_id']

    txt = self.api(o, 'POST', f'conversations/{cid}/messages', {'body': f'@{solo.handle} pending text'})['message']
    self.assertEqual(txt['state'], 'waiting')
    self.api(o, 'PATCH', f"projects/{proj['id']}", {'member_ids': [keep.pid]})
    after = self.app.message_view(txt['id'])
    self.assertEqual(after['state'], 'cancelled')
    self.assertEqual([(d['handle'], d['state'], d['state_reason']) for d in after['deliveries']],
                     [(solo.handle, 'cancelled', 'removed from chat')])


if __name__ == '__main__':
  unittest.main()
