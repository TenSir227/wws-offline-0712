# coding: utf-8
"""Target, ammunition and survival choices for the computer ships.

Distances are world units (30 m), times are battle seconds. Every ship decides only
from contacts its own team has spotted. The numbers below are meant to be tuned.
"""
from __future__ import unicode_literals
import math
import random

from arena_ballistics import solve_shell
from arena_codec import select
from arena_effects import CATALOG, SCALE, PLAYER, direction, distance, shift
from arena_consumables import SMOKE, SONAR

# reaction: delay before the first salvo at a new target. error: aim error as a share
# of the range. torpedo: delay between spotting a torpedo and turning. damage: factor
# on the direct hits of enemy ships only. Allies always play at DEFAULT_LEVEL.
LEVELS = (
    dict(label='简单', reaction=4.0, error=.024, torpedo=4.0, damage=.7),
    dict(label='标准', reaction=2.0, error=.011, torpedo=2.0, damage=1.),
    dict(label='困难', reaction=.8, error=.005, torpedo=1.0, damage=1.15),
)
DEFAULT_LEVEL = 2

HOLD_TARGET = 8.          # keep a new target this long unless an island blocks the shot
REVIEW_TARGET = 3.        # then compare it with the others this often
FLICKER = 1.              # wait this long for a target that just went out of view
LOSE_TARGET = 5.          # with nothing else in view, a target unseen for longer is acquired anew
KEEP_CURRENT = .35        # a rival has to score better by this much
LOW_HP_WEIGHT = .8        # 0 picks the nearest ship, higher prefers damaged ones
BLOCKED_COST = 3.         # an island in the line of fire, worse than any open target in range
BLOCKED_SECONDS = 10.     # remember a shot that was held back for that reason
AP_START, AP_STOP = .64, .5   # sine of the angle to the target's keel
HEAVY_GUN = .18           # smallest calibre in metres that fires AP at battleships

DODGE_SECONDS = 12.
DODGE_MARGIN = 2.5
RETREAT_HP = .28
RETREAT_SECONDS = 50.
RETREAT_REST = 70.
SMOKE_ENEMY_RANGE = 400.  # 12 km
SMOKE_LOST_HP = .12       # share of full HP lost within SMOKE_WINDOW
SMOKE_WINDOW = 10.


def line_of_fire(effects, position, aim, ammunition):
    """Whether a shell on its real arc reaches the aim point without meeting land."""
    if effects.terrain is None:
        return True
    start = position[0], 1.3, position[2]
    open_box = getattr(effects.terrain, '_open_box', None)
    if open_box and open_box(start[0], start[2], aim[0], aim[2], 0.):
        return True
    length = distance(start, aim)
    arc = solve_shell(ammunition, length, start[1], aim[1])
    return arc is not None and effects._shell_landfall(start, aim, length, arc.pitch, arc) is None


def _pass_distance(before, after, half_length):
    """Closest approach of a torpedo to the keel line, in ship-relative coordinates.

    The torpedo moves straight between the two points. The keel lies on x = 0.
    """
    (x0, z0), (x1, z1) = before, after
    dx, dz = x1 - x0, z1 - z0
    if x0 * x1 < 0. and abs(z0 - x0 * dz / dx) <= half_length:
        return 0.
    best = min(math.hypot(x, max(0., abs(z) - half_length)) for x, z in (before, after))
    length = dx * dx + dz * dz
    if length:
        for end in (-half_length, half_length):
            f = max(0., min(1., ((end - z0) * dz - x0 * dx) / length))
            best = min(best, math.hypot(x0 + dx * f, z0 + dz * f - end))
    return best


