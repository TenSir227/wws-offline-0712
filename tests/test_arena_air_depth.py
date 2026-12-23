"""Installed aircraft payloads with independent hull, track and target-class rules."""
import os
import sys
import unittest

sys.path.insert(0,os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),'server'))
from arena_air import AirWing, FLIGHT_DATA, _torpedo_pattern
from arena_codec import ArenaCodec
from arena_effects import Effects, PLAYER
from arena_collision import HullCollider
from port_ships import _unfitted


class Vessel(object):
    def __init__(self,identity,side,z,species):
        self.identity,self.team,self.hp = identity,side,30000
        self.position,self.yaw = (0.,0.,z),0.
        self.collider = HullCollider(self,dict(species=species,hp=self.hp),side)


class AirTorpedoDepthTests(unittest.TestCase):
    def setUp(self):
        self.wire = ArenaCodec()
        self.wing = AirWing(4277122768,_unfitted(True))
        self.effects = self.wing.effects = Effects(self.wire)
        # Exercise the new optional fields even with a pre-upgrade catalog.
        self.deep = dict(FLIGHT_DATA['planes']['4292837168'],trailDepth=.14,ignoreClasses=['Destroyer'])
        self.ordinary = dict(self.deep,depth=.14,item=3557180208)
        del self.ordinary['trailDepth'],self.ordinary['ignoreClasses']
        self.actors = [Vessel(PLAYER,0,-20.,'AirCarrier'),Vessel(2001,1,16.,'Destroyer'),
                       Vessel(2002,1,32.,'Cruiser')]

    def launch(self,params):
        start,aim = (0.,-.14,0.),(0.,0.,80.)
        group = dict(kind='Bomber',plane_id=(3<<32)|PLAYER,index=2,params=params,count=1,
                     strike=dict(manual=True,points=[start],aims=[aim]),lock=(start,aim,0.,0.))
        self.wing._release(self.wire,[],group)
        self.assertEqual(self.effects.pending[0]['point'],start)
        self.assertFalse(group['loaded'])

    def test_trail_and_preparation_use_visible_depth_without_mutating_ammo(self):
        for manual in (True,False):
            points,aims = _torpedo_pattern((0.,0.,0.),0.,self.deep,manual,3)
            self.assertEqual([p[1] for p in points],[-.14]*3)
        self.assertEqual(self.deep['depth'],.39)
        self.assertEqual(self.deep['ignoreClasses'],['Destroyer'])

    def test_deep_air_torpedo_skips_destroyer_and_hits_cruiser(self):
        self.launch(self.deep)
        self.assertFalse(self.effects.resolve_many(6.,self.actors)[1])
        self.assertEqual(len(self.effects.pending),1)
        hits = self.effects.resolve_many(12.,self.actors)[1]
        self.assertEqual([key[1] for key in hits],[2002])
        self.assertEqual(self.effects.impacts,[(PLAYER,self.deep['item'],2002)])

    def test_deep_air_torpedo_ignores_destroyer_in_duel(self):
        self.launch(self.deep)
        actor,target = self.actors[:2]
        self.assertFalse(self.effects.resolve(12.,actor,target)[1])
        self.assertEqual(len(self.effects.pending),1)

    def test_ordinary_air_torpedo_stops_on_first_destroyer(self):
        self.launch(self.ordinary)
        hits = self.effects.resolve_many(12.,self.actors)[1]
        self.assertEqual([key[1] for key in hits],[2001])
        self.assertFalse(self.effects.pending)

    def test_deep_hull_contact_uses_ammunition_depth(self):
        class Mesh(object):
            bounds = (-4.,-2.,-4.,4.,2.,4.)
        class Probe(object):
            mesh,radius = Mesh(),6.
            def __init__(self):
                self.ys = []
            def submerged_contact(self,p,q):
                self.ys += [p[1],q[1]]
                return None
        self.launch(self.deep)
        probe = self.actors[2].armor = Probe()
        self.effects.resolve_many(12.,self.actors[::2])
        self.assertTrue(probe.ys)
        self.assertEqual(set(probe.ys),set([-.39]))
        self.assertEqual(self.effects.pending[0]['point'][1],-.14)


if __name__=='__main__':
    unittest.main()
