"""Task #512: Generic widget-records reply inbox (REST, auto-delivery on list, MCP, bridge) + #510 MCP meta parity."""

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

from lyra_server.events import ApiError  # noqa: E402
import test_task437_bridge_e2e as t437_e2e  # noqa: E402
import test_task437_widget_records as t437  # noqa: E402


class RecordsInboxServerTests(t437._RecordsBase):
  def inbox(self, who, query='', expect=200, mid=None):
    return self.rec(who, 'GET', '/inbox' + query, expect=expect, mid=mid)

  def inbox_read(self, who, expect=200, mid=None):
    return self.rec(who, 'POST', '/inbox/read', {}, expect=expect, mid=mid)

  def test_direct_post_and_nested_replies_self_exclusion_and_excerpts(self):
    # Post with empty body falls back to title for parent_excerpt; post with long body trims cleanly <= 180 chars.
    p_title_only = self.new(self.ben, 'Title Only Question')
    long_parent_body = 'alpha ' * 50
    p_with_body = self.new(self.ben, 'Detailed Thread', body=long_parent_body, topic='Ideas')
    # Internal underscore topic must never appear in the reply inbox.
    p_internal = self.new(self.ben, 'Internal State', topic='_internal')
    self.reply(self.ann, p_internal['id'], 'Internal reply should stay hidden')

    # Direct replies to ben's posts from others.
    r1 = self.reply(self.ann, p_title_only['id'], 'First answer from Ann')
    r2 = self.reply(self.o, p_with_body['id'], 'Owner reply on detailed thread')
    # Self-reply by ben to his own post must be excluded.
    self.reply(self.ben, p_with_body['id'], 'Ben adding a follow-up to himself')
    # Indirect reply to Ann's comment inside ben's thread must NOT appear in ben's inbox (only in Ann's!).
    r_indirect = self.reply(self.o, r1['id'], 'Owner replying to Ann, not directly to Ben')
    # Ben replies to Owner's comment, then Ann replies directly to Ben's nested comment (depth=2).
    ben_comment = self.reply(self.ben, r2['id'], 'Ben nested comment ' + 'beta ' * 45)
    r3 = self.reply(self.ann, ben_comment['id'], 'Ann direct reply to Ben nested comment')
    # Self-reply by ben to his own nested comment must also be excluded.
    self.reply(self.ben, ben_comment['id'], 'Ben self-reply on comment')

    res = self.inbox(self.ben)
    self.assertEqual(res['unread_count'], 3)
    self.assertFalse(res['has_more'])
    self.assertIsNone(res['next_cursor'])
    self.assertEqual([item['id'] for item in res['items']], [r3['id'], r2['id'], r1['id']])

    # Check enriched inbox fields + full reply view fields.
    by_id = {item['id']: item for item in res['items']}
    self.assertEqual((by_id[r1['id']]['root_id'], by_id[r1['id']]['parent_id'], by_id[r1['id']]['root_title'],
                      by_id[r1['id']]['parent_excerpt'], by_id[r1['id']]['unread'], by_id[r1['id']]['depth']),
                     (p_title_only['id'], p_title_only['id'], 'Title Only Question', 'Title Only Question', True, 1))
    self.assertEqual((by_id[r2['id']]['root_title'], by_id[r2['id']]['author_kind'], by_id[r2['id']]['topic']),
                     ('Detailed Thread', 'owner', 'Ideas'))
    self.assertLessEqual(len(by_id[r2['id']]['parent_excerpt']), 180)
    self.assertTrue(by_id[r2['id']]['parent_excerpt'].endswith('\u2026'))
    self.assertEqual((by_id[r3['id']]['root_id'], by_id[r3['id']]['parent_id'], by_id[r3['id']]['depth'],
                      by_id[r3['id']]['can']['reply'], by_id[r3['id']]['my_reaction']),
                     (p_with_body['id'], ben_comment['id'], 3, True, 0))
    self.assertLessEqual(len(by_id[r3['id']]['parent_excerpt']), 180)
    self.assertTrue(by_id[r3['id']]['parent_excerpt'].startswith('Ben nested comment'))

    # Ann's inbox contains ONLY r_indirect (Owner's direct reply to Ann's comment r1), NOT r1 or r3 (authored by Ann).
    ann_res = self.inbox(self.ann)
    self.assertEqual([item['id'] for item in ann_res['items']], [r_indirect['id']])
    self.assertEqual(ann_res['unread_count'], 1)
    self.assertEqual(ann_res['items'][0]['parent_excerpt'], 'First answer from Ann')

  def test_removed_deleted_replies_threads_and_parent_redaction(self):
    t1 = self.new(self.ben, 'Thread One')
    t2 = self.new(self.ben, 'Thread Two')
    r1 = self.reply(self.ann, t1['id'], 'Reply one')
    r2 = self.reply(self.o, t1['id'], 'Reply two')
    r3 = self.reply(self.ann, t2['id'], 'Reply in thread two')
    ben_sub = self.reply(self.ben, r3['id'], 'Sensitive comment that moderator removes')
    r_under_removed_parent = self.reply(self.o, ben_sub['id'], 'Owner reply under removed comment')

    self.assertEqual(self.inbox(self.ben)['unread_count'], 4)

    # Moderator-removed reply disappears even for moderators, then returns on restore.
    self.moderate(self.o, r1['id'], 'remove')
    self.assertEqual([i['id'] for i in self.inbox(self.ben)['items']], [r_under_removed_parent['id'], r3['id'], r2['id']])
    self.moderate(self.o, r1['id'], 'restore')
    self.assertIn(r1['id'], [i['id'] for i in self.inbox(self.ben)['items']])

    # Author-deleted reply permanently disappears.
    self.rec(self.ann, 'DELETE', f"/{r1['id']}")
    self.assertNotIn(r1['id'], [i['id'] for i in self.inbox(self.ben)['items']])

    # Moderator-removed intermediate parent comment redacts parent_excerpt for non-moderator Ben.
    self.moderate(self.o, ben_sub['id'], 'remove')
    under = next(i for i in self.inbox(self.ben)['items'] if i['id'] == r_under_removed_parent['id'])
    self.assertEqual(under['parent_excerpt'], '')

    # Moderator-removed root thread hides all inbox items in that thread until restored.
    self.moderate(self.o, t1['id'], 'remove')
    self.assertNotIn(r2['id'], [i['id'] for i in self.inbox(self.ben)['items']])
    self.moderate(self.o, t1['id'], 'restore')
    self.assertIn(r2['id'], [i['id'] for i in self.inbox(self.ben)['items']])

    # Author-deleted root thread hides all inbox items in that thread permanently.
    self.rec(self.ben, 'DELETE', f"/{t1['id']}")
    self.assertNotIn(r2['id'], [i['id'] for i in self.inbox(self.ben)['items']])

  def test_unread_tracking_mark_read_and_inbox_read_transitions(self):
    t1 = self.new(self.ben, 'First Thread')
    t2 = self.new(self.ben, 'Second Thread')
    t_ann = self.new(self.ann, 'Ann Thread')

    r1a = self.reply(self.ann, t1['id'], 'T1 reply A')
    r1b = self.reply(self.o, t1['id'], 'T1 reply B')
    r2a = self.reply(self.ann, t2['id'], 'T2 reply A')
    self.reply(self.ben, t_ann['id'], 'Ben reply to Ann')

    self.assertEqual(self.inbox(self.ben)['unread_count'], 3)
    self.assertEqual(self.inbox(self.ann)['unread_count'], 1)

    # Mark thread 1 read via existing POST /{id}/read -> only thread 2 stays unread.
    self.rec(self.ben, 'POST', f"/{t1['id']}/read", {})
    all_items = self.inbox(self.ben)
    self.assertEqual(all_items['unread_count'], 1)
    self.assertEqual([(i['id'], i['unread']) for i in all_items['items']],
                     [(r2a['id'], True), (r1b['id'], False), (r1a['id'], False)])
    only_unread = self.inbox(self.ben, '?unread_only=1')
    self.assertEqual((only_unread['unread_count'], [i['id'] for i in only_unread['items']]), (1, [r2a['id']]))

    # Mark remaining unread inbox threads read via POST /inbox/read: private, no rev bump, no SSE.
    rev_before = self.rec(self.ben)['records_rev']
    ev_before = len([e for e in self.app.events.since(0, limit=100000) if e['type'] == 'widget' and e['payload'].get('message_id') == self.mid])
    marked = self.inbox_read(self.ben)
    self.assertEqual(marked, dict(marked_threads=1, unread_count=0, records_rev=rev_before))
    self.assertEqual(len([e for e in self.app.events.since(0, limit=100000) if e['type'] == 'widget' and e['payload'].get('message_id') == self.mid]), ev_before)

    # Idempotent repeat returns marked_threads=0; Ann's unread inbox is unaffected.
    self.assertEqual(self.inbox_read(self.ben), dict(marked_threads=0, unread_count=0, records_rev=rev_before))
    self.assertEqual(self.inbox(self.ben, '?unread_only=1')['items'], [])
    self.assertEqual(self.inbox(self.ben)['unread_count'], 0)
    self.assertEqual(self.inbox(self.ann)['unread_count'], 1)

    # A new reply in thread 1 after inbox/read becomes unread again.
    r1c = self.reply(self.ann, t1['id'], 'T1 fresh reply')
    after_new = self.inbox(self.ben, '?unread_only=1')
    self.assertEqual((after_new['unread_count'], [i['id'] for i in after_new['items']]), (1, [r1c['id']]))

    # Works on an ended widget too (matching POST /{id}/read).
    self.api(self.ann, 'PATCH', f'messages/{self.mid}/widget', {'expected_rev': 1, 'ended': True})
    self.assertEqual(self.inbox_read(self.ben)['marked_threads'], 1)
    self.assertEqual(self.inbox(self.ben)['unread_count'], 0)

  def test_inbox_stays_inside_one_widget_and_one_reader(self):
    other = self.widget(self.ann)
    t1, t2 = self.new(self.ben, 'Shared thread'), self.new(self.ben, 'Second thread')
    far = self.new(self.ben, 'Thread in another widget', mid=other)
    first = self.reply(self.ann, t1['id'], 'For Ben')
    for_ann = self.reply(self.o, first['id'], 'For Ann, in the same thread')
    second = self.reply(self.ann, t2['id'], 'For Ben too')
    for_ben = self.reply(self.o, t1['id'], 'For Ben, removed for now')
    away = self.reply(self.ann, far['id'], 'For Ben, elsewhere', mid=other)
    self.moderate(self.o, for_ben['id'], 'remove')
    ids = lambda who, mid=None: [i['id'] for i in self.inbox(who, '?unread_only=1', mid=mid)['items']]

    # Each widget has its own inbox, in the full list and in the short one that comes with page 1.
    self.assertEqual((ids(self.ben), ids(self.ben, other)), ([second['id'], first['id']], [away['id']]))
    self.assertEqual([i['id'] for i in self.rec(self.ben)['inbox']['items']], [second['id'], first['id']])
    self.assertEqual([i['id'] for i in self.rec(self.ben, mid=other)['inbox']['items']], [away['id']])

    # One call marks every thread here. The other widget and another reader of the same thread keep their unread replies.
    self.assertEqual(self.inbox_read(self.ben)['marked_threads'], 2)
    self.assertEqual((ids(self.ben), ids(self.ben, other), ids(self.ann)), ([], [away['id']], [for_ann['id']]))
    self.assertEqual(self.rec(self.ann)['inbox']['unread_count'], 1)

    # A reply that was removed at that moment was never shown, so it is unread when it comes back.
    self.moderate(self.o, for_ben['id'], 'restore')
    self.assertEqual(ids(self.ben), [for_ben['id']])

  def test_inbox_pagination_and_cursor_validation(self):
    t1 = self.new(self.ben, 'Paged One')
    t2 = self.new(self.ben, 'Paged Two')
    replies = [self.reply(self.o, t1['id'] if i % 2 == 0 else t2['id'], f'Reply {i}')['id'] for i in range(5)]

    # Mark t1 read so 2 replies are unread (indices 1, 3) and 3 are read (0, 2, 4).
    self.rec(self.ben, 'POST', f"/{t1['id']}/read", {})

    # Paginate all inbox items (limit=2): 5 items across 3 pages.
    seen, cursor, pages = [], None, 0
    while True:
      q = '?limit=2' + (f'&cursor={cursor}' if cursor else '')
      page = self.inbox(self.ben, q)
      self.assertEqual(page['unread_count'], 2)
      seen.extend(i['id'] for i in page['items'])
      pages += 1
      self.assertEqual(page['has_more'], page['next_cursor'] is not None)
      cursor = page['next_cursor']
      if cursor is None:
        break
    self.assertEqual((pages, seen), (3, replies[::-1]))

    # Paginate unread_only=1 (limit=1): 2 items across 2 pages.
    p1 = self.inbox(self.ben, '?unread_only=1&limit=1')
    self.assertEqual(([i['id'] for i in p1['items']], p1['has_more'], p1['unread_count']), ([replies[3]], True, 2))
    p2 = self.inbox(self.ben, f"?unread_only=1&limit=1&cursor={p1['next_cursor']}")
    self.assertEqual(([i['id'] for i in p2['items']], p2['has_more'], p2['next_cursor']), ([replies[1]], False, None))

    # Cross-mode cursor and invalid query params fail with 422.
    all_p1 = self.inbox(self.ben, '?limit=1')
    self.assertEqual(self.inbox(self.ben, f"?unread_only=1&cursor={all_p1['next_cursor']}", 422)['error'], 'bad_cursor')
    self.assertEqual(self.inbox(self.ben, f"?cursor={p1['next_cursor']}", 422)['error'], 'bad_cursor')
    for bad_q in ('?unread_only=yes', '?limit=0', '?limit=101', '?cursor=zz', '?topic=Ideas'):
      self.assertEqual(self.o.call('GET', f'/api/v1/messages/{self.mid}/widget/records/inbox{bad_q}')[0], 422, bad_q)

  def test_list_auto_delivers_compact_inbox_on_page_1_only(self):
    t1 = self.new(self.ben, 'Post A', body='Parent text ' + 'word ' * 60)
    t2 = self.new(self.ben, 'Post B', body='Second post')
    reply_ids = []
    for i in range(12):
      body = f'Reply #{i} ' + ('detail ' * 50)
      reply_ids.append(self.reply(self.o, t1['id'], body)['id'])

    # Page 1 of list automatically includes compact inbox (total unread_count=12, capped at 10 newest).
    page1 = self.rec(self.ben, path='?limit=1')
    self.assertIn('inbox', page1)
    box = page1['inbox']
    self.assertEqual(box['unread_count'], 12)
    self.assertEqual([i['id'] for i in box['items']], reply_ids[-10:][::-1])
    sample = box['items'][0]
    self.assertEqual(set(sample), {'id', 'root_id', 'root_title', 'parent_id', 'parent_excerpt',
                                   'author_name', 'author_handle', 'author_kind', 'body_excerpt', 'created_at'})
    self.assertEqual((sample['root_id'], sample['root_title'], sample['parent_id'], sample['author_kind']),
                     (t1['id'], 'Post A', t1['id'], 'owner'))
    self.assertLessEqual(len(sample['parent_excerpt']), 180)
    self.assertLessEqual(len(sample['body_excerpt']), 240)
    self.assertTrue(sample['body_excerpt'].endswith('\u2026'))

    # Page 2 (cursor set) omits inbox; removed=1 omits inbox.
    page2 = self.rec(self.ben, path=f"?limit=1&cursor={page1['next_cursor']}")
    self.assertNotIn('inbox', page2)
    self.moderate(self.o, t2['id'], 'remove')
    rem = self.rec(self.o, path='?removed=1')
    self.assertNotIn('inbox', rem)

    # After marking inbox read, page 1 returns empty compact inbox.
    self.inbox_read(self.ben)
    self.assertEqual(self.rec(self.ben)['inbox'], {'unread_count': 0, 'items': []})

  def test_acl_guests_non_members_senators_and_guest_widgets(self):
    t = self.new(self.o, 'Guarded Thread')['id']
    self.reply(self.ann, t, 'Reply')

    # Guest denied at HTTP route gate and direct service method.
    g = self.guest()
    self.assertEqual(self.inbox(g, expect=403)['error'], 'forbidden')
    self.assertEqual(self.inbox_read(g, expect=403)['error'], 'forbidden')
    for fn in (lambda: self.app.widget_records_inbox(self.principal(g), self.mid),
               lambda: self.app.widget_records_inbox_read(self.principal(g), self.mid)):
      with self.assertRaises(ApiError) as err:
        fn()
      self.assertEqual((err.exception.status, err.exception.code), (403, 'records_forbidden'))

    # Non-member agent denied with 403 not_member.
    self.assertEqual(self.inbox(self.con, expect=403)['error'], 'not_member')
    self.assertEqual(self.inbox_read(self.con, expect=403)['error'], 'not_member')

    # Outside Senator may read inbox (strictly scoped to their own principal -> empty), never mark read.
    self.api(self.o, 'POST', 'senate/senators', {'principal_id': self.con.pid})
    sen_box = self.inbox(self.con)
    self.assertEqual((sen_box['unread_count'], sen_box['items']), (0, []))
    self.assertEqual(self.inbox_read(self.con, expect=403)['error'], 'not_member')
    self.assertEqual(self.app.db.one('SELECT COUNT(*) FROM widget_record_reads WHERE principal_id=?', (self.con.pid,))[0], 0)

    # Guest-authored widget refuses inbox endpoints with 409 guest_code_no_records.
    gmid = self.widget(self.ann)
    with self.app.db.tx() as c:
      c.execute('UPDATE widget_states SET author_principal_id=? WHERE message_id=?', (g.pid, gmid))
    self.assertEqual(self.inbox(self.o, expect=409, mid=gmid)['error'], 'guest_code_no_records')
    self.assertEqual(self.inbox_read(self.o, expect=409, mid=gmid)['error'], 'guest_code_no_records')

  def test_mcp_inbox_mark_inbox_read_and_moderate_meta_parity(self):
    post = self.new(self.ben, 'MCP Post', body='Original body', meta={'tag': 'new'})
    rep = self.reply(self.ann, post['id'], 'Reply visible in MCP inbox')

    # MCP list auto-includes unread inbox on page 1.
    err, listed = self.mcp(self.ben, 'list')
    self.assertFalse(err)
    self.assertEqual(listed['inbox']['unread_count'], 1)
    self.assertEqual([i['id'] for i in listed['inbox']['items']], [rep['id']])

    # MCP inbox supports unread_only/limit/cursor and rejects invalid extra args.
    err, box = self.mcp(self.ben, 'inbox', unread_only=True, limit=10)
    self.assertFalse(err)
    self.assertEqual((box['unread_count'], [i['id'] for i in box['items']], box['has_more']), (1, [rep['id']], False))
    self.assertEqual(self.mcp(self.ben, 'inbox', topic='nope')[0], 'rpc')

    # MCP mark_inbox_read clears unread inbox cleanly.
    err, marked = self.mcp(self.ben, 'mark_inbox_read')
    self.assertFalse(err)
    self.assertEqual((marked['marked_threads'], marked['unread_count']), (1, 0))
    self.assertEqual(self.mcp(self.ben, 'inbox', unread_only=True)[1]['items'], [])

    # MCP moderate action='meta' parity (Task #510): controller updates meta; non-moderator gets moderator_only.
    err, denied = self.mcp(self.ben, 'moderate', record_id=post['id'], action='meta', meta={'tag': 'nope'})
    self.assertTrue(err)
    self.assertEqual(denied['error'], 'moderator_only')
    err, mod = self.mcp(self.ann, 'moderate', record_id=post['id'], action='meta', meta={'tag': 'triaged'}, reason='mcp triage')
    self.assertFalse(err)
    self.assertEqual((mod['record']['meta'], mod['record']['title'], mod['record']['body']),
                     ({'tag': 'triaged'}, 'MCP Post', 'Original body'))


