# coding: utf-8
"""Local 1219756 dock, matchmaking, arena and return to port."""
from __future__ import print_function
import copy,json,math,os,pickle,random,struct,time,traceback,zlib
from arena_codec import ArenaCodec,message,select
from arena_fitting import apply_fitting, compact, concealment, sensor_consumables
from native_bootstrap import DEFAULT_PLAYER_NAME,ROOT,account_calls,account_stats,player_name_bytes,stream
from port_changes import call,blob
import port_ships,port_store,port_items,port_changes,port_campaigns,arena_results,port_modifiers
from arena_air import AirWing, CATALOG as AIR_DECKS
from arena_armor import HullArmor
from arena_duel import Duel
import arena_dispersion
import arena_armor_style
from arena_effects import loadout,spawn_positions,spawn_yaws,fleet_spawn_positions,armor_belt_fixture,distance
import arena_weather
import arena_skills
from arena_consumables import fitted
from BattleDefinitions import (choose_map, dock_map_keys, map_catalog, OCEAN_MAP, queue_setting, queue_mode,
    native_battle_type, practice_mode, room_display_mode, TEAM_SIZES, RANDOM_QUEUE, COOP_QUEUE)
from ship_extensions import extend

with open(os.path.join(ROOT,'data','arena.json'),'rb') as f:CATALOG=json.load(f)
extend(CATALOG, 'arena')
PLAYER_FIELDS=('accountDBID avatarId clanColor clanID clanTag crewParams dogTag fragsCount id '
 'invitationsEnabled isAbuser isAlive isBot isClientLoaded isConnected isHidden isLeaver isPreBattleOwner '
 'killedBuildingsCount maxHealth name preBattleIdOnStart preBattleSign prebattleId rankInfoDump realm '
 'shipComponents shipId shipParamsId skinId teamId ttkStatus').split()
PLAYER_ID, PLAYER_FRAGS, PLAYER_ALIVE, PLAYER_MAX_HP = [
    PLAYER_FIELDS.index(field) for field in ('id','fragsCount','isAlive','maxHealth')]
POS=(-30.,0.,212.)
SELF=1001
ENEMY=2001
OPPOSITE=(-30.,0.,-15.)
LOGIC=500
DURATION=1200
COUNTDOWN_SECONDS=10
# 1219756 Avatar.send_CommonCMD includes the channel and two optional
# context fields. QuickCommandsController resolves the sender through
# getPlayerIdByAvatarId, despite the field being named PLAYER_ID.
LOCAL_AVATAR_ID=2
BIND_TO_VEHICLE=149
QUICK_COMMAND=159
RADIO_FIELDS=struct.Struct('<BBIQ')
RESULTS_DELAY_SECONDS=8
RETURN_DELAY_SECONDS=6
ACCOUNT_LOAD_TIMEOUT=2
# A cold HDD may still be reading the first map at the old 45s cutoff.
# This guard never starts play without the client's ready notification.
SLOW_LOAD_SECONDS=45
SCENE_LOAD_TIMEOUT=180
LOAD_CANCEL_GRACE=15.
LOAD_STAGES=('avatar','world','boarding')
LOAD_TIMEOUT_STAGES={'avatar':u'创建战斗','boarding':u'等待战场就绪'}
LOAD_FAILURE_STAGES=dict(LOAD_TIMEOUT_STAGES,world=u'加载场景')
LOAD_TIMEOUT_TEXT=u'战斗加载超时（%s），已返回港口。本局未结算，请重新排队。'
LOAD_FAILURE_TEXT=u'战斗加载中断（%s），已返回港口。本局未结算，请重新排队。'
RESULTS_AFTER_DOCK=.25
BATTLE_STARTED,BATTLE_COUNTDOWN,BATTLE_WAITING=0,1,2
# Three simulation samples per native 7 Hz movement clock.
SIMULATION_HZ=21
RANDOM_TEAM_SIZE=TEAM_SIZES[RANDOM_QUEUE]
COOP_TEAM_SIZE=TEAM_SIZES[COOP_QUEUE]
RANDOM_QUEUE_SECONDS=12
QUEUE_UPDATE_SECONDS=1
QUEUE_SHIP_TYPES=('AirCarrier','Battleship','Cruiser','Destroyer','Submarine')
# One roll for the entire match. Keep the guest out of the shared pool:
# a pool entry could also spawn on the player's side.
AUTHOR_BOT_NAME = u':蟑螂锅锅:'.encode('utf-8')
AUTHOR_CHANCE_PERCENT = 70
BOT_NAMES = (
    'Alder', 'Albatross', 'Bergen', 'Blackthorn', 'Bluefin', 'Breakwater', 'Cairn', 'Caldera',
    'Crosswind', 'Driftwood', 'Firecrest', 'Foxglove', 'Gannet', 'Glasswing', 'Hawthorn', 'Heron',
    'Ironbark', 'Juniper', 'Kestrel', 'Kingfisher', 'Lantern', 'Larkspur', 'Mariner', 'Mistral',
    'Narwhal', 'Northstar', 'Osprey', 'Peregrine', 'Plover', 'Raven', 'Redoubt', 'Riptide',
    'Sable', 'Sandpiper', 'Sequoia', 'Silverleaf', 'Skylark', 'Snowcap', 'Tern', 'Thistle',
    'Trident', 'Valiant', 'Weymouth', 'Whimbrel', 'Whitecap', 'Wildcat', 'Willow', 'Zephyr',
)
# The 1219756 results screen caches accountDBID -> display name across
# matches. Give each bot a stable account, independent of team and seat.
# Keep the old small IDs for the isolated practice scenarios only.
BOT_ACCOUNTS = {':%s:'%name:-101-i for i,name in enumerate(BOT_NAMES)}
BOT_ACCOUNTS[AUTHOR_BOT_NAME] = -100

def fleet_enabled():
    return practice_mode() and os.environ.get('WWS0712_QA_FLEET')=='1'
def pack(value):return pickle.dumps(value,2)
def create(identity,kind,props):
    return [message(4,'\0',True),message(5,struct.pack('<IH',identity,kind)+'\0'+props),select()]
