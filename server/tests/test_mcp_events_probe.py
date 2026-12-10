"""MCP Events capture log: record what a client sends to the events methods (only constants, protocol field names
and bounded numbers kept: no secret, callback path, host or other string), whatever the real handler then answers."""
import base64
import json
import sys
import unittest
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent
ROOT = TESTS_DIR.parent
for _p in (str(ROOT), str(TESTS_DIR)):
  if _p not in sys.path:
    sys.path.insert(0, _p)

import test_mcp as _tm  # noqa: E402

PUBLIC_URL = _tm.PUBLIC_URL
SECRET = 'whsec_' + base64.b64encode(b'k' * 32).decode()
CALLBACK = 'https://callback.example.test/mcp-events/callback_SECRETPATH_123?x=1'


class McpEventsProbeTests(unittest.TestCase):
  _boot = _tm.McpPhase1Tests._boot
  _http = _tm.McpPhase1Tests._http
  _json_req = _tm.McpPhase1Tests._json_req
  _login_owner = _tm.McpPhase1Tests._login_owner
  _dcr_to_token = _tm.McpPhase1Tests._dcr_to_token
  _rpc = _tm.McpPhase1Tests._rpc

  def setUp(self):
    _d, self.settings, self.clock, self.app, self.base = self._boot()
    self.jar, _ = self._login_owner(self.base, self.settings)
    _cid, tok, self.seat = self._dcr_to_token(self.base, self.app, self.settings, owner_jar=self.jar,
                                              display_name='Dot Seat', handle='dot')
    self.tok = tok['access_token']

  def _call(self, method, params=None, rpc_id=1):
    payload = {'jsonrpc': '2.0', 'id': rpc_id, 'method': method}
    if params is not None:
      payload['params'] = params
    st, _rh, data = self._rpc(self.base, self.tok, payload)
    self.assertEqual(st, 200, data)
    return data

  def test_initialize_advertises_events_and_list_returns_the_dm_event(self):
    init = self._call('initialize', {'protocolVersion': '2025-03-26', 'capabilities': {},
                                     'clientInfo': {'name': 'dot', 'version': '1'}})
    caps = init['result']['capabilities']
    self.assertEqual(caps['events'], {})
    self.assertIn('tools', caps)
    events = self._call('events/list')['result']['events']
    self.assertEqual([e['name'] for e in events], ['lyra.dm.received', 'lyra.mention.received'])
    ev = events[0]
    self.assertEqual(ev['delivery'], ['webhook'])
    self.assertEqual(sorted(ev['payloadSchema']['properties']), ['coalesced_count', 'conversation_id', 'message_id'])
    self.assertNotIn('body', json.dumps(ev['payloadSchema']))        # ids only, never message text

  def test_subscribe_attempt_is_recorded_without_the_secret(self):
    res = self._call('events/subscribe', {
      'name': 'lyra.dm.received', 'arguments': {'conversation_id': 7},
      'delivery': {'mode': 'webhook', 'url': CALLBACK, 'secret': SECRET}, 'cursor': None})
    self.assertEqual(res['error']['code'], -32602)           # conversation 7 is not this seat's chat: refused, recorded
    self.assertNotIn('result', res)
    st, view = self._json_req(self.base, 'GET', '/api/v1/admin/mcp-events-probe',
                              headers={'Origin': PUBLIC_URL}, jar=self.jar)[::2]
    self.assertEqual(st, 200, view)
    cap = view['captures'][-1]
    self.assertEqual((cap['method'], cap['handle']), ('events/subscribe', 'dot'))
    dumped = json.dumps(view)
    self.assertNotIn(SECRET, dumped)
    self.assertNotIn(base64.b64encode(b'k' * 32).decode(), dumped)
    self.assertNotIn('SECRETPATH', dumped)                           # the callback path is never kept
    self.assertNotIn('path_head', dumped)
    delivery = cap['request']['delivery']
    self.assertEqual(delivery['mode'], 'webhook')
    self.assertEqual(delivery['secret'], {'prefix_ok': True, 'decoded_bytes': 32})
    self.assertEqual(delivery['url']['scheme'], 'https')
    self.assertEqual(sorted(delivery['url']['host']), ['host_id', 'labels', 'len', 'type'])   # which host stays out
    self.assertNotIn('callback.example', dumped)
    self.assertTrue(delivery['url']['has_query'])
    self.assertEqual(cap['request']['arguments'], {'keys': {'known': ['conversation_id'], 'unknown': 0,
                                                            'unknown_lens': []}, 'conversation_id': 7})
    self.assertEqual(delivery['url']['path_len'], len('/mcp-events/callback_SECRETPATH_123'))

  def _captures(self):
    st, view = self._json_req(self.base, 'GET', '/api/v1/admin/mcp-events-probe',
                              headers={'Origin': PUBLIC_URL}, jar=self.jar)[::2]
    self.assertEqual(st, 200, view)
    return view['captures']

  def test_no_client_string_reaches_the_capture(self):
    """A secret hidden in any field, key or short callback path must not come back through the Owner page."""
    b64 = base64.b64encode(b'k' * 32).decode()
    self._call('events/subscribe', {
      'name': SECRET, 'cursor': SECRET, 'ttlMs': 5000, 'maxAgeMs': 'x' + SECRET, SECRET: 1, 'extra': SECRET,
      'arguments': {'conversation_id': 7, 'token': SECRET, SECRET: SECRET},
      'delivery': {'mode': SECRET, 'url': 'https://callback.example.test/' + SECRET, 'secret': SECRET, 'note': SECRET,
                   'k' * 40 + SECRET: 1}})
    self._call('events/subscribe', {'name': 'lyra.dm.received', 'arguments': {'conversation_id': 3},
                                    'delivery': {'mode': 'webhook', 'url': 'https://h.example.test/s3cr3t',
                                                 'secret': SECRET}})
    caps = self._captures()
    dumped = json.dumps(caps)
    for leak in (SECRET, b64, 'SECRETPATH', 's3cr3t', 'plain'):
      self.assertNotIn(leak, dumped)
    first = caps[-2]['request']
    self.assertEqual(first['name'], {'type': 'str', 'len': len(SECRET)})
    self.assertEqual(first['cursor'], {'type': 'str', 'len': len(SECRET)})
    self.assertEqual(first['maxAgeMs'], {'type': 'str', 'len': len(SECRET) + 1})
    self.assertEqual(first['ttlMs'], 5000)
    self.assertEqual(first['delivery']['mode'], {'type': 'str', 'len': len(SECRET)})
    self.assertEqual(first['delivery']['keys'], {'known': ['mode', 'secret', 'url'], 'unknown': 2,
                                                 'unknown_lens': [4, 40 + len(SECRET)]})
    self.assertEqual(first['arguments']['keys'], {'known': ['conversation_id'], 'unknown': 2,
                                                  'unknown_lens': [5, len(SECRET)]})
    self.assertEqual(first['keys'], {'known': ['arguments', 'cursor', 'delivery', 'maxAgeMs', 'name', 'ttlMs'],
                                     'unknown': 2, 'unknown_lens': [5, len(SECRET)]})
    second = caps[-1]['request']
    self.assertEqual((second['name'], second['delivery']['mode']), ('lyra.dm.received', 'webhook'))
    self.assertEqual(second['delivery']['url']['path_len'], len('/s3cr3t'))
    self.assertEqual(second['delivery']['url']['path_segments'], 1)

  def test_unexpected_shapes_are_summarised_not_copied(self):
    self._call('events/subscribe', {'name': 7, 'arguments': ['a', SECRET], 'cursor': {'a': SECRET},
                                    'ttlMs': True, 'maxAgeMs': 1.5,
                                    'delivery': {'mode': 5, 'url': 12, 'secret': 12345}})
    self._call('events/subscribe', {'delivery': 'x' + SECRET})
    self._call('events/subscribe', {'arguments': {'conversation_id': 'x' + SECRET},
                                    'delivery': {'url': 'http://[::1:99999/' + SECRET}})
    caps = self._captures()
    self.assertNotIn(SECRET, json.dumps(caps))
    shaped = caps[-3]['request']
    self.assertEqual((shaped['name'], shaped['arguments'], shaped['cursor']),
                     ('int', {'type': 'list', 'n': 2}, {'type': 'dict', 'n': 1}))
    self.assertEqual((shaped['ttlMs'], shaped['maxAgeMs']), ('bool', 'float'))
    self.assertEqual(shaped['delivery'], {'keys': {'known': ['mode', 'secret', 'url'], 'unknown': 0,
                                                   'unknown_lens': []},
                                          'mode': 'int', 'url': 'int', 'secret': 'int'})
    self.assertEqual(caps[-2]['request']['delivery'], {'type': 'str', 'len': len(SECRET) + 1})
    last = caps[-1]['request']
    self.assertEqual(last['arguments']['conversation_id'], {'type': 'str', 'len': len(SECRET) + 1})
    self.assertEqual(last['delivery']['url'], {'parse_error': True, 'len': len('http://[::1:99999/' + SECRET)})

  def test_unpaired_surrogates_do_not_break_the_owner_page(self):
    """json.loads accepts an escaped lone surrogate; the page's UTF-8 encoder does not."""
    bad = '\ud800'
    self._call('events/subscribe', {
      'name': bad, 'cursor': bad, bad: bad, 'arguments': {bad: bad, 'conversation_id': bad},
      'delivery': {'mode': bad, 'url': 'https://' + bad + '.example.test/' + bad, 'secret': 'whsec_' + bad, bad: bad}})
    caps = self._captures()
    self.assertEqual(caps[-1]['method'], 'events/subscribe')
    raw = json.dumps(self.app.mcp_events_probe_view(), ensure_ascii=False).encode('utf-8')   # what the server sends
    self.assertNotIn(b'\xed\xa0\x80', raw)
    self.assertEqual(caps[-1]['request']['delivery']['secret'], {'prefix_ok': True, 'decoded_bytes': 'invalid_base64'})
    host = caps[-1]['request']['delivery']['url']['host']
    self.assertEqual((host['type'], host['len']), ('str', len(bad + '.example.test')))

  def test_hosts_and_unknown_keys_are_summarised_not_named(self):
    """A routing token in a subdomain and a secret reused as a key name must not survive as literal text."""
    plain = 'plainsigningsecret'
    for url in ('https://tok-abc123xyz.callback.example.test/p', 'https://tok-abc123xyz.callback.example.test/q',
                'https://other.example.test/p', 'https://tok-abc123xyz.chatgpt.com/p', 'https://openai.com/p',
                'https://192.0.2.5:8443/p', 'https://[::1]/p', 'https://8.8.8.8/p'):
      self._call('events/subscribe', {'name': 'lyra.dm.received', plain: 1,
                                      'arguments': {'conversation_id': 7, plain: plain},
                                      'delivery': {'mode': 'webhook', 'url': url, plain: plain, 'secret': SECRET}})
    caps = self._captures()
    dumped = json.dumps(caps)
    for leak in ('tok-abc123xyz', plain, 'callback.example', 'other.example', '8.8.8.8', '192.0.2.5'):
      self.assertNotIn(leak, dumped)
    hosts = [c['request']['delivery']['url']['host'] for c in caps[-8:]]
    self.assertEqual(hosts[0]['host_id'], hosts[1]['host_id'])               # same host compares equal
    self.assertNotEqual(hosts[0]['host_id'], hosts[2]['host_id'])
    self.assertEqual(hosts[0], {'type': 'str', 'len': len('tok-abc123xyz.callback.example.test'), 'labels': 4,
                                'host_id': hosts[0]['host_id']})
    self.assertEqual(hosts[3], {'domain': 'chatgpt.com', 'subdomain_labels': 1, 'subdomain_len': len('tok-abc123xyz')})
    self.assertEqual(hosts[4], {'domain': 'openai.com', 'subdomain_labels': 0})
    self.assertEqual(hosts[5:], [{'ip': 'private', 'v': 4}, {'ip': 'loopback', 'v': 6}, {'ip': 'public', 'v': 4}])
    req = caps[-1]['request']
    self.assertEqual(req['keys'], {'known': ['arguments', 'delivery', 'name'], 'unknown': 1,
                                   'unknown_lens': [len(plain)]})
    self.assertEqual(req['arguments']['keys'], {'known': ['conversation_id'], 'unknown': 1,
                                                'unknown_lens': [len(plain)]})
    self.assertEqual(req['delivery']['keys'], {'known': ['mode', 'secret', 'url'], 'unknown': 1,
                                               'unknown_lens': [len(plain)]})

  def test_bad_secret_shapes_are_reported_not_stored(self):
    self._call('events/subscribe', {'name': 'lyra.dm.received',
                                    'delivery': {'mode': 'webhook', 'url': CALLBACK, 'secret': 'plain-secret-value'}})
    self._call('events/subscribe', {'name': 'lyra.dm.received',
                                    'delivery': {'mode': 'webhook', 'url': CALLBACK, 'secret': 'whsec_!!!'}})
    view = self._json_req(self.base, 'GET', '/api/v1/admin/mcp-events-probe',
                          headers={'Origin': PUBLIC_URL}, jar=self.jar)[2]
    secrets = [c['request']['delivery']['secret'] for c in view['captures']]
    self.assertEqual(secrets[-2:], [{'prefix_ok': False, 'decoded_bytes': None},
                                    {'prefix_ok': True, 'decoded_bytes': 'invalid_base64'}])
    self.assertNotIn('plain-secret-value', json.dumps(view))

  def test_unsubscribe_is_idempotent_and_the_log_is_owner_only_and_bounded(self):
    self.assertEqual(self._call('events/unsubscribe', {
      'name': 'lyra.dm.received', 'arguments': {'conversation_id': 7},
      'delivery': {'mode': 'webhook', 'url': CALLBACK}})['result'], {})
    for i in range(60):
      self._call('events/list', rpc_id=100 + i)
    self.assertEqual(len(self.app.mcp_events_probe_view()['captures']), 50)
    st, _rh, _data = self._json_req(self.base, 'GET', '/api/v1/admin/mcp-events-probe',
                                    headers={'Authorization': f'Bearer {self.tok}'})
    self.assertIn(st, (401, 403))


if __name__ == '__main__':
  unittest.main()
