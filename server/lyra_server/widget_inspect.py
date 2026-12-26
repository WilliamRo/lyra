# =============================================================================
# widget_inspect.py: Read-only, ACL-enforced HTML widget inspection (Task #516).
#
# Triple-layer zero-network headless Chrome sandbox (stdlib CDP pipe, no
# Playwright/Node, no --no-sandbox), bounded disk LRU cache under data_path,
# static HTML/SVG fallback when no browser binary is installed, and lock-free
# 3-phase ACL + mid-render revocation re-checking.
# =============================================================================

import base64
from collections import OrderedDict
import errno
import fcntl
import hashlib
from html.parser import HTMLParser
import io
import json
import logging
import os
from pathlib import Path
import re
import selectors
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from urllib.parse import urlsplit
import uuid
import xml.etree.ElementTree as ET
import zlib

from . import read_scope
from .events import ApiError
from .widgets import bundle_path, checked_html


log = logging.getLogger('lyra')

WIDGET_INSPECT_ORIGIN = 'https://widget.invalid'
WIDGET_INSPECT_INDEX_URL = f'{WIDGET_INSPECT_ORIGIN}/index.html'
WIDGET_INSPECT_CSP = (
  "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
  "img-src 'self' data: blob:; font-src data:; connect-src 'none'; "
  "frame-src 'none'; object-src 'none'; base-uri 'none'; form-action 'none';"
)

INSPECT_OPS = frozenset({'outline', 'figure', 'snapshot'})
INSPECT_FORMATS = frozenset({'auto', 'svg', 'image'})
INSPECT_THEMES = frozenset({'light', 'dark'})
WIDGET_INSPECT_ARG_KEYS = frozenset({
  'op', 'tab', 'sub_control', 'figure_id', 'figure_index',
  'format', 'include_card', 'full_page', 'theme', 'width', 'max_bytes',
})

DEFAULT_OUTLINE_MAX_BYTES = 32768
MAX_OUTLINE_BYTES = 131072
DEFAULT_FIGURE_MAX_BYTES = 131072
MAX_FIGURE_BYTES = 262144
MIN_MAX_BYTES = 1024
DEFAULT_WIDTH = 1280
MIN_WIDTH = 360
MAX_WIDTH = 1600
DEFAULT_VIEWPORT_HEIGHT = 900
MAX_CAPTURE_HEIGHT = 4096
MAX_CAPTURE_WIDTH = 4096
MAX_CAPTURE_PIXELS = MAX_WIDTH * MAX_CAPTURE_HEIGHT
MAX_SVG_SOURCE_CHARS = 1024 * 1024
MAX_SVG_DEPTH = 200
MAX_CDP_MESSAGE_BYTES = 96 * 1024 * 1024
MAX_CHROME_MEMORY_BYTES = 1280 * 1024 * 1024  # on top of what Chrome takes just to start
DEVICE_SCALE = 2
STALE_RUN_DIR_SEC = 600
# Chrome puts a socket into a folder of its own below TMPDIR. A socket path holds 107 bytes on Linux and 103 on other
# systems, and Chrome on Linux ends at once when it needs more. Chromium has the longest folder name.
MAX_SOCKET_PATH_BYTES = 103
CHROME_SOCKET_TAIL = '/org.chromium.Chromium.XXXXXX/SingletonSocket'
RUN_DIR_NAME = 'wi'
TEMP_RUN_PREFIX = 'lyra-wi-'
MAX_TABS = 24
MAX_MEDIA_ITEM_BYTES = 8 * 1024 * 1024
MAX_MEDIA_TOTAL_BYTES = 24 * 1024 * 1024
SEMAPHORE_WAIT_SEC = 5.0
CACHE_SCHEMA_VERSION = 2

_MEDIA_PATH_RE = re.compile(r'^/media/([1-9][0-9]{0,18})$')
_MEDIA_QUERY_RE = re.compile(r'^(?:(?:thumb|view)=1)?$')
_DISABLED_CHROME_VALUES = frozenset({'none', 'off', 'disabled', 'false', '0'})

_MACOS_CHROME = '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome'
_CHROME_CANDIDATES = (
  'google-chrome-stable',
  'google-chrome',
  'chromium',
  'chromium-browser',
)

# Exact Lyra light/dark surface tokens so themed widgets render faithfully.
_THEME_TOKENS = {
  'light': {
    'bg': '#eeeff1',
    'surface': '#fafafb',
    'raised': '#ffffff',
    'text': '#1f2328',
    'muted': '#595d62',
    'line': '#dedfe3',
    'line-strong': '#c8cace',
    'accent': '#155ec4',
    'accent-text': '#ffffff',
    'primary-bg': 'rgba(21, 94, 196, .10)',
    'primary-line': 'rgba(21, 94, 196, .35)',
    'solid': '#155ec4',
    'solid-text': '#ffffff',
    'ok': '#147231',
    'warn': '#955200',
    'bad': '#c5221f',
    'focus': '#155ec4',
    'div-neg': '#ec4647',
    'div-pos': '#257de0',
    'div-mid': '#efefef',
    'seq-100': '#cce3fd',
    'seq-200': '#9dc8f7',
    'seq-300': '#6aabf1',
    'seq-400': '#338ced',
    'seq-500': '#2370cd',
    'seq-600': '#1757ac',
    'seq-700': '#0e3d7e',
    'font': 'system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif',
    'radius': '8px',
  },
  'dark': {
    'bg': '#121316',
    'surface': '#202124',
    'raised': '#282a2e',
    'text': '#e8eaed',
    'muted': '#9aa0a6',
    'line': '#2f3136',
    'line-strong': '#3c4043',
    'accent': '#8ab4f8',
    'accent-text': '#10213d',
    'primary-bg': 'rgba(138, 180, 248, .14)',
    'primary-line': 'rgba(138, 180, 248, .35)',
    'solid': '#2e6bd1',
    'solid-text': '#ffffff',
    'ok': '#81c995',
    'warn': '#fdd663',
    'bad': '#f28b82',
    'focus': '#8ab4f8',
    'div-neg': '#eb6263',
    'div-pos': '#338ced',
    'div-mid': '#383838',
    'seq-100': '#0e3d7e',
    'seq-200': '#1757ac',
    'seq-300': '#2370cd',
    'seq-400': '#338ced',
    'seq-500': '#519ced',
    'seq-600': '#84b9f3',
    'seq-700': '#cce3fd',
    'font': 'system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif',
    'radius': '8px',
  },
}

_WIDGET_KIT_CSS = (
  ':root{color-scheme:light dark}'
  '*,*::before,*::after{box-sizing:border-box}'
  'html,body{margin:0;background:var(--lw-surface)}'
  'body{font:14px/1.4 var(--lw-font);color:var(--lw-text);-webkit-font-smoothing:antialiased}'
  '.tnum{font-variant-numeric:tabular-nums}.muted{color:var(--lw-muted)}'
  '.lw-btn{font:inherit;font-size:.84rem;font-weight:600;min-height:32px;padding:0 .8rem;'
  'border-radius:var(--lw-radius);border:1px solid var(--lw-line-strong);background:var(--lw-raised);'
  'color:var(--lw-text);cursor:pointer;display:inline-flex;align-items:center;justify-content:center;gap:.35rem}'
  '.lw-btn.primary{background:var(--lw-primary-bg);border-color:var(--lw-primary-line);color:var(--lw-accent)}'
  '.lw-btn.solid{background:var(--lw-solid);border-color:transparent;color:var(--lw-solid-text)}'
  '.lw-pills{display:flex;gap:.3rem;flex-wrap:wrap}'
  '.lw-pill{font:inherit;font-size:.78rem;font-weight:600;min-height:28px;padding:0 .65rem;'
  'border-radius:999px;border:1px solid var(--lw-line-strong);background:transparent;color:var(--lw-muted);cursor:pointer}'
  '.lw-pill[aria-pressed="true"]{background:var(--lw-primary-bg);border-color:var(--lw-primary-line);color:var(--lw-accent)}'
  '.lw-table{border-collapse:separate;border-spacing:0;width:100%;font-size:.84rem}'
  '.lw-table th{text-align:left;font-size:.74rem;font-weight:650;color:var(--lw-muted);padding:.35rem .5rem;border-bottom:1px solid var(--lw-line-strong)}'
  '.lw-table td{padding:.32rem .5rem;border-bottom:1px solid var(--lw-line)}'
)


# =============================================================================
# Chrome discovery & private cache directory helpers
# =============================================================================

def _ensure_private_dir(path):
  path = Path(path)
  path.mkdir(parents=True, exist_ok=True)
  if os.name == 'posix':
    try:
      os.chmod(path, 0o700)
    except OSError:
      pass
  return path


def discover_chrome(settings=None):
  """Locate an executable Chrome/Chromium binary without silently ignoring explicit overrides."""
  override = ''
  if settings is not None:
    override = (getattr(settings, 'widget_inspect_chrome', '') or '').strip()
  if not override:
    override = (os.environ.get('LYRA_WIDGET_INSPECT_CHROME') or '').strip()
  if override:
    if override.lower() in _DISABLED_CHROME_VALUES:
      return None
    if os.path.isfile(override) and os.access(override, os.X_OK):
      return override
    found = shutil.which(override)
    return found if found and os.access(found, os.X_OK) else None
  for name in _CHROME_CANDIDATES:
    found = shutil.which(name)
    if found and os.access(found, os.X_OK):
      return found
  if sys.platform == 'darwin' and os.path.isfile(_MACOS_CHROME) and os.access(_MACOS_CHROME, os.X_OK):
    return _MACOS_CHROME
  return None


def _canonical_sha256(obj):
  raw = json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
  return hashlib.sha256(raw).hexdigest()


def _well_formed(value):
  """Replace halves of split emoji, which a page can hold but UTF-8 cannot."""
  if isinstance(value, str):
    try:
      value.encode('utf-8')
      return value
    except UnicodeEncodeError:
      return value.encode('utf-8', 'replace').decode('utf-8')
  if isinstance(value, list):
    return [_well_formed(item) for item in value]
  if isinstance(value, dict):
    return {_well_formed(key): _well_formed(item) for key, item in value.items()}
  return value


def _truncate_utf8(text, max_bytes):
  raw = text.encode('utf-8')
  if len(raw) <= max_bytes:
    return text, False, len(raw)
  cut = raw[:max_bytes].decode('utf-8', errors='ignore')
  return cut, True, len(raw)


# =============================================================================
# Strict SVG sanitizer
# =============================================================================

_SVG_NS = 'http://www.w3.org/2000/svg'
_XHTML_NS = 'http://www.w3.org/1999/xhtml'
_XLINK_NS = 'http://www.w3.org/1999/xlink'
_XML_NS = 'http://www.w3.org/XML/1998/namespace'
ET.register_namespace('xlink', _XLINK_NS)

_SVG_DROP_TAGS = frozenset({
  'script', 'iframe', 'frame', 'frameset', 'object', 'embed', 'applet', 'portal', 'fencedframe',
  'meta', 'link', 'base', 'handler', 'listener', 'form', 'input', 'textarea', 'select',
  'xmp', 'noscript', 'noembed', 'noframes', 'plaintext', 'template',
})
_SVG_ANIMATION_TAGS = frozenset({'animate', 'set', 'animatetransform', 'animatemotion'})
_SVG_LINK_ATTRS = frozenset({'href', 'src'})
_SVG_DROP_ATTRS = frozenset({
  'action', 'formaction', 'data', 'poster', 'background', 'codebase', 'cite',
  'srcset', 'imagesrcset', 'srcdoc', 'ping', 'base',
})
_HTML_VOID_TAGS = frozenset({
  'area', 'base', 'br', 'col', 'embed', 'hr', 'img', 'input', 'link', 'meta', 'source', 'track', 'wbr',
})
# HTMLParser lowercases every name; an SVG file needs these spellings back.
_SVG_SPELLING = {name.lower(): name for name in (
  'animateMotion animateTransform clipPath feBlend feColorMatrix feComponentTransfer feComposite feConvolveMatrix '
  'feDiffuseLighting feDisplacementMap feDistantLight feDropShadow feFlood feFuncA feFuncB feFuncG feFuncR '
  'feGaussianBlur feImage feMerge feMergeNode feMorphology feOffset fePointLight feSpecularLighting feSpotLight '
  'feTile feTurbulence foreignObject linearGradient radialGradient textPath '
  'attributeName attributeType baseFrequency calcMode clipPathUnits diffuseConstant edgeMode filterUnits '
  'gradientTransform gradientUnits kernelMatrix kernelUnitLength keyPoints keySplines keyTimes lengthAdjust '
  'limitingConeAngle markerHeight markerUnits markerWidth maskContentUnits maskUnits numOctaves pathLength '
  'patternContentUnits patternTransform patternUnits pointsAtX pointsAtY pointsAtZ preserveAlpha '
  'preserveAspectRatio primitiveUnits refX refY repeatCount repeatDur specularConstant specularExponent '
  'spreadMethod startOffset stdDeviation stitchTiles surfaceScale systemLanguage tableValues targetX targetY '
  'textLength viewBox xChannelSelector yChannelSelector zoomAndPan'
).split()}
_XML_NAME_RE = re.compile(r'[A-Za-z_][A-Za-z0-9_.-]*')
_NOT_XML_CHAR_RE = re.compile('[^\t\n\r\x20-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]')
_XML_DECL_RE = re.compile(r'<!(?:DOCTYPE|ENTITY)', re.IGNORECASE)
_SAFE_DATA_IMG_RE = re.compile(r'^data:image/(?:png|jpeg|jpg|webp|gif);base64,[A-Za-z0-9+/=]+$', re.IGNORECASE)
_CTRL_SPACE_RE = re.compile(r'[\x00-\x20]+')
_CSS_ESCAPE_RE = re.compile(r'\\(?:([0-9a-fA-F]{1,6})\s?|(.))', re.DOTALL)
_CSS_DATA_IMG_RE = re.compile(
  r'data:image/(?:png|jpeg|jpg|webp|gif);base64,[A-Za-z0-9+/=]*(?=\s*["\')])', re.IGNORECASE,
)
# Matched against lowercase text with escapes decoded and all white space removed.
_CSS_OUTSIDE_RE = re.compile(
  r'@import|expression\(|javascript:|vbscript:|-moz-binding|behavior:|https?:|ftp:|file:|blob:|//'
  r'|url\((?!["\']?(?:#|data:local))|src\('
)