class Tactics(object):
    def __init__(self, identity, level=DEFAULT_LEVEL):
        self.level = LEVELS[level - 1]
        self.rng = random.Random(identity)
        self.target = None
        self.review = self.engage = self.seen = 0.
        self.masked = None, 0.        # target behind an island, until when
        self.kind = 'HE'
        self.pace = None              # ammunition, range, flight seconds per unit of range
        self.error = self._error()
        self.torpedoes = {}
        self.next_look = self.dodge_until = 0.
        self.dodge_order = 0., 0.
        self.retreat_until = self.retreat_ready = 0.
        self.threat = None
        self.smoke_left = None
        self.smoke_ready = self.smoke_until = 0.
        self.hp, self.hits = None, []     # recent (time, lost HP)

    def _error(self):
        return self.rng.gauss(0., 1.), self.rng.gauss(0., 1.)

    # ---- gunnery ----
    def choose(self, duel, state, known):
        """Prefer close and damaged ships that can be hit. Changing target costs time."""
        now = duel.clock
        current = next((s for s in known if s.identity == self.target), None)
        if now - self.seen > LOSE_TARGET:
            self.target = current = None
        elif current:
            self.seen = now
        elif self.target and now - self.seen < FLICKER and duel.fleet.ships[self.target].hp > 0:
            return None
        if not known or current and now < self.review:
            return current
        guns = state.ship['guns']
        reach = guns['distance'] if guns else 400.
        focus = [s.tactics.target for s in duel.fleet.living(state.team) if s.tactics and s is not state]

        def cost(ship):
            gap = distance(state.position, ship.position)
            value = gap / reach + LOW_HP_WEIGHT * ship.hp / float(ship.full)
            value -= .08 * min(3, focus.count(ship.identity))
            if gap > reach:
                value += 1.
            elif guns and ((ship.identity == self.masked[0] and now < self.masked[1]) or not line_of_fire(
                    duel.effects, state.position, ship.position, self.shell(guns, self.pick(state, ship, guns)))):
                value += BLOCKED_COST
            return value - KEEP_CURRENT if ship is current else value
        best = min(known, key=lambda ship: (cost(ship), ship.identity))
        self.review = now + REVIEW_TARGET
        if best is not current:
            self.target = best.identity
            self.review = now + HOLD_TARGET
            self.engage = now + self.level['reaction']
            self.seen = now
        return best

    @staticmethod
    def shell(guns, ammo):
        return CATALOG['shells'].get(str(guns['ammo'][ammo][0]))

    def pick(self, state, target, guns):
        """AP into a broadside, HE at angled ships and at everything too thin for AP."""
        kinds = guns['ammoTypes']
        if 'AP' not in kinds or 'HE' not in kinds:
            return 0
        species = target.ship['species']
        calibre = (self.shell(guns, kinds.index('AP')) or {}).get('bulletDiametr', 0.)
        side = abs(math.sin(direction(state.position, target.position) - target.yaw))
        fits = (species != 'Destroyer' and state.ship['species'] != 'Destroyer' and
                (species != 'Battleship' or calibre >= HEAVY_GUN))
        return kinds.index('AP' if fits and side >= (AP_STOP if self.kind == 'AP' else AP_START) else 'HE')

    def ammo(self, state, target, guns):
        index = self.pick(state, target, guns)
        self.kind = guns['ammoTypes'][index]
        return index

    def aim(self, state, target, guns, ammo, gap):
        """Lead by the real flight time, then miss by an error that is redrawn per salvo."""
        if self.pace is None or self.pace[0] != ammo or abs(gap - self.pace[1]) > .02 * gap:
            arc = solve_shell(self.shell(guns, ammo), max(1., gap), 1.3, 0.)
            self.pace = ammo, gap, arc.seconds / max(1., gap) if arc else 30. / (guns['ammo'][ammo][1] * 2.75)
        point = target.projected(gap * self.pace[2])
        size = self.level['error'] * gap
        return shift(point, direction(state.position, point), 1.5 * size * self.error[1], size * self.error[0])

    def fired(self):
        self.error = self._error()

    def blocked(self, now):
        self.masked = self.target, now + BLOCKED_SECONDS
        self.review = min(self.review, now + 2.)

    # ---- survival ----
    def dodge(self, duel, state):
        """Turn away from torpedoes the team has seen for longer than the reaction time."""
        now, driver = duel.clock, state.driver
        if now >= self.next_look:
            self.next_look = now + .5
            seen = duel.spotted_torpedoes(state.team)
            self.torpedoes = dict((shot, self.torpedoes.get(shot, now)) for shot in seen)
            threats = []
            for shot, (x, z, vx, vz, left) in seen.items():
                dx, dz = x - state.position[0], z - state.position[2]
                if (now - self.torpedoes[shot] >= self.level['torpedo'] and
                        math.hypot(dx, dz) < 140. and dx * vx + dz * vz < 0.):
                    threats.append((x, z, vx, vz, left))
            if threats:
                keep = self._clearance(state, threats, driver.steer, driver.throttle)
                if keep < DODGE_MARGIN:
                    options = [(self._clearance(state, threats, steer, power), steer, power)
                               for steer, power in ((1., 1.), (-1., 1.), (0., 1.), (1., .25), (-1., .25), (0., -.4))]
                    best = max(options)
                    if best[0] > keep:
                        self.dodge_order, self.dodge_until = best[1:], now + 1.
        if now < self.dodge_until:
            driver.steer, driver.throttle = self.dodge_order
            return True
        return False

    @staticmethod
    def _clearance(state, threats, steer, power):
        """Smallest gap to any torpedo if this helm and engine order were kept."""
        d = state.driver
        x, _, z = d.position
        yaw, speed, rudder = d.yaw, d.speed, d.rudder
        half = state.collider.radius
        # The same helm and engine limits as Driver.advance, damage included.
        turn = 2. * d.rudder_factor / d.response
        gain = d.maximum / (18. * d.acceleration[int(power < 0)] * d.engine_delay)
        desired = power * d.maximum * d.instruction_speed * d.power_factor

        def relative(t):
            s, c = math.sin(yaw), math.cos(yaw)
            return [((px + vx * t - x) * c - (pz + vz * t - z) * s,
                     (px + vx * t - x) * s + (pz + vz * t - z) * c) for px, pz, vx, vz, _ in threats]
        before, best = relative(0.), 60.
        last = min(DODGE_SECONDS, max(0., *[threat[4] for threat in threats]))
        for step in range(1, int(math.ceil(last)) + 1):
            helm, way = rudder, speed
            rudder += max(-turn, min(turn, steer - rudder))
            speed += max(-gain, min(gain, desired - speed))
            travel = (way + speed) * .5 * SCALE
            yaw += (helm + rudder) * .5 * travel * 15. / d.turn
            x, z = x + travel * math.sin(yaw), z + travel * math.cos(yaw)
            point = x, 0., z
            if d.clamp_to_map(point) != point or d.terrain and not d.terrain.water(point, d.shore_clearance):
                return -1.
            after = relative(float(step))
            for a, b, threat in zip(before, after, threats):
                # A torpedo that runs out of range or meets land first is no threat.
                part = min(1., threat[4] - step + 1.)
                if part > 0.:
                    end = a[0] + (b[0] - a[0]) * part, a[1] + (b[1] - a[1]) * part
                    best = min(best, _pass_distance(a, end, half))
            before = after
        return best

    def retreat(self, duel, state, known):
        """A point away from the enemy for a badly damaged ship, or None to fight on."""
        now, health = duel.clock, state.hp / float(state.full)
        if known:
            self.threat = (sum(s.position[0] for s in known) / len(known), 0.,
                           sum(s.position[2] for s in known) / len(known))
        if now < self.retreat_until:
            if health > .5:
                self.retreat_until = 0.
        elif (known and health < RETREAT_HP and now >= self.retreat_ready and
                len(duel.fleet.living(state.team)) > 2 and not self._capturing(duel, state)):
            self.retreat_until = now + RETREAT_SECONDS
            self.retreat_ready = self.retreat_until + RETREAT_REST
        if now >= self.retreat_until or self.threat is None:
            return None
        return shift(state.position, direction(self.threat, state.position), 120.)

    @staticmethod
    def _capturing(duel, state):
        objectives = getattr(duel, 'objectives', None)
        return bool(objectives) and any(zone.contributions.get(state.identity) and zone.progress > .4
                                        for zone in objectives.zones)

    def smoke(self, duel, state, known):
        """A destroyer that is seen and under fire covers itself and slows down inside."""
        now = duel.clock
        if self.hp is not None and state.hp < self.hp:
            self.hits.append((now, self.hp - state.hp))
        self.hp = state.hp
        self.hits = [row for row in self.hits if now - row[0] <= SMOKE_WINDOW]
        lost = sum(row[1] for row in self.hits)
        spec = state.ship['consumables'].get(SMOKE)
        if spec and state.ship['species'] == 'Destroyer':
            if self.smoke_left is None:
                self.smoke_left = spec['numConsumables']
            if (self.smoke_left and now >= self.smoke_ready and lost >= SMOKE_LOST_HP * state.full and
                    any(distance(s.position, state.position) < SMOKE_ENEMY_RANGE for s in known) and
                    duel.sight.is_spotted(1 - state.team, state) and
                    duel.smoke.start(state.identity, now, state.position, spec)):
                self.smoke_left -= self.smoke_left > 0
                self.smoke_ready = now + spec['workTime'] + spec['reloadTime']
                self.smoke_until = now + spec['workTime'] + 15.
                return [select(state.identity),
                        duel.w.method('Vehicle', 'consumableUsed', [SMOKE, float(spec['workTime'])]), select()]
        if now < self.smoke_until and now >= self.retreat_until and state.driver.throttle > 0.:
            state.driver.throttle = min(state.driver.throttle, .2)
        return []


def spotted_torpedoes(duel, team):
    """Position, velocity and seconds left of every hostile torpedo this team can see."""
    result = {}
    ships = duel.fleet.living(team)
    hydro = 0. if team else duel.consumables.ship_search_range(SONAR, field='distTorpedo')
    for event in duel.effects.pending:
        if 'vector' not in event or duel.fleet.ships[event['owner']].team == team:
            continue
        vx, _, vz = event['vector']
        age = duel.clock - event['born']
        x, z = event['point'][0] + vx * age, event['point'][2] + vz * age
        reach = CATALOG['torpedoVisibility'].get(str(event.get('item')), 1.) * 33.3333
        if any(math.hypot(s.position[0] - x, s.position[2] - z) <=
               max(reach * s.driver.observation[0], hydro if s.identity == PLAYER else 0.) for s in ships):
            result[event['shot']] = x, z, vx, vz, event['at'] - duel.clock
    return result


def levels(ships, enemy_level):
    """Tactics per computer ship: the chosen level for enemies, the default for allies."""
    return dict((s.identity, Tactics(s.identity, enemy_level if s.team else DEFAULT_LEVEL))
                for s in ships if s.identity != PLAYER)
