"""Multi-collider damage attribution without a native client or save."""
from test_arena_duel import ArenaCodec
from arena_duel import Driver
from arena_effects import Effects,PLAYER,BOT,TORPEDO,BOMB,MAIN
from arena_fleet import FleetDuel
from test_arena_duel import scene,MUSASHI,HAKURYU,cell,raw
import unittest
import struct


def actor(identity,z,team=1,x=0.,hp=1000):
    driver = Driver((20.,500.,10.),(x,0.,z),0.,identity)
    driver.hp,driver.team = hp,team
    return driver


class FleetCollisions(unittest.TestCase):
    def setUp(self):
        self.effects = Effects(ArenaCodec())
        self.own = actor(PLAYER,0.,0)
        self.far = actor(BOT,200.)
        self.near = actor(2002,100.)

    def torpedo(self):
        self.effects.trails(0.,PLAYER,(0.,0.,0.),0.,1,100.,0.,1,500,0.,'ship',300.)

    def test_first_collider_absorbs_one_torpedo_independent_of_registry_order(self):
        self.torpedo()
        packets,hits = self.effects.resolve_many(2.5,[self.own,self.far,self.near])
        self.assertEqual(hits,{(PLAYER,2002,TORPEDO,'ship'):(500,1)})
        self.assertEqual(self.effects.impacts,[(PLAYER,1,2002)])
        self.assertFalse(self.effects.pending)
        self.assertFalse(self.effects.resolve_many(3.,[self.own,self.far,self.near])[1])

    def test_dead_hulls_and_allies_do_not_redirect_enemy_damage(self):
        self.near.hp = 0
        ally = actor(1002,50.,0)
        self.torpedo()
        hits = self.effects.resolve_many(2.5,[ally,self.near,self.far,self.own])[1]
        self.assertEqual(hits,{(PLAYER,BOT,TORPEDO,'ship'):(500,1)})

    def test_moving_colliders_retain_separate_sweep_history(self):
        self.torpedo()
        self.assertFalse(self.effects.resolve_many(.5,[self.own,self.far,self.near])[1])
        self.near.position = (0.,0.,110.)
        hits = self.effects.resolve_many(1.5,[self.own,self.far,self.near])[1]
        self.assertEqual(hits,{(PLAYER,2002,TORPEDO,'ship'):(500,1)})

    def test_crossing_from_outside_both_endpoints_is_not_culled(self):
        self.torpedo()
        self.near.position = (-20.,0.,100.)
        self.assertFalse(self.effects.resolve_many(.5,[self.own,self.near])[1])
        self.near.position = (20.,0.,100.)
        hits = self.effects.resolve_many(1.5,[self.own,self.near])[1]
        self.assertEqual(hits,{(PLAYER,2002,TORPEDO,'ship'):(500,1)})

    def test_new_trail_ignores_motion_before_its_launch(self):
        self.near.position = (-20.,0.,100.)
        self.effects.resolve_many(0.,[self.own,self.near])
        self.near.position = (20.,0.,100.)
        self.torpedo()
        self.assertFalse(self.effects.resolve_many(2.,[self.own,self.near])[1])

    def test_distant_trails_share_hull_history_and_skip_exact_contact(self):
        self.near.position = (-100.,0.,100.)
        for i in xrange(100):
            self.torpedo()
        self.effects._contact = lambda *args:self.fail('tested distant hull')
        for t in (.1,.2,.3):
            self.assertFalse(self.effects.resolve_many(t,[self.own,self.near])[1])
            self.assertEqual(len(self.effects.pending),100)
            self.assertEqual(set(self.effects._poses),set((PLAYER,2002)))
            self.assertTrue(all('poses' not in e for e in self.effects.pending))

    def test_bombs_keep_each_struck_ship_identity(self):
        self.near.position = (50.,0.,200.)
        for point in (self.far.position,self.near.position):
            self.effects._add(PLAYER,BOMB,150,5.,point,1.,'air',item=12)
        hits = self.effects.resolve_many(1.,[self.own,self.far,self.near])[1]
        self.assertEqual(hits,{(PLAYER,BOT,BOMB,'air'):(150,1),(PLAYER,2002,BOMB,'air'):(150,1)})

    def test_coast_impact_does_not_hide_a_closer_ship_hit(self):
        from arena_armor import HullArmor
        from arena_ballistics import ShellPath
        self.near.armor = HullArmor(scene(MUSASHI)[0]['armor'])
        self.near.yaw = 1.5707963267948966
        aim=(0.,0.,110.)
        flight = ShellPath(self.own.position,aim,110.,0.,None,1.,0.)
        for coast,expected in ((108.,{(PLAYER,2002,MAIN,'mainHE'):(150,1)}),(98.,{})):
            self.effects._add(PLAYER,MAIN,150,0.,aim,1.,'mainHE',origin=self.own.position,
                              flight=flight,limit=coast,born=0.,land=(0.,0.,coast),land_at=flight.seconds(coast))
            hits=self.effects.resolve_many(1.,[self.own,self.far,self.near])[1]
            self.assertEqual(hits,expected)


