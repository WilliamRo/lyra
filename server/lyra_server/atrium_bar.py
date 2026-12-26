# =============================================================================
# atrium_bar.py: widget lines in the Owner's desktop header (Task #461).
#
# A widget describes a short line, a figure that moves (Task #514), or both as data and the board draws it. The Owner turns a
# widget on, and the latest line is kept here so that it shows with the widget closed. static/atrium.js (LyraAtrium.line)
# checks the same rules in the browser; tests/js/fixtures/atrium_bar.json runs through both.
# =============================================================================

from functools import lru_cache
import math
import re

try:
  from zoneinfo import available_timezones
except ImportError:                  # pragma: no cover - Python 3.9+ ships zoneinfo
  available_timezones = None

from .atrium import ATRIUM_GLYPH_SET, _guest_widget_info, _pos_int
from .db import dumps, loads
from .events import ApiError
from .security import LoginThrottle

BAR_MAX_ON = 4
BAR_MAX_BYTES = 4096
BAR_MAX_FRAMES = 12
BAR_MAX_ROWS = 8
BAR_MAX_PIECES = 6
BAR_MAX_TEXT = 80
BAR_MAX_WIDGET_REFS = 8
BAR_MAX_METERS = 2                    # in one frame, one smaller form or one row
BAR_MAX_NUMBER = 10**15
BAR_TONES = ('accent', 'ok', 'warn')
BAR_METER_KINDS = ('left', 'used', 'done')
RUNWAY_MAX_BYTES = 12288              # the figure's own budget, next to the 4 KB of the line
RUNWAY_FILLS = ('ink', 'ink2', 'mark', 'accent', 'ok', 'warn', 'muted')
RUNWAY_MODES = ('auto', 'rest', 'sleep')
RUNWAY_LOOPS = ('walk', 'sleep')      # clips that go round; every other clip is played once
RUNWAY_PACE = (4, 40)                 # a walk, in px a second
RUNWAY_CLIP_MS = 20_000
RUNWAY_KEY = 'atrium_bar_runway:'     # + message number: a row of atrium_bar holds 4 KB, so a figure lies beside it in meta
BAR_RATE_PER_MIN = 240
BAR_TOUCH_SEC = 3600                  # sending the same line again moves updated_at at most this often
BAR_SORT_STEP = 1024
# 2000-01-01 to 2100-01-01 UTC, in milliseconds.
BAR_TIME_MIN = 946_684_800_000
BAR_TIME_MAX = 4_102_444_800_000

# === 1. What a line may hold ===

_SPACE_RE = re.compile('[\u0000-\u0020\u007f-\u00a0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000]+')
# Direction controls, zero-width fillers, tag characters and lone surrogates. ZWJ and ZWNJ stay: emoji and Persian need them.
_DROP_RE = re.compile('[\u00ad\u034f\u061c\u115f\u1160\u180e\u200b\u200e\u200f\u202a-\u202e\u2060-\u206f\u3164\ufeff\uffa0'
                      '\ufff9-\ufffb\ud800-\udfff\U000e0000-\U000e007f]')
_VISIBLE_RE = re.compile('[^ \u200c\u200d\u2800\ufe00-\ufe0f\U000e0100-\U000e01ef]')
_ZONE_RE = re.compile(r'[A-Za-z][A-Za-z0-9_+-]*(?:/[A-Za-z0-9_+-]+)*')
_FIELD_RE = re.compile(r'^[A-Za-z0-9_.-]{1,80}$')
_FIELD_DEPTH = 4
_NAME_RE = re.compile('[a-z][A-Za-z0-9_-]{0,23}')          # never like a number: a browser would put such keys first
_FORBIDDEN_FIELD_KEYS = frozenset(('__proto__', 'constructor', 'prototype'))
_WORDS = ('clock', 'day', 'at', 'in', 'count')
# Browsers still call these zones by their old names, also when they say where the reader is. Some hosts no longer ship
# those names (Debian 13 has them in a package of its own), so the server knows them itself.
_BROWSER_ZONES = frozenset(
  'Africa/Asmera America/Buenos_Aires America/Catamarca America/Cordoba America/Godthab America/Indianapolis America/Jujuy '
  'America/Louisville America/Mendoza Asia/Calcutta Asia/Katmandu Asia/Rangoon Asia/Saigon Atlantic/Faeroe Europe/Kiev '
  'Pacific/Enderbury Pacific/Ponape Pacific/Truk'.split())


def _bad(message):
  raise ApiError(422, 'bad_line', message)


def _only(value, keys, where):
  if not isinstance(value, dict):
    _bad(f'{where}: expected an object')
  for key in value:
    if key not in keys:
      _bad(f'{where}: unknown field')


def _time(value, where):
  if type(value) is not int or not BAR_TIME_MIN <= value < BAR_TIME_MAX:
    _bad(f'{where}: a time is a whole number of milliseconds, from the year 2000 to 2099')
  return value


