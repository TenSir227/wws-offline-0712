"""Artillery trajectories in the 1219756 client's distance and time units."""
from bisect import bisect_left, bisect_right
from collections import OrderedDict, namedtuple
import math


try:
    xrange
except NameError:  # Python 3, for standalone math tests
    xrange = range


METRES_PER_UNIT = 30.
FLIGHT_TIME_SCALE = 2.61
NATIVE_TIME_SCALE = 2.75
NATIVE_TRACER_START_DELAY = .25
FLATTEN = .1
GRAVITY = 9.8
WATER_DENSITY = 1000.
# The elevation solver accepts .04 physical metres of residual at the target,
# which is about .002 visual height units at the sea surface.
WATER_RESIDUAL = .002
SEA_LEVEL_DENSITY = 101325. * .0289644 / (8.31447 * 288.15)
TEMPERATURE_LAPSE = .0065 / 288.15
DENSITY_EXPONENT = GRAVITY * .0289644 / (8.31447 * .0065) - 1.
MAX_ELEVATION = .72

FlightSample = namedtuple('FlightSample', 'distance height seconds slope speed')
_elevation_cache = OrderedDict()


def _physical_height(height):
    return METRES_PER_UNIT * math.copysign(math.expm1(FLATTEN * abs(height)) / FLATTEN, height)


def _visual_height(height):
    world_height = height / METRES_PER_UNIT
    return math.copysign(math.log1p(FLATTEN * abs(world_height)) / FLATTEN, world_height)


def _integrate(speed, coefficient, pitch, height, distance, points=None):
    first = (0.,height,0.,speed*math.cos(pitch),speed*math.sin(pitch))
    if points is not None:
        points.append(first)
    return _advance(first,coefficient,distance,points)


def _advance(first,coefficient,distance,points,to_water=False):
    """Use the native adaptive Euler step with ISA drag in the firing plane."""
    x,y,elapsed,vx,vy = first
    for _ in xrange(1024):
        scaled_height = max(0., y) * .00065
        step = .8125 if scaled_height >= .8125 else min(.8125, max(.1001, math.exp(scaled_height) * scaled_height))
        drag = coefficient * max(.1, 1. - TEMPERATURE_LAPSE * y)**DENSITY_EXPONENT * math.hypot(vx, vy)
        remaining = distance - x
        reached_target = vx * step >= remaining
        if reached_target:
            step = remaining / vx
        at_water = to_water and vy<0. and y+vy*step<=0.
        if at_water:
            step = -y/vy
            reached_target = False
        x += vx * step
        y += vy * step
        elapsed += step
        vx -= drag * vx * step
        vy -= (drag * vy + GRAVITY) * step
        if at_water:
            y = 0.
        if points is not None:
            points.append((distance if reached_target else x, y, elapsed, vx, vy))
        if reached_target or at_water:
            return y, elapsed
        if vx < 1.:
            break
    return None


class ShellTrajectory(object):
    def __init__(self, pitch, points):
        self.pitch = pitch
        self._points = points
        self._distances = tuple(point[0] for point in points)
        self._times = tuple(point[2] for point in points)
        self.seconds = self._times[-1] / FLIGHT_TIME_SCALE

    def _sample(self, value, axis):
        value = max(axis[0], min(axis[-1], value))
        end = max(1, bisect_left(axis, value))
        start = end - 1
        fraction = (value - axis[start]) / (axis[end] - axis[start])
        x, y, elapsed, vx, vy = (a + (b - a) * fraction for a, b in zip(self._points[start], self._points[end]))
        height = _visual_height(y)
        slope = vy / (vx * (1. + FLATTEN * abs(y / METRES_PER_UNIT)))
        return FlightSample(x / METRES_PER_UNIT, height, elapsed / FLIGHT_TIME_SCALE, slope, math.hypot(vx, vy))

    def _component(self, value, axis, column):
        # The sweep and terrain probes need just one coordinate. Keep the
        # interpolation order identical to _sample, including the endpoints.
        value = max(axis[0], min(axis[-1], value))
        end = max(1, bisect_left(axis, value))
        start = end - 1
        fraction = (value - axis[start]) / (axis[end] - axis[start])
        a = self._points[start][column]
        return a + (self._points[end][column] - a) * fraction

    def height_at_distance(self, distance):
        return _visual_height(self._component(distance*METRES_PER_UNIT,self._distances,1))

    def seconds_at_distance(self, distance):
        return self._component(distance*METRES_PER_UNIT,self._distances,2)/FLIGHT_TIME_SCALE

    def distance_at_time(self, seconds):
        return self._component(seconds*FLIGHT_TIME_SCALE,self._times,0)/METRES_PER_UNIT

    def at_distance(self, distance):
        return self._sample(distance * METRES_PER_UNIT, self._distances)

    def at_time(self, seconds):
        return self._sample(seconds * FLIGHT_TIME_SCALE, self._times)

    def surface_end(self,ammunition,limit):
        """An elevated mouse aim is a point on the arc, not a water effect.

        Keep every original sample through the aim point. Both the launch
        packet and finite contact sweep use this same extended endpoint.
        """
        x,y = self._points[-1][:2]
        if y<=0. or limit*METRES_PER_UNIT<=x+1.e-6:
            return self
        points = list(self._points)
        _advance(points[-1],_drag(ammunition),limit*METRES_PER_UNIT,points,to_water=True)
        return ShellTrajectory(self.pitch,points)

    def breaks(self, lo, hi):
        """Distances where the piecewise client trajectory changes direction."""
        left = bisect_right(self._distances, lo*METRES_PER_UNIT)
        right = bisect_left(self._distances, hi*METRES_PER_UNIT)
        for i in xrange(left,right):
            yield self._distances[i]/METRES_PER_UNIT


