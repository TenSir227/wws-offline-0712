"""Synthetic checks for the carrier formulas, independent of installed catalogs."""
import math
import os
import random
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'server'))
import arena_air_model as air


class AirPatternTests(unittest.TestCase):
    def test_final_leg_precedes_the_drop_window_and_projects_velocity(self):
        t = air.approach_time
        self.assertAlmostEqual(t(True,.4,24.,12.,0.,10.),2.+2.5/7.)
        self.assertAlmostEqual(t(True,.4,24.,12.,3.,4.),t(True,.4,24.,12.,0.,10.))
        self.assertEqual(t(False,13./7.,22.,14.,-2.,10.),0.)
        self.assertEqual(t(True,.4,0.,14.,0.,10.),0.)
        self.assertEqual(t(False,.4,1.,0.,0.,10.),0.)
        times = [t(False,3./7.,25.,14.,v,9.) for v in (-1.,0.,1.)]
        self.assertTrue(0.<times[0]<times[1]<times[2])
        self.assertEqual(t(False,.4,25.,14.,100.,9.),t(False,.4,25.,14.,7.,9.))

    def test_release_window_uses_relative_motion_and_preserves_manual_torpedo_time(self):
        # The target vector precedes confirmation by the falling delay.
        marker,end = air.release_window(True,True,25.,14.,0.,12.,.3,.7)
        self.assertAlmostEqual(marker,.4)
        self.assertAlmostEqual(end,.7)
        self.assertGreater(air.release_window(True,False,17.,14.,-1.,10.,.3,.7)[0],1.)
        self.assertLess(air.release_window(True,False,17.,14.,1.,10.,.3,.7)[0],1.)
        for manual,gap,speed,along,early in ((True,13.,14.,0.,True),(True,15.,14.,0.,False),
                (False,15.,14.,-1.,True),(False,15.,14.,1.,False)):
            marker,end = air.release_window(False,manual,gap,speed,along,.3,1.5,1.3)
            self.assertEqual(marker>1.,early)
            self.assertAlmostEqual(end-marker,1.5)

    def test_random_aim_inside_each_assigned_lane(self):
        rng = random.Random(712)
        for width in (8., 23., 87.):
            for count in range(1, 9):
                for rank in range(count):
                    samples = [air.lane_offset(rng, rank, count, width) for _ in range(100)]
                    middle = (.5*(count-1)-rank)*width/count
                    self.assertLess(min(samples), middle)
                    self.assertGreater(max(samples), middle)
                    self.assertLessEqual(max(abs(x-middle) for x in samples), width/(2*count))

    def test_bomb_counts_are_rounded_per_squadron(self):
        rng = random.Random(12)
        total = 0
        for _ in range(1000):
            points = air.bomb_offsets(rng, 7, (2., 8.), (.4, .3), .6)
            self.assertEqual(len(points), 7)
            self.assertTrue(all((x/2.)**2+(z/8.)**2 <= 1. for x,z in points))
            inner = sum((x/.8)**2+(z/2.4)**2 <= 1. for x,z in points)
            self.assertIn(inner, (4,5))
            total += inner
        self.assertAlmostEqual(total/7000., .6, delta=.009)

    def test_fixed_seed_scales_the_same_drop(self):
        small, big = [air.bomb_offsets(random.Random(1), 9, size, (.5,.5), .33)
                      for size in ((2.,3.),(4.,6.))]
        self.assertEqual([(2*x,2*z) for x,z in small], big)

    def test_no_inner_data_and_single_plane(self):
        self.assertEqual(len(air.bomb_offsets(random.Random(7), 1, (3.,5.), None, 0.)), 1)
        self.assertEqual(air.bomb_offsets(random.Random(7), 0, (3.,5.), None, 0.), [])

    def test_torpedo_clock(self):
        self.assertEqual(air.torpedo_clock(10., 4., 1.3), (17./7, 16./7, 1.3+1./7))
        self.assertEqual(air.torpedo_clock(1., 30., 0.), (0., 0., 0.))

    def test_air_range_rounds_only_when_counting_samples(self):
        scale = 2.61*1.852/54.
        for limit,knots,ticks in ((107.,35.,238),(85.6,40.,167),(112.,35.,250),
                                  (80.,53.,118),(109.8,36.5,235)):
            report,last,arming = air.torpedo_clock(limit,knots*scale,3.5)
            self.assertEqual((report,last,arming),(ticks/7.,(ticks-1)/7.,3.5+1./7.))

    def test_landing_speed_and_minimum(self):
        self.assertAlmostEqual(air.landing_approach(50.,7.),50./7.)
        self.assertEqual(air.landing_approach(10.,7.),4.)

    def test_airborne_power_uses_projectile_and_preserves_old_catalog_fallback(self):
        self.assertEqual(air.air_torpedo_power(dict(damage=900)),900)
        self.assertEqual(air.air_torpedo_power(dict(damage=900,torpedoAlpha=2400,torpedoSplash=500)),825)
        self.assertEqual(air.bomb_power(dict(alphaDamage=5000),10000,4),1650)
        self.assertEqual(air.bomb_power(dict(alphaDamage=5000),50000,6),1650)