@lru_cache(maxsize=1)
def _zones():
  """Zone names this host knows. Empty on a host without time zone data, where the shape of the name has to do."""
  try:
    names = available_timezones() if available_timezones else None
    return _BROWSER_ZONES.union(names) if names else frozenset()
  except Exception:                  # a damaged tzdata directory must not stop the board
    return frozenset()


def _zone(value, where):
  if not isinstance(value, str) or len(value) > 64 or not _ZONE_RE.fullmatch(value) or (_zones() and value not in _zones()):
    _bad(f'{where}: unknown time zone')
  return value


def _widget_piece(value, where):
  """A live read-only field read from another widget's public state."""
  _only(value, ('widget', 'field', 'max', 'fallback'), where)
  wid = value.get('widget')
  if type(wid) is not int or not 0 < wid < 2**53:
    _bad(f'{where}: expected a widget message number')
  field = value.get('field')
  if not isinstance(field, str) or not _FIELD_RE.fullmatch(field):
    _bad(f'{where}: invalid widget field path')
  parts = field.split('.')
  if len(parts) > _FIELD_DEPTH or any(not seg or seg in _FORBIDDEN_FIELD_KEYS for seg in parts):
    _bad(f'{where}: invalid widget field path')
  out = {'widget': wid, 'field': field}
  if value.get('max') is not None:
    mx = value['max']
    if type(mx) is not int or not 1 <= mx <= BAR_MAX_TEXT:
      _bad(f'{where}: max is 1 to {BAR_MAX_TEXT}')
    out['max'] = mx
  if value.get('fallback') is not None:
    fb = value['fallback']
    if not isinstance(fb, str):
      _bad(f'{where}: fallback must be text')
    fb = _SPACE_RE.sub(' ', _DROP_RE.sub('', fb)).strip(' ')
    if len(fb) > BAR_MAX_TEXT:
      _bad(f'{where}: fallback up to {BAR_MAX_TEXT} characters')
    if fb and _VISIBLE_RE.search(fb):
      out['fallback'] = fb
  return out


def _number(value, where, top):
  """A number from 0 to top, or {widget, field} to read one from another widget's public state."""
  if isinstance(value, dict):
    _only(value, ('widget', 'field'), where)
    return _widget_piece(value, where)
  if type(value) not in (int, float) or not 0 <= value <= top:         # NaN fails the comparison
    _bad(f'{where}: expected a number from 0 to {top}, or a widget and field')
  return value


def _meter(value, where):
  """A small bar that shows how much is left, used or done. It says what its number means, never which colour it has: a
  saved line outlives its widget, and a saved green would still be green with nothing left."""
  _only(value, ('meter', 'of', 'kind', 'mark', 'percent'), where)
  whole, kind, mark, percent = value.get('of'), value.get('kind'), value.get('mark'), value.get('percent')
  out = {'meter': _number(value.get('meter'), f'{where}.meter', BAR_MAX_NUMBER)}
  if whole is not None:
    out['of'] = _number(whole, f'{where}.of', BAR_MAX_NUMBER)
    if out['of'] == 0:
      _bad(f'{where}.of: more than 0')
  elif not isinstance(out['meter'], dict) and out['meter'] > 1:        # 97 for 97% would quietly show as full
    _bad(f'{where}.meter: 0 to 1, or more together with of')
  if kind is not None:
    if kind not in BAR_METER_KINDS:
      _bad(f'{where}.kind: left, used or done')
    if kind != 'done':
      out['kind'] = kind
  if mark is not None:
    timed = isinstance(mark, dict) and 'from' in mark
    out['mark'] = _progress(mark, f'{where}.mark') if timed else _number(mark, f'{where}.mark', 1)
  if percent is not None:
    if type(percent) is not bool:
      _bad(f'{where}.percent: true or false')
    if not percent:
      out['percent'] = False
  return out


def _is_meter(piece):
  return isinstance(piece, dict) and 'meter' in piece


def _is_icon(piece):
  return isinstance(piece, dict) and 'icon' in piece


def _icon_piece(value, where):
  """An inline monochrome glyph piece drawn beside text or a meter."""
  _only(value, ('icon',), where)
  return {'icon': _icon(value.get('icon'), where)}


def _word(value, where):
  """One dynamic piece: a time word, a meter, an inline icon or a live widget field."""
  if _is_meter(value):
    return _meter(value, where)
  if _is_icon(value):
    return _icon_piece(value, where)
  if isinstance(value, dict) and ('widget' in value or 'field' in value):
    return _widget_piece(value, where)
  _only(value, _WORDS + ('zone',), where)
  names = [k for k in value if k != 'zone']
  if len(names) != 1:
    _bad(f'{where}: a time word has one of clock, day, at, in or count')
  name, arg = names[0], value[names[0]]
  if name in ('clock', 'day'):
    if arg not in (('hm', 'hms') if name == 'clock' else ('short', 'long')):
      _bad(f'{where}: clock is hm or hms, day is short or long')
    out = {name: arg}
    if value.get('zone') is not None:
      out['zone'] = _zone(value['zone'], where)
    return out
  if 'zone' in value:
    _bad(f'{where}: a zone goes with clock or day')
  return {name: _time(arg, where)}