class ShellPath(object):
    """Finite path shared by surface effects and moving hull collisions."""
    def __init__(self,origin,point,length,pitch,trajectory,delay,drag):
        self.origin,self.point,self.length = origin,point,length
        self.trajectory,self.delay,self.drag = trajectory,delay,drag
        self.rise = max(0.,math.tan(pitch))*length
        self.dx = (point[0]-origin[0])/length
        self.dz = (point[2]-origin[2])/length
        self.travel = math.expm1(drag*length*METRES_PER_UNIT) if not trajectory and drag else 0.
        self.sink = None
        self.end = length
        self.end_time = delay

    def submerge(self,ammunition,along,roll=0.):
        """Continue an AP shell below the surface after its first water contact.

        The water arms the fuse: the shell turns toward the horizontal by a
        deflection inside the weapon's refraction interval, slows with the
        water drag coefficient and ends where the fuse detonates.
        """
        if self.sink is not None or ammunition.get('ammoType')!='AP':
            return along
        fuse = ammunition.get('bulletDetonator',0.)
        drag = _water_drag(ammunition)
        if fuse<=0. or drag<=0. or along<=0. or self.at(along)[1]>WATER_RESIDUAL:
            return along
        interval = ammunition.get('waterRefractionReflectDeltaAngleInterval') or (0.,0.)
        step = min(1.,along)
        slope = (self.at(along)[1]-self.at(along-step)[1])/step
        descent = math.atan(max(0.,-slope))
        deflection = math.radians(interval[0]+(interval[1]-interval[0])*roll)
        drop = math.tan(max(0.,descent-deflection))
        speed = self.speed(along,ammunition)
        metres = math.log1p(drag*speed*fuse)/drag*ammunition.get('bulletUnderwaterDistFactor',1.)
        self.sink = dict(along=along,height=self.at(along)[1],drop=drop,speed=speed,drag=drag,
                         time=self.seconds(along))
        self.end = along + metres/METRES_PER_UNIT
        self.end_time = self.seconds(self.end)
        return self.end

    def submerged(self,along):
        """True when this point of the path is below the sea surface."""
        return self.sink is not None and along>self.sink['along']

    def speed(self,along,ammunition=None):
        """Ground speed in metres per second at this distance along the path."""
        sink = self.sink
        if sink is not None and along>sink['along']:
            return sink['speed']*math.exp(-sink['drag']*(along-sink['along'])*METRES_PER_UNIT)
        if self.trajectory:
            return self.trajectory.at_distance(along).speed
        if ammunition is None:
            return None
        return ammunition['bulletSpeed']*math.exp(-self.drag*along*METRES_PER_UNIT)

    def seconds(self,along):
        sink = self.sink
        if sink is not None and along>sink['along']:
            metres = (along-sink['along'])*METRES_PER_UNIT
            return sink['time']+math.expm1(sink['drag']*metres)/(sink['drag']*sink['speed'])/FLIGHT_TIME_SCALE
        if self.trajectory:
            return self.delay*self.trajectory.seconds_at_distance(along)/self.trajectory.seconds
        f = math.expm1(self.drag*along*METRES_PER_UNIT)/self.travel if self.travel else along/self.length
        return self.delay*f

    def distance(self,seconds):
        if seconds<=0.:
            return 0.
        sink = self.sink
        if sink is not None and seconds>sink['time']:
            spent = (seconds-sink['time'])*FLIGHT_TIME_SCALE
            metres = math.log1p(sink['drag']*sink['speed']*spent)/sink['drag']
            return min(self.end,sink['along']+metres/METRES_PER_UNIT)
        if seconds>=self.end_time:
            return self.end
        f = seconds/self.delay
        if self.trajectory:
            return self.trajectory.distance_at_time(f*self.trajectory.seconds)
        if self.travel:
            return math.log1p(f*self.travel)/(self.drag*METRES_PER_UNIT)
        return f*self.length

    def at(self,along):
        sink = self.sink
        if sink is not None and along>sink['along']:
            x,y,z = self.origin
            return x+self.dx*along,sink['height']-sink['drop']*(along-sink['along']),z+self.dz*along
        x,y,z = self.origin
        if self.trajectory:
            y = self.trajectory.height_at_distance(along)
        else:
            f = along/self.length
            y += (self.point[1]-y+self.rise*(1.-f))*f
        return x+self.dx*along,y,z+self.dz*along

    def water(self):
        # The stock solver permits a small endpoint residual. A sea-level
        # target already defines the final water stop in the launch packet.
        if self.point[1]>=0.:
            return None
        lo,hi = 0.,self.length
        for _ in xrange(32):
            mid = (lo+hi)*.5
            if self.at(mid)[1]>0.:
                lo = mid
            else:
                hi = mid
        x,_,z = self.at(hi)
        return hi,(x,0.,z)

    def segments(self,lo,hi):
        if self.trajectory:
            for along in self.trajectory.breaks(lo,hi):
                if lo<along<hi and (self.sink is None or along<self.sink['along']):
                    yield along
        yield hi


