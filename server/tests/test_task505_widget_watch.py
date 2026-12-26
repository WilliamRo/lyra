"""Task #505: read-only cross-widget public state endpoint, ACL / anti-oracle parity, and live Atrium bar widget fields."""
import json
from pathlib import Path
import sys
import unittest

from unittest import mock

TESTS = Path(__file__).resolve().parent
for path in (TESTS, TESTS.parent):
  if str(path) not in sys.path:
    sys.path.insert(0, str(path))

from lyra_server import read_scope  # noqa: E402
from lyra_server.atrium_bar import BAR_MAX_WIDGET_REFS, check_line  # noqa: E402
from lyra_server.events import ApiError  # noqa: E402
from lyra_server.web import (  # noqa: E402
  GUEST_API, GUEST_SHELL_API, WIDGET_BOT_API, _AGENT_READS, h_widget_public,
)
from test_server import Client  # noqa: E402
from test_task461_atrium_bar import RuleTests  # noqa: E402
from test_task473_guest_atrium import GuestAtriumBase  # noqa: E402


EXPECTED_PUBLIC_KEYS = frozenset((
  'message_id', 'rev', 'mode', 'title', 'display_name', 'ended', 'updated_at', 'public',
))
UNAVAILABLE_BODY = {'error': 'not_found', 'message': 'Widget state is not available.'}