def _visible(pieces):
  return any(not isinstance(p, str) or _VISIBLE_RE.search(p) for p in pieces)


def _text(value, where):
  """A text field as a list of strings and time words, or None when nothing of it can be seen."""
  if value is None:
    return None
  raw = value if isinstance(value, list) else [value]
  if len(raw) > BAR_MAX_PIECES:
    _bad(f'{where}: up to {BAR_MAX_PIECES} pieces')
  out = []
  for piece in raw:
    if not isinstance(piece, str):
      out.append(_word(piece, where))
    elif out and isinstance(out[-1], str):
      out[-1] += piece
    else:
      out.append(piece)
  out = [_SPACE_RE.sub(' ', _DROP_RE.sub('', p)) if isinstance(p, str) else p for p in out]
  if out and isinstance(out[0], str):
    out[0] = out[0].lstrip(' ')
  if out and isinstance(out[-1], str):
    out[-1] = out[-1].rstrip(' ')
  out = [p for p in out if p != '']
  if sum(len(p) for p in out if isinstance(p, str)) > BAR_MAX_TEXT:
    _bad(f'{where}: up to {BAR_MAX_TEXT} characters')
  return out if _visible(out) else None


def _texts(value, where, out):
  """Copy lead, text and end. Return (seen, meters)."""
  seen, meters = False, 0
  for key in ('lead', 'text', 'end'):
    pieces = _text(value.get(key), f'{where}.{key}')
    if pieces is not None:
      out[key] = pieces
      seen = True
      meters += sum(map(_is_meter, pieces))
  if meters > BAR_MAX_METERS:
    _bad(f'{where}: up to {BAR_MAX_METERS} meters')
  return seen, meters


def _sub(value, where):
  """Optional secondary row beneath a stacked header-bar frame or short form."""
  _only(value, ('lead', 'text', 'end'), where)
  out = {}
  seen, meters = _texts(value, where, out)
  if not seen:
    _bad(f'{where}: nothing to show')
  return out, meters


def _icon(value, where):
  if not isinstance(value, str) or value not in ATRIUM_GLYPH_SET:
    _bad(f'{where}: unknown icon')
  return value


def _progress(value, where):
  if isinstance(value, dict):
    _only(value, ('from', 'to'), where)
    start, end = _time(value.get('from'), where), _time(value.get('to'), where)
    if end <= start:
      _bad(f'{where}: progress ends after it starts')
    return {'from': start, 'to': end}
  if type(value) not in (int, float) or not 0 <= value <= 1:          # NaN fails the comparison
    _bad(f'{where}: progress is 0 to 1, or from and to')
  n = math.floor(value * 1000 + 0.5) / 1000
  return int(n) if n in (0, 1) else n


def _smaller(value, where, frame, allow_sub=False):
  """The short or smallest form. A missing icon means the frame's own; null means none."""
  _only(value, ('icon', 'lead', 'text', 'end', 'sub') if allow_sub else ('icon', 'lead', 'text', 'end'), where)
  out = {}
  if 'icon' in value:
    out['icon'] = None if value['icon'] is None else _icon(value['icon'], where)
  seen, meters = _texts(value, where, out)
  if allow_sub and value.get('sub') is not None:
    if not seen:
      _bad(f'{where}: nothing to show')
    sub_out, sub_meters = _sub(value['sub'], f'{where}.sub')
    if meters + sub_meters > BAR_MAX_METERS:
      _bad(f'{where}: up to {BAR_MAX_METERS} meters')
    out['sub'] = sub_out
  if not seen and 'progress' not in frame and not out.get('icon', frame.get('icon')):
    _bad(f'{where}: nothing to show')
  return out


def _frame(value, where):
  _only(value, ('from', 'icon', 'tone', 'lead', 'text', 'end', 'sub', 'progress', 'short', 'min'), where)
  out = {}
  if value.get('from') is not None:
    out['from'] = _time(value['from'], f'{where}.from')
  if value.get('icon') is not None:
    out['icon'] = _icon(value['icon'], where)
  if value.get('tone') is not None:
    if value['tone'] not in ('plain',) + BAR_TONES:
      _bad(f'{where}: unknown tone')
    if value['tone'] != 'plain':
      out['tone'] = value['tone']
  seen, meters = _texts(value, where, out)
  if not seen:
    _bad(f'{where}: nothing to show')
  if value.get('sub') is not None:
    sub_out, sub_meters = _sub(value['sub'], f'{where}.sub')
    if meters + sub_meters > BAR_MAX_METERS:
      _bad(f'{where}: up to {BAR_MAX_METERS} meters')
    out['sub'] = sub_out
  if value.get('progress') is not None:
    out['progress'] = _progress(value['progress'], where)
  for key in ('short', 'min'):
    if value.get(key) is not None:
      out[key] = _smaller(value[key], f'{where}.{key}', out, allow_sub=(key == 'short'))
  return out


