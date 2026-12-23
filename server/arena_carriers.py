"""Fleet carrier AI and team aircraft visibility for local 1219756 battles."""
from __future__ import print_function
import math
import sys
from collections import Counter

from arena_air import (AirWing, READY, DISBANDED, LAUNCHING, FLY, IN_LAND_QUEUE, LANDING,
                       ATTACK_PLANE, ATTACK_SHIP, MOVE_TO, ESCORT_PLANE, LAND, LAUNCH,
                       ENEMY_PLANE, ENEMY_SHIP, FRIEND_PLANE, POINT, BY_SHIP, BY_FIGHTER,
                       _reveal, returning)
from arena_air_model import aa_losses, aura_strength, dispersion, recover
from arena_codec import select
from arena_effects import PLAYER, SCALE, distance, direction, shift
from port_ships import _unfitted


class RemoteView(object):
    """Only planeID-addressed visuals may leave an NPC deck.

    Messages addressed by squadron index (including order, deck, ammo and
    targeting UI) always address the human's own groups in this client.
    """
    visible_methods = frozenset((
        'receive_addMinimapSquadron', 'receive_addSquadron', 'receive_setSquadronActive',
        'receive_updateSquadron', 'receive_updateMinimapSquadronPosition',
        'receive_landSquadron', 'receive_squadronFormation', 'receive_prepareBombing',
        'receive_startTorpedo', 'receive_bombDropped', 'receive_startBombing',
        'receive_planeDeath', 'receive_targetID'))

    def __init__(self,manager):
        self.manager = manager

    def method(self,entity,name,args):
        if name not in self.visible_methods:
            return None
        if name=='receive_addSquadron':
            key = args[2]['planeID']
        elif name=='receive_setSquadronActive':
            key = args[0]['planeID']
        else:
            key = args[0]
        group = self.manager.by_id[key]
        if not group['published']:
            return None
        if name=='receive_targetID' and args[1] and not self.manager.published(args[1]):
            return None
        if name=='receive_prepareBombing':
            group['shown_bombing'] = True
        elif name=='receive_startBombing' and not group.pop('shown_bombing',False):
            # A late reveal can miss the earlier preparation animation.
            return None
        return self.manager.duel.w.method(entity,name,args)


