"""Task #533: matching brush validation, pen tracking on the actual animation clock, and teardown."""
import copy
import json
import unittest

import test_task461_atrium_bar as bar
import test_task514_runway as runway
import test_task517_runway_v2 as props
from lyra_server.atrium_bar import RUNWAY_MAX_BYTES, check_line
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

  def test_curve_rule_parity(self):
    fig = copy.deepcopy(props.FULL)
    fig['curve'] = [-100.0, 100]
    fig['props']['sum']['brush'] = {'curve': [-0.0, 0], 'reach': 32, 'shape': 0}
    doc = runway.line(fig)
    kept = dumps(check_line(doc))
    self.assertEqual(self.browser('done(JSON.stringify(line.check(%s)));' % json.dumps(doc)), kept)
    self.assertEqual(dumps(check_line(json.loads(kept))), kept)
    self.assertEqual(check_line(doc)['runway']['props']['sum']['brush']['curve'], [0, 0])
    self.assertEqual(check_line(doc)['runway']['curve'], [-100, 100])
    invalid = (None, [], [1], [0, 1, 2], [0, 101], [-101, 0], ['0', 1], [0, False], [1.5, 0], {'x': 1}, 'M1 2')
    bad = [runway.line(runway.changed(path, v, fig)) for path in (('curve',), ('props', 'sum', 'brush', 'curve')) for v in invalid]
    bad += [runway.line(dict(props.FULL, curve=[0, 0])), runway.line(runway.changed(('props', 'sum', 'curve'), [1, 1], fig))]
    expected = [runway.refusal(item) for item in bad]
    self.assertTrue(all(expected))
    self.assertEqual(self.browser(runway.RunwayRuleTests.SAID + 'done(%s.map(say));' % json.dumps(bad)), expected)
    for n in (float('inf'), float('-inf'), float('nan')):
      self.assertRegex(runway.refusal(runway.line(dict(fig, curve=[n, 0]))), '^bad_line: ')
    self.assertTrue(self.browser(runway.RunwayRuleTests.SAID + """
    const doc = %s;
    done([Infinity, -Infinity, NaN, undefined].every(n => {
      doc.runway.curve = [0, n]; return /^bad_line: /.test(say(doc));
    }));""" % json.dumps(doc)))

  def test_shared_curve_counts_against_the_existing_byte_cap(self):
    fig = runway.wide_figure(40, 134, 3)
    fig['props'] = {'pen': {'size': [4, 4], 'fill': 'ink', 'strokes': [[1, 1, 3, 3]], 'ms': 600,
                            'brush': {'shape': 0, 'reach': 12}}}
    fig['actions'] = [{'text': 'x', 'mode': 'rest', 'off': 'x'} for _ in range(4)]
    doc = runway.line(fig)
    fig['curve'] = [10, 10]
    for button in fig['actions']:
      for key in ('text', 'off'):
        button[key] += 'x' * min(39, RUNWAY_MAX_BYTES - len(dumps(fig)))
    self.assertEqual(len(dumps(check_line(doc)['runway'])), RUNWAY_MAX_BYTES)
    self.assertEqual(self.browser('done(JSON.stringify(line.check(%s).runway).length);' % json.dumps(doc)), RUNWAY_MAX_BYTES)
    fig['curve'][0] = -10
    self.assertRegex(runway.refusal(doc), '^too_large: ')
    self.assertRegex(self.browser(runway.RunwayRuleTests.SAID + 'done(say(%s));' % json.dumps(doc)), '^too_large: ')

  def test_authored_spine_and_legacy_motion(self):
    out = self.play(r"""
    const draw = (curve, override) => {
      const w = placed({ hour: 12 });
      const brush = { shape: 3, reach: 40, aim: [0, 1], timing: [[2, 1], [2, 1]], pressure: [[2, 8], [8, 2]] };
      if (override) brush.curve = override;
      const pen = { size: [36, 12], fill: 'ink', strokes: [[0, 0, 64, 0], [80, 0, 120, 0]], ms: 2000, brush };
      const fig = busy({props: {pen}}, { draw: {steps: [{wait: 3000, props: {pen: [[0, 0]]}}]} });
      if (curve) fig.curve = curve;
      w.fig.show(line.check({v: 1, runway: fig}).runway, 'Block'); w.run(50);
      const path = w.fig.btn.kids[0].kids[3], rest = path.attrs.d;
      const r = played(w, 'draw', () => [path.attrs.d, w.out()[0]?.d, w.fig.btn.kids[0].kids[0].attrs.transform], 4600);
      const at = ms => r.rows.find(q => q[0] >= ms)[1];
      const spine = ms => {
        const a = at(ms).match(/-?[\d.]+/g).map(Number);
        return [0, 6, 12, 18, 24].map(j => [0, 1].map(k => (a[2*j+k] + a[2*(49-j)+k])/2));
      };
      return { at, spine, marks: r.rows.map(q => q.slice(2)), released: at(2200) === rest && !r.left };
    };
    const old = draw(), straight = draw([0, 0]), arc = draw([20, 20]), wave = draw([20, 20], [-40, 40]);
    const all = [old, straight, arc, wave];
    done([all.map(a => a.spine(400)), all.map(a => a.spine(845)[4]),
          all.every(a => a.released && JSON.stringify(a.marks) === JSON.stringify(old.marks)),
          draw([20, 20], [0, 0]).at(400) === straight.at(400)]);""")
    paths, lifted, same_marks, override = out
    self.assertTrue(same_marks and override)
    self.assertTrue(all(p == lifted[0] for p in lifted))
    self.assertLess(lifted[0][1], 64)
    # The unchanged v4 arc at this point on the test clock.
    self.assertAlmostEqual(paths[0][2][0], 65.61, delta=.02)
    self.assertAlmostEqual(paths[0][2][1], 9.64, delta=.02)
    (x, y), (tx, ty) = paths[0][0], paths[0][-1]
    for path, (a, b) in zip(paths[1:], [(0, 0), (20, 20), (-40, 40)]):
      for (px, py), t in zip(path, (0, .25, .5, .75, 1)):
        normal = 3 * (1 - t) * t * ((1 - t) * a + t * b) / 100
        self.assertAlmostEqual(px, x + (tx - x) * t - (ty - y) * normal, delta=.02)
        self.assertAlmostEqual(py, y + (ty - y) * t + (tx - x) * normal, delta=.02)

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

  def test_curve_respects_pose_fallbacks(self):
    out = self.play("""
    const run = (reach, rotate, turn, calm) => {
      const w = placed({ calm }), stops = [[0, 0]];
      if (rotate) stops.push([0, 0, 100, 90]);
      const steps = [{ wait: 450, props: { pen: stops } }];
      if (turn) steps.push({ turn: true });
      steps.push({ wait: 2400 });
      const brush = { shape: 3, reach, curve: [-100, 100], aim: [0, 1] };
      const pen = { size: [36, 12], fill: 'ink', strokes: [[0, 0, 64, 0]], ms: 3000, brush };
      const fig = busy({ props: {pen} }, { draw: {steps} });
      w.fig.show(line.check({ v: 1, runway: fig }).runway, 'Block'); w.run(50);
      const paths = w.fig.btn.kids[0].kids;
      w.fig.act({ scene: 'draw' }); w.run(1900);
      return [paths[3].attrs.d.includes('L'), !!paths[0].attrs.transform, w.side(), !!w.out().length];
    };
    done([run(48), run(1), run(48, true), run(48, false, true), run(48, false, false, true)]);""")
    self.assertEqual(out, [[True, True, 1, True], [False, False, 1, True], [False, False, 1, True],
                           [False, False, -1, True], [False, False, 1, False]])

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
