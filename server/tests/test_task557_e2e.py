"""Task #557. Real sign-in documents on the board, app and OAuth paths."""
import base64
import os
from pathlib import Path
import sys
import unittest
from urllib.parse import urlencode

TESTS = Path(__file__).resolve().parent
sys.path[:0] = [str(TESTS), str(TESTS.parent), str(TESTS / 'js')]

from cdp import Chrome
import test_mcp as fixture
from test_task258_e2e import _pixel


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 for Chrome')
class SigninE2E(unittest.TestCase):
  _boot = fixture.McpPhase1Tests._boot
  _http = fixture.McpPhase1Tests._http
  _json_req = fixture.McpPhase1Tests._json_req
  _login_owner = fixture.McpPhase1Tests._login_owner

  def page(self, phone, theme):
    c = Chrome().open_page(*((390, 844) if phone else (1280, 800)), mobile=phone)
    self.addCleanup(c.close)
    c.send('Emulation.setEmulatedMedia', {'features': [{'name': 'prefers-color-scheme', 'value': theme}]})
    if phone:
      c.send('Emulation.setSafeAreaInsetsOverride', {'insets': {'top': 59, 'bottom': 34}})
    return c

  def shot(self, c, name, clip=None):
    folder = os.environ.get('TASK557_SHOT_DIR')
    if folder:
      opts = {'format': 'png', 'captureBeyondViewport': False}
      if clip:
        opts['clip'] = dict(clip, scale=1)
      data = c.send('Page.captureScreenshot', opts)['data']
      (Path(folder) / (name + '.png')).write_bytes(base64.b64decode(data))

  def form(self, c, url, phone, standalone):
    c.navigate(url)
    c.wait_for("document.getElementById('login-reveal')?.offsetWidth > 0", timeout=10)
    c.eval("""window.field = id => document.getElementById('login-'+id);
      window.box = el => el.getBoundingClientRect();
      window.userField = field('user'); window.secret = field('pass'); window.primary = field('submit');
      window.errorBox = field('error'); window.reveal = field('reveal'); true""")
    self.assertEqual(c.eval("""[box(userField).height, box(secret).height, box(reveal).height, box(primary).height,
      box(document.querySelector('.login-card .check')).height, box(document.querySelector('.check input')).width,
      box(document.querySelector('.login-brand svg')).height]"""), [44, 44, 44, 44, 44, 20, 40 if phone else 52])
    self.assertTrue(c.eval("""[userField, secret].every(e => e.autocapitalize === 'none' &&
      e.getAttribute('autocorrect') === 'off' && !e.spellcheck)"""))
    self.assertEqual(c.eval("[userField.enterKeyHint, secret.enterKeyHint]"), ['next', 'go'])
    self.assertEqual(c.eval("document.querySelector('.check input').checked"), standalone)
    self.assertNotEqual(c.eval("getComputedStyle(document.querySelector('.login-card')).boxShadow"), 'none')
    self.assertTrue(c.eval("document.documentElement.scrollWidth <= innerWidth"))
    if phone:
      self.assertEqual(c.eval("getComputedStyle(secret).fontSize"), '16px')
      if standalone:
        self.assertFalse(c.eval("document.activeElement.matches('input')"))
    if standalone:
      self.assertTrue(c.eval("box(primary).bottom < innerHeight"))
      self.assertTrue(c.eval("document.querySelector('.login-card').scrollWidth <= document.querySelector('.login-card').clientWidth"))

  def toggle(self, c, phone):
    c.eval("secret.value='sample-only'; secret.focus(); secret.setSelectionRange(2,5); true")
    if phone:
      c.tap(*c.eval("[box(reveal).x+25, box(reveal).y+20]"))
    else:
      c.click_in_place('#login-reveal')
    c.wait_for("secret.type === 'text'", timeout=4)
    self.assertEqual(c.eval("[document.activeElement.id, secret.selectionStart, secret.selectionEnd, reveal.textContent]"),
                     ['login-pass', 2, 5, 'Hide'])
    c.eval("""Object.defineProperty(document,'hidden',{configurable:true,value:true});
      document.dispatchEvent(new Event('visibilitychange')); delete document.hidden; true""")
    self.assertEqual(c.eval("[secret.type, reveal.textContent]"), ['password', 'Show'])
    c.eval("reveal.click(); window.dispatchEvent(new Event('pagehide')); true")
    self.assertEqual(c.eval("secret.type"), 'password')

  def failures(self, c, standalone):
    # Keep a pending POST under test control, including timeout delivery.
    c.eval("""userField.value='demo'; secret.value='sample-only';
      window.originalFetch=window.fetch;
      const timedSignal=AbortSignal.timeout;
      AbortSignal.timeout=ms => {window.timeoutMs=ms; return window.timed=timedSignal.call(AbortSignal,ms)};
      window.fetch=(path,opts) => {
        if(!String(path).endsWith('/login')) return originalFetch(path,opts);
        window.postSignal=opts.signal;
        window.maskedAtPost=secret.type;
        return new Promise((resolve,reject) => {
          window.finish=(status,body) => resolve(new Response(JSON.stringify(body),{status}));
          window.fail=reject;
        });
      }; true""")
    for finish, text in [
        ("finish(429,{retry_after:23})", '23 seconds'), ("fail(new TypeError('offline'))", 'connect'),
        ("fail(new DOMException('elapsed','TimeoutError'))", 'timed out'),
        ("fail(new DOMException('abort','AbortError'))", 'interrupted'),
        ("finish(401,{error:'bad_credentials'})", 'incorrect')]:
      self.assertEqual(c.eval("""reveal.click(); primary.form.requestSubmit();
        [maskedAtPost, primary.disabled, primary.textContent]"""), ['password', True, 'Signing in…'])
      if standalone:
        self.assertEqual(c.eval('[timeoutMs, postSignal === timed]'), [15000, True])
      c.eval(finish + ';true')
      c.wait_for('!primary.disabled && !errorBox.hidden', timeout=4)
      self.assertIn(text, c.eval("errorBox.textContent"))
      self.assertEqual(c.eval("[primary.textContent,userField.value,secret.value]"),
                       ['Sign in', 'demo', '' if text == 'incorrect' else 'sample-only'])
      self.assertTrue(c.eval('box(errorBox).bottom <= box(primary).top'))
    if standalone:
      self.assertIn('Check that Owner or Guest is right.', c.eval('errorBox.textContent'))
    c.eval('window.fetch=originalFetch;true')

  def test_board_and_widget(self):
    *_, base = self._boot(public_url='')
    for phone in (False, True):
      for theme in ('light', 'dark'):
        with self.subTest(phone=phone, theme=theme):
          c = self.page(phone, theme)
          self.form(c, base + '/', phone, False)
          if not phone:
            # Crop to the real card, omitting the self-host prompt and its repository links.
            self.shot(c, 'board-' + theme, c.eval("""(() => {const r=box(primary.form);
              return {x:r.x-14,y:r.y-14,width:r.width+28,height:r.height+28}})()"""))
          self.toggle(c, phone)
          self.failures(c, False)
          widget = base + '/app/widget/42'
          self.form(c, widget, phone, True)
          if phone:
            self.assertEqual(_pixel(c, 195, 58), _pixel(c, 195, 59))
          self.shot(c, ('phone-' if phone else 'desktop-') + theme)
          self.toggle(c, phone)
          c.eval("""userField.value='demo'; userField.focus();
            window.guestButton=document.querySelector('[data-login-role=guest]');true""")
          if phone:
            c.tap(*c.eval("[box(guestButton).x+24,box(guestButton).y+20]"))
          else:
            c.click_in_place('[data-login-role=guest]')
          c.wait_for("!field('links').hidden", timeout=4)
          self.assertTrue(c.eval("document.activeElement === userField"))
          self.assertEqual(c.eval("[userField.value,field('links').hidden]"), ['demo', False])
          self.assertEqual(c.eval("""[...field('links').children].map(a=>[a.pathname+a.hash,a.target,a.rel])"""),
                           [['/guest#invite', '_blank', 'noopener'], ['/guest#reset', '_blank', 'noopener']])
          if phone:
            c.eval("userField.value='';userField.blur();true")
            self.shot(c, 'guest-' + theme)
          self.form(c, widget, phone, True)
          self.assertTrue(c.eval("document.querySelector('[aria-checked=true]').textContent === 'Guest' && !field('links').hidden"))
          if phone:
            c.eval("""secret.focus(); Object.defineProperty(visualViewport,'height',{configurable:true,value:460});
              visualViewport.dispatchEvent(new Event('resize'));true""")
            c.wait_for("document.body.classList.contains('is-typing')", timeout=4)
            self.assertEqual(c.eval("""[box(document.querySelector('.login-brand svg')).height,
              field('sub').offsetHeight,document.querySelector('footer').offsetHeight]"""), [30, 0, 0])
          self.failures(c, True)
          if phone:
            metrics = c.eval("""[box(errorBox).top,box(primary).bottom,visualViewport.height,
              document.querySelector('.login').scrollHeight,document.querySelector('.login').clientHeight]""")
            self.assertTrue(59 <= metrics[0] < metrics[1] <= metrics[2], metrics)
            self.assertLessEqual(metrics[3], metrics[4], metrics)
            self.assertEqual(_pixel(c, 195, 58), _pixel(c, 195, 59))
            self.shot(c, 'keyboard-' + theme, dict(x=0, y=0, width=390, height=460))
          self.form(c, base + '/app/calendar', phone, True)
          self.assertFalse(c.eval("!!document.querySelector('.login-as, #login-links')"))
          self.assertEqual(c.eval('document.title'), 'Lyra Calendar')
          if phone:
            self.shot(c, 'calendar-' + theme)
          c.eval("""window.fetch=async url=>{
              window.submitted=url;return new Response('{"error":"bad_credentials"}',{status:401})};
            userField.value='demo'; secret.value='example'; primary.form.requestSubmit(); true""")
          c.wait_for("!errorBox.hidden", timeout=4)
          self.assertEqual(c.eval("[submitted,errorBox.textContent]"),
                           ['/api/v1/auth/login', 'Username or password is incorrect.'])

  def owner_cookie(self, c, base, settings):
    jar, _ = self._login_owner(base, settings)
    for cookie in jar:
      c.send('Network.setCookie', dict(name=cookie.name, value=cookie.value, url=base))

  def test_return_and_switch_account(self):
    _, settings, _, _, base = self._boot(public_url='')
    for theme in ('light', 'dark'):
      c = self.page(False, theme)
      self.form(c, base + '/app/widget/99999', False, True)
      self.owner_cookie(c, base, settings)
      c.eval("""const original=window.fetch;
        window.fetch=(path,...args) => {
          if(path==='/api/v1/auth/me?passive=1') sessionStorage.checks=Number(sessionStorage.checks||0)+1;
          return original(path,...args)
        };document.dispatchEvent(new Event('visibilitychange'));true""")
      c.wait_for("!!document.getElementById('wa-switch')", timeout=8)
      self.assertEqual(c.eval('sessionStorage.checks'), '1')
      self.shot(c, 'unavailable-' + theme)
      epoch = c.eval("LyraBrand.authEpoch()")
      c.eval("document.getElementById('wa-switch').click();true")
      c.wait_for("!!document.getElementById('wa-login')", timeout=8)
      self.assertNotEqual(c.eval("LyraBrand.authEpoch()"), epoch)
      self.assertEqual(c.eval('location.pathname'), '/app/widget/99999')

  def test_oauth_documents(self):
    _, settings, _, _, base = self._boot()
    redirect = 'https://notes.example/callback'
    status, _, client = self._json_req(base, 'POST', '/oauth/register',
        {'client_name': 'Field Notes', 'redirect_uris': [redirect]})
    self.assertEqual(status, 201)
    url = base + '/oauth/authorize?' + urlencode(dict(response_type='code', client_id=client['client_id'],
      redirect_uri=redirect, code_challenge=fixture._pkce_pair()[1], code_challenge_method='S256',
      resource=fixture.RESOURCE_URI, scope='mcp', state='signin'))
    for theme in ('light', 'dark'):
      c = self.page(False, theme)
      c.navigate(url)
      self.assertEqual(c.eval("document.querySelector('input[name=password]').type"), 'password')
      self.assertEqual(c.eval("document.scripts.length"), 0)
      self.shot(c, 'owner-' + theme)
      self.owner_cookie(c, base, settings)
      c.navigate(url)
      self.assertEqual(c.eval("document.querySelector('.client strong').textContent"), '“Field Notes”')
      self.assertEqual(c.eval("document.querySelector('.origin bdi').textContent"), 'https://notes.example')
      self.assertEqual(c.eval("getComputedStyle(document.body).backgroundColor"),
                       'rgb(18, 19, 22)' if theme == 'dark' else 'rgb(238, 239, 241)')
      self.assertEqual(c.eval("document.scripts.length"), 0)
      self.assertTrue(c.eval("document.querySelector('.row').getBoundingClientRect().bottom <= innerHeight"))
      self.shot(c, 'consent-' + theme)