class WidgetPublicEndpointTests(GuestAtriumBase):
  def test_route_registrations(self):
    self.assertIn(h_widget_public, GUEST_API)
    self.assertIn(h_widget_public, GUEST_SHELL_API)
    self.assertIn(h_widget_public, _AGENT_READS)
    self.assertNotIn(h_widget_public, WIDGET_BOT_API)

  def test_strict_public_projection_headers_and_ended_static_modes(self):
    o = self.o
    ctrl = self.agent(o, 'wpub_ctrl')
    self._set_role(o, ctrl, 'consul')
    proj = self.api(o, 'POST', 'projects', {'name': 'Public Projection', 'member_ids': [ctrl.pid]})['project']
    cid = proj['conversation_id']

    live_mid = self._make_widget(o, cid, 'Status Board', mode='live', controller=ctrl.pid)
    static_mid = self._make_widget(o, cid, 'Static Card', mode='static')

    # Populate public, private (owner + controller), custom display_name, widget chat, pending action, lease, and widget bot.
    self.api(ctrl, 'PATCH', f'messages/{live_mid}/widget', {
      'expected_rev': 1,
      'public': {'status': 'healthy', 'metrics': {'online': 4, 'ratio': 0.98, 'ok': True}},
      'private_states': {
        str(self.owner_pid): {'owner_secret': 'do-not-expose'},
        str(ctrl.pid): {'agent_secret': 'also-hidden'},
      },
      'summary': 'Updated status',
    })
    self.api(o, 'PUT', f'messages/{live_mid}/widget/name', {'name': 'Renamed Board'})
    self.api(o, 'POST', f'messages/{live_mid}/widget/chat', {'body': 'Private sidebar chat'}, 201)
    self.api(o, 'POST', f'messages/{live_mid}/widget/actions',
             {'expected_rev': 2, 'action': 'ping', 'client_action_id': 'act-505-1', 'payload': {'secret_act': 1}}, 202)
    self.api(o, 'POST', f'messages/{live_mid}/widget/lease', {'scope': 'state'})
    bot_issued = self.api(ctrl, 'POST', f'messages/{live_mid}/widget/bot', {
      'label': 'BoardBot', 'scopes': ['read_state'],
    }, 201)

    st, body = o.call('GET', f'/api/v1/messages/{live_mid}/widget/public')
    self.assertEqual(st, 200, body)
    self.assertEqual(frozenset(body.keys()), EXPECTED_PUBLIC_KEYS)
    self.assertEqual(body['message_id'], live_mid)
    self.assertEqual(body['rev'], 2)
    self.assertEqual(body['mode'], 'live')
    self.assertEqual(body['title'], 'Status Board')
    self.assertEqual(body['display_name'], 'Renamed Board')
    self.assertFalse(body['ended'])
    self.assertIsInstance(body['updated_at'], (int, float))
    self.assertEqual(body['public'], {'status': 'healthy', 'metrics': {'online': 4, 'ratio': 0.98, 'ok': True}})
    cache_hdr = (o.last_headers.get('Cache-Control') or '').lower()
    self.assertEqual(cache_hdr, 'private, no-store')
    self.assertIn('private', cache_hdr)
    self.assertIn('no-store', cache_hdr)
    raw_dump = json.dumps(body)
    for forbidden in ('private', 'do-not-expose', 'also-hidden', 'secret_act', 'BoardBot', 'edit_lease',
                      'recent_chat', 'my_action', 'conversation_id', 'bundle_sha256'):
      self.assertNotIn(forbidden, raw_dump)

    # passive=1 and valid by= accepted; invalid query parameters rejected.
    st_p, body_p = o.call('GET', f'/api/v1/messages/{live_mid}/widget/public?passive=1')
    self.assertEqual((st_p, body_p), (200, body))
    st_by, body_by = o.call('GET', f'/api/v1/messages/{live_mid}/widget/public?by={static_mid}&passive=1')
    self.assertEqual((st_by, body_by), (200, body))
    for bad_q in ('?foo=1', '?passive=2', '?passive=1&extra=1', '?by=abc', '?by=-1', '?by=1&by=2', '?by='):
      st_q, body_q = o.call('GET', f'/api/v1/messages/{live_mid}/widget/public{bad_q}')
      self.assertEqual(st_q, 422, (bad_q, body_q))
      self.assertEqual(body_q.get('error'), 'bad_query')

    # Widget bot tokens cannot call /widget/public.
    bot_client = Client(self.base, origin=None)
    bot_client.token = bot_issued['token']
    st_bot, _ = bot_client.call('GET', f'/api/v1/messages/{live_mid}/widget/public')
    self.assertIn(st_bot, (401, 403))

    # Static widget returns mode='static' and empty public dict.
    st_s, body_s = o.call('GET', f'/api/v1/messages/{static_mid}/widget/public')
    self.assertEqual(st_s, 200, body_s)
    self.assertEqual(frozenset(body_s.keys()), EXPECTED_PUBLIC_KEYS)
    self.assertEqual((body_s['mode'], body_s['public'], body_s['ended']), ('static', {}, False))

    # Ended (not cancelled) live widget still exposes its final public snapshot with ended=True.
    self.api(ctrl, 'PATCH', f'messages/{live_mid}/widget', {'expected_rev': 2, 'ended': True})
    st_e, body_e = o.call('GET', f'/api/v1/messages/{live_mid}/widget/public')
    self.assertEqual(st_e, 200, body_e)
    self.assertTrue(body_e['ended'])
    self.assertEqual(body_e['public']['status'], 'healthy')

  def test_acl_matrix_senator_audit_guest_redaction_and_anti_oracle_parity(self):
    o = self.o
    member = self.agent(o, 'wpub_mem')
    outsider = self.agent(o, 'wpub_out')
    senator = self.agent(o, 'wpub_sen')
    self._set_role(o, senator, 'senator')

    p_shared = self.api(o, 'POST', 'projects', {'name': 'Shared Chat', 'member_ids': [member.pid]})['project']
    p_hidden = self.api(o, 'POST', 'projects', {'name': 'Hidden Chat', 'member_ids': [member.pid]})['project']
    c_shared = p_shared['conversation_id']
    c_hidden = p_hidden['conversation_id']

    # Plant a private IP address inside public to confirm Guest redaction (authored=True).
    sample_ip = '.'.join(('10', '20', '30', '40'))
    w_shared = self._make_widget(o, c_shared, 'Shared Live', mode='live', controller=member.pid)
    self.api(member, 'PATCH', f'messages/{w_shared}/widget', {
      'expected_rev': 1,
      'public': {
        'label': 'Cluster green',
        'note': f'Contact ops@internal.example or {sample_ip}',
      },
    })
    w_hidden = self._make_widget(o, c_hidden, 'Secret Live', mode='live', controller=member.pid)
    self.api(member, 'PATCH', f'messages/{w_hidden}/widget', {
      'expected_rev': 1,
      'public': {'secret_flag': 'alpha-9'},
    })
    w_cancelled = self._make_widget(o, c_shared, 'Cancelled Widget', mode='static')
    with self.app.db.tx() as c:
      c.execute("UPDATE messages SET state='waiting' WHERE id=?", (w_cancelled,))
      c.execute('DELETE FROM message_deliveries WHERE message_id=?', (w_cancelled,))
    self.api(o, 'POST', f'messages/{w_cancelled}/cancel', {'reason': 'done'})

    plain_shared = self.api(o, 'POST', f'conversations/{c_shared}/messages', {'body': 'Just text'})['message']['id']
    plain_hidden = self.api(o, 'POST', f'conversations/{c_hidden}/messages', {'body': 'Hidden text'})['message']['id']
    missing_mid = 999888

    # Unauthenticated -> 401.
    anon = Client(self.base)
    self.assertEqual(anon.call('GET', f'/api/v1/messages/{w_shared}/widget/public')[0], 401)

    # Member reads both shared and hidden; outsider cannot read either and gets identical 404 anti-oracle responses.
    self.assertEqual(member.call('GET', f'/api/v1/messages/{w_shared}/widget/public')[0], 200)
    self.assertEqual(member.call('GET', f'/api/v1/messages/{w_hidden}/widget/public')[0], 200)
    for target in (missing_mid, plain_shared, plain_hidden, w_cancelled, w_hidden):
      self.assertEqual(outsider.call('GET', f'/api/v1/messages/{target}/widget/public'), (404, UNAVAILABLE_BODY), target)

    # Owner gets identical 404 across missing, plain text, and cancelled widget.
    for target in (missing_mid, plain_shared, w_cancelled):
      self.assertEqual(o.call('GET', f'/api/v1/messages/{target}/widget/public'), (404, UNAVAILABLE_BODY), target)

    # Senator reads unjoined chat and records an audited rest:widget_public read.
    st_sen, body_sen = senator.call('GET', f'/api/v1/messages/{w_hidden}/widget/public')
    self.assertEqual(st_sen, 200, body_sen)
    self.assertEqual(body_sen['public'], {'secret_flag': 'alpha-9'})
    with self.app.db.read() as c:
      audit_row = c.execute(
        "SELECT tool FROM mcp_read_all_audit WHERE principal_id=? AND conversation_id=? AND tool='rest:widget_public'",
        (senator.pid, c_hidden),
      ).fetchone()
    self.assertIsNotNone(audit_row)
    self.assertEqual(audit_row['tool'], 'rest:widget_public')

    # Pure browser Guest granted ONLY p_shared.
    guest = self._make_guest('wpub_guest', project_ids=[p_shared['id']])
    st_g, body_g = guest.call('GET', f'/api/v1/messages/{w_shared}/widget/public?passive=1')
    self.assertEqual(st_g, 200, body_g)
    self.assertEqual(frozenset(body_g.keys()), EXPECTED_PUBLIC_KEYS)
    self.assertEqual(body_g['public']['label'], 'Cluster green')
    self.assertNotIn(sample_ip, body_g['public']['note'])
    self.assertIn('<redacted>', body_g['public']['note'])
    guest_cache = (guest.last_headers.get('Cache-Control') or '').lower()
    self.assertEqual(guest_cache, 'private, no-store')

    # Pure browser Guest anti-oracle parity across missing, plain-shared, plain-hidden, cancelled, and hidden-widget.
    for target in (missing_mid, plain_shared, plain_hidden, w_cancelled, w_hidden):
      self.assertEqual(guest.call('GET', f'/api/v1/messages/{target}/widget/public'), (404, UNAVAILABLE_BODY), target)

    # Joined-Org Guest API token (lyg_ bearer) granted p_shared.
    tok = self.api(o, 'POST', f'admin/guests/{guest.pid}/token/rotate', {}, 201)['token']
    joined = Client(self.base, origin=None)
    joined.token = tok
    st_j, body_j = joined.call('GET', f'/api/v1/messages/{w_shared}/widget/public')
    self.assertEqual(st_j, 200, body_j)
    self.assertEqual(body_j['public']['label'], 'Cluster green')
    self.assertNotIn(sample_ip, body_j['public']['note'])
    joined_404s = [joined.call('GET', f'/api/v1/messages/{t}/widget/public')
                   for t in (missing_mid, plain_shared, plain_hidden, w_cancelled, w_hidden)]
    self.assertTrue(all(st == 404 and b == joined_404s[0][1] for st, b in joined_404s), joined_404s)

    # Revoke Guest grant to p_shared -> immediate 404 anti-oracle on w_shared too.
    self.api(o, 'PATCH', f'admin/guests/{guest.pid}', {'project_ids': [], 'task_ids': []})
    self.assertEqual(guest.call('GET', f'/api/v1/messages/{w_shared}/widget/public'), (404, UNAVAILABLE_BODY))
    self.assertEqual(joined.call('GET', f'/api/v1/messages/{w_shared}/widget/public')[0], 404)

  def test_cancelling_referenced_bar_widget_bumps_atrium_bar_rev(self):
    o = self.o
    ctrl = self.agent(o, 'wpub_bar')
    self._set_role(o, ctrl, 'consul')
    proj = self.api(o, 'POST', 'projects', {'name': 'Bar Ref Proj', 'member_ids': [ctrl.pid]})['project']
    cid = proj['conversation_id']

    host_mid = self._make_widget(o, cid, 'Header Host', mode='static')
    target_mid = self._make_widget(o, cid, 'Target Live', mode='live', controller=ctrl.pid)
    unrelated_mid = self._make_widget(o, cid, 'Unrelated', mode='static')

    doc = {
      'v': 1,
      'frames': [{'text': [{'widget': target_mid, 'field': 'status', 'max': 20, 'fallback': 'offline'}]}],
      'rows': [{'text': 'Target', 'end': [{'widget': target_mid, 'field': 'node.region', 'fallback': 'n/a'}]}],
    }
    res = self.api(o, 'POST', f'atrium/bar/{host_mid}', {'doc': doc})
    rev0 = res['bar']['rev']

    # Cancelling an unrelated widget must NOT bump atrium_bar_rev.
    with self.app.db.tx() as c:
      for m in (unrelated_mid, target_mid):
        c.execute("UPDATE messages SET state='waiting' WHERE id=?", (m,))
        c.execute('DELETE FROM message_deliveries WHERE message_id=?', (m,))
    self.api(o, 'POST', f'messages/{unrelated_mid}/cancel', {'reason': 'cleanup'})
    self.assertEqual(self.api(o, 'GET', 'atrium')['bar']['rev'], rev0)

    # Cancelling the referenced target widget DOES bump atrium_bar_rev so closed-widget tabs refresh live.
    self.api(o, 'POST', f'messages/{target_mid}/cancel', {'reason': 'retired'})
    self.assertGreater(self.api(o, 'GET', 'atrium')['bar']['rev'], rev0)

    # Also verify refs ONLY in rows, ONLY in short, and ONLY in min bump atrium_bar_rev on cancel.
    self.clock.advance(65)
    for variant, make_doc in (
      ('rows_only', lambda t: {'v': 1, 'frames': [{'text': 'Static pill'}],
                               'rows': [{'text': [{'widget': t, 'field': 'status', 'fallback': 'off'}]}]}),
      ('short_only', lambda t: {'v': 1, 'frames': [{'text': 'Full pill',
                                'short': {'text': [{'widget': t, 'field': 'status', 'fallback': 'off'}]}}]}),
      ('min_only', lambda t: {'v': 1, 'frames': [{'text': 'Full pill',
                              'min': {'text': [{'widget': t, 'field': 'status', 'fallback': 'off'}]}}]}),
    ):
      with self.subTest(variant=variant):
        t_mid = self._make_widget(o, cid, f'Target {variant}', mode='live', controller=ctrl.pid)
        res_v = self.api(o, 'PUT', f'atrium/bar/{host_mid}', {'doc': make_doc(t_mid)})
        rev_v = res_v['bar']['rev']
        with self.app.db.tx() as c:
          c.execute("UPDATE messages SET state='waiting' WHERE id=?", (t_mid,))
          c.execute('DELETE FROM message_deliveries WHERE message_id=?', (t_mid,))
        self.api(o, 'POST', f'messages/{t_mid}/cancel', {'reason': 'retired'})
        self.assertGreater(self.api(o, 'GET', 'atrium')['bar']['rev'], rev_v)

  def test_mid_read_membership_revocation_returns_404_not_403(self):
    o = self.o
    member = self.agent(o, 'wpub_race')
    proj = self.api(o, 'POST', 'projects', {'name': 'Race Proj', 'member_ids': [member.pid]})['project']
    cid = proj['conversation_id']
    target_mid = self._make_widget(o, cid, 'Race Target', mode='live', controller=member.pid)
    ask_mid = self._make_widget(o, cid, 'Race Asker', mode='static')

    real_membership = read_scope.membership
    for qs in ('', f'?by={ask_mid}'):
      with self.subTest(qs=qs):
        calls = {'n': 0}

        def fake_membership(app, principal, conv_ids):
          calls['n'] += 1
          if calls['n'] == 1:
            return real_membership(app, principal, conv_ids)
          return ([], list(conv_ids))

        with mock.patch.object(read_scope, 'membership', side_effect=fake_membership):
          st, body = member.call('GET', f'/api/v1/messages/{target_mid}/widget/public{qs}')
        self.assertEqual((st, body), (404, UNAVAILABLE_BODY))
        self.assertGreaterEqual(calls['n'], 2)

  def test_dual_principal_by_intersection_acl_and_confused_deputy_defense(self):
    o = self.o
    member = self.agent(o, 'dp_mem')
    outsider = self.agent(o, 'dp_out')
    revoked_agent = self.agent(o, 'dp_rev')
    senator = self.agent(o, 'dp_sen')
    self._set_role(o, senator, 'senator')

    p_open = self.api(o, 'POST', 'projects', {
      'name': 'Open Chat', 'member_ids': [member.pid, outsider.pid, revoked_agent.pid, senator.pid],
    })['project']
    p_secret = self.api(o, 'POST', 'projects', {
      'name': 'Secret Chat', 'member_ids': [member.pid, revoked_agent.pid],
    })['project']
    c_open = p_open['conversation_id']
    c_secret = p_secret['conversation_id']

    tgt = self._make_widget(o, c_secret, 'Vault Live', mode='live', controller=member.pid)
    self.api(member, 'PATCH', f'messages/{tgt}/widget', {
      'expected_rev': 1, 'public': {'secret_code': 'vault-9001'},
    })

    # Authorized asking widgets in c_open: Owner, member (in c_secret), and Senator (org read-all).
    ask_owner = self._make_widget(o, c_open, 'Owner Widget', mode='static')
    ask_member = self._make_widget(member, c_open, 'Member Widget', mode='static')
    ask_senator = self._make_widget(senator, c_open, 'Senator Widget', mode='static')
    ask_revoked = self._make_widget(revoked_agent, c_open, 'Revoked Widget', mode='static')

    # Confused-deputy asking widgets in c_open involving non-member ordinary agent `outsider`:
    ask_out_static = self._make_widget(outsider, c_open, 'Outsider Static', mode='static')
    ask_out_live = self._make_widget(outsider, c_open, 'Outsider Live', mode='live', controller=outsider.pid)
    ask_owner_out_ctrl = self._make_widget(o, c_open, 'Owner Code Outsider Ctrl', mode='live', controller=outsider.pid)
    ask_owner_out_ed = self._make_widget(o, c_open, 'Owner Code Outsider Editor', mode='live', controller=member.pid)
    self.api(o, 'PUT', f'messages/{ask_owner_out_ed}/widget/collaborators', {
      'everyone': False,
      'collaborators': [{'principal_id': outsider.pid, 'effect': 'allow', 'scope': 'state'}],
    })
    self.api(outsider, 'PATCH', f'messages/{ask_owner_out_ed}/widget', {
      'expected_rev': 1, 'public': {'touched': True},
    })

    # Bot-edited asking widgets: authorized controller succeeds, unauthorized controller fails closed.
    self.clock.advance(65)
    ask_bot_ok = self._make_widget(member, c_open, 'Bot Ok Live', mode='live', controller=member.pid)
    bot_ok = self.api(member, 'POST', f'messages/{ask_bot_ok}/widget/bot', {
      'label': 'OkBot', 'scopes': ['write_public'],
    }, 201)['token']
    bc_ok = Client(self.base, origin=None)
    bc_ok.token = bot_ok
    self.api(bc_ok, 'PATCH', f'messages/{ask_bot_ok}/widget', {
      'expected_rev': 1, 'public': {'tick': 1},
    })

    ask_bot_bad = self._make_widget(o, c_open, 'Bot Bad Live', mode='live', controller=outsider.pid)
    bot_bad = self.api(outsider, 'POST', f'messages/{ask_bot_bad}/widget/bot', {
      'label': 'BadBot', 'scopes': ['write_public'],
    }, 201)['token']
    bc_bad = Client(self.base, origin=None)
    bc_bad.token = bot_bad
    self.api(bc_bad, 'PATCH', f'messages/{ask_bot_bad}/widget', {
      'expected_rev': 1, 'public': {'tick': 1},
    })

    # Corrupted/static bot-edited widget with no controller MUST fail closed (404).
    ask_bot_no_ctrl = self._make_widget(o, c_open, 'Bot No Ctrl', mode='static')
    with self.app.db.tx() as c:
      c.execute("UPDATE widget_states SET last_edited_by_kind='bot', last_edited_by_principal_id=NULL WHERE message_id=?",
                (ask_bot_no_ctrl,))

    # Guest-authored asking widget in c_open.
    guest = self._make_guest('dp_guest', project_ids=[p_open['id']])
    ask_guest = self._make_widget(guest, c_open, 'Guest Asking', mode='static')

    # Cancelled asking widget and plain text message in c_open.
    ask_cancelled = self._make_widget(o, c_open, 'Cancelled Asker', mode='static')
    with self.app.db.tx() as c:
      c.execute("UPDATE messages SET state='waiting' WHERE id=?", (ask_cancelled,))
      c.execute('DELETE FROM message_deliveries WHERE message_id=?', (ask_cancelled,))
    self.api(o, 'POST', f'messages/{ask_cancelled}/cancel', {'reason': 'gone'})
    plain_open = self.api(o, 'POST', f'conversations/{c_open}/messages', {'body': 'Not a widget'})['message']['id']

    # 1. Authorized asking widgets succeed for Owner.
    for mid_ok in (ask_owner, ask_member, ask_senator, ask_revoked, ask_bot_ok):
      st, body = o.call('GET', f'/api/v1/messages/{tgt}/widget/public?by={mid_ok}')
      self.assertEqual(st, 200, (mid_ok, body))
      self.assertEqual(body['public'], {'secret_code': 'vault-9001'})

    # 2. All confused-deputy / unauthorized / Guest-authored / invalid `by` cases return identical 404 anti-oracle!
    for mid_bad in (ask_out_static, ask_out_live, ask_owner_out_ctrl, ask_owner_out_ed, ask_bot_bad,
                    ask_bot_no_ctrl, ask_guest, ask_cancelled, plain_open, 999991, 0, 9999999999999999999):
      self.assertEqual(o.call('GET', f'/api/v1/messages/{tgt}/widget/public?by={mid_bad}'),
                       (404, UNAVAILABLE_BODY), mid_bad)

    # 3. Owner patching state of `ask_out_live` (overwriting last_edited_by to Owner) MUST NOT bypass code author check!
    self.api(o, 'PATCH', f'messages/{ask_out_live}/widget', {'expected_rev': 1, 'public': {'owner_touched': True}})
    self.assertEqual(o.call('GET', f'/api/v1/messages/{tgt}/widget/public?by={ask_out_live}'),
                     (404, UNAVAILABLE_BODY))

    # 4. Revoking a previously-authorized agent immediately blocks `?by=` reads from their widget.
    self.api(o, 'POST', f'admin/principals/{revoked_agent.pid}/revoke', {})
    self.assertEqual(o.call('GET', f'/api/v1/messages/{tgt}/widget/public?by={ask_revoked}'),
                     (404, UNAVAILABLE_BODY))

    # 5. Pure Guest: Owner-authored `ask_owner` still enforces Guest viewer ACL (404 on ungranted c_secret, 200 after grant).
    self.assertEqual(guest.call('GET', f'/api/v1/messages/{tgt}/widget/public?by={ask_owner}'),
                     (404, UNAVAILABLE_BODY))
    self.api(o, 'PATCH', f'admin/guests/{guest.pid}', {'project_ids': [p_open['id'], p_secret['id']], 'task_ids': []})
    st_g_ok, body_g_ok = guest.call('GET', f'/api/v1/messages/{tgt}/widget/public?by={ask_owner}')
    self.assertEqual(st_g_ok, 200, body_g_ok)
    self.assertEqual(body_g_ok['public'], {'secret_code': 'vault-9001'})
    # Even with grant to c_secret, Guest cannot use Guest-authored `ask_guest` or non-member `ask_out_static`.
    self.assertEqual(guest.call('GET', f'/api/v1/messages/{tgt}/widget/public?by={ask_guest}'),
                     (404, UNAVAILABLE_BODY))
    self.assertEqual(guest.call('GET', f'/api/v1/messages/{tgt}/widget/public?by={ask_out_static}'),
                     (404, UNAVAILABLE_BODY))

    # 6. Senator-authored widget CANNOT read a human_dm widget where Senator is not a member.
    self.clock.advance(65)
    dm_conv = self.api(o, 'POST', 'messages', {'to': 'dp_guest', 'body': 'private dm'})['message']['conversation_id']
    dm_tgt = self._make_widget(o, dm_conv, 'Human DM Widget', mode='static')
    self.assertEqual(o.call('GET', f'/api/v1/messages/{dm_tgt}/widget/public?by={ask_owner}')[0], 200)
    self.assertEqual(o.call('GET', f'/api/v1/messages/{dm_tgt}/widget/public?by={ask_senator}'),
                     (404, UNAVAILABLE_BODY))


  def _ask(self, viewer, target, by):
    return viewer.call('GET', f'/api/v1/messages/{target}/widget/public?by={by}')[0]

  def _edit(self, actor, mid, **data):
    self.clock.advance(65)
    rev = self.app.db.one('SELECT rev FROM widget_states WHERE message_id=?', (mid,))[0]
    return self.api(actor, 'PATCH', f'messages/{mid}/widget', {'expected_rev': rev, **data})

  def _copy(self, actor, src, cid, **data):
    self.clock.advance(65)
    return self.api(actor, 'POST', f'conversations/{cid}/widgets', {'link_widget_message_id': src, **data}, 201)['message']['id']

  def test_a_copy_reads_only_what_the_writer_of_its_code_may_read(self):
    """Placing a copy, or touching it, never lends rights to the code of somebody who is not in the target's chat."""
    o = self.o
    writer, insider = self.agent(o, 'cp_writer'), self.agent(o, 'cp_insider')
    senator = self.agent(o, 'cp_sen')
    self._set_role(o, senator, 'senator')
    home, second, third, secret = (
      self.api(o, 'POST', 'projects', {'name': name, 'member_ids': [p.pid for p in people]})['project']['conversation_id']
      for name, people in (('Copy Home', (writer, senator)), ('Copy Second', (writer, senator)),
                           ('Copy Third', (insider, senator)), ('Copy Secret', (insider,))))
    tgt = self._make_widget(o, secret, 'Copy Target', mode='live', controller=insider.pid)

    src = self._make_widget(writer, home, 'Shared Source', mode='static', html='<b>one</b>')
    live = self._make_widget(writer, home, 'Shared Live', mode='live', html='<b>live one</b>', controller=writer.pid)
    by_owner, by_senator = self._copy(o, src, second), self._copy(senator, src, third)
    by_live = self._copy(senator, live, third, controller_principal_id=insider.pid)
    copies = (by_owner, by_senator, by_live)
    self.assertEqual([self._ask(o, tgt, m) for m in (src, live) + copies], [404] * 5)

    # New code from the writer reaches every copy. A later title change or bot update does not make it anybody else's.
    self._edit(writer, src, html='<b>two</b>')
    self._edit(writer, live, html='<b>live two</b>')
    self._edit(senator, by_owner, title='Nicer title')
    token = self.api(insider, 'POST', f'messages/{by_live}/widget/bot', {'label': 'Tick', 'scopes': ['write_public']}, 201)['token']
    bot = Client(self.base, origin=None)
    bot.token = token
    self._edit(bot, by_live, public={'tick': 1})
    self.assertEqual([self._ask(o, tgt, m) for m in copies], [404] * 3)

    # A detached copy still runs the writer's code.
    self.api(o, 'POST', f'messages/{by_owner}/widget/code', {'op': 'detach'})
    self.assertEqual(self._ask(o, tgt, by_owner), 404)
    # So does a copy of that detached copy, and one whose original went its own way before anybody published.
    again = self._copy(senator, by_owner, third)
    left = self._make_widget(writer, home, 'Leaves', mode='static', html='<b>first</b>')
    behind = self._copy(o, left, second)
    self._edit(o, left, html='<b>of the owner</b>', code_scope='this')
    self.assertEqual([self._ask(o, tgt, m) for m in (again, behind, left)], [404, 404, 200])

    # Code that an entitled person posts for all copies, or for one, reads the target.
    self._edit(senator, src, html='<b>three</b>')
    self.assertEqual([self._ask(o, tgt, m) for m in (src, by_senator, by_owner)], [200, 200, 404])
    self._edit(o, by_owner, html='<b>own code</b>')
    self.assertEqual(self._ask(o, tgt, by_owner), 200)
    # A copy of an entitled person's widget keeps working, wherever it is placed and whoever places it.
    good = self._make_widget(insider, third, 'Good Source', mode='static', html='<b>good</b>')
    self.assertEqual(self._ask(o, tgt, self._copy(senator, good, home)), 200)

  def test_a_remote_senator_lends_read_all_only_while_the_owner_switched_it_on(self):
    o = self.o
    seat, member = self.agent(o, 'rs_seat'), self.agent(o, 'rs_mem')
    self._set_role(o, seat, 'senator')
    with self.app.db.tx() as c:
      c.execute("UPDATE presence SET connector='mcp' WHERE principal_id=?", (seat.pid,))
    home, secret = (self.api(o, 'POST', 'projects', {'name': n, 'member_ids': [p.pid]})['project']['conversation_id']
                    for n, p in (('Seat Home', seat), ('Seat Secret', member)))
    tgt = self._make_widget(o, secret, 'Seat Target', mode='live', controller=member.pid)
    here = self._make_widget(o, home, 'Seat Neighbour', mode='static')
    ask = self._make_widget(seat, home, 'Seat Widget', mode='static')
    got = []
    for on in (False, True, False):
      self.api(o, 'PATCH', f'admin/principals/{seat.pid}', {'mcp_read_all': on})
      got.append((self._ask(o, tgt, ask), self._ask(o, here, ask)))
    self.assertEqual(got, [(404, 200), (200, 200), (404, 200)])


