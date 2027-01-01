"""Task #382 Stage 1: Widget Media Attachment Bridge (Schema v56, RBAC, REST, MCP, backup & downgrade_v55)."""
from contextlib import closing, redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import sqlite3
import stat
import sys
import tempfile
import unittest
from unittest import mock

TESTS = Path(__file__).resolve().parent
for path in (TESTS, TESTS.parent):
  if str(path) not in sys.path:
    sys.path.insert(0, str(path))

from lyra_server import attachments as lyra_attachments  # noqa: E402
from lyra_server import backup  # noqa: E402
from lyra_server.attachments import IMAGE_TYPES, THUMB_HEIGHT, THUMB_WIDTH, VIEW_MAX_EDGE  # noqa: E402
from lyra_server.db import Database, SCHEMA_VERSION  # noqa: E402
from schema_fixtures import as_v55  # noqa: E402
from test_billing import load_script  # noqa: E402
from test_server import Client, ServerCase  # noqa: E402
from test_task365_guest_matrix import PASSWORD as GUEST_PASSWORD, TRUSTED_HOME, _signup_grants  # noqa: E402


def _make_png(seed=0):
  """Generate a valid distinct PNG payload (uses Pillow when available, else stdlib PNG)."""
  try:
    from PIL import Image
    buf = io.BytesIO()
    img = Image.new('RGB', (64, 64), color=((seed * 37) % 255, (seed * 73) % 255, (seed * 19) % 255))
    img.save(buf, format='PNG')
    return buf.getvalue()
  except ImportError:
    import struct
    import zlib

    def _chunk(tag, body):
      return struct.pack('>I', len(body)) + tag + body + struct.pack('>I', zlib.crc32(tag + body) & 0xFFFFFFFF)

    ihdr = struct.pack('>IIBBBBB', 2, 2, 8, 2, 0, 0, 0)
    rgb = bytes([(seed * 37) % 255, (seed * 73) % 255, (seed * 19) % 255])
    raw = b''.join(b'\x00' + rgb * 2 for _ in range(2))
    return b'\x89PNG\r\n\x1a\n' + _chunk(b'IHDR', ihdr) + _chunk(b'IDAT', zlib.compress(raw)) + _chunk(b'IEND', b'')


class _WidgetMediaBase(ServerCase):
  def _trust(self, owner, guest, origin=TRUSTED_HOME):
    self.api(owner, 'PATCH', f'admin/guests/{guest.pid}', {'trusted_origin': origin})

  def _upload_image(self, client, data, filename='fig.png', *, cid=None, headers=None):
    path = '/api/v1/attachments' + (f'?conversation_id={cid}' if cid is not None else '')
    hdrs = {'Content-Type': 'image/png', 'X-Filename': filename}
    if headers:
      hdrs.update(headers)
    st, res = client.call('POST', path, data, hdrs)
    self.assertEqual(st, 200, res)
    return res['attachment']

  def _upload_txt(self, client, text='hello world', filename='notes.txt', *, cid=None):
    path = '/api/v1/attachments' + (f'?conversation_id={cid}' if cid is not None else '')
    st, res = client.call('POST', path, text.encode('utf-8'), {'Content-Type': 'text/plain', 'X-Filename': filename})
    self.assertEqual(st, 200, res)
    return res['attachment']

  def _send_widget(self, actor, cid, title='Digest', *, mode='live', controller=None,
                   media_ids=None, client_msg_id=None, expect=201):
    payload = {
      'html': f'<div>{title}</div>',
      'title': title,
      'mode': mode,
      'summary': f'Summary {title}',
      'body': f'Body {title}',
    }
    if mode == 'live':
      payload['public'] = {'ok': True}
    if controller is not None:
      payload['controller_principal_id'] = controller
    if media_ids is not None:
      payload['media_attachment_ids'] = media_ids
    if client_msg_id is not None:
      payload['client_msg_id'] = client_msg_id
    st, res = actor.call('POST', f'/api/v1/conversations/{cid}/widgets', payload)
    self.assertEqual(st, expect, res)
    return res

  def _mcp(self, agent, name, arguments):
    body = {
      'jsonrpc': '2.0',
      'id': 1,
      'method': 'tools/call',
      'params': {'name': name, 'arguments': arguments},
    }
    st, res = agent.call('POST', '/mcp', body)
    self.assertEqual(st, 200, res)
    if 'error' in res:
      return 'rpc_error', res['error']
    r = res['result']
    sc = r.get('structuredContent') or {}
    return ('err' if r.get('isError') else 'ok'), sc


