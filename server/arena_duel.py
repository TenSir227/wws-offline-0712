"""Small local arcade match for the 1219756 Ocean scene. Python 2.7."""
from __future__ import print_function
import math
import os
import pickle
import struct
import sys
from collections import Counter

from arena_codec import message, select
from arena_superships import SupershipActions, SPECIAL, ALTERNATE
from arena_collision import HullCollider, ShipContacts
from arena_consumables import Consumables, FIGHTER, NpcRepairParty
from arena_fire import EnemyFires
from arena_secondary import SecondaryBatteries,secondary_clear,secondary_unlock
from arena_smoke import SmokeField
from arena_torpedoes import NpcTorpedoes
from arena_main_slots import MainSlots
from arena_vision import OceanVision
from arena_effects import (Effects, SCALE, PLAYER, BOT, MAIN, TORPEDO, BOMB, FRAG, PLANE,
                           direction, distance, shift, minimap, OCEAN_HALF_SIZE, inside_ocean, SECONDARY)
from arena_effects import BOMB_ARMOR_RIBBONS, barrel_counts, spawn_yaws
from arena_skills import reload_bonus
from arena_modules import Modules, MAIN_GUN, TUBE


# In build 1219756 RibbonInfo.create needs a SubRibbon with a valid parent.
# Bare categories 0 and 2 have no parent and crash the hit notification.
HIT_RIBBONS = {MAIN:15, TORPEDO:1, BOMB:21, SECONDARY:13}
SINK_SECONDS = 14.
# Surface entries with useOneShot in the supplied 1219756 client. The stock
# selector uses 0 for individual items and 1 for the remaining group.
SINGLE_SLOTS = frozenset((
    'PBSC103','PBSC104','PBSC105','PBSC106','PBSC107','PBSC108','PBSC109','PBSC110',
    'PBSD102','PBSD103','PBSD104','PBSD105','PBSD106','PBSD107','PBSD108','PBSD109',
    'PBSD110','PBSD506','PBSD517','PBSD605','PUSC506','PUSD503','PUSD507','PXSC006'))


def ship_loss(w,driver,owner):
    """The roster notification and the native hull animation are separate."""
    identity=driver.identity
    speed=driver.speed*SCALE
    velocity=(speed*math.sin(driver.yaw),0.,speed*math.cos(driver.yaw))
    # A whole hull (crack 0), generic health loss, no ammo-specific effect.
    # The client owns the wreck from this point. Do not teleport or refloat it.
    return [select(identity),w.property('Vehicle','enginePower',0),
            w.method('Vehicle','kill',[0,0,0,SINK_SECONDS,0,(.05,.14),driver.position,velocity]),
            w.property('Vehicle','isAlive',0),select(),
            w.method('Avatar','receiveVehicleDeath',[identity,owner,0])]


def approach(current, target, step):
    return current + max(-step, min(target-current, step))


def finite(value):
    return not (math.isnan(value) or math.isinf(value))


