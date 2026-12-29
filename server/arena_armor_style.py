"""Switchable AP settlement strategies (Python 2).

The stock implementation in arena_armor is kept as one strategy so every rule
change can be switched back from the local settings page.
"""
import math

import arena_armor as original_armor
from arena_armor import _ordered_layers, _zone, _compartment, _shares, _location, _inside
from arena_armor import HULL_DECKS
from arena_ballistics import METRES_PER_UNIT

NON_CITADEL = ('Bow', 'St', 'SS', 'SSC', 'Cas', 'OCit')
MAX_BOUNCES = 8


def _bounced(armor, hit, direction):
    """Reflected direction and the crossings after a ricochet.

    The hull mesh is traced from the ricochet point along the mirrored
    flight direction; distances continue the loaded path.
    """
    normal = hit.get('normal')
    origin = hit.get('local')
    if armor is None or direction is None or normal is None or origin is None:
        return None
    along = sum(a * b for a, b in zip(direction, normal))
    mirrored = tuple(d - 2. * along * n for d, n in zip(direction, normal))
    size = math.sqrt(sum(c * c for c in mirrored))
    if size < 1.e-12:
        return None
    mirrored = tuple(c / size for c in mirrored)
    end = tuple(o + c * armor.diameter for o, c in zip(origin, mirrored))
    rows = [dict(row, at=hit['at'] + row['at']) for row in armor.trace(origin, end, (0., 0., 0.), 0.)
            if row['at'] > 1.e-5]
    return mirrored, _ordered_layers(rows)


def _incidence(direction, hit):
    """Angle between the current flight direction and the plate normal."""
    normal = hit.get('normal')
    if direction is None or normal is None:
        return hit['angle']
    cosine = sum(a * b for a, b in zip(direction, normal))
    return math.degrees(math.acos(min(1., abs(cosine))))


def _turned(direction, normal, degrees):
    """Rotate the flight direction toward the plate normal after penetration."""
    if direction is None or normal is None or degrees <= 0.:
        return direction
    along = sum(a * b for a, b in zip(direction, normal))
    if along < 0.:
        normal = tuple(-c for c in normal)
        along = -along
    if along >= 1. - 1.e-12:
        return direction
    step = min(math.radians(degrees), math.acos(along))
    across = [normal[i] - along * direction[i] for i in (0, 1, 2)]
    length = math.sqrt(sum(c * c for c in across))
    if length < 1.e-12:
        return direction
    across = [c / length for c in across]
    cosine, sine = math.cos(step), math.sin(step)
    turned = [direction[i] * cosine + across[i] * sine for i in (0, 1, 2)]
    size = math.sqrt(sum(c * c for c in turned))
    return tuple(c / size for c in turned)


def _burst_compartment(parts, entered, last, location):
    """Compartment of a burst that is geometrically inside the hull.

    The fitted per-compartment boxes can miss a point between panels. Fall
    back to the box that does contain the point, then to the compartment the
    shell last crossed into, neither of which reads a face normal.
    """
    if parts and location:
        for name in NON_CITADEL:
            if name in parts and parts[name]['boxes'] and _inside(parts[name]['boxes'], location):
                return name
    for name in reversed(entered):
        if name != 'Hull':
            return name
    return last


class StockArmor(object):
    """Original local settlement, unchanged."""
    name = 'stock'

    def shell_result(self, shell, crossings, speed, roll=.5, bomb=False, sections=None, factor=1.,
                     armor=None):
        return original_armor.shell_result(shell, crossings, speed, roll, bomb, sections, factor)


