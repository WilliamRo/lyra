"""Task #424 backend tests: Schema v63 migration, downgrade_v62, widget comments API,
guest projection, MCP enum, comments_widget_v1 capability, and locked WIDGET_FRAME_CSP.
"""

from contextlib import closing
import importlib.util
import json
import os
from pathlib import Path
import sqlite3
import stat
import sys
import tempfile
import unittest

TESTS = Path(__file__).resolve().parent
ROOT = TESTS.parents[1]
if str(TESTS) not in sys.path:
  sys.path.insert(0, str(TESTS))
if str(TESTS.parent) not in sys.path:
  sys.path.insert(0, str(TESTS.parent))

from lyra_server import mcp_tools  # noqa: E402
from lyra_server.db import Database, SCHEMA_VERSION  # noqa: E402
from lyra_server.guest_views import guest_comment_thread  # noqa: E402
from lyra_server.web import WIDGET_FRAME_CSP  # noqa: E402
from schema_fixtures import as_v62  # noqa: E402
from test_server import ServerCase  # noqa: E402


EXPECTED_WIDGET_FRAME_CSP = (
  "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data: blob:; "
  "font-src data:; connect-src 'none'; form-action 'none'; base-uri 'none'; "
  "frame-src 'none'; child-src 'none'; worker-src 'none'; object-src 'none'; media-src 'none'; "
  "frame-ancestors 'self'; require-trusted-types-for 'script'; trusted-types lw-boot default"
)


def _load_script(name):
  path = ROOT / 'scripts' / f'{name}.py'
  spec = importlib.util.spec_from_file_location(f'lyra_script_{name}', path)
  mod = importlib.util.module_from_spec(spec)
  spec.loader.exec_module(mod)
  return mod


def _comment_indexes(conn):
  return {
    r[0] for r in conn.execute(
      "SELECT name FROM sqlite_master WHERE type='index' AND tbl_name='comment_threads' AND name LIKE 'ix_comment_threads_%'"
    ).fetchall()
  }