def _local_name(tag_or_attr):
  if '}' in tag_or_attr:
    return tag_or_attr.split('}', 1)[1].lower()
  if ':' in tag_or_attr:
    return tag_or_attr.split(':', 1)[1].lower()
  return tag_or_attr.lower()


def _is_safe_svg_url(value):
  if not isinstance(value, str):
    return False
  compact = _CTRL_SPACE_RE.sub('', value)
  if not compact:
    return True
  low = compact.lower()
  if low.startswith('#'):
    return True
  if low.startswith('data:'):
    return bool(_SAFE_DATA_IMG_RE.fullmatch(compact))
  if low.replace('\\', '/').startswith('//'):
    return False
  # Reject any other scheme (e.g. javascript:, https:, blob:, filesystem:, custom:).
  return ':' not in compact.split('/', 1)[0]


def _css_escape_char(match):
  if match.group(1) is None:
    return match.group(2)
  code = int(match.group(1), 16)
  return chr(code) if 0 < code < 0x110000 and not 0xD800 <= code < 0xE000 else '\ufffd'


def _css_is_local(text):
  """True when CSS text, read the way a browser reads it, names nothing outside this document."""
  plain = _CSS_DATA_IMG_RE.sub('data:local', _CSS_ESCAPE_RE.sub(_css_escape_char, text))
  return not _CSS_OUTSIDE_RE.search(_CTRL_SPACE_RE.sub('', plain).lower().replace('*//*', ''))


def _clean_css(text):
  if _css_is_local(text):
    return text
  parts = re.split(r'([;{}])', text)
  kept = ''.join(part if _css_is_local(part) else '' for part in parts)
  return kept if _css_is_local(kept) else ''


def _clean_svg_attrs(el):
  for key, val in list(el.attrib.items()):
    name = _local_name(key)
    if name.startswith('on') or name in _SVG_DROP_ATTRS:
      del el.attrib[key]
    elif name in _SVG_LINK_ATTRS:
      if not _is_safe_svg_url(val):
        del el.attrib[key]
    elif name == 'style':
      cleaned = _clean_css(val)
      if cleaned:
        el.attrib[key] = cleaned
      else:
        del el.attrib[key]
    else:
      compact = _CTRL_SPACE_RE.sub('', val).lower()
      if 'javascript:' in compact or 'vbscript:' in compact or (
        ('(' in val or '\\' in val) and 'url(' in _CSS_ESCAPE_RE.sub(_css_escape_char, compact) and not _css_is_local(val)
      ):
        del el.attrib[key]


def _is_unsafe_svg_child(child):
  if not isinstance(child.tag, str):
    return True
  name = _local_name(child.tag)
  if name in _SVG_DROP_TAGS:
    return True
  if name in _SVG_ANIMATION_TAGS:
    # An animated link or handler takes its value after every check on the link itself.
    target = next((v for k, v in child.attrib.items() if _local_name(k) == 'attributename'), '')
    target = _local_name(_CTRL_SPACE_RE.sub('', target))
    return target in _SVG_LINK_ATTRS or target in _SVG_DROP_ATTRS or target.startswith('on')
  return False


def _clean_svg_tree(root):
  """Remove scripts, handlers, and outside addresses from an element tree, without recursion."""
  todo = [(root, 1, None)]
  while todo:
    el, depth, outer = todo.pop()
    space, _, name = el.tag.rpartition('}')
    space = space[1:] or _SVG_NS
    _clean_svg_attrs(el)
    if space in (_SVG_NS, _XHTML_NS):
      # Plain names with a namespace of their own read the same as a file and inside a web page.
      el.tag = name
      if space != outer:
        el.set('xmlns', space)
    if _local_name(name) == 'style':
      # A style sheet is text only; an element inside it would be markup hiding as text.
      el.text = _clean_css(el.text or '')
      el[:] = []
      continue
    kept = []
    for child in list(el):
      if depth >= MAX_SVG_DEPTH or _is_unsafe_svg_child(child):
        # Keep the words that follow a removed element.
        if child.tail and kept:
          kept[-1].tail = (kept[-1].tail or '') + child.tail
        elif child.tail:
          el.text = (el.text or '') + child.tail
        continue
      kept.append(child)
      todo.append((child, depth + 1, space))
    el[:] = kept


class _SvgTreeBuilder(HTMLParser):
  """Build an element tree from <svg> markup that is not well-formed XML.

  Text stays text: the serializer escapes it, so nothing a parser took for text can turn into a tag."""

  def __init__(self):
    super().__init__(convert_charrefs=True)
    self.root = None
    self._open = []

  def _attribs(self, attrs):
    out = {}
    for key, val in attrs:
      prefix, _, name = key.rpartition(':')
      if prefix == 'xlink':
        name = f'{{{_XLINK_NS}}}{name}' if _XML_NAME_RE.fullmatch(name) else ''
      elif prefix == 'xml':
        name = f'{{{_XML_NS}}}{name}' if _XML_NAME_RE.fullmatch(name) else ''
      elif prefix or not _XML_NAME_RE.fullmatch(name) or name == 'xmlns':
        name = ''
      if name:
        out.setdefault(_SVG_SPELLING.get(name, name), _NOT_XML_CHAR_RE.sub('', val or ''))
    return out

  def handle_starttag(self, tag, attrs):
    if self.root is not None and not self._open:
      return
    if self.root is None and tag != 'svg':
      return
    name = _SVG_SPELLING.get(tag, tag) if _XML_NAME_RE.fullmatch(tag) else 'g'
    space = _SVG_NS
    if tag != 'svg' and (self._open[-1][0] == 'foreignobject' or self._open[-1][1].tag.startswith(f'{{{_XHTML_NS}}}')):
      space = _XHTML_NS
    el = ET.Element(f'{{{space}}}{name}', self._attribs(attrs))
    if self.root is None:
      self.root = el
    else:
      self._open[-1][1].append(el)
    if tag not in _HTML_VOID_TAGS:
      self._open.append((tag, el))

  def handle_startendtag(self, tag, attrs):
    before = len(self._open)
    self.handle_starttag(tag, attrs)
    if len(self._open) > before:
      self._open.pop()

  def handle_endtag(self, tag):
    # Look only a bounded way up, so a long run of stray end tags stays cheap.
    for i in range(len(self._open) - 1, max(-1, len(self._open) - 1 - MAX_SVG_DEPTH), -1):
      if self._open[i][0] == tag:
        del self._open[i:]
        return

  def handle_data(self, data):
    if not self._open:
      return
    text = _NOT_XML_CHAR_RE.sub('', data)
    el = self._open[-1][1]
    if len(el):
      el[-1].tail = (el[-1].tail or '') + text
    else:
      el.text = (el.text or '') + text


def sanitize_svg(svg_text):
  """Rebuild SVG markup as well-formed XML without scripts, handlers, or addresses outside the document."""
  if not isinstance(svg_text, str):
    return ''
  source = _NOT_XML_CHAR_RE.sub('', svg_text[:MAX_SVG_SOURCE_CHARS]).strip()
  if not source:
    return ''
  root = None
  # Document types and entities never reach the XML parser.
  if not _XML_DECL_RE.search(source):
    try:
      root = ET.fromstring(source)
    except ET.ParseError:
      root = None
  if root is None:
    parser = _SvgTreeBuilder()
    parser.feed(source)
    parser.close()
    root = parser.root
  if root is None or _local_name(root.tag) != 'svg':
    return ''
  _clean_svg_tree(root)
  root.tail = None
  return ET.tostring(root, encoding='unicode')


# =============================================================================
# Bounded disk LRU cache under <data_path>/widget_inspect_cache/lru/
# =============================================================================

