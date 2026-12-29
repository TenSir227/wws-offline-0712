# coding: utf-8
"""Pure synthetic tests for carrier aim modifiers and drop readouts.

Runs with Python 3 or Python 2.7 without the game client or exported data.
"""
import os
import re
import sys
import types
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SERVER = os.path.join(ROOT, 'server')


def _load_port_modifiers():
    """Load port_modifiers.py with tiny stub modules (no game data needed)."""
    saved = {}
    for name in ('port_ships', 'arena_effects'):
        saved[name] = sys.modules.get(name)
    ps = types.ModuleType('port_ships')
    ps.SHIPS = {}
    ps.SUPERSHIPS = set()
    ps.PACKAGE = {}
    ae = types.ModuleType('arena_effects')
    ae.CATALOG = {'ships': {}}
    ae.PLAYER_MAIN_DISPERSION = 1.0
    sys.modules['port_ships'] = ps
    sys.modules['arena_effects'] = ae
    try:
        path = os.path.join(SERVER, 'port_modifiers.py')
        with open(path, 'rb') as stream:
            raw = stream.read()
        source = raw.decode('utf-8') if sys.version_info[0] >= 3 else raw
        mod = types.ModuleType('_test_port_modifiers')
        if sys.version_info[0] >= 3:
            mod.__dict__['long'] = int
        exec(compile(source, path, 'exec'), mod.__dict__)
        return mod
    finally:
        for name, old in saved.items():
            if old is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = old


def _load_air_helpers():
    """Execute the pure helper functions from arena_air.py without game data."""
    with open(os.path.join(SERVER, 'arena_air.py'), 'rb') as stream:
        source = stream.read().decode('utf-8')
    ns = {
        'math': __import__('math'),
        'xrange': range,
        'SCALE': 2.61 * 1.852 / 3.6 / 15.,
        'FORMATION_ORIGIN': 0.,
        'TORPEDO_SLOTS': {'TestTri': [(-1., -2.), (-1., 0.), (-1., 2.)]},
        'shift': lambda pos, yaw, fwd, across=0., y=0.: (
            pos[0] + across, pos[1] + y, pos[2] + fwd),
        'direction': lambda a, b: 0.,
    }
    block = re.search(
        r'(def _blend\(.*?)(?=\n\ndef _launch\()',
        source,
        re.S,
    )
    assert block, 'Could not locate helper block in arena_air.py'
    exec(compile(block.group(1), 'arena_air_helpers.py', 'exec'), ns)
    return ns, source


