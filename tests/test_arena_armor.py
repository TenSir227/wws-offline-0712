"""Geometry checks for native armor sections; no client or installed meshes."""
import os
import struct
import sys
import unittest
sys.path.insert(0,os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),'server'))
from arena_armor import ArmorMesh,shell_result


def mesh_bytes():
    bounds = (-1.,-1.,-1.,1.,1.,1.)
    data = struct.pack('<I6fI',0x80000001,* (bounds+(2,)))
    # A square on each side of a hollow hull. Each square has a shared edge.
    for x,material in ((-1.,65597),(1.,65598)):
        vertices = [(x,-1.,-1.),(x,1.,-1.),(x,1.,1.),
                    (x,-1.,-1.),(x,1.,1.),(x,-1.,1.)]
        data += struct.pack('<I6fI',material,* ((x,-1.,-1.,x,1.,1.)+(6,)))
        data += ''.join(struct.pack('<3fI',*(vertex+(0,))) for vertex in vertices)
    return data


class ArmorGeometry(unittest.TestCase):
    def test_ordered_crossings_and_shared_triangle_edges(self):
        mesh = ArmorMesh(mesh_bytes())
        hits = mesh.trace((3.,0.,0.),(-1.,0.,0.))
        self.assertEqual([(at,material) for at,material,normal in hits],[(2.,65598),(4.,65597)])
        self.assertEqual(mesh.triangles,4)
        self.assertEqual(len(mesh.trace((-3.,0.,0.),(1.,0.,0.))),2)

    def test_segment_range_and_geometry_miss(self):
        mesh = ArmorMesh(mesh_bytes())
        self.assertFalse(mesh.trace((3.,0.,0.),(-1.,0.,0.),1.9))
        self.assertEqual(len(mesh.trace((3.,0.,0.),(-1.,0.,0.),3.)),1)
        self.assertFalse(mesh.trace((3.,2.,0.),(-1.,0.,0.)))

    def test_subdivided_mesh_keeps_original_edge_ties_and_hit_normals(self):
        base = mesh_bytes()
        section = base[32:32+32+96]
        _,x0,y0,z0,x1,y1,z1,count = struct.unpack('<I6fI',section[:32])
        material = 65597
        source = section[32:]
        # Repeat one square and add a second, differently sloped square that
        # meets the ray at exactly the same point and shares the material ID.
        sloped = [(-2.,-1.,-1.),(0.,1.,-1.),(0.,1.,1.),
                  (-2.,-1.,-1.),(0.,1.,1.),(-2.,-1.,1.)]
        data = struct.pack('<I6fI',0x80000001,-2.,-1.,-1.,0.,1.,1.,1)
        data += struct.pack('<I6fI',material,-2.,y0,z0,0.,y1,z1,count*9)
        data += source
        data += ''.join(struct.pack('<3fI',*(vertex+(0,))) for vertex in sloped)*8
        mesh = ArmorMesh(data)
        self.assertEqual(mesh.trace((0.,0.,0.),(-1.,0.,0.)),[(1.,material,(1.,0.,0.))])
        self.assertEqual(mesh.trace((0.,.5,0.),(-1.,0.,0.))[0][0],.5)
        self.assertFalse(mesh.trace((0.,0.,0.),(-1.,0.,0.),.5))

    def test_incomplete_or_unrecognized_resource_cannot_load(self):
        original = mesh_bytes()
        for bad in (original[:-1],original+'\0',struct.pack('<I',2)+original[4:]):
            with self.assertRaises(ValueError):
                ArmorMesh(bad)


