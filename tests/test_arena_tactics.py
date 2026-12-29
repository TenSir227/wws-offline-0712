"""Target, ammunition and survival choices of the computer ships."""
import math
import unittest

from test_arena_fleet import fleet_scene
from arena_effects import BOT, PLAYER, distance
from arena_consumables import SMOKE
from arena_objectives import Objectives
from arena_tactics import DEFAULT_LEVEL, LEVELS, Tactics, _pass_distance, line_of_fire


class Island(object):
    """A wall across x = 0 that no shell clears."""
    step = 1.

    def blocks(self, start, end):
        return start[0] * end[0] <= 0.

    def height(self, x, z):
        return 1000.


class TorpedoGap(unittest.TestCase):
    def test_paths_that_cross_the_hull_are_hits(self):
        self.assertAlmostEqual(_pass_distance((-3., 0.), (3., 0.), 1.5), 0.)
        self.assertAlmostEqual(_pass_distance((0., 4.), (0., -4.), 1.5), 0.)
        self.assertLess(_pass_distance((-.3, 1.), (.1, 5.), 1.5), .4)
        self.assertAlmostEqual(_pass_distance((4., -9.), (4., 9.), 1.5), 4.)


class TacticsTests(unittest.TestCase):
    def setUp(self):
        self.d = fleet_scene()
        self.enemy = self.d.fleet.ships[BOT]
        self.own, self.ally = self.d.fleet.ships[PLAYER], self.d.fleet.ships[1002]
        self.place(self.enemy, -100., 0.)
        self.place(self.own, -100., 150., math.pi / 2.)
        self.place(self.ally, -100., 200., math.pi / 2.)
        self.place(self.d.fleet.ships[2002], -400., -400.)

    @staticmethod
    def place(ship, x, z, yaw=0.):
        ship.driver.position, ship.driver.yaw = (x, 0., z), yaw

    def watch(self, seconds, known):
        """Choose once per second and return the last target."""
        for _ in range(seconds):
            self.d.clock += 1.
            target = self.enemy.tactics.choose(self.d, self.enemy, known)
        return target

    def test_target_is_held_until_another_is_clearly_better(self):
        d, tactics = self.d, self.enemy.tactics
        known = [self.own, self.ally]
        self.assertIs(tactics.choose(d, self.enemy, known), self.own)
        self.assertEqual(tactics.engage, LEVELS[DEFAULT_LEVEL-1]['reaction'])
        self.ally.hp = int(self.ally.full * .2)
        self.assertIs(self.watch(7, known), self.own)
        self.assertIs(self.watch(2, known), self.ally)
        self.ally.hp = self.ally.full
        self.place(self.ally, -100., 155., math.pi / 2.)
        self.assertIs(self.watch(30, known), self.ally)
        # Out of view for a moment is not lost. A longer gap or a sinking is.
        self.assertIsNone(tactics.choose(d, self.enemy, [self.own]))
        self.assertIs(tactics.choose(d, self.enemy, known), self.ally)
        self.assertIs(self.watch(1, [self.own]), self.own)
        self.assertIs(self.watch(12, [self.ally]), self.ally)
        self.ally.hp = 0
        self.assertIs(tactics.choose(d, self.enemy, [self.own]), self.own)

    def test_a_target_that_was_lost_needs_the_reaction_time_again(self):
        tactics, reaction = self.enemy.tactics, LEVELS[DEFAULT_LEVEL-1]['reaction']
        self.watch(12, [self.own])
        self.assertLess(tactics.engage, self.d.clock)
        self.assertIsNone(self.watch(3, []))
        self.assertIs(self.watch(1, [self.own]), self.own)
        self.assertLess(tactics.engage, self.d.clock)
        self.assertIsNone(self.watch(10, []))
        self.assertIsNone(tactics.target)
        self.assertIs(self.watch(1, [self.own]), self.own)
        self.assertEqual(tactics.engage, self.d.clock + reaction)

    def test_a_shot_held_back_by_land_counts_against_the_target(self):
        self.assertIs(self.watch(1, [self.own, self.ally]), self.own)
        self.enemy.tactics.blocked(self.d.clock)
        self.own.hp = int(self.own.full * .1)
        self.assertIs(self.watch(3, [self.own, self.ally]), self.ally)

    def test_lead_follows_the_ammunition_and_the_range(self):
        guns, tactics = self.enemy.ship['guns'], self.enemy.tactics
        paces = []
        for ammo, gap in ((0, 150.), (1, 150.), (1, 300.), (0, 150.)):
            tactics.aim(self.enemy, self.own, guns, ammo, gap)
            paces.append(tactics.pace[2])
        self.assertEqual(paces[0], paces[3])
        self.assertEqual(len(set(paces)), 3)

    def test_ap_needs_a_broadside_and_stays_through_small_turns(self):
        guns, tactics = self.enemy.ship['guns'], self.enemy.tactics
        kinds = guns['ammoTypes']
        self.assertEqual(sorted(kinds), ['AP', 'HE'])
        def choice(degrees):
            self.own.driver.yaw = math.pi / 2. - math.radians(90. - degrees)
            return kinds[tactics.ammo(self.enemy, self.own, guns)]
        self.assertEqual([choice(angle) for angle in (0., 35., 90., 35., 25., 35.)],
                         ['HE', 'HE', 'AP', 'AP', 'HE', 'HE'])
        self.own.ship = dict(self.own.ship, species='Destroyer')
        self.assertEqual(choice(90.), 'HE')

    def test_difficulty_changes_enemies_only_and_combines_with_objective_bonuses(self):
        d = self.d
        self.assertEqual(d.effects.damage_factors, {})
        d.set_difficulty(1)
        self.assertEqual(d.effects.damage_factors, {BOT: .7, 2002: .7})
        self.assertIs(self.enemy.tactics.level, LEVELS[0])
        self.assertIs(self.ally.tactics.level, LEVELS[DEFAULT_LEVEL-1])
        self.assertIsNone(self.own.tactics)
        d.objectives = Objectives('arms_race')
        d.objectives.buffs[1]['damage'] = 2
        d.apply_objective_bonuses(.1, True)
        self.assertAlmostEqual(d.effects.damage_factors[BOT], .84)
        self.assertEqual(d.effects.damage_factors[PLAYER], 1.)

    def test_island_blocks_the_shot_and_makes_an_open_target_better(self):
        d, shell = self.d, Tactics.shell(self.enemy.ship['guns'], 0)
        d.effects.terrain = Island()
        self.assertFalse(line_of_fire(d.effects, (-100., 0., 0.), (100., 0., 0.), shell))
        self.assertTrue(line_of_fire(d.effects, (-100., 0., 0.), (-100., 0., 150.), shell))
        self.place(self.own, 20., 0.)
        self.assertIs(self.enemy.tactics.choose(d, self.enemy, [self.own, self.ally]), self.ally)

    def test_guns_stay_silent_behind_an_island(self):
        def shots(terrain):
            self.setUp()
            d = self.d
            d.passive_target = False
            d.sight.is_spotted = d.sight.in_view = lambda *args: True
            d.fleet.hostiles = lambda identity: [self.own]
            d._navigate = lambda *args: None
            d.effects.terrain = terrain
            self.place(self.own, 20., 0.)
            for step in range(300):
                d.clock += .2
                d._npc(self.enemy, .2)
            return sum(d.shots_by_owner[BOT].values())
        self.assertGreater(shots(None), 0)
        self.assertEqual(shots(Island()), 0)

    def test_spotted_torpedo_is_dodged_after_the_reaction_time(self):
        d, ship = self.d, self.enemy
        d.effects.trails(0., PLAYER, (-100., 0., 100.), math.pi, 4293280464, 4., 0., 1, 100, 0., 'ship', 300.)
        ship.driver.throttle = ship.driver.steer = 0.
        self.assertFalse(d.spotted_torpedoes(0))
        seen = None
        while d.clock < 25.:
            d.clock += .5
            if seen is None and d.spotted_torpedoes(1):
                seen = d.clock
            if ship.tactics.dodge(d, ship):
                break
        self.assertIsNotNone(seen)
        self.assertGreaterEqual(d.clock - seen, LEVELS[DEFAULT_LEVEL-1]['torpedo'])
        self.assertLess(d.clock, 25.)
        self.assertTrue(ship.driver.steer or ship.driver.throttle)

    def test_dodge_prediction_knows_damage_and_the_end_of_the_run(self):
        ship, clearance = self.enemy, Tactics._clearance
        ship.driver.bounds = ship.driver.terrain = None
        ship.driver.throttle, ship.driver.speed = 1., ship.driver.maximum
        incoming = 0., 80., 0., -8., 60.
        self.place(ship, 0., 0.)
        healthy = clearance(ship, [incoming], 1., 1.)
        ship.driver.rudder_factor = 0.
        self.assertEqual(clearance(ship, [incoming], 1., 1.), 0.)
        self.assertGreater(healthy, 0.)
        self.assertGreater(clearance(ship, [incoming[:4] + (2.,)], 1., 1.), 20.)

    def test_dodge_prediction_follows_the_real_ship(self):
        ship, driver = self.enemy, self.enemy.driver
        driver.bounds = driver.terrain = None
        for speed, steer, power in ((0., 1., 1.), (driver.maximum, -1., .25), (driver.maximum, 0., -.4)):
            self.place(ship, 0., 0.)
            driver.speed, driver.rudder, driver.steer, driver.throttle = speed, 0., steer, power
            # A still marker off the bow, so the gap measures the ship's own path.
            marker = 5., 45., 0., 0., 60.
            predicted = Tactics._clearance(ship, [marker], steer, power)
            closest = 60.
            for _ in range(12 * 21):
                driver.advance(1. / 21.)
                x, _, z = driver.position
                dx, dz = marker[0] - x, marker[1] - z
                s, c = math.sin(driver.yaw), math.cos(driver.yaw)
                point = dx * c - dz * s, dx * s + dz * c
                closest = min(closest, _pass_distance(point, point, ship.collider.radius))
            self.assertLess(closest, 50.)
            self.assertAlmostEqual(predicted, closest, delta=.5)

    def test_badly_damaged_ship_withdraws_for_a_while_and_then_fights_on(self):
        d, tactics = self.d, self.enemy.tactics
        d.fleet.living = lambda team: [self.enemy] * 3
        self.assertIsNone(tactics.retreat(d, self.enemy, [self.own]))
        self.enemy.hp = int(self.enemy.full * .2)
        point = tactics.retreat(d, self.enemy, [self.own])
        self.assertGreater(distance(point, self.own.position), distance(self.enemy.position, self.own.position))
        d.clock = 51.
        self.assertIsNone(tactics.retreat(d, self.enemy, [self.own]))
        d.clock = 121.
        self.assertIsNotNone(tactics.retreat(d, self.enemy, [self.own]))
        self.enemy.hp = self.enemy.full
        self.assertIsNone(tactics.retreat(d, self.enemy, [self.own]))

    def test_destroyer_under_fire_lays_smoke_and_uses_up_its_charges(self):
        d, ship = self.d, self.enemy
        d.sight.is_spotted = lambda team, target: True
        spec = dict(numConsumables=1, workTime=20., reloadTime=30., activationDelay=0., startDelayTime=0.,
                    lifeTime=60., radius=15., height=15., spawnPointEffect='', livePointEffect='')
        ship.ship = dict(ship.ship, species='Destroyer', consumables={SMOKE: spec})
        self.assertFalse(ship.tactics.smoke(d, ship, [self.own]))
        # Two hits on both sides of the tenth second still count together.
        for d.clock in (9.9, 10.1):
            self.assertFalse(d.smoke.generators)
            ship.hp -= int(ship.full * .07)
            started = ship.tactics.smoke(d, ship, [self.own])
        self.assertTrue(started)
        self.assertIn(BOT, d.smoke.generators)
        ship.driver.throttle = 1.
        ship.tactics.smoke(d, ship, [self.own])
        self.assertLess(ship.driver.throttle, 1.)
        d.smoke.generators.clear()
        d.clock = 100.
        ship.tactics.smoke(d, ship, [self.own])
        ship.hp -= int(ship.full * .2)
        self.assertFalse(ship.tactics.smoke(d, ship, [self.own]))


if __name__ == '__main__':
    unittest.main()
