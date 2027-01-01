"""Calendar permissions, atomic changes and date projections through the real REST server."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_server import Client, ServerCase  # noqa: E402
from test_task365_guest_matrix import _signup_grants, TRUSTED_HOME, PASSWORD  # noqa: E402
from lyra_server import web, guest_stream  # noqa: E402
from lyra_server.events import ApiError  # noqa: E402


DAY = '2026-03-09'
EVENT = dict(day_date=DAY, title='Team review', start_minute=600, end_minute=660, timezone='UTC')
ERRAND = dict(kind='errand', title='Buy tea', day_date=DAY)
ENTRIES = 'calendar/entries'
BUSY_KEYS = {'busy_only', 'kind', 'day_date', 'start_minute', 'end_minute', 'timezone', 'start_at', 'end_at'}


class CalendarTests(ServerCase):
  def setUp(self):
    if not hasattr(type(self), 'admin'):
      self.clock.t = datetime(2026, 3, 9, 9, tzinfo=timezone.utc).timestamp()
      cls = type(self)
      cls.admin = self.owner()
      cls.sen = self.agent(self.admin, 'cal-sen')
      cls.consul = self.agent(self.admin, 'cal-consul')
      cls.plain = self.agent(self.admin, 'cal-normal')
      for key, who in (('senators', self.sen), ('consuls', self.consul)):
        self.api(self.admin, 'POST', 'senate/' + key, {'principal_id': who.pid})
    with self.app.db.tx() as c:
      c.execute('DELETE FROM calendar_entries')

  def summary(self, original):
    row = original.copy()
    row.pop('reminder_minutes', None)  # Owner detail only
    notes = row.pop('notes')
    latest = None if row['updated_by'] not in (self.consul.pid, self.sen.pid) else dict(actor_id=row['updated_by'], at=row['updated_at'])
    return dict(row, has_notes=bool(notes), notes_preview=notes[:120], attachment_count=0,
                child_count=0, last_non_owner_change=latest)

  def detail(self, entry):
    row = self.api(self.admin, 'GET', f"{ENTRIES}/{entry['id']}")['entry']
    self.assertEqual(row.pop('history'), self.history(self.admin, entry))
    self.assertEqual(row.pop('attachments'), [])
    self.assertEqual(row.pop('children'), [])
    if not row['locked']:
      self.assertEqual(row.pop('creator')['id'], entry['created_by'])
    if 'reminder_minutes' not in entry:
      self.assertIsNone(row.pop('reminder_minutes'))
    if 'parent_review' not in entry:
      self.assertEqual(row.pop('parent_review'), 0)
    return row

  def _trust(self, owner, guest, origin):
    self.api(owner, 'PATCH', f'admin/guests/{guest.pid}', {'trusted_origin': origin})

  def create(self, who, data=EVENT, **fields):
    return self.api(who, 'POST', ENTRIES, dict(data, **fields), 201)['entry']

  def patch(self, who, entry, expected=200, **fields):
    return self.api(who, 'PATCH', f"{ENTRIES}/{entry['id']}",
                    dict(expected_version=entry['version'], **fields), expected)

  def history(self, who, entry):
    return self.api(who, 'GET', f"{ENTRIES}/{entry['id']}/history")['history']

  def restore(self, who, entry, expected=200):
    return self.api(who, 'POST', f"{ENTRIES}/{entry['id']}/put-back",
                    {'expected_version': entry['version']}, expected)

  def test_guests_bots_and_ordinary_agents_cannot_access_any_route(self):
    owner = self.admin
    project = self.api(owner, 'POST', 'projects', {'name': 'Calendar QA', 'member_ids': [self.sen.pid]})['project']
    guest = _signup_grants(self, owner, 'cal-guest', project_ids=[project['id']])
    bearer, shell, bot = Client(self.base), Client(self.base, origin=TRUSTED_HOME), Client(self.base)
    bearer.token = self.api(owner, 'POST', f'admin/guests/{guest.pid}/token/rotate', {}, 201)['token']
    shell.token = self.api(shell, 'POST', 'auth/guest/shell-login',
                           {'username': guest.username, 'password': PASSWORD})['token']
    mid = self.api(self.sen, 'POST', f"conversations/{project['conversation_id']}/widgets",
                   dict(mode='live', title='Probe', html='<b>Safe</b>', body='Probe', summary='Probe', public={'a': 1}), 201)['message']['id']
    bot.token = self.api(self.sen, 'POST', f'messages/{mid}/widget/bot',
                         dict(label='Calendar test', scopes=['read_state']), 201)['token']
    key = f"{ENTRIES}/{self.create(owner)['id']}"
    for client in (self.plain, guest, bearer, shell, bot):
      for verb, target in [('GET', 'calendar'), ('GET', 'calendar/free-busy'), ('POST', 'calendar/conflicts'),
                           ('GET', key), ('POST', ENTRIES), ('PATCH', key), ('GET', key+'/history'),
                           ('POST', key+'/put-back')]:
        with self.subTest(verb=verb, target=target):
          self.assertEqual(self.api(client, verb, target, None if verb == 'GET' else {}, 403)['error'], 'forbidden')
    self.api(Client(self.base), 'GET', 'calendar', expected=401)
    self.assertEqual(owner.call('GET', '/api/v1/calendar', headers={'Authorization': 'Bearer ' + bot.token})[0], 403)

  def test_source_links_survive_history_without_embedding_message_bodies(self):
    project = self.api(self.admin, 'POST', 'projects', {'name': 'Schedule', 'member_ids': [self.sen.pid]})['project']
    task = self.api(self.admin, 'POST', f"projects/{project['id']}/tasks",
                    {'title': 'Work session', 'assignee_ids': [self.sen.pid]})['task']
    msg = self.api(self.admin, 'POST', f"conversations/{task['conversation_id']}/messages",
                   {'body': 'Source body stays in the chat'})['message']
    source = dict(source_message_id=msg['id'], source_task_id=task['id'])
    e = self.create(self.sen, **source)
    source['source_conversation_id'] = task['conversation_id']
    self.patch(self.consul, e, title='Rescheduled review', reason='Clarity')
    items = self.history(self.sen, e)
    self.assertEqual(len(items), 2)
    for obj in (e, *items, items[-1]['before'], items[-1]['after']):
      self.assertEqual({k: obj[k] for k in source}, source)
    self.assertNotIn('Source body', json.dumps(items))
    for wrong in (project['conversation_id'], float(task['conversation_id']), True):
      self.api(self.sen, 'POST', ENTRIES, dict(EVENT, **dict(source, source_conversation_id=wrong)), 422)

  def test_origin_required_and_malformed_payload(self):
    who = self.owner()
    for who.origin in (None, 'https://elsewhere.example', 'null'):
      self.api(who, 'POST', ENTRIES, EVENT, 403)
    who.origin = None
    self.assertEqual(who.call('POST', '/api/v1/' + ENTRIES, EVENT, {'Sec-Fetch-Site': 'same-origin'})[0], 403)
    self.api(self.admin, 'POST', ENTRIES, b'{"locked":1,"locked":0}', 400)
    self.assertEqual(self.api(self.admin, 'GET', 'calendar')['entries'], [])

  def test_demoted_actor_cannot_use_a_stale_role_snapshot(self):
    a = self.agent(self.admin, 'former-sen')
    self.api(self.admin, 'POST', 'senate/senators', {'principal_id': a.pid})
    stale = self.app.principal_for_token(a.token)
    self.api(self.admin, 'DELETE', f'senate/senators/{a.pid}')
    for fn, args in [(self.app.calendar_list, ()), (self.app.calendar_create, (EVENT,)),
                     (self.app.calendar_get, (1,)), (self.app.calendar_history, (1,)),
                     (self.app.calendar_update, (1, {})), (self.app.calendar_put_back, (1, {}))]:
      with self.assertRaises(ApiError) as ctx:
        fn(stale, *args)
      self.assertEqual(ctx.exception.status, 403)

  def test_only_busy_projection_and_no_locked_history_or_conflict_echo(self):
    event = self.create(self.admin, title='Hidden name', notes='Hidden note')
    errand = self.create(self.admin, ERRAND, title='Hidden errand')
    self.assertEqual((event['scope'], event['locked']), ('personal', 1))
    self.assertEqual(len(self.api(self.admin, 'GET', 'calendar')['entries']), 2)
    for actor in (self.sen, self.consul):
      result = self.api(actor, 'GET', 'calendar')
      self.assertIn('no-store', actor.last_headers['Cache-Control'])
      self.assertNotIn('Hidden', json.dumps(result))
      self.assertEqual(result['errands_today'], [])
      self.assertEqual(result['entries'], [result['next_event']])
      self.assertEqual(set(result['next_event']), BUSY_KEYS)
      self.assertIs(result['next_event']['busy_only'], True)
      self.assertEqual(result['entries'], self.api(actor, 'GET', 'calendar/free-busy')['entries'])
      for hidden in (event, errand):
        path = f"{ENTRIES}/{hidden['id']}"
        for suffix in ('', '/history'):
          self.assertEqual(self.api(actor, 'GET', path+suffix, expected=403)['error'], 'entry_locked')
        for data in ({'expected_version': 90, 'title': 'Peek'}, {'action': 'complete'}, {'locked': 0}):
          denied = self.api(actor, 'PATCH', path, data, 403)
          self.assertEqual(denied['error'], 'entry_locked')
          self.assertNotIn('current', denied)
          self.assertNotIn('Hidden', json.dumps(denied))
    unlocked = self.patch(self.admin, event, locked=0, title='Public', notes='')['entry']
    self.assertNotIn('Hidden', json.dumps(self.history(self.sen, unlocked)))
    self.assertEqual([h['action'] for h in self.history(self.admin, unlocked)], ['create', 'unlock'])
    self.patch(self.sen, unlocked, notes='Fine', reason='New information')
    self.assertEqual(self.history(self.consul, unlocked)[-1]['after']['notes'], 'Fine')
    self.assertNotIn('Hidden', json.dumps(self.history(self.sen, unlocked)))

  def test_move_chain_owner_put_back_and_one_atomic_delivery(self):
    e = self.create(self.admin, scope='lyra', notes='Keep this off the wire')
    self.assertEqual(e['locked'], 0)
    self.assertEqual(e['weekday'], 'Monday')
    a = self.patch(self.sen, e, start_minute=630, reason='Planning')['entry']
    b = self.patch(self.consul, a, action='move', day_date='2026-03-11', timezone='Asia/Shanghai',
                   start_minute=675, end_minute=720, reason='Later slot')['entry']
    self.assertEqual([b[k] for k in ('last_move_from_day', 'last_move_from_start', 'last_move_from_end',
                                     'last_move_from_timezone', 'last_move_reason', 'last_move_by')],
                     [DAY, 600, 660, 'UTC', 'Later slot', self.consul.pid])
    self.restore(self.sen, b, 403)
    self.restore(self.admin, a, 409)
    with mock.patch.object(self.app, '_send_in_tx', side_effect=ApiError(409, 'busy')):
      self.restore(self.admin, b, 409)
    self.assertEqual(self.detail(b), b)
    last = self.app.db.one('SELECT coalesce(max(id),0) FROM messages')[0]
    restored = self.restore(self.admin, b)['entry']
    self.assertEqual(restored['version'], 4)
    for k in ('day_date', 'start_minute', 'end_minute', 'timezone', 'start_at', 'end_at'):
      self.assertEqual(restored[k], e[k])
    self.assertFalse(any(v for k, v in restored.items() if k.startswith('last_move_')))
    self.restore(self.admin, b, 409)
    self.restore(self.admin, restored, 409)
    self.assertEqual([r['action'] for r in self.history(self.admin, e)], ['create','move','move','put_back'])
    dm, = self.app.db.all('SELECT m.*, c.kind FROM messages m JOIN conversations c ON m.conversation_id=c.id '
                          'WHERE m.id>?', (last,))
    self.assertEqual((dm['kind'], dm['recipient_id']), ('owner_agent', self.consul.pid))
    self.assertIn(e['title'], dm['body'])
    self.assertIn(DAY+' 10:00-11:00 UTC', dm['body'])
    self.assertNotIn(e['notes'], dm['body'])

  def _check_closed_put_back(self, action, status):
    entry = self.create(self.admin, scope='lyra')
    moved = self.patch(self.sen, entry, action='move', start_minute=720, end_minute=780,
                       reason='Later slot')['entry']
    # An agent closing the entry leaves the move pending for the Owner.
    closed = self.patch(self.consul, moved, action=action, reason='Finished')['entry']
    self.assertEqual((closed['status'], closed['last_move_by']), (status, self.sen.pid))
    history = self.history(self.admin, closed)
    before = self.app.events.latest_id()
    last = self.app.db.one('SELECT coalesce(max(id),0) FROM messages')[0]

    self.assertEqual(self.restore(self.admin, moved, 409)['error'], 'version_conflict')
    self.assertEqual(self.restore(self.admin, closed, 409)['error'], 'calendar_status')

    self.assertEqual(self.detail(closed), closed)
    self.assertEqual(self.history(self.admin, closed), history)
    self.assertEqual(self.app.events.latest_id(), before)
    self.assertIsNone(self.app.db.one('SELECT 1 FROM messages WHERE id>?', (last,)))

  def test_put_back_rejects_cancelled_move_without_notification(self):
    self._check_closed_put_back('cancel', 'cancelled')

  def test_put_back_rejects_completed_move_without_notification(self):
    self._check_closed_put_back('complete', 'done')

  def test_owner_lock_preserves_put_back_without_private_title(self):
    entry = self.create(self.sen)
    moved = self.patch(self.sen, entry, end_minute=700, reason='More time')['entry']
    locked = self.patch(self.admin, moved, locked=True, title='Do not disclose')['entry']
    self.patch(self.sen, moved, 403, action='cancel', reason='Changed plans')
    self.restore(self.admin, locked)
    message = self.app.db.one('SELECT body FROM messages ORDER BY id DESC LIMIT 1')['body']
    self.assertNotIn('Do not disclose', message)
    self.assertIn('10:00-11:00 UTC', message)

  def test_one_concurrent_write_wins_and_the_other_refetches(self):
    entry = self.create(self.sen)
    def update(client):
      return client.call('PATCH', f"/api/v1/{ENTRIES}/{entry['id']}",
                         dict(expected_version=1, notes='Details', reason='Review'))
    with ThreadPoolExecutor(max_workers=2) as pool:
      (a, _), (b, conflict) = sorted(pool.map(update, (self.sen, self.consul)))
    self.assertEqual((a, b), (200, 409))
    self.assertEqual((conflict['error'], conflict['current']['version']), ('version_conflict', 2))
    self.assertEqual(len(self.history(self.admin, entry)), 2)
    self.assertEqual(self.detail(conflict['current']), conflict['current'])

  def test_conflicts_are_half_open_cross_zone_redacted_and_skip_closed(self):
    secret = self.create(self.admin, notes='Secret', title='Private appointment')
    visible = self.create(self.consul, start_minute=660, end_minute=700)
    candidate = dict(EVENT, timezone='Asia/Shanghai', start_minute=1130, end_minute=1150)
    expected = dict(busy_only=True, day_date=DAY, start_minute=600, end_minute=660)
    preview = {k: candidate[k] for k in ('day_date', 'timezone', 'start_minute', 'end_minute')}
    preview_result = self.api(self.sen, 'POST', 'calendar/conflicts', preview)
    self.assertEqual(preview_result['conflicts'][0], expected)
    self.assertEqual(preview_result['conflicts'][1], {k: v for k, v in visible.items() if k not in ('notes', 'location', 'reminder_minutes')})
    self.api(self.sen, 'POST', 'calendar/conflicts', dict(preview, entry_id=secret['id']), 403)
    result = self.api(self.sen, 'POST', ENTRIES, candidate, 201)
    self.assertEqual(result['conflicts'], preview_result['conflicts'])
    moved = self.patch(self.consul, result['entry'], action='move', end_minute=1140, reason='Avoid the overlap')
    self.assertEqual(moved['conflicts'], [expected])
    updated = self.patch(self.admin, moved['entry'], title='Revised')
    self.assertEqual(updated['conflicts'], [{k: v for k, v in secret.items() if k not in ('notes', 'location', 'reminder_minutes')}])
    self.patch(self.admin, secret, action='cancel')
    self.assertEqual(self.api(self.sen, 'POST', 'calendar/conflicts',
                             dict(preview, end_minute=1140, entry_id=moved['entry']['id']))['conflicts'], [])
    busy = self.api(self.admin, 'GET', 'calendar/free-busy')['entries']
    self.assertEqual(len(busy), 2)
    self.assertEqual(busy, [self.summary(updated['entry']), self.summary(dict(visible, parent_review=0))])
    for row in busy:
      row.pop('parent_review')
    self.assertEqual(self.api(self.sen, 'GET', 'calendar/free-busy')['entries'], busy)

  def test_windows_clock_range_and_skipped_midnight(self):
    for day in ('1969-12-31', '3201-01-01'):
      item = self.create(self.admin, day_date=day)
      self.assertEqual(self.api(self.admin, 'GET', 'calendar?from=' + day)['entries'], [self.summary(item)])
    # Cairo skips from 23:59 to 01:00. The end of the 23rd coincides with
    # the start of the calendar window on the 24th.
    fields = dict(timezone='Africa/Cairo', start_minute=1380, end_minute=1440)
    item = self.create(self.admin, day_date='2026-04-23', **fields)
    self.assertEqual(item['end_at'] - item['start_at'], 3600)
    self.assertEqual(self.api(self.admin, 'GET', 'calendar?from=2026-04-24&tz=Africa/Cairo')['entries'], [])
    self.api(self.admin, 'POST', ENTRIES, dict(EVENT, day_date='2026-04-24', timezone='Africa/Cairo',
                                             start_minute=30, end_minute=90), 422)

  def test_dst_gaps_folds_and_utc_range_crossing_midnight(self):
    zone = 'America/New_York'
    short = self.create(self.admin, day_date='2026-03-08', timezone=zone, start_minute=0, end_minute=1440)
    self.assertEqual(short['end_at'] - short['start_at'], 23*3600)
    self.api(self.admin, 'POST', ENTRIES, dict(EVENT, day_date='2026-03-08', timezone=zone,
                                             start_minute=125, end_minute=180), 422)
    fold = self.create(self.admin, day_date='2026-11-01', timezone=zone, start_minute=90, end_minute=150)
    self.assertEqual(fold['end_at'] - fold['start_at'], 7200)
    for day in ('2026-03-08', '2026-03-09'):
      self.assertEqual(self.api(self.admin, 'GET', 'calendar?from='+day)['entries'], [self.summary(short)])
    self.assertEqual(self.api(self.admin, 'GET', 'calendar?from=2026-03-09&tz='+zone)['entries'], [])
    self.assertEqual(self.api(self.admin, 'GET', 'calendar?from=2026-02-01')['next_event'], self.summary(fold))
    self.assertEqual(self.api(self.admin, 'GET', 'calendar?next=1')['next_event'],
                     dict(title=fold['title'], start_at=fold['start_at']))
    self.assertEqual(set(self.api(self.sen, 'GET', 'calendar?next=1')['next_event']), BUSY_KEYS)
    self.patch(self.admin, fold, action='complete')
    self.assertIsNone(self.api(self.admin, 'GET', 'calendar?next=1')['next_event'])

  def test_carry_is_per_viewer_zone_and_never_writes(self):
    old = self.create(self.sen, ERRAND, day_date='2026-03-02')
    today = self.create(self.consul, ERRAND)
    self.create(self.admin, ERRAND, day_date='2026-03-01', title='Quiet')
    earlier = 'calendar?from=2026-03-02&to=2026-03-04'
    self.assertEqual(self.api(self.sen, 'GET', earlier)['entries'], [self.summary(old)])
    no_carry = self.api(self.sen, 'GET', 'calendar?from='+DAY+'&tz=Pacific/Honolulu')
    self.assertEqual(no_carry['today'], '2026-03-08')
    self.assertEqual(no_carry['errands_today'], [])
    self.assertEqual(no_carry['entries'], [self.summary(today)])
    before = self.app.events.latest_id()
    for _ in range(2):
      r = self.api(self.sen, 'GET', 'calendar?from=2026-03-01&to='+DAY)
      self.assertEqual(r['errands_today'], [dict(self.summary(old), origin_day=old['day_date'], day_date=DAY), self.summary(today)])
      self.assertEqual(r['entries'], r['errands_today'])
    self.assertEqual(before, self.app.events.latest_id())
    self.assertEqual(len(self.history(self.admin, old)), 1)
    done = self.patch(self.consul, old, action='complete')['entry']
    self.assertEqual(done['day_date'], old['day_date'])
    self.assertEqual(done['done_at'], self.clock())
    self.assertEqual(self.api(self.sen, 'GET', 'calendar')['entries'], [self.summary(today)])
    revived = self.patch(self.sen, done, action='reopen')['entry']
    self.assertIsNone(revived['done_at'])
    self.assertEqual(len(self.api(self.sen, 'GET', 'calendar')['errands_today']), 2)
    cancelled = self.patch(self.consul, revived, action='cancel', reason='Handled')['entry']
    self.assertEqual(cancelled['cancelled_at'], self.clock())
    self.assertEqual(self.api(self.sen, 'GET', 'calendar')['errands_today'], [self.summary(today)])

  def test_rules_versions_and_actor_evidence(self):
    for who in (self.sen, self.consul):
      for data in (dict(EVENT, locked=1), dict(ERRAND, scope='personal'), dict(EVENT, scope='personal', locked=0)):
        self.api(who, 'POST', ENTRIES, data, 403)
    e = self.create(self.sen, title='  Planning   ')
    self.assertEqual((e['title'], e['scope'], e['locked'], e['created_by']), ('Planning', 'lyra', 0, self.sen.pid))
    for action in ('lock', 'unlock', 'confirm'):
      self.patch(self.consul, e, 403, action=action)
    for change in (dict(locked=1), dict(scope='personal')):
      self.patch(self.sen, e, 403, reason='Request', **change)
    for v in (None, False, True, 1.0, '1', 0, -1):
      self.api(self.sen, 'PATCH', f"{ENTRIES}/{e['id']}", dict(expected_version=v, action='complete'), 422)
    for change in (dict(action='move', end_minute=700), dict(action='cancel'), dict(title='New'),
                   dict(day_date='2026-03-11'), dict(notes='A')):
      for reason in ('', ' ', 'a'*241):
        self.patch(self.sen, e, 422, reason=reason, **change)
    self.assertEqual(self.patch(self.sen, e, 409, action='reopen')['error'], 'calendar_status')
    self.assertEqual(self.history(self.sen, e)[0]['actor_id'], self.sen.pid)
    self.assertEqual(len(self.history(self.sen, e)), 1)
    m = self.patch(self.consul, e, day_date='2026-03-12', reason='Conference')['entry']
    approved = self.patch(self.admin, m, action='confirm')['entry']
    self.assertIsNone(approved['last_move_by'])
    self.assertEqual(approved['day_date'], m['day_date'])
    self.restore(self.admin, approved, 409)

  def test_input_bounds_and_no_partial_changes(self):
    before = self.app.events.latest_id()
    for bad in (dict(start_minute=True), dict(end_minute=600), dict(end_minute=1441), dict(start_minute=-1),
                dict(start_minute=20.5), dict(kind='errand'), dict(kind='other'), dict(title=' '), dict(title='a'*161),
                dict(title='red\nblue'), dict(title='text\0'), dict(title='\ud800'), dict(notes='x'*16385),
                dict(day_date='2026-02-29'), dict(day_date='20261231'), dict(day_date=None), dict(locked=0.5),
                dict(scope='public'), dict(timezone='Bad/Zone'), dict(source_conversation_id=True),
                dict(source_message_id=2**64), dict(source_task_id=999999), dict(created_by=1), dict(start_at=9)):
      with self.subTest(field=next(iter(bad))):
        self.api(self.admin, 'POST', ENTRIES, dict(EVENT, **bad), 422)
    for query in ('from=2026-01-01&to=2027-01-02', 'from=2026-03-02&to=2026-03-01', 'tz=../UTC', 'from='):
      self.api(self.admin, 'GET', 'calendar?'+query, expected=422)
    self.assertEqual(self.app.events.latest_id(), before)
    self.assertEqual(self.app.db.one('SELECT COUNT(*) FROM calendar_entry_history')[0], 0)
    self.create(self.admin, title='a'*160, notes='x'*16384, start_minute=1439, end_minute=1440)

  def test_sse_is_an_empty_invalidation_and_respects_audience(self):
    before = self.app.events.latest_id()
    e = self.create(self.admin, title='Private')
    self.patch(self.admin, e, notes='Hidden')
    events = [ev for ev in self.app.events.since(before) if ev['type'] == 'calendar']
    self.assertEqual([ev['payload'] for ev in events], [{}, {}])
    self.assertNotIn('calendar', guest_stream.UPDATE_TYPES)
    for kind, role, ok in [('agent', 'consul', True), ('agent', 'senator', True), ('agent', None, False),
                           ('guest', 'senator', False), ('owner', None, True), ('widget_bot', None, False)]:
      viewer = dict(kind=kind, role=role, status='admitted', id=1)
      self.assertEqual(web.personal_layer_audience(events[0], viewer), ok)
      self.assertFalse(web.personal_layer_audience(events[0], dict(viewer, status='revoked')))
    self.assertFalse(self.app.guest_event_visible({'id': 1}, events[0]))
