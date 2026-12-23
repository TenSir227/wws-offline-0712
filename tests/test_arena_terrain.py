"""Verify real 1219756 coast data through the offline terrain operations."""
import json
import os
import sys
import unittest

SERVER = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),'server')
sys.path.insert(0,SERVER)
from arena_terrain import for_map
from arena_duel import Driver
from arena_effects import distance, Effects, PLAYER, MAIN, SECONDARY
from arena_codec import ArenaCodec
from arena_fleet import FleetDuel
from port_arena import native_ship
from port_ships import _unfitted


class SurfaceEffects(unittest.TestCase):
    def setUp(self):
        self.stops,self.effects = [],[]
        wire = ArenaCodec()
        encode = wire.method
        def record(entity,name,args):
            self.assertEqual((entity,name),('Avatar','receiveShotPack'))
            self.stops.extend(args[2])
            self.effects.extend(args[3])
            return encode(entity,name,args)
        wire.method = record
        self.events = Effects(wire)
        self.events.terrain = for_map('spaces/34_OC_islands')

    def test_airborne_ground_drops_consume_ids_but_never_publish_dry_trails(self):
        import copy
        class Coast(object):
            def contact(self,start,end):
                return start if start[0]==1. else None
        self.events.terrain = copy.copy(self.events.terrain)
        self.events.terrain.air_coast = Coast()
        points = [(float(i),-.14,0.) for i in range(3)]
        messages = self.events.trails(0.,PLAYER,points[0],0.,1,4.,1.,3,50,0.,'air',80.,points)
        self.assertEqual(self.events.shots['airTorpedo'],3)
        self.assertEqual([e['shot'] for e in self.events.pending],[1,3])
        self.assertEqual([e['point'] for e in self.events.pending],points[::2])
        self.assertEqual(len(messages),1)
        self.assertEqual(ord(messages[0]['data'].decode('hex')[1]),2)
        self.assertEqual(self.events.trails(0.,PLAYER,points[1],0.,1,4.,1.,1,50,0.,'air',80.,points[1:2]),[])
        self.assertEqual(self.events.serial,4)
        self.assertEqual(len(self.events.pending),2)
        self.events.resolve_many(30.,[])
        self.assertEqual([s['shotID'] for s in self.stops],[1,3])

    def test_airborne_coast_notification_does_not_extend_travel(self):
        import copy
        class Coast(object):
            def contact(self,start,end):
                return (start[0],start[1],4.2)
        self.events.terrain = copy.copy(self.events.terrain)
        self.events.terrain.air_coast = Coast()
        self.events.trails(2.,PLAYER,(0.,0.,0.),0.,1,4.,.5,1,50,0.,'air',80.,[(0.,-.14,0.)])
        event = self.events.pending[0]
        self.assertAlmostEqual(event['travel_until'],3.05)
        self.assertAlmostEqual(event['at'],2.+9./7.)
        self.assertEqual(self.events.resolve_many(3.12,[]),([],{}))
        self.assertAlmostEqual(event['checked'],3.05)
        self.assertFalse(self.events.resolve_many(3.30,[])[1])
        self.assertEqual([(s['pos'],s['hitType']) for s in self.stops],[((0.,-.14,4.2),8)])
        self.assertFalse(self.events.pending)

    def test_airborne_expiry_wins_a_tie_without_sweeping_through_land(self):
        import copy
        class Coast(object):
            def contact(self,start,end):
                return (start[0],start[1],float(start[0]))
        self.events.terrain = copy.copy(self.events.terrain)
        self.events.terrain.air_coast = Coast()
        # A range of 21.5 gives 21 reporting steps and 20 units of travel.
        points = [(x,-.14,0.) for x in (18.9,19.,19.1,19.9)]
        self.events.trails(2.,PLAYER,points[0],0.,1,7.,0.,4,50,0.,'air',21.5,points)
        for event,point in zip(self.events.pending,points):
            self.assertAlmostEqual(event['travel_until'],2.+point[0]/7.)
        self.assertFalse(self.events.resolve_many(5.,[])[1])
        stops = sorted(self.stops,key=lambda s:s['shotID'])
        self.assertEqual([s['hitType'] for s in stops],[8,8,0,0])
        self.assertEqual([s['pos'][2] for s in stops],[18.9,19.,20.,20.])

    def test_airborne_expiry_never_hits_an_actor_behind_the_rock(self):
        import copy
        class Coast(object):
            def contact(self,start,end):
                return (start[0],start[1],19.25)
        class Actor(object):
            def __init__(self,key,team,z):
                self.identity,self.team,self.hp = key,team,100
                self.position,self.yaw = (0.,0.,z),0.
        self.events.terrain = copy.copy(self.events.terrain)
        self.events.terrain.air_coast = Coast()
        start = (0.,-.14,0.)
        owner = Actor(PLAYER,0,-20.)
        for i,z in enumerate((19.5,19.)):
            self.events.trails(0.,PLAYER,start,0.,1,7.,0.,1,50,0.,'air',21.5,[start])
            hits = self.events.resolve_many(4.,[owner,Actor(2001+i,1,z)])[1]
            self.assertEqual(bool(hits),z<19.25)
        self.assertEqual([s['hitType'] for s in self.stops],[0,12])

    def test_airborne_quiet_shore_stop_uses_the_reported_step(self):
        import copy
        class Coast(object):
            def contact(self,start,end):
                return (start[0],start[1],float(start[0]))
        self.events.terrain = copy.copy(self.events.terrain)
        self.events.terrain.air_coast = Coast()
        points = [(x,-.14,0.) for x in (1.,6.8,9.)]
        self.events.trails(0.,PLAYER,points[0],0.,1,7.,1.,3,50,0.,'air',35.,points)
        self.assertFalse(self.events.resolve_many(6.,[])[1])
        self.assertEqual([s['hitType'] for s in self.stops],[9,8,8])
        self.assertFalse(self.events.impacts)

    def test_airborne_coast_does_not_change_surface_torpedoes_or_reveal_stopped_tracks(self):
        import copy
        class Coast(object):
            def contact(self,start,end):
                return (start[0],start[1],4.2)
        self.events.terrain = copy.copy(self.events.terrain)
        self.events.terrain.air_coast = Coast()
        self.events.torpedo_visible = lambda *args: False
        self.events.trails(2.,PLAYER,(0.,0.,0.),0.,1,4.,.5,1,50,0.,'air',80.,[(0.,-.14,0.)])
        self.events.torpedo_visible = lambda *args: True
        self.assertEqual(self.events.resolve_many(3.12,[]),([],{}))
        self.assertEqual(self.events.resolve_many(4.,[]),([],{}))
        self.events.trails(4.,PLAYER,(0.,0.,0.),0.,1,4.,.5,1,50,0.,'ship',6.,[(0.,-.14,0.)])
        self.assertAlmostEqual(self.events.pending[0]['travel_until'],5.5)
        self.events.resolve_many(6.,[])
        self.assertEqual([s['hitType'] for s in self.stops],[4])

    def test_open_water_shortcuts_match_original_samples_and_clipping(self):
        import random
        import copy
        rng = random.Random(712)
        terrain = self.events.terrain
        reference = copy.copy(terrain)
        reference._open_box = lambda *a: False
        x0,z0,x1,z1 = terrain.bounds
        def random_point():
            return rng.uniform(x0-10.,x1+10.),0.,rng.uniform(z0-10.,z1+10.)
        for i in xrange(120):
            a,b = random_point(),random_point()
            if i%10==0:
                a = (x0+terrain.step*(i+5),0.,z0+terrain.step*i)
            if i%13==0:
                b = a
            margin = (0.,1.,4.5)[i%3]
            clipped = reference.clip_water(a,b,margin)
            self.assertEqual(terrain.clear_water(a,b,margin),clipped==b)
            self.assertEqual(terrain.clip_water(a,b,margin),clipped)

    def test_both_trail_types_emit_one_ground_stop_or_one_splash(self):
        start = (-345.,1.,150.)
        beyond = (325.,0.,150.)
        at,land = self.events._shell_landfall(start,beyond,670.,0.,None)
        self.assertTrue(0.<at<1.)
        self.assertFalse(self.events._shell_landfall(start,(-280.,0.,150.),65.,0.,None))
        for kind in (MAIN,SECONDARY):
            self.events._add(PLAYER,kind,1,1.,beyond,2.,'test',True,land=land,land_at=1.)
            self.events._add(PLAYER,kind,1,1.,(-280.,0.,150.),2.,'test',True)
        self.assertEqual(self.events.resolve_many(.9,[]),([],{}))
        self.assertFalse(self.events.resolve_many(1.,[])[1])
        self.assertEqual([(s['pos'],s['hitType']) for s in self.stops],[(land,8)]*2)
        self.assertFalse(self.events.resolve_many(2.,[])[1])
        self.assertEqual([s['hitType'] for s in self.stops],[8,8,4,4])
        self.assertEqual(len(set(s['shotID'] for s in self.stops)),4)
        self.assertEqual(self.events.resolve_many(3.,[]),([],{}))

    def test_sloped_landfalls_are_at_the_first_surface_not_inside_the_island(self):
        terrain = self.events.terrain
        for y in (1.,3.,7.,12.,20.,24.,32.):
            t, pos = self.events._shell_landfall((-345.,y,150.),(325.,0.,150.),670.,0.,None)
            self.assertAlmostEqual(pos[0], -345.+670.*t)
            self.assertAlmostEqual(pos[1],terrain.height(pos[0],pos[2]),places=6)
            self.assertAlmostEqual(pos[1],y*(1.-t),places=2)
            self.assertLess(terrain.height(pos[0]-.01,pos[2]),y*(1.-t+.01/670.))

    def test_contact_before_coast_uses_entity_or_quiet_stop_only(self):
        import math
        class Actor(object):
            def __init__(self, key, team, x):
                self.identity,self.team,self.hp = key,team,1
                self.position,self.yaw = (x,0.,150.),0.
        actors = [Actor(PLAYER,0,-345.),Actor(2001,1,-300.)]
        for arming in (0.,10.):
            self.events.trails(0.,PLAYER,actors[0].position,math.pi/2,1,100.,arming,1,1,0.,'ship',670.)
        self.assertEqual(len(self.events.resolve_many(8.,actors)[1]),1)
        self.assertEqual([s['hitType'] for s in self.stops],[12,0])
        self.assertEqual(self.events.resolve_many(9.,actors),([],{}))

    def test_drop_effects_use_plain_material_ids_at_surface_height(self):
        points = [(0.,0.,0.),(82.,0.,150.)]
        self.events.drops(0.,PLAYER,points,.2,1,12)
        self.assertFalse(self.events.resolve_many(1.,[])[1])
        self.assertEqual([e['hitType'] for e in self.effects],[2,1])
        self.assertEqual(self.effects[0]['pos'],(82.,self.events.terrain.height(82.,150.),150.))
        self.assertEqual(self.effects[1]['pos'],points[0])
        self.assertFalse(self.stops)

    def test_shore_stop_at_waterline_is_not_an_open_sea_expiry(self):
        import math
        for length in (670.,40.):
            self.events.trails(0.,PLAYER,(-345.,0.,150.),math.pi/2,1,100.,0.,1,1,0.,'ship',length)
        self.assertFalse(self.events.resolve_many(8.,[])[1])
        self.assertEqual([s['hitType'] for s in self.stops],[8,4])
        self.assertEqual(self.stops[0]['pos'][1],0.)
        self.assertEqual(self.events.resolve_many(9.,[]),([],{}))


