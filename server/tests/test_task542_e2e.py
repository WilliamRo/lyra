"""Task #542. One real Chrome tab per launch, with the normal board server and cookie."""
import json
import os
from pathlib import Path
import sys
import unittest

TESTS = Path(__file__).resolve().parent
sys.path[:0] = [str(TESTS), str(TESTS.parent), str(TESTS / 'js')]

from cdp import Chrome
from qa_board import PASSWORD, png_bytes
import test_task437_bridge_e2e as bridge
import test_task536_calendar_e2e as calendar
import test_task440_e2e as board

J = json.dumps
HTML = """<title>Field notes</title>
<style>
body {margin:0;background:light-dark(#f5f6f9,#13161c);color:light-dark(#182333,#f4f6fa);font:16px system-ui}
main {width:min(82%,660px);margin:auto;padding-top:15vh}
h1 {font:500 clamp(36px,6vw,72px) Georgia;margin:0 0 32px}
section {border-block:1px solid #8b91994d;display:flex;align-items:center;justify-content:space-between;padding:24px 0}
strong {font:500 52px system-ui;font-variant-numeric:tabular-nums}small {font:600 13px system-ui;letter-spacing:.08em}
button {background:#205dba;color:white;border:none;border-radius:30px;padding:14px 24px;font:500 16px system-ui;cursor:pointer}
</style>
<main><small>STUDY SESSION</small><h1>Field notes</h1>
<section><div>Observations<br><strong>0</strong></div><button>Add one</button></section></main>
<script>
const count = document.querySelector('strong');
LyraWidget.onState(s => count.textContent = s.public.count);
document.querySelector('button').onclick = () => count.textContent++;
</script>"""
PHONE = 'Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 Version/18.0 Mobile/15 Safari/604.1'
MAC = 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 Version/18.0 Safari/605.1.15'


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class WebAppE2E(unittest.TestCase):
  setUpClass = classmethod(calendar.CalendarChangesE2E.setUpClass.__func__)
  setUp = calendar.CalendarChangesE2E.setUp
  seed = calendar.CalendarChangesE2E.seed
  card = bridge.Task437BridgeE2E.card
  press = bridge.Task437BridgeE2E.press
  frame = bridge.Task437BridgeE2E.frame
  until = bridge.Task437BridgeE2E.until

  def launch(self, route, phone, theme, mode='', auth=True, setup=None, size=None):
    c = Chrome().open_page(*(size or ((390, 844) if phone else (1440, 900))), mobile=phone)
    self.addCleanup(c.close)
    c.send('Emulation.setTimezoneOverride', {'timezoneId': self.zone})
    c.send('Emulation.setUserAgentOverride', {'userAgent': PHONE if phone else MAC})
    c.send('Emulation.setEmulatedMedia', {'features': [
      {'name': 'prefers-color-scheme', 'value': theme}, {'name': 'prefers-reduced-motion', 'value': 'reduce'}]})
    if mode == 'navigator':
      c.send('Page.addScriptToEvaluateOnNewDocument', {'source': "Object.defineProperty(navigator,'standalone',{value:true})"})
    if mode == 'display':
      c.send('Page.addScriptToEvaluateOnNewDocument', {'source': """{
        const mm = window.matchMedia;
        window.matchMedia = q => q === '(display-mode: standalone)' ? {matches:true} : mm.call(window,q);
      }"""})
    if setup:
      c.send('Page.addScriptToEvaluateOnNewDocument', {'source': setup})
    if auth:
      name, _, value = self.home.owner.cookie.partition('=')
      c.send('Network.setCookie', {'name': name, 'value': value, 'domain': '127.0.0.1', 'path': '/'})
    c.navigate(self.home.base + route)
    self.assertEqual(c.eval('document.documentElement.scrollWidth <= innerWidth'), True)
    return c

  def wait(self, c, expr):
    c.wait_for(expr, timeout=9, diagnose=lambda: (c.eval('document.body.innerText.slice(0,350)'), c.console_problems()[:3]))

  def full(self, c, selector):
    self.assertFalse(c.eval("!!document.querySelector('#wa-guide')"))
    self.assertEqual(c.eval("""(() => { const r=document.querySelector(%s).getBoundingClientRect();
      return [r.x,r.y,r.width-innerWidth,r.height-innerHeight] })()""" % J(selector)), [0, 0, 0, 0])

  def shot(self, c, name):
    folder = os.environ.get('TASK542_SHOT_DIR')
    if folder:
      c.screenshot(str(Path(folder) / (name + '.png')))

  def test_main_board_entry_points(self):
    fixture = board.Task440E2E
    mid = fixture._widget(self, 'Tiles', 'static')
    fixture._ops(self, [{'op': 'pin', 'widget_message_id': mid},
                        dict(op='native', id='calendar', pinned=True, header=True, mobile=False)])
    c = fixture._page(self, reduced=True)
    c.eval("window.links=[]; window.open=(...a) => links.push(a);true")
    fixture._open_conv(self, c, self.conv_of[mid])
    more = self.card(mid) + ' .lw-tool[aria-label="More"]'
    self.wait(c, "!!document.querySelector(%s)" % J(more))
    c.eval('document.querySelector(%s).click()' % J(more))
    self.wait(c, "!!document.querySelector('[data-lw-act=webapp]')")
    c.eval("document.querySelector('[data-lw-act=webapp]').click()")
    for selector in [f'#atrium-bar [data-at-mid="{mid}"]', '[data-at-native=calendar]']:
      self.wait(c, '!!document.querySelector(%s)' % J(selector))
      c.eval("document.querySelector(%s).dispatchEvent(new MouseEvent('contextmenu',{bubbles:true,cancelable:true}))" % J(selector))
      button = """[...document.querySelectorAll('.atrium-menu-item, .atrium-calendar-options button')]
                  .find(b => b.textContent === 'Open as Web App')"""
      self.wait(c, '!!' + button)
      c.eval(button + '.click()')
    self.assertEqual(c.eval('links'), [[f'/app/widget/{mid}#install', '_blank', 'noopener']]*2 +
                     [['/app/calendar#install', '_blank', 'noopener']])
    self.assertEqual(c.eval('__errs'), [])
    self.assertFalse(c.eval("performance.getEntriesByType('resource').some(r => r.name.includes('/static/webapp.'))"))

  def test_sign_in_and_guide(self):
    c = self.launch('/app/calendar', True, 'light', auth=False)
    self.assertTrue(c.eval('document.forms[0].elements.remember.checked'))
    self.assertFalse(c.eval('!!document.querySelector("link[rel=manifest]")'))
    self.shot(c, 'login-phone')
    c.eval("""const f=document.forms[0];f.elements.username.value='owner';f.elements.password.value=%s;
              f.requestSubmit();true""" % J(PASSWORD))
    self.wait(c, "!!document.querySelector('.cal-body')")
    self.assertEqual(c.eval('location.pathname'), '/app/calendar')
    guide = c.eval("document.querySelector('#wa-guide').innerText")
    for key in ['Page menu → Tap Share → Add to Home Screen', 'Copy link', 'Back to Lyra']:
      self.assertIn(key, guide)
    self.shot(c, 'guide-phone')
    c.eval("document.querySelector('#wa-guide button:last-child').click()")
    self.full(c, '.cal')
    c.navigate(self.home.base + '/app/calendar')
    self.wait(c, "!!document.querySelector('.cal-body')")
    self.full(c, '.cal')
    c.send('Network.clearBrowserCookies')
    c.eval("document.dispatchEvent(new Event('visibilitychange'))")
    self.wait(c, "!!document.querySelector('#wa-login')")
    self.assertEqual(c.eval('document.title'), 'Lyra Calendar')
    d = self.launch('/app/calendar', False, 'dark')
    self.assertIn('File → Add to Dock', d.eval("document.querySelector('#wa-guide').innerText"))
    self.shot(d, 'guide-desktop')
    self.assertFalse(d.eval("document.querySelector('#wa-guide').textContent.includes('Copy link')"))

  def test_installed_guide_theme_and_return(self):
    eid = self.seed(title='Field work', source_conversation_id=self.senders[0][1])
    self.home.agents['gem'].call('PATCH', f'{calendar.PATH}/{eid}', dict(
      action='move', expected_version=1, start_minute=735, end_minute=810, reason='Later train'))
    c = self.launch('/app/calendar#install', True, 'dark', 'navigator')
    self.wait(c, "!!document.querySelector('.cal-b[data-id=\"%s\"]')" % eid)
    self.assertEqual(c.eval('location.pathname+location.hash'), '/app/calendar')
    self.assertTrue(c.eval("document.querySelector('#wa-guide')?.offsetHeight>0"))
    self.assertEqual(c.eval("""[...document.querySelectorAll('meta[name=theme-color]')]
      .filter(x => matchMedia(x.media).matches).map(x=>x.content)"""), ['#121316'])
    self.assertIn('interactive-widget=resizes-content', c.eval("document.querySelector('meta[name=viewport]').content"))
    c.eval("document.querySelector('#wa-guide button:last-child').click()")
    self.full(c, '.cal')
    c.eval("""navigation.addEventListener('navigate', e => {
      if (new URL(e.destination.url).pathname === '/') { e.preventDefault(); window.tried = true; }
    }); document.querySelector('.cal-b').click(); true""")
    jump = "[...document.querySelectorAll('.cal-slip button')].find(b => b.textContent==='Return to Lyra')"
    self.wait(c, "!!" + jump)
    c.eval(jump + '.click();true')
    self.wait(c, 'window.tried')
    self.full(c, '.cal')
    self.assertEqual(c.eval("getComputedStyle(document.querySelector('dialog.calendar')).outlineStyle"), 'none')

  def shrink(self, c, height):
    # Simulate WebKit shrinking only the visual viewport when the keyboard opens.
    c.eval("""Object.defineProperty(visualViewport,'height',{configurable:true,value:%s});
      visualViewport.dispatchEvent(new Event('resize'));true""" % height)
    self.wait(c, "Math.round(document.querySelector('#wa-app').getBoundingClientRect().bottom)===%s" % height)

  def test_phone_evening_entry_above_keyboard(self):
    self.seed(title='Evening', start_minute=1230, end_minute=1290)
    self.evening_entry(390, 844, 508)

  def test_wide_evening_entry_above_keyboard(self):
    self.seed(title='Evening', start_minute=1230, end_minute=1290)
    for width, height, visible in [(834, 1194, 790), (1194, 834, 480), (844, 390, 200)]:
      with self.subTest(size=(width, height)):
        self.evening_entry(width, height, visible)

  def evening_entry(self, width, height, visible):
    c = self.launch('/app/calendar', True, 'light', 'navigator', size=(width, height))
    self.wait(c, "!!document.querySelector('.cal-b')")
    c.eval("document.querySelector('.cal-b').click()")
    self.wait(c, "!!document.querySelector('.cal-slip .edit')")
    c.eval("document.querySelector('.cal-slip .edit').click()")
    self.wait(c, "!!document.querySelector('.cal-write input.name')")
    c.eval("document.querySelector('.cal-write input.name').focus()")
    self.shrink(c, visible)
    self.wait(c, """(() => {const r=document.activeElement.getBoundingClientRect();
      return document.activeElement.matches('input.name') && r.top>=0 && r.bottom<=%s;})()""" % visible)
    self.wait(c, """(() => {const r=document.querySelector('.cal-draft').getBoundingClientRect();
      return r.top>=0 && r.bottom<=%s;})()""" % visible)
    self.shot(c, 'above-keyboard' if width == 390 else f'above-keyboard-{width}')
    self.shrink(c, height)
    self.full(c, '.cal')

  def test_guest_sign_in_static(self):
    self.home.seed_guests()
    cid = self.home.task_conv
    msg = self.home.agents['dario'].call('POST', f'/api/v1/conversations/{cid}/widgets', dict(
      mode='static', title='Atlas', summary='Map', html='<title>Atlas</title><h1>Map</h1>'))['message']
    url = '/app/widget/' + str(msg['id'])
    c = self.launch(url, True, 'dark', 'navigator', auth=False, setup="""
      window.EventSource=class extends EventSource {constructor(...a){super(...a);window.source=this}};""")
    c.eval("""const f=document.forms[0];f.querySelector('[data-login-role=guest]').click();f.elements.username.value='alice';
              f.elements.password.value=%s;f.requestSubmit();true""" % J(PASSWORD))
    self.wait(c, "document.querySelector('#wa-app')?.dataset.guest === '1' && !!document.querySelector('.lw-body iframe')")
    self.until(c, 'Atlas', "document.querySelector('h1').textContent", 'Map')
    self.full(c, '.lw-body iframe')
    self.assertEqual(c.eval('location.pathname'), url)
    self.assertTrue(c.eval("!window.__lyraBootPreload && !document.querySelector('#main')"))
    c.eval("document.querySelector('.lw-body iframe').focus()")
    self.shrink(c, 508)
    self.wait(c, "document.querySelector('.lw-body iframe').getBoundingClientRect().bottom===508")
    self.shrink(c, 844)
    # Guest SSE projects read marks down to the two chat IDs, with no principal ID.
    self.wait(c, "source.readyState===1 && document.querySelector('.lw-card')._lw.readAt>0")
    self.assertEqual(c.eval("""(() => {
      const get=window.fetch, reads=[];window.fetch=(url,...args)=>{reads.push(url);return get(url,...args)};
      const id=Number(document.querySelector('#wa-app').dataset.cid);
      source.dispatchEvent(new MessageEvent('conversation',{data:JSON.stringify({id,conversation_id:id})}));
      window.fetch=get;return reads;
    })()"""), [])
    gid = c.eval("document.querySelector('#wa-app').dataset.viewer")
    self.home.owner.call('PATCH', f'/api/v1/admin/guests/{gid}', {'project_ids': []})
    c.eval("document.dispatchEvent(new Event('visibilitychange'))")
    self.wait(c, "document.title === 'Unavailable · Lyra'")
    self.assertFalse(c.eval("!!document.querySelector('iframe, link[rel=manifest]')"))

  def test_records_actions_and_media(self):
    name, cid = self.senders[0]
    author = self.home.agents[name]
    image = author.call('POST', '/api/v1/attachments', raw=png_bytes(), headers={'X-Filename': 'sample.png'})['attachment']
    mid = author.call('POST', f'/api/v1/conversations/{cid}/widgets', dict(
      mode='live', title='Suggestions', html=bridge.BOX, summary='Suggestions', public={},
      media_attachment_ids=[image['id']]))['message']['id']
    c = self.launch(f'/app/widget/{mid}', False, 'light', 'display')
    self.until(c, 'Suggestions', 'window.__records?.length', 0)
    url = f'/api/v1/messages/{mid}/widget'
    author.call('POST', url + '/records', {'topic': 'ideas', 'title': 'Study group'})
    self.until(c, 'Suggestions', 'window.__records[0]?.title', 'Study group')
    self.assertTrue(self.frame(c, 'Suggestions', """(async () => {
      const m = LyraWidget.media, entries = await m.list();
      const thumb = await m.get(entries[0].id, {size:'thumb'});
      return !!thumb && entries.length === 1;
    })()"""))
    self.frame(c, 'Suggestions', """document.getElementById('send').onclick = () =>
      LyraWidget.act('vote', { choice: 'A' }).then(a => window.done = a.action_id, e => window.done = e.code); true""")
    self.press(c, mid, 'Suggestions', '#send')
    self.until(c, 'Suggestions', '!!window.done', True)
    aid = self.frame(c, 'Suggestions', 'window.done')
    author.call('POST', url + f'/actions/{aid}/reject', {'reason': 'Already counted'})
    self.wait(c, """(() => {const s=document.querySelector('.lw-strip.error');
      return s?.offsetHeight && s.innerText.includes('Already counted') &&
        s.getBoundingClientRect().top >= document.querySelector('.lw-frame').getBoundingClientRect().bottom;})()""")
    self.shot(c, 'refused')
    c.eval("document.querySelector('.lw-strip button').click()")
    self.wait(c, "document.querySelector('.lw-frame').offsetHeight===innerHeight")

  def test_calendar_stream(self):
    self.seed(day_date=self.today.isoformat(), title='Research review')
    for phone, theme in [(False, 'light'), (True, 'dark')]:
      with self.subTest(phone=phone):
        c = self.launch('/app/calendar', phone, theme, 'navigator' if phone else 'display')
        self.wait(c, "document.querySelector('.cal')?.textContent.includes('Research review')")
        self.full(c, '.cal')
        self.assertFalse(c.eval("document.querySelector('.cal-exit').offsetWidth"))
        c.send('Input.dispatchKeyEvent', {'type': 'keyDown', 'key': 'Escape', 'code': 'Escape'})
        self.assertTrue(c.eval("document.querySelector('dialog.calendar').open"))
        title = 'Office hours' if phone else 'Seminar'
        self.seed(title=title, day_date=self.today.isoformat(), start_minute=900 if phone else 840,
                  end_minute=955 if phone else 890)
        self.wait(c, "document.querySelector('.cal').textContent.includes(%s)" % J(title))
        self.screens(c, 'calendar', phone, theme)
        c.eval("document.querySelector('.cal-new').click()")
        self.wait(c, "!!document.querySelector('.cal-write input.name')")

  def screens(self, c, kind, phone, theme):
    prefix = kind + ('-phone-' if phone else '-desktop-')
    self.shot(c, prefix + theme)
    other = 'dark' if theme == 'light' else 'light'
    c.eval("LyraBrand.applyTheme(%s)" % J(other))
    c.eval("new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(() => setTimeout(resolve, 140))))")
    self.shot(c, prefix + other)

  def test_widget_read_rechecks_viewer_and_cancellation(self):
    mid = board.Task440E2E._widget(self, 'Calendar notes', 'static')
    # Simulate a different session on first read and cancellation at refresh.
    # Keep the real endpoint, altering only the metadata for those two reads.
    setup = """const original=window.fetch;
      window.fetch=async (url, options)=>{
        const res=await original(url, options);
        if (!url.endsWith('/widget') || !res.ok) return res;
        const n=Number(sessionStorage.testReads || 0)+1;
        sessionStorage.testReads=n;
        if (n!==1 && n!==3) return res;
        const data=await res.json();
        if(n===1) data.viewer.id++; else data.cancelled=true;
        return new Response(JSON.stringify(data));
      };"""
    c = self.launch(f'/app/widget/{mid}', False, 'light', 'display', setup=setup)
    self.wait(c, "Number(sessionStorage.testReads)>=4 && !!document.querySelector('.lw-body iframe')")
    self.full(c, '.lw-body iframe')

  def test_reconnect_once_and_show_offline(self):
    name, cid = self.senders[0]
    author = self.home.agents[name]
    mid = author.call('POST', f'/api/v1/conversations/{cid}/widgets', dict(
      mode='live', title='Log', summary='Log', public={'count': 12},
      html=HTML.replace('Field notes', 'Log') +
      '<script>window.lines=[];LyraWidget.chat.onMessage(m=>lines.push(m.body))</script>'
    ))['message']['id']
    setup = """window.streams=[];window.skew=0;
      const now=Date.now;Date.now=()=>now()+skew;
      window.EventSource=class extends EventSource {constructor(...a){super(...a);streams.push(this)}};"""
    c = self.launch(f'/app/widget/{mid}', True, 'dark', 'navigator', setup=setup)
    self.until(c, 'Log', 'window.lines', [])
    self.wait(c, "streams[0].readyState===1 && document.querySelector('.lw-card')._lw.readAt>0")
    c.eval('streams[0].close()')
    author.call('POST', f'/api/v1/messages/{mid}/widget/chat', {'body': 'During gap'})
    c.eval('skew+=12000;streams[0].onerror();true')
    self.assertTrue(c.eval("document.querySelector('.lw-strip').hidden"))
    self.wait(c, 'streams.length===2 && streams[1].readyState===1')
    self.until(c, 'Log', 'window.lines', ['During gap'])
    c.eval('streams[1].close();streams[1].onerror();true')
    self.wait(c, """(() => {const s=document.querySelector('.lw-strip.warn');
      return s?.offsetHeight && s.innerText.includes('Offline') &&
        s.getBoundingClientRect().top>=document.querySelector('.lw-frame').getBoundingClientRect().bottom;})()""")
    self.shot(c, 'offline-phone')
    self.wait(c, "streams.length===3 && document.querySelector('.lw-strip').hidden")
    self.until(c, 'Log', 'window.lines', ['During gap'])

  def test_static_after_gap_and_read_receipts(self):
    name, cid = self.senders[0]
    author = self.home.agents[name]
    mid = author.call('POST', f'/api/v1/conversations/{cid}/widgets', dict(
      mode='static', title='Journal', summary='Journal', html='<title>Journal</title><h1>First</h1>'))['message']['id']
    # Keep real streams and real reads, but let the test simulate a silent phone suspension.
    setup = """window.streams=[];window.reads=[];window.skew=0;
      const now=Date.now; Date.now=()=>now()+skew;
      const get=window.fetch; window.fetch=(url,...args)=>{reads.push(url);return get(url,...args)};
      window.EventSource=class extends EventSource {constructor(...a){super(...a);streams.push(this)}};
      window.emit=(type,body)=>streams[0].dispatchEvent(new MessageEvent(type,{data:JSON.stringify(body)}));"""
    path = f'/api/v1/messages/{mid}/widget'
    c = self.launch(f'/app/widget/{mid}', False, 'light', 'display', setup=setup)
    self.until(c, 'Journal', "document.querySelector('h1').textContent", 'First')
    self.wait(c, f"reads.filter(u=>u==={J(path)}).length>=2")
    self.wait(c, "document.activeElement.matches('iframe.lw-frame')")
    c.send('Input.dispatchKeyEvent', {'type': 'keyDown', 'key': 'Escape', 'code': 'Escape', 'windowsVirtualKeyCode': 27})
    c.send('Input.dispatchKeyEvent', {'type': 'keyUp', 'key': 'Escape', 'code': 'Escape', 'windowsVirtualKeyCode': 27})
    self.assertTrue(c.eval("document.activeElement.matches('iframe.lw-frame')"))
    self.assertFalse(c.eval("document.dispatchEvent(new KeyboardEvent('keydown',{key:'Tab',bubbles:true,cancelable:true}))"))
    c.eval("""reads.length=0;const cid=Number(document.querySelector('#wa-app').dataset.cid);
      for(let i=0;i<10;i++) emit('conversation',{conversation_id:cid,principal_id:i+1});
      emit('conversation',{conversation_id:cid+1});true""")
    self.assertEqual(c.eval("reads.length"), 0)
    c.eval("emit('conversation',{conversation_id:cid,project_id:1})")
    self.wait(c, "reads.some(u=>u.endsWith('/manifest.webmanifest'))")
    c.eval("""skew+=51000;emit('message_progress',{});document.dispatchEvent(new Event('visibilitychange'));true""")
    self.assertEqual(c.eval("streams.length"), 1)
    self.wait(c, f"reads.includes({J(path)})")
    c.eval("streams[0].close()")
    author.call('PATCH', path, dict(expected_rev=1, html='<title>Journal</title><h1>Second</h1>'))
    c.eval("skew+=51000;document.dispatchEvent(new Event('visibilitychange'));true")
    self.wait(c, 'streams.length===2 && streams[1].readyState===1')
    self.until(c, 'Journal', "document.querySelector('h1').textContent", 'Second')

  def test_widget_stream(self):
    for i, (phone, theme) in enumerate([(False, 'dark'), (True, 'light')]):
      with self.subTest(phone=phone):
        name, cid = self.senders[i]
        author = self.home.agents[name]
        mid = author.call('POST', f'/api/v1/conversations/{cid}/widgets', dict(
          mode='live', title='Field notes', summary='Observations', html=HTML, public={'count': 12}))['message']['id']
        c = self.launch(f'/app/widget/{mid}', phone, theme, 'display' if phone else 'navigator')
        self.wait(c, "!!document.querySelector('.lw-body iframe') && !!document.querySelector('.lw-card')._lw.port")
        self.full(c, '.lw-body iframe')
        self.assertEqual(c.eval("document.querySelector('.lw-body iframe').getAttribute('sandbox')"), 'allow-scripts')
        count = "document.querySelector('strong').textContent"
        self.until(c, 'Field notes', count, '12')
        self.frame(c, 'Field notes', "document.querySelector('button').click()")
        self.until(c, 'Field notes', count, '13')
        url = f'/api/v1/messages/{mid}/widget'
        author.call('PATCH', url, dict(expected_rev=1, public={'count': 24}))
        self.until(c, 'Field notes', count, '24')
        self.screens(c, 'widget', phone, theme)
        author.call('PATCH', url, dict(expected_rev=2, html=HTML.replace('Field notes', 'Second edition')))
        self.until(c, 'Second edition', count, '24')
        author.call('PATCH', url, dict(expected_rev=3, ended=True))
        self.wait(c, "!!document.querySelector('.lw-badge.ended')")


if __name__ == '__main__':
  unittest.main()