class CarrierWing(AirWing):
    """One fitted bot carrier. Deck timers, flight physics and reserves are shared with RTS."""
    def __init__(self,manager,state):
        AirWing.__init__(self,state.ship['sid'],_unfitted(True))
        self.fleet_air,self.state = manager,state
        self.owner,self.team = state.identity,state.team
        self.effects = manager.duel.effects
        self.map_bounds = state.driver.bounds
        self.home = self.position = state.position
        self.yaw = state.yaw
        # Search across the front, using the spawn and map centre only.
        # An unspotted opponent's coordinates must never become an objective.
        if self.map_bounds:
            west,south,east,north = self.map_bounds
            center = ((west+east)*.5,0.,(south+north)*.5)
        else:
            center = (0.,0.,0.)
        self.center = center
        self.front = direction(self.home,center) if distance(self.home,center)>50. else self.yaw
        self.next_plan = 0.
        self.leg = 1 if self.team else -1
        self.patrol_point = None
        self.retired = False
        self.returned = 0
        for g in self.groups:
            g.update(plane_id=((g['index']+1)<<32)|self.owner,team=self.team,
                     published=False,registered=False,remote=True,search=0)

    def station(self,target):
        state = self.state
        if target and distance(state.position,target.position)<320.:
            return shift(state.position,direction(target.position,state.position),160.)
        if self.patrol_point is None or distance(state.position,self.patrol_point)<28.:
            self.leg *= -1
            for side in (self.leg,-self.leg):
                for offset in (120.,80.,40.):
                    point = state.driver.clamp_to_map(shift(self.home,self.front,45.,side*offset))
                    if distance(state.position,point)>28. and (not state.terrain or state.terrain.water(point,10.)):
                        self.leg,self.patrol_point = side,point
                        return point
            self.patrol_point = self.home
        return self.patrol_point

    def _ship(self,key):
        d = self.fleet_air.duel
        s = d.fleet.ships.get(key)
        if not s:
            return None
        visible = (s.team==self.team or d.sight.is_spotted(self.team,s) and d.sight.in_view(self.state,s))
        if not visible or s.hp<=0:
            return None
        return dict(position=s.position,yaw=s.yaw,team=s.team,visible=True,alive=True,full=s.full,
                    velocity=(s.speed*SCALE*math.sin(s.yaw),s.speed*SCALE*math.cos(s.yaw)))

    def _start(self,w,out,stage,now):
        start = not self.deck_closed and self.queue[stage] and stage not in self.active
        if start:
            g = self.queue[stage][0]
            if stage==LAUNCHING:
                g['published'] = self.team==0 or self.state.visible
            self.fleet_air.log('launch' if stage==LAUNCHING else 'land',g,g['count'])
        AirWing._start(self,w,out,stage,now)

    def _service(self,w,out,g,destroyed=False):
        self.fleet_air.unpublish(out,g)
        if not destroyed:
            self.returned += 1
        AirWing._service(self,w,out,g,destroyed)

    def _release(self,w,out,g):
        AirWing._release(self,w,out,g)
        key = 'bomb' if g['kind']=='Dive' else 'airTorpedo'
        self.fleet_air.duel.shots_by_owner[self.owner][key] += g['count']
        self.fleet_air.log('drop',g,g['route'][0]['primaryGoal']['id'],g['count'])

    def _task(self,w,out,g,command,kind,key,pos):
        self._clear_route(w,out,g)
        goal = dict(type=kind,id=key,position=pos,teamId=1-self.team if kind in (ENEMY_SHIP,ENEMY_PLANE) else self.team,
                    angle=255)
        g['route'].append(self._order(w,out,g,command,goal))
        if command in (ATTACK_SHIP,ATTACK_PLANE):
            self.fleet_air.log('attack',g,key)

    def _search(self,w,out,g):
        if g['route']:
            return
        # Fan out, then sweep the opposing half. Patrols revisit the centre.
        n = g['index']+g['search']
        along = (20.,210.,340.,100.,-60.)[g['search']%5]
        across = (0.,-145.,145.,-260.,260.)[n%5]
        g['search'] += 1
        self._task(w,out,g,MOVE_TO,POINT,0,self._inside_map(shift(self.center,self.front,along,across)))

    def _plan(self,w,out):
        d = self.fleet_air.duel
        ships = [s for s in d.fleet.hostiles(self.owner)
                 if d.sight.is_spotted(self.team,s) and d.sight.in_view(self.state,s)]
        planes = self._opposing_groups()
        strikes = [g for g in self.groups if g['state']==FLY and g['loaded'] and not g['fuel_warning']]
        assigned = Counter(g['route'][0]['primaryGoal']['id'] for g in self.groups
                           if g['route'] and g['route'][0]['id'] in (ATTACK_SHIP,ATTACK_PLANE))
        for g in self.groups:
            if g['state']!=FLY or g['lock'] or g['fuel_warning']:
                continue
            order = g['route'][0]['id'] if g['route'] else None
            if order in (ATTACK_SHIP,ATTACK_PLANE,LAND):
                continue
            pos = g['pos']
            if g['kind']=='Fighter':
                if not g['ammo']:
                    self._recall(w,out,g)
                elif planes:
                    target = min(planes,key=lambda t:(distance(pos,t['pos'])+assigned[t['plane_id']]*135.
                                     -(65. if t['loaded'] else 0.),t['plane_id']))
                    self._task(w,out,g,ATTACK_PLANE,ENEMY_PLANE,target['plane_id'],target['pos'])
                    assigned[target['plane_id']] += 1
                elif order!=ESCORT_PLANE:
                    if strikes and g['index']%2:
                        t = min(strikes,key=lambda s:distance(s['pos'],pos))
                        self._task(w,out,g,ESCORT_PLANE,FRIEND_PLANE,t['plane_id'],t['pos'])
                    else:
                        self._search(w,out,g)
            elif not g['loaded']:
                self._recall(w,out,g)
            elif ships:
                # Prefer reachable, less heavily covered contacts. Spread
                # successive waves over several isolated ships when possible.
                def rank(ship):
                    cover = sum(a['strength'] for a in ship.ship['aa'])
                    priority = 45. if ship.ship['species'] in ('Battleship','AirCarrier') else 0.
                    return (distance(pos,ship.position)+assigned[ship.identity]*110.+cover*10.-priority,ship.identity)
                target = min(ships,key=rank)
                self._task(w,out,g,ATTACK_SHIP,ENEMY_SHIP,target.identity,target.position)
                assigned[target.identity] += 1
            else:
                self._search(w,out,g)

    def advance(self,w,out,elapsed):
        self.clock = elapsed
        self.position,self.yaw = self.state.position,self.state.yaw
        self.deck_closed = any(until>elapsed for until in self.state.fire.until)
        self._update_deck(w,out)
        if elapsed>=self.next_plan:
            self.next_plan = elapsed+.85
            if not self.deck_closed:
                for g in self.groups:
                    if g['state']==READY and g['count']:
                        self._enqueue(w,out,g,LAUNCHING,self._order(w,out,g,LAUNCH,None))
            self._plan(w,out)
        for g in self.groups:
            if g['state'] in (FLY,IN_LAND_QUEUE):
                self._move(w,out,g)