class TerminalArmor(unittest.TestCase):
    def setUp(self):
        self.ap = dict(ammoType='AP',alphaDamage=14800.,bulletDiametr=.46,bulletMass=1460.,
                       bulletKrupp=2574.,bulletRicochetAt=45.,bulletAlwaysRicochetAt=60.,
                       bulletCapNormalizeMaxAngle=6.,bulletDetonator=.033,bulletDetonatorThreshold=77.)

    def hit(self,plate=100.,angle=0.,at=0.,name='Cit_Belt'):
        return dict(plate=plate,angle=angle,at=at,name=name,material=65597)

    def test_he_requires_penetration_above_plate_and_cannot_overmatch(self):
        he = dict(ammoType='HE',alphaDamage=7300.,alphaPiercingHE=77.)
        self.assertEqual(shell_result(he,[self.hit(77.)],800.)['kind'],'shatter')
        self.assertEqual(shell_result(he,[self.hit(76.,85.)],800.)['damage'],2409)

    def test_ap_ricochet_overmatch_and_low_energy_shatter(self):
        self.assertEqual(shell_result(self.ap,[self.hit(100.,75.)],780.)['kind'],'ricochet')
        self.assertEqual(shell_result(self.ap,[self.hit(32.,75.)],780.)['kind'],'overpenetration')
        self.assertEqual(shell_result(self.ap,[self.hit(100.)],100.)['kind'],'shatter')

    def test_ap_bomb_requires_actual_deck_entry_for_internal_stop(self):
        from arena_effects import CATALOG
        bomb = CATALOG['bombs']['4292822000']
        stop = self.hit(200.,at=1.,name='Cit_Deck')
        for prefix,kind in (([],'shatter'),([self.hit(19.,name='SS_Top')],'shatter'),
                            ([self.hit(57.,name='Cas_Deck')],'penetration')):
            result = shell_result(bomb,prefix+[stop],bomb['bulletSpeed'],bomb=True)
            self.assertEqual(result['kind'],kind)
        self.assertEqual(shell_result(bomb,[self.hit(57.,name='Cas_Deck'),stop],bomb['bulletSpeed'])['kind'],'shatter')

    def test_fuse_inside_citadel_and_short_fuse_casemate(self):
        hits = [self.hit(410.,at=0.),self.hit(410.,at=2.)]
        self.assertEqual(shell_result(self.ap,hits,780.)['kind'],'citadel')
        self.assertEqual(shell_result(self.ap,hits,780.)['damage'],14800)
        self.ap['bulletDetonator'] = .001
        hits[0]['name'] = 'Cas_Belt'
        self.assertEqual(shell_result(self.ap,hits,780.)['kind'],'penetration')

    def test_no_armed_fuse_is_overpenetration_and_zero_plate_is_not_armor(self):
        self.assertEqual(shell_result(self.ap,[self.hit(20.)],780.)['damage'],1480)
        self.assertEqual(shell_result(self.ap,[self.hit(0.)],780.)['kind'],'miss')


