"""Smoke timing, coverage, and native frame boundaries."""
import random
import struct
import unittest

from test_arena_duel import raw
from arena_codec import ArenaCodec, select
from arena_smoke import FIRST_SMOKE_ENTITY, SmokeField


SPEC = dict(workTime=6., startDelayTime=2., lifeTime=10., radius=15., height=15.,
            spawnPointEffect='sfx/spawnSmokeScreenPoint.xml',
            livePointEffect='sfx/activatedSmokeScreenPoint.xml')


class SmokeFieldTest(unittest.TestCase):
    def test_moving_ship_emits_stationary_puffs_and_short_cycle_final_puff(self):
        field = SmokeField()
        self.assertTrue(field.start(1001, 10., (0.,0.,0.), SPEC))
        self.assertFalse(field.start(1001, 10., (1.,0.,0.), SPEC))
        field.tick(11., {1001: (10.,0.,0.)})
        self.assertFalse(field.contains((0.,0.,0.)))
        field.tick(16., {1001: (60.,0.,0.)})
        self.assertEqual([puff.position[0] for puff in field.puffs], [0.,50.,60.])
        self.assertEqual([puff.starts for puff in field.puffs], [12.,17.,18.])
        self.assertNotIn(1001, field.generators)
        self.assertTrue(field.contains((0.,0.,0.)))
        self.assertFalse(field.contains((60.,0.,0.)))
        field.tick(18., {1001: (80.,0.,0.)})
        self.assertTrue(field.contains((60.,0.,0.)))
        self.assertEqual(field.remaining((55.,0.,0.)), 10.)
        field.tick(22., {1001: (80.,0.,0.)})
        self.assertFalse(field.contains((0.,0.,0.)))
        self.assertTrue(field.contains((60.,0.,0.)))

    def test_blocks_matches_the_exact_test_of_every_puff(self):
        rng = random.Random(712)
        field = SmokeField()
        for owner in range(4):
            at = rng.uniform(-150.,150.),0.,rng.uniform(-150.,150.)
            field.start(owner, 0., at, dict(SPEC,workTime=30.,radius=rng.uniform(8.,20.)))
        blocked = 0
        for second in range(1, 45):
            field.tick(float(second), dict((owner,(owner*40.-60.+second*3.,0.,second*4.-80.)) for owner in range(4)))
            for _ in range(60):
                start,end = [(rng.uniform(-200.,200.),rng.choice((0.,2.,16.,40.)),rng.uniform(-200.,200.))
                             for _ in range(2)]
                if rng.random() < .1:
                    end = start
                exact = any(puff.active(field.clock) and puff.intersects(start,end) for puff in field.puffs)
                self.assertEqual(field.blocks(start,end), exact)
                blocked += exact
        self.assertGreater(blocked, 200)

    def test_blocks_keeps_a_point_exactly_on_the_edge(self):
        # 8.3 - (-6.7) is 15.0, but 8.3 - 15.0 rounds above -6.7.
        field = SmokeField()
        field.start(1001, 0., (-6.7,0.,0.), dict(SPEC,radius=15.,workTime=1.))
        field.tick(6.,{1001:(-6.7,0.,0.)})
        self.assertTrue([p for p in field.puffs if p.active(6.) and p.intersects((8.3,0.,0.),(8.3,0.,0.))])
        self.assertTrue(field.contains((8.3,0.,0.)))

    def test_smoke_blocks_intervening_surface_line_and_respects_puff_height(self):
        field = SmokeField()
        field.start(1001, 0., (0.,0.,0.), dict(SPEC,workTime=1.))
        field.tick(3., {1001: (0.,0.,0.)})
        self.assertTrue(field.blocks((-40, 0, 0), (40, 0, 0)))
        self.assertFalse(field.blocks((-40, 0, 16), (40, 0, 16)))
        self.assertFalse(field.blocks((-40, 40, 0), (40, 40, 0)))
        self.assertFalse(field.blocks((-40, 60, 0), (40, 0, 0)))
        self.assertTrue(field.blocks((0, 40, 0), (0, 0, 0)))
        self.assertTrue(field.contains((0,0,15)))
        self.assertFalse(field.contains((0,16,0)))

    def test_spawn_activate_and_remove_one_smoke_entity_when_owner_dies(self):
        wire = ArenaCodec()
        field = SmokeField(wire)
        field.start(1001, 0., (10.,0.,7.), SPEC)
        enter, create = field.tick(0., {1001: (10.,0.,7.)})
        identity = FIRST_SMOKE_ENTITY
        self.assertEqual((enter['id'], enter['fixed'], raw(enter)), (16, True, struct.pack('<IB',identity,255)))
        self.assertEqual(create['id'], 12)
        self.assertIn(struct.pack('<2f',10.,7.), raw(create))
        self.assertIn(SPEC['spawnPointEffect'], raw(create))
        self.assertIn(SPEC['livePointEffect'], raw(create))
        self.assertEqual(field.tick(1., {}), [])
        self.assertNotIn(1001, field.generators)
        self.assertEqual(field.tick(2., {}), [select(identity), wire.property('SmokeScreen','activePointIndex',1), select()])
        self.assertTrue(field.contains((10.,0.,7.)))
        leave, = field.tick(12., {})
        self.assertEqual((leave['id'], leave['fixed'], raw(leave)), (18, False, struct.pack('<I',identity)))
        self.assertEqual(field.tick(13., {}), [])
        self.assertFalse(field.puffs)

    def test_skipped_tick_does_not_send_expired_effects(self):
        field = SmokeField(ArenaCodec())
        field.start(1001, 0., (0.,0.,0.), SPEC)
        self.assertEqual(field.tick(100., {1001: (0.,0.,0.)}), [])
        self.assertFalse(field.puffs)
        self.assertFalse(field.generators)
