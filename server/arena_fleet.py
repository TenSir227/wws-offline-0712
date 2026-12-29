"""Per-ship state and shared team spotting for native Ocean fleet battles."""
from __future__ import print_function
import math
import pickle
import struct
import sys
from collections import Counter

from arena_codec import select
from arena_collision import HullCollider
from arena_consumables import CONTROL,RADAR,SONAR,NpcRepairParty
from arena_duel import Duel,Driver,HIT_RIBBONS,SINK_SECONDS,ship_loss
from arena_effects import PLAYER,BOT,MAIN,TORPEDO,BOMB,SECONDARY,FRAG,PLANE,SCALE
from arena_effects import barrel_counts,distance,direction,shift,minimap,CATALOG,OCEAN_HALF_SIZE
from arena_vision import ASSURED_SHIP_RANGE, OceanVision
from arena_armor import HullArmor
from native_bootstrap import DEFAULT_PLAYER_NAME
from arena_torpedoes import NpcTorpedoes
from arena_secondary import (secondary_animation,secondary_targets,secondary_clear,
                             secondary_can_fire,secondary_unlock)
from arena_skills import fire_probability
from arena_modules import Modules, MAIN_GUN
from arena_navigation import Navigation
from arena_main_slots import MainSlots
from arena_carriers import FleetAir
import arena_tactics


# For a type-0 loss 1219756 chooses the second stage locally. Its
# sinkController1 reports either TIME2 (15 s) or TIME2L (60 s) for
# the same kill.sinkTime. Cover the long variant plus TIME_FINISH.
# This only delays the final fade. Visibility and scoring stop on loss.
WRECK_LIFETIME = SINK_SECONDS + 60. + 5.


class ShipState(object):
    def __init__(self,driver,ship,team,avatar,account,name):
        self.driver,self.ship,self.team = driver,ship,team
        if not hasattr(driver,'collider'):
            driver.collider = HullCollider(driver,ship,team)
        self.driver.observation = ship.get('vision',(1.,1.))
        self.driver.acceleration = ship.get('acceleration',(1.,1.))
        self.driver.flood_chance = ship['flood'][0]
        self.avatar,self.account,self.name = avatar,account,name
        self.hp,self.full = ship['hp'],ship['hp']
        self.buff_heal = 0.
        self.killer = 0
        self.visible = team==0
        self.next_shot,self.salvos,self.last_seen = 12.+driver.identity%7,0,{}
        self.route_goal,self.route_waypoint,self.route_retry = None,None,0.
        self.shore_reverse = None
        self.navigation = Navigation(driver.identity) if driver.identity!=PLAYER else None
        self.secondary_ready = [0.]*len(ship['secondaries'])
        self.secondary_targets = [0]*len(ship['secondaries'])
        self.fire = None
        self.repair = NpcRepairParty(driver.identity,ship) if driver.identity!=PLAYER else None
        self.torpedoes = NpcTorpedoes(ship['tubes']) if driver.identity!=PLAYER else None
        self.main_slots = MainSlots(ship['guns']) if driver.identity!=PLAYER else None
        self.tactics = None

    def __getattr__(self,name):
        return getattr(self.driver,name)


class ShipRegistry(object):
    def __init__(self,ships):
        self.ships = dict((ship.identity,ship) for ship in ships)
        if len(self.ships)!=len(ships):
            raise ValueError('Duplicate fleet ship identity')
        if len(set(ship.avatar for ship in ships))!=len(ships):
            raise ValueError('Duplicate fleet avatar identity')
        self.hits,self.damage,self.kills = {},{},Counter()

    def living(self,team=None):
        return [s for s in self.ships.values() if s.hp>0 and (team is None or s.team==team)]

    def hostiles(self,owner):
        return [s for s in self.living() if s.team!=self.ships[owner].team]

    def apply(self,owner,target,points,kind,source,count=1):
        attacker,victim = self.ships.get(owner),self.ships.get(target)
        if not attacker or not victim or attacker.team==victim.team or points<=0 or victim.hp<=0:
            return 0,False
        actual = min(victim.hp,points)
        victim.hp -= actual
        pair = owner,target
        self.hits.setdefault(pair,Counter())[source] += count
        self.damage.setdefault(pair,Counter())[source] += actual
        killed = not victim.hp
        if killed:
            victim.killer = owner
            self.kills[owner] += 1
        return actual,killed

    def outcome(self,team=0):
        own = bool(self.living(team))
        enemy = any(s.team!=team for s in self.living())
        return 'draw' if not own and not enemy else 'loss' if not own else 'win' if not enemy else None


