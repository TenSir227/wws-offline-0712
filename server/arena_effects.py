"""Ocean local game events, shared by the ship and air controllers (Python 2)."""
import json
import math
import random
from arena_dispersion import ellipse, point as spread_point
from arena_air_model import torpedo_clock
import os
from collections import Counter
from arena_ballistics import METRES_PER_UNIT, FLIGHT_TIME_SCALE, native_time_left, solve_shell, ShellPath
from ship_extensions import extend

with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'data', 'arena_battle.json'), 'rb') as f:
    CATALOG = json.load(f)
extend(CATALOG, 'battle')

def bind_sections():
    """Bind data to the fitted module. One mesh can serve several ships."""
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'data', 'arena_sections.json')
    with open(path,'rb') as f:
        sections = json.load(f)
    for sid,hulls in CATALOG['armor'].iteritems():
        for module,spec in hulls.iteritems():
            key = sid+'/'+module
            profile = sections[key]
            if profile['mesh']!=spec['mesh']:
                raise ValueError('Armor and damage locations disagree for '+key)
            spec['sections'] = profile

bind_sections()

def bind_visual_slots():
    """Join once, before per-ship fitting copies each individual slot."""
    with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'data', 'arena_main_slots.json'), 'rb') as f:
        primary = json.load(f)
    for sid,hulls in CATALOG['ships'].iteritems():
        for hull,modules in hulls.iteritems():
            for module,guns in modules.iteritems():
                if 'launchers' in guns:
                    continue
                key = '/'.join((sid,hull,module))
                slots = primary[key]
                if len(slots)!=guns['count'] or len(slots)>32:
                    raise ValueError('Client main slot count mismatch for '+key)
                guns['mainSlots'] = slots
    with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'data', 'arena_visual_slots.json'), 'rb') as f:
        visuals = json.load(f)
    for sid, hulls in CATALOG['secondaries'].iteritems():
        for hull, slots in hulls.iteritems():
            if not slots:
                continue
            key = sid+'/'+hull
            layout = visuals[key]
            if len(slots) != len(layout) or len(layout) > 32:
                raise ValueError('Client animation slot count mismatch for '+key)
            for slot, visual in zip(slots,layout):
                slot['visualSlot'] = visual

bind_visual_slots()

PLAYER, BOT = 1001, 2001
# CollisionMath in client 1219756. Only shot stops reserve two low flag bits.
NO_HIT, HIT_WATER, HIT_GROUND, HIT_ENTITY = 0, 1, 2, 3
# Ocean uses the 12x12 border model, centered on the origin, 100 units per cell.
# This play area is distinct from the minimap encoder's global coordinate range.
OCEAN_HALF_SIZE = 600.
SCALE = 2.61 * 1.852 / 3.6 / 15.
BALLISTIC_METRES_PER_UNIT = METRES_PER_UNIT
BALLISTIC_TIME_SCALE = FLIGHT_TIME_SCALE
# A timing reference only. Ships can intercept a shot before this point.
SHELL_CONTACT_APPROACH = 18.
MAIN, TORPEDO, BOMB, PLANE, FRAG, SECONDARY = 0, 1, 2, 3, 5, 6
PLAYER_MAIN_DISPERSION = 1.
BOMB_ARMOR_RIBBONS = {
    'overpenetration': (20,'RIBBON_BOMB_OVER_PENETRATION'),
    'penetration': (21,'RIBBON_BOMB_PENETRATION'),
    'shatter': (22,'RIBBON_BOMB_NO_PENETRATION'),
    'ricochet': (23,'RIBBON_BOMB_RICOCHET'),
    'citadel': (8,'RIBBON_CITADEL'),
}


def spawn_positions():
    # A repeatable native spotting exercise, isolated from the daily save.
    if all(os.environ.get(k)=='1' for k in
           ('WWS0712_UI_TEST','WWS0712_QA_PASSIVE','WWS0712_QA_VISION')):
        return (-250.,0.,300.),(250.,0.,-300.)
    return (-30.,0.,212.),(-30.,0.,-15.)


def armor_belt_fixture():
    return all(os.environ.get(k)=='1' for k in
               ('WWS0712_UI_TEST','WWS0712_QA_PASSIVE','WWS0712_QA_ARMOR_BELT'))


def spawn_yaws():
    return math.pi,math.pi/2. if armor_belt_fixture() else 0.


def fleet_spawn_positions():
    # Fleet combat needs a scouting phase; the 6.8 km duel spawn puts a
    # stationary carrier inside two main batteries before its first sortie.
    return ((-180.,0.,420.),(-180.,0.,-260.),(120.,0.,420.),(160.,0.,-340.))


