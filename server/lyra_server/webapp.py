"""Cookie-only, per-app launch documents. Only rendered icon bytes are cached."""
from contextlib import nullcontext
from functools import lru_cache
from html import escape
from io import BytesIO
import json
import re
import struct
import unicodedata
import zlib

from . import guest_redact
from .atrium import resolve_auto_icon_ref
from .calendar import calendar_allowed
from .events import ApiError

_ROUTE = re.compile(r'/app/(calendar|widget/([0-9]+))(?:/(manifest\.webmanifest|icon-(180|192|512)\.png))?')
_TONES = dict(slate='6F7EA3', ink='457AE0', dusk='7B6ADA', plum='A75CB3', rose='CC4B6C',
              clay='C85827', ochre='B97300', olive='7E8F22', sage='399358', teal='00928A',
              harbour='008EB4', graphite='7D7F81')
_PAPER = (244, 245, 247)
_HTML = 'text/html; charset=utf-8'


def _fallback(size, calendar, tone):
  """Opaque RGB, including on small installations without an imaging library."""
  def chunk(kind, data):
    return struct.pack('>I', len(data)) + kind + data + struct.pack('>I', zlib.crc32(kind + data))

  ink = bytes.fromhex(_TONES[tone])
  red = bytes.fromhex('D62F49')
  dark = bytes.fromhex('333437')
  white = bytes(_PAPER)
  rows = []
  for y in range(32):
    row = []
    for x in range(32):
      if calendar:
        pixel = red if y < 10 else white
        if 14 <= y < 28 and 7 <= x < 25 and y % 8 not in (4, 5) and x not in (15, 16):
          pixel = red if x > 16 and y > 20 else dark
      else:
        pixel = white if abs(x - 16) + abs(y - 16) <= 9 else ink
      row.append(pixel)
    rows.append(b'\0' + b''.join(row[i * 32 // size] for i in range(size)))
  raw = b''.join(rows[j * 32 // size] for j in range(size))
  return (b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', size, size, 8, 2, 0, 0, 0))
          + chunk(b'IDAT', zlib.compress(raw)) + chunk(b'IEND', b''))


@lru_cache(maxsize=64)
def _tile(size, calendar, tone, initial, upload=None, fit='cover'):
  try:
    from PIL import Image, ImageDraw, ImageFont, ImageOps
  except ImportError:
    return _fallback(size, calendar, tone)
  lanczos = getattr(Image, 'Resampling', Image).LANCZOS
  n = size * 2
  image = Image.new('RGB', (n, n), _PAPER)
  draw = ImageDraw.Draw(image)

  def label(text, y, scale):
    try:
      font = ImageFont.load_default(size=round(n * scale))
    except (TypeError, OSError, ImportError):
      font = ImageFont.load_default()
    l, t, r, b = draw.textbbox((0, 0), text, font=font)
    mask = Image.new('L', (r-l+2, b-t+2))
    ImageDraw.Draw(mask).text((1-l, 1-t), text, font=font, fill=255)
    h = round(n * scale * .72)
    w = min(round(.68*n), round(h * mask.width / mask.height))
    image.paste('white', ((n-w)//2, round(n*y)-h//2), mask.resize((w, h), lanczos))

  if upload:
    with Image.open(BytesIO(upload)) as source:
      resize = ImageOps.contain if fit == 'contain' else ImageOps.fit
      icon = resize(source.convert('RGBA'), image.size, method=lanczos)
      image.paste(icon, ((n-icon.width)//2, (n-icon.height)//2), icon)
  elif calendar:
    draw.rectangle((0, 0, n, n * .30), '#cf2742')
    label('CAL', .15, .18)
    for x in (.36, .64):
      for y in (.501, .77):
        if x > .5 and y > .6:
          draw.ellipse(((x-.091)*n, (y-.091)*n, (x+.091)*n, (y+.091)*n), '#cf2742')
        else:
          draw.rounded_rectangle(((x-.10)*n, (y-.10)*n, (x+.10)*n, (y+.10)*n), .044*n,
                                 outline='#30343c', width=round(n*.032))
  else:
    base = bytes.fromhex(_TONES[tone])
    for i in range(n):
      draw.line((0, i, n, i), tuple(max(0, v+round(19-40*i/n)) for v in base))
    if initial:
      label(initial, .5, .61)
    else:
      draw.polygon([(x*n/100, y*n/100) for x, y in
                    ((50, 16), (59, 41), (84, 50), (59, 59), (50, 84), (41, 59), (16, 50), (41, 41))],
                   fill='white')
  buf = BytesIO()
  image.resize((size, size), lanczos).save(buf, 'PNG')
  return buf.getvalue()


def _icon(ctx, size, mid, name, ref, fit):
  initial = re.search('[A-Za-z0-9]', name)
  auto = resolve_auto_icon_ref(mid, name) if mid else 'glyph:calendar:ink'
  tone = (ref or auto).split(':')[-1]
  if tone not in _TONES:
    tone = auto.split(':')[-1]
  if mid and not ctx.is_guest and ref and ref.startswith('sha256:'):
    try:
      _, data = ctx.app.atrium_icon_read(ctx.principal, ref[7:])
      return _tile(size, False, tone, '', data, fit)
    except (ApiError, OSError, ValueError):
      pass  # Missing or undecodable custom icon. Use a generated emblem.
  return _tile(size, not mid, tone, initial[0].upper() if initial else '')


def _clean(value, mask=None):
  # Redact before shortening (including short_name and icon initials). Recheck normalized
  # text too, since collapsing spaces or removing a format character can join a term.
  if mask:
    value = mask.text(value)
  text = ' '.join((value or '').split())
  text = ''.join(ch for ch in text if unicodedata.category(ch) not in ('Cc', 'Cf', 'Cs'))
  return (mask.text(text) if mask else text)[:80].strip()


def _metadata(ctx, digits, mask):
  if digits is None:
    if not calendar_allowed(ctx.principal):
      raise ApiError(403, 'forbidden')
    return 0, 0, 'Lyra Calendar', None, None
  if len(digits) > 19 or digits.startswith('0') or int(digits) >= 2**63:
    raise ApiError(404, 'not_found')
  mid = int(digits)
  with ctx.app.db.read() as c:
    # Use the same read guard as GET /messages/<id>/widget for every resource,
    # even when the icon was rendered earlier for another browser.
    w = ctx.app._widget(c, ctx.principal, mid, include_all=ctx.can_read_all)
    if w['msg_state'] == 'cancelled':
      raise ApiError(404, 'not_found')
    if ctx.is_guest:
      item = c.execute('SELECT label, icon_ref, NULL AS fit FROM guest_atrium_items '
                       'WHERE principal_id=? AND widget_message_id=?', (ctx.principal['id'], mid)).fetchone()
    else:
      item = c.execute("SELECT i.label,i.icon_ref,ci.fit FROM atrium_items i LEFT JOIN atrium_custom_icons ci "
                       "ON i.icon_ref='sha256:'||ci.sha256 WHERE i.widget_message_id=?", (mid,)).fetchone()
  name = (_clean(item and item['label'], mask) or _clean(w['custom_name'], mask)
          or _clean(w['title'], mask) or 'Widget')
  return mid, w['conversation_id'], name, item and item['icon_ref'], item and item['fit']


def _page(title, kind, content, links=''):
  from .web import static_asset

  def asset(file):
    url = '/static/' + file + '?v=' + static_asset(file)[1]
    if file.endswith('.css'):
      return f'<link rel="stylesheet" href="{url}">'
    defer = '' if file == 'brand.js' else ' defer'
    return f'<script src="{url}"{defer}></script>'

  if not links:
    links = f'<link rel="icon" href="/static/favicon.svg?v={static_asset("favicon.svg")[1]}" type="image/svg+xml">'
  files = ['brand.js', 'app.css']
  if kind in ('calendar', 'widgets'):
    files.extend(['lazy.js', kind + '.css', kind + '.js'])
  if kind in ('login', 'error'):
    files.append('signin-prompt.css')
  if kind == 'login':
    files.append('signin-controls.js')
  files.extend(['webapp.css', 'webapp.js'])
  return (f'<!doctype html><html lang="en"><head><meta charset="utf-8"><title>{escape(title)}</title>'
          '<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover, '
          'interactive-widget=resizes-content"><meta name="color-scheme" content="light dark">'
          '<meta name="theme-color" content="#eeeff1" media="(prefers-color-scheme: light)">'
          '<meta name="theme-color" content="#121316" media="(prefers-color-scheme: dark)">'
          + links + ''.join(map(asset, files)) + '</head><body class="webapp">' + content + '</body></html>')


def _login(calendar):
  from .web import signin_brand

  title, target = ('Lyra Calendar', 'Calendar') if calendar else ('Lyra widget', 'this widget')
  roles = '' if calendar else """
<div class="seg login-as ctl-seg" role="radiogroup" aria-label="Sign in as">
  <button type="button" class="seg-btn" role="radio" data-login-role="owner" aria-checked="true">Owner</button>
  <button type="button" class="seg-btn" role="radio" data-login-role="guest" aria-checked="false" tabindex="-1">Guest</button>
</div>"""
  recovery = '' if calendar else """
<div id="login-links" hidden><a href="/guest#invite" target="_blank" rel="noopener">Use an invite code</a>
<a href="/guest#reset" target="_blank" rel="noopener">Forgot password?</a></div>"""
  return _page(title, 'login', f"""<main class="login">
<form class="login-card" id="wa-login" method="post">
{signin_brand()}
<h1 id="login-sub" class="muted">Sign in to open {target}.</h1>{roles}
<label id="login-user-field"><span>Username</span>
<input id="login-user" name="username" autocomplete="username" enterkeyhint="next"
 autocapitalize="none" autocorrect="off" spellcheck="false" required></label>
<label><span id="login-pass-label">Password</span>
<input id="login-pass" name="password" type="password" autocomplete="current-password" enterkeyhint="go"
 autocapitalize="none" autocorrect="off" spellcheck="false" required></label>
<label class="check"><input name="remember" type="checkbox" checked> Remember me for 30 days</label>
<p id="login-error" role="alert" hidden></p>
<button id="login-submit" type="submit" class="primary solid ctl-face">Sign in</button>
<footer>{recovery}<a href="/">Open Lyra</a></footer>
</form></main>""")


def _unavailable():
  from .web import signin_brand

  return _page('Unavailable · Lyra', 'error', f"""<main class="login">
<section class="login-card wa-missing">
{signin_brand()}
<h1>App unavailable</h1>
<p class="muted">This account can't open this app, or it no longer exists.</p>
<p id="login-error" role="alert" hidden></p>
<button id="wa-switch" type="button" class="primary solid ctl-face">Use another account</button>
<footer><a href="/">Open Lyra</a></footer>
</section></main>""")


def serve(ctx, method, path):
  from .web import BROWSER, GUEST_INDEX_CSP, OWNER_INDEX_CSP

  def send(status, mime, payload):
    data = payload if isinstance(payload, bytes) else payload.encode('utf-8')
    ctx.h._headers(status, mime, len(data), {'Vary': 'Cookie'},
                   cache='no-store' if status == 401 else 'private, no-store',
                   csp=OWNER_INDEX_CSP if ctx.is_admin else GUEST_INDEX_CSP)
    if method != 'HEAD':
      ctx.h.wfile.write(data)

  def error(status, code):
    return send(status, 'application/json; charset=utf-8', json.dumps({'error': code}))

  match = _ROUTE.fullmatch(path)
  if not match:
    return error(404, 'not_found')
  app, digits, resource, size = match.groups()
  try:
    ctx.authenticate(BROWSER, method, touch=False)
  except ApiError as exc:
    if exc.status == 401 and not resource:
      return send(200, _HTML, _login(digits is None))
    return error(exc.status, exc.code)
  try:
    # Match Guest JSON reads. Keep grants, metadata and redaction rules together.
    # Release the guard before rendering icons or writing to the socket.
    guard = ctx.app.db.lock if ctx.is_guest else nullcontext()
    with guard, guest_redact.projection(ctx.app.db) if ctx.is_guest else nullcontext() as mask:
      mid, cid, name, ref, fit = _metadata(ctx, digits, mask)
  except ApiError:
    status = 404 if digits else 403
    if resource:
      return error(status, 'not_found' if digits else 'forbidden')
    return send(status, _HTML, _unavailable())
  base = '/app/' + app
  if size:
    return send(200, 'image/png', _icon(ctx, int(size), mid, name, ref, fit))
  if resource:
    manifest = dict(id=base, name=name, short_name=name[:24] if mid else 'Calendar',
                    start_url=base, scope=base, display='standalone', background_color='#121316',
                    theme_color='#121316', icons=[
                      dict(src=f'{base}/icon-{n}.png', sizes=f'{n}x{n}', type='image/png') for n in (192, 512)])
    return send(200, 'application/manifest+json', json.dumps(manifest, ensure_ascii=False))
  links = (f'<link rel="manifest" crossorigin="use-credentials" href="{base}/manifest.webmanifest">'
           f'<link rel="icon" type="image/png" href="{base}/icon-180.png">'
           f'<link rel="apple-touch-icon" sizes="180x180" href="{base}/icon-180.png">'
           '<meta name="apple-mobile-web-app-capable" content="yes">'
           f'<meta name="apple-mobile-web-app-title" content="{escape(name)}">')
  authors = ''
  if not mid:
    # Calendar moves need a byline. Do not start the board or serialize the rest of its snapshot.
    names = [[r['id'], r['display_name'] or r['handle']] for r in ctx.app.db.all(
      "SELECT id,display_name,handle FROM principals WHERE kind='agent' AND status='admitted'")]
    authors = ' data-authors="' + escape(json.dumps(names)) + '"'
  body = (f'<main id="wa-app" data-mid="{mid}" data-cid="{cid}" data-viewer="{ctx.principal["id"]}" '
          f'data-guest="{int(ctx.is_guest)}"{authors}></main><div id="wa-status" role="status" hidden></div>')
  return send(200, _HTML, _page(name, 'widgets' if mid else 'calendar', body, links))
