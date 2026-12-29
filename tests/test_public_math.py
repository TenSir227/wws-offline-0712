"""Synthetic gunnery cases. No login, game files or saved profile needed."""
import math
import os
import random
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'server'))
import arena_ballistics as shell
import arena_dispersion as spread


class GunneryTests(unittest.TestCase):
    ammo = dict(bulletMass=400., bulletDiametr=.3, bulletAirDrag=.32, bulletSpeed=800.)
    profile = dict(taperDist=50., minRadius=1., idealRadius=5., idealDistance=200.,
                   delim=.5, radiusOnDelim=.5, radiusOnZero=.25, radiusOnMax=.8,
                   normal=True, sigma=1.8)

    def test_height_transform_round_trip_above_and_below_water(self):
        for h in (-12., -1., 0., 1., 15.):
            self.assertAlmostEqual(h, shell._visual_height(shell._physical_height(h)))

    def test_invalid_shot_is_rejected(self):
        self.assertIsNone(shell.solve_shell(self.ammo, 0., 1., 0.))
        self.assertIsNone(shell.solve_shell(dict(self.ammo, bulletMass=0.), 80., 1., 0.))

    def test_trajectory_reaches_target_and_time_tracks_distance(self):
        arc = shell.solve_shell(self.ammo, 200., 1., 0.)
        self.assertIsNotNone(arc)
        self.assertAlmostEqual(arc.height_at_distance(200.), 0., delta=.002)
        self.assertGreater(arc.height_at_distance(100.), 1.)
        for distance in (0., 50., 100., 190., 200.):
            t = arc.seconds_at_distance(distance)
            self.assertAlmostEqual(arc.distance_at_time(t), distance)
            self.assertAlmostEqual(arc.at_time(t).height, arc.height_at_distance(distance))

    def test_taper_and_max_range(self):
        self.assertEqual(spread.ellipse(self.profile, 0., 200.), (0., 0.))
        self.assertEqual(spread.ellipse(self.profile, 100., 200.), (3., 1.5))
        self.assertEqual(spread.ellipse(self.profile, 300., 200.), (5., 4.))
        self.assertEqual(spread.ellipse(self.profile, 25., 200.)[0], 1.)

    def test_salvo_stays_in_ellipse(self):
        rng = random.Random(1219756)
        for normal in (True, False):
            for _ in range(256):
                x, y = spread.point(rng, (4., 2.), dict(self.profile, normal=normal))
                self.assertLessEqual((x/4.)**2 + (y/2.)**2, 1.)

    def test_dispersion_styles_share_one_interface(self):
        lesta = spread.style('lesta')
        wargaming = spread.style('wargaming')
        for strategy in (lesta, wargaming):
            self.assertTrue(callable(strategy.scale))
            self.assertTrue(callable(strategy.point))
        self.assertEqual(lesta.scale(.93, False), .93)
        self.assertEqual(lesta.scale(.93, True), .93)
        self.assertEqual(wargaming.scale(.93, False), .93)
        self.assertAlmostEqual(wargaming.scale(.93, True), .93 ** 3)
        twice = spread.style('wargaming2')
        self.assertEqual(twice.scale(.93, False), .93)
        self.assertAlmostEqual(twice.scale(.93, True), .93 ** 2)
        self.assertIsInstance(twice, spread.WargamingDispersion)
        self.assertRaises(ValueError, spread.style, 'unknown')

    def test_ap_shell_entering_water_turns_flatter_and_is_slowed_by_water_drag(self):
        ammo = dict(self.ammo, ammoType='AP', bulletWaterDrag=10., bulletDetonator=.033,
                    bulletUnderwaterDistFactor=.8, bulletUnderwaterPenetrationFactor=.9,
                    waterRefractionReflectDeltaAngleInterval=[2., 6.])
        arc = shell.solve_shell(ammo, 200., 1., 0.)
        flight = shell.ShellPath((0., 1., 0.), (0., 0., 200.), 200., arc.pitch, arc,
                                 max(.3, arc.seconds), shell._drag(ammo))
        entry = flight.at(200.)
        self.assertLess(entry[1], 1.e-6)
        air = math.degrees(math.atan(flight.at(199.)[1]-entry[1]))
        end = flight.submerge(ammo, 200., 0.)
        self.assertTrue(200.05 < end < 200.2)
        self.assertLess(flight.at(end)[1], entry[1])
        wet = math.degrees(math.atan((entry[1]-flight.at(200.05)[1])/.05))
        self.assertAlmostEqual(wet, air-2., delta=.1)
        self.assertLess(flight.speed(end), .2*flight.speed(200.))
        self.assertAlmostEqual(flight.distance(flight.seconds(200.05)), 200.05, places=6)
        flat = shell.ShellPath((0., 1., 0.), (0., 0., 200.), 200., arc.pitch, arc,
                               max(.3, arc.seconds), shell._drag(ammo))
        flat.submerge(ammo, 200., 1.)
        self.assertAlmostEqual(flat.at(200.05)[1], flat.at(200.)[1], places=9)

    def test_ap_shells_must_carry_the_water_parameters(self):
        full = dict(ammoType='AP', bulletWaterDrag=10., bulletUnderwaterDistFactor=.8,
                    bulletUnderwaterPenetrationFactor=.9,
                    waterRefractionReflectDeltaAngleInterval=[2., 6.])
        shell.require_water_fields({'1': full})
        shell.require_water_fields({'2': dict(ammoType='HE')})
        for field in ('bulletWaterDrag', 'bulletUnderwaterDistFactor',
                      'bulletUnderwaterPenetrationFactor',
                      'waterRefractionReflectDeltaAngleInterval'):
            broken = dict(full)
            broken.pop(field)
            with self.assertRaises(ValueError) as caught:
                shell.require_water_fields({'1': broken})
            self.assertIn(field, str(caught.exception))

    def test_wargaming_draw_matches_reverse_engineered_sigma_quantiles(self):
        rng = random.Random(1219756)
        strategy = spread.style('wargaming')
        for normal in (True, False):
            radii = []
            for _ in range(20000 if normal else 256):
                x, y = strategy.point(rng, (4., 2.), dict(self.profile, normal=normal))
                self.assertLessEqual((x/4.)**2 + (y/2.)**2, 1. + 1e-12)
                radii.append(math.hypot(x/4., y/2.))
            if normal:
                radii.sort()
                self.assertAlmostEqual(radii[int(.25*len(radii))], .1682, delta=.01)
                self.assertAlmostEqual(radii[int(.50*len(radii))], .3528, delta=.01)
                self.assertAlmostEqual(radii[int(.75*len(radii))], .5853, delta=.01)


if __name__ == '__main__':
    unittest.main()
