"""Coastline collision, terrain sight tests and boat waypoints on 1219756 maps."""
import base64
import heapq
import json
import math
import os
import sys
import zlib
from array import array


CATALOG_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)),'data','arena_terrain.json')
_MAPS = None
COARSE_CELLS = 8


def _at(a,b,fraction):
    return tuple(x+(y-x)*fraction for x,y in zip(a,b))


class Terrain(object):
    def __init__(self,bounds,shape,step,grid):
        self.bounds = tuple(bounds)
        self.width,self.depth = shape
        self.step,self.grid = step,grid
        self._navigation = {}
        self._peaks = {}
        # A bilinear sample can meet land only when at least one of its
        # four vertices is nonnegative. Prefix sums let long open-water
        # legs bypass sampling without changing any near-shore decisions.
        stride = self.width+1
        self._land = array('I',[0])*(stride*(self.depth+1))
        for row in xrange(self.depth):
            n = 0
            start = row*stride
            for col in xrange(self.width):
                n += grid[row*self.width+col]>=0
                self._land[start+stride+col+1] = self._land[start+col+1]+n
        for z in xrange(0,self.depth-1,COARSE_CELLS):
            for x in xrange(0,self.width-1,COARSE_CELLS):
                peak = max(max(grid[row*self.width+x:row*self.width+x+COARSE_CELLS+1])
                           for row in xrange(z,min(self.depth,z+COARSE_CELLS+1)))
                if peak>=0:
                    self._peaks[x//COARSE_CELLS,z//COARSE_CELLS] = peak*.1

    @classmethod
    def from_catalog(cls,row):
        grid = array('h')
        grid.fromstring(zlib.decompress(base64.b64decode(row['grid'])))
        if sys.byteorder!='little':
            grid.byteswap()
        width,depth = row['shape']
        if len(grid)!=width*depth:
            raise ValueError('Incorrect terrain sample count')
        terrain = cls(row['bounds'],row['shape'],row['step'],grid)
        if row.get('airCoast') or row.get('airRocks'):
            from arena_air_coast import AirCoast
            terrain.air_coast = AirCoast(row.get('airCoast',{}),row.get('airRocks'))
        return terrain

    def height(self,x,z):
        """Bilinear coast height in world units. Outside map data is open sea."""
        gx,gz = (x-self.bounds[0])/self.step,(z-self.bounds[1])/self.step
        if not (0.<=gx<=self.width-1 and 0.<=gz<=self.depth-1):
            return -2.
        ix,iz = min(int(gx),self.width-2),min(int(gz),self.depth-2)
        fx,fz = gx-ix,gz-iz
        index = iz*self.width+ix
        low = self.grid[index]*(1.-fx)+self.grid[index+1]*fx
        high = self.grid[index+self.width]*(1.-fx)+self.grid[index+self.width+1]*fx
        return (low*(1.-fz)+high*fz)*.1

    def water(self,position,clearance=0.):
        """Test the waterline, optionally with a clearance ring around the hull."""
        x,_,z = position
        if self.height(x,z)>=0.:
            return False
        if clearance<=0.:
            return True
        diagonal = clearance*math.sqrt(.5)
        return all(self.height(x+dx,z+dz)<0. for dx,dz in
                   ((clearance,0.),(-clearance,0.),(0.,clearance),(0.,-clearance),
                    (diagonal,diagonal),(diagonal,-diagonal),(-diagonal,diagonal),(-diagonal,-diagonal)))

    def _samples(self,a,b):
        length = math.hypot(b[0]-a[0],b[2]-a[2])
        count = max(1,int(math.ceil(2.*length/self.step)))
        return xrange(1,count+1),float(count)

    def _open_box(self,x,z,u,v,margin):
        # Include both ends, the clearance ring, and an extra sample on
        # exact grid boundaries to cover interpolation rounding.
        if x>u:x,u = u,x
        if z>v:z,v = v,z
        x0,z0 = self.bounds[:2]
        step = self.step
        x = max(0,int(math.floor((x-x0-margin)/step))-1)
        z = max(0,int(math.floor((z-z0-margin)/step))-1)
        u = min(self.width,int(math.floor((u-x0+margin)/step))+3)
        v = min(self.depth,int(math.floor((v-z0+margin)/step))+3)
        if u<=x or v<=z:
            return True
        stride = self.width+1
        bottom,top = z*stride,v*stride
        land = self._land
        return land[top+u]-land[top+x]==land[bottom+u]-land[bottom+x]

    def clear_water(self,a,b,clearance=0.):
        """Same samples as clip_water(a,b,clearance)==b, no stop search."""
        x,y,z = a
        if self._open_box(x,z,b[0],b[2],clearance):
            return True
        if not self.water(a,clearance):
            if not self.water(a):
                return a==b
            clearance = 0.
        indices,count = self._samples(a,b)
        dx,dz = b[0]-x,b[2]-z
        # Keep the original sample spacing across chunks so even a
        # diagonal shortcut grazing one cell sees the same coast.
        for left in xrange(0,len(indices),16):
            right = min(left+16,len(indices))
            if len(indices)>16:
                f,g = left/count,right/count
                if self._open_box(x+dx*f,z+dz*f,x+dx*g,z+dz*g,clearance):
                    continue
            for i in xrange(left+1,right+1):
                f = i/count
                if not self.water((x+dx*f,y,z+dz*f),clearance):
                    return False
        return True

    def blocks(self,a,b):
        """Return true when the line from world XYZ a to b intersects terrain."""
        if min(a[1],b[1])<0.:
            return self._blocks_fine(a,b)
        dx,dy,dz = b[0]-a[0],b[1]-a[1],b[2]-a[2]
        size = self.step*COARSE_CELLS
        x,z = int(math.floor((a[0]-self.bounds[0])/size)),int(math.floor((a[2]-self.bounds[1])/size))
        sx,sz = (1 if dx>0 else -1),(1 if dz>0 else -1)
        inf = float('inf')
        tx = (self.bounds[0]+(x+(dx>0))*size-a[0])/dx if dx else inf
        tz = (self.bounds[1]+(z+(dz>0))*size-a[2])/dz if dz else inf
        stepx,stepz = size/abs(dx) if dx else inf,size/abs(dz) if dz else inf
        start = 0.
        while start<1.:
            end = min(1.,tx,tz)
            if self._peaks.get((x,z),-1.)>=a[1]+dy*(start if dy>=0. else end):
                if self._blocks_fine(_at(a,b,start),_at(a,b,end)):
                    return True
            if tx<=end:
                x,tx = x+sx,tx+stepx
            if tz<=end:
                z,tz = z+sz,tz+stepz
            start = end
        return False

    def _blocks_fine(self,a,b):
        ax,ay,az = a
        dx,dy,dz = b[0]-ax,b[1]-ay,b[2]-az
        count = max(1,int(math.ceil(2.*math.hypot(dx,dz)/self.step)))
        divisor = float(count)
        for i in xrange(count+1):
            fraction = i/divisor
            x,y,z = ax+dx*fraction,ay+dy*fraction,az+dz*fraction
            if self.height(x,z)>=y:
                return True
        return False

    def clip_water(self,a,b,clearance=0.):
        """Return the last navigable point of a movement segment."""
        if self._open_box(a[0],a[2],b[0],b[2],clearance):
            return b
        if not self.water(a,clearance):
            # A newly fitted hull may start close to shore; allow it to move
            # away using the centerline until the clearance circle is water.
            if not self.water(a):
                return a
            clearance = 0.
        samples,count = self._samples(a,b)
        for index in samples:
            right = index/count
            if not self.water(_at(a,b,right),clearance):
                left = (index-1)/count
                for _ in xrange(8):
                    middle = (left+right)*.5
                    if self.water(_at(a,b,middle),clearance):
                        left = middle
                    else:
                        right = middle
                return _at(a,b,left)
        return b

    def nearest_water(self,position,clearance=10.,bounds=None,max_distance=45.,within=None):
        """Find a water target candidate near a point. Leave routing to waypoint.

        The optional (x,z,radius) constrains the sampled center to a circle.
        Use a smaller radius when an approach margin is needed.
        """
        x,y,z = position
        x0,z0,x1,z1 = self.bounds if bounds is None else bounds

        def usable(point):
            px,_,pz = point
            in_zone = within is None or (px-within[0])**2+(pz-within[1])**2<=within[2]**2
            return in_zone and x0<=px<=x1 and z0<=pz<=z1 and self.water(point,clearance)

        if usable(position):
            return position
        step = self.step*2.
        steps = int(math.ceil(max_distance/step))
        candidates = []
        for dx in xrange(-steps,steps+1):
            for dz in xrange(-steps,steps+1):
                distance = (dx*dx+dz*dz)*step*step
                if distance<=max_distance*max_distance:
                    candidates.append((distance,(x+dx*step,y,z+dz*step)))
        return next((p for _,p in sorted(candidates) if usable(p)),None)

    def _water_route(self,a,b,clearance,bounds):
        # Use 12.5-unit cells for search. Cached cells and edge checks are shared
        # by each bot using the same clearance. Cache returned legs per bot.
        step = self.step*4.
        x0,z0,x1,z1 = bounds
        nx,nz = int((x1-x0)/step),int((z1-z0)/step)
        key = int(math.ceil(clearance))
        cells,edges = self._navigation.setdefault((bounds,key),({},{}))

        def point(cell):
            return x0+cell[0]*step,0.,z0+cell[1]*step

        def open_water(cell):
            if cell not in cells:
                cells[cell] = self.water(point(cell),key)
            return cells[cell]

        def cell_at(position):
            x,z = int(round((position[0]-x0)/step)),int(round((position[2]-z0)/step))
            return max(0,min(nx,x)),max(0,min(nz,z))

        def nearest(position):
            x,z = cell_at(position)
            for radius in xrange(4):
                nearby = [(ix,iz) for ix in xrange(max(0,x-radius),min(nx,x+radius)+1)
                          for iz in xrange(max(0,z-radius),min(nz,z+radius)+1) if open_water((ix,iz))]
                if nearby:
                    return min(nearby,key=lambda p:(p[0]-x)**2+(p[1]-z)**2)
            return None

        start,goal = nearest(a),nearest(b)
        if start is None or goal is None:
            return []
        pending,came,cost = [(0.,0.,start)],{}, {start:0.}
        complete = set()
        while pending:
            _,price,cell = heapq.heappop(pending)
            if cell in complete:
                continue
            if cell==goal:
                route = [cell]
                while cell in came:
                    cell = came[cell]
                    route.append(cell)
                return [point(cell) for cell in reversed(route)]
            complete.add(cell)
            x,z = cell
            for dx,dz in ((1,0),(-1,0),(0,1),(0,-1),(1,1),(1,-1),(-1,1),(-1,-1)):
                neighbor = x+dx,z+dz
                if not (0<=neighbor[0]<=nx and 0<=neighbor[1]<=nz) or neighbor in complete or not open_water(neighbor):
                    continue
                candidate = price+math.hypot(dx,dz)
                if candidate>=cost.get(neighbor,float('inf')):
                    continue
                edge = tuple(sorted((cell,neighbor)))
                if edge not in edges:
                    target = point(neighbor)
                    edges[edge] = self.clear_water(point(cell),target,key)
                if edges[edge]:
                    came[neighbor],cost[neighbor] = cell,candidate
                    priority = candidate+math.hypot(neighbor[0]-goal[0],neighbor[1]-goal[1])
                    heapq.heappush(pending,(priority,candidate,neighbor))
        return []

    def waypoint(self,a,b,clearance=16.,bounds=None):
        """Select the first unobstructed leg around land, or hold if isolated."""
        bounds = tuple(bounds) if bounds is not None else self.bounds
        x0,z0,x1,z1 = bounds
        b = min(x1,max(x0,b[0])),b[1],min(z1,max(z0,b[2]))
        if self.clear_water(a,b,clearance):
            return b
        route = self._water_route(a,b,clearance,bounds)
        for point in reversed(route):
            if self.clear_water(a,point,clearance):
                return point
        return a


def for_map(map_name):
    """Load a supported terrain on first use. The open Ocean has no terrain."""
    global _MAPS
    if _MAPS is None:
        with open(CATALOG_PATH,'rb') as stream:
            release = json.load(stream)
        if release['version']!=1:
            raise ValueError('Unknown terrain catalog version')
        _MAPS = release['maps']
    if map_name not in _MAPS:
        return None
    if not isinstance(_MAPS[map_name],Terrain):
        _MAPS[map_name] = Terrain.from_catalog(_MAPS[map_name])
    return _MAPS[map_name]
