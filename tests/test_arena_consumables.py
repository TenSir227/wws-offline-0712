"""Fitted consumables, catapult presentation and carrier deck state. No save."""
import cStringIO
import struct
import sys
import unittest

from test_arena_duel import (ArenaCodec, Duel, MUSASHI, HAKURYU, MIDWAY, SHIMAKAZE,
                             native_ship, opponent, cell, raw, SHIPS)
from test_arena_orders import order
from test_arena_air import path_nodes
from arena_air import AirWing, ASSIGN_ORDER, LAUNCH, IN_LAUNCH_QUEUE, LAUNCHING, FLY, LANDING, READY
from arena_codec import select
from arena_consumables import CONTROL, SCOUT, DEFENSE, BOOST, RAPID, REPAIR, FIGHTER, RELOADER, fitted
from arena_effects import BOT, CATALOG, MAIN, PLAYER, distance
from port_ships import _unfitted


class ConsumablesTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.w = ArenaCodec()

    def setUp(self):
        self.addCleanup(setattr,sys,'stdout',sys.stdout)
        sys.stdout = cStringIO.StringIO()

    def battle(self,sid,items=(),modules=''):
        systems = _unfitted(True)[3]
        systems[2] = (list(items),0)
        row = (True,0,modules,systems)
        ship = native_ship(dict(ships=[(sid,row)],crews=(0,[],({},))),sid)
        d = Duel(self.w,ship,opponent(sid),AirWing(sid,row))
        d.secondaries.guns = {1001:[],2001:[]}
        d.air.initial(self.w)
        d.initial()
        d.next_bot = 10000.
        return d

    def use(self,d,kind):
        return d.handle(21,cell('b',kind))

    def test_duel_bot_repairs_with_fitted_charges_and_keeps_damage_credit(self):
        d = self.battle(HAKURYU)
        d.passive_target = False
        party = d.enemy_repair
        spec = party.spec
        cap = int(d.enemy_full*spec['regenerationHPSpeed']*spec['workTime'])
        use = [select(BOT),self.w.method('Vehicle','consumableUsed',[REPAIR,spec['workTime']]),select()]
        d.score(True,1000)
        self.assertEqual(party.recoverable,500)
        self.assertNotIn(use[1],d.tick(.25))
        d.score(True,500,MAIN,source='flood')
        self.assertEqual(party.recoverable,1000)
        damage = d.enemy_full//2
        d.score(True,damage)
        packets = d.tick(.5)
        index = packets.index(use[1])
        self.assertEqual(packets[index-1:index+2],use)
        self.assertEqual(party.charges,spec['numConsumables']-1)
        before = d.enemy_hp
        packets = d.tick(party.ends)
        self.assertEqual(d.enemy_hp,before+cap)
        self.assertIn(self.w.property('Vehicle','regeneratedHealth',float(cap)),packets)
        self.assertEqual(d.damage,damage+1500)
        d.score(True,2000)
        self.assertNotIn(use[1],d.tick(party.ready-1.))
        self.assertIn(use[1],d.tick(party.ready))

    def test_fleet_repair_updates_each_living_npc_without_crossing_hull_or_stats(self):
        from test_arena_fleet import fleet_scene
        d = fleet_scene()
        ally,enemy = (d.fleet.ships[key] for key in (1002,BOT))
        hit = ally.full//2
        # The passive fixture can be repeatedly hit without triggering Repair Party.
        d.score(False,hit,target=ally.identity,owner=BOT)
        d.tick(3.)
        self.assertEqual(ally.hp,ally.full-hit)
        self.assertEqual(ally.repair.restored,0)
        d.passive_target = False
        for state in d.fleet.ships.values():
            state.next_shot = 10000.
        d.score(False,hit//2,target=ally.identity,owner=BOT)
        d.score(True,hit,target=BOT,owner=PLAYER)
        start = d.tick(4.)
        use = d.w.method('Vehicle','consumableUsed',[REPAIR,ally.repair.spec['workTime']])
        users = {start[index-1]['data'] for index,packet in enumerate(start) if packet==use}
        self.assertEqual(users,{select(ally.identity)['data'],select(enemy.identity)['data']})
        d.score(False,ally.hp,target=ally.identity,owner=BOT)
        enemy_damaged = enemy.hp
        d.tick(6.)
        self.assertEqual(ally.hp,0)
        self.assertEqual(ally.repair.restored,0)
        self.assertGreater(enemy.hp,enemy_damaged)
        self.assertEqual(d.enemy_hp,enemy.hp)
        self.assertEqual(d.stats['restored'],0)
        self.assertEqual(d.fleet.damage[(PLAYER,BOT)]['mainHE'],hit)

    def test_fire_pauses_new_launch_then_resumes_without_resubmitting(self):
        for extinguish in (True,False):
            d = self.battle(HAKURYU)
            self.assertFalse(self.use(d,CONTROL))
            for _ in xrange(4):
                d.score(False,150)
            self.assertTrue(d.air.deck_closed)
            d.air.handle(self.w,ASSIGN_ORDER,order(2,LAUNCH))
            self.assertEqual(d.air.groups[2]['state'],IN_LAUNCH_QUEUE)
            d.tick(3.)
            self.assertEqual(d.air.sorties,0)
            if extinguish:
                self.assertTrue(self.use(d,CONTROL))
                self.assertFalse(self.use(d,CONTROL))
                self.assertEqual(d.consumables.charges[CONTROL],-1)
                d.tick(3.25)
                for _ in xrange(4):
                    d.score(False,100)
                self.assertFalse(d.air.deck_closed)
            else:
                d.tick(18.)
            self.assertEqual(d.air.groups[2]['state'],LAUNCHING)
            self.assertEqual(d.hit_counts['receivedFire'],3 if extinguish else 18)
            self.assertEqual(d.breakdown['receivedFire'],int(d.full*.002)*d.hit_counts['receivedFire'])
            self.assertEqual(d.stats['received'],d.full-d.hp)
            self.assertEqual(d.consumables.burning_until,0.)

    def test_repair_limits_charges_cooldown_and_hull_accounting(self):
        for equipped,charges,delay in (([],3,120.),([0,4283604912],4,80.)):
            d = self.battle(MUSASHI,equipped)
            c = d.consumables
            self.assertEqual(c.charges[REPAIR],charges)
            self.assertFalse(self.use(d,REPAIR))
            d.score(False,30000)
            self.assertTrue(self.use(d,REPAIR))
            self.assertEqual(c.ready[REPAIR],28.+delay)
            self.assertEqual(c.charges[REPAIR],charges-1)
            for i in xrange(1,225):
                d.tick(i*.125)
            self.assertEqual(c.restored,13622)
            self.assertEqual(c.recoverable,15000-13622)
            self.assertFalse(self.use(d,REPAIR))
            d.tick(28.+delay)
            self.assertTrue(self.use(d,REPAIR))
            d.tick(56.+delay)
            self.assertEqual(d.stats['restored'],15000)
            self.assertEqual(d.full-d.hp,d.stats['received']-d.stats['restored'])
            self.assertEqual(c.recoverable,0)
            self.assertEqual(c.charges[REPAIR],charges-2)

    def test_boost_and_defense_expire_on_the_scene_clock(self):
        d = self.battle(SHIMAKAZE)
        base = d.player.maximum
        self.assertTrue(self.use(d,BOOST))
        self.assertAlmostEqual(d.player.maximum,base*1.08)
        self.assertFalse(self.use(d,BOOST))
        d.tick(120.)
        self.assertEqual(d.player.maximum,base)
        self.assertEqual(d.consumables.charges[BOOST],1)
        self.assertFalse(self.use(d,DEFENSE))
        for sid,factor in ((HAKURYU,1.75),(MIDWAY,1.25)):
            d = self.battle(sid)
            d.handle(18,cell())
            self.assertFalse(d.aa)
            enabled = self.use(d,DEFENSE)
            self.assertEqual(enabled[1],self.w.property('Avatar','useATBAandAirDefense',1))
            self.assertEqual(enabled[3],self.w.method('Vehicle','consumableUsed',[DEFENSE,120.]))
            self.assertTrue(d.aa)
            self.assertEqual(d.air.aa_factor,factor)
            d.tick(120.)
            self.assertEqual(d.air.aa_factor,1.)
            d.tick(500.)
            self.assertFalse(self.use(d,DEFENSE))

    def test_reloaders_affect_only_eligible_timers(self):
        d = self.battle(4180588368)
        d.gun_ready[0] = 9.
        d.tick(1.)
        self.assertTrue(self.use(d,RAPID))
        self.assertEqual(d.gun_ready[0],5.)
        self.assertEqual(d.gun_ready[1],0.)
        self.assertEqual(d.consumables.gun_deadline(10.),6.)
        d.tick(14.)
        self.assertEqual(d.consumables.gun_deadline(10.),22.)
        d.tick(16.)
        self.assertEqual(d.consumables.gun_deadline(10.),26.)
        d = self.battle(4065212112)
        self.assertFalse(self.use(d,RELOADER))
        d.tube_ready[0] = 40.
        d.tick(2.)
        packets = self.use(d,RELOADER)
        self.assertEqual(d.tube_ready[0],7.)
        self.assertEqual(packets[1],self.w.method('Vehicle','consumableUsed',[RELOADER,1.]))
        self.assertEqual([m['id'] for m in packets],[25,94,26])
        self.assertFalse(self.use(d,RELOADER))

    def test_surface_catapult_uses_one_slot_and_reactivates_the_model(self):
        for kind,items,icon in ((SCOUT,[],4288085712),(FIGHTER,[0,0,4289896368],4276977360)):
            d = self.battle(MUSASHI,items)
            d.air.patrol_at = 999.  # Uninterrupted recovery is covered separately from losses.
            d.air.enemy_aa = ()
            self.assertFalse(d.air.groups)
            group = d.air.catapult.group
            packets = self.use(d,kind)
            self.assertEqual(group['state'],LAUNCHING)
            self.assertFalse(self.use(d,kind))
            self.assertFalse(self.use(d,FIGHTER if kind==SCOUT else SCOUT))
            added = next(m for m in packets if m['id']==135)
            self.assertEqual(struct.unpack_from('<IBqIBBBBB',raw(added)),
                             (icon,1,(1<<32)|1001,0,1,0,1,1,2))
            self.assertEqual([x[-1] for x in path_nodes(packets[-1])[1]],[2,3,0])
            multiplier = 1.2 if kind==SCOUT else 1.
            self.assertEqual(d.consumables.gun_range(100.),100.*multiplier)
            d.handle(34,cell('f',1.))
            d.handle(35,cell('f',.5))
            for t in range(1,241):
                d.tick(t*.25)
            self.assertEqual(group['state'],FLY)
            self.assertLess(distance(d.player.position,group['pos']),group['radius']+20.)
            self.assertEqual((d.air.sorties,d.stats['airDamage']),(0,0))
            landing = d.tick(d.consumables.ends[kind])
            self.assertEqual(group['state'],LANDING)
            self.assertIn(115,[m['id'] for m in landing])
            self.assertNotIn(83,[m['id'] for m in landing])
            self.assertEqual(d.consumables.gun_range(100.),100.)
            d.tick(d.clock+15.)
            self.assertEqual(group['state'],READY)
            self.assertFalse(self.use(d,kind))
            d.tick(d.consumables.ready[kind])
            ids = [m['id'] for m in self.use(d,kind)]
            self.assertIn(134,ids)
            self.assertNotIn(135,ids)

    def test_surface_fighter_engages_and_scout_loss_ends_effect(self):
        for kind,items in ((SCOUT,[]),(FIGHTER,[0,0,4289896368])):
            d = self.battle(MUSASHI,items)
            # Isolate fighter contact from the opposing ship's fitted AA.
            d.air.enemy_aa = ()
            d.air.combat_rng.seed(712)
            d.bot.position = (-30.,0.,125.)
            d._steer_bot = lambda:None
            d.handle(18,cell())
            self.use(d,kind)
            g = d.air.catapult.group
            packets = []
            for t in xrange(1,321):
                if d.air.patrol:
                    victim = d.air.patrol if kind==FIGHTER else g
                    other = g if kind==FIGHTER else d.air.patrol
                    victim['fight_remaining'] = .0001
                    other['fight_remaining'] = 1000.
                packets.extend(d.tick(t*.25))
                if d.air.lost or d.air.down:
                    break
            self.assertFalse(d.air.threat)
            self.assertEqual(d.stats['planesDown'],int(kind==FIGHTER))
            self.assertEqual(d.stats['planesLost'],int(kind==SCOUT))
            self.assertEqual(d.air.down_by_ship,0)
            add = next(m for m in packets if m['id']==135)
            self.assertEqual(struct.unpack_from('<IBq',raw(add)),
                             (d.air.patrol_spec['plane'],1,(1<<32)|2001))
            kills = [struct.unpack('<qBq',raw(m)) for m in packets if m['id']==126]
            if kind==FIGHTER:
                self.assertEqual(kills,[((1<<32)|2001,6,g['plane_id'])])
                self.assertEqual([ord(raw(m)) for m in packets if m['id']==79],[3])
                self.assertIsNone(d.air.patrol)
                self.assertIsNone(g['intercept'])
                self.assertTrue(d.consumables.active(kind))
                self.assertEqual(g['state'],FLY)
            else:
                self.assertEqual(kills,[(g['plane_id'],6,(1<<32)|2001)])
                self.assertEqual(d.air.losses[('Scout','float')],1)
                self.assertFalse(d.consumables.active(kind))
                self.assertEqual(d.consumables.gun_range(100.),100.)
                self.assertIn(self.w.method('Vehicle','onConsumableInterrupted',[kind]),packets)
                self.assertEqual(g['state'],READY)
                self.assertFalse(self.use(d,kind))
                expiry = d.clock+d.consumables.items[kind]['reloadTime']
                self.assertEqual(d.consumables.ready[kind],expiry)
                d.tick(expiry)
                self.assertIn(134,[m['id'] for m in self.use(d,kind)])

    def test_aa_kill_during_interception_clears_scout_warning_before_removal(self):
        d = self.battle(MUSASHI)
        a = d.air
        self.use(d,SCOUT)
        g = a.catapult.group
        a.clock = max(a.patrol_at,g['sample'])
        a.catapult.tick(self.w,a)
        a.enemy_position = g['pos']
        a._surface_patrol(self.w,[])
        a.patrol['published'] = True
        a._threat(self.w,[],g)
        self.assertIs(a.threat,g)
        g['aa_threshold'] = .0001
        out = []
        a._fleet_aa(self.w,out,.25)
        self.assertEqual(a.losses[('Scout','ship')],1)
        self.assertIsNone(a.threat)
        ids = [m['id'] for m in out]
        self.assertEqual(ids.count(123),1)
        self.assertLess(ids.index(123),ids.index(126))
        self.assertEqual(g['state'],READY)

    def test_unpublished_patrol_is_never_a_visible_aa_target(self):
        a = self.battle(4277057520).air
        a.clock = a.patrol_at
        a.enemy_position = a.position
        a._surface_patrol(self.w,[])
        self.assertFalse(a.patrol['published'])
        out = []
        a.sync_defense(self.w,out)
        self.assertEqual(out,[])
        self.assertEqual(a.aa_tracking[1001],0)
        a.patrol['published'] = True
        a.sync_defense(self.w,out)
        self.assertEqual(a.aa_tracking[1001],a.patrol['plane_id'])

    def test_fitted_aura_slots_and_target_cleanup(self):
        for sid in (3763221968,3765384656):
            self.assertEqual(len(self.battle(sid).air.aa_zones[1001]),5)
        for gun,count in ((3559894736,1),(3558846160,2)):
            d = self.battle(4287510224,modules=struct.pack('<II',3558616784,gun))
            self.assertEqual(len(d.air.aa_zones[1001]),count)
        self.assertEqual(self.battle(4293801680).air.aa_zones[1001],[])
        d = self.battle(4277057520)
        d.air.combat_rng.seed(712)
        d.bot.position = (-30.,0.,180.)
        d._steer_bot = lambda:None
        key = (1<<32)|2001
        tracking = self.w.property('Vehicle','airDefenseTargetId',[key]*3)
        clear = self.w.property('Vehicle','airDefenseTargetId',[0]*3)
        self.assertIn(tracking,d.tick(18.))
        d.tick(18.25)
        self.assertIn(clear,d.handle(18,cell()))
        for step in xrange(1,24):
            d.tick(18.25+step*.25)
        self.assertEqual(d.air.down,0)
        self.assertEqual(d.air.patrol['exposure'],0.)
        d.bot.position = d.player.position
        d.air.patrol['aa_threshold'] = .001
        self.assertTrue(self.use(d,DEFENSE))
        packets = []
        for i in xrange(12):
            packets.extend(d.tick(d.clock+.25))
        self.assertEqual(packets.count(tracking),1)
        self.assertEqual(packets.count(clear),1)
        self.assertLess(packets.index(tracking),next(i for i,m in enumerate(packets) if m['id']==126))
        self.assertLess(packets.index(clear),next(i for i,m in enumerate(packets) if m['id']==112))
        self.assertEqual(d.air.aa_tracking[1001],0)
        self.assertEqual(d.stats['planesDown'],1)
        self.assertEqual(d.hit_counts['planesDownByShip'],1)
        self.assertEqual(d.hit_counts['planesDownByFighter'],0)
        self.assertIsNone(d.air.patrol)

    def test_no_plane_messages_without_the_fitted_hull_and_slot(self):
        seen = unavailable = 0
        for sid,spec in SHIPS.items():
            specs = CATALOG['abilities'].get(str(sid),{})
            for slot,options in enumerate(spec['abilities']):
                for item in options:
                    meta = specs.get(str(item),{})
                    if 'plane' not in meta:
                        continue
                    kind = SCOUT if meta['consumableType']=='scout' else FIGHTER
                    self.assertIn(str(meta['plane']),CATALOG['floatplanes'])
                    for key,module in spec['modules'].items():
                        if module['type']!='_Hull':
                            continue
                        systems = _unfitted(True)[3]
                        systems[2] = ([0]*slot+[item],0)
                        row = (True,0,struct.pack('<I',int(key)),systems)
                        result = fitted(sid,row)
                        if key in CATALOG['catapults'].get(str(sid),{}):
                            self.assertEqual(result[kind]['plane'],meta['plane'])
                            seen += 1
                        else:
                            self.assertNotIn(kind,result)
                            unavailable += 1
        self.assertGreater(seen,400)
        self.assertGreater(unavailable,0)