class AirCombatTests(unittest.TestCase):
    def test_contact_rate_and_ammunition_are_independent(self):
        self.assertEqual(air.fighter_contact(.5, .25, 4, .75, 15.), (.25,.05))
        self.assertEqual(air.fighter_contact(.5, 20., 4, .75, 15.), (.5,.1))
        self.assertEqual(air.fighter_contact(.5, 20., 2, .75, 15.), (.5,.05))
        self.assertEqual(air.fighter_contact(-.5, 20., 4, .75, 15.), (0.,0.))

    def test_splitting_elapsed_time_keeps_losses_and_remainder(self):
        def simulate(step):
            group = dict(count=30)
            rng = random.Random(72)
            for i in range(int(20/step)):
                n = air.losses(group,'fight',step*.8,air.FIGHT_RATE,rng)
                group['count'] -= n
            return group
        a,b = simulate(1.),simulate(.125)
        self.assertEqual(a['count'],b['count'])
        self.assertAlmostEqual(a['fight'],b['fight'])

    def test_no_exposure_no_loss_and_no_overkill(self):
        rng = random.Random(1)
        state = dict(count=2)
        self.assertEqual(air.losses(state,'fight',0.,1.,rng),0)
        self.assertNotIn('fight',state)
        self.assertEqual(air.losses(state,'fight',100.,1.,rng),2)

    def test_aa_short_contact_can_kill_but_is_not_guaranteed(self):
        rng = random.Random(240)
        killed = sum(len(air.aa_losses(dict(count=1),{8:.4},rng)) for i in range(10000))
        self.assertAlmostEqual(killed/10000.,1.-math.exp(-.4*air.AA_RATE),delta=.016)

    def test_aa_carries_exposure_but_only_active_sources_can_finish(self):
        g = dict(count=4,aa_threshold=.5)
        rng = random.Random(123)
        self.assertEqual(air.aa_losses(g,{3:.3},rng),[])
        self.assertEqual(air.aa_losses(g,{6:0.},rng),[])
        self.assertEqual(air.aa_losses(g,{6:.2},rng),[6])
        self.assertAlmostEqual(sum(g['aa_credit'].values()),0.)

    def test_aa_selection_and_boosts(self):
        short = dict(range=20.,defensive=False,strength=1.,manual=2.,selected=1.3)
        far = dict(short,range=80.,defensive=True)
        self.assertEqual(air.aura_strength(short,25.,True,3.),0.)
        self.assertEqual(air.aura_strength(short,10.,False,3.),1.)
        self.assertAlmostEqual(air.aura_strength(far,50.,True,3.),7.8)
        self.assertFalse(air.dispersion([short,far],81.,3.))
        self.assertFalse(air.dispersion([short,far],15.,1.))
        self.assertTrue(air.dispersion([short,far],50.,3.))

    def test_recovery_cannot_make_credit_negative(self):
        g = dict(count=3,aa_threshold=2.)
        rng = random.Random(123)
        air.aa_losses(g,{3:.6,4:.4},rng)
        air.recover(g,.25)
        self.assertAlmostEqual(sum(g['aa_credit'].values()),.25)
        air.recover(g,1.)
        self.assertEqual(sum(g['aa_credit'].values()),0.)


if __name__ == '__main__':
    unittest.main()
