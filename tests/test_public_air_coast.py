"""Small synthetic waterlines. No client, catalog, or replay is required."""
import os
import struct
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT,'server'),os.path.join(ROOT,'tools')]
from arena_air_coast import AirCoast, _cuts, _cell_hit
from arena_terrain_export import air_waterline, decimetres


def plane(cells,columns):
    """One test tile, constant along z and piecewise linear along x."""
    row = [columns.get(x,-25000) for x in range(cells+1)]
    return [cells,air_waterline(row*(cells+1),cells)]


class SyntheticCoastTests(unittest.TestCase):
    def test_decimetres_keep_python2_rounding_and_old_clamp(self):
        for n,k in ((49,0),(50,1),(250,3),(1250,13),(-50,-1),(-250,-3),(-2190,-20)):
            self.assertEqual(decimetres(n),k)

    def test_integer_cuts_include_reverse_and_stationary_segments(self):
        self.assertEqual(_cuts(0.,-1.,0.,0.),[0.,1.])
        self.assertEqual(_cuts(.5,-1.,-2.,0.),[0.,.25,.75,1.])
        self.assertEqual(_cuts(-1.,.2,1.,.1),[0.,1.])

    def test_diagonal_ridge_is_detected_between_water_endpoints(self):
        args = (2.,-2.,-2.,2.,0.,1.,1.,-1.,0.)
        self.assertAlmostEqual(_cell_hit(*(args+(False,))),.25)
        self.assertIsNone(_cell_hit(*(args+(True,))))
        self.assertAlmostEqual(_cell_hit(-2.,2.,2.,-2.,0.,0.,1.,1.,0.,True),.25)
        self.assertIsNone(_cell_hit(1.,-3.,-3.,1.,0.,1.,.1,-.1,0.,False))
        self.assertEqual(_cell_hit(2.,-2.,-2.,2.,0.,0.,0.,0.,0.,False),0.)

    def test_shallow_tiles_preserve_aircraft_depth(self):
        coast = AirCoast({'0,0':plane(128,{32:-250,33:-250})})
        point = (25.,-.14,3.)
        deep = (25.,-.39,3.)
        self.assertIsNone(coast.contact(point,point))
        self.assertEqual(coast.contact(deep,deep),deep)
        self.assertIsNone(coast.contact((0.,-.14,0.),(80.,-.14,0.)))

    def test_signed_tiles_go_both_ways_and_never_skip_a_thin_island(self):
        coast = AirCoast({'-1,-1':plane(256,{128:4000})})
        lo,hi = (-201.,-.14,-20.),(15.,-.14,-20.)
        offset = 100./256.*(4.+.14)/(4.+20.)
        for sign,(a,b) in enumerate(((lo,hi),(hi,lo))):
            x,y,z = coast.contact(a,b)
            self.assertAlmostEqual(x,-50.+(-1 if not sign else 1)*offset)
            self.assertEqual((y,z),(-.14,-20.))
        self.assertIsNone(coast.contact((-10.,-.14,-20.),hi))
        self.assertEqual(coast.contact((-50.,-.14,-20.),lo),(-50.,-.14,-20.))

    def test_exact_chunk_edge_and_empty_ocean(self):
        tile = plane(128,{0:0,128:0})
        coast = AirCoast({'-1,0':tile,'0,0':tile})
        x,y,z = coast.contact((-10.,0.,8.),(10.,0.,8.))
        self.assertAlmostEqual(x,0.,places=12)
        self.assertEqual((y,z),(0.,8.))
        self.assertEqual(coast.contact((0.,0.,8.),(0.,0.,30.)),(0.,0.,8.))
        self.assertIsNone(AirCoast({}).contact((-200.,0.,0.),(300.,0.,0.)))

    def test_lru_is_bounded_and_reloaded_tiles_keep_their_values(self):
        tile = plane(128,{64:4000})
        coast = AirCoast(dict(('%d,0'%k,tile) for k in range(18)))
        for k in list(range(18))+[0]:
            p = (100.*k+50.,-.14,30.)
            self.assertEqual(coast.contact(p,p),p)
        self.assertLessEqual(len(coast.cache),12)
        self.assertIn((0,0),coast.cache)

    def test_wrong_dimensions_do_not_silently_open_the_shore(self):
        point = (0.,0.,0.)
        for tile in ([127,''],[128,air_waterline([1]*9,2)]):
            self.assertRaises(ValueError,AirCoast({'0,0':tile}).contact,point,point)