class _InspectCache:
  def __init__(self, cache_dir, *, max_bytes, max_entries):
    self._dir = Path(cache_dir)
    self._max_bytes = max(0, int(max_bytes))
    self._max_entries = max(0, int(max_entries))
    self._lock = threading.Lock()

  @property
  def enabled(self):
    return self._max_bytes > 0 and self._max_entries > 0

  def _entry_path(self, key):
    return self._dir / f'{key}.json'

  def get(self, key):
    if not self.enabled:
      return None
    with self._lock:
      path = self._entry_path(key)
      try:
        raw = path.read_bytes()
        now = time.time()
        os.utime(path, (now, now))
      except OSError:
        return None
      try:
        return json.loads(raw.decode('utf-8'))
      except (UnicodeDecodeError, ValueError):
        try:
          path.unlink()
        except OSError:
          pass
        return None

  def put(self, key, entry):
    if not self.enabled:
      return
    try:
      raw = json.dumps(entry, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    except (TypeError, ValueError):
      return
    if len(raw) > self._max_bytes:
      return
    with self._lock:
      try:
        _ensure_private_dir(self._dir)
        tmp = self._dir / f'.tmp-{key[:12]}-{uuid.uuid4().hex}.json'
        fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
          os.write(fd, raw)
        finally:
          os.close(fd)
        os.replace(str(tmp), str(self._entry_path(key)))
        self._evict_locked()
      except OSError:
        pass

  def _evict_locked(self):
    entries = []
    total = 0
    try:
      for child in self._dir.iterdir():
        if not child.name.endswith('.json') or child.name.startswith('.'):
          continue
        try:
          st = child.stat()
        except OSError:
          continue
        entries.append((st.st_mtime, st.st_size, child))
        total += st.st_size
    except OSError:
      return
    if len(entries) <= self._max_entries and total <= self._max_bytes:
      return
    entries.sort(key=lambda item: item[0])
    count = len(entries)
    for _mtime, size, path in entries:
      if count <= self._max_entries and total <= self._max_bytes:
        break
      try:
        path.unlink()
        total -= size
        count -= 1
      except OSError:
        pass


# =============================================================================
# Sandboxed stdlib CDP session (dedicated process group, zero external network)
# =============================================================================

class _InspectTimeout(Exception):
  pass


class _InspectCdpError(Exception):
  pass


def _dup_above_four(fd):
  if fd > 4:
    return fd
  new_fd = fcntl.fcntl(fd, fcntl.F_DUPFD_CLOEXEC, 5)
  os.close(fd)
  return new_fd


def _chrome_launch_argv(chrome, profile_dir, width, height):
  # Note: NEVER pass --no-sandbox. Production Ubuntu 24.04 AppArmor grants userns
  # to google-chrome-stable so Chrome's real namespace sandbox runs intact.
  argv = [
    chrome,
    '--headless=new',
    '--disable-gpu',
    '--disable-dev-shm-usage',
    '--disable-extensions',
    '--disable-sync',
    '--disable-background-networking',
    '--disable-component-update',
    '--disable-default-apps',
    '--no-first-run',
    '--no-default-browser-check',
    '--mute-audio',
    '--hide-scrollbars',
    '--force-color-profile=srgb',
    '--password-store=basic',
    '--use-mock-keychain',
    '--proxy-server=http://127.0.0.1:1',
    '--proxy-bypass-list=<-loopback>',
    # WebRTC sends UDP that neither the proxy, the CSP, nor Fetch interception sees.
    '--webrtc-ip-handling-policy=disable_non_proxied_udp',
    '--force-webrtc-ip-handling-policy=disable_non_proxied_udp',
    '--js-flags=--max-old-space-size=256',
    f'--window-size={int(width)},{int(height)}',
    f'--user-data-dir={profile_dir}',
    '--remote-debugging-pipe',
  ]
  if sys.platform == 'darwin':
    argv.append('--disable-features=MacAppCodeSignClone')
  argv.append('about:blank')
  return argv


def _socket_fits(root, prefix=''):
  """Whether a run folder made in root is short enough for the socket below its TMPDIR."""
  if sys.platform == 'darwin':
    return True  # Chrome takes its temp folder from the system there, not from TMPDIR.
  return len(os.fsencode(f'{root}/{prefix}XXXXXXXX/t{CHROME_SOCKET_TAIL}')) <= MAX_SOCKET_PATH_BYTES


def _run_root(data_path):
  """Return (folder, name prefix) for the run folders, or None when every path is too long.

  They belong below the data path: a hardened service can write nowhere else.
  """
  root = os.path.abspath(Path(data_path) / RUN_DIR_NAME)
  if _socket_fits(root):
    return root, ''
  try:
    root = os.path.abspath(tempfile.gettempdir())
  except OSError:
    return None
  return (root, TEMP_RUN_PREFIX) if _socket_fits(root, TEMP_RUN_PREFIX) else None


def _new_run_dir(data_path):
  """Create the private folder of one Chrome process."""
  try:
    where = _run_root(data_path)
    if where is None:
      raise OSError(errno.ENAMETOOLONG, 'the data path is too long for the socket of Chrome')
    root, prefix = where
    if not prefix:
      _ensure_private_dir(root)
    return Path(tempfile.mkdtemp(prefix=prefix, dir=root))
  except OSError as exc:
    log.error('widget_inspect: no folder for Chrome below %s: %s', data_path, exc)
    raise _InspectCdpError('the server has no usable folder for Chrome') from None


def _remove_stale_runs(root, prefix=''):
  """A server that was killed during a render leaves its private run folder behind."""
  try:
    run_dirs = [d for d in Path(root).iterdir() if d.name.startswith(prefix)]
  except OSError:
    return
  for run_dir in run_dirs:
    try:
      if time.time() - run_dir.lstat().st_mtime > STALE_RUN_DIR_SEC and not run_dir.is_symlink():
        shutil.rmtree(str(run_dir), ignore_errors=True)
    except OSError:
      pass


def _sanitized_child_env(run_dir):
  env = {}
  for key in ('PATH', 'LANG', 'LC_ALL', 'LC_CTYPE', 'TZ', 'USER', 'LOGNAME',
              'LD_LIBRARY_PATH', 'FONTCONFIG_PATH', 'FONTCONFIG_FILE', 'DISPLAY', 'XAUTHORITY'):
    val = os.environ.get(key)
    if val:
      env[key] = val
  tmp_dir = _ensure_private_dir(run_dir / 't')
  home_dir = _ensure_private_dir(run_dir / 'home')
  xdg_cfg = _ensure_private_dir(run_dir / 'xdg_config')
  xdg_cache = _ensure_private_dir(run_dir / 'xdg_cache')
  env['HOME'] = str(home_dir)
  env['TMPDIR'] = str(tmp_dir)
  env['TEMP'] = str(tmp_dir)
  env['TMP'] = str(tmp_dir)
  env['XDG_CONFIG_HOME'] = str(xdg_cfg)
  env['XDG_CACHE_HOME'] = str(xdg_cache)
  return env


def _process_table(proc='/proc'):
  """Yield (pid, parent pid, private memory in bytes) for the processes on this machine."""
  if os.path.isdir(proc):
    page = os.sysconf('SC_PAGE_SIZE')
    for name in os.listdir(proc):
      if not name.isdigit():
        continue
      try:
        with open(f'{proc}/{name}/stat', 'rb') as f:
          parent = int(f.read().rpartition(b')')[2].split()[1])
        with open(f'{proc}/{name}/statm', 'rb') as f:
          resident, shared = f.read().split()[1:3]
      except (OSError, ValueError, IndexError):
        continue
      yield int(name), parent, max(0, int(resident) - int(shared)) * page
    return
  try:
    out = subprocess.run(['ps', '-axo', 'pid=,ppid=,rss='], capture_output=True, timeout=2).stdout
  except (OSError, subprocess.SubprocessError):
    return
  for line in out.splitlines():
    parts = line.split()
    if len(parts) == 3:
      yield int(parts[0]), int(parts[1]), int(parts[2]) * 1024


def _process_tree_memory(pid, table=None):
  """Private memory of a process and everything started below it."""
  children = {}
  memory = {}
  for child, parent, size in (_process_table() if table is None else table):
    children.setdefault(parent, []).append(child)
    memory[child] = size
  total = 0
  todo = [pid]
  seen = set()
  while todo:
    current = todo.pop()
    if current in seen:
      continue
    seen.add(current)
    total += memory.get(current, 0)
    todo.extend(children.get(current, ()))
  return total


class _SandboxedChromeSession:
  """One ephemeral headless Chrome process per inspection with inline CDP Fetch firewall."""

  def __init__(self, chrome_bin, data_path, *, width, height, timeout_sec,
               html_bytes, media_map):
    self._chrome_bin = chrome_bin
    self._run_dir = _new_run_dir(data_path)
    self._profile_dir = _ensure_private_dir(self._run_dir / 'p')
    self._width = int(width)
    self._height = int(height)
    self._timeout_sec = max(1.0, float(timeout_sec))
    self._deadline = time.monotonic() + self._timeout_sec
    self._html_b64 = base64.b64encode(html_bytes).decode('ascii')
    self._media_map = dict(media_map)
    self._pid = None
    self._write_fd = None
    self._read_fd = None
    self._err_fd = None
    self._buf = bytearray()
    self._scanned = 0
    self._next_id = 0
    self._session_id = None
    self._own_targets = set()
    self._context_id = None
    self._next_memory_check = 0.0
    self._start_memory = None
    self._timed_out = False
    self._closed = False
    self._kill_lock = threading.Lock()
    self._timer = None
    self._load_fired = False

  def __enter__(self):
    try:
      self._start()
    except BaseException as exc:
      self._log_failed_start(exc)
      self.close()
      raise
    return self

  def __exit__(self, exc_type, exc, tb):
    self.close()
    return False

  def _log_failed_start(self, exc):
    """Callers only hear that Chrome ended. Its own words go to our log; it has seen nothing of the widget yet."""
    try:
      lines = os.read(self._err_fd, 65536).decode('utf-8', 'replace').splitlines()
    except (OSError, TypeError):  # it wrote nothing, or was never started
      lines = []
    said = next((line for line in lines if 'FATAL' in line), lines[-1] if lines else '')
    log.error('widget_inspect: Chrome did not start: %s; it said %r', exc, said[:400])

  def _kill_process_group(self):
    with self._kill_lock:
      pid = self._pid
      if not pid:
        return
      try:
        os.killpg(pid, signal.SIGKILL)
      except ProcessLookupError:
        pass
      except PermissionError:
        try:
          os.kill(pid, signal.SIGKILL)
        except OSError:
          pass

  def _on_timeout(self):
    self._timed_out = True
    self._kill_process_group()

  def _remaining(self):
    left = self._deadline - time.monotonic()
    if left <= 0 or self._timed_out:
      self._timed_out = True
      self._kill_process_group()
      raise _InspectTimeout(f'widget inspection exceeded {self._timeout_sec:g}s timeout')
    return left

  def _start(self):
    argv = _chrome_launch_argv(self._chrome_bin, self._profile_dir, self._width, self._height)
    env = _sanitized_child_env(self._run_dir)
    p2c_r, p2c_w = os.pipe()
    c2p_r, c2p_w = os.pipe()
    err_r, err_w = os.pipe()
    try:
      p2c_r = _dup_above_four(p2c_r)
      c2p_w = _dup_above_four(c2p_w)
      err_w = _dup_above_four(err_w)
      # Nobody reads this once Chrome runs: when the pipe is full, what it writes is lost and it goes on.
      os.set_blocking(err_w, False)
      os.set_blocking(err_r, False)
      if hasattr(os, 'posix_spawnp'):
        actions = [
          (os.POSIX_SPAWN_OPEN, 0, os.devnull, os.O_RDONLY, 0),
          (os.POSIX_SPAWN_OPEN, 1, os.devnull, os.O_WRONLY, 0),
          (os.POSIX_SPAWN_DUP2, err_w, 2),
          (os.POSIX_SPAWN_DUP2, p2c_r, 3),
          (os.POSIX_SPAWN_DUP2, c2p_w, 4),
          (os.POSIX_SPAWN_CLOSE, p2c_r),
          (os.POSIX_SPAWN_CLOSE, c2p_w),
          (os.POSIX_SPAWN_CLOSE, err_w),
        ]
        self._pid = os.posix_spawnp(self._chrome_bin, argv, env, file_actions=actions, setsid=True)
      else:
        raise _InspectCdpError('POSIX pipe transport is unavailable on this platform')
    except BaseException:
      for fd in (p2c_r, p2c_w, c2p_r, c2p_w, err_r, err_w):
        try:
          os.close(fd)
        except OSError:
          pass
      raise
    os.close(p2c_r)
    os.close(c2p_w)
    os.close(err_w)
    os.set_blocking(c2p_r, False)
    self._write_fd = p2c_w
    self._read_fd = c2p_r
    self._err_fd = err_r

    self._timer = threading.Timer(self._timeout_sec, self._on_timeout)
    self._timer.daemon = True
    self._timer.start()

    # Create a clean page target and attach flattened session.
    self.send('Target.setDiscoverTargets', {'discover': True}, session=False)
    created = self.send('Target.createTarget', {'url': 'about:blank'}, session=False)
    target_id = created['targetId']
    attached = self.send('Target.attachToTarget', {'targetId': target_id, 'flatten': True}, session=False)
    self._session_id = attached['sessionId']
    self._start_memory = _process_tree_memory(self._pid)

  def _send_frame(self, method, params=None, *, session=True):
    self._remaining()
    self._next_id += 1
    cmd_id = self._next_id
    frame = {'id': cmd_id, 'method': method, 'params': params or {}}
    if session and self._session_id:
      frame['sessionId'] = self._session_id
    payload = json.dumps(frame, ensure_ascii=False, separators=(',', ':')).encode('utf-8') + b'\x00'
    view = memoryview(payload)
    written = 0
    while written < len(payload):
      self._remaining()
      try:
        n = os.write(self._write_fd, view[written:])
        if n <= 0:
          raise _InspectCdpError('Chrome CDP pipe closed during write')
        written += n
      except BlockingIOError:
        time.sleep(0.005)
      except OSError as exc:
        if self._timed_out:
          raise _InspectTimeout(f'widget inspection exceeded {self._timeout_sec:g}s timeout') from None
        raise _InspectCdpError(f'Chrome CDP write error: {exc}') from None
    return cmd_id

  def _handle_fetch_paused(self, params):
    req_id = params.get('requestId')
    req = params.get('request') or {}
    url = str(req.get('url') or '')
    if not req_id:
      return
    try:
      u = urlsplit(url)
    except ValueError:
      u = None
    if url == WIDGET_INSPECT_INDEX_URL:
      self._send_frame('Fetch.fulfillRequest', {
        'requestId': req_id,
        'responseCode': 200,
        'responseHeaders': [
          {'name': 'Content-Type', 'value': 'text/html; charset=utf-8'},
          {'name': 'Content-Security-Policy', 'value': WIDGET_INSPECT_CSP},
          {'name': 'X-Content-Type-Options', 'value': 'nosniff'},
          {'name': 'Cache-Control', 'value': 'no-store'},
        ],
        'body': self._html_b64,
      })
      return
    if (
      u is not None
      and u.scheme == 'https'
      and (u.hostname or '').lower() == 'widget.invalid'
      and u.port is None
      and _MEDIA_QUERY_RE.fullmatch(u.query or '')
    ):
      m = _MEDIA_PATH_RE.fullmatch(u.path or '')
      if m:
        aid = int(m.group(1))
        item = self._media_map.get(aid)
        if item is not None:
          mime, raw_b64 = item
          self._send_frame('Fetch.fulfillRequest', {
            'requestId': req_id,
            'responseCode': 200,
            'responseHeaders': [
              {'name': 'Content-Type', 'value': mime},
              {'name': 'X-Content-Type-Options', 'value': 'nosniff'},
              {'name': 'Cache-Control', 'value': 'private, no-store'},
            ],
            'body': raw_b64,
          })
          return
    self._send_frame('Fetch.failRequest', {
      'requestId': req_id,
      'errorReason': 'BlockedByClient',
    })

  def _handle_event(self, msg):
    method = msg.get('method')
    params = msg.get('params') or {}
    if method == 'Fetch.requestPaused':
      self._handle_fetch_paused(params)
    elif method == 'Page.loadEventFired':
      self._load_fired = True
    elif method == 'Page.javascriptDialogOpening':
      # alert(), confirm(), and prompt() hold the page until they are answered.
      self._send_frame('Page.handleJavaScriptDialog', {'accept': False})
    elif method == 'Target.targetCreated':
      info = params.get('targetInfo') or {}
      if info.get('type') != 'page':
        return
      if self._session_id is None:
        self._own_targets.add(info.get('targetId'))
      elif info.get('targetId') not in self._own_targets:
        # A new window has no request interception and puts the inspected page in the background.
        self._send_frame('Target.closeTarget', {'targetId': info.get('targetId')}, session=False)

  def _check_memory(self):
    now = time.monotonic()
    if self._start_memory is None or now < self._next_memory_check or not self._pid:
      return
    if _process_tree_memory(self._pid) - self._start_memory > MAX_CHROME_MEMORY_BYTES:
      self._kill_process_group()
      raise _InspectCdpError('the widget needs more memory than an inspection may use')
    self._next_memory_check = time.monotonic() + 0.1

  def _take_message(self):
    """Return one complete message or None, looking only at bytes that were not searched before."""
    while True:
      nul = self._buf.find(b'\x00', self._scanned)
      if nul == -1:
        self._scanned = len(self._buf)
        if self._scanned > MAX_CDP_MESSAGE_BYTES:
          self._kill_process_group()
          raise _InspectCdpError('the widget content is too large to inspect')
        return None
      raw = bytes(self._buf[:nul])
      del self._buf[:nul + 1]
      self._scanned = 0
      if raw:
        return json.loads(raw.decode('utf-8'))

  def _read_message(self):
    while True:
      msg = self._take_message()
      if msg is not None:
        return msg
      left = self._remaining()
      self._check_memory()
      with selectors.DefaultSelector() as sel:
        sel.register(self._read_fd, selectors.EVENT_READ)
        ready = sel.select(min(left, 0.1))
      if not ready:
        continue
      try:
        chunk = os.read(self._read_fd, 65536)
      except BlockingIOError:
        continue
      except OSError as exc:
        if self._timed_out:
          raise _InspectTimeout(f'widget inspection exceeded {self._timeout_sec:g}s timeout') from None
        raise _InspectCdpError(f'Chrome CDP read error: {exc}') from None
      if not chunk:
        if self._timed_out:
          raise _InspectTimeout(f'widget inspection exceeded {self._timeout_sec:g}s timeout') from None
        raise _InspectCdpError('Chrome CDP pipe closed unexpectedly')
      self._buf.extend(chunk)

  def send(self, method, params=None, *, session=True):
    cmd_id = self._send_frame(method, params, session=session)
    while True:
      msg = self._read_message()
      if 'id' in msg:
        if msg['id'] == cmd_id:
          if 'error' in msg:
            err = msg['error']
            raise _InspectCdpError(f"{method}: {err.get('message', err)}")
          return msg.get('result') or {}
        continue
      self._handle_event(msg)

  def wait_for_load(self, max_wait=8.0):
    end = min(self._deadline, time.monotonic() + max_wait)
    while not self._load_fired:
      if time.monotonic() >= end:
        break
      self._remaining()
      self._check_memory()
      with selectors.DefaultSelector() as sel:
        sel.register(self._read_fd, selectors.EVENT_READ)
        ready = sel.select(min(0.1, max(0.01, end - time.monotonic())))
      if not ready:
        continue
      try:
        chunk = os.read(self._read_fd, 65536)
      except BlockingIOError:
        continue
      except OSError:
        break
      if not chunk:
        if self._timed_out:
          raise _InspectTimeout(f'widget inspection exceeded {self._timeout_sec:g}s timeout')
        raise _InspectCdpError('Chrome exited before load completed')
      self._buf.extend(chunk)
      while True:
        msg = self._take_message()
        if msg is None:
          break
        if 'id' not in msg:
          self._handle_event(msg)

  def eval_js(self, expression, *, await_promise=True):
    """Evaluate in a world of our own: same document, but none of the names a page can replace."""
    if self._context_id is None:
      frame_id = self.send('Page.getFrameTree')['frameTree']['frame']['id']
      self._context_id = self.send('Page.createIsolatedWorld', {
        'frameId': frame_id,
        'worldName': 'lyra-inspect',
      })['executionContextId']
    res = self.send('Runtime.evaluate', {
      'expression': expression,
      'contextId': self._context_id,
      'returnByValue': True,
      'awaitPromise': bool(await_promise),
      'userGesture': True,
    })
    exc = res.get('exceptionDetails')
    if exc:
      desc = (exc.get('exception') or {}).get('description') or exc.get('text') or 'JS evaluation failed'
      raise _InspectCdpError(str(desc)[:400])
    return _well_formed((res.get('result') or {}).get('value'))

  def close(self):
    if self._closed:
      return
    self._closed = True
    if self._timer is not None:
      self._timer.cancel()
      self._timer = None
    self._kill_process_group()
    if self._pid:
      try:
        os.waitpid(self._pid, 0)
      except OSError:
        pass
    self._pid = None
    for fd in (self._write_fd, self._read_fd, self._err_fd):
      if fd is not None:
        try:
          os.close(fd)
        except OSError:
          pass
    self._write_fd = None
    self._read_fd = None
    self._err_fd = None
    shutil.rmtree(str(self._run_dir), ignore_errors=True)


# =============================================================================
# Read-only LyraWidget shim & DOM inspection JS
# =============================================================================

def _build_shim_js(*, state_payload, theme, width, height):
  tokens = _THEME_TOKENS.get(theme, _THEME_TOKENS['light'])
  cfg_json = json.dumps({
    'state': state_payload,
    'theme': theme,
    'tokens': tokens,
    'kitCss': _WIDGET_KIT_CSS,
    'width': int(width),
    'height': int(height),
    'origin': WIDGET_INSPECT_ORIGIN,
  }, ensure_ascii=False)
  return f"""
(() => {{
  const CFG = {cfg_json};
  for (let holder = window; holder && holder !== Object.prototype; holder = Object.getPrototypeOf(holder)) {{
    for (const name of Object.getOwnPropertyNames(holder)) {{
      if (!/^(?:webkit|moz)?RTC/i.test(name)) continue;
      try {{
        Object.defineProperty(window, name, {{ value: undefined, writable: false, configurable: false }});
      }} catch (_e) {{ /* already locked */ }}
    }}
  }}
  const deepClone = (v) => (v === undefined ? undefined : JSON.parse(JSON.stringify(v)));
  const mediaIds = new Set((CFG.state.media_ids || []).map((n) => Number(n)));
  const mediaList = deepClone(CFG.state.media || []);
  const viewport = Object.freeze({{
    mode: 'expanded',
    pointer: 'fine',
    capped: false,
    preview: false,
    width: CFG.width,
    height: CFG.height,
    availableHeight: CFG.height,
  }});
  const themeObj = Object.freeze({{ scheme: CFG.theme, tokens: Object.freeze(Object.assign({{}}, CFG.tokens)) }});

  const applyThemeAndKit = () => {{
    const root = document.documentElement;
    if (!root) return;
    root.dataset.theme = CFG.theme;
    root.dataset.mode = 'expanded';
    root.dataset.pointer = 'fine';
    root.style.colorScheme = CFG.theme;
    for (const [k, v] of Object.entries(CFG.tokens)) {{
      root.style.setProperty('--lw-' + k, v);
    }}
    root.style.setProperty('--lw-full-h', CFG.height + 'px');
    const head = document.head || root;
    if (head && !document.getElementById('__lw_inspect_kit__')) {{
      const st = document.createElement('style');
      st.id = '__lw_inspect_kit__';
      st.textContent = CFG.kitCss;
      head.insertBefore(st, head.firstChild);
    }}
  }};

  if (document.documentElement) applyThemeAndKit();
  document.addEventListener('DOMContentLoaded', applyThemeAndKit, {{ once: true }});

  const stateSubs = [];
  const themeSubs = [];
  const viewportSubs = [];
  let domReadyFired = false;

  const fireSub = (cb, arg) => {{
    try {{ cb(arg); }} catch (_e) {{ /* isolate author callback errors */ }}
  }};

  const scheduleOrRun = (cb, argFactory, bucket) => {{
    if (typeof cb !== 'function') return;
    bucket.push(cb);
    if (document.readyState === 'loading' && !domReadyFired) {{
      return;
    }}
    fireSub(cb, argFactory());
  }};

  document.addEventListener('DOMContentLoaded', () => {{
    domReadyFired = true;
    applyThemeAndKit();
    for (const cb of themeSubs.slice()) fireSub(cb, themeObj);
    for (const cb of viewportSubs.slice()) fireSub(cb, viewport);
    for (const cb of stateSubs.slice()) fireSub(cb, deepClone(CFG.state));
  }}, {{ once: true }});

  const mediaUrl = (id) => {{
    const n = Number(id);
    if (!Number.isSafeInteger(n) || n <= 0 || !mediaIds.has(n)) return null;
    return CFG.origin + '/media/' + n;
  }};

  const noopPromise = (val) => Promise.resolve(val);
  const roResult = () => Promise.resolve({{ ok: false, readOnly: true }});

  const api = {{
    version: 1,
    get theme() {{ return CFG.theme; }},
    get viewer() {{ return deepClone(CFG.state.viewer); }},
    get state() {{ return deepClone(CFG.state); }},
    get viewport() {{ return viewport; }},
    getState() {{ return deepClone(CFG.state); }},
    onInit(cb) {{ scheduleOrRun(cb, () => deepClone(CFG.state), stateSubs); }},
    onState(cb) {{ scheduleOrRun(cb, () => deepClone(CFG.state), stateSubs); }},
    onTheme(cb) {{ scheduleOrRun(cb, () => themeObj, themeSubs); }},
    onViewport(cb) {{ scheduleOrRun(cb, () => viewport, viewportSubs); }},
    onRestore(_cb) {{}},
    mediaUrl,
    setState() {{ return roResult(); }},
    action() {{ return roResult(); }},
    act() {{ return roResult(); }},
    ready() {{}},
    resize() {{}},
    expand() {{}},
    saveLocal() {{}},
    announce() {{}},
    captureKeys() {{ return false; }},
    open() {{ return noopPromise(undefined); }},
    watch() {{ return () => {{}}; }},
    readPublic() {{ return noopPromise(null); }},
    island: Object.freeze({{
      set() {{ return noopPromise({{ on: false }}); }},
      clear() {{ return noopPromise({{ on: false }}); }},
    }}),
    records: Object.freeze({{
      list() {{ return noopPromise({{ records: [], next_cursor: null, records_rev: 0, topics: [], can: {{ create: false, moderate: false }} }}); }},
      get() {{ return noopPromise(null); }},
      search() {{ return noopPromise({{ records: [], next_cursor: null, records_rev: 0 }}); }},
      inbox() {{ return noopPromise({{ unread_count: 0, items: [], next_cursor: null, has_more: false }}); }},
      create() {{ return roResult(); }},
      edit() {{ return roResult(); }},
      remove() {{ return roResult(); }},
      moderate() {{ return roResult(); }},
      markRead() {{ return roResult(); }},
      markInboxRead() {{ return roResult(); }},
      export() {{ return roResult(); }},
      onChange() {{ return () => {{}}; }},
    }}),
    react() {{ return roResult(); }},
    storage: Object.freeze({{
      get() {{ return noopPromise(null); }},
      set() {{ return noopPromise(undefined); }},
      remove() {{ return noopPromise(undefined); }},
      clear() {{ return noopPromise(undefined); }},
      keys() {{ return noopPromise([]); }},
    }}),
    chat: Object.freeze({{
      list() {{ return noopPromise({{ messages: [] }}); }},
      send() {{ return roResult(); }},
      onMessage() {{}},
      onChat() {{}},
    }}),
    avatars: Object.freeze({{
      get() {{ return noopPromise({{}}); }},
      url() {{ return null; }},
      onChange() {{}},
    }}),
    audio: Object.freeze({{
      present() {{ return noopPromise(undefined); }},
      play() {{ return noopPromise(undefined); }},
      pause() {{ return noopPromise(undefined); }},
      seek() {{ return noopPromise(undefined); }},
      onChange() {{ return () => {{}}; }},
    }}),
    media: Object.freeze({{
      list() {{ return noopPromise(deepClone(mediaList)); }},
      url(id) {{ return mediaUrl(id); }},
      get(id) {{ return noopPromise(mediaUrl(id)); }},
      revoke() {{}},
      open() {{ return noopPromise(undefined); }},
    }}),
    features: Object.freeze({{
      media: true, records: false, open: false, storage: false, island: false,
      watch: false, chat: false, avatars: false, audio: false, files: false,
    }}),
  }};

  Object.defineProperty(window, 'LyraWidget', {{
    value: Object.freeze(api),
    writable: false,
    configurable: false,
    enumerable: true,
  }});
}})();
"""


_DOM_INSPECT_HELPER_JS = r"""
(() => {
  if (window.__lwInspectHelper) return true;

  const cleanText = (s, maxLen = 240) => {
    const t = String(s || '').replace(/\s+/g, ' ').trim();
    return t.length > maxLen ? t.slice(0, maxLen - 1) + '…' : t;
  };

  const isVisible = (el) => {
    if (!el || el.nodeType !== 1) return false;
    if (el.hidden || el.getAttribute('aria-hidden') === 'true') return false;
    const cs = getComputedStyle(el);
    if (!cs || cs.display === 'none' || cs.visibility === 'hidden' || parseFloat(cs.opacity) === 0) return false;
    const r = el.getBoundingClientRect();
    return r.width > 0 && r.height > 0;
  };

  const waitSettle = async () => {
    await new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)));
    const imgs = Array.from(document.images || []).filter((img) => isVisible(img) && img.src);
    await Promise.all(imgs.map((img) => {
      if (img.complete) return Promise.resolve();
      return new Promise((res) => {
        const done = () => res();
        img.addEventListener('load', done, { once: true });
        img.addEventListener('error', done, { once: true });
        setTimeout(done, 1200);
      });
    }));
    await new Promise((r) => requestAnimationFrame(r));
  };

  const isCitationEl = (el) => {
    if (!el || el.nodeType !== 1) return false;
    if (el.matches('.cite-ref, [data-cite], .citation, .footnote-ref')) return true;
    if (el.closest('sup, .cite-ref, [data-cite]')) return true;
    return false;
  };

  const discoverTabElements = () => {
    const seen = new Set();
    const out = [];
    const add = (el) => {
      if (!el || seen.has(el) || isCitationEl(el)) return;
      if (el.disabled || el.getAttribute('aria-disabled') === 'true') return;
      if (!isVisible(el)) return;
      const role = (el.getAttribute('role') || '').toLowerCase();
      if (role === 'tabpanel') return;
      seen.add(el);
      out.push(el);
    };

    document.querySelectorAll('[role="tab"]').forEach(add);
    if (!out.length) {
      document.querySelectorAll('button[data-tab], a[data-tab], [data-tab][tabindex], .tabs [data-tab], nav [data-tab]').forEach(add);
    }
    if (!out.length) {
      document.querySelectorAll('.tab-btn, .nav-tab, .tabs > button, .tab-bar > button, [role="tablist"] > button').forEach(add);
    }
    return out.slice(0, 24);
  };

  const tabMetaList = () => {
    const els = discoverTabElements();
    if (!els.length) {
      return [{
        el: null,
        tab_id: 'main',
        label: cleanText(document.title || 'Main', 120) || 'Main',
        active: true,
      }];
    }
    const usedIds = new Set();
    return els.map((el, idx) => {
      let baseId = (
        el.getAttribute('data-tab')
        || el.getAttribute('aria-controls')
        || el.id
        || ('tab-' + (idx + 1))
      ).trim().slice(0, 120);
      if (!baseId) baseId = 'tab-' + (idx + 1);
      let tabId = baseId;
      let n = 2;
      while (usedIds.has(tabId)) {
        tabId = baseId + '-' + (n++);
      }
      usedIds.add(tabId);
      const active = (
        el.getAttribute('aria-selected') === 'true'
        || el.classList.contains('active')
        || el.classList.contains('is-active')
        || el.getAttribute('aria-current') === 'page'
        || el.getAttribute('aria-pressed') === 'true'
      );
      return {
        el,
        tab_id: tabId,
        label: cleanText(el.innerText || el.textContent || tabId, 120) || tabId,
        active,
      };
    });
  };

  const findTabEntry = (tabs, query) => {
    if (!query) return tabs.find((t) => t.active) || tabs[0];
    const q = String(query).trim().toLowerCase();
    return (
      tabs.find((t) => t.tab_id.toLowerCase() === q)
      || tabs.find((t) => t.label.toLowerCase() === q)
      || tabs.find((t) => t.label.toLowerCase().includes(q))
      || null
    );
  };

  const activateTab = async (entry) => {
    if (entry && entry.el) {
      entry.el.click();
      await waitSettle();
    }
  };

  const discoverSubControls = (tabEls) => {
    const tabSet = new Set(tabEls.filter(Boolean));
    const candidates = document.querySelectorAll(
      'button, [role="button"], [role="radio"], .lw-pill, [data-mode], [data-view], [data-series], [data-toggle], [data-control]'
    );
    const seenLabels = new Set();
    const out = [];
    for (const el of candidates) {
      if (tabSet.has(el) || isCitationEl(el) || !isVisible(el)) continue;
      if (el.disabled || el.getAttribute('aria-disabled') === 'true') continue;
      if (el.closest('[role="tablist"], .tabs, .tab-bar') && el.tagName === 'BUTTON') {
        if (tabSet.has(el)) continue;
      }
      const label = cleanText(el.innerText || el.textContent || el.getAttribute('aria-label') || '', 80);
      if (!label) continue;
      const key = label.toLowerCase();
      if (seenLabels.has(key)) continue;
      seenLabels.add(key);
      out.push({ el, label });
      if (out.length >= 24) break;
    }
    return out;
  };

  const clickSubControl = async (tabEls, query) => {
    if (!query) return null;
    const q = String(query).trim().toLowerCase();
    const controls = discoverSubControls(tabEls);
    const hit = (
      controls.find((c) => c.label.toLowerCase() === q)
      || controls.find((c) => (
        (c.el.getAttribute('data-control') || c.el.getAttribute('data-mode') || c.el.getAttribute('data-view') || c.el.id || '')
          .trim().toLowerCase() === q
      ))
      || controls.find((c) => c.label.toLowerCase().includes(q))
    );
    if (!hit) return { found: false, available: controls.map((c) => c.label) };
    hit.el.click();
    await waitSettle();
    return { found: true, label: hit.label };
  };

  const isDecorativeGraphic = (el) => {
    const tag = el.tagName.toLowerCase();
    const r = el.getBoundingClientRect();
    if (tag === 'table') return r.width < 20 || r.height < 16;
    if (r.width < 20 || r.height < 20) return true;
    if (tag === 'svg' && Math.max(r.width, r.height) <= 32 && el.closest('button, a, [role="tab"], .icon')) {
      return true;
    }
    return false;
  };

  const findCardForFigure = (el) => {
    const preferred = el.closest('figure, .figure, .fig-card, .chart-card, .figure-card, .panel-card, .card');
    if (preferred && isVisible(preferred)) {
      const figsInside = preferred.querySelectorAll('svg, canvas, img, table');
      let bigCount = 0;
      for (const f of figsInside) {
        if (isVisible(f) && !isDecorativeGraphic(f) && f.parentElement.closest('svg, table') === null) {
          bigCount += 1;
        }
      }
      if (bigCount <= 2) return preferred;
    }
    const sec = el.closest('section, article, .panel');
    if (sec && isVisible(sec)) {
      const r = sec.getBoundingClientRect();
      if (r.height <= 1400) {
        const figsInside = Array.from(sec.querySelectorAll('svg, canvas, img, table')).filter((f) => isVisible(f) && !isDecorativeGraphic(f));
        if (figsInside.length === 1) return sec;
      }
    }
    return el;
  };

  const extractCardText = (el, card) => {
    const headings = [];
    const captions = [];
    const legends = [];
    const pushUniq = (arr, txt, cap) => {
      const c = cleanText(txt, 320);
      if (c && !arr.includes(c) && arr.length < cap) arr.push(c);
    };

    if (el.tagName.toLowerCase() === 'table') {
      const cap = el.querySelector('caption');
      if (cap) pushUniq(headings, cap.innerText || cap.textContent, 4);
    }

    const scope = card && card !== el ? card : el.parentElement;
    if (scope) {
      scope.querySelectorAll('h1, h2, h3, h4, h5, h6, .fig-title, .chart-title, .card-title, .figure-title, .title').forEach((h) => {
        if (isVisible(h)) pushUniq(headings, h.innerText || h.textContent, 4);
      });
      scope.querySelectorAll('figcaption, .caption, .fig-caption, .figure-caption, .fig-note, .chart-note, .subtitle').forEach((c) => {
        if (isVisible(c)) pushUniq(captions, c.innerText || c.textContent, 4);
      });
      scope.querySelectorAll('.legend, [class*="legend"], .chart-key, .fig-legend').forEach((lg) => {
        if (!isVisible(lg)) return;
        const items = lg.querySelectorAll('li, span, .legend-item, [class*="legend-item"]');
        if (items.length) {
          items.forEach((it) => pushUniq(legends, it.innerText || it.textContent, 16));
        } else {
          pushUniq(legends, lg.innerText || lg.textContent, 16);
        }
      });
    }

    if (el.tagName.toLowerCase() === 'svg') {
      el.querySelectorAll('title').forEach((t) => pushUniq(headings, t.textContent, 4));
      el.querySelectorAll('desc').forEach((d) => pushUniq(captions, d.textContent, 4));
      el.querySelectorAll('g[class*="legend"] text, g[id*="legend"] text').forEach((t) => pushUniq(legends, t.textContent, 16));
    }

    if (!headings.length && el.previousElementSibling) {
      const prev = el.previousElementSibling;
      if (/^H[1-6]$/.test(prev.tagName) && isVisible(prev)) {
        pushUniq(headings, prev.innerText || prev.textContent, 4);
      }
    }
    if (!captions.length && el.nextElementSibling) {
      const nxt = el.nextElementSibling;
      if (nxt.matches('figcaption, .caption, .fig-caption, p') && isVisible(nxt)) {
        pushUniq(captions, nxt.innerText || nxt.textContent, 2);
      }
    }
    return { headings, captions, legends };
  };

  const discoverFiguresInCurrentView = (tabId) => {
    const raw = Array.from(document.querySelectorAll('svg, canvas, img, table'));
    const kept = [];
    for (const el of raw) {
      if (!isVisible(el) || isDecorativeGraphic(el)) continue;
      const tag = el.tagName.toLowerCase();
      if (tag === 'svg' && el.parentElement && el.parentElement.closest('svg')) continue;
      if (tag === 'table' && el.parentElement && el.parentElement.closest('table')) continue;
      kept.push(el);
      if (kept.length >= 100) break;
    }
    return kept.map((el, i) => {
      const idx = i + 1;
      const kind = el.tagName.toLowerCase();
      const r = el.getBoundingClientRect();
      const card = findCardForFigure(el);
      const textMeta = extractCardText(el, card);
      return {
        el,
        card,
        meta: {
          figure_id: tabId + ':fig-' + idx,
          tab_id: tabId,
          index: idx,
          kind,
          dom_id: cleanText(el.id, 240) || null,
          width: Math.round(r.width),
          height: Math.round(r.height),
          viewBox: kind === 'svg' ? (cleanText(el.getAttribute('viewBox'), 120) || null) : null,
          headings: textMeta.headings,
          captions: textMeta.captions,
          legends: textMeta.legends,
        },
      };
    });
  };

  const extractCssVars = () => {
    const names = new Set();
    const root = document.documentElement;
    if (root && root.style) {
      for (let i = 0; i < root.style.length; i++) {
        const p = root.style[i];
        if (p && p.startsWith('--')) names.add(p);
      }
    }
    for (const sheet of Array.from(document.styleSheets || [])) {
      let rules;
      try { rules = sheet.cssRules; } catch (_e) { continue; }
      for (const rule of Array.from(rules || [])) {
        if (!rule.style) continue;
        const sel = rule.selectorText || '';
        if (sel.includes(':root') || sel.includes('html') || sel.includes('data-theme')) {
          for (let i = 0; i < rule.style.length; i++) {
            const p = rule.style[i];
            if (p && p.startsWith('--')) names.add(p);
          }
        }
      }
    }
    const cs = getComputedStyle(document.documentElement);
    const authorVars = {};
    const lwVars = {};
    for (const name of Array.from(names).sort()) {
      const val = cs.getPropertyValue(name).trim();
      if (!val || val.length > 400 || name.length > 120) continue;
      if (name.startsWith('--lw-')) lwVars[name] = val;
      else authorVars[name] = val;
    }
    const merged = {};
    let count = 0;
    for (const [k, v] of Object.entries(authorVars)) {
      if (count >= 96) break;
      merged[k] = v;
      count += 1;
    }
    for (const [k, v] of Object.entries(lwVars)) {
      if (count >= 128) break;
      merged[k] = v;
      count += 1;
    }
    return merged;
  };

  const visibleText = () => {
    const raw = (document.body && (document.body.innerText || document.body.textContent)) || '';
    return raw.slice(0, 1048576).replace(/\r\n/g, '\n').replace(/[ \t]+\n/g, '\n').replace(/\n{3,}/g, '\n\n').trim();
  };

  const elementClip = (el) => {
    if (typeof el.scrollIntoView === 'function') {
      el.scrollIntoView({ block: 'nearest', inline: 'nearest' });
    }
    const r = el.getBoundingClientRect();
    const pad = 8;
    const docW = Math.max(document.documentElement.scrollWidth, document.documentElement.clientWidth, 1);
    const docH = Math.max(document.documentElement.scrollHeight, document.documentElement.clientHeight, 1);
    const x = Math.max(0, Math.floor(r.left + window.scrollX - pad));
    const y = Math.max(0, Math.floor(r.top + window.scrollY - pad));
    const right = Math.min(docW, Math.ceil(r.right + window.scrollX + pad));
    const bottom = Math.min(docH, Math.ceil(r.bottom + window.scrollY + pad));
    return {
      x,
      y,
      width: Math.max(1, right - x),
      height: Math.max(1, bottom - y),
      docWidth: Math.round(docW),
      docHeight: Math.round(docH),
    };
  };

  window.__lwInspectHelper = {
    async outline(opts) {
      await waitSettle();
      const tabs = tabMetaList();
      const tabEls = tabs.map((t) => t.el);
      const requested = opts && opts.tab ? findTabEntry(tabs, opts.tab) : null;
      if (opts && opts.tab && !requested) {
        return { error: 'tab_not_found', available_tabs: tabs.map((t) => ({ tab_id: t.tab_id, label: t.label })) };
      }
      const visit = requested ? [requested] : tabs;
      const tabOut = [];
      const figuresOut = [];
      const textSections = [];
      for (const entry of visit) {
        await activateTab(entry);
        const subControls = discoverSubControls(tabEls).map((c) => c.label);
        const figs = discoverFiguresInCurrentView(entry.tab_id);
        tabOut.push({
          tab_id: entry.tab_id,
          label: entry.label,
          active: entry.active,
          figure_count: figs.length,
          sub_controls: subControls,
        });
        for (const f of figs) figuresOut.push(f.meta);
        const txt = visibleText();
        if (txt) {
          textSections.push(visit.length > 1 ? ('## ' + entry.label + '\n' + txt) : txt);
        }
      }
      return {
        page_title: cleanText(document.title || '', 160),
        tabs: tabOut,
        figures: figuresOut,
        css_vars: extractCssVars(),
        text: textSections.join('\n\n'),
      };
    },

    async locateFigure(opts) {
      await waitSettle();
      const tabs = tabMetaList();
      const tabEls = tabs.map((t) => t.el);
      let targetTabQuery = opts.tab || null;
      let targetIndex = opts.figure_index || null;
      const figId = opts.figure_id || null;
      if (figId && !targetTabQuery && figId.includes(':fig-')) {
        const parts = figId.split(':fig-');
        if (parts.length === 2 && /^\d+$/.test(parts[1])) {
          targetTabQuery = parts[0];
          if (!targetIndex) targetIndex = parseInt(parts[1], 10);
        }
      }

      const tryInTab = async (entry) => {
        await activateTab(entry);
        let subRes = null;
        if (opts.sub_control) {
          subRes = await clickSubControl(tabEls, opts.sub_control);
          if (!subRes.found) {
            return { error: 'sub_control_not_found', available_sub_controls: subRes.available };
          }
        }
        const figs = discoverFiguresInCurrentView(entry.tab_id);
        let hit = null;
        if (figId) {
          hit = figs.find((f) => f.meta.figure_id === figId || (f.meta.dom_id && f.meta.dom_id === figId)) || null;
        }
        if (!hit && targetIndex != null) {
          hit = figs.find((f) => f.meta.index === targetIndex) || null;
        }
        if (!hit && !figId && targetIndex == null && figs.length) {
          hit = figs[0];
        }
        if (!hit) return null;
        const captureEl = opts.include_card && hit.card ? hit.card : hit.el;
        const clip = elementClip(captureEl);
        let svgMarkup = null;
        let svgChars = 0;
        if (hit.meta.kind === 'svg') {
          svgMarkup = new XMLSerializer().serializeToString(hit.el);
          svgChars = svgMarkup.length;
          svgMarkup = svgMarkup.slice(0, opts.max_svg_chars);
        }
        return {
          found: true,
          page_title: cleanText(document.title || '', 160),
          active_tab: entry.tab_id,
          sub_control_applied: subRes ? subRes.label : null,
          figure: hit.meta,
          clip,
          svg_markup: svgMarkup,
          svg_chars: svgChars,
          css_vars: extractCssVars(),
        };
      };

      if (targetTabQuery) {
        const entry = findTabEntry(tabs, targetTabQuery);
        if (!entry) {
          return { error: 'tab_not_found', available_tabs: tabs.map((t) => ({ tab_id: t.tab_id, label: t.label })) };
        }
        const res = await tryInTab(entry);
        return res || { error: 'figure_not_found' };
      }

      // If figure_id is a dom_id (not tab-prefixed), search active tab first, then all tabs.
      const ordered = [];
      const active = tabs.find((t) => t.active) || tabs[0];
      if (active) ordered.push(active);
      for (const t of tabs) {
        if (t !== active) ordered.push(t);
      }
      for (const entry of ordered) {
        const res = await tryInTab(entry);
        if (res && res.error) return res;
        if (res && res.found) return res;
        if (!figId) break;
      }
      return { error: 'figure_not_found' };
    },

    async prepareSnapshot(opts) {
      await waitSettle();
      const tabs = tabMetaList();
      const tabEls = tabs.map((t) => t.el);
      let entry = findTabEntry(tabs, opts.tab || null);
      if (opts.tab && !entry) {
        return { error: 'tab_not_found', available_tabs: tabs.map((t) => ({ tab_id: t.tab_id, label: t.label })) };
      }
      if (!entry) entry = tabs[0];
      await activateTab(entry);
      let subRes = null;
      if (opts.sub_control) {
        subRes = await clickSubControl(tabEls, opts.sub_control);
        if (!subRes.found) {
          return { error: 'sub_control_not_found', available_sub_controls: subRes.available };
        }
      }
      window.scrollTo(0, 0);
      await waitSettle();
      const figs = discoverFiguresInCurrentView(entry.tab_id).map((f) => f.meta);
      const docW = Math.max(document.documentElement.scrollWidth, document.documentElement.clientWidth, 1);
      const docH = Math.max(document.documentElement.scrollHeight, document.documentElement.clientHeight, 1);
      return {
        page_title: cleanText(document.title || '', 160),
        active_tab: entry.tab_id,
        active_tab_label: entry.label,
        sub_control_applied: subRes ? subRes.label : null,
        figures: figs,
        css_vars: extractCssVars(),
        text: visibleText(),
        docWidth: Math.round(docW),
        docHeight: Math.round(docH),
      };
    },
  };
  return true;
})();
"""


# =============================================================================
# Image capture & inline size enforcement (optional Pillow + native Chrome WebP)
# =============================================================================

def _try_pillow_compress(png_bytes, inline_cap):
  try:
    from PIL import Image
  except ImportError:
    return None
  try:
    img = Image.open(io.BytesIO(png_bytes))
    for quality in (85, 72, 58, 45):
      buf = io.BytesIO()
      img.save(buf, format='WEBP', quality=quality, method=4)
      raw = buf.getvalue()
      if len(raw) <= inline_cap:
        return raw, 'image/webp', 1.0
    # Downscale progressively if still above inline_cap.
    w, h = img.size
    for factor in (0.75, 0.5, 0.35):
      nw, nh = max(1, int(w * factor)), max(1, int(h * factor))
      resized = img.resize((nw, nh), Image.LANCZOS)
      buf = io.BytesIO()
      resized.save(buf, format='WEBP', quality=65, method=4)
      raw = buf.getvalue()
      if len(raw) <= inline_cap:
        return raw, 'image/webp', factor
  except Exception:
    return None
  return None


def _capture_bounded_image(cdp, clip, inline_cap):
  """Capture crisp 2x DPR PNG, gracefully stepping to WebP/lower scale to stay <= inline_cap."""
  base_clip = {
    'x': max(0, float(clip['x'])),
    'y': max(0, float(clip['y'])),
    'width': max(1, min(float(clip['width']), float(MAX_CAPTURE_WIDTH))),
    'height': max(1, min(float(clip['height']), float(MAX_CAPTURE_HEIGHT))),
  }
  shrink = min(1.0, (MAX_CAPTURE_PIXELS / (base_clip['width'] * base_clip['height'])) ** 0.5)
  attempts = (
    ('png', None, 2.0),
    ('webp', 85, 2.0),
    ('webp', 70, 2.0),
    ('webp', 75, 1.5),
    ('webp', 70, 1.0),
    ('webp', 50, 1.0),
  )
  first_png = None
  for idx, (fmt, quality, scale) in enumerate(attempts):
    scale = round(scale * shrink, 3)
    # The page already renders at DEVICE_SCALE, and Chrome multiplies the clip scale on top of it.
    params = {
      'format': fmt,
      'clip': dict(base_clip, scale=scale / DEVICE_SCALE),
      'captureBeyondViewport': True,
      'fromSurface': True,
    }
    if quality is not None:
      params['quality'] = quality
    res = cdp.send('Page.captureScreenshot', params)
    raw = base64.b64decode(res['data'])
    mime = 'image/png' if fmt == 'png' else 'image/webp'
    if len(raw) <= inline_cap:
      return raw, mime, scale
    if idx == 0:
      first_png = raw
      compressed = _try_pillow_compress(first_png, inline_cap)
      if compressed is not None:
        return compressed[0], compressed[1], round(scale * compressed[2], 3)
  raise ApiError(413, 'image_too_large', f'captured widget image exceeds the {inline_cap} byte inline limit')


def _inspect_with_chrome(chrome_bin, data_path, snapshot, params, *, timeout_sec, inline_cap):
  width = params['width']
  height = DEFAULT_VIEWPORT_HEIGHT
  theme = params['theme']
  state_payload = {
    'rev': snapshot['rev'],
    'ended': snapshot['ended'],
    'mode': snapshot['mode'],
    'title': snapshot['title'],
    'public': snapshot['public'],
    'private': snapshot['private'],
    'viewer': snapshot['viewer'],
    'media': snapshot['media'],
    'media_ids': snapshot['media_ids'],
    'theme': theme,
  }
  shim_js = _build_shim_js(state_payload=state_payload, theme=theme, width=width, height=height)

  try:
    with _SandboxedChromeSession(
      chrome_bin,
      data_path,
      width=width,
      height=height,
      timeout_sec=timeout_sec,
      html_bytes=snapshot['html'].encode('utf-8'),
      media_map=snapshot['media_bytes_b64'],
    ) as cdp:
      cdp.send('Emulation.setDeviceMetricsOverride', {
        'width': width,
        'height': height,
        'deviceScaleFactor': DEVICE_SCALE,
        'mobile': False,
      })
      cdp.send('Emulation.setEmulatedMedia', {
        'features': [{'name': 'prefers-color-scheme', 'value': theme}],
      })
      cdp.send('Network.enable')
      cdp.send('Network.setCacheDisabled', {'cacheDisabled': True})
      cdp.send('Page.enable')
      cdp.send('Page.addScriptToEvaluateOnNewDocument', {'source': shim_js})
      cdp.send('Fetch.enable', {'patterns': [{'urlPattern': '*'}]})
      cdp.send('Page.navigate', {'url': WIDGET_INSPECT_INDEX_URL})
      cdp.wait_for_load()
      cdp.eval_js(_DOM_INSPECT_HELPER_JS, await_promise=False)

      op = params['op']
      base_meta = {
        'title': snapshot['title'],
        'message_id': snapshot['message_id'],
        'rev': snapshot['rev'],
        'bundle_sha256': snapshot['bundle_sha256'],
        'renderer': 'chrome',
        'theme': theme,
        'viewport': {'width': width, 'height': height},
        'op': op,
      }

      if op == 'outline':
        raw = cdp.eval_js(
          f'window.__lwInspectHelper.outline({json.dumps({"tab": params["tab"]}, ensure_ascii=False)})'
        )
        if not isinstance(raw, dict):
          raise _InspectCdpError('unexpected outline result')
        if raw.get('error') == 'tab_not_found':
          raise ApiError(404, 'tab_not_found', 'requested tab was not found',
                         available_tabs=raw.get('available_tabs') or [])
        text_limit = min(params['max_bytes'], MAX_OUTLINE_BYTES)
        text, truncated, total_text_bytes = _truncate_utf8(raw.get('text') or '', text_limit)
        meta = dict(base_meta)
        if not meta['title'] and raw.get('page_title'):
          meta['title'] = raw['page_title']
        meta.update({
          'tabs': raw.get('tabs') or [],
          'figures': raw.get('figures') or [],
          'css_vars': raw.get('css_vars') or {},
          'text': text,
          'text_bytes': len(text.encode('utf-8')),
          'text_truncated': truncated,
        })
        if truncated:
          meta['total_text_bytes'] = total_text_bytes
        return {'meta': meta, 'svg': None, 'image_bytes': None, 'image_mime': None}

      if op == 'figure':
        opts = {
          'tab': params['tab'],
          'sub_control': params['sub_control'],
          'figure_id': params['figure_id'],
          'figure_index': params['figure_index'],
          'include_card': params['include_card'],
          'max_svg_chars': MAX_SVG_SOURCE_CHARS,
        }
        loc = cdp.eval_js(f'window.__lwInspectHelper.locateFigure({json.dumps(opts, ensure_ascii=False)})')
        if not isinstance(loc, dict):
          raise _InspectCdpError('unexpected figure result')
        err = loc.get('error')
        if err == 'tab_not_found':
          raise ApiError(404, 'tab_not_found', 'requested tab was not found',
                         available_tabs=loc.get('available_tabs') or [])
        if err == 'sub_control_not_found':
          raise ApiError(404, 'sub_control_not_found', 'requested sub_control was not found',
                         available_sub_controls=loc.get('available_sub_controls') or [])
        if err == 'figure_not_found' or not loc.get('found'):
          raise ApiError(404, 'figure_not_found', 'requested figure was not found')

        fig = loc['figure']
        fmt = params['format']
        kind = fig['kind']
        if fmt == 'svg' and kind != 'svg':
          raise ApiError(422, 'figure_not_svg', f'figure {fig["figure_id"]} is {kind}, not svg')

        meta = dict(base_meta)
        if not meta['title'] and loc.get('page_title'):
          meta['title'] = loc['page_title']
        meta.update({
          'active_tab': loc.get('active_tab'),
          'sub_control': loc.get('sub_control_applied'),
          'figure': fig,
          'headings': fig.get('headings') or [],
          'captions': fig.get('captions') or [],
          'legends': fig.get('legends') or [],
          'css_vars': loc.get('css_vars') or {},
        })

        want_svg = (kind == 'svg' and fmt in ('auto', 'svg'))
        if want_svg:
          too_long = fmt == 'auto' and loc['svg_chars'] > MAX_SVG_SOURCE_CHARS
          svg_clean = '' if too_long else sanitize_svg(loc.get('svg_markup') or '')
          svg_raw_len = len(svg_clean.encode('utf-8'))
          if not too_long and (svg_raw_len <= params['max_bytes'] or fmt == 'svg'):
            svg_text, truncated, total_bytes = _truncate_utf8(svg_clean, params['max_bytes'])
            meta.update({
              'format': 'svg',
              'svg_bytes': len(svg_text.encode('utf-8')),
              'truncated': truncated,
            })
            if truncated:
              meta['total_svg_bytes'] = total_bytes
            return {'meta': meta, 'svg': svg_text, 'image_bytes': None, 'image_mime': None}
          # format == 'auto' and SVG exceeds max_bytes -> fall back to crisp image capture.
          meta['svg_fallback_reason'] = 'svg_exceeds_max_bytes'

        img_bytes, img_mime, scale = _capture_bounded_image(cdp, loc['clip'], inline_cap)
        meta.update({
          'format': 'image',
          'include_card': params['include_card'],
          'image_mime': img_mime,
          'image_bytes': len(img_bytes),
          'scale': scale,
          'clip': {
            'width': int(min(loc['clip']['width'], MAX_CAPTURE_WIDTH)),
            'height': int(min(loc['clip']['height'], MAX_CAPTURE_HEIGHT)),
          },
        })
        return {'meta': meta, 'svg': None, 'image_bytes': img_bytes, 'image_mime': img_mime}

      # op == 'snapshot'
      opts = {
        'tab': params['tab'],
        'sub_control': params['sub_control'],
        'full_page': params['full_page'],
      }
      prep = cdp.eval_js(f'window.__lwInspectHelper.prepareSnapshot({json.dumps(opts, ensure_ascii=False)})')
      if not isinstance(prep, dict):
        raise _InspectCdpError('unexpected snapshot result')
      err = prep.get('error')
      if err == 'tab_not_found':
        raise ApiError(404, 'tab_not_found', 'requested tab was not found',
                       available_tabs=prep.get('available_tabs') or [])
      if err == 'sub_control_not_found':
        raise ApiError(404, 'sub_control_not_found', 'requested sub_control was not found',
                       available_sub_controls=prep.get('available_sub_controls') or [])

      doc_h = max(height, int(prep.get('docHeight') or height))
      target_h = min(doc_h, MAX_CAPTURE_HEIGHT) if params['full_page'] else height
      clip = {'x': 0, 'y': 0, 'width': width, 'height': target_h}
      img_bytes, img_mime, scale = _capture_bounded_image(cdp, clip, inline_cap)
      text_limit = min(params['max_bytes'], MAX_OUTLINE_BYTES)
      text, truncated, total_text_bytes = _truncate_utf8(prep.get('text') or '', text_limit)
      meta = dict(base_meta)
      if not meta['title'] and prep.get('page_title'):
        meta['title'] = prep['page_title']
      meta.update({
        'format': 'image',
        'full_page': params['full_page'],
        'clipped_height': bool(params['full_page'] and doc_h > MAX_CAPTURE_HEIGHT),
        'active_tab': prep.get('active_tab'),
        'active_tab_label': prep.get('active_tab_label'),
        'sub_control': prep.get('sub_control_applied'),
        'figures': prep.get('figures') or [],
        'css_vars': prep.get('css_vars') or {},
        'text': text,
        'text_bytes': len(text.encode('utf-8')),
        'text_truncated': truncated,
        'image_mime': img_mime,
        'image_bytes': len(img_bytes),
        'scale': scale,
        'capture_height': int(target_h),
      })
      if truncated:
        meta['total_text_bytes'] = total_text_bytes
      return {'meta': meta, 'svg': None, 'image_bytes': img_bytes, 'image_mime': img_mime}
  except _InspectTimeout as exc:
    raise ApiError(504, 'widget_inspect_timeout', str(exc)) from None
  except _InspectCdpError as exc:
    raise ApiError(502, 'widget_inspect_render_failed', str(exc)) from None


# =============================================================================
# Static HTML/SVG fallback (when no Chrome binary is present)
# =============================================================================

_STATIC_CSS_VAR_RE = re.compile(r'(--[A-Za-z0-9_-]+)\s*:\s*([^;{}]+)')
_STATIC_ROOT_BLOCK_RE = re.compile(r'(?::root|html(?:\[[^\]]*\])?)\s*\{([^}]*)\}', re.IGNORECASE | re.DOTALL)


def _int_attr(attrs, key):
  raw = attrs.get(key)
  if not raw:
    return 0
  m = re.match(r'^\s*(\d+(?:\.\d+)?)', str(raw))
  return int(round(float(m.group(1)))) if m else 0


class _StaticHtmlInspector(HTMLParser):
  def __init__(self, html):
    super().__init__(convert_charrefs=True)
    self._html = html
    # Precompute newline offsets in one linear pass to map HTMLParser.getpos() in O(1).
    starts = [0]
    pos = html.find('\n')
    while pos != -1:
      starts.append(pos + 1)
      pos = html.find('\n', pos + 1)
    self._line_starts = starts
    self.title = ''
    self.tabs = []
    self.figures = []
    self.styles = []
    self._text_parts = []
    self._stack = []
    self._in_skip = 0
    self._in_title = False
    self._in_style = False
    self._cur_style = []
    self._cur_tab = None
    self._cur_heading = None
    self._cur_caption = None
    self._last_heading = None
    self._figure_ctx = None
    self._svg_depth = 0
    self._svg_start = None
    self._svg_fig = None
    self._table_depth = 0

  def _pos_offset(self):
    line, col = self.getpos()
    if 1 <= line <= len(self._line_starts):
      return min(len(self._html), self._line_starts[line - 1] + col)
    return len(self._html)

  def _attrs_dict(self, attrs):
    return {(k or '').lower(): ('' if v is None else v) for k, v in attrs}

  def handle_starttag(self, tag, attrs):
    t = tag.lower()
    ad = self._attrs_dict(attrs)
    self._stack.append((t, ad))
    if t == 'script':
      self._in_skip += 1
      return
    if t == 'style':
      self._in_style = True
      self._cur_style = []
      return
    if t == 'title' and self._svg_depth == 0:
      self._in_title = True
      return
    if self._in_skip > 0 or self._in_style:
      return

    cls_set = set((ad.get('class') or '').split())
    role = (ad.get('role') or '').lower()

    if role == 'tab' or (t in ('button', 'a') and ('data-tab' in ad or 'tab-btn' in cls_set or 'nav-tab' in cls_set)):
      tab_id = ad.get('data-tab') or ad.get('aria-controls') or ad.get('id') or f'tab-{len(self.tabs) + 1}'
      active = (ad.get('aria-selected') == 'true' or 'active' in cls_set or 'is-active' in cls_set)
      self._cur_tab = {'tab_id': tab_id.strip(), 'label_parts': [], 'active': active}

    if t == 'figure' or 'fig-card' in cls_set or 'chart-card' in cls_set:
      self._figure_ctx = {'headings': [], 'captions': [], 'legends': []}

    if t in ('h1', 'h2', 'h3', 'h4', 'h5', 'h6') or 'fig-title' in cls_set or 'chart-title' in cls_set:
      self._cur_heading = []

    if t == 'figcaption' or 'caption' in cls_set or 'fig-caption' in cls_set:
      self._cur_caption = []

    if t == 'svg':
      self._svg_depth += 1
      if self._svg_depth == 1:
        self._svg_start = self._pos_offset()
        self._svg_fig = self._record_figure('svg', ad, raw_svg='')
      return

    if self._svg_depth > 0:
      return

    if t in ('canvas', 'img'):
      self._record_figure(t, ad)
    elif t == 'table':
      self._table_depth += 1
      if self._table_depth == 1:
        self._record_figure('table', ad)

  def handle_startendtag(self, tag, attrs):
    t = tag.lower()
    if t == 'svg':
      if self._in_skip > 0 or self._in_style:
        return
      if self._svg_depth == 0:
        raw_svg = self.get_starttag_text() or ''
        self._record_figure('svg', self._attrs_dict(attrs), raw_svg=raw_svg)
      return
    super().handle_startendtag(tag, attrs)

  def _record_figure(self, kind, ad, *, raw_svg=None):
    idx = len(self.figures) + 1
    headings = list(self._figure_ctx['headings']) if self._figure_ctx else (
      [self._last_heading] if self._last_heading else []
    )
    captions = list(self._figure_ctx['captions']) if self._figure_ctx else []
    legends = list(self._figure_ctx['legends']) if self._figure_ctx else []
    entry = {
      'meta': {
        'figure_id': f'main:fig-{idx}',
        'tab_id': 'main',
        'index': idx,
        'kind': kind,
        'dom_id': ad.get('id') or None,
        'width': _int_attr(ad, 'width'),
        'height': _int_attr(ad, 'height'),
        'viewBox': ad.get('viewbox') or None if kind == 'svg' else None,
        'headings': headings,
        'captions': captions,
        'legends': legends,
      },
      'raw_svg': raw_svg,
    }
    self.figures.append(entry)
    return entry

  def handle_endtag(self, tag):
    t = tag.lower()
    if self._stack:
      self._stack.pop()
    if t == 'script':
      self._in_skip = max(0, self._in_skip - 1)
      return
    if t == 'style':
      self._in_style = False
      self.styles.append(''.join(self._cur_style))
      self._cur_style = []
      return
    if t == 'title' and self._in_title:
      self._in_title = False
      return
    if self._in_skip > 0 or self._in_style:
      return
    if t == 'svg' and self._svg_depth > 0:
      self._svg_depth -= 1
      if self._svg_depth == 0 and self._svg_fig is not None and self._svg_start is not None:
        end_pos = self._pos_offset()
        close_gt = self._html.find('>', end_pos)
        end_off = (close_gt + 1) if close_gt != -1 else len(self._html)
        self._svg_fig['raw_svg'] = self._html[self._svg_start:end_off]
        self._svg_start = None
        self._svg_fig = None
      return
    if t == 'table' and self._table_depth > 0:
      self._table_depth -= 1
    if self._cur_tab is not None and t in ('button', 'a', 'div', 'span', 'li'):
      label = re.sub(r'\s+', ' ', ''.join(self._cur_tab['label_parts'])).strip()
      self.tabs.append({
        'tab_id': self._cur_tab['tab_id'],
        'label': label or self._cur_tab['tab_id'],
        'active': self._cur_tab['active'],
        'figure_count': 0,
        'sub_controls': [],
      })
      self._cur_tab = None
    if self._cur_heading is not None and t in ('h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'div', 'span'):
      txt = re.sub(r'\s+', ' ', ''.join(self._cur_heading)).strip()
      if txt:
        self._last_heading = txt
        if self._figure_ctx is not None:
          self._figure_ctx['headings'].append(txt)
      self._cur_heading = None
    if self._cur_caption is not None and t in ('figcaption', 'p', 'div', 'span'):
      txt = re.sub(r'\s+', ' ', ''.join(self._cur_caption)).strip()
      if txt:
        if self._figure_ctx is not None:
          self._figure_ctx['captions'].append(txt)
        if self.figures and not self.figures[-1]['meta']['captions']:
          self.figures[-1]['meta']['captions'].append(txt)
      self._cur_caption = None
    if t == 'figure':
      self._figure_ctx = None

  def handle_data(self, data):
    if self._in_style:
      self._cur_style.append(data)
      return
    if self._in_skip > 0:
      return
    if self._in_title:
      self.title += data
      return
    if self._cur_tab is not None:
      self._cur_tab['label_parts'].append(data)
    if self._cur_heading is not None:
      self._cur_heading.append(data)
    if self._cur_caption is not None:
      self._cur_caption.append(data)
    if self._svg_depth == 0:
      stripped = data.strip()
      if stripped:
        self._text_parts.append(stripped)

  def css_vars(self, theme):
    merged = {}
    for css in self.styles:
      for block in _STATIC_ROOT_BLOCK_RE.findall(css):
        for name, val in _STATIC_CSS_VAR_RE.findall(block):
          merged[name] = val.strip()
    for k, v in _THEME_TOKENS.get(theme, _THEME_TOKENS['light']).items():
      merged.setdefault('--lw-' + k, v)
    return dict(list(merged.items())[:128])

  def close(self):
    super().close()
    if self._svg_depth > 0 and self._svg_fig is not None and self._svg_start is not None:
      self._svg_fig['raw_svg'] = self._html[self._svg_start:]
      self._svg_depth = 0
      self._svg_start = None
      self._svg_fig = None

  def text(self):
    return '\n'.join(self._text_parts)


def _inspect_static(snapshot, params):
  op = params['op']
  theme = params['theme']
  width = params['width']
  if op == 'snapshot':
    raise ApiError(
      503, 'widget_renderer_unavailable',
      'headless browser renderer is unavailable for visual snapshots',
    )
  if op == 'figure' and params['format'] == 'image':
    raise ApiError(
      503, 'widget_renderer_unavailable',
      'headless browser renderer is unavailable for image capture',
    )

  parser = _StaticHtmlInspector(snapshot['html'])
  parser.feed(snapshot['html'])
  parser.close()

  tabs = parser.tabs[:MAX_TABS] if parser.tabs else [{
    'tab_id': 'main',
    'label': (snapshot['title'] or parser.title.strip() or 'Main')[:120],
    'active': True,
    'figure_count': len(parser.figures),
    'sub_controls': [],
  }]
  if parser.tabs and tabs:
    tabs[0]['figure_count'] = len(parser.figures)

  base_meta = {
    'title': snapshot['title'] or parser.title.strip(),
    'message_id': snapshot['message_id'],
    'rev': snapshot['rev'],
    'bundle_sha256': snapshot['bundle_sha256'],
    'renderer': 'static',
    'theme': theme,
    'viewport': {'width': width, 'height': DEFAULT_VIEWPORT_HEIGHT},
    'op': op,
  }
  css_vars = parser.css_vars(theme)

  if op == 'outline':
    text_limit = min(params['max_bytes'], MAX_OUTLINE_BYTES)
    text, truncated, total_text_bytes = _truncate_utf8(parser.text(), text_limit)
    meta = dict(base_meta)
    meta.update({
      'tabs': tabs,
      'figures': [f['meta'] for f in parser.figures],
      'css_vars': css_vars,
      'text': text,
      'text_bytes': len(text.encode('utf-8')),
      'text_truncated': truncated,
    })
    if truncated:
      meta['total_text_bytes'] = total_text_bytes
    return {'meta': meta, 'svg': None, 'image_bytes': None, 'image_mime': None}

  # op == 'figure' in static mode: only static inline <svg> can be served.
  fig_id = params['figure_id']
  fig_idx = params['figure_index']
  hit = None
  if fig_id:
    hit = next(
      (f for f in parser.figures if f['meta']['figure_id'] == fig_id or f['meta']['dom_id'] == fig_id),
      None,
    )
    if hit is None and ':fig-' in fig_id:
      tail = fig_id.rsplit(':fig-', 1)[-1]
      if tail.isdigit():
        idx = int(tail)
        hit = next((f for f in parser.figures if f['meta']['index'] == idx), None)
  elif fig_idx is not None:
    hit = next((f for f in parser.figures if f['meta']['index'] == fig_idx), None)
  elif parser.figures:
    hit = parser.figures[0]

  if hit is None:
    raise ApiError(
      503, 'widget_renderer_unavailable',
      'headless browser renderer is unavailable for JS-rendered figures',
    )
  if hit['meta']['kind'] != 'svg':
    if params['format'] == 'svg':
      raise ApiError(422, 'figure_not_svg', f'figure {hit["meta"]["figure_id"]} is {hit["meta"]["kind"]}, not svg')
    raise ApiError(
      503, 'widget_renderer_unavailable',
      'headless browser renderer is unavailable for raster figures',
    )

  svg_clean = sanitize_svg(hit.get('raw_svg') or '')
  svg_text, truncated, total_bytes = _truncate_utf8(svg_clean, params['max_bytes'])
  meta = dict(base_meta)
  meta.update({
    'active_tab': hit['meta']['tab_id'],
    'sub_control': None,
    'format': 'svg',
    'figure': hit['meta'],
    'headings': hit['meta']['headings'],
    'captions': hit['meta']['captions'],
    'legends': hit['meta']['legends'],
    'css_vars': css_vars,
    'svg_bytes': len(svg_text.encode('utf-8')),
    'truncated': truncated,
  })
  if truncated:
    meta['total_svg_bytes'] = total_bytes
  return {'meta': meta, 'svg': svg_text, 'image_bytes': None, 'image_mime': None}


# =============================================================================
# Parameter normalization
# =============================================================================

def _parse_bool_arg(raw, name, default):
  if raw is None:
    return default
  if isinstance(raw, bool):
    return raw
  if isinstance(raw, str):
    low = raw.strip().lower()
    if low in ('1', 'true', 'yes'):
      return True
    if low in ('0', 'false', 'no'):
      return False
  raise ApiError(422, 'bad_widget_inspect_args', f'{name} must be a boolean')


def _parse_int_arg(raw, name, *, minimum, maximum, default=None):
  if raw is None or raw == '':
    return default
  if isinstance(raw, bool):
    raise ApiError(422, 'bad_widget_inspect_args', f'{name} must be an integer')
  try:
    val = int(raw) if isinstance(raw, (int, str)) else None
  except ValueError:
    val = None
  if val is None or not (minimum <= val <= maximum):
    raise ApiError(422, 'bad_widget_inspect_args', f'{name} must be an integer between {minimum} and {maximum}')
  return val


def _parse_opt_str_arg(raw, name, *, max_len=120):
  if raw is None:
    return None
  if not isinstance(raw, str):
    raise ApiError(422, 'bad_widget_inspect_args', f'{name} must be a string')
  s = raw.strip()
  if not s:
    return None
  if len(s) > max_len:
    raise ApiError(422, 'bad_widget_inspect_args', f'{name} must be at most {max_len} characters')
  return s


def normalize_widget_inspect_args(raw_args):
  """Validate and normalize widget_inspect options shared by MCP and HTTP endpoints."""
  if not isinstance(raw_args, dict):
    raise ApiError(422, 'bad_widget_inspect_args', 'arguments must be an object')
  unknown = set(raw_args) - WIDGET_INSPECT_ARG_KEYS
  if unknown:
    raise ApiError(422, 'bad_widget_inspect_args', f'unexpected parameter(s): {", ".join(sorted(unknown))}')
  op = _parse_opt_str_arg(raw_args.get('op'), 'op', max_len=32) or 'outline'
  if op not in INSPECT_OPS:
    raise ApiError(422, 'bad_widget_inspect_args', 'op must be outline, figure, or snapshot')
  fmt = _parse_opt_str_arg(raw_args.get('format'), 'format', max_len=32) or 'auto'
  if fmt not in INSPECT_FORMATS:
    raise ApiError(422, 'bad_widget_inspect_args', 'format must be auto, svg, or image')
  theme = _parse_opt_str_arg(raw_args.get('theme'), 'theme', max_len=16) or 'light'
  if theme not in INSPECT_THEMES:
    raise ApiError(422, 'bad_widget_inspect_args', 'theme must be light or dark')
  width = _parse_int_arg(raw_args.get('width'), 'width', minimum=MIN_WIDTH, maximum=MAX_WIDTH, default=DEFAULT_WIDTH)
  default_max = DEFAULT_FIGURE_MAX_BYTES if op == 'figure' else DEFAULT_OUTLINE_MAX_BYTES
  max_bytes = _parse_int_arg(raw_args.get('max_bytes'), 'max_bytes', minimum=MIN_MAX_BYTES,
                             maximum=MAX_FIGURE_BYTES, default=default_max)
  fig_index = _parse_int_arg(raw_args.get('figure_index'), 'figure_index', minimum=1, maximum=500, default=None)
  return {
    'op': op,
    'tab': _parse_opt_str_arg(raw_args.get('tab'), 'tab'),
    'sub_control': _parse_opt_str_arg(raw_args.get('sub_control'), 'sub_control'),
    'figure_id': _parse_opt_str_arg(raw_args.get('figure_id'), 'figure_id'),
    'figure_index': fig_index,
    'format': fmt,
    'include_card': _parse_bool_arg(raw_args.get('include_card'), 'include_card', True),
    'full_page': _parse_bool_arg(raw_args.get('full_page'), 'full_page', False),
    'theme': theme,
    'width': width,
    'max_bytes': max_bytes,
  }


# =============================================================================
# Lyra mixin: 3-phase lock-free ACL + cache + semaphore + audit
# =============================================================================

class WidgetInspectMixin:
  def _init_widget_inspect(self):
    _remove_stale_runs(self.settings.widget_inspect_cache_path / 'runs')  # where they were before Task #522
    run_root = _run_root(self.settings.data_path)
    if run_root is not None:
      _remove_stale_runs(*run_root)
    cap = max(1, int(getattr(self.settings, 'widget_inspect_max_concurrent', 2)))
    self._widget_inspect_sem = threading.BoundedSemaphore(cap)
    self._widget_inspect_cache = _InspectCache(
      self.settings.widget_inspect_cache_path / 'lru',
      max_bytes=getattr(self.settings, 'widget_inspect_cache_max_bytes', 64 * 1024 * 1024),
      max_entries=getattr(self.settings, 'widget_inspect_cache_max_entries', 200),
    )

  def _widget_inspect_load(self, principal, mid, *, check_read_all, refresh_principal=None):
    """Phase 1: authorize and load widget bundle, own state, and authorized media off-lock."""
    if principal is None or principal['kind'] == 'guest':
      raise ApiError(403, 'widget_inspect_forbidden', 'widget_inspect is not available to Guests')
    with self.db.read() as c:
      active_p = refresh_principal() if refresh_principal is not None else principal
      if not active_p or active_p['status'] != 'admitted' or active_p['kind'] == 'guest':
        raise ApiError(403, 'widget_inspect_forbidden', 'widget_inspect is not available to this caller')
      include_all = bool(check_read_all(active_p))
      w = self._widget(c, active_p, mid, include_all=include_all)
      if w['msg_state'] == 'cancelled':
        raise ApiError(404, 'no_widget', 'widget message has been cancelled')
      cid = w['conversation_id']
      pid = active_p['id']
      member = self._can_chat(c, cid, active_p)
      spectator = active_p['kind'] == 'agent' and not member
      mine = None if spectator or w['au_kind'] == 'guest' else c.execute(
        'SELECT state_json FROM widget_private_states WHERE message_id=? AND principal_id=?',
        (mid, pid),
      ).fetchone()
      viewer = {k: active_p[k] for k in ('id', 'handle', 'display_name', 'kind')}
      viewer['is_controller'] = not spectator and w['controller_principal_id'] == pid
      media_list = self._widget_media_manifest(c, mid, viewer=active_p)
      media_rows = []
      for item in media_list:
        row = c.execute(
          'SELECT a.* FROM widget_attachments wa JOIN attachments a ON a.id=wa.attachment_id '
          'WHERE wa.widget_message_id=? AND wa.attachment_id=?',
          (mid, item['id']),
        ).fetchone()
        if row is not None:
          media_rows.append(dict(row))
      scope = read_scope.membership(self, active_p, [cid])
      bundle_sha = w['bundle_sha256']
      title = w['custom_name'] if w['custom_name'] is not None else w['title']
      snapshot = {
        'message_id': mid,
        'conversation_id': cid,
        'rev': w['rev'],
        'mode': w['mode'],
        'ended': bool(w['ended']),
        'title': title,
        'bundle_sha256': bundle_sha,
        'public': json.loads(w['public_json']),
        'private': json.loads(mine[0]) if mine else None,
        'viewer': viewer,
        'media': media_list,
        'media_ids': [m['id'] for m in media_list],
        'scope': scope,
        'initial_read_all': include_all,
      }

    # Read bundle HTML and authorized media bytes outside db.read() / db.lock.
    try:
      html = checked_html((self.settings.attachments_path / bundle_path(bundle_sha)).read_bytes(), bundle_sha)
    except (ValueError, OSError, EOFError, zlib.error):
      raise ApiError(410, 'widget_bundle_unavailable', 'widget bundle is unavailable') from None

    media_bytes_b64 = {}
    media_digest_items = []
    total_media = 0
    for row in media_rows:
      aid = int(row['id'])
      media_digest_items.append((aid, row.get('sha256') or ''))
      if total_media >= MAX_MEDIA_TOTAL_BYTES:
        continue
      try:
        raw = self._read_whole(row)
      except ApiError:
        continue
      if not raw or len(raw) > MAX_MEDIA_ITEM_BYTES or total_media + len(raw) > MAX_MEDIA_TOTAL_BYTES:
        continue
      total_media += len(raw)
      media_bytes_b64[aid] = (row['mime_type'], base64.b64encode(raw).decode('ascii'))

    snapshot['html'] = html
    snapshot['media_bytes_b64'] = media_bytes_b64
    snapshot['media_sha'] = _canonical_sha256(sorted(media_digest_items))
    return snapshot

  def _widget_inspect_cache_key(self, principal, snapshot, params, *, renderer_mode):
    return _canonical_sha256({
      'v': CACHE_SCHEMA_VERSION,
      'renderer': renderer_mode,
      'message_id': snapshot['message_id'],
      'bundle_sha256': snapshot['bundle_sha256'],
      # Everything else the page can read, and the answer repeats.
      'shown': [snapshot['rev'], snapshot['mode'], snapshot['ended'], snapshot['title'], snapshot['viewer']],
      'public_sha': _canonical_sha256(snapshot['public']),
      'private_sha': _canonical_sha256(snapshot['private']),
      'principal_id': int(principal['id']),
      'media_sha': snapshot['media_sha'],
      'theme': params['theme'],
      'width': params['width'],
      'op': params['op'],
      'tab': params['tab'],
      'sub_control': params['sub_control'],
      'figure_id': params['figure_id'],
      'figure_index': params['figure_index'],
      'format': params['format'],
      'include_card': params['include_card'],
      'full_page': params['full_page'],
      'max_bytes': params['max_bytes'],
      'inline_cap': int(self.settings.mcp_inline_attachment_bytes),
    })

  def _widget_inspect_execute(self, principal, snapshot, params):
    """Phase 2: lock-free cache lookup, concurrency gate, and sandboxed Chrome or static render."""
    chrome_bin = discover_chrome(self.settings)
    renderer_mode = 'chrome' if chrome_bin else 'static'
    # Never persist renders that carry caller private state to the disk LRU cache.
    use_cache = snapshot['private'] is None
    cache_key = None
    if use_cache:
      cache_key = self._widget_inspect_cache_key(principal, snapshot, params, renderer_mode=renderer_mode)
      cached = self._widget_inspect_cache.get(cache_key)
      if cached is not None:
        meta = dict(cached['meta'])
        meta['cached'] = True
        img_b64 = cached.get('image_b64')
        return {
          'meta': meta,
          'svg': cached.get('svg'),
          'image_bytes': base64.b64decode(img_b64) if img_b64 else None,
          'image_mime': cached.get('image_mime'),
        }

    if not chrome_bin:
      result = _inspect_static(snapshot, params)
    else:
      wait_sec = float(getattr(self.settings, 'widget_inspect_semaphore_wait_sec', SEMAPHORE_WAIT_SEC))
      acquired = self._widget_inspect_sem.acquire(timeout=max(0.0, wait_sec))
      if not acquired:
        raise ApiError(
          503, 'widget_inspect_busy',
          'widget inspection concurrency limit reached; retry shortly',
        )
      try:
        timeout_sec = float(getattr(self.settings, 'widget_inspect_timeout_sec', 15))
        inline_cap = int(self.settings.mcp_inline_attachment_bytes)
        result = _inspect_with_chrome(
          chrome_bin,
          self.settings.data_path,
          snapshot,
          params,
          timeout_sec=timeout_sec,
          inline_cap=inline_cap,
        )
      finally:
        self._widget_inspect_sem.release()

    result['meta']['cached'] = False
    if use_cache:
      self._widget_inspect_cache.put(cache_key, {
        'meta': result['meta'],
        'svg': result['svg'],
        'image_b64': base64.b64encode(result['image_bytes']).decode('ascii') if result['image_bytes'] else None,
        'image_mime': result['image_mime'],
      })
    return result

  def widget_inspect(self, principal, mid, raw_args, *, check_read_all, refresh_principal=None,
                     audit_operation='widget_inspect'):
    """Inspect a readable HTML widget across 3 lock-free phases with final DB re-check & audit."""
    if principal is None or principal['kind'] == 'guest':
      raise ApiError(403, 'widget_inspect_forbidden', 'widget_inspect is not available to Guests')
    if type(mid) is not int or not (0 < mid < 2**63):
      raise ApiError(422, 'bad_widget_inspect_args', 'message_id must be a positive integer')
    params = normalize_widget_inspect_args(raw_args)

    # Phase 1: check access and load snapshot under brief db.read().
    snapshot = self._widget_inspect_load(
      principal, mid, check_read_all=check_read_all, refresh_principal=refresh_principal,
    )
    ra_initial = bool(snapshot['initial_read_all'])

    # Phase 2: render or fetch cache strictly outside db.lock.
    # A refusal can name tabs and controls of the widget, so it passes the same check and audit as an answer.
    result = refusal = None
    try:
      result = self._widget_inspect_execute(principal, snapshot, params)
    except ApiError as exc:
      refusal = exc

    # Phase 3: under db.lock, re-verify live identity, read_all, membership, widget state & sha256, and log audit.
    joined, unjoined = snapshot['scope']
    with self.db.lock:
      live_principal = refresh_principal() if refresh_principal is not None else self._principal(self.db.conn, principal['id'])
      if not live_principal or live_principal['status'] != 'admitted' or live_principal['kind'] == 'guest':
        raise ApiError(403, 'widget_inspect_forbidden', 'caller access changed')
      ra_now = bool(check_read_all(live_principal))
      if ra_initial and not ra_now:
        raise ApiError(403, 'not_member', 'read access changed')
      try:
        w_now = self._widget(self.db.conn, live_principal, mid, include_all=ra_now)
      except ApiError as exc:
        if exc.status == 403 and exc.code == 'not_member':
          raise
        if exc.status in (403, 404):
          raise ApiError(403, 'widget_inspect_forbidden', 'read access or widget changed') from None
        raise
      if (
        w_now['msg_state'] == 'cancelled'
        or w_now['conversation_id'] != snapshot['conversation_id']
        or w_now['bundle_sha256'] != snapshot['bundle_sha256']
      ):
        raise ApiError(403, 'widget_inspect_forbidden', 'widget changed or was cancelled during inspection')
      if joined:
        _, removed = read_scope.membership(self, live_principal, joined)
        if removed:
          raise ApiError(403, 'not_member', 'conversation membership changed')
      if ra_now and unjoined and live_principal['kind'] == 'agent' and (refusal is None or refusal.status < 500):
        self.note_mcp_read_all(live_principal['id'], unjoined, audit_operation)

    if refusal is not None:
      raise refusal
    return result