class ArmorStrategies(unittest.TestCase):
    def setUp(self):
        self.ap = dict(ammoType='AP',alphaDamage=14800.,bulletDiametr=.46,bulletMass=1460.,
                       bulletKrupp=2574.,bulletRicochetAt=45.,bulletAlwaysRicochetAt=60.,
                       bulletCapNormalizeMaxAngle=6.,bulletDetonator=.033,bulletDetonatorThreshold=77.)

    def hit(self,plate=100.,angle=0.,at=0.,name='Cit_Belt',**extra):
        row = dict(plate=plate,angle=angle,at=at,name=name,material=65597)
        row.update(extra)
        return row

    def resolve(self,hits,strategy='wiki',speed=780.,**options):
        from arena_armor_style import style
        return style(strategy).shell_result(self.ap,hits,speed,**options)

    def test_stock_style_keeps_the_original_shell_result(self):
        hits = [self.hit(25.,0.,0.,'Cas_Belt'),self.hit(100.,75.,2.,'Cit_Belt')]
        self.assertEqual(self.resolve(hits,'stock'),shell_result(self.ap,hits,780.))
        self.assertEqual((self.resolve(hits,'stock')['kind'],self.resolve(hits,'stock')['damage']),
                         ('ricochet',0))

    def test_first_contact_ricochet_deals_no_damage(self):
        result = self.resolve([self.hit(100.,75.)])
        self.assertEqual((result['kind'],result['damage']),('ricochet',0))

    def test_ricochet_after_penetration_settles_penetration_and_overpenetration(self):
        hits = [self.hit(25.,0.,0.,'Cas_Belt'),self.hit(40.,60.,2.,'Cit_Belt')]
        result = self.resolve(hits)
        self.assertEqual(result['kind'],'penetration')
        self.assertEqual(result['damage'],4884+1480)
        self.assertEqual(sorted(i['kind'] for i in result['instances']),
                         ['overpenetration','penetration'])

    def test_armed_fuse_stays_lit_through_a_ricochet(self):
        hits = [self.hit(25.,0.,0.,'Cas_Belt'),self.hit(100.,75.,2.,'Cit_Belt')]
        result = self.resolve(hits)
        self.assertEqual(result['kind'],'penetration')
        self.assertEqual(result['damage'],4884+4884)
        self.assertEqual(len(result['instances']),2)

    def test_fuse_is_not_lost_when_the_spent_shell_has_no_entered_space(self):
        hits = [self.hit(100.,0.,0.,'Cas_Belt'),
                self.hit(100.,0.,.2,'Cas_Belt',entering=False),
                self.hit(40.,60.,.5,'Cit_Belt')]
        stock = self.resolve(hits,'stock')
        wiki = self.resolve(hits)
        self.assertEqual((stock['kind'],stock['damage']),('ricochet',0))
        self.assertNotEqual((wiki['kind'],wiki['damage']),('ricochet',0))
        self.assertEqual(wiki['damage'],1480)

    def test_exit_faces_do_not_ricochet_or_spend_penetration(self):
        hits = [self.hit(25.,0.,0.,'Cas_Belt'),
                self.hit(40.,75.,.2,'Cas_Belt',entering=False),
                self.hit(40.,0.,.4,'Cas_Belt')]
        stock = self.resolve(hits,'stock')
        wiki = self.resolve(hits)
        self.assertEqual((stock['kind'],stock['damage']),('ricochet',0))
        self.assertEqual((wiki['kind'],wiki['damage']),('overpenetration',1480))
        # 460 mm AP at 300 m/s penetrates about 236 mm: three 70 mm entry
        # faces fit, four do not. The back face must not spend thickness.
        hits = [self.hit(70.,0.,0.,'Cas_Belt',entering=True),
                self.hit(70.,0.,.2,'Cas_Belt',entering=False),
                self.hit(70.,0.,.4,'Cas_Belt',entering=True),
                self.hit(70.,0.,.6,'Cas_Belt',entering=True)]
        self.assertEqual(self.resolve(hits,'stock',300.)['kind'],'shatter')
        self.assertEqual(self.resolve(hits,'wiki',300.)['kind'],'overpenetration')

    def test_burst_inside_the_hull_uses_the_last_crossed_compartment(self):
        from arena_armor_style import style
        sections = dict(apLimit=0., parts=dict(
            Cas=dict(boxes=[[9., 9., 9., 10., 10., 10.]], coeff=.33, parent=None,
                     transmit=0., heal=.33, hp=10000.),
            Cit=dict(boxes=[[9., 9., 9., 10., 10., 10.]], coeff=1., parent=None,
                     transmit=0., heal=.1, hp=10000.),
            St=dict(boxes=[[-1., -1., -1., 1., 1., 1.]], coeff=.33, parent=None,
                    transmit=0., heal=.33, hp=10000.)))
        hits = [self.hit(100., 0., 0., 'Cas_Belt'),
                self.hit(100., 0., .2, 'Cas_Belt', entering=False),
                self.hit(40., 0., 2., 'Cit_Belt')]
        stock = style('stock').shell_result(self.ap, hits, 780., sections=sections)
        wiki = style('wiki').shell_result(self.ap, hits, 780., sections=sections)
        self.assertEqual((stock['kind'], stock['damage']), ('overpenetration', 1480))
        self.assertEqual((wiki['kind'], wiki['damage'], wiki['section']),
                         ('penetration', 4884, 'Cas'))

    def test_burst_inside_a_compartment_box_wins_when_the_stack_is_empty(self):
        from arena_armor_style import style
        sections = dict(apLimit=0., parts=dict(
            Cas=dict(boxes=[[9., 9., 9., 10., 10., 10.]], coeff=.33, parent=None,
                     transmit=0., heal=.33, hp=10000.),
            St=dict(boxes=[[-1., -1., -1., 1., 1., 1.]], coeff=.33, parent=None,
                    transmit=0., heal=.33, hp=10000.)))
        hits = [self.hit(100., 0., 0., 'Cas_Belt', local=(-.75, .05, 0.), axis=(1., 0., 0.)),
                self.hit(100., 0., .2, 'Cas_Belt', entering=False, local=(-.75, .05, 0.),
                         axis=(1., 0., 0.)),
                self.hit(40., 0., 2., 'Cit_Belt', local=(-.75, .05, 0.), axis=(1., 0., 0.))]
        wiki = style('wiki').shell_result(self.ap, hits, 780., sections=sections)
        self.assertEqual((wiki['kind'], wiki['damage'], wiki['section']),
                         ('penetration', 4884, 'St'))

    def test_normalization_turns_the_flight_path_toward_the_plate_normal(self):
        import math
        from arena_armor_style import style
        n1 = (math.cos(math.radians(40.)), math.sin(math.radians(40.)), 0.)
        n2 = (math.cos(math.radians(47.)), math.sin(math.radians(47.)), 0.)
        hits = [self.hit(25., 40., 0., 'Cas_Belt', normal=n1, axis=(1., 0., 0.)),
                self.hit(100., 47., 2., 'Cit_Belt', normal=n2, axis=(1., 0., 0.))]
        stock = style('stock').shell_result(self.ap, hits, 780., roll=.02)
        wiki = style('wiki').shell_result(self.ap, hits, 780., roll=.02)
        self.assertEqual((stock['kind'], stock['damage']), ('ricochet', 0))
        self.assertEqual((wiki['kind'], wiki['damage']), ('overpenetration', 1480))

    def test_ricochets_after_penetration_continue_until_the_shell_exits(self):
        from arena_armor_style import style

        class Hull(object):
            diameter = 10.
            plates = {65597: 40.}

            def __init__(self, rows):
                self.rows = list(rows)
                self.starts = []

            def trace(self, start, end, position, yaw):
                self.starts.append(start)
                return [dict(row) for row in self.rows.pop(0)] if self.rows else []

        def row(at, local):
            return dict(at=at, material=65597, plate=40., name='Cit_Belt', local=local,
                        axis=(.5, -.866, 0.), entering=True, normal=(1., 0., 0.), angle=60.)

        hits = [self.hit(25., 0., 0., 'Cas_Belt', local=(0., 0., 0.), axis=(1., 0., 0.)),
                self.hit(40., 60., 2., 'Cit_Belt', local=(2., 0., 0.), axis=(1., 0., 0.),
                         normal=(.5, .866, 0.))]
        armor = Hull([[row(1., (2.5, -.866, 0.))]])
        result = style('wiki').shell_result(self.ap, hits, 780., armor=armor)
        self.assertEqual(len(armor.starts), 2)
        self.assertEqual(result['damage'], 4884 + 4884 + 1480)
        self.assertEqual([i['kind'] for i in result['instances']],
                         ['penetration', 'penetration', 'overpenetration'])

    def test_unknown_armor_style_is_rejected(self):
        from arena_armor_style import style
        self.assertRaises(ValueError,style,'unknown')


