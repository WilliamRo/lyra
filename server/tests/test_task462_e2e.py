"""Task #462 in a real browser: the one-time link, the sign-in page, and Lila's welcome card inside its sandbox.

  LYRA_BROWSER_TESTS=1 python -m unittest test_task462_e2e
"""

import http.server
import json
import os
import re
import sys
import threading
import time
import unittest

import test_task462_quickstart as qs

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), 'js'))
sys.path.insert(0, str(qs.REPO / 'connectors/lyra-link/scripts'))
from cdp import Chrome                                                       # noqa: E402

CARD = "(document.querySelector('.lw-card iframe')||document.querySelector('.lw-card .lw-body'))"
BOARD = "location.pathname==='/'&&!!document.getElementById('main')&&!document.getElementById('main').hidden"


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1')
class Browser(qs.Computer):
  def setUp(self):
    super().setUp()
    self.begin()

  def page(self, width=1440, height=900, theme='light'):
    self.c = c = Chrome().open_page(width, height, mobile=width < 640)
    self.addCleanup(c.close)
    self.width = width
    c.send('Emulation.setEmulatedMedia', {'features': [{'name': 'prefers-color-scheme', 'value': theme}, {'name': 'prefers-reduced-motion', 'value': 'reduce'}]})
    return c

  def fresh_link(self, host='127.0.0.1'):
    return re.sub(r'//[^:/]+:', '//%s:' % host, re.search(r'^http://\S+$', self.ok('open', '--no-browser'), re.M).group(0))

  def sign_in(self, **kw):
    c = self.page(**kw)
    c.navigate(self.fresh_link())
    c.wait_for(BOARD, timeout=20)
    if self.width < 640:                                                     # Task #475: native phone card until opened full screen
      c.wait_for("!!document.querySelector('.lw-card.is-phone-card .lw-showall')", timeout=20)
      self.assertEqual(c.eval('document.documentElement.scrollWidth-innerWidth'), 0)
      c.eval("document.querySelector('.lw-showall').click();1")
      c.wait_for("!!document.querySelector('.lw-card[data-state=ready]')", timeout=20)
      self.until("!!document.querySelector('.tools')")
      self.until("document.documentElement.dataset.m==='expanded'")
    else:
      c.wait_for("!!document.querySelector('.lw-card[data-state=ready]')", timeout=20)
      self.until("!!document.querySelector('.tools')")
      self.assertEqual(c.eval('document.documentElement.scrollWidth-innerWidth'), 0)
    self.press('#ah')                                                        # gives the card the keyboard
    self.until('document.hasFocus()')
    return c

  # --- inside the card's own frame ---

  def frame(self, expr):
    send = self.c._browser.send
    for t in send('Target.getTargets')['targetInfos']:
      if t['type'] != 'iframe' or t.get('browserContextId') != self.c.browser_context_id:
        continue
      sid = send('Target.attachToTarget', {'targetId': t['targetId'], 'flatten': True})['sessionId']
      try:
        if not send('Runtime.evaluate', {'expression': "!!document.getElementById('lyre')", 'returnByValue': True}, session_id=sid)['result'].get('value'):
          continue
        r = send('Runtime.evaluate', {'expression': expr, 'returnByValue': True, 'awaitPromise': True}, session_id=sid)
        self.assertNotIn('exceptionDetails', r, expr)
        return r['result'].get('value')
      finally:
        send('Target.detachFromTarget', {'sessionId': sid})
    return None

  def until(self, expr, seconds=15):
    return self.eventually(lambda: self.frame(expr), seconds)

  def where(self, sel):
    inner = self.frame("(()=>{const r=document.querySelector(%s).getBoundingClientRect();return [r.left+r.width/2,r.top+r.height/2]})()" % json.dumps(sel))
    outer = self.c.eval('(()=>{const r=%s.getBoundingClientRect();return [r.left,r.top]})()' % CARD)
    return outer[0] + inner[0], outer[1] + inner[1]

  def press(self, sel):
    self.frame("document.querySelector(%s).scrollIntoView({block:'nearest'});1" % json.dumps(sel))
    if not 80 < self.where(sel)[1] < self.c.eval('innerHeight') - 160:
      self.c.eval("%s.scrollIntoView({block:'center'});1" % CARD)
    spots = [None]                                                           # a card that grew, or a chat that scrolls to its end, is still moving

    def still():
      spots.append(self.where(sel))
      return len(spots) > 4 and len(set(spots[-4:])) == 1
    self.eventually(still)
    x, y = spots[-1]
    if self.width < 640:
      return self.c.tap(x, y)
    for kind, more in (('mouseMoved', {}), ('mousePressed', {'button': 'left', 'clickCount': 1}), ('mouseReleased', {'button': 'left', 'clickCount': 1})):
      self.c.send('Input.dispatchMouseEvent', {'type': kind, 'x': x, 'y': y, **more})

  def key(self, k, vk):
    for kind in ('keyDown', 'keyUp'):
      self.c.send('Input.dispatchKeyEvent', {'type': kind, 'key': k, 'code': k, 'windowsVirtualKeyCode': vk, **({'text': '\r'} if k == 'Enter' and kind == 'keyDown' else {})})

  @property
  def focus(self):
    return self.frame("document.activeElement.dataset.k||document.activeElement.tagName")

  @property
  def lila_api(self):
    from lyralib.client import Client
    return Client(self.url, self.secret())

  def tell(self, **public):
    c, mid = self.lila_api, self.note['welcome']
    now = c.widget_state(mid)
    now = now.get('widget') or now
    c.widget_state(mid, {'expected_rev': now['rev'], 'public': dict(now['public'], **public)})

  def lila(self):
    """Answer the card's "start a project" as a real agent would: with the command that came along."""
    c = self.lila_api
    c.checkin({'instance_id': 'scripted', 'modes': ['queue'], 'status': {'busy': False}})
    end = time.monotonic() + 20
    while time.monotonic() < end:
      got = c.claim(wait=1)
      body = (got.get('message') or {}).get('body') or ''
      if got.get('message'):
        c.ack(got['lease_id'], 'delivered')
      if 'start_project' in body:
        asked = json.loads(re.search(r'\{.*\}', body, re.S).group(0))
        script, _, args = asked['command'].partition('quickstart.py ')
        self.assertEqual((script.split()[0], os.path.expanduser(script.split()[1]) + 'quickstart.py', args), ('python3', str(qs.SCRIPT), 'project --name NAME --task TITLE --task TITLE'))
        self.ok('project', '--name', 'Field guide', '--about', asked['about'], '--task', 'List the birds', '--task', 'Take photos', '--task', 'Write it', '--say', 'This is where we will work.')
        return asked['about']
    self.fail('the card sent nothing')


