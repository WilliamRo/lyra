"""Offline unit tests for Task #498: project list/get discovery and PNG/JPEG QA attachment upload ergonomics."""

import contextlib
import io
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent))

import lyra_link  # noqa: E402
from lyralib import store, turnstate  # noqa: E402
from lyralib.client import Client, LyraError  # noqa: E402


PNG_BYTES = b'\x89PNG\r\n\x1a\n' + b'\x00' * 32
JPEG_BYTES = b'\xff\xd8\xff\xe0' + b'\x00\x10JFIF\x00\x01' + b'\x00' * 24
WEBP_BYTES = b'RIFF\x24\x00\x00\x00WEBP' + b'VP8 ' + b'\x00' * 24
GIF89_BYTES = b'GIF89a' + b'\x01\x00\x01\x00' + b'\x00' * 16
BUNDLE_V2_BYTES = b'# v2 git bundle\n0123456789abcdef refs/heads/main\n\nPACK'
BUNDLE_V3_BYTES = b'# v3 git bundle\n@object-format=sha1\n\nPACK'


def _sample_projects():
  return {
    'projects': [
      {
        'id': 1,
        'name': 'Lyra Core',
        'description': 'Board, server, and connector fleet',
        'conversation_id': 5,
        'avatar': {'image': '/huge/' + ('a' * 200)},
        'pm': {'id': 2, 'handle': 'lead', 'display_name': 'Lead', 'role': 'consul', 'avatar': {'icon': 'star'}},
        'members': [
          {'id': 1, 'handle': 'owner', 'display_name': 'Owner', 'kind': 'owner', 'role': 'owner'},
          {'id': 2, 'handle': 'lead', 'display_name': 'Lead', 'kind': 'agent', 'role': 'consul'},
          {'id': 4, 'handle': 'demo', 'display_name': 'Demo', 'kind': 'agent', 'role': 'senator'},
        ],
        'task_counts': {
          'total': 3, 'open': 1, 'in_progress': 1, 'in_review': 0, 'blocked': 0, 'done': 1, 'cancelled': 0,
        },
        'tasks': [
          {
            'id': 498, 'kind': 'task', 'project_id': 1, 'title': 'CLI Ergonomics',
            'status': 'in_progress', 'conversation_id': 775,
            'active_worker': {'id': 4, 'handle': 'demo'},
            'assignees': [{'id': 4, 'handle': 'demo'}, {'id': 2, 'handle': 'lead'}],
          },
          {
            'id': 499, 'kind': 'task', 'project_id': 1, 'title': 'Next feature',
            'status': 'open', 'conversation_id': 776,
            'active_worker': None, 'assignees': [],
          },
          {
            'id': 500, 'kind': 'thread', 'project_id': 1, 'title': 'General ops',
            'status': 'open', 'conversation_id': 777,
            'active_worker': None, 'assignees': [],
          },
        ],
      },
      {
        'id': 7,
        'name': 'Sandbox',
        'description': '',
        'conversation_id': 42,
        'pm': None,
        'members': [{'id': 4, 'handle': 'demo', 'display_name': 'Demo', 'kind': 'agent'}],
        'tasks': [],
      },
    ]
  }