# 1. Schema v56 migration, backup/restore, ON DELETE RESTRICT/CASCADE, and downgrade_v55 (--force & 0600 export)
class WidgetMediaSchemaBackupDowngradeTests(_WidgetMediaBase):
  def test_schema_v56_backup_restore_and_downgrade_v55(self):
    self.assertEqual(SCHEMA_VERSION, 80)
    self.assertIn('widget_attachments', backup.TABLES)
    self.assertEqual(
      backup.TABLES.index('widget_attachments'),
      backup.TABLES.index('message_attachments') + 1,
    )
    self.assertLess(backup.TABLES.index('widget_states'), backup.TABLES.index('widget_attachments'))
    self.assertLess(backup.TABLES.index('attachments'), backup.TABLES.index('widget_attachments'))

    self.clock.advance(3601)
    o = self.owner()
    a = self.agent(o, 'wm_dg')
    proj = self.api(o, 'POST', 'projects', {'name': 'WM56', 'member_ids': [a.pid]})['project']
    cid = proj['conversation_id']

    # Upload 2 PNGs: att_msg attached to a chat message AND the widget; att_only bound ONLY to the widget.
    att_msg = self._upload_image(a, _make_png(1), 'shared_msg.png', cid=cid)
    att_only = self._upload_image(a, _make_png(2), 'widget_only.png', cid=cid)
    self.api(a, 'POST', f'conversations/{cid}/messages', {'body': 'pack', 'attachment_ids': [att_msg['id']]})
    wmsg = self._send_widget(
      a, cid, 'Digest v3', mode='live', controller=a.pid, media_ids=[att_msg['id'], att_only['id']],
    )['message']
    mid = wmsg['id']
    self.assertEqual(wmsg['widget']['media_ids'], [att_msg['id'], att_only['id']])

    # ON DELETE RESTRICT blocks raw DELETE FROM attachments while referenced by widget_attachments.
    with self.assertRaises(sqlite3.IntegrityError):
      with self.app.db.tx() as c:
        c.execute('DELETE FROM attachments WHERE id=?', (att_only['id'],))

    # Step down v57 -> v56 first so downgrade_v55 can verify v56 -> v55.
    script = load_script('downgrade_v55')
    with tempfile.TemporaryDirectory() as tmp:
      d = Path(tmp)
      # (a) Pristine v55 -> v57 migration via as_v55().
      v55_db = d / 'v55.sqlite'
      with closing(Database(v55_db)):
        pass
      as_v55(v55_db)
      with closing(sqlite3.connect(v55_db)) as raw:
        tables = {r[0] for r in raw.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        self.assertNotIn('widget_attachments', tables)
        self.assertEqual(raw.execute('PRAGMA user_version').fetchone()[0], 55)
      with closing(Database(v55_db)) as upgraded:
        self.assertEqual(upgraded._version(), 80)
        self.assertEqual(upgraded.one('PRAGMA user_version')[0], 80)
        self.assertEqual(upgraded.all('PRAGMA foreign_key_check'), [])

      # Empty v57 DB steps down to v56 then downgrades cleanly to v55 with --yes without requiring --force.
      self.assertEqual(load_script('downgrade_v79').main([str(v55_db), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v78').main([str(v55_db), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v77').main([str(v55_db), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v76').main([str(v55_db), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v75').main([str(v55_db), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v74').main([str(v55_db), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v73').main([str(v55_db), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v72').main([str(v55_db), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v71').main([str(v55_db), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v70').main([str(v55_db), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v69').main([str(v55_db), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v68').main([str(v55_db), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v67').main([str(v55_db), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v66').main([str(v55_db), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v65').main([str(v55_db), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v64').main([str(v55_db), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v63').main([str(v55_db), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v62').main([str(v55_db), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v61').main([str(v55_db), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v60').main([str(v55_db), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v59').main([str(v55_db), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v58').main([str(v55_db), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v57').main([str(v55_db), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v56').main([str(v55_db), '--yes']), 0)
      self.assertEqual(script.main([str(v55_db), '--yes']), 0)
      with closing(sqlite3.connect(v55_db)) as raw:
        self.assertEqual(raw.execute('PRAGMA user_version').fetchone()[0], 55)

      # (b) Backup live v57 DB and verify exact row + disk-byte preservation on restore.
      snap, copy = d / 'snap.sqlite', d / 'restored/copy.sqlite'
      counts = backup.backup(self.settings.db_path, snap)['rows']
      self.assertEqual(counts['widget_attachments'], 2)
      self.assertEqual(counts['attachments'], 2)
      self.assertEqual(backup.restore(snap, copy)['rows'], counts)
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
      self.assertEqual(load_script('downgrade_v57').main([str(copy), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v56').main([str(copy), '--yes']), 0)
      # Confirm widget-only attachment bytes were actually restored onto disk.
      with closing(sqlite3.connect(copy)) as raw:
        rel = raw.execute('SELECT storage_relpath FROM attachments WHERE id=?', (att_only['id'],)).fetchone()[0]
      self.assertEqual((copy.parent / 'attachments' / rel).read_bytes(), _make_png(2))

      # (c) Downgrade non-empty v56 -> v55 under denied TMPDIR/SQLITE_TMPDIR.
      denied_tmp = d / 'no_tmp'
      denied_tmp.mkdir(mode=0o500)
      old_tmpdir = os.environ.get('TMPDIR')
      old_sqtmp = os.environ.get('SQLITE_TMPDIR')
      os.environ['TMPDIR'] = str(denied_tmp)
      os.environ['SQLITE_TMPDIR'] = str(denied_tmp)
      export_file = d / 'wm-export.json'
      try:
        self.assertEqual(script.main([str(d / 'missing.sqlite'), '--yes']), 2)
        dry_buf = io.StringIO()
        with redirect_stdout(dry_buf):
          self.assertEqual(script.main([str(copy), '--dry-run']), 0)
        self.assertIn('widget_attachments rows to drop: 2', dry_buf.getvalue())
        self.assertIn('widget-only attachments becoming unreferenced', dry_buf.getvalue())
        self.assertIn(': 1', dry_buf.getvalue())

        # Non-empty downgrade WITHOUT --force MUST fail and keep DB at v56!
        err_buf = io.StringIO()
        with redirect_stdout(io.StringIO()), redirect_stderr(err_buf):
          self.assertEqual(script.main([str(copy), '--yes']), 2)
        self.assertIn('--force', err_buf.getvalue())
        with closing(sqlite3.connect(copy)) as raw:
          self.assertEqual(raw.execute('PRAGMA user_version').fetchone()[0], 56)

        # Refuse export to existing file.
        existing_exp = d / 'exists.json'
        existing_exp.write_text('{}', encoding='utf-8')
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
          self.assertEqual(script.main([str(copy), '--yes', '--force', '--export', str(existing_exp)]), 2)

        # --yes --force --export succeeds and writes 0600 private JSON.
        yes_buf = io.StringIO()
        with redirect_stdout(yes_buf):
          self.assertEqual(script.main([str(copy), '--yes', '--force', '--export', str(export_file)]), 0)
        self.assertIn('Downgraded to schema 55.', yes_buf.getvalue())
        # Second run refuses v55 DB.
        with redirect_stderr(io.StringIO()):
          self.assertEqual(script.main([str(copy), '--yes', '--force']), 2)
      finally:
        if old_tmpdir is None:
          os.environ.pop('TMPDIR', None)
        else:
          os.environ['TMPDIR'] = old_tmpdir
        if old_sqtmp is None:
          os.environ.pop('SQLITE_TMPDIR', None)
        else:
          os.environ['SQLITE_TMPDIR'] = old_sqtmp
        os.chmod(denied_tmp, 0o700)

      self.assertTrue(export_file.is_file())
      if os.name == 'posix':
        self.assertEqual(stat.S_IMODE(export_file.stat().st_mode), 0o600)
      exported = json.loads(export_file.read_text(encoding='utf-8'))
      self.assertEqual(exported['schema_version'], 56)
      self.assertEqual(len(exported['widget_attachments']), 2)
      self.assertEqual([r['id'] for r in exported['widget_only_attachments']], [att_only['id']])

      with closing(sqlite3.connect(copy)) as raw:
        self.assertEqual(raw.execute('PRAGMA user_version').fetchone()[0], 55)
        self.assertEqual(raw.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0], '55')
        self.assertEqual(raw.execute('PRAGMA foreign_key_check').fetchall(), [])
        self.assertEqual(raw.execute('PRAGMA integrity_check').fetchone()[0], 'ok')
        self.assertIsNone(raw.execute(
          "SELECT 1 FROM sqlite_master WHERE type='table' AND name='widget_attachments'",
        ).fetchone())

      # (d) Idempotent re-migration v55 -> v56 (twice).
      for _ in range(2):
        with closing(Database(copy)) as reopened:
          self.assertEqual(reopened._version(), 80)
          self.assertEqual(reopened.one('PRAGMA user_version')[0], 80)
          self.assertEqual(reopened.all('PRAGMA foreign_key_check'), [])
          self.assertEqual(reopened.one('SELECT COUNT(*) FROM widget_attachments')[0], 0)

    # ON DELETE CASCADE removes widget_attachments rows when widget_states is deleted.
    with self.app.db.tx() as c:
      c.execute('DELETE FROM widget_states WHERE message_id=?', (mid,))
      self.assertEqual(c.execute('SELECT COUNT(*) FROM widget_attachments WHERE widget_message_id=?', (mid,)).fetchone()[0], 0)


# 2. Limits (>8 chat cap, 32/128MiB vs 16/64MiB), MIME allowlist, idempotency, and all 5 orphan/binding sites
class WidgetMediaLimitsAndLifecycleTests(_WidgetMediaBase):
  def test_limits_mime_idempotency_lifecycle_and_orphan_sweeps(self):
    self.clock.advance(3601)
    o = self.owner(remember=True)
    a = self.agent(o, 'wm_lim')
    b = self.agent(o, 'wm_other')
    proj = self.api(o, 'POST', 'projects', {'name': 'Limits', 'member_ids': [a.pid, b.pid]})['project']
    cid = proj['conversation_id']
    guest = _signup_grants(
      self, o, 'wm_lim_guest',
      project_grants=[dict(project_id=proj['id'], wake='all')],
    )

    # Verify GET /api/v1/attachments/limits exposes caller-scoped widget caps.
    o_lim = self.api(o, 'GET', 'attachments/limits')
    self.assertEqual(o_lim['max_attachments_per_widget'], 32)
    self.assertEqual(o_lim['max_widget_media_bytes'], 128 * 1024 * 1024)
    g_lim = self.api(guest, 'GET', 'attachments/limits')
    self.assertEqual(g_lim['max_attachments_per_widget'], 16)
    self.assertEqual(g_lim['max_widget_media_bytes'], 64 * 1024 * 1024)

    # Stage 12 images (exceeding chat's 8-attachment limit!) and bind all 12 to a static widget.
    ids_12 = [self._upload_image(a, _make_png(i), f'fig_{i}.png', cid=cid)['id'] for i in range(12)]
    static_w = self._send_widget(
      a, cid, '12-Figure Static', mode='static', media_ids=ids_12, client_msg_id='static-12-key',
    )['message']
    self.assertEqual(static_w['widget']['media_ids'], ids_12)

    # Static widget rejects PATCH with 400 static_widget.
    st_sp, err_sp = a.call('PATCH', f"/api/v1/messages/{static_w['id']}/widget", {
      'expected_rev': 1, 'media_attachment_ids': ids_12[:2],
    })
    self.assertEqual((st_sp, err_sp['error']), (400, 'static_widget'))

    # Rev-1 client_msg_id replay: exact same ordered media_attachment_ids -> duplicate=True; reordered -> 409!
    dup_ok = self._send_widget(
      a, cid, '12-Figure Static', mode='static', media_ids=ids_12, client_msg_id='static-12-key', expect=201,
    )
    self.assertTrue(dup_ok.get('duplicate'))
    self.assertEqual(dup_ok['message']['id'], static_w['id'])
    dup_bad = self._send_widget(
      a, cid, '12-Figure Static', mode='static', media_ids=list(reversed(ids_12)),
      client_msg_id='static-12-key', expect=409,
    )
    self.assertEqual(dup_bad['error'], 'client_msg_id_conflict')

    # Reject non-image attachment (.txt) at bind time with 415 unsupported_media_type.
    txt_att = self._upload_txt(a, 'plain text', 'readme.txt', cid=cid)
    err_mime = self._send_widget(a, cid, 'Bad Mime', mode='static', media_ids=[txt_att['id']], expect=415)
    self.assertEqual(err_mime['error'], 'unsupported_media_type')

    # Reject duplicate IDs and >32 count (422 bad_media_attachment_ids).
    err_dup = self._send_widget(a, cid, 'Dup', mode='static', media_ids=[ids_12[0], ids_12[0]], expect=422)
    self.assertEqual(err_dup['error'], 'bad_media_attachment_ids')
    err_cap = self._send_widget(a, cid, 'OverCap', mode='static', media_ids=list(range(1, 34)), expect=422)
    self.assertEqual(err_cap['error'], 'bad_media_attachment_ids')

    # Cumulative byte cap -> 413 widget_media_too_large.
    old_cap = self.settings.max_widget_media_bytes
    try:
      self.settings.max_widget_media_bytes = 50
      err_sz = self._send_widget(a, cid, 'OverBytes', mode='static', media_ids=[ids_12[0]], expect=413)
      self.assertEqual(err_sz['error'], 'widget_media_too_large')
    finally:
      self.settings.max_widget_media_bytes = old_cap

    # Site 5: bind_attachments rejects sending a widget-bound attachment in a chat message AFTER uploader check!
    st_other, err_other = b.call('POST', f'/api/v1/conversations/{cid}/messages', {
      'body': 'steal', 'attachment_ids': [ids_12[0]],
    })
    self.assertEqual((st_other, err_other['error']), (403, 'attachment_forbidden'))
    st_own, err_own = a.call('POST', f'/api/v1/conversations/{cid}/messages', {
      'body': 'rebind to msg', 'attachment_ids': [ids_12[0]],
    })
    self.assertEqual((st_own, err_own['error']), (409, 'attachment_in_use'))

    # Site 1, 2, 3: storage_status, sweep_orphan_attachments, cleanup_storage protect widget-only attachments,
    # and reclaim them once unbound past TTL!
    live_att = self._upload_image(a, _make_png(99), 'ephemeral.png', cid=cid)
    orphan_att = self._upload_image(a, _make_png(100), 'truly_orphan.png', cid=cid)
    live_w = self._send_widget(a, cid, 'Live Media', mode='live', controller=a.pid, media_ids=[live_att['id']])['message']
    live_mid = live_w['id']

    # Create a WebP thumb for live_att so we can verify thumb pruning after unbind + sweep.
    st_th, _th_bytes = o.call('GET', f'/api/v1/messages/{live_mid}/widget/media/{live_att["id"]}?thumb=1')
    self.assertEqual(st_th, 200)

    # Storage status counts only truly_orphan + readme.txt (NOT ids_12 or live_att!).
    ss = self.api(o, 'GET', 'admin/storage')['storage']
    self.assertEqual(ss['orphan_attachments_count'], 2)

    # Advance past orphan_attachment_ttl_sec (24h) and run BOTH sweepers.
    self.clock.advance(self.settings.orphan_attachment_ttl_sec + 120)
    with self.app.db.tx() as c:
      self.app.sweep_orphan_attachments(c, self.app.now())
    cl = self.api(o, 'POST', 'admin/cleanup', {'action': 'sweep_orphans'})
    self.assertEqual(cl['cleaned']['orphans_removed'], 0)  # already swept above
    # orphan_att is gone, live_att and ids_12 are ALL intact!
    self.assertEqual(o.call('GET', f'/api/v1/attachments/{orphan_att["id"]}')[0], 404)
    self.assertEqual(o.call('GET', f'/api/v1/messages/{live_mid}/widget/media/{live_att["id"]}')[0], 200)

    # Unbind live_att via PATCH -> now cleanup_storage('sweep_orphans') reclaims live_att + its thumb!
    p_clear = self.api(a, 'PATCH', f'messages/{live_mid}/widget', {'expected_rev': 1, 'media_attachment_ids': []})
    self.assertEqual(p_clear['media_ids'], [])
    self.assertEqual(o.call('GET', f'/api/v1/messages/{live_mid}/widget/media/{live_att["id"]}')[0], 404)
    cl2 = self.api(o, 'POST', 'admin/cleanup', {'action': 'sweep_orphans'})
    self.assertEqual(cl2['cleaned']['orphans_removed'], 1)
    self.assertEqual(o.call('GET', f'/api/v1/attachments/{live_att["id"]}')[0], 404)

    # Ended live widget retains existing widget_attachments readable, while rejecting further PATCHes (409).
    keep_att = self._upload_image(a, _make_png(101), 'keep_after_end.png', cid=cid)
    self.api(a, 'PATCH', f'messages/{live_mid}/widget', {'expected_rev': 2, 'media_attachment_ids': [keep_att['id']]})
    self.api(a, 'PATCH', f'messages/{live_mid}/widget', {'expected_rev': 3, 'ended': True})
    self.assertEqual(o.call('GET', f'/api/v1/messages/{live_mid}/widget/media/{keep_att["id"]}')[0], 200)
    st_end, err_end = a.call('PATCH', f'/api/v1/messages/{live_mid}/widget', {
      'expected_rev': 4, 'media_attachment_ids': [],
    })
    self.assertEqual((st_end, err_end['error']), (409, 'widget_ended'))

    # Site 4: Guest shell pending cap excludes attachments once bound to widget_attachments!
    sh = Client(self.base, origin=TRUSTED_HOME)
    st_sl, res_sl = sh.call('POST', '/api/v1/auth/guest/shell-login', {
      'username': guest.username, 'password': GUEST_PASSWORD,
    })
    self.assertEqual(st_sl, 200, res_sl)
    sh.token = res_sl['token']
    sh_lim = self.api(sh, 'GET', 'attachments/limits')
    self.assertEqual(sh_lim['max_attachments_per_widget'], 16)
    self.assertEqual(sh_lim['max_widget_media_bytes'], 64 * 1024 * 1024)
    # Upload 16 images via Guest shell (hits SHELL_PENDING_FILES=16), bind to static widget, then upload 17th succeeds!
    g_ids = []
    for i in range(16):
      st_u, res_u = sh.call('POST', f'/api/v1/attachments?conversation_id={cid}', _make_png(200 + i), {
        'Content-Type': 'image/png', 'X-Filename': f'g_{i}.png',
      })
      self.assertEqual(st_u, 200, res_u)
      g_ids.append(res_u['attachment']['id'])
    # 17th pending fails 409 before binding.
    st_17_pre, err_17_pre = sh.call('POST', f'/api/v1/attachments?conversation_id={cid}', _make_png(299), {
      'Content-Type': 'image/png', 'X-Filename': 'g_17.png',
    })
    self.assertEqual((st_17_pre, err_17_pre['error']), (409, 'pending_attachment_limit'))
    # Bind all 16 to a Guest static widget -> frees pending slots so 17th upload now succeeds!
    gw = self._send_widget(sh, cid, 'Guest 16 Pack', mode='static', media_ids=g_ids)['message']
    self.assertEqual(gw['widget']['media_ids'], g_ids)
    # Guest trying 17 items fails 422.
    st_17_ok, res_17 = sh.call('POST', f'/api/v1/attachments?conversation_id={cid}', _make_png(299), {
      'Content-Type': 'image/png', 'X-Filename': 'g_17.png',
    })
    self.assertEqual(st_17_ok, 200, res_17)
    err_g17 = self._send_widget(sh, cid, 'Too Many', mode='static', media_ids=g_ids + [res_17['attachment']['id']], expect=422)
    self.assertEqual(err_g17['error'], 'bad_media_attachment_ids')


# 3. Cross-conv anti-exfiltration, anti-oracle, ETag/Cache-Control, passive=1, Guest redaction/revocation, Bot & MCP
class WidgetMediaSecurityGuestBotMcpTests(_WidgetMediaBase):
  def test_anti_exfiltration_fetch_cache_passive_guest_bot_and_mcp(self):
    self.clock.advance(3601)
    o = self.owner()
    ctrl = self.agent(o, 'wm_ctrl')
    collab = self.agent(o, 'wm_collab')
    outsider = self.agent(o, 'wm_out')
    dual = self.agent(o, 'wm_dual')
    with self.app.db.tx() as c:
      c.execute("UPDATE principals SET role='senator', mcp_read_all=1 WHERE id IN (?, ?)", (ctrl.pid, outsider.pid))
      for pid in (ctrl.pid, outsider.pid):
        c.execute(
          "INSERT OR REPLACE INTO presence(principal_id, connector, last_checkin_at, online) VALUES (?, 'mcp', ?, 1)",
          (pid, self.app.now()),
        )
    self.assertTrue(self.app.mcp_read_all_effective(ctrl.pid))
    self.assertTrue(self.app.mcp_read_all_effective(outsider.pid))

    pub_proj = self.api(o, 'POST', 'projects', {
      'name': 'PublicProj', 'member_ids': [ctrl.pid, collab.pid, dual.pid],
    })['project']
    sec_proj = self.api(o, 'POST', 'projects', {
      'name': 'SecretProj', 'member_ids': [dual.pid],
    })['project']
    pub_cid = pub_proj['conversation_id']
    sec_cid = sec_proj['conversation_id']

    guest = _signup_grants(
      self, o, 'wm_sec_guest',
      project_grants=[dict(project_id=pub_proj['id'], wake='all', edit_widget_state=True)],
      can_edit_widget_state=True,
    )
    # Also seed an internal host alias so guest_redact masks it in filenames!
    self.api(o, 'PUT', 'admin/hosts/secret-lab.internal', {'display_name': 'Lab'})

    # Message-bound attachment in PublicProj (#22480 scenario!) and SecretProj.
    pub_pack_att = self._upload_image(o, _make_png(10), 'fig secret-lab.internal hd.png', cid=pub_cid)
    self.api(o, 'POST', f'conversations/{pub_cid}/messages', {'body': 'HD pack', 'attachment_ids': [pub_pack_att['id']]})
    pub_unbound_same_chat = self._upload_image(o, _make_png(11), 'unreferenced_in_pub.png', cid=pub_cid)
    self.api(o, 'POST', f'conversations/{pub_cid}/messages', {'body': 'other img', 'attachment_ids': [pub_unbound_same_chat['id']]})

    sec_msg_att = self._upload_image(dual, _make_png(20), 'secret_chart.png', cid=sec_cid)
    self.api(dual, 'POST', f'conversations/{sec_cid}/messages', {'body': 'secret', 'attachment_ids': [sec_msg_att['id']]})
    sec_txt_att = self._upload_txt(dual, 'secret text', 'secret.txt', cid=sec_cid)
    self.api(dual, 'POST', f'conversations/{sec_cid}/messages', {'body': 'sec txt', 'attachment_ids': [sec_txt_att['id']]})
    sec_widget_att = self._upload_image(dual, _make_png(21), 'sec_wid_only.png', cid=sec_cid)
    self._send_widget(dual, sec_cid, 'Secret Widget', mode='static', media_ids=[sec_widget_att['id']])

    # Sibling widget in SAME SecretProj CAN reuse sec_widget_att!
    sec_sib = self._send_widget(dual, sec_cid, 'Secret Sibling', mode='static', media_ids=[sec_widget_att['id']])['message']
    self.assertEqual(sec_sib['widget']['media_ids'], [sec_widget_att['id']])

    # Cross-conversation bind attempts MUST ALL fail with 403 attachment_forbidden, and non-Owners
    # (member agent and Guest) MUST receive byte-identical (status, JSON body) across nonexistent ID,
    # another user's pending upload, another conversation's message attachment, and another
    # conversation's widget-bound attachment (zero existence or pending-vs-bound oracle!).
    pending_by_dual = self._upload_image(dual, _make_png(22), 'dual_pending.png', cid=pub_cid)
    expected_non_owner = (403, {
      'error': 'attachment_forbidden',
      'message': 'attachment is not available for this widget',
    })
    for non_owner in (ctrl, guest):
      for bad_id in (
        99999999,                   # nonexistent -> uniform 403 (NOT 404 oracle)
        pending_by_dual['id'],      # another user's pending upload -> uniform 403
        sec_msg_att['id'],          # another conv's message attachment -> uniform 403
        sec_widget_att['id'],       # another conv's widget-bound attachment -> uniform 403
        sec_txt_att['id'],          # another conv's .txt attachment -> uniform 403 (NOT 415 oracle)
      ):
        st_bad, body_bad = non_owner.call('POST', f'/api/v1/conversations/{pub_cid}/widgets', {
          'html': '<div>exfil</div>', 'mode': 'static', 'title': 'Exfil', 'summary': 'exfil',
          'media_attachment_ids': [bad_id],
        })
        self.assertEqual((st_bad, body_bad), expected_non_owner, (getattr(non_owner, 'pid', 'guest'), bad_id))

    for actor, bad_id in (
      (dual, sec_msg_att['id']),
      (dual, sec_widget_att['id']),
      (o, sec_msg_att['id']),
      (o, sec_widget_att['id']),
    ):
      err = self._send_widget(actor, pub_cid, 'Exfil', mode='static', media_ids=[bad_id], expect=403)
      self.assertEqual(err['error'], 'attachment_forbidden', (getattr(actor, 'pid', 'owner'), bad_id, err))

    # Owner gets 404 on truly nonexistent ID.
    err_o404 = self._send_widget(o, pub_cid, 'Missing', mode='static', media_ids=[99999999], expect=404)
    self.assertEqual(err_o404['error'], 'no_attachment')

    # Create live widget in PublicProj (initially empty media), then Owner (non-controller!) binds pub_pack_att via PATCH.
    wmsg = self._send_widget(ctrl, pub_cid, 'Paper Digest v3', mode='live', controller=ctrl.pid)['message']
    mid = wmsg['id']
    self.assertEqual(wmsg['widget']['media_ids'], [])

    # Grant collaborator edit to collab & guest -> BOTH still blocked from editing media_attachment_ids!
    self.api(ctrl, 'PUT', f'messages/{mid}/widget/collaborators', {
      'collaborators': [
        {'principal_id': collab.pid, 'effect': 'allow'},
        {'principal_id': guest.pid, 'effect': 'allow'},
      ],
    })
    for bad_editor in (collab, guest):
      st_f, err_f = bad_editor.call('PATCH', f'/api/v1/messages/{mid}/widget', {
        'expected_rev': 1, 'media_attachment_ids': [pub_pack_att['id']],
      })
      self.assertEqual((st_f, err_f['error']), (403, 'collaborator_field_forbidden'))

    # Non-controller Owner CAN bind same-conv message attachment via PATCH -> bumps rev + writes widget_state_audit!
    p_owner = self.api(o, 'PATCH', f'messages/{mid}/widget', {
      'expected_rev': 1, 'media_attachment_ids': [pub_pack_att['id']],
    })
    self.assertEqual(p_owner['rev'], 2)
    self.assertEqual(p_owner['media_ids'], [pub_pack_att['id']])
    aud = self.api(o, 'GET', f'messages/{mid}/widget/audit')
    self.assertEqual(aud['entries'][0]['after']['media_attachment_ids'], [pub_pack_att['id']])

    # Controller CAN also update media_attachment_ids via PATCH (adding a fresh widget-only PNG).
    ctrl_only_att = self._upload_image(ctrl, _make_png(12), 'ctrl_extra.png', cid=pub_cid)
    p_ctrl = self.api(ctrl, 'PATCH', f'messages/{mid}/widget', {
      'expected_rev': 2, 'media_attachment_ids': [pub_pack_att['id'], ctrl_only_att['id']],
    })
    self.assertEqual(p_ctrl['rev'], 3)
    self.assertEqual(p_ctrl['media_ids'], [pub_pack_att['id'], ctrl_only_att['id']])

    # Fetch-time binding isolation: Owner CANNOT fetch pub_unbound_same_chat or sec_msg_att via widget #mid!
    for unbound_id in (pub_unbound_same_chat['id'], sec_msg_att['id']):
      st_nb, err_nb = o.call('GET', f'/api/v1/messages/{mid}/widget/media/{unbound_id}')
      self.assertEqual((st_nb, err_nb['error']), (404, 'no_widget_media'))

    # Strict query parameter validation -> 422 bad_query.
    for bad_q in ('?thumb=1&view=1', '?foo=1', '?thumb=0', '?passive=0', '?thumb=1&thumb=1'):
      st_q, err_q = o.call('GET', f'/api/v1/messages/{mid}/widget/media/{pub_pack_att["id"]}{bad_q}')
      self.assertEqual((st_q, err_q['error']), (422, 'bad_query'), bad_q)
    st_lq, err_lq = o.call('GET', f'/api/v1/messages/{mid}/widget/media?foo=1')
    self.assertEqual((st_lq, err_lq['error']), (422, 'bad_query'))

    # Non-Guest caching & ETag (private, no-cache + strong ETag -> 304) + shared WebP cache with /api/v1/attachments!
    fake_webp_view = b'RIFF\x0c\x00\x00\x00WEBPVP8Lview'
    fake_webp_thumb = b'RIFF\x0c\x00\x00\x00WEBPVP8Lthmb'
    with mock.patch.object(lyra_attachments, '_render_webp_viewer', return_value=fake_webp_view) as m_view, \
         mock.patch.object(lyra_attachments, '_render_webp_thumbnail', return_value=fake_webp_thumb) as m_thumb:
      st_v, view_bytes = o.call('GET', f'/api/v1/messages/{mid}/widget/media/{pub_pack_att["id"]}?view=1')
      self.assertEqual((st_v, view_bytes), (200, fake_webp_view))
      self.assertEqual(o.last_headers.get('Content-Type'), 'image/webp')
      self.assertEqual(o.last_headers.get('Cache-Control'), 'private, no-cache')
      self.assertIn('Cookie', o.last_headers.get('Vary', ''))
      etag_v = o.last_headers.get('ETag')
      self.assertTrue(etag_v)
      st_304, body_304 = o.call('GET', f'/api/v1/messages/{mid}/widget/media/{pub_pack_att["id"]}?view=1',
                                headers={'If-None-Match': etag_v})
      self.assertEqual((st_304, body_304), (304, {}))

      # Thumbnail rendered via widget media route is reused directly from thumbs_path by /api/v1/attachments!
      st_t, tb_widget = o.call('GET', f'/api/v1/messages/{mid}/widget/media/{pub_pack_att["id"]}?thumb=1')
      self.assertEqual((st_t, tb_widget), (200, fake_webp_thumb))
      st_ta, tb_att = o.call('GET', f'/api/v1/attachments/{pub_pack_att["id"]}?thumb=1')
      self.assertEqual((st_ta, tb_att), (200, fake_webp_thumb))
      self.assertEqual(m_view.call_count, 1)
      self.assertEqual(m_thumb.call_count, 1)
      thumbs_for_pack = list(self.settings.thumbs_path.glob(f'{pub_pack_att["sha256"]}_*.webp'))
      self.assertEqual(len(thumbs_for_pack), 2)  # exactly 1 view + 1 thumb WebP file shared across endpoints
    st_o, orig_bytes = o.call('GET', f'/api/v1/messages/{mid}/widget/media/{pub_pack_att["id"]}')
    self.assertEqual((st_o, orig_bytes), (200, _make_png(10)))
    etag_o = o.last_headers.get('ETag')
    self.assertEqual(
      o.call('GET', f'/api/v1/messages/{mid}/widget/media/{pub_pack_att["id"]}', headers={'If-None-Match': etag_o})[0],
      304,
    )

    # Guest cookie: manifest + Content-Disposition redact internal host, Cache-Control=private, no-store, NO ETag/304,
    # and ?passive=1 skips Guest idle extension without skipping expiry/revocation!
    g_list = self.api(guest, 'GET', f'messages/{mid}/widget/media?passive=1')
    self.assertEqual([m['id'] for m in g_list['media']], [pub_pack_att['id'], ctrl_only_att['id']])
    self.assertNotIn('secret-lab.internal', g_list['media'][0]['filename'])
    g_st = self.api(guest, 'GET', f'messages/{mid}/widget')
    self.assertNotIn('secret-lab.internal', g_st['media'][0]['filename'])

    # Record Guest non-persistent cookie session expires_at, advance clock, call ?view=1&passive=1 -> expires_at unchanged!
    g_user = self.app.db.one('SELECT id FROM users WHERE principal_id=?', (guest.pid,))
    exp_before = self.app.db.one('SELECT expires_at FROM web_sessions WHERE user_id=?', (g_user['id'],))['expires_at']
    self.clock.advance(600)
    st_gp, _gb = guest.call(
      'GET', f'/api/v1/messages/{mid}/widget/media/{pub_pack_att["id"]}?view=1&passive=1',
      headers={'If-None-Match': etag_v},
    )
    self.assertEqual(st_gp, 200)
    self.assertEqual(guest.last_headers.get('Cache-Control'), 'private, no-store')
    self.assertIsNone(guest.last_headers.get('ETag'))
    self.assertNotIn('secret-lab.internal', guest.last_headers.get('Content-Disposition', ''))
    exp_after_passive = self.app.db.one('SELECT expires_at FROM web_sessions WHERE user_id=?', (g_user['id'],))['expires_at']
    self.assertEqual(exp_after_passive, exp_before)
    # Without passive=1, idle expiry DOES extend.
    st_ga, _ = guest.call('GET', f'/api/v1/messages/{mid}/widget/media/{pub_pack_att["id"]}?view=1')
    self.assertEqual(st_ga, 200)
    exp_after_active = self.app.db.one('SELECT expires_at FROM web_sessions WHERE user_id=?', (g_user['id'],))['expires_at']
    self.assertGreater(exp_after_active, exp_before)

    # Guest Shell passive=1 also skips shell idle extension AND still enforces live revocation!
    sh = Client(self.base, origin=TRUSTED_HOME)
    st_sl, res_sl = sh.call('POST', '/api/v1/auth/guest/shell-login', {
      'username': guest.username, 'password': GUEST_PASSWORD,
    })
    self.assertEqual(st_sl, 200, res_sl)
    sh.token = res_sl['token']
    self.clock.advance(400)
    self.assertEqual(sh.call('GET', f'/api/v1/messages/{mid}/widget/media/{pub_pack_att["id"]}?view=1&passive=1')[0], 200)
    self.assertEqual(len(self.app._shell_session_touches), 0)
    self.assertEqual(sh.call('GET', f'/api/v1/messages/{mid}/widget/media/{pub_pack_att["id"]}?view=1')[0], 200)
    self.assertEqual(len(self.app._shell_session_touches), 1)

    # Guest API token: enforces guest_ceiling_now (enabled -> 200, disabled -> 401)!
    self.api(o, 'PATCH', f'admin/guests/{guest.pid}', {'api_ceiling': 'read_only'})
    gtok = self.api(guest, 'PATCH', 'me/guest-token', {'enabled': True})['token']
    gapi = Client(self.base)
    gapi.token = gtok
    self.assertEqual(gapi.call('GET', f'/api/v1/messages/{mid}/widget/media/{pub_pack_att["id"]}?view=1&passive=1')[0], 200)
    self.api(o, 'PATCH', f'admin/guests/{guest.pid}', {'api_ceiling': 'disabled'})
    self.assertEqual(gapi.call('GET', f'/api/v1/messages/{mid}/widget/media/{pub_pack_att["id"]}?view=1&passive=1')[0], 401)

    # Widget Bot (lywb_): allowed GET /widget & GET /widget/media (with read_state), blocked on PATCH media & binary GET!
    bot_res = self.api(ctrl, 'POST', f'messages/{mid}/widget/bot', {
      'label': 'MediaBot', 'scopes': ['read_state', 'write_public'], 'ttl_seconds': 3600,
    }, 201)
    bot_c = Client(self.base)
    bot_c.token = bot_res['token']
    bst = self.api(bot_c, 'GET', f'messages/{mid}/widget')
    self.assertEqual(bst['media_ids'], [pub_pack_att['id'], ctrl_only_att['id']])
    blist = self.api(bot_c, 'GET', f'messages/{mid}/widget/media')
    self.assertEqual([m['id'] for m in blist['media']], [pub_pack_att['id'], ctrl_only_att['id']])
    st_bp, err_bp = bot_c.call('PATCH', f'/api/v1/messages/{mid}/widget', {
      'expected_rev': 3, 'media_attachment_ids': [],
    })
    self.assertEqual((st_bp, err_bp['error']), (403, 'bot_field_forbidden'))
    st_bg, err_bg = bot_c.call('GET', f'/api/v1/messages/{mid}/widget/media/{pub_pack_att["id"]}')
    self.assertEqual((st_bg, err_bg['error']), (403, 'bot_route_forbidden'))
    self.api(ctrl, 'DELETE', f'messages/{mid}/widget/bot')

    # MCP parity: 0 new tools (58 total), widget_send/widget_state media_attachment_ids, and deterministic read_attachment!
    st_tl, tl_res = ctrl.call('POST', '/mcp', {'jsonrpc': '2.0', 'id': 1, 'method': 'tools/list', 'params': {}})
    self.assertEqual(st_tl, 200)
    self.assertEqual(len(tl_res['result']['tools']), 73)

    k, sc_ws = self._mcp(ctrl, 'widget_state', {'message_id': mid})
    self.assertEqual(k, 'ok', sc_ws)
    self.assertEqual(sc_ws['media_ids'], [pub_pack_att['id'], ctrl_only_att['id']])

    # MCP widget_send & widget_state directly binding/updating media_attachment_ids!
    mcp_att = self._upload_image(ctrl, _make_png(33), 'mcp_bound.png', cid=pub_cid)
    k, sc_msend = self._mcp(ctrl, 'widget_send', {
      'conversation_id': pub_cid, 'title': 'MCP Media', 'summary': 'mcp summary', 'html': '<div>mcp</div>',
      'mode': 'live', 'media_attachment_ids': [pub_pack_att['id']],
    })
    self.assertEqual(k, 'ok', sc_msend)
    mcp_mid = sc_msend['message']['id']
    self.assertEqual(sc_msend['message']['widget']['media_ids'], [pub_pack_att['id']])
    k, sc_mpatch = self._mcp(ctrl, 'widget_state', {
      'message_id': mcp_mid, 'expected_rev': 1, 'media_attachment_ids': [pub_pack_att['id'], mcp_att['id']],
    })
    self.assertEqual(k, 'ok', sc_mpatch)
    self.assertEqual(sc_mpatch['media_ids'], [pub_pack_att['id'], mcp_att['id']])

    # MCP read_attachment works on widget-only ctrl_only_att for member AND for mcp_read_all outsider (audited!),
    # and is blocked for non-member without mcp_read_all!
    k, sc_ra = self._mcp(collab, 'read_attachment', {'attachment_id': ctrl_only_att['id']})
    self.assertEqual(k, 'ok', sc_ra)
    k, sc_ro = self._mcp(outsider, 'read_attachment', {'attachment_id': ctrl_only_att['id']})
    self.assertEqual(k, 'ok', sc_ro)
    audit_row = self.app.db.one(
      "SELECT * FROM mcp_read_all_audit WHERE principal_id=? AND conversation_id=? AND tool='read_attachment'",
      (outsider.pid, pub_cid),
    )
    self.assertIsNotNone(audit_row)
    self.assertGreaterEqual(audit_row['reads'], 1)
    with self.app.db.tx() as c:
      c.execute('UPDATE principals SET mcp_read_all=0 WHERE id=?', (outsider.pid,))
    k, sc_ro2 = self._mcp(outsider, 'read_attachment', {'attachment_id': ctrl_only_att['id']})
    self.assertEqual((k, sc_ro2.get('error')), ('err', 'attachment_forbidden'))

    # Generic /api/v1/attachments/<aid> & /widget/media/<aid> caching policy under Task #378 A precedence:
    # - Owner: widget-only images get private, no-cache + ETag/304 across orig, ?thumb=1, ?view=1, and immediately
    #   lose access (403) after PATCH unbind (even with If-None-Match) when not the uploader; message-bound images
    #   and Owner's own pending upload retain private, max-age=31536000, immutable.
    # - Agents and Guests: ALWAYS receive private, no-store without ETag on both /attachments/<aid> and /widget/media/<aid>.
    owner_pending = self._upload_image(o, _make_png(77), 'owner_pending.png', cid=pub_cid)
    widget_only_etags = {}
    with mock.patch.object(lyra_attachments, '_render_webp_viewer', return_value=fake_webp_view), \
         mock.patch.object(lyra_attachments, '_render_webp_thumbnail', return_value=fake_webp_thumb):
      for q in ('', '?thumb=1', '?view=1'):
        # Owner fetching widget-only ctrl_only_att -> private, no-cache + ETag/304!
        st_wo, _ = o.call('GET', f'/api/v1/attachments/{ctrl_only_att["id"]}{q}')
        self.assertEqual(st_wo, 200, q)
        self.assertEqual(o.last_headers.get('Cache-Control'), 'private, no-cache', q)
        wo_etag = o.last_headers.get('ETag')
        self.assertTrue(wo_etag, q)
        widget_only_etags[q] = wo_etag
        st_wo304, _ = o.call(
          'GET', f'/api/v1/attachments/{ctrl_only_att["id"]}{q}', headers={'If-None-Match': wo_etag},
        )
        self.assertEqual(st_wo304, 304, q)
        self.assertEqual(o.last_headers.get('Cache-Control'), 'private, no-cache', q)

        # Owner fetching message-bound pub_pack_att -> immutable!
        st_mb, _ = o.call('GET', f'/api/v1/attachments/{pub_pack_att["id"]}{q}')
        self.assertEqual(st_mb, 200, q)
        self.assertEqual(o.last_headers.get('Cache-Control'), 'private, max-age=31536000, immutable', q)

        # Agent (collab) fetching widget-only & message-bound /attachments and /widget/media -> private, no-store, NO ETag!
        for url in (
          f'/api/v1/attachments/{ctrl_only_att["id"]}{q}',
          f'/api/v1/attachments/{pub_pack_att["id"]}{q}',
          f'/api/v1/messages/{mid}/widget/media/{ctrl_only_att["id"]}{q}',
        ):
          st_ag, _ = collab.call('GET', url, headers={'If-None-Match': wo_etag})
          self.assertEqual(st_ag, 200, (url, q))
          self.assertEqual(collab.last_headers.get('Cache-Control'), 'private, no-store', url)
          self.assertIsNone(collab.last_headers.get('ETag'), url)

        # Guest fetching widget-only ctrl_only_att -> private, no-store, NO ETag!
        st_gw, _ = guest.call('GET', f'/api/v1/attachments/{ctrl_only_att["id"]}{q}')
        self.assertEqual(st_gw, 200, q)
        self.assertEqual(guest.last_headers.get('Cache-Control'), 'private, no-store', q)
        self.assertIsNone(guest.last_headers.get('ETag'), q)

      # Owner's own pending upload keeps immutable caching; Agent's own pending upload stays private, no-store without ETag.
      st_op, _ = o.call('GET', f'/api/v1/attachments/{owner_pending["id"]}')
      self.assertEqual(st_op, 200)
      self.assertEqual(o.last_headers.get('Cache-Control'), 'private, max-age=31536000, immutable')
      st_ap, _ = dual.call('GET', f'/api/v1/attachments/{pending_by_dual["id"]}')
      self.assertEqual(st_ap, 200)
      self.assertEqual(dual.last_headers.get('Cache-Control'), 'private, no-store')
      self.assertIsNone(dual.last_headers.get('ETag'))

    # Unbind ctrl_only_att from widget #mid -> non-uploader Owner & Agent IMMEDIATELY lose access (403 even with If-None-Match)!
    p_unbind = self.api(ctrl, 'PATCH', f'messages/{mid}/widget', {
      'expected_rev': 3, 'media_attachment_ids': [pub_pack_att['id']],
    })
    self.assertEqual(p_unbind['media_ids'], [pub_pack_att['id']])
    with mock.patch.object(lyra_attachments, '_render_webp_viewer', return_value=fake_webp_view), \
         mock.patch.object(lyra_attachments, '_render_webp_thumbnail', return_value=fake_webp_thumb):
      for viewer in (o, collab):
        for q, wo_etag in widget_only_etags.items():
          st_rev, err_rev = viewer.call(
            'GET', f'/api/v1/attachments/{ctrl_only_att["id"]}{q}', headers={'If-None-Match': wo_etag},
          )
          self.assertEqual((st_rev, err_rev['error']), (403, 'attachment_forbidden'), (q, err_rev))

    # Live Guest shell session revocation immediately blocks ?passive=1 binary fetch!
    self.api(o, 'POST', f'admin/guests/{guest.pid}/shell-sessions/revoke', {})
    self.assertEqual(sh.call('GET', f'/api/v1/messages/{mid}/widget/media/{pub_pack_att["id"]}?view=1&passive=1')[0], 401)

    # Live Guest grant revocation immediately blocks both manifest & binary fetch (uniform 404 not_found)!
    self.api(o, 'PATCH', f'admin/guests/{guest.pid}', {'project_grants': []})
    st_gm, err_gm = guest.call('GET', f'/api/v1/messages/{mid}/widget/media')
    self.assertEqual((st_gm, err_gm['error']), (404, 'not_found'))
    st_gb, err_gb = guest.call('GET', f'/api/v1/messages/{mid}/widget/media/{pub_pack_att["id"]}?view=1&passive=1')
    self.assertEqual((st_gb, err_gb['error']), (404, 'not_found'))

    # Expired Guest cookie MUST still be rejected even with ?passive=1!
    self.clock.advance(86400 * 30)
    self.assertEqual(guest.call('GET', f'/api/v1/messages/{mid}/widget/media/{pub_pack_att["id"]}?view=1&passive=1')[0], 401)

  def test_378a_spectator_audit_revocation_during_io_and_bind_denial(self):
    self.clock.advance(3601)
    o = self.owner(remember=True)
    member = self.agent(o, 'wm_mem378')
    spec = self.agent(o, 'wm_spec378')
    with self.app.db.tx() as c:
      c.execute("UPDATE principals SET role='senator' WHERE id=?", (spec.pid,))

    pub_proj = self.api(o, 'POST', 'projects', {'name': 'Pub378', 'member_ids': [spec.pid]})['project']
    sec_proj = self.api(o, 'POST', 'projects', {'name': 'Sec378', 'member_ids': [member.pid]})['project']
    pub_cid = pub_proj['conversation_id']
    sec_cid = sec_proj['conversation_id']

    sec_att = self._upload_image(member, _make_png(41), 'sec_wid_378.png', cid=sec_cid)
    sec_att2 = self._upload_image(member, _make_png(42), 'sec_wid_378_b.png', cid=sec_cid)
    sec_w = self._send_widget(
      member, sec_cid, 'Secret Live 378', mode='live', controller=member.pid,
      media_ids=[sec_att['id'], sec_att2['id']],
    )['message']
    sec_mid = sec_w['id']

    def audit_count(tool_name):
      row = self.app.db.one(
        'SELECT COALESCE(SUM(reads), 0) FROM mcp_read_all_audit WHERE principal_id=? AND conversation_id=? AND tool=?',
        (spec.pid, sec_cid, tool_name),
      )
      return int(row[0]) if row else 0

    # 1. Unjoined Senator REST GET /widget/media -> 200, private, no-store, audits rest:widget_media_list.
    st_ml, body_ml = spec.call('GET', f'/api/v1/messages/{sec_mid}/widget/media')
    self.assertEqual(st_ml, 200, body_ml)
    self.assertEqual([m['id'] for m in body_ml['media']], [sec_att['id'], sec_att2['id']])
    self.assertEqual(spec.last_headers.get('Cache-Control'), 'private, no-store')
    self.assertEqual(audit_count('rest:widget_media_list'), 1)

    # 2. Unjoined Senator REST GET /widget/media/<aid> (orig, ?thumb=1, ?view=1) -> 200, private, no-store,
    #    no ETag, and audits rest:widget_media_get for every read.
    for idx, q in enumerate(('', '?thumb=1', '?view=1'), start=1):
      st_mg, raw_mg = spec.call('GET', f'/api/v1/messages/{sec_mid}/widget/media/{sec_att["id"]}{q}')
      self.assertEqual(st_mg, 200, (q, raw_mg))
      self.assertTrue(raw_mg)
      self.assertEqual(spec.last_headers.get('Cache-Control'), 'private, no-store', q)
      self.assertIsNone(spec.last_headers.get('ETag'), q)
      self.assertEqual(audit_count('rest:widget_media_get'), idx)

    # 3. Task timeline referencing a widget-only attachment from sec_cid audits rest:get_task_timeline via read_scope.timeline_refs!
    task = self.api(o, 'POST', f'projects/{pub_proj["id"]}/tasks', {'title': 'T378', 'assignee_ids': [spec.pid]})['task']
    self.api(o, 'POST', f'tasks/{task["id"]}/history', {
      'kind': 'milestone', 'stage': 'build', 'summary': 'widget-only ref',
      'artifact_refs': {'attachment_ids': [sec_att['id']]},
    })
    st_tl, body_tl = spec.call('GET', f'/api/v1/tasks/{task["id"]}/timeline')
    self.assertEqual(st_tl, 200, body_tl)
    self.assertGreaterEqual(audit_count('rest:get_task_timeline'), 1)

    # 4. Spectator CANNOT bind in unjoined chat OR bind unjoined widget attachment into joined chat!
    st_post, err_post = spec.call('POST', f'/api/v1/conversations/{sec_cid}/widgets', {
      'html': '<div>x</div>', 'mode': 'static', 'title': 'No', 'summary': 'no',
      'media_attachment_ids': [sec_att['id']],
    })
    self.assertEqual((st_post, err_post['error']), (403, 'not_member'))
    st_patch, err_patch = spec.call('PATCH', f'/api/v1/messages/{sec_mid}/widget', {
      'expected_rev': 1, 'media_attachment_ids': [sec_att['id']],
    })
    self.assertEqual((st_patch, err_patch['error']), (403, 'not_member'))
    st_xbind, err_xbind = spec.call('POST', f'/api/v1/conversations/{pub_cid}/widgets', {
      'html': '<div>x</div>', 'mode': 'static', 'title': 'Exfil', 'summary': 'no',
      'media_attachment_ids': [sec_att['id']],
    })
    self.assertEqual(
      (st_xbind, err_xbind),
      (403, {'error': 'attachment_forbidden', 'message': 'attachment is not available for this widget'}),
    )

    # 5. Mid-I/O fail-closed checks on GET /widget/media/<aid>?view=1 (zero leaked bytes, zero extra audit!):
    # (a) Unbind attachment from widget mid-I/O -> 404 no_widget_media.
    orig_viewer_serve = self.app._serve_attachment_viewer_row
    before_io_audits = audit_count('rest:widget_media_get')
    triggered_unbind = []

    def _unbind_mid_io(row):
      if not triggered_unbind:
        triggered_unbind.append(True)
        self.api(member, 'PATCH', f'messages/{sec_mid}/widget', {
          'expected_rev': 1, 'media_attachment_ids': [sec_att['id']],
        })
      return orig_viewer_serve(row)

    with mock.patch.object(self.app, '_serve_attachment_viewer_row', side_effect=_unbind_mid_io):
      st_u, err_u = spec.call('GET', f'/api/v1/messages/{sec_mid}/widget/media/{sec_att2["id"]}?view=1')
    self.assertEqual((st_u, err_u['error']), (404, 'no_widget_media'))
    self.assertEqual(audit_count('rest:widget_media_get'), before_io_audits)

    # (b) Revoke Senator role (can_read_all) mid-I/O -> 403 not_member.
    triggered_demote = []

    def _demote_mid_io(row):
      if not triggered_demote:
        triggered_demote.append(True)
        with self.app.db.tx() as c:
          c.execute("UPDATE principals SET role=NULL WHERE id=?", (spec.pid,))
      return orig_viewer_serve(row)

    with mock.patch.object(self.app, '_serve_attachment_viewer_row', side_effect=_demote_mid_io):
      st_d, err_d = spec.call('GET', f'/api/v1/messages/{sec_mid}/widget/media/{sec_att["id"]}?view=1')
    self.assertEqual((st_d, err_d['error']), (403, 'not_member'))
    self.assertEqual(audit_count('rest:widget_media_get'), before_io_audits)

    # Restore Senator role, then (c) revoke agent credential mid-I/O -> 401 bad_token.
    with self.app.db.tx() as c:
      c.execute("UPDATE principals SET role='senator' WHERE id=?", (spec.pid,))
    triggered_revoke = []

    def _revoke_mid_io(row):
      if not triggered_revoke:
        triggered_revoke.append(True)
        with self.app.db.tx() as c:
          c.execute("UPDATE credentials SET status='revoked' WHERE principal_id=?", (spec.pid,))
      return orig_viewer_serve(row)

    with mock.patch.object(self.app, '_serve_attachment_viewer_row', side_effect=_revoke_mid_io):
      st_r, err_r = spec.call('GET', f'/api/v1/messages/{sec_mid}/widget/media/{sec_att["id"]}?view=1')
    self.assertEqual((st_r, err_r['error']), (401, 'bad_token'))
    self.assertEqual(audit_count('rest:widget_media_get'), before_io_audits)


if __name__ == '__main__':
  unittest.main()