def _row(value, where):
  _only(value, ('lead', 'text', 'end', 'till', 'open'), where)
  out = {}
  seen, _meters = _texts(value, where, out)
  if not seen:
    _bad(f'{where}: nothing to show')
  if value.get('till') is not None:
    out['till'] = _time(value['till'], f'{where}.till')
  if value.get('open') is not None:
    open_val = value['open']
    _only(open_val, ('message', 'task'), f'{where}.open')
    has_msg = 'message' in open_val
    has_task = 'task' in open_val
    if has_msg == has_task:
      _bad(f'{where}.open: expected a message or task number')
    key = 'message' if has_msg else 'task'
    target = open_val.get(key)
    if type(target) is not int or not 0 < target < 2**53:
      _bad(f'{where}.open: expected a {key} number')
    out['open'] = {key: target}
  return out


# --- 1.1 A figure that moves (Task #514) ---

def _whole(value, low, high, where):
  if type(value) is not int or not low <= value <= high:
    _bad(f'{where}: a whole number from {low} to {high}')
  return value


def _list(value, low, high, where):
  if not isinstance(value, list) or not low <= len(value) <= high:
    _bad(f'{where}: a list of {low} to {high}')
  return value


def _names(value, high, where):
  if not isinstance(value, dict) or not 1 <= len(value) <= high:
    _bad(f'{where}: 1 to {high}, by name')
  for name in value:
    if not _NAME_RE.fullmatch(name):
      _bad(f'{where}: a name is 1 to 24 letters, digits, - or _, and starts with a small letter')
  return value


def _label(value, where):
  text = _SPACE_RE.sub(' ', _DROP_RE.sub('', value)).strip(' ') if isinstance(value, str) else ''
  if len(text) > 40 or not _VISIBLE_RE.search(text):
    _bad(f'{where}: 1 to 40 characters of text')
  return text


def _outline(value, box, points, where):
  """A closed outline as x0, y0, x1, y1, ... in whole steps of the grid. No point lies outside the figure's box."""
  if not isinstance(value, list) or len(value) % 2 or not 6 <= len(value) <= 80:
    _bad(f'{where}: 3 to 40 points as x0, y0, x1, y1')
  if points and len(value) != points:
    _bad(f'{where}: as many points as in the first pose')
  for i, at in enumerate(value):
    if type(at) is not int or not 0 <= at <= box[i % 2]:
      _bad(f'{where}: whole numbers from 0 to {box[0]} across and 0 to {box[1]} down')
  return list(value)


def _poses(value, shapes, box, where):
  """Every pose has the same shapes with the same number of points, so one can turn into the next point by point."""
  out, first = {}, None
  for name, pose in _names(value, 40, where).items():
    at = f'{where}.{name}'
    if not isinstance(pose, list) or len(pose) != shapes:
      _bad(f'{at}: one outline for each shape')
    out[name] = [_outline(o, box, first and len(first[i]), f'{at}[{i}]') for i, o in enumerate(pose)]
    first = first or out[name]
  if 'rest' not in out:
    _bad(f'{where}: needs a pose with the name rest')
  return out


def _each(value, low, high, count, where):
  """One number for all poses of a clip, or a list with one for each."""
  if isinstance(value, list):
    if len(value) != count:
      _bad(f'{where}: one number, or one for each pose')
    return [_whole(v, low, high, where) for v in value]
  return _whole(value, low, high, where)


def _clip(name, value, poses, grid, where):
  loop = name in RUNWAY_LOOPS
  _only(value, ('poses', 'ms', 'step') if name == 'walk' else ('poses', 'ms') if loop else ('poses', 'ms', 'hold'), where)
  names = _list(value.get('poses'), 1, 12, f'{where}.poses')
  for pose in names:
    if not isinstance(pose, str) or pose not in poses:
      _bad(f'{where}.poses: names of poses')
  out = {'poses': list(names)}
  if loop:                                         # ms is once round
    out['ms'] = _whole(value.get('ms'), 300, RUNWAY_CLIP_MS, f'{where}.ms')
  else:                                            # ms leads to each pose, hold keeps it
    out['ms'] = _each(value.get('ms'), 60, 5000, len(names), f'{where}.ms')
    hold = _each(value['hold'], 0, 10_000, len(names), f'{where}.hold') if value.get('hold') is not None else 0
    if any(hold) if isinstance(hold, list) else hold:
      out['hold'] = hold
    if sum(sum(v) if isinstance(v, list) else v * len(names) for v in (out['ms'], hold)) > RUNWAY_CLIP_MS:
      _bad(f'{where}: up to {RUNWAY_CLIP_MS // 1000} seconds')
  if name == 'walk':                               # the way of one round, so that a foot on the ground stays where it is
    out['step'] = _whole(value.get('step'), 1, 10_000, f'{where}.step')
    if not RUNWAY_PACE[0] * grid * out['ms'] <= out['step'] * 1000 <= RUNWAY_PACE[1] * grid * out['ms']:
      _bad(f'{where}: goes {RUNWAY_PACE[0]} to {RUNWAY_PACE[1]} px a second')
  return out


