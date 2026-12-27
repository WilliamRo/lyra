"""Task #533: matching brush validation, pen tracking on the actual animation clock, and teardown."""
import copy
import json
import unittest

import test_task461_atrium_bar as bar
import test_task514_runway as runway
import test_task517_runway_v2 as props
from lyra_server.atrium_bar import check_line
from lyra_server.db import dumps


class BrushTests(unittest.TestCase):
  browser = bar.RuleTests.browser
  play = runway.RunwayMotionTests.play

  def test_shape_bounds_and_canonical_form(self):
    fig = copy.deepcopy(props.FULL)
    brush = fig['props']['sum']['brush'] = {
      'timing': [[1, 20000], [2, 3]], 'pressure': [[16, 1], [1] * 24], 'aim': [1, 2], 'shape': 0, 'reach': 48}
    doc = runway.line(fig)
    kept = dumps(check_line(doc))
    self.assertEqual(self.browser('done(JSON.stringify(line.check(%s)));' % json.dumps(doc)), kept)
    self.assertEqual(dumps(check_line(json.loads(kept))), kept)
    self.assertEqual(check_line(doc)['runway']['props']['sum']['brush'], brush)
    invalid = [('shape', i) for i in (-1, 2, 3, True, 0.5)] + [('reach', i) for i in (None, 0, 49, '1')]
    invalid += [('aim', a) for a in ([0, 1], [2, 1], [1, 3], [2], [])]
    invalid += [('pressure', p) for p in ([], [[1, 2]], [[1], [2, 3]], [[1, 2], [1] * 25], [[0, 3], [1, 2]], [[1, 2], [17, 2]])]
    invalid += [('timing', t) for t in ([[1, 2]], [[1, 2], [0, 4]], [[1, 2], [2, 20001]], [[2, 3, 4], [1, 2]])]
    invalid.append(('path', 'M1 2'))
    bad = [runway.changed(('props', 'sum', 'brush', k), value, fig) for k, value in invalid]
    bad += [runway.changed(('props', 'sum', 'ms'), None, fig), runway.changed(('props', 'ball', 'brush'), brush, fig)]
    docs = [runway.line(item) for item in bad]
    expected = [runway.refusal(item) for item in docs]
    self.assertTrue(all(expected))
    self.assertEqual(self.browser(runway.RunwayRuleTests.SAID + 'done(%s.map(say));' % json.dumps(docs)), expected)

  def test_nib_contact_lift_and_release(self):
    out = self.play(r"""
    const w = placed({ hour: 12 }), s = { steps: [{ wait: 3000, props: { pen: [[0, 0]] } }] };
    const pen = { size: [36, 12], fill: 'ink', strokes: [[0, 0, 64, 0], [80, 0, 120, 0]], ms: 2000,
      brush: { shape: 3, reach: 40, aim: [0, 1], pressure: [[2, 8, 2], [2, 4]], timing: [[1, 1], [1, 1]] } };
    const fig = line.check({ v: 1, runway: busy({props: {pen}}, { draw: s }) }).runway;
    w.fig.show(fig, 'Block'); w.run(50);
    const paths = w.fig.btn.kids[0].kids, rest = paths[3].attrs.d;
    const r = played(w, 'draw', () => [paths[3].attrs.d, paths[0].attrs.transform, w.out()[0]?.d], 4600);
    const at = ms => r.rows.find(q => q[0] >= ms);
    const xy = path => path.match(/-?[\d.]+/g).map(Number);
    const tip = ms => xy(at(ms)[1]).slice(48, 50);
    const touching = r.rows.filter(q => q[0] > 150 && q[0] < 545).every(q =>
      Math.abs(xy(q[1])[48] - Math.max(...xy(q[3]).filter((_, i) => !(i % 2)))) < .02 && xy(q[1])[49] === 64);
    done([touching, at(675)[3] === at(900)[3], tip(815), at(825)[2]?.startsWith('rotate('),
          at(1390)[3].split('Z').length - 1, at(2200)[1] === rest, at(2200)[2], r.left,
          at(900)[3].includes('32.00 4.00')]);""")
    self.assertTrue(out[0] and out[1], out)
    self.assertTrue(64 < out[2][0] < 80 and out[2][1] < 64, out)
    self.assertEqual(out[3:], [True, 2, True, None, 0, True])

  def test_cut_and_legacy_pen(self):
    out = self.play("""
    const run = (reach, calm) => {
      const w = placed({ calm }), fig = busy();
      fig.props.sum.brush = { shape: 3, reach, aim: [0, 2] };
      w.fig.show(line.check({ v: 1, runway: fig }).runway, 'Block'); w.run(50);
      w.fig.act({ scene: 'sum' }); w.run(875);
      const paths = w.fig.btn.kids[0].kids;
      const moving = !!paths[1].attrs.transform, d = w.out()[0]?.d || '';
      w.fig.pause(true); w.fig.pause(false); w.run(1200);
      return [moving, d.includes('NaN'), /^M[^L]+L/.test(d), !!paths[1].attrs.transform, w.out().length, w.drawn().includes('NaN')];
    };
    done([run(48, false), run(1, false), run(48, true)]);""")
    self.assertEqual(out, [[True, False, True, False, 0, False], [False, False, True, False, 0, False],
                           [False, False, False, False, 0, False]])
