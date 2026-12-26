"""Task #516: hostile and unusual pages must not leak, stall, or crash widget inspection."""

import base64
import json
import os
import shlex
import shutil
import socket
import stat
import struct
import sys
import tempfile
import threading
import time
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))

from lyra_server import config, widget_inspect
from lyra_server.widget_inspect import discover_chrome, sanitize_svg
from test_task516_widget_inspect import BROWSER_TESTS, _InspectServerBase, _make_png

SVG = 'xmlns="http://www.w3.org/2000/svg"'
XHTML = 'xmlns="http://www.w3.org/1999/xhtml"'
TABS = (
  '<div role="tablist"><button role="tab" id="a" data-tab="a">One</button>'
  '<button role="tab" id="b" data-tab="b">Two</button></div><div id="v">first panel</div>'
)


def page(script, body=''):
  return f'<!doctype html><html><head><meta charset="utf-8"></head><body>{body}<script>{script}</script></body></html>'


# =============================================================================
# Cleaned SVG markup
# =============================================================================

class InspectSvgCleaningTests(unittest.TestCase):
  def test_link_animation_cannot_carry_a_script_address(self):
    for values in ('#;javascript:alert(1)', 'a/b;javascript:alert(1)', '#; java\tscript:alert(1)'):
      for name in ('href', 'xlink:href'):
        with self.subTest(values=values, name=name):
          out = sanitize_svg(
            f'<svg {SVG} xmlns:xlink="http://www.w3.org/1999/xlink"><a><animate attributeName="{name}" '
            f'values="{values}" dur="0.01s" fill="freeze"/><text y="20">Label</text></a></svg>'
          )
          self.assertNotIn('javascript:', ''.join(out.split()).lower())
          self.assertIn('Label', out)

  def test_text_of_malformed_markup_never_becomes_a_tag(self):
    # An unquoted attribute makes the XML parser give up, so these take the HTML path.
    for holder in ('style', 'title', 'xmp', 'noscript'):
      for inner in (
        '<img/src="x"/onerror="alert(1)">',
        '<svg/onload="alert(1)"></svg>',
        '<a/href="javascript:alert(1)">x</a>',
        '<s<s<script></script>cript></script>cript>alert(1)</s<s<script></script>cript></script>cript>',
      ):
        with self.subTest(holder=holder, inner=inner):
          out = sanitize_svg(f'<svg width=50><text>Label</text><{holder}>{inner}</{holder}></svg>').lower()
          for tag in ('<img/', '<svg/', '<a/', '<script'):
            self.assertNotIn(tag, out)
          self.assertIn('label', out)

  def test_no_outside_address_survives(self):
    host = 'http://outside.invalid'
    cases = {
      'fill': f'<rect fill="url({host}/a#b)"/>',
      'mask': f'<rect mask="url({host}/a#b)"/>',
      'filter': f'<rect filter="url({host}/a#b)"/>',
      'import': f'<style>@import "{host}/a";</style>',
      'nested import': f'<style>@im@importport "{host}/a";</style>',
      'escaped import': f'<style>@\\69mport "{host}/a";</style>',
      'image-set': f'<foreignObject><p {XHTML} style="background:image-set(&quot;{host}/a&quot; 1x)">x</p></foreignObject>',
      'srcset': f'<foreignObject><img {XHTML} srcset="{host}/a 1x"/></foreignObject>',
      'animated image': f'<image href="#"><animate attributeName="href" values="#;{host}/a" dur="1s"/></image>',
    }
    for name, inner in cases.items():
      with self.subTest(name):
        self.assertNotIn('outside.invalid', sanitize_svg(f'<svg {SVG}><text>Label</text>{inner}</svg>'))
    for address in ('url(\\68ttp://outside.invalid/a)', '\\75rl(\\2f\\2foutside.invalid/a)', 'url(/outside.invalid)'):
      with self.subTest(address):
        self.assertNotIn('outside.invalid', sanitize_svg(f'<svg {SVG}><style>.a{{fill:{address}}}</style></svg>'))
        self.assertNotIn('outside.invalid', sanitize_svg(f'<svg {SVG}><rect fill="{address}"/></svg>'))

  def test_local_paint_and_embedded_images_are_kept(self):
    pixel = 'data:image/png;base64,iVBORw0KGgo='
    out = sanitize_svg(
      f'<svg {SVG} viewBox="0 0 9 9"><style>.a{{fill:url(#g);stroke:#123}}</style>'
      f'<linearGradient id="g"/><rect class="a" fill="url(#g)"/><image href="{pixel}"/><use href="#g"/></svg>'
    )
    for part in ('viewBox="0 0 9 9"', '.a{fill:url(#g);stroke:#123}', 'fill="url(#g)"', pixel, 'href="#g"'):
      self.assertIn(part, out)
    for value in ("url('#g')", 'url( #g )', f"url('{pixel}')", f'url({pixel})', '#123', 'rotate(5 1 1)'):
      with self.subTest(value):
        rule = f'.a{{fill:{value}}}'
        out = sanitize_svg(f'<svg {SVG}><style>{rule}</style><rect fill="{value}" style="fill:{value}"/></svg>')
        self.assertIn(rule, out)
        self.assertIn(f'<rect fill="{value}" style="fill:{value}"', out)

  def test_a_non_breaking_space_keeps_the_spelling_svg_needs(self):
    out = sanitize_svg('<svg viewBox="0 0 9 9"><linearGradient id="g"></linearGradient><text>12&nbsp;%</text></svg>')
    self.assertIn('viewBox="0 0 9 9"', out)
    self.assertIn('<linearGradient', out)

  def test_labels_made_of_html_keep_their_namespace(self):
    for markup in (
      f'<svg {SVG}><foreignObject width="9"><div {XHTML}><b>Label</b></div></foreignObject><text>End</text></svg>',
      '<svg><foreignObject width=9><div><b>Label</b></div></foreignObject><text>End</text></svg>',
    ):
      with self.subTest(markup):
        out = sanitize_svg(markup)
        self.assertIn(f'<div {XHTML}><b>Label</b></div>', out)
        names = [el.tag for el in ET.fromstring(out).iter()]
        self.assertEqual(names, [
          '{http://www.w3.org/2000/svg}svg', '{http://www.w3.org/2000/svg}foreignObject',
          '{http://www.w3.org/1999/xhtml}div', '{http://www.w3.org/1999/xhtml}b', '{http://www.w3.org/2000/svg}text',
        ])

  def test_words_after_a_removed_part_are_kept(self):
    out = sanitize_svg(f'<svg {SVG}><text>One <script>x()</script>two <tspan>three</tspan><script/> four</text></svg>')
    self.assertEqual(''.join(ET.fromstring(out).itertext()), 'One two three four')

  def test_hostile_text_does_not_hold_the_server(self):
    size = 60000
    cases = {
      'spaces': '<svg><text>' + ' ' * size + '</text></svg>',
      'spaces after a bracket': '<svg width=50><text><' + ' ' * size + '</text></svg>',
      'open script tags': '<svg width=50>' + '<script>' * (size // 2) + '</svg>',
    }
    for name, markup in cases.items():
      with self.subTest(name):
        start = time.monotonic()
        sanitize_svg(markup)
        self.assertLess(time.monotonic() - start, 1.0)

  def test_deep_nesting_is_answered(self):
    sanitize_svg(f'<svg {SVG}>' + '<g>' * 3000 + '</g>' * 3000 + '</svg>')


# =============================================================================
# Limits on what one inspection may use
# =============================================================================

class InspectLimitTests(unittest.TestCase):
  def test_memory_counts_everything_below_the_browser(self):
    page_size = os.sysconf('SC_PAGE_SIZE')
    with tempfile.TemporaryDirectory() as proc:
      for pid, parent, resident, shared in ((10, 1, 100, 40), (11, 10, 50, 10), (12, 11, 7, 7), (13, 1, 900, 0)):
        folder = Path(proc) / str(pid)
        folder.mkdir()
        (folder / 'stat').write_text(f'{pid} (name) with ) brackets) S {parent} {pid} 0 0')
        (folder / 'statm').write_text(f'5000 {resident} {shared} 1 0 1 0')
      (Path(proc) / 'meminfo').write_text('')
      table = list(widget_inspect._process_table(proc))
    self.assertEqual(widget_inspect._process_tree_memory(10, table), (60 + 40) * page_size)

  def test_an_endless_message_is_refused(self):
    session = widget_inspect._SandboxedChromeSession.__new__(widget_inspect._SandboxedChromeSession)
    session._buf = bytearray(b'{"id":1}\x00{"id":')
    session._scanned = 0
    with patch.object(session, '_kill_process_group', create=True), \
         patch.object(widget_inspect, 'MAX_CDP_MESSAGE_BYTES', 64):
      self.assertEqual(session._take_message(), {'id': 1})
      self.assertIsNone(session._take_message())
      session._buf.extend(b'2}\x00')
      self.assertEqual(session._take_message(), {'id': 2})
      session._buf.extend(b'x' * 65)
      with self.assertRaises(widget_inspect._InspectCdpError):
        session._take_message()


# =============================================================================
# Task #522: the folders of one Chrome, whose socket path must stay short
# =============================================================================

SERVICE_DATA = '/var/lib/lyra/data'  # as long as in production


def socket_path(tmp_dir):
  """The longest path of the socket that Chrome or Chromium makes below TMPDIR."""
  return f'{tmp_dir}/org.chromium.Chromium.XXXXXX/SingletonSocket'


def chrome_stand_in(folder, body):
  path = Path(folder) / 'chrome'
  path.write_text('#!/bin/sh\n' + body)
  path.chmod(0o755)
  return str(path)


class InspectRunFolderTests(unittest.TestCase):
  def setUp(self):
    # The system's temp folder is long on macOS. The rules are those of Linux on every machine.
    self.base = Path(tempfile.mkdtemp(prefix='wi', dir='/tmp'))
    self.addCleanup(shutil.rmtree, self.base, ignore_errors=True)
    for patched in (patch.object(sys, 'platform', 'linux'), patch.object(tempfile, 'tempdir', str(self.base))):
      patched.start()
      self.addCleanup(patched.stop)

  def deep(self, length):
    path = self.base / ('d' * (length - len(str(self.base)) - 1))
    self.assertEqual(len(str(path)), length)
    path.mkdir(exist_ok=True)
    return path

  def test_the_socket_has_room_below_the_data_path(self):
    self.assertEqual(widget_inspect._run_root(SERVICE_DATA), (SERVICE_DATA + '/wi', ''))
    made = set()
    for length in (len(SERVICE_DATA), 44):                      # 44 is the longest one that is used
      data = self.deep(length)
      for _ in range(3):
        run_dir = widget_inspect._new_run_dir(data)
        self.assertEqual((run_dir.parent, stat.S_IMODE(run_dir.stat().st_mode)), (data / 'wi', 0o700))
        tmp = widget_inspect._sanitized_child_env(run_dir)['TMPDIR']
        self.assertTrue(tmp.startswith(f'{run_dir}/') and os.path.isdir(tmp))
        self.assertLess(len(tmp) + 44, 104)
        self.assertLessEqual(len(socket_path(tmp)), 103)
        made.add(run_dir)
      self.assertEqual(stat.S_IMODE((data / 'wi').stat().st_mode), 0o700)
    self.assertEqual(len(made), 6)
    self.assertLess(len(socket_path(SERVICE_DATA + '/wi/XXXXXXXX/t')), 80)

  def test_a_deep_data_path_uses_the_temp_folder(self):
    for data in (self.deep(45), self.deep(90)):
      run_dir = widget_inspect._new_run_dir(data)
      self.assertEqual((run_dir.parent, stat.S_IMODE(run_dir.stat().st_mode)), (self.base, 0o700))
      self.assertTrue(run_dir.name.startswith('lyra-wi-'))
      self.assertLessEqual(len(socket_path(widget_inspect._sanitized_child_env(run_dir)['TMPDIR'])), 103)
      self.assertEqual(list(data.iterdir()), [])

  def test_no_folder_is_a_clear_error_without_a_path(self):
    data = self.deep(90)
    for temp in (str(self.deep(60)), str(self.base / 'gone')):  # too long as well, and not there
      with patch.object(tempfile, 'tempdir', temp), self.assertLogs('lyra', 'ERROR') as logs, \
           self.assertRaises(widget_inspect._InspectCdpError) as caught:
        widget_inspect._new_run_dir(data)
      self.assertEqual(str(caught.exception), 'the server has no usable folder for Chrome')
      self.assertIn(str(data), logs.output[0])
    with patch.object(tempfile, 'gettempdir', side_effect=FileNotFoundError('none')):
      self.assertIsNone(widget_inspect._run_root(data))

  def test_what_a_killed_server_left_is_removed_at_start(self):
    data, deep = self.deep(30), self.deep(90)
    old = time.time() - 3600
    places = [(data / 'wi', ''), (data / 'widget_inspect_cache' / 'runs', ''), (self.base, 'lyra-wi-')]
    for root, prefix in places:
      root.mkdir(parents=True, exist_ok=True)
      for name in ('stale', 'fresh'):
        (root / (prefix + name) / 't').mkdir(parents=True)
      os.utime(root / (prefix + 'stale'), (old, old))
      (root / (prefix + 'link')).symlink_to(data)
    (self.base / 'not-ours').mkdir()
    os.utime(self.base / 'not-ours', (old, old))
    for path in (data, deep):
      server = widget_inspect.WidgetInspectMixin()
      server.settings = config.Settings(data_dir=str(path))
      server._init_widget_inspect()
    for root, prefix in places:
      left = {d.name for d in root.iterdir() if d.name.startswith(prefix) and d.name.endswith(('stale', 'fresh', 'link'))}
      self.assertEqual(left, {prefix + 'fresh', prefix + 'link'}, root)
    self.assertTrue((self.base / 'not-ours').is_dir())

  def test_the_log_says_why_chrome_did_not_start(self):
    data = self.deep(30)
    reason = '[7:7:0101/000000.000000:FATAL:process_singleton_posix.cc:315] Socket path too long: /x/SingletonSocket.'
    fds = len(os.listdir('/dev/fd'))
    for body, said in (
      (f'echo first >&2\necho "{reason}" >&2\necho "#0 0x55" >&2\nexit 133\n', reason),
      ('exit 1\n', "it said ''"),
      ('head -c 300000 /dev/zero >&2\nexit 1\n', 'did not start'),  # more than the pipe holds
    ):
      session = widget_inspect._SandboxedChromeSession(
        chrome_stand_in(self.base, body), data, width=800, height=600, timeout_sec=10, html_bytes=b'<p>private words</p>', media_map={})
      with self.assertLogs('lyra', 'ERROR') as logs, self.assertRaises(widget_inspect._InspectCdpError) as caught, session:
        self.fail('it cannot have started')
      self.assertIn(said, logs.output[0])
      self.assertLess(len(logs.output[0]), 2000)
      self.assertNotIn('private words', logs.output[0])
      self.assertNotIn('FATAL', str(caught.exception))
      self.assertNotIn(str(self.base), str(caught.exception))
      self.assertEqual(list((data / 'wi').iterdir()), [])
    self.assertLessEqual(len(os.listdir('/dev/fd')), fds)        # another test's server may close one meanwhile


# =============================================================================
# Access, audit, and cache on the static renderer
# =============================================================================

class _FormerMemberBase(_InspectServerBase):
  def leave_but_keep_private_row(self, cid, mid, pid, state):
    """Remove a member, then put back the private row that a schema trigger deletes with the membership.

    Without the row the reader's own rule for non-members would never be tested.
    """
    with self.app.db.tx() as c:
      c.execute('DELETE FROM conversation_members WHERE conversation_id=? AND principal_id=?', (cid, pid))
      c.execute(
        'INSERT INTO widget_private_states(message_id,principal_id,state_json,rev,updated_at) '
        'SELECT message_id,?,?,rev,updated_at FROM widget_states WHERE message_id=?',
        (pid, json.dumps(state), mid),
      )
    stored = self.app.db.one(
      'SELECT state_json FROM widget_private_states WHERE message_id=? AND principal_id=?', (mid, pid))
    self.assertEqual(json.loads(stored['state_json']), state)


class InspectAnswerTests(_FormerMemberBase):
  def setUp(self):
    super().setUp()
    self.app.settings.widget_inspect_chrome = 'none'

  def test_unknown_tab_answer_is_checked_and_audited_like_any_other(self):
    mid = self.publish_widget(self.ann, page('', TABS))
    self.enable_mcp_read_all(self.con)
    failed = widget_inspect.ApiError(404, 'tab_not_found', 'requested tab was not found',
                                     available_tabs=[{'tab_id': 'a', 'label': 'One'}])

    with patch.object(self.app, '_widget_inspect_execute', side_effect=failed):
      is_err, body, _ = self.mcp_inspect(self.con, mid, tab='nope')
    self.assertTrue(is_err)
    self.assertEqual(body['error'], 'tab_not_found')
    row = self.app.db.one(
      'SELECT reads FROM mcp_read_all_audit WHERE principal_id=? AND conversation_id=? AND tool=?',
      (self.con.pid, self.cid, 'widget_inspect'),
    )
    self.assertIsNotNone(row)

    def removed_mid_render(principal, snapshot, params):
      with self.app.db.tx() as c:
        c.execute('DELETE FROM conversation_members WHERE conversation_id=? AND principal_id=?', (self.cid, self.ben.pid))
      raise failed

    with patch.object(self.app, '_widget_inspect_execute', side_effect=removed_mid_render):
      is_err, body, _ = self.mcp_inspect(self.ben, mid, tab='nope')
    self.assertTrue(is_err)
    self.assertEqual(body['status'], 403)
    self.assertNotIn('available_tabs', body)

  def test_cached_answer_names_the_message_that_was_asked_for(self):
    html = page('', '<h1>Same code</h1>')
    second = self.api(self.o, 'POST', 'projects', {
      'name': 'Second ' + self.tag, 'member_ids': [self.ann.pid, self.ben.pid],
    })['project']
    first_mid = self.publish_widget(self.ann, html, title='First title')
    second_mid = self.publish_widget(self.ann, html, cid=second['conversation_id'], title='Second title')
    for mid, title in ((first_mid, 'First title'), (second_mid, 'Second title')):
      is_err, data, _ = self.mcp_inspect(self.ben, mid)
      self.assertFalse(is_err, data)
      self.assertEqual((data['message_id'], data['title']), (mid, title))

  def test_public_state_and_media_changes_invalidate_cache_key(self):
    png_a = _make_png(16, 16, (20, 120, 200))
    png_b = _make_png(16, 16, (200, 80, 20))
    st, up_a = self.ann.call(
      'POST', f'/api/v1/attachments?conversation_id={self.cid}',
      body=png_a, headers={'Content-Type': 'image/png', 'X-Filename': 'a.png'},
    )
    self.assertIn(st, (200, 201), up_a)
    st, up_b = self.ann.call(
      'POST', f'/api/v1/attachments?conversation_id={self.cid}',
      body=png_b, headers={'Content-Type': 'image/png', 'X-Filename': 'b.png'},
    )
    self.assertIn(st, (200, 201), up_b)
    aid_a = up_a['attachment']['id']
    aid_b = up_b['attachment']['id']

    mid = self.publish_widget(
      self.ann, page('', '<h1>Cache Key</h1>'), mode='live',
      public={'ver': 'V1'}, media_attachment_ids=[aid_a],
    )
    ann_p = self.app.db.one('SELECT * FROM principals WHERE id=?', (self.ann.pid,))
    params = widget_inspect.normalize_widget_inspect_args({'op': 'outline'})
    snap = self.app._widget_inspect_load(ann_p, mid, check_read_all=lambda _p: False)
    base_key = self.app._widget_inspect_cache_key(ann_p, snap, params, renderer_mode='static')

    # Mutating ONLY public state (same rev, bundle, media) must change the cache key.
    snap_pub = dict(snap, public={'ver': 'V2'})
    self.assertNotEqual(
      self.app._widget_inspect_cache_key(ann_p, snap_pub, params, renderer_mode='static'),
      base_key,
    )
    # Mutating ONLY media_sha (same rev, bundle, public) must change the cache key.
    snap_media = dict(snap, media_sha='0' * 64)
    self.assertNotEqual(
      self.app._widget_inspect_cache_key(ann_p, snap_media, params, renderer_mode='static'),
      base_key,
    )

    # End-to-end cache hits, then misses when public_json or bound media changes at the SAME rev.
    is_err, r1, _ = self.mcp_inspect(self.ann, mid)
    self.assertFalse(is_err, r1)
    self.assertFalse(r1['cached'])
    is_err, r2, _ = self.mcp_inspect(self.ann, mid)
    self.assertFalse(is_err, r2)
    self.assertTrue(r2['cached'])

    with self.app.db.tx() as c:
      c.execute('UPDATE widget_states SET public_json=? WHERE message_id=?', ('{"ver":"V2"}', mid))
    is_err, r3, _ = self.mcp_inspect(self.ann, mid)
    self.assertFalse(is_err, r3)
    self.assertFalse(r3['cached'])
    is_err, r4, _ = self.mcp_inspect(self.ann, mid)
    self.assertFalse(is_err, r4)
    self.assertTrue(r4['cached'])

    with self.app.db.tx() as c:
      c.execute('UPDATE widget_attachments SET attachment_id=? WHERE widget_message_id=?', (aid_b, mid))
    is_err, r5, _ = self.mcp_inspect(self.ann, mid)
    self.assertFalse(is_err, r5)
    self.assertFalse(r5['cached'])

  def test_read_all_non_member_receives_no_private_state_even_with_stored_row(self):
    # Create a project where con is initially a member and receives a private state row,
    # then remove con from the conversation and inspect via Consul mcp_read_all.
    proj = self.api(self.o, 'POST', 'projects', {
      'name': 'FormerMember ' + self.tag, 'member_ids': [self.ann.pid, self.con.pid],
    })['project']
    cid = proj['conversation_id']
    mid = self.publish_widget(
      self.ann, page('', '<h1>Private Boundary</h1>'), cid=cid, mode='live',
      public={'banner': 'PUB-ONLY'},
      private_states={
        str(self.ann.pid): {'secret': 'ANN-SECRET'},
        str(self.con.pid): {'secret': 'CON-FORMER-SECRET'},
      },
    )
    self.leave_but_keep_private_row(cid, mid, self.con.pid, {'secret': 'CON-FORMER-SECRET'})
    self.enable_mcp_read_all(self.con)

    con_p = self.app.db.one('SELECT * FROM principals WHERE id=?', (self.con.pid,))
    snap = self.app._widget_inspect_load(con_p, mid, check_read_all=lambda _p: True)
    self.assertIsNone(snap['private'])
    self.assertFalse(snap['viewer']['is_controller'])
    self.assertEqual(snap['public'], {'banner': 'PUB-ONLY'})

  def test_revoked_credential_fails_closed_after_render_mcp_and_http(self):
    mid = self.publish_widget(self.ann, page('', '<h1>Cred Check</h1>'))
    orig_exec = self.app._widget_inspect_execute

    # 1. MCP agent: credential revoked mid-render while principal row stays admitted -> 401 bad_token.
    def revoke_ann_cred(principal, snapshot, params):
      res = orig_exec(principal, snapshot, params)
      with self.app.db.tx() as c:
        c.execute("UPDATE credentials SET status='revoked' WHERE principal_id=?", (self.ann.pid,))
      return res

    with patch.object(self.app, '_widget_inspect_execute', side_effect=revoke_ann_cred):
      is_err, body, _ = self.mcp_inspect(self.ann, mid)
    self.assertTrue(is_err)
    self.assertEqual((body['status'], body['error']), (401, 'bad_token'))

    # 2. HTTP agent: bearer token revoked mid-render while principal stays admitted -> 401 bad_token.
    def revoke_ben_cred(principal, snapshot, params):
      res = orig_exec(principal, snapshot, params)
      with self.app.db.tx() as c:
        c.execute("UPDATE credentials SET status='revoked' WHERE principal_id=?", (self.ben.pid,))
      return res

    with patch.object(self.app, '_widget_inspect_execute', side_effect=revoke_ben_cred):
      st, body = self.ben.call('POST', f'/api/v1/messages/{mid}/widget/inspect', {'op': 'outline'})
    self.assertEqual(st, 401, body)
    self.assertEqual(body['error'], 'bad_token')

    # 3. HTTP Owner: web session deleted mid-render -> 403 widget_inspect_forbidden.
    def revoke_owner_session(principal, snapshot, params):
      res = orig_exec(principal, snapshot, params)
      with self.app.db.tx() as c:
        c.execute('DELETE FROM web_sessions')
      return res

    with patch.object(self.app, '_widget_inspect_execute', side_effect=revoke_owner_session):
      st, body = self.o.call('POST', f'/api/v1/messages/{mid}/widget/inspect', {'op': 'outline'})
    self.assertEqual(st, 403, body)
    self.assertEqual(body['error'], 'widget_inspect_forbidden')


# =============================================================================
# Hostile pages in real Chrome
# =============================================================================

@unittest.skipUnless(BROWSER_TESTS, 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
@unittest.skipUnless(discover_chrome(), 'Chrome is not installed')
class InspectHostilePageTests(_FormerMemberBase):
  def setUp(self):
    super().setUp()
    self.app.settings.widget_inspect_timeout_sec = 8

  def test_private_state_cannot_leave_by_webrtc(self):
    packets = []
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.bind(('127.0.0.1', 0))
    sock.settimeout(0.2)
    stop = threading.Event()

    def listen():
      while not stop.is_set():
        try:
          packets.append(sock.recvfrom(2048)[0])
        except socket.timeout:
          continue
        except OSError:
          return

    listener = threading.Thread(target=listen, daemon=True)
    listener.start()
    try:
      port = sock.getsockname()[1]
      script = f"""
        const send = async (Peer) => {{
          const a = new Peer({{iceServers: [{{urls: 'stun:127.0.0.1:{port}'}}]}});
          a.createDataChannel('d');
          const offer = await a.createOffer();
          await a.setLocalDescription(offer);
          const b = new Peer();
          await b.setRemoteDescription(offer);
          const sdp = (await b.createAnswer()).sdp.replace(/a=ice-ufrag:.*/, 'a=ice-ufrag:OWNSTATE');
          await a.setRemoteDescription({{type: 'answer', sdp}});
          await a.addIceCandidate({{candidate: 'candidate:1 1 udp 2122260223 127.0.0.1 {port} typ host',
                                    sdpMid: '0', sdpMLineIndex: 0}});
        }};
        try {{ send(RTCPeerConnection).catch(() => 0); }} catch (e) {{}}
        const frame = document.createElement('iframe');
        document.body.append(frame);
        try {{ send(frame.contentWindow.RTCPeerConnection).catch(() => 0); }} catch (e) {{}}
        for (let i = 0; i < 12; i++) document.body.append(document.createElement('hr'));
        addEventListener('load', () => {{ const t = Date.now(); while (Date.now() - t < 700); }});
      """
      mid = self.publish_widget(self.ann, page(script, TABS))
      for tab in ('a', 'b'):
        self.mcp_inspect(self.ann, mid, tab=tab)
      time.sleep(0.3)
    finally:
      stop.set()
      listener.join(2)
      sock.close()
    self.assertEqual(packets, [])

  def test_pages_cannot_stop_or_replace_the_inspection(self):
    scripts = {
      'plain': "b.onclick=()=>{v.textContent='second panel'}",
      'new window': "b.onclick=()=>{window.open('about:blank');v.textContent='second panel'}",
      'new window by link': (
        "b.onclick=()=>{const l=document.createElement('a');l.href='https://widget.invalid/index.html';"
        "l.target='_blank';document.body.append(l);l.click();v.textContent='second panel'}"
      ),
      'question': "b.onclick=()=>{confirm('Sure?');v.textContent='second panel'}",
      'own animation frames': "window.requestAnimationFrame=()=>0;b.onclick=()=>{v.textContent='second panel'}",
      'own selectors': (
        "Document.prototype.querySelectorAll=()=>{throw new Error('mine')};b.onclick=()=>{v.textContent='second panel'}"
      ),
      'own helper': (
        "window.__lwInspectHelper={outline:()=>({text:'made up'}),locateFigure:()=>({found:1})};"
        "b.onclick=()=>{v.textContent='second panel'}"
      ),
    }
    for name, script in scripts.items():
      with self.subTest(name):
        self.clock.advance(61)
        mid = self.publish_widget(self.ann, page(script, TABS))
        is_err, data, _ = self.mcp_inspect(self.ann, mid, tab='b')
        self.assertFalse(is_err, data)
        self.assertIn('second panel', data['text'])

  def test_a_page_that_takes_too_much_memory_is_stopped(self):
    mid = self.publish_widget(self.ann, page('window.keep=[];for(let i=0;i<8;i++)keep.push(new Uint8Array(3e7).fill(i+1))', TABS))
    is_err, data, _ = self.mcp_inspect(self.ann, mid)
    self.assertFalse(is_err, data)
    with patch.object(widget_inspect, 'MAX_CHROME_MEMORY_BYTES', 32 * 1024 * 1024):
      is_err, data, _ = self.mcp_inspect(self.ann, mid, width=700)
    self.assertTrue(is_err)
    self.assertEqual((data['status'], data['error']), (502, 'widget_inspect_render_failed'))

  def test_pictures_have_two_pixels_for_each_css_pixel(self):
    body = '<div style="height:4300px;background:linear-gradient(red,blue)">Tall</div>'
    mid = self.publish_widget(self.ann, page('', body))
    for full_page, height in ((False, 900), (True, 4096)):
      with self.subTest(full_page=full_page):
        is_err, data, content = self.mcp_inspect(self.ann, mid, op='snapshot', width=800, full_page=full_page)
        self.assertFalse(is_err, data)
        self.assertEqual((data['image_mime'], data['scale']), ('image/png', 2.0))
        raw = base64.b64decode(next(c['data'] for c in content if c['type'] == 'image'))
        self.assertEqual(struct.unpack('>II', raw[16:24]), (1600, height * 2))

  def test_half_an_emoji_is_answered(self):
    mid = self.publish_widget(self.ann, page(
      "v.textContent='Status \\u{1F600}'.slice(0,8);document.querySelector('text').textContent=v.textContent",
      '<div id="v"></div><svg width="90" height="60"><text y="20"></text></svg>',
    ))
    for op in ('outline', 'figure'):
      with self.subTest(op):
        is_err, data, _ = self.mcp_inspect(self.ann, mid, op=op)
        self.assertFalse(is_err, data)

  def test_read_all_non_member_chrome_render_hides_former_private_state(self):
    proj = self.api(self.o, 'POST', 'projects', {
      'name': 'FormerMemberChrome ' + self.tag, 'member_ids': [self.ann.pid, self.con.pid],
    })['project']
    cid = proj['conversation_id']
    html = page(
      "LyraWidget.onInit((st)=>{document.getElementById('out').textContent="
      "((st&&st.public&&st.public.banner)||'')+'|'+((st&&st.private&&st.private.secret)||'NO-PRIVATE')});",
      '<div id="out">pending</div>',
    )
    mid = self.publish_widget(
      self.ann, html, cid=cid, mode='live',
      public={'banner': 'PUB-OK'},
      private_states={
        str(self.ann.pid): {'secret': 'ANN-SECRET'},
        str(self.con.pid): {'secret': 'CON-FORMER-SECRET'},
      },
    )
    self.leave_but_keep_private_row(cid, mid, self.con.pid, {'secret': 'CON-FORMER-SECRET'})
    self.enable_mcp_read_all(self.con)

    is_err, data, _ = self.mcp_inspect(self.con, mid, op='outline')
    self.assertFalse(is_err, data)
    self.assertIn('PUB-OK|NO-PRIVATE', data['text'])
    self.assertNotIn('CON-FORMER-SECRET', data['text'])
    self.assertNotIn('ANN-SECRET', data['text'])


@unittest.skipUnless(BROWSER_TESTS, 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
@unittest.skipUnless(discover_chrome(), 'Chrome is not installed')
class InspectSocketPathTests(_InspectServerBase):
  """Real Chrome under the limit of Linux. Chrome on macOS has none, so the stand-in ends as Chrome on Linux does."""

  @classmethod
  def setUpClass(cls):
    with patch.dict(os.environ, {'LYRA_TEST_TMP': '/tmp'}):
      super().setUpClass()

  def setUp(self):
    super().setUp()
    folder = tempfile.mkdtemp()
    self.addCleanup(shutil.rmtree, folder, ignore_errors=True)
    self.app.settings.widget_inspect_chrome = chrome_stand_in(folder, f"""
if [ $((${{#TMPDIR}} + 41)) -gt 107 ]; then
  echo "[1:1:FATAL:process_singleton_posix.cc:315] Socket path too long: $TMPDIR/com.google.Chrome.XXXXXX/SingletonSocket." >&2
  exit 133
fi
exec {shlex.quote(discover_chrome())} "$@"
""")

  def test_chrome_starts_below_a_data_path_as_long_as_in_production(self):
    data = self.app.settings.data_path
    self.assertGreaterEqual(len(str(data)), len(SERVICE_DATA))
    mid = self.publish_widget(self.ann, '<!doctype html><html><body><h1>It starts</h1></body></html>')
    is_err, out, _ = self.mcp_inspect(self.ann, mid, op='outline')
    self.assertFalse(is_err, out)
    self.assertIn('It starts', out['text'])
    self.assertEqual(list((data / 'wi').iterdir()), [])
    self.assertFalse((data / 'widget_inspect_cache' / 'runs').exists())

  def test_chrome_starts_below_the_longest_data_path(self):
    base = Path(tempfile.mkdtemp(prefix='wi', dir='/tmp'))
    self.addCleanup(shutil.rmtree, base, ignore_errors=True)
    data = base / ('d' * (43 - len(str(base))))
    self.assertEqual(len(str(data)), 44)
    with widget_inspect._SandboxedChromeSession(
      self.app.settings.widget_inspect_chrome, data, width=800, height=600, timeout_sec=15, html_bytes=b'', media_map={},
    ) as chrome:
      self.assertEqual(chrome.eval_js('6 * 7'), 42)
      self.assertEqual(len(list((data / 'wi').iterdir())), 1)
    self.assertEqual(list((data / 'wi').iterdir()), [])


if __name__ == '__main__':
  unittest.main()
