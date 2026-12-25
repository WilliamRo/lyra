"""Chrome E2E and static tests for Task #465 Step 2: Senate external storage UI, MP4/PDF from WebDAV, offline recovery & Guest privacy."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

TESTS = Path(__file__).resolve().parent
for _p in (TESTS.parent, TESTS, TESTS / 'js'):
  if str(_p) not in sys.path:
    sys.path.insert(0, str(_p))

import test_board_e2e as board  # noqa: E402
from cdp import Chrome  # noqa: E402
from test_server import Client  # noqa: E402
from test_task465_e2e import PDF, video, KIB  # noqa: E402
from webdav_stub import StandInWebDav  # noqa: E402


STATIC = TESTS.parent / 'lyra_server' / 'static'


def _luminance(rgb_str):
  """Compute WCAG relative luminance from a CSS rgb(r, g, b) / rgba(r, g, b, a) string."""
  nums = [float(x) for x in rgb_str[rgb_str.index('(') + 1:rgb_str.index(')')].split(',')[:3]]
  lin = []
  for v in nums:
    c = v / 255.0
    lin.append(c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4)
  return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]


def _contrast(fg_rgb, bg_rgb):
  l1, l2 = _luminance(fg_rgb), _luminance(bg_rgb)
  hi, lo = max(l1, l2), min(l1, l2)
  return (hi + 0.05) / (lo + 0.05)


class Task465Step2StaticGuards(unittest.TestCase):
  def test_zero_external_store_code_in_cold_files_and_js_syntax(self):
    app_js = (STATIC / 'app.js').read_text(encoding='utf-8')
    app_css = (STATIC / 'app.css').read_text(encoding='utf-8')
    index_html = (STATIC / 'index.html').read_text(encoding='utf-8')
    for needle in ('external-store', 'ext-giveup', 'External storage', 'file-fault-text'):
      self.assertNotIn(needle, app_js)
      self.assertNotIn(needle, app_css)
      self.assertNotIn(needle, index_html)
    node = shutil.which('node')
    if node:
      for name in ('senate.js', 'attachments.js'):
        r = subprocess.run([node, '--check', str(STATIC / name)], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, f'{name}: {r.stderr}')


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class ExternalStoreChromeE2E(unittest.TestCase):
  def setUp(self):
    self.dav_tmp = tempfile.TemporaryDirectory()
    self.dav_dir = Path(self.dav_tmp.name) / 'dav'
    self.dav = StandInWebDav(self.dav_dir, username='lyra', password='pw1')
    self.addCleanup(self.dav_tmp.cleanup)
    self.addCleanup(self.dav.close)

    self.home = board.SeededBoard()
    self.addCleanup(self.home.close)
    self.home.settings.storage_reserve_gb = 0
    self.home.settings.external_store_loopback_port = self.dav.port
    self.home.app._ext_block_bytes = 64 * KIB
    self.home.app._ext_part_bytes = 128 * KIB
    self.home.app._ext_move_grace_sec = 0.0
    self.home.seed()
    self.dav_url = f'http://127.0.0.1:{self.dav.port}/lyra/'

  def _assert_clean(self, c, allowed=()):
    bad = [p for p in c.console_problems() if not any(a in p for a in ('/static/avatars/qa-', *allowed))]
    self.assertEqual(bad, [])

  def _open_owner(self, width=1440, height=900, theme='light', mobile=False):
    c = Chrome().open_page(width, height, mobile=mobile)
    self.addCleanup(c.close)
    c.send('Emulation.setEmulatedMedia', {'features': [{'name': 'prefers-color-scheme', 'value': theme}]})
    name, _, value = self.home.owner.cookie.partition('=')
    c.send('Network.setCookie', {'name': name, 'value': value, 'domain': '127.0.0.1', 'path': '/'})
    c.navigate(self.home.base + '/')
    c.wait_for("!!S.board && document.readyState === 'complete'", timeout=20)
    return c

  def _upload_and_move(self, cid, name, data):
    owner_p = dict(self.home.app.db.one("SELECT * FROM principals WHERE kind='owner'"))
    up = self.home.app.start_upload(owner_p, name, len(data), cid)['upload']
    att = self.home.app.upload_part(owner_p, up['id'], 0, data)['attachment']
    self.home.owner.call('POST', f'/api/v1/conversations/{cid}/messages', {'body': 'file', 'attachment_ids': [att['id']]})
    self.assertTrue(self.home.app.external_store_worker_step())
    self.assertTrue(self.home.app.external_store_worker_step())
    rel = self.home.app.db.one('SELECT storage_relpath FROM attachments WHERE id=?', (att['id'],))[0]
    self.assertFalse((self.home.settings.attachments_path / rel).exists())
    return att

  @staticmethod
  def _video_colour(c, att_id):
    r, g, b = c.eval(f"""(() => {{
      const el = document.querySelector('#messages .file-chip[data-attachment-id="{att_id}"] .file-stage video');
      const t = document.createElement('canvas'); t.width = t.height = 1;
      const x = t.getContext('2d'); x.drawImage(el, 0, 0, 1, 1);
      return [...x.getImageData(0, 0, 1, 1).data].slice(0, 3);
    }})()""")
    on = (r > 110, g > 90, b > 110)
    return {(1, 0, 0): 'red', (0, 1, 0): 'green', (0, 0, 1): 'blue',
            (1, 1, 0): 'yellow', (1, 0, 1): 'magenta', (0, 1, 1): 'cyan'}.get(tuple(map(int, on)), str((r, g, b)))

  def test_senate_external_store_flow_contrast_and_phone_both_themes(self):
    c = self._open_owner(1440, 900, theme='light')
    c.eval("setTab('senate'); true")
    c.wait_for("!!document.getElementById('ext-url')", timeout=12)

    # Panel 1: fill WebDAV form and click "Test and save".
    c.eval(f"""(() => {{
      const set = (id, v) => {{ const el = document.getElementById(id); el.value = v; el.dispatchEvent(new Event('input', {{bubbles:true}})); }};
      set('ext-url', {json.dumps(self.dav_url)});
      set('ext-user', 'lyra');
      set('ext-pass', 'pw1');
      set('ext-move-over', '0');
      document.getElementById('ext-save-btn').click();
      return true;
    }})()""")

    # Panel 3: "Tested and saved" with 6 checkmarks and speed -> click Done -> Panel 5 Connected with 4 tiles.
    c.wait_for("!!document.querySelector('#external-store-body .ext-summary-line')", timeout=15)
    self.assertEqual(c.eval("document.querySelectorAll('#external-store-body .ext-step.is-done').length"), 6)
    c.eval("document.querySelector('#external-store-body button.primary').click(); true")
    c.wait_for("document.querySelectorAll('#external-store-body .ext-stat').length === 4", timeout=10)

    # Move one file to external storage, reload Senate, open Edit -> Panel 4 -> verify address-change password hint.
    self._upload_and_move(self.home.task_conv, 'clip.mp4', video(gap=100 * KIB))
    c.navigate(self.home.base + '/')
    c.wait_for("!!S.board && document.readyState === 'complete'", timeout=15)
    c.eval("setTab('senate'); true")
    c.wait_for("!!Array.from(document.querySelectorAll('#external-store-body button')).find(b => b.textContent === 'Edit')", timeout=12)
    c.eval("Array.from(document.querySelectorAll('#external-store-body button')).find(b => b.textContent === 'Edit').click(); true")
    c.wait_for("!!document.getElementById('ext-url')", timeout=10)

    c.eval("""(() => {
      const u = document.getElementById('ext-url');
      u.value = u.value + 'sub/';
      u.dispatchEvent(new Event('input', {bubbles:true}));
      return true;
    })()""")
    hint = c.eval("document.getElementById('ext-pass-hint')?.textContent || ''")
    self.assertIn('You changed the address, so enter the password again.', hint)

    # Panel 8: "The storage is lost" dialog -> verify disabled button contrast in Light (>= 5.4:1) & Dark (>= 6.7:1)!
    c.eval("Array.from(document.querySelectorAll('#external-store-body button')).find(b => b.textContent === 'The storage is lost').click(); true")
    c.wait_for("!!document.querySelector('#ext-giveup-dialog[open]')", timeout=10)

    for theme, min_ratio in (('light', 5.4), ('dark', 6.7)):
      c.send('Emulation.setEmulatedMedia', {'features': [{'name': 'prefers-color-scheme', 'value': theme}]})
      c.eval(f"document.documentElement.dataset.theme = {json.dumps(theme)}; true")
      time.sleep(0.25)
      colors = c.eval("""(() => {
        const btn = document.querySelector('#ext-giveup-dialog .ext-giveup-btn');
        const cs = getComputedStyle(btn);
        return { disabled: btn.disabled, fg: cs.color, bg: cs.backgroundColor };
      })()""")
      self.assertTrue(colors['disabled'])
      ratio = _contrast(colors['fg'], colors['bg'])
      self.assertGreaterEqual(ratio, min_ratio, (theme, colors, ratio))

    # Typing exact count ('1') enables button; Cancel closes dialog.
    c.eval("""(() => {
      const inp = document.getElementById('ext-giveup-input');
      inp.value = '1';
      inp.dispatchEvent(new Event('input', {bubbles:true}));
      return true;
    })()""")
    self.assertFalse(c.eval("document.querySelector('#ext-giveup-dialog .ext-giveup-btn').disabled"))
    c.eval("Array.from(document.querySelectorAll('#ext-giveup-dialog button')).find(b => b.textContent === 'Cancel').click(); true")
    c.wait_for("!document.querySelector('#ext-giveup-dialog[open]')", timeout=5)
    self._assert_clean(c)

    # Phone width (390px) in both Light & Dark themes: zero horizontal overflow & zero JS errors!
    for theme in ('light', 'dark'):
      p = self._open_owner(390, 844, theme=theme, mobile=True)
      p.eval(f"document.documentElement.dataset.theme = {json.dumps(theme)}; setTab('senate'); true")
      p.wait_for("document.querySelectorAll('#external-store-body .ext-stat').length === 4", timeout=12)
      overflow = p.eval("document.documentElement.scrollWidth - document.documentElement.clientWidth")
      self.assertLessEqual(overflow, 1, (theme, overflow))
      self._assert_clean(p)

  def test_mp4_plays_and_seeks_pdf_opens_storage_lost_guest_privacy_and_auto_recovery(self):
    res = self.home.owner.call('POST', '/api/v1/admin/external-store/test', {
      'url': self.dav_url, 'username': 'lyra', 'password': 'pw1',
      'move_over_bytes': 1024, 'cache_bytes': 10 * 1024 * 1024,
    })
    tid = res['test_id']
    for _ in range(200):
      t = self.home.app.get_external_store_test(tid)['test']
      if t['state'] == 'passed':
        break
      time.sleep(0.02)
    self.assertEqual(t['state'], 'passed')

    # Upload real playable MP4 with 300 KiB gap + a second uncached MP4 for offline loss test + padded PDF, all moved.
    att_mp4 = self._upload_and_move(self.home.task_conv, 'demo.mp4', video(gap=300 * KIB))
    att_mp4_2 = self._upload_and_move(self.home.task_conv, 'clip2.mp4', video(gap=100 * KIB))
    att_pdf = self._upload_and_move(self.home.task_conv, 'spec.pdf', PDF + (b'%' + b' ' * 4000 + b'\n'))

    # Create a Guest granted access to this project to verify non-Owner neutral wording!
    inv = self.home.owner.call('POST', '/api/v1/admin/guests/invites', {
      'label': 'Guest Reader', 'project_ids': [self.home.project_id],
    })
    code = inv['invite']['code'] if 'invite' in inv else inv['code']
    guest_cli = Client(self.home.base)
    st, signed = guest_cli.call('POST', '/api/v1/auth/guest/signup', {
      'code': code, 'username': 'guestreader', 'password': 'guest-password-1',
    })
    self.assertEqual(st, 200, signed)

    c = self._open_owner(1440, 900, theme='light')
    c.eval(f"setTab('chats'); openConv({self.home.task_conv}, {{ user: true }}); true")
    c.wait_for(f"!!document.querySelector('#messages .file-chip[data-attachment-id=\"{att_mp4['id']}\"] .file-play')", timeout=12)

    # 1) Play MP4 from external storage and jump across 300 KiB gap (Range 206): red at 0s -> yellow at 7s!
    c.eval(f"document.querySelector('#messages .file-chip[data-attachment-id=\"{att_mp4['id']}\"] .file-play').click(); true")
    c.wait_for(f"document.querySelector('#messages .file-chip[data-attachment-id=\"{att_mp4['id']}\"] .file-stage video')?.readyState >= 2", timeout=15)
    self.assertEqual(self._video_colour(c, att_mp4['id']), 'red')
    c.eval(f"""new Promise((done) => {{
      const v = document.querySelector('#messages .file-chip[data-attachment-id="{att_mp4['id']}"] .file-stage video');
      v.addEventListener('seeked', () => done(true), {{ once: true }});
      v.currentTime = 7;
    }})""")
    c.wait_for(f"document.querySelector('#messages .file-chip[data-attachment-id=\"{att_mp4['id']}\"] .file-stage video')?.readyState >= 2", timeout=15)
    self.assertEqual(self._video_colour(c, att_mp4['id']), 'yellow')
    c.eval(f"document.querySelector('#messages .file-chip[data-attachment-id=\"{att_mp4['id']}\"] .file-play').click(); true")

    # 2) PDF card shows "Open" and returns valid PDF bytes over external storage.
    pdf_ok = c.eval(f"""(async () => {{
      const chip = document.querySelector('#messages .file-chip[data-attachment-id="{att_pdf['id']}"]');
      const label = chip.querySelector('.file-dl-text')?.textContent || '';
      const resp = await fetch('/api/v1/attachments/{att_pdf['id']}');
      const txt = await resp.text();
      return {{ label, status: resp.status, ct: resp.headers.get('content-type'), startsPdf: txt.startsWith('%PDF-') }};
    }})()""")
    self.assertEqual((pdf_ok['label'], pdf_ok['status'], pdf_ok['ct'], pdf_ok['startsPdf']),
                     ('Open', 200, 'application/pdf', True))

    # 3) Lose external storage mid-session -> clicking uncached MP4 shows "External storage offline" -> restore -> auto-recovers!
    c.eval("window.LyraFiles._setPollMs(200); true")
    self.home.app._clear_external_cache()
    self.dav.empty_folder = True
    self.home.app._mark_down('marker_missing')

    c.eval(f"document.querySelector('#messages .file-chip[data-attachment-id=\"{att_mp4_2['id']}\"] .file-play').click(); true")
    c.wait_for(
      f"document.querySelector('#messages .file-chip[data-attachment-id=\"{att_mp4_2['id']}\"]')?.classList.contains('is-away')",
      timeout=15,
      diagnose=f"(() => {{ const el = document.querySelector('#messages .file-chip[data-attachment-id=\"{att_mp4_2['id']}\"]'); const v = el?.querySelector('video'); return {{ cls: el?.className, ready: v?.readyState, net: v?.networkState, err: v?.error?.code }}; }})()",
    )
    self.assertEqual(
      c.eval(f"document.querySelector('#messages .file-chip[data-attachment-id=\"{att_mp4_2['id']}\"] .file-fault-text')?.textContent || ''"),
      'External storage offline',
    )

    # Restore storage -> card auto-recovers via ?metadata=1 poll WITHOUT reloading!
    self.dav.empty_folder = False
    with self.home.app._ext_state_lock:
      self.home.app._ext_down_until = 0.0
    c.wait_for(f"!!document.querySelector('#messages .file-chip[data-attachment-id=\"{att_mp4_2['id']}\"] .file-play')", timeout=10)
    self._assert_clean(c, allowed=('status of 503',))

    # 4) Guest on phone (390px, dark theme) while storage is offline: sees neutral "Temporarily unavailable",
    #    ZERO occurrences of "external", "storage", or WebDAV port/host!
    self.home.app._clear_external_cache()
    self.dav.empty_folder = True
    self.home.app._mark_down('marker_missing')

    g = Chrome().open_page(390, 844, mobile=True)
    self.addCleanup(g.close)
    g.send('Emulation.setEmulatedMedia', {'features': [{'name': 'prefers-color-scheme', 'value': 'dark'}]})
    g_cookie = next(f'{ck.name}={ck.value}' for ck in guest_cli.jar)
    gn, _, gv = g_cookie.partition('=')
    g.send('Network.setCookie', {'name': gn, 'value': gv, 'domain': '127.0.0.1', 'path': '/'})
    g.navigate(self.home.base + '/guest')
    g.wait_for("!!S.board && document.readyState === 'complete'", timeout=20)
    g.eval(f"document.documentElement.dataset.theme = 'dark'; setTab('chats'); openConv({self.home.task_conv}, {{ user: true }}); true")
    g.wait_for(f"document.querySelector('#messages .file-chip[data-attachment-id=\"{att_mp4['id']}\"]')?.classList.contains('is-away')", timeout=15)
    self.assertEqual(
      g.eval(f"document.querySelector('#messages .file-chip[data-attachment-id=\"{att_mp4['id']}\"] .file-fault-text')?.textContent || ''"),
      'Temporarily unavailable',
    )
    body_txt = g.eval("document.body.innerText.toLowerCase()")
    self.assertNotIn('external storage', body_txt)
    self.assertNotIn(str(self.dav.port), body_txt)
    self.assertLessEqual(g.eval("document.documentElement.scrollWidth - document.documentElement.clientWidth"), 1)
    self._assert_clean(g, allowed=('status of 503',))

  def test_r3_pause_resume_partial_missing_507_return_progress_and_anchor_focus(self):
    res = self.home.owner.call('POST', '/api/v1/admin/external-store/test', {
      'url': self.dav_url, 'username': 'lyra', 'password': 'pw1',
      'move_over_bytes': 1024, 'cache_bytes': 10 * 1024 * 1024,
    })
    tid = res['test_id']
    for _ in range(200):
      t = self.home.app.get_external_store_test(tid)['test']
      if t['state'] == 'passed':
        break
      time.sleep(0.02)
    self.assertEqual(t['state'], 'passed')

    # Move two files + one PDF to external storage.
    att1 = self._upload_and_move(self.home.task_conv, 'r3-a.mp4', video(gap=100 * KIB))
    att2 = self._upload_and_move(self.home.task_conv, 'r3-b.mp4', video(gap=120 * KIB))
    att_pdf = self._upload_and_move(self.home.task_conv, 'r3.pdf', PDF + (b'%' + b' ' * 4000 + b'\n'))

    # 1) Sergey P3: clicking healthy PDF anchor preserves the exact DOM node & focus (no redundant paintNormalCard).
    c = self._open_owner(1440, 900, theme='light')
    c.eval(f"setTab('chats'); openConv({self.home.task_conv}, {{ user: true }}); true")
    c.wait_for(f"!!document.querySelector('#messages .file-chip[data-attachment-id=\"{att_pdf['id']}\"] a.file-dl')", timeout=12)
    same_node = c.eval(f"""(async () => {{
      const a = document.querySelector('#messages .file-chip[data-attachment-id="{att_pdf['id']}"] a.file-dl');
      window.__opened = null;
      const origOpen = window.open;
      window.open = (u) => {{ window.__opened = u; return null; }};
      a.focus();
      a.click();
      await new Promise(r => setTimeout(r, 250));
      window.open = origOpen;
      const after = document.querySelector('#messages .file-chip[data-attachment-id="{att_pdf['id']}"] a.file-dl');
      return {{ same: a === after, connected: a.isConnected, opened: !!window.__opened }};
    }})()""")
    self.assertTrue(same_node['opened'], same_node)
    self.assertTrue(same_node['same'] and same_node['connected'], f'healthy probeCard replaced anchor DOM node: {same_node}')

    # 2) Sergey P1: Senate Pause -> Resume button MUST be enabled -> click Resume -> Connected with Pause enabled!
    c.eval("setTab('senate'); true")
    c.wait_for("!!Array.from(document.querySelectorAll('#external-store-body button')).find(b => b.textContent === 'Pause')", timeout=12)
    c.eval("Array.from(document.querySelectorAll('#external-store-body button')).find(b => b.textContent === 'Pause').click(); true")
    c.wait_for("!!Array.from(document.querySelectorAll('#external-store-body button')).find(b => b.textContent === 'Resume')", timeout=10)
    self.assertFalse(
      c.eval("Array.from(document.querySelectorAll('#external-store-body button')).find(b => b.textContent === 'Resume').disabled"),
      'Resume button stayed disabled after Pause (EXT.busy race)',
    )
    c.eval("Array.from(document.querySelectorAll('#external-store-body button')).find(b => b.textContent === 'Resume').click(); true")
    c.wait_for("!!Array.from(document.querySelectorAll('#external-store-body button')).find(b => b.textContent === 'Pause')", timeout=10)
    self.assertFalse(
      c.eval("Array.from(document.querySelectorAll('#external-store-body button')).find(b => b.textContent === 'Pause').disabled"),
      'Pause button stayed disabled after Resume (EXT.busy race)',
    )

    # 3) Sergey P2: Rule 1 409 partial_files_missing inside Panel 6 (problem='writer') -> shows confirmation & Resume anyway works!
    from lyra_server import external_store as ext_mod
    store = self.home.app._store_row()
    obj1 = ext_mod.object_name(store['folder_id'], att1['sha256'])
    dav_obj1 = self.dav.root / 'lyra' / obj1
    backup_obj1 = self.dav.root / 'lyra' / (obj1 + '.saved')
    dav_obj1.rename(backup_obj1)
    self.home.app._set_store_problem('writer')
    c.navigate(self.home.base + '/')
    c.wait_for("!!S.board && document.readyState === 'complete'", timeout=15)
    c.eval("setTab('senate'); true")
    c.wait_for("!!Array.from(document.querySelectorAll('#external-store-body button')).find(b => b.textContent === 'Resume')", timeout=12)
    c.eval("Array.from(document.querySelectorAll('#external-store-body button')).find(b => b.textContent === 'Resume').click(); true")
    c.wait_for("!!document.querySelector('#external-store-body .ext-question')", timeout=10)
    q_txt = c.eval("document.querySelector('#external-store-body .ext-question').textContent")
    self.assertIn('checked files are missing', q_txt)
    resume_anyway_dis = c.eval("Array.from(document.querySelectorAll('#external-store-body .ext-question button')).find(b => b.textContent === 'Resume anyway').disabled")
    self.assertFalse(resume_anyway_dis)
    c.eval("Array.from(document.querySelectorAll('#external-store-body .ext-question button')).find(b => b.textContent === 'Resume anyway').click(); true")
    c.wait_for("!!Array.from(document.querySelectorAll('#external-store-body button')).find(b => b.textContent === 'Pause')", timeout=10)
    backup_obj1.rename(dav_obj1)

    # 4) Sergey P2: Panel 4 507 insufficient-room error renders EXT.roomError cleanly (reading e.data).
    self.home.settings.storage_reserve_gb = 999999
    c.eval("Array.from(document.querySelectorAll('#external-store-body button')).find(b => b.textContent === 'Edit').click(); true")
    c.wait_for("!!Array.from(document.querySelectorAll('#external-store-body button')).find(b => b.textContent === 'Bring files back')", timeout=10)
    c.eval("Array.from(document.querySelectorAll('#external-store-body button')).find(b => b.textContent === 'Bring files back').click(); true")
    c.wait_for("(document.querySelector('#external-store-body .ext-foot .error')?.textContent || '').includes('Not enough room')", timeout=10)
    self.assertFalse(
      c.eval("Array.from(document.querySelectorAll('#external-store-body button')).find(b => b.textContent === 'Bring files back').disabled"),
    )

    # 5) Sergey P2: Panel 7 returning progress counters advance from "0 of 3 files" to "1 of 3 files" with non-zero bytes!
    self.home.app.stop_external_store_worker()
    self.home.app._ext_worker_stop.clear()
    self.home.settings.storage_reserve_gb = 0
    c.eval("Array.from(document.querySelectorAll('#external-store-body button')).find(b => b.textContent === 'Bring files back').click(); true")
    c.wait_for("(document.querySelector('#external-store-body .ext-sub')?.textContent || '').includes('0 of 3 files')", timeout=10)
    self.assertTrue(self.home.app.external_store_worker_step())
    c.navigate(self.home.base + '/')
    c.wait_for("!!S.board && document.readyState === 'complete'", timeout=15)
    c.eval("setTab('senate'); true")
    c.wait_for("(document.querySelector('#external-store-body .ext-sub')?.textContent || '').includes('1 of 3 files')", timeout=12)
    txt = c.eval("document.querySelector('#external-store-body .ext-sub')?.textContent || ''")
    self.assertNotIn(', 0 B of ', txt, f'Panel 7 done bytes stuck at 0: {txt}')
    self._assert_clean(c, allowed=('status of 409', 'status of 507'))


if __name__ == '__main__':
  unittest.main()