def loadout(sid, modules):
    hull = str(modules['_Hull'])
    options = CATALOG['ships'].get(str(sid), {}).get(hull, {})
    guns = options.get(str(modules.get('_Artillery')))
    auras = (guns or {}).get('auras',[])+CATALOG['defenses'][str(sid)][hull]
    return dict(guns=guns,tubes=options.get(str(modules.get('_Torpedoes'))),auras=auras,
                aa=(guns or {}).get('aa',[])+CATALOG['antiAir'][str(sid)][hull],
                fire=CATALOG['fires'][str(sid)][hull],
                flood=CATALOG['floods'][str(sid)][hull],
                secondaries=CATALOG['secondaries'][str(sid)][hull],
                visibility=CATALOG['visibility'][str(sid)][hull],armor=CATALOG['armor'].get(str(sid),{}).get(hull))


def distance(a, b):
    return math.hypot(b[0] - a[0], b[2] - a[2])


def shell_air_resistance(ammunition):
    radius = ammunition['bulletDiametr'] * .5
    return .5 * 1.225 * ammunition['bulletAirDrag'] * math.pi * radius**2 / max(1.,ammunition['bulletMass'])


def shell_flight_seconds(length, horizontal_speed, resistance):
    metres = length * BALLISTIC_METRES_PER_UNIT
    travel = math.expm1(resistance*metres)/resistance if resistance else metres
    return max(.3,travel/(max(horizontal_speed,1.)*BALLISTIC_TIME_SCALE))


def inside_ocean(pos):
    limit = OCEAN_HALF_SIZE
    return min(limit,max(-limit,pos[0])),pos[1],min(limit,max(-limit,pos[2]))


def shift(pos, yaw, along, across=0., height=0.):
    s, c = math.sin(yaw), math.cos(yaw)
    return pos[0] + s * along + c * across, height, pos[2] + c * along - s * across


def direction(a, b):
    return math.atan2(b[0] - a[0], b[2] - a[2])


def barrel_counts(guns,mounts):
    counts = guns.get('mountBarrels')
    return [min(4,counts[index] if counts else guns['barrels']) for index in mounts]


def _local(point, center, yaw, radius):
    """Map the rotated arcade footprint to the unit circle."""
    dx, dz = point[0]-center[0], point[2]-center[2]
    s, c = math.sin(yaw), math.cos(yaw)
    return (dx*c-dz*s)/radius, (dx*s+dz*c)/(radius+7.)


def _passage(event, now, other, armor, pose):
    """Sweep a trail relative to one ship, stopping at shore or range."""
    start = event.get('checked',event['born'])
    end = min(now,event.get('travel_until',event['at']))
    origin = event['point']
    vx, _, vz = event['vector']
    def at(t):
        delta = t-event['born']
        return origin[0]+vx*delta, origin[1], origin[2]+vz*delta
    if pose is None:
        previous,yaw = other.position,other.yaw
    else:
        _,previous,yaw = pose
    if start>=end:
        return None
    if armor is not None:
        # Reject distant ships before walking the triangles. The endpoints
        # include both hull translation and rotation through this update.
        bounds = armor.mesh.bounds
        radius = math.hypot(max(-bounds[0],bounds[3]),max(-bounds[2],bounds[5]))
        if distance(at(start),previous)>radius+distance(previous,other.position)+math.hypot(vx,vz)*(end-start):
            return None
        turn = (other.yaw-yaw+math.pi)%(2.*math.pi)-math.pi
        def relative(t):
            f = (t-start)/(now-start)
            angle = yaw+turn*f
            s,c = math.sin(angle),math.cos(angle)
            x,y,z = at(t)
            dx = x-previous[0]-(other.position[0]-previous[0])*f
            dz = z-previous[2]-(other.position[2]-previous[2])*f
            # Deep aircraft weapons retain their nominal hull intersection
            # depth even when the recorded client trail is shallower.
            y = event.get('hull_y',y)
            return dx*c-dz*s,y-previous[1]-(other.position[1]-previous[1])*f,dx*s+dz*c
        # Subdivide unusually long turns, including wraparound at +/- pi.
        steps = max(1,int(math.ceil(abs(turn)/.05)))
        t0,p0 = start,relative(start)
        for i in xrange(1,steps+1):
            t1 = start+(end-start)*i/steps
            p1 = relative(t1)
            contact = armor.submerged_contact(p0,p1)
            if contact:
                fraction,region = contact
                when = t0+(t1-t0)*fraction
                return at(when),when,region
            t0,p0 = t1,p1
        return None
    # Synthetic actors without a hull are points, never inflated hit zones.
    x,_,z = at(start)
    u,v = x-previous[0],z-previous[2]
    dx = vx-(other.position[0]-previous[0])/(now-start)
    dz = vz-(other.position[2]-previous[2])/(now-start)
    t = max(0.,min(end-start,-(u*dx+v*dz)/max(1e-12,dx*dx+dz*dz)))
    if math.hypot(u+dx*t,v+dz*t)<1e-6:
        return at(start+t),start+t,None
    return None