def _played(name, clips, where):
  if not isinstance(name, str) or name in RUNWAY_LOOPS or name not in clips:
    _bad(f'{where}: the name of a clip that is played once')
  return name


def _mode(value, clips, where):
  if not isinstance(value, str) or value not in RUNWAY_MODES:
    _bad(f'{where}: auto, rest or sleep')
  if value == 'sleep' and 'sleep' not in clips:
    _bad(f'{where}: needs a clip with the name sleep')
  return value


def _action(value, clips, where):
  """A button of the figure's card: play a clip once, walk to the far end, or turn a mode on and off again."""
  _only(value, ('text', 'play', 'go', 'mode', 'off'), where)
  kind = [k for k in ('play', 'go', 'mode') if value.get(k) is not None]
  if len(kind) != 1:
    _bad(f'{where}: one of play, go and mode')
  out = {'text': _label(value.get('text'), f'{where}.text')}
  if kind[0] == 'play':
    out['play'] = _played(value['play'], clips, f'{where}.play')
  elif kind[0] == 'go':
    if value['go'] != 'far' or 'walk' not in clips:
      _bad(f'{where}.go: far, with a clip with the name walk')
    out['go'] = 'far'
  else:
    out['mode'] = _mode(value['mode'], clips, f'{where}.mode')
    if out['mode'] == 'auto':
      _bad(f'{where}.mode: rest or sleep')
    out['off'] = _label(value.get('off'), f'{where}.off')
  if kind[0] != 'mode' and value.get('off') is not None:
    _bad(f'{where}: off goes with mode')
  return out


def _runway(value, where):
  """A small figure for the free part of the header: shapes, poses made of points, and clips made of poses. It says nothing
  about where it is or how often it moves. That is up to the board."""
  _only(value, ('size', 'grid', 'shapes', 'poses', 'clips', 'idle', 'night', 'mode', 'actions'), where)
  size = value.get('size')
  if not isinstance(size, list) or len(size) != 2:
    _bad(f'{where}.size: width and height in px')
  out = {'size': [_whole(size[0], 8, 64, f'{where}.size'), _whole(size[1], 8, 36, f'{where}.size')]}
  grid = 1 if value.get('grid') is None else _whole(value['grid'], 1, 8, f'{where}.grid')
  if grid > 1:                                     # so many steps in one px
    out['grid'] = grid
  out['shapes'] = []
  for i, shape in enumerate(_list(value.get('shapes'), 1, 16, f'{where}.shapes')):
    at = f'{where}.shapes[{i}]'
    _only(shape, ('fill', 'edge'), at)
    if not isinstance(shape.get('fill'), str) or shape['fill'] not in RUNWAY_FILLS:
      _bad(f'{at}.fill: {", ".join(RUNWAY_FILLS)}')
    edge = shape.get('edge')
    if edge is not None and (type(edge) not in (bool, int) or edge not in (0, 1)):
      _bad(f'{at}.edge: true or false')
    out['shapes'].append({'fill': shape['fill'], **({'edge': True} if edge else {})})
  out['poses'] = _poses(value.get('poses'), len(out['shapes']), [n * grid for n in out['size']], f'{where}.poses')
  clips = {}
  if value.get('clips') is not None:
    clips = out['clips'] = {name: _clip(name, clip, out['poses'], grid, f'{where}.clips.{name}')
                            for name, clip in _names(value['clips'], 24, f'{where}.clips').items()}
  if value.get('idle') is not None:                # a name that is there twice comes up twice as often
    out['idle'] = [_played(name, clips, f'{where}.idle') for name in _list(value['idle'], 1, 12, f'{where}.idle')]
  if value.get('night') is not None:
    night = _list(value['night'], 2, 2, f'{where}.night')
    if 'sleep' not in clips:
      _bad(f'{where}.night: needs a clip with the name sleep')
    out['night'] = [_whole(h, 0, 23, f'{where}.night') for h in night]
    if night[0] == night[1]:
      _bad(f'{where}.night: ends at another hour than it starts')
  if value.get('mode') is not None and _mode(value['mode'], clips, f'{where}.mode') != 'auto':
    out['mode'] = value['mode']
  if value.get('actions') is not None:
    out['actions'] = [_action(a, clips, f'{where}.actions[{i}]')
                      for i, a in enumerate(_list(value['actions'], 1, 4, f'{where}.actions'))]
  if len(dumps(out).encode('utf-8')) > RUNWAY_MAX_BYTES:
    raise ApiError(413, 'too_large', 'a runway holds up to 12 KB')
  return out