class OriginalHullIntegration(unittest.TestCase):
    def setUp(self):
        from arena_effects import CATALOG,Effects
        from arena_codec import ArenaCodec
        from arena_duel import Driver
        from arena_armor import HullArmor
        self.catalog = CATALOG
        spec = CATALOG['armor']['3761190608'].values()[0]
        self.owner = Driver((20.,500.,10.),(10.,0.,0.),0.,1001)
        self.target = Driver((20.,500.,10.),(0.,0.,0.),0.,2001)
        self.target.armor = HullArmor(spec)
        self.effects = Effects(ArenaCodec())
        self.effects.armored = True

    def resolve(self,item,point):
        from arena_ballistics import ShellPath
        from arena_effects import shell_air_resistance
        drag = shell_air_resistance(self.catalog['shells'][str(item)])
        start = (10.,point[1],point[2])
        flight = ShellPath(start,point,10.,0.,None,1.,drag)
        self.effects._add(1001,0,1,0.,point,1.,'main',True,item=item,origin=start,
                          flight=flight,born=0.,limit=10.)
        return self.effects.resolve(1.,self.owner,self.target)[1]

    def test_original_410mm_belt_shatters_77mm_he_without_hp_damage(self):
        hits = self.resolve(4276077264,(0.,0.,0.))
        self.assertFalse(hits)
        self.assertEqual(self.effects.armor_contacts[0]['kind'],'shatter')
        self.assertEqual(self.effects.armor_contacts[0]['plate'],410.)
        self.assertEqual(self.effects.impacts,[(1001,4276077264)])

    def test_original_citadel_geometry_arms_460mm_ap_fuse(self):
        hits = self.resolve(4277125840,(0.,0.,0.))
        self.assertEqual(hits[(1001,0,'main')],(14800,1))
        self.assertEqual(self.effects.armor_contacts[0]['kind'],'citadel')

    def test_original_mesh_miss_inside_old_generous_footprint(self):
        # A horizontal path five units above the hull is inside the old
        # 2-D radius check but must miss the actual model entirely.
        self.assertFalse(self.resolve(4277125840,(0.,5.,0.)))
        self.assertFalse(self.effects.armor_contacts)
        self.assertFalse(self.effects.impacts)

    def test_he_bomb_distinguishes_superstructure_deck_and_water(self):
        from arena_effects import BOMB
        item = 4293870288  # Type 99 No. 6 Mod. 1, 53 mm HE penetration.
        points = [(0.,0.,0.),(0.,0.,2.),(2.,0.,0.)]
        self.effects.drops(0.,1001,points,.2,9999,item)
        _,hits = self.effects.resolve(1.,self.owner,self.target)
        self.assertEqual(hits,{(1001,BOMB,'air'):(858,1)})
        self.assertEqual([(hit['kind'],hit['plate']) for hit in self.effects.armor_contacts],
                         [('shatter',57.),('penetration',19.)])

    def test_torpedo_belt_reduces_damage_and_leaves_bow_stern_unchanged(self):
        import math
        from arena_effects import TORPEDO
        self.target.flood_chance = .15
        for z,expected in ((0.,4505),(7.,10000),(-6.,10000)):
            self.effects.trails(0.,1001,(-10.,0.,z),math.pi/2,1,10.,0.,1,10000,0.,'ship',30.)
            _,hits = self.effects.resolve(3.,self.owner,self.target)
            self.assertEqual(hits,{(1001,TORPEDO,'ship'):(expected,1)})

    def test_ap_bombs_on_musashi_use_the_fitted_item_and_actual_decks(self):
        from arena_effects import BOMB
        for item,z,kind,damage in ((4292822000,2.,'penetration',2640),
                                   (4267655984,2.,'citadel',8400),
                                   (4292822000,7.,'overpenetration',800)):
            self.effects.drops(0.,1001,[(0.,0.,z)],.3,1,item)
            self.assertFalse(self.effects.resolve(.29,self.owner,self.target)[1])
            _,hits = self.effects.resolve(.32,self.owner,self.target)
            self.assertEqual(hits,{(1001,BOMB,'air'):(damage,1)})
            self.assertEqual([h['kind'] for h in self.effects.armor_contacts],[kind])

    def test_water_gap_has_no_stop_or_damage_then_one_surface_contact(self):
        import math
        from arena_effects import TORPEDO
        for source in ('air','ship'):
            self.effects.trails(0.,1001,(-10.,0.,0.),math.pi/2,4271260368,10.,0.,1,100,0.,source,30.)
            self.assertEqual(self.effects.resolve(.86,self.owner,self.target),([],{}))
            self.assertFalse(self.effects.impacts)
            packets,hits = self.effects.resolve(.88,self.owner,self.target)
            self.assertEqual(hits,{(1001,TORPEDO,source):(100,1)})
            self.assertEqual(len(packets),1)
            raw = packets[0]['data'].decode('hex')
            self.assertEqual(raw[:3],'\0\0\1')
            x,y,z = struct.unpack_from('<3f',raw,3)
            self.assertAlmostEqual(x,-1.273,delta=.001)
            self.assertAlmostEqual(y,-.14)
            self.assertEqual(self.effects.resolve(1.,self.owner,self.target),([],{}))

    def test_graze_range_cutoff_and_unarmed_contact_cannot_award_hits(self):
        import math
        for origin,yaw,arming,limit in (((2.,0.,-12.),0.,0.,30.),
                                        ((-10.,0.,0.),math.pi/2,0.,8.6),
                                        ((-10.,0.,0.),math.pi/2,.9,30.)):
            self.effects.trails(0.,1001,origin,yaw,4271260368,10.,arming,1,100,0.,'air',limit)
            stops,hits = self.effects.resolve(4.,self.owner,self.target)
            self.assertFalse(hits)
            self.assertFalse(self.effects.impacts)
            self.assertEqual(len(stops),1)
            self.assertFalse(self.effects.pending)

    def test_moving_hulls_use_individual_sweeps_and_first_contact(self):
        import math
        from arena_effects import TORPEDO
        from arena_duel import Driver
        far = Driver((20.,500.,10.),(6.,0.,0.),0.,2002)
        far.armor = self.target.armor
        actors = [self.owner,far,self.target]
        for ship in actors:
            ship.team,ship.hp = int(ship!=self.owner),1000
        self.target.position = (-1.,0.,0.)
        self.effects.trails(0.,1001,(-10.,0.,0.),math.pi/2,4271260368,10.,0.,1,100,0.,'air',30.)
        self.effects.resolve_many(0.,actors)
        self.target.position = (1.,0.,0.)
        stops,hits = self.effects.resolve_many(2.,actors)
        self.assertEqual(hits,{(1001,2001,TORPEDO,'air'):(100,1)})
        x = struct.unpack_from('<f',stops[0]['data'].decode('hex'),3)[0]
        self.assertAlmostEqual(x,-10.+10.*(9.-1.273)/9.,delta=.001)


