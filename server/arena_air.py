"""Native 1219756 deck, flight paths and squadron orders. Python 2.7."""
from __future__ import print_function
import json
import math
import os
import pickle
import struct
from collections import Counter

from arena_codec import message, select
from arena_effects import (CATALOG as FLIGHT_DATA, SCALE, direction, distance as _distance,
                           shift, inside_ocean, spawn_positions)
from port_ships import SHIPS, _installed
from ship_extensions import PACKAGE
from arena_skills import DATA as SKILL_DATA, reload_bonus

with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'data', 'arena_air.json'), 'rb') as source:
    CATALOG = json.load(source)
for additional_id, additional_deck in PACKAGE.get('air', {}).items():
    if additional_id in CATALOG:
        raise ValueError('Supplemental air entry overwrites a stock carrier: ' + additional_id)
    CATALOG[additional_id] = additional_deck

# AirPlanes.me76685fe SquadronStates, Junk.enum (zero-based).
DISBANDED, PREPARING, READY, IN_LAUNCH_QUEUE, LAUNCHING, FLY, IN_LAND_QUEUE, LANDING = range(8)
# AirPlanes.m72ab830b enumerates the sorted names of m8b3c423f.OrdersSettings.
ATTACK_GROUND, ATTACK_PLANE, ATTACK_SHIP = 1, 2, 3
ESCORT_PLANE, ESCORT_SHIP, FOLLOW_PLANE, FOLLOW_SHIP, LAND, LAUNCH = 6, 7, 9, 10, 11, 12
EXIT_FIGHT = 14
FRIEND_PLANE, ENEMY_PLANE = 16 | 2, 32 | 2
OWN_SHIP = 64 | 16 | 4
FRIEND_SHIP = 16 | 4
ASSIGN_ORDER, CHANGE_GOAL, CANCEL_ALL, REMOVE_ORDER = 45, 46, 22, 27
SUCCEEDED, CANCELED = 1, 2
MOVE_TO, POINT, ENEMY_SHIP = 13, 1, 32 | 4
MAX_ORDERS = 5  # AirPlanes.m923f4c55
# WayPoint (m923f4c55 36), FormationType (mfc658145) and LaunchpadAnimState.
GENERATED, RESET, LAUNCH_START, LAUNCH_END, LAND_START, LAND_END = range(6)
FORM_LAUNCH, FORM_MOVE, FORM_LAND = 2, 3, 4
FORM_APPROACH, FORM_FIGHT, FORM_DROP, FORM_MANUAL = 1, 8, 9, 10
FORM_EXIT, FORM_MANUAL_EXIT, FORM_STRAFE, FORM_STRAFE_ENTRY = 13, 14, 16, 17
START_ATTACK, LOCK_ATTACK, END_ATTACK, LANDING_NOTICE = 4, 5, 6, 7
BY_SHIP, BY_FIGHTER = 1, 6
FULL_ANIMATION = 1


def _aa_attrition(group,contributions):
    """Accumulate original aura strength/vitality ratios deterministically.

    Ratios share the client's scale, so no invented HP multiplier is needed.
    A partial contact persists until service, and overlapping ships combine.
    """
    ledger = group.setdefault('aa_credit',{})
    for identity,damage in contributions.items():
        ledger[identity] = ledger.get(identity,0.)+damage
    attackers = []
    while sum(ledger.values())>=1.-1e-9 and len(attackers)<group['count']:
        total = sum(ledger.values())
        attackers.append(max(ledger,key=lambda key:(ledger[key],-key)))
        factor = max(0.,(total-1.)/total)
        for key in ledger:
            ledger[key] *= factor
    return attackers


def returning(group):
    """Out of Attack applies only to strike aircraft on a return order."""
    route = group.get('route')
    return (group.get('kind') in ('Bomber','Dive') and
            (group.get('state')==IN_LAND_QUEUE or bool(route and route[0]['id']==LAND)))


def vitality_factor(group):
    factor = group.get('params',{}).get('crewHealth',1.)
    if returning(group):
        factor *= group['params'].get('returnHealth',1.)
    return factor


def fighter_factor(group,target):
    p = group['params']
    advantage = p.get('dogfight',0.)
    if not advantage:
        return 1.
    higher = SKILL_DATA['planes'].get(str(target['icon']),(0,0.))[0]-p['tier']
    return 1.+advantage*max(0,higher)


def _return_fire(defender,attacker,dt):
    """Apply a passive aura only while the group is being intercepted.

    Keep partial losses on the outbound attacker. Reusing a squadron ID
    after landing must not transfer its damage to the replacement group.
    """
    if defender['kind'] not in ('Bomber','Dive'):
        return 0
    passive = defender['params'].get('passive',0.)
    if not passive or not defender['count']:
        return 0
    params = attacker.get('params') or FLIGHT_DATA['planes'].get(str(attacker['icon']),{})
    vitality = params.get('vitalityAir',params.get('vitality',0.))
    if not vitality:
        return 0
    credit = attacker.get('passive_credit',0.)+max(0.,dt)*passive*defender['count']/vitality
    losses = min(attacker['count'],int(credit+1.e-9))
    attacker['passive_credit'] = max(0.,credit-losses)
    return losses


# Presentation rates in Ocean scene units, independent of polling frequency.
FLIGHT_RATE, SAMPLE_INTERVAL = 18., .25
# m843c4997 LandingParams: start behind the carrier and descend on approach.
APPROACH_DISTANCE, APPROACH_HEIGHT = 50., 5.
LANDING_STAGGER = .5
# 1219756 FormationsList. The visual plane index is stable, including
# asymmetric and multi-row groups. Tuples hold (forward, lateral) offsets.
# Altitude is set by the surface at the point where the trail appears.
FORMATION_ORIGIN = 12.26
TORPEDO_SLOTS = {
    'JapTorpedoMove': tuple((12.,x) for x in (-3.2,3.2,-9.6,9.6,-16.,16.,-22.4,22.4)),
    'JapTorpedoMove_PVE': tuple((12.,x) for x in (-1.5,1.5,-4.5,4.5,-6.,6.,-7.5,7.5)),
    'JapTorpedoMoveKaga': ((12.,0.),(12.,8.4),(12.,-8.4),(1.5,0.),(1.5,2.5),(1.5,-2.5),
                           (12.,-8.75),(12.,8.75)),
    'WideTorpedo': tuple((12.,x) for x in (1.335,-1.335,4.005,-4.005,6.675,-6.675,
                                         9.345,-9.345,-12.015)),
    'USTorpedoNewAttack': ((5.,0.),(11.,-5.3),(11.,5.3),(5.,-10.6),(5.,10.6),
                           (11.,-15.9),(11.,15.9)),
    'GrafTorpedoAttack': ((16.,0.),(16.,8.),(16.,-8.),(24.,0.),(8.,0.)),
}


def _advance(group, target, step, height):
    start = group['pos']
    dist = _distance(start, target)
    if dist <= step:
        return (target[0], height, target[2]), True
    fraction = step / dist
    return tuple(a + (b - a) * fraction for a, b in zip(start,(target[0],height,target[2]))), False


def _node(position, yaw, seconds=0., kind=GENERATED):
    return dict(position=position, yaw=yaw, time=seconds, type=kind)


def _path(w, out, group, end, seconds, yaw=None):
    # md79720d5 29/21 and 29/39: a non-negative flyTime replaces
    # the old path. The second GENERATED point carries seconds as FLOAT.
    start = group['pos']
    dx, dz = end[0] - start[0], end[2] - start[2]
    if yaw is None:
        yaw = math.atan2(dx, dz) if dx or dz else group['yaw']
    points = [_node(start, group['yaw']), _node(end, yaw, seconds)]
    if group.get('published',True):
        out.append(w.method('Avatar', 'receive_updateSquadron', [group['plane_id'], 0., points]))
        out.append(w.method('Avatar', 'receive_updateMinimapSquadronPosition', [group['plane_id'], end]))
    group.update(yaw=yaw, pos=end)


def _active(w, out, group, enabled):
    # m8e83ea36 15/9-11: never destroy an ownSquadrons entry on return.
    # Add it to allSquadrons once, then reactivate it for later departures.
    if not group.get('published',True):
        return
    key, icon, pos = group['plane_id'], group['icon'], group['pos']
    team = group.get('team',0)
    deck = enabled and (not team or group.get('remote')) and group.get('state',LAUNCHING)==LAUNCHING
    state = dict(planeID=key, skinID=0, isActive=enabled, hasBomb=group['loaded'],
                 catapultState=FULL_ANIMATION if deck else 0, numPlanes=group['count'],
                 formation=FORM_LAUNCH if deck else FORM_MOVE, position=pos)
    if enabled:
        out.append(w.method('Avatar', 'receive_addMinimapSquadron', [key, team, icon, pos]))
    if group.get('registered'):
        out.append(w.method('Avatar', 'receive_setSquadronActive', [state]))
    else:
        out.append(w.method('Avatar', 'receive_addSquadron', [icon, group['count'], state]))
        group['registered'] = True
    if not enabled:
        out.append(w.method('Avatar', 'receive_removeMinimapSquadron', [key]))


def _reveal(w, out, group):
    # For an already airborne squadron, 1219756 creates the health display
    # on the first path, not on receive_addSquadron. A loss can arrive before
    # the next movement sample. Keep position, heading and flight clock intact.
    # Deck launches have their own first path in _launch.
    _active(w, out, group, True)
    _path(w, out, group, group['pos'], SAMPLE_INTERVAL, group['yaw'])


def _ahead(pos, yaw, distance, height):
    return (pos[0] + distance * math.sin(yaw), height, pos[2] + distance * math.cos(yaw))