def _doc_widget_ids(doc):
  """Collect distinct target widget message IDs referenced anywhere in a validated bar doc."""
  ids = set()
  if not isinstance(doc, dict):
    return ids

  def scan(obj):
    if not isinstance(obj, dict):
      return
    for field in ('lead', 'text', 'end'):
      pieces = obj.get(field)
      if not isinstance(pieces, list):
        continue
      for piece in pieces:
        if isinstance(piece, dict):
          for ref in (piece, piece.get('meter'), piece.get('of'), piece.get('mark')):
            if isinstance(ref, dict) and type(ref.get('widget')) is int:
              ids.add(ref['widget'])

  for frame in doc.get('frames') or ():
    scan(frame)
    if isinstance(frame, dict):
      scan(frame.get('sub'))
      short = frame.get('short')
      scan(short)
      if isinstance(short, dict):
        scan(short.get('sub'))
      scan(frame.get('min'))
  for row in doc.get('rows') or ():
    scan(row)
  return ids


def check_line(value):
  """Return the line in its one stored form (defaults left out, fixed field order), or raise bad_line or too_large."""
  _only(value, ('v', 'frames', 'rows', 'runway'), 'line')
  if type(value.get('v')) is not int or value['v'] != 1:
    _bad('line: starts with v: 1')
  frames, rows, runway = value.get('frames'), value.get('rows'), value.get('runway')
  least = 1 if runway is None else 0               # a figure needs no words
  if frames is None and not least:
    frames = []                                    # and is stored with an empty list, which boards from before can read
  if not isinstance(frames, list) or not least <= len(frames) <= BAR_MAX_FRAMES:
    _bad(f'frames: 1 to {BAR_MAX_FRAMES}')
  if rows is not None and (not isinstance(rows, list) or len(rows) > BAR_MAX_ROWS):
    _bad(f'rows: up to {BAR_MAX_ROWS}')
  out = {'v': 1, 'frames': [_frame(f, f'frames[{i}]') for i, f in enumerate(frames)]}
  for i, frame in enumerate(out['frames'][1:], 1):
    if 'from' not in frame or frame['from'] <= out['frames'][i - 1].get('from', 0):
      _bad(f'frames[{i}].from: frames are in time order')
  if rows:
    out['rows'] = [_row(r, f'rows[{i}]') for i, r in enumerate(rows)]
  if len(_doc_widget_ids(out)) > BAR_MAX_WIDGET_REFS:
    _bad(f'line: at most {BAR_MAX_WIDGET_REFS} distinct widgets')
  if len(dumps(out).encode('utf-8')) > BAR_MAX_BYTES:
    raise ApiError(413, 'too_large', 'a header line holds up to 4 KB')
  if runway is not None:
    out['runway'] = _runway(runway, 'runway')
  return out


# === 2. Which widgets are on ===

