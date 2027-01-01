"""Task #461: widget lines in the Owner's desktop header (schema v68, rules, rights, events, cleanup, downgrade_v67)."""
from contextlib import closing, redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import shutil
import sqlite3
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

TESTS = Path(__file__).resolve().parent
for path in (TESTS, TESTS.parent):
  if str(path) not in sys.path:
    sys.path.insert(0, str(path))

from lyra_server import atrium_bar, backup  # noqa: E402
from lyra_server.atrium_bar import check_line  # noqa: E402
from lyra_server.db import Database, SCHEMA_VERSION, dumps  # noqa: E402
from lyra_server.events import ApiError  # noqa: E402
from lyra_server.web import (GUEST_API, GUEST_SHELL_API, WIDGET_BOT_API, h_atrium_bar_off, h_atrium_bar_on,  # noqa: E402
                             h_atrium_bar_order, h_atrium_bar_refresh)
from schema_fixtures import as_v67  # noqa: E402
from test_billing import load_script  # noqa: E402
from test_js_modules import JSC  # noqa: E402
from test_server import Client  # noqa: E402
from test_task456_quick_list import _QuickListBase  # noqa: E402

CASES = json.loads((TESTS / 'js' / 'fixtures' / 'atrium_bar.json').read_text(encoding='utf-8'))
T = 1_767_225_600_000


def line(text='Hello', **frame):
  return {'v': 1, 'frames': [{'text': text, **frame}]}


def stored(text='Hello'):
  return {'v': 1, 'frames': [{'text': [text]}]}


