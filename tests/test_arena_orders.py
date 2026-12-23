"""1219756 RTS orders against the Ocean simulation. No client or save."""
import cStringIO
import math
import struct
import sys
import unittest

from test_arena_duel import ArenaCodec, Duel, HAKURYU, MIDWAY, scene, cell, raw
from arena_air import (AirWing, CATALOG, ATTACK_SHIP, ATTACK_GROUND, ATTACK_PLANE,
    POINT, ENEMY_SHIP, FRIEND_PLANE, ENEMY_PLANE, FOLLOW_PLANE, ESCORT_PLANE,
    MOVE_TO, LAND, LAUNCH, FLY, LANDING, LAUNCHING, READY, PREPARING, DISBANDED,
    ASSIGN_ORDER, CHANGE_GOAL, REMOVE_ORDER, CANCEL_ALL, EXIT_FIGHT)
from arena_effects import Effects, SCALE, distance, shift
from port_ships import _unfitted


def order(index,command,kind=ENEMY_SHIP,key=2001,x=-30.,z=-15.,angle=255,append=False,edit=None):
    if command in (LAND,LAUNCH):
        return cell('BBBB',index,command,0,int(append))
    prefix = cell('BB',index,command if edit is None else edit)
    team = 1 if kind in (ENEMY_SHIP,ENEMY_PLANE) else -1 if kind==POINT else 0
    goal = struct.pack('<BBq3fbB',1,kind,key,x,0.,z,team,angle)
    return prefix+goal+('' if edit is not None else chr(int(append)))


class FixedDrop(object):
    """Script the draw inputs for hull collision tests only.

    The first draw rounds the inner quota. Each pair is an angle (turns)
    and squared radius, in inside-first order. No shuffle for these fixtures.
    """
    def __init__(self,quota,draws):
        self.values = iter([quota]+[v for pair in draws for v in pair])

    def random(self):
        return next(self.values)

    def shuffle(self,points):
        pass