class AtriumBarMixin:
  """Owner-only: turn a widget's header line on or off, refresh it, and read what may be shown."""

  def _init_atrium_bar(self):
    self._atrium_bar_rl = LoginThrottle(max_failures=BAR_RATE_PER_MIN, window_sec=60, clock=self.now)

  @staticmethod
  def _atrium_bar_rev(c):
    row = c.execute("SELECT value FROM meta WHERE key='atrium_bar_rev'").fetchone()
    return int(row[0]) if row else 0

  @staticmethod
  def _atrium_bar_count(c):
    return c.execute('SELECT COUNT(*) FROM atrium_bar').fetchone()[0]

  @staticmethod
  def _doc_references_widget(doc_json, mid):
    if not doc_json:
      return False
    try:
      doc = loads(doc_json)
    except (TypeError, ValueError):
      return False
    return mid in _doc_widget_ids(doc)

  @classmethod
  def _atrium_bar_has(cls, c, mid):
    if c.execute('SELECT 1 FROM atrium_bar WHERE message_id=?', (mid,)).fetchone() is not None:
      return True
    for row in c.execute('SELECT doc_json FROM atrium_bar WHERE doc_json IS NOT NULL').fetchall():
      if cls._doc_references_widget(row['doc_json'], mid):
        return True
    return False

  @staticmethod
  def _atrium_bar_stored(doc):
    """A line as it is stored: its words, and its figure."""
    if doc is None:
      return None, None
    return dumps({k: v for k, v in doc.items() if k != 'runway'}), dumps(doc['runway']) if 'runway' in doc else None

  @staticmethod
  def _atrium_bar_line(row):
    """The other way round. Checked again, so what is shown never depends on what an older server has let through."""
    if row['doc_json'] is None:
      return None
    try:
      doc = loads(row['doc_json'])
      if row['runway_json'] is not None:
        doc['runway'] = loads(row['runway_json'])
      return check_line(doc)
    except (ApiError, TypeError, ValueError):     # one damaged line never hides the others
      return None

  @staticmethod
  def _atrium_bar_set_runway(c, mid, runway):
    if runway is None:
      c.execute('DELETE FROM meta WHERE key=?', (f'{RUNWAY_KEY}{mid}',))
    else:
      c.execute('INSERT OR REPLACE INTO meta(key, value) VALUES (?,?)', (f'{RUNWAY_KEY}{mid}', runway))

  def _atrium_bar_changed(self, c):
    """Tell the Owner's other tabs that something changed. The event carries no text, and atrium_rev stays as it is."""
    # A figure goes with its widget, whether that was turned off, cancelled or has made room for another.
    c.execute('DELETE FROM meta WHERE key GLOB ? AND NOT EXISTS (SELECT 1 FROM atrium_bar b WHERE meta.key=? || b.message_id)',
              (RUNWAY_KEY + '*', RUNWAY_KEY))
    c.execute("INSERT INTO meta(key, value) VALUES ('atrium_bar_rev', '1') "
              'ON CONFLICT(key) DO UPDATE SET value=CAST(value AS INTEGER) + 1')
    self.events.append(c, 'atrium', rev=self._atrium_rev(c), count=self._atrium_total_item_count(c),
                       icons_rev=self._atrium_icons_rev(c), bar_rev=self._atrium_bar_rev(c))

  def _atrium_bar_owner(self, c, actor):
    live, role = self._atrium_actor_role(c, actor)
    if role != 'owner':
      raise ApiError(403, 'owner_only', 'the header bar is Owner-only')
    return live

  _BAR_WIDGET_SQL = (
    'SELECT b.message_id, b.sort_key, b.doc_json, b.enabled_at, b.updated_at, w.title, w.ended, wn.name AS custom_name, '
    f"(SELECT value FROM meta WHERE key='{RUNWAY_KEY}' || b.message_id) AS runway_json, "
    'w.original_creator_principal_id, w.author_principal_id, m.sender_id, m.conversation_id, m.state, '
    'oc.kind AS oc_kind, oc.handle AS oc_handle, oc.display_name AS oc_display_name, '
    'au.kind AS au_kind, au.handle AS au_handle, au.display_name AS au_display_name, '
    'sn.kind AS sn_kind, sn.handle AS sn_handle, sn.display_name AS sn_display_name '
    'FROM widget_states w JOIN messages m ON m.id=w.message_id '
    '%s JOIN atrium_bar b ON b.message_id=w.message_id '
    'LEFT JOIN widget_names wn ON wn.message_id=w.message_id '
    'LEFT JOIN principals oc ON oc.id=w.original_creator_principal_id '
    'LEFT JOIN principals au ON au.id=w.author_principal_id '
    'LEFT JOIN principals sn ON sn.id=m.sender_id ')

  def _atrium_bar_refusal(self, c, live, row):
    """Why this widget may not be in the header right now, or None. Asked on every read, not only when it is turned on."""
    if row is None or row['state'] == 'cancelled':
      return ApiError(404, 'no_widget', 'widget not found')
    try:
      self._widget_access(c, live, row['conversation_id'], post=False, include_all=True)
    except ApiError:
      return ApiError(404, 'no_widget', 'widget not found')
    if _guest_widget_info(row)[0]:
      return ApiError(403, 'guest_widget', 'a widget written by a Guest cannot be in the header bar')
    if row['ended']:
      return ApiError(409, 'widget_ended', 'this widget has ended')
    return None

  def _atrium_bar_rows(self, c, live):
    """Rows in the Owner's order as (row, may be shown)."""
    rows = c.execute(self._BAR_WIDGET_SQL % '' + 'ORDER BY b.sort_key, b.message_id').fetchall()
    return [(r, self._atrium_bar_refusal(c, live, r) is None) for r in rows]

  def _atrium_bar_view(self, c, live):
    items = []
    for row, shown in self._atrium_bar_rows(c, live):
      if not shown:
        continue
      items.append({
        'message_id': row['message_id'],
        'conversation_id': row['conversation_id'],
        'title': row['custom_name'] if row['custom_name'] is not None else row['title'],
        'doc': self._atrium_bar_line(row),
        'updated_at': row['updated_at'],
      })
    return {'rev': self._atrium_bar_rev(c), 'items': items}

  def _atrium_bar_write(self, actor, data, fields, change):
    """Run one Owner change in a transaction and return the bar as it is afterwards."""
    if not isinstance(data, dict) or any(k not in fields for k in data):
      raise ApiError(422, 'bad_atrium_bar', 'unknown field')
    key = ('atrium_bar', actor['id'])
    wait = self._atrium_bar_rl.retry_after([key])
    if wait:
      raise ApiError(429, 'rate_limited', 'too many header bar changes', retry_after=wait)
    self._atrium_bar_rl.fail([key])
    with self.db.tx() as c:
      live = self._atrium_bar_owner(c, actor)
      before = self._atrium_bar_rev(c)
      if change(c, live):
        self._atrium_bar_changed(c)
      view = self._atrium_bar_view(c, live)
    if view['rev'] != before:
      self.events.notify()
    return {'bar': view}

  def _atrium_bar_save(self, c, mid, doc, now):
    """Keep a line for a widget that is on. Return True when it differs from the one before."""
    words, runway = self._atrium_bar_stored(doc)
    row = c.execute('SELECT doc_json, updated_at, (SELECT value FROM meta WHERE key=?) AS runway_json FROM atrium_bar '
                    'WHERE message_id=?', (f'{RUNWAY_KEY}{mid}', mid)).fetchone()
    if (row['doc_json'], row['runway_json']) != (words, runway):
      c.execute('UPDATE atrium_bar SET doc_json=?, updated_at=? WHERE message_id=?', (words, now, mid))
      self._atrium_bar_set_runway(c, mid, runway)
      return True
    if now - row['updated_at'] >= BAR_TOUCH_SEC:
      c.execute('UPDATE atrium_bar SET updated_at=? WHERE message_id=?', (now, mid))
    return False

  def atrium_bar_on(self, actor, mid, data):
    """Turn a widget on. Without "doc" the line stays as it is, or empty for a widget that was off."""
    mid = _pos_int(mid, 'bad_message_id')
    doc = check_line(data['doc']) if isinstance(data, dict) and data.get('doc') is not None else None

    def change(c, live):
      now = self.now()
      row = c.execute(self._BAR_WIDGET_SQL % 'LEFT' + 'WHERE w.message_id=?', (mid,)).fetchone()
      refusal = self._atrium_bar_refusal(c, live, row)
      if refusal is not None:
        raise refusal
      if row['sort_key'] is not None:
        return 'doc' in data and self._atrium_bar_save(c, mid, doc, now)
      rows = self._atrium_bar_rows(c, live)
      if len(rows) >= BAR_MAX_ON:                 # a widget that can no longer be shown does not hold a place
        for old, shown in rows:
          if not shown:
            c.execute('DELETE FROM atrium_bar WHERE message_id=?', (old['message_id'],))
        if sum(shown for _row_, shown in rows) >= BAR_MAX_ON:
          raise ApiError(409, 'bar_full', f'up to {BAR_MAX_ON} widgets can be in the header bar', max=BAR_MAX_ON)
      last = c.execute('SELECT COALESCE(MAX(sort_key), 0) FROM atrium_bar').fetchone()[0]
      words, runway = self._atrium_bar_stored(doc)
      c.execute('INSERT INTO atrium_bar(message_id, sort_key, doc_json, enabled_at, updated_at) VALUES (?,?,?,?,?)',
                (mid, last + BAR_SORT_STEP, words, now, now))
      self._atrium_bar_set_runway(c, mid, runway)
      return True

    return self._atrium_bar_write(actor, data, ('doc',), change)

  def atrium_bar_refresh(self, actor, mid, data):
    """Replace the line of a widget that is on; null empties it. A tab that has not heard it is off cannot turn it on."""
    mid = _pos_int(mid, 'bad_message_id')
    if not isinstance(data, dict) or 'doc' not in data:
      raise ApiError(422, 'bad_atrium_bar', 'doc is required; null means no line')
    doc = check_line(data['doc']) if data['doc'] is not None else None

    def change(c, live):
      row = c.execute(self._BAR_WIDGET_SQL % '' + 'WHERE w.message_id=?', (mid,)).fetchone()
      if row is None or self._atrium_bar_refusal(c, live, row) is not None:
        raise ApiError(409, 'bar_off', 'this widget is not in the header bar')
      return self._atrium_bar_save(c, mid, doc, self.now())

    return self._atrium_bar_write(actor, data, ('doc',), change)

  def atrium_bar_off(self, actor, mid):
    mid = _pos_int(mid, 'bad_message_id')
    return self._atrium_bar_write(
      actor, {}, (), lambda c, _live: c.execute('DELETE FROM atrium_bar WHERE message_id=?', (mid,)).rowcount > 0)

  def atrium_bar_order(self, actor, data):
    """Put the shown widgets in this order. The first one is next to the apps and gives way last."""
    ids = data.get('message_ids') if isinstance(data, dict) else None
    if not isinstance(ids, list) or not all(type(i) is int for i in ids):
      raise ApiError(422, 'bad_atrium_bar', 'message_ids is a list of message numbers')

    def change(c, live):
      rows = self._atrium_bar_rows(c, live)
      shown = [r['message_id'] for r, ok in rows if ok]
      if sorted(ids) != sorted(shown):
        raise ApiError(409, 'stale_bar', 'the widgets in the header bar have changed')
      if ids == shown:
        return False
      hidden = [r['message_id'] for r, ok in rows if not ok]
      for i, mid in enumerate(ids + hidden, 1):
        c.execute('UPDATE atrium_bar SET sort_key=? WHERE message_id=?', (i * BAR_SORT_STEP, mid))
      return True

    return self._atrium_bar_write(actor, data, ('message_ids',), change)
