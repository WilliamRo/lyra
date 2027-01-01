"""Task #391 Part 1 backend, security, schema v58, downgrade_v57, backup/restore & real-Pillow tests."""

from contextlib import closing, redirect_stderr, redirect_stdout
import hashlib
import io
import json
import os
from pathlib import Path
import sqlite3
import stat
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

TESTS = Path(__file__).resolve().parent
for p in (TESTS, TESTS.parent):
  if str(p) not in sys.path:
    sys.path.insert(0, str(p))

from lyra_server import atrium as atrium_mod  # noqa: E402
from lyra_server import backup  # noqa: E402
from lyra_server.core import Lyra  # noqa: E402
from lyra_server.db import Database, SCHEMA_VERSION  # noqa: E402
from lyra_server.events import ApiError  # noqa: E402
from schema_fixtures import as_v57  # noqa: E402
from test_billing import load_script  # noqa: E402
from test_guest_federation_b1 import _GuestFederationBase  # noqa: E402
from test_server import Client  # noqa: E402
from test_task365_guest_matrix import _signup_grants  # noqa: E402


def _has_real_pillow_webp():
  try:
    import PIL
    from PIL import features
  except ImportError:
    return False
  return atrium_mod._parse_pil_version(getattr(PIL, '__version__', '')) >= (10, 0, 1) and bool(features.check('webp'))