class Driver(object):
    def __init__(self, stats, position, yaw, identity):
        self.maximum, self.turn, self.response = stats
        self.reload_factor = self.instruction_speed = 1.
        self.power_factor = self.engine_delay = self.rudder_factor = 1.
        self.acceleration = (1.,1.)
        self.position, self.yaw = position, yaw
        self.identity = identity
        self.throttle = self.steer = self.speed = self.rudder = 0.
        self.travelled = 0.
        self.last_speed = (0,1)
        self.last_power = 0
        self.last_rudder = 0.
        self.terrain,self.bounds,self.shore_clearance = None,None,0.

    def clamp_to_map(self,point):
        if self.bounds is None:
            return inside_ocean(point)
        x,y,z = point
        west,south,east,north = self.bounds
        return min(east,max(west,x)),y,min(north,max(south,z))

    def update(self):
        x,y,z = self.position
        # 1219756 uses different angle order for CreateEntityDetailed
        # (yaw, pitch, roll) and AvatarUpdateNoAliasDetailed (roll, pitch,
        # yaw). A southbound ship has yaw pi and must never roll by pi.
        return message(28, struct.pack('<I6f',self.identity,x,y,z,0.,0.,self.yaw), True)

    def advance(self, delta):
        self.rudder = approach(self.rudder, self.steer, delta * 2 * self.rudder_factor / self.response)
        desired = self.throttle*self.maximum*self.instruction_speed*self.power_factor
        self.speed = approach(self.speed,desired,self.maximum*delta/(18.*self.acceleration[int(self.throttle<0)]*self.engine_delay))
        if self.speed:
            x, _, z = self.position
            distance = self.speed * delta * SCALE
            self.yaw += self.rudder * distance * 15. / self.turn
            self.yaw = (self.yaw + math.pi) % (2 * math.pi) - math.pi
            x += distance * math.sin(self.yaw)
            z += distance * math.cos(self.yaw)
            # Slide along the edge, keeping the ability to steer back in.
            point = self.clamp_to_map((x,0.,z))
            if self.terrain is not None:
                water = self.terrain.clip_water(self.position,point,self.shore_clearance)
                if water!=point:
                    self.speed = 0.
                point = water
            x,_,z = point
            self.travelled += math.hypot(x-self.position[0],z-self.position[2])*.03
            self.position = (x,0.,z)

    def motion_updates(self, w):
        out = [self.update()]
        speed = (int(round(abs(self.speed)*2*2.61)), -1 if self.speed < 0 else 1)
        if speed != self.last_speed:
            out += [select(self.identity), w.property('Vehicle','speedSignDir',speed[1]),
                    w.property('Vehicle','serverSpeedRaw',speed[0])]
            self.last_speed = speed
        # calcEnginePower in 1219756 evaluates (enginePower / 10.) ** 3.
        # Replicate only changes in the effect level, including reverse/stop.
        power=int(round(10.*min(1.,abs(self.speed)/max(.001,self.maximum))))
        if self.last_power!=power:
            out += [select(self.identity),w.property('Vehicle','enginePower',power)]
            self.last_power=power
        if self.last_rudder != self.rudder:
            out += [select(self.identity), w.method('Vehicle','updateRudderAngles',[self.rudder])]
            self.last_rudder = self.rudder
        return out

    def step(self, w, delta):
        self.advance(delta)
        return self.motion_updates(w)

    def point_at(self, goal):
        turn = (direction(self.position, goal) - self.yaw + math.pi) % (2 * math.pi) - math.pi
        self.steer = min(1., max(-1., 2. * turn - self.rudder * .45))

    def projected(self, seconds):
        return shift(self.position, self.yaw, self.speed * seconds * SCALE)