class NativeArmorFeedback(unittest.TestCase):
    def test_bomb_shatter_and_penetration_use_bomb_feedback_once(self):
        from test_arena_duel import Duel,ArenaCodec,scene,MUSASHI
        from arena_effects import BOMB
        d = Duel(ArenaCodec(),*scene(MUSASHI))
        d.effects.armored = True
        d.effects.armor_contacts = [
            dict(owner=1001,kind='shatter',damage=0,source='air',weapon=BOMB),
            dict(owner=1001,kind='penetration',damage=866,source='air',weapon=BOMB)]
        self.assertEqual(d.armor_feedback(),[d.w.method('Avatar','onRibbon',[i]) for i in (22,21)])
        score = d.score(True,866,BOMB,source='air')
        self.assertNotIn(d.w.method('Avatar','onRibbon',[21]),score)
        self.assertEqual(d.stats['bombHits'],2)
        self.assertEqual(d.hit_counts['bomb'],2)
        self.assertEqual(d.breakdown['bomb'],866)

    def test_blocked_and_damaging_contacts_count_once_and_use_native_subribbons(self):
        from test_arena_duel import Duel,ArenaCodec,scene,MUSASHI
        d = Duel(ArenaCodec(),*scene(MUSASHI))
        d.effects.armored = True
        d.effects.armor_contacts = [
            dict(owner=1001,kind='shatter',damage=0,source='mainHE'),
            dict(owner=1001,kind='ricochet',damage=0,source='mainAP'),
            dict(owner=1001,kind='citadel',damage=14800,source='mainAP'),
            dict(owner=2001,kind='penetration',damage=1000,source='main')]
        feedback = d.armor_feedback()
        d.score(True,14800,source='mainAP')
        self.assertEqual(d.stats['mainHits'],3)
        self.assertEqual(d.damage,14800)
        self.assertEqual(d.hit_counts['mainAP'],2)
        self.assertEqual(feedback,[d.w.method('Avatar','onRibbon',[i]) for i in (16,17,8)])