class Task424WidgetCommentsTests(ServerCase):
  def _make_widget(self, actor, cid, *, html='<p>Widget body text</p>', summary='Widget summary', mode='live'):
    return self.api(actor, 'POST', f'conversations/{cid}/widgets', {
      'mode': mode, 'title': 'Demo', 'summary': summary, 'html': html, 'public': {},
    }, 201)['message']

  def _setup_group_with_guest(self, tag='a'):
    owner = self.owner()
    pm = self.agent(owner, f'pm424_{tag}')
    worker = self.agent(owner, f'worker424_{tag}')
    obs = self.agent(owner, f'obs424_{tag}')
    with self.app.db.tx() as c:
      c.execute("UPDATE principals SET role='senator' WHERE id=?", (obs.pid,))
    proj = self.api(owner, 'POST', 'projects', {
      'name': f'W424_{tag}', 'pm_principal_id': pm.pid, 'member_ids': [pm.pid, worker.pid],
    }, 200)['project']
    cid = proj['conversation_id']
    return owner, pm, worker, obs, proj, cid

  def test_locked_widget_frame_csp_and_capability_and_mcp_enum(self):
    self.assertEqual(SCHEMA_VERSION, 80)
    self.assertEqual(WIDGET_FRAME_CSP, EXPECTED_WIDGET_FRAME_CSP)
    self.assertTrue(self.app.guest_capabilities(shell=True).get('comments_widget_v1'))
    self.assertNotIn('comments_widget_v1', self.app.guest_capabilities(shell=False))

    tool = next(t for t in mcp_tools.MCP_TOOLS if t['name'] == 'create_comment_thread')
    props = tool['inputSchema']['properties']
    self.assertEqual(props['anchor_kind']['enum'], ['body', 'question_card', 'widget'])
    self.assertIn('anchor_section', props)

  def test_empty_db_v62_v63_roundtrip_and_populated_migration(self):
    script = _load_script('downgrade_v62')

    def to_v63(path):
      for step in ('downgrade_v79', 'downgrade_v78', 'downgrade_v77', 'downgrade_v76', 'downgrade_v75', 'downgrade_v74', 'downgrade_v73', 'downgrade_v72', 'downgrade_v71', 'downgrade_v70', 'downgrade_v69', 'downgrade_v68', 'downgrade_v67', 'downgrade_v66', 'downgrade_v65', 'downgrade_v64', 'downgrade_v63'):
        self.assertEqual(_load_script(step).main([str(path), '--yes']), 0)
    with tempfile.TemporaryDirectory() as tmp:
      # 1. Empty DB rehearsal: current -> v63 -> v62 -> current, twice.
      empty = Path(tmp) / 'empty.sqlite'
      with closing(Database(empty)) as db:
        self.assertEqual(db._version(), 80)
        self.assertEqual(db.one('PRAGMA user_version')[0], 80)
        self.assertEqual(db.one("SELECT value FROM meta WHERE key='schema_version'")[0], '80')
        self.assertEqual(_comment_indexes(db.conn), {'ix_comment_threads_parent', 'ix_comment_threads_conv'})
      for _ in range(2):
        to_v63(empty)
        self.assertEqual(script.main([str(empty), '--dry-run']), 0)
        self.assertEqual(script.main([str(empty), '--yes']), 0)
        with closing(sqlite3.connect(empty)) as raw:
          self.assertEqual(raw.execute('PRAGMA user_version').fetchone()[0], 62)
          self.assertEqual(raw.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0], '62')
          self.assertEqual(_comment_indexes(raw), {'ix_comment_threads_parent', 'ix_comment_threads_conv'})
          self.assertEqual(raw.execute('PRAGMA foreign_key_check').fetchall(), [])
        with closing(Database(empty)) as upgraded:
          self.assertEqual(upgraded._version(), 80)
          self.assertEqual(upgraded.one('PRAGMA user_version')[0], 80)
          self.assertEqual(_comment_indexes(upgraded.conn), {'ix_comment_threads_parent', 'ix_comment_threads_conv'})
          self.assertEqual(upgraded.all('PRAGMA foreign_key_check'), [])

      # 2. Populated v62 -> v63 migration preserves threads, replies, and participant grants.
      owner, pm, _worker, obs, _proj, cid = self._setup_group_with_guest('mig')
      wmsg = self._make_widget(pm, cid, html='<p>Alpha widget quote</p>', summary='Widget summary text')
      body_res = self.api(owner, 'POST', f"messages/{wmsg['id']}/comments", {
        'quote_text': 'summary text', 'body': f'@{obs.handle} check summary',
      })
      body_tid = body_res['thread']['id']
      self.api(obs, 'POST', f'comments/{body_tid}/messages', {'body': 'Observer reply'})

      mig = Path(tmp) / 'mig.sqlite'
      with closing(sqlite3.connect(mig)) as dest:
        with self.app.db.lock:
          self.app.db.conn.backup(dest)
      as_v62(mig)
      with closing(Database(mig)) as db:
        self.assertEqual(db._version(), 80)
        self.assertEqual(db.one('PRAGMA user_version')[0], 80)
        self.assertEqual(_comment_indexes(db.conn), {'ix_comment_threads_parent', 'ix_comment_threads_conv'})
        self.assertEqual(db.all('PRAGMA foreign_key_check'), [])
        self.assertEqual(db.one('PRAGMA integrity_check')[0], 'ok')
        self.assertEqual(db.one('SELECT COUNT(*) FROM comment_threads WHERE id=?', (body_tid,))[0], 1)
        self.assertEqual(db.one('SELECT COUNT(*) FROM messages WHERE comment_thread_id=?', (body_tid,))[0], 2)
        self.assertEqual(db.one('SELECT principal_id FROM comment_thread_participants WHERE thread_id=?', (body_tid,))[0], obs.pid)
        # CHECK constraint rejects anchor_section > 80 chars.
        with self.assertRaises(sqlite3.IntegrityError):
          with db.tx() as c:
            c.execute('UPDATE comment_threads SET anchor_section=? WHERE id=?', ('x' * 81, body_tid))

      # 3. Populated v63 with widget comment -> downgrade_v62 requires --force --export, preserves rows & grants.
      w_res = self.api(owner, 'POST', f"messages/{wmsg['id']}/comments", {
        'quote_text': 'Alpha widget quote', 'anchor_kind': 'widget',
        'anchor_section': 'Methods', 'body': f'@{obs.handle} widget note',
      })
      w_tid = w_res['thread']['id']
      w_sha = wmsg['widget']['bundle_sha256']
      pop = Path(tmp) / 'pop.sqlite'
      with closing(sqlite3.connect(pop)) as dest:
        with self.app.db.lock:
          self.app.db.conn.backup(dest)
      to_v63(pop)
      self.assertEqual(script.main([str(pop), '--dry-run']), 0)
      self.assertEqual(script.main([str(pop), '--yes']), 2)
      exp = Path(tmp) / 'export_v63.json'
      self.assertEqual(script.main([str(pop), '--yes', '--force', '--export', str(exp)]), 0)
      if os.name == 'posix':
        self.assertEqual(stat.S_IMODE(exp.stat().st_mode), 0o600)
      payload = json.loads(exp.read_text('utf-8'))
      self.assertEqual(payload['schema_version'], 63)
      self.assertEqual(payload['comment_threads'], [{
        'id': w_tid, 'anchor_kind': 'widget', 'anchor_section': 'Methods', 'parent_body_sha': w_sha,
      }])
      with closing(sqlite3.connect(pop)) as raw:
        self.assertEqual(raw.execute('PRAGMA user_version').fetchone()[0], 62)
        self.assertEqual(_comment_indexes(raw), {'ix_comment_threads_parent', 'ix_comment_threads_conv'})
        self.assertEqual(raw.execute('PRAGMA foreign_key_check').fetchall(), [])
        self.assertEqual(raw.execute('SELECT anchor_kind FROM comment_threads WHERE id=?', (w_tid,)).fetchone()[0], 'body')
        self.assertEqual(raw.execute('SELECT COUNT(*) FROM comment_thread_participants WHERE thread_id=?', (w_tid,)).fetchone()[0], 1)
        self.assertEqual(raw.execute('SELECT COUNT(*) FROM messages WHERE comment_thread_id=?', (w_tid,)).fetchone()[0], 1)
      with closing(Database(pop)) as reup:
        self.assertEqual(reup._version(), 80)
        self.assertEqual(reup.one('PRAGMA user_version')[0], 80)
        self.assertEqual(_comment_indexes(reup.conn), {'ix_comment_threads_parent', 'ix_comment_threads_conv'})
        self.assertEqual(reup.all('PRAGMA foreign_key_check'), [])

  def test_widget_comment_validation_inference_guest_projection_and_mcp(self):
    owner, pm, _worker, _obs, proj, cid = self._setup_group_with_guest('val')
    text_msg = self.api(pm, 'POST', f'conversations/{cid}/messages', {'body': 'Plain text message'})['message']
    self.assertEqual(owner.call('POST', f"/api/v1/messages/{text_msg['id']}/comments", {
      'quote_text': 'Plain text', 'anchor_kind': 'widget', 'body': 'No',
    })[0], 422)
    self.assertEqual(owner.call('POST', f"/api/v1/messages/{text_msg['id']}/comments", {
      'quote_text': 'Plain text', 'anchor_section': 'Methods', 'body': 'No',
    })[0], 422)

    wmsg = self._make_widget(pm, cid, html='<p>Deep widget clause</p>', summary='Visible summary')
    mid = wmsg['id']
    sha = wmsg['widget']['bundle_sha256']
    client_sha = 'a' * 64

    # Invalid parent_body_sha & oversized anchor_section & credential rejection.
    self.assertEqual(owner.call('POST', f'/api/v1/messages/{mid}/comments', {
      'quote_text': 'Deep widget', 'anchor_kind': 'widget', 'parent_body_sha': 'not-a-sha', 'body': 'Bad',
    })[0], 422)
    self.assertEqual(owner.call('POST', f'/api/v1/messages/{mid}/comments', {
      'quote_text': 'Deep widget', 'anchor_kind': 'widget', 'anchor_section': 's' * 81, 'body': 'Bad',
    })[0], 422)
    self.assertEqual(owner.call('POST', f'/api/v1/messages/{mid}/comments', {
      'quote_text': 'Deep widget', 'anchor_kind': 'widget',
      'anchor_section': 'sk-' + 'proj-' + '1234567890abcdefghijklmnop', 'body': 'Bad',
    })[0], 422)

    # Explicit client hash is preserved.
    explicit = self.api(owner, 'POST', f'messages/{mid}/comments', {
      'quote_text': 'Deep widget clause', 'anchor_kind': 'widget',
      'anchor_section': '  Results   Tab  ', 'parent_body_sha': client_sha, 'body': 'Note 1',
    })['thread']
    self.assertEqual(explicit['anchor_kind'], 'widget')
    self.assertEqual(explicit['anchor_section'], 'Results Tab')
    self.assertEqual(explicit['parent_body_sha'], client_sha)

    # Omitted anchor_kind on quote NOT in body auto-infers 'widget' and defaults hash to bundle_sha256.
    inferred = self.api(pm, 'POST', f'messages/{mid}/comments', {
      'quote_text': 'Deep widget', 'body': 'Agent note',
    })['thread']
    self.assertEqual(inferred['anchor_kind'], 'widget')
    self.assertEqual(inferred['parent_body_sha'], sha)

    # Omitted anchor_kind on quote IN message body stays 'body'.
    in_body = self.api(pm, 'POST', f'messages/{mid}/comments', {
      'quote_text': 'Visible summary', 'body': 'Summary note',
    })['thread']
    self.assertEqual(in_body['anchor_kind'], 'body')
    self.assertNotIn('anchor_section', guest_comment_thread({k: v for k, v in in_body.items() if k != 'anchor_section'}))

    # Guest projection: includes masked anchor_section + parent_body_sha ONLY for 'widget'.
    with self.app.db.tx() as c:
      c.execute("INSERT OR REPLACE INTO meta(key,value) VALUES('guest_redaction_terms',?)",
                (json.dumps(['internal-codename']),))
    # Verify widget thread keeps 64-hex hash while body thread omits it.
    from lyra_server import guest_redact
    with guest_redact.projection(self.app.db) as mask:
      gw = mask.project(guest_comment_thread({**explicit, 'anchor_section': 'internal-codename tab'}))
      gb = mask.project(guest_comment_thread(in_body))
    self.assertEqual(gw['parent_body_sha'], client_sha)
    self.assertEqual(gw['anchor_section'], '<redacted> tab')
    self.assertNotIn('parent_body_sha', gb)

    # MCP create_comment_thread accepts 'widget' and anchor_section.
    st, _hdrs, res = mcp_tools.call_mcp_tool(
      self.app,
      self.app.db.one('SELECT * FROM principals WHERE id=?', (pm.pid,)),
      'create_comment_thread',
      {'message_id': mid, 'quote_text': 'widget clause', 'body': 'MCP note',
       'anchor_kind': 'widget', 'anchor_section': 'Appendix'},
    )
    self.assertEqual(st, 200, res)
    body_json = json.loads(res['content'][0]['text'])
    self.assertEqual(body_json['thread']['anchor_kind'], 'widget')
    self.assertEqual(body_json['thread']['anchor_section'], 'Appendix')
    self.assertEqual(body_json['thread']['parent_body_sha'], sha)