class Duel(object):
    def __init__(self, w, ship, bot, air, fleet_managed=False):
        self.w, self.air = w, air
        # Explicit interactive fixture; never enabled by the daily launcher.
        self.trace_battle = os.environ.get('WWS0712_UI_TEST') == '1'
        self.passive_target = (self.trace_battle and
                               os.environ.get('WWS0712_QA_PASSIVE') == '1')
        own_yaw,enemy_yaw = spawn_yaws()
        self.player = Driver(ship['motion'],air.position,own_yaw,PLAYER)
        self.bot = Driver(bot['motion'],air.enemy_position,enemy_yaw,BOT)
        self.player.acceleration = ship.get('acceleration',(1.,1.))
        self.bot.acceleration = bot.get('acceleration',(1.,1.))
        self.player.observation = ship.get('vision',(1.,1.))
        self.bot.observation = bot.get('vision',(1.,1.))
        self.target_shift = {PLAYER:ship.get('targetShift',1.),BOT:bot.get('targetShift',1.)}
        self.player.collider = HullCollider(self.player,ship,0)
        self.bot.collider = HullCollider(self.bot,bot,1)
        self.ship_contacts = ShipContacts()
        self.player.flood_chance = ship['flood'][0]
        self.bot.flood_chance = bot['flood'][0]
        self.hp = self.full = ship['hp']
        self.skills = ship.get('skills',{})
        self.player_species = ship['species']
        self.indications = {}
        self.modules = {PLAYER:Modules(ship,self.player), BOT:Modules(bot,self.bot)}
        self.air.command = self
        self.air.fit_skills(self.skills)
        self.enemy_hp = self.enemy_full = bot['hp']
        self.clock = self.map_at = 0.
        self.step_interval = .1
        self.next_bot, self.salvos = 22., 0
        self.guns, self.tubes = ship['guns'], ship['tubes']
        self.bot_guns = bot['guns']
        self.bot_slots = MainSlots(self.bot_guns)
        self.bot_torpedoes = NpcTorpedoes(bot['tubes'])
        self.gun_ready = [0.] * (self.guns['count'] if self.guns else 0)
        self.tube_ready = [0.] * (self.tubes['count'] if self.tubes else 0)
        self.slot_mask = None
        self.check_slots = False
        self.slot_pending = None
        self.tube_spent = [0] * len(self.tube_ready)
        self.tube_choice = None
        from port_ships import SHIPS
        self.single_slots = SHIPS.get(ship.get('sid'),{}).get('index') in SINGLE_SLOTS
        # Use the selected artillery module, including sub-two-second and
        # slow batteries. Do not impose the old practice-mode cooldown.
        self.reload = self.guns['delay']*self.guns.get('reloadFactor',1.) if self.guns else 0.
        self.torp_reload = self.tubes['delay']*self.tubes.get('reloadFactor',1.) if self.tubes else 0.
        self.effects = Effects(w)
        self.smoke = SmokeField(w)
        self.smoke_seconds = None
        # Use the same fitted armor in duels and in fleets. FleetDuel
        # installs preloaded meshes itself after building the roster.
        self.effects.armored = not fleet_managed
        # Practice scenes load each mesh on the first nearby shot. Some
        # catalog-only entries have no playable resource or contact surface.
        self.shots = self.effects.shots
        self.hit_counts, self.breakdown = Counter(),Counter()
        self.air.effects = self.effects
        self.air.enemy_full = self.enemy_full
        self.air.configure_defense(ship['auras'],bot['auras'],bot['consumables'].get(FIGHTER),
                                   ship['aa'],bot['aa'])
        self.damage = 0
        self.stats = dict(received=0, restored=0, mainHits=0, torpedoHits=0, bombHits=0, airDamage=0,
                          sorties=0, planesDown=0, planesLost=0, fires=0, fireDamage=0,
                          secondaryHits=0,secondaryDamage=0)
        self.stats.update(floods=0,floodDamage=0)
        self.xi = SupershipActions(self,ship.get('sid'))
        self.consumables = Consumables(self,ship)
        self.enemy_fires = EnemyFires(self,bot)
        self.enemy_repair = NpcRepairParty(BOT,bot)
        self.secondaries = SecondaryBatteries(self,ship,bot)
        self.outcome = None
        self.cursor = {}
        self.ammo = self.weapon = self.goal = 0
        self.secondary_goal = 0
        self.held = False
        self.repeat_at = 0.
        self.aa = True
        self.sight = OceanVision(self,ship,bot)
        self.effects.torpedo_visible = self.sight.torpedo_visible
        self.air.can_see_patrol = self.sight.plane_visible

    def vision(self,force=False):
        self.map_at = self.clock + .5
        return self.sight.update(force)+self.skill_markers()

    def skill_markers(self):
        if 28 not in self.skills and 34 not in self.skills:
            return []
        if hasattr(self,'fleet'):
            enemies = self.fleet.hostiles(PLAYER) if self.hp>0 else []
            count = sum(s.main_slots.target==PLAYER for s in enemies)
        else:
            enemies = [self.bot] if self.hp>0 and self.enemy_hp>0 else []
            count = int(bool(enemies) and self.bot_slots.target==PLAYER)
        messages = []
        if 28 in self.skills and self.indications.get('priority')!=count:
            self.indications['priority'] = count
            messages.append(self.w.method('Avatar','capturedAsAGoal',[count]))
        if 34 in self.skills and self.player_species!='AirCarrier':
            sector = None
            if enemies:
                start = self.player.position
                enemy = min(enemies,key=lambda s:(distance(start,s.position),s.identity))
                # The native indicator draws the midpoint of a 16-sector ring.
                sector = int(math.floor(direction(start,enemy.position)*8./math.pi))%16
            if self.indications.get('sector')!=sector:
                self.indications['sector'] = sector
                messages.append(self.w.method('Avatar','hideIntuitionIndicator',[]) if sector is None
                                else self.w.method('Avatar','setIntuitionAngle',[sector]))
        return [select()]+messages if messages else []

    def incoming_alert(self,owner,gap,first):
        if 19 not in self.skills or gap<self.skills[19]['alertMinDistance']:
            return []
        if any(e['at']-e['born']>6. and not e.get('land') for e in self.effects.pending[first:]):
            return [select(),self.w.method('Avatar','artilleryAlert',[owner])]
        return []

    def tick_smoke(self,positions):
        out = self.smoke.tick(self.clock,positions)
        remaining = self.smoke.remaining(self.player.position) if self.hp>0 else 0.
        seconds = int(remaining) if remaining else None
        if self.smoke_seconds!=seconds:
            self.smoke_seconds = seconds
            method = 'clientInsideSmoke' if remaining else 'vehicleLeaveSmoke'
            out += [select(),self.w.method('Avatar',method,[remaining] if remaining else [])]
        return out

    def player_reload(self):
        return self.player.reload_factor*reload_bonus(self.skills,self.hp,self.full)

    def start_batteries(self):
        # The native client starts a full reload when the countdown ends.
        # Gate the server as well, even before the first slot mask arrives.
        factor = self.player_reload()
        self.gun_ready = [self.clock+self.reload*factor]*len(self.gun_ready)
        # 1219756 starts every torpedo group at the same battle boundary.
        # Its local timer already includes the fitted launcher and crew.
        self.tube_ready = [self.clock+self.torp_reload*factor]*len(self.tube_ready)
        if self.bot_guns:
            guns = self.bot_guns
            self.next_bot = max(self.next_bot,guns['delay']*guns.get('reloadFactor',1.)*self.bot.reload_factor)

    def reload_modifiers(self,bonus):
        # The client's shooter.shotDelay already includes modernizations
        # from ShipConfig. Send just the live modifier for artillery.
        out = []
        if self.guns:
            out.append(self.w.method('Vehicle','setModifierCoefArtilleryReload',[bonus]))
        if self.tubes:
            out.append(self.w.method('Vehicle','setModifierCoefTorpedoesReload',[bonus]))
        return out

    def initial(self):
        w = self.w
        out = self.vision(True)
        out += [self.player.update(),self.bot.update(),select(),
                w.property('Avatar','useATBAandAirDefense',1), select(PLAYER)]
        out += self.reload_modifiers(self.player.reload_factor)
        return out + [select()] + self.xi.initial()

    def handle(self, method, raw):
        if self.outcome or not raw.startswith('\0'*4):
            return []
        data = raw[4:]
        if method in (34,35) and len(data)==4:
            value = struct.unpack('<f',data)[0]
            if not finite(value):
                return []
            if method == 34:
                self.player.throttle = min(1.,max(-.5,value))
            else:
                self.player.steer = min(1.,max(-1.,value))
        elif method == 43 and len(data)==13:
            x,y,z,weapon = struct.unpack('<3fB',data)
            if weapon in (0,2):
                if all(-5000. <= v <= 5000. for v in (x,y,z)):
                    self.cursor[weapon] = (x,y,z)
                else:
                    self.cursor.pop(weapon,None)
        elif method == 44 and len(data)==22:
            kind, lock, key = struct.unpack_from('<BBq',data)
            if kind in (0,2):
                self.goal = key if lock and key == BOT else 0
            elif kind==4:
                self.air.select_air_target(lock,key)
            elif kind==1:
                self.secondary_goal = BOT if (lock==3 and key==BOT and self.enemy_hp>0
                                              and self.sight.enemy_visible) else 0
                if self.secondary_goal and not secondary_clear(self.player,self.bot.position,self.smoke):
                    self.secondary_goal = 0
                    return secondary_unlock(self.w,key)
        elif method == 29 and len(data)==4:
            kind,value = struct.unpack('<HH',data)
            if kind in (0x0712,0x0713,0x0714) and self.guns and self.weapon==0:
                self.slot_mask = value & ((1 << len(self.gun_ready))-1)
                if kind==0x0714:
                    self.check_slots = True
                if kind==0x0713 and self.slot_pending is not None:
                    group,at,prior = self.slot_pending
                    self.slot_pending = None
                    if self.clock-at<=.35 and self.hp>0:
                        current = self.slot_mask
                        self.slot_mask &= prior
                        try:
                            return self.click(group)
                        finally:
                            self.slot_mask = current
            elif kind==1 and self.tubes and value in (0,1):
                self.tube_choice = value
        elif method == 30 and len(data)==4:
            value = struct.unpack('<I',data)[0]
            if value in (0,2,3):
                self.weapon = value
                self.held = False
                self.check_slots = False
                self.slot_pending = None
                self.slot_mask = None
                return [select(),self.w.property('Avatar','selectedWeapon',value),select(PLAYER),
                        self.w.property('Vehicle','selectedWeapon',value),select()]
        elif method == 31 and len(data)==4 and self.tubes:
            value = struct.unpack('<I',data)[0]
            if value < self.tubes['count']:
                return [select(), self.w.property('Avatar','selectedTorpedoGroup',value)]
        elif method == 32 and len(data)==4 and self.guns:
            value = struct.unpack('<I',data)[0]
            if self.xi.pending:
                return []
            if value < len(self.guns['ammo']) and value != self.ammo:
                self.ammo = value
                switch = 1.
                if 21 in self.skills and all(t<=self.clock for t in self.gun_ready):
                    switch = self.skills[21]['switchAmmoReloadCoef']
                deadline = self.consumables.gun_deadline(self.reload*self.player_reload()*switch)
                self.gun_ready = [max(ready,deadline) if self.xi.burst else deadline for ready in self.gun_ready]
                return [select(PLAYER),self.w.method('Vehicle','setAmmoArtilleryGun',[value]),select()]
        elif method == 18 and not data:
            self.aa = not self.aa
            self.air.aa = self.aa
            out = [select(),self.w.property('Avatar','useATBAandAirDefense',self.aa)]
            self.air.sync_defense(self.w,out)
            return out
        elif method == 21 and len(data)==1:
            if ord(data) in (SPECIAL,ALTERNATE):
                return self.xi.change(ord(data))
            return self.consumables.use(ord(data))
        elif method in (14,15) and not data and self.guns:
            if self.weapon != 0:
                return []
            self.held = method==14
            if self.check_slots:
                self.check_slots = False
                self.slot_pending = (method==15,self.clock,self.slot_mask)
                return []
            return self.click(method==15)
        elif method == 16 and not data:
            self.held = False
        elif method == 17 and not data and self.single_slots:
            out = []
            for i,used in enumerate(self.tube_spent):
                if used:
                    out += self.reload_group(i)
            return out
        elif method == 40 and len(data)==5 and self.tubes:
            return self.launch(*struct.unpack('<IB',data))
        return []

    def click(self, salvo=False):
        target = self.cursor.get(0)
        if not self.guns or self.outcome or target is None:
            return []
        mounts = [i for i,t in enumerate(self.gun_ready) if t <= self.clock and MAIN_GUN+i not in self.player.modules.until and
                  (self.slot_mask is None or self.slot_mask & (1 << i))]
        if not mounts:
            return []
        length = distance(self.player.position,target)
        if length < 1.:
            return []
        if self.xi.pending:
            return []
        limit = self.xi.range(self.consumables.gun_range(self.guns['distance']),self.xi.burst_selected)
        if length > limit:
            target = shift(self.player.position,direction(self.player.position,target),limit)
        self.repeat_at = self.clock + .3
        if self.xi.burst_selected:
            return self.xi.begin(mounts,target)
        if not salvo:
            mounts = mounts[:1]
        for i in mounts:
            self.gun_ready[i] = self.consumables.gun_deadline(self.reload*self.player_reload())
        return self.fire_group(mounts,target,self.guns,self.ammo,self.xi.modifiers())

    def fire_group(self,mounts,target,guns,ammo,modifiers,once=None):
        sys.stdout.write('ocean fire %s focus %s aim %s bot %s mounts %s\n'%(
            round(self.clock,2),self.goal,target,self.bot.position,mounts))
        count = sum(barrel_counts(self.guns,range(len(self.gun_ready))))
        # Balance the arcade mode by total reload cycle. Accurate full
        # volleys remain stronger on slow-loading ships.
        power = max(1,int(self.enemy_full * (.072 + min(self.reload,12.) * .017) / count))
        out = [select(PLAYER),self.w.method('Vehicle','shootGuns',[sum(1<<i for i in mounts)]),select()]
        if once is not None:
            # shootGuns starts each native reload. Its one-time multiplier is
            # applied on top of the normal persistent ship modifier.
            out.insert(2,self.w.method('Vehicle','setOneTimeArtilleryReload',[once/self.reload]))
        self.sight.fired(PLAYER)
        mods = dict(modifiers,effectiveRange=self.xi.range(self.consumables.gun_range(guns['distance']),once is not None))
        return out + self.effects.shells(self.clock,self.player,target,guns,ammo,mounts,power,modifiers=mods,
                                         target_shift=self.target_shift.get(self.goal,1.))

    def reload_group(self, i):
        self.tube_spent[i] = 0
        self.tube_ready[i] = self.clock + self.torp_reload*self.player_reload()
        return [select(PLAYER),self.w.method('Vehicle','startTorpedoTubeReload',[i]),select()]

    def launch(self, mask, salvo):
        if not self.tubes or salvo not in (0,1):
            return []
        relative = self.cursor.get(2)
        if not relative or math.hypot(relative[0],relative[2]) < .01:
            return []
        available = [i for i,t in enumerate(self.tube_ready) if mask & (1<<i) and t<=self.clock
                     and TUBE+i not in self.player.modules.until]
        if not available:
            return []
        i = min(available, key=lambda k: (-self.tube_spent[k],k))
        item, speed, limit, arming = self.tubes['ammo'][self.xi.tube_index]
        yaw = math.atan2(relative[0],relative[2])
        maximum = self.tubes['launchers'][i].get('barrels',self.tubes['barrels'])
        individual = self.single_slots and self.tube_choice == 0
        used = self.tube_spent[i]
        count = 1 if individual else maximum - used
        self.tube_spent[i] += count
        power = (self.tubes['ammoPower'][self.xi.tube_index] if self.xi.alternate else
                 self.tubes['launchers'][i]['ammo']['damage'])
        sys.stdout.write('ocean tubes %s %s count %s remaining %s\n'%(
            round(self.clock,2),i,count,maximum-self.tube_spent[i]))
        if self.single_slots and self.tube_choice is not None:
            # Stock 1219756 animations consume one zero-based model index,
            # or the suffix beginning there in grouped mode. The selection
            # in the UI and the animation component are distinct properties.
            axis = (math.sin(yaw),0.,math.cos(yaw))
            out = [select(PLAYER),
                   self.w.method('Vehicle','syncTorpedoState',[self.xi.tube_index,self.tube_choice]),
                   self.w.method('Vehicle','shootTorpedo',[i,axis,self.effects.volley+1,used,bool(salvo)]),
                   select()]
            if self.tube_spent[i] == maximum:
                self.tube_spent[i] = 0
                self.tube_ready[i] = self.clock + self.torp_reload*self.player_reload()
            else:
                self.tube_ready[i] = self.clock + 2.
        else:
            out = self.reload_group(i)
        narrow = self.tube_choice==0 if self.tube_choice is not None else bool(salvo)
        return out + self.effects.trails(self.clock,PLAYER,self.player.position,yaw,item,
                   max(1.,speed*SCALE),arming,count,power,.085 if narrow else .16,'ship',limit)

    def score(self, mine, points, kind=MAIN, count=1, source='main', settle=True):
        if self.outcome or points <= 0 or (self.enemy_hp if mine else self.hp)<=0:
            return []
        if mine:
            subject, other = BOT, PLAYER
            value = min(self.enemy_hp,points)
            self.damage += value
            self.enemy_hp -= value
            hp = self.enemy_hp
            if source in ('fire','flood'):
                self.stats[source+'Damage'] += value
            elif source!='ram':
                self.stats[{MAIN:'mainHits',TORPEDO:'torpedoHits',BOMB:'bombHits',SECONDARY:'secondaryHits'}[kind]] += count
            if kind == SECONDARY:
                self.stats['secondaryDamage'] += value
            if source == 'air':
                self.stats['airDamage'] += value
            channel = ('airTorpedo' if kind==TORPEDO else 'bomb') if source=='air' else source
            if channel=='main':
                channel = 'mainHE'
        else:
            subject, other = PLAYER, BOT
            value = min(self.hp,points)
            self.hp -= value
            self.stats['received'] += value
            hp = self.hp
            channel = ('receivedTorpedo' if kind==TORPEDO else 'receivedRam' if source=='ram'
                       else 'receivedFire' if source=='fire'
                       else source if kind==SECONDARY else 'receivedAP' if source=='mainAP' else 'receivedHE')
        self.hit_counts[channel] += count
        self.breakdown[channel] += value
        w = self.w
        out = [select(subject), w.property('Vehicle','health',float(hp)),
               w.method('Vehicle','receiveDamagesOnShip',[[dict(vehicleID=other,damage=float(value))]]),select()]
        budget = self.effects.recoverable(other,subject,kind,source,value)
        if not mine:
            out += self.consumables.damage(value,'main' if source=='mainHE' else source,budget)
        elif not self.passive_target:
            out += self.enemy_repair.damage(w,value,source,hp,budget)
        if mine:
            if source not in ('fire','flood','ram') and not self.effects.has_armor_feedback(kind):
                out += [w.method('Avatar','onRibbon',[HIT_RIBBONS[kind]]) for _ in xrange(count)]
            hits = sum(self.stats[k] for k in ('mainHits','torpedoHits','bombHits'))+self.hit_counts['ram']
            data = pickle.dumps({(BOT,0):(hits,float(self.damage))},2)
            out.append(w.method('Avatar','receiveDamageStat',[data]))
        sys.stdout.write('ocean impact %s %s %s %s %s %s\n'%(round(self.clock,2),subject,source,count,value,hp))
        if hp == 0:
            if settle:
                self.outcome = 'win' if mine else 'loss'
            if mine:
                out.append(w.method('Avatar','onRibbon',[FRAG]))
            out += ship_loss(w,self.bot if mine else self.player,other)
        return out

    def _steer_bot(self):
        bot = self.bot
        if self.passive_target:
            bot.throttle = bot.steer = 0.
            return
        if not self.sight.can_see_player():
            target = self.sight.last_player or (0.,0.,0.)
            if distance(bot.position,target)<25.:
                target = shift(target,self.clock*.02,80.)
            bot.throttle = .4
            bot.point_at(target)
            return
        gap = distance(self.player.position,bot.position)
        if self.clock < 5.:
            return
        side = 1 if int(self.clock/66.)%2 == 0 else -1
        bot.throttle = .6 if gap > 310. else .4
        if max(abs(bot.position[0]),abs(bot.position[2])) > OCEAN_HALF_SIZE-90.:
            target = (0.,0.,0.)
        elif gap > 320.:
            target = self.player.position
        else:
            heading = direction(bot.position,self.player.position)
            angle = min(2.7,max(.65,1.55+(175.-gap)*.009))
            target = shift(bot.position,heading+side*angle,80.)
        bot.point_at(target)

    def armor_feedback(self):
        out = []
        # The worker runs unbuffered. Python 2 prints a dict to a file in
        # many small writes. Format in memory, then publish the whole frame.
        if self.trace_battle and self.effects.armor_contacts:
            stamp = round(self.clock,2)
            sys.stdout.write(''.join('ocean armor %s %s\n'%(stamp,c) for c in self.effects.armor_contacts))
        for contact in self.effects.armor_contacts:
            target = contact.get('target')
            if target in self.modules:
                if hasattr(self,'fleet'):
                    protected = self.fleet.ships[target].fire.immune_until>self.clock
                else:
                    protected = self.consumables.active(0) if target==PLAYER else self.enemy_fires.immune_until>self.clock
                if not protected:
                    out += self.modules[target].contact(self.w,self.clock,contact)
            if contact['owner'] != PLAYER:
                if not hasattr(self,'fleet') and contact.get('weapon') in (MAIN,SECONDARY):
                    if contact['weapon']==MAIN:
                        self.hit_counts['incomingMain'+contact['kind']] += 1
                        channel = 'receivedAP' if contact['source']=='mainAP' else 'receivedHE'
                    else:
                        channel = contact['source']
                    if not contact['damage']:
                        self.hit_counts[channel] += 1
                continue
            result = contact['kind']
            if contact.get('weapon')==BOMB:
                self.hit_counts['armorBomb'+result] += 1
                out.append(self.w.method('Avatar','onRibbon',[BOMB_ARMOR_RIBBONS[result][0]]))
                if not contact['damage']:
                    self.stats['bombHits'] += 1
                    self.hit_counts['bomb'] += 1
                continue
            self.hit_counts['armor'+result] += 1
            secondary = contact['source'].startswith('secondary')
            if not secondary:
                self.hit_counts['armorMain'+result] += 1
            elif result=='citadel':
                self.hit_counts['armorSecondarycitadel'] += 1
            ribbon = 13 if secondary else {'overpenetration':14,'penetration':15,
                        'shatter':16,'ricochet':17,'citadel':8}[result]
            out.append(self.w.method('Avatar','onRibbon',[ribbon]))
            if secondary and result=='citadel':
                out.append(self.w.method('Avatar','onRibbon',[8]))
            # A blocked shell is still a hit. Positive damage is counted by
            # score(); do not count those contacts twice.
            if not contact['damage']:
                self.stats['secondaryHits' if secondary else 'mainHits'] += 1
                self.hit_counts[contact['source']] += 1
        return out

    def _bot_fire(self,delta=None):
        guns = self.bot_guns
        if self.passive_target or not guns:
            return []
        delta = self.step_interval if delta is None else delta
        if not self.sight.can_see_player():
            return self.bot_slots.update(self.w,self.bot,None,None,delta,self.clock)[0]
        gap = distance(self.player.position,self.bot.position)
        offset = (3., -8., 0., 12., -3., 6., -1.)[self.salvos % 7]
        aim = self.player.projected(.55*gap/75.)
        aim = shift(aim,direction(self.bot.position,aim),0.,offset)
        out,mounts = self.bot_slots.update(self.w,self.bot,PLAYER,aim,delta,self.clock)
        mounts = [i for i in mounts if MAIN_GUN+i not in self.bot.modules.until]
        if not mounts or self.clock<self.next_bot or gap>guns['distance'] or gap<1.:
            return out
        self.next_bot = self.clock + guns['delay']*guns.get('reloadFactor',1.)*self.bot.reload_factor
        self.salvos += 1
        mounts = mounts[:3]
        power = max(1,int(self.full * .094 / sum(barrel_counts(guns,xrange(min(3,guns['count']))))))
        out += self.bot_slots.fire(self.w,self.bot,mounts)
        self.sight.fired(BOT)
        first = len(self.effects.pending)
        out += self.effects.shells(self.clock,self.bot,aim,guns,0,mounts,power,target_shift=self.target_shift[PLAYER])
        return out+self.incoming_alert(BOT,gap,first)

    def tick(self, elapsed):
        if elapsed-self.clock+1e-9 < self.step_interval or self.outcome:
            return []
        previous = self.clock
        delta = min(.5,elapsed-previous)
        self.clock = elapsed
        out = self.consumables.tick(previous)
        out += self.enemy_fires.tick()
        for system in self.modules.itervalues():
            out += system.repair(self.w,self.clock)
        if self.outcome:
            return out
        if not self.passive_target:
            self.enemy_hp,repair = self.enemy_repair.tick(self.w,previous,elapsed,self.enemy_hp)
            out += repair
        self._steer_bot()
        drivers = (self.player,self.bot)
        previous_positions = dict((d.identity,d.position) for d in drivers)
        for driver in drivers:
            driver.advance(delta)
        collisions = self.ship_contacts.resolve([d.collider for d in drivers],previous_positions,delta)
        for driver in drivers:
            out += driver.motion_updates(self.w)
        for owner,_,damage in collisions:
            out += self.score(owner==PLAYER,damage,source='ram',settle=False)
        if not self.hp or not self.enemy_hp:
            self.outcome = 'draw' if not (self.hp or self.enemy_hp) else 'loss' if not self.hp else 'win'
            return out
        out += self.tick_smoke({PLAYER:self.player.position,BOT:self.bot.position})
        if out:
            out.append(select())
        if elapsed >= self.map_at:
            out += self.vision()
        self.air.position, self.air.enemy_position = self.player.position, self.bot.position
        self.air.yaw = self.player.yaw
        self.air.enemy_yaw = self.bot.yaw
        self.air.enemy_velocity = (self.bot.speed * SCALE * math.sin(self.bot.yaw),
                                   self.bot.speed * SCALE * math.cos(self.bot.yaw))
        self.air.aa = self.aa
        out += self.air.tick(self.w,elapsed)
        if self.air.catapult_lost:
            self.air.catapult_lost = False
            out += self.consumables.lost_plane()
        self.stats['sorties'] = getattr(self.air,'sorties',0)
        self.stats['planesLost'] = getattr(self.air,'lost',0)
        self.hit_counts['planesDownByShip'] = self.air.down_by_ship
        self.hit_counts['planesDownByFighter'] = self.air.down-self.air.down_by_ship
        while self.stats['planesDown'] < getattr(self.air,'down',0):
            out += [select(),self.w.method('Avatar','onRibbon',[PLANE])]
            self.stats['planesDown'] += 1
        out += self.xi.tick()
        if self.held and self.slot_pending is None and elapsed >= self.repeat_at:
            out += self.click()
        out += self._bot_fire(delta)
        if not self.passive_target and self.bot_torpedoes.launchers and self.sight.can_see_player():
            _,torpedoes = self.bot_torpedoes.aim(self,self.bot,self.player,delta)
            out += torpedoes
        out += self.secondaries.tick()
        packets, hits = self.effects.resolve(elapsed,self.player,self.bot,{PLAYER:self.hp,BOT:self.enemy_hp})
        out += self.armor_feedback()
        if packets:
            out += [select()] + packets
        for key in sorted(hits,key=self.effects.hit_order.get):
            owner, kind, source = key
            points, count = hits[key]
            if owner == PLAYER and source == 'air':
                self.air.hits += count
            out += self.score(owner == PLAYER,points,kind,count,source,settle=False)
        if not self.hp or not self.enemy_hp:
            self.outcome = 'draw' if not (self.hp or self.enemy_hp) else 'loss' if not self.hp else 'win'
        if not self.outcome:
            for owner,item in self.effects.impacts:
                if owner == PLAYER:
                    out += self.enemy_fires.impact(item)
        return out
