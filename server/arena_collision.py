"""Ship contacts from the fitted 1219756 armor meshes at the waterline."""
from itertools import combinations
import math
import os
import struct

from arena_armor import HullArmor, ROOT
from arena_effects import SCALE


_radii, _waterlines = {}, {}


def _radius(spec):
    if not spec:
        return 0.
    key = spec['mesh']
    if key not in _radii:
        path = os.path.join(ROOT,'data','armor',key+'.armor')
        if not os.path.isfile(path):
            _radii[key] = 0.
        else:
            with open(path,'rb') as stream:
                _, x0, _, z0, x1, _, z1 = struct.unpack('<I6f',stream.read(28))
            _radii[key] = math.hypot(max(abs(x0),abs(x1)),max(abs(z0),abs(z1)))
    return _radii[key]


def _convex(points):
    def half(ordered):
        result = []
        for x,z in ordered:
            while len(result)>1:
                ax,az = result[-2]
                bx,bz = result[-1]
                if (bx-ax)*(z-bz)-(bz-az)*(x-bx)>1e-8:
                    break
                result.pop()
            result.append((x,z))
        return result
    ordered = sorted(set(points))
    return half(ordered)[:-1]+half(reversed(ordered))[:-1]


def _waterline(spec,armor):
    key = spec['mesh']
    if key not in _waterlines:
        points = []
        for material,bounds,faces in (armor or HullArmor(spec)).mesh.parts:
            if bounds[1]>0. or bounds[4]<0.:
                continue
            for a,ab,ac,unused in faces:
                b = tuple(x+y for x,y in zip(a,ab))
                c = tuple(x+y for x,y in zip(a,ac))
                for start,end in ((a,b),(b,c),(c,a)):
                    x,y,z = start
                    if y==0.:
                        points.append((x,z))
                    elif y*end[1]<0.:
                        t = y/(y-end[1])
                        points.append((x+t*(end[0]-x),z+t*(end[2]-z)))
        _waterlines[key] = _convex(points)
    return _waterlines[key]


class HullCollider(object):
    def __init__(self,driver,ship,team):
        self.driver,self.team,self.full = driver,team,ship['hp']
        self.species = ship.get('species')
        self.armor = ship.get('armor')
        self.radius = _radius(self.armor)

    def polygon(self):
        points = _waterline(self.armor,getattr(self.driver,'armor',None))
        yaw = self.driver.yaw
        s,c = math.sin(yaw),math.cos(yaw)
        return [(x*c+z*s,z*c-x*s) for x,z in points]


def _sweep(a,b,offset,shift):
    """Swept separating axes, with the end-of-step heading held constant."""
    first,last,closing = 0.,1.,0.
    normal,overlap,depth = None,None,float('inf')
    for polygon in (a,b):
        for (x,z),(nx,nz) in zip(polygon,polygon[1:]+polygon[:1]):
            length = math.hypot(nx-x,nz-z)
            ax,az = (nz-z)/length,(x-nx)/length
            own = [px*ax+pz*az for px,pz in a]
            other = [px*ax+pz*az for px,pz in b]
            origin = offset[0]*ax+offset[1]*az
            speed = shift[0]*ax+shift[1]*az
            low,high = min(own)-max(other)-origin,max(own)-min(other)-origin
            # Rotation can put two hulls slightly inside each other before
            # the translation step. Keep the shortest way back to contact.
            if low<=0.<=high and min(-low,high)<depth:
                depth = min(-low,high)
                overlap = (-ax,-az) if -low<high else (ax,az)
            if abs(speed)<1e-9:
                if low>0. or high<0.:
                    return None
                continue
            near,far = sorted((low/speed,high/speed))
            if near>=first:
                first,closing = near,abs(speed)
                normal = (-ax,-az) if speed>0 else (ax,az)
            last = min(last,far)
            if first>last:
                return None
    # A pure separating step beginning at contact should still move away.
    if last<=1e-9:
        return None
    if normal is not None:
        return first,closing,normal,0.
    if overlap is not None:
        v = shift[0]*overlap[0]+shift[1]*overlap[1]
        if depth<=1e-6 and v>=0.:
            return None
        return 0.,max(0.,-v),overlap,depth