class LinkInTheBrowserTests(Browser):
  def test_the_link_opens_the_welcome_chat_and_leaves_no_trace(self):
    c = self.page()
    link = self.fresh_link()
    c.navigate(link)
    c.wait_for(BOARD, timeout=20)
    c.wait_for("!!document.querySelector('.lw-card[data-state=ready]')", timeout=20)
    self.assertIn('Hi, I\u2019m Lila', c.eval('document.body.innerText'))
    self.assertFalse(c.eval("JSON.stringify([location.href,document.referrer,{...localStorage},{...sessionStorage}]).includes('lyra_in_')"))
    self.assertTrue(c.eval("document.cookie===''"))                          # the session cookie is out of any script's reach
    c.navigate(link)                                                         # opened again from the history: signed in anyway, so just the board
    c.wait_for(BOARD, timeout=20)
    other = self.page()                                                      # somewhere else the same link is worth nothing
    other.navigate(link)
    other.wait_for("!document.getElementById('how').hidden", timeout=20)
    self.assertIn('already used or has expired', other.eval('document.body.innerText'))
    self.assertEqual(other.eval('location.href'), self.url + '/start')
    other.navigate(self.url)                                                 # and the login card says how to get back in
    other.wait_for("document.body.innerText.includes('Quick Start')", timeout=20)

  def test_another_site_cannot_use_the_link(self):
    token = self.fresh_link().partition('#')[2]
    page = b'<!doctype html><title>other</title>'

    class Other(http.server.BaseHTTPRequestHandler):
      def do_GET(self):                                                      # noqa: N802
        self.send_response(200)
        self.send_header('Content-Type', 'text/html')
        self.end_headers()
        self.wfile.write(page)

      def log_message(self, *a):
        pass
    srv = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Other)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    self.addCleanup(srv.server_close)
    self.addCleanup(srv.shutdown)
    c = self.page()
    c.navigate('http://localhost:%d/' % srv.server_port)
    send = ("fetch('%s/api/v1/auth/link',{method:'POST',mode:'no-cors',credentials:'include',headers:{'Content-Type':'text/plain'},body:%s}).then(()=>1,()=>0)"
            % (self.url, json.dumps(json.dumps({'token': token}))))
    for _ in range(3):
      c.eval(send)
    c.navigate(self.url + '/start#' + token)                                 # still unused, and still the user's
    c.wait_for(BOARD, timeout=20)

  def test_lyra_localhost_keeps_the_cookie_from_other_local_servers(self):
    if not json.loads((self.data / 'board.lock').read_text()).get('localhost'):
      self.skipTest('no ::1 here')
    seen = []

    class Dev(http.server.BaseHTTPRequestHandler):
      def do_GET(self):                                                      # noqa: N802
        seen.append((self.headers.get('Host', '').rpartition(':')[0], 'lyra' in (self.headers.get('Cookie') or '')))
        self.send_response(200)
        self.send_header('Content-Length', '0')
        self.end_headers()

      def log_message(self, *a):
        pass
    srv = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Dev)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    self.addCleanup(srv.server_close)
    self.addCleanup(srv.shutdown)
    got = {}
    for host in ('lyra.localhost', '127.0.0.1'):
      c = self.page()
      c.navigate(self.fresh_link(host))
      c.wait_for(BOARD, timeout=20)
      self.assertEqual(c.eval('[location.hostname,isSecureContext]'), [host, True])
      del seen[:]
      c.navigate('http://127.0.0.1:%d/' % srv.server_port)
      got[host] = seen[0]
    self.assertEqual(got, {'lyra.localhost': ('127.0.0.1', False), '127.0.0.1': ('127.0.0.1', True)})       # the second is why the name is worth it


