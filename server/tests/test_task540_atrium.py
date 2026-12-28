"""Owner Calendar placement uses the same order as pins without changing shared revisions."""

import json
from pathlib import Path
import sys

TESTS = Path(__file__).resolve().parent
for path in (TESTS, TESTS.parent):
  if str(path) not in sys.path:
    sys.path.insert(0, str(path))

from test_task401_atrium_remote import _AtriumRemoteBase  # noqa: E402
from test_task536_navigation import native, _signup_grants  # noqa: E402


CAL = {'kind': 'native', 'id': 'calendar'}


def move(target=CAL, folder=None, before=None):
  return dict(op='move', target=target, folder_id=folder, before=before)


class _CalendarPlacement(_AtriumRemoteBase):
  def setUp(self):
    super().setUp()
    self.o = self.owner()
    self.consul = self.agent(self.o, 'cal_consul')
    self._set_role(self.o, self.consul, 'consul')
    self.cid = self.api(self.o, 'POST', 'projects', dict(name='Calendar', member_ids=[self.consul.pid]))['project']['conversation_id']

  def read(self, actor=None):
    return self.api(actor or self.o, 'GET', 'atrium')

  def apply(self, *ops, actor=None, status=200):
    return self.api(actor or self.o, 'POST', 'atrium/ops',
                    dict(expected_rev=self.read(actor)['rev'], ops=ops), status)

  def pin(self, title, **kwargs):
    mid = self._make_widget(self.consul, self.cid, title, mode='static')
    return dict(op='pin', widget_message_id=mid, **kwargs)


class CalendarOrderTests(_CalendarPlacement):
  def test_reorder_and_every_before_native(self):
    a = self.apply(self.pin('Journal'), native(True, True, True))
    item = a['order'][0]
    self.assertEqual(a['order'], [item, CAL])
    viewer = self.read(self.consul)
    b = self.apply(move(before=item))
    self.assertEqual(b['order'], [CAL, item])
    self.assertEqual(b['rev'], a['rev'] + 1)
    self.assertEqual(viewer, self.read(self.consul))
    self.assertEqual(self.read()['order'], b['order'])
    org = self._save_org(self.o)
    c = self.apply(dict(op='folder_create', name='Work', before=CAL), self.pin('Steps', before=CAL),
                   dict(op='remote_pin', saved_guest_org_id=org['id'], remote_conv_id=1,
                        remote_message_id=55, before=CAL), move(item, before=CAL))
    self.assertEqual([r['kind'] for r in c['order']], ['folder', 'item', 'remote_item', 'item', 'native'])
    self.assertEqual(c['native_items'][0]['sort_key'], 5120)
    f, other, remote = c['order'][:3]
    self.assertEqual(self.apply(move(remote, before=CAL), move(f, before=CAL))['order'],
                     [other, item, remote, f, CAL])
    audit = self.api(self.o, 'GET', 'atrium/audit')['entries']
    change = next(row for row in audit if row['rev'] == b['rev'])
    self.assertEqual((change['op'], change['target_id'], change['widget_message_id']), ('native', 0, None))
    self.assertEqual(change['after']['sort_key'], 1024)


class CalendarBatchTests(_CalendarPlacement):
  def test_atomic_folder_toggle_unpin_and_invalid_batch(self):
    a = self.apply(native(True), self.pin('Notes'))
    item = a['order'][0]
    create = dict(op='folder_create', name='Plans', temp_id='temp', before=CAL)
    self.apply(create, move(folder='temp'), move(item, before=CAL), status=422)
    self.assertEqual(self.read()['order'], a['order'])
    b = self.apply(create, move(folder='temp'), move(item, 'temp', CAL))
    fid = b['folders'][0]['id']
    self.assertEqual(b['rev'], a['rev'] + 1)
    self.assertEqual(b['folders'][0]['entries'], [item, CAL])
    self.assertEqual(b['folders'][0]['item_count'], 2)
    for op in (native(True, True), native(True, True, True), move(folder=fid, before=CAL)):
      cal = self.apply(op)['native_items'][0]
      self.assertEqual((cal['folder_id'], cal['sort_key']), (fid, 2048))
    c = self.apply(move(folder=fid, before=item))
    self.assertEqual(c['folders'][0]['entries'], [CAL, item])
    self.assertEqual(self.apply(move(before=b['order'][0]))['order'][0], CAL)
    d = self.apply(move(folder=fid), native(False, True, True))
    self.assertEqual(d['native_items'][0], dict(CAL, pinned=False, header=True, mobile=True, folder_id=None, sort_key=None))
    self.assertEqual(d['folders'][0]['entries'], [item])
    self.apply(move(), status=404)
    self.apply(move(item, before=CAL), status=422)
    self.apply(dict(op='lock', target=CAL, locked=True), status=422)
    self.apply(native(True), move(folder=99999), status=404)
    self.assertEqual(self.apply(native(True))['order'][-1], CAL)


