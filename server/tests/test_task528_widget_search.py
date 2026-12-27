"""Task #528: Quick Switcher searches readable widget names and titles."""
from pathlib import Path
import sys
import unittest
from urllib.parse import urlencode

TESTS = Path(__file__).resolve().parent
for path in (TESTS, TESTS.parent):
  if str(path) not in sys.path:
    sys.path.insert(0, str(path))

from lyra_server.guest_redact import MASK  # noqa: E402
from lyra_server.widgets import _widget_name_norm, _widget_search_compact, _widget_search_rank  # noqa: E402
from test_task365_guest_matrix import _signup_grants  # noqa: E402
from test_task381_backend import _Task381Base  # noqa: E402


class WidgetMatchTests(unittest.TestCase):
  def test_compaction_preserves_literal_ranks_and_rename_distinctions(self):
    def rank(value, q):
      query = _widget_name_norm(q)
      return _widget_search_rank(value, query, _widget_search_compact(query), None)

    self.assertEqual(rank('Straße  View', 'STRASSE VIEW'), 0)
    self.assertEqual(rank('ＡＢ CD', 'ab'), 1)
    for sep in (' ', '-', '_', '.', '/', '\\', '—', '·'):
      self.assertEqual(rank('ab' + sep + 'cd', 'abcd'), 3, sep)
      self.assertEqual(rank('abcd', 'ab' + sep + 'cd'), 3, sep)
      self.assertNotEqual(_widget_name_norm('ab' + sep + 'cd'), 'abcd')
    self.assertEqual(rank('Release 5.1', '5.1'), 2)
    self.assertIsNone(rank('abcd', '._-/'))
    self.assertIsNone(rank(None, 'abc'))