def _slide(motion,normal,time,offset,other,parallel,continuing):
    """Keep tangential travel and any room the other ship is opening."""
    x,z = motion
    nx,nz = normal
    inward = x*nx+z*nz
    length = math.hypot(x,z)
    if inward<=1e-9 or length<=1e-9:
        return motion,1.
    opening = max(0.,other[0]*nx+other[1]*nz)
    if opening>=inward:
        return motion,1.
    radial = x*offset[0]+z*offset[1]
    # A narrow bow can give a sloped normal on a direct meeting. Treat
    # centre alignment as head-on only when the two hull axes also align.
    # On a side contact it says nothing about available sliding motion.
    if inward>=.998*length or (parallel and radial>.998*math.hypot(*offset)*length):
        retain = opening/inward
        step = time+(1.-time)*retain
        return (step*x,step*z),retain
    tail = (inward-opening)*(1.-time)
    tangent = math.sqrt(max(0.,1.-(inward*inward-opening*opening)/(length*length)))
    # The next frame's heading is still set by the helm. Do not multiply
    # the full speed by the same tangent ratio each frame during a scrape.
    return (x-nx*tail,z-nz*tail),1. if continuing else tangent


class ShipContacts(object):
    def __init__(self):
        self.touching = set()

    def resolve(self,colliders,previous,delta):
        entries = sorted((c for c in colliders if c.radius),key=lambda c:c.driver.identity)
        movement = {}
        for c in entries:
            d = c.driver
            old = previous[d.identity]
            movement[d.identity] = (d.position[0]-old[0],d.position[2]-old[2])
        polygons,events = {},[]
        initial = dict(movement)
        for a,b in combinations(entries,2):
            key = a.driver.identity,b.driver.identity
            one,two = (previous[identity] for identity in key)
            va,vb = (movement[identity] for identity in key)
            offset = two[0]-one[0],two[2]-one[2]
            shift = vb[0]-va[0],vb[1]-va[1]
            if math.hypot(*offset)>a.radius+b.radius+math.hypot(*shift):
                continue
            for c in (a,b):
                if c.driver.identity not in polygons:
                    polygons[c.driver.identity] = c.polygon()
            pa,pb = [polygons[identity] for identity in key]
            collision = _sweep(pa,pb,offset,shift) if min(len(pa),len(pb))>=3 else None
            if collision:
                events.append((collision[0],key,collision,a,b,offset))
        factors,damage,touching = {},[],set()
        for _,key,collision,a,b,offset in sorted(events):
            if any(identity in factors for identity in key):
                va,vb = (movement[identity] for identity in key)
                collision = _sweep(polygons[key[0]],polygons[key[1]],offset,(vb[0]-va[0],vb[1]-va[1]))
                if not collision:
                    continue
            time,closing,(nx,nz),penetration = collision
            touching.add(key)
            parallel = abs(math.cos(a.driver.yaw-b.driver.yaw))>.998
            va,vb = (movement[identity] for identity in key)
            for identity,sign,other in zip(key,(1.,-1.),(vb,va)):
                projected,retain = _slide(movement[identity],(sign*nx,sign*nz),time,
                                          (sign*offset[0],sign*offset[1]),other,parallel,
                                          key in self.touching)
                factors[identity] = min(factors.get(identity,1.),retain)
                # Restore the fitted contours gently after an overlapping turn.
                push = sign*min(penetration*.5,delta*2.)
                movement[identity] = (projected[0]-push*nx,projected[1]-push*nz)
            knots = closing/(delta*SCALE)
            # One hit on initial enemy contact. Scale up to the attacker's
            # full hull HP at 20 knots of closing speed on the contact normal.
            # Slow glancing contact and same-team obstruction do no damage.
            if a.team!=b.team and key not in self.touching and knots>=1.:
                scale = min(1.,knots/20.)
                damage.extend(((key[0],key[1],max(1,int(a.full*scale))),
                               (key[1],key[0],max(1,int(b.full*scale)))))
        for c in entries:
            d = c.driver
            if d.identity in factors:
                old = previous[d.identity]
                x,z = movement[d.identity]
                point = d.clamp_to_map((old[0]+x,old[1],old[2]+z))
                if d.terrain is not None:
                    point = d.terrain.clip_water(old,point,d.shore_clearance)
                d.position = point
                loss = math.hypot(*initial[d.identity])-math.hypot(point[0]-old[0],point[2]-old[2])
                d.travelled = max(0.,d.travelled-max(0.,loss)*.03)
                d.speed *= factors[d.identity]
        self.touching = touching
        return damage
