"""Task #510: Generic widget-records moderator metadata action (action='meta') and bridge forwarding."""

import json
import os
from pathlib import Path
import re
import subprocess
import sys
import unittest

TESTS = Path(__file__).resolve().parent
STATIC = TESTS.parent / 'lyra_server' / 'static'
for path in (TESTS, TESTS.parent):
  if str(path) not in sys.path:
    sys.path.insert(0, str(path))

from lyra_server import widget_records  # noqa: E402
from lyra_server.events import ApiError  # noqa: E402
import test_task437_bridge_e2e as t437_e2e  # noqa: E402
import test_task437_widget_records as t437  # noqa: E402


class ModeratorMetaServerTests(t437._RecordsBase):
  TOKEN = 'ghp_' + 'a1B2c3D4e5F6' * 3

  def _widget_record_events(self, mid=None):
    target = mid or self.mid
    return [e for e in self.app.events.since(0, limit=100000)
            if e['type'] == 'widget' and e['payload'].get('message_id') == target and 'records_rev' in e['payload']]

  def test_moderator_sets_updates_and_clears_meta_without_touching_content(self):
    sha = self.app.db.one('SELECT bundle_sha256 FROM widget_states WHERE message_id=?', (self.mid,))[0]
    created_at = self.clock()
    rec = self.new(self.ben, 'Original Title', body='Original body text', topic='General', meta={'tag': 'draft', 'n': 1})
    rid = rec['id']
    owner_rec = self.new(self.o, 'Owner Post', body='Kept body', topic='Notes', meta={'tag': 'init'})
    self.assertEqual(owner_rec['code_rev_written'], sha)
    rev0 = self.rec(self.o)['records_rev']
    ev0 = len(self._widget_record_events())

    # Owner sets new metadata with a reason; author text/identity/timestamps stay intact.
    self.clock.advance(25)
    t1 = self.clock()
    res1 = self.rec(self.o, 'POST', f'/{rid}/moderate',
                    {'action': 'meta', 'meta': {'tag': 'reviewed', 'labels': ['triage', 'ready']}, 'reason': 'triage'})
    out1 = res1['record']
    self.assertEqual(res1['records_rev'], rev0 + 1)
    self.assertEqual(out1['meta'], {'tag': 'reviewed', 'labels': ['triage', 'ready']})
    self.assertEqual((out1['title'], out1['body'], out1['author_id'], out1['created_at'], out1['topic'], out1['code_rev_written']),
                     ('Original Title', 'Original body text', self.ben.pid, created_at, 'General', None))
    self.assertEqual(out1['updated_at'], t1)

    # list, get, search, and export all expose the updated meta.
    self.assertEqual([r['meta'] for r in self.rec(self.ben)['records'] if r['id'] == rid], [out1['meta']])
    self.assertEqual(self.tree(self.ben, rid)['record']['meta'], out1['meta'])
    self.assertEqual(self.rec(self.ben, path='/search?q=Original')['records'][0]['meta'], out1['meta'])
    exported = self.rec(self.o, path='/export')
    self.assertEqual([r['meta'] for r in exported['records'] if r['id'] == rid], [out1['meta']])
    self.assertEqual(len(exported['log']), 1)
    entry = exported['log'][0]
    self.assertEqual((entry['record_id'], entry['action'], entry['actor_id'], entry['reason'], entry['detail']),
                     (rid, 'edit', self.o.pid, 'triage', {'op': 'meta', 'meta': {'tag': 'draft', 'n': 1}}))

    # Widget SSE carries record_op='meta' and remains hidden from Guests.
    evs = self._widget_record_events()
    self.assertEqual(len(evs), ev0 + 1)
    self.assertEqual(evs[-1]['payload'], dict(conversation_id=self.cid, message_id=self.mid, rev=1, ended=False,
                                              records_rev=rev0 + 1, record_op='meta', record_id=rid))
    guest_row = self.principal(self.guest())
    self.assertFalse(bool(self.app.guest_event_visible(guest_row, evs[-1])))

    # Widget controller agent updates meta and preserves code_rev_written on Owner's record too.
    self.clock.advance(10)
    t2 = self.clock()
    out2 = self.moderate(self.ann, owner_rec['id'], 'meta', meta={'tag': 'verified'})
    self.assertEqual((out2['meta'], out2['code_rev_written'], out2['updated_at'], out2['created_at']),
                     ({'tag': 'verified'}, sha, t2, created_at))

    # Code-editor collaborator can clear meta back to {}.
    self.api(self.ann, 'PUT', f'messages/{self.mid}/widget/collaborators',
             {'collaborators': [dict(principal_id=self.ben.pid, effect='allow', scope='code')]})
    self.clock.advance(10)
    t3 = self.clock()
    cleared = self.moderate(self.ben, rid, 'meta', meta={}, reason='clear tags')
    self.assertEqual((cleared['meta'], cleared['updated_at'], cleared['title'], cleared['body']),
                     ({}, t3, 'Original Title', 'Original body text'))
    log_for_rid = [x for x in self.rec(self.o, path='/export')['log'] if x['record_id'] == rid]
    self.assertEqual([x['detail'] for x in log_for_rid],
                     [{'op': 'meta', 'meta': {'tag': 'draft', 'n': 1}},
                      {'op': 'meta', 'meta': {'tag': 'reviewed', 'labels': ['triage', 'ready']}}])

    # Author deleting the record still erases detail and reason from the log.
    self.rec(self.ben, 'DELETE', f'/{rid}')
    log_after_delete = [x for x in self.rec(self.o, path='/export')['log'] if x['record_id'] == rid]
    self.assertTrue(all(x['detail'] is None and x['reason'] is None for x in log_after_delete))

  def test_meta_noop_is_idempotent_and_distinguishes_bool_from_int(self):
    rec = self.new(self.ben, 'Steady', meta={'a': 1, 'b': 'two'})
    rid = rec['id']
    t0 = rec['updated_at']
    rev0 = self.rec(self.o)['records_rev']
    ev0 = len(self._widget_record_events())

    # Identical meta with reordered keys is a pure no-op: no rev bump, no updated_at drift, no log, no SSE.
    self.clock.advance(60)
    same = self.rec(self.o, 'POST', f'/{rid}/moderate', {'action': 'meta', 'meta': {'b': 'two', 'a': 1}, 'reason': 'noop'})
    self.assertEqual((same['records_rev'], same['record']['updated_at'], same['record']['meta']),
                     (rev0, t0, {'a': 1, 'b': 'two'}))
    self.assertEqual(self.rec(self.o, path='/export')['log'], [])
    self.assertEqual(len(self._widget_record_events()), ev0)

    # Clearing already-empty meta is also a no-op.
    blank = self.new(self.ben, 'Blank')
    rev1 = self.rec(self.o)['records_rev']
    self.clock.advance(30)
    blank_res = self.rec(self.o, 'POST', f"/{blank['id']}/moderate", {'action': 'meta', 'meta': {}})
    self.assertEqual((blank_res['records_rev'], blank_res['record']['updated_at']), (rev1, blank['updated_at']))

    # Changing int 1 -> bool True is a real JSON change and must persist.
    self.clock.advance(15)
    t_bool = self.clock()
    res_bool = self.rec(self.o, 'POST', f'/{rid}/moderate', {'action': 'meta', 'meta': {'a': True, 'b': 'two'}})
    self.assertEqual(res_bool['records_rev'], rev1 + 1)
    self.assertIs(res_bool['record']['meta']['a'], True)
    self.assertEqual(res_bool['record']['updated_at'], t_bool)
    self.assertEqual(len(self.rec(self.o, path='/export')['log']), 1)

  def test_permissions_and_role_boundaries(self):
    r = self.new(self.o, 'Guarded', meta={'v': 1})['id']
    # Non-moderator member gets 403 moderator_only with or without meta.
    self.assertEqual(self.moderate(self.ben, r, 'meta', 403, meta={'v': 2})['error'], 'moderator_only')
    self.assertEqual(self.moderate(self.ben, r, 'meta', 403)['error'], 'moderator_only')

    # State-only collaborator still cannot moderate meta.
    self.api(self.ann, 'PUT', f'messages/{self.mid}/widget/collaborators',
             {'collaborators': [dict(principal_id=self.ben.pid, effect='allow', scope='state')]})
    self.assertEqual(self.moderate(self.ben, r, 'meta', 403, meta={'v': 2})['error'], 'moderator_only')

    # Outsider agent and outside Senator get 403 not_member.
    self.assertEqual(self.moderate(self.con, r, 'meta', 403, meta={'v': 2})['error'], 'not_member')
    self.api(self.o, 'POST', 'senate/senators', {'principal_id': self.con.pid})
    self.assertEqual(self.moderate(self.con, r, 'meta', 403, meta={'v': 2})['error'], 'not_member')

    # Guest is refused at the HTTP route gate (403) and by widget_record_moderate directly (403 records_forbidden).
    g = self.guest()
    self.assertEqual(self.moderate(g, r, 'meta', 403, meta={'v': 2})['error'], 'forbidden')
    with self.assertRaises(ApiError) as guest_err:
      self.app.widget_record_moderate(self.principal(g), self.mid, r, {'action': 'meta', 'meta': {'v': 2}})
    self.assertEqual((guest_err.exception.status, guest_err.exception.code), (403, 'records_forbidden'))

    # Guest-authored widget refuses records moderation with 409 guest_code_no_records.
    gmid = self.widget(self.ann)
    gr = self.new(self.o, 'Before', mid=gmid)['id']
    with self.app.db.tx() as c:
      c.execute('UPDATE widget_states SET author_principal_id=? WHERE message_id=?', (g.pid, gmid))
    self.assertEqual(self.rec(self.o, 'POST', f'/{gr}/moderate', {'action': 'meta', 'meta': {'x': 1}}, 409, mid=gmid)['error'],
                     'guest_code_no_records')

    # Ended widget still allows moderator action='meta' (matching other moderator actions).
    self.api(self.ann, 'PATCH', f'messages/{self.mid}/widget', {'expected_rev': 1, 'ended': True})
    updated = self.moderate(self.ann, r, 'meta', meta={'v': 3})
    self.assertEqual(updated['meta'], {'v': 3})

  def test_top_level_gone_and_validation_guards(self):
    top = self.new(self.ben, 'Top', meta={'k': 'v'})['id']
    rep = self.reply(self.ben, top, 'Reply body')['id']

    # Replies are refused with 409 top_level_only.
    self.assertEqual(self.moderate(self.o, rep, 'meta', 409, meta={'k': 'x'})['error'], 'top_level_only')

    # Removed records are refused until restored.
    self.moderate(self.o, top, 'remove')
    self.assertEqual(self.moderate(self.o, top, 'meta', 409, meta={'k': 'x'})['error'], 'record_gone')
    self.moderate(self.o, top, 'restore')
    self.assertEqual(self.moderate(self.o, top, 'meta', meta={'k': 'restored'})['meta'], {'k': 'restored'})

    # Author-deleted records are permanently refused with 409 record_gone.
    self.rec(self.ben, 'DELETE', f'/{top}')
    self.assertEqual(self.moderate(self.o, top, 'meta', 409, meta={'k': 'after'})['error'], 'record_gone')

    # Validation checks on a live top-level record.
    live = self.new(self.ben, 'Live')['id']
    for bad_body in (
      {'action': 'meta'},
      {'action': 'meta', 'meta': None},
      {'action': 'meta', 'meta': [1, 2]},
      {'action': 'meta', 'meta': 'text'},
      {'action': 'meta', 'meta': 42},
      {'action': 'meta', 'meta': True},
      {'action': 'meta', 'meta': {'big': 'x' * (widget_records.META_BYTES + 1)}},
    ):
      self.assertEqual(self.rec(self.o, 'POST', f'/{live}/moderate', bad_body, 422)['error'], 'bad_meta', bad_body)

    # Non-finite float rejected via direct call (strict JSON prevents NaN on wire).
    with self.assertRaises(ApiError) as err:
      self.app.widget_record_moderate(self.principal(self.o), self.mid, live, {'action': 'meta', 'meta': {'n': float('nan')}})
    self.assertEqual((err.exception.status, err.exception.code), (422, 'bad_meta'))

    # meta on non-meta actions is rejected, and unknown fields are rejected.
    for other_action in ('pin', 'unpin', 'lock', 'unlock', 'remove', 'restore'):
      self.assertEqual(self.rec(self.o, 'POST', f'/{live}/moderate', {'action': other_action, 'meta': {'a': 1}}, 422)['error'],
                       'bad_record_fields', other_action)
      self.assertEqual(self.rec(self.o, 'POST', f'/{live}/moderate', {'action': other_action, 'meta': None}, 422)['error'],
                       'bad_record_fields', (other_action, None))
    for extra in ({'title': 'Hijack'}, {'body': 'Hijack'}, {'topic': 'Other'}, {'author_id': 1}):
      self.assertEqual(self.rec(self.o, 'POST', f'/{live}/moderate', dict(action='meta', meta={'ok': 1}, **extra), 422)['error'],
                       'bad_record_fields', extra)
    self.assertEqual(self.rec(self.o, 'POST', f'/{live}/moderate',
                              {'action': 'meta', 'meta': {'ok': 1}, 'reason': 'x' * 301}, 422)['error'], 'bad_reason')

  def test_screening_applies_to_meta_keys_values_and_reason(self):
    rid = self.new(self.ben, 'Clean', meta={'tag': 'ok'})['id']
    rev0 = self.rec(self.o)['records_rev']
    # Split synthetic literals so public_audit stays clean.
    path, address = '/Us' + 'ers/someone/notes.txt', '10.' + '1.2.3'
    other = self.api(self.o, 'POST', 'projects', {'name': 'Other ' + self.tag, 'member_ids': [self.con.pid]})['project']
    self.api(self.o, 'POST', 'hooks', dict(scope='project', project_id=other['id'], name='Restricted names',
                                           kind='forbid_terms', action='warn', enabled=True, ignore_code_blocks=False,
                                           chat_kinds=['project'], config_json={'terms': ['Cobalt'], 'mode': 'word'}))

    for text, rule in ((path, 'no_local_paths'), (address, 'no_private_ips'), ('cobalt', 'forbid_terms'), (self.TOKEN, None)):
      for body in (
        {'action': 'meta', 'meta': {'nested': [{'v': text}]}},
        {'action': 'meta', 'meta': {text: 'v'}},
        {'action': 'meta', 'meta': {'tag': 'clean'}, 'reason': text},
      ):
        res = self.rec(self.ann, 'POST', f'/{rid}/moderate', body, 422)
        self.assertEqual((res['error'], res.get('rule')), ('record_screened', rule) if rule else ('credential_rejected', None),
                         (body, text))
        self.assertNotIn(text, json.dumps(res))
        self.assertNotIn('Restricted', json.dumps(res))

    # Credentials are rejected for the Owner too, while paths/addresses/project terms remain allowed for Owner.
    for body in ({'action': 'meta', 'meta': {'secret': self.TOKEN}}, {'action': 'meta', 'meta': {self.TOKEN: 1}}):
      self.assertEqual(self.rec(self.o, 'POST', f'/{rid}/moderate', body, 422)['error'], 'credential_rejected')
    self.assertEqual((self.tree(self.o, rid)['record']['meta'], self.rec(self.o)['records_rev']), ({'tag': 'ok'}, rev0))
    owner_ok = self.moderate(self.o, rid, 'meta', meta={'note': f'{path} {address} cobalt'})
    self.assertIn('cobalt', owner_ok['meta']['note'])


