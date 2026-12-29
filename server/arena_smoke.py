"""Match-local smoke puffs and their 1219756 entity frames."""
import struct

from arena_codec import message, select


PUFF_INTERVAL = 5.  # Local approximation of server-side emission cadence.
FINAL_PUFF_LIMIT = 12
NO_ALIAS = 255
FIRST_SMOKE_ENTITY = 100000


class SmokePuff(object):
    def __init__(self, identity, position, spec, emitted):
        self.identity = identity
        self.position = position
        self.radius = spec['radius']
        self.height = spec['height']
        self.starts = emitted + spec['startDelayTime']
        self.ends = self.starts + spec['lifeTime']
        self.spawn_effect = spec['spawnPointEffect']
        self.live_effect = spec['livePointEffect']
        self.shown = False
        self.activated = False

    def active(self, now):
        return self.starts <= now < self.ends

    def intersects(self, start, end):
        # Clip the sightline to the puff's vertical interval before finding
        # the closest horizontal point on it. Aircraft can see over smoke.
        x, y, z = start
        dx, dy, dz = end[0]-x, end[1]-y, end[2]-z
        base = self.position[1]
        if dy:
            times = sorted(((base-y)/float(dy), (base+self.height-y)/float(dy)))
            first, last = max(0., times[0]), min(1., times[1])
            if first > last:
                return False
        elif base <= y <= base+self.height:
            first, last = 0., 1.
        else:
            return False
        x, z = x-self.position[0], z-self.position[2]
        length_squared = dx*dx+dz*dz
        nearest = min(last, max(first, -(x*dx+z*dz)/float(length_squared))) if length_squared else first
        return (x+dx*nearest)**2+(z+dz*nearest)**2 <= self.radius**2

    def frames(self, wire, now):
        if now >= self.ends:
            # BigWorld LeaveAoI is Variable16 plus EntityID and zero or more
            # EventNumbers. A smoke puff uses no alias and no cached events.
            return [message(18, struct.pack('<I', self.identity))] if self.shown else []
        if not self.shown:
            self.shown = True
            self.activated = self.active(now)
            x, _, z = self.position
            props = dict(points=[(x, z)], radius=self.radius, height=self.height,
                         bcRadius=self.radius, activePointIndex=int(self.activated),
                         spawnPointEffect=self.spawn_effect, livePointEffect=self.live_effect)
            return wire.entity('SmokeScreen', self.identity, NO_ALIAS, self.position, 0., props)
        if not self.activated and self.active(now):
            self.activated = True
            return [select(self.identity), wire.property('SmokeScreen','activePointIndex',1), select()]
        return []


class SmokeGenerator(object):
    def __init__(self, now, position, spec):
        self.spec = dict(spec)
        self.next = now + spec.get('activationDelay', 0.)
        self.ends = now + spec['workTime']
        self.position = tuple(position)
        self.at = now
        self.emitted = 0

    def schedule(self, now, position):
        while self.next <= min(now, self.ends):
            at = self.next
            elapsed = now-self.at
            fraction = (at-self.at)/float(elapsed) if elapsed else 0.
            point = tuple(a+(b-a)*fraction for a,b in zip(self.position,position))
            self.emitted += 1
            self.next += PUFF_INTERVAL
            # A short cycle still emits a final puff when it ends between
            # regular emission times. Long screens are already established.
            if at < self.ends < self.next and self.emitted <= FINAL_PUFF_LIMIT:
                self.next = self.ends
            yield at, point
        self.position, self.at = tuple(position), now


class SmokeField(object):
    """Begin an emission, then advance it using a mapping of living ship IDs to positions."""
    def __init__(self, wire=None):
        self.wire = wire
        self.clock = 0.
        self.generators = {}
        self.puffs = []
        self.next_identity = FIRST_SMOKE_ENTITY

    def start(self, owner, now, position, spec):
        if owner in self.generators:
            return False
        self.generators[owner] = SmokeGenerator(now, position, spec)
        return True

    def tick(self, now, live_positions):
        self.clock = now
        for owner, generator in sorted(self.generators.items()):
            if owner in live_positions:
                for at, position in generator.schedule(now, live_positions[owner]):
                    self.puffs.append(SmokePuff(self.next_identity, position, generator.spec, at))
                    self.next_identity += 1
            if now >= generator.ends or owner not in live_positions:
                del self.generators[owner]
        out = []
        if self.wire is not None:
            for puff in self.puffs:
                out += puff.frames(self.wire, now)
        self.puffs = [puff for puff in self.puffs if now < puff.ends]
        return out

    def contains(self, position):
        return self.blocks(position, position)

    def remaining(self, position):
        """Return the longest remaining lifetime of active puffs at this point."""
        return max([puff.ends-self.clock for puff in self.puffs
                    if puff.active(self.clock) and puff.intersects(position, position)] or [0.])

    def blocks(self, start, end):
        # Most sightlines pass nowhere near a puff. The horizontal bounds
        # reject those before the exact intersection. The margin keeps rounding
        # from rejecting a point exactly on the edge.
        x0, x1 = (start[0], end[0]) if start[0] < end[0] else (end[0], start[0])
        z0, z1 = (start[2], end[2]) if start[2] < end[2] else (end[2], start[2])
        for puff in self.puffs:
            x, _, z = puff.position
            r = puff.radius+.001
            if (x0-r <= x <= x1+r and z0-r <= z <= z1+r and
                    puff.active(self.clock) and puff.intersects(start, end)):
                return True
        return False