class FleetAir(object):
    """Route shared world events once. Keep each player's deck state private."""
    def __init__(self,duel,carriers):
        self.duel = duel
        self.view = RemoteView(self)
        self.npcs = [CarrierWing(self,s) for s in sorted(carriers,key=lambda s:s.identity)]
        self.wings = dict((w.owner,w) for w in self.npcs)
        self.wings[PLAYER] = duel.air
        duel.air.fleet_air = self
        duel.air.patrol_spec = None
        self.groups = list(duel.air.groups)
        self.groups.extend(c.group for c in duel.air.catapults)
        for wing in self.npcs:
            self.groups.extend(wing.groups)
        self.by_id = {g['plane_id']:g for g in self.groups}
        self.losses = Counter()
        self.aa_delta = 0.
        self.next_sight = 0.
        self.previous = set()
        self.targets = [set(),set()]

    def log(self,action,g,*args):
        if self.duel.trace_battle:
            sys.stdout.write('ocean carrier %.2f %s %d %d %s %s\n'%(
                self.duel.clock,action,g['plane_id']&0xffffffff,g['index'],g['kind'],' '.join(map(str,args))))

    def flying(self,team):
        return [g for g in self.groups if g.get('team',0)==team and
                g['state'] in (FLY,IN_LAND_QUEUE) and g['count']]

    def contacts(self,team):
        return [g for g in self.flying(1-team) if g['plane_id'] in self.targets[team]]

    def friend(self,team,key):
        g = self.by_id.get(key)
        if g and g.get('team',0)==team and g['count'] and g['state'] in (LAUNCHING,FLY,IN_LAND_QUEUE):
            return g

    def published(self,key):
        return key in self.by_id and self.by_id[key].get('published',True)

    def _forget(self,out,key,destroyed,team=None):
        for wing in [self.duel.air]+self.npcs:
            if team is not None and wing.team!=team:
                continue
            wing._forget_target(self.duel.w if wing.owner==PLAYER else self.view,out,key,destroyed)
            if wing.aa_goal==key:
                wing.aa_goal = 0
            for c in wing.catapults:
                if c.group.get('intercept')==key:
                    c._stop(self.duel.w,out)
        for ship,slots in self.duel.air.aa_assignments.items():
            if key in slots and team in (None,self.duel.fleet.ships[ship].team):
                self.duel.air._track(self.duel.w,out,ship,0,[0 if x==key else x for x in slots])

    def unpublish(self,out,g):
        key = g['plane_id']
        if g['registered']:
            out += [self.duel.w.method('Avatar','receive_removeMinimapSquadron',[key]),
                    self.duel.w.method('Avatar','receive_removeSquadron',[key])]
        g.update(registered=False,published=False,shown_bombing=False)

    def _retire(self,out,wing):
        wing.retired = True
        wing.active.clear()
        wing.queue[LAUNCHING][:] = []
        wing.queue[LANDING][:] = []
        for g in wing.groups:
            self._forget(out,g['plane_id'],False)
            self.unpublish(out,g)
            g.update(state=DISBANDED,route=[],intercept=None,lock=None)
            g.pop('order',None)
            g.pop('strike',None)

    def _visibility(self,out):
        d = self.duel
        current = set(g['plane_id'] for g in self.groups if g['state']==FLY and g['count'])
        departed = self.previous-current
        if d.clock<self.next_sight and self.previous==current:
            return
        self.next_sight = d.clock+.2
        self.previous = current
        for key in sorted(departed):
            self._forget(out,key,False)
        for team in (0,1):
            seen = set()
            for g in self.flying(1-team):
                key = g['plane_id']
                visible = d.sight.plane_spotted(team,g)
                if visible:
                    seen.add(key)
                if team!=0 or visible==g.get('published',True):
                    continue
                if visible:
                    g['published'] = True
                    _reveal(d.w,out,g)
                else:
                    self._forget(out,key,False,team)
                    self.unpublish(out,g)
                self.log('visible',g,int(visible))
            for key in sorted(self.targets[team]-seen-departed):
                self._forget(out,key,False,team)
            self.targets[team] = seen

    def _threats(self,out):
        attackers = {}
        for g in self.groups:
            if g['state']==FLY and g.get('intercept'):
                attackers.setdefault(g['intercept'],set()).add(g['plane_id'])
        w = self.duel.w
        for group in self.groups:
            old = group.get('attackers',set())
            new = attackers.get(group['plane_id'],set()) if group['state']==FLY else set()
            if group['plane_id']&0xffffffff==PLAYER:
                new = set(k for k in new if self.published(k))
            if new==old:
                continue
            group['attackers'] = new
            if group['plane_id']&0xffffffff!=PLAYER or 'route' not in group:
                continue
            for key in sorted(old-new):
                out.append(w.method('Avatar','notifyStopAttackPlane',[group['index'],key,1]))
            for key in sorted(new-old):
                out.append(w.method('Avatar','notifyStartAttackPlane',[group['index'],key,1]))
            if group['kind']!='Fighter' and bool(old)!=bool(new):
                out.append(w.method('Avatar','receive_squadronUpdatePassiveAura',[group['plane_id'],bool(new)]))

    def loss(self,out,g,attacker,count=1):
        d = self.duel
        key = g['plane_id']
        owner = key&0xffffffff
        wing = self.wings[owner]
        if g['state']!=FLY or not g['count'] or d.fleet.ships[attacker&0xffffffff].team==wing.team:
            return
        w = d.w if owner==PLAYER else self.view
        reason = BY_SHIP if attacker in d.fleet.ships else BY_FIGHTER
        for unused in xrange(min(g['count'],count)):
            self.log('loss',g,attacker)
            if owner!=PLAYER:
                self.losses[(attacker,owner,g['kind'],reason)] += 1
                if attacker&0xffffffff==PLAYER:
                    d.air.down += 1
                    d.air.down_by_ship += int(reason==BY_SHIP)
            if owner==PLAYER and d.air.catapult and 'route' not in g:
                d.air.float_loss(w,out,g,attacker,reason,'ship' if reason==BY_SHIP else 'fighter')
            else:
                wing._air_loss(w,out,g,attacker)
            if g['state']!=FLY:
                self._forget(out,key,True)
                self.targets[1-wing.team].discard(key)
                break

    def disrupts(self,g):
        # Suppression is an area effect. A circle may be damaging another
        # squadron and still disrupt this one. Only player consumables run here.
        d = self.duel
        source = d.fleet.ships[PLAYER]
        if not d.air.aa or source.hp<=0 or source.team==g.get('team',0):
            return False
        return dispersion(source.ship['aa'],distance(source.position,g['pos']),d.air.aa_factor)

    def defense(self,out,dt):
        d = self.duel
        flying = [[g for g in self.flying(team) if g['state']==FLY] for team in (0,1)]
        damage = {}
        for identity,s in sorted(d.fleet.ships.items()):
            candidates = flying[1-s.team] if s.hp>0 and (identity!=PLAYER or d.air.aa) else ()
            focus = 0
            slots = [0]*len(s.ship['aa'])
            if candidates and s.ship['aa']:
                nearest = min((distance(s.position,g['pos']),g['plane_id'],g) for g in candidates)
                preferred = None
                if identity==PLAYER and d.air.aa_goal:
                    target = self.by_id.get(d.air.aa_goal)
                    if target and target['state']==FLY and target.get('published',True):
                        preferred = (distance(s.position,target['pos']),d.air.aa_goal,target)
                for i,aura in enumerate(s.ship['aa']):
                    gap,key,g = preferred if preferred and preferred[0]<=aura['range'] else nearest
                    if gap>aura['range']:
                        continue
                    if self.published(key) and s.visible:
                        slots[i] = key
                        if not focus or key==d.air.aa_goal:
                            focus = key
                    vitality = g['params'].get('vitality',0.)
                    if returning(g):
                        vitality *= g['params'].get('returnHealth',1.)
                    if not vitality or not dt:
                        continue
                    own = identity==PLAYER
                    factor = d.air.instruction_aa if own else d.air.ai_aa_multiplier
                    strength = dt*factor*aura_strength(aura,gap,own and key==d.air.aa_goal,
                                                       d.air.aa_factor if own else 1.)
                    damage.setdefault(key,Counter())[identity] += strength/(vitality*self.wings[key&0xffffffff].aircraft_health_factor)
            d.air._track(d.w,out,identity,focus,slots)
        if not dt:
            return
        for g in flying[0]+flying[1]:
            key = g['plane_id']
            wing = self.wings[key&0xffffffff]
            recover(g,dt*wing.aircraft_recovery)
            if key in damage:
                for attacker in aa_losses(g,damage[key],wing.combat_rng):
                    self.loss(out,g,attacker)

    def tick(self,elapsed,dt):
        d = self.duel
        out = [select()]
        for wing in self.npcs:
            wing.clock = elapsed
            if wing.state.hp<=0 and not wing.retired:
                self._retire(out,wing)
        self._visibility(out)
        out += d.air.tick(d.w,elapsed)
        if not d.passive_target:
            for wing in self.npcs:
                if not wing.retired:
                    wing.advance(self.view,out,elapsed)
        self._visibility(out)
        self.aa_delta += dt
        if self.aa_delta>=.2:
            self.defense(out,self.aa_delta)
            self.aa_delta = 0.
        self._threats(out)
        frames = [p for p in out if p is not None]
        return frames if len(frames)>1 else []