class FleetVision(OceanVision):
    def __init__(self,duel,ship,bot):
        OceanVision.__init__(self,duel,ship,bot)
        self.profiles = dict((key,state.ship['visibility']) for key,state in duel.fleet.ships.items())
        self.visible = {}
        self.wrecks = {}
        self._contacts = {}
        self._visible_contacts = {}
        self._terrain_contacts = duel.player.terrain is not None

    def invalidate_contacts(self):
        self._contacts.clear()
        self._visible_contacts.clear()

    def set_weather(self,conditions):
        OceanVision.set_weather(self,conditions)
        self.invalidate_contacts()

    def in_view(self,observer,target):
        """A shared minimap contact can be beyond this observer's view."""
        if not self.weather or distance(observer.position,target.position)<=self.weather[1]:
            return True
        if self.duel.fleet_air:
            own = self.duel.fleet_air.wings.get(observer.identity)
            planes = self.observers(observer.team) if own else ()
            return bool(self.flags(target,observer,[g for g in planes if g['plane_id']&0xffffffff==observer.identity]))
        if observer.identity not in (PLAYER,BOT):
            return False
        # A direct search or a ship's own aircraft still grants that ship
        # vision. Other members of the fleet only receive the map contact.
        return bool(self.flags(target,observer,self.observers(observer.team)))

    def fired(self,identity):
        OceanVision.fired(self,identity)
        state=self.duel.fleet.ships[identity]
        self._contacts.pop((1-state.team,identity),None)
        self._visible_contacts.pop((1-state.team,identity),None)

    def limits(self,target):
        d = self.duel
        state = d.fleet.ships[target.identity]
        profile = state.ship['visibility']
        ship,plane = profile['ship'],profile['plane']
        fired = self.firing_until.get(state.identity,-1.)>=d.clock
        burning = state.fire and any(t>d.clock for t in state.fire.until)
        if fired:
            guns = state.ship['guns']
            if guns:
                reach = d.consumables.gun_range(guns['distance']) if state.identity==PLAYER else guns['distance']
                ship = max(ship,reach*.03)
            plane += max(profile.get('gunPlane',0.),profile.get('firePlane',0.) if burning else 0.)
        elif burning:
            plane += profile.get('firePlane',0.)
        if burning and not (fired and ship>profile['ship']):
            ship += profile.get('fireShip',0.)
        return self.weather_limits(ship,plane)

    def observers(self,team):
        return self.own_planes() if team==0 else self.enemy_planes()

    def own_planes(self):
        if self.duel.fleet_air:
            return self.duel.fleet_air.flying(0)
        return OceanVision.own_planes(self)

    def enemy_planes(self):
        if self.duel.fleet_air:
            return self.duel.fleet_air.flying(1)
        return OceanVision.enemy_planes(self)

    def spotted(self,team,target):
        if target.hp<=0:
            return 0
        if not self._terrain_contacts:
            return self._spotters(team,target)
        key = team,target.identity
        if key not in self._contacts:
            self._contacts[key] = self._spotters(team,target)
        return self._contacts[key]

    def is_spotted(self,team,target):
        if target.hp<=0:
            return False
        if not self._terrain_contacts:
            return self._can_spot(team,target)
        key = team,target.identity
        if key in self._contacts:
            return bool(self._contacts[key])
        if key not in self._visible_contacts:
            self._visible_contacts[key] = self._can_spot(team,target)
        return self._visible_contacts[key]

    def _can_spot(self,team,target):
        # Target selection needs any contact. The HUD still collects every
        # spotting flag, and Ocean AI checks the ships' current positions.
        planes = self.observers(team)
        observers = self.duel.fleet.living(team)
        if self.duel.smoke.puffs:
            # Beyond both ranges a surface ship cannot see the target, with or
            # without smoke. The first observer still carries the aircraft and
            # the player still has radar and hydro.
            reach = self.limits(target)[0]/.03
            return any(self.flags(target,observer,planes if i==0 else ()) for i,observer in enumerate(observers)
                       if i==0 or observer.identity==PLAYER or distance(observer.position,target.position)
                       <= max(reach,ASSURED_SHIP_RANGE*observer.observation[1]))
        if not observers:
            return False
        ship,plane = self.limits(target)
        reach = ship/.03
        position = target.position
        hull = (position[0],2.,position[2])
        if any(self._plane_spots(group,target,dict(plane=plane)) for group in planes):
            return True
        for observer in observers:
            eye = observer.position
            gap = distance(position,eye)
            if observer.identity==PLAYER:
                consumables = self.duel.consumables
                search = max(consumables.ship_search_range(RADAR),consumables.ship_search_range(SONAR))
                if search and gap<=search:
                    return True
            if gap<=reach:
                terrain = observer.terrain
                if terrain is None or gap<=ASSURED_SHIP_RANGE*observer.observation[1] or not terrain.blocks((eye[0],2.,eye[2]),hull):
                    return True
        return False

    def _spotters(self,team,target):
        planes = self.observers(team)
        result = 0
        for observer in self.duel.fleet.living(team):
            result |= self.flags(target,observer,planes)
            # Air contact belongs to the team, not one test per surface
            # observer. Terrain and smoke for the aircraft are unchanged.
            planes = ()
        return result

    def can_see_player(self):
        return bool(self.spotted(1,self.duel.fleet.ships[PLAYER]))

    def plane_visible(self,target):
        return OceanVision.plane_visible(self,target,self.duel.fleet.living(0))

    def plane_spotted(self,team,target):
        return OceanVision.plane_visible(self,target,self.duel.fleet.living(team),self.observers(team))

    def update(self,force=False):
        self.invalidate_contacts()
        d,w = self.duel,self.duel.w
        own = d.fleet.ships[PLAYER]
        out,contacts,changes = [select()],[],[]
        for key,state in sorted(d.fleet.ships.items()):
            spotted = state.hp>0 and (state.team==0 or bool(self.spotted(0,state)))
            visible = spotted and (state.team==0 or self.in_view(own,state))
            state.visible = visible
            contacts.append(minimap(state) if spotted else dict(vehicleID=key,packedData=1<<31))
            # Only the first loss of visibility starts a wreck's lifetime.
            # A full vision refresh must never defer or re-arm its fade.
            if key!=PLAYER and (self.visible.get(key)!=visible or (force and state.hp>0)):
                changes.append((key,visible))
                if d.trace_battle:
                    sys.stdout.write('ocean fleet vision %s %s %s\n'%(round(d.clock,2),key,int(visible)))
            self.visible[key] = visible
        # Discovery must precede ShipMarker.show; hidden markers must be closed
        # before their minimap contact disappears.
        for key,visible in changes:
            if not visible:
                out += [select(key),w.property('Vehicle','uiEnabled',0),select()]
                if d.fleet.ships[key].hp<=0:
                    self.wrecks[key]=d.clock+WRECK_LIFETIME
                else:
                    out.append(w.method('Avatar','startDissapearing',[key]))
                if d.goal==key:
                    d.goal = 0
                if d.secondary_goal==key:
                    d.secondary_goal = 0
        for key,due in self.wrecks.items():
            if d.clock>=due:
                out.append(w.method('Avatar','startDissapearing',[key]))
                del self.wrecks[key]
        out.append(w.method('Avatar','updateMinimapVisionInfo',[contacts,[]]))
        for key,visible in changes:
            if visible:
                out += [select(key),w.property('Vehicle','uiEnabled',1),select(),
                        w.method('Avatar','startAppearing',[key])]
        ship,plane = self.limits(own)
        distances = dict(byShip=ship/.03,byPlane=plane/.03,bySmoke=own.ship['visibility'].get('smoke',0.)/.03)
        if force or self.own_distances!=distances:
            out.append(w.property('Avatar','visibilityDistances',distances))
            self.own_distances = distances
        flags = self.spotted(1,own)
        if force or self.own_flags!=flags:
            out.append(w.method('Avatar','onVisibilityChanged',[flags]))
            self.own_flags = flags
        self.enemy_visible = d.fleet.ships[BOT].visible
        d.air.enemy_visible = self.enemy_visible
        return out


