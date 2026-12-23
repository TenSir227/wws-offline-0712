"""Replay-based RTS aircraft approximations. No client data required on import."""
import math

# Losses per unit of observed exposure, fitted by whole replay. This is an
# approximation of the distribution, not a claim about the native RNG.
FIGHT_RATE = .872769
AA_RATE = .583586


def aura_strength(aura, gap, selected=False, defense=1.):
    if gap > aura['range']:
        return 0.
    strength = aura['strength']
    if selected:
        strength *= aura.get('selected',1.)*aura.get('manual',1.)
    if aura.get('defensive'):
        strength *= max(1.,defense)
    return strength


def dispersion(auras, gap, defense):
    return defense>1. and any(a.get('defensive') and gap<=a['range'] for a in auras)


def recover(group, amount):
    ledger = group.get('aa_credit')
    if amount>0. and ledger:
        total = sum(ledger.values())
        if total:
            ratio = max(0.,1.-amount*group['count']/total)
            for k in ledger:
                ledger[k] *= ratio


def aa_losses(group, contributions, rng):
    """Combine circles on one target before drawing losses. Keep healable
    exposure, but attribute a loss to a ship currently firing on this group.
    """
    live = sorted((k,x) for k,x in contributions.items() if x>0.)
    if not live or not group['count']:
        return []
    ledger = group.setdefault('aa_credit',{})
    for k,x in live:
        ledger[k] = ledger.get(k,0.)+x
    current = sum(x for k,x in live)
    threshold = group.get('aa_threshold')
    if threshold is None:
        threshold = rng.expovariate(AA_RATE)
    total = sum(ledger.values())
    remaining = total
    attackers = []
    while remaining+1.e-10>=threshold and len(attackers)<group['count']:
        pick = rng.random()*current
        for k,x in live:
            pick -= x
            if pick<=0.:
                break
        attackers.append(k)
        remaining = max(0.,remaining-threshold)
        threshold = rng.expovariate(AA_RATE)
    group['aa_threshold'] = threshold
    if attackers:
        for k in ledger:
            ledger[k] *= remaining/total
    return attackers


def fighter_contact(seconds, ammo, count, aura, vitality):
    spent = max(0.,min(seconds,ammo))
    dose = spent*count*aura/vitality if vitality>0 else 0.
    return spent,dose


def losses(group, key, dose, rate, rng):
    """Carry an exponential clock in exposure units across frame boundaries."""
    if dose<=0. or not group['count']:
        return 0
    remaining = group.get(key)
    if remaining is None:
        remaining = rng.expovariate(rate)
    n = 0
    while dose>=remaining and n<group['count']:
        n += 1
        dose -= remaining
        remaining = rng.expovariate(rate)
    group[key] = max(0.,remaining-dose)
    return n


def lane_offset(rng, rank, count, width):
    """Rank zero is the rightmost lane. Sample once when the attack is primed."""
    return (.5*count-rank-rng.random())*float(width)/count


def bomb_offsets(rng, count, ellipse, inner_ratio, fraction):
    """Draw the inner quota for the entire flight, then shuffle model assignments."""
    width,length = ellipse
    rx,rz = inner_ratio or (0.,0.)
    if not (0. < rx <= 1. and 0. < rz <= 1. and rx*rz < .999):
        # Older catalogs only have the outside contour.
        rx = rz = fraction = 0.
    inside = int(count*min(1.,max(0.,fraction))+rng.random())
    points = []
    for i in range(count):
        for attempt in range(128):
            angle = 2.*math.pi*rng.random()
            radius = math.sqrt(rng.random())
            x,z = radius*math.cos(angle),radius*math.sin(angle)
            if i < inside:
                x,z = x*rx,z*rz
                break
            if not rx or (x/rx)**2+(z/rz)**2 > 1.:
                break
        else:
            # A degenerate random stream must not block a battle tick.
            x,z = (1.,0.) if rx < 1. else (0.,1.)
        points.append((x*width,z*length))
    rng.shuffle(points)
    return points


def release_window(torpedo, manual, approach, attack_speed, along, eta, fall, nominal):
    """Seconds from the pattern to its target message and confirmation.

    Replay intervals cluster near 3 or 13 server samples before the target
    message. Approximate the choice from the closing distance, using the
    aircraft's base speed. The timing split is empirical, not a game constant.
    """
    if torpedo and manual:
        # The original ground-drop parameter fits these attacks directly.
        return max(0.,nominal-fall),nominal
    if torpedo or manual:
        early = approach+along*eta < attack_speed
    else:
        early = along<0.
    marker = (13. if early else 3.)/7.
    return marker,marker+fall


def approach_time(manual, marker, distance, attack_speed, along, flight):
    """Empirical lock-to-pattern interval for 1219756 strike aircraft.

    The attack speed is the unmodified speed in scene units per second.
    Marker times over a second identify patterns already issued at lock.
    """
    if marker>1. or distance<=0. or attack_speed<=0.:
        return 0.
    if manual:
        return distance/float(attack_speed)+2.5/7.
    # Moving targets need an additional allowance for the final run and
    # payload flight. Bound the projection for exceptional scripted speeds.
    along = min(along,.5*attack_speed)
    return max(0.,(distance+along*(flight+1.5)+.5*attack_speed)/(attack_speed-along))


def torpedo_clock(limit, speed, arming):
    """Air-torpedo stop report, last swept position and fuse, all in seconds."""
    # Empirical quantization of range only. Exact sevenths overrun 107
    # units at 35 knots by one sample. Motion still advances in sevenths.
    ticks = int(math.floor(limit/(.1429*speed)))
    return ticks/7., max(0,ticks-1)/7., arming+1./7. if arming else 0.


def landing_approach(distance, speed):
    return max(4.,distance/float(speed))


def air_torpedo_power(params):
    """Approximate a full unsaturated hit before the existing belt check."""
    if 'torpedoAlpha' not in params:
        return params['damage']
    return int(round(.33*(params['torpedoAlpha']+.2*params['torpedoSplash'])))


def bomb_power(item, target_hp, maximum):
    """Non-armored battles only. Armor tracing still prices each penetration."""
    if item and item.get('alphaDamage'):
        return max(1,int(.33*item['alphaDamage']+1.e-7))
    return max(1,int(.245*target_hp/maximum))