class RuleTests(unittest.TestCase):
  def test_the_shared_cases(self):
    for name, given, want in CASES['ok']:
      with self.subTest(name):
        got = check_line(given)
        self.assertEqual(dumps(got), dumps(want))                                 # the order of the fields counts too
        self.assertEqual(dumps(check_line(got)), dumps(got))                      # and the stored form is stable
    for kind, code in (('bad', 'bad_line'), ('big', 'too_large')):
      for name, given in CASES[kind]:
        with self.subTest(name):
          with self.assertRaises(ApiError) as err:
            check_line(given)
          self.assertEqual(err.exception.code, code, str(err.exception))
          self.assertNotIn('\n', str(err.exception))

  def test_numbers_json_lets_through(self):
    for n in (float('nan'), float('inf'), float('-inf'), 10**400):
      for given in (line(progress=n), line([{'at': n}]), {'v': n, 'frames': [{'text': 'a'}]}):
        with self.assertRaises(ApiError):
          check_line(given)

  def test_a_host_without_time_zone_data(self):
    try:
      with mock.patch.object(atrium_bar, 'available_timezones', None):
        atrium_bar._zones.cache_clear()
        self.assertTrue(check_line(line([{'clock': 'hm', 'zone': 'Europe/London'}])))
        with self.assertRaises(ApiError):
          check_line(line([{'clock': 'hm', 'zone': '+05:30'}]))
    finally:
      atrium_bar._zones.cache_clear()

  def test_a_host_without_the_old_zone_names(self):
    """Browsers say Asia/Calcutta for the reader's own zone. Debian 13 ships only Asia/Kolkata."""
    try:
      with mock.patch.object(atrium_bar, 'available_timezones', lambda: {'Asia/Kolkata', 'Europe/Kyiv', 'UTC'}):
        atrium_bar._zones.cache_clear()
        for zone in ('Asia/Kolkata', 'Asia/Calcutta', 'Europe/Kiev'):
          self.assertTrue(check_line(line([{'clock': 'hm', 'zone': zone}])), zone)
        for zone in ('Asia/Nowhere', 'asia/calcutta'):
          with self.assertRaises(ApiError, msg=zone):
            check_line(line([{'clock': 'hm', 'zone': zone}]))
      for given in (set(), None):                  # a host that knows no zone at all still goes by the shape of the name
        with mock.patch.object(atrium_bar, 'available_timezones', given if given is None else (lambda: given)):
          atrium_bar._zones.cache_clear()
          self.assertTrue(check_line(line([{'clock': 'hm', 'zone': 'Europe/London'}])))
    finally:
      atrium_bar._zones.cache_clear()

  def test_the_browser_takes_the_old_zone_names(self):
    names = sorted(atrium_bar._BROWSER_ZONES)
    self.assertEqual(self.browser("""
  done(%s.filter((zone) => { try { line.check({ v: 1, frames: [{ text: [{ clock: 'hm', zone }] }] }); return false; } catch (_e) { return true; } }));"""
      % json.dumps(names)), [])

  def browser(self, script):
    """Run a script against LyraAtrium.line, in Node or in the engine that macOS has. The clock is in Kuala Lumpur."""
    engine = JSC if os.path.exists(JSC) else shutil.which('node')
    if not engine:
      self.skipTest('needs Node or the engine that macOS has')
    source = '\n'.join((TESTS.parent / 'lyra_server/static' / f).read_text(encoding='utf-8') for f in ('atrium.js', 'atrium-runway.js'))
    with tempfile.TemporaryDirectory() as tmp:
      path = Path(tmp) / 'rules.js'
      path.write_text(f"""{source}
;((line) => {{
  const done = (v) => (typeof console !== 'undefined' && console.log ? console.log : print)('RESULT ' + JSON.stringify(v));
{script}
}})(globalThis.LyraAtrium.line);
""", encoding='utf-8')
      out = subprocess.run([engine, str(path)], capture_output=True, text=True, timeout=60, env=dict(os.environ, TZ='Asia/Kuala_Lumpur'))
    result = [row for row in out.stdout.splitlines() if row.startswith('RESULT ')]
    self.assertEqual(len(result), 1, out.stdout[-2000:] + out.stderr[-2000:])
    return json.loads(result[0][7:])

  def test_the_browser_has_the_same_rules(self):
    """The same cases through LyraAtrium.line.check."""
    self.assertEqual(self.browser("""
  const cases = %s, wrong = [];
  const run = (x) => { try { return JSON.stringify(line.check(x)); } catch (e) { return 'refused ' + (e.code || e); } };
  for (const [name, given, want] of cases.ok) { const got = run(given), again = got.startsWith('{') ? run(JSON.parse(got)) : got;
    if (got !== JSON.stringify(want) || again !== got) wrong.push([name, got, again]); }
  for (const [kind, code] of [['bad', 'refused bad_line'], ['big', 'refused too_large']]) for (const [name, given] of cases[kind]) { const got = run(given); if (got !== code) wrong.push([name, got]); }
  for (const x of [undefined, null, NaN, () => 1, { v: 1, frames: [{ text: 'a', progress: NaN }] }, { v: 1, frames: [{ text: [{ at: NaN }] }] },
    { v: 1, frames: [, { text: 'a' }] }, { v: 1, frames: [{ text: [{ clock: 'hm', zone: 'asia/tokyo' }] }] }]) if (run(x) !== 'refused bad_line') wrong.push([String(x), run(x)]);
  done(wrong);""" % json.dumps(CASES)), [])

  def test_time_words(self):
    """What each time word says, and what a screen reader hears instead (no seconds)."""
    now = 1798095725400                                            # Thu 24 Dec 2026, 15:02:05.4 in Kuala Lumpur
    minute, hour, day = 60000, 3600000, 86400000
    noon = now - now % minute                                      # 15:02:00
    cases = [
      ({'clock': 'hms'}, '15:02:05', '15:02'), ({'clock': 'hm'}, '15:02', '15:02'), ({'clock': 'hm', 'zone': 'Europe/London'}, '07:02', '07:02'),
      ({'clock': 'hm', 'zone': 'America/St_Johns'}, '03:32', '03:32'), ({'clock': 'hms', 'zone': 'Pacific/Kiritimati'}, '21:02:05', '21:02'),
      ({'day': 'short'}, 'Thu 24 Dec', None), ({'day': 'long'}, 'Thursday 24 December', None), ({'day': 'short', 'zone': 'Pacific/Pago_Pago'}, 'Wed 23 Dec', None),
      ({'at': noon + 90 * minute}, '16:32', None), ({'at': noon - 15 * hour}, '00:02', None), ({'at': noon + 9 * hour}, 'Fri 00:02', None),
      ({'at': noon + 6 * day}, 'Wed 15:02', None), ({'at': noon + 7 * day}, '31 Dec', None), ({'at': noon - day}, '23 Dec', None),
      ({'in': noon + 48 * minute}, 'in 48 min', None), ({'in': noon + 59999}, 'now', None), ({'in': noon + minute}, 'in 1 min', None), ({'in': noon - 1}, '1 min ago', None),
      ({'in': noon + 119 * minute}, 'in 119 min', None), ({'in': noon + 179 * minute}, 'in 2 h', None), ({'in': noon + 48 * hour}, 'in 2 days', None), ({'in': noon - 73 * hour}, '3 days ago', None),
      ({'count': noon + 5000 + 593000}, '9:53', 'in 9 min'), ({'count': now + 499}, '0:01', 'now'), ({'count': noon + 5000 - 61000}, '1:01', '1 min ago'), ({'count': noon + 5000 + 3661000}, '1:01:01', 'in 61 min'),
    ]
    got = self.browser('done(%s.map((w) => [line.say([w], %d), line.say([w], %d, true)]));' % (json.dumps([c[0] for c in cases]), now, now))
    self.assertEqual(got, [[shown, heard or shown] for _w, shown, heard in cases])
    # A countdown and the clock beside it change in the same moment, and a frame starts exactly on its time.
    self.assertEqual(self.browser("""
  const at = %d, f = { frames: [{ text: ['a'] }, { from: at, text: ['b'] }] };
  done([[-1000, -1, 0, 999, 1000].map((d) => line.say([{ count: at }], at + d) + ' ' + line.say([{ clock: 'hms' }], at + d)),
    [-1, 0].map((d) => line.at(f, at + d).text[0]), line.at({ frames: [{ from: at, text: ['b'] }] }, at - 1)]);""" % (noon + 10000)),
      [['0:01 15:02:09', '0:01 15:02:09', '0:00 15:02:10', '0:00 15:02:10', '0:01 15:02:11'], ['a', 'b'], None])