def native_time_left(seconds):
    # The stock tracer creates ShotTrajectory a quarter-second after the
    # launch packet. Its remaining time is then advanced at 2.75x.
    return (seconds-NATIVE_TRACER_START_DELAY)*NATIVE_TIME_SCALE


def _drag(ammunition):
    radius = .5 * ammunition['bulletDiametr']
    return .5 * math.pi * radius**2 * ammunition['bulletAirDrag'] * SEA_LEVEL_DENSITY / ammunition['bulletMass']


WATER_FIELDS = ('bulletWaterDrag', 'bulletUnderwaterDistFactor',
                'bulletUnderwaterPenetrationFactor', 'waterRefractionReflectDeltaAngleInterval')


def require_water_fields(shells):
    """Reject AP rows exported before the underwater leg parameters existed."""
    for key in sorted(shells, key=str):
        row = shells[key]
        if row.get('ammoType') != 'AP':
            continue
        lost = [name for name in WATER_FIELDS if name not in row]
        if lost:
            raise ValueError(
                'AP shell %s lacks %s; regenerate server/data/arena_battle.json with '
                'tools/arena_battle_export.py and the supplemental ship package'
                % (key, ', '.join(lost)))


def _water_drag(ammunition):
    # The recorded native sweep in tests/test_arena_sections.py has a 460 mm AP
    # shell entering water 2.49 m short of the Musashi belt make no contact.
    # Water deceleration is taken without the air drag's 1/2, which keeps the
    # fuse travel at 692 m/s at 2.32 m, just inside that recorded gap.
    radius = .5 * ammunition['bulletDiametr']
    return math.pi * radius**2 * ammunition['bulletWaterDrag'] * WATER_DENSITY / ammunition['bulletMass']


def solve_shell(ammunition, distance, shooter_height, target_height):
    """Return the low firing arc for horizontal BigWorld distance and rendered heights."""
    if distance <= 0. or not ammunition or ammunition['bulletSpeed'] <= 0. or ammunition['bulletMass'] <= 0.:
        return None
    speed = ammunition['bulletSpeed']
    drag = _drag(ammunition)
    # The client flattens ballistic heights logarithmically for rendering.
    height = _physical_height(shooter_height)
    target = _physical_height(target_height)
    metres = distance * METRES_PER_UNIT
    direct = math.atan2(target - height, metres)
    if direct >= MAX_ELEVATION:
        return None

    # Share the starting elevation among nearby barrels and successive salvoes.
    key = speed, drag, int(distance / 12.), int(target_height - shooter_height)
    angle = _elevation_cache.pop(key, direct + .05)
    angle = max(direct, min(MAX_ELEVATION, angle))
    low = _integrate(speed, drag, angle, height, metres)
    if low is None:
        return None
    error = low[0] - target
    if abs(error) > .04:
        # The first correction is a geometric estimate of the elevation
        # change needed at the target. Secant then accounts for drag.
        above = max(direct, min(MAX_ELEVATION, angle - error / metres))
        for _ in xrange(12):
            high = _integrate(speed, drag, above, height, metres)
            if high is None:
                return None
            remaining = high[0] - target
            if abs(remaining) <= .04:
                angle = above
                break
            difference = remaining - error
            if abs(difference) < 1.e-8:
                return None
            corrected = max(direct, min(MAX_ELEVATION, above - (above - angle) * remaining / difference))
            angle, above, error = above, corrected, remaining
        else:
            return None

    _elevation_cache[key] = angle
    if len(_elevation_cache) > 256:
        _elevation_cache.popitem(last=False)
    points = []
    _integrate(speed, drag, angle, height, metres, points)
    return ShellTrajectory(angle, points)
