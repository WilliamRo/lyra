"""Task #542. Browser-only, private launch pages and every subresource."""
from html import escape
from io import BytesIO
import json
from pathlib import Path
import struct
import sys
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request

TESTS = Path(__file__).resolve().parent
sys.path[:0] = [str(TESTS), str(TESTS.parent)]

from lyra_server import guest_redact, webapp
from lyra_server.atrium import _pillow_webp as webapp_import_pillow
from lyra_server.web import GUEST_INDEX_CSP, OWNER_INDEX_CSP
from test_guest_redaction import IP
from test_server import Client
from test_task456_quick_list import _QuickListBase

RESOURCES = ['/manifest.webmanifest', '/icon-180.png', '/icon-192.png', '/icon-512.png']


class WebApps(_QuickListBase):
  def get(self, client, path, status=200, *, owner=False, head=False):
    req = Request(client.base + path, method='HEAD' if head else 'GET')
    try:
      r = client.opener.open(req, timeout=10)
    except HTTPError as exc:
      r = exc
    with r:
      self.assertEqual(r.status, status, path)
      h = r.headers
      self.assertEqual(h['Vary'], 'Cookie')
      self.assertEqual(h['Cache-Control'], 'no-store' if status == 401 else 'private, no-store')
      self.assertEqual(h['Content-Security-Policy'], OWNER_INDEX_CSP if owner else GUEST_INDEX_CSP)
      self.assertEqual(h['X-Content-Type-Options'], 'nosniff')
      self.assertEqual(h['Referrer-Policy'], 'no-referrer')
      self.assertEqual(h['X-Frame-Options'], 'DENY')
      raw = r.read()
      if head:
        self.assertEqual(raw, b'')
        return
      if status == 200 and path.endswith('.png'):
        self.assertEqual(h['Content-Type'], 'image/png')
        size = int(path[-7:-4])
        self.assertEqual(raw[:8], b'\x89PNG\r\n\x1a\n')
        self.assertEqual(struct.unpack('>IIBB', raw[16:26]), (size, size, 8, 2))
        return raw
      if status == 200 and path.endswith('.webmanifest'):
        self.assertEqual(h['Content-Type'], 'application/manifest+json')
        return json.loads(raw)
      return raw.decode()

  def pin(self, mid, label, ref):
    rev = self.api(self.o, 'GET', 'atrium')['rev']
    self.api(self.o, 'POST', 'atrium/ops', {'expected_rev': rev, 'ops': [
      dict(op='pin', widget_message_id=mid, icon_ref=ref, label=label)]})

  def test_anonymous_no_lookup(self):
    anon = Client(self.base)
    mid = self.static('Unpublished')
    with patch.object(self.app, '_widget', side_effect=AssertionError('anonymous lookup')):
      calendar = self.get(anon, '/app/calendar')
      self.assertIn('<title>Lyra Calendar</title>', calendar)
      self.assertIn('Sign in to open Calendar.', calendar)
      for text in ('data-login-role', 'Guest', '/guest'):
        self.assertNotIn(text, calendar)
      widget = self.get(anon, f'/app/widget/{mid}')
      for text in ('<title>Lyra widget</title>', 'Sign in to open this widget.', 'seg login-as ctl-seg',
                   'Owner', 'Guest', '/guest#invite', '/guest#reset'):
        self.assertIn(text, widget)
      for login in (calendar, widget):
        for text in ('rel="icon" href="/static/favicon.svg?v=', 'signin-prompt.css?v=', '<svg ',
                     'checked> Remember me for 30 days', 'Open Lyra', 'enterkeyhint="next"', 'enterkeyhint="go"'):
          self.assertIn(text, login)
        for text in ('manifest', 'apple-touch-icon', '/app/', 'Unpublished', 'data-mid', 'widgets.js'):
          self.assertNotIn(text, login)
      for base in ('/app/calendar', f'/app/widget/{mid}', '/app/widget/9999999'):
        self.assertEqual(self.get(anon, base), calendar if base == '/app/calendar' else widget)
        for resource in RESOURCES:
          self.assertEqual(json.loads(self.get(anon, base + resource, 401))['error'], 'login_required')
          self.get(anon, base + resource, 401, head=True)

  def test_denials_identical(self):
    guest = self.guest('guest')
    foreign = self.api(self.o, 'POST', 'projects', {'name': 'Private', 'member_ids': [self.ann.pid]})['project']
    mid = self.static('Unpublished', cid=foreign['conversation_id'])
    for suffix in ['', *RESOURCES]:
      cal = self.get(guest, '/app/calendar' + suffix, 403)
      if not suffix:
        for text in ('App unavailable', 'Use another account', 'Open Lyra', 'signin-prompt.css?v=', '<svg '):
          self.assertIn(text, cal)
        self.assertIn('rel="icon" href="/static/favicon.svg?v=', cal)
      denied = self.get(guest, f'/app/widget/{mid}' + suffix, 404)
      self.assertNotIn('Unpublished', denied)
      for other in ('999999999', '0', '9223372036854775808'):
        self.assertEqual(denied, self.get(guest, '/app/widget/' + other + suffix, 404))
      self.get(guest, f'/app/widget/{mid}' + suffix, 404, head=True)

  def test_calendar_manifest(self):
    base = '/app/calendar'
    html = self.get(self.o, base, owner=True)
    self.assertIn('crossorigin="use-credentials"', html)
    self.assertIn('href="/app/calendar/icon-180.png"', html)
    self.assertIn('rel="icon" type="image/png" href="/app/calendar/icon-180.png"', html)
    self.assertIn('/static/calendar.js?v=', html)
    self.assertNotIn('/static/app.js', html)
    self.assertEqual(self.get(self.o, base + RESOURCES[0], owner=True), dict(
      id=base, start_url=base, scope=base, display='standalone', name='Lyra Calendar', short_name='Calendar',
      background_color='#121316', theme_color='#121316', icons=[
        dict(src=f'{base}/icon-{n}.png', sizes=f'{n}x{n}', type='image/png') for n in (192, 512)]))
    for suffix in RESOURCES[1:]:
      self.get(self.o, base + suffix, owner=True)

  def test_private_labels(self):
    guest = self.guest('read')
    mid = self.live('Initial title')
    base = f'/app/widget/{mid}'
    self.assertEqual(self.get(guest, base + RESOURCES[0])['name'], 'Initial title')
    self.api(self.o, 'PUT', f'messages/{mid}/widget/name', {'name': 'Public name'})
    guest_tile = self.get(guest, base + RESOURCES[1])
    self.pin(mid, 'Private & personal', 'glyph:spark:rose')
    self.assertIn('Private &amp; personal', self.get(self.o, base, owner=True))
    for who, owner, title in [(self.o, True, 'Private & personal'), (guest, False, 'Public name')]:
      manifest = self.get(who, base + RESOURCES[0], owner=owner)
      for k in ('id', 'start_url', 'scope'):
        self.assertEqual(manifest[k], base)
      self.assertEqual(manifest['name'], title)
      self.assertEqual(manifest['short_name'], title)
      self.assertEqual(manifest['display'], 'standalone')
      for suffix in RESOURCES[1:]:
        self.get(who, base + suffix, owner=owner)
    self.assertNotIn('Private', self.get(guest, base))
    self.assertEqual(guest_tile, self.get(guest, base + RESOURCES[1]))
    self.assertEqual(webapp._clean('A\u202eB\tC\n'), 'AB C')

  def test_revocation_and_non_widget(self):
    guest = self.guest('inside')
    mid = self.static('Reader')
    base = f'/app/widget/{mid}'
    normal = self.api(self.ann, 'POST', f'conversations/{self.cid}/messages',
                      {'body': 'Unrelated message'})['message']['id']
    for suffix in ['', *RESOURCES]:
      self.get(guest, base + suffix)
      self.get(self.o, f'/app/widget/{normal}' + suffix, 404, owner=True)
    self.api(self.o, 'PATCH', f'admin/guests/{guest.pid}', {'project_ids': []})
    for suffix in ['', *RESOURCES]:
      self.get(guest, base + suffix, 404)
      self.get(self.o, base + suffix, owner=True)

  def test_guest_names_are_redacted_before_shortening_or_drawing(self):
    guest = self.guest('mask')
    terms = ['AuroraPrivate', 'BeaconPrivate', 'CompassPrivate']
    self.api(self.o, 'PUT', 'guest-redaction', {'terms': terms})
    self.addCleanup(self.api, self.o, 'PUT', 'guest-redaction', {'terms': []})
    name = f'AuroraPrivate /home/example/map {IP} lab.local'
    mid = self.static(name, html='<p>Map</p>', summary='A map')
    base = f'/app/widget/{mid}'

    def check(visible):
      html = self.get(guest, base)
      self.assertIn('<title>' + escape(visible) + '</title>', html)
      self.assertIn(f'rel="icon" type="image/png" href="{base}/icon-180.png"', html)
      self.assertIn('apple-mobile-web-app-title" content="' + escape(visible) + '"', html)
      manifest = self.get(guest, base + RESOURCES[0])
      self.assertEqual((manifest['name'], manifest['short_name']), (visible, visible[:24]))
      with patch.object(webapp, 'resolve_auto_icon_ref', wraps=webapp.resolve_auto_icon_ref) as auto:
        with patch.object(webapp, '_tile', wraps=webapp._tile) as tile:
          self.get(guest, base + RESOURCES[1])
          auto.assert_called_once_with(mid, visible)
          self.assertEqual(tile.call_args.args[3], 'R')  # first letter of the public mask

    safe = self.api(guest, 'GET', f'messages/{mid}/widget')['title']
    self.assertEqual(safe, ' '.join(['<redacted>'] * 4))
    check(safe)
    self.assertEqual(self.get(self.o, base + RESOURCES[0], owner=True)['name'], name)
    renamed = 'BeaconPrivate weekly'
    self.api(self.o, 'PUT', f'messages/{mid}/widget/name', {'name': renamed})
    check('<redacted> weekly')
    rev = self.api(guest, 'GET', 'atrium')['rev']
    self.api(guest, 'POST', 'atrium/ops', {'expected_rev': rev, 'ops': [
      dict(op='pin', widget_message_id=mid, label='CompassPrivate class', icon_ref='glyph:spark:rose')]})
    check('<redacted> class')
    self.assertEqual(self.get(self.o, base + RESOURCES[0], owner=True)['name'], renamed)
    # A term crossing either display limit must be masked in its entirety.
    with guest_redact.projection(self.app.db) as mask:
      self.assertEqual(webapp._clean('x' * 74 + ' AuroraPrivate', mask), 'x' * 74 + ' <reda')

  def test_uploaded_icon(self):
    try:
      Image, _ = webapp_import_pillow()
    except (ImportError, webapp.ApiError):
      self.skipTest('WebP upload requires Pillow')
    mid = self.static('Map')
    guest = self.guest('look')
    base = f'/app/widget/{mid}'
    old = self.get(guest, base + RESOURCES[1])
    raw = BytesIO()
    pic = Image.new('RGBA', (400, 300), (12, 210, 120, 255))
    pic.paste((0, 0, 0, 0), (0, 0, 100, 100))
    pic.save(raw, 'PNG')
    status, data = self.o.call('POST', '/api/v1/atrium/icons?name=Test', raw.getvalue(), {'Content-Type': 'image/png'})
    self.assertEqual(status, 201, data)
    self.pin(mid, 'Private tile', 'sha256:' + data['icon']['sha256'])
    for suffix in RESOURCES[1:]:
      with Image.open(BytesIO(self.get(self.o, base + suffix, owner=True))) as icon:
        self.assertEqual(icon.mode, 'RGB')
        self.assertGreater(icon.getpixel((icon.width//2, icon.height//2))[1], 190)
    with patch.object(self.app, 'atrium_icon_read', side_effect=AssertionError('private icon')):
      self.assertEqual(self.get(guest, base + RESOURCES[1]), old)

  def test_without_pillow(self):
    with patch.dict(sys.modules, {'PIL': None}):
      for size in [180, 192, 512]:
        for cal in [False, True]:
          png = webapp._tile.__wrapped__(size, cal, 'ink', 'A')
          self.assertEqual(struct.unpack('>IIBB', png[16:26]), (size, size, 8, 2))
          self.assertTrue(png.endswith(b'IEND\xaeB\x60\x82'))


if __name__ == '__main__':
  unittest.main()