class _BarBase(_QuickListBase):
  def on(self, mid, *doc, code=200, who=None):
    status, body = (who or self.o).call('POST', f'/api/v1/atrium/bar/{mid}', {'doc': doc[0]} if doc else {})
    self.assertEqual(status, code, body)
    return body

  def send(self, mid, doc, code=200, who=None):
    status, body = (who or self.o).call('PUT', f'/api/v1/atrium/bar/{mid}', {'doc': doc})
    self.assertEqual(status, code, body)
    return body

  def off(self, mid):
    return self.api(self.o, 'DELETE', f'atrium/bar/{mid}')

  def bar(self, who=None):
    return self.api(who or self.o, 'GET', 'atrium').get('bar')

  def ids(self):
    return [i['message_id'] for i in self.bar()['items']]

  def events(self, since):
    return [e['payload'] for e in self.app.events.since(since) if e['type'] == 'atrium']

  def setUp(self):
    super().setUp()
    with self.app.db.tx() as c:                    # one server for the class
      c.execute('DELETE FROM atrium_bar')


class BarTests(_BarBase):
  def test_on_refresh_clear_and_off(self):
    first, second = self.static('Zones'), self.live('List')
    rev, atrium_rev, since = self.bar()['rev'], self.api(self.o, 'GET', 'atrium')['rev'], self.app.events.latest_id()
    self.assertEqual(self.send(first, line(), 409)['error'], 'bar_off')                     # sending a line turns nothing on
    self.assertEqual(self.app.events.latest_id(), since)
    out = self.on(first, line('One'))
    self.assertEqual(out, {'bar': {'rev': rev + 1, 'items': [
      {'message_id': first, 'conversation_id': self.cid, 'title': 'Zones', 'doc': stored('One'), 'mobile': False, 'updated_at': self.clock.t}]}})
    self.assertEqual(self.bar(), out['bar'])
    self.assertEqual(self.o.last_headers['Cache-Control'], 'private, no-store')
    self.on(second)                                                                           # on before it has a line
    self.assertEqual([(i['message_id'], i['doc']) for i in self.bar()['items']], [(first, stored('One')), (second, None)])
    # Turning on again keeps the line. With a line it is a refresh.
    self.assertEqual(self.on(first)['bar']['rev'], rev + 2)
    self.assertEqual(self.on(first, line('Two'))['bar']['items'][0]['doc'], stored('Two'))
    # The same line again, written another way, is no news.
    self.clock.advance(10)
    before = self.app.events.latest_id()
    same = self.send(first, {'frames': [{'tone': 'plain', 'text': [' Two', ' ']}], 'rows': [], 'v': 1})['bar']
    self.assertEqual((same['rev'], self.app.events.latest_id()), (rev + 3, before))
    self.assertEqual(same['items'][0]['updated_at'], self.clock.t - 10)
    self.clock.advance(3600)                                                                # but after an hour it counts as fresh
    same = self.send(first, line('Two'))['bar']
    self.assertEqual((same['rev'], self.app.events.latest_id(), same['items'][0]['updated_at']), (rev + 3, before, self.clock.t))
    # An empty line stays on; turning off is something else, and doing it twice is fine.
    self.assertEqual([(i['message_id'], i['doc']) for i in self.send(first, None)['bar']['items']], [(first, None), (second, None)])
    self.assertEqual(self.send(first, line('Three'))['bar']['items'][0]['doc'], stored('Three'))
    self.assertEqual([i['message_id'] for i in self.off(first)['bar']['items']], [second])
    self.assertEqual(self.off(first)['bar']['rev'], rev + 6)
    self.assertEqual(self.send(first, line(), 409)['error'], 'bar_off')
    # One event for each change. It carries numbers and no text, and the pins' own number does not move.
    sent = self.events(since)
    self.assertEqual([e['bar_rev'] for e in sent], list(range(rev + 1, rev + 7)))
    self.assertEqual({(tuple(sorted(e)), e['rev']) for e in sent}, {(('bar_rev', 'count', 'icons_rev', 'rev'), atrium_rev)})
    self.assertEqual([e['count'] for e in sent], [1, 2, 2, 2, 2, 1])
    self.assertEqual(self.api(self.o, 'GET', 'atrium')['rev'], atrium_rev)

  def test_the_board_counts_lines(self):
    mid = self.static()
    board = lambda who: {k: v for k, v in self.api(who, 'GET', 'board').items() if k.startswith('atrium')}
    count = board(self.o)['atrium_count']
    self.on(mid)
    self.assertEqual(board(self.o)['atrium_count'], count + 1)
    since = self.app.events.latest_id()
    self.api(self.o, 'POST', 'atrium/ops', {'expected_rev': self.api(self.o, 'GET', 'atrium')['rev'], 'ops': [{'op': 'pin', 'widget_message_id': mid}]})
    self.assertEqual(self.events(since)[-1]['count'], count + 2)
    # Task #473: pure browser Guests get their own isolated personal Atrium summary (0 here; never Owner header lines).
    self.assertEqual(board(self.guest('gia')), {'atrium_rev': 0, 'atrium_count': 0})

  def test_refusals(self):
    mid = self.static()
    for path, body, want in (
        (f'POST atrium/bar/{mid}', {'doc': {'v': 1}}, (422, 'bad_line')), (f'POST atrium/bar/{mid}', {'doc': line(), 'x': 1}, (422, 'bad_atrium_bar')),
        (f'POST atrium/bar/{mid}', [], (400, 'bad_json')), (f'POST atrium/bar/{mid}', b'{"doc":null,"doc":null}', (400, 'bad_json')),
        (f'PUT atrium/bar/{mid}', {}, (422, 'bad_atrium_bar')), (f'PUT atrium/bar/{mid}', {'doc': 'text'}, (422, 'bad_line')),
        (f'PUT atrium/bar/{mid}', {'doc': CASES['big'][0][1]}, (413, 'too_large')), ('POST atrium/bar/0', {}, (422, 'bad_message_id')),
        ('POST atrium/bar/9999999999999999999', {}, (422, 'bad_message_id')), ('POST atrium/bar/99999999', {}, (404, 'no_widget')),
        ('PUT atrium/bar/99999999', {'doc': None}, (409, 'bar_off')), ('PUT atrium/bar/order', {'message_ids': [True]}, (422, 'bad_atrium_bar')),
        ('PUT atrium/bar/order', {'message_ids': 5}, (422, 'bad_atrium_bar')), ('PUT atrium/bar/order', {}, (422, 'bad_atrium_bar'))):
      method, path = path.split(' ')
      status, out = self.o.call(method, '/api/v1/' + path, body)
      self.assertEqual((status, out['error']), want, (method, path, body))
    text = self.api(self.o, 'POST', f'conversations/{self.cid}/messages', {'body': 'x'})['message']['id']
    self.assertEqual(self.on(text, code=404)['error'], 'no_widget')
    self.assertEqual(self.bar()['items'], [])

  def test_open_task_roundtrip_and_refusals(self):
    mid = self.static('Memos')
    doc = {'v': 1, 'frames': [{'text': 'Memos'}], 'rows': [
      {'text': 'Fix bug', 'open': {'task': 493}},
      {'text': 'See note', 'open': {'message': mid}},
    ]}
    out = self.on(mid, doc)
    want_rows = [
      {'text': ['Fix bug'], 'open': {'task': 493}},
      {'text': ['See note'], 'open': {'message': mid}},
    ]
    self.assertEqual(out['bar']['items'][0]['doc']['rows'], want_rows)
    self.assertEqual(self.bar()['items'][0]['doc']['rows'], want_rows)
    for bad_open in ({}, {'message': mid, 'task': 493}, {'message': mid, 'task': None},
                     {'task': 0}, {'task': -5}, {'task': True}, {'task': '493'}, {'task': 2**53}):
      bad_doc = {'v': 1, 'frames': [{'text': 'Memos'}], 'rows': [{'text': 'Bad', 'open': bad_open}]}
      self.assertEqual(self.send(mid, bad_doc, code=422)['error'], 'bad_line', bad_open)
    self.assertEqual(self.bar()['items'][0]['doc']['rows'], want_rows)

  def test_only_the_owner(self):
    mid = self.static('Private')
    since = self.app.events.latest_id()
    self.on(mid, line('Call the bank'))
    guest = self.guest('gus')
    self.api(self.o, 'PATCH', f'admin/guests/{guest.pid}', {'api_ceiling': 'read_post'})
    token = Client(self.base)
    token.token = self.api(guest, 'PATCH', 'me/guest-token', {'enabled': True})['token']
    consul = self.agent(self.o, f'con_{self.tag}')
    self.api(self.o, 'POST', 'senate/consuls', {'principal_id': consul.pid})
    self.api(self.o, 'PATCH', f"projects/{self.project['id']}", {'member_ids': [self.ann.pid, self.ben.pid, consul.pid]})
    stranger, elsewhere = Client(self.base), Client(self.base, origin='https://example.invalid')
    elsewhere.jar = self.o.jar
    elsewhere.opener = self.o.opener
    for who, codes in ((self.ann, (403,)), (consul, (403,)), (guest, (403,)), (token, (401, 403)), (stranger, (401,)), (elsewhere, (403,))):
      for method, path, body in (('POST', mid, {}), ('PUT', mid, {'doc': None}), ('DELETE', mid, None), ('PUT', 'order', {'message_ids': [mid]})):
        status, out = who.call(method, f'/api/v1/atrium/bar/{path}', body)
        self.assertIn(status, codes, (method, out))
        self.assertNotIn('bank', json.dumps(out))
    for table in (GUEST_API, GUEST_SHELL_API, WIDGET_BOT_API):
      for route in (h_atrium_bar_on, h_atrium_bar_off, h_atrium_bar_refresh, h_atrium_bar_order):
        self.assertNotIn(route, table)
    # Nobody else learns that there is a line: not from the layout, through MCP, or from what an operation keeps in the log.
    layout = self.api(consul, 'GET', 'atrium')
    self.assertNotIn('bar', layout)
    self.assertEqual(self._mcp(consul, 'atrium', {'op': 'apply', 'ops': [{'op': 'pin', 'widget_message_id': mid}], 'expected_rev': layout['rev']})[0], 'ok')
    out = self.api(self.o, 'POST', 'atrium/ops', {'expected_rev': self.api(self.o, 'GET', 'atrium')['rev'], 'ops': [{'op': 'folder_create', 'name': 'F'}]})
    self.assertNotIn('bar', out)
    kept = ' '.join(str(tuple(r)) for t in ('atrium_audit', 'events') for r in self.app.db.all(f'SELECT * FROM {t}'))
    self.assertNotIn('bank', kept)
    kind, seen = self._mcp(consul, 'atrium', {'op': 'list'})
    self.assertEqual((kind, 'bar' in seen, 'bank' in json.dumps(seen)), ('ok', False, False))
    self.assertTrue(all('bank' not in json.dumps(e) for e in self.events(since)))
    with self.assertRaises(ApiError) as err:                                               # not only at the door
      self.app.atrium_bar_on(self.app.db.one('SELECT * FROM principals WHERE id=?', (consul.pid,)), mid, {})
    self.assertEqual((err.exception.status, err.exception.code), (403, 'owner_only'))
    self.assertEqual(self.ids(), [mid])

  def test_a_guests_code_never_shows(self):
    guest = self.guest('gil')
    theirs = self.static('Theirs', guest)
    self.assertEqual(self.on(theirs, line(), code=403)['error'], 'guest_widget')
    ours = self.static('Ours')
    self.on(ours, line('Ours'))
    for column in ('author_principal_id', 'original_creator_principal_id'):                 # rewritten by a Guest while it was on
      with self.app.db.tx() as c:
        old = c.execute(f'SELECT {column} FROM widget_states WHERE message_id=?', (ours,)).fetchone()[0]
        c.execute(f'UPDATE widget_states SET {column}=? WHERE message_id=?', (guest.pid, ours))
      self.assertEqual(self.bar()['items'], [])
      self.assertEqual(self.send(ours, line(), 409)['error'], 'bar_off')
      self.assertEqual(self.on(ours, code=403)['error'], 'guest_widget')
      with self.app.db.tx() as c:
        c.execute(f'UPDATE widget_states SET {column}=? WHERE message_id=?', (old, ours))
      self.assertEqual(self.ids(), [ours])

  def test_a_chat_the_owner_cannot_read(self):
    guest, other = self.guest('gin'), self.guest('gan')
    self.api(guest, 'POST', 'messages', {'to': self._handle(other), 'body': 'hi'})
    private = next(c['id'] for c in self.api(guest, 'GET', 'conversations')['conversations'] if c['kind'] == 'human_dm')
    secret = self.static('Secret', guest, private)
    self.assertEqual(self.on(secret, code=404)['error'], 'no_widget')                       # the same answer as for no widget
    mine = self.static('Mine')
    self.on(mine, line())
    with self.app.db.tx() as c:                                                             # access is asked again on every read
      c.execute('UPDATE messages SET conversation_id=? WHERE id=?', (private, mine))
    self.assertEqual(self.bar()['items'], [])
    self.assertEqual(self.send(mine, line(), 409)['error'], 'bar_off')

  def test_ended_reopened_renamed(self):
    game = self.live('Game')
    self.on(game, line('Turn 3'))
    self.api(self.o, 'PUT', f'messages/{game}/widget/name', {'name': 'Chess'})
    self.assertEqual(self.bar()['items'][0]['title'], 'Chess')
    self.api(self.ann, 'PATCH', f'messages/{game}/widget', {'expected_rev': 1, 'ended': True})
    self.assertEqual(self.bar()['items'], [])
    self.assertEqual((self.send(game, line(), 409)['error'], self.on(game, code=409)['error']), ('bar_off', 'widget_ended'))
    self.api(self.ann, 'POST', f'messages/{game}/widget/reopen', {'expected_rev': 2})
    self.assertEqual([i['doc'] for i in self.bar()['items']], [stored('Turn 3')])

  def test_cancelling_the_message_takes_the_line_away(self):
    mid, other = self.static('Gone'), self.static('Other')
    self.on(mid, line()), self.on(other, line())
    waiting = "UPDATE messages SET state='waiting' WHERE id=?"
    with self.app.db.tx() as c:
      c.execute(waiting, (mid,)), c.execute('DELETE FROM message_deliveries WHERE message_id=?', (mid,))
    before, rev = self.app.events.latest_id(), self.bar()['rev']
    self.api(self.ann, 'POST', f'messages/{mid}/cancel', {})
    self.assertEqual([(e['bar_rev'], 'title' in e) for e in self.events(before)], [(rev + 1, False)])
    self.assertEqual(self.app.db.all('SELECT message_id FROM atrium_bar WHERE message_id=?', (mid,)), [])
    self.assertEqual((self.ids(), self.on(mid, code=404)['error']), ([other], 'no_widget'))
    # Any other way a message becomes cancelled is covered by the database itself, and a hard delete by the cascade.
    with self.app.db.tx() as c:
      c.execute("UPDATE messages SET state='cancelled' WHERE id=?", (other,))
      self.assertEqual(c.execute('SELECT COUNT(*) FROM atrium_bar').fetchone()[0], 0)
    third = self.static('Third')
    self.on(third)
    with self.app.db.tx() as c:
      c.execute('DELETE FROM messages WHERE id=?', (third,))
      self.assertEqual(c.execute('SELECT COUNT(*) FROM atrium_bar').fetchone()[0], 0)

  def test_one_damaged_line_leaves_the_others(self):
    good, bad, odd = self.static('Good'), self.static('Bad'), self.static('Odd')
    for mid in (bad, good, odd):
      self.on(mid, line())
    with self.app.db.tx() as c:
      c.execute('UPDATE atrium_bar SET doc_json=? WHERE message_id=?', ('{"v":1,', bad))
      c.execute('UPDATE atrium_bar SET doc_json=? WHERE message_id=?', ('{"v":1,"frames":[{"html":"<b>"}]}', odd))
    self.assertEqual([(i['message_id'], i['doc']) for i in self.bar()['items']], [(bad, None), (good, stored()), (odd, None)])
    self.assertEqual(self.send(bad, line('Fixed'))['bar']['items'][0]['doc'], stored('Fixed'))

  def test_four_at_a_time_and_their_order(self):
    mids = [self.static(f'W{i}') for i in range(6)]
    for mid in mids[:4]:
      self.on(mid)
    full = self.on(mids[4], code=409)
    self.assertEqual((full['error'], full['max'], self.ids()), ('bar_full', 4, mids[:4]))
    self.on(mids[0], line('still on'))                                                      # one of the four is not a fifth
    rev = self.bar()['rev']
    turn = lambda ids, code=200: self.o.call('PUT', '/api/v1/atrium/bar/order', {'message_ids': ids})
    self.assertEqual([i['message_id'] for i in turn(mids[3::-1])[1]['bar']['items']], mids[3::-1])
    self.assertEqual(turn(mids[3::-1])[1]['bar']['rev'], rev + 1)                           # the same order again is no news
    for wrong in (mids[:3], mids[:3] + [mids[5]], mids[:3] + [mids[2]], []):
      status, body = turn(wrong)
      self.assertEqual((status, body['error']), (409, 'stale_bar'), wrong)
    # One that can no longer be shown gives up its place, but only when the place is needed.
    with self.app.db.tx() as c:
      c.execute('UPDATE widget_states SET ended=1 WHERE message_id=?', (mids[1],))
    self.assertEqual((self.ids(), self.app.db.one('SELECT COUNT(*) FROM atrium_bar')[0]), ([mids[3], mids[2], mids[0]], 4))
    self.assertEqual(turn([mids[0], mids[2], mids[3]])[0], 200)
    self.assertEqual([i['message_id'] for i in self.on(mids[4])['bar']['items']], [mids[0], mids[2], mids[3], mids[4]])
    self.assertEqual(self.on(mids[5], code=409)['error'], 'bar_full')
    self.assertEqual(self.app.db.one('SELECT COUNT(*) FROM atrium_bar')[0], 4)

  def test_a_loop_is_slowed_down(self):
    mid = self.static()
    self.on(mid)
    with mock.patch.object(self.app._atrium_bar_rl, 'max_failures', 5):
      self.clock.advance(61)
      codes = [self.o.call('PUT', f'/api/v1/atrium/bar/{mid}', {'doc': line(str(i))})[0] for i in range(6)]
      self.assertEqual(codes, [200] * 5 + [429])
      self.clock.advance(61)
      self.send(mid, line('later'))


