"""Native fleet deck isolation, orders, spotting and finite aircraft reserves."""
import cStringIO
import math
import random
import struct
import sys
import unittest
from collections import Counter

from test_arena_duel import ArenaCodec, MUSASHI, MIDWAY, HAKURYU, cell, scene
from arena_air import (AirWing, CATALOG, FLY, READY, PREPARING, DISBANDED, IN_LAND_QUEUE,
                       LAUNCHING, LANDING, ATTACK_PLANE, ATTACK_SHIP, ENEMY_PLANE, ASSIGN_ORDER,
                       FRIEND_PLANE, LAUNCH, BY_FIGHTER, BY_SHIP)
from arena_effects import PLAYER, BOT, BOMB, TORPEDO, distance
from arena_afterbattle import build, FIELDS
from arena_fleet import FleetDuel
from port_ships import SHIPS, TREE_GROUPS, _unfitted
from port_arena import native_ship, random_fleet


def stock(key):
    return native_ship(dict(ships=[(key,_unfitted(True))],crews=(0,[],({},))),key)


class Wire(ArenaCodec):
    def __init__(self):
        ArenaCodec.__init__(self)
        self.events = []

    def method(self,entity,name,args):
        self.events.append((name,args))
        return ArenaCodec.method(self,entity,name,args)


def battle(sid=MUSASHI):
    ship,bot,air = scene(sid)
    if air.groups:
        bot = stock(HAKURYU)
        extras = []
    else:
        extras = [dict(id=1002,avatar=4,account=-3,name=':Flight1:',team=0,ship=stock(MIDWAY),
                       position=(30.,0.,380.),yaw=math.pi),
                  dict(id=2002,avatar=5,account=-4,name=':Flight2:',team=1,ship=stock(HAKURYU),
                       position=(-30.,0.,-380.),yaw=0.)]
    duel = FleetDuel(Wire(),ship,bot,air,extras,armored=False,
                      spawns=((0.,0.,290.),(0.,0.,-290.)),spawn_headings=(math.pi,0.))
    duel.passive_target = False
    duel.trace_battle = False
    duel.air.initial(duel.w)
    duel.w.events[:] = []
    return duel


def advance(d,until):
    while d.clock<until:
        d.clock = min(until,d.clock+.25)
        d.sight.invalidate_contacts()
        batch = d.fleet_air.tick(d.clock,.25)
        if any(packet is None for packet in batch):
            raise AssertionError('Suppressed message reached wire')


def results(d):
    class Arena(object):
        identifier,at = 990,99.
    a = Arena()
    a.duel,a.ship,a.bot = d,d.fleet.ships[PLAYER].ship,d.fleet.ships[BOT].ship
    report = dict(id=a.identifier,sid=a.ship['sid'],seconds=300,outcome='win',
                  credits=0,xp=0,freeXP=0,crewXP=0)
    players = build(a,report)[5]
    return dict((s.identity,dict(zip(FIELDS['player'],players[s.account]))) for s in d.fleet.ships.values())