def fleet_scene(sid=MUSASHI):
    ship,bot,air = scene(sid)
    extras = [dict(id=1002,avatar=4,account=-3,name=':Ally:',team=0,ship=bot,position=(100.,0.,100.),yaw=3.14),
              dict(id=2002,avatar=5,account=-4,name=':Second:',team=1,ship=bot,position=(100.,0.,-100.),yaw=0.)]
    d = FleetDuel(ArenaCodec(),ship,bot,air,extras,armored=False)
    d.passive_target = True
    return d


class FleetController(unittest.TestCase):
    def test_player_damage_control_clears_fire_and_flood_in_one_use(self):
        from arena_consumables import CONTROL
        d = fleet_scene()
        d.clock = 20.
        fire = d.fleet.ships[PLAYER].fire
        fire.until[0],fire.flood_until = 50.,70.
        packets = d.handle(21,cell('B',CONTROL))
        self.assertIn(d.w.method('Vehicle','consumableUsed',[CONTROL,float(d.consumables.items[CONTROL]['workTime'])]),packets)
        self.assertIn(d.w.property('Vehicle','burningFlags',0),packets)
        self.assertFalse(fire.has_damage_over_time())
        self.assertEqual(fire.immune_until,d.consumables.ends[CONTROL])
        self.assertFalse(d.handle(21,cell('B',CONTROL)))

    def test_wide_fleet_spawn_matches_scene_and_starts_with_unseen_hostiles(self):
        from port_arena import fleet_extras,world
        from arena_effects import fleet_spawn_positions
        ship,bot,air=scene(HAKURYU)
        spawns=fleet_spawn_positions()
        extras=fleet_extras(HAKURYU,bot,wide=True)
        w=ArenaCodec()
        d=FleetDuel(w,ship,bot,air,extras,spawns=spawns)
        positions={}
        original=w.entity
        def capture(kind,identity,alias,position,yaw,props):
            if kind=='Vehicle':
                positions[identity]=position
            return original(kind,identity,alias,position,yaw,props)
        w.entity=capture
        world(w,ship,bot,999,extras=extras,spawns=spawns)
        self.assertEqual(positions,dict((key,s.position) for key,s in d.fleet.ships.items()))
        d.initial()
        self.assertFalse(d.fleet.ships[BOT].visible)
        self.assertFalse(d.fleet.ships[2002].visible)
        self.assertEqual(d.sight.own_flags,0)

    def test_four_native_entities_match_unique_roster_avatars_and_upright_updates(self):
        from port_arena import world,roster,PLAYER_FIELDS
        d = fleet_scene()
        extras = [dict(id=s.identity,avatar=s.avatar,account=s.account,name=s.name,team=s.team,
                  ship=s.ship,position=s.position,yaw=s.yaw) for s in d.fleet.ships.values() if s.identity not in (PLAYER,BOT)]
        own,bot=d.fleet.ships[PLAYER].ship,d.fleet.ships[BOT].ship
        records=[dict((PLAYER_FIELDS[i],v) for i,v in row) for row in roster(own,bot,extras)]
        self.assertEqual(len(set(row['avatarId'] for row in records)),4)
        self.assertEqual(set(row['shipId'] for row in records),set(d.fleet.ships))
        entities=[m for m in world(d.w,own,bot,999,extras=extras) if m['id']==12]
        self.assertEqual(len(entities),5)  # BattleLogic plus four ships.
        movement=[raw(m) for m in d.initial() if m['id']==28]
        self.assertEqual(len(movement),4)
        for data in movement:
            identity,x,y,z,roll,pitch,yaw=struct.unpack('<I6f',data)
            self.assertEqual((y,roll,pitch),(0.,0.,0.))
            self.assertAlmostEqual(yaw,d.fleet.ships[identity].yaw,places=5)

    def test_carrier_order_and_lead_use_selected_second_ship(self):
        import struct
        from arena_air import ENEMY_SHIP
        d = fleet_scene(HAKURYU)
        d.initial()
        a=d.air
        goal=a._goal('\1'+struct.pack('<Bq3fbB',ENEMY_SHIP,2002,0.,0.,0.,1,255))
        self.assertEqual(goal['position'],d.fleet.ships[2002].position)
        g=next(g for g in a.groups if g['kind']=='Dive')
        g['pos']=(0.,20.,0.)
        self.assertEqual(a._lead(g,goal)[1],d.fleet.ships[2002].position)
        d.fleet.ships[2002].visible=False
        self.assertIsNone(a._lead(g,goal))

    def test_second_ship_aa_reports_actual_ship_and_loss_reason(self):
        from arena_air import FLY,BY_SHIP
        d = fleet_scene(HAKURYU)
        a=d.air
        g=a.groups[0]
        g.update(state=FLY,pos=d.fleet.ships[2002].position)
        d.fleet.ships[BOT].ship=dict(d.fleet.ships[BOT].ship,aa=[])
        d.fleet.ships[2002].ship=dict(d.fleet.ships[2002].ship,
                                    aa=[dict(range=100.,strength=g['params']['vitality']/5.,defensive=False)])
        before=g['count']
        a._fleet_aa(d.w,[],5.)
        self.assertEqual(g['count'],before-1)
        self.assertEqual(a.plane_loss_attackers[(2002,g['kind'],BY_SHIP)],1)

    def test_ai_aa_level_scales_aircraft_attrition(self):
        from arena_air import FLY
        from port_modifiers import ai_aa_multiplier
        credits = []
        for level in xrange(1,6):
            d = fleet_scene(HAKURYU)
            a = d.air
            a.ai_aa_multiplier = ai_aa_multiplier({'aiAntiAirLevel':level})
            g = a.groups[0]
            g.update(state=FLY,pos=d.fleet.ships[2002].position)
            d.fleet.ships[BOT].ship = dict(d.fleet.ships[BOT].ship,aa=[])
            d.fleet.ships[2002].ship = dict(d.fleet.ships[2002].ship,
                aa=[dict(range=100.,strength=g['params']['vitality']/10.,defensive=False)])
            a._fleet_aa(d.w,[],1.)
            credits.append(g['aa_credit'][2002])
        for actual,expected in zip(credits,(.025,.05,.1,.15,.2)):
            self.assertAlmostEqual(actual,expected)

    def test_far_aa_uses_only_reaching_aura_and_combines_with_close_aura(self):
        from arena_air import FLY
        d=fleet_scene(HAKURYU)
        a=d.air
        g=a.groups[0]
        g.update(state=FLY,pos=(180.,20.,-100.),params=dict(g['params'],vitality=20.))
        d.fleet.ships[BOT].ship=dict(d.fleet.ships[BOT].ship,aa=[])
        d.fleet.ships[2002].ship=dict(d.fleet.ships[2002].ship,aa=[
            dict(range=100.,strength=1.,defensive=False),dict(range=30.,strength=4.,defensive=False)])
        count=g['count']
        a._fleet_aa(d.w,[],10.)
        self.assertEqual(g['count'],count)
        g['pos']=(120.,20.,-100.)
        a._fleet_aa(d.w,[],2.)
        self.assertEqual(g['count'],count-1)

    def test_one_aura_does_not_duplicate_full_damage_on_two_squadrons(self):
        from arena_air import FLY
        d=fleet_scene(HAKURYU)
        a=d.air
        first,second=a.groups[:2]
        for g in (first,second):
            g.update(state=FLY,pos=d.fleet.ships[2002].position,
                     params=dict(g['params'],vitality=20.))
        d.fleet.ships[BOT].ship=dict(d.fleet.ships[BOT].ship,aa=[])
        d.fleet.ships[2002].ship=dict(d.fleet.ships[2002].ship,
                                    aa=[dict(range=100.,strength=4.,defensive=False)])
        count=first['count']+second['count']
        a._fleet_aa(d.w,[],5.)
        self.assertEqual(first['count']+second['count'],count-1)

    def test_one_kill_keeps_other_ship_alive_and_battle_running(self):
        d = fleet_scene()
        secondary = d.fleet.ships[2002]
        d.score(True,d.enemy_full+100,target=BOT)
        self.assertIsNone(d.outcome)
        self.assertEqual(d.kills,1)
        self.assertEqual(secondary.hp,secondary.full)
        self.assertEqual(d.damage,d.enemy_full)
        d.score(True,secondary.full,target=2002)
        self.assertEqual((d.outcome,d.kills),('win',2))

    def test_native_lock_can_select_second_visible_enemy_but_rejects_hidden_and_ally(self):
        d = fleet_scene()
        d.initial()
        d.handle(44,cell('BBq3f',0,1,2002,0.,0.,0.))
        self.assertEqual(d.goal,2002)
        d.fleet.ships[2002].visible = False
        d.handle(44,cell('BBq3f',0,1,2002,0.,0.,0.))
        self.assertEqual(d.goal,0)
        d.handle(44,cell('BBq3f',0,1,1002,0.,0.,0.))
        self.assertEqual(d.goal,0)

    def test_priority_is_forgotten_when_the_selected_marker_disappears(self):
        d = fleet_scene()
        d.initial()
        d.goal = BOT
        d.handle(44,cell('BBq3f',1,3,2002,0.,0.,0.))
        self.assertEqual(d.secondary_goal,2002)
        old = d.sight.spotted
        d.sight.spotted = lambda team,s: 0 if s.identity==2002 else old(team,s)
        d.vision()
        self.assertEqual((d.goal,d.secondary_goal),(BOT,0))
        d.sight.spotted = old
        d.vision()
        self.assertTrue(d.fleet.ships[2002].visible)
        self.assertEqual((d.goal,d.secondary_goal),(BOT,0))

    def test_air_hit_damages_second_ship_and_not_primary(self):
        d = fleet_scene()
        d.initial()
        second = d.fleet.ships[2002]
        d.effects.drops(0.,PLAYER,[second.position],.1,500,0)
        original = d.enemy_hp
        d.tick(1.)
        self.assertEqual(d.enemy_hp,original)
        self.assertEqual(second.hp,second.full-500)
        self.assertEqual((d.stats['airDamage'],d.stats['bombHits']),(500,1))

    def test_allied_spotting_is_shared_and_lost_when_observer_dies(self):
        d = fleet_scene()
        for state in d.fleet.ships.values():
            state.ship = dict(state.ship,visibility=dict(ship=5.,plane=4.))
        d.player.position = (0.,0.,0.)
        d.bot.position = (0.,0.,300.)
        d.fleet.ships[1002].driver.position = (0.,0.,280.)
        d.fleet.ships[2002].driver.position = (500.,0.,500.)
        d.vision(True)
        self.assertTrue(d.fleet.ships[BOT].visible)
        d.score(False,d.fleet.ships[1002].hp,target=1002,owner=BOT)
        d.vision()
        self.assertFalse(d.fleet.ships[BOT].visible)
        self.assertIsNone(d.outcome)

    def test_ocean_ai_spotting_matches_combined_hud_flags(self):
        from arena_consumables import RADAR
        from arena_vision import BY_RADAR, BY_SHIP
        d = fleet_scene()
        target = d.fleet.ships[BOT]
        target.ship = dict(target.ship,visibility=dict(ship=3.,plane=4.))
        d.player.position,d.bot.position = (0.,0.,0.),(0.,0.,170.)
        ally = d.fleet.ships[1002]
        ally.driver.position = (0.,0.,90.)
        d.consumables.items[RADAR] = dict(distShip=180.)
        d.consumables.ends[RADAR] = 3.
        for ally_alive,sensor,expected in ((True,True,BY_SHIP|BY_RADAR),
                                            (False,True,BY_RADAR),
                                            (True,False,BY_SHIP),
                                            (False,False,0)):
            ally.hp = int(ally_alive)
            d.clock = 1. if sensor else 4.
            self.assertEqual(d.sight.spotted(0,target),expected)
            self.assertEqual(d.sight.is_spotted(0,target),bool(expected))

    def test_smoke_spotting_shortcut_matches_combined_hud_flags(self):
        import random
        from arena_consumables import RADAR
        rng = random.Random(712)
        d = fleet_scene()
        d.consumables.items[RADAR] = dict(distShip=180.)
        spec = dict(radius=15.,height=15.,startDelayTime=0.,lifeTime=1000.,workTime=60.,
                    spawnPointEffect='',livePointEffect='')
        d.smoke.start(BOT,0.,(-60.,0.,0.),spec)
        d.smoke.tick(60.,{BOT:(60.,0.,0.)})
        seen = [0,0]
        for turn in range(400):
            d.clock = 61.+turn
            d.consumables.ends[RADAR] = d.clock+1. if turn%2 else 0.
            for state in d.fleet.ships.values():
                state.driver.position = rng.uniform(-250.,250.),0.,rng.uniform(-250.,250.)
            for team,identity in ((0,BOT),(0,2002),(1,PLAYER),(1,1002)):
                target = d.fleet.ships[identity]
                target.ship = dict(target.ship,visibility=dict(ship=rng.choice((1.,3.,6.)),plane=4.,smoke=rng.choice((0.,2.))))
                d.sight.profiles[identity] = target.ship['visibility']
                d.sight.invalidate_contacts()
                spotted = bool(d.sight.spotted(team,target))
                self.assertEqual(d.sight.is_spotted(team,target),spotted)
                seen[spotted] += 1
        self.assertGreater(min(seen),200)

    def test_terrain_ai_spotting_rechecks_contact_after_invalidation(self):
        class TerrainBarrier(object):
            def __init__(self):
                self.traces = 0

            def blocks(self,start,end):
                self.traces += 1
                return True

        d = fleet_scene()
        barrier = TerrainBarrier()
        d.sight._terrain_contacts = True
        target = d.fleet.ships[BOT]
        target.ship = dict(target.ship,visibility=dict(ship=4.,plane=0.))
        d.player.terrain = barrier
        d.fleet.ships[1002].hp = 0
        d.player.position,d.bot.position = (0.,0.,0.),(0.,0.,100.)
        self.assertFalse(d.sight.is_spotted(0,target))
        self.assertFalse(d.sight.is_spotted(0,target))
        self.assertEqual(barrier.traces,1)
        self.assertFalse(d.sight.spotted(0,target))
        d.bot.position = (0.,0.,50.)
        d.sight.invalidate_contacts()
        self.assertTrue(d.sight.is_spotted(0,target))
        self.assertTrue(d.sight.spotted(0,target))

    def test_secondary_batteries_share_team_spotting_and_keep_individual_targets(self):
        from arena_effects import CATALOG
        d = fleet_scene()
        d.passive_target = False
        d.aa = True
        secondaries = CATALOG['secondaries'][str(MUSASHI)]
        gun = next(guns[0] for guns in secondaries.values() if guns)
        for identity, state in d.fleet.ships.items():
            state.ship = dict(state.ship,secondaries=[gun] if not state.team else [])
            state.secondary_ready = [100.] if not state.team else []
            state.driver.position = (0. if identity%2 else 50.,0.,5.*state.team)
            # This fixture uses only the forward centerline slot.
            state.driver.yaw = 0.
        tested = []

        def contact(team,target):
            tested.append((team,target.identity))
            return True

        d.sight.is_spotted = contact
        d._secondaries()
        self.assertEqual(sorted(tested),[(0,2001),(0,2002)])
        self.assertEqual(d.fleet.ships[PLAYER].secondary_targets,[2001])
        self.assertEqual(d.fleet.ships[1002].secondary_targets,[2002])
        d.player.yaw = 3.141592653589793
        d._secondaries()
        self.assertEqual(d.fleet.ships[PLAYER].secondary_targets,[0])
        self.assertEqual(d.fleet.ships[1002].secondary_targets,[2002])

    def test_fire_ticks_keep_each_attacker_and_do_not_credit_ally_damage_to_player(self):
        d = fleet_scene()
        fire = d.fleet.ships[BOT].fire
        self.assertGreaterEqual(len(fire.until),2)
        fire.until[:2] = [10.,10.]
        fire.next[:2] = [1.,1.]
        fire.owners[:2] = [PLAYER,1002]
        d.clock = 1.
        fire.tick()
        mine = d.fleet.damage[(PLAYER,BOT)]['fire']
        allied = d.fleet.damage[(1002,BOT)]['fire']
        self.assertGreater(mine,0)
        self.assertGreater(allied,0)
        self.assertEqual(d.damage,mine)
        self.assertEqual(d.enemy_hp,d.enemy_full-mine-allied)

    def test_player_death_preserves_allied_battle_until_last_friendly_dies(self):
        d = fleet_scene()
        d.score(False,d.full,target=PLAYER,owner=2002)
        self.assertIsNone(d.outcome)
        self.assertEqual(d.handle(34,cell('f',1.)),[])
        d.score(False,d.fleet.ships[1002].full,target=1002,owner=BOT)
        self.assertEqual(d.outcome,'loss')