class AirRockTests(unittest.TestCase):
    rectangle = [(-2.,-1.),(3.,-1.),(3.,1.),(-2.,1.)]

    def coast(self,polygons,terrain=None):
        from arena_rock_export import rock_tiles
        return AirCoast(terrain or {},rock_tiles(polygons))

    def test_rock_only_tile_uses_waterline_in_both_directions(self):
        shore = self.coast([self.rectangle])
        a,b = (-8.,-.14,.5),(8.,-.14,.5)
        self.assertEqual(shore.contact(a,b),(-2.,-.14,.5))
        self.assertEqual(shore.contact(b,a),(3.,-.14,.5))
        self.assertIsNone(shore.contact(a,(-3.,-.14,.5)))
        self.assertIsNone(shore.contact((-8.,-.39,.5),(8.,-.39,.5)))

    def test_rock_inside_boundary_and_parallel_tracks(self):
        shore = self.coast([self.rectangle])
        for x,z in ((-2.,0.),(0.,0.),(3.,1.)):
            p = (x,-.14,z)
            self.assertEqual(shore.contact(p,p),p)
            self.assertEqual(shore.contact(p,(20.,-.14,z)),p)
        self.assertEqual(shore.contact((-8.,-.14,1.),(8.,-.14,1.)),(-2.,-.14,1.))
        self.assertIsNone(shore.contact((-8.,-.14,1.01),(8.,-.14,1.01)))

    def test_exact_rock_boundary_is_present_in_both_adjacent_chunks(self):
        for start in (-100.,0.,100.):
            coast = self.coast([[(x+start+2.,z+20.) for x,z in self.rectangle]])
            edge,sea = (start,-.14,20.),(start-5.,-.14,20.)
            self.assertEqual(coast.contact(sea,edge),edge)
            self.assertEqual(coast.contact(edge,sea),edge)
            self.assertEqual(coast.contact(edge,edge),edge)

    def test_rock_tiles_respect_map_bounds_and_evict_old_entries(self):
        from arena_rock_export import rock_tiles
        polygons = [[(x+25.+100.*i,z+3.) for x,z in self.rectangle] for i in range(-1,17)]
        data = rock_tiles(polygons,[0,0,1600,100])
        self.assertEqual(len(data['tiles']),16)
        coast = AirCoast({},data)
        self.assertIsNone(coast.contact((-90.,-.14,3.),(-50.,-.14,3.)))
        for i in list(range(16))+[0]:
            p = (25.+100.*i,-.14,3.)
            self.assertEqual(coast.contact(p,p),p)
        self.assertLessEqual(len(coast.rock_cache),12)

    def test_first_contact_wins_regardless_of_order_or_chunk_edge(self):
        left = [(x+24.,z+10.) for x,z in self.rectangle]
        right = [(x+100.,z+10.) for x,z in self.rectangle]
        terrain = {'0,0':plane(128,{64:4000})}
        shore = self.coast([right,left],terrain)
        self.assertEqual(shore.contact((0.,-.14,10.),(120.,-.14,10.)),(22.,-.14,10.))
        self.assertEqual(shore.contact((110.,-.14,10.),(-5.,-.14,10.)),(103.,-.14,10.))
        before = (30.,-.14,10.)
        beyond = (110.,-.14,10.)
        self.assertEqual(shore.contact(before,beyond),AirCoast(terrain).contact(before,beyond))
        self.assertEqual(shore.contact((100.,-.14,-10.),(100.,-.14,15.)),(100.,-.14,9.))

    def test_native_convex_section_with_scaled_rotated_translation(self):
        from arena_rock_export import collision_section, convex_parts, outlines
        # A closed synthetic tetrahedron with three edges cut by the waterline.
        verts = [(0.,-1.,0.),(0.,1.,0.),(2.,1.,0.),(0.,1.,2.)]
        edges = [(0,1),(1,2),(2,0),(2,3),(3,0),(1,3)]
        faces = [(0,1,2,0,1,2),(0,2,3,2,3,4),(0,3,1,4,5,0),(1,3,2,5,3,1)]
        raw = struct.pack('<3I',0x24022012,1,4)
        raw += b''.join(struct.pack('<3f',*v) for v in verts)
        raw += struct.pack('<I',6)+b''.join(struct.pack('<II',*e) for e in edges)
        raw += struct.pack('<I',4)+b''.join(struct.pack('<8I',3,*(face+(0,))) for face in faces)
        matrix = [(0.,0.,2.),(0.,1.,0.),(-2.,0.,0.),(14.,-.14,7.)]
        shapes = list(outlines(convex_parts(raw),matrix,(-100.,0.)))
        self.assertEqual(len(shapes),1)
        self.assertEqual(set(shapes[0]),set([(-86.,7.),(-86.,9.),(-88.,7.)]))
        self.assertRaises(ValueError,convex_parts,raw[:-4])
        self.assertRaises(ValueError,convex_parts,raw+b'junk')
        self.assertRaises(ValueError,convex_parts,struct.pack('<II',0x24022012,0xffffffff))
        key = b'default.cmodl'
        directory = struct.pack('<I16xI',len(raw),len(key))+key+b'\0'*3
        container = b'eN\xa1B'+raw+directory+struct.pack('<I',len(directory))
        self.assertEqual(collision_section(container),raw)
        self.assertIsNone(collision_section(container.replace(key,b'not.collision')))
        self.assertRaises(ValueError,collision_section,container[:-4]+b'\xff'*4)

    def test_truncated_rock_block_does_not_silently_clear_the_water(self):
        import base64
        import zlib
        rocks = dict(depth=.14,tiles={'0,0':base64.b64encode(zlib.compress(b'\x04\x00'))})
        shore = AirCoast({},rocks)
        self.assertRaises(ValueError,shore.contact,(0.,-.14,0.),(5.,-.14,0.))


if __name__=='__main__':
    unittest.main()
