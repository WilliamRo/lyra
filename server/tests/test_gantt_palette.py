"""Gantt v2 palette gate (Task #210): contrast floors and CSS <-> JS token sync."""
import json
import re
import unittest
from pathlib import Path

STATIC = Path(__file__).resolve().parents[1] / 'lyra_server' / 'static'
CSS = (STATIC / 'task-gantt.css').read_text(encoding='utf-8')
JS = (STATIC / 'task-gantt.js').read_text(encoding='utf-8')


def _lum(hex_):
  h = hex_.lstrip('#')
  c = [int(h[i:i + 2], 16) / 255 for i in (0, 2, 4)]
  c = [x / 12.92 if x <= 0.03928 else ((x + 0.055) / 1.055) ** 2.4 for x in c]
  return 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2]


def contrast(a, b):
  hi, lo = sorted((_lum(a), _lum(b)), reverse=True)
  return (hi + 0.05) / (lo + 0.05)


def _css_tokens():
  """--tg-* light-dark(#a, #b) tokens -> {name: (light, dark)}."""
  out = {}
  for m in re.finditer(r'--(tg-[a-z0-9-]+):\s*light-dark\((#[0-9a-fA-F]{6}),\s*(#[0-9a-fA-F]{6})\)', CSS):
    out[m.group(1)] = (m.group(2).lower(), m.group(3).lower())
  return out


def _js_tokens():
  start = JS.index('var PALETTE_TOKENS = {')
  end = JS.index('\n  };', start) + 4
  body = JS[start + len('var PALETTE_TOKENS = '):end].rstrip(';')
  body = re.sub(r"'([^']*)'", r'"\1"', body)
  body = re.sub(r'(?m)^(\s*)([A-Za-z_]\w*):', r'\1"\2":', body)
  body = re.sub(r'\{\s*(bg|stroke|text):', lambda m: '{"' + m.group(1) + '":', body)
  body = re.sub(r',\s*(bg|stroke|text):', lambda m: ', "' + m.group(1) + '":', body)
  body = re.sub(r',(\s*[}\]])', r'\1', body)
  return json.loads(body)


CSS_T = _css_tokens()
JS_T = _js_tokens()
STAGES = ('intake', 'spec', 'build', 'review', 'qa', 'release', 'blocked', 'other')


class GanttPaletteTests(unittest.TestCase):
  def test_css_js_stage_sync(self):
    for i, theme in enumerate(('light', 'dark')):
      for s in STAGES:
        self.assertEqual(CSS_T['tg-stage-' + s][i], JS_T[theme]['stages'][s].lower(), f'{theme} {s}')
        edge = (JS_T[theme]['edges'] or JS_T[theme]['stages'])[s].lower()
        self.assertEqual(CSS_T['tg-stage-%s-edge' % s][i], edge, f'{theme} {s} edge')

  def test_css_js_chip_marker_sync(self):
    for i, theme in enumerate(('light', 'dark')):
      for tone, c in JS_T[theme]['chips'].items():
        for key, css_key in (('bg', 'bg'), ('stroke', 'bd'), ('text', 'fg')):
          self.assertEqual(CSS_T[f'tg-chip-{tone}-{css_key}'][i], c[key].lower(), f'{theme} {tone} {key}')
      for k, v in JS_T[theme]['markers'].items():
        self.assertEqual(CSS_T['tg-marker-' + k][i], v.lower(), f'{theme} marker {k}')

  def test_bar_text_contrast_aa(self):
    for theme in ('light', 'dark'):
      ink = JS_T[theme]['barText']
      for s in STAGES:
        r = contrast(ink, JS_T[theme]['stages'][s])
        self.assertGreaterEqual(r, 4.5, f'{theme} {s} bar ink {r:.2f}')

  def test_bar_edge_separates_from_card(self):
    # Light bars separate by fill; dark fills are close to the card, so the 1px edge must carry 3:1.
    for s in STAGES:
      self.assertGreaterEqual(contrast(JS_T['light']['stages'][s], JS_T['light']['card']), 3.0, f'light {s}')
      self.assertGreaterEqual(contrast(JS_T['dark']['edges'][s], JS_T['dark']['card']), 3.0, f'dark {s} edge')

  def test_chip_text_contrast_aa(self):
    for theme in ('light', 'dark'):
      for tone, c in JS_T[theme]['chips'].items():
        r = contrast(c['text'], c['bg'])
        self.assertGreaterEqual(r, 4.5, f'{theme} {tone} chip {r:.2f}')

  def test_marker_contrast_aa(self):
    for theme in ('light', 'dark'):
      for k, v in JS_T[theme]['markers'].items():
        r = contrast(v, JS_T[theme]['card'])
        self.assertGreaterEqual(r, 4.5, f'{theme} marker {k} {r:.2f}')

  def test_release_distinct_from_review(self):
    for theme in ('light', 'dark'):
      st = JS_T[theme]['stages']
      self.assertNotEqual(st['release'], st['review'])
      # umber: red channel dominates blue by a clear margin; teal: blue/green dominate red.
      r, g, b = (int(st['release'][i:i + 2], 16) for i in (1, 3, 5))
      self.assertGreater(r - b, 40, f'{theme} release is not warm')


if __name__ == '__main__':
  unittest.main()