def _fake_webp(tag=b'a', *, size=100):
  """Deterministic WebP-header bytes for stubbed-sanitizer backend tests."""
  seed = b'RIFF' + (size - 8).to_bytes(4, 'little') + b'WEBP' + b'VP8 ' + hashlib.sha256(tag).digest()
  if len(seed) < size:
    seed += (tag * ((size - len(seed)) // len(tag) + 1))[:size - len(seed)]
  return seed[:size]


def _fake_png(tag=b'p'):
  return b'\x89PNG\r\n\x1a\n' + tag


class _IconBase(_GuestFederationBase):
  def _set_role(self, owner, agent, role):
    if role == 'consul':
      self.api(owner, 'POST', 'senate/consuls', {'principal_id': agent.pid})
    elif role == 'senator':
      self.api(owner, 'POST', 'senate/senators', {'principal_id': agent.pid})
    else:
      self.api(owner, 'DELETE', f'senate/senators/{agent.pid}')

  def _raw_get(self, client, path):
    import urllib.error
    import urllib.request
    hdrs = {}
    if getattr(client, 'token', None):
      hdrs['Authorization'] = f'Bearer {client.token}'
    req = urllib.request.Request(self.base + path, headers=hdrs, method='GET')
    try:
      with client.opener.open(req, timeout=30) as resp:
        return resp.status, resp.read(), resp.headers
    except urllib.error.HTTPError as exc:
      return exc.code, exc.read(), exc.headers

  def _make_widget(self, sender, cid, title='Icon Test Widget', *, mode='static', controller=None):
    payload = {
      'html': f'<b>{title}</b>',
      'title': title,
      'mode': mode,
      'public': {},
      'body': title,
      'summary': 'Ready',
    }
    if mode == 'live' and controller is not None:
      payload['controller_principal_id'] = controller
    return self.api(sender, 'POST', f'conversations/{cid}/widgets', payload, 201)['message']['id']

  def _upload_stub(self, client, tag=b'one', *, fit='cover', name=None, filename=None, mime='image/png', size=128):
    out = _fake_webp(tag, size=size)
    sha = hashlib.sha256(out).hexdigest()
    path = '/api/v1/atrium/icons'
    if name is not None:
      from urllib.parse import quote
      path += '?name=' + quote(name, safe='')
    hdrs = {'Content-Type': mime}
    if filename is not None:
      from urllib.parse import quote
      hdrs['X-Filename'] = quote(filename, safe='')
    with mock.patch.object(atrium_mod, 'sanitize_atrium_icon', return_value=(out, sha, fit, 256, 256)):
      return client.call('POST', path, _fake_png(tag), hdrs)

  def _mcp_atrium(self, agent, arguments):
    st, rpc = agent.call('POST', '/mcp', {
      'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call',
      'params': {'name': 'atrium', 'arguments': arguments},
    })
    self.assertEqual(st, 200, rpc)
    res = rpc['result']
    sc = res['structuredContent']
    return ('err' if res.get('isError') else 'ok'), sc


class Task391MissingPillowTests(_IconBase):
  def test_missing_or_old_pillow_fails_closed_503_no_file(self):
    self.clock.advance(3601)
    o = self.owner()
    with mock.patch.dict(sys.modules, {'PIL': None}):
      st, err = o.call('POST', '/api/v1/atrium/icons', _fake_png(b'nopil'), {'Content-Type': 'image/png'})
    self.assertEqual(st, 503)
    self.assertEqual(err['error'], 'image_processing_unavailable')
    self.assertFalse(self.settings.atrium_icons_path.exists())

    fake_pil = type('FakePIL', (), {'__version__': '10.0.0'})()
    fake_img = type('FakeImg', (), {})()
    fake_ops = type('FakeOps', (), {})()
    fake_feat = type('FakeFeat', (), {'check': staticmethod(lambda _k: True)})()
    with mock.patch.dict(sys.modules, {
      'PIL': fake_pil, 'PIL.Image': fake_img, 'PIL.ImageOps': fake_ops, 'PIL.features': fake_feat,
    }):
      st2, err2 = o.call('POST', '/api/v1/atrium/icons', _fake_png(b'oldpil'), {'Content-Type': 'image/png'})
    self.assertEqual(st2, 503)
    self.assertEqual(err2['error'], 'image_processing_unavailable')

class Task391UploadAndServingTests(_IconBase):
  def test_upload_dedupe_quotas_rate_limits_and_default_naming(self):
    self.clock.advance(3601)
    o = self.owner()
    sen1 = self.agent(o, 'ic_sen1')
    sen2 = self.agent(o, 'ic_sen2')
    con = self.agent(o, 'ic_con')
    self._set_role(o, sen1, 'senator')
    self._set_role(o, sen2, 'senator')
    self._set_role(o, con, 'consul')

    # Raw payload > max_upload_bytes rejected 413 icon_too_large before decode.
    old_up_max = self.settings.atrium_icon_max_upload_bytes
    try:
      self.settings.atrium_icon_max_upload_bytes = 1024
      big = b'\x89PNG\r\n\x1a\n' + b'0' * 1025
      st, err = o.call('POST', '/api/v1/atrium/icons', big, {'Content-Type': 'image/png'})
      self.assertEqual(st, 413)
      self.assertEqual(err['error'], 'icon_too_large')
    finally:
      self.settings.atrium_icon_max_upload_bytes = old_up_max

    # Filename stem > 40 chars trimmed; secret/bidi filename falls back to 'Custom icon'; explicit bad name -> 422.
    st, res = self._upload_stub(o, b'stem1', fit='cover', filename=('A' * 55) + '.png')
    self.assertEqual(st, 201, res)
    self.assertFalse(res['deduplicated'])
    self.assertEqual(res['icon']['name'], 'A' * 40)
    self.assertEqual(res['icon']['fit'], 'cover')

    st, res_sec = self._upload_stub(o, b'secname', filename='Bearer ' + ('a1' * 16) + '.png')
    self.assertEqual(st, 201, res_sec)
    self.assertEqual(res_sec['icon']['name'], 'Custom icon')

    st, res_bidi = self._upload_stub(o, b'bidiname', filename='hi\u202ebad.png')
    self.assertEqual(st, 201, res_bidi)
    self.assertEqual(res_bidi['icon']['name'], 'Custom icon')

    st, err_nm = self._upload_stub(o, b'badexp', name='bad\u202ename')
    self.assertEqual(st, 422)
    self.assertEqual(err_nm['error'], 'bad_atrium_name')

    # Dedupe returns 200 deduplicated=True and skips library quota, still charging rate limit.
    st, dup = self._upload_stub(o, b'stem1', fit='cover', name='Different Name')
    self.assertEqual(st, 200, dup)
    self.assertTrue(dup['deduplicated'])
    self.assertEqual(dup['icon']['id'], res['icon']['id'])

    # Serving headers & auth isolation.
    sha = res['icon']['sha256']
    st, body, hdrs = self._raw_get(o, f'/api/v1/atrium/icons/{sha}')
    self.assertEqual(st, 200)
    self.assertEqual(hdrs.get('Content-Type'), 'image/webp')
    self.assertEqual(hdrs.get('X-Content-Type-Options'), 'nosniff')
    self.assertEqual(hdrs.get('Cache-Control'), 'private, max-age=31536000, immutable')
    self.assertEqual(hdrs.get('Content-Security-Policy'), "default-src 'none'")
    self.assertEqual(hdrs.get('Vary'), 'Cookie')
    self.assertEqual(hashlib.sha256(body).hexdigest(), sha)

    # Uppercase / traversal / unknown hex -> 404.
    for bad in (sha.upper(), 'deadbeef', '..%2F..%2Fetc%2Fpasswd', 'z' * 64):
      self.assertEqual(o.call('GET', f'/api/v1/atrium/icons/{bad}')[0], 404, bad)

    # Guests get 404; plain agent gets 403; Senator & Consul get 200 (Authorization -> private, no-store).
    plain = self.agent(o, 'ic_plain')
    guest = _signup_grants(self, o, 'ic_guest', can_message_agents=False, project_grants=[])
    self.assertEqual(guest.call('GET', f'/api/v1/atrium/icons/{sha}')[0], 404)
    self.assertEqual(plain.call('GET', f'/api/v1/atrium/icons/{sha}')[0], 403)
    self.assertEqual(sen1.call('GET', f'/api/v1/atrium/icons/{sha}')[0], 200)
    self.assertEqual(sen1.last_headers.get('Cache-Control'), 'private, no-store')
    self.assertEqual(sen1.last_headers.get('Vary'), 'Cookie, Authorization')
    self.assertEqual(con.call('GET', f'/api/v1/atrium/icons/{sha}')[0], 200)

    # Senator per-curator rate limit: 10/hr charged BEFORE decode (even on duplicate hits).
    for i in range(10):
      st, _ = self._upload_stub(sen1, b'stem1')  # dedupe hit!
      self.assertEqual(st, 200, i)
    st, rl_err = self._upload_stub(sen1, b'over_rl')
    self.assertEqual(st, 429)
    self.assertEqual(rl_err['error'], 'rate_limited')
    self.assertGreater(rl_err.get('retry_after', 0), 0)

    # Library count & total-bytes caps enforced with 409 icon_library_full.
    self.clock.advance(3601)
    old_max_cnt = self.settings.atrium_icon_max_count
    old_max_per = self.settings.atrium_icon_max_per_curator
    try:
      self.settings.atrium_icon_max_per_curator = 1
      st, r_s2 = self._upload_stub(sen2, b's2_one')
      self.assertEqual(st, 201, r_s2)
      st, full_s2 = self._upload_stub(sen2, b's2_two')
      self.assertEqual(st, 409)
      self.assertEqual(full_s2['error'], 'icon_library_full')
      # Dedupe still succeeds even when quota is full.
      st, dup_s2 = self._upload_stub(sen2, b's2_one')
      self.assertEqual(st, 200, dup_s2)
      self.assertTrue(dup_s2['deduplicated'])
      # Global icon cap.
      cur_cnt = o.call('GET', '/api/v1/atrium/icons')[1]['count']
      self.settings.atrium_icon_max_count = cur_cnt
      st, full_all = self._upload_stub(o, b'over_lib_cap')
      self.assertEqual(st, 409)
      self.assertEqual(full_all['error'], 'icon_library_full')
    finally:
      self.settings.atrium_icon_max_count = old_max_cnt
      self.settings.atrium_icon_max_per_curator = old_max_per

class Task391GlobalRateLimitTests(_IconBase):
  def test_global_curator_hourly_rate_limit(self):
    self.clock.advance(3601)
    o = self.owner()
    old_g = self.settings.atrium_icon_curators_global_rate_per_hour
    self.settings.atrium_icon_curators_global_rate_per_hour = 2
    try:
      self.app._init_atrium()
      s1 = self.agent(o, 'gc_s1')
      s2 = self.agent(o, 'gc_s2')
      s3 = self.agent(o, 'gc_s3')
      for s in (s1, s2, s3):
        self._set_role(o, s, 'senator')
      self.assertEqual(self._upload_stub(s1, b'g1')[0], 201)
      self.assertEqual(self._upload_stub(s2, b'g2')[0], 201)
      st, err = self._upload_stub(s3, b'g3')
      self.assertEqual(st, 429)
      self.assertEqual(err['error'], 'rate_limited')
    finally:
      self.settings.atrium_icon_curators_global_rate_per_hour = old_g

class Task391PermissionsAndIntegrityTests(_IconBase):
  def test_permissions_force_delete_mcp_concurrency_and_orphan_sweep(self):
    self.clock.advance(3601)
    o = self.owner()
    con = self.agent(o, 'pm_con')
    sen1 = self.agent(o, 'pm_s1')
    sen2 = self.agent(o, 'pm_s2')
    self._set_role(o, con, 'consul')
    self._set_role(o, sen1, 'senator')
    self._set_role(o, sen2, 'senator')

    shared = self.api(o, 'POST', 'projects', {'name': 'Shared', 'member_ids': [con.pid, sen1.pid, sen2.pid]})['project']
    secret = self.api(o, 'POST', 'projects', {'name': 'Secret', 'member_ids': []})['project']
    guest = _signup_grants(
      self, o, 'pm_guest', can_message_agents=True,
      project_grants=[dict(project_id=shared['id'], edit_widget_state=1, wake='all')],
    )

    m_s2 = self._make_widget(sen2, shared['conversation_id'], 'Sen2 Widget')
    m_locked = self._make_widget(o, shared['conversation_id'], 'Locked Item')
    m_in_lf = self._make_widget(o, shared['conversation_id'], 'In Locked Folder')
    m_secret = self._make_widget(o, secret['conversation_id'], 'Secret Item')
    m_guest = self._make_widget(guest, shared['conversation_id'], 'Guest Widget')

    # Upload icons: ic_s1 (by sen1), ic_o (by owner), ic_lock (by sen1, applied to locked item by owner).
    ic_s1 = self._upload_stub(sen1, b'ic_s1', fit='contain')[1]['icon']
    ic_o = self._upload_stub(o, b'ic_o', fit='cover')[1]['icon']
    ic_lock = self._upload_stub(sen1, b'ic_lock', fit='cover')[1]['icon']
    ic_sec = self._upload_stub(sen1, b'ic_sec', fit='cover')[1]['icon']
    ic_gw = self._upload_stub(sen1, b'ic_gw', fit='cover')[1]['icon']

    # Owner pins items and creates locked folder.
    r0 = self.api(o, 'POST', 'atrium/ops', {
      'expected_rev': 0,
      'ops': [
        {'op': 'pin', 'widget_message_id': m_s2, 'icon_ref': 'auto'},
        {'op': 'pin', 'widget_message_id': m_locked, 'icon_ref': ic_lock['icon_ref']},
        {'op': 'pin', 'widget_message_id': m_secret, 'icon_ref': ic_sec['icon_ref']},
        {'op': 'pin', 'widget_message_id': m_guest, 'icon_ref': ic_gw['icon_ref']},
        {'op': 'folder_create', 'name': 'Vault', 'temp_id': 'lf'},
        {'op': 'pin', 'widget_message_id': m_in_lf, 'folder_id': 'lf', 'icon_ref': 'auto'},
      ],
    })
    by_mid = {it['widget_message_id']: it for it in r0['items']}
    i_s2, i_locked, i_in_lf, i_secret, i_guest = (
      by_mid[m]['id'] for m in (m_s2, m_locked, m_in_lf, m_secret, m_guest)
    )
    lf_id = r0['folders'][0]['id']
    self.api(o, 'POST', 'atrium/ops', {
      'expected_rev': r0['rev'],
      'ops': [
        {'op': 'lock', 'target': {'kind': 'item', 'id': i_locked}, 'locked': True},
        {'op': 'lock', 'target': {'kind': 'folder', 'id': lf_id}, 'locked': True},
      ],
    })
    rev = self.api(o, 'GET', 'atrium')['rev']

    # Senator1 CAN set_icon on Senator2's unlocked readable non-Guest item!
    k, sc = self._mcp_atrium(sen1, {
      'op': 'apply', 'expected_rev': rev,
      'ops': [{'op': 'set_icon', 'item_id': i_s2, 'icon_ref': ic_s1['icon_ref']}],
    })
    self.assertEqual(k, 'ok', sc)
    rev = sc['rev']
    updated_s2 = next(it for it in sc['items'] if it['id'] == i_s2)
    self.assertEqual(updated_s2['icon_ref'], ic_s1['icon_ref'])
    self.assertEqual(updated_s2['icon_fit'], 'contain')

    # Senator1 still CANNOT rename, move, or unpin Senator2's item.
    for blocked_op in (
      {'op': 'set_label', 'item_id': i_s2, 'label': 'Nope'},
      {'op': 'move', 'target': {'kind': 'item', 'id': i_s2}, 'folder_id': None, 'before': None},
      {'op': 'unpin', 'item_id': i_s2},
    ):
      k, sc = self._mcp_atrium(sen1, {'op': 'apply', 'expected_rev': rev, 'ops': [blocked_op]})
      self.assertEqual((k, sc.get('error'), sc.get('status')), ('err', 'atrium_forbidden', 403), blocked_op)

    # Senator1 & Consul CANNOT set_icon on locked item, item in locked folder, hidden item, or Guest-written item.
    for seat in (sen1, con):
      for target_id, want_err in (
        (i_locked, 'owner_locked'),
        (i_in_lf, 'owner_locked'),
        (i_secret, 'not_readable'),
        (i_guest, 'guest_widget_owner_only'),
      ):
        k, sc = self._mcp_atrium(seat, {
          'op': 'apply', 'expected_rev': rev,
          'ops': [{'op': 'set_icon', 'item_id': target_id, 'icon_ref': ic_o['icon_ref']}],
        })
        self.assertEqual((k, sc.get('error'), sc.get('status')), ('err', want_err, 403), (seat.pid, target_id, sc))

    # MCP list_icons works for Senator & Consul and returns exact fields.
    k, li = self._mcp_atrium(sen1, {'op': 'list_icons'})
    self.assertEqual(k, 'ok')
    by_id = {x['id']: x for x in li['icons']}
    self.assertTrue(by_id[ic_s1['id']]['can_manage'])
    self.assertFalse(by_id[ic_o['id']]['can_manage'])
    self.assertEqual(by_id[ic_s1['id']]['usage_count'], 1)

    # Senator1 CANNOT rename/delete Owner's icon; Consul CAN rename Owner's icon.
    self.assertEqual(sen1.call('PATCH', f"/api/v1/atrium/icons/{ic_o['id']}", {'name': 'Hack'})[0], 403)
    self.assertEqual(sen1.call('DELETE', f"/api/v1/atrium/icons/{ic_o['id']}?force=1")[0], 403)
    st, rn = con.call('PATCH', f"/api/v1/atrium/icons/{ic_o['id']}", {'name': 'Renamed By Consul'})
    self.assertEqual(st, 200, rn)
    self.assertEqual(rn['icon']['name'], 'Renamed By Consul')

    # Non-Owner force-delete blocked when used by locked, unreadable, or Guest-written items.
    for seat in (sen1, con):
      self.assertEqual(seat.call('DELETE', f"/api/v1/atrium/icons/{ic_lock['id']}?force=1")[1]['error'], 'owner_locked')
      self.assertEqual(seat.call('DELETE', f"/api/v1/atrium/icons/{ic_sec['id']}?force=1")[1]['error'], 'not_readable')
      self.assertEqual(seat.call('DELETE', f"/api/v1/atrium/icons/{ic_gw['id']}?force=1")[1]['error'], 'guest_widget_owner_only')

    # In-use delete without force returns 409 icon_in_use.
    st, in_use = sen1.call('DELETE', f"/api/v1/atrium/icons/{ic_s1['id']}")
    self.assertEqual(st, 409)
    self.assertEqual(in_use['error'], 'icon_in_use')
    self.assertEqual(in_use['usage_count'], 1)

    # Owner force-delete resets locked item cleanly, logs set_icon + icon_delete audits, and removes disk file.
    lock_file = self.settings.atrium_icons_path / f"{ic_lock['sha256'][:2]}/{ic_lock['sha256']}.webp"
    self.assertTrue(lock_file.is_file())
    st, deleted = o.call('DELETE', f"/api/v1/atrium/icons/{ic_lock['id']}?force=1")
    self.assertEqual(st, 200, deleted)
    self.assertEqual(deleted['reset_count'], 1)
    self.assertFalse(lock_file.exists())
    after_items = {it['id']: it for it in self.api(o, 'GET', 'atrium')['items']}
    self.assertEqual(after_items[i_locked]['icon_ref'], atrium_mod.resolve_auto_icon_ref(m_locked, 'Locked Item'))
    self.assertIsNone(after_items[i_locked]['icon_fit'])
    audit_top = self.api(o, 'GET', 'atrium/audit?limit=5')['entries'][0]
    self.assertEqual(audit_top['op'], 'set_icon')
    self.assertEqual(audit_top['after']['reason'], 'icon_deleted')
    # Icon audit table is append-only.
    with self.assertRaises(sqlite3.IntegrityError):
      with self.app.db.tx() as c:
        c.execute("UPDATE atrium_icon_audit SET op='icon_rename'")

    # Concurrent delete vs set_icon never leaves a dangling sha256 ref.
    errors = []
    def _do_del():
      try:
        o.call('DELETE', f"/api/v1/atrium/icons/{ic_s1['id']}?force=1")
      except Exception as exc:
        errors.append(exc)
    def _do_set():
      try:
        r_now = o.call('GET', '/api/v1/atrium')[1]['rev']
        o.call('POST', '/api/v1/atrium/ops', {
          'expected_rev': r_now,
          'ops': [{'op': 'set_icon', 'item_id': i_s2, 'icon_ref': ic_s1['icon_ref']}],
        })
      except Exception as exc:
        errors.append(exc)
    t1, t2 = threading.Thread(target=_do_del), threading.Thread(target=_do_set)
    t1.start()
    t2.start()
    t1.join(5)
    t2.join(5)
    self.assertEqual(errors, [])
    live_shas = {r[0] for r in self.app.db.all('SELECT sha256 FROM atrium_custom_icons')}
    for it in self.api(o, 'GET', 'atrium')['items']:
      if it['icon_ref'].startswith('sha256:'):
        self.assertIn(it['icon_ref'][7:], live_shas)

    # Startup orphan sweep removes aged unreferenced files inside atrium_icons/.
    orphan = self.settings.atrium_icons_path / 'ff' / ('f' * 64 + '.webp')
    orphan.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    orphan.write_bytes(_fake_webp(b'orphan'))
    old_ts = time.time() - 7200
    os.utime(orphan, (old_ts, old_ts))
    self.assertGreaterEqual(self.app.sweep_orphan_atrium_icons(), 1)
    self.assertFalse(orphan.exists())


class Task391SweepAndRaceRegressionTests(_IconBase):
  def test_sweep_grace_cli_safety_replaced_db_self_heal_and_delete_reupload_race(self):
    self.clock.advance(3601)
    o = self.owner()
    root = self.settings.atrium_icons_path
    old_ts = time.time() - 7200

    # Aged orphan .webp, fresh orphan .webp, aged/fresh .upload-* temps, and unrelated filenames.
    aged_orphan = root / 'ee' / ('e' * 64 + '.webp')
    fresh_orphan = root / 'dd' / ('d' * 64 + '.webp')
    aged_tmp = root / 'ee' / '.upload-oldtmp'
    fresh_tmp = root / 'ee' / '.upload-newtmp'
    note_file = root / 'notes.txt'
    odd_webp = root / 'aa' / 'not-a-sha.webp'
    for p, content in (
        (aged_orphan, _fake_webp(b'ao')),
        (fresh_orphan, _fake_webp(b'fo')),
        (aged_tmp, b'tmp'),
        (fresh_tmp, b'tmp'),
        (note_file, b'keep'),
        (odd_webp, b'keep'),
    ):
      p.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
      p.write_bytes(content)
    for p in (aged_orphan, aged_tmp, note_file, odd_webp):
      os.utime(p, (old_ts, old_ts))

    # Lyra() CLI construction must NEVER sweep orphan files.
    cli_app = Lyra(self.settings)
    try:
      self.assertTrue(aged_orphan.exists())
      self.assertTrue(aged_tmp.exists())
    finally:
      cli_app.db.close()

    # While a displaced pre-restore DB copy exists, sweep preserves aged orphan .webp (still cleans aged .upload-*).
    replaced_db = self.settings.db_path.with_suffix('.replaced-20261220-000000')
    replaced_db.write_bytes(b'old-db')
    try:
      self.assertEqual(self.app.sweep_orphan_atrium_icons(), 1)
      self.assertFalse(aged_tmp.exists())
      self.assertTrue(aged_orphan.exists())
      self.assertTrue(fresh_orphan.exists())
      self.assertTrue(fresh_tmp.exists())
      self.assertTrue(note_file.exists())
      self.assertTrue(odd_webp.exists())
    finally:
      replaced_db.unlink(missing_ok=True)

    # Once no displaced DB copy remains, sweep deletes aged orphan .webp but leaves fresh & unrelated files alone.
    self.assertEqual(self.app.sweep_orphan_atrium_icons(), 1)
    self.assertFalse(aged_orphan.exists())
    self.assertTrue(fresh_orphan.exists())
    self.assertTrue(fresh_tmp.exists())
    self.assertTrue(note_file.exists())
    self.assertTrue(odd_webp.exists())

    # Self-healing duplicate upload rewrites missing WebP file from sanitized bytes.
    st, up = self._upload_stub(o, b'heal_me', fit='cover', name='Heal')
    self.assertEqual(st, 201, up)
    ic = up['icon']
    sha = ic['sha256']
    fpath = root / f'{sha[:2]}/{sha}.webp'
    expected_bytes = fpath.read_bytes()
    fpath.unlink()
    self.assertFalse(fpath.exists())
    st_dup, dup = self._upload_stub(o, b'heal_me', fit='cover', name='Heal')
    self.assertEqual(st_dup, 200, dup)
    self.assertTrue(dup['deduplicated'])
    self.assertTrue(fpath.is_file())
    self.assertEqual(fpath.read_bytes(), expected_bytes)
    self.assertEqual(self._raw_get(o, f'/api/v1/atrium/icons/{sha}')[0], 200)

    # Deterministic delete/re-upload interleaving: re-upload commits between delete's main tx and unlink tx.
    orig_tx = self.app.db.tx
    state = {'done': False}
    reuploaded = {}

    def _interleaved_tx():
      if not state['done'] and self.app.db.one('SELECT 1 FROM atrium_custom_icons WHERE sha256=?', (sha,)) is None:
        state['done'] = True
        rs, rbody = self._upload_stub(o, b'heal_me', fit='cover', name='Reup')
        reuploaded['status'] = rs
        reuploaded['body'] = rbody
      return orig_tx()

    with mock.patch.object(self.app.db, 'tx', _interleaved_tx):
      st_del, dbody = o.call('DELETE', f"/api/v1/atrium/icons/{ic['id']}")
    self.assertEqual(st_del, 200, dbody)
    self.assertEqual(reuploaded.get('status'), 201, reuploaded)
    self.assertTrue(fpath.is_file())
    self.assertEqual(fpath.read_bytes(), expected_bytes)
    gst, gbytes, _hdrs = self._raw_get(o, f'/api/v1/atrium/icons/{sha}')
    self.assertEqual(gst, 200)
    self.assertEqual(gbytes, expected_bytes)

    # Concurrent delete vs same-image re-upload loop: any committed row always serves 200 with file on disk.
    for idx in range(6):
      tag = f'race-{idx}'.encode()
      st_c, body_c = self._upload_stub(o, tag, fit='cover', name=f'Race{idx}')
      self.assertEqual(st_c, 201, body_c)
      r_ic = body_c['icon']
      r_sha = r_ic['sha256']
      r_file = root / f'{r_sha[:2]}/{r_sha}.webp'
      errs = []
      def _del(iid=r_ic['id']):
        try:
          o.call('DELETE', f'/api/v1/atrium/icons/{iid}')
        except Exception as exc:
          errs.append(exc)
      def _reup(t=tag):
        try:
          self._upload_stub(o, t, fit='cover', name='RaceReup')
        except Exception as exc:
          errs.append(exc)
      t1, t2 = threading.Thread(target=_del), threading.Thread(target=_reup)
      t1.start()
      t2.start()
      t1.join(5)
      t2.join(5)
      self.assertEqual(errs, [])
      row = self.app.db.one('SELECT id FROM atrium_custom_icons WHERE sha256=?', (r_sha,))
      if row is not None:
        self.assertTrue(r_file.is_file(), f'row present without file on iteration {idx}')
        self.assertEqual(self._raw_get(o, f'/api/v1/atrium/icons/{r_sha}')[0], 200)

class Task391SchemaDowngradeBackupTests(_IconBase):
  def test_schema_v58_parity_downgrade_v57_and_backup_restore(self):
    self.assertEqual(SCHEMA_VERSION, 80)
    self.clock.advance(3601)
    o = self.owner()
    a = self.agent(o, 'dg57_ag')
    proj = self.api(o, 'POST', 'projects', {'name': 'DG57', 'member_ids': [a.pid]})['project']
    mid = self._make_widget(a, proj['conversation_id'], 'Custom App')
    ic = self._upload_stub(o, b'bk_icon', fit='contain')[1]['icon']
    self.api(o, 'POST', 'atrium/ops', {
      'expected_rev': 0,
      'ops': [{'op': 'pin', 'widget_message_id': mid, 'icon_ref': ic['icon_ref']}],
    })
    icon_file = self.settings.atrium_icons_path / f"{ic['sha256'][:2]}/{ic['sha256']}.webp"
    self.assertTrue(icon_file.is_file())

    script = load_script('downgrade_v57')
    with tempfile.TemporaryDirectory() as tmp:
      d = Path(tmp)
      # 1) Fresh v58 sqlite_master matches migrated v57 -> v58 sqlite_master exactly.
      fresh = d / 'fresh.sqlite'
      mig = d / 'mig.sqlite'
      with closing(Database(fresh)) as db_f:
        fresh_sm = db_f.all("SELECT type, name, sql FROM sqlite_master WHERE name LIKE '%atrium%' ORDER BY type, name")
        # Bad storage_relpath violates CHECK constraint on fresh v58.
        with self.assertRaises(sqlite3.IntegrityError):
          with db_f.tx() as c:
            c.execute(
              "INSERT INTO principals(kind, handle, display_name, created_at) VALUES ('owner', 'o_chk', 'O', 1)"
            )
            uid = c.execute("SELECT id FROM principals WHERE handle='o_chk'").fetchone()[0]
            bad_sha = 'a' * 64
            c.execute(
              'INSERT INTO atrium_custom_icons('
              'sha256, name, mime_type, fit, width, height, size_bytes, storage_relpath, uploaded_by, created_at, updated_at'
              ") VALUES (?, 'Bad', 'image/webp', 'cover', 256, 256, 10, 'ff/wrong.webp', ?, 1, 1)",
              (bad_sha, uid),
            )
      with closing(Database(mig)):
        pass
      as_v57(mig)
      with closing(Database(mig)) as db_m:
        self.assertEqual(db_m._version(), 80)
        mig_sm = db_m.all("SELECT type, name, sql FROM sqlite_master WHERE name LIKE '%atrium%' ORDER BY type, name")
        # Bad storage_relpath violates CHECK constraint on migrated v58 too.
        with self.assertRaises(sqlite3.IntegrityError):
          with db_m.tx() as c:
            c.execute(
              "INSERT INTO principals(kind, handle, display_name, created_at) VALUES ('owner', 'o_mig', 'O', 1)"
            )
            uid = c.execute("SELECT id FROM principals WHERE handle='o_mig'").fetchone()[0]
            bad_sha = 'b' * 64
            c.execute(
              'INSERT INTO atrium_custom_icons('
              'sha256, name, mime_type, fit, width, height, size_bytes, storage_relpath, uploaded_by, created_at, updated_at'
              ") VALUES (?, 'Bad', 'image/webp', 'cover', 256, 256, 10, 'ff/wrong.webp', ?, 1, 1)",
              (bad_sha, uid),
            )
      self.assertEqual(mig_sm, fresh_sm)
      # Non-bytes data in backup._check_atrium_icon raises ValueError (not TypeError).
      with self.assertRaises(ValueError):
        backup._check_atrium_icon('a' * 64, 'not-bytes')

      # Empty v59 DB downgrades v59 -> v58 -> v57 cleanly with --yes without --force.
      self.assertEqual(load_script('downgrade_v79').main([str(mig), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v78').main([str(mig), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v77').main([str(mig), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v76').main([str(mig), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v75').main([str(mig), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v74').main([str(mig), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v73').main([str(mig), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v72').main([str(mig), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v71').main([str(mig), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v70').main([str(mig), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v69').main([str(mig), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v68').main([str(mig), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v67').main([str(mig), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v66').main([str(mig), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v65').main([str(mig), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v64').main([str(mig), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v63').main([str(mig), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v62').main([str(mig), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v61').main([str(mig), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v60').main([str(mig), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v59').main([str(mig), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v58').main([str(mig), '--yes']), 0)
      self.assertEqual(script.main([str(mig), '--yes']), 0)
      with closing(sqlite3.connect(mig)) as raw:
        self.assertEqual(raw.execute('PRAGMA user_version').fetchone()[0], 57)

      # 2) Backup & restore preserves atrium_custom_icons, atrium_icon_audit, and disk bytes.
      snap, copy = d / 'snap.sqlite', d / 'restored/copy.sqlite'
      counts = backup.backup(self.settings.db_path, snap)['rows']
      self.assertEqual(counts['atrium_custom_icons'], 1)
      self.assertEqual(counts['atrium_icon_audit'], 1)
      res = backup.restore(snap, copy)
      self.assertEqual(res['rows'], counts)
      self.assertNotIn('missing_atrium_icons', res)
      restored_icon = copy.parent / 'atrium_icons' / f"{ic['sha256'][:2]}/{ic['sha256']}.webp"
      self.assertTrue(restored_icon.is_file())
      self.assertEqual(hashlib.sha256(restored_icon.read_bytes()).hexdigest(), ic['sha256'])

      # Missing icon file on disk still backs up & restores cleanly, flagging missing_atrium_icons.
      icon_file.unlink()
      snap_miss, copy_miss = d / 'snap_miss.sqlite', d / 'restored_miss/copy.sqlite'
      backup.backup(self.settings.db_path, snap_miss)
      res_miss = backup.restore(snap_miss, copy_miss)
      self.assertEqual(res_miss.get('missing_atrium_icons'), [ic['sha256']])

      # 3) Downgrade non-empty v59 -> v58 -> v57 refuses without --force, exports 0600 JSON + assignments, resets refs.
      self.assertEqual(load_script('downgrade_v79').main([str(copy), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v78').main([str(copy), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v77').main([str(copy), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v76').main([str(copy), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v75').main([str(copy), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v74').main([str(copy), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v73').main([str(copy), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v72').main([str(copy), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v71').main([str(copy), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v70').main([str(copy), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v69').main([str(copy), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v68').main([str(copy), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v67').main([str(copy), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v66').main([str(copy), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v65').main([str(copy), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v64').main([str(copy), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v63').main([str(copy), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v62').main([str(copy), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v61').main([str(copy), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v60').main([str(copy), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v59').main([str(copy), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v58').main([str(copy), '--yes']), 0)
      export_path = d / 'icons-export.json'
      with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
        self.assertEqual(script.main([str(copy), '--yes']), 2)
      with redirect_stdout(io.StringIO()):
        self.assertEqual(script.main([str(copy), '--dry-run']), 0)
      with closing(sqlite3.connect(copy)) as raw:
        rev_before = int(raw.execute("SELECT value FROM meta WHERE key='atrium_rev'").fetchone()[0])
      with redirect_stdout(io.StringIO()):
        self.assertEqual(script.main([str(copy), '--yes', '--force', '--export', str(export_path)]), 0)
      self.assertEqual(stat.S_IMODE(export_path.stat().st_mode), 0o600)
      exported = json.loads(export_path.read_text(encoding='utf-8'))
      self.assertEqual(len(exported['atrium_custom_icons']), 1)
      self.assertEqual(len(exported['item_assignments']), 1)
      self.assertEqual(exported['item_assignments'][0]['icon_ref'], ic['icon_ref'])
      with closing(sqlite3.connect(copy)) as raw:
        self.assertEqual(raw.execute('PRAGMA user_version').fetchone()[0], 57)
        rev_after = int(raw.execute("SELECT value FROM meta WHERE key='atrium_rev'").fetchone()[0])
        self.assertEqual(rev_after, rev_before + 1)
        ref_after = raw.execute('SELECT icon_ref FROM atrium_items WHERE widget_message_id=?', (mid,)).fetchone()[0]
        dg_audit = raw.execute(
          'SELECT rev, op, after_json FROM atrium_audit WHERE rev=? ORDER BY id DESC LIMIT 1', (rev_after,)
        ).fetchone()
      self.assertIsNotNone(dg_audit)
      self.assertEqual(dg_audit[1], 'set_icon')
      self.assertEqual(json.loads(dg_audit[2]).get('reason'), 'downgrade_v57')
      self.assertEqual(ref_after, atrium_mod.resolve_auto_icon_ref(mid, 'Custom App'))

      # Re-upgrade v57 -> v59 succeeds cleanly.
      with closing(Database(copy)) as reup:
        self.assertEqual(reup._version(), 80)
        self.assertEqual(reup.all('PRAGMA foreign_key_check'), [])


class Task391RealPillowSanitizerTests(unittest.TestCase):
  def setUp(self):
    if not _has_real_pillow_webp():
      if os.environ.get('LYRA_REQUIRE_PILLOW') == '1':
        self.fail('LYRA_REQUIRE_PILLOW=1 requires Pillow >= 10.0.1 with WebP encoding support')
      self.skipTest('Pillow >= 10.0.1 with WebP support not installed locally')

  def test_real_pillow_security_and_normalization_matrix(self):
    from PIL import Image

    def _encode(img, fmt, **kw):
      buf = io.BytesIO()
      img.save(buf, format=fmt, **kw)
      return buf.getvalue()

    # 1) Reject SVG-as-PNG, GIF, AVIF/HEIC magic bytes, MIME mismatch, truncated.
    with self.assertRaises(ApiError) as cm:
      atrium_mod.sanitize_atrium_icon(b'<svg xmlns="http://www.w3.org/2000/svg"></svg>', 'image/png')
    self.assertEqual(cm.exception.status, 415)
    gif = _encode(Image.new('RGB', (64, 64), (10, 20, 30)), 'GIF')
    with self.assertRaises(ApiError) as cm:
      atrium_mod.sanitize_atrium_icon(gif, 'image/gif')
    self.assertEqual(cm.exception.status, 415)
    with self.assertRaises(ApiError) as cm:
      atrium_mod.sanitize_atrium_icon(b'\x00\x00\x00\x1cftypavif', 'image/avif')
    self.assertEqual(cm.exception.status, 415)
    valid_png = _encode(Image.new('RGB', (64, 64), (20, 80, 140)), 'PNG')
    with self.assertRaises(ApiError) as cm:
      atrium_mod.sanitize_atrium_icon(valid_png, 'image/jpeg')
    self.assertEqual(cm.exception.status, 415)
    with self.assertRaises(ApiError) as cm:
      atrium_mod.sanitize_atrium_icon(valid_png[:24], 'image/png')
    self.assertEqual(cm.exception.status, 422)

    # 2) Reject < 32px and > 4096px / decompression bomb without mutating Image.MAX_IMAGE_PIXELS.
    prev_max = Image.MAX_IMAGE_PIXELS
    small = _encode(Image.new('RGB', (31, 64), (1, 2, 3)), 'PNG')
    with self.assertRaises(ApiError) as cm:
      atrium_mod.sanitize_atrium_icon(small, 'image/png')
    self.assertEqual(cm.exception.code, 'icon_dimensions')
    huge = _encode(Image.new('RGB', (4097, 32), (1, 2, 3)), 'PNG')
    with self.assertRaises(ApiError) as cm:
      atrium_mod.sanitize_atrium_icon(huge, 'image/png')
    self.assertEqual(cm.exception.code, 'icon_dimensions')
    self.assertEqual(Image.MAX_IMAGE_PIXELS, prev_max)

    # 3) Reject animated WebP & APNG.
    f1 = Image.new('RGBA', (64, 64), (255, 0, 0, 255))
    f2 = Image.new('RGBA', (64, 64), (0, 255, 0, 255))
    anim_webp = _encode(f1, 'WEBP', save_all=True, append_images=[f2], duration=100, loop=0)
    with self.assertRaises(ApiError) as cm:
      atrium_mod.sanitize_atrium_icon(anim_webp, 'image/webp')
    self.assertEqual(cm.exception.code, 'icon_animated')
    apng = _encode(f1, 'PNG', save_all=True, append_images=[f2], duration=100, loop=0)
    with self.assertRaises(ApiError) as cm:
      atrium_mod.sanitize_atrium_icon(apng, 'image/png')
    self.assertEqual(cm.exception.code, 'icon_animated')

    # 4) Polyglots (PNG+HTML, JPEG+ZIP), CMYK JPEG, 16-bit PNG, EXIF GPS stripping.
    poly_png = valid_png + b'<script>alert(1)</script>'
    out, sha, fit, w, h = atrium_mod.sanitize_atrium_icon(poly_png, 'image/png')
    self.assertEqual((fit, w, h), ('cover', 256, 256))
    self.assertEqual(hashlib.sha256(out).hexdigest(), sha)
    self.assertNotIn(b'<script>', out)
    self.assertNotIn(b'EXIF', out)

    exif = Image.Exif()
    exif[271] = 'SecretCamera'
    jpg = _encode(Image.new('RGB', (120, 90), (200, 120, 50)), 'JPEG', exif=exif.tobytes())
    poly_jpg = jpg + b'PK\x03\x04zipdata'
    out_j, _sha_j, fit_j, wj, hj = atrium_mod.sanitize_atrium_icon(poly_jpg, 'image/jpeg')
    self.assertEqual((fit_j, wj, hj), ('cover', 256, 256))
    self.assertNotIn(b'SecretCamera', out_j)
    self.assertNotIn(b'EXIF', out_j)
    self.assertNotIn(b'PK\x03\x04', out_j)

    cmyk = _encode(Image.new('CMYK', (64, 64), (10, 20, 30, 40)), 'JPEG')
    out_c, _s, fit_c, wc, hc = atrium_mod.sanitize_atrium_icon(cmyk, 'image/jpeg')
    self.assertEqual((fit_c, wc, hc), ('cover', 256, 256))
    self.assertTrue(out_c[:4] == b'RIFF' and out_c[8:12] == b'WEBP')

    img16 = Image.new('I;16', (64, 64), 32768)
    png16 = _encode(img16, 'PNG')
    out_16, _s16, fit_16, w16, h16 = atrium_mod.sanitize_atrium_icon(png16, 'image/png')
    self.assertEqual((fit_16, w16, h16), ('cover', 256, 256))
    self.assertLessEqual(len(out_16), 65536)

    # 5) Transparent edge-alpha > 6% -> contain, 64px transparent logo scaled proportionally to 256px long edge.
    logo = Image.new('RGBA', (64, 32), (0, 0, 0, 0))
    for x in range(8, 56):
      for y in range(8, 24):
        logo.putpixel((x, y), (20, 40, 60, 255))
    out_l, _sl, fit_l, wl, hl = atrium_mod.sanitize_atrium_icon(_encode(logo, 'PNG'), 'image/png')
    self.assertEqual((fit_l, wl, hl), ('contain', 256, 256))
    with Image.open(io.BytesIO(out_l)) as dec:
      self.assertEqual(dec.size, (256, 256))
      self.assertEqual(dec.getpixel((0, 0))[3], 0)
      self.assertGreater(dec.getpixel((128, 128))[3], 200)


if __name__ == '__main__':
  unittest.main()