def native_ship(state,sid):
    row=dict(state['ships']).get(sid)
    if not row or not row[0] or sid in state.get('locked',{}):raise ValueError('No available ship')
    modules=port_ships._installed(port_ships.SHIPS[sid],row[2])
    hull=str(modules['_Hull'])
    hp=CATALOG['health'][str(sid)][hull]
    motion=CATALOG['motion'][str(sid)][hull]
    crew=next((r for r in state['crews'][1] if state['crews'][2][0].get(r[0])==sid),None)
    camo=next((k for k in row[3][1][0] if port_items.ITEMS[k]['kind']!='Flags'),0)
    stats=loadout(sid,modules)
    motion=apply_fitting(stats,modules,row,motion)
    crew_modifiers=arena_skills.compact_crew(sid,crew)
    skills=arena_skills.resolve(crew_modifiers)
    stats['visibility'],_=concealment(sid,row,stats['visibility'],profile=crew_modifiers,skills=skills)
    ship=dict(sid=sid,hp=hp,crew=crew[1] if crew else 0,crewModifiers=crew_modifiers,
                cd=compact(sid,row),camo=camo,motion=motion,species=port_ships.SHIPS[sid]['species'],
                consumables=sensor_consumables(row,fitted(sid,row,modules)),**stats)
    return arena_skills.configure(ship,modules,skills)

def opponent(sid):
    if armor_belt_fixture():
        return native_ship(dict(ships=[(sid,port_ships._unfitted(True))],crews=(0,[],({},))),sid)
    level=port_ships.SHIPS[sid]['level']
    choices=sorted((s==sid,model['index'],s) for s,model in port_ships.SHIPS.items()
         if model['level']==level and model['species']=='Cruiser' and model['group'] in port_ships.TREE_GROUPS)
    if not choices and level==11:
        choices=sorted((False,model['index'],s) for s,model in port_ships.SHIPS.items()
             if model['level']==10 and model['species']=='Cruiser' and model['group'] in port_ships.TREE_GROUPS)
    other=choices[0][2]
    return native_ship(dict(ships=[(other,port_ships._unfitted(True))],crews=(0,[],({},))),other)

def fleet_extras(sid,bot,wide=False):
    level=port_ships.SHIPS[sid]['level']
    choices=sorted((model['index'],key) for key,model in port_ships.SHIPS.items()
                   if model['level']==level and model['species']=='Battleship' and model['group'] in port_ships.TREE_GROUPS)
    other=choices[0][1] if choices else bot['sid']
    heavy=native_ship(dict(ships=[(other,port_ships._unfitted(True))],crews=(0,[],({},))),other)
    ally,enemy=fleet_spawn_positions()[2:] if wide else ((110.,0.,212.),(130.,0.,-65.))
    names = random.sample(BOT_NAMES,2)
    return [dict(id=1002,avatar=4,account=-3,name=':%s:'%names[0],team=0,ship=bot,position=ally,yaw=math.pi),
            dict(id=2002,avatar=5,account=-4,name=':%s:'%names[1],team=1,ship=heavy,position=enemy,yaw=0.)]


def assign_author(bot,extras,rng=random):
    """Give an existing enemy the guest name without changing either team's ships."""
    if rng.randrange(100)>=AUTHOR_CHANCE_PERCENT:
        return
    # The lead enemy is a separate ship record. The other names belong
    # to roster entries, never to the shared (sometimes mirrored) loadout.
    enemies=[(bot,bot['hp'])]
    enemies.extend((row,row['ship']['hp']) for row in extras if row['team']==1)
    # Prefer the sturdier of two random ships. Equal HP keeps the first draw.
    seat,_=max(rng.sample(enemies,2),key=lambda entry:entry[1])
    seat['name']=AUTHOR_BOT_NAME