class WikiArmor(object):
    """Settlement following the public gunnery rules.

    A fuze is checked independently of the ricochet roll, a ricochet after
    penetration adds another penetration instance and the shell keeps flying
    along the mirrored path (armor mesh required to trace it), and a shell that
    crossed the hull without detonating still settles as an overpenetration.
    """
    name = 'wiki'

    def shell_result(self, shell, crossings, speed, roll=.5, bomb=False, sections=None, factor=1.,
                     armor=None):
        plates = _ordered_layers(crossings)
        if not plates:
            return dict(kind='miss', damage=0)
        parts = sections['parts'] if sections else None
        alpha = shell.get('alphaDamage', 0.) * factor
        first = plates[0]
        ap_limit = 0.
        if sections and not bomb and shell['ammoType'] == 'AP' and shell['bulletDiametr'] >= .28:
            ap_limit = sections['apLimit']

        def outcome(kind, hit, section=None, point=None, total=None):
            result = dict(kind=kind, damage=0, section=section, material=hit['material'],
                          plate=hit['plate'], angle=hit['angle'], surface=first['name'], layer=hit['name'])
            if 'local' in first:
                result['entry'] = tuple(round(v, 5) for v in first['local'])
            if point:
                result['terminal'] = tuple(round(v, 5) for v in point)
            if kind == 'overpenetration':
                result.update(damage=int(alpha * .1 + 1.e-7), heal=1.)
            elif kind in ('penetration', 'citadel') and section:
                shares = _shares(parts, section)
                coeff = sum(weight for name, weight in shares)
                scale = total / coeff if total is not None and coeff > 0 else 1.
                if total is not None:
                    coeff = total
                limit = min(1., ap_limit / coeff) if ap_limit and coeff > 0. else 1.
                result['damage'] = int(alpha * coeff * limit + 1.e-7)
                if parts:
                    result['heal'] = parts[section]['heal']
                    if kind != 'citadel':
                        result['_shares'] = [(name, parts[name]['hp'], alpha * weight * scale * limit)
                                             for name, weight in shares]
            return result

        def combine(pieces):
            if len(pieces) == 1:
                return pieces[0]
            rank = {'citadel': 0, 'penetration': 1, 'overpenetration': 2, 'shatter': 3, 'ricochet': 4}
            primary = sorted(pieces, key=lambda p: (rank.get(p['kind'], 9), -p['damage']))[0]
            result = dict(primary)
            result['damage'] = sum(p['damage'] for p in pieces)
            result['instances'] = [dict(kind=p['kind'], damage=p['damage'], section=p.get('section'))
                                   for p in pieces]
            shares = []
            flat = 0
            for p in pieces:
                if p.get('_shares'):
                    shares.extend(p['_shares'])
                elif p['damage']:
                    flat += p['damage']
            if shares:
                result['_shares'] = shares
            if flat:
                result['_flat'] = flat
            if result['damage']:
                result['heal'] = sum(p['damage'] * p.get('heal', 0.) for p in pieces) / float(result['damage'])
            return result

        if shell['ammoType'] == 'HE':
            zone = _zone(first, parts)
            if shell.get('alphaPiercingHE', 0.) <= first['plate'] or zone is None:
                return outcome('shatter', first)
            if zone == 'Cit' and (parts is None or not first.get('entering', True)):
                zone = 'Cas' if parts is None or 'Cas' in parts else 'Hull'
            kind = 'citadel' if zone == 'Cit' else 'penetration'
            return outcome(kind, first, zone, first.get('local'))

        caliber = shell['bulletDiametr'] * 1000.
        penetration = 1e-7 * shell['bulletKrupp'] * (shell['bulletMass'] * speed * speed) ** .69 * \
            shell['bulletDiametr'] ** -1.07
        normalize = shell.get('bulletCapNormalizeMaxAngle', 0.)
        threshold = shell.get('bulletDetonatorThreshold', float('inf'))
        fuse_at = None
        entered = []
        crossed_hull = entered_deck = False
        passed = 0
        direction = plates[0].get('axis')
        anchor = first
        last = {'zone': None}
        pieces = []
        bounces = 0

        def finish(result):
            return combine(pieces + [result]) if pieces else result

        def terminal(index, at, stop=False):
            location = _location(anchor, at)
            zone = _compartment(parts, entered, location, plates[index:])
            if zone is None and stop and entered:
                zone = entered[-1]
            if zone is None and at <= plates[-1]['at']:
                zone = _burst_compartment(parts, entered, last['zone'], location)
            if zone is not None:
                return outcome('citadel' if zone == 'Cit' else 'penetration',
                               plates[index] if stop else plates[index - 1], zone, location)
            return outcome('overpenetration' if crossed_hull else 'shatter', plates[max(0, index - 1)])

        index = 0
        while index < len(plates):
            hit = plates[index]
            if fuse_at is not None and hit['at'] >= fuse_at:
                return finish(terminal(index, fuse_at))
            if not hit.get('entering', True):
                zone = _zone(hit, parts)
                if zone is not None:
                    crossed_hull = True
                    if zone != 'Hull' or not entered:
                        if zone in entered:
                            entered.remove(zone)
                index += 1
                continue
            armed_before = fuse_at is not None
            angle, plate = _incidence(direction, hit), hit['plate']
            effective = plate / max(.001, math.cos(math.radians(max(0., angle - normalize))))
            if effective >= threshold and fuse_at is None:
                fuse_at = hit['at'] + speed * shell.get('bulletDetonator', 0.) / METRES_PER_UNIT
            overmatch = caliber > 14.3 * plate
            if not overmatch:
                low, high = shell['bulletRicochetAt'], shell['bulletAlwaysRicochetAt']
                ricochet = angle >= high or angle > low and roll < (angle - low) / max(1e-6, high - low)
                if ricochet:
                    if not entered and not passed:
                        return finish(outcome('ricochet', hit))
                    location = _location(anchor, hit['at'])
                    section = _compartment(parts, entered, location, plates[index:])
                    if section is None and entered:
                        section = entered[-1]
                    if section is not None:
                        pieces.append(outcome('penetration', hit, section, location, total=.33))
                    bounced = _bounced(armor, hit, direction) if bounces < MAX_BOUNCES else None
                    if bounced is not None:
                        direction, rows = bounced
                        if rows:
                            anchor = rows[0]
                            plates = plates[:index + 1] + rows
                            bounces += 1
                            index += 1
                            continue
                        # The mirrored path crosses nothing more: the shell
                        # leaves the hull and only an overpenetration remains.
                        if crossed_hull:
                            pieces.append(outcome('overpenetration', hit))
                        return combine(pieces) if pieces else outcome('ricochet', hit)
                    if fuse_at is not None:
                        # The fuse stays lit through the ricochet (wiki L197/L203).
                        pieces.append(terminal(index, fuse_at, True))
                    elif crossed_hull:
                        pieces.append(outcome('overpenetration', hit))
                    if not pieces:
                        return outcome('ricochet', hit)
                    return combine(pieces)
            if effective > penetration:
                if entered and (armed_before or (bomb and entered_deck and effective >= threshold)):
                    return finish(terminal(index, hit['at'], True))
                return finish(outcome('shatter', hit))
            penetration -= effective
            passed += 1
            direction = _turned(direction, hit.get('normal'), normalize)
            if bomb and hit['name'] in HULL_DECKS:
                entered_deck = True
            zone = _zone(hit, parts)
            if zone is not None:
                crossed_hull = True
                if zone != 'Hull' or not entered:
                    if zone in entered:
                        entered.remove(zone)
                    if hit.get('entering', True):
                        entered.append(zone)
                        if zone != 'Hull':
                            last['zone'] = zone
            index += 1
        if fuse_at is not None:
            return finish(terminal(len(plates), fuse_at))
        return finish(outcome('overpenetration' if crossed_hull else 'shatter', plates[-1]))


STYLES = {'stock': StockArmor(), 'wiki': WikiArmor()}


def style(name):
    if name not in STYLES:
        raise ValueError('Unknown armor style: ' + str(name))
    return STYLES[name]
