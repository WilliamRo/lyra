"""Closed, finite geometry for the trusted screen renderer. No DOM instructions."""
import re
import unicodedata

from .events import ApiError
from .guest_redact import mask_credentials


ID_PATTERN = r'[a-zA-Z0-9_-]{1,64}'
GROUP_PATTERN = r'[A-Za-z0-9_.-]{1,32}'
CLEAR_PATTERN = f'(?:{ID_PATTERN}|{GROUP_PATTERN})'


def valid_id(value, pattern=ID_PATTERN):
  return isinstance(value, str) and re.fullmatch(pattern, value)


def plain(value, limit):
  return (isinstance(value, str) and 0 < len(value) <= limit and value.strip()
          and not any(ch in '<>\u2028\u2029' or unicodedata.category(ch)[0] == 'C' for ch in value)
          and value == mask_credentials(value))


def coords(v, n):
  return isinstance(v, list) and len(v) == n and all(type(x) in (int, float) and 0 <= x <= 1 for x in v)


def box(v):
  return (coords(v, 4) and v[2] > 0 and v[3] > 0 and v[0]+v[2] <= 1.000001 and v[1]+v[3] <= 1.000001)


def view_id(v):
  # IDs assigned by the host adapter, never selectors or widget-provided names.
  return isinstance(v, str) and re.fullmatch(r'(?:v[1-9]\d{0,2}|S[1-9]\d{0,2}(?:T[1-9]\d{0,2})?|fig-[1-9]\d{0,2})', v, re.ASCII)


def anchor(v):
  return isinstance(v, str) and (re.fullmatch(r'[mwtpec]:[1-9][0-9]{0,17}', v) or view_id(v))


def vector(mark):
  if not isinstance(mark, dict):
    return False
  kind = mark.get('kind')
  allowed = {'kind'}
  if 'group' in mark:
    if not valid_id(mark['group'], GROUP_PATTERN):
      return False
    allowed.add('group')
  if 'anchor' in mark:
    if not anchor(mark['anchor']):
      return False
    allowed.add('anchor')
  if kind in ('circle', 'box', 'highlight'):
    return (set(mark) == allowed | {'box'} and box(mark['box'])) or (set(mark) == allowed and 'anchor' in mark)
  if kind in ('freehand', 'arrow'):
    points = mark.get('points')
    return (set(mark) == allowed | {'points'} and isinstance(points, list)
            and (len(points) == 3 if kind == 'arrow' else 2 <= len(points) <= 128)
            and all(coords(p, 2) for p in points))
  return (kind == 'callout' and set(mark) == allowed | {'at', 'text'}
          and coords(mark['at'], 2) and plain(mark['text'], 120))


def navigation(w):
  if not isinstance(w, dict):
    return False
  keys = {'conv_id', 'msg_id', 'verb'}
  if not all(type(w.get(k)) is int and 0 < w[k] < 2**63 for k in ('conv_id', 'msg_id')):
    return False
  if w.get('verb') in ('go', 'box'):
    if not view_id(w.get('view_id')):
      return False
    keys.add('view_id')
  elif w.get('verb') != 'outline':
    return False
  if 'frame_gen' in w:
    keys.update(('bundle_sha256', 'frame_gen'))
    sha = w.get('bundle_sha256')
    if not (type(w['frame_gen']) is int and 0 < w['frame_gen'] < 2**53 and
            isinstance(sha, str) and re.fullmatch('[a-f0-9]{64}', sha)):
      return False
  return keys == w.keys()


def validate(op, fields):
  if ((op == 'draw' and not vector(fields.get('mark'))) or
      (op == 'clear_mark' and not valid_id(fields.get('mark_id'), CLEAR_PATTERN)) or
      (op == 'widget_nav' and not navigation(fields.get('widget')))):
    raise ApiError(422, 'invalid_params', 'Invalid screen operation arguments.')