class CalendarDeleteTests(_CalendarPlacement):
  def test_delete_modes_and_curator_cannot_unpin_private_item(self):
    self.apply(self.pin('Root'))
    for mode, owner, header, keep in [('promote', True, True, True), ('remove', True, True, False),
                                       ('move_to_top', True, False, True), ('unpin', True, False, False),
                                       ('remove', False, True, True)]:
      with self.subTest(mode=mode, owner=owner):
        a = self.apply(native(True, header, header), dict(op='folder_create', name='Plans', temp_id='f'),
                       move(folder='f'))
        fid = a['folders'][0]['id']
        self.apply(dict(op='folder_delete', folder_id=fid, items=mode), actor=self.o if owner else self.consul)
        b = self.read()
        self.assertEqual(b['folders'], [])
        self.assertEqual(CAL in b['order'], keep)
        if header or keep:
          self.assertEqual(b['native_items'], [dict(CAL, pinned=keep, header=header, mobile=header,
                                                   folder_id=None, sort_key=2048 if keep else None)])
        else:
          self.assertNotIn('native_items', b)


class CalendarLegacyTests(_CalendarPlacement):
  def test_legacy_orphan_and_tie(self):
    item = self.apply(self.pin('Journal'))['order'][0]
    for fields in ({}, dict(folder_id=999, sort_key=1), dict(folder_id=None, sort_key=1024)):
      with self.app.db.tx() as c:
        cal = dict(CAL, pinned=True, header=False, mobile=False, **fields)
        c.execute("INSERT OR REPLACE INTO meta VALUES ('atrium_native_calendar', ?)", (json.dumps(cal),))
      self.assertEqual(self.read()['order'], [item, CAL])
      self.assertIsNone(self.read()['native_items'][0]['folder_id'])
      self.assertEqual(self.apply(move(before=item))['order'], [CAL, item])
      self.apply(native())


class CalendarPrivacyTests(_CalendarPlacement):
  def test_hidden_owner_order_and_folder_count_no_stale_rev_oracle(self):
    senator = self.agent(self.o, 'cal_senator')
    self._set_role(self.o, senator, 'senator')
    viewers = [self.consul, senator, _signup_grants(self, self.o, 'cal_guest')]
    first = self.apply(dict(op='folder_create', name='Work'), self.pin('Journal'))
    fid = first['folders'][0]['id']
    item = first['order'][0]
    snapshots = [self.read(v) for v in viewers]
    for ops in ([native(True, True)], [move(folder=fid)], [move(before=item)], [native()]):
      self.apply(*ops)
      for viewer, expected in zip(viewers, snapshots):
        self.assertEqual(self.read(viewer), expected)
        for op in (move(), move(item, before=CAL), dict(op='folder_create', name='Test', before=CAL)):
          self.api(viewer, 'POST', 'atrium/ops', dict(expected_rev=999, ops=[op]), 403)
    self.assertEqual(self.read(self.consul)['folders'][0]['item_count'], 0)


class CalendarOverflowTests(_CalendarPlacement):
  def test_owner_capacity_and_silent_promotion_for_curator(self):
    org = self._save_org(self.o)
    a = self.apply(native(True, True, True), dict(op='folder_create', name='Team', temp_id='team'),
                   *[dict(op='remote_pin', saved_guest_org_id=org['id'], remote_conv_id=1,
                          remote_message_id=100+i, folder_id='team') for i in range(24)])
    fid = a['folders'][0]['id']
    self.apply(move(folder=fid), status=409)
    moved = a['folders'][0]['entries'][0]
    self.apply(move(moved), move(folder=fid))
    pin = self.pin('New', folder_id=fid)
    self.apply(pin, status=409)
    b = self.apply(pin, actor=self.consul)
    self.assertEqual(b['folders'][0]['item_count'], 1)
    self.assertNotIn('native_items', b)
    self.assertNotIn('entries', b['folders'][0])
    self.assertNotIn(CAL, b['order'])
    c = self.read()
    self.assertEqual(c['folders'][0]['item_count'], 24)
    self.assertEqual(c['order'][-1], CAL)
    self.assertTrue(c['native_items'][0]['mobile'])
    local = dict(kind='item', id=b['items'][0]['id'])
    self.apply(move(local), move(folder=fid))
    self.apply(move(local, fid), actor=self.consul)
    self.assertEqual(self.read()['order'][-1], CAL)
    self.assertEqual(self.read()['folders'][0]['item_count'], 24)