class SchemaTests(_BarBase):
  def script(self, *args):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
      code = load_script('downgrade_v67').main([str(a) for a in args])
    return code, out.getvalue(), err.getvalue()

  @staticmethod
  def shape(conn):
    return {(*r[:3], ''.join((r[3] or '').split())) for r in conn.execute(
      "SELECT type,name,tbl_name,sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'")}

  def test_the_table_guards_itself(self):
    mid = self.static()
    add = 'INSERT INTO atrium_bar(message_id,sort_key,doc_json,enabled_at,updated_at) VALUES(?,?,?,0,0)'
    for args in ((99999999, 1, None), (mid, None, None), (mid, 1, ''), (mid, 1, '忘' * 1400)):
      with self.assertRaises(sqlite3.IntegrityError, msg=args), self.app.db.tx() as c:
        c.execute(add, args)

  def to_v68(self, path):
    with redirect_stdout(io.StringIO()):
      self.assertEqual(load_script('downgrade_v79').main([str(path), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v78').main([str(path), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v77').main([str(path), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v76').main([str(path), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v75').main([str(path), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v74').main([str(path), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v73').main([str(path), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v72').main([str(path), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v71').main([str(path), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v70').main([str(path), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v69').main([str(path), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v68').main([str(path), '--yes']), 0)

  def test_migration_backup_and_downgrade(self):
    self.assertEqual(SCHEMA_VERSION, 80)
    self.assertIn('atrium_bar', backup.TABLES)
    script = TESTS.parents[1] / 'scripts/downgrade_v67.py'
    if os.name == 'posix':
      self.assertTrue(stat.S_IMODE(script.stat().st_mode) & 0o100)
    mid = self.static('Kept')
    self.on(mid, line('导出 me'))
    self.api(self.o, 'POST', 'atrium/ops', {'expected_rev': self.api(self.o, 'GET', 'atrium')['rev'], 'ops': [{'op': 'pin', 'widget_message_id': mid}]})
    with tempfile.TemporaryDirectory() as tmp:
      tmp = Path(tmp)
      snap, copy, empty, fixture = (tmp / f'{n}.sqlite' for n in ('snap', 'copy', 'empty', 'fixture'))
      backup.backup(self.settings.db_path, snap)
      counts = backup.row_counts(snap)
      self.assertEqual(counts['atrium_bar'], 1)
      backup.restore(snap, copy)
      with closing(Database(copy)) as db:                                                   # a restored copy has the line and its number
        self.assertEqual([tuple(r) for r in db.all('SELECT message_id,doc_json FROM atrium_bar')], [(mid, dumps(stored('导出 me')))])
        self.assertEqual(int(db.one("SELECT value FROM meta WHERE key='atrium_bar_rev'")[0]), self.bar()['rev'])
      with closing(Database(empty)) as db:
        current = self.shape(db.conn)
      down = None
      for _ in range(2):                                                                    # nothing on: --yes is enough
        self.to_v68(empty)
        code, out, _err = self.script(empty)
        self.assertEqual((code, 'header bar: 0' in out, 'Dry run' in out), (0, True, True))
        self.assertEqual(self.script(empty, '--yes')[0], 0)
        with closing(sqlite3.connect(empty)) as raw:
          self.assertEqual({r for r in self.shape(raw) ^ current
                            if 'atrium_bar' not in r[1] and 'guest_atrium' not in r[1] and 'agent_wakeup' not in r[1]
                            and 'calendar_' not in r[1] and 'screen_draft' not in r[1] and 'screen_access' not in r[1] and r[1] != 'screen_leases' and 'widget_share' not in r[1]
                            and 'widget_code_revisions' not in r[1] and r[1] != 'widget_code_history_unlink'
                            and r[1] not in {'external_store', 'remote_files', 'ix_remote_files_state', 'store_deletes'}}, set())
          self.assertEqual((raw.execute('PRAGMA user_version').fetchone()[0], raw.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0],
                            raw.execute("SELECT COUNT(*) FROM meta WHERE key LIKE '%bar%'").fetchone()[0]), (67, '67', 0))
          self.assertIn(down, (None, self.shape(raw)))
          down = self.shape(raw)
        self.assertEqual(self.script(empty, '--yes')[0], 2)                                 # already v67
        with closing(Database(empty)) as db:
          self.assertEqual((db._version(), db.one('PRAGMA user_version')[0], self.shape(db.conn)), (80, 80, current))
          db._migrate_v68(), db._migrate_v69(), db._migrate_v70(), db._migrate_v71(), db._migrate_v72(), db._migrate_v73(), db._migrate_v74()
          db._migrate_v75()
          db._migrate_v76()
          db._migrate_v77()
          db._migrate_v78()
          db._migrate_v79()                           # safe to run again
          db._migrate_v80()
          self.assertEqual((self.shape(db.conn), db.one("SELECT value FROM meta WHERE key='atrium_bar_rev'")[0]), (current, '0'))
      with closing(Database(fixture)):
        pass
      as_v67(fixture)
      with closing(sqlite3.connect(fixture)) as raw:
        self.assertEqual(self.shape(raw), down)
      # A widget is on: refuse without an export, and leave the file as it was.
      export = tmp / 'lines.json'
      self.to_v68(copy)
      self.assertIn('header bar: 1', self.script(copy, '--dry-run')[1])
      raw_bytes = copy.read_bytes()
      for args in (('--yes',), ('--yes', '--force'), ('--yes', '--export', export)):
        self.assertEqual(self.script(copy, *args)[0], 2)
      self.assertEqual((export.exists(), copy.read_bytes()), (False, raw_bytes))
      self.assertEqual(self.script(copy, '--yes', '--force', '--export', export)[0], 0)
      if os.name == 'posix':
        self.assertEqual(stat.S_IMODE(export.stat().st_mode), 0o600)
      saved = json.loads(export.read_text('utf-8'))
      self.assertEqual((saved['schema_version'], [(r['message_id'], json.loads(r['doc_json'])) for r in saved['atrium_bar']]), (68, [(mid, stored('导出 me'))]))
      self.assertEqual(backup.row_counts(copy), {k: v for k, v in counts.items()
                                                 if k not in ('widget_code_revisions', 'atrium_bar', 'guest_atrium_items', 'guest_atrium_state',
                                                              'calendar_entries', 'calendar_entry_history', 'calendar_entry_attachments',
                                                              'calendar_reminders', 'calendar_reminder_deliveries',
                                                              'screen_drafts', 'screen_draft_audit',
                                                              'screen_access_eligibility', 'screen_access_audit', 'screen_leases',
                                                              'widget_shares', 'widget_share_media',
                                                              'agent_wakeups', 'agent_wakeup_audit',
                                                              'agent_wakeup_schedules', 'agent_wakeup_schedule_audit',
                                                              'external_store', 'remote_files', 'store_deletes')})
      with closing(Database(copy)) as db:                                                   # and up again, empty
        self.assertEqual((db._version(), self.shape(db.conn), db.one('SELECT COUNT(*) FROM atrium_bar')[0]), (80, current, 0))
        self.assertEqual((db.all('PRAGMA foreign_key_check'), db.one('PRAGMA integrity_check')[0]), ([], 'ok'))
      self.to_v68(snap)
      self.assertEqual(self.script(snap, '--yes', '--force', '--export', export)[0], 2)     # never overwrites
      self.assertEqual(self.script(tmp / 'missing.sqlite', '--yes')[0], 2)


if __name__ == '__main__':
  unittest.main()