def _strafe_exposure(start, yaw, target, advance, seconds, area):
    """Time inside a moving firing box, including a short final ammo burst."""
    dx,dz = target[0]-start[0],target[2]-start[2]
    along = dx*math.sin(yaw)+dz*math.cos(yaw)
    across = dx*math.cos(yaw)-dz*math.sin(yaw)
    if abs(across)>area[1]*.5 or abs(target[1]-start[1])>area[2]*.5:
        return 0.
    if advance<=0.:
        return seconds if 0.<=along<=area[0] else 0.
    begin = max(0.,(along-area[0])/advance)
    end = min(1.,along/advance)
    return max(0.,end-begin)*seconds


def _blend(normal,disrupted,factor):
    """factor 1 = fully disrupted by enemy AA, 0 = undisturbed."""
    if isinstance(normal,(list,tuple)):
        return [a+(b-a)*factor for a,b in zip(normal,disrupted)]
    return normal+(disrupted-normal)*factor


def _dive_pattern(target,yaw,params,manual,count,disrupted=False,factor=1.,scale=1.):
    """Repeatable pattern inside the aircraft's own displayed ellipse."""
    width,length = _blend(params['ellipse'][manual],params['disruptedEllipse'][manual],factor if disrupted else 0.)
    width,length = width*scale,length*scale
    points = []
    for i in xrange(count):
        radius = math.sqrt((i+.5)/count)
        angle = i*2.39996323
        points.append(shift(target,yaw,length*radius*math.sin(angle),width*radius*math.cos(angle)))
    return points


def _torpedo_pattern(release,yaw,params,manual,count,disrupted=False,factor=1.,scale=1.):
    """Match the aim overlay and the actual model at each formationPlace."""
    # m923f4c55.getTorpedoingZone / getTorpedoDropPoint, no random jitter.
    # Sort only to assign lanes, then send both lists in original slot order.
    slots = TORPEDO_SLOTS[params['formation']]
    positions,aims = [None]*count,[None]*count
    step = params['interval'][manual]*params['attack']*SCALE
    spread = scale*_blend(params['spread'][manual],params['disruptedSpread'][manual],factor if disrupted else 0.)
    for rank,i in enumerate(sorted(range(count),key=lambda i:slots[i][1],reverse=True)):
        forward,across = slots[i]
        offset = ((count-1)*.5-rank)*spread/count
        start = shift(release,yaw,forward-FORMATION_ORIGIN,across,-params['depth'])
        aims[i] = shift(release,yaw,params['aimDistance'],offset)
        positions[i] = shift(start,direction(start,aims[i]),step*i,0.,start[1])
    return positions,aims


def drop_readout(params,manual=0,disrupted=False,factor=1.,scale=1.,metres_per_unit=30.):
    """Effective drop metrics for UI display and tests (single source of truth).

    Returns a dict with:
      - dive: width/length in scene units and metres
      - torpedo: arming_s (seconds), speed_kt, arming_m, spread and spread_m
    """
    blend_f = factor if disrupted else 0.
    if 'ellipse' in params:
        w,l = _blend(params['ellipse'][manual],params['disruptedEllipse'][manual],blend_f)
        w,l = w*scale,l*scale
        return dict(kind='Dive',width=w,length=l,
                    width_m=w*metres_per_unit,length_m=l*metres_per_unit)
    spread = scale*_blend(params['spread'][manual],params['disruptedSpread'][manual],blend_f)
    arming_s = float(params.get('arming',0.))
    speed_kt = float(params.get('speed',0.))
    arming_units = arming_s*speed_kt*SCALE
    return dict(kind='Bomber',arming_s=arming_s,speed_kt=speed_kt,
                arming_units=arming_units,arming_m=arming_units*metres_per_unit,
                spread=spread,spread_m=spread*metres_per_unit)


def _launch(w, out, group, ship, yaw):
    # The *first* path after activation is special (md79720d5 29/21,43,51).
    # The client substitutes the hull's moving deck nodes and staggers the
    # individual models. A generic first point skips that whole sequence.
    group.update(pos=ship, yaw=yaw, loaded=group['kind'] in ('Bomber','Dive'), ammo=group['params']['ammo'],
                 spent=False, intercept=None, lock=None, exposure=0., fuel_warning=False)
    _active(w, out, group, True)
    distance = group['radius']
    end = _ahead(ship, yaw, distance, group['height'])
    duration = group['duration'] - (group['maximum'] - group['count']) * group['spacing']
    roll = min(4., duration * .5)
    nodes = [_node(ship, yaw, kind=LAUNCH_START),
             _node(_ahead(ship, yaw, distance * .25, 2.), yaw, roll, LAUNCH_END),
             _node(end, yaw, duration - roll)]
    out.append(w.method('Avatar', 'receive_updateSquadron', [group['plane_id'], 0., nodes]))
    group['pos'] = end
    return duration


def _landing(w, out, group, ship, yaw):
    key = group['plane_id']
    approach = max(4., _distance(group['pos'], ship) / FLIGHT_RATE)
    nodes = [_node(group['pos'], yaw),
             _node(_ahead(ship, yaw, -10., 2.), yaw, approach, LAND_START),
             _node(ship, yaw, 2., LAND_END)]
    # LAND is still the head order. Surface consumables have no order stack.
    if 'order' in group:
        out.append(w.method('Avatar', 'receive_squadronNotify', [group['index'],LANDING_NOTICE]))
    out.append(w.method('Avatar', 'receive_squadronFormation', [key, FORM_LAND]))
    out.append(w.method('Avatar', 'receive_updateSquadron', [key, 0., nodes]))
    out.append(w.method('Avatar', 'receive_landSquadron', [key]))
    return approach + 2. + LANDING_STAGGER * group['count']


def _pool(capacity, weights, roster):
    # AirPlanes.m923f4c55 51-53. Allocate in the original order, hand the
    # rounding remainder to the last species, then reserve the ready groups.
    total = float(sum(weights.values()))
    pool = {}
    left = capacity
    for name in ('Fighter', 'Bomber', 'Dive', 'Scout', 'Auxiliary'):
        if name not in weights:
            continue
        pool[name] = int(min(round(capacity * weights[name] / total), left))
        left -= pool[name]
        last = name
    pool[last] += left
    for name, count in roster:
        pool[name] -= count
    if min(pool.values()) < 0:
        raise ValueError('Insufficient UI reserve for this flight group')
    return pool


class Catapult(object):
    """ShipParams.addConsumablePlanes creates one-plane slots on surface ships.

    A second plane has its own slot. Both share a single consumable charge.
    """
    def __init__(self,icon,params,prep,owner,index=0):
        self.group = dict(index=index,kind=params['kind'],icon=icon,plane_id=((index+1)<<32)|owner,
                          state=READY,params=params,count=1,maximum=1,height=params['height'],
                          duration=params['duration']+prep,radius=params['radius'],spacing=params['spacing'])

    def launch(self,w,wing,until):
        g = self.group
        g.pop('passive_credit',None)
        out = []
        wing._state(w,out,g,LAUNCHING)
        duration = _launch(w,out,g,wing.position,wing.yaw)
        g.update(sample=wing.clock+duration,until=until,radial=wing.yaw+math.pi*g['index'])
        return out

    def _stop(self,w,out):
        g = self.group
        if g.get('intercept'):
            g['intercept'] = None
            out += [w.method('Avatar','receive_targetID',[g['plane_id'],0,False]),
                    w.method('Avatar','receive_squadronFormation',[g['plane_id'],FORM_MOVE])]

    def _guard(self,w,out,wing,dt):
        g = self.group
        patrol = wing._air_target(g)
        if g.get('intercept') and (not patrol or g['intercept']!=patrol['plane_id']):
            self._stop(w,out)
        if g['kind']!='Fighter' or not patrol:
            self._stop(w,out)
            return False
        gap = _distance(g['pos'],patrol['pos'])
        if (_distance(wing.position,patrol['pos'])>135. or
                not g.get('intercept') and gap>60.):
            self._stop(w,out)
            return False
        if not g.get('intercept'):
            g.update(intercept=patrol['plane_id'],contact_time=0.)
            out += [w.method('Avatar','receive_targetID',[g['plane_id'],g['intercept'],False]),
                    w.method('Avatar','receive_squadronFormation',[g['plane_id'],FORM_FIGHT])]
        target = shift(patrol['pos'],wing.clock,4.)
        end,_ = _advance(g,target,dt*g['params']['move']*SCALE,g['height'])
        _path(w,out,g,end,dt)
        g['contact_time'] = g['contact_time']+dt if gap<=18. else 0.
        if wing.fleet_air and gap<=18. and _return_fire(patrol,g,dt):
            wing.fleet_air.loss(out,g,patrol['plane_id'])
            return True
        if g['contact_time']>=2.5*vitality_factor(patrol):
            g['contact_time'] = 0.
            wing._engagement_loss(w,out,patrol,g['plane_id'])
        return True

    def tick(self,w,wing):
        g,now = self.group,wing.clock
        if g['state']==READY or now<g['sample']:
            return []
        out = []
        if g['state']==LAUNCHING:
            wing._state(w,out,g,FLY)
            out += [w.method('Avatar','receive_squadronFormation',[g['plane_id'],FORM_MOVE]),
                    w.method('Avatar','receive_updateMinimapSquadronPosition',[g['plane_id'],g['pos']])]
        if g['state']==LANDING:
            _active(w,out,g,False)
            wing._state(w,out,g,READY)
        elif now>=g['until']:
            self._stop(w,out)
            wing._state(w,out,g,LANDING)
            g['sample'] = now+_landing(w,out,g,wing.position,wing.yaw)
        elif now-g['sample']>=SAMPLE_INTERVAL:
            dt = min(.5,now-g['sample'])
            g['sample'] = now
            if self._guard(w,out,wing,dt):
                return out
            g['radial'] = (g['radial']+dt*g['params']['spin']*SCALE/g['radius'])%(2.*math.pi)
            target = shift(wing.position,g['radial'],g['radius'],0.,g['height'])
            end,_ = _advance(g,target,dt*g['params']['move']*SCALE,g['height'])
            _path(w,out,g,end,dt)
        return out