class CarrierAimTests(unittest.TestCase):
    def setUp(self):
        self.air, self.air_source = _load_air_helpers()
        self.pm = _load_port_modifiers()
        self.dive = {
            'ellipse': [(20., 40.), (10., 20.)],
            'disruptedEllipse': [(40., 80.), (20., 40.)],
        }
        self.torp = {
            'formation': 'TestTri',
            'interval': [0.5, 0.5],
            'attack': 1.,
            'spread': [40., 20.],
            'disruptedSpread': [80., 40.],
            'depth': 0.5,
            'aimDistance': 100.,
            'arming': 3.4,
            'speed': 34.,
        }

    def test_blend_scalar_and_pair(self):
        blend = self.air['_blend']
        self.assertAlmostEqual(blend(10., 20., 0.), 10.)
        self.assertAlmostEqual(blend(10., 20., 0.5), 15.)
        self.assertAlmostEqual(blend(10., 20., 1.), 20.)
        self.assertEqual(blend([10., 40.], [20., 60.], 0.5), [15., 50.])

    def test_dive_pattern_factor_and_scale(self):
        dive = self.air['_dive_pattern']
        norm = dive((0., 0., 0.), 0., self.dive, 1, 4, disrupted=False, factor=1., scale=1.)
        zero = dive((0., 0., 0.), 0., self.dive, 1, 4, disrupted=True, factor=0., scale=1.)
        half = dive((0., 0., 0.), 0., self.dive, 1, 4, disrupted=True, factor=0.5, scale=1.)
        full = dive((0., 0., 0.), 0., self.dive, 1, 4, disrupted=True, factor=1., scale=1.)
        shrunk = dive((0., 0., 0.), 0., self.dive, 1, 4, disrupted=False, factor=1., scale=0.5)
        self.assertEqual(zero, norm)
        w = lambda pts: max(abs(x) for x, _, _ in pts)
        self.assertAlmostEqual(w(half), (w(zero) + w(full)) / 2., places=6)
        self.assertAlmostEqual(w(shrunk), w(norm) * 0.5, places=6)

    def test_torpedo_pattern_factor_and_scale(self):
        torp = self.air['_torpedo_pattern']
        _, a_norm = torp((0., 0., 0.), 0., self.torp, 1, 3, disrupted=False, factor=1., scale=1.)
        _, a_zero = torp((0., 0., 0.), 0., self.torp, 1, 3, disrupted=True, factor=0., scale=1.)
        _, a_half = torp((0., 0., 0.), 0., self.torp, 1, 3, disrupted=True, factor=0.5, scale=1.)
        _, a_full = torp((0., 0., 0.), 0., self.torp, 1, 3, disrupted=True, factor=1., scale=1.)
        _, a_scaled = torp((0., 0., 0.), 0., self.torp, 1, 3, disrupted=False, factor=1., scale=0.5)
        self.assertEqual(a_zero, a_norm)
        span = lambda pts: max(x for x, _, _ in pts) - min(x for x, _, _ in pts)
        self.assertAlmostEqual(span(a_half), (span(a_zero) + span(a_full)) / 2., places=6)
        self.assertAlmostEqual(span(a_scaled), span(a_norm) * 0.5, places=6)

    def test_drop_readout_arming_and_ellipse(self):
        ro = self.air['drop_readout']
        tb = ro(self.torp, manual=1, disrupted=True, factor=0.5, scale=0.5, metres_per_unit=30.)
        self.assertEqual(tb['kind'], 'Bomber')
        self.assertAlmostEqual(tb['arming_s'], 3.4, places=6)
        expected_units = 3.4 * 34. * (2.61 * 1.852 / 3.6 / 15.)
        self.assertAlmostEqual(tb['arming_m'], expected_units * 30., places=4)
        self.assertAlmostEqual(tb['spread'], 15., places=6)
        self.assertAlmostEqual(tb['spread_m'], 450., places=4)
        db = ro(self.dive, manual=1, disrupted=False, factor=1., scale=0.5, metres_per_unit=30.)
        self.assertEqual(db['kind'], 'Dive')
        self.assertAlmostEqual(db['width'], 5., places=6)
        self.assertAlmostEqual(db['length'], 10., places=6)
        self.assertAlmostEqual(db['width_m'], 150., places=4)
        self.assertAlmostEqual(db['length_m'], 300., places=4)

    def test_notification_uses_effective_flags(self):
        # Ensure both _start_attack and _release send eff_manual / eff_disrupted
        self.assertIn("receive_prepareBombing',[key,eff_disrupted,eff_manual,points]", self.air_source)
        self.assertIn("receive_startTorpedo',[key,eff_disrupted,eff_manual,points]", self.air_source)
        self.assertIn("s.get('eff_disrupted',s['disrupted']),s.get('eff_manual',manual)", self.air_source)

    def test_port_modifiers_carrier_aim_validation(self):
        state = {}
        self.assertEqual(self.pm.carrier_aim(state), (False, 1.0, 1.0))
        self.pm.apply(state, {'operation': ['carrierAim'], 'auto': ['1'], 'disrupt': ['50'], 'spread': ['75']})
        self.assertEqual(self.pm.carrier_aim(state), (True, 0.5, 0.75))
        with self.assertRaises(ValueError):
            self.pm.apply(state, {'operation': ['carrierAim'], 'auto': ['1'], 'disrupt': ['33'], 'spread': ['100']})
        with self.assertRaises(ValueError):
            self.pm.apply(state, {'operation': ['carrierAim'], 'auto': ['0'], 'disrupt': ['0'], 'spread': ['999']})
        # Unchecked HTML checkbox omits 'auto' from POST params; must save as False.
        self.pm.apply(state, {'operation': ['carrierAim'], 'disrupt': ['0'], 'spread': ['0']})
        self.assertEqual(self.pm.carrier_aim(state), (False, 0.0, 0.0))


if __name__ == '__main__':
    unittest.main()