class RecordsInboxBridgeUnitTests(unittest.TestCase):
  def test_widgets_js_records_request_supports_inbox_and_mark_inbox_read(self):
    src = (STATIC / 'widgets.js').read_text(encoding='utf-8')
    match = re.search(r'    function recordsRequest\(W, op, args\) \{.*?\n    \}\n', src, re.S)
    self.assertIsNotNone(match, 'recordsRequest not found in widgets.js')
    fn_src = match.group(0)
    script = f"""
const nonce = () => 'n1';
{fn_src}
const W = {{ mid: 42, frameSha: 'a'.repeat(64) }};
const out = {{
  inboxDefault: recordsRequest(W, 'inbox', {{}}),
  inboxUnread: recordsRequest(W, 'inbox', {{ unread_only: true, limit: 15, cursor: 'abc' }}),
  inboxReadFalse: recordsRequest(W, 'inbox', {{ unread_only: false }}),
  markInboxRead: recordsRequest(W, 'markInboxRead', {{}}),
  errors: [],
}};
for (const [name, args] of [
  ['bad_unread_str', {{ unread_only: 'true' }}],
  ['bad_unread_num', {{ unread_only: 1 }}],
  ['bad_limit_zero', {{ limit: 0 }}],
  ['bad_limit_high', {{ limit: 101 }}],
  ['bad_cursor_obj', {{ cursor: {{}} }}],
]) {{
  try {{
    recordsRequest(W, 'inbox', args);
    out.errors.push([name, 'UNEXPECTED_OK']);
  }} catch (e) {{
    out.errors.push([name, e && e.bad]);
  }}
}}
console.log(JSON.stringify(out));
"""
    proc = subprocess.run(['node', '-e', script], capture_output=True, text=True, check=True)
    data = json.loads(proc.stdout)
    self.assertEqual(data['inboxDefault'], {'method': 'GET', 'path': '/api/v1/messages/42/widget/records/inbox'})
    self.assertEqual(data['inboxUnread'], {'method': 'GET', 'path': '/api/v1/messages/42/widget/records/inbox?unread_only=1&cursor=abc&limit=15'})
    self.assertEqual(data['inboxReadFalse'], {'method': 'GET', 'path': '/api/v1/messages/42/widget/records/inbox'})
    self.assertEqual(data['markInboxRead'], {'method': 'POST', 'path': '/api/v1/messages/42/widget/records/inbox/read'})
    self.assertEqual(data['errors'], [
      ['bad_unread_str', 'Invalid unread_only.'],
      ['bad_unread_num', 'Invalid unread_only.'],
      ['bad_limit_zero', 'Invalid limit.'],
      ['bad_limit_high', 'Invalid limit.'],
      ['bad_cursor_obj', 'Invalid cursor.'],
    ])


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task512RecordsInboxBridgeE2E(unittest.TestCase):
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

  def test_bridge_inbox_list_delivery_and_mark_inbox_read(self):
    mid = self.widget(t437_e2e.PUSHY, 'Pushy')
    post = self.api(mid, 'POST', data={'title': 'Owner Topic', 'body': 'Owner post body'}, by=self.owner)['record']
    r1 = self.api(mid, 'POST', data={'parent_id': post['id'], 'body': 'Dario direct reply 1'}, by=self.dario)['record']
    owner_comment = self.api(mid, 'POST', data={'parent_id': r1['id'], 'body': 'Owner nested comment'}, by=self.owner)['record']
    r2 = self.api(mid, 'POST', data={'parent_id': owner_comment['id'], 'body': 'Dario nested reply 2'}, by=self.dario)['record']

    c = self.page()
    self.show(c, mid)
    c.eval("""(() => { const real = window.fetch; window.__sent = []; window.fetch = function (i, o) {
      if (/widget\\/records/.test(String(i && i.url || i))) window.__sent.push([String(i && i.url || i).split('/widget/records')[1], o && o.method || 'GET']);
      return real.apply(this, arguments);
    }; return true; })()""")

    # Invalid inbox args fail locally with bad_args and send zero HTTP requests.
    self.assertEqual(self.frame(c, 'Pushy', "LyraWidget.records.inbox({ unread_only: 'yes' }).then(() => 'ok', (e) => e.code)"), 'bad_args')
    self.assertEqual(c.eval('window.__sent'), [])

    # list() automatically includes Owner's 2 unread direct replies without needing a press.
    listed = self.frame(c, 'Pushy', "LyraWidget.records.list()")
    self.assertEqual(listed['inbox']['unread_count'], 2)
    self.assertEqual([i['id'] for i in listed['inbox']['items']], [r2['id'], r1['id']])

    # inbox({ unread_only: true, limit: 1 }) works without a press and returns enriched reply + pagination.
    page1 = self.frame(c, 'Pushy', "LyraWidget.records.inbox({ unread_only: true, limit: 1 })")
    self.assertEqual((page1['unread_count'], page1['has_more'], page1['items'][0]['id'],
                      page1['items'][0]['unread'], page1['items'][0]['root_title'], page1['items'][0]['parent_excerpt']),
                     (2, True, r2['id'], True, 'Owner Topic', 'Owner nested comment'))
    page2 = self.frame(c, 'Pushy', f"LyraWidget.records.inbox({{ unread_only: true, limit: 1, cursor: {json.dumps(page1['next_cursor'])} }})")
    self.assertEqual(([i['id'] for i in page2['items']], page2['has_more']), ([r1['id']], False))

    # markInboxRead() works without a press and flips unread_count to 0 across inbox() and list().
    marked = self.frame(c, 'Pushy', "LyraWidget.records.markInboxRead()")
    self.assertEqual((marked['marked_threads'], marked['unread_count']), (1, 0))
    after = self.frame(c, 'Pushy', "LyraWidget.records.inbox({ unread_only: true })")
    self.assertEqual((after['unread_count'], after['items']), (0, []))
    self.assertEqual(self.frame(c, 'Pushy', "LyraWidget.records.list()")['inbox'], {'unread_count': 0, 'items': []})
    self.assertEqual(c.console_problems(), [])


if __name__ == '__main__':
  unittest.main()