class ModeratorMetaBridgeUnitTests(unittest.TestCase):
  def test_widgets_js_records_request_forwards_and_validates_meta(self):
    src = (STATIC / 'widgets.js').read_text(encoding='utf-8')
    match = re.search(r'    function recordsRequest\(W, op, args\) \{.*?\n    \}\n', src, re.S)
    self.assertIsNotNone(match, 'recordsRequest not found in widgets.js')
    fn_src = match.group(0)
    script = f"""
const nonce = () => 'n1';
{fn_src}
const W = {{ mid: 42, frameSha: 'a'.repeat(64) }};
const out = {{
  metaWithReason: recordsRequest(W, 'moderate', {{ id: 7, action: 'meta', meta: {{ label: 'triage', n: 2 }}, reason: 'sort' }}),
  metaClear: recordsRequest(W, 'moderate', {{ id: 7, action: 'meta', meta: {{}} }}),
  pinPlain: recordsRequest(W, 'moderate', {{ id: 7, action: 'pin' }}),
  pinReason: recordsRequest(W, 'moderate', {{ id: 7, action: 'pin', reason: 'top' }}),
  errors: [],
}};
const badCases = [
  ['missing_meta', {{ id: 7, action: 'meta' }}],
  ['null_meta', {{ id: 7, action: 'meta', meta: null }}],
  ['array_meta', {{ id: 7, action: 'meta', meta: [1, 2] }}],
  ['string_meta', {{ id: 7, action: 'meta', meta: 'x' }}],
  ['number_meta', {{ id: 7, action: 'meta', meta: 5 }}],
  ['date_meta', {{ id: 7, action: 'meta', meta: new Date() }}],
  ['pin_with_meta', {{ id: 7, action: 'pin', meta: {{ a: 1 }} }}],
  ['pin_with_null_meta', {{ id: 7, action: 'pin', meta: null }}],
  ['remove_with_meta', {{ id: 7, action: 'remove', meta: {{}} }}],
];
for (const [name, args] of badCases) {{
  try {{
    recordsRequest(W, 'moderate', args);
    out.errors.push([name, 'UNEXPECTED_OK']);
  }} catch (e) {{
    out.errors.push([name, e && e.bad]);
  }}
}}
console.log(JSON.stringify(out));
"""
    proc = subprocess.run(['node', '-e', script], capture_output=True, text=True, check=True)
    data = json.loads(proc.stdout)
    self.assertEqual(data['metaWithReason'], {
      'method': 'POST',
      'path': '/api/v1/messages/42/widget/records/7/moderate',
      'body': {'action': 'meta', 'reason': 'sort', 'meta': {'label': 'triage', 'n': 2}},
      'write': True,
    })
    self.assertEqual(data['metaClear'], {
      'method': 'POST',
      'path': '/api/v1/messages/42/widget/records/7/moderate',
      'body': {'action': 'meta', 'meta': {}},
      'write': True,
    })
    self.assertEqual(data['pinPlain'], {
      'method': 'POST',
      'path': '/api/v1/messages/42/widget/records/7/moderate',
      'body': {'action': 'pin'},
      'write': True,
    })
    self.assertEqual(data['pinReason'], {
      'method': 'POST',
      'path': '/api/v1/messages/42/widget/records/7/moderate',
      'body': {'action': 'pin', 'reason': 'top'},
      'write': True,
    })
    self.assertEqual(data['errors'], [
      ['missing_meta', 'Invalid meta.'],
      ['null_meta', 'Invalid meta.'],
      ['array_meta', 'Invalid meta.'],
      ['string_meta', 'Invalid meta.'],
      ['number_meta', 'Invalid meta.'],
      ['date_meta', 'Invalid meta.'],
      ['pin_with_meta', 'Invalid meta.'],
      ['pin_with_null_meta', 'Invalid meta.'],
      ['remove_with_meta', 'Invalid meta.'],
    ])


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task510ModeratorMetaBridgeE2E(unittest.TestCase):
  setUp = t437_e2e.Task437BridgeE2E.setUp
  page = t437_e2e.Task437BridgeE2E.page
  open_conv = t437_e2e.Task437BridgeE2E.open_conv
  card = t437_e2e.Task437BridgeE2E.card
  ready = t437_e2e.Task437BridgeE2E.ready
  widget = t437_e2e.Task437BridgeE2E.widget
  api = t437_e2e.Task437BridgeE2E.api
  show = t437_e2e.Task437BridgeE2E.show
  frame = t437_e2e.Task437BridgeE2E.frame
  until = t437_e2e.Task437BridgeE2E.until
  press = t437_e2e.Task437BridgeE2E.press
  run_in = t437_e2e.Task437BridgeE2E.run_in

  def test_bridge_forwards_and_validates_moderator_meta(self):
    mid = self.widget(t437_e2e.PUSHY, 'Pushy')
    theirs = self.api(mid, 'POST', data={'title': 'By Dario', 'body': 'Kept body', 'topic': 'a', 'meta': {'tag': 'draft'}})['record']
    rid = theirs['id']
    c = self.page()
    self.show(c, mid)
    c.eval("""(() => { const real = window.fetch; window.__sent = []; window.fetch = function (i, o) {
      if (/widget\\/records/.test(String(i && i.url || i))) window.__sent.push([String(i && i.url || i).split('/widget/records')[1], o && o.body]);
      return real.apply(this, arguments);
    }; return true; })()""")
    do = lambda call: self.run_in(c, mid, 'Pushy', call)

    # Invalid bridge calls are blocked locally with bad_args before any HTTP request leaves the board.
    for bad_call in (
      f"LyraWidget.records.moderate({rid}, {{ action: 'meta' }})",
      f"LyraWidget.records.moderate({rid}, {{ action: 'meta', meta: null }})",
      f"LyraWidget.records.moderate({rid}, {{ action: 'meta', meta: [1, 2] }})",
      f"LyraWidget.records.moderate({rid}, {{ action: 'pin', meta: {{ a: 1 }} }})",
      f"LyraWidget.records.moderate({rid}, {{ action: 'pin', meta: null }})",
    ):
      self.assertEqual(do(bad_call)['err']['code'], 'bad_args', bad_call)
    self.assertEqual(c.eval('window.__sent'), [])

    # Valid moderator meta update forwards meta + reason and preserves content.
    res = do(f"LyraWidget.records.moderate({rid}, {{ action: 'meta', meta: {{ label: 'reviewed', score: 2 }}, reason: 'triage' }})")
    self.assertIn('ok', res, res)
    rec = res['ok']['record']
    self.assertEqual((rec['meta'], rec['title'], rec['body'], rec['author_id'], rec['created_at']),
                     ({'label': 'reviewed', 'score': 2}, 'By Dario', 'Kept body', theirs['author_id'], theirs['created_at']))
    path, raw_body = c.eval('window.__sent.at(-1)')
    self.assertEqual((path, json.loads(raw_body)),
                     (f'/{rid}/moderate', {'action': 'meta', 'reason': 'triage', 'meta': {'label': 'reviewed', 'score': 2}}))

    # Clearing meta to {} works cleanly through the bridge and shows in list/get.
    cleared = do(f"LyraWidget.records.moderate({rid}, {{ action: 'meta', meta: {{}} }})")
    self.assertEqual(cleared['ok']['record']['meta'], {})
    self.assertEqual(self.frame(c, 'Pushy', f"LyraWidget.records.get({rid}).then((r) => r.record.meta)"), {})
    self.assertEqual(c.console_problems(), [])


if __name__ == '__main__':
  unittest.main()
