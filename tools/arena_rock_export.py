"""Optional 1219756 air torpedo intersections with coastline props. Python 2.7 / 3."""
import base64
from collections import defaultdict
import math
import os
import re
import struct
import xml.etree.ElementTree as XML
import zlib


DEPTH = .14
CHUNK = re.compile(r'^([a-f0-9]{4})([a-f0-9]{4})o\.chunk$')
ROOTS = ('content/location/nature/coast/','content/location/nature/rock/')


def require(condition,message):
    if not condition:
        raise ValueError(message)


def collision_section(data):
    """Read just the optional collision section of a primitives container."""
    require(data[:4]==b'eN\xa1B' and len(data)>=8,'Unexpected primitives header')
    end = len(data)-4
    pos = end-struct.unpack_from('<I',data,end)[0]
    offset,limit = 4,pos
    require(pos>=4,'Invalid primitives directory')
    section = None
    while pos<end:
        require(pos+24<=end,'Short primitives entry')
        size,n = struct.unpack_from('<I16xI',data,pos)
        pos += 24
        require(offset+size<=limit and pos+n<=end,'Invalid primitives section')
        if data[pos:pos+n]==b'default.cmodl':
            require(section is None,'Duplicate collision section')
            section = data[offset:offset+size]
        pos += (n+3)&~3
        offset += (size+3)&~3
    require(pos==end,'Misaligned primitives directory')
    return section


def convex_parts(data):
    """A set of convex parts. Only the edges are needed for horizontal cuts."""
    if data is None:
        return []
    require(len(data)>=8 and len(data)%4==0,'Short rock collider')
    words = struct.unpack('<%dI'%(len(data)//4),data)
    require(words[0]==0x24022012,'Unknown rock collider version')
    # Bound the part count before range() allocates a list on Python 2.
    require(words[1]<=(len(words)-2)//18,'Invalid rock part count')
    pos = 2
    parts = []
    for _ in range(words[1]):
        require(pos<len(words),'Missing vertex count')
        n = words[pos]
        require(n>=3 and pos+1+3*n<len(words),'Invalid vertex count')
        vertices = [struct.unpack_from('<3f',data,4*i) for i in range(pos+1,pos+1+3*n,3)]
        pos += 1+3*n
        m = words[pos]
        require(m>=3 and pos+1+2*m<len(words),'Invalid edge count')
        edges = [(words[i],words[i+1]) for i in range(pos+1,pos+1+2*m,2)]
        require(all(i<n and j<n for i,j in edges),'Invalid edge endpoint')
        pos += 1+2*m
        faces = words[pos]
        pos += 1
        require(faces<=(len(words)-pos)//8,'Invalid face count')
        for _ in range(faces):
            require(pos<len(words) and words[pos]>=3,'Invalid face size')
            # Corner indices, edge indices and a material field.
            pos += 2+2*words[pos]
        parts.append((vertices,edges))
    require(pos==len(words),'Incorrect rock collider length')
    return parts


def outlines(parts,transform,chunk):
    """Project one convex cross section per part after its full world transform."""
    a,b,c,d = transform
    ox,oz = chunk[0]+d[0],chunk[1]+d[2]
    for vertices,edges in parts:
        heights = [u*a[1]+v*b[1]+w*c[1]+d[1]+DEPTH for u,v,w in vertices]
        if min(heights)>0. or max(heights)<=0.:
            continue
        points = []
        for i,j in edges:
            hi,hj = heights[i],heights[j]
            if (hi<=0.)==(hj<=0.):
                continue
            t = hi/(hi-hj)
            u,v,w = (p+(q-p)*t for p,q in zip(vertices[i],vertices[j]))
            points.append((ox+u*a[0]+v*b[0]+w*c[0],oz+u*a[2]+v*b[2]+w*c[2]))
        if len(points)<3:
            continue
        # The angular order around an interior point is the boundary order.
        x = sum(p[0] for p in points)/len(points)
        z = sum(p[1] for p in points)/len(points)
        points.sort(key=lambda p:math.atan2(p[1]-z,p[0]-x))
        yield points


def rock_tiles(polygons,bounds=None):
    """Store closed outlines relative to each touched 100-unit tile."""
    chunks = defaultdict(list)
    for points in polygons:
        xx,zz = zip(*points)
        # A segment can end exactly on either side of a tile boundary.
        x0,x1 = int(math.ceil(min(xx)/100.))-1,int(math.floor(max(xx)/100.))
        z0,z1 = int(math.ceil(min(zz)/100.))-1,int(math.floor(max(zz)/100.))
        if bounds:
            # Distant scenery can extend several kilometres outside the map.
            x0,z0 = max(x0,bounds[0]//100),max(z0,bounds[1]//100)
            x1,z1 = min(x1,bounds[2]//100-1),min(z1,bounds[3]//100-1)
        for i in range(x0,x1+1):
            for j in range(z0,z1+1):
                local = [(x-i*100.,z-j*100.) for x,z in points]
                chunks['%d,%d'%(i,j)].append(struct.pack('<H',len(points))+
                        b''.join(struct.pack('<ff',x,z) for x,z in local))
    tiles = dict((k,base64.b64encode(zlib.compress(b''.join(v),6)).decode('ascii'))
                 for k,v in chunks.items())
    return dict(depth=DEPTH,tiles=tiles)


def _signed(value):
    v = int(value,16)
    return v-65536 if v>=32768 else v


def build_rocks(client,package,map_name,resources,bounds=None):
    def chunk(parts):
        return '/'.join(parts[:-1])==map_name and CHUNK.match(parts[-1])

    instances = []
    for _,name,data in resources(client,package,chunk):
        offset = tuple(100*_signed(s) for s in CHUNK.match(name).groups())
        for node in XML.fromstring(data).findall('model'):
            model = node.findtext('resource','').strip()
            if not model.startswith(ROOTS) or not model.endswith('.model'):
                continue
            matrix = [tuple(map(float,node.findtext('transform/row%d'%i,'').split())) for i in range(4)]
            require(all(len(row)==3 for row in matrix),'Missing rock transform')
            instances.append((model[:-6]+'.primitives',matrix,offset))

    missing = set(row[0] for row in instances)
    meshes = {}

    def read(source):
        for path,name,data in resources(client,source,lambda parts:'/'.join(parts) in missing):
            key = path+'/'+name
            meshes[key] = convex_parts(collision_section(data))
            missing.remove(key)

    read(package)
    # Some models are shared with a port and only occur in the port archive.
    if missing:
        directory = os.path.join(client,'bin','1219756','idx')
        for index in sorted(os.listdir(directory)):
            if not missing:
                break
            if index.startswith('spaces_') and index.endswith('.idx') and index[7:-4]!=package:
                read(index[7:-4])
    require(not missing,'Missing shoreline primitives in '+map_name)
    return rock_tiles((poly for key,matrix,offset in instances
                      for poly in outlines(meshes[key],matrix,offset)),bounds)
