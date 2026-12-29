"""Task #556: an Owner board and a separate anonymous browser, on a real local server."""
import json
import os
from pathlib import Path
import sys
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_task485_e2e as t485  # noqa: E402
from cdp import Chrome  # noqa: E402
from test_task382_widget_media import _make_png  # noqa: E402

J = json.dumps
SAMPLE = """<title>Sample panel</title>
<style>
body {padding:20px} button {padding:10px}
@keyframes pulse {to {opacity:.4}}
circle {animation:pulse 1s linear infinite alternate}
html[data-mode="expanded"] #canvas {position:fixed;inset:0;width:100%;height:var(--lw-full-h);pointer-events:none}
</style>
<div id="canvas"></div>
<button id="tab">Details</button>
<p id="value"></p><p hidden id="panel">First layout</p>
<svg width="30" height="30"><circle fill="teal" cx="15" cy="15" r="12"/></svg>
<input id="range" type="range" min="0" max="10" value="2"><output>2</output>
<button data-lw-act="submit" id="write">Submit</button>
<button id="zoom"><img width="60" height="60" alt="Swatch"></button>
<script>
const w = LyraWidget, find = s => document.querySelector(s);
find('#tab').onclick = () => find('#panel').hidden = false;
find('#range').oninput = e => find('output').textContent = e.target.value;
w.onState(s => find('#value').textContent = s.public.label);
w.onViewport(v => window.lastView = v);
w.onTheme(t => window.lastTheme = t);
w.media.list().then(async files => {
  const id = files[0].id;
  find('img').src = await w.media.get(id, {size:'thumb'});
  find('#zoom').onclick = () => w.media.open(id);
});
</script>"""


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class PublicShareE2E(t485._Links):
  def visitor(self, width, height, theme, path):
    c = Chrome().open_page(width, height, mobile=width < 640)
    self.addCleanup(c.close)
    c.send('Emulation.setEmulatedMedia', {'features': [{'name': 'prefers-color-scheme', 'value': theme}]})
    c.navigate(self.home.base + path)
    self.locked(c)
    return c

  def locked(self, c):
    c.wait_for("!!document.querySelector('#access-code') && !document.querySelector('iframe')", timeout=8)
    self.assertNotIn('Sample panel', c.eval("document.documentElement.outerHTML"))
    self.assertNotIn('Swatch', c.eval("document.documentElement.outerHTML"))
    self.assertFalse(c.eval("document.documentElement.scrollWidth > innerWidth"))

  def click(self, c, selector):
    c.wait_for(f'!!document.querySelector({J(selector)})?.offsetWidth', timeout=6)
    c.eval(f'document.querySelector({J(selector)}).scrollIntoView({{block:"nearest"}}),true')
    self.board_click(c, selector)

  def unlock(self, c, code, wrong=False):
    c.eval(f"document.querySelector('#access-code').value={J(code)},true")
    self.click(c, '.unlock')
    if wrong:
      c.wait_for("document.querySelector('#feedback')?.textContent.includes('Incorrect')", timeout=5)
      self.locked(c)
      return
    c.wait_for("!!document.querySelector('.stage iframe')", timeout=6)
    self.assertEqual(c.eval("""(() => {const f=document.querySelector('iframe');
      return [f.sandbox.value, f.referrerPolicy, f.clientHeight+document.querySelector('header').offsetHeight===innerHeight,
              document.documentElement.scrollWidth===innerWidth]})()"""), ['allow-scripts', 'no-referrer', True, True])
    self.until(c, 'Sample panel', "document.querySelector('img')?.naturalWidth>0", True)

  def check_viewer(self, c, width, height, theme):
    phone = width < 640

    def layout(w, h):
      c.wait_for(f"innerWidth==={w} && innerHeight==={h} && document.querySelector('iframe').clientWidth===innerWidth", timeout=5)
      available = c.eval("innerHeight-document.querySelector('header').offsetHeight")
      pointer = 'coarse' if w <= 640 else 'fine'
      view = dict(width=w, height=available, expanded=True, mode='expanded', pointer=pointer,
                  preview=False, capped=False, visible=True, availableHeight=available)
      self.until(c, 'Sample panel', """(() => {
        const root=document.documentElement, d=root.dataset, box=document.querySelector('#canvas');
        return [LyraWidget.viewport,window.lastView,d.mode,d.pointer,d.capped,d.preview,d.minimized,
                getComputedStyle(root).getPropertyValue('--lw-full-h'),box.offsetWidth,box.offsetHeight];
      })()""", [view, view, 'expanded', pointer, '0', '0', '0', f'{available}px', w, available])

    layout(width, height)
    for w, h in [(420 if phone else 600, 720), (width, height)]:
      c.send('Emulation.setDeviceMetricsOverride', dict(width=w, height=h, deviceScaleFactor=1, mobile=phone))
      layout(w, h)
    # Change OS appearance twice. The panel and slider must survive both switches.
    for new_theme in ['light' if theme == 'dark' else 'dark', theme]:
      c.send('Emulation.setEmulatedMedia', {'features': [{'name': 'prefers-color-scheme', 'value': new_theme}]})
      c.wait_for("matchMedia('(prefers-color-scheme: dark)').matches === " + J(new_theme == 'dark'), timeout=5)
      colors = c.eval("""['text','accent','bg'].map(k=>getComputedStyle(document.documentElement)
        .getPropertyValue('--'+k).trim())""")
      self.until(c, 'Sample panel', """(() => {
        const r=document.documentElement, t=window.lastTheme, keys=['text','accent','bg'];
        return [r.dataset.theme,r.style.colorScheme,t.scheme,keys.map(k=>t.tokens[k]),
                keys.map(k=>getComputedStyle(r).getPropertyValue('--lw-'+k).trim()),
                document.querySelector('#panel').hidden,document.querySelector('output').textContent];
      })()""", [new_theme, new_theme, new_theme, colors, colors, False, '8'])

  def check_dialog(self, c, phone):
    self.assertTrue(c.eval("""[...document.querySelectorAll('.wsu-dialog,.wsu-dialog .lw-dlg-body,.wsu-row,.wsu-code,.wsu-actions')]
      .every(e=>e.scrollWidth<=e.clientWidth+1 && e.getBoundingClientRect().right<=innerWidth+1)"""))
    if phone:
      sizes = c.eval("""[...document.querySelectorAll('.wsu-dialog button')]
        .map(b=>[b.offsetWidth,b.offsetHeight,parseFloat(getComputedStyle(b,'::before').height)])""")
      self.assertTrue(all(w >= 44 and h >= 44 and face == 34 for w, h, face in sizes), sizes)

  def run_case(self, width, height, theme):
    phone = width < 640
    picture = self.dario.call('POST', f'/api/v1/attachments?conversation_id={self.conv}', raw=_make_png(8),
                              headers={'Content-Type': 'image/png', 'X-Filename': 'Swatch.png'})['attachment']
    mid = self.widget(SAMPLE, 'Sample panel', mode='live', public={'label': 'Published sample'},
                      media_attachment_ids=[picture['id']])
    api = f'/api/v1/widgets/{mid}/shares'
    owner = self.page(width, height, theme)
    if phone:
      self.open_conv(owner)
      self.click(owner, self.card(mid) + ' .lw-showall')
      self.ready(owner, mid)
      time.sleep(.4)
    else:
      self.show(owner, mid)
    owner.eval(f'document.documentElement.dataset.theme={J(theme)}')
    def shot(c, stage):
      if os.environ.get('TASK556_SHOTS'):
        c.screenshot(str(Path(os.environ['TASK556_SHOTS']) / f'{width}-{theme}-{stage}.png'))

    def action(what, within=''):
      self.click(owner, within + f' [data-share="{what}"]')

    def wait(selector):
      owner.wait_for(f'!!document.querySelector({J(selector)})', timeout=8)

    self.assertFalse(owner.eval("performance.getEntriesByType('resource').some(e=>e.name.includes('widget-share'))"))
    self.click(owner, self.card(mid) + ' [aria-haspopup=menu]')
    self.click(owner, '[data-lw-act="share-web"]')
    wait('#wsu-code')
    self.check_dialog(owner, phone)
    self.assertTrue(owner.eval("""(() => {const b=document.querySelector('[data-share=generate]');
      const range=document.createRange();range.selectNodeContents(b);return range.getClientRects().length===1})()"""))
    self.assertEqual(owner.eval("[...document.querySelector('#wsu-expiry').options].map(o=>o.value)"),
                     ['24h', '7d', '30d', 'custom', 'never'])
    self.assertEqual(owner.eval("document.querySelector('#wsu-expiry').value"), '7d')
    action('generate')
    code = owner.eval("document.querySelector('#wsu-code').value")
    self.assertRegex(code, r'^[A-HJ-NP-Za-km-z2-9]{8}$')
    if theme == 'dark':
      code = 'Sample code 42'
      owner.eval(f"document.querySelector('#wsu-code').value={J(code)},true")
    shot(owner, 'create')
    action('confirm-create')
    wait('.wsu-receipt')
    self.assertEqual(owner.eval("document.querySelector('.wsu-receipt strong').textContent"), code)
    self.check_dialog(owner, phone)
    shot(owner, 'created')
    action('copy-both')
    owner.wait_for("document.querySelector('.wsu-status').textContent==='Copied.'", timeout=4)
    share, = self.owner.call('GET', api)['shares']
    self.assertAlmostEqual(share['expires_at'] - share['created_at'], 7 * 86400, delta=3)
    row = f'.wsu-row[data-id="{share["id"]}"]'
    v = self.visitor(width, height, theme, share['path'])
    shot(v, 'locked')
    self.unlock(v, 'wrong-code', wrong=True)
    self.unlock(v, code)
    shot(v, 'reader')
    self.assertEqual(v.eval('document.cookie'), '')
    self.assertEqual(v.eval("document.querySelector('h1').textContent"), 'Sample panel')
    self.assertEqual(self.frame(v, 'Sample panel', """(async()=>{
      const w=LyraWidget, media=await w.media.list();
      const writes=await Promise.all(['act','save','submit','open'].map(key=>w[key]('test').catch(e=>e.code)));
      parent.postMessage({type:'lw:act',name:'test'},'*');
      return [document.documentElement.dataset.theme,document.referrer, Object.keys(w.state),w.viewer,
        !!(w.storage||w.records||w.chat||w.edit||w.watch||w.audio||window.RTCPeerConnection),
        document.querySelector('#write').inert,writes,media.length,media[0].key,await w.media.get(99999),
        document.querySelector('img').src.startsWith('blob:'),document.getAnimations().length>0];
    })()"""), [theme, '', ['public'], None, False, True, ['read_only'] * 4, 1, 'm1', None, True, True])

    def content():
      return self.frame(v, 'Sample panel', """[document.querySelector('#value').textContent,
        document.querySelector('#panel').textContent]""")

    self.assertEqual(content(), ['Published sample', 'First layout'])
    self.assertTrue(self.frame(v, 'Sample panel', """(async () => {
      const m=LyraWidget.media, [a,b]=await Promise.all([m.get(1),m.get('m1')]);
      return a===b && a===m.url(1) && a.startsWith('blob:');
    })()"""))
    self.assertEqual(self.frame(v, 'Sample panel', """(() => {
      document.querySelector('#tab').click();
      const r=document.querySelector('#range'); r.value=8; r.dispatchEvent(new Event('input'));
      return [document.querySelector('#panel').hidden,document.querySelector('output').textContent];
    })()"""), [False, '8'])
    self.check_viewer(v, width, height, theme)
    x, y = self.frame(v, 'Sample panel', """(() => { const r=document.querySelector('#zoom').getBoundingClientRect();
      return [r.left+r.width/2,r.top+r.height/2] })()""")
    offset = v.eval("document.querySelector('iframe').getBoundingClientRect().top")
    for kind in ('mousePressed', 'mouseReleased'):
      v.send('Input.dispatchMouseEvent', {'type': kind, 'x': x, 'y': y + offset, 'button': 'left', 'clickCount': 1})
    self.until(v, 'Sample panel', "!!document.querySelector('dialog[open] img')?.naturalWidth", True)
    self.assertTrue(self.frame(v, 'Sample panel', """(() => {const img=document.querySelector('dialog img');
      img.click();document.querySelector('dialog').close();return img.classList.contains('zoomed')})()"""))
    urls = v.eval("performance.getEntriesByType('resource').map(e=>new URL(e.name).pathname)")
    self.assertIn(share['path'] + '/media/m1', urls)
    self.assertFalse([s for s in urls if s.startswith('/api/') or 'widget-share-ui' in s])
    self.dario.call('PATCH', f'/api/v1/messages/{mid}/widget', dict(expected_rev=1, public={'label': 'New sample'},
                    html=SAMPLE.replace('First layout', 'Second layout'), summary='Layout update'))
    v.navigate(self.home.base + share['path'])
    self.until(v, 'Sample panel', "!!document.querySelector('img')?.naturalWidth", True)
    self.assertEqual(content(), ['Published sample', 'First layout'])
    action('all')
    wait(row + ' .wsu-stale')
    self.assertEqual(owner.eval("document.querySelector('.wsu-dialog h2').textContent"), 'Public Shares')
    self.assertNotIn(code, owner.eval("document.querySelector('.wsu-dialog').textContent"))
    self.assertIn('2 views', owner.eval(f"document.querySelector({J(row)}).textContent"))
    self.check_dialog(owner, phone)
    shot(owner, 'manage')
    action('expiry', row)
    wait('#wsu-expiry')
    owner.eval("""(() => {const sel=document.querySelector('#wsu-expiry');
      sel.value='custom';sel.dispatchEvent(new Event('change'))})()""")
    self.assertFalse(owner.eval("document.querySelector('.wsu-editor input[type=datetime-local]').hidden"))
    owner.eval("""(() => {const sel=document.querySelector('#wsu-expiry');
      sel.value='never';sel.dispatchEvent(new Event('change'))})()""")
    action('confirm-expiry')
    wait(row + ' .wsu-stale')
    self.assertIsNone(self.owner.call('GET', api)['shares'][0]['expires_at'])
    action('refresh', row)
    action('confirm-refresh')
    wait(row + ' [data-share=rotate]')
    self.assertFalse(owner.eval(f"!!document.querySelector({J(row + ' .wsu-stale')})"))
    v.navigate(self.home.base + share['path'])
    self.until(v, 'Sample panel', "!!document.querySelector('img')?.naturalWidth", True)
    self.assertEqual(content(), ['New sample', 'Second layout'])
    action('rotate', row)
    wait('#wsu-code')
    owner.eval("document.querySelector('#wsu-code').value='New code 42',true")
    action('confirm-rotate')
    wait(row + ' .wsu-receipt')
    self.locked(v)
    self.unlock(v, code, wrong=True)
    self.unlock(v, 'New code 42')
    action('revoke', row)
    action('confirm-revoke')
    wait(row + '[data-status=revoked]')
    self.locked(v)
    self.unlock(v, 'New code 42', wrong=True)
    self.clean(v)
    self.clean(owner)

  def test_guest_has_no_share_action_and_static_owner_can_share(self):
    self.guests()
    mid = self.make(self.conv, 'Static sample')
    for is_owner, page in [(False, self.guest_page('alice')), (True, self.page())]:
      self.show(page, mid)
      self.click(page, self.card(mid) + ' [aria-haspopup=menu]')
      page.wait_for("!!document.querySelector('.lw-menu [role=menuitem]')", timeout=4)
      self.assertEqual(page.eval("!!document.querySelector('[data-lw-act=share-web]')"), is_owner)
      self.clean(page)

  def test_collapsed_menu_uses_board_identity_before_widget_load(self):
    self.guests()
    mid = self.make(self.conv, 'Collapsed sample')
    for is_owner, page in [(False, self.guest_page('alice')), (True, self.page())]:
      page.eval(f"localStorage.setItem('lyra.widgets.collapsed',JSON.stringify(['local:{mid}'])),true")
      page.navigate(page.eval('location.href'))
      page.wait_for('!!S.board', timeout=12)
      self.assertEqual(page.eval('S.role'), 'owner' if is_owner else 'guest')
      self.open_conv(page)
      card = self.card(mid) + '.is-collapsed'
      page.wait_for(f"!!document.querySelector({J(card)})", timeout=6)
      self.assertFalse(page.eval(f"!!document.querySelector({J(card + ' iframe')})"))
      # The menu can itself fetch edit permissions after constructing the items.
      self.assertFalse(page.eval(f"""performance.getEntriesByType('resource').some(e=>
        new URL(e.name).pathname==='/api/v1/messages/{mid}/widget')"""))
      self.click(page, card + ' [aria-haspopup=menu]')
      page.wait_for("!!document.querySelector('.lw-menu [role=menuitem]')", timeout=4)
      self.assertEqual(page.eval("!!document.querySelector('[data-lw-act=share-web]')"), is_owner)
      if is_owner:
        self.click(page, '[data-lw-act=share-web]')
        page.wait_for("!!document.querySelector('#wsu-code')", timeout=5)
      self.clean(page)

  def test_generated_code_and_expired_snapshot_recovery(self):
    picture = self.dario.call('POST', f'/api/v1/attachments?conversation_id={self.conv}', raw=_make_png(10),
                              headers={'Content-Type': 'image/png', 'X-Filename': 'Sample.png'})['attachment']
    mid = self.widget('<p>Initial</p>', 'Sample', mode='live', public={}, media_attachment_ids=[picture['id']])
    api = f'/api/v1/widgets/{mid}/shares'
    owner = self.page()
    self.show(owner, mid)
    self.click(owner, self.card(mid) + ' [aria-haspopup=menu]')
    self.click(owner, '[data-lw-act="share-web"]')
    owner.wait_for("document.querySelector('#wsu-code')?.value===''", timeout=6)
    self.click(owner, '[data-share=confirm-create]')
    owner.wait_for("!!document.querySelector('.wsu-receipt strong')", timeout=6)
    generated = owner.eval("document.querySelector('.wsu-receipt strong').textContent")
    self.assertRegex(generated, r'^[A-HJ-NP-Za-km-z2-9]{8}$')
    share, = self.owner.call('GET', api)['shares']
    row = f'.wsu-row[data-id="{share["id"]}"]'
    self.click(owner, row + ' [data-share=expiry]')
    # The dialog is stale by the time the Owner submits it. Exercise a real 409.
    self.dario.call('PATCH', f'/api/v1/messages/{mid}/widget', dict(expected_rev=1,
                    media_attachment_ids=[], html='<p>Replacement</p>', summary='Update'))
    app = self.home.app
    with app.db.tx() as db:
      db.execute('UPDATE widget_shares SET expires_at=? WHERE id=?', (app.now()-1, share['id']))
      app.sweep_orphan_attachments(db, app.now() + app.settings.orphan_attachment_ttl_sec + 120)
    self.click(owner, '[data-share=confirm-expiry]')
    owner.wait_for("document.querySelector('.wsu-status')?.textContent.includes('Renewal failed')", timeout=6)

    def incomplete():
      owner.wait_for(f"document.querySelector({J(row + ' .wsu-stale')})?.textContent.includes('Snapshot incomplete')", timeout=5)
      self.assertFalse(owner.eval(f"!!document.querySelector({J(row + ' [data-share=expiry]')})"))
      info, = self.owner.call('GET', api)['shares']
      self.assertEqual((info['status'], info['snapshot_incomplete'], info['bundle_sha256']),
                       ('expired', True, share['bundle_sha256']))

    incomplete()
    self.click(owner, '[data-share=all]')
    incomplete()
    self.click(owner, row + ' [data-share=refresh]')
    self.click(owner, '[data-share=confirm-refresh]')
    owner.wait_for(f"!!document.querySelector({J(row + ' [data-share=expiry]')})", timeout=6)
    refreshed, = self.owner.call('GET', api)['shares']
    self.assertEqual((refreshed['status'], refreshed['snapshot_incomplete']), ('expired', False))
    self.assertNotEqual(refreshed['bundle_sha256'], share['bundle_sha256'])
    self.click(owner, row + ' [data-share=expiry]')
    self.click(owner, '[data-share=confirm-expiry]')
    owner.wait_for(f"!!document.querySelector({J(row + '[data-status=active]')})", timeout=6)
    self.clean(owner)

  def test_phone_share_sheet_above_soft_keyboard(self):
    mid = self.make(self.conv, 'Sample panel')
    c = self.page(390, 844)
    self.open_conv(c)
    self.click(c, self.card(mid) + ' .lw-showall')
    self.ready(c, mid)
    self.click(c, self.card(mid) + ' [aria-haspopup=menu]')
    self.click(c, '[data-lw-act="share-web"]')
    c.wait_for("!!document.querySelector('#wsu-code')", timeout=6)
    c.eval("""window.codeField = document.querySelector('#wsu-code');
      window.shareSheet = codeField.closest('dialog');
      window.submitLink = shareSheet.querySelector('[data-share=confirm-create]');
      window.scrollBody = shareSheet.querySelector('.lw-dlg-body'); true""")
    self.assertEqual(c.eval("""[innerWidth,innerHeight,shareSheet.getBoundingClientRect().bottom,
      document.activeElement===codeField,codeField.getAttribute('autocorrect'),codeField.enterKeyHint,
      codeField.autocapitalize,codeField.spellcheck]"""), [390, 844, 844, False, 'off', 'go', 'none', False])
    self.assertGreaterEqual(c.eval("parseFloat(getComputedStyle(codeField).fontSize)"), 16)

    def tap(expr, edge=False):
      x, y = c.eval(f"""(() => {{const r={expr}.getBoundingClientRect();
        return [r.left+{'4' if edge else 'r.width/2'},r.top+r.height/2]}})()""")
      c.tap(x, y)

    tap('codeField')
    c.wait_for("document.activeElement===codeField", timeout=4)
    c.send('Input.insertText', {'text': 'Sample code'})
    # iOS keeps the 844px layout viewport. Only the visual viewport moves and shrinks.
    for height, top in [(440, 55), (380, 0)]:
      c.eval("""Object.defineProperties(visualViewport, {
        height:{configurable:true,value:%s}, offsetTop:{configurable:true,value:%s}});
        visualViewport.dispatchEvent(new Event('resize'));true""" % (height, top))
      c.wait_for(f"""document.documentElement.dataset.kb==='1' &&
        document.documentElement.style.getPropertyValue('--app-h')==='{height}px' &&
        document.documentElement.style.getPropertyValue('--app-top')==='{top}px' &&
        document.documentElement.style.getPropertyValue('--kb-h')==='{844-top-height}px'""", timeout=5)
      self.assertEqual(c.eval("""[innerHeight, document.activeElement===codeField,codeField.value,
        getComputedStyle(scrollBody).minHeight,getComputedStyle(scrollBody).overflowY]"""),
                       [844, True, 'Sample code', '0px', 'auto'])
      sheet, body, field = c.eval("""[shareSheet,scrollBody,codeField].map(e=>{
        const r=e.getBoundingClientRect();return [r.top,r.bottom]})""")
      self.assertGreaterEqual(sheet[0], top)
      self.assertEqual(sheet[1], top + height)
      self.assertGreaterEqual(field[0], max(top, body[0]))
      self.assertLessEqual(field[1], min(top + height, body[1]))

    # A tap on Generate must not blur the field and dismiss the keyboard mid-gesture.
    c.eval("""window.generateCode=shareSheet.querySelector('[data-share=generate]');
      window.lostFocus=false;codeField.addEventListener('blur',()=>window.lostFocus=true);
      codeField.dispatchEvent(new CompositionEvent('compositionstart'));true""")
    self.assertTrue(c.eval("generateCode.disabled"))
    c.eval("codeField.dispatchEvent(new CompositionEvent('compositionend'));true")
    tap('generateCode', edge=True)
    c.wait_for("codeField.value.length===8", timeout=4)
    self.assertFalse(c.eval("lostFocus"))
    self.assertEqual(c.eval("document.execCommand('undo'),codeField.value"), 'Sample code')
    c.eval("submitLink.scrollIntoView({block:'nearest'});true")
    c.wait_for("""[codeField,submitLink].every(el=>{
      const r=el.getBoundingClientRect(), b=scrollBody.getBoundingClientRect();
      return r.top>=b.top && r.bottom<=b.bottom+1 && r.bottom<=visualViewport.height;
    })""", timeout=5)
    c.eval("""codeField.blur();delete visualViewport.height;delete visualViewport.offsetTop;
      visualViewport.dispatchEvent(new Event('resize'));true""")
    c.wait_for("""!document.documentElement.dataset.kb && shareSheet.getBoundingClientRect().bottom===844 &&
      ['--kb-h','--app-h','--app-top'].every(k=>!document.documentElement.style.getPropertyValue(k))""", timeout=5)
    self.assertEqual(c.eval("codeField.value"), 'Sample code')
    tap('submitLink')
    c.wait_for("document.querySelector('.wsu-receipt strong')?.textContent==='Sample code'", timeout=6)
    self.clean(c)

  def test_expiry_and_rate_limit(self):
    picture = self.dario.call('POST', f'/api/v1/attachments?conversation_id={self.conv}', raw=_make_png(9),
                              headers={'Content-Type': 'image/png', 'X-Filename': 'Swatch.png'})['attachment']
    mid = self.widget(SAMPLE, 'Sample panel', mode='live', public={'label': 'Test'}, media_attachment_ids=[picture['id']])
    share = self.owner.call('POST', f'/api/v1/widgets/{mid}/shares', {'passcode': 'blue flower'})['share']
    v = self.visitor(390, 844, 'light', share['path'])
    self.unlock(v, 'blue flower')
    self.owner.call('PATCH', '/api/v1/widget-shares/' + str(share['id']), {'expires_in': 2})
    self.locked(v)
    self.assertEqual(self.owner.call('GET', f'/api/v1/widgets/{mid}/shares')['shares'][0]['view_count'], 1)
    for _ in range(5):
      self.unlock(v, 'blue flower', wrong=True)
    v.eval("document.querySelector('#access-code').value='blue flower',true")
    self.click(v, '.unlock')
    v.wait_for("document.querySelector('#feedback').textContent.includes('Too many attempts')", timeout=5)
    self.assertTrue(v.eval("document.querySelector('.unlock').disabled"))
    self.locked(v)
    self.clean(v)

  def test_desktop_light(self):
    self.run_case(1440, 900, 'light')

  def test_desktop_dark(self):
    self.run_case(1440, 900, 'dark')

  def test_phone_light(self):
    self.run_case(390, 844, 'light')

  def test_phone_dark(self):
    self.run_case(390, 844, 'dark')