class WidgetSearchTests(_Task381Base):
  def board(self, label):
    self.o = self.owner()
    self.a = self.agent(self.o, 'search528_' + label)
    self.project = self.api(self.o, 'POST', 'projects', {
      'name': label, 'member_ids': [self.a.pid],
    })['project']
    self.cid = self.project['conversation_id']

  def add(self, title, name=None, *, live=False):
    mid = self._send_widget(self.a, self.cid, title, mode='live' if live else 'static')['message']['id']
    if name:
      self.api(self.o, 'PUT', f'messages/{mid}/widget/name', {'name': name})
    return mid

  def search(self, q, actor=None, **opts):
    return self.api(actor or self.o, 'GET', 'widgets/search?' + urlencode(dict(q=q, **opts)))['results']

  def ids(self, *args, **opts):
    return [r['message_id'] for r in self.search(*args, **opts)]

  def test_name_then_title_ranks_and_compact_fallback(self):
    self.board('rank')
    exact = self.add('North-Star', 'Polar')
    prefix = self.add('Second', 'Polar Guide')
    inside = self.add('Third', 'The Polar Desk')
    title = self.add('Polar')
    self.clock.advance(61)
    title_prefix = self.add('Polar Chart', 'Renamed')
    title_inside = self.add('My Polar Chart')
    rows = self.search('POLAR')
    self.assertEqual([r['message_id'] for r in rows],
                     [exact, prefix, inside, title, title_prefix, title_inside])
    self.assertEqual((rows[3]['custom_name'], rows[3]['display_name'], rows[3]['renamed_at']),
                     (None, 'Polar', None))
    self.assertEqual(rows[4]['display_name'], 'Renamed')
    self.assertEqual(self.ids('polar', limit=3), [exact, prefix, inside])
    for q in ('NORTHSTAR', 'Ｎｏｒｔｈ star', 'north_s.t/a-r'):
      self.assertEqual(self.ids(q), [exact], q)
    for q in ('polarguide', 'polar-gu_ide', 'lar.gui/de'):
      self.assertEqual(self.ids(q), [prefix], q)
    # Compact-only hits tie within each field, so recency and then ID decide.
    self.assertEqual(self.ids('Po la-r'), [inside, prefix, exact, title_inside, title_prefix, title])
    self.assertEqual(self.ids('deskthird'), [])
    self.assertEqual(self.ids('___'), [])
    self.assertEqual(self.ids('-'), [exact])
    self.assertEqual(self.ids('   '), [])
    kind, result = self._mcp(self.a, 'widget_search', {'q': 'mypolarchart'})
    self.assertEqual((kind, [r['message_id'] for r in result['results']]), ('ok', [title_inside]))

  def test_literal_hits_come_before_newer_compact_ones(self):
    self.board('literal')
    title = self.add('Release 5.1 notes')
    self.clock.advance(61)
    compact = [self.add(f'Task 51{i}') for i in range(3)]
    self.assertEqual(self.ids('5.1'), [title, *reversed(compact)])
    self.assertEqual(self.ids('5.1', limit=1), [title])
    self.clock.advance(61)
    name = self.add('Crate', 'Crate 51')
    self.assertEqual(self.ids('5.1'), [name, title, *reversed(compact)])
    # A masked name keeps the best rank of its visible parts, whichever comes first.
    self.api(self.o, 'PUT', 'guest-redaction', {'terms': ['privatecode']})
    guest = _signup_grants(self, self.o, 'search528l', project_ids=[self.project['id']])
    masked = self.add('Row 51 privatecode v5.1')
    self.assertEqual(self.ids('5.1', guest), [name, masked, title, *reversed(compact)])

  def test_recency_ties_floatable_and_cancelled(self):
    self.board('recent')
    live = self.add('Board One', live=True)
    static = self.add('Board Two')
    cancelled = self.add('Board Three')
    with self.app.db.tx() as c:
      c.execute("UPDATE messages SET state='cancelled' WHERE id=?", (cancelled,))
    self.assertEqual(self.ids('board'), [static, live])
    self.clock.advance(3)
    self.api(self.a, 'PATCH', f'messages/{live}/widget', {'expected_rev': 1, 'ended': True})
    rows = self.search('board')
    self.assertEqual([(r['message_id'], r['floatable']) for r in rows], [(live, False), (static, True)])
    self.assertEqual(self.ids('board', floatable_only=1), [static])

  def test_unnamed_acl_and_guest_redaction_are_applied_before_matching(self):
    self.board('access')
    visible = self.add('Map Room')
    hidden_cid = self.api(self.o, 'POST', 'projects', {'name': 'Other'})['project']['conversation_id']
    hidden = self._send_widget(self.o, hidden_cid, 'Map Room', mode='static')['message']['id']
    self.api(self.o, 'PUT', 'guest-redaction', {'terms': ['privatecode']})
    guest, peer = [_signup_grants(self, self.o, handle, project_ids=[self.project['id']])
                   for handle in ('search528g', 'search528p')]
    self.api(guest, 'POST', 'messages', {'to': self._handle(peer), 'body': 'hello'})
    dm = next(cv['id'] for cv in self.api(guest, 'GET', 'conversations')['conversations']
              if cv['kind'] == 'human_dm')
    private = self._send_widget(guest, dm, 'Map Room', mode='static')['message']['id']
    self.assertCountEqual(self.ids('maproom'), [visible, hidden])
    self.assertEqual(self.ids('maproom', self.a), [visible])
    self.assertCountEqual(self.ids('maproom', guest), [visible, private])
    self.assertCountEqual(self.ids('maproom', self._guest_shell(guest)), [visible, private])

    by_title = self.add('West privatecode Wing')
    by_name = self.add('Other title', 'West privatecode Wing')
    for q in ('privatecode', 'redacted', 'westwing', 'west-wing', 'st wi'):
      self.assertEqual(self.ids(q, guest), [], q)
    for q in ('west', 'wi-ng'):
      rows = self.search(q, guest)
      self.assertEqual([r['message_id'] for r in rows], [by_name, by_title])
      for row in rows:
        self.assertEqual(row['display_name'], f'West {MASK} Wing')
        self.assertNotIn('privatecode', str(row))


if __name__ == '__main__':
  unittest.main()