def minimap(driver):
    # md163b6be MinimapInfoPacker, DataPacker. The top bit is reserved
    # for the hidden sentinel, with x, z, heading starting at the low bit.
    def pack(value, limit, bits):
        value = min(1., max(0., .5 + value / (2. * limit)))
        return int(round(value * ((1 << bits) - 1)))
    x, _, z = driver.position
    packed = pack(x, 2500., 11) | (pack(z, 2500., 11) << 11)
    packed |= pack(driver.yaw, math.pi + .00001, 9) << 22
    return dict(vehicleID=driver.identity, packedData=packed)


def packets(w, shots=(), trails=(), stops=(), effects=()):
    # Keep each Variable8 receiveShotPack below 255 bytes, even for the
    # largest salvo. Multiple packets may be returned in a single tick.
    result = []
    for index, (items, stride) in enumerate(((shots, 3), (trails, 5), (stops, 10), (effects, 10))):
        for i in xrange(0, len(items), stride):
            args = [[], [], [], [], []]
            args[index] = items[i:i + stride]
            result.append(w.method('Avatar', 'receiveShotPack', args))
    return result


class Effects(object):
    """Resolve moving shots against the fitted ships and first surface."""
    def __init__(self, w):
        self.w = w
        self.serial = self.volley = 0
        self.pending = []
        self._poses = {}
        self.shots = Counter()
        self.impacts = []
        self.armor_contacts = []
        self.section_hp = {}
        self.recovery = {}
        self.hit_order = {}
        self.armored = False
        self.terrain = None
        self.torpedo_visible = None
        self.damage_factors = {}
        self.main_dispersion = {}
        self.dispersion_rng = random.Random()
        self.track_potential = False
        self.potential = 0.

    def _next_shot(self):
        self.serial = self.serial % 65535 + 1
        return self.serial

    def _add(self, owner, kind, power, radius, point, at, source, graphic=False, **extra):
        key = self._next_shot()
        self.pending.append(dict(owner=owner, kind=kind, power=power, radius=radius,
                                 point=point, at=at, source=source, shot=key,
                                 graphic=graphic, **extra))
        return key

    def shells(self, now, owner, aim, guns, ammo, mounts, power, secondary=None, modifiers=None, target_shift=1.):
        item, speed, _, _ = guns['ammo'][ammo]
        source = 'main'+guns['ammoTypes'][ammo]
        if secondary is not None:
            source = 'secondary'+guns['ammoTypes'][ammo] if owner.identity==PLAYER else 'receivedSecondary'+guns['ammoTypes'][ammo]
        start = owner.position
        length = max(.5, distance(start, aim))
        yaw = direction(start, aim)
        self.volley += 1
        shots = []
        barrels = barrel_counts(guns,mounts)
        count = sum(barrels)
        self.shots[source if owner.identity==PLAYER or secondary is not None else 'received'+guns['ammoTypes'][ammo]] += count
        ammunition = CATALOG['shells'].get(str(item))
        boosted = None
        if ammunition and ammunition['ammoType']=='HE' and guns.get('heFactor',1.)!=1.:
            boosted = ammunition = dict(ammunition,alphaPiercingHE=ammunition['alphaPiercingHE']*guns['heFactor'])
        if (secondary is not None and ammunition and ammunition['ammoType']=='HE' and
                modifiers and 'GSPenetrationCoeffHE' in modifiers):
            boosted = ammunition = dict(ammunition)
            ammunition['alphaPiercingHE'] *= modifiers['GSPenetrationCoeffHE']
        if modifiers and ammunition and secondary is None:
            # Snapshot the active game modifiers per volley. In-flight events
            # stay independent of later mode changes and of the shared catalog.
            boosted = ammunition = dict(ammunition)
            value = modifiers.get('GMDamageCoeff',1.)
            if ammunition['ammoType']=='AP':
                value *= modifiers.get('GMAPDamageCoeff',1.)
                ammunition['bulletKrupp'] *= modifiers.get('artilleryKruppMultiplier',1.)
            elif ammunition['ammoType']=='HE':
                ammunition['alphaPiercingHE'] *= modifiers.get('GMPenetrationCoeffHE',1.)
            ammunition['alphaDamage'] *= value
            power = int(round(power*value))
        resistance = shell_air_resistance(ammunition) if ammunition else 0.
        mods = modifiers or {}
        spread = guns.get('radiusFactor',1.)*target_shift
        maximum = guns['distance']
        if secondary is None:
            spread *= self.main_dispersion.get(owner.identity,PLAYER_MAIN_DISPERSION)
            spread *= mods.get('GMIdealRadius',1.)
            maximum = mods.get('effectiveRange',maximum*mods.get('GMMaxDist',1.))
            if 'GMMaxDistAbsoluteCap' in mods:
                maximum = min(maximum,mods['GMMaxDistAbsoluteCap']/BALLISTIC_METRES_PER_UNIT)
        else:
            spread *= mods.get('GSIdealRadius',1.)
            maximum *= mods.get('GSMaxDist',1.)
        # The game's reticle is perpendicular to the on-screen impact vector.
        # Project its vertical offsets onto the water once per salvo. Use the
        # same displaced position for both the client animation and scoring.
        projection = 1.
        if spread:
            centre = solve_shell(ammunition,length,1.3,aim[1])
            if centre:
                slope = abs(centre.at_distance(length).slope)
                projection = math.hypot(1.,slope)/max(.01,slope)
        for index, mount in enumerate(mounts):
            profile = guns['dispersion'][mount]
            radii = ellipse(profile,length,maximum,spread)
            for barrel in xrange(barrels[index]):
                if secondary is not None and 'visualSlot' in guns:
                    across,along = guns['visualSlot'][:2]
                    pos = shift(start, owner.yaw, along, across, 1.3)
                elif owner.identity!=PLAYER and secondary is None and 'mainSlots' in guns:
                    across,along = guns['mainSlots'][mount][:2]
                    pos = shift(start,owner.yaw,along,across,1.3)
                else:
                    pos = shift(start, owner.yaw, 3. - 2. * mount, .25 * (barrel - 1), 1.3)
                across,vertical = spread_point(self.dispersion_rng,radii,profile,guns.get('sigmaFactor',1.))
                point = shift(aim,yaw,vertical*projection,across,aim[1]) if spread else aim
                heading = direction(pos, point)
                path = max(.5,distance(pos,point))
                trajectory = solve_shell(ammunition, path, pos[1], point[1])
                if point[1]>0. and trajectory:
                    trajectory = trajectory.surface_end(ammunition,maximum)
                    end = trajectory.at_time(trajectory.seconds)
                    path = end.distance
                    point = shift(pos,heading,path,height=max(0.,end.height))
                pitch = (trajectory.pitch if trajectory else
                         min(.45, path * .00036) + math.atan2(point[1]-pos[1], path))
                h = speed * math.cos(pitch)
                delay = max(.3,trajectory.seconds) if trajectory else shell_flight_seconds(path,h,resistance)
                flight = ShellPath(pos,point,path,pitch,trajectory,delay,resistance)
                axis = math.sin(heading),math.cos(heading)
                vector = h*axis[0],speed*math.sin(pitch),h*axis[1]
                land = self._shell_landfall(pos,point,path,pitch,trajectory,flight)
                water = flight.water()
                if land and water and path*land[0]>water[0]:
                    land = None
                limit = path*land[0] if land else (water[0] if water else path)
                land_at = now+flight.seconds(limit) if land else None
                approach = now+flight.seconds(max(0.,path-SHELL_CONTACT_APPROACH))
                key = self._add(owner.identity, MAIN if secondary is None else SECONDARY,
                                power,0.,water[1] if water else point,now+(flight.seconds(water[0]) if water else delay),
                                source,True,item=item,approach=approach,origin=pos,flight=flight,limit=limit,
                                land=land[1] if land else None,land_at=land_at,
                                born=now,path=path,trajectory=trajectory,axis=axis,boosted=boosted)
                # The stock camera excludes negative salvo IDs from both
                # Z cycling and automatic tracking. shotID still owns the
                # individual tracer and its normal impact effect.
                shots.append(dict(paramsID=item, pos=pos, dir=vector, tarPos=point, ownerID=owner.identity,
                                  salvoID=self.volley if secondary is None else -1, shotID=key,
                                  gunBarrelID=(mount if secondary is None else secondary | 128) | (barrel << 5),
                                  serverTimeLeft=native_time_left(delay), shooterHeight=pos[1], hitDistance=path))
        return packets(self.w, shots=shots)

    def _shell_landfall(self,start,end,length,pitch,trajectory,flight=None):
        if self.terrain is None:
            return None
        # The horizontal projection is straight even for a curved flight.
        open_box = getattr(self.terrain,'_open_box',None)
        if open_box and open_box(start[0],start[2],end[0],end[2],0.):
            return None
        flight = flight or ShellPath(start,end,length,pitch,trajectory,1.,0.)
        count = max(1,int(math.ceil(length/16.)))
        def position(fraction):
            return flight.at(length*fraction)

        previous = start
        for step in xrange(1,count+1):
            fraction = step/float(count)
            sample = position(fraction)
            if self.terrain.blocks(previous,sample):
                # A straight chord is only a broad check. Find the first
                # crossing on the rendered curve, then put the effect on
                # the interpolated terrain rather than below a steep slope.
                left = (step-1)/float(count)
                probes = max(1,int(math.ceil(4.*length/(count*self.terrain.step))))
                for i in xrange(1,probes+1):
                    right = (step-1+i/float(probes))/count
                    x,y,z = position(right)
                    if self.terrain.height(x,z)<max(0.,y):
                        left = right
                        continue
                    for _ in xrange(12):
                        mid = (left+right)*.5
                        x,y,z = position(mid)
                        if self.terrain.height(x,z)>=max(0.,y):
                            right = mid
                        else:
                            left = mid
                    x,_,z = position(right)
                    return right,(x,self.terrain.height(x,z),z)
            previous=sample
        return None

    def trails(self, now, owner, start, yaw, item, speed, arming, count, power, span, source, limit,
               origins=None,aims=None,air_params=None):
        report,travel = limit/speed,limit/speed
        coast = None
        rules = {}
        if source=='air':
            report,travel,arming = torpedo_clock(limit,speed,arming)
            coast = getattr(self.terrain,'air_coast',None)
            if air_params and air_params.get('ignoreClasses'):
                rules['ignore_classes'] = tuple(air_params['ignoreClasses'])
            if air_params and 'trailDepth' in air_params:
                rules['hull_y'] = -air_params['depth']
        self.volley += 1
        if owner==PLAYER:
            self.shots['airTorpedo' if source=='air' else 'ship'] += count
        elif owner==BOT and source!='air':
            self.shots['receivedTorpedo'] += count
        trails = []
        for i in xrange(count):
            delta = (i - (count - 1) / 2.) / max(1, count - 1)
            if origins is not None:
                pos = origins[i]
            else:
                depth = CATALOG['torpedoDepth'].get(str(item),.14)
                pos = shift(start, yaw, 0., span * delta if source == 'air' else 0., -depth)
            heading = direction(pos,aims[i]) if aims is not None else yaw + delta * span
            vector = (math.sin(heading) * speed, 0., math.cos(heading) * speed)
            trail = dict(paramsID=item,pos=pos,dir=vector,ownerID=owner,salvoID=self.volley,skinID=0)
            seconds = travel
            shore = None
            expiry = None
            precise = coast is not None and -1.<=pos[1]<=0.
            stop_at = report
            if self.terrain is not None:
                end = tuple(p+v*seconds for p,v in zip(pos,vector))
                if precise:
                    shore = coast.contact(pos,end)
                    if shore==pos:
                        # A dry drop still consumes a weapon and an ID. It has
                        # no water trail, contact sweep or end notification.
                        self._next_shot()
                        continue
                elif self.terrain.blocks((pos[0],0.,pos[2]),(end[0],0.,end[2])):
                    shore = self.terrain.clip_water(pos,end)
                if shore is not None:
                    seconds = distance(pos,shore)/speed
                    # Stop physical movement immediately. Only the report waits
                    # for the next replay sample plus one step, bounded by range.
                    stop_at = min(report,(math.ceil(7.*seconds)+1.)/7.) if precise else seconds
                    if precise and stop_at==report:
                        # Expiry wins the notification tie. Keep the shorter
                        # physical sweep so a hull behind land cannot be hit.
                        expiry = end
            published = self.torpedo_visible is None or self.torpedo_visible(owner,item,pos)
            key = self._add(owner, TORPEDO, power, 0., pos, now + stop_at,
                            source, True, vector=vector, born=now, armed=now + arming,
                            item=item,trail=trail,published=published,shore=shore,travel_until=now+seconds,
                            air_coast=precise and shore is not None,air_expiry=expiry,**rules)
            trail['shotID'] = key
            if published:
                trails.append(trail)
        return packets(self.w, trails=trails)

    def drops(self, now, owner, points, delay, power, item, interval=.01):
        # Squadron.updateBombing takes points off the end of the list.
        if owner==PLAYER:
            self.shots['bomb'] += len(points)
        for i,point in enumerate(reversed(points)):
            origin = (point[0],point[1]+35.,point[2])
            height = self.terrain.height(point[0],point[2]) if self.terrain else -1.
            land = (point[0],height,point[2]) if height>=max(0.,point[1]) else None
            self._add(owner, BOMB, power, 5.5, point, now + .01 + delay + i*interval, 'air',
                      item=item,origin=origin,land=land)

    def _shell_contact(self,event,now,other,segment):
        if not segment:
            return None
        flight = event['flight']
        lo,hi = segment
        born = event['born']
        previous,start,yaw = self._poses.get(other.identity,(born,other.position,other.yaw))
        position = other.position
        collider = getattr(other,'collider',None)
        armor = getattr(other,'armor',None)
        radius = armor.radius if armor else getattr(collider,'radius',0.)
        if not radius:
            return None
        # Project the swept bounding circle onto the trajectory. It can
        # discard distant candidates, never award damage or a ribbon.
        x,z = position[0]-flight.origin[0],position[2]-flight.origin[2]
        margin = radius+distance(start,position)
        # Very short visual paths have a minimum timing distance of 0.5,
        # so their horizontal direction is not necessarily a unit vector.
        if flight.length>.5:
            along = x*flight.dx+z*flight.dz
            if along+margin<lo or along-margin>hi or abs(x*flight.dz-z*flight.dx)>margin:
                return None
            lo,hi = max(lo,along-margin),min(hi,along+margin)
        if lo>=hi:
            return None
        if armor is None:
            if not collider.armor:
                return None
            from arena_armor import HullArmor
            armor = other.armor = HullArmor(collider.armor)
        turn = (other.yaw-yaw+math.pi)%(2.*math.pi)-math.pi
        def pose(seconds):
            if previous>=now or start==position and not turn:
                return position,other.yaw
            f = min(1.,max(0.,(born+seconds-previous)/(now-previous)))
            return tuple(a+(b-a)*f for a,b in zip(start,position)),yaw+turn*f
        ammo = event.get('boosted') or CATALOG['shells'].get(str(event.get('item')))
        if self.armored and not ammo:
            return None
        interior = self.armored and ammo['ammoType']=='AP'
        entry = armor.flight_contact(flight,lo,hi,pose,interior)
        if entry is None:
            return None
        travel,crossings = entry
        point = crossings[0]['point']
        if not self.armored:
            return point,True,event['power'],None
        speed = (flight.trajectory.at_distance(travel).speed if flight.trajectory else
                 ammo['bulletSpeed']*math.exp(-flight.drag*travel*BALLISTIC_METRES_PER_UNIT))
        return self._score_armor(event,other,ammo,crossings,speed)

    def _score_armor(self,event,other,ammunition,crossings,speed):
        from arena_armor import shell_result
        plate = next((hit for hit in crossings if hit['plate']>0.),None)
        if plate is None:
            return None
        result = shell_result(ammunition,crossings,speed,(event['shot']*.61803398875)%1.,
                              bomb=event['kind']==BOMB,sections=other.armor.sections,
                              factor=self.damage_factors.get(event['owner'],1.))
        result.update(owner=event['owner'],target=other.identity,item=event['item'],
                      speed=speed,source=event['source'],weapon=event['kind'])
        return plate['point'],result['kind']!='miss',result['damage'],result

    def _contact(self,event,now,other,segment=None):
        point,result,power = event['point'],None,event['power']
        kind = event['kind']
        if ('ignore_classes' in event and
                getattr(getattr(other,'collider',None),'species',None) in event['ignore_classes']):
            return None
        if kind in (MAIN,SECONDARY):
            contact = self._shell_contact(event,now,other,segment)
            if contact is None:
                return None
            point,inside,power,result = contact
        else:
            bomb_item = CATALOG['bombs'].get(str(event.get('item'))) if kind==BOMB else None
            trace_bomb = kind==BOMB and (self.armored or bomb_item and bomb_item['ammoType']=='AP')
            armor = getattr(other,'armor',None)
            if armor is None and (kind==TORPEDO or trace_bomb) and getattr(getattr(other,'collider',None),'radius',0.):
                from arena_armor import HullArmor
                armor = other.armor = HullArmor(other.collider.armor)
            if 'vector' in event:
                # The first pass starts at launch, never at a pre-launch
                # ship position. All later sweeps share the last frame.
                pose = self._poses.get(other.identity) if 'checked' in event else None
                contact = _passage(event,now,other,armor,pose)
                if contact is None:
                    return None
                point,when,region = contact
                inside = when>=event['armed']
                flood_chance = getattr(other,'flood_chance',None)
                if inside and armor is not None and flood_chance is not None:
                    power = armor.torpedo_damage(power,region,flood_chance)
            elif trace_bomb:
                if not armor or not bomb_item:
                    return None
                end = (point[0],point[1]-35.,point[2])
                crossings = armor.trace(event['origin'],end,other.position,other.yaw)
                contact = self._score_armor(event,other,bomb_item,crossings,bomb_item['bulletSpeed'])
                if contact is None:
                    return None
                point,inside,power,result = contact
            else:
                x,z = _local(point,other.position,other.yaw,event['radius'])
                inside = x*x+z*z<=1.
        if result is None and inside and power and event['owner'] in self.damage_factors:
            power = int(round(power*self.damage_factors[event['owner']]))
        return point,inside,power,result

    def recoverable(self,owner,target,kind,source,amount):
        """One entry per score batch, even when its shells hit different parts."""
        batch = self.recovery.pop((owner,target,kind,source),None)
        if batch:
            points,budget = batch
            return int(budget*min(amount,points)/points+1.e-7)

    def has_armor_feedback(self,kind):
        return (self.armored and kind in (MAIN,SECONDARY,BOMB) or
                kind==BOMB and any(c.get('weapon')==BOMB and c['owner']==PLAYER for c in self.armor_contacts))

    def resolve(self, now, player, enemy, health=None):
        return self._resolve(now,lambda event:[enemy if event['owner']==PLAYER else player],False,(player,enemy),health)

    def resolve_many(self,now,actors,health=None):
        """Resolve each projectile against its first living hostile collider.

        Drivers expose identity/team/hp. Damage keys and impact records include
        the struck identity; selecting a different ship cannot redirect damage.
        """
        actors = dict((actor.identity,actor) for actor in actors)
        opponents = {}
        def targets(event):
            owner = actors.get(event['owner'])
            if owner is None:
                return ()
            if owner.team not in opponents:
                opponents[owner.team] = [a for a in actors.itervalues() if a.hp>0 and a.team!=owner.team]
            return opponents[owner.team]
        return self._resolve(now,targets,True,actors.values(),health)

    def _swept_bounds(self,candidates):
        # Rotation cannot extend a hull outside its bounding circle. Enclose
        # the entire translation since the last sample, including fast turns.
        bounds = []
        for other in candidates:
            body = getattr(other,'armor',None) or getattr(other,'collider',None)
            # Include point fixtures and the edge tolerance of the final
            # mesh test. These bounds are only used to rule out misses.
            radius = getattr(body,'radius',0.)+1.e-5
            x,_,z = other.position
            old = self._poses.get(other.identity)
            a,_,b = old[1] if old else other.position
            bounds.append((min(x,a)-radius,max(x,a)+radius,min(z,b)-radius,max(z,b)+radius,other))
        return bounds

    def _resolve(self,now,targets,many,actors,health):
        self.impacts = []
        self.armor_contacts = []
        self.recovery = {}
        self.hit_order = {}
        waiting, trails, stops, effects, landed = [], [], [], [], []
        bounds = {}
        for event in self.pending:
            deadline = event.get('land_at') or event['at']
            segment = None
            if 'flight' in event:
                lo = event.get('swept',0.)
                hi = event['limit'] if now>=deadline else event['flight'].distance(now-event['born'])
                if hi<=lo and now<deadline:
                    waiting.append(event)
                    continue
                segment = lo,hi
                event['swept'] = hi
            elif 'vector' not in event and now<deadline:
                waiting.append(event)
                continue
            if ('trail' in event and not event['published'] and now<event['at'] and
                    (not event.get('air_coast') or now<event['travel_until'])):
                point = tuple(p+v*(min(now,event['travel_until'])-event['born']) for p,v in zip(event['point'],event['vector']))
                if self.torpedo_visible(event['owner'],event['item'],point):
                    trails.append(dict(event['trail'],pos=point))
                    event['published'] = True
            contacts = []
            land = event.get('land')
            origin = event.get('origin',event['point'])
            candidates = targets(event)
            nearby = candidates
            if many and (segment or 'vector' in event) and candidates:
                # The same team shares its candidate list for the whole tick.
                team = candidates[0].team
                if team not in bounds:
                    bounds[team] = self._swept_bounds(candidates)
                if segment:
                    flight = event['flight']
                    x,_,z = flight.origin
                    dx,dz = flight.dx,flight.dz
                else:
                    # Include the whole trail segment, even if a delayed
                    # frame covers a long crossing or runs past its shore.
                    x,_,z = event['point']
                    dx,_,dz = event['vector']
                    lo = event.get('checked',event['born'])-event['born']
                    hi = min(now,event.get('travel_until',event['at']))-event['born']
                x0,x1 = x+lo*dx,x+hi*dx
                z0,z1 = z+lo*dz,z+hi*dz
                if x1<x0:x0,x1 = x1,x0
                if z1<z0:z0,z1 = z1,z0
                nearby = [s for west,east,south,north,s in bounds[team]
                          if west<=x1 and east>=x0 and south<=z1 and north>=z0]
            for other in nearby:
                contact = self._contact(event,now,other,segment)
                if contact is not None and (contact[1] or 'vector' in event):
                    hit = contact[0]
                    if land is not None:
                        before_land = hit[1]>land[1] if event['kind']==BOMB else distance(origin,hit)<distance(origin,land)
                        if not before_land:
                            continue
                    contacts.append((distance(origin,hit),other.identity,contact))
            if 'vector' in event:
                event['checked'] = min(now,event.get('travel_until',event['at']))
            if contacts:
                travel,identity,(point,inside,power,result) = min(contacts,key=lambda item:item[:2])
            elif now<deadline:
                waiting.append(event)
                continue
            else:
                land = event.get('land') or event.get('shore')
                point,inside,power,result = land or event['point'],False,0,None
                if 'vector' in event and land is None:
                    point = tuple(p+v*(event.get('travel_until',event['at'])-event['born']) for p,v in zip(point,event['vector']))
            # Potential damage is a separate statistic at the actual stop.
            if (self.track_potential and event['owner']!=PLAYER and event['kind'] in (MAIN,SECONDARY)
                    and (inside or not land) and any(other.identity==PLAYER and
                    distance(point,other.position)<=700./BALLISTIC_METRES_PER_UNIT for other in candidates)):
                item = CATALOG['shells'].get(str(event.get('item')),{})
                self.potential += item.get('alphaDamage',event['power'])
            if inside:
                when = event['at']
                if 'flight' in event:
                    flight = event['flight']
                    along = travel/max(1.e-9,math.hypot(flight.dx,flight.dz))
                    when = event['born']+flight.seconds(min(along,flight.length))
                elif 'vector' in event:
                    vx,_,vz = event['vector']
                    when = event['born']+travel/max(1.e-9,math.hypot(vx,vz))
                landed.append((when,identity,event,power,result))
                material = HIT_ENTITY
            elif contacts:
                # An unarmed contact stops quietly, even on a route to land.
                material = NO_HIT
            elif land is not None:
                material = HIT_GROUND
                if 'vector' in event and not event.get('air_coast'):
                    point = (point[0],0.,point[2])
            elif 'flight' in event and point[1]>1.e-6:
                # A range-limited elevated miss has no surface contact.
                material = NO_HIT
            else:
                material = HIT_WATER
            if event['graphic'] and event.get('published',True):
                hit_type = material << 2
                if event['kind']==TORPEDO and event['source']=='air' and not inside:
                    if contacts:
                        hit_type = (HIT_ENTITY << 2) | 1
                    elif event.get('air_expiry') is not None:
                        point,hit_type = event['air_expiry'],NO_HIT
                    elif land is None:
                        hit_type = NO_HIT
                    elif event.get('air_coast') and deadline<event['armed']:
                        hit_type = (HIT_GROUND << 2) | 1
                stops.append(dict(pos=point, ownerID=event['owner'], shotID=event['shot'],
                                  hitType=hit_type))
            elif not event['graphic'] and event.get('item'):
                effects.append(dict(pos=point, paramsID=event['item'], hitType=material))
        self.pending = waiting
        self._poses = dict((a.identity,(now,tuple(a.position),a.yaw)) for a in actors)
        hits = self._settle_contacts(landed,many,health)
        return packets(self.w, trails=trails, stops=stops, effects=effects), hits

    def _settle_contacts(self,landed,many,health):
        """Order actual arrivals within this frame, before spending location HP.

        A later contact can still show the stop effect. It cannot spend a
        dead ship's pools, start a fire or award a second lethal ribbon.
        """
        from arena_armor import commit_damage
        hits = {}
        available = dict(health) if health is not None else None
        landed.sort(key=lambda row:row[0])
        for index,(_,identity,event,power,result) in enumerate(landed):
            if available is not None and available[identity]<=0:
                continue
            owner,kind,source = event['owner'],event['kind'],event['source']
            batch = owner,identity,kind,source
            if result:
                power = commit_damage(result,self.section_hp.setdefault(identity,{}))
            if available is not None:
                power = min(available[identity],power)
                available[identity] -= power
            if result:
                result['damage'] = power
                if power and 'heal' in result:
                    points,budget = self.recovery.get(batch,(0,0.))
                    self.recovery[batch] = points+power,budget+power*result['heal']
                self.armor_contacts.append(result)
            record = owner,event.get('item',0)
            self.impacts.append(record+(identity,) if many else record)
            if power:
                key = batch if many else (owner,kind,source)
                damage,number = hits.get(key,(0,0))
                hits[key] = damage+power,number+1
                self.hit_order[key] = index
        return hits
