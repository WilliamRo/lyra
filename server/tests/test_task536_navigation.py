"""The Calendar tile and header preferences are native Owner-only Atrium data."""

import json
from pathlib import Path
import sys

TESTS = Path(__file__).resolve().parent
for path in (TESTS, TESTS.parent):
  if str(path) not in sys.path:
    sys.path.insert(0, str(path))

from test_atrium import _AtriumBase  # noqa: E402
from test_task365_guest_matrix import _signup_grants  # noqa: E402


def native(pinned=False, header=False, mobile=False):
  return dict(op='native', id='calendar', pinned=pinned, header=header, mobile=mobile)


class NativeCalendarAtriumTests(_AtriumBase):
  def test_only_owner_can_read_or_set_shortcuts(self):
    o = self.owner()
    guest = _signup_grants(self, o, 'cal_guest')
    senator = self.agent(o, 'cal_curator')
    self._set_role(o, senator, 'senator')
    consul = self.agent(o, 'cal_consul')
    self._set_role(o, consul, 'consul')
    curators = (guest, senator, consul)
    viewers = [self.api(c, 'GET', 'atrium') for c in curators]
    original = self.api(o, 'GET', 'atrium')
    board_count = self.api(o, 'GET', 'board')['atrium_count']
    body = dict(expected_rev=original['rev'], client_op_id='native-calendar-test',
                ops=[native(True, True, True)])
    saved = self.api(o, 'POST', 'atrium/ops', body)
    self.assertEqual(saved['native_items'], [dict(kind='native', id='calendar', pinned=True, header=True,
                                                  mobile=True, folder_id=None, sort_key=1024)])
    self.assertEqual(saved['rev'], original['rev'] + 1)
    self.assertEqual(self.api(o, 'POST', 'atrium/ops', body), saved)
    self.assertEqual(self.api(o, 'GET', 'board')['atrium_count'], board_count + 1)
    read = self.api(o, 'GET', 'atrium')
    self.assertEqual(read['order'], original['order'] + [dict(kind='native', id='calendar')])
    for k in ('bar', 'items', 'remote_items', 'folders'):
      self.assertEqual(original[k], read[k])
    self.assertEqual(read['native_items'], saved['native_items'])
    for viewer, before in zip(curators, viewers):
      self.assertNotIn('native_items', before)
      self.assertEqual(self.api(viewer, 'GET', 'atrium'), before)
      self.api(viewer, 'POST', 'atrium/ops', body, 403)
    self.api(o, 'POST', 'atrium/ops', dict(expected_rev=original['rev'], ops=[native()]), 409)
    for op in (native(header=True), native(pinned=True), native()):
      read = self.api(o, 'POST', 'atrium/ops', dict(expected_rev=read['rev'], ops=[op]))
      self.assertEqual(self.api(o, 'GET', 'board')['atrium_count'], board_count + int(op['pinned'] or op['header']))
    self.assertNotIn('native_items', read)
    with self.app.db.read() as c:
      self.assertIsNone(c.execute("SELECT value FROM meta WHERE key='atrium_native_calendar'").fetchone())
      rows = c.execute("SELECT widget_message_id,after_json FROM atrium_audit WHERE op='native' ORDER BY id").fetchall()
      self.assertEqual(len(rows), 4)
      self.assertTrue(all(row[0] is None for row in rows))
      self.assertEqual(json.loads(rows[0][1]), saved['native_items'][0])

  def test_strict_native_flags_and_atomicity(self):
    o = self.owner()
    before = self.api(o, 'GET', 'atrium')
    for invalid in (native(mobile=True), native(header=1), native(pinned='true'),
                    dict(native(), id='other'), dict(native(), title='Private'), {'op': 'native', 'id': 'calendar'}):
      self.api(o, 'POST', 'atrium/ops', dict(expected_rev=before['rev'], ops=[native(True), invalid]), 422)
      self.assertEqual(self.api(o, 'GET', 'atrium'), before)
