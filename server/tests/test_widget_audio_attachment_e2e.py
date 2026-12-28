"""The board can buffer a matching private file without an audio sender."""
import os
from pathlib import Path
import sys
import time
import unittest

TESTS = Path(__file__).resolve().parent
if str(TESTS) not in sys.path:
  sys.path.insert(0, str(TESTS))

import test_task373_e2e as audio  # noqa: E402
import test_task442_e2e as frames  # noqa: E402
import test_task465_e2e as files  # noqa: E402


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'requires Chrome')
class AttachmentPlayback(files.LargeFileBoard):
  def setUp(self):
    super().setUp()
    data, sha, duration = audio.build_test_m4a(num_frames=160, pad_per_frame=256)
    msg = self.post(('sample.m4a', data), conv=self.dm)
    self.aid = msg['attachments'][0]['id']
    self.mid = self.by('dario').call('POST', f'/api/v1/conversations/{self.dm}/widgets', {
      'html': audio.EMBEDDED_WIDGET_HTML, 'summary': 'Audio', 'title': 'Audio', 'height_hint': 120,
      'mode': 'live', 'public': {'recording': {'assetId': 1, 'message': msg['id']}},
    })['message']['id']
    with self.home.app.db.tx() as db:
      db.execute('INSERT INTO widget_audio_assets(id,widget_message_id,sha256,size,mime,codec,duration_ms,created_at) '
                 'VALUES (?,?,?,?,?,?,?,?)', (1, self.mid, sha, len(data), 'audio/mp4', 'mp4a.40.2', duration, time.time()))
    self.ui = frames.Task442E2E()

  def player(self, script=''):
    c = self.page(conv=self.dm, script="""
      window.downloads = window.sessions = 0;
      const original = window.fetch.bind(window);
      window.fetch = async (url, opts) => {
        if (String(url).includes('/audio/sessions')) ++window.sessions;
        const res = await original(url, opts);
        if (String(url) === '/api/v1/attachments/%d') {
          ++window.downloads;
          %s
        }
        return res;
      };
    """ % (self.aid, script))
    self.show(c, 'uncached')
    return c

  def show(self, c, state):
    self.ui.ready(c, self.mid)
    c.eval(f"""document.querySelector('{self.ui.card(self.mid)} iframe').scrollIntoView({{block:'center',behavior:'instant'}}); true""")
    self.ui.press(c, self.mid, 'Audio', '#show')
    self.ui.until(c, 'Audio', 'window.__states.at(-1)?.state', state)

  def test_no_sender_play_then_reopen_from_cache(self):
    c = self.player()
    self.assertEqual(c.eval('downloads'), 0)
    self.ui.press(c, self.mid, 'Audio', '#play')
    self.ui.until(c, 'Audio', 'window.__states.some(s => s.state==="cached" && s.playing)', True)
    self.assertFalse(self.ui.frame(c, 'Audio', 'window.__states.some(s => "attachment_id" in s)'))
    self.assertEqual(c.eval('[downloads,sessions]'), [1, 0])
    c.navigate(self.home.base + '/')
    c.wait_for("!!S.board && document.readyState === 'complete'", timeout=20)
    self.open(c, self.dm)
    self.show(c, 'cached')
    self.ui.press(c, self.mid, 'Audio', '#play')
    self.ui.until(c, 'Audio', 'window.__states.some(s => s.playing)', True)
    self.assertEqual(c.eval('[downloads,sessions]'), [0, 0])

  def test_corrupt_response_fails_before_play_or_cache(self):
    c = self.player("""
      const bytes = new Uint8Array(await res.arrayBuffer());
      bytes[bytes.length - 1] ^= 1;
      return new Response(bytes, {headers:res.headers});
    """)
    self.ui.press(c, self.mid, 'Audio', '#play')
    self.ui.until(c, 'Audio', 'window.__states.at(-1)?.state', 'direct_failed')
    self.assertFalse(self.ui.frame(c, 'Audio', 'window.__states.some(s => s.playing || s.cached)'))
    self.assertEqual(c.eval('[downloads,sessions]'), [1, 0])
    self.show(c, 'uncached')

  def test_removed_during_transfer_is_not_published(self):
    c = self.player("""
      const bytes = await res.arrayBuffer();
      await new Promise(resolve => { window.finishDownload = resolve; });
      return new Response(bytes, {headers:res.headers});
    """)
    self.ui.press(c, self.mid, 'Audio', '#play')
    c.wait_for('!!window.finishDownload')
    with self.home.app.db.tx() as db:
      db.execute('UPDATE attachments SET removed_at=? WHERE id=?', (time.time(), self.aid))
    c.eval('finishDownload(); true')
    self.ui.until(c, 'Audio', 'window.__states.at(-1)?.state', 'direct_failed')
    self.assertFalse(self.ui.frame(c, 'Audio', 'window.__states.some(s => s.playing || s.cached)'))
    self.assertEqual(c.eval('[downloads,sessions]'), [1, 0])
    self.show(c, 'sender_unavailable')