class FleetFires(object):
    """Separate fire/flood timers and attacker ownership on every hull."""
    def __init__(self,duel,state):
        self.duel,self.state = duel,state
        self.until = [0.]*len(state.ship['fire'])
        self.next = [0.]*len(self.until)
        self.fractions = [0.]*len(self.until)
        self.owners = [0]*len(self.until)
        self.heat,self.flood_heat,self.flood_until,self.flood_next,self.flood_fraction = 0.,0.,0.,0.,0.
        self.flood_owner = 0
        self.control = state.ship['consumables'].get(0)
        self.charges = self.control['numConsumables'] if self.control else 0
        self.control_at = None
        self.immune_until = self.ready = 0.

    def visual(self):
        d,s = self.duel,self.state
        mask = sum(1<<i for i,t in enumerate(self.until) if t>d.clock)
        if self.flood_until>d.clock:
            mask |= 128
        if s.identity==PLAYER:
            d.air.deck_fire(bool(mask&127))
        return [select(s.identity),d.w.property('Vehicle','burningFlags',mask),
                d.w.method('Vehicle','setTimesToBurn',[[max(0.,t-d.clock) for t in self.until]]),select()]

    def clear(self,until):
        self.until[:] = [0.]*len(self.until)
        self.flood_until = self.flood_heat = self.heat = 0.
        self.immune_until,self.control_at = until,None
        return self.visual()+self.state.driver.modules.repair(self.duel.w,self.duel.clock,True)

    def has_damage_over_time(self):
        now = self.duel.clock
        return max(self.until+[self.flood_until]) > now

    def impact(self,owner,item):
        d,s = self.duel,self.state
        if not s.hp or d.clock<self.immune_until:
            return []
        flooding = CATALOG['floodProjectiles'].get(str(item),0.)
        if flooding:
            self.flood_heat += min(1.,flooding*s.ship['flood'][0])
            if self.flood_heat<1.:
                return []
            self.flood_heat -= 1.
            if self.flood_until<=d.clock:
                self.flood_next,self.flood_fraction = d.clock+1.,0.
            self.flood_until,self.flood_owner = d.clock+s.ship['flood'][2],owner
            ribbon,stat = 7,'floods'
        else:
            # Fire Prevention merges the two central nodes. Preserve the
            # native array width and keep the bow and stern available.
            merged = 14 in s.ship.get('skills',{}) and len(self.until)==4
            free = next((i for i,t in enumerate(self.until) if t<=d.clock and not (merged and i==2)),None)
            chance = fire_probability(d.skills,item,CATALOG) if owner==PLAYER else CATALOG['projectiles'].get(str(item),0.)
            if free is None or not chance:
                return []
            node = s.ship['fire'][free]
            self.heat += min(1.,chance*node[0])
            if self.heat<1.:
                return []
            self.heat -= 1.
            self.until[free],self.next[free],self.owners[free],self.fractions[free] = d.clock+node[2],d.clock+1.,owner,0.
            ribbon,stat = 6,'fires'
        if s.identity!=PLAYER and self.control and self.charges and self.control_at is None:
            self.control_at = max(d.clock,self.ready)+2.
        out = self.visual()
        if owner==PLAYER:
            d.stats[stat] += 1
            out.append(d.w.method('Avatar','onRibbon',[ribbon]))
        d.fire_starts[(owner,s.identity,stat)] += 1
        return out

    def tick(self):
        d,s = self.duel,self.state
        if not s.hp:
            return []
        stop = min(d.clock,self.control_at) if self.control_at is not None else d.clock
        damage,ticks,changed = Counter(),Counter(),False
        for i,end in enumerate(self.until):
            count = max(0,int(min(stop,end)-self.next[i]+1.+1e-7)) if end else 0
            if count:
                self.next[i] += count
                self.fractions[i] += s.full*s.ship['fire'][i][1]*count*(d.xi.modifiers().get('vulnerabilityBurn',1.) if s.identity==PLAYER else 1.)
                amount = int(self.fractions[i]+1e-7)
                self.fractions[i] -= amount
                key = self.owners[i],'fire'
                damage[key] += amount
                ticks[key] += count
            if end and end<=stop:
                self.until[i],changed = 0.,True
        if self.flood_until:
            count = max(0,int(min(stop,self.flood_until)-self.flood_next+1.+1e-7))
            if count:
                self.flood_next += count
                self.flood_fraction += s.full*s.ship['flood'][1]/100.*count*(d.xi.modifiers().get('vulnerabilityFlood',1.) if s.identity==PLAYER else 1.)
                amount = int(self.flood_fraction+1e-7)
                self.flood_fraction -= amount
                key = self.flood_owner,'flood'
                damage[key] += amount
                ticks[key] += count
            if self.flood_until<=stop:
                self.flood_until,changed = 0.,True
        out = []
        for (owner,source),points in sorted(damage.items()):
            out += d.score(owner==PLAYER,points,MAIN,ticks[(owner,source)],source,s.identity,owner)
        if self.control_at is not None and d.clock>=self.control_at:
            began = self.control_at
            if self.charges>0:
                self.charges -= 1
            self.ready = began+self.control['workTime']+self.control['reloadTime']
            out += self.clear(began+self.control['workTime'])
            out += [select(s.identity),d.w.method('Vehicle','consumableUsed',[0,float(self.control['workTime'])]),select()]
        elif changed:
            out += self.visual()
        return out