def random_fleet(sid,team_size=RANDOM_TEAM_SIZE,cooperative=False):
    """One local player, with both sides filled from fitted technology-tree ships."""
    if team_size not in (RANDOM_TEAM_SIZE,COOP_TEAM_SIZE):
        raise ValueError('Unsupported local team size')
    selected = port_ships.SHIPS[sid]
    tier = selected['level']
    species = selected['species']
    carriers = [key for _,key in sorted((item['index'],key) for key,item in port_ships.SHIPS.items()
                if item['level']==tier and item['group'] in port_ships.TREE_GROUPS and
                item['species']=='AirCarrier' and str(key) in CATALOG['health'] and str(key) in AIR_DECKS)]
    candidates = sorted((item['index'],key,item['species']) for key,item in port_ships.SHIPS.items()
                        if item['level']==tier and item['group'] in port_ships.TREE_GROUPS and
                        str(key) in CATALOG['health'] and item['species']!='AirCarrier')
    if tier==11 and len(candidates)<team_size:
        candidates.extend(sorted((item['index'],key,item['species']) for key,item in port_ships.SHIPS.items()
                                 if item['level']==10 and item['group'] in port_ships.TREE_GROUPS and
                                 str(key) in CATALOG['health'] and item['species']!='AirCarrier'))
    if not candidates:
        candidates = [(selected['index'],sid,species)]
    by_type = dict((name,[key for _,key,kind in candidates if kind==name])
                   for name in ('Cruiser','Battleship','Destroyer'))
    # A player carrier already fills the team's one flight deck. Lower
    # tiers without a compatible air group keep the surface lineup.
    if carriers:
        random.shuffle(carriers)
        by_type['AirCarrier'] = carriers
    ids = [key for _,key,_ in candidates]
    opposing = by_type.get(species) or by_type['Cruiser'] or ids
    mirror = sid if cooperative and species in by_type and (species!='AirCarrier' or str(sid) in AIR_DECKS) else next((key for key in opposing if key!=sid),opposing[0])
    fitted_ships = {}
    def stock(key):
        if key not in fitted_ships:
            fitted_ships[key] = native_ship(dict(ships=[(key,port_ships._unfitted(True))],crews=(0,[],({},))),key)
        return fitted_ships[key]
    spawns = ((0.,0.,420.),(0.,0.,-420.))
    extras = []
    templates = ('Destroyer','Battleship','Cruiser','Battleship','Destroyer','Cruiser',
                 'Battleship','Cruiser','Destroyer','Battleship','Cruiser')
    if cooperative:
        for pool in list(by_type.values())+[ids]:
            random.shuffle(pool)
            if sid in pool:
                pool.remove(sid)
                pool.append(sid)
    counts = {}
    for slot,kind in enumerate(templates[:team_size-1],1):
        if slot==team_size-1 and carriers and species!='AirCarrier':
            kind = 'AirCarrier'
        choices = by_type[kind] or ids
        group = kind if by_type[kind] else 'any'
        index = counts.get(group,0)
        counts[group] = index+1
        x = (1 if slot%2 else -1)*((slot+1)//2)*82.
        for team,first in enumerate((SELF,ENEMY)):
            seq = len(extras)
            ship = stock(choices[(index+(0 if cooperative else team))%len(choices)])
            extras.append(dict(id=first+slot,avatar=4+seq,
                               team=team,ship=ship,position=(x,0.,spawns[team][2]),
                               yaw=math.pi if team==0 else 0.))
    names = random.sample(BOT_NAMES,1+len(extras))
    for extra,name in zip(extras,names[1:]):
        extra['name'] = ':%s:' % name
    bot=dict(stock(mirror),name=':%s:'%names[0])
    assign_author(bot,extras)
    for entry in [bot]+extras:
        entry['account']=BOT_ACCOUNTS[entry['name']]
    return bot,extras,spawns


def place_fleet(spec,terrain,tier,ship,bot,extras):
    """Allocate original Random spawn objects to the local paired roster."""
    west,south,east,north=spec['playBounds']
    starters=[]
    for team,first in enumerate((ship,bot)):
        pool=[row for row in spec['spawns'] if row['team']==team and row['tag'].lower() in ('','random','battle_random')
              and min(tier,10) in row['shipLevels'] and west<row['position'][0]<east and south<row['position'][2]<north
              and (terrain is None or terrain.water(row['position'],10.))]
        entries=[None]+[row for row in extras if row['team']==team]
        # Reserve the scarce native carrier start before filling surface slots.
        entries.sort(key=lambda row:(first if row is None else row['ship'])['species']!='AirCarrier')
        used=[]
        for entry in entries:
            species=(first if entry is None else entry['ship'])['species']
            available=[row for row in pool if all(distance(row['position'],pos)>18. for pos in used)]
            if not available:
                raise ValueError('Insufficient original water spawns for '+spec['resource'])
            chosen=max(available,key=lambda row:(row['priorities'].get(species,0),row['guid']))
            position,yaw=tuple(chosen['position']),chosen['yaw']
            used.append(position)
            if entry is None:
                starters.append((position,yaw))
            else:
                entry.update(position=position,yaw=yaw)
    return tuple(row[0] for row in starters),tuple(row[1] for row in starters)


def arms_race_pickups(layout,terrain):
    """Pair the original pickups across the two starting sides."""
    sides=[{},{}]
    for row in layout:
        x,_,z=row['position']
        if abs(z)>=40. and terrain.water(row['position'],10.):
            sides[int(z<0.)][x,abs(z)]=(x,z,row['radius'])
    pairs=[]
    for key in sorted(set(sides[0]).intersection(sides[1])):
        ax,az,radius=sides[0][key]
        bx,bz,_=sides[1][key]
        pairs.append(((ax,az),(bx,bz),radius))
    return pairs


def arms_race_center(spec):
    row=spec['armsRaceCenter']
    x,_,z=row['position']
    return (x,z),row['radius']


def arms_race_water_pairs(spec,terrain,spawns,extras):
    """Lay out matched water pickups when the client has no usable PowerUP objects."""
    bounds=spec['playBounds']
    teams=[[spawns[team]]+[row['position'] for row in extras if row['team']==team] for team in (0,1)]
    centroids=[tuple(sum(point[axis] for point in fleet)/len(fleet) for axis in (0,2)) for fleet in teams]
    a,b=centroids
    length=math.hypot(a[0]-b[0],a[1]-b[1])
    fx,fz=(a[0]-b[0])/length,(a[1]-b[1])/length
    cx,cz=(a[0]+b[0])*.5,(a[1]+b[1])*.5
    radius=40.
    # Extend along the front, with a matched offset toward each fleet.
    rows=(.16,.26,.34)
    columns=(0.,-.15,.15,-.30,.30,-.45,.45)
    pairs=[]
    used=[]
    for row in rows:
        for column in columns:
            x,z=cx+column*length*fz,cz-column*length*fx
            starts=((x+row*length*fx,0.,z+row*length*fz),(x-row*length*fx,0.,z-row*length*fz))
            points=[terrain.nearest_water(start,clearance=12.,bounds=bounds,max_distance=72.) for start in starts]
            if any(point is None for point in points):
                continue
            if distance(points[0],points[1])<2.*radius:
                continue
            if any(distance(point,old)<2.*radius for point in points for old in used):
                continue
            if any((point[0]-cx)*fx*(1-2*team)+(point[2]-cz)*fz*(1-2*team)<=0.
                   for team,point in enumerate(points)):
                continue
            pair=tuple((point[0],point[2]) for point in points)
            pairs.append(pair+(radius,))
            used.extend(points)
    return pairs


def roster(ship,bot,extras=None):
    player=dict(id=1,accountDBID=1,avatarId=LOCAL_AVATAR_ID,name=ship.get('playerName',DEFAULT_PLAYER_NAME.encode('ascii')),realm='na',shipId=SELF,
        shipParamsId=ship['sid'],skinId=ship['sid'],shipComponents=None,teamId=0,isAlive=True,
        crewParams=(ship['crew'],[False]*4),isBot=False,isConnected=True,isClientLoaded=True,
        prebattleId=0,preBattleIdOnStart=0,invitationsEnabled=False,isPreBattleOwner=True,
        maxHealth=ship['hp'],clanID=0,clanTag='',clanColor=0,fragsCount=0,isAbuser=False,
        isLeaver=False,isHidden=False,killedBuildingsCount=0,ttkStatus=0)
    enemy=dict(player,id=2,accountDBID=bot.get('account',-2),avatarId=3,name=bot.get('name',':Compass:'),shipId=ENEMY,shipParamsId=bot['sid'],
        skinId=bot['sid'],teamId=1,crewParams=(0,[False]*4),isBot=True,isPreBattleOwner=False,maxHealth=bot['hp'])
    players=[player,enemy]
    for index,extra in enumerate(extras or []):
        spec=extra['ship']
        players.append(dict(enemy,id=index+3,accountDBID=extra['account'],avatarId=extra['avatar'],
                       name=extra['name'],shipId=extra['id'],shipParamsId=spec['sid'],skinId=spec['sid'],
                       teamId=extra['team'],maxHealth=spec['hp']))
    return [[(i,item[name]) for i,name in enumerate(PLAYER_FIELDS) if name in item] for item in players]

def world(w,ship,bot,arena_id,queue=1,extras=None,spawns=None,battle_type=0,objectives=None,
          map_spec=None,spawn_headings=None,forecast=None):
    pos,opposite=(spawns or spawn_positions())[:2]
    own_yaw,enemy_yaw=spawn_headings or spawn_yaws()
    state=dict(arenaUniqueId=arena_id,teamBuildTypeId=2 if queue==2 else 0,playersStates=pack(roster(ship,bot,extras)),buildingsInfo=pack([]))
    weather=arena_weather.params(w)
    avatar=dict(ownShipId=SELF,teamId=0,vehiclePosition=pos,isBattleStopped=0,
       weatherParams=weather,visibilityDistances=dict(byShip=2000.,byPlane=2000.,bySmoke=2000.))
    public=w.default(dict(kind='BATTLE_LOGIC_STATE'))
    public['weather']['globalWeather']['param']=(forecast.initial if forecast else
                                                  map_spec['defaultWeatherId'] if map_spec else CATALOG['weather'])
    if objectives:
        public.update(objectives.native_state())
    logic=dict(battleType=battle_type,duration=DURATION,timeLeft=COUNTDOWN_SECONDS,battleStage=BATTLE_WAITING,state=public,
       prerequisiteShips=[dict(shipParamsId=s['sid'],maxUpgrades=0,camoParamsId=s['camo']) for s in [ship,bot]+[e['ship'] for e in extras or []]],
       # Global weather is set above. Prerequisites require local effects.
       prerequisiteWeathers=[])
    vehicle=dict(owner=2,shipConfig=dict(shipId=ship['sid'],cd=ship['cd']),
       teamId=0,isBot=0,isAlive=1,uiEnabled=1,health=float(ship['hp']),speedSignDir=1,
       airDefenseTargetId=[0]*len(ship['auras']),
       crewModifiersCompactParams=ship['crewModifiers'])
    result=[select(),w.method('Avatar','onArenaStateReceived',[state]),w.cell(1,pos,avatar),
            message(57,struct.pack('<IB',2,0),True),
            w.geometry(1,map_spec['resource']) if map_spec else w.geometry(1)]
    result+=w.entity('BattleLogic',LOGIC,1,(0.,0.,0.),0.,logic)
    result+=w.entity('Vehicle',SELF,2,pos,own_yaw,vehicle)
    enemy=dict(vehicle,owner=3,teamId=1,isBot=1,uiEnabled=0,health=float(bot['hp']),shipConfig=dict(shipId=bot['sid'],cd=bot['cd']),
        airDefenseTargetId=[0]*len(bot['auras']),targetLocalPos=0xffff,
        crewModifiersCompactParams=bot['crewModifiers'])
    result+=w.entity('Vehicle',ENEMY,3,opposite,enemy_yaw,enemy)
    for extra in extras or []:
        spec=extra['ship']
        props=dict(enemy,owner=extra['avatar'],teamId=extra['team'],health=float(spec['hp']),
                   shipConfig=dict(shipId=spec['sid'],cd=spec['cd']),airDefenseTargetId=[0]*len(spec['auras']),
                   crewModifiersCompactParams=spec['crewModifiers'])
        result+=w.entity('Vehicle',extra['id'],extra['avatar'],extra['position'],extra['yaw'],props)
    return result+[select()]


def objective_updates(w, old, new):
    messages = []
    if old['missions']['teamsScore']!=new['missions']['teamsScore']:
        messages.append(w.nested_state('BattleLogic',old,('missions','teamsScore'),
                                       new['missions']['teamsScore']))
    for index,(former,current) in enumerate(zip(old['controlPoints'],new['controlPoints'])):
        for key in ('teamId','progress','invaderTeam','bothInside','hasInvaders','isEnabled','isVisible'):
            if former[key]!=current[key]:
                messages.append(w.nested_state('BattleLogic',old,('controlPoints',index,key),current[key]))
    old_zones,new_zones = old['interactiveZones'],new['interactiveZones']
    if old_zones!=new_zones:
        zones = list(old_zones)
        live = dict(old,interactiveZones=zones)
        new_names = {zone['name'] for zone in new_zones}
        for index in reversed(xrange(len(zones))):
            if zones[index]['name'] not in new_names:
                path = ('interactiveZones',index)
                messages.append(w.nested_state('BattleLogic',live,path,[],slice_end=index+1))
                zones.pop(index)
        for index,current in enumerate(new_zones):
            path = ('interactiveZones',index)
            if index==len(zones) or zones[index]['name']!=current['name']:
                messages.append(w.nested_state('BattleLogic',live,path,[current],slice_end=index))
                zones.insert(index,current)
            else:
                for key in ('radius','team0State','team1State'):
                    if zones[index][key]!=current[key]:
                        messages.append(w.nested_state('BattleLogic',live,path+(key,),current[key]))
    return [select(LOGIC)]+messages+[select()] if messages else []

class Arena(object):
    def __init__(self,db,clock=None):
        self.w=ArenaCodec()
        self.db=db
        self.clock=clock or time.time
        self.phase='port'
        self.at=0
        self.results_due=0.
        self.serial=0
        self.ship=None
        self.shell_dispersion={}
        self.dispersion_style=port_modifiers.DEFAULT_DISPERSION_STYLE
        self.armor_style=port_modifiers.DEFAULT_ARMOR_STYLE
        self.extras=[]
        self.preloaded_armor={}
        self.armor_preload=iter(())
        self.spawns=None
        self.session=0
        self.login_maps=None
        # The native Account owns the transaction counter. Login survives a
        # battle, but the replacement Account starts allocating IDs at 1.
        self.account_generation=0
        self.load_timeout_stage=None
        self.load_failure_stage=None
        self.load_cancel_deadline=0.
        self.objectives=None
        self.objective_state=None
        self.public_roster={}
        self.map_key=None
        self.weather=None
        self.last_scenario={}
        self.map_spec,self.terrain,self.spawn_headings=None,None,None
    def enter(self,phase,sequence=None,wire=None,batch_wire=False):
        now=self.clock()
        if self.phase in LOAD_STAGES:
            print('arena loading',self.phase,'seconds',round(now-self.at,2),'next',phase,
                  'map',self.map_key)
        self.at=now
        self.slow_load_logged=False
        self.phase=phase
        print('arena phase',phase)
        response=dict(sequence=sequence or [],wireMessages=wire or [])
        if batch_wire:
            response['batchWire']=True
        return response
    def enqueue(self,raw):
        sid,queue,scenario,side=struct.unpack('<qqii',raw[2:])
        if self.phase!='port':return {}
        if queue not in TEAM_SIZES:return None
        if self.login_maps is not None and self.login_maps!=dock_map_keys():
            print('arena incompatible map lists',sid,'login',len(self.login_maps),'battle',len(dock_map_keys()))
            return dict(sequence=[call('onDequeued','\0'),port_changes.notice(
                u'港口与战斗的地图列表不一致，已取消排队。请退出游戏并重启离线端。')])
        self.objectives=None
        self.objective_state=None
        self.results_due=0.
        try:
            state=port_store.read(self.db)
            self.shell_dispersion=port_modifiers.dispersion_overrides(state)
            self.dispersion_style=port_modifiers.dispersion_style(state)
            self.armor_style=port_modifiers.armor_style(state)
            self.enemy_level=port_modifiers.ai_level(state)
            self.ship=native_ship(state,sid)
            self.ship['playerName']=player_name_bytes(state)
            tier=port_ships.SHIPS[sid]['level']
            mode=queue_mode(queue,tier,self.last_scenario.get(queue))
            self.random_battle=mode[0] if mode else None
            self.battle_type=native_battle_type(mode,queue)
            if self.random_battle:
                from arena_objectives import Objectives
                if self.random_battle=='arms_race' and tier not in (9,10,11):
                    return None
                self.bot,self.extras,self.spawns=random_fleet(sid,TEAM_SIZES[queue],queue==COOP_QUEUE)
                if any(1+sum(e['team']==side for e in self.extras)!=TEAM_SIZES[queue] for side in (0,1)):
                    raise ValueError('Incomplete local battle roster')
            else:
                self.bot=opponent(sid)
                self.extras=fleet_extras(sid,self.bot,wide=True) if fleet_enabled() else []
                self.spawns=fleet_spawn_positions() if self.extras else None
            self.map_key=choose_map(mode,self.map_key,tier,queue)
            self.map_setting=queue_setting(mode,self.map_key,queue)
            self.map_spec,self.terrain,self.spawn_headings=None,None,None
            if mode:
                self.map_spec=map_catalog()[self.map_key]
            if self.map_key!=OCEAN_MAP:
                from arena_terrain import for_map
                self.terrain=for_map(self.map_spec['resource'])
            if self.terrain or (self.map_spec and self.random_battle!='arms_race'):
                self.spawns,self.spawn_headings=place_fleet(self.map_spec,self.terrain,tier,
                                                           self.ship,self.bot,self.extras)
            self.air=AirWing(sid,dict(state['ships'])[sid])
            self.air.ai_aa_multiplier=port_modifiers.ai_aa_multiplier(state)
            if not self.random_battle:
                names = {extra['name'][1:-1] for extra in self.extras}
                self.bot = dict(self.bot,name=':%s:' % random.choice([n for n in BOT_NAMES if n not in names]))
            previous=state.get('arenaHistory',[])
            self.identifier=max(int(time.time()*1000),previous[0]['id']+1 if previous else 1)
            if mode:
                layout=self.map_spec['layouts'].get(self.random_battle)
                pickups,center=None,None
                seed=self.identifier
                if self.terrain and self.random_battle=='arms_race':
                    pickups=arms_race_pickups(layout,self.terrain)
                    if len(pickups)<8:
                        pickups=arms_race_water_pairs(self.map_spec,self.terrain,self.spawns,self.extras)
                    if len(pickups)<8:
                        raise ValueError('Insufficient water pickup pairs for '+self.map_key)
                    center=arms_race_center(self.map_spec)
                    qa_seed=os.environ.get('WWS0712_QA_OBJECTIVE_SEED')
                    if qa_seed and os.environ.get('WWS0712_UI_TEST')=='1':
                        seed=long(qa_seed)
                        print('arena objectives seed',self.map_key,seed)
                self.objectives=Objectives(self.random_battle,seed,DURATION,layout,pickups,center)
            self.weather=arena_weather.choose(self.map_spec,tier,self.identifier,DURATION) if mode else None
            self.scene=world(self.w,self.ship,self.bot,self.identifier,queue,self.extras,self.spawns,
                             self.battle_type,self.objectives,self.map_spec,self.spawn_headings,self.weather)
            self.team_build_type=2 if queue==2 else 0
            self.deltas=[]
            self.report=None
            self.result_stream=None
            self.results_prepared=False
            self.load_timeout_stage=None
            self.load_failure_stage=None
            self.queued_after_results=None
            self.campaign_before,self.campaign_after={},{}
        except Exception:
            traceback.print_exc()
            return None
        self.queue=queue
        self.last_scenario[queue]=self.random_battle
        self.queue_duration=RANDOM_QUEUE_SECONDS if self.random_battle else 3
        self.queue_update_at=.5
        self.queue_roster=[self.ship,self.bot]+[entry['ship'] for entry in self.extras]
        print('arena match',self.map_setting.matchGroup,self.random_battle,self.map_key,
              'tier',tier,'players',len(self.queue_roster),'battleType',self.battle_type,
              'ship',sid,'match',self.identifier)
        self.preloaded_armor={}
        self.armor_preload=iter(zip([SELF,ENEMY]+[entry['id'] for entry in self.extras],self.queue_roster)
                                if self.extras else ())
        params=dict(maxWait=self.queue_duration,onlyFullBattles=bool(self.random_battle),useBots=True,mapId=self.map_setting.mapId,
                    scenario=self.map_setting.scenario,arcSideId=-1)
        return self.enter('queued',[call('onEnqueued',struct.pack('<BI',queue,sid)+blob(pack(params)))])
    def queue_update(self,elapsed):
        if elapsed>=self.queue_duration:
            return self.enter('preparing',[call('onPrepareingForBattle','')])
        if elapsed<self.queue_update_at:
            pending=next(self.armor_preload,None)
            if pending is not None:
                identity,ship=pending
                self.preloaded_armor[identity]=HullArmor(ship['armor'])
            return {}
        self.queue_update_at=elapsed+QUEUE_UPDATE_SECONDS
        # Start with the local player. Add the selected AI roster over the
        # queue interval, leaving time to display the full team before loading.
        fill_time=self.queue_duration-2
        added=int((len(self.queue_roster)-1)*min(1.,max(0.,(elapsed-1.)/max(1.,fill_time-1.))))
        counts=dict.fromkeys(QUEUE_SHIP_TYPES,0)
        for ship in self.queue_roster[:1+added]:
            counts[ship['species']]+=1
        info=pack((1+added,1+added,counts))
        return dict(sequence=[call('onQueueInfoReceived',chr(self.queue)+blob(info))],transient=True)
    def leave(self):
        if self.phase=='queued':
            self.preloaded_armor.clear()
            self.armor_preload=iter(())
            return self.enter('port',[call('onDequeued','\0')])
        if self.phase=='running':self.settle('left')
        if self.phase=='finished':
            # onBattleEnd has already created the post-battle window.
            # A second interruption event can discard its pending result.
            return self.enter('returning')
        if self.phase not in ('port','returning','account','results'):
            return self.enter('returning',wire=[select(),self.w.method('Avatar','onBattleInterrupted',[])])
        return {}
    def recover(self):
        if self.phase=='port':
            return self.enter('port',[call('onActionFailed',struct.pack('<hh',-1,294))])
        if self.phase in ('queued','preparing','room'):
            self.preloaded_armor.clear()
            self.armor_preload=iter(())
            return self.enter('port',[call('onDequeued','\0'),port_changes.notice(
                u'战斗准备中断，已取消排队。本局未结算，请重新排队。')])
        if self.phase in ('returning','account'):return self.dock()
        if self.phase in LOAD_STAGES:
            # On 1219756, replacing the Avatar before its world has been
            # initialized can leave the next Account without a working HUD.
            # Let the outstanding load reach its ready callback, but never
            # enter countdown, send a battle result or start the simulation.
            if self.load_failure_stage or self.load_timeout_stage:
                return self.leave()
            self.load_failure_stage=self.phase
            self.load_cancel_deadline=self.clock()+LOAD_CANCEL_GRACE
            return {}
        return self.enter('returning',wire=[select(),self.w.method('Avatar','onBattleInterrupted',[])])
    def settle(self,outcome):
        if self.report is not None:return
        result=dict(id=self.identifier,sid=self.ship['sid'],outcome=outcome,damage=self.duel.damage,
            kills=getattr(self.duel,'kills',int(self.duel.enemy_hp==0)),seconds=min(DURATION,max(0,int(self.clock()-self.battle_started))),
            **self.duel.stats)
        with self.db:
            self.db.execute('BEGIN IMMEDIATE')
            before=port_store.read(self.db)
            _,rows,(assignment,_)=before['crews']
            self.crew_before=next((r for r in rows if assignment.get(r[0])==self.ship['sid']),None)
            wallet=before['wallet']
            self.premium_type=2 if wallet.get('wowsPremiumLeft') else 1 if wallet.get('premiumLeft') else 0
            state=copy.deepcopy(before)
            report=arena_results.settle(state,result)
            self.campaign_before=before.get('campaigns',{})
            self.campaign_after=state.get('campaigns',{})
            delta=port_changes.updates(before,state)
            if before.get('accountPoints')!=state.get('accountPoints'):
                delta.append(account_stats(state))
            if self.campaign_before!=self.campaign_after:
                delta.append(stream('onGetCampaigns',port_campaigns.initial(state)))
            if not report['duplicate']:port_store.save(self.db,state)
        self.report=report
        self.deltas=delta
        print('arena result',report)
    def handle(self,request):
        if self.session!=request['loginNumber']:
            if self.session and self.phase!='port':
                print('arena new login during',self.phase,'map',self.map_key,
                      'elapsed',round(self.clock()-self.at,2),'match',getattr(self,'identifier',None))
            self.phase='port'
            self.session=request['loginNumber']
            self.account_generation=0
            self.load_timeout_stage=None
            self.load_failure_stage=None
        entity,method=request['entityType'],request['methodId']
        raw=request['payload'].decode('hex')
        if entity==3:
            if method==152 and len(raw)==26 and raw[:2]=='\x02\x01':
                if self.phase=='results':
                    if self.queued_after_results is None:self.queued_after_results=raw
                    return {}
                return self.enqueue(raw)
            if self.phase=='queued' and method in (143,148,149,151,152) and raw.startswith('\x02\x02'):
                return self.leave()
            if self.phase=='account' and method==187:
                return self.dock()
            return None
        if entity!=1:return {}
        if (self.phase not in ('running','countdown') or method in (137,138,146,149)) and method not in (42,43):
            print('avatar',self.phase,method,len(raw),raw[:12].encode('hex'))
        if method==137 and not raw:return self.leave()
        if self.phase=='avatar' and method==146 and not raw:
            return self.enter('world',wire=self.scene)
        if self.phase=='world' and (method==BIND_TO_VEHICLE or (method==15 and raw==struct.pack('<I',SELF))):
            return self.board()
        if self.phase=='running' and method==BIND_TO_VEHICLE:
            if self.duel.hp or len(raw)!=4:return {}
            # The UI sends a roster number, not an avatar or ship ID.
            # Entries 1 and 2 are the player's own ship and its opponent.
            index=struct.unpack('<I',raw)[0]-3
            if not 0<=index<len(self.extras):return {}
            target=self.extras[index]
            if target['team']!=0 or not self.duel.fleet.ships[target['id']].hp:return {}
            return dict(wireMessages=self.bind_vehicle(target['id']),battleInput=True)
        if self.phase in ('world','boarding') and (method==138 or (method==19 and raw=='\0'*4)):
            if self.load_failure_stage or self.load_timeout_stage:
                return self.leave()
            return self.begin()
        if method==QUICK_COMMAND:
            if self.phase!='running' or len(raw)!=RADIO_FIELDS.size:return {}
            public,command,first,second=RADIO_FIELDS.unpack(raw)
            if public not in (0,1):return {}
            args=[bool(public),LOCAL_AVATAR_ID,command,first,second]
            return dict(wireMessages=[select(),self.w.method('Avatar','receive_CommonCMD',args)],
                        battleInput=True)
        if self.phase=='running':
            if method in (14,15,18,21,22,27,30,32,34,35,40,45,46) and os.path.basename(port_store.DB)=='qa-0712-ui-test.sqlite3':
                print('ocean input',round(self.duel.clock,1),method,raw[4:].encode('hex'))
            result=self.air.handle(self.w,method,raw,feedback=True)
            if result is None:result=self.duel.handle(method,raw)
            if result:return dict(wireMessages=result,battleInput=True)
        return {}
    def bind_vehicle(self,identity):
        # The next avatar position applies the change of vehicle. Without
        # it the spectator camera remains attached to the wreck.
        return [message(23,struct.pack('<II',LOCAL_AVATAR_ID,identity),True),
                select(),message(30,'\0'*24,True)]
    def board(self):
        return self.enter('boarding',wire=self.bind_vehicle(SELF))
    def begin(self):
        self.remaining=COUNTDOWN_SECONDS
        if self.extras:
            from arena_fleet import FleetDuel
            bounds=self.map_spec['playBounds'] if self.map_spec else None
            self.duel=FleetDuel(self.w,self.ship,self.bot,self.air,self.extras,spawns=self.spawns,
                                spawn_headings=self.spawn_headings,terrain=self.terrain,bounds=bounds,
                                preloaded_armor=self.preloaded_armor)
            self.duel.set_difficulty(self.enemy_level)
        else:
            self.duel=Duel(self.w,self.ship,self.bot,self.air)
        self.duel.step_interval=1./SIMULATION_HZ
        self.duel.effects.dispersion_style=arena_dispersion.style(self.dispersion_style)
        self.duel.effects.armor_style=arena_armor_style.style(self.armor_style)
        self.preloaded_armor.clear()
        self.armor_preload=iter(())
        self.initial_routes=iter(())
        settings=self.shell_dispersion
        if settings:
            ships=[(SELF,self.ship),(ENEMY,self.bot)]+[(extra['id'],extra['ship']) for extra in self.extras]
            self.duel.effects.main_dispersion={identity:settings[ship['sid']]/100. for identity,ship in ships
                                               if ship['sid'] in settings}
        if self.objectives:
            self.duel.objectives=self.objectives
            self.objective_state=self.objectives.native_state()
            self.initial_routes=self.duel.prepare_initial_routes()
        # Fleet spectators use the live roster even on the practice map
        # without score zones. A hull animation alone leaves the old HUD.
        self.public_roster={}
        if self.extras:
            identities = [SELF,ENEMY]+[extra['id'] for extra in self.extras]
            self.public_roster = dict((key,(idx,0,True,self.duel.fleet.ships[key].full))
                                      for idx,key in enumerate(identities,1))
        # The native chat waits for both the UI and the history snapshot.
        # Each offline battle starts with an empty team chat.
        initial=[select(),self.w.method('Avatar','onWorldStateReceived',[]),
                 self.w.method('Avatar','receiveChatHistory',[zlib.compress(pack([]))])]
        initial+=self.air.initial(self.w)+self.duel.initial()
        return self.enter('countdown',wire=initial+self.battle_clock(COUNTDOWN_SECONDS,BATTLE_COUNTDOWN),batch_wire=True)

    def battle_clock(self,seconds,stage=None):
        messages=[select(LOGIC),self.w.property('BattleLogic','timeLeft',seconds)]
        if stage is not None:
            messages.append(self.w.property('BattleLogic','battleStage',stage))
        return messages+[select()]

    def roster_updates(self):
        registry=self.duel.fleet
        rows=[]
        for identity,(index,old_kills,old_alive,old_max_hp) in sorted(self.public_roster.items()):
            ship=registry.ships[identity]
            kills,alive,max_hp=registry.kills[identity],bool(ship.hp),ship.full
            row=[(PLAYER_ID,index)]
            if kills!=old_kills:
                row.append((PLAYER_FRAGS,kills))
            if alive!=old_alive:
                row.append((PLAYER_ALIVE,alive))
            if max_hp!=old_max_hp:
                row.append((PLAYER_MAX_HP,max_hp))
            if len(row)>1:
                self.public_roster[identity]=(index,kills,alive,max_hp)
                rows.append(row)
        if not rows:
            return []
        return [select(),self.w.method('Avatar','onGameRoomStateChanged',[pack(rows)])]
    def prepare_results(self):
        if self.results_prepared:
            return
        self.results_prepared=True
        if self.report and not self.report['duplicate'] and self.report['outcome']!='left':
            try:
                import arena_afterbattle
                value=arena_afterbattle.build(self,self.report)
                if value is not None:
                    self.result_stream=stream('receiveBattleResults',value)
            except Exception:
                # Presentation errors must never replay settlement or block port.
                traceback.print_exc()

    def dock(self):
        self.prepare_results()
        calls=account_calls(self.ship['sid'])
        sequence=[calls[-1]]+self.deltas+[calls[1]]
        if self.load_timeout_stage or self.load_failure_stage:
            # Loading can fail before the client leaves the queue screen.
            # Let the replacement Account close that screen before notifying.
            stage=LOAD_FAILURE_STAGES[self.load_timeout_stage or self.load_failure_stage]
            template=LOAD_TIMEOUT_TEXT if self.load_timeout_stage else LOAD_FAILURE_TEXT
            sequence.append(call('onDequeued','\0'))
            sequence.append(port_changes.notice(template % stage))
            self.load_timeout_stage=None
            self.load_failure_stage=None
        if self.result_stream is not None:
            self.results_due=max(self.results_due,self.clock()+RESULTS_AFTER_DOCK)
            return self.enter('results',sequence)
        return self.enter('port',sequence)
    def tick(self):
        elapsed=self.clock()-self.at
        if self.phase=='queued':
            return self.queue_update(elapsed)
        if self.phase=='preparing' and elapsed>=.55:
            display=room_display_mode(self.random_battle,self.map_setting)
            return self.enter('room',[call('onGameRoomStateInit',struct.pack('<hHHH',self.map_setting.mapId,
                                                                          self.battle_type,DURATION,display))])
        if self.phase=='room' and elapsed>=.65:
            return self.enter('avatar',wire=create(2,1,struct.pack('<Q',0)))
        if self.phase in LOAD_STAGES and (self.load_failure_stage or self.load_timeout_stage):
            if self.clock()>=self.load_cancel_deadline:
                return self.leave()
            if self.phase=='avatar' and elapsed>=2.:
                return self.enter('world',wire=self.scene)
            if self.phase=='world' and elapsed>=6.:
                return self.board()
            return {}
        if self.phase=='world' and elapsed>=12:return self.board()
        if self.phase in LOAD_TIMEOUT_STAGES:
            if elapsed>=SCENE_LOAD_TIMEOUT:
                print('arena load timeout',self.phase,'seconds',round(elapsed,2),'map',self.map_key)
                self.load_timeout_stage=self.phase
                if self.phase=='avatar':
                    # Match the interrupted load path. An Avatar that never
                    # received its initial scene cannot tear down the dock UI.
                    self.load_cancel_deadline=self.clock()+LOAD_CANCEL_GRACE
                    return self.enter('world',wire=self.scene)
                return self.leave()
            if elapsed>=SLOW_LOAD_SECONDS and not self.slow_load_logged:
                print('arena slow load',self.phase,'seconds',round(elapsed,2),'map',self.map_key)
                self.slow_load_logged=True
        if self.phase=='countdown':
            left=COUNTDOWN_SECONDS-int(elapsed)
            if left<=0:
                self.remaining=DURATION
                self.duel.start_batteries()
                self.battle_started_unix=time.time()
                out=self.enter('running',wire=self.battle_clock(DURATION,BATTLE_STARTED))
                self.battle_started=self.at
                return out
            if left!=self.remaining:
                self.remaining=left
                return dict(wireMessages=self.battle_clock(left),transient=True)
            next(self.initial_routes,None)
        if self.phase=='running':
            left=max(0,DURATION-int(elapsed))
            before_tick=self.duel.clock
            # Use the latest simulation deadline. Polling jitter must not
            # shift future samples or make a delayed step replay old packets.
            sample=int(elapsed*SIMULATION_HZ)/float(SIMULATION_HZ)
            updates=[]
            if left!=self.remaining:
                self.remaining=left
                updates+=self.battle_clock(left)
                if self.weather and left:
                    updates+=self.weather.update(self.w,LOGIC,self.duel,DURATION-left)
            updates+=self.duel.tick(sample)
            # Capture progress must follow fresh physics samples. Processing it
            # on every IPC poll floods the ordered native response queue.
            advanced=self.duel.clock>before_tick or not left
            if self.extras and not self.objectives and advanced:
                updates+=self.roster_updates()
            if self.objectives and advanced:
                qa=os.environ.get('WWS0712_UI_TEST')=='1'
                before=self.objectives.clock
                center=self.objectives.zones[0] if qa and self.random_battle=='arms_race' else None
                radius=int(math.ceil(center.radius)) if center and center.enabled else None
                events=self.objectives.tick(sample,self.duel.fleet.ships.values())
                bonuses=self.duel.apply_objective_bonuses(self.objectives.clock-before,
                    any(event['kind']=='pickup' for event in events))
                updates+=self.roster_updates()+bonuses
                for event in events:
                    kind=event['kind']
                    if kind=='capture' and SELF in event['ribbons']:
                        ribbon={'RIBBON_BASE_CAPTURE':10,'RIBBON_BASE_CAPTURE_ASSIST':11}[event['ribbons'][SELF]]
                    elif kind=='defense' and event['ship']==SELF and event['ribbon']:
                        ribbon=9
                    else:
                        continue
                    updates += [select(),self.w.method('Avatar','onRibbon',[ribbon])]
                if qa:
                    for event in events:
                        if event['kind'] in ('capture','pickup'):
                            print('ocean objective',round(elapsed,2),event,tuple(self.objectives.scores))
                    if center and center.enabled and int(math.ceil(center.radius))!=radius:
                        print('arena center radius',round(elapsed,2),int(math.ceil(center.radius)))
                snapshot=self.objectives.native_state()
                if snapshot!=self.objective_state:
                    updates+=objective_updates(self.w,self.objective_state,snapshot)
                    self.objective_state=snapshot
            objective_result=self.objectives.outcome if self.objectives else None
            if not left or self.duel.outcome or objective_result:
                outcome=self.duel.outcome or objective_result or 'draw'
                if self.objectives and os.environ.get('WWS0712_UI_TEST')=='1':
                    print('arena objectives result',self.map_key,self.random_battle,round(elapsed,2),
                          self.objectives.reason,tuple(self.objectives.scores))
                finished_at=self.clock()
                self.results_due=finished_at+RESULTS_DELAY_SECONDS
                self.settle(outcome)
                updates+=[select(),self.w.method('Avatar','onBattleEnd',[{'win':0,'loss':1,'draw':-1}[outcome],0])]
                return self.enter('finished',wire=updates,batch_wire=True)
            if updates:return dict(wireMessages=updates,transient=True)
        if self.phase=='finished':
            self.prepare_results()
            if elapsed>=RETURN_DELAY_SECONDS:return self.leave()
        if self.phase=='returning' and elapsed>=.65:
            props=blob(player_name_bytes(port_store.read(self.db)))+struct.pack('<qQ',1,0)
            response=self.enter('account',wire=create(1,3,props))
            # Rotate only when creating a new Account. A repeated ready
            # notification, the two-second dock timeout and cancelled queues
            # must all keep the current Account's receipts.
            self.account_generation+=1
            return response
        if self.phase=='account' and elapsed>=ACCOUNT_LOAD_TIMEOUT:
            return self.dock()
        if self.phase=='results' and self.clock()>=self.results_due:
            print('arena results sent',self.identifier)
            result,self.result_stream=self.result_stream,None
            response=self.enter('port',[result])
            if self.queued_after_results is not None:
                raw,self.queued_after_results=self.queued_after_results,None
                queued=self.enqueue(raw)
                if queued:
                    response['sequence']+=queued['sequence']
                else:
                    response['sequence'].append(call('onActionFailed',struct.pack('<hh',-1,294)))
            return response
        return {}