class WelcomeCardTests(Browser):
  def fits(self):
    self.assertEqual(self.c.eval('document.documentElement.scrollWidth-innerWidth'), 0)
    self.assertLessEqual(self.frame('document.documentElement.scrollWidth-innerWidth'), 0)
    if self.width < 640:                                                     # 44 px to touch, whatever the visible height
      self.assertEqual(self.frame("""[...document.querySelectorAll('button:not(.star),input')].filter((e)=>e.offsetParent).filter((e)=>{e.scrollIntoView({block:'center'});
        const r=e.getBoundingClientRect(),x=r.left+r.width/2,y=r.top+r.height/2;return ![-21.5,21.5].every((d)=>{const h=document.elementFromPoint(x,y+d);return h&&(e===h||e.closest('label')===h)})})
        .map((e)=>e.textContent||e.placeholder||e.id)"""), [])

  def clean(self):
    # Before it jumps to a message, `LyraWidget.open` asks the board whether that message is a widget. "No" is a 404.
    self.assertEqual([p for p in self.c.console_problems() if not re.search(r'404 .*/api/v1/messages/\d+/widget\]$', p)], [])

  def contrast(self):
    """Every piece of text against what is behind it; for the sky's gradient, against its lightest part."""
    return self.frame("""(()=>{const rgb=(c)=>{const x=document.createElement('canvas').getContext('2d',{willReadFrequently:true});x.fillStyle=c;x.fillRect(0,0,1,1);return [...x.getImageData(0,0,1,1).data]};
      const lum=(c)=>{const f=c.slice(0,3).map((v)=>{v/=255;return v<=.03928?v/12.92:((v+.055)/1.055)**2.4});return .2126*f[0]+.7152*f[1]+.0722*f[2]};
      const back=(e)=>{for(;e;e=e.parentElement){if(e.id==='sky')return [42,35,34];const c=rgb(getComputedStyle(e).backgroundColor);if(c[3]>250)return c}return matchMedia('(prefers-color-scheme: dark)').matches?[32,33,36]:[255,255,255]};
      const low=[];for(const e of document.querySelectorAll('h1,h2,h3,p,span,b,button,label,output,code')){if(!e.offsetParent||e.closest('.sr,#lyre')||!e.textContent.trim())continue;
        const a=lum(rgb(getComputedStyle(e).color)),b=lum(back(e)),r=(Math.max(a,b)+.05)/(Math.min(a,b)+.05);if(r<4.5)low.push([e.textContent.trim().slice(0,30),+r.toFixed(2)])}return low})()""")

  def project(self, by_keyboard):
    self.press('#pbox input')
    self.eventually(lambda: self.focus == 'about')
    self.c.send('Input.insertText', {'text': 'A field guide to the birds in our park'})
    if by_keyboard:
      self.key('Enter', 13)
    else:
      self.press('[data-k=go]')
    self.until("document.querySelector('[data-k=go]').textContent==='Setting up'")
    self.assertIn(self.focus, ('about', 'go'))                               # still where the user left it, not on the page's body
    self.assertEqual(self.frame("[...document.querySelectorAll('#pbox input,#pbox button')].map((e)=>[e.getAttribute('aria-disabled'),e.disabled])"), [['true', False]] * 2)
    self.assertEqual(self.frame("[document.getElementById('pnote').getAttribute('role'),document.getElementById('pnote').textContent]"), ['status', 'Lila is setting up your project.'])
    self.frame("window.keptNote=document.getElementById('pnote');1")
    self.press('[data-k=go]')                                                # a second press sends nothing
    self.assertEqual(self.lila(), 'A field guide to the birds in our park')
    self.until("!!document.querySelector('#pbox [data-k=open]')")
    self.assertEqual(self.frame("[window.keptNote===document.getElementById('pnote'),window.keptNote.textContent]"), [True, 'Field guide is ready, with 3 first tasks.'])
    self.assertEqual(self.focus, 'open')
    self.assertEqual(self.db("SELECT COUNT(*) FROM projects WHERE name='Field guide'")[0][0], 1)
    self.press('[data-k=open]')
    self.c.wait_for("document.body.innerText.includes('This is where we will work.')", timeout=20)

  def agent(self):
    self.frame("document.querySelector('[data-k=codex]').focus();1")
    self.key('Enter', 13)
    self.until("!!document.querySelector('[data-k=copy]')")
    self.assertEqual(self.focus, 'codex')
    self.assertRegex(self.frame("document.querySelector('output').textContent"), r'^Connect yourself to my Lyra board\. Run: python3 \S*quickstart\.py add --tool codex\. Then follow')
    self.assertEqual(self.frame("document.getElementById('anote').textContent"), 'Paste this into Codex on this computer.')
    self.press('[data-k=copy]')
    self.until("document.querySelector('[data-k=copy]').textContent==='Copied'")
    self.assertEqual((self.focus, self.frame("document.getElementById('anote').textContent")), ('copy', 'Now paste it into Codex on this computer.'))
    self.ok('add', '--tool', 'codex')
    self.until("document.getElementById('abox').textContent.includes('@codex has a place')")
    self.assertEqual(self.focus, 'copy')                                     # the update that lists the agent leaves the keyboard alone

  def game(self):
    self.frame("""(()=>{window.lit=[];document.querySelectorAll('.star').forEach((e,i)=>new MutationObserver(()=>{const on=e.classList.contains('lit');if(on&&!e.was)lit.push(i);e.was=on})
      .observe(e,{attributes:true,attributeFilter:['class']}));document.getElementById('go').focus();return 1})()""")
    self.key('Enter', 13)
    self.eventually(lambda: self.frame("document.getElementById('go').textContent+document.getElementById('go').getAttribute('aria-disabled')") in ('Listentrue', 'Your turntrue'))
    self.until("document.getElementById('go').textContent==='Your turn'")
    self.assertTrue(self.frame("document.activeElement.classList.contains('star')"))
    for i in self.frame('lit.splice(0)'):
      self.frame("document.querySelectorAll('.star')[%d].focus();1" % i)
      self.key('Enter', 13)
      time.sleep(.3)
    self.assertRegex(self.frame("document.getElementById('cue').textContent"), 'Yes|Lovely|That|Well|Watch')

  def test_desktop_light_by_keyboard(self):
    self.sign_in(theme='light')
    self.fits()
    self.assertEqual(self.contrast(), [])
    self.game()
    self.agent()
    self.project(by_keyboard=True)
    self.clean()

  def test_phone_dark_by_touch(self):
    self.sign_in(width=390, height=844, theme='dark')
    self.fits()
    self.assertEqual(self.contrast(), [])
    self.agent()
    self.fits()
    self.project(by_keyboard=False)
    self.clean()

  def test_an_answer_that_takes_long_or_looks_different(self):
    self.sign_in()
    self.frame("(()=>{const t=window.setTimeout;window.setTimeout=(f,ms,...a)=>t(f,ms===25000?300:ms,...a);return 1})()")
    self.press('#pbox input')
    self.c.send('Input.insertText', {'text': 'Birds'})
    self.key('Enter', 13)
    self.until("document.getElementById('pnote').textContent.includes('a few minutes')")                      # setting up takes a real agent longer than this
    self.assertEqual(self.frame("[input.readOnly,go.textContent,go.getAttribute('aria-disabled')]"), [False, 'Start', 'false'])          # refused or withdrawn: people can go on
    long = 'Birds' * 30
    for project, want in (({'title': 'Birds'}, 'Your project is ready.'), ('Birds', 'Your project is ready.'), ({'name': 'Birds', 'tasks': 1}, 'Birds is ready, with 1 first task.'),
                          ({'name': long, 'tasks': [1, 2], 'message_id': 1}, long + ' is ready.')):
      self.tell(project=project)
      self.until("document.getElementById('pnote').textContent===%s" % json.dumps(want))
      self.assertNotEqual(self.focus, 'BODY')
      self.fits()

  def test_without_commands_it_offers_no_project(self):
    self.sign_in()
    shown = "[...document.querySelectorAll('.w>*')].filter((e)=>e.offsetParent).map((e)=>[e.id,getComputedStyle(e).borderTopWidth])"
    self.assertEqual(self.frame(shown), [['sky', '0px'], ['project', '0px'], ['agent', '1px']])
    self.tell(projects=False)                                                # the user's answer arrives while the card is open
    self.until("document.getElementById('project').hidden")
    self.assertEqual(self.frame(shown), [['sky', '0px'], ['agent', '0px']])
    self.fits()
    self.frame("document.execCommand=()=>false;document.querySelector('[data-k=other]').click();1")
    self.press('[data-k=copy]')
    self.until("document.getElementById('anote').textContent.includes('Copy it yourself, then paste it into the other tool.')")
    self.assertTrue(self.frame("getSelection().toString().startsWith('Connect yourself to my Lyra board. Run: python3 ')"))
    self.tell(projects=True)
    self.until("!document.getElementById('project').hidden")

  def test_the_other_two_looks(self):
    for kw in ({'theme': 'dark'}, {'width': 390, 'height': 844, 'theme': 'light'}, {'width': 320, 'height': 640, 'theme': 'dark'}):
      with self.subTest(**kw):
        self.sign_in(**kw)
        self.fits()
        self.assertEqual(self.contrast(), [])
        self.press('[data-k=person]')
        self.until("document.getElementById('anote').textContent.includes('only on this computer')")
        self.fits()


if __name__ == '__main__':
  unittest.main()