class AirWing(object):
    def __init__(self, sid, ship_data, enemy_id=2001):
        self.map_bounds = None
        self.position, self.enemy_position = spawn_positions()
        self.yaw = math.pi
        self.enemy_id = enemy_id
        self.enemy_visible = True
        self.can_see_patrol = None
        self.ship_contacts = None
        self.hits = 0
        self.effects = None
        self.enemy_full = 0
        self.enemy_velocity = (0.,0.)
        self.enemy_yaw = 0.
        self.sorties = self.lost = self.down = 0
        self.down_by_ship = 0
        self.plane_kills,self.plane_loss_attackers = Counter(),Counter()
        self.losses = Counter()
        self.patrol = None
        self.patrol_at = 18.
        self.patrol_spec = None
        self.catapult_lost = False
        self.aa_zones = {}
        self.aa_components = ()
        self.aa_tracking = {}
        self.aa = True
        self.aa_factor = self.instruction_aa = 1.
        self.ai_aa_multiplier = 1.
        self.aim_auto = False   # auto attacks use the manual-drop pattern
        self.aim_disrupt = 1.   # 1 normal, .5 half, 0 enemy AA no longer spreads drops
        self.aim_scale = 1.     # global drop-spread multiplier
        self.aircraft_health_factor = 1.
        self.aircraft_recovery = 0.
        self.deck_closed = False
        self.burning = False
        self.skills = {}
        self.command = None
        self.aa_goal = 0
        self.threat = None
        self.owner = 1001
        self.team = 0
        self.fleet_air = None
        self.groups = []
        self.catapult = None
        self.catapults = []
        self.pool = {}
        self.started = False
        self.clock = 0.
        self.queue = {LAUNCHING: [], LANDING: []}
        self.active = {}
        self.serial = 0
        spec = CATALOG.get(str(sid))
        if not spec:
            return
        fitted = _installed(SHIPS[sid], ship_data[2])
        roster, weights = spec['groups'][str(fitted['_FlightControl'])]
        control = FLIGHT_DATA['control'][str(fitted['_FlightControl'])]
        from arena_fitting import _fitting_modifiers
        f = _fitting_modifiers(ship_data)
        self.prep_factor = control['service']*f['airplanesPrepareTime']
        self.manual = control['manual']
        capacity, delay = spec['decks'][str(fitted['_Hull'])]
        icons = {row[0]: row[1:] for key, row in spec['icons'].items() if int(key) in fitted.values()}
        self.pool = _pool(capacity, weights, roster)
        for i, (kind, count) in enumerate(roster):
            icon, prep, spacing, meeting, height, radius, spin = icons[kind]
            # m923f4c55 37 and 34/1: owner/index and UI launch duration.
            params = dict(FLIGHT_DATA['planes'][str(icon)])
            params['tier'],params['passive'] = SKILL_DATA['planes'].get(str(icon),(0,0.))
            for speed_key in ('move','loaded','attack','escort'):
                params[speed_key] *= f['airplanesSpeed']
            params['aura'] *= f['airplanesAntiAirAura']
            params['ammo'] *= f['airplanesAmmoCount']
            health = f['airplanesFighterVitalityTime' if kind=='Fighter' else 'airplanesBomberVitalityTime']
            params['vitality'] *= health
            params['vitalityAir'] *= health
            self.groups.append(dict(index=i, kind=kind, count=count, maximum=count, icon=icon,
                                    plane_id=((i + 1) << 32) | self.owner,
                                    height=height, radius=radius, spin=spin,
                                    duration=delay + prep + (count - 1) * spacing + meeting,
                                    spacing=spacing, loaded=kind != 'Fighter', params=params,
                                    ammo=params['ammo'], spent=False, lock=None, intercept=None,
                                    route=[], state=READY))

    def fit_skills(self,skills):
        """Fit before receive_refresh. A larger ready group uses real reserves."""
        if not skills or self.skills==skills:
            return
        if self.skills or self.started:
            raise ValueError('Cannot change a live flight deck')
        self.skills = skills
        for g in self.groups:
            kind,p = g['kind'],g['params']
            label = {'Fighter':'fighter','Bomber':'torpedoBomber','Dive':'diveBomber'}[kind]
            extra = int(skills.get(15,{}).get(label,0))
            fill = min(self.pool[kind],extra)
            g['maximum'] += extra
            g['count'] += fill
            self.pool[kind] -= fill
            g['duration'] += extra*g['spacing']
            service = skills.get(10,{})
            p['service'] *= service.get(label+'sPrepareCoefficient',1.)
            p['crewHealth'] = service.get('vitalityCoefficient',1.)
            for key in ('vitality','vitalityAir'):
                p[key] *= p['crewHealth']
            if kind=='Fighter':
                p['ammo'] *= skills.get(11,{}).get('fightersAmmunitionCoefficient',1.)
                p['dogfight'] = skills.get(11,{}).get('fightersEfficiencyCoefficient',0.)
                g['ammo'] = p['ammo']
                continue
            p['passive'] *= skills.get(16,{}).get('fightersPassiveEfficiencyCoefficient',1.)
            if kind=='Bomber':
                p['service'] *= skills.get(4,{}).get('bomberCoefficient',1.)
                if 24 in skills:
                    p['speed'] += skills[24]['torpedoSpeedBonus']
                    p['range'] *= skills[24]['torpedoRangeCoefficient']
            if 32 in skills:
                p['returnSpeed'] = skills[32]['fightersSpeedCoefficient']
                p['returnVisibility'] = skills[32]['fightersVisibCoefficient']
                p['returnHealth'] = skills[32]['fightersVitalCoefficient']

    def deck_fire(self,active):
        """Preserve elapsed service across ignition and damage control."""
        self.deck_closed = bool(active and self.groups and 29 not in self.skills)
        if self.burning!=active and 29 in self.skills:
            penalty = self.skills[29]['burnTimePenalty']
            for group in self.groups:
                if group['state']==PREPARING and group['ready_at']>self.clock:
                    left = group['ready_at']-self.clock
                    group['ready_at'] = self.clock+left*(penalty if active else 1./penalty)
        self.burning = active

    def select_air_target(self,lock,key):
        self.aa_goal = 0
        if lock==3 and key and any(g['plane_id']==key and g.get('published',True)
                                  for g in self._opposing_groups()):
            self.aa_goal = key

    def float_loss(self,w,out,g,attacker,reason,cause):
        battery = self.catapults[g['index']]
        battery._stop(w,out)
        out.append(w.method('Avatar','receive_planeDeath',[g['plane_id'],reason,attacker]))
        kind = 'Scout' if g['kind']=='Scout' else 'FloatFighter'
        self.lost += 1
        self.losses[(kind,cause)] += 1
        self.plane_loss_attackers[(attacker,kind,reason)] += 1
        g.pop('aa_credit',None)
        _active(w,out,g,False)
        self._state(w,out,g,READY)
        self.catapult_lost = all(c.group['state']==READY for c in self.catapults)

    def configure_defense(self, own, enemy, fighter, components=()):
        self.aa_zones = {self.owner:own, self.enemy_id:enemy}
        self.aa_components = components
        self.aa_tracking = {key:0 for key in self.aa_zones}
        if not self.groups and fighter:
            self.patrol_spec = fighter
            self.patrol_charges = fighter['numConsumables']

    def _track(self,w,out,ship,target):
        # The client indexes airDefenseTargetId once for each fitted aura.
        # Attribute order inside components is client-dependent. The arcade
        # scene assigns a single visual focus to the ship's active effects.
        count = len(self.aa_zones.get(ship,()))
        if not count or self.aa_tracking[ship]==target:
            return
        self.aa_tracking[ship] = target
        out.extend([select(ship),w.property('Vehicle','airDefenseTargetId',[target]*count),select()])

    def sync_defense(self,w,out):
        if self.fleet_air:
            self.fleet_air.defense(out,0.)
            return
        if not self.aa_zones:
            return
        if self.ship_contacts:
            ships = self.ship_contacts()
            flying = [g for g in self.groups if g['state']==FLY and g['count']]
            flying.extend(c.group for c in self.catapults if c.group['state']==FLY)
            for identity,ship in sorted(ships.items()):
                candidates = ([self.patrol] if self.patrol else []) if ship['team']==0 else flying
                if not ship['alive'] or identity==self.owner and not self.aa:
                    candidates = []
                close = [(_distance(ship['position'],g['pos']),g['plane_id']) for g in candidates]
                nearest = min(close) if close else None
                self._track(w,out,identity,nearest[1] if nearest and nearest[0]<self._aa_radius(identity) else 0)
            return
        target = 0
        if self.aa and self.patrol and _distance(self.patrol['pos'],self.position)<self._aa_radius(self.owner):
            target = self.patrol['plane_id']
        self._track(w,out,self.owner,target)
        active = [g for g in self.groups if g['state']==FLY and g['count']]
        active.extend(c.group for c in self.catapults if c.group['state']==FLY)
        nearest = min((_distance(self.enemy_position,g['pos']),g['plane_id'])
                      for g in active) if active and self.enemy_position else None
        self._track(w,out,self.enemy_id,nearest[1] if nearest and
                    nearest[0]<self._aa_radius(self.enemy_id) else 0)

    def _aa_radius(self,ship):
        if self.ship_contacts:
            return max(self.aa_zones.get(ship,[]) or [0.])
        # Only use the innermost engagement area in this short local match.
        cap = 65. if ship==self.owner else 50.
        if ship not in self.aa_zones:
            return cap
        return min(cap,max(self.aa_zones[ship] or [0.]))

    def initial(self, w):
        """Once after onFirstVehicleBoard. The client has created ownSquadrons."""
        if not self.groups or self.started:
            return []
        # Avatar 78/82 -> m8e83ea36 15/37 -> m9c22caa8 15/5, 11/11
        # and mf47c40f8 14/27. Empty queues and no busy hangar workers.
        board = ((None, self.pool, False), None, [])
        rows = [(g['count'], READY, 0., g['kind'] != 'Fighter', [], False) for g in self.groups]
        data = pickle.dumps((board, rows), 2)
        result = [message(26, fixed=True), w.method('Avatar', 'receive_refresh', [data])]
        self.started = True
        return result

    @staticmethod
    def _state(w, out, group, state):
        out.append(w.method('Avatar', 'receive_squadronChangeState', [group['index'], state]))
        group['state'] = state

    @staticmethod
    def _pop(w, out, group, status):
        out.append(w.method('Avatar', 'receive_squadronPopOrder', [group['index'], status]))
        del group['order']

    def _start(self, w, out, stage, now):
        # BoardService (m9c22caa8 15/8) maintains two independent queues.
        if self.deck_closed or not self.queue[stage] or stage in self.active:
            return
        group = self.queue[stage].pop(0)
        self._state(w, out, group, stage)
        if stage == LAUNCHING:
            delay = _launch(w, out, group, self.position, self.yaw)
            self.sorties += 1
        else:
            delay = _landing(w, out, group, self.position, self.yaw)
        self.active[stage] = (now + delay, group)

    def _enqueue(self, w, out, group, stage, order):
        group['order'] = order['uniqueID']
        self._state(w, out, group, IN_LAUNCH_QUEUE if stage == LAUNCHING else IN_LAND_QUEUE)
        self.queue[stage].append(group)
        self._start(w, out, stage, self.clock)

    def _order(self, w, out, group, command, goal):
        used = set(o['uniqueID'] for o in group['route'])
        used.add(group.get('order'))
        self.serial = (self.serial + 1) & 255
        while self.serial in used:
            self.serial = (self.serial + 1) & 255
        if command == LAND:
            # The hotkey supplies no goal, but the client's navpoint handler
            # calls goal.isPoint() on the order sent back to the player.
            goal = dict(type=OWN_SHIP, id=self.owner, position=self.position, teamId=0, angle=255)
        order = dict(id=command, uniqueID=self.serial, primaryGoal=goal, secondaryGoal=None)
        out.append(w.method('Avatar', 'receive_squadronAddOrders', [group['index'], [order]]))
        return order

    def _ship(self,key):
        if self.ship_contacts:
            return self.ship_contacts().get(key)
        if key==self.owner:
            return dict(position=self.position,yaw=self.yaw,team=0,visible=True,alive=True,full=0,velocity=(0.,0.))
        if key==self.enemy_id and self.enemy_position is not None:
            return dict(position=self.enemy_position,yaw=self.enemy_yaw,team=1,visible=self.enemy_visible,
                        alive=True,full=self.enemy_full,velocity=self.enemy_velocity)
        return None

    def _goal(self, raw):
        if len(raw) != 24 or raw[0] != '\1':
            return None
        kind, key, x, y, z, team, angle = struct.unpack('<Bq3fbB', raw[1:])
        if not all(-100000. <= v <= 100000. for v in (x, y, z)):
            return None
        if kind == OWN_SHIP and key == self.owner:
            pos = self.position
        elif kind in (ENEMY_SHIP,FRIEND_SHIP):
            ship = self._ship(key)
            if not ship or not ship['alive'] or not ship['visible'] or ship['team']!=(1 if kind==ENEMY_SHIP else 0):
                return None
            pos,team = ship['position'],ship['team']
        elif kind == FRIEND_PLANE:
            target = self._friend(key)
            if not target:
                return None
            pos,team = target['pos'],0
        elif kind == ENEMY_PLANE:
            target = self._air_target(None,key)
            if not target or not self.fleet_air and self.can_see_patrol and not self.can_see_patrol(target):
                return None
            pos,team = target['pos'],1-self.team
        elif kind == POINT:
            pos = (x,0.,z)
            if self._inside_map(pos)!=pos:
                return None
        else:
            return None
        return dict(type=kind, id=key, position=pos, teamId=team, angle=angle)

    def _inside_map(self,point):
        if self.map_bounds is None:
            return inside_ocean(point)
        x,y,z = point
        west,south,east,north = self.map_bounds
        return min(east,max(west,x)),y,min(north,max(south,z))

    def _friend(self, key):
        if self.fleet_air:
            return self.fleet_air.friend(self.team,key)
        return next((g for g in self.groups if g['plane_id'] == key and
                     g['state'] in (LAUNCHING, FLY, IN_LAND_QUEUE) and g['count']), None)

    def _opposing_groups(self):
        if self.fleet_air:
            return self.fleet_air.contacts(self.team)
        return [self.patrol] if self.patrol else []

    def _air_target(self,group,key=None):
        if not self.fleet_air:
            return self.patrol if self.patrol and key in (None,self.patrol['plane_id']) else None
        targets = self._opposing_groups()
        if key is not None:
            return next((t for t in targets if t['plane_id']==key),None)
        return min(targets,key=lambda t:(_distance(group['pos'],t['pos']),t['plane_id'])) if targets else None

    def _engagement_loss(self,w,out,target,attacker,count=1):
        if self.fleet_air:
            self.fleet_air.loss(out,target,attacker,count)
        else:
            self._patrol_loss(w,out,attacker,count)

    def _clear_route(self, w, out, group):
        if group['route']:
            self._end_action(w, out, group)
            # mf47c40f8 14/14 pops from the tail, preserving a deck order at the head.
            out.append(w.method('Avatar', 'receive_lastOrdersCanceled',
                                [group['index'], len(group['route'])]))
            group['route'][:] = []

    def _assign(self, w, group, command, raw):
        if raw[-1] not in ('\0', '\1'):
            return None
        goal = self._goal(raw[2:-1])
        append = raw[-1] == '\1'
        if command in (LAUNCH, LAND):
            if raw[2:-1] != '\0':
                return None
        elif goal is None:
            return None
        elif command in (ESCORT_SHIP, FOLLOW_SHIP) and goal['type'] == OWN_SHIP:
            # ma267118e 22/20 uses the player's ship as the launch hotkey goal.
            if group['state'] != FLY:
                command = LAUNCH
        else:
            valid = {MOVE_TO:(POINT,), ATTACK_SHIP:(ENEMY_SHIP,), ATTACK_PLANE:(ENEMY_PLANE,),
                     ESCORT_PLANE:(FRIEND_PLANE,), FOLLOW_PLANE:(FRIEND_PLANE,),
                     ESCORT_SHIP:(FRIEND_SHIP,),FOLLOW_SHIP:(ENEMY_SHIP,FRIEND_SHIP), ATTACK_GROUND:(POINT,), EXIT_FIGHT:(POINT,)}
            if goal['type'] not in valid.get(command,()) or goal['type']==FRIEND_PLANE and (
                    goal['id']==group['plane_id'] or self._loops_back(group,goal['id'])):
                return None
        fighter = group['kind'] == 'Fighter'
        if ((command in (ESCORT_PLANE, ESCORT_SHIP, ATTACK_PLANE, EXIT_FIGHT) and not fighter)
                or (command == ATTACK_SHIP and fighter)):
            return None
        if command == ATTACK_GROUND and not self.manual:
            return []
        if command == ATTACK_PLANE and not group['ammo']:
            return []
        if command in (ATTACK_SHIP,ATTACK_GROUND):
            if fighter and group['ammo'] <= 0 or not fighter and not group['loaded']:
                return []
            if not fighter and append and any(o['id'] in (ATTACK_SHIP,ATTACK_GROUND) for o in group['route']):
                return []
        if command == EXIT_FIGHT and not group.get('intercept'):
            return []
        state = group['state']
        if state not in (PREPARING, READY, IN_LAUNCH_QUEUE, LAUNCHING, FLY):
            return []
        if (command==LAUNCH and (state not in (PREPARING,READY) or 'order' in group)
                or command==LAND and state!=FLY):
            return []
        if group.get('fuel_warning') and state == FLY and command != LAND:
            return []
        route = group['route']
        if group.get('lock') and not append and command != EXIT_FIGHT:
            return []
        if append and (len(route) >= MAX_ORDERS or route and route[-1]['id'] == LAND):
            return []
        out = [message(26, fixed=True)]
        if not append:
            self._clear_route(w, out, group)
            self._stop_fight(w, out, group)
        if state == READY:
            self._enqueue(w, out, group, LAUNCHING, self._order(w, out, group, LAUNCH, None))
        elif state == PREPARING and 'order' not in group:
            # The 1219756 UI permits a launch or attack during service. Keep
            # the crew timer running and defer joining the launch queue.
            group['order'] = self._order(w,out,group,LAUNCH,None)['uniqueID']
        if command != LAUNCH:
            route.append(self._order(w, out, group, command, goal))
            if state == FLY and len(route) == 1:
                group['sample'] = self.clock
        return out

    def _loops_back(self, group, key):
        pending, seen = [key], set()
        while pending:
            key = pending.pop()
            if key == group['plane_id']:
                return True
            friend = self._friend(key)
            if key not in seen and friend:
                seen.add(key)
                pending.extend(o['primaryGoal']['id'] for o in friend.get('route',())
                               if o['primaryGoal']['type'] == FRIEND_PLANE)
        return False

    def handle(self, w, method, raw, feedback=False):
        """Consume UI map and deck actions. Selection is local."""
        if not self.started or method not in (ASSIGN_ORDER, CHANGE_GOAL, CANCEL_ALL, REMOVE_ORDER):
            return None
        sizes = {ASSIGN_ORDER: (4, 27), CHANGE_GOAL: (26,), CANCEL_ALL: (1,), REMOVE_ORDER: (2,)}[method]
        # The native cell payload includes the 4-byte target before arguments.
        # Also accept the argument slice when the caller has removed it.
        if len(raw) - 4 in sizes and raw[:4] == '\0' * 4:
            raw = raw[4:]
        if len(raw) not in sizes or ord(raw[0]) >= len(self.groups):
            return None
        group = self.groups[ord(raw[0])]
        if method == ASSIGN_ORDER:
            command = ord(raw[1])
            result = self._assign(w, group, command, raw)
            # Only mapped orders need this click response. Launch and recall
            # without a goal already have feedback from the deck controller.
            if feedback and len(raw)==27 and command in (
                    ATTACK_GROUND,ATTACK_SHIP,ATTACK_PLANE,ESCORT_PLANE,ESCORT_SHIP,
                    FOLLOW_PLANE,FOLLOW_SHIP,MOVE_TO):
                if not result:
                    print('ocean order rejected',group['index'],command,group['state'])
                status = w.method('Avatar','receive_assignOrderStatus',[group['index'],command,bool(result)])
                return (result or [message(26,fixed=True)])+[status]
            return result
        out = [message(26, fixed=True)]
        if method in (CHANGE_GOAL, REMOVE_ORDER):
            key = ord(raw[1])
            order = next((o for o in group['route'] if o['uniqueID'] == key), None)
            if method == CHANGE_GOAL:
                goal = self._goal(raw[2:])
                if not order or order['id'] not in (MOVE_TO,ATTACK_GROUND,ATTACK_SHIP):
                    return None
                previous = order['primaryGoal']
                if (not goal or group.get('lock') and order is group['route'][0] or
                        goal['type'] != previous['type'] or
                        goal['type'] != POINT and goal['id'] != previous['id']):
                    # A drag can arrive just after the attack locks. Echo
                    # the original marker so the UI can leave its wait state.
                    if feedback:
                        return out+[w.method('Avatar','receive_squadronChangeOrderGoal',
                                             [group['index'],key,previous])]
                    return None
                order['primaryGoal'] = goal
                if order is group['route'][0]:
                    group.pop('side',None)
                    group.pop('bearing',None)
                out.append(w.method('Avatar', 'receive_squadronChangeOrderGoal', [group['index'], key, goal]))
                return out
            if order:
                if order is group['route'][0]:
                    if group.get('lock'):
                        return []
                    self._end_action(w, out, group)
                group['route'].remove(order)
                out.append(w.method('Avatar', 'receive_cancelOrder', [group['index'], key]))
                return out
            if group.get('order') != key:
                return None
        if method == CANCEL_ALL and group.get('lock'):
            return []
        if method == CANCEL_ALL or group['state'] in (IN_LAUNCH_QUEUE,PREPARING):
            self._clear_route(w, out, group)
            self._stop_fight(w, out, group)
        if group['state']==PREPARING and 'order' in group:
            self._pop(w,out,group,CANCELED)
            return out
        changes = {IN_LAUNCH_QUEUE: (LAUNCHING, READY), IN_LAND_QUEUE: (LANDING, FLY)}
        if group['state'] not in changes:
            return out if len(out) > 1 else None
        stage, previous = changes[group['state']]
        self.queue[stage].remove(group)
        self._pop(w, out, group, CANCELED)
        self._state(w, out, group, previous)
        if previous == FLY:
            group['sample'] = self.clock
        return out

    def _stop_fight(self, w, out, group):
        if not group.get('intercept'):
            return
        group['intercept'] = None
        key = group['plane_id']
        out.extend([w.method('Avatar','receive_targetID',[key,0,False]),
                    w.method('Avatar','receive_squadronAttackPlaneState',[group['index'],0.,group['ammo']]),
                    w.method('Avatar','receive_squadronFormation',[key,FORM_MOVE])])

    def _end_action(self, w, out, group):
        self._stop_fight(w,out,group)
        strike = group.pop('strike',None)
        if strike and group['kind']=='Dive':
            out.append(w.method('Avatar','onChatMessage',[0,'offline_dive','',str(group['plane_id'])]))
        if strike and strike['phase']=='strafe':
            # Also reset the UI rate on destruction during the run.
            self._spend(w,out,group,group['ammo'] if group['ammo']<1e-6 else 0.)
        group.pop('side',None)
        group.pop('bearing',None)
        if group.pop('approaching',False):
            out += [w.method('Avatar','receive_squadronNotify',[group['index'],END_ATTACK]),
                    w.method('Avatar','receive_squadronFormation',[group['plane_id'],FORM_MOVE])]
        group['lock'] = None

    def _finish_order(self, w, out, group, status=SUCCEEDED):
        self._end_action(w,out,group)
        group['route'].pop(0)
        out.append(w.method('Avatar','receive_squadronPopOrder',[group['index'],status]))

    def _recall(self, w, out, group):
        self._clear_route(w,out,group)
        self._stop_fight(w,out,group)
        group['route'].append(self._order(w,out,group,LAND,None))

    def _service(self, w, out, group, destroyed=False):
        """Rebuild from the matching species reserve once, also for partial groups."""
        group.pop('aa_credit',None)
        group.pop('passive_credit',None)
        group.pop('strafe_damage',None)
        kind = group['kind']
        fill = min(group['maximum'] - group['count'], self.pool[kind])
        self.pool[kind] -= fill
        group['count'] += fill
        group['pos'] = self.position
        group['loaded'] = kind != 'Fighter' and group['count'] > 0
        group['ammo'] = group['params']['ammo']
        _active(w,out,group,False)
        if not group['count']:
            self._state(w,out,group,DISBANDED)
        elif fill or group['spent'] or group['count'] < group['maximum']:
            seconds = group['params']['service'] * group['count'] * self.prep_factor
            if self.command and 23 in self.skills:
                seconds *= reload_bonus(self.skills,self.command.hp,self.command.full)
            if self.burning and 29 in self.skills:
                seconds *= self.skills[29]['burnTimePenalty']
            if destroyed:
                seconds *= group['params']['penalty']
            group['ready_at'] = self.clock + seconds
            self._state(w,out,group,PREPARING)
        else:
            self._state(w,out,group,READY)

    def _air_loss(self,w,out,group,attacker):
        if self.fleet_air:
            by_ship = attacker in self.fleet_air.duel.fleet.ships
        else:
            by_ship = attacker == self.enemy_id or self.ship_contacts and attacker in self.ship_contacts()
        reason = BY_SHIP if by_ship else BY_FIGHTER
        if group['count']==1:
            self._end_action(w,out,group)
            if self.threat is group:
                self._threat(w,out,None)
        out.append(w.method('Avatar','receive_planeDeath',[group['plane_id'],reason,attacker]))
        self.lost += 1
        self.losses[(group['kind'],'ship' if reason==BY_SHIP else 'fighter')] += 1
        self.plane_loss_attackers[(attacker,group['kind'],reason)] += 1
        group['count'] -= 1
        if not group['count']:
            # The native dead-state callback already empties this squad's orders.
            group['route'][:] = []
            group.pop('approaching',None)
            group.update(lock=None, intercept=None)
            self._forget_target(w,out,group['plane_id'])
            self._service(w,out,group,True)

    def _spend(self,w,out,group,quantity,rate=0.):
        group['spent'] = True
        group['ammo'] = max(0.,group['ammo']-quantity)
        fighting = bool(group['ammo'] and (group.get('intercept') or rate))
        out.append(w.method('Avatar','receive_squadronAttackPlaneState',
                            [group['index'],rate if fighting else 0.,group['ammo']]))

    def _threat(self,w,out,target):
        if self.threat is target:
            return
        key = self.patrol['plane_id']
        if self.threat:
            out.append(w.method('Avatar','notifyStopAttackPlane',[self.threat['index'],key,1]))
            if self.threat['kind']!='Fighter':
                out.append(w.method('Avatar','receive_squadronUpdatePassiveAura',
                                    [self.threat['plane_id'],False]))
        self.threat = target
        if target:
            # Count time in contact, not time since this patrol spawned. A
            # brief crossing or a switch of targets cannot cause an instant loss.
            self.patrol['next_loss'] = self.clock + 4.*vitality_factor(target)
            out.append(w.method('Avatar','notifyStartAttackPlane',[target['index'],key,1]))
            if target['kind']!='Fighter':
                out.append(w.method('Avatar','receive_squadronUpdatePassiveAura',
                                    [target['plane_id'],True]))

    def _forget_target(self,w,out,key,destroyed=True):
        # IDs are reused on later departures. Do not let a pending order
        # pick up an unrelated patrol or the next sortie of a landed squad.
        for g in self.groups:
            if g.get('intercept') == key:
                self._stop_fight(w,out,g)
            for order in g['route'][:]:
                goal = order['primaryGoal']
                if goal['type'] not in (FRIEND_PLANE,ENEMY_PLANE) or goal['id'] != key:
                    continue
                if g['state'] == FLY and order is g['route'][0]:
                    status = SUCCEEDED if destroyed and order['id']==ATTACK_PLANE else CANCELED
                    self._finish_order(w,out,g,status)
                else:
                    g['route'].remove(order)
                    out.append(w.method('Avatar','receive_cancelOrder',[g['index'],order['uniqueID']]))

    def _patrol_loss(self,w,out,attacker,count=1):
        patrol = self.patrol
        reason = BY_SHIP if attacker==self.owner or self.ship_contacts and attacker in self.ship_contacts() else BY_FIGHTER
        for _ in xrange(min(count,patrol['count'])):
            if patrol.get('published',True):
                out.append(w.method('Avatar','receive_planeDeath',[patrol['plane_id'],reason,attacker]))
            self.plane_kills[(attacker,'FloatFighter' if self.patrol_spec else patrol.get('kind','Fighter'),reason)] += 1
            if attacker==self.owner or attacker&0xffffffff==self.owner:
                self.down += 1
                if reason==BY_SHIP:
                    self.down_by_ship += 1
            patrol['count'] -= 1
        if not patrol['count']:
            self._end_patrol(w,out)

    def _end_patrol(self,w,out):
        key = self.patrol['plane_id']
        published = self.patrol.get('published',True)
        self._threat(w,out,None)
        for c in self.catapults:
            c._stop(w,out)
        if self.aa_goal==key:
            self.aa_goal = 0
        self.patrol = None
        self.patrol_at = self.clock + (self.patrol_spec['reloadTime'] if self.patrol_spec else 60.)
        self._forget_target(w,out,key)
        self._track(w,out,self.owner,0)
        if published:
            out += [w.method('Avatar','receive_removeMinimapSquadron',[key]),
                    w.method('Avatar','receive_removeSquadron',[key])]

    def _sync_patrol_visibility(self,w,out):
        patrol = self.patrol
        if not patrol or not self.can_see_patrol:
            return
        visible = bool(self.can_see_patrol(patrol))
        if patrol.get('visibility_sample')!=visible:
            print('ocean plane vision',round(self.clock,2),patrol['plane_id'],'visible',int(visible))
            patrol['visibility_sample'] = visible
        if patrol.get('published',True)==visible:
            return
        patrol['published'] = visible
        if visible:
            _reveal(w,out,patrol)
        else:
            self._forget_target(w,out,patrol['plane_id'],False)
            out += [w.method('Avatar','receive_removeMinimapSquadron',[patrol['plane_id']]),
                    w.method('Avatar','receive_removeSquadron',[patrol['plane_id']])]
            patrol['registered'] = False

    def _surface_patrol(self,w,out):
        """An equipped cruiser can cover its own ship with one float fighter."""
        if not self.enemy_position:
            return
        if not self.patrol:
            if self.clock<self.patrol_at or not self.patrol_charges:
                return
            spec = self.patrol_spec
            params = FLIGHT_DATA['floatplanes'][str(spec['plane'])]
            if self.patrol_charges>0:
                self.patrol_charges -= 1
            height = params['height']
            start = shift(self.enemy_position,self.enemy_yaw,4.,0.,height)
            self.patrol = dict(plane_id=(1<<32)|self.enemy_id,icon=spec['plane'],pos=start,
                               yaw=self.enemy_yaw,team=1,loaded=False,count=1,kind='Fighter',
                               sample=self.clock,height=height,params=params,exposure=0.,
                               until=self.clock+spec['workTime'],published=self.can_see_patrol is None)
            _active(w,out,self.patrol,True)
            _path(w,out,self.patrol,shift(start,self.enemy_yaw,3.,0.,height),.3)
        patrol = self.patrol
        if self.clock>=patrol['until']:
            self._end_patrol(w,out)
            return
        dt = min(.5,self.clock-patrol['sample'])
        if dt<SAMPLE_INTERVAL:
            return
        patrol['sample'] = self.clock
        p = patrol['params']
        target = next((c.group for c in self.catapults if c.group['state']==FLY),None)
        if target and target['state']==FLY and _distance(target['pos'],self.enemy_position)<=135.:
            goal = shift(target['pos'],self.clock,4.)
        else:
            target = None
            goal = shift(self.enemy_position,self.clock*p['spin']*SCALE/p['radius'],p['radius'])
        end,_ = _advance(patrol,goal,p['move']*SCALE*dt,patrol['height'])
        _path(w,out,patrol,end,dt)
        self._threat(w,out,target if target and _distance(end,target['pos'])<=18. else None)
        if self._defend(w,out,dt):
            return
        if self.threat and self.clock>=patrol['next_loss']:
            self._threat(w,out,None)
            self.float_loss(w,out,target,patrol['plane_id'],BY_FIGHTER,'float')

    def _defend(self,w,out,dt):
        patrol = self.patrol
        if self.ship_contacts:
            params = patrol.get('params') or FLIGHT_DATA['planes'].get(str(patrol['icon']),{})
            vitality = params.get('vitality',0.)
            if not vitality:
                return False
            damage = Counter()
            for identity,ship in sorted(self.ship_contacts().items()):
                active = ship['alive'] and ship['team']==0 and (identity!=self.owner or self.aa)
                if active:
                    gap = _distance(patrol['pos'],ship['position'])
                    for aura in ship['aa']:
                        if gap<=aura['range']:
                            if identity!=self.owner:
                                factor = self.ai_aa_multiplier
                            else:
                                factor = self.instruction_aa*(max(1.,self.aa_factor) if aura['defensive'] else 1.)
                                if self.aa_goal==patrol['plane_id']:
                                    factor *= aura.get('manual',1.)
                            damage[identity] += dt*aura['strength']*factor/vitality
            for identity in _aa_attrition(patrol,damage):
                self._patrol_loss(w,out,identity)
                if self.patrol is None:
                    return True
            return False
        gap = _distance(patrol['pos'],self.position)
        if self.aa and gap<self._aa_radius(self.owner):
            factor = self.skills.get(1,{}).get('airDefenceEfficiencyCoefficient',1.)
            if self.aa_goal==patrol['plane_id'] and 27 in self.skills:
                zones = [a for a in self.aa_components if gap<=a['range']]
                total = sum(a['strength'] for a in zones)
                if total:
                    factor *= sum(a['strength']*a.get('manual',1.) for a in zones)/total
            patrol['exposure'] += dt*max(1.,self.aa_factor)*self.instruction_aa*factor
            if patrol['exposure']>=4.:
                patrol['exposure'] -= 4.
                self._patrol_loss(w,out,self.owner)
                return self.patrol is None
        else:
            patrol['exposure'] = 0.
        return False

    def _opposition(self,w,out,dt):
        """A single scripted air patrol is attached to the local opponent.

        Only carrier matches create it. It has its own team, models, path
        and finite strength, and never uses a player's hangar slot.
        """
        if not self.enemy_position:
            return
        if self.patrol is None and self.clock >= self.patrol_at:
            fighter = next(g for g in self.groups if g['kind']=='Fighter')
            pos = shift(self.enemy_position,0.,25.,0.,fighter['height'])
            self.patrol = dict(plane_id=(1<<32)|self.enemy_id,icon=fighter['icon'],
                               pos=pos, yaw=0., team=1, loaded=False, count=3, kind='Fighter',
                               sample=self.clock, exposure=0.,
                               height=fighter['height'],published=self.can_see_patrol is None)
            _active(w,out,self.patrol,True)
            _path(w,out,self.patrol,shift(pos,0.,3.,0.,fighter['height']),.3)
        patrol = self.patrol
        flying = [g for g in self.groups if g['state']==FLY and g['count']]
        for g in flying if not self.ship_contacts else []:
            if _distance(g['pos'],self.enemy_position) < self._aa_radius(self.enemy_id):
                g['exposure'] += dt*self.ai_aa_multiplier/vitality_factor(g)
                if g['exposure'] >= 5.:
                    g['exposure'] -= 5.
                    self._air_loss(w,out,g,self.enemy_id)
            else:
                g['exposure'] = max(0.,g['exposure']-dt)
        if not patrol or self.clock - patrol['sample'] < SAMPLE_INTERVAL:
            return
        delta = self.clock - patrol['sample']
        patrol['sample'] = self.clock
        targets = [g for g in flying if g['state']==FLY and
                   _distance(g['pos'],self.enemy_position)<135.]
        if targets:
            target = min(targets,key=lambda g:_distance(patrol['pos'],g['pos']))
            goal = shift(target['pos'],self.clock,5.)
        else:
            target = None
            goal = shift(self.enemy_position,self.clock*.21,55.)
        end,_ = _advance(patrol,goal,14.*delta,patrol['height'])
        _path(w,out,patrol,end,min(delta,.5))
        self._threat(w,out,target if target and _distance(end,target['pos'])<20. else None)
        if self._defend(w,out,min(.5,delta)):
            return
        if self.threat:
            losses = _return_fire(target,patrol,min(.5,delta))
            if losses:
                self._patrol_loss(w,out,target['plane_id'],losses)
                if not self.patrol:
                    return
        if self.threat and self.clock>=patrol['next_loss']:
            guarded = any(g.get('intercept') and _distance(end,g['pos'])<25. for g in flying)
            patrol['next_loss'] = self.clock + (7. if guarded else 6.)*vitality_factor(target)
            if not guarded:
                self._air_loss(w,out,target,patrol['plane_id'])

    def _fleet_aa(self,w,out,dt):
        flying = [g for g in self.groups if g['state']==FLY and g['count']]
        flying.extend(c.group for c in self.catapults if c.group['state']==FLY)
        damage = dict((g['plane_id'],Counter()) for g in flying)
        for identity,ship in sorted(self.ship_contacts().items()):
            if not ship['alive'] or ship['team']!=1:
                continue
            for aura in ship['aa']:
                eligible = [g for g in flying if _distance(g['pos'],ship['position'])<=aura['range']]
                if not eligible:
                    continue
                # One aura has one native target slot; do not duplicate its
                # full strength on every squadron inside the same radius.
                group = min(eligible,key=lambda g:(_distance(g['pos'],ship['position']),g['plane_id']))
                vitality = group['params'].get('vitality',0.)
                if returning(group):
                    vitality *= group['params'].get('returnHealth',1.)
                if vitality:
                    damage[group['plane_id']][identity] += dt*aura['strength']*self.ai_aa_multiplier/vitality
        for group in flying:
            ledger = group.get('aa_credit')
            if ledger and self.aircraft_recovery:
                recovery = max(0.,1.-dt*self.aircraft_recovery*group['count']/sum(ledger.values())) if any(ledger.values()) else 0.
                for identity in ledger:
                    ledger[identity] *= recovery
            if self.aircraft_health_factor!=1.:
                for identity in damage[group['plane_id']]:
                    damage[group['plane_id']][identity] /= self.aircraft_health_factor
            for identity in _aa_attrition(group,damage[group['plane_id']]):
                if group['state']!=FLY:
                    break
                if self.catapult and 'route' not in group:
                    self.float_loss(w,out,group,identity,BY_SHIP,'ship')
                    break
                print('ocean AA',round(self.clock,2),identity,'squadron',group['index'],
                      'strength',round(damage[group['plane_id']].get(identity,0.)*group['params'].get('vitality',0.)/max(dt,1e-6),4),
                      'vitality',group['params'].get('vitality',0.))
                self._air_loss(w,out,group,identity)

    def _intercept(self,w,out,group,dt):
        route = group['route']
        order = route[0]['id'] if route else None
        patrol = self._air_target(group,route[0]['primaryGoal']['id'] if order==ATTACK_PLANE else None)
        if order==ATTACK_PLANE and not patrol:
            self._finish_order(w,out,group,CANCELED)
            return True
        engage = patrol and group['ammo']>0 and (order==ATTACK_PLANE or
            order in (None,ESCORT_SHIP,ESCORT_PLANE) and _distance(group['pos'],patrol['pos'])<48.)
        if not engage:
            self._stop_fight(w,out,group)
            return False
        if group.get('intercept') and group['intercept']!=patrol['plane_id']:
            self._stop_fight(w,out,group)
        pos, _ = _advance(group,shift(patrol['pos'],self.clock,5.),group['params']['move']*SCALE*dt,
                          group['height'])
        _path(w,out,group,pos,min(dt,.5))
        if _distance(pos,patrol['pos'])>16.:
            self._stop_fight(w,out,group)
            return True
        if not group.get('intercept'):
            group['intercept'] = patrol['plane_id']
            group['next_air'] = self.clock + 1.5*vitality_factor(patrol)/fighter_factor(group,patrol)
            out += [w.method('Avatar','receive_targetID',[group['plane_id'],patrol['plane_id'],False]),
                    w.method('Avatar','receive_squadronFormation',[group['plane_id'],FORM_FIGHT]),
                    w.method('Avatar','receive_squadronAttackPlaneState',
                        [group['index'],group['params']['ammo']*.12,group['ammo']])]
        if self.fleet_air:
            losses = _return_fire(patrol,group,dt)
            if losses:
                self.fleet_air.loss(out,group,patrol['plane_id'],losses)
                if group['state']!=FLY:
                    return True
        if self.clock>=group['next_air']:
            group['next_air'] = self.clock + 2.*vitality_factor(patrol)/fighter_factor(group,patrol)
            cost = group['params']['ammo']/self.skills.get(11,{}).get('fightersAmmunitionCoefficient',1.)
            self._spend(w,out,group,cost*.18,cost*.09)
            self._engagement_loss(w,out,patrol,group['plane_id'])
            if group['ammo']<=0.:
                self._recall(w,out,group)
        return True

    def _lead(self,group,goal):
        # A user angle points from the goal back towards the approach.
        # A value of 255 requests the native automatic direction.
        manual = goal['type']==POINT
        ship = None if manual else self._ship(goal['id'])
        target = goal['position'] if manual else ship['position'] if ship else None
        if not manual and (not ship or not ship['visible'] or not ship['alive']):
            return None
        if target is None:
            return None
        params = group['params']
        torpedo = group['kind']=='Bomber'
        offset = (params['aimedDrop'] if manual else None) or params['drop']
        if torpedo:
            delay = offset / (params['speed']*SCALE)
        else:
            delay = (params['manual'] if manual else None) or params['delay']
        if goal['angle']!=255:
            yaw = goal['angle']*2.*math.pi/255.+math.pi
        elif not manual and torpedo:
            # m923f4c55.getInitTorpedoAttackDir: keep the selected side while
            # a moving marker updates. Recalculate it on an explicit edit.
            speed = math.hypot(*ship['velocity'])
            angle = math.pi*(.5-.25*min(1.,speed/(15.*SCALE)))
            if 'side' not in group:
                bearing = direction(target,group['pos'])-ship['yaw']
                group['side'] = 1 if math.sin(bearing)>=0. else -1
            yaw = ship['yaw']+angle*group['side']+math.pi
        else:
            # A nearby click may already be inside the approach circle.
            # Preserve its bearing as the formation moves out to enter.
            yaw = group.setdefault('bearing',direction(group['pos'],target))
        if not manual:
            vx,vz = ship['velocity']
            travel = max(0.,params['entry'][0]-offset)/(params['attack']*SCALE)
            lead = delay+travel
            if not torpedo:
                lead += params['releaseTime'][0]+params['interval'][0]*((group['count']-1)//2)
            target = self._inside_map((target[0]+vx*lead,0.,target[2]+vz*lead))
        return shift(target,yaw,-offset),target,yaw,delay

    def _prime(self,w,out,group):
        """Leave an animation window between targeting and physical release.

        The 1219756 BombingPlaneAction only starts on an update with
        hasBomb=False AND bombingPoints nonempty. Sending FORM_MOVE or
        startBombing in that same batch can consume the points first.
        """
        release,target,yaw,delay = group['lock']
        s = group['strike']
        kind = group['kind']
        params = group['params']
        manual,key,count = s['manual'],group['plane_id'],group['count']
        if kind=='Fighter':
            duration = min(params['strafeTime'],group['ammo']/params['strafeCost'])
            print('ocean strafe',round(self.clock,2),group['index'],'begin',
                  round(group['ammo'],4),round(duration,3))
            s.update(phase='strafe',until=self.clock+duration,last=self.clock)
            out += [w.method('Avatar','receive_squadronFormation',[key,FORM_STRAFE]),
                    w.method('Avatar','receive_squadronAttackPlaneState',
                             [group['index'],params['strafeCost'],group['ammo']])]
            return
        group.update(loaded=False,spent=True)
        # The dive reticle locks at entry. Losing or gaining a fighter
        # during the final approach must not silently resize that ellipse.
        disrupted = s.get('disrupted',self.threat is group or bool(group.get('attackers')))
        s['disrupted'] = disrupted
        eff_manual = 1 if self.aim_auto else manual
        eff_disrupted = bool(disrupted and self.aim_disrupt>0.)
        if kind=='Dive':
            points = _dive_pattern(target,yaw,params,eff_manual,count,disrupted,
                                   self.aim_disrupt,self.aim_scale)
            out.append(w.method('Avatar','receive_prepareBombing',[key,eff_disrupted,eff_manual,points]))
        else:
            points,s['aims'] = _torpedo_pattern(release,yaw,params,eff_manual,count,disrupted,
                                                self.aim_disrupt,self.aim_scale)
            out.append(w.method('Avatar','receive_startTorpedo',[key,eff_disrupted,eff_manual,points]))
        out.append(w.method('Avatar','receive_bombDropped',[key]))
        s.update(phase='dropping',points=points,eff_manual=eff_manual,eff_disrupted=eff_disrupted,
                 until=self.clock+params['releaseTime'][manual])

    def _release(self,w,out,group):
        release,target,yaw,delay = group['lock']
        s = group['strike']
        manual,key,index = s['manual'],group['plane_id'],group['index']
        params,count = group['params'],group['count']
        points = s['points'][:count]
        interval = params['interval'][manual]
        # The two vectors freeze the target marker, not the flight path.
        # FinishBombingPlaneAction reads points on the formation transition.
        form = FORM_MANUAL_EXIT if manual else FORM_EXIT
        out.append(w.method('Avatar','receive_squadronFormation',[key,form]))
        if group['kind']=='Dive':
            if len(points)!=len(s['points']):
                out.append(w.method('Avatar','receive_prepareBombing',
                                    [key,s.get('eff_disrupted',s['disrupted']),s.get('eff_manual',manual),points]))
            out.append(w.method('Avatar','receive_startBombing',[key,(0.,0.,0.)]))
            if self.effects:
                damage = max(1,int(.245*s.get('target_full',self.enemy_full)/group['maximum']))
                self.effects.drops(self.clock,self.owner,points,delay,damage,params['item'],interval)
        elif self.effects:
            out += self.effects.trails(self.clock,self.owner,release,yaw,params['item'],
                   params['speed']*SCALE,params['arming'],count,params['damage'],0.,'air',params['range'],points,s['aims'])
        out.append(w.method('Avatar','receive_squadronDropBombs',[index,s['locked_pos'],s['velocity']]))
        print('ocean release',round(self.clock,2),index,group['kind'],count,'manual' if manual else 'auto')
        # Wait for the last plane, including a full update for short bursts.
        s.update(phase='exit',remaining=params['exitDistance'][manual],
                 until=self.clock+max(.5,.1+interval*(count-1)))

    def _after_attack(self,w,out,group):
        self._finish_order(w,out,group)
        if group['fuel_warning'] or group['kind']=='Fighter' and group['ammo']<=0.:
            self._recall(w,out,group)
        elif not group['route'] and group['kind']!='Fighter':
            self._recall(w,out,group)

    def _continue_attack(self,w,out,group,dt):
        s,params = group['strike'],group['params']
        release,target,yaw,_ = group['lock']
        manual = s['manual']
        if s['phase']=='strafe':
            seconds = max(0.,min(self.clock,s['until'])-s['last'])
            s['last'] = self.clock
            start = group['pos']
            advance = params['strafeSpeed']*SCALE*seconds
            pos = shift(start,yaw,advance,0.,params['height'][1])
            _path(w,out,group,pos,min(dt,.5),yaw)
            self._spend(w,out,group,seconds*params['strafeCost'],params['strafeCost'])
            for patrol in self._opposing_groups():
                exposure = _strafe_exposure(start,yaw,patrol['pos'],advance,seconds,params['area'])
                defender = patrol.get('params') or FLIGHT_DATA['planes'].get(str(patrol['icon']),{})
                vitality = defender.get('vitalityAir',0.)
                if returning(patrol):
                    vitality *= defender.get('returnHealth',1.)
                if exposure and vitality>0.:
                    # Deterministic local attrition, rather than two guaranteed
                    # kills on a single contact. Keep fractional exposure on the
                    # patrol across bursts and use this aircraft's own values.
                    damage = patrol.get('strafe_damage',0.)
                    damage += exposure*group['count']*params['aura']*params['strafeAura']*fighter_factor(group,patrol)/vitality
                    count = min(patrol['count'],int(damage+1e-9))
                    patrol['strafe_damage'] = damage-count
                    if count:
                        print('ocean strafe hit',round(self.clock,2),group['index'],count,
                              round(exposure,4),round(group['ammo'],4))
                        self._engagement_loss(w,out,patrol,group['plane_id'],count)
            if self.clock>=s['until'] or group['ammo']<=0.:
                print('ocean strafe',round(self.clock,2),group['index'],'end',round(group['ammo'],4))
                self._after_attack(w,out,group)
            return
        if s['phase']=='dropping':
            fraction = min(1.,dt/max(dt,s['until']-self.clock+dt))
            end = target if group['kind']=='Dive' else s['center']
            pos,_ = _advance(group,end,_distance(group['pos'],end)*fraction,
                             max(2.,params['height'][manual]*.4))
            _path(w,out,group,pos,min(dt,.5),yaw)
            if self.clock>=s['until']:
                self._release(w,out,group)
            return
        if s['phase']=='exit':
            length = min(s['remaining'],dt*params['move']*SCALE)
            if length:
                height = group['pos'][1]+(params['exitHeight'][manual]-group['pos'][1])*length/s['remaining']
                pos = shift(group['pos'],yaw,length,0.,height)
                _path(w,out,group,pos,min(dt,.5),yaw)
                s['remaining'] -= length
            if self.clock>=s['until'] and not s['remaining']:
                self._after_attack(w,out,group)
            return
        # Locked final leg. The target and direction are immutable here.
        pos,arrived = _advance(group,s['prime'],params['attack']*SCALE*dt,params['height'][manual])
        if pos!=group['pos']:
            _path(w,out,group,pos,min(dt,.5),yaw)
        if arrived:
            self._prime(w,out,group)

    def _attack(self,w,out,group,dt):
        if group.get('strike'):
            self._continue_attack(w,out,group,dt)
            return
        order = group['route'][0]
        plan = self._lead(group,order['primaryGoal'])
        fighter = group['kind']=='Fighter'
        if plan is None or not (group['loaded'] or fighter and group['ammo']>0.):
            self._finish_order(w,out,group,CANCELED)
            return
        key,index = group['plane_id'],group['index']
        if not group.get('approaching'):
            group['approaching'] = True
            out += [w.method('Avatar','receive_squadronFormation',[key,FORM_APPROACH]),
                    w.method('Avatar','receive_squadronNotify',[index,START_ATTACK])]
        release,target,yaw,delay = plan
        manual = order['id']==ATTACK_GROUND
        params = group['params']
        rate = params['attack']*SCALE
        # getPlanePos adds the formation's forward offset to the path.
        # Offset the full final leg, keeping the actual drop on the overlay.
        origin = FORMATION_ORIGIN if group['kind']=='Bomber' else 0.
        entry = shift(target,yaw,-params['entry'][manual]-origin)
        pos,arrived = _advance(group,entry,rate*dt,group['height'])
        if pos!=group['pos']:
            _path(w,out,group,pos,min(dt,.5))
        if not arrived:
            return
        group['lock'] = plan
        ship = None if manual else self._ship(order['primaryGoal']['id'])
        vx,vz = (0.,0.) if manual else ship['velocity']
        center = shift(release,yaw,-origin)
        prime = center
        if group['kind']=='Bomber':
            prime = shift(center,yaw,-min(_distance(entry,center),params['releaseTime'][manual]*rate))
        group['strike'] = dict(phase='locked',manual=manual,prime=prime,center=center,
                             locked_pos=target if manual or group['kind']=='Dive' else ship['position'],
                             target_full=self.enemy_full if manual else ship['full'],
                             velocity=(0.,0.,0.) if manual else (vx,0.,vz))
        if group['kind']=='Dive':
            disrupted = self.threat is group or bool(group.get('attackers'))
            group['strike']['disrupted'] = disrupted
            # The native lock notice carries no coordinates. Send the
            # committed centre and approach angle to this order before
            # its first locked draw, using the local HUD channel.
            marker = '%d|%d|%.9g|%.9g|%.9g|%d' % (
                key,order['uniqueID'],target[0],target[2],yaw-math.pi,int(disrupted))
            out.append(w.method('Avatar','onChatMessage',[0,'offline_dive','',marker]))
        form = FORM_STRAFE_ENTRY if fighter else (FORM_MANUAL if manual else FORM_DROP)
        out += [w.method('Avatar','receive_squadronNotify',[index,LOCK_ATTACK]),
                w.method('Avatar','receive_squadronFormation',[key,form])]

    def _move(self, w, out, group):
        """Keep the scene path and minimap in sync, including idle orbits."""
        dt = self.clock - group['sample']
        route = group['route']
        if dt < SAMPLE_INTERVAL:
            return
        group['sample'] = self.clock
        if group['state'] == FLY:
            if self.effects and self.clock >= group['fuel_until']:
                if not group['fuel_warning']:
                    group['fuel_warning'] = True
                    out.append(w.method('Avatar','receive_squadronNotify',[group['index'],1]))
                if not group['lock'] and (not route or route[0]['id'] != LAND):
                    self._recall(w,out,group)
            if group['kind']=='Fighter' and self._intercept(w,out,group,dt):
                return
        if not route:
            # Continue flying after a launch hotkey, arrival or cancellation.
            # Use a tangent circle so the first segment starts at the last
            # position and heading instead of snapping to a parking point.
            holding = group['state'] == IN_LAND_QUEUE
            radius = 19. if holding else group['radius']
            angle = group['yaw']
            yaw = (angle + dt * group['spin'] * .09 / radius) % (2 * math.pi)
            x, y, z = group['pos']
            height = APPROACH_HEIGHT if holding else min(group['height'], y + dt * 3.)
            end = (x + radius * (math.cos(angle) - math.cos(yaw)), height,
                   z + radius * (math.sin(yaw) - math.sin(angle)))
            _path(w, out, group, end, min(dt, .5), yaw)
            return
        order = route[0]
        goal = order['primaryGoal']
        if order['id'] in (ATTACK_GROUND, ATTACK_SHIP):
            self._attack(w,out,group,dt)
            return
        escort = order['id'] in (ESCORT_SHIP,FOLLOW_SHIP,ESCORT_PLANE,FOLLOW_PLANE)
        if order['id'] == LAND:
            target = _ahead(self.position, self.yaw, -APPROACH_DISTANCE, APPROACH_HEIGHT)
        elif goal['type'] == FRIEND_PLANE:
            friend = self._friend(goal['id'])
            if not friend:
                self._finish_order(w,out,group,CANCELED)
                return
            target = friend['pos']
        elif goal['type'] == OWN_SHIP:
            target = self.position
        elif goal['type'] in (ENEMY_SHIP,FRIEND_SHIP):
            ship = self._ship(goal['id'])
            target = ship['position'] if ship and ship['alive'] and ship['visible'] else None
        else:
            target = goal['position']
        if target is None:
            self._finish_order(w,out,group,CANCELED)
            return
        if escort and len(route)==1:
            # Orbit the moving escort subject instead of dropping the order
            # at its old coordinates or parking a stationary fighter.
            target = shift(target,self.clock*.36 + group['index'],16.)
        if escort:
            rate = group['params']['escort'] * SCALE
        elif self.effects:
            rate = group['params']['loaded' if group['loaded'] else 'move'] * SCALE
            if returning(group):
                rate *= group['params'].get('returnSpeed',1.)
        else:
            rate = FLIGHT_RATE
        height = target[1] if order['id'] == LAND else group['height']
        pos,arrived = _advance(group,target,rate*dt,height)
        if pos != group['pos']:
            _path(w, out, group, pos, min(dt, .5))
        if not arrived or escort and len(route)==1:
            return
        if order['id'] == LAND:
            route.pop(0)
            self._enqueue(w, out, group, LANDING, order)
            self._forget_target(w,out,group['plane_id'])
        else:
            self._finish_order(w,out,group)
            if not route and not group['loaded'] and group['kind']!='Fighter' and group['spent']:
                self._recall(w,out,group)

    def _update_deck(self,w,out):
        for group in self.groups:
            if group['state']==PREPARING and self.clock >= group['ready_at']:
                if 'order' in group:
                    self._state(w,out,group,IN_LAUNCH_QUEUE)
                    self.queue[LAUNCHING].append(group)
                else:
                    self._state(w,out,group,READY)
        for stage, finished in ((LAUNCHING, FLY), (LANDING, READY)):
            self._start(w,out,stage,self.clock)
            while stage in self.active and self.active[stage][0] <= self.clock:
                when, group = self.active.pop(stage)
                self._pop(w, out, group, SUCCEEDED)
                if stage == LAUNCHING:
                    group['sample'] = when
                    group['fuel_until'] = when + group['params']['fuel']
                    key = group['plane_id']
                    out.append(w.method('Avatar', 'receive_squadronFormation', [key, FORM_MOVE]))
                    out.append(w.method('Avatar', 'receive_updateMinimapSquadronPosition', [key, group['pos']]))
                    self._state(w, out, group, finished)
                else:
                    self._service(w,out,group)
                self._start(w, out, stage, when)

    def tick(self, w, elapsed):
        """Advance the deck UI using total seconds since the scene began."""
        dt = max(0.,elapsed-self.clock)
        self.clock = max(self.clock, elapsed)
        out = []
        for c in self.catapults:
            out += c.tick(w,self)
        self._update_deck(w,out)
        if not self.fleet_air:
            if self.groups and self.effects and dt:
                self._opposition(w,out,min(.5,dt))
            elif self.patrol_spec and dt:
                self._surface_patrol(w,out)
            if self.ship_contacts and dt:
                self._fleet_aa(w,out,min(.5,dt))
            self._sync_patrol_visibility(w,out)
        for group in self.groups:
            if group['state'] in (FLY, IN_LAND_QUEUE):
                self._move(w, out, group)
        if not self.fleet_air:
            self.sync_defense(w,out)
        return [message(26, fixed=True)] + out if out else []