class Task498CliTests(unittest.TestCase):
  def setUp(self):
    self.tmp = tempfile.mkdtemp(prefix='lyra-link-498-')
    self.addCleanup(shutil.rmtree, self.tmp, True)
    self._old_state = os.environ.get('LYRA_LINK_STATE_DIR')
    os.environ['LYRA_LINK_STATE_DIR'] = self.tmp
    self.addCleanup(self._restore_env)

  def _restore_env(self):
    if self._old_state is None:
      os.environ.pop('LYRA_LINK_STATE_DIR', None)
    else:
      os.environ['LYRA_LINK_STATE_DIR'] = self._old_state

  def _write(self, name, data):
    path = Path(self.tmp) / name
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(data, bytes):
      path.write_bytes(data)
    else:
      path.write_text(data, encoding='utf-8')
    return path

  def _run(self, argv, *, client=None, meta=None, stdin_text=None):
    out_buf = io.StringIO()
    err_buf = io.StringIO()
    patches = []
    if client is not None:
      patches.append(patch.object(lyra_link, '_client', return_value=client))
      if meta is None:
        meta = (client, {'handle': 'demo', 'principal_id': 4}, {'principal_id': 4, 'token': 'tok'})
      patches.append(patch.object(lyra_link, '_client_and_meta', return_value=meta))
    if stdin_text is not None:
      patches.append(patch('sys.stdin', io.StringIO(stdin_text)))
    with contextlib.ExitStack() as stack:
      for p in patches:
        stack.enter_context(p)
      stack.enter_context(contextlib.redirect_stdout(out_buf))
      stack.enter_context(contextlib.redirect_stderr(err_buf))
      rc = lyra_link.main(argv)
    return rc, out_buf.getvalue(), err_buf.getvalue()

  def _run_exit(self, argv):
    out_buf = io.StringIO()
    err_buf = io.StringIO()
    with contextlib.redirect_stdout(out_buf), contextlib.redirect_stderr(err_buf):
      with self.assertRaises(SystemExit) as cm:
        lyra_link.main(argv)
    return cm.exception.code, out_buf.getvalue(), err_buf.getvalue()

  def _http_client(self, *, limits=None, limits_error=None, next_id=101, projects_payload=None):
    cli = Client('http://localhost', token='test-tok')
    calls = []
    state = {'next_id': next_id}
    limits_body = {'max_attachment_bytes': 1024 * 1024, 'max_file_attachment_bytes': 512 * 1024}
    if limits is not None:
      limits_body.update(limits)

    def fake_open(req, **kwargs):
      method = req.get_method()
      url = req.full_url
      path = url.split('http://localhost', 1)[1]
      headers = {k.lower(): v for k, v in req.header_items()}
      body = b''
      if req.data is not None:
        if isinstance(req.data, (bytes, bytearray)):
          body = bytes(req.data)
        else:
          body = b''.join(req.data)
      calls.append({'method': method, 'path': path, 'headers': headers, 'body': body})
      if path == '/api/v1/attachments/limits':
        if limits_error is not None:
          raise limits_error
        return io.BytesIO(json.dumps(limits_body).encode('utf-8'))
      if method == 'POST' and path == '/api/v1/attachments':
        aid = state['next_id']
        state['next_id'] += 1
        fname = headers.get('x-filename', 'file')
        ct = headers.get('content-type', 'application/octet-stream')
        resp = {'attachment': {'id': aid, 'filename': fname, 'mime_type': ct, 'size_bytes': len(body)}}
        return io.BytesIO(json.dumps(resp).encode('utf-8'))
      if method == 'GET' and path == '/api/v1/projects':
        return io.BytesIO(json.dumps(projects_payload or _sample_projects()).encode('utf-8'))
      if method == 'POST' and path.startswith('/api/v1/tasks/') and path.endswith('/history'):
        payload = json.loads(body.decode('utf-8'))
        tid = int(path.split('/')[4])
        resp = {
          'entry': {'id': 6001, 'task_id': tid, 'summary': payload['summary'], 'stage': payload.get('stage')},
          'timeline_entry': {
            'id': 6001, 'task_id': tid, 'kind': payload.get('kind', 'milestone'),
            'stage': payload.get('stage'), 'verdict': payload.get('verdict'),
            'summary': payload['summary'], 'actor': {'handle': 'demo'},
            'artifact_refs': payload.get('artifact_refs') or {},
          },
          'task': {'id': tid, 'active_worker': {'handle': 'lead'}},
        }
        return io.BytesIO(json.dumps(resp).encode('utf-8'))
      if method == 'POST' and path == '/api/v1/messages':
        payload = json.loads(body.decode('utf-8'))
        return io.BytesIO(json.dumps({'id': 8801, 'attachment_ids': payload.get('attachment_ids', [])}).encode('utf-8'))
      if method == 'POST' and path.startswith('/api/v1/messages/') and path.endswith('/reply'):
        payload = json.loads(body.decode('utf-8'))
        return io.BytesIO(json.dumps({
          'id': 8802, 'client_msg_id': payload.get('client_msg_id'),
          'attachment_ids': payload.get('attachment_ids', []),
        }).encode('utf-8'))
      if method == 'GET' and path.startswith('/api/v1/messages/') and path.endswith('/location'):
        mid = int(path.split('/')[4])
        return io.BytesIO(json.dumps({'message_id': mid, 'conversation_id': 4 if mid == 19 else 5}).encode('utf-8'))
      if method == 'GET' and path == '/api/v1/teammates':
        return io.BytesIO(json.dumps({'teammates': [{'id': 2, 'handle': 'lead'}, {'id': 4, 'handle': 'demo'}]}).encode('utf-8'))
      if method == 'GET' and path == '/api/v1/conversations':
        return io.BytesIO(json.dumps({'conversations': []}).encode('utf-8'))
      if method == 'GET' and path.endswith('/timeline'):
        return io.BytesIO(json.dumps({'people': []}).encode('utf-8'))
      raise AssertionError(f'Unexpected request: {method} {path}')

    cli.opener.open = Mock(side_effect=fake_open)
    return cli, calls

  # ---------------------------------------------------------------------------
  # Part 1: project list & project get (Lyddit #31)
  # ---------------------------------------------------------------------------
  def test_project_list_and_get_json_brief_and_handle_conventions(self):
    cli, calls = self._http_client()
    store.write_json(Path(self.tmp) / store.LEGATUS_MARKER, {'handle': 'demo'})

    # Universal handle forms for `project list`.
    for argv in (
      ['project', 'list'],
      ['project', 'list', 'demo'],
      ['project', 'list', '--handle', 'demo'],
      ['project', '--handle', 'demo', 'list'],
      ['--handle', 'demo', 'project', 'list'],
    ):
      with self.subTest(list_argv=argv):
        rc, out_s, _ = self._run(argv, client=cli)
        self.assertEqual(rc, 0, out_s)
        data = json.loads(out_s)
        self.assertEqual([p['id'] for p in data['projects']], [1, 7])
        p0 = data['projects'][0]
        self.assertEqual(p0['name'], 'Lyra Core')
        self.assertEqual(p0['description'], 'Board, server, and connector fleet')
        self.assertEqual(p0['conversation_id'], 5)
        self.assertEqual(p0['pm']['handle'], 'lead')
        self.assertEqual(p0['member_count'], 3)
        self.assertEqual(p0['task_count'], 3)
        self.assertEqual(p0['task_counts']['in_progress'], 1)
        self.assertNotIn('tasks', p0)
        # Fallback task_counts computed when omitted on project #7.
        self.assertEqual(data['projects'][1]['task_count'], 0)
        self.assertEqual(data['projects'][1]['member_count'], 1)

    # `project list --brief`: concise one-line-per-project output.
    rc, brief_s, _ = self._run(['project', 'list', '--brief'], client=cli)
    self.assertEqual(rc, 0, brief_s)
    lines = [ln for ln in brief_s.splitlines() if ln.strip()]
    self.assertEqual(len(lines), 2)
    self.assertIn('#1 Lyra Core', lines[0])
    self.assertIn('conv #5', lines[0])
    self.assertIn('PM @lead', lines[0])
    self.assertIn('3 members', lines[0])
    self.assertIn('3 tasks: 1 open, 1 in_progress, 1 done', lines[0])
    self.assertIn('Board, server, and connector fleet', lines[0])
    self.assertIn('#7 Sandbox (conv #42, 1 members, 0 tasks)', lines[1])

    # Empty project list --brief.
    empty_cli, _ = self._http_client(projects_payload={'projects': []})
    rc, empty_brief, _ = self._run(['project', 'list', '--brief'], client=empty_cli)
    self.assertEqual((rc, empty_brief.strip()), (0, 'No projects.'))

    # Universal handle & ID forms for `project get`.
    for argv in (
      ['project', 'get', '1'],
      ['project', 'get', 'demo', '1'],
      ['project', 'get', '1', 'demo'],
      ['project', 'get', '--handle', 'demo', '1'],
      ['project', '--handle', 'demo', 'get', '1'],
      ['--handle', 'demo', 'project', 'get', '1'],
      ['project', 'get', '--project', '1', '--handle', 'demo'],
      ['project', 'get', '--id', '1', '--handle', 'demo'],
    ):
      with self.subTest(get_argv=argv):
        rc, out_s, _ = self._run(argv, client=cli)
        self.assertEqual(rc, 0, out_s)
        proj = json.loads(out_s)['project']
        self.assertEqual(proj['id'], 1)
        self.assertEqual(proj['description'], 'Board, server, and connector fleet')
        self.assertEqual(proj['pm']['handle'], 'lead')
        self.assertEqual(proj['conversation_id'], 5)
        self.assertEqual(len(proj['members']), 3)
        self.assertEqual([t['id'] for t in proj['tasks']], [498, 499, 500])
        self.assertNotIn('avatar', proj)

    # `project get --brief`.
    rc, brief_p1, _ = self._run(['project', 'get', '1', '--brief'], client=cli)
    self.assertEqual(rc, 0, brief_p1)
    self.assertIn('Project #1: Lyra Core (conv #5, PM @lead)', brief_p1)
    self.assertIn('Description: Board, server, and connector fleet', brief_p1)
    self.assertIn('Members (3): @owner, @lead, @demo', brief_p1)
    self.assertIn('Tasks (3): 1 open, 1 in_progress, 1 done', brief_p1)
    self.assertIn('#498 [in_progress] CLI Ergonomics (conv #775, active=@demo, assignees=@demo,@lead)', brief_p1)
    self.assertIn('#500 [thread/open] General ops (conv #777)', brief_p1)

    rc, brief_p7, _ = self._run(['project', 'get', '7', '--brief'], client=cli)
    self.assertEqual(rc, 0, brief_p7)
    self.assertIn('(no tasks)', brief_p7)

  def test_project_get_validation_non_member_error_and_turn_budget_exemption(self):
    cli, calls = self._http_client()
    store.write_json(Path(self.tmp) / store.LEGATUS_MARKER, {'handle': 'demo'})

    # Non-member / unknown project returns structured 404 with clear message.
    rc, out_s, _ = self._run(['project', 'get', '999'], client=cli)
    self.assertEqual(rc, 1)
    err = json.loads(out_s)
    self.assertEqual((err['error'], err['status']), ('no_project', 404))
    self.assertIn('not a member', err['message'])
    self.assertIn('project list', err['message'])

    # Local validation fails with ZERO HTTP calls.
    calls.clear()
    for bad_argv, expected in (
      (['project', 'get', '0'], 'positive project ID'),
      (['project', 'get', '--project', '-5'], 'positive project ID'),
      (['project', 'get', '1', '--project', '2'], 'conflicting project IDs'),
      (['project', 'get', 'demo', '1', '--handle', 'other'], 'conflicting handles'),
      (['project', '--handle', 'demo', 'list', '--handle', 'other'], 'conflicting handles'),
    ):
      with self.subTest(bad_argv=bad_argv):
        rc, out_s, _ = self._run(bad_argv, client=cli)
        self.assertEqual(rc, 1)
        self.assertIn(expected, json.loads(out_s)['message'])
    self.assertEqual(calls, [])

    # Missing ID shows only `project get`'s own scoped help (exit 2).
    code, _, stderr_s = self._run_exit(['project', 'get', '--handle', 'demo'])
    self.assertEqual(code, 2)
    self.assertIn('lyra_link.py project get', stderr_s)
    self.assertIn('--project', stderr_s)
    self.assertNotIn('echo-agent', stderr_s)

    # `project` does not burn managed-turn read or post budgets.
    self.assertNotIn('project', lyra_link.TURN_READS)
    self.assertNotIn('project', lyra_link.TURN_POSTS)
    root = Path(self.tmp)
    turnstate.start(root, 'demo', {'id': 9, 'conversation_id': 775, 'conversation_kind': 'task'}, [{'id': 9}])
    rc, _, err_s = self._run(['project', 'list', '--brief'], client=cli)
    self.assertEqual((rc, err_s), (0, ''))
    self.assertEqual(turnstate.snapshot(root)['reads'], 0)

  # ---------------------------------------------------------------------------
  # Part 2A: standalone attachment-upload (Lyddit #37)
  # ---------------------------------------------------------------------------
  def test_attachment_upload_auto_detection_content_types_and_brief(self):
    cli, calls = self._http_client()
    store.write_json(Path(self.tmp) / store.LEGATUS_MARKER, {'handle': 'demo'})

    fixtures = [
      ('shot.png', PNG_BYTES, 'image/png'),
      ('UPPER.PNG', PNG_BYTES, 'image/png'),
      ('photo.jpg', JPEG_BYTES, 'image/jpeg'),
      ('IMG_0001.JPG', JPEG_BYTES, 'image/jpeg'),
      ('photo2.jpeg', JPEG_BYTES, 'image/jpeg'),
      ('preview.webp', WEBP_BYTES, 'image/webp'),
      ('anim.gif', GIF89_BYTES, 'image/gif'),
      ('renamed_png.jpg', PNG_BYTES, 'image/png'),  # magic bytes govern Content-Type
      ('changes.patch', '--- a/x\n+++ b/x\n', 'text/x-patch'),
      ('notes.txt', 'hello world\n', 'text/plain'),
      ('repo_v2.bundle', BUNDLE_V2_BYTES, 'application/x-git-bundle'),
      ('repo_v3.bundle', BUNDLE_V3_BYTES, 'application/x-git-bundle'),
    ]
    for idx, (fname, data, expected_ct) in enumerate(fixtures, start=101):
      with self.subTest(fname=fname):
        p = self._write(fname, data)
        calls.clear()
        rc, out_s, _ = self._run(['attachment-upload', str(p)], client=cli)
        self.assertEqual(rc, 0, out_s)
        att = json.loads(out_s)['attachment']
        self.assertEqual(att['id'], idx)
        self.assertEqual(att['mime_type'], expected_ct)
        self.assertEqual([c['method'] + ' ' + c['path'] for c in calls],
                         ['GET /api/v1/attachments/limits', 'POST /api/v1/attachments'])
        post = calls[1]
        self.assertEqual(post['headers']['content-type'], expected_ct)
        raw = data if isinstance(data, bytes) else data.encode('utf-8')
        self.assertEqual(post['headers']['content-length'], str(len(raw)))
        self.assertEqual(post['body'], raw)

    # Explicit --image on extensionless file + --brief one-line receipt + handle orderings.
    no_ext = self._write('qa_capture', PNG_BYTES)
    for argv in (
      ['attachment-upload', '--image', str(no_ext), '--brief'],
      ['attachment-upload', str(no_ext), '--image', '--brief'],
      ['attachment-upload', 'demo', str(no_ext), '--image', '--brief'],
      ['attachment-upload', str(no_ext), 'demo', '--image', '--brief'],
      ['attachment-upload', '--handle', 'demo', '--image', str(no_ext), '--brief'],
      ['--handle', 'demo', 'attachment-upload', '--image', str(no_ext), '--brief'],
    ):
      with self.subTest(argv=argv):
        rc, brief_s, _ = self._run(argv, client=cli)
        self.assertEqual(rc, 0, brief_s)
        lines = [ln for ln in brief_s.splitlines() if ln.strip()]
        self.assertEqual(len(lines), 1)
        self.assertRegex(lines[0], r'^attachment #\d+ \(image/png, 40 B, qa_capture\)$')

    # Handle/path ordering with extension works in both positions.
    png_path = self._write('desk.png', PNG_BYTES)
    for argv in (['attachment-upload', 'demo', str(png_path)], ['attachment-upload', str(png_path), 'demo']):
      with self.subTest(order_argv=argv):
        with patch.object(lyra_link, '_client', return_value=cli) as factory, \
             contextlib.redirect_stdout(io.StringIO()):
          rc = lyra_link.main(argv)
        self.assertEqual(rc, 0)
        self.assertEqual(factory.call_args.args[0], 'demo')

    # Older server returning 404 on /limits still uploads cleanly.
    cli_old, old_calls = self._http_client(limits_error=LyraError(404, 'not_found', 'no limits'))
    rc, out_s, _ = self._run(['attachment-upload', str(png_path)], client=cli_old)
    self.assertEqual(rc, 0, out_s)
    self.assertEqual([c['method'] + ' ' + c['path'] for c in old_calls],
                     ['GET /api/v1/attachments/limits', 'POST /api/v1/attachments'])

  def test_attachment_upload_local_validation_and_limits_preflight(self):
    cli, calls = self._http_client(limits={'max_attachment_bytes': 64, 'max_file_attachment_bytes': 32})
    store.write_json(Path(self.tmp) / store.LEGATUS_MARKER, {'handle': 'demo'})

    missing = Path(self.tmp) / 'missing.png'
    subdir = Path(self.tmp) / 'adir'
    subdir.mkdir()
    empty_png = self._write('empty.png', b'')
    corrupt_png = self._write('corrupt.png', b'plain text not png')
    bad_bundle = self._write('bad.bundle', b'not a git bundle header\n')
    unsupported = self._write('doc.pdf', b'%PDF-1.7')
    valid_png = self._write('ok.png', PNG_BYTES)
    valid_txt = self._write('ok.txt', 'hello')

    # Every local validation failure stops BEFORE any HTTP call.
    local_cases = [
      (['attachment-upload', str(missing)], 'attachment not found'),
      (['attachment-upload', str(subdir), '--image'], 'regular file'),
      (['attachment-upload', str(empty_png)], 'empty'),
      (['attachment-upload', str(corrupt_png)], 'not a supported image'),
      (['attachment-upload', str(bad_bundle)], 'Only .bundle, .patch and .txt'),
      (['attachment-upload', str(unsupported)], 'unsupported attachment extension'),
      (['attachment-upload', '--file', str(valid_png)], 'Only .bundle, .patch and .txt'),
      (['attachment-upload', '--image', str(valid_txt)], 'not a supported image'),
      (['attachment-upload', '--handle', 'demo', 'other', str(valid_png)], 'conflicting handles'),
      (['attachment-upload', str(valid_png), str(valid_txt)], 'one file path at a time'),
    ]
    for argv, expected in local_cases:
      with self.subTest(argv=argv):
        calls.clear()
        rc, out_s, _ = self._run(argv, client=cli)
        self.assertEqual(rc, 1)
        self.assertIn(expected, json.loads(out_s)['message'])
        self.assertEqual(calls, [])

    # Server byte limit enforcement stops AFTER GET /limits with ZERO POSTs.
    big_png = self._write('big.png', PNG_BYTES + b'\x00' * 100)
    calls.clear()
    rc, out_s, _ = self._run(['attachment-upload', str(big_png)], client=cli)
    self.assertEqual(rc, 1)
    self.assertIn('exceeds the 64-byte attachment limit', json.loads(out_s)['message'])
    self.assertEqual([c['method'] + ' ' + c['path'] for c in calls], ['GET /api/v1/attachments/limits'])

    big_txt = self._write('big.txt', 'x' * 50)
    calls.clear()
    rc, out_s, _ = self._run(['attachment-upload', str(big_txt)], client=cli)
    self.assertEqual(rc, 1)
    self.assertIn('exceeds the 32-byte attachment limit', json.loads(out_s)['message'])
    self.assertEqual([c['method'] + ' ' + c['path'] for c in calls], ['GET /api/v1/attachments/limits'])

    # Missing path & mutually exclusive --image/--file exit 2 with scoped help.
    for argv in (['attachment-upload'], ['attachment-upload', '--image', '--file', str(valid_png)]):
      with self.subTest(exit_argv=argv):
        code, _, stderr_s = self._run_exit(argv)
        self.assertEqual(code, 2)
        self.assertIn('lyra_link.py attachment-upload', stderr_s)
        self.assertNotIn('echo-agent', stderr_s)

    self.assertNotIn('attachment-upload', lyra_link.TURN_READS)
    self.assertNotIn('attachment-upload', lyra_link.TURN_POSTS)

  # ---------------------------------------------------------------------------
  # Part 2B: task-event --image / --file (Lyddit #37)
  # ---------------------------------------------------------------------------
  def test_task_event_uploads_images_and_files_with_existing_attachments(self):
    cli, calls = self._http_client(next_id=201)
    store.write_json(Path(self.tmp) / store.LEGATUS_MARKER, {'handle': 'demo'})

    shot1 = self._write('desktop_light.png', PNG_BYTES)
    shot2 = self._write('mobile_dark.jpg', JPEG_BYTES)
    notes = self._write('qa_notes.txt', 'all green\n')

    rc, brief_s, _ = self._run(
      ['task-event', '498', 'QA passed on Light & Dark', '--stage', 'qa', '--verdict', 'passed',
       '--handoff', 'lead', '--attachment', '15', '--image', str(shot1), '--image', str(shot2),
       '--file', str(notes), '--brief'],
      client=cli,
    )
    self.assertEqual(rc, 0, brief_s)
    # Exactly one GET /limits before the 3 uploads and 1 history POST.
    limit_gets = [c for c in calls if c['path'] == '/api/v1/attachments/limits']
    uploads = [c for c in calls if c['method'] == 'POST' and c['path'] == '/api/v1/attachments']
    history_posts = [c for c in calls if c['method'] == 'POST' and c['path'] == '/api/v1/tasks/498/history']
    self.assertEqual(len(limit_gets), 1)
    self.assertEqual(len(uploads), 3)
    self.assertEqual([u['headers']['content-type'] for u in uploads], ['image/png', 'image/jpeg', 'text/plain'])
    self.assertEqual(len(history_posts), 1)
    payload = json.loads(history_posts[0]['body'].decode('utf-8'))
    self.assertEqual(payload['artifact_refs']['attachment_ids'], [15, 201, 202, 203])
    self.assertEqual(payload['handoff_to'], 2)
    self.assertIn('[att:15,201,202,203]', brief_s)
    self.assertIn('Task #498 milestone #6001 [qa/passed]', brief_s)

    # task-event --help documents --image, --file, and 8-attachment cap.
    code, help_out, _ = self._run_exit(['task-event', '--help'])
    self.assertEqual(code, 0)
    for token in ('--image', '--file', '8 attachments'):
      self.assertIn(token, help_out)

  def test_task_event_preflight_prevents_partial_uploads_and_posts(self):
    cli, calls = self._http_client(limits={'max_attachment_bytes': 64})
    store.write_json(Path(self.tmp) / store.LEGATUS_MARKER, {'handle': 'demo'})

    good = self._write('good.png', PNG_BYTES)
    corrupt = self._write('corrupt.png', b'not an image')
    oversized = self._write('oversized.jpg', JPEG_BYTES + b'\x00' * 100)

    # 1) Summary > 240 with valid --image: ZERO HTTP calls.
    calls.clear()
    rc, out_s, _ = self._run(['task-event', '498', 'x' * 241, '--image', str(good)], client=cli)
    self.assertEqual(rc, 1)
    self.assertIn('241 of 240', json.loads(out_s)['message'])
    self.assertEqual(calls, [])

    # 2) More than 8 total attachments (--attachment + --image): ZERO HTTP calls.
    calls.clear()
    argv = ['task-event', '498', 'too many', '--attachment', '1', '--attachment', '2']
    for _ in range(7):
      argv.extend(['--image', str(good)])
    rc, out_s, _ = self._run(argv, client=cli)
    self.assertEqual(rc, 1)
    self.assertIn('at most 8 attachments', json.loads(out_s)['message'])
    self.assertEqual(calls, [])

    # 3) Non-positive --attachment ID: ZERO HTTP calls.
    calls.clear()
    rc, out_s, _ = self._run(['task-event', '498', 'bad att', '--attachment', '0', '--image', str(good)], client=cli)
    self.assertEqual(rc, 1)
    self.assertIn('positive 64-bit integer', json.loads(out_s)['message'])
    self.assertEqual(calls, [])

    # 4) 1st --image valid, 2nd --image corrupt: ZERO HTTP calls (1st is NOT uploaded).
    calls.clear()
    rc, out_s, _ = self._run(
      ['task-event', '498', 'second corrupt', '--image', str(good), '--image', str(corrupt)],
      client=cli,
    )
    self.assertEqual(rc, 1)
    self.assertIn('not a supported image', json.loads(out_s)['message'])
    self.assertEqual(calls, [])

    # 5) 1st --image fits limit, 2nd --image exceeds limit: 1 GET /limits, ZERO POSTs.
    calls.clear()
    rc, out_s, _ = self._run(
      ['task-event', '498', 'second oversized', '--image', str(good), '--image', str(oversized)],
      client=cli,
    )
    self.assertEqual(rc, 1)
    self.assertIn('exceeds the 64-byte attachment limit', json.loads(out_s)['message'])
    self.assertEqual([c['method'] + ' ' + c['path'] for c in calls], ['GET /api/v1/attachments/limits'])

    # 6) Bad --handoff target resolves BEFORE uploading any image (ZERO POSTs).
    calls.clear()
    rc, out_s, _ = self._run(
      ['task-event', '498', 'bad handoff', '--handoff', 'no_such_agent', '--image', str(good)],
      client=cli,
    )
    self.assertEqual(rc, 1)
    self.assertIn('unknown handoff handle', json.loads(out_s)['message'])
    self.assertEqual([c for c in calls if c['method'] == 'POST'], [])

  # ---------------------------------------------------------------------------
  # Part 2C: send & reply with PNG/JPEG screenshots + turnstate & dedup
  # ---------------------------------------------------------------------------
  def test_send_and_reply_png_jpeg_sniffed_headers_preflight_turnstate_and_dedup(self):
    cli, calls = self._http_client(limits={'max_attachment_bytes': 64}, next_id=301)
    root = Path(self.tmp)
    store.write_json(root / store.LEGATUS_MARKER, {'handle': 'demo'})

    png = self._write('qa1.png', PNG_BYTES)
    jpg = self._write('qa2.jpeg', JPEG_BYTES)
    corrupt = self._write('bad.png', b'not png')
    oversized = self._write('huge.png', PNG_BYTES + b'\x00' * 100)

    # `send` with PNG + JPEG: single GET /limits, accurate Content-Type headers, ordered IDs.
    rc, out_s, _ = self._run(
      ['send', 'demo', '--to', 'owner', '--stdin', '--image', str(png), '--image', str(jpg)],
      client=cli, stdin_text='QA screenshots',
    )
    self.assertEqual(rc, 0, out_s)
    self.assertEqual([c['method'] + ' ' + c['path'] for c in calls], [
      'GET /api/v1/attachments/limits',
      'POST /api/v1/attachments',
      'POST /api/v1/attachments',
      'POST /api/v1/messages',
    ])
    self.assertEqual([calls[1]['headers']['content-type'], calls[2]['headers']['content-type']],
                     ['image/png', 'image/jpeg'])
    self.assertEqual(json.loads(calls[3]['body'].decode('utf-8'))['attachment_ids'], [301, 302])

    # Preflight failure on 2nd image aborts before uploading 1st image.
    calls.clear()
    rc, out_s, _ = self._run(
      ['send', 'demo', '--to', 'owner', '--image', str(png), '--image', str(corrupt)],
      client=cli,
    )
    self.assertEqual(rc, 1)
    self.assertIn('not a supported image', json.loads(out_s)['message'])
    self.assertEqual(calls, [])

    calls.clear()
    rc, out_s, _ = self._run(
      ['send', 'demo', '--to', 'owner', '--image', str(png), '--image', str(oversized)],
      client=cli,
    )
    self.assertEqual(rc, 1)
    self.assertIn('exceeds the 64-byte attachment limit', json.loads(out_s)['message'])
    self.assertEqual([c['method'] + ' ' + c['path'] for c in calls], ['GET /api/v1/attachments/limits'])

    # Managed turn: failed reply with corrupt PNG releases post budget; retry with valid JPEG succeeds.
    turnstate.start(root, 'demo', {'id': 17, 'conversation_id': 4, 'conversation_kind': 'owner_agent',
                                   'sender': {'kind': 'owner', 'handle': 'owner', 'id': 1}},
                    [{'id': 16}, {'id': 17}])
    calls.clear()
    rc, out_s, _ = self._run(['reply', 'demo', '--to', '19', '--image', str(corrupt)], client=cli)
    self.assertEqual(rc, 1)
    self.assertEqual(turnstate.snapshot(root)['writes'], 0)
    self.assertEqual([c for c in calls if c['method'] == 'POST'], [])

    calls.clear()
    rc, out_s, _ = self._run(['reply', 'demo', '--to', '19', '--image', str(jpg), '--stdin'],
                             client=cli, stdin_text='Fixed screenshot')
    self.assertEqual(rc, 0, out_s)
    self.assertEqual(turnstate.snapshot(root)['writes'], 1)
    uploads = [c for c in calls if c['method'] == 'POST' and c['path'] == '/api/v1/attachments']
    self.assertEqual(len(uploads), 1)
    self.assertEqual(uploads[0]['headers']['content-type'], 'image/jpeg')

    # Reply dedup keys remain deterministic when identical attachment IDs are returned.
    (root / store.LEGATUS_MARKER).unlink()
    cli_dedup, _ = self._http_client(next_id=500)
    with patch.object(cli_dedup, 'upload_attachment', return_value={'id': 500}):
      rc1, out1, _ = self._run(['reply', 'demo', '--to', '19', '--image', str(png)], client=cli_dedup)
      rc2, out2, _ = self._run(['reply', 'demo', '--to', '19', '--image', str(png)], client=cli_dedup)
    self.assertEqual((rc1, rc2), (0, 0))
    self.assertEqual(json.loads(out1)['client_msg_id'], json.loads(out2)['client_msg_id'])


if __name__ == '__main__':
  unittest.main()