class ArenaTerrainTests(unittest.TestCase):
    def setUp(self):
        self.islands = for_map('spaces/34_OC_islands')
        self.start = (-345.,0.,150.)
        self.goal = (325.,0.,150.)

    def test_named_maps_provide_real_heights_and_bounds(self):
        self.assertIsNone(for_map('spaces/00_CO_ocean'))
        self.assertEqual(self.islands.bounds,(-600,-600,600,600))
        self.assertLess(self.islands.height(0.,0.),0.)
        self.assertGreater(max(self.islands.grid),200)
        for path in ('05_Ring','42_Neighbors','18_NE_ice_islands','44_Path_warrior','47_Sleeping_Giant'):
            terrain = for_map('spaces/'+path)
            self.assertGreater(max(terrain.grid),200,path)
            self.assertLess(min(terrain.grid),0,path)

    def test_additional_battle_maps_have_islands_in_the_play_area(self):
        for name,extent,peak in (('37_Ridge',1000,(-25.,75.)),
                                 ('33_new_tierra',600,(-275.,-50.)),
                                 ('04_Archipelago',700,(75.,-75.))):
            t = for_map('spaces/'+name)
            self.assertEqual(t.bounds,(-extent,-extent,extent,extent),name)
            self.assertTrue(t.water((0.,0.,0.)),name)
            self.assertGreater(t.height(*peak),10.,name)
            self.assertTrue(t.blocks((0.,0.,0.),(peak[0],0.,peak[1])),name)

    def test_all_numbered_battle_maps_have_terrain_and_enough_water_spawns(self):
        with open(os.path.join(SERVER,'data','arena_maps.json'),'rb') as catalog:
            maps = json.load(catalog)['maps']
        battle_maps = [row for key,row in maps.items() if key[:2].isdigit() and not key.startswith('00_')]
        self.assertEqual(len(battle_maps),30)
        for row in battle_maps:
            resource = row['resource']
            terrain = for_map(resource)
            self.assertIsNotNone(terrain,resource)
            self.assertEqual(terrain.bounds,tuple(row['terrainBounds']),resource)
            self.assertEqual(terrain.step,3.125,resource)
            x0,z0,x1,z1 = row['playBounds']
            for side in (0,1):
                water = set()
                for spawn in row['spawns']:
                    point = tuple(spawn['position'])
                    x,_,z = point
                    if (spawn['team']==side and spawn['tag'].lower() in ('','random','battle_random') and
                            x0<x<x1 and z0<z<z1 and terrain.water(point,10.)):
                        water.add(point)
                self.assertGreaterEqual(len(water),12,resource)
            for mode in ('standard','domination'):
                for point in row['layouts'].get(mode,[]):
                    x,y,z = point['position']
                    radius = point['radius']
                    station = terrain.nearest_water((x,y,z),clearance=11.,bounds=row['playBounds'],
                                                    max_distance=radius,within=(x,z,radius-12.))
                    self.assertIsNotNone(station,(resource,mode,(x,z)))

    def test_island_blocks_waterline_but_not_clear_air(self):
        self.assertTrue(self.islands.water(self.start,12.))
        self.assertTrue(self.islands.water(self.goal,12.))
        self.assertTrue(self.islands.blocks(self.start,self.goal))
        self.assertTrue(self.islands.blocks(self.goal,self.start))
        self.assertFalse(self.islands.blocks((-345.,30.,150.),(325.,30.,150.)))
        stop = self.islands.clip_water(self.start,self.goal)
        safe = self.islands.clip_water(self.start,self.goal,8.)
        self.assertTrue(self.islands.water(stop))
        self.assertTrue(self.islands.water(safe,8.))
        self.assertLess(safe[0],stop[0])
        self.assertFalse(self.islands.water((stop[0]+1.,0.,stop[2])))

    def test_local_water_route_advances_from_each_cached_waypoint(self):
        pos = self.start
        self.assertEqual(self.islands.waypoint(pos,(-280.,0.,150.),12.),(-280.,0.,150.))
        for _ in xrange(5):
            waypoint = self.islands.waypoint(pos,self.goal,12.)
            self.assertNotEqual(pos,waypoint)
            self.assertEqual(self.islands.clip_water(pos,waypoint,12.),waypoint)
            if waypoint==self.goal:
                break
            pos = waypoint
        self.assertEqual(waypoint,self.goal)

    def test_navigation_restricts_waypoints_to_play_area(self):
        clipped = self.islands.waypoint(self.start,(-535.,0.,150.),12.,bounds=(-400,-400,400,400))
        self.assertEqual(clipped,(-400.,0.,150.))
        restriction = (-350,140,350,155)
        # The island spans this narrow strip. A route via z=175 would leave it.
        leg = self.islands.waypoint(self.start,self.goal,12.,bounds=restriction)
        self.assertEqual(leg,self.start)

    def test_find_water_near_a_land_station_inside_the_objective(self):
        on_island = (82.,0.,150.)
        self.assertFalse(self.islands.water(on_island))
        zone = (78.,128.,28.)
        goal = self.islands.nearest_water(on_island,clearance=8.,max_distance=60.,within=zone)
        self.assertIsNotNone(goal)
        self.assertTrue(self.islands.water(goal,8.))
        self.assertLessEqual((goal[0]-zone[0])**2+(goal[2]-zone[1])**2,zone[2]**2)
        self.assertIsNone(self.islands.nearest_water(on_island,clearance=8.,max_distance=1.))

    def test_bot_backs_off_the_islands_shore_and_resumes_its_route(self):
        class Bot(object):
            def __getattr__(self,name):
                return getattr(self.driver,name)

        class Fleet(object):
            _plan_route = FleetDuel._plan_route.__func__

        sid = 4288559088  # PASD006 Mahan
        ship = native_ship(dict(ships=[(sid,_unfitted(True))],crews=(0,[],({},))),sid)
        start,goal = (155.4,0.,152.5),(102.4,0.,119.)
        bounds = (-400,-400,400,400)
        self.assertEqual(self.islands.waypoint(start,goal,11.,bounds),start)
        bot = Bot()
        bot.driver = Driver(ship['motion'],start,-1.720726,1002)
        bot.driver.terrain,bot.driver.bounds,bot.driver.shore_clearance = self.islands,bounds,2.
        bot.route_goal,bot.route_waypoint,bot.route_retry,bot.shore_reverse = None,None,0.,None
        fleet = Fleet()
        reversed_away = False
        for step in xrange(1,401):
            fleet.clock = step*.5
            FleetDuel._npc_steer.__func__(fleet,bot,goal,.8)
            bot.driver.advance(.5)
            reversed_away |= bot.speed<0.
            self.assertTrue(self.islands.water(bot.position,bot.shore_clearance))
            if distance(bot.position,goal)<16.:
                break
        self.assertTrue(reversed_away)
        self.assertLess(distance(bot.position,goal),16.)