class FleetCarriers(unittest.TestCase):
    def setUp(self):
        self.addCleanup(setattr,sys,'stdout',sys.stdout)
        self.addCleanup(random.setstate,random.getstate())
        random.seed(591)
        sys.stdout = cStringIO.StringIO()

    def test_one_compatible_carrier_per_side_with_and_without_player(self):
        for tier in xrange(1,12):
            keys = [key for key,ship in sorted(SHIPS.items()) if ship['level']==tier
                    and ship['group'] in TREE_GROUPS]
            if not keys:
                continue
            surface = next(key for key in keys if SHIPS[key]['species']=='Cruiser')
            decks = [key for key in keys if str(key) in CATALOG and SHIPS[key]['species']=='AirCarrier']
            self.assertEqual(bool(decks),tier>=4)
            for sid in [surface]+decks[:1]:
                for n in (8,12):
                    bot,extra,spawns = random_fleet(sid,n,n==8)
                    teams = [[first]+[s['ship']['sid'] for s in extra if s['team']==i]
                             for i,first in enumerate([sid,bot['sid']])]
                    for team in teams:
                        self.assertEqual(len(team),n)
                        carriers = [k for k in team if SHIPS[k]['species']=='AirCarrier']
                        self.assertEqual(len(carriers),int(bool(decks)))
                        for k in carriers:
                            self.assertIn(k,decks)
                            self.assertTrue(AirWing(k,_unfitted(True)).groups)
                    if n==8:
                        self.assertEqual(teams[0],teams[1])

    def test_native_events_are_balanced_and_private_deck_never_leaks(self):
        d = battle()
        manager = d.fleet_air
        self.assertEqual(set(manager.wings),{PLAYER,1002,2002})
        self.assertEqual(len(manager.by_id),len(manager.groups))
        advance(d,15.)
        self.assertTrue(d.sight.own_planes())
        self.assertFalse(manager.contacts(0))
        self.assertIsNone(d.air.patrol)
        self.assertFalse(any(args[0]&0xffffffff==2002 for name,args in d.w.events if name=='receive_addMinimapSquadron'))
        advance(d,180.)
        self.assertEqual((d.air.sorties,d.air.lost),(0,0))
        own_aa = sum(v for (attacker,target,kind,reason),v in manager.losses.items()
                     if attacker==PLAYER and reason==BY_SHIP)
        self.assertEqual(d.air.down_by_ship,own_aa)
        self.assertTrue(all(w.sorties>=len(w.groups) for w in manager.npcs))
        self.assertFalse(d.air.groups)
        self.assertFalse(d.shots['bomb'] or d.shots['airTorpedo'])
        private = ('receive_refresh','receive_squadronChangeState','receive_squadronNotify',
                   'receive_squadronAddOrders','receive_squadronDropBombs','receive_squadronAttackPlaneState',
                   'receive_squadronPopOrder','receive_cancelOrder','receive_lastOrdersCanceled',
                   'notifyStartAttackPlane','notifyStopAttackPlane','onChatMessage')
        known = set()
        seen = set()
        for name,args in d.w.events:
            self.assertNotIn(name,private)
            if name=='receive_addSquadron':
                key = args[2]['planeID']
                self.assertNotIn(key,known)
                known.add(key)
                seen.add(key&0xffffffff)
            elif name=='receive_removeSquadron':
                self.assertIn(args[0],known)
                known.remove(args[0])
            elif name in ('receive_squadronFormation','receive_updateSquadron','receive_landSquadron',
                          'receive_targetID','receive_planeDeath','receive_bombDropped',
                          'receive_prepareBombing','receive_startBombing','receive_startTorpedo'):
                self.assertIn(args[0],known)
                if name=='receive_targetID' and args[1]:
                    self.assertIn(args[1],known)
        self.assertEqual(seen,{1002,2002})
        self.assertTrue(any(reason==BY_FIGHTER for attacker,victim,kind,reason in manager.losses))
        self.assertTrue(any(count for key,count in manager.losses.items() if key[-1]==BY_SHIP))

    def test_unopposed_air_wings_attack_return_and_launch_again(self):
        d = battle()
        for s in d.fleet.living():
            s.ship['aa'] = []
        for wing in d.fleet_air.npcs:
            for g in wing.groups:
                if g['kind']=='Fighter':
                    g['state'] = DISBANDED
        advance(d,325.)
        for wing in d.fleet_air.npcs:
            self.assertGreater(wing.returned,0)
            self.assertGreater(wing.sorties,len(wing.groups))
            self.assertGreater(d.shots_by_owner[wing.owner]['airTorpedo'],0)
            self.assertGreater(d.shots_by_owner[wing.owner]['bomb'],0)
        self.assertFalse(d.shots['bomb'] or d.shots['airTorpedo'])
        self.assertEqual(set(e['owner'] for e in d.effects.pending),{1002,2002})
        self.assertTrue(all(e['source']=='air' for e in d.effects.pending))
        self.assertFalse(d.air.hits)
        self.assertEqual(d.stats['sorties'],0)

    def test_deck_fire_passive_target_and_sinking(self):
        d = battle()
        d.passive_target = True
        advance(d,12.)
        self.assertFalse(d.w.events)
        d.passive_target = False
        wing = d.fleet_air.wings[1002]
        wing.state.fire.until[0] = 42.
        advance(d,39.)
        self.assertFalse(wing.sorties)
        self.assertTrue(d.fleet_air.wings[2002].sorties)
        advance(d,72.)
        self.assertGreater(wing.sorties,0)
        self.assertTrue(any(g['registered'] for g in wing.groups))
        wing.state.hp = 0
        before = wing.sorties
        advance(d,125.)
        self.assertFalse(wing.active)
        self.assertFalse(any(wing.queue.values()))
        self.assertFalse(any(g['registered'] or g['route'] for g in wing.groups))
        self.assertFalse(d.sight.own_planes())
        self.assertEqual(wing.sorties,before)
        self.assertFalse(any(g['state']!=DISBANDED for g in wing.groups))

    def test_player_carrier_can_engage_actual_enemy_group_which_can_fall_out_of_sight(self):
        d = battle(MIDWAY)
        a,m = d.air,d.fleet_air
        self.assertEqual(set(m.wings),{PLAYER,BOT})
        self.assertFalse(a.patrol)
        advance(d,15.)
        self.assertTrue(all(g['state']==READY for g in a.groups))
        self.assertFalse(a.sorties)
        enemy = m.wings[BOT].groups[0]
        key = enemy['plane_id']
        goal = struct.pack('<BBq3fbB',1,ENEMY_PLANE,key,0.,0.,0.,1,255)
        self.assertIsNone(a._goal(goal))
        enemy['pos'] = (0.,20.,250.)
        m.next_sight = 0.
        m._visibility([])
        self.assertEqual(a._goal(goal)['id'],key)
        g = a.groups[0]
        raw = chr(g['index'])+chr(ATTACK_PLANE)+goal+'\0'
        self.assertTrue(a.handle(d.w,ASSIGN_ORDER,raw))
        self.assertEqual(g['route'][0]['primaryGoal']['id'],key)
        self.assertEqual(g['state'],LAUNCHING)
        enemy['pos'] = (0.,20.,-520.)
        m.next_sight = 0.
        m._visibility([])
        self.assertFalse(g['route'])
        self.assertIsNone(a._goal(goal))
        self.assertEqual(a.sorties,1)

    def test_first_sighting_and_reacquisition_create_the_marker_before_losses(self):
        d = battle(MIDWAY)
        m = d.fleet_air
        advance(d,15.)
        enemy = m.wings[BOT].groups[0]
        self.assertEqual(enemy['state'],FLY)
        self.assertFalse(enemy['published'])
        key = enemy['plane_id']
        for x in (0.,12.):
            d.w.events[:] = []
            pos = (x,20.,250.)
            enemy['pos'] = pos
            before = (enemy['count'],enemy['yaw'],enemy['sample'])
            m.next_sight = 0.
            frames = []
            m._visibility(frames)
            self.assertEqual(before,(enemy['count'],enemy['yaw'],enemy['sample']))
            self.assertEqual(enemy['pos'],pos)
            # AA may resolve in the very same tick, before the next movement.
            m.loss(frames,enemy,PLAYER)
            names = [name for name,args in d.w.events]
            self.assertEqual(names.count('receive_addSquadron'),1)
            self.assertEqual(names.count('receive_updateSquadron'),1)
            path = names.index('receive_updateSquadron')
            self.assertLess(names.index('receive_addSquadron'),path)
            self.assertLess(path,names.index('receive_planeDeath'))
            args = d.w.events[path][1]
            self.assertEqual(args[0],key)
            self.assertEqual([n['position'] for n in args[2]],[pos,pos])
            self.assertGreater(args[2][-1]['time'],0.)
            self.assertEqual(enemy['count'],before[0]-1)
            enemy['pos'] = (0.,20.,-520.)
            m.next_sight = 0.
            m._visibility([])
            self.assertFalse(enemy['published'])
            d.w.events[:] = []
            m.next_sight = 0.
            m._visibility([])
            self.assertNotIn('receive_updateSquadron',[name for name,args in d.w.events])

    def test_defensive_fire_disrupts_only_in_range_enemy_strikes(self):
        d = battle()
        m = d.fleet_air
        wing = m.wings[2002]
        g = next(g for g in wing.groups if g['kind']!='Fighter')
        source = d.fleet.ships[PLAYER]
        source.ship['aa'] = [dict(strength=1.,range=40.,defensive=True)]
        g['pos'] = source.position
        self.assertFalse(wing._disrupted(g))
        d.air.aa_factor = 3.
        self.assertTrue(wing._disrupted(g))
        d.air.aa = False
        self.assertFalse(wing._disrupted(g))
        d.air.aa = True
        g['pos'] = (source.position[0]+41.,0.,source.position[2])
        self.assertFalse(wing._disrupted(g))

    def test_player_defense_toggle_loss_attribution_and_reserve_exhaustion(self):
        d = battle()
        m = d.fleet_air
        wing = m.wings[2002]
        advance(d,13.)
        g = wing.groups[0]
        g['pos'] = d.player.position
        for state in d.fleet.living():
            state.ship['aa'] = []
        d.fleet.ships[PLAYER].ship['aa'] = [dict(strength=g['params']['vitality'],range=100.,defensive=False)]
        m.next_sight = 0.
        m._visibility([])
        d.handle(18,cell())
        m.defense([],1.)
        self.assertFalse(d.air.down)
        d.handle(18,cell())
        g['aa_threshold']=1.
        m.defense([],1.)
        self.assertEqual((d.air.down,d.air.down_by_ship,wing.lost),(1,1,1))
        self.assertEqual(m.losses[(PLAYER,2002,'Fighter',BY_SHIP)],1)
        wing.pool['Fighter'] = 0
        attacker = m.wings[1002].groups[0]['plane_id']
        m.loss([],g,attacker,99)
        self.assertEqual((g['state'],g['count']),(DISBANDED,0))
        self.assertEqual(wing.lost,g['maximum'])
        self.assertEqual(d.air.down,1)
        d.score(False,234,BOMB,1,'air',PLAYER,2002)
        d.score(False,567,TORPEDO,1,'air',PLAYER,2002)
        self.assertEqual(d.breakdown['receivedBomb'],234)
        self.assertEqual(d.breakdown['receivedAirTorpedo'],567)
        self.assertEqual(d.breakdown['receivedHE'],0)
        p = results(d)
        self.assertEqual(p[PLAYER]['planes_killed_by_ship'],1)
        self.assertEqual(p[1002]['planes_killed_by_fighters'],g['maximum']-1)
        self.assertEqual(p[2002]['planes_lost'],g['maximum'])
        self.assertEqual(p[BOT]['planes_lost'],0)
        self.assertEqual(p[2002]['damage_tbomb'],567)
        self.assertEqual(p[2002]['damage_bomb'],234)
        self.assertEqual(p[PLAYER]['received_damage_bomb'],234)
        self.assertEqual(p[PLAYER]['shots_bomb'],0)