class NativeOrders(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.w = ArenaCodec()

    def setUp(self):
        original = sys.stdout
        self.addCleanup(setattr,sys,'stdout',original)
        sys.stdout = cStringIO.StringIO()
        self.start()

    def start(self,sid=HAKURYU):
        self.d = Duel(self.w,*scene(sid))
        self.a = self.d.air
        self.a.pattern_rng.seed(712)
        self.a.combat_rng.seed(712)
        # Keep unrelated ship AA out of geometry, order and reserve fixtures.
        self.a.enemy_aa = ()
        self.a.initial(self.w)
        self.d.initial()

    def advance(self,seconds,until=None):
        d = self.d
        result = []
        for frame in xrange(int(seconds*8)):
            batch = d.tick(d.clock+.125)
            for packet in batch:
                if packet.get('lengthBytes')==1:
                    self.assertLess(len(packet['data']),510,packet['id'])
            result.extend(batch)
            if d.outcome or until and until():
                break
        return result

    def post(self,*args,**kwargs):
        return self.a.handle(self.w,ASSIGN_ORDER,order(*args,**kwargs))

    def test_automatic_strike_return_service_and_relaunch(self):
        a,d = self.a,self.d
        a.patrol_at = 999.  # This case exercises a surviving group and deck service.
        group = a.groups[2]
        original = a.pool['Bomber']
        self.assertTrue(self.post(2,ATTACK_SHIP))
        self.assertFalse(self.post(2,ATTACK_SHIP,append=True))
        self.assertEqual(group['state'],LAUNCHING)
        packets = self.advance(35.,lambda:group['spent'] and group['route'][0]['id']==LAND)
        self.assertEqual(d.damage,0)
        self.assertFalse(group['loaded'])
        self.assertEqual(group['route'][0]['id'],LAND)
        self.assertFalse(self.post(2,ATTACK_SHIP))
        self.assertEqual([m['id'] for m in packets if m['id'] in (149,133,113)],[149,133,113])
        self.advance(40.,lambda:group['state']==PREPARING)
        self.assertEqual(group['state'],PREPARING)
        self.assertTrue(self.post(2,ATTACK_SHIP))
        self.assertEqual(group['state'],PREPARING)
        self.assertEqual(a.sorties,1)
        self.assertTrue(a.handle(self.w,CANCEL_ALL,cell('B',2)))
        self.assertNotIn('order',group)
        self.assertFalse(group['route'])
        self.advance(12.,lambda:d.stats['torpedoHits']>0)
        self.assertGreater(d.stats['torpedoHits'],0)
        self.assertEqual(d.stats['airDamage'],d.damage)
        self.assertEqual(a.pool['Bomber'],original-a.lost)
        self.advance(35.,lambda:group['state']==READY)
        self.assertEqual(group['state'],READY)
        self.assertTrue(self.post(2,ATTACK_SHIP))
        self.assertTrue(group['loaded'])
        if a.deck_closed:
            self.assertEqual(a.sorties,1)
            self.assertTrue(d.handle(21,cell('b',0)))
            self.advance(.25)
        self.assertEqual(a.sorties,2)

    def test_edited_direction_locks_only_on_the_final_leg(self):
        # Isolate order edits from an interception during the queued turn.
        self.a.patrol_at = 999.
        self.assertTrue(self.post(2,ATTACK_SHIP))
        group = self.a.groups[2]
        key = group['route'][0]['uniqueID']
        self.advance(12.)
        change = order(2,ATTACK_SHIP,angle=64,edit=key)
        self.assertTrue(self.a.handle(self.w,CHANGE_GOAL,change))
        self.assertEqual(group['route'][0]['uniqueID'],key)
        self.assertFalse(self.a.handle(self.w,CHANGE_GOAL,order(2,MOVE_TO,POINT,0,edit=key)))
        packets = self.advance(20.,lambda:group['lock'])
        release,target,yaw,delay = group['lock']
        self.assertAlmostEqual(distance(group['pos'],release),
                               group['params']['entry'][0]-group['params']['drop']+12.26)
        self.assertGreater(group['pos'][0],release[0])
        self.assertGreater(release[0],target[0])
        self.assertAlmostEqual(math.sin(yaw),-1.,places=4)
        self.assertIn(self.w.method('Avatar','receive_squadronNotify',[2,5]),packets)
        self.assertFalse(self.a.handle(self.w,CHANGE_GOAL,change))
        self.assertFalse(self.a.handle(self.w,CANCEL_ALL,cell('B',2)))
        self.assertFalse(self.a.handle(self.w,REMOVE_ORDER,cell('BB',2,key)))
        self.assertFalse(self.post(2,MOVE_TO,POINT,0))
        self.assertTrue(self.post(2,MOVE_TO,POINT,0,50.,90.,append=True))
        self.advance(12.,lambda:group['route'] and group['route'][0]['id']==MOVE_TO)
        self.assertEqual(group['route'][0]['id'],MOVE_TO)
        self.advance(18.,lambda:group['state']==LANDING or group['route'] and group['route'][0]['id']==LAND)
        self.assertTrue(group['state']==LANDING or group['route'] and group['route'][0]['id']==LAND)

    def test_cancel_before_lock_preserves_payload_and_waypoints_never_score(self):
        self.post(5,ATTACK_SHIP)
        self.advance(12.)
        g = self.a.groups[5]
        self.assertTrue(g.get('approaching'))
        self.assertIsNone(g['lock'])
        self.assertTrue(self.a.handle(self.w,CANCEL_ALL,cell('B',5)))
        self.assertTrue(g['loaded'])
        self.assertTrue(self.post(5,MOVE_TO,POINT,0))
        self.advance(15.)
        self.assertEqual(self.d.damage,0)
        self.assertFalse(g['spent'])
        self.assertTrue(self.post(5,LAND))

    def test_manual_drop_at_empty_point_is_a_miss(self):
        self.assertTrue(self.post(5,ATTACK_GROUND,POINT,0,100.,110.,0))
        packets = self.advance(40.)
        self.assertEqual([m['id'] for m in packets if m['id'] in (148,130,133,113)],[148,133,130,113])
        prepare = next(m for m in packets if m['id']==148)
        self.assertEqual(struct.unpack_from('<qBBB',raw(prepare)),(self.a.groups[5]['plane_id'],0,1,4))
        self.assertEqual(self.d.damage,0)
        self.assertEqual(self.d.stats['bombHits'],0)

    def test_dive_reticle_matches_the_final_leg_through_reversals_and_aura_changes(self):
        for defended in (False,True):
            self.start(MIDWAY)
            a = self.a
            a.patrol_at = 999.
            a.enemy_velocity = (2.2,-.45)
            a.ai_aa_multiplier = 0.
            g = a.groups[4]
            self.assertEqual(g['kind'],'Dive')
            self.assertTrue(self.post(4,ATTACK_SHIP))
            a.threat = g if defended else None
            before = []
            for i in xrange(200):
                before.extend(a.tick(self.w,a.clock+.25))
                if g['lock']:
                    break
            release,center,yaw,delay = g['lock']
            self.assertGreater(distance(center,a.enemy_position),1.)
            marker = '%d|%d|%.9g|%.9g|%.9g|%d' % (g['plane_id'],g['route'][0]['uniqueID'],
                        center[0],center[2],yaw-math.pi,defended)
            notice = self.w.method('Avatar','onChatMessage',[0,'offline_dive','',marker])
            self.assertIn(notice,before)
            a.enemy_velocity = (-2.2,.45)
            a.threat = None if defended else g
            after = []
            for i in xrange(60):
                after.extend(a.tick(self.w,a.clock+.25))
                if not g['lock']:
                    break
            args = raw(next(m for m in after if m['id']==148))
            key,flag,manual,count = struct.unpack_from('<qBBB',args)
            self.assertEqual((key,flag,manual,count),(g['plane_id'],defended,0,g['count']))
            width,length = g['params']['disruptedEllipse' if defended else 'ellipse'][0]
            rx,rz = g['params']['innerRatio']
            inside = 0
            for i in xrange(count):
                x,y,z = struct.unpack_from('<3f',args,11+12*i)
                dx,dz = x-center[0],z-center[2]
                across = (dx*math.cos(yaw)-dz*math.sin(yaw))/width
                along = (dx*math.sin(yaw)+dz*math.cos(yaw))/length
                self.assertLessEqual(across**2+along**2,1.0001)
                inside += int((across/rx)**2+(along/rz)**2<=1.)
            quota = g['params']['innerFraction']*count
            self.assertIn(inside,(math.floor(quota),math.ceil(quota)))
            packet = next(raw(m) for m in after if m['id']==133)
            index,x,y,z,vx,vy,vz = struct.unpack('<B6f',packet)
            self.assertLess(distance((x,y,z),center),.0001)
            self.assertAlmostEqual(vx,2.2,5)
            self.assertIn(self.w.method('Avatar','onChatMessage',[0,'offline_dive','',str(key)]),after)

    def test_fighter_disruption_widens_real_bomb_and_torpedo_drop_patterns(self):
        for index,method in ((5,148),(2,149)):
            patterns = []
            for disrupted in (False,True):
                self.start()
                a,d = self.a,self.d
                a.patrol_at = 999.
                g = a.groups[index]
                # Reproduce an escort fighter's passive aura without changing
                # the moving ship or destroying planes in this geometry check.
                a.threat = g if disrupted else None
                self.assertTrue(self.post(index,ATTACK_GROUND,POINT,0,120.,120.,0))
                packets = self.advance(60.,lambda:g['spent'])
                data = raw(next(m for m in packets if m['id']==method))
                key,flag,manual,count = struct.unpack_from('<qBBB',data)
                self.assertEqual((key,flag,manual,count),(g['plane_id'],int(disrupted),1,g['maximum']))
                points = [struct.unpack_from('<3f',data,11+i*12) for i in range(count)]
                patterns.append(points)
                self.advance(5.)
                self.assertEqual(d.stats['bombHits']+d.stats['torpedoHits'],0)
                self.assertEqual(d.shots['bomb']+d.shots['airTorpedo'],count)
            if method==148:
                self.assertGreater(max(abs(p[0]-120.) for p in patterns[1]),
                                   max(abs(p[0]-120.) for p in patterns[0]))
            else:
                # Torpedoes start under the same slots; their directions fan
                # out to the widened aiming points carried by the live trails.
                self.assertGreater(g['params']['disruptedSpread'][1],g['params']['spread'][1])

    def test_release_marker_and_confirmation_use_separate_updates(self):
        for index in (2,5):
            self.start()
            a = self.a
            a.patrol_at = self.d.next_bot = 999.
            g = a.groups[index]
            self.assertTrue(self.post(index,ATTACK_GROUND,POINT,0,0.,50.,0))
            events = []
            for step in xrange(1,21*50):
                for m in a.tick(self.w,step/21.):
                    if m['id'] in (83,148,149,133,130,113,141):
                        events.append((step,ord(raw(m)[1]) if m['id']==83 else m['id']))
                if events and events[-1][1]==6:
                    break
            ids = [k for t,k in events]
            self.assertEqual(ids,[5,4,149,133,141,113,6] if index==2 else [5,4,148,133,130,113,6])
            times = {k:t/21. for t,k in events}
            self.assertAlmostEqual(times[113]-times[133],.3,delta=.05)
            self.assertEqual(times[113],times[6])
            self.assertEqual(times[4],times[149 if index==2 else 148])
            if index==2:
                self.assertAlmostEqual(times[113]-times[149],.7,delta=.05)
                self.assertEqual(times[141],times[113])
            else:
                self.assertEqual(times[130],times[133])

    def test_manual_torpedo_run_includes_flight_between_lock_and_pattern(self):
        a = self.a
        a.patrol_at = self.d.next_bot = 999.
        self.assertTrue(self.post(2,ATTACK_GROUND,POINT,0,0.,50.,0))
        frames = {}
        positions = []
        for step in xrange(1,21*50):
            for m in a.tick(self.w,step/21.):
                if m['id']==83 and ord(raw(m)[0])==2:
                    key = ord(raw(m)[1])
                    if key in (5,4,6):
                        self.assertNotIn(key,frames)
                        frames[key] = step
            if 5 in frames:
                positions.append(a.groups[2]['pos'])
            if 6 in frames:
                break
        # PJAB003 ground drops have a roughly 2.1 s run before the
        # 0.7 s drop window. The original entry calculation cut it short.
        self.assertAlmostEqual((frames[4]-frames[5])/21.,2.1,delta=.2)
        self.assertAlmostEqual((frames[6]-frames[4])/21.,.7,delta=.05)
        remaining = [distance(pos,(0.,0.,50.)) for pos in positions]
        self.assertTrue(all(a>=b for a,b in zip(remaining,remaining[1:])))
        self.assertGreater(len(set(remaining)),8)
        self.assertAlmostEqual(remaining[-1],46.+12.26)

    def test_queued_return_notice_waits_until_the_waypoint_is_done(self):
        a = self.a
        a.patrol_at = self.d.next_bot = 999.
        self.assertTrue(self.post(0,LAUNCH))
        g = a.groups[0]
        self.advance(18.,lambda:g['state']==FLY)
        self.assertTrue(self.post(0,MOVE_TO,POINT,0,60.,75.))
        command = self.post(0,LAND,append=True)
        notice = self.w.method('Avatar','receive_squadronNotify',[0,7])
        self.assertNotIn(notice,command)
        before = self.advance(35.,lambda:g['route'] and g['route'][0]['id']==LAND)
        self.assertNotIn(notice,before)
        returning = self.advance(1.)
        self.assertEqual(returning.count(notice),1)
        self.assertEqual(g['state'],FLY)
        self.assertNotIn(notice,self.advance(40.,lambda:g['state']==READY))
        self.assertEqual(g['state'],READY)

    def test_last_aircraft_lost_after_marker_does_not_release(self):
        a = self.a
        a.patrol_at = 999.
        g = a.groups[2]
        self.assertTrue(self.post(2,ATTACK_GROUND,POINT,0,0.,50.,0))
        batch = []
        for frame in xrange(1,21*50):
            batch += a.tick(self.w,frame/21.)
            if any(m['id']==133 for m in batch):
                break
        self.assertTrue(any(m['id']==133 for m in batch))
        self.assertFalse(any(m['id'] in (113,141) for m in batch))
        self.assertTrue(g['loaded'])
        for _ in xrange(g['count']):
            a._air_loss(self.w,batch,g,a.enemy_id)
        batch += a.tick(self.w,a.clock+1.)
        self.assertNotIn('strike',g)
        self.assertFalse(any(m['id'] in (113,141) for m in batch))
        self.assertNotIn(self.w.method('Avatar','receive_squadronNotify',[2,6]),batch)
        self.assertEqual(a.effects.shots['airTorpedo'],0)

    def test_torpedo_models_match_their_lanes_and_live_trails(self):
        self.a.patrol_at = 999.
        g = self.a.groups[2]
        self.assertTrue(self.post(2,ATTACK_GROUND,POINT,0,0.,50.,0))
        begin = self.advance(35.,lambda:g['spent'])
        release,target,yaw,delay = g['lock']
        flight = next(raw(m) for m in begin if m['id']==149)
        self.assertEqual(struct.unpack_from('<qBBB',flight),(g['plane_id'],0,1,4))
        self.assertEqual([m['id'] for m in begin if m['id'] in (149,113,133)],[149])
        self.assertAlmostEqual(distance(release,target),46.)
        # The client adds a 12-unit forward offset to this path for each model.
        # Their aiming positions must still be ahead when the attack starts.
        expected = [(-3.2,-1.125),(3.2,1.125),(-9.6,-3.375),(9.6,3.375)]
        points = []
        for i,(across,aim) in enumerate(expected):
            point = struct.unpack_from('<3f',flight,11+12*i)
            points.append(point)
            self.assertAlmostEqual(point[0],-across,delta=.04)
            self.assertAlmostEqual(point[1],-g['params']['depth'])
            self.assertLessEqual(abs(g['strike']['aims'][i][0]+aim),1.125)
            self.assertLess(point[2],shift(g['pos'],yaw,12.)[2])
        aims = list(g['strike']['aims'])
        fired = self.advance(3.,lambda:self.d.shots['airTorpedo'])
        self.assertAlmostEqual(distance(g['pos'],release),12.26)
        self.assertEqual([m['id'] for m in fired if m['id'] in (149,141,133,113)],[133,141,113])
        pack = next(raw(m) for m in fired if m['id']==141)
        self.assertEqual(pack[:2],'\0\4')
        for i,point in enumerate(points):
            trail = struct.unpack_from('<I6fiiHI',pack,2+42*i)
            self.assertEqual(trail[0],g['params']['item'])
            self.assertEqual(trail[1:4],point)
            self.assertEqual(trail[5],0.)
            self.assertLess(trail[6],0.)
            self.assertAlmostEqual(math.hypot(trail[4],trail[6]),g['params']['speed']*SCALE,places=5)
            projected = point[0]+(aims[i][2]-point[2])*trail[4]/trail[6]
            self.assertAlmostEqual(projected,aims[i][0],places=4)
        self.assertEqual(self.d.damage,0)
        ending = self.advance(9.,lambda:not g['lock'])
        self.assertFalse(g['lock'])
        self.assertEqual(g['route'][0]['id'],LAND)
        self.assertAlmostEqual(g['pos'][1],g['params']['exitHeight'][1])
        self.assertAlmostEqual(distance(g['pos'],release),g['params']['exitDistance'][1]-12.26)
        self.assertNotIn(133,[m['id'] for m in ending])

    def test_contact_notices_and_defensive_effect_only_during_attack(self):
        self.post(2,ATTACK_SHIP)
        g = self.a.groups[2]
        packets = self.advance(18.)
        # Make the first fighter contact lethal even for a very brief crossing.
        g['fight_remaining'] = .001
        packets += self.advance(28.)
        notices = [(m['id'],raw(m)) for m in packets if m['id'] in (122,123,120)]
        self.assertEqual([v[0] for v in notices],[122,120,123,120])
        self.assertEqual(notices[0][1],notices[2][1])
        self.assertEqual([struct.unpack('<qB',data) for n,data in notices if n==120],
                         [(g['plane_id'],1),(g['plane_id'],0)])
        self.assertIsNone(self.a.threat)
        self.assertGreater(self.d.stats['planesLost'],0)

    def test_patrol_engagement_clears_pending_targets_and_conserves_ammo(self):
        self.a.aa_components = ()  # The fighters must earn all three kills.
        self.advance(18.)
        a = self.a
        key = a.patrol['plane_id']
        self.assertFalse(self.post(0,ATTACK_SHIP))
        self.assertFalse(self.post(2,ATTACK_PLANE,ENEMY_PLANE,key))
        self.assertTrue(self.post(0,ATTACK_PLANE,ENEMY_PLANE,key))
        self.assertFalse(self.post(1,MOVE_TO,POINT,0,600.,800.))
        self.assertTrue(self.post(1,MOVE_TO,POINT,0,540.,520.))
        self.assertTrue(self.post(1,ATTACK_PLANE,ENEMY_PLANE,key,append=True))
        self.advance(45.,lambda:a.patrol is None)
        self.assertEqual(a.down,3)
        self.assertEqual(self.d.stats['planesDown'],3)
        self.assertEqual(a.down_by_ship,0)
        self.assertEqual(self.d.damage,0)
        self.assertFalse(a.groups[0]['route'])
        self.assertEqual([r['id'] for r in a.groups[1]['route']],[MOVE_TO])
        self.assertTrue(0. < a.groups[0]['ammo'] < a.groups[0]['params']['ammo'])
        self.assertFalse(self.post(0,ATTACK_PLANE,ENEMY_PLANE,key))
        self.assertIsNone(a.groups[0]['intercept'])

    def test_fighter_uses_elapsed_ammo_even_before_first_kill(self):
        self.a.aa_components = ()
        self.advance(18.)
        a = self.a
        fighter = a.groups[0]
        a.patrol['fight_remaining'] = 999.
        self.post(0,ATTACK_PLANE,ENEMY_PLANE,a.patrol['plane_id'])
        self.advance(32.,lambda:fighter['intercept'])
        self.assertTrue(fighter['intercept'])
        before = fighter['ammo']
        a._intercept(self.w,[],fighter,.25)
        self.assertAlmostEqual(fighter['ammo'],before-.25)
        fighter['ammo'] = .01
        a._intercept(self.w,[],fighter,.25)
        self.assertEqual(fighter['ammo'],0.)
        self.assertEqual(fighter['route'][0]['id'],LAND)
        self.assertIsNone(fighter['intercept'])

    def test_break_contact_and_empty_fighter_must_go_home(self):
        self.a.aa_components = ()
        self.advance(18.)
        a = self.a
        fighter = a.groups[0]
        self.assertFalse(self.post(0,EXIT_FIGHT,POINT,0))
        self.post(0,ATTACK_PLANE,ENEMY_PLANE,a.patrol['plane_id'])
        self.advance(32.,lambda:fighter['intercept'])
        self.assertTrue(fighter['intercept'])
        opponent = fighter['intercept']
        before = fighter['count']
        self.assertGreater(before,1)
        self.assertEqual(fighter['params']['exitPenalty'],1)
        self.assertTrue(self.post(0,EXIT_FIGHT,POINT,0,80.,140.))
        self.assertIsNone(fighter['intercept'])
        self.assertEqual(fighter['count'],before-1)
        self.assertEqual(a.plane_loss_attackers[opponent,'Fighter',8],1)
        self.assertFalse(self.post(0,EXIT_FIGHT,POINT,0,80.,140.))
        self.assertEqual(fighter['count'],before-1)
        fighter['ammo'] = .01
        x,y,z = fighter['pos']
        self.assertTrue(self.post(0,ATTACK_GROUND,POINT,0,x,z))
        self.advance(12.,lambda:fighter['route'] and fighter['route'][0]['id']==LAND)
        self.assertEqual(fighter['ammo'],0.)
        self.assertEqual(fighter['route'][0]['id'],LAND)
        self.assertEqual(self.d.damage,0)

    def test_zero_exit_penalty_keeps_the_whole_group(self):
        self.a.aa_components = ()
        self.advance(18.)
        a = self.a
        fighter = a.groups[0]
        self.post(0,ATTACK_PLANE,ENEMY_PLANE,a.patrol['plane_id'])
        self.advance(32.,lambda:fighter['intercept'])
        self.assertTrue(fighter['intercept'])
        fighter['params']['exitPenalty'] = 0
        before = fighter['count']
        self.assertTrue(self.post(0,EXIT_FIGHT,POINT,0,80.,140.))
        self.assertIsNone(fighter['intercept'])
        self.assertEqual(fighter['count'],before)

    def test_escort_follows_current_position_and_prevents_circular_orders(self):
        a = self.a
        self.d.next_bot = float('inf')  # Keep this escort fixture clear of flight-deck fires.
        self.post(2,MOVE_TO,POINT,0,20.,140.)
        self.post(0,ESCORT_PLANE,FRIEND_PLANE,a.groups[2]['plane_id'])
        self.advance(28.)
        g = a.groups[0]
        self.assertFalse(self.post(2,FOLLOW_PLANE,FRIEND_PLANE,g['plane_id']))
        self.assertFalse(self.post(0,FOLLOW_PLANE,FRIEND_PLANE,g['plane_id']))
        self.assertTrue(self.post(2,MOVE_TO,POINT,0,90.,180.))
        self.advance(15.)
        self.assertLess(distance(g['pos'],a.groups[2]['pos']),40.)
        self.assertTrue(self.post(2,LAND))
        self.advance(25.,lambda:a.groups[2]['state']==LANDING)
        self.assertEqual(a.groups[2]['state'],LANDING)
        self.assertFalse(g['route'])

    def test_airframe_exhaustion_and_partial_replacements(self):
        a,w = self.a,self.w
        # This fixture checks reserve airframes, independent of the deck
        # being closed by an incoming salvo during the second launch.
        self.d.next_bot = 999.
        g = a.groups[2]
        self.post(2,LAUNCH)
        self.advance(12.)
        a.pool['Bomber'] = 2
        for _ in xrange(g['count']):
            a._air_loss(w,[],g,a.enemy_id)
        self.assertEqual((g['state'],g['count'],a.pool['Bomber']),(PREPARING,2,0))
        self.advance(50.)
        self.assertTrue(self.post(2,LAUNCH))
        self.advance(12.)
        for _ in xrange(g['count']):
            a._air_loss(w,[],g,a.enemy_id)
        self.assertEqual((g['state'],g['count'],a.pool['Bomber']),(DISBANDED,0,0))
        self.assertFalse(self.post(2,LAUNCH))
        self.assertEqual(a.lost,6)
        self.assertEqual(a.sorties,2)

    def test_opening_service_defers_launch_and_does_not_spend_reserves(self):
        a = self.a
        before = dict(a.pool)
        out = a.opening_service(self.w)
        self.assertEqual(len(out),len(a.groups))
        g = a.groups[2]
        self.assertEqual(g['state'],PREPARING)
        self.assertAlmostEqual(g['ready_at'],g['count']*g['params']['service']*a.prep_factor)
        self.assertTrue(self.post(2,LAUNCH))
        a.tick(self.w,g['ready_at']-.01)
        self.assertEqual(g['state'],PREPARING)
        a.tick(self.w,g['ready_at'])
        self.assertEqual(g['state'],LAUNCHING)
        self.assertEqual(a.pool,before)

    def test_escort_accepts_only_pending_launch_and_clears_on_cancellation(self):
        a = self.a
        a.opening_service(self.w)
        cover,target = a.groups[0],a.groups[2]
        key = target['plane_id']
        self.assertFalse(self.post(0,ESCORT_PLANE,FRIEND_PLANE,key))
        self.assertTrue(self.post(2,ATTACK_SHIP))
        self.assertTrue(self.post(0,ESCORT_PLANE,FRIEND_PLANE,key))
        self.assertEqual(cover['route'][0]['primaryGoal']['position'],a.position)
        self.assertFalse(self.post(2,FOLLOW_PLANE,FRIEND_PLANE,cover['plane_id']))
        self.assertTrue(a.handle(self.w,CANCEL_ALL,cell('B',2)))
        self.assertFalse(cover['route'])
        self.assertFalse(self.post(0,ESCORT_PLANE,FRIEND_PLANE,key))
        self.assertEqual(a.sorties,0)
        self.assertTrue(self.post(2,LAUNCH))
        self.assertTrue(self.post(0,FOLLOW_PLANE,FRIEND_PLANE,key))
        a.deck_closed = True
        a.tick(self.w,max(g['ready_at'] for g in a.groups)+.25)
        self.assertTrue(a.handle(self.w,REMOVE_ORDER,cell('BB',2,target['order'])))
        self.assertFalse(cover['route'])
        self.assertEqual(target['state'],READY)

    def test_escort_waits_over_the_ship_for_a_later_takeoff(self):
        a = self.a
        a.patrol_at = self.d.next_bot = 999.
        a.opening_service(self.w)
        cover,target = a.groups[0],a.groups[2]
        target['ready_at'] = cover['ready_at']+cover['duration']+5.
        self.assertTrue(self.post(2,MOVE_TO,POINT,0,20.,140.))
        self.assertTrue(self.post(0,ESCORT_PLANE,FRIEND_PLANE,target['plane_id']))
        self.advance(target['ready_at']-1.)
        self.assertEqual((cover['state'],target['state']),(FLY,PREPARING))
        self.assertEqual(cover['route'][0]['id'],ESCORT_PLANE)
        self.advance(target['duration']+20.)
        self.assertEqual(target['state'],FLY)
        self.assertLess(distance(cover['pos'],target['pos']),40.)
        self.assertEqual(cover['route'][0]['primaryGoal']['id'],target['plane_id'])

    def test_unspent_flight_keeps_manual_control_past_nominal_fuel(self):
        self.a.patrol_at = self.d.next_bot = 999.
        self.post(2,LAUNCH)
        self.advance(15.)
        g = self.a.groups[2]
        self.a.tick(self.w,self.a.clock+g['params']['fuel']+1.)
        self.assertFalse(g['fuel_warning'])
        self.assertTrue(self.post(2,MOVE_TO,POINT,0,50.,110.))

    def test_fuel_return_can_not_be_overridden(self):
        self.post(0,MOVE_TO,POINT,0,350.,280.)
        self.advance(12.)
        g = self.a.groups[0]
        g['fuel_until'] = 13.
        self.advance(2.)
        self.assertTrue(g['fuel_warning'])
        self.assertFalse(self.post(0,MOVE_TO,POINT,0,400.,200.))
        self.assertEqual(g['route'][0]['id'],LAND)
        self.advance(20.)
        self.assertEqual(g['state'],READY)

    def test_both_carriers_can_win_with_only_native_orders(self):
        for sid, sequence in ((HAKURYU,[2,0,5,3,6,4]),(MIDWAY,[2,0,4,3,5])):
            self.start(sid)
            a,d = self.a,self.d
            # Exercise the same order sequence with reproducible dispersion.
            d.effects.dispersion_rng.seed(717)
            for i in sequence:
                if i:
                    self.assertTrue(self.post(i,ATTACK_SHIP))
                else:
                    self.assertTrue(self.post(0,ESCORT_PLANE,FRIEND_PLANE,a.groups[2]['plane_id']))
            # Send each returning group back up when its service finishes.
            # The second wave need not become ready on the same tick.
            self.advance(95.)
            for _ in xrange(60):
                if d.outcome:break
                if a.deck_closed:
                    from arena_consumables import CONTROL
                    d.handle(21,cell('b',CONTROL))
                for g in a.groups:
                    if g['state']==READY and g['kind']!='Fighter':
                        self.assertTrue(self.post(g['index'],ATTACK_SHIP))
                self.advance(5.)
            self.assertEqual(d.outcome,'win')
            self.assertEqual(d.stats['airDamage']+d.stats['fireDamage']+d.stats['floodDamage'],
                             d.enemy_full+d.enemy_repair.restored)
            self.assertEqual(d.stats['mainHits'],0)
            for key in ('bombHits','torpedoHits','planesDown','planesLost'):
                self.assertGreater(d.stats[key],0)
            self.assertEqual(d.tick(d.clock+1.),[])

    def test_all_flight_controls_use_their_own_manual_permission_and_complete_sorties(self):
        plans = allowed = strikes = groups = 0
        for sid,spec in CATALOG.items():
            for key in spec['groups']:
                plans += 1
                row = (True,0,struct.pack('<I',int(key)),_unfitted(True)[3])
                a = AirWing(int(sid),row)
                a.initial(self.w)
                a.effects = Effects(self.w)
                a.enemy_full = 50000
                a.patrol_at = 999.
                allowed += int(a.manual)
                for g in a.groups:
                    groups += 1
                    i = g['index']
                    trial = order(i,ATTACK_GROUND,POINT,0,10.,55.)
                    self.assertEqual(bool(a.handle(self.w,ASSIGN_ORDER,trial)),a.manual)
                    if g['kind']=='Fighter':
                        command = order(i,MOVE_TO,POINT,0,20.,135.)
                    else:
                        command = order(i,ATTACK_SHIP)
                        strikes += 1
                    self.assertTrue(a.handle(self.w,ASSIGN_ORDER,command))
                released = {}
                for step in xrange(1,601):
                    packets = a.tick(self.w,step*.5)
                    # 133 supplies the target. 113 confirms the actual release.
                    for packet in packets:
                        if packet['id'] == 113:
                            index = (struct.unpack_from('<q',raw(packet))[0]>>32)-1
                            self.assertNotIn(index,released)
                            released[index] = a.groups[index]['count']
                            self.assertGreater(released[index],0)
                    for g in a.groups:
                        if g['kind']=='Fighter' and g['state']==FLY and not g['route']:
                            a.handle(self.w,ASSIGN_ORDER,order(g['index'],LAND))
                    if all(g['state']==READY for g in a.groups):
                        break
                self.assertEqual(set(released),set(g['index'] for g in a.groups if g['kind']!='Fighter'),sid)
                self.assertEqual(a.effects.shots['airTorpedo']+a.effects.shots['bomb'],
                                 sum(released.values()),sid)
                self.assertTrue(all(g['state']==READY for g in a.groups),sid)
                self.assertEqual(a.sorties,len(a.groups))
                self.assertFalse(a.active)
        self.assertEqual((plans,allowed,groups,strikes),(78,67,425,274))

    def test_every_manual_plan_completes_the_point_attack_and_fighter_run(self):
        plans = strikes = fighters = 0
        for sid,spec in CATALOG.items():
            for key in spec['groups']:
                row = (True,0,struct.pack('<I',int(key)),_unfitted(True)[3])
                a = AirWing(int(sid),row)
                if not a.manual:
                    continue
                plans += 1
                a.initial(self.w)
                a.effects = Effects(self.w)
                a.enemy_full = 50000
                a.patrol_at = 999.
                expected = set()
                expected_runs = set()
                for g in a.groups:
                    i = g['index']
                    request = order(i,ATTACK_GROUND,POINT,0,40.,80.,(i*29+5)%255)
                    self.assertTrue(a.handle(self.w,ASSIGN_ORDER,request))
                    if g['kind']=='Fighter':
                        expected_runs.add(g['plane_id'])
                        fighters += 1
                    else:
                        expected.add(i)
                        strikes += 1
                released,runs = set(),set()
                for step in xrange(1,501):
                    for packet in a.tick(self.w,step*.5):
                        buf = raw(packet)
                        if packet['id']==133:
                            i,x,y,z,vx,vy,vz = struct.unpack('<B6f',buf)
                            self.assertEqual((x,y,z,vx,vy,vz),(40.,0.,80.,0.,0.,0.))
                            self.assertNotIn(i,released)
                            released.add(i)
                        elif packet['id']==125:
                            plane,form = struct.unpack('<qI',buf)
                            if form==16:
                                self.assertNotIn(plane,runs)
                                runs.add(plane)
                        elif packet['id'] in (148,149):
                            plane,disrupted,manual,count = struct.unpack_from('<qBBB',buf)
                            self.assertEqual((disrupted,manual),(0,1))
                            self.assertGreater(count,0)
                            self.assertEqual(len(buf),11+12*count)
                    for g in a.groups:
                        if g['kind']=='Fighter' and g['state']==FLY and not g['route']:
                            self.assertLess(g['ammo'],g['params']['ammo'])
                            a.handle(self.w,ASSIGN_ORDER,order(g['index'],LAND))
                    if all(g['state']==READY for g in a.groups):
                        break
                self.assertEqual(released,expected,(sid,key))
                self.assertEqual(runs,expected_runs,(sid,key))
                self.assertEqual(a.effects.shots['airTorpedo']+a.effects.shots['bomb'],
                                 sum(g['maximum'] for g in a.groups if g['kind']!='Fighter'))
                self.assertTrue(all(g['state']==READY for g in a.groups),(sid,key))
                self.assertFalse(a.active)
        self.assertEqual((plans,strikes,fighters),(67,237,133))

    def strafe_scene(self,ammo=None,height=13.):
        a = self.a
        a.patrol_at = 999.
        g = a.groups[0]
        self.post(0,LAUNCH)
        self.advance(15.,lambda:g['state']==FLY)
        self.post(0,ATTACK_GROUND,POINT,0,0.,29.,0)
        a.patrol = dict(plane_id=(1<<32)|a.enemy_id,icon=g['icon'],
                       pos=(0.,height,10.),count=3,kind='Fighter',registered=True)
        g.update(pos=(0.,13.,0.),yaw=0.,lock=((0.,0.,0.),(0.,0.,29.),0.,.3))
        g['strike'] = dict(manual=True)
        if ammo is not None:
            g['ammo'] = ammo
        a._prime(self.w,[],g)
        return a,g

    def test_nearly_empty_strafe_cannot_instantly_destroy_two_planes(self):
        a,g = self.strafe_scene(ammo=.01)
        a.clock += .25
        a._continue_attack(self.w,[],g,.25)
        self.assertEqual(a.down,0)
        self.assertEqual(g['ammo'],0.)

    def test_strafe_contact_uses_exposure_and_height_not_two_plane_cap(self):
        a,g = self.strafe_scene()
        # Keep the patrol in the sweep to exercise a complete burst.
        for _ in xrange(18):
            if a.patrol:
                a.patrol['pos'] = shift(g['pos'],0.,10.,0.,13.)
            a.clock += .25
            a._continue_attack(self.w,[],g,.25)
            if not a.patrol:
                break
        self.assertEqual(a.down,3)
        self.start()
        a,g = self.strafe_scene(height=100.)
        for _ in xrange(4):
            a.clock += .25
            a._continue_attack(self.w,[],g,.25)
        self.assertEqual(a.down,0)

    def test_waypoint_chain_edit_remove_and_cancel_keeps_unspent_payload(self):
        a = self.a
        a.patrol_at = 999.
        for i in range(5):
            self.assertTrue(self.post(2,MOVE_TO,POINT,0,100.+i*10.,180.,append=True))
        g = a.groups[2]
        self.assertFalse(self.post(2,MOVE_TO,POINT,0,0.,0.,append=True))
        keys = [o['uniqueID'] for o in g['route']]
        self.assertEqual(len(set(keys)),5)
        self.assertTrue(a.handle(self.w,CHANGE_GOAL,
                        order(2,MOVE_TO,POINT,0,80.,160.,edit=keys[2])))
        self.assertEqual(g['route'][2]['primaryGoal']['position'],(80.,0.,160.))
        self.assertTrue(a.handle(self.w,REMOVE_ORDER,cell('BB',2,keys[1])))
        self.assertEqual([o['uniqueID'] for o in g['route']],keys[:1]+keys[2:])
        self.advance(15.,lambda:g['state']==FLY)
        self.assertTrue(a.handle(self.w,CANCEL_ALL,cell('B',2)))
        self.assertFalse(g['route'])
        self.assertTrue(g['loaded'])
        self.assertFalse(g['spent'])
        self.assertEqual(self.d.damage,0)

    def midway_ap_drop(self,inner,outer):
        from test_arena_duel import MUSASHI
        row = _unfitted(True)
        row = row[:2]+(struct.pack('<I',3337498608),row[3])
        self.a = AirWing(MIDWAY,row)
        # Four inner and two outer impacts, with controlled longitudinal offsets.
        self.a.pattern_rng = FixedDrop(.8,[(0.,.25),(.5,.25),(.25,inner),(.75,inner),
                                            (.25,outer),(.75,outer)])
        self.d = d = Duel(self.w,scene(MIDWAY)[0],scene(MUSASHI)[0],self.a)
        self.a.enemy_aa = ()
        self.a.initial(self.w)
        d.initial()
        self.a.patrol_at = d.next_bot = 999.
        d._steer_bot = lambda:None
        d.bot.position = (0.,0.,50.)
        self.assertTrue(self.post(4,ATTACK_GROUND,POINT,0,0.,50.,0))
        return d,self.advance(50.,lambda:d.stats['bombHits']>0)

    def test_fitted_midway_ap_drop_on_musashi_keeps_normal_penetration_ribbons(self):
        d,packets = self.midway_ap_drop(.10,.38)
        self.assertEqual(d.hit_counts['armorBombpenetration'],6)
        self.assertEqual(d.stats['bombHits'],6)
        # Six hits each take 1320 from the hull, with at most 7700 more
        # available in Musashi's fitted casemate.
        self.assertEqual(d.damage,6*1320+7700)
        self.assertEqual(d.effects.section_hp[2001]['Cas'],0)
        self.assertEqual(packets.count(self.w.method('Avatar','onRibbon',[21])),6)
        self.assertNotIn(self.w.method('Avatar','onRibbon',[22]),packets)

    def test_fitted_midway_ricochet_counts_a_hit_without_damage(self):
        d,packets = self.midway_ap_drop(.16,.42)
        self.assertEqual(d.stats['bombHits'],6)
        self.assertEqual(d.hit_counts['armorBombpenetration'],5)
        self.assertEqual(d.hit_counts['armorBombricochet'],1)
        self.assertEqual(d.damage,5*2640)
        self.assertEqual(d.effects.section_hp[2001]['Cas'],7700-5*1320)
        self.assertEqual(packets.count(self.w.method('Avatar','onRibbon',[21])),5)
        self.assertEqual(packets.count(self.w.method('Avatar','onRibbon',[23])),1)

    def test_bow_on_ship_can_pass_between_manual_torpedo_lanes(self):
        # This collision fixture requires the centre line of each lane.
        self.a.pattern_rng.random = lambda:.5
        self.a.patrol_at = self.d.next_bot = 999.
        self.d._steer_bot = lambda:None
        self.d.bot.position = (0.,0.,50.)
        self.assertTrue(self.post(2,ATTACK_GROUND,POINT,0,0.,50.,0))
        self.advance(65.)
        self.assertEqual(self.d.shots['airTorpedo'],4)
        self.assertEqual(self.d.stats['torpedoHits'],0)
        self.assertEqual(self.d.damage,0)

    def test_manual_bombs_and_torpedoes_hit_fixed_target_once_and_rearm(self):
        for index,metric,shot in ((5,'bombHits','bomb'),(2,'torpedoHits','airTorpedo')):
            self.start()
            a,d = self.a,self.d
            a.patrol_at = d.next_bot = 999.
            d._steer_bot = lambda:None
            d.enemy_fires.charges = 0
            d.bot.position = (0.,0.,50.)
            # A bow-on ship fits between the two center lanes of this drop.
            if shot=='airTorpedo':
                d.bot.yaw = math.pi/2.
            g = a.groups[index]
            maximum = g['maximum']
            self.assertTrue(self.post(index,ATTACK_GROUND,POINT,0,0.,50.,0))
            self.advance(55.,lambda:d.stats[metric]>0)
            self.assertGreater(d.stats[metric],0)
            self.assertLessEqual(d.stats[metric],maximum)
            self.assertEqual(d.shots[shot],maximum)
            self.assertFalse(g['loaded'])
            self.assertFalse(self.post(index,ATTACK_GROUND,POINT,0,0.,50.,0))
            self.advance(90.,lambda:g['state']==READY)
            self.assertEqual(g['state'],READY)
            self.assertEqual(d.shots[shot],maximum)
            self.assertTrue(self.post(index,ATTACK_GROUND,POINT,0,0.,50.,0))
            self.assertTrue(g['loaded'])
