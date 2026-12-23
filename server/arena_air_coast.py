"""Optional 1219756 terrain intersections for airborne torpedoes. Python 2.7 / 3."""
from array import array
import base64
from collections import OrderedDict
import math
import struct
import sys
import zlib


def _cuts(x,z,dx,dz):
    """Fractions where a segment crosses integer grid lines, including negatives."""
    cuts = [0.,1.]
    for start,delta in ((x,dx),(z,dz)):
        lo,hi = sorted((start,start+delta))
        for edge in range(int(math.floor(lo))+1,int(math.ceil(hi))):
            cuts.append((edge-start)/delta)
    cuts.sort()
    return cuts


def _cell_hit(a,b,c,d,x,z,dx,dz,y,odd):
    """First submerged-to-solid crossing on the two faces of one grid cell."""
    # Reflect alternate cells so both diagonals use the same calculation.
    if odd:
        z,dz = 1.-z,-dz
        a,b,c,d = c,d,a,b
    cross = a-b-c+d

    def height(t):
        u,v = x+t*dx,z+t*dz
        return a-y+(b-a)*u+(c-a)*v+cross*min(u,v)

    left = height(0.)
    if left>=0.:
        return 0.
    right = height(1.)
    start = 0.
    # A diagonal ridge can cut the track even with both endpoints in water.
    t = (z-x)/float(dx-dz) if dx!=dz else 0.
    if 0.<t<1.:
        middle = height(t)
        if middle>=0.:
            return t*(-left)/(middle-left)
        start,left = t,middle
    if right>=0.:
        return start+(1.-start)*(-left)/(right-left)
    return None


def _tile_hit(tile,x,z,dx,dz,y):
    cells,grid = tile
    n = cells+1
    cuts = _cuts(x,z,dx,dz)
    for lo,hi in zip(cuts,cuts[1:]):
        if hi<=lo:
            continue
        mid = .5*(lo+hi)
        i = max(0,min(int(x+mid*dx),cells-1))
        j = max(0,min(int(z+mid*dz),cells-1))
        k = i+j*n
        a,b,c,d = grid[k],grid[k+1],grid[k+n],grid[k+n+1]
        if a<y and b<y and c<y and d<y:
            continue
        t = _cell_hit(a,b,c,d,x+dx*lo-i,z+dz*lo-j,dx*(hi-lo),dz*(hi-lo),y,(i+j)%2)
        if t is not None:
            return lo+t*(hi-lo)
    return None


def _outlines(encoded):
    """Decode an optional tile of closed shoreline sections at trail depth."""
    raw = zlib.decompress(base64.b64decode(encoded))
    offset = 0
    result = []
    while offset<len(raw):
        if offset+2>len(raw):
            raise ValueError('Short rock header')
        count = struct.unpack_from('<H',raw,offset)[0]
        offset += 2
        end = offset+8*count
        if count<3 or end>len(raw):
            raise ValueError('Invalid rock outline')
        points = [struct.unpack_from('<ff',raw,i) for i in range(offset,end,8)]
        xx,zz = zip(*points)
        result.append((min(xx),max(xx),min(zz),max(zz),points))
        offset = end
    return result


def _rock_hit(outlines,x,z,dx,dz,first):
    """Clip against closed outlines. Include an origin on or inside a rock."""
    west,east = sorted((x,x+dx))
    south,north = sorted((z,z+dz))
    for xmin,xmax,zmin,zmax,points in outlines:
        if west>xmax or east<xmin or south>zmax or north<zmin:
            continue
        inside = False
        a,b = points[-1]
        for u,v in points:
            ex,ez = u-a,v-b
            rx,rz = a-x,b-z
            cross = rx*ez-rz*ex
            if abs(cross)<1.e-10 and rx*(u-x)+rz*(v-z)<=0.:
                return 0.
            if (b>z)!=(v>z) and cross/ez>0.:
                inside = not inside
            det = dx*ez-dz*ex
            if det:
                t = cross/det
                if 0.<=t<=1. and (first is None or t<first) and 0.<=(rx*dz-rz*dx)/det<=1.:
                    first = t
            a,b = u,v
        if inside:
            return 0.
    return first


class AirCoast(object):
    """Lazy cache of sparse 100-unit tiles. Heights are signed millimetres."""
    def __init__(self,records,rocks=None):
        self.tiles = dict((tuple(map(int,key.split(','))),v) for key,v in records.items())
        self.cache = OrderedDict()
        self.rock_depth = rocks['depth'] if rocks else None
        items = rocks['tiles'] if rocks else {}
        self.rocks = dict((tuple(map(int,key.split(','))),v) for key,v in items.items())
        self.rock_cache = OrderedDict()

    def _rocks(self,key):
        if key in self.rock_cache:
            outlines = self.rock_cache.pop(key)
        else:
            outlines = _outlines(self.rocks[key])
        self.rock_cache[key] = outlines
        if len(self.rock_cache)>12:
            self.rock_cache.popitem(last=False)
        return outlines

    def _tile(self,key):
        if key not in self.tiles:
            return None
        if key in self.cache:
            tile = self.cache.pop(key)
        else:
            cells,encoded = self.tiles[key]
            if cells not in (128,256):
                raise ValueError('Unexpected air torpedo coast resolution')
            raw = zlib.decompress(base64.b64decode(encoded))
            data = array('i')
            if hasattr(data,'frombytes'):
                data.frombytes(raw)
            else:
                data.fromstring(raw)
            if data.itemsize!=4 or len(data)!=(cells+1)**2:
                raise ValueError('Invalid air torpedo coast tile')
            if sys.byteorder!='little':
                data.byteswap()
            tile = cells,data
        self.cache[key] = tile
        if len(self.cache)>12:
            self.cache.popitem(last=False)
        return tile

    def contact(self,start,end):
        """First contact at constant torpedo depth, including the entry point."""
        x,z = start[0]/100.,start[2]/100.
        dx,dz = (end[0]-start[0])/100.,(end[2]-start[2])/100.
        cuts = _cuts(x,z,dx,dz)
        for lo,hi in zip(cuts,cuts[1:]):
            if hi<=lo:
                continue
            mid = .5*(lo+hi)
            i,j = int(math.floor(x+mid*dx)),int(math.floor(z+mid*dz))
            tile = self._tile((i,j))
            t = None
            if tile is not None:
                n = tile[0]
                t = _tile_hit(tile,(x+lo*dx-i)*n,(z+lo*dz-j)*n,
                              dx*(hi-lo)*n,dz*(hi-lo)*n,start[1]*1000.)
            if (i,j) in self.rocks and abs(start[1]+self.rock_depth)<1.e-6:
                u,v = start[0]-100.*i,start[2]-100.*j
                ex,ez = end[0]-start[0],end[2]-start[2]
                t = _rock_hit(self._rocks((i,j)),u+lo*ex,v+lo*ez,ex*(hi-lo),ez*(hi-lo),t)
            if t is not None:
                fraction = lo+(hi-lo)*t
                return tuple(a+(b-a)*fraction for a,b in zip(start,end))
        return None