class AtriumBarLiveWidgetPieceTests(RuleTests):
  def test_python_validation_and_prototype_pollution_rejection(self):
    good = check_line({
      'v': 1,
      'frames': [{
        'text': [{'widget': 42, 'field': 'a.b.c.d', 'max': 12, 'fallback': ' \u202eN/A '}],
        'min': {'text': [{'widget': 42, 'field': 'count'}]},
      }],
      'rows': [{'lead': 'Status', 'text': [{'widget': 42, 'field': 'host_1.up-time', 'fallback': 'down'}]}],
    })
    self.assertEqual(good['frames'][0]['text'][0], {'widget': 42, 'field': 'a.b.c.d', 'max': 12, 'fallback': 'N/A'})
    self.assertEqual(good['frames'][0]['min']['text'][0], {'widget': 42, 'field': 'count'})

    bad_pieces = [
      {'widget': 42, 'field': '__proto__'},
      {'widget': 42, 'field': 'a.__proto__.b'},
      {'widget': 42, 'field': 'constructor'},
      {'widget': 42, 'field': 'a.constructor.b'},
      {'widget': 42, 'field': 'prototype'},
      {'widget': 42, 'field': 'a.b.c.d.e'},
      {'widget': 42, 'field': ''},
      {'widget': 42, 'field': '.a'},
      {'widget': 42, 'field': 'a.'},
      {'widget': 42, 'field': 'a..b'},
      {'widget': 42, 'field': 'a[0]'},
      {'widget': 42, 'field': 'a/b'},
      {'widget': 0, 'field': 'ok'},
      {'widget': -5, 'field': 'ok'},
      {'widget': True, 'field': 'ok'},
      {'widget': '42', 'field': 'ok'},
      {'widget': 42, 'field': 'ok', 'max': 0},
      {'widget': 42, 'field': 'ok', 'max': 81},
      {'widget': 42, 'field': 'ok', 'extra': 1},
    ]
    self.assertEqual(BAR_MAX_WIDGET_REFS, 8)
    for piece in bad_pieces:
      with self.subTest(piece=piece):
        with self.assertRaises(ApiError) as cm:
          check_line({'v': 1, 'frames': [{'text': [piece]}]})
        self.assertEqual(cm.exception.code, 'bad_line')

  def test_js_live_widget_piece_evaluation_and_runtime_guards(self):
    now = 1798095725400
    got = self.browser(r"""
  const lookup = {
    42: {
      status: '  \u202eAll\t\ngreen  ',
      deep: { l2: { l3: { val: '😀😁😂😃😄' } } },
      count: 17,
      ratio: 0.75,
      ok: true,
      off: false,
      badNum: NaN,
      infNum: Infinity,
      nested: { x: 1 },
      list: [1, 2],
      nil: null,
      blank: '   \u200b  ',
    },
  };
  const fnLookup = (id) => lookup[id] || null;
  done({
    clean: line.say([{ widget: 42, field: 'status', fallback: 'err' }], %d, false, fnLookup),
    truncEmoji: line.say([{ widget: 42, field: 'deep.l2.l3.val', max: 3, fallback: 'err' }], %d, false, lookup),
    num: line.say([{ widget: 42, field: 'count' }], %d, false, fnLookup),
    flt: line.say([{ widget: 42, field: 'ratio' }], %d, false, fnLookup),
    boolT: line.say([{ widget: 42, field: 'ok' }], %d, false, fnLookup),
    boolF: line.say([{ widget: 42, field: 'off' }], %d, false, fnLookup),
    nanFallback: line.say([{ widget: 42, field: 'badNum', fallback: '--' }], %d, false, fnLookup),
    infFallback: line.say([{ widget: 42, field: 'infNum', fallback: '--' }], %d, false, fnLookup),
    objFallback: line.say([{ widget: 42, field: 'nested', fallback: 'obj' }], %d, false, fnLookup),
    arrFallback: line.say([{ widget: 42, field: 'list', fallback: 'arr' }], %d, false, fnLookup),
    nullFallback: line.say([{ widget: 42, field: 'nil', fallback: 'nil' }], %d, false, fnLookup),
    blankFallback: line.say([{ widget: 42, field: 'blank', fallback: 'empty' }], %d, false, fnLookup),
    missingWidget: line.say([{ widget: 99, field: 'status', fallback: 'offline' }], %d, false, fnLookup),
    missingNoFallback: line.say([{ widget: 99, field: 'status' }], %d, false, fnLookup),
    protoToString: line.say([{ widget: 42, field: 'toString', fallback: 'safe' }], %d, false, fnLookup),
    protoHasOwn: line.say([{ widget: 42, field: 'deep.hasOwnProperty', fallback: 'safe' }], %d, false, fnLookup),
    protoKeyDirect: line.say([{ widget: 42, field: '__proto__', fallback: 'safe' }], %d, false, fnLookup),
  });""" % ((now,) * 17))
    self.assertEqual(got, {
      'clean': 'All green',
      'truncEmoji': '😀😁😂',
      'num': '17',
      'flt': '0.75',
      'boolT': 'true',
      'boolF': 'false',
      'nanFallback': '--',
      'infFallback': '--',
      'objFallback': 'obj',
      'arrFallback': 'arr',
      'nullFallback': 'nil',
      'blankFallback': 'empty',
      'missingWidget': 'offline',
      'missingNoFallback': '',
      'protoToString': 'safe',
      'protoHasOwn': 'safe',
      'protoKeyDirect': 'safe',
    })


if __name__ == '__main__':
  unittest.main()