class FleetDuel(Duel):
    def __init__(self,w,ship,bot,air,extras,armored=True,spawns=None,spawn_headings=None,terrain=None,bounds=None,
                 preloaded_armor=None):
        if spawns:
            air.position,air.enemy_position=spawns[:2]
        Duel.__init__(self,w,ship,bot,air,fleet_managed=True)
        if spawn_headings:
            self.player.yaw,self.bot.yaw = spawn_headings
            air.yaw,air.enemy_yaw = spawn_headings
        air.map_bounds = bounds
        states = [ShipState(self.player,ship,0,2,1,ship.get('playerName',DEFAULT_PLAYER_NAME.encode('ascii'))),
                  ShipState(self.bot,bot,1,3,bot.get('account',-2),bot.get('name',':Compass:'))]
        for entry in extras:
            driver = Driver(entry['ship']['motion'],entry['position'],entry['yaw'],entry['id'])
            states.append(ShipState(driver,entry['ship'],entry['team'],entry['avatar'],entry['account'],entry['name']))
        self.fleet = ShipRegistry(states)
        self.target_shift = {s.identity:s.ship.get('targetShift',1.) for s in states}
        self.fire_starts,self.armor_counts = Counter(),Counter()
        self.shots_by_owner = dict((s.identity,Counter()) for s in states)
        self.damage_base = {}
        self._torpedo_contacts = {}
        self.set_difficulty(arena_tactics.DEFAULT_LEVEL)
        self.effects.armored = armored
        self.effects.terrain = terrain
        preloaded_armor = preloaded_armor or {}
        for state in states:
            state.driver.terrain,state.driver.bounds = terrain,bounds
            if state.identity not in self.modules:
                self.modules[state.identity] = Modules(state.ship,state.driver)
            if terrain:
                state.driver.shore_clearance = min(6.,max(2.,state.collider.radius*.36))
            if armored:
                state.driver.armor = preloaded_armor.get(state.identity) or HullArmor(state.ship['armor'])
            state.fire = FleetFires(self,state)
        self.fleet_air = None
        self.sight = FleetVision(self,ship,bot)
        self.effects.torpedo_visible = self.sight.torpedo_visible
        self.air.can_see_patrol = self.sight.plane_visible
        self.air.ship_contacts = self.air_contacts
        for state in states:
            self.air.aa_zones[state.identity] = state.ship['auras']
            self.air.aa_tracking[state.identity] = 0
        carriers = [s for s in states if s.identity!=PLAYER and s.ship.get('species')=='AirCarrier']
        if carriers:
            self.fleet_air = FleetAir(self,carriers)

    def set_difficulty(self,level):
        tactics = arena_tactics.levels(self.fleet.ships.values(),level)
        damage = arena_tactics.LEVELS[level-1]['damage']
        self.damage_base = {}
        for identity,ship in self.fleet.ships.items():
            ship.tactics = tactics.get(identity)
            if ship.team and damage!=1.:
                self.damage_base[identity] = damage
        self.effects.damage_factors = dict(self.damage_base)

    def spotted_torpedoes(self,team):
        at,seen = self._torpedo_contacts.get(team,(-1.,None))
        if self.clock-at>=.25:
            seen = arena_tactics.spotted_torpedoes(self,team)
            self._torpedo_contacts[team] = self.clock,seen
        return seen

    @property
    def kills(self):
        return self.fleet.kills[PLAYER]

    def air_contacts(self):
        return dict((key,dict(position=s.position,yaw=s.yaw,visible=s.visible,team=s.team,
                     full=s.full,alive=s.hp>0,aa=s.ship['aa'],
                     velocity=(s.speed*SCALE*math.sin(s.yaw),s.speed*SCALE*math.cos(s.yaw))))
                    for key,s in self.fleet.ships.items())

    def start_batteries(self):
        Duel.start_batteries(self)
        for state in self.fleet.ships.values():
            guns = state.ship['guns']
            if state.identity!=PLAYER and guns:
                state.next_shot = max(state.next_shot,guns['delay']*guns.get('reloadFactor',1.)*state.driver.reload_factor)

    def initial(self):
        out = Duel.initial(self)
        for key,state in sorted(self.fleet.ships.items()):
            if key not in (PLAYER,BOT):
                out.append(state.driver.update())
        return out

    def prepare_initial_routes(self):
        if self.passive_target or not getattr(self,'objectives',None):
            return
        self.objectives.plan_lanes(self.fleet.living())
        if not self.effects.terrain:
            return
        for state in sorted(self.fleet.living(),key=lambda state:state.identity):
            if state.identity!=PLAYER:
                wing = self.fleet_air and self.fleet_air.wings.get(state.identity)
                station = wing.station(None) if wing else self.objectives.npc_goal(state)
                if station is not None:
                    self._plan_route(state,state.driver.clamp_to_map(station))
                yield

    def handle(self,method,raw):
        if self.hp<=0:
            return []
        if method==44 and raw.startswith('\0'*4) and len(raw)==26:
            kind,lock,key = struct.unpack_from('<BBq',raw,4)
            if kind in (0,2):
                state = self.fleet.ships.get(key)
                self.goal = key if lock and state and state.hp>0 and state.team==1 and state.visible else 0
            elif kind==4:
                self.air.select_air_target(lock,key)
            elif kind==1:
                # The native Ctrl-click goes through ATBA / LOCK_TARGET.
                # It must not overwrite the main selection or select an ally.
                state = self.fleet.ships.get(key)
                self.secondary_goal = key if (lock==3 and state and state.hp>0 and
                                             state.team==1 and state.visible) else 0
                if self.secondary_goal and not secondary_clear(self.player,state.position,self.smoke):
                    self.secondary_goal = 0
                    return secondary_unlock(self.w,key)
            return []
        if method==21 and raw=='\0'*5:
            fire = self.fleet.ships[PLAYER].fire
            if not fire.has_damage_over_time() and not self.player.modules.until:
                return []
            output = self.consumables.use(CONTROL,needs_damage=False)
            return output+fire.clear(self.consumables.ends[CONTROL]) if output else []
        return Duel.handle(self,method,raw)

    def score(self,mine,points,kind=MAIN,count=1,source='main',target=None,owner=None,settle=True):
        if not hasattr(self,'fleet'):
            return Duel.score(self,mine,points,kind,count,source,settle)
        owner = (PLAYER if mine else BOT) if owner is None else owner
        target = (BOT if mine else PLAYER) if target is None else target
        channel = ('airTorpedo' if kind==TORPEDO else 'bomb') if source=='air' else 'mainHE' if source=='main' else source
        channel = channel.replace('receivedSecondary','secondary')
        value,killed = self.fleet.apply(owner,target,points,kind,channel,count)
        if not value:
            return []
        if getattr(self,'objectives',None):
            hits = 0 if source in ('fire','flood') else count
            self.objectives.on_damage(target,owner,hits)
        victim = self.fleet.ships[target]
        self.hp,self.enemy_hp = self.fleet.ships[PLAYER].hp,self.fleet.ships[BOT].hp
        out = [select(target),self.w.property('Vehicle','health',float(victim.hp)),
               self.w.method('Vehicle','receiveDamagesOnShip',[[dict(vehicleID=owner,damage=float(value))]]),select()]
        if owner==PLAYER:
            self.damage += value
            if source in ('fire','flood'):
                self.stats[source+'Damage'] += value
            elif source!='ram':
                self.stats[{MAIN:'mainHits',TORPEDO:'torpedoHits',BOMB:'bombHits',SECONDARY:'secondaryHits'}[kind]] += count
            if kind==SECONDARY:
                self.stats['secondaryDamage'] += value
            if source=='air':
                self.stats['airDamage'] += value
            self.hit_counts[channel] += count
            self.breakdown[channel] += value
            if source not in ('fire','flood','ram') and not self.effects.has_armor_feedback(kind):
                out += [self.w.method('Avatar','onRibbon',[HIT_RIBBONS[kind]]) for unused in xrange(count)]
            data = {}
            for (attacker,identity),damage in self.fleet.damage.items():
                if attacker==PLAYER:
                    data[(identity,0)] = (sum(self.fleet.hits[(attacker,identity)].values()),float(sum(damage.values())))
            out.append(self.w.method('Avatar','receiveDamageStat',[pickle.dumps(data,2)]))
        budget = self.effects.recoverable(owner,target,kind,source,value)
        if target==PLAYER:
            self.stats['received'] += value
            incoming = ('receivedAirTorpedo' if source=='air' and kind==TORPEDO else 'receivedBomb' if source=='air'
                        else 'receivedTorpedo' if kind==TORPEDO else 'receivedRam' if source=='ram'
                        else 'receivedFire' if source=='fire'
                        else source if kind==SECONDARY else 'receivedAP' if source=='mainAP' else 'receivedHE')
            self.hit_counts[incoming] += count
            self.breakdown[incoming] += value
            out += self.consumables.damage(value,'artillery' if source=='main' else source,budget)
        elif not self.passive_target:
            out += victim.repair.damage(self.w,value,source,victim.hp,budget)
        if self.trace_battle:
            sys.stdout.write('ocean fleet impact %s %s %s %s %s %s %s\n'%(
                round(self.clock,2),owner,target,source,count,value,victim.hp))
        if killed:
            self.sight.invalidate_contacts()
            if owner==PLAYER:
                out.append(self.w.method('Avatar','onRibbon',[FRAG]))
            out += ship_loss(self.w,victim.driver,owner)
            self.goal = 0 if self.goal==target else self.goal
            if self.secondary_goal==target:
                self.secondary_goal = 0
            if settle:
                self.outcome = self.fleet.outcome()
        return out

    def _navigate(self,state,target,known):
        nav = state.navigation
        if self.clock<nav.next_plan:
            return
        nav.next_plan = self.clock+nav.interval
        if nav.stalled(self.clock,state.driver):
            nav.back_off(self.clock,state.driver)
            state.route_waypoint = state.shore_reverse = None
        if nav.leave_shore(self.clock,state.driver):
            return
        if self.fleet_air and state.identity in self.fleet_air.wings:
            point = self.fleet_air.wings[state.identity].station(target)
            self._npc_steer(state,point,.78 if target and distance(state.position,target.position)<320. else .45)
            nav.steer(self.clock,state,self.fleet.living(state.team),known)
            return
        refuge = state.tactics.retreat(self,state,known)
        if refuge is not None:
            self._npc_steer(state,refuge,1.)
            nav.steer(self.clock,state,self.fleet.living(state.team),known)
            return
        objectives = getattr(self,'objectives',None)
        station = objectives.npc_goal(state) if objectives else None
        station = nav.patrol(self.clock,state.driver,station,
                             objectives.patrols.get(state.identity) if objectives else None)
        if station is not None:
            self._npc_steer(state,station,.68 if nav.leg else .84)
        elif target is None:
            point,at = max(state.last_seen.values(),key=lambda row:row[1]) if state.last_seen else ((0.,0.,0.),-100.)
            if self.clock-at>60. or distance(state.position,point)<45.:
                point = shift((0.,0.,0.),state.identity*2.4+self.clock//90.*1.7,135.)
            self._npc_steer(state,point,.4,brake=bool(state.terrain))
        else:
            gap = distance(state.position,target.position)
            point = target.position if gap>320. else shift(state.position,direction(state.position,target.position)+1.4,80.)
            if state.bounds is None and max(abs(state.position[0]),abs(state.position[2]))>OCEAN_HALF_SIZE-90.:
                point = (0.,0.,0.)
            self._npc_steer(state,point,.6 if gap>300. else .4,brake=bool(state.terrain))
        nav.steer(self.clock,state,self.fleet.living(state.team),known)

    def _npc(self,state,delta):
        if self.passive_target:
            state.driver.throttle = state.driver.steer = 0.
            return []
        known = [s for s in self.fleet.hostiles(state.identity)
                 if self.sight.is_spotted(state.team,s) and self.sight.in_view(state,s)]
        for contact in known:
            state.last_seen[contact.identity] = contact.position,self.clock
        tactics = state.tactics
        target = tactics.choose(self,state,known)
        self._navigate(state,target,known)
        out = tactics.smoke(self,state,known)
        tactics.dodge(self,state)
        if target is None:
            return out+state.main_slots.update(self.w,state.driver,None,None,delta,self.clock)[0]
        gap = distance(state.position,target.position)
        count,launched = state.torpedoes.aim(self,state.driver,target,delta)
        out += launched
        if count:
            self.shots_by_owner[state.identity]['ship'] += count
        guns = state.ship['guns']
        if not guns:
            return out
        ammo = tactics.ammo(state,target,guns)
        aim = tactics.aim(state,target,guns,ammo,gap)
        updates,mounts = state.main_slots.update(self.w,state.driver,target.identity,aim,delta,self.clock)
        out += updates
        if state.modules.until:
            mounts = [i for i in mounts if MAIN_GUN+i not in state.modules.until]
        if not mounts or self.clock<max(state.next_shot,tactics.engage) or not 1.<gap<=guns['distance']:
            return out
        if not arena_tactics.line_of_fire(self.effects,state.position,aim,tactics.shell(guns,ammo)):
            state.next_shot = self.clock+.6
            tactics.blocked(self.clock)
            return out
        tactics.fired()
        state.next_shot = self.clock+guns['delay']*guns.get('reloadFactor',1.)*state.driver.reload_factor
        state.salvos += 1
        count = sum(barrel_counts(guns,mounts))
        total = sum(barrel_counts(guns,xrange(guns['count'])))
        self.shots_by_owner[state.identity]['main'+guns['ammoTypes'][ammo]] += count
        self.sight.fired(state.identity)
        first = len(self.effects.pending)
        out += state.main_slots.fire(self.w,state.driver,mounts)+self.effects.shells(
            self.clock,state.driver,aim,guns,ammo,mounts,max(1,int(target.full*.08/total)),
            target_shift=self.target_shift[target.identity])
        return out+self.incoming_alert(state.identity,gap,first) if target.identity==PLAYER else out

    def _plan_route(self,state,point):
        expired = self.clock>=state.route_retry
        changed = state.route_goal is None or distance(state.route_goal,point)>25.
        at_leg = state.route_waypoint is None or distance(state.position,state.route_waypoint)<16.
        if state.route_waypoint is None or expired and (changed or at_leg):
            state.route_goal = point
            state.route_waypoint = state.terrain.waypoint(state.position,point,11.,bounds=state.bounds)
            if state.route_waypoint==state.position and distance(state.position,point)>12.:
                # A large planning margin can cut a narrow but navigable
                # passage off from the twelve-unit route grid.
                state.route_waypoint = state.terrain.waypoint(state.position,point,7.,bounds=state.bounds)
            state.route_retry = self.clock+3.+.13*(state.identity%12)

    def _npc_steer(self,state,destination,throttle,brake=True):
        destination = point = state.driver.clamp_to_map(destination)
        approach = 12.
        if state.terrain:
            self._plan_route(state,point)
            if brake and state.route_waypoint!=state.route_goal:
                throttle = min(throttle,.32)
                approach = 2.
            point = state.route_waypoint
        gap = distance(state.position,point)
        if (state.terrain and distance(state.position,destination)>12. and
                (state.shore_reverse is not None or abs(state.speed)<.1)):
            clearance = state.shore_clearance
            bow = shift(state.position,state.yaw,1.5)
            stern = shift(state.position,state.yaw,-1.5)
            if state.shore_reverse is not None or not state.terrain.water(bow,clearance):
                if state.shore_reverse is None:
                    state.shore_reverse = state.position
                if distance(state.shore_reverse,state.position)<10. and state.terrain.clip_water(state.position,stern,clearance)==stern:
                    # Reverse propulsion gives the actual rudder room to turn
                    # the bow off the coast. The ordinary physics still clips.
                    state.driver.point_at(point if gap>approach else destination)
                    state.driver.steer *= -1.
                    state.driver.throttle = -.3
                    return
        state.shore_reverse = None
        state.driver.throttle = min(throttle,max(.37,(gap-approach)/65.)) if brake else throttle
        if gap>approach or not brake:
            state.driver.point_at(point)
        else:
            state.driver.steer = 0.

    def _secondaries(self):
        out = []
        spotted_by_team = {}
        for state in self.fleet.living():
            enabled = self.aa if state.identity==PLAYER else not self.passive_target
            guns = state.ship['secondaries']
            if not guns:
                continue
            targets = []
            if enabled:
                if state.team not in spotted_by_team:
                    spotted_by_team[state.team] = [s for s in self.fleet.hostiles(state.identity)
                                                  if self.sight.is_spotted(state.team,s)]
                targets = spotted_by_team[state.team]
                if self.sight.weather:
                    targets = [ship for ship in targets if self.sight.in_view(state,ship)]
            mods = self.xi.secondary_modifiers() if state.identity==PLAYER else {}
            priority = self.fleet.ships.get(self.secondary_goal) if state.identity==PLAYER else None
            if priority is not None and not secondary_clear(state,priority.position,self.smoke):
                out += secondary_unlock(self.w,self.secondary_goal)
                self.secondary_goal = 0
                priority = None
            if state.identity==PLAYER and 26 in self.skills:
                targets = [priority] if priority is not None and priority in targets else []
            reach = max(g['distance'] for g in guns)*mods.get('GSMaxDist',1.)
            ranked = sorted((s is not priority,distance(state.position,s.position),s.identity,s) for s in targets)
            target,gap = None,float('inf')
            for _,length,identity,candidate in ranked:
                if length<=reach and (candidate is priority or secondary_clear(state,candidate.position,self.smoke)):
                    target,gap = candidate,length
                    break
            active = secondary_targets(state,target,guns,gap,mods)
            if active!=state.secondary_targets:
                state.secondary_targets = active
                out += [select(state.identity),self.w.property('Vehicle','atbaTargets',active),select()]
            mask, trails = 0, []
            for i,gun in enumerate(guns):
                if not active[i] or self.clock<state.secondary_ready[i]:
                    continue
                aim = target.projected(gap*30./(gun['ammo'][0][1]*2.75))
                if not secondary_can_fire(state,gun,target,aim,self.smoke):
                    continue
                factor = self.player_reload() if state.identity==PLAYER else state.driver.reload_factor
                state.secondary_ready[i] = self.clock+gun['delay']*factor*mods.get('GSShotDelay',1.)
                self.shots_by_owner[state.identity]['secondary'+gun['ammoTypes'][0]] += min(4,gun['barrels'])
                mask |= 1 << i
                trails += self.effects.shells(self.clock,state.driver,aim,gun,0,[0],gun['power'],secondary=i,modifiers=mods,
                                               target_shift=self.target_shift[target.identity])
            out += secondary_animation(self.w,state.identity,mask)
            out += trails
        return out

    def apply_objective_bonuses(self,delta,changed):
        if self.objectives.mode!='arms_race':
            return []
        if not changed and not any(team.get('recovery') for team in self.objectives.buffs):
            return []
        out = []
        for state in self.fleet.living():
            bonus = self.objectives.bonuses(state.team,state.ship['species'])
            self.effects.damage_factors[state.identity] = bonus['damage']*self.damage_base.get(state.identity,1.)
            new_full = int(round(state.ship['hp']*bonus['max_hp']))
            added = new_full-state.full
            state.full = new_full
            if state.repair is not None:
                state.repair.full = new_full
            state.buff_heal += state.full*bonus['heal_per_second']*delta
            heal = min(int(state.buff_heal),state.full-state.hp-added)
            state.buff_heal -= int(state.buff_heal)
            if added or heal:
                state.hp += added+heal
                out += [select(state.identity),self.w.property('Vehicle','health',float(state.hp)),select()]
            if state.identity==PLAYER:
                self.hp,self.full = state.hp,state.full
                self.air.aircraft_health_factor = bonus['aircraft_max_hp']
                self.air.aircraft_recovery = bonus['aircraft_heal_per_second']
                if state.driver.reload_factor!=bonus['reload']:
                    out.append(select(PLAYER))
                    out += self.reload_modifiers(bonus['reload'])
                    out.append(select())
            elif self.fleet_air and state.identity in self.fleet_air.wings:
                wing = self.fleet_air.wings[state.identity]
                wing.aircraft_health_factor = bonus['aircraft_max_hp']
                wing.aircraft_recovery = bonus['aircraft_heal_per_second']
            state.driver.reload_factor = bonus['reload']
        self.enemy_hp = self.fleet.ships[BOT].hp
        self.enemy_full = self.fleet.ships[BOT].full
        return out

    def tick(self,elapsed):
        if elapsed-self.clock+1e-9<self.step_interval or self.outcome:
            return []
        previous,delta = self.clock,min(.5,elapsed-self.clock)
        self.clock = elapsed
        self.sight.invalidate_contacts()
        out = self.consumables.tick(previous) if self.hp>0 else []
        self.fleet.ships[PLAYER].hp = self.hp
        previous_positions = dict((s.identity,s.position) for s in self.fleet.living())
        for state in sorted(self.fleet.ships.values(),key=lambda s:s.identity):
            out += state.fire.tick()
            if state.hp>0:
                if state.modules.until:
                    out += state.modules.repair(self.w,self.clock)
                if state.identity!=PLAYER:
                    if not self.passive_target and not self.outcome:
                        state.hp,repair = state.repair.tick(self.w,previous,elapsed,state.hp)
                        out += repair
                    out += self._npc(state,delta)
                state.driver.advance(delta)
        self.enemy_hp = self.fleet.ships[BOT].hp
        moving = sorted(self.fleet.living(),key=lambda s:s.identity)
        collisions = self.ship_contacts.resolve([s.collider for s in moving],previous_positions,delta)
        for state in moving:
            out += state.driver.motion_updates(self.w)
        for owner,target,damage in collisions:
            out += self.score(owner==PLAYER,damage,source='ram',target=target,owner=owner,settle=False)
        if collisions:
            self.outcome = self.fleet.outcome()
        if self.outcome:
            return out
        self.sight.invalidate_contacts()
        out += self.tick_smoke(dict((ship.identity,ship.position) for ship in self.fleet.living()))
        out.append(select())
        if elapsed>=self.map_at:
            out += self.vision()
        self.air.position,self.air.yaw = self.player.position,self.player.yaw
        self.air.enemy_position,self.air.enemy_yaw = self.bot.position,self.bot.yaw
        self.air.enemy_velocity = (self.bot.speed*SCALE*math.sin(self.bot.yaw),self.bot.speed*SCALE*math.cos(self.bot.yaw))
        self.air.aa = self.aa and self.hp>0
        out += self.fleet_air.tick(elapsed,delta) if self.fleet_air else self.air.tick(self.w,elapsed)
        self.sight.invalidate_contacts()
        if self.air.catapult_lost:
            self.air.catapult_lost = False
            out += self.consumables.lost_plane()
        self.stats['sorties'],self.stats['planesLost'] = self.air.sorties,self.air.lost
        self.hit_counts['planesDownByShip'] = self.air.down_by_ship
        self.hit_counts['planesDownByFighter'] = self.air.down-self.air.down_by_ship
        while self.stats['planesDown']<self.air.down:
            out.append(self.w.method('Avatar','onRibbon',[PLANE]))
            self.stats['planesDown'] += 1
        out += self.xi.tick()
        if self.held and self.slot_pending is None and elapsed>=self.repeat_at and self.hp>0:
            out += self.click()
        out += self._secondaries()
        health = dict((key,state.hp) for key,state in self.fleet.ships.iteritems())
        packets,hits = self.effects.resolve_many(elapsed,self.fleet.ships.values(),health)
        out += packets
        out += self.armor_feedback()
        for contact in self.effects.armor_contacts:
            self.armor_counts[(contact['owner'],contact['target'],contact['kind'],contact['weapon'])] += 1
            if not contact['damage']:
                pair = contact['owner'],contact['target']
                channel = 'bomb' if contact['weapon']==BOMB else contact['source'].replace('receivedSecondary','secondary')
                self.fleet.hits.setdefault(pair,Counter())[channel] += 1
        for owner,target,kind,source in sorted(hits,key=self.effects.hit_order.get):
            points,count = hits[(owner,target,kind,source)]
            if owner==PLAYER and source=='air':
                self.air.hits += count
            out += self.score(owner==PLAYER,points,kind,count,source,target,owner,settle=False)
        if hits:
            self.outcome = self.fleet.outcome()
        if not self.outcome:
            for owner,item,target in self.effects.impacts:
                out += self.fleet.ships[target].fire.impact(owner,item)
        return out
